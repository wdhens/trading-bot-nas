"""Test our token check on Base at moments in the past, with labels made from real trades. Standard library only.

    python3 tools/trap_history.py pools  <file> [--from-back 10000000] [--to-back 100000]    new pools, read from the factories
    python3 tools/trap_history.py label  <pools file> <labels file> --seed N [--want 40] [--minutes 60]
    python3 tools/trap_history.py test   <labels file> <result file>

Traps die within days, so a test on today's tokens finds almost none. The free Base node answers logs and eth_simulateV1 for old blocks.

Rules, fixed on 2026-12-23 before the first run:
  sample   new Uniswap v2, v3 and Aerodrome pools against WETH or USDC, in random order (the seed). Nothing of our own check is used to choose them.
  window   the first 24 hours of the pool (432,000 blocks). A buyer is a wallet that got the token straight from the pool, a seller one that sent
           the token to it. The pool, the token itself, burn addresses and whoever put in the first liquidity do not count.
  trap     at least 10 different buyers, and at most 5% of them ever sold in the window.
  normal   at least 10 different buyers, and at least 40% of them sold. Everything in between is left out: we don't know what it is.
  moment   the block after the median buyer: half of the buyers came later, and those are the people a check could have warned.
  counts   only when the pool holds at least $250 of WETH or USDC at that moment.
  earlier buyers for buyers_test: the last 100 buyers before that moment, as the NAS gets them from Alchemy.
  caught   as in chain_traps.py: cannot be bought or sold, 50% or more lost, tiny sales only, or fewer than half of 5 or more earlier buyers can sell.
  pass     at least 20 traps and at least 90% caught, and at most 5% of at least 40 normal tokens called a trap.
  A trap that still let everybody sell at that moment and was closed later counts as missed too: the buyer lost the money all the same.
Corrected before any token was tested or labelled as trap or normal: a Base block takes 0.2 seconds, not 2, so the window was 2.4 hours.
Changed on 2026-12-23, also before any token was tested: at least 10 buyers instead of 20, for traps and normal tokens alike. Of the first 4,000
pools only 3 were traps, so the whole period would not give 20. With 10 to 19 buyers, 5% means that not one of them sold.
"""
import argparse
import json
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("MIN_POOL_USD", "250")
import chain_accuracy as acc  # noqa: E402

CHAIN, STEP, DAY = "base", 50000, 432000      # Base makes a block every 0.2 seconds; the node allows 50,000 blocks per question
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
CREATED = {"v2_factory": "0x0d3648bd0f6ba80134a33ba9275ac585d9d315f0ad8355cddefde31afa28d0e9",
           "v3_factory": "0x783cca1c0412dd0d695e784568c96da2e9c22ff989357a2e8b1d9b2b4e6b7118",
           "aero_factory": "0x2128d88d14c80cb081c1252a5acff7a264671bf199ce226b53788fb26065005e"}
MIN_BUYERS, TRAP_MAX, NORMAL_MIN = 10, 0.05, 0.40


def rpc(m, method, params, real=None):
    for wait in (0, 1, 4, 10):
        time.sleep(wait)
        try:
            return (real or m._rpc)(m.SIM_RPCS[CHAIN][0], method, params, timeout=20)
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise last


def word(x):
    return "0x" + x[-40:].lower()


def pools(m, a):
    c, head, out = m.SIM_CHAINS[CHAIN], int(rpc(m, "eth_blockNumber", []), 16), []
    quotes = {c["weth"], c["usdc"]}

    def part(lo):
        rows = []
        for x in rpc(m, "eth_getLogs", [{"address": [c[k] for k in CREATED], "topics": [list(CREATED.values())], "fromBlock": hex(lo), "toBlock": hex(lo + 7999)}]):
            t = [word(x["topics"][1]), word(x["topics"][2])]
            new = [i for i in t if i not in quotes]
            if len(new) == 1:
                rows.append({"token": new[0], "pool": word(x["data"][:66] if x["topics"][0] != CREATED["v3_factory"] else x["data"]), "block": int(x["blockNumber"], 16)})
        return rows
    with ThreadPoolExecutor(4) as ex:
        for rows in ex.map(part, range(head - a.from_back, head - a.to_back, 8000)):
            out += rows
    with open(a.file, "w") as fh:
        json.dump(out, fh)
    print(len(out), "pools")


def trades(m, p, hours_blocks=DAY):
    """(buyers in order with their block, set of sellers), or None when fewer than MIN_BUYERS bought."""
    first = rpc(m, "eth_getLogs", [{"address": p["token"], "topics": [TRANSFER, "0x" + m._addr_arg(p["pool"])], "fromBlock": hex(p["block"]), "toBlock": hex(p["block"] + STEP - 1)}])
    if len({x["topics"][2] for x in first if len(x["topics"]) == 3}) < 10:      # fewer than 10 buyers in the first hours: skip, 98% of all pools
        return None
    buyers, sellers, makers = {}, set(), set()
    for lo in range(p["block"], p["block"] + hours_blocks, STEP):
        hi = min(lo + STEP, p["block"] + hours_blocks) - 1
        for topics in ([TRANSFER, "0x" + m._addr_arg(p["pool"])], [TRANSFER, None, "0x" + m._addr_arg(p["pool"])]):
            for x in rpc(m, "eth_getLogs", [{"address": p["token"], "topics": topics, "fromBlock": hex(lo), "toBlock": hex(hi)}]):
                if len(x["topics"]) != 3:
                    continue
                frm, to, n = word(x["topics"][1]), word(x["topics"][2]), int(x["blockNumber"], 16)
                if frm == p["pool"]:
                    buyers.setdefault(to, n)
                else:
                    sellers.add(frm)
                    if not makers:
                        makers.add(frm)                  # the first one to send tokens to the pool put in the liquidity
    skip = makers | {p["pool"], p["token"]}
    b = sorted((n, w) for w, n in buyers.items() if w not in skip and not m.is_burn_address(w))
    return (b, sellers - skip) if len(b) >= MIN_BUYERS else None


