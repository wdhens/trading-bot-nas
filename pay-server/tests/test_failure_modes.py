"""Adversarial checks (2026-12-21): never charge for a stale answer, never lose a paid webhook grant,
never grant credit for a zero-amount invoice, never wipe the credit store on a transient read error."""
import hashlib, hmac, importlib.util, json, os, sys, tempfile, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))


def load():
    d = tempfile.mkdtemp()
    os.environ.update(PAY_DATA_DIR=d, STRIPE_WEBHOOK_SECRET="whsec_t", STRIPE_API_KEY="sk_test_x",
                      STRIPE_PLANS=json.dumps({"price_a": 12.0}), STRIPE_PAYMENT_LINK="https://buy.stripe.com/test_x",
                      CREEM_WEBHOOK_SECRET="whsec_c", CREEM_API_KEY="k", CREEM_PLANS=json.dumps({"prod_a": 12.0}))
    rel = sorted(os.listdir(os.path.join(HERE, "..", "releases")))[-1]
    spec = importlib.util.spec_from_file_location("srv_f", os.path.join(HERE, "..", "releases", rel, "nas_pay_server.py"))
    m = importlib.util.module_from_spec(spec); sys.modules["srv_f"] = m; spec.loader.exec_module(m)
    return m


def sign(raw, secret=b"whsec_t"):
    ts = str(int(time.time()))
    return "t=%s,v1=%s" % (ts, hmac.new(secret, ts.encode() + b"." + raw, hashlib.sha256).hexdigest())


def invoice(eid, amount_paid=1200):
    return json.dumps({"id": eid, "type": "invoice.paid", "data": {"object": {
        "subscription": "sub_1", "amount_paid": amount_paid,
        "lines": {"data": [{"price": {"id": "price_a"}}]}}}}).encode()


class Stub:
    """Handler without a socket: only what _serve_unsettled touches."""
    def __init__(self, m):
        self.out = []
        self._m = m
    def _client_ip(self): return "1.2.3.4"
    def _send_json(self, code, body, extra=None): self.out.append((code, body))
    def _payment_required(self, *a, **k): self.out.append((402, {"pr": True}))


