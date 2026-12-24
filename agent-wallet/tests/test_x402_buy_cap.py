import os, sys, tempfile, unittest
os.environ.setdefault("WALLET_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import x402_buy as b


class Req:
    pay_to = "0xabc"

    def __init__(self, amount, asset="0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"):
        self.amount, self.asset = amount, asset

    def get_amount(self):
        return str(self.amount)


class CapTest(unittest.TestCase):
    def setUp(self):
        self.asked, self.orig = [], b.g.check_spend
        b.g.check_spend = lambda to, usd, bal: (self.asked.append(usd) or True, "")

    def tearDown(self):
        b.g.check_spend = self.orig

    def test_exact_price_passes_and_one_unit_more_is_refused(self):
        state = {"why": ""}
        ok = b.make_policy(b.parse_cap("1.00"), 5.0, state)(2, [Req(1000000), Req(1000001), Req(2000000)])
        self.assertEqual([r.amount for r in ok], [1000000])
        self.assertEqual(self.asked, [1.0])       # the guard never saw the wrong prices, so it cannot pause on them
        self.assertIn("price above max_usd", state["why"])

    def test_another_token_is_refused(self):
        state = {"why": ""}
        self.assertEqual(b.make_policy(b.parse_cap("1"), 5.0, state)(2, [Req(5, "0x" + "1" * 40), Req(5, "")]), [])
        self.assertEqual((self.asked, state["why"][:16]), ([], "not USDC on Base"))

    def test_the_guard_still_decides_below_the_cap(self):
        b.g.check_spend = lambda to, usd, bal: (False, "payee not on allowlist")
        state = {"why": ""}
        self.assertEqual(b.make_policy(b.parse_cap("0.02"), 5.0, state)(2, [Req(20000)]), [])
        self.assertIn("allowlist", state["why"])

    def test_cap_is_exact_and_required(self):
        self.assertEqual([b.parse_cap(x) for x in ("0.005", 0.03, "1")], [5000, 30000, 1000000])
        for bad in ("", "0", "-1", "nan", "inf", "1e-7", "one", None):
            with self.assertRaises(ValueError):
                b.parse_cap(bad)
        with self.assertRaises(TypeError):
            b.buy("https://x.test", "test")


if __name__ == "__main__":
    unittest.main()
