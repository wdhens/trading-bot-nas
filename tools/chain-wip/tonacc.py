from tont import *
import random,time,urllib.request
G=lambda u: json.loads(urllib.request.urlopen(urllib.request.Request(u,headers={"User-Agent":"desk/1.0"}),timeout=90).read())
A=G("https://api.ston.fi/v1/assets")["asset_list"]
print(len(A),A[5])
P=G("https://api.ston.fi/v1/pools")["pool_list"]; print(len(P),str(P[0])[:900])
N=m.TON_NATIVE; pt={a["contract_address"] for a in A if a.get("kind")=="Ton" or a.get("symbol") in ("TON","pTON","WTON","pTONv1")}; print(pt)
tv={}
for p in P:
    v=float(p.get("lp_total_supply_usd") or 0)
    a,b=p["token0_address"],p["token1_address"]
    if v<1000 or not ({a,b}&pt): continue
    t=b if a in pt else a
    tv[t]=max(tv.get(t,0),v)
print("tokens with >=1000 usd TON pool",len(tv))
T=sorted(tv); random.Random(7).shuffle(T)
with open("ton_acc.jsonl","a") as fh:
    for t in T[:120]:
        try: k=m.ton_token(t); r=m.ton_trade_sim(t,k.get("admin"))
        except Exception as e: r={"tested":False,"why":"exc "+repr(e)[:120]}; k={}
        fh.write(json.dumps({"t":t,"tvl":tv[t],"k":k,"r":r})+"\n"); fh.flush()
print("done")
