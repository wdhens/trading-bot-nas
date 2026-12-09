#!/usr/bin/env python3
"""p1_vs_dynamic.py - price a 15-min P1 history on a fixed vs a dynamic NL contract.
Usage: python -I p1_vs_dynamic.py <p1.csv> <out_dir>
Draft by local GPT-OSS; rewritten after Claude QA (the draft fetched prices once per
quarter-hour, applied both tariffs to all import, and mutated config in a way that did not
propagate). Stdlib only. Output is an estimate; see the assumptions in the printed header."""
import csv, json, os, sys, time, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone

UA = {"User-Agent": "energy-research/1.0"}
FIX_T1, FIX_T2, TAX, VAT = 0.25353, 0.28427, 0.1088, 1.21   # fixed incl. VAT; TAX excl. VAT


def last_sunday(y, m):
    d = datetime(y, m, 31 if m in (3, 10) else 30)
    while d.weekday() != 6:
        d -= timedelta(days=1)
    return d


def local_to_utc(naive):
    """Europe/Amsterdam local naive -> UTC (EU DST rule, no tzdata needed)."""
    y = naive.year
    start = last_sunday(y, 3) + timedelta(hours=3)    # 02:00 CET -> local 03:00 after switch
    end = last_sunday(y, 10) + timedelta(hours=3)     # 03:00 CEST local becomes 02:00 CET
    off = 2 if start <= naive < end else 1
    return (naive - timedelta(hours=off)).replace(tzinfo=timezone.utc)


def fetch_month(y, m, cache):
    key = f"{y}-{m:02d}"
    if key in cache:
        return
    start = datetime(y, m, 1).date()
    end = (datetime(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)).date()
    u = f"https://api.energy-charts.info/price?bzn=NL&start={start}&end={end}"
    for wait in (0, 15, 30, 60, 90):
        time.sleep(wait + 3)
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=60) as r:
                j = json.loads(r.read())
            break
        except urllib.error.HTTPError as e:
            if e.code != 429:
                raise
    else:
        raise SystemExit("rate limited")
    for t, p in zip(j["unix_seconds"], j["price"]):
        if p is not None:
            cache[str(t)] = p / 1000.0                  # EUR/kWh ex VAT
    cache[key] = 1


def load_quarters(path):
    """Return list of (utc_dt, import_kwh, export_kwh, imp_t1, imp_t2, interpolated) per quarter."""
    last = None
    out = []
    for row in csv.DictReader(open(path, newline="")):
        if not row["Import T1 kWh"]:
            continue
        ts = datetime.strptime(row["time"], "%Y-%m-%d %H:%M")
        cur = [float(row[k]) for k in ("Import T1 kWh", "Import T2 kWh", "Export T1 kWh", "Export T2 kWh")]
        if last is not None:
            n = max(1, round((ts - last[0]).total_seconds() / 900))
            d = [max(0.0, c - l) / n for c, l in zip(cur, last[1])]
            for i in range(n):
                q = ts - timedelta(minutes=15 * (n - 1 - i))
                out.append((local_to_utc(q - timedelta(minutes=15)), d[0] + d[1], d[2] + d[3], d[0], d[1], n > 1))
        last = (ts, cur)
    return out


def price_at(cache, utc):
    ts = int(utc.timestamp())
    for t in (ts, ts - ts % 3600):
        if str(t) in cache:
            return cache[str(t)]
    return None


def run(q, cache, markup=0.02, export_fee=0.0, feed=0.005, export_share=1.0):
    months = {}
    for utc, imp, exp, t1, t2, inter in q:
        s = price_at(cache, utc)
        if s is None:
            continue
        mkey = utc.astimezone(timezone.utc).strftime("%Y-%m")
        m = months.setdefault(mkey, dict(imp=0, exp=0, fixed=0, dyn=0, wimp=0, wexp=0, base=0, n=0, inter=0))
        m["imp"] += imp; m["exp"] += exp
        m["fixed"] += t1 * FIX_T1 + t2 * FIX_T2 - exp * feed
        allin = (s + markup + TAX) * VAT
        m["dyn"] += imp * allin - exp * (max(s, 0) * export_share - export_fee)
        m["wimp"] += imp * allin; m["wexp"] += exp * max(s, 0)
        m["base"] += allin; m["n"] += 1; m["inter"] += inter
    return months


def main(path, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    q = load_quarters(path)
    cf = os.path.join(out_dir, "price_cache.json")
    cache = json.load(open(cf)) if os.path.exists(cf) else {}
    ms = sorted({(u.year, u.month) for u, *_ in q})
    for y, m in ms:
        fetch_month(y, m, cache)
    json.dump(cache, open(cf, "w"))
    base = run(q, cache)
    with open(os.path.join(out_dir, "monthly.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["month", "import_kwh", "export_kwh", "fixed_eur", "dynamic_eur", "dynamic_minus_fixed",
                    "avg_allin_import_weighted", "avg_allin_baseload", "avg_export_spot", "interpolated_quarters"])
        T = dict(imp=0, exp=0, fixed=0, dyn=0, inter=0)
        for k in sorted(base):
            v = base[k]
            w.writerow([k, round(v["imp"], 1), round(v["exp"], 1), round(v["fixed"], 2), round(v["dyn"], 2),
                        round(v["dyn"] - v["fixed"], 2), round(v["wimp"] / v["imp"], 4) if v["imp"] else "",
                        round(v["base"] / v["n"], 4), round(v["wexp"] / v["exp"], 4) if v["exp"] else "", v["inter"]])
            print(k, "imp %.0f exp %.0f fixed %.1f dyn %.1f diff %+.1f | imp-weighted %.3f baseload %.3f"
                  % (v["imp"], v["exp"], v["fixed"], v["dyn"], v["dyn"] - v["fixed"],
                     v["wimp"] / v["imp"] if v["imp"] else 0, v["base"] / v["n"]))
            for kk in T:
                T[kk] += v[kk]
    print("TOTAL imp %.0f exp %.0f fixed %.1f dyn %.1f dynamic-minus-fixed %+.1f interpolated_quarters %d"
          % (T["imp"], T["exp"], T["fixed"], T["dyn"], T["dyn"] - T["fixed"], T["inter"]))
    print("Sensitivity (dynamic minus fixed, EUR over covered period):")
    for label, kw in [("markup 0.015", dict(markup=0.015)), ("markup 0.03", dict(markup=0.03)),
                      ("dyn export fee 0.01", dict(export_fee=0.01)), ("dyn export fee 0.02", dict(export_fee=0.02)),
                      ("fixed feed-in 0.05", dict(feed=0.05)), ("fixed feed-in 0.13", dict(feed=0.13))]:
        r = run(q, cache, **kw)
        print("  %-22s %+.1f" % (label, sum(v["dyn"] - v["fixed"] for v in r.values())))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
