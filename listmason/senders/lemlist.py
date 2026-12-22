"""lemlist: leads added to a campaign, columns as custom variables. Run live on 2026-12-22
with a draft campaign on a trial account.

What it does, and what it guards against:
- Before anything is sent, the key's team is read back and must be the one the
  account names: one team per client.
- One call per lead, the only way lemlist takes them, paced under its limit of
  20 calls in 2 seconds.
- lemlist never updates a lead: one already in the campaign is refused, so
  sending the same rows twice adds nobody twice. With skip_if_in_workspace (the
  default) a person who is a lead in another campaign is refused too.
- A lead shares its contact and company with the rest of the lemlist account,
  and the values sent replace theirs. Empty ones are never sent, so nothing
  is cleared.
- lemlist's paid extras (find an email, a phone, verify) stay off.
"""

from __future__ import annotations

import re
import time

import httpx

from listmason.senders import SendError

NAME = "lemlist"
LABEL = "lemlist"
CAMPAIGN = "campaign"
CONTACT = "lead"
ID_FIELD = "email"
ACCOUNT_KEYS = {"key": "an API key, as \"{{env.LEMLIST_API_KEY}}\"", "team": "the team's id (tea_...), read back before a send",
                "name": "how the account is shown"}
CAMPAIGN_HINT = "the cam_... part of the campaign page's address in lemlist"
VARIABLES_HINT = "Columns sent as custom variables (merge tags in the copy)"
NOTES = "Leads already in the campaign, or in another one, are skipped; a contact lemlist already has takes the values sent"
TESTED = "2026-12-22"

API = "https://api.lemlist.com/api"
PACE = 0.125   # seconds between leads: 8 a second, under the limit of 10
TRIES = 5
CORE = {"email": ("email",), "firstName": ("first_name",), "lastName": ("last_name",),
        "companyName": ("company_name", "company"), "jobTitle": ("job_title", "title"),
        "companyDomain": ("website", "domain", "homepage"), "phone": ("phone",),
        "linkedinUrl": ("linkedin_url", "linkedin")}
# Names lemlist keeps for itself: a column called one of these would change the record, not the copy.
RESERVED = {*CORE, "crmId", "contactId", "picture"}


def variable_name(column: str) -> str:
    """A column's name as lemlist keeps it: letters, digits, _, -, #, and spaces."""
    return re.sub(r"[^A-Za-z0-9_\-# ]", "_", column).strip() or column


def _call(client: httpx.Client, key: str, method: str, path: str, *, params: dict | None = None,
          body: dict | None = None, done: str = "") -> httpx.Response:
    """One request, tried again when lemlist is busy. Refusals of the whole send raise."""
    after = f" after {done}" if done else ""
    for attempt in range(1, TRIES + 1):
        try:
            response = client.request(method, f"{API}{path}", auth=("", key), params=params, json=body, timeout=60)
        except httpx.HTTPError as exc:
            if attempt < TRIES:
                time.sleep(attempt)
                continue
            raise SendError(f"could not reach lemlist{after}: {type(exc).__name__}. Sending again is safe") from exc
        if (response.status_code == 429 or response.status_code >= 500) and attempt < TRIES:
            try:
                wait = float(response.headers.get("Retry-After") or attempt)
            except ValueError:
                wait = attempt
            time.sleep(min(max(wait, 0), 30))
            continue
        break
    if response.status_code == 401:
        raise SendError(f"lemlist refused the key (401){after}")
    if response.status_code == 404:
        raise SendError(f"lemlist has no campaign with that id (404){after}")
    if response.status_code in (402, 403, 429) or response.status_code >= 500:
        text = response.text[:200].replace(key, "[key]")
        raise SendError(f"lemlist answered {response.status_code}{after}: {text}. Sending again is safe")
    return response


def record(row: dict, mapping: dict, variables: list) -> dict:
    out: dict = {}
    for field, names in CORE.items():
        source = mapping.get(names[0]) or next((n for n in names if n in row), None)
        value = str(row.get(source, "") if source else "").strip()
        if value:
            out[field] = value
    custom = {name: str(row.get(name, "")).strip() for name in variables}
    custom = {k: v for k, v in custom.items() if v}
    if custom:
        out["variables"] = custom
    return out


