import sys
p=sys.argv[1];s=open(p).read()
def r(a,b,n=1):
    global s
    assert s.count(a)==n,(s.count(a),a[:80]); s=s.replace(a,b)
r('''            "robinhood": ["https://robinhood-rpc.publicnode.com", "https://rpc.mainnet.chain.robinhood.com"]}
''','''            "robinhood": ["https://robinhood-rpc.publicnode.com", "https://rpc.mainnet.chain.robinhood.com"],
            "bnb": ["https://bsc-rpc.publicnode.com", "https://bsc-dataseed.bnbchain.org"]}
# Adding a chain is a matter of settings: one row in SIM_RPCS (free public nodes that answer eth_simulateV1) and one here.
#   weth / usdc    the wrapped native coin and the main dollar coin: the two quotes we look for
#   native, size   name of the native coin and the amount we trade, in wei (default ETH, 0.005); keep it near $15
#   usd_symbol, usd_decimals   the dollar coin when it is not USDC with 6 decimals
#   fund           [exchange, fee tier] of the deep native/dollar pool that the made-up wallet uses to get dollars
#   price_chain    chain whose Aave oracle prices the native coin; without any oracle the fund pool itself gives the price
#   <exchange>_factory / <exchange>_router   for each exchange in SIM_VENUES that the chain has
# A new chain is untested: it stays out of CHECK_TESTED_CHAINS until tools/chain_accuracy.py passes for it.
''')
r('"usd_symbol": "USDG", "usd_pool_fee": "100",','"usd_symbol": "USDG", "fund": ["Uniswap v3", 100], "price_chain": "ethereum",')
r('''"v3_router": "0xcaf681a66d020601342297493863e78c959e5cb2"}}
SIM_CHAIN_TEXT = "Base, Ethereum, Arbitrum and Robinhood Chain"
''','''"v3_router": "0xcaf681a66d020601342297493863e78c959e5cb2"},
    # 3.117.0; routers read back on 2026-12-22 (factory(), factoryV2(), WETH9()). USDT there has 18 decimals. Tokens still on
    # a launchpad's own curve (four.meme) have no pool yet and are reported as not simulated.
    "bnb": {
        "weth": "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c", "usdc": "0x55d398326f99059ff775485246999027b3197955",
        "native": "BNB", "size": 2 * 10 ** 16, "usd_symbol": "USDT", "usd_decimals": 18, "fund": ["PancakeSwap v3", 100],
        "cake2_factory": "0xca143ce32fe78f1f7019d7d551a6402fc5350c73", "cake2_router": "0x10ed43c718714eb63d5aa57b78b54704e256024e",
        "cake3_factory": "0x0bfbcf9fa4f9c56b0f40a671ad40e0805a091865", "cake3_router": "0x13f4ea83d0bd40e75c8222255bc855a974568dd4",
        "v2_factory": "0x8909dc15e40173ff4699343b6eb8132c65e18ec6", "v2_router": "0x4752ba5dbc23f44d87826276bf6fd6b1c372ad24",
        "v3_factory": "0xdb1d10011ad0ff90774d0c6bb92e5c5c8b4461f7", "v3_router": "0xb971ef87ede563556b2ed4b1c0b0019111dd85d2"}}
SIM_CHAIN_TEXT = "Base, Ethereum, Arbitrum, Robinhood Chain and BNB Chain"
''')
r('SIM_CHAINS: Dict[str, Dict[str, str]] = {','SIM_CHAINS: Dict[str, Dict[str, Any]] = {')
r('''              ("Aerodrome", "aero_factory", "79bc57d5", (0, 1)), ("Aerodrome Slipstream", "cl_factory", "28af8d0b", (1, 50, 100, 200, 2000)))
SIM_ROUTER_KEY = {"Uniswap v2": "v2_router", "Uniswap v3": "v3_router", "Aerodrome": "aero_router",
                  "Aerodrome Slipstream": "cl_router"}
''','''              ("PancakeSwap v2", "cake2_factory", "e6a43905", (None,)), ("PancakeSwap v3", "cake3_factory", "1698ee82", (100, 500, 2500, 10000)),
              ("Aerodrome", "aero_factory", "79bc57d5", (0, 1)), ("Aerodrome Slipstream", "cl_factory", "28af8d0b", (1, 50, 100, 200, 2000)))
SIM_ROUTER_KEY = {v[0]: v[1].replace("_factory", "_router") for v in SIM_VENUES}
SIM_V2_KIND, SIM_V3_KIND = ("Uniswap v2", "PancakeSwap v2"), ("Uniswap v3", "PancakeSwap v3")     # same router calls
''')
r('''SIM_ETH_IN = 5 * 10 ** 15                      # 0.005 ETH: small''','''SIM_ETH_IN = 5 * 10 ** 15                      # 0.005 ETH unless the chain sets its own size: small''')
r('''        self.wallet = "0x" + secrets.token_hex(20)
        self.deadline = time.monotonic() + SIM_DEADLINE_SEC
''','''        self.size, self.native = int(self.at.get("size", SIM_ETH_IN)), self.at.get("native", "ETH")
        self.wallet = "0x" + secrets.token_hex(20)
        self.deadline = time.monotonic() + SIM_DEADLINE_SEC
''')
r('''            eth_usd = _token_usd("ethereum", SIM_CHAINS["ethereum"]["weth"], 18) if self.chain == "robinhood" else _token_usd(self.chain, b["weth"], 18)
            if not eth_usd:
                raise RuntimeError("no ETH price to size the pools")
''','''            eth_usd = self.native_usd()
            if not eth_usd:
                raise RuntimeError("no {} price to size the pools".format(self.native))
''')
r('''else _sim_uint(r) / 1e6, 2)
        return sorted(found''','''else _sim_uint(r) / 10 ** b.get("usd_decimals", 6), 2)
        return sorted(found''')
