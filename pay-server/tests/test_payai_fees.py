import importlib.util, json, os, time, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
REL = os.environ.get("PAY_RELEASE_DIR") or os.path.join(HERE, "..", "releases", json.load(open(os.path.join(HERE, "..", "latest.json")))["version"])
sp = importlib.util.spec_from_file_location("srv_pf", os.path.join(REL, "nas_pay_server.py"))
m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m)
FEED = {"price": "5000", "path": "/v1/x"}
FEES = {"eip155:137": 0.0024, "eip155:42161": 0.00415, "eip155:43114": 0.00526, m.SOLANA_NET: 0.00076}


class T(unittest.TestCase):
    def setUp(self):
        m._SOL_FP.update({"v": "FP", "ts": 9e12})
        m._PAYAI_FEES.update({"v": dict(FEES), "ts": time.time()})
        m._PAYAI_OFF.update({"until": 0.0, "reason": ""})

    def nets(self, price):
        return [a["network"] for a in m.extra_accepts_v2(dict(FEED, price=price))]

    def test_cheap_price_drops_expensive_chains(self):
        self.assertEqual(self.nets("5000"), ["eip155:137", m.SOLANA_NET])

    def test_higher_price_keeps_all(self):
        self.assertEqual(self.nets("50000"), ["eip155:137", "eip155:42161", "eip155:43114", m.SOLANA_NET, m.BSC_NET, m.BSC_NET])

    def test_unknown_fee_not_offered(self):
        m._PAYAI_FEES["v"] = {m.SOLANA_NET: 0.00076}
        self.assertIn("eip155:137", self.nets("5000"))  # fallback table still knows polygon
        self.assertFalse(m.payai_chain_ok("eip155:999", "5000"))

    def test_exhausted_switches_off(self):
        m._facilitator_post = lambda op, body, base="": ({"success": False, "errorReason": "free_tier_exhausted: top up"}, {})
        ok, why, _ = m.settle_payment({"accepted": {"network": "eip155:137"}}, 2, FEED)
        self.assertFalse(ok)
        self.assertEqual(self.nets("50000"), [])
        self.assertTrue(m.payai_status()["off_until"] > 0)

    def test_payai_needs_explicit_success(self):
        m._facilitator_post = lambda op, body, base="": ({"error": "forbidden"}, {})
        ok, _, _ = m.settle_payment({"accepted": {"network": "eip155:137"}}, 2, FEED)
        self.assertFalse(ok)
        m._facilitator_post = lambda op, body, base="": ({"success": True, "transaction": "0x1"}, {})
        ok, _, _ = m.settle_payment({"accepted": {"network": "eip155:137"}}, 2, FEED)
        self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main()
