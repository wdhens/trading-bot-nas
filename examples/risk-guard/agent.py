#!/usr/bin/env python3
"""Crypto risk guard: a trading bot's go/no-go gate from one paid regime call (about $0.02 over x402).

    pip install "x402[evm,requests]"
    export X402_PRIVATE_KEY=0x...     # small hot wallet with a little USDC on Base; never your main wallet
    python agent.py               # whole market
    python agent.py --coin ETH    # one coin
    python agent.py --json        # machine output; exit code 0 = ok to trade, 3 = stand down

Use it as a pre-trade check: `python agent.py && ./my_bot.sh`. Rule-based feed, not investment advice.
"""
import argparse
import json
import os
import sys

BASE = os.getenv("DATA_DESK_URL", "https://strawberryking.synology.me")
STAND_DOWN = {"risk_off", "liquidity_stress"}
REDUCE = {"crowded_long", "crowded_short"}


def paid_get(path: str) -> dict:
    from eth_account import Account
    from x402 import x402ClientSync
    from x402.http.clients.requests import x402_requests
    from x402.mechanisms.evm.exact import ExactEvmScheme
    from x402.mechanisms.evm.signers import EthAccountSigner

    key = os.environ.get("X402_PRIVATE_KEY")
    if not key:
        raise RuntimeError("Set X402_PRIVATE_KEY (a small hot wallet with USDC on Base)")
    client = x402ClientSync()
    client.register("eip155:*", ExactEvmScheme(EthAccountSigner(Account.from_key(key))))
    r = x402_requests(client).get(BASE + path, timeout=30)
    r.raise_for_status()  # 502/504 = not charged; retry later
    return r.json()["data"]


def decide(d: dict) -> tuple[str, str]:
    dec = d.get("decision") or {}
    label = dec.get("label", "unknown")
    if label in STAND_DOWN:
        verdict = "stand_down"
    elif label in REDUCE:
        verdict = "reduce_size"
    else:
        verdict = "ok"
    return verdict, "{} (confidence {}): {}".format(label, dec.get("confidence"), dec.get("reason"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    d = paid_get("/v1/regime" + ("?coin=" + a.coin.upper() if a.coin else ""))
    verdict, why = decide(d)
    if a.json:
        print(json.dumps({"verdict": verdict, "why": why, "hint": (d.get("decision") or {}).get("action_hint")}))
    else:
        print("{}: {}\nHint: {}".format(verdict.upper(), why, (d.get("decision") or {}).get("action_hint")))
    return 3 if verdict == "stand_down" else 0


if __name__ == "__main__":
    sys.exit(main())
