#!/usr/bin/env python3
"""Daily desk report: one set of facts for X, the newsletter, HF samples and the landing page.

Reads the public /v1/stats (stdlib only) and writes a markdown report with:
  * the ORGANIC split of outside paid calls (known verifier wallets listed apart; new busy wallets are flagged \"check\", never hidden),
  * calls per channel from src_hits (humans/bots) once the pay server serves it (3.100.1+),
  * free page visits, and a short draft line per channel using ONLY organic numbers.
Usage: desk_report.py [--base URL] [--out FILE] [--stats FILE]   (--stats reads a saved stats JSON, for tests)
"""
import argparse
import json
import sys
import urllib.request

BASE = "https://strawberryking.synology.me"


# Wallets that are not demand, short form as shown in /v1/stats. Keep in step with TESTER_SHORT / OWN_AGENT_SHORT in the
# pay server. Test: the wallet's USDC transfers on the Base blockchain go to 50+ different sellers. Count them there, not on
# x402scan: its terms forbid collecting its pages (ops/SOURCE_TERMS.md).
# A NEW wallet is never assumed to be a tester: with >= CHECK_MIN calls it is listed as "check".
KNOWN_VERIFIERS = {"0xeda6...d776", "0x171d...0fca", "0x20bb...ba1e", "0xa1d1...1978", "0xfd42...e82e", "0x6c57...40f3",
                   "0xc9c7...1670", "0x7722...5e4a", "0x3ed9...430e", "0x5b7a...7a3f", "0x6585...f704", "0x54e1...f4e0", "0xf2c9...0f4b", "0x82ce...6f86"}
OWN_WALLETS = {"0xef15...266b"}
CHECK_MIN = 3


def organic_split(ext: dict, known=KNOWN_VERIFIERS, check_min: int = CHECK_MIN) -> dict:
    wallets = {w: n for w, n in (ext.get("wallets_short") or {}).items() if w not in OWN_WALLETS}
    ver = {w: n for w, n in wallets.items() if w in known}
    org = {w: n for w, n in wallets.items() if w not in known}
    check = {w: n for w, n in org.items() if n >= check_min}
    return {"total_calls": sum(wallets.values()), "verifier_calls": sum(ver.values()), "verifier_wallets": len(ver),
            "organic_calls": sum(org.values()), "organic_wallets": len(org),
            "organic_repeat_wallets": sum(1 for n in org.values() if n >= 2), "check": check}


def version_at_least(v, need=(3, 101, 0)) -> bool:
    try:
        return tuple(int(x) for x in str(v).split(".")[:3]) >= need
    except ValueError:
        return False


def server_split(ext: dict):
    """3.101.0+: /v1/stats external.organic is the server's own classification (single source). None on older servers."""
    o = (ext or {}).get("organic")
    if not isinstance(o, dict) or "sales" not in o:
        return None
    wallets = o.get("wallets_short") or {}
    ver = o.get("verification_sales", 0)
    return {"total_calls": o["sales"] + ver, "verifier_calls": ver, "verifier_wallets": o.get("sweep_wallets", 0),
            "organic_calls": o["sales"], "organic_wallets": o.get("paying_wallets", 0),
            "organic_repeat_wallets": o.get("repeat_wallets", 0), "regular": o.get("regular_buyers", 0),
            "check": {w: n for w, n in wallets.items() if n >= CHECK_MIN}, "from_server": True}


def build(stats: dict, today: str) -> str:
    ext = stats.get("external") or {}
    # Older servers classify with an outdated tester list (they showed 13 calls from 8 wallets), so only trust the server's
    # split from 3.101.0; before that use the local list, which is kept in step with the server.
    sp = (server_split(ext) if version_at_least(stats.get("version")) else None) or organic_split(ext)
    out = ["# Desk report " + today, "",
           "Pay server %s. Source: public /v1/stats. %s" % (stats.get("version"), "Split = the server's own classification (external.organic)." if sp.get("from_server") else "Split = local KNOWN_VERIFIERS fallback (server older than 3.101.0)."), "",
           "## Real use (organic)",
           "- Outside paid calls: %d, of which %d from %d verifier wallets." % (sp["total_calls"], sp["verifier_calls"], sp["verifier_wallets"]),
           "- Organic: %d calls from %d wallets (%d came back at least once)." % (sp["organic_calls"], sp["organic_wallets"], sp["organic_repeat_wallets"])]
    if sp.get("from_server"):
        out.append("- Regular buyers (paid on several different days): %d" % sp["regular"])
    out += ["- Possible repeat buyer, check: %s (%d calls)" % (w, n) for w, n in sorted(sp["check"].items(), key=lambda kv: -kv[1])]
    out.append("")
    src = stats.get("src_hits") or {}
    out.append("## Channels (?src= visits, humans / bots)")
    if src:
        for tag, rows in sorted(src.items(), key=lambda kv: -sum(v[0] for v in kv[1].values())):
            h = sum(v[0] for v in rows.values()); b = sum(v[1] for v in rows.values())
            out.append("- %s: %d / %d  (%s)" % (tag, h, b, ", ".join("%s %d" % (r, v[0]) for r, v in sorted(rows.items(), key=lambda kv: -kv[1][0])[:3])))
    else:
        out.append("- none yet (src_hits appears after the NAS runs 3.100.1 and tagged links get visits)")
    out += ["", "## Free pages (human visits since server start)"]
    fp = stats.get("free_page_hits") or {}
    out += ["- %s: %d" % kv for kv in sorted(fp.items())] or ["- none yet"]
    out += ["", "## Draft lines (organic numbers only; edit before posting)",
            "- X: \"Desk log %s: %d real calls from %d wallets; %d more calls were other services verifying us. Questions welcome.\"" % (
                today, sp["organic_calls"], sp["organic_wallets"], sp["verifier_calls"]),
            "- Newsletter block: same three numbers plus the best channel above.", ""]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--out")
    ap.add_argument("--stats")
    ap.add_argument("--today", default=None)
    a = ap.parse_args()
    if a.stats:
        stats = json.load(open(a.stats))
    else:
        with urllib.request.urlopen(a.base.rstrip("/") + "/v1/stats", timeout=30) as r:
            stats = json.load(r)
    import datetime
    text = build(stats, a.today or datetime.date.today().isoformat())
    if a.out:
        open(a.out, "w").write(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
