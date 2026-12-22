"""Whether a newer ListMason is out, and whether the person has been welcomed.

The update notice is off until the person switches it on in the app.

When it is on, the app asks GitHub for the list of releases, at most once a day. Nothing about
the person, their tables, or this copy goes with the question. It only says that there is a new
version: updating stays theirs to do.
"""

from __future__ import annotations

import json
import re
import time

import httpx

from . import __version__, env

REPO = "https://github.com/creatop-gtm/listmason"
RELEASES = "https://api.github.com/repos/creatop-gtm/listmason/releases?per_page=20"
DAY, RETRY = 24 * 3600, 3600  # after a check that failed, try again in an hour


def _file():
    return env.home() / "updates.json"


def _read() -> dict:
    try:
        saved = json.loads(_file().read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(saved: dict) -> None:
    _file().parent.mkdir(parents=True, exist_ok=True)
    _file().write_text(json.dumps(saved), encoding="utf-8")


def order(version: str) -> tuple | None:
    """A version as something to compare: "v0.1.0-alpha.1" and "0.1.0a1" are the same one, and an
    alpha comes before a beta, a release candidate, and the finished version. None if it is not one."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)(?:\.(\d+))?(?:[-.]?(alpha|beta|rc|a|b)[-.]?(\d+)?)?", version.strip().lower())
    if not m:
        return None
    stage = {"a": 0, "b": 1, "r": 2}[m[4][0]] if m[4] else 3
    return int(m[1]), int(m[2]), int(m[3] or 0), stage, int(m[5] or 0)


def _newest() -> dict:
    """The newest published release, as {tag, url}; {} when there is none."""
    answer = httpx.get(RELEASES, timeout=6, headers={"Accept": "application/vnd.github+json", "User-Agent": "listmason"})
    answer.raise_for_status()
    found = [(order(str(r.get("tag_name") or "")), r) for r in answer.json() if not r.get("draft")]
    found = [(o, r) for o, r in found if o]
    if not found:
        return {}
    release = max(found, key=lambda pair: pair[0])[1]
    url = str(release.get("html_url") or "")
    return {"tag": release["tag_name"], "url": url if url.startswith(REPO + "/") else REPO + "/releases"}


def state() -> dict:
    """What the app shows. Asks GitHub only when the person switched it on and a day has passed."""
    saved = _read()
    on = saved.get("on") is True
    if on and not 0 <= time.time() - saved.get("asked", 0) < (RETRY if saved.get("failed") else DAY):
        try:
            saved.update(newest=_newest(), failed=False)
        except (httpx.HTTPError, ValueError, AttributeError, TypeError):
            saved["failed"] = True
        saved["asked"] = time.time()
        _write(saved)
    newest = saved.get("newest") or {}
    newer = on and (order(newest.get("tag", "")) or ()) > (order(__version__) or ())
    return {"version": __version__, "on": on, "failed": on and saved.get("failed") is True,
            "newer": newest["tag"].lstrip("v") if newer else "", "url": newest["url"] if newer else "",
            "welcome": saved.get("welcomed") is not True}


def switch(on: bool) -> dict:
    """On asks GitHub at once; off forgets what it said."""
    _write({"on": bool(on), "welcomed": _read().get("welcomed") is True})
    return state()


def welcomed() -> dict:
    """The first-time window was closed: it is not shown again on this computer."""
    _write({**_read(), "welcomed": True})
    return state()
