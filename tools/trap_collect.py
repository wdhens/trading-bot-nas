"""Collect tokens that outside tools call unsellable, for tools/chain_traps.py. Our own check is never asked here.

    python3 tools/trap_collect.py <chain> --seed 100 [--want 26] [--minutes 50]     (bnb, base, ethereum, arbitrum)

Random pairs of the chain's Uniswap-v2-style exchange with at least MIN_POOL_USD (default 250) of the native coin. A token is taken when
honeypot.is says honeypot (or a sale tax of 50% or more) and GoPlus does not say the opposite. honeypot.is does not cover Arbitrum: there the
label of GoPlus decides. Tokens of an earlier set (tools/traps/<chain>*.json) are skipped, so every run gives a fresh set.
"""
import argparse
import glob
import json
import os
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("MIN_POOL_USD", "250")
import chain_accuracy as acc  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def label(chain, token):
    """Who calls this token a trap, or None."""
    cid = acc.CHAIN_ID[chain]
    ours = cid in acc.HONEYPOT_IS
    if ours:
        h = acc.get("https://api.honeypot.is/v2/IsHoneypot?address=%s&chainID=%d" % (token, cid))
        if not (h.get("simulationSuccess") and h.get("honeypotResult")):
            return None
        if not h["honeypotResult"].get("isHoneypot") and ((h.get("simulationResult") or {}).get("sellTax") or 0) < 50:
            return None
    g = (acc.get("https://api.gopluslabs.io/api/v1/token_security/%d?contract_addresses=%s" % (cid, token)).get("result") or {}).get(token) or {}
    says = {"1": "honeypot", "0": "clean"}.get(g.get("is_honeypot"), "no answer")
    if says == "clean" or (not ours and says != "honeypot"):
        return None
    return ("honeypot.is: honeypot; " if ours else "") + "GoPlus: " + says


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("chain", choices=("bnb", "base", "ethereum", "arbitrum"))
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--want", type=int, default=26)
    ap.add_argument("--minutes", type=float, default=50)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    m, rnd, end = acc.server(), random.Random(a.seed), time.time() + 60 * a.minutes
    seen = {t["token"] for f in glob.glob(os.path.join(HERE, "traps", a.chain + "*.json")) for t in json.load(open(f))}
    found, tried, day = [], 0, time.strftime("%Y-%m-%d", time.gmtime())
    while time.time() < end and len(found) < a.want:
        try:
            batch = [t for t in acc.sample(m, a.chain, 60, rnd.randrange(10 ** 9)) if t not in seen]
        except Exception as e:  # noqa: BLE001
            print("sample:", str(e)[:100], flush=True)
            time.sleep(10)
            continue
        seen.update(batch)
        tried += len(batch)
        with ThreadPoolExecutor(3) as ex:
            found += [{"token": t, "source": s, "found": day} for t, s in zip(batch, ex.map(lambda t: label(a.chain, t), batch)) if s]
        with open(a.out, "w") as fh:
            json.dump(found, fh, indent=1)
        print(tried, "tokens looked up,", len(found), "labelled as traps", flush=True)


if __name__ == "__main__":
    main()
