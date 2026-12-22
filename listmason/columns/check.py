"""The ``check`` column type: a deterministic guard on text another column wrote.

A model returns whatever it returns, and an ``ai`` column writes it down. An
essay, a reply to the prompt, an em dash, or a line copied from another row is
still a "filled" cell. This type reads that text, repairs what is safe to
repair, and blanks or flags the rest, with the reason written beside it.

No model is involved. Every rule is a count or a pattern, so a check costs
nothing, runs on every row, and gives the same answer twice. Rules about one
row run in ``run``. Rules about the whole batch (the same text on several rows,
one row naming another row's company, too many rows opening the same way) run
in ``batch``, once the column is complete.

The word lists are yours: this type ships no brand's style guide. Put banned
words and patterns in the spec.
"""

from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache

from .base import EMPTY, OK, RESERVED_KEYS, Context, Result

TYPE = "check"
DEFAULT_WORKERS = 8
# Always written beside the checked text, as <column>_flags and <column>_notes.
FIELDS = ("flags", "notes")

DOC = """
text              (required) the text to check, e.g. "{{opener}}". Empty text skips the row.
fix               safe repairs made before checking. Default ["whitespace", "quotes"].
                  Also: "preamble" (drops a label such as "Here's the opener:"), "em_dash" (replaces with a comma).
min_words         flag `length` under this many words.
max_words         flag `length` over this many words.
max_sentences     flag `length` over this many sentences.
checks            built-in checks to run. Default ["refusal", "preamble", "markdown", "emoji", "placeholder"].
                  Also: "em_dash". refusal catches a model answering the prompt instead of doing the task.
banned            list of words or phrases, matched whole and ignoring case. Flag `banned`.
rules             table of name to regular expression. A match flags that name.
not_starting      list of phrases the text must not start with. Flag `opening`.
duplicates        default true. Batch check: the same text on more than one row. Flag `duplicate`.
company           this row's company, e.g. "{{company}}". Turns on a batch check: the text names
                  another row's company, which means rows got crossed. Flag `foreign_company`.
max_same_opening  share from 0 to 1. Batch check: flag `formulaic` on rows whose first words are
                  shared by more than this share of the batch (and at least three rows).
opening_words     how many first words count as the opening. Default 2.
max_same_phrase   share from 0 to 1. Batch check: flag `repeated_phrase` on rows that use a phrase found in
                  more than this share of the batch (and at least three rows). Catches a batch leaning on the
                  same words anywhere in the line, which max_same_opening cannot see.
phrase_words      how many words make a phrase for max_same_phrase. Default 2. Phrases made only of
                  common words ("of the", "and their") are ignored.
warn_only         flags that are recorded but never blank the cell. Default ["formulaic", "repeated_phrase"].
on_fail           "blank" (default): a flagged cell is emptied. "keep": the text stays, flags still written.
outputs           value = the repaired text when it passes. <column>_flags and <column>_notes say why not.
""".strip()

KNOWN_KEYS = {
    "text", "fix", "min_words", "max_words", "max_sentences", "checks", "banned", "rules",
    "not_starting", "duplicates", "company", "max_same_opening", "opening_words", "warn_only", "on_fail",
    "max_same_phrase", "phrase_words",
}
FIXES = ("whitespace", "quotes", "preamble", "em_dash")
CHECKS = ("refusal", "preamble", "markdown", "emoji", "placeholder", "em_dash")
DEFAULT_FIX = ["whitespace", "quotes"]
DEFAULT_CHECKS = ["refusal", "preamble", "markdown", "emoji", "placeholder"]
DEFAULT_WARN_ONLY = ["formulaic", "repeated_phrase"]

# Words too common to make a phrase worth counting on their own: "of the" is in
# every batch and says nothing about the copy.
PHRASE_STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "so", "of", "to", "in", "on", "at", "by", "for", "from",
    "with", "as", "is", "are", "be", "it", "its", "it's", "that", "this", "these", "those", "they",
    "them", "their", "they're", "you", "your", "you're", "who", "which", "when", "than", "then",
    "into", "across", "about", "all", "any", "each", "more", "most", "not", "no", "can", "will",
}

