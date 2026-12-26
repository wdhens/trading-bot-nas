#!/usr/bin/env python3
"""Keep the quick-try visit and vote counts (tags t2*, t3*, t4*, v1-v10 in /v1/stats src_hits) across server restarts.
Usage: try_counts.py FILE [STATS_URL]. FILE is JSON {"last","total","exclude","log"}. A counter that went DOWN since the
last read means the server restarted: the new value is added in full. "exclude" = our own test hits counted once at start,
subtracted in the report. Only humans [0] and bots [1] are kept: route /check for the tags in CHECK_TAGS, else /health."""
import json, os, sys, time, urllib.request
TAGS = ["t2o","t2s","t2a","t3o","t3s","t3a","t4o","t4s","t4a","t5o","t5s","t5a","t6o","t6s","t6a","t14o","t14s","t14a","t15o","t15s","t15a","t15r","t15w","e1"] + ["c-"+x for x in ("bright","overstappen","solarmag","mijnbatterij","homey","ha","radar","tweakers","eigenhuis","q","x","devto","linkedin")] + ["qgen","quse-fixed","quse-share","qcmp-bat","qcmp-pan","qcmp-wp","qcmp-iso","qs-bat","qs-pan","qs-wp","qs-iso","qs-res","qs-copy","qpay-y","qpay-n","e2"] + ["c-s-"+x for x in ("x","isde","bright","overstappen","solarmag","mijnbatterij","anwb","hier","buurkracht","energieloket","devto","bluesky","q","check","embed")] + ["c-q-"+x for x in ("isde","x","bright","overstappen","solarmag","mijnbatterij","ha","q")] + ["v%d" % i for i in range(1, 11)]
# links to the free token check: a = guides and packages, art/bnb = our two Hugging Face articles, brain = Brain Board
CHECK_TAGS = ["a", "art", "bnb", "brain"]
TAGS += CHECK_TAGS
path = sys.argv[1]
url = sys.argv[2] if len(sys.argv) > 2 else "https://strawberryking.synology.me/v1/stats"
with urllib.request.urlopen(url, timeout=30) as r:
    stats = json.load(r)
hits = stats.get("src_hits") or {}
now = {t: list((hits.get(t) or {}).get("/check" if t in CHECK_TAGS else "/health", [0, 0])) for t in TAGS}
try:
    data = json.load(open(path))
except FileNotFoundError:
    data = {"last": {}, "total": {t: [0, 0] for t in TAGS}, "exclude": {}, "log": []}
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
data["log"] = (data.get("log") or [])[-400:] + [{"at": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime()),
    "uptime_sec": stats.get("uptime_sec"), "net": {t: [data["total"][t][i] - (data["exclude"].get(t) or [0, 0])[i] for i in (0, 1)] for t in TAGS if any(data["total"][t])}}]
json.dump(data, open(path, "w"), indent=1, sort_keys=True)
print(json.dumps(data["log"][-1]))
