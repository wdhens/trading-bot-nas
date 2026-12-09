#!/usr/bin/env python3
"""ev_advice.py - which option is best for a 15,000 km/yr petrol hybrid owner: keep the car or buy an EV (class + price)?
Engine only (car_tco.py). All inputs are assumptions, ranges shown; nothing here is a quote. Prints JSON to stdout."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import car_tco

BASE = dict(km_per_year=15000, years=7, diesel_l_per_100km=4.8, diesel_price_eur_l=2.0, diesel_road_tax_year=900,
            diesel_maintenance_year=900, diesel_insurance_year=800, diesel_value_now=4000, diesel_value_after_years=500,
            ev_home_share=0.85, ev_home_price_kwh=0.22, ev_public_price_kwh=0.60,
            ev_road_tax_year=450, ev_maintenance_year=350, ev_insurance_year=800, ev_charger_cost=1500)
OPTS = {
    "Gebruikte kleine EV (circa 15.000 euro)": dict(ev_price=15000, ev_value_after_years=4000, ev_kwh_per_100km=16, ev_insurance_year=700),
    "Gebruikte middenklasse EV (circa 22.000 euro)": dict(ev_price=22000, ev_value_after_years=7000, ev_kwh_per_100km=17),
    "Nieuwe compacte EV (circa 30.000 euro)": dict(ev_price=30000, ev_value_after_years=11000, ev_kwh_per_100km=16),
    "Nieuwe middenklasse EV (circa 40.000 euro)": dict(ev_price=40000, ev_value_after_years=14000, ev_kwh_per_100km=17, ev_insurance_year=900),
}


def run():
    out = []
    for name, o in OPTS.items():
        r = car_tco.compare_cars({**BASE, **o})
        rr = car_tco.compare_cars({**BASE, **o, "diesel_maintenance_year": 2400})   # current car needs a big repair run
        out.append({"option": name, "ev_minus_current_per_year": r["yearly_eur"]["ev_minus_diesel"],
                    "range": r["range_ev_minus_diesel_per_year"], "break_even_km": r["break_even_km_per_year"],
                    "if_current_car_costs_1500_more_per_year": rr["yearly_eur"]["ev_minus_diesel"],
                    "ev_per_year": r["yearly_eur"]["ev_buy"], "current_per_year": r["yearly_eur"]["diesel_keep"]})
    return out


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=1))