# A model answering the prompt instead of doing the task. The first group is the
# classic refusal; the second was collected from a live run where eight of 16
# cells were replies such as "Thanks for sharing the research. What would you
# like to do with it?".
REFUSAL_PHRASES = [
    "i can't", "i cannot", "i'm unable", "i don't have", "please provide", "unable to write",
    "no information", "can't write", "cannot write", "i need to flag", "i've reviewed",
    "thanks for sharing", "thanks for the research", "what would you like", "would you like me to",
    "if you can send", "if you paste", "it looks like your message", "i'm not sure what",
    "before i write", "let me know", "i can do that", "i'll get started", "here is one opener",
    "the research you pasted", "based on the research",
]
PREAMBLE_LABELS = [
    "here's the opening line", "here is the opening line", "here's the opening", "here is the opening",
    "here's the opener", "here is the opener", "here's an opener", "here is an opener",
    "here's the personalized", "here is the personalized", "here's your opening",
    "opening line", "email opener", "opener", "subject",
]
_PREAMBLE = re.compile(
    r"^\s*(?:\*\*)?(?:" + "|".join(re.escape(p) for p in PREAMBLE_LABELS) + r")[^:\n]{0,40}:(?:\*\*)?\s*",
    re.IGNORECASE,
)
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002700-\U000027BF\U00002600-\U000026FF\U0001F000-\U0001F2FF]")
_MARKDOWN = re.compile(r"(\*\*|__|^#{1,6}\s|`|\]\(|^\s*[-*]\s)", re.MULTILINE)
_PLACEHOLDER = re.compile(r"\{\{.*?\}\}|\[[^\]]*\]|<[^>]*>")
_SENTENCE_END = re.compile(r"[.!?]+(?:\s|$)")
_QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’"}

# Words too ordinary to identify a company when they stand alone.
COMPANY_STOPWORDS = {
    "the", "and", "group", "labs", "inc", "llc", "ltd", "corp", "co", "app", "data", "cloud",
    "tech", "ai", "io", "hq", "one", "now", "go", "up",
}


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def _list(cfg: dict, key: str, default: list) -> list:
    value = cfg.get(key, default)
    return value if isinstance(value, list) else default


@lru_cache(maxsize=512)
def _compiled(pattern: str) -> re.Pattern:
    return re.compile(pattern)


@lru_cache(maxsize=512)
def _phrase(phrase: str) -> re.Pattern:
    # Whole words only, so a banned "ai" does not fire inside "maintain".
    return re.compile(rf"(?<!\w){re.escape(phrase.strip())}(?!\w)", re.IGNORECASE)


def validate(cfg: dict, ctx: Context) -> list[str]:
    problems: list[str] = []
    if not isinstance(cfg.get("text"), str) or not cfg["text"].strip():
        problems.append('text is required, e.g. text = "{{opener}}"')
    for key, allowed in (("fix", FIXES), ("checks", CHECKS)):
        value = cfg.get(key)
        if value is None:
            continue
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            problems.append(f"{key} must be a list of names")
        else:
            unknown = [v for v in value if v not in allowed]
            if unknown:
                problems.append(f"{key}: unknown {', '.join(unknown)}. Known: {', '.join(allowed)}")
    for key in ("min_words", "max_words", "max_sentences", "opening_words", "phrase_words"):
        value = cfg.get(key)
        if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 1):
            problems.append(f"{key} must be a whole number of at least 1")
    low, high = cfg.get("min_words"), cfg.get("max_words")
    if isinstance(low, int) and isinstance(high, int) and low > high:
        problems.append("min_words is above max_words")
    for key in ("banned", "not_starting", "warn_only"):
        value = cfg.get(key)
        if value is not None and (not isinstance(value, list)
                                  or not all(isinstance(v, str) and v.strip() for v in value)):
            problems.append(f"{key} must be a list of non-empty strings")
    rules = cfg.get("rules")
    if rules is not None:
        if not isinstance(rules, dict):
            problems.append("rules must be a table of name to regular expression")
        else:
            for name, pattern in rules.items():
                if not isinstance(pattern, str):
                    problems.append(f"rules.{name} must be a string")
                    continue
                try:
                    re.compile(pattern)
                except re.error as exc:
                    problems.append(f"rules.{name} is not a valid regular expression: {exc}")
    for key in ("max_same_opening", "max_same_phrase"):
        share = cfg.get(key)
        if share is not None and (isinstance(share, bool) or not isinstance(share, (int, float)) or not 0 < share <= 1):
            problems.append(f"{key} must be a share above 0 and at most 1, e.g. 0.2")
    if cfg.get("on_fail", "blank") not in ("blank", "keep"):
        problems.append('on_fail must be "blank" or "keep"')
    if "duplicates" in cfg and not isinstance(cfg["duplicates"], bool):
        problems.append("duplicates must be true or false")
    if "company" in cfg and not isinstance(cfg["company"], str):
        problems.append('company must be a string, e.g. company = "{{company}}"')
    for key in sorted(set(cfg) - KNOWN_KEYS - RESERVED_KEYS):
        problems.append(f"unknown key {key!r} for a check column")
    return problems


def estimate(cfg: dict, n_rows: int, ctx: Context) -> float:
    return 0.0


# ---------------------------------------------------------------------------
# One row
# ---------------------------------------------------------------------------

