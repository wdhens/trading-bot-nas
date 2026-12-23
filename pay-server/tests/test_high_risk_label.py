"""3.125.0: the grade that was called AVOID is now HIGH_RISK_FOUND: what we found, never what to do."""
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_pay_server import m  # noqa: E402

A = "0x" + "a1" * 20
OLD = re.compile(r"\bavoid\b", re.I)


def row(**kw):
    return dict({"key": "token:base:" + A, "subject": "token", "symbol": "X", "decision": "AVOID", "confidence": 0.9, "reason": "trading: cannot be sold",
                 "dims": {"contract": "low", "trading": "critical", "liquidity": "low"}, "trade": {"tested": True, "buy_ok": True, "sell_ok": False},
                 "query": {"token": A, "chain": "base"}, "ts": 1798000000}, **kw)


class HighRiskLabel(unittest.TestCase):
    def test_the_rules_give_the_new_name(self):
        bad = {"contract": {"level": "critical", "why": "x"}, "liquidity": {"level": "low", "why": "y"}}
        self.assertEqual(m.verdict_decide(bad, False)[0], "HIGH_RISK_FOUND")

    def test_stored_rows_get_the_new_name(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "results.json")
            with open(path, "w") as fh:
                json.dump({"results": {"token:base:" + A: row()}}, fh)
            state = {"loaded": False, "results": {}, "day": "", "used": 0, "ip": {}}
            with mock.patch.object(m, "CHECKER_PATH", path), mock.patch.object(m, "_CHECKER_STATE", state):
                got = m.checker_cached("token:base:" + A, any_age=True)
                self.assertEqual(got["decision"], "HIGH_RISK_FOUND")
                self.assertFalse([r for r in state["results"].values() if r["decision"] == "AVOID"])      # also our own scan rows
                self.assertTrue([r for r in state["results"].values() if r["decision"] == "HIGH_RISK_FOUND" and r.get("scan")])

    def test_page_card_and_json_show_a_finding_and_no_advice(self):
        r = m.checker_upgrade(row())
        page = m.checker_result_page(r)
        self.assertIn(">High risk found<", page)
        self.assertIn("This is information, not advice.", page)
        self.assertIn("/check/card/high_risk.png", page)
        self.assertIn("high_risk", m.CARD_PNG)
        for text in (page, json.dumps(m.checker_json(r))):
            self.assertIsNone(OLD.search(text))

    def test_offers_do_not_say_what_to_do(self):
        for f in m.FEEDS:
            if "verdict" in f["path"] or f["path"] in ("/v1/token-check", "/v1/pool-check", "/v1/aerodrome-pool"):
                self.assertIsNone(OLD.search(f["title"] + " " + f["description"]), f["path"])
                self.assertNotIn("Should I buy", f["description"])

    def test_tracking_of_an_older_buyer_sees_no_change_in_the_name(self):
        old = {"ts": 1, "decision": "AVOID", "dims": {}, "factors": [], "rules": m.VERDICT_RULES}
        self.assertIsNone(m.track_diff(old, dict(old, ts=2, decision="HIGH_RISK_FOUND")))
        self.assertEqual(m.track_diff(old, dict(old, ts=2, decision="CAUTION"))["decision"], ["HIGH_RISK_FOUND", "CAUTION"])
        self.assertEqual(m.renamed({"a": [{"decision": ["AVOID", "CAUTION"]}]}), {"a": [{"decision": ["HIGH_RISK_FOUND", "CAUTION"]}]})


if __name__ == "__main__":
    unittest.main()
