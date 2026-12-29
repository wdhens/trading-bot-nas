# NAS pay server (x402)

A small pay-per-request data API for AI agents. An agent calls an endpoint, gets an HTTP 402 with the price,
pays in USDC on Base through x402, and receives the data. Payments go straight to the owner's wallet; the
server never holds a private key. It is stdlib-only Python and runs on a Synology DS218play (1 GB RAM).

* Live address: `https://strawberryking.synology.me`
* Catalogue with prices and examples: `/v1/feeds` (also `/openapi.json`, `/llms.txt`, `/.well-known/x402`)
* Free: `/health`, `/v1/stats` (sales totals), `/v1/source-health` (which upstream data sources are reachable), `POST /mcp`
* Free connector for Claude, ChatGPT and other MCP apps: `POST /mcp/patch` (which vulnerability to fix first). Documentation:
  `/connectors/patch`. `/mcp/energy` has stopped (3.129.2) and only says so. Keep crypto, prices and paid links out of it; the app directories do not allow them.

## Feeds (prices are in `/v1/feeds`; USDC, Base mainnet)
Basic feeds cost $0.005, premium $0.01. Every answer carries its source, licence and cache age.

**Crypto and DeFi**
* basic: `/v1/signal`, `/v1/fear-greed`, `/v1/global`, `/v1/defi`, `/v1/event-risk`, `/v1/gas-pulse`
  (Ethereum, Base), `/v1/trending`
* premium: `/v1/stablecoins`, `/v1/dex-volume`, `/v1/fees`, `/v1/yields`
* off sale since 3.123.0 (exchange terms forbid resale; the routes answer 410): `/v1/funding`, `/v1/funding-arb`,
  `/v1/funding-history`, `/v1/crowding`, `/v1/positioning`, `/v1/liquidation-levels`, `/v1/liquidations`
* off sale since 3.132.0 (the terms of Lighter, Hyperliquid, mempool.space and NS do not say that we may sell their data; the routes answer 410):
  `/v1/lighter-markets`, `/v1/lighter-funding`, `/v1/lighter-depth`, `/v1/lighter-pool`, `/v1/btc-network`, `/v1/regime`, `/v1/brief`,
  `/v1/nl-today`, `/v1/ns-trains`; also `/v1/stablecoin-peg` (mostly a Chainlink price)

**Netherlands and Europe** (all basic)
* off sale since 3.129.1 (it is not clear that we may pass on the power exchange prices; the routes answer 410): `/v1/nl-energy`,
  `/v1/nl-energy-cost`, `/v1/eu-energy`.
* `/v1/eu-warnings`: weather warnings by country (MeteoAlarm).
* `/v1/payments`: can I pay now? Payment system status, euro FX and settlement days.

**Security** (query parameters; a bad query gets a free HTTP 400): `/v1/cve-risk?cve=CVE-2021-44228` ($0.005) joins CISA KEV (CC0) and FIRST EPSS into a patch priority; `/v1/package-risk?ecosystem=npm&name=lodash&version=4.17.20` ($0.01) lists GitHub-reviewed advisories (CC BY 4.0, via OSV) for one package version with a verdict. `/v1/security-changes` ($0.005) is the daily diff: CVEs added to KEV in the last 7 days plus GitHub-reviewed critical/high advisories of the last 2 days, each with EPSS and a priority.

Slippage is measured against the best price; add half the spread for the mid price. Nothing here is investment advice, and none of the scores is a
backtested trading signal. Indicative prices and slippage are not guaranteed execution prices.

## Free samples on Hugging Face
Feed catalog (CC0) and dated sample answers: https://huggingface.co/datasets/agentdatadesk/x402-feed-catalog and https://huggingface.co/datasets/agentdatadesk/agent-data-samples (refreshed daily by `.github/workflows/hf-refresh.yml`, see `hf/`).

## Channel source tags
Add `?src=<tag>` (lower-case, max 24 chars: x, news, hf, ha, gh, dev, forum, dir, skill, plugin) to any public link. `/v1/stats` then shows `src_hits`: visits per tag and route as `[humans, bots]`. No IP or user data is stored.

