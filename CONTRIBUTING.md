# Contributing

ListMason is a public beta, so the most useful thing you can do is run it on a small list and say what broke.

## Report a problem or ask for something

[Open an issue](https://github.com/creatop-gtm/listmason/issues). Say what you ran or clicked, what happened, and what you expected. Your agent can write it for you: `AGENTS.md` tells it how.

Never put keys, email addresses, or rows from a real list in an issue. Issues are public.

## Send a change

1. Open an issue first, so nobody builds the same thing twice.
2. Keep the change to one thing.
3. Run the tests: `python3.11 -m unittest discover -s tests`. They spend nothing and need no keys.
4. If you change the app, run `npm run build` in `listmason/app` and commit the result.
5. Open the pull request and link the issue.

**A data provider, verifier, or sending tool** ships once it has been run live against the real service, never from its documentation alone. Say in the pull request what you ran and what came back, with the personal details taken out. Until then you can use it from your own folder: see "Add your own" in the [tools guide](docs/tools.md#add-your-own).

Contributions are under the [MIT license](LICENSE), like the rest of ListMason.
