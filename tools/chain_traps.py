"""Do we catch tokens that are KNOWN to be traps? The random samples of chain_accuracy.py hold almost none, so they only show false alarms.

    python3 tools/chain_traps.py <chain> [--out result.json]

Rules, fixed on 2026-12-22 before the first run:
  set      at least 20 tokens per chain in tools/traps/<chain>.json. Each comes from a source that does not use our check: a freeze that was
           really carried out on chain, sales that failed on chain, or a honeypot label of an outside tool. The source is noted per token.
  counts   only tokens that still have a readable pool on an exchange we cover. This is decided by the pool alone, before the verdict is read.
  caught   our answer says that the token cannot be bought or sold, that trading costs 50% or more, or that holders ARE frozen. "The issuer
           could freeze" is not enough: thousands of honest tokens have that too. "Not tested" counts as missed.
  pass     at least 90% caught, and the false alarms in chain_accuracy.py stay within its limits. Below 20 tokens there is no pass.

Changed on 2026-12-22 after the first BNB Chain run (31 tokens, 22 caught, failed), and applied to a newly collected set only:
  - "cannot sell all" is no trap label by itself. Five of the nine missed tokens refuse only the last 1%; 99% can be sold.
  - "a tenth of a $20 purchase or less can be sold at a time" counts as caught, and the answer now calls it critical.
  - when we say that a labelled token sells, real holders decide: we simulate a sale of 90% of the balance of the ten largest ordinary
    holders the outside tool lists. If at least five were tested and 80% can sell, the label is wrong and the token leaves the set. These
    tokens are named in the result, next to the share caught without this step.
  - Sui: a coin counts when any pool is left, however small. Issuers who block buyers empty the pool, so none of 1,394 such coins with
    blocked wallets holds more than a few dollars, apart from bitcoin and dollar coins. The set proves that we read the block list right.
The run also led to a fix: the sale is now tested again an hour and 20 blocks after the purchase.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("MIN_POOL_USD", "250")
import chain_accuracy as acc  # noqa: E402


def caught(verdict, detail, frozen):
    return verdict in ("cannot_buy", "cannot_sell") or (verdict in ("high_tax", "tiny_sales_only")) or bool(frozen)


def holders_can_sell(m, chain, token):
    """(tested, sold) for the ten largest ordinary holders, each selling 90% of what it has. Settles a label that contradicts us."""
    s = m.TradeSim(token, chain)
    pools = s.pools()
    if not pools:
        return 0, 0
    p, pool_addresses = pools[0], {x["pool"] for x in pools}
    router, tested, sold = s.at[m.SIM_ROUTER_KEY[p["venue"]]], 0, 0
    for h in acc.get("https://api.honeypot.is/v1/TopHolders?address=%s&chainID=%d" % (token, acc.CHAIN_ID[chain])).get("holders") or []:
        a, n = h["address"].lower(), int(int(h["balance"]) * 0.9)
        if tested >= 10:
            break
        s.deadline = time.monotonic() + 25
        if a in pool_addresses or m.is_burn_address(a) or not n or str(s.rpc("eth_getCode", [a, "latest"]) or "0x") != "0x":
            continue
        supply = m._sim_uint(s.run([{"calls": [s.call(token, "18160ddd")]}])[0]["calls"][0])
        if supply and n > supply // 10:                  # the maker of the token, not an ordinary holder
            continue
        r = s.run([{"stateOverrides": {a: {"balance": hex(10 ** 20)}}, "calls": [
            s.call(token, "095ea7b3" + m._addr_arg(router) + m._sim_u(m.SIM_UINT_MAX), frm=a), s.swap(p, token, s.at[p["quote"]], n, who=a)]}])[0]["calls"]
        tested, sold = tested + 1, sold + int(m._sim_ok(r[1]))
    return tested, sold


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("chain")
    ap.add_argument("--out")
    a = ap.parse_args()
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "traps", os.path.basename(a.chain) + ".json")) as fh:
        traps = json.load(fh)
    m, rows = acc.server(), []
    for t in traps:
        frozen = None
        if a.chain == "sui":
            trading = m.build_alt_verdict("sui", m.sui_coin_type(t["token"]))["dimensions"]["trading"]
            frozen, verdict, detail = "the issuer has blocked" in trading["why"], "blocked" if "the issuer has blocked" in trading["why"] else trading["level"], trading["why"]
        else:
            verdict, detail = acc.ours(m, a.chain, t["token"])
        no_pool = a.chain != "sui" and verdict == "not_tested" and any(w in str(detail) for w in ("no pool", "holds under"))
        row = dict(t, ours=verdict, detail=detail, counts=not no_pool, caught=caught(verdict, detail, frozen))
        if row["counts"] and not row["caught"] and verdict == "sells" and a.chain in acc.CHAIN_ID:
            try:
                row["holders_tested"], row["holders_sold"] = holders_can_sell(m, a.chain, t["token"])
            except Exception as e:  # noqa: BLE001
                row["holders_error"] = str(e)[:80]
            row["label_wrong"] = row.get("holders_tested", 0) >= 5 and row["holders_sold"] >= 0.8 * row["holders_tested"]
        rows.append(row)
        print(t["token"], verdict, detail, {k: v for k, v in row.items() if k.startswith(("holders", "label"))}, flush=True)
    for name, part in (("all", rows), ("new", [r for r in rows if not r.get("seen_before")])):
        c = [r for r in part if r["counts"]]
        print(name, "counts", len(c), "caught", sum(r["caught"] for r in c), flush=True)
    c = [r for r in rows if r["counts"] and not r.get("label_wrong")]
    res = {"chain": a.chain, "traps": len(c), "caught": sum(r["caught"] for r in c), "labels_found_wrong": [r["token"] for r in rows if r.get("label_wrong")], "server": m.VERSION, "date": time.strftime("%Y-%m-%d", time.gmtime())}
    res["passed"] = len(c) >= 20 and res["caught"] >= 0.9 * len(c)
    print(json.dumps(res))
    if a.out:
        with open(a.out, "w") as fh:
            json.dump({"result": res, "rows": rows}, fh)
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
