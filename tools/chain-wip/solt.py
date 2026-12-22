from m import m
import json,sys,time
exec(compile(open("/tmp/w/solblock.py").read(),"solblock","exec"),m.__dict__)
m._usd_price=lambda s:{"SOL":68.0,"SUI":0.75}.get(s)
_o=m._sol_rpc
def slow(meth,p):
    for i in range(6):
        try: return _o(meth,p)
        except Exception as e:
            if "429" not in str(e): raise
            time.sleep(1.5*(i+1))
    raise
m._sol_rpc=slow
def one(mint):
    t=m.solana_token(mint); ai=m._sol_rpc("getAccountInfo",[mint,{"encoding":"base64"}])["value"]["owner"]
    liq=m.solana_liquidity(mint); return t,liq,m.solana_trade_sim(mint,liq,ai,"runs_own_code_on_transfer" in t["powers"])
if __name__=="__main__":
    for mint in sys.argv[1:]:
        t0=time.time()
        try:
            t,l,r=one(mint); print(t["symbol"],l and (l["venue"],l["quote"],l["depth_usd"]),{k:v for k,v in r.items() if k in("tested","why","buy_ok","sell_ok","buy_error","sell_error","round_trip_loss_pct")},round(time.time()-t0,1))
        except Exception as e: print(mint[:8],"EXC",repr(e)[:200])
