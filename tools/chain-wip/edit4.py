import sys
F=sys.argv[1]; s=open(F).read()
def r(a,b,n=1):
    global s
    assert s.count(a)==n,(s.count(a),a[:90]); s=s.replace(a,b)
sui=open("/tmp/w/suiblock.py").read().rstrip()+"\n"
sui=sui.replace('    out["error"] = msg\n','    print("sui simulation: {}".format(msg[:200]), file=sys.stderr)\n')
r('\n\ndef sui_coin_type(coin: str)','\n\n'+sui+'\n\ndef sui_coin_type(coin: str)')
r('"quote": n, "depth_usd": round(usd, 2)}\n    return best\n\n\n# ───','"quote": n, "coin_side": "a" if side == "coin_b" else "b", "depth_usd": round(usd, 2)}\n    return best\n\n\n# ───') if '"quote": n, "depth_usd": round(usd, 2)}\n    return best\n\n\n# ───' in s else r('best = {"venue": dex, "pool": node["address"], "quote": n, "depth_usd"','best = {"venue": dex, "pool": node["address"], "quote": n, "coin_side": "a" if side == "coin_b" else "b", "depth_usd"')
r('A sale is simulated on Solana (3.117.0), not on Sui; the answer says so.','Since 3.118.0 a sale is simulated on both.')
r('"sui": ["a simulated purchase and sale (issuer rights are read instead)", ','"sui": ["a simulated purchase and sale (issuer rights are read instead)", "trades larger than 2 SUI", ')
i=s.index('    if chain == "solana" and TRADE_SIM and token != SOL_WRAPPED'); j=s.index('    d = alt_token_dims(chain, token, risk, res.get("liq"), "liq" in errs, sim)',i)
s=s[:i]+'''    if TRADE_SIM and token not in (SOL_WRAPPED, SUI_COIN) and risk and "no_contract_code" not in risk["flags"] and "liq" not in errs:
        try:
            if chain == "sui":
                sim = sui_trade_sim(token, res.get("liq"))
            else:
                sim = solana_trade_sim(token, res.get("liq"), risk["program"], "runs_own_code_on_transfer" in risk["flags"])
                if sim.get("tested"):
                    sim["buy_tax_pct"] = sim["sell_tax_pct"] = risk["transfer_fee_pct"]      # written in the token's own account
        except Exception as exc:  # noqa: BLE001
            print("{} simulation {}: {}".format(chain, token, str(exc)[:160]), file=sys.stderr)
            sim = {"tested": False, "why": "the simulation service did not answer, try again later"}
'''+s[j:]
s=s.replace("3.117.0","3.118.0")
# USDT on Tron and the like: context, as for coins listed by Aave
r('"2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo": "PYUSD (Paxos)", SUI_USDC: "USDC (Circle)"}','"2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo": "PYUSD (Paxos)", SUI_USDC: "USDC (Circle)",\n             "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t": "USDT (Tether)"}')
open(F,"w").write(s)
