#!/usr/bin/env python3
"""Hourly record of new PancakeSwap v2 pools on BNB Chain: money in the pool, a simulated buy and sale at that
moment, and the money left after 1 and 7 days. Stored in a PRIVATE Hugging Face dataset (this repository is public,
so nothing but counts may be printed). Nothing is bought or sent: every call is a simulation or a read.

  HF_TOKEN=... python3 tools/pool_record.py            # the scheduled run
  python3 tools/pool_record.py --local DIR [--max N]   # dry run into a local folder
"""
import argparse, gzip, io, json, os, random, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

REPO = os.environ.get("RECORD_REPO", "agentdatadesk/new-pool-record")
DS = "https://bsc-dataseed.bnbchain.org"; PN = "https://bsc-rpc.publicnode.com"
F = "0xca143ce32fe78f1f7019d7d551a6402fc5350c73"; W = "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c"
U = "0x55d398326f99059ff775485246999027b3197955"; WU = "0x16b9a82891338f9ba80e2d6970fdda79d1eb0dae"
RT = "0x10ed43c718714eb63d5aa57b78b54704e256024e"; MC = "0xca11bde05977b3631167028862be2a173976ca11"
ME = "0x" + "5a17" * 10; SIZE = 10 ** 16      # 0.01 BNB, as in the 24 December census
MIN_USD = 250                                  # smaller pools: money recorded, no trade test
AGES = {"d1": 86400, "d7": 7 * 86400}

def rpc(m,p,u=DS,tries=5,timeout=60):
    body=json.dumps(dict(jsonrpc="2.0",id=1,method=m,params=p)).encode()
    for k in range(tries):
        try:
            z=json.load(urllib.request.urlopen(urllib.request.Request(u,body,{"Content-Type":"application/json","User-Agent":"my-bot/1"}),timeout=timeout))
            if "result" in z: return z["result"]
            err=str(z["error"])
        except Exception as e: err=repr(e)
        time.sleep(0.5*2**k+random.random()*.3)
    raise RuntimeError(err[:200])
w=lambda x:(x[2:].lower() if isinstance(x,str) else f"{x:x}").rjust(64,"0")
def sim(calls,block="latest",ov=None,**k):
    b={"calls":calls}
    if ov: b["stateOverrides"]=ov
    return rpc("eth_simulateV1",[{"blockStateCalls":[b]},block if isinstance(block,str) else hex(block)],**k)[0]["calls"]
