#!/usr/bin/env python3
"""compare.py - neutral multi-contract cost arithmetic for one household (NL, 2027 rules).

Draft by local GPT-OSS; Claude QA fixed: tiers are cumulative (reuses calc.feed_in_income),
dynamic is an explicit flag (not contract_years), export-fee tiers supported.
Imports calc.py; does not modify it. Prices EUR incl. tax. Arithmetic only, not advice.

Usage: python compare.py household.json contracts.json
"""
from __future__ import annotations
import json, sys
from calc import feed_in_income, export_fee_year, INF


def apply_rules(contract, rules):
    """Apply dated rules to one contract (drafted by local GPT-OSS, QA'd). Returns (contract, notes)."""
    from copy import deepcopy
    res, notes = deepcopy(contract), []
    ids = {r["id"]: r for r in rules}
    fl, kale = ids.get("feed-in-floor"), res.get("kale_buy_price")
    if fl and kale is not None and "feed_in_tiers" in res:
        floor = fl["parameters"]["min_share_of_kale_price"] * kale
        for t in res["feed_in_tiers"]:
            if t[1] < floor:
                notes.append(f"feed-in floor raised {t[1]:.3f}->{floor:.3f} EUR/kWh")
                t[1] = floor
    if "ets2" in ids and res.get("ets2_passthrough_eur_m3") and "gas_price_m3" in res:
        res["gas_price_m3"] += res["ets2_passthrough_eur_m3"]
        notes.append(f"ETS2 +{res['ets2_passthrough_eur_m3']:.3f} EUR/m3 (scenario)")
    notes += [f"{r['id']}: {','.join(r['flags'])}" for r in rules if r.get("flags")]
    return res, notes


def compare_contracts(household: dict, contracts: list[dict], on_date=None) -> list[dict]:
    imp = float(household["import_kwh_year"])
    exp = float(household.get("export_kwh_year", 0))
    gas = float(household.get("gas_m3_year", 0))
    rows = []
    rules = None
    if on_date is not None:
        import rules as R
        tbl = R.load()
        rules = R.active_rules(on_date, tbl)
    for c in contracts:
        extra = []
        if rules is not None:
            c, extra = apply_rules(c, rules)
        tiers = c.get("feed_in_tiers", [[INF, 0.06]])
        income = feed_in_income(exp, tiers)
        if "export_fee_tiers" in c:
            fee = export_fee_year(exp, c["export_fee_tiers"])
        else:
            fee = float(c.get("export_fee_per_day", 0)) * 365
        elec = imp * float(c["buy_price"]) + float(c.get("fixed_fee_per_day", 0)) * 365
        gascost = gas * float(c.get("gas_price_m3", 0)) + float(c.get("gas_fixed_per_day", 0)) * 365
        annual = elec - income + fee + gascost
        disc = float(c.get("discount_once_eur", 0))
        years = max(1, int(c.get("contract_years", 1)))
        warn = []
        if exp and max(p for _, p in tiers) < 0.05:
            warn.append("feed_in_below_0.05")
        if fee > 100:
            warn.append("export_fee_over_100_eur_year")
        if c.get("dynamic"):
            warn.append("dynamic: prices are averages; needs measured hourly data")
        if disc and years == 1:
            warn.append("one-off discount flatters year 1 only")
        warn += extra
        rows.append({"name": c["name"], "annual_cost": round(annual, 2),
                     "first_year_cost": round(annual - disc, 2),
                     "avg_per_year_over_term": round(annual - disc / years, 2),
                     "warnings": warn})
    rows.sort(key=lambda r: r["annual_cost"])
    best = rows[0]["annual_cost"] if rows else 0
    for r in rows:
        r["delta_vs_lowest"] = round(r["annual_cost"] - best, 2)
    return rows


def print_table(rows):
    print(f"{'Contract':<28}{'Annual':>10}{'Year1':>10}{'Avg/term':>10}{'Delta':>9}  Notes")
    for r in rows:
        print(f"{r['name']:<28}{r['annual_cost']:>10.2f}{r['first_year_cost']:>10.2f}"
              f"{r['avg_per_year_over_term']:>10.2f}{r['delta_vs_lowest']:>9.2f}  {'; '.join(r['warnings'])}")
    print("Arithmetic on your inputs only. Not switching advice. Check cancellation fees and your own measured usage.")


if __name__ == "__main__":
    if len(sys.argv) == 3:
        h, c = (json.load(open(p, encoding="utf-8")) for p in sys.argv[1:3])
    else:
        h = {"import_kwh_year": 4000, "export_kwh_year": 3500, "gas_m3_year": 0}
        c = [{"name": "Fixed A", "buy_price": 0.27, "fixed_fee_per_day": 0.8,
              "feed_in_tiers": [[2000, 0.13], [INF, 0.06]], "export_fee_per_day": 0.41, "discount_once_eur": 100},
             {"name": "Dynamic B", "buy_price": 0.24, "fixed_fee_per_day": 0.7,
              "feed_in_tiers": [[INF, 0.05]], "dynamic": True}]
    from datetime import date
    print_table(compare_contracts(h, c, on_date=date(2028, 6, 1)))
