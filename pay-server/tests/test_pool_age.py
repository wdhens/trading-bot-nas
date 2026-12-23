"""3.115.5: a token whose pool money is under an hour old, or of unknown age, never gets a clean answer."""
import json
import os
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "..", "latest.json")) as fh:
    REL = os.environ.get("PAY_RELEASE_DIR") or os.path.join(HERE, "..", "releases", json.load(fh)["version"])
sys.path.insert(0, REL)
import nas_pay_server as S  # noqa: E402

CLEAN = "NO_MATERIAL_RED_FLAGS_DETECTED"
POOL, QUOTE = "0x" + "aa" * 20, "0x4200000000000000000000000000000000000006"
AGE = lambda h, d=None, t=None: {"hour_ago": h, "day_ago": d, "token_day_ago": t}  # noqa: E731
SIM = {"tested": True, "venue": "Uniswap v2", "pool": POOL, "buy_ok": True, "sell_ok": True, "buy_tax_pct": 0.0, "sell_tax_pct": 0.0, "round_trip_loss_pct": 0.6}


def evm(chain, age, sim=SIM, listing=None):
    liq = {"pool": POOL, "quote": "WETH", "venue": "Uniswap v2", "depth_usd": 90000.0, "money_age": age}
    return S.verdict_token_dims(chain, "0x" + "bb" * 20, {"flags": []}, listing, None, None, liq, None, sim)


def alt(chain, age):
    return S.alt_token_dims(chain, "tok", {"flags": []}, {"venue": "Orca", "pool": "p", "quote": "SOL", "depth_usd": 90000.0, "money_age": age}, False)


class Decision(unittest.TestCase):
    def test_old_money_stays_clean(self):
        for d in (evm("base", AGE(0.98, 0.9, True)), evm("arbitrum", AGE(1.0)), alt("solana", AGE(1.0)), alt("sui", AGE(1.0, 1.0))):
            self.assertEqual(d["decision"], CLEAN)
            self.assertEqual(d["factors"]["pool_money_newer_than"], "older")

    def test_under_an_hour_is_never_clean(self):
        d = evm("base", AGE(0.0, 0.0, False))
        self.assertEqual((d["decision"], d["dimensions"]["trading"]["level"]), ("HIGH_RISK_FOUND", "critical"))
        self.assertIn("881 were emptied", d["reason"])
        for d in (evm("base", AGE(0.0, 0.0, True)), evm("ethereum", AGE(0.05)), evm("polygon", AGE(0.0), {"tested": False, "why": "x"}),
                  alt("solana", AGE(0.0)), alt("sui", AGE(0.0, 0.0))):
            self.assertEqual(d["decision"], "CAUTION")
            self.assertEqual(d["factors"]["pool_money_newer_than"], "1 hour")

    def test_bnb_is_measured_too(self):
        d = evm("bnb", AGE(0.0, 0.0, False))
        self.assertEqual(d["decision"], "HIGH_RISK_FOUND")
        self.assertIn("307 were emptied", d["reason"])

    def test_under_a_day_is_a_caution(self):
        self.assertEqual(evm("base", AGE(0.9, 0.0, True))["decision"], "CAUTION")

    def test_unread_age_is_never_clean_and_hides_no_finding(self):
        for d in (evm("base", None), evm("arbitrum", AGE(None)), evm("base", AGE(None, 1.0)), alt("solana", None), alt("sui", None)):
            self.assertEqual(d["decision"], "INSUFFICIENT_DATA")
            self.assertIn("could not read how long", d["reason"])
            self.assertIsNone(d["factors"]["pool_money_newer_than"])
        self.assertEqual(evm("base", None, dict(SIM, sell_ok=False))["decision"], "HIGH_RISK_FOUND")
        self.assertEqual(evm("base", None, dict(SIM, buy_ok=False))["decision"], "CAUTION")

    def test_a_listed_token_is_not_touched(self):
        d = S.with_pool_age("base", {"trading": S._dim("low", "x")}, True, {"money_age": None})
        self.assertEqual(d["trading"]["level"], "low")

    def test_a_blocked_sale_stays_the_reason(self):
        self.assertIn("not sold", evm("base", AGE(0.0), dict(SIM, sell_ok=False))["reason"])


class Stored(unittest.TestCase):
    def test_clean_answers_from_before_this_check_are_dropped(self):
        row = lambda d, **k: dict({"subject": "token", "decision": d, "ts": 1}, **k)  # noqa: E731
        old = {"a": row(CLEAN), "b": row(CLEAN, pool_money="older"), "c": row("CAUTION"), "d": dict(row(CLEAN), subject="pool", prices=S.CHECKER_PRICES)}
        state = {"loaded": False, "results": {}}
        with mock.patch.object(S, "_CHECKER_STATE", state), mock.patch.object(S, "_load_json", return_value={"results": old}), \
                mock.patch.object(S, "census_results", return_value={}):
            S._checker_load()
        self.assertEqual(sorted(state["results"]), ["b", "c", "d"])


