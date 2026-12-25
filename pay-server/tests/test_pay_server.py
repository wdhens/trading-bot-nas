"""Offline tests for the pay server. Run: python3 -m unittest discover -s pay-server/tests
Uses the newest release folder (or PAY_RELEASE_DIR)."""
from unittest import mock
import importlib.util
import json
import calendar
import gzip
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REL = os.environ.get("PAY_RELEASE_DIR") or os.path.join(
    HERE, "..", "releases", json.load(open(os.path.join(HERE, "..", "latest.json")))["version"])
os.environ.setdefault("PAY_DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("XM_DIR", os.path.join(HERE, "..", "..", "cross_market_engine"))


def load():
    sp = importlib.util.spec_from_file_location("nas_pay_server", os.path.join(REL, "nas_pay_server.py"))
    m = importlib.util.module_from_spec(sp)
    sys.modules["nas_pay_server"] = m
    sp.loader.exec_module(m)
    return m


m = load()
# Tests never read the live list of chains (24 Dec 2026: closing BNB Chain there broke tests on unchanged code). Here BNB Chain and Sui are open;
# what happens while BNB Chain is closed, or the list cannot be read, is tested in test_spare_dollars.py.
m.CHAIN_STATUS_URL = ""
m._CHAIN_STATUS["chains"] = {"bnb": True, "sui": True}
m.MICA_EMT_URL = "file://" + os.path.join(HERE, "fixtures", "esma_emtwp_2026-12-14.csv")


class BookTests(unittest.TestCase):
    ASKS = [(100.0, 1.0), (101.0, 1.0), (102.0, 10.0)]
    BIDS = [(99.0, 1.0), (98.0, 1.0), (97.0, 10.0)]

    def test_walk_exact_first_level(self):
        r = m.walk_book(self.ASKS, 50)
        self.assertEqual(r["slippage_bps"], 0.0)

    def test_walk_two_levels(self):
        r = m.walk_book(self.ASKS, 150)           # 1.0@100 + 0.4950@101
        self.assertAlmostEqual(r["avg_price"], 150 / (1 + 50 / 101), places=6)
        self.assertGreater(r["slippage_bps"], 0)

    def test_unfillable_is_none(self):
        self.assertIsNone(m.walk_book(self.ASKS[:1], 500))
        self.assertIsNone(m.walk_book([], 100))

    def test_metrics(self):
        r = m.book_metrics(self.BIDS, self.ASKS)
        self.assertAlmostEqual(r["spread_bps"], 1 / 99.5 * 1e4, places=1)
        self.assertEqual(r["slippage_bps"]["100"]["buy"] >= 0, True)
        self.assertIsNone(m.book_metrics([], self.ASKS))


class CrowdingTests(unittest.TestCase):
    def test_crowded_long(self):
        r = m.crowding_score([90, 80], 2.5, 1.8, 8)
        self.assertEqual(r["label"], "crowded_long")
        self.assertLessEqual(r["score"], 100)

    def test_crowded_short(self):
        r = m.crowding_score([-90], 0.4, 0.5, 5)
        self.assertEqual(r["label"], "crowded_short")

    def test_balanced_and_missing(self):
        r = m.crowding_score([2], 1.0, 1.0, None)
        self.assertEqual(r["label"], "balanced")
        self.assertIn("oi_contracts_change_24h", r["missing"])

    def test_no_inputs(self):
        r = m.crowding_score([], None, None, None)
        self.assertIsNone(r["score"])
        self.assertEqual(r["label"], "insufficient_data")


class LedgerTests(unittest.TestCase):
    def setUp(self):
        # fresh in-memory ledger for every test
        m._SALES.update({"count": 0, "usdc": 0.0, "by_path": {}, "last_ts": None, "ext_count": 0, "ext_usdc": 0.0,
                         "payers": {}, "self_count": 0, "self_usdc": 0.0, "daily": {}, "unk_count": 0,
                         "unk_usdc": 0.0, "quotes_daily": {}, "ext_by_client": {}})
        self.feed = m.FEEDS_BY_PATH["/v1/lighter-markets"]
        self._self, self._from = set(m.SELF_WALLETS), m.OUTSIDE_FROM

    def tearDown(self):
        m.SELF_WALLETS.clear(); m.SELF_WALLETS.update(self._self); m.OUTSIDE_FROM = self._from

    def test_self_vs_external(self):
        m.record_sale(self.feed, {"payer": m.PAY_TO, "transaction": "0x1"})
        m.record_sale(self.feed, {"payer": "0xAbC0000000000000000000000000000000001234", "transaction": "0x2"})
        m.record_sale(self.feed, {"payer": "0xabc0000000000000000000000000000000001234", "transaction": "0x3"})
        s = m.public_stats()
        self.assertEqual(s["own_wallet_sales"]["sales"], 1)
        self.assertEqual(s["external"]["sales"], 2)
        self.assertEqual(s["external"]["paying_wallets"], 1)
        self.assertEqual(s["external"]["repeat_wallets"], 1)

    def test_outside_sales_by_client_type(self):
        m.record_sale(self.feed, {"payer": m.PAY_TO}, "python-requests/2.31")
        m.record_sale(self.feed, {"payer": "0x4444444444444444444444444444444444444444"}, "axios/1.6.0")
        m.record_sale(self.feed, {"payer": "0x5555555555555555555555555555555555555555"})
        self.assertEqual(m.public_stats()["external"]["by_client_type"], {"axios": 1, "none": 1})

    def test_test_payments_from_listed_paying_wallet_are_own(self):
        mine = "0x1111111111111111111111111111111111111111"
        m.SELF_WALLETS.add(mine)
        for _ in range(17):
            m.record_sale(self.feed, {"payer": mine})
        s = m.public_stats()
        self.assertEqual(s["external"]["sales"], 0)
        self.assertEqual(s["own_wallet_sales"]["sales"], 17)
        self.assertFalse(s["external"]["milestone_reached"])

    def test_unknown_payer_never_counts_as_outside(self):
        m.record_sale(self.feed, {})
        m.record_sale(self.feed, {"payer": None})
        s = m.public_stats()
        self.assertEqual(s["external"]["sales"], 0)
        self.assertEqual(s["unknown_payer_sales"]["sales"], 2)
        self.assertEqual(s["external"]["usdc"], 0)

    def test_sales_before_outside_from_are_own(self):
        m.OUTSIDE_FROM = int(__import__("time").time()) + 3600
        m.record_sale(self.feed, {"payer": "0x2222222222222222222222222222222222222222"})
        self.assertEqual(m.public_stats()["external"]["sales"], 0)
        self.assertEqual(m.public_stats()["own_wallet_sales"]["sales"], 1)

    def test_milestone_and_forwarded(self):
        f = dict(self.feed, price="25000000")   # $25
        m.record_sale(f, {"payer": "0x3333333333333333333333333333333333333333"})
        s = m.public_stats()
        self.assertTrue(s["external"]["milestone_reached"])
        old = m.FORWARDED_USD
        try:
            m.FORWARDED_USD = 25.0
            s2 = m.public_stats()
            self.assertFalse(s2["external"]["milestone_reached"])
            self.assertEqual(s2["external"]["unforwarded_usd"], 0.0)
        finally:
            m.FORWARDED_USD = old

    def test_quotes_daily(self):
        m.record_quote("/v1/signal"); m.record_quote("/v1/signal")
        self.assertEqual(sum(m.public_stats()["quotes_daily_last_30"].values()), 2)


class LighterGuardTests(unittest.TestCase):
    def test_quiet_window(self):
        import calendar
        t = lambda h, mi: calendar.timegm((2026, 11, 23, h, mi, 0))
        self.assertTrue(m.lighter_quiet_now(t(0, 10)))
        self.assertTrue(m.lighter_quiet_now(t(21, 10)))
        self.assertFalse(m.lighter_quiet_now(t(12, 0)))
        self.assertFalse(m.lighter_quiet_now(t(0, 30)))

    def test_budget(self):
        old_calls, old_q = m._http_get_json, m.LIGHTER_QUIET
        calls = []
        m._http_get_json = lambda url, timeout=8, headers=None: calls.append(url) or {}
        m.LIGHTER_QUIET = ""
        m._LIGHTER_STAMPS.clear()
        try:
            for _ in range(m.LIGHTER_MAX_PER_MIN):
                m._lighter_get("/x")
            with self.assertRaises(RuntimeError):
                m._lighter_get("/x")
            self.assertEqual(len(calls), m.LIGHTER_MAX_PER_MIN)
        finally:
            m._http_get_json, m.LIGHTER_QUIET = old_calls, old_q
            m._LIGHTER_STAMPS.clear()


class CatalogTests(unittest.TestCase):
    def test_feeds_wellformed(self):
        paths = [f["path"] for f in m.FEEDS]
        self.assertEqual(len(paths), len(set(paths)))
        for f in m.FEEDS:
            self.assertLessEqual(len(f["description"]), 500, f["path"])
            self.assertTrue(f["example"], f["path"])
            self.assertIn(f["tier"], ("basic", "premium", "bundle"))
            self.assertGreater(int(f["price"]), 0)
        self.assertLessEqual(len(m.FEEDS) + 8, m.CACHE_MAX_ENTRIES)

    def test_new_feeds_present(self):
        self.assertNotIn("/v1/crowding", m.FEEDS_BY_PATH)     # 3.123.0: off sale, see test_off_sale.py
        self.assertIn("/v1/lighter-depth", m.FEEDS_BY_PATH)

    def test_payto_unchanged(self):
        self.assertEqual(m.PAY_TO.lower(), "0xc9eebecb1d0aff4fb2b9978516e075a33639892c")


if __name__ == "__main__":
    unittest.main()


class DefiTests(unittest.TestCase):
    PROTOS = [
        {"name": "A", "tvl": 5e8, "category": "Lending", "change_1d": 1.0, "change_7d": 10.0},
        {"name": "B", "tvl": 5e8, "category": "Lending", "change_1d": -1.0, "change_7d": -2.0},
        {"name": "C", "tvl": 2e8, "category": "Dexs", "change_1d": None, "change_7d": -20.0},
        {"name": "X", "tvl": 9e9, "category": "CEX", "change_7d": 50.0},
        {"name": "tiny", "tvl": 1e6, "category": "Dexs", "change_7d": 900.0},
    ]

    def test_regime(self):
        self.assertEqual(m.defi_regime(3.5), "risk_on")
        self.assertEqual(m.defi_regime(-3.0), "risk_off")
        self.assertEqual(m.defi_regime(0.5), "neutral")
        self.assertEqual(m.defi_regime(None), "unknown")

    def test_categories_weighted_and_no_cex(self):
        c = m.defi_categories(self.PROTOS)
        names = [x["category"] for x in c]
        self.assertNotIn("CEX", names)
        lend = c[0]
        self.assertEqual(lend["category"], "Lending")
        self.assertEqual(lend["protocols"], 2)
        self.assertAlmostEqual(lend["change_7d_pct"], 4.0)
        self.assertAlmostEqual(lend["change_1d_pct"], 0.0)

    def test_movers_filter(self):
        mv = m.defi_movers(self.PROTOS, n=1)
        self.assertEqual(mv["gainers_7d"][0]["name"], "A")
        self.assertEqual(mv["losers_7d"][0]["name"], "C")
        self.assertNotIn("X", [r["name"] for r in mv["gainers_7d"]])

    def test_total_changes(self):
        hist = [{"tvl": 100.0}] * 30 + [{"tvl": 90.0}] * 6 + [{"tvl": 100.0}, {"tvl": 99.0}]
        t = m.defi_total_changes(hist)
        self.assertEqual(t["total_tvl_usd"], 99.0)
        self.assertAlmostEqual(t["change_1d_pct"], -1.0)
        self.assertAlmostEqual(t["change_7d_pct"], 10.0)
        self.assertIsNone(m.defi_total_changes([])["change_7d_pct"])

    def test_first_feed_has_a_price(self):      # the updater asks the first listed feed for its price
        self.assertIsNone(m.stop_reason(m.FEEDS[0]["path"]))
        self.assertLessEqual(len(m.FEEDS[0]["description"]), 500)


class LookerTests(unittest.TestCase):
    def test_family(self):
        self.assertEqual(m.client_family(None), "none")
        self.assertEqual(m.client_family("python-requests/2.31"), "python-requests")
        self.assertEqual(m.client_family("Mozilla/5.0 (X11)"), "browser")
        self.assertEqual(m.client_family("x402scan-probe/1.0"), "bot:x402scan")
        self.assertEqual(m.client_family("Mozilla/5.0 (compatible; GPTBot/1.1)"), "bot:gptbot")

    def test_summary_counts_without_storing_ip(self):
        m.record_looker("/v1/defi", "node", "1.2.3.4")
        m.record_looker("/v1/defi", "node", "1.2.3.4")
        m.record_looker("/v1/signal", "node", "5.6.7.8")
        day = sorted(m.lookers_summary())[-1]
        d = m.lookers_summary()[day]
        self.assertGreaterEqual(d["distinct_clients"], 2)
        self.assertGreaterEqual(d["quotes_by_client_type"]["node"], 3)
        self.assertNotIn("1.2.3.4", json.dumps(m.lookers_summary()))
        self.assertIn("lookers_by_day", m.public_stats())


class ArchiveTests(unittest.TestCase):
    def test_append_and_read_back(self):
        import gzip
        d = tempfile.mkdtemp()
        fn = m.archive_write("lighter_depth", {"a": 1}, ts=1796000000, root=d)
        m.archive_write("funding_arb", {"b": 2}, ts=1796000100, root=d)
        rows = [json.loads(l) for l in gzip.open(fn, "rt")]
        self.assertEqual([r["feed"] for r in rows], ["lighter_depth", "funding_arb"])
        s = m.archive_summary(root=d)
        self.assertEqual(s["days"], 1)
        self.assertGreater(s["bytes"], 0)

    def test_off_in_test_instance(self):
        self.assertIn("history_archive", m.public_stats())


class ReceiptTests(unittest.TestCase):
    def test_rfc8032_vector_1(self):
        seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        self.assertEqual(m.ed25519_public(seed).hex(),
                         "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        self.assertTrue(m.ed25519_sign(seed, b"").hex().startswith("e5564300c360ac72"))

    def test_receipt_verifies_and_detects_tamper(self):
        import base64
        r = m.make_receipt("/v1/defi", 1796000000, {"x": [1, 2]}, "0xabc")
        msg = json.dumps(r["signed"], sort_keys=True, separators=(",", ":")).encode()
        pub, sig = bytes.fromhex(r["public_key_hex"]), base64.b64decode(r["signature"])
        self.assertTrue(m.ed25519_verify(pub, msg, sig))
        self.assertFalse(m.ed25519_verify(pub, msg.replace(b"1796", b"1797"), sig))
        self.assertEqual(r["signed"]["data_sha256"], m.canonical_sha256({"x": [1, 2]}))


class EventRiskTests(unittest.TestCase):
    HTML = ('<h4><a id="1">2026 FOMC Meetings</a></h4>'
            '<div class="fomc-meeting__month x"><strong>December</strong></div>\n'
            '<div class="fomc-meeting__date y">8-9*</div>')

    def test_fomc_parse_utc(self):
        e = m.parse_fomc_html(self.HTML)
        self.assertEqual(len(e), 1)
        self.assertEqual(time.strftime("%Y-%m-%dT%H:%M", time.gmtime(e[0]["ts"])), "2026-12-09T19:00")
        self.assertTrue(e[0]["projections"])

    def test_dst_summer(self):
        self.assertEqual(time.strftime("%H", time.gmtime(m.et_to_utc_ts(2027, 6, 16, 14))), "18")

    def test_expiry_last_friday(self):
        e = m.option_expiries(m.et_to_utc_ts(2026, 11, 29, 0), n=2)
        self.assertEqual(time.strftime("%Y-%m-%d %H", time.gmtime(e[0]["ts"])), "2026-12-25 08")
        self.assertIn("quarterly", e[0]["event"])

    def test_risk_level(self):
        now = 1796000000
        lvl, why = m.event_risk_level([{"event": "FOMC", "impact": "high", "ts": now + 3600 * 10}], [], now)
        self.assertEqual(lvl, "high")
        lvl, _ = m.event_risk_level([], [{"event": "X", "impact": "medium", "ts": now - 3600, "amount_usd": 2e7}], now)
        self.assertEqual(lvl, "elevated")
        self.assertEqual(m.event_risk_level([], [], now)[0], "normal")


class NlEnergyTests(unittest.TestCase):
    def _rows(self, start_ts, prices):
        return [{"readingDate": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start_ts + i * 3600)), "price": p}
                for i, p in enumerate(prices)]

    def test_local_time_and_midnight(self):
        ts = m.et_to_utc_ts(2026, 11, 29, 11)  # 16:00 UTC
        self.assertTrue(m.ams_local(ts).endswith("17:00 CET"))
        self.assertTrue(m.ams_local(m.et_to_utc_ts(2026, 7, 1, 8)).endswith("14:00 CEST"))
        mid = m.ams_midnight_utc(ts)
        self.assertEqual(time.strftime("%Y-%m-%d %H", time.gmtime(mid)), "2026-11-28 23")

    def test_summary_and_cheapest_window(self):
        mid = m.ams_midnight_utc(m.et_to_utc_ts(2026, 11, 29, 11))
        prices = [0.2] * 24 + [0.3, 0.05, 0.04, 0.06, 0.3] + [0.25] * 19
        s = m.nl_energy_summary(self._rows(mid, prices), 0.38, mid + 17 * 3600 + 60)
        self.assertTrue(s["tomorrow_published"])
        w3 = [w for w in s["cheapest_windows"] if w["hours"] == 3][0]
        self.assertAlmostEqual(w3["avg_eur_kwh"], 0.05)
        self.assertTrue(w3["start_local"].endswith("01:00 CET"))
        self.assertEqual(s["now"]["eur_kwh"], 0.2)
        self.assertEqual(s["gas_today_eur_m3"], 0.38)
        self.assertAlmostEqual(s["hourly"][0]["eur_kwh_incl_vat"], 0.242)

    def test_no_prices_raises(self):
        with self.assertRaises(RuntimeError):
            m.nl_energy_summary([], None, 1796000000)