OPS=dict(ADD=1,LT=0x10,GT=0x11,ISZERO=0x15,OR=0x17,SUB=3,CDL=0x35,MLOAD=0x51,MSTORE=0x52,JUMP=0x56,JUMPI=0x57,GAS=0x5a,JD=0x5b,SC=0xfa,RET=0xf3,POP=0x50)
def asm(src):
    out=b"";lab={};fix=[]
    for t in src.split():
        if t.endswith(":"): lab[t[:-1]]=len(out); out+=b"\x5b"
        elif t[0]=="@": fix.append((len(out)+1,t[1:])); out+=b"\x61\0\0"
        elif t in OPS: out+=bytes([OPS[t]])
        else:
            n=int(t,0); b=n.to_bytes(max(1,(n.bit_length()+7)//8),"big"); out+=bytes([0x5f+len(b)])+b
    out=bytearray(out)
    for p,l in fix: out[p:p+2]=lab[l].to_bytes(2,"big")
    return "0x"+out.hex()
def reader(tw,tu):
    S=lambda sel:f"{int(sel,16)<<224:#x} 0 MSTORE"
    return asm(f"""0 CDL 0x220 MSTORE 32 CDL 0x240 MSTORE 0x260 0x200 MSTORE
    loop: 0x240 MLOAD 0x220 MLOAD LT ISZERO @done JUMPI
    {S('1e3dd18b')} 0x220 MLOAD 4 MSTORE 0x20 0x100 0x24 0 {F} GAS SC POP
    {S('70a08231')} 0x100 MLOAD 4 MSTORE 0 0x120 MSTORE 0 0x140 MSTORE
    0x20 0x120 0x24 0 {W} GAS SC POP 0x20 0x140 0x24 0 {U} GAS SC POP
    {tw-1} 0x120 MLOAD GT {tu-1} 0x140 MLOAD GT OR ISZERO @next JUMPI
    0x220 MLOAD 0x200 MLOAD MSTORE 0x100 MLOAD 0x200 MLOAD 0x20 ADD MSTORE 0x120 MLOAD 0x200 MLOAD 0x40 ADD MSTORE 0x140 MLOAD 0x200 MLOAD 0x60 ADD MSTORE
    0x80 0x200 MLOAD ADD 0x200 MSTORE
    next: 1 0x220 MLOAD ADD 0x220 MSTORE @loop JUMP
    done: 0x260 0x200 MLOAD SUB 0x260 RET""")
R="0x"+"99"*20
def read(a,b,tw,tu,block="latest",u=DS):
    r=sim([{"to":R,"data":"0x"+w(a)+w(b),"gas":hex(49_000_000)}],block,{R:{"code":reader(tw,tu)}},u=u)[0]
    if r["status"]!="0x1": raise RuntimeError(str(r)[:200])
    d=r["returnData"][2:]; x=[int(d[i:i+64],16) for i in range(0,len(d),64)]
    return [(x[i],"0x"+f"{x[i+1]:040x}",x[i+2]/1e18,x[i+3]/1e18) for i in range(0,len(x),4)],int(r["gasUsed"],16)
def call(to,data,block="latest"): return sim([{"to":to,"data":data}],block)[0]["returnData"]
def length(block="latest"): return int(call(F,"0x574f2ba3",block),16)


def price(block):
    a = sim([{"to": W, "data": "0x70a08231" + w(WU)}, {"to": U, "data": "0x70a08231" + w(WU)}], block)
    return int(a[1]["returnData"], 16) / int(a[0]["returnData"], 16)


def path(v):
    return w(len(v)) + "".join(map(w, v))


def trade(t, q, block):
    """(result, share of the 0.01 BNB that came back or the reason). A refused sale is tried again one hour later."""
    go = [W, t] if q == W else [W, U, t]
    end = w(int(time.time()) + 10 ** 6)
    buy = {"to": RT, "value": hex(SIZE), "data": "0xb6f9de95" + w(0) + w(128) + w(ME) + end + path(go)}
    bal = {"to": MC, "data": "0x4d2301cc" + w(ME)}

    def run(first, later=None):
        def block_of(calls):
            return {"calls": [dict({"from": ME, "gas": hex(3_000_000)}, **c) for c in calls]}
        steps = [dict(block_of(first), stateOverrides={ME: {"balance": hex(10 ** 19)}})]
        if later:
            steps.append(dict(block_of(later), blockOverrides={"time": hex(int(time.time()) + 3700)}))
        r = rpc("eth_simulateV1", [{"blockStateCalls": steps}, hex(block)], u=PN)
        return [c for b in r for c in b["calls"]]

    r = run([buy, {"to": t, "data": "0x70a08231" + w(ME)}])
    if r[0]["status"] != "0x1":
        return "buy_refused", (r[0].get("error") or {}).get("message", "")[:90]
    amount = int(r[1]["returnData"][2:] or "0", 16)
    if not amount:
        return "bought_nothing", ""
    def sale(amt):
        return ({"to": t, "data": "0x095ea7b3" + w(RT) + w(amt)},
                {"to": RT, "data": "0x791ac947" + w(amt) + w(0) + w(160) + w(ME) + end + path(go[::-1])})

    def back(x):
        return round((int(x[4]["returnData"], 16) - int(x[2]["returnData"], 16)) / SIZE, 4)

    approve, sell = sale(amount)
    x = run([buy, approve, bal, sell, bal])
    if x[3]["status"] == "0x1":
        return "sold", back(x)
    # the same retries as the 24 December census: an hour later with 99.9% of the tokens, then with half
    approve, sell = sale(amount * 999 // 1000)
    x = run([buy], [approve, bal, sell, bal])
    if x[3]["status"] == "0x1":
        return "sold_later", back(x)
    approve, sell = sale(amount // 2)
    x = run([buy], [approve, bal, sell, bal])
    if x[3]["status"] == "0x1":
        return "part_only", back(x)
    return "sale_refused", (x[3].get("error") or {}).get("message", "")[:90]


class Store:
    """The private dataset, or a local folder for a dry run."""

    def __init__(self, local):
        self.local = local
        if local:
            os.makedirs(local, exist_ok=True)
            return
        from huggingface_hub import HfApi
        self.token = os.environ.get("HF_TOKEN") or sys.exit("HF_TOKEN missing")
        self.api = HfApi(token=self.token)
        self.api.create_repo(REPO, repo_type="dataset", private=True, exist_ok=True)
        if not self.api.dataset_info(REPO).private:
            sys.exit("the dataset is public: nothing written")
        self.files = set(self.api.list_repo_files(REPO, repo_type="dataset"))

    def read(self, name):
        if self.local:
            p = os.path.join(self.local, name)
            return open(p, "rb").read() if os.path.exists(p) else None
        if name not in self.files:
            return None          # a failed download raises instead: never restart the state by mistake
        from huggingface_hub import hf_hub_download
        return open(hf_hub_download(REPO, name, repo_type="dataset", token=self.token), "rb").read()

    def write(self, files):
        if self.local:
            for name, data in files.items():
                p = os.path.join(self.local, name)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                open(p, "wb").write(data)
            return
        from huggingface_hub import CommitOperationAdd
        self.api.create_commit(REPO, [CommitOperationAdd(n, io.BytesIO(d)) for n, d in files.items()],
                               commit_message="record", repo_type="dataset")


def pack(rows):
    return gzip.compress("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows).encode())


def unpack(data):
    return [json.loads(line) for line in gzip.decompress(data).decode().splitlines()]


def new_pools(start, end, block, bnb, now):
    found = []
    for a in range(start, end, 500):
        found += read(a, min(end, a + 500), 1, 1, block, u=DS)[0]   # pools with any BNB or USDT in them

    def one(row):
        i, pair, x, y = row
        quote = W if x * bnb >= y else U
        usd = max(x * bnb, y)
        out = {"type": "new", "i": i, "pair": pair, "quote": quote, "usd": round(usd, 2), "bnb_usd": round(bnb, 2),
               "block": block, "ts": now}
        try:
            r = sim([{"to": pair, "data": "0x0dfe1681"}, {"to": pair, "data": "0xd21220a7"}], block)
            both = ["0x" + c["returnData"][-40:] for c in r]
            out["token"] = [t for t in both if t != quote][0]
            if usd >= MIN_USD and out["token"] not in (W, U):
                out["result"], out["detail"] = trade(out["token"], quote, block)
        except Exception as e:  # noqa: BLE001
            out["error"] = type(e).__name__
        return out

    with ThreadPoolExecutor(4) as ex:
        return list(ex.map(one, found))


def later(rows, age, block, bnb, now):
    """Money left in every tested-size pool of an earlier run."""
    rows = [r for r in rows if r["type"] == "new" and r["usd"] >= MIN_USD]
    out = []
    for k in range(0, len(rows), 200):
        part = rows[k:k + 200]
        res = sim([{"to": r["quote"], "data": "0x70a08231" + w(r["pair"])} for r in part], block)
        for r, c in zip(part, res):
            usd = int(c["returnData"], 16) / 1e18 * (bnb if r["quote"] == W else 1)
            out.append({"type": age, "pair": r["pair"], "usd": round(usd, 2), "bnb_usd": round(bnb, 2),
                        "hours": round((now - r["ts"]) / 3600, 1), "ts": now})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--local")
    ap.add_argument("--max", type=int, default=30000, help="most new pairs in one run; the rest waits for the next run")
    args = ap.parse_args()
    store = Store(args.local)
    raw = store.read("state.json")
    state = json.loads(raw) if raw else {"next": None, "runs": []}
    now = int(time.time())
    block = int(rpc("eth_blockNumber", []), 16) - 3          # one pinned block: buy and sale must see the same state
    total, bnb = length(block), price(block)
    start = state["next"] if state["next"] is not None else total - 300
    end = min(total, start + args.max)
    rows = new_pools(start, end, block, bnb, now)
    followed = []
    for run in state["runs"]:
        for age, secs in AGES.items():
            if age not in run["done"] and now - run["ts"] >= secs:
                data = store.read(run["f"])
                if data is None:
                    raise RuntimeError("a recorded run file is missing")
                followed += later(unpack(data), age, block, bnb, now)
                run["done"].append(age)
    name = "runs/{}.jsonl.gz".format(time.strftime("%Y/%m/%d/%H%M", time.gmtime(now)))
    head = {"type": "run", "ts": now, "block": block, "pairs_from": start, "pairs_to": end, "pairs_total": total,
            "bnb_usd": round(bnb, 2), "test_bnb": 0.01, "min_usd": MIN_USD}
    state["runs"] = [r for r in state["runs"] if len(r["done"]) < len(AGES)] + [{"f": name, "ts": now, "done": []}]
    state["next"] = end
    store.write({name: pack([head] + rows + followed), "state.json": json.dumps(state).encode()})
    count = {}
    for r in rows:
        k = r.get("result") or ("error" if "error" in r else "too_small")
        count[k] = count.get(k, 0) + 1
    print("new pairs {}, with money {}, waiting {}, followed up {}, {}".format(
        end - start, len(rows), total - end, len(followed), json.dumps(count, sort_keys=True)))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 - the log is public: no addresses or answers in it
        sys.exit("run failed: " + type(e).__name__)
