#!/usr/bin/env python3
"""Daily refresh of the two public Hugging Face datasets (agentdatadesk/x402-feed-catalog and
agentdatadesk/agent-data-samples) from the live pay server. Needs HF_TOKEN in the environment.
Only feeds whose sources allow reuse with attribution are sampled (see hf/README.md)."""
import csv, io, json, os, sys, urllib.request, datetime
from huggingface_hub import HfApi, CommitOperationAdd

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "https://strawberryking.synology.me"
CATALOG_REPO = "agentdatadesk/x402-feed-catalog"
SAMPLES_REPO = "agentdatadesk/agent-data-samples"
SAMPLE_FEEDS = ["fx", "security-changes"]  # ECB, CISA KEV/EPSS/GHSA; "eu-energy" is paused until its source terms are confirmed
KEEP_DAYS = 30
# Since 2026-12-23 the catalogue is only published when the workflow is started by hand, because the feed list is being
# cleaned up after reading the terms of our data sources. Once the list is final, set this to True for daily copies.
DAILY_CATALOG = False
# Not published in the catalogue: feeds that use data of exchanges, CoinGecko or DefiLlama, directly or partly.
# Last two lines: feeds whose source terms are not confirmed yet, and token-track until its alerts are proven live.
NOT_LISTED = {"/v1/" + f for f in (
    "funding funding-arb funding-history crowding positioning liquidation-levels liquidations "
    "lighter-markets lighter-funding lighter-depth lighter-pool park-usd regime brief as-of ask "
    "verdict pool-verdict pool-check pool-track impermanent-loss aerodrome-pool "
    "signal global trending defi yields stablecoins dex-volume fees event-risk "
    "gas-pulse btc-network nl-today fear-greed eu-warnings ns-trains nl-energy nl-energy-cost eu-energy "
    "opportunity/cross-market battery-report payments token-track").split()}

def get(path, trial=False):
    req = urllib.request.Request(BASE + path, headers={"User-Agent": "hf-refresh/1", **({"X-Trial": "1"} if trial else {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()

def refresh_catalog(api, today):
    feeds = json.loads(get("/v1/feeds"))
    rows = [{"path": e["path"], "url": e["url"], "title": e["title"], "description": e["description"],
             "price_usd": e["price_usd"], "network": e["network"], "cache_ttl_sec": e.get("cache_ttl_sec"),
             "optional_params": json.dumps(e.get("optional_query_parameters") or e.get("query_parameters") or {}),
             "sources": "; ".join(e.get("card", {}).get("sources", []))} for e in feeds["endpoints"]
            if e["path"] not in NOT_LISTED]
    if len(rows) < 15:
        sys.exit(f"catalog suspiciously small ({len(rows)}), not uploading")
    jsonl = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows).encode()
    buf = io.StringIO(); w = csv.DictWriter(buf, fieldnames=rows[0].keys()); w.writeheader(); w.writerows(rows)
    api.create_commit(CATALOG_REPO, repo_type="dataset", commit_message=f"Catalog refresh {today} ({len(rows)} feeds)",
        operations=[CommitOperationAdd("README.md", open(os.path.join(HERE, "cards", "catalog.md"), "rb").read()), CommitOperationAdd("feeds.jsonl", jsonl), CommitOperationAdd("feeds.csv", buf.getvalue().encode())])
    print("catalog", len(rows), "feeds:", " ".join(r["path"] for r in rows))

def main():
    tok = os.environ.get("HF_TOKEN")
    if not tok:
        sys.exit("HF_TOKEN missing")
    api = HfApi(token=tok)
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    if DAILY_CATALOG or os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        refresh_catalog(api, today)
    else:
        print("the daily catalog copy is paused")

    ops = [CommitOperationAdd("README.md", open(os.path.join(HERE, "cards", "samples.md"), "rb").read())]
    for f in SAMPLE_FEEDS:
        body = get(f"/v1/{f}", trial=True)
        d = json.loads(body)
        if "data" not in d:
            print("skip", f, "no data"); continue
        ops.append(CommitOperationAdd(f"snapshots/{f}_{today}.json", body))
    # drop snapshots older than KEEP_DAYS to keep the repo small, and those of feeds we no longer sample
    from huggingface_hub import CommitOperationDelete
    cutoff = (datetime.date.fromisoformat(today) - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    for p in api.list_repo_files(SAMPLES_REPO, repo_type="dataset"):
        if p.startswith("snapshots/") and (p[-15:-5] < cutoff or p[10:-16] not in SAMPLE_FEEDS):
            ops.append(CommitOperationDelete(p))
            print("delete", p)
    if ops:
        api.create_commit(SAMPLES_REPO, repo_type="dataset", commit_message=f"Snapshots {today}", operations=ops)
    print("ok", today, len(ops), "sample ops")

if __name__ == "__main__":
    main()
