import importlib.util, os, sys, tempfile, unittest

os.environ["TG_BOT_DIR"] = tempfile.mkdtemp()
os.environ["TELEGRAM_BOT_TOKEN"] = "x"
os.environ["TG_PAID"] = "1"
spec = importlib.util.spec_from_file_location("tg", os.path.join(os.path.dirname(__file__), "..", "tg_alert_bot.py"))
tg = importlib.util.module_from_spec(spec); spec.loader.exec_module(tg)


class T(unittest.TestCase):
    def setUp(self):
        self.sent = []
        tg.send = lambda chat, text, **kw: (self.sent.append((chat, text)) or {})
        tg.api = lambda m, **p: {"username": "adbot"} if m == "getMe" else "https://t.me/$inv" if m == "createInvoiceLink" else {}

    def msg(self, text=None, uid=5, **kw):
        m = {"chat": {"id": uid, "type": "private"}, "from": {"id": uid}}
        if text: m["text"] = text
        m.update(kw); return m

    def test_lifecycle_messages_once(self):
        s = tg.load(); t = 1_000_000
        s["users"] = {"1": {"chat": 1, "until": t + 3600, "trial": True, "joined": t - 2 * 86400},
                      "2": {"chat": 2, "until": t - 7 * 3600, "paid_n": 1, "joined": t - 40 * 86400},
                      "3": {"chat": 3, "until": t + 20 * 86400, "paid_n": 1, "joined": t - 8 * 86400}}
        s["queue"] = [{"t": t - 100, "text": "depeg X\nmore", "sent": True}]
        tg.lifecycle(s, t); tg.lifecycle(s, t + 60)
        got = {c: x for c, x in self.sent}
        self.assertEqual(len(self.sent), 3)
        self.assertIn("ends within a day", got[1]); self.assertIn("not renewed", got[2]); self.assertIn("1 alerts", got[3])

    def test_private_question_is_saved_and_answered_by_the_owner_only(self):
        s = tg.load(); tg.ADMIN = "99"
        try:
            tg.handle_message(s, self.msg("I paid but got nothing", uid=5), 1000)
            self.assertEqual({k: s["asks"]["1"][k] for k in ("uid", "t", "text")}, {"uid": "5", "t": 1000, "text": "I paid but got nothing"})
            self.assertEqual([c for c, _ in self.sent], [5, "99"])
            self.assertIn(tg.SUPPORT_MAIL, self.sent[0][1])
            self.sent.clear()
            for text in ("/open", "/answer 1 hi", "/done 1"):                 # a stranger gets nowhere
                tg.handle_message(s, self.msg(text, uid=6), 1001)
            self.assertTrue(all("Unknown command" in x for _, x in self.sent)); self.assertIn("1", s["asks"])
            tg.handle_message(s, self.msg("/open", uid=99), 1002)
            self.assertIn("I paid but got nothing", self.sent[-1][1])
            tg.handle_message(s, self.msg("a note of the owner", uid=99), 1003)
            self.assertEqual(len(s["asks"]), 1)
            tg.handle_message(s, self.msg("/answer 1", uid=99), 1004)          # no text: nothing goes out
            self.assertIn("1", s["asks"])
            ok, tg.send = tg.send, lambda chat, text, **kw: {"error": "blocked"} if chat == 5 else {}
            tg.handle_message(s, self.msg("/answer 1 hello", uid=99), 1005)
            self.assertIn("1", s["asks"])                                      # not delivered: stays open
            tg.send = ok
            tg.handle_message(s, self.msg("/answer 1 Your Stars were\nrefunded.", uid=99), 1006)
            self.assertIn((5, "Answer to your question 1:\nYour Stars were\nrefunded."), self.sent)
            self.assertEqual(s["asks"], {})
        finally:
            tg.ADMIN = ""

    def test_questions_are_limited_kept_private_and_not_taken_from_groups(self):
        import json
        s = tg.load()
        for i in range(7):
            tg.handle_message(s, self.msg("secret text %d " % i + "x" * 3000), 1000)
        self.assertEqual((len(s["asks"]), max(len(a["text"]) for a in s["asks"].values())), (tg.ASK_PER_USER, tg.ASK_CHARS))
        self.assertIn("not saved", self.sent[-1][1])
        g = self.msg("just chatting"); g["chat"] = {"id": -7, "type": "group"}
        tg.handle_message(s, g, 1000)
        tg.handle_message(s, self.msg(uid=8, photo=[1]), 1000)
        self.assertIn("only read text", self.sent[-1][1])
        self.assertEqual(len(s["asks"]), tg.ASK_PER_USER)
        os.makedirs(tg.DIR, exist_ok=True); tg.write_status(s)
        with open(tg.STATUS_F) as f:
            raw = f.read()
        self.assertEqual(json.loads(raw)["questions_open"], tg.ASK_PER_USER); self.assertNotIn("secret", raw)
        tg.handle_message(s, self.msg("later"), 1001 + tg.ASK_DAYS * 86400)    # old ones are thrown away
        self.assertEqual([a["text"] for a in s["asks"].values()], ["later"])

    def test_token_never_reaches_the_log(self):
        import contextlib, io, subprocess
        tok = "123456789:AAsecretSECRET_x-1"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            tg.log("URL can't contain control characters. '/bot%s /getMyName'" % tok)          # any token, also one with a typo in the middle
        self.assertNotIn("secret", out.getvalue())
        def start(value, code="import tg_alert_bot as t; print(repr(t.TOKEN)); print(t.main() if t.TOKEN != '%s' else 'go')" % tok):
            env = dict(os.environ, TELEGRAM_BOT_TOKEN=value, TG_BOT_DIR=tempfile.mkdtemp())
            return subprocess.run([sys.executable, "-c", code], cwd=os.path.dirname(os.path.abspath(tg.__file__)), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout.decode()
        for ok in (tok, tok + " ", " " + tok + "\n", "'%s'" % tok, '"%s"' % tok):
            self.assertTrue(start(ok).strip().endswith("go"), ok)
        for bad in ("", "PASTE_THE_NEW_TOKEN", tok.replace("secret", " ")):                     # stops with a word that /health can show
            self.assertIn("\nTokenShapeError: ", start(bad)); self.assertTrue(start(bad).strip().endswith("2"))

    def test_unknown_report_chain_never_calls_the_server(self):
        real = tg.token_check
        tg.token_check = lambda *a: self.fail("called in the main loop")
        try:
            tg.handle_message(tg.load(), self.msg("/start rep-foo-xxxx"), 1000)
            tg.handle_message(tg.load(), self.msg("/start rep-foo-0x" + "a" * 40), 1000)
        finally:
            tg.token_check = real
        self.assertTrue(all("no full report" in x for _, x in self.sent))

    def test_checkout_refuses_a_closed_chain(self):
        got = []
        tg.api = lambda m, **p: got.append((m, p["ok"]))
        for payload in ("rep:base:0x1", "rep:bnb:0x1", "sub30", "rep"):
            tg.handle_update(tg.load(), {"pre_checkout_query": {"id": "1", "invoice_payload": payload}})
        self.assertEqual([ok for _, ok in got], [False, True, True, False])

    def test_lock_of_another_program_does_not_stop_the_bot(self):
        import subprocess
        os.makedirs(tg.DIR, exist_ok=True)
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"]); q = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "tg_alert_bot.py"])
        try:
            for pid, free in ((p.pid, True), (q.pid, False)):
                with open(tg.LOCK_F, "w") as f:
                    f.write(str(pid))
                self.assertEqual(tg.acquire_lock(), free)
        finally:
            p.kill(); q.kill(); p.wait(); q.wait(); os.remove(tg.LOCK_F)

    def test_loop_saves_before_telegram_forgets(self):
        class Stop(BaseException):
            pass
        calls = []
        def api(m, **p):
            if m == "getUpdates":
                calls.append(p["offset"])
                if len(calls) == 1:
                    return [{"update_id": 7, "message": self.msg("where is my refund")}, {"update_id": 8, "message": {"broken": 1}}]
                with open(tg.STATE_F) as f:
                    calls.append(f.read())
                raise Stop()
            return {"username": "adbot"}
        old, tg.api, tg.TOKEN = tg.TOKEN, api, "123456:" + "A" * 20
        zz, tg.time.sleep = tg.time.sleep, lambda x: None
        try:
            with self.assertRaises(Stop):
                tg.main()
        finally:
            tg.TOKEN = old; tg.time.sleep = zz
            for f in (tg.LOCK_F, tg.STATE_F):
                os.path.exists(f) and os.remove(f)
        self.assertEqual(calls[1], 9); self.assertIn("where is my refund", calls[2])

    def test_paysupport_promises_only_what_works(self):
        tg.handle_message(tg.load(), self.msg("/paysupport"), 1000)
        self.assertIn(tg.SUPPORT_MAIL, self.sent[-1][1]); self.assertIn("Telegram id 5", self.sent[-1][1])

    def test_no_payment_link_unless_paid_on(self):
        tg.PAID = False
        try:
            tg.handle_message(tg.load(), self.msg("/subscribe"), 1000)
        finally:
            tg.PAID = True
        self.assertIn("not open yet", self.sent[-1][1])
        self.assertNotIn("t.me", self.sent[-1][1])

    def test_referral_bonus_once(self):
        s = tg.load(); tg.BOTNAME = lambda: "adbot"
        tg.handle_message(s, self.msg("/start", uid=7), 1000)
        tg.handle_message(s, self.msg("/start ref_7", uid=8), 1000)
        tg.handle_message(s, self.msg("/trial", uid=8), 1000)
        self.assertEqual(s["users"]["8"]["until"], 1000 + 6 * 86400)
        self.assertEqual(s["users"]["7"]["until"], 1000 + 3 * 86400)
        tg.handle_message(s, self.msg("/trial", uid=8), 2000)   # trial can't be claimed twice
        self.assertEqual(s["users"]["7"]["refs"], 1)
        tg.handle_message(s, self.msg("/start ref_8", uid=7), 3000)  # existing user can't be invited
        self.assertNotIn("ref", s["users"]["7"])

    def _report_env(self, verdict, send_error=False):
        import io, json
        class R(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): pass
        self.refunds = []
        tg.urllib.request.urlopen = lambda req, timeout=0: R(json.dumps(verdict).encode())
        tg.api = lambda m, **p: (self.refunds.append(p) or {}) if m == "refundStarPayment" else {}
        self.addCleanup(setattr, tg, "token_check", tg.token_check)
        tg.token_check = lambda token, who: (200, {"trade": "A test sale worked."})
        tg.send = lambda chat, text, **kw: (self.sent.append((chat, text)) or ({"error": "blocked"} if send_error else {}))
        while not tg.REP_DONE.empty(): tg.REP_DONE.get()

    GOOD = {"answer": {"decision": "CAUTION", "confidence": 0.8, "reason": "x", "symbol": "AB"}, "query": {"chain": "base"},
            "dimensions": {"contract": {"level": "low", "why": "ok"}}, "factors": {"pool_depth_usd": 12345}, "not_checked": ["holders"]}
    ORDER = {"uid": "9", "chat": 9, "payload": "rep:base:0x" + "a" * 40, "t": 1000, "charge": "c1"}

    def test_report_delivered(self):
        self._report_env(self.GOOD)
        tg.deliver_report(dict(self.ORDER))
        self.assertEqual(tg.REP_DONE.get(), ("c1", "delivered", "9")); self.assertEqual(self.refunds, [])
        self.assertIn("$12,345", self.sent[0][1]); self.assertIn("A test sale worked.", self.sent[0][1])

    def test_report_refunded_when_telegram_refuses(self):
        self._report_env(self.GOOD, send_error=True)
        tg.deliver_report(dict(self.ORDER))
        self.assertEqual(tg.REP_DONE.get(), ("c1", "refunded", "9")); self.assertEqual(self.refunds[0]["telegram_payment_charge_id"], "c1")

    def test_report_refunded_when_insufficient_data(self):
        self._report_env({"answer": {"decision": "INSUFFICIENT_DATA"}})
        tg.deliver_report(dict(self.ORDER))
        self.assertEqual(tg.REP_DONE.get(), ("c1", "refunded", "9")); self.assertEqual(len(self.refunds), 1)
        d = {"decision": "INSUFFICIENT_DATA", "chain": "base", "token": "0x" + "a" * 40, "url": "u"}
        self.assertNotIn("Full report", str(tg.check_buttons(d)))

    def test_report_only_on_tested_chains(self):
        s = tg.load(); calls = []
        tg.api = lambda m, **p: (calls.append((m, p)) or {})
        sol = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
        old = dict(tg.REPORT_CHAINS); self.addCleanup(lambda: (tg.REPORT_CHAINS.clear(), tg.REPORT_CHAINS.update(old)))
        tg.desk = lambda path, who, form=None: (200, {"chain": "robinhood" if "0x" in path else "solana", "decision": "CAUTION", "accuracy_tested": False})
        for chain, tok in (("solana", sol), ("robinhood", "0x" + "a" * 40)):
            d = {"decision": "CAUTION", "chain": chain, "token": tok, "url": "u", "label": "Caution"}
            self.assertNotIn("Full report", str(tg.check_buttons(d)))
            self.assertIn("untested", tg.check_text(d))
            tg.handle_message(s, self.msg("/start rep-%s-%s" % (chain, tok), uid=9), 1000)
        self.assertEqual([m for m, p in calls if m == "sendInvoice"], [])
        for chain in ("bnb",):
            d = {"decision": "CAUTION", "chain": chain, "token": "0x" + "a" * 40, "url": "u", "label": "Caution"}
            self.assertIn("Full report", str(tg.check_buttons(d)))
            self.assertNotIn("untested", tg.check_text(d))

    def test_server_opens_and_closes_a_chain(self):
        s = tg.load(); calls = []
        old = dict(tg.REPORT_CHAINS); self.addCleanup(lambda: (tg.REPORT_CHAINS.clear(), tg.REPORT_CHAINS.update(old)))
        tg.api = lambda m, **p: (calls.append((m, p)) or {})
        ton = "EQAvlWFDxGF2lXm67y4yzC17wYKD9A0guwPkMs1gOsM__NOT"
        tg.desk = lambda path, who, form=None: (200, {"chain": "ton", "decision": "CAUTION", "accuracy_tested": True})
        tg.handle_message(s, self.msg("/start rep-ton-" + ton, uid=9), 1000)
        self.assertEqual([m for m, p in calls if m == "sendInvoice"], [])            # not known yet; the server is never asked from the main loop
        tg.token_check(ton, "x")                                                     # what a free check does
        tg.handle_message(s, self.msg("/start rep-ton-" + ton, uid=9), 1000)
        self.assertEqual([p["payload"] for m, p in calls if m == "sendInvoice"], ["rep:ton:" + ton])
        self.assertEqual(tg.TOKEN_RE.search("look at %s now" % ton).group(1), ton)
        tg.desk = lambda path, who, form=None: (200, {"chain": "bnb", "decision": "CAUTION", "accuracy_tested": False})
        tg.token_check("0x" + "a" * 40, "x")
        self.assertFalse(tg.report_open("bnb"))

    def test_open_order_retried_after_restart_and_flow(self):
        s = tg.load(); calls = []
        tg.api = lambda m, **p: (calls.append((m, p)) or {})
        tg.handle_message(s, self.msg("/start rep-bnb-0x" + "a" * 40, uid=9), 1000)
        inv = [p for m, p in calls if m == "sendInvoice"][0]
        self.assertEqual((inv["currency"], inv["prices"][0]["amount"], inv["provider_token"]), ("XTR", tg.REPORT_PRICE, ""))
        tg.handle_message(s, self.msg("/start rep-bnb-bad;rm", uid=9), 1001)
        self.assertEqual(len([1 for m, p in calls if m == "sendInvoice"]), 1)
        got = []
        class P:
            def submit(self, f, *a): got.append(a)
        old, tg.POOL = tg.POOL, P()
        try:
            pay = {"invoice_payload": inv["payload"], "total_amount": 40, "telegram_payment_charge_id": "c7"}
            tg.handle_message(s, self.msg(uid=9, successful_payment=pay), 1002)
            tg.handle_message(s, self.msg(uid=9, successful_payment=pay), 1003)   # redelivered: one order
            self.assertEqual(len(got), 1); self.assertIn("c7", s["orders"])
            tg._REP_BUSY.clear()                                                  # bot restarted before delivery
            for o in s["orders"].values(): o.pop("started", None)
            tg.report_orders(s, 1004)
            self.assertEqual(len(got), 2)
            tg._REP_BUSY.clear(); tg.REP_DONE.put(("c7", "delivered", "9")); tg.report_orders(s, 1005)
            self.assertEqual(s["orders"], {}); self.assertEqual(s["stats"]["reports"], 1)
        finally:
            tg.POOL = old
        self.assertEqual(s["users"]["9"].get("paid_n", 0), 0)

    def test_customer_counts_leave_out_test_ids(self):
        import json
        tg.IGNORE.add("7")
        s = tg.load()
        s["users"] = {"7": {"chat": 7, "until": 0, "trial": True, "paid_n": 1}, "8": {"chat": 8, "until": 5e9, "trial": True, "paid_n": 1}, "9": {"chat": 9, "until": 0}}
        tg.api = lambda m, **p: {}
        tg.write_status(s)
        d = json.load(open(tg.STATUS_F))
        tg.IGNORE.discard("7")
        self.assertEqual((d["customers"], d["trials"], d["subscribers"], d["subscribers_active"]), (2, 1, 1, 1))
        tg.handle_message(s, self.msg("/myid", uid=8), 1)
        self.assertIn("8", self.sent[-1][1])

    def test_profile_sets_only_what_differs_and_never_raises(self):
        calls = []
        have = {"getMyName": {"name": "Token Check & Crypto Alerts"}}
        def api(m, **p):
            calls.append(m)
            if m == "setMyDescription":
                raise RuntimeError("flood")
            return have.get(m, {})
        tg.api = api
        tg.set_profile()                     # name equal: skipped; description refused: no exception
        self.assertNotIn("setMyName", calls)
        self.assertIn("setMyShortDescription", calls); self.assertIn("setMyDescription", calls)
        self.assertLessEqual(len(tg.PROFILE["Name"]["name"]), 64)
        self.assertLessEqual(len(tg.PROFILE["ShortDescription"]["short_description"]), 120)
        d = tg.PROFILE["Description"]["description"]
        self.assertLessEqual(len(d), 512)
        self.assertFalse(any(w in d.lower() for w in ("safe", "scam", "rug")))

    def test_depeg(self):
        d = {"peggedAssets": [{"symbol": "AAA", "pegType": "peggedUSD", "price": 0.95, "circulating": {"peggedUSD": 5e8}},
                              {"symbol": "SML", "pegType": "peggedUSD", "price": 0.5, "circulating": {"peggedUSD": 1e6}},
                              {"symbol": "OK", "pegType": "peggedUSD", "price": 1.001, "circulating": {"peggedUSD": 9e9}},
                              {"symbol": "EUR", "pegType": "peggedEUR", "price": 1.1, "circulating": {"peggedEUR": 9e9}}]}
        a = tg.detect_depeg(d)
        self.assertEqual([x["key"] for x in a], ["depeg:AAA"])
        self.assertEqual(tg.detect_depeg(None), [])

    def test_funding(self):
        prem = [{"symbol": "BTCUSDT", "lastFundingRate": "0.0005"}, {"symbol": "XUSDT", "lastFundingRate": "0.003"},
                {"symbol": "THINUSDT", "lastFundingRate": "0.01"}, {"symbol": "BTCUSD", "lastFundingRate": "0.5"}]
        tick = [{"symbol": "BTCUSDT", "quoteVolume": "9e9"}, {"symbol": "XUSDT", "quoteVolume": "1e8"}, {"symbol": "THINUSDT", "quoteVolume": "1e5"}]
        a = tg.detect_funding(prem, tick, {})
        self.assertEqual([x["key"] for x in a], ["fund:XUSDT"])  # BTC 54%/yr below 100, thin and non-USDT skipped
        a = tg.detect_funding(prem, tick, {"XUSDT": 1})  # 1h interval: 8x annualised
        self.assertEqual(len(a), 1)

    def test_fng(self):
        d = {"data": [{"value": "12", "value_classification": "Extreme Fear"}]}
        self.assertEqual(tg.detect_fng(d, None)[0], [])          # first run: no alert
        a, z = tg.detect_fng(d, "Fear"); self.assertEqual(len(a), 1); self.assertEqual(z, "Extreme Fear")
        self.assertEqual(tg.detect_fng(None, "Fear"), ([], "Fear"))

    def test_trial_and_payment(self):
        s = tg.load()
        tg.handle_message(s, self.msg("/trial"), t=1000)
        self.assertTrue(tg.active(s["users"]["5"], 1001))
        tg.handle_message(s, self.msg("/trial"), t=2000)
        self.assertIn("already used", self.sent[-1][1])
        tg.handle_message(s, self.msg(successful_payment={"total_amount": 150, "subscription_expiration_date": 9999999, "telegram_payment_charge_id": "c1"}), t=3000)
        self.assertEqual(s["users"]["5"]["until"], 9999999)
        self.assertEqual(s["stats"]["stars"], 150)
        self.assertTrue(os.path.exists(tg.LEDGER_F))

    def test_alert_delivery_cooldown_and_paywall(self):
        s = tg.load()
        s["users"] = {"1": {"chat": 1, "until": 5000}, "2": {"chat": 2, "until": 10}, "3": {"chat": 3, "until": 5000, "muted": True}}
        al = [{"key": "k", "cool": 3600, "text": "hello"}]
        tg.deliver(s, al, t=1000); tg.deliver(s, al, t=1100)
        self.assertEqual([c for c, _ in self.sent], [1])  # only active unmuted, once (cooldown)
        self.assertIn("not financial advice", self.sent[0][1])

    def test_subscribe_link_and_nonprivate_ignored(self):
        s = tg.load()
        tg.handle_message(s, self.msg("/subscribe"))
        self.assertIn("t.me", self.sent[-1][1])
        n = len(self.sent)
        tg.handle_message(s, {"chat": {"id": 9, "type": "group"}, "from": {"id": 9}, "text": "/start"})
        self.assertEqual(len(self.sent), n)

    def test_digest_once_a_day(self):
        s = tg.load(); s["users"] = {"1": {"chat": 1, "until": 10**10}}
        g = {"fng": {"data": [{"value": "50", "value_classification": "Neutral"}]}}
        t = 1766000000 // 86400 * 86400 + 8 * 3600
        tg.maybe_digest(s, g, t); tg.maybe_digest(s, g, t + 60)
        self.assertEqual(len(self.sent), 1)

    def test_redelivered_payment_booked_once(self):
        s = tg.load()
        pay = self.msg(successful_payment={"total_amount": 150, "subscription_expiration_date": 9999999, "telegram_payment_charge_id": "c9"})
        tg.handle_message(s, pay, t=3000); tg.handle_message(s, pay, t=3001)
        self.assertEqual(s["stats"]["stars"], 150)

    def test_free_channel_retries_after_failed_send(self):
        tg.CHANNEL = "@c"
        s = tg.load(); s["queue"] = [{"t": 0, "text": "x", "sent": False}]
        tg.send = lambda chat, text, **kw: {"error": "boom"}
        tg.free_channel_flush(s, t=10 ** 6)
        self.assertFalse(s["queue"][0]["sent"])
        tg.send = lambda chat, text, **kw: {}
        tg.free_channel_flush(s, t=10 ** 6)
        self.assertTrue(s["queue"][0]["sent"])


if __name__ == "__main__":
    unittest.main()
