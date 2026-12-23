# Restricted agent wallet
Separate small USDC-on-Base wallet (CDP server wallet "agent-budget") for automatic x402 test buys and home-sensor node payouts.
Not the person's main wallet and not the trading account. Holds only the budget the person sends.

- Limits (state/limits.json): $2/day, $20/month, $1 max single spend, max 10 spends/hour, caps never above `funded_usd`.
- Payees: allowlist only (own addresses + x402 sellers). Anomaly (oversize spend, burst) auto-pauses.
- Balance never negative: every spend is checked against the live on-chain balance first.
- Claude may raise/lower daily/monthly via `wallet_guard.set_limits(reason, ...)`; each change is logged with its reason in state/limits_log.jsonl. A raise above `funded_usd` is refused; topping up is a fund move by the person, then `funded_usd` is updated.
- Keys: CDP keys are in env only (NAS task / laptop), never committed. state/ is gitignored.
Tests: `python3 -m unittest agent-wallet/tests/test_guard.py`

## Test buys (x402)
`python x402_buy.py <url> <purpose> <max_usd>` (max_usd = the price you expect; a higher price is refused) signs an x402 payment with the CDP wallet only if wallet_guard allows it
(payTo allowlisted, within caps, no overdraw); the spend is logged in state/spend_log.jsonl.
Callable from other jobs: `from x402_buy import buy; buy(url, purpose, max_usd)`. Needs `pip install cdp-sdk "x402[evm,requests]"` (Python 3.12 on the laptop).
Adding a seller as payee: `wallet_guard.set_limits(reason, allow=[...existing + new])` after Claude vetted it.
