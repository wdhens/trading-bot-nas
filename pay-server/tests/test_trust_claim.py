"""3.85.0: x402-trust.com provider-claim line is a public key line."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pay_server as t  # noqa: E402


class TrustClaim(unittest.TestCase):
    def test_line(self):
        v = t.m.X402_TRUST_VERIFY
        self.assertTrue(v.startswith("x402-trust-verification=v1:"))
        self.assertNotIn("PRIVATE", v)


if __name__ == "__main__":
    unittest.main()
