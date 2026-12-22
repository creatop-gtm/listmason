# Setting up ListMason

ListMason is an alpha, released for testing. Start with small lists, and open an issue when something breaks.

For a person installing ListMason, and for the agent helping them (Claude Code, Codex, or any other that can run commands). An agent can run every step below. The keys are yours to supply.

## What you need

| Need | Check | If missing |
|---|---|---|
| Python 3.11 | `python3.11 --version` | On a Mac: `brew install python@3.11`. On Windows: `winget install Python.Python.3.11` |
| Git | `git --version` | On a Mac: `xcode-select --install`. On Windows: `winget install Git.Git` |
| An Anthropic API key | | https://platform.claude.com. Or an OpenAI key, or any OpenAI-compatible service: see "Models from more than one provider" in `AGENTS.md` |
| A coding agent (optional, recommended) | `claude --version` | ListMason is built to be driven by one. Every command also works by hand |
| A DeBounce key (optional) | | Only for the `verify` column, which checks email addresses |
| An Apollo master API key (optional) | | For sending finished rows to an Apollo sequence |
| An Instantly key (optional) | | For sending finished rows to an Instantly campaign |
| A lemlist key (optional) | | For sending finished rows to a lemlist campaign |
| Node 20 or later (optional) | `node -v` | Only to change how the app looks. The built app is in the repository |

## Steps

**On Windows,** type `py -3.11` wherever these documents say `python3.11`, and where a command joins two with `&&`, run them one at a time. Open a new terminal window after installing Python or Git, so it finds them.

```bash
git clone https://github.com/creatop-gtm/listmason.git
```

```bash
cd listmason && python3.11 -m pip install httpx anthropic trafilatura openai
```

Copy `.env.example` to `.env` in the same folder and fill in the keys you have. `.env` is ignored by git and never enters the repository.

```bash
python3.11 -m unittest discover -s tests
```

The tests should all pass. None of them spends money or needs a key.

**Make the app (Mac).** This makes `ListMason.app` in your Applications folder and a `listmason-runs` folder beside the repository, where your tables will live. Pass another folder as the first argument to keep them somewhere else.

```bash
scripts/install-app.sh
```

Open ListMason from Spotlight. It opens in your default browser at http://127.0.0.1:8765/. Run the script again if you move either folder.

**Make the app (Windows).** This puts ListMason on your Desktop and in the Start menu, and makes the same `listmason-runs` folder beside the repository. It takes another folder as the first argument too.

```bash
py -3.11 scripts/install-app-windows.py
```

Double-click ListMason to open it. No terminal window stays open. Run the script again if you move either folder.

**On Linux, or without an icon:** make the `listmason-runs` folder yourself, then `python3.11 -m listmason app ../listmason-runs` does the same thing. It keeps running after you close the terminal, until you restart the computer.

**Optional:** sites that only render with JavaScript are read in a headless browser if Playwright is installed: `python3.11 -m pip install playwright && python3.11 -m playwright install chromium`. Without it those rows come back empty, and `web = "fallback"` on an `ai` column covers most of them anyway.

## Your first table

Try the example first, a short list of 12 companies. `check` is free and runs nothing, `sample` runs five rows and costs well under a cent, and `open` shows the result in your browser:

```bash
python3.11 -m listmason check examples/company-research.toml --csv examples/companies.csv
```

```bash
python3.11 -m listmason sample examples/company-research.toml --csv examples/companies.csv
```

```bash
python3.11 -m listmason open examples
```

Then, with your own list:

1. In the app, "New table" takes a CSV and a name. From the command line: `python3.11 -m listmason table new "My list" --csv my-list.csv --root ../listmason-runs`.
2. Add columns, in the app ("Add column") or by asking your agent: "read AGENTS.md, then add a column that reads each company's website and says what they sell".
3. Run a sample. It runs 25 rows spread across the list and shows what the full run would cost.
4. Read the sample. Approve, reject, or edit rows; your decisions hold in every later run.
5. Say go. A full run needs it, in your words.

