"""Instantly: leads added to a campaign, columns as custom variables.
The calls themselves are in listmason/send_instantly.py."""

from __future__ import annotations

from listmason import send_instantly as core

NAME = "instantly"
LABEL = "Instantly"
CAMPAIGN = "campaign"
CONTACT = "lead"
ID_FIELD = "email"
ACCOUNT_KEYS = {"key": "an API key, as \"{{env.NAME}}\"", "workspace": "the workspace's id, read back before a send",
                "name": "how the account is shown"}
CAMPAIGN_HINT = "the end of the campaign page's address in Instantly"
VARIABLES_HINT = "Columns sent as custom variables (merge tags in the copy)"
NOTES = "Leads already anywhere in the workspace are skipped"
TESTED = "2026-11-24"
SendError = core.SendError


def record(row: dict, mapping: dict, variables: list) -> dict:
    return core.lead(row, mapping, variables)


def check(key: str, account: dict, campaign: str, variables: list) -> dict:
    return core.check_target(key, str(account.get("workspace", "")), campaign)


def send(records: list, key: str, campaign: str, target: dict, options: dict) -> dict:
    counts = core.send(records, key, campaign, skip_if_in_workspace=bool(options.get("skip_if_in_workspace", True)))
    ids = counts.pop("created")
    summary = (f"{counts['leads_uploaded']} added, {counts['skipped_count']} already in the workspace, "
               f"{counts['duplicated_leads']} already in the campaign, {counts['in_blocklist']} blocklisted, "
               f"{counts['invalid_email_count']} invalid")
    return {**counts, "added": counts["leads_uploaded"], "ids": ids, "summary": summary}
