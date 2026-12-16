#!/usr/bin/env python3
"""Wallet-level buyer ledger from pay-sales.jsonl (stdlib). Wallets only, no identity work.
Usage: python3 buyers.py /path/to/pay-sales.jsonl [out.json]
Fields per wallet: first/last purchase, sales, usd, routes, active days, repeat flag, client families.
Summary: buyers, repeat rate, top-2 share, revenue per buyer, route preference."""
import json, sys, time, collections


def main():
    src = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else None
    w = collections.OrderedDict()
    for line in open(src):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        p = r.get("payer") or "unknown"
        d = w.setdefault(p, {"sales": 0, "usd": 0.0, "first": r["ts"], "last": r["ts"], "routes": collections.Counter(),
                             "days": set(), "clients": collections.Counter()})
        d["sales"] += 1
        d["usd"] += r.get("usd", 0)
        d["first"] = min(d["first"], r["ts"])
        d["last"] = max(d["last"], r["ts"])
        d["routes"][r["path"]] += 1
        d["clients"][r.get("client") or "unknown"] += 1
        d["days"].add(time.strftime("%Y-%m-%d", time.gmtime(r["ts"])))
    rows = []
    for p, d in w.items():
        rows.append({"wallet": p[:6] + "..." + p[-4:], "sales": d["sales"], "usd": round(d["usd"], 4),
                     "first": time.strftime("%Y-%m-%d", time.gmtime(d["first"])),
                     "last": time.strftime("%Y-%m-%d", time.gmtime(d["last"])),
                     "active_days": len(d["days"]), "repeat_days": len(d["days"]) > 1,
                     "routes": dict(d["routes"]), "clients": dict(d["clients"])})
    rows.sort(key=lambda x: -x["usd"])
    tot = sum(r["usd"] for r in rows) or 1
    summ = {"buyers": len(rows), "repeat_buyers": sum(r["repeat_days"] for r in rows),
            "top2_share": round(sum(r["usd"] for r in rows[:2]) / tot, 3),
            "usd_per_buyer": round(tot / max(len(rows), 1), 4),
            "route_preference": collections.Counter(p for d in w.values() for p in d["routes"].elements()).most_common(10)}
    res = {"summary": summ, "wallets": rows}
    txt = json.dumps(res, indent=1)
    if out:
        open(out, "w").write(txt)
    print(json.dumps(summ))


if __name__ == "__main__":
    main()
