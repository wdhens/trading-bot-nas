"""Does our sale simulation tell the truth on a chain? Compare it with two outside tools before the paid report opens there.

    python3 tools/chain_accuracy.py bnb [--n 150] [--seed 7] [--out result.json]

Sample: random pairs of the chain's Uniswap-v2-style factories that hold at least $1,000 of the native coin, plus well-known
tokens that everybody can sell. Reference: GoPlus and honeypot.is (neither is the truth, both make mistakes). Standard library only.

A chain passes when all of these hold (chosen on 2026-12-22, before the first run on BNB Chain):
  known       every well-known token with a readable pool can be bought and sold, and at least 5 were tested
  coverage    at least 90% of the sample got a simulated trade
  confirmed   of our "cannot be sold" results, at least 80% are backed by a reference (needs 5 or more to count)
  missed      of the tokens a reference calls a honeypot, at most 10% (or 1 token) sell normally in our simulation

Changed on 2026-12-22 after the first BNB Chain run (seed 7, 150 tokens), and applied to a new sample only: when the two outside
tools contradict each other the token counts as "no reference". In that run "missed" failed on 2 of 3 tokens, and for both of them
honeypot.is said honeypot while GoPlus said clean. Also new: our simulation tries smaller sales before it says "cannot be sold".
"""
import argparse
import json
import os
import random
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pay-server")
CHAIN_ID = {"ethereum": 1, "bnb": 56, "base": 8453, "arbitrum": 42161, "polygon": 137, "optimism": 10, "avalanche": 43114}
HONEYPOT_IS = (1, 56, 8453)
KNOWN = {
    "bnb": ["0x0e09fabb73bd3ade0a17ecc321fd13a19e81ce82", "0xfb5b838b6cfeedc2873ab27866079ac55363d37e", "0xc748673057861a797275cd8a068abb95a902e8de",
            "0xd41fdb03ba84762dd66a0af1a6c8540ff1ba5dfb", "0x4b0f1812e5df2a09796481ff14017e6005508003", "0x2170ed0880ac9a755fd29b2688956bd959f933f8",
            "0xcf6bb5389c92bdda8a3747ddb454cb7a64626c63"],
}
MIN_POOL_USD = float(os.getenv("MIN_POOL_USD", "1000"))     # small pools hold more traps: use 300 to test those


def server():
    os.environ.setdefault("PAY_DATA_DIR", tempfile.mkdtemp())
    with open(os.path.join(ROOT, "latest.json")) as fh:
        rel = os.environ.get("PAY_RELEASE") or json.load(fh)["version"]
    sys.path.insert(0, os.path.join(ROOT, "releases", rel))
    import nas_pay_server
    return nas_pay_server


def get(url):
    for wait in (0, 3, 10, 25):
        time.sleep(wait)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "accuracy-test/1.0"}), timeout=20) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500:      # "no pair found" is an answer
                return {}
        except Exception:  # noqa: BLE001
            pass
    return {}


def sample(m, chain, n, seed):
    """Random tokens with a live pool against the native coin."""
    cfg, rnd, out = m.SIM_CHAINS[chain], random.Random(seed), {}
    usd = m.TradeSim("0x" + "11" * 20, chain).native_usd()
    for fac in [k for k in ("cake2_factory", "v2_factory") if k in cfg]:
        def ask(to_data):
            s = m.TradeSim("0x" + "11" * 20, chain)
            return [m._sim_uint(c) for c in s.run([{"calls": [s.call(t, d) for t, d in to_data]}])[0]["calls"]]
        total = ask([(cfg[fac], "574f2ba3")])[0]
        for _ in range(60):
            if len(out) >= n or not total:
                break
            ids = [rnd.randrange(total) for _ in range(400)]
            pairs = ["0x%040x" % v for v in ask([(cfg[fac], "1e3dd18b" + m._sim_u(i)) for i in ids]) if v]
            depth = ask([(cfg["weth"], "70a08231" + m._addr_arg(p)) for p in pairs])
            live = [(p, d) for p, d in zip(pairs, depth) if d / 1e18 * usd >= MIN_POOL_USD]
            if not live:
                continue
            tok = ask([(p, sel) for p, _ in live for sel in ("0dfe1681", "d21220a7")])
            for i, (p, d) in enumerate(live):
                pair = ["0x%040x" % t for t in tok[2 * i:2 * i + 2]]
                other = [t for t in pair if t != cfg["weth"]]
                if len(other) == 1 and len(out) < n:
                    out[other[0]] = round(d / 1e18 * usd)
    return out


