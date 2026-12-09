#!/usr/bin/env python3
"""calc.py - rule-based post-saldering calculator (NL, from 1 Jan 2027).

Pure functions, stdlib only, no network. Draft by local GPT-OSS, rewritten after
Claude QA (the draft converted per-day fees to per-kWh wrongly and used one feed-in
price for all export). All prices are EUR incl. tax. Estimates, not advice.
"""
from __future__ import annotations

INF = 1e12
DEFAULTS = {
    "import_kwh_year": None, "export_kwh_year": None, "measured": False,
    "buy_price": 0.27,
    "feed_in_tiers": [[2000, 0.13], [INF, 0.06]],            # [upto_kwh_year, eur_per_kwh]
    "export_fee_tiers": [[5, 0.0], [1000, 0.13], [2000, 0.41], [3000, 0.69],
                         [4000, 0.95], [5000, 1.23], [INF, 1.51]],  # [upto, eur_per_day]
    "current_fixed_fee_per_day": 0.0,
    "battery_kwh_usable": 0.0, "battery_efficiency": 0.85,
    "battery_days_per_year_with_surplus": 220,
    "dynamic_avg_buy": None, "dynamic_avg_feed_in": None, "dynamic_fixed_fee_per_day": None,
}


def feed_in_income(export_kwh, tiers):
    """Income from export, paid per tier band."""
    income, prev = 0.0, 0.0
    for upto, price in tiers:
        band = max(0.0, min(export_kwh, upto) - prev)
        income += band * price
        prev = upto
    return income


def marginal_feed_in(export_kwh, tiers):
    for upto, price in tiers:
        if export_kwh <= upto:
            return price
    return tiers[-1][1]


def export_fee_year(export_kwh, tiers):
    for upto, per_day in tiers:
        if export_kwh <= upto:
            return per_day * 365
    return tiers[-1][1] * 365


def post_saldering(inputs: dict) -> dict:
    d = {**DEFAULTS, **inputs}
    exp, imp = float(d["export_kwh_year"] or 0), float(d["import_kwh_year"] or 0)
    buy, eff = d["buy_price"], d["battery_efficiency"]
    ft, et = d["feed_in_tiers"], d["export_fee_tiers"]

    income = feed_in_income(exp, ft)
    fee = export_fee_year(exp, et)
    # marginal export-fee effect: fee change over the last 1000 kWh, per kWh
    span = min(1000.0, exp) or 1.0
    marg_fee = (fee - export_fee_year(max(0.0, exp - span), et)) / span
    self_kwh_value = buy + marg_fee - marginal_feed_in(exp, ft)

    shifted = min(d["battery_kwh_usable"] * d["battery_days_per_year_with_surplus"], exp)
    batt = (shifted * eff * buy                              # purchases avoided
            - (income - feed_in_income(exp - shifted, ft))   # export income lost
            + (fee - export_fee_year(exp - shifted, et)))    # fee tier saving

    out = {
        "export_income_eur_year": round(income, 2),
        "export_fee_eur_year": round(fee, 2),
        "net_export_eur_year": round(income - fee, 2),
        "value_per_self_consumed_kwh": round(self_kwh_value, 3),
        "battery_value_eur_year": round(batt, 2),
        "dynamic_vs_fixed": "insufficient_data",
        "confidence": "medium" if d["measured"] else "low",
        "assumptions": [
            "export fee tiers apply as step function on yearly export",
            "dynamic contract assumed to have no export-tier fee unless given in dynamic_fixed_fee_per_day",
            "battery shifts midday surplus only on days_with_surplus days; winter value ~0",
            "no battery degradation cost, no seasonal storage",
        ],
    }
    if None not in (d["dynamic_avg_buy"], d["dynamic_avg_feed_in"], d["dynamic_fixed_fee_per_day"]):
        fixed = imp * buy - income + fee + d["current_fixed_fee_per_day"] * 365
        dyn = (imp * d["dynamic_avg_buy"] - exp * d["dynamic_avg_feed_in"]
               + d["dynamic_fixed_fee_per_day"] * 365)
        out["dynamic_vs_fixed"] = {"fixed_cost_eur_year": round(fixed, 2),
                                   "dynamic_cost_eur_year": round(dyn, 2),
                                   "dynamic_cheaper_by": round(fixed - dyn, 2)}
    out["advice"] = (
        f"Each exported kWh you use yourself instead is worth about {self_kwh_value:.2f} EUR. "
        f"A {d['battery_kwh_usable']} kWh battery is worth roughly {batt:.0f} EUR/year under these inputs. "
        + ("Inputs are measured." if d["measured"] else "Inputs are guesses: add measured import/export for a reliable answer."))
    return out


if __name__ == "__main__":
    import json
    print(json.dumps(post_saldering({"import_kwh_year": 4000, "export_kwh_year": 3500,
                                     "battery_kwh_usable": 3.3}), indent=2))
    print(json.dumps(post_saldering({"import_kwh_year": 4000, "export_kwh_year": 3500,
                                     "battery_kwh_usable": 3.3,
                                     "feed_in_tiers": [[INF, 0.005]],
                                     "dynamic_avg_buy": 0.24, "dynamic_avg_feed_in": 0.05,
                                     "dynamic_fixed_fee_per_day": 0.7}), indent=2))
