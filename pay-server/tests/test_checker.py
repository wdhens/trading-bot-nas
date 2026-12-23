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
                "factors": {"flags": [], "x": "SECRET-FACTOR"}, "not_checked": ["SECRET-NC"], "sources": ["SECRET-SRC"]}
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
        self.assertNotIn("/v1/token-verdict", page)  # Base is closed: no paid answer offered
        self.assertIn("/v1/token-verdict?token=" + A, self.get("/check/token/bnb/" + A)[1].decode())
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

    def test_insufficient_data_noindex_and_retried_after_ten_minutes(self):
        m.build_verdict_query, calls = fake("INSUFFICIENT_DATA")
        code, raw, _, h = self.get("/check/token/base/" + A)
        self.assertEqual((code, h["Cache-Control"]), (200, "no-store"))
        self.assertIn('content="noindex,follow"', raw.decode())
        self.get("/check/token/base/" + A)
        self.assertEqual(len(calls), 1)               # a reload does not spend budget
        for r in m._CHECKER_STATE["results"].values():
            r["ts"] -= 601
        self.get("/check/token/base/" + A)
        self.assertEqual(len(calls), 2)

    def test_on_by_default(self):
        self.assertTrue(self.old[0])

    def _avoid(self, flags, contract, liquidity):
        def build(params):
            return {"query": dict(params), "answer": {"subject": "token", "symbol": "?", "decision": "HIGH_RISK_FOUND", "confidence": .9, "reason": "r"},
                    "dimensions": {"contract": {"level": contract}, "trading": {"level": "not_tested"}, "liquidity": {"level": liquidity}},
                    "factors": {"flags": flags}}
        m.build_verdict_query = build
        m._CHECKER_STATE["results"] = {}
        return self.get("/check/token/base/" + A)[1].decode()

    def test_wallet_address_or_thin_pool_is_not_published_as_avoid(self):
        for flags, c, l, label in ((["no_contract_code"], "critical", "unknown", "No token contract here"),
                                   ([], "low", "critical", "Little liquidity found")):
            page = self._avoid(flags, c, l)
            self.assertIn(label, page)
            self.assertNotIn(">High risk found<", page)
            self.assertIn('content="noindex,follow"', page)
            self.assertNotIn(A, self.get("/check/sitemap.xml")[1].decode())
        page = self._avoid(["can_mint"], "critical", "critical")
        self.assertIn(">High risk found<", page)
        self.assertIn('content="index,follow"', page)

    def test_pool_with_only_weak_economics_is_not_called_avoid(self):
        def build(params):
            return {"query": {"pool": "ETH-USDC", "chain": "base"}, "answer": {"subject": "pool", "symbol": "ETH-USDC", "decision": "HIGH_RISK_FOUND",
                    "confidence": .6, "reason": "r"}, "dimensions": {"contract": {"level": contract}, "economic": {"level": "unfavourable"}}}
        m.build_verdict_query = build
        for contract, label in (("elevated", "Fees may not cover the expected loss"), ("critical", ">High risk found<")):
            m._CHECKER_STATE["results"] = {}
            self.assertIn(label, self.get("/check/pool/base/ETH-USDC")[1].decode())

    def test_delegated_wallet_is_not_a_token(self):
        old = m._rpc_chain
        m._rpc_chain = lambda *a: "0xEF0100" + "ab" * 20
        try:
            r = m.build_token_risk("base", A)
        finally:
            m._rpc_chain = old
        self.assertEqual(r["flags"], ["no_contract_code"])
        self.assertEqual(r["contract"]["eip7702_delegate"], "0x" + "ab" * 20)

    def test_crawlers_only_get_stored_results(self):
        m.build_verdict_query, calls = fake()
        u = "/check/token/base/" + A
        self.assertEqual(m.checker_route(u, {}, "5.5.5.5", True)[0], 404)
        self.get(u)
        for r in m._CHECKER_STATE["results"].values():
            r["ts"] -= 10 * 86400
        self.assertEqual(m.checker_route(u, {}, "5.5.5.5", True)[0], 200)
        self.assertEqual((len(calls), m._CHECKER_STATE["used"]), (1, 1))

    def test_stops_before_the_paid_feeds_quota_is_gone(self):
        m.build_verdict_query, calls = fake()
        key, use = m.ALCHEMY_API_KEY, dict(m._ALCH_USE)
        try:
            m.ALCHEMY_API_KEY = "k"
            m._ALCH_USE.update({"day": time.strftime("%Y-%m-%d", time.gmtime()), "cu": int(m.ALCHEMY_DAILY_CU * .61)})
            self.assertEqual(self.get("/check/token/base/" + A)[0], 429)
            self.assertEqual(calls, [])
        finally:
            m.ALCHEMY_API_KEY = key
            m._ALCH_USE.update(use)

    def test_title_shows_address_because_symbols_can_be_faked(self):
        m.build_verdict_query, _ = fake()
        self.assertIn("<title>TKN (0x8335...2913) token risk check on Base,", self.get("/check/token/base/" + A)[1].decode())

    def test_engine_failure_is_502_not_cached(self):
        def boom(params):
            raise RuntimeError("rpc down")
        m.build_verdict_query = boom
        self.assertEqual(self.get("/check/token/base/" + A)[0], 502)

    def test_sitemap_lists_only_indexable(self):
        m.build_verdict_query, _ = fake("HIGH_RISK_FOUND")
        self.get("/check/token/base/" + A)
        m.build_verdict_query, _ = fake("INSUFFICIENT_DATA")
        self.get("/check/token/base/0x%040x" % 5)
        xml = self.get("/check/sitemap.xml")[1].decode()
        self.assertIn("/check/token/base/" + A, xml)
        self.assertNotIn("%040x" % 5, xml)

    def test_mcp_tool_shares_cache_and_budget_and_hides_paid_parts(self):
        m.build_verdict_query, calls = fake()

        def call(args):
            r = m.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": "check_token_or_pool", "arguments": args}})["result"]
            return r, r.get("structuredContent")
        r, out = call({"token": A})
        self.assertEqual((out["available"], out["decision"], out["levels"]["contract"]), (True, "CAUTION", "elevated"))
        self.assertTrue(out["share_url"].endswith("/check/token/base/" + A))
        self.assertNotIn("url", out["full_answer"])                           # Base is closed: nothing paid is offered
        self.assertNotIn("SECRET", str(r))
        call({"token": A})
        self.assertEqual((len(calls), m._CHECKER_STATE["used"]), (1, 1))      # second call came from the cache
        _, out = call({"pool": "eth-usdc"})
        self.assertEqual((out["subject"], out["full_answer"]["price_usd"]), ("pool", 0.05))
        _, out = call({"token": A, "chain": "bnb"})
        self.assertIn("/v1/token-verdict?token=" + A, out["full_answer"]["url"])
        for bad in ({}, {"token": A, "pool": "ETH-USDC"}, {"token": "nope"}):
            self.assertTrue(call(bad)[0]["isError"], bad)
        m.CHECKER_IP_HOURLY = 0
        _, out = call({"token": "0x" + "1" * 40})
        self.assertFalse(out["available"])
        m.CHECKER_ENABLED = False
        self.assertFalse(call({"token": A})[1]["available"])

    def test_token_feeds_lead_to_each_other(self):
        for path, nxt in (("/v1/token-risk", "/v1/token-check"), ("/v1/token-check", "/v1/token-verdict"),
                          ("/v1/impermanent-loss", "/v1/pool-verdict")):
            self.assertEqual(m.related_feeds(path)[0]["path"], nxt)

    def test_bad_paths(self):
        for p in ("/check/token/base/zzz", "/check/token/nochain/" + A, "/check/pool/base/ETH", "/check/other/x"):
            self.assertEqual(self.get(p)[0], 400, p)


if __name__ == "__main__":
    unittest.main()
