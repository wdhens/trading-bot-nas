"""Offline tests for /v1/token-track (3.98.0): read-before-charge, shared daily record, expiry, free status."""
import json
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PUBLIC_BASE_URL", "https://example.test")
from test_pay_server import m  # noqa: E402

T = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
P = {"token": T, "chain": "bnb"}


def verdict(decision="NO_MATERIAL_RED_FLAGS_DETECTED", contract="low", flags=()):
    return {"answer": {"decision": decision, "confidence": 0.8}, "query": dict(P),
            "dimensions": {"contract": {"level": contract}, "trading": {"level": "low"}},
            "factors": {"flags": list(flags)}, "liquidity": {"depth_usd": 1e6}, "not_checked": [], "as_of": 1}


class TokenTrack(unittest.TestCase):
    def setUp(self):
        self.orig = m.build_verdict_token
        self.cur = verdict()
        m.build_verdict_token = lambda chain, token: self.cur
        self.probe = {"token.impl": "0x" + "a" * 40, "token.owner": "0x" + "b" * 40, "token.paused": False, "token.supply": 1000, "liq": 1e5}
        self.saved = {k: getattr(m, k) for k in ("track_probe", "track_watch_target", "_track_post", "TRACK_CONFIRM_SEC", "build_verdict_pool", "track_main_pool")}
        self.main = {"pool": "0xp", "quote": "WBNB", "venue": "PancakeSwap v2", "depth_usd": 1e5}
        m.track_main_pool = lambda chain, token: self.main
        m.track_probe = lambda chain, target, have=None: {k: v for k, v in self.probe.items() if have is None or k in have}
        m.track_watch_target = lambda rec, data=None: {"contracts": [["token", rec.get("token")]], "liq": {"pool": "0xp", "sides": []}}
        m.TRACK_CONFIRM_SEC = 0
        m.TRACK_PATH = os.path.join(m.DATA_DIR, "track-%s.json" % self._testMethodName)
        m._QCACHE.clear()
        m._TRACK_STOP.clear()
        m.TRACK_STOP_PATH = m.TRACK_PATH + ".stop"

    def tearDown(self):
        m.build_verdict_token = self.orig
        for k, v in self.saved.items():
            setattr(m, k, v)

    def old_sale(self, p=P, payer="0x1"):
        """A tracking as releases before 3.130.0 stored it: with a daily finding."""
        tid = m.track_after_paid(p, {"payer": payer}, m.build_track_preview(p))["tracking"]["id"]
        db = m._load_json_strict(m.TRACK_PATH)
        sub, now = db["subs"][m._track_hash(tid)], int(time.time())
        del sub["plain"]
        rec = db["tokens"][sub["key"]]
        if not rec["snaps"]:
            rec.update(snaps=[m.track_snap(m._track_build(rec), now)], last_run=now)
        m._save_json(m.TRACK_PATH, db)
        return tid

    def refused(self, p=P):
        with self.assertRaises(m.TrackRefused) as c:
            m.build_track_preview(p)
        self.assertEqual(c.exception.http_status, 422)
        self.assertIn("Not charged", str(c.exception))
        return str(c.exception)

    def test_unreadable_or_small_pool_refused_before_payment(self):
        self.probe["liq"] = 4999.0
        self.assertIn("$4,999", self.refused())
        self.probe["liq"] = None
        self.assertIn("could not be read", self.refused())
        self.probe["liq"], self.main = 1e5, None
        self.assertIn("no pool", self.refused())

        def down(*a):
            raise RuntimeError("node down")
        m.track_main_pool = down
        self.assertIn("could not be read", self.refused())
        self.assertFalse(m._load_json(m.TRACK_PATH).get("tokens"))

    def test_sale_never_uses_the_token_check(self):
        """3.130.0: no finding and no simulated trade, in the offer, the paid answer or the status."""
        def check(*a, **k):
            raise AssertionError("the token check was used")
        orig = m.build_trade_sim, m._verdict_inputs
        m.build_verdict_token = m.build_verdict_pool = m.build_trade_sim = m._verdict_inputs = check
        try:
            for p in (P, {"pool": "ETH-USDC", "chain": "base"}):
                pv = m.build_track_preview(p)
                paid = m.track_after_paid(p, {"payer": "0x1"}, pv)
                self.assertEqual(m.track_run_once(int(time.time()) + 90000), 0)
                code, st = m.track_status(paid["tracking"]["id"])
                self.assertEqual((code, st["active"], st["liquidity_usd_at_last_check"]), (200, True, 100000))
                self.assertNotIn("first_watch", paid)
                offer = {k: m.FEEDS_BY_PATH["/v1/%s-track" % ("pool" if "pool" in p else "token")][k] for k in ("title", "description", "example")}
                for x in (pv, paid, st, offer):
                    self.assertNotRegex(json.dumps(x).lower(), r"finding|verdict|red_flag|confidence|simulat|honeypot|safe to|daily")
        finally:
            m.build_trade_sim, m._verdict_inputs = orig

    def test_tokens_on_bnb_only_also_while_the_check_is_closed(self):
        validate = m.FEEDS_BY_PATH["/v1/token-track"]["validate"]
        for listed in (True, False):
            orig, m.chain_tested = m.chain_tested, lambda chain: listed
            try:
                self.assertEqual(validate({"token": [T], "chain": ["bnb"]}), ({"token": T, "chain": "bnb"}, ""))
                for q in ({"token": [T]}, {"token": [T], "chain": ["ethereum"]}, {"token": [m.SUI_USDC], "chain": ["sui"]}):
                    p, why = validate(q)
                    self.assertIsNone(p)
                    self.assertTrue(why.startswith(m.NOT_SOLD))
            finally:
                m.chain_tested = orig

    def test_each_buyer_is_watched_on_the_pool_that_was_named(self):
        """Buyer 1 is on pool P. P is drained and Q is now the largest: buyer 2 is told Q and must be watched on Q."""
        m.track_watch_target = lambda rec, data=None: {"contracts": [["token", rec.get("token")]], "liq": {"pool": self.main["pool"], "sides": []}}
        liq = {"0xP": 1e5, "0xQ": 2e4}
        m.track_probe = lambda c, target, have=None: {"liq": liq[target["liq"]["pool"]]}
        pool = lambda tid: m.track_status(tid)[1]["monitoring"]["watched_pool"]
        kinds = lambda tid: [a["kind"] for a in m.track_status(tid)[1]["alerts"]]

        def buy(name):
            self.main = dict(self.main, pool=name)
            paid = m.track_after_paid(P, {"payer": "0x1"}, m.build_track_preview(P))
            self.assertEqual(paid["watched_pool"]["address"], name)
            return paid["tracking"]["id"]
        one = buy("0xP")
        before = m._load_json(m.TRACK_PATH)["tokens"]["bnb:" + T]["watch"]
        two, three = buy("0xQ"), buy("0xQ")
        self.assertEqual([pool(x) for x in (one, two, three)], ["0xP", "0xQ", "0xQ"])
        db = m._load_json(m.TRACK_PATH)
        self.assertEqual((db["tokens"]["bnb:" + T]["watch"], len(db["tokens"])), (before, 2))
        self.assertEqual(m.track_status(two)[1]["tracked_by"], 2)
        liq["0xQ"] = 10.0
        m.track_alert_once(int(time.time()) + 1000)
        self.assertEqual([kinds(x) for x in (one, two, three)], [[], ["liquidity_drop"], ["liquidity_drop"]])
        # also when nobody read the first record for hours, buyer 1 keeps P
        liq["0xQ"] = 2e4
        db = m._load_json(m.TRACK_PATH)
        db["tokens"]["bnb:" + T]["probed"] = 0
        m._save_json(m.TRACK_PATH, db)
        four = buy("0xQ")
        self.assertEqual((pool(one), pool(four)), ("0xP", "0xQ"))

    def test_record_of_an_expired_buyer_is_used_again_with_the_new_pool(self):
        m.track_watch_target = lambda rec, data=None: {"contracts": [], "liq": {"pool": self.main["pool"], "sides": []}}
        tid = m.track_after_paid(P, {"payer": "0x1"}, m.build_track_preview(P))["tracking"]["id"]
        db = m._load_json(m.TRACK_PATH)
        db["subs"][m._track_hash(tid)]["exp"] = int(time.time()) - 5
        m._save_json(m.TRACK_PATH, db)
        self.main = dict(self.main, pool="0xQ")
        two = m.track_after_paid(P, {"payer": "0x2"}, m.build_track_preview(P))["tracking"]["id"]
        self.assertEqual(m.track_status(two)[1]["monitoring"]["watched_pool"], "0xQ")
        self.assertEqual(len(m._load_json(m.TRACK_PATH)["tokens"]), 1)

    def test_main_pool_is_the_deepest_one_and_no_trade_is_simulated(self):
        pools = [{"venue": "PancakeSwap v3", "quote": "weth", "pool": "0x" + "3" * 40, "quote_usd": 9000.0},
                 {"venue": "PancakeSwap v2", "quote": "usdc", "pool": "0x" + "2" * 40, "quote_usd": 100.0}]
        orig, m.TradeSim.pools = m.TradeSim.pools, lambda s: pools
        try:
            self.assertEqual(self.saved["track_main_pool"]("bnb", T),
                             {"pool": "0x" + "3" * 40, "quote": "WBNB", "venue": "PancakeSwap v3", "depth_usd": 18000.0})
            pools.clear()
            self.assertIsNone(self.saved["track_main_pool"]("bnb", T))
        finally:
            m.TradeSim.pools = orig

    def test_capacity_full_refused_503_but_tracked_token_ok(self):
        m.TRACK_MAX_TOKENS = 1
        try:
            m.track_after_paid(P, {"payer": "0xabc"}, m.build_track_preview(P))
            m.build_track_preview(P)  # same token: still allowed
            with self.assertRaises(m.TrackRefused) as c:
                m.build_track_preview({"token": "0x" + "1" * 40, "chain": "bnb"})
            self.assertEqual(c.exception.http_status, 503)
        finally:
            m.TRACK_MAX_TOKENS = 50

    def test_older_sale_keeps_its_daily_finding(self):
        tid = self.old_sale()
        self.assertTrue(tid.startswith("trk_"))
        code, st = m.track_status(tid)
        self.assertEqual((code, st["active"], st["snapshot_count"]), (200, True, 1))
        self.cur = verdict("CAUTION", contract="elevated", flags=["can_pause"])
        self.assertEqual(m.track_run_once(now=int(__import__("time").time()) + 90000), 1)
        code, st = m.track_status(tid)
        self.assertEqual(st["snapshot_count"], 2)
        self.assertTrue(st["changed_since_start"])
        ch = st["changes"][0]
        self.assertEqual(ch["finding"], ["NO_MATERIAL_RED_FLAGS_DETECTED", "CAUTION"])
        self.assertEqual(ch["flags_added"], ["can_pause"])

    def test_not_run_before_interval_and_stops_after_expiry(self):
        import time
        self.old_sale()
        self.assertEqual(m.track_run_once(now=int(time.time()) + 3600), 0)
        self.assertEqual(m.track_run_once(now=int(time.time()) + (m.TRACK_DAYS + 1) * 86400), 0)

    def test_shared_record_and_demand_count(self):
        a = self.old_sale()
        b = m.track_after_paid(P, {"payer": "0x2"}, m.build_track_preview(P))["tracking"]["id"]
        self.assertEqual(m.track_status(a)[1]["tracked_by"], 2)
        self.assertEqual(m.track_status(a)[1]["snapshot_count"], 1)  # second buyer does not double the record
        self.assertNotIn("current", m.track_status(b)[1])              # the new buyer bought warnings, not the finding

    def test_unreadable_day_is_no_change_and_retried_hourly(self):
        import time
        now = int(time.time())
        self.cur = verdict(flags=["can_pause"])
        tid = self.old_sale()
        self.cur = verdict("INSUFFICIENT_DATA", contract="unknown")
        self.assertEqual(m.track_run_once(now=now + 90000), 0)
        st = m.track_status(tid)[1]
        self.assertEqual((st["snapshot_count"], st["changes"]), (1, []))
        self.assertIsNotNone(st["last_read_failed"])
        self.assertEqual(m.track_run_once(now=now + 90000 + 600), 0)
        self.cur = verdict(flags=["can_pause"])
        self.assertEqual(m.track_run_once(now=now + 90000 + 3700), 1)
        self.assertEqual(m.track_status(tid)[1]["changes"], [])

    def test_expired_buyer_does_not_see_later_shared_snapshots(self):
        import json, time
        now = int(time.time())
        tid = self.old_sale()
        self.old_sale(payer="0x2")
        db = json.load(open(m.TRACK_PATH))
        db["subs"][m._track_hash(tid)]["exp"] = now + 1000
        json.dump(db, open(m.TRACK_PATH, "w"))
        self.assertEqual(m.track_run_once(now=now + 90000), 1)
        self.assertEqual(m.track_status(tid)[1]["snapshot_count"], 1)

    def test_corrupt_store_refuses_sale_and_is_not_wiped(self):
        with open(m.TRACK_PATH, "w") as fh:
            fh.write("{broken")
        with self.assertRaises(RuntimeError):
            m.build_track_preview(P)
        self.assertTrue([f for f in os.listdir(m.DATA_DIR) if f.startswith(os.path.basename(m.TRACK_PATH) + ".corrupt")])

    def test_store_failure_after_payment_is_reported(self):
        data = m.build_track_preview(P)
        orig, m._save_json = m._save_json, lambda *a: (_ for _ in ()).throw(OSError("disk full"))
        try:
            out = m.track_after_paid_safe(P, {"payer": "0x1"}, data)
        finally:
            m._save_json = orig
        self.assertIn("could not be stored", out["tracking"]["error"])
        for path in m.TRACK_ROUTES:                       # 3.127.0: nobody else can pay, although the disk was full
            self.assertEqual(m.stop_reason(path), (503, m.TRACK_STOP_NOTE))
        self.assertIsNone(m.stop_reason("/v1/token-verdict"))

    def test_status_bad_ids(self):
        self.assertEqual(m.track_status("nope")[0], 400)
        self.assertEqual(m.track_status("trk_" + "a" * 24)[0], 404)

    def test_route_registered_and_excluded_from_credit_and_pass(self):
        f = [x for x in m.FEEDS if x["path"] == "/v1/token-track"][0]
        self.assertEqual(int(f["price"]), 1000000)
        self.assertTrue(f["no_credit"] and f["no_trial"])
        self.assertIn("/v1/token-track", m.PASS_EXCLUDE)
        self.assertIsNone(m._track_validator({"token": ["0x1"]})[0])
        self.assertIsNone(m._pool_track_validator({"token": [T]})[0])
        g = [x for x in m.FEEDS if x["path"] == "/v1/pool-track"][0]
        self.assertEqual((int(g["price"]), g["no_credit"], "pool_track" in m.NO_TOKEN_KEYS), (1000000, True, True))

    # ---- 3.104.0 critical alerts
    def buy(self, p=P):
        return m.track_after_paid(p, {"payer": "0x1"}, m.build_track_preview(p))

    def test_alert_fires_once_and_shows_in_status(self):
        out = self.buy()
        self.assertNotIn("first_watch", out)
        self.assertIn("contract_upgraded", out["alerts_cover"])
        now, tid = int(time.time()), out["tracking"]["id"]
        self.assertEqual(m.track_alert_once(now + 1000), 0)
        self.probe.update({"token.impl": "0x" + "c" * 40, "token.paused": True, "liq": 3e4})
        self.assertEqual(m.track_alert_once(now + 2000), 3)
        self.assertEqual(m.track_alert_once(now + 3000), 0)
        st = m.track_status(tid)[1]
        self.assertEqual({a["kind"] for a in st["alerts"]}, {"contract_upgraded", "paused", "liquidity_drop"})
        self.assertEqual(st["monitoring"]["checked_about_every_min"], 15)

    def test_unreadable_never_alerts_and_keeps_old_value(self):
        tid = self.buy()["tracking"]["id"]
        now, good = int(time.time()), dict(self.probe)
        self.probe = {k: None for k in good}
        self.assertEqual(m.track_alert_once(now + 1000), 0)
        self.assertEqual(m.track_status(tid)[1]["alerts"], [])
        self.probe = dict(good, **{"token.owner": "0x" + "d" * 40})
        self.assertEqual(m.track_alert_once(now + 2000), 1)

    def test_unconfirmed_change_is_dropped_then_caught_later(self):
        self.buy()
        now, reads = int(time.time()), []
        good, bad = dict(self.probe), dict(self.probe, **{"token.owner": "0x" + "d" * 40})
        m.track_probe = lambda chain, target, have=None: reads.append(1) or (bad if len(reads) == 1 else good)
        self.assertEqual(m.track_alert_once(now + 1000), 0)
        m.track_probe = lambda chain, target, have=None: bad
        self.assertEqual(m.track_alert_once(now + 2000), 1)

    def test_depth_moved_to_another_pool_is_no_alert(self):
        self.buy()
        m.track_watch_target = lambda rec, data=None: {"contracts": [], "liq": {"pool": "0xq", "sides": []}}
        m.track_probe = lambda chain, target, have=None: {"liq": 9e4 if target["liq"]["pool"] == "0xq" else 100.0}
        now = int(time.time())
        self.assertEqual(m.track_alert_once(now + 1000), 0)
        self.assertEqual(m._load_json(m.TRACK_PATH)["tokens"]["bnb:" + T]["watch"]["target"]["liq"]["pool"], "0xq")

    def test_detect_rules(self):
        d = lambda old, new, hist=None: [(e["kind"], e["severity"]) for e in m.track_detect({"fields": old, "hist": hist or {}}, new, 100)]
        self.assertEqual(d({"t.owner": "0x1"}, {"t.owner": m._ZERO_ADDR}), [("owner_changed", "notice")])
        self.assertEqual(d({"t.owner": None}, {"t.owner": "0x1"}), [])
        self.assertEqual(d({"t.peg": "ok"}, {"t.peg": "watch"}), [])
        self.assertEqual(d({"t.peg": "ok"}, {"t.peg": "depeg"}), [("depeg", "critical")])
        self.assertEqual(d({"t.supply": 100}, {"t.supply": 109}, {"t.supply": [[1, 100]]}), [])
        self.assertEqual(d({"t.supply": 100}, {"t.supply": 111}, {"t.supply": [[1, 100]]}), [("large_mint", "critical")])
        self.assertEqual(d({"liq": 4000}, {"liq": 0.0}, {"liq": [[1, 4000]]}), [])  # too small to judge
        self.assertEqual(d({"liq": 9000}, {"liq": 0.0}, {"liq": [[1, 9000]]}), [("liquidity_drop", "critical")])

    def test_real_probe_reads_and_cost(self):
        calls = []

        def rpc(url, method, params, timeout=8):
            calls.append(method)
            if method == "eth_getStorageAt":
                return "0x" + ("0" * 24 + "a" * 40 if params[1] == m._PROXY_LEGACY_IMPL else "0" * 64)
            if params[0]["data"].startswith("0x5c975abb"):
                raise RuntimeError("execution reverted")
            return "0x" + hex(12)[2:].rjust(64, "0")
        orig, m._rpc = m._rpc, rpc
        try:
            r = self.saved["track_probe"]("robinhood", {"contracts": [["token", T]], "liq": None})
            self.assertEqual((r["token.impl"], r["token.admin"], r["token.supply"], r["token.paused"]),
                             ("0x" + "a" * 40, m._ZERO_ADDR, 12, None))
            calls.clear()
            self.saved["track_probe"]("robinhood", {"contracts": [["token", T]], "liq": None}, {k: v for k, v in r.items() if v is not None})
            self.assertLessEqual(len(calls), 8)
            m._rpc = lambda *a, **k: None  # an empty RPC answer is unread, not "slot is zero"
            self.assertIsNone(self.saved["track_probe"]("robinhood", {"contracts": [["token", T]], "liq": None})["token.impl"])
        finally:
            m._rpc = orig

    def test_pool_tracking_takes_the_first_chain_with_enough_money(self):
        q = m._pool_track_validator({"pool": ["eth-usdc"]})[0]
        good, seen = m.track_probe, []
        m.track_probe = lambda c, t, have=None: seen.append(c) or dict(good(c, t, have), **({"liq": 10.0} if c == "base" else {}))
        st = m.track_status(self.buy(q)["tracking"]["id"])[1]
        self.assertEqual((st["pool"], st["chain"], seen), ("ETH-USDC", "ethereum", ["base", "ethereum"]))
        m.track_probe = lambda c, t, have=None: {}
        self.refused(q)

    def test_notify_delivery_retry_and_other_buyer_window(self):
        tid = self.buy()["tracking"]["id"]
        got, ok = [], [True]
        m._track_post = lambda url, payload, key: ok[0] and (got.append(payload) or True)
        self.assertEqual(m.track_notify_set({"id": tid, "notify_url": "https://hook.example.com/x"})[0], 200)
        self.assertTrue(got.pop()["test"])
        now = int(time.time())
        self.probe["token.paused"] = True
        m.track_alert_once(now + 1000)
        ok[0] = False
        self.assertEqual(m.track_deliver_once(now + 1001), 0)
        ok[0] = True
        self.assertEqual(m.track_deliver_once(now + 1002), 0)  # waits before retrying
        self.assertEqual(m.track_deliver_once(now + 1200), 1)
        self.assertEqual(m.track_deliver_once(now + 9999), 0)
        self.assertIn("paused", got[0]["text"])
        self.assertNotIn(tid, str(got))
        self.assertNotIn("/x", str(m.track_status(tid)[1]["notify"]))
        self.assertEqual(m.track_notify_set({"id": tid, "notify_url": ""})[1]["notify"], "off")
        ok[0] = False
        self.assertEqual(m.track_notify_set({"id": tid, "notify_url": "https://hook.example.com/x"})[0], 422)
        self.assertFalse(m.track_status(tid)[1]["notify"]["on"])
        self.assertEqual(m.track_notify_set({"id": "trk_" + "a" * 24, "notify_url": "https://a.example.com"})[0], 404)

    def test_notify_changes_limited(self):
        tid = self.buy()["tracking"]["id"]
        m._track_post = lambda *a: True
        codes = [m.track_notify_set({"id": tid, "notify_url": "https://hook.example.com/"})[0] for _ in range(6)]
        self.assertEqual(codes, [200] * 5 + [429])

    def test_notify_address_rules(self):
        for bad in ("http://a.com/", "https://127.0.0.1/", "https://[::1]/", "https://2130706433/", "https://localhost/", "https://a.com:8443/",
                    "https://u:p@a.com/", "https://a.com@10.0.0.1/", "https://a.com/\r\nX: 1", "https://a.com\\@b.com/", "ftp://a.com", None, "https://0x7f.1/"):
            self.assertTrue(m.track_notify_url_ok(bad), bad)
        self.assertEqual(m.track_notify_url_ok("https://discord.com/api/webhooks/1/abc?wait=true"), "")
        orig, own = m.socket.getaddrinfo, m._own_ips
        m._own_ips = lambda: {"93.184.216.34"}
        try:
            for ips in (["127.0.0.1"], ["192.168.0.90"], ["10.0.0.1"], ["169.254.169.254"], ["100.64.0.1"], ["0.0.0.0"], ["224.0.0.1"],
                        ["93.184.216.34"], ["8.8.8.8", "192.168.0.1"], []):
                m.socket.getaddrinfo = lambda *a, _i=ips: [(2, 1, 6, "", (x, 443)) for x in _i]
                with self.assertRaises(RuntimeError):
                    m.track_public_ip("evil.example.com")
            m.socket.getaddrinfo = lambda *a: [(2, 1, 6, "", ("8.8.8.8", 443))]
            self.assertEqual(m.track_public_ip("ok.example.com"), "8.8.8.8")
        finally:
            m.socket.getaddrinfo, m._own_ips = orig, own

    # ---- 3.122.0 self-test
    def test_selftest_drill_fires_exactly_the_altered_fields(self):
        m.TRACK_SELFTEST_PATH = m.TRACK_PATH + ".selftest"
        orig = m._PinnedHTTPS, m.track_public_ip, m.TRACK_SELFTEST_ITEMS
        m._PinnedHTTPS = lambda *a: type("C", (), {"connect": lambda s: None, "close": lambda s: None})()
        m.track_public_ip = lambda h: "8.8.8.8"
        m.TRACK_SELFTEST_ITEMS = (dict(P),)
        try:
            self.assertEqual(m.track_selftest_view()["status"], "not run yet")
            res = m.track_selftest_run()
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["items"][0]["drill_alerts"], ["contract_upgraded", "large_mint", "liquidity_drop", "owner_changed", "unpaused"])
            self.assertFalse(m._load_json(m.TRACK_PATH).get("tokens"))  # a self-test is not a tracking
            good, n = m.track_probe, []
            # the owner can be read once, then no more: that alert must be reported as missing, and the test fails
            m.track_probe = lambda c, t, have=None: dict(good(c, t, have), **({"token.owner": None} if n or n.append(1) else {}))
            res = m.track_selftest_run()
            self.assertEqual((res["ok"], res["items"][0]["drill_missing"]), (False, ["owner_changed token.owner"]))
            self.main = None
            self.assertEqual(m.track_selftest_run()["items"][0]["error"], "TrackRefused")
            v = m.track_selftest_view()
            self.assertEqual((v["status"], v["runs_ok"], v["runs"]), ("FAILED", 1, 3))
        finally:
            m._PinnedHTTPS, m.track_public_ip, m.TRACK_SELFTEST_ITEMS = orig

    def test_shared_v4_address_and_unknown_quote_are_not_watched(self):
        f = self.saved["track_watch_target"]
        liq = {"pool": "0x" + "1" * 40, "quote": "WETH", "venue": "Uniswap v4", "depth_usd": 1e6}
        self.assertIsNone(f(dict(P), {"liquidity": liq})["liq"])
        self.assertIsNone(f({"chain": "robinhood", "token": T}, {"liquidity": dict(liq, venue="Uniswap v2")})["liq"])

    # ---- 3.127.0 stop switch and delivery counts
    def switch(self, answer):
        orig = m._http_get_json
        m._http_get_json = lambda url, timeout=8: answer
        try:
            m.track_switch_read()
        finally:
            m._http_get_json = orig

    def test_switch_closes_survives_restart_and_bad_answers(self):
        self.assertEqual(m.track_sales_stop(), "")
        self.switch({"open": False})
        m._TRACK_STOP.clear()                             # restart
        self.assertEqual(m.track_sales_stop(), "switch")
        for bad in ({}, [], {"open": "true"}, {"open": True, "faults_cleared_before": "now"},
                    {"open": True, "faults_cleared_before": int(time.time()) + 86400}):
            with self.assertRaises(ValueError):
                self.switch(bad)
        self.assertEqual(m.track_sales_stop(), "switch")
        self.switch({"open": True})
        self.assertEqual(m.track_sales_stop(), "")

    def test_fault_stays_until_cleared(self):
        m.track_sales_fault()
        m._TRACK_STOP.clear()
        self.switch({"open": True, "faults_cleared_before": 0})
        self.assertEqual(m.track_sales_stop(), "fault")
        self.switch({"open": True, "faults_cleared_before": int(time.time())})
        self.assertEqual(m.track_sales_stop(), "")
        self.switch({"open": False, "faults_cleared_before": int(time.time()) + 86400})     # the stop counts, the time does not
        self.assertEqual(m.track_sales_stop(), "switch")
        self.switch({"open": True, "faults_cleared_before": int(time.time())})
        m._TRACK_STOP["fault_ts"] = int(time.time()) + 5                                    # a later fault closes it again
        self.assertEqual(m.track_sales_stop(), "fault")

    def paid_request(self, during_build):
        """One paid request through the real handler, with something that happens while the answer is built."""
        settled, sent = [], []
        stubs = {"parse_payment_header": lambda h: ({"payload": {}}, 2, ""), "check_payload_matches": lambda *a: "",
                 "attach_discovery": lambda *a: None, "verify_payment": lambda *a: (True, ""), "record_sale": lambda *a: None,
                 "settle_payment": lambda *a: settled.append(1) or (True, "", {"payer": "0x" + "9" * 40})}
        orig = {k: getattr(m, k) for k in stubs}
        feed = dict(m.FEEDS_BY_PATH["/v1/token-track"], validate=lambda q: (dict(P), ""))
        build = feed["qbuilder"]
        feed["qbuilder"] = lambda params: (build(params), during_build())[0]
        h = m.Handler.__new__(m.Handler)
        h.path, h.command, h.headers = "/v1/token-track?token=" + P["token"], "GET", {}
        h.client_address = ("127.0.0.1", 1)
        h._send_json = lambda code, body, headers=None: sent.append((code, body))
        for k, v in stubs.items():
            setattr(m, k, v)
        try:
            h._handle_paid_feed(feed)
        finally:
            for k, v in orig.items():
                setattr(m, k, v)
        return sent[0][0], sent[0][1], len(settled)

    def test_stop_during_the_build_is_not_settled(self):
        code, body, settled = self.paid_request(lambda: self.switch({"open": False}))
        self.assertEqual((code, body.get("charged"), settled), (503, False, 0))

    def test_a_store_that_broke_after_the_build_is_not_settled(self):
        """3.133.0: the preview may come from the cache, so the store is tested again right before the payment is taken."""
        save, broken = m._save_json, []
        with mock.patch.object(m, "_save_json", lambda p, o: broken[0]() if broken and p == m.TRACK_PATH else save(p, o)):
            code, body, settled = self.paid_request(lambda: broken.append(mock.Mock(side_effect=OSError("disk full"))))
        self.assertEqual((code, body.get("charged"), settled), (503, False, 0))
        self.assertEqual(m.track_sales_stop(), "")               # nobody lost money, so the sale stays open

    def test_open_sale_is_settled_and_stored(self):
        code, body, settled = self.paid_request(lambda: None)
        self.assertEqual((code, settled), (200, 1))
        self.assertTrue(body["data"]["tracking"]["id"].startswith("trk_"))

    def test_stopped_sale_keeps_sold_trackings_and_counts_them(self):
        own = sorted(m.SELF_WALLETS)[0]
        tid = m.track_after_paid(P, {"payer": "0x" + "9" * 40}, m.build_track_preview(P))["tracking"]["id"]
        m.track_after_paid(P, {"payer": own}, m.build_track_preview(P))
        m.track_sales_fault()
        v = m.track_sales_view()
        self.assertEqual((v["for_sale"], v["stopped_by"], v["paid_but_not_stored"]), (False, "fault", 1))
        self.assertEqual([(v[k]["started"], v[k]["status_opened"]) for k in ("outside", "own_test")], [(1, 0), (1, 0)])
        self.assertEqual(m.track_status_seen(tid)[0], 200)
        self.assertEqual(m.track_status_seen("trk_" + "x" * 24)[0], 404)
        v = m.track_sales_view()
        self.assertEqual([v[k]["status_opened"] for k in ("outside", "own_test")], [1, 0])
        self.assertNotIn(tid, json.dumps(v))


if __name__ == "__main__":
    unittest.main()
