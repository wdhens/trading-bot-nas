"""3.127.1: our own test wallet must never be the reason that a purchase or a sale fails (fault found on 24 Dec 2026)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_trade_sim import OWNER, POOL, T, U  # noqa: E402
from test_verdict import m  # noqa: E402

B = m.SIM_CHAINS["base"]
USDC, WETH = B["usdc"], B["weth"]


class MovingPrice:
    """A token with one pool against dollars. Between two simulations the native coin buys a little less, as on the real chain.
    refuse_buy: the token itself refuses every purchase. blocked: it refuses every sale. trap: the owner's pause works."""

    def __init__(self, refuse_buy=False, blocked=False, code="", trap=False, step=10, tax=0, max_share=1.0):
        self.refuse_buy, self.blocked, self.code, self.trap, self.step = refuse_buy, blocked, code, trap, step
        self.tax, self.max_share = tax, max_share
        self.runs, self.short = 0, 0

    def __call__(self, url, method, params, timeout=8):
        if method == "eth_getCode":
            return "0x" + self.code
        if method == "eth_getBlockByNumber":
            return {"number": "0x64", "timestamp": "0x3e8"}
        assert method == "eth_simulateV1", method
        self.runs += 1
        dollars = 60_000_000 - self.step * self.runs * 1000          # each run a little less than the run before
        have, tokens, paused, out = {}, {}, False, []
        for b in params[0]["blockStateCalls"]:
            calls = []
            for c in b["calls"]:
                sel, to, who, d = c["data"][2:10], c["to"], c["from"], c["data"][10:]
                r = {"status": "0x1", "returnData": "0x" + U(0), "logs": []}
                bad = {"status": "0x0", "returnData": "0x", "logs": []}
                if sel == "e6a43905" and USDC[2:] in d:
                    r["returnData"] = "0x" + U(int(POOL, 16))
                elif sel == "70a08231":
                    owner = d[-40:]
                    r["returnData"] = "0x" + U(50_000_000_000 if owner == POOL[2:] else (have if to == USDC else tokens).get(owner, 0))
                elif sel == "8456cb59":
                    paused = self.trap
                elif sel == "5c11d795":
                    n, path_in = int(d[:64], 16), d[6 * 64:][24:64]
                    if path_in == USDC[2:]:
                        if n > have.get(who[2:], 0):
                            self.short += 1
                            r = bad
                        elif self.refuse_buy:
                            r = bad
                        else:
                            have[who[2:]] -= n
                            got = n * 1000 - self.runs * 100         # and the token's own price moves too
                            tokens[who[2:]] = got
                            r["logs"] = [{"address": T, "topics": [m.SIM_TRANSFER_TOPIC, "0x" + m._addr_arg(POOL), "0x" + m._addr_arg(who)], "data": "0x" + U(got)}]
                    elif self.blocked or paused or n > tokens.get(who[2:], 0) * self.max_share:
                        r = bad
                    else:
                        tokens[who[2:]] -= n
                        have[who[2:]] = have.get(who[2:], 0) + n * 995 // 1_000_000
                        r["logs"] = [{"address": T, "topics": [m.SIM_TRANSFER_TOPIC, "0x" + m._addr_arg(who), "0x" + m._addr_arg(POOL)], "data": "0x" + U(n * (100 - self.tax) // 100)}]
                elif to in (B.get("router"), B.get("v3_router")) or sel in ("04e45aaf", "a026383e", "88cd821e"):
                    have[who[2:]] = have.get(who[2:], 0) + dollars
                calls.append(r)
            out.append({"calls": calls})
        return out


class SpareDollarsTest(unittest.TestCase):
    def sim(self, owner="", **kw):
        self.chain = MovingPrice(**kw)
        old = m._rpc, m._token_usd
        m._rpc, m._token_usd = self.chain, lambda *a: 3000.0
        try:
            return m.build_trade_sim(T, owner)
        finally:
            m._rpc, m._token_usd = old

    def test_ordinary_token_is_not_blamed_when_the_price_moves(self):
        s = self.sim()
        self.assertEqual((s["tested"], s["buy_ok"], s["sell_ok"]), (True, True, True), s)
        self.assertNotIn("purchase_refused_above", s)
        self.assertNotIn("largest_sale_that_worked_pct", s)
        self.assertLess(abs(s["round_trip_loss_pct"]), 1.0)
        self.assertTrue(m.sim_sale_fine(s))
        self.assertEqual(self.chain.short, 0)

    def test_moving_price_is_not_shown_as_a_sales_tax(self):
        self.assertEqual(self.sim()["sell_tax_pct"], 0.0)
        self.assertEqual(self.sim(max_share=0.6)["sell_tax_pct"], 0.0)       # also when only a part could be sold
        self.assertEqual(self.sim(tax=7)["sell_tax_pct"], 7.0)

    def test_blocked_sale_is_still_found(self):
        s = self.sim(blocked=True)
        self.assertEqual((s["tested"], s["buy_ok"], s["sell_ok"]), (True, True, False), s)

    def test_token_that_refuses_the_purchase_is_still_found(self):
        self.assertIs(self.sim(refuse_buy=True)["buy_ok"], False)

    def test_owner_who_can_stop_sales_is_still_found(self):
        s = self.sim(owner=OWNER, code="638456cb59", trap=True)
        self.assertIs(s["owner_test"]["can_trap_buyers"], True, s)

    def test_owner_is_not_blamed_for_a_purchase_that_failed(self):
        t = m.TradeSim(T)
        t.rpc = lambda *a: "0x638456cb59"
        t.round_trip = lambda *a, **k: {"ok": False, "got": 0, "sell": {}, "bought": False, "owner_ok": True}
        r = t.owner_test({}, 1000, 1, 900, OWNER, T)
        self.assertEqual({x["result"] for x in r["tried"]}, {"could not run"})
        self.assertIsNone(r["can_trap_buyers"])

    def test_purchase_that_fails_in_the_later_step_is_not_a_mark_against_the_token(self):
        real = m.TradeSim.round_trip
        m.TradeSim.round_trip = lambda *a, **k: {"ok": False, "got": 0, "sell": {"status": "0x0", "returnData": "0x"}, "bought": False, "owner_ok": None}
        try:
            s = self.sim()
        finally:
            m.TradeSim.round_trip = real
        self.assertIs(s["tested"], False)
        self.assertIn("did not give the same result twice", s["why"])


class OffSaleTest(unittest.TestCase):
    def test_bnb_is_refused_while_the_live_list_cannot_be_read(self):
        with mock.patch.dict(m._CHAIN_STATUS, {"at": m.time.time(), "chains": {}, "busy": False}):
            self.assertFalse(m.chain_tested("bnb"))
            self.assertFalse(m.chain_tested("sui"))
            self.assertIn("fault in our test trade", m.chain_note("bnb"))
            for path in ("/v1/token-check", "/v1/token-verdict", "/v1/verdict"):       # /v1/token-track does not use the check since 3.130.0
                query, why = m.FEEDS_BY_PATH[path]["validate"]({"token": [T], "chain": ["bnb"]})
                self.assertIsNone(query, path)
                self.assertTrue(why.startswith(m.NOT_SOLD), path)
        with mock.patch.dict(m._CHAIN_STATUS, {"at": m.time.time(), "chains": {"bnb": True}, "busy": False}):
            self.assertTrue(m.chain_tested("bnb"))       # the list opens it again, without a new release


class ReasonTest(unittest.TestCase):
    BASE = {"tested": True, "buy_ok": True, "sell_ok": True, "buy_tax_pct": 0.0, "sell_tax_pct": 0.0, "round_trip_loss_pct": 1.0}

    def dim(self, flags=("active_owner", "can_change_fees"), **sim):
        return m.verdict_token_dims("bnb", T, {"flags": list(flags)}, None, None, None, None, "wallet", sim=dict(self.BASE, **sim))["dimensions"]["contract"]

    def test_reason_names_what_was_measured(self):
        trap = {"owner_test": {"can_trap_buyers": True, "how": ["stop trading"]}}
        for sim, words in ((trap, "the owner could stop or tax your sale (stop trading)"), ({"sell_ok": False}, "our test sale was refused"),
                           ({"round_trip_loss_pct": 37.3}, "cost 37% together"), ({"largest_sale_that_worked_pct": 50}, "a sale of 50% of it went through")):
            d = self.dim(**sim)
            self.assertEqual(d["level"], "critical", sim)
            self.assertIn(words, d["why"])

    def test_no_owner_is_named_when_there_is_none(self):
        self.assertNotIn("owner-controlled", self.dim(flags=("trading_switch", "can_mint"), largest_sale_that_worked_pct=50)["why"])

    def test_ordinary_five_percent_fees_are_not_critical(self):
        self.assertEqual(self.dim(buy_tax_pct=5.0, sell_tax_pct=5.0, round_trip_loss_pct=10.2)["level"], "elevated")
        self.assertEqual(self.dim(round_trip_loss_pct=15.0)["level"], "critical")


if __name__ == "__main__":
    unittest.main()
