from m import m
import json,hashlib,urllib.request,sys
def t2h(a): return "0x"+m.b58decode(a)[1:21].hex()
def h2t(h): b=b"\x41"+bytes.fromhex(h[-40:]); return m.b58encode(b+hashlib.sha256(hashlib.sha256(b).digest()).digest()[:4])
U="https://tron-evm-rpc.publicnode.com"
def J(u,b):
    r=urllib.request.Request(u,json.dumps(b).encode(),{"Content-Type":"application/json","User-Agent":"desk/1.0"})
    try: return json.loads(urllib.request.urlopen(r,timeout=20).read())
    except urllib.error.HTTPError as e: return {"http":e.code,"b":e.read()[:200]}
def call(to,data): return J(U,{"jsonrpc":"2.0","id":1,"method":"eth_call","params":[{"to":to,"data":"0x"+data},"latest"]})
ROUTER,FAC,WTRX=[t2h(x) for x in ("TKzxdSv2FZKQrEqkKVgp5DcwEXBEKMg2Ax","TKWJdrQkqHisa1X8HUdHEfREvTzw4pMAaY","TNUC9Qb1rRpS5CbWLmNMxXBjyFoydXjWFR")]
USDT=t2h("TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"); 
RICH="TMuA6YqfCeX8EhbfYEg5y7S4DqzSJireY9"
def probe(token,trx=50,host="https://tron-rpc.publicnode.com"):
    pool=call(FAC,"e6a43905"+m._addr_arg(token)+m._addr_arg(WTRX)); p="0x"+pool["result"][-40:] if "result" in pool else pool
    code=open("/tmp/sol/P.hex").read()+"".join(m._addr_arg(x) for x in (ROUTER,WTRX,token,p))
    r=J(host+"/wallet/triggerconstantcontract",{"owner_address":RICH,"data":code,"call_value":trx*10**6,"visible":True})
    return p,r
if __name__=="__main__":
    print(str(call(ROUTER,"c45a0155"))[:200],FAC)
    for tk in ("TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t","TCFLL5dx5ZJdKnWuesXxi1VPwjLVmWZZy9"):
        p,r=probe(t2h(tk)); print(p,json.dumps(r)[:900])
def dec(r):
    c=(r.get("constant_result") or [""])[0]; res=r.get("result"),r.get("energy_used")
    return [int(c[i*64:i*64+64],16) for i in range(8)] if len(c)>=512 else c[:200], res, len(c)
