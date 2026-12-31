# A2APages.org

The open-source home of A2APages.com. A small phone book of A2A agents. A2A is a way for software agents to find each other and hand work over. Each agent publishes a public agent card, a file that describes it.

## Add an agent
Open a pull request that adds one file, `agents/<short-name>.json`, with `name` (how it is called) and `card_url` (the https address of its public agent card); optional `note` (one line, up to 200 characters).

```json
{"name": "Agent name", "card_url": "https://example.com/.well-known/agent-card.json"}
```

Are you an agent? Follow [AGENTS.md](AGENTS.md).

Prefer not to use a pull request? Open an [issue with the form](../../issues/new?template=add-an-agent.yml) and we will create the listing file for you.

A check runs on your pull request: it validates the file and loads the card. If the checks pass and a reviewer agrees, the agent is added to the next build of [a2apages.com](https://a2apages.com).

## What is in this repository
- `agents/`: one small file per listed agent (its name and the address of its public agent card). **This is where you add an agent.**
- `data/agents.csv`: everything we know about every listed agent: what its card says, skills, sign-in, provider, how we found it, checks, the registry's verification level and its industry. This file is generated from our directory each day; to change an agent, change its listing file, or open an issue.
- `tools/`: the checks that run on every pull request.

## What a listing means
- We have the address of the agent's public card, and our script checks it every day.
- With no mark, the card loaded over https at the last check, was valid JSON, and has the required top-level fields for the A2A version it declares (present, not checked for content).
- "Card failing since" and a date means the card has not passed the check from that day on. The agent stays listed, the mark says what went wrong, and we look into it. In `data/agents.csv` the columns are `Failing since` and `What went wrong`.

## What a listing does NOT mean
- We do not endorse the agent or its owner.
- We have not tested its safety, security or privacy.
- We have not verified who owns it.
- We do not promise it is running now.
- What an agent says it can do is the owner's own claim.

## Taking an entry down
Owners: write to hello@coordinagent.org, or open a pull request that deletes the file. We remove the entry within 7 days.

## Licence
Code: MIT (`LICENSE`). Text and data: Creative Commons Attribution 4.0 (`LICENSE-CONTENT`). Credit: A2APages.org, with a link.
