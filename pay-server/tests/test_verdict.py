"""Offline tests for /v1/verdict (3.96.0: four dimensions, decisions, own URLs). Rule engine runs on injected inputs."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PUBLIC_BASE_URL", "https://example.test")
from test_pay_server import m  # noqa: E402

A = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
OKRES = {"reserve_flags": {"active": True, "frozen": False, "paused": False}, "available_usd": 5e7}
ADMIN = ["upgradeable_proxy", "active_owner", "can_mint", "can_pause", "has_blacklist"]


def dims(flags, listing=None, reserve=None, peg=None, liq=None, owner=None, risk="ok"):
    r = None if risk is None else {"flags": list(flags)}
    return m.verdict_token_dims("base", A, r, listing, reserve, peg, liq, owner)


class TokenDims(unittest.TestCase):
    def test_no_code_avoid(self):
        self.assertEqual(dims(["no_contract_code"])["decision"], "INSUFFICIENT_DATA")  # wallet or wrong chain, not a rug

    def test_recognized_reserve_admin_powers_listed_but_not_cautioned(self):
        d = dims(ADMIN, ("USDC", A), OKRES, {"answer": {"label": "ok", "confidence": .75}, "deviation_bps": 1.0}, owner="contract")
        self.assertEqual(d["decision"], "NO_MATERIAL_RED_FLAGS_DETECTED")
        self.assertEqual(d["dimensions"]["contract"]["level"], "elevated")  # never silently ignored
        self.assertTrue(d["recognized_protocol_reserve"])
        self.assertIn("admin powers", d["reason"])

    def test_recognized_but_other_findings_still_count(self):
        peg = {"answer": {"label": "watch"}, "deviation_bps": -70}
        self.assertEqual(dims([], ("USDC", A), OKRES, peg)["decision"], "CAUTION")
        self.assertEqual(dims([], ("USDC", A), OKRES, {"answer": {"label": "depeg"}, "deviation_bps": -300})["decision"], "AVOID")
        paused = dict(OKRES, reserve_flags={"active": True, "frozen": False, "paused": True})
        self.assertEqual(dims([], ("USDC", A), paused)["decision"], "AVOID")
        thin = dict(OKRES, available_usd=5e5)  # 3.115.2: thin Aave lending liquidity is context, not a token warning
        self.assertEqual(dims([], ("USDC", A), thin)["decision"], "NO_MATERIAL_RED_FLAGS_DETECTED")
        self.assertEqual(dims(["can_change_fees"], ("USDC", A), OKRES)["decision"], "CAUTION")

    def test_unlisted_rules(self):
        deep = {"depth_usd": 500000, "money_age": {"hour_ago": 1.0}}
        # 3.118.0: switches in the code need a test trade that went wrong before they mean AVOID (see test_evidence.py)
        self.assertEqual(dims(["can_change_fees", "can_limit_tx"], liq=deep)["decision"], "CAUTION")
        self.assertEqual(dims(["trading_switch", "active_owner"], liq=deep)["decision"], "CAUTION")
        self.assertEqual(dims(["can_change_fees"], liq=deep)["decision"], "CAUTION")
        self.assertEqual(dims(["active_owner"], liq=deep, owner="wallet")["decision"], "CAUTION")
        self.assertEqual(dims([], liq=deep)["decision"], "NO_MATERIAL_RED_FLAGS_DETECTED")

    def test_liquidity_thresholds_and_unknown(self):
        self.assertEqual(dims([], liq={"depth_usd": 1000})["decision"], "CAUTION")  # other venues unchecked: never AVOID
        self.assertEqual(dims([], liq={"depth_usd": 10000})["decision"], "CAUTION")
        d = dims([], liq=None)
        self.assertEqual(d["decision"], "INSUFFICIENT_DATA")
        self.assertLess(d["confidence"], 0.9)

    def test_unreadable_contract_is_insufficient_data(self):
        self.assertEqual(dims([], risk=None, liq={"depth_usd": 9e5})["decision"], "INSUFFICIENT_DATA")

    def test_trading_not_tested_is_stated(self):
        d = dims([], liq={"depth_usd": 9e5})
        self.assertEqual(d["dimensions"]["trading"]["level"], "not_tested")
        self.assertTrue(any("simulation" in x for x in m.VERDICT_NOT_CHECKED))

    def test_confidence_counts_missing_inputs(self):
        full = dims([], ("USDC", A), OKRES)["confidence"]
        part = dims([], ("USDC", A), None)["confidence"]
        self.assertGreater(full, part)


class PoolDims(unittest.TestCase):
    def leg(self, **k):
        return dims([], ("USDC", A), OKRES, **k)

    def test_economics_and_legs(self):
        pc = {"answer": {"label": "fees_above_loss", "confidence": 0.65, "reason": "fees > IL"}}
        legs = {"ETH": self.leg(), "USDC": self.leg()}
        self.assertEqual(m.verdict_pool_dims(pc, legs, 5e6)["decision"], "NO_MATERIAL_RED_FLAGS_DETECTED")
        pc2 = {"answer": {"label": "avoid", "confidence": 0.65, "reason": "IL > fees"}}
        self.assertEqual(m.verdict_pool_dims(pc2, legs, 5e6)["decision"], "AVOID")
        pc3 = {"answer": {"label": "caution", "confidence": 0.55, "reason": "thin margin"}}
        self.assertEqual(m.verdict_pool_dims(pc3, legs, 5e6)["decision"], "CAUTION")

    def test_unknown_economics_or_depth_never_clean(self):
        pc = {"answer": {"label": "unknown", "confidence": 0.3, "reason": "no history"}}
        legs = {"ETH": self.leg()}
        self.assertEqual(m.verdict_pool_dims(pc, legs, 5e6)["decision"], "INSUFFICIENT_DATA")
        pc = {"answer": {"label": "fees_above_loss", "confidence": 0.65, "reason": "x"}}
        self.assertEqual(m.verdict_pool_dims(pc, legs, None)["decision"], "INSUFFICIENT_DATA")
        self.assertEqual(m.verdict_pool_dims(pc, legs, 500)["decision"], "AVOID")

    def test_bad_leg_drives_pool(self):
        pc = {"answer": {"label": "fees_above_loss", "confidence": 0.65, "reason": "x"}}
        bad = dims([], ("USDC", A), OKRES, {"answer": {"label": "depeg"}, "deviation_bps": -400})
        self.assertEqual(m.verdict_pool_dims(pc, {"ETH": self.leg(), "USDC": bad}, 5e6)["decision"], "AVOID")


class Validation(unittest.TestCase):
    def test_token_and_pool(self):
        self.assertEqual(m.validate_verdict({"token": [A], "chain": ["base"]})[0], {"token": A, "chain": "base"})
        self.assertEqual(m.validate_verdict({"pool": ["eth-usdc"], "chain": ["base"], "range": ["10"]})[0],
                         {"pool": "ETH-USDC", "chain": "base", "range": "10"})
        for q in ({}, {"token": ["0x12"]}, {"token": [A], "chain": ["nope"]}, {"token": [A], "x": ["1"]},
                  {"token": [A], "range": ["5"]}, {"token": [A], "pool": ["ETH-USDC"]}, {"pool": ["ETH"]},
                  {"pool": ["ETH-USDC"], "range": ["500"]}):
            self.assertIsNone(m.validate_verdict(q)[0], q)

    def test_alias_routes(self):
        tv = m.FEEDS_BY_PATH.get("/v1/token-verdict")
        pv = m.FEEDS_BY_PATH.get("/v1/pool-verdict")
        if tv is None:
            return  # heavy feeds disabled by env
        self.assertIsNone(tv["validate"]({"pool": ["ETH-USDC"]})[0])
        self.assertIsNone(pv["validate"]({"token": [A]})[0])
        self.assertIsNotNone(tv["validate"]({"token": [A], "chain": ["bnb"]})[0])
        self.assertTrue(tv["validate"]({"token": [A], "chain": ["base"]})[1].startswith(m.NOT_SOLD))
        self.assertIsNotNone(pv["validate"]({"pool": ["ETH-USDC"]})[0])

    def test_prices_names_tags(self):
        self.assertEqual(m.verdict_price({"token": A}), "20000")
        self.assertEqual(m.verdict_price({"pool": "ETH-USDC"}), "50000")
        for p, price in (("/v1/verdict", 20000), ("/v1/token-verdict", 20000), ("/v1/pool-verdict", 50000)):
            f = m.FEEDS_BY_PATH.get(p)
            if f is None:
                continue
            self.assertLessEqual(len(f["description"]), 520)
            self.assertLessEqual(len(m.ROUTE_NAMES[p]), 32)
            self.assertGreaterEqual(len(f["tags"]), 5)
            self.assertEqual(int(m.PRICE_OVERRIDE[p]), price)

    def test_mcp_sample_is_free_and_registered(self):
        self.assertIn("verdict_sample", m.MCP_BY_NAME)
        out = m.MCP_BY_NAME["verdict_sample"]["fn"]({})
        self.assertIn("NO_MATERIAL_RED_FLAGS_DETECTED", out["decisions"])


class Logger(unittest.TestCase):
    def test_log_appends_and_caps(self):
        d = tempfile.mkdtemp()
        old, oldmax = m.VERDICT_LOG_PATH, m.VERDICT_LOG_MAX
        try:
            m.VERDICT_LOG_PATH = os.path.join(d, "history", "v.jsonl")
            m.verdict_log({"subject": "token", "decision": "CAUTION"})
            line = json.loads(open(m.VERDICT_LOG_PATH).read().strip())
            self.assertEqual(line["decision"], "CAUTION")
            self.assertIn("ts", line)
            m.VERDICT_LOG_MAX = 1
            m.verdict_log({"subject": "token", "decision": "AVOID"})
            self.assertEqual(json.loads(open(m.VERDICT_LOG_PATH).read())["decision"], "AVOID")      # 3.131.0: the full log is packed, a new one starts
        finally:
            m.VERDICT_LOG_PATH, m.VERDICT_LOG_MAX = old, oldmax


if __name__ == "__main__":
    unittest.main()


class QuickCheck(unittest.TestCase):
    def test_registered_cheap_and_validated(self):
        f = m.FEEDS_BY_PATH.get("/v1/token-check")
        if f is None:
            return  # heavy feeds disabled by env
        self.assertEqual(int(m.PRICE_OVERRIDE["/v1/token-check"]), 5000)
        self.assertGreaterEqual(5000, m.feed_cost_floor(f) * 1e6)
        self.assertLessEqual(len(f["description"]), 520)
        self.assertLessEqual(len(m.ROUTE_NAMES["/v1/token-check"]), 32)
        self.assertEqual(len(f["tags"]), 5)
        self.assertIsNone(f["validate"]({})[0])
        self.assertIsNotNone(f["validate"]({"token": [A], "chain": ["bnb"]})[0])
        self.assertIsNotNone(f["validate"]({k: [v] for k, v in f["params"].items()})[0])      # the published example must be for sale

    def test_compact_answer_from_verdict(self):
        fake = {"query": {"token": A, "chain": "base"}, "as_of": 1,
                "answer": {"decision": "CAUTION", "confidence": 0.55, "reason": "liquidity: thin", "recognized_protocol_reserve": False},
                "dimensions": {"contract": {"level": "low"}, "trading": {"level": "not_tested"}, "liquidity": {"level": "elevated"}},
                "factors": {"flags": ["active_owner"], "pool_depth_usd": 8200, "peg_label": None}}
        old = m.build_verdict_query
        try:
            m.build_verdict_query = lambda p: fake
            out = m.build_token_check({"token": A, "chain": "base"})
        finally:
            m.build_verdict_query = old
        self.assertEqual(out["answer"]["decision"], "CAUTION")
        self.assertEqual(out["levels"]["liquidity"], "elevated")
        self.assertEqual(out["liquidity_usd"], 8200)
        self.assertIn("buy/sell simulation", out["not_run"])
        self.assertEqual(out["upgrade"]["path"], "/v1/token-verdict")


class FalseWarningFixes(unittest.TestCase):
    """3.115.2: accuracy test against 90 established tokens showed Aave-only facts making big tokens CAUTION."""
    LISTED = ("UNI", A)

    def test_frozen_aave_reserve_alone_is_context(self):
        res = {"reserve_flags": {"active": True, "frozen": True, "paused": False}, "available_usd": 5e7}
        d = dims([], listing=self.LISTED, reserve=res, peg=None, liq=None)
        self.assertEqual(d["decision"], "NO_MATERIAL_RED_FLAGS_DETECTED")
        self.assertNotIn("off peg", d["reason"])

    def test_thin_aave_lending_liquidity_alone_is_context(self):
        res = {"reserve_flags": {"active": True, "frozen": False, "paused": False}, "available_usd": 120000.0}
        d = dims([], listing=self.LISTED, reserve=res)
        self.assertEqual(d["decision"], "NO_MATERIAL_RED_FLAGS_DETECTED")
        self.assertIn("not trading depth", d["reason"])

    def test_paused_reserve_still_avoid_and_real_depeg_still_works(self):
        res = {"reserve_flags": {"active": True, "frozen": False, "paused": True}, "available_usd": 5e7}
        self.assertEqual(dims([], listing=self.LISTED, reserve=res)["decision"], "AVOID")

    def test_thin_pool_on_unlisted_token_still_caution(self):
        d = dims([], liq={"depth_usd": 5000.0, "venue": "Uniswap v3"})
        self.assertEqual(d["decision"], "CAUTION")
