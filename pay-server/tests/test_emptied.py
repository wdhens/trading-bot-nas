"""Offline tests for 3.122.0: a token whose pool was emptied must not look safer than before."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_pay_server import m  # noqa: E402

A, POOL = "0x" + "a1" * 20, "0x" + "b2" * 20


class Emptied(unittest.TestCase):
    def run_with(self, held, now=0.0, moves=20, drained_moves_ago=1, old_state=True):
        """One v2 pool with `held` dollars until `drained_moves_ago` movements ago and `now` dollars after that. One movement per 100 blocks."""
        head = 1000000

        class Fake(m.TradeSim):
            def pools(self):
                if self.block != "latest" and not old_state:
                    raise RuntimeError("missing trie node")
                at = head if self.block == "latest" else int(self.block, 16)
                usd = held if at < head - 100 * drained_moves_ago else now
                return [{"venue": "Uniswap v2", "quote": "weth", "param": 0, "pool": POOL, "quote_usd": usd}]

            def rpc(self, method, params):
                if method == "eth_blockNumber":
                    return hex(head)
                if method == "eth_getBlockByNumber":
                    n = head if params[0] == "latest" else int(params[0], 16)
                    return {"number": hex(n), "timestamp": hex(n // 5)}
                lo, hi = int(params[0]["fromBlock"], 16), int(params[0]["toBlock"], 16)
                blocks = [head - 100 * i for i in range(moves, 0, -1)]
                return [{"transactionHash": hex(b), "blockNumber": hex(b)} for b in blocks if lo <= b <= hi]
        old, chains = m.TradeSim, m.V4_CHAINS
        m.TradeSim, m.V4_CHAINS = Fake, {}
        try:
            return m.build_trade_sim(A, chain="base")
        finally:
            m.TradeSim, m.V4_CHAINS = old, chains

    def verdict(self, s):
        return m.verdict_token_dims("base", A, {"flags": []}, None, None, None, None, None, s)

    def test_emptied_pool_is_avoid_with_its_own_reason(self):
        s = self.run_with(18730.0)
        self.assertEqual(s["emptied"]["held_usd"], 18700.0)
        d = self.verdict(s)
        self.assertEqual((d["decision"], d["evidence"]["kind"]), ("AVOID", "pool_emptied"))
        self.assertIn("the pool was emptied: it held about $18,700", d["reason"])
        self.assertIn("not possible any more", m.sim_sentence(d["factors"]["trade_test"]))

    def test_token_that_moved_on_elsewhere_is_not_called_emptied(self):
        s = self.run_with(18730.0, drained_moves_ago=12)
        self.assertIsNone(s["emptied"])
        self.assertNotIn("pools_empty", s)           # it moved in the last hour: traded where we do not read
        self.assertNotEqual(self.verdict(s)["decision"], "AVOID")

    def test_small_pools_and_unread_history_claim_nothing(self):
        for s in (self.run_with(400.0), self.run_with(18730.0, old_state=False), self.run_with(18730.0, moves=1)):
            self.assertIsNone(s["emptied"])
            self.assertNotEqual(self.verdict(s)["decision"], "AVOID")

    def test_old_state_is_only_used_for_the_look_back(self):
        self.assertEqual(m.TradeSim(A, "base").block, "latest")


class EarlierTrap(unittest.TestCase):
    TRADE = {"tested": True, "buy_ok": True, "sell_ok": False}

    def run_with(self, sim, stored, age_days=1):
        key, state = m.checker_key("token", "base", A), dict(m._CHECKER_STATE)
        m._CHECKER_STATE.update(loaded=True, results={key: dict({"key": key, "subject": "token", "ts": time.time() - age_days * 86400}, **stored)})
        real, log = m._verdict_inputs, m.verdict_log
        m.verdict_log = lambda e: None
        m._verdict_inputs = lambda c, t: {"risk": {"flags": []}, "listing": None, "reserve": None, "peg": None, "liq": None, "owner_kind": None, "sim": dict(sim)}
        try:
            return m.build_verdict_token("base", A)
        finally:
            m._verdict_inputs, m.verdict_log = real, log
            m._CHECKER_STATE.clear()
            m._CHECKER_STATE.update(state)

    def test_failed_sale_stays_avoid_when_nothing_is_left_to_test(self):
        sim = {"tested": False, "pools_empty": True, "why": "x"}
        r = self.run_with(sim, {"decision": "AVOID", "trade": self.TRADE})
        self.assertEqual(r["answer"]["decision"], "AVOID")
        self.assertIn("could be bought but not sold", r["answer"]["reason"])
        # the answer that is stored now still knows it at the next check, but not for ever
        again = {"decision": "AVOID", "trade": r["factors"]["trade_test"]}
        self.assertEqual(self.run_with(sim, again)["answer"]["decision"], "AVOID")
        again["trade"]["earlier_trap"]["ts"] -= 31 * 86400
        self.assertNotEqual(self.run_with(sim, again)["answer"]["decision"], "AVOID")

    def test_other_earlier_answers_do_not_count(self):
        sim = {"tested": False, "pools_empty": True, "why": "x"}
        for stored in ({"decision": "CAUTION", "trade": self.TRADE}, {"decision": "AVOID", "trade": dict(self.TRADE, sell_ok=True, round_trip_loss_pct=0.6)},
                       {"decision": "AVOID", "trade": {"tested": True, "buy_ok": False}}, {"decision": "AVOID", "trade": None}):
            self.assertNotEqual(self.run_with(sim, stored)["answer"]["decision"], "AVOID", stored)
        self.assertNotEqual(self.run_with(sim, {"decision": "AVOID", "trade": self.TRADE}, 31)["answer"]["decision"], "AVOID")

    def test_a_new_test_replaces_the_old_finding(self):
        r = self.run_with({"tested": True, "venue": "Uniswap v2", "buy_ok": True, "sell_ok": True, "buy_tax_pct": 0.0, "sell_tax_pct": 0.0, "round_trip_loss_pct": 0.6},
                          {"decision": "AVOID", "trade": self.TRADE})
        self.assertNotEqual(r["answer"]["decision"], "AVOID")


if __name__ == "__main__":
    unittest.main()
