"""3.120.0: BNB Chain payments through PayAI: on since 3.128.0, 18-decimal amounts, token choice, first-call price."""
import importlib.util
import json
import os
import tempfile
import unittest

os.environ.setdefault("PAY_DATA_DIR", tempfile.mkdtemp())
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
with open(os.path.join(ROOT, "latest.json")) as fh:
    REL = json.load(fh)["version"]
spec = importlib.util.spec_from_file_location("nps_bsc", os.path.join(ROOT, "releases", REL, "nas_pay_server.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

FEED = {"path": "/v1/x", "key": "x", "price": "50000"}  # $0.05
U, USD1 = m.BSC_TOKENS[0][0], m.BSC_TOKENS[1][0]


class Bsc(unittest.TestCase):
    def setUp(self):
        self._chains = m.EXTRA_CHAINS
        m._PAYAI_OFF["until"] = 0.0
        m._PAYAI_FEES.update({"v": {m.BSC_NET: 0.00288}, "ts": 9e12})

    def tearDown(self):
        m.EXTRA_CHAINS = self._chains

    def bsc(self):
        return [a for a in m.extra_accepts_v2(FEED) if a["network"] == m.BSC_NET]

    def test_on_by_default_and_off_without_the_setting(self):  # on since 3.128.0
        self.assertIn("bsc", self._chains)
        self.assertEqual(len(self.bsc()), 2)
        m.EXTRA_CHAINS = [c for c in self._chains if c != "bsc"]
        self.assertEqual(self.bsc(), [])

    def test_on_offers_two_tokens_with_18_decimals(self):
        m.EXTRA_CHAINS = ["bsc"]
        a = self.bsc()
        self.assertEqual([x["asset"] for x in a], [U, USD1])
        self.assertTrue(all(x["amount"] == "50000" + "0" * 12 and x["payTo"] == m.PAY_TO for x in a))
        self.assertEqual({x["extra"]["version"] for x in a}, {"1"})

    def test_small_price_stays_off(self):  # fee rule: price must be >= 2x the PayAI fee ($0.00576)
        m.EXTRA_CHAINS = ["bsc"]
        self.assertEqual([x for x in m.extra_accepts_v2(dict(FEED, price="5000")) if x["network"] == m.BSC_NET], [])

    def test_buyer_choice_and_match(self):
        m.EXTRA_CHAINS = ["bsc"]
        a = self.bsc()[1]
        payload = {"x402Version": 2, "accepted": dict(a)}
        self.assertEqual(m.requirements_for(payload, FEED)["asset"], USD1)
        self.assertEqual(m.check_payload_matches(payload, 2, FEED), "")
        bad = {"x402Version": 2, "accepted": dict(a, amount="50000")}  # 6-decimal amount on an 18-decimal token
        self.assertIn("amount", m.check_payload_matches(bad, 2, FEED))
        low = {"x402Version": 2, "accepted": dict(a, amount="1" + "0" * 12)}
        self.assertIn("amount", m.check_payload_matches(low, 2, FEED))

    def test_payload_amount_back_to_price_scale(self):
        p = {"accepted": {"network": m.BSC_NET, "amount": "50000" + "0" * 12}}
        self.assertEqual(m.payload_amount(p), "50000")
        self.assertEqual(m.payload_amount({"accepted": {"network": m.BSC_NET, "amount": "50000"}}), "")  # wrong scale never equals a price
        self.assertEqual(m.payload_amount({"accepted": {"network": m.NETWORK, "amount": "5000"}}), "5000")

    def test_unknown_network_falls_back_to_base(self):
        m.EXTRA_CHAINS = ["bsc"]
        self.assertEqual(m.requirements_for({"accepted": {"network": "eip155:999"}}, FEED)["network"], m.NETWORK)


if __name__ == "__main__":
    unittest.main()
