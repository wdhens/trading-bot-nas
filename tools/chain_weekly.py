"""Weekly: is our token check still right on every chain, and which chain should come next? Standard library only.

    python3 tools/chain_weekly.py <data folder>

1. Runs tools/chain_accuracy.py for every chain in CHAINS and writes chain-status.json. The pay server reads that file (chain_tested())
   and opens or closes the paid report per chain. Rules, fixed on 2026-12-22:
     - an open chain closes when two samples in a row fail; a closed chain opens when two samples in a row pass
     - a chain also has to recognise its known traps (tools/chain_traps.py): failing closes it, and without a result it cannot open
     - only chains in START_OPEN can open again (BNB Chain is out since 24 Dec 2026). The trap set on disk was already used, so it can show that a check got worse, never
       that a repaired one is good: that takes a fresh set and a new release
     - a run without an answer (node down, nothing tested) changes nothing
2. Scores candidate chains and writes CHAINS.md. Every row holds: what trades there per day (DefiLlama), whether a free node simulates a sale,
   and whether buyers there can already pay us. A chain is worth adding from $25M a day; adding one is a row in SIM_CHAINS and SIM_RPCS.
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CHAINS = {"base": 150, "ethereum": 150, "arbitrum": 120, "bnb": 200, "polygon": 120, "optimism": 100, "solana": 160, "tron": 100, "ton": 100, "sui": 120}
START_OPEN = ()                       # Sui closed on 29 Dec 2026: its free public node is for testing only. BNB Chain closed on 24 Dec 2026 (fault in our test trade): opens again only by hand, after the repaired check passed
PAYABLE = {"Base", "Polygon", "Arbitrum", "Avalanche", "Solana"}      # chains we take USDC on
WORTH_USD_DAY = 25e6
# free public nodes to try: chain name at DefiLlama -> address of the node
CANDIDATES = {"Unichain": "https://unichain-rpc.publicnode.com",
              "Avalanche": "https://avalanche-c-chain-rpc.publicnode.com", "Monad": "https://rpc.monad.xyz", "Hyperliquid L1": "https://rpc.hyperliquid.xyz/evm",
              "Ink": "https://rpc-gel.inkonchain.com", "X Layer": "https://xlayerrpc.okx.com", "Sonic": "https://rpc.soniclabs.com", "Linea": "https://rpc.linea.build",
              "Plasma": "https://rpc.plasma.to", "Scroll": "https://rpc.scroll.io", "Mantle": "https://rpc.mantle.xyz", "Celo": "https://forno.celo.org"}
HAVE = {"Base", "Ethereum", "Arbitrum", "BSC", "Polygon", "OP Mainnet", "Solana", "Tron", "TON", "Sui", "Robinhood Chain"}


def fetch(url, body=None):
    req = urllib.request.Request(url, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json", "User-Agent": "chain-weekly/1.0"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read())


def run(chain, n, seed, folder):
    """True = passed, False = failed, None = no usable answer."""
    out = os.path.join(folder, "last-{}-{}.json".format(chain, seed % 2))
    if os.path.exists(out):
        os.remove(out)
    try:
        subprocess.run([sys.executable, os.path.join(HERE, "chain_accuracy.py"), chain, "--n", str(n), "--seed", str(seed), "--out", out], timeout=3000, check=False,
                       env=dict(os.environ, MIN_POOL_USD="300" if chain in ("sui", "polygon", "optimism") else "1000"))
        with open(out) as fh:
            res = json.load(fh)["result"]
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        return None, {"error": type(exc).__name__}
    if res["tested"] < 40:                               # too few answers to judge: never a reason to open or close a chain
        return None, res
    return bool(res["passed"]), res


def traps(chain, folder):
    """Do we still recognise the known traps? True, False, or None when there is no answer (too few of them left, or a node was down).
    Every chain needs this, Base, Ethereum and Arbitrum too."""
    if not os.path.exists(os.path.join(HERE, "traps", chain + ".json")):
        return False
    out = os.path.join(folder, "last-traps-{}.json".format(chain))
    if os.path.exists(out):
        os.remove(out)
    try:
        subprocess.run([sys.executable, os.path.join(HERE, "chain_traps.py"), chain, "--out", out], timeout=1800, check=False)
        with open(out) as fh:
            res = json.load(fh)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    if res["result"]["traps"] < 20 or sum(r["ours"] == "not_tested" for r in res["rows"]) > 0.2 * len(res["rows"]):
        return None
    return bool(res["result"]["passed"])


def decide(was_open, first, second):
    if first is None or second is None or first != second:
        return was_open
    return first


def can_simulate(url):
    try:
        w = "0x" + "12" * 20
        r = fetch(url, {"jsonrpc": "2.0", "id": 1, "method": "eth_simulateV1", "params": [{"blockStateCalls": [{"stateOverrides": {w: {"balance": hex(10 ** 20)}},
                  "calls": [{"from": w, "to": "0x" + "34" * 20, "value": "0x1"}]}], "validation": False}, "latest"]})
        return bool(r.get("result"))
    except Exception:  # noqa: BLE001
        return False


def scorecard():
    vol = {}
    for p in fetch("https://api.llama.fi/overview/dexs?excludeTotalDataChart=true&excludeTotalDataChartBreakdown=true").get("protocols") or []:
        for chain, by in (p.get("breakdown24h") or {}).items():
            vol[chain.lower()] = vol.get(chain.lower(), 0) + sum(v for v in by.values() if isinstance(v, (int, float)))
    alias = {"BSC": "bsc", "OP Mainnet": "optimism", "Hyperliquid L1": "hyperliquid", "Avalanche": "avax", "Robinhood Chain": "robinhood", "X Layer": "xlayer"}
    rows = []
    for name in sorted(HAVE | set(CANDIDATES)):
        usd = vol.get(alias.get(name, name.lower())) or vol.get(name.lower()) or 0
        sim = True if name in HAVE else can_simulate(CANDIDATES[name])
        rows.append({"chain": name, "traded_24h_usd": round(usd), "have": name in HAVE, "free_sale_simulation": sim, "can_pay_us": name in PAYABLE})
    return sorted(rows, key=lambda r: -r["traded_24h_usd"])


def main(folder):
    path = os.path.join(folder, "chain-status.json")
    try:
        with open(path) as fh:
            old = json.load(fh)["chains"]
    except (OSError, ValueError, KeyError):
        old = {}
    week, day, new = int(time.time() // 604800), time.strftime("%Y-%m-%d", time.gmtime()), {}
    for chain, n in CHAINS.items():
        was = bool((old.get(chain) or {}).get("paid_report", chain in START_OPEN))
        first, res = run(chain, n, 1000 + 2 * week, folder)
        second = first
        if first is not None and first != was:           # only a change needs a second, independent sample
            second, res = run(chain, n, 1001 + 2 * week, folder)
        now = decide(was, first, second)
        caught = traps(chain, folder)
        if caught is False or (not was and (caught is None or chain not in START_OPEN)):      # never open on "few false alarms" or a used set
            now = False
        new[chain] = {"paid_report": now, "checked": day, "runs": [first, second], "known_traps_caught": caught, "changed": day if now != was else (old.get(chain) or {}).get("changed"),
                      "sample": res.get("sample"), "tested": res.get("tested"), "checks": res.get("checks"), "error": res.get("error")}
        with open(path, "w") as fh:                      # after every chain, so that a stop loses nothing
            json.dump({"updated": day, "chains": dict(old, **new)}, fh, indent=1)
    lines = ["# Chains", "", "Updated {}.".format(day), "", "## Our check", "", "| Chain | Paid report | Sample | Failed checks |", "|---|---|---|---|"]
    for c, v in new.items():
        lines.append("| {} | {} | {} | {} |".format(c, "open" if v["paid_report"] else "closed", v["sample"], ", ".join(k for k, ok in (v["checks"] or {}).items() if not ok) or v["error"] or "none"))
    try:
        rows = scorecard()
        lines += ["", "## Which chain next", "", "| Chain | Traded in 24 h | We have it | Free node simulates a sale | Buyers can pay us there | |", "|---|---|---|---|---|---|"]
        for r in rows:
            todo = "ADD" if not r["have"] and r["free_sale_simulation"] and r["traded_24h_usd"] >= WORTH_USD_DAY else "needs another way to simulate" if (
                not r["have"] and r["traded_24h_usd"] >= WORTH_USD_DAY) else ""
            lines.append("| {} | ${:,.1f}M | {} | {} | {} | {} |".format(r["chain"], r["traded_24h_usd"] / 1e6, *("yes" if r[k] else "no" for k in ("have", "free_sale_simulation", "can_pay_us")), todo))
    except Exception as exc:  # noqa: BLE001
        lines += ["", "Scorecard failed: {}".format(type(exc).__name__)]
    with open(os.path.join(folder, "CHAINS.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main(sys.argv[1])