def label(m, a):
    with open(a.file) as fh:
        todo = json.load(fh)
    random.Random(a.seed).shuffle(todo)
    found, seen, n, end = {"trap": [], "normal": [], "unclear": []}, set(), 0, time.time() + 60 * a.minutes

    def one(p):
        try:
            t = trades(m, p)
        except Exception as exc:  # noqa: BLE001
            return p, None, str(exc)[:80]
        return p, t, None
    for i in range(0, len(todo), 400):
        with ThreadPoolExecutor(14) as ex:
            rows = list(ex.map(one, todo[i:i + 400]))
        for p, t, err in rows:
            n += 1
            if not t or p["token"] in seen:
                continue
            seen.add(p["token"])
            b, sellers = t
            share = sum(w in sellers for _, w in b) / len(b)
            at = b[len(b) // 2][0] + 1
            row = dict(p, at=at, buyers=len(b), buyers_who_sold=round(share, 3), earlier=[w for k, w in b if k < at][-100:][::-1])
            if share <= TRAP_MAX:
                found["trap"].append(row)
            elif share >= NORMAL_MIN:
                found["normal"].append(row)
            else:
                found["unclear"].append(dict(row, earlier=[]))
        with open(a.out, "w") as fh:
            json.dump(found, fh)
        print(n, "pools read, traps", len(found["trap"]), "normal", len(found["normal"]), "unclear", len(found["unclear"]), flush=True)
        if time.time() > end or len(found["trap"]) >= a.want:
            break


def test(m, a):
    with open(a.file) as fh:
        sets = json.load(fh)
    real, now, buyers = m._rpc, threading.local(), m.recent_buyers

    def old(url, method, params, timeout=8):
        if method == "eth_getBlockByNumber" and params[0] == "latest":
            params = [hex(now.at)] + list(params[1:])
        elif method == "eth_blockNumber":
            return hex(now.at)
        else:
            params = [hex(now.at) if p == "latest" else p for p in params]
        return real(m.SIM_RPCS[CHAIN][0], method, params, timeout=20)
    m._rpc, m.recent_buyers = old, lambda chain, token, pool, n=100: now.row["earlier"][:n]
    out, (part, of) = {}, map(int, a.part.split("/"))
    for name in ("trap", "normal"):
        rows = []
        for r in sets[name][:a.limit][part::of]:
            now.at, now.row = r["at"], r
            verdict, detail = acc.ours(m, CHAIN, r["token"])
            no_pool = verdict == "not_tested" and any(w in str(detail) for w in ("no pool", "holds under"))
            alarm = verdict in ("cannot_buy", "cannot_sell", "high_tax", "tiny_sales_only", "buyers_blocked")
            rows.append({k: r[k] for k in ("token", "pool", "at", "buyers", "buyers_who_sold")} | {"ours": verdict, "detail": detail, "counts": not no_pool, "alarm": alarm})
            print(name, r["token"], r["at"], r["buyers"], r["buyers_who_sold"], verdict, str(detail)[:70], flush=True)
        out[name] = rows
    m._rpc, m.recent_buyers = real, buyers
    score(m.VERSION, out, a.out)


def score(version, out, path):
    t, n = [r for r in out["trap"] if r["counts"]], [r for r in out["normal"] if r["counts"]]
    res = {"chain": CHAIN, "server": version, "traps": len(t), "caught": sum(r["alarm"] for r in t), "normal": len(n), "false_alarms": sum(r["alarm"] for r in n)}
    res["passed"] = len(t) >= 20 and res["caught"] >= 0.9 * len(t) and len(n) >= 40 and res["false_alarms"] <= 0.05 * len(n)
    with open(path, "w") as fh:
        json.dump({"result": res, "rows": out}, fh, indent=1)
    print(json.dumps(res))


def merge(m, a):
    """Puts the parts <file>.0, <file>.1 ... of a test that ran in parallel together."""
    out, i = {"trap": [], "normal": []}, 0
    while os.path.exists("%s.%d" % (a.file, i)):
        with open("%s.%d" % (a.file, i)) as fh:
            rows = json.load(fh)["rows"]
        out = {k: out[k] + rows[k] for k in out}
        i += 1
    score(m.VERSION, out, a.file)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=("pools", "label", "test", "merge"))
    ap.add_argument("file")
    ap.add_argument("out", nargs="?")
    ap.add_argument("--from-back", type=int, default=11_500_000)
    ap.add_argument("--to-back", type=int, default=450_000)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--want", type=int, default=40)
    ap.add_argument("--minutes", type=float, default=60)
    ap.add_argument("--part", default="0/1", help="2/4 = every fourth token, starting at the third")
    ap.add_argument("--limit", type=int, default=80)
    args = ap.parse_args()
    {"pools": pools, "label": label, "test": test, "merge": merge}[args.what](acc.server(), args)
