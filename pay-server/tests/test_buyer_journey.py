"""3.116.0: a person gets a page, a chat model gets a free answer by link, and every step on the way is counted."""
import http.client, json, os, sys, tempfile, threading, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PUBLIC_BASE_URL", "https://example.test")
import test_pay_server as base
m = base.m
UA = {"User-Agent": "Mozilla/5.0 test"}


class Journey(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.jp = os.path.join(t.name, "j.json")
        for p in (mock.patch.object(m, "JOURNEY_PATH", self.jp), mock.patch.object(m, "TRIAL_PATH", os.path.join(t.name, "t.json")),
                  mock.patch.object(m, "PUBLIC_BASE_URL", "https://x.test"),
                  mock.patch.dict(m._JOURNEY, {}, clear=True), mock.patch.dict(m._LOOKERS, {}, clear=True),
                  mock.patch.dict(m._JOURNEY_BASE, {"days": {}, "ok": True}),
                  mock.patch.object(m, "build_feed_answer", lambda feed, params: ({"params": params}, {"age_sec": 0}))):
            p.start()
            self.addCleanup(p.stop)
        self.srv = m.BoundedThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def get(self, path, headers=UA, method="GET"):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=20)
        c.request(method, path, headers=headers)
        r = c.getresponse()
        return r.status, r.getheader("Content-Type"), r.read().decode()

    def today(self):
        with m._STATS_LOCK:
            return list(m.journey_days().values())[-1]

    def test_front_page_for_people_json_for_software(self):
        st, ct, body = self.get("/", dict(UA, Accept="text/html,*/*"))
        self.assertEqual((st, ct.split(";")[0]), (200, "text/html"))
        self.assertIn("Someone told me to buy a coin", body)
        self.assertNotIn("NAS Crypto Signals", body)
        for h in (UA, dict(UA, Accept="*/*"), dict(UA, Accept="application/json")):
            self.assertIn("feeds", json.loads(self.get("/", h)[2]))
        self.assertEqual(self.get("/start")[1].split(";")[0], "text/html")
        self.assertEqual(self.today()["front_page"], 1)

    def test_link_trial_keeps_params_and_quota(self):
        for i in range(5):
            st, _, body = self.get("/v1/lighter-markets?coin=ETH&trial=1")
            self.assertEqual(st, 200)
        d = json.loads(body)
        self.assertEqual((d["data"]["params"], d["trial"]["free_answers_left"], d["meta"]["billable"]), ({"coin": "ETH"}, 0, False))
        st, _, body = self.get("/v1/lighter-markets?coin=ETH&trial=1")
        self.assertEqual(st, 402)
        self.assertTrue(json.loads(body)["error"].startswith("Free trial used up"))
        self.assertEqual((self.today()["free_answer"], self.today()["free_used_up"]), (1, 1))

    def test_no_link_trial_for_bots_head_or_excluded_feeds(self):
        self.assertEqual(self.get("/v1/lighter-markets?trial=1", {"User-Agent": "GPTBot"})[0], 402)
        self.assertEqual(self.get("/v1/lighter-markets?trial=1", UA, "HEAD")[0], 402)
        self.assertEqual(self.get("/v1/lighter-markets?trial=0")[0], 402)
        for p in ("/v1/pass", "/v1/credit", "/v1/discoverability-checklist", "/v1/token-track"):
            self.assertEqual(self.get(p + "?trial=1")[0], 402, p)

    def test_402_starts_with_the_free_link(self):
        st, _, body = self.get("/v1/lighter-depth")
        d = json.loads(body)
        self.assertEqual((st, list(d)[:3]), (402, ["x402Version", "error", "info"]))
        self.assertIn("https://x.test/v1/lighter-depth?trial=1", d["error"])
        self.assertEqual(d["accepts"][0]["payTo"], m.PAY_TO)
        self.assertTrue(d["extensions"]["bazaar"])

    def test_every_trial_link_is_accepted(self):
        for f in m.FEEDS:
            if m.stop_reason(f["path"]) or f.get("no_trial") or f["key"] in m.NO_TOKEN_KEYS:
                continue
            with self.subTest(f["path"]), mock.patch.object(m, "trial_take", return_value=(True, 4, "")):
                self.assertEqual(self.get(m.trial_link(f)[len("https://x.test"):])[0], 200)

    def test_related_url_carries_the_coin_and_is_valid(self):
        rows = {r["path"]: r for r in m.related_feeds("/v1/lighter-markets", params={"coin": "ETH"})}
        self.assertEqual(rows["/v1/lighter-depth"]["url"], "https://x.test/v1/lighter-depth?coin=ETH")
        self.assertFalse([p for p in rows if m.stop_reason(p, {"coin": "ETH"})])
        for f in m.FEEDS:
            for r in m.related_feeds(f["path"], params=f.get("params")):
                if "url" in r:
                    g, q = m.FEEDS_BY_PATH[r["path"]], m.urllib.parse.parse_qs(m.urllib.parse.urlparse(r["url"]).query)
                    self.assertTrue(not g.get("validate") or g["validate"](q)[0] is not None, r)

    def test_steps_leave_out_bots_own_checks_and_sweepers_and_survive_restart(self):
        for ua in ("GPTBot", "adt-selftest/1", "x402-observatory"):
            m.record_step("preview", ua, "1.1.1.1")
        for i in range(6):
            m.record_looker("/v1/%d" % i, "node", "2.2.2.2")
        m.record_step("preview", "node", "2.2.2.2")
        m.record_step("preview", "node", "3.3.3.3")
        m.record_step("free_answer", "node", "3.3.3.3", "/v1/a")
        m.record_step("free_answer", "node", "3.3.3.3", "/v1/b")
        t = self.today()
        self.assertEqual((t["preview"], t["asked_price"], t["free_answer"], t["free_answer_2_feeds"]), (1, 0, 1, 1))
        m.journey_save(); m.journey_save()
        self.assertNotIn("3.3.3.3", open(self.jp).read())
        m._JOURNEY.clear(); m._LOOKERS.clear(); m._JOURNEY_BASE.update(days={}, ok=False)
        m.journey_load()
        self.assertEqual(self.today()["preview"], 1)

    def test_stats_answer_and_testers_are_not_buyers(self):
        self.assertIn("0xc9c7...1670", m.TESTER_SHORT)
        w = "0x" + "a" * 40
        t = "0xc9c7" + "0" * 32 + "1670"
        log = [(w, m.time.strftime("%Y-%m-%d"), "/v1/a", "node", .01), (t, m.time.strftime("%Y-%m-%d"), "/v1/a", "node", .01)]
        with mock.patch.dict(m._SALES, {"ext_log": log}):
            b = json.loads(self.get("/v1/stats")[2])["buyer_journey"]["buyers_last_30_days"]
        self.assertEqual((b["paid_once_or_more"], b["came_back_another_day"], b["heavy"]), (1, 0, 0))

    def test_refused_payments_are_counted_by_reason(self):
        pay = lambda acc: dict(UA, **{"PAYMENT-SIGNATURE": m._b64json({"x402Version": 2, "accepted": acc, "payload": {}})})
        self.assertEqual(self.get("/v1/lighter-markets", pay({"scheme": "exact", "network": "eip155:1"}))[0], 402)
        good = m.payment_required_v2(m.FEEDS_BY_PATH["/v1/lighter-markets"], "x")["accepts"][0]
        for why in ("insufficient_funds", "invalid_exact_evm_payload_signature"):
            with mock.patch.object(m, "verify_payment", lambda *a, w=why: (False, w)):
                self.assertEqual(self.get("/v1/lighter-markets", pay(good))[0], 402)
        self.assertEqual(m.refused_reason("Facilitator error: network is unreachable"), "pay_refused_other")
        t = self.today()
        self.assertEqual([t[k] for k in ("pay_refused", "pay_refused_terms", "pay_refused_funds", "pay_refused_other")], [1, 1, 1, 1])
        self.assertEqual((t["asked_price"], t["same_price_again"]), (1, 1))

    def test_price_check_without_payment_is_not_a_refusal(self):
        self.get("/v1/lighter-markets")
        t = self.today()
        self.assertEqual((t["asked_price"], t["same_price_again"], t["pay_refused"]), (1, 0, 0))

    def test_new_catalogue_checkers_left_out(self):
        for ua in ("verified-catalog-spotcheck/1", "genesis-live-demand-radar/1"):
            m.record_looker("/v1/signal", ua, "4.4.4.4")
        self.assertEqual(self.today()["asked_price"], 0)

    def test_connector_page_has_poke_link(self):
        self.assertIn("https://poke.com/integrations/new?name=European+Power+Prices&amp;url=https%3A%2F%2Fx.test%2Fmcp%2Fenergy",
                      m.connector_page("energy"))

    def test_no_free_link_where_no_free_answer_exists(self):
        for path in ("/v1/credit", "/v1/pass"):
            d = json.loads(self.get(path)[2])
            self.assertNotIn("try_free_link", d["info"], path)
            self.assertNotIn("free answers", d["error"], path)
        self.assertIn("0xf2c9...0f4b", m.TESTER_SHORT)


if __name__ == "__main__":
    unittest.main()