def _fix(text: str, cfg: dict) -> tuple[str, list[str]]:
    """Repairs that cannot change what the text says."""
    fixes = _list(cfg, "fix", DEFAULT_FIX)
    applied: list[str] = []

    def apply(name: str, new: str) -> str:
        if new != text:
            applied.append(name)
        return new

    if "whitespace" in fixes:
        # Spaces and tabs only. Line breaks are evidence (an essay has them) and
        # are left for the length check to see.
        text = apply("whitespace", re.sub(r"[ \t]+", " ", text).strip())
    if "preamble" in fixes:
        text = apply("preamble", _PREAMBLE.sub("", text, count=1).strip())
    if "quotes" in fixes and len(text) >= 2 and _QUOTES.get(text[0]) == text[-1]:
        inner = text[1:-1]
        if text[0] not in inner and text[-1] not in inner:
            text = apply("quotes", inner.strip())
    if "em_dash" in fixes:
        text = apply("em_dash", re.sub(r"\s*[—–]\s*", ", ", text))
    return text, applied


def _words(text: str) -> int:
    return len(text.split())


def _sentences(text: str) -> int:
    return len([part for part in _SENTENCE_END.split(text) if part.strip()])


def _check(text: str, cfg: dict) -> list[tuple[str, str]]:
    """Every (flag, note) for one text on its own."""
    issues: list[tuple[str, str]] = []
    lower = text.lower()
    checks = _list(cfg, "checks", DEFAULT_CHECKS)

    if "refusal" in checks:
        hits = [p for p in REFUSAL_PHRASES if p in lower]
        if hits:
            issues.append(("refusal", f"reads as a reply to the prompt, not the text asked for: \"{hits[0]}\""))
    if "preamble" in checks and _PREAMBLE.match(text):
        issues.append(("preamble", "starts with a label instead of the text"))
    if "markdown" in checks and _MARKDOWN.search(text):
        issues.append(("markdown", "contains markdown formatting"))
    if "emoji" in checks and _EMOJI.search(text):
        issues.append(("emoji", "contains an emoji"))
    if "placeholder" in checks and _PLACEHOLDER.search(text):
        issues.append(("placeholder", "contains an unfilled placeholder or merge tag"))
    if "em_dash" in checks and re.search("[—–]", text):
        issues.append(("em_dash", "contains an em or en dash"))

    words = _words(text)
    low, high, most = cfg.get("min_words"), cfg.get("max_words"), cfg.get("max_sentences")
    if isinstance(high, int) and words > high:
        issues.append(("length", f"{words} words, over the {high} limit"))
    elif isinstance(low, int) and words < low:
        issues.append(("length", f"{words} words, under the {low} minimum"))
    if isinstance(most, int):
        sentences = _sentences(text)
        if sentences > most or "\n" in text.strip():
            issues.append(("length", f"{sentences} sentences or more than one line, expected {most}"))

    banned = [p for p in _list(cfg, "banned", []) if isinstance(p, str) and _phrase(p).search(text)]
    if banned:
        issues.append(("banned", f"banned: {', '.join(banned[:5])}"))
    rules = cfg.get("rules")
    if isinstance(rules, dict):
        for name, pattern in rules.items():
            try:
                found = _compiled(pattern).search(text)
            except re.error:
                continue  # reported by validate
            if found:
                issues.append((str(name), f"{name}: \"{found.group(0)[:60]}\""))
    start = re.sub(r"^[\W_]+", "", lower)
    for phrase in _list(cfg, "not_starting", []):
        if isinstance(phrase, str) and start.startswith(phrase.strip().lower()):
            issues.append(("opening", f"starts with \"{phrase.strip()}\""))
            break
    return issues


def _result(text: str, issues: list[tuple[str, str]], cfg: dict, applied: list[str]) -> Result:
    flags = list(dict.fromkeys(flag for flag, _ in issues))  # in order, no repeats
    warn_only = set(_list(cfg, "warn_only", DEFAULT_WARN_ONLY))
    hard = [flag for flag in flags if flag not in warn_only]
    keep = not hard or cfg.get("on_fail", "blank") == "keep"
    return Result(
        value=text if keep else "",
        status=OK if keep else EMPTY,
        fields={"flags": ", ".join(flags), "notes": "; ".join(note for _, note in issues)},
        source="check",
        meta={"flags": flags, "fixed": applied, "words": _words(text)},
    )


def run(cfg: dict, ctx: Context) -> Result:
    try:
        text = str(cfg.get("text") or "")
        if not text.strip():
            return Result.skipped("empty text")
        fixed, applied = _fix(text, cfg)
        if not fixed.strip():
            return Result.skipped("empty text")
        return _result(fixed, _check(fixed, cfg), cfg, applied)
    except Exception as exc:  # run() must never raise
        return Result.fail(f"check failed: {type(exc).__name__}: {exc}", retryable=False)


