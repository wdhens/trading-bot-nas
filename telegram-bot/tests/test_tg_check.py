"""Token check in chats and loan warnings."""
import importlib.util, os, tempfile, unittest

os.environ["TG_BOT_DIR"] = tempfile.mkdtemp()
os.environ["TELEGRAM_BOT_TOKEN"] = "x"
os.environ["TG_PAID"] = "1"
spec = importlib.util.spec_from_file_location("tgc", os.path.join(os.path.dirname(__file__), "..", "tg_alert_bot.py"))
tg = importlib.util.module_from_spec(spec); spec.loader.exec_module(tg)

BONK = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
EVM = "0x" + "ab" * 20
RES = {"decision": "CAUTION", "label": "Caution", "meaning": "m", "reason": "contract: active_owner", "symbol": "t.me/x @bob",
       "chain": "base", "token": EVM, "trade": None, "url": "https://h/check/token/base/" + EVM}


class Now:
    def submit(self, f, *a): f(*a)


class T(unittest.TestCase):
    def setUp(self):
        self.sent, self.api, self.asked = [], [], []
        tg.POOL = Now()
        tg._ANSWERED.clear(); tg._REPEATS.clear(); tg._BOTNAME[:] = ["DeskBot"]
        self.reply = (200, dict(RES))
        tg.send = lambda chat, text, **kw: (self.sent.append((chat, text)) or {})
        tg.api = lambda m, **p: self.api.append((m, p)) or {}
        tg.desk = lambda path, who, form=None: (self.asked.append((path, who, form)) or self.reply)
        self.s = {"users": {}, "stats": {}, "groups": {}, "queue": [], "cool": {}}

    def say(self, text, typ="supergroup", chat=-5, uid=9, t=1000, **frm):
        tg.handle_update(self.s, {"message": {"message_id": 1, "chat": {"id": chat, "type": typ}, "from": dict({"id": uid}, **frm), "text": text}}, t)

    def test_group(self):
        self.say("/check " + BONK)
        self.assertIn("chain=auto", self.asked[0][0]); self.assertEqual(self.asked[0][1], "tg--5")
        self.assertEqual(self.sent[0][0], -5)
        txt = self.sent[0][1]
        self.assertNotIn("t.me", txt); self.assertNotIn("@", txt); self.assertIn("did not simulate", txt); self.assertIn("not a safety guarantee", txt)
        self.assertEqual(self.s["users"], {})                       # nobody in a group is stored

    def test_group_silence(self):
        for x in ("hello", "buy " + EVM + " now", "/check@OtherBot " + EVM, "/start", "0x1234"):
            self.say(x)
        self.assertEqual((self.sent, self.asked), ([], []))
        self.reply = (200, dict(RES, decision="NO_CONTRACT"))
        self.say(EVM); self.assertEqual(self.sent, [])              # a shared wallet address gets no answer
        self.say("/check " + EVM); self.assertEqual(len(self.sent), 1)

    def test_flood_guard(self):
        self.say(EVM); self.say(EVM, t=1100); self.assertEqual(len(self.sent), 1)
        self.say(EVM, t=1700); self.assertEqual(len(self.sent), 2)
        for i in range(30):
            self.say("/check " + EVM, t=1701)
        self.assertEqual(len(self.sent), tg.GROUP_HOURLY)

    def test_find_token(self):
        f = lambda x: (tg.TOKEN_RE.search(x) or [None])[0]
        self.assertEqual(f("/check 0x2::sui::SUI"), "0x2::sui::SUI")
        self.assertEqual(f("/check https://x.io/token/" + EVM), EVM)
        self.assertIsNone(f("0x" + "ab" * 32))                      # a transaction hash is not a token

    def test_inline_and_joining(self):
        tg.handle_update(self.s, {"inline_query": {"id": "q", "from": {"id": 9}, "query": EVM}}, 1000)
        self.assertEqual(self.api[0][0], "answerInlineQuery")
        tg.handle_update(self.s, {"inline_query": {"id": "q", "from": {"id": 9}, "query": "0xab"}}, 1000)
        self.assertEqual(len(self.api), 1)
        up = lambda st: {"my_chat_member": {"chat": {"id": -5, "type": "group"}, "new_chat_member": {"status": st}}}
        for st in ("member", "administrator"):
            tg.handle_update(self.s, up(st), 1000)
        self.assertEqual((len(self.sent), list(self.s["groups"])), (1, ["-5"]))     # one hello, not one per change
        tg.handle_update(self.s, up("left"), 1000); self.assertEqual(self.s["groups"], {})

    def watch(self, *falls, t=1000, **kw):
        for i, f in enumerate(falls):
            d = None if f == "fail" else dict({"label": "x", "fall_pct": f, "where": "Aave on base", "liquidatable_now": [], "partial": False}, **kw)
            tg.watch_result(self.s, "9", EVM, d, t + i * 3600)

    def test_watch(self):
        self.reply = (0, {})
        self.say("/watch " + EVM, "private", 9)
        self.assertIn("/trial", self.sent[-1][1])
        self.s["users"]["9"]["until"] = 10 ** 9
        self.say("/watch not-an-address", "private", 9); self.assertIn("seed phrase", self.sent[-1][1])
        self.say("/watch " + EVM, "private", 9)
        self.assertEqual(self.asked[-1], ("/check/wallet", "tg-watch", {"address": EVM, "format": "json"}))
        self.sent.clear()
        self.watch(30.0, 28.0); self.assertEqual(len(self.sent), 1)                 # first reading only
        self.watch(18.0, 17.0, 9.0, 11.0, 4.0)
        self.assertEqual(sum("LOAN WARNING" in x for _, x in self.sent), 3)         # 20, 10 and 5; 11.0 is too close to call better
        self.watch(40.0); self.assertIn("More room", self.sent[-1][1])
        self.watch(None, liquidatable_now=["Aave on base"]); self.assertIn("right now", self.sent[-1][1])
        self.say("/unwatch", "private", 9); self.assertEqual(self.s["users"]["9"]["watch"], [])

    def test_watch_never_silently_blind(self):
        self.s["users"]["9"] = {"chat": 9, "until": 10 ** 9, "watch": [{"a": EVM, "t": 0, "lvl": 2, "said": 1000}]}
        self.watch("fail", "fail", "fail", "fail"); self.assertEqual(len(self.sent), 1); self.assertIn("cannot warn", self.sent[0][1])
        self.watch(None, t=9000, partial=True); self.assertEqual(self.s["users"]["9"]["watch"][0]["lvl"], 2)     # half a reading is no all-clear
        self.watch(8.0, t=20000); self.assertEqual(len(self.sent), 2)
        self.s["users"]["9"]["until"] = 5
        tg.watch_schedule(self.s, 30000); tg.watch_schedule(self.s, 40000)
        self.assertEqual(len(self.sent), 3); self.assertIn("paused", self.sent[-1][1])

    def test_status_file_has_no_ids(self):
        import json
        tg._ME.clear(); tg.api = lambda m, **p: {"username": "DeskBot", "supports_inline_queries": True}
        self.s["users"]["987654"] = {"chat": 987654, "until": 0, "watch": [{"a": EVM, "t": 0}]}
        self.s["groups"]["-123456"] = 1
        tg.write_status(self.s, "getUpdates: Conflict: terminated by other getUpdates request")
        raw = open(tg.STATUS_F).read(); d = json.loads(raw)
        self.assertEqual((d["username"], d["inline"], d["groups"], d["error"]), ("DeskBot", True, 1, "conflict"))
        for x in ("987654", "123456", EVM):
            self.assertNotIn(x, raw)

    def test_lifecycle_survives_a_failing_link_and_a_late_renewal(self):
        day = 86400
        u = self.s["users"]["9"] = {"chat": 9, "until": 10 * day, "joined": 9 * day}
        def broken(m, **p): raise RuntimeError("createInvoiceLink: down")
        ok, tg.api = tg.api, broken
        tg.lifecycle(self.s, 10 * day - 100); self.assertEqual(self.sent, [])       # no link: nothing sent, nothing lost
        tg.api = lambda m, **p: "https://t.me/$x"
        tg.lifecycle(self.s, 10 * day - 90); tg.lifecycle(self.s, 10 * day - 80)
        self.assertEqual(len(self.sent), 1); self.assertIn("https://t.me/$x", self.sent[0][1])
        u["paid_n"] = 1
        tg.lifecycle(self.s, 10 * day + 60); self.assertEqual(len(self.sent), 1)    # the renewal may still be on its way
        tg.lifecycle(self.s, 10 * day + tg.RENEW_GRACE); self.assertEqual(len(self.sent), 2)

    def test_schedule_one_at_a_time(self):
        self.reply = (200, {"label": "healthy"})
        self.s["users"] = {str(i): {"chat": i, "until": 10 ** 9, "watch": [{"a": EVM, "t": i}]} for i in (2, 1)}
        tg.watch_schedule(self.s, 5000); self.assertEqual(len(self.asked), 1)
        self.assertEqual([self.s["users"][k]["watch"][0]["t"] for k in ("1", "2")], [5000, 2])


if __name__ == "__main__":
    unittest.main()
