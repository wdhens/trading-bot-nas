"""Offline tests for /v1/token-track (3.98.0): read-before-charge, shared daily record, expiry, free status."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PUBLIC_BASE_URL", "https://example.test")
from test_pay_server import m  # noqa: E402

T = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
P = {"token": T, "chain": "base"}


def verdict(decision="NO_MATERIAL_RED_FLAGS_DETECTED", contract="low", flags=()):
    return {"answer": {"decision": decision, "confidence": 0.8},
            "dimensions": {"contract": {"level": contract}, "trading": {"level": "low"}},
            "factors": {"flags": list(flags)}, "liquidity": {"depth_usd": 1e6}, "not_checked": [], "as_of": 1}


class TokenTrack(unittest.TestCase):
    def setUp(self):
        self.orig = m.build_verdict_token
        self.cur = verdict()
        m.build_verdict_token = lambda chain, token: self.cur
        m.TRACK_PATH = os.path.join(m.DATA_DIR, "track-%s.json" % id(self))
        m._QCACHE.clear()

    def tearDown(self):
        m.build_verdict_token = self.orig

    def test_unreadable_refused_before_payment(self):
        for bad in (verdict("INSUFFICIENT_DATA"), verdict("AVOID", flags=["no_contract_code"])):
            self.cur = bad
            with self.assertRaises(m.TrackRefused) as c:
                m.build_track_preview(P)
            self.assertEqual(c.exception.http_status, 422)

    def test_capacity_full_refused_503_but_tracked_token_ok(self):
        m.TRACK_MAX_TOKENS = 1
        try:
            m.track_after_paid(P, {"payer": "0xabc"}, m.build_track_preview(P))
            m.build_track_preview(P)  # same token: still allowed
            with self.assertRaises(m.TrackRefused) as c:
                m.build_track_preview({"token": "0x" + "1" * 40, "chain": "base"})
            self.assertEqual(c.exception.http_status, 503)
        finally:
            m.TRACK_MAX_TOKENS = 50

    def test_paid_flow_status_and_changes(self):
        out = m.track_after_paid(P, {"payer": "0xabc"}, m.build_track_preview(P))
        tid = out["tracking"]["id"]
        self.assertTrue(tid.startswith("trk_"))
        code, st = m.track_status(tid)
        self.assertEqual((code, st["active"], st["snapshot_count"]), (200, True, 1))
        self.cur = verdict("CAUTION", contract="elevated", flags=["can_pause"])
        self.assertEqual(m.track_run_once(now=int(__import__("time").time()) + 90000), 1)
        code, st = m.track_status(tid)
        self.assertEqual(st["snapshot_count"], 2)
        self.assertTrue(st["changed_since_start"])
        ch = st["changes"][0]
        self.assertEqual(ch["decision"], ["NO_MATERIAL_RED_FLAGS_DETECTED", "CAUTION"])
        self.assertEqual(ch["flags_added"], ["can_pause"])

    def test_not_run_before_interval_and_stops_after_expiry(self):
        import time
        m.track_after_paid(P, {"payer": "0xabc"}, m.build_track_preview(P))
        self.assertEqual(m.track_run_once(now=int(time.time()) + 3600), 0)
        self.assertEqual(m.track_run_once(now=int(time.time()) + (m.TRACK_DAYS + 1) * 86400), 0)

    def test_shared_record_and_demand_count(self):
        a = m.track_after_paid(P, {"payer": "0x1"}, m.build_track_preview(P))["tracking"]["id"]
        m.track_after_paid(P, {"payer": "0x2"}, m.build_track_preview(P))
        self.assertEqual(m.track_status(a)[1]["tracked_by"], 2)
        self.assertEqual(m.track_status(a)[1]["snapshot_count"], 1)  # second buyer does not double the record

    def test_status_bad_ids(self):
        self.assertEqual(m.track_status("nope")[0], 400)
        self.assertEqual(m.track_status("trk_" + "a" * 24)[0], 404)

    def test_route_registered_and_excluded_from_credit_and_pass(self):
        f = [x for x in m.FEEDS if x["path"] == "/v1/token-track"][0]
        self.assertEqual(int(f["price"]), 1000000)
        self.assertTrue(f["no_credit"] and f["no_trial"])
        self.assertIn("/v1/token-track", m.PASS_EXCLUDE)
        self.assertIsNone(m._track_validator({"token": ["0x1"]})[0])


if __name__ == "__main__":
    unittest.main()
