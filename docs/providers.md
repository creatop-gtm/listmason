# Provider files

A data provider is one TOML file in `listmason/providers/`. It says how to reach the service and lists its actions, one call each. The `enrich` column runs any action of any provider, so adding a provider is writing a file, not code.

Your own files go in `~/.listmason/providers/` (`listmason providers --new NAME` starts one there), where updates never overwrite them. A file there with the same name as a shipped one replaces it. `LISTMASON_PROVIDERS` names one more folder, read last, for a team's shared files.

`listmason providers` lists every provider and action; `listmason providers NAME` explains each action. Both check the files and refuse to list one with problems.

## The file

```toml
name = "Blitz"                         # how people write it
kinds = ["data"]                       # data, verify, send
site = "https://www.blitz-api.ai"
docs = "https://docs.blitz-api.ai"
tested = "2026-12-20"                  # the day it was last run live; leave it out until then
notes = "..."                          # optional: anything a user should know
base_url = "https://api.blitz-api.ai"  # https only
key_env = "BLITZ_API_KEY"              # where the key comes from by default
headers = { "x-api-key" = "{{key}}" }  # where the key goes
rate_per_second = 10                   # optional: calls a second, per endpoint, across all workers
max_workers = 10                       # optional: a spec asking for more is refused
default_workers = 8                    # optional
cost_per_hit = 0.0                     # USD per call that finds something, for one that charges in dollars; 0 otherwise
pricing = "plan"                       # free, plan (monthly, nothing per call), or credits: orders a new waterfall
credits_per_hit = 1                    # optional, with pricing = "credits": credits per find (or per check); 1 if left out
billing = "..."                        # one sentence on how the provider charges
found = "found"                        # optional: a dotted path that says whether the call found anything
found_is = "ok"                        # optional: the value (or list of values) that means found
error = "validationErrors"             # optional: a path that, when filled, makes the cell an error
miss_error = "NO_MATCH"                # optional: text in a 4xx answer that means nothing was found

[actions.work_email]
doc = "A verified work email from a LinkedIn profile URL."   # one line, shown to agents
job = "work_email"                     # what it finds: groups it in the app and lets a waterfall chain it
method = "POST"                        # GET or POST, default POST
path = "/v2/enrichment/email"
inputs = ["linkedin_url"]              # required: an empty one skips the row, no call
optional = []                          # sent only when the row has them
clean = { linkedin_url = "linkedin" }  # domain, url, linkedin, email, or text
json = { person_linkedin_url = "{{linkedin_url}}" }   # or params = {...} for a query string
value = "email"                        # dotted path to the cell's value
fields = { mx = "mx.0.host" }          # optional: extra outputs, written as <column>_<field>
```

An action may set `found`, `found_is`, `error`, `miss_error`, `cost_per_hit`, and `credits_per_hit` of its own, which replace the provider's.

**Credits.** A provider with `pricing = "credits"` is counted in its own credits, never in dollars. A file of your own says its rate with `credits_per_hit`. The shipped providers' rates are in `listmason/credits.toml` instead, so correcting one leaves the provider file as it was: a changed provider file drops every answer remembered from it.

**Templates** in a provider file are the provider's own: `{{key}}` is the API key and `{{linkedin_url}}` is the action's input of that name. A string that is only `{{titles:list}}` becomes a JSON list, split on commas, semicolons, and new lines; `{{count:int}}` becomes a number. `{{domain|company}}` is the first of the two that is not empty. Empty strings and lists are left out of the request, so an optional input the row does not have is never sent blank.

**Dotted paths** walk the JSON answer: `results.0.person.full_name` is the first result's person's name.

**Cleaners** turn a list's cell into what the provider expects: `domain` makes `https://www.Acme.com/about` into `acme.com` (and takes the domain of an email address), `linkedin` makes `linkedin.com/in/ann/` into `https://www.linkedin.com/in/ann` and refuses anything not on LinkedIn, `email` trims and lowercases, `url` adds `https://`.

