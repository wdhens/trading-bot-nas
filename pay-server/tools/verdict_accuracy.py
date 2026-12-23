#!/usr/bin/env python3
"""Accuracy gate for the token check: one command per chain, PASS or FAIL against thresholds fixed beforehand.

    python3 tools/verdict_accuracy.py --chain base              # held-out half, the only half that counts
    python3 tools/verdict_accuracy.py --chain base --split design   # the half that may be used to change rules

1. Reads the receipts of randomly drawn recent blocks and collects every token that was really swapped (Uniswap v2, v3, v4 and
   Aerodrome-type events, whatever the pool), with the wallets that really sold it.
2. Runs the full token verdict of the release in latest.json (or --release) on them.
3. Labels them without our own simulation: real sellers in the blocks, GoPlus and honeypot.is. These tools have errors too.
Everything is cached in --work, so a stopped run continues where it was. A chain needs an entry in SIM_CHAINS and SIM_RPCS.
Outside tools are for measuring only; nothing of them goes into the product. Exit code 0 = PASS, 1 = FAIL, 2 = too few tokens.
"""
import argparse
import collections
import hashlib
import importlib.util
import json
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
# Fixed on 2026-12-22 before any held-out result was seen. Do not loosen them to let a chain pass.
HIGH_RISK = ("HIGH_RISK_FOUND", "AVOID")      # AVOID: the name before 3.125.0
MAX_WRONG_AVOID_PCT, MAX_BAD_CLEAN_PCT, MIN_BAD_CAUGHT_PCT, MIN_TESTED_PCT, MAX_ONE_KIND_PCT = 2.0, 5.0, 80.0, 70.0, 60.0
MIN_GOOD, MIN_BAD = 100, 20
SWAPS = {"0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822": "v2",
         "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67": "v3",
         "0x40e9cecb9f5f1f1c5b9c97dec2917b7ee92e57ba5563708daca94dd84ad7112f": "v4",
         "0xb3e2773606abfd36b5bd91394b3a54d1398336c65005baf7bf7a05efeffaf75b": "aerodrome"}
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
LOCK = threading.Lock()


