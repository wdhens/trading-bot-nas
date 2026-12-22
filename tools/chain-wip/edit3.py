import sys
F=sys.argv[1]; s=open(F).read()
def r(a,b,n=1):
    global s
    assert s.count(a)==n,(s.count(a),a[:90]); s=s.replace(a,b)
HEX=open("/tmp/sol/P.hex").read().strip()
# --- token-only chains
r('LEND_RPCS["ethereum-prime"] = LEND_RPCS["ethereum"]','''# 3.117.0: chains we read tokens on, without a lending market. Kept apart, because the lending feeds loop over LEND_RPCS.
TOKEN_RPCS = {"tron": [u for u in dict.fromkeys([os.getenv("TRON_EVM_RPC_URL", ""), "https://tron-evm-rpc.publicnode.com",
                                                 "https://api.trongrid.io/jsonrpc"]) if u]}


def _chain_rpcs(chain: str) -> List[str]:
    return LEND_RPCS.get(chain) or TOKEN_RPCS[chain]


LEND_RPCS["ethereum-prime"] = LEND_RPCS["ethereum"]''')
r('    for url in LEND_RPCS[chain]:\n','    for url in _chain_rpcs(chain):\n',2)
# --- Solana simulation
sol=open("/tmp/w/solblock.py").read().rstrip()+"\n"
tron='''

# ─────────────────────────────────────────────────────────────
# 3.117.0 TRON. Tokens there are Solidity contracts, and public nodes answer eth_getCode and eth_call, so the contract checks for
# EVM chains work once the address is converted. There is no eth_simulateV1. Instead we send a small contract to a read-only
# call (tools/probe/TradeProbe.sol): inside that call it buys the token on SunSwap v2, sells it all, reports the amounts, and
# is thrown away. Nothing is deployed, signed or spent; the call is made in the name of a public exchange wallet with TRX.
# ─────────────────────────────────────────────────────────────
TRON_NODES = [u for u in dict.fromkeys([os.getenv("TRON_RPC_URL", ""), "https://tron-rpc.publicnode.com", "https://api.trongrid.io"]) if u]
TRON_SIM_WALLET = os.getenv("TRON_SIM_WALLET", "TMuA6YqfCeX8EhbfYEg5y7S4DqzSJireY9")          # Binance, public
TRON_ROUTER, TRON_FACTORY = "TKzxdSv2FZKQrEqkKVgp5DcwEXBEKMg2Ax", "TKWJdrQkqHisa1X8HUdHEfREvTzw4pMAaY"
TRON_WTRX, TRON_USDT = "TNUC9Qb1rRpS5CbWLmNMxXBjyFoydXjWFR", "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
TRON_SIM_TRX = 50
TRON_PROBE = "''' + HEX + '''"


def tron_hex(addr: str) -> str:
    return "0x" + b58decode(addr)[1:21].hex()


def tron_addr(hexaddr: str) -> str:
    b = b"\\x41" + bytes.fromhex(hexaddr[2:].rjust(40, "0"))
    return b58encode(b + hashlib.sha256(hashlib.sha256(b).digest()).digest()[:4])


def tron_probe(token: str, pool: str, mid: str = "", share: float = 1.0, trx: int = TRON_SIM_TRX) -> Dict[str, Any]:
    """Runs the probe. mid = coin the trade goes through when the pool is not against TRX. Raises when no node answers."""
    data = TRON_PROBE + "".join(_addr_arg(a) for a in (tron_hex(TRON_ROUTER), tron_hex(TRON_WTRX), token, pool, mid or "0x0")) + \\
        hex(int(share * 10000))[2:].rjust(64, "0")
    last: Any = None
    for host in TRON_NODES:
        try:
            req = urllib.request.Request(host + "/wallet/triggerconstantcontract", json.dumps(
                {"owner_address": TRON_SIM_WALLET, "data": data, "call_value": trx * 10 ** 6, "visible": True}).encode(),
                {"Content-Type": "application/json", "User-Agent": UA})
            with urllib.request.urlopen(req, timeout=15) as resp:
                res = json.loads(resp.read(1_000_000))
            out = (res.get("constant_result") or [""])[0]
            if len(out) >= 8 * 64:
                w = [int(out[i * 64:i * 64 + 64], 16) for i in range(8)]
                return {"buy_ok": bool(w[0] and w[1]), "got": w[1], "left_pool": w[2], "sell_ok": bool(w[3]), "back": w[4],
                        "arrived": w[5], "step": w[6], "paid": w[7]}
            last = str(res.get("result"))[:160]
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise RuntimeError("tron simulation failed: {}".format(str(last)[:160]))


def tron_pools(token: str) -> List[Dict[str, Any]]:
    """SunSwap v2 pools of a token (0x form) against TRX and USDT, deepest first."""
    out = []
    trx = _usd_price("TRX")
    for sym, q, dec, usd in (("TRX", TRON_WTRX, 6, trx), ("USDT", TRON_USDT, 6, 1.0)):
        q = tron_hex(q)
        if q == token:
            continue
        try:
            w = _words(_eth_call("tron", tron_hex(TRON_FACTORY), "0xe6a43905" + _addr_arg(token) + _addr_arg(q)))
            if not w or not w[0]:
                continue
            pool = "0x" + hex(w[0])[2:].rjust(40, "0")
            bal = _words(_eth_call("tron", q, "0x" + _SEL["balanceOf"] + _addr_arg(pool)))[0] / 10 ** dec
        except RuntimeError:
            continue
        if usd is None:
            raise RuntimeError("no TRX price")
        out.append({"venue": "SunSwap v2", "pool": pool, "quote": sym, "quote_usd": round(bal * usd, 2)})
    return sorted(out, key=lambda p: -p["quote_usd"])


def tron_trade_sim(token: str) -> Dict[str, Any]:
    """Same shape as build_trade_sim(). token in 0x form."""
    out: Dict[str, Any] = {"tested": False, "size": "{} TRX".format(TRON_SIM_TRX),
                           "method": "read-only contract call on live chain state; nothing was signed or spent"}
    pools = tron_pools(token)
    if not pools:
        out["why"] = "no pool against TRX or USDT on SunSwap v2 (SunSwap v3 and v4 and SunPump are not covered)"
        return out
    p = pools[0]
    out.update({"venue": p["venue"], "pool": tron_addr(p["pool"]), "quote": p["quote"], "pool_quote_usd": p["quote_usd"]})
    if p["quote_usd"] < SIM_MIN_POOL_USD:
        out["why"] = "the deepest pool holds under ${:,.0f} of TRX or USDT".format(SIM_MIN_POOL_USD)
        return out
    mid = "" if p["quote"] == "TRX" else tron_hex(TRON_USDT)
    r = tron_probe(token, p["pool"], mid)
    if r["step"] < 1:
        out["why"] = "the simulated wallet could not get TRX"
        return out
    out.update({"tested": True, "buy_ok": r["buy_ok"], "sell_ok": None})
    if not r["buy_ok"]:
        out["buy_error"] = "refused"
        return out
    out["buy_tax_pct"] = round(max(0.0, 100 * (1 - r["got"] / r["left_pool"])), 2) if r["left_pool"] else None
    share = 1.0
    if not r["sell_ok"]:
        for share in SIM_SMALLER_SALES:
            part = tron_probe(token, p["pool"], mid, share)
            if part["buy_ok"] and part["sell_ok"]:
                r = part
                if share < 0.99:
                    out["largest_sale_that_worked_pct"] = round(100 * share)
                break
    out["sell_ok"] = r["sell_ok"]
    if not r["sell_ok"]:
        out["sell_error"] = "refused"
        return out
    out["sell_tax_pct"] = round(max(0.0, 100 * (1 - r["arrived"] / (r["got"] * share))), 2) if r["got"] else None
    out["round_trip_loss_pct"] = round(100 * (1 - r["back"] / share / r["paid"]), 2)
    return out
'''
r('\n\ndef _clean_symbol(v: Any)','\n\n'+sol+tron+'\n\ndef _clean_symbol(v: Any)')
r('Sui: Cetus and Bluefin. A sale is NOT simulated on these chains; the answer says so.','Sui: Cetus and Bluefin. A sale is simulated on Solana (3.117.0), not on Sui; the answer says so.')
r('            "blocks": blocks, "tax_pct": fee / 100, "standard": SOL_TOKEN_PROGRAMS[acc["owner"]]}','            "blocks": blocks, "tax_pct": fee / 100, "standard": SOL_TOKEN_PROGRAMS[acc["owner"]], "program": acc["owner"]}')
r('''            "transfer_fee_pct": t["tax_pct"], "blocks": t["blocks"], "unknown"''','''            "transfer_fee_pct": t["tax_pct"], "blocks": t["blocks"], "program": t.get("program"), "unknown"''')
r('''"solana": ["a simulated purchase and sale (transfer rules are read instead)", SOL_POOLS''','''"solana": ["a simulated purchase and sale (transfer rules are read instead)", "trades larger than 0.2 SOL", SOL_POOLS''')
r('liq: Optional[Dict[str, Any]], liq_failed: bool) -> Dict[str, Any]:','liq: Optional[Dict[str, Any]], liq_failed: bool,\n                   sim: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:')
r('''            trading = _dim("critical", "; ".join(risk["blocks"]))
''','''            trading = _dim("critical", "; ".join(risk["blocks"]))
        elif (sim or {}).get("tested"):
            trading = sim_trading_dim(sim)
''')
r('''in the token's rules; a sale is not simulated on {}".format(chain.capitalize()))''','''in the token's rules; a sale was not simulated{}".format(
                ": " + sim["why"] if (sim or {}).get("why") else " on " + chain.capitalize()))''')
