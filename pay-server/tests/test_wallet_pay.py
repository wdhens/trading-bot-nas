"""Offline tests for 3.108.0: wallet checkup page, browser pay button, discovery texts. No network."""
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PUBLIC_BASE_URL", "https://example.test")
from test_pay_server import m  # noqa: E402

W = "0x" + "ab" * 20


def health(label="caution", hf=1.32, failed=()):
    pos = {} if label == "no_position" else {"base": {"label": label, "health_factor": hf, "collateral_usd": 98765.43}}
    ans = {"label": label, "worst_market": "base", "health_factor": hf, "collateral_fall_to_liquidation_pct": 24.2}
    return {"answer": ans if pos else {"label": label}, "positions": pos, "markets_read": 22 - len(failed),
            "markets_failed": list(failed), "not_covered": ["Morpho"], "as_of": 1766419200}


class WalletPage(unittest.TestCase):
    def setUp(self):
        self.old = m.build_wallet_health
        self.calls = []
        m._WALLET_CACHE.clear()
        m._CHECKER_STATE.update({"loaded": True, "results": {}, "day": "", "used": 0, "ip": {}})
        m.CHECKER_DAILY_BUDGET, m.CHECKER_IP_HOURLY = 100, 6
        m.build_wallet_health = lambda a: (self.calls.append(a), health())[1]

    def tearDown(self):
        m.build_wallet_health = self.old

    def post(self, a, ip="1.1.1.1", now=None):
        return m.wallet_check({"address": [a]}, ip, now)

    def test_result_shows_summary_and_sells_the_detail(self):
        code, page = self.post(W)
        self.assertEqual(code, 200)
        self.assertIn("1.32", page)
        self.assertIn("24.2%", page)
        self.assertIn('data-url="/v1/wallet-health?address=' + W, page)
        self.assertNotIn("98765", page)            # per-market detail is the paid answer
        self.assertIn("noindex", page)

    def test_cached_two_minutes_then_read_again(self):
        self.post(W, now=1000)
        self.post(W, now=1100)
        self.assertEqual(len(self.calls), 1)
        self.post(W, now=1300)
        self.assertEqual(len(self.calls), 2)

    def test_bad_address_is_escaped_and_not_read(self):
        code, page = self.post('"><script>alert(1)</script>')
        self.assertEqual((code, self.calls), (400, []))
        self.assertNotIn("alert(1)", page)

    def test_hourly_limit(self):
        for i in range(6):
            self.assertEqual(self.post("0x" + "%040x" % i)[0], 200)
        self.assertEqual(self.post("0x" + "f" * 40)[0], 429)

    def test_failed_markets_are_named_and_total_failure_is_an_error(self):
        m.build_wallet_health = lambda a: health("no_position", failed=("linea",))
        page = self.post(W)[1]
        self.assertIn("linea", page)
        self.assertIn("Partial result", page)
        self.assertNotIn("paybox", page)           # nothing to sell without a position
        m._WALLET_CACHE.clear()
        m.build_wallet_health = lambda a: dict(health("no_position"), markets_read=0)
        self.assertEqual(self.post(W)[0], 502)

    def test_routes(self):
        self.assertEqual(m.checker_route("/check/wallet", {}, "1.1.1.1")[0], 200)
        code, raw, ctype, _ = m.checker_route("/check/pay.js", {}, "1.1.1.1")
        self.assertEqual(code, 200)
        self.assertIn("javascript", ctype)
        js = raw.decode()
        self.assertIn(m.PAY_TO.lower(), js)
        self.assertNotIn("__PAYTO__", js)
        self.assertIn(m.USDC_BASE.lower(), js)
        self.assertNotRegex(js, r"innerHTML|eth_sendTransaction|personal_sign|approve\(")


class Discovery(unittest.TestCase):
    def feeds(self):
        return {f["path"]: f for f in m.FEEDS} if isinstance(m.FEEDS, list) else {f["path"]: f for f in m.FEEDS.values()}

    def test_use_when_fits_and_is_present(self):
        feeds = self.feeds()
        for path, text in m.USE_WHEN.items():
            d = m.resource_info(feeds[path])["description"]
            self.assertIn(text, d, path)
            self.assertLessEqual(len(d), 500, path)

    def test_header_stays_under_the_proxy_limit(self):
        for f in self.feeds().values():
            self.assertLessEqual(len(m.payment_required_header(m.payment_required_v2(f, "PAYMENT-SIGNATURE header is required"))), m.PR_HEADER_MAX)

    def test_index_gets_the_example_when_client_echoes_the_slim_copy(self):
        f = self.feeds()["/v1/aave"]
        slim = m.bazaar_extension(f)
        slim["info"].pop("output")
        p = {"extensions": {"bazaar": slim}}
        m.attach_discovery(p, 2, f)
        self.assertIn("example", p["extensions"]["bazaar"]["info"]["output"])


if __name__ == "__main__":
    unittest.main()
