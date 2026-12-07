#!/usr/bin/env python3
"""Edge ledger: signed, hash-chained point-in-time snapshots and pre-registered forecasts. Stdlib only.

Why: (1) 'what did source X say at time T' cannot be backfilled by late entrants, (2) forecasts signed BEFORE the
outcome give an auditable track record. Nothing here moves money or opens accounts; it only reads free public
sources whose licences allow commercial reuse (listed in SOURCES) and writes to the NAS share.

  python3 ledger.py snapshot   # daily: archive the sources, append signed entries
  python3 ledger.py forecast   # daily after 14:00 Amsterdam: sign baseline NL power price forecasts for D+1, D+2
  python3 ledger.py score      # daily: score forecasts whose day has passed
  python3 ledger.py verify     # check hash chain and every signature
"""
import gzip, hashlib, json, os, sys, time, urllib.request
from datetime import date, datetime, timedelta, timezone

DIR = os.environ.get("EDGE_LEDGER_DIR", "/mnt/project-files/edge-ledger")


def _last_sunday(y, m):
    d = date(y, m + 1, 1) - timedelta(1) if m < 12 else date(y, 12, 31)
    return d - timedelta((d.weekday() + 1) % 7)


def ams(ts=None):
    """Amsterdam local time (EU rule: CEST from last Sunday of March to last Sunday of October, 01:00 UTC).
    No zoneinfo: DSM's python3 is 3.8 and may lack tz data."""
    u = datetime.fromtimestamp(time.time() if ts is None else ts, timezone.utc)
    start = datetime(u.year, 3, _last_sunday(u.year, 3).day, 1, tzinfo=timezone.utc)
    end = datetime(u.year, 10, _last_sunday(u.year, 10).day, 1, tzinfo=timezone.utc)
    return (u + timedelta(hours=2 if start <= u < end else 1)).replace(tzinfo=None)
SOURCES = [  # name, url, licence (all commercial-reuse OK; attribution kept in the entry)
    ("ecb-fx", "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml", "ECB reuse policy, attribution"),
    ("cisa-kev", "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json", "US gov, public domain"),
    ("energy-charts-nl-price", "https://api.energy-charts.info/price?bzn=NL&start={d-1}&end={d+2}", "CC BY 4.0 Bundesnetzagentur | SMARD.de via energy-charts.info"),
]

# ---- Ed25519 (RFC 8032), uses `cryptography` if present, else pure Python ----
_P = 2**255 - 19; _L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)
def _add(a, b):
    A = (a[1]-a[0])*(b[1]-b[0]) % _P; B = (a[1]+a[0])*(b[1]+b[0]) % _P
    C = 2*a[3]*b[3]*_D % _P; D = 2*a[2]*b[2] % _P
    E, F, G, H = B-A, D-C, D+C, B+A
    return (E*F % _P, G*H % _P, F*G % _P, E*H % _P)
def _mul(s, p):
    q = (0, 1, 1, 0)
    while s:
        if s & 1: q = _add(q, p)
        p = _add(p, p); s >>= 1
    return q
def _xrec(y):
    x2 = (y*y-1) * pow(_D*y*y+1, _P-2, _P) % _P
    x = pow(x2, (_P+3)//8, _P)
    if (x*x - x2) % _P: x = x*_I % _P
    return x if x % 2 == 0 else _P - x
_By = 4 * pow(5, _P-2, _P) % _P; _Bx = _xrec(_By); _B = (_Bx, _By, 1, _Bx*_By % _P)
def _enc(p):
    zi = pow(p[2], _P-2, _P); x, y = p[0]*zi % _P, p[1]*zi % _P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")
def _dec(s):
    y = int.from_bytes(s, "little") & ((1 << 255) - 1); x = _xrec(y)
    if (x & 1) != (s[31] >> 7): x = _P - x
    return (x, y, 1, x*y % _P)
def _hint(m): return int.from_bytes(hashlib.sha512(m).digest(), "little")
def pub_of(seed):
    h = hashlib.sha512(seed).digest(); a = (int.from_bytes(h[:32], "little") & ((1 << 254) - 8)) | (1 << 254)
    return _enc(_mul(a, _B))
def sign(seed, msg):
    h = hashlib.sha512(seed).digest(); a = (int.from_bytes(h[:32], "little") & ((1 << 254) - 8)) | (1 << 254)
    A = _enc(_mul(a, _B)); r = _hint(h[32:] + msg) % _L; R = _enc(_mul(r, _B))
    return R + ((r + _hint(R + A + msg) * a) % _L).to_bytes(32, "little")
def verify(pub, msg, sig):
    try:
        R = _dec(sig[:32]); A = _dec(pub); S = int.from_bytes(sig[32:], "little")
        k = _hint(sig[:32] + pub + msg) % _L
        lhs = _mul(S, _B); rhs = _add(R, _mul(k, A))
        return _enc(lhs) == _enc(rhs)
    except Exception:
        return False

# ---- storage ----
def _p(*a): return os.path.join(DIR, *a)
def seed():
    os.makedirs(DIR, exist_ok=True)
    f = _p("key.seed")
    if not os.path.exists(f):
        with open(f, "w") as fh: fh.write(os.urandom(32).hex())
        os.chmod(f, 0o600)
        with open(_p("PUBKEY.txt"), "w") as fh: fh.write(pub_of(bytes.fromhex(open(f).read().strip())).hex() + "\n")
    return bytes.fromhex(open(f).read().strip())
def canon(o): return json.dumps(o, sort_keys=True, separators=(",", ":")).encode()
def entries():
    f = _p("chain.jsonl")
    return [json.loads(l) for l in open(f)] if os.path.exists(f) else []
def append(body):
    sd = seed(); es = entries()
    e = dict(body, v=1, t=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
             n=len(es), prev=es[-1]["h"] if es else "0" * 64)
    e["h"] = hashlib.sha256(canon(e)).hexdigest()
    e["sig"] = sign(sd, e["h"].encode()).hex()
    with open(_p("chain.jsonl"), "a") as fh: fh.write(json.dumps(e, sort_keys=True) + "\n")
    return e
def http_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "edge-ledger/0.1"})
    with urllib.request.urlopen(req, timeout=30) as r: return r.read()