r('"transfer_fee_pct": (risk or {}).get("transfer_fee_pct"), "trade_test": None,','"transfer_fee_pct": (risk or {}).get("transfer_fee_pct"), "trade_test": sim_brief(sim),')
r('''    risk = res.get("risk")
    d = alt_token_dims(chain, token, risk, res.get("liq"), "liq" in errs)
''','''    risk, sim = res.get("risk"), None
    if chain == "solana" and TRADE_SIM and token != SOL_WRAPPED and (risk or {}).get("program") and "liq" not in errs:
        try:
            sim = solana_trade_sim(token, res.get("liq"), risk["program"], "runs_own_code_on_transfer" in risk["flags"])
            if sim.get("tested"):
                sim["buy_tax_pct"] = sim["sell_tax_pct"] = risk["transfer_fee_pct"]          # written in the token's own account
        except Exception as exc:  # noqa: BLE001
            print("solana simulation {}: {}".format(token, str(exc)[:160]), file=sys.stderr)
            sim = {"tested": False, "why": "the simulation service did not answer, try again later"}
    d = alt_token_dims(chain, token, risk, res.get("liq"), "liq" in errs, sim)
''')
r('"liquidity": res.get("liq"), "trade_simulation": None,\n            "inputs": ["rights over the token", "transfer rules", ','"liquidity": res.get("liq"), "trade_simulation": sim,\n            "inputs": ["rights over the token", "transfer rules"] + (["simulated purchase and sale"] if (sim or {}).get("tested") else []) + [')
r('"not_checked": ALT_NOT_CHECKED[chain] + list(','"not_checked": ALT_NOT_CHECKED[chain][1 if (sim or {}).get("tested") else 0:] + list(')
# --- Tron through the EVM route
r('''def alt_chain_of(token: str) -> str:
''','''def tron_token_error(token: str) -> str:
    try:
        ok = re.fullmatch(r"T[1-9A-HJ-NP-Za-km-z]{33}", token) and tron_addr(tron_hex(token)) == token
    except ValueError:
        ok = False
    return "" if ok else "token must be a Tron contract address (T + 33 characters)"


def alt_chain_of(token: str) -> str:
''')
r('''        return "sui"
    return ""''','''        return "sui"
    if token.startswith("T") and not tron_token_error(token):
        return "tron"
    return ""''')
