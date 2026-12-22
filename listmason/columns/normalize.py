"""The ``normalize`` column type: a company name the way a person writes it in an email.

Lists carry names as a registry holds them: "Norvale Plastics, Inc.",
"SUMMIT EQUIPMENT LLC", "Riverton Civic League (RCL)". An opener that says
"Norvale Plastics, Inc." reads like a mail merge. This turns them into
"Norvale Plastics", "Summit Equipment", "Riverton Civic League".

No model and no call: fixed rules, so it is free and gives the same answer every
time. The rules were taken from what Clay's "Normalize Company Name" did on
three real tables (2,479 names), and measured against its answers there.
"""

from __future__ import annotations

import re

from .base import RESERVED_KEYS, Context, Result

TYPE = "normalize"
DEFAULT_WORKERS = 8

DOC = """
text      (required) the name to clean, e.g. "{{company}}". Empty skips the row.
kind      "company" (default, and the only one so far).
outputs   value = the name as a person would write it: legal endings (Inc., LLC, Corp., Ltd, Company,
          Corporation, and the like) removed from the end, a trailing bracket such as "(LUL)" removed,
          "ABC - Long Name" shortened to "ABC", a tagline or owner after the name removed ("Name: what it does",
          "Name, a division of X", "Name powered by X", "Name by X Y"), and an all-capitals name written in
          normal capitals (short acronyms stay as they are). Free, no model.
""".strip()

KNOWN_KEYS = {"text", "kind"}

# Endings that say what kind of entity it is, not what it is called. Matched at
# the end only, and removed one at a time, so "Mercer Company, Inc." loses both.
_LEGAL = [
    "incorporated", "inc", "llc", "l.l.c", "ltd", "limited", "corp", "corporation", "co", "company",
    "plc", "llp", "lp", "l.p", "gmbh", "ag", "sa", "s.a", "bv", "b.v", "nv", "pty", "pvt", "srl", "s.r.l",
    "pllc", "pc", "p.c", "oü",
]
_LEGAL_END = re.compile(r"[\s,]+(?:" + "|".join(re.escape(x) for x in _LEGAL) + r")\.?\s*$", re.IGNORECASE)
_BRACKET_END = re.compile(r"\s*\([^()]*\)\s*$")
_ACRONYM_LEAD = re.compile(r"^([A-Z][A-Z0-9&]{1,7})\s+[-–—:]\s+\S")
# "KR Plastics - Total Display Solution", "Tablo: Restaurant Inventory": the name, then a tagline.
_TAGLINE = re.compile(r"\s+[-–—|]\s+|:\s+")
# Who owns or runs the product, said after its name: "scanNext, a division of Digital Ledger",
# "Bay4D powered by Auto Margin Masters", "xyPOS by Xy Global Systems". A bare "by" only counts
# written small and with two or more words after it, so "Maps by Hand" and "Stand By Me" keep their names.
_OWNER = re.compile(r"(?:,\s+an?\s+\S.*|\s+powered\s+by\s+\S.*)$", re.IGNORECASE)
_BY_OWNER = re.compile(r"\s+by\s+[A-Z]\S*\s+\S.*$")
# A bare "by" only follows a product-style name: a capital inside a word, two capitals together,
# or a digit ("xyPOS", "TRACSERV", "Bay4D"). "Byte by Byte Computer Consulting" is a name.
_PRODUCT = re.compile(r"[a-z][A-Z]|[A-Z]{2}|\d")
# A word before a colon that labels the entry rather than naming it: "LEGACY: Apex Ledger Solutions".
_LABELS = {"legacy", "formerly", "dba", "now", "acquired", "closed", "new"}
_MARKS = re.compile(r"[®™©\u200b\u200c\u200d\ufeff]")
_DOMAIN_END = re.compile(r"\.(?:com|net|org|io|co|ai|us)$", re.IGNORECASE)
_SMALL = {"and", "of", "the", "for", "in", "on", "at", "to", "a", "an", "by", "&"}
# Short all-capital words keep their capitals when an all-capital name is fixed.
_KEEP_UPPER = 4


def validate(cfg: dict, ctx: Context) -> list[str]:
    problems = []
    if not isinstance(cfg.get("text"), str) or not cfg["text"].strip():
        problems.append('text is required, e.g. text = "{{company}}"')
    if cfg.get("kind", "company") != "company":
        problems.append('kind must be "company"')
    for key in sorted(set(cfg) - KNOWN_KEYS - RESERVED_KEYS):
        problems.append(f"unknown key {key!r} for a normalize column")
    return problems


def estimate(cfg: dict, n_rows: int, ctx: Context) -> float:
    return 0.0


def _fix_capitals(name: str) -> str:
    letters = [c for c in name if c.isalpha()]
    if not letters or not all(c.isupper() for c in letters) or len(letters) <= _KEEP_UPPER:
        return name
    words = []
    for i, word in enumerate(name.split(" ")):
        bare = re.sub(r"[^A-Za-z]", "", word)
        if i and bare.lower() in _SMALL:
            words.append(word.lower())
        elif bare and len(bare) <= 3:
            words.append(word)  # most likely an acronym: JMS, PNA, USA
        else:
            words.append(word[:1] + word[1:].lower())
    return " ".join(words)


def company(name: str) -> str:
    """The cleaned name. Never returns less than one word of the original."""
    text = re.sub(r"\s+", " ", _MARKS.sub("", name or "")).strip().strip(",;").strip()
    if not text:
        return ""
    lead = _ACRONYM_LEAD.match(text)
    if lead:
        text = lead.group(1)
    else:
        # A trailing bracket goes first, so a colon or a "by" inside it is never read as a tagline.
        text = _BRACKET_END.sub("", text).strip() or text
        head = _TAGLINE.split(text, maxsplit=1)[0].strip()
        if len(head) >= 2 and head.lower() not in _LABELS:
            text = head
        head = _OWNER.sub("", text).strip()
        by = _BY_OWNER.search(head)
        if by and _PRODUCT.search(head[: by.start()]):
            head = head[: by.start()].strip()
        head = head.rstrip("-–—:,").strip()
        if len(head) >= 2:
            text = head
    ending = _DOMAIN_END.search(text) if " " not in text else None
    # "PartsDepot.com" is PartsDepot, but "Go.AI" is the brand: an ending in
    # capitals, or one that would leave two letters, stays.
    if ending and not ending.group(0)[1:].isupper() and len(text) - len(ending.group(0)) > 2:
        text = text[: ending.start()]
    while True:
        shorter = _BRACKET_END.sub("", text).strip()
        shorter = _LEGAL_END.sub("", shorter).strip().rstrip(",").strip()
        shorter = re.sub(r"\s*(?:&|\band)$", "", shorter).strip()  # "Smith & Co." is "Smith"
        if shorter == text or not shorter:
            break
        text = shorter
    return _fix_capitals(text)


def run(cfg: dict, ctx: Context) -> Result:
    try:
        text = str(cfg.get("text") or "")
        if not text.strip():
            return Result.skipped("empty text")
        cleaned = company(text)
        return Result.ok(cleaned, source="normalize") if cleaned else Result.empty(source="normalize")
    except Exception as exc:  # run() must never raise
        return Result.fail(f"normalize failed: {type(exc).__name__}: {exc}", retryable=False)
