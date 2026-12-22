import sys,json,time,urllib.request,collections; sys.path.insert(0,"/home/user/trading-bot-nas/pay-server/releases/pay-20261224-1600")
import nas_pay_server as m
def get(u):
    for w in (0,4,12):
        time.sleep(w)
        try: return json.loads(urllib.request.urlopen(urllib.request.Request(u,headers={"User-Agent":"accuracy-test/1.0"}),timeout=20).read())
        except Exception as e: err=e
    return {}
T=list(dict.fromkeys(json.loads(l)["token"] for l in open("/tmp/w/sol_acc.jsonl") if '"token"' in l))
C=collections.Counter()
on=lambda g,k: (g.get(k) or {}).get("status")=="1"
for i in range(0,len(T)):
    t=T[i]; g=((get("https://api.gopluslabs.io/api/v1/solana/token_security?contract_addresses="+t).get("result") or {}).get(t)) or {}
    if not g: C["no reference"]+=1; continue
    try: a=m.solana_token(t)
    except Exception: C["read failed"]+=1; continue
    P=set(a["powers"])
    for ours,theirs in (("can_mint","mintable"),("can_freeze_wallets","freezable"),("can_take_tokens_from_wallets","balance_mutable_authority"),("can_change_transfer_fee","transfer_fee_upgradable")):
        k=(ours in P,on(g,theirs)); C[(ours,)+k]+=1
        if k[0]!=k[1]: print("DIFF",t,a.get("symbol"),ours,"ours",k[0],"goplus",k[1])
    C[("blocked",bool(a["blocks"]),g.get("non_transferable")=="1" or g.get("default_account_state")=="2")]+=1
    time.sleep(0.7)
for x in C.items(): print(x)
