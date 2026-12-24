import importlib.util, json, os, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
REL = os.environ.get("PAY_RELEASE_DIR") or os.path.join(HERE, "..", "releases", json.load(open(os.path.join(HERE, "..", "latest.json")))["version"])
sp = importlib.util.spec_from_file_location("srv_mc", os.path.join(REL, "nas_pay_server.py"))
m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m)
FEED = {"price": "50000", "path": "/v1/x"}

class T(unittest.TestCase):
    def setUp(self):
        m._SOL_FP.update({"v": "FEEPAYER", "ts": 9e12})
        if hasattr(m, "_PAYAI_FEES"):  # 3.103.0: offer depends on the PayAI fee; pin it, test at a price all chains pass
            m._PAYAI_FEES.update({"v": dict(m.PAYAI_FEE_FALLBACK), "ts": 9e12})
            m._PAYAI_OFF.update({"until": 0.0})

    def test_base_first_and_extras(self):
        a = m.payment_required_v2.__globals__["extra_accepts_v2"](FEED)
        nets = [x["network"] for x in a]
        self.assertEqual(nets, ["eip155:137", "eip155:42161", "eip155:43114", m.SOLANA_NET, m.BSC_NET, m.BSC_NET])
        self.assertEqual(a[3]["extra"]["feePayer"], "FEEPAYER")
        self.assertEqual(m.accepts_v2(FEED)["network"], "eip155:8453")

    def test_solana_skipped_without_fee_payer(self):
        m._SOL_FP.update({"v": "", "ts": 9e12})
        self.assertNotIn(m.SOLANA_NET, [x["network"] for x in m.extra_accepts_v2(FEED)])

    def test_routing(self):
        pl = {"accepted": {"network": "eip155:137"}}
        self.assertEqual(m._facilitator_for(pl, 2, FEED), m.PAYAI_FACILITATOR)
        self.assertEqual(m._facilitator_for({"accepted": {"network": "eip155:8453"}}, 2, FEED), m.FACILITATOR_BASE)
        self.assertEqual(m.requirements_for(pl, FEED)["asset"], "0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359")

    def test_payload_check(self):
        want = m.extra_accepts_v2(FEED)[0]
        self.assertEqual(m.check_payload_matches({"accepted": want}, 2, FEED), "")
        bad = dict(want, payTo="0xdead")
        self.assertNotEqual(m.check_payload_matches({"accepted": bad}, 2, FEED), "")

    def test_header_stays_small(self):
        pr = m.payment_required_v2(dict(FEED, description="d", key="k", params={}, example={"a": 1}), "")
        self.assertLessEqual(len(m.payment_required_header(pr)), 3600)

if __name__ == "__main__":
    unittest.main()
