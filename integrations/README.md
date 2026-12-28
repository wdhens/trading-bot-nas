# Agent Data Desk in agent frameworks

Ready-made tools that let an AI agent check a token for red flags before it buys, and pay per check.

## Try it free first

- **In a browser:** paste a token address into the [free token check](https://strawberryking.synology.me/check?src=a). It
  covers BNB Chain, Base, Ethereum, Solana and more. There is no account, and you don't connect a wallet.
- **In an MCP client:** add `https://strawberryking.synology.me/mcp` and use the free tool `check_token_or_pool`.

The answer names the red flags it found, such as an owner who can pause or upgrade the contract, or thin liquidity. It is
read from the blockchain. No red flags doesn't mean that a token is safe.

## Packages

| Framework | Package |
|---|---|
| LangChain, LangGraph | [`langchain-agent-data-desk`](python/langchain-agent-data-desk) |
| CrewAI | [`crewai-agent-data-desk`](python/crewai-agent-data-desk) |
| OpenAI Agents SDK, Pydantic AI, other Python | [`agent-data-desk`](python/agent-data-desk) (PyPI) |
| Vercel AI SDK | [`agent-data-desk`](js/agent-data-desk) (npm) |
| elizaOS 2 | [`elizaos-plugin-agent-data-desk`](js/elizaos-plugin-agent-data-desk) |

The LangChain and CrewAI packages use the Python `agent-data-desk`. The elizaOS plugin uses the npm `agent-data-desk`.
Both cores hold the same tools and the same payment rules, so change them together.

Each package names its framework in the User-Agent header (`add-langchain`, `add-crewai`, `add-python`, `add-ai-sdk`,
`add-elizaos`). The pay server's daily client counts show which one brings traffic.

Guide: [make an OpenAI agent check a token before it buys](guides/openai-agents-token-check.md).

Article: [how to check if a token can be sold before your trading bot buys it](https://huggingface.co/datasets/agentdatadesk/token-sell-test), and [the same for BNB Chain](https://huggingface.co/datasets/agentdatadesk/bnb-token-sell-test).

## Install

`agent-data-desk` is on [PyPI](https://pypi.org/project/agent-data-desk/): `pip install "agent-data-desk[pay]"`.

The other packages are not on PyPI or npm yet. Until then, install the LangChain one from this repository:

```
pip install "agent-data-desk[pay]" \
  "langchain-agent-data-desk @ git+https://github.com/wdhens/trading-bot-nas#subdirectory=integrations/python/langchain-agent-data-desk"
```

For CrewAI, replace both times `langchain` with `crewai`.

## Develop

```
cd python && pip install -e "agent-data-desk[test]" -e langchain-agent-data-desk -e crewai-agent-data-desk
for p in */; do (cd "$p" && pytest -q); done

cd js && npm install && npm test
```

## Release

Set the same new version in every package (also `__version__` in `client.py` and `VERSION` in `client.ts`), merge, then
run the "Publish framework packages" workflow by hand, once for
each target: `pypi-core` first, then `pypi-langchain`, `pypi-crewai` and `npm`. [PUBLISHING.md](PUBLISHING.md) has the one-time setup.

**Monthly plans on RapidAPI:** ECB exchange rates and software vulnerability checks (CVE, package, lockfile). Free for 100 calls a month, then $9 or $29 a month. [Agent Data Desk on RapidAPI](https://rapidapi.com/agentdatadesk/api/agent-data-desk-fx-and-security-data)
