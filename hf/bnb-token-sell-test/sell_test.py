import json, time, urllib.request

RPC = "https://bsc-rpc.publicnode.com"                      # any BNB Chain node that supports eth_simulateV1
ROUTER = "0x10ed43c718714eb63d5aa57b78b54704e256024e"       # PancakeSwap v2 router
WBNB = "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c"
ME = "0x" + "5a17" * 10                                     # a made-up wallet; nothing is signed or spent
MULTICALL = "0xca11bde05977b3631167028862be2a173976ca11"    # reads a wallet's BNB balance
SIZE = 10**16                                               # 0.01 BNB


def word(x):
    return (x[2:].lower() if isinstance(x, str) else f"{x:x}").rjust(64, "0")


def rpc(method, params):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    req = urllib.request.Request(RPC, json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "User-Agent": "sell-test/1"})
    reply = json.load(urllib.request.urlopen(req, timeout=20))
    if "error" in reply:
        raise RuntimeError(reply["error"]["message"])
    return reply["result"]


def simulate(calls, block):
    state = {"stateOverrides": {ME: {"balance": hex(10**18)}},
             "calls": [{"from": ME, **c} for c in calls]}
    return rpc("eth_simulateV1", [{"blockStateCalls": [state]}, block])[0]["calls"]


def sell_test(token):
    block = hex(int(rpc("eth_blockNumber", []), 16) - 3)      # use one block, or the price can move in between
    end = word(int(time.time()) + 3600)
    buy = {"to": ROUTER, "value": hex(SIZE), "data": "0xb6f9de95" + word(0) + word(128) + word(ME) + end
           + word(2) + word(WBNB) + word(token)}
    balance = {"to": token, "data": "0x70a08231" + word(ME)}
    bought = simulate([buy, balance], block)
    if bought[0]["status"] != "0x1":
        return "could not buy (no PancakeSwap v2 pool, or the purchase was refused)"
    amount = int(bought[1]["returnData"], 16)
    approve = {"to": token, "data": "0x095ea7b3" + word(ROUTER) + word(amount)}
    sell = {"to": ROUTER, "data": "0x791ac947" + word(amount) + word(0) + word(160) + word(ME) + end
            + word(2) + word(token) + word(WBNB)}
    wallet = {"to": MULTICALL, "data": "0x4d2301cc" + word(ME)}          # getEthBalance
    result = simulate([buy, approve, wallet, sell, wallet], block)
    if result[3]["status"] != "0x1":
        return "bought, but the sale was refused"
    back = int(result[4]["returnData"], 16) - int(result[2]["returnData"], 16)
    return f"sold, {100 * back / SIZE:.1f}% of the money came back"


if __name__ == "__main__":
    import sys
    print(sell_test(sys.argv[1]))
