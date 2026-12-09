#!/usr/bin/env python3
"""dynamic_export_battery.py <p1.csv> - dynamic contract with EVERY exported quarter priced at that quarter's spot,
minus a supplier export fee (range), negative-price quarters charged or not, and an optional home battery that shifts
solar surplus to expensive import quarters. Reuses p1_vs_dynamic.py loaders and its fixed-contract arm (0.005 net feed-in).
Rewritten from scratch by Claude (GPT-OSS drafts of this kind have failed QA every time); Qwen 4 reviewed the logic.
Assumptions: battery 3.3 kWh usable, 85% round trip, 0.6 kWh per quarter (2.4 kW), one cycle per day, causal
(discharge only after the first charge of the day), discharge limited to that quarter's import. Estimates only."""
import json, sys
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import p1_vs_dynamic as P

CAP, EFF, STEP = 3.3, 0.85, 0.6


def prep(q, cache, markup):
    rows = []
    for utc, imp, exp, t1, t2, inter in q:
        s = P.price_at(cache, utc)
        if s is None:
            continue
        rows.append(dict(t=utc, day=(utc + timedelta(hours=1)).date(), imp=imp, exp=exp, fixed=t1 * P.FIX_T1 + t2 * P.FIX_T2,
                         s=s, allin=(s + markup + P.TAX) * P.VAT))
    return rows


def battery_day(day, fee, clip, arbitrage):
    """Return (delta_cost_eur) for one day; modifies nothing. Negative = saves money."""
    xv = (lambda r: max(r["s"], 0) if clip else r["s"])
    ch = []                       # (row, kWh charged from surplus)
    room = CAP
    for r in sorted((r for r in day if r["exp"] > 0), key=lambda r: xv(r) - fee):    # charge when export pays least
        k = min(r["exp"], STEP, room)
        if k > 0:
            ch.append((r, k, "solar")); room -= k
    if arbitrage and room > 0:                      # grid charge in the cheapest quarters if worth it
        cheap = sorted((r for r in day if r["exp"] == 0), key=lambda r: r["allin"])
        for r in cheap:
            if room <= 0:
                break
            k = min(STEP, room)
            ch.append((r, k, "grid")); room -= k
    if not ch:
        return 0.0
    first = min(r["t"] for r, _, _ in ch)
    stored = sum(k for _, k, _ in ch) * EFF
    cost_in = sum(k * (xv(r) - fee) if src == "solar" else k * r["allin"] for r, k, src in ch)   # lost export revenue / grid purchase
    saved = 0.0
    for r in sorted((r for r in day if r["imp"] > 0 and r["t"] > first), key=lambda r: -r["allin"]):
        d = min(r["imp"], STEP, stored)
        if d <= 0:
            continue
        if arbitrage and d * r["allin"] <= 0:
            continue
        saved += d * r["allin"]; stored -= d
    return cost_in - saved


def evaluate(rows, fee, clip, battery=None):
    fixed = sum(r["fixed"] - r["exp"] * 0.005 for r in rows)
    dyn = sum(r["imp"] * r["allin"] - r["exp"] * ((max(r["s"], 0) if clip else r["s"]) - fee) for r in rows)
    if battery:
        byday = defaultdict(list)
        for r in rows:
            byday[r["day"]].append(r)
        dyn += sum(battery_day(d, fee, clip, battery == "arbitrage") for d in byday.values())
    return fixed, dyn


def main(path, cache_path):
    cache = json.load(open(cache_path))
    q = P.load_quarters(path)
    rows = prep(q, cache, 0.02)
    neg = [r for r in rows if r["s"] < 0]
    exp_neg = sum(r["exp"] for r in neg)
    exp_all = sum(r["exp"] for r in rows)
    print(f"quarters {len(rows)}, export {exp_all:.0f} kWh, of which in negative-price quarters {exp_neg:.0f} kWh "
          f"({len(neg)} quarters), avg export spot {sum(r['exp']*r['s'] for r in rows)/exp_all:.4f} EUR/kWh")
    out = []
    for label, fee, clip, bat in [
        ("A  spot per quarter, fee 0, negative clipped (old assumption)", 0.0, True, None),
        ("B  spot per quarter, fee 0, negative charged", 0.0, False, None),
        ("C1 fee 0.01 EUR/kWh, negative charged", 0.01, False, None),
        ("C2 fee 0.02 EUR/kWh, negative charged", 0.02, False, None),
        ("C3 fee 0.04 EUR/kWh, negative charged", 0.04, False, None),
        ("D  C2 + battery 3.3 kWh shifting solar surplus", 0.02, False, "solar"),
        ("E  C2 + battery also grid-arbitrage", 0.02, False, "arbitrage"),
        ("D0 fee 0 + battery solar only", 0.0, False, "solar"),
    ]:
        f, d = evaluate(rows, fee, clip, bat)
        out.append({"scenario": label, "fixed": round(f, 1), "dynamic": round(d, 1), "dynamic_minus_fixed": round(d - f, 1)})
        print(f"{label:62s} fixed {f:8.1f} dynamic {d:8.1f} diff {d - f:+8.1f}")
    json.dump(out, open(Path(__file__).parent / "p1_out" / "dynamic_export_scenarios.json", "w"), indent=1)


if __name__ == "__main__":
    main(sys.argv[1], str(Path(__file__).parent / "p1_out" / "price_cache.json"))