# ---------------------------------------------------------------------------
# The whole batch
# ---------------------------------------------------------------------------

def _normal(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()


def _opening(text: str, words: int) -> str:
    return " ".join(re.sub(r"[^\w' ]", " ", text.lower().replace("’", "'")).split()[:words])


def _phrases(text: str, words: int) -> set[str]:
    """Every run of ``words`` words in the text, once each, leaving out runs made
    only of common words."""
    tokens = re.sub(r"[^\w' ]", " ", text.lower().replace("’", "'")).split()
    found = set()
    for start in range(len(tokens) - words + 1):
        run = tokens[start:start + words]
        if all(t in PHRASE_STOPWORDS for t in run):
            continue
        found.add(" ".join(run))
    return found


def _company_variants(name: str) -> set[str]:
    """The full name and its first word: copy says "Acme", not "Acme Robotics"."""
    cleaned = re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9 ]", " ", name)).strip()
    found = {cleaned} if len(cleaned) >= 5 else set()
    head = cleaned.split(" ")[0] if cleaned else ""
    if len(head) >= 4:
        found.add(head)
    return {v for v in found if v.lower() not in COMPANY_STOPWORDS}


def _named(text: str, needle: str) -> bool:
    """A company only counts when it appears capitalised inside a sentence. Many
    company names are ordinary nouns, and a capital at the start of a sentence
    says nothing."""
    for match in re.finditer(rf"\b{re.escape(needle)}\b", text, re.IGNORECASE):
        if not match.group(0)[0].isupper():
            continue
        before = text[: match.start()].rstrip()
        if before and before[-1] not in ".!?":
            return True
    return False


def batch(cfgs: list, results: list[Result], ctx: Context) -> list[Result]:
    """Add the flags that only show across rows. ``cfgs[i]`` is row i's rendered
    config, or None where the runner skipped the row. Returns one Result per row."""
    texts: dict[int, tuple[str, list[str]]] = {}
    for i, (cfg, result) in enumerate(zip(cfgs, results)):
        if cfg is None or result.status not in (OK, EMPTY):
            continue
        fixed, applied = _fix(str(cfg.get("text") or ""), cfg)
        if fixed.strip():
            texts[i] = (fixed, applied)
    if not texts:
        return results

    extra: dict[int, list[tuple[str, str]]] = {i: [] for i in texts}

    same = Counter(_normal(text) for text, _ in texts.values())
    for i, (text, _) in texts.items():
        if cfgs[i].get("duplicates", True) and same[_normal(text)] > 1:
            extra[i].append(("duplicate", f"the same text is on {same[_normal(text)]} rows"))

    companies: dict[str, str] = {}
    for i in texts:
        own = str(cfgs[i].get("company") or "").strip()
        for variant in _company_variants(own):
            companies.setdefault(variant, own)
    if companies:
        for i, (text, _) in texts.items():
            own = {v.lower() for v in _company_variants(str(cfgs[i].get("company") or ""))}
            foreign = sorted({original for variant, original in companies.items()
                              if variant.lower() not in own and _named(text, variant)})
            if foreign:
                extra[i].append(("foreign_company", f"names another row's company: {', '.join(foreign[:3])}"))

    opening_words = {i: int(cfgs[i].get("opening_words") or 2) for i in texts}
    openings = Counter(_opening(text, opening_words[i]) for i, (text, _) in texts.items())
    for i, (text, _) in texts.items():
        share = cfgs[i].get("max_same_opening")
        if not isinstance(share, (int, float)) or isinstance(share, bool):
            continue
        opening = _opening(text, opening_words[i])
        count = openings[opening]
        if count >= 3 and count / len(texts) > share:
            extra[i].append(("formulaic", f"{count} of {len(texts)} rows open with \"{opening}\""))

    def _share(i: int, key: str):
        value = cfgs[i].get(key)
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    phrase_sets = {i: _phrases(text, int(cfgs[i].get("phrase_words") or 2))
                   for i, (text, _) in texts.items() if _share(i, "max_same_phrase") is not None}
    phrase_counts = Counter(p for found in phrase_sets.values() for p in found)
    for i, found in phrase_sets.items():
        share = _share(i, "max_same_phrase")
        hits = sorted((p for p in found if phrase_counts[p] >= 3 and phrase_counts[p] / len(texts) > share),
                      key=lambda p: (-phrase_counts[p], p))
        if hits:
            listed = ", ".join(f"\"{p}\" ({phrase_counts[p]})" for p in hits[:3])
            extra[i].append(("repeated_phrase", f"shares phrases with much of the batch, out of {len(texts)} rows: {listed}"))

    out = list(results)
    for i, (text, applied) in texts.items():
        if extra[i]:
            out[i] = _result(text, _check(text, cfgs[i]) + extra[i], cfgs[i], applied)
    return out
