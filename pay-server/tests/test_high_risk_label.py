"""3.125.0: answers say what was found, never what to do. Warnings keep their old code beside the new word, so nobody stops refusing."""
import json
import os
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_pay_server import m  # noqa: E402

A = "0x" + "a1" * 20
OLD = re.compile(r"\bavoid\b", re.I)
ADVICE = re.compile(r"\bshould i (buy|stake|provide|lend)\b|safe_to_park|enter_ok|provide_unstaked|worth entering|safe place|"
                    r"adding risk|cutting or hedging|let your own signal|reduce size|chasing longs|new shorts", re.I)


def row(**kw):
    return dict({"key": "token:base:" + A, "subject": "token", "symbol": "X", "decision": "AVOID", "confidence": 0.9, "reason": "trading: cannot be sold",
                 "dims": {"contract": "low", "trading": "critical", "liquidity": "low"}, "trade": {"tested": True, "buy_ok": True, "sell_ok": False},
                 "query": {"token": A, "chain": "base"}, "ts": 1798000000}, **kw)


def verdict():
    d = {"decision": "AVOID", "confidence": 0.9, "reason": "trading: cannot be sold"}
    return {"feed": "verdict", "query": {"token": A, "chain": "base"}, "answer": m._verdict_answer("token", "X", "base", d, "now"), "dimensions": {}, "factors": {}}


