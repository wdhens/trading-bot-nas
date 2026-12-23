---
name: agent-data-desk
description: Use when an agent is about to buy, swap or accept a token and needs a red-flag check first, or needs small, compact, licence-clear data answers (liquidity pool risk, DeFi/crypto regime, Dutch and EU power prices, security advisories) from Agent Data Desk via x402 micro-payments.
---
# Agent Data Desk

Pay-per-call data API for AI agents. Each answer is a compact fixed-shape JSON that carries its source, licence and cache age, and every paid answer comes with an Ed25519-signed, checkable receipt. Prices are about $0.003-0.05 per call; read the exact price per route from `/v1/feeds`.

- Live server: https://strawberryking.synology.me
- Catalogue with prices and examples (free): `GET /v1/feeds`; also `/openapi.json`, `/llms.txt`, `/.well-known/x402`
- Free samples: https://huggingface.co/datasets/agentdatadesk/agent-data-samples
- Free MCP teaser tools: `POST /mcp`
- Free before paying: `GET /v1/<feed>/preview` (last stored real answer with field types), `GET /status` (uptime, per-feed freshness), `X-Trial: 1` header (a few free answers per client)

## How to call
1. `GET /v1/feeds` and pick a route.
2. Call it with any x402 v2 client. The 402 lists USDC on Base first, then Polygon and Solana. Arbitrum and Avalanche are listed only on feeds priced at least twice their network fee (about $0.01 and up). Pay on the chain you hold.
3. Cheaper for repeat use: `/v1/credit` ($0.50 once, a bearer token worth $0.60 of calls, `Authorization: Bearer <token>`). A 30-day all-feeds pass at `/v1/pass` ($5 USDC once, fair use 1,000 calls/day, no auto-renew) exists in release 3.91.0: use it only if `/v1/pass` is listed in `/v1/feeds`.
4. Every paid answer carries a signed receipt (`receipt`, Ed25519 over the path, time and a hash of the data). Verify it with the public key at `GET /v1/signing-key`, so you can prove what data you were given and when.
5. Use the answer's `source`, `licence` and cache-age fields to decide whether it is fresh enough.

## When to use which route
- DeFi and crypto state: `/v1/regime`, `/v1/defi`, `/v1/yields`, `/v1/stablecoins`, `/v1/funding`
- Dutch and EU power: `/v1/nl-energy`, `/v1/eu-energy`
- Crypto risk and events: `/v1/event-risk`, `/v1/crowding`, `/v1/funding-arb`, `/v1/token-risk`
- Before buying a token or entering a liquidity pool: check for free first at [the token check](https://strawberryking.synology.me/check?src=a), `/check/token/<chain>/<0x address>` or `/check/pool/<chain>/<ETH-USDC>` (a web page) or with the MCP tool `check_token_or_pool` (use it only if `tools/list` shows it). Paid JSON: `/v1/token-check?token=0x...&chain=base` ($0.005, short, before every trade), `/v1/token-verdict` ($0.02, four dimensions with reasons), `/v1/pool-verdict?pool=ETH-USDC` ($0.05, fees against impermanent loss plus both tokens). Watching a position: `/v1/token-track`, `/v1/pool-track` ($1 for 30 days). None of these simulates a buy or sell, and none ever says "safe"
- Security: `/v1/cve-risk?cve=...`, `/v1/package-risk?ecosystem=npm&name=...&version=...`, `/v1/security-changes`

Unpaid or invalid requests are refused before payment, and upstream failures are not charged. Questions or missing data: `POST /requests` (free).

Nothing here is investment advice. Check `/v1/feeds` for the current list: it is the source of truth.
