#!/usr/bin/env python3
"""ev_scenario.py <price_cache.json> [kwh_per_day=8] - EV home-charging cost, fixed vs dynamic.
GPT-OSS draft was unusable (wrong cost formulas, broken formatting); rewritten after Claude QA.
Window per day: 18:00 to 08:00 local (UTC+1/+2 via EU DST rule). Max 7 kW (1.75 kWh/quarter).
Fixed: dal 0.2535 for quarters 23:00-07:00 (and weekends all day), else 0.2843; EV charged in dal first.
Dynamic all-in: (spot + 0.02 markup + 0.1088 tax) * 1.21. Naive = plug in at 18:00; smart = cheapest quarters."""
import json, sys
from datetime import datetime, timedelta, timezone
from collections import defaultdict

def last_sun(y, m):
    d = datetime(y, m, 31)
    while d.weekday() != 6:
        d -= timedelta(days=1)
    return d

def offset(utc):
    n = utc.replace(tzinfo=None)
    y = n.year
    return 2 if last_sun(y, 3) + timedelta(hours=1) <= n < last_sun(y, 10) + timedelta(hours=1) else 1

cache = {int(k): v for k, v in json.load(open(sys.argv[1])).items() if k.isdigit()}
need = float(sys.argv[2]) if len(sys.argv) > 2 else 8.0
Q = 1.75
loc = {t: datetime.fromtimestamp(t, timezone.utc).replace(tzinfo=None) for t in cache}
loc = {t: d + timedelta(hours=offset(d)) for t, d in loc.items()}
days = sorted({(d - timedelta(hours=8)).date() for d in loc.values()})
by_local = {d: t for t, d in loc.items()}
allin = lambda s: (s + 0.02 + 0.1088) * 1.21

def fixed_rate(d):
    return 0.2535 if d.weekday() >= 5 or d.hour >= 23 or d.hour < 7 else 0.2843

res = defaultdict(lambda: [0.0, 0.0, 0.0, 0])
for day in days:
    start = datetime(day.year, day.month, day.day, 18)
    qs = [start + timedelta(minutes=15 * i) for i in range(56)]
    if sum(1 for q in qs if q in by_local) < 52:
        continue
    qs = [q for q in qs if q in by_local]
    price = {q: allin(cache[by_local[q]]) for q in qs}
    def fill(order, cost):
        left, tot = need, 0.0
        for q in order:
            if left <= 0:
                break
            u = min(Q, left); tot += u * cost(q); left -= u
        return tot
    smart = fill(sorted(qs, key=price.get), price.get)
    naive = fill(qs, price.get)
    dal_first = sorted(qs, key=lambda q: (fixed_rate(q) != 0.2535, q))
    fixed = fill(dal_first, fixed_rate)
    r = res[day.strftime("%Y-%m")]
    r[0] += fixed; r[1] += naive; r[2] += smart; r[3] += 1

print("month     days  fixed EUR/kWh  naive-dyn  smart-dyn  | EUR totals fixed / naive / smart")
T = [0, 0, 0, 0]
for m in sorted(res):
    f, n, s, d = res[m]; k = need * d
    print(f"{m}  {d:4d}  {f/k:13.3f} {n/k:10.3f} {s/k:10.3f}  | {f:7.1f} {n:7.1f} {s:7.1f}")
    for i, v in enumerate((f, n, s, d)):
        T[i] += v
k = need * T[3]
print(f"TOTAL {T[3]} days: fixed {T[0]/k:.3f}  naive-dyn {T[1]/k:.3f}  smart-dyn {T[2]/k:.3f} EUR/kWh")
print(f"At {need} kWh/day (= {need*365:.0f} kWh/yr): smart dynamic vs fixed saves {(T[0]-T[2])/T[3]*365:.0f} EUR/yr; naive dynamic vs fixed {(T[0]-T[1])/T[3]*365:+.0f} EUR/yr")
