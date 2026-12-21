"""Offline tests for the free public checker (/check, 3.98.0). Verdict engine is stubbed, no network."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PUBLIC_BASE_URL", "https://example.test")
from test_pay_server import m  # noqa: E402

A = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"


def fake(decision="CAUTION"):
    calls = []

    def build(params):
        calls.append(params)
        if "pool" in params:
            q = {"pool": params["pool"], "chain": params.get("chain") or "base", "range_pct": None}
            subj, sym = "pool", params["pool"]
        else:
            q = {"token": params["token"], "chain": params["chain"]}
            subj, sym = "token", "TKN"
        return {"feed": "verdict", "query": q,
                "answer": {"subject": subj, "symbol": sym, "decision": decision, "confidence": 0.8, "reason": "contract: <b>owner</b> active"},
                "dimensions": {"contract": {"level": "elevated", "why": "SECRET-WHY"}, "trading": {"level": "not_tested", "why": "x"},
                               "liquidity": {"level": "low", "why": "x"}, "economic": {"level": "n/a", "why": "x"}},
                "factors": ["SECRET-FACTOR"], "not_checked": ["SECRET-NC"], "sources": ["SECRET-SRC"]}
    return build, calls


class Checker(unittest.TestCase):
    def setUp(self):
        self.old = (m.CHECKER_ENABLED, m.build_verdict_query, m.CHECKER_PATH)
        m.CHECKER_ENABLED = True
        m.CHECKER_PATH = os.path.join(os.environ["PAY_DATA_DIR"], "checker-%s.json" % time.time())
        m._CHECKER_STATE.update({"loaded": True, "results": {}, "day": "", "used": 0, "ip": {}})
        m.CHECKER_DAILY_BUDGET, m.CHECKER_IP_HOURLY = 100, 6

    def tearDown(self):
        m.CHECKER_ENABLED, m.build_verdict_query, m.CHECKER_PATH = self.old

    def get(self, path, query=None, ip="1.1.1.1"):
        return m.checker_route(path, query or {}, ip)

    def test_disabled_is_404(self):
        m.CHECKER_ENABLED = False
        self.assertEqual(self.get("/check")[0], 404)
        self.assertEqual(self.get("/check/token/base/" + A)[0], 404)

    def test_form_redirects_to_canonical_and_validates(self):
        code, _, _, h = self.get("/check", {"token": [A.upper().replace("0X", "0x")], "chain": ["base"]})
        self.assertEqual((code, h["Location"]), (302, "/check/token/base/" + A))
        self.assertEqual(self.get("/check", {"token": ["nope"]})[0], 400)
        code, _, _, h = self.get("/check", {"pool": ["eth-usdc"]})
        self.assertEqual((code, h["Location"]), (302, "/check/pool/base/ETH-USDC"))

    def test_result_page_free_part_only_and_escaped(self):
        m.build_verdict_query, calls = fake()
        code, raw, _, _ = self.get("/check/token/base/" + A)
        page = raw.decode()
        self.assertEqual(code, 200)
        for secret in ("SECRET-WHY", "SECRET-FACTOR", "SECRET-NC", "SECRET-SRC"):
            self.assertNotIn(secret, page)
        self.assertNotIn("<b>owner</b>", page)       # reason is escaped
        self.assertIn("&lt;b&gt;owner", page)
        self.assertIn('content="index,follow"', page)
        self.assertIn("/v1/token-verdict?token=" + A, page)
        self.assertIn('rel="canonical" href="https://example.test/check/token/base/' + A, page)

    def test_never_says_safe_without_negation(self):
        m.build_verdict_query, _ = fake("NO_MATERIAL_RED_FLAGS_DETECTED")
        page = self.get("/check/token/base/" + A)[1].decode().lower()
        self.assertIn("not a safety guarantee", page)
        self.assertNotIn("is safe", page)
        self.assertNotIn(">safe<", page)

    def test_second_view_is_cached_no_budget_used(self):
        m.build_verdict_query, calls = fake()
        self.get("/check/token/base/" + A)
        self.get("/check/token/base/" + A, ip="9.9.9.9")
        self.assertEqual(len(calls), 1)
        self.assertEqual(m._CHECKER_STATE["used"], 1)

    def test_ip_limit_and_daily_budget(self):
        m.build_verdict_query, calls = fake()
        m.CHECKER_IP_HOURLY = 2
        for i in range(2):
            self.assertEqual(self.get("/check/token/base/0x%040x" % (i + 1))[0], 200)
        code, raw, _, _ = self.get("/check/token/base/0x%040x" % 99)
        self.assertEqual(code, 429)
        self.assertIn('content="noindex,follow"', raw.decode())
        self.assertEqual(self.get("/check/token/base/0x%040x" % 99, ip="2.2.2.2")[0], 200)
        m.CHECKER_DAILY_BUDGET = 3          # 3 used so far
        self.assertEqual(self.get("/check/token/base/0x%040x" % 100, ip="3.3.3.3")[0], 429)
        self.assertEqual(self.get("/check/token/base/0x%040x" % 1)[0], 200)   # cached stays available

    def test_pool_costs_two(self):
        m.build_verdict_query, _ = fake()
        self.get("/check/pool/base/ETH-USDC")
        self.assertEqual(m._CHECKER_STATE["used"], 2)

    def test_insufficient_data_not_cached_not_indexed(self):
        m.build_verdict_query, calls = fake("INSUFFICIENT_DATA")
        code, raw, _, _ = self.get("/check/token/base/" + A)
        self.assertEqual(code, 200)
        self.assertIn('content="noindex,follow"', raw.decode())
        self.assertEqual(m._CHECKER_STATE["results"], {})

    def test_engine_failure_is_502_not_cached(self):
        def boom(params):
            raise RuntimeError("rpc down")
        m.build_verdict_query = boom
        self.assertEqual(self.get("/check/token/base/" + A)[0], 502)

    def test_sitemap_lists_only_indexable(self):
        m.build_verdict_query, _ = fake("AVOID")
        self.get("/check/token/base/" + A)
        m.build_verdict_query, _ = fake("INSUFFICIENT_DATA")
        self.get("/check/token/base/0x%040x" % 5)
        xml = self.get("/check/sitemap.xml")[1].decode()
        self.assertIn("/check/token/base/" + A, xml)
        self.assertNotIn("%040x" % 5, xml)

    def test_bad_paths(self):
        for p in ("/check/token/base/zzz", "/check/token/nochain/" + A, "/check/pool/base/ETH", "/check/other/x"):
            self.assertEqual(self.get(p)[0], 400, p)


if __name__ == "__main__":
    unittest.main()
