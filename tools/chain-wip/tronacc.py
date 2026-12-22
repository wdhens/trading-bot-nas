import sys,json,random,time,urllib.request; sys.path.insert(0,"/home/user/trading-bot-nas/pay-server/releases/pay-20261224-1600")
import nas_pay_server as m
m._usd_price=lambda s: {"TRX":0.28}.get(s,1.0)
H=m.tron_hex; W=H(m.TRON_WTRX); F=H(m.TRON_FACTORY)
def call(to,data):
    for w in (0,1,3):
        time.sleep(w)
        try: return m._eth_call("tron",to,"0x"+data)
        except Exception as e: err=e
    return None
def gp(t):
    try:
        r=json.loads(urllib.request.urlopen(urllib.request.Request("https://api.gopluslabs.io/api/v1/token_security/tron?contract_addresses="+t,headers={"User-Agent":"accuracy-test/1.0"}),timeout=20).read())
        g=next(iter((r.get("result") or {}).values()),{})
        return {k:g.get(k) for k in ("is_honeypot","cannot_sell_all","sell_tax","buy_tax","transfer_pausable","is_blacklisted")}
    except Exception as e: return {"exc":repr(e)[:60]}
n=int(call(F,"574f2ba3"),16); rnd=random.Random(11); done=0; t0=time.time()
with open("/tmp/w/tron_acc.jsonl","w") as fh:
    for i in rnd.sample(range(n),n):
        if done>=150 or time.time()-t0>3000: break
        x=call(F,"1e3dd18b"+m._sim_u(i))
        if not x: continue
        p="0x"+x[-40:]; b=call(W,"70a08231"+m._addr_arg(p))
        if not b or int(b,16)/1e6*0.28<300: continue
        a=["0x"+call(p,s)[-40:] for s in ("0dfe1681","d21220a7")]; o=[z for z in a if z!=W]
        if len(o)!=1: continue
        try: r=m.tron_trade_sim(o[0])
        except Exception as e: r={"exc":str(e)[:100]}
        t=m.tron_addr(o[0]); fh.write(json.dumps({"t":t,"trx":int(b,16)/1e6,"r":r,"gp":gp(t)})+"\n"); fh.flush(); done+=1
print("done",done)
