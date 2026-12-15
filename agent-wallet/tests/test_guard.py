import os, sys, tempfile, unittest
os.environ["WALLET_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import wallet_guard as g

A = "0xAbC0000000000000000000000000000000000001"


class T(unittest.TestCase):
    def setUp(self):
        for f in (g.LIMITS, g.LIMITS_LOG, g.SPEND_LOG):
            if os.path.exists(f):
                os.remove(f)
        g.set_limits("initial setup for tests", allow=[A])

    def test_ok_and_allowlist(self):
        self.assertTrue(g.check_spend(A.lower(), 0.5, 20)[0])
        self.assertFalse(g.check_spend("0xdead", 0.5, 20)[0])

    def test_never_overdraw(self):
        self.assertFalse(g.check_spend(A, 0.5, 0.4)[0])

    def test_daily_cap(self):
        g.record_spend(A, 1.0, "t", "0x1", now=1000)
        g.record_spend(A, 0.9, "t", "0x2", now=1100)
        self.assertEqual(g.check_spend(A, 0.5, 20, now=1200), (False, "daily cap"))

    def test_single_spend_pauses(self):
        ok, why = g.check_spend(A, 1.5, 20)
        self.assertFalse(ok)
        self.assertTrue(g.load_limits()["paused"])

    def test_cap_cannot_exceed_funded(self):
        with self.assertRaises(ValueError):
            g.set_limits("try to raise too high", daily_usd=5, monthly_usd=50)
        g.set_limits("person topped up 30 more, confirmed", funded_usd=50, monthly_usd=50, daily_usd=5, max_single_usd=2)

    def test_reason_required(self):
        with self.assertRaises(ValueError):
            g.set_limits("", daily_usd=1)


unittest.main() if __name__ == "__main__" else None
