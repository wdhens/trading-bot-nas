#!/usr/bin/env python3
"""golden_tests.py - regression tests for the engines. Fails (exit 1) if any answer drifts.
Expected values were computed on 2026-12-09 and cross-checked by hand and against the web demo."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
import calc, car_tco

CASES = [
    ("battery 3.3kWh, tiers 0.13/0.06 feed-in", lambda: calc.post_saldering(
        {"import_kwh_year": 4000, "export_kwh_year": 3500, "battery_kwh_usable": 3.3})["battery_value_eur_year"], 217.96),
    ("battery 3.3kWh, feed-in 0.005", lambda: calc.post_saldering(
        {"import_kwh_year": 4000, "export_kwh_year": 3500, "battery_kwh_usable": 3.3,
         "feed_in_tiers": [[calc.INF, 0.005]]})["battery_value_eur_year"], 257.89),
    ("battery 3.3kWh, 0.005 NET (no extra fee)", lambda: calc.post_saldering(
        {"import_kwh_year": 4000, "export_kwh_year": 3500, "battery_kwh_usable": 3.3,
         "feed_in_tiers": [[calc.INF, 0.005]], "export_fee_tiers": [[calc.INF, 0.0]]})["battery_value_eur_year"], 163.0),
    ("self-consumed kWh value at 0.005 feed-in", lambda: calc.post_saldering(
        {"import_kwh_year": 4000, "export_kwh_year": 3500, "feed_in_tiers": [[calc.INF, 0.005]]})["value_per_self_consumed_kwh"], 0.36),
    ("export fee at 3500 kWh export", lambda: calc.post_saldering({"export_kwh_year": 3500})["export_fee_eur_year"], 346.75),
    ("EV vs current car, 25k EV, 20k km", lambda: car_tco.compare_cars(dict(
        km_per_year=20000, years=7, diesel_l_per_100km=5.0, diesel_price_eur_l=2.0, diesel_road_tax_year=600,
        diesel_maintenance_year=900, diesel_insurance_year=800, diesel_value_now=6000, diesel_value_after_years=1000,
        ev_price=25000, ev_value_after_years=12000))["yearly_eur"]["ev_minus_diesel"], -223),
]
fails = 0
for name, fn, want in CASES:
    got = fn()
    ok = abs(got - want) <= max(0.01, abs(want) * 0.001) if abs(want) < 5 else abs(got - want) <= 1.0
    print(("PASS " if ok else "FAIL ") + f"{name}: got {got} want {want}")
    fails += not ok
sys.exit(1 if fails else 0)
