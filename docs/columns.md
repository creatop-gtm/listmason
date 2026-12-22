# What a column can do

Every column runs one function on each row.

| Function | What it does | Output |
|---|---|---|
| `fetch` | Reads a web page | The page's main text, or its titles and headings |
| `ai` | Sends your prompt to a model | One answer, or several named fields, each in its own column |
| `enrich` | Runs one lookup with a data provider | What you looked up, such as a work email, a phone, or a LinkedIn page, plus the provider's extra fields |
| `waterfall` | Asks several providers in order until one finds the answer. It can verify each email before it stops | The answer, which provider found it, and what each one said |
| `http` | Calls any API | The values you pick from the response |
| `verify` | Checks an email address | Safe, risky, invalid, or unknown, with the reason |
| `normalize` | Cleans a company name with fixed rules, no model | The name as a person would write it: "Norvale Plastics, Inc." becomes "Norvale Plastics" |
| `name_email` | Compares a person's name with their email address, no model | Match, partial, generic, or no match, with the reason |
| `check` | Tests text another column wrote against your rules, no model | The text if it passes, or a blank or flagged cell with the reason |
| `written` | Holds text an agent or a person wrote outside a run | That text, and who wrote it |

Columns run in order, and a later column can read an earlier one.

How to write each one is in [AGENTS.md](../AGENTS.md), and `python3.11 -m listmason types` lists every setting.
