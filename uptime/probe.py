#!/usr/bin/env python3
"""Outside uptime probe for the pay server. Stdlib only.
usage: probe.py BASE_URL DATA_DIR
Probes /health and every unparameterised path in /openapi.json (unpaid GET: 402/200/4xx = up, 5xx/timeout = down).
Appends one line to DATA_DIR/log.jsonl, trims to 90 days, writes DATA_DIR/status.json and STATUS.md (30-day uptime)."""
import json, sys, time, os, ssl, socket, urllib.request, urllib.error
from urllib.parse import urlparse
from concurrent.futures import ThreadPoolExecutor
base, data = sys.argv[1].rstrip("/"), sys.argv[2]
os.makedirs(data, exist_ok=True)

def get(path, timeout=15):
    t = time.time()
    try:
        r = urllib.request.urlopen(urllib.request.Request(base + path, headers={"User-Agent": "uptime-probe"}), timeout=timeout)
        return r.status, time.time() - t, r.read(2_000_000)
    except urllib.error.HTTPError as e:
        return e.code, time.time() - t, b""
    except Exception:
        return 0, time.time() - t, b""

def probe(path):
    for i in range(2):  # one retry to ignore single packet loss
        s, dt, _ = get(path)
        if 0 < s < 500:
            return path, True, dt
        time.sleep(3)
    return path, False, dt

s, _, body = get("/openapi.json")
try:
    paths = [p for p in json.loads(body)["paths"] if "{" not in p]
except Exception:
    paths = []
targets = ["/health"] + paths
with ThreadPoolExecutor(8) as ex:
    res = list(ex.map(probe, targets))
now = int(time.time())
down = [p for p, ok, _ in res if not ok]
lat = sorted(dt for _, ok, dt in res if ok)
def cert_days():
    """Days until the TLS certificate of the site expires (None if it cannot be read)."""
    try:
        h = urlparse(base).hostname
        with socket.create_connection((h, 443), timeout=10) as sk, ssl.create_default_context().wrap_socket(sk, server_hostname=h) as t:
            return int((ssl.cert_time_to_seconds(t.getpeercert()["notAfter"]) - time.time()) // 86400)
    except Exception:
        return None

def nas_side():
    """The NAS's own watchdog uptime (share of 5-minute checks answered, missed checks count as down)."""
    try:
        s, _, b = get("/status")
        return json.loads(b).get("uptime_pct", {}).get("30d") if s == 200 else None
    except Exception:
        return None

line = {"t": now, "n": len(res), "down": down, "p50": round(lat[len(lat) // 2], 2) if lat else None,
        "cert_days": cert_days(), "nas_30d": nas_side()}
logf = os.path.join(data, "log.jsonl")
rows = []
if os.path.exists(logf):
    rows = [json.loads(l) for l in open(logf) if l.strip()]
rows.append(line)
rows = [r for r in rows if r["t"] > now - 90 * 86400]
open(logf, "w").write("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))

def stats(days):
    w = [r for r in rows if r["t"] > now - days * 86400]
    if not w: return None
    site = sum(1 for r in w if "/health" not in r["down"])
    feeds = {}
    for r in w:
        for p in r["down"]: feeds[p] = feeds.get(p, 0) + 1
    return {"runs": len(w), "site_uptime_pct": round(100 * site / len(w), 2),
            "all_feeds_up_pct": round(100 * sum(1 for r in w if not r["down"]) / len(w), 2),
            "worst_feeds": sorted(((p, round(100 * (1 - c / len(w)), 2)) for p, c in feeds.items()), key=lambda x: x[1])[:10]}
st = {"updated": now, "base": base, "last": line, "d1": stats(1), "d7": stats(7), "d30": stats(30),
      "cert_days": line["cert_days"], "nas_watchdog_30d_pct": line["nas_30d"]}
json.dump(st, open(os.path.join(data, "status.json"), "w"), indent=1)
md = ["# Pay server status (outside check)", "", f"Checked from GitHub Actions, about every 5-10 min. Last run: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(now))}. Down now: {', '.join(down) or 'nothing'}.", "",
      f"TLS certificate valid for {line['cert_days']} more days. NAS watchdog 30-day uptime (its own 5-minute checks): {line['nas_30d']}%.", "",
      "| Window | Runs | Site up | All feeds up |", "|---|---|---|---|"]
for k, l in (("d1", "24 h"), ("d7", "7 d"), ("d30", "30 d")):
    x = st[k]
    if x: md.append(f"| {l} | {x['runs']} | {x['site_uptime_pct']}% | {x['all_feeds_up_pct']}% |")
if st["d30"] and st["d30"]["worst_feeds"]:
    md += ["", "Worst feeds (30 d):"] + [f"- {p}: {u}%" for p, u in st["d30"]["worst_feeds"]]
open(os.path.join(data, "STATUS.md"), "w").write("\n".join(md) + "\n")
print(json.dumps(line))
sys.exit(0)
