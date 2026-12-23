# Crypto risk guard

One call to `/v1/regime` (about $0.02 USDC on Base, x402, no account or API key) returns a label
(`risk_on`, `risk_off`, `neutral`, `liquidity_stress`), confidence and reason.
`agent.py` turns it into `ok`, `stand_down` or `reduce_size` (for a label it doesn't know) and an exit code your bot can branch on.

```bash
pip install "x402[evm,requests]"
export X402_PRIVATE_KEY=0x...   # small hot wallet, a little USDC on Base
python agent.py --coin ETH && ./run_my_strategy.sh
```

To keep it running, let it check for free and pay only when the regime changed (one JSON line per new verdict):

```bash
python agent.py --loop --max-usd-per-day 0.20
```

The free check is `GET /v1/changed?feed=/v1/regime&since=<unix time of your last paid answer>`; it also covers
`/v1/signal`. `changed: null` means unknown, not unchanged.

Not investment advice. Rule-based, with evidence per component in the full response.
Free preview of the response shape: the 402 reply of `GET /v1/regime` carries a sample.
