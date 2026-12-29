"""3.131.2: nobody pays for a token or pool check that we could not finish because a node did not answer."""
import json, unittest
from unittest import mock

from test_pay_server import m

COIN = "0x" + "ab" * 32 + "::foo::FOO"
RISK = {"is_token": True, "symbol": "FOO", "decimals": 9, "supply": 1e9, "powers": [], "tax_pct": 0.0, "blocks": [], "blocked_wallets": 0,
        "blocked_wallets_more": False, "standard": "Sui Coin", "unknown": []}
LIQ = {"venue": "Cetus", "pool": "0x1", "quote": "USDC", "coin_side": "a", "depth_usd": 500000.0}
SIM_OK = {"tested": True, "buy_ok": True, "sell_ok": True, "buy_tax_pct": 0.0, "sell_tax_pct": 0.0, "venue": "Cetus", "size": "10 SUI"}
P = {"token": COIN, "chain": "sui"}


def down(*a, **k):
    raise OSError("connection refused")


class FailedReads(unittest.TestCase):
    def sui(self, token=None, liq=None, sim=None):
        age = {"hour_ago": 1.0, "day_ago": 1.0}
        for name, fn in (("sui_token", token or (lambda c: dict(RISK))), ("sui_liquidity", liq or (lambda c: dict(LIQ))),
                         ("sui_trade_sim", sim or (lambda c, p: dict(SIM_OK))), ("alt_pool_age", lambda c, p: dict(m.POOL_AGE_NOTHING, **age)),
                         ("verdict_log", lambda e: None)):
            p = mock.patch.object(m, name, fn)
            p.start()
            self.addCleanup(p.stop)
        m._CACHE.clear()

    def sold(self, build=None):
        return (build or m.build_verdict_sold)(dict(P))

    def test_every_failed_read_is_refused_and_not_kept(self):
        for kw, word in (({"token": down}, "contract"), ({"liq": down}, "liquidity"), ({"sim": down}, "test trade")):
            self.sui(**kw)
            for build in (m.build_verdict_sold, m.build_token_check):
                with self.assertRaises(m.StoppedFeed) as e:
                    self.sold(build)
                self.assertEqual(e.exception.http_status, 503)
                self.assertIn(word, str(e.exception))
            self.sui()                                         # the node answers again: no failure from the cache
            self.assertEqual(self.sold()["reads_failed"], [])

    def test_a_failure_leaves_nothing_in_the_cache(self):
        self.sui(sim=down)
        with self.assertRaises(m.StoppedFeed):
            self.sold()
        self.assertEqual([k for k in m._CACHE if k.startswith("verdict:token:sui")], [])

    def test_high_risk_still_goes_out(self):
        self.sui(token=lambda c: dict(RISK, blocks=["all transfers are paused right now"]), liq=down)
        v = self.sold()
        self.assertEqual((v["answer"]["decision"], v["reads_failed"]), ("AVOID", ["liquidity"]))

    def test_no_clean_result_without_a_finished_test_sale(self):
        self.sui(sim=lambda c, p: {"tested": False, "why": "the purchase could not be simulated"})
        a = self.sold()["answer"]
        self.assertEqual(a["decision"], "INSUFFICIENT_DATA")
        self.assertIn("test sale", a["reason"])

    def test_half_an_answer_from_sui_is_an_error(self):
        class R:
            def __init__(self, d): self.d = d
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n): return json.dumps(self.d).encode()
        with mock.patch.object(m.urllib.request, "urlopen", lambda *a, **k: R({"data": {"coinMetadata": None}, "errors": [{"message": "timeout"}]})):
            with self.assertRaises(RuntimeError):
                m._sui_gql("{x}", {})
        with mock.patch.object(m.urllib.request, "urlopen", lambda *a, **k: R({"data": {"coinMetadata": None}})):
            self.assertEqual(m._sui_gql("{x}", {}), {"coinMetadata": None})

    def test_evm_chain(self):
        tok = "0x" + "12" * 20
        for name in ("build_token_risk", "verdict_token_liquidity", "build_trade_sim"):
            risk = {"flags": [], "erc20": {"symbol": "T"}, "ownership": {}, "proxy": {}}
            fns = {"build_token_risk": lambda c, t: risk, "verdict_token_liquidity": lambda c, t: None, "build_trade_sim": lambda *a, **k: {"tested": False, "why": "no pool"},
                   "_owner_kind": lambda c, r: None, "_aave_listing": lambda c, t: None, "earlier_trap": lambda c, t: None, "verdict_log": lambda e: None}
            fns[name] = down
            m._CACHE.clear()
            with mock.patch.multiple(m, **fns), self.assertRaises(m.StoppedFeed):
                m.build_verdict_sold({"token": tok, "chain": "bnb"})

    def nodes(self, answer):
        """Run the EVM reads with this answer from every node for every question."""
        with mock.patch.multiple(m, _rpc=answer, TRADE_SIM=False, verdict_log=lambda e: None, earlier_trap=lambda c, t: None):
            m._CACHE.clear()
            return m.build_verdict_token("bnb", "0x" + "12" * 20)

    def test_node_that_stops_halfway_is_not_read_as_no(self):
        code = "0x" + "60" * 100

        def half(url, method, params, timeout=8):
            if method == "eth_getCode":
                return code
            raise RuntimeError("{} {}: timed out".format(url, method))
        v = self.nodes(half)
        self.assertIn("contract", v["reads_failed"])
        self.assertNotEqual(v["answer"]["decision"], "NO_MATERIAL_RED_FLAGS_DETECTED")

        def refuses(url, method, params, timeout=8):                # the contract itself says no: that is an answer
            if method == "eth_getCode":
                return code
            if method == "eth_getStorageAt":
                return "0x0"
            raise RuntimeError("{} {}: {{'code': 3, 'message': 'execution reverted'}}".format(url, method))
        self.assertNotIn("contract", self.nodes(refuses)["reads_failed"])
        for text in ("invalid jump destination", "stack limit reached 1024 (1023)", "write protection", "return data out of bounds", "gas required exceeds allowance (50000000)",
                     "max call depth exceeded"):
            self.assertTrue(m._CONTRACT_SAID_NO.search(text), text)
        for text in ("timed out", "HTTP Error 429: Too Many Requests", "execution aborted (timeout = 5s)", "missing trie node"):
            self.assertFalse(m._CONTRACT_SAID_NO.search(text), text)
        self.assertIsNone(m._READS.unread)

    def test_free_check_is_never_clean_on_a_failed_read(self):
        clean = {"decision": "NO_MATERIAL_RED_FLAGS_DETECTED", "confidence": 0.9, "reason": "r"}
        self.assertEqual(m.verdict_unread(clean, ["contract"])["decision"], "INSUFFICIENT_DATA")
        self.assertEqual(m.verdict_unread(clean, []), clean)
        self.assertEqual(m.verdict_unread(dict(clean, decision="AVOID"), ["contract"])["decision"], "AVOID")

    def test_caution_does_not_wait_for_the_pool_age(self):
        for decision, failed, sold in (("CAUTION", ["pool age"], True), ("CAUTION", ["contract"], False), ("INSUFFICIENT_DATA", ["pool age"], False), ("AVOID", ["contract"], True)):
            with mock.patch.object(m, "build_verdict_query", lambda p: {"answer": {"decision": decision}, "reads_failed": failed}):
                if sold:
                    m.build_verdict_sold({})
                else:
                    self.assertRaises(m.StoppedFeed, m.build_verdict_sold, {})

    def test_pool_with_an_unknown_price_is_not_an_empty_pool(self):
        leg = {"risk": {"flags": [], "erc20": {}, "ownership": {}, "proxy": {}}, "listing": ("X", "0x1"), "reserve": None, "peg": None, "liq": None, "owner_kind": None, "sim": None, "failed": []}
        for usd, depth in (((2000.0, 1.0), 4002000.0), ((None, 1.0), None)):
            px = iter(usd)
            with mock.patch.multiple(m, build_pool_check=lambda *a: {"pool_onchain": {"pool": "0x" + "1" * 40, "chain": "base"}, "answer": {"label": "fees_above_loss", "confidence": 0.8}},
                                     _pool_token=lambda c, t: "0x" + "2" * 40, _verdict_inputs=lambda c, t: dict(leg, failed=[]), _token_usd=lambda *a: next(px),
                                     _eth_call=lambda *a: hex(2000 * 10 ** 18)[2:].rjust(64, "0"), _erc20_decimals=lambda *a: 18, verdict_log=lambda e: None):
                v = m.build_verdict_pool("ETH-USDC")
            self.assertEqual((v["pool_depth_usd"], "pool balances" in v["reads_failed"]), (depth, depth is None))
            self.assertEqual(v["dimensions"]["liquidity"]["level"], "low" if depth else "unknown")

    def test_every_sold_route_uses_it(self):
        for f in m.FEEDS:
            if f["path"] in ("/v1/verdict", "/v1/token-verdict", "/v1/pool-verdict"):
                self.assertIs(f["qbuilder"], m.build_verdict_sold, f["path"])
            if f["path"] == "/v1/token-check":
                self.assertIs(f["qbuilder"], m.build_token_check)

    def test_payment_is_not_settled(self):
        self.sui(token=down)
        feed = m.FEEDS_BY_PATH["/v1/token-check"]
        with mock.patch.object(m, "chain_tested", lambda c: True), self.assertRaises(m.StoppedFeed):
            m.build_feed_answer(feed, dict(P))


if __name__ == "__main__":
    unittest.main()
