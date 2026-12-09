#!/usr/bin/env python3
"""heat_hybrid.py <p1.csv> - value of the hybrid heat pump + gas boiler switch under a fixed vs a dynamic electricity contract.
Rule per quarter: heat from the heat pump costs allin_elec / COP per kWh heat; from gas it costs gas_price / (9.77 * eff).
On a dynamic contract the hybrid runs the cheaper source each quarter; on the fixed contract the electricity price is flat.
ESTIMATE: heat-pump electricity is not metered separately in the P1 history, so it is taken as import above a summer baseload
(119 kWh per month, the July minimum). That includes other winter loads, so treat the result as an upper bound on the switch value.
Written by Claude (GPT-OSS drafts of such scripts have failed QA each time); Qwen 4 reviews the logic. Gas 1.284 EUR/m3 incl. tax from the contract."""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import p1_vs_dynamic as P
import dynamic_export_battery as D

GAS_M3_KWH, BOILER_EFF = 9.77, 0.90
BASE_Q = 119 / 30 / 96          # kWh per quarter of summer baseload


def run(rows, cop, gas_price, markup_extra=0.0):
    gas_heat = gas_price / (GAS_M3_KWH * BOILER_EFF)               # EUR per kWh heat from gas
    res = dict(hp_kwh=0.0, heat_kwh=0.0, dyn_switch_saving=0.0, fixed_switch_saving=0.0, quarters_on_gas=0, quarters_hp=0)
    for r in rows:
        hp = max(0.0, r["imp"] - BASE_Q)
        if hp <= 0.005:
            continue
        heat = hp * cop
        res["hp_kwh"] += hp; res["heat_kwh"] += heat; res["quarters_hp"] += 1
        cost_hp_dyn = hp * (r["allin"] + markup_extra)
        cost_gas = heat * gas_heat
        if cost_gas < cost_hp_dyn:                                  # switching this quarter to gas is cheaper on dynamic
            res["dyn_switch_saving"] += cost_hp_dyn - cost_gas
            res["quarters_on_gas"] += 1
        fx = (r["fixed"] / r["imp"]) if r["imp"] > 0 else 0.2535
        if cost_gas < hp * fx:
            res["fixed_switch_saving"] += hp * fx - cost_gas
    return {k: round(v, 1) for k, v in res.items()}


def main(path):
    cache = json.load(open(Path(__file__).parent / "p1_out" / "price_cache.json"))
    rows = D.prep(P.load_quarters(path), cache, 0.02)
    print("period quarters", len(rows))
    out = []
    for gas_label, gas in (("gas 1.284 (now)", 1.284), ("gas 1.307 (+0.019 tax x VAT, 2027)", 1.307)):
        for cop in (2.5, 3.0, 3.5):
            r = run(rows, cop, gas)
            out.append(dict(gas=gas_label, cop=cop, **r))
            print(f"{gas_label:36s} COP {cop}: heat-pump elec {r['hp_kwh']:.0f} kWh, heat {r['heat_kwh']:.0f} kWh, "
                  f"quarters on gas {r['quarters_on_gas']}/{r['quarters_hp']}, switch saves dynamic {r['dyn_switch_saving']:.0f} EUR, fixed {r['fixed_switch_saving']:.0f} EUR")
    json.dump(out, open(Path(__file__).parent / "p1_out" / "heat_hybrid_scenarios.json", "w"), indent=1)


if __name__ == "__main__":
    main(sys.argv[1])
