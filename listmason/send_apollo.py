"""Sending a finished run's rows to an Apollo sequence, as contacts.

What it does, and what it guards against. Every step was run on a live Apollo
account with a paused sequence, the largest run 1,050 contacts:
- Before anything is written, the key's account is read back: the sender mailbox
  the profile names must be one of its connected mailboxes, or the key reaches
  another account and nothing is sent. One account per client.
- The sequence is read back too. A send only adds contacts: turning the sequence
  on stays a person's click in Apollo.
- Contacts are created 100 to a call with ``run_dedupe``, so a retry never
  makes a second record for anyone.
- Apollo does not update a contact it already had, so the chosen columns are
  written to those contacts with ``contacts/bulk_update``. Nothing else about
  them changes: names and titles already in Apollo are left as they are.
- Columns go into contact fields matched by name. The sequence's copy uses the
  fields as merge tags, so each column needs a contact field of the same name.
- Enrolling the same people again adds nothing: Apollo skips them, and every
  skip comes back with its reason.

Core fields come from the list's own columns when they are there (email,
first_name, last_name, company_name, job_title, website), with a mapping to
rename any of them, for example company_name from company_clean.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

import httpx

API = "https://api.apollo.io/api/v1"
CHUNK = 100          # contacts per create or update call, Apollo's own limit
ENROLL_CHUNK = 1000  # ids per enrollment call; 1,050 went in one call in testing
CORE = {"email": "email", "first_name": "first_name", "last_name": "last_name",
        "company_name": "organization_name", "job_title": "title", "website": "website_url"}
ALIASES = {
    "company_name": ("company_name", "company"),
    "job_title": ("job_title", "title"),
    "website": ("website", "domain", "homepage"),
}


class SendError(Exception):
    pass


def _headers(key: str) -> dict:
    return {"X-Api-Key": key, "Content-Type": "application/json", "Cache-Control": "no-cache"}


def _scrub(text: str, key: str) -> str:
    return text.replace(key, "[key]") if key else text


def _call(client: httpx.Client, key: str, method: str, path: str, body: dict | None = None,
          done: str = "") -> dict:
    after = f" after {done}" if done else ""
    try:
        response = client.request(method, f"{API}{path}", headers=_headers(key), json=body, timeout=180)
    except httpx.HTTPError as exc:
        raise SendError(f"could not reach Apollo{after}: {type(exc).__name__}. Sending again is safe") from exc
    if response.status_code == 401:
        raise SendError("Apollo refused the key (401). It needs a master API key")
    if response.status_code == 404:
        raise SendError(f"Apollo has no {path.strip('/').split('/')[0].replace('_', ' ').rstrip('s')} with that id (404)")
    if response.status_code == 429:
        raise SendError(f"Apollo's rate limit was reached{after}; wait a minute and send again, it is safe")
    if response.status_code >= 400:
        raise SendError(_scrub(f"Apollo answered {response.status_code}{after}: {response.text[:200]}. "
                               "Sending again is safe", key))
    return response.json()


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(name).lower())


def contact(row: dict, mapping: dict[str, str], variables: list[str]) -> dict:
    """One row as an Apollo contact: core fields, then the chosen columns by name."""
    out: dict[str, Any] = {}
    for field, apollo in CORE.items():
        source = mapping.get(field) or next((c for c in ALIASES.get(field, (field,)) if c in row), None)
        value = str(row.get(source, "") if source else "").strip()
        if value:
            out[apollo] = value
    custom = {name: str(row.get(name, "")).strip() for name in variables}
    custom = {k: v for k, v in custom.items() if v}
    if custom:
        out["fields"] = custom
    return out


def check_target(key: str, mailbox: str, sequence_id: str, variables: list[str],
                 client: httpx.Client | None = None) -> dict:
    """Read back the key's mailbox, the sequence, and the contact fields before anything is sent."""
    if not key:
        raise SendError("no Apollo key: name it in the profile's key, as \"{{env.NAME}}\" (a master API key)")
    if not mailbox or not sequence_id:
        raise SendError("an Apollo send needs the profile's mailbox and the sequence's id")
    own = client is None
    client = client or httpx.Client()
    try:
        accounts = _call(client, key, "GET", "/email_accounts").get("email_accounts") or []
        account = next((a for a in accounts if str(a.get("email", "")).lower() == mailbox.lower()), None)
        if account is None:
            raise SendError(f"the key reaches an Apollo account without the mailbox {mailbox}; nothing was sent")
        if account.get("active") is False:
            raise SendError(f"the mailbox {mailbox} is not active in Apollo; reconnect it first")
        sequence = _call(client, key, "GET", f"/emailer_campaigns/{sequence_id}").get("emailer_campaign") or {}
        fields = _call(client, key, "GET", "/typed_custom_fields").get("typed_custom_fields") or []
    finally:
        if own:
            client.close()
    if sequence.get("archived"):
        raise SendError(f"the sequence \"{sequence.get('name')}\" is archived; choose another")
    by_name = {_norm(f.get("name", "")): f.get("id") for f in fields if f.get("modality") == "contact"}
    found = {v: by_name.get(_norm(v)) for v in variables}
    missing = [v for v, field_id in found.items() if not field_id]
    if missing:
        raise SendError(f"Apollo has no contact field named {', '.join(missing)}: add a long-text contact field "
                        "with that name in Apollo, and use it in the sequence's copy")
    active = bool(sequence.get("active"))
    return {"workspace": {"id": account.get("id"), "name": f"Apollo, {mailbox}"},
            "campaign": {"id": sequence.get("id"), "name": sequence.get("name"), "status": int(active),
                         "status_name": "active" if active else "paused"},
            "mailbox_id": account.get("id"), "fields": found}


