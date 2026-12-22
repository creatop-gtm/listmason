"""Sending a finished run's rows to Instantly, as leads in a campaign.

What it does, and what it guards against, each from Instantly's documentation or
from notes made while running it against the API:
- One call per 1,000 leads to ``POST /api/v2/leads/add``, the bulk endpoint.
- Every call carries an idempotency key made from the campaign and the chunk's
  emails, so sending the same rows twice never adds them twice.
- Before anything is sent, the key's workspace is read back and must be the one
  the table names: one workspace per client, and a wrong key would put one
  client's leads in another's workspace.
- Leads already anywhere in the workspace are skipped unless told otherwise.
- Instantly's edge refuses Python's default User-Agent, so a plain one is sent.
- Custom variables go inside ``custom_variables``; at the top level they would be
  dropped without an error.

Core fields come from the list's own columns when they are there (email,
first_name, last_name, company_name, website, job_title, phone), with a mapping
to rename any of them, for example company_name from company_clean.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import httpx

API = "https://api.instantly.ai/api/v2"
CHUNK = 1000
CORE = ("email", "first_name", "last_name", "company_name", "website", "job_title", "phone", "personalization")
# A list's own headers that mean a core field, when no mapping says otherwise.
ALIASES = {
    "company_name": ("company_name", "company"),
    "job_title": ("job_title", "title"),
    "website": ("website", "domain", "homepage"),
}
CAMPAIGN_STATUS = {0: "draft", 1: "active", 2: "paused", 3: "completed", 4: "running subsequences",
                   -99: "suspended", -1: "accounts unhealthy", -2: "bounce protected"}


class SendError(Exception):
    pass


def _headers(key: str) -> dict:
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "curl/8.7.1"}


def _scrub(text: str, key: str) -> str:
    return text.replace(key, "[key]") if key else text


def _get(client: httpx.Client, key: str, path: str) -> dict:
    try:
        response = client.get(f"{API}{path}", headers=_headers(key), timeout=30)
    except httpx.HTTPError as exc:
        raise SendError(f"could not reach Instantly: {type(exc).__name__}") from exc
    if response.status_code == 401:
        raise SendError("Instantly refused the key (401)")
    if response.status_code == 404:
        raise SendError(f"Instantly has no {path.rsplit('/', 2)[-2]} with that id (404)")
    if response.status_code >= 400:
        raise SendError(_scrub(f"Instantly answered {response.status_code}: {response.text[:200]}", key))
    return response.json()


def lead(row: dict, mapping: dict[str, str], variables: list[str]) -> dict:
    """One row as an Instantly lead: core fields, then the chosen custom variables."""
    out: dict[str, Any] = {}
    for field in CORE:
        source = mapping.get(field) or next((c for c in ALIASES.get(field, (field,)) if c in row), None)
        value = str(row.get(source, "") if source else "").strip()
        if value:
            out[field] = value
    custom = {name: str(row.get(name, "")).strip() for name in variables}
    custom = {k: v for k, v in custom.items() if v}
    if custom:
        out["custom_variables"] = custom
    return out


def variable_name(column: str) -> str:
    """A column name as a merge tag in Instantly's copy: letters, digits, and underscores."""
    return re.sub(r"[^A-Za-z0-9_]+", "_", column).strip("_") or column


def check_target(key: str, workspace_id: str, campaign_id: str, client: httpx.Client | None = None) -> dict:
    """Read back the key's workspace and the campaign before anything is sent."""
    if not key:
        raise SendError("no Instantly key: name it in the table's [send.instantly] key, as \"{{env.NAME}}\"")
    if not workspace_id or not campaign_id:
        raise SendError("the table's [send.instantly] needs both workspace and campaign")
    own = client is None
    client = client or httpx.Client()
    try:
        workspace = _get(client, key, "/workspaces/current")
        if str(workspace.get("id")) != workspace_id:
            raise SendError(f"the key reaches the workspace \"{workspace.get('name')}\", not the one this table "
                            f"names ({workspace_id}); nothing was sent")
        campaign = _get(client, key, f"/campaigns/{campaign_id}")
    finally:
        if own:
            client.close()
    status = campaign.get("status")
    return {"workspace": {"id": workspace.get("id"), "name": workspace.get("name")},
            "campaign": {"id": campaign.get("id"), "name": campaign.get("name"), "status": status,
                         "status_name": CAMPAIGN_STATUS.get(status, str(status))}}


def send(leads: list[dict], key: str, campaign_id: str, skip_if_in_workspace: bool = True,
         client: httpx.Client | None = None) -> dict:
    """Add the leads to the campaign, 1,000 to a call. Returns Instantly's counts, summed."""
    totals = {"total_sent": 0, "leads_uploaded": 0, "duplicated_leads": 0, "skipped_count": 0,
              "in_blocklist": 0, "invalid_email_count": 0, "duplicate_email_count": 0}
    created: list[dict] = []
    own = client is None
    client = client or httpx.Client()
    try:
        for start in range(0, len(leads), CHUNK):
            chunk = leads[start:start + CHUNK]
            digest = hashlib.sha256(json.dumps([campaign_id, [x.get("email") for x in chunk]]).encode()).hexdigest()
            body = {"campaign_id": campaign_id, "leads": chunk, "skip_if_in_workspace": skip_if_in_workspace,
                    "idempotency_key": f"listmason-{digest[:40]}"}
            try:
                response = client.post(f"{API}/leads/add", headers=_headers(key), json=body, timeout=120)
            except httpx.HTTPError as exc:
                raise SendError(f"could not reach Instantly after {totals['leads_uploaded']} leads were added: "
                                f"{type(exc).__name__}. Sending again is safe") from exc
            if response.status_code >= 400:
                raise SendError(_scrub(f"Instantly answered {response.status_code} after {totals['leads_uploaded']} "
                                       f"leads were added: {response.text[:200]}. Sending again is safe", key))
            answer = response.json()
            for name in totals:
                totals[name] += int(answer.get(name) or 0)
            created += [{"id": c.get("id"), "email": c.get("email")} for c in answer.get("created_leads") or []]
    finally:
        if own:
            client.close()
    return {**totals, "created": created}