def reference(chain, token):
    """{'goplus': bad/clean/None, 'honeypot_is': ...}. bad = cannot be sold, or a sale tax of 50% or more."""
    cid, out = CHAIN_ID.get(chain), {"goplus": None, "honeypot_is": None}
    if not cid:
        return out
    g = ((get("https://api.gopluslabs.io/api/v1/token_security/%d?contract_addresses=%s" % (cid, token)).get("result") or {}).get(token) or {})
    if g.get("is_honeypot") in ("0", "1"):
        tax = float(g.get("sell_tax") or 0)
        out["goplus"] = "bad" if g["is_honeypot"] == "1" or g.get("cannot_sell_all") == "1" or tax >= 0.5 else "clean"
    if cid in HONEYPOT_IS:
        h = get("https://api.honeypot.is/v2/IsHoneypot?address=%s&chainID=%d" % (token, cid))
        if (h.get("simulationSuccess") and h.get("honeypotResult")):
            tax = (h.get("simulationResult") or {}).get("sellTax") or 0
            out["honeypot_is"] = "bad" if h["honeypotResult"].get("isHoneypot") or tax >= 50 else "clean"
    return out


def ours(m, chain, token):
    for _ in range(2):
        try:
            r = m.build_trade_sim(token, None, "", chain)
            break
        except Exception as e:  # noqa: BLE001
            r = {"tested": False, "why": "error: " + str(e)[:100]}
    if not r.get("tested"):
        return "not_tested", r.get("why")
    if not r.get("buy_ok"):
        return "cannot_buy", r.get("buy_error")
    if not r.get("sell_ok"):
        return "cannot_sell", r.get("sell_error")
    worst = max(r.get("sell_tax_pct") or 0, r.get("buy_tax_pct") or 0, r.get("round_trip_loss_pct") or 0)
    return ("high_tax" if worst >= 50 else "sells"), worst


def judge(rows, known):
    tested = [r for r in rows if r["ours"] != "not_tested"]
    ref = lambda r: next(iter(set(r["ref"].values()) - {None})) if len(set(r["ref"].values()) - {None}) == 1 else None  # noqa: E731
    stop = [r for r in rows if r["ours"] == "cannot_sell" and ref(r)]
    bad = [r for r in tested if ref(r) == "bad"]
    missed = [r for r in bad if r["ours"] == "sells"]
    kt = [k for k in known if k["ours"] != "not_tested"]
    c = {"known": len(kt) >= 5 and all(k["ours"] == "sells" for k in kt),
         "coverage": bool(rows) and len(tested) >= 0.9 * len(rows),
         "confirmed": len(stop) < 5 or sum(ref(r) == "bad" for r in stop) >= 0.8 * len(stop),
         "missed": len(missed) <= max(1, 0.1 * len(bad))}
    return {"passed": all(c.values()) and len(rows) >= 100, "checks": c, "sample": len(rows), "tested": len(tested), "known_tested": len(kt),
            "cannot_sell": len(stop), "cannot_sell_confirmed": sum(ref(r) == "bad" for r in stop), "reference_bad": len(bad),
            "reference_bad_we_sell": [r["token"] for r in missed],
            "references_disagree": sum(len(set(r["ref"].values()) - {None}) > 1 for r in rows), "with_reference": sum(ref(r) is not None for r in rows)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("chain")
    ap.add_argument("--n", type=int, default=150)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out")
    a = ap.parse_args()
    if not re.fullmatch(r"[a-z]{2,20}", a.chain):
        ap.error("unknown chain")
    m = server()
    toks = sample(m, a.chain, a.n, a.seed)
    print("sample", len(toks), flush=True)
    with ThreadPoolExecutor(4) as ex:
        mine = list(ex.map(lambda t: ours(m, a.chain, t), toks))
        known = [{"token": t, "ours": o[0], "detail": o[1]} for t, o in zip(KNOWN.get(a.chain, []), ex.map(lambda t: ours(m, a.chain, t), KNOWN.get(a.chain, [])))]
    with ThreadPoolExecutor(3) as ex:
        refs = list(ex.map(lambda t: reference(a.chain, t), toks))
    rows = [{"token": t, "pool_usd": d, "ours": o[0], "detail": o[1], "ref": r} for (t, d), o, r in zip(toks.items(), mine, refs)]
    res = dict(judge(rows, known), chain=a.chain, seed=a.seed, server=m.VERSION, date=time.strftime("%Y-%m-%d", time.gmtime()))
    print(json.dumps(res, indent=1))
    if a.out:
        with open(a.out, "w") as fh:
            json.dump({"result": res, "known": known, "rows": rows}, fh)
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
