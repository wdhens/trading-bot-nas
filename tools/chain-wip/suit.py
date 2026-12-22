import sys; sys.path.insert(0,"/home/user/trading-bot-nas/pay-server/releases/pay-20261224-1600")
import nas_pay_server as m
m._usd_price=lambda s,o=m._usd_price: {"SOL":130.0,"SUI":1.6,"TRX":0.28}.get(s) or o(s)
exec(compile(open("/tmp/w/suiblock.py").read(),"sb","exec"),m.__dict__)
import inspect
src=inspect.getsource(m.sui_liquidity).replace('"quote": n, "depth_usd"','"quote": n, "coin_side": "a" if side == "coin_b" else "b", "depth_usd"')
exec(compile(src,"sl","exec"),m.__dict__)
if __name__=="__main__":
    for c in sys.argv[1:]:
        c=m.sui_coin_type(c); p=m.sui_liquidity(c); print(c[:20],c.split("::")[-1],p); print("  ",m.sui_trade_sim(c,p) if p else None)
