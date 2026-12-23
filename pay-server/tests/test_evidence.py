"""Offline tests for 3.118.0: why a token is not clean, and AVOID only with a reason beyond the code."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_pay_server import m  # noqa: E402

A = "0x" + "a1" * 20
DEEP = {"depth_usd": 900000.0, "venue": "Uniswap v3", "money_age": {"hour_ago": 1.0}}
THIN = {"depth_usd": 4000.0, "venue": "Uniswap v2", "money_age": {"hour_ago": 1.0}}


def sim(impact=0.4, **kw):
    size = {"usd": 1000.0, "ok": True, "price_impact_pct": impact, "usd_at_5pct": 90.0 if impact > 5 else None}
    return dict({"tested": True, "venue": "Uniswap v2", "buy_ok": True, "sell_ok": True, "buy_tax_pct": 0.0, "sell_tax_pct": 0.0,
                 "round_trip_loss_pct": 0.6, "size_test": size}, **kw)


def check(flags, liq=DEEP, owner=None, s=None):
    return m.verdict_token_dims("base", A, {"flags": flags}, None, None, None, liq, owner, s)


class Evidence(unittest.TestCase):
    def test_switches_with_a_working_sale_are_caution(self):
        d = check(["trading_switch", "active_owner"], owner="wallet", s=sim())
        self.assertEqual((d["decision"], d["evidence"]["kind"]), ("CAUTION", "owner_powers"))
        self.assertIn("switch trading on or off", d["evidence"]["owner_could"])

    def test_switches_stay_avoid_without_a_good_sale(self):
        flags = ["trading_switch", "active_owner"]
        for s in (None, {"tested": False, "why": "x"}):              # no test trade: the code alone is not enough for AVOID
            self.assertEqual(check(flags, owner="wallet", s=s)["decision"], "CAUTION", s)
        for s in (sim(sell_ok=False), sim(buy_ok=False), sim(sell_tax_pct=30.0),
                  sim(owner_test={"can_trap_buyers": True, "how": ["pause"]})):
            self.assertEqual(check(flags, owner="wallet", s=s)["decision"], "HIGH_RISK_FOUND", s)

    def test_kinds(self):
        kind = lambda *a, **k: check(*a, **k)["evidence"]["kind"]
        self.assertEqual(kind([], s=sim()), "nothing_found")
        self.assertEqual(kind([], THIN, s=sim(40.0)), "small_market")
        self.assertEqual(kind(["can_mint"], owner="contract", s=sim()), "usual_powers")
        self.assertEqual(kind(["can_mint", "active_owner"], owner="wallet", s=sim()), "owner_powers")
        self.assertEqual(kind([], s=sim(sell_tax_pct=20.0)), "measured_problem")
        self.assertEqual(kind([], s=sim(buy_ok=False)), "measured_problem")
        self.assertEqual(kind([], s=None), "not_measured")
        self.assertEqual(kind([], None, s={"tested": False, "pools_empty": True, "why": "x"}), "no_market")
        self.assertEqual(kind(["active_owner"], owner="wallet", s=sim(insider_exit={"your_sale_after_owner_sells_pct": 4.0})), "owner_can_hurt")

    def test_lists_are_separate(self):
        e = check(["upgradeable_proxy"], owner="contract", s=sim())["evidence"]
        self.assertEqual((e["owner_could"], len(e["usual_for_established"]), len(e["measured"])), ([], 1, 2))
        self.assertIn("stays under 5%", check([], THIN, s=sim(40.0))["evidence"]["measured"][1])

    def test_a_rule_change_is_not_reported_as_a_token_change(self):
        old = {"dims": {"contract": "critical"}, "factors": ["can_mint"], "decision": "HIGH_RISK_FOUND"}
        new = {"ts": 1, "dims": {"contract": "elevated"}, "factors": ["can_mint"], "decision": "CAUTION", "rules": m.VERDICT_RULES}
        self.assertIsNone(m.track_diff(old, new))
        self.assertEqual(m.track_diff(old, dict(new, factors=[]))["flags_removed"], ["can_mint"])
        self.assertIsNotNone(m.track_diff(dict(old, rules=m.VERDICT_RULES), new))

    def test_stored_avoid_on_switches_alone_is_converted(self):
        for r in m.census_results().values():
            if r["decision"] == "HIGH_RISK_FOUND" and r["trade"].get("sell_ok"):
                t = r["trade"]
                self.assertTrue(t["owner_can_trap_buyers"] or max(t["buy_tax_pct"] or 0, t["sell_tax_pct"] or 0, t["round_trip_loss_pct"] or 0) >= 10, r["symbol"])

    def test_public_page_shows_the_kind(self):
        d = check(["can_mint", "active_owner"], owner="wallet", s=sim())
        resp = {"answer": {"subject": "token", "symbol": "<b>X", "decision": d["decision"], "confidence": 0.9, "reason": d["reason"]},
                "dimensions": d["dimensions"], "factors": d["factors"], "evidence": d["evidence"], "query": {"token": A, "chain": "base"}}
        s = json.loads(json.dumps(m.checker_summary(resp, "k")))
        page = m.checker_result_page(s)
        self.assertIn("Caution: owner keeps control", page)
        self.assertIn("What the owner could still do", page)
        self.assertNotIn("<b>X", page)


class NoMarket(unittest.TestCase):
    """"No market" is a hard thing to say, so it needs an empty pool and a token that stopped moving."""

    def run_with(self, logs):
        class Fake(m.TradeSim):
            def pools(self):
                return [{"venue": "Uniswap v2", "quote": "weth", "pool": A, "param": 0, "quote_usd": 0.4}]

            def rpc(self, method, params):
                if method == "eth_blockNumber":
                    return hex(50000)
                if method == "eth_getBlockByNumber":          # 0.2 seconds per block, as on Base
                    return {"timestamp": hex(10 ** 9 + int(params[0], 16) // 5)}
                if logs is None:
                    raise RuntimeError("no answer")
                NoMarket.asked = int(params[0]["toBlock"], 16) - int(params[0]["fromBlock"], 16)
                return [{"transactionHash": "0x{:064x}".format(i)} for i in range(logs) for _ in range(2)]
        old, chains = m.TradeSim, m.V4_CHAINS
        m.TradeSim, m.V4_CHAINS = Fake, {}
        try:
            return m.build_trade_sim(A, chain="base")
        finally:
            m.TradeSim, m.V4_CHAINS = old, chains

    def test_empty_and_still_is_no_market(self):
        r = self.run_with(2)
        self.assertTrue(r["pools_empty"])
        self.assertEqual(r["moves_last_hour"], 2)
        self.assertEqual(self.asked, 18000)      # an hour of 0.2 second blocks

    def test_empty_but_moving_is_not_tested(self):
        r = self.run_with(9)
        self.assertNotIn("pools_empty", r)
        self.assertIn("moved 9 times", r["why"])

    def test_unread_moves_never_give_no_market(self):
        self.assertNotIn("pools_empty", self.run_with(None))


class RouteNotToken(unittest.TestCase):
    """A sale that fails because of our own route is "not tested", a sale the token refuses stays "cannot be sold"."""

    def run_with(self, error, works_at=(), hook="0x" + "00" * 20, odd=()):
        class Fake(m.V4Sim):
            def pools(self):
                self.odd = set(odd)
                return [{"venue": "Uniswap v4", "quote": "eth", "pool": A, "param": 0, "quote_usd": 9000.0, "key": "0" * 280 + hook[2:]}]

            def quote_in(self, p, usd):
                return 1000

            def buy_block(self, p, usdc_in):
                return {}

            def run(self, blocks, at="latest"):
                return [{"calls": [{"status": "0x1"}, {"status": "0x1", "returnData": "0x{:064x}".format(10 ** 6)}]}]

            def round_trip(self, p, amount, usdc_in, owner_calls=None, delayed=False):
                ok = amount in works_at
                return {"ok": ok, "bought": True, "got": 990 * amount // 10 ** 6 if ok else 0, "owner_ok": None,
                        "sell": {"status": "0x1"} if ok else {"error": {"data": error}}}

            def rpc(self, method, params):
                return "0x00"

        class NoOther(m.TradeSim):
            def pools(self):
                return []
        old = m.TradeSim, m.V4Sim
        m.TradeSim, m.V4Sim = NoOther, Fake
        try:
            return m.build_trade_sim(A, chain="base")
        finally:
            m.TradeSim, m.V4Sim = old

    def test_rounding_token_that_sells_at_another_amount(self):
        r = self.run_with(m.V4_NOT_SETTLED, works_at=(int(10 ** 6 * 0.5),))
        self.assertTrue(r["sell_ok"])
        self.assertNotIn("largest_sale_that_worked_pct", r)

    def test_token_that_delivers_less_is_not_tested(self):
        r = self.run_with(m.V4_NOT_SETTLED)
        self.assertFalse(r["tested"], r)
        self.assertNotIn("sell_ok", r)

    def test_unknown_hook_is_not_tested(self):
        hook = "0x" + "ab" * 20
        self.assertFalse(self.run_with("0x12345678", hook=hook, odd=(hook,))["tested"])

    def test_a_refusal_by_the_token_stays(self):
        r = self.run_with("0x12345678")
        self.assertTrue(r["tested"])
        self.assertFalse(r["sell_ok"])


if __name__ == "__main__":
    unittest.main()


class PoolsFromRecentTrades(unittest.TestCase):
    def test_key_of_the_pool_in_use_is_found(self):
        hook = "0x" + "cd" * 20

        class Fake(m.V4Sim):
            def rpc(self, method, params):
                if method == "eth_blockNumber":
                    return hex(50000)
                if method == "eth_getBlockByNumber":
                    return {"timestamp": hex(10 ** 9 + int(params[0], 16) // 5)}
                if method == "eth_getLogs":
                    return [{"transactionHash": "0x01"}]
                return {"logs": [{"address": self.v4["manager"], "topics": [m.V4_SWAP_TOPIC, "0x" + "11" * 32]}]}

            def run(self, blocks, at="latest"):
                words = (0, int(A, 16), 3000, 60, int(hook, 16))
                return [{"calls": [{"status": "0x1", "returnData": "0x" + "".join("{:064x}".format(w) for w in words)}]}]
        s = Fake(A, "base")
        self.assertEqual(s.traded_keys(), [("eth", m.V4_ZERO, 3000, 60, hook)])
        self.assertEqual(s.odd, {hook})


class RefusalMustRepeat(unittest.TestCase):
    def run_with(self, sales, bought=True):
        """sales: result of each sale at full size, in order; smaller and later sales fail with the first test."""
        sales, state = list(sales), {"ok": sales[0]}

        class Fake(m.TradeSim):
            def __init__(self, token, chain):
                super().__init__(token, chain)

            def pools(self):
                return [{"venue": "Uniswap v2", "quote": "weth", "pool": A, "param": 0, "quote_usd": 90000.0}]

            def run(self, blocks, at="latest"):
                return [{"calls": [{"status": "0x1"}, {"status": "0x1", "returnData": "0x{:064x}".format(10 ** 6)}]}]

            def round_trip(self, p, amount, usdc_in, owner_calls=None, delayed=False):
                if amount == 10 ** 6 and not delayed and sales:
                    state["ok"] = sales.pop(0)
                ok = state["ok"]
                return {"ok": ok, "bought": bought, "got": 4 * 10 ** 15 if ok else 0, "owner_ok": None, "sell": {"status": "0x1" if ok else "0x0"}}

            def rpc(self, method, params):
                return "0x00"
        old, chains, nap = m.TradeSim, m.V4_CHAINS, m.time.sleep
        m.TradeSim, m.V4_CHAINS, m.time.sleep = Fake, {}, lambda sec: None
        try:
            return m.build_trade_sim(A, chain="base")
        finally:
            m.TradeSim, m.V4_CHAINS, m.time.sleep = old, chains, nap

    def test_refused_once_then_fine(self):
        self.assertTrue(self.run_with([False, True, True])["sell_ok"])

    def test_refused_twice(self):
        r = self.run_with([False, False])
        self.assertTrue(r["tested"])
        self.assertFalse(r["sell_ok"])

    def test_purchase_that_did_not_repeat_proves_nothing(self):
        self.assertFalse(self.run_with([False, False], bought=False)["tested"])


class NewPoolMoney(unittest.TestCase):
    def test_new_money_is_its_own_kind(self):
        d = check([], liq=dict(DEEP, money_age={"hour_ago": 0.0, "day_ago": 0.0}), s=sim())
        self.assertEqual((d["decision"], d["evidence"]["kind"]), ("HIGH_RISK_FOUND", "new_market"))
        self.assertTrue(any("less than an hour" in x for x in d["evidence"]["measured"]))

    def test_a_refused_sale_stays_the_main_finding(self):
        d = check([], liq=dict(DEEP, money_age={"hour_ago": 0.0}), s=sim(sell_ok=False))
        self.assertEqual(d["evidence"]["kind"], "measured_problem")

    def test_unread_age_is_never_clean(self):
        d = check([], liq=dict(DEEP, money_age=None), s=sim())
        self.assertEqual(d["decision"], "INSUFFICIENT_DATA")
        self.assertTrue(any("could not read how long" in x for x in d["evidence"]["measured"]))

    def v4(self, old_state, logs):
        class Fake(m.V4Sim):
            def rpc(self, method, params):
                if method == "eth_getLogs":
                    return logs
                n = 100000 if params[0] == "latest" else int(params[0], 16)
                return {"number": hex(n), "timestamp": hex(10 ** 9 + n // 5)}

            def run(self, blocks, at="latest"):
                v = (1000, 5, 7, 9) if at == "latest" else old_state
                if v is None:
                    raise RuntimeError("no old state")
                return [{"calls": [{"status": "0x1", "returnData": "0x{:064x}".format(x)} for x in v]}]
        return Fake(A, "base").money_age({"key": "00" * 160})

    def test_v4_from_old_state(self):
        self.assertEqual(self.v4((0, 0, 0, 9), [])["hour_ago"], 0.0)
        self.assertEqual(self.v4((900, 5, 7, 9), [])["hour_ago"], 0.9)

    def test_v4_from_events(self):
        word = "{:064x}".format
        add = {"topics": [m.V4_LIQUIDITY_TOPIC], "data": "0x" + word(0) + word(0) + word(950) + word(0)}
        self.assertEqual(self.v4(None, [])["hour_ago"], 1.0)
        self.assertEqual(self.v4(None, [add])["hour_ago"], 0.05)
        self.assertEqual(self.v4(None, [{"topics": [m.V4_INIT_TOPIC], "data": "0x"}])["hour_ago"], 0.0)