## A miss

A 404 is a miss. Many providers answer a miss with a 200 instead, and `found` is how the file says so: Blitz answers `"found": false`, so `found = "found"`; Moltsets answers `"status": "not_found"`, so `found = "status"` and `found_is = "ok"`. A provider that answers a miss with an error status of its own says so with `miss_error`: Prospeo answers `400` and `NO_MATCH`, the same status as a bad key, so only that code is read as a miss. A miss is an empty cell, costs nothing, and is cached like any answer. An answer whose value and fields are all empty is a miss too.

## Asynchronous providers

Some providers answer a search with an id and the result later. Add a `poll` table to the action: the first call returns the id, then the result is read until it is done.

```toml
[actions.email.poll]
id = "item._id"                        # where the id is in the first answer
path = "/bulk-single-searchs/read"     # where the result is read
json = { id = "{{id}}" }               # {{id}} is the id; the action's inputs work too
status = "items.0.status"              # where the result's status is
pending = ["NONE", "SCHEDULED", "IN_PROGRESS"]   # the statuses that mean not done yet (a status starting with one counts)
every = 3                              # seconds between reads
max_wait = 180                         # then the cell is an error, and the next run asks again
rate_per_second = 0.5                  # optional: the read endpoint's own limit
pending_error = "in_progress"          # optional: text in an error answer that means "not ready yet"
pending_404 = true                     # optional: a 404 means "not ready yet"
starts = "phone.status"                # optional: a path in the first answer that says whether there is anything to wait for
starts_is = "pending"                  # and what it says when there is; anything else is a miss
```

The action's `value`, `fields`, and `found` then read the final answer, not the first.

## Two calls

Some lookups are a search and then a read: find the person, then open their record. Add a `then` table instead of a `poll`.

```toml
[actions.best_contact.then]
id = "people.0.id"                     # where the id is in the first answer; none is a miss
path = "/people/match"
json = { id = "{{id}}" }               # {{id}} is the id; the action's inputs work too
```

`value`, `fields`, and `found` read the second answer, and only the second call is charged.

## Answers packed as text

Some providers return the result as JSON inside a text field. `unwrap = "items.0.output"` on the action reads that field, parses it, and then `value`, `fields`, and `found` are paths inside it. `error` and the poll's `status` still read the outer answer.

## Verifiers

A verifier is a provider file with `kinds = ["verify"]` and an action named `verify` that takes `email`. Its `value` is the provider's own status, and a `verdicts` table maps each status to one of the four verdicts the `verify` column and sending rules use:

```toml
[actions.verify]
doc = "Whether an address is safe to send to."
method = "GET"
path = "/validate"
inputs = ["email"]
params = { api_key = "{{key}}", email = "{{email}}" }
value = "status"
fields = { reason = "sub_status", free = "free_email", did_you_mean = "did_you_mean" }
verdicts = { valid = "safe", "catch-all" = "risky", invalid = "invalid", unknown = "unknown" }
```

A spec uses it with `type = "verify"` and `provider = "zerobounce"`. The fields `reason`, `role`, `free`, and `did_you_mean` fill the column's detail outputs when the file provides them; a reason containing "role" marks the address as a role address. A status missing from `verdicts` is an error, so a provider adding a status is noticed rather than guessed.

## Writing one from the docs

1. Read the provider's API reference: authentication, the endpoints you want, what a hit and a miss look like, and the rate limit.
2. Write the file with one action per endpoint. Name actions for what they return (`work_email`, `company`, `person`), and reuse the input names other providers use (`linkedin_url`, `domain`, `email`, `first_name`, `last_name`, `full_name`, `company`), so a spec can swap one provider for another. An input is never called `name`: that is every column's own name.
3. `python3.11 -m listmason providers NAME` checks the file.
4. With a key, test every action on a few real rows through a sample, including one row that should miss. Then set `tested` to that day. Without a key, leave `tested` out: the file is listed as "from the docs, not tested".
5. Add the provider to the table in the readme.
