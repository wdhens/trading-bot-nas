"""?ref= and ?src= in a link: visit, free check, trial and sale land under that tag, once per client and day, without ourselves."""
import http.client, json, os, re, sys, tempfile, threading, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PUBLIC_BASE_URL", "https://example.test")
import test_pay_server as base
m = base.m
UA = "Mozilla/5.0 test"
FEED = {"path": "/v1/stablecoins", "price": "10000", "key": "stablecoins"}


class Attribution(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name
        sales = {k: (type(v)() if isinstance(v, (dict, list)) else v) for k, v in m._SALES.items()}
        for p in (mock.patch.object(m, "REF_PATH", os.path.join(t.name, "r.json")), mock.patch.object(m, "TRIAL_PATH", os.path.join(t.name, "t.json")),
                  mock.patch.object(m, "SALES_FILE", os.path.join(t.name, "s.jsonl")), mock.patch.object(m, "PUBLIC_BASE_URL", "https://x.test"),
                  mock.patch.dict(m._JOURNEY, {}, clear=True), mock.patch.dict(m._LOOKERS, {}, clear=True), mock.patch.dict(m._REF_DAY, {}, clear=True),
                  mock.patch.dict(m._REF_BASE, {"days": {}, "ok": True}), mock.patch.dict(m._REF_OWN, {"ips": {"8.8.4.4"}}), mock.patch.dict(m._SALES, sales),
                  mock.patch.object(m, "build_feed_answer", lambda feed, params: ({"params": params}, {"age_sec": 0}))):
            p.start()
            self.addCleanup(p.stop)
        self.srv = m.BoundedThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def get(self, path, ip="1.1.1.1", ua=UA, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=20)
        c.request("GET", path, headers=dict({"User-Agent": ua, "X-Forwarded-For": ip, "Accept": "text/html"}, **headers))
        r = c.getresponse()
        return r.status, r.read().decode()

    def rows(self):
        with m._STATS_LOCK:
            d = m.ref_days()
        return list(d.values())[-1] if d else {}

    def test_one_tagged_visit_shows_under_its_tag(self):
        self.get("/?ref=builders")
        self.get("/?ref=builders")                               # the same visitor again
        self.assertEqual(self.rows(), {"builders": {"visit": 1, "front_page": 1}})
        self.get("/?src=x", ip="1.0.0.1")                        # the older spelling means the same
        self.assertEqual(self.rows()["x"]["visit"], 1)

    def test_tag_follows_the_visitor_to_trial_and_sale(self):
        self.get("/?ref=market")
        self.assertEqual(self.get("/v1/stablecoins?coin=USDC&trial=1")[0], 200)
        self.assertEqual((self.rows()["market"]["free_answer"], self.rows()["market"]["visit"]), (1, 1))
        m.record_sale(FEED, {"payer": "0x" + "4" * 40}, UA, "1.1.1.1")
        with m._STATS_LOCK:
            paid = m.ref_summary()["paid"]
        self.assertEqual(paid, {"market": {"paid_calls": 1, "usd": 0.01, "buyer_days": 1}})
        self.get("/?src=tg", ip="1.0.0.9")
        with m._STATS_LOCK:
            totals = m.ref_summary()["totals"]
        self.assertEqual(totals["market"], {"visits": 1, "free_checks": 0, "trials": 1, "sales": 1, "usd": 0.01})
        self.assertEqual(totals["tg"], {"visits": 1, "free_checks": 0, "trials": 0, "sales": 0, "usd": 0.0})
        with open(m.SALES_FILE) as fh:
            self.assertEqual(json.loads(fh.read())["ref"], "market")      # so it survives a restart

    def test_first_link_wins_and_a_link_beats_a_plain_visit(self):
        self.get("/")
        self.assertEqual(list(self.rows()), ["direct"])
        self.get("/?ref=x")
        self.get("/?ref=market")
        self.assertEqual(self.rows(), {"x": {"visit": 1, "front_page": 1}})

    def test_without_tag_the_kind_of_site(self):
        self.get("/", Referer="https://www.google.com/")
        self.get("/", ip="1.0.0.1", Referer="https://x.test/check")       # inside our own pages
        self.assertEqual(sorted(self.rows()), ["direct", "search"])

    def test_we_and_bots_are_not_counted(self):
        self.get("/?ref=x", ip="8.8.4.4")                        # our own public address
        self.get("/?ref=x", ip="192.168.1.20")
        self.get("/?ref=x", ua="adt-selftest/1")
        self.get("/?ref=x", ua="GPTBot")
        self.assertEqual(self.rows(), {})
        m.record_sale(FEED, {"payer": m.PAY_TO}, UA, "1.1.1.1")
        m.record_sale(FEED, {"payer": "0x" + "5" * 40}, UA, "8.8.4.4")
        with m._STATS_LOCK:
            self.assertEqual(m.ref_summary()["paid"], {})

    def test_a_tag_never_breaks_or_changes_a_paid_feed(self):
        st, body = self.get("/v1/stablecoins?coin=USDC&trial=1&ref=builders", Accept="application/json")
        self.assertEqual((st, json.loads(body)["data"]["params"]), (200, {"coin": "USDC", "chain": "ethereum"}))
        for path, want in (("/v1/a?ref=x", "/v1/a"), ("/v1/a?x=1&src=y&z=2", "/v1/a?x=1&z=2"), ("/check?ref=x", "/check?ref=x"),
                           ("/v1/a?pref=1", "/v1/a?pref=1"), (m.XM_FEED["path"] + "?ref=x&src=y", m.XM_FEED["path"] + "?ref=x")):
            self.assertEqual(m.without_tags(path), want)

    def test_odd_tags_are_dropped(self):
        for i, tag in enumerate(("%3Cscript%3E", "a" * 40, "x%20y", "")):
            self.get("/?ref=" + tag, ip="1.0.0.%d" % (i + 1))
        self.assertEqual(list(self.rows()), ["direct"])

    def test_totals_survive_a_restart_and_hold_no_client(self):
        self.get("/?ref=builders")
        m.ref_save()
        with open(m.REF_PATH) as fh:
            text = fh.read()
        self.assertNotIn("1.1.1.1", text)
        self.assertNotIn(m.client_id_today(UA, "1.1.1.1"), text)
        m._REF_DAY.clear()
        m._REF_BASE["days"] = {}
        m.ref_load()
        self.assertEqual(self.rows()["builders"]["visit"], 1)
        with open(m.REF_PATH, "w") as fh:
            fh.write("{broken")
        m._REF_BASE["ok"] = False
        m.ref_load()
        m.ref_save()                                             # a file we cannot read is never overwritten
        with open(m.REF_PATH) as fh:
            self.assertEqual(fh.read(), "{broken")

    # ---- 3.129.0: a tag in the link of a paid route changes neither the answer, the price nor the refusal
    PAID = {"/v1/token-verdict": "token=0x0E09FaBB73Bd3Ade0a17ECC321fD13a19e81cE82&chain=bnb", "/v1/token-check": "token=0x0E09FaBB73Bd3Ade0a17ECC321fD13a19e81cE82&chain=bnb",
            "/v1/token-track": "token=0x0E09FaBB73Bd3Ade0a17ECC321fD13a19e81cE82&chain=bnb", "/v1/pool-track": "pool=ETH-USDC&chain=base",
            "/v1/pool-verdict": "pool=ETH-USDC", "/v1/aave": "chain=base&asset=USDC", "/v1/fx": "from=USD&to=JPY"}

    def test_tag_on_every_paid_route_gives_the_same_price(self):
        with mock.patch.object(m, "extra_accepts_v2", lambda feed: []):
            for path in m.FEEDS_BY_PATH:
                q = self.PAID.get(path, "")
                plain = self.get(path + ("?" + q if q else ""))
                for tag in ("src=x", "ref=x"):
                    for url in (path + "?" + (q + "&" if q else "") + tag, path + "?" + tag + ("&" + q if q else "")):
                        if path == m.XM_FEED["path"] and tag == "ref=x":
                            continue                         # reads ref itself
                        got = self.get(url)
                        self.assertEqual(got[0], plain[0], url)
                        if plain[0] == 402:
                            a, b = json.loads(plain[1]), json.loads(got[1])
                            self.assertEqual((a["error"], a["accepts"], a["resource"]), (b["error"], b["accepts"], b["resource"]), url)
        for path, q in self.PAID.items():
            if path in m.FEEDS_BY_PATH:
                st, body = self.get(path + "?" + q + "&src=x")
                self.assertEqual((st, "Unknown parameter" in body), (402, False), path)
        self.assertEqual(self.get("/v1/token-verdict?" + self.PAID["/v1/token-verdict"] + "&srcx=1")[1].count("Unknown parameter"), 1)

    def test_paid_link_with_a_tag_is_counted_and_kept_with_the_sale(self):
        seen, url = [], "/v1/token-verdict?" + self.PAID["/v1/token-verdict"] + "&src=card-a1"
        feed = m.FEEDS_BY_PATH["/v1/token-verdict"]
        with mock.patch.dict(feed, {"qbuilder": lambda p: seen.append(p) or {"feed": "x"}}), mock.patch.dict(m._SRC_HITS, {}, clear=True), \
                mock.patch.object(m, "parse_payment_header", lambda h: ({"accepted": {}}, 2, "")), mock.patch.object(m, "check_payload_matches", lambda *a: ""), \
                mock.patch.object(m, "attach_discovery", lambda *a: None), mock.patch.object(m, "verify_payment", lambda *a: (True, "")), \
                mock.patch.object(m, "settle_payment", lambda *a: (True, "", {"payer": "0x" + "5" * 40})):
            self.assertEqual(self.get(url)[0], 200)
            self.assertEqual(m._SRC_HITS["card-a1"]["/v1/token-verdict"], [1, 0])
        self.assertNotIn("src", seen[0])
        with open(m.SALES_FILE) as fh:
            self.assertEqual(json.loads(fh.read())["ref"], "card-a1")
        self.assertEqual(self.rows()["card-a1"]["visit"], 1)

    def test_power_prices_survive_a_restart(self):
        now = 1_800_000_000
        good = {"ts": now - 7200, "unix": [now - 3600, now], "price": [90.0, 80.0], "license": "CC BY 4.0"}
        old = dict(good, unix=[now - 90000, now - 86400])
        with mock.patch.object(m, "EU_ZONES_PATH", os.path.join(self.dir, "z.json")), mock.patch.dict(m._EU_ZONES, {"NL": good, "BE": old, "FR": {"ts": 5}}, clear=True):
            m.eu_zones_save()
            m._EU_ZONES.clear()
            m.eu_zones_load(now)
            self.assertEqual(m._EU_ZONES, {"NL": good})
            down = mock.Mock(side_effect=OSError("HTTP Error 503"))
            with mock.patch.object(m, "_http_get_json", down):
                self.assertEqual(len(m._nl_prices_ec(now)), 2)
                self.assertTrue(down.called)                     # the source is still asked first
                with self.assertRaises(OSError):
                    m._nl_prices_ec(now + 7200)                  # never prices of the past
            for bad in ("{broken", "[]", '{"NL": 3}'):
                with open(m.EU_ZONES_PATH, "w") as fh:
                    fh.write(bad)
                m._EU_ZONES.clear()
                m.eu_zones_load(now)
                self.assertEqual(m._EU_ZONES, {})

    def test_power_prices_without_open_licence_or_run_out_are_never_sold(self):
        now = 1_800_000_000
        z = {"ts": now - 7200, "unix": [now - 2700 + 900 * i for i in range(4)], "price": [90.0, 80.0, 70.0, 60.0], "license": "CC BY 4.0"}    # until now + 900
        down = mock.Mock(side_effect=OSError("HTTP Error 503"))
        with mock.patch.object(m, "EU_ZONES_PATH", os.path.join(self.dir, "z.json")), mock.patch.object(m, "_http_get_json", down), \
                mock.patch.dict(m._EU_ZONES, {"NL": dict(z, license="all rights reserved")}, clear=True):
            with self.assertRaises(OSError):
                m._nl_prices_ec(now)
            m.eu_zones_save()
            self.assertEqual(m._load_json(m.EU_ZONES_PATH), {})
            m._save_json(m.EU_ZONES_PATH, {"NL": dict(z, license="all rights reserved"), "BE": z})
            m._EU_ZONES.clear()
            m.eu_zones_load(now)
            self.assertEqual(list(m._EU_ZONES), ["BE"])
            m._EU_ZONES.clear()
            m.eu_zones_load(now + 901)                           # the last quarter of an hour is over
            self.assertEqual(m._EU_ZONES, {})
            m._EU_ZONES.update({"NL": z, "BE": z})
            self.assertTrue(m._nl_prices_ec(now + 899))
            with self.assertRaises(OSError):
                m._nl_prices_ec(now + 901)
            with mock.patch.object(m.time, "time", lambda: now + 899):
                self.assertEqual(sorted(m.build_eu_energy()["zones"]), ["BE", "NL"])
            with mock.patch.object(m.time, "time", lambda: now + 901), self.assertRaises(RuntimeError):
                m.build_eu_energy()

    def test_tags_of_the_small_dutch_pages_are_kept(self):
        for tag in ("t2o", "t3a", "t10s", "v1", "v10"):
            self.assertEqual(m.own_tag(tag), tag)
        for tag in ("t2", "t2x", "t222o", "t2o-hello", "v", "vote", "v100"):
            self.assertEqual(m.own_tag(tag), "v" if tag == "v" else "other-tag")

    def test_tags_of_the_battery_and_quote_check_pages_are_kept(self):
        for tag in ("c-bright", "c-anwb", "c-s-hier", "c-s-buurkracht", "c-q-ha", "c-s-energieloket", "qgen", "qcmp-bat", "qcmp-wp", "qs-iso",
                    "qs-res", "qs-copy", "qpay-y", "qpay-n", "quse-share", "quse-fixed", "t15r", "t15w", "t14o", "t6s", "e1", "e2"):
            self.assertEqual(m.own_tag(tag), tag)
        for tag in ("c-john", "c-s-", "c-", "c-x-hier", "c-hier-06123", "qhello", "qs-john", "qpay-z", "q", "qgen-x", "t15rw", "bad-tag"):
            self.assertEqual(m.own_tag(tag), "other-tag")

    def test_every_tag_that_our_pages_send_is_known(self):
        """Reads the pages in hf/ themselves, so a new tag on a page fails here instead of being lost in the count."""
        hf = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "hf")
        tags = set()
        for folder in ("space-battery-nl", "space-nl"):
            for name in sorted(os.listdir(os.path.join(hf, folder))):
                if not name.endswith(".html"):
                    continue
                with open(os.path.join(hf, folder, name), encoding="utf-8") as fh:
                    page = fh.read()
                tags.update(re.findall(r"""\b(?:ping|adtPing|k)\(['"]([a-z0-9-]*[a-z0-9])['"]\)""", page))
                tags.update(t + c for t in re.findall(r'data-try="([a-z0-9]+)"', page) + re.findall(r'ping\("(t[0-9]+)"\+c\)', page) for c in "aso")
                kinds = re.findall(r'data-t="([a-z]+)"', page)
                tags.update(pre + k for pre in re.findall(r"""ping\(['"](q[a-z]+-)['"]\+""", page) for k in kinds)
                sites = [w.split(":")[0] for block in re.findall(r"\{((?:[a-z]+:1,?){3,})\}\[c?m\]", page) for w in block.split(",") if w]
                tags.update(pre + w for pre in re.findall(r"""['"](c-(?:[sq]-)?)['"]\+c?m""", page) for w in sites)
        self.assertGreater(len(tags), 40)
        self.assertEqual({t for t in tags if m.own_tag(t) != t}, set())

    def test_a_flood_of_tags_stays_small_and_page_tags_still_count(self):
        with mock.patch.dict(m._SRC_HITS, {}, clear=True):
            for i in range(100):
                for w in ("x", "news", "card", "forum"):
                    m.count_src("/%s?src=%s-%d" % ("z" * 5000 + str(i), w, i), "Mozilla/5.0")
            self.assertEqual(len(m._SRC_HITS), m.SRC_TAG_CAP)
            self.assertEqual({r for v in m._SRC_HITS.values() for r in v}, {"other-page"})
            m.count_src("/health?src=c-s-anwb", "Mozilla/5.0")
            m.count_src("/v1/fx?from=USD&to=JPY&src=x-1", "Mozilla/5.0")
            m.count_src("/check/token/0xabc?src=x-1", "Mozilla/5.0")
            m.count_src("/?src=x-1", "Mozilla/5.0")
            m.count_src("/v1/eu-energy?src=x-1", "Mozilla/5.0")
            self.assertEqual(m._SRC_HITS["c-s-anwb"], {"/health": [1, 0]})
            self.assertEqual(set(m._SRC_HITS["x-1"]), {"other-page", "/v1/fx", "/check", "/", "/v1/eu-energy"})
            for f in m.FEEDS:                                    # the worst case: real pages for every tag
                for tag in list(m._SRC_HITS):
                    m.count_src(f["path"] + "?src=" + tag, "Mozilla/5.0")
            self.assertEqual(sum(len(v) for v in m._SRC_HITS.values()), m.SRC_ROW_CAP)
            for tag in ("t2o", "v3", "t15w", "e2", "c-q-ha", "qs-res"):
                m.count_src("/health?src=" + tag, "Mozilla/5.0")
                self.assertEqual(m._SRC_HITS[tag], {"/health": [1, 0]})
            m.count_src("/check?src=t9o", "Mozilla/5.0")
            self.assertNotIn("t9o", m._SRC_HITS)
            self.assertLess(len(json.dumps(m._SRC_HITS)), 100000)

    def test_text_of_strangers_is_never_shown_as_a_tag(self):
        with mock.patch.dict(m._SRC_HITS, {}, clear=True):
            for i, tag in enumerate(("john-smith-0612345678", "card-a1", "x", "x-12", "a-john", "apple")):
                self.get("/?src=" + tag, ip="1.0.1.%d" % (i + 1))
            self.assertEqual(sorted(m._SRC_HITS), ["card-a1", "other-tag", "x", "x-12"])
        self.assertEqual({k: v["visit"] for k, v in self.rows().items()}, {"other-tag": 3, "card-a1": 1, "x": 1, "x-12": 1})

    def test_bot_state_is_readable_while_the_bot_never_ran(self):
        with mock.patch.object(m, "TG_STATUS_PATH", os.path.join(self.dir, "telegram-bot", "status.json")):
            with open(os.path.join(self.dir, "pay_state.json"), "w") as fh:
                json.dump({"last_tg": None}, fh)
            self.assertEqual(m.telegram_setup(), {"token_set": False, "start": "not_tried", "last_error": None})


if __name__ == "__main__":
    unittest.main()
