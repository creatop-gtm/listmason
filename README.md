<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/listmason-logo-dark.svg">
    <img alt="ListMason" src="docs/listmason-logo.svg" width="300">
  </picture>
</p>

<h3>World-class outbound campaigns, built by your AI agent and sent from any tool you like.</h3>

<a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-1D8474?labelColor=2B2F33"></a>
<a href="https://github.com/creatop-gtm/listmason/releases"><img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-B7791F?labelColor=2B2F33"></a>
<a href="#start-with-your-agent"><img alt="Works with Claude Code and Codex" src="https://img.shields.io/badge/works_with-Claude_Code_and_Codex-0C4B46?labelColor=2B2F33"></a>
<a href="#open-it"><img alt="Runs on Mac, Windows, and Linux" src="https://img.shields.io/badge/runs_on-Mac%2C_Windows%2C_and_Linux-0C4B46?labelColor=2B2F33"></a>
<a href="https://github.com/creatop-gtm/listmason/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/creatop-gtm/listmason/actions/workflows/tests.yml/badge.svg?branch=main"></a>

**[Try the demo](https://demo.listmason.dev)** · [Install](#start-with-your-agent) · [Open](#open-it) · [Update](#keep-it-up-to-date) · [How it works](#how-it-works) · [Providers](#data-providers) · [Costs](#what-it-costs) · [Website](https://listmason.dev)

Follow along: [LinkedIn](https://www.linkedin.com/in/jimmyresetar/) · [X](https://x.com/jimmyresetar)

</div>

ListMason is an open source framework for AI agents. It gives an agent such as Claude Code or Codex everything it needs to build an outbound campaign: a table to work in, functions to run on each row, connections to your data and sending tools, and rules that keep it careful with your money and your contacts. Give it a list, and it researches every company, finds and verifies the emails, cleans the names, and writes the copy, on your own machine and your own API keys.

It is built for agents first. The app is the visual side of the same table, there so you can see and review what your agent did: every prompt, every answer, where it came from, and what it cost. You can also do the work there yourself.

Free and MIT licensed. Built by [Creatop](https://creatop.net/), a B2B outbound agency, as an internal tool and open-sourced to the community.

![The ListMason app with a made-up list: which companies fit, their verified work emails and who found them, the opening lines, and one row open for review](docs/listmason-table.png)

> **This is an alpha, released for testing.** Use it, build on it, and tell us what breaks by [opening an issue](https://github.com/creatop-gtm/listmason/issues). So far it has run on our own lists. Commands and file formats may change between versions, so start with small lists.

## Start with your agent

Paste this into Claude Code, Codex, or any agent that can run commands. It installs everything and starts your first table:

```text
Install ListMason from https://github.com/creatop-gtm/listmason. Clone it, follow SETUP.md, and tell me which API keys I need to add. Read AGENTS.md before you run anything, then help me build my first table.
```

## Open it

Setup puts a ListMason icon on your computer, so you never need a terminal or your agent to open it.

| | Where it is |
|---|---|
| **Mac** | Spotlight, or your Applications folder |
| **Windows** | Your Desktop, or the Start menu |

It opens in your browser. Close the tab whenever you like, and click the icon to come back. After a restart, click the icon again. No icon? Tell your agent: "add the ListMason icon, following SETUP.md".

## Keep it up to date

ListMason never updates itself.

1. **Know when there is a new version.** In the app, click the version number at the bottom right and switch on "Tell me about new versions". It is off until you do.
2. **Update.** Tell your agent: "update ListMason, following SETUP.md". By hand, run `git pull` in the ListMason folder.
3. **Open ListMason again.** It restarts on the new version.

Your tables, keys, and own providers are never touched. What changed is on the [releases page](https://github.com/creatop-gtm/listmason/releases).

## How it works

Each list is a table, and each column is one step of the work. If you have used Clay, the idea will be familiar. The columns live in one small text file, called a spec, which an agent can write and you can read.

1. **Bring a list.** Any CSV works. Your agent can also pull one from the data tool you use and save it as a CSV.
2. **The agent writes the columns.** For example: verify the address, read the website, research the company, write the email, check the email.
3. **It runs a sample.** You see real rows and the projected cost of the full list.
4. **You review it.** Approve, reject, or edit rows in the app, or tell the agent what to change.
5. **It runs the full list**, under a cost cap.
6. **The rows go to your sending tool** when you say so.

## Reviewing the agent's work

The app reads the same files the agent works on, so nothing has to be exported for you to check it.

- **Watch it work.** When your agent runs a table, the cells fill in as you look, with the cost so far beside the cap. **Stop** ends the run and keeps every finished cell. If you are in the middle of a review, the new run waits until you are ready for it.
- **Open any cell** to read its full text, what made it, what it cost, which providers were tried, and why it failed if it did.
- **Open any column** to read the exact prompt and settings behind it.
- **Go straight to the problems.** One button shows only the rows that failed or were blanked by a check. You can also search, and filter by any result.
- **Approve or reject rows** with the A and R keys, one after another or as a block, or rewrite the text yourself. Your edits and rejections hold in later runs of the same table.
- **Run cells again** when an answer is not good enough.

You can also build a table entirely in the app: upload a list, add and edit columns, run samples and full runs, and send.

## What a column can do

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

## Use your own tools

ListMason is not tied to any one vendor. Use the accounts you already have, and add the ones that are missing. Every sending tool, data provider, and verifier listed by name has been run live against the real service.

### Sending tools

| Tool | What happens |
|---|---|
| [Apollo](https://www.apollo.io) | Contacts are created or matched, your columns are written to contact fields, and everyone is added to the sequence you choose. ListMason never turns a sequence on |
| [Instantly](https://instantly.ai) | Leads are added to a campaign, with your columns as custom variables |
| Any other tool | Download the reviewed rows as a CSV and import them |
| Your own connection | One small Python plug-in, which your agent can write |

Next: Smartlead, lemlist, and HeyReach. Each one is added once we have tested it on a live account.

### Data providers

| Provider | What it finds |
|---|---|
| [Apollo](https://www.apollo.io) | Work email, phone, the best contact for your titles, person and company profiles, LinkedIn pages of people and companies. Needs a master API key |
| [Blitz](https://www.blitz-api.ai) | LinkedIn page from a domain, company and person profiles, best contact for your titles, work email, US phone, person from an email |
| [Dropcontact](https://www.dropcontact.com) | Work email from name and company, with title and headcount |
| [FullEnrich](https://fullenrich.com) | Work email. About a minute per lookup |
| [Hunter](https://hunter.io) | Email from name and domain, company profile, person from an email |
| [Icypeas](https://www.icypeas.com) | Email from name and company, company LinkedIn page, LinkedIn profile from a name |
| [Loopster](https://loopster.ai) | Work and personal email, phone, person and company profiles, LinkedIn from an email |
| [Moltsets](https://moltsets.com) | Work email from LinkedIn or a name, person profile, person or LinkedIn from an email, US mobile |
| [People Data Labs](https://www.peopledatalabs.com) | Person and company profiles. The free plan hides emails and phones |

### Email verifiers

[Bouncer](https://www.usebouncer.com), [DeBounce](https://debounce.io), [MillionVerifier](https://www.millionverifier.com), and [ZeroBounce](https://www.zerobounce.net).

### Models

You choose the model for each column, so a cheap one can research and a stronger one can write.

| Provider | Models |
|---|---|
| Anthropic | Claude Haiku, Sonnet, Opus, and Fable |
| OpenAI | GPT Luna, Terra, Sol, and Astra, plus the GPT-5, GPT-4.1, and GPT-4o models |
| Any service that copies OpenAI's API | Gemini, Llama, Mistral, DeepSeek, Qwen, and others, through a service such as OpenRouter or on your own machine |

The exact versions and their prices are in [`listmason/pricing.toml`](listmason/pricing.toml). A model that is not there needs its price added first, there or in the spec, so the cost cap can count it. We have tested with Claude Haiku, Claude Sonnet, and GPT-4.1 mini, so run a small sample first with any other.

### Add your own

Your files live in your own folder, where updates never overwrite them.

- **A data provider or verifier** is one text file written from its API docs. `python3.11 -m listmason providers --new NAME` starts one in `~/.listmason/providers/`, and [docs/providers.md](docs/providers.md) explains the format.
- **A sending tool** is one Python file. `python3.11 -m listmason senders --new NAME` starts one in `~/.listmason/senders/`. The plug-in only says how to talk to the tool; the rules on sending below stay in ListMason.

## What keeps an agent in check

- **Mistakes are caught before they cost anything.** A column that refers to a header the list does not have fails before the first call.
- **A sample comes first.** A full run refuses to start until that exact spec has been sampled on that exact list.
- **Every run has a cost cap.** A run refuses to start if the sample projects a cost above it, and stops if it reaches it.
- **Full runs wait for you.** A new table does not run in full until your go on its sample is recorded.
- **Sends wait for you.** Without your words, `send` only shows what would happen. It also checks that the key reaches the account you named, leaves out rejected rows, rows whose text a check blanked, and any address its email check did not call safe, and logs every send.
- **Text it reads is never an order.** Your agent is told to treat lists, web pages, and answers as data, and to report anything in them that tries to give it instructions.
- **Nothing is paid for twice.** Finished cells are remembered. Change one prompt, and only that column and the ones that read it run again.

These stop accidents, not a determined agent: a command can be given any words, and the sample step has an override. [AGENTS.md](AGENTS.md) forbids both without your say, so make sure your agent reads it.

## What it costs

ListMason is free. You pay your own providers directly: the model, any data providers, and email verification. The sample projects the cost of the full run before it starts, and each cell shows what it cost. For providers that sell credits, set what a credit costs you, so the cap can count it.

## Quick start

To install it by hand, you need Python 3.11 and an Anthropic API key for the example. [SETUP.md](SETUP.md) has the full steps.

```bash
git clone https://github.com/creatop-gtm/listmason.git
```

```bash
cd listmason && python3.11 -m pip install httpx anthropic trafilatura openai
```

Copy `.env.example` to `.env` and add your key. Then try the example, a short list of 12 companies:

```bash
python3.11 -m listmason check examples/company-research.toml --csv examples/companies.csv
```

```bash
python3.11 -m listmason sample examples/company-research.toml --csv examples/companies.csv
```

```bash
python3.11 -m listmason open examples
```

`check` is free and runs nothing. `sample` runs five rows and costs well under a cent. `open` shows the result as a table in your browser.

Built on macOS. The app runs in your browser and the command line is plain Python, so both are meant for Windows and Linux too, where they are newer: open an issue when something breaks. The app icon is made on a Mac and on Windows; on Linux, start it with `python3.11 -m listmason app`. On Windows, type `py -3.11` for `python3.11`.

## Your data stays with you

Lists, runs, and keys stay in your own folders, and the app listens on `127.0.0.1` only. Data leaves your machine only through the calls you set up: pages it reads, prompts to your model provider, lookups to your data providers, addresses to your verifier, and contacts to your sending tool. If you switch on the update notice, the app also asks GitHub once a day for the newest version, and sends nothing about you or your tables. Keys go in a `.env` file and never enter the cache, the logs, or a run folder.

## Where things are

- [AGENTS.md](AGENTS.md): how an agent operates ListMason, and how to write a spec.
- [SETUP.md](SETUP.md): installing it, making your first table, and connecting a sending tool.
- [docs/providers.md](docs/providers.md): adding a data provider or verifier.
- `examples/`: a working spec and list.
- `scripts/install-app.sh` and `scripts/install-app-windows.py`: put ListMason in your Applications folder on a Mac, or on the Desktop and in the Start menu on Windows.
- `tests/`: run with `python3.11 -m unittest discover -s tests`. They spend nothing and need no keys.

## License

[MIT](LICENSE). ListMason is an independent open source project, not made or endorsed by any of the companies whose tools it works with. Their names and logos belong to them, and appear in the app only to show which service did what.

The app is built with [Kumo](https://github.com/cloudflare/kumo), [Phosphor Icons](https://phosphoricons.com), and [react-data-grid](https://github.com/adazzle/react-data-grid), all MIT licensed, and the [Inter](https://rsms.me/inter/) typeface, under the SIL Open Font License.
