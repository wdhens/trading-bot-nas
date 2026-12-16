#!/usr/bin/env python3
"""Discoverability proof: where do our routes rank in Coinbase Bazaar search for fixed buyer questions?

Runs a fixed question set (keep it fixed so runs compare) against the CDP discovery search API and records, per
question, the best rank of any resource on OUR_HOST in the top LIMIT. Writes JSON to the output folder.
Usage: python3 search_rank.py [out_dir]
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

OUR_HOST = "strawberryking.synology.me"
LIMIT = 20
API = "https://api.cdp.coinbase.com/platform/v2/x402/discovery/search?query={}&limit={}"
QUESTIONS = [
    "electricity price netherlands", "day-ahead power price germany", "cheapest hours to charge ev",
    "european electricity prices", "dynamic energy tariff", "home solar output", "weather warnings europe",
    "crypto funding rate", "perpetual funding rate btc", "funding rate arbitrage", "open interest positioning",
    "crypto market regime", "risk on risk off crypto", "crowded long short", "crypto trading signal",
    "fear and greed index", "bitcoin network fees mempool", "ethereum gas price", "orderbook depth",
    "defi tvl", "protocol tvl", "stablecoin supply depeg", "dex volume", "defi fees revenue", "yield apy",
    "crypto event calendar fomc", "token unlocks", "cve exploit probability", "known exploited vulnerability",
    "npm package vulnerability", "dependency security check", "fx exchange rate usd eur", "currency conversion",
    "dutch train disruptions", "netherlands public holidays", "point in time historical data",
    "ask a data question", "prepaid credit data api", "price alert", "agent discoverability checklist",
    "x402 seller guide", "mcp server data feeds",
    # 3.58.0 DeFi buyer phrases (none found us on 2026-12-11 before the alias routes)
    "aave apy", "usdc lending rate", "stablecoin peg", "where to park usdc", "impermanent loss", "lending rates", "lp pool apr", "uniswap v3 fee apr", "should i provide liquidity",
    "depeg", "hyperliquid vault",
    # 3.67.0 new decision routes
    "eth staking yield", "health factor", "aerodrome apr", "liquidation levels", "macro calendar",
    "liquidations", "crypto liquidations",
    # 2026-12-16 buyer-agent category queries (Agentic-Research-Marketplace fixed strings) and themes
    "real-time stock market data financial quotes OHLCV", "news articles headlines search sentiment",
    "crypto funding rates liquidations market regime", "defi tvl yields stablecoin liquidity",
    "electricity power prices europe energy", "bitcoin mining profitability electricity cost",
]


def search(q):
    req = urllib.request.Request(API.format(urllib.parse.quote(q), LIMIT), headers={"User-Agent": "search-rank/1"})
    with urllib.request.urlopen(req, timeout=40) as r:
        d = json.load(r)
    items = d.get("resources") or d.get("items") or []
    for i, it in enumerate(items, 1):
        if OUR_HOST in str(it.get("resource") or ""):
            return i, str(it.get("resource")).split(OUR_HOST, 1)[1]
    return None, None


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "."
    rows = []
    for q in QUESTIONS:
        try:
            rank, path = search(q)
        except Exception as exc:  # noqa: BLE001
            rank, path = "error", str(exc)[:80]
        rows.append({"q": q, "rank": rank, "path": path})
        time.sleep(1.5)
    ok = [r for r in rows if isinstance(r["rank"], int)]
    res = {"ts": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime()), "questions": len(QUESTIONS), "limit": LIMIT,
           "found_top20": len(ok), "top3": sum(1 for r in ok if r["rank"] <= 3),
           "top1": sum(1 for r in ok if r["rank"] == 1),
           "errors": sum(1 for r in rows if r["rank"] == "error"), "rows": rows}
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "search-rank-{}.json".format(res["ts"][:10])), "w") as fh:
        json.dump(res, fh, indent=1)
    print(json.dumps({k: v for k, v in res.items() if k != "rows"}))


if __name__ == "__main__":
    main()
