"""3.86.0: NL prices fall back to cached day-ahead rows during an Energy-Charts outage."""
import os, sys, time, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pay_server as t  # noqa: E402
m = t.m


class NlStale(unittest.TestCase):
    def test_stale_cache_used_when_upstream_fails(self):
        now = int(time.time())
        base = now - now % 3600 - 3600
        unix = [base + 3600 * i for i in range(30)]
        old = m._EU_ZONES.get("NL"), m._http_get_json
        m._EU_ZONES["NL"] = {"ts": now - 10 * 3600, "unix": unix, "price": [90.0] * 30, "license": "CC BY 4.0"}
        def boom(*a, **k):
            raise RuntimeError("HTTP Error 503")
        m._http_get_json = boom
        try:
            rows = m._nl_prices_ec(now)
            self.assertTrue(rows)
            m._EU_ZONES["NL"] = {}
            with self.assertRaises(Exception):
                m._nl_prices_ec(now)
        finally:
            m._http_get_json = old[1]
            if old[0] is None:
                m._EU_ZONES.pop("NL", None)
            else:
                m._EU_ZONES["NL"] = old[0]


if __name__ == "__main__":
    unittest.main()
