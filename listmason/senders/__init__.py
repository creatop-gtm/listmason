"""Sending tools, one plug-in each.

A sending tool is one Python file: the ones ListMason ships are here, and your
own go in ``~/.listmason/senders/`` (``LISTMASON_HOME`` moves it), where an
update never overwrites them. A file of yours with a shipped name replaces it.

The rules every send keeps are not in the plug-ins but in ``app_server``:
nothing goes without the owner's words, the key's account is read back and must
be the one the table names, rejected rows stay out, only an email check's safe
rows go unless the sender says otherwise, and every send is logged with the run.
A plug-in only says how to talk to its tool.

A plug-in module defines:

    NAME = "smartlead"           the section in _send.toml: [smartlead.ACCOUNT]
    LABEL = "Smartlead"          how people write it
    CAMPAIGN = "campaign"        what the tool calls the thing rows go into
    CONTACT = "lead"             what it calls a person in it
    ID_FIELD = "email"           the field a record must have to be sent (HeyReach: "profile_url")
    ACCOUNT_KEYS = {...}         what an account in _send.toml names, a sentence each; always "key"
    CAMPAIGN_HINT = "..."        where to find a campaign's id
    VARIABLES_HINT = "..."       what the chosen columns become in the tool
    NOTES = "..."                how it treats duplicates, in one sentence for the send dialog
    TESTED = "2026-12-20"        the day it was last run live; "" until then
    SendError                    an exception class (or use senders.SendError)

    def record(row, mapping, variables) -> dict
        One row as the tool takes it. ``mapping`` renames fields (company_name
        from company_clean); ``variables`` are the columns sent for the copy.
    def check(key, account, campaign, variables) -> dict
        Read only. Proves the key reaches the account _send.toml names and reads
        the campaign; raises SendError if not. Returns at least
        {"workspace": {"id", "name"}, "campaign": {"id", "name", "status", "status_name"}},
        plus anything send needs.
    def send(records, key, campaign, target, options) -> dict
        Adds them. Must be safe to run twice. Returns at least
        {"added": int, "summary": "one sentence", "ids": [...]}; other counts are kept in the log.
"""

from __future__ import annotations

import importlib
import importlib.util
from pathlib import Path

SHIPPED = Path(__file__).parent
FIRST = ("apollo", "instantly")
REQUIRED = ("NAME", "LABEL", "record", "check", "send")


class SendError(Exception):
    pass


def user_dir() -> Path:
    from listmason import env
    return env.home() / "senders"


def _files() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for folder in (SHIPPED, user_dir()):
        if folder.is_dir():
            for path in sorted(folder.glob("*.py")):
                if not path.name.startswith("_"):
                    found[path.stem] = path
    return found


_loaded: dict[Path, tuple[float, object]] = {}


