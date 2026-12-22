# What ListMason works with

ListMason is not tied to any one vendor. Use the accounts you already have, and add the ones that are missing. Every sending tool, data provider, and verifier listed by name has been run live against the real service.

## Sending tools

| Tool | What happens |
|---|---|
| [Apollo](https://www.apollo.io) | Contacts are created or matched, your columns are written to contact fields, and everyone is added to the sequence you choose. ListMason never turns a sequence on |
| [Instantly](https://instantly.ai) | Leads are added to a campaign, with your columns as custom variables |
| [lemlist](https://www.lemlist.com) | Leads are added to a campaign, with your columns as custom variables. People already in a campaign are skipped |
| Any other tool | Download the reviewed rows as a CSV and import them |
| Your own connection | One small Python plug-in, which your agent can write |

Next: Smartlead and HeyReach. Each one is added once we have tested it on a live account.

## Data providers

| Provider | What it finds |
|---|---|
| [Apollo](https://www.apollo.io) | Work email, phone, the best contact for your titles, person and company profiles, LinkedIn pages of people and companies. Needs a master API key |
| [Blitz](https://www.blitz-api.ai) | LinkedIn page from a domain, company and person profiles, best contact for your titles, work email, US phone, person from an email |
| [ColdIQ](https://coldiq.com/marketplace) | Work and personal email, phone, person and company profiles, from its own data. The other providers it resells are switched off, because they cost much more |
| [Dropcontact](https://www.dropcontact.com) | Work email from name and company, with title and headcount |
| [Findymail](https://www.findymail.com) | Work email from a name or LinkedIn, US phone |
| [FullEnrich](https://fullenrich.com) | Work email. About a minute per lookup |
| [Hunter](https://hunter.io) | Email from name and domain, company profile, person from an email |
| [Icypeas](https://www.icypeas.com) | Email from name and company, company LinkedIn page, LinkedIn profile from a name |
| [Loopster](https://loopster.ai) | Work and personal email, phone, person and company profiles, LinkedIn from an email |
| [Moltsets](https://moltsets.com) | Work email from LinkedIn or a name, person profile, person or LinkedIn from an email, US mobile |
| [People Data Labs](https://www.peopledatalabs.com) | Person and company profiles. The free plan hides emails and phones |
| [Prospeo](https://prospeo.io) | Verified work email, person and company profiles. The free plan hides many people, and finds nothing for them |

## Email verifiers

[Bouncer](https://www.usebouncer.com), [DeBounce](https://debounce.io), [MillionVerifier](https://www.millionverifier.com), [NeverBounce](https://neverbounce.com), and [ZeroBounce](https://www.zerobounce.net).

## Models

You choose the model for each column, so a cheap one can research and a stronger one can write.

| Provider | Models |
|---|---|
| Anthropic | Claude Haiku, Sonnet, Opus, and Fable |
| OpenAI | GPT Luna, Terra, Sol, and Astra, plus the GPT-5, GPT-4.1, and GPT-4o models |
| Any service that copies OpenAI's API | Gemini, Llama, Mistral, DeepSeek, Qwen, and others, through a service such as OpenRouter or on your own machine |

The exact versions and their prices are in [`listmason/pricing.toml`](../listmason/pricing.toml). A model that is not there needs its price added first, there or in the spec, so the cost cap can count it. We have tested with Claude Haiku, Claude Sonnet, and GPT-4.1 mini, so run a small sample first with any other.

## Add your own

Your files live in your own folder, where updates never overwrite them.

- **A data provider or verifier** is one text file written from its API docs. `python3.11 -m listmason providers --new NAME` starts one in `~/.listmason/providers/`, and [providers.md](providers.md) explains the format.
- **A sending tool** is one Python file. `python3.11 -m listmason senders --new NAME` starts one in `~/.listmason/senders/`. The plug-in only says how to talk to the tool; the rules on sending stay in ListMason.
