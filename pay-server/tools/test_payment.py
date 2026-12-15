#!/usr/bin/env python3
"""One-time x402 test payments from YOUR OWN wallet to the pay server (run on your PC, not on the NAS).

Why: the first settled payment lists each feed in the Coinbase Bazaar. Set PAY_SELF_WALLETS on the NAS to
this wallet first, so these payments count as own-wallet sales, not outside demand.

Setup (once):   py -3.12 -m pip install "x402[evm]" requests
Dry run:        py -3.12 test_payment.py            (no money moves)
Really pay:     py -3.12 test_payment.py --send     (one paid call per feed)
One feed only:  py -3.12 test_payment.py --send --only /v1/gas-pulse
With a query:   py -3.12 test_payment.py --send --only "/v1/cve-risk?cve=CVE-2021-44228"
Key: only from environment variable PAY_TEST_PRIVATE_KEY. Never paste it into chat or a file.
Uses the official x402 Python client, so the payment format matches what the facilitator expects.
"""
import argparse, os, sys, time
import requests
from eth_account import Account
from x402 import x402ClientSync
from x402.mechanisms.evm.exact import ExactEvmScheme
from x402.mechanisms.evm.signers import EthAccountSigner
from x402.http.clients.requests import x402_requests

BASE = "https://strawberryking.synology.me"

def feed_list():
    d = requests.get(BASE + "/v1/feeds", timeout=20).json()
    return [(e["path"], int(e["price_usdc_atomic"])) for e in d["endpoints"]]

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--send", action="store_true")
    ap.add_argument("--only", action="append", default=[], help="pay only this path (repeatable)")
    a = ap.parse_args()
    key = os.environ.get("PAY_TEST_PRIVATE_KEY", "")
    if not key:
        sys.exit("Set PAY_TEST_PRIVATE_KEY in this PowerShell window first (not in a file).")
    key = key.strip().strip('"').strip("'").replace(" ", "")
    if key.lower().startswith("0x"):
        key = key[2:]
    if len(key) != 64 or any(c not in "0123456789abcdefABCDEF" for c in key):
        sys.exit("That is not a private key: it must be 64 characters 0-9/a-f (optionally with 0x in front); you "
                 "entered {} characters. Not a wallet address (42 chars) and not a 12/24-word seed phrase. "
                 "In MetaMask: account menu > Account details > Show private key.".format(len(key)))
    acct = Account.from_key("0x" + key)
    print("paying wallet:", acct.address)
    feeds = feed_list()
    if a.only:
        # "--only /v1/cve-risk?cve=CVE-2021-44228" pays that path with its query (some feeds need one)
        want = {o.split("?", 1)[0]: o for o in a.only}
        feeds = [(want[f[0]], f[1]) for f in feeds if f[0] in want]
        if not feeds:
            sys.exit("none of %s is in /v1/feeds" % a.only)
    total = sum(p for _, p in feeds)
    if not a.send:
        for path, price in feeds:
            print("DRY %-22s %.3f USDC" % (path, price / 1e6))
        print("total one-round: %.3f USDC (no money moved; add --send to pay)" % (total / 1e6))
        return
    client = x402ClientSync()
    client.set_spend_controls({"max_amount_per_payment": "$2.50"})  # hard cap per payment
    client.register("eip155:*", ExactEvmScheme(EthAccountSigner(acct)))
    session = x402_requests(client)
    ok = 0
    for path, price in feeds:
        r = session.get(BASE + path, timeout=90)
        status = "PAID" if r.status_code == 200 else "FAIL"
        ok += r.status_code == 200
        print(status, path, r.status_code, "" if r.status_code == 200 else r.text[:200].replace("\n", " "))
        time.sleep(2)
    print("paid OK: %d of %d feeds" % (ok, len(feeds)))

if __name__ == "__main__":
    main()
