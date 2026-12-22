"""3.111.0: crash test of one wallet over the lending protocols on Base, Ethereum and Arbitrum. No network."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_verdict import m  # noqa: E402

W = "0x" + "12" * 20


def evm(code, selector):
    """Just enough of the EVM to run the simulated price feed."""
    code, data = bytes.fromhex(code[2:]), bytes.fromhex(selector) + bytes(28)
    st, mem, i = [], bytearray(512), 0
    while True:
        op = code[i]
        if 0x60 <= op <= 0x7F:
            n = op - 0x5F
            st.append(int.from_bytes(code[i + 1:i + 1 + n], "big"))
            i += n
        elif op == 0x35:
            st.append(int.from_bytes(data[st.pop():][:32].ljust(32, b"\0"), "big"))
        elif op == 0x1C:
            s, v = st.pop(), st.pop()
            st.append(v >> s)
        elif op == 0x80:
            st.append(st[-1])
        elif op == 0x14:
            st.append(int(st.pop() == st.pop()))
        elif op == 0x57:
            to, cond = st.pop(), st.pop()
            if cond:
                assert code[to] == 0x5B
                i = to
        elif op == 0x52:
            o, v = st.pop(), st.pop()
            mem[o:o + 32] = v.to_bytes(32, "big")
        elif op == 0x42:
            st.append(1800000000)
        elif op == 0xF3:
            o, n = st.pop(), st.pop()
            return [int.from_bytes(mem[k:k + 32], "big") for k in range(o, o + n, 32)]
        else:
            assert op == 0x5B, hex(op)
        i += 1


class FeedCodeTest(unittest.TestCase):
    def test_each_question_gets_its_own_shape(self):
        c = m.stress_feed_code(146988388846, 8)
        self.assertEqual(evm(c, "50d25bcd"), [146988388846])
        self.assertEqual(evm(c, "313ce567"), [8])
        self.assertEqual(evm(c, "feaf968c"), [1, 146988388846, 1800000000, 1800000000, 1])


class ScenarioTest(unittest.TestCase):
    def test_groups(self):
        hit = {k: v[1] for k, v in m.STRESS_SCENARIOS.items()}
        self.assertTrue(hit["all_crypto_falls"]("VVV") and hit["all_crypto_falls"]("cbBTC"))
        self.assertFalse(hit["all_crypto_falls"]("USDC") or hit["eth_falls"]("cbBTC") or hit["usdc_loses_peg"]("DAI"))
        self.assertTrue(hit["eth_falls"]("wstETH") and hit["usdc_loses_peg"]("USDbC"))

    def test_dollar_and_wrapped_tokens_by_name(self):
        for sym, g in (("PT-reUSD-20MAY20", "flat"), ("sUSDfr", "flat"), ("EURC", "flat"), ("LBTC", "btc"), ("wsuperOETHb", "eth"), ("AERO", "other")):
            self.assertEqual(m.stress_group(sym), g, sym)

    def test_morpho_line(self):
        self.assertFalse(m.morpho_ltv_breached(100, 77, 1e36, 77 * 10 ** 16))
        self.assertTrue(m.morpho_ltv_breached(100, 78, 1e36, 77 * 10 ** 16))
        self.assertFalse(m.morpho_ltv_breached(0, 0, 1e36, 77 * 10 ** 16))

    def run_stress(self, coll, debt, loan="USDC", collateral="WETH"):
        class Fake(m.WalletStress):
            def positions(self):
                self.morpho = [{"id": "0x1", "loan": loan, "collateral": collateral, "debt": debt, "coll": coll,
                                "price": 10 ** 36, "lltv": 80 * 10 ** 16, "loan_dec": 0}]
                return {"morpho": {"markets": [{"market": "x", "ltv_pct": 100 * debt / coll, "liquidation_ltv_pct": 80.0}]}} if debt else {}
        old, m.WalletStress = m.WalletStress, Fake
        try:
            return m.build_wallet_stress(W)
        finally:
            m.WalletStress = old

    def test_first_liquidation_is_refined_to_one_percent(self):
        r = self.run_stress(1000, 600)                       # limit 800, so a 25% fall is the edge and 26% breaks it
        self.assertEqual(r["scenarios"]["eth_falls"]["first_liquidation_at_fall_pct"], 26.0)
        self.assertIsNone(r["scenarios"]["btc_falls"]["first_liquidation_at_fall_pct"])
        self.assertEqual(r["answer"]["label"], "caution")

    def test_correlated_loan_is_not_hit_by_an_eth_fall(self):
        r = self.run_stress(1000, 700, loan="WETH", collateral="wstETH")
        self.assertIsNone(r["scenarios"]["eth_falls"]["first_liquidation_at_fall_pct"])
        self.assertEqual(r["answer"]["label"], "healthy")

    def test_dollar_loan_close_to_its_limit_is_not_healthy(self):
        r = self.run_stress(1000, 780, collateral="USD3")
        self.assertIsNone(r["scenarios"]["all_crypto_falls"]["first_liquidation_at_fall_pct"])
        self.assertEqual(r["answer"]["label"], "caution")

    def test_already_liquidatable_and_no_debt(self):
        self.assertEqual(self.run_stress(1000, 900)["liquidatable_now"], ["morpho"])
        self.assertEqual(self.run_stress(1000, 0)["answer"]["label"], "no_debt")


class MergeTest(unittest.TestCase):
    BASE = {"label": "no_position", "reason": "x", "confidence": 0.8}

    def test_debt_elsewhere_changes_the_headline(self):
        s = {"answer": {"label": "at_risk", "first_liquidation_at_fall_pct": 7.0, "reason": "r"}, "positions": {"morpho": {}}}
        a = m.wallet_stress_merge(self.BASE, {"ethereum": s, "base": {"available": False}})
        self.assertEqual(a["worst_market"], "ethereum")
        self.assertEqual((a["label"], a["collateral_fall_to_liquidation_pct"], a["health_factor"]), ("at_risk", 7.0, None))

    def test_better_or_missing_crash_test_changes_nothing(self):
        for s in ({}, {"base": {"available": False}}, {"base": {"answer": {"label": "no_debt"}}}):
            self.assertIs(m.wallet_stress_merge(self.BASE, s), self.BASE)
        risky = {"label": "at_risk"}
        self.assertIs(m.wallet_stress_merge(risky, {"base": {"answer": {"label": "healthy", "reason": "r"}}}), risky)

    def test_page_line(self):
        self.assertEqual(m.wallet_crash_html("base", None), "")
        self.assertIn("did not answer", m.wallet_crash_html("base", {"available": False}))
        h = m.wallet_crash_html("arbitrum", {"positions": {"aave": {}, "morpho": {}}, "liquidatable_now": [], "scenarios": {
            "all_crypto_falls": {"first_liquidation_at_fall_pct": 11.0, "first_hit": ["aave"]}}})
        self.assertIn("Arbitrum", h)
        self.assertIn("Aave, Morpho", h)
        self.assertIn("11%", h)


if __name__ == "__main__":
    unittest.main()
