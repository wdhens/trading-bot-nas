"""3.132.0: nobody pays for a token or pool check that we could not finish because a node did not answer."""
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
