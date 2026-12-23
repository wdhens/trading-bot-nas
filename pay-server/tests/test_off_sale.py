"""Exchange data whose terms forbid resale must not reach any answer, page or list for others."""
import importlib.util, json, os, re, sys, tempfile, threading, unittest, urllib.error, urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REL = os.environ.get("PAY_RELEASE_DIR") or os.path.join(HERE, "..", "releases", json.load(open(os.path.join(HERE, "..", "latest.json")))["version"])
os.environ.setdefault("PAY_ARCHIVE", "0")
spec = importlib.util.spec_from_file_location("nps_off", os.path.join(REL, "nas_pay_server.py"))
m = importlib.util.module_from_spec(spec)
sys.modules["nps_off"] = m
spec.loader.exec_module(m)
EXCHANGES = re.compile(r"llama\.fi|coingecko|(?:binance|bybit|//(?!xlayerrpc\.)[a-z.]*okx)\.com", re.I)      # xlayerrpc.okx.com is a blockchain node, no exchange data


class OffSale(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        h = [v for v in vars(m).values() if isinstance(v, type) and hasattr(v, "_handle_paid_feed")][0]
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), h)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def get(self, path, data=None):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.srv.server_port, path), data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    def test_no_price_and_no_answer(self):
        for p in m.OFF_SALE:
            self.assertNotIn(p, m.FEEDS_BY_PATH)
            for q in (p, p + "?coin=BTC", p + "/", p + "/preview", p + "?src=x&ref=y"):
                code, body = self.get(q)
                self.assertEqual(code, 410, q)
                self.assertFalse(json.loads(body)["charged"])
                self.assertNotIn("payTo", body)
            self.assertEqual(self.get(p, b"{}")[0], 410)

    def test_not_in_any_list(self):
        bad = re.compile(r"/v1/(?:funding(?:-arb|-history)?|crowding|positioning|liquidation-levels|liquidations|signal|global|trending|defi|dex-volume|fees)\b|defillama|coingecko\.com|bybit|\bokx\b|feedtape&|binance (?:daily|futures|funding|perp)", re.I)
        for p in ("/", "/v1/feeds", "/openapi.json", "/llms.txt", "/skill.md", "/.well-known/x402",
                  "/.well-known/agent-card.json", "/alerts/presets", "/v1/changed", "/subscribe", "/status", "/check"):
            code, body = self.get(p)
            self.assertEqual(code, 200, p)
            self.assertEqual(bad.findall(body), [], p)
        body = self.get("/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode())[1]
        self.assertEqual(bad.findall(body), [])

    def test_sold_answers_never_ask_an_exchange(self):
        """Every builder that needs no input, plus pool, regime, brief and price lookups, with all network calls watched."""
        seen = []

        def spy(req, *a, **k):
            seen.append(req if isinstance(req, str) else req.full_url)
            raise urllib.error.URLError("no network in this test")
        with mock.patch.object(m.urllib.request, "urlopen", spy), mock.patch.object(m.time, "sleep", lambda s: None):
            for f in m.FEEDS + m.HIDDEN_FEEDS:
                for fn in ([f["builder"]] if f.get("builder") else []):
                    try:
                        fn()
                    except Exception:  # noqa: BLE001
                        pass
                if f.get("qbuilder"):
                    q = dict(f.get("optional_params") or f.get("params") or {})
                    try:
                        f["qbuilder"](q)
                    except Exception:  # noqa: BLE001
                        pass
            for fn in (lambda: m.build_pool_check("ETH-USDC", "base"), lambda: m._usd_price("ETH"), lambda: m.native_price("SOL"),
                       lambda: m.native_price("SUI"), lambda: m.btc_link([0.1] * 90), m.build_source_health,
                       lambda: m.canary_build(1798000000), lambda: m.build_regime_query({"coin": "BTC"})):
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass
        self.assertGreater(len(seen), 30)
        self.assertEqual([u for u in seen if EXCHANGES.search(u)], [])

    def test_lighter_does_not_pass_on_other_exchanges(self):
        rows = {"funding_rates": [{"symbol": "BTC", "exchange": x, "rate": 0.0001 * n} for n, x in
                                  enumerate(("lighter", "binance", "bybit", "hyperliquid"), 1)]}
        with mock.patch.object(m, "_lighter_get", lambda *a, **k: rows):
            sold = json.dumps(m.build_lighter_funding())
            own = m.build_lighter_funding(None)
        self.assertNotIn("binance", sold)
        self.assertNotIn("bybit", sold)
        self.assertIn("hyperliquid", sold)
        self.assertEqual(len(own["all"][0]["annualized_pct"]), 4)

    def test_regime_sold_and_own_are_kept_apart(self):
        data = {"fear_greed": {"value": 70, "classification": "Greed"},
                "market_signal": {"assets": {"BTC": {"change_24h_pct": 3}}, "breadth": {"up_24h": 9, "down_24h": 3}},
                "lighter_markets": {"all": [{"symbol": "BTC", "change_24h_pct": -2.0, "mark_price": 9}, {"symbol": "ETH", "change_24h_pct": 1.0, "mark_price": 8},
                                            {"symbol": "TSLA", "change_24h_pct": 9.0, "mark_price": 7}]},
                "crowding": {"summary": {"mean_score": 90}, "assets": {}}}
        own = m.regime_decide(data, {}, {}, own=True)
        self.assertEqual(own["decision"]["label"], "crowded_long")
        sold = m.regime_decide({k: v for k, v in data.items() if k in m._REGIME_INPUTS}, {}, {})
        self.assertNotIn("crowded", json.dumps(sold))
        self.assertEqual((sold["inputs"]["btc_change_24h_pct"], sold["inputs"]["breadth_up_down"]), (-2.0, "1/1"))     # Lighter, stocks left out
        self.assertEqual({e["source_feed"] for e in sold["evidence"]}, {"/v1/fear-greed", "/v1/lighter-markets"})
        with mock.patch.object(m, "_cached", side_effect=lambda k, t, b: ({"k": k}, {"age_sec": 0})):
            self.assertEqual(m._regime_inputs(own=True)[0]["fear_greed"], {"k": "fear_greed"})
            asked = []
            m._cached.side_effect = lambda k, t, b: (asked.append(k), ({"_none": True}, {"age_sec": 0}))[1]
            m._regime_inputs(own=True); own_keys = set(asked); asked.clear(); m._regime_inputs(); sold_keys = set(asked)
        self.assertIn("own:stablecoins", own_keys)
        self.assertEqual(sold_keys & {"own:stablecoins", "market_signal", "global_market", "funding_rates", "crowding", "funding_arb"}, set())
        self.assertNotEqual(m.OWN_USE_FEEDS["regime"]["key"], "regime")          # never share the sold answer's cache
        self.assertNotEqual(m.OWN_USE_FEEDS["lighter_funding"]["key"], "lighter_funding")

    def test_tape_is_not_sold_or_shown(self):
        with tempfile.TemporaryDirectory() as d:
            import gzip
            row = {"data": {"SECRET": "from-an-exchange"}}
            with gzip.open(os.path.join(d, "2026-12-24.json.gz"), "wt") as fh:
                json.dump({"taken_utc": "x", "feeds": {k: row for k in ("regime", "lighter_funding", "fear_greed", "stablecoins", "event_risk")}}, fh)
            for key in ("regime", "lighter_funding", "stablecoins", "event_risk"):
                self.assertNotIn("SECRET", json.dumps(m.preview_doc(m.FEEDS_BY_KEY[key], d)))
            self.assertIn("SECRET", json.dumps(m.preview_doc(m.FEEDS_BY_KEY["fear_greed"], d)))
        self.assertIsNone(m.validate_as_of_params({"source": ["feedtape"], "at": ["2026-12-01"]})[0])

    def test_ask_and_alerts(self):
        for q in ("funding BTC", "tvl aave", "chain Base", "price ETH"):
            self.assertEqual(m.ask_parse(q), (None, m.STOP_NOTE), q)
        for p in m.OFF_SALE:
            self.assertNotIn(p, m.CHANGE_FEEDS)
            self.assertNotIn(p, {a["feed"] for a in m.ALERT_PRESETS.values()})

    def test_free_change_check_says_stopped(self):
        for q in ("/v1/crowding", "/v1/funding", "funding"):
            code, body = self.get("/v1/changed?since=1798000000&feed=" + q)
            d = json.loads(body)
            self.assertEqual((code, d["stopped"]), (410, True))
            self.assertIn("stopped for good", d["error"])
            self.assertNotIn("changed", d)

    def test_coin_without_price_history_is_refused_before_the_price(self):
        for path in ("/v1/pool-check", "/v1/pool-verdict", "/v1/impermanent-loss", "/v1/verdict", "/v1/yields", "/v1/aerodrome-pool", "/v1/pool-track"):
            v = m.FEEDS_BY_PATH[path]["validate"]
            for pool in ("OP-ETH", "eth-op", "VIRTUAL-USDC"):
                got, why = v({"pool": [pool]})
                self.assertIsNone(got, (path, pool))
                self.assertIn("No price history", why)
            for pool in ("ETH-USDC", "WETH-USDT", "CBBTC-WETH", "ARB-ETH"):
                self.assertIsNotNone(v({"pool": [pool]})[0], (path, pool))

    def test_old_regime_changes_are_not_counted(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "CHANGE_PATH", os.path.join(d, "c.json")):
            now = 1798200000
            old = {"state": "crowded_long", "tracked_since": now - 9 * 86400, "changes": [now - 5000], "checked": now - 100}
            m._save_json(m.CHANGE_PATH, {"/v1/regime": dict(old)})
            self.assertEqual(m.change_check({"since": [str(now - 6000)]}, now)[1]["status"], "unknown")
            answers = {"/v1/regime": {"decision": {"label": "neutral"}}}
            with mock.patch.object(m, "build_feed_answer", lambda f, p: (answers[f["path"]], {})):
                m.change_watch_once(now)
                m.change_watch_once(now + 900)
            got = m.change_check({"since": [str(now - 6000)]}, now + 900)[1]
            self.assertEqual((got["status"], got["changes_7d"], got["changed"]), ("ok", 0, None))
            self.assertEqual(m._load_json(m.CHANGE_PATH)["/v1/regime"]["tracked_since"], now)       # reset once, not each time

    def test_collector_is_off(self):
        self.assertFalse(m.LIQ_COLLECT)

    def test_stored_rows_with_prices_of_stopped_sources_are_not_shown_again(self):
        ts = 1797900000
        def row(subject, chain, decision, **kw):
            return dict({"subject": subject, "decision": decision, "query": {"chain": chain}, "ts": ts, "dims": {}, "reason": "", "pool_money": None}, **kw)
        rows = {"pool:base:OLD": row("pool", "base", "CAUTION"), "pool:base:NEW": row("pool", "base", "CAUTION", prices=m.CHECKER_PRICES),
                "token:solana:a": row("token", "solana", "CAUTION"), "token:sui:b": row("token", "sui", "HIGH_RISK_FOUND"), "token:base:c": row("token", "base", "CAUTION")}
        with mock.patch.dict(m._CHECKER_STATE, {"loaded": False, "results": {}}), mock.patch.object(m, "_load_json", lambda p: {"results": rows}):
            got = {k: m.checker_cached(k, any_age=True) is not None for k in rows}
        self.assertEqual(got, {"pool:base:OLD": False, "pool:base:NEW": True, "token:solana:a": False, "token:sui:b": True, "token:base:c": True})
        self.assertEqual(m.checker_summary({}, "k")["prices"], m.CHECKER_PRICES)


class Licence(unittest.TestCase):
    def test_only_licences_that_allow_selling(self):
        for ok in ("CC BY 4.0", "CC-BY-4.0 (creativecommons.org/licenses/by/4.0) from Bundesnetzagentur | SMARD.de", "CC0",
                   "https://creativecommons.org/licenses/by/4.0/", "Creative Commons Attribution, CC BY 4.0"):
            self.assertTrue(m.eu_license_ok(ok), ok)
        for bad in ("CC BY-NC 4.0", "CC-BY-NC-SA-4.0", "CC BY-ND 4.0", "https://creativecommons.org/licenses/by-nc/4.0/",
                    "https://creativecommons.org/licenses/by-nd/4.0/", "CC BY 4.0, non-commercial use only", "", None, "private use"):
            self.assertFalse(m.eu_license_ok(bad), bad)


class DailyCloses(unittest.TestCase):
    def chain(self, times, prices):
        """A stand-in price feed: round n was written at times[n-1]."""
        ph = 7 << 64
        latest = [ph + len(times), int(prices[-1]), times[-1], times[-1], ph + len(times)]
        rounds = lambda c, f, ids: {r: (times[r - ph - 1], prices[r - ph - 1]) for r in ids if 0 < r - ph <= len(times)}  # noqa: E731
        return (mock.patch.object(m, "_eth_call", lambda *a: "".join("{:064x}".format(x) for x in latest)),
                mock.patch.object(m, "_chainlink_rounds", rounds))

    def close(self, times, prices, days, now):
        m._DAILY_PX.clear()
        a, b = self.chain(times, prices)
        with a, b:
            return m.chain_daily_closes("ETH", days, now)

    def test_last_price_before_each_midnight(self):
        import random
        rnd = random.Random(4)
        day0, now = 20000 * 86400, 20040 * 86400 + 5000
        for gap in (60, 900, 3600, 40000):                    # quick and slow feeds
            times = [day0]
            while times[-1] + gap < now:
                times.append(times[-1] + rnd.randint(gap // 2, gap))
            prices = [float(rnd.randint(10 ** 6, 10 ** 7)) for _ in times]
            got = self.close(times, prices, 30, now)
            marks = [(now // 86400 - 29 + d) * 86400 for d in range(30)]
            want = [[p for t, p in zip(times, prices) if t <= k][-1] for k in marks] + [prices[-1]]
            self.assertEqual(got, want, gap)

    def test_too_short_or_old_is_refused(self):
        now = 20040 * 86400 + 5000
        t = list(range(now - 5 * 86400, now, 3600))
        with self.assertRaises(RuntimeError):
            self.close(t, [1.0] * len(t), 30, now)
        t = list(range(now - 50 * 86400, now - 3 * 86400, 3600))
        with self.assertRaises(RuntimeError):
            self.close(t, [1.0] * len(t), 30, now)
        with self.assertRaises(RuntimeError):
            m.chain_daily_closes("PEPE", 30)


if __name__ == "__main__":
    unittest.main()
