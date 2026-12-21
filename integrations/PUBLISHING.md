# One-time setup for publishing

## PyPI

1. Create an account on pypi.org and turn on two-factor sign-in.
2. Under "Publishing", add a pending GitHub publisher for each of `agent-data-desk`, `langchain-agent-data-desk` and
   `crewai-agent-data-desk`: owner `wdhens`, repository `trading-bot-nas`, workflow `publish-integrations.yml`,
   environment `pypi`. No token is needed.

## npm

1. Create an account on npmjs.com and turn on two-factor sign-in.
2. Create a granular access token that may publish, and save it as the repository secret `NPM_TOKEN`.
3. After the first release, set up trusted publishing for both packages and delete the token.

## Listings, after the packages are live

- LangChain: file an "Integration listing" issue on `langchain-ai/docs`. They do not take pull requests for this.
  Name `Agent Data Desk`, language Python, component Tools, package `langchain-agent-data-desk`.
- Vercel AI SDK: add an entry to `content/tools-registry/registry.ts` in `vercel/ai` with a pull request.
- elizaOS: add the plugin to `elizaos-plugins/registry` with a pull request. It asks for a 400x400 `logo.jpg` and a
  1280x640 `banner.jpg`.
- CrewAI: no list to join. People find tools on PyPI by the `crewai-` prefix.
