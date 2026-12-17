---
title: Agent Data Desk feed finder
emoji: 📡
colorFrom: blue
colorTo: gray
sdk: gradio
app_file: app.py
pinned: false
license: mit
short_description: MCP tools to find and preview pay-per-call data feeds
tags:
- mcp-server
- x402
- ai-agents
- data-api
- electricity-prices
- defi
- cve
---

# Agent Data Desk feed finder (MCP)

Free MCP server with three tools: `find_feeds` (search 57 pay-per-call data feeds), `preview_feed` (free sample in the real answer shape) and `how_to_pay` (x402 steps). The feeds themselves are served by `https://strawberryking.synology.me` and paid per call with x402 in USDC on Base; this Space takes no payments.

Topics: EU and Dutch electricity prices, crypto derivatives, DeFi (TVL, yields, Aave, stablecoins), CVE and package risk, ECB FX, signed point-in-time records.

MCP endpoint: `https://agentdatadesk-feed-finder.hf.space/gradio_api/mcp/` (also in the official MCP registry as `io.github.wdhens/paid-data-feeds` for the direct server). Catalog dataset: [agentdatadesk/x402-feed-catalog](https://huggingface.co/datasets/agentdatadesk/x402-feed-catalog). Not financial advice.