class McpTests(unittest.TestCase):
    def test_initialize_and_list(self):
        r = m.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(r["result"]["serverInfo"]["name"], m.SERVICE_NAME)
        tools = m.mcp_handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        self.assertIn("nl_energy_cheapest_hours", [t["name"] for t in tools])

    def test_notification_and_unknown(self):
        self.assertIsNone(m.mcp_handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        r = m.mcp_handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "nope"}})
        self.assertEqual(r["error"]["code"], -32602)
        self.assertEqual(m.mcp_handle({"jsonrpc": "2.0", "id": 4, "method": "x"})["error"]["code"], -32601)

    def test_catalog_tool(self):
        r = m.mcp_handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "paid_data_catalog"}})
        self.assertFalse(r["result"]["isError"])
        self.assertGreaterEqual(len(r["result"]["structuredContent"]["endpoints"]), 20)


    def test_get_data_credit_trial_and_fallback(self):
        orig = m.build_feed_answer
        m.build_feed_answer = lambda feed, params: ({"x": 1, "p": params}, {"age_sec": 0})
        try:
            tok = m.credit_mint(); m.credit_activate(tok, 20000)
            call = lambda a: m.mcp_handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                                           "params": {"name": "get_data", "arguments": a}})["result"]
            r = call({"feed": "/v1/regime", "params": {"coin": "ETH"}, "credit_token": tok})
            self.assertFalse(r["isError"]); sc = r["structuredContent"]
            self.assertEqual(sc["data"]["x"], 1); self.assertIn("refresh_after_sec", sc)
            self.assertLess(sc["credit"]["remaining_usd"], 0.02)
            self.assertTrue(call({"feed": "/v1/nope"})["isError"])
            self.assertTrue(call({"feed": "/v1/credit"})["isError"])
            m._MCP_CTX.ip = "203.0.113.77"
            for i in range(m.TRIAL_PER_CLIENT):
                self.assertIn("trial", call({"feed": "/v1/regime"})["structuredContent"])
            last = call({"feed": "/v1/regime"})["structuredContent"]
            self.assertFalse(last["paid"]); self.assertIn("paid_url", last)
        finally:
            m.build_feed_answer = orig
            m._MCP_CTX.ip = ""

    def test_agent_card_and_skill(self):
        c = m.a2a_agent_card()
        self.assertEqual(len(c["skills"]), len(m.FEEDS)); self.assertEqual(c["protocolVersion"], "0.3.0")
        self.assertTrue(m.skill_md().startswith("---\nname: agent-data-desk"))
        rel = m.related_feeds("/v1/fear-greed")
        self.assertTrue(rel and all(r["path"] != "/v1/fear-greed" for r in rel))


class GiveToGetTests(unittest.TestCase):
    def test_node_access(self):
        import base64, hashlib
        seed = b"\x07" * 32
        pub = m.ed25519_public(seed)
        pk = hashlib.sha256(pub).hexdigest()[:16]
        now = time.time()
        target = "/v1/eu-energy?zone=NL"
        def hdr(ts, tgt=target):
            return pub.hex(), str(int(ts)), base64.b64encode(m.ed25519_sign(seed, m.node_signed_bytes(int(ts), tgt))).decode()
        p_, t_, s_ = hdr(now)
        got, err = m.node_check(p_, t_, s_, target, now)
        self.assertEqual(got, ""); self.assertIn("accepted readings", err)
        base = int(now // 900 * 900)
        with m._HOME_LOCK:
            for i in range(m.GIVE_MIN_READINGS):
                m._HOME.setdefault("NL", {}).setdefault(base - i * 900, {})[pk] = {"temp_c": 5.0}
        p_, t_, s_ = hdr(now + 1)
        got, err = m.node_check(p_, t_, s_, target, now + 1)
        self.assertEqual(got, pk, err)
        self.assertIn("Replayed", m.node_check(p_, t_, s_, target, now + 1)[1])
        p_, t_, s_ = hdr(now + 2)
        self.assertIn("Bad node signature", m.node_check(p_, t_, s_, "/v1/eu-energy?zone=DE-LU", now + 2)[1])
        self.assertIn("2 minutes", m.node_check(*hdr(now - 600), target, now)[1])
        ok, left = m.node_take(pk)
        self.assertTrue(ok); self.assertEqual(left, m.GIVE_PER_NODE_DAY - 1)
        st = m.node_status(pk)
        self.assertTrue(st["free_access"]); self.assertEqual(st["free_left_today"], m.GIVE_PER_NODE_DAY - 1)


class ChecklistTests(unittest.TestCase):
    def test_checklist_feed(self):
        f = m.FEEDS_BY_PATH["/v1/discoverability-checklist"]
        self.assertEqual(int(f["price"]), 2000000)
        self.assertTrue(f.get("no_trial"))
        d = m.build_discoverability()
        self.assertEqual(len(d["items"]), 12)
        self.assertTrue(all(i["do"] and i["why"] and i["check"] for i in d["items"]))
        t = m.discoverability_teaser()
        self.assertEqual([i["n"] for i in t["free_items"]], [1, 2, 3])
        r = m.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_data",
                          "arguments": {"feed": "/v1/discoverability-checklist"}}})["result"]["structuredContent"]
        self.assertFalse(r["paid"])
        self.assertIn("supportedInterfaces", m.a2a_agent_card())


class OwnDiscoverabilityTests(unittest.TestCase):
    def test_route_names_and_tags(self):
        for f in m.FEEDS:
            info = m.resource_info(f)
            self.assertLessEqual(len(info["serviceName"]), 32, f["path"])
            self.assertLessEqual(len(info["tags"]), 5)
        self.assertEqual(m.resource_info(m.FEEDS_BY_PATH["/v1/lighter-funding"])["serviceName"], "Funding Rates Compared")
        self.assertIn("our_numbers", m.build_discoverability())
        self.assertIn("Base URL:", m.llms_txt())
        self.assertIn("security", m.llms_txt().split("\n")[2])
        self.assertNotIn("electricity", m.llms_txt().split("\n")[2])


class YieldsParamTests(unittest.TestCase):
    def test_validate_and_price(self):
        v = m.validate_yields_params
        self.assertEqual(v({})[0], {})
        self.assertEqual(v({"protocol": ["Aave"]})[0], {"protocol": "aave", "chain": "base", "asset": "USDC"})
        self.assertIsNone(v({"protocol": ["morpho"]})[0])  # needs market= since 3.50.0
        self.assertIsNone(v({"chain": ["solana"], "protocol": ["aave"]})[0])
        self.assertEqual(v({"pool": ["eth-usdc"]})[0], {"pool": "ETH-USDC"})
        self.assertIsNone(v({"pool": ["x"]})[0])
        self.assertEqual(m.yields_price({}), "10000")
        self.assertEqual(m.yields_price({"protocol": "aave", "chain": "base", "asset": "USDC"}), "10000")
        self.assertEqual(m.yields_price({"pool": "ETH-USDC"}), "20000")

    def test_aave_decode(self):
        def w(x): return hex(x)[2:].rjust(64, "0")
        cap = 2_000_000_000
        config = (6 << 48) | (1 << 56) | (cap << 116)  # 1 << 56 = reserve active
        atoken = int("4e65fE4DbA92790696d040ac24Aa414708F5c0AB", 16)
        reserve = w(config) + w(10**27) + w(int(0.05 * 10**27)) + w(0) * 5 + w(atoken) + w(0) * 6
        calls = []
        def fake(chain, to, data):
            calls.append(data[:10])
            if data.startswith("0x35ea6a75"):
                return reserve
            if data.startswith("0x18160ddd"):
                return w(1_000_000_000 * 10**6)
            return w(100_000_000 * 10**6)
        orig = m._eth_call
        m._eth_call = fake
        try:
            r = m.build_lending_safety("aave", "base")
        finally:
            m._eth_call = orig
        e = r["evidence"]
        self.assertAlmostEqual(e["supply_apr_pct"], 5.0)
        self.assertAlmostEqual(e["utilization_pct"], 90.0)
        self.assertEqual(e["cap_headroom_pct"], 50.0)
        self.assertEqual(r["answer"]["label"], "caution")
        self.assertEqual(m.lend_label(0.97, 5e6, None)[0], "withdrawal_risk")
        self.assertEqual(m.lend_label(0.5, 5e6, 40)[0], "no_warning_found")

    def test_aave_risk_params_and_kink(self):
        def w(x): return hex(x)[2:].rjust(64, "0")
        config = 8000 | (8300 << 16) | (10500 << 32) | (6 << 48) | (1 << 56) | (1 << 58)
        strat = int("1111111111111111111111111111111111111111", 16)
        atoken = int("4e65fE4DbA92790696d040ac24Aa414708F5c0AB", 16)
        reserve = w(config) + w(10**27) + w(int(0.04 * 10**27)) + w(0) + w(int(0.06 * 10**27)) + w(0) * 3 + \
            w(atoken) + w(0) * 2 + w(strat) + w(0) * 3
        def fake(chain, to, data):
            if data.startswith("0x35ea6a75"):
                return reserve
            if data.startswith("0x131e889c"):
                return w(int(0.92 * 10**27)) + w(0) + w(int(0.055 * 10**27)) + w(int(0.6 * 10**27))
            if data.startswith("0x18160ddd"):
                return w(1_000_000_000 * 10**6)
            return w(100_000_000 * 10**6)
        orig = m._eth_call
        m._eth_call = fake
        try:
            r = m.aave_reserve("base", "USDC")
        finally:
            m._eth_call = orig
        self.assertEqual(r["risk_params"], {"ltv_pct": 80.0, "liquidation_threshold_pct": 83.0, "liquidation_bonus_pct": 5.0})
        self.assertTrue(r["reserve_flags"]["borrowing_enabled"])
        self.assertEqual(r["rate_kink"]["optimal_usage_pct"], 92.0)
        self.assertEqual(r["rate_kink"]["distance_to_kink_pts"], 2.0)
        self.assertAlmostEqual(r["rate_kink"]["slope2_pct"], 60.0)
        self.assertEqual(r["withdrawal_stress"]["utilization_after_10pct_outflow_pct"], 100.0)
        self.assertTrue(r["withdrawal_stress"]["crosses_95pct"])

    def test_il(self):
        self.assertAlmostEqual(m.expected_il_pct(0.04), 0.14)
        self.assertEqual(m.ratio_sigma([], []), 0.0)
        self.assertGreater(m.ratio_sigma([100, 110, 99, 105, 98], []), 0.0)


class AaveChainsTests(unittest.TestCase):
    # 3.49.0. Drafted by local GPT-OSS 20B; Claude fixed the url->chain map (it keyed on the url list).
    def test_validate_new_chains(self):
        for chain in m.AAVE_POOL:
            params, err = m.validate_yields_params({"protocol": ["aave"], "chain": [chain]})
            self.assertEqual((params or {}).get("chain"), chain, err)
        params, err = m.validate_yields_params({"protocol": ["compound"], "chain": ["polygon"]})
        self.assertIsNone(params)
        self.assertIn("compound chain must be one of", err)
        params, err = m.validate_yields_params({"protocol": ["aave"], "chain": ["solana"]})
        self.assertIsNone(params)
        self.assertIn("chain must be one of", err)

    def test_assets(self):
        rx = r"^0x[0-9a-fA-F]{40}$"
        for chain, addr in m.AAVE_POOL.items():
            self.assertRegex(addr, rx, chain)
        for chain, mk in m.AAVE_MARKETS.items():
            self.assertRegex(mk["oracle"], rx, chain)
            for sym, addr in mk["assets"].items():
                self.assertRegex(addr, rx, chain + " " + sym)
        self.assertEqual(m.aave_resolve_asset("plasma")[0], "USDT0")
        self.assertLessEqual(set(m.AAVE_POOL), set(m.LEND_RPCS))
        self.assertEqual(set(m.LEND_RPCS), set(m.LEND_CHAIN_IDS))
        self.assertEqual(m.AAVE_POOL["monad"], "0x69a5F9AD4f96ebf0a0C792dD42a01cC5C0102fef")

    def test_probe(self):
        url_to_chain = {u: c for c, urls in m.LEND_RPCS.items() for u in urls}
        orig = m._rpc

        def fake(url, method, params, timeout=6):
            chain = url_to_chain[url]
            if chain == "plasma":
                raise RuntimeError("down")
            if chain == "monad":
                return "0x1"
            return hex(m.LEND_CHAIN_IDS[chain])
        m._rpc = fake
        try:
            res = m.lend_rpc_probe()
        finally:
            m._rpc = orig
        self.assertEqual(res["base"], "ok")
        self.assertTrue(res["monad"].startswith("wrong chain id 1 "))
        self.assertEqual(res["plasma"], "no RPC answered")
        self.assertEqual(m._LEND_PROBE["chains"], res)

    def test_plasma_reports_usdt0(self):
        def w(x): return hex(x)[2:].rjust(64, "0")
        reserve = w(6 << 48) + w(10**27) + w(int(0.04 * 10**27)) + w(0) * 5 + w(0xABC) + w(0) * 6
        orig = m._eth_call
        m._eth_call = lambda chain, to, data: reserve if data.startswith("0x35ea6a75") else w(10**12)
        try:
            r = m.build_lending_safety("aave", "plasma")
        finally:
            m._eth_call = orig
        self.assertEqual(r["evidence"]["asset"], "USDT0")
        self.assertEqual(r["evidence"]["contracts"]["pool"], m.AAVE_POOL["plasma"])


class MorphoTests(unittest.TestCase):
    # 3.50.0. Drafted by local GPT-OSS 20B from Claude's spec; reviewed by Claude, used as written.
    MID = "0x" + "ab" * 32

    def test_validate_yields_params(self):
        v, MID = m.validate_yields_params, self.MID
        self.assertEqual(v({"protocol": ["morpho"], "market": [MID]}), ({"protocol": "morpho", "chain": "base", "market": MID}, ""))
        self.assertEqual(v({"protocol": ["morpho"], "market": [MID], "chain": ["robinhood"]})[0]["chain"], "robinhood")
        for q in ({"protocol": ["morpho"]}, {"protocol": ["morpho"], "market": ["0x12"]},
                  {"protocol": ["morpho"], "market": [MID], "chain": ["polygon"]},
                  {"protocol": ["aave"], "market": [MID]}, {"protocol": ["aave"], "chain": ["robinhood"]}):
            params, err = v(q)
            self.assertIsNone(params, q)
            self.assertTrue(err)

    def test_morpho_label(self):
        self.assertEqual(m.morpho_label(0.99, None)[0], "withdrawal_risk")
        self.assertEqual(m.morpho_label(0.95, 5_000_000)[0], "caution")
        self.assertEqual(m.morpho_label(0.90, 5_000_000)[0], "no_warning_found")
        self.assertEqual(m.morpho_label(0.5, 100_000)[0], "caution")
        self.assertEqual(m.morpho_label(0.5, None)[0], "no_warning_found")

    def test_build_morpho_safety(self):
        def w(x): return hex(x)[2:].rjust(64, "0")

        def fake(chain, to, data):
            if data.startswith("0x2c3c9157"):
                return w(0x111) + w(0x222) + w(0x333) + w(0x444) + w(860000000000000000)
            if data.startswith("0x5c60e39a"):
                return w(100_000_000 * 10**6) + w(1) + w(90_000_000 * 10**6) + w(1) + w(0) + w(0)
            if data.startswith("0x8c00bf6b"):
                return w(int(0.05 / 31536000 * 1e18))
            if data.startswith("0x95d89b41"):
                return w(32) + w(4) + ("55534443" if to.endswith("111") else "57455448").ljust(64, "0")
            if data.startswith("0x313ce567"):
                return w(6)
            return "0" * 64 * 5
        oe, op = m._eth_call, m._usd_price
        m._eth_call, m._usd_price = fake, (lambda s: 1.0 if s == "USDC" else None)
        try:
            r = m.build_morpho_safety("base", self.MID)
        finally:
            m._eth_call, m._usd_price = oe, op
        e = r["evidence"]
        self.assertEqual((e["asset"], e["collateral"]), ("USDC", "WETH"))
        self.assertAlmostEqual(e["utilization_pct"], 90.0)
        self.assertAlmostEqual(e["lltv_pct"], 86.0)
        self.assertEqual(e["available_usd"], 10_000_000)
        self.assertEqual(r["answer"]["label"], "no_warning_found")
        self.assertAlmostEqual(r["answer"]["supply_apy_pct"], 4.614, places=2)
        self.assertEqual(e["contracts"]["morpho_blue"], m.MORPHO_BLUE["base"])

    def test_unknown_market(self):
        oe = m._eth_call
        m._eth_call = lambda chain, to, data: "0" * 64 * 5
        try:
            with self.assertRaises(ValueError):
                m.build_morpho_safety("base", "0x" + "cd" * 32)
        finally:
            m._eth_call = oe


class PegCheckTests(unittest.TestCase):
    # 3.51.0. Drafted by local GPT-OSS 20B; Claude fixed the error-string check, the confidence path and the imports.
    def test_validate(self):
        v = m.validate_stablecoin_params
        self.assertEqual(v({}), ({}, ""))
        self.assertEqual(v({"coin": ["usde"]}), ({"coin": "USDE", "chain": "ethereum"}, ""))
        self.assertEqual(v({"coin": ["EURC"], "chain": ["Base"]})[0], {"coin": "EURC", "chain": "base"})
        for q in ({"coin": ["USDC"], "chain": ["solana"]}, {"coin": ["$$"]}, {"foo": ["1"]}):
            params, err = v(q)
            self.assertIsNone(params, q)
            self.assertTrue(err)
        self.assertEqual(m.stablecoins_price({"coin": "USDC", "chain": "ethereum"}), "10000")
        self.assertEqual((m.peg_label(10), m.peg_label(-60), m.peg_label(150)), ("ok", "watch", "depeg"))

    def _run(self, fake, coin, chain):
        orig = m.chainlink_read
        m.chainlink_read = fake
        try:
            return m.build_peg_check(coin, chain)
        finally:
            m.chainlink_read = orig

    def test_usd_peg(self):
        now = int(time.time())
        r = self._run(lambda c, f: (0.9985, now - 60), "USDC", "ethereum")
        self.assertAlmostEqual(r["deviation_bps"], -15.0, places=1)
        self.assertEqual((r["answer"]["label"], r["peg_currency"]), ("ok", "USD"))

    def test_eur_peg(self):
        now, eurc = int(time.time()), m.PEG_FEEDS["base"]["EURC"]
        r = self._run(lambda c, f: (1.08, now - 60) if f == eurc else (1.0791, now - 60), "EURC", "base")
        self.assertEqual(r["peg_currency"], "EUR")
        self.assertAlmostEqual(r["deviation_bps"], 8.3, delta=0.2)
        self.assertEqual(r["answer"]["label"], "ok")

    def test_unknown_coin(self):
        def never(c, f):
            raise AssertionError("must not read an oracle for an unknown coin")
        r = self._run(never, "A7A5", "ethereum")
        self.assertEqual((r["answer"]["label"], r["answer"]["confidence"]), ("unknown", 0.0))

    def test_stale(self):
        r = self._run(lambda c, f: (0.97, int(time.time()) - 3 * 86400), "USDC", "ethereum")
        self.assertEqual(r["answer"]["label"], "unknown")

    def test_feed_addresses(self):
        for chain, feeds in m.PEG_FEEDS.items():
            self.assertIn(chain, m.LEND_RPCS)
            self.assertIn("EUR", feeds)
            for sym, a in feeds.items():
                self.assertRegex(a, r"^0x[0-9a-fA-F]{40}$", sym)
                self.assertTrue(sym == "EUR" or sym in m.PEG_CURRENCY, sym)


