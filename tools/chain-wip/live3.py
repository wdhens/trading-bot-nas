import sys,time,json; sys.path.insert(0,"/tmp/w"); sys.path.insert(0,"/home/user/trading-bot-nas/pay-server/releases/pay-20261224-1600")
import nas_pay_server as m
m._usd_price=lambda s,o=m._usd_price: {"SOL":130.0,"SUI":1.6,"TRX":0.28}.get(s) or o(s)
for t in sys.argv[1:]:
    q,e=m.validate_token_risk({"token":[t]}); t0=time.time()
    if e: print(t,e); continue
    v=m.build_verdict_query(q); print("\n",q,round(time.time()-t0,1),"s",v["answer"]["symbol"],v["answer"]["decision"],v["answer"].get("reason")[:200]); print({k:(d["level"],str(d.get("why") or d)[:170]) for k,d in v["dimensions"].items() if k!="economic"}); print(v["factors"]["trade_test"]); print(v["not_checked"][:2])