r('''    def label(self, quote: str) -> str:
        return "WETH" if quote''','''    def native_usd(self) -> Optional[float]:
        """Price of the native coin: an Aave oracle, else what the chain's own dollar pool pays for our trade."""
        src = self.at.get("price_chain", self.chain)
        usd = _token_usd(src, SIM_CHAINS[src]["weth"], 18)
        if usd:
            return usd
        got = self.fund_usd()
        return got / 10 ** self.at.get("usd_decimals", 6) / (self.size / 1e18) if got else None

    def fund_calls(self) -> List[Dict[str, str]]:
        """Wrap the native coin and swap it for dollars."""
        b = self.at
        venue, fee = b.get("fund", ["Uniswap v3", 500])
        return [self.call(b["weth"], "d0e30db0", value=self.size),
                self.call(b["weth"], "095ea7b3" + _addr_arg(b[SIM_ROUTER_KEY[venue]]) + _sim_u(SIM_UINT_MAX)),
                self.swap({"venue": venue, "param": fee}, b["weth"], b["usdc"], self.size)]

    def fund_usd(self) -> int:
        """Units of the dollar coin that our trade size buys."""
        calls = self.fund_calls() + [self.call(self.at["usdc"], "70a08231" + _addr_arg(self.wallet))]
        return _sim_uint(self.run([{"stateOverrides": {self.wallet: {"balance": hex(10 ** 20)}}, "calls": calls}])[0]["calls"][-1])

    def label(self, quote: str) -> str:
        return "W" + self.native if quote''')
r('        if p["venue"] == "Uniswap v2":\n','        if p["venue"] in SIM_V2_KIND:\n')
r('        elif p["venue"] == "Uniswap v3":\n','        elif p["venue"] in SIM_V3_KIND:\n')
r('''        calls = [self.call(b["weth"], "d0e30db0", value=SIM_ETH_IN)]
        if p["quote"] == "usdc":
            calls += [self.call(b["weth"], "095ea7b3" + _addr_arg(b["v3_router"]) + _sim_u(SIM_UINT_MAX)),
                      self.swap({"venue": "Uniswap v3", "param": int(b.get("usd_pool_fee", 500))}, b["weth"], b["usdc"], SIM_ETH_IN)]
''','''        calls = self.fund_calls() if p["quote"] == "usdc" else [self.call(b["weth"], "d0e30db0", value=self.size)]
''')
r('usdc_in if p["quote"] == "usdc" else SIM_ETH_IN)\n        buy["gasPrice"]','usdc_in if p["quote"] == "usdc" else self.size)\n        buy["gasPrice"]')
r('p["venue"] in ("Uniswap v2", "Aerodrome") ','p["venue"] in SIM_V2_KIND + ("Aerodrome",) ')
r('''{"tested": False, "size": "0.005 ETH",''','''{"tested": False, "size": "{:g} {}".format(s.size / 1e18, s.native),''')
r('''under ${:,.0f} of WETH or {}".format(SIM_MIN_POOL_USD, s.label("usdc"))''','''under ${:,.0f} of {} or {}".format(SIM_MIN_POOL_USD, s.label("weth"), s.label("usdc"))''')
r('''"no pool against WETH or {} on the exchanges we simulate (Uniswap v4 is not covered)".format(s.label("usdc"))''','''"no pool against {} or {} on the exchanges we simulate (Uniswap v4 is not covered)".format(s.label("weth"), s.label("usdc"))''')
r('''            fund = s.buy_block(p, 1)
            fund["calls"] = fund["calls"][:3] + [s.call(s.at["usdc"], "70a08231" + _addr_arg(s.wallet))]
            usdc_in = _sim_uint(s.run([fund])[0]["calls"][3])
            if not usdc_in:
                raise RuntimeError("the simulated wallet could not get USDC")
''','''            usdc_in = s.fund_usd()
            if not usdc_in:
                raise RuntimeError("the simulated wallet could not get {}".format(s.label("usdc")))
''')
r('usdc_in if p["quote"] == "usdc" else SIM_ETH_IN)), 2)','usdc_in if p["quote"] == "usdc" else s.size)), 2)')
r('''    where = "on {} (0.005 ETH)".format(sim.get("venue"))''','''    where = "on {} ({})".format(sim.get("venue"), sim.get("size") or "0.005 ETH")''')
r('''a simulated purchase of 0.005 ETH failed."''','''a simulated purchase of {} failed.".format(tt.get("size") or "0.005 ETH")''')
r('''    return ["trades larger than 0.005 ETH, other pools''','''    return ["trades larger than " + (sim.get("size") or "0.005 ETH") + ", other pools''')
r('''"liquidity on venues other than Uniswap v2, Uniswap v3 and Aerodrome (''','''"liquidity on venues other than Uniswap v2 and v3, PancakeSwap v2 and v3 and Aerodrome (''')
r('(["trades above 0.005 ETH",','(["trades above " + (tt.get("size") or "0.005 ETH"),')
r('sim.get(k) for k in ("tested", "venue", "buy_ok",','sim.get(k) for k in ("tested", "venue", "size", "buy_ok",')
open(p,'w').write(s)