# ---- commands ----
def cmd_snapshot():
    today = date.today(); n = 0
    for name, url, lic in SOURCES:
        u = url.replace("{d-1}", str(today - timedelta(1))).replace("{d+2}", str(today + timedelta(2)))
        try: body = http_get(u)
        except Exception as ex: print("FAIL", name, ex); continue
        h = hashlib.sha256(body).hexdigest(); os.makedirs(_p("blobs"), exist_ok=True)
        bf = _p("blobs", h + ".gz")
        if not os.path.exists(bf):
            with gzip.open(bf, "wb") as fh: fh.write(body)
        append({"type": "snapshot", "source": name, "url": u, "licence": lic, "sha256": h, "bytes": len(body)})
        n += 1; print("ok", name, h[:12], len(body))
    return n

def hourly_prices(days_back=14):
    """{(date, hour): EUR/MWh} Amsterdam local, from Energy-Charts (15-min or hourly averaged to hours)."""
    today = date.today()
    raw = json.loads(http_get("https://api.energy-charts.info/price?bzn=NL&start=%s&end=%s" % (today - timedelta(days_back), today + timedelta(2))))
    acc = {}
    for ts, pr in zip(raw["unix_seconds"], raw["price"]):
        if pr is None: continue
        d = ams(ts); acc.setdefault((d.date(), d.hour), []).append(pr)
    return {k: sum(v) / len(v) for k, v in acc.items()}

def baseline(prices, target):
    """B3 from the pre-registration: hourly average of the last 7 fully known days before `target`-1... known at 14:00 D."""
    known = sorted({d for d, _ in prices if len([1 for (dd, h) in prices if dd == d]) >= 24})
    last7 = known[-7:]
    return [round(sum(prices[(d, h)] for d in last7) / len(last7), 2) for h in range(24)], [str(d) for d in last7]

def cmd_forecast():
    prices = hourly_prices(); today = ams().date()
    done = {(e["target"]) for e in entries() if e.get("type") == "forecast" and e.get("made_for_day") == str(today)}
    for off in (1, 2):
        tgt = str(today + timedelta(off))
        if tgt in done: print("already", tgt); continue
        if any(d == today + timedelta(off) for d, _ in prices) and sum(1 for d, _ in prices if d == today + timedelta(off)) >= 24 and off == 1:
            print("D+1 already published by the market, forecast would be look-ahead; skipping", tgt); continue
        vals, based_on = baseline(prices, tgt)
        e = append({"type": "forecast", "feed": "nl-day-ahead-eur-mwh", "method": "B3 mean of last 7 known days per hour (baseline, no model claim)",
                    "made_for_day": str(today), "target": tgt, "values": vals, "based_on": based_on,
                    "licence": "CC BY 4.0 Bundesnetzagentur | SMARD.de via energy-charts.info"})
        print("forecast", tgt, e["h"][:12])

def cmd_score():
    es = entries(); scored = {e["forecast_h"] for e in es if e.get("type") == "score"}
    todo = [e for e in es if e.get("type") == "forecast" and e["h"] not in scored and e["target"] < str(date.today())]
    if not todo: print("nothing to score"); return
    prices = hourly_prices(21)
    for f in todo:
        d = date.fromisoformat(f["target"])
        if sum(1 for k in prices if k[0] == d) < 24: continue
        act = [prices[(d, h)] for h in range(24)]
        mae = sum(abs(a - b) for a, b in zip(act, f["values"])) / 24
        top = lambda xs: set(sorted(range(24), key=lambda i: xs[i])[:3])
        append({"type": "score", "forecast_h": f["h"], "target": f["target"], "mae": round(mae, 3),
                "top3_overlap": len(top(act) & top(f["values"])), "actual": [round(x, 2) for x in act]})
        print("scored", f["target"], round(mae, 2))

def cmd_verify():
    seed(); pub = bytes.fromhex(open(_p("PUBKEY.txt")).read().strip()); prev = "0" * 64; ok = True
    for i, e in enumerate(entries()):
        body = {k: v for k, v in e.items() if k not in ("h", "sig")}
        good = (e["prev"] == prev and e["n"] == i and hashlib.sha256(canon(body)).hexdigest() == e["h"]
                and verify(pub, e["h"].encode(), bytes.fromhex(e["sig"])))
        if not good: print("BAD entry", i); ok = False
        prev = e["h"]
    print("chain ok" if ok else "chain BROKEN", len(entries()), "entries"); return ok

if __name__ == "__main__":
    c = sys.argv[1] if len(sys.argv) > 1 else ""
    {"snapshot": cmd_snapshot, "forecast": cmd_forecast, "score": cmd_score, "verify": cmd_verify}.get(c, lambda: print(__doc__))()