def get(url, body=None, tries=3):
    err = ""
    for i in range(tries):
        try:
            req = urllib.request.Request(url, json.dumps(body).encode() if body else None,
                                         {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"})
            return json.loads(urllib.request.urlopen(req, timeout=40).read())
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {"error": "404"}
            err = str(exc)
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
        time.sleep(2 * (i + 1))
    raise RuntimeError(err[:120])


class Store:
    """Append-only cache: key -> value, failures are not kept."""

    def __init__(self, path):
        self.path, self.d = path, {}
        if os.path.exists(path):
            for line in open(path):
                try:
                    r = json.loads(line)
                    self.d[r["k"]] = r["v"]
                except ValueError:
                    pass

    def do(self, key, fn):
        if key in self.d:
            return self.d[key]
        try:
            v = fn()
        except Exception as exc:  # noqa: BLE001
            return {"error": str(exc)[:160]}
        with LOCK:
            self.d[key] = v
            with open(self.path, "a") as fh:
                fh.write(json.dumps({"k": key, "v": v}) + "\n")
        return v


def half(token):
    return "design" if int(hashlib.sha256(token.encode()).hexdigest()[:2], 16) < 128 else "held"


def harvest(url, blocks, days, seed, path):
    """Tokens moved in or out of a pool in a transaction with a swap, with the wallets that sold."""
    rpc = lambda m, p: get(url, {"jsonrpc": "2.0", "id": 1, "method": m, "params": p}).get("result")
    head = int(rpc("eth_blockNumber", []), 16)
    ts = lambda n: int(rpc("eth_getBlockByNumber", [hex(n), False])["timestamp"], 16)
    span = int(days * 86400 / max(0.05, (ts(head) - ts(head - 5000)) / 5000.0))
    toks, stat = {}, collections.Counter()

    def one(n):
        try:
            rec = rpc("eth_getBlockReceipts", [hex(n)])
        except Exception:  # noqa: BLE001
            rec = None
        with LOCK:
            stat["read" if rec is not None else "failed"] += 1
            for tx in rec or []:
                pools = {l["address"].lower(): SWAPS[l["topics"][0]] for l in tx["logs"] if l["topics"] and l["topics"][0] in SWAPS}
                for l in tx["logs"] if pools else ():
                    if len(l["topics"]) != 3 or l["topics"][0] != TRANSFER:
                        continue
                    for topic, side in ((1, "buys"), (2, "sells")):
                        pool = "0x" + l["topics"][topic][-40:].lower()
                        if pool in pools:
                            t = toks.setdefault(l["address"].lower(), {"buys": 0, "sells": 0, "sellers": [], "venues": []})
                            t[side] += 1
                            if pools[pool] not in t["venues"]:
                                t["venues"].append(pools[pool])
                            if side == "sells" and len(t["sellers"]) < 30 and tx["from"].lower() not in t["sellers"]:
                                t["sellers"].append(tx["from"].lower())
    pick = random.Random(seed).sample(range(head - span, head - 5), min(blocks, span - 10))
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(one, pick))
    json.dump({"head": head, "days": days, "blocks": dict(stat), "tokens": toks}, open(path, "w"))


def labels(tok, seen, gp, hp):
    """good / bad / unclear, without our own simulation (definitions fixed beforehand, see the threshold file)."""
    g = ((gp or {}).get("result") or {}).get(tok) or {}
    tax = lambda x: float(x) if str(x or "").replace(".", "", 1).isdigit() else 0.0
    h, s = (hp or {}).get("honeypotResult") or {}, (hp or {}).get("simulationResult") or {}
    hp_sim_bad = bool(h.get("isHoneypot")) and (hp.get("simulationSuccess") is False or "DETECTED" not in str(h.get("honeypotReason")).upper()) or (s.get("sellTax") or 0) >= 50
    any_flag = g.get("is_honeypot") == "1" or g.get("cannot_sell_all") == "1" or tax(g.get("sell_tax")) >= 0.25 or h.get("isHoneypot") or (s.get("sellTax") or 0) >= 25
    known = bool(g) or bool(h)
    if (g.get("is_honeypot") == "1" or g.get("cannot_sell_all") == "1" or hp_sim_bad) and len(seen["sellers"]) < 2:
        return "bad"
    return "good" if known and not any_flag and len(seen["sellers"]) >= 5 else "unclear"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--chain", required=True)
    ap.add_argument("--split", default="held", choices=("held", "design", "all"), help="all = both halves, only for tokens never used before (with --exclude)")
    ap.add_argument("--blocks", type=int, default=4000)
    ap.add_argument("--days", type=float, default=2.5)
    ap.add_argument("--max", type=int, default=600, help="tokens to check")
    ap.add_argument("--minutes", type=float, default=0, help="stop after this long and report what is there (0 = no limit)")
    ap.add_argument("--extra", help="JSON list of more token addresses, for example suspected traps")
    ap.add_argument("--exclude", help="JSON list of tokens that were used before and are left out")
    ap.add_argument("--harvest-only", action="store_true", help="collect the traded tokens and stop")
    ap.add_argument("--release", default="")
    ap.add_argument("--work", default="/tmp/verdict-accuracy")
    ap.add_argument("--report-only", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.work, exist_ok=True)
    os.environ["PAY_DATA_DIR"] = os.path.join(a.work, "data")
    os.makedirs(os.environ["PAY_DATA_DIR"], exist_ok=True)
    rel = a.release or json.load(open(os.path.join(HERE, "..", "latest.json")))["version"]
    spec = importlib.util.spec_from_file_location("nas_pay_server", os.path.join(HERE, "..", "releases", rel, "nas_pay_server.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    url, path = m.SIM_RPCS[a.chain][0], os.path.join(a.work, "tokens_{}.json".format(a.chain))
    if not os.path.exists(path):
        harvest(url, a.blocks, a.days, 1, path)
    if a.harvest_only:
        return 0
    used = {t.lower() for t in json.load(open(a.exclude))} if a.exclude else set()
    got = json.load(open(path))
    seen = got["tokens"]
    extra = {t.lower() for t in json.load(open(a.extra))} if a.extra else set()
    for t in extra:
        seen.setdefault(t, {"buys": 0, "sells": 0, "sellers": [], "venues": []})
    skip = {str(v).lower() for v in m.SIM_CHAINS[a.chain].values()}
    pool = [t for t in sorted(seen) if a.split in ("all", half(t)) and t not in skip and t not in used]
    random.Random(2).shuffle(pool)
    # tokens many people sold, and tokens bought but hardly sold, first: those are the ones that can be labelled
    pool.sort(key=lambda t: 0 if len(seen[t]["sellers"]) >= 5 or t in extra else 1 if seen[t]["buys"] and len(seen[t]["sellers"]) < 2 else 2)
    pick = pool[:a.max]
    st = Store(os.path.join(a.work, "cache_{}.jsonl".format(a.chain)))
    cid = int(get(url, {"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []})["result"], 16)
    end = time.time() + a.minutes * 60 if a.minutes else None
    late = lambda: end is not None and time.time() > end
    code = hashlib.sha256(open(m.__file__, "rb").read()).hexdigest()[:10]       # another version of the check never reuses old answers
    k_v = lambda t: "verdict|{}|{}".format(code, t)

    def goplus(t):
        r = get("https://api.gopluslabs.io/api/v1/token_security/{}?contract_addresses={}".format(cid, t), tries=1)
        if r.get("code") != 1:
            time.sleep(10)
            raise RuntimeError("GoPlus: " + str(r.get("message")))
        return {"result": {x: {k: y.get(k) for k in ("is_honeypot", "cannot_sell_all", "cannot_buy", "buy_tax", "sell_tax")} for x, y in (r.get("result") or {}).items()}}

    def honeypot(t):
        r = get("https://api.honeypot.is/v2/IsHoneypot?address={}&chainID={}".format(t, cid))
        return {k: r.get(k) for k in ("honeypotResult", "simulationResult", "simulationSuccess", "simulationError", "error")}

    def verdict(t):
        r = m.build_verdict_token(a.chain, t)
        why = str((r.get("trade_simulation") or {}).get("why") or "")
        if "did not answer" in why:
            raise RuntimeError(why)
        return {"decision": r["answer"]["decision"], "reason": r["answer"]["reason"], "symbol": r["answer"]["symbol"], "evidence": r.get("evidence"),
                "listed": r["answer"].get("recognized_protocol_reserve"), "trade": r["factors"].get("trade_test"), "flags": r["factors"].get("flags"),
                "owner_kind": r["factors"].get("owner_kind"), "depth": r["factors"].get("pool_depth_usd")}

    def run(kind, fn, workers, gap):
        def one(t):
            if late():
                return
            key = k_v(t) if kind == "verdict" else kind + "|" + t
            if key not in st.d:
                st.do(key, lambda: fn(t))
                time.sleep(gap)
        with ThreadPoolExecutor(workers) as ex:
            list(ex.map(one, pick))
    if not a.report_only:
        jobs = [threading.Thread(target=run, args=x) for x in (("verdict", verdict, 4, 0), ("goplus", goplus, 1, 2.0), ("honeypot", honeypot, 2, 0.3))]
        for j in jobs:
            j.start()
        for j in jobs:
            j.join()
    rows = [(t, labels(t, seen[t], st.d.get("goplus|" + t), st.d.get("honeypot|" + t)), st.d[k_v(t)]) for t in pick if k_v(t) in st.d]
    report(a, rel, got, rows)


def report(a, rel, got, rows):
    good, bad = [r for r in rows if r[1] == "good"], [r for r in rows if r[1] == "bad"]
    kind = lambda v: (v.get("evidence") or {}).get("kind") or "none"
    tested = lambda v: bool((v.get("trade") or {}).get("tested"))
    empty = lambda v: kind(v) == "no_market"       # sold by many a few days ago, emptied since: that is a finding
    pct = lambda n, d: 100.0 * n / d if d else 0.0
    bt = [r for r in bad if tested(r[2])]
    kinds = collections.Counter(kind(v) for _, _, v in rows)
    top = kinds.most_common(1)[0] if kinds else ("none", 0)
    checks = [
        ("wrong HIGH_RISK_FOUND on good tokens", sum(v["decision"] in HIGH_RISK for _, _, v in good), len(good), MIN_GOOD, lambda p: p <= MAX_WRONG_AVOID_PCT, "<= {}%".format(MAX_WRONG_AVOID_PCT)),
        ("bad tokens with no red flags", sum(v["decision"].startswith("NO_MAT") for _, _, v in bad), len(bad), MIN_BAD, lambda p: p <= MAX_BAD_CLEAN_PCT, "<= {}%".format(MAX_BAD_CLEAN_PCT)),
        ("tested bad tokens: HIGH_RISK_FOUND or measured problem", sum(v["decision"] in HIGH_RISK or kind(v) == "measured_problem" for _, _, v in bt), len(bt), MIN_BAD, lambda p: p >= MIN_BAD_CAUGHT_PCT, ">= {}%".format(MIN_BAD_CAUGHT_PCT)),
        ("good tokens: trade tested, Aave-listed or found empty", sum(tested(v) or bool(v.get("listed")) or empty(v) for _, _, v in good), len(good), MIN_GOOD, lambda p: p >= MIN_TESTED_PCT, ">= {}%".format(MIN_TESTED_PCT)),
        ("largest single evidence kind ({})".format(top[0]), top[1], len(rows), MIN_GOOD, lambda p: p <= MAX_ONE_KIND_PCT, "<= {}%".format(MAX_ONE_KIND_PCT))]
    print("{} | release {} | {} half | {} tokens checked: {} good, {} bad, {} unclear | blocks {}".format(
        a.chain, rel, a.split, len(rows), len(good), len(bad), len(rows) - len(good) - len(bad), got.get("blocks")))
    code = 0
    for name, n, d, need, ok, rule in checks:
        res = "TOO FEW" if d < need else "PASS" if ok(pct(n, d)) else "FAIL"
        code = 1 if res == "FAIL" else code or (2 if res == "TOO FEW" else 0)
        print("  {:8} {:52} {:4}/{:<4} {:5.1f}%  (rule {})".format(res, name, n, d, pct(n, d), rule))
    for lab, rs in (("good", good), ("bad", bad), ("all", rows)):
        print("  {:5} decisions {}".format(lab, dict(collections.Counter(v["decision"] for _, _, v in rs).most_common())))
        print("  {:5} kinds     {}".format(lab, dict(collections.Counter(kind(v) for _, _, v in rs).most_common())))
    print("RESULT", {0: "PASS", 1: "FAIL", 2: "TOO FEW TOKENS"}[code])
    json.dump([{"token": t, "label": l, **v} for t, l, v in rows], open(os.path.join(a.work, "rows_{}_{}.json".format(a.chain, a.split)), "w"))
    sys.exit(code)


if __name__ == "__main__":
    main()