class T(unittest.TestCase):
    def test_stale_answer_not_charged_from_credit(self):
        m = load()
        token = m.credit_mint(); m.credit_activate(token)
        feed = m.FEEDS_BY_PATH["/v1/fear-greed"]
        h = Stub(m)
        with mock.patch.object(m, "build_feed_answer", return_value=({"x": 1}, {"age_sec": 99999, "stale": True})):
            m.Handler._serve_unsettled(h, feed, None, "credit", token)
        self.assertEqual(h.out[0][0], 200)
        self.assertEqual(m.credit_charge(token, 0, commit=False)[1], m.CREDIT_VALUE_ATOMIC)  # nothing deducted
        self.assertFalse(h.out[0][1]["meta"]["billable"])
        self.assertEqual(h.out[0][1]["credit"]["charged_usd"], 0)

    def test_stale_answer_not_charged_in_mcp(self):
        m = load()
        token = m.credit_mint(); m.credit_activate(token)
        with mock.patch.object(m, "build_feed_answer", return_value=({"x": 1}, {"age_sec": 99999, "stale": True})):
            out = m.mcp_tool_get_data({"feed": "/v1/fear-greed", "credit_token": token})
        self.assertEqual(m.credit_charge(token, 0, commit=False)[1], m.CREDIT_VALUE_ATOMIC)
        self.assertEqual(out["credit"]["charged_usd"], 0)

    def test_webhook_failure_does_not_burn_the_event(self):
        m = load()
        raw = invoice("evt_x")
        with mock.patch.object(m, "stripe_topup", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                m.stripe_handle_event(raw, sign(raw))
        code, out = m.stripe_handle_event(raw, sign(raw))   # Stripe retries the same event
        self.assertEqual(code, 200); self.assertTrue(out.get("ok"), out)
        self.assertEqual(m.credit_charge(m.stripe_token("sub_1"), 0, commit=False)[1], 12_000_000)
        self.assertEqual(m.stripe_handle_event(raw, sign(raw))[1], {"duplicate": "evt_x"})  # still once only

    def test_creem_failure_does_not_burn_the_event(self):
        m = load()
        ev = {"id": "evc", "eventType": "subscription.paid", "object": {"id": "sub_c", "product": {"id": "prod_a"}}}
        raw = json.dumps(ev).encode(); sig = hmac.new(b"whsec_c", raw, hashlib.sha256).hexdigest()
        with mock.patch.object(m, "sub_topup", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                m.sub_handle_event(raw, sig)
        self.assertTrue(m.sub_handle_event(raw, sig)[1].get("ok"))

    def test_zero_amount_invoice_grants_nothing(self):
        m = load()
        raw = invoice("evt_0", amount_paid=0)
        code, out = m.stripe_handle_event(raw, sign(raw))
        self.assertEqual(code, 200); self.assertNotIn("ok", out)
        self.assertFalse(m.credit_charge(m.stripe_token("sub_1"), 0, commit=False)[0])

    def test_unreadable_credit_store_is_not_overwritten(self):
        m = load()
        token = m.credit_mint(); m.credit_activate(token)
        real_open = open
        def flaky(path, *a, **k):
            if str(path) == m.CREDIT_PATH and "w" not in (a[0] if a else k.get("mode", "r")):
                raise PermissionError("transient")
            return real_open(path, *a, **k)
        with mock.patch("builtins.open", flaky):
            try:
                m.credit_activate(m.credit_mint())
            except Exception:
                pass
        self.assertEqual(m.credit_charge(token, 0, commit=False)[1], m.CREDIT_VALUE_ATOMIC)  # first token survived

    def test_corrupt_credit_store_is_kept_aside(self):
        m = load()
        token = m.credit_mint(); m.credit_activate(token)
        with open(m.CREDIT_PATH, "w") as fh: fh.write("{trunc")
        with self.assertRaises(Exception):
            m.credit_activate(m.credit_mint())
        kept = [f for f in os.listdir(os.path.dirname(m.CREDIT_PATH)) if f.startswith("credits.json.corrupt-")]
        self.assertEqual(len(kept), 1)   # the damaged file is kept for recovery, not silently overwritten
        with open(os.path.join(os.path.dirname(m.CREDIT_PATH), kept[0])) as fh: self.assertEqual(fh.read(), "{trunc")


if __name__ == "__main__":
    unittest.main()


class StripeRevoke(unittest.TestCase):
    def _paid(self, m, inv="in_1", ch="ch_1", eid="e_paid"):
        raw = json.dumps({"id": eid, "type": "invoice.paid", "data": {"object": {
            "id": inv, "charge": ch, "subscription": "sub_1", "amount_paid": 1200,
            "lines": {"data": [{"price": {"id": "price_a", "recurring": {"interval": "month", "interval_count": 1}}}]}}}}).encode()
        self.assertTrue(m.stripe_handle_event(raw, sign(raw))[1].get("ok"))

    def _ev(self, m, eid, typ, obj):
        raw = json.dumps({"id": eid, "type": typ, "data": {"object": obj}}).encode()
        return m.stripe_handle_event(raw, sign(raw))

    def bal(self, m):
        return m.credit_charge(m.stripe_token("sub_1"), 0, commit=False)

    def test_full_refund_takes_the_credit_back(self):
        m = load(); self._paid(m)
        self.assertEqual(self.bal(m)[1], 12_000_000)
        code, out = self._ev(m, "e_r", "charge.refunded", {"id": "ch_1", "invoice": "in_1", "amount": 1200, "amount_refunded": 1200})
        self.assertTrue(out.get("revoked"), out)
        self.assertFalse(self.bal(m)[0])              # key no longer works
        self.assertEqual(self._ev(m, "e_r", "charge.refunded", {"id": "ch_1", "amount": 1200, "amount_refunded": 1200})[1],
                         {"duplicate": "e_r"})

    def test_partial_refund_takes_a_share(self):
        m = load(); self._paid(m)
        self._ev(m, "e_p", "charge.refunded", {"id": "ch_1", "amount": 1200, "amount_refunded": 600})
        self.assertEqual(self.bal(m)[1], 6_000_000)

    def test_dispute_and_cancellation(self):
        m = load(); self._paid(m)
        self._ev(m, "e_d", "charge.dispute.created", {"charge": "ch_1"})
        self.assertFalse(self.bal(m)[0])
        m = load(); self._paid(m)
        self._ev(m, "e_c", "customer.subscription.deleted", {"id": "sub_1"})
        self.assertFalse(self.bal(m)[0])

    def test_unknown_charge_ignored_and_annual_price_refused(self):
        m = load()
        self.assertIn("ignored", self._ev(m, "e_u", "charge.refunded", {"id": "ch_x", "amount": 5, "amount_refunded": 5})[1])
        raw = json.dumps({"id": "e_y", "type": "invoice.paid", "data": {"object": {"subscription": "sub_9", "amount_paid": 9900,
              "lines": {"data": [{"price": {"id": "price_a", "recurring": {"interval": "year", "interval_count": 1}}}]}}}}).encode()
        self.assertIn("monthly", m.stripe_handle_event(raw, sign(raw))[1]["ignored"])

    def test_token_salt_survives_webhook_secret_rotation(self):
        m = load(); a = m.stripe_token("sub_1")
        m.STRIPE_TOKEN_SALT = "salt"; b = m.stripe_token("sub_1")
        m.STRIPE_WEBHOOK_SECRET = "whsec_new"
        self.assertEqual(m.stripe_token("sub_1"), b); self.assertNotEqual(a, b)