## Sending to Apollo, Instantly, or lemlist (optional)

Name each account once in a file called `_send.toml` in your tables folder:

```toml
[apollo.acme]
name = "Acme"
mailbox = "the sender mailbox, as connected in Apollo"
key = "{{env.APOLLO_ACME_KEY}}"

[instantly.acme]
name = "Acme"
workspace = "the workspace id"
key = "{{env.INSTANTLY_ACME_KEY}}"

[lemlist.acme]
name = "Acme"
team = "the team's id, tea_..."
key = "{{env.LEMLIST_ACME_KEY}}"
```

The keys go in `.env` under the names you chose; Apollo needs a master API key. Before anything is sent, ListMason reads back the account each key reaches and refuses if it is not the one named: in Apollo the sender mailbox has to be one of the account's mailboxes, in Instantly the workspace has to match, and in lemlist the team (write any id, plan a send, and the refusal names the team your key reaches). So a contact never lands in the wrong account.

For Apollo, each column you send needs a long-text contact field with the same name in Apollo, which your sequence's copy then uses as a merge tag. ListMason only adds people to the sequence; turning it on stays your click in Apollo. `listmason send` without `--words` only shows what would be sent.

## If your agent works in a sandbox

Some agents run commands in a closed-off space, Google's Antigravity by default among them. ListMason needs four things from outside it, so allow them, or run these commands outside the sandbox:

- **The internet,** for `git clone`, websites, your providers, and your model.
- **Its own folder, `~/.listmason`,** for your keys, your finished cells, and your own providers. Moving it elsewhere with `LISTMASON_HOME` works for a test, but the keys and finished cells in the usual place are then not seen, and cells can be paid for again.
- **The address `127.0.0.1`,** for the app and the tests.
- **The Applications folder or the Desktop,** once, to put the icon there.

## Checks for the agent

Run these and report each as passed or not. Fix what you can, and name what needs the person.

1. `python3.11 -c "import httpx, anthropic, trafilatura, openai"` prints nothing.
2. `.env` exists and has a value for each key the person plans to use (check the names, never print the values).
3. The test suite passes.
4. `python3.11 -m listmason check examples/company-research.toml --csv examples/companies.csv` reports no problems.
5. `python3.11 -m listmason tables --root ../listmason-runs` lists the tables (none, on a fresh start).
6. On a Mac or Windows, ListMason opens from its icon and shows the tables.

**Then open ListMason for the person,** so they see it working before you stop: `open -a ListMason` on a Mac, or `py -3.11 -m listmason app ../listmason-runs` on Windows. On Linux, `python3.11 -m listmason app ../listmason-runs`. If you put the icon somewhere else, open that one.

And tell them, in your own words: where the icon is and that they can open ListMason from it without you, that the update notice is behind the version number at the bottom right of the app, and that "update ListMason" is all they need to say to you when there is a new version.

## Updating

In the ListMason folder:

```bash
git pull
```

```bash
python3.11 -m pip install --upgrade httpx anthropic trafilatura openai
```

Then open ListMason again. It notices the new code and restarts itself, unless a run is going, which it never interrupts. Tables are in `listmason-runs`, keys in `.env`, and your own providers and senders in `~/.listmason`, none of which an update touches. If `git pull` refuses because files in the repository were changed, show the person which ones before doing anything about it.

## Before your first real run

Read `AGENTS.md`: the loop (check, sample, show the owner, run), the owner's go, and sending. Three rules carry the most weight:

- **A full run needs the owner's go**, in their words, recorded with `listmason go`.
- **Rows go to Apollo, Instantly, or lemlist only on the owner's words.** `listmason send` without `--words` only plans.
- **One account per client.** A key that reaches the wrong account is refused before anything is sent.

Something in these steps fails or is unclear: open an issue on the repository. Never put keys, email addresses, or rows from a real list in an issue.
