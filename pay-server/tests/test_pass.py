import importlib.util, json, os, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
REL = os.environ.get("PAY_RELEASE_DIR") or os.path.join(HERE, "..", "releases", json.load(open(os.path.join(HERE, "..", "latest.json")))["version"])
sp = importlib.util.spec_from_file_location("srv_pass", os.path.join(REL, "nas_pay_server.py"))
m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m)

class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); m.CREDIT_PATH = os.path.join(self.d, "c.json")

    def test_feed_listed_and_priced(self):
        f = m.FEEDS_BY_PATH["/v1/pass"]
        self.assertEqual(int(f["price"]), 5000000)

    def test_pass_covers_feeds_not_ask(self):
        t = m.credit_mint(); m.pass_activate(t, "0xabc")
        self.assertTrue(m.token_is_pass(t))
        self.assertEqual(m.credit_charge(t, 5000, path="/v1/fx")[0], True)
        self.assertFalse(m.credit_charge(t, 10000, path="/v1/ask")[0])

    def test_daily_cap(self):
        m.PASS_DAILY_CAP = 2
        t = m.credit_mint(); m.pass_activate(t)
        self.assertTrue(m.credit_charge(t, 1, path="/v1/fx")[0])
        self.assertTrue(m.credit_charge(t, 1, path="/v1/fx")[0])
        self.assertFalse(m.credit_charge(t, 1, path="/v1/fx")[0])
        m.PASS_DAILY_CAP = 1000

    def test_credit_still_works_and_pass_survives_cleanup(self):
        p = m.credit_mint(); m.pass_activate(p)
        c = m.credit_mint(); m.credit_activate(c)
        ok, rem, _ = m.credit_charge(c, 5000, path="/v1/fx")
        self.assertTrue(ok); self.assertEqual(rem, m.CREDIT_VALUE_ATOMIC - 5000)
        self.assertTrue(m.credit_charge(p, 5000, path="/v1/fx")[0])

class W(unittest.TestCase):
    def test_pass_can_own_alerts(self):
        m.CREDIT_PATH = os.path.join(tempfile.mkdtemp(), "c.json")
        t = m.credit_mint(); m.pass_activate(t)
        self.assertTrue(m.credit_charge(t, 0, commit=False)[0])  # alert_create check
        self.assertTrue(m.credit_charge(t, 10000)[0])            # alert firing, no path
        self.assertIn("30-day pass", m.alert_presets_doc.__code__.co_consts.__repr__())

if __name__ == "__main__":
    unittest.main()
