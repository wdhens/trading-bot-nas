"""Offline tests for 3.105.0: view counts survive a restart and are compared with real sales of the same days."""
import json, os, sys, tempfile, time, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pay_server as base
m = base.m


def day(n):
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() - n * 86400))


def w(prefix, suffix):
    return "0x" + prefix + "0" * 32 + suffix


class Funnel(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = os.path.join(t.name, "v.json")
        for p in (mock.patch.object(m, "VIEW_DAYS_PATH", self.path), mock.patch.dict(m._LOOKERS, {}, clear=True),
                  mock.patch.dict(m._VIEW_BASE, {"days": {}, "ok": False})):
            p.start()
            self.addCleanup(p.stop)

    def restart(self):
        m._LOOKERS.clear()
        m._VIEW_BASE.update(days={}, ok=False)
        m.view_days_load()

    def test_counts_survive_restarts_and_repeated_saves(self):
        self.restart()
        m.record_looker("/v1/regime", "node", "1.1.1.1")
        m.record_looker("/v1/regime", "UptimeRobot", "2.2.2.2")
        m.view_days_save()
        m.view_days_save()  # a second save must not count twice
        self.restart()
        m.record_looker("/v1/regime", "node", "3.3.3.3")
        m.view_days_save()
        row = json.load(open(self.path))[day(0)]
        self.assertEqual((row["likely_buyer"], row["crawler"], row["likely_buyer_clients"]), (2, 1, 2))
        self.assertEqual(row["by_path"], {"/v1/regime": 2})
        self.assertNotIn("1.1.1.1", open(self.path).read())

    def test_unreadable_file_is_never_overwritten(self):
        open(self.path, "w").write("{broken")
        self.restart()
        m.record_looker("/v1/regime", "node", "1.1.1.1")
        m.view_days_save()
        self.assertEqual(open(self.path).read(), "{broken")

    def test_same_days_real_sales_only(self):
        v = lambda n: {"crawler": 5, "directory_test": 1, "likely_buyer": n, "likely_buyer_clients": 1, "by_path": {"/v1/regime": n}}
        m._VIEW_BASE["days"] = {day(3): v(50), day(2): v(10), day(1): v(30)}
        log = [(w("1111", "aaaa"), day(9), "/v1/regime", "node", .02), (w("1111", "aaaa"), day(1), "/v1/regime", "node", .02),
               (w("a1d1", "1978"), day(1), "/v1/regime", "node", .02)]
        with mock.patch.dict(m._SALES, {"ext_log": log}):
            f = m.view_funnel()
            self.assertEqual((f["days"], f["possible_buyer_views"], f["organic_sales"]), (2, 40, 1))
            self.assertIsNone(f["sales_per_100_views"])  # one sale is no rate
        with mock.patch.dict(m._SALES, {"ext_log": [(w("1111", "aaaa"), day(1), "/v1/regime", "node", .02)] * 20}):
            self.assertEqual(m.view_funnel()["sales_per_100_views"], 50.0)

    def test_stats_no_longer_mix_periods(self):
        s = m.public_stats()
        self.assertIn("view_funnel", s)
        self.assertNotIn("conversion_by_path", s)


if __name__ == "__main__":
    unittest.main()
