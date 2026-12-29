<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/listmason-logo-dark.svg">
    <img alt="ListMason" src="docs/listmason-logo.svg" width="300">
  </picture>
</p>

<h3>World-class outbound campaigns, built by your AI agent and sent from any tool you like.</h3>

<a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-1D8474?labelColor=2B2F33"></a>
<a href="https://github.com/creatop-gtm/listmason/releases"><img alt="Status: public beta" src="https://img.shields.io/badge/status-public_beta-B7791F?labelColor=2B2F33"></a>
<a href="#install-it"><img alt="Works with Claude Code and Codex" src="https://img.shields.io/badge/works_with-Claude_Code_and_Codex-0C4B46?labelColor=2B2F33"></a>
<a href="#open-it"><img alt="Runs on Mac, Windows, and Linux" src="https://img.shields.io/badge/runs_on-Mac%2C_Windows%2C_and_Linux-0C4B46?labelColor=2B2F33"></a>
<a href="https://github.com/creatop-gtm/listmason/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/creatop-gtm/listmason/actions/workflows/tests.yml/badge.svg?branch=main"></a>

**[Watch the video](https://listmason.dev/video/)** · **[Try the demo](https://demo.listmason.dev)** · [Install](#install-it) · [Open](#open-it) · [Update](#keep-it-up-to-date) · [How it works](#how-it-works) · [Works with](#what-it-works-with) · [Website](https://listmason.dev)

Follow along: [LinkedIn](https://www.linkedin.com/in/jimmyresetar/) · [X](https://x.com/jimmyresetar)

</div>

<a href="https://listmason.dev/video/"><img alt="Watch ListMason in one minute: a list of software companies with fit, verified work email, research, and an opening line for each" src="docs/release/overview.webp"></a>

ListMason gives an AI agent such as Claude Code or Codex everything it needs to build an outbound campaign. Give it a list, and it researches every company, finds and verifies the emails, cleans the names, and writes the copy, on your own computer and your own API keys. You review its work in the app: every prompt, every answer, where it came from, and what it cost.

Free and MIT licensed. Built by [Creatop](https://creatop.net/), a B2B outbound agency, as an internal tool and open-sourced to the community.

> **This is a public beta.** It is still early: start with small lists, and tell us what breaks by [opening an issue](https://github.com/creatop-gtm/listmason/issues). Commands and file formats may change between versions.

## Install it

Paste this into Claude Code, Codex, or any agent that can run commands:

```text
Install ListMason from https://github.com/creatop-gtm/listmason. Clone it, follow SETUP.md, and tell me which API keys I need to add. Read AGENTS.md before you run anything, then help me build my first table.
```

You need Python 3.11 and a key from Anthropic, OpenAI, or a service that copies OpenAI's API. To install it by hand, follow [SETUP.md](SETUP.md).

## Open it

Setup puts a ListMason icon on your computer, so you never need a terminal or your agent to open it.

| | Where it is |
|---|---|
| **Mac** | Spotlight, or your Applications folder |
| **Windows** | Your Desktop, or the Start menu |

It opens in your browser. Close the tab whenever you like, and click the icon to come back. After a restart, click the icon again. No icon? Tell your agent: "add the ListMason icon, following SETUP.md". The first time on a Mac, click Allow when it asks about its folder. If nothing opens, see [ListMason as an app](SETUP.md#listmason-as-an-app).

## Keep it up to date

ListMason never updates itself.

1. **Know when there is a new version.** In the app, click the version number at the bottom right and switch on "Tell me about new versions". It is off until you do.
2. **Update.** Tell your agent: "update ListMason, following SETUP.md". By hand, run `git pull` in the ListMason folder.
3. **Open ListMason again.** It restarts on the new version.

Your tables, keys, and own providers are never touched. What changed is on the [releases page](https://github.com/creatop-gtm/listmason/releases).

## How it works

Each list is a table, and each column is one step of the work. If you have used Clay, the idea will be familiar.

1. **Bring a list.** Any CSV works, or your agent pulls one from the data tool you use.
2. **Your agent adds the columns.** For example: read the website, find the person, verify the email, write the opening line. [Everything a column can do](docs/columns.md).
3. **It runs a sample.** You see real rows, and what the full list will cost.
4. **You review it.** Approve with A, reject with R, rewrite any line, or tell your agent what to change.
5. **It runs the full list,** under a cost cap and a credit limit for each provider. You can watch the cells fill in, and stop it at any point.
6. **The rows go to your sending tool** when you say so.

You can do all of it in the app too, without an agent.

## What it works with

| | |
|---|---|
| **Sending** | Apollo, Instantly, lemlist, and a CSV for any other tool. Next: Smartlead and HeyReach |
| **Data providers** | Apollo, Blitz, ColdIQ, Dropcontact, Findymail, FullEnrich, Hunter, Icypeas, Loopster, Moltsets, People Data Labs, and Prospeo |
| **Email checks** | Bouncer, DeBounce, MillionVerifier, NeverBounce, and ZeroBounce |
| **Models** | Anthropic, OpenAI, and any service that copies OpenAI's API |
| **Your own** | A provider or a sending tool is one small file, which your agent can write |

Every sending tool, data provider, and email check named here has been run live against the real service. [What each one finds, and how to add yours](docs/tools.md).

## What keeps your agent in check

- **A sample comes first.** The full list refuses to run until that exact table has been sampled.
- **Every run has a cost cap** for AI models, and a separate limit for each provider paid by the credit. It stops at whichever comes first.
- **Your go is needed twice:** before the full list runs, and before anything is sent.
- **Only safe rows are sent.** Rejected rows, blanked lines, and addresses that did not pass the email check stay out.
- **Nothing is paid for twice.** Finished cells are remembered.
- **Text it reads is never an order.** Your agent is told to treat lists and web pages as data, and to report anything in them that tries to give it instructions.

These stop accidents, not a determined agent. [AGENTS.md](AGENTS.md) tells it not to work around them, so make sure yours reads it.

## Cost and privacy

ListMason is free. You pay your own providers directly, and every cell shows what it used: dollars for AI models, and credits for the providers that sell credits.

Your lists, results, and keys stay in your own folders, and there is no ListMason server. Data leaves your computer only through the calls you set up: pages it reads, prompts to your model, lookups to your data providers, addresses to your email checker, and contacts to your sending tool. If you switch on the update notice, the app also asks GitHub once a day for the newest version, and sends nothing about you or your tables.

## More

- [SETUP.md](SETUP.md): install it by hand, make your first table, and connect a sending tool.
- [AGENTS.md](AGENTS.md): how an agent runs ListMason, and how to write a table's columns.
- [CONTRIBUTING.md](CONTRIBUTING.md): report a problem, or send a change.

## License

[MIT](LICENSE). ListMason is an independent open source project, not made or endorsed by any of the companies whose tools it works with. Their names and logos belong to them, and appear in the app only to show which service did what.

The app is built with [Kumo](https://github.com/cloudflare/kumo), [Phosphor Icons](https://phosphoricons.com), and [react-data-grid](https://github.com/adazzle/react-data-grid), and a number counter from [affectUI](https://github.com/flohoeller/affectui), all MIT licensed, and the [Inter](https://rsms.me/inter/) typeface, under the SIL Open Font License.
