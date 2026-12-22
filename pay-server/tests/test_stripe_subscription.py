import hashlib, hmac, importlib.util, json, os, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))

def load():
    d = tempfile.mkdtemp()
    os.environ.update(PAY_DATA_DIR=d, STRIPE_WEBHOOK_SECRET="whsec_t", STRIPE_API_KEY="sk_test_x",
                      STRIPE_PLANS=json.dumps({"price_a": 12.0}), STRIPE_PAYMENT_LINK="https://buy.stripe.com/test_x")
    rel = sorted(os.listdir(os.path.join(HERE, "..", "releases")))[-1]
    spec = importlib.util.spec_from_file_location("srv_s", os.path.join(HERE, "..", "releases", rel, "nas_pay_server.py"))
    m = importlib.util.module_from_spec(spec); sys.modules["srv_s"] = m; spec.loader.exec_module(m)
    return m

def sign(raw, ts=None):
    ts = str(ts or int(time.time()))
    return "t=%s,v1=%s" % (ts, hmac.new(b"whsec_t", ts.encode() + b"." + raw, hashlib.sha256).hexdigest())

class T(unittest.TestCase):
    def test_flow(self):
        m = load()
        ev = {"id": "evt_1", "type": "invoice.paid", "data": {"object": {"subscription": "sub_1", "amount_paid": 1200,
              "lines": {"data": [{"price": {"id": "price_a"}}]}}}}
        raw = json.dumps(ev).encode()
        self.assertEqual(m.stripe_handle_event(raw, "t=1,v1=00")[0], 401)
        self.assertEqual(m.stripe_handle_event(raw, sign(raw, int(time.time()) - 4000))[0], 401)  # too old
        self.assertEqual(m.stripe_handle_event(raw, sign(raw))[0], 200)
        self.assertEqual(m.stripe_handle_event(raw, sign(raw))[1], {"duplicate": "evt_1"})
        ok, rem, _ = m.credit_charge(m.stripe_token("sub_1"), 5000)
        self.assertTrue(ok); self.assertEqual(rem, 12_000_000 - 5000)
        raw2 = json.dumps(dict(ev, id="evt_2")).encode()
        m.stripe_handle_event(raw2, sign(raw2))
        self.assertEqual(m.credit_charge(m.stripe_token("sub_1"), 0, commit=False)[1], 24_000_000 - 5000)  # capped at 2 periods
        raw3 = json.dumps({"id": "e3", "type": "invoice.paid", "data": {"object": {"subscription": "sub_2",
              "lines": {"data": [{"price": {"id": "price_other"}}]}}}}).encode()
        self.assertIn("ignored", m.stripe_handle_event(raw3, sign(raw3))[1])
        raw4 = json.dumps({"id": "e4", "type": "customer.created", "data": {"object": {}}}).encode()
        self.assertIn("ignored", m.stripe_handle_event(raw4, sign(raw4))[1])

    def test_pages(self):
        m = load()
        self.assertIn("buy.stripe.com", m.subscribe_page())
        self.assertEqual(m.stripe_thanks_page("bad")[0], 400)
        self.assertIn("adt_abc", m._sub_key_page("adt_abc"))

class TermsTest(unittest.TestCase):
    def test_terms_no_creem_and_has_subscription(self):
        m = load()
        for slug in ("terms", "privacy", "support"):
            page = m.legal_page(slug)
            self.assertNotIn("Creem", page)
        t = m.legal_page("terms")
        self.assertIn("Developer plan", t)
        self.assertIn("cancel at any time", t)

    def test_discovery_when_live(self):
        m = load()
        self.assertIn("/subscribe", m.llms_txt())


if __name__ == "__main__":
    unittest.main()