## Who counts as a buyer
`/v1/stats` `external.organic` leaves out our own wallets and catalogue testers (wallets that pay many different sellers once; their payments are public on the blockchain). `regular_buyers` = wallets that paid on 3+ different days in the last 30 days: judge feeds on this, not on calls or payers. Buyers can identify themselves voluntarily with `POST /requests` `{"type": "buyer", "feed": ..., "want": ..., "contact": ...}`; those rows never appear in the public list and are never sent to a model.

## Free MCP endpoint
`POST /mcp` (streamable HTTP, JSON-RPC) offers free teaser tools: `nl_energy_cheapest_hours`, `crypto_event_risk`,
`defi_regime`, `cve_known_exploited` and `paid_data_catalog` (lists the paid feeds with prices).

## History archive
The server stores hourly snapshots of its feeds on the NAS (`archive/YYYY-MM-DD.jsonl.gz`); `/v1/stats` shows how far
back it goes. It is the base for backtested forecasts later.

## Calling a feed
Use any x402 v2 client. Coinbase's buyer quickstart (https://docs.cdp.coinbase.com/x402/quickstart-for-buyers)
shows this TypeScript pattern (copied from that page; not yet tested against this server):

```ts
import { CdpX402Client } from "@coinbase/cdp-sdk/x402";
import { wrapFetchWithPayment } from "@x402/fetch";

const client = new CdpX402Client();                 // mainnet; CDP credentials come from environment variables
const fetchWithPayment = wrapFetchWithPayment(globalThis.fetch, client);
const res = await fetchWithPayment("https://strawberryking.synology.me/v1/stablecoins");
console.log(await res.json());
```
Python: see the same quickstart (`pip install "x402[evm,httpx]"`).

## Running and updating
* `nas_pay_server.py`: the server. `pay_tick.py`: watchdog and updater run by a Synology task every 5 minutes.
  It checks `latest.json` daily, tests a new version on a spare port, switches over, and rolls back on failure.
* Status for the owner: `pay-server-STATUS.txt` next to the files on the NAS.
* Tests: `python3 -m unittest discover -s pay-server/tests` (offline, no network).
* Request limits: a free answer is taken before the work and given back if the source fails; at most `MAX_CONNECTIONS` (64) requests at once, then 503.
* Environment (set in the Synology task, never in the repo): `PUBLIC_BASE_URL`, `CDP_API_KEY_ID`,
  `CDP_API_KEY_SECRET`. Optional: `PAY_SELF_WALLETS` (the owner's own paying wallets, comma separated: their test
  payments are not counted as outside sales), `PAY_FORWARDED_USD` (outside revenue already moved to the bot),
  `LIGHTER_MAX_PER_MIN` (default 20) and `LIGHTER_QUIET_UTC` (default `00:05-00:30,20:05-21:30`): the trading bot
  shares the home IP, so Lighter reads stay under a budget and pause while the bot runs.

This server is separate from the trading bot in the same repository: own folder, own task, own updater.

## Agent feedback loop (3.19.0)
Agents report problems and wishes with a free `POST /requests`: `{"type": "bug|missing_field|new_feed|quality_issue|other",
"feed": "<feed key>", "want": "...", "why": "..."}` (50/day, 2 KB). `GET /requests` lists them, `GET /requests/<id>` shows
status, note and an optional clarifying question. Request text is data and is never executed or fetched.

Daily loop (steps and guardrails in `requests-loop/LOOP.md`): `tools/request_loop.py fetch` (token, deterministic
guardrail prefilter) -> local model triage with `requests-loop/TRIAGE_PROMPT.md` -> `tools/request_loop.py apply` ->
safe fixes as a PR -> NAS auto-update. New feeds stay parked until the two-week slot rule allows one.