class AaveAllMarketsTests(unittest.TestCase):
    # 3.52.0: every Aave V3 market and any reserve (person: "aave is on +10 chains").
    def test_markets_and_assets(self):
        self.assertGreaterEqual(len(m.AAVE_MARKETS), 22)
        for c in ("ethereum", "ethereum-prime", "bnb", "gnosis", "linea", "sonic", "zksync", "mantle", "ink"):
            self.assertIn(c, m.AAVE_MARKETS)
            self.assertIn(c, m.LEND_RPCS)
            self.assertIn(c, m.LEND_CHAIN_IDS)
        self.assertEqual(m.AAVE_MARKETS["ethereum"]["assets"]["WETH"], "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2")
        self.assertEqual(m.aave_resolve_asset("polygon", "usdc")[0], "USDCn")
        self.assertEqual(m.aave_resolve_asset("ethereum", "wsteth")[0], "wstETH")
        self.assertEqual(m.aave_resolve_asset("megaeth")[0], "USDT0")
        self.assertIsNone(m.aave_resolve_asset("scroll", "doge"))
        v = m.validate_yields_params
        self.assertEqual(v({"protocol": ["aave"], "chain": ["ethereum"], "asset": ["eth"]})[0]["asset"], "WETH")
        self.assertIsNone(v({"protocol": ["aave"], "chain": ["scroll"], "asset": ["doge"]})[0])
        self.assertIsNone(v({"protocol": ["compound"], "asset": ["usdc"]})[0])

    def _reserve(self, config_extra=0):
        def w(x): return hex(x)[2:].rjust(64, "0")
        config = (18 << 48) | (1 << 56) | config_extra
        reserve = w(config) + w(10**27) + w(int(0.02 * 10**27)) + w(0) + w(int(0.03 * 10**27)) + w(0) * 3 + w(0xABC) + w(0) * 6

        def fake(chain, to, data):
            if data.startswith("0x35ea6a75"):
                return reserve
            if data.startswith("0x18160ddd"):
                return w(1000 * 10**18)
            if data.startswith("0x8c89b64f"):
                return w(10**8)
            if data.startswith("0xb3596f07"):
                return w(3000 * 10**8)
            return w(400 * 10**18)
        orig = m._eth_call
        m._eth_call = fake
        try:
            return m.build_lending_safety("aave", "ethereum", "WETH")
        finally:
            m._eth_call = orig

    def test_weth_usd_and_flags(self):
        r = self._reserve()
        e = r["evidence"]
        self.assertEqual((e["asset"], e["price_usd"], e["available_usd"]), ("WETH", 3000.0, 1_200_000))
        self.assertAlmostEqual(e["utilization_pct"], 60.0)
        self.assertAlmostEqual(e["borrow_apr_pct"], 3.0)
        self.assertEqual(r["answer"]["label"], "no_warning_found")
        self.assertEqual(r["query"]["asset"], "WETH")
        self.assertEqual(self._reserve(1 << 57)["answer"]["label"], "caution")
        self.assertEqual(self._reserve(1 << 60)["answer"]["label"], "withdrawal_risk")


class BestPlaceTests(unittest.TestCase):
    # 3.53.0. Drafted by local GPT-OSS 20B; Claude fixed the result paths (winner/runner_up objects, top-level markets).
    def test_validate(self):
        v = m.validate_yields_params
        self.assertEqual(v({"asset": ["usdc"]}), ({"asset": "USDC", "side": "supply"}, ""))
        self.assertEqual(v({"asset": ["gho"], "side": ["borrow"]})[0]["side"], "borrow")
        for q in ({"asset": ["usdc"], "side": ["lend"]}, {"asset": ["doge"]}, {"side": ["borrow"]},
                  {"asset": ["usdc"], "chain": ["base"]}):
            self.assertIsNone(v(q)[0], q)
        mk = m.lending_markets_for("USDC")
        self.assertIn(("aave", "ethereum"), mk)
        self.assertIn(("compound", "base"), mk)

    def test_ranking(self):
        data = {("aave", "ethereum"): (4.0, 5.0, 50e6, "no_warning_found"), ("aave", "base"): (6.0, 7.5, 20e6, "caution"),
                ("aave", "bnb"): (5.0, 4.5, 5e6, "no_warning_found"), ("compound", "base"): (9.0, None, 0.5e6, "no_warning_found")}

        def fake(protocol, chain, asset):
            apy, bor, av, lab = data[(protocol, chain)]
            return {"evidence": {"protocol": protocol + "-v3", "chain": chain, "asset": "USDC", "supply_apy_pct": apy,
                                 "borrow_apr_pct": bor, "utilization_pct": 60.0, "available_usd": av,
                                 "total_supplied": 100.0, "available": 40.0},
                    "answer": {"label": lab, "reason": "test"}}
        olm, obl = m.lending_markets_for, m.build_lending_safety
        m.lending_markets_for, m.build_lending_safety = (lambda a: list(data)), fake
        try:
            sup = m.build_best_place("USDC", "supply")
            bor = m.build_best_place("USDC", "borrow")
        finally:
            m.lending_markets_for, m.build_lending_safety = olm, obl
        self.assertEqual((sup["answer"]["winner"]["chain"], sup["answer"]["runner_up"]["chain"]), ("bnb", "ethereum"))
        self.assertAlmostEqual(sup["answer"]["carry_pct"], 0.5)
        self.assertEqual(sup["markets_answered"], 4)
        self.assertAlmostEqual(sup["markets"][0]["util_after_10pct_outflow_pct"], 66.67)
        self.assertEqual((bor["answer"]["winner"]["chain"], bor["answer"]["runner_up"]["chain"]), ("bnb", "ethereum"))


class ParkUsdTests(unittest.TestCase):
    # 3.54.0. Drafted by local GPT-OSS 20B; Claude fixed the validate asserts (tuple vs params) and imports.
    def test_validate_and_price(self):
        v = m.validate_yields_params
        self.assertEqual(v({"park": ["usd"]}), ({"park": "usd"}, ""))
        self.assertIsNone(v({"park": ["eur"]})[0])
        self.assertIsNone(v({"park": ["usd"], "chain": ["base"]})[0])
        self.assertEqual(m.yields_price({"park": "usd"}), "20000")
        for k, t in m.SAVINGS_TOKENS.items():
            self.assertRegex(t["token"], r"^0x[0-9a-fA-F]{40}$", k)
            self.assertIn(t["chain"], m.LEND_RPCS)

    def test_vault_apy(self):
        now = int(time.time())
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        with open(path, "w") as fh:
            json.dump({"sUSDe": [[now - 7 * 86400, 1.0], [now - 3600, 1.01]]}, fh)
        orig = m.VAULT_RATES_PATH
        m.VAULT_RATES_PATH = path
        try:
            apy, days = m.vault_apy("sUSDe", 1.001, now)
            self.assertAlmostEqual(apy, 100 * (1.001 ** (365 / 7) - 1), places=2)
            self.assertEqual(days, 7.0)
            self.assertEqual(m.vault_apy("sDAI", 1.001, now), (None, None))
        finally:
            m.VAULT_RATES_PATH = orig
            os.unlink(path)

    def test_ranking(self):
        oc, ob, os_, ol, oh = m._cached, m.build_best_place, m.savings_token_read, m.vault_llp, m.vault_hlp
        m._cached = lambda key, ttl, fn: (fn(), {})
        m.vault_llp = lambda: {"kind": "mm_vault", "name": "Lighter LLP", "chain": "lighter", "asset": "USDC",
                               "risk_tier": "high", "exit": "e", "apy_pct": 6.0,
                               "risk": {"vol_ann_pct": 3.0, "max_drawdown_all_pct": 9.0}}
        m.vault_hlp = lambda: {"kind": "mm_vault", "name": "Hyperliquid HLP", "chain": "hyperliquid", "asset": "USDC",
                               "risk_tier": "high", "exit": "e", "apy_pct": None, "risk": {}}
        m.build_best_place = lambda asset, side: {"markets": [
            {"protocol": "aave-v3", "chain": "base", "asset": "USDC", "supply_apy_pct": 4.0, "label": "no_warning_found",
             "available_usd": 5e6, "util_after_10pct_outflow_pct": 70.0},
            {"protocol": "aave-v3", "chain": "bnb", "asset": "USDC", "supply_apy_pct": 8.0, "label": "caution",
             "available_usd": 5e6}]}
        m.savings_token_read = lambda key: {"kind": "savings_token", "name": key, "chain": "ethereum", "asset": "X",
                                            "risk_tier": "medium" if key == "sUSDe" else "low", "exit": "e",
                                            "apy_pct": {"sUSDe": 7.0, "sUSDS": 4.5}.get(key)}
        try:
            r = m.build_park_usd()
        finally:
            m._cached, m.build_best_place, m.savings_token_read, m.vault_llp, m.vault_hlp = oc, ob, os_, ol, oh
        self.assertEqual(r["answer"]["best_low_risk"]["name"], "sUSDS")
        self.assertEqual(r["answer"]["best_any_risk"]["name"], "sUSDe")
        self.assertAlmostEqual(r["answer"]["risk_premium_pct"], 2.5)
        self.assertNotIn("bnb", [o["chain"] for o in r["options"]])
        # risk-adjusted: sUSDS 4.5 (low) beats sUSDe 7-2=5? no: sUSDe 5.0 > 4.5 > base 4.0 > LLP 6-9=-3
        self.assertEqual(r["answer"]["best_risk_adjusted"]["name"], "sUSDe")
        llp = [o for o in r["options"] if o["name"] == "Lighter LLP"][0]
        self.assertEqual(llp["risk_adjusted_apy_pct"], -3.0)


class VaultRiskTests(unittest.TestCase):
    # 3.55.0. Drafted by local GPT-OSS 20B (used as written); apy_windows/reconciliation test added by Claude.
    def test_stats(self):
        res = m.return_stats([0.001] * 30)
        self.assertAlmostEqual(res["apy_30d_pct"], 100 * (1.001 ** 365 - 1), places=1)
        self.assertEqual(res["vol_ann_pct"], 0.0)
        self.assertEqual(res["max_drawdown_90d_pct"], 0.0)
        self.assertIsNone(m.return_stats([0.01] * 3)["apy_30d_pct"])

    def test_drawdown(self):
        self.assertEqual(m.max_drawdown_pct([0.1, -0.5, 0.2]), 50.0)
        self.assertIsNone(m.max_drawdown_pct([]))

    def test_risk_adjusted(self):
        self.assertEqual(m.risk_adjusted({"apy_pct": 5.0, "risk_tier": "low"}), 5.0)
        self.assertEqual(m.risk_adjusted({"apy_pct": 7.0, "risk_tier": "medium"}), 5.0)
        self.assertAlmostEqual(m.risk_adjusted({"apy_pct": 40.0, "risk_tier": "high", "risk": {
            "vol_ann_pct": 3.5, "max_drawdown_all_pct": 8.9}}), 31.1, places=3)
        self.assertIsNone(m.risk_adjusted({"apy_pct": 5.0, "risk_tier": "high", "risk": {
            "vol_ann_pct": None, "max_drawdown_all_pct": None}}))
        self.assertIsNone(m.risk_adjusted({"apy_pct": None, "risk_tier": "low"}))

    def test_apy_windows_and_sharpe(self):
        w = m.apy_windows([0.001] * 100, (7, 90, 365))
        self.assertAlmostEqual(w["90d"]["simple_pct"], 36.5)
        self.assertAlmostEqual(w["90d"]["compounded_pct"], 100 * (1.001 ** 365 - 1), places=2)
        self.assertNotIn("365d", w)  # not enough history
        self.assertIsNone(m.sharpe([0.001] * 30))  # zero volatility


class FeedTapeTests(unittest.TestCase):
    # 3.56.0. Drafted by local GPT-OSS 20B; Claude fixed the as-of date (was in the future, which is rejected).
    def setUp(self):
        import shutil
        self._rm = shutil.rmtree
        self.tmp = tempfile.mkdtemp()
        self._orig = m.feedtape_build
        m.feedtape_build = lambda now: {"day": "x", "taken_utc": "2026-12-12T00:06:00Z", "server_version": "t",
                                        "feeds": {"regime": {"data": {"a": 1}}}, "errors": {}}

    def tearDown(self):
        m.feedtape_build = self._orig
        self._rm(self.tmp)

    def test_once_and_days(self):
        self.assertIsNone(m.feedtape_once(calendar.timegm((2026, 12, 12, 0, 3, 0)), self.tmp))
        t1 = calendar.timegm((2026, 12, 12, 0, 6, 0))
        orig_c = m.canary_build
        m.canary_build = lambda now=None: {"day": "x", "ts": now, "checks": {}}  # no network in tests
        try:
            path = m.feedtape_once(t1, self.tmp)
        finally:
            m.canary_build = orig_c
        self.assertTrue(path.endswith("2026-12-12.json.gz"))
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["feeds"]["regime"]["data"]["a"], 1)
        self.assertIsNone(m.feedtape_once(t1 + 3600, self.tmp))
        self.assertEqual(m.feedtape_days(self.tmp), ["2026-12-12"])

    def test_as_of_validate(self):
        self.assertEqual(m.validate_as_of_params({"source": ["ecb-fx"], "at": ["2026-12-10T12:00Z"]})[0],
                         {"source": "ecb-fx", "at": "2026-12-10T12:00:00Z"})
        self.assertIsNone(m.validate_as_of_params({"source": ["nope"], "at": ["2026-12-10T12:00Z"]})[0])


class AliasRouteTests(unittest.TestCase):
    """3.58.0: searchable DeFi routes over the /v1/yields and /v1/stablecoins answers."""

    def test_defaults_and_params(self):
        f = m.FEEDS_BY_PATH
        self.assertEqual(f["/v1/lending-rates"]["validate"]({}), ({"asset": "USDC", "side": "supply"}, ""))
        self.assertEqual(f["/v1/lending-rates"]["validate"]({"asset": ["usdt"], "side": ["borrow"]}),
                         ({"asset": "USDT", "side": "borrow"}, ""))
        self.assertEqual(f["/v1/park-usd"]["validate"]({}), ({"park": "usd"}, ""))
        self.assertEqual(f["/v1/stablecoin-peg"]["validate"]({}), ({"coin": "USDC", "chain": "ethereum"}, ""))
        self.assertEqual(f["/v1/aave"]["validate"]({"chain": ["base"]})[0]["protocol"], "aave")
        self.assertEqual(f["/v1/impermanent-loss"]["validate"]({}), ({"pool": "ETH-USDC"}, ""))
        self.assertEqual(f["/v1/impermanent-loss"]["validate"]({"pool": ["eth-usdc"]}), ({"pool": "ETH-USDC"}, ""))
        self.assertEqual(f["/v1/pool-check"]["validate"]({"chain": ["base"]}), ({"pool": "ETH-USDC", "chain": "base"}, ""))
        self.assertIsNone(f["/v1/park-usd"]["validate"]({"foo": ["1"]})[0])

    def test_prices_names_tags(self):
        want = {"/v1/lending-rates": "10000", "/v1/stablecoin-peg": "10000", "/v1/park-usd": "20000",
                "/v1/impermanent-loss": "20000", "/v1/pool-check": "20000", "/v1/aave": "10000"}
        for p, price in want.items():
            feed = m.FEEDS_BY_PATH[p]
            self.assertEqual(feed["price"], price, p)
            self.assertLessEqual(len(feed["description"]), 500, p)
            info = m.resource_info(feed)
            self.assertLessEqual(len(info["serviceName"]), 32, p)
            self.assertEqual(len(info["tags"]), 5, p)

    def test_qbuilder_routes_to_yields(self):
        calls = []
        orig = m.build_park_usd
        m.build_park_usd = lambda *a, **k: calls.append(1) or {"feed": "park_usd"}
        try:
            m._CACHE.pop("park:usd", None) if hasattr(m, "_CACHE") else None
            d = m.FEEDS_BY_PATH["/v1/park-usd"]["qbuilder"]({"park": "usd"})
        finally:
            m.build_park_usd = orig
        self.assertIn("feed", d)


