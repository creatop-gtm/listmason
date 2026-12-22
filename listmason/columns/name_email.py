"""The ``name_email`` column type: does the email address belong to the person named?

A list joins a person to an address, and the join is sometimes wrong: the
address is a shared inbox, a colleague's, or the person who held the job before.
An opener that says "Hi Sarah" to mike.jones@ reads as a mail merge gone wrong.
This compares the address's local part (before the @) with the first and last
name and says how well they agree.

No model and no call: fixed rules, free, the same answer every time.
"""

from __future__ import annotations

import re
import unicodedata

from .base import RESERVED_KEYS, Context, Result

TYPE = "name_email"
DEFAULT_WORKERS = 8
FIELDS = ("reason",)

DOC = """
email       (required) the address, e.g. "{{email}}". Empty skips the row.
first_name  the first name, e.g. "{{first_name}}"
last_name   the last name, e.g. "{{last_name}}"
outputs     value = match | partial | generic | no match; <name>_reason says why.
            match: the first or last name is in the address (jane.doe@, jdoe@, doe.j@, jane@).
            partial: only initials agree (jd@, jd2@).
            generic: a shared inbox (info@, sales@, hello@, office@ and the like).
            no match: none of these; often a colleague's address or an old one.
            Accents are ignored, so José matches jose@. Free, no model.
""".strip()

KNOWN_KEYS = {"email", "first_name", "last_name"}

GENERIC = {
    "info", "sales", "contact", "contactus", "hello", "hi", "admin", "support", "office", "team", "hr",
    "marketing", "accounts", "accounting", "billing", "help", "enquiries", "enquiry", "inquiries", "inquiry",
    "careers", "jobs", "noreply", "no-reply", "press", "media", "mail", "service", "services", "general",
    "reception", "frontdesk", "orders", "partners", "partnerships", "business", "operations", "ops",
}


def validate(cfg: dict, ctx: Context) -> list[str]:
    problems = []
    if not isinstance(cfg.get("email"), str) or not cfg["email"].strip():
        problems.append('email is required, e.g. email = "{{email}}"')
    if not cfg.get("first_name") and not cfg.get("last_name"):
        problems.append('give first_name or last_name, e.g. first_name = "{{first_name}}"')
    for key in sorted(set(cfg) - KNOWN_KEYS - RESERVED_KEYS):
        problems.append(f"unknown key {key!r} for a name_email column")
    return problems


def estimate(cfg: dict, n_rows: int, ctx: Context) -> float:
    return 0.0


def _plain(text: str) -> str:
    """Lowercase letters only, accents taken off: "José-Luis" -> "joseluis"."""
    folded = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z]", "", folded.lower())


# Short forms that do not start like the name they stand for.
NICKNAMES = {
    "mike": "michael", "jim": "james", "jimmy": "james", "bill": "william", "will": "william",
    "bob": "robert", "rob": "robert", "rick": "richard", "dick": "richard", "tony": "anthony",
    "liz": "elizabeth", "beth": "elizabeth", "betsy": "elizabeth", "kate": "katherine", "kathy": "katherine",
    "katie": "katherine", "jack": "john", "chuck": "charles", "charlie": "charles", "peggy": "margaret",
    "maggie": "margaret", "meg": "margaret", "ted": "edward", "ned": "edward", "hank": "henry",
    "sandy": "alexandra", "sasha": "alexander", "bobby": "robert", "billy": "william", "jen": "jennifer",
    "sue": "susan", "andy": "andrew", "drew": "andrew", "nick": "nicholas", "pat": "patrick",
}


def judge(email: str, first: str, last: str) -> tuple[str, str]:
    """(verdict, reason)."""
    local = (email or "").strip().lower().split("@", 1)[0]
    letters = _plain(local)
    f, l = _plain(first), _plain(last)
    # A first name of several words ("Mary Ann"): any word of it counts.
    firsts = [w for w in (_plain(x) for x in re.split(r"[\s-]+", first or "")) if w] or ([f] if f else [])
    lasts = [w for w in (_plain(x) for x in re.split(r"[\s-]+", last or "")) if w] or ([l] if l else [])
    if local in GENERIC or letters in GENERIC:
        return "generic", f"{local}@ is a shared inbox"
    for name in lasts:
        if len(name) >= 2 and name in letters:
            return "match", f"the last name {name} is in {local}@"
    for name in firsts:
        if len(name) >= 2 and name in letters:
            return "match", f"the first name {name} is in {local}@"
    token = _plain(re.split(r"[._+\-\d]", local)[0])
    for name in firsts:
        # A short form: steve for Steven, matt for Matthew, joshl for Joshua L.
        if len(token) >= 2 and len(name) >= 3 and (name.startswith(token) or token[:3] == name[:3]):
            return "match", f"{token} is a short form of the first name {name}"
        if NICKNAMES.get(token) == name or any(token.startswith(k) and v == name for k, v in NICKNAMES.items()):
            return "match", f"{token} is a usual short form of {name}"
    for name in lasts:
        # An initial and the start of the last name: eglas for E. Glasbrenner.
        if f and len(letters) >= 5 and letters[0] == f[0] and len(name) >= 4 and name.startswith(letters[1:5]):
            return "match", f"the first initial and the last name agree: {local}@"
    if f and l:
        initials = f[0] + l[0]
        bare = re.sub(r"\d+$", "", letters)
        if bare in (initials, l[0] + f[0]) or bare.startswith(initials) and len(bare) <= 4 \
                or len(bare) == 3 and bare[0] == f[0] and bare[-1] == l[0] \
                or bare == f[:2] + l[0]:
            return "partial", f"only the initials agree: {local}@"
        if bare[:1] == f[0]:
            return "partial", f"the first initial agrees, the rest does not: {local}@ (a changed last name, or someone else)"
    named = " ".join(x for x in (first, last) if x).strip()
    return "no match", f"{local}@ does not look like {named}"


def run(cfg: dict, ctx: Context) -> Result:
    try:
        email = str(cfg.get("email") or "").strip()
        if not email or "@" not in email:
            return Result.skipped("no email address")
        first, last = str(cfg.get("first_name") or ""), str(cfg.get("last_name") or "")
        if not _plain(first) and not _plain(last):
            return Result.skipped("no name to compare")
        verdict, reason = judge(email, first, last)
        return Result.ok(verdict, fields={"reason": reason}, source="name_email")
    except Exception as exc:  # run() must never raise
        return Result.fail(f"name_email failed: {type(exc).__name__}: {exc}", retryable=False)
