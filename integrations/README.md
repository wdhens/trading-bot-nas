# Agent Data Desk in agent frameworks

Ready-made tools that let an AI agent buy answers from the [data feeds](https://strawberryking.synology.me/v1/feeds).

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

## See an example first

Six answers, each $0.005 per call. The examples are free and open in a browser.

| Question | Example |
|---|---|
| How is DeFi's total value moving, and where to? | [defi](https://strawberryking.synology.me/v1/defi/preview?src=a) |
| Which events can move crypto soon? | [event-risk](https://strawberryking.synology.me/v1/event-risk/preview?src=a) |
| Is gas cheap or expensive now? | [gas-pulse](https://strawberryking.synology.me/v1/gas-pulse/preview?src=a) |
| What does power cost in the Netherlands today? | [nl-today](https://strawberryking.synology.me/v1/nl-today/preview?src=a) |
| Is the crypto market rising broadly? | [signal](https://strawberryking.synology.me/v1/signal/preview?src=a) |
| Does this token have red flags? | [token-check](https://strawberryking.synology.me/v1/token-check/preview?src=a) |

Guide: [make an OpenAI agent check a token before it buys](guides/openai-agents-token-check.md).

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
