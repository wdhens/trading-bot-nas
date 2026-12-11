# Cross-market opportunity engine

Paid route `/v1/opportunity/cross-market` on the Agent Data Desk pay server (x402 v2, USDC on Base).

| file | role |
|---|---|
| `engine.py` | validation and deterministic maths (no network) |
| `collector.py` | read-only bridge from the server's own caches; atomic `context.json` |
| `telemetry.py` | SQLite demand ledger, salted HMAC wallets, owner/canary flag |
| `weekly_report.py` | markdown report with the 90-day gate (10 paying wallets, 5 repeat within 30 days); changes nothing |
| `health_check.py` | discovery and 402 checks against the live server |
| `examples/agent_x402_client.py` | minimal agent client |

The pay server imports these from `./cross_market_engine` on the NAS; `pay_tick.py` keeps them in sync, pinned by
sha256 (bump the pins in a release when a file changes; `pay-server/tests` fails otherwise).

Day-ahead prices (NL, BE, DE-LU) come from the Energy-Charts API and are sold only for zones whose own licence text
allows commercial reuse (CC BY / CC0); other zones are listed under `regions_not_resold`. Callers can always pass
their own `price_eur_per_mwh` + `price_basis`.
