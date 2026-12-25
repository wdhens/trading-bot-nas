# One-time setup for publishing

## PyPI

1. Create an account on pypi.org and turn on two-factor sign-in.
2. Under "Publishing", add three pending GitHub publishers. Each has owner `wdhens`, repository `trading-bot-nas` and
   workflow `publish-integrations.yml`. The project and environment differ, because PyPI refuses two pending publishers
   with the same settings:

   | Project | Environment |
   |---|---|
   | `agent-data-desk` | `pypi-core` |
   | `langchain-agent-data-desk` | `pypi-langchain` |
   | `crewai-agent-data-desk` | `pypi-crewai` |

   No token is needed.

### nl-income-tax-2026 (free data package)

One more pending publisher: project `nl-income-tax-2026`, owner `wdhens`, repository `trading-bot-nas`, workflow `publish-nl-tax.yml`,
environment `pypi-nltax`. Then run the workflow "Publish nl-income-tax-2026" by hand on main.

## npm

1. Create an account on npmjs.com and turn on two-factor sign-in.
2. Create a granular access token with read and write access to all packages and "Bypass 2FA" on, and save it as the
   repository secret `NPM_TOKEN`. npm stops direct publishing with such tokens in January 2027.
3. After the first release, set up trusted publishing for both packages and delete the token.

## Listings, after the packages are live

- LangChain: file the "Integration listing" issue form on `langchain-ai/docs`. They do not take pull requests for this.
- Vercel AI SDK: add an entry to `content/tools-registry/registry.ts` in `vercel/ai` with a pull request titled
  `feat(tools-registry): add agent-data-desk`.
- elizaOS: agents recognise npm packages with the keyword `elizaos`, so the plugin can be found without a listing. The old
  `elizaos-plugins/registry` is archived. For the curated list, follow the current registry guide in `elizaOS/eliza`.
  Unscoped community plugins are named `elizaos-plugin-*`. The logo and banner are in the package's `images` folder.
- CrewAI: no list to join. People find tools on PyPI by the `crewai-` prefix.

## nl-income-tax-2026 on npm (PARKED, NOT PUBLISHED)
Status 24 Dec 2026: npm refused the first publish with E403 "Package name triggered spam detection". Do not retry or use other names to get around it. Restart only if the PyPI package shows real users on 7 Jan 2027: then ask npm support (npmjs.com/support) to allow the name. The package is NOT on npm.

Package `integrations/js/nl-income-tax-2026`, workflow `publish-nl-tax-npm.yml`. A new npm package needs a first publish by a signed-in person (`npm login`, then `npm publish --access public` in the package folder); after that add a trusted publisher on the package's npm settings (GitHub, owner wdhens, repository trading-bot-nas, workflow publish-nl-tax-npm.yml, environment npm-nltax) and later versions go out through the workflow without a token.
