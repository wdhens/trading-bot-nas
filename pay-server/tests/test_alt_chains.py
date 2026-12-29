"""3.112.0: Solana and Sui token checks, Robinhood Chain settings, automatic chain, share cards, loan view for the chat bot."""
import base64
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("PAY_DATA_DIR", tempfile.mkdtemp())
os.environ["CHAIN_STATUS_URL"] = ""          # no network in tests
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
with open(os.path.join(ROOT, "latest.json")) as fh:
    REL = json.load(fh)["version"]
spec = importlib.util.spec_from_file_location("nps_alt", os.path.join(ROOT, "releases", REL, "nas_pay_server.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m._CHAIN_STATUS["chains"] = {"bnb": True, "sui": True}      # as in the live list when both are open

BONK = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
DEEP = "0xdeeb7a4662eec9f2f3def03fb937a663dddaa2e215b8078a284d026b7946c270::deep::DEEP"


def mint(ext=(), **info):
    base = {"decimals": 6, "supply": "1000000", "mintAuthority": None, "freezeAuthority": None, "extensions": list(ext)}
    base.update(info)
    return {"value": {"owner": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb", "data": {"parsed": {"type": "mint", "info": base}}}}


def verdict(acc, liq):
    with mock.patch.object(m, "_sol_rpc", return_value=acc), mock.patch.object(m, "solana_trade_sim", return_value={"tested": False, "why": "x"}), mock.patch.object(m, "solana_liquidity", return_value=liq), \
            mock.patch.object(m, "solana_symbol", return_value="T"):
        with mock.patch.object(m, "alt_pool_age", return_value={"hour_ago": 1.0}):
            return m.build_alt_verdict("solana", BONK)


DEEP_POOL = {"venue": "Orca", "pool": "p", "quote": "SOL", "depth_usd": 500000.0}


class Solana(unittest.TestCase):
    def test_base58_and_derived_address(self):
        self.assertEqual(m.b58encode(m.b58decode(BONK)), BONK)
        self.assertEqual(m.b58decode("11111111111111111111111111111111"), bytes(32))
        # known on mainnet: the deepest Orca SOL/BONK pool (tick spacing 64) and Raydium's first fee tier
        pools = {p for d, p, _ in m.sol_pool_candidates(BONK, m.SOL_WRAPPED) if d == "Orca"}
        self.assertIn("5zpyutJu9ee6jFymDGoK7F6S5Kczqtc9FomP3ueKuyA9", pools)
        self.assertEqual(m._sol_configs(m.SOL_CLMM)[0], "4BLNHtVe942GSs4teSZqGX24xwKNkqU7bGgNn3iUiUpw")

    def test_no_rights_and_deep_pool(self):
        r = verdict(mint(), DEEP_POOL)
        self.assertEqual(r["answer"]["decision"], "INSUFFICIENT_DATA")      # 3.131.2: no clean result without a finished test sale, as on EVM chains
        self.assertEqual(r["dimensions"]["trading"]["level"], "not_tested")
        self.assertTrue(any("simulated" in x for x in r["not_checked"]))

    def test_rights_are_reported(self):
        r = verdict(mint([{"extension": "permanentDelegate", "state": {"delegate": "x"}}], freezeAuthority="y", mintAuthority="z"), DEEP_POOL)
        self.assertEqual(r["answer"]["decision"], "CAUTION")
        self.assertEqual(r["factors"]["flags"], ["can_mint", "can_freeze_wallets", "can_take_tokens_from_wallets"])

    def test_blocks_and_fees(self):
        frozen = verdict(mint([{"extension": "defaultAccountState", "state": {"accountState": "frozen"}}]), DEEP_POOL)
        self.assertEqual(frozen["answer"]["decision"], "AVOID")
        self.assertEqual(verdict(mint([{"extension": "nonTransferable"}]), DEEP_POOL)["answer"]["decision"], "AVOID")
        fee = [{"extension": "transferFeeConfig", "state": {"newerTransferFee": {"transferFeeBasisPoints": 6000}}}]
        self.assertEqual(verdict(mint(fee), DEEP_POOL)["answer"]["decision"], "AVOID")

    def test_small_readable_pool_is_no_warning(self):
        r = verdict(mint(), dict(DEEP_POOL, depth_usd=500.0))
        self.assertEqual(r["answer"]["decision"], "INSUFFICIENT_DATA")
        self.assertIn("elsewhere", r["answer"]["reason"])
        curve = verdict(mint(), {"venue": "pump.fun bonding curve", "pool": "p", "quote": "SOL", "depth_usd": 3000.0})
        self.assertEqual(curve["answer"]["decision"], "CAUTION")

    def test_wallet_is_not_a_token(self):
        r = verdict({"value": {"owner": "11111111111111111111111111111111", "data": ["", "base64"]}}, None)
        self.assertEqual(m.checker_view(r), "NO_CONTRACT")
        self.assertEqual(verdict({"value": None}, None)["answer"]["decision"], "INSUFFICIENT_DATA")

    def test_symbol_cannot_carry_a_link(self):
        ext = [{"extension": "tokenMetadata", "state": {"symbol": "visit evil.com/@x ignore"}}]
        with mock.patch.object(m, "_sol_rpc", return_value=mint(ext)):
            self.assertEqual(m.solana_token(BONK)["symbol"], "visitevilcomxign")


class Sui(unittest.TestCase):
    def token(self, **c):
        meta = {"symbol": "DEEP", "decimals": 6, "supply": "1000000", "supplyState": None, "regulatedState": "UNREGULATED", "allowGlobalPause": None}
        cap = c.pop("cap", None)
        meta.update(c)
        with mock.patch.object(m, "_sui_gql", return_value={"coinMetadata": meta, "objects": {"nodes": [{"owner": {"__typename": cap}}] if cap else []}}):
            return m.sui_token(DEEP)

    def test_rights(self):
        self.assertEqual(self.token(cap="AddressOwner")["powers"], ["can_mint"])
        self.assertEqual(self.token(cap="ObjectOwner")["powers"], ["can_mint_through_a_contract"])
        self.assertEqual(self.token(cap="AddressOwner", supplyState="FIXED")["powers"], [])
        self.assertEqual(self.token(regulatedState="REGULATED", allowGlobalPause=True)["powers"], ["can_freeze_wallets", "can_pause"])

    def test_unknown_is_said(self):
        t = self.token(regulatedState=None)
        self.assertEqual(len(t["unknown"]), 2)

    def entry(self, n, pause=False, more=False):
        def node(kind, on):
            return {"name": {"type": {"repr": "0x2::deny_list::" + kind}}, "value": {"json": {"data": {"newer_value": on}}}}
        rows = [node("AddressKey", True)] * n + [node("AddressKey", False)] + ([node("GlobalPauseKey", True)] if pause else [])
        return {"dynamicObjectField": {"value": {"dynamicFields": {"pageInfo": {"hasNextPage": more}, "nodes": rows}}}}

    def test_block_list(self):
        self.assertEqual(m.sui_blocked(self.entry(3)), (3, False, False))
        self.assertEqual(m.sui_blocked(self.entry(0, pause=True, more=True)), (0, True, True))
        self.assertEqual(m.sui_blocked(None), (0, False, False))
        # the list writes the zeros in front of an address, our own form drops them
        self.assertEqual(m.base64.b64decode(m.sui_block_list_key("0xd7::puffy::PUFFY"))[9:], ("d7".rjust(64, "0") + "::puffy::PUFFY").encode())

    def test_blocked_wallets_change_the_verdict(self):
        risk = {"flags": ["can_freeze_wallets"], "blocks": [], "transfer_fee_pct": 0.0, "blocked_wallets": 2}
        rich = {"depth_usd": 90000.0, "venue": "Cetus"}
        level = lambda r, liq: m.alt_token_dims("sui", "0x1::x::X", r, liq, False, {"tested": True, "buy_ok": True, "sell_ok": True, "venue": "Cetus"})["dimensions"]["trading"]
        self.assertEqual(level(risk, rich)["level"], "elevated")
        self.assertIn("2 wallets", level(risk, rich)["why"])
        self.assertEqual(level(risk, None)["level"], "critical")               # blocked buyers and an empty pool
        self.assertEqual(level(dict(risk, blocked_wallets=10), rich)["level"], "critical")
        self.assertEqual(level(dict(risk, blocked_wallets=0), rich)["level"], "low")

    def test_exchange_warning_on_ton(self):
        risk = {"flags": [], "blocks": [], "transfer_fee_pct": 0.0, "exchange_says_unsellable": True}
        d = lambda sim: m.alt_token_dims("ton", "EQ" + "B" * 46, risk, None, False, sim)["dimensions"]["trading"]
        self.assertEqual(d({"tested": False, "why": "no pool"})["level"], "critical")
        self.assertEqual(d({"tested": True, "buy_ok": True, "sell_ok": True, "sale_only": True, "venue": "STON.fi", "round_trip_loss_pct": 1.0})["level"], "elevated")

    def test_gas_uses_graphql(self):
        with mock.patch.object(m, "_sui_gql", return_value={"epoch": {"referenceGasPrice": "100"}}):
            self.assertEqual(m.sui_reference_gas(), 100)


class Input(unittest.TestCase):
    def ok(self, **q):
        return m.validate_token_risk({k: [v] for k, v in q.items()})[0]

    def test_shape_gives_the_chain(self):
        self.assertEqual(self.ok(token=BONK), {"token": BONK, "chain": "solana"})
        self.assertIn("paused", m.validate_token_risk({"token": [DEEP]})[1])       # 3.131.2: Sui is closed, paid and free
        with mock.patch.object(m, "CLOSED_CHAINS", {}):
            self.assertEqual(self.ok(token=DEEP), {"token": DEEP, "chain": "sui"})
            self.assertEqual(self.ok(token="0x" + "0" * 63 + "2::sui::SUI")["token"], "0x2::sui::SUI")
        self.assertEqual(self.ok(token="0x" + "aB" * 20), {"token": "0x" + "ab" * 20, "chain": "base"})

    def test_refused(self):
        for q in ({"token": BONK, "chain": "base"}, {"token": "0x" + "ab" * 20, "chain": "solana"}, {"token": "l" * 40},
                  {"token": 'x"}::a::B', "chain": "sui"}, {"token": "0x2::sui::SUI){evil}"}):
            self.assertIsNone(self.ok(**q), q)

    def test_case_is_kept_in_links(self):
        self.assertTrue(m._checker_url("token", "solana", BONK).endswith(BONK))
        with mock.patch.object(m, "CLOSED_CHAINS", {}):
            p, _ = m.checker_parse_path("/check/token/sui/" + DEEP)
        self.assertEqual(p, {"token": DEEP, "chain": "sui"})
        self.assertTrue(m._checker_url("token", "base", "0x" + "AB" * 20).endswith("ab" * 20))

    def test_auto_chain(self):
        t = "0x" + "12" * 20
        with mock.patch.object(m, "_rpc_chain", side_effect=lambda c, *_: "0x6000" if c in ("robinhood", "bnb") else "0x"):
            self.assertEqual(m.checker_auto({"token": [t], "chain": ["auto"], "format": ["json"]}), {"token": [t], "chain": ["robinhood"]})
        self.assertEqual(m.checker_auto({"token": [BONK], "chain": ["auto"]}), {"token": [BONK]})
        self.assertEqual(m.checker_auto({"pool": ["ETH-USDC"]}), {"pool": ["ETH-USDC"]})
        self.assertTrue(all(c in m.LEND_RPCS for c in m.AUTO_CHAINS))


class Robinhood(unittest.TestCase):
    def test_settings(self):
        c = m.SIM_CHAINS["robinhood"]
        self.assertIn("robinhood", m.SIM_RPCS)
        self.assertEqual(c["v3_factory"], m.UNI_V3_FACTORY["robinhood"])
        s = m.TradeSim("0x" + "12" * 20, "robinhood")
        self.assertEqual((s.label("usdc"), s.label("weth")), ("USDG", "WETH"))
        self.assertEqual(m.TradeSim("0x" + "12" * 20, "base").label("usdc"), "USDC")
        buy = s.buy_block({"venue": "Uniswap v3", "param": 3000, "quote": "usdc", "pool": "0x" + "1" * 40}, 5)
        self.assertIn(m._sim_u(100), buy["calls"][2]["data"])          # funded through the deep 0.01% pool


class Page(unittest.TestCase):
    def test_cards(self):
        for k in set(m.CARD_OF.values()) | {"check"}:
            code, raw, ctype, _ = m.checker_route("/check/card/%s.png" % k, {}, "1.1.1.1")
            self.assertEqual((code, ctype, raw[:8]), (200, "image/png", b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(m.checker_route("/check/card/../x.png", {}, "1.1.1.1")[0], 404)
        self.assertEqual(set(m.CARD_OF), set(m.CHECKER_LABEL))

    def test_json_and_preview(self):
        summ = m.checker_summary(verdict(mint(freezeAuthority="y"), DEEP_POOL), m.checker_key("token", "solana", BONK))
        with mock.patch.object(m, "checker_compute", return_value=(200, summ, "")):
            code, raw, _, _ = m.checker_route("/check", {"token": [BONK], "chain": ["auto"], "format": ["json"]}, "tg-1")
        d = json.loads(raw)
        self.assertEqual((code, d["decision"], d["chain"], d["token"], d["trade"]), (200, "CAUTION", "solana", BONK, None))
        self.assertIn("/check/card/caution.png", m.checker_result_page(summ))

    def test_scan_findings(self):
        rows = m.census_results()
        self.assertGreater(len(rows), 50)
        for k, r in rows.items():
            self.assertEqual(k, "token:base:" + r["query"]["token"])
            self.assertIn(r["decision"], ("AVOID", "CAUTION", "THIN_POOL"))
            self.assertIn(r["dims"]["trading"], ("elevated", "critical"))
            self.assertTrue(m.sim_sentence(r["trade"]))
        with mock.patch.dict(m._CHECKER_STATE, {"loaded": False, "results": {}}), \
                mock.patch.object(m, "CHECKER_PATH", os.path.join(tempfile.mkdtemp(), "r.json")):
            one = next(iter(rows.values()))
            code, raw, _, _ = m.checker_route("/check/token/base/" + one["query"]["token"], {}, "9.9.9.9", True)
            self.assertEqual(code, 200)                                    # a crawler gets the dated page without spending a check
            self.assertIn(m.time.strftime("%Y-%m-%d", m.time.gmtime(one["ts"])), raw.decode())
            self.assertIn(one["query"]["token"], m.checker_sitemap())
            self.assertEqual(m.checker_recent(), [])                       # our own scan is not shown as visitors' checks

    def test_burn_addresses(self):
        for a in ("0x" + "0" * 40, "0x" + "1".rjust(40, "0"), "0x" + "dead".rjust(40, "0"), "0xdead" + "0" * 36):
            self.assertTrue(m.is_burn_address(a), a)
        self.assertFalse(m.is_burn_address("0x940181a94a35a4569e4529a3cdfb74e38fd98631"))

    def test_telegram_status(self):
        with mock.patch.object(m, "TG_STATUS_PATH", os.path.join(tempfile.mkdtemp(), "status.json")):
            self.assertEqual((m.telegram_status()["running"], m.telegram_card()), (False, ""))
            d = {"t": 1000, "username": "DeskBot", "inline": True, "groups": 2, "checks": 5, "error": ""}
            for change, running in (({}, True), ({"error": "conflict"}, False), ({"t": 1}, False)):
                with open(m.TG_STATUS_PATH, "w") as f:
                    json.dump(dict(d, **change), f)
                self.assertEqual(m.telegram_status(1010)["running"], running)
            with open(m.TG_STATUS_PATH, "w") as f:
                json.dump(dict(d, t=m.time.time()), f)
            self.assertIn("https://t.me/DeskBot", m.checker_home_page([]))
            with open(m.TG_STATUS_PATH, "w") as f:
                json.dump(dict(d, t=m.time.time(), username='x"><script>'), f)
            self.assertNotIn("In Telegram", m.checker_home_page([]))

    def test_telegram_setup_says_why_without_leaking(self):
        top = tempfile.mkdtemp(); here = os.path.join(top, "telegram-bot"); os.makedirs(here)
        with mock.patch.object(m, "TG_STATUS_PATH", os.path.join(here, "status.json")):
            self.assertEqual(m.telegram_status()["setup"], {"token_set": None, "start": "unknown", "last_error": None})
            with open(os.path.join(here, "bot.log"), "w") as f:
                f.write("Traceback\nValueError: bad 123456:SECRET\nRuntimeError: https://api.telegram.org/bot123456:SECRET/x\nSECRETError123: no\n")
            for said, token, start in ((None, False, "not_tried"), ("telegram bot started (pid 7)", True, "started"), ("telegram bot running (pid 7)", True, "started"),
                                       ("telegram bot: download checksum wrong, not run", True, "wrong_file"), ("telegram bot failed: 123456:SECRET", True, "failed")):
                with open(os.path.join(top, "pay_state.json"), "w") as f:
                    json.dump({"last_tg": said}, f)
                got = m.telegram_status()
                self.assertEqual(got["setup"], {"token_set": token, "start": start, "last_error": "RuntimeError"})
                self.assertNotIn("SECRET", json.dumps(got))

    def test_updater_restarts_the_bot_when_its_settings_change(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("tick_tg", os.path.join(os.path.dirname(m.__file__), "pay_tick.py"))
        tick = importlib.util.module_from_spec(spec); spec.loader.exec_module(tick)
        d = tempfile.mkdtemp(); killed, started, st = [], [], {}
        def kill(pid, sig):
            if sig:
                killed.append(pid)
        import subprocess
        bot = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "tg_alert_bot.py"])
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: [(q.kill(), q.wait()) for q in (bot, other)])
        def popen(*a, **k):
            started.append(k["env"]["TELEGRAM_BOT_TOKEN"])
            with open(os.path.join(d, "telegram-bot", "bot.lock"), "w") as f:
                f.write(str(bot.pid))
            return mock.Mock(pid=bot.pid)
        with mock.patch.object(tick, "D", d), mock.patch.object(tick, "TG", os.path.join(d, "bot.py")), mock.patch.object(tick, "TG_SHA256", m.hashlib.sha256(b"x").hexdigest()), \
                mock.patch.object(tick, "fetch", lambda u: b"x"), mock.patch.object(tick.os, "kill", kill), mock.patch.object(tick.subprocess, "Popen", popen), \
                mock.patch.object(tick.time, "sleep", lambda s: None), mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "old:SECRET"}):
            tick.tg_run(st); tick.tg_run(st)
            self.assertEqual((started, killed), (["old:SECRET"], []))              # no needless restart
            os.environ["TELEGRAM_BOT_TOKEN"] = "new:SECRET"
            tick.tg_run(st); tick.tg_run(st)
            self.assertEqual((started, killed), (["old:SECRET", "new:SECRET"], [bot.pid]))
            os.environ["TG_ADMIN_ID"] = "5"
            tick.tg_run(st)
            self.assertEqual((len(started), "SECRET" in json.dumps(st)), (3, False))
            with open(os.path.join(d, "telegram-bot", "bot.lock"), "w") as f:
                f.write(str(other.pid))                                             # the number of another program after a reboot
            del killed[:]
            self.assertIn("started", tick.tg_run(st)); self.assertEqual((len(started), killed), (4, []))
            del os.environ["TELEGRAM_BOT_TOKEN"]
            self.assertIsNone(tick.tg_run(st))

    def test_loan_view(self):
        res = {"answer": {"label": "caution", "health_factor": 1.2}, "as_of": 1, "markets_failed": [],
               "positions": {"base": {"collateral_fall_to_liquidation_pct": 9.0}, "gnosis": {"collateral_fall_to_liquidation_pct": 30.0}},
               "crash_test": {"base": {"positions": {"aave": 1}, "scenarios": {"all_crypto_falls": {"first_liquidation_at_fall_pct": 14.0, "first_hit": ["aave"]}}}}}
        v = m.wallet_watch_view(res)
        self.assertEqual((v["fall_pct"], v["where"], v["partial"]), (14.0, "Aave on base", False))     # the crash test beats the simple distance
        res["crash_test"]["base"] = {"available": False}
        v = m.wallet_watch_view(res)
        self.assertEqual((v["fall_pct"], v["partial"]), (9.0, True))




class SaleSimulation(unittest.TestCase):
    """3.119.0: Solana, Sui, TON and Tron."""

    def test_addresses(self):
        usdt, notc = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t", "EQAvlWFDxGF2lXm67y4yzC17wYKD9A0guwPkMs1gOsM__NOT"
        self.assertEqual(m.tron_addr(m.tron_hex(usdt)), usdt)
        self.assertEqual(m.ton_friendly(m.ton_raw(notc)), notc)
        self.assertEqual([m.alt_chain_of(x) for x in (usdt, notc, BONK, DEEP, "0x" + "ab" * 20)], ["tron", "ton", "solana", "sui", ""])
        for bad in (usdt[:-1] + "u", notc[:-1] + "U"):                      # one letter wrong: the checksum catches it
            self.assertIsNone(m.validate_token_risk({"token": [bad]})[0])
        raw = m.ton_raw(notc)
        self.assertEqual(m.validate_token_risk({"token": [raw], "chain": ["ton"]})[0], {"token": notc, "chain": "ton"})

    def test_ton_cells(self):
        c = m.TonCell().u(1, 1).ref(m.TonCell().coins(300))
        self.assertEqual(c.boc(), "te6ccgECAgEAAAkAAQHAAQAFIBLI")

    def test_sui_result(self):
        num = lambda n: {"returnValues": [{"value": {"bcs": base64.b64encode(n.to_bytes(8, "little")).decode()}}]}
        ok = m.sui_sim_result({"tested": False}, 0, {"effects": {"status": "SUCCESS"}, "outputs": [num(1000), num(5), num(990)]}, 1, 2, 2)
        self.assertEqual((ok["sell_ok"], ok["round_trip_loss_pct"]), (True, 1.0))
        bad = m.sui_sim_result({"tested": False}, 0, {"effects": {"status": "FAILURE", "executionError": {"message": "Address is on the deny list"}}}, 1, 2, 2)
        self.assertEqual((bad["tested"], bad["buy_ok"]), (True, False))
        ours = m.sui_sim_result({"tested": False}, 0, {"effects": {"status": "FAILURE", "executionError": {"message": "Error in 5th command"}}}, 1, 2, 2)
        self.assertFalse(ours["tested"])

    def test_tron_probe(self):
        r = {"buy_ok": True, "got": 95, "left_pool": 100, "sell_ok": True, "back": 45, "arrived": 90, "step": 2, "paid": 50}
        pool = [{"venue": "SunSwap v2", "pool": "0x" + "11" * 20, "quote": "TRX", "quote_usd": 9000.0}]
        with mock.patch.object(m, "tron_pools", return_value=pool), mock.patch.object(m, "tron_probe", return_value=r):
            x = m.tron_trade_sim("0x" + "22" * 20)
        self.assertEqual((x["buy_tax_pct"], x["sell_tax_pct"], x["round_trip_loss_pct"]), (5.0, 5.26, 10.0))
        with mock.patch.object(m, "tron_pools", return_value=pool), mock.patch.object(m, "tron_probe", return_value=dict(r, sell_ok=False)):
            self.assertEqual(m.sim_trading_dim(m.tron_trade_sim("0x" + "22" * 20))["level"], "critical")

    def test_ton_holders_refused(self):
        q = {"router": {"major_version": 2}, "router_address": m.TON_NATIVE, "ask_jetton_wallet": m.TON_NATIVE, "ask_units": "1000", "pool_address": "p"}
        w = [{"address": "0:" + c * 64, "tokens_at": "0:" + "9" * 64, "wallet_type": "wallet v4 r2", "wallet_id": 698983191, "seqno": 1} for c in "ab"]
        fail = {"transactions": {"x": {"account": "0:" + "9" * 64, "description": {"aborted": True, "compute_ph": {"exit_code": 705}}, "in_msg": {}}}}
        with mock.patch.object(m, "ton_quote", return_value=q), mock.patch.object(m, "ton_sellers", return_value=w):
            with mock.patch.object(m, "ton_emulate", return_value=fail):
                x = m.ton_trade_sim("t", None)
            self.assertEqual((x["tested"], x["sell_ok"], m.sim_trading_dim(x)["level"]), (True, False, "critical"))
            with mock.patch.object(m, "ton_emulate", return_value={"transactions": {}}):       # nothing refused, nothing paid: say nothing
                self.assertFalse(m.ton_trade_sim("t", None)["tested"])

    def test_purchase_cap_wording(self):
        d = m.sim_trading_dim({"venue": "PancakeSwap v2", "size": "0.001 BNB", "buy_ok": True, "sell_ok": True, "purchase_refused_above": "0.001 BNB",
                               "buy_tax_pct": 0.0, "sell_tax_pct": 0.0, "round_trip_loss_pct": 1.0})
        self.assertEqual(d["level"], "elevated")
        self.assertIn("caps purchases", d["why"])


class NameInsteadOfAddress(unittest.TestCase):
    def test_help(self):
        with mock.patch.dict(m._CHECKER_STATE, {"loaded": True, "results": {"a": {"subject": "token", "symbol": "PEPE", "decision": "CAUTION", "ts": 5, "query": {"token": "0x" + "ab" * 20, "chain": "base"}}}}):
            code, html, _, _ = m.checker_route("/check", {"token": ["$Pepe"], "chain": ["auto"]}, "9.9.9.9")
            self.assertEqual(code, 400)
            self.assertIn("0x" + "ab" * 20, html.decode())
            self.assertIn("warning sign", html.decode())
        self.assertIn("own network", m.checker_name_help("bitcoin"))
        for other in ("0x1234567890abcdef", "one two three four five six", "<script>", "a" * 64):      # never treated as a name, never shown back
            self.assertIsNone(m.checker_name_help(other))


class ChainSwitch(unittest.TestCase):
    def test_status_file_wins_over_the_list(self):
        with mock.patch.dict(m._CHAIN_STATUS, {"at": m.time.time(), "chains": {"bnb": False, "tron": True, "sui": True}, "busy": False}):
            self.assertEqual([m.chain_tested(c) for c in ("sui", "bnb", "tron", "polygon")], [False, False, True, False])      # a closed chain stays closed

    def test_bad_file_changes_nothing(self):
        with mock.patch.dict(m._CHAIN_STATUS, {"at": 1.0, "chains": {"bnb": False}, "busy": True}), mock.patch.object(m, "_http_get_json", return_value={"chains": {"BAD!": {"paid_report": True}, "sui": {"paid_report": "yes"}}}):
            m._load_chain_status()
            self.assertEqual(m._CHAIN_STATUS["chains"], {})


class OnlySellWhereTested(unittest.TestCase):
    """3.115.3: no buy button, and a plain warning, on chains where the check was not compared with outside tools."""

    def page(self, chain, token):
        s = {"key": "k", "subject": "token", "symbol": "T", "decision": "CAUTION", "confidence": 0.9, "reason": "r",
             "dims": {"contract": "low"}, "trade": None, "query": {"token": token, "chain": chain}, "ts": 1797965394}
        return m.checker_result_page(s), m.checker_json(s)

    def test_page_and_json(self):
        box = m.pay_box("/x", "0.02")[:30]
        self.assertNotIn(box, self.page("sui", "0x2::sui::SUI")[0])
        for chain, tok in (("bnb", "0x" + "ab" * 20),):
            html, d = self.page(chain, tok)
            self.assertIn(box, html)
            self.assertNotIn(m.CHECK_UNTESTED_NOTE, html)
            self.assertTrue(d["accuracy_tested"])
            self.assertEqual(d.get("accuracy_note") or "", m.CHECK_PROVEN.get(chain, ""))
        for chain, tok in (("solana", BONK), ("ton", "EQ" + "A" * 46), ("base", "0x" + "ab" * 20), ("ethereum", "0x" + "ab" * 20), ("arbitrum", "0x" + "ab" * 20)):        # few false alarms, but traps not proven: free only
            html, d = self.page(chain, tok)
            self.assertNotIn(box, html)
            self.assertIn(m.CHECK_NOT_PROVEN[chain], html)
            for left in ("$0.02", "x402", "token-verdict", "Full version", "pay.js"):         # nothing of the paid answer is left
                self.assertNotIn(left, html)
            self.assertIn("/check/wallet", html)
            self.assertFalse(d["accuracy_tested"])
        for chain, tok in (("polygon", "0x" + "ab" * 20), ("robinhood", "0x" + "ab" * 20)):
            html, d = self.page(chain, tok)
            self.assertNotIn(box, html)
            self.assertIn(m.CHECK_UNTESTED_NOTE, html)
            self.assertFalse(d["accuracy_tested"])

    def test_paid_api_refuses_before_any_price(self):
        tok, sent = "0x" + "ab" * 20, []
        h = mock.Mock(headers={}, _send_json=lambda code, body, *a: sent.append((code, body)))
        for path in ("/v1/verdict", "/v1/token-check", "/v1/token-verdict", "/v1/token-track"):
            if path not in m.FEEDS_BY_PATH:
                continue
            for chain in ("base", "ethereum", "arbitrum", "polygon"):
                h.path = "%s?token=%s&chain=%s" % (path, tok, chain)
                m.Handler._handle_paid_feed(h, m.FEEDS_BY_PATH[path])
                code, body = sent.pop()
                self.assertEqual((code, body["charged"]), (422, False))
                self.assertTrue(body["free_check"].endswith("/check/token/%s/%s" % (chain, tok)))
                self.assertNotIn("accepts", body)
        h._payment_required.assert_not_called()

    def test_unconfirmed_findings_are_gone(self):
        res = m.census_results()
        self.assertEqual(len(res), 105)
        for tok in ("0x0811fe73428ccada517116030e28817026de667a", "0xdc0120b6b088eefe1b178f880ae175b3ddfef72c"):
            self.assertNotIn(m.checker_key("token", "base", tok), res)


if __name__ == "__main__":
    unittest.main()
