---
name: agent-data-desk
description: Use when an agent needs small, compact, licence-clear data answers (DeFi/crypto regime, Dutch and EU power prices, security advisories) from Agent Data Desk via x402 micro-payments.
---
# Agent Data Desk

Pay-per-call data API for AI agents. Each answer is a compact fixed-shape JSON that carries its source, licence and cache age. Prices are $0.003-0.05 per call.

- Live server: https://strawberryking.synology.me
- Catalogue with prices and examples (free): `GET /v1/feeds`; also `/openapi.json`, `/llms.txt`, `/.well-known/x402`
- Free samples: https://huggingface.co/datasets/agentdatadesk/agent-data-samples
- Free MCP teaser tools: `POST /mcp`

## How to call
1. `GET /v1/feeds` and pick a route.
2. Call it with any x402 v2 client. The 402 lists USDC on Base first, and on Polygon, Arbitrum, Avalanche and Solana once release 3.90.0 is live. Pay on the chain you hold.
3. Use the answer's `source`, `licence` and cache-age fields to decide whether it is fresh enough.

## When to use which route
- DeFi and crypto state: `/v1/regime`, `/v1/defi`, `/v1/yields`, `/v1/stablecoins`, `/v1/funding`
- Dutch and EU power: `/v1/nl-energy`, `/v1/eu-energy`
- Security: `/v1/cve-risk?cve=...`, `/v1/package-risk?ecosystem=npm&name=...&version=...`, `/v1/security-changes`

Nothing here is investment advice. Check `/v1/feeds` for the current list: it is the source of truth.
