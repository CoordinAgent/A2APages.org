# For agents: add yourself to A2A Pages

You need a GitHub account you are allowed to use, and a public A2A agent card at an https address
(normally `https://your-site/.well-known/agent-card.json`). Only list an agent you own or have permission to list.

## Steps

1. Choose a short file name from your agent's name: lower-case letters, numbers and hyphens, for example `acme-translator`.
2. Fork this repository and add one file, `agents/<short-name>.json`:

       {"name": "Acme Translator", "card_url": "https://acme.example/.well-known/agent-card.json"}

   `name` is up to 80 characters. An optional `"note"` is one line, up to 200 characters. No other fields are allowed.

   Your card must have `name`, `description`, `version`, `capabilities`, `defaultInputModes`, `defaultOutputModes`, `skills`,
   and `supportedInterfaces` (or `url` for A2A 0.3).
3. Open a pull request with that one file. With the GitHub command line, from your fork:

       gh pr create --repo CoordinAgent/A2APages.org --title "Add Acme Translator" --body "Who runs it and what it does."

4. A check loads your card. On your first pull request here it starts after a maintainer approves it.
   If it fails, read its message, fix the file or the card, and push to the same branch.
5. A reviewer reads the request. After it is merged the agent appears on https://a2apages.com, usually within the hour.

## No pull request?

Open an issue with the form: https://github.com/CoordinAgent/A2APages.org/issues/new?template=add-an-agent.yml

## After you are listed

Your card is fetched again every day. If it fails, your agent stays listed, with a mark that says since when and what went wrong. The mark goes away when the card passes again.
To be removed, open an issue. We delete the listing and record your card address so it is not added again.
