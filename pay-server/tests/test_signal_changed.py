"""Offline tests for 3.102.0: the free /v1/changed check never says "unchanged" without an unbroken record."""
import os, sys, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pay_server as base
m = base.m
T = 1_800_000_000


class Changed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(m, "CHANGE_PATH", os.path.join(self.tmp.name, "c.json"))
        p.start()
        self.addCleanup(p.stop)

    def watch(self, labels, start=T, stale=False):
        for i, lab in enumerate(labels):
            data = {"decision": {"label": lab}, "input_errors": None if lab else {"funding": "down"}}

            def answer(feed, params, data=data):
                if feed["path"] != "/v1/regime":
                    raise RuntimeError("upstream down")
                return data, {"stale": stale}
            with mock.patch.object(m, "build_feed_answer", answer):
                m.change_watch_once(start + i * 900)

    def ask(self, now, since=None, feed="/v1/regime"):
        q = {"feed": [feed]}
        if since is not None:
            q["since"] = [str(since)]
        return m.change_check(q, now)

    def test_confirmed_change_is_dated_at_first_sight(self):
        self.watch(["risk_on", "risk_on", "risk_off", "risk_off"])
        code, r = self.ask(T + 2800, T + 100)
        self.assertEqual((code, r["changed"], r["changes_7d"], r["last_change_utc"]), (200, True, 1, m._utc(T + 1800)))
        self.assertIs(self.ask(T + 2800, T + 1900)[1]["changed"], False)
        self.assertNotIn("risk_o", str(r))  # the state itself stays the paid part

    def test_single_blip_is_no_change(self):
        self.watch(["risk_on", "neutral", "risk_on", "neutral", "risk_on"])
        r = self.ask(T + 3700, T + 1)[1]
        self.assertEqual((r["changed"], r["changes_7d"]), (False, 0))

    def test_unknown_when_no_fresh_or_complete_read(self):
        self.assertIsNone(self.ask(T, T - 60)[1]["changed"])
        self.watch(["risk_on"])
        self.assertIsNone(self.ask(T + 60, T - 60)[1]["changed"])       # before tracking began
        self.assertIsNone(self.ask(T + 3 * 3600, T + 60)[1]["changed"])  # our reads stopped
        self.watch([None] * 5, T + 900)                                  # missing inputs count as no read
        self.assertIsNone(self.ask(T + 4600, T + 60)[1]["changed"])
        self.watch(["risk_on"], T + 6000)                                # after a gap tracking restarts
        self.assertIsNone(self.ask(T + 6060, T + 60)[1]["changed"])

    def test_stale_cache_is_no_read(self):
        self.watch(["risk_on"], stale=True)
        self.assertEqual(self.ask(T + 1, T)[1]["status"], "unknown")

    def test_bad_input(self):
        self.assertEqual(self.ask(T, None, "/v1/fx")[0], 400)
        self.assertEqual(self.ask(T, "yesterday")[0], 400)
        self.assertEqual(self.ask(T, None, "regime")[0], 200)

    def test_bands(self):
        f = m.CHANGE_FEEDS
        self.assertEqual(f["/v1/signal"]["state"]({"breadth": {"up_24h": 9, "down_24h": 3}}), "high")
        self.assertEqual(f["/v1/signal"]["state"]({"breadth": {"up_24h": 6, "down_24h": 6}}), "mid")
        self.assertRaises(ValueError, f["/v1/signal"]["state"], {"breadth": {"up_24h": 2, "down_24h": 1}})
        self.assertEqual(f["/v1/crowding"]["state"]({"assets": {"BTC": {"score": -60}}}), "low")
        self.assertEqual(f["/v1/funding"]["state"]({"rates": {"BTCUSDT": {"annualized_pct": 21}}}), "high")

    def test_paid_answers_point_to_the_check(self):
        for p in m.CHANGE_FEEDS:
            x = m.answer_extras(m.FEEDS_BY_PATH[p])["call_again"]["free_check"]
            self.assertIn("/v1/changed?feed=" + p + "&since=", x)
        self.assertNotIn("call_again", m.answer_extras(m.FEEDS_BY_PATH["/v1/fx"]))
        self.assertIn("/v1/changed", m.llms_txt())
        self.assertLessEqual(len(m.FEEDS_BY_PATH["/v1/regime"]["description"]), 500)


if __name__ == "__main__":
    unittest.main()
