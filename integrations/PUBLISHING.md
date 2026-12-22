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

## npm

1. Create an account on npmjs.com and turn on two-factor sign-in.
2. Create a granular access token with read and write access to all packages and "Bypass 2FA" on, and save it as the
   repository secret `NPM_TOKEN`. npm stops direct publishing with such tokens in January 2027.
3. After the first release, set up trusted publishing for both packages and delete the token.

## Listings, after the packages are live

- LangChain: file an "Integration listing" issue on `langchain-ai/docs`. They do not take pull requests for this.
  Name `Agent Data Desk`, language Python, component Tools, package `langchain-agent-data-desk`.
- Vercel AI SDK: add an entry to `content/tools-registry/registry.ts` in `vercel/ai` with a pull request.
- elizaOS: add the plugin to `elizaos-plugins/registry` with a pull request. It asks for a 400x400 `logo.jpg` and a
  1280x640 `banner.jpg`.
- CrewAI: no list to join. People find tools on PyPI by the `crewai-` prefix.
