import hashlib, hmac, importlib.util, json, os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
def load():
    d = tempfile.mkdtemp()
    os.environ.update(PAY_DATA_DIR=d, CREEM_WEBHOOK_SECRET="whsec_test", CREEM_API_KEY="k",
                      CREEM_PLANS=json.dumps({"prod_a": 12.0}))
    rel = sorted(os.listdir(os.path.join(HERE, "..", "releases")))[-1]
    spec = importlib.util.spec_from_file_location("srv", os.path.join(HERE, "..", "releases", rel, "nas_pay_server.py"))
    m = importlib.util.module_from_spec(spec); sys.modules["srv"] = m; spec.loader.exec_module(m)
    return m

class T(unittest.TestCase):
    def test_flow(self):
        m = load()
        ev = {"id": "evt1", "eventType": "subscription.paid", "object": {"id": "sub_1", "product": {"id": "prod_a"}}}
        raw = json.dumps(ev).encode()
        sig = hmac.new(b"whsec_test", raw, hashlib.sha256).hexdigest()
        self.assertEqual(m.sub_handle_event(raw, "bad")[0], 401)
        self.assertEqual(m.sub_handle_event(raw, sig)[0], 200)
        self.assertEqual(m.sub_handle_event(raw, sig)[1], {"duplicate": "evt1"})
        ok, rem, _ = m.credit_charge(m.sub_token("sub_1"), 5000)
        self.assertTrue(ok); self.assertEqual(rem, 12_000_000 - 5000)
        ev2 = dict(ev, id="evt2"); raw2 = json.dumps(ev2).encode()
        m.sub_handle_event(raw2, hmac.new(b"whsec_test", raw2, hashlib.sha256).hexdigest())
        ok, rem, _ = m.credit_charge(m.sub_token("sub_1"), 0, commit=False)
        self.assertEqual(rem, 24_000_000 - 5000)
        ev3 = {"id": "e3", "eventType": "subscription.paid", "object": {"id": "sub_2", "product": {"id": "prod_x"}}}
        r3 = json.dumps(ev3).encode()
        self.assertEqual(m.sub_handle_event(r3, hmac.new(b"whsec_test", r3, hashlib.sha256).hexdigest())[1]["ignored"], "unknown product")
if __name__ == "__main__":
    unittest.main()