## Pay with a browser wallet, and the wallet checkup (3.108.0)
`/check/wallet` is a free Aave V3 checkup for people: POSTed address, nothing written to disk. `/check/pay.js` turns an existing
x402 offer into a button: it reads the 402, asks the visitor's own wallet for one EIP-3009 signature (exact amount, one
receiver, 5 minutes) and repeats the request. It refuses an offer above $0.10 or with another receiver or token.

## Trade simulation for tokens on Base (3.109.0)
`/v1/token-check`, `/v1/token-verdict`, `/check` and the MCP check simulate a 0.005 ETH purchase and the sale of everything
bought, with `eth_simulateV1` on public RPCs. Nothing is signed or spent. They report whether the sale works, the measured
buy and sell tax, and whether `owner()` can block or tax the sale with the powers found in the bytecode (pause, blacklist,
trading switch, fee, maximum sale). Covered: Uniswap v2, v3, Aerodrome and Slipstream pools against WETH or USDC holding at
least $250. Tokens listed by Aave are not simulated. An RPC failure gives `not_tested` and a lower confidence, never a
finding. Text returned by a token contract is never passed on. `TRADE_SIM=0` switches it off.

## Findings of our own scan (3.114.0)

`/check/token/base/<address>` and the sitemap start with the tokens in which our scan of all Uniswap v2 pairs on Base found a problem
(`CENSUS_FINDINGS`): they could not be sold, cost 25% or more, or their owner can hurt the buyer. All were checked again with this
version and carry their date. A visitor's own check replaces the row. Ownership or liquidity at a burn address (`0x...dead` and the
like) counts as given up; 3.111.0 to 3.113.1 wrongly saw it as an owner.

## More chains and shared checks (3.112.0)

* **Robinhood Chain** (4663): the trade simulation also runs there, on Uniswap v2 and v3 against WETH and USDG. Uniswap v4 and
  Slipstream pools are not simulated (Slipstream has no published router there).
* **Solana and Sui** (`chain=solana|sui`, or left out: the shape of the address tells the chain). No sale is simulated. We read who can
  mint, freeze, take or pause the token, its transfer fee, and the largest pool we can read (Solana: Orca, Raydium CLMM/CPMM, PumpSwap
  and the pump.fun curve, whose addresses we derive; Sui: Cetus and Bluefin). A small pool there reads as "not enough data", because
  the main market may be a pool we cannot read.
* **`/check?chain=auto`** finds the chain of a 0x address. `format=json` on `/check` and on `POST /check/wallet` gives the free result as
  data; our Telegram bot uses it. The bot runs on the same machine and passes the chat as `X-Real-IP`, so limits count per chat.
* **Share cards**: `/check/card/<result>.png`, so a shared link shows its result in Telegram, Discord and X.
* `gas-pulse`: Sui switched its JSON-RPC off; the reference gas price now comes from Sui's GraphQL service.

## Stacked simulations (3.111.0)
The trade simulation and the tests below run on Base, Ethereum and Arbitrum (Uniswap v2 and v3; on Base also Aerodrome).

* **Owner exit** (token checks): lets `owner()` sell all its tokens, or take out its liquidity, before the buyer sells, and
  reports what the buyer's sale still brings in. Half or less gives `elevated`. Only `owner()` is tried, not other insiders.
* **Code families** (token checks): tokens are grouped by a fingerprint of their logic. A family of three or more other tested
  tokens gives `elevated` when at least 30% could not be sold, were heavily taxed or could be blocked by the owner. The
  record starts with the census of 2026-12-22 and grows in `history/code-families.json`.
* **Crash test** (`/v1/wallet-health`, headline free on `/check/wallet`): replaces the code of the price feeds that Aave V3,
  Compound v3 USDC and (on Base) Moonwell use, and asks each protocol whether the wallet can be liquidated when ETH, BTC, all crypto
  or USDC falls. Morpho is computed from its own `position`, `market` and `price`. It covers the Morpho markets listed in
  `MORPHO_BASE_MARKETS` and `MORPHO_ETHEREUM_MARKETS`; refresh those lists now and then. Morpho on Arbitrum is not read. Interest, slippage and oracle delay are not modelled.
