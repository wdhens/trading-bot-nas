#!/usr/bin/env python3
"""car_tco.py - EV (bought) vs diesel (already owned) yearly cost and break-even km.
GPT-OSS draft was wrong (depreciation not annualised, break-even and range stubs broken);
rewritten after Claude QA. ALL DEFAULTS ARE PLACEHOLDERS to be replaced with the owner's real
car and offer numbers; tax/subsidy rules are not verified. Stdlib only, no network."""
import json

D = dict(km_per_year=12000, years=7,
         diesel_l_per_100km=5.5, diesel_price_eur_l=1.85, diesel_road_tax_year=900,
         diesel_maintenance_year=700, diesel_insurance_year=800,
         diesel_value_now=8000, diesel_value_after_years=2500,
         ev_price=35000, ev_value_after_years=14000, ev_kwh_per_100km=17,
         ev_home_share=0.8, ev_home_price_kwh=0.28, ev_public_price_kwh=0.60,
         ev_road_tax_year=300, ev_maintenance_year=350, ev_insurance_year=900,
         ev_charger_cost=1500, subsidy=0)


def yearly(i, km):
    yrs = i["years"]
    diesel = (km * i["diesel_l_per_100km"] / 100 * i["diesel_price_eur_l"]
              + i["diesel_road_tax_year"] + i["diesel_maintenance_year"] + i["diesel_insurance_year"]
              + (i["diesel_value_now"] - i["diesel_value_after_years"]) / yrs)
    kwh = km * i["ev_kwh_per_100km"] / 100
    price = i["ev_home_share"] * i["ev_home_price_kwh"] + (1 - i["ev_home_share"]) * i["ev_public_price_kwh"]
    ev = (kwh * price + i["ev_road_tax_year"] + i["ev_maintenance_year"] + i["ev_insurance_year"]
          + (i["ev_price"] - i["subsidy"] - i["ev_value_after_years"] + i["ev_charger_cost"]) / yrs)
    return diesel, ev


def compare_cars(inputs=None):
    i = {**D, **(inputs or {})}
    km = i["km_per_year"]
    d, e = yearly(i, km)
    # break-even km: cost difference is linear in km -> solve exactly
    d0, e0 = yearly(i, 0)
    d1, e1 = yearly(i, 1000)
    slope = ((e1 - e0) - (d1 - d0)) / 1000        # EUR per km difference (EV minus diesel)
    be = None if slope >= 0 else (e0 - d0) / -slope
    rng = {}
    for name, ch in [("low", dict(ev_home_price_kwh=-0.08, ev_home_share=0.1, diesel_price_eur_l=0.25)),
                     ("base", {}),
                     ("high", dict(ev_home_price_kwh=0.08, ev_home_share=-0.2, diesel_price_eur_l=-0.25))]:
        j = dict(i)
        for k, v in ch.items():
            j[k] = min(1.0, max(0.0, i[k] + v)) if k == "ev_home_share" else i[k] + v
        dd, ee = yearly(j, km)
        rng[name] = round(ee - dd)                # negative = EV cheaper per year
    return {
        "yearly_eur": {"diesel_keep": round(d), "ev_buy": round(e), "ev_minus_diesel": round(e - d)},
        "horizon_eur": {"years": i["years"], "ev_minus_diesel": round((e - d) * i["years"])},
        "break_even_km_per_year": None if be is None else round(be),
        "range_ev_minus_diesel_per_year": {"best_for_ev": rng["low"], "base": rng["base"], "worst_for_ev": rng["high"]},
        "assumptions": [f"{k}={v}" for k, v in i.items()],
        "confidence": "low (placeholder defaults)" if not inputs else "medium (user inputs, rules unverified)",
        "summary": (f"At {km} km/yr the EV costs {e:.0f} EUR/yr vs {d:.0f} for keeping the diesel "
                    f"({e - d:+.0f} EUR/yr). "
                    + ("EV never breaks even with these inputs." if be is None
                       else f"Break-even is about {be:.0f} km/yr.")),
    }


if __name__ == "__main__":
    print(json.dumps(compare_cars(), indent=2))