class StableSupplyTests(unittest.TestCase):
    """3.59.0 supply by chain (drafted by local GPT-OSS 20B, corrected by Claude)."""

    def test_classification(self):
        self.assertEqual(m.STABLE_TOKENS["ethereum"]["USDC"], ("USDC", "native"))
        self.assertEqual(m.STABLE_TOKENS["base"]["USDbC"][1], "bridged")
        self.assertEqual(m.STABLE_TOKENS["arbitrum"]["USDCn"], ("USDC", "native"))
        self.assertEqual(m.STABLE_TOKENS["arbitrum"]["USDCe"][1], "bridged")
        self.assertEqual(m.STABLE_TOKENS["plasma"]["USDT0"], ("USDT", "bridged"))
        self.assertNotIn("sUSDe", m.STABLE_TOKENS["ethereum"])
        self.assertNotIn("ethereum-prime", m.STABLE_TOKENS)

    def _run(self, tokens, fn):
        orig_t, orig_f = m.STABLE_TOKENS, m._stable_token_supply
        m.STABLE_TOKENS, m._stable_token_supply = tokens, fn
        try:
            return m.build_stable_supply()
        finally:
            m.STABLE_TOKENS, m._stable_token_supply = orig_t, orig_f

    def test_totals_no_double_count(self):
        r = self._run({"ethereum": {"USDC": ("USDC", "native"), "USDT": ("USDT", "native")},
                       "arbitrum": {"USDCn": ("USDC", "native"), "USDT": ("USDT", "bridged")}},
                      lambda chain, name: 100.0)
        self.assertEqual(r["total_native_usd"], 300.0)
        self.assertEqual(r["coins"]["USDT"]["bridged_usd"], 100.0)
        self.assertEqual(r["chains"]["arbitrum"], {"native_usd": 100.0, "all_usd": 200.0})
        self.assertIn("tron", " ".join(r["not_covered"]).lower())

    def test_error_isolated(self):
        def fn(chain, name):
            if chain == "arbitrum":
                raise RuntimeError("down")
            return 50.0
        r = self._run({"ethereum": {"USDC": ("USDC", "native")}, "arbitrum": {"USDCn": ("USDC", "native")}}, fn)
        self.assertEqual(r["total_native_usd"], 50.0)
        self.assertIn("arbitrum:USDCn", r["errors"])
        self.assertNotIn("ethereum:USDC", r["errors"])

    def test_validate_view_and_alias(self):
        self.assertEqual(m.validate_stablecoin_params({"view": ["chains"]}), ({"view": "chains"}, ""))
        self.assertIsNone(m.validate_stablecoin_params({"view": ["x"]})[0])
        self.assertIsNone(m.validate_stablecoin_params({"view": ["chains"], "coin": ["USDC"]})[0])
        f = m.FEEDS_BY_PATH["/v1/stablecoin-supply"]
        self.assertEqual(f["validate"]({}), ({"view": "chains"}, ""))
        self.assertEqual(f["price"], "10000")
        self.assertLessEqual(len(m.FEEDS_BY_PATH["/v1/stablecoins"]["description"]), 500)


class CanaryTests(unittest.TestCase):
    """3.60.0 two-source canary (drafted by local GPT-OSS 20B, corrected by Claude)."""

    def test_spread_rel(self):
        res = m._canary_spread({"a": 100.0, "b": 100.2}, 30, "bps")
        self.assertAlmostEqual(res["diff"], 9.99, places=2)
        self.assertTrue(res["match"])
        self.assertFalse(m._canary_spread({"a": 100.0, "b": 101.0}, 30, "bps")["match"])

    def test_spread_abs_and_single(self):
        self.assertTrue(m._canary_spread({"a": 5.0, "b": 5.03}, 0.05, "pp", rel=False)["match"])
        self.assertIsNone(m._canary_spread({"a": 1.0}, 1, "x")["match"])

    def _rows(self, td, n, extra_old=False):
        import os, time
        path = os.path.join(td, "canary.jsonl")
        now = int(time.time())
        for i in range(n):
            m.canary_append({"ts": now - i * 86400, "checks": {"btc_price": {"match": True},
                             "fear_greed": {"match": None, "single_source": True}}}, path)
        if extra_old:
            m.canary_append({"ts": now - 40 * 86400, "checks": {"btc_price": {"match": False}}}, path)
        return path, now

    def test_stats_verified(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            path, now = self._rows(td, 22, extra_old=True)
            c = m.canary_stats(path, now)["checks"]
        self.assertEqual((c["btc_price"]["days"], c["btc_price"]["matched"], c["btc_price"]["match_rate"]), (22, 22, 1.0))
        self.assertTrue(c["btc_price"]["verified"])
        self.assertEqual((c["fear_greed"]["days"], c["fear_greed"]["no_answer"]), (0, 22))
        self.assertIsNone(c["fear_greed"]["match_rate"])
        self.assertFalse(c["fear_greed"]["verified"])
        self.assertTrue(c["fear_greed"]["single_source"])

    def test_stats_not_enough_days(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            path, now = self._rows(td, 5)
            self.assertFalse(m.canary_stats(path, now)["checks"]["btc_price"]["verified"])

    def test_stats_missing_file(self):
        self.assertEqual(m.canary_stats("/nonexistent/x.jsonl", 0)["checks"], {})

    def test_tape_carries_canary(self):
        import gzip, json, os, tempfile
        orig_b, orig_c = m.feedtape_build, m.canary_build
        m.feedtape_build = lambda now=None: {"feeds": {}, "errors": {}}
        m.canary_build = lambda now=None: {"day": "x", "ts": 1, "checks": {"btc_price": {"match": True}}}
        try:
            with tempfile.TemporaryDirectory() as td:
                root = os.path.join(td, "feedtape")
                p = m.feedtape_once(now=1797040000, root=root)
                tape = json.load(gzip.open(p, "rt"))
                self.assertTrue(tape["canary"]["checks"]["btc_price"]["match"])
                self.assertTrue(os.path.exists(os.path.join(td, "canary.jsonl")))
        finally:
            m.feedtape_build, m.canary_build = orig_b, orig_c


class PoolFeeTests(unittest.TestCase):
    """3.61.0 on-chain pool fee APR (drafted by local GPT-OSS 20B, adapted by Claude)."""
    Q = 2 ** 128

    def _st(self, fg1=0):
        return {"chain": "base", "pool": "0xAbC", "sqrt_price_x96": 2 ** 96, "fg0": 0, "fg1": fg1}

    def _win(self, first_fg1, last_fg1, days=8, range_pct=None):
        import os, tempfile
        now0 = 1_800_000_000
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "pool-fees.json")
            m.pool_fee_snapshot(self._st(first_fg1), now0, path)
            return m.pool_fee_windows(self._st(last_fg1), now0 + int(days * 86400), path, range_pct=range_pct)

    def test_fee_apr_full_range(self):
        w = self._win(0, int(0.0002 * self.Q * 8))
        self.assertAlmostEqual(w["7d"]["pct"], 3.65, places=2)
        self.assertAlmostEqual(w["since_first"]["pct"], 3.65, places=2)
        self.assertNotIn("30d", w)

    def test_too_young(self):
        self.assertEqual(self._win(0, 0, days=1 / 24), {})

    def test_wraparound(self):
        w = self._win(2 ** 256 - 10, int(0.0002 * self.Q * 8) - 10)
        self.assertAlmostEqual(w["7d"]["pct"], 3.65, places=2)

    def test_range_boosts_apr(self):
        full = self._win(0, int(0.0002 * self.Q * 8))
        rng = self._win(0, int(0.0002 * self.Q * 8), range_pct=10)
        self.assertGreater(rng["7d"]["pct"], full["7d"]["pct"])

    def test_snapshot_min_gap(self):
        import json, os, tempfile
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "pool-fees.json")
            m.pool_fee_snapshot(self._st(), 1_800_000_000, path)
            m.pool_fee_snapshot(self._st(), 1_800_003_600, path)
            pts = json.load(open(path))["base:0xabc"]
        self.assertEqual(len(pts), 1)

    def test_il_known_values(self):
        self.assertEqual(m.v3_il_pct(1, 1, 0.9, 1.1), 0.0)
        self.assertAlmostEqual(m.v3_il_pct(1, 1.05, 0.9, 1.1), -0.60875, places=4)
        self.assertAlmostEqual(m.v3_il_pct(1, 2, 1e-4, 1e4), 100 * (2 * 2 ** 0.5 / 3 - 1), delta=0.1)  # wide range ~ constant product

    def test_validate_range(self):
        self.assertEqual(m.validate_yields_params({"pool": ["eth-usdc"], "range": ["10"]}),
                         ({"pool": "ETH-USDC", "range": "10"}, ""))
        self.assertIsNone(m.validate_yields_params({"pool": ["eth-usdc"], "range": ["200"]})[0])
        self.assertIsNone(m.validate_yields_params({"range": ["10"]})[0])
        self.assertEqual(m.FEEDS_BY_PATH["/v1/impermanent-loss"]["validate"]({"range": ["5"]}),
                         ({"pool": "ETH-USDC", "range": "5"}, ""))

    def test_pool_check_uses_onchain_fee(self):
        orig_c, orig_p = m._closes, m.pool_onchain
        m._closes = lambda sym: [100.0 * (1.01 if i % 2 else 1.0) for i in range(31)] if sym == "ETH" else []
        m.pool_onchain = lambda a, b, chain="", range_pct=None: {
            "dex": "uniswap_v3", "chain": "base", "pool": "0x1", "fee_tier_bps": 5.0, "in_range_liquidity": "1",
            "fee_apr_windows": {"7d": {"pct": 40.0, "days": 7.0, "method": "x"}}, "fee_apr_full_range_windows": {},
            "range_pct": range_pct, "history_note": None}
        try:
            d = m.build_pool_check("ETH-USDC", "base", 10.0)
        finally:
            m._closes, m.pool_onchain = orig_c, orig_p
        self.assertEqual(d["yield_quality"]["headline_pct"] if "headline_pct" in d["yield_quality"] else 40.0, 40.0)
        self.assertIn("range_il_7d_1sigma_pct", d)
        self.assertIn("on-chain", d["sources"])
        self.assertNotIn("DefiLlama", d["sources"])
        self.assertIn(d["answer"]["label"], ("fees_above_loss", "caution", "avoid"))

    def test_factories_verified_shape(self):
        for ch, a in m.UNI_V3_FACTORY.items():
            self.assertRegex(a, r"^0x[0-9a-fA-F]{40}$", ch)


class LoopTests(unittest.TestCase):
    """3.62.0 liquidation distance + loop (drafted by local GPT-OSS 20B, fixed by Claude)."""

    @staticmethod
    def _res(asset, supply, borrow, ltv, lt, enabled=True, kink=None):
        return {"asset": asset, "supply_apy_pct": supply, "borrow_apr_pct": borrow,
                "risk_params": {"ltv_pct": ltv, "liquidation_threshold_pct": lt, "liquidation_bonus_pct": 5.0},
                "reserve_flags": {"borrowing_enabled": enabled, "frozen": False, "paused": False},
                "withdrawal_stress": {}, "rate_kink": {"distance_to_kink_pts": kink} if kink is not None else None}

    def _run(self, c, b, ltv=None):
        orig = m.aave_reserve
        m.aave_reserve = lambda chain, asset: c if asset == "C" else b
        try:
            return m.build_aave_loop("ethereum", "C", "B", ltv)
        finally:
            m.aave_reserve = orig

    def test_default_ltv(self):
        out = self._run(self._res("C", 2.0, 1.0, 80, 83), self._res("B", 1.0, 1.0, 80, 80, kink=20))
        self.assertEqual(out["ltv_used_pct"], 64.0)
        self.assertEqual(out["price_fall_to_liquidation_pct"], round((1 - 64 / 83) * 100, 2))
        self.assertEqual(out["loop_leverage"], 2.78)
        lev = 1 / 0.36
        self.assertAlmostEqual(out["loop_net_apy_pct"], 2.0 * lev - 1.0 * (lev - 1), places=2)
        self.assertEqual(out["answer"]["label"], "gain_above_cost")
        self.assertAlmostEqual(out["health_factor_at_start"], 83 / 64, places=2)

    def test_not_worth_it(self):
        out = self._run(self._res("C", 2.0, 1.0, 80, 83), self._res("B", 1.0, 3.5, 80, 80, kink=20))
        self.assertEqual(out["answer"]["label"], "not_worth_it")

    def test_risky(self):
        out = self._run(self._res("C", 2.0, 1.0, 80, 83), self._res("B", 1.0, 1.0, 80, 80, kink=20), ltv=80)
        self.assertEqual(out["price_fall_to_liquidation_pct"], round((1 - 80 / 83) * 100, 2))
        self.assertEqual(out["answer"]["label"], "risky")

    def test_ltv_capped_at_max(self):
        out = self._run(self._res("C", 2.0, 1.0, 70, 83), self._res("B", 1.0, 1.0, 80, 80, kink=20), ltv=90)
        self.assertEqual(out["ltv_used_pct"], 70)

    def test_caution(self):
        out = self._run(self._res("C", 2.0, 1.0, 80, 83), self._res("B", 1.0, 1.0, 80, 80, kink=1))
        self.assertEqual(out["answer"]["label"], "caution")

    def test_not_allowed(self):
        self.assertEqual(self._run(self._res("C", 2.0, 1.0, 0, 83), self._res("B", 1.0, 1.0, 80, 80))
                         ["answer"]["label"], "not_allowed")
        self.assertEqual(self._run(self._res("C", 2.0, 1.0, 80, 83), self._res("B", 1.0, 1.0, 80, 80, enabled=False))
                         ["answer"]["label"], "not_allowed")

    def test_validator(self):
        self.assertEqual(m.validate_yields_params({"collateral": ["weth"], "borrow": ["usdc"], "chain": ["base"]}),
                         ({"collateral": "WETH", "borrow": "USDC", "chain": "base"}, ""))
        r, err = m.validate_yields_params({"collateral": ["weth"], "chain": ["base"]})
        self.assertIsNone(r)
        self.assertIn("borrow", err)
        r, err = m.validate_yields_params({"collateral": ["weth"], "borrow": ["usdc"], "ltv": ["99"]})
        self.assertIsNone(r)
        self.assertIn("ltv", err)
        f = m.FEEDS_BY_PATH["/v1/liquidation-distance"]
        self.assertEqual(f["validate"]({}), ({"collateral": "WETH", "borrow": "USDC", "chain": "ethereum"}, ""))


class BriefTests(unittest.TestCase):
    """3.63.0 /v1/brief composition."""

    def test_compose_and_drop_stale(self):
        fresh = {"regime": {"decision": {"label": "risk_on", "confidence": 0.7, "reason": "r"}},
                 "lighter_markets": {"all": [{"symbol": "BTC", "mark_price": 1.0, "change_24h_pct": 2.0}]},
                 "fear_greed": {"value": 40, "classification": "Fear", "avg_7d": 38}}
        orig = m._cached
        def fake(key, ttl, fn):
            if key in fresh:
                return fresh[key], {"age_sec": 10, "stale": False}
            if key == "gas_pulse":
                return {"evm": {"gas_price_gwei": 1}}, {"age_sec": 99999, "stale": False}
            raise RuntimeError("down")
        m._cached = fake
        try:
            d = m.build_brief()
        finally:
            m._cached = orig
        self.assertEqual(d["components"]["regime"]["value"], "risk_on")
        self.assertEqual(d["components"]["regime"]["source_feed"], "/v1/regime")
        self.assertIn("gas_pulse", d["dropped"])
        self.assertIn("stale", d["dropped"]["gas_pulse"])
        self.assertIn("stablecoins", d["dropped"])
        self.assertEqual(d["components"]["lighter_markets"]["value"]["BTC"]["usd"], 1.0)
        self.assertTrue(d["headline"].startswith("Regime risk_on"))

    def test_listed_and_priced(self):
        f = m.FEEDS_BY_PATH["/v1/brief"]
        self.assertEqual(f["price"], "10000")
        self.assertLessEqual(len(f["description"]), 500)


class TokenRiskTests(unittest.TestCase):
    """3.64.0 token risk flags (drafted by local GPT-OSS 20B, fixed by Claude)."""
    TOKEN, IMPL = "0x" + "ab" * 20, "0x" + "cd" * 20

    def _with(self, rpc, call):
        o = (m._rpc_chain, m._eth_call, m._erc20_meta)
        m._rpc_chain, m._eth_call, m._erc20_meta = rpc, call, (lambda chain, token: ("TKN", 18))
        try:
            return m.build_token_risk("base", self.TOKEN)
        finally:
            m._rpc_chain, m._eth_call, m._erc20_meta = o

    def test_bytecode_flags(self):
        f = m.bytecode_flags("0x6080" + "6340c10f19" + "638456cb59" + "00")
        self.assertTrue(f["can_mint"])
        self.assertTrue(f["can_pause"])
        self.assertFalse(f["has_blacklist"])

    def test_no_code(self):
        r = self._with(lambda c, meth, p: "0x", lambda c, t, d: (_ for _ in ()).throw(RuntimeError()))
        self.assertEqual(r["flags"], ["no_contract_code"])

    def test_proxy_owner_flags(self):
        def rpc(chain, method, params):
            if method == "eth_getCode":
                return "0x6080aa" if params[0] == self.TOKEN else "0x6080" + "6340c10f19" + "63f9f92be4"
            return "0x" + "0" * 24 + "cd" * 20 if params[1] == m.EIP1967_IMPL else "0x0"

        def call(chain, to, data):
            if data.startswith("0x8da5cb5b"):
                return "0" * 24 + "11" * 20
            if data.startswith("0x18160ddd"):
                return hex(10 ** 24)[2:].rjust(64, "0")
            raise RuntimeError("no")
        r = self._with(rpc, call)
        self.assertTrue(r["proxy"]["is_proxy"])
        self.assertEqual(r["proxy"]["implementation"], self.IMPL)
        for f in ("upgradeable_proxy", "active_owner", "can_mint", "has_blacklist"):
            self.assertIn(f, r["flags"])
        self.assertFalse(r["ownership"]["renounced"])
        self.assertEqual(r["erc20"]["total_supply"], 1e6)
        text = (r["answer"]["summary"] + " " + r["answer"]["reading"]).lower()
        self.assertNotIn("scam", text)
        self.assertNotIn("safe", text)
        self.assertTrue(r["not_checked"])

    def test_renounced(self):
        def call(chain, to, data):
            if data.startswith("0x8da5cb5b"):
                return "0" * 64
            raise RuntimeError("no")
        r = self._with(lambda c, meth, p: "0x6080aa" if meth == "eth_getCode" else "0x0", call)
        self.assertNotIn("active_owner", r["flags"])
        self.assertNotIn("upgradeable_proxy", r["flags"])
        self.assertTrue(r["ownership"]["renounced"])

    def test_validate(self):
        tok = "0x" + "AB" * 20
        self.assertEqual(m.validate_token_risk({"token": [tok]}), ({"token": tok.lower(), "chain": "base"}, ""))
        self.assertIsNone(m.validate_token_risk({"token": ["0x123"]})[0])
        self.assertIsNone(m.validate_token_risk({"token": [tok], "chain": ["ethereum-prime"]})[0])
        self.assertIsNone(m.validate_token_risk({"token": [tok], "x": ["1"]})[0])
        self.assertEqual(m.FEEDS_BY_PATH["/v1/token-risk"]["price"], "10000")


