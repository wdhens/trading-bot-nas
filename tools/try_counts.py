#!/usr/bin/env python3
"""Keep every visit tag of /v1/stats src_hits (tries t*, votes v*, c-*, q*, e*) and its routes across server restarts.
Usage: try_counts.py FILE [STATS_URL]. FILE is JSON {"last","total","exclude","log"}. A counter that went DOWN since the
last read means the server restarted: the new value is added in full. "exclude" = our own test hits counted once at start,
subtracted in the report. Humans [0] and bots [1] are kept. Key = tag when its route is /check (CHECK_TAGS) or /health (all others), else tag|route. The log shows tags_in_memory: the server drops new tags above 40."""
import json, os, sys, time, urllib.request
# every tag and route found in src_hits is kept (key: tag for route /health, else tag|route), so late first hits are not missed
# links to the free token check: a = guides and packages, art/bnb = our two Hugging Face articles, brain = Brain Board
CHECK_TAGS = ["a", "art", "bnb", "brain"]
path = sys.argv[1]
url = sys.argv[2] if len(sys.argv) > 2 else "https://strawberryking.synology.me/v1/stats"
with urllib.request.urlopen(url, timeout=30) as r:
    stats = json.load(r)
hits = stats.get("src_hits") or {}
now = {(t if r == ("/check" if t in CHECK_TAGS else "/health") else t + "|" + r): list(v) for t, rows in hits.items() for r, v in rows.items()}
TAGS = sorted(set(now))
try:
    data = json.load(open(path))
except FileNotFoundError:
    data = {"last": {}, "total": {}, "exclude": {}, "log": []}
    # first read: everything counted so far is our own testing (24 Dec 2026), excluded
    data["exclude"] = {t: v for t, v in now.items() if any(v)}
# t6 (battery Space) went live 24 Dec 20:13 UTC; our own marked test hit t6o=1 is excluded
for _t, _v in {"t6o": [1, 0]}.items():
    data["exclude"].setdefault(_t, _v)
for t in TAGS:
    old = data["last"].get(t, [0, 0]); tot = data["total"].setdefault(t, [0, 0])
    for i in (0, 1):
        tot[i] += now[t][i] - old[i] if now[t][i] >= old[i] else now[t][i]
data["last"] = now
data["log"] = (data.get("log") or [])[-400:] + [{"tags_in_memory": len(hits), "at": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime()),
    "uptime_sec": stats.get("uptime_sec"), "net": {t: [data["total"].get(t, [0, 0])[i] - (data["exclude"].get(t) or [0, 0])[i] for i in (0, 1)] for t in TAGS if any(data["total"].get(t, [0, 0]))}}]
json.dump(data, open(path, "w"), indent=1, sort_keys=True)
print(json.dumps(data["log"][-1]))
