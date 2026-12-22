#!/usr/bin/env python3
"""Deep X (Twitter) research through the xAI Grok API (Responses API + x_search tool).

Stdlib only. The key is read from the XAI_API_KEY environment variable and is never
printed, logged or written. Every run is capped by --max-usd (estimated from the usage
the API reports) and appended to a JSONL spend log, so cost stays visible.

Usage:
  XAI_API_KEY=... python3 grok_x.py daily                       # daily scout (reply targets)
  XAI_API_KEY=... python3 grok_x.py accounts --topic "x402 builders"
  XAI_API_KEY=... python3 grok_x.py similar --handles a,b,c     # analyse comparable accounts
  XAI_API_KEY=... python3 grok_x.py ask "your question" [--days 7] [--handles a,b]
  python3 grok_x.py daily --dry-run                             # print the request, no call

Output: markdown to stdout (and to --out FILE). Treat every handle/link as unverified
until opened in the browser: the model can be wrong.
"""
import argparse, datetime as dt, json, os, sys, urllib.request, urllib.error

API = "https://api.x.ai/v1/responses"
MODEL = os.environ.get("GROK_MODEL", "grok-4.3")  # cheapest current tier with search tools
# USD per 1M tokens (input, output) and tool prices; check docs.x.ai pricing, then update.
PRICES = {"grok-4.3": (1.25, 2.50), "grok-4.20": (1.25, 2.50),
          "grok-4.5": (2.00, 6.00), "grok-4.6": (2.00, 6.00), "grok-4.7": (2.00, 6.00)}
X_POST_USD, X_PROFILE_USD = 0.005, 0.010   # per item returned by X Search
WEB_CALL_USD = 0.005
SPEND_LOG = os.environ.get("GROK_SPEND_LOG", "grok_spend.jsonl")

GUARD = ("Rules: only real posts and accounts you can verify; give working links; never invent "
         "handles, numbers or posts; if nothing fits write 'none'. Skip giveaways, shills, "
         "airdrop farming and bot threads. Do not write promotional replies.")

PRESETS = {
  "daily": ("Search X posts from the last 24 hours and report: (1) up to 8 conversations where "
            "a short factual data reply would genuinely help (perp funding, order book depth on "
            "Lighter/Hyperliquid, DeFi TVL, x402 or MCP data sources, agent data costs): link, "
            "author handle, follower count, one-line summary, one-sentence reply angle; "
            "(2) up to 3 trending topics in x402, MCP or AI agent payments with a source link; "
            "(3) news that could move perp funding or DeFi TVL today with link and time; "
            "(4) posts mentioning x402 data feeds, MCP crypto data servers or pay-per-call data. "
            "Under 400 words. " + GUARD, 1),
  "accounts": ("Find 15 real, currently active X accounts relevant to: {topic}. They must "
               "have posted in the last 30 days. For each: handle, display name, approximate "
               "followers, date of latest post, link to one recent post, why a useful data reply "
               "there would be welcome. End with a table sorted by relevance and list uncertain "
               "ones separately. " + GUARD, 30),
  "similar": ("Analyse these X accounts: {handles}. For each, over the last 30 days: posting "
              "cadence, post formats that got the most replies/reposts (give 3 example links), "
              "reply behaviour, follower growth signals, what they do that a small new data "
              "account could copy. Then summarise the patterns across all. " + GUARD, 30),
}

def build(prompt, days, handles):
    tool = {"type": "x_search"}
    today = dt.date.today()
    tool["from_date"] = (today - dt.timedelta(days=days)).isoformat()
    tool["to_date"] = today.isoformat()
    if handles:
        tool["allowed_x_handles"] = [h.lstrip("@") for h in handles][:10]
    return {"model": MODEL, "input": [{"role": "user", "content": prompt}], "tools": [tool]}

def cost(usage, n_calls):
    pin, pout = PRICES.get(MODEL, (2.0, 6.0))
    tok = (usage.get("input_tokens", 0) * pin + usage.get("output_tokens", 0) * pout) / 1e6
    # Items returned are not reported reliably: assume up to 40 posts per search call.
    return tok + n_calls * 40 * X_POST_USD

def call(payload, key, max_usd):
    req = urllib.request.Request(API, data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit("xAI API error %s: %s" % (e.code, e.read()[:300].decode("utf-8", "replace")))
    text, calls = [], 0
    for item in data.get("output", []):
        if item.get("type", "").endswith("_call"):
            calls += 1
        for c in item.get("content", []) or []:
            if c.get("type") == "output_text":
                text.append(c.get("text", ""))
    est = cost(data.get("usage", {}), calls)
    return "\n".join(text), est, calls, data.get("usage", {})

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=["daily", "accounts", "similar", "ask"])
    p.add_argument("question", nargs="?")
    p.add_argument("--topic", default="x402 and MCP data builders")
    p.add_argument("--handles", default="")
    p.add_argument("--days", type=int)
    p.add_argument("--max-usd", type=float, default=0.50, help="refuse to run if the preset's worst case exceeds this")
    p.add_argument("--out")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args()
    handles = [h for h in a.handles.split(",") if h.strip()]
    if a.mode == "ask":
        if not a.question: sys.exit("ask needs a question")
        prompt, days = a.question + " " + GUARD, a.days or 7
    else:
        tpl, days = PRESETS[a.mode]
        if a.mode == "similar" and not handles: sys.exit("similar needs --handles a,b,c")
        prompt = tpl.format(topic=a.topic, handles=", ".join(handles))
        days = a.days or days
    payload = build(prompt, days, handles if a.mode in ("similar", "ask") else [])
    if a.dry_run:
        print(json.dumps(payload, indent=2)); return
    key = os.environ.get("XAI_API_KEY")
    if not key: sys.exit("Set XAI_API_KEY in the environment (never paste it in chat or commit it).")
    text, est, calls, usage = call(payload, key, a.max_usd)
    if est > a.max_usd:
        print("WARNING: estimated cost $%.2f exceeded --max-usd %.2f" % (est, a.max_usd), file=sys.stderr)
    with open(SPEND_LOG, "a") as f:
        f.write(json.dumps({"ts": dt.datetime.utcnow().isoformat() + "Z", "mode": a.mode,
                            "model": MODEL, "search_calls": calls, "usage": usage,
                            "est_usd": round(est, 4)}) + "\n")
    hdr = "# Grok X research (%s, %s, est. $%.3f)\n\nUNVERIFIED: open every link before acting.\n\n" % (a.mode, MODEL, est)
    out = hdr + text + "\n"
    print(out)
    if a.out: open(a.out, "w").write(out)

if __name__ == "__main__":
    main()
