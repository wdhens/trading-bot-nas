"""Offline tests for 3.117.0: why a token is not clean, and AVOID only with a reason beyond the code."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_pay_server import m  # noqa: E402

A = "0x" + "a1" * 20
DEEP = {"depth_usd": 900000.0, "venue": "Uniswap v3"}
THIN = {"depth_usd": 4000.0, "venue": "Uniswap v2"}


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
            self.assertEqual(check(flags, owner="wallet", s=s)["decision"], "AVOID", s)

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
        old = {"dims": {"contract": "critical"}, "factors": ["can_mint"], "decision": "AVOID"}
        new = {"ts": 1, "dims": {"contract": "elevated"}, "factors": ["can_mint"], "decision": "CAUTION", "rules": m.VERDICT_RULES}
        self.assertIsNone(m.track_diff(old, new))
        self.assertEqual(m.track_diff(old, dict(new, factors=[]))["flags_removed"], ["can_mint"])
        self.assertIsNotNone(m.track_diff(dict(old, rules=m.VERDICT_RULES), new))

    def test_stored_avoid_on_switches_alone_is_converted(self):
        for r in m.census_results().values():
            if r["decision"] == "AVOID" and r["trade"].get("sell_ok"):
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


if __name__ == "__main__":
    unittest.main()
