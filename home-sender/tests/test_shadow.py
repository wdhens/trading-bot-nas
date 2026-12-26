import importlib.util
import json
import os
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sp = importlib.util.spec_from_file_location("shadow", os.path.join(HERE, "..", "shadow.py"))
sh = importlib.util.module_from_spec(sp)
sp.loader.exec_module(sh)


class ShadowTests(unittest.TestCase):
    def test_decide(self):
        self.assertEqual(sh.decide(-0.01, 50, 50), "charge+heat")
        self.assertEqual(sh.decide(0.10, 10, 99), "heat")
        self.assertEqual(sh.decide(0.30, 90, 60), "discharge")
        self.assertEqual(sh.decide(0.30, 90, 10), "hold")
        self.assertEqual(sh.decide(None, None, ""), "hold(no price)")

    def test_find_nested(self):
        self.assertEqual(sh.find({"a": {"properties": {"electricLevel": 57}}}, "electricLevel"), 57)
        self.assertIsNone(sh.find({"a": [1, 2]}, "x"))

    def test_row_is_small_and_get_only(self):
        d = tempfile.mkdtemp()
        calls = []

        def fake(url, timeout=6):
            calls.append(url)
            if "energy-charts" in url:
                import time
                t = int(time.time()) // 3600 * 3600
                return {"unix_seconds": [t + 3600 * i for i in range(-1, 24)], "price": [100.0 + i for i in range(25)]}
            if "/api/v1/data" in url:
                return {"active_power_w": -812.4, "total_power_import_kwh": 1000.0 + len(calls) / 10, "total_power_export_kwh": 500.0}
            if "properties/report" in url:
                return {"properties": {"electricLevel": 64, "outputHomePower": 300, "gridInputPower": 0}}
            return {"hp1": {"power": 950, "temperatureOutside": 4.2}}
        env = {"HOME_SENDER_DIR": d, "HOME_P1_HOST": "10.0.0.2", "ZENDURE_HOST": "10.0.0.3", "BOILER_HOST": "10.0.0.4"}
        with mock.patch.dict(os.environ, env), mock.patch.object(sh, "DIR", d), \
                mock.patch.object(sh, "CSV", os.path.join(d, "shadow.csv")), \
                mock.patch.object(sh, "STATE", os.path.join(d, "s.json")), mock.patch.object(sh, "get_json", fake):
            sh.main()
            sh.main()
        lines = open(os.path.join(d, "shadow.csv")).read().splitlines()
        self.assertEqual(lines[0] + "\n", sh.HEADER)
        self.assertEqual(len(lines), 3)
        self.assertLess(len(lines[2]), 170)
        self.assertNotEqual(lines[2].split(",")[12], "")  # second run prices the meter delta
        self.assertTrue(lines[1].endswith(",hold,shadow-only") or "shadow-only" in lines[1])
        self.assertIn(",64,300,950,4.2,", lines[1])
        self.assertEqual(open(sh.__file__).read().count("method=\"GET\""), 1)

    def test_meter_is_kept_while_there_is_no_price(self):
        d, kwh, prices = tempfile.mkdtemp(), [1000.0], [False]

        def fake(url, timeout=6):
            if "energy-charts" in url:
                if not prices[0]:
                    raise OSError("503")
                t = int(time.time()) // 3600 * 3600
                return {"unix_seconds": [t + 3600 * i for i in range(-1, 24)], "price": [100.0] * 25}
            if "/api/v1/data" in url:
                kwh[0] += 0.25
                return {"active_power_w": 100, "total_power_import_kwh": kwh[0], "total_power_export_kwh": 500.0}
            raise OSError("off")
        env = {"HOME_SENDER_DIR": d, "HOME_P1_HOST": "10.0.0.2", "ZENDURE_HOST": "10.0.0.3", "BOILER_HOST": "off", "QUATT_HOST": "10.0.0.5"}
        with mock.patch.dict(os.environ, env), mock.patch.object(sh, "DIR", d), mock.patch.object(sh, "CSV", os.path.join(d, "shadow.csv")), \
                mock.patch.object(sh, "STATE", os.path.join(d, "s.json")), mock.patch.object(sh, "get_json", fake):
            sh.main()
            sh.main()
            prices[0] = True
            sh.main()
            state = json.load(open(os.path.join(d, "s.json")))
        cols = sh.HEADER.strip().split(",")
        first, no_price, priced = [dict(zip(cols, x.split(","))) for x in open(os.path.join(d, "shadow.csv")).read().splitlines()[1:]]
        self.assertEqual(first["imp_kwh"], "")                    # nothing to compare with yet
        self.assertEqual([no_price[c] for c in ("price_eur_kwh", "imp_kwh", "exp_kwh", "fixed_eur", "dyn_eur")], ["", "0.25", "0.0", "", ""])
        self.assertEqual((priced["imp_kwh"], priced["fixed_eur"] != ""), ("0.25", True))       # only its own hour, not the one before
        self.assertEqual(sum(len(x) for x in state["hours"].values()), 1)                       # the cost comparison skips the hour without a price


