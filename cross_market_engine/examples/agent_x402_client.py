"""Minimal agent client for /v1/opportunity/cross-market (x402 v2, USDC on Base).

Step 1 (free): GET the route to read the price and schema from the 402 PAYMENT-REQUIRED header.
Step 2 (paid): sign the payment with any x402 v2 client and retry with the PAYMENT-SIGNATURE header.
This script does step 1 with the standard library, and step 2 only if you pass a ready signature
(this file never touches private keys):

    python3 agent_x402_client.py                      # show the 402 price and Bazaar input/output schema
    python3 agent_x402_client.py --signature <base64>  # paid call with a signature from your x402 wallet tool
"""
import base64
import json
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://strawberryking.synology.me"
QUERY = {"mode": "gpu_compute", "region": "NL", "power_kw": "0.45", "expected_revenue_per_hour_eur": "0.30",
         "workload_duration_hours": "10", "price_eur_per_mwh": "250", "price_basis": "all_in_retail"}


def call(signature=None):
    url = BASE + "/v1/opportunity/cross-market?" + urllib.parse.urlencode(QUERY)
    req = urllib.request.Request(url, headers={"User-Agent": "agent-x402-example/1.0"})
    if signature:
        req.add_header("PAYMENT-SIGNATURE", signature)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, dict(r.headers), json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), json.loads(e.read().decode() or "{}")


if __name__ == "__main__":
    sig = sys.argv[sys.argv.index("--signature") + 1] if "--signature" in sys.argv else None
    code, headers, body = call(sig)
    if code == 402:
        pr = json.loads(base64.b64decode(headers.get("PAYMENT-REQUIRED") or headers.get("Payment-Required")))
        acc = pr["accepts"][0]
        print("price: {} USDC atomic ({} USD) to {} on {}".format(acc["amount"], int(acc["amount"]) / 1e6,
                                                                 acc["payTo"], acc["network"]))
        print(json.dumps((pr.get("extensions") or {}).get("bazaar", {}), indent=1)[:3000])
    else:
        print(code, json.dumps(body, indent=1)[:4000])
