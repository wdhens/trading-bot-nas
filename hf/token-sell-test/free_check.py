"""Ask the free token check of Agent Data Desk. No account, no key, no wallet."""
import json
import urllib.request

URL = "https://strawberryking.synology.me/mcp?src=art"


def free_check(token, chain="base"):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "check_token_or_pool", "arguments": {"token": token, "chain": chain}}}
    req = urllib.request.Request(URL, json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "User-Agent": "my-bot/1"})
    reply = json.load(urllib.request.urlopen(req, timeout=60))
    if "error" in reply:
        raise RuntimeError(reply["error"]["message"])
    return json.loads(reply["result"]["content"][0]["text"])


def passes(token, chain="base"):
    """True only when a test sale went through and no red flag was found. Anything else, an error included, is a no."""
    try:
        answer = free_check(token, chain)
    except Exception:
        return False
    test = answer.get("trade_test") or {}
    return answer.get("decision") == "NO_MATERIAL_RED_FLAGS_DETECTED" and test.get("sell_ok") is True


if __name__ == "__main__":
    import sys
    print(json.dumps(free_check(*sys.argv[1:3]), indent=1))