class ContractTests(unittest.TestCase):
    def test_costs(self):
        f, d = sh.contract_costs(1.0, 0.0, 0.10)
        self.assertAlmostEqual(f, 0.27)
        self.assertAlmostEqual(d, round((0.10 + 0.02 + 0.09161) * 1.21, 4))
        f, d = sh.contract_costs(0.0, 2.0, -0.01)
        self.assertAlmostEqual(f, -0.01)
        self.assertAlmostEqual(d, 0.02)  # paying to export at a negative price

    def test_update_and_note(self):
        st, t0 = {}, 1_800_000_000 // 3600 * 3600
        rows = [(t0 + 3600 * i, 0.05) for i in range(-2, 5)]
        self.assertIsNone(sh.compare_update(st, t0, 100.0, 50.0, rows))
        r = sh.compare_update(st, t0 + 3600, 101.0, 50.5, rows)
        self.assertEqual(r[:2], (1.0, 0.5))
        self.assertIsNone(sh.compare_update(st, t0 + 6 * 3600, 102.0, 51.0, rows))  # gap > 3 h skipped
        note = sh.compare_note(st, t0 + 3600)
        self.assertIn("dynamic vs fixed", note)
        self.assertLess(st["cmp"]["dyn"], st["cmp"]["fixed"])


class DailyTests(unittest.TestCase):
    def test_optimise_day_battery_and_preheat(self):
        hours = [{"h": h, "spot": 0.05 if h < 6 else (0.30 if 17 <= h <= 20 else 0.12), "imp": 0.6, "exp": 0.0,
                  "hp_kwh": 0.5, "fixed": 0.16, "dyn": 0.1} for h in range(24)]
        sav, ch, dis, pre = sh.optimise_day(hours, 1.92)
        self.assertGreater(sav, 0)
        self.assertTrue(all(h < 6 for h in ch))
        self.assertTrue(all(17 <= h <= 20 for h in dis))
        self.assertTrue(pre and all(h < 6 for h in pre))
        flat = [dict(x, spot=0.10) for x in hours]
        self.assertEqual(sh.optimise_day(flat)[:3], (0.0, [], []))  # nothing pays on a flat day

    def test_battery_from_pack_count(self):
        with mock.patch.dict(os.environ, {"SHADOW_BAT_KWH": ""}):
            self.assertEqual(sh.battery_kwh({"packs": 2}), 3.84)
            self.assertEqual(sh.battery_kwh({}), sh.BAT_KWH)

    def test_rollup_writes_daily_row(self):
        d = tempfile.mkdtemp()
        st = {"hours": {"2026-12-09": [{"h": h, "spot": 0.1, "imp": 0.5, "exp": 0.0, "hp_kwh": 0.0,
                                         "fixed": 0.135, "dyn": 0.1} for h in range(24)]}}
        with mock.patch.object(sh, "DAILY", os.path.join(d, "daily.csv")):
            note = sh.daily_rollup(st, 1_796_860_800 + 3600)  # 2026-12-10 01:00 UTC
        self.assertIn("day 2026-12-09 (24h logged): fixed 3.24 EUR, dynamic 2.40", note)
        rows = open(os.path.join(d, "daily.csv")).read().splitlines()
        self.assertEqual(rows[0] + "\n", sh.DAILY_HEADER)
        self.assertTrue(rows[1].startswith("2026-12-09,3.24,2.40,2.40,0.84"))
        self.assertNotIn("2026-12-09", st["hours"])


