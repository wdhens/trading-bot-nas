"""Offline tests for /v1/verdict (3.95.0). Rule engine runs on injected inputs, no RPC."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PUBLIC_BASE_URL", "https://example.test")
from test_pay_server import m  # noqa: E402

A = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
UNL = "0x" + "ab" * 20


def risk(*flags):
    return {"flags": list(flags)}


class TokenGrade(unittest.TestCase):
    def g(self, flags, listing=None, reserve=None, peg=None):
        return m.verdict_token_grade("base", A, risk(*flags), listing, reserve, peg)

    def test_no_code_avoid(self):
        self.assertEqual(self.g(["no_contract_code"])["grade"], "avoid")

    def test_listed_issuer_powers_ok(self):
        r = self.g(["upgradeable_proxy", "active_owner", "can_mint", "can_pause", "has_blacklist"], ("USDC", A),
                   {"reserve_flags": {"active": True, "frozen": False, "paused": False}},
                   {"answer": {"label": "ok", "confidence": 0.75}, "deviation_bps": 1.2})
        self.assertEqual(r["grade"], "low_risk")

    def test_listed_paused_avoid_frozen_caution(self):
        mk = lambda **k: {"reserve_flags": dict({"active": True, "frozen": False, "paused": False}, **k)}
        self.assertEqual(self.g([], ("USDC", A), mk(paused=True))["grade"], "avoid")
        self.assertEqual(self.g([], ("USDC", A), mk(frozen=True))["grade"], "caution")

    def test_depeg_and_watch(self):
        ok = {"reserve_flags": {"active": True, "frozen": False, "paused": False}}
        self.assertEqual(self.g([], ("USDC", A), ok, {"answer": {"label": "depeg"}, "deviation_bps": -300})["grade"], "avoid")
        self.assertEqual(self.g([], ("USDC", A), ok, {"answer": {"label": "watch"}, "deviation_bps": -70})["grade"], "caution")

    def test_unlisted_rules(self):
        self.assertEqual(self.g(["can_change_fees", "can_limit_tx"])["grade"], "avoid")
        self.assertEqual(self.g(["trading_switch", "active_owner"])["grade"], "avoid")
        self.assertEqual(self.g(["can_change_fees"])["grade"], "caution")
        self.assertEqual(self.g(["active_owner"])["grade"], "caution")
        self.assertEqual(self.g([])["grade"], "caution")  # clean but unvetted never low_risk

    def test_reserve_unreadable_lowers_confidence(self):
        self.assertLess(self.g([], ("USDC", A), None)["confidence"], 0.8)


class PoolGrade(unittest.TestCase):
    def test_worst_of(self):
        leg = lambda g: {"grade": g, "confidence": 0.8, "reason": "x"}
        pc = {"answer": {"label": "enter_ok", "confidence": 0.65, "reason": "fees > IL"}}
        self.assertEqual(m.verdict_pool_grade(pc, {"ETH": leg("low_risk"), "USDC": leg("low_risk")})["grade"], "low_risk")
        r = m.verdict_pool_grade(pc, {"ETH": leg("low_risk"), "USDC": leg("avoid")})
        self.assertEqual(r["grade"], "avoid")
        self.assertEqual(r["confidence"], 0.65)
        pc2 = {"answer": {"label": "avoid", "confidence": 0.65, "reason": "IL > fees"}}
        self.assertEqual(m.verdict_pool_grade(pc2, {"ETH": leg("low_risk")})["grade"], "avoid")

    def test_unknown_economics_never_low_risk(self):
        pc = {"answer": {"label": "unknown", "confidence": 0.3, "reason": "no history"}}
        self.assertEqual(m.verdict_pool_grade(pc, {"ETH": {"grade": "low_risk", "confidence": .8, "reason": ""}})["grade"], "unknown")


class Validation(unittest.TestCase):
    def test_token(self):
        self.assertEqual(m.validate_verdict({"token": [A.upper().replace("0X", "0x")], "chain": ["base"]})[0],
                         {"token": A, "chain": "base"})
        for q in ({}, {"token": ["0x12"]}, {"token": [A], "chain": ["nope"]}, {"token": [A], "x": ["1"]},
                  {"token": [A], "range": ["5"]}, {"token": [A], "pool": ["ETH-USDC"]}):
            self.assertIsNone(m.validate_verdict(q)[0], q)

    def test_pool(self):
        self.assertEqual(m.validate_verdict({"pool": ["eth-usdc"], "chain": ["base"], "range": ["10"]})[0],
                         {"pool": "ETH-USDC", "chain": "base", "range": "10"})
        for q in ({"pool": ["ETH"]}, {"pool": ["ETH-USDC"], "range": ["500"]}, {"pool": ["ETH-USDC"], "chain": ["x"]}):
            self.assertIsNone(m.validate_verdict(q)[0], q)

    def test_price_and_registration(self):
        self.assertEqual(m.verdict_price({"token": A}), "30000")
        self.assertEqual(m.verdict_price({"pool": "ETH-USDC"}), "50000")
        f = m.FEEDS_BY_PATH.get("/v1/verdict")
        if f is not None:
            self.assertLessEqual(len(f["description"]), 500)
            self.assertLessEqual(len(m.ROUTE_NAMES["/v1/verdict"]), 32)


if __name__ == "__main__":
    unittest.main()
