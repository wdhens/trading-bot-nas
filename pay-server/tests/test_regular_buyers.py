"""Offline tests for 3.101.0: tester/own-wallet split, regular buyers, private buyer hello."""
import json, os, sys, time, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pay_server as base
m = base.m
from test_requests import rl


def w(prefix, suffix):
    return "0x" + prefix + "0" * 32 + suffix


class Buyers(unittest.TestCase):
    def test_testers_excluded_and_regulars_counted(self):
        day = lambda n: time.strftime("%Y-%m-%d", time.gmtime(time.time() - n * 86400))
        reg, once, old = w("1111", "aaaa"), w("2222", "bbbb"), w("3333", "cccc")
        log = [(w("a1d1", "1978"), day(1), "/v1/fx", "node", .005)] * 5
        log += [(reg, day(i), "/v1/regime", "node", .02) for i in (1, 2, 3)]
        log += [(once, day(1), "/v1/defi", "node", .005)] * 9
        log += [(old, day(i), "/v1/defi", "node", .005) for i in (40, 41, 42)]
        with mock.patch.dict(m._SALES, {"ext_log": log}):
            o = m.organic_sales()
        self.assertEqual((o["verification_sales"], o["paying_wallets"], o["regular_buyers"]), (5, 3, 1))
        self.assertNotIn("0xa1d1...1978", o["wallets_short"])

    def test_own_agent_wallet_is_not_outside(self):
        keep = {k: (v.copy() if hasattr(v, "copy") else v) for k, v in m._SALES.items()}
        try:
            e, s = m._SALES["ext_count"], m._SALES["self_count"]
            m._add_sale({"ts": int(time.time()), "path": "/v1/fx", "usd": .005, "payer": "0xEF15" + "0" * 32 + "266B"})
            self.assertEqual((m._SALES["ext_count"], m._SALES["self_count"]), (e, s + 1))
        finally:
            m._SALES.update(keep)

    def test_buyer_hello_is_private(self):
        rec, err = m.validate_request({"type": "buyer", "feed": "/v1/regime", "want": "secret-use-xyz", "contact": "ops@example.org"})
        self.assertIsNone(err)
        rid, err = m.store_request(rec)
        self.assertIsNone(err)
        self.assertNotIn("secret-use-xyz", json.dumps(m.requests_summary()))
        self.assertNotIn(rid, json.dumps(m.requests_summary()))
        self.assertNotIn("example.org", json.dumps(m.request_one(rid)))
        rows = m.requests_admin_rows()
        self.assertTrue(any(r["id"] == rid for r in rows))
        self.assertNotIn("secret-use-xyz", json.dumps(rl.prefilter(rows)))

    def test_answer_offers_optional_contact(self):
        x = m.answer_extras(m.FEEDS_BY_PATH["/v1/fear-greed"])["stay_in_touch"]
        self.assertTrue(x["optional"])
        self.assertIsNone(m.validate_request(x["body"])[1])
        self.assertIn('"type": "buyer"', m.llms_txt())


if __name__ == "__main__":
    unittest.main()
