"""3.131.0: one status word from the updater, a log that is packed instead of stopped, and names and chains kept in the payment header."""
import base64, glob, gzip, importlib.util, json, os, tempfile, time, unittest
from unittest import mock

from test_pay_server import m

spec = importlib.util.spec_from_file_location("tick_3131", os.path.join(os.path.dirname(m.__file__), "pay_tick.py"))
tick = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tick)
NOW = 1_800_000_000


class AuxCheck(unittest.TestCase):
    def word(self, **ages):
        with tempfile.TemporaryDirectory() as d:
            for name, age in ages.items():
                p = os.path.join(d, "trading-bot-%s.txt" % name)
                with open(p, "w") as f:
                    f.write("balance 123.45 secret text")
                os.utime(p, (NOW - age, NOW - age))
            with mock.patch.dict(os.environ, {"AUX_STATUS_DIR": d}):
                return tick.aux_check(NOW)

    def test_words(self):
        self.assertEqual(self.word(OK=300), "ok")
        self.assertEqual(self.word(OK=300, ALERT=47 * 3600), "look")
        self.assertEqual(self.word(OK=300, ALERT=49 * 3600), "ok")
        for ages in ({}, {"OK": 3700}, {"OK": -600}, {"OK": 300, "ALERT": -600}):
            self.assertEqual(self.word(**ages), "unknown", ages)

    def test_folder_of_the_newest_package(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {}):
            os.environ.pop("AUX_STATUS_DIR", None)
            for name, age in (("old", 900), ("new", 100)):
                os.makedirs(os.path.join(d, name))
                p = os.path.join(d, name, "trading-bot-nas.tgz")
                open(p, "w").close()
                os.utime(p, (NOW - age, NOW - age))
            p = os.path.join(d, "old", "trading-bot-OK.txt")
            open(p, "w").close()
            os.utime(p, (NOW, NOW))
            pat = (os.path.join(d, "*", "trading-bot-nas.tgz"),)
            self.assertEqual(tick.aux_check(NOW, pat), "unknown")
            os.rename(p, os.path.join(d, "new", "trading-bot-OK.txt"))
            self.assertEqual(tick.aux_check(NOW, pat), "ok")
            self.assertEqual(tick.aux_check(NOW, (os.path.join(d, "none", "*.tgz"),)), "unknown")

    def test_server_shows_only_a_fresh_known_word(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "TG_STATUS_PATH", os.path.join(d, "telegram-bot", "status.json")):
            self.assertEqual(m.aux_check(NOW), "unknown")
            for stored, want in ((["ok", NOW - 300], "ok"), (["look", NOW - 300], "look"), (["ok", NOW - 1300], "unknown"), (["ok", NOW + 300], "unknown"),
                                 (["balance 12", NOW], "unknown"), ("ok", "unknown"), (None, "unknown"), (["ok", "x"], "unknown"), ([[], NOW], "unknown")):
                with open(os.path.join(d, "pay_state.json"), "w") as f:
                    json.dump({"aux_check": stored}, f)
                self.assertEqual(m.aux_check(NOW), want, stored)
            with open(os.path.join(d, "pay_state.json"), "w") as f:
                f.write("[")
            self.assertEqual(m.aux_check(NOW), "unknown")


class VerdictLog(unittest.TestCase):
    def test_full_log_is_packed_and_goes_on(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "VERDICT_LOG_PATH", os.path.join(d, "history", "v.jsonl")), \
                mock.patch.object(m, "VERDICT_LOG_MAX", 60), mock.patch.dict(m._VERDICT_PACK, {"next": 0.0}):
            for i in range(3):
                m.verdict_log({"n": i, "pad": "x" * 40})
            packed = glob.glob(os.path.join(d, "history", "*.gz"))
            old = [json.loads(x)["n"] for p in packed for x in gzip.open(p, "rt")]
            with open(m.VERDICT_LOG_PATH) as f:
                new = [json.loads(x)["n"] for x in f]
            self.assertEqual(sorted(old + new), [0, 1, 2])
            self.assertTrue(packed)
            self.assertEqual(glob.glob(os.path.join(d, "history", "*.tmp")), [])

    def test_a_failed_pack_loses_nothing_and_waits(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "VERDICT_LOG_PATH", os.path.join(d, "v.jsonl")), \
                mock.patch.object(m, "VERDICT_LOG_MAX", 10), mock.patch.dict(m._VERDICT_PACK, {"next": 0.0}):
            m.verdict_log({"n": 0})
            with mock.patch.object(m.os, "replace", side_effect=OSError("disk full")) as rep:
                m.verdict_log({"n": 1})
                m.verdict_log({"n": 2})
            self.assertEqual(rep.call_count, 1)
            self.assertEqual(os.listdir(d), ["v.jsonl"])
            with open(m.VERDICT_LOG_PATH) as f:
                self.assertEqual([json.loads(x)["n"] for x in f], [0, 1])      # the line that found the log full is kept (3.133.0)


class History(unittest.TestCase):
    def test_supply_history_keeps_400_days(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            with open(p, "w") as f:
                json.dump({"points": [[NOW - 401 * 86400, 1], [NOW - 399 * 86400, 2]]}, f)
            self.assertTrue(m.stable_supply_snapshot_once(NOW, p, total=3.0, coins={}))
            with open(p) as f:
                self.assertEqual([x[1] for x in json.load(f)["points"]], [2, 3.0])


class PaymentHeader(unittest.TestCase):
    def test_name_tags_and_chains_stay(self):
        with_tags = lost = 0
        for f in m.FEEDS:
            pr = m.payment_required_v2(f, "Payment required")
            h = m.payment_required_header(pr)
            self.assertLessEqual(len(h), m.PR_HEADER_MAX, f["path"])
            back = json.loads(base64.b64decode(h))
            r = back["resource"]
            self.assertIn("bazaar", back["extensions"], f["path"])
            lost += {a["network"] for a in back["accepts"]} != {a["network"] for a in pr["accepts"]}
            if "tags" in r:
                with_tags += 1
                self.assertEqual((r["serviceName"], r["tags"]), (pr["resource"]["serviceName"], pr["resource"]["tags"]))
                self.assertGreaterEqual(len(r["description"]), min(150, len(pr["resource"]["description"])))
        self.assertGreaterEqual(with_tags, 14)
        self.assertLessEqual(lost, len(m.FEEDS) // 4)

    def test_words_go_before_a_chain(self):
        f = m.FEEDS_BY_PATH["/v1/token-verdict"]
        pr = m.payment_required_v2(f, "PAYMENT-SIGNATURE header is required. " + "No wallet yet? " * 6)
        for size in range(1200, m.PR_HEADER_MAX + 1, 50):
            with mock.patch.object(m, "PR_HEADER_MAX", size):
                h = m.payment_required_header(pr)
            back = json.loads(base64.b64decode(h))
            self.assertIn(m.NETWORK, [a["network"] for a in back["accepts"]])
            if {a["network"] for a in back["accepts"]} != {a["network"] for a in pr["accepts"]}:
                self.assertEqual(back["error"], "Payment required")
                self.assertLessEqual(len(back["resource"]["description"]), 80)


if __name__ == "__main__":
    unittest.main()
