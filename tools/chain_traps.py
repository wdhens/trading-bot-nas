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
Changed on 2026-12-22 after the first Base run (18 of 37 caught, failed): real holders settle a label with up to 40 of them instead of the
ten largest. The largest are often the makers: in most missed tokens about 8 insider wallets can sell and no ordinary buyer can. The
server now asks earlier buyers itself (buyers_test). On the NAS they come from Alchemy; here a holder list of honeypot.is stands in.
Final rules, fixed on 2026-12-22 after the first Ethereum run (22 of 29) and before the fresh sets of seed 200 for Base and Ethereum. Only
those fresh sets decide; anything we miss there counts as missed, also when the label looks odd:
  - a label is wrong when at least 80% of 5 or more holders can sell, or when 5 or more holders can move the token freely and only the pool
    has no money (ordinary tokens in an abandoned pool). Nothing else takes a token out of the set.
Before the Base run, same day: seed 200 gave no Base trap (3,540 tokens of the Uniswap v2 census looked up), so the fresh Base set is the 16
tokens of the accuracy thread's list that still carry a label and were never used here, plus every trap found later in new pools. It
still needs 20 before Base can pass. Ethereum uses the 34 tokens of seed 200 as collected.
Corrected on 2026-12-22 AFTER the fresh Ethereum run, because it made the test stricter: that run gave 26 of 28, but six labels had been set aside
with our own buyers_test, the very check under test. A miss could excuse itself. Now only outside evidence takes a token out of the set:
  - honeypot.is itself no longer says honeypot, or its own run over 5 or more holders has at least 80% selling, or at least 10 real sales in 24 hours;
  - never when it names an extremely low sell limit. Without such evidence the label stands and the token counts as missed.
On this rule Ethereum has 26 of 31 and FAILED. A repaired check needs another unused set.
Fixed on 2026-12-23 before the run: Ethereum is also tried on tools/traps/ethereum-2026-12-23-unused.json (labels of the accuracy thread, without
its design half and without tokens used here). The sale test did not change since 26 of 31, so both sets count together: 90% of all of them.
Result: 27 of the 29 tokens have no pool with $250 left, one is caught, and one label was wrong (1,518 holders sold elsewhere). Together 27 of 32
(84%): Ethereum stays closed. Old lists run dry within days, so a next set has to be collected while the pools are still filled.
Stricter from 2026-12-23: real sales no longer take a label out. On Base we found tokens (DIA, BCAT) where insiders sell all day at full price
and a new wallet gets nothing. The BNB Chain result stays 20 of 22, because no label there was set aside on sales alone.
The first BNB run also led to a fix: the sale is now tested again an hour and 20 blocks after the purchase.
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
    return verdict in ("cannot_buy", "cannot_sell") or (verdict in ("high_tax", "tiny_sales_only", "buyers_blocked")) or bool(frozen)


def outside_evidence(chain, token):
    """Does someone other than us show that the label is wrong? Our own simulations never decide this."""
    h = acc.get("https://api.honeypot.is/v2/IsHoneypot?address=%s&chainID=%d" % (token, acc.CHAIN_ID[chain])) if acc.CHAIN_ID[chain] in acc.HONEYPOT_IS else {}
    res, who = h.get("honeypotResult") or {}, h.get("holderAnalysis") or {}
    sold, failed = int(who.get("successful") or 0), int(who.get("failed") or 0) + int(who.get("siphoned") or 0)
    pairs = acc.get("https://api.dexscreener.com/latest/dex/tokens/" + token).get("pairs") or []
    sales = max([((p.get("txns") or {}).get("h24") or {}).get("sells") or 0 for p in pairs] or [0])
    wrong = "SELL LIMIT" not in str(res.get("honeypotReason")).upper() and (
        res.get("isHoneypot") is False or (sold + failed >= 5 and sold >= 0.8 * (sold + failed)))
    return {"holders_sold_elsewhere": sold, "holders_failed_elsewhere": failed, "real_sales_24h": sales, "label_wrong": wrong}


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
            row.update(outside_evidence(a.chain, t["token"]))
        rows.append(row)
        print(t["token"], verdict, detail, {k: v for k, v in row.items() if k.startswith(("holders", "real", "label"))}, flush=True)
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