class HighRiskLabel(unittest.TestCase):
    def test_a_program_that_refuses_on_the_old_code_keeps_refusing(self):
        with mock.patch.object(m, "build_verdict_query", lambda p: verdict()):
            answers = [verdict()["answer"], m.build_token_check({"token": A, "chain": "base"})["answer"], m.checker_json(row())]
        for a in answers:
            self.assertEqual((a["decision"], a["finding"]), ("AVOID", "HIGH_RISK_FOUND"))
        for a in answers[:2]:
            self.assertIn("not advice", a["finding_note"])
        self.assertIn("HIGH_RISK_FOUND", answers[0]["headline"])
        self.assertIsNone(OLD.search(answers[0]["headline"]))

    def test_other_grades_have_no_note(self):
        for code in ("CAUTION", "INSUFFICIENT_DATA", "NO_MATERIAL_RED_FLAGS_DETECTED"):
            self.assertEqual(m.with_finding({"decision": code}, "decision"), {"finding": code, "decision": code})

    def test_pool_and_loop_warnings_keep_their_code_too(self):
        for code, word in (("avoid", "fees_below_loss"), ("not_worth_it", "cost_above_gain")):
            a = m.with_finding({"label": code})
            self.assertEqual((a["label"], a["finding"]), (code, word))

    def test_page_and_card_show_a_finding_and_no_advice(self):
        page = m.checker_result_page(row())
        self.assertIn(">High risk found<", page)
        self.assertIn("This is information, not advice.", page)
        self.assertIn("/check/card/high_risk.png", page)
        self.assertIsNone(OLD.search(page))
        self.assertEqual(m.CARD_PNG["avoid"], m.CARD_PNG["high_risk"])      # links that were shared earlier

    def test_the_file_keeps_the_code_that_an_older_server_knows(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "results.json")
            state = {"loaded": True, "results": {"token:base:" + A: row()}, "day": "", "used": 0, "ip": {}}
            with mock.patch.object(m, "CHECKER_PATH", path), mock.patch.object(m, "_CHECKER_STATE", state):
                m._checker_save()
            with open(path) as fh:
                self.assertEqual(json.load(fh)["results"]["token:base:" + A]["decision"], "AVOID")
        self.assertEqual(m.track_snap(verdict(), 1)["decision"], "AVOID")

    def test_tracking_of_an_older_buyer_sees_no_change(self):
        old = {"ts": 1, "decision": "AVOID", "dims": {}, "factors": [], "rules": m.VERDICT_RULES}      # stored before `finding` existed
        self.assertIsNone(m.track_diff(old, m.track_snap(verdict(), 2)))
        self.assertEqual(m.track_diff(old, dict(old, ts=2, decision="CAUTION"))["finding"], ["HIGH_RISK_FOUND", "CAUTION"])

    def test_tracking_answers_never_carry_the_old_code_and_the_file_keeps_it(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "TRACK_PATH", os.path.join(d, "track.json")):
            watch = {"target": {"liq": {"pool": "0xp"}}, "fields": {"liq": 9000.0}}
            with mock.patch.object(m, "track_main_pool", lambda c, t: {"venue": "PancakeSwap v2"}), mock.patch.object(m, "track_new_watch", lambda *a: watch):
                preview = m.build_track_preview({"token": A, "chain": "bnb"})
                paid = m.track_after_paid({}, {"payer": "0x1"}, preview)
            stored, now = m._load_json_strict(m.TRACK_PATH), int(time.time())
            del next(iter(stored["subs"].values()))["plain"]                 # sold before 3.130.0, so with a daily finding
            rec = next(iter(stored["tokens"].values()))
            rec["snaps"].append({"ts": now, "decision": "AVOID", "dims": {}, "factors": [], "rules": 1})          # as 3.124.0 stored it
            rec["changes"].append({"ts": now, "decision": ["CAUTION", "AVOID"], "dimensions": {}})
            m._save_json(m.TRACK_PATH, stored)
            status = m.track_status(paid["tracking"]["id"])[1]
        self.assertEqual(status["current"]["finding"], "HIGH_RISK_FOUND")
        self.assertEqual(status["changes"][-1]["finding"], ["CAUTION", "HIGH_RISK_FOUND"])
        for answer in (preview, paid, status):
            self.assertIsNone(OLD.search(json.dumps(answer)))
            self.assertNotIn('"decision"', json.dumps(answer))

    def test_offers_do_not_say_what_to_do(self):
        for f in m.FEEDS:
            text = json.dumps([f["title"], f["description"], f.get("tags"), f.get("example")])
            self.assertIsNone(ADVICE.search(text), f["path"])
            self.assertIsNone(OLD.search(text), f["path"])

    def test_descriptions_name_the_field_that_has_the_new_word(self):
        for f in m.FEEDS:
            if "HIGH_RISK_FOUND" in f["description"]:
                self.assertRegex(f["description"], r"(?i)finding \(?HIGH_RISK_FOUND", f["path"])

    def test_a_new_word_for_the_same_label_does_not_fire_an_alert(self):
        pr = {"op": "changed"}
        self.assertFalse(m.alert_watch_step({"last": "safe_to_park"}, pr, "no_warning_found", 9))
        self.assertTrue(m.alert_watch_step({"last": "safe_to_park"}, pr, "caution", 9))

    def test_a_buyers_own_alert_does_not_fire_or_charge_on_a_new_word(self):
        import hashlib
        db = {"al_1": {"owner": hashlib.sha256(b"t").hexdigest(), "cooldown_min": 15, "feed": "/v1/yields", "params": {}, "field": "answer.label",
                       "op": "changed", "value": None, "last_value": "safe_to_park"}}
        with mock.patch.object(m, "_alerts_db", lambda: db), mock.patch.object(m, "credit_charge", side_effect=AssertionError("charged")), \
                mock.patch.object(m, "build_feed_answer", lambda f, p: ({"answer": {"label": "no_warning_found"}}, {})):
            self.assertFalse(m.alert_poll("t", "al_1")[1]["triggered"])

    def test_answers_explain_replaced_words(self):
        self.assertEqual(m.renamed_values("safe_to_park"), {"safe_to_park": "no_warning_found"})
        for p in ("/v1/yields", "/v1/pool-check", "/v1/aerodrome-pool"):
            self.assertEqual(m.SCHEMA_VERSION[p], 2)


if __name__ == "__main__":
    unittest.main()