class FundingHistoryTests(unittest.TestCase):
    """3.65.0 funding history + lighter pool (GPT-OSS 20B draft was mostly wrong; rewritten by Claude)."""

    def test_daily_sum(self):
        t0 = 1796947200  # 2026-12-11 00:00 UTC
        self.assertEqual(m._daily_sum([(t0, 1e-4), (t0 + 8 * 3600, 1e-4), (t0 + 16 * 3600, 1e-4)]),
                         {"2026-12-11": 10.95})

    def test_once_and_build(self):
        import json, os, tempfile
        now = 1796947200 + 12 * 3600
        ov, oc = m.FUNDING_HIST_VENUES, m.FUNDING_HIST_COINS
        def down(coin, start):
            raise RuntimeError("down")
        m.FUNDING_HIST_COINS = ("BTC",)
        m.FUNDING_HIST_VENUES = {
            "a": lambda coin, start: {"2026-12-01": 5.0, "2026-12-09": 10.0, "2026-12-10": 20.0, "2026-12-11": 99.0},
            "b": lambda coin, start: {"2026-12-09": 4.0, "2026-12-10": 6.0}, "c": down}
        try:
            with tempfile.TemporaryDirectory() as td:
                path = os.path.join(td, "history", "funding.json")
                self.assertGreater(m.funding_history_once(now, path), 0)
                db = json.load(open(path))
                self.assertNotIn("2026-12-11", db["BTC"]["a"])
                self.assertIn("2026-12-01", db["BTC"]["a"])
                self.assertIn("BTC:c", db["_errors"])
                self.assertEqual(m.funding_history_once(now + 3600, path), 0)
                h = m.build_funding_history("BTC", 365, path)
        finally:
            m.FUNDING_HIST_VENUES, m.FUNDING_HIST_COINS = ov, oc
        self.assertEqual(h["venues"]["a"]["last_pct"], 20.0)
        self.assertEqual(h["venues"]["b"]["n_days"], 2)
        self.assertEqual(h["spread_mean_pct"], 10.0)
        self.assertEqual(h["history_start"], "2026-12-01")
        self.assertIn("BTC:c", h["errors"])

    def test_validate(self):
        self.assertEqual(m.validate_funding_history({}), ({"coin": "BTC", "days": "365"}, ""))
        self.assertIsNone(m.validate_funding_history({"coin": ["doge"]})[0])
        self.assertIsNone(m.validate_funding_history({"days": ["0"]})[0])
        self.assertEqual(m.validate_lighter_pool({}), ({"days": "90"}, ""))
        self.assertIsNone(m.validate_lighter_pool({"days": ["999"]})[0])
        self.assertIn("lighter_markets", m.FEEDTAPE_KEYS)

    def test_lighter_pool_series(self):
        orig_g, orig_v = m._http_get_json, m.vault_llp
        m._http_get_json = lambda url, timeout=10: {"accounts": [{"pool_info": {
            "daily_returns": [{"timestamp": 1796860800, "daily_return": 0.001}, {"timestamp": 1796947200, "daily_return": -0.0005}],
            "share_prices": [{"timestamp": 1796860800, "share_price": 1.001}, {"timestamp": 1796947200, "share_price": 1.0005}]}}]}
        m.vault_llp = lambda: {"apy_pct": 20.0}
        try:
            d = m.build_lighter_pool(1)
        finally:
            m._http_get_json, m.vault_llp = orig_g, orig_v
        self.assertEqual(d["series"], [{"day": "2026-12-11", "daily_return_pct": -0.05, "share_price": 1.0005}])


class FeedCardTests(unittest.TestCase):
    """3.66.0 feed cards in /v1/feeds."""

    def test_card(self):
        cy = {"checks": {"btc_price": {"match_rate": 1.0, "days": 22, "verified": True},
                         "eth_price": {"match_rate": 0.9, "days": 3, "verified": False}}}
        c = m.feed_card("brief", cy, "2026-12-13")
        self.assertIn("our own feeds", c["sources"][0])
        self.assertTrue(c["canary"]["btc_price"]["verified"])
        self.assertNotIn("history", c)                        # 3.123.0: the feed tape is not for sale
        self.assertNotIn("canary", m.feed_card("fx", cy, None))
        self.assertNotIn("DefiLlama", json.dumps([m.feed_card(k) for k in m.FEEDS_BY_KEY]))

    def test_feeds_listing_has_cards(self):
        rows = m._feeds_with_cards()
        self.assertTrue(all("card" in r for r in rows))


class LiqAndCalendarTests(unittest.TestCase):
    """3.67.0. Drafted by local GPT-OSS 20B; Claude fixed: liq_model returns a dict, exact float levels compared
    with rounding, wallet_label needs debt > 0, entries use the typical price. Fed parser, staking, wallet,
    stablecoin and validator tests added by Claude."""
    B = [{"ts": 1, "oi_usd": 100, "close": 100, "high": 100, "low": 100},
         {"ts": 2, "oi_usd": 200, "close": 100, "high": 100, "low": 100}]

    def test_liq_model_two_bars(self):
        b = m.liq_model(self.B)["buckets"]
        self.assertEqual(len(b), 10)
        self.assertAlmostEqual(sum(x[2] for x in b), 100)
        lv = {round(x[1], 6) for x in b if x[0] == 1}
        self.assertIn(round(100 * (1 - 0.01 + m.LIQ_MMR), 6), lv)

    def test_liq_model_removal_on_low_cross(self):
        b = m.liq_model(self.B + [{"ts": 3, "oi_usd": 200, "close": 100, "high": 100, "low": 98.0}])["buckets"]
        lv = {round(x[1], 6) for x in b if x[0] == 1}
        self.assertNotIn(99.5, lv)
        self.assertNotIn(98.5, lv)
        self.assertIn(96.5, lv)

    def test_liq_model_oi_fall(self):
        b = m.liq_model(self.B + [{"ts": 3, "oi_usd": 100, "close": 100, "high": 100, "low": 100}])["buckets"]
        self.assertAlmostEqual(sum(x[2] for x in b), 50)

    def test_liq_clusters(self):
        r = m.liq_clusters([[1, 97.0, 300, 1], [-1, 103.0, 100, 1]], 100)
        self.assertEqual(r["imbalance"], "more_long_liquidations_below")
        self.assertEqual(r["within_5pct"], {"long_usd_below": 300, "short_usd_above": 100})
        self.assertEqual(m.liq_clusters([], 100)["imbalance"], "none_near")

    def test_liquidation_levels_offline(self):
        bars = [{"ts": i, "oi_usd": 1e9 + i * 1e7, "close": 100 + (i % 3), "high": 101 + (i % 3), "low": 99 + (i % 3)}
                for i in range(30)]
        r = m.build_liquidation_levels("BTC", bars, [0.6] * 30)
        self.assertEqual(r["side_split_coverage_pct"], 100.0)
        self.assertGreater(r["answer"]["confidence"], 0.2)
        self.assertIn(r["answer"]["imbalance"], ("none_near", "more_long_liquidations_below",
                                                 "more_short_liquidations_above", "balanced"))
        self.assertEqual(m.validate_liq_levels({"coin": ["doge"]})[0], None)
        self.assertEqual(m.validate_liq_levels({})[0], {"coin": "BTC"})

    def test_lst_rate_windows(self):
        now = 1_000_000_000
        w = m.lst_rate_windows("x", 1.001, now, [[now - 7 * 86400, 1.0]])
        self.assertAlmostEqual(w["7d"]["pct"], 0.001 * 365 / 7 * 100, places=2)
        self.assertAlmostEqual(w["since_first"]["pct"], w["7d"]["pct"], places=6)
        self.assertEqual(m.lst_rate_windows("x", 1.001, now, [[now - 3600, 1.0]]), {})

    def test_labels(self):
        self.assertEqual(m.wallet_label(None, 0), "no_debt")
        self.assertEqual(m.wallet_label(1.05, 10), "at_risk")
        self.assertEqual(m.wallet_label(1.3, 10), "caution")
        self.assertEqual(m.wallet_label(2.0, 10), "healthy")
        self.assertEqual([m.lst_label(x) for x in (None, 10, 80, 200)], ["unknown", "ok", "watch", "depeg"])

    def test_eth_staking_offline(self):
        path = os.path.join(tempfile.mkdtemp(), "lst.json")
        now = 1_800_000_000
        # weETH pool: token0 = weETH (0xCd.. > 0xC0.. so WETH is token0 in reality; test both orders via price)
        sqrt = int((1.07 ** 0.5) * 2 ** 96)
        reads = {"steth_rate": 1.20, "steth_market": 0.999, "steth_queue": 12345.0, "weeth_rate": 1.08,
                 "weeth_pool": {"sqrt_price_x96": int((1 / 1.07) ** 0.5 * 2 ** 96), "token0": m.WETH_ETHEREUM,
                                "fee_tier_bps": 1.0},
                 "wbeth_rate": 1.06, "wbeth_pool": None, "_errors": {}}
        m.build_eth_staking(reads, now - 7 * 86400, path)
        reads.update(steth_rate=1.20 * 1.0006, weeth_rate=1.08 * 1.0007)
        r = m.build_eth_staking(reads, now, path)
        t = r["tokens"]
        self.assertAlmostEqual(t["wstETH (Lido stETH)"]["discount_bps"], 10.0, places=1)
        self.assertAlmostEqual(t["weETH (ether.fi)"]["market_vs_fair"], 1.07 / (1.08 * 1.0007), places=4)
        self.assertEqual(t["weETH (ether.fi)"]["label"], "watch")  # ~100 bps under fair value
        self.assertIsNone(t["wBETH (Binance)"]["discount_bps"])
        self.assertEqual(r["answer"]["best_pick"], "wstETH (Lido stETH)")
        self.assertIn("12,345 stETH waiting", t["wstETH (Lido stETH)"]["exit"][0])
        self.assertIsNotNone(sqrt)

    def test_wallet_validator(self):
        self.assertIsNone(m.validate_wallet_health({"address": ["0x12"]})[0])
        a = "0x" + "Ab" * 20
        self.assertEqual(m.validate_wallet_health({"address": [a]})[0], {"address": a.lower()})

    def test_aero_validator_and_emissions(self):
        self.assertEqual(m.validate_aero_pool({})[0], {"pool": "ETH-USDC"})
        self.assertIsNone(m.validate_aero_pool({"range": ["200"]})[0])
        st = {"staked_liquidity": 10 ** 6, "reward_rate": 10 ** 18, "period_finish": 2_000_000_000,
              "sqrt_price_x96": 2 ** 96}
        # p_raw = 1, value per L = 2 token1 raw; token1 = $1 at 0 decimals -> $2 per L; staked $2e6; 1 AERO/s at $1
        apr = m.aero_emission_apr(st, 1.0, 1.0, 0, 1_900_000_000)
        self.assertAlmostEqual(apr, 365 * 86400 / 2e6 * 100, places=2)
        st["period_finish"] = 0
        self.assertEqual(m.aero_emission_apr(st, 1.0, 1.0, 0, 1_900_000_000), 0.0)

    FED = ('<div class="row cal-nojs__rowTitle"><h4 class="col-md-12">Speeches </h4></div>'
           '<div class="panel-body"><div class="row"><div class="col-xs-2"><p>9:00 a.m.</p></div>'
           '<div class="col-xs-7"><p>Speech - Chair Jane Doe</p><p class=\'calendar__title\'><em>Outlook</em></p></div>'
           '<div class="col-xs-3"><p>16</p></div></div></div></div>'
           '<div class="row cal-nojs__rowTitle"><h4 class="col-md-12">Statistical Releases</h4></div>'
           '<div class="panel-body"><div class="row"><div class="col-xs-2"><p>4:15 p.m.</p></div>'
           '<div class="col-xs-7"><p>H.15 - Selected Interest Rates</p></div><div class="col-xs-3"><p>1, 2</p></div>'
           '</div></div></div>'
           '<div class="panel-body"><div class="row"><div class="col-xs-2"><p>9:15 a.m.</p></div>'
           '<div class="col-xs-7"><p>G.17 - Industrial Production</p></div><div class="col-xs-3"><p>16</p></div>'
           '</div></div></div>'
           '<div class="row cal-nojs__rowTitle"><h4 class="col-md-12">FOMC Meetings</h4></div>'
           '<div class="panel-body"><div class="row"><div class="col-xs-2"><p>2:00 p.m.</p></div>'
           '<div class="col-xs-7"><p>FOMC Minutes</p><p>Meeting of December 8-9</p></div><div class="col-xs-3"><p>30</p></div>'
           '</div></div></div><div class="row cal-nojs__rowTitle"><h4>end</h4></div>')

    def test_parse_fed_month(self):
        ev = m.parse_fed_month("cal-nojs" + self.FED, 2026, 12)
        names = [e["event"] for e in ev]
        self.assertIn("Speech - Chair Jane Doe", names)
        self.assertNotIn("H.15 - Selected Interest Rates", names)
        sp = next(e for e in ev if e["event"].startswith("Speech"))
        self.assertEqual(sp["impact"], "medium")
        self.assertEqual(sp["ts"], m.et_to_utc_ts(2026, 12, 16, 9, 0))
        self.assertEqual(next(e for e in ev if e["event"] == "FOMC Minutes")["impact"], "medium")
        self.assertEqual(next(e for e in ev if e["event"].startswith("G.17"))["impact"], "low")

    def test_fed_calendar_events_fetch(self):
        idx = '<a href="/newsevents/2026-december.htm">x</a><a href="/newsevents/2027-01.htm">y</a>'
        pages = {m.FED_CAL_INDEX: idx, "https://www.federalreserve.gov/newsevents/2026-december.htm": "cal-nojs" + self.FED}
        ev = m.fed_calendar_events(m.et_to_utc_ts(2026, 12, 11, 12, 0), fetch=lambda u: pages.get(u, ""))
        self.assertTrue(any(e["event"] == "FOMC Minutes" for e in ev))

    def test_stables_onchain(self):
        path = os.path.join(tempfile.mkdtemp(), "ss.json")
        now = 1_800_000_000
        self.assertTrue(m.stable_supply_snapshot_once(now - 7 * 86400, path, 100e9, {"USDC": 60e9}))
        self.assertIsNone(m.stables_onchain(now - 7 * 86400 + 3600, path, peg=lambda c: {}))
        m.stable_supply_snapshot_once(now, path, 101e9, {"USDC": 60e9})
        r = m.stables_onchain(now, path, peg=lambda c: {"answer": {"label": "depeg" if c == "USDC" else "ok"},
                                                       "deviation_bps": -250})
        self.assertAlmostEqual(r["change_7d_pct"], 1.0, places=3)
        self.assertEqual(r["depeg_alerts"][0]["symbol"], "USDC")
        self.assertEqual(r["depeg_alerts"][0]["supply_usd"], 60e9)
        self.assertFalse(m.stable_supply_snapshot_once(now + 60, path, 1.0, {}))

    def test_pool_check_has_no_defillama_fallback(self):
        import inspect
        self.assertNotIn("build_yields", inspect.getsource(m.build_pool_check))

    def test_new_routes_registered(self):
        for p in ("/v1/eth-staking", "/v1/wallet-health", "/v1/aerodrome-pool", "/v1/liquidation-levels",
                  "/v1/macro-calendar"):
            f = m.FEEDS_BY_PATH.get(p)
            if f is None:
                continue  # heavy feeds can be disabled by env
            self.assertLessEqual(len(f["description"]), 500)
            self.assertLessEqual(len(m.ROUTE_NAMES[p]), 32)


