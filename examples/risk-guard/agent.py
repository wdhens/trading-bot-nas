#!/usr/bin/env python3
"""Crypto risk guard: a trading bot's go/no-go gate from one paid regime call (about $0.02 over x402).

    pip install "x402[evm,requests]"
    export X402_PRIVATE_KEY=0x...     # small hot wallet with a little USDC on Base; never your main wallet
    python agent.py               # whole market
    python agent.py --coin ETH    # one coin
    python agent.py --json        # machine output; exit code 0 = ok to trade, 3 = stand down
    python agent.py --loop --max-usd-per-day 0.20   # stay on: free check every 15 min, pay only when the regime changed

Use it as a pre-trade check: `python agent.py && ./my_bot.sh`. Rule-based feed, not investment advice.
"""
import argparse
import json
import os
import sys
import time
import urllib.request

BASE = os.getenv("DATA_DESK_URL", "https://strawberryking.synology.me")
STAND_DOWN = {"risk_off", "liquidity_stress"}
OK = {"risk_on", "neutral"}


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
    elif label in OK:
        verdict = "ok"
    else:  # a label this script does not know: be careful
        verdict = "reduce_size"
    return verdict, "{} (confidence {}): {}".format(label, dec.get("confidence"), dec.get("reason"))


def loop(max_usd_per_day: float, every_sec: int = 900, max_age_sec: int = 86400) -> None:
    """One paid read at the start, then a free /v1/changed check; pays again on a change or after max_age_sec."""
    paid_at, spent, verdict = 0, [], None
    while True:
        now = int(time.time())
        try:
            url = "{}/v1/changed?feed=/v1/regime&since={}".format(BASE, paid_at or now)
            with urllib.request.urlopen(url, timeout=30) as r:
                check = json.load(r)
            price = check["answer"]["price_usd"]
            spent = [(t, usd) for t, usd in spent if now - t < 86400]
            due = not paid_at or check["changed"] is True or now - paid_at >= max_age_sec
            if due and sum(usd for _, usd in spent) + price > max_usd_per_day:
                print(json.dumps({"ts": now, "verdict": "unknown", "why": "daily budget reached, old read may be out of date"}), flush=True)
            elif due:
                spent.append((now, price))  # counted before the call, so a failed call can never overspend
                verdict, why = decide(paid_get("/v1/regime"))
                paid_at = now
                print(json.dumps({"ts": now, "verdict": verdict, "why": why}), flush=True)
            elif check["changed"] is None:
                print(json.dumps({"ts": now, "verdict": verdict, "why": "change unknown: " + check["why"]}), flush=True)
        except Exception as e:  # noqa: BLE001 - network trouble: say so and try again next round
            print(json.dumps({"ts": now, "verdict": "unknown", "why": str(e)[:200]}), flush=True)
        time.sleep(every_sec)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--loop", action="store_true", help="whole market only; free change check every 15 minutes")
    ap.add_argument("--max-usd-per-day", type=float, default=0.20)
    a = ap.parse_args()
    if a.loop:
        if a.coin:
            ap.error("--loop follows the whole market; leave out --coin")
        loop(a.max_usd_per_day)
    d = paid_get("/v1/regime" + ("?coin=" + a.coin.upper() if a.coin else ""))
    verdict, why = decide(d)
    if a.json:
        print(json.dumps({"verdict": verdict, "why": why, "hint": (d.get("decision") or {}).get("action_hint")}))
    else:
        print("{}: {}\nHint: {}".format(verdict.upper(), why, (d.get("decision") or {}).get("action_hint")))
    return 3 if verdict == "stand_down" else 0


if __name__ == "__main__":
    sys.exit(main())
