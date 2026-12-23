"""Does our check warn before a new pool is emptied? Base, at moments in the past. Standard library only.

    python3 tools/pool_age.py <pools file from trap_history.py> <result file> --seed N [--n 300] [--minute 20] [--part 0/6] [--skip file ...]

Many frauds block no sale: the maker takes the money out of the pool. A sale test cannot see that. This test follows random new pools.

Rules, fixed on 2026-12-23 before the first run of the new warning (pool_money_age). The warning was designed on 1,800 other pools (seed 77):
  sample    random new pools, never used before (--skip), nothing else is used to choose them.
  moment    --minute minutes after the pool was made. Only pools with $250 or more at that moment count.
  emptied   a day later the pool holds less than 10% of the money it had at that moment.
  warned    our trading level is critical at that moment.
  pass      at least 90% of 20 or more emptied pools warned.
  Result 2026-12-23, server 3.119.0: Base, seed 301, minute 5: 192 of 195 emptied pools warned (3 could not be tested). BNB Chain, pairs made in the ten minutes
  before 110 random moments of the last ten days: 194 of 194 warned. No red flag on 229 random ordinary tokens (210 BNB Chain, 19 Base).
  Nearly every new pool is emptied, so this shows that the age is read right and that age is a good warning, not that we can tell a good new pool from a bad one.
  The other side, false alarms on ordinary tokens, is measured with chain_accuracy.py: a critical age on a random traded token counts there.
"""
import argparse
import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trap_history as H  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pools")
    ap.add_argument("out")
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--minute", type=int, default=20)
    ap.add_argument("--part", default="0/1")
    ap.add_argument("--skip", nargs="*", default=[])
    a = ap.parse_args()
    m, (part, of) = H.acc.server(), map(int, a.part.split("/"))
    c, head = m.SIM_CHAINS[H.CHAIN], int(H.rpc(m, "eth_blockNumber", []), 16)
    used = set()
    for f in a.skip:
        with open(f) as fh:
            used |= set(json.load(fh))
    with open(a.pools) as fh:
        todo = [p for p in json.load(fh) if p["block"] < head - H.DAY - a.minute * 300 and p["token"] not in used]
    random.Random(a.seed).shuffle(todo)
    real, now = m._rpc, {}

    def usd(pool, block):
        def bal(coin):
            return int(real(m.SIM_RPCS[H.CHAIN][0], "eth_call", [{"to": c[coin], "data": "0x70a08231" + m._addr_arg(pool)}, hex(block)], timeout=20) or "0x0", 16)
        return max(bal("weth") / 1e18 * 3300, bal("usdc") / 1e6)

    def old(url, method, params, timeout=8):
        if method == "eth_getBlockByNumber" and params[0] == "latest":
            params = [hex(now["at"])] + list(params[1:])
        elif method == "eth_blockNumber":
            return hex(now["at"])
        else:
            params = [hex(now["at"]) if p == "latest" else p for p in params]
        return real(m.SIM_RPCS[H.CHAIN][0], method, params, timeout=20)
    m._rpc, m.recent_buyers, rows = old, lambda *x, **k: [], []
    for p in todo[:a.n][part::of]:
        now["at"] = p["block"] + a.minute * 300
        try:
            then = usd(p["pool"], now["at"])
            if then < 250:
                continue
            later = usd(p["pool"], now["at"] + H.DAY)
            sim = m.build_trade_sim(p["token"], None, "", H.CHAIN)
            level = m.sim_trading_dim(sim)["level"] if sim.get("tested") else "not_tested"
        except Exception as exc:  # noqa: BLE001
            rows.append(dict(p, error=str(exc)[:80]))
            continue
        rows.append(dict(p, usd=round(then), day_later=round(later), emptied=later < 0.1 * then, level=level, age=sim.get("pool_money_age"), why=sim.get("why")))
    with open(a.out, "w") as fh:
        json.dump(rows, fh)
    score(rows)


def score(rows):
    ok = [r for r in rows if "error" not in r]
    bad, fine = [r for r in ok if r["emptied"]], [r for r in ok if not r["emptied"]]
    print(json.dumps({"pools": len(ok), "errors": len(rows) - len(ok), "emptied": len(bad), "warned": sum(r["level"] == "critical" for r in bad), "not_tested": sum(r["level"] == "not_tested" for r in bad),
                      "kept_their_money": len(fine), "warned_too": sum(r["level"] == "critical" for r in fine), "passed": len(bad) >= 20 and sum(r["level"] == "critical" for r in bad) >= 0.9 * len(bad)}))


if __name__ == "__main__":
    main()
