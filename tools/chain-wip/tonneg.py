from tont import *
import random,urllib.request
G=lambda u: json.loads(urllib.request.urlopen(urllib.request.Request(u,headers={"User-Agent":"desk/1.0"}),timeout=90).read())
A=G("https://api.ston.fi/v1/assets")["asset_list"]
bl=[a for a in A if a.get("blacklisted")]; tx=[a for a in A if a.get("taxable")]
print("blacklisted",len(bl),"taxable",len(tx),flush=True)
P=G("https://api.ston.fi/v1/pools")["pool_list"]; tv={}
for p in P:
    for k in ("token0_address","token1_address"): tv[p[k]]=max(tv.get(p[k],0),float(p.get("lp_total_supply_usd") or 0))
for name,L in (("blacklisted",bl),("taxable",tx)):
    L=sorted([a for a in L if a.get("kind")=="Jetton" and tv.get(a["contract_address"],0)>100],key=lambda a:-tv[a["contract_address"]]); print(name,"with pool",len(L),flush=True)
    for a in L[:25]:
        t=a["contract_address"]
        try: k=m.ton_token(t); r=m.ton_trade_sim(t,k.get("admin"))
        except Exception as e: r={"why":repr(e)[:100]}
        print(name,t,a["symbol"][:12].encode("ascii","replace"),round(tv[t]),r.get("sell_ok"),r.get("round_trip_loss_pct"),r.get("why") or r.get("sell_error"),flush=True)
