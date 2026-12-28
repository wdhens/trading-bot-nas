"""3.128.0: BNB Chain on by default. Refused, unsettled or wrong payments never give an answer and never count as a sale."""
import base64, http.client, json, os, sys, tempfile, threading, time, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PUBLIC_BASE_URL", "https://example.test")
import test_pay_server as base
m = base.m
PATH = "/v1/eth-staking"  # $0.01, no parameters
FEE = "2wKupLR9q6wXYppw8Gr2NvWxKBUqm4PPJKkQfoxHDBg4"


def feed(path):
    return next(f for f in m.FEEDS if f["path"] == path)


def offers(path):
    return [a for a in m.extra_accepts_v2(feed(path)) if a["network"] == m.BSC_NET]


class Live(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.sales, self.calls, self.reply = [], [], {"verify": {"isValid": True}, "settle": {"success": True, "payer": "0xabc", "transaction": "0x1"}}

        def post(op, body, base=""):
            self.calls.append((op, base, body))
            r = self.reply[op]
            if isinstance(r, Exception):
                raise r
            return r, {}
        for p in (mock.patch.object(m, "_facilitator_post", post),
                  mock.patch.object(m, "record_sale", lambda f, s, ua=None, ip=None: self.sales.append((f["path"], f["price"]))),
                  mock.patch.object(m, "FACILITATOR_BASE", m.CDP_FACILITATOR),  # as on the live server
                  mock.patch.object(m, "_cached", lambda k, ttl, b: ({"answer": 42}, {"age_sec": 0})),
                  mock.patch.object(m, "JOURNEY_PATH", os.path.join(t.name, "j.json")),
                  mock.patch.dict(m._SOL_FP, {"v": FEE, "ts": 9e12}),
                  mock.patch.dict(m._PAYAI_FEES, {"v": dict(m.PAYAI_FEE_FALLBACK), "ts": 9e12}),
                  mock.patch.dict(m._PAYAI_OFF, {"until": 0.0, "reason": ""})):
            p.start()
            self.addCleanup(p.stop)
        self.srv = m.BoundedThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def buy(self, accepted, path=PATH):
        pay = {"x402Version": 2, "accepted": accepted, "payload": {"signature": "0x00", "authorization": {
            "from": "0x" + "ab" * 20, "to": accepted["payTo"], "value": accepted["amount"], "validAfter": "0",
            "validBefore": str(int(time.time()) + 50), "nonce": "0x" + "01" * 32}}}
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=20)
        c.request("GET", path, headers={"PAYMENT-SIGNATURE": base64.b64encode(json.dumps(pay).encode()).decode(), "User-Agent": "t"})
        r = c.getresponse()
        return r.status, r.read().decode()

    def refused(self, res):
        self.assertEqual(res[0], 402, res[1][:200])
        self.assertNotIn('"answer": 42', res[1])
        self.assertEqual(self.sales, [])

    def test_both_coins_sell_through_payai(self):
        for a in offers(PATH):
            st, body = self.buy(a)
            self.assertEqual((st, json.loads(body)["data"]["answer"]), (200, 42))
        self.assertEqual(self.sales, [(PATH, "10000")] * 2)   # booked in dollars x 10^6, not in 18 decimals
        self.assertEqual({c[1] for c in self.calls}, {m.PAYAI_FACILITATOR})
        self.assertEqual([c[2]["paymentRequirements"]["amount"] for c in self.calls], ["10000" + "0" * 12] * 4)

    def test_payai_refuses_or_cannot_settle(self):
        a = offers(PATH)[0]
        self.reply["verify"] = {"isValid": False, "invalidReason": "invalid_exact_evm_payload_authorization_valid_before"}  # expired
        self.refused(self.buy(a))
        self.assertEqual([c[0] for c in self.calls], ["verify"])
        self.reply["verify"] = {"isValid": True}
        for bad in ({"success": False, "errorReason": "invalid_transaction_state"}, {}, {"error": "x"}, OSError("PayAI down")):
            self.reply["settle"] = bad
            self.refused(self.buy(a))
        self.reply["verify"] = OSError("PayAI down")
        self.refused(self.buy(a))

    def test_base_still_sells_when_payai_is_down(self):
        real = dict(self.reply)

        def post(op, body, base=""):
            if base == m.PAYAI_FACILITATOR:
                raise OSError("PayAI down")
            return real[op], {}
        with mock.patch.object(m, "_facilitator_post", post):
            self.refused(self.buy(offers(PATH)[0]))
            self.assertEqual(self.buy(m.accepts_v2(feed(PATH)))[0], 200)

    def test_wrong_terms_never_reach_payai(self):
        a = offers(PATH)[0]
        for k, v in (("amount", "10000"), ("amount", str(int(a["amount"]) - 1)), ("payTo", "0x" + "cd" * 20),
                     ("asset", "0x55d398326f99059fF775485246999027B3197955"), ("asset", m.USDC_BASE), ("scheme", "upto")):
            self.refused(self.buy(dict(a, **{k: v})))
        self.assertEqual(self.calls, [])

    def test_exact_amounts_and_payee(self):
        self.assertEqual(int(feed("/v1/token-track")["price"]), 1000000)
        for a in offers("/v1/token-track"):
            self.assertEqual((int(a["amount"]), a["payTo"]), (10 ** 18, m.PAY_TO))      # $1 = one whole coin
        cheap = dict(feed(PATH), price="5000")                                         # $0.005: below 2 x PayAI's fee
        self.assertNotIn(m.BSC_NET, [a["network"] for a in m.extra_accepts_v2(cheap)])
        with mock.patch.object(m, "PAYAI_MIN_MULTIPLE", 1.0):
            self.assertEqual({a["amount"] for a in m.extra_accepts_v2(cheap) if a["network"] == m.BSC_NET}, {str(5 * 10 ** 15)})

    def test_switch_off_by_setting(self):
        with mock.patch.object(m, "EXTRA_CHAINS", ["polygon", "arbitrum", "avalanche", "solana"]):
            self.assertEqual(offers(PATH), [])
            self.refused(self.buy({"scheme": "exact", "network": m.BSC_NET, "amount": "10000" + "0" * 12,
                                   "asset": m.BSC_TOKENS[0][0], "payTo": m.PAY_TO}))
        self.assertEqual(self.calls, [])

    def test_header_fits_and_only_avalanche_and_polygon_make_room_for_bnb(self):
        """Reversed on purpose in 3.131.0: BNB Chain gave way first until then."""
        for f in m.FEEDS:
            pr = m.payment_required_v2(f, "PAYMENT-SIGNATURE header is required")
            h = m.payment_required_header(pr)
            self.assertLessEqual(len(h), 3200, f["path"])
            d = json.loads(base64.b64decode(h))
            self.assertIn("bazaar", d["extensions"], f["path"])
            with mock.patch.object(m, "EXTRA_CHAINS", [c for c in m.EXTRA_CHAINS if c != "bsc"]):
                off = json.loads(base64.b64decode(m.payment_required_header(m.payment_required_v2(f, "PAYMENT-SIGNATURE header is required"))))
            self.assertLessEqual({a["network"] for a in off["accepts"]} - {"eip155:43114", "eip155:137"}, {a["network"] for a in d["accepts"]}, f["path"])
            self.assertEqual("eip155:56" in {a["network"] for a in d["accepts"]}, "eip155:56" in {a["network"] for a in pr["accepts"]}, f["path"])


if __name__ == "__main__":
    unittest.main()
