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
SAMPLE_FEEDS = ["eu-energy", "fx", "security-changes"]  # Energy-Charts CC BY, ECB, CISA KEV/EPSS/GHSA
KEEP_DAYS = 30
# Off since 2026-12-23: the feed list is being cleaned up after reading the terms of our data sources.
# Set to True once the list is final; the next daily run then replaces the old catalogue.
REFRESH_CATALOG = False

def get(path, trial=False):
    req = urllib.request.Request(BASE + path, headers={"User-Agent": "hf-refresh/1", **({"X-Trial": "1"} if trial else {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()

def refresh_catalog(api, today):
    feeds = json.loads(get("/v1/feeds"))
    rows = [{"path": e["path"], "url": e["url"], "title": e["title"], "description": e["description"],
             "price_usd": e["price_usd"], "network": e["network"], "cache_ttl_sec": e.get("cache_ttl_sec"),
             "optional_params": json.dumps(e.get("optional_query_parameters") or e.get("query_parameters") or {}),
             "sources": "; ".join(e.get("card", {}).get("sources", []))} for e in feeds["endpoints"]]
    if len(rows) < 30:
        sys.exit(f"catalog suspiciously small ({len(rows)}), not uploading")
    jsonl = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows).encode()
    buf = io.StringIO(); w = csv.DictWriter(buf, fieldnames=rows[0].keys()); w.writeheader(); w.writerows(rows)
    api.create_commit(CATALOG_REPO, repo_type="dataset", commit_message=f"Catalog refresh {today} ({len(rows)} feeds)",
        operations=[CommitOperationAdd("README.md", open(os.path.join(HERE, "cards", "catalog.md"), "rb").read()), CommitOperationAdd("feeds.jsonl", jsonl), CommitOperationAdd("feeds.csv", buf.getvalue().encode())])
    print("catalog", len(rows), "feeds")

def main():
    tok = os.environ.get("HF_TOKEN")
    if not tok:
        sys.exit("HF_TOKEN missing")
    api = HfApi(token=tok)
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    if REFRESH_CATALOG:
        refresh_catalog(api, today)
    else:
        print("catalog refresh is paused")

    ops = [CommitOperationAdd("README.md", open(os.path.join(HERE, "cards", "samples.md"), "rb").read())]
    for f in SAMPLE_FEEDS:
        body = get(f"/v1/{f}", trial=True)
        d = json.loads(body)
        if "data" not in d:
            print("skip", f, "no data"); continue
        ops.append(CommitOperationAdd(f"snapshots/{f}_{today}.json", body))
    # drop snapshots older than KEEP_DAYS to keep the repo small
    from huggingface_hub import CommitOperationDelete
    cutoff = (datetime.date.fromisoformat(today) - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    for p in api.list_repo_files(SAMPLES_REPO, repo_type="dataset"):
        if p.startswith("snapshots/") and p[-15:-5] < cutoff:
            ops.append(CommitOperationDelete(p))
    if ops:
        api.create_commit(SAMPLES_REPO, repo_type="dataset", commit_message=f"Snapshots {today}", operations=ops)
    print("ok", today, len(ops), "sample ops")

if __name__ == "__main__":
    main()