def _import(path: Path):
    mtime = path.stat().st_mtime
    hit = _loaded.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    if path.parent == SHIPPED:
        module = importlib.import_module(f"listmason.senders.{path.stem}")
    else:
        spec = importlib.util.spec_from_file_location(f"listmason_sender_{path.stem}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # a file the person put in their own folder
    _loaded[path] = (mtime, module)
    return module


def problems(module) -> list[str]:
    out = [f"{module.__name__}: missing {name}" for name in REQUIRED if not hasattr(module, name)]
    if hasattr(module, "ACCOUNT_KEYS") and "key" not in module.ACCOUNT_KEYS:
        out.append(f"{module.__name__}: ACCOUNT_KEYS must name key")
    return out


def registry() -> dict:
    """Every sending tool that loads cleanly, Apollo and Instantly first. One that fails
    to load is left out and reported by `broken()`."""
    out = {}
    for name, path in sorted(_files().items(), key=lambda kv: (kv[0] not in FIRST, FIRST.index(kv[0]) if kv[0] in FIRST else 0, kv[0])):
        try:
            module = _import(path)
        except Exception:
            continue
        if not problems(module):
            out[module.NAME] = module
    return out


def broken() -> dict[str, str]:
    """Plug-ins that did not load, with the reason, for `listmason senders`."""
    out = {}
    for name, path in _files().items():
        try:
            module = _import(path)
        except Exception as exc:
            out[name] = f"{type(exc).__name__}: {exc}"
            continue
        if problems(module):
            out[name] = "; ".join(problems(module))
    return out


def load(name: str):
    found = registry()
    if name not in found:
        raise SendError(f"no sending tool called {name!r}. Known: {', '.join(found)}")
    return found[name]


def errors(module) -> tuple:
    """The exception classes a plug-in raises for a refused send."""
    own = getattr(module, "SendError", SendError)
    return (SendError, own) if own is not SendError else (SendError,)


def info(module) -> dict:
    return {"name": module.NAME, "label": module.LABEL, "campaign": getattr(module, "CAMPAIGN", "campaign"),
            "contact": getattr(module, "CONTACT", "lead"), "id_field": getattr(module, "ID_FIELD", "email"),
            "account_keys": dict(getattr(module, "ACCOUNT_KEYS", {"key": "the API key"})),
            "campaign_hint": getattr(module, "CAMPAIGN_HINT", ""), "variables_hint": getattr(module, "VARIABLES_HINT", ""),
            "notes": getattr(module, "NOTES", ""), "tested": getattr(module, "TESTED", ""),
            "source": "shipped" if Path(getattr(module, "__file__", "")).parent == SHIPPED else "yours"}


SKELETON = '''"""{label}: a ListMason sending plug-in, written from its API docs.

See listmason/senders/__init__.py for what each part must do, and apollo.py and
instantly.py beside it for complete ones. Test it with `listmason send TABLE --to {name}.ACCOUNT`
(a plan: nothing is sent) before sending anything with the owner's words.
"""

from __future__ import annotations

import httpx

from listmason.senders import SendError

NAME = "{name}"
LABEL = "{label}"
CAMPAIGN = "campaign"
CONTACT = "lead"
ID_FIELD = "email"
ACCOUNT_KEYS = {{"key": "the API key, as \\"{{{{env.{env}}}}}\\""}}
CAMPAIGN_HINT = "the end of the campaign page's address in {label}"
VARIABLES_HINT = "Columns sent as custom variables (merge tags in the copy)"
NOTES = "How {label} treats people already in the campaign, in one sentence."
TESTED = ""
API = "https://api.example.com/v1"


def record(row: dict, mapping: dict, variables: list) -> dict:
    get = lambda field, *names: str(row.get(mapping.get(field) or next((n for n in (field, *names) if n in row), ""), "")).strip()
    out = {{"email": get("email"), "first_name": get("first_name"), "last_name": get("last_name"),
           "company_name": get("company_name", "company")}}
    out["variables"] = {{v: str(row.get(v, "")).strip() for v in variables if str(row.get(v, "")).strip()}}
    return {{k: v for k, v in out.items() if v}}


def check(key: str, account: dict, campaign: str, variables: list) -> dict:
    if not key:
        raise SendError("no {label} key: name it in the account's key, as \\"{{{{env.NAME}}}}\\"")
    raise SendError("check() is not written yet: read the account and the campaign back from {label}")


def send(records: list, key: str, campaign: str, target: dict, options: dict) -> dict:
    raise SendError("send() is not written yet")
'''


def new_file(name: str) -> Path:
    import re
    name = re.sub(r"[^a-z0-9_]+", "_", name.strip().lower()).strip("_")
    if not name:
        raise SendError("a sending tool needs a name, e.g. smartlead")
    path = user_dir() / f"{name}.py"
    if path.exists():
        raise SendError(f"{path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    label = name.replace("_", " ").title()
    path.write_text(SKELETON.format(name=name, label=label, env=f"{name.upper()}_API_KEY"), encoding="utf-8")
    return path
