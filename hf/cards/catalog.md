---
license: cc0-1.0
pretty_name: x402 Data Feed Catalog (57 pay-per-call feeds for AI agents)
language:
- en
tags:
- x402
- mcp
- ai-agents
- api-catalog
- usdc
- base
- electricity-prices
- defi
- crypto-derivatives
- cve
- fx
size_categories:
- n<1K
task_categories:
- other
---

# x402 Data Feed Catalog

A machine-readable catalog of the pay-per-call data feeds served at `https://strawberryking.synology.me`. Each feed is a plain HTTP GET that returns compact JSON with a fixed shape. There is no account and no API key: payment is made per call with the [x402](https://x402.org) protocol in USDC on Base (`eip155:8453`), and you are only charged when data is delivered.

Columns (`feeds.jsonl`, `feeds.csv`): `path`, `url`, `title`, `description`, `price_usd`, `network`, `cache_ttl_sec`, `optional_params`, `sources`.

Topics: EU and Dutch electricity prices, crypto market and derivatives (funding, liquidations, positioning), DeFi (TVL, stablecoins, lending and yields), security (CVE and package risk), FX, signed point-in-time records.

## How an agent uses it

- Free live catalog: `https://strawberryking.synology.me/v1/feeds`
- Agent instructions: `https://strawberryking.synology.me/llms.txt`
- OpenAPI: `https://strawberryking.synology.me/openapi.json`
- MCP (free discovery endpoint, streamable HTTP): `https://strawberryking.synology.me/mcp`, also in the official MCP registry as `io.github.wdhens/paid-data-feeds`
- Try before paying: send header `X-Trial: 1` for a few free answers per client.

This file is a snapshot of the catalog; prices and feeds can change, the live catalog is authoritative. See also the companion dataset `agent-data-samples` for real sample answers.

## License

The catalog metadata is released under CC0 1.0. The data served by the feeds has its own sources and licences, listed in the `sources` column.
