"""Feed bridge for the cross-market engine. Read-only: it never calls an upstream itself and never changes the
pay server's caches. The pay server hands over what it already holds (Energy-Charts day-ahead zones with the
licence text the API returned, and its regime / signal / btc-network / fx answers); this module turns that into the
engine's context and keeps an atomic JSON copy (write temp -> rename) in DATA_DIR/cross_market/context.json."""
import json
import os
import time

ZONES = ("NL", "BE", "DE-LU")


def licence_ok(text):
    """Same rule as the pay server's EU feed: only an open licence that allows commercial reuse (CC BY / CC0)."""
    t = (text or "").upper().replace("-", " ")
    return "CC BY" in t or "CC0" in t or "CREATIVECOMMONS.ORG/LICENSES/BY" in t.replace(" ", "")


def zone_block(z, now):
    """z: {"ts", "unix": [...], "price": [EUR/MWh...], "license": str} from the server's day-ahead cache."""
    if not z or not z.get("unix") or not z.get("price"):
        return None
    pts = sorted((int(t), float(p)) for t, p in zip(z["unix"], z["price"]) if p is not None)
    if not pts:
        return None
    step = (pts[1][0] - pts[0][0]) if len(pts) > 1 else 3600
    cur = next((p for t, p in pts if t <= now < t + step), None)
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    today = [p for t, p in pts if time.strftime("%Y-%m-%d", time.gmtime(t)) == day] or [p for _, p in pts]
    lic = z.get("license") or ""
    return {"ts": z.get("ts"), "now": round(cur, 3) if cur is not None else None,
            "avg": round(sum(today) / len(today), 3), "min": round(min(today), 3), "max": round(max(today), 3),
            "resolution_min": int(step / 60), "licence": lic[:200], "verified": licence_ok(lic),
            "source": "Energy-Charts API (Fraunhofer ISE), day-ahead auction prices"}


def crypto_block(regime, signal, btc_net, eurusd, ts):
    """Pick the few fields the engine needs from the server's own feed answers (any may be None)."""
    out = {"ts": ts, "source": "pay server feeds: /v1/regime, /v1/signal (CoinGecko), /v1/btc-network "
                               "(mempool.space), /v1/fx (ECB)", "verified": True, "licence": None}
    try:
        out["regime_label"] = ((regime or {}).get("decision") or {}).get("label")
    except AttributeError:
        out["regime_label"] = None
    btc = None
    for row in ((signal or {}).get("assets") or (signal or {}).get("coins") or []):
        if isinstance(row, dict) and str(row.get("symbol", "")).upper() == "BTC":
            btc = row
            break
    if btc is None and isinstance((signal or {}).get("assets"), dict):
        btc = signal["assets"].get("BTC")
    out["btc_usd"] = (btc or {}).get("usd")
    out["btc_change_24h_pct"] = (btc or {}).get("change_24h_pct")
    ehs = (btc_net or {}).get("hashrate_ehs")
    out["network_hashrate_hs"] = float(ehs) * 1e18 if ehs else None
    out["btc_eur"] = out["btc_usd"] / eurusd if out["btc_usd"] and eurusd else None
    return out


def context(zones_raw, crypto, now):
    return {"dayahead": {z: zone_block(zones_raw.get(z), now) for z in ZONES}, "crypto": crypto or {},
            "built_ts": now}


def write_atomic(path, ctx):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(ctx, fh, separators=(",", ":"))
    os.replace(tmp, path)


def read(path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None