class Readers(unittest.TestCase):
    def node(self, old_state=True, was=0, moved=0, supply=10 ** 24):
        def rpc(url, method, params, timeout=8):
            if method == "eth_getBlockByNumber":
                n = 100000 if params[0] == "latest" else int(params[0], 16)
                return {"number": hex(n), "timestamp": hex(1_700_000_000 + 2 * n)}
            if method == "eth_call":
                if params[1] == "latest":
                    return hex(10 ** 18)
                if not old_state:
                    raise RuntimeError("missing trie node")
                self.assertEqual(int(params[1], 16), 100000 - 1800)
                return hex(supply if "18160ddd" in params[0]["data"] else was)
            if method == "eth_getLogs":
                self.assertEqual(int(params[0]["fromBlock"], 16), 100000 - 1799)
                return [{"data": hex(moved)}] if params[0]["topics"][1] is None else []
            raise AssertionError(method)
        return mock.patch.object(S, "_rpc", side_effect=rpc)

    def test_old_balance(self):
        for was, want in ((0, 0.0), (9 * 10 ** 17, 0.9), (5 * 10 ** 18, 1.0)):
            with self.node(was=was):
                self.assertEqual(S.pool_age_from_nodes("arbitrum", POOL, QUOTE)["hour_ago"], want)

    def test_without_old_state_the_transfers_are_undone(self):
        for moved, want in ((10 ** 18, 0.0), (10 ** 17, 0.9), (0, 1.0)):
            with self.node(old_state=False, moved=moved):
                self.assertEqual(S.pool_age_from_nodes("arbitrum", POOL, QUOTE)["hour_ago"], want)

    def test_a_node_that_answers_zero_for_everything_old_is_not_believed(self):
        with self.node(supply=0, moved=0):
            self.assertEqual(S.pool_age_from_nodes("arbitrum", POOL, QUOTE)["hour_ago"], 1.0)

    def test_no_node(self):
        with mock.patch.object(S, "_rpc", side_effect=RuntimeError("down")):
            self.assertIsNone(S.pool_age_from_nodes("arbitrum", POOL, QUOTE))

    def test_solana(self):
        now, slots = time.time(), 10 ** 6
        def rpc(first_age):
            def f(method, params):
                if method == "getSlot":
                    return slots
                if method == "getBlock":
                    return {"signatures": ["mark"], "blockTime": now - (slots - params[0]) * 0.4}
                self.assertEqual(params[1]["before"], "mark")
                return [{"signature": "x"}] if first_age > 3600 else []
            return f
        for age, want in ((7200, 1.0), (600, 0.0)):
            S._SOL_MARK.clear()
            with mock.patch.object(S, "_sol_rpc", side_effect=rpc(age)), mock.patch.object(S, "_rpc", return_value=[]):
                self.assertEqual(S.alt_pool_age("solana", "pool")["hour_ago"], want)
        with mock.patch.object(S, "_sol_rpc", side_effect=rpc(600)), mock.patch.object(S, "_rpc", return_value=[{"signature": "long ago"}]):
            self.assertEqual(S.alt_pool_age("solana", "pool")["hour_ago"], 1.0)
        S._SOL_MARK.clear()

    def test_ton_and_tron(self):
        for age, want in ((600, (0.0, 0.0)), (7200, (1.0, 0.0)), (90000, (1.0, 1.0))):
            def ton(url, body=None):
                end = int(url.split("end_utime=")[1].split("&")[0])
                return {"transactions": [{"now": 1}] if end > time.time() - age else []}

            def tron(path, body):
                return {"trx_hash": "ab"} if path.endswith("getcontract") else {"blockTimeStamp": (time.time() - age) * 1000}
            with mock.patch.object(S, "_ton_get", side_effect=ton), mock.patch.object(S, "_tron_post", side_effect=tron):
                for chain in ("ton", "tron"):
                    a = S.alt_pool_age(chain, "0xpool")
                    self.assertEqual((a["hour_ago"], a["day_ago"]), want)
        with mock.patch.object(S, "_tron_post", return_value={}):
            self.assertIsNone(S.alt_pool_age("tron", "0xpool"))

    def test_sui(self):
        for age, want in ((600, (0.0, 0.0)), (7200, (1.0, 0.0)), (90000, (1.0, 1.0))):
            ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - age))
            with mock.patch.object(S, "_sui_gql", return_value={"transactions": {"nodes": [{"effects": {"timestamp": ts}}]}}):
                a = S.alt_pool_age("sui", "0x1")
            self.assertEqual((a["hour_ago"], a["day_ago"]), want)


if __name__ == "__main__":
    unittest.main()