r('''    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", tok):
        return None, "token must be a contract address (0x + 40 hex characters), a Solana mint address or a Sui coin type"
''','''    if alt == "tron":
        err = tron_token_error(tok)
        return (None, err) if err else ({"token": tok, "chain": alt}, "")
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", tok):
        return None, "token must be a contract address (0x + 40 hex characters), a Tron or Solana token address or a Sui coin type"
''')
r('if c != "ethereum-prime"] + list(ALT_CHAINS))','if c != "ethereum-prime"] + list(TOKEN_RPCS) + list(ALT_CHAINS))')
r('for c in ALT_CHAINS))','for c in tuple(TOKEN_RPCS) + ALT_CHAINS))')
r('''        return build_alt_risk(params["chain"], params["token"])
''','''        return build_alt_risk(params["chain"], params["token"])
    if params["chain"] == "tron":
        return dict(tron_names(build_token_risk("tron", tron_hex(params["token"]))), token=params["token"])
''')
r('''def build_token_risk_query(''','''def tron_names(risk: Dict[str, Any]) -> Dict[str, Any]:
    """Owner and proxy addresses in the form people on Tron know."""
    own, prox = dict(risk.get("ownership") or {}), dict(risk.get("proxy") or {})
    for d, k in ((own, "owner"), (prox, "implementation"), (prox, "admin"), (prox, "beacon")):
        if d.get(k):
            d[k] = tron_addr(d[k])
    return dict(risk, ownership=own, proxy=prox)


def build_token_risk_query(''')
r('''def build_verdict_token(chain: str, token: str) -> Dict[str, Any]:
    inp = _verdict_inputs(chain, token)
''','''def build_verdict_token(chain: str, token: str) -> Dict[str, Any]:
    inp = _verdict_inputs(chain, tron_hex(token) if chain == "tron" else token)
''')
r('''            seen = 2 * (out["sim"].get("pool_quote_usd")''','''        if chain == "tron":
            try:
                out["sim"] = tron_trade_sim(token)
            except Exception as exc:  # noqa: BLE001
                print("tron simulation {}: {}".format(token, str(exc)[:160]), file=sys.stderr)
                out["sim"] = {"tested": False, "why": "the simulation service did not answer, try again later"}
        if out["sim"]:
            seen = 2 * (out["sim"].get("pool_quote_usd")''')
open(F,"w").write(s)