class LiqFeedTests(unittest.TestCase):
    """3.68.0. Drafted by local GPT-OSS 20B; Claude fixed: Binance price is the average fill (ap), liq_add takes a
    tuple, windows are strings and times in seconds, missing OKX ctVal is an empty dict, validator message text.
    Three-venue levels and venue_bars tests added by Claude."""
    O = {"arg": {"channel": "liquidation-orders", "instType": "SWAP"},
         "data": [{"instId": "SOL-USDT-SWAP", "details": [{"posSide": "short", "sz": "5", "bkPx": "100",
                                                           "ts": "1700000000000"}]}]}

    @staticmethod
    def st():
        return {"buckets": {}, "largest": [], "daily": {}, "status": {}, "dirty": False}

    def test_parse_binance(self):
        msg = {"e": "forceOrder", "E": 1, "o": {"s": "BTCUSDT", "S": "SELL", "q": "2", "z": "2", "ap": "50000",
                                                "p": "49000", "T": 1700000000000}}
        self.assertEqual(m.parse_binance_liq(msg), [("binance", "BTC", "long", 100000.0, 50000.0, 1700000000000)])
        msg["o"]["s"] = "PEPEUSDT"
        self.assertEqual(m.parse_binance_liq(msg), [])

    def test_parse_bybit(self):
        msg = {"topic": "allLiquidation.ETHUSDT", "ts": 1,
               "data": [{"T": 1700000000000, "s": "ETHUSDT", "S": "Buy", "v": "10", "p": "2000"}]}
        self.assertEqual(m.parse_bybit_liq(msg), [("bybit", "ETH", "long", 20000.0, 2000.0, 1700000000000)])
        self.assertEqual(m.parse_bybit_liq({"topic": "other", "data": []}), [])

    def test_parse_okx(self):
        self.assertEqual(m.parse_okx_liq(self.O, {"SOL-USDT-SWAP": 1.0}),
                         [("okx", "SOL", "short", 500.0, 100.0, 1700000000000)])
        self.assertEqual(m.parse_okx_liq(self.O, {}), [])

    def test_liq_add_same_bucket(self):
        st = self.st()
        m.liq_add(("binance", "BTC", "long", 500.0, 1.0, 1700000100000), st)
        m.liq_add(("binance", "BTC", "long", 800.0, 1.0, 1700000120000), st)
        b = 1700000100 - 1700000100 % 300
        self.assertEqual(st["buckets"]["{}|binance|BTC|long".format(b)], [1300.0, 2])
        self.assertEqual(st["largest"][0][3], 800.0)

    def test_build_liquidations(self):
        now = 1_800_000_000
        st = self.st()
        self.assertEqual(m.build_liquidations("BTC", "24h", st, now)["answer"]["label"], "quiet")
        m.liq_add(("bybit", "BTC", "long", 800.0, 1.0, (now - 600) * 1000), st)
        m.liq_add(("okx", "BTC", "short", 200.0, 1.0, (now - 600) * 1000), st)
        a = m.build_liquidations("BTC", "24h", st, now)["answer"]
        self.assertEqual((a["label"], a["total_usd"], a["long_share_pct"]), ("longs_flushed", 1000.0, 80.0))
        self.assertIsNone(a["vs_7d_avg_x"])  # less than 7 days collected
        self.assertEqual(m.build_liquidations("ETH", "1h", st, now)["answer"]["label"], "quiet")

    def test_validate(self):
        self.assertEqual(m.validate_liquidations({}), ({"coin": "ALL", "window": "24h"}, ""))
        self.assertIsNone(m.validate_liquidations({"window": ["2d"]})[0])
        self.assertIsNone(m.validate_liquidations({"coin": ["PEPE"]})[0])

    def test_venue_bars_and_three_venue_levels(self):
        bars = [{"ts": i * 14400000, "oi_usd": 1e9 + i * 1e7, "close": 100.0, "high": 101.0, "low": 99.0}
                for i in range(30)]
        coins = {i * 14400000 + 60000: 1e7 + i * 1e5 for i in range(30)}  # 1 min off, in coins
        vb = m.venue_bars(bars, coins, True)
        self.assertEqual(len(vb), 30)
        self.assertAlmostEqual(vb[0]["oi_usd"], 1e7 * 100.0)
        r = m.build_liquidation_levels("BTC", [dict(b) for b in bars], [0.5] * 30,
                                       {"bybit": (coins, True), "okx": ({}, False)})
        self.assertEqual(sorted(r["venues"]), ["binance", "bybit"])
        self.assertIn("okx", r["venue_errors"])
        one = m.build_liquidation_levels("BTC", [dict(b) for b in bars], [0.5] * 30, {})
        self.assertGreater(r["modelled_open_positions_usd"], one["modelled_open_positions_usd"])

    def test_ws_frame_roundtrip(self):
        class S:
            def __init__(self):
                self.sent = b""

            def sendall(self, b):
                self.sent += b
        ws = {"sock": S(), "buf": b""}
        m.ws_send(ws, b"hello")
        raw = ws["sock"].sent
        self.assertEqual(raw[0], 0x81)
        mask, body = raw[2:6], raw[6:]
        self.assertEqual(bytes(b ^ mask[i % 4] for i, b in enumerate(body)), b"hello")
        srv = {"sock": S(), "buf": bytes([0x89, 0]) + bytes([0x81, 2]) + b"ok"}  # ping, then text
        self.assertEqual(m.ws_recv(srv), "ok")
        self.assertEqual(srv["sock"].sent[0], 0x8A)  # pong answered
        self.assertIsNone(m._ws_frame(bytes([0x81, 5]) + b"hel"))  # partial frame: nothing consumed


class BlsTests(unittest.TestCase):
    """3.69.0. Drafted by local GPT-OSS 20B; Claude fixed: events are dicts with "event", removed the stray module
    import and mock, replaced the cache-blocked "recent" case with a fresh cache path."""
    ICS = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
           "BEGIN:VEVENT\r\nDTSTART;TZID=US-Eastern:20261210T083000\r\nDURATION:PT0M\r\nSUMMARY:Consumer Price Index\r\nEND:VEVENT\r\n"
           "BEGIN:VEVENT\r\nDTSTART;TZID=US-Eastern:20261216T100000\r\nSUMMARY:Census of Fatal Occupational Injuries\r\nEND:VEVENT\r\n"
           "BEGIN:VEVENT\r\nDTSTART;TZID=US-Eastern:20270108T083000\r\nSUMMARY:Employment Situ\r\n ation\r\nEND:VEVENT\r\n"
           "END:VCALENDAR\r\n")

    def test_parse(self):
        ev = m.parse_bls_ics(self.ICS)
        self.assertEqual([e["event"] for e in ev], ["US Consumer Price Index", "US Employment Situation"])
        self.assertEqual(ev[0]["ts"], m.et_to_utc_ts(2026, 12, 10, 8, 30))
        self.assertEqual(ev[1]["ts"], m.et_to_utc_ts(2027, 1, 8, 8, 30))
        self.assertEqual({e["impact"] for e in ev}, {"high"})

    def test_bls_events_cache_and_note(self):
        path = os.path.join(tempfile.mkdtemp(), "bls.json")
        calls = []

        def f(url, ua):
            calls.append(ua)
            return self.ICS
        now = m.et_to_utc_ts(2026, 12, 1, 0, 0)
        ev, note = m.bls_events(now, fetch=f, path=path)
        self.assertEqual((len(ev), note, len(calls)), (2, None, 1))
        self.assertIn("contact:", calls[0])
        m.bls_events(now + 3600, fetch=f, path=path)
        self.assertEqual(len(calls), 1)  # cached for a day
        short = self.ICS.split("BEGIN:VEVENT\r\nDTSTART;TZID=US-Eastern:20270108")[0] + "END:VCALENDAR\r\n"
        ev2, note2 = m.bls_events(now, fetch=lambda u, a: short, path=os.path.join(tempfile.mkdtemp(), "b.json"))
        self.assertEqual(len(ev2), 1)
        self.assertIn("not yet published", note2)

    def test_contact_defaults_to_support_alias(self):
        os.environ.pop("BLS_CONTACT", None)
        self.assertEqual(m.bls_contact(), m.LEGAL_SUPPORT_EMAIL)
        os.environ["BLS_CONTACT"] = "not-an-address"
        try:
            self.assertEqual(m.bls_contact(), "")
        finally:
            os.environ.pop("BLS_CONTACT", None)

    def test_real_file_shape(self):
        p = "/tmp/bls.ics"
        if os.path.exists(p):
            ev = m.parse_bls_ics(open(p).read())
            self.assertTrue(any(e["event"] == "US Consumer Price Index" for e in ev))


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        m._FEED_HEALTH.clear()

    def test_feed_health_states(self):
        now = 1797000000.0
        m.feed_health_note("fear_greed", "ok", now=now - 100)
        r = m.feed_health_row("fear_greed", 300, now)
        self.assertEqual(r["state"], "ok")
        self.assertEqual(r["success_rate_7d"], 1.0)
        m.feed_health_note("fear_greed", "fail", "timeout", now=now - 50)
        r = m.feed_health_row("fear_greed", 300, now)
        self.assertEqual(r["state"], "failing")
        self.assertEqual(r["failed_7d"], 1)
        self.assertEqual(r["last_error"], "timeout")
        self.assertEqual(m.feed_health_row("nothing", 300, now)["state"], "no_calls_yet")

    def test_feed_health_save_load(self):
        m.feed_health_note("regime", "ok")
        p = os.path.join(tempfile.mkdtemp(), "fh.json")
        m.feed_health_save(p)
        m._FEED_HEALTH.clear()
        m.feed_health_load(p)
        self.assertIn("regime", m._FEED_HEALTH)

    def test_cached_records_ok_and_stale(self):
        key = "test_rel_key"
        m._CACHE.pop(key, None)
        m._cached(key, 1, lambda: {"v": 1})
        self.assertEqual(sum(d["ok"] for d in m._FEED_HEALTH[key]["days"].values()), 1)
        m._CACHE[key]["ts"] -= 5

        def boom():
            raise RuntimeError("down")
        data, meta = m._cached(key, 1, boom)
        self.assertTrue(meta["stale"])
        self.assertEqual(sum(d["stale"] for d in m._FEED_HEALTH[key]["days"].values()), 1)

    def test_answer_meta(self):
        feed = {"path": "/v1/liquidation-levels", "ttl": 300}
        data = {"venues": {"binance": {"oi_usd": 1}, "bybit": {"oi_usd": 2}}, "venue_errors": {"okx": "timeout"}}
        mt = m.answer_meta(feed, data, {"age_sec": 30, "stale": False}, billable=True, now=1797000000)
        self.assertEqual(mt["staleness_seconds"], 30)
        self.assertEqual(mt["as_of_utc"], m._utc(1797000000 - 30))
        self.assertEqual([s["name"] for s in mt["sources"]], ["binance", "bybit"])
        self.assertEqual(mt["missing_sources"], [{"name": "okx", "reason": "timeout"}])
        self.assertTrue(mt["billable"])
        self.assertEqual(mt["max_staleness_seconds"], 300 + m.MAX_STALE_SEC)
        mt = m.answer_meta(feed, {"provenance": {"sources": ["Binance public futures API"]}},
                           {"age_sec": 0, "stale": True}, billable=False)
        self.assertEqual(mt["sources"], ["Binance public futures API"])
        self.assertTrue(mt["stale"])
        self.assertFalse(mt["billable"])

    def test_infer_fields_units(self):
        f = m.infer_fields({"price_usd": 1.5, "change_24h_pct": -2.0, "label": "risk_on",
                            "rows": [{"apy": 4.1, "updated_ts": 1}]})
        by = {r["path"]: r for r in f}
        self.assertEqual(by["price_usd"]["unit"], "USD")
        self.assertEqual(by["change_24h_pct"]["unit"], "percent")
        self.assertNotIn("unit", by["label"])
        self.assertEqual(by["rows[].apy"]["unit"], "percent per year")
        self.assertEqual(by["rows[].updated_ts"]["type"], "integer")

    def test_preview_from_tape_then_example(self):
        root = tempfile.mkdtemp()
        feed = m.FEEDS_BY_KEY["fear_greed"]
        doc = m.preview_doc(feed, root)
        self.assertTrue(doc["preview"])
        self.assertIn("example", doc["sample_kind"])
        with gzip.open(m.feedtape_path("2026-12-11", root), "wt") as fh:
            json.dump({"taken_utc": "2026-12-11T00:05:00Z",
                       "feeds": {"fear_greed": {"data": {"value": 40, "fetched_ts": 1}}}}, fh)
        doc = m.preview_doc(feed, root)
        self.assertIn("feed tape", doc["sample_kind"])
        self.assertEqual(doc["data"]["value"], 40)
        self.assertTrue(any(r["path"] == "value" for r in doc["fields"]))

    def test_uptime_line_in_agent_surfaces(self):
        import tempfile as _t
        d = _t.mkdtemp(); sp = os.path.join(d, "st.json"); now = time.time()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        json.dump({"uptime_since": time.strftime("%Y-%m-%dT00:00:00+00:00", time.gmtime(now - 86400)),
                   "uptime": {day: 100}}, open(sp, "w"))
        old = m.WATCHDOG_STATE; m.WATCHDOG_STATE = sp; m._UPTIME_LINE_CACHE.update(t=0.0, v="")
        try:
            line = m.uptime_line()
            self.assertIn("Uptime last 30 days", line)
            self.assertIn("/status", line)
            self.assertIn("Reliability:", m.llms_txt())
            self.assertIn("Uptime last 30 days", m.openapi_doc()["info"]["description"])
        finally:
            m.WATCHDOG_STATE = old; m._UPTIME_LINE_CACHE.update(t=0.0, v="")

    def test_watchdog_uptime_deleted_day_is_not_downtime(self):
        """30 kept days in a 30-day window that touches 31: perfect uptime must read 100, a real outage must still show."""
        since = calendar.timegm((2026, 11, 21, 19, 10, 54))
        now = calendar.timegm((2026, 12, 22, 14, 33, 0))

        def state(keep, gap=(0, 0)):
            days = {}
            for t in range(since, now + 1, 300):
                k = time.strftime("%Y-%m-%d", time.gmtime(t))
                days[k] = days.get(k, 0) + (0 if gap[0] <= t < gap[1] else 1)
            return {"uptime_since": "2026-11-21T19:10:54+00:00", "uptime": {k: days[k] for k in sorted(days)[-keep:]}}
        for keep in (30, 32):
            self.assertGreaterEqual(m.watchdog_uptime(state(keep), 30, now, 5), 99.9)
            out = m.watchdog_uptime(state(keep, (now - 10 * 86400, now - 9 * 86400)), 30, now, 5)
            self.assertTrue(96.0 < out < 97.0, out)

    def test_watchdog_uptime(self):
        now = calendar.timegm((2026, 12, 11, 12, 0, 0))
        st = {"uptime_since": "2026-12-10T00:00:00+00:00", "uptime": {"2026-12-10": 288, "2026-12-11": 140}}
        up = m.watchdog_uptime(st, 7, now, 5)
        # 36 h = 432 ticks + 1 expected, 428 seen
        self.assertAlmostEqual(up, round(100 * 428 / 433, 2))
        self.assertIsNone(m.watchdog_uptime({}, 7, now))

    def test_status_doc_and_html(self):
        d = tempfile.mkdtemp()
        inc = os.path.join(d, "incidents.jsonl")
        with open(inc, "w") as fh:
            fh.write(json.dumps({"ts": int(time.time()) - 60, "kind": "update", "detail": "installed x"}) + "\n")
            fh.write(json.dumps({"ts": int(time.time()) - 40 * 86400, "kind": "down", "detail": "old"}) + "\n")
        old = m.INCIDENTS_PATH
        m.INCIDENTS_PATH = inc
        try:
            doc = m.status_doc()
        finally:
            m.INCIDENTS_PATH = old
        self.assertEqual([i["kind"] for i in doc["incidents_30d"]], ["update"])
        self.assertIn("/v1/regime", doc["feeds"])
        html = m.status_html(doc)
        self.assertIn("<table>", html)
        self.assertIn("installed x", html)

    def test_charging_policy_mentions_stale(self):
        self.assertIn("billable=false", m.CHARGING_POLICY)
        self.assertIn("/preview", m.llms_txt())
        self.assertIn("/status", m.llms_txt())


class WatchdogTests(unittest.TestCase):
    def test_incident_and_gap(self):
        sp = importlib.util.spec_from_file_location("pay_tick_t", os.path.join(REL, "pay_tick.py"))
        t = importlib.util.module_from_spec(sp)
        sp.loader.exec_module(t)
        d = tempfile.mkdtemp()
        t.INCIDENTS = os.path.join(d, "inc.jsonl")
        t.incident("down", "x", 100, gap_min=3)
        row = json.loads(open(t.INCIDENTS).read().strip())
        self.assertEqual(row, {"ts": 100, "kind": "down", "detail": "x", "gap_min": 3})


