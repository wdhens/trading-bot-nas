import sys
F=sys.argv[1]; s=open(F).read()
def r(a,b,n=1):
    global s
    assert s.count(a)==n,(s.count(a),a[:90]); s=s.replace(a,b)
ton=open("/tmp/w/tonblock.py").read().rstrip()+"\n"
r('\n\ndef _clean_symbol(v: Any)','\n\n'+ton+'\n\ndef _clean_symbol(v: Any)')
if "\nimport binascii\n" not in s: r('\nimport base64\n','\nimport base64\nimport binascii\n')
r('ALT_CHAINS = ("solana", "sui")','ALT_CHAINS = ("solana", "sui", "ton")')
s=s.replace('3.118.0','3.119.0')
r('''    if token.startswith("T") and not tron_token_error(token):''','''    if not alt_token_error("ton", token):
        return "ton"
    if token.startswith("T") and not tron_token_error(token):''')
r('''        return "" if ok else "token must be a Solana mint address (32 to 44 characters)"
''','''        return "" if ok else "token must be a Solana mint address (32 to 44 characters)"
    if chain == "ton":
        try:
            ton_raw(token)
            return ""
        except ValueError:
            return "token must be a TON address (EQ... or UQ..., 48 characters)"
''')
r('({"token": sui_coin_type(tok) if alt == "sui" else tok, "chain": alt}, "")','({"token": sui_coin_type(tok) if alt == "sui" else ton_friendly(tok) if alt == "ton" else tok, "chain": alt}, "")')
r('a Tron or Solana token address or a Sui coin type"','a Tron, Solana or TON token address or a Sui coin type"')
r('    t = solana_token(token) if chain == "solana" else sui_token(token)\n','    t = {"solana": solana_token, "sui": sui_token, "ton": ton_token}[chain](token)\n')
r('"program": t.get("program"), "unknown"','"program": t.get("program"), "admin": t.get("admin"), "unknown"')
r('chain.capitalize()),\n            "as_of"','ALT_NAMES[chain]),\n            "as_of"')
r('''ALT_NOT_CHECKED = {
''','''ALT_NAMES = {"solana": "Solana", "sui": "Sui", "ton": "TON"}
ALT_NOT_CHECKED = {
    "ton": ["a sale by a real holder in simulation", "a purchase in simulation, and trades larger than 3 TON", "pools on DeDust and exchanges other than STON.fi",
            "what the token's own contract code can still do later", "holder and deployer concentration", "liquidity lock", "off-chain issuer controls"],
''')
r('    where = "Orca, Raydium CLMM/CPMM, PumpSwap" if chain == "solana" else "Cetus, Bluefin"\n','    where = {"solana": "Orca, Raydium CLMM/CPMM, PumpSwap", "sui": "Cetus, Bluefin", "ton": "STON.fi"}[chain]\n')
r('else " on " + chain.capitalize()))','else " on " + ALT_NAMES[chain]))')
r('"liq": lambda: solana_liquidity(token) if chain == "solana" else sui_liquidity(token)}','"liq": lambda: {"solana": solana_liquidity, "sui": sui_liquidity, "ton": ton_liquidity}[chain](token)}')
r('''            if chain == "sui":
                sim = sui_trade_sim''','''            if chain == "ton":
                sim = ton_trade_sim(token, risk.get("admin"))
            elif chain == "sui":
                sim = sui_trade_sim''')
r('"source": "public {} node".format(chain.capitalize())','"source": "public {} node".format(ALT_NAMES[chain]) + (" (toncenter.com) and STON.fi" if chain == "ton" else "")')
r('''def ton_trade_sim(token''','''def ton_liquidity(token: str) -> Optional[Dict[str, Any]]:
    """The STON.fi pool a small sale would go through: its TON side in USD, doubled."""
    q = ton_quote(TON_NATIVE, token, TON_SIM_TON * 10 ** 9)
    if not q:
        return None
    p = _ton_get("{}/pools/{}".format(TON_STONFI, q["pool_address"])).get("pool") or {}
    side = next((p["reserve{}".format(i)] for i in (0, 1) if ton_raw(p.get("token{}_address".format(i)) or TON_NATIVE) != ton_raw(token)), None)
    usd = _usd_price("TON")
    if side is None or not usd:
        raise RuntimeError("no TON pool size or price")
    return {"venue": "STON.fi", "pool": q["pool_address"], "quote": "TON", "depth_usd": round(2 * int(side) / 1e9 * usd, 2)}


def ton_trade_sim(token''')
s=s.replace('"buy_ok": True, "sell_ok": True, "sell_tax_pct": None','"buy_ok": True, "sale_only": True, "sell_ok": True, "sell_tax_pct": None').replace('"buy_ok": True, "sell_ok": False, "sell_error": "{} holders','"buy_ok": True, "sale_only": True, "sell_ok": False, "sell_error": "{} holders')
# wording for a sale by a holder
r('''    if not sim.get("sell_ok"):
        return _dim("critical", "in simulation''','''    if sim.get("sale_only"):                             # TON: real holders try a sale; there is no purchase
        if not sim.get("sell_ok"):
            return _dim("critical", "in simulation real holders cannot sell the token {}: {}".format(where, sim.get("sell_error")))
        loss = sim.get("round_trip_loss_pct") or 0.0
        return _dim("critical" if loss >= SIM_TAX_CRITICAL else "elevated" if loss >= SIM_TAX_ELEVATED else "low",
                    "a real holder can sell in simulation {}: the sale brings back {:.1f}% less than buying the same amount costs, network fees included".format(where, loss))
    if not sim.get("sell_ok"):
        return _dim("critical", "in simulation''')
r('''"buy_tax_pct", "sell_tax_pct", "round_trip_loss_pct")}
    out["owner_can''','''"buy_tax_pct", "sell_tax_pct", "round_trip_loss_pct")}
    if sim.get("sale_only"):
        out["sale_only"] = True
    out["owner_can''')
r('''    if not tt.get("sell_ok"):
        return "Trade test: in''','''    if tt.get("sale_only"):
        return "Trade test: in our simulation real holders could not sell this token." if not tt.get("sell_ok") else \\
            "Trade test: in our simulation a real holder sells this token; the sale brings back {:.1f}% less than buying the same amount costs.".format(tt.get("round_trip_loss_pct") or 0.0)
    if not tt.get("sell_ok"):
        return "Trade test: in''')
r('Solana, Tron, Sui and more.','Solana, Tron, TON, Sui and more.')
r('(0x..., T...), Solana mint or Sui coin type','(0x..., T..., EQ...), Solana mint or Sui coin type')
open(F,"w").write(s)
