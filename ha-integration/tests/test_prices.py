import asyncio
from datetime import datetime, timedelta
import importlib.util
import os
import unittest
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "prices", os.path.join(HERE, "..", "custom_components", "stroomprijs_agent_data_desk", "prices.py"))
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
NL = ZoneInfo("Europe/Amsterdam")
NOW = datetime(2026, 12, 25, 12, 20, tzinfo=NL)
MIDNIGHT = int(datetime(2026, 12, 25, tzinfo=NL).timestamp())
HOURS = {MIDNIGHT + h * 3600: 0.10 + h / 1000 for h in range(24)}
WEEK = 1797807600000


def source(down=(), empty=()):
    async def get(url):
        name = "ec" if "energy-charts" in url else "smard"
        if name in down:
            raise OSError("503")
        if name == "ec":
            t = [] if name in empty else [MIDNIGHT + q * 900 for q in range(96)]
            return {"unix_seconds": t, "price": [100 + i // 4 for i in range(len(t))]}
        if "index" in url:
            return {"timestamps": [1, WEEK - 604800000, WEEK]}
        days = [[(MIDNIGHT + h * 3600) * 1000, 100 + h if h < 24 else None] for h in range(48)]
        return {"series": days if str(WEEK) in url else []}
    return get


class Prices(unittest.TestCase):
    def test_both_sources_give_the_same_hours(self):
        smard = "Bundesnetzagentur | SMARD.de"
        for down, name in (((), "Energy-Charts (Fraunhofer ISE)"), (("ec",), smard)):
            hours, src = asyncio.run(p.fetch(source(down), NOW))
            self.assertEqual((src, len(hours)), (name, 24))
            for h, v in HOURS.items():
                self.assertAlmostEqual(hours[h], v)
        self.assertEqual(asyncio.run(p.fetch(source(empty=("ec",)), NOW))[1], smard)
        with self.assertRaisesRegex(RuntimeError, "Energy-Charts.*SMARD"):
            asyncio.run(p.fetch(source(("ec", "smard")), NOW))

    def test_asks_rarely(self):
        full = {**HOURS, **{h + 86400: v for h, v in HOURS.items()}}
        self.assertTrue(p.should_fetch({}, None, NOW))
        self.assertFalse(p.should_fetch({}, NOW - timedelta(minutes=29), NOW))
        self.assertFalse(p.should_fetch(HOURS, None, NOW.replace(hour=13, minute=14)))
        self.assertTrue(p.should_fetch(HOURS, None, NOW.replace(hour=13, minute=15)))
        self.assertFalse(p.should_fetch(full, None, NOW.replace(hour=18)))

    def test_summary(self):
        s = p.summary(HOURS, NOW)
        self.assertEqual(s["now"], {"eur_kwh": 0.112, "eur_kwh_incl_vat": 0.13552, "vs_today": "normal"})
        self.assertIsNone(s["cheapest_3h_window"])  # today's window (00:00 to 03:00) is over and tomorrow is not known

    def test_window_stays_put_while_it_runs(self):
        hours = {h: 0.05 if i in (12, 13, 14) else 0.2 for i, h in enumerate(HOURS)}
        hours.update({h + 86400: 0.01 if i < 3 else 0.2 for i, h in enumerate(HOURS)})
        seen = [p.summary(hours, NOW.replace(hour=h, minute=30))["cheapest_3h_window"]["start_utc"] for h in range(24)]
        self.assertEqual(seen, ["2026-12-25T11:00Z"] * 15 + ["2026-12-25T23:00Z"] * 9)

    def test_all_prices_equal(self):
        self.assertIsNone(p.summary({h: 0.1 for h in HOURS}, NOW)["now"]["vs_today"])

    def test_change_to_summer_time(self):
        start = int(datetime(2026, 3, 29, tzinfo=NL).timestamp())
        hours = {start + h * 3600: h / 100 for h in range(23)}
        self.assertEqual(p.summary(hours, datetime(2026, 3, 29, 12, tzinfo=NL))["now"]["eur_kwh"], 0.11)


if __name__ == "__main__":
    unittest.main()
