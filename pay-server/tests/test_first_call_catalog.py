"""3.84.0: catalogue entries of first-call feeds state the first-call price that their 402 shows."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pay_server as t  # noqa: E402

m = t.m


class FirstCallCatalog(unittest.TestCase):
    def test_first_call_feeds_declare_price(self):
        for path in m.FIRST_CALL_FEEDS:
            f = m.FEEDS_BY_PATH[path]
            pub = m._feed_public(f)
            if int(m.FIRST_CALL_PRICE) < int(f["price"]):
                self.assertEqual(pub["first_call_price"]["price_usdc_atomic"], m.FIRST_CALL_PRICE)
                self.assertEqual(pub["price_usdc_atomic"], f["price"])  # normal price unchanged
            else:
                self.assertNotIn("first_call_price", pub)

    def test_other_feeds_unchanged(self):
        pub = m._feed_public(m.FEEDS_BY_PATH["/v1/fear-greed"])
        self.assertNotIn("first_call_price", pub)


if __name__ == "__main__":
    unittest.main()
