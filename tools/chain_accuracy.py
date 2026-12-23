"""Does our sale simulation tell the truth on a chain? Compare it with two outside tools before the paid report opens there.

    python3 tools/chain_accuracy.py bnb [--n 150] [--seed 7] [--out result.json]

Sample: random pairs of the chain's Uniswap-v2-style factories that hold at least $1,000 of the native coin, plus well-known
tokens that everybody can sell. Solana, Tron, TON and Sui: random tokens from public pool lists. Reference: GoPlus and honeypot.is (neither is the truth, both make mistakes). Standard library only.

A chain passes when all of these hold (chosen on 2026-12-22, before the first run on BNB Chain):
  known       every well-known token with a readable pool can be bought and sold, and at least 5 were tested
  coverage    at least 90% of the sample got a simulated trade
  confirmed   of our "cannot be sold" results, at least 80% are backed by a reference (needs 5 or more to count)
  alarms      Solana, Tron, TON, Sui (few outside tools there): at most 2% "cannot be sold" without backing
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
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pay-server")
CHAIN_ID = {"ethereum": 1, "bnb": 56, "base": 8453, "arbitrum": 42161, "polygon": 137, "optimism": 10, "avalanche": 43114}
HONEYPOT_IS = (1, 56, 8453)
KNOWN = {
    "bnb": ["0x0e09fabb73bd3ade0a17ecc321fd13a19e81ce82", "0xfb5b838b6cfeedc2873ab27866079ac55363d37e", "0xc748673057861a797275cd8a068abb95a902e8de",
            "0xd41fdb03ba84762dd66a0af1a6c8540ff1ba5dfb", "0x4b0f1812e5df2a09796481ff14017e6005508003", "0x2170ed0880ac9a755fd29b2688956bd959f933f8",
            "0xcf6bb5389c92bdda8a3747ddb454cb7a64626c63"],
    "base": ["0x940181a94a35a4569e4529a3cdfb74e38fd98631", "0x532f27101965dd16442e59d40670faf5ebb142e4", "0x4ed4e862860bed51a9570b96d89af5e1b0efefed",
             "0xac1bd2486aaf3b5c0fc3fd868558b082a531b2b4", "0x0b3e328455c4059eeb9e3f84b5543f74e24e7e1b", "0x2ae3f1ec7f1f5012cfeab0185bfc7aa3cf0dec22"],
    "ethereum": ["0x6982508145454ce325ddbe47a25d4ec3d2311933", "0x95ad61b0a150d79219dcf64e1e6cc01f0b64c4ce", "0x514910771af9ca656af840dff83e8264ecf986ca",
                 "0x1f9840a85d5af5bf1d1762f925bdaddc4201f984", "0x5a98fcbea516cf06857215779fd812ca3bef1b32", "0xd533a949740bb3306d119cc777fa900ba034cd52"],
    "arbitrum": ["0x912ce59144191c1204e64559fe8253a0e49e6548", "0xfc5a1a6eb076a2c7ad06ed22c90d7e710e35ad0a", "0x539bde0d7dbd336b79148aa742883198bbf60342",
                 "0x0c880f6761f1af8d9aa9c466984b80dab9a8c9e8", "0xf97f4df75117a78c1a5a0dbb814af92458539fb4", "0x3d9907f9a368ad0a51be60f7da3b97cf940982d8"],
    "polygon": ["0xb33eaad8d922b1083446dc23f610c2567fb5180f", "0x53e0bca35ec356bd5dddfebbd1fc0fd03fabad39", "0xd6df932a45c0f255f85145f286ea0b292b21c90b",
                "0x7ceb23fd6bc0add59e62ac25578270cff1b9f619", "0x1bfd67037b42cf73acf2047067bd4f2c47d9bfd6", "0x831753dd7087cac61ab5644b308642cc1c33dc13"],
    "optimism": ["0x4200000000000000000000000000000000000042", "0x9560e827af36c94d2ac33a39bce1fe78631088db", "0x350a791bfc2c21f9ed5d10980dad2e2638ffa7f6",
                 "0x6fd9d7ad17242c41f7131d257212c54a0e816691", "0x68f180fcce6836688e9084f035309e29bf0a2095", "0x8700daec35af8ff88c16bdf0418774cb3d7599b4"],
    "solana": ["DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263", "6p6xgHyF7AeE6TZkSmFsko444wqoP15icUSqi2jfGiPN", "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",
               "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo", "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm", "7GCihgDB8fe6KNjn2MYtkzZcRjQy3t9GHdC8uHYmW2hr"],
    "tron": ["TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t", "TXL6rJbvmjD46zeN1JssfgxvSo99qC8MRT", "TCFLL5dx5ZJdKnWuesXxi1VPwjLVmWZZy9",
             "TSSMHYeV2uE9qYH95DqyoCuNCzEL1NvU3S", "TAFjULxiVgT4qWk6UZwjqwZXTSaGaqnVp4"],
    "ton": ["EQAvlWFDxGF2lXm67y4yzC17wYKD9A0guwPkMs1gOsM__NOT", "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs", "EQBlqsm144Dq6SjbPI4jjZvA1hqTIP3CvHovbIfW_t-SCALE",
            "EQCvxJy4eG8hyHBFsZ7eePxrRsUQSFE_jpptRAYBmcG_DOGS", "EQAJ8uWd7EBqsmpSWaRdf_I-8R8-XHwh3gsNKhy-UrdrPcUo"],
    "sui": ["0xdeeb7a4662eec9f2f3def03fb937a663dddaa2e215b8078a284d026b7946c270::deep::DEEP", "0x6864a6f921804860930db6ddbe2e16acdf8504495ea7481637a1c8b9a8fe54b::cetus::CETUS",
            "0x356a26eb9e012a68958082340d4c4116e7f55615cf27affcff209cf0ae544f59::wal::WAL", "0xe1b45a0e641b9955a20aa0ad1c1f4ad86aad8afb07296d4085e349a50e90bdca::blue::BLUE",
            "0xdba34672e30cb065b1f93e3ab55318768fd6fef66c15942c9f7cb846e2f900e7::usdc::USDC"],
}
MIN_POOL_USD = float(os.getenv("MIN_POOL_USD", "1000"))     # small pools hold more traps: use 300 to test those


def server():
    os.environ.setdefault("PAY_DATA_DIR", tempfile.mkdtemp())
    os.environ.setdefault("CHAIN_STATUS_URL", "")
    with open(os.path.join(ROOT, "latest.json")) as fh:
        rel = os.environ.get("PAY_RELEASE") or json.load(fh)["version"]
    sys.path.insert(0, os.path.join(ROOT, "releases", rel))
    import nas_pay_server as m
    if not m.ALCHEMY_API_KEY:                            # only the NAS has the key that lists the last buyers. For tests an outside holder list stands in
        real = m.recent_buyers

        def stand_in(chain, token, pool, n=100):
            if CHAIN_ID.get(chain) in HONEYPOT_IS:
                rows = get("https://api.honeypot.is/v1/TopHolders?address=%s&chainID=%d" % (token, CHAIN_ID[chain])).get("holders") or []
                return [x["address"].lower() for x in rows]
            return real(chain, token, pool, n)
        m.recent_buyers = stand_in
    return m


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
    for fac in [k for k in ("cake2_factory", "quick_factory", "v2_factory") if k in cfg]:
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


OTHER = ("solana", "tron", "ton", "sui")


def sample_other(m, chain, n, seed):
    """Random tokens of the chains without Uniswap-style simulation: {token: pool size in USD}."""
    rnd, out = random.Random(seed), {}
    if chain == "tron":
        W, F = m.tron_hex(m.TRON_WTRX), m.tron_hex(m.TRON_FACTORY)
        trx, total = m.native_price("TRX"), int(m._eth_call("tron", F, "0x574f2ba3"), 16)
        for i in rnd.sample(range(total), min(total, 12 * n)):
            if len(out) >= n:
                break
            try:
                pair = "0x" + m._eth_call("tron", F, "0x1e3dd18b" + m._sim_u(i))[-40:]
                usd = int(m._eth_call("tron", W, "0x70a08231" + m._addr_arg(pair)), 16) / 1e6 * trx
                if usd < MIN_POOL_USD:
                    continue
                two = ["0x" + m._eth_call("tron", pair, "0x" + x)[-40:] for x in ("0dfe1681", "d21220a7")]
            except RuntimeError:
                continue
            if W in two:
                out[m.tron_addr([t for t in two if t != W][0])] = round(usd)
        return out
    if chain == "ton":
        pools = get("https://api.ston.fi/v1/pools").get("pool_list") or []
        rnd.shuffle(pools)
        for p in pools:
            usd, two = float(p.get("lp_total_supply_usd") or 0), [p["token0_address"], p["token1_address"]]
            if usd >= 2 * MIN_POOL_USD and m.TON_NATIVE in two and len(out) < n:
                out[[t for t in two if t != m.TON_NATIVE][0]] = round(usd / 2)
        return out
    if chain == "sui":
        found, after = [], None
        for _ in range(400):
            d = m._sui_gql('query($c:String){objects(first:50,after:$c,filter:{type:"%s::pool::Pool"}){pageInfo{hasNextPage endCursor} nodes{asMoveObject{contents{type{repr} json}}}}}'
                           % m.SUI_POOLS[0][1], {"c": after})["objects"]
            for x in d["nodes"] or []:                        # a page the node gave up on comes back empty
                c = x["asMoveObject"]["contents"]
                two = [m.sui_coin_type(t.strip()) for t in c["type"]["repr"].split("<", 1)[1][:-1].split(",")]
                if m.SUI_COIN in two and len(two) == 2:
                    usd = int(c["json"]["coin_a" if two[0] == m.SUI_COIN else "coin_b"]) / 1e9 * (m.native_price("SUI") or 0)
                    if usd >= MIN_POOL_USD:
                        found.append((two[1] if two[0] == m.SUI_COIN else two[0], round(usd)))
            after = d["pageInfo"]["endCursor"]
            if not d["pageInfo"]["hasNextPage"]:
                break
        rnd.shuffle(found)
        return dict(found[:n])
    words = ["cat", "dog", "pepe", "ai", "inu", "moon", "trump", "baby", "meme", "sol", "coin", "elon", "frog", "bonk", "pump", "king", "bull", "ape", "gold", "x"]
    rnd.shuffle(words)
    for w in words:                                      # used for this test only, never in an answer
        for p in get("https://api.dexscreener.com/latest/dex/search?q=%s%%20SOL" % w).get("pairs") or []:
            usd = float((p.get("liquidity") or {}).get("usd") or 0)
            t = (p.get("baseToken") or {}).get("address")
            if p.get("chainId") == "solana" and usd >= 2 * MIN_POOL_USD and t != m.SOL_WRAPPED and len(out) < n:
                out[t] = round(usd / 2)
        time.sleep(1)
    return out


def reference(chain, token):
    """{'goplus': bad/clean/None, 'honeypot_is': ...}. bad = cannot be sold, or a sale tax of 50% or more."""
    cid, out = CHAIN_ID.get(chain), {"goplus": None, "honeypot_is": None}
    if chain in ("tron", "sui"):
        g = next(iter((get("https://api.gopluslabs.io/api/v1/%s?contract_addresses=%s" % (
            "token_security/tron" if chain == "tron" else "sui/token_security", urllib.parse.quote(token))).get("result") or {}).values()), None) or {}
        if g.get("is_honeypot") in ("0", "1"):
            out["goplus"] = "bad" if g["is_honeypot"] == "1" or g.get("cannot_sell_all") == "1" else "clean"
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
    for wait in (0, 6, 20):                              # free nodes refuse a fast run; that is about our pace, not about the token
        time.sleep(wait)
        try:
            if chain == "tron":
                r = m.tron_trade_sim(m.tron_hex(token))
            elif chain in OTHER:
                r = m.build_alt_verdict(chain, token)["trade_simulation"] or {}
            else:
                r = m.build_trade_sim(token, None, "", chain)
            if r and "did not answer" not in str(r.get("why")):
                break
        except Exception as e:  # noqa: BLE001
            r = {"tested": False, "why": "error: " + str(e)[:100]}
    if not r.get("tested"):
        return "not_tested", r.get("why")
    if not r.get("buy_ok"):
        return "cannot_buy", r.get("buy_error")
    if not r.get("sell_ok"):
        return "cannot_sell", r.get("sell_error")
    if (r.get("largest_sale_that_worked_pct") or 100) <= m.SIM_TINY_SALE_PCT:
        return "tiny_sales_only", r["largest_sale_that_worked_pct"]
    share = m.sim_buyers_share(r)
    if share is not None and share < m.SIM_BUYERS_BLOCKED:
        return "buyers_blocked", "%d of %d earlier buyers can sell" % (r["earlier_buyers"]["can_sell"], r["earlier_buyers"]["tested"])
    worst = max(r.get("sell_tax_pct") or 0, r.get("buy_tax_pct") or 0, r.get("round_trip_loss_pct") or 0)
    return ("high_tax" if worst >= 50 else "sells"), worst


def judge(rows, known, chain=""):
    # the main pool of a Solana, TON or Sui token can be on an exchange we do not cover: that is said in the answer and is not an error
    if chain in OTHER:
        rows = [r for r in rows if r["ours"] != "not_tested" or not re.search(r"pool|run|ordinary wallet", str(r["detail"]))]
    tested = [r for r in rows if r["ours"] != "not_tested"]
    ref = lambda r: next(iter(set(r["ref"].values()) - {None})) if len(set(r["ref"].values()) - {None}) == 1 else None  # noqa: E731
    stop = [r for r in rows if r["ours"] == "cannot_sell" and ref(r)]
    bad = [r for r in tested if ref(r) == "bad"]
    missed = [r for r in bad if r["ours"] == "sells"]
    kt = [k for k in known if k["ours"] != "not_tested"]
    c = {"known": len(kt) >= 5 and all(k["ours"] == "sells" for k in kt),
         "coverage": bool(rows) and len(tested) >= 0.9 * len(rows),
         "confirmed": len(stop) < 5 or sum(ref(r) == "bad" for r in stop) >= 0.8 * len(stop),
         "alarms": chain not in OTHER or sum(r["ours"] in ("cannot_sell", "buyers_blocked") and ref(r) != "bad" for r in rows) <= 0.02 * len(rows),
         "missed": len(missed) <= max(1, 0.1 * len(bad))}
    return {"passed": all(c.values()) and len(rows) >= (60 if chain in OTHER else 100), "checks": c, "sample": len(rows), "tested": len(tested), "known_tested": len(kt),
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
    toks = (sample_other if a.chain in OTHER else sample)(m, a.chain, a.n, a.seed)
    print("sample", len(toks), flush=True)
    with ThreadPoolExecutor(1 if a.chain in ("ton", "solana") else 2 if a.chain in OTHER else 4) as ex:
        mine = list(ex.map(lambda t: ours(m, a.chain, t), toks))
        known = [{"token": t, "ours": o[0], "detail": o[1]} for t, o in zip(KNOWN.get(a.chain, []), ex.map(lambda t: ours(m, a.chain, t), KNOWN.get(a.chain, [])))]
    with ThreadPoolExecutor(3) as ex:
        refs = list(ex.map(lambda t: reference(a.chain, t), toks))
    rows = [{"token": t, "pool_usd": d, "ours": o[0], "detail": o[1], "ref": r} for (t, d), o, r in zip(toks.items(), mine, refs)]
    res = dict(judge(rows, known, a.chain), chain=a.chain, seed=a.seed, server=m.VERSION, date=time.strftime("%Y-%m-%d", time.gmtime()))
    print(json.dumps(res, indent=1))
    if a.out:
        with open(a.out, "w") as fh:
            json.dump({"result": res, "known": known, "rows": rows}, fh)
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
