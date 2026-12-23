"""3.121.1: data whose terms forbid resale gets no price and no answer, on any way into the server."""
import importlib.util, json, os, sys, tempfile, threading, unittest, urllib.error, urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REL = os.environ.get("PAY_RELEASE_DIR") or os.path.join(HERE, "..", "releases", json.load(open(os.path.join(HERE, "..", "latest.json")))["version"])
os.environ.setdefault("PAY_ARCHIVE", "0")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


m = load("nps_stop", os.path.join(REL, "nas_pay_server.py"))
# Written out here on purpose: a later release that forgets one of these must fail, whatever its own list says.
# Take a route off this list only after /mnt/project-files/ops/SOURCE_TERMS.md says that its new source may be sold.
NEVER = {"/v1/funding", "/v1/funding-arb", "/v1/funding-history", "/v1/crowding", "/v1/positioning", "/v1/liquidation-levels",
         "/v1/liquidations", "/v1/signal", "/v1/global", "/v1/trending", "/v1/defi", "/v1/dex-volume", "/v1/fees"}
GONE = sorted(NEVER) + ["/v1/yields", "/v1/stablecoins"]


class StopList(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def get(self, path, data=None, headers=None, method=None):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.srv.server_port, path), data=data, method=method,
                                     headers=dict({"Content-Type": "application/json"}, **(headers or {})))
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read().decode("utf-8", "replace"), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace"), e.headers

    def mcp(self, tool, args):
        return self.get("/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                            "params": {"name": tool, "arguments": args}}).encode())[1]

    def refused(self, path, want, **kw):
        code, body, hdr = self.get(path, **kw)
        self.assertEqual(code, want, (path, kw))
        self.assertNotIn("PAYMENT-REQUIRED", hdr)
        if kw.get("method") != "HEAD":
            self.assertFalse(json.loads(body)["charged"])
            self.assertNotIn("payTo", body)

    def test_no_price_for_anything_stopped(self):
        with mock.patch.object(m, "_cached", side_effect=AssertionError("a source was asked")), \
                mock.patch.object(m, "_qcached", side_effect=AssertionError("a source was asked")):
            for p, want in [(p, 410) for p in GONE] + [(p, 503) for p in m.PAUSED]:
                for q in ("", "/", "?trial=1", "?src=x&ref=y", "/preview", "//", "?protocol="):
                    self.refused(p + q, want)
                self.refused(p, want, method="HEAD")
                self.refused(p, want, data=b"{}")
                for h in ({"X-Trial": "1"}, {"Authorization": "Bearer adt_x"}, {"X-Bridge-Token": "x"}, {"PAYMENT-SIGNATURE": "e30="}, {"X-PAYMENT": "e30="}):
                    self.refused(p, want, headers=h)
            for p in ("/v1/defi?protocol=aave", "/v1/signal?coin=ETH", "/v1/regime?coin=ETH", "/v1/as-of?source=feedtape&at=2026-12-20",
                      "/v1/as-of?source=FEEDTAPE&at=2026-12-20", "/v1/as-of?source=FeedTape&at=2026-12-20&trial=1"):
                self.assertIn(self.get(p)[0], (410, 503), p)
            self.assertEqual(self.get("/stablecoin-watch")[0], 503)

    def test_second_door_after_the_question_is_read(self):
        """Even when the first check misses a spelling, the feed's own reading of the question is checked before a price."""
        with mock.patch.object(m.Handler, "_stopped", lambda self: False):
            for p in ("/v1/as-of?source=FEEDTAPE&at=2026-12-20", "/v1/as-of?source=%20feedtape&at=2026-12-20", "/v1/defi?protocol=AAVE", "/v1/yields?", "/v1/stablecoins"):
                self.refused(p, 410)

    def test_inner_doors(self):
        for f, params in [(m.FEEDS_BY_PATH[p], None) for p in GONE + sorted(m.PAUSED)] + [
                (m.FEEDS_BY_PATH["/v1/defi"], {"protocol": "aave"}), (m.FEEDS_BY_PATH["/v1/as-of"], {"source": "feedtape", "at": "2026-12-20"})]:
            self.assertRaises(m.StoppedFeed, m.build_feed_answer, f, params)
        for q in ("tvl aave", "chain Base", "price ETH", "funding BTC"):
            self.assertIsNone(m.ask_parse(q)[0], q)
        self.assertEqual(m.ask_parse("fear-greed")[0]["path"], "/v1/fear-greed")
        with mock.patch.object(m, "_cached", side_effect=AssertionError("a source was asked")):
            for t, a in (("get_paid_data", {"feed": "/v1/defi"}), ("get_paid_data", {"feed": "/v1/regime"}), ("get_paid_data", {"feed": "/v1/yields"})):
                name = next(x["name"] for x in m.MCP_TOOLS if x["fn"] is m.mcp_tool_get_data)
                body = self.mcp(name, a)
                self.assertIn("Nothing was charged", body)
                self.assertNotIn("a source was asked", body)
            for fn in (m.mcp_tool_event_risk, m.mcp_tool_defi_regime):
                self.assertIn("Nothing was charged", self.mcp(next(x["name"] for x in m.MCP_TOOLS if x["fn"] is fn), {}))

    def test_the_rest_still_sells(self):
        paths = [f["path"] for f in m.FEEDS]
        self.assertFalse(set(paths) & NEVER)
        self.assertGreater(len(paths), 40)
        for f in m.FEEDS:
            if f["path"] in m.PAUSED | m.STOPPED_PLAIN:
                continue
            self.assertIn(self.get(f["path"])[0], (402, 422), f["path"])
        for p in ("/v1/yields?protocol=aave&chain=base", "/v1/yields?asset=USDC", "/v1/yields?park=usd", "/v1/stablecoins?coin=USDC",
                  "/v1/stablecoins?view=chains", "/v1/lending-rates", "/v1/stablecoin-supply"):
            self.assertEqual(self.get(p)[0], 402, p)
        for p in ("/", "/start", "/health", "/v1/feeds", "/openapi.json", "/llms.txt", "/skill.md", "/.well-known/x402",
                  "/.well-known/agent-card.json", "/status", "/status.html", "/check", "/v1/stats", "/alerts/presets", "/v1/changed"):
            self.assertEqual(self.get(p)[0], 200, p)

    def test_own_trading_data_goes_on(self):
        for k in m.FEEDTAPE_KEYS + m.ARCHIVE_FEEDS:
            self.assertTrue(callable(m.FEEDS_BY_KEY[k]["builder"]), k)

    def test_the_nas_would_install_it(self):
        """The updater's own test: list the feeds and ask the first one for a price. It refuses the release otherwise."""
        with tempfile.TemporaryDirectory() as d:
            tick = load("tick_stop", os.path.join(REL, "pay_tick.py"))
            with mock.patch.object(tick, "D", d), mock.patch.object(tick, "TEST_PORT", 18477), \
                    mock.patch.dict(os.environ, {"PAY_DATA_DIR": d}):
                ok, why = tick.smoke_test(os.path.join(REL, "nas_pay_server.py"))
        self.assertTrue(ok, why)


if __name__ == "__main__":
    unittest.main()