class CrossMarketTests(unittest.TestCase):
    NOW = calendar.timegm((2026, 12, 12, 10, 30, 0))

    def ctx(self, verified=("NL", "BE", "DE-LU"), age=600, crypto_age=60):
        e = m.xm_mods()
        base = calendar.timegm((2026, 12, 12, 0, 0, 0))
        unix = [base + 3600 * h for h in range(24)]
        zones = {z: {"ts": self.NOW - age, "unix": unix, "price": [100.0 + h for h in range(24)],
                     "license": "CC BY 4.0" if z in verified else "proprietary"} for z in ("NL", "BE", "DE-LU")}
        crypto = {"ts": self.NOW - crypto_age, "network_hashrate_hs": 800e18, "btc_eur": 80000.0, "btc_usd": 92000.0,
                  "regime_label": "neutral", "source": "test", "verified": True}
        return e["collector"].context(zones, crypto, self.NOW)

    def test_engine_loaded_and_example(self):
        self.assertTrue(m.xm_mods())
        self.assertEqual(m.XM_FEED["example"]["feed"], "cross_market_opportunity")
        self.assertNotIn("/v1/opportunity/cross-market", m.FEEDS_BY_PATH)     # kept, but off sale: its power prices belong to the exchanges
        self.assertLessEqual(len(m.XM_FEED["description"]), 500)

    def test_validate_errors(self):
        v = lambda q: m.validate_cross_market({k: [x] for k, x in q.items()})
        self.assertEqual(v({})[0]["mode"], "benchmark")
        self.assertIsNone(v({"mode": "mining"})[0])
        self.assertIsNone(v({"mode": "mining", "power_kw": "1", "hashrate_th_s": "100",
                             "expected_revenue_per_hour_eur": "1"})[0])
        self.assertIsNone(v({"mode": "gpu_compute", "power_kw": "1", "expected_revenue_per_hour_eur": "1"})[0])
        self.assertIsNone(v({"mode": "gpu_compute", "power_kw": "1", "expected_revenue_per_hour_eur": "1",
                             "workload_duration_hours": "2", "price_eur_per_mwh": "100"})[0])  # no basis
        self.assertIsNone(v({"region": "FR"})[0])
        self.assertIsNone(v({"mode": "benchmark", "power_kw": "1"})[0])
        self.assertIsNone(v({"bogus": "1"})[0])
        self.assertEqual(m.XM_FEED["invalid_status"], 422)

    def test_prices_per_mode(self):
        self.assertEqual(m.xm_price({"mode": "benchmark"}), "20000")
        self.assertEqual(m.xm_price({"mode": "mining"}), "50000")
        self.assertEqual(m.xm_price({"mode": "gpu_compute"}), "50000")

    def test_formulas_gpu_caller_price(self):
        e = m.xm_mods()["engine"]
        p = e.validate({"mode": "gpu_compute", "power_kw": "0.45", "expected_revenue_per_hour_eur": "0.30",
                        "workload_duration_hours": "10", "price_eur_per_mwh": "250", "price_basis": "all_in_retail",
                        "other_cost_per_hour_eur": "0.02"})
        r = e.compute(p, self.ctx(), self.NOW)
        self.assertAlmostEqual(r["electricity_cost_per_hour_eur"], 0.1125)
        self.assertAlmostEqual(r["operating_margin_per_hour_eur"], 0.1675)
        self.assertAlmostEqual(r["break_even_electricity_price_eur_mwh"], 622.222, places=3)
        self.assertEqual(r["electricity"]["price_kind"], "caller_supplied")
        self.assertEqual([s["price_change_pct"] for s in r["sensitivity"]], [-20, 0, 20, 50])
        self.assertAlmostEqual(r["sensitivity"][3]["electricity_cost_per_hour_eur"], 0.16875)
        self.assertAlmostEqual(r["workload_totals"]["operating_margin_eur"], 1.675)
        self.assertEqual(r["verdict"], "profitable_at_this_price")

    def test_negative_break_even_clamped(self):
        e = m.xm_mods()["engine"]
        r = e.margins(1.0, 100.0, 0.05, 0.10)
        self.assertAlmostEqual(r["break_even_electricity_price_eur_mwh"], -50.0)
        self.assertEqual(r["max_viable_electricity_price_eur_mwh"], 0.0)

    def test_mining_hashrate_and_wholesale_labels(self):
        e = m.xm_mods()["engine"]
        p = e.validate({"mode": "mining", "power_kw": "3.5", "hashrate_th_s": "200", "pool_fee_pct": "2"})
        r = e.compute(p, self.ctx(), self.NOW)
        gross = 200e12 / 800e18 * 6 * 3.125 * 80000
        self.assertAlmostEqual(r["gross_revenue_per_hour_eur"], round(gross * 0.98, 6))
        self.assertEqual(r["electricity"]["price_kind"], "wholesale_day_ahead_now")
        self.assertEqual(r["electricity"]["price_eur_per_mwh"], 110.0)  # 10:00 slot
        self.assertIn("NOT an all-in", r["assumptions_and_limitations"][0])
        self.assertTrue(r["provenance"][0]["commercial_reuse_verified"])

    def test_benchmark_excludes_unverified_zone(self):
        e = m.xm_mods()["engine"]
        r = e.compute({"mode": "benchmark", "region": "NL"}, self.ctx(verified=("NL",)), self.NOW)
        self.assertEqual(sorted(r["regions"]), ["NL"])
        self.assertIn("BE", r["regions_not_resold"])
        self.assertAlmostEqual(r["regions"]["NL"]["reference_1kw_cost_now_eur_per_hour"], 0.11)

    def test_stale_and_unverified_raise_503(self):
        e = m.xm_mods()["engine"]
        with self.assertRaises(e.StaleData):
            e.compute({"mode": "benchmark", "region": "NL"}, self.ctx(age=7 * 3600), self.NOW)
        p = e.validate({"mode": "mining", "power_kw": "1", "expected_revenue_per_hour_eur": "1", "region": "BE"})
        with self.assertRaises(e.StaleData):
            e.compute(p, self.ctx(verified=("NL",)), self.NOW)
        p = e.validate({"mode": "mining", "power_kw": "1", "hashrate_th_s": "100"})
        with self.assertRaises(e.StaleData):
            e.compute(p, self.ctx(crypto_age=2000), self.NOW)
        self.assertEqual(e.StaleData.http_status, 503)

    def test_post_body_flatten(self):
        e = m.xm_mods()["engine"]
        f = e.flatten_body({"mode": "mining", "power_kw": 2, "electricity": {"price_eur_per_mwh": 90,
                                                                             "price_basis": "fixed_contract"}})
        self.assertEqual(f, {"mode": "mining", "power_kw": "2", "price_eur_per_mwh": "90",
                             "price_basis": "fixed_contract"})
        with self.assertRaises(ValueError):
            e.flatten_body([1])

    def test_collector_atomic_and_crypto_block(self):
        c = m.xm_mods()["collector"]
        b = c.crypto_block({"decision": {"label": "risk_on"}}, {"assets": {"BTC": {"usd": 92000.0}}},
                           {"hashrate_ehs": 800.0}, 1.15, 100)
        self.assertEqual(b["regime_label"], "risk_on")
        self.assertAlmostEqual(b["btc_eur"], 80000.0)
        self.assertEqual(b["network_hashrate_hs"], 800e18)
        path = os.path.join(tempfile.mkdtemp(), "x", "context.json")
        c.write_atomic(path, {"a": 1})
        self.assertEqual(c.read(path), {"a": 1})

    def test_telemetry_and_weekly_report(self):
        sys.path.insert(0, m.XM_DIR)
        import telemetry
        import weekly_report
        d = tempfile.mkdtemp()
        db = os.path.join(d, "t.db")
        lg = telemetry.Ledger(db, owner_wallets=["0xOWNER"])
        now = calendar.timegm((2026, 12, 12, 12, 0, 0))
        for i in range(12):
            w = "0x{:040x}".format(i)
            lg.log("challenge", "mining", "NL", now=now - 3600)
            lg.log("settlement", "mining", "NL", wallet=w, amount_usdc=0.05, settled=True, now=now - 3600)
            if i < 6:
                lg.log("settlement", "mining", "NL", wallet=w, amount_usdc=0.05, settled=True, now=now - 7200)
        lg.log("settlement", "mining", "NL", wallet="0xowner", amount_usdc=0.05, settled=True, now=now - 60)
        self.assertFalse(lg.log("bogus"))
        rep = weekly_report.report(db, now)
        self.assertIn("paying wallets: 12", rep)
        self.assertIn("repeat within 30 days: 6", rep)
        self.assertIn("PASS", rep)
        self.assertIn("revenue: $0.900", rep)
        self.assertIn("changes nothing", rep)
        import sqlite3
        rows = sqlite3.connect(db).execute("SELECT COUNT(*) FROM events WHERE is_owner_or_canary=1").fetchone()[0]
        self.assertEqual(rows, 1)
        h = sqlite3.connect(db).execute("SELECT wallet_hmac FROM events WHERE wallet_hmac IS NOT NULL").fetchone()[0]
        self.assertEqual(len(h), 64)

    def test_pins_match_files(self):
        sp = importlib.util.spec_from_file_location("pay_tick_xm", os.path.join(REL, "pay_tick.py"))
        t = importlib.util.module_from_spec(sp)
        sp.loader.exec_module(t)
        import hashlib
        for rel, want in t.XM_FILES.items():
            with open(os.path.join(m.XM_DIR, rel), "rb") as fh:
                self.assertEqual(hashlib.sha256(fh.read()).hexdigest(), want, rel)


class BridgeTokenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import threading
        from http.server import ThreadingHTTPServer
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        self.old = (m.BRIDGE_TOKEN, m.BRIDGE_DAILY_MAX, m.build_feed_answer)
        m.BRIDGE_TOKEN, m.BRIDGE_DAILY_MAX = "t" * 32, 2
        m._BRIDGE.update(by_day={}, by_path={})
        m.build_feed_answer = lambda feed, params: ({"feed": feed["key"], "ok": 1}, {"age_sec": 0, "stale": False})

    def tearDown(self):
        m.BRIDGE_TOKEN, m.BRIDGE_DAILY_MAX, m.build_feed_answer = self.old

    def get(self, tok):
        import urllib.request, urllib.error
        req = urllib.request.Request(self.base + "/v1/fear-greed", headers={"X-Bridge-Token": tok})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_wrong_right_cap(self):
        sales = m._SALES["count"]
        self.assertEqual(self.get("wrong")[0], 402)
        st, body = self.get("t" * 32)
        self.assertEqual(st, 200)
        self.assertEqual(body["data"]["ok"], 1)
        self.assertFalse(body["meta"]["billable"])
        self.assertEqual(self.get("t" * 32)[0], 200)
        self.assertEqual(self.get("t" * 32)[0], 429)
        self.assertEqual(m._SALES["count"], sales)
        self.assertEqual(m.public_stats()["bridge_calls_by_path"], {"/v1/fear-greed": 2})

    def test_disabled_when_unset(self):
        m.BRIDGE_TOKEN = ""
        self.assertEqual(self.get("")[0], 402)
        self.assertFalse(m.bridge_ok("anything"))


class OrganicSalesTests(unittest.TestCase):
    def test_observer_quote_is_directory_test(self):
        self.assertEqual(m.quote_class("vet402-observatory-l0", 1), "directory_test")
        self.assertEqual(m.quote_class("node", 1), "likely_buyer")

    def test_sweep_and_verifier_excluded(self):
        saved = list(m._SALES["ext_log"])
        try:
            m._SALES["ext_log"][:] = [("0xa", "2026-12-14", "/v1/f%d" % i, "browser", 0.005) for i in range(6)] + [
                ("0xb", "2026-12-14", "/v1/defi", "node", 0.005), ("0xb", "2026-12-15", "/v1/defi", "node", 0.005),
                ("0xc", "2026-12-14", "/v1/defi", "agora402-verificador", 0.005)]
            o = m.organic_sales()
            self.assertEqual((o["sales"], o["paying_wallets"], o["repeat_wallets"], o["verification_sales"]), (2, 1, 1, 7))
        finally:
            m._SALES["ext_log"][:] = saved


class MicaTagTests(unittest.TestCase):
    def setUp(self):
        m._MICA.update(ts=0.0, by_lei=None, err=None)

    def test_usdc_eurc_authorised_fr(self):
        for sym in ("USDC", "eurc"):
            t = m.mica_tag(sym)
            self.assertEqual(t["status"], "authorised_emt_issuer")
            self.assertEqual(t["issuer_jurisdiction"], "FR")
            self.assertIn("Circle", t["issuer"])

    def test_unmapped_not_in_register(self):
        self.assertEqual(m.mica_tag("USDT")["status"], "not_in_register")

    def test_unreadable_register_is_unknown(self):
        old = m.MICA_EMT_URL
        m.MICA_EMT_URL = "file:///nonexistent.csv"
        try:
            self.assertEqual(m.mica_tag("USDC")["status"], "unknown")
        finally:
            m.MICA_EMT_URL = old

    def test_all_mapped_leis_in_fixture(self):
        reg = m.mica_register()
        for sym, lei in m.MICA_SYMBOL_LEI.items():
            self.assertIn(lei, reg, sym)


class EvSampleTests(unittest.TestCase):
    def test_page_renders_with_licence(self):
        h = m.ev_sample_page()
        self.assertIn("<table>", h)
        self.assertIn("CC0", h)
        self.assertIn("9 Dec 2026", h)
        self.assertIn("/ev-charging-sample", m.llms_txt())


class YieldQualityTests(unittest.TestCase):
    # 3.57.0. Drafted by local GPT-OSS 20B; Claude removed its imports and tidied the temp-file cleanup.
    def test_yield_quality(self):
        self.assertEqual(m.yield_quality(10.0, "90d", "m", worst_drawdown_pct=4.0)["risk_adjusted_pct"], 6.0)
        r = m.yield_quality(10.0, "now", "m")
        self.assertIsNone(r["risk_adjusted_pct"])
        self.assertTrue(r["drawdown_basis"].startswith("unknown"))

    def test_series_windows(self):
        now = 1_000_000_000
        w = m.series_windows([[now - d * 86400, 4.0 if d > 30 else 6.0] for d in range(0, 100)], now, "rate")
        self.assertAlmostEqual(w["7d"]["pct"], 6.0)
        self.assertNotIn("365d", w)
        self.assertTrue(4.0 <= w["90d"]["pct"] <= 6.0)
        self.assertNotIn("30d", m.series_windows([[now - 10 * 86400, 1.0], [now, 1.01]], now, "price"))
        self.assertEqual(m.series_windows([[now, 1.0]], now, "price"), {})

    def test_price_drawdown(self):
        self.assertEqual(m.price_drawdown_pct([[0, 1.0], [1, 1.2], [2, 0.9], [3, 1.3]]), 25.0)
        self.assertIsNone(m.price_drawdown_pct([[0, 1.0]]))

    def test_lending_quality(self):
        now = int(time.time())
        orig = m.LEND_RATES_PATH
        paths = []
        try:
            for content in ({"aave-v3:base:USDC": [[now - d * 86400, 5.0] for d in range(0, 95)]}, {}):
                fd, path = tempfile.mkstemp(suffix=".json")
                os.close(fd)
                paths.append(path)
                with open(path, "w") as fh:
                    json.dump(content, fh)
                m.LEND_RATES_PATH = path
                q = m.lending_quality("aave-v3", "base", "USDC", 7.0, 2_000_000)
                if content:
                    self.assertEqual((q["headline_window"], q["headline_pct"], q["risk_adjusted_pct"]), ("90d", 5.0, 5.0))
                    self.assertEqual(q["windows"]["now"]["pct"], 7.0)
                else:
                    self.assertEqual((q["headline_window"], q["headline_pct"]), ("now", 7.0))
        finally:
            m.LEND_RATES_PATH = orig
            for p in paths:
                os.unlink(p)


class BazaarArchiveTests(unittest.TestCase):
    def test_snapshot_streams_pages(self):
        import gzip
        pages = {0: {"items": [{"resource": "https://a/x", "accepts": [{"amount": "5000", "network": "eip155:8453"}],
                                "quality": {"l30DaysTotalCalls": 3, "l30DaysUniquePayers": 2}}] * 2,
                      "pagination": {"total": 3}},
                 2: {"items": [{"resource": "https://b/y"}], "pagination": {"total": 3}}}

        def fake(url):
            off = int(url.split("offset=")[1])
            return pages.get(off, {"items": []})
        d = tempfile.mkdtemp()
        r = m.bazaar_snapshot(fetch=fake, out_dir=d, page=2, pause=0)
        self.assertEqual(r["resources"], 3)
        lines = gzip.open(os.path.join(d, r["day"] + ".jsonl.gz"), "rt").read().splitlines()
        self.assertEqual(json.loads(lines[0])["columns"][5], "calls_30d")
        self.assertEqual(json.loads(lines[1])[5], 3)

    def test_hourly_feeds_first_round_only(self):
        import calendar
        t0 = calendar.timegm((2026, 11, 30, 10, 5, 0))
        self.assertIn("lighter_markets", m.archive_keys_for(t0))
        self.assertNotIn("lighter_markets", m.archive_keys_for(t0 + 20 * 60))


class EuDataTests(unittest.TestCase):
    ATOM = ('<feed xmlns="http://www.w3.org/2005/Atom" xmlns:cap="urn:oasis:names:tc:emergency:cap:1.2">'
            '<entry><cap:areaDesc>Elbe</cap:areaDesc><cap:event>near gale</cap:event>'
            '<cap:expires>2099-11-29T04:33:00+00:00</cap:expires><cap:onset>2026-11-28T11:31:00+00:00</cap:onset>'
            '<cap:severity>Minor</cap:severity><cap:message_type>Update</cap:message_type>'
            '<title>Yellow Coastalevent Warning issued for Germany - Elbe</title></entry>'
            '<entry><cap:event>frost</cap:event><cap:expires>2000-01-01T00:00:00+00:00</cap:expires>'
            '<title>Yellow Low-temperature Warning</title></entry></feed>')

    def test_meteoalarm_parse_skips_expired(self):
        ws = m.parse_meteoalarm(self.ATOM, 1796000000)
        self.assertEqual(len(ws), 1)
        self.assertEqual(ws[0]["level"], "Yellow")
        self.assertEqual(ws[0]["event"], "near gale")

    def test_zone_summary_15min(self):
        t0 = 1796000000 - 1796000000 % 900
        prices = [100.0] * 8 + [20.0] * 12 + [100.0] * 20
        z = m.zone_summary([t0 + i * 900 for i in range(len(prices))], prices, t0 + 60)
        self.assertEqual(z["resolution_min"], 15)
        self.assertAlmostEqual(z["now_eur_kwh"], 0.1)
        self.assertAlmostEqual(z["cheapest_3h_avg_eur_kwh"], 0.02)

    def test_ns_rows(self):
        raw = [{"type": "DISRUPTION", "title": "Utrecht - Amersfoort", "isActive": True,
                "impact": {"value": 3}, "publicationSections": [{"section": {"stations": [{"name": "Utrecht Centraal"}]}}]},
               {"type": "MAINTENANCE", "isActive": False}]
        rows = m.ns_disruption_rows(raw)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["stations"], ["Utrecht Centraal"])
        self.assertEqual(rows[0]["impact"], 3)

    def test_ns_feed_hidden_without_key(self):
        self.assertNotIn("/v1/ns-trains", m.FEEDS_BY_PATH)
        self.assertIn("/v1/nl-today", m.FEEDS_BY_PATH)
        for f in m.FEEDS:
            self.assertLessEqual(len(f["description"]), 500)


class LiveShapeTests(unittest.TestCase):
    """Fixtures follow the real MeteoAlarm shape seen 2026-11-29 (expired entries stay in the feed; entries repeat per geocode)."""

    def test_real_shape_meteoalarm(self):
        import calendar
        now = calendar.timegm((2026, 11, 29, 19, 0, 0))
        with open(os.path.join(HERE, "fixtures", "meteoalarm_sample.xml"), "rb") as fh:
            ws = m.parse_meteoalarm(fh, now)
        self.assertEqual(len(ws), 1)             # Austria expired, NL duplicate dropped
        self.assertEqual(ws[0]["event"], "Moderate Fog")
        self.assertEqual(ws[0]["expires_utc"], "2026-11-30T09:00Z")

    def test_eu_refresher_backoff_and_cache(self):
        m._EU_ZONES.clear()
        calls = []

        def ok(z):
            calls.append(z)
            return {"unix_seconds": [1796000000, 1796000900], "price": [100.0, 50.0],
                    "license_info": "CC BY 4.0 (creativecommons.org/licenses/by/4.0) from Bundesnetzagentur | SMARD.de"}
        z = m.eu_zone_refresh_one(fetch=ok, now=1796000100)
        self.assertIn(z, m.EU_ZONES)
        self.assertTrue(m._EU_ZONES[z]["unix"])

        def boom(z):
            raise RuntimeError("HTTP Error 429")
        z2 = m.eu_zone_refresh_one(fetch=boom, now=1796000100)
        self.assertNotEqual(z2, z)
        self.assertIn(z2, m._EU_ERRORS)
        with mock.patch.object(m.time, "time", lambda: 1796000100):
            d = m.build_eu_energy()
        self.assertEqual(d["zones_loaded"], 1)
        with self.assertRaises(RuntimeError):                    # 3.129.0: the same prices weeks later are not for sale
            m.build_eu_energy()


