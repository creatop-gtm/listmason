"""Apollo: contacts created or matched in the account, added to a sequence.
The calls themselves are in listmason/send_apollo.py."""

from __future__ import annotations

from listmason import send_apollo as core

NAME = "apollo"
LABEL = "Apollo"
CAMPAIGN = "sequence"
CONTACT = "contact"
ID_FIELD = "email"
ACCOUNT_KEYS = {"key": "a master API key, as \"{{env.NAME}}\"",
                "mailbox": "the sender: one of the key's connected mailboxes",
                "name": "how the account is shown"}
CAMPAIGN_HINT = "the end of the sequence page's address in Apollo"
VARIABLES_HINT = "Columns sent as contact fields (each needs an Apollo contact field of the same name)"
NOTES = ("People already in Apollo are matched, not duplicated, and get these fields; anyone already in the "
         "sequence is skipped")
TESTED = "2026-12-14"
SendError = core.SendError

SKIP_REASONS = {"contacts_active_in_other_campaigns": "already in this or another active sequence",
                "contacts_finished_in_other_campaigns": "already finished another sequence",
                "contacts_unverified_email": "with an unverified address",
                "contacts_without_email": "without an address",
                "contact_not_found": "not found in Apollo"}


def record(row: dict, mapping: dict, variables: list) -> dict:
    return core.contact(row, mapping, variables)


def check(key: str, account: dict, campaign: str, variables: list) -> dict:
    return core.check_target(key, str(account.get("mailbox", "")), campaign, list(variables))


def send(records: list, key: str, campaign: str, target: dict, options: dict) -> dict:
    counts = core.send(records, key, campaign, target)
    ids = counts.pop("contact_ids")
    reasons = ", ".join(f"{n} {SKIP_REASONS.get(r, r.replace('_', ' '))}" for r, n in counts["skip_reasons"].items())
    summary = (f"{counts['enrolled']} added to the sequence ({counts['created']} new contacts, "
               f"{counts['found']} already in Apollo, {counts['updated']} of those with their fields updated)"
               + (f"; {counts['skipped']} skipped: {reasons}" if counts["skipped"] else ""))
    return {**counts, "added": counts["enrolled"], "ids": ids, "summary": summary}