def check(key: str, account: dict, campaign: str, variables: list, client: httpx.Client | None = None) -> dict:
    if not key:
        raise SendError("no lemlist key: name it in the account's key, as \"{{env.LEMLIST_API_KEY}}\"")
    wanted = str(account.get("team") or "").strip()
    if not wanted or not campaign:
        raise SendError("a lemlist send needs the account's team (tea_...) and the campaign's id (cam_...)")
    names = [variable_name(v) for v in variables]
    # companyIndustry and the like are the company's own record, shared by everybody there;
    # company_note, with an underscore, stays on the lead (checked live).
    taken = [v for v, name in zip(variables, names) if name in RESERVED or re.match(r"company[A-Z]", name)]
    if taken:
        raise SendError(f"lemlist keeps the name {', '.join(taken)} for itself: rename the column")
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise SendError(f"two columns would both be called {', '.join(twice)} in lemlist: rename one")
    own = client is None
    client = client or httpx.Client()
    try:
        team = _call(client, key, "GET", "/team").json()
        if str(team.get("_id")) != wanted:
            raise SendError(f"the key reaches the lemlist team \"{team.get('name')}\" ({team.get('_id')}), not the one "
                            f"this account names ({wanted}); nothing was sent")
        response = _call(client, key, "GET", f"/campaigns/{campaign}")
        if response.status_code >= 400:
            raise SendError(f"lemlist could not read the campaign: {response.text[:200].replace(key, '[key]')}")
        found = response.json()
    finally:
        if own:
            client.close()
    status = str(found.get("status") or "")
    if status == "archived":
        raise SendError(f"the campaign \"{found.get('name')}\" is archived; choose another")
    return {"workspace": {"id": wanted, "name": team.get("name") or account.get("name") or wanted},
            "campaign": {"id": found.get("_id"), "name": found.get("name"), "status": status, "status_name": status}}


def send(records: list, key: str, campaign: str, target: dict, options: dict, client: httpx.Client | None = None) -> dict:
    params = {"updateStrategy": "overwriteIgnoreEmpty"}
    if options.get("skip_if_in_workspace", True):
        params["deduplicate"] = "true"
    ids: list[dict] = []
    in_campaign = elsewhere = 0
    refused: list[dict] = []
    seen: set[str] = set()
    own = client is None
    client = client or httpx.Client()
    try:
        for item in records:
            email = item["email"].lower()
            if email in seen:  # one lead per address; the first row wins
                continue
            seen.add(email)
            body = {k: v for k, v in item.items() if k != "variables"}
            body.update({variable_name(k): v for k, v in (item.get("variables") or {}).items()})
            started = time.monotonic()
            response = _call(client, key, "POST", f"/campaigns/{campaign}/leads/", params=params, body=body,
                             done=f"{len(ids)} leads were added")
            text = response.text
            if response.status_code < 300:
                ids.append({"id": response.json().get("_id"), "email": item["email"]})
            elif "LEAD_ALREADY_IN_OTHER_CAMPAIGN" in text or "other campaign" in text.lower():
                elsewhere += 1
            elif "LEAD_ALREADY_IN_CAMPAIGN" in text or "already in the campaign" in text.lower():
                in_campaign += 1
            else:  # this person only: a bad address, or one that unsubscribed
                refused.append({"email": item["email"], "reason": text[:200].replace(key, "[key]")})
            time.sleep(max(0.0, PACE - (time.monotonic() - started)))
    finally:
        if own:
            client.close()
    summary = (f"{len(ids)} added, {in_campaign} already in the campaign, {elsewhere} already in another campaign, "
               f"{len(refused)} refused")
    if refused:
        summary += f" (first: {refused[0]['reason'][:80]})"
    return {"added": len(ids), "already_in_campaign": in_campaign, "in_another_campaign": elsewhere,
            "refused": refused, "ids": ids, "summary": summary}