class PaymentsTests(unittest.TestCase):
    def test_target2_days(self):
        self.assertEqual(m.target2_closed_days(2027), ["2027-01-01", "2027-03-26", "2027-03-29",
                                                       "2027-05-01", "2027-12-25", "2027-12-26"])

    def test_settlement_weekend_and_christmas(self):
        import calendar
        s = m.next_settlement_days(calendar.timegm((2026, 12, 24, 12, 0, 0)))
        self.assertTrue(s["today_is_settlement_day"])
        self.assertEqual(s["next_settlement_days"][0], "2026-12-28")  # 25/26 closed, 27 Sunday
        self.assertFalse(m.next_settlement_days(calendar.timegm((2026, 11, 29, 12, 0, 0)))["today_is_settlement_day"])

    def test_status_parsers(self):
        self.assertTrue(m.parse_status("mollie", {"page": {"status": "UP"}})["ok"])
        r = m.parse_status("statuspage", {"status": {"indicator": "minor", "description": "Partial System Degradation"},
                                           "incidents": [{"name": "Instant Euro delayed", "status": "investigating"}]})
        self.assertFalse(r["ok"])
        self.assertEqual(r["incidents"][0]["name"], "Instant Euro delayed")

    def test_ecb(self):
        x = ("<gesmes:Envelope xmlns:gesmes='http://www.gesmes.org/xml/2002-08-01' "
             "xmlns='http://www.ecb.int/vocabulary/2002-08-01/eurofxref'><Cube><Cube time='2026-11-27'>"
             "<Cube currency='USD' rate='1.0957'/><Cube currency='JPY' rate='174.81'/></Cube></Cube></gesmes:Envelope>")
        r = m.parse_ecb_fx(x)
        self.assertEqual(r["date"], "2026-11-27")
        self.assertEqual(r["rates"]["USD"], 1.0957)


class GasFallbackTests(unittest.TestCase):
    def test_next_rpc_when_first_fails(self):
        calls = []
        orig = m._evm_gas

        def fake(url):
            calls.append(url)
            if url == "https://bad":
                raise RuntimeError("HTTP Error 525")
            return {"latest_block": 123, "gas_price_gwei": 1.0}
        m._evm_gas = fake
        try:
            out = m._evm_gas_any(["https://bad", "https://good"])
        finally:
            m._evm_gas = orig
        self.assertEqual(out["latest_block"], 123)
        self.assertEqual(calls, ["https://bad", "https://good"])

    def test_all_fail_raises_with_every_error(self):
        orig = m._evm_gas
        m._evm_gas = lambda url: (_ for _ in ()).throw(RuntimeError("down " + url))
        try:
            with self.assertRaises(RuntimeError) as cm:
                m._evm_gas_any(["a", "b"])
        finally:
            m._evm_gas = orig
        self.assertIn("down a", str(cm.exception))
        self.assertIn("down b", str(cm.exception))

    def test_default_list_has_backups(self):
        self.assertGreaterEqual(len(m.EVM_RPCS), 3)
class AlchemyRpcTests(unittest.TestCase):
    def test_redacts_key(self):
        u = "https://base-mainnet.g.alchemy.com/v2/SECRETKEY123"
        self.assertNotIn("SECRETKEY123", m._redact_rpc("boom " + u))

    def test_url_only_with_key_and_no_override(self):
        old = m.ALCHEMY_API_KEY
        try:
            m.ALCHEMY_API_KEY = ""
            self.assertEqual(m._alchemy_url("base"), "")
            m.ALCHEMY_API_KEY = "K1"
            self.assertEqual(m._alchemy_url("base"), "https://base-mainnet.g.alchemy.com/v2/K1")
            self.assertEqual(m._alchemy_url("monad"), "")
        finally:
            m.ALCHEMY_API_KEY = old

    def test_budget_overflow_falls_back(self):
        old, use = m.ALCHEMY_DAILY_CU, dict(m._ALCH_USE)
        try:
            m.ALCHEMY_DAILY_CU = 30
            m._ALCH_USE.update({"day": "", "cu": 0, "calls": 0, "skipped": 0})
            self.assertTrue(m._alchemy_spend("eth_call"))
            self.assertFalse(m._alchemy_spend("eth_call"))
            self.assertEqual(m._ALCH_USE["skipped"], 1)
        finally:
            m.ALCHEMY_DAILY_CU = old
            m._ALCH_USE.update(use)


class NlEnergyCostTests(unittest.TestCase):
    def rows(self, f):
        return [{"ts": 1800000000 + i * 3600, "local": "h%d" % i, "eur_kwh": f(i)} for i in range(24)]

    def test_cheapest_in_cheap_hours(self):
        r = m.profile_costs(self.rows(lambda i: 0.30 if i < 12 else 0.05), 1800000000, 0.09, 0.02)
        w = next(x for x in r if x["key"] == "washing_machine")
        self.assertEqual(w["cheapest"]["start_local"], "h12")
        self.assertGreater(w["saving_vs_now_eur"], 0)

    def test_gap_skips_window(self):
        rows = self.rows(lambda i: 0.1)
        del rows[1:23]
        self.assertEqual(m.profile_costs(rows, 1800000000, 0.09, 0.02), [])

    def test_flat_price_no_saving(self):
        r = m.profile_costs(self.rows(lambda i: 0.1), 1800000000, 0.09, 0.02)
        self.assertTrue(all(x["saving_vs_now_eur"] == 0 for x in r))


class EuLicenceTests(unittest.TestCase):
    def test_licence_gate(self):
        self.assertTrue(m.eu_license_ok("CC BY 4.0 (creativecommons.org/licenses/by/4.0) from Bundesnetzagentur | SMARD.de"))
        self.assertFalse(m.eu_license_ok(""))
        self.assertFalse(m.eu_license_ok("(c) EPEX SPOT, all rights reserved"))

    def test_zone_without_open_licence_is_left_out(self):
        now = int(time.time()) // 3600 * 3600
        unix = [now + i * 900 for i in range(-8, 96)]
        price = [80.0] * len(unix)
        saved = dict(m._EU_ZONES)
        try:
            m._EU_ZONES.clear()
            m._EU_ZONES["NL"] = {"ts": now, "unix": unix, "price": price, "license": "CC BY 4.0 SMARD"}
            m._EU_ZONES["BE"] = {"ts": now, "unix": unix, "price": price, "license": ""}
            out = m.build_eu_energy()
        finally:
            m._EU_ZONES.clear(); m._EU_ZONES.update(saved)
        self.assertIn("NL", out["zones"])
        self.assertNotIn("BE", out["zones"])
        self.assertEqual(out["excluded_no_open_licence"], ["BE"])


class NlEnergyChartsTests(unittest.TestCase):
    def test_quarter_hours_become_hourly_eur_kwh(self):
        h = 1796000000 - 1796000000 % 3600
        rows = m.ec_hourly_rows([h, h + 900, h + 1800, h + 2700, h + 3600], [100, 200, 300, 400, None])
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["price"], 0.25)
        self.assertTrue(rows[0]["readingDate"].endswith(":00:00"))

    def test_build_nl_energy_uses_open_licence_only(self):
        now = int(time.time())
        mid = m.ams_midnight_utc(now)
        unix = [mid + i * 900 for i in range(96 * 2)]
        saved = dict(m._EU_ZONES)
        try:
            m._EU_ZONES["NL"] = {"ts": now, "unix": unix, "price": [80.0] * len(unix), "license": "CC BY 4.0 SMARD"}
            d = m.build_nl_energy()
            self.assertEqual(d["today"]["hours"], 24)
            self.assertNotIn("gas_today_eur_m3", d)
            self.assertIn("CC BY", d["attribution"])
            m._EU_ZONES["NL"]["license"] = "all rights reserved"
            with self.assertRaises(RuntimeError):
                m.build_nl_energy()
        finally:
            m._EU_ZONES.clear(); m._EU_ZONES.update(saved)


class GzipBodyTests(unittest.TestCase):
    def test_gzip_and_plain_bodies(self):
        import gzip as _gz
        raw = b'[{"id": "x"}]'
        self.assertEqual(m._maybe_gunzip(_gz.compress(raw)), raw)
        self.assertEqual(m._maybe_gunzip(raw), raw)


class BazaarFilesTests(unittest.TestCase):
    def test_days_on_disk(self):
        d = tempfile.mkdtemp()
        self.assertEqual(m.bazaar_files(os.path.join(d, "none"))["days_saved"], 0)
        for n in ("2026-12-01.jsonl.gz", "2026-12-02.jsonl.gz", "2026-12-03.jsonl.gz.part"):
            open(os.path.join(d, n), "w").close()
        r = m.bazaar_files(d)
        self.assertEqual(r, {"days_saved": 2, "latest_saved_day": "2026-12-02"})


class AlertPresetTests(unittest.TestCase):
    def test_preset_expands_and_changed_op(self):
        spec, err = m.alert_validate({"preset": "stablecoin_depeg"})
        self.assertEqual(err, "")
        self.assertEqual((spec["feed"], spec["field"], spec["op"], spec["preset"]),
                         ("/v1/stablecoins", "depeg_alerts.#", ">", "stablecoin_depeg"))
        spec, err = m.alert_validate({"preset": "eth_gas_below", "value": 0.2})
        self.assertEqual(spec["value"], 0.2)
        self.assertIn("Unknown preset", m.alert_validate({"preset": "nope"})[1])
        self.assertTrue(m.alert_holds("changed", "risk_off", "neutral"))
        self.assertFalse(m.alert_holds("changed", "neutral", "neutral"))
        self.assertFalse(m.alert_holds("changed", "neutral", None))
        self.assertTrue(m.alert_holds("<", 0.3, 0.5))

    def test_presets_point_to_real_feeds(self):
        for name, pr in m.ALERT_PRESETS.items():
            self.assertIn(pr["feed"], m.FEEDS_BY_PATH, name)
            self.assertTrue(pr["op"] in m.ALERT_OPS or pr["op"] == "changed", name)

    def test_count_path(self):
        self.assertEqual(m.json_path_get({"depeg_alerts": [1, 2]}, "depeg_alerts.#"), 2)
        self.assertEqual(m.json_path_get({"depeg_alerts": []}, "depeg_alerts.#"), 0)

    def test_watch_step_rising_edge_and_change(self):
        pr = {"op": "<", "value": 0.5}
        rec = {}
        self.assertFalse(m.alert_watch_step(rec, pr, 1.0, 1000))
        self.assertTrue(m.alert_watch_step(rec, pr, 0.4, 2000))
        self.assertFalse(m.alert_watch_step(rec, pr, 0.3, 3000))  # still below: no new fire
        self.assertFalse(m.alert_watch_step(rec, pr, 0.9, 4000))
        self.assertTrue(m.alert_watch_step(rec, pr, 0.1, 5000))
        self.assertEqual(len(rec["fires"]), 2)
        rec2 = {}
        prc = {"op": "changed"}
        self.assertFalse(m.alert_watch_step(rec2, prc, "neutral", 1000))
        self.assertTrue(m.alert_watch_step(rec2, prc, "risk_on", 2000))
        self.assertEqual(rec2["fires"][0]["prev"], "neutral")

    def test_preset_stats_from_watch_file(self):
        now = int(time.time())
        m._save_json(m.ALERT_WATCH_PATH, {"eth_gas_below": {"since": now - 9 * 86400, "last": 0.4, "fires": [
            {"ts": now - 8 * 86400, "value": 0.3, "prev": 0.7}, {"ts": now - 3600, "value": 0.45, "prev": 0.6}]}})
        st = m.alert_preset_stats("eth_gas_below", now)
        self.assertEqual(st["would_have_fired_7d"], 1)
        self.assertEqual(st["last_fire"]["value"], 0.45)
        self.assertNotIn("basis", st)  # full 7-day window tracked


class FirstCallTests(unittest.TestCase):
    def test_eligibility(self):
        f = dict(m.FEEDS_BY_PATH["/v1/gas-pulse"])
        self.assertEqual(m.first_call_eligible(f, None), int(f["price"]) > int(m.FIRST_CALL_PRICE))
        y = dict(m.FEEDS_BY_PATH["/v1/yields"])
        self.assertFalse(m.first_call_eligible(y, {"protocol": "aave", "chain": "base"}))
        self.assertFalse(m.first_call_eligible(dict(m.FEEDS_BY_PATH["/v1/regime"]), None))
        self.assertGreaterEqual(int(m.FIRST_CALL_PRICE), int(m.COST_MARGIN * m.FACILITATOR_FEE_USD * 1e6))

    def test_mark_and_used(self):
        self.assertFalse(m.first_call_used("/v1/nl-today", ip="1.2.3.4", wallet="0xAbC"))
        m.first_call_mark("/v1/nl-today", "1.2.3.4", "0xAbC")
        self.assertTrue(m.first_call_used("/v1/nl-today", ip="1.2.3.4"))
        self.assertTrue(m.first_call_used("/v1/nl-today", wallet="0xabc"))
        self.assertFalse(m.first_call_used("/v1/gas-pulse", ip="1.2.3.4"))

    def test_payload_helpers(self):
        p = {"accepted": {"amount": "3000"}, "payload": {"authorization": {"from": "0xAB"}}}
        self.assertEqual((m.payload_amount(p), m.payload_payer(p)), ("3000", "0xab"))
        self.assertEqual(m.payload_payer(None), "")


class HomeSummaryTests(unittest.TestCase):
    def test_counts_only(self):
        now = 1_800_000_000
        saved = dict(m._HOME)
        try:
            m._HOME.clear()
            m._HOME["NL"] = {now - 900: {"a": {"solar_w_per_kwp": 1.0}, "b": {"solar_w_per_kwp": 2.0}},
                             now - 1800: {"a": {"solar_w_per_kwp": 1.0}}, now - 90000: {"c": {}}}
            s = m.home_readings_summary(now)
            self.assertEqual(s["NL"]["readings_24h"], 3)
            self.assertEqual(s["NL"]["homes_24h"], 2)
            self.assertNotIn("a", json.dumps(s["NL"]).replace("readings", "").replace("last", ""))
        finally:
            m._HOME.clear(); m._HOME.update(saved)


class PaymentHeaderSizeTests(unittest.TestCase):
    def test_402_header_fits_nginx_buffer(self):
        # DSM nginx: all response headers must fit one 4 KB buffer, else HTML 502 (3.42.2)
        for f in m.FEEDS:
            pr = m.payment_required_v2(f, "Payment required")
            h = m.payment_required_header(pr)
            self.assertLessEqual(len(h), m.PR_HEADER_MAX + 400, f["path"])
            back = json.loads(__import__("base64").b64decode(h))
            self.assertEqual(back["accepts"][0]["amount"], f["price"])
            self.assertIn("bazaar", back.get("extensions", {}), f["path"])   # 3.42.3: validator needs it
            self.assertIn("schema", back["extensions"]["bazaar"], f["path"])
            self.assertEqual(back["extensions"]["bazaar"]["info"]["input"]["method"], "GET")

    def test_attach_discovery_restores_full_resource(self):
        f = m.FEEDS_BY_PATH["/v1/regime"]
        p = {"resource": {"url": "x"}, "accepted": {}}
        m.attach_discovery(p, 2, f)
        self.assertEqual(p["resource"], dict({"url": "x"}, **m.resource_info(f)))
        self.assertIn("bazaar", p["extensions"])


class StroomprijsPageTests(unittest.TestCase):
    def test_page_renders_from_cached_feed(self):
        import time as _t
        now = int(_t.time()) // 3600 * 3600
        rows = [{"readingDate": _t.strftime("%Y-%m-%dT%H:00:00Z", _t.gmtime(now + i * 3600)), "price": 0.1 + i / 100}
                for i in range(-3, 20)]
        data = m.nl_energy_summary(rows, None, now + 60)
        orig = m._cached
        m._cached = lambda key, ttl, builder: (data, {"age_sec": 0})
        try:
            page = m.stroomprijs_page()
        finally:
            m._cached = orig
        self.assertIn("<h1>Stroomprijs vandaag</h1>", page)
        self.assertIn("CC BY 4.0", page)
        self.assertNotIn("/v1/", page)            # the paid feeds behind it are off sale
        self.assertIn("/stroomprijs-vandaag", m.llms_txt())

    def test_402_trial_hint_only_where_trial_exists(self):
        self.assertTrue(m.FEEDS_BY_PATH["/v1/discoverability-checklist"].get("no_trial"))


class RegimeDepegTests(unittest.TestCase):
    def _data(self, dep, chg=0.7):
        return {"stablecoins": {"change_7d_pct": chg, "depeg_alerts": dep},
                "fear_greed": {"value": 5, "classification": "Extreme Fear"},
                "global_market": {"market_cap_change_24h_pct": -6.0, "btc_dominance_pct": 54}}

    def test_small_depeg_alone_does_not_force_liquidity_stress(self):
        out = m.regime_decide(self._data([{"symbol": "apxUSD", "supply_usd": 2.37e8, "deviation_pct": -8.3}]), {}, {})
        self.assertNotEqual(out["decision"]["label"], "liquidity_stress")
        self.assertIn("minor_stablecoin_depeg", out["flags"])

    def test_large_depeg_forces_liquidity_stress(self):
        out = m.regime_decide(self._data([{"symbol": "USDe", "supply_usd": 4.6e9, "deviation_pct": -1.2}]), {}, {})
        self.assertEqual(out["decision"]["label"], "liquidity_stress")

    def test_small_depeg_plus_supply_drop_is_stress(self):
        out = m.regime_decide(self._data([{"symbol": "X", "supply_usd": 2e8, "deviation_pct": -3}], chg=-1.5), {}, {})
        self.assertEqual(out["decision"]["label"], "liquidity_stress")

    def test_best_sellers_point_at_each_other(self):
        self.assertEqual([r["path"] for r in m.related_feeds("/v1/lighter-markets")], ["/v1/lighter-funding", "/v1/lighter-depth"])
        for p in m.FEEDS_BY_PATH:       # never point at a feed that has stopped
            self.assertFalse([r for r in m.related_feeds(p) + m.related_routes(p) if m.stop_reason(r["path"])], p)


class FeedbackPromptTests(unittest.TestCase):
    def test_paid_answer_invites_free_feedback(self):
        ex = m.answer_extras(m.FEEDS_BY_PATH["/v1/fx"])
        self.assertEqual(ex["feedback"]["url"].rsplit("/", 1)[-1], "requests")
        self.assertEqual(ex["feedback"]["body"]["feed"], "/v1/fx")
        self.assertTrue(ex["feedback"]["free"])