class BoilerTests(unittest.TestCase):
    def test_decision(self):
        self.assertEqual(sh.boiler_decision(0.20, -900), "run(surplus)")
        self.assertEqual(sh.boiler_decision(-0.01, 300), "run(cheap)")  # (-0.01+0.11161)*1.21 < 0.146
        self.assertEqual(sh.boiler_decision(0.15, 300), "off")

    def test_day_value(self):
        hours = [{"h": h, "spot": 0.10, "imp": 0.5, "exp": 1.0 if 11 <= h <= 13 else 0.0,
                  "boiler_kwh": 2.0 if h == 7 else 0.0} for h in range(24)]
        kwh, m3, vf, vd, used = sh.boiler_day(hours)
        self.assertEqual((kwh, m3), (2.0, round(2 / 9.8 / 0.9, 2)))
        self.assertAlmostEqual(vf, round(2 * sh.GAS_EUR_KWH_HEAT - 2 * 0.27, 2))
        self.assertGreater(vd, vf)          # steering into the solar hours beats running at 07:00 on fixed
        self.assertEqual(used, [11, 12])
        self.assertEqual(sh.boiler_day([dict(x, boiler_kwh=0.0) for x in hours])[0], 0.0)


class GridArbitrageTest(unittest.TestCase):
    def test_narrow_spread_does_not_pay_but_reports_margin(self):
        h = [{"h": i, "spot": 0.135 + (0.079 if i > 16 else 0)} for i in range(24)]
        gain, marg, ch, se = sh.grid_arbitrage(h, 3.84, 2.4, 0.85, sh.dyn_import_price)
        self.assertEqual((gain, ch, se), (0.0, [], []))
        self.assertLess(marg, 0)

    def test_negative_night_and_high_peak_pays(self):
        h = [{"h": i, "spot": -0.05 if i < 4 else (0.30 if i > 17 else 0.10)} for i in range(24)]
        gain, marg, ch, se = sh.grid_arbitrage(h, 3.84, 2.4, 0.85, sh.dyn_import_price)
        self.assertGreater(gain, 0)
        self.assertEqual(len(ch), 2)


class TaxReliefTest(unittest.TestCase):
    def test_relief_lowers_break_even(self):
        self.assertLess(sh.relief_import_price(0.10), sh.dyn_import_price(0.10))
        h = [{"h": i, "spot": 0.10 if i < 6 else (0.22 if i > 17 else 0.15)} for i in range(24)]
        plain = sh.grid_arbitrage(h, 3.84, 2.4, 0.85, sh.dyn_import_price)[0]
        relief = sh.grid_arbitrage(h, 3.84, 2.4, 0.85, sh.relief_import_price)[0]
        self.assertEqual(plain, 0.0)
        self.assertGreater(relief, 0)


class View2027Test(unittest.TestCase):
    def test_daily_row_has_2027_column_and_never_double_counts(self):
        with tempfile.TemporaryDirectory() as d:
            daily = os.path.join(d, "shadow-daily.csv")
            hours = [{"h": i, "spot": 0.05 if i < 6 else (0.25 if i > 17 else 0.15), "imp": 0.3, "exp": 0.0,
                      "hp_kwh": 0.0, "fixed": 0.081, "dyn": 0.1, "boiler_kwh": 0.0, "grid_w": 300}
                     for i in range(24)]
            st = {"hours": {"2026-12-10": hours}, "packs": 2}
            with mock.patch.object(sh, "DAILY", daily):
                note = sh.daily_rollup(st, 1797000000)
            head, row = open(daily).read().splitlines()[:2]
            cols = dict(zip(head.split(","), row.split(",")))
            self.assertIn("2027 view", note)
            opt, o27 = float(cols["dynamic_opt_eur"]), float(cols["dynamic_opt_2027_eur"])
            self.assertLessEqual(o27, opt)
            self.assertGreaterEqual(o27, opt - float(cols["arb_relief_eur"]) - 1e-9)
