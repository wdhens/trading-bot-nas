#!/usr/bin/env python3
"""Dependency gate for CI: fail the build when a pinned package has a fix you should apply now.

Pays about $0.003 per package over x402 (USDC on Base). Checks npm (package-lock.json) or PyPI
(requirements.txt with name==version lines); other ecosystems: --pkg ecosystem:name:version.

    pip install "x402[evm,requests]"
    export X402_PRIVATE_KEY=0x...        # small hot wallet with a little USDC on Base
    python agent.py requirements.txt --max 20
    python agent.py --pkg npm:lodash:4.17.20

Exit code 1 when any package verdict is patch_now (or patch_soon with --strict), else 0.
"""
import argparse
import json
import os
import sys
import urllib.parse

BASE = os.getenv("DATA_DESK_URL", "https://strawberryking.synology.me")


def paid_get(path: str) -> dict:
    from eth_account import Account
    from x402 import x402ClientSync
    from x402.http.clients.requests import x402_requests
    from x402.mechanisms.evm.exact import ExactEvmScheme
    from x402.mechanisms.evm.signers import EthAccountSigner

    key = os.environ.get("X402_PRIVATE_KEY")
    if not key:
        raise RuntimeError("Set X402_PRIVATE_KEY (a small hot wallet with USDC on Base)")
    client = x402ClientSync()
    client.register("eip155:*", ExactEvmScheme(EthAccountSigner(Account.from_key(key))))
    r = x402_requests(client).get(BASE + path, timeout=30)
    r.raise_for_status()
    return r.json()["data"]


def read_pkgs(path: str) -> list[tuple[str, str, str]]:
    out = []
    if path.endswith("package-lock.json"):
        lock = json.load(open(path))
        for k, v in (lock.get("packages") or {}).items():
            if k.startswith("node_modules/") and v.get("version") and "node_modules/" not in k[13:]:
                out.append(("npm", k[13:], v["version"]))
    else:
        for line in open(path):
            line = line.split("#")[0].strip()
            if "==" in line:
                n, v = line.split("==", 1)
                out.append(("PyPI", n.split("[")[0].strip(), v.split(";")[0].strip()))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?")
    ap.add_argument("--pkg", action="append", default=[])
    ap.add_argument("--max", type=int, default=20, help="spend cap: at most this many paid checks")
    ap.add_argument("--strict", action="store_true")
    a = ap.parse_args()
    pkgs = [tuple(p.split(":", 2)) for p in a.pkg] + (read_pkgs(a.file) if a.file else [])
    if len(pkgs) > a.max:
        print("{} packages, checking the first {} (raise --max to check more)".format(len(pkgs), a.max))
        pkgs = pkgs[: a.max]
    bad = 0
    for eco, name, ver in pkgs:
        q = urllib.parse.urlencode({"ecosystem": eco, "name": name, "version": ver})
        d = paid_get("/v1/package-risk?" + q)
        v = d.get("verdict")
        fixed = ",".join(d.get("fixed_versions_seen") or [])
        print("{:<10} {}@{}  {}{}".format(v, name, ver, d.get("advisory_count"), " advisories, fixed in " + fixed if fixed else ""))
        if v == "patch_now" or (a.strict and v == "patch_soon"):
            bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