def send(contacts: list[dict], key: str, sequence_id: str, target: dict,
         client: httpx.Client | None = None) -> dict:
    """Create or find each contact, write the chosen fields, and add them all to the sequence."""
    fields: dict[str, str] = target.get("fields") or {}
    records: dict[str, dict] = {}
    for c in contacts:  # one record per address; the first row wins
        email = str(c.get("email", "")).strip().lower()
        if email and email not in records:
            body = {k: v for k, v in c.items() if k != "fields"}
            typed = {fields[k]: v for k, v in (c.get("fields") or {}).items() if fields.get(k)}
            if typed:
                body["typed_custom_fields"] = typed
            records[email] = body
    rows = list(records.values())
    ids: list[str] = []
    updates: list[dict] = []
    created = 0
    own = client is None
    client = client or httpx.Client()
    try:
        for start in range(0, len(rows), CHUNK):
            answer = _call(client, key, "POST", "/contacts/bulk_create",
                           {"contacts": rows[start:start + CHUNK], "run_dedupe": True},
                           done=f"{len(ids)} contacts were created or found")
            for c in answer.get("created_contacts") or []:
                ids.append(c["id"])
                created += 1
            for c in answer.get("existing_contacts") or []:
                ids.append(c["id"])
                typed = records.get(str(c.get("email", "")).lower(), {}).get("typed_custom_fields")
                if typed:
                    updates.append({"id": c["id"], "typed_custom_fields": typed})
        for start in range(0, len(updates), CHUNK):
            _call(client, key, "POST", "/contacts/bulk_update", {"contact_attributes": updates[start:start + CHUNK]},
                  done=f"{len(ids)} contacts were created or found")
        enrolled, skipped = 0, {}
        for start in range(0, len(ids), ENROLL_CHUNK):
            answer = _call(client, key, "POST", f"/emailer_campaigns/{sequence_id}/add_contact_ids",
                           {"emailer_campaign_id": sequence_id, "contact_ids": ids[start:start + ENROLL_CHUNK],
                            "send_email_from_email_account_id": target["mailbox_id"]},
                           done=f"{enrolled} contacts were added to the sequence")
            enrolled += len(answer.get("contacts") or [])
            skipped.update(answer.get("skipped_contact_ids") or {})
    finally:
        if own:
            client.close()
    return {"total": len(rows), "created": created, "found": len(ids) - created, "updated": len(updates),
            "enrolled": enrolled, "skipped": len(skipped), "skip_reasons": dict(Counter(skipped.values())),
            "contact_ids": ids}
