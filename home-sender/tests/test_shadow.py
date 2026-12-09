import importlib.util
import json
import os
import tempfile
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
                return {"active_power_w": -812.4}
            if "properties/report" in url:
                return {"properties": {"electricLevel": 64, "outputHomePower": 300, "gridInputPower": 0}}
            return {"hp1": {"power": 950, "temperatureOutside": 4.2}}
        env = {"HOME_SENDER_DIR": d, "HOME_P1_HOST": "10.0.0.2", "ZENDURE_HOST": "10.0.0.3"}
        with mock.patch.dict(os.environ, env), mock.patch.object(sh, "DIR", d), \
                mock.patch.object(sh, "CSV", os.path.join(d, "shadow.csv")), \
                mock.patch.object(sh, "STATE", os.path.join(d, "s.json")), mock.patch.object(sh, "get_json", fake):
            sh.main()
            sh.main()
        lines = open(os.path.join(d, "shadow.csv")).read().splitlines()
        self.assertEqual(lines[0] + "\n", sh.HEADER)
        self.assertEqual(len(lines), 3)
        self.assertLess(len(lines[1]), 150)
        self.assertTrue(lines[1].endswith(",hold,shadow-only") or "shadow-only" in lines[1])
        self.assertIn(",64,300,950,4.2,", lines[1])
        self.assertEqual(open(sh.__file__).read().count("method=\"GET\""), 1)
