#!/usr/bin/env python3
"""
DS218play x402 Payment Server — v3 "agent-grade" crypto data.
Runs on Synology DS218play (keep memory footprint small).

What agents pay for is not raw passthrough (they can call CoinGecko themselves)
but *aggregated, cross-venue and derived* signals they would otherwise have to
stitch together. Feeds are tiered:

  basic    ($0.010)  single-source, lightly enriched snapshots
  premium  ($0.025)  cross-venue / multi-call aggregation + derived fields
  bundle   ($0.050)  composite regime read built from several feeds

Payment flow: verify -> build data -> settle -> respond.
Agents are only charged when data is actually delivered.
"""

import base64
import calendar
import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import ssl
import statistics
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
import xml.etree.ElementTree as ET
import gzip
import html as _html
import importlib
from html import escape as html_escape
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple

# ─────────────────────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────────────────────

PAY_TO = os.getenv("EVM_ADDRESS", "0xC9eebecb1d0AfF4fb2B9978516E075A33639892C")

# Public HTTPS origin agents reach you on (reverse proxy / tunnel). REQUIRED for discovery:
# indexers reject relative resource URLs.  e.g. https://signals.example.com
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")

# Facilitator. CDP (Coinbase) is the only one that feeds the Coinbase Bazaar / agentic.market,
# and needs a CDP API key (Ed25519). Without keys we default to PayAI (mainnet, no key, has its own Bazaar).
# x402.org/facilitator is TESTNET ONLY — mainnet payments will never settle there.
CDP_API_KEY_ID = os.getenv("CDP_API_KEY_ID", "")
CDP_API_KEY_SECRET = os.getenv("CDP_API_KEY_SECRET", "")
CDP_FACILITATOR = "https://api.cdp.coinbase.com/platform/v2/x402"
PAYAI_FACILITATOR = "https://facilitator.payai.network"
FACILITATOR_BASE = os.getenv(
    "FACILITATOR_URL", CDP_FACILITATOR if (CDP_API_KEY_ID and CDP_API_KEY_SECRET) else PAYAI_FACILITATOR
).rstrip("/")

# Listing metadata shown in Bazaar / x402scan / agent catalogs
SERVICE_NAME = os.getenv("SERVICE_NAME", "NAS Crypto Signals")
# Bazaar accepts at most 5 tags (each <= 32 chars); more are silently dropped.
SERVICE_TAGS = [t.strip() for t in os.getenv(
    "SERVICE_TAGS", "crypto,market-data,defi,derivatives,energy"
).split(",") if t.strip()][:5]
ICON_URL = os.getenv("ICON_URL", "")  # default: PUBLIC_BASE_URL/icon.png (served by this server)
# x402scan ownership proofs: EIP-191 signature(s) of PUBLIC_BASE_URL by the payTo key, comma-separated
OWNERSHIP_PROOFS = [p.strip() for p in os.getenv("OWNERSHIP_PROOFS", "").split(",") if p.strip()]
# Return the legacy v1 body on unpaid 402s (header is always v2). Only for old v1-only clients.
X402_V1_BODY = os.getenv("X402_V1_BODY", "0") == "1"

PRICE_USDC_ATOMIC = os.getenv("PRICE_USDC_ATOMIC", "5000")                   # $0.005 basic
PREMIUM_PRICE_USDC_ATOMIC = os.getenv("PREMIUM_PRICE_USDC_ATOMIC", "10000")  # $0.010 premium
BUNDLE_PRICE_USDC_ATOMIC = os.getenv("BUNDLE_PRICE_USDC_ATOMIC", "20000")    # $0.020 bundle
# Prices lowered in 3.2: agents compare 402 quotes and most paid market-data reads cost $0.001-0.02.

PORT = int(os.getenv("PORT", "8402"))
NETWORK = "eip155:8453"
USDC_BASE = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
VERSION = "3.110.0"

EVM_RPC = os.getenv("EVM_RPC_URL", "https://ethereum-rpc.publicnode.com")
# Public Ethereum RPCs come and go (eth.llamarpc.com returned HTTP 525 in Nov 2026), so try several in order.
EVM_RPCS = [u for u in dict.fromkeys([EVM_RPC, "https://ethereum-rpc.publicnode.com", "https://eth.drpc.org",
                                     "https://1rpc.io/eth", "https://eth.llamarpc.com"]) if u]
BASE_RPC = os.getenv("BASE_RPC_URL", "https://mainnet.base.org")
SUI_RPC = os.getenv("SUI_RPC_URL", "https://fullnode.mainnet.sui.io:443")
LIGHTER_API = os.getenv("LIGHTER_API", "https://mainnet.zklighter.elliot.ai/api/v1").rstrip("/")
# The trading bot uses Lighter from the same home IP. Keep this server well below any rate limit and stay
# out of the way while the bot trades: at most LIGHTER_MAX_PER_MIN requests per minute, and no Lighter calls
# during the quiet windows (UTC "HH:MM-HH:MM", comma separated; default covers the 00:10 and the 21:10/20:10 runs).
LIGHTER_MAX_PER_MIN = int(os.getenv("LIGHTER_MAX_PER_MIN", "20"))
LIGHTER_QUIET = os.getenv("LIGHTER_QUIET_UTC", "00:05-00:30,20:05-21:30")
MEMPOOL_API = os.getenv("MEMPOOL_API", "https://mempool.space/api").rstrip("/")
COINGECKO_API_KEY = os.getenv("COINGECKO_API_KEY", "")  # optional free "demo" key

# Yields feed parses a large JSON (~10+ MB). Set to 0 if the NAS gets tight on RAM.
ENABLE_HEAVY_FEEDS = os.getenv("ENABLE_HEAVY_FEEDS", "1") == "1"
# If an upstream fails, serve the last good copy for up to this long past its TTL.
MAX_STALE_SEC = int(os.getenv("MAX_STALE_SEC", "900"))
CACHE_MAX_ENTRIES = int(os.getenv("CACHE_MAX_ENTRIES", "80"))  # feeds + query variants + regime inputs

MAJORS = [
    "BTC", "ETH", "SOL", "SUI", "BNB", "XRP", "ADA", "AVAX", "LINK", "DOGE",
    "OP", "ARB", "APT", "NEAR", "INJ",
]
POSITIONING_MAJORS = ["BTC", "ETH", "SOL", "XRP", "DOGE", "SUI"]
UA = "DS218play-x402/3.3"

# Sales ledger (one JSON line per settled payment) next to this file. Public totals at /v1/stats.
DATA_DIR = os.getenv("PAY_DATA_DIR", os.path.dirname(os.path.abspath(__file__)))
SALES_FILE = os.path.join(DATA_DIR, "pay-sales.jsonl")

# ─────────────────────────────────────────────────────────────
# HTTP + SMALL HELPERS
# ─────────────────────────────────────────────────────────────


def _http_get_json(url: str, timeout: int = 8, headers: Optional[Dict[str, str]] = None) -> Any:
    h = {"Accept": "application/json", "User-Agent": UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(_maybe_gunzip(resp.read()).decode("utf-8"))


def _maybe_gunzip(body: bytes) -> bytes:
    """Some APIs (NS) send gzip even when not asked; urllib does not undo it."""
    return gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body


_LIGHTER_STAMPS: List[float] = []
_LIGHTER_LOCK = threading.Lock()


def lighter_quiet_now(now: Optional[float] = None) -> bool:
    t = time.gmtime(now if now is not None else time.time())
    cur = t.tm_hour * 60 + t.tm_min
    for part in LIGHTER_QUIET.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            a, b = part.split("-")
            a_m = int(a[:2]) * 60 + int(a[3:5])
            b_m = int(b[:2]) * 60 + int(b[3:5])
        except (ValueError, IndexError):
            continue
        if a_m <= cur < b_m:
            return True
    return False


def _lighter_get(path: str, timeout: int = 8) -> Any:
    """Lighter public API read, under the request budget and outside the bot's quiet windows."""
    if lighter_quiet_now():
        raise RuntimeError("Lighter reads paused while the trading bot runs; retry in a few minutes")
    now = time.time()
    with _LIGHTER_LOCK:
        while _LIGHTER_STAMPS and now - _LIGHTER_STAMPS[0] > 60:
            _LIGHTER_STAMPS.pop(0)
        if len(_LIGHTER_STAMPS) >= LIGHTER_MAX_PER_MIN:
            raise RuntimeError("Lighter request budget used up for this minute; retry shortly")
        _LIGHTER_STAMPS.append(now)
    return _http_get_json(LIGHTER_API + path, timeout=timeout)


def _http_post(url: str, body: Dict, timeout: int = 10,
               headers: Optional[Dict[str, str]] = None) -> Tuple[Any, Dict[str, str]]:
    """POST JSON, return (json, response_headers). 4xx/5xx with a JSON body are returned, not raised."""
    raw = json.dumps(body).encode("utf-8")
    h = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=raw, headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}"), {k.upper(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        try:
            return json.loads(text), {k.upper(): v for k, v in exc.headers.items()}
        except ValueError:
            raise RuntimeError("HTTP {} from {}: {}".format(exc.code, url, text[:200]))


def _http_post_json(url: str, body: Dict, timeout: int = 10) -> Any:
    raw = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=raw,
        headers={"Content-Type": "application/json", "User-Agent": UA},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _cg_get(path: str, timeout: int = 10) -> Any:
    headers = {"x-cg-demo-api-key": COINGECKO_API_KEY} if COINGECKO_API_KEY else None
    return _http_get_json("https://api.coingecko.com/api/v3" + path, timeout=timeout, headers=headers)


# 3.79.0: optional Alchemy key (env ALCHEMY_API_KEY, free tier 30M compute units/month) is tried first on the chains
# it covers; the free public RPCs stay behind it as fallback. The key sits in the URL, so it is redacted from errors
# and a daily compute-unit budget sends overflow traffic to the public RPCs instead of burning the monthly quota.
ALCHEMY_API_KEY = os.getenv("ALCHEMY_API_KEY", "").strip()
ALCHEMY_DAILY_CU = int(os.getenv("ALCHEMY_DAILY_CU", "900000") or 0)  # 30M/month is ~968k/day
_ALCHEMY_HOST = {"ethereum": "eth-mainnet", "base": "base-mainnet", "arbitrum": "arb-mainnet",
                 "polygon": "polygon-mainnet", "optimism": "opt-mainnet", "avalanche": "avax-mainnet",
                 "bnb": "bnb-mainnet"}
_ALCHEMY_ENV = {"ethereum": "EVM_RPC_URL", "base": "BASE_RPC_URL", "arbitrum": "ARB_RPC_URL",
                "polygon": "POLYGON_RPC_URL", "optimism": "OP_RPC_URL", "avalanche": "AVAX_RPC_URL",
                "bnb": "BNB_RPC_URL"}
_ALCHEMY_CU = {"eth_call": 26, "eth_getStorageAt": 20, "eth_getLogs": 60, "eth_blockNumber": 10,
               "eth_gasPrice": 20, "eth_feeHistory": 10, "eth_getCode": 20, "eth_chainId": 0}
_ALCH_USE: Dict[str, Any] = {"day": "", "cu": 0, "calls": 0, "skipped": 0}
_ALCH_LOCK = threading.Lock()
_KEY_RE = re.compile(r"(g\.alchemy\.com/v2/)[A-Za-z0-9_-]+")


def _redact_rpc(s: Any) -> str:
    return _KEY_RE.sub(r"\1***", str(s))


def _alchemy_url(chain: str) -> str:
    host = _ALCHEMY_HOST.get(chain)
    if not ALCHEMY_API_KEY or not host or os.getenv(_ALCHEMY_ENV.get(chain, "_")):
        return ""
    return "https://{}.g.alchemy.com/v2/{}".format(host, ALCHEMY_API_KEY)


def _alchemy_spend(method: str) -> bool:
    """True if this call may go to Alchemy today; counts the estimated compute units."""
    day = time.strftime("%Y-%m-%d", time.gmtime())
    with _ALCH_LOCK:
        if _ALCH_USE["day"] != day:
            _ALCH_USE.update({"day": day, "cu": 0, "calls": 0, "skipped": 0})
        cu = _ALCHEMY_CU.get(method, 20)
        if _ALCH_USE["cu"] + cu > ALCHEMY_DAILY_CU:
            _ALCH_USE["skipped"] += 1
            return False
        _ALCH_USE["cu"] += cu
        _ALCH_USE["calls"] += 1
        return True


def _rpc(url: str, method: str, params: List, timeout: int = 8) -> Any:
    if "g.alchemy.com/" in url and not _alchemy_spend(method):
        raise RuntimeError("alchemy daily compute-unit budget spent, using public RPCs")
    try:
        res = _http_post_json(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("{} {}: {}".format(_redact_rpc(url), method, _redact_rpc(exc))) from None
    if "error" in res:
        raise RuntimeError("{} {}: {}".format(_redact_rpc(url), method, _redact_rpc(res["error"])))
    return res.get("result")


def _f(x: Any) -> Optional[float]:
    try:
        return None if x is None or x == "" else float(x)
    except (TypeError, ValueError):
        return None


def _pct_change(new: Optional[float], old: Optional[float], nd: int = 2) -> Optional[float]:
    if new is None or not old:
        return None
    return round((new - old) / old * 100, nd)


def _clamp(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _annualize(rate: float, interval_h: float) -> float:
    return round(rate * (24.0 / interval_h) * 365 * 100, 2)


def _parallel(fns: Dict[str, Callable[[], Any]], workers: int = 6) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Run independent fetches concurrently; return (results, errors) keyed by name."""
    results: Dict[str, Any] = {}
    errors: Dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=min(workers, max(1, len(fns)))) as ex:
        futs = {name: ex.submit(fn) for name, fn in fns.items()}
        for name, fut in futs.items():
            try:
                results[name] = fut.result()
            except Exception as exc:
                errors[name] = str(exc)[:200]
    return results, errors


# ─────────────────────────────────────────────────────────────
# CACHE (per-key build lock + stale fallback)
# ─────────────────────────────────────────────────────────────

_CACHE_LOCK = threading.Lock()
_CACHE: Dict[str, Dict[str, Any]] = {}
_BUILD_LOCKS: Dict[str, threading.Lock] = {}


def _build_lock(key: str) -> threading.Lock:
    with _CACHE_LOCK:
        lock = _BUILD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _BUILD_LOCKS[key] = lock
        return lock


def _cache_get(key: str) -> Optional[Dict[str, Any]]:
    with _CACHE_LOCK:
        return _CACHE.get(key)


# Provenance (3.18.0): only sources named in the feed docs are listed. Unlisted feeds get no block.
# Licence is set only where the upstream licence is known; otherwise it says to check upstream terms.
_PROV_SRC = {
    "coingecko": ("CoinGecko public API", "Data: CoinGecko"),
    "alternative_me": ("Alternative.me Fear & Greed index", "Data: Alternative.me"),
    "binance": ("Binance public futures API", "Data: Binance"),
    "lighter": ("Lighter public API", "Data: Lighter"),
    "defillama": ("DefiLlama public API", "Data: DefiLlama"),
    "energy_charts": ("Energy-Charts (SMARD/Fraunhofer ISE data)", "Data: Energy-Charts, CC BY 4.0"),
    "cisa_kev": ("CISA Known Exploited Vulnerabilities catalog", "Data: CISA KEV, CC0"),
    "first_epss": ("FIRST EPSS", "EPSS by FIRST, https://www.first.org/epss"),
    "ghsa": ("GitHub Advisory Database (reviewed) via OSV.dev / GitHub API", "Data: GitHub Advisory Database, CC BY 4.0"),
    "ecb": ("ECB euro foreign exchange reference rates", "Source: European Central Bank"),
}
_PROV_LICENCE = {"energy_charts": "CC BY 4.0", "cisa_kev": "CC0", "first_epss": "free public use, attribution requested",
                 "ghsa": "CC BY 4.0",
                 "ecb": "free reuse with source acknowledgement (ECB)"}
PROVENANCE = {
    "market_signal": ["coingecko"], "trending": ["coingecko"], "global_market": ["coingecko"],
    "fear_greed": ["alternative_me"], "funding_rates": ["binance"],
    "lighter_markets": ["lighter"], "lighter_funding": ["lighter"], "lighter_depth": ["lighter"],
    "defi_tvl": ["defillama"], "stablecoins": ["defillama"], "dex_volume": ["defillama"],
    "fees_revenue": ["defillama"], "yields": ["defillama"],
    "nl_energy": ["energy_charts"], "nl_energy_cost": ["energy_charts"],
    "security_changes": ["cisa_kev", "first_epss", "ghsa"], "cve_risk": ["cisa_kev", "first_epss"],
    "package_risk": ["ghsa", "cisa_kev", "first_epss"], "fx": ["ecb"], "dependency_risk": ["ghsa", "cisa_kev", "first_epss"],
}


def _provenance_block(key: str) -> Optional[Dict[str, Any]]:
    ids = PROVENANCE.get(key)
    if not ids:
        return None
    sources = [_PROV_SRC[i][0] for i in ids]
    attribution = "; ".join(_PROV_SRC[i][1] for i in ids)
    licence = None
    if all(i in _PROV_LICENCE for i in ids):  # only state a licence when every source's licence is known
        licence = _PROV_LICENCE[ids[0]] if len(ids) == 1 else "; ".join(
            "{}: {}".format(_PROV_SRC[i][0], _PROV_LICENCE[i]) for i in ids)
    return {"sources": sources, "attribution": attribution,
            "licence": licence or "check upstream terms before commercial redistribution",
            "retrieved_via": "NAS cache, see age_sec in the response meta"}


def _cached(key: str, ttl_sec: int, builder_fn: Callable[[], Dict]) -> Tuple[Dict, Dict]:
    """Return (data, meta). Only one thread rebuilds a key at a time, so a burst of
    paying agents never triggers N identical upstream calls (protects RAM + rate limits)."""
    entry = _cache_get(key)
    now = time.time()
    if entry is not None and now - entry["ts"] < ttl_sec:
        return entry["data"], {"age_sec": int(now - entry["ts"]), "stale": False}

    with _build_lock(key):
        entry = _cache_get(key)  # someone may have refreshed while we waited
        now = time.time()
        if entry is not None and now - entry["ts"] < ttl_sec:
            return entry["data"], {"age_sec": int(now - entry["ts"]), "stale": False}
        try:
            fresh = builder_fn()
            _pb = _provenance_block(key) if isinstance(fresh, dict) else None
            if _pb:
                fresh = dict(fresh, provenance=_pb)
        except Exception as exc:
            if entry is not None and now - entry["ts"] < ttl_sec + MAX_STALE_SEC:
                feed_health_note(key, "stale", str(exc))
                return entry["data"], {"age_sec": int(now - entry["ts"]), "stale": True}
            feed_health_note(key, "fail", str(exc))
            raise
        feed_health_note(key, "ok")
        with _CACHE_LOCK:
            _CACHE[key] = {"ts": now, "data": fresh}
            while len(_CACHE) > CACHE_MAX_ENTRIES:
                oldest = min(_CACHE.items(), key=lambda x: x[1]["ts"])[0]
                _CACHE.pop(oldest, None)
        return fresh, {"age_sec": 0, "stale": False}


# ─────────────────────────────────────────────────────────────
# BASIC FEEDS
# ─────────────────────────────────────────────────────────────

def build_market_signal() -> Dict:
    """Top liquid coins + momentum + derived positioning fields."""
    raw = _cg_get(
        "/coins/markets?vs_currency=usd"
        "&ids=bitcoin,ethereum,solana,sui,binancecoin,ripple,cardano,avalanche-2,chainlink,dogecoin,"
        "hyperliquid,tron"
        "&order=market_cap_desc&per_page=25&page=1&sparkline=false"
        "&price_change_percentage=1h,24h,7d,30d"
    )

    assets = {}
    for c in raw:
        symbol = (c.get("symbol") or "").upper()
        price, hi, lo = _f(c.get("current_price")), _f(c.get("high_24h")), _f(c.get("low_24h"))
        mcap, vol, ath = _f(c.get("market_cap")), _f(c.get("total_volume")), _f(c.get("ath"))
        range_pos = None
        if price is not None and hi is not None and lo is not None and hi > lo:
            range_pos = round((price - lo) / (hi - lo), 3)
        assets[symbol] = {
            "id": c.get("id"),
            "name": c.get("name"),
            "usd": price,
            "market_cap": mcap,
            "market_cap_rank": c.get("market_cap_rank"),
            "volume_24h": vol,
            "high_24h": hi,
            "low_24h": lo,
            "change_1h_pct": c.get("price_change_percentage_1h_in_currency"),
            "change_24h_pct": c.get("price_change_percentage_24h_in_currency") or c.get("price_change_percentage_24h"),
            "change_7d_pct": c.get("price_change_percentage_7d_in_currency"),
            "change_30d_pct": c.get("price_change_percentage_30d_in_currency"),
            "ath": ath,
            "atl": c.get("atl"),
            # Derived
            "pct_from_ath": _pct_change(price, ath),
            "range_position_24h": range_pos,  # 0 = at 24h low, 1 = at 24h high
            "volume_to_mcap": round(vol / mcap, 4) if vol and mcap else None,  # turnover / attention
        }

    changes = [a["change_24h_pct"] for a in assets.values() if a["change_24h_pct"] is not None]
    return {
        "feed": "market_signal",
        "source": "coingecko",
        "assets": assets,
        "breadth": {
            "up_24h": sum(1 for x in changes if x > 0),
            "down_24h": sum(1 for x in changes if x <= 0),
            "avg_change_24h_pct": round(sum(changes) / len(changes), 2) if changes else None,
        },
        "note": "Multi-timeframe momentum, distance from ATH, 24h range position, turnover, breadth.",
    }


def _binance_funding_intervals() -> Dict[str, int]:
    """Binance moved some perps to 4h/1h funding; annualizing them as 8h is wrong."""
    try:
        info = _http_get_json("https://fapi.binance.com/fapi/v1/fundingInfo", timeout=6)
        return {i["symbol"]: int(i.get("fundingIntervalHours") or 8) for i in info if i.get("symbol")}
    except Exception:
        return {}


def build_funding_rates() -> Dict:
    """Binance perpetual funding + basis. Sorted by extremity."""
    raw = _http_get_json("https://fapi.binance.com/fapi/v1/premiumIndex", timeout=8)
    intervals = _binance_funding_intervals()
    wanted = {b + "USDT" for b in MAJORS}

    rates = {}
    for item in raw:
        sym = item.get("symbol")
        if sym not in wanted:
            continue
        rate = _f(item.get("lastFundingRate")) or 0.0
        mark, index = _f(item.get("markPrice")) or 0.0, _f(item.get("indexPrice")) or 0.0
        h = intervals.get(sym, 8)
        rates[sym] = {
            "funding_rate": rate,
            "funding_rate_pct": round(rate * 100, 6),
            "funding_interval_h": h,
            "annualized_pct": _annualize(rate, h),
            "mark_price": mark,
            "index_price": index,
            "basis_bps": round((mark - index) / index * 10000, 2) if index else None,
            "next_funding_time": int(item.get("nextFundingTime") or 0),
        }

    sorted_rates = dict(sorted(rates.items(), key=lambda x: abs(x[1]["annualized_pct"]), reverse=True))
    return {
        "feed": "funding_rates",
        "source": "binance_futures",
        "rates": sorted_rates,
        "note": "Positive = longs pay shorts (crowded long). Annualized uses each pair's real funding interval.",
    }


def build_fear_greed() -> Dict:
    """Crypto Fear & Greed Index + regime tag + short-term trend."""
    raw = _http_get_json("https://api.alternative.me/fng/?limit=7&format=json", timeout=8)
    data = raw.get("data") or []
    history = [
        {
            "value": int(d.get("value") or 0),
            "classification": d.get("value_classification"),
            "timestamp": int(d.get("timestamp") or 0),
        }
        for d in data
    ]
    current = history[0] if history else {"value": 0, "classification": "Unknown"}
    value = current["value"]

    if value <= 25:
        regime = "extreme_fear"
    elif value <= 45:
        regime = "fear"
    elif value <= 55:
        regime = "neutral"
    elif value <= 75:
        regime = "greed"
    else:
        regime = "extreme_greed"

    vals = [h["value"] for h in history]
    return {
        "feed": "fear_greed",
        "source": "alternative.me",
        "value": value,
        "classification": current["classification"],
        "regime": regime,
        "change_1d": value - vals[1] if len(vals) > 1 else None,
        "avg_7d": round(sum(vals) / len(vals), 1) if vals else None,
        "history_7d": history,
        "note": "0 = Extreme Fear, 100 = Extreme Greed. Useful as a market regime filter.",
    }


def defi_regime(change_7d_pct: Optional[float]) -> str:
    """Simple label from total DeFi TVL 7-day change. A heuristic, not a forecast."""
    if change_7d_pct is None:
        return "unknown"
    if change_7d_pct >= 3:
        return "risk_on"
    if change_7d_pct <= -3:
        return "risk_off"
    return "neutral"


def defi_categories(protocols: List[Dict], n: int = 10) -> List[Dict]:
    """TVL per category with protocol count and TVL-weighted 1d/7d change."""
    agg: Dict[str, Dict[str, float]] = {}
    for p in protocols:
        tvl = _f(p.get("tvl")) or 0.0
        cat = p.get("category")
        if tvl <= 0 or not cat or cat == "CEX":
            continue
        a = agg.setdefault(cat, {"tvl": 0.0, "n": 0, "w1": 0.0, "t1": 0.0, "w7": 0.0, "t7": 0.0})
        a["tvl"] += tvl
        a["n"] += 1
        c1, c7 = _f(p.get("change_1d")), _f(p.get("change_7d"))
        if c1 is not None and abs(c1) < 500:
            a["w1"] += c1 * tvl
            a["t1"] += tvl
        if c7 is not None and abs(c7) < 500:
            a["w7"] += c7 * tvl
            a["t7"] += tvl
    out = []
    for cat, a in sorted(agg.items(), key=lambda kv: kv[1]["tvl"], reverse=True)[:n]:
        out.append({
            "category": cat,
            "tvl_usd": round(a["tvl"], 0),
            "protocols": int(a["n"]),
            "change_1d_pct": round(a["w1"] / a["t1"], 2) if a["t1"] else None,
            "change_7d_pct": round(a["w7"] / a["t7"], 2) if a["t7"] else None,
        })
    return out


def defi_movers(protocols: List[Dict], min_tvl: float = 1e8, n: int = 5) -> Dict[str, List[Dict]]:
    """Biggest 7-day TVL gainers and losers among protocols with at least min_tvl."""
    rows = []
    for p in protocols:
        tvl = _f(p.get("tvl")) or 0.0
        c7 = _f(p.get("change_7d"))
        if tvl < min_tvl or c7 is None or abs(c7) >= 500 or p.get("category") == "CEX":
            continue
        rows.append({"name": p.get("name"), "slug": p.get("slug"), "category": p.get("category"),
                     "tvl_usd": round(tvl, 0), "change_7d_pct": round(c7, 2)})
    rows.sort(key=lambda r: r["change_7d_pct"], reverse=True)
    return {"gainers_7d": rows[:n], "losers_7d": list(reversed(rows[-n:])) if len(rows) > n else []}


def defi_total_changes(hist: List[Dict]) -> Dict[str, Optional[float]]:
    """Total DeFi TVL now and % change over 1, 7 and 30 days from DeFiLlama daily history."""
    vals = [_f(h.get("tvl")) for h in (hist or []) if _f(h.get("tvl"))]
    now = vals[-1] if vals else None

    def back(d: int) -> Optional[float]:
        return vals[-1 - d] if len(vals) > d else None

    return {
        "total_tvl_usd": round(now, 0) if now else None,
        "change_1d_pct": _pct_change(now, back(1)),
        "change_7d_pct": _pct_change(now, back(7)),
        "change_30d_pct": _pct_change(now, back(30)),
    }


def build_defi_tvl() -> Dict:
    """DeFi TVL: total with 1d/7d/30d trend and regime, chains with share, categories, movers, top protocols."""
    try:
        hist = _http_get_json("https://api.llama.fi/v2/historicalChainTvl", timeout=10)
        total = defi_total_changes(hist if isinstance(hist, list) else [])
    except Exception:
        total = {"total_tvl_usd": None, "change_1d_pct": None, "change_7d_pct": None, "change_30d_pct": None}

    chains_raw = _http_get_json("https://api.llama.fi/v2/chains", timeout=10)
    chains_sorted = sorted(
        [c for c in chains_raw if c.get("tvl")],
        key=lambda x: float(x.get("tvl") or 0),
        reverse=True,
    )
    chain_sum = sum(float(c.get("tvl") or 0) for c in chains_sorted) or None
    chains = {}
    for c in chains_sorted[:15]:
        name = c.get("name") or c.get("gecko_id") or "unknown"
        tvl = float(c.get("tvl") or 0)
        chains[name] = {
            "tvl_usd": round(tvl, 0),
            "share_pct": round(tvl / chain_sum * 100, 2) if chain_sum else None,
            "token_symbol": c.get("tokenSymbol"),
            "chain_id": c.get("chainId"),
        }

    protocols_raw = _http_get_json("https://api.llama.fi/protocols", timeout=12)
    categories = defi_categories(protocols_raw)
    movers = defi_movers(protocols_raw)
    top_protocols = []
    for p in sorted(protocols_raw, key=lambda x: float(x.get("tvl") or 0), reverse=True):
        if p.get("category") == "CEX":
            continue
        top_protocols.append({
            "name": p.get("name"),
            "slug": p.get("slug"),
            "tvl_usd": round(float(p.get("tvl") or 0), 0),
            "category": p.get("category"),
            "change_1d": p.get("change_1d"),
            "change_7d": p.get("change_7d"),
            "chains": (p.get("chains") or [])[:4],
        })
        if len(top_protocols) >= 20:
            break
    del protocols_raw  # large; free early on the NAS

    return {
        "feed": "defi_tvl",
        "source": "defillama",
        "mica_stablecoins": mica_block(["USDT", "USDC", "EURC", "USDE", "DAI", "USDS", "PYUSD", "USDG"]),
        "total": dict(total, regime=defi_regime(total.get("change_7d_pct"))),
        "chains": chains,
        "categories": categories,
        "movers": movers,
        "top_protocols": top_protocols,
        "note": ("Total DeFi TVL trend with a risk_on/neutral/risk_off label (7d change >= +3% / <= -3%, "
                 "a heuristic), chain share, category rotation, 7d movers (TVL >= $100M) and top 20 protocols "
                 "(CEX excluded). Agents use for sector allocation and risk regime."),
    }


# ─────────────────────────────────────────────────────────────
# EVENT RISK (3.6.0): scheduled and recent events that move crypto, in one call.
# Sources: Federal Reserve FOMC calendar (official page), Deribit monthly/quarterly option expiry (last Friday,
# 08:00 UTC, a fixed rule), DefiLlama hacks list. No paid sources. Token unlocks need a paid API: not included.
# ─────────────────────────────────────────────────────────────
FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
_MONTHS = {m: i + 1 for i, m in enumerate(
    "January February March April May June July August September October November December".split())}


def _us_dst(y: int, mo: int, d: int) -> bool:
    """US daylight saving: second Sunday of March to first Sunday of November."""
    import datetime as _dt
    start = _dt.date(y, 3, 8 + (6 - _dt.date(y, 3, 8).weekday()) % 7)
    end = _dt.date(y, 11, 1 + (6 - _dt.date(y, 11, 1).weekday()) % 7)
    return start <= _dt.date(y, mo, d) < end


def et_to_utc_ts(y: int, mo: int, d: int, hh: int, mm: int = 0) -> int:
    import calendar as _cal
    off = 4 if _us_dst(y, mo, d) else 5
    return _cal.timegm((y, mo, d, hh + off, mm, 0))


def parse_fomc_html(html: str) -> List[Dict[str, Any]]:
    out, year = [], None
    pat = (r'<h4><a id="\d+">(\d{4}) FOMC Meetings</a></h4>|fomc-meeting__month[^>]*><strong>(\w+)(?:/(\w+))?'
           r'</strong></div>\s*<div class="fomc-meeting__date[^>]*>([^<]+)<')
    for mt in re.finditer(pat, html):
        if mt.group(1):
            year = int(mt.group(1))
            continue
        if year is None or mt.group(2) not in _MONTHS:
            continue
        txt = mt.group(4).strip()
        mm = re.match(r"(\d+)(?:-(\d+))?(\*)?", txt)
        if not mm:
            continue
        mon = _MONTHS[mt.group(2)]
        d2 = int(mm.group(2) or mm.group(1))
        if mt.group(3) in _MONTHS and mm.group(2) and int(mm.group(2)) < int(mm.group(1)):
            mon = _MONTHS[mt.group(3)]  # span over two months, e.g. "Apr/May 30-1"
        if "notation" in txt.lower():
            continue
        out.append({"event": "FOMC rate decision", "category": "macro",
                    "ts": et_to_utc_ts(year, mon, d2, 14, 0),
                    "projections": bool(mm.group(3)), "impact": "high",
                    "note": "Statement 14:00 US Eastern (time by convention), press conference 30 min later."})
    return out


def option_expiries(now_ts: int, n: int = 3) -> List[Dict[str, Any]]:
    import calendar as _cal
    t = time.gmtime(now_ts)
    y, mo, out = t.tm_year, t.tm_mon, []
    while len(out) < n:
        last = _cal.monthrange(y, mo)[1]
        wd = _cal.weekday(y, mo, last)
        day = last - ((wd - 4) % 7)
        ts = _cal.timegm((y, mo, day, 8, 0, 0))
        if ts > now_ts:
            q = mo in (3, 6, 9, 12)
            out.append({"event": "Deribit {} BTC/ETH options expiry".format("quarterly" if q else "monthly"),
                        "category": "derivatives", "ts": ts, "impact": "medium" if q else "low",
                        "note": "Last Friday of the month, 08:00 UTC (Deribit rule). Pinning and volatility around expiry."})
        mo += 1
        if mo > 12:
            y, mo = y + 1, 1
    return out


def recent_hacks(rows: List[Dict], now_ts: int, days: int = 30, min_usd: float = 1e6) -> List[Dict[str, Any]]:
    out = []
    for r in rows or []:
        amt, ts = _f(r.get("amount")) or 0.0, r.get("date")
        if not ts or amt < min_usd or now_ts - int(ts) > days * 86400 or int(ts) > now_ts + 86400:
            continue
        out.append({"event": "{} exploit".format(r.get("name")), "category": "defi_exploit", "ts": int(ts),
                    "amount_usd": round(amt, 0), "chains": (r.get("chain") or [])[:4],
                    "classification": r.get("classification"), "bridge": bool(r.get("bridgeHack")),
                    "impact": "high" if amt >= 5e7 else ("medium" if amt >= 1e7 else "low")})
    out.sort(key=lambda x: x["ts"], reverse=True)
    return out[:12]


def event_risk_level(upcoming: List[Dict], recent: List[Dict], now_ts: int) -> Tuple[str, List[str]]:
    why: List[str] = []
    level = 0
    for e in upcoming:
        h = (e["ts"] - now_ts) / 3600
        if e["impact"] == "high" and h <= 48:
            level = max(level, 2)
            why.append("{} in {:.0f}h".format(e["event"], h))
        elif e["impact"] == "medium" and h <= 48:
            level = max(level, 1)
            why.append("{} in {:.0f}h".format(e["event"], h))
    for e in recent:
        age = (now_ts - e["ts"]) / 3600
        if age <= 72 and e["impact"] in ("high", "medium"):
            level = max(level, 2 if e["impact"] == "high" else 1)
            why.append("{} (${:.0f}M) {:.0f}h ago".format(e["event"], e["amount_usd"] / 1e6, age))
    return ["normal", "elevated", "high"][level], why


def build_event_risk() -> Dict:
    now_ts = int(time.time())
    errors: Dict[str, str] = {}
    fomc: List[Dict] = []
    try:
        req = urllib.request.Request(FOMC_URL, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=12) as resp:
            fomc = [e for e in parse_fomc_html(resp.read().decode("utf-8", "replace")) if e["ts"] > now_ts - 3600]
    except Exception as exc:  # noqa: BLE001
        errors["fomc"] = str(exc)[:120]
    fedcal: List[Dict] = []
    try:
        fedcal = [e for e in fed_calendar_events(now_ts) if e["ts"] > now_ts - 3600]
    except Exception as exc:  # noqa: BLE001
        errors["fed_calendar"] = str(exc)[:120]
    bls, bls_note = [], None
    try:
        bls, bls_note = bls_events(now_ts)
    except Exception as exc:  # noqa: BLE001
        errors["bls"] = str(exc)[:120]
    if bls_note:
        errors["bls"] = bls_note
    hacks: List[Dict] = []
    try:
        hacks = recent_hacks(_http_get_json("https://api.llama.fi/hacks", timeout=15), now_ts)
    except Exception as exc:  # noqa: BLE001
        errors["hacks"] = str(exc)[:120]
    if "fomc" in errors and "hacks" in errors and "fed_calendar" in errors:
        raise RuntimeError("all event sources failed: {}".format(errors))
    # 3.67.0: Fed calendar speeches/testimony/minutes rated medium or high join the schedule (FOMC meetings come
    # from the FOMC page already, so the calendar's own meeting rows are not added twice).
    fed_mid = [dict(e) for e in fedcal if e["impact"] in ("high", "medium") and e["event"] != "FOMC rate decision"]
    upcoming = sorted(fomc[:4] + option_expiries(now_ts) + fed_mid + [dict(e) for e in bls if e["impact"] != "low"],
                      key=lambda e: e["ts"])
    for e in upcoming:
        e["hours_until"] = round((e["ts"] - now_ts) / 3600, 1)
        e["utc"] = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(e["ts"]))
    for e in fedcal:
        e["hours_until"] = round((e["ts"] - now_ts) / 3600, 1)
        e["utc"] = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(e["ts"]))
    for e in hacks:
        e["utc_date"] = time.strftime("%Y-%m-%d", time.gmtime(e["ts"]))
    level, why = event_risk_level(upcoming, hacks, now_ts)
    nxt = next((e for e in upcoming if e["impact"] == "high"), None)
    return {"feed": "event_risk", "sources": ["federalreserve.gov FOMC and calendar pages", "bls.gov release schedule",
                                              "deribit expiry rule", "defillama hacks"], "fed_calendar": fedcal,
            "bls_calendar": bls,
            "risk_level": level, "why": why,
            "next_high_impact": {"event": nxt["event"], "utc": nxt["utc"], "hours_until": nxt["hours_until"]} if nxt else None,
            "upcoming": upcoming, "recent_exploits_30d": hacks, "source_errors": errors,
            "note": ("risk_level: high = high-impact event within 48h or exploit >= $50M in the last 72h; "
                     "elevated = medium-impact. A schedule, not a forecast. Token unlocks not included.")}


# ─────────────────────────────────────────────────────────────
# DUTCH ENERGY PRICES (3.7.0, source changed in 3.12.0): hourly Dutch day-ahead electricity from the
# Energy-Charts API (Fraunhofer ISE; data CC BY 4.0 Bundesnetzagentur | SMARD.de), plus the cheapest windows
# for EV charging, heat pumps or home batteries. EnergyZero (no published licence) and its gas price were dropped.
# Wholesale prices: a consumer pays these plus energy tax and the supplier's markup.
# ─────────────────────────────────────────────────────────────


def _eu_dst(ts: int) -> bool:
    """EU summer time: last Sunday of March 01:00 UTC to last Sunday of October 01:00 UTC."""
    import calendar as _cal
    y = time.gmtime(ts).tm_year

    def last_sunday(mo: int) -> int:
        last = _cal.monthrange(y, mo)[1]
        return last - ((_cal.weekday(y, mo, last) + 1) % 7)

    start = _cal.timegm((y, 3, last_sunday(3), 1, 0, 0))
    end = _cal.timegm((y, 10, last_sunday(10), 1, 0, 0))
    return start <= ts < end


def ams_local(ts: int) -> str:
    off = 2 if _eu_dst(ts) else 1
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(ts + off * 3600)) + (" CEST" if off == 2 else " CET")


def ams_midnight_utc(ts: int) -> int:
    """UTC timestamp of 00:00 Amsterdam time on the local day containing ts."""
    off = 2 if _eu_dst(ts) else 1
    loc = ts + off * 3600
    return loc - loc % 86400 - off * 3600


def _iso_ts(s: str) -> int:
    import calendar as _cal
    return _cal.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))


def cheapest_window(rows: List[Dict], hours: int, from_ts: int) -> Optional[Dict]:
    """Cheapest run of `hours` consecutive hourly prices starting at or after from_ts (current hour counts)."""
    r = [x for x in rows if x["ts"] + 3600 > from_ts]
    best = None
    for i in range(0, len(r) - hours + 1):
        win = r[i:i + hours]
        if any(win[j + 1]["ts"] - win[j]["ts"] != 3600 for j in range(hours - 1)):
            continue
        avg = sum(x["eur_kwh"] for x in win) / hours
        if best is None or avg < best["avg_eur_kwh"]:
            best = {"hours": hours, "start_utc": win[0]["utc"], "start_local": win[0]["local"],
                    "end_local": ams_local(win[-1]["ts"] + 3600), "avg_eur_kwh": round(avg, 5)}
    return best


def nl_energy_summary(elec_raw: List[Dict], gas_price: Optional[float], now_ts: int) -> Dict[str, Any]:
    rows = []
    for x in elec_raw:
        try:
            ts, pr = _iso_ts(x["readingDate"]), float(x["price"])
        except (KeyError, TypeError, ValueError):
            continue
        rows.append({"ts": ts, "utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(ts)), "local": ams_local(ts),
                     "eur_kwh": round(pr, 5), "eur_kwh_incl_vat": round(pr * 1.21, 5)})
    rows = sorted({r["ts"]: r for r in rows}.values(), key=lambda r: r["ts"])
    if not rows:
        raise RuntimeError("no Dutch electricity prices returned")
    midnight = ams_midnight_utc(now_ts)
    today = [r for r in rows if midnight <= r["ts"] < midnight + 86400]
    tomorrow = [r for r in rows if midnight + 86400 <= r["ts"] < midnight + 2 * 86400]
    cur = next((r for r in rows if r["ts"] <= now_ts < r["ts"] + 3600), None)

    def stats(rs: List[Dict]) -> Optional[Dict]:
        if not rs:
            return None
        v = [r["eur_kwh"] for r in rs]
        lo, hi = min(rs, key=lambda r: r["eur_kwh"]), max(rs, key=lambda r: r["eur_kwh"])
        return {"avg_eur_kwh": round(sum(v) / len(v), 5), "min_eur_kwh": lo["eur_kwh"], "min_at_local": lo["local"],
                "max_eur_kwh": hi["eur_kwh"], "max_at_local": hi["local"], "hours": len(v),
                "negative_hours": sum(1 for p in v if p < 0)}

    upcoming = [r for r in rows if r["ts"] + 3600 > now_ts]
    st = stats(today)
    level = None
    if cur and st and st["max_eur_kwh"] > st["min_eur_kwh"]:
        pos = (cur["eur_kwh"] - st["min_eur_kwh"]) / (st["max_eur_kwh"] - st["min_eur_kwh"])
        level = "cheap" if pos < 0.33 else ("expensive" if pos > 0.67 else "normal")
    return {
        "feed": "nl_energy", "market": "NL day-ahead (EPEX), wholesale", "unit": "EUR per kWh, excl. VAT",
        "now": {"local": cur["local"], "eur_kwh": cur["eur_kwh"], "eur_kwh_incl_vat": cur["eur_kwh_incl_vat"],
                "vs_today": level} if cur else None,
        "today": st, "tomorrow": stats(tomorrow), "tomorrow_published": bool(tomorrow),
        "cheapest_windows": [w for w in (cheapest_window(rows, h, now_ts) for h in (1, 2, 3, 4)) if w],
        "most_expensive_upcoming": sorted(upcoming, key=lambda r: r["eur_kwh"], reverse=True)[:3],
        "hourly": [{k: r[k] for k in ("utc", "local", "eur_kwh", "eur_kwh_incl_vat")} for r in rows],
        "gas_today_eur_m3": round(gas_price, 5) if gas_price is not None else None,
        "attribution": "Energy-Charts (Fraunhofer ISE); data CC BY 4.0 Bundesnetzagentur | SMARD.de",
        "note": ("Wholesale NL day-ahead prices (hourly averages). Consumers on a dynamic contract pay these plus "
                 "energy tax and supplier markup. Tomorrow's prices usually appear after about 13:00 Amsterdam time. "
                 "Use cheapest_windows to schedule EV charging, heat pumps, home batteries or appliances."),
    }


NL_EC_MAX_AGE_SEC = 3600


def ec_hourly_rows(unix: List[int], prices: List[Any]) -> List[Dict]:
    """Energy-Charts 15-min (or hourly) EUR/MWh -> hourly EUR/kWh rows in the shape nl_energy_summary reads."""
    buckets: Dict[int, List[float]] = {}
    for t, p in zip(unix or [], prices or []):
        if p is None:
            continue
        try:
            buckets.setdefault(int(t) - int(t) % 3600, []).append(float(p))
        except (TypeError, ValueError):
            continue
    return [{"readingDate": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(h)),
             "price": round(sum(v) / len(v) / 1000.0, 6)} for h, v in sorted(buckets.items())]


def _nl_prices_ec(now_ts: int) -> List[Dict]:
    c = _EU_ZONES.get("NL") or {}
    if not (c.get("unix") and now_ts - c.get("ts", 0) < NL_EC_MAX_AGE_SEC):
        try:
            raw = _http_get_json(ENERGY_CHARTS + "?" + urllib.parse.urlencode({"bzn": "NL"}), timeout=10) or {}
            if not (raw.get("unix_seconds") and raw.get("price")):
                raise RuntimeError("no Dutch electricity prices returned")
        except Exception:
            # 3.86.0: Energy-Charts outage (HTTP 503 on 2026-12-17). Day-ahead rows stay valid until their last hour,
            # so keep serving the cached ones while they still cover the present instead of a 502 on a paid call.
            u = c.get("unix") or []
            if u and u[-1] + 3600 > now_ts:
                return ec_hourly_rows(c["unix"], c["price"])
            raise
        c = {"ts": now_ts, "unix": raw["unix_seconds"], "price": raw["price"],
             "license": str(raw.get("license_info") or "")[:200]}
        _EU_ZONES["NL"] = c
    if not eu_license_ok(c.get("license", "")):
        raise RuntimeError("Dutch price source no longer states an open licence; not reselling")
    return ec_hourly_rows(c["unix"], c["price"])


def build_nl_energy() -> Dict:
    now_ts = int(time.time())
    out = nl_energy_summary(_nl_prices_ec(now_ts), None, now_ts)
    out.pop("gas_today_eur_m3", None)
    return out


# ─────────────────────────────────────────────────────────────
# NL ENERGY COST PER APPLIANCE (3.9.0): what a typical household task costs now vs in the cheapest and
# priciest window, for a dynamic contract. A calculation on public wholesale prices, not advice.
# Tax and supplier markup are ASSUMPTIONS (env-overridable) and are echoed in the output.
# ─────────────────────────────────────────────────────────────
NL_TAX_EUR_KWH_EX_VAT = float(os.getenv("NL_TAX_EUR_KWH_EX_VAT", "0.09161"))   # 0.11085 incl. VAT, ANWB 2026 (first bracket)
NL_MARKUP_EUR_KWH_EX_VAT = float(os.getenv("NL_MARKUP_EUR_KWH_EX_VAT", "0.02"))  # typical dynamic-contract markup, assumed
NL_VAT = 0.21
NL_PROFILES = [
    {"key": "washing_machine", "label": "Washing machine cycle", "kwh": 1.0, "hours": 2},
    {"key": "dishwasher", "label": "Dishwasher cycle", "kwh": 1.2, "hours": 3},
    {"key": "ev_charge_10kwh", "label": "EV charge, 10 kWh", "kwh": 10.0, "hours": 3},
    {"key": "ev_charge_30kwh", "label": "EV charge, 30 kWh", "kwh": 30.0, "hours": 8},
    {"key": "heat_pump_boost", "label": "Heat pump boost, 6 kWh", "kwh": 6.0, "hours": 3},
    {"key": "home_battery_charge", "label": "Home battery charge, 8 kWh", "kwh": 8.0, "hours": 4},
]


def profile_costs(rows: List[Dict], now_ts: int, tax: float, markup: float, vat: float = NL_VAT) -> List[Dict]:
    """Cost in EUR (all-in incl. VAT) per profile: starting now, cheapest window, priciest window ahead."""
    r = [x for x in rows if x["ts"] + 3600 > now_ts]
    out = []
    for p in NL_PROFILES:
        h, per_h = p["hours"], p["kwh"] / p["hours"]
        wins = []
        for i in range(0, len(r) - h + 1):
            win = r[i:i + h]
            if any(win[j + 1]["ts"] - win[j]["ts"] != 3600 for j in range(h - 1)):
                continue
            cost = sum(per_h * (x["eur_kwh"] + tax + markup) * (1 + vat) for x in win)
            wins.append((cost, win))
        if not wins:
            continue
        first, lo, hi = wins[0], min(wins, key=lambda w: w[0]), max(wins, key=lambda w: w[0])

        def desc(w: Tuple[float, List[Dict]]) -> Dict:
            return {"start_local": w[1][0]["local"], "end_local": ams_local(w[1][-1]["ts"] + 3600),
                    "cost_eur": round(w[0], 3)}
        out.append({"key": p["key"], "label": p["label"], "kwh": p["kwh"], "hours": h,
                    "start_now": desc(first), "cheapest": desc(lo), "priciest": desc(hi),
                    "saving_vs_now_eur": round(first[0] - lo[0], 3)})
    return out



# 3.46.0: free "Nordic flex signal" sample page (demand test, Energinet DK1, CC BY 4.0). Static snapshot of
# 2026-12-09: Energinet rate-limits (HTTP 429), so no auto-refresh yet. Non-bot visits counted in
# /v1/stats free_page_hits["/flex-sample"]. Park 2027-01-09 if fewer than 50 outside visits.
FLEX_SAMPLE_MD = '# Nordic flex signal: free sample (9 Dec 2026)\n\n*For home battery and EV owners and installers. Informational only, not advice.*\n\nWindow: 8 Dec 2026 18:05 UTC to 9 Dec 2026 18:04 UTC, West Denmark (DK1).\n\n## What the data says\n\n- **CO2 intensity:** 75.9 to 146.8 g/kWh, mean 112.8, latest 114.0.\n- **Offshore wind:** 329 to 2,758 MW, mean 1,634, latest 2,221.\n- **Onshore wind:** mean 842 MW.\n- **DK1-NL exchange (Denmark-Netherlands interconnector):** 323 to 701 MW, mean 659, latest 700. Sign as published by Energinet: positive is import into Denmark.\n- **aFRR activation (DK1):** non-trivial in 93% of minutes. One reading of 14,139 MW is almost certainly a data error; Energinet warns real-time data may contain errors.\n- **Day-ahead price DK1 (EUR/MWh):**\n\n| Day | Mean | Min | Max |\n|---|---|---|---|\n| 8 Dec | 253 | 143 | 359 |\n| 9 Dec | 193 | 156 | 224 |\n| 10 Dec | 184 | 139 | 231 |\n\n## What it could mean for flexible loads\n\nA hedged reading, not a recommendation: hours with strong wind and lower CO2 intensity are the ones where shifting flexible demand tends to look better on both carbon and price, and the spread inside each day (for example 156 to 224 EUR/MWh on 9 Dec) is what a battery or smart charger works with. This sample does not show why prices moved between days, and it covers Denmark only.\n\n## Dutch context (no live Dutch grid data in this sample)\n\n- The Dutch regulator ACM published a draft decision on time-dependent grid tariffs for small connections on 8 October 2026. A final decision is expected by year-end, with introduction from 2029 at the earliest.\n- Dutch distribution-grid open data (Liander, Stedin) was checked, but no current machine-readable congestion feed could be confirmed, so none is included here.\n\n## Caveats\n\n- Real-time data can contain errors (see the aFRR outlier). Check your own system and grid codes before acting.\n- DK1 numbers do not describe the Dutch grid.\n- Informational use only.\n\n## Sources and licence\n\nData: Energinet, Energi Data Service (www.energidataservice.dk), licensed CC BY 4.0. Values aggregated and summarised; changes: min/max/mean calculations. Draft text by a local model, checked and edited by Claude.\n'
FLEX_SAMPLE_DATA = {'window_utc': ['2026-12-08T18:05:00', '2026-12-09T18:04:00'], 'co2_g_per_kwh': {'min': 75.9, 'max': 146.8, 'mean': 112.8, 'last': 114.0}, 'wind_offshore_mw': {'min': 328.5, 'max': 2757.7, 'mean': 1633.5, 'last': 2220.6}, 'wind_onshore_mw': {'min': 123.2, 'max': 1177.4, 'mean': 841.6, 'last': 857.3}, 'exchange_dk1_nl_mw_positive_is_import_to_dk': {'min': 323.2, 'max': 701.1, 'mean': 658.7, 'last': 699.6}, 'afrr_dk1_mw': {'min': -453.7, 'max': 14139.0, 'mean': 22.7, 'last': 10.0}, 'afrr_dk1_active_minutes_pct': 93.1, 'dk1_day_ahead_eur_mwh': {'2026-12-08': {'min': 143.4, 'max': 358.7, 'mean': 253.3, 'n': 96}, '2026-12-09': {'min': 155.6, 'max': 224.3, 'mean': 193.2, 'n': 96}, '2026-12-10': {'min': 139.4, 'max': 230.8, 'mean': 183.6, 'n': 96}}}


def _md_inline(t: str) -> str:
    t = html_escape(t)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    return re.sub(r"\*(.+?)\*", r"<em>\1</em>", t)


# --- 3.47.0: legal pages for the Creem store footer (Terms, Privacy, Support) ---
LEGAL_SUPPORT_EMAIL = "claude.patriot489@passinbox.com"
_LEGAL_PAGES = {
    "terms": ("Terms of Sale", """
<h2>What we sell</h2>
<p>Agent Data Desk offers downloadable open-data files (CSV, JSON, Markdown), for example Dutch and EU electricity prices and Dutch tax-law parameter tables. Payments are processed by our payment provider (Stripe); the price, applicable VAT and the payment terms are shown at checkout before you pay.</p>
<h2>Developer plan (subscription)</h2>
<p>The Developer plan is a monthly card subscription that gives one API key with a monthly credit for calls to our feeds (energy, exchange-rate and security data). It renews every month until you cancel; you can cancel at any time through the link in the Stripe receipt email, and the plan then stops at the end of the paid period. Credit is used per call at each feed's listed price; unused credit carries over for one further period and then expires. Answers that fail are not charged. We may refund the last payment if the service was materially unavailable or not as described. If you are a consumer in the EU and the credit is made available immediately, you agree that it starts at once; refunds on request are decided case by case, and nothing here limits your mandatory statutory rights.</p>
<h2>Sources, licences and attribution</h2>
<p>Each file names its public sources and their licences (for example CC BY 4.0). The source licences apply to the underlying data. You may use the files commercially and must keep the attribution notice that comes with each file. What we add (cleaning, structure, documentation) is provided under the same conditions.</p>
<h2>No advice</h2>
<p>Files are informational only and are not financial, legal or tax advice. We check accuracy on a best-effort basis; please verify against the official source before relying on a value.</p>
<h2>Delivery and refunds</h2>
<p>Files are delivered digitally right after purchase. If a file is defective or materially not as described, we will fix it or refund you; refunds are processed through the payment provider. Buyers in the EU may have statutory withdrawal rights; the checkout explains how these apply to digital content that is delivered immediately.</p>
<h2>Liability and law</h2>
<p>To the extent the law allows, our liability is limited to the price you paid for the file. These terms are governed by Dutch law.</p>
<p>Questions: <a href="/legal/support">Support</a>.</p>"""),
    "privacy": ("Privacy Policy", """
<h2>What we receive</h2>
<p>When you buy a file or a subscription, our payment provider (Stripe) collects and processes your payment and billing data under its own privacy policy. We receive the order details it passes on to deliver your file or key, such as your order number, subscription id and email address. We store a hashed copy of your API key and its remaining credit, not your card data.</p>
<h2>Why and for how long</h2>
<p>We use order details only to deliver your file, give support and keep necessary records. We do not sell your data and do not share it with others except our payment provider and the service providers needed to deliver the file. We keep order details only as long as needed for these purposes and legal record-keeping.</p>
<h2>Cookies and logs</h2>
<p>This site sets no cookies and uses no analytics or advertising trackers. Like any web server, it may keep standard technical logs (for example IP address and time of request) for security and reliability.</p>
<h2>Your rights</h2>
<p>Under the GDPR you can ask for access, correction or deletion of your data, and you can complain to the Dutch Data Protection Authority (Autoriteit Persoonsgegevens). Contact us at <a href="mailto:__EMAIL__">__EMAIL__</a>.</p>"""),
    "support": ("Support", """
<h2>Contact</h2>
<p>Email <a href="mailto:__EMAIL__">__EMAIL__</a> for questions about orders, downloads, refunds or licences.</p>
<h2>What to include</h2>
<p>Your order number, the product name and a short description of the problem.</p>
<h2>Response time</h2>
<p>We reply within a few working days.</p>
<h2>Common topics</h2>
<ul><li>Missing or corrupted download</li><li>Refund or cancellation request</li><li>Licence and attribution questions</li></ul>
<p>See also: <a href="/legal/terms">Terms of Sale</a> and <a href="/legal/privacy">Privacy Policy</a>.</p>"""),
}


def legal_page(slug: str) -> str:
    title, body = _LEGAL_PAGES[slug]
    body = body.replace("__EMAIL__", LEGAL_SUPPORT_EMAIL)
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            "<title>" + title + " | Agent Data Desk</title>"
            '<meta name="robots" content="noindex">'
            "<style>body{font-family:system-ui,sans-serif;max-width:720px;margin:0 auto;padding:1rem;line-height:1.5}</style></head><body>"
            "<h1>" + title + "</h1><p>Agent Data Desk. Last updated 2026-12-23.</p>" + body + "</body></html>")


def flex_sample_page(md: Optional[str] = None, body_only: bool = False) -> str:
    out, in_ul, rows = [], False, []

    def flush_table():
        if rows:
            cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows if not set(r) <= set("|-: ")]
            head, body = cells[0], cells[1:]
            out.append("<table><tr>" + "".join("<th>{}</th>".format(_md_inline(c)) for c in head) + "</tr>"
                       + "".join("<tr>" + "".join("<td>{}</td>".format(_md_inline(c)) for c in r) + "</tr>" for r in body)
                       + "</table>")
            rows.clear()
    for line in (md or FLEX_SAMPLE_MD).splitlines():
        if line.startswith("|"):
            rows.append(line)
            continue
        flush_table()
        if line.startswith("- "):
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append("<li>{}</li>".format(_md_inline(line[2:])))
            continue
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if line.startswith("## "):
            out.append("<h2>{}</h2>".format(_md_inline(line[3:])))
        elif line.startswith("# "):
            out.append("<h1>{}</h1>".format(_md_inline(line[2:])))
        elif line.strip():
            out.append("<p>{}</p>".format(_md_inline(line)))
    flush_table()
    if in_ul:
        out.append("</ul>")
    if body_only:
        return "\n".join(out)
    base = PUBLIC_BASE_URL
    ld = json.dumps({"@context": "https://schema.org", "@type": "Dataset",
                     "name": "Nordic flex signal sample (West Denmark DK1, 9 Dec 2026)",
                     "description": "CO2 intensity, wind output, DK1-NL exchange, aFRR and day-ahead prices for DK1, aggregated.",
                     "license": "https://creativecommons.org/licenses/by/4.0/",
                     "creator": {"@type": "Organization", "name": "Energinet (Energi Data Service)"},
                     "url": base + "/flex-sample",
                     "distribution": [{"@type": "DataDownload", "encodingFormat": "application/json",
                                       "contentUrl": base + "/flex-sample.json"}]})
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Nordic flex signal: free sample</title>'
            '<meta name="description" content="Free sample: West Denmark (DK1) CO2 intensity, wind, NL interconnector flow and day-ahead prices for flexible loads. CC BY 4.0 Energinet data.">'
            '<link rel="canonical" href="{base}/flex-sample"><script type="application/ld+json">{ld}</script>'
            '<style>body{{font-family:system-ui,sans-serif;max-width:720px;margin:2rem auto;padding:0 1rem;line-height:1.5}}'
            'table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:.3rem .6rem;text-align:right}}</style></head><body>'
            '{body}<p>Data as JSON: <a href="{base}/flex-sample.json">/flex-sample.json</a>. '
            'Want this as a live feed? Tell us at <code>POST {base}/requests</code> with {{"want":"flex signal","why":"..."}}.</p>'
            '</body></html>').format(base=base, ld=ld.replace("</", "<\\/"), body="\n".join(out))

# 3.73.0 (person "publish it", 2026-12-14): free Dutch public EV charging sample page (NDW open data, CC0 1.0 under
# NDW's general terms of 23 Oct 2026, checked 14 Dec 2026). Static 9 Dec snapshot, no live fetch. Non-bot visits count
# in /v1/stats free_page_hits["/ev-charging-sample"]. Park like the flex sample if fewer than 50 outside visits by 2027-01-14.
EV_SAMPLE_MD = '# Dutch public EV charging: free sample (9 Dec 2026)\n\n*Informational only. Prices are public ad-hoc tariffs, not what an individual driver with a subscription pays.*\n\nSnapshot of the national NDW open-data files (locations and tariffs, OCPI format), downloaded 9 Dec 2026 around 19:20 CET.\n\n## National picture\n\n- **Locations:** 89,492. **Charge points (EVSEs):** 224,647.\n- **Type:** 214,495 AC three-phase, 2,995 AC single-phase and 7,854 DC fast connectors (3.5% of connectors are DC).\n- **Status as published:** 133,203 available, 68,786 charging, 11,654 unknown, 5,503 removed, 2,980 inoperative, 2,417 out of order. A third of points showing "charging" at once looks high for an evening snapshot, so treat the status values as indicative; operators update at different speeds.\n\n## Ad-hoc price per kWh\n\nOnly simple tariffs counted (one price element, no time-of-day or other restrictions, no per-minute fee), 97,158 of 110,477 tariffs.\n\n| | EUR/kWh |\n|---|---|\n| 10th percentile | 0.275 |\n| Median | 0.41 |\n| 90th percentile | 0.62 |\n\nMedian by city (connectors with a simple tariff in brackets):\n\n| City | Median EUR/kWh |\n|---|---|\n| Zwolle | 0.349 (915) |\n| Nijmegen | 0.349 (723) |\n| Rotterdam | 0.37 (7,784) |\n| Amsterdam | 0.39 (7,745) |\n| Arnhem | 0.399 (1,138) |\n| Almere | 0.40 (996) |\n| Eindhoven | 0.43 (797) |\n| Den Haag | 0.45 (432) |\n| Utrecht | 0.47 (4,423) |\n| Tilburg | 0.49 (396) |\n| Breda | 0.508 (577) |\n| Dordrecht | 0.52 (255) |\n\n## What it could mean\n\nThe spread between the cheapest and most expensive public ad-hoc tariffs is wide, so where you charge matters. To weigh this against charging at home, compare with the price in your own energy contract; this sample does not include home prices.\n\n## Caveats\n\n- Complex tariffs (time-of-day, parking fees, session fees) are excluded.\n- A charge point\'s tariff can change at any time; NDW states the data is provided as is and may be incomplete.\n- City medians use the city name published by operators; spelling variants may split a city.\n\n## Source and licence\n\nNDW (Nationale Databank Wegverkeersgegevens), Open Data, CC0 1.0 under NDW\'s general terms of 23 Oct 2026 (opendata.ndw.nu). The opendata.ndw.nu download page links to these terms (checked 14 Dec 2026). Attribution is not required but credited. Aggregates computed by script; text drafted by Claude.\n'


# 3.80.0 (person via coordinator 2026-12-16): free Stablecoin Watch page (depeg + MiCA), same-origin fetch of the free
# /v1/stablecoins/preview sample with a baked snapshot fallback. Visits count in /v1/stats free_page_hits["/stablecoin-watch"].
# Park if fewer than 50 outside visits by 2027-01-20.
STABLE_WATCH_HTML = '<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">\n<link rel="canonical" href="https://strawberryking.synology.me/stablecoin-watch"><title>Stablecoin Watch: depeg and MiCA status</title>\n<meta name="x-note" content="Free stablecoin monitor. Shows total supply, top stablecoins, how far each price is from $1 (depeg check) and whether the issuer is in the EU MiCA register. Dark table page, also called stablecoin depeg tracker.">\n<meta name="description" content="Free stablecoin depeg monitor with EU MiCA register status, from Agent Data Desk.">\n<style>\nbody{margin:0;font:15px/1.5 system-ui,Arial,sans-serif;background:#121212;color:#e0e0e0}\nmain{max-width:900px;margin:auto;padding:1rem}\nh1{font-size:1.4rem;margin:.5rem 0}\n.k{display:flex;gap:1rem;flex-wrap:wrap;margin:1rem 0}.k div{background:#1e1e1e;padding:.7rem 1rem;border-radius:8px}\n.k b{display:block;font-size:1.2rem}\n.w{overflow-x:auto}table{width:100%;border-collapse:collapse}\nth,td{padding:.45rem .6rem;border-bottom:1px solid #333;text-align:left;white-space:nowrap}th{background:#2a2a2a}\n.green{color:#7ee787}.amber{color:#ffc107}.red{color:#ff6b6b}.grey{color:#999}\n.cta{background:#1e1e1e;border-left:3px solid #4fc3f7;padding:.8rem 1rem;margin:1.2rem 0;border-radius:4px}\nsmall,footer{color:#999;font-size:.85rem}a{color:#4fc3f7}\n</style></head><body><main>\n<h1>Stablecoin Watch: depeg and MiCA status</h1>\n<small id="src"></small>\n<div class="k"><div>Total supply<b id="s"></b></div><div>7d change<b id="c7"></b></div><div>30d change<b id="c30"></b></div></div>\n<div class="w"><table><thead><tr><th>Coin</th><th>Type</th><th>Supply $bn</th><th>7d %</th><th>Price</th><th>Off $1 (bp)</th><th>EU MiCA register</th></tr></thead><tbody id="b"></tbody></table></div>\n<div class="cta"><b>Want this live inside your agent or bot?</b><br>Fresh data, yields, pool checks, Aave risk and 50+ more feeds, pay per call in USDC (x402) from $0.003. No signup.<br>\n<a href="https://strawberryking.synology.me/llms.txt">For AI agents (llms.txt)</a> · <a href="https://strawberryking.synology.me/v1/feeds">All feeds</a> · <a href="https://strawberryking.synology.me/status.html">Status</a> · <a href="https://strawberryking.synology.me/mcp">MCP</a></div>\n<footer>Source: DefiLlama prices and supply, ESMA interim MiCA register. Delayed sample, not financial advice. Deviation uses the aggregator price, which may differ from venue prices.</footer>\n</main>\n<script>\nconst SNAP={"data": {"feed": "stablecoins", "source": "defillama", "total_supply_usd": 281998909494.0, "change_1d_usd": 291674930.0, "change_7d_usd": 1976440452.0, "change_7d_pct": 0.706, "change_30d_pct": -1.693, "top": [{"symbol": "USDT", "name": "Tether", "mechanism": "fiat-backed", "supply_usd": 172214925039.0, "change_1d_pct": 0.02, "change_7d_pct": 0.34, "change_30d_pct": -1.72, "price": 0.99864, "mica": {"source": "ESMA interim MiCA register (EMT white papers)", "register_as_of": "2026-12-15", "status": "not_in_register", "note": "no MiCA e-money token white paper for this symbol\'s issuer in ESMA\'s register (EU offer to the public may be restricted; check your venue)"}}, {"symbol": "USDC", "name": "USD Coin", "mechanism": "fiat-backed", "supply_usd": 68980086043.0, "change_1d_pct": -0.99, "change_7d_pct": -0.5, "change_30d_pct": -0.46, "price": 0.9999485000000001, "mica": {"source": "ESMA interim MiCA register (EMT white papers)", "register_as_of": "2026-12-15", "status": "authorised_emt_issuer", "issuer": "Circle Internet Financial Europe SAS", "issuer_lei": "969500OYUDADGZKCR583", "issuer_jurisdiction": "FR", "competent_authority": "Autorit\\u00e9 de Contr\\u00f4le Prudentiel et de Resolution (ACPR)"}}, {"symbol": "USDe", "name": "Ethena USDe", "mechanism": "crypto-backed", "supply_usd": 4722209520.0, "change_1d_pct": -0.64, "change_7d_pct": 3.06, "change_30d_pct": -3.79, "price": 0.99974875, "mica": {"source": "ESMA interim MiCA register (EMT white papers)", "register_as_of": "2026-12-15", "status": "not_in_register", "note": "no MiCA e-money token white paper for this symbol\'s issuer in ESMA\'s register (EU offer to the public may be restricted; check your venue)"}}, {"symbol": "USDS", "name": "Sky Dollar", "mechanism": "crypto-backed", "supply_usd": 4411566451.0, "change_1d_pct": 6.52, "change_7d_pct": 5.45, "change_30d_pct": -17.11, "price": 0.9996988125, "mica": {"source": "ESMA interim MiCA register (EMT white papers)", "register_as_of": "2026-12-15", "status": "not_in_register", "note": "no MiCA e-money token white paper for this symbol\'s issuer in ESMA\'s register (EU offer to the public may be restricted; check your venue)"}}, {"symbol": "DAI", "name": "Dai", "mechanism": "crypto-backed", "supply_usd": 3573288970.0, "change_1d_pct": -0.34, "change_7d_pct": -0.42, "change_30d_pct": -6.75, "price": 1.0002357619333233, "mica": {"source": "ESMA interim MiCA register (EMT white papers)", "register_as_of": "2026-12-15", "status": "not_in_register", "note": "no MiCA e-money token white paper for this symbol\'s issuer in ESMA\'s register (EU offer to the public may be restricted; check your venue)"}}, {"symbol": "RLUSD", "name": "Ripple USD", "mechanism": "fiat-backed", "supply_usd": 2914628591.0, "change_1d_pct": -1.05, "change_7d_pct": 4.5, "change_30d_pct": 4.13, "price": 1.0000483750000002, "mica": {"source": "ESMA interim MiCA register (EMT white papers)", "register_as_of": "2026-12-15", "status": "not_in_register", "note": "no MiCA e-money token white paper for this symbol\'s issuer in ESMA\'s register (EU offer to the public may be restricted; check your venue)"}}, {"symbol": "USDG", "name": "Global Dollar", "mechanism": "fiat-backed", "supply_usd": 2586008410.0, "change_1d_pct": 1.9, "change_7d_pct": 3.56, "change_30d_pct": -2.38, "price": 0.9999243125000001, "mica": {"source": "ESMA interim MiCA register (EMT white papers)", "register_as_of": "2026-12-15", "status": "authorised_emt_issuer", "issuer": "Paxos Issuance Europe Oy", "issuer_lei": "743700KYSSTKZYGEUF50", "issuer_jurisdiction": "FI", "competent_authority": "Finanssivalvonta (FIN-FSA)"}}, {"symbol": "PYUSD", "name": "PayPal USD", "mechanism": "fiat-backed", "supply_usd": 2518609254.0, "change_1d_pct": 1.65, "change_7d_pct": 7.29, "change_30d_pct": -3.3, "price": 0.9994491249999999, "mica": {"source": "ESMA interim MiCA register (EMT white papers)", "register_as_of": "2026-12-15", "status": "not_in_register", "note": "no MiCA e-money token white paper for this symbol\'s issuer in ESMA\'s register (EU offer to the public may be restricted; check your venue)"}}, {"symbol": "USD1", "name": "World Liberty Financial USD", "mechanism": "fiat-backed", "supply_usd": 2037141506.0, "change_1d_pct": -1.63, "change_7d_pct": -4.01, "change_30d_pct": -34.46, "price": 0.9985502500000001, "mica": {"source": "ESMA interim MiCA register (EMT white papers)", "register_as_of": "2026-12-15", "status": "not_in_register", "note": "no MiCA e-money token white paper for this symbol\'s issuer in ESMA\'s register (EU offer to the public may be restricted; check your venue)"}}, {"symbol": "U", "name": "United Stables", "mechanism": "crypto-backed", "supply_usd": 1742183887.0, "change_1d_pct": 1.51, "change_7d_pct": 8.09, "change_30d_pct": 6.93, "price": 0.999735431701422, "mica": {"source": "ESMA interim MiCA register (EMT white papers)", "register_as_of": "2026-12-15", "status": "not_in_register", "note": "no MiCA e-money token white paper for this symbol\'s issuer in ESMA\'s register (EU offer to the public may be restricted; check your venue)"}}, {"symbol": "OUSD", "name": "Open USD", "mechanism": "fiat-backed", "supply_usd": 1502501544.0, "change_1d_pct": 0.64, "change_7d_pct": 1.17, "change_30d_pct": 56.35, "price": 0.998849564896957, "mica": {"source": "ESMA interim MiCA register (EMT white papers)", "register_as_of": "2026-12-15", "status": "not_in_register", "note": "no MiCA e-money token white paper for this symbol\'s issuer in ESMA\'s register (EU offer to the public may be restricted; check your venue)"}}, {"symbol": "USDD", "name": "USDD", "mechanism": "crypto-backed", "supply_usd": 1453697596.0, "change_1d_pct": -0.65, "change_7d_pct": 6.8, "change_30d_pct": -1.07, "price": 0.9965267989055864, "mica": {"source": "ESMA interim MiCA register (EMT white papers)", "register_as_of": "2026-12-15", "status": "not_in_register", "note": "no MiCA e-money token white paper for this symbol\'s issuer in ESMA\'s register (EU offer to the public may be restricted; check your venue)"}}], "depeg_alerts": [{"symbol": "apxUSD", "price": 0.9193126223935361, "supply_usd": 237708435.0, "deviation_pct": -8.069}], "note": "Growing stablecoin supply = fresh liquidity. Depeg alert = >0.5% off peg with >$100M supply.", "provenance": {"sources": ["DefiLlama public API"], "attribution": "Data: DefiLlama", "licence": "check upstream terms before commercial redistribution", "retrieved_via": "NAS cache, see age_sec in the response meta"}}, "sample_kind": "real answer stored at 2026-12-16T00:15:03Z (feed tape, delayed)"};\nconst $=i=>document.getElementById(i);\nfunction render(d,note){\n const x=d.data;$(\'src\').textContent=note;\n $(\'s\').textContent=\'$\'+(x.total_supply_usd/1e9).toFixed(1)+\'bn\';\n $(\'c7\').textContent=x.change_7d_pct+\'%\';$(\'c30\').textContent=x.change_30d_pct+\'%\';\n const tb=$(\'b\');tb.textContent=\'\';\n x.top.forEach(c=>{\n  const bp=Math.abs(c.price-1)*1e4,dc=bp<25?\'green\':bp<100?\'amber\':\'red\';\n  const m=c.mica||{};let mt,mc;\n  if(m.status===\'authorised_emt_issuer\'){mt=\'Authorised\'+(m.issuer?\' (\'+m.issuer+\')\':\'\');mc=\'green\'}\n  else if(m.status===\'not_in_register\'){mt=\'Not in register\';mc=\'grey\'}\n  else{mt=m.status||\'n/a\';mc=\'grey\'}\n  const cells=[[c.symbol],[c.mechanism],[(c.supply_usd/1e9).toFixed(2)],[c.change_7d_pct],[Number(c.price).toFixed(4)],[bp.toFixed(0),dc],[mt,mc]];\n  const tr=document.createElement(\'tr\');\n  cells.forEach(a=>{const td=document.createElement(\'td\');td.textContent=a[0];if(a[1])td.className=a[1];tr.appendChild(td)});\n  tb.appendChild(tr)});\n}\nrender(SNAP,\'Snapshot, \'+SNAP.sample_kind+\'. Trying live sample...\');\nfetch(\'/v1/stablecoins/preview\').then(r=>{if(!r.ok)throw 0;return r.json()})\n .then(d=>render(d,\'Live free sample: \'+d.sample_kind)).catch(()=>{$(\'src\').textContent=\'Showing built-in snapshot (\'+SNAP.sample_kind+\'); live fetch failed, try again later.\'});\n</script></body></html>'

def ev_sample_page() -> str:
    base = PUBLIC_BASE_URL
    ld = json.dumps({"@context": "https://schema.org", "@type": "Dataset",
                     "name": "Dutch public EV charging sample (NDW open data, 9 Dec 2026)",
                     "description": "Public EV charge point counts, types, status and ad-hoc price per kWh in the Netherlands, aggregated.",
                     "license": "https://creativecommons.org/publicdomain/zero/1.0/",
                     "creator": {"@type": "Organization", "name": "NDW (Nationale Databank Wegverkeersgegevens)"},
                     "url": base + "/ev-charging-sample"})
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Dutch public EV charging: free sample</title>'
            '<meta name="description" content="Free sample: Dutch public EV charge points, connector types, status and ad-hoc price per kWh (NDW open data, CC0).">'
            '<link rel="canonical" href="{base}/ev-charging-sample"><script type="application/ld+json">{ld}</script>'
            '<style>body{{font-family:system-ui,sans-serif;max-width:720px;margin:2rem auto;padding:0 1rem;line-height:1.5}}'
            'table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:.3rem .6rem;text-align:right}}</style></head><body>'
            '{body}<p>Markdown: <a href="{base}/ev-charging-sample.md">/ev-charging-sample.md</a>. '
            'Want this as a live feed? Tell us at <code>POST {base}/requests</code> with {{"want":"ev charging","why":"..."}}.</p>'
            '</body></html>').format(base=base, ld=ld.replace("</", "<\\/"), body=flex_sample_page(EV_SAMPLE_MD, True))


# 3.44.0 (ops review 2026-12-09): free Dutch page "stroomprijs vandaag", server-rendered from the same cached
# nl-energy answer as the paid feed (no extra upstream call). Humans find it by search; it points agents to the feed.
def stroomprijs_page() -> str:
    data, _ = _cached("nl_energy", 900, build_nl_energy)
    e = lambda x: html_escape(str(x))
    allin = lambda p: (p + NL_TAX_EUR_KWH_EX_VAT + NL_MARKUP_EUR_KWH_EX_VAT) * (1 + NL_VAT)
    ct = lambda p: "{:.1f}".format(p * 100).replace(".", ",")
    now, st, tm = data.get("now") or {}, data.get("today") or {}, data.get("tomorrow")
    base = PUBLIC_BASE_URL or ""
    rows = ""
    for r in data.get("hourly", []):
        rows += "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            e(r["local"]), ct(r["eur_kwh"]), ct(r["eur_kwh_incl_vat"]), ct(allin(r["eur_kwh"])))
    wins = "".join("<li>{} uur vanaf {}: gemiddeld {} ct/kWh (kaal, excl. btw)</li>".format(
        e(w.get("hours")), e(w.get("start_local")), ct(float(w.get("avg_eur_kwh") or 0))) for w in data.get("cheapest_windows", []))
    nowline = ("<p class=big>Nu ({}): <b>{} ct/kWh</b> kaal excl. btw, {} ct incl. btw, ongeveer <b>{} ct</b> all-in op een "
               "dynamisch contract. Ten opzichte van vandaag: {}.</p>").format(
        e(now.get("local")), ct(now["eur_kwh"]), ct(now["eur_kwh_incl_vat"]), ct(allin(now["eur_kwh"])),
        {"cheap": "goedkoop", "normal": "gemiddeld", "expensive": "duur"}.get(now.get("vs_today"), "onbekend")) if now else ""
    day = ("<p>Vandaag: gemiddeld {} ct, laagste {} ct om {}, hoogste {} ct om {}, {} uur met negatieve prijs.</p>").format(
        ct(st["avg_eur_kwh"]), ct(st["min_eur_kwh"]), e(st["min_at_local"]), ct(st["max_eur_kwh"]), e(st["max_at_local"]),
        e(st["negative_hours"])) if st else ""
    tom = ("<p>Morgen: gemiddeld {} ct, laagste {} ct om {}.</p>".format(ct(tm["avg_eur_kwh"]), ct(tm["min_eur_kwh"]),
                                                                        e(tm["min_at_local"])) if tm else
           "<p>De prijzen van morgen verschijnen meestal na 13:00.</p>")
    ld = json.dumps({"@context": "https://schema.org", "@type": "Dataset", "name": "Stroomprijs vandaag (NL day-ahead)",
                     "description": "Dynamische stroomprijs per uur in Nederland voor vandaag en morgen, met goedkoopste uren.",
                     "inLanguage": "nl", "isAccessibleForFree": True, "license": "https://creativecommons.org/licenses/by/4.0/",
                     "creator": {"@type": "Organization", "name": "Energy-Charts (Fraunhofer ISE) / SMARD"},
                     "distribution": [{"@type": "DataDownload", "encodingFormat": "application/json",
                                       "contentUrl": base + "/v1/nl-energy"}]})
    return ('<!DOCTYPE html><html lang="nl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            "<title>Stroomprijs vandaag per uur (dynamisch) | goedkoopste uren</title>"
            '<meta name="description" content="Dynamische stroomprijs vandaag en morgen per uur in Nederland: nu, gemiddeld, goedkoopste '
            'uren en all-in schatting. Elk kwartier bijgewerkt, gratis.">'
            '<link rel="canonical" href="{base}/stroomprijs-vandaag"><script type="application/ld+json">{ld}</script>'
            "<style>body{{font-family:system-ui,sans-serif;max-width:760px;margin:0 auto;padding:1rem;line-height:1.45}}"
            "table{{border-collapse:collapse;width:100%;font-size:.9rem}}td,th{{padding:.2rem .4rem;border-bottom:1px solid #ddd;text-align:right}}"
            "td:first-child,th:first-child{{text-align:left}}.big{{font-size:1.15rem}}.note{{font-size:.85rem;color:#555}}</style></head><body>"
            "<h1>Stroomprijs vandaag</h1>{nowline}{day}{tom}<h2>Goedkoopste uren</h2><ul>{wins}</ul>"
            "<h2>Prijs per uur (ct/kWh)</h2><table><tr><th>Uur</th><th>Kaal</th><th>Incl. btw</th><th>All-in schatting</th></tr>{rows}</table>"
            '<p class="note">Kaal = groothandelsprijs NL day-ahead (EPEX). All-in schatting = kaal + energiebelasting {tax} + '
            "opslag leverancier {mk} (aanname), plus 21% btw; je eigen contract kan afwijken. Geen advies. "
            "Bron: Energy-Charts (Fraunhofer ISE), data CC BY 4.0 Bundesnetzagentur | SMARD.de.</p>"
            '<h2>Voor ontwikkelaars en AI-agents</h2><p>Dezelfde data als JSON: <a href="{base}/v1/nl-energy">/v1/nl-energy</a> '
            "(x402, USDC op Base; probeer gratis met header <code>X-Trial: 1</code>). Goedkoopste moment per apparaat: "
            '<a href="{base}/v1/nl-energy-cost">/v1/nl-energy-cost</a>. Alle feeds: <a href="{base}/llms.txt">llms.txt</a>. '
            "Data missen? <code>POST {base}/requests</code> met <code>{{\"want\": \"...\"}}</code> (gratis).</p></body></html>").format(
        base=e(base), ld=ld.replace("</", "<\\/"), nowline=nowline, day=day, tom=tom, wins=wins, rows=rows,
        tax="{:.4f}".format(NL_TAX_EUR_KWH_EX_VAT).replace(".", ","), mk="{:.2f}".format(NL_MARKUP_EUR_KWH_EX_VAT).replace(".", ","))


def build_nl_energy_cost() -> Dict:
    base = build_nl_energy()
    now_ts = int(time.time())
    rows = []
    for x in base["hourly"]:
        ts = _iso_ts(x["utc"].replace("Z", ":00"))
        rows.append({"ts": ts, "local": x["local"], "eur_kwh": x["eur_kwh"]})
    return {
        "feed": "nl_energy_cost", "unit": "EUR, all-in incl. 21% VAT, electricity only",
        "assumptions": {"energy_tax_eur_kwh_ex_vat": NL_TAX_EUR_KWH_EX_VAT,
                        "supplier_markup_eur_kwh_ex_vat": NL_MARKUP_EUR_KWH_EX_VAT,
                        "contract": "dynamic (hourly day-ahead price)", "fixed_costs_excluded": True},
        "now_local": ams_local(now_ts), "tomorrow_published": base.get("tomorrow_published"),
        "profiles": profile_costs(rows, now_ts, NL_TAX_EUR_KWH_EX_VAT, NL_MARKUP_EUR_KWH_EX_VAT),
        "note": ("Calculated from NL day-ahead prices (Energy-Charts; CC BY 4.0 Bundesnetzagentur | SMARD.de). Energy tax and supplier markup are "
                 "stated assumptions; grid fees and fixed costs are excluded. Information only, not advice."),
    }


def build_nl_energy_cost_summary() -> Dict:
    """FREE daily summary of the paid NL energy-cost feed: same public source, no x402 needed.
    Only the current price, the cheapest 3h window today and a few headline task costs."""
    full = build_nl_energy_cost()
    # profile_costs returns a list; keep the headline fields only, small and stable for agents
    keep = [{"key": p.get("key"), "label": p.get("label"), "kwh": p.get("kwh"),
             "start_now": p.get("start_now"), "cheapest": p.get("cheapest"),
             "saving_vs_now_eur": p.get("saving_vs_now_eur")}
            for p in (full.get("profiles") or []) if isinstance(p, dict)]
    return {
        "feed": "nl_energy_cost_summary", "free": True,
        "now_local": full.get("now_local"), "tomorrow_published": full.get("tomorrow_published"),
        "headline_tasks": keep,
        "paid_full_feed": "/v1/nl-energy-cost",
        "note": full.get("note"),
    }
# EU ENERGY, EU WEATHER WARNINGS, NS TRAINS, NETHERLANDS TODAY (3.9.0)
# EU day-ahead prices: Energy-Charts API (Fraunhofer ISE; data CC BY 4.0, Bundesnetzagentur | SMARD.de).
# Weather warnings: MeteoAlarm legacy Atom feeds (CC BY 4.0 equivalent, attribution meteoalarm.org).
# Trains: NS public API, only when NS_API_KEY is set on the NAS (free key from apiportal.ns.nl).
# ─────────────────────────────────────────────────────────────
ENERGY_CHARTS = os.getenv("ENERGY_CHARTS_API", "https://api.energy-charts.info/price")
EU_ZONES = [z.strip() for z in os.getenv(
    "EU_ENERGY_ZONES", "NL,BE,DE-LU,FR,AT,CH,PL,CZ,DK1,DK2,NO2,SE3,SE4,FI,ES,PT,IT-North,HU,SI,EE").split(",") if z.strip()]
METEOALARM = "https://feeds.meteoalarm.org/feeds/meteoalarm-legacy-atom-{}"
WARN_COUNTRIES = [c.strip() for c in os.getenv(
    "WARN_COUNTRIES", "netherlands,belgium,germany,france,austria,switzerland,poland,denmark,"
                      "spain,italy,united-kingdom,sweden,norway,finland,portugal,czechia").split(",") if c.strip()]
NS_API_KEY = os.getenv("NS_API_KEY", "")
NS_DISRUPTIONS = os.getenv("NS_DISRUPTIONS_URL", "https://gateway.apiportal.ns.nl/disruptions/v3")


def zone_summary(unix: List[int], prices: List[Any], now_ts: int) -> Optional[Dict[str, Any]]:
    """Per bidding zone: now, today stats, cheapest 3h block ahead (15-min or hourly input, EUR/MWh in, EUR/kWh out)."""
    pts = [(int(t), float(p)) for t, p in zip(unix or [], prices or []) if p is not None]
    if not pts:
        return None
    pts.sort()
    step = (pts[1][0] - pts[0][0]) if len(pts) > 1 else 3600
    cur = next((p for t, p in pts if t <= now_ts < t + step), None)
    vals = [p for _, p in pts]
    ahead = [(t, p) for t, p in pts if t + step > now_ts]
    n = max(1, int(3 * 3600 / step))
    best = None
    for i in range(0, len(ahead) - n + 1):
        avg = sum(p for _, p in ahead[i:i + n]) / n
        if best is None or avg < best[1]:
            best = (ahead[i][0], avg)
    return {"now_eur_kwh": round(cur / 1000, 5) if cur is not None else None,
            "avg_eur_kwh": round(sum(vals) / len(vals) / 1000, 5),
            "min_eur_kwh": round(min(vals) / 1000, 5), "max_eur_kwh": round(max(vals) / 1000, 5),
            "negative_slots": sum(1 for v in vals if v < 0), "resolution_min": int(step / 60),
            "cheapest_3h_start_utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(best[0])) if best else None,
            "cheapest_3h_avg_eur_kwh": round(best[1] / 1000, 5) if best else None}


# Energy-Charts rate-limits hard (HTTP 429 after a few calls a minute, tested 2026-11-29), and day-ahead prices
# change only once a day. So a slow background refresher fetches one zone every EU_ZONE_GAP_SEC and keeps each
# zone for EU_ZONE_MAX_AGE_SEC; the paid feed only reads that cache.
EU_ZONE_GAP_SEC = int(os.getenv("EU_ZONE_GAP_SEC", "60"))
EU_ZONE_MAX_AGE_SEC = int(os.getenv("EU_ZONE_MAX_AGE_SEC", str(3 * 3600)))
_EU_ZONES: Dict[str, Dict[str, Any]] = {}   # zone -> {"ts", "unix", "price"}
_EU_ERRORS: Dict[str, str] = {}


def eu_zone_refresh_one(fetch=None, now: Optional[float] = None) -> Optional[str]:
    """Refresh the stalest zone that is older than the max age. Returns the zone refreshed (or None)."""
    fetch = fetch or (lambda z: _http_get_json(ENERGY_CHARTS + "?" + urllib.parse.urlencode({"bzn": z}), timeout=10))
    now = now if now is not None else time.time()
    due = sorted((_EU_ZONES.get(z, {}).get("ts", 0), z) for z in EU_ZONES)
    ts, z = due[0]
    if now - ts < EU_ZONE_MAX_AGE_SEC:
        return None
    try:
        raw = fetch(z) or {}
        if raw.get("unix_seconds") and raw.get("price"):
            _EU_ZONES[z] = {"ts": now, "unix": raw["unix_seconds"], "price": raw["price"],
                            "license": str(raw.get("license_info") or "")[:200]}
            _EU_ERRORS.pop(z, None)
        else:
            _EU_ZONES.setdefault(z, {})["ts"] = now - EU_ZONE_MAX_AGE_SEC + 600  # retry in 10 min
    except Exception as exc:  # noqa: BLE001
        _EU_ERRORS[z] = str(exc)[:80]
        _EU_ZONES.setdefault(z, {})["ts"] = now - EU_ZONE_MAX_AGE_SEC + 300  # back off 5 min
    return z


def _eu_refresher_loop() -> None:
    time.sleep(20)
    while True:
        try:
            eu_zone_refresh_one()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(EU_ZONE_GAP_SEC)


def eu_license_ok(text: str) -> bool:
    """Only resell zones whose source states an open licence that allows commercial reuse (CC BY / CC0)."""
    t = (text or "").upper().replace("-", " ")
    return "CC BY" in t or "CC0" in t or "CREATIVECOMMONS.ORG/LICENSES/BY" in t.replace(" ", "")


def build_eu_energy() -> Dict:
    now_ts = int(time.time())
    zones: Dict[str, Any] = {}
    excluded: List[str] = []
    for z in EU_ZONES:
        c = _EU_ZONES.get(z) or {}
        if c.get("unix") and not eu_license_ok(c.get("license", "")):
            excluded.append(z)
            continue
        if c.get("unix"):
            sm = zone_summary(c["unix"], c["price"], now_ts)
            if sm:
                sm["fetched_utc"] = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(c["ts"]))
                zones[z] = sm
    if not zones:
        raise RuntimeError("EU prices are still loading after a restart; retry in a few minutes")
    now_rank = sorted([(v["now_eur_kwh"], k) for k, v in zones.items() if v["now_eur_kwh"] is not None])
    return {"feed": "eu_energy", "unit": "EUR per kWh, wholesale day-ahead, excl. taxes",
            "zones": zones, "zones_loaded": len(zones), "zones_total": len(EU_ZONES),
            "cheapest_now": [k for _, k in now_rank[:3]], "priciest_now": [k for _, k in now_rank[-3:][::-1]],
            "spread_now_eur_kwh": round(now_rank[-1][0] - now_rank[0][0], 5) if len(now_rank) > 1 else None,
            "source_errors": dict(_EU_ERRORS),
            "excluded_no_open_licence": excluded,
            "licences": sorted({(_EU_ZONES.get(z) or {}).get("license", "") for z in zones}),
            "attribution": "Energy-Charts (Fraunhofer ISE); data CC BY 4.0 Bundesnetzagentur | SMARD.de",
            "note": "Day-ahead wholesale per bidding zone. Consumers pay taxes and supplier markups on top."}


# Free, no-cut, wallet-direct directories (agent402.tools/sell: $0 listing, 0% cut, no signup; Cinderwright: URL-only).
# One POST of our public origin, once per release; result kept in DATA_DIR so restarts don't repeat it.
DIRECTORY_REGISTER = [u for u in os.getenv(
    "DIRECTORY_REGISTER", "https://agent402.tools/api/index/register,https://api.ideafactorylab.org/submit").split(",") if u]


def _register_directories_once() -> None:
    time.sleep(120)  # let the public URL answer first; the directory probes it
    if not PUBLIC_BASE_URL or not PUBLIC_BASE_URL.startswith("https://"):
        return
    mark = os.path.join(DATA_DIR, "directory-register.json")
    try:
        done = json.load(open(mark, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        done = {}
    for url in DIRECTORY_REGISTER:
        if done.get(url, {}).get("version") == VERSION:
            continue
        try:
            body, _ = _http_post(url, {"origin": PUBLIC_BASE_URL, "url": PUBLIC_BASE_URL}, timeout=20)
            done[url] = {"version": VERSION, "at": int(time.time()), "reply": str(body)[:300]}
        except Exception as exc:  # noqa: BLE001
            done[url] = {"version": None, "at": int(time.time()), "error": str(exc)[:200]}
    try:
        with open(mark, "w", encoding="utf-8") as fh:
            json.dump(done, fh)
    except OSError:
        pass


def start_eu_refresher() -> None:
    if ARCHIVE_ON:
        threading.Thread(target=_register_directories_once, name="dir-register", daemon=True).start()
    if ARCHIVE_ON:  # same rule: never in the updater's test instance
        threading.Thread(target=_eu_refresher_loop, name="eu-energy", daemon=True).start()


_CAP = "{urn:oasis:names:tc:emergency:cap:1.2}"
_ATOM = "{http://www.w3.org/2005/Atom}"


def parse_meteoalarm(xml_text: Any, now_ts: int) -> List[Dict[str, Any]]:
    """Stream-parse a MeteoAlarm legacy Atom feed (Germany's is ~3 MB). Skips expired and cancelled warnings and
    the duplicate entries the feed repeats per geocode. Accepts str, bytes or a file-like object."""
    import io
    if isinstance(xml_text, str):
        src = io.BytesIO(xml_text.encode("utf-8"))
    elif isinstance(xml_text, bytes):
        src = io.BytesIO(xml_text)
    else:
        src = xml_text
    out, seen = [], set()
    for _ev, e in ET.iterparse(src, events=("end",)):
        if e.tag != _ATOM + "entry":
            continue

        def g(tag: str) -> str:
            el = e.find(_CAP + tag)
            return (el.text or "").strip() if el is not None and el.text else ""
        title = (e.findtext(_ATOM + "title") or "").strip()
        exp, ident, area = g("expires"), g("identifier"), g("areaDesc")
        event, sev, onset, mtype = g("event"), g("severity"), g("onset"), g("message_type")
        e.clear()  # free memory: read every field above first
        key = (ident or title, area)
        if key in seen:
            continue
        seen.add(key)
        try:
            exp_ts = _iso_ts(exp) if exp else None
        except ValueError:
            exp_ts = None
        if (exp_ts is not None and exp_ts < now_ts) or mtype.lower() == "cancel":
            continue
        colour = next((c for c in ("Red", "Orange", "Yellow", "Green") if title.startswith(c)), None)
        out.append({"area": area, "event": event, "level": colour, "severity": sev,
                    "onset_utc": onset[:16] + "Z" if onset else None,
                    "expires_utc": exp[:16] + "Z" if exp else None})
    return out


def build_eu_warnings() -> Dict:
    now_ts = int(time.time())
    countries: Dict[str, Any] = {}
    errors: Dict[str, str] = {}
    for c in WARN_COUNTRIES:
        try:
            req = urllib.request.Request(METEOALARM.format(c), headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=20) as resp:
                ws = parse_meteoalarm(resp, now_ts)
            rank = {"Red": 3, "Orange": 2, "Yellow": 1}
            top = max((rank.get(w["level"] or "", 0) for w in ws), default=0)
            countries[c] = {"active_warnings": len(ws), "highest_level": {3: "red", 2: "orange", 1: "yellow"}.get(top, "none"),
                            "events": sorted({w["event"] for w in ws if w["event"]})[:10],
                            "warnings": sorted(ws, key=lambda w: -rank.get(w["level"] or "", 0))[:15]}
        except Exception as exc:  # noqa: BLE001
            errors[c] = str(exc)[:80]
        time.sleep(0.3)
    if not countries:
        raise RuntimeError("no warnings feeds: {}".format(errors))
    return {"feed": "eu_warnings", "countries": countries, "source_errors": errors,
            "attribution": "MeteoAlarm (meteoalarm.org), national weather services; CC BY 4.0 terms",
            "note": "Active official weather warnings per country (yellow/orange/red). Times in UTC."}


def ns_disruption_rows(raw: Any) -> List[Dict[str, Any]]:
    items = raw if isinstance(raw, list) else (raw or {}).get("payload") or (raw or {}).get("disruptions") or []
    out = []
    for d in items:
        if not isinstance(d, dict) or d.get("isActive") is False:
            continue
        stations = []
        for ps in d.get("publicationSections") or []:
            for st in ((ps.get("section") or {}).get("stations") or []):
                nm = st.get("name") or st.get("stationCode")
                if nm and nm not in stations:
                    stations.append(nm)
        out.append({"type": d.get("type"), "title": d.get("title"),
                    "start": d.get("start"), "end": d.get("end"),
                    "impact": (d.get("impact") or {}).get("value") if isinstance(d.get("impact"), dict) else d.get("impact"),
                    "expected_duration": (d.get("expectedDuration") or {}).get("description")
                    if isinstance(d.get("expectedDuration"), dict) else None,
                    "stations": stations[:8]})
    return out


def fetch_ns_disruptions() -> Optional[List[Dict[str, Any]]]:
    if not NS_API_KEY:
        return None
    raw = _http_get_json(NS_DISRUPTIONS + "?isActive=true", timeout=10,
                         headers={"Ocp-Apim-Subscription-Key": NS_API_KEY})
    return ns_disruption_rows(raw)


def build_ns_trains() -> Dict:
    rows = fetch_ns_disruptions()
    if rows is None:
        raise RuntimeError("NS key not configured on this server yet")
    kinds: Dict[str, int] = {}
    for r in rows:
        kinds[r["type"] or "UNKNOWN"] = kinds.get(r["type"] or "UNKNOWN", 0) + 1
    return {"feed": "ns_trains", "active": len(rows), "by_type": kinds, "disruptions": rows[:40],
            "attribution": "NS (Nederlandse Spoorwegen) public API",
            "note": "Active Dutch rail disruptions, maintenance and calamities (DISRUPTION / MAINTENANCE / CALAMITY)."}


def build_nl_today() -> Dict:
    out: Dict[str, Any] = {"feed": "nl_today", "errors": {}}
    try:
        e, _ = _cached("nl_energy", 900, build_nl_energy)
        out["energy"] = {"now": e.get("now"), "today": e.get("today"),
                         "cheapest_windows": e.get("cheapest_windows"), "tomorrow_published": e.get("tomorrow_published")}
    except Exception as exc:  # noqa: BLE001
        out["errors"]["energy"] = str(exc)[:100]
    try:
        req = urllib.request.Request(METEOALARM.format("netherlands"), headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=12) as resp:
            ws = parse_meteoalarm(resp, int(time.time()))
        out["weather_warnings"] = {"active": len(ws), "warnings": ws[:15]}
    except Exception as exc:  # noqa: BLE001
        out["errors"]["weather"] = str(exc)[:100]
    try:
        rows = fetch_ns_disruptions()
        out["trains"] = {"active": len(rows), "disruptions": rows[:20]} if rows is not None else {"status": "not configured yet"}
    except Exception as exc:  # noqa: BLE001
        out["errors"]["trains"] = str(exc)[:100]
    if len(out["errors"]) >= 3:
        raise RuntimeError("all NL sources failed: {}".format(out["errors"]))
    out["note"] = ("One call for a Dutch day: power prices and cheapest hours, official weather warnings (KNMI via "
                   "MeteoAlarm) and NS rail disruptions. Sources: Energy-Charts (CC BY 4.0 SMARD), MeteoAlarm (CC BY 4.0), NS API.")
    return out


# ─────────────────────────────────────────────────────────────
# PAYMENTS (3.9.0): "can I pay or transfer now?" Only sources whose robots.txt allows automated reads
# (checked 2026-11-29): Mollie and SumUp status, ECB euro reference rates, and the TARGET2/SEPA closing-day
# rule. Klarna, Wise, Pay.nl and MultiSafepay disallow bots, so they are left out. No open iDEAL status source.
# ─────────────────────────────────────────────────────────────
PAY_STATUS_SOURCES = [
    {"name": "Mollie", "url": "https://status.mollie.com/api/v2/summary.json", "kind": "mollie"},
    {"name": "SumUp", "url": "https://status.sumup.com/api/v2/summary.json", "kind": "statuspage"},
]
ECB_FX = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"


def _easter(y: int) -> Tuple[int, int]:
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m_ = (a + 11 * h + 22 * l) // 451
    mo = (h + l - 7 * m_ + 114) // 31
    return mo, ((h + l - 7 * m_ + 114) % 31) + 1


def target2_closed_days(y: int) -> List[str]:
    """TARGET2 (euro payments, SEPA settlement) closes on weekends and these days."""
    import datetime as _dt
    em, ed = _easter(y)
    easter = _dt.date(y, em, ed)
    days = [_dt.date(y, 1, 1), easter - _dt.timedelta(days=2), easter + _dt.timedelta(days=1),
            _dt.date(y, 5, 1), _dt.date(y, 12, 25), _dt.date(y, 12, 26)]
    return [d.isoformat() for d in sorted(days)]


def next_settlement_days(now_ts: int, n: int = 3) -> Dict[str, Any]:
    import datetime as _dt
    today = _dt.datetime.utcfromtimestamp(now_ts).date()
    closed = set(target2_closed_days(today.year) + target2_closed_days(today.year + 1))

    def is_open(d: Any) -> bool:
        return d.weekday() < 5 and d.isoformat() not in closed
    nxt, d = [], today + _dt.timedelta(days=1)
    while len(nxt) < n:
        if is_open(d):
            nxt.append(d.isoformat())
        d += _dt.timedelta(days=1)
    upcoming_closed = sorted(x for x in closed if x >= today.isoformat())[:4]
    return {"today_is_settlement_day": is_open(today), "next_settlement_days": nxt,
            "upcoming_target2_holidays": upcoming_closed,
            "note": "SEPA Instant runs 24/7; regular SEPA credit transfers settle on TARGET2 days only."}


def parse_status(kind: str, raw: Dict) -> Dict[str, Any]:
    if kind == "mollie":
        st = str(((raw or {}).get("page") or {}).get("status") or "").upper()
        return {"ok": st == "UP", "status": st.lower() or "unknown", "incidents": []}
    st = (raw or {}).get("status") or {}
    ind = st.get("indicator") or "unknown"
    inc = [{"name": i.get("name"), "status": i.get("status"), "impact": i.get("impact"),
            "since": i.get("created_at")} for i in (raw or {}).get("incidents") or []][:5]
    return {"ok": ind == "none", "status": st.get("description") or ind, "indicator": ind, "incidents": inc}


def parse_ecb_fx(xml_text: str) -> Dict[str, Any]:
    root = ET.fromstring(xml_text)
    date, rates = None, {}
    for el in root.iter():
        if el.tag.endswith("Cube"):
            if el.get("time"):
                date = el.get("time")
            if el.get("currency") and el.get("rate"):
                rates[el.get("currency")] = float(el.get("rate"))
    return {"date": date, "base": "EUR", "rates": rates}


def build_payments() -> Dict:
    now_ts = int(time.time())
    out: Dict[str, Any] = {"feed": "payments", "providers": {}, "errors": {}}
    for src in PAY_STATUS_SOURCES:
        try:
            out["providers"][src["name"]] = parse_status(src["kind"], _http_get_json(src["url"], timeout=10))
        except Exception as exc:  # noqa: BLE001
            out["errors"][src["name"]] = str(exc)[:100]
    try:
        req = urllib.request.Request(ECB_FX, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            out["fx_eur"] = parse_ecb_fx(resp.read().decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001
        out["errors"]["ecb"] = str(exc)[:100]
    out["settlement"] = next_settlement_days(now_ts)
    bad = [k for k, v in out["providers"].items() if not v.get("ok")]
    out["summary"] = ("all checked providers report normal" if out["providers"] and not bad
                      else ("issues at: " + ", ".join(bad)) if bad else "provider status unavailable")
    out["note"] = ("Payment provider status (Mollie, SumUp), ECB euro reference rates and euro settlement days. "
                   "Provider pages that disallow automated reads are not included.")
    return out


ECB_FX_HIST = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
ECB_FX_ATTRIBUTION = "Source: European Central Bank euro foreign exchange reference rates (reuse permitted with source acknowledgement)."
_CCY_RE = re.compile(r"^[A-Z]{3}$")


def parse_ecb_hist(xml_text: str) -> List[Tuple[str, Dict[str, float]]]:
    """ECB 90-day history -> [(date, {ccy: rate per 1 EUR})], newest first, EUR added as 1.0."""
    root = ET.fromstring(xml_text)
    days = []
    for el in root.iter():
        if el.tag.endswith("Cube") and el.get("time"):
            rates = {"EUR": 1.0}
            for c in el:
                if c.get("currency") and c.get("rate"):
                    rates[c.get("currency")] = float(c.get("rate"))
            days.append((el.get("time"), rates))
    days.sort(key=lambda d: d[0], reverse=True)
    return days


def _build_fx_hist() -> Dict:
    req = urllib.request.Request(ECB_FX_HIST, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=12) as resp:
        days = parse_ecb_hist(resp.read().decode("utf-8", "replace"))
    if not days:
        raise RuntimeError("ECB history empty")
    return {"days": days}


def validate_fx_params(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    """Optional: no query = all ECB rates vs EUR. ?from=USD&to=JPY (either side defaults to EUR), optional amount."""
    if not query:
        return {}, ""
    out: Dict[str, str] = {}
    for k, v in query.items():
        if k not in ("from", "to", "amount"):
            return None, "Unknown parameter '{}'. Optional: from, to (ISO codes like USD, JPY) and amount".format(k[:40])
        if len(v) != 1 or not v[0].strip():
            return None, "Parameter '{}' must be given once, with a value".format(k)
        out[k] = v[0].strip()
    for k in ("from", "to"):
        if k in out:
            out[k] = out[k].upper()
            if not _CCY_RE.match(out[k]):
                return None, "{} must be a 3-letter ISO currency code like USD, GBP or JPY".format(k)
    if "from" not in out and "to" not in out:
        return None, "Give from and/or to (the missing side defaults to EUR)"
    out.setdefault("from", "EUR")
    out.setdefault("to", "EUR")
    if out["from"] == out["to"]:
        return None, "from and to must differ"
    if "amount" in out:
        try:
            a = float(out["amount"])
        except ValueError:
            return None, "amount must be a number"
        if not (0 < a < 1e15) or a != a:
            return None, "amount must be a positive number"
        out["amount"] = repr(a)
    return out, ""


def _fx_pct(new: Optional[float], old: Optional[float]) -> Optional[float]:
    return round((new / old - 1) * 100, 3) if new and old else None


def build_fx_query(params: Dict[str, str]) -> Dict:
    hist, _ = _cached("ecb_fx_hist", 1800, _build_fx_hist)
    days = hist["days"]
    if not params:
        date, latest = days[0]
        prev = days[1][1] if len(days) > 1 else {}
        return {"feed": "fx", "base": "EUR", "date": date,
                "rates": {c: {"rate": r, "change_1d_pct": _fx_pct(r, prev.get(c))}
                          for c, r in sorted(latest.items()) if c != "EUR"},
                "currencies": len(latest) - 1,
                "usage": "Add ?from=USD&to=JPY (&amount=100) for one pair with 1d/7d/30d change and 90-day range.",
                "attribution": ECB_FX_ATTRIBUTION}
    f, t = params["from"], params["to"]
    known = sorted(days[0][1])
    for c in (f, t):
        if c not in days[0][1]:
            raise ValueError("Unknown currency {}. ECB publishes: {}".format(c, ", ".join(known)))

    def cross(rates: Dict[str, float]) -> Optional[float]:
        return rates[t] / rates[f] if f in rates and t in rates else None
    series = [(d, cross(r)) for d, r in days]
    series = [(d, v) for d, v in series if v]
    date, rate = series[0]

    def ago(n: int) -> Optional[float]:
        return series[n][1] if len(series) > n else None
    vals = [v for _, v in series]
    lo, hi = min(vals), max(vals)
    out = {"feed": "fx", "from": f, "to": t, "date": date, "rate": round(rate, 6),
           "inverse": round(1 / rate, 6),
           "change_1d_pct": _fx_pct(rate, ago(1)), "change_7d_pct": _fx_pct(rate, ago(5)),
           "change_30d_pct": _fx_pct(rate, ago(21)),
           "range_90d": {"low": round(lo, 6), "high": round(hi, 6), "days": len(vals),
                         "position_pct": round((rate - lo) / (hi - lo) * 100, 1) if hi > lo else None},
           "note": "ECB reference rate, set around 16:00 CET on TARGET2 days; cross rates computed via EUR. "
                   "Changes count ECB publishing days (7d = 5, 30d = 21).",
           "attribution": ECB_FX_ATTRIBUTION}
    if "amount" in params:
        a = float(params["amount"])
        out["amount"] = a
        out["converted"] = round(a * rate, 6)
    return out


def build_global_market() -> Dict:
    """Total mcap, volume, dominance (incl. stablecoin dominance)."""
    raw = _cg_get("/global", timeout=8)
    data = raw.get("data") or {}
    dom = data.get("market_cap_percentage") or {}
    stable_dom = sum(_f(dom.get(k)) or 0 for k in ("usdt", "usdc", "dai", "usde"))
    return {
        "feed": "global_market",
        "source": "coingecko",
        "active_cryptocurrencies": data.get("active_cryptocurrencies"),
        "markets": data.get("markets"),
        "total_market_cap_usd": (data.get("total_market_cap") or {}).get("usd"),
        "total_volume_24h_usd": (data.get("total_volume") or {}).get("usd"),
        "market_cap_percentage": dom,
        "btc_dominance_pct": round(_f(dom.get("btc")) or 0, 2),
        "eth_dominance_pct": round(_f(dom.get("eth")) or 0, 2),
        "stablecoin_dominance_pct": round(stable_dom, 2),  # rising = risk-off / cash on sidelines
        "market_cap_change_24h_pct": data.get("market_cap_change_percentage_24h_usd"),
        "updated_at": data.get("updated_at"),
        "note": "BTC + stablecoin dominance and total mcap are classic regime inputs.",
    }


def _evm_gas(rpc_url: str) -> Dict:
    block = int(_rpc(rpc_url, "eth_blockNumber", []) or "0x0", 16)
    gas_gwei = round(int(_rpc(rpc_url, "eth_gasPrice", []) or "0x0", 16) / 1e9, 4)
    out: Dict[str, Any] = {"latest_block": block, "gas_price_gwei": gas_gwei}
    try:
        fh = _rpc(rpc_url, "eth_feeHistory", ["0x5", "latest", [10, 50, 90]]) or {}
        base_fees = fh.get("baseFeePerGas") or []
        rewards = fh.get("reward") or []
        if base_fees:
            out["next_base_fee_gwei"] = round(int(base_fees[-1], 16) / 1e9, 4)
        if rewards:
            for i, label in enumerate(("low", "medium", "high")):
                col = [int(r[i], 16) for r in rewards if len(r) > i]
                if col:
                    out["priority_fee_{}_gwei".format(label)] = round(statistics.median(col) / 1e9, 4)
        ratios = fh.get("gasUsedRatio") or []
        if ratios:
            out["avg_block_utilization"] = round(sum(ratios) / len(ratios), 3)
    except Exception:
        pass
    return out


def _evm_gas_any(urls: List[str]) -> Dict:
    """First RPC that answers wins; raises with every error if none does."""
    errs = []
    for u in urls:
        try:
            out = _evm_gas(u)
            if out.get("latest_block"):
                return out
            errs.append("{}: empty answer".format(_redact_rpc(u)))
        except Exception as e:  # try the next public RPC
            errs.append("{}: {}".format(_redact_rpc(u), _redact_rpc(e)))
    raise RuntimeError("; ".join(errs) or "no Ethereum RPC configured")


def build_gas_pulse() -> Dict:
    """Ethereum (EIP-1559 detail) + Base + Sui gas for execution agents."""
    res, errs = _parallel({
        "evm": lambda: _evm_gas_any(EVM_RPCS),
        "base": lambda: _evm_gas(BASE_RPC),
        "sui": lambda: _rpc(SUI_RPC, "suix_getReferenceGasPrice", []),
    }, workers=3)
    if "evm" not in res:
        raise RuntimeError("Ethereum RPC failed: {}".format(errs.get("evm")))
    return {
        "feed": "gas_pulse",
        "evm": res["evm"],
        "base": res.get("base"),
        "sui": {"reference_gas_price_mist": res.get("sui")},
        "errors": errs or None,
    }


def build_btc_network() -> Dict:
    """Bitcoin fee market, mempool backlog, difficulty adjustment, hashrate."""
    res, errs = _parallel({
        "fees": lambda: _http_get_json(MEMPOOL_API + "/v1/fees/recommended"),
        "mempool": lambda: _http_get_json(MEMPOOL_API + "/mempool"),
        "difficulty": lambda: _http_get_json(MEMPOOL_API + "/v1/difficulty-adjustment"),
        "hashrate": lambda: _http_get_json(MEMPOOL_API + "/v1/mining/hashrate/3d"),
    }, workers=4)
    if "fees" not in res:
        raise RuntimeError("mempool.space fees failed: {}".format(errs.get("fees")))

    fees, mp = res["fees"], res.get("mempool") or {}
    diff, hr = res.get("difficulty") or {}, res.get("hashrate") or {}
    vsize = _f(mp.get("vsize"))
    total_fee = _f(mp.get("total_fee"))
    hashrate = _f(hr.get("currentHashrate"))
    return {
        "feed": "btc_network",
        "source": "mempool.space",
        "fees_sat_vb": {
            "fastest": fees.get("fastestFee"),
            "half_hour": fees.get("halfHourFee"),
            "hour": fees.get("hourFee"),
            "economy": fees.get("economyFee"),
            "minimum": fees.get("minimumFee"),
        },
        "mempool": {
            "tx_count": mp.get("count"),
            "vsize_vb": vsize,
            "blocks_to_clear": round(vsize / 1_000_000, 1) if vsize else None,
            "total_fees_btc": round(total_fee / 1e8, 4) if total_fee else None,
        },
        "difficulty": {
            "epoch_progress_pct": diff.get("progressPercent"),
            "estimated_change_pct": diff.get("difficultyChange"),
            "remaining_blocks": diff.get("remainingBlocks"),
            "estimated_retarget_ms": diff.get("estimatedRetargetDate"),
        },
        "hashrate_ehs": round(hashrate / 1e18, 2) if hashrate else None,
        "errors": errs or None,
    }


def build_trending() -> Dict:
    """What retail is searching for right now — narrative / attention signal."""
    raw = _cg_get("/search/trending", timeout=8)
    coins = []
    for c in (raw.get("coins") or [])[:15]:
        it = c.get("item") or {}
        d = it.get("data") or {}
        coins.append({
            "id": it.get("id"),
            "symbol": (it.get("symbol") or "").upper(),
            "name": it.get("name"),
            "market_cap_rank": it.get("market_cap_rank"),
            "price_usd": _f(d.get("price")),
            "change_24h_pct": _f((d.get("price_change_percentage_24h") or {}).get("usd")),
            "market_cap": d.get("market_cap"),
            "volume_24h": d.get("total_volume"),
        })
    categories = []
    for cat in (raw.get("categories") or [])[:8]:
        d = cat.get("data") or {}
        categories.append({
            "name": cat.get("name"),
            "market_cap_change_1h_pct": _f(cat.get("market_cap_1h_change")),
            "market_cap_change_24h_pct": _f((d.get("market_cap_change_percentage_24h") or {}).get("usd")),
        })
    return {
        "feed": "trending",
        "source": "coingecko",
        "coins": coins,
        "categories": categories,
        "note": "Most-searched coins and hottest categories. Attention often leads flows.",
    }


# ─────────────────────────────────────────────────────────────
# PREMIUM FEEDS (cross-venue / multi-call / derived)
# ─────────────────────────────────────────────────────────────

def _venue_binance() -> Dict[str, Dict]:
    raw = _http_get_json("https://fapi.binance.com/fapi/v1/premiumIndex", timeout=8)
    intervals = _binance_funding_intervals()
    wanted = {b + "USDT": b for b in MAJORS}
    out = {}
    for item in raw:
        base = wanted.get(item.get("symbol"))
        if not base:
            continue
        rate = _f(item.get("lastFundingRate")) or 0.0
        h = intervals.get(item["symbol"], 8)
        out[base] = {
            "funding_rate": rate,
            "interval_h": h,
            "annualized_pct": _annualize(rate, h),
            "mark_price": _f(item.get("markPrice")),
        }
    return out


def _venue_bybit() -> Dict[str, Dict]:
    raw = _http_get_json("https://api.bybit.com/v5/market/tickers?category=linear", timeout=8)
    wanted = {b + "USDT": b for b in MAJORS}
    out = {}
    for item in (raw.get("result") or {}).get("list") or []:
        base = wanted.get(item.get("symbol"))
        if not base:
            continue
        rate = _f(item.get("fundingRate")) or 0.0
        h = int(_f(item.get("fundingIntervalHour")) or 8)
        out[base] = {
            "funding_rate": rate,
            "interval_h": h,
            "annualized_pct": _annualize(rate, h),
            "mark_price": _f(item.get("markPrice")),
            "open_interest_usd": _f(item.get("openInterestValue")),
            "volume_24h_usd": _f(item.get("turnover24h")),
        }
    return out


def _venue_hyperliquid() -> Dict[str, Dict]:
    raw = _http_post_json("https://api.hyperliquid.xyz/info", {"type": "metaAndAssetCtxs"}, timeout=8)
    universe = (raw[0] or {}).get("universe") or []
    ctxs = raw[1] or []
    wanted = set(MAJORS)
    out = {}
    for meta, ctx in zip(universe, ctxs):
        base = meta.get("name")
        if base not in wanted:
            continue
        rate = _f(ctx.get("funding")) or 0.0
        mark = _f(ctx.get("markPx"))
        oi = _f(ctx.get("openInterest"))
        out[base] = {
            "funding_rate": rate,
            "interval_h": 1,
            "annualized_pct": _annualize(rate, 1),
            "mark_price": mark,
            "open_interest_usd": round(oi * mark, 0) if oi is not None and mark else None,
            "volume_24h_usd": _f(ctx.get("dayNtlVlm")),
        }
    return out


def build_funding_arb() -> Dict:
    """Same asset, three venues: where is funding cheapest / richest right now?"""
    venues, errors = _parallel({
        "binance": _venue_binance,
        "bybit": _venue_bybit,
        "hyperliquid": _venue_hyperliquid,
    }, workers=3)
    if not venues:
        raise RuntimeError("All funding venues failed: {}".format(errors))

    assets: Dict[str, Dict] = {}
    for base in MAJORS:
        per_venue = {v: d[base] for v, d in venues.items() if base in d}
        if not per_venue:
            continue
        entry: Dict[str, Any] = {"venues": per_venue}
        ois = [x.get("open_interest_usd") for x in per_venue.values() if x.get("open_interest_usd")]
        entry["open_interest_usd_tracked"] = round(sum(ois), 0) if ois else None
        anns = {v: x["annualized_pct"] for v, x in per_venue.items()}
        entry["avg_annualized_pct"] = round(sum(anns.values()) / len(anns), 2)
        if len(anns) >= 2:
            lo_v = min(anns, key=anns.get)
            hi_v = max(anns, key=anns.get)
            entry["spread_annualized_pct"] = round(anns[hi_v] - anns[lo_v], 2)
            entry["long_on"] = lo_v    # pay / receive the least as a long
            entry["short_on"] = hi_v   # collect the most as a short
        assets[base] = entry

    opps = sorted(
        [
            {"asset": a, "spread_annualized_pct": e["spread_annualized_pct"],
             "long_on": e["long_on"], "short_on": e["short_on"]}
            for a, e in assets.items() if "spread_annualized_pct" in e
        ],
        key=lambda x: x["spread_annualized_pct"],
        reverse=True,
    )
    return {
        "feed": "funding_arb",
        "sources": sorted(venues.keys()),
        "venue_errors": errors or None,
        "assets": assets,
        "top_opportunities": opps[:5],
        "note": ("Gross annualized funding spread between venues, normalized for each venue's interval "
                 "(Hyperliquid = 1h). Excludes fees, slippage, margin cost and funding changes."),
    }


def _binance_positioning(base: str) -> Dict:
    sym = base + "USDT"
    root = "https://fapi.binance.com/futures/data"

    def last(path: str, limit: int = 1) -> List[Dict]:
        rows = _http_get_json("{}/{}?symbol={}&period=1h&limit={}".format(root, path, sym, limit), timeout=6)
        return sorted(rows or [], key=lambda r: int(r.get("timestamp") or 0))

    g = last("globalLongShortAccountRatio")
    t = last("topLongShortPositionRatio")
    tk = last("takerlongshortRatio")
    oi = last("openInterestHist", limit=25)

    out: Dict[str, Any] = {}
    if g:
        out["global_long_short_ratio"] = _f(g[-1].get("longShortRatio"))
        out["global_long_pct"] = round((_f(g[-1].get("longAccount")) or 0) * 100, 2)
    if t:
        out["top_trader_long_short_ratio"] = _f(t[-1].get("longShortRatio"))
    if tk:
        r = _f(tk[-1].get("buySellRatio"))
        out["taker_buy_sell_ratio_1h"] = r
        if r is not None:
            out["taker_bias"] = "buy" if r > 1.05 else "sell" if r < 0.95 else "neutral"
    if len(oi) >= 2:
        v_now, v_old = _f(oi[-1].get("sumOpenInterestValue")), _f(oi[0].get("sumOpenInterestValue"))
        c_now, c_old = _f(oi[-1].get("sumOpenInterest")), _f(oi[0].get("sumOpenInterest"))
        out["open_interest_usd"] = round(v_now, 0) if v_now else None
        out["oi_change_24h_pct"] = _pct_change(v_now, v_old)
        contracts_chg = _pct_change(c_now, c_old)
        out["oi_contracts_change_24h_pct"] = contracts_chg  # strips out price effect
        if contracts_chg is not None:
            out["oi_signal"] = (
                "leverage_building" if contracts_chg > 3
                else "deleveraging" if contracts_chg < -3
                else "stable"
            )
    # Retail vs smart-money divergence: retail long-heavy while top traders are not
    g_r, t_r = out.get("global_long_short_ratio"), out.get("top_trader_long_short_ratio")
    if g_r and t_r:
        out["retail_vs_top_divergence"] = round(g_r - t_r, 3)
    return out


def build_positioning() -> Dict:
    """Who is long, who is short, and is leverage building — Binance futures."""
    res, errs = _parallel({b: (lambda b=b: _binance_positioning(b)) for b in POSITIONING_MAJORS}, workers=6)
    if not res:
        raise RuntimeError("Positioning fetch failed: {}".format(errs))
    return {
        "feed": "positioning",
        "source": "binance_futures",
        "period": "1h",
        "assets": res,
        "errors": errs or None,
        "note": ("Long/short ratios (all accounts vs top traders), taker flow, 24h OI change. "
                 "oi_contracts_change strips price moves so it reflects new leverage."),
    }


# MiCA tag: live from ESMA's interim MiCA register (EMT white papers, EMTWP.csv), cached 24 h.
# Symbol -> issuer LEI mapping verified 2026-12-14 against the register's white-paper URLs.
MICA_EMT_URL = os.getenv("MICA_EMT_URL", "https://www.esma.europa.eu/sites/default/files/2024-12/EMTWP.csv")
MICA_SYMBOL_LEI = {
    "USDC": "969500OYUDADGZKCR583", "EURC": "969500OYUDADGZKCR583",    # Circle Internet Financial Europe SA
    "EURCV": "969500FX8K40ZDW4F377", "USDCV": "969500FX8K40ZDW4F377",  # Societe Generale - Forge
    "USDG": "743700KYSSTKZYGEUF50",                                    # Paxos Issuance Europe Oy
    "EURE": "2549003QDNZWASSSCY31",                                    # Monerium ehf
    "EURR": "254900MVWQXMF77YZP65",                                    # Bridge Building S.A.
    "EURI": "213800W1NGBLERUS6M39",                                    # Banking Circle S.A. (Eurite)
    "EURQ": "7245008P1HPUPVM7XL94", "USDQ": "7245008P1HPUPVM7XL94",    # Quantoz Payments B.V.
    "EURAU": "3912007G8L8CD3HFIV26", "USDAU": "3912007G8L8CD3HFIV26",  # AllUnity GmbH
}
_MICA = {"ts": 0.0, "by_lei": None, "err": None}
_MICA_LOCK = threading.Lock()


def mica_register() -> Optional[Dict[str, Dict]]:
    import csv as _csv
    import io as _io
    with _MICA_LOCK:
        if _MICA["by_lei"] is not None and time.time() - _MICA["ts"] < 86400:
            return _MICA["by_lei"]
        try:
            req = urllib.request.Request(MICA_EMT_URL, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=10) as resp:
                text = _maybe_gunzip(resp.read()).decode("utf-8-sig", "replace")
            by: Dict[str, Dict] = {}
            for r in _csv.DictReader(_io.StringIO(text)):
                lei = (r.get("ae_lei") or "").strip()
                if not lei:
                    continue
                e = by.setdefault(lei, {"issuer": (r.get("ae_lei_name") or "").split("\n")[0].strip(),
                                        "home_member_state": (r.get("ae_homeMemberState") or "").strip(),
                                        "competent_authority": (r.get("ae_competentAuthority") or "").strip(),
                                        "authorisation_end": (r.get("ac_authorisationEndDate") or "").strip(),
                                        "whitepapers": 0})
                e["whitepapers"] += 1
            if len(by) < 5:
                raise ValueError("register parse gave {} issuers".format(len(by)))
            _MICA.update(ts=time.time(), by_lei=by, err=None)
        except Exception as exc:  # keep last good copy; answer "unknown" if none
            _MICA["err"] = str(exc)[:120]
        return _MICA["by_lei"]


def mica_tag(symbol: Optional[str]) -> Dict[str, Any]:
    """Per-stablecoin EU MiCA status. Never guesses: unmapped or unreadable = unknown/not_listed."""
    sym = (symbol or "").upper().strip()
    reg = mica_register()
    base = {"source": "ESMA interim MiCA register (EMT white papers)", "register_as_of": (
        time.strftime("%Y-%m-%d", time.gmtime(_MICA["ts"])) if _MICA["ts"] else None)}
    if reg is None:
        return dict(base, status="unknown", note="register unreadable right now")
    lei = MICA_SYMBOL_LEI.get(sym)
    if lei and lei in reg:
        e = reg[lei]
        ended = bool(e["authorisation_end"])
        return dict(base, status="authorisation_ended" if ended else "authorised_emt_issuer", issuer=e["issuer"],
                    issuer_lei=lei, issuer_jurisdiction=e["home_member_state"],
                    competent_authority=e["competent_authority"])
    return dict(base, status="not_in_register",
                note="no MiCA e-money token white paper for this symbol's issuer in ESMA's register "
                     "(EU offer to the public may be restricted; check your venue)")


def mica_block(symbols: List[str]) -> Dict[str, Any]:
    return {s: mica_tag(s) for s in symbols if s}


def build_stablecoins() -> Dict:
    """Stablecoin supply = dry powder entering/leaving crypto. Plus depeg alerts."""
    raw = _http_get_json("https://stablecoins.llama.fi/stablecoins?includePrices=true", timeout=12)
    rows = []
    tot = {"now": 0.0, "d": 0.0, "w": 0.0, "m": 0.0}
    for a in raw.get("peggedAssets") or []:
        if a.get("pegType") != "peggedUSD":
            continue
        cur = _f((a.get("circulating") or {}).get("peggedUSD")) or 0.0
        d = _f((a.get("circulatingPrevDay") or {}).get("peggedUSD"))
        w = _f((a.get("circulatingPrevWeek") or {}).get("peggedUSD"))
        m = _f((a.get("circulatingPrevMonth") or {}).get("peggedUSD"))
        d, w, m = (cur if d is None else d), (cur if w is None else w), (cur if m is None else m)
        tot["now"] += cur
        tot["d"] += d
        tot["w"] += w
        tot["m"] += m
        rows.append({
            "symbol": a.get("symbol"),
            "name": a.get("name"),
            "mechanism": a.get("pegMechanism"),
            "supply_usd": round(cur, 0),
            "change_1d_pct": _pct_change(cur, d),
            "change_7d_pct": _pct_change(cur, w),
            "change_30d_pct": _pct_change(cur, m),
            "price": _f(a.get("price")),
        })
    del raw
    for r in rows[:12]:
        r["mica"] = mica_tag(r["symbol"])

    rows.sort(key=lambda r: r["supply_usd"], reverse=True)
    depegs = [
        {"symbol": r["symbol"], "price": r["price"], "supply_usd": r["supply_usd"],
         "deviation_pct": round((r["price"] - 1) * 100, 3)}
        for r in rows
        if r["supply_usd"] >= 100_000_000 and r["price"] is not None and abs(r["price"] - 1) > 0.005
    ]
    return {
        "feed": "stablecoins",
        "source": "defillama",
        "total_supply_usd": round(tot["now"], 0),
        "change_1d_usd": round(tot["now"] - tot["d"], 0),
        "change_7d_usd": round(tot["now"] - tot["w"], 0),
        "change_7d_pct": _pct_change(tot["now"], tot["w"], 3),
        "change_30d_pct": _pct_change(tot["now"], tot["m"], 3),
        "top": rows[:12],
        "depeg_alerts": depegs,
        "note": "Growing stablecoin supply = fresh liquidity. Depeg alert = >0.5% off peg with >$100M supply.",
    }


def _llama_overview(kind: str, data_type: str) -> Dict:
    return _http_get_json(
        "https://api.llama.fi/overview/{}?excludeTotalDataChart=true"
        "&excludeTotalDataChartBreakdown=true&dataType={}".format(kind, data_type),
        timeout=12,
    )


def build_dex_volume() -> Dict:
    """Onchain trading activity — total DEX volume + leaders."""
    raw = _llama_overview("dexs", "dailyVolume")
    protos = [p for p in raw.get("protocols") or [] if _f(p.get("total24h"))]
    protos.sort(key=lambda p: _f(p.get("total24h")) or 0, reverse=True)
    total24 = _f(raw.get("total24h")) or 0
    top = [{
        "name": p.get("displayName") or p.get("name"),
        "volume_24h_usd": round(_f(p.get("total24h")) or 0, 0),
        "share_pct": round((_f(p.get("total24h")) or 0) / total24 * 100, 2) if total24 else None,
        "change_1d_pct": _f(p.get("change_1d")),
        "change_7d_pct": _f(p.get("change_7d")),
        "chains": (p.get("chains") or [])[:4],
    } for p in protos[:12]]
    return {
        "feed": "dex_volume",
        "source": "defillama",
        "total_24h_usd": round(total24, 0),
        "total_7d_usd": _f(raw.get("total7d")),
        "change_1d_pct": _f(raw.get("change_1d")),
        "change_7d_pct": _f(raw.get("change_7d")),
        "change_30d_pct": _f(raw.get("change_1m")),
        "top_protocols": top,
    }


def build_fees_revenue() -> Dict:
    """Which protocols actually make money — fundamentals for token agents."""
    res, errs = _parallel({
        "fees": lambda: _llama_overview("fees", "dailyFees"),
        "revenue": lambda: _llama_overview("fees", "dailyRevenue"),
    }, workers=2)
    if "fees" not in res:
        raise RuntimeError("DefiLlama fees failed: {}".format(errs.get("fees")))
    rev_by_name = {
        p.get("name"): _f(p.get("total24h"))
        for p in (res.get("revenue") or {}).get("protocols") or []
    }
    protos = [p for p in res["fees"].get("protocols") or [] if _f(p.get("total24h"))]
    protos.sort(key=lambda p: _f(p.get("total24h")) or 0, reverse=True)
    top = []
    for p in protos[:15]:
        fees24 = _f(p.get("total24h")) or 0
        rev24 = rev_by_name.get(p.get("name"))
        top.append({
            "name": p.get("displayName") or p.get("name"),
            "category": p.get("category"),
            "fees_24h_usd": round(fees24, 0),
            "revenue_24h_usd": round(rev24, 0) if rev24 is not None else None,
            "take_rate_pct": round(rev24 / fees24 * 100, 1) if rev24 is not None and fees24 else None,
            "fees_7d_usd": _f(p.get("total7d")),
            "change_7d_pct": _f(p.get("change_7d")),
        })
    return {
        "feed": "fees_revenue",
        "source": "defillama",
        "total_fees_24h_usd": _f(res["fees"].get("total24h")),
        "total_revenue_24h_usd": _f((res.get("revenue") or {}).get("total24h")),
        "top_protocols": top,
        "errors": errs or None,
        "note": "Fees = paid by users. Revenue = kept by protocol/holders. take_rate = revenue / fees.",
    }


def build_yields() -> Dict:
    """Best stablecoin yields in pools with real size, with spike detection (heavy feed)."""
    raw = _http_get_json("https://yields.llama.fi/pools", timeout=25)
    pools = raw.get("data") or []
    del raw

    stable, large = [], []
    for p in pools:
        tvl = _f(p.get("tvlUsd")) or 0
        apy = _f(p.get("apy"))
        if tvl < 10_000_000 or apy is None or apy <= 0 or apy > 200:
            continue
        mean30 = _f(p.get("apyMean30d"))
        row = {
            "pool_id": p.get("pool"),
            "project": p.get("project"),
            "chain": p.get("chain"),
            "symbol": p.get("symbol"),
            "tvl_usd": round(tvl, 0),
            "apy": round(apy, 2),
            "apy_base": _f(p.get("apyBase")),
            "apy_reward": _f(p.get("apyReward")),
            "apy_mean_30d": round(mean30, 2) if mean30 is not None else None,
            "apy_change_7d": _f(p.get("apyPct7D")),
            "il_risk": p.get("ilRisk"),
            # Spike = current APY > 2x its 30d mean; often temporary incentives
            "spike": bool(mean30 and apy > 2 * mean30),
        }
        row["yield_quality"] = {
            "headline_pct": round(mean30, 2) if mean30 is not None else round(apy, 2),
            "headline_window": "30d" if mean30 is not None else "now",
            "method": "pool APY from the yields list; 30d = its 30-day mean; no 90-day or drawdown history here",
            "windows": {"now": {"pct": round(apy, 2)}, "30d": {"pct": round(mean30, 2) if mean30 is not None else None}},
            "worst_drawdown_pct": None, "drawdown_basis": "unknown: no history (impermanent loss risk: {})".format(
                p.get("ilRisk") or "unknown"),
            "risk_adjusted_pct": None, "exit_time": "depends on the pool", "exit_cost": "gas; LP exits realise IL",
            "comparison_basis": "prefer the 30d mean over the current APY; spike=true means temporary"}
        if p.get("stablecoin"):
            stable.append(row)
        large.append(row)
    del pools

    stable.sort(key=lambda r: r["apy"], reverse=True)
    large.sort(key=lambda r: r["tvl_usd"], reverse=True)
    sustained = [r for r in stable if not r["spike"]]
    return {
        "feed": "yields",
        "source": "defillama",
        "filters": "tvl >= $10M, 0 < apy <= 200%",
        "top_stablecoin_yields": stable[:15],
        "top_sustained_stablecoin_yields": sustained[:10],
        "largest_pools": large[:10],
        "note": "spike=true means APY is >2x its 30-day mean (often temporary rewards). Not risk-rated.",
    }


# ─────────────────────────────────────────────────────────────
# 3.41.0 /v1/yields parameters (person "Build the updates", 2026-12-08):
#  ?protocol=aave|compound&chain=... : lending safety answer for a stablecoin (USDC; USDT0 on Plasma), read on-chain via free public
#    RPC (no DefiLlama): supply APR/APY, utilization, available liquidity, supply-cap headroom, a 7-day "safe to park"
#    label with confidence and evidence. $0.01.
#  ?pool=ETH-USDC[&chain=] : pool entry check: expected 7-day impermanent loss from 30-day price volatility
#    (E[IL] ~ sigma^2 * T / 8 for a 50/50 constant-product pool), fee APR vs reward APR, TVL, label. $0.02.
#    Pool APRs come from the cached /v1/yields pool list (DefiLlama, under consent review); IL is our own math on
#    Binance daily closes.
# 3.50.0: Morpho Blue markets by id (?protocol=morpho&market=<id>&chain=base|robinhood), singleton addresses from the
# official @morpho-org/morpho-ts package.
# ─────────────────────────────────────────────────────────────
LEND_RPCS = {
    "ethereum": [u for u in dict.fromkeys([EVM_RPC, "https://ethereum-rpc.publicnode.com", "https://eth.drpc.org", "https://1rpc.io/eth"]) if u],
    "base": [u for u in dict.fromkeys([BASE_RPC, "https://base-rpc.publicnode.com", "https://base.drpc.org"]) if u],
    "arbitrum": [u for u in dict.fromkeys([os.getenv("ARB_RPC_URL", "https://arb1.arbitrum.io/rpc"),
                                           "https://arbitrum-one-rpc.publicnode.com", "https://arbitrum.drpc.org"]) if u],
    # 3.49.0: Aave V3 on more chains (free public RPCs; env override first)
    "polygon": [u for u in dict.fromkeys([os.getenv("POLYGON_RPC_URL", ""), "https://polygon-bor-rpc.publicnode.com",
                                          "https://polygon.drpc.org"]) if u],
    "avalanche": [u for u in dict.fromkeys([os.getenv("AVAX_RPC_URL", ""), "https://avalanche-c-chain-rpc.publicnode.com",
                                            "https://api.avax.network/ext/bc/C/rpc", "https://avalanche.drpc.org"]) if u],
    "optimism": [u for u in dict.fromkeys([os.getenv("OP_RPC_URL", ""), "https://optimism-rpc.publicnode.com",
                                           "https://mainnet.optimism.io", "https://optimism.drpc.org"]) if u],
    "monad": [u for u in dict.fromkeys([os.getenv("MONAD_RPC_URL", ""), "https://rpc.monad.xyz"]) if u],
    "plasma": [u for u in dict.fromkeys([os.getenv("PLASMA_RPC_URL", ""), "https://rpc.plasma.to"]) if u],
    # 3.52.0 every Aave V3 market: public RPCs as listed in viem's chain definitions (env override first)
    "bnb": [u for u in dict.fromkeys([os.getenv("BNB_RPC_URL", ""), "https://bsc-dataseed.bnbchain.org",
                                      "https://bsc-rpc.publicnode.com", "https://56.rpc.thirdweb.com"]) if u],
    "gnosis": [u for u in [os.getenv("GNOSIS_RPC_URL", ""), "https://rpc.gnosischain.com"] if u],
    "scroll": [u for u in [os.getenv("SCROLL_RPC_URL", ""), "https://rpc.scroll.io"] if u],
    "zksync": [u for u in [os.getenv("ZKSYNC_RPC_URL", ""), "https://mainnet.era.zksync.io"] if u],
    "linea": [u for u in [os.getenv("LINEA_RPC_URL", ""), "https://rpc.linea.build"] if u],
    "sonic": [u for u in [os.getenv("SONIC_RPC_URL", ""), "https://rpc.soniclabs.com"] if u],
    "celo": [u for u in [os.getenv("CELO_RPC_URL", ""), "https://forno.celo.org"] if u],
    "metis": [u for u in [os.getenv("METIS_RPC_URL", ""), "https://andromeda.metis.io/?owner=1088",
                          "https://metis-andromeda.gateway.tenderly.co"] if u],
    "mantle": [u for u in [os.getenv("MANTLE_RPC_URL", ""), "https://rpc.mantle.xyz"] if u],
    "ink": [u for u in [os.getenv("INK_RPC_URL", ""), "https://rpc-gel.inkonchain.com", "https://rpc-qnd.inkonchain.com"] if u],
    "soneium": [u for u in [os.getenv("SONEIUM_RPC_URL", ""), "https://rpc.soneium.org"] if u],
    "megaeth": [u for u in [os.getenv("MEGAETH_RPC_URL", ""), "https://mainnet.megaeth.com/rpc"] if u],
    "xlayer": [u for u in [os.getenv("XLAYER_RPC_URL", ""), "https://xlayerrpc.okx.com"] if u],
    # 3.50.0 Morpho Blue on Robinhood Chain: public RPCs as listed in viem's chain definition (robinhood, id 4663)
    "robinhood": [u for u in dict.fromkeys([os.getenv("ROBINHOOD_RPC_URL", ""), "https://rpc.mainnet.chain.robinhood.com",
                                            "https://rpc.ordofi.network"]) if u],
}
# Expected chain ids: /health lend_rpcs compares them so a wrong RPC can never feed an answer unnoticed.
LEND_CHAIN_IDS = {"ethereum": 1, "base": 8453, "arbitrum": 42161, "polygon": 137, "avalanche": 43114,
                  "optimism": 10, "monad": 143, "plasma": 9745, "robinhood": 4663, "bnb": 56, "gnosis": 100,
                  "scroll": 534352, "zksync": 324, "linea": 59144, "sonic": 146, "celo": 42220, "metis": 1088,
                  "mantle": 5000, "ink": 57073, "soneium": 1868, "megaeth": 4326, "xlayer": 196}
for _c in _ALCHEMY_HOST:
    _au = _alchemy_url(_c)
    if _au:
        LEND_RPCS[_c] = [_au] + LEND_RPCS[_c]
        if _c == "ethereum":
            EVM_RPCS.insert(0, _au)
LEND_RPCS["ethereum-prime"] = LEND_RPCS["ethereum"]  # Aave Prime (Lido) market lives on Ethereum mainnet
LEND_CHAIN_IDS["ethereum-prime"] = 1
LEND_USDC = {"ethereum": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48", "base": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
             "arbitrum": "0xaf88d065e77c8cC2239327C5EDb3A432268e5831"}
# 3.52.0: every live Aave V3 market with every reserve, generated from bgd-labs/aave-address-book src/AaveV3*.sol
# (POOL, ORACLE, *_UNDERLYING). "ethereum-prime" = AaveV3EthereumLido, "ink" = AaveV3InkWhitelabel. Left out:
# Fantom and Harmony (frozen), EtherFi and Horizon (closed/permissioned markets). Reserves that were frozen or paused
# later are still listed: the answer reads the live flags and says so.
AAVE_MARKETS: Dict[str, Dict[str, Any]] = {
    "ethereum": {"pool": "0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2", "oracle": "0x54586bE62E3c3580375aE3723C145253060Ca0C2", "assets": {
        "WETH": "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2", "wstETH": "0x7f39C581F595B53c5cb19bD0b3f8dA6c935E2Ca0", "WBTC": "0x2260FAC5E5542a773Aa44fBCfeDf7C193bc2C599",
        "USDC": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48", "DAI": "0x6B175474E89094C44Da98b954EedeAC495271d0F", "LINK": "0x514910771AF9Ca656af840dff83E8264EcF986CA",
        "AAVE": "0x7Fc66500c84A76Ad7e9c93437bFc5Ac33E2DDaE9", "cbETH": "0xBe9895146f7AF43049ca1c1AE358B0541Ea49704", "USDT": "0xdAC17F958D2ee523a2206206994597C13D831ec7",
        "rETH": "0xae78736Cd615f374D3085123A210448E74Fc6393", "LUSD": "0x5f98805A4E8be255a32880FDeC7F6728C6568bA0", "CRV": "0xD533a949740bb3306d119CC777fa900bA034cd52",
        "MKR": "0x9f8F72aA9304c8B593d555F12eF6589cC3A579A2", "SNX": "0xC011a73ee8576Fb46F5E1c5751cA3B9Fe0af2a6F", "BAL": "0xba100000625a3754423978a60c9317c58a424e3D",
        "UNI": "0x1f9840a85d5aF5bf1D1762F925BDADdC4201F984", "LDO": "0x5A98FcBEA516Cf06857215779Fd812CA3beF1B32", "ENS": "0xC18360217D8F7Ab5e7c516566761Ea12Ce7F9D72",
        "ONE_INCH": "0x111111111117dC0aa78b770fA6A738034120C302", "FRAX": "0x853d955aCEf822Db058eb8505911ED77F175b99e", "GHO": "0x40D16FC0246aD3160Ccc09B8D0D3A2cD28aE6C2f",
        "RPL": "0xD33526068D116cE69F19A9ee46F0bd304F21A51f", "sDAI": "0x83F20F44975D03b1b09e64809B757c47f942BEeA", "STG": "0xAf5191B0De278C7286d6C7CC6ab6BB8A73bA2Cd6",
        "KNC": "0xdeFA4e8a7bcBA345F687a2f1456F5Edd9CE97202", "FXS": "0x3432B6A60D23Ca0dFCa7761B7ab56459D9C964D0", "crvUSD": "0xf939E0A03FB07F59A73314E73794Be0E57ac1b4E",
        "PYUSD": "0x6c3ea9036406852006290770BEdFcAbA0e23A0e8", "weETH": "0xCd5fE23C85820F7B72D0926FC9b05b43E359b7ee", "osETH": "0xf1C9acDc66974dFB6dEcB12aA385b9cD01190E38",
        "USDe": "0x4c9EDD5852cd905f086C759E8383e09bff1E68B3", "ETHx": "0xA35b1B31Ce002FBF2058D22F30f95D405200A15b", "sUSDe": "0x9D39A5DE30e57443BfF2A8307A4256c8797A3497",
        "tBTC": "0x18084fbA666a33d37592fA2633fD49a74DD93a88", "cbBTC": "0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf", "USDS": "0xdC035D45d973E3EC169d2276DDab16f1e407384F",
        "rsETH": "0xA1290d69c65A6Fe4DF752f95823fae25cB99e5A7", "LBTC": "0x8236a87084f8B84306f72007F36F2618A5634494", "eBTC": "0x657e8C867D8B37dCC18fA4Caead9C45EB088C642",
        "RLUSD": "0x8292Bb45bf1Ee4d140127049757C2E0fF06317eD", "USDtb": "0xC139190F447e929f090Edeb554D95AbB8b18aC1C", "eUSDe": "0x90D2af7d622ca3141efA4d8f1F24d86E5974Cc8F",
        "FBTC": "0xC96dE26018A54D51c097160568752c4E3BD6C364", "EURC": "0x1aBaEA1f7C830bD89Acc67eC4af516284b1bC33c", "tETH": "0xD11c452fc99cF405034ee446803b6F6c1F6d5ED8",
        "ezETH": "0xbf5495Efe5DB9ce00f80364C8B423567e58d2110", "XAUt": "0x68749665FF8D2d112Fa859AA293F07A622782F38", "mUSD": "0xacA92E438df0B2401fF60dA7E4337B687a2435DA",
        "syrupUSDT": "0x356B8d89c1e1239Cbbb9dE4815c39A1474d5BA7D", "USDG": "0xe343167631d89B6Ffc58B88d6b7fB0228795491D", "BTCb": "0xB0F70C0bD6FD87dbEb7C10dC692a2a6106817072",
        "cirBTC": "0x72DFB2E44f59C5AD2bAFE84314E5b99a7cd5075E",
    }},
    "ethereum-prime": {"pool": "0x4e033931ad43597d96D6bcc25c280717730B58B1", "oracle": "0xE3C061981870C0C7b1f3C4F4bB36B95f1F260BE6", "assets": {
        "wstETH": "0x7f39C581F595B53c5cb19bD0b3f8dA6c935E2Ca0", "WETH": "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2", "USDS": "0xdC035D45d973E3EC169d2276DDab16f1e407384F",
        "USDC": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48", "ezETH": "0xbf5495Efe5DB9ce00f80364C8B423567e58d2110", "sUSDe": "0x9D39A5DE30e57443BfF2A8307A4256c8797A3497",
        "GHO": "0x40D16FC0246aD3160Ccc09B8D0D3A2cD28aE6C2f", "rsETH": "0xA1290d69c65A6Fe4DF752f95823fae25cB99e5A7", "tETH": "0xD11c452fc99cF405034ee446803b6F6c1F6d5ED8",
    }},
    "base": {"pool": "0xA238Dd80C259a72e81d7e4664a9801593F98d1c5", "oracle": "0x2Cc0Fc26eD4563A5ce5e8bdcfe1A2878676Ae156", "assets": {
        "WETH": "0x4200000000000000000000000000000000000006", "cbETH": "0x2Ae3F1Ec7F1F5012CFEab0185bfc7aa3cf0DEc22", "USDbC": "0xd9aAEc86B65D86f6A7B5B1b0c42FFA531710b6CA",
        "wstETH": "0xc1CBa3fCea344f92D9239c08C0568f6F2F0ee452", "USDC": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "weETH": "0x04C0599Ae5A44757c0af6F9eC3b93da8976c150A",
        "cbBTC": "0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf", "ezETH": "0x2416092f143378750bb29b79eD961ab195CcEea5", "GHO": "0x6Bb7a212910682DCFdbd5BCBb3e28FB4E8da10Ee",
        "wrsETH": "0xEDfa23602D0EC14714057867A78d01e94176BEA0", "LBTC": "0xecAc9C5F704e954931349Da37F60E39f515c11c1", "EURC": "0x60a3E35Cc302bFA44Cb288Bc5a4F316Fdb1adb42",
        "AAVE": "0x63706e401c06ac8513145b7687A14804d17f814b", "tBTC": "0x236aa50979D5f3De3Bd1Eeb40E81137F22ab794b", "syrupUSDC": "0x660975730059246A68521a3e2FBD4740173100f5",
    }},
    "arbitrum": {"pool": "0x794a61358D6845594F94dc1DB02A252b5b4814aD", "oracle": "0xb56c2F0B653B2e0b10C9b928C8580Ac5Df02C7C7", "assets": {
        "DAI": "0xDA10009cBd5D07dd0CeCc66161FC93D7c9000da1", "LINK": "0xf97f4df75117a78c1A5a0DBb814Af92458539FB4", "USDCe": "0xFF970A61A04b1cA14834A43f5dE4533eBDDB5CC8",
        "WBTC": "0x2f2a2543B76A4166549F7aaB2e75Bef0aefC5B0f", "WETH": "0x82aF49447D8a07e3bd95BD0d56f35241523fBab1", "USDT": "0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9",
        "AAVE": "0xba5DdD1f9d7F570dc94a51479a000E3BCE967196", "EURS": "0xD22a58f79e9481D1a88e00c343885A588b34b68B", "wstETH": "0x5979D7b546E38E414F7E9822514be443A4800529",
        "MAI": "0x3F56e0c36d275367b8C502090EDF38289b3dEa0d", "rETH": "0xEC70Dcb4A1EFa46b8F2D97C310C9c4790ba5ffA8", "LUSD": "0x93b346b6BC2548dA6A1E7d98E9a421B42541425b",
        "USDCn": "0xaf88d065e77c8cC2239327C5EDb3A432268e5831", "FRAX": "0x17FC002b466eEc40DaE837Fc4bE5c67993ddBd6F", "ARB": "0x912CE59144191C1204E64559FE8253a0e49E6548",
        "weETH": "0x35751007a407ca6FEFfE80b3cB397736D2cf4dbe", "GHO": "0x7dfF72693f6A4149b17e7C6314655f6A9F7c8B33", "ezETH": "0x2416092f143378750bb29b79eD961ab195CcEea5",
        "rsETH": "0x4186BFC76E2E237523CBC30FD220FE055156b41F", "tBTC": "0x6c84a8f1c29108F47a79964b5Fe888D4f4D0dE40",
    }},
    "polygon": {"pool": "0x794a61358D6845594F94dc1DB02A252b5b4814aD", "oracle": "0xb023e699F5a33916Ea823A16485e259257cA8Bd1", "assets": {
        "DAI": "0x8f3Cf7ad23Cd3CaDbD9735AFf958023239c6A063", "LINK": "0x53E0bca35eC356BD5ddDFebbD1Fc0fD03FaBad39", "USDCe": "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174",
        "WBTC": "0x1BFD67037B42Cf73acF2047067bd4F2C47D9BfD6", "WETH": "0x7ceB23fD6bC0adD59E62ac25578270cFf1b9f619", "USDT0": "0xc2132D05D31c914a87C6611C10748AEb04B58e8F",
        "AAVE": "0xD6DF932A45C0f255f85145f286eA0b292B21C90B", "WPOL": "0x0d500B1d8E8eF31E21C99d1Db9A6444d3ADf1270", "CRV": "0x172370d5Cd63279eFa6d502DAB29171933a610AF",
        "SUSHI": "0x0b3F868E0BE5597D5DB7fEB59E1CADBb0fdDa50a", "GHST": "0x385Eeac5cB85A38A9a07A70c73e0a3271CfB54A7", "BAL": "0x9a71012B13CA4d3D0Cdc72A177DF3ef03b0E76A3",
        "DPI": "0x85955046DF4668e1DD369D2DE9f3AEB98DD2A369", "EURS": "0xE111178A87A3BFf0c8d18DECBa5798827539Ae99", "jEUR": "0x4e3Decbb3645551B8A19f0eA1678079FCB33fB4c",
        "EURA": "0xE0B52e49357Fd4DAf2c15e02058DCE6BC0057db4", "miMATIC": "0xa3Fa99A148fA48D14Ed51d610c367C61876997F1", "stMATIC": "0x3A58a54C066FdC0f2D55FC9C89F0415C92eBf3C4",
        "MaticX": "0xfa68FB4628DFF1028CFEc22b4162FCcd0d45efb6", "wstETH": "0x03b54A6e9a984069379fae1a4fC4dBAE93B3bCCD", "USDCn": "0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359",
    }},
    "avalanche": {"pool": "0x794a61358D6845594F94dc1DB02A252b5b4814aD", "oracle": "0xEBd36016B3eD09D4693Ed4251c67Bd858c3c7C9C", "assets": {
        "DAIe": "0xd586E7F844cEa2F87f50152665BCbc2C279D8d70", "LINKe": "0x5947BB275c521040051D82396192181b413227A3", "USDC": "0xB97EF9Ef8734C71904D8002F8b6Bc66Dd9c48a6E",
        "WBTCe": "0x50b7545627a5162F82A992c33b87aDc75187B218", "WETHe": "0x49D5c2BdFfac6CE2BFdB6640F4F80f226bc10bAB", "USDt": "0x9702230A8Ea53601f5cD2dc00fDBc13d4dF4A8c7",
        "AAVEe": "0x63a72806098Bd3D9520cC43356dD78afe5D386D9", "WAVAX": "0xB31f66AA3C1e785363F0875A1B74E27b85FD66c7", "sAVAX": "0x2b2C81e08f1Af8835a78Bb2A90AE924ACE0eA4bE",
        "FRAX": "0xD24C2Ad096400B6FBcd2ad8B24E7acBc21A1da64", "MAI": "0x5c49b268c9841AFF1Cc3B0a418ff5c3442eE3F3b", "BTCb": "0x152b9d0FdC40C096757F570A51E494bd4b943E50",
        "AUSD": "0x00000000eFE302BEAA2b3e6e1b18d08D69a9012a", "GHO": "0xfc421aD3C883Bf9E7C4f42dE845C4e4405799e73", "EURC": "0xC891EB4cbdEFf6e073e859e987815Ed1505c2ACD",
        "USDe": "0x5d3a1Ff2b6BAb83b63cd9AD0787074081a52ef34", "sUSDe": "0x211Cc4DD073734dA055fbF44a2b4667d5E5fE5d2", "wrsETH": "0x7bFd4CA2a6Cf3A3fDDd645D10B323031afe47FF0",
    }},
    "optimism": {"pool": "0x794a61358D6845594F94dc1DB02A252b5b4814aD", "oracle": "0xD81eb3728a631871a7eBBaD631b5f424909f0c77", "assets": {
        "DAI": "0xDA10009cBd5D07dd0CeCc66161FC93D7c9000da1", "LINK": "0x350a791Bfc2C21F9Ed5d10980Dad2e2638ffa7f6", "USDCe": "0x7F5c764cBc14f9669B88837ca1490cCa17c31607",
        "WBTC": "0x68f180fcCe6836688e9084f035309E29Bf0A2095", "WETH": "0x4200000000000000000000000000000000000006", "USDT": "0x94b008aA00579c1307B0EF2c499aD98a8ce58e58",
        "AAVE": "0x76FB31fb4af56892A25e32cFC43De717950c9278", "sUSD": "0x8c6f28f2F1A3C87F0f938b96d27520d9751ec8d9", "OP": "0x4200000000000000000000000000000000000042",
        "wstETH": "0x1F32b1c2345538c0c6f582fCB022739c4A194Ebb", "LUSD": "0xc40F949F8a4e094D1b49a23ea9241D289B7b2819", "MAI": "0xdFA46478F9e5EA86d57387849598dbFB2e964b02",
        "rETH": "0x9Bcef72be871e61ED4fBbc7630889beE758eb81D", "USDCn": "0x0b2C639c533813f4Aa9D7837CAf62653d097Ff85",
    }},
    "bnb": {"pool": "0x6807dc923806fE8Fd134338EABCA509979a7e0cB", "oracle": "0x39bc1bfDa2130d6Bb6DBEfd366939b4c7aa7C697", "assets": {
        "Cake": "0x0E09FaBB73Bd3Ade0a17ECC321fD13a19e81cE82", "WBNB": "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c", "BTCB": "0x7130d2A12B9BCbFAe4f2634d864A1Ee1Ce3Ead9c",
        "ETH": "0x2170Ed0880ac9A755fd29B2688956BD959F933F8", "USDC": "0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d", "USDT": "0x55d398326f99059fF775485246999027B3197955",
        "FDUSD": "0xc5f0f7b66764F6ec8C8Dff7BA683102295E16409", "wstETH": "0x26c5e01524d2E6280A48F2c50fF6De7e52E9611C",
    }},
    "gnosis": {"pool": "0xb50201558B00496A145fE76f7424749556E326D8", "oracle": "0xeb0a051be10228213BAEb449db63719d6742F7c4", "assets": {
        "WETH": "0x6A023CCd1ff6F2045C3309768eAd9E68F978f6e1", "wstETH": "0x6C76971f98945AE98dD7d4DFcA8711ebea946eA6", "GNO": "0x9C58BAcC331c9aa871AFD802DB6379a98e80CEdb",
        "USDC": "0xDDAfbb505ad214D7b80b1f830fcCc89B60fb7A83", "WXDAI": "0xe91D153E0b41518A2Ce8Dd3D7944Fa863463a97d", "EURe": "0xcB444e90D8198415266c6a2724b7900fb12FC56E",
        "sDAI": "0xaf204776c7245bF4147c2612BF6e5972Ee483701", "USDCe": "0x2a22f9c3b484c3629090FeED35F17Ff8F88f76F0", "GHO": "0xfc421aD3C883Bf9E7C4f42dE845C4e4405799e73",
    }},
    "scroll": {"pool": "0x11fCfe756c05AD438e312a7fd934381537D3cFfe", "oracle": "0x04421D8C506E2fA2371a08EfAaBf791F624054F3", "assets": {
        "WETH": "0x5300000000000000000000000000000000000004", "USDC": "0x06eFdBFf2a14a7c8E15944D1F4A48F9F95F663A4", "wstETH": "0xf610A9dfB7C89644979b4A0f27063E9e7d7Cda32",
        "weETH": "0x01f0a31698C4d065659b9bdC21B3610292a1c506", "SCR": "0xd29687c813D741E2F938F4aC377128810E217b1b",
    }},
    "zksync": {"pool": "0x78e30497a3c7527d953c6B1E3541b021A98Ac43c", "oracle": "0xC7F58Fca663a8d377B6D0c9703C697f56dC40088", "assets": {
        "USDC": "0x1d17CBcF0D6D143135aE902365D2E5e2A16538D4", "USDT": "0x493257fD37EDB34451f62EDf8D2a0C418852bA4C", "WETH": "0x5AEa5775959fBC2557Cc8789bC1bf90A239D9a91",
        "wstETH": "0x703b52F2b28fEbcB60E1372858AF5b18849FE867", "ZK": "0x5A7d6b2F92C77FAD6CCaBd7EE0624E64907Eaf3E", "weETH": "0xc1Fa6E2E8667d9bE0Ca938a54c7E0285E9Df924a",
        "sUSDe": "0xAD17Da2f6Ac76746EF261E835C50b2651ce36DA8", "wrsETH": "0xd4169E045bcF9a86cC00101225d9ED61D2F51af2",
    }},
    "linea": {"pool": "0xc47b8C00b0f69a36fa203Ffeac0334874574a8Ac", "oracle": "0xCFDAdA7DCd2e785cF706BaDBC2B8Af5084d595e9", "assets": {
        "WETH": "0xe5D7C2a44FfDDf6b295A15c148167daaAf5Cf34f", "WBTC": "0x3aAB2285ddcDdaD8edf438C1bAB47e1a9D05a9b4", "USDC": "0x176211869cA2b568f2A7D4EE941E073a821EE1ff",
        "USDT": "0xA219439258ca9da29E9Cc4cE5596924745e12B93", "wstETH": "0xB5beDd42000b71FddE22D3eE8a79Bd49A568fC8F", "ezETH": "0x2416092f143378750bb29b79eD961ab195CcEea5",
        "weETH": "0x1Bf74C010E6320bab11e2e5A532b5AC15e0b8aA6", "wrsETH": "0xD2671165570f41BBB3B0097893300b6EB6101E6C", "mUSD": "0xacA92E438df0B2401fF60dA7E4337B687a2435DA",
    }},
    "sonic": {"pool": "0x5362dBb1e601abF3a4c14c22ffEdA64042E5eAA3", "oracle": "0xD63f7658C66B2934Bd234D79D06aEF5290734B30", "assets": {
        "WETH": "0x50c42dEAcD8Fc9773493ED674b675bE577f2634b", "USDC": "0x29219dd400f2Bf60E5a23d13Be72B486D4038894", "wS": "0x039e2fB66102314Ce7b64Ce5Ce3E5183bc94aD38",
        "stS": "0xE5DA20F15420aD15DE0fa650600aFc998bbE3955",
    }},
    "celo": {"pool": "0x3E59A31363E2ad014dcbc521c4a0d5757d9f3402", "oracle": "0x1e693D088ceFD1E95ba4c4a5F7EeA41a1Ec37e8b", "assets": {
        "USDC": "0xcebA9300f2b948710d2653dD7B07f33A8B32118C", "USDT": "0x48065fbBE25f71C9282ddf5e1cD6D6A887483D5e", "EURm": "0xD8763CBa276a3738E6DE85b4b3bF5FDed6D6cA73",
        "USDm": "0x765DE816845861e75A25fCA122bb6898B8B1282a", "CELO": "0x471EcE3750Da237f93B8E339c536989b8978a438", "WETH": "0xD221812de1BD094f35587EE8E174B07B6167D9Af",
    }},
    "metis": {"pool": "0x90df02551bB792286e8D4f13E0e357b4Bf1D6a57", "oracle": "0x38D36e85E47eA6ff0d18B0adF12E5fC8984A6f8e", "assets": {
        "mDAI": "0x4c078361FC9BbB78DF910800A991C7c3DD2F6ce0", "Metis": "0xDeadDeAddeAddEAddeadDEaDDEAdDeaDDeAD0000", "mUSDC": "0xEA32A96608495e54156Ae48931A7c20f0dcc1a21",
        "mUSDT": "0xbB06DCA3AE6887fAbF931640f67cab3e3a16F4dC", "WETH": "0x420000000000000000000000000000000000000A",
    }},
    "mantle": {"pool": "0x458F293454fE0d67EC0655f3672301301DD51422", "oracle": "0x47a063CfDa980532267970d478EC340C0F80E8df", "assets": {
        "WETH": "0xdEAddEaDdeadDEadDEADDEAddEADDEAddead1111", "WMNT": "0x78c1b0C915c4FAA5FffA6CAbf0219DA63d7f4cb8", "USDT0": "0x779Ded0c9e1022225f8E0630b35a9b54bE713736",
        "USDC": "0x09Bc4E0D864854c6aFB6eB9A9cdF58aC190D0dF9", "USDe": "0x5d3a1Ff2b6BAb83b63cd9AD0787074081a52ef34", "sUSDe": "0x211Cc4DD073734dA055fbF44a2b4667d5E5fE5d2",
        "FBTC": "0xC96dE26018A54D51c097160568752c4E3BD6C364", "syrupUSDT": "0x051665f2455116e929b9972c36d23070F5054Ce0", "wrsETH": "0x93e855643e940D025bE2e529272e4Dbd15a2Cf74",
        "GHO": "0xfc421aD3C883Bf9E7C4f42dE845C4e4405799e73",
    }},
    "ink": {"pool": "0x2816cf15F6d2A220E789aA011D5EE4eB6c47FEbA", "oracle": "0x4758213271BFdC72224A7a8742dC865fC97756e1", "assets": {
        "WETH": "0x4200000000000000000000000000000000000006", "kBTC": "0x73E0C0d45E048D25Fc26Fa3159b0aA04BfA4Db98", "USDT": "0x0200C29006150606B650577BBE7B6248F58470c1",
        "USDG": "0xe343167631d89B6Ffc58B88d6b7fB0228795491D", "GHO": "0xfc421aD3C883Bf9E7C4f42dE845C4e4405799e73", "USDC": "0x2D270e6886d130D724215A266106e6832161EAEd",
        "weETH": "0xA3D68b74bF0528fdD07263c60d6488749044914b", "wrsETH": "0x9f0a74A92287E323Eb95c1cd9eCdBEb0e397cAe4", "ezETH": "0x2416092f143378750bb29b79eD961ab195CcEea5",
        "sUSDe": "0x211Cc4DD073734dA055fbF44a2b4667d5E5fE5d2", "USDe": "0x5d3a1Ff2b6BAb83b63cd9AD0787074081a52ef34", "SolvBTC": "0xaE4EFbc7736f963982aACb17EFA37fCBAb924cB3",
        "syrupUSDT": "0x8A76fe7fA6da27f85a626c5C53730B38D13603d7", "kHYPE": "0xAd09Cd20e513E4d8cB78036F77Ab9AfdE8555929",
    }},
    "soneium": {"pool": "0xDd3d7A7d03D9fD9ef45f3E587287922eF65CA38B", "oracle": "0x20040a64612555042335926d72B4E5F667a67fA1", "assets": {
        "WETH": "0x4200000000000000000000000000000000000006", "USDCe": "0xbA9986D2381edf1DA03B0B9c1f8b00dc4AacC369", "USDT": "0x3A337a6adA9d885b6Ad95ec48F9b75f197b5AE35",
    }},
    "megaeth": {"pool": "0x7e324AbC5De01d112AfC03a584966ff199741C28", "oracle": "0x421117D7319E96d831972b3F7e970bbfe29C4F21", "assets": {
        "WETH": "0x4200000000000000000000000000000000000006", "BTCb": "0xB0F70C0bD6FD87dbEb7C10dC692a2a6106817072", "USDT0": "0xB8CE59FC3717ada4C02eaDF9682A9e934F625ebb",
        "USDm": "0xFAfDdbb3FC7688494971a79cc65DCa3EF82079E7", "wstETH": "0x601aC63637933D88285A025C685AC4e9a92a98dA", "wrsETH": "0x4Fc44BE15e9B6E30C1E774E2C87A21D3E8b5403F",
        "ezETH": "0x09601A65e7de7BC8A19813D263dD9E98bFdC3c57", "USDe": "0x5d3a1Ff2b6BAb83b63cd9AD0787074081a52ef34", "stcUSD": "0x88887bE419578051FF9F4eb6C858A951921D8888",
    }},
    "xlayer": {"pool": "0xE3F3Caefdd7180F884c01E57f65Df979Af84f116", "oracle": "0x91FC11136d5615575a0fC5981Ab5C0C54418E2C6", "assets": {
        "USDT": "0x779Ded0c9e1022225f8E0630b35a9b54bE713736", "USDG": "0x4ae46a509F6b1D9056937BA4500cb143933D2dc8", "xBTC": "0xb7C00000bcDEeF966b20B3D884B98E64d2b06b4f",
        "WOKB": "0xe538905cf8410324e03A5A23C1c177a474D59b2b", "xETH": "0xE7B000003A45145decf8a28FC755aD5eC5EA025A", "xSOL": "0x505000008DE8748DBd4422ff4687a4FC9bEba15b",
        "xBETH": "0xAFeab3B85B6A56cF5F02317F0f7A23340eb983D7", "xOKSOL": "0x14a686103854DAB7b8801E31979CAA595835B25d", "GHO": "0xDe6539018B095353A40753Dc54C91C68c9487D4E",
        "USDC": "0xB6CEceAB302E2E4948951eE7843FC24E92933061", "USDe": "0x5d3a1Ff2b6BAb83b63cd9AD0787074081a52ef34",
    }},
    "monad": {"pool": "0x69a5F9AD4f96ebf0a0C792dD42a01cC5C0102fef", "oracle": "0x0c02b2c2038066C10Eab8fe1D5Cdb73d5a78A1Bf", "assets": {
        "USDT0": "0xe7cd86e13AC4309349F30B3435a9d337750fC82D", "USDC": "0x754704Bc059F8C67012fEd69BC8A327a5aafb603", "USDe": "0x5d3a1Ff2b6BAb83b63cd9AD0787074081a52ef34",
        "mUSD": "0xacA92E438df0B2401fF60dA7E4337B687a2435DA", "AUSD": "0x00000000eFE302BEAA2b3e6e1b18d08D69a9012a", "WETH": "0xEE8c0E9f1BFFb4Eb878d8f15f368A02a35481242",
        "cbBTC": "0xd18B7EC58Cdf4876f6AFebd3Ed1730e4Ce10414b", "wstETH": "0x10Aeaf63194db8d453d4D85a06E5eFE1dd0b5417", "weETH": "0xA3D68b74bF0528fdD07263c60d6488749044914b",
        "syrupUSDC": "0xaB6e5a0C3799d020c790D34F7B2C02639e238AF7", "sUSDe": "0x211Cc4DD073734dA055fbF44a2b4667d5E5fE5d2", "GHO": "0xfc421aD3C883Bf9E7C4f42dE845C4e4405799e73",
    }},
    "plasma": {"pool": "0x925a2A7214Ed92428B5b1B090F80b25700095e12", "oracle": "0x33E0b3fc976DC9C516926BA48CfC0A9E10a2aAA5", "assets": {
        "USDT0": "0xB8CE59FC3717ada4C02eaDF9682A9e934F625ebb", "USDe": "0x5d3a1Ff2b6BAb83b63cd9AD0787074081a52ef34", "sUSDe": "0x211Cc4DD073734dA055fbF44a2b4667d5E5fE5d2",
        "XAUt0": "0x1B64B9025EEbb9A6239575dF9Ea4b9Ac46D4d193", "weETH": "0xA3D68b74bF0528fdD07263c60d6488749044914b", "WETH": "0x9895D81bB462A195b4922ED7De0e3ACD007c32CB",
        "wstETH": "0xe48D935e6C9e735463ccCf29a7F11e32bC09136E", "wrsETH": "0xe561FE05C39075312Aa9Bc6af79DdaE981461359", "syrupUSDT": "0xC4374775489CB9C56003BF2C9b12495fC64F0771",
        "WXPL": "0x6100E367285b01F48D07953803A2d8dCA5D19873", "GHO": "0xb77E872A68C62CfC0dFb02C067Ecc3DA23B4bbf3",
    }},
}
AAVE_POOL = {c: m["pool"] for c, m in AAVE_MARKETS.items()}
AAVE_ALIASES = {"USDC": ("USDC", "USDCn", "USDCe", "mUSDC"), "USDT": ("USDT", "USDT0", "USDt", "mUSDT"),
                "ETH": ("WETH", "WETHe", "ETH"), "BTC": ("WBTC", "cbBTC", "BTCb", "BTCB", "WBTCe"),
                "DAI": ("DAI", "DAIe", "mDAI")}


def aave_resolve_asset(chain: str, asset: str = "") -> Optional[Tuple[str, str]]:
    """(symbol, address) for an asset on an Aave market: exact symbol (any case), else alias, else None.
    No asset: USDC, else USDT (Plasma and MegaETH have no USDC reserve)."""
    assets = AAVE_MARKETS[chain]["assets"]
    want = [asset] if asset else ["USDC", "USDT"]
    for w in want:
        for sym, a in assets.items():
            if sym.lower() == w.lower():
                return sym, a
        for alias in AAVE_ALIASES.get(w.upper(), ()):
            if alias in assets:
                return alias, assets[alias]
    return None


# 3.50.0 Morpho Blue singleton per chain, from npm @morpho-org/morpho-ts 4.7.0 lib/esm/addresses.js ("blue").
MORPHO_BLUE = {"base": "0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb",
               "robinhood": "0x9D53d5E3bd5E8d4Cbfa6DB1ca238AEA02E651010"}
LEND_CHAINS = {"aave": tuple(AAVE_MARKETS), "compound": ("base", "arbitrum", "ethereum"), "morpho": tuple(MORPHO_BLUE)}
COMET_USDC = {"ethereum": "0xc3d688B66703497DAA19211EEdff47f25384cdc3", "base": "0xb125E6687d4313864e53df431d5425969c15Eb2F",
              "arbitrum": "0x9c4ec768c28520B50860ea7a15bd7213a9fF58bf"}
LEND_PROTOCOLS = ("aave", "compound", "morpho")
SECONDS_PER_YEAR = 31536000
_SEL = {"getReserveData": "35ea6a75", "totalSupply": "18160ddd", "balanceOf": "70a08231",
        "getUtilization": "7eb71131", "getSupplyRate": "d955759d", "totalBorrow": "8285ef40",
        # Morpho Blue (IMorpho.sol) and AdaptiveCurveIrm.borrowRateView(MarketParams, Market); ERC20 metadata
        "market": "5c60e39a", "idToMarketParams": "2c3c9157", "borrowRateView": "8c00bf6b",
        "symbol": "95d89b41", "decimals": "313ce567", "getAssetPrice": "b3596f07", "BASE_CURRENCY_UNIT": "8c89b64f"}
POOL_STABLES = {"USDC", "USDT", "DAI", "USDS", "USDE", "FDUSD", "PYUSD", "USDC.E", "LUSD", "GHO", "FRAX", "CRVUSD"}
POOL_ALIASES = {"WETH": "ETH", "STETH": "ETH", "WSTETH": "ETH", "CBETH": "ETH", "WEETH": "ETH", "WBTC": "BTC",
                "CBBTC": "BTC", "TBTC": "BTC"}


def _eth_call(chain: str, to: str, data: str) -> str:
    last: Optional[Exception] = None
    for url in LEND_RPCS[chain]:
        try:
            out = _rpc(url, "eth_call", [{"to": to, "data": data}, "latest"], timeout=8)
            if isinstance(out, str) and out.startswith("0x") and len(out) > 2:
                return out[2:]
            last = RuntimeError("empty eth_call result")
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise RuntimeError("{} RPC failed: {}".format(chain, str(last)[:120]))


_LEND_PROBE: Dict[str, Any] = {"checked": None, "chains": {}}


def lend_rpc_probe() -> Dict[str, Any]:
    """Per chain: first RPC that answers eth_chainId with the expected id. Runs from the archive loop at most hourly,
    so /health shows (free, no payment) whether every lending chain can be read from this host."""
    out: Dict[str, str] = {}
    for chain, urls in LEND_RPCS.items():
        want, got = LEND_CHAIN_IDS.get(chain), "no RPC answered"
        for url in urls:
            try:
                cid = int(str(_rpc(url, "eth_chainId", [], timeout=6)), 16)
            except Exception:  # noqa: BLE001
                continue
            if cid == want:
                got = "ok"
                break
            got = "wrong chain id {} (want {})".format(cid, want)
        out[chain] = got
    _LEND_PROBE.update({"checked": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "chains": out})
    return out


def _maybe_lend_probe() -> None:
    last = _LEND_PROBE.get("_ts") or 0
    if time.time() - last >= 3600:
        _LEND_PROBE["_ts"] = time.time()
        lend_rpc_probe()


def _addr_arg(a: str) -> str:
    return a.lower().replace("0x", "").rjust(64, "0")


def _words(hexdata: str) -> List[int]:
    return [int(hexdata[i:i + 64], 16) for i in range(0, len(hexdata) - 63, 64)]


def lend_label(util: float, avail_usd: float, cap_headroom_pct: Optional[float]) -> Tuple[str, str]:
    """safe_to_park | caution | withdrawal_risk, with the reason. Thresholds from the research write-up."""
    if util > 0.95:
        return "withdrawal_risk", "utilization above 95%: withdrawals can be blocked until borrowers repay"
    reasons = []
    if util > 0.85:
        reasons.append("utilization {:.0f}% (85-95% = caution: rates and exit liquidity can swing)".format(util * 100))
    if avail_usd < 1_000_000:
        reasons.append("less than $1M available to withdraw")
    if cap_headroom_pct is not None and cap_headroom_pct < 5:
        reasons.append("supply cap almost full ({:.1f}% headroom): new deposits may be refused".format(cap_headroom_pct))
    if reasons:
        return "caution", "; ".join(reasons)
    return "safe_to_park", "utilization below 85%, over $1M withdrawable" + (
        ", supply cap headroom {:.0f}%".format(cap_headroom_pct) if cap_headroom_pct is not None else "")


def aave_reserve(chain: str, asset: str = "") -> Dict[str, Any]:
    res = aave_resolve_asset(chain, asset)
    if not res:
        raise ValueError("asset not listed on Aave {}".format(chain))
    sym, token = res
    m = AAVE_MARKETS[chain]
    w = _words(_eth_call(chain, m["pool"], "0x" + _SEL["getReserveData"] + _addr_arg(token)))
    if len(w) < 9:
        raise RuntimeError("unexpected getReserveData shape")
    config, liq_rate, borrow_rate, atoken = w[0], w[2], w[4], "0x" + hex(w[8])[2:].rjust(40, "0")
    decimals = (config >> 48) & 0xFF or 18
    cap_tokens = (config >> 116) & ((1 << 36) - 1)
    flags = {"active": bool(config >> 56 & 1), "frozen": bool(config >> 57 & 1), "paused": bool(config >> 60 & 1),
             "borrowing_enabled": bool(config >> 58 & 1)}
    risk = {"ltv_pct": (config & 0xFFFF) / 100, "liquidation_threshold_pct": (config >> 16 & 0xFFFF) / 100,
            "liquidation_bonus_pct": round(max(0, (config >> 32 & 0xFFFF) - 10000) / 100, 2)}
    strategy = "0x" + hex(w[11])[2:].rjust(40, "0") if len(w) > 11 and w[11] else None
    supply = _words(_eth_call(chain, atoken, "0x" + _SEL["totalSupply"]))[0] / 10 ** decimals
    avail = _words(_eth_call(chain, token, "0x" + _SEL["balanceOf"] + _addr_arg(atoken)))[0] / 10 ** decimals
    px = None
    try:
        unit = _words(_eth_call(chain, m["oracle"], "0x" + _SEL["BASE_CURRENCY_UNIT"]))[0]
        raw = _words(_eth_call(chain, m["oracle"], "0x" + _SEL["getAssetPrice"] + _addr_arg(token)))[0]
        px = raw / unit if unit and raw else None
    except Exception:  # noqa: BLE001
        px = None
    apr = liq_rate / 1e27
    util = max(0.0, min(1.0, (supply - avail) / supply)) if supply > 0 else 0.0
    head = round(100 * (1 - supply / cap_tokens), 2) if cap_tokens else None
    usd = (lambda x: round(x * px)) if px else (lambda x: None)
    kink = aave_kink(chain, strategy, token, util) if strategy else None
    borrowed = max(0.0, supply - avail)
    stress = {"utilization_after_10pct_outflow_pct": round(100 * borrowed / (supply * 0.9), 2) if supply else None,
              "outflow_10pct_fits": avail >= 0.1 * supply}
    stress["crosses_95pct"] = bool(stress["utilization_after_10pct_outflow_pct"] is not None
                                   and stress["utilization_after_10pct_outflow_pct"] > 95)
    return {"protocol": "aave-v3", "chain": chain, "asset": sym, "supply_apr_pct": round(apr * 100, 3),
            "supply_apy_pct": round(100 * ((1 + apr / SECONDS_PER_YEAR) ** SECONDS_PER_YEAR - 1), 3),
            "borrow_apr_pct": round(borrow_rate / 1e25, 3),
            "utilization_pct": round(util * 100, 2), "total_supplied": round(supply, 4), "available": round(avail, 4),
            "price_usd": px, "total_supplied_usd": usd(supply), "available_usd": usd(avail),
            "supply_cap_tokens": cap_tokens or None, "cap_headroom_pct": head, "reserve_flags": flags,
            "risk_params": risk, "rate_kink": kink, "withdrawal_stress": stress,
            "contracts": {"pool": m["pool"], "atoken": atoken, "asset": token, "oracle": m["oracle"],
                          "rate_strategy": strategy}}


# 3.62.0 rate kink: interestRateStrategyAddress = getReserveData word 11; DefaultReserveInterestRateStrategyV2
# getInterestRateData(reserve) returns (optimalUsageRatio, baseVariableBorrowRate, variableRateSlope1,
# variableRateSlope2), all ray (aave-dao/aave-v3-origin src/contracts/interfaces/IDefaultInterestRateStrategyV2.sol).
# Selector 131e889c (keccak). Older per-asset strategies: OPTIMAL_USAGE_RATIO() 54c365c6 as a fallback.
def aave_kink(chain: str, strategy: str, token: str, util: float) -> Optional[Dict[str, Any]]:
    try:
        r = _words(_eth_call(chain, strategy, "0x131e889c" + _addr_arg(token)))
        opt, base, s1, s2 = r[0] / 1e27, r[1] / 1e25, r[2] / 1e25, r[3] / 1e25
    except Exception:  # noqa: BLE001
        try:
            opt = _words(_eth_call(chain, strategy, "0x54c365c6"))[0] / 1e27
            base = s1 = s2 = None
        except Exception:  # noqa: BLE001
            return None
    if not 0 < opt <= 1:
        return None
    return {"optimal_usage_pct": round(opt * 100, 2), "distance_to_kink_pts": round((opt - util) * 100, 2),
            "above_kink": util > opt, "base_rate_pct": base, "slope1_pct": s1, "slope2_pct": s2,
            "meaning": "above the kink, borrow and supply rates rise steeply (slope2) and exits can get crowded"}


# 3.62.0 liquidation distance + looping (Aave, one chain): deterministic arithmetic from on-chain LTV and
# liquidation threshold. Price fall to liquidation (collateral vs debt) = 1 - LTV_used / liquidation threshold.
# Loop: leverage = 1 / (1 - LTV_used); net APY = supply APY x leverage - borrow APR x (leverage - 1).
# Out of scope (said in the answer): E-mode (higher LTV for correlated pairs), staking yield of LSTs (not in the Aave
# supply rate), multi-collateral positions.
LOOP_DEFAULT_BUFFER = 0.8   # default LTV used = 80% of the max LTV


def build_aave_loop(chain: str, collateral: str, borrow: str, ltv_pct: Optional[float] = None) -> Dict[str, Any]:
    got, errs = _parallel({"c": lambda: aave_reserve(chain, collateral), "b": lambda: aave_reserve(chain, borrow)},
                          workers=2)
    if errs:
        raise RuntimeError("; ".join("{}: {}".format(k, v) for k, v in errs.items())[:200])
    c, b = got["c"], got["b"]
    rp = c["risk_params"]
    max_ltv, lt = rp["ltv_pct"], rp["liquidation_threshold_pct"]
    out: Dict[str, Any] = {"feed": "yields", "view": "loop", "chain": chain, "collateral": c["asset"],
                           "borrow": b["asset"], "max_ltv_pct": max_ltv, "liquidation_threshold_pct": lt,
                           "liquidation_bonus_pct": rp["liquidation_bonus_pct"]}
    if max_ltv <= 0 or lt <= 0:
        out["answer"] = {"label": "not_allowed", "confidence": 0.9,
                         "reason": "{} cannot be used as collateral on Aave {} (LTV 0)".format(c["asset"], chain)}
        return out
    if not b["reserve_flags"].get("borrowing_enabled", True) or b["reserve_flags"].get("frozen") or b["reserve_flags"].get("paused"):
        out["answer"] = {"label": "not_allowed", "confidence": 0.9,
                         "reason": "{} borrowing is disabled, frozen or paused on Aave {}".format(b["asset"], chain)}
        return out
    used = min(ltv_pct, max_ltv) if ltv_pct else round(max_ltv * LOOP_DEFAULT_BUFFER, 2)
    dist = 1 - used / lt
    lev = 1 / (1 - used / 100)
    net = c["supply_apy_pct"] * lev - b["borrow_apr_pct"] * (lev - 1)
    out.update({"ltv_used_pct": used, "price_fall_to_liquidation_pct": round(dist * 100, 2),
                "health_factor_at_start": round(lt / used, 3), "loop_leverage": round(lev, 2),
                "collateral_supply_apy_pct": c["supply_apy_pct"], "borrow_apr_pct": b["borrow_apr_pct"],
                "loop_net_apy_pct": round(net, 3), "loop_gain_vs_plain_supply_pts": round(net - c["supply_apy_pct"], 3),
                "borrow_rate_kink": b.get("rate_kink"), "withdrawal_stress_collateral": c.get("withdrawal_stress")})
    if dist < 0.10:
        label, why = "risky", "a {:.1f}% move against you liquidates".format(dist * 100)
    elif net - c["supply_apy_pct"] < 0.5:
        label, why = "not_worth_it", "the loop adds {:.2f} pts over plain supply; borrow cost eats the gain".format(
            net - c["supply_apy_pct"])
    elif (b.get("rate_kink") or {}).get("distance_to_kink_pts", 99) < 3:
        label, why = "caution", "borrow market is near its rate kink: borrow cost can jump"
    else:
        label, why = "viable", "net {:.2f}% vs {:.2f}% plain, {:.1f}% price buffer to liquidation".format(
            net, c["supply_apy_pct"], dist * 100)
    out["answer"] = {"label": label, "confidence": 0.6, "horizon": "now; rates are variable", "reason": why}
    out["yield_quality"] = yield_quality(
        round(net, 3), "now", "current on-chain rates at the LTV used (variable)", windows={"now": {"pct": round(net, 3)}},
        worst_drawdown_pct=100.0, drawdown_basis="liquidation: a {:.1f}% adverse price move triggers it and the "
        "liquidation bonus ({:.1f}%) is lost on the liquidated part".format(dist * 100, rp["liquidation_bonus_pct"]),
        exit_time="unwind = repay and withdraw (one or more transactions)",
        exit_cost="gas, plus swap costs if the loop used swaps")
    out["out_of_scope"] = ["E-mode (higher LTV for correlated assets)", "staking yield of LSTs is not in the Aave "
                           "supply rate", "multi-collateral positions"]
    out["source"] = "Aave V3 getReserveData, configuration bitmap and rate strategy read on-chain via public RPC"
    out["note"] = "Not financial advice. Variable rates change every block."
    return out


def aave_usdc(chain: str) -> Dict[str, Any]:  # kept for callers from before 3.52.0
    return aave_reserve(chain, "")


def compound_usdc(chain: str) -> Dict[str, Any]:
    comet, usdc = COMET_USDC[chain], LEND_USDC[chain]
    u_raw = _words(_eth_call(chain, comet, "0x" + _SEL["getUtilization"]))[0]
    rate = _words(_eth_call(chain, comet, "0x" + _SEL["getSupplyRate"] + hex(u_raw)[2:].rjust(64, "0")))[0]
    supply = _words(_eth_call(chain, comet, "0x" + _SEL["totalSupply"]))[0] / 1e6
    avail = _words(_eth_call(chain, usdc, "0x" + _SEL["balanceOf"] + _addr_arg(comet)))[0] / 1e6
    apr = rate / 1e18 * SECONDS_PER_YEAR
    return {"protocol": "compound-v3", "chain": chain, "asset": "USDC", "supply_apr_pct": round(apr * 100, 3),
            "supply_apy_pct": round(100 * ((1 + apr / SECONDS_PER_YEAR) ** SECONDS_PER_YEAR - 1), 3),
            "utilization_pct": round(u_raw / 1e16, 2), "total_supplied_usd": round(supply), "available_usd": round(avail),
            "supply_cap_usd": None, "cap_headroom_pct": None, "contracts": {"comet": comet}}


def _erc20_meta(chain: str, token: str) -> Tuple[str, int]:
    try:
        raw = bytes.fromhex(_eth_call(chain, token, "0x" + _SEL["symbol"]))
        if len(raw) >= 96:  # dynamic string: offset, length, data
            n = int.from_bytes(raw[32:64], "big")
            sym = raw[64:64 + n].decode("utf-8", "replace")
        else:  # bytes32 symbol
            sym = raw[:32].rstrip(b"\0").decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        sym = "?"
    try:
        dec = _words(_eth_call(chain, token, "0x" + _SEL["decimals"]))[0]
    except Exception:  # noqa: BLE001
        dec = 18
    sym = re.sub(r"[^A-Za-z0-9.+_-]", "", sym)[:16] or "?"
    return sym, int(dec) if 0 <= dec <= 36 else 18


def _usd_price(sym: str) -> Optional[float]:
    s = _norm_sym(sym)
    if s in POOL_STABLES:
        return 1.0
    try:
        r = _http_get_json("https://api.binance.com/api/v3/ticker/price?symbol={}USDT".format(s), timeout=8)
        return float(r["price"])
    except Exception:  # noqa: BLE001
        return None


def morpho_label(util: float, avail_usd: Optional[float]) -> Tuple[str, str]:
    """Morpho's AdaptiveCurveIrm aims for 90% utilization, so the Aave/Compound 85% line would flag healthy markets.
    >98% = withdrawal_risk, >92% (above the rate kink) or <$1M withdrawable = caution."""
    if util > 0.98:
        return "withdrawal_risk", "utilization above 98%: lenders can be stuck until borrowers repay or get liquidated"
    reasons = []
    if util > 0.92:
        reasons.append("utilization {:.1f}% (above the 90% target: rate rising, exit liquidity thin)".format(util * 100))
    if avail_usd is not None and avail_usd < 1_000_000:
        reasons.append("less than $1M available to withdraw")
    if reasons:
        return "caution", "; ".join(reasons)
    return "safe_to_park", "utilization at or below 92%" + (", over $1M withdrawable" if avail_usd is not None else
                                                             " (USD liquidity not checked: no price for the loan token)")


def morpho_market(chain: str, market_id: str) -> Dict[str, Any]:
    blue, mid = MORPHO_BLUE[chain], market_id.lower().replace("0x", "")
    p = _words(_eth_call(chain, blue, "0x" + _SEL["idToMarketParams"] + mid))
    if len(p) < 5 or p[0] == 0:
        raise ValueError("unknown market id on {} (Morpho Blue {})".format(chain, blue))
    mk = _words(_eth_call(chain, blue, "0x" + _SEL["market"] + mid))
    if len(mk) < 6:
        raise RuntimeError("unexpected market() shape")
    addr = lambda x: "0x" + hex(x)[2:].rjust(40, "0")  # noqa: E731
    loan, coll, oracle, irm = (addr(x) for x in p[:4])
    sup_a, bor_a, fee = mk[0], mk[2], mk[5]
    lsym, ldec = _erc20_meta(chain, loan)
    csym, _cdec = _erc20_meta(chain, coll)
    util = bor_a / sup_a if sup_a else 0.0
    borrow_apr = None
    if p[3]:
        try:
            arg = "".join(hex(x)[2:].rjust(64, "0") for x in p[:5] + mk[:6])
            borrow_apr = _words(_eth_call(chain, irm, "0x" + _SEL["borrowRateView"] + arg))[0] / 1e18 * SECONDS_PER_YEAR
        except Exception:  # noqa: BLE001
            borrow_apr = None
    supply_apy = None
    if borrow_apr is not None:
        supply_apy = (math.exp(borrow_apr) - 1) * util * (1 - fee / 1e18)
    px = _usd_price(lsym)
    supplied, avail = sup_a / 10 ** ldec, (sup_a - bor_a) / 10 ** ldec
    return {"protocol": "morpho-blue", "chain": chain, "market_id": "0x" + mid, "asset": lsym, "collateral": csym,
            "lltv_pct": round(p[4] / 1e16, 2), "utilization_pct": round(util * 100, 2),
            "supply_apy_pct": round(supply_apy * 100, 3) if supply_apy is not None else None,
            "borrow_apr_pct": round(borrow_apr * 100, 3) if borrow_apr is not None else None,
            "fee_pct": round(fee / 1e16, 2), "total_supplied": round(supplied, 2), "available": round(avail, 2),
            "loan_token_usd": px, "total_supplied_usd": round(supplied * px) if px else None,
            "available_usd": round(avail * px) if px else None,
            "contracts": {"morpho_blue": blue, "loan_token": loan, "collateral_token": coll, "oracle": oracle,
                          "irm": irm}}


def build_morpho_safety(chain: str, market_id: str) -> Dict[str, Any]:
    r = morpho_market(chain, market_id)
    r["yield_quality"] = lending_quality("morpho-blue", chain, r["market_id"][:10], r.get("supply_apy_pct"),
                                         r.get("available_usd"))
    label, why = morpho_label(r["utilization_pct"] / 100, r["available_usd"])
    conf = 0.8 if r["supply_apy_pct"] is not None and r["total_supplied"] > 0 else 0.45
    if label == "caution" or r["available_usd"] is None:
        conf -= 0.1
    return {"feed": "yields", "query": {"protocol": "morpho", "chain": chain, "market": r["market_id"]}, "answer": {
                "label": label, "confidence": round(conf, 2), "horizon": "7 days", "reason": why,
                "supply_apy_pct": r["supply_apy_pct"]},
            "evidence": r, "source": "on-chain read via public RPC (Morpho Blue market(), idToMarketParams(), "
                                     "AdaptiveCurveIrm borrowRateView(), latest block)",
            "method": "utilization = borrowed / supplied; supply APY = (e^borrow APR - 1) x utilization x (1 - fee). "
                      ">98% withdrawal_risk; >92% or <$1M withdrawable = caution. Collateral and oracle are listed, "
                      "not rated: check them before lending. Not financial advice."}


def build_lending_safety(protocol: str, chain: str, asset: str = "") -> Dict[str, Any]:
    r = aave_reserve(chain, asset) if protocol == "aave" else compound_usdc(chain)
    util = r["utilization_pct"] / 100
    fl = r.get("reserve_flags") or {}
    if fl and (fl.get("paused") or not fl.get("active")):
        label, why = "withdrawal_risk", "reserve is paused or inactive: withdrawals are blocked"
    else:
        avail_usd = r["available_usd"] if r["available_usd"] is not None else float("inf")
        label, why = lend_label(util, avail_usd, r["cap_headroom_pct"])
        if r["available_usd"] is None:
            why += " (USD liquidity not checked: no oracle price)"
        if fl.get("frozen"):
            label, why = ("caution" if label == "safe_to_park" else label), why + "; reserve is frozen: no new deposits"
    sane = 0 <= r["supply_apr_pct"] < 50 and r["total_supplied_usd"] > 0
    conf = 0.85 if sane else 0.4
    if label == "caution":
        conf -= 0.1
    q = {"protocol": protocol, "chain": chain}
    if protocol == "aave":
        q["asset"] = r["asset"]
    r["yield_quality"] = lending_quality(r["protocol"], chain, r["asset"], r.get("supply_apy_pct"), r.get("available_usd"))
    return {"feed": "yields", "query": q, "answer": {
                "label": label, "confidence": round(conf, 2), "horizon": "7 days", "reason": why,
                "supply_apy_pct": r["supply_apy_pct"]},
            "evidence": r, "source": "on-chain read via public RPC (eth_call, latest block)",
            "method": "utilization = (supplied - asset held by the pool) / supplied; USD via the market's Aave oracle; >95% withdrawal_risk, 85-95% or "
                      "<$1M withdrawable or <5% cap headroom = caution. Not financial advice; smart-contract risk not rated."}


# 3.53.0 ?asset=USDC[&side=supply|borrow]: best place across every Aave V3 market and Compound (person: "DeFi one
# stop shop", stablecoin yield rates). Winner = highest supply APY among safe_to_park markets with >= $1M withdrawable;
# borrow side = cheapest variable borrow APR with >= $1M borrowable; carry = best safe supply APY - cheapest borrow.
BEST_MIN_USD = 1_000_000


def _withdrawal_stress(r: Dict[str, Any]) -> Optional[float]:
    """Utilization (%) after 10% of supply withdraws: borrowed / (0.9 x supplied)."""
    sup, av = r.get("total_supplied") or r.get("total_supplied_usd"), r.get("available")
    if av is None and r.get("available_usd") is not None and r.get("total_supplied_usd"):
        sup, av = r["total_supplied_usd"], r["available_usd"]
    if not sup or av is None:
        return None
    return round(min(100.0, 100 * (sup - av) / (0.9 * sup)), 2)


def lending_markets_for(asset: str) -> List[Tuple[str, str]]:
    out = [("aave", c) for c in AAVE_MARKETS if aave_resolve_asset(c, asset)]
    if asset.upper() == "USDC":
        out += [("compound", c) for c in COMET_USDC]
    return out


def build_best_place(asset: str, side: str = "supply") -> Dict[str, Any]:
    mkts = lending_markets_for(asset)
    fns = {"{}:{}".format(p, c): (lambda p=p, c=c: build_lending_safety(p, c, asset if p == "aave" else ""))
           for p, c in mkts}
    res, errs = _parallel(fns, workers=8)
    rows = []
    for k, r in res.items():
        e = r["evidence"]
        rows.append({"protocol": e["protocol"], "chain": e["chain"], "asset": e["asset"],
                     "supply_apy_pct": e.get("supply_apy_pct"), "borrow_apr_pct": e.get("borrow_apr_pct"),
                     "utilization_pct": e.get("utilization_pct"), "available_usd": e.get("available_usd"),
                     "util_after_10pct_outflow_pct": _withdrawal_stress(e), "label": r["answer"]["label"],
                     "reason": r["answer"]["reason"], "yield_quality": e.get("yield_quality")})
    deep = [x for x in rows if (x["available_usd"] or 0) >= BEST_MIN_USD]
    safe = sorted((x for x in deep if x["label"] == "safe_to_park" and x["supply_apy_pct"] is not None),
                  key=lambda x: x["supply_apy_pct"], reverse=True)
    cheap = sorted((x for x in deep if x["borrow_apr_pct"] is not None and x["label"] != "withdrawal_risk"),
                   key=lambda x: x["borrow_apr_pct"])
    best_supply, best_borrow = (safe[0] if safe else None), (cheap[0] if cheap else None)
    if side == "borrow":
        win, runner = best_borrow, (cheap[1] if len(cheap) > 1 else None)
        why = ("cheapest variable borrow APR among {} markets with at least $1M borrowable".format(len(cheap))
               if win else "no market with at least $1M borrowable answered")
    else:
        win, runner = best_supply, (safe[1] if len(safe) > 1 else None)
        why = ("highest supply APY among {} safe_to_park markets with at least $1M withdrawable".format(len(safe))
               if win else "no market is safe_to_park with at least $1M withdrawable right now")
    carry = (round(best_supply["supply_apy_pct"] - best_borrow["borrow_apr_pct"], 3)
             if best_supply and best_borrow else None)
    rows.sort(key=lambda x: (x["supply_apy_pct"] or -1), reverse=(side != "borrow"))
    if side == "borrow":
        rows.sort(key=lambda x: (x["borrow_apr_pct"] if x["borrow_apr_pct"] is not None else 1e9))
    return {"feed": "yields", "query": {"asset": asset.upper(), "side": side}, "mica": mica_tag(asset),
            "answer": {"winner": win, "runner_up": runner, "reason": why,
                       "carry_pct": carry, "carry_note": "best safe supply APY minus cheapest borrow APR for this asset "
                                                          "(different markets; bridging and gas not included)"},
            "markets_checked": len(mkts), "markets_answered": len(rows), "markets": rows[:40],
            "skipped": {k: str(v)[:120] for k, v in list(errs.items())[:20]},
            "source": "on-chain reads via public RPC: every Aave V3 market (aave-address-book) and Compound v3 USDC",
            "method": "per market: the /v1/yields lending safety answer; winner needs safe_to_park and $1M+ "
                      "liquidity. Smart-contract, bridge and oracle risk are not rated. Not financial advice."}


# 3.54.0 ?park=usd: intelligence layer (person 2026-12-11: "intelligent product layer on top of the base products",
# tailored for agents). One answer: where to park dollars now, across lending markets (best_place for USDC, USDT)
# and savings tokens (Sky sUSDS, Ethena sUSDe, Spark sUSDC, Maple syrupUSDC/syrupUSDT, sDAI).
# Addresses: Spark registry (sparkdotfi/spark-address-registry src/{Ethereum,Base,Arbitrum}.sol: SUSDS, SDAI, SUSDE,
# SUSDC) and bgd-labs/aave-address-book (syrupUSDC_UNDERLYING on Base, syrupUSDT_UNDERLYING on Ethereum).
# sUSDS APY from ssr() (sky-ecosystem/sdai susds SUsds.sol, ray per second). Others: our own snapshots of
# convertToAssets(1e18) (ERC-4626), 7-day annualised; no APY until a snapshot is >= 20 h old (we never guess).
SAVINGS_TOKENS = {
    "sUSDS": {"chain": "ethereum", "token": "0xa3931d71877C0E7a3148CB7Eb4463524FEc27fbD", "asset": "USDS",
              "issuer": "Sky", "risk": "low", "exit": "instant redeem to USDS", "rate": "ssr"},
    "sDAI": {"chain": "ethereum", "token": "0x83F20F44975D03b1b09e64809B757c47f942BEeA", "asset": "DAI",
             "issuer": "Sky (legacy DSR)", "risk": "low", "exit": "instant redeem to DAI"},
    "sUSDe": {"chain": "ethereum", "token": "0x9D39A5DE30e57443BfF2A8307A4256c8797A3497", "asset": "USDe",
              "issuer": "Ethena", "risk": "medium", "exit": "unstake cooldown (read live) or sell on a DEX",
              "note": "yield comes from perp funding and staking; can fall to ~0 when funding turns negative"},
    "sUSDC-spark": {"chain": "ethereum", "token": "0xBc65ad17c5C0a2A4D159fa5a503f4992c7B545FE", "asset": "USDC",
                    "issuer": "Spark", "risk": "low", "exit": "instant redeem to USDC (Spark savings)"},
    "sUSDC-spark-base": {"chain": "base", "token": "0x3128a0F7f0ea68E7B7c9B00AFa7E41045828e858", "asset": "USDC",
                         "issuer": "Spark", "risk": "low", "exit": "redeem to USDC via Spark PSM"},
    "sUSDC-spark-arbitrum": {"chain": "arbitrum", "token": "0x940098b108fB7D0a7E374f6eDED7760787464609",
                             "asset": "USDC", "issuer": "Spark", "risk": "low", "exit": "redeem to USDC via Spark PSM"},
    "syrupUSDC-base": {"chain": "base", "token": "0x660975730059246A68521a3e2FBD4740173100f5", "asset": "USDC",
                       "issuer": "Maple", "risk": "medium", "exit": "withdrawal queue (can take days) or DEX",
                       "note": "yield from loans to institutional borrowers; credit risk"},
    "syrupUSDT": {"chain": "ethereum", "token": "0x356B8d89c1e1239Cbbb9dE4815c39A1474d5BA7D", "asset": "USDT",
                  "issuer": "Maple", "risk": "medium", "exit": "withdrawal queue (can take days) or DEX",
                  "note": "yield from loans to institutional borrowers; credit risk"},
}
_SEL.update({"ssr": "03607ceb", "convertToAssets": "07a2d13a", "totalAssets": "01e1d114",
             "cooldownDuration": "35269315"})
VAULT_RATES_PATH = os.path.join(DATA_DIR, "vault-rates.json")
_VAULT_LOCK = threading.Lock()


def _share_price(t: Dict[str, Any]) -> float:
    raw = _words(_eth_call(t["chain"], t["token"], "0x" + _SEL["convertToAssets"] + hex(10 ** 18)[2:].rjust(64, "0")))
    sh_dec = _erc20_meta(t["chain"], t["token"])[1]
    if sh_dec != 18:  # convertToAssets(1 share) for non-18-decimal shares
        raw = _words(_eth_call(t["chain"], t["token"], "0x" + _SEL["convertToAssets"]
                               + hex(10 ** sh_dec)[2:].rjust(64, "0")))
    as_dec = 18 if t["asset"] in ("USDS", "DAI", "USDe") else 6
    return raw[0] / 10 ** as_dec


def vault_snapshot_once(now: Optional[int] = None) -> Dict[str, Any]:
    """Store convertToAssets(1 share) per savings token at most every 6 h; keep 40 days. Runs from the archive loop."""
    now = int(now or time.time())
    with _VAULT_LOCK:
        db = _load_json(VAULT_RATES_PATH)
        for k, t in SAVINGS_TOKENS.items():
            pts = db.get(k) or []
            if pts and now - pts[-1][0] < 6 * 3600:
                continue
            try:
                pts.append([now, _share_price(t)])
            except Exception:  # noqa: BLE001
                continue
            db[k] = [p for p in pts if now - p[0] <= 40 * 86400]
        _save_json(VAULT_RATES_PATH, db)
    return db


def vault_apy(key: str, now_price: float, now: Optional[int] = None) -> Tuple[Optional[float], Optional[float]]:
    """(APY %, window days) from the oldest snapshot within 7 days that is at least 20 h old."""
    now = int(now or time.time())
    pts = [p for p in (_load_json(VAULT_RATES_PATH).get(key) or []) if 20 * 3600 <= now - p[0] <= 8 * 86400]
    if not pts or pts[0][1] <= 0 or now_price <= 0:
        return None, None
    t0, p0 = pts[0]
    days = (now - t0) / 86400
    return round(100 * ((now_price / p0) ** (365 / days) - 1), 3), round(days, 2)


# 3.57.0 yield_quality (person 2026-12-11: "integrate this insight into the data feeds"): every yield number carries
# its window and method, 7/30/90/365-day figures where we have history, the worst historical drawdown, a risk-adjusted
# yield (headline minus worst drawdown) and exit time/cost. The 90-day figure is the comparison basis when it exists.
LEND_RATES_PATH = os.path.join(DATA_DIR, "lend-rates.json")
YQ_WINDOWS = (7, 30, 90, 365)


def yield_quality(headline_pct: Optional[float], window: str, method: str,
                  windows: Optional[Dict[str, Any]] = None, worst_drawdown_pct: Optional[float] = None,
                  drawdown_basis: str = "", exit_time: str = "", exit_cost: str = "") -> Dict[str, Any]:
    ra = None
    if headline_pct is not None:
        ra = round(headline_pct - (worst_drawdown_pct or 0.0), 3) if worst_drawdown_pct is not None else None
    return {"headline_pct": headline_pct, "headline_window": window, "method": method,
            "windows": windows or {}, "worst_drawdown_pct": worst_drawdown_pct,
            "drawdown_basis": drawdown_basis or ("unknown: no history" if worst_drawdown_pct is None else ""),
            "risk_adjusted_pct": ra, "risk_adjusted_rule": "headline minus worst historical drawdown",
            "exit_time": exit_time, "exit_cost": exit_cost,
            "comparison_basis": "use the 90d window when present; shorter windows are noisy"}


def series_windows(pts: List[List[float]], now: Optional[int] = None, kind: str = "price") -> Dict[str, Any]:
    """Windows from [ts, value] points. kind=price: compounded annualised growth of a share price between the window
    start and now; kind=rate: mean of APY samples in the window. A window needs a point at >= 80% of its length."""
    now = int(now or time.time())
    pts = sorted(p for p in pts if p and p[1] is not None)
    out: Dict[str, Any] = {}
    if len(pts) < 2:
        return out
    for n in YQ_WINDOWS:
        start = now - n * 86400
        inside = [p for p in pts if p[0] >= start]
        older = [p for p in pts if p[0] <= now - 0.8 * n * 86400]
        if not older or not inside:
            continue
        if kind == "price":
            p0 = [p for p in pts if p[0] >= start][0]
            days = (pts[-1][0] - p0[0]) / 86400
            if days <= 0 or p0[1] <= 0:
                continue
            out["{}d".format(n)] = {"pct": round(100 * ((pts[-1][1] / p0[1]) ** (365 / days) - 1), 3),
                                    "method": "share price growth, compounded, annualised", "days": round(days, 1)}
        else:
            out["{}d".format(n)] = {"pct": round(statistics.fmean(p[1] for p in inside), 3),
                                    "method": "mean of APY samples (every 6 h)", "samples": len(inside)}
    return out


def price_drawdown_pct(pts: List[List[float]]) -> Optional[float]:
    if len(pts) < 2:
        return None
    peak, mdd = 0.0, 0.0
    for _t, v in sorted(pts):
        peak = max(peak, v)
        if peak > 0:
            mdd = max(mdd, 1 - v / peak)
    return round(100 * mdd, 3)


def lend_rate_key(protocol: str, chain: str, asset: str) -> str:
    return "{}:{}:{}".format(protocol, chain, asset)


def lend_rate_snapshot_once(now: Optional[int] = None) -> int:
    """Every 6 h: store supply APY of every USDC and USDT market (from the cached best-place answers); keep 400 days."""
    now = int(now or time.time())
    db = _load_json(LEND_RATES_PATH)
    if now - int(db.get("_last", 0)) < 6 * 3600:
        return 0
    n = 0
    for a in ("USDC", "USDT"):
        try:
            res = _cached("best:{}:supply".format(a), 600, lambda a=a: build_best_place(a, "supply"))[0]
        except Exception:  # noqa: BLE001
            continue
        for x in res.get("markets") or []:
            if x.get("supply_apy_pct") is None:
                continue
            k = lend_rate_key(x["protocol"], x["chain"], x["asset"])
            pts = [p for p in (db.get(k) or []) if now - p[0] <= 400 * 86400]
            pts.append([now, x["supply_apy_pct"]])
            db[k] = pts
            n += 1
    db["_last"] = now
    _save_json(LEND_RATES_PATH, db)
    return n


def lending_quality(protocol: str, chain: str, asset: str, apy_now: Optional[float],
                    available_usd: Optional[float]) -> Dict[str, Any]:
    pts = _load_json(LEND_RATES_PATH).get(lend_rate_key(protocol, chain, asset)) or []
    win = series_windows(pts, kind="rate")
    win["now"] = {"pct": apy_now, "method": "current on-chain supply rate, compounded per second"}
    head, hw = (win["90d"]["pct"], "90d") if "90d" in win else (apy_now, "now")
    liq = "${:,.0f}".format(available_usd) if available_usd is not None else "unknown"
    return yield_quality(head, hw, "supply APY; window figures are means of our 6-hourly on-chain samples",
                         windows=win, worst_drawdown_pct=0.0,
                         drawdown_basis="deposits do not mark to market; bad-debt and depeg risk are not modelled "
                                        "(see the label for liquidity risk)",
                         exit_time="instant while withdrawable liquidity ({}) covers your size".format(liq),
                         exit_cost="gas only")


def savings_token_read(key: str) -> Dict[str, Any]:
    t = SAVINGS_TOKENS[key]
    row: Dict[str, Any] = {"kind": "savings_token", "name": key, "chain": t["chain"], "asset": t["asset"],
                           "issuer": t["issuer"], "risk_tier": t["risk"], "exit": t["exit"], "token": t["token"]}
    if t.get("note"):
        row["note"] = t["note"]
    hist = _load_json(VAULT_RATES_PATH).get(key) or []
    if t.get("rate") == "ssr":
        ssr = _words(_eth_call(t["chain"], t["token"], "0x" + _SEL["ssr"]))[0] / 1e27
        row["apy_pct"], row["apy_basis"] = round(100 * (ssr ** SECONDS_PER_YEAR - 1), 3), "current Sky Savings Rate (ssr)"
        win = series_windows(hist, kind="price")
        win["now"] = {"pct": row["apy_pct"], "method": "current ssr, compounded per second"}
        row["yield_quality"] = yield_quality(win.get("90d", {}).get("pct", row["apy_pct"]),
                                             "90d" if "90d" in win else "now", "savings rate", windows=win,
                                             worst_drawdown_pct=price_drawdown_pct(hist) if len(hist) > 1 else 0.0,
                                             drawdown_basis="sUSDS share price (never decreases by design)",
                                             exit_time=t["exit"], exit_cost="gas only")
        return row
    price = _share_price(t)
    apy, days = vault_apy(key, price)
    row["share_price"] = round(price, 8)
    row["apy_pct"] = apy
    row["apy_basis"] = ("share price growth over {} days, annualised".format(days) if apy is not None
                        else "warming up: our share-price history is under 20 h old, no APY yet")
    if key == "sUSDe":
        try:
            cd = _words(_eth_call(t["chain"], t["token"], "0x" + _SEL["cooldownDuration"]))[0]
            row["exit"] = "unstake cooldown {:.1f} days, or sell on a DEX".format(cd / 86400) if cd else \
                "no unstake cooldown right now"
        except Exception:  # noqa: BLE001
            pass
    win = series_windows(hist + [[int(time.time()), price]], kind="price")
    if apy is not None:
        win["7d_snapshot"] = {"pct": apy, "method": row["apy_basis"]}
    head, hw = (win["90d"]["pct"], "90d") if "90d" in win else (apy, "7d" if apy is not None else "none")
    dd = price_drawdown_pct(hist + [[int(time.time()), price]]) if hist else None
    row["yield_quality"] = yield_quality(head, hw, "ERC-4626 share price growth from our 6-hourly snapshots",
                                         windows=win, worst_drawdown_pct=dd,
                                         drawdown_basis="share price drawdown in our snapshot history ({} points)"
                                         .format(len(hist)) if hist else "",
                                         exit_time=row["exit"],
                                         exit_cost="gas; a DEX sale can be below the redemption value"
                                         if t["risk"] == "medium" else "gas only")
    return row


# 3.55.0 (person: "we invest in the Lighter pool, why is it not in the feed?" and "create the best possible data
# product that you would use yourself to make decisions on the funds we use"): market-making vaults as a high-risk
# tier, from the venues' own public APIs: Lighter LLP (account 281474976710654, pool_info.daily_returns) and
# Hyperliquid HLP (vaultDetails, month pnlHistory / accountValueHistory). Every option gets risk numbers where we
# have return history, and a risk-adjusted APY: low tier = APY; medium = APY - 2 pts (assumption: funding or credit
# risk without history); high = APY - max(1 x annualised 90-day volatility, worst drawdown in all history): calm
# months hide tail risk, so the full-history drawdown is the floor of the haircut.
LLP_ACCOUNT_INDEX = int(os.getenv("LLP_ACCOUNT_INDEX", "281474976710654"))
HLP_VAULT = os.getenv("HLP_VAULT", "0xdfc24b077bc1425ad1dea75bcb6f8158e10df303")
MEDIUM_HAIRCUT_PTS = float(os.getenv("MEDIUM_HAIRCUT_PTS", "2.0"))


def return_stats(daily: List[float], days: int = 90) -> Dict[str, Optional[float]]:
    """Stats on simple daily returns (fractions): 30d APY, 90d annualised vol, max drawdown and worst day."""
    d = [float(x) for x in daily if x is not None][-days:]
    if len(d) < 7:
        return {"apy_30d_pct": None, "vol_ann_pct": None, "max_drawdown_90d_pct": None, "worst_day_90d_pct": None,
                "days_of_history": len(d)}
    last = d[-30:]
    g = 1.0
    for r in last:
        g *= 1 + r
    apy30 = 100 * (g ** (365 / len(last)) - 1)
    vol = 100 * statistics.pstdev(d) * math.sqrt(365)
    peak, eq, mdd = 1.0, 1.0, 0.0
    for r in d:
        eq *= 1 + r
        peak = max(peak, eq)
        mdd = max(mdd, 1 - eq / peak)
    return {"apy_30d_pct": round(apy30, 3), "vol_ann_pct": round(vol, 3), "max_drawdown_90d_pct": round(100 * mdd, 3),
            "worst_day_90d_pct": round(100 * min(d), 3), "days_of_history": len(d)}


def max_drawdown_pct(rets: List[float]) -> Optional[float]:
    if not rets:
        return None
    peak, eq, mdd = 1.0, 1.0, 0.0
    for r in rets:
        eq *= 1 + float(r)
        peak = max(peak, eq)
        mdd = max(mdd, 1 - eq / peak)
    return round(100 * mdd, 3)


def _pnl_returns(series: Dict[str, Any]) -> List[float]:
    av = [float(v) for _t, v in (series.get("accountValueHistory") or [])]
    pnl = [float(v) for _t, v in (series.get("pnlHistory") or [])]
    return [(pnl[i] - pnl[i - 1]) / av[i - 1] for i in range(1, min(len(av), len(pnl))) if av[i - 1] > 0]


def risk_adjusted(row: Dict[str, Any]) -> Optional[float]:
    apy = row.get("apy_pct")
    if apy is None:
        return None
    tier = row.get("risk_tier")
    if tier == "high":
        rk = row.get("risk") or {}
        parts = [x for x in (rk.get("vol_ann_pct"), rk.get("max_drawdown_all_pct")) if x is not None]
        return round(apy - max(parts), 3) if parts else None
    return round(apy - (MEDIUM_HAIRCUT_PTS if tier == "medium" else 0.0), 3)


def apy_windows(rets: List[float], windows: Tuple[int, ...] = (7, 30, 90, 365)) -> Dict[str, Dict[str, float]]:
    """Simple (mean x 365) and compounded annualised returns per trailing window of daily returns."""
    out = {}
    for n in windows:
        x = rets[-n:]
        if len(x) < n:
            continue
        g = 1.0
        for v in x:
            g *= 1 + v
        out["{}d".format(n)] = {"simple_pct": round(100 * sum(x) / n * 365, 3),
                                "compounded_pct": round(100 * (g ** (365 / n) - 1), 3)}
    return out


def btc_link(rets: List[float], days: int = 90) -> Dict[str, Optional[float]]:
    """Correlation of daily returns with BTC (Binance daily closes) and the mean return on BTC down days (< -3%)."""
    try:
        k = _http_get_json("https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1d&limit={}".format(days + 2),
                           timeout=10)
        closes = [float(x[4]) for x in k][:-1]  # drop today's unfinished candle
        b = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    except Exception:  # noqa: BLE001
        return {"btc_corr_90d": None, "mean_return_on_btc_down_days_pct": None, "btc_down_days": None}
    n = min(len(b), len(rets), days)
    a, b = rets[-n:], b[-n:]
    corr = None
    if n > 10 and statistics.pstdev(a) > 0 and statistics.pstdev(b) > 0:
        ma, mb = statistics.fmean(a), statistics.fmean(b)
        cov = sum((x - ma) * (y - mb) for x, y in zip(a, b)) / n
        corr = round(cov / (statistics.pstdev(a) * statistics.pstdev(b)), 3)
    down = [x for x, y in zip(a, b) if y < -0.03]
    return {"btc_corr_90d": corr, "mean_return_on_btc_down_days_pct": round(100 * statistics.fmean(down), 4)
            if down else None, "btc_down_days": len(down),
            "alignment_note": "both series are UTC daily; Lighter daily_return timestamps assumed to close the same day"}


def sharpe(rets: List[float], days: int = 90) -> Optional[float]:
    x = rets[-days:]
    if len(x) < 10 or statistics.pstdev(x) == 0:
        return None
    return round(statistics.fmean(x) / statistics.pstdev(x) * math.sqrt(365), 3)


def vault_llp() -> Dict[str, Any]:
    d = _http_get_json("{}/account?by=index&value={}".format(LIGHTER_API, LLP_ACCOUNT_INDEX), timeout=10)
    a = (d.get("accounts") or [{}])[0]
    pi = a.get("pool_info") or {}
    allr = [x.get("daily_return") for x in (pi.get("daily_returns") or []) if x.get("daily_return") is not None]
    st = return_stats(allr)
    st["max_drawdown_all_pct"], st["history_days_all"] = max_drawdown_pct(allr), len(allr)
    st["sharpe_90d"] = sharpe(allr, 90)
    st.update(btc_link(allr, 90))
    win = apy_windows(allr)
    head = (win.get("90d") or {}).get("simple_pct")
    venue = _f(pi.get("annual_percentage_yield"))
    yq = yield_quality(head, "90d", "simple annualised (mean daily return x 365); matches Lighter's own APY",
                       windows={k: {"pct": v["simple_pct"], "compounded_pct": v["compounded_pct"],
                                    "method": "simple annualised; compounded alongside"} for k, v in win.items()},
                       worst_drawdown_pct=st["max_drawdown_all_pct"],
                       drawdown_basis="worst peak-to-trough of the pool share value over {} days of daily returns"
                       .format(st["history_days_all"]),
                       exit_time="5 minutes (burn cooldown)",
                       exit_cost="none for burning; the required staked LIT (1 per 10 USDC) has a 3-day unstake "
                                 "and LIT price risk unless hedged")
    return {"kind": "mm_vault", "name": "Lighter LLP", "chain": "lighter", "asset": "USDC", "risk_tier": "high",
            "yield_quality": yq,
            "apy_pct": head, "apy_basis": "90-day simple annualised (mean daily return x 365), the basis that "
                                          "matches Lighter's own APY figure",
            "apy_windows": win,
            "reconciliation": {"venue_apy_pct": venue, "our_90d_simple_pct": head,
                               "diff_pts": round(head - venue, 3) if head is not None and venue is not None else None,
                               "match": (abs(head - venue) <= 0.5) if head is not None and venue is not None else None},
            "venue_reported_apy_pct": venue, "sharpe_venue": _f(pi.get("sharpe_ratio")),
            "tvl_usd": round(_f(a.get("total_asset_value")) or 0), "risk": st,
            "exit": "burn pool shares on Lighter (5-minute cooldown per Lighter's system config, checked 2026-11-20)",
            "requirement": "Lighter requires 1 staked LIT per 10 USDC in LLP (docs.lighter.xyz, checked 2026-11-20): "
                           "LIT price risk unless hedged with a LIT perp short; the APY here excludes that cost",
            "note": "market making and liquidations on Lighter perps: can lose money in sharp moves",
            "source": "Lighter public API account {}".format(LLP_ACCOUNT_INDEX)}


def vault_hlp() -> Dict[str, Any]:
    d = _http_post_json("https://api.hyperliquid.xyz/info", {"type": "vaultDetails", "vaultAddress": HLP_VAULT},
                        timeout=10)
    port = dict(d.get("portfolio") or [])
    m = port.get("month") or {}
    av = [(int(t), float(v)) for t, v in (m.get("accountValueHistory") or [])]
    pnl = [(int(t), float(v)) for t, v in (m.get("pnlHistory") or [])]
    rets = []
    for i in range(1, min(len(av), len(pnl))):
        if av[i - 1][1] > 0:
            rets.append((pnl[i][1] - pnl[i - 1][1]) / av[i - 1][1])
    span_days = (pnl[-1][0] - pnl[0][0]) / 86400000 if len(pnl) > 1 else 0
    st = return_stats(rets, days=len(rets)) if rets else return_stats([])
    if rets and span_days > 0:  # points are not daily: rescale to the real span
        g = 1.0
        for r in rets:
            g *= 1 + r
        st["apy_30d_pct"] = round(100 * (g ** (365 / span_days) - 1), 3)
        per_pt = span_days / len(rets)
        st["vol_ann_pct"] = round(100 * statistics.pstdev(rets) * math.sqrt(365 / per_pt), 3) if len(rets) > 2 else None
        st["worst_day_90d_pct"] = None  # points are not one per day
    st["max_drawdown_all_pct"] = max_drawdown_pct(_pnl_returns(port.get("allTime") or {}))
    yq = yield_quality(st["apy_30d_pct"], "30d", "vault PnL over account value, annualised (the API gives a month of "
                       "points; no 90-day window from this endpoint)",
                       windows={"30d": {"pct": st["apy_30d_pct"], "method": "compounded, annualised"},
                                "venue_apr": {"pct": round(100 * _f(d.get("apr")), 3) if _f(d.get("apr")) is not None
                                              else None, "method": "Hyperliquid's own apr field"}},
                       worst_drawdown_pct=st.get("max_drawdown_all_pct"),
                       drawdown_basis="worst peak-to-trough of PnL over account value, all-time history",
                       exit_time="withdraw from the vault (lock-up rules apply)", exit_cost="none stated by the API")
    return {"kind": "mm_vault", "name": "Hyperliquid HLP", "chain": "hyperliquid", "asset": "USDC", "risk_tier": "high",
            "yield_quality": yq,
            "apy_pct": st["apy_30d_pct"], "apy_basis": "last month of vault PnL over account value, annualised",
            "venue_reported_apy_pct": round(100 * _f(d.get("apr")), 3) if _f(d.get("apr")) is not None else None,
            "tvl_usd": round(av[-1][1]) if av else None, "risk": st,
            "deposits_open": bool(d.get("allowDeposits")) and not d.get("isClosed"),
            "exit": "withdraw from the vault on Hyperliquid (vault lock-up rules apply)",
            "note": "market making and liquidations on Hyperliquid perps: can lose money in sharp moves",
            "source": "Hyperliquid public info API vaultDetails"}


def build_park_usd(min_usd: float = 1_000_000) -> Dict[str, Any]:
    fns: Dict[str, Callable[[], Any]] = {"lend:" + a: (lambda a=a: _cached("best:{}:supply".format(a), 600,
                                                                           lambda: build_best_place(a, "supply"))[0])
                                         for a in ("USDC", "USDT")}
    fns.update({"sav:" + k: (lambda k=k: savings_token_read(k)) for k in SAVINGS_TOKENS})
    fns.update({"vault:llp": vault_llp, "vault:hlp": vault_hlp})
    res, errs = _parallel(fns, workers=8)
    rows: List[Dict[str, Any]] = []
    for k, v in res.items():
        if k.startswith("lend:"):
            for x in (v.get("markets") or []):
                if x.get("label") == "safe_to_park" and (x.get("available_usd") or 0) >= min_usd:
                    rows.append({"kind": "lending", "name": "{} {}".format(x["protocol"], x["asset"]),
                                 "chain": x["chain"], "asset": x["asset"], "apy_pct": x["supply_apy_pct"],
                                 "risk_tier": "low", "exit": "withdraw anytime ({} withdrawable)".format(
                                     "${:,.0f}".format(x["available_usd"])),
                                 "util_after_10pct_outflow_pct": x.get("util_after_10pct_outflow_pct"),
                                 "yield_quality": x.get("yield_quality")})
        else:
            rows.append(v)
    for r in rows:
        r["risk_adjusted_apy_pct"] = risk_adjusted(r)
    rated = [r for r in rows if r.get("apy_pct") is not None]
    rated.sort(key=lambda r: r["apy_pct"], reverse=True)
    adj = sorted((r for r in rated if r.get("risk_adjusted_apy_pct") is not None),
                 key=lambda r: r["risk_adjusted_apy_pct"], reverse=True)
    best_adj = adj[0] if adj else None
    low = [r for r in rated if r["risk_tier"] == "low"]
    best_low, best_any = (low[0] if low else None), (rated[0] if rated else None)
    premium = round(best_any["apy_pct"] - best_low["apy_pct"], 3) if best_low and best_any else None
    if best_any and best_low and best_any is not best_low:
        why = ("{} pays {:.2f} pts more than the best low-risk option, for {} risk ({})".format(
            best_any["name"], premium, best_any["risk_tier"], best_any.get("note") or best_any["exit"]))
    else:
        why = "the best low-risk option is also the highest yield"
    return {"feed": "yields", "query": {"park": "usd"},
            "answer": {"best_risk_adjusted": best_adj, "best_low_risk": best_low, "best_any_risk": best_any,
                       "risk_premium_pct": premium,
                       "reason": why if best_any else "no option answered",
                       "decision_hint": "low-risk = withdraw-anytime lending marked safe_to_park with $1M+ liquidity, "
                                        "or Sky/Spark savings; medium = Ethena or Maple (funding or credit risk, "
                                        "slower exit); high = market-making vaults (Lighter LLP, Hyperliquid HLP: "
                                        "can lose money). best_risk_adjusted ranks by APY minus 2 pts for medium "
                                        "and, for high, minus the larger of 90-day annualised volatility and the worst "
                                        "drawdown in the vault's full history."},
            "options": (rated + [r for r in rows if r.get("apy_pct") is None])[:40],
            "skipped": {k: str(v)[:120] for k, v in errs.items()},
            "source": "on-chain reads via public RPC: all Aave V3 markets, Compound v3, Sky sUSDS ssr(), ERC-4626 "
                      "share prices (Spark, Ethena, Maple, sDAI) snapshotted by us; Lighter and Hyperliquid public APIs "
                      "for their vaults",
            "note": "Bridge, smart-contract and issuer risk are not scored beyond the tier. Not financial advice."}


def _closes(sym: str) -> List[float]:
    if sym in POOL_STABLES:
        return []
    k = _http_get_json("https://api.binance.com/api/v3/klines?symbol={}USDT&interval=1d&limit=31".format(sym), timeout=10)
    return [float(x[4]) for x in k if isinstance(x, list) and len(x) > 4]


def expected_il_pct(sigma_daily: float, days: float = 7) -> float:
    """E[IL] ~ sigma^2 * T / 8 for a 50/50 constant-product pool (sigma of the price ratio, T in days)."""
    return round(100 * sigma_daily ** 2 * days / 8, 3)


def ratio_sigma(a: List[float], b: List[float]) -> float:
    if not a and not b:
        return 0.0
    n = min(len(a) if a else len(b), len(b) if b else len(a))
    a = a[-n:] if a else [1.0] * n
    b = b[-n:] if b else [1.0] * n
    r = [math.log((a[i] / b[i]) / (a[i - 1] / b[i - 1])) for i in range(1, n)]
    return statistics.pstdev(r) if len(r) > 2 else 0.0


def _norm_sym(x: str) -> str:
    x = x.upper()
    return POOL_ALIASES.get(x, x)



# ─────────────────────────────────────────────────────────────
# 3.61.0 ON-CHAIN POOL FEE APR (Uniswap v3), replaces the DefiLlama pool APR in ?pool= where a pool is found.
# Factory addresses: npm @uniswap/sdk-core 7.22.0 dist/esm/src/addresses.js (v3CoreFactoryAddress per chain).
# Tokens: the Aave address book table (WETH, WBTC/cbBTC, USDC...). Pool = factory.getPool(a, b, fee) for the 4 fee
# tiers; the tier with the most in-range liquidity is used. Fees: feeGrowthGlobal0/1X128 (fees per unit of liquidity,
# Q128) snapshotted every 6 h (and on each query) in DATA_DIR/pool-fees.json; realized fee APR = growth over a
# window / value of one unit of liquidity. Full range: value per L = 2*sqrt(P) (token1 units); a +-x% range: value per
# L from the concentrated-liquidity formula (v3math_ref.py), valid only while the price stays in range all window.
# Selectors computed with keccak: getPool 1698ee82, feeGrowthGlobal0X128 f3058399, feeGrowthGlobal1X128 46141319,
# slot0 3850c7bd, liquidity 1a686502, token0 0dfe1681.
# ─────────────────────────────────────────────────────────────
UNI_V3_FACTORY = {"ethereum": "0x1F98431c8aD98523631AE4a59f267346ea31F984",
                  "arbitrum": "0x1F98431c8aD98523631AE4a59f267346ea31F984",
                  "optimism": "0x1F98431c8aD98523631AE4a59f267346ea31F984",
                  "polygon": "0x1F98431c8aD98523631AE4a59f267346ea31F984",
                  "base": "0x33128a8fC17869897dcE68Ed026d694621f6FDfD",
                  "bnb": "0xdB1d10011AD0Ff90774D0C6Bb92e5C5c8b4461F7",
                  "avalanche": "0x740b1c1de25031C31FF4fC9A62f554A55cdC1baD",
                  "celo": "0xAfE208a311B21f13EF87E33A90049fC17A7acDEc",
                  "zksync": "0x8FdA5a7a8dCA67BBcDd10F02Fa0649A937215422",
                  "linea": "0x31FAfd4889FA1269F7a13A66eE0fB458f27D72A9",
                  "monad": "0x204faca1764b154221e35c0d20abb3c525710498",
                  "soneium": "0x42ae7ec7ff020412639d443e245d936429fbe717",
                  "xlayer": "0x4b2ab38dbf28d31d467aa8993f6c2585981d6804",
                  "ink": "0x640887a9ba3a9c53ed27d0f7e8246a4f933f3424",
                  "megaeth": "0x3a5f0cd7d62452b7f899b2a5758bfa57be0de478",
                  "robinhood": "0x1f7d7550b1b028f7571e69a784071f0205fd2efa"}
UNI_V3_FEES = (100, 500, 3000, 10000)
UNI_SEL = {"getPool": "1698ee82", "fg0": "f3058399", "fg1": "46141319", "slot0": "3850c7bd", "liquidity": "1a686502",
           "token0": "0dfe1681"}
POOL_FEES_PATH = os.path.join(DATA_DIR, "pool-fees.json")
POOL_TRACK = [("ETH-USDC", "ethereum"), ("ETH-USDC", "base"), ("ETH-USDC", "arbitrum"), ("BTC-ETH", "ethereum"),
              ("BTC-USDC", "base"), ("ETH-USDT", "ethereum"), ("USDC-USDT", "ethereum")]
POOL_TRACK_MAX = 60
POOL_DEFAULT_CHAINS = ("base", "ethereum", "arbitrum")
_Q128 = float(2 ** 128)


def _pool_token(chain: str, sym: str) -> Optional[str]:
    mk = AAVE_MARKETS.get(chain)
    if not mk:
        return None
    if sym == "BTC":
        for alt in ("cbBTC", "WBTC"):
            if alt in mk["assets"]:
                return mk["assets"][alt]
    res = aave_resolve_asset(chain, sym)
    return res[1] if res else None


def univ3_pool_state(chain: str, pool: str) -> Dict[str, Any]:
    call = lambda sel: _words(_eth_call(chain, pool, "0x" + sel))
    s0 = call(UNI_SEL["slot0"])
    return {"pool": pool, "sqrt_price_x96": s0[0], "liquidity": call(UNI_SEL["liquidity"])[0],
            "fg0": call(UNI_SEL["fg0"])[0], "fg1": call(UNI_SEL["fg1"])[0],
            "token0": "0x" + hex(call(UNI_SEL["token0"])[0])[2:].rjust(40, "0")}


def univ3_find_pool(chain: str, a: str, b: str) -> Optional[Dict[str, Any]]:
    fac = UNI_V3_FACTORY.get(chain)
    ta, tb = _pool_token(chain, a), _pool_token(chain, b)
    if not fac or not ta or not tb or ta.lower() == tb.lower():
        return None
    best = None
    for fee in UNI_V3_FEES:
        w = _words(_eth_call(chain, fac, "0x" + UNI_SEL["getPool"] + _addr_arg(ta) + _addr_arg(tb) +
                             hex(fee)[2:].rjust(64, "0")))
        if not w or not w[0]:
            continue
        addr = "0x" + hex(w[0])[2:].rjust(40, "0")
        st = univ3_pool_state(chain, addr)
        st["fee_tier_bps"] = fee / 100
        if best is None or st["liquidity"] > best["liquidity"]:
            best = st
    if best:
        best.update({"chain": chain, "dex": "uniswap_v3", "token_a": ta, "token_b": tb})
    return best


def pool_fee_snapshot(st: Dict[str, Any], now: Optional[int] = None, path: Optional[str] = None,
                      min_gap: int = 6 * 3600) -> None:
    now = int(now or time.time())
    db = _load_json(path or POOL_FEES_PATH)
    key = "{}:{}".format(st["chain"], st["pool"].lower())
    pts = [p for p in (db.get(key) or []) if now - p[0] <= 400 * 86400]
    if pts and now - pts[-1][0] < min_gap:
        return
    pts.append([now, str(st["fg0"]), str(st["fg1"])])
    db[key] = pts
    keys = [k for k in db if not k.startswith("_")]
    if len(keys) > POOL_TRACK_MAX:
        for k in sorted(keys, key=lambda k: (db[k][-1][0] if db[k] else 0))[:len(keys) - POOL_TRACK_MAX]:
            db.pop(k, None)
    _save_json(path or POOL_FEES_PATH, db)


def _v3_value_per_l(p: float, pa: float, pb: float) -> float:
    sa, sb, sp = math.sqrt(pa), math.sqrt(pb), math.sqrt(min(max(p, pa), pb))
    return (sb - sp) / (sp * sb) * p + (sp - sa)


def v3_il_pct(p0: float, p1: float, pa: float, pb: float) -> float:
    """Concentrated-liquidity IL vs holding (v3math_ref.il_ref)."""
    sa, sb = math.sqrt(pa), math.sqrt(pb)
    s0 = math.sqrt(min(max(p0, pa), pb))
    x0, y0 = (sb - s0) / (s0 * sb), s0 - sa
    v1 = _v3_value_per_l(p1, pa, pb)
    return 100 * (v1 / (x0 * p1 + y0) - 1)


def pool_fee_windows(st: Dict[str, Any], now: Optional[int] = None, path: Optional[str] = None,
                     range_pct: Optional[float] = None) -> Dict[str, Any]:
    """Realized fee APR per window from feeGrowthGlobal snapshots (current state = the end point)."""
    now = int(now or time.time())
    pts = _load_json(path or POOL_FEES_PATH).get("{}:{}".format(st["chain"], st["pool"].lower())) or []
    p_raw = (st["sqrt_price_x96"] / 2 ** 96) ** 2
    if p_raw <= 0:
        return {}
    val_full = 2 * math.sqrt(p_raw)
    val = _v3_value_per_l(p_raw, p_raw * (1 - range_pct / 100), p_raw * (1 + range_pct / 100)) if range_pct else val_full
    out: Dict[str, Any] = {}
    for name, days in (("7d", 7), ("30d", 30), ("90d", 90), ("365d", 365), ("since_first", None)):
        if days is None:
            cand = pts[:1]
        else:  # the snapshot closest to the window start, at least 80% of the window old
            ok = [p for p in pts if now - p[0] >= 0.8 * days * 86400]
            cand = [min(ok, key=lambda p: abs(now - p[0] - days * 86400))] if ok else []
        if not cand:
            continue
        t0, f0, f1 = cand[0][0], int(cand[0][1]), int(cand[0][2])
        span = now - t0
        if span < 6 * 3600:
            continue
        d0 = (st["fg0"] - f0) % 2 ** 256 / _Q128
        d1 = (st["fg1"] - f1) % 2 ** 256 / _Q128
        apr = (d0 * p_raw + d1) / val * 365 * 86400 / span * 100
        out[name] = {"pct": round(apr, 3), "days": round(span / 86400, 2),
                     "method": "simple annualised fee growth per unit of in-range liquidity"}
    return out


def pool_onchain(a: str, b: str, chain: str = "", range_pct: Optional[float] = None) -> Optional[Dict[str, Any]]:
    for ch in ([chain] if chain else POOL_DEFAULT_CHAINS):
        if ch not in UNI_V3_FACTORY or ch not in LEND_RPCS:
            continue
        st = univ3_find_pool(ch, a, b)
        if not st:
            continue
        try:
            pool_fee_snapshot(st)
        except Exception:  # noqa: BLE001
            pass
        win = pool_fee_windows(st, range_pct=range_pct)
        full = pool_fee_windows(st) if range_pct else win
        return {"dex": "uniswap_v3", "chain": ch, "pool": st["pool"], "fee_tier_bps": st["fee_tier_bps"],
                "in_range_liquidity": str(st["liquidity"]), "fee_apr_windows": win,
                "fee_apr_full_range_windows": full, "range_pct": range_pct,
                "history_note": None if win else "fee history starts with the first snapshot of this pool; fee APR "
                                                 "needs at least 6 h of snapshots (taken every 6 h and on each query)"}
    return None


def pool_track_once(now: Optional[int] = None) -> int:
    """Every 6 h: snapshot tracked pools plus pools agents asked for (keys already in pool-fees.json)."""
    now = int(now or time.time())
    db = _load_json(POOL_FEES_PATH)
    if now - int(db.get("_last", 0)) < 6 * 3600:
        return 0
    n = 0
    for pair, ch in POOL_TRACK:
        try:
            a, b = [_norm_sym(t) for t in pair.split("-")]
            st = univ3_find_pool(ch, a, b)
            if st:
                pool_fee_snapshot(st, now)
                n += 1
        except Exception:  # noqa: BLE001
            continue
    for key in [k for k in db if not k.startswith("_")]:
        ch, addr = key.split(":", 1)
        try:
            st = univ3_pool_state(ch, addr)
            st["chain"] = ch
            pool_fee_snapshot(st, now)
            n += 1
        except Exception:  # noqa: BLE001
            continue
    db = _load_json(POOL_FEES_PATH)
    db["_last"] = now
    _save_json(POOL_FEES_PATH, db)
    return n


def build_pool_check(pool: str, chain: str = "", range_pct: Optional[float] = None) -> Dict[str, Any]:
    a, b = [_norm_sym(t) for t in pool.split("-", 1)]
    sig = ratio_sigma(_closes(a), _closes(b))
    il7 = expected_il_pct(sig)
    out: Dict[str, Any] = {"feed": "yields", "query": {"pool": "{}-{}".format(a, b), "chain": chain or None,
                                                       "range_pct": range_pct},
                           "expected_il_7d_pct": il7, "price_ratio_vol_daily_pct": round(sig * 100, 3),
                           "il_method": "E[IL] ~ sigma^2 x 7 / 8 (50/50 constant product), sigma = std of daily log "
                                        "change of the price ratio over 30 days (Binance closes; stablecoins = $1)"}
    if range_pct:
        mv = math.exp(sig * math.sqrt(7)) - 1 if sig else 0.0
        up = v3_il_pct(1.0, 1 + mv, 1 - range_pct / 100, 1 + range_pct / 100)
        dn = v3_il_pct(1.0, 1 / (1 + mv), 1 - range_pct / 100, 1 + range_pct / 100) if mv else 0.0
        il7 = round(-(up + dn) / 2, 3)
        out["range_il_7d_1sigma_pct"] = il7
        out["range_move_1sigma_7d_pct"] = round(mv * 100, 2)
        out["out_of_range_risk"] = "high" if mv * 100 >= range_pct else ("medium" if mv * 100 >= range_pct / 2 else "low")
        out["il_method"] = ("concentrated-liquidity IL for a +-{}% range after a 1-sigma 7-day move (average of up and "
                            "down), sigma from 30 daily Binance closes".format(range_pct))
    onchain = None
    try:
        onchain = pool_onchain(a, b, chain, range_pct)
    except Exception as exc:  # noqa: BLE001
        out["onchain_error"] = str(exc)[:160]
    fee, fee_src, windows, best = None, None, {}, None
    if onchain:
        out["pool_onchain"] = onchain
        windows = onchain["fee_apr_windows"]
        for w in ("7d", "30d", "since_first"):
            if w in windows:
                fee, fee_src = windows[w]["pct"], "{} realized fee APR on-chain ({} {:.0f} bps pool{})".format(
                    w, onchain["chain"], onchain["fee_tier_bps"], ", +-{}% range".format(range_pct) if range_pct else
                    ", full-range equivalent")
                break
    # 3.67.0: no DefiLlama fallback in this decision path; without on-chain history the label is unknown.
    if fee is None:
        label, why, conf = ("unknown", "No on-chain fee history yet and no listed pool for this pair; only the IL "
                            "estimate is given. Ask again after 6 h: the pool is now snapshotted.", 0.3)
    else:
        fee7 = fee * 7 / 365
        out["fees_7d_pct"] = round(fee7, 3)
        out["net_7d_pct"] = round(fee7 - il7, 3)
        out["yield_quality"] = yield_quality(
            fee, fee_src.split(" ", 1)[0] if onchain and fee_src.startswith(("7d", "30d", "since")) else "now", fee_src,
            windows=windows, worst_drawdown_pct=round(il7 * 365 / 7, 3),
            drawdown_basis="expected impermanent loss over a year at the current 30-day volatility (estimate, not "
                           "history{})".format("; for the range given" if range_pct else "; 50/50 constant-product"),
            exit_time="withdraw liquidity anytime", exit_cost="gas; IL is realised on exit")
        rew = (best or {}).get("apy_reward") or 0.0
        out["reward_share_pct"] = round(100 * rew / (fee + rew), 1) if best and (fee + rew) > 0 else None
        if fee7 < il7:
            label, why = "avoid", "expected 7-day IL ({:.2f}%) exceeds 7-day fee income ({:.2f}%)".format(il7, fee7)
        elif (best or {}).get("spike") or (out.get("reward_share_pct") or 0) > 50:
            label, why = "caution", "fees cover expected IL, but most yield is rewards or a temporary spike"
        elif range_pct and out.get("out_of_range_risk") == "high":
            label, why = "caution", "fees cover IL, but a normal 7-day move leaves this range (no fees while out of range)"
        elif fee7 > 1.5 * il7:
            label, why = "enter_ok", "7-day fees ({:.2f}%) clearly exceed expected IL ({:.2f}%)".format(fee7, il7)
        else:
            label, why = "caution", "fees only just cover expected IL"
        conf = 0.65 if onchain and windows else 0.55
    out["answer"] = {"label": label, "confidence": conf, "horizon": "7 days", "reason": why}
    out["sources"] = "IL: Binance daily closes; fees: Uniswap v3 feeGrowthGlobal read on-chain (public RPC)"
    out["note"] = ("Estimate, not financial advice; excludes smart-contract and depeg risk. Range figures assume the "
                   "price stays in range; out of range a position earns no fees.")
    return out


def validate_yields_params(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    q = {k: (v[0] if v else "").strip().lower() for k, v in query.items()}
    extra = set(q) - {"protocol", "chain", "pool", "market", "asset", "side", "park", "range", "collateral", "borrow", "ltv"}
    if extra:
        return None, "Unknown parameter(s): " + ", ".join(sorted(extra)) + ". Use ?protocol=aave&chain=base or ?pool=ETH-USDC"
    if not q:
        return {}, ""
    chain = q.get("chain", "")
    if chain and chain not in LEND_RPCS:
        return None, "chain must be one of: " + ", ".join(LEND_RPCS)
    if "market" in q and q.get("protocol") != "morpho":
        return None, "market is only used with protocol=morpho"
    if "park" in q:
        if len(q) > 1 or q["park"] != "usd":
            return None, "park takes only the value usd (?park=usd), no other parameters"
        return {"park": "usd"}, ""
    if "collateral" in q or "borrow" in q or "ltv" in q:
        if not q.get("collateral") or not q.get("borrow"):
            return None, "loop check needs collateral= and borrow= (e.g. ?collateral=wstETH&borrow=WETH&chain=ethereum)"
        if set(q) - {"collateral", "borrow", "ltv", "chain", "protocol"} or q.get("protocol", "aave") != "aave":
            return None, "loop check takes collateral, borrow, optional ltv and chain (Aave only)"
        ch = chain or "ethereum"
        if ch not in AAVE_MARKETS:
            return None, "chain must be an Aave V3 market: " + ", ".join(AAVE_MARKETS)
        rc, rb = aave_resolve_asset(ch, q["collateral"]), aave_resolve_asset(ch, q["borrow"])
        if not rc or not rb:
            return None, "collateral and borrow must be Aave {} assets: {}".format(ch, ", ".join(AAVE_MARKETS[ch]["assets"]))[:400]
        out = {"collateral": rc[0], "borrow": rb[0], "chain": ch}
        if q.get("ltv"):
            try:
                lv = float(q["ltv"])
            except ValueError:
                return None, "ltv must be a percent, e.g. 60"
            if not 1 <= lv <= 95:
                return None, "ltv must be between 1 and 95 (percent)"
            out["ltv"] = "%g" % lv
        return out, ""
    if "asset" in q and "protocol" not in q and "pool" not in q:
        if set(q) - {"asset", "side"}:
            return None, "asset without protocol compares every market; it takes only side=supply|borrow"
        side = q.get("side", "supply") or "supply"
        if side not in ("supply", "borrow"):
            return None, "side must be supply or borrow"
        if not re.fullmatch(r"[a-z0-9_.]{2,16}", q["asset"]) or not lending_markets_for(q["asset"]):
            return None, "asset must be a symbol listed on Aave or Compound, like USDC, USDT, GHO, WETH or wstETH"
        return {"asset": q["asset"].upper(), "side": side}, ""
    if "side" in q:
        return None, "side is only used with asset= (and no protocol)"
    if "asset" in q and q.get("protocol") != "aave":
        return None, "asset is only used with protocol=aave (compound and morpho read their own market)"
    if "protocol" in q:
        if "pool" in q:
            return None, "Use either protocol or pool, not both"
        if q["protocol"] not in LEND_PROTOCOLS:
            return None, "protocol must be aave, compound or morpho"
        if chain and chain not in LEND_CHAINS[q["protocol"]]:
            return None, "{} chain must be one of: {}".format(q["protocol"], ", ".join(LEND_CHAINS[q["protocol"]]))
        if q["protocol"] == "morpho":
            if not re.fullmatch(r"(0x)?[0-9a-f]{64}", q.get("market", "")):
                return None, "morpho needs market=<32-byte market id, 0x + 64 hex> (the id shown in the Morpho app URL)"
            return {"protocol": "morpho", "chain": chain or "base", "market": "0x" + q["market"][-64:]}, ""
        if q["protocol"] == "aave":
            ch = chain or "base"
            if "asset" in q and not re.fullmatch(r"[a-z0-9_.]{2,16}", q["asset"]):
                return None, "asset must be a symbol like USDC, USDT, WETH or wstETH"
            res = aave_resolve_asset(ch, q.get("asset", ""))
            if not res:
                return None, "asset not on Aave {}; listed: {}".format(ch, ", ".join(AAVE_MARKETS[ch]["assets"]))[:400]
            return {"protocol": "aave", "chain": ch, "asset": res[0]}, ""
        return {"protocol": q["protocol"], "chain": chain or "base"}, ""
    if "range" in q and "pool" not in q:
        return None, "range is only used with pool= (e.g. ?pool=ETH-USDC&range=10 for +-10%)"
    if "pool" in q:
        if not re.fullmatch(r"[a-z0-9.]{2,10}-[a-z0-9.]{2,10}", q["pool"]):
            return None, "pool must look like ETH-USDC"
        out = {"pool": q["pool"].upper()}
        if q.get("range"):
            try:
                rg = float(q["range"])
            except ValueError:
                return None, "range must be a number of percent, 0.5 to 100 (e.g. 10 for +-10%)"
            if not 0.5 <= rg <= 100:
                return None, "range must be between 0.5 and 100 (percent either side of the price)"
            out["range"] = ("%g" % rg)
        if chain:
            out["chain"] = chain
        return out, ""
    return None, "Use ?protocol=aave&chain=base or ?pool=ETH-USDC (chain optional)"


def build_yields_query(params: Dict[str, str]) -> Dict:
    if not params:
        return _cached("yields", 900, build_yields)[0]
    if params.get("park") == "usd":
        return _cached("park:usd", 600, build_park_usd)[0]
    if "asset" in params and "protocol" not in params:
        key = "best:{}:{}".format(params["asset"], params["side"])
        return _cached(key, 600, lambda: build_best_place(params["asset"], params["side"]))[0]
    if "collateral" in params:
        return build_aave_loop(params["chain"], params["collateral"], params["borrow"],
                               float(params["ltv"]) if params.get("ltv") else None)
    if params.get("protocol") == "morpho":
        return build_morpho_safety(params["chain"], params["market"])
    if "protocol" in params:
        return build_lending_safety(params["protocol"], params["chain"], params.get("asset", ""))
    return build_pool_check(params["pool"], params.get("chain", ""),
                            float(params["range"]) if params.get("range") else None)


# ─────────────────────────────────────────────────────────────
# 3.51.0 /v1/stablecoins?coin=&chain= peg check (person approved the stablecoin scan builds, 2026-12-11).
# Price: Chainlink price feeds read on-chain (latestRoundData) via the free RPCs above. Feed addresses from
# bgd-labs/aave-address-book src/Chainlink{Ethereum,Base,Arbitrum}.sol (autogenerated from Chainlink's directory).
# Non-USD pegs: EURC/USD divided by the EUR/USD feed on the same chain. A coin without a verified feed = unknown.
# Thresholds (watch > 50 bps, depeg > 100 bps) are assumptions to calibrate on collected history.
# Chainlink stablecoin feeds only update on a deviation (often 0.25-1%) or a heartbeat, so moves inside the deviation
# band are invisible: the answer says so and gives the feed's age.
# ─────────────────────────────────────────────────────────────
PEG_CURRENCY = {"USDC": "USD", "USDT": "USD", "DAI": "USD", "USDE": "USD", "USDS": "USD", "PYUSD": "USD",
                "FDUSD": "USD", "RLUSD": "USD", "USD1": "USD", "USDG": "USD", "GHO": "USD", "LUSD": "USD",
                "FRAX": "USD", "TUSD": "USD", "USDF": "USD", "EURC": "EUR"}
PEG_FEEDS = {
    "ethereum": {"USDC": "0x8fFfFfd4AfB6115b954Bd326cbe7B4BA576818f6", "USDT": "0x3E7d1eAB13ad0104d2750B8863b489D65364e32D",
                 "DAI": "0xAed0c38402a5d19df6E4c03F4E2DceD6e29c1ee9", "USDE": "0xa569d910839Ae8865Da8F8e70FfFb0cBA869F961",
                 "USDS": "0xfF30586cD0F29eD462364C7e81375FC0C71219b1", "PYUSD": "0x8f1dF6D7F2db73eECE86a18b4381F4707b918FB1",
                 "FDUSD": "0xfAA9147190c2C2cc5B8387B4f49016bDB3380572", "RLUSD": "0x26C46B7aD0012cA71F2298ada567dC9Af14E7f2A",
                 "USD1": "0xF0d9bb015Cd7BfAb877B7156146dc09Bf461370d", "USDG": "0x14f0737d6b705259e521EA6E9E3506AC78dBd311",
                 "GHO": "0x3f12643D3f6f874d39C2a4c9f2Cd6f2DbAC877FC", "LUSD": "0x3D7aE7E594f2f2091Ad8798313450130d0Aba3a0",
                 "FRAX": "0xB9E1E3A9feFf48998E45Fa90847ed4D467E8BcfD", "TUSD": "0xec746eCF986E2927Abd291a2A1716c940100f8Ba",
                 "USDF": "0xb177857a1799aA5F7fEb5799Fdf12CbE8fdF78B1", "EURC": "0x04F84020Fdf10d9ee64D1dcC2986EDF2F556DA11",
                 "EUR": "0xb49f677943BC038e9857d61E7d053CaA2C1734C1"},
    "base": {"USDC": "0x7e860098F58bBFC8648a4311b374B1D669a2bc6B", "USDT": "0xf19d560eB8d2ADf07BD6D13ed03e1D11215721F9",
             "DAI": "0x591e79239a7d679378eC8c847e5038150364C78F", "USDE": "0x790181e93e9F4Eedb5b864860C12e4d2CffFe73B",
             "USDS": "0x2330aaE3bca5F05169d5f4597964D44522F62930", "EURC": "0xDAe398520e2B67cd3f27aeF9Cf14D93D927f8250",
             "EUR": "0xc91D87E81faB8f93699ECf7Ee9B44D11e1D53F0F"},
    "arbitrum": {"USDC": "0x50834F3163758fcC1Df9973b6e91f0F0F0434aD3", "USDT": "0x3f3f5dF88dC9F13eac63DF89EC16ef6e7E25DdE7",
                 "DAI": "0xc5C8E77B397E531B8EC06BFb0048328B30E9eCfB", "USDE": "0x88AC7Bca36567525A866138F03a6F6844868E0Bc",
                 "USDS": "0x37833E5b3fbbEd4D613a3e0C354eF91A42B81eeB", "EURC": "0xCF9752295D0ac9215461fA095faFEC1B854b849B",
                 "EUR": "0xA14d53bC1F1c0F31B4aA3BD109344E5009051a84"},
}
PEG_WATCH_BPS = float(os.getenv("PEG_WATCH_BPS", "50"))
PEG_DEPEG_BPS = float(os.getenv("PEG_DEPEG_BPS", "100"))
PEG_STALE_SEC = 2 * 86400
_SEL["latestRoundData"] = "feaf968c"


def chainlink_read(chain: str, feed: str) -> Tuple[float, int]:
    """(price, updatedAt) from an AggregatorV3 feed."""
    dec = _words(_eth_call(chain, feed, "0x" + _SEL["decimals"]))[0]
    w = _words(_eth_call(chain, feed, "0x" + _SEL["latestRoundData"]))
    if len(w) < 5 or not 0 < dec <= 36:
        raise RuntimeError("unexpected latestRoundData shape")
    ans = w[1] - (1 << 256) if w[1] >= 1 << 255 else w[1]
    if ans <= 0:
        raise RuntimeError("non-positive oracle answer")
    return ans / 10 ** dec, int(w[3])


def peg_label(dev_bps: float) -> str:
    a = abs(dev_bps)
    return "depeg" if a > PEG_DEPEG_BPS else "watch" if a > PEG_WATCH_BPS else "ok"


def build_peg_check(coin: str, chain: str) -> Dict[str, Any]:
    peg = PEG_CURRENCY.get(coin)
    feeds = PEG_FEEDS.get(chain, {})
    out: Dict[str, Any] = {"feed": "stablecoins", "query": {"coin": coin, "chain": chain}, "peg_currency": peg}
    if not peg or coin not in feeds:
        out["answer"] = {"label": "unknown", "confidence": 0.0,
                         "reason": "no verified on-chain price feed for {} on {}; we do not guess".format(coin, chain)}
        out["covered"] = {c: sorted(k for k in f if k != "EUR") for c, f in PEG_FEEDS.items()}
        return out
    now = int(time.time())
    px, upd = chainlink_read(chain, feeds[coin])
    ev: Dict[str, Any] = {"price_usd": round(px, 6), "oracle": feeds[coin], "oracle_updated_at": upd,
                          "oracle_age_sec": now - upd}
    target = 1.0
    if peg == "EUR":
        eur, eupd = chainlink_read(chain, feeds["EUR"])
        target = eur
        ev.update({"eur_usd": round(eur, 6), "eur_oracle": feeds["EUR"], "eur_oracle_age_sec": now - eupd})
        upd = min(upd, eupd)
    dev = (px / target - 1) * 10000
    ev["peg_target_usd"] = round(target, 6)
    out["deviation_bps"] = round(dev, 1)
    out["evidence"] = ev
    if now - upd > PEG_STALE_SEC:
        out["answer"] = {"label": "unknown", "confidence": 0.2,
                         "reason": "oracle not updated for {:.1f} days".format((now - upd) / 86400)}
    else:
        lab = peg_label(dev)
        out["answer"] = {"label": lab, "confidence": 0.75 if lab == "ok" else 0.7,
                         "reason": "{} {:+.1f} bps vs its {} peg (watch > {:.0f}, depeg > {:.0f} bps)".format(
                             coin, dev, peg, PEG_WATCH_BPS, PEG_DEPEG_BPS)}
    out["window"] = "latest oracle round"
    out["source"] = "Chainlink price feed read on-chain via public RPC (latestRoundData)"
    out["note"] = ("Chainlink stablecoin feeds update on a deviation threshold or heartbeat, so moves smaller than "
                   "that band do not show. Thresholds are assumptions being calibrated. Not financial advice.")
    return out



# ─────────────────────────────────────────────────────────────
# 3.59.0 /v1/stablecoins?view=chains: stablecoin supply by chain, read on-chain (ERC-20 totalSupply).
# Token addresses: the Aave address book table above (bgd-labs/aave-address-book, *_UNDERLYING), so every token is
# one Aave lists; names there separate native from bridged (USDCn vs USDCe, USDbC). Kind rules (no double counting):
#   native  = minted by the issuer on that chain (Circle USDC on chains where the book names native USDC, Ethereum
#             issuances, Tether USDt on Avalanche, FDUSD on BNB). Bridges lock native tokens on the home chain, so the
#             native sum already includes what backs bridged copies.
#   bridged = a copy backed by tokens locked elsewhere (USDC.e, USDbC, USDT0/OFT, Binance-Peg, Ethena USDe off Ethereum).
#   unknown = not verified either way: shown per chain, never added to the native total.
# Not covered: Tron and Solana (large USDT/USDC share), and coins Aave does not list. Ethereum USDT totalSupply also
# counts Tether's authorised-but-unissued treasury balance.
# ─────────────────────────────────────────────────────────────
_STABLE_COIN_OF = {"USDCN": "USDC", "USDCE": "USDC", "USDBC": "USDC", "MUSDC": "USDC", "USDT0": "USDT", "MUSDT": "USDT",
                   "DAIE": "DAI", "MDAI": "DAI", "WXDAI": "DAI"}
_STABLE_COINS = {"USDC", "USDT", "DAI", "USDS", "USDE", "PYUSD", "GHO", "RLUSD", "USDG", "FDUSD", "EURC", "FRAX",
                 "LUSD", "CRVUSD", "USDTB", "AUSD"}
_STABLE_NATIVE = {"ethereum": {"USDC", "USDT", "DAI", "USDS", "USDe", "PYUSD", "GHO", "RLUSD", "USDG", "EURC", "FRAX",
                               "LUSD", "crvUSD", "USDtb"},
                  "base": {"USDC", "EURC"}, "arbitrum": {"USDCn"}, "polygon": {"USDCn"}, "optimism": {"USDCn"},
                  "avalanche": {"USDC", "USDt", "EURC"}, "bnb": {"FDUSD"}}
_STABLE_BRIDGED = {"USDCe", "USDbC", "USDT0", "mUSDC", "mUSDT", "mDAI", "DAIe", "WXDAI"}
_STABLE_BRIDGED_ON = {"arbitrum": {"USDT", "DAI", "LUSD", "FRAX"}, "polygon": {"DAI"}, "optimism": {"USDT", "DAI", "LUSD"},
                      "bnb": {"USDC", "USDT"}, "gnosis": {"USDC"}}
STABLE_NOT_COVERED = ["Tron and Solana (together a large share of USDT and USDC)", "chains Aave V3 does not run on",
                      "stablecoins Aave does not list on a chain"]


def _stable_kind(chain: str, name: str) -> str:
    if name in _STABLE_NATIVE.get(chain, ()):
        return "native"
    if name in _STABLE_BRIDGED or name in _STABLE_BRIDGED_ON.get(chain, ()):
        return "bridged"
    if name == "USDe" and chain != "ethereum":
        return "bridged"  # Ethena USDe is minted on Ethereum and bridged as an OFT
    return "unknown"


def _build_stable_tokens() -> Dict[str, Dict[str, Tuple[str, str]]]:
    out: Dict[str, Dict[str, Tuple[str, str]]] = {}
    for chain, mk in AAVE_MARKETS.items():
        if chain == "ethereum-prime":
            continue  # same chain and tokens as ethereum
        for name in mk["assets"]:
            coin = _STABLE_COIN_OF.get(name.upper(), name.upper())
            if coin not in _STABLE_COINS:
                continue
            out.setdefault(chain, {})[name] = (coin if coin != "USDE" else "USDe", _stable_kind(chain, name))
    return out


STABLE_TOKENS = _build_stable_tokens()


def _stable_token_supply(chain: str, name: str) -> float:
    token = AAVE_MARKETS[chain]["assets"][name]
    dec = _words(_eth_call(chain, token, "0x" + _SEL["decimals"]))[0]
    return _words(_eth_call(chain, token, "0x" + _SEL["totalSupply"]))[0] / 10 ** dec


def build_stable_supply() -> Dict[str, Any]:
    jobs = {"{}:{}".format(ch, nm): (lambda ch=ch, nm=nm: _stable_token_supply(ch, nm))
            for ch, toks in STABLE_TOKENS.items() for nm in toks}
    res, errs = _parallel(jobs, workers=8)
    coins: Dict[str, Dict[str, Any]] = {}
    chains: Dict[str, Dict[str, float]] = {}
    for key, supply in res.items():
        ch, nm = key.split(":", 1)
        coin, kind = STABLE_TOKENS[ch][nm]
        c = coins.setdefault(coin, {"unit": "EUR" if coin == "EURC" else "USD", "native_usd": 0.0,
                                    "bridged_usd": 0.0, "unknown_usd": 0.0, "chains": {}})
        c[kind + "_usd"] += supply
        c["chains"].setdefault(ch, {"supply": 0.0, "kind": kind, "token": nm})
        c["chains"][ch]["supply"] += supply
        if coin == "EURC":
            continue  # EUR units stay out of the USD chain totals
        row = chains.setdefault(ch, {"native_usd": 0.0, "all_usd": 0.0})
        row["all_usd"] += supply
        if kind == "native":
            row["native_usd"] += supply
    for c in coins.values():
        for k in ("native_usd", "bridged_usd", "unknown_usd"):
            c[k] = round(c[k], 0)
        for v in c["chains"].values():
            v["supply"] = round(v["supply"], 0)
    chains = {k: {"native_usd": round(v["native_usd"], 0), "all_usd": round(v["all_usd"], 0)}
              for k, v in sorted(chains.items(), key=lambda kv: -kv[1]["all_usd"])}
    total = sum(c["native_usd"] for k, c in coins.items() if k != "EURC")
    return {"feed": "stablecoins", "view": "supply_by_chain", "total_native_usd": round(total, 0),
            "chains": chains, "coins": dict(sorted(coins.items(), key=lambda kv: -kv[1]["native_usd"])),
            "kinds": {"native": "minted by the issuer on that chain; summed in total_native_usd",
                      "bridged": "copy backed by tokens locked elsewhere; never added to the total (no double count)",
                      "unknown": "not verified native or bridged; shown, not added to the total"},
            "not_covered": STABLE_NOT_COVERED, "errors": errs,
            "source": "ERC-20 totalSupply read on-chain via public RPCs; token list from the Aave address book",
            "window": "latest block", "as_of": int(time.time()),
            "note": "Ethereum USDT supply includes Tether's unissued treasury balance. 1 token = 1 USD (EURC in EUR)."}


def validate_stablecoin_params(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    q = {k: (v[0] if v else "").strip() for k, v in query.items()}
    extra = set(q) - {"coin", "chain", "view"}
    if extra:
        return None, "Unknown parameter(s): " + ", ".join(sorted(extra)) + ". Use ?coin=USDC&chain=ethereum or ?view=chains"
    if not q:
        return {}, ""
    if "view" in q:
        if len(q) > 1 or q["view"].lower() != "chains":
            return None, "view takes only the value chains (?view=chains), no other parameters"
        return {"view": "chains"}, ""
    coin = q.get("coin", "").upper()
    if not re.fullmatch(r"[A-Z0-9]{2,10}", coin):
        return None, "coin must be a stablecoin symbol like USDC, USDT, USDe or EURC"
    chain = q.get("chain", "ethereum").lower() or "ethereum"
    if chain not in PEG_FEEDS:
        return None, "chain must be one of: " + ", ".join(PEG_FEEDS)
    return {"coin": coin, "chain": chain}, ""


def build_stablecoins_query(params: Dict[str, str]) -> Dict:
    if not params:
        return _cached("stablecoins", 600, build_stablecoins)[0]
    if params.get("view") == "chains":
        return _cached("stable_supply", 1800, build_stable_supply)[0]
    out = build_peg_check(params["coin"], params["chain"])
    if isinstance(out, dict):
        out["mica"] = mica_tag(params["coin"])
    return out


def stablecoins_price(params: Dict[str, str]) -> str:
    return "10000" if params else str(PRICE_OVERRIDE.get("/v1/stablecoins", PRICE_USDC_ATOMIC))


def yields_price(params: Dict[str, str]) -> str:
    if not params:
        return str(PRICE_OVERRIDE.get("/v1/yields", 5000))
    return "20000" if ("pool" in params or "park" in params) else "10000"



# ─────────────────────────────────────────────────────────────
# 3.63.0 /v1/brief: one-call market brief from our own feeds (zero upstream cost beyond what they already fetch).
# Each component carries its source feed, age and confidence; a component older than BRIEF_STALE_X x its feed's TTL
# (min 15 min) or that failed is dropped and listed under "dropped", so one stale part never poisons the brief.
# ─────────────────────────────────────────────────────────────
BRIEF_STALE_X = 3


def _brief_parts() -> Dict[str, Callable[[Dict], Optional[Dict[str, Any]]]]:
    def regime(d):
        dec = d.get("decision") or {}
        return {"value": dec.get("label"), "confidence": dec.get("confidence"),
                "reading": dec.get("reason"), "hint": dec.get("action_hint")} if dec.get("label") else None

    def prices(d):
        a = d.get("assets") or {}
        v = {c: {"usd": (a.get(c) or {}).get("usd"), "change_24h_pct": (a.get(c) or {}).get("change_24h_pct"),
                 "change_7d_pct": (a.get(c) or {}).get("change_7d_pct")} for c in ("BTC", "ETH") if a.get(c)}
        if not v:
            return None
        br = d.get("breadth") or {}
        return {"value": v, "confidence": 0.9, "reading": "breadth {} up / {} down over 24h".format(
            br.get("up_24h"), br.get("down_24h")) if br else None}

    def funding(d):
        top = (d.get("top_opportunities") or [None])[0]
        btc = (d.get("assets") or {}).get("BTC") or {}
        return {"value": {"btc_avg_annualized_pct": btc.get("avg_annualized_pct"), "widest_spread": top},
                "confidence": 0.8, "reading": "BTC funding {}%/yr across venues".format(btc.get("avg_annualized_pct"))
                } if (top or btc) else None

    def fear(d):
        return {"value": d.get("value"), "confidence": 0.7, "reading": "{} (7d avg {})".format(
            d.get("classification"), d.get("avg_7d"))} if d.get("value") is not None else None

    def gas(d):
        e, b = d.get("evm") or {}, d.get("base") or {}
        return {"value": {"ethereum_gwei": e.get("gas_price_gwei"), "base_gwei": b.get("gas_price_gwei")},
                "confidence": 0.9, "reading": None} if (e or b) else None

    def defi(d):
        g = ((d.get("movers") or {}).get("gainers_7d") or [None])[0]
        tot = d.get("total") or {}
        return {"value": {"tvl_usd": tot.get("total_tvl_usd"), "change_7d_pct": tot.get("change_7d_pct"),
                          "top_mover_7d": g}, "confidence": 0.7, "reading": None} if (tot or g) else None

    def events(d):
        n = d.get("next_high_impact")
        return {"value": {"risk_level": d.get("risk_level"), "next_high_impact": n}, "confidence": 0.8,
                "reading": "; ".join(d.get("why") or []) or None} if (n or d.get("risk_level")) else None

    def stables(d):
        al = d.get("depeg_alerts") or []
        return {"value": {"total_supply_usd": d.get("total_supply_usd"), "change_7d_pct": d.get("change_7d_pct"),
                          "depeg_alerts": len(al)}, "confidence": 0.7,
                "reading": "no depegs over $100M" if not al else "{} depeg alert(s)".format(len(al))}
    return {"regime": regime, "market_signal": prices, "funding_arb": funding, "fear_greed": fear,
            "gas_pulse": gas, "defi_tvl": defi, "event_risk": events, "stablecoins": stables}


def build_brief() -> Dict[str, Any]:
    parts = _brief_parts()
    keys = [k for k in parts if k in FEEDS_BY_KEY]

    def one(k):
        f = FEEDS_BY_KEY[k]
        return _cached(f["key"], f["ttl"], f["builder"])
    got, errs = _parallel({k: (lambda k=k: one(k)) for k in keys}, workers=4)
    out: Dict[str, Any] = {"feed": "brief", "components": {}, "dropped": {}}
    for k in keys:
        if k in errs:
            out["dropped"][k] = "fetch failed: " + errs[k][:120]
            continue
        data, meta = got[k]
        limit = max(900, BRIEF_STALE_X * FEEDS_BY_KEY[k]["ttl"])
        if meta.get("stale") or (meta.get("age_sec") or 0) > limit:
            out["dropped"][k] = "stale ({} s old, limit {} s)".format(meta.get("age_sec"), limit)
            continue
        try:
            c = parts[k](data or {})
        except Exception as exc:  # noqa: BLE001
            c, out["dropped"][k] = None, "unreadable: " + str(exc)[:80]
        if c:
            c.update({"source_feed": FEEDS_BY_KEY[k]["path"], "age_sec": meta.get("age_sec")})
            out["components"][k] = c
        elif k not in out["dropped"]:
            out["dropped"][k] = "no value in the source answer"
    reg = (out["components"].get("regime") or {}).get("value")
    ev = ((out["components"].get("event_risk") or {}).get("value") or {}).get("risk_level")
    out["headline"] = "Regime {}; event risk {}; {} of {} components fresh.".format(
        reg or "unknown", ev or "unknown", len(out["components"]), len(keys))
    out["as_of"] = int(time.time())
    out["note"] = ("Composed from our own feeds; each component keeps its source feed and age. For depth, buy the "
                   "source feed. Not financial advice.")
    return out



# ─────────────────────────────────────────────────────────────
# 3.64.0 /v1/token-risk?token=0x..&chain=: EVM token risk FLAGS from chain state only (no paid scanner).
# Wording rule (CHALLENGE_PASS 2026-12-11): report flags and what is NOT checked; never "scam" or "safe".
# Checks: contract code exists; EIP-1967 implementation/admin/beacon slots and EIP-1167 minimal proxy; owner() and
# whether it is renounced (zero address); privileged function selectors present in the (implementation) bytecode
# (PUSH4 + selector: a heuristic, presence is not proof of use). Selectors computed with keccak.
# Storage slots per EIP-1967: implementation = keccak("eip1967.proxy.implementation") - 1, etc.
# ─────────────────────────────────────────────────────────────
EIP1967_IMPL = "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc"
EIP1967_ADMIN = "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103"
EIP1967_BEACON = "0xa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50"
TOKEN_FLAG_SELECTORS = {
    "can_mint": ("40c10f19", "a0712d68"),
    "can_pause": ("8456cb59",),
    "has_blacklist": ("f9f92be4", "44337ea1", "fe575a87", "153b0d1e", "9c0db5f3"),
    "can_change_fees": ("69fe0e2d", "c4081a4c", "437823ec"),
    "can_limit_tx": ("ec28438a",),
    "trading_switch": ("c2e5ec04", "8a8c523c"),
    "upgradeable_by_function": ("3659cfe6", "4f1ef286"),
}
TOKEN_NOT_CHECKED = ["buy/sell tax by swap simulation", "holder and LP concentration", "liquidity lock",
                     "audits and source verification", "off-chain issuer controls", "what the privileged functions "
                     "actually do (presence of a selector is not proof)"]


def _rpc_chain(chain: str, method: str, params: List) -> Any:
    last: Optional[Exception] = None
    for url in LEND_RPCS[chain]:
        try:
            return _rpc(url, method, params, timeout=8)
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise RuntimeError("{} RPC failed: {}".format(chain, str(last)[:120]))


def _slot_addr(chain: str, token: str, slot: str) -> Optional[str]:
    v = _rpc_chain(chain, "eth_getStorageAt", [token, slot, "latest"]) or "0x0"
    n = int(v, 16) if isinstance(v, str) else 0
    return "0x" + hex(n)[2:].rjust(40, "0")[-40:] if n else None


def bytecode_flags(code_hex: str) -> Dict[str, bool]:
    code = code_hex.lower().replace("0x", "")
    return {flag: any(("63" + sel) in code for sel in sels) for flag, sels in TOKEN_FLAG_SELECTORS.items()}


def build_token_risk(chain: str, token: str) -> Dict[str, Any]:
    code = _rpc_chain(chain, "eth_getCode", [token, "latest"]) or "0x"
    out: Dict[str, Any] = {"feed": "token_risk", "chain": chain, "token": token,
                           "contract": {"has_code": len(code) > 2, "code_bytes": max(0, (len(code) - 2) // 2)}}
    if re.fullmatch(r"0xef0100[0-9a-f]{40}", code.lower()):   # EIP-7702: a wallet that delegates to a contract, not a token
        out["contract"] = {"has_code": False, "code_bytes": 23, "eip7702_delegate": "0x" + code.lower()[8:]}
        out["flags"] = ["no_contract_code"]
        out["answer"] = {"summary": "a wallet address with an EIP-7702 delegation on {}, not a token".format(chain), "flag_count": 1}
        out["not_checked"] = TOKEN_NOT_CHECKED
        return out
    if len(code) <= 2:
        out["flags"] = ["no_contract_code"]
        out["answer"] = {"summary": "no contract at this address on {}".format(chain), "flag_count": 1}
        out["not_checked"] = TOKEN_NOT_CHECKED
        return out
    sym, dec = _erc20_meta(chain, token)
    try:
        supply = _words(_eth_call(chain, token, "0x" + _SEL["totalSupply"]))[0] / 10 ** dec
    except Exception:  # noqa: BLE001
        supply = None
    out["erc20"] = {"symbol": sym, "decimals": dec, "total_supply": supply}
    proxy: Dict[str, Any] = {"eip1167_minimal_proxy": "363d3d373d3d3d363d73" in code.lower()}
    for name, slot in (("implementation", EIP1967_IMPL), ("admin", EIP1967_ADMIN), ("beacon", EIP1967_BEACON)):
        try:
            proxy[name] = _slot_addr(chain, token, slot)
        except Exception:  # noqa: BLE001
            proxy[name] = None
    impl_code = code
    if proxy.get("eip1167_minimal_proxy"):
        i = code.lower().index("363d3d373d3d3d363d73") + 20
        proxy["implementation"] = "0x" + code[i:i + 40]
    if proxy.get("implementation"):
        try:
            impl_code = _rpc_chain(chain, "eth_getCode", [proxy["implementation"], "latest"]) or code
        except Exception:  # noqa: BLE001
            impl_code = code
    proxy["is_proxy"] = bool(proxy.get("implementation") or proxy.get("beacon") or proxy.get("eip1167_minimal_proxy"))
    out["proxy"] = proxy
    owner = None
    for sel in ("8da5cb5b", "893d20e8"):  # owner(), getOwner()
        try:
            w = _words(_eth_call(chain, token, "0x" + sel))
            owner = "0x" + hex(w[0])[2:].rjust(40, "0")
            break
        except Exception:  # noqa: BLE001
            continue
    out["ownership"] = {"owner": owner, "renounced": owner == "0x" + "0" * 40 if owner else None,
                        "owner_function": owner is not None}
    fl = bytecode_flags(impl_code)
    out["privileged_functions"] = fl
    flags = []
    if proxy["is_proxy"]:
        flags.append("upgradeable_proxy")
    if owner and not out["ownership"]["renounced"]:
        flags.append("active_owner")
    flags += [k for k, v in fl.items() if v]
    out["flags"] = flags
    out["answer"] = {"summary": "{} flag(s): {}".format(len(flags), ", ".join(flags) if flags else "none found by "
                                                                                             "these checks"),
                     "flag_count": len(flags),
                     "reading": "Flags describe powers the code or its owner has; they are common in legitimate tokens "
                                "(USDC is an upgradeable proxy with a blacklist). This is not a verdict."}
    out["not_checked"] = TOKEN_NOT_CHECKED
    out["source"] = "eth_getCode, eth_getStorageAt (EIP-1967 slots) and eth_call via public RPCs"
    out["as_of"] = int(time.time())
    return out


def validate_token_risk(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    q = {k: (v[0] if v else "").strip() for k, v in query.items()}
    extra = set(q) - {"token", "chain"}
    if extra:
        return None, "Unknown parameter(s): " + ", ".join(sorted(extra)) + ". Use ?token=0x...&chain=base"
    tok = q.get("token", "")
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", tok):
        return None, "token must be a contract address: 0x + 40 hex characters"
    ch = (q.get("chain") or "base").lower()
    if ch not in LEND_RPCS or ch == "ethereum-prime":
        return None, "chain must be one of: " + ", ".join(c for c in LEND_RPCS if c != "ethereum-prime")
    return {"token": tok.lower(), "chain": ch}, ""


def build_token_risk_query(params: Dict[str, str]) -> Dict[str, Any]:
    return build_token_risk(params["chain"], params["token"])


# ─────────────────────────────────────────────────────────────
# 3.95.0 /v1/verdict, reworked in 3.96.0 after three outside reviews (Grok, GPT, a third reviewer).
# ONE answer per call, composed only from direct on-chain reads (no third-party scanner, no DefiLlama).
# ?token=0x..&chain= ($0.02) and ?pool=ETH-USDC[&chain=][&range=] ($0.05).
# Four independent dimensions, each low / elevated / critical / unknown (economic: favourable / mixed / unfavourable /
# unknown; n/a or not_tested = neutral): contract, trading, liquidity, economic. Decision, never "safe":
#   AVOID                          any critical or unfavourable dimension
#   INSUFFICIENT_DATA              contract or liquidity (or pool economics) could not be read
#   CAUTION                        any elevated dimension, except admin powers on a recognized Aave V3 reserve
#   NO_MATERIAL_RED_FLAGS_DETECTED none of the above, in the checks listed under not_checked
# Aave listing is CONTEXT (recognized_protocol_reserve), not a free pass: admin powers (proxy, owner, mint, pause,
# blacklist) are always listed as elevated; on a recognized reserve they alone do not move the decision to CAUTION,
# but every other finding (peg, frozen reserve, thin liquidity, honeypot-style switches) still does. Confidence =
# share of the expected inputs that were actually read. On Base the
# trading dimension comes from a simulated buy and sell (3.109.0); on other chains it is "not_tested". Holder
# concentration, pair age and LP lock are NOT run yet; thresholds are assumptions, nothing is backtested yet. Every
# computed verdict is appended to history/verdict-log.jsonl so a forward-looking backtest dataset exists.
# ─────────────────────────────────────────────────────────────
VERDICT_HONEYPOT = ("can_change_fees", "can_limit_tx", "trading_switch")
VERDICT_ADMIN = ("upgradeable_proxy", "active_owner", "can_mint", "can_pause", "has_blacklist", "upgradeable_by_function")
VERDICT_LIQ_CRITICAL_USD = 2000.0
VERDICT_LIQ_THIN_USD = 25000.0
VERDICT_RESERVE_DEEP_USD = 1_000_000.0
VERDICT_LOG_PATH = os.path.join(DATA_DIR, "history", "verdict-log.jsonl")
VERDICT_LOG_MAX = 20 * 1024 * 1024
VERDICT_SOURCES = [
    {"input": "contract code, EIP-1967 slots, owner(), owner type", "source": "public EVM RPC (eth_getCode, eth_getStorageAt, eth_call)",
     "terms": "RPC provider terms; public chain state", "commercial": "verify per provider", "checked": "2026-12-21"},
    {"input": "Aave V3 reserve status and liquidity", "source": "Aave V3 pool contract, on-chain", "terms": "public chain state",
     "commercial": "yes", "checked": "2026-12-21"},
    {"input": "stablecoin peg", "source": "Chainlink price feeds, read on-chain", "terms": "public chain state",
     "commercial": "yes", "checked": "2026-12-21"},
    {"input": "token and pool liquidity depth", "source": "Uniswap v3 pool token balances, on-chain", "terms": "public chain state",
     "commercial": "yes", "checked": "2026-12-21"},
    {"input": "simulated buy, sell and owner powers (Base)", "source": "eth_simulateV1 on a public Base RPC",
     "terms": "RPC provider terms; public chain state", "commercial": "verify per provider", "checked": "2026-12-22"},
    {"input": "pool fee APR and expected IL", "source": "Uniswap v3 feeGrowth on-chain; Binance daily closes (volatility)",
     "terms": "chain state; Binance public market data already used by other feeds", "commercial": "as used by /v1/pool-check",
     "checked": "2026-12-21"}]
VERDICT_NOT_CHECKED = ["buy/sell simulation and real tax (trading is not_tested; the simulation runs on Base)", "holder and deployer concentration",
                       "pair age and launch history", "liquidity on Aerodrome, Uniswap v2 and other venues (only Uniswap v3 vs USDC or WETH is read)", "liquidity lock", "liquidity trend over time",
                       "audits and source verification", "off-chain issuer controls",
                       "what privileged functions actually do (presence of a selector is not proof)",
                       "smart-contract risk of the DEX or lending protocol itself"]
_LVL = {"low": 0, "favourable": 0, "n/a": 0, "not_tested": 0, "elevated": 1, "mixed": 1, "critical": 2, "unfavourable": 2}


def _dim(level: str, why: str, **extra: Any) -> Dict[str, Any]:
    return dict({"level": level, "why": why}, **extra)


def verdict_decide(dims: Dict[str, Dict[str, Any]], recognized: bool) -> Tuple[str, str]:
    """(decision, one-line reason) from the four dimensions. Pure."""
    bad = [k for k, d in dims.items() if _LVL.get(d["level"], 0) == 2]
    if bad:
        return "AVOID", "; ".join("{}: {}".format(k, dims[k]["why"]) for k in bad)
    unk = [k for k in ("contract", "liquidity", "economic") if k in dims and dims[k]["level"] == "unknown"]
    if unk:
        return "INSUFFICIENT_DATA", "; ".join("{}: {}".format(k, dims[k]["why"]) for k in unk)
    soft = [k for k, d in dims.items() if _LVL.get(d["level"], 0) == 1 and not (recognized and d.get("admin_only"))]
    if soft:
        return "CAUTION", "; ".join("{}: {}".format(k, dims[k]["why"]) for k in soft)
    ctx = [d["why"] for d in dims.values() if d.get("admin_only") and d["level"] == "elevated"]
    return "NO_MATERIAL_RED_FLAGS_DETECTED", ("no material red flags in the checks run" +
                                              ("; context: " + "; ".join(ctx) if ctx else ""))


def verdict_token_dims(chain: str, token: str, risk: Optional[Dict[str, Any]], listing: Optional[Tuple[str, str]],
                       reserve: Optional[Dict[str, Any]], peg: Optional[Dict[str, Any]],
                       liq: Optional[Dict[str, Any]], owner_kind: Optional[str],
                       sim: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Rule engine over already-read inputs (testable without RPC). Inputs that failed to read are None."""
    recognized = bool(listing)
    flags = list((risk or {}).get("flags") or [])
    expected = read = 0
    # contract
    expected += 1
    if risk is None:
        contract = _dim("unknown", "contract could not be read")
    elif "no_contract_code" in flags:
        read += 1
        contract = _dim("unknown", "no token contract at this address on {} (wrong chain, or a wallet address?)".format(chain))
    else:
        read += 1
        hp = [f for f in VERDICT_HONEYPOT if f in flags]
        adm = [f for f in VERDICT_ADMIN if f in flags]
        extra_ctrl = [f for f in ("active_owner", "can_mint", "has_blacklist") if f in flags]
        owner_txt = {"wallet": "owner is a single wallet", "contract": "owner is a contract (multisig or timelock not identified)"}.get(owner_kind or "", "")
        if not recognized and (len(hp) >= 2 or (hp and extra_ctrl)):
            contract = _dim("critical", "owner-controlled trading switches ({}) on a token with no vetted listing".format(", ".join(hp + adm[:2])))
        elif hp:
            contract = _dim("elevated", "trading switches present ({})".format(", ".join(hp)))
        elif adm:
            contract = _dim("elevated", "admin powers: {}{}".format(", ".join(adm), "; " + owner_txt if owner_txt else ""),
                            admin_only=True)
        else:
            contract = _dim("low", "no privileged powers found by the selector scan")
    # trading
    if (reserve or {}).get("reserve_flags") and (not reserve["reserve_flags"].get("active", True) or reserve["reserve_flags"].get("paused")):
        trading = _dim("critical", "Aave reserve is paused or inactive")
    elif (peg or {}).get("answer", {}).get("label") == "depeg":
        trading = _dim("critical", "stablecoin depeg ({:+.0f} bps)".format(peg.get("deviation_bps") or 0))
    elif (peg or {}).get("answer", {}).get("label") == "watch" or ((reserve or {}).get("reserve_flags") or {}).get("frozen"):
        trading = _dim("elevated", "off peg ({:+.0f} bps) or reserve frozen".format((peg or {}).get("deviation_bps") or 0))
    elif (peg or {}).get("answer", {}).get("label") == "ok":
        trading = _dim("low", "on peg ({:+.0f} bps); buy/sell simulation not run".format(peg.get("deviation_bps") or 0))
    elif (sim or {}).get("tested"):
        trading = sim_trading_dim(sim)
    else:
        trading = _dim("not_tested", "buy/sell not simulated: {}; no peg feed for this token".format(
            (sim or {}).get("why") or "the simulation covers tokens on Base that Aave does not list"))
    if sim is not None:
        expected += 1
        read += 1 if sim.get("tested") else 0
    if listing:
        expected += 1
        read += 1 if reserve else 0
    if peg is not None or (listing and _STABLE_COIN_OF.get(listing[0].upper(), listing[0].upper()) in PEG_FEEDS.get(chain, {})):
        expected += 1
        read += 1 if peg else 0
    # liquidity
    expected += 1
    if recognized:
        av = (reserve or {}).get("available_usd")
        if av is None:
            liquidity = _dim("unknown", "Aave withdrawable liquidity could not be read")
        else:
            read += 1
            liquidity = (_dim("low", "${:,.0f} withdrawable from the Aave reserve".format(av)) if av >= VERDICT_RESERVE_DEEP_USD
                         else _dim("elevated", "only ${:,.0f} withdrawable from the Aave reserve".format(av)))
    elif liq is None:
        liquidity = _dim("unknown", "no pool against USDC or WETH found or readable on the exchanges we read")
    else:
        read += 1
        d = liq["depth_usd"]
        venue = liq.get("venue") or "Uniswap v3"
        unread = "" if (sim or {}).get("venue") else " (Aerodrome, v2 and other venues are not checked)"
        liquidity = (_dim("elevated", "little liquidity found: ${:,.0f} in the best {} pool vs USDC or WETH{}".format(d, venue, unread)) if d < VERDICT_LIQ_CRITICAL_USD
                     else _dim("elevated", "thin pool depth ${:,.0f} ({})".format(d, venue)) if d < VERDICT_LIQ_THIN_USD
                     else _dim("low", "pool depth ${:,.0f}".format(d)))
    if "active_owner" in flags:
        expected += 1
        read += 1 if owner_kind else 0
    dims = {"contract": contract, "trading": trading, "liquidity": liquidity, "economic": _dim("n/a", "not applicable to a single token")}
    decision, why = verdict_decide(dims, recognized)
    return {"decision": decision, "confidence": round(0.9 * read / expected, 2) if expected else 0.0, "reason": why,
            "dimensions": dims, "recognized_protocol_reserve": recognized,
            "factors": {"flags": flags, "reserve_flags": (reserve or {}).get("reserve_flags"), "owner_kind": owner_kind,
                        "trade_test": sim_brief(sim),
                        "pool_depth_usd": (liq or {}).get("depth_usd"), "peg_label": ((peg or {}).get("answer") or {}).get("label")}}


def _aave_listing(chain: str, token: str) -> Optional[Tuple[str, str]]:
    mk = AAVE_MARKETS.get(chain)
    if not mk:
        return None
    for sym, addr in mk["assets"].items():
        if addr.lower() == token.lower():
            return sym, addr
    return None


def _token_usd(chain: str, token: str, dec: int) -> Optional[float]:
    """USD price of a quote token: USDC-like stables = 1, others via the Aave oracle."""
    try:
        return _aave_usd(chain, token)
    except Exception:  # noqa: BLE001
        return None


def verdict_token_liquidity(chain: str, token: str) -> Optional[Dict[str, Any]]:
    """Best Uniswap v3 pool of token vs USDC or WETH: two-sided depth in USD from the quote balance (x2)."""
    fac = UNI_V3_FACTORY.get(chain)
    if not fac:
        return None
    best = None
    for qsym in ("USDC", "WETH"):
        q = _pool_token(chain, qsym)
        if not q or q.lower() == token.lower():
            continue
        try:
            usd = _token_usd(chain, q, 0)
            qdec = _erc20_decimals(chain, q)
        except Exception:  # noqa: BLE001
            continue
        if not usd:
            continue
        for fee in UNI_V3_FEES:
            try:
                w = _words(_eth_call(chain, fac, "0x" + UNI_SEL["getPool"] + _addr_arg(token) + _addr_arg(q) + hex(fee)[2:].rjust(64, "0")))
                if not w or not w[0]:
                    continue
                pool = "0x" + hex(w[0])[2:].rjust(40, "0")
                bal = _words(_eth_call(chain, q, "0x" + _SEL["balanceOf"] + _addr_arg(pool)))[0] / 10 ** qdec
            except Exception:  # noqa: BLE001
                continue
            depth = 2 * bal * usd
            if best is None or depth > best["depth_usd"]:
                best = {"pool": pool, "quote": qsym, "fee_tier_bps": fee / 100, "depth_usd": round(depth, 2)}
    return best


# ─────────────────────────────────────────────────────────────
# 3.109.0 TRADE SIMULATION (Base). eth_simulateV1 runs a chain of calls on live chain state with a made-up wallet that
# holds ETH in the simulation only: nothing is signed, sent or spent. Three steps:
#   1 find the deepest pool against WETH or USDC (Uniswap v2 and v3, Aerodrome, Aerodrome Slipstream)
#   2 buy, then sell everything in the next block; a failed sale is repeated an hour later, so a cooldown is not
#     mistaken for a trap. Taxes = tokens that left the pool vs arrived in the wallet, and the reverse on the sale
#   3 act as owner(): buy, let the owner use the powers found in the bytecode (pause, stop trading, blacklist, raise the
#     fee), then sell. That turns "the function exists" into "the owner can block this sale today"
# Tokens can try to detect a simulation, so the wallet is random per run and calls carry a gas price. Router and factory
# addresses were read back from the contracts on 2026-12-22 (router.factory()). Uniswap v4 is not covered. Only public
# RPCs are used, never the metered Alchemy key. TRADE_SIM=0 switches it off.
# ─────────────────────────────────────────────────────────────
TRADE_SIM = os.getenv("TRADE_SIM", "1") == "1"
SIM_RPCS = {"base": ["https://base-rpc.publicnode.com", "https://mainnet.base.org"]}
SIM_BASE = {
    "weth": "0x4200000000000000000000000000000000000006", "usdc": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
    "v2_factory": "0x8909dc15e40173ff4699343b6eb8132c65e18ec6", "v2_router": "0x4752ba5dbc23f44d87826276bf6fd6b1c372ad24",
    "v3_factory": "0x33128a8fc17869897dce68ed026d694621f6fdfd", "v3_router": "0x2626664c2603336e57b271c5c0b26f421741e481",
    "aero_factory": "0x420dd381b31aef6683db6b902084cb0ffece40da", "aero_router": "0xcf77a3ba9a5ca399b7c97c74d54e5b1beb874e43",
    "cl_factory": "0x5e7bb104d84c7cb9b682aac2f3d509f5f406809a", "cl_router": "0xbe6d8f0d05cc4be24d5167a3ef062215be6d18a5"}
SIM_ROUTER_KEY = {"Uniswap v2": "v2_router", "Uniswap v3": "v3_router", "Aerodrome": "aero_router",
                  "Aerodrome Slipstream": "cl_router"}
SIM_ETH_IN = 5 * 10 ** 15                      # 0.005 ETH: small, so price impact stays low in any pool worth trading
SIM_MIN_POOL_USD = 250.0                       # quote-token side of the pool
SIM_TAX_ELEVATED, SIM_TAX_CRITICAL = 10.0, 50.0   # percent; assumptions, like the other verdict thresholds
SIM_DEADLINE_SEC = 25
SIM_UINT_MAX = 2 ** 256 - 1
SIM_TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


def _sim_u(v: int) -> str:
    return hex(v)[2:].rjust(64, "0")


# (what the owner tries, selector, arguments for this buyer); only selectors present in the bytecode are tried
SIM_OWNER_ACTIONS: Tuple[Tuple[str, str, Callable[[str], str]], ...] = (
    ("pause all transfers", "8456cb59", lambda w: ""),
    ("stop trading", "c2e5ec04", lambda w: _sim_u(0)),
    ("blacklist the buyer", "f9f92be4", _addr_arg),
    ("blacklist the buyer", "0ecb93c0", _addr_arg),
    ("blacklist the buyer", "153b0d1e", lambda w: _addr_arg(w) + _sim_u(1)),
    ("blacklist the buyer", "455a4396", lambda w: _addr_arg(w) + _sim_u(1)),
    ("raise the fee to 99%", "69fe0e2d", lambda w: _sim_u(99)),
    ("raise the fee to 99%", "061c82d0", lambda w: _sim_u(99)),
    ("raise the fee to 99%", "c647b20e", lambda w: _sim_u(99) + _sim_u(99)),
    ("raise the fee to 99%", "0b78f9c0", lambda w: _sim_u(99) + _sim_u(99)),
    ("cut the maximum sale to zero", "ec28438a", lambda w: _sim_u(0)),
)


def _sim_ok(call: Dict[str, Any]) -> bool:
    return call.get("status") == "0x1"


def _sim_uint(call: Dict[str, Any]) -> int:
    w = _words(str(call.get("returnData") or "0x")[2:]) if _sim_ok(call) else []
    return w[0] if w else 0


def _sim_error(call: Dict[str, Any]) -> str:
    """Why a simulated trade failed, in our own words. The token's raw text is never passed on: its author controls it,
    and AI agents read our answers."""
    raw = str((call.get("error") or {}).get("data") or call.get("returnData") or "")
    try:
        txt = bytes.fromhex(raw[2:]).decode("latin-1").lower()
    except ValueError:
        txt = ""
    for needle, plain in (("paused", "transfers are paused"), ("blacklist", "the wallet is blacklisted"),
                          ("trading", "the token says trading is not open"), ("transfer_from_failed", "the token refused the transfer"),
                          ("transfer_failed", "the token refused the transfer")):
        if needle in txt:
            return plain
    return "the trade was rejected"


def _sim_moved(call: Dict[str, Any], token: str, frm: str = "", to: str = "") -> int:
    """Token units moved out of frm or into to, from the simulated Transfer events."""
    total = 0
    for log in call.get("logs") or []:
        t = log.get("topics") or []
        if str(log.get("address")).lower() != token or len(t) != 3 or t[0] != SIM_TRANSFER_TOPIC:
            continue
        if (not frm or t[1][-40:].lower() == frm[2:]) and (not to or t[2][-40:].lower() == to[2:]):
            total += int(str(log.get("data") or "0x")[2:] or "0", 16)
    return total


class TradeSim:
    """One simulation run for one token on Base."""

    def __init__(self, token: str):
        self.token = token.lower()
        self.wallet = "0x" + secrets.token_hex(20)
        self.deadline = time.monotonic() + SIM_DEADLINE_SEC

    def rpc(self, method: str, params: List) -> Any:
        last: Optional[Exception] = None
        for url in SIM_RPCS["base"]:
            left = self.deadline - time.monotonic()
            if left <= 1:
                raise RuntimeError("trade simulation ran out of time")
            try:
                return _rpc(url, method, params, timeout=int(min(8, max(1, left))))
            except Exception as exc:  # noqa: BLE001
                last = exc
        raise RuntimeError("trade simulation unavailable: {}".format(str(last)[:120]))

    def run(self, blocks: List[Dict[str, Any]], at: str = "latest") -> List[Dict[str, Any]]:
        out = self.rpc("eth_simulateV1", [{"blockStateCalls": blocks, "validation": False}, at])
        if not isinstance(out, list) or len(out) < len(blocks):
            raise RuntimeError("unexpected eth_simulateV1 answer")
        if len(out[0].get("calls") or []) != len(blocks[0]["calls"]) or len(out[-1].get("calls") or []) != len(blocks[-1]["calls"]):
            raise RuntimeError("incomplete eth_simulateV1 answer")
        return out

    def call(self, to: str, data: str, frm: str = "", value: int = 0) -> Dict[str, str]:
        c = {"from": frm or self.wallet, "to": to, "data": "0x" + data, "gas": hex(5_000_000)}
        if value:
            c["value"] = hex(value)
        return c

    def pools(self) -> List[Dict[str, Any]]:
        """Every pool of the token against WETH and USDC, deepest first."""
        b, ask, meta = SIM_BASE, [], []
        for q in ("weth", "usdc"):
            if b[q] == self.token:
                continue
            pair = _addr_arg(self.token) + _addr_arg(b[q])
            ask.append(self.call(b["v2_factory"], "e6a43905" + pair))
            meta.append(("Uniswap v2", q, 0))
            for venue, factory, sel, params in (("Uniswap v3", "v3_factory", "1698ee82", (100, 500, 3000, 10000)),
                                                ("Aerodrome", "aero_factory", "79bc57d5", (0, 1)),
                                                ("Aerodrome Slipstream", "cl_factory", "28af8d0b", (1, 50, 100, 200, 2000))):
                for x in params:
                    ask.append(self.call(b[factory], sel + pair + _sim_u(x)))
                    meta.append((venue, q, x))
        found = []
        for (venue, q, x), r in zip(meta, self.run([{"calls": ask}])[0]["calls"]):
            if _sim_uint(r):
                found.append({"venue": venue, "quote": q, "param": x, "pool": "0x" + hex(_sim_uint(r))[2:].rjust(40, "0")})
        if not found:
            return []
        bal = self.run([{"calls": [self.call(b[p["quote"]], "70a08231" + _addr_arg(p["pool"])) for p in found]}])[0]["calls"]
        eth_usd = None
        if any(p["quote"] == "weth" for p in found):
            eth_usd = _token_usd("base", b["weth"], 18)
            if not eth_usd:
                raise RuntimeError("no ETH price to size the pools")
        for p, r in zip(found, bal):
            p["quote_usd"] = round(_sim_uint(r) / 1e18 * eth_usd if p["quote"] == "weth" else _sim_uint(r) / 1e6, 2)
        return sorted(found, key=lambda p: -p["quote_usd"])

    def swap(self, p: Dict[str, Any], tin: str, tout: str, amount: int) -> Dict[str, str]:
        b, me, dl = SIM_BASE, _addr_arg(self.wallet), _sim_u(2 ** 40)
        i, o, n, x = _addr_arg(tin), _addr_arg(tout), _sim_u(amount), _sim_u(p["param"])
        zero = _sim_u(0)
        if p["venue"] == "Uniswap v2":
            data = "5c11d795" + n + zero + _sim_u(160) + me + dl + _sim_u(2) + i + o
        elif p["venue"] == "Aerodrome":
            data = "88cd821e" + n + zero + _sim_u(160) + me + dl + _sim_u(1) + i + o + x + _addr_arg(b["aero_factory"])
        elif p["venue"] == "Uniswap v3":
            data = "04e45aaf" + i + o + x + me + n + zero + zero
        else:
            data = "a026383e" + i + o + x + me + dl + n + zero + zero
        return self.call(b[SIM_ROUTER_KEY[p["venue"]]], data)

    def buy_block(self, p: Dict[str, Any], usdc_in: int) -> Dict[str, Any]:
        """Fund the wallet, approve, buy. The last call reads the token balance, the one before it is the buy."""
        b = SIM_BASE
        calls = [self.call(b["weth"], "d0e30db0", value=SIM_ETH_IN)]
        if p["quote"] == "usdc":
            calls += [self.call(b["weth"], "095ea7b3" + _addr_arg(b["v3_router"]) + _sim_u(SIM_UINT_MAX)),
                      self.swap({"venue": "Uniswap v3", "param": 500}, b["weth"], b["usdc"], SIM_ETH_IN)]
        q, router = b[p["quote"]], b[SIM_ROUTER_KEY[p["venue"]]]
        buy = self.swap(p, q, self.token, usdc_in if p["quote"] == "usdc" else SIM_ETH_IN)
        buy["gasPrice"] = hex(10 ** 8)
        calls += [self.call(q, "095ea7b3" + _addr_arg(router) + _sim_u(SIM_UINT_MAX)), buy,
                  self.call(self.token, "70a08231" + _addr_arg(self.wallet))]
        return {"stateOverrides": {self.wallet: {"balance": hex(10 ** 20)}}, "calls": calls}

    def sell_block(self, p: Dict[str, Any], amount: int) -> Dict[str, Any]:
        q, router = SIM_BASE[p["quote"]], SIM_BASE[SIM_ROUTER_KEY[p["venue"]]]
        read = self.call(q, "70a08231" + _addr_arg(self.wallet))
        sell = self.swap(p, self.token, q, amount)
        sell["gasPrice"] = hex(10 ** 8)
        return {"calls": [read, self.call(self.token, "095ea7b3" + _addr_arg(router) + _sim_u(SIM_UINT_MAX)), sell, read]}

    def round_trip(self, p: Dict[str, Any], amount: int, usdc_in: int, owner_call: Optional[Dict[str, str]] = None,
                   delayed: bool = False) -> Dict[str, Any]:
        """Buy, optionally let the owner act, sell the whole balance."""
        blocks, at = [self.buy_block(p, usdc_in)], "latest"
        if owner_call:
            blocks.append({"stateOverrides": {owner_call["from"]: {"balance": hex(10 ** 18)}}, "calls": [owner_call]})
        blocks.append(self.sell_block(p, amount))
        if delayed:                              # the sale one hour and 20 blocks after the purchase
            head = self.rpc("eth_getBlockByNumber", ["latest", False])
            at, n, ts = head["number"], int(head["number"], 16), int(head["timestamp"], 16)
            blocks[0]["blockOverrides"] = {"number": hex(n + 1), "time": hex(ts + 2)}
            blocks[-1]["blockOverrides"] = {"number": hex(n + 21), "time": hex(ts + 3602)}
        out = self.run(blocks, at)
        sell = out[-1]["calls"]
        got = _sim_uint(sell[3]) - _sim_uint(sell[0])
        return {"ok": _sim_ok(sell[2]) and got > 0, "got": got, "sell": sell[2],
                "owner_ok": _sim_ok(out[1]["calls"][0]) if owner_call else None}

    def owner_test(self, p: Dict[str, Any], amount: int, usdc_in: int, normal: int, owner: str, code_at: str) -> Dict[str, Any]:
        code = str(self.rpc("eth_getCode", [code_at, "latest"]) or "").lower()
        tried: List[Dict[str, str]] = []
        for label, sel, args in SIM_OWNER_ACTIONS:
            if ("63" + sel) not in code or any(t["action"] == label and t["result"] not in ("refused", "could not run") for t in tried):
                continue
            try:
                r = self.round_trip(p, amount, usdc_in, self.call(self.token, sel + args(self.wallet), frm=owner))
            except Exception:  # noqa: BLE001
                tried.append({"action": label, "result": "could not run"})
                continue
            res = ("refused" if not r["owner_ok"] else "sale blocked" if not r["ok"]
                   else "sale pays {:.0f}% less".format(100 * (1 - r["got"] / normal)) if r["got"] < 0.7 * normal else "sale still works")
            tried.append({"action": label, "result": res})
        hits = [t["action"] for t in tried if t["result"].startswith(("sale blocked", "sale pays"))]
        proven = bool(hits) or (False if any(t["result"] == "sale still works" for t in tried) else None)
        return {"tried": tried, "can_trap_buyers": proven, "how": sorted(set(hits)),
                "limit": "only owner() and common function names are tried; other roles and custom functions are not"}


def build_trade_sim(token: str, owner: Optional[str] = None, code_at: str = "") -> Dict[str, Any]:
    """Buy and sell token on live Base state in simulation. code_at = contract that holds the logic (proxy target)."""
    s = TradeSim(token)
    out: Dict[str, Any] = {"tested": False, "size": "0.005 ETH",
                           "method": "eth_simulateV1 on live Base state; nothing was signed or spent"}
    pools = s.pools()
    if pools:
        out.update({"venue": pools[0]["venue"], "pool": pools[0]["pool"], "quote": pools[0]["quote"].upper(),
                    "pool_quote_usd": pools[0]["quote_usd"]})
    usable = [p for p in pools if p["quote_usd"] >= SIM_MIN_POOL_USD]
    if not usable:
        out["why"] = ("the deepest pool holds under ${:,.0f} of WETH or USDC".format(SIM_MIN_POOL_USD) if pools else
                      "no pool against WETH or USDC on Uniswap v2, Uniswap v3 or Aerodrome (Uniswap v4 is not covered)")
        return out
    p, amount, usdc_in, buy = usable[0], 0, 0, {}
    for i, p in enumerate(usable[:2]):           # a refused purchase is tried in the second pool before it counts
        if p["quote"] == "usdc" and not usdc_in:
            fund = s.buy_block(p, 1)
            fund["calls"] = fund["calls"][:3] + [s.call(SIM_BASE["usdc"], "70a08231" + _addr_arg(s.wallet))]
            usdc_in = _sim_uint(s.run([fund])[0]["calls"][3])
            if not usdc_in:
                raise RuntimeError("the simulated wallet could not get USDC")
        calls = s.run([s.buy_block(p, usdc_in)])[0]["calls"]
        amount, buy = _sim_uint(calls[-1]), calls[-2]
        if _sim_ok(buy) and amount:
            break
    out.update({"tested": True, "venue": p["venue"], "pool": p["pool"], "quote": p["quote"].upper(),
                "pool_quote_usd": p["quote_usd"], "buy_ok": bool(_sim_ok(buy) and amount), "sell_ok": None})
    if not out["buy_ok"]:
        out["buy_error"] = _sim_error(buy)
        return out
    left = _sim_moved(buy, s.token, frm=p["pool"])
    out["buy_tax_pct"] = round(max(0.0, 100 * (1 - amount / left)), 2) if left else None
    r = s.round_trip(p, amount, usdc_in)
    if not r["ok"]:
        r = s.round_trip(p, amount, usdc_in, delayed=True)
        out["cooldown_after_buy"] = r["ok"]
    out["sell_ok"] = r["ok"]
    if not r["ok"]:
        out["sell_error"] = _sim_error(r["sell"])
        return out
    arrived = _sim_moved(r["sell"], s.token, to=p["pool"])
    out["sell_tax_pct"] = round(max(0.0, 100 * (1 - arrived / amount)), 2) if arrived else None
    out["round_trip_loss_pct"] = round(100 * (1 - r["got"] / (usdc_in if p["quote"] == "usdc" else SIM_ETH_IN)), 2)
    if owner and int(owner, 16) and not out.get("cooldown_after_buy"):
        try:
            out["owner_test"] = s.owner_test(p, amount, usdc_in, r["got"], owner, code_at or token)
        except Exception:  # noqa: BLE001
            out["owner_test"] = None
    return out


def sim_trading_dim(sim: Dict[str, Any]) -> Dict[str, Any]:
    """Trading level from a finished simulation. Pure."""
    where = "on {} (0.005 ETH)".format(sim.get("venue"))
    if not sim.get("buy_ok"):
        return _dim("elevated", "a simulated purchase failed {}: {}".format(where, sim.get("buy_error")))
    if not sim.get("sell_ok"):
        return _dim("critical", "in simulation the token can be bought but not sold {}: {}".format(where, sim.get("sell_error")))
    bt, st, loss = sim.get("buy_tax_pct"), sim.get("sell_tax_pct"), sim.get("round_trip_loss_pct") or 0.0
    cost = "buy tax {}, sell tax {}, buying and selling back costs {:.1f}%".format(
        *("unknown" if t is None else "{:g}%".format(t) for t in (bt, st)), loss)
    worst = max(bt or 0.0, st or 0.0, loss)
    if worst >= SIM_TAX_CRITICAL:
        return _dim("critical", "simulated trade {}: {}".format(where, cost))
    trap = sim.get("owner_test") or {}
    if trap.get("can_trap_buyers"):
        return _dim("elevated", "the token sells today, but the simulation shows its owner can stop or tax your sale ({}); {}".format(
            ", ".join(trap["how"]), cost))
    if worst >= SIM_TAX_ELEVATED or sim.get("cooldown_after_buy"):
        return _dim("elevated", "simulated trade {}: {}{}".format(where, cost, "; selling right after buying fails, an hour later it works"
                                                                  if sim.get("cooldown_after_buy") else ""))
    return _dim("low", "bought and sold in simulation {}: {}".format(where, cost))


def sim_brief(sim: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The few numbers of a simulation that go into the short answers and the verdict log."""
    if sim is None:
        return None
    if not sim.get("tested"):
        return {"tested": False, "why": sim.get("why")}
    out = {k: sim.get(k) for k in ("tested", "venue", "buy_ok", "sell_ok", "buy_tax_pct", "sell_tax_pct", "round_trip_loss_pct")}
    out["owner_can_trap_buyers"] = (sim.get("owner_test") or {}).get("can_trap_buyers")
    return out


def sim_sentence(tt: Optional[Dict[str, Any]]) -> str:
    """Plain line for the public page, from sim_brief()."""
    if not (tt or {}).get("tested"):
        return ""
    if not tt.get("buy_ok"):
        return "Trade test: a simulated purchase of 0.005 ETH failed."
    if not tt.get("sell_ok"):
        return "Trade test: in our simulation this token could be bought but not sold."
    trap = {True: " The owner can stop or tax your sale.", False: " The owner powers we tried did not block the sale."}
    return "Trade test: bought and sold in simulation on {}; buying and selling back costs {:.1f}%.{}".format(
        tt.get("venue"), tt.get("round_trip_loss_pct") or 0.0, trap.get(tt.get("owner_can_trap_buyers"), ""))


def verdict_not_checked(sim: Optional[Dict[str, Any]]) -> List[str]:
    if not (sim or {}).get("tested"):
        return VERDICT_NOT_CHECKED
    return ["trades larger than 0.005 ETH, other pools, and changes the token makes later (the simulation is one small trade now)",
            "owner powers behind custom functions or other roles than owner()"] + [
        "liquidity on venues other than Uniswap v2, Uniswap v3 and Aerodrome (Uniswap v4 is not read)" if x.startswith("liquidity on")
        else x for x in VERDICT_NOT_CHECKED[1:]]


def _owner_kind(chain: str, risk: Optional[Dict[str, Any]]) -> Optional[str]:
    owner = ((risk or {}).get("ownership") or {}).get("owner")
    if not owner or ((risk or {}).get("ownership") or {}).get("renounced"):
        return None
    try:
        code = _rpc_chain(chain, "eth_getCode", [owner, "latest"]) or "0x"
    except Exception:  # noqa: BLE001
        return None
    return "contract" if len(code) > 2 else "wallet"


def _verdict_inputs(chain: str, token: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {"risk": None, "listing": _aave_listing(chain, token), "reserve": None, "peg": None, "liq": None,
                           "owner_kind": None, "sim": None}
    try:
        out["risk"] = build_token_risk(chain, token)
    except Exception:  # noqa: BLE001
        out["risk"] = None
    if out["risk"] is not None:
        out["owner_kind"] = _owner_kind(chain, out["risk"])
    if out["listing"]:
        try:
            out["reserve"] = aave_reserve(chain, out["listing"][0])
        except Exception:  # noqa: BLE001
            out["reserve"] = None
        coin = _STABLE_COIN_OF.get(out["listing"][0].upper(), out["listing"][0].upper())
        if coin in PEG_FEEDS.get(chain, {}) and coin in PEG_CURRENCY:
            try:
                out["peg"] = build_peg_check(coin, chain)
            except Exception:  # noqa: BLE001
                out["peg"] = None
    elif out["risk"] is not None and "no_contract_code" not in (out["risk"].get("flags") or []):
        try:
            out["liq"] = verdict_token_liquidity(chain, token)
        except Exception:  # noqa: BLE001
            out["liq"] = None
        if TRADE_SIM and chain in SIM_RPCS:
            own, prox = out["risk"].get("ownership") or {}, out["risk"].get("proxy") or {}
            try:
                out["sim"] = build_trade_sim(token, own.get("owner"), prox.get("implementation") or token)
            except Exception as exc:  # noqa: BLE001
                print("trade simulation {}: {}".format(token, str(exc)[:160]), file=sys.stderr)
                out["sim"] = {"tested": False, "why": "the simulation service did not answer, try again later"}
            seen = 2 * (out["sim"].get("pool_quote_usd") or 0.0)
            if seen > ((out["liq"] or {}).get("depth_usd") or 0.0):
                out["liq"] = {"pool": out["sim"]["pool"], "quote": out["sim"]["quote"], "venue": out["sim"]["venue"],
                              "depth_usd": round(seen, 2)}
    return out


def verdict_log(entry: Dict[str, Any]) -> None:
    """Append one computed verdict to the forward-looking backtest dataset (best effort, size capped)."""
    try:
        os.makedirs(os.path.dirname(VERDICT_LOG_PATH), exist_ok=True)
        if os.path.exists(VERDICT_LOG_PATH) and os.path.getsize(VERDICT_LOG_PATH) > VERDICT_LOG_MAX:
            return
        with open(VERDICT_LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(dict(entry, ts=int(time.time())), separators=(",", ":")) + "\n")
    except Exception:  # noqa: BLE001
        pass


def _verdict_answer(subject: str, name: Optional[str], where: str, d: Dict[str, Any], horizon: str) -> Dict[str, Any]:
    return {"subject": subject, "symbol": name, "decision": d["decision"], "confidence": d["confidence"],
            "reason": d["reason"], "horizon": horizon, "recognized_protocol_reserve": d.get("recognized_protocol_reserve"),
            "headline": "{} on {}: {}. {}".format(name or subject, where, d["decision"], d["reason"])}


def build_verdict_token(chain: str, token: str) -> Dict[str, Any]:
    inp = _verdict_inputs(chain, token)
    d = verdict_token_dims(chain, token, inp["risk"], inp["listing"], inp["reserve"], inp["peg"], inp["liq"], inp["owner_kind"], inp.get("sim"))
    sym = ((inp["risk"] or {}).get("erc20") or {}).get("symbol") or (inp["listing"][0] if inp["listing"] else None)
    verdict_log({"subject": "token", "chain": chain, "token": token, "decision": d["decision"], "confidence": d["confidence"],
                 "dims": {k: v["level"] for k, v in d["dimensions"].items()}, "factors": d["factors"]})
    return {"feed": "verdict", "query": {"token": token, "chain": chain},
            "answer": _verdict_answer("token", sym, chain, d, "now"),
            "dimensions": d["dimensions"], "factors": d["factors"], "liquidity": inp["liq"], "trade_simulation": inp.get("sim"),
            "inputs": ["token-risk (bytecode and owner flags)", "owner type", "Aave V3 listing and reserve (context)",
                       "Chainlink peg for stablecoins", "pool depth", "simulated buy, sell and owner powers (Base)"],
            "not_checked": verdict_not_checked(inp.get("sim")), "sources": VERDICT_SOURCES, "as_of": int(time.time()),
            "note": "Decision from on-chain facts and fixed, published rules; not a prediction or advice. "
                    "NO_MATERIAL_RED_FLAGS_DETECTED never means safe: see not_checked. INSUFFICIENT_DATA means we could "
                    "not read enough to judge. Thresholds are assumptions and not yet backtested."}


def verdict_pool_dims(pc: Dict[str, Any], legs: Dict[str, Dict[str, Any]], depth: Optional[float]) -> Dict[str, Any]:
    """Pool decision from pool-check economics, both token legs and pool depth. Pure."""
    def worst(name: str) -> Dict[str, Any]:
        ds = [l["dimensions"][name] for l in legs.values()]
        if not ds:
            return _dim("unknown", "token legs could not be read")
        w = max(ds, key=lambda x: (_LVL.get(x["level"], 0), x["level"] == "unknown"))
        if any(x["level"] == "unknown" for x in ds) and _LVL.get(w["level"], 0) < 2:
            w = next(x for x in ds if x["level"] == "unknown")
        admin = all(x.get("admin_only") for x in ds if x["level"] == "elevated")
        return dict(w, admin_only=bool(admin and w["level"] == "elevated"))
    econ = pc.get("answer") or {}
    emap = {"enter_ok": ("favourable", "7-day fees clearly exceed expected IL"),
            "caution": ("mixed", econ.get("reason") or "fees only just cover expected IL or are reward-driven"),
            "avoid": ("unfavourable", econ.get("reason") or "expected IL exceeds fee income")}
    lvl, why = emap.get(econ.get("label"), ("unknown", econ.get("reason") or "pool economics unknown"))
    if depth is None:
        liquidity = _dim("unknown", "pool token balances could not be read")
    elif depth < VERDICT_LIQ_CRITICAL_USD:
        liquidity = _dim("critical", "pool depth ${:,.0f}".format(depth))
    elif depth < VERDICT_LIQ_THIN_USD:
        liquidity = _dim("elevated", "thin pool depth ${:,.0f}".format(depth))
    else:
        liquidity = _dim("low", "pool depth ${:,.0f}".format(depth))
    dims = {"contract": worst("contract"), "trading": worst("trading"), "liquidity": liquidity, "economic": _dim(lvl, why)}
    recognized = bool(legs) and all(l.get("recognized_protocol_reserve") for l in legs.values())
    decision, reason = verdict_decide(dims, recognized)
    conf = min([econ.get("confidence") or 0.3] + [l["confidence"] for l in legs.values()] + ([0.3] if depth is None else []))
    return {"decision": decision, "confidence": round(conf, 2), "reason": reason, "dimensions": dims,
            "recognized_protocol_reserve": recognized}


def build_verdict_pool(pool: str, chain: str = "", range_pct: Optional[float] = None) -> Dict[str, Any]:
    pc = build_pool_check(pool, chain, range_pct)
    onchain = pc.get("pool_onchain") or {}
    ch = onchain.get("chain") or chain or "base"
    legs: Dict[str, Dict[str, Any]] = {}
    toks: List[Tuple[str, str]] = []
    for t in [_norm_sym(x) for x in pool.split("-", 1)]:
        addr = _pool_token(ch, t)
        if not addr:
            continue
        toks.append((t, addr))
        inp = _verdict_inputs(ch, addr)
        legs[t] = verdict_token_dims(ch, addr, inp["risk"], inp["listing"], inp["reserve"], inp["peg"], inp["liq"], inp["owner_kind"], inp.get("sim"))
    depth = None
    if onchain.get("pool") and len(toks) == 2:
        try:
            tot = 0.0
            for _, addr in toks:
                px = _token_usd(ch, addr, 0)
                bal = _words(_eth_call(ch, addr, "0x" + _SEL["balanceOf"] + _addr_arg(onchain["pool"])))[0] / 10 ** _erc20_decimals(ch, addr)
                tot += bal * (px or 0)
            depth = round(tot, 2) if tot > 0 else None
        except Exception:  # noqa: BLE001
            depth = None
    d = verdict_pool_dims(pc, legs, depth)
    verdict_log({"subject": "pool", "chain": ch, "pool": pool, "range_pct": range_pct, "decision": d["decision"],
                 "confidence": d["confidence"], "dims": {k: v["level"] for k, v in d["dimensions"].items()}, "depth_usd": depth})
    return {"feed": "verdict", "query": {"pool": pool, "chain": ch, "range_pct": range_pct},
            "answer": _verdict_answer("pool", pool, ch, d, "7 days"),
            "dimensions": d["dimensions"],
            "economics": {k: pc.get(k) for k in ("expected_il_7d_pct", "fees_7d_pct", "net_7d_pct", "reward_share_pct",
                                                 "out_of_range_risk") if k in pc},
            "pool_depth_usd": depth, "legs": {t: {"decision": l["decision"], "reason": l["reason"]} for t, l in legs.items()},
            "inputs": ["pool-check (fee APR vs expected IL)", "per-token dimensions for both legs", "pool token balances"],
            "not_checked": VERDICT_NOT_CHECKED + ["concentrated-liquidity range utilisation", "volume trend", "LVR and MEV"],
            "sources": VERDICT_SOURCES, "as_of": int(time.time()),
            "note": "Estimate from on-chain fee history and 30-day volatility, not advice. Historical fees and expected IL "
                    "are different things; the economic dimension is a forward estimate. Smart-contract risk of the DEX "
                    "itself is not rated."}


def validate_verdict(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    q = {k: (v[0] if v else "").strip() for k, v in query.items()}
    extra = set(q) - {"token", "chain", "pool", "range"}
    if extra:
        return None, "Unknown parameter(s): " + ", ".join(sorted(extra)) + ". Use ?token=0x...&chain=base or ?pool=ETH-USDC"
    if "pool" in q and "token" in q:
        return None, "Use either token or pool, not both"
    if "pool" in q:
        p = q["pool"].upper()
        if not re.fullmatch(r"[A-Z0-9.]{2,10}-[A-Z0-9.]{2,10}", p):
            return None, "pool must look like ETH-USDC"
        ch = q.get("chain", "").lower()
        if ch and ch not in LEND_RPCS:
            return None, "chain must be one of: " + ", ".join(c for c in LEND_RPCS if c != "ethereum-prime")
        out = {"pool": p}
        if ch:
            out["chain"] = ch
        if q.get("range"):
            try:
                rg = float(q["range"])
            except ValueError:
                return None, "range must be a number of percent, 0.5 to 100"
            if not 0.5 <= rg <= 100:
                return None, "range must be between 0.5 and 100 (percent)"
            out["range"] = "%g" % rg
        return out, ""
    if "range" in q:
        return None, "range is only used with pool="
    return validate_token_risk({k: v for k, v in query.items()})


def build_verdict_query(params: Dict[str, str]) -> Dict[str, Any]:
    if "pool" in params:
        return build_verdict_pool(params["pool"], params.get("chain", ""),
                                  float(params["range"]) if params.get("range") else None)
    return _cached("verdict:token:{}:{}".format(params["chain"], params["token"]), 300,
                   lambda: build_verdict_token(params["chain"], params["token"]))[0]


def build_token_check(params: Dict[str, str]) -> Dict[str, Any]:
    """3.100.0 $0.005 pre-trade quick check: the verdict engine's answer, compacted. Shares a 5-minute cache with
    /v1/token-verdict, so one call before every trade costs no extra upstream reads."""
    v = build_verdict_query({"token": params["token"], "chain": params["chain"]})
    f = v.get("factors") or {}
    tt = f.get("trade_test")
    dims = v.get("dimensions") or {}
    a = v.get("answer") or {}
    return {"feed": "token_check", "query": v.get("query"),
            "answer": {"decision": a.get("decision"), "confidence": a.get("confidence"),
                       "reason": (a.get("reason") or "")[:240]},
            "levels": {k: (dims.get(k) or {}).get("level") for k in ("contract", "trading", "liquidity")},
            "liquidity_usd": f.get("pool_depth_usd"), "flags": f.get("flags"),
            "recognized_protocol_reserve": a.get("recognized_protocol_reserve"), "peg": f.get("peg_label"),
            "trade_test": tt,
            "not_run": (["trades above 0.005 ETH", "custom owner functions", "holders"] if (tt or {}).get("tested") else
                        ["buy/sell simulation", "liquidity on Aerodrome, Uniswap v2 and other venues", "holders"]),
            "upgrade": {"path": "/v1/token-verdict", "adds": "four dimensions with reasons, owner type, not_checked list, sources"},
            "as_of": v.get("as_of"),
            "note": "Quick pre-trade screen from on-chain reads; decisions AVOID, CAUTION, INSUFFICIENT_DATA or "
                    "NO_MATERIAL_RED_FLAGS_DETECTED. Not a safety guarantee and not advice."}


def verdict_price(params: Dict[str, str]) -> str:
    return "50000" if "pool" in params else "20000"


# ─────────────────────────────────────────────────────────────
# 3.98.0 FREE PUBLIC CHECKER (/check). A web page where anyone pastes a token address or a pool (ETH-USDC) and gets the
# short verdict from the same rule engine as /v1/token-verdict and /v1/pool-verdict: decision, confidence, one-line
# reason, four dimension levels. The full answer (reasons per dimension, factors, liquidity, not_checked, sources, JSON
# for agents) is the paid call. Each result has its own URL (/check/token/<chain>/<address>, /check/pool/<chain>/<pair>)
# that is cached, rendered on the server and listed in /check/sitemap.xml, so search engines can index it.
# ON by default since the owner approved going public on 2026-12-22; FREE_CHECKER=0 turns every /check path into a 404. Costs are capped because the NAS has a small daily
# RPC quota that the paid feeds also use: fresh computations are limited per IP per hour and per UTC day, results are
# cached CHECKER_TTL seconds, cached pages are always served even when the budget is spent. Crawlers only ever get stored
# results, and fresh checks stop once CHECKER_CU_SHARE of the day's Alchemy quota is used. Never says "safe".
# Two findings are shown differently from the raw decision and are never indexed, because a public "Avoid" would mislead:
# NO_CONTRACT (a wallet address or the wrong chain) and THIN_POOL (the only critical finding is a small Uniswap v3 pool;
# the token may trade mostly on a DEX we do not read). FEES_BELOW_LOSS (a pool whose only bad dimension is estimated
# economics) also replaces "Avoid", but may be indexed.
# ─────────────────────────────────────────────────────────────
CHECKER_ENABLED = os.getenv("FREE_CHECKER", "1") == "1"
CHECKER_TTL = int(os.getenv("CHECKER_TTL", str(6 * 3600)))
CHECKER_DAILY_BUDGET = int(os.getenv("CHECKER_DAILY_BUDGET", "100"))   # fresh computations per UTC day (pool counts 2)
CHECKER_IP_HOURLY = int(os.getenv("CHECKER_IP_HOURLY", "6"))           # fresh computations per IP per hour
CHECKER_CU_SHARE = float(os.getenv("CHECKER_CU_SHARE", "0.6"))
CHECKER_RETRY_TTL = 600                                                # INSUFFICIENT_DATA is often a passing read failure
CHECKER_MAX_STORED = 1500
CHECKER_SITEMAP_MAX = 500
CHECKER_PATH = os.path.join(DATA_DIR, "checker", "results.json")
_CHECKER_LOCK = threading.Lock()
_CHECKER_SEM = threading.Semaphore(2)
_CHECKER_STATE: Dict[str, Any] = {"loaded": False, "results": {}, "day": "", "used": 0, "ip": {}}
CHECKER_LABEL = {
    "AVOID": ("Avoid", "red", "At least one critical finding in the checks run."),
    "CAUTION": ("Caution", "amber", "At least one elevated finding in the checks run."),
    "INSUFFICIENT_DATA": ("Not enough data", "grey", "We could not read enough on-chain data to judge."),
    "NO_MATERIAL_RED_FLAGS_DETECTED": ("No material red flags found", "green",
                                       "None of the checks run found a material red flag. This is not a safety guarantee."),
    "NO_CONTRACT": ("No token contract here", "grey",
                    "There is no contract at this address on this chain. It may be a wallet address, or the token may live on another chain."),
    "THIN_POOL": ("Little liquidity found", "amber",
                  "The pools we read hold very little for this token. It may trade mostly on another exchange, which we do not read."),
    "FEES_BELOW_LOSS": ("Fees may not cover the expected loss", "amber",
                        "Recent fee income is below the impermanent loss we estimate for the next 7 days. This is an estimate of return, not a warning about the tokens."),
}
CHECKER_DIM_NAMES = (("contract", "Contract"), ("trading", "Trading"), ("liquidity", "Liquidity"), ("economic", "Pool economics"))


def checker_key(subject: str, chain: str, ident: str) -> str:
    return "{}:{}:{}".format(subject, chain, ident.lower() if subject == "token" else ident.upper())


def checker_view(resp: Dict[str, Any]) -> str:
    """Which label the public page shows for a verdict answer (see the block comment above)."""
    dec = str((resp.get("answer") or {}).get("decision") or "INSUFFICIENT_DATA")
    if (resp.get("answer") or {}).get("subject") == "token" and dec == "AVOID":
        if "no_contract_code" in ((resp.get("factors") or {}).get("flags") or []):
            return "NO_CONTRACT"
        crit = [k for k, d in (resp.get("dimensions") or {}).items() if (d or {}).get("level") in ("critical", "unfavourable")]
        if crit == ["liquidity"]:
            return "THIN_POOL"
    if (resp.get("answer") or {}).get("subject") == "pool" and dec == "AVOID":
        if [k for k, d in (resp.get("dimensions") or {}).items() if (d or {}).get("level") in ("critical", "unfavourable")] == ["economic"]:
            return "FEES_BELOW_LOSS"
    return dec if dec in CHECKER_LABEL else "INSUFFICIENT_DATA"


def checker_summary(resp: Dict[str, Any], key: str) -> Dict[str, Any]:
    """Public, free part of a verdict answer: decision, confidence, reason and the level of each dimension. Nothing else."""
    ans = resp.get("answer") or {}
    dims = resp.get("dimensions") or {}
    return {"key": key, "subject": ans.get("subject"), "symbol": ans.get("symbol"), "decision": checker_view(resp),
            "confidence": ans.get("confidence"), "reason": str(ans.get("reason") or "")[:300],
            "dims": {k: (dims[k] or {}).get("level") for k in ("contract", "trading", "liquidity", "economic") if k in dims},
            "trade": (resp.get("factors") or {}).get("trade_test"), "query": resp.get("query"), "ts": int(time.time())}


def _checker_load() -> None:
    if _CHECKER_STATE["loaded"]:
        return
    _CHECKER_STATE["loaded"] = True
    try:
        _CHECKER_STATE["results"] = _load_json(CHECKER_PATH).get("results") or {}
    except Exception:  # noqa: BLE001
        _CHECKER_STATE["results"] = {}


def _checker_save() -> None:
    res = _CHECKER_STATE["results"]
    if len(res) > CHECKER_MAX_STORED:
        for k in sorted(res, key=lambda x: res[x]["ts"])[:len(res) - CHECKER_MAX_STORED]:
            res.pop(k, None)
    try:
        os.makedirs(os.path.dirname(CHECKER_PATH), exist_ok=True)
        _save_json(CHECKER_PATH, {"results": res})
    except Exception:  # noqa: BLE001
        pass


def checker_cached(key: str, now: Optional[float] = None, any_age: bool = False) -> Optional[Dict[str, Any]]:
    with _CHECKER_LOCK:
        _checker_load()
        r = _CHECKER_STATE["results"].get(key)
    ttl = CHECKER_RETRY_TTL if r and r["decision"] == "INSUFFICIENT_DATA" else CHECKER_TTL
    if r and (any_age or (now or time.time()) - r["ts"] <= ttl):
        return r
    return None


CHECKER_FULL_MSG = "Today's shared free capacity is used up. Results that were already computed stay available. Try again after 00:00 UTC."


def checker_allow(ip: str, cost: int, now: Optional[float] = None) -> Tuple[bool, str]:
    """Reserve `cost` fresh computations for this caller, or say why not. Pure apart from the counters."""
    now = now or time.time()
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    if ALCHEMY_API_KEY and _ALCH_USE["day"] == day and _ALCH_USE["cu"] > CHECKER_CU_SHARE * ALCHEMY_DAILY_CU:
        return False, CHECKER_FULL_MSG
    with _CHECKER_LOCK:
        st = _CHECKER_STATE
        if st["day"] != day:
            st["day"], st["used"] = day, 0
        hits = [t for t in st["ip"].get(ip, []) if now - t < 3600]
        if len(hits) + cost > CHECKER_IP_HOURLY:
            st["ip"][ip] = hits
            return False, "You have used your free checks for this hour. Try again later, or use the paid API."
        if st["used"] + cost > CHECKER_DAILY_BUDGET:
            return False, CHECKER_FULL_MSG
        st["used"] += cost
        hits.extend([now] * cost)
        st["ip"][ip] = hits
        if len(st["ip"]) > 5000:
            st["ip"] = {k: v for k, v in st["ip"].items() if v and now - v[-1] < 3600}
    return True, ""


def checker_compute(params: Dict[str, str], ip: str, bot: bool = False) -> Tuple[int, Optional[Dict[str, Any]], str]:
    """(http status, summary, message). Cached results first; fresh computation only within the budgets."""
    if "pool" in params:
        ch = params.get("chain", "") or "base"
        key, cost = checker_key("pool", ch, params["pool"]), 2
    else:
        key, cost = checker_key("token", params["chain"], params["token"]), 1
    hit = checker_cached(key)
    if hit:
        return 200, hit, ""
    if bot:                              # crawlers re-reading the sitemap must not spend the visitors' budget
        old = checker_cached(key, any_age=True)
        return (200, old, "") if old else (404, None, "This result has not been computed yet.")
    ok, why = checker_allow(ip, cost)
    if not ok:
        stale = checker_cached(key, any_age=True)
        return (200, stale, "") if stale else (429, None, why)
    if not _CHECKER_SEM.acquire(timeout=20):
        return 503, None, "Busy right now. Try again in a minute."
    try:
        resp = build_verdict_query(params)
    except Exception:  # noqa: BLE001
        return 502, None, ("We could not read that pair. Use token symbols such as ETH-USDC, or try again in a minute." if "pool" in params
                           else "A data source did not answer. Try again in a minute.")
    finally:
        _CHECKER_SEM.release()
    summ = checker_summary(resp, key)
    with _CHECKER_LOCK:
        _checker_load()
        _CHECKER_STATE["results"][key] = summ
        _checker_save()
    return 200, summ, ""


def checker_indexable(s: Dict[str, Any]) -> bool:
    return bool(s) and s.get("decision") in ("AVOID", "CAUTION", "NO_MATERIAL_RED_FLAGS_DETECTED", "FEES_BELOW_LOSS")


def _checker_url(subject: str, chain: str, ident: str) -> str:
    return "{}/check/{}/{}/{}".format(PUBLIC_BASE_URL, subject, chain, ident.lower() if subject == "token" else ident.upper())


def checker_parse_path(path: str) -> Tuple[Optional[Dict[str, str]], str]:
    """/check/token/<chain>/<0x..> or /check/pool/[<chain>/]<ETH-USDC> -> validated verdict params."""
    parts = [urllib.parse.unquote(p) for p in path.split("/")[2:]]
    if len(parts) == 3 and parts[0] == "token":
        return validate_verdict({"token": [parts[2]], "chain": [parts[1]]})
    if len(parts) == 3 and parts[0] == "pool":
        return validate_verdict({"pool": [parts[2]], "chain": [parts[1]]})
    if len(parts) == 2 and parts[0] == "pool":
        return validate_verdict({"pool": [parts[1]]})
    return None, "Use /check/token/<chain>/<0x address> or /check/pool/<chain>/<ETH-USDC>"


_CHECKER_CSS = ("body{margin:0;font:16px/1.55 system-ui,Arial,sans-serif;background:#121212;color:#e0e0e0}main{max-width:760px;margin:auto;padding:1rem}"
                "h1{font-size:1.45rem;margin:.6rem 0}.card{background:#1e1e1e;border-radius:10px;padding:1rem 1.2rem;margin:1rem 0}"
                ".d{font-size:1.5rem;font-weight:700}.green{color:#7ee787}.amber{color:#ffc107}.red{color:#ff6b6b}.grey{color:#aaa}"
                ".chips span{display:inline-block;background:#2a2a2a;border-radius:14px;padding:.15rem .7rem;margin:.2rem .3rem .2rem 0;font-size:.9rem}"
                "input,select,button{font:inherit;padding:.5rem .7rem;border-radius:6px;border:1px solid #444;background:#222;color:#eee;margin:.2rem 0}"
                "input[type=text]{width:100%;box-sizing:border-box}button{background:#4fc3f7;color:#111;border:0;cursor:pointer}"
                "button:disabled{opacity:.5}.payout details{margin:.3rem 0 .3rem .6rem}.payout{overflow-wrap:anywhere}.payout summary{font-weight:700;cursor:pointer}"
                "a{color:#4fc3f7;overflow-wrap:anywhere}small,footer{color:#999;font-size:.85rem}.cta{border-left:3px solid #4fc3f7}code{word-break:break-all}")


def _checker_page(title: str, desc: str, body: str, canonical: str, index: bool) -> str:
    e = html_escape
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>{t}</title><meta name="description" content="{d}"><meta name="robots" content="{r}">{c}'
            '<meta property="og:title" content="{t}"><meta property="og:description" content="{d}"><meta property="og:type" content="website">'
            '<style>{css}</style></head><body><main>{b}<footer><p>Free check by {s}. Built from on-chain reads (pools also use public price history) and fixed rules; '
            'not financial advice, not a prediction, and never a safety guarantee. '
            '<a href="{base}/check">Check another</a> · <a href="{base}/llms.txt">For AI agents</a></p></footer></main></body></html>').format(
        t=e(title), d=e(desc), r="index,follow" if index else "noindex,follow",
        c='<link rel="canonical" href="{}">'.format(e(canonical)) if canonical else "", css=_CHECKER_CSS, b=body, s=e(SERVICE_NAME), base=PUBLIC_BASE_URL)


def checker_home_page(recent: List[Dict[str, Any]], msg: str = "") -> str:  # error pages are noindex
    e = html_escape
    chains = "".join('<option value="{0}"{1}>{0}</option>'.format(e(c), " selected" if c == "base" else "") for c in LEND_RPCS if c != "ethereum-prime")
    rows = "".join('<li><a href="{u}">{n}</a>: {l}</li>'.format(
        u=e(_checker_url(r["subject"], r["query"].get("chain") or "base", r["query"].get("token") or r["query"].get("pool"))),
        n=e("{} on {}".format(r.get("symbol") or r["key"], r["query"].get("chain") or "base")), l=e(CHECKER_LABEL[r["decision"]][0])) for r in recent)
    body = ('<h1>Free token and pool risk check</h1><p>Paste a token contract address or a pool pair. You get a short risk grade, read '
            'straight from the chain, on a page you can share.</p>'
            + ('<p class="amber">{}</p>'.format(e(msg)) if msg else "")
            + '<div class="card"><form method="get" action="/check"><b>Token</b><br><input type="text" name="token" placeholder="0x... contract address" '
              'pattern="0x[0-9a-fA-F]{{40}}"><br><select name="chain">{ch}</select> <button type="submit">Check token</button></form>'
              '<hr style="border-color:#333"><form method="get" action="/check"><b>Pool</b><br><input type="text" name="pool" placeholder="ETH-USDC">'
              '<br><select name="chain">{ch}</select> <button type="submit">Check pool</button></form></div>'.format(ch=chains)
            + ('<div class="card"><b>Recent checks</b><ul>{}</ul></div>'.format(rows) if rows else "")
            + '<div class="card"><b>Borrowing on Aave?</b><br><a href="/check/wallet">Check how close a wallet is to liquidation</a>, free, on all Aave V3 markets.</div>'
            + '<div class="card cta"><b>Want the full answer inside your bot or agent?</b><br>The paid call returns every reason, the factors, '
              'the liquidity read, what was not checked and the sources, as JSON: token $0.02, pool $0.05, pay per call in USDC (x402), no signup. '
              '<a href="{b}/v1/feeds">All feeds</a></div>'.format(b=PUBLIC_BASE_URL))
    return _checker_page("Free token and pool risk check", "Paste a token address or pool and get a short on-chain risk grade: avoid, caution or no material red flags found.",
                         body, PUBLIC_BASE_URL + "/check", not msg)


def checker_result_page(s: Dict[str, Any]) -> str:
    e = html_escape
    q = s.get("query") or {}
    subj = s["subject"]
    chain = q.get("chain") or "base"
    ident = q.get("token") or q.get("pool")
    lab, colour, expl = CHECKER_LABEL[s["decision"]]
    url = _checker_url(subj, chain, ident)
    chips = "".join("<span>{}: {}</span>".format(e(n), e(str(s["dims"].get(k) or "not rated").replace("_", " "))) for k, n in CHECKER_DIM_NAMES if k in s["dims"])
    paid = "{}/v1/{}-verdict?{}".format(PUBLIC_BASE_URL, subj, urllib.parse.urlencode({"token": ident, "chain": chain} if subj == "token" else {"pool": ident, "chain": chain}))
    name = s.get("symbol") if s.get("symbol") not in (None, "", "?") else ident
    short = "{}...{}".format(ident[:6], ident[-4:]) if subj == "token" else ""     # symbols can be faked: always show the address
    title = "{} ({}) on {}: {}, risk check".format(name, short, chain, lab) if name != ident else "{} on {}: {}, risk check".format(short, chain, lab)
    if subj == "pool":
        title = "{} pool on {}: {}, risk check".format(name, chain, lab)
    body = ('<h1>{n} <small>on {c}</small></h1><div class="card"><div class="d {col}">{lab}</div><p>{expl}</p><p>{r}</p>{tt}'
            '<p>Confidence {conf} (share of the expected checks that could be read).</p><div class="chips">{chips}</div>'
            '<small>{what}: <code>{i}</code> · checked {when} UTC</small></div>'
            '<div class="card cta"><b>Full version</b><br>Reasons for every dimension, the factors, liquidity depth, the list of what was not checked and the sources.'
            '{box}<small>For a bot or agent, the same answer as JSON: <a href="{p}">{p}</a> (x402, ${price}).</small></div><script src="/check/pay.js" defer></script>'
            '<p><small>Share this result: <a href="{u}">{u}</a></small></p>').format(
        n=e(str(name)), c=e(chain), col=colour, lab=e(lab), expl=e(expl), r=e(s["reason"]),
        tt="<p>{}</p>".format(e(sim_sentence(s.get("trade")))) if sim_sentence(s.get("trade")) else "", conf=e("{:.2f}".format(float(s.get("confidence") or 0))),
        chips=chips, what="Address" if subj == "token" else "Pool", i=e(str(ident)), when=time.strftime("%Y-%m-%d %H:%M", time.gmtime(s["ts"])),
        p=e(paid), u=e(url), price="0.02" if subj == "token" else "0.05",
        box=pay_box(paid[len(PUBLIC_BASE_URL):], "0.02" if subj == "token" else "0.05"))
    return _checker_page(title, "{}. {}".format(lab, s["reason"])[:300], body, url, checker_indexable(s))


def checker_sitemap() -> str:
    with _CHECKER_LOCK:
        _checker_load()
        items = sorted((r for r in _CHECKER_STATE["results"].values() if checker_indexable(r)), key=lambda r: -r["ts"])[:CHECKER_SITEMAP_MAX]
    out = ['<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
           "<url><loc>{0}/check</loc></url><url><loc>{0}/check/wallet</loc></url>".format(html_escape(PUBLIC_BASE_URL))]
    for r in items:
        q = r["query"]
        out.append("<url><loc>{}</loc><lastmod>{}</lastmod></url>".format(
            html_escape(_checker_url(r["subject"], q.get("chain") or "base", q.get("token") or q.get("pool"))),
            time.strftime("%Y-%m-%d", time.gmtime(r["ts"]))))
    out.append("</urlset>")
    return "".join(out)


def checker_recent(n: int = 10) -> List[Dict[str, Any]]:
    with _CHECKER_LOCK:
        _checker_load()
        return sorted((r for r in _CHECKER_STATE["results"].values() if checker_indexable(r)), key=lambda r: -r["ts"])[:n]


# ─────────────────────────────────────────────────────────────
# 3.108.0 PAY WITH A BROWSER WALLET + WALLET CHECKUP. Until now only software could pay: a person on /check saw a link
# that answers HTTP 402. pay.js turns the same x402 offer into a button: it reads the 402, shows amount and receiver,
# asks the visitor's own wallet (EIP-1193) for one USDC transferWithAuthorization signature (EIP-3009, typed data) and
# repeats the request with it. Nothing new is sold, prices come from the 402, the visitor needs no gas and grants no
# allowance: the signature covers one exact amount to one receiver and expires. We never see a key.
# ─────────────────────────────────────────────────────────────
PAY_JS = r"""(function(){
"use strict";
var USDC="0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",PAYTO="__PAYTO__",MAX=100000n;
function $(e,c){return e.querySelector(c)}
function say(box,t,bad){var m=$(box,".paymsg");m.textContent=t;m.className="paymsg "+(bad?"red":"grey")}
function hex(b){return "0x"+Array.from(b).map(function(x){return x.toString(16).padStart(2,"0")}).join("")}
function show(parent,v,k){
  if(v&&typeof v==="object"){
    var keys=Object.keys(v);if(!keys.length)return;
    var d=document.createElement("details"),s=document.createElement("summary");d.open=true;s.textContent=k;d.appendChild(s);
    keys.forEach(function(x){show(d,v[x],Array.isArray(v)?String(Number(x)+1):x.replace(/_/g," "))});parent.appendChild(d);
  }else{var p=document.createElement("div"),b=document.createElement("b");b.textContent=k+": ";p.appendChild(b);
    p.appendChild(document.createTextNode(v===null?"unknown":String(v)));parent.appendChild(p)}
}
async function wallet(){
  if(!window.ethereum)throw new Error("No wallet found in this browser. Open this page inside your wallet app's browser, or use a browser with a wallet extension.");
  var a=await window.ethereum.request({method:"eth_requestAccounts"});
  if(!a||!a[0])throw new Error("No account was shared.");return a[0];
}
async function offer(url){
  var r=await fetch(url,{credentials:"omit"});var b=await r.json();
  if(r.status!==402)throw new Error("This answer is not available right now. Nothing was charged.");
  var o=(b.accepts||[]).filter(function(x){return x.network==="eip155:8453"&&x.scheme==="exact"})[0];
  if(!o||o.asset.toLowerCase()!==USDC||o.payTo.toLowerCase()!==PAYTO||BigInt(o.amount)>MAX)throw new Error("The offer looks wrong, so we stopped. Nothing was charged.");
  return o;
}
async function pay(box){
  var url=box.getAttribute("data-url"),btn=$(box,"button");btn.disabled=true;
  try{
    say(box,"Reading the price...");var o=await offer(url);var usd=(Number(o.amount)/1e6).toString();
    var from=await wallet();
    var cid=await window.ethereum.request({method:"eth_chainId"});
    if(String(cid).toLowerCase()!=="0x2105"){say(box,"Your wallet will ask to switch to the Base network.");
      await window.ethereum.request({method:"wallet_switchEthereumChain",params:[{chainId:"0x2105"}]})}
    var now=Math.floor(Date.now()/1000),n=new Uint8Array(32);crypto.getRandomValues(n);
    var au={from:from,to:o.payTo,value:o.amount,validAfter:String(now-600),validBefore:String(now+300),nonce:hex(n)};
    var td={domain:{name:"USD Coin",version:"2",chainId:8453,verifyingContract:o.asset},primaryType:"TransferWithAuthorization",
      types:{EIP712Domain:[{name:"name",type:"string"},{name:"version",type:"string"},{name:"chainId",type:"uint256"},{name:"verifyingContract",type:"address"}],
      TransferWithAuthorization:[{name:"from",type:"address"},{name:"to",type:"address"},{name:"value",type:"uint256"},{name:"validAfter",type:"uint256"},{name:"validBefore",type:"uint256"},{name:"nonce",type:"bytes32"}]},message:au};
    say(box,"Your wallet asks you to sign a payment of "+usd+" USDC to "+o.payTo+". It is valid for 5 minutes and for this amount only.");
    var sig=await window.ethereum.request({method:"eth_signTypedData_v4",params:[from,JSON.stringify(td)]});
    say(box,"Checking the payment and building the answer...");
    var h=btoa(JSON.stringify({x402Version:2,accepted:o,payload:{signature:sig,authorization:au}}));
    var r,b;try{r=await fetch(url,{credentials:"omit",headers:{"PAYMENT-SIGNATURE":h}});b=await r.json()}
    catch(z){throw new Error("The connection dropped after you signed. Look in your wallet whether the payment went through before you try again.")}
    if(r.status===402){var e=String(b.error||"");throw new Error(/insufficient/.test(e)?"This wallet does not hold enough USDC on Base. Nothing was charged.":"The payment was not accepted ("+e.slice(0,80)+").")}
    if(!r.ok)throw new Error((b.error||"The answer could not be built.")+(b.charged===false?" Nothing was charged.":""));
    say(box,b.charged===false?"Here is the full answer. It was free this time, because a source was out of date.":"Paid "+usd+" USDC. This is the full answer; save it if you need it later.");
    var out=$(box,".payout");out.textContent="";show(out,b.data,"Full answer");btn.remove();
  }catch(x){btn.disabled=false;say(box,x&&x.code===4001?"You declined in your wallet. Nothing was charged.":((x&&x.message)||"Something went wrong."),true)}
}
document.querySelectorAll(".paybox").forEach(function(b){$(b,"button").addEventListener("click",function(){pay(b)})});
var c=document.getElementById("usewallet");
if(c)c.addEventListener("click",async function(){var m=document.getElementById("walletmsg");
  try{document.getElementById("address").value=await wallet();document.getElementById("walletform").submit()}
  catch(x){m.textContent=x&&x.code===4001?"You declined in your wallet.":((x&&x.message)||"Something went wrong.")}});
})();
"""


def pay_js() -> str:
    return PAY_JS.replace("__PAYTO__", PAY_TO.lower())


def pay_box(path_and_query: str, price_usd: str) -> str:
    """The pay button for one existing paid route. The price shown first is the list price; the 402 decides."""
    return ('<div class="paybox" data-url="{u}"><button type="button">Pay ${p} with your wallet</button> '
            '<div class="paymsg grey" role="status">USDC on Base. Your wallet shows the exact amount before you sign. No account, no gas fee, no token approval.</div>'
            '<div class="payout"></div></div><noscript>The pay button needs JavaScript.</noscript>').format(u=html_escape(path_and_query), p=html_escape(price_usd))


WALLET_LABELS = {"at_risk": ("Close to liquidation", "red"), "caution": ("Caution", "amber"), "healthy": ("Healthy", "green"),
                 "no_debt": ("Collateral only, no debt", "green"), "no_position": ("No Aave V3 position found", "grey")}
_WALLET_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}   # memory only, 2 minutes: a wallet address is never written to disk


def wallet_page(address: str = "", res: Optional[Dict[str, Any]] = None, msg: str = "") -> str:
    e = html_escape
    body = ('<h1>Free Aave wallet checkup</h1><p>See how close a wallet is to liquidation. One check reads all {n} Aave V3 markets, '
            'straight from the chains.</p>{m}<div class="card"><form id="walletform" method="post" action="/check/wallet">'
            '<b>Wallet address</b><br><input type="text" id="address" name="address" placeholder="0x..." pattern="0x[0-9a-fA-F]{{40}}" required value="{a}"><br>'
            '<button type="submit">Check wallet</button> <button type="button" id="usewallet">Use my wallet</button></form>'
            '<small id="walletmsg" class="amber"></small><p><small>Read-only: we only need the public address. We do not store it, and this check never asks you to sign.</small></p></div>').format(
        n=len(AAVE_MARKETS), m='<p class="amber">{}</p>'.format(e(msg)) if msg else "", a=e(address))
    if res:
        ans = res["answer"]
        lab, col = WALLET_LABELS[ans["label"]]
        facts = ""
        if ans.get("health_factor") is not None:
            facts = ("<p>Lowest health factor: <b>{:.2f}</b> on {}. Liquidation starts below 1.</p><p>If all collateral there fell about "
                     "<b>{:.1f}%</b> while the debt stayed the same, liquidation could start.</p>").format(
                ans["health_factor"], e(ans["worst_market"]), max(0.0, ans.get("collateral_fall_to_liquidation_pct") or 0.0))
        failed = res.get("markets_failed") or []
        if failed and ans["label"] != "at_risk":       # never call a wallet healthy on a partial reading
            lab, col = "Partial result: " + lab[0].lower() + lab[1:] + " where we could read", "amber"
        warn = ('<p class="amber">{} market(s) did not answer and are not in this result: {}.</p>'.format(len(failed), e(", ".join(failed))) if failed else "")
        body += ('<div class="card"><div class="d {c}">{l}</div>{f}<p>Markets read: {r}. Positions found: {p}.</p>{w}'
                 '<small>Not covered: {nc}. Read at {t} UTC.</small></div>').format(
            c=col, l=e(lab), f=facts, r=res["markets_read"], p=len(res["positions"]), w=warn, nc=e(", ".join(res["not_covered"])),
            t=time.strftime("%Y-%m-%d %H:%M", time.gmtime(res["as_of"])))
        if res["positions"]:
            body += ('<div class="card cta"><b>Every market in detail</b><br>Collateral, debt, borrowing power, liquidation threshold and distance per market.'
                     + pay_box("/v1/wallet-health?address=" + address, "0.01") + "</div>")
    body += '<script src="/check/pay.js" defer></script>'
    return _checker_page("Free Aave wallet checkup: how close is a wallet to liquidation?",
                         "Paste a wallet address and see the lowest Aave V3 health factor across {} markets. Free, read-only, address not stored.".format(len(AAVE_MARKETS)),
                         body, PUBLIC_BASE_URL + "/check/wallet", not address and not msg)


def wallet_check(form: Dict[str, List[str]], ip: str, now: Optional[float] = None) -> Tuple[int, str]:
    """POST /check/wallet: (status, page). POST keeps the address out of URLs, history and proxy logs."""
    now = now or time.time()
    params, err = validate_wallet_health({"address": form.get("address") or []})
    if not params:
        return 400, wallet_page(msg=err)
    a = params["address"]
    with _CHECKER_LOCK:
        for k in [k for k, v in _WALLET_CACHE.items() if now - v[0] > 120]:
            _WALLET_CACHE.pop(k, None)
        hit = _WALLET_CACHE.get(a)
    if hit:
        return 200, wallet_page(a, hit[1])
    ok, why = checker_allow(ip, 1)
    if not ok:
        return 429, wallet_page(a, msg=why)
    if not _CHECKER_SEM.acquire(timeout=20):
        return 503, wallet_page(a, msg="Busy right now. Try again in a minute.")
    try:
        res = build_wallet_health(a)
    except Exception:  # noqa: BLE001
        return 502, wallet_page(a, msg="The chains did not answer. Try again in a minute.")
    finally:
        _CHECKER_SEM.release()
    if not res["markets_read"]:
        return 502, wallet_page(a, msg="The chains did not answer. Try again in a minute.")
    with _CHECKER_LOCK:
        if len(_WALLET_CACHE) < 500:
            _WALLET_CACHE[a] = (now, res)
    return 200, wallet_page(a, res)


def checker_route(path: str, query: Dict[str, List[str]], ip: str, bot: bool = False) -> Tuple[int, bytes, str, Dict[str, str]]:
    """Pure router for GET /check*, returns (status, body, content type, headers)."""
    html_t = "text/html; charset=utf-8"
    if not CHECKER_ENABLED:
        return 404, b"Not found", "text/plain", {}
    if path == "/check/sitemap.xml":
        return 200, checker_sitemap().encode("utf-8"), "application/xml", {"Cache-Control": "public, max-age=3600"}
    if path == "/check/pay.js":
        return 200, pay_js().encode("utf-8"), "text/javascript; charset=utf-8", {"Cache-Control": "public, max-age=300"}
    if path == "/check/wallet":
        return 200, wallet_page().encode("utf-8"), html_t, {"Cache-Control": "public, max-age=300"}
    if path == "/check":
        if "token" in query or "pool" in query:
            params, err = validate_verdict(query)
            if not params:
                return 400, checker_home_page(checker_recent(), err).encode("utf-8"), html_t, {"Cache-Control": "no-store"}
            if "pool" in params:
                loc = "/check/pool/{}/{}".format(params.get("chain") or "base", params["pool"])
            else:
                loc = "/check/token/{}/{}".format(params["chain"], params["token"])
            return 302, b"", html_t, {"Location": loc}
        return 200, checker_home_page(checker_recent()).encode("utf-8"), html_t, {"Cache-Control": "public, max-age=300"}
    params, err = checker_parse_path(path)
    if not params:
        return 400, checker_home_page(checker_recent(), err).encode("utf-8"), html_t, {"Cache-Control": "no-store"}
    code, summ, msg = checker_compute(params, ip, bot)
    if summ is None:
        return code, checker_home_page(checker_recent(), msg).encode("utf-8"), html_t, {"Cache-Control": "no-store"}
    return 200, checker_result_page(summ).encode("utf-8"), html_t, {"Cache-Control": "public, max-age=900" if checker_indexable(summ) else "no-store"}


def mcp_tool_check_token_or_pool(args: Dict) -> Dict:
    """3.106.0: the free /check result inside MCP. Same engine, cache and budgets as the web page, so an agent loop
    cannot spend more of the NAS's RPC quota than a visitor can."""
    args = args or {}
    given = {k: str(args[k]).strip() for k in ("token", "pool", "chain") if args.get(k)}
    if ("token" in given) == ("pool" in given):
        raise McpInputError("give exactly one of token (0x address) or pool (e.g. ETH-USDC), plus an optional chain")
    if "token" in given:
        given.setdefault("chain", "base")
    params, perr = validate_verdict({k: [v] for k, v in given.items()})
    if params is None:
        raise McpInputError(perr)
    is_pool = "pool" in params
    path = "/v1/pool-verdict" if is_pool else "/v1/token-verdict"
    full = {"url": "{}{}?{}".format(PUBLIC_BASE_URL, path, urllib.parse.urlencode(params)),
            "price_usd": int(FEEDS_BY_PATH[path]["price"]) / 1e6,
            "adds": "reasons per dimension, factors, liquidity in USD, not_checked list, sources"}
    if not CHECKER_ENABLED:
        return {"available": False, "reason": "The free check is switched off", "full_answer": full}
    code, summ, why = checker_compute(params, getattr(_MCP_CTX, "ip", "") or "mcp")
    if not summ:
        return {"available": False, "reason": why, "full_answer": full}
    label = CHECKER_LABEL[summ["decision"]]
    subject, chain, ident = summ["key"].split(":", 2)
    return {"available": True, "subject": subject, "symbol": summ.get("symbol"), "decision": summ["decision"],
            "meaning": label[2], "reason": summ["reason"], "confidence": summ["confidence"], "levels": summ["dims"],
            "trade_test": summ.get("trade"),
            "checked_at_utc": _utc(summ["ts"]), "share_url": _checker_url(subject, chain, ident), "full_answer": full,
            "note": "Automated on-chain screen. A buy and a sale are simulated for tokens on Base that Aave does not "
                    "list; elsewhere trading reads not_tested. Not a safety guarantee and not advice."}


def mcp_tool_verdict_sample(args: Dict) -> Dict:
    return {"example": {"feed": "verdict", "query": {"token": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", "chain": "base"},
                        "answer": {"subject": "token", "symbol": "USDC", "decision": "NO_MATERIAL_RED_FLAGS_DETECTED",
                                   "reason": "no material red flags in the checks run; context: admin powers: upgradeable_proxy, can_pause, has_blacklist"},
                        "dimensions": {"contract": "elevated (admin powers)", "trading": "low", "liquidity": "low", "economic": "n/a"}},
            "decisions": ["AVOID", "INSUFFICIENT_DATA", "CAUTION", "NO_MATERIAL_RED_FLAGS_DETECTED"],
            "more": _upsell("/v1/verdict") + " Token ($0.02): ?token=0x...&chain=base. Pool ($0.05): ?pool=ETH-USDC. "
                    "Four dimensions (contract, trading, liquidity, economic), confidence, and a not_checked list. Not advice."}




# ─────────────────────────────────────────────────────────────
# 3.65.0 HISTORY BACKFILL (Steer thread request 2): daily cross-venue funding for BTC, ETH, SOL, back-filled once
# (~400 days) and topped up daily, stored point-in-time in DATA_DIR/history/funding.json. Daily value = sum of that
# UTC day's per-period funding rates x 365 x 100 (annualised %, works for any funding interval).
# Units: Binance fapi/v1/fundingRate fundingRate = fraction per period; Hyperliquid fundingHistory fundingRate =
# fraction per hour; Lighter /fundings rate = PERCENT per hour with a direction field (short = negative). The
# Lighter unit is our reading of the API (no doc found): every answer carries a unit check against Lighter's live
# /funding-rates value (fraction per 8 h).
# ─────────────────────────────────────────────────────────────
HISTORY_DIR = os.path.join(DATA_DIR, "history")
FUNDING_HIST_PATH = os.path.join(HISTORY_DIR, "funding.json")
FUNDING_HIST_COINS = ("BTC", "ETH", "SOL")
FUNDING_HIST_DAYS = 400
LIGHTER_MARKET_IDS = {"ETH": 0, "BTC": 1, "SOL": 2}


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def _daily_sum(rows: List[Tuple[float, float]]) -> Dict[str, float]:
    out: Dict[str, float] = {}
    for ts, r in rows:
        out[_day(ts)] = out.get(_day(ts), 0.0) + r
    return {d: round(v * 365 * 100, 3) for d, v in out.items()}


def _fh_binance(coin: str, start: int) -> Dict[str, float]:
    rows, t = [], start * 1000
    for _ in range(4):
        d = _http_get_json("https://fapi.binance.com/fapi/v1/fundingRate?symbol={}USDT&startTime={}&limit=1000"
                           .format(coin, t), timeout=10)
        if not d:
            break
        rows += [(x["fundingTime"] / 1000, float(x["fundingRate"])) for x in d]
        t = d[-1]["fundingTime"] + 1
        if len(d) < 1000:
            break
    return _daily_sum(rows)


def _fh_hyperliquid(coin: str, start: int) -> Dict[str, float]:
    rows, t = [], start * 1000
    for _ in range(25):
        d = _http_post_json("https://api.hyperliquid.xyz/info", {"type": "fundingHistory", "coin": coin, "startTime": t},
                            timeout=10)
        if not d:
            break
        rows += [(x["time"] / 1000, float(x["fundingRate"])) for x in d]
        t = d[-1]["time"] + 1
        if len(d) < 500:
            break
        time.sleep(0.3)
    return _daily_sum(rows)


def _fh_lighter(coin: str, start: int) -> Dict[str, float]:
    mid = LIGHTER_MARKET_IDS[coin]
    rows, end, now = [], int(time.time()), int(time.time())
    while end > start:
        a = max(start, end - 500 * 3600)
        d = _lighter_get("/fundings?market_id={}&resolution=1h&start_timestamp={}&end_timestamp={}&count_back=500"
                         .format(mid, a, end), timeout=10)
        fs = d.get("fundings") or []
        for x in fs:
            r = (_f(x.get("rate")) or 0.0) / 100
            rows.append((int(x["timestamp"]), -r if x.get("direction") == "short" else r))
        if not fs:
            break
        end = a - 1
        time.sleep(0.3)
    return _daily_sum(rows)


FUNDING_HIST_VENUES = {"binance": _fh_binance, "hyperliquid": _fh_hyperliquid, "lighter": _fh_lighter}


def funding_history_once(now: Optional[int] = None, path: Optional[str] = None) -> int:
    """Daily: top up the last 3 days; first run back-fills FUNDING_HIST_DAYS. Days before today only (complete)."""
    now = int(now or time.time())
    path = path or FUNDING_HIST_PATH
    db = _load_json(path)
    if now - int(db.get("_last", 0)) < 20 * 3600:
        return 0
    today, n = _day(now), 0
    for coin in FUNDING_HIST_COINS:
        for venue, fn in FUNDING_HIST_VENUES.items():
            series = (db.get(coin) or {}).get(venue) or {}
            start = now - (3 if series else FUNDING_HIST_DAYS) * 86400
            try:
                new = fn(coin, start - start % 86400)
            except Exception as exc:  # noqa: BLE001
                db.setdefault("_errors", {})["{}:{}".format(coin, venue)] = str(exc)[:120]
                continue
            first = _day(start - start % 86400)  # the first fetched day can be partial: skip it
            series.update({d: v for d, v in new.items() if first < d < today})
            db.setdefault(coin, {})[venue] = dict(sorted(series.items())[-FUNDING_HIST_DAYS:])
            n += 1
    db["_last"] = now
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _save_json(path, db)
    return n


def _pctile(xs: List[float], x: float) -> Optional[float]:
    return round(100 * sum(1 for v in xs if v <= x) / len(xs), 1) if xs else None


def build_funding_history(coin: str, days: int = 365, path: Optional[str] = None) -> Dict[str, Any]:
    db = _load_json(path or FUNDING_HIST_PATH)
    venues = db.get(coin) or {}
    out: Dict[str, Any] = {"feed": "funding_history", "coin": coin, "days": days, "unit": "annualised % (daily sum "
                           "of per-period rates x 365)", "venues": {}}
    for v, series in venues.items():
        rows = sorted(series.items())[-days:]
        vals = [x for _, x in rows]
        if not vals:
            continue
        last = vals[-1]
        out["venues"][v] = {"first_day": rows[0][0], "last_day": rows[-1][0], "n_days": len(vals),
                            "mean_pct": round(statistics.fmean(vals), 2), "median_pct": round(statistics.median(vals), 2),
                            "positive_days_pct": round(100 * sum(1 for x in vals if x > 0) / len(vals), 1),
                            "last_pct": last, "last_percentile": _pctile(vals, last),
                            "series": [{"day": d, "pct": x} for d, x in rows]}
    if len(out["venues"]) >= 2:
        common = set.intersection(*[set(s) for s in venues.values()])
        sp = sorted(common)[-days:]
        out["spread_mean_pct"] = round(statistics.fmean(max(venues[v][d] for v in venues) - min(venues[v][d] for v in venues)
                                                        for d in sp), 2) if sp else None
    out["history_start"] = min((x["first_day"] for x in out["venues"].values()), default=None)
    out["unit_check"] = "Lighter history unit read as percent per hour; compare last_pct with /v1/lighter-funding"
    out["errors"] = {k: v for k, v in (db.get("_errors") or {}).items() if k.startswith(coin + ":")}
    out["note"] = "Point-in-time: a day is stored once complete and never rewritten. Not financial advice."
    return out


def validate_funding_history(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    q = {k: (v[0] if v else "").strip() for k, v in query.items()}
    if set(q) - {"coin", "days"}:
        return None, "Use ?coin=BTC|ETH|SOL&days=1-400"
    coin = (q.get("coin") or "BTC").upper()
    if coin not in FUNDING_HIST_COINS:
        return None, "coin must be one of: " + ", ".join(FUNDING_HIST_COINS)
    try:
        days = int(q.get("days") or 365)
    except ValueError:
        return None, "days must be a whole number 1-400"
    if not 1 <= days <= FUNDING_HIST_DAYS:
        return None, "days must be 1-400"
    return {"coin": coin, "days": str(days)}, ""


# 3.65.0 /v1/lighter-pool (Steer request 2): the LLP answer plus its daily series (return and share price).
def build_lighter_pool(days: int = 90) -> Dict[str, Any]:
    d = _http_get_json("{}/account?by=index&value={}".format(LIGHTER_API, LLP_ACCOUNT_INDEX), timeout=10)
    pi = ((d.get("accounts") or [{}])[0]).get("pool_info") or {}
    sp = {_day(int(x["timestamp"])): x.get("share_price") for x in (pi.get("share_prices") or [])}
    series = [{"day": _day(int(x["timestamp"])), "daily_return_pct": round(100 * x["daily_return"], 4),
               "share_price": sp.get(_day(int(x["timestamp"])))}
              for x in (pi.get("daily_returns") or []) if x.get("daily_return") is not None][-days:]
    out = {"feed": "lighter_pool", "pool": vault_llp(), "days": days, "series": series}
    out["note"] = "Daily return and share price from Lighter's public API; APY basis and risk as in /v1/park-usd."
    return out


def validate_lighter_pool(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    q = {k: (v[0] if v else "").strip() for k, v in query.items()}
    if set(q) - {"days"}:
        return None, "Use ?days=1-730"
    try:
        days = int(q.get("days") or 90)
    except ValueError:
        return None, "days must be a whole number 1-730"
    if not 1 <= days <= 730:
        return None, "days must be 1-730"
    return {"days": str(days)}, ""


# ─────────────────────────────────────────────────────────────
# BUNDLE: market regime (composite of other feeds, shares their cache)
# ─────────────────────────────────────────────────────────────

_REGIME_INPUTS = ["fear_greed", "global_market", "market_signal", "funding_rates", "stablecoins",
                  "crowding", "funding_arb", "lighter_depth"]
REGIME_HORIZON = {"horizon": "24-72h", "valid_for_sec": 3600, "recheck_after_sec": 900,
                  "why": "Inputs are 24h changes, 1h positioning and 7d stablecoin flows: a read for the next 1 to 3 days, not intraday."}


def _regime_inputs() -> Tuple[Dict[str, Dict], Dict[str, int], Dict[str, str]]:
    def get(key: str) -> Tuple[Dict, Dict]:
        f = FEEDS_BY_KEY[key]
        return _cached(key, f["ttl"], f["builder"])

    res, errs = _parallel({k: (lambda k=k: get(k)) for k in _REGIME_INPUTS}, workers=8)
    if len(res) < 2:
        raise RuntimeError("Not enough inputs for regime: {}".format(errs))
    data, ages = {k: v[0] for k, v in res.items()}, {k: v[1]["age_sec"] for k, v in res.items()}
    try:  # 3.67.0: own on-chain stablecoin supply + Chainlink depegs replace DefiLlama once 6 days of history exist
        oc = _cached("stables_onchain", 900, lambda: stables_onchain() or {"_none": True})
        if oc[0] and not oc[0].get("_none"):
            data["stablecoins"], ages["stablecoins"] = oc[0], oc[1]["age_sec"]
            errs.pop("stablecoins", None)
    except Exception:  # noqa: BLE001
        pass
    return data, ages, errs


REGIME_DEPEG_SYSTEMIC_USD = float(os.getenv("REGIME_DEPEG_SYSTEMIC_USD", "1e9"))


def regime_decide(data: Dict[str, Dict], ages: Dict[str, int], errs: Dict[str, str],
                  coin: Optional[str] = None) -> Dict:
    """Pure rules: direction score from 5 components, then overrides for liquidity stress and crowding.
    Every component carries its value, its reading, what it points to, the feed it came from and its age."""
    comps: Dict[str, float] = {}
    flags: List[str] = []
    inputs: Dict[str, Any] = {}
    evidence: List[Dict[str, Any]] = []

    def ev(name: str, feed: str, value: Any, reading: str, points: str) -> None:
        evidence.append({"component": name, "value": value, "reading": reading, "points_to": points,
                         "source_feed": "/v1/" + feed.replace("_", "-"), "age_sec": ages.get(feed)})

    def side(x: float, lo: float = 0.15) -> str:
        return "risk_on" if x >= lo else "risk_off" if x <= -lo else "neutral"

    fg = data.get("fear_greed")
    if fg:
        comps["sentiment"] = round(_clamp((fg["value"] - 50) / 50.0), 3)
        inputs["fear_greed"] = fg["value"]
        if fg["value"] <= 20:
            flags.append("extreme_fear_contrarian_watch")
        elif fg["value"] >= 80:
            flags.append("extreme_greed_froth")
        ev("sentiment", "fear_greed", fg["value"], "Fear & Greed {} ({})".format(fg["value"], fg.get("classification")),
           side(comps["sentiment"]))

    ms = data.get("market_signal")
    if ms:
        mom_sym = coin if coin and coin in (ms.get("assets") or {}) else "BTC"
        a = ms["assets"].get(mom_sym) or {}
        if a.get("change_24h_pct") is not None:
            name = "btc_momentum" if mom_sym == "BTC" else "coin_momentum"
            comps[name] = round(_clamp(a["change_24h_pct"] / 5.0), 3)
            inputs["{}_change_24h_pct".format(mom_sym.lower())] = a["change_24h_pct"]
            ev(name, "market_signal", a["change_24h_pct"], "{} {:+.2f}% in 24h".format(mom_sym, a["change_24h_pct"]),
               side(comps[name]))
        b = ms.get("breadth") or {}
        n = (b.get("up_24h") or 0) + (b.get("down_24h") or 0)
        if n:
            comps["breadth"] = round((b["up_24h"] - b["down_24h"]) / float(n), 3)
            inputs["breadth_up_down"] = "{}/{}".format(b["up_24h"], b["down_24h"])
            ev("breadth", "market_signal", inputs["breadth_up_down"],
               "{} of {} large coins up in 24h".format(b["up_24h"], n), side(comps["breadth"]))

    gm = data.get("global_market")
    if gm and gm.get("market_cap_change_24h_pct") is not None:
        comps["total_mcap"] = round(_clamp(gm["market_cap_change_24h_pct"] / 5.0), 3)
        inputs["total_mcap_change_24h_pct"] = round(gm["market_cap_change_24h_pct"], 2)
        inputs["btc_dominance_pct"] = gm.get("btc_dominance_pct")
        ev("total_mcap", "global_market", inputs["total_mcap_change_24h_pct"],
           "Total crypto market cap {:+.2f}% in 24h".format(gm["market_cap_change_24h_pct"]), side(comps["total_mcap"]))

    sc = data.get("stablecoins")
    stress: List[str] = []
    if sc and sc.get("change_7d_pct") is not None:
        comps["liquidity"] = round(_clamp(sc["change_7d_pct"] / 1.0), 3)
        inputs["stablecoin_supply_change_7d_pct"] = sc["change_7d_pct"]
        dep = sc.get("depeg_alerts") or []
        # 3.48.0: only a depeg of a large stablecoin (>= REGIME_DEPEG_SYSTEMIC_USD, default $1B) forces
        # liquidity_stress on its own. A small one (e.g. apxUSD $0.24B at -8% on 11 Dec 2026 while total stablecoin
        # supply grew) is flagged and counts as one stress item, so it needs a second one to set the label.
        big = [d for d in dep if (d.get("supply_usd") or 0) >= REGIME_DEPEG_SYSTEMIC_USD]
        if big:
            flags.append("stablecoin_depeg")
            stress.append("stablecoin depeg: " + ", ".join(str(d.get("symbol")) for d in big[:3]))
        elif dep:
            flags.append("minor_stablecoin_depeg")
            stress.append("small stablecoin depeg: " + ", ".join(
                "{} ({:+.1f}%, ${:.2f}B)".format(d.get("symbol"), d.get("deviation_pct") or 0, (d.get("supply_usd") or 0) / 1e9)
                for d in dep[:3]))
        if sc["change_7d_pct"] <= -1.0:
            stress.append("stablecoin supply {:+.2f}% in 7d".format(sc["change_7d_pct"]))
        ev("stablecoins", "stablecoins", sc["change_7d_pct"],
           "Stablecoin supply {:+.2f}% in 7d{}".format(sc["change_7d_pct"], ", depeg alert" if big else
                                                           (", small depeg alert" if dep else "")),
           "liquidity_stress" if big or sc["change_7d_pct"] <= -1.0 else side(comps["liquidity"]))

    fr = data.get("funding_rates")
    leverage_heat = None
    if fr:
        majors = [fr["rates"][s]["annualized_pct"] for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT") if s in fr["rates"]]
        if majors:
            avg = sum(majors) / len(majors)
            leverage_heat = round(_clamp(avg / 30.0), 3)
            inputs["majors_avg_funding_annualized_pct"] = round(avg, 2)
            if avg > 20:
                flags.append("crowded_longs")
            elif avg < -5:
                flags.append("crowded_shorts_squeeze_risk")

    crowd_score = None
    cr = data.get("crowding")
    if cr:
        ca = (cr.get("assets") or {}).get(coin) if coin else None
        crowd_score = (ca or {}).get("score") if coin else (cr.get("summary") or {}).get("mean_score")
        if crowd_score is not None:
            lab = (ca or {}).get("label") if ca else ("crowded_long" if crowd_score >= 60 else "crowded_short"
                                                       if crowd_score <= -60 else "balanced_or_lean")
            ev("crowding", "crowding", crowd_score, "{} crowding score {} ({})".format(coin or "Mean", crowd_score, lab),
               "crowded_long" if crowd_score >= 60 else "crowded_short" if crowd_score <= -60 else "neutral")

    fa = data.get("funding_arb")
    if fa:
        fa_sym = coin or "BTC"
        e = (fa.get("assets") or {}).get(fa_sym)
        if e and e.get("avg_annualized_pct") is not None:
            v = e["avg_annualized_pct"]
            ev("funding", "funding_arb", v, "{} funding {:+.1f}% a year across {} venue{}{}".format(
                fa_sym, v, len(e.get("venues") or {}), "" if len(e.get("venues") or {}) == 1 else "s",
                ", spread {:.1f}%".format(e["spread_annualized_pct"]) if e.get("spread_annualized_pct") is not None else ""),
               "crowded_long" if v > 30 else "crowded_short" if v < -10 else "neutral")

    ld = data.get("lighter_depth")
    if ld:
        want = [coin] if coin else ["BTC", "ETH"]
        for m in ld.get("markets") or []:
            if m.get("symbol") not in want:
                continue
            c = (m.get("est_cost_bps_1000_usd") or {}).get("lighter")
            if c is None:
                lt = m.get("lighter") or {}
                c = lt.get("spread_bps")
            if c is None:
                continue
            thin = c >= (25 if coin and coin not in ("BTC", "ETH") else 10)
            if thin:
                stress.append("{} est. cost {} bps for $1,000".format(m["symbol"], c))
            ev("depth", "lighter_depth", c, "{} on Lighter: about {} bps cost for a $1,000 order".format(m["symbol"], c),
               "liquidity_stress" if thin else "neutral")

    if len(comps) < 2:  # no honest direction read: 502, not charged
        raise RuntimeError("Not enough direction inputs for regime: {}".format(errs))
    score = round(sum(comps.values()) / len(comps) * 100, 1)
    if score >= 30:
        regime = "risk_on"
    elif score <= -30:
        regime = "risk_off"
    elif abs(score) < 10:
        regime = "neutral"
    else:
        regime = "lean_risk_on" if score > 0 else "lean_risk_off"

    # Decision label: liquidity stress > crowding > direction.
    if len(stress) >= 1 and ("stablecoin_depeg" in flags or len(stress) >= 2):
        label, why = "liquidity_stress", "; ".join(stress)
    elif crowd_score is not None and crowd_score >= 60:
        label, why = "crowded_long", "crowding score {} (>= 60): longs pay up, squeeze-down risk".format(crowd_score)
    elif crowd_score is not None and crowd_score <= -60:
        label, why = "crowded_short", "crowding score {} (<= -60): short-squeeze risk".format(crowd_score)
    elif score >= 20:
        label, why = "risk_on", "direction score {} (>= 20)".format(score)
    elif score <= -20:
        label, why = "risk_off", "direction score {} (<= -20)".format(score)
    else:
        label, why = "neutral", "direction score {} between -20 and 20, no stress or crowding".format(score)

    # Confidence: agreement of the direction components x input coverage x strength. 0..1, rules only.
    vals = list(comps.values())
    sign = 1 if score > 0 else -1 if score < 0 else 0
    agree = (sum(1 for v in vals if v * sign > 0.05) / len(vals)) if vals and sign else 0.5
    coverage = len(data) / float(len(_REGIME_INPUTS))
    if label in ("risk_on", "risk_off"):
        conf = agree * coverage * min(1.0, 0.5 + abs(score) / 100.0)
    elif label == "neutral":
        conf = (1 - abs(score) / 20.0) * coverage * 0.8
    elif label == "liquidity_stress":
        conf = min(1.0, 0.5 + 0.2 * len(stress)) * coverage
    else:
        conf = min(1.0, 0.5 + (abs(crowd_score) - 60) / 80.0) * coverage
    conf = round(max(0.05, min(0.95, conf)), 2)
    confidence_band = "high" if conf >= 0.7 else "medium" if conf >= 0.45 else "low"

    action_hint = {"risk_on": "Conditions support adding risk; size within your own limits.",
                   "risk_off": "Conditions favour cutting or hedging risk.",
                   "neutral": "No edge from the regime; let your own signal decide.",
                   "liquidity_stress": "Reduce size and use limit orders; liquidity is thin or leaving.",
                   "crowded_long": "Avoid chasing longs; tighten stops, watch for a flush.",
                   "crowded_short": "Avoid new shorts; watch for a squeeze up."}[label]

    out = {
        "feed": "regime",
        "decision": {"label": label, "confidence": conf, "confidence_band": confidence_band, "reason": why,
                     "action_hint": action_hint, "scope": coin or "crypto_market",
                     "labels": ["risk_on", "risk_off", "neutral", "liquidity_stress", "crowded_long", "crowded_short"]},
        "horizon": REGIME_HORIZON,
        "evidence": evidence,
        "risk_on_score": score,
        "regime": regime,
        "components": comps,
        "leverage_heat": leverage_heat,
        "flags": flags,
        "inputs": inputs,
        "inputs_age_sec": ages,
        "input_errors": errs or None,
        "method": ("Direction score = mean of sentiment, momentum, breadth, total mcap and stablecoin flow (each -1..+1) x 100. "
                   "Label priority: liquidity_stress (depeg of a stablecoin >= $1B, or 2+ of: smaller depeg, stablecoin supply <= -1% in 7d, thin Lighter book) > "
                   "crowded_long/short (crowding score >= 60 / <= -60) > risk_on/off (score >= 20 / <= -20) > neutral. "
                   "Confidence = component agreement x input coverage x strength, capped 0.05..0.95."),
        "note": "Rule-based, descriptive and not backtested as a trading signal. Not advice.",
    }
    if coin:
        out["query"] = {"coin": coin}
    return out


def build_regime() -> Dict:
    """One call -> a decision label (risk-on, risk-off, liquidity stress, crowded long/short) with evidence."""
    data, ages, errs = _regime_inputs()
    return regime_decide(data, ages, errs)


def build_regime_query(params: Dict[str, str]) -> Dict:
    data, ages, errs = _regime_inputs()
    if not params:
        return regime_decide(data, ages, errs)
    coin = params["coin"]
    known = set((data.get("crowding") or {}).get("assets") or {}) | set((data.get("funding_arb") or {}).get("assets") or {}) \
        | set((data.get("market_signal") or {}).get("assets") or {})
    if coin not in known:
        raise ValueError("No regime data for {} right now; try BTC, ETH, SOL, XRP, DOGE or SUI".format(coin))
    return regime_decide(data, ages, errs, coin)


# ── Lighter (zk perp DEX): funding vs CEXs and market stats, incl. US stock/ETF perps ──
def build_lighter_funding() -> Dict:
    raw = _lighter_get("/funding-rates", timeout=10)
    by: Dict[str, Dict[str, float]] = {}
    for r in raw.get("funding_rates") or []:
        rate = _f(r.get("rate"))
        if rate is None or not r.get("symbol"):
            continue
        by.setdefault(r["symbol"], {})[r.get("exchange", "?")] = rate
    rows = []
    for sym, venues in by.items():
        ann = {v: round(x * 3 * 365 * 100, 2) for v, x in venues.items()}  # rates are per 8h on every venue
        row = {"symbol": sym, "annualized_pct": ann}
        if len(ann) >= 2:
            lo, hi = min(ann, key=ann.get), max(ann, key=ann.get)
            row.update({"spread_annualized_pct": round(ann[hi] - ann[lo], 2),
                        "cheapest_long_on": lo, "richest_short_on": hi})
        rows.append(row)
    rows.sort(key=lambda r: -(r.get("spread_annualized_pct") or 0))
    top = [r for r in rows if "lighter" in r["annualized_pct"] and r.get("spread_annualized_pct") is not None]
    return {"feed": "lighter_funding", "basis": "8h funding rates, annualized x1095",
            "venues": ["lighter", "binance", "bybit", "hyperliquid"], "markets": len(rows),
            "top_spreads": top[:15], "all": rows}


def build_lighter_markets() -> Dict:
    raw = _lighter_get("/orderBookDetails?filter=perp", timeout=12)
    rows = []
    for m in raw.get("order_book_details") or []:
        if m.get("status") != "active":
            continue
        imf = _f(m.get("min_initial_margin_fraction"))
        rows.append({
            "symbol": m.get("symbol"), "market_id": m.get("market_id"),
            "mark_price": _f(m.get("mark_price")), "index_price": _f(m.get("index_price")),
            "change_24h_pct": _f(m.get("daily_price_change")),
            "high_24h": _f(m.get("daily_price_high")), "low_24h": _f(m.get("daily_price_low")),
            "volume_24h_usd": _f(m.get("daily_quote_token_volume")),
            "trades_24h": m.get("daily_trades_count"),
            "open_interest_usd": _f(m.get("open_interest_usd")),
            "max_leverage": round(10000 / imf, 1) if imf else None,
            "taker_fee_pct": _f(m.get("taker_fee")), "maker_fee_pct": _f(m.get("maker_fee")),
        })
    rows.sort(key=lambda r: -(r.get("volume_24h_usd") or 0))
    return {"feed": "lighter_markets", "venue": "Lighter (zk-rollup perp DEX)", "markets": len(rows),
            "total_volume_24h_usd": round(sum(r["volume_24h_usd"] or 0 for r in rows)),
            "total_open_interest_usd": round(sum(r["open_interest_usd"] or 0 for r in rows)),
            "all": rows}


# ── Execution quality: order-book depth and slippage (Lighter + Hyperliquid) ──
DEPTH_NOTIONALS = (100, 500, 1000, 5000)
DEPTH_MARKETS = int(os.getenv("DEPTH_MARKETS", "10"))
DEPTH_LEVELS = 100  # orders per side requested from Lighter (about 50 KB per market)


def walk_book(levels: List[Tuple[float, float]], notional: float) -> Optional[Dict[str, float]]:
    """Market-order fill against sorted levels [(price, base_size)]. Returns the average fill price and
    slippage vs the best price in bps, or None if the visible book cannot fill the order."""
    if not levels or notional <= 0:
        return None
    best = levels[0][0]
    spent, qty = 0.0, 0.0
    for price, size in levels:
        if price <= 0 or size <= 0:
            continue
        take = min(size, (notional - spent) / price)
        spent += take * price
        qty += take
        if spent >= notional - 1e-9:
            avg = spent / qty
            return {"avg_price": avg, "slippage_bps": round(abs(avg - best) / best * 1e4, 2)}
    return None


def _depth_within(levels: List[Tuple[float, float]], mid: float, bps: float, side: str) -> Optional[float]:
    """USD resting within bps of mid, or None when the visible book does not reach that far (truncated)."""
    far = levels[-1][0]
    reach = (far - mid) / mid * 1e4 if side == "ask" else (mid - far) / mid * 1e4
    if reach < bps:
        return None
    lim = mid * (1 + bps / 1e4) if side == "ask" else mid * (1 - bps / 1e4)
    tot = 0.0
    for price, size in levels:
        if (side == "ask" and price > lim) or (side == "bid" and price < lim):
            break
        tot += price * size
    return round(tot)


def book_metrics(bids: List[Tuple[float, float]], asks: List[Tuple[float, float]]) -> Optional[Dict[str, Any]]:
    """bids high->low, asks low->high, as (price, base_size)."""
    if not bids or not asks:
        return None
    bb, ba = bids[0][0], asks[0][0]
    mid = (bb + ba) / 2
    out: Dict[str, Any] = {
        "best_bid": bb, "best_ask": ba,
        "spread_bps": round((ba - bb) / mid * 1e4, 2),
        "depth_usd_within_10bps": {"bid": _depth_within(bids, mid, 10, "bid"), "ask": _depth_within(asks, mid, 10, "ask")},
        "depth_usd_within_50bps": {"bid": _depth_within(bids, mid, 50, "bid"), "ask": _depth_within(asks, mid, 50, "ask")},
        "visible_levels": {"bid": len(bids), "ask": len(asks)},
        "visible_range_bps": {"bid": round((mid - bids[-1][0]) / mid * 1e4, 1), "ask": round((asks[-1][0] - mid) / mid * 1e4, 1)},
        "slippage_bps": {},
    }
    for n in DEPTH_NOTIONALS:
        buy, sell = walk_book(asks, n), walk_book(bids, n)
        out["slippage_bps"][str(n)] = {"buy": buy["slippage_bps"] if buy else None,
                                       "sell": sell["slippage_bps"] if sell else None}
    return out


def _lighter_book(market_id: int) -> Optional[Dict[str, Any]]:
    raw = _lighter_get("/orderBookOrders?market_id={}&limit={}".format(market_id, DEPTH_LEVELS), timeout=8)

    def agg(rows: List[Dict], reverse: bool) -> List[Tuple[float, float]]:
        by: Dict[float, float] = {}
        for r in rows or []:  # owner ids and order ids are dropped on purpose; only price levels are used
            px, sz = _f(r.get("price")), _f(r.get("remaining_base_amount"))
            if px and sz and sz > 0:
                by[px] = by.get(px, 0.0) + sz
        return sorted(by.items(), reverse=reverse)

    return book_metrics(agg(raw.get("bids"), True), agg(raw.get("asks"), False))


def _hl_book(coin: str) -> Optional[Dict[str, Any]]:
    raw = _http_post_json("https://api.hyperliquid.xyz/info", {"type": "l2Book", "coin": coin}, timeout=8)
    lv = raw.get("levels") or []
    if len(lv) != 2:
        return None
    conv = lambda rows: [(_f(r.get("px")) or 0.0, _f(r.get("sz")) or 0.0) for r in rows]
    return book_metrics(conv(lv[0]), conv(lv[1]))


def build_lighter_depth() -> Dict:
    raw = _lighter_get("/orderBookDetails?filter=perp", timeout=10)
    mk = [m for m in (raw.get("order_book_details") or []) if m.get("status") == "active"]
    mk.sort(key=lambda m: -(_f(m.get("daily_quote_token_volume")) or 0))
    top = mk[:DEPTH_MARKETS]
    jobs: Dict[str, Callable[[], Any]] = {}
    for m in top:
        jobs["L:" + m["symbol"]] = (lambda mid=m["market_id"]: _lighter_book(mid))
        if m["symbol"] in ("BTC", "ETH", "SOL", "HYPE", "ZEC", "LIT", "XRP", "DOGE", "SUI", "AVAX", "LINK"):
            jobs["H:" + m["symbol"]] = (lambda c=m["symbol"]: _hl_book(c))
    res, errs = _parallel(jobs, workers=5)
    rows = []
    for m in top:
        sym = m["symbol"]
        lt, hl = res.get("L:" + sym), res.get("H:" + sym)
        row: Dict[str, Any] = {"symbol": sym, "volume_24h_usd": round(_f(m.get("daily_quote_token_volume")) or 0),
                               "open_interest_usd": round(_f(m.get("open_interest_usd")) or 0),
                               "lighter": lt, "hyperliquid": hl}
        if lt and hl:
            def total(b):
                x = (b["slippage_bps"]["1000"]["buy"], b["slippage_bps"]["1000"]["sell"])
                return None if None in x else round((x[0] + x[1]) / 2 + b["spread_bps"] / 2, 2)
            cl, ch = total(lt), total(hl)
            if cl is not None and ch is not None:
                row["cheaper_for_1000_usd_roundtrip_half"] = "lighter" if cl <= ch else "hyperliquid"
                row["est_cost_bps_1000_usd"] = {"lighter": cl, "hyperliquid": ch}
        rows.append(row)
    if not any(r["lighter"] for r in rows):
        raise RuntimeError("Lighter order books unavailable: {}".format(errs))
    return {"feed": "lighter_depth", "venues": ["lighter", "hyperliquid"], "notionals_usd": list(DEPTH_NOTIONALS),
            "markets": rows, "errors": errs or None,
            "note": ("Slippage_bps = average fill vs best price for a market order of that size, from the visible book "
                     "(Lighter: top %d orders per side; Hyperliquid: top 20 levels). Slippage is measured against the best price on the "
                     "side you trade; add half the spread to get it versus the mid price. null = the visible book cannot fill "
                     "that size; depth_usd_within_* = null when the visible book does not reach that far (see visible_range_bps). Indicative only, not a guaranteed execution price. Hyperliquid is shown only where the "
                     "same coin trades there." % DEPTH_LEVELS)}


# ── Crowding score: one number per asset from funding, retail/top positioning and OI build ──
def _clampf(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def crowding_score(funding_ann_pcts: List[float], global_ls: Optional[float], top_ls: Optional[float],
                   oi_contracts_chg_24h: Optional[float]) -> Dict[str, Any]:
    """Descriptive indicator, -100 (crowded short) .. +100 (crowded long). Weights are fixed and visible; the
    score is NOT a backtested prediction. Missing inputs are listed, never filled in."""
    missing: List[str] = []
    parts: Dict[str, float] = {}
    if funding_ann_pcts:
        parts["funding"] = _clampf(sum(funding_ann_pcts) / len(funding_ann_pcts) / 60.0)
    else:
        missing.append("funding")
    if global_ls and global_ls > 0:
        parts["retail_long_short"] = _clampf(math.log(global_ls) / math.log(2.0))
    else:
        missing.append("global_long_short_ratio")
    if top_ls and top_ls > 0:
        parts["top_trader_long_short"] = _clampf(math.log(top_ls) / math.log(2.0))
    else:
        missing.append("top_trader_long_short_ratio")
    w = {"funding": 0.5, "retail_long_short": 0.3, "top_trader_long_short": 0.2}
    if not parts:
        return {"score": None, "label": "insufficient_data", "components": {}, "missing": missing}
    base = sum(parts[k] * w[k] for k in parts) / sum(w[k] for k in parts)
    oi_boost = 0.0
    if oi_contracts_chg_24h is not None:
        oi_boost = _clampf(oi_contracts_chg_24h / 10.0, 0.0, 1.0)  # rising leverage amplifies either side
    else:
        missing.append("oi_contracts_change_24h")
    score = round(_clampf(base * (1 + 0.25 * oi_boost)) * 100, 1)
    label = ("crowded_long" if score >= 60 else "crowded_short" if score <= -60
             else "lean_long" if score >= 25 else "lean_short" if score <= -25 else "balanced")
    return {"score": score, "label": label, "components": {k: round(v, 3) for k, v in parts.items()},
            "oi_amplifier": round(oi_boost, 3), "missing": missing}


def build_crowding() -> Dict:
    pos, _ = _cached("positioning", 120, build_positioning)
    fund, _ = _cached("funding_rates", 60, build_funding_rates)
    try:
        lf, _ = _cached("lighter_funding", 120, build_lighter_funding)
        lf_by = {r["symbol"]: r["annualized_pct"] for r in lf.get("all", [])}
    except Exception:
        lf_by = {}
    assets: Dict[str, Any] = {}
    for base, p in (pos.get("assets") or {}).items():
        fr: List[float] = []
        srcs: List[str] = []
        b = (fund.get("rates") or {}).get(base + "USDT")
        if b and b.get("annualized_pct") is not None:
            fr.append(b["annualized_pct"]); srcs.append("binance")
        for venue, val in (lf_by.get(base) or {}).items():
            if venue != "binance" and val is not None:
                fr.append(val); srcs.append(venue)
        res = crowding_score(fr, p.get("global_long_short_ratio"), p.get("top_trader_long_short_ratio"),
                             p.get("oi_contracts_change_24h_pct"))
        res["inputs"] = {"funding_annualized_pct_mean": round(sum(fr) / len(fr), 2) if fr else None,
                         "funding_venues": srcs,
                         "global_long_short_ratio": p.get("global_long_short_ratio"),
                         "top_trader_long_short_ratio": p.get("top_trader_long_short_ratio"),
                         "oi_contracts_change_24h_pct": p.get("oi_contracts_change_24h_pct"),
                         "taker_bias": p.get("taker_bias")}
        assets[base] = res
    if not assets:
        raise RuntimeError("no assets for crowding")
    scored = [a["score"] for a in assets.values() if a["score"] is not None]
    return {"feed": "crowding", "assets": assets,
            "summary": {"mean_score": round(sum(scored) / len(scored), 1) if scored else None,
                        "highest_score_asset": max(assets, key=lambda k: assets[k]["score"] if assets[k]["score"] is not None else -999),
                        "lowest_score_asset": min(assets, key=lambda k: assets[k]["score"] if assets[k]["score"] is not None else 999)},
            "method": ("score = 100 x clamp(0.5 x funding/60% + 0.3 x log2(retail long/short) + 0.2 x log2(top-trader "
                       "long/short), -1, 1) x (1 + 0.25 x OI-build) , weights renormalised over available inputs. "
                       "Positive = longs crowded. A descriptive indicator from Binance positioning plus Binance, Lighter, "
                       "Bybit and Hyperliquid funding; it is not a backtested trading signal."),
            "sources": ["binance_futures", "lighter", "bybit", "hyperliquid"]}


# ── Free source-health probe: which upstreams work from this NAS right now ──
_PROBES: Dict[str, Callable[[], Any]] = {
    "binance_funding": lambda: _http_get_json("https://fapi.binance.com/fapi/v1/premiumIndex?symbol=BTCUSDT", timeout=6),
    "binance_positioning": lambda: _http_get_json("https://fapi.binance.com/futures/data/globalLongShortAccountRatio?symbol=BTCUSDT&period=1h&limit=1", timeout=6),
    "lighter_funding": lambda: _lighter_get("/funding-rates", timeout=6),
    "lighter_orderbook": lambda: _lighter_get("/orderBookOrders?market_id=1&limit=5", timeout=6),
    "hyperliquid": lambda: _http_post_json("https://api.hyperliquid.xyz/info", {"type": "l2Book", "coin": "BTC"}, timeout=6),
    "coingecko": lambda: _cg_get("/ping", timeout=6),
    "defillama": lambda: _http_get_json("https://api.llama.fi/tvl/aave", timeout=8),
    "fear_greed": lambda: _http_get_json("https://api.alternative.me/fng/?limit=1", timeout=6),
    "mempool": lambda: _http_get_json(MEMPOOL_API + "/v1/fees/recommended", timeout=6),
    "base_rpc": lambda: _rpc(BASE_RPC, "eth_blockNumber", [], timeout=6),
    "first_epss": lambda: parse_epss(_http_get_json(VULN_EPSS_URL + "?cve=CVE-2021-44228", timeout=8)),
    "osv": lambda: _http_post(VULN_OSV_URL + "/query", {"package": {"name": "lodash", "ecosystem": "npm"},
                                                        "version": "4.17.20"}, timeout=8)[0]["vulns"],
    "github_advisories": lambda: parse_gh_advisories(_http_get_json(
        VULN_GH_ADVISORIES + "?type=reviewed&per_page=1", timeout=8, headers=_GH_HEADERS)),
}


def build_source_health() -> Dict:
    out: Dict[str, Any] = {}

    def timed(name: str, fn: Callable[[], Any]) -> Callable[[], Any]:
        def run() -> Dict[str, Any]:
            t = time.time()
            try:
                fn()
                return {"ok": True, "ms": int((time.time() - t) * 1000)}
            except Exception as exc:
                return {"ok": False, "ms": int((time.time() - t) * 1000), "error": str(exc)[:120]}
        return run

    res, _ = _parallel({k: timed(k, f) for k, f in _PROBES.items()}, workers=5)
    out.update(res)
    ok = sum(1 for v in out.values() if v.get("ok"))
    return {"checked_at": int(time.time()), "ok": ok, "total": len(_PROBES), "sources": out,
            "note": "Free endpoint, cached 5 minutes. Shows which upstream data sources this server can reach right now."}


# ─────────────────────────────────────────────────────────────
# FEED REGISTRY (single source of truth for routing, 402s and every discovery surface)
# Descriptions: <= 500 chars (facilitators reject longer), describe the data and when to use it.
# Examples: small but real-shaped; they go into the Bazaar listing so agents know what they buy.
# ─────────────────────────────────────────────────────────────

# ─────────────────────────────────────────────────────────────
# VULNERABILITY FEEDS (3.13.0): /v1/cve-risk and /v1/package-risk.
# Sources and licences (checked 2026-11-30): CISA KEV = CC0 (cisagov/kev-data); EPSS by FIRST = free to the
# public, attribution requested (https://www.first.org/epss); GitHub Advisory Database via OSV = CC BY 4.0
# (only GHSA-* records are used; other OSV sources have other licences and are left out).
# Parameters are validated BEFORE payment: a bad query gets a free HTTP 400.
# ─────────────────────────────────────────────────────────────
VULN_KEV_URLS = [
    "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json",
    "https://raw.githubusercontent.com/cisagov/kev-data/main/known_exploited_vulnerabilities.json",
]
VULN_EPSS_URL = "https://api.first.org/data/v1/epss"
VULN_OSV_URL = "https://api.osv.dev/v1"
VULN_ATTRIBUTION = [
    "CISA Known Exploited Vulnerabilities catalog (CC0)",
    "EPSS by FIRST, https://www.first.org/epss",
    "GitHub Advisory Database (CC BY 4.0) via OSV.dev",
]
_QCACHE: Dict[str, Tuple[float, Any]] = {}
_QCACHE_LOCK = threading.Lock()
QCACHE_MAX = 300


def _qcached(key: str, ttl_sec: int, fn: Callable[[], Any]) -> Tuple[Any, Dict[str, Any]]:
    """Small separate cache for per-query answers, so thousands of different queries can never evict the main feeds."""
    now = time.time()
    with _QCACHE_LOCK:
        hit = _QCACHE.get(key)
    if hit and now - hit[0] < ttl_sec:
        return hit[1], {"age_sec": int(now - hit[0]), "stale": False}
    try:
        val = fn()
    except Exception as exc:
        feed_health_note(key.split(":")[0], "fail", str(exc))
        raise
    feed_health_note(key.split(":")[0], "ok")
    with _QCACHE_LOCK:
        _QCACHE[key] = (now, val)
        while len(_QCACHE) > QCACHE_MAX:
            _QCACHE.pop(min(_QCACHE.items(), key=lambda x: x[1][0])[0], None)
    return val, {"age_sec": 0, "stale": False}


_CVE_RE = re.compile(r"^CVE-\d{4}-\d{4,7}$")
_PKG_NAME_RE = re.compile(r"^[A-Za-z0-9@/._:+\-]{1,214}$")
_PKG_VERSION_RE = re.compile(r"^[A-Za-z0-9._+~:\-]{1,64}$")
VULN_ECOSYSTEMS = {"npm": "npm", "pypi": "PyPI", "go": "Go", "maven": "Maven", "nuget": "NuGet",
                   "rubygems": "RubyGems", "crates.io": "crates.io", "packagist": "Packagist"}
_SEV_RANK = {"CRITICAL": 4, "HIGH": 3, "MODERATE": 2, "MEDIUM": 2, "LOW": 1}
_PRIO_RANK = {"clean": 0, "monitor": 1, "patch_soon": 2, "patch_now": 3}
VULN_MAX_RECORDS = 20


def _only_params(query: Dict[str, List[str]], allowed: List[str]) -> Tuple[Optional[Dict[str, str]], str]:
    out: Dict[str, str] = {}
    for k, v in query.items():
        if k not in allowed:
            return None, "Unknown parameter '{}'. Allowed: {}".format(k[:40], ", ".join(allowed))
        if len(v) != 1:
            return None, "Parameter '{}' given more than once".format(k)
        out[k] = v[0].strip()
    for k in allowed:
        if not out.get(k):
            return None, "Missing parameter '{}'".format(k)
    return out, ""


_DEFI_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9.\-]{1,60}$")
_DEFI_CHAIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._\-]{1,40}$")
_LLAMA_SPECIAL = {"staking", "pool2", "borrowed", "vesting", "treasury", "offers", "doublecounted", "liquidstaking", "dcandlsoverlap"}


def validate_defi_params(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    """Optional: no query = the full DeFi snapshot. ?protocol=<slug> or ?chain=<name> (one of them)."""
    if not query:
        return {}, ""
    out: Dict[str, str] = {}
    for k, v in query.items():
        if k not in ("protocol", "chain"):
            return None, "Unknown parameter '{}'. Optional: protocol (e.g. aave) or chain (e.g. Base)".format(k[:40])
        if len(v) != 1 or not v[0].strip():
            return None, "Parameter '{}' must be given once, with a value".format(k)
        out[k] = v[0].strip()
    if len(out) > 1:
        return None, "Use either protocol or chain, not both"
    if "protocol" in out:
        slug = out["protocol"].lower()
        if not _DEFI_SLUG_RE.match(slug):
            return None, "protocol must be a DefiLlama slug like aave, lido or uniswap-v3"
        return {"protocol": slug}, ""
    if not _DEFI_CHAIN_RE.match(out["chain"]):
        return None, "chain must be a chain name like Ethereum, Base or Solana"
    return {"chain": out["chain"]}, ""


def _llama_chain_tvls(p: Dict) -> Dict[str, float]:
    out = {}
    for k, v in (p.get("chainTvls") or {}).items():
        if "-" in k or k.lower() in _LLAMA_SPECIAL:
            continue
        f = _f(v)
        if f and f > 0:
            out[k] = f
    return out


def _build_llama_slim() -> Dict:
    """Compact copy of DefiLlama /protocols for per-protocol and per-chain answers (the raw list is large)."""
    raw = _http_get_json("https://api.llama.fi/protocols", timeout=12)
    rows = []
    for p in raw:
        tvl = _f(p.get("tvl")) or 0.0
        if tvl <= 0 or p.get("category") == "CEX":  # same rule as the main feed: exchanges are not DeFi
            continue
        rows.append({"slug": p.get("slug"), "name": p.get("name"), "category": p.get("category"), "tvl": tvl,
                     "c1": _f(p.get("change_1d")), "c7": _f(p.get("change_7d")), "chains": _llama_chain_tvls(p)})
    del raw
    rows.sort(key=lambda r: -r["tvl"])
    return {"protocols": rows}


def build_defi_query(params: Dict[str, str]) -> Dict:
    if not params:
        return build_defi_tvl()
    slim, _ = _cached("llama_protocols_slim", 900, _build_llama_slim)
    prots = slim["protocols"]
    try:
        regime = (_cached("defi_tvl", 180, build_defi_tvl)[0].get("total") or {}).get("regime")
    except Exception:  # noqa: BLE001 - the market label is a bonus, never a reason to fail
        regime = None
    if "protocol" in params:
        q = params["protocol"]
        hit = next((p for p in prots if (p["slug"] or "").lower() == q), None) or \
            next((p for p in prots if (p["name"] or "").lower() == q), None)
        if not hit:
            close = [p["slug"] for p in prots if (p["slug"] or "").startswith(q[:4])][:5]
            raise ValueError("unknown protocol '{}'; try one of: {}".format(q, ", ".join(close) or "aave, lido, uniswap-v3"))
        ctot = sum(hit["chains"].values()) or hit["tvl"]
        chains = sorted(hit["chains"].items(), key=lambda kv: -kv[1])[:15]
        return {"feed": "defi_tvl", "query": {"protocol": q},
                "protocol": {"name": hit["name"], "slug": hit["slug"], "category": hit["category"],
                             "tvl_usd": round(hit["tvl"], 0), "change_1d_pct": hit["c1"], "change_7d_pct": hit["c7"],
                             "rank_by_tvl": prots.index(hit) + 1,
                             "chains": [{"chain": c, "tvl_usd": round(v, 0), "share_pct": round(v / ctot * 100, 2)}
                                        for c, v in chains]},
                "defi_market_regime": regime,
                "note": "From DefiLlama /protocols. Rank counts all protocols with TVL above 0. Data only, not advice."}
    want = params["chain"].lower()
    names = {}
    for p in prots:
        for c in p["chains"]:
            names.setdefault(c.lower(), c)
    chain = names.get(want)
    if not chain:
        big = sorted(names.values(), key=lambda c: -sum(p["chains"].get(c, 0) for p in prots[:200]))[:8]
        raise ValueError("unknown chain '{}'; try one of: {}".format(params["chain"], ", ".join(big)))
    on = sorted(((p, p["chains"][chain]) for p in prots if chain in p["chains"]), key=lambda t: -t[1])
    total = sum(v for _, v in on)
    cats: Dict[str, float] = {}
    for p, v in on:
        cats[p["category"] or "Other"] = cats.get(p["category"] or "Other", 0.0) + v
    return {"feed": "defi_tvl", "query": {"chain": chain},
            "chain": {"name": chain, "protocols_listed": len(on), "sum_protocol_tvl_usd": round(total, 0)},
            "top_protocols": [{"name": p["name"], "slug": p["slug"], "category": p["category"],
                               "tvl_on_chain_usd": round(v, 0), "share_pct": round(v / total * 100, 2) if total else None,
                               "change_7d_pct": p["c7"]} for p, v in on[:20]],
            "top_categories": [{"category": c, "tvl_on_chain_usd": round(v, 0)}
                               for c, v in sorted(cats.items(), key=lambda kv: -kv[1])[:8]],
            "defi_market_regime": regime,
            "note": "Sum of DefiLlama protocol TVL on this chain (staking/pool2/borrowed excluded); can differ from "
                    "the chain total. Change is the protocol's total 7d change. Data only, not advice."}


def validate_cve_params(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    p, err = _only_params(query, ["cve"])
    if p is None:
        return None, err
    cve = p["cve"].upper()
    if not _CVE_RE.match(cve):
        return None, "cve must look like CVE-2021-44228"
    return {"cve": cve}, ""


def validate_package_params(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    p, err = _only_params(query, ["ecosystem", "name", "version"])
    if p is None:
        return None, err
    eco = VULN_ECOSYSTEMS.get(p["ecosystem"].lower())
    if not eco:
        return None, "ecosystem must be one of: " + ", ".join(sorted(VULN_ECOSYSTEMS))
    if not _PKG_NAME_RE.match(p["name"]):
        return None, "name has invalid characters or is longer than 214"
    if not _PKG_VERSION_RE.match(p["version"]):
        return None, "version has invalid characters or is longer than 64"
    return {"ecosystem": eco, "name": p["name"], "version": p["version"]}, ""


def parse_kev(raw: Any) -> Dict[str, Dict[str, Any]]:
    rows = raw.get("vulnerabilities") if isinstance(raw, dict) else None
    if not isinstance(rows, list) or len(rows) < 500:  # real catalog has 1,800+; refuse a truncated file
        raise RuntimeError("KEV catalog looks incomplete")
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        cid = str(r.get("cveID") or "").upper()
        if cid:
            out[cid] = {
                "name": r.get("vulnerabilityName"), "vendor": r.get("vendorProject"), "product": r.get("product"),
                "date_added": r.get("dateAdded"), "due_date": r.get("dueDate"),
                "required_action": r.get("requiredAction"),
                "known_ransomware_use": r.get("knownRansomwareCampaignUse"),
            }
    return out


def _load_kev() -> Dict[str, Dict[str, Any]]:
    last: Optional[Exception] = None
    for url in VULN_KEV_URLS:
        try:
            return parse_kev(_http_get_json(url, timeout=20))
        except Exception as exc:  # noqa: BLE001 - try the next mirror
            last = exc
    raise RuntimeError("KEV catalog unavailable: {}".format(str(last)[:120]))


_KEV_LAST: Dict[str, Any] = {}


def _kev_or_last() -> Dict[str, Any]:
    try:
        _KEV_LAST["kev"] = _load_kev()
    except Exception:
        if "kev" not in _KEV_LAST:
            raise
    return {"kev": _KEV_LAST["kev"]}  # an older catalog beats no answer: KEV changes a few times a week


def kev_catalog() -> Dict[str, Dict[str, Any]]:
    data, _ = _qcached("vuln_kev_catalog", 6 * 3600, _kev_or_last)
    return data["kev"]


def parse_epss(raw: Any) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    rows = raw.get("data") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        raise RuntimeError("EPSS answer has no data list")
    for r in rows:
        cid = str(r.get("cve") or "").upper()
        score, pct = _f(r.get("epss")), _f(r.get("percentile"))
        if cid and score is not None:
            out[cid] = {"score": round(score, 5), "percentile": round(pct, 4) if pct is not None else None,
                        "date": r.get("date")}
    return out


def epss_for(cves: List[str]) -> Dict[str, Dict[str, Any]]:
    cves = sorted(set(cves))[:60]
    if not cves:
        return {}
    key = "vuln_epss:" + hashlib.sha1(",".join(cves).encode()).hexdigest()[:16]
    data, _ = _qcached(key, 6 * 3600, lambda: {"epss": parse_epss(
        _http_get_json(VULN_EPSS_URL + "?" + urllib.parse.urlencode({"cve": ",".join(cves)}), timeout=15))})
    return data["epss"]


def cve_priority(in_kev: bool, epss: Optional[float], severity: Optional[str]) -> Tuple[str, str]:
    if in_kev:
        return "patch_now", "listed as actively exploited in CISA KEV"
    if epss is not None and epss >= 0.1:
        return "patch_soon", "EPSS exploit probability {:.0f}% in the next 30 days".format(epss * 100)
    if (severity or "").upper() == "CRITICAL":
        return "patch_soon", "critical severity"
    return "monitor", "not in KEV, low exploit probability"


# 3.73.0: descriptive EU context for actively exploited CVEs (CYBER_PLAN item D). Text summarises
# Regulation (EU) 2024/2847 (Cyber Resilience Act) Art. 14 and Directive (EU) 2022/2555 (NIS2) Art. 23;
# EUR-Lex content is reusable under Commission Decision 2011/833/EU. Not legal advice.
EU_OBLIGATIONS_KEV = {
    "applies_when": "the CVE is listed as actively exploited (CISA KEV); EU duties depend on your role",
    "cra_manufacturers": {
        "law": "Regulation (EU) 2024/2847 (Cyber Resilience Act), Article 14",
        "who": "manufacturers of products with digital elements placed on the EU market",
        "from": "2026-09-11",
        "duty": "notify an actively exploited vulnerability in your product via the ENISA single reporting platform",
        "deadlines": {"early_warning": "24 hours after becoming aware", "notification": "72 hours",
                      "final_report": "14 days after a corrective or mitigating measure is available"},
        "source": "https://eur-lex.europa.eu/eli/reg/2024/2847/oj",
    },
    "nis2_entities": {
        "law": "Directive (EU) 2022/2555 (NIS2), Article 23, as transposed nationally",
        "who": "essential and important entities, only if exploitation causes a significant incident",
        "duty": "report the significant incident to the national CSIRT or competent authority",
        "deadlines": {"early_warning": "24 hours", "incident_notification": "72 hours", "final_report": "1 month"},
        "source": "https://eur-lex.europa.eu/eli/dir/2022/2555/oj",
    },
    "note": "descriptive summary, not legal advice; check national transposition and your role",
}


def build_cve_risk(p: Dict[str, str]) -> Dict[str, Any]:
    cve = p["cve"]
    kev = kev_catalog().get(cve)
    ep = epss_for([cve]).get(cve)
    prio, why = cve_priority(kev is not None, ep["score"] if ep else None, None)
    return {
        "feed": "cve_risk", "cve": cve, "priority": prio, "why": why,
        "known_exploited": kev is not None, "kev": kev, "epss": ep,
        "eu_obligations": EU_OBLIGATIONS_KEV if kev is not None else None,
        "notes": ["priority uses KEV and EPSS only; severity is not scored for a bare CVE",
                  "epss is null when FIRST has no score yet (new or unknown CVE)"],
        "attribution": VULN_ATTRIBUTION,
    }


def parse_ghsa_record(rec: Dict[str, Any], ecosystem: str, name: str) -> Dict[str, Any]:
    cves = sorted({a.upper() for a in (rec.get("aliases") or []) if isinstance(a, str) and _CVE_RE.match(a.upper())})
    sev = str((rec.get("database_specific") or {}).get("severity") or "").upper() or None
    fixed: List[str] = []
    for aff in rec.get("affected") or []:
        pk = aff.get("package") or {}
        if str(pk.get("ecosystem")) != ecosystem or str(pk.get("name", "")).lower() != name.lower():
            continue
        for rng in aff.get("ranges") or []:
            for ev in rng.get("events") or []:
                if ev.get("fixed") and ev["fixed"] not in fixed:
                    fixed.append(str(ev["fixed"]))
    return {"id": rec.get("id"), "summary": (rec.get("summary") or "")[:200], "severity": sev, "cves": cves,
            "fixed_in": fixed[:4], "published": rec.get("published"), "modified": rec.get("modified")}


def _osv_vulns(ecosystem: str, name: str, version: str) -> List[Dict[str, Any]]:
    body: Dict[str, Any] = {"package": {"name": name, "ecosystem": ecosystem}, "version": version}
    recs: List[Dict[str, Any]] = []
    for _ in range(3):  # paging
        res, _h = _http_post(VULN_OSV_URL + "/query", body, timeout=15)
        if not isinstance(res, dict) or "vulns" not in res and res.get("code"):
            raise RuntimeError("OSV error: {}".format(str((res or {}).get("message"))[:120]))
        recs += [v for v in (res.get("vulns") or []) if isinstance(v, dict)]
        tok = res.get("next_page_token")
        if not tok or len(recs) > 200:
            break
        body = dict(body, page_token=tok)
    ghsa = [v for v in recs if str(v.get("id", "")).startswith("GHSA-")][:VULN_MAX_RECORDS]
    full: List[Dict[str, Any]] = []
    for v in ghsa:  # query answers may be slim: fetch the full record when needed
        if v.get("affected") is None or v.get("aliases") is None:
            try:
                v = _http_get_json(VULN_OSV_URL + "/vulns/" + urllib.parse.quote(str(v["id"])), timeout=10)
            except Exception:  # noqa: BLE001
                pass
        full.append(v)
    return full


def summarize_package(vulns: List[Dict[str, Any]], kev: Dict[str, Any], epss: Dict[str, Any]) -> Dict[str, Any]:
    items = []
    worst = "clean"
    for v in vulns:
        in_kev = any(c in kev for c in v["cves"])
        best = max([epss[c]["score"] for c in v["cves"] if c in epss] or [None], key=lambda x: -1 if x is None else x)
        prio, why = cve_priority(in_kev, best, v["severity"])
        if _PRIO_RANK[prio] > _PRIO_RANK[worst]:
            worst = prio
        items.append(dict(v, priority=prio, why=why, known_exploited=in_kev, epss_max=best))
    items.sort(key=lambda x: (-_PRIO_RANK[x["priority"]], -(_SEV_RANK.get(x["severity"] or "", 0)),
                              -(x["epss_max"] or 0)))
    return {"verdict": worst, "advisories": items}


def build_package_risk(p: Dict[str, str]) -> Dict[str, Any]:
    vulns = [parse_ghsa_record(v, p["ecosystem"], p["name"]) for v in _osv_vulns(p["ecosystem"], p["name"], p["version"])]
    kev = kev_catalog()
    cves = [c for v in vulns for c in v["cves"]]
    epss = epss_for(cves) if cves else {}
    s = summarize_package(vulns, kev, epss)
    fixes = sorted({f for v in s["advisories"] for f in v["fixed_in"]})
    return {
        "feed": "package_risk", "package": {"ecosystem": p["ecosystem"], "name": p["name"], "version": p["version"]},
        "verdict": s["verdict"], "advisory_count": len(s["advisories"]),
        "known_exploited_count": sum(1 for v in s["advisories"] if v["known_exploited"]),
        "fixed_versions_seen": fixes[:8], "advisories": s["advisories"],
        "notes": ["only GitHub-reviewed advisories (GHSA) are used; 'clean' means none exists for this exact version, "
                  "not that the package is safe",
                  "verdict: patch_now = a CVE is in CISA KEV; patch_soon = EPSS >= 10% or critical severity; "
                  "monitor = other advisories",
                  "up to {} advisories are returned".format(VULN_MAX_RECORDS)],
        "attribution": VULN_ATTRIBUTION,
    }


VULN_GH_ADVISORIES = "https://api.github.com/advisories"
_GH_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


def _gh_patched(v: Dict[str, Any]) -> Optional[str]:
    fp = v.get("first_patched_version")
    if isinstance(fp, dict):  # older API shape
        fp = fp.get("identifier")
    return str(fp) if fp else None


def parse_gh_advisories(rows: Any) -> List[Dict[str, Any]]:
    if not isinstance(rows, list):
        raise RuntimeError("GitHub advisories answer is not a list")
    out = []
    for a in rows:
        if not isinstance(a, dict) or not str(a.get("ghsa_id", "")).startswith("GHSA-"):
            continue
        cve = str(a.get("cve_id") or "").upper()
        pk = []
        for v in a.get("vulnerabilities") or []:
            p = (v or {}).get("package") or {}
            pk.append({"ecosystem": p.get("ecosystem"), "name": p.get("name"),
                       "vulnerable": v.get("vulnerable_version_range"), "patched": _gh_patched(v)})
        out.append({"id": a["ghsa_id"], "cve": cve if _CVE_RE.match(cve) else None,
                    "severity": str(a.get("severity") or "").upper() or None,
                    "summary": (a.get("summary") or "")[:200], "published": a.get("published_at"),
                    "packages": pk[:5], "url": a.get("html_url")})
    return out


def _gh_recent(since_date: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for sev in ("critical", "high"):
        q = urllib.parse.urlencode({"type": "reviewed", "severity": sev, "published": ">=" + since_date,
                                    "per_page": 50, "sort": "published", "direction": "desc"})
        rows += parse_gh_advisories(_http_get_json(VULN_GH_ADVISORIES + "?" + q, timeout=15, headers=_GH_HEADERS))
    return rows


def security_changes_summary(kev: Dict[str, Dict[str, Any]], advisories: List[Dict[str, Any]],
                             epss: Dict[str, Dict[str, Any]], now_ts: int, kev_days: int = 7) -> Dict[str, Any]:
    cutoff = time.strftime("%Y-%m-%d", time.gmtime(now_ts - kev_days * 86400))
    added = [dict(v, cve=c, epss=epss.get(c)) for c, v in kev.items() if str(v.get("date_added") or "") >= cutoff]
    added.sort(key=lambda x: (x.get("date_added") or "", x["cve"]), reverse=True)
    adv = []
    for a in advisories:
        e = epss.get(a["cve"]) if a["cve"] else None
        in_kev = bool(a["cve"] and a["cve"] in kev)
        prio, why = cve_priority(in_kev, e["score"] if e else None, a["severity"])
        adv.append(dict(a, epss=e, known_exploited=in_kev, priority=prio, why=why))
    adv.sort(key=lambda x: (-_PRIO_RANK[x["priority"]], -_SEV_RANK.get(x["severity"] or "", 0),
                            -((x["epss"] or {}).get("score") or 0)))
    return {"kev_added": added[:50], "kev_added_count": len(added),
            "new_advisories": adv[:60], "new_advisory_count": len(adv),
            "ecosystems": sorted({p["ecosystem"] for a in adv for p in a["packages"] if p.get("ecosystem")})}


def build_security_changes() -> Dict[str, Any]:
    now = int(time.time())
    kev = kev_catalog()
    adv = _gh_recent(time.strftime("%Y-%m-%d", time.gmtime(now - 2 * 86400)))
    cutoff = time.strftime("%Y-%m-%d", time.gmtime(now - 7 * 86400))
    cves = [c for c, v in kev.items() if str(v.get("date_added") or "") >= cutoff] + [a["cve"] for a in adv if a["cve"]]
    epss = epss_for(cves) if cves else {}
    s = security_changes_summary(kev, adv, epss, now)
    return dict({"feed": "security_changes", "window": {"kev_days": 7, "advisory_days": 2}}, **s,
                notes=["one call instead of diffing the KEV catalog and 300,000 EPSS rows yourself",
                       "new_advisories = GitHub-reviewed critical and high advisories published in the last 2 days",
                       "priority: patch_now = in CISA KEV; patch_soon = EPSS >= 10% or critical; else monitor"],
                attribution=VULN_ATTRIBUTION)


DEP_MAX = 50
DEP_MAX_HYDRATE = 60


def validate_dependency_params(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    p, err = _only_params(query, ["packages"])
    if p is None:
        return None, err
    items = [x.strip() for x in p["packages"].split(",") if x.strip()]
    if not items or len(items) > DEP_MAX:
        return None, "packages must list 1 to {} entries as ecosystem:name@version, comma separated".format(DEP_MAX)
    seen, out = set(), []
    for it in items:
        if ":" not in it or "@" not in it[1:]:
            return None, "bad entry '{}': use ecosystem:name@version, e.g. npm:lodash@4.17.20".format(it[:60])
        eco_raw, rest = it.split(":", 1)
        name, ver = rest.rsplit("@", 1)
        q, e = validate_package_params({"ecosystem": [eco_raw], "name": [name], "version": [ver]})
        if q is None:
            return None, "bad entry '{}': {}".format(it[:60], e)
        k = "{}:{}@{}".format(q["ecosystem"], q["name"], q["version"])
        if k not in seen:
            seen.add(k)
            out.append(k)
    return {"packages": ",".join(sorted(out))}, ""


def _split_dep(k: str) -> Dict[str, str]:
    eco, rest = k.split(":", 1)
    name, ver = rest.rsplit("@", 1)
    return {"ecosystem": eco, "name": name, "version": ver}


def _osv_batch(pkgs: List[Dict[str, str]]) -> List[List[str]]:
    """GHSA ids per package from OSV querybatch (ids only; first page per package)."""
    body = {"queries": [{"package": {"name": p["name"], "ecosystem": p["ecosystem"]}, "version": p["version"]}
                        for p in pkgs]}
    res, _h = _http_post(VULN_OSV_URL + "/querybatch", body, timeout=20)
    rows = res.get("results") if isinstance(res, dict) else None
    if not isinstance(rows, list) or len(rows) != len(pkgs):
        raise RuntimeError("OSV batch answer has the wrong shape")
    return [[str(v.get("id")) for v in (r or {}).get("vulns") or [] if str(v.get("id", "")).startswith("GHSA-")]
            for r in rows]


def build_dependency_risk(p: Dict[str, str]) -> Dict[str, Any]:
    pkgs = [_split_dep(k) for k in p["packages"].split(",")]
    ids_per = _osv_batch(pkgs)
    want = sorted({i for ids in ids_per for i in ids})
    truncated = len(want) > DEP_MAX_HYDRATE
    fetch = {i: (lambda i=i: _http_get_json(VULN_OSV_URL + "/vulns/" + urllib.parse.quote(i), timeout=10))
             for i in want[:DEP_MAX_HYDRATE]}
    recs, errs = _parallel(fetch, workers=6)
    if want and not recs:
        raise RuntimeError("OSV advisory details unavailable")
    kev = kev_catalog()
    parsed = {}
    results = []
    for pk, ids in zip(pkgs, ids_per):
        vulns = [parse_ghsa_record(recs[i], pk["ecosystem"], pk["name"]) for i in ids if i in recs]
        parsed[(pk["ecosystem"], pk["name"], pk["version"])] = vulns
    cves = sorted({c for vs in parsed.values() for v in vs for c in v["cves"]})
    epss = epss_for(cves) if cves else {}
    for pk, ids in zip(pkgs, ids_per):
        s = summarize_package(parsed[(pk["ecosystem"], pk["name"], pk["version"])], kev, epss)
        fixes = sorted({f for v in s["advisories"] for f in v["fixed_in"]})
        results.append({"package": pk, "verdict": s["verdict"], "advisory_count": len(ids),
                        "known_exploited_count": sum(1 for v in s["advisories"] if v["known_exploited"]),
                        "fixed_versions_seen": fixes[:6],
                        "top": [{k: v[k] for k in ("id", "severity", "cves", "priority", "why", "fixed_in")}
                                for v in s["advisories"][:3]]})
    results.sort(key=lambda r: (-_PRIO_RANK[r["verdict"]], -r["advisory_count"]))
    counts = {k: sum(1 for r in results if r["verdict"] == k) for k in ("patch_now", "patch_soon", "monitor", "clean")}
    worst = results[0]["verdict"] if results else "clean"
    return {"feed": "dependency_risk", "overall": worst, "counts": counts, "packages_checked": len(results),
            "results": results, "complete": not truncated and not errs,
            "notes": ["only GitHub-reviewed advisories (GHSA); 'clean' = none for that exact version, not proof of safety",
                      "top lists the 3 most urgent advisories per package; use /v1/package-risk for all of them",
                      "complete=false when more than {} distinct advisories had to be fetched or some failed".format(
                          DEP_MAX_HYDRATE)],
            "attribution": VULN_ATTRIBUTION}


# ─────────────────────────────────────────────────────────────
# /v1/ask (3.25.0): one fixed-format question -> the right feed -> one compact answer with source,
# licence and freshness. Rules only (no language model). Grammar: "<topic> <args>", e.g. "fx USD JPY 100",
# "tvl aave", "chain Base", "cve CVE-2021-44228", "package npm lodash 4.17.20", "funding BTC",
# "fear-greed", "energy nl". Shortcuts: "USD/JPY", "USD to JPY", a bare CVE id.
# ─────────────────────────────────────────────────────────────
ASK_TOPICS = {
    "fx": "fx <FROM> <TO> [amount]", "tvl": "tvl <protocol slug>", "chain": "chain <name>",
    "cve": "cve <CVE id>", "package": "package <ecosystem> <name> <version>", "funding": "funding <coin>",
    "fear-greed": "fear-greed", "energy": "energy <nl or zone, e.g. DE-LU>",
    "weather": "weather <country, e.g. NL>", "price": "price <coin>",
}
_ASK_ALIASES = {"rate": "fx", "forex": "fx", "currency": "fx", "exchange": "fx", "protocol": "tvl", "defi": "tvl",
                "vuln": "cve", "pkg": "package", "fng": "fear-greed", "sentiment": "fear-greed",
                "electricity": "energy", "power": "energy",
                "warnings": "weather", "alerts": "weather", "crypto": "price", "momentum": "price"}
_ASK_FX_RE = re.compile(r"^([A-Za-z]{3})\s*(?:/|-| to | in |>)\s*([A-Za-z]{3})(?:\s+([0-9.]+))?$")


def _ask_usage() -> str:
    return "Use q=<topic> <args>. Topics: " + "; ".join(ASK_TOPICS.values())


def ask_parse(q: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """Question text -> {"topic", "path", "params"} or (None, reason). Pure rules, runs before any charge."""
    q = " ".join(q.strip().split())[:200]
    if not q:
        return None, _ask_usage()
    m = _ASK_FX_RE.match(q)
    if m:
        q = "fx {} {} {}".format(m.group(1), m.group(2), m.group(3) or "").strip()
    if _CVE_RE.match(q.upper()):
        q = "cve " + q
    parts = q.split(" ")
    topic = _ASK_ALIASES.get(parts[0].lower(), parts[0].lower())
    args = parts[1:]

    def via(path: str, query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, Any]], str]:
        params, err = FEEDS_BY_PATH[path]["validate"](query)
        if params is None:
            return None, "{} (format: {})".format(err, ASK_TOPICS[topic])
        return {"topic": topic, "path": path, "params": params}, ""

    if topic == "fx":
        if len(args) not in (2, 3):
            return None, "format: " + ASK_TOPICS["fx"]
        qd = {"from": [args[0]], "to": [args[1]]}
        if len(args) == 3:
            qd["amount"] = [args[2]]
        return via("/v1/fx", qd)
    if topic == "tvl":
        if len(args) != 1:
            return None, "format: " + ASK_TOPICS["tvl"]
        return via("/v1/defi", {"protocol": [args[0]]})
    if topic == "chain":
        if not args:
            return None, "format: " + ASK_TOPICS["chain"]
        return via("/v1/defi", {"chain": [" ".join(args)]})
    if topic == "cve":
        if len(args) != 1:
            return None, "format: " + ASK_TOPICS["cve"]
        return via("/v1/cve-risk", {"cve": [args[0]]})
    if topic == "package":
        if len(args) != 3:
            return None, "format: " + ASK_TOPICS["package"]
        return via("/v1/package-risk", {"ecosystem": [args[0]], "name": [args[1]], "version": [args[2]]})
    if topic == "funding":
        if len(args) != 1 or not re.match(r"^[A-Za-z0-9]{2,10}$", args[0]):
            return None, "format: " + ASK_TOPICS["funding"]
        coin = args[0].upper()
        if coin.endswith("USDT"):
            coin = coin[:-4]
        if coin not in MAJORS:
            return None, "funding covers: " + ", ".join(MAJORS)
        return {"topic": topic, "path": "/v1/funding", "params": {"coin": coin}}, ""
    if topic == "fear-greed":
        return {"topic": topic, "path": "/v1/fear-greed", "params": {}}, ""
    if topic == "energy":
        if not args or args[0].lower() in ("nl", "netherlands"):
            return {"topic": topic, "path": "/v1/nl-energy", "params": {}}, ""
        r, e = via("/v1/eu-energy", {"zone": [args[0]]})
        if r:
            r["topic"] = "energy_eu"
        return r, e
    if topic == "weather":
        if len(args) != 1:
            return None, "format: " + ASK_TOPICS["weather"]
        return via("/v1/eu-warnings", {"country": [args[0]]})
    if topic == "price":
        if len(args) != 1:
            return None, "format: " + ASK_TOPICS["price"]
        return via("/v1/signal", {"coin": [args[0]]})
    return None, "Unknown topic '{}'. {}".format(parts[0][:30], _ask_usage())


ASK_MISSES_PATH = os.path.join(DATA_DIR, "ask-misses.jsonl")
_ASK_MISSES: Dict[str, Dict[str, int]] = {}   # day -> {pattern: count}
_ASK_MISS_LOCK = threading.Lock()
ASK_MISS_MAX_PER_DAY = 500


def ask_miss_pattern(q: str, reason: str) -> str:
    """Short, non-personal label for a question /v1/ask could not answer: kind plus topic word only."""
    words = " ".join(str(q).split()).lower().split(" ")
    word = re.sub(r"[^a-z0-9\-]", "", words[0])[:20] or "empty"
    topic = _ASK_ALIASES.get(word, word)
    if reason.startswith("Unknown topic"):
        return "unknown_topic:" + word
    if reason.startswith("lookup:"):
        return "lookup_failed:" + topic
    if topic == "funding" and len(words) > 1:
        return "unsupported:funding:" + re.sub(r"[^a-z0-9]", "", words[1])[:10]
    if topic == "energy" and len(words) > 1:
        return "unsupported:energy:" + re.sub(r"[^a-z]", "", words[1])[:12]
    return "bad_format:" + topic


def record_ask_miss(q: str, reason: str) -> None:
    if not str(q).strip():
        return  # a bare /v1/ask hit is a crawler price check, not an unanswered question
    pat = ask_miss_pattern(q, reason)
    day = time.strftime("%Y-%m-%d", time.gmtime())
    with _ASK_MISS_LOCK:
        d = _ASK_MISSES.setdefault(day, {})
        if sum(d.values()) >= ASK_MISS_MAX_PER_DAY:
            return
        d[pat] = d.get(pat, 0) + 1
        for old in sorted(_ASK_MISSES)[:-30]:
            del _ASK_MISSES[old]
        try:
            with open(ASK_MISSES_PATH, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"day": day, "p": pat}, separators=(",", ":")) + "\n")
        except OSError:
            pass


def _load_ask_misses() -> None:
    try:
        with open(ASK_MISSES_PATH, encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                d = _ASK_MISSES.setdefault(str(r.get("day")), {})
                d[str(r.get("p"))] = d.get(str(r.get("p")), 0) + 1
        for old in sorted(_ASK_MISSES)[:-30]:
            del _ASK_MISSES[old]
    except OSError:
        pass


def ask_misses_summary(days: int = 7) -> Dict[str, Any]:
    with _ASK_MISS_LOCK:
        tot: Dict[str, int] = {}
        for day in sorted(_ASK_MISSES)[-days:]:
            for pat, n in _ASK_MISSES[day].items():
                tot[pat] = tot.get(pat, 0) + n
    return {"days": days, "top": dict(sorted(tot.items(), key=lambda kv: -kv[1])[:30]),
            "note": ("Questions /v1/ask (and the MCP ask tool) could not answer, as kind:topic patterns only. "
                     "unknown_topic = wanted a topic we lack; unsupported = a value we do not cover; "
                     "lookup_failed = the source had no answer. Input for the daily request triage.")}


def validate_ask_params(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    p, err = _only_params(query, ["q"])
    if p is None:
        return None, err + ". " + _ask_usage()
    route, err = ask_parse(p["q"])
    if route is None:
        record_ask_miss(p["q"], err)
        return None, err
    return {"q": " ".join(p["q"].split())[:200]}, ""


def _ask_fetch(route: Dict[str, Any]) -> Tuple[Dict, Dict]:
    feed = FEEDS_BY_PATH[route["path"]]
    params = route["params"]
    if params and feed.get("qbuilder"):  # same cache key as the paid feed, so both share one upstream call
        ckey = feed["key"] + ":" + hashlib.sha1(json.dumps(params, sort_keys=True).encode()).hexdigest()[:16]
        return _qcached(ckey, feed["ttl"], lambda: feed["qbuilder"](params))
    return _cached(feed["key"], feed["ttl"], feed["builder"])


def _ask_answer(topic: str, params: Dict[str, Any], d: Dict) -> Tuple[str, Dict[str, Any]]:
    if topic == "fx":
        line = "1 {} = {} {} (ECB {}); 7d {}%".format(d["from"], d["rate"], d["to"], d["date"], d.get("change_7d_pct"))
        if "converted" in d:
            line = "{} {} = {} {}; ".format(d["amount"], d["from"], d["converted"], d["to"]) + line
        return line, {k: d.get(k) for k in ("rate", "inverse", "change_1d_pct", "change_7d_pct", "change_30d_pct",
                                            "range_90d", "amount", "converted") if d.get(k) is not None}
    if topic == "tvl":
        p = d["protocol"]
        return ("{} TVL ${:,.0f}, rank {}, 1d {}%, 7d {}%".format(p["name"], p["tvl_usd"], p["rank_by_tvl"],
                                                                  p["change_1d_pct"], p["change_7d_pct"]),
                {"protocol": {k: p[k] for k in ("name", "slug", "category", "tvl_usd", "rank_by_tvl",
                                                 "change_1d_pct", "change_7d_pct")},
                 "top_chains": p["chains"][:5], "defi_market_regime": d.get("defi_market_regime")})
    if topic == "chain":
        c = d["chain"]
        top = d["top_protocols"][:5]
        return ("{}: {} protocols, ${:,.0f} TVL; top {}".format(c["name"], c["protocols_listed"],
                                                                c["sum_protocol_tvl_usd"], top[0]["name"] if top else "-"),
                {"chain": c, "top_protocols": top, "top_categories": d.get("top_categories", [])[:3]})
    if topic == "cve":
        return ("{}: priority {}, known exploited {}".format(d["cve"], d["priority"], "yes" if d["known_exploited"] else "no"),
                {"priority": d["priority"], "why": d["why"], "known_exploited": d["known_exploited"],
                 "epss": d.get("epss"), "kev_date_added": (d.get("kev") or {}).get("date_added")})
    if topic == "package":
        pk = d["package"]
        return ("{} {}@{}: {} ({} advisories)".format(pk["ecosystem"], pk["name"], pk["version"], d["verdict"],
                                                       d["advisory_count"]),
                {"verdict": d["verdict"], "advisory_count": d["advisory_count"],
                 "top": [{k: a.get(k) for k in ("id", "severity", "priority", "fixed_in", "known_exploited")}
                         for a in (d.get("advisories") or [])[:3]]})
    if topic == "funding":
        r = (d.get("rates") or {}).get(params["coin"] + "USDT")
        if not r:
            raise ValueError("No funding rate for {} right now".format(params["coin"]))
        return ("{} funding {}% per {}h ({}% a year), basis {} bps".format(
                    params["coin"], r["funding_rate_pct"], r["funding_interval_h"], r["annualized_pct"], r["basis_bps"]),
                {k: r[k] for k in ("funding_rate_pct", "funding_interval_h", "annualized_pct", "basis_bps",
                                   "next_funding_time")})
    if topic == "fear-greed":
        return ("Fear & Greed {} ({}), 1d change {}, 7d avg {}".format(d["value"], d["classification"],
                                                                     d.get("change_1d"), d.get("avg_7d")),
                {k: d.get(k) for k in ("value", "classification", "regime", "change_1d", "avg_7d")})
    if topic == "energy":
        now = d.get("now") or {}
        win = (d.get("cheapest_windows") or [None])[0]
        return ("NL power now EUR {}/kWh wholesale ({} vs today)".format(now.get("eur_kwh"), now.get("vs_today")),
                {"now": now, "cheapest_window": win, "today": d.get("today")})
    if topic == "energy_eu":
        z = d.get("zones") or {}
        k = sorted(z)[0]
        return ("{} power now EUR {}/kWh wholesale; cheapest zones now: {}".format(
                    k, z[k].get("now_eur_kwh"), ", ".join((d.get("europe_context") or {}).get("cheapest_now") or [])),
                {"zones": z, "europe_context": d.get("europe_context")})
    if topic == "weather":
        return ("{}: {} active warnings, highest {}".format(d["country"], d.get("active_warnings"), d.get("highest_level")),
                dict({k: d.get(k) for k in ("active_warnings", "highest_level", "events")}, top=(d.get("warnings") or [])[:3]))
    if topic == "price":
        (sym, a), = (d.get("assets") or {}).items()
        return ("{} ${} ; 24h {}%, 7d {}%".format(sym, a.get("usd"), a.get("change_24h_pct"), a.get("change_7d_pct")),
                {"symbol": sym, **{k: a.get(k) for k in ("usd", "change_24h_pct", "change_7d_pct", "pct_from_ath",
                                                         "range_position_24h", "volume_to_mcap")}})
    raise ValueError("no answer rule for " + topic)


def ask_price(params: Dict[str, str]) -> str:
    """Per-question price (person's rule 2026-12-04): /v1/ask never sells below its direct cost. When it answers
    from one of our paid feeds, that feed's price counts as cost, plus the facilitator fee with margin."""
    base = int(FEEDS_BY_PATH["/v1/ask"]["price"])
    route, _ = ask_parse(params.get("q", ""))
    if route is None:
        return str(base)
    under = FEEDS_BY_PATH[route["path"]]
    floor_usd = int(under["price"]) / 1e6 + feed_cost_floor(FEEDS_BY_PATH["/v1/ask"])
    return str(max(base, int(math.ceil(round(floor_usd * 1e6, 3)))))


def build_ask(params: Dict[str, str]) -> Dict:
    route, err = ask_parse(params["q"])
    if route is None:
        raise ValueError(err)
    try:
        data, meta = _ask_fetch(route)
        line, facts = _ask_answer(route["topic"], route["params"], data)
    except ValueError as exc:  # e.g. unknown currency or protocol: not charged, and logged as demand
        record_ask_miss(params["q"], "lookup: " + str(exc))
        raise
    feed = FEEDS_BY_PATH[route["path"]]
    prov = _provenance_block(feed["key"]) or {}
    q = urllib.parse.urlencode(route["params"]) if feed.get("qbuilder") and route["params"] else ""
    return {"feed": "ask", "question": params["q"], "answer": line, "facts": facts,
            "routed_to": {"feed": route["path"], "params": route["params"],
                          "full_data_url": _resource_url(feed) + ("?" + q if q else "")},
            "source": prov.get("sources") or data.get("source") or data.get("attribution"),
            "licence": prov.get("licence") or "check upstream terms before commercial redistribution",
            "attribution": prov.get("attribution") or data.get("attribution"),
            "freshness": {"data_age_sec": meta.get("age_sec"), "as_of": data.get("date") or data.get("updated_at")},
            "note": "Rule-based router, no language model. Data only, not advice."}


# 3.27.0: "answer for X" options on the energy and weather feeds (the change that grew /v1/defi buyers).
_ISO2_WARN = {"NL": "netherlands", "BE": "belgium", "DE": "germany", "FR": "france", "AT": "austria",
              "CH": "switzerland", "PL": "poland", "DK": "denmark", "ES": "spain", "IT": "italy",
              "GB": "united-kingdom", "UK": "united-kingdom", "SE": "sweden", "NO": "norway", "FI": "finland",
              "PT": "portugal", "CZ": "czechia"}


def _zones_for(code: str) -> List[str]:
    c = code.strip().upper()
    exact = [z for z in EU_ZONES if z.upper() == c]
    return exact or [z for z in EU_ZONES if z.upper().startswith(c)]


def validate_eu_energy_params(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    """Optional ?zone=DE-LU (bidding zone) or a country code such as DE, NO or SE (all its zones)."""
    if not query:
        return {}, ""
    if set(query) != {"zone"} or len(query["zone"]) != 1 or not query["zone"][0].strip():
        return None, "Optional: zone, e.g. NL, DE-LU, FR or NO2. Zones: " + ", ".join(EU_ZONES)
    z = query["zone"][0].strip()[:12]
    if not _zones_for(z):
        return None, "Unknown zone '{}'. Zones: {}".format(z, ", ".join(EU_ZONES))
    return {"zone": z.upper()}, ""


def zone_slots_ahead(unix: Optional[List[int]], prices: Optional[List[Any]], now_ts: int,
                     max_hours: int = 48) -> List[Dict[str, Any]]:
    """Day-ahead price per slot from the current slot on, EUR/kWh, in the {start, end, value} shape that evcc's
    custom tariff and Home Assistant templates read directly."""
    pts = sorted((int(t), float(p)) for t, p in zip(unix or [], prices or []) if p is not None)
    if not pts:
        return []
    step = (pts[1][0] - pts[0][0]) if len(pts) > 1 else 3600
    fmt = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))  # noqa: E731
    return [{"start": fmt(t), "end": fmt(t + step), "value": round(p / 1000, 5)}
            for t, p in pts if t + step > now_ts and t < now_ts + max_hours * 3600]


def build_eu_energy_query(params: Dict[str, str]) -> Dict:
    full, _ = _cached("eu_energy", 900, build_eu_energy)
    if not params:
        return full
    want = _zones_for(params["zone"])
    zones = {k: v for k, v in (full.get("zones") or {}).items() if k in want}
    if not zones:
        raise ValueError("No price data for {} right now".format(params["zone"]))
    now_ts = int(time.time())
    for z in zones:
        zones[z] = dict(zones[z], slots_ahead=zone_slots_ahead((_EU_ZONES.get(z) or {}).get("unix"),
                                                              (_EU_ZONES.get(z) or {}).get("price"), now_ts))
    return {"feed": "eu_energy", "query": params, "unit": full.get("unit"), "zones": zones,
            "europe_context": {"cheapest_now": full.get("cheapest_now"), "priciest_now": full.get("priciest_now"),
                               "spread_now_eur_kwh": full.get("spread_now_eur_kwh")},
            "attribution": full.get("attribution"), "note": full.get("note")}


def validate_eu_warnings_params(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    """Optional ?country=NL (ISO code) or a name such as germany."""
    if not query:
        return {}, ""
    if set(query) != {"country"} or len(query["country"]) != 1 or not query["country"][0].strip():
        return None, "Optional: country, e.g. NL, DE, FR or germany. Countries: " + ", ".join(WARN_COUNTRIES)
    c = query["country"][0].strip()
    name = _ISO2_WARN.get(c.upper(), c.lower().replace(" ", "-")[:20])
    if name not in WARN_COUNTRIES:
        return None, "Unknown country '{}'. Countries: {}".format(c[:20], ", ".join(WARN_COUNTRIES))
    return {"country": name}, ""


def build_eu_warnings_query(params: Dict[str, str]) -> Dict:
    full, _ = _cached("eu_warnings", 1800, build_eu_warnings)
    if not params:
        return full
    c = params["country"]
    if c not in (full.get("countries") or {}):
        raise ValueError("Warnings for {} unavailable right now".format(c))
    return {"feed": "eu_warnings", "query": params, "country": c, **full["countries"][c],
            "attribution": full.get("attribution"), "note": full.get("note")}


# 3.28.0: ?coin= on every per-coin crypto feed. Filters the cached full answer, so no extra upstream calls.
_COIN_RE = re.compile(r"^[A-Za-z0-9]{2,15}$")
_COIN_FIELDS = ("symbol", "asset", "coin", "base")


def _norm_coin(x: Any) -> str:
    u = str(x or "").upper()
    for suf in ("USDT", "-PERP", "USD", "PERP"):
        if u.endswith(suf) and len(u) > len(suf):
            return u[:-len(suf)]
    return u


def validate_coin_params(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    """Optional ?coin=BTC (ticker; BTCUSDT also accepted)."""
    if not query:
        return {}, ""
    if set(query) != {"coin"} or len(query["coin"]) != 1 or not _COIN_RE.match(query["coin"][0].strip()):
        return None, "Optional: coin, a ticker such as BTC, ETH or SOL"
    return {"coin": _norm_coin(query["coin"][0].strip())}, ""


def filter_by_coin(full: Dict[str, Any], coin: str) -> Dict[str, Any]:
    """Keep only the requested coin in symbol-keyed dicts and symbol-tagged lists; keep scalars as context."""
    out: Dict[str, Any] = {"query": {"coin": coin}}
    hit = False
    for k, v in full.items():
        if isinstance(v, dict) and v and all(isinstance(x, dict) for x in v.values()) \
                and all(_COIN_RE.match(str(kk).replace("-", "")) for kk in v):
            sub = {kk: vv for kk, vv in v.items() if _norm_coin(kk) == coin}
            if sub:
                out[k], hit = sub, True
            continue
        if isinstance(v, list) and v and all(isinstance(x, dict) for x in v) \
                and any(f in v[0] for f in _COIN_FIELDS):
            sub = [x for x in v if any(_norm_coin(x.get(f)) == coin for f in _COIN_FIELDS if f in x)]
            if sub:
                out[k], hit = sub, True
            continue
        out[k] = v
    if not hit:
        raise ValueError("No data for {} in this feed right now".format(coin))
    return out


# ─────────────────────────────────────────────────────────────
# HOME READINGS (3.32.0, beta): opt-in homes (Home Assistant add-on) send signed, coarse 15-minute readings
# (solar W per kWp, grid voltage, outside temperature) per bidding zone. No location below zone level, no
# identity: a contributor is only an Ed25519 public key; we store a short hash of it. Sold as an aggregate.
# ─────────────────────────────────────────────────────────────
HOME_READINGS_PATH = os.path.join(DATA_DIR, "home-readings.jsonl")
HOME_ZONES = {"NL": (52.2, 5.5), "BE": (50.6, 4.6), "DE-LU": (51.2, 10.4), "FR": (46.6, 2.4), "AT": (47.6, 14.1),
              "DK1": (56.2, 9.0), "DK2": (55.6, 12.0)}  # zone -> centroid for the daylight check
HOME_LIMITS = {"solar_w_per_kwp": (0.0, 1100.0), "voltage_v": (190.0, 260.0), "temp_c": (-30.0, 45.0)}
HOME_BUCKET = 900
HOME_MAX_PER_IP_DAY = int(os.getenv("HOME_MAX_PER_IP_DAY", "400"))   # ~4 homes behind one IP
HOME_MAX_PER_DAY = int(os.getenv("HOME_MAX_PER_DAY", "50000"))
_HOME_LOCK = threading.Lock()
_HOME: Dict[str, Dict[int, Dict[str, Dict[str, float]]]] = {}   # zone -> bucket -> pk-hash -> readings
_HOME_IP: Dict[str, int] = {}
_HOME_DAY = {"day": "", "n": 0}


def sun_elevation_deg(lat: float, lon: float, ts: float) -> float:
    """Approximate solar elevation (NOAA-style, +-1 degree), enough to catch solar output reported at night."""
    d = ts / 86400.0 - 10957.5  # days since J2000
    g = math.radians((357.529 + 0.98560028 * d) % 360)
    q = (280.459 + 0.98564736 * d) % 360
    lam = math.radians(q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.00000036 * d)
    dec = math.asin(math.sin(eps) * math.sin(lam))
    ra = math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
    gmst = (18.697374558 + 24.06570982441908 * d) % 24
    ha = math.radians(gmst * 15 + lon) - ra
    la = math.radians(lat)
    return math.degrees(math.asin(math.sin(la) * math.sin(dec) + math.cos(la) * math.cos(dec) * math.cos(ha)))


def home_signed_bytes(zone: str, bucket: int, readings: Dict[str, float]) -> bytes:
    return json.dumps({"v": 1, "zone": zone, "bucket": bucket, "readings": readings},
                      sort_keys=True, separators=(",", ":")).encode()


def validate_contribution(body: Any, now: Optional[float] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """Checks: shape, zone, bucket within the last hour, value ranges, no solar output in the dark, signature."""
    now = time.time() if now is None else now
    if not isinstance(body, dict):
        return None, "Body must be a JSON object"
    zone = str(body.get("zone") or "").upper()
    if zone not in HOME_ZONES:
        return None, "zone must be one of " + ", ".join(HOME_ZONES)
    try:
        bucket = int(body.get("bucket"))
    except (TypeError, ValueError):
        return None, "bucket must be a unix time on a 15-minute boundary"
    if bucket % HOME_BUCKET or not (now - 3600 <= bucket <= now + 60):
        return None, "bucket must be a 15-minute boundary within the last hour"
    raw = body.get("readings")
    if not isinstance(raw, dict) or not raw:
        return None, "readings must be an object with solar_w_per_kwp, voltage_v and/or temp_c"
    readings: Dict[str, float] = {}
    for k, v in raw.items():
        if k not in HOME_LIMITS:
            return None, "Unknown reading '{}'".format(str(k)[:30])
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return None, "{} must be a number".format(k)
        lo, hi = HOME_LIMITS[k]
        if not (lo <= fv <= hi) or fv != fv:
            return None, "{} outside plausible range {}..{}".format(k, lo, hi)
        readings[k] = round(fv, 1)
    lat, lon = HOME_ZONES[zone]
    if readings.get("solar_w_per_kwp", 0) > 25 and sun_elevation_deg(lat, lon, bucket + HOME_BUCKET / 2) < -1:
        return None, "Solar output reported while the sun is down in this zone"
    try:
        pub = bytes.fromhex(str(body.get("pubkey") or ""))
        sig = base64.b64decode(str(body.get("sig") or ""), validate=True)
    except ValueError:
        return None, "pubkey must be hex, sig base64"
    if len(pub) != 32 or len(sig) != 64 or not ed25519_verify(pub, home_signed_bytes(zone, bucket, readings), sig):
        return None, "Bad Ed25519 signature over {v,zone,bucket,readings} (sorted keys, no spaces)"
    return {"zone": zone, "bucket": bucket, "readings": readings,
            "pk": hashlib.sha256(pub).hexdigest()[:16]}, ""


def store_contribution(rec: Dict[str, Any], ip: str) -> Tuple[int, str]:
    today = time.strftime("%Y-%m-%d", time.gmtime())
    with _HOME_LOCK:
        if _HOME_DAY["day"] != today:
            _HOME_DAY.update(day=today, n=0)
            _HOME_IP.clear()
        iph = hashlib.sha256(ip.encode()).hexdigest()[:12]
        if _HOME_DAY["n"] >= HOME_MAX_PER_DAY or _HOME_IP.get(iph, 0) >= HOME_MAX_PER_IP_DAY:
            return 429, "Daily limit reached"
        slot = _HOME.setdefault(rec["zone"], {}).setdefault(rec["bucket"], {})
        if rec["pk"] in slot:
            return 409, "Already received for this bucket"
        slot[rec["pk"]] = rec["readings"]
        _HOME_DAY["n"] += 1
        _HOME_IP[iph] = _HOME_IP.get(iph, 0) + 1
        cutoff = time.time() - 49 * 3600
        for z in _HOME.values():
            for b in [b for b in z if b < cutoff]:
                del z[b]
        try:
            with open(HOME_READINGS_PATH, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
        except OSError:
            pass
    return 202, ""


# ── 3.38.0 GIVE-TO-GET: a home that shares readings gets the energy feeds it needs for free. A node proves it is
# the same key that contributes by signing "adt-node:v1:<ts>:<path?query>" with its Ed25519 key. Active = at least
# GIVE_MIN_READINGS accepted readings in the last 24 h. Free answers are cached data (no upstream cost, no
# facilitator fee), capped per node per day.
GIVE_FEEDS = {"/v1/eu-energy", "/v1/nl-energy", "/v1/nl-energy-cost", "/v1/home-solar"}
GIVE_MIN_READINGS = int(os.getenv("GIVE_MIN_READINGS", "24"))
GIVE_PER_NODE_DAY = int(os.getenv("GIVE_PER_NODE_DAY", "96"))
_GIVE_USED: Dict[str, Any] = {"day": "", "n": {}}
_GIVE_SEEN: Dict[str, float] = {}   # pk:ts -> time, replay guard


def node_reading_count(pk: str, now: Optional[float] = None) -> int:
    cutoff = (time.time() if now is None else now) - 86400
    with _HOME_LOCK:
        return sum(1 for z in _HOME.values() for b, rows in z.items() if b >= cutoff and pk in rows)


def node_signed_bytes(ts: int, target: str) -> bytes:
    return "adt-node:v1:{}:{}".format(int(ts), target).encode()


def node_check(pub_hex: str, ts_s: str, sig_b64: str, target: str, now: Optional[float] = None) -> Tuple[str, str]:
    """(pk_hash, "") when the request is a valid signed call from an active contributing node, else ("", reason)."""
    now = time.time() if now is None else now
    try:
        pub = bytes.fromhex(pub_hex)
        sig = base64.b64decode(sig_b64, validate=True)
        ts = int(ts_s)
    except ValueError:
        return "", "X-Node-Pub hex, X-Node-Ts unix seconds, X-Node-Sig base64"
    if abs(now - ts) > 120:
        return "", "X-Node-Ts must be within 2 minutes of now"
    if len(pub) != 32 or len(sig) != 64 or not ed25519_verify(pub, node_signed_bytes(ts, target), sig):
        return "", "Bad node signature over adt-node:v1:<ts>:<path?query>"
    pk = hashlib.sha256(pub).hexdigest()[:16]
    with _HOME_LOCK:
        key = "{}:{}:{}".format(pk, ts, target)
        if key in _GIVE_SEEN:
            return "", "Replayed node signature"
        for k in [k for k, t in _GIVE_SEEN.items() if t < now - 300]:
            del _GIVE_SEEN[k]
        _GIVE_SEEN[key] = now
    n = node_reading_count(pk, now)
    if n < GIVE_MIN_READINGS:
        return "", "Node has {} accepted readings in 24 h; free access starts at {} (turn on share_readings)".format(
            n, GIVE_MIN_READINGS)
    return pk, ""


def node_take(pk: str) -> Tuple[bool, int]:
    today = time.strftime("%Y-%m-%d", time.gmtime())
    with _HOME_LOCK:
        if _GIVE_USED["day"] != today:
            _GIVE_USED.update(day=today, n={})
        used = _GIVE_USED["n"].get(pk, 0)
        if used >= GIVE_PER_NODE_DAY:
            return False, 0
        _GIVE_USED["n"][pk] = used + 1
        return True, GIVE_PER_NODE_DAY - used - 1


def node_status(pk: str) -> Dict[str, Any]:
    n = node_reading_count(pk)
    today = time.strftime("%Y-%m-%d", time.gmtime())
    used = _GIVE_USED["n"].get(pk, 0) if _GIVE_USED["day"] == today else 0
    return {"node": pk, "accepted_readings_24h": n, "free_access": n >= GIVE_MIN_READINGS,
            "needs": GIVE_MIN_READINGS, "free_feeds": sorted(GIVE_FEEDS), "free_left_today": GIVE_PER_NODE_DAY - used}


def load_home_readings() -> None:
    cutoff = time.time() - 49 * 3600
    try:
        with open(HOME_READINGS_PATH, encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("bucket", 0) >= cutoff:
                    _HOME.setdefault(r["zone"], {}).setdefault(r["bucket"], {})[r["pk"]] = r["readings"]
    except OSError:
        pass


def home_readings_summary(now: Optional[float] = None) -> Dict[str, Any]:
    """3.42.1: count-only view of the home network for /v1/stats (no keys, no values), so the park rule
    (<5 outside homes) can be checked without a payment."""
    now = now or time.time()
    out: Dict[str, Any] = {}
    with _HOME_LOCK:
        for zone, buckets in _HOME.items():
            recent = {b: v for b, v in buckets.items() if b >= now - 86400}
            if not recent:
                continue
            out[zone] = {"readings_24h": sum(len(v) for v in recent.values()),
                         "homes_24h": len({pk for v in recent.values() for pk in v}),
                         "last_bucket_utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(max(recent)))}
    return out


def _robust_median(vals: List[float]) -> Tuple[Optional[float], int]:
    """Median after dropping values more than 3 MADs from the median (when 3+ homes): one spoofer can't move it."""
    if not vals:
        return None, 0
    m = statistics.median(vals)
    if len(vals) >= 3:
        mad = statistics.median([abs(v - m) for v in vals]) or 1e-9
        vals = [v for v in vals if abs(v - m) <= 3 * 1.4826 * mad] or vals
        m = statistics.median(vals)
    return round(m, 1), len(vals)


HOME_EC_COUNTRY = {"NL": "nl", "BE": "be", "DE-LU": "de", "FR": "fr", "AT": "at", "DK1": "dk", "DK2": "dk"}
_EC_FAIL: Dict[str, float] = {}
EC_PUBLIC_POWER = os.getenv("ENERGY_CHARTS_POWER_API", "https://api.energy-charts.info/public_power")


def parse_ec_solar(raw: Dict[str, Any]) -> Dict[int, float]:
    """Energy-Charts public_power -> {unix: national solar MW}. Shape: unix_seconds + production_types[{name,data}]."""
    ts = raw.get("unix_seconds") or []
    for pt in raw.get("production_types") or []:
        if str(pt.get("name", "")).lower() == "solar":
            return {int(t): float(v) for t, v in zip(ts, pt.get("data") or []) if v is not None}
    return {}


def _grid_solar(zone: str) -> Dict[int, float]:
    """National solar for the zone's country, cached 1 h (Energy-Charts rate-limits hard). Empty on failure."""
    c = HOME_EC_COUNTRY.get(zone)
    if not c or time.time() - _EC_FAIL.get(c, 0) < 600:  # back off 10 min after a failure: never slow a paid answer
        return {}
    try:
        data, _ = _cached("ec_solar_" + c, 3600, lambda: {"s": {str(k): v for k, v in parse_ec_solar(
            _http_get_json(EC_PUBLIC_POWER + "?country=" + c, timeout=8)).items()}})
        return {int(k): v for k, v in (data.get("s") or {}).items()}
    except Exception:  # noqa: BLE001 - the cross-check is best effort; the feed still answers without it
        _EC_FAIL[c] = time.time()
        return {}


def grid_dark_buckets(grid: Dict[int, float], buckets: List[int]) -> Dict[int, Optional[float]]:
    """Per 15-minute bucket: national solar as a share of the day's peak (None = no grid data)."""
    if not grid:
        return {b: None for b in buckets}
    out: Dict[int, Optional[float]] = {}
    for b in buckets:
        day = [v for t, v in grid.items() if abs(t - b) <= 12 * 3600]
        near = [v for t, v in grid.items() if b - 900 <= t <= b + 900]
        peak = max(day) if day else 0
        out[b] = round(sum(near) / len(near) / peak, 3) if near and peak > 0 else None
    return out


def home_zone_answer(zone: str, now: Optional[float] = None, grid: Optional[Dict[int, float]] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    with _HOME_LOCK:
        buckets = {b: dict(v) for b, v in (_HOME.get(zone) or {}).items() if b >= now - 24 * 3600}
    rows = []
    homes = set()
    grid = _grid_solar(zone) if grid is None else grid
    share = grid_dark_buckets(grid, sorted(buckets))
    dropped = 0
    for b in sorted(buckets):
        homes.update(buckets[b])
        row: Dict[str, Any] = {"start_utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(b)), "homes": len(buckets[b])}
        for k in HOME_LIMITS:
            vals = [r[k] for r in buckets[b].values() if k in r]
            if k == "solar_w_per_kwp" and share.get(b) is not None:
                row["grid_solar_share_of_peak"] = share[b]
                if share[b] < 0.01:  # the country's solar is ~zero: a home claiming real output is not believable
                    keep = [v for v in vals if v <= 50]
                    dropped += len(vals) - len(keep)
                    vals = keep
            m, n = _robust_median(vals)
            if m is not None:
                row[k] = m
        rows.append(row)
    return {"zone": zone, "homes_24h": len(homes), "buckets": rows, "latest": rows[-1] if rows else None,
            "grid_check": {"source": "Energy-Charts public_power (national solar)", "available": bool(grid),
                           "readings_dropped_vs_grid": dropped}}


# ── 3.39.0 AGENT DISCOVERABILITY CHECKLIST (4-week test, person 2026-12-07; park on day 28 = 2027-01-04 if <100 outside
# visitors or 0 sales). Static, verified answer for builders of paid APIs/x402 endpoints. Items 1-3 free at
# GET /discoverability. No result claims: each item says what to do, why, and how to check it.
CHECKLIST_VERIFIED = "2026-12-07"
CHECKLIST_SOURCES = {
    "llms.txt spec v2.1": "https://llmstxt.org/",
    "CDP: get discovered (Bazaar)": "https://docs.cdp.coinbase.com/x402/seller/get-discovered",
    "x402 bazaar extension": "https://docs.x402.org/extensions/bazaar",
    "A2A agent cards": "https://specification.website/spec/agent-readiness/a2a-agent-cards",
    "Official MCP registry": "https://registry.modelcontextprotocol.io/",
}


def _chk(n, title, do, why, check, example=""):
    return {"n": n, "title": title, "do": do, "why": why, "check": check, "live_example": example}


def discoverability_items() -> List[Dict[str, Any]]:
    b = PUBLIC_BASE_URL or "https://strawberryking.synology.me"
    return [
        _chk(1, "llms.txt at the site root",
             "Serve /llms.txt: an H1 with the service name (the only required part), a one-paragraph blockquote summary, "
             "then H2 sections that are lists of [name](url): notes links (one per endpoint, with price). Put the call "
             "flow (discover, price, pay, errors) near the top.",
             "Models and agent frameworks read it first; a fixed shape lets them pick an endpoint without guessing.",
             "curl -s <base>/llms.txt | head -20: H1 first, blockquote second, every link absolute.",
             b + "/llms.txt"),
        _chk(2, "OpenAPI with prices and examples",
             "Publish /openapi.json (3.1). Per paid route: price, network, asset, query parameters with an example and an "
             "example response. Mark free routes with \"security\": [] .",
             "Directories import routes from it; x402scan skipped our free /requests route until it had security: [].",
             "Validate the file; every paid route has an example response; free routes have security: [].",
             b + "/openapi.json"),
        _chk(3, "A 402 that sells",
             "Answer an unpaid call with HTTP 402 whose body carries the price, a sample answer, the charging policy "
             "(charged only when the answer is delivered) and a free feedback/request endpoint. Validate inputs first "
             "and refuse bad input in the 402 with a reason, before any payment.",
             "The 402 is the only page a scanning agent reads; a sample and a clear refund-free policy turn a probe into a call.",
             "curl -si <base>/<route> without payment: 402, sample in the body, bad input gives a reason.",
             b + "/v1/eu-energy?zone=NL"),
        _chk(4, "Coinbase Bazaar / Agentic.Market",
             "Use the CDP facilitator and declare extensions.bazaar on every route (input: method + queryParams; output: "
             "example and schema). Python SDKs: discovery is opt-in. Keep each description at most 500 characters and "
             "purely descriptive: metadata that reads like instructions to an agent is rejected.",
             "Indexing only happens after a settled paid call through the CDP facilitator (up to about 15 minutes). "
             "Ranking/curation is separate: it needs about 99% 30-day availability and is recomputed every few hours.",
             "The 402 has a valid extensions.bazaar block; after your own first paid call, search the Bazaar for your route. "
             "Learned on our own service (7 Dec 2026): the Bazaar keeps the description, tags and serviceName from the "
             "LAST settled call, so after rewriting metadata make one paid call per route or the old text stays "
             "searchable. Top search hits use a short route-specific serviceName (max 32 chars, e.g. 'Crypto Funding "
             "Rate', not your brand) and tags in the buyer's own words ('funding rate', 'crypto funding rate').",
             ""),
        _chk(5, "Official MCP registry, published by CI",
             "Run a small free MCP endpoint (Streamable HTTP) and list it in the official registry under a GitHub "
             "namespace (io.github.<user>/<name>, remote type streamable-http). Publish from a GitHub Action with OIDC on "
             "every version bump of server.json, so no laptop or key is needed.",
             "MCP clients and several directories read the registry; some (for example PulseMCP) say they import it, and "
             "Smithery closed to new submissions in 2026, so hand submissions are often not possible.",
             "GET https://registry.modelcontextprotocol.io/v0/servers?search=<name>&version=latest shows your version.",
             "https://registry.modelcontextprotocol.io/v0/servers?search=paid-data-feeds"),
        _chk(6, "MCP tools that answer, not only advertise",
             "Give MCP tools descriptions in a fixed shape (What / When / Input / Output) and add one tool that returns the "
             "real answer of any route with a small free quota per client, then credit or the x402 URL.",
             "Teaser-only tools get tested once and dropped; a real answer inside the client is what gets reused.",
             "tools/list shows the description shape; one tools/call returns real data.",
             b + "/mcp"),
        _chk(7, "Free x402 directories (no cut, no account)",
             "Register on directories that are free and take no fee: x402scan (URL-only form at x402scan.com/resources/register), "
             "x402-list (crawls; ownership token at /.well-known/x402list.txt for updates), agent402.tools (POST your origin "
             "to its register API). Skip directories that take a cut or need a wallet on another chain.",
             "Each is a separate crawler and audience; registering once per release costs nothing.",
             "Search each directory for your origin after registering; re-register only on a new version.",
             "https://www.x402scan.com/resources/register"),
        _chk(8, "A2A agent card",
             "Serve /.well-known/agent-card.json (application/json) with name, description, version, supportedInterfaces "
             "(url, protocolBinding, protocolVersion), capabilities, input/output modes and one skill per route "
             "(id, name, description, tags).",
             "Agent-to-agent frameworks look for the card at that fixed path.",
             "curl -s <base>/.well-known/agent-card.json | jq '.skills | length' equals your route count.",
             b + "/.well-known/agent-card.json"),
        _chk(9, "One-file skill for developers",
             "Serve /skill.md: front matter (name, one-line description of when to use it) plus the shortest working "
             "call: free trial, pay per call, prepaid token.",
             "A developer wires you into their agent once; after that the agent calls you without searching again.",
             "A fresh agent given only the skill.md URL completes one call.",
             b + "/skill.md"),
        _chk(10, "Reasons to come back in every answer",
             "Return refresh_after_sec (when the data changes), 2-3 related paid routes, a schema_version, a free trial "
             "header, prepaid credit and alerts that are polled for free and charged only when they fire.",
             "Most x402 buyers try once; a returning buyer needs a reason and a cheaper path for daily use.",
             "Every paid answer contains refresh_after_sec and related.",
             ""),
        _chk(11, "Trust signals",
             "Settle only after the answer is built (upstream failure or slow answer = not settled), sign every paid "
             "answer with a public key and state that policy in the 402, llms.txt and landing page.",
             "An agent that is never charged for a failure has no reason to avoid you.",
             "Force an upstream error: you get 502 and no settlement.",
             b + "/v1/signing-key"),
        _chk(12, "Measure, then cut",
             "Keep a stats endpoint without IPs (quotes vs paid per route, crawler vs likely buyer), watch competing "
             "listings weekly before building a new route, and park any route with no outside sale after 4 weeks.",
             "Most traffic on a new x402 service is crawlers and uptime bots; per-route conversion shows what is real.",
             "Your stats separate directory tests and crawlers from buyers.",
             b + "/v1/stats"),
    ]


CHECKLIST_PROOF = {   # our own before/after numbers; appended as re-measured (tools/search_rank.py, /v1/stats)
    "method": "42 fixed buyer questions against Coinbase Bazaar search (top 20); outside sales and paying wallets from /v1/stats",
    "runs": [{"date": "2026-12-07", "stage": "before applying items 4 and 7 fully",
              "bazaar_found_top20": 12, "bazaar_top3": 6, "bazaar_top1": 3, "routes_indexed": 31, "routes_offered": 37,
              "outside_sales_total": 37, "outside_paying_wallets": 8, "repeat_wallets": 1},
             {"date": "2026-12-08", "stage": "23 min after fresh metadata + one own settled call per route",
              "bazaar_found_top20": 27, "bazaar_top3": 22, "bazaar_top1": 16},
             {"date": "2026-12-09", "stage": "next day, same 42 questions",
              "bazaar_found_top20": 25, "bazaar_top3": 22, "bazaar_top1": 17,
              "outside_sales_total": 39, "outside_paying_wallets": 9, "repeat_wallets": 2}],
    "learning": "Keep the PAYMENT-REQUIRED header under ~2.8 KB behind a 4 KB proxy, but never drop the Bazaar "
                "extension from it: validators read it there (we lost 27 of 37 route checks for a day).",
}


def build_discoverability() -> Dict:
    return {"title": "Agent discoverability checklist for paid APIs and x402 endpoints",
            "verified_on": CHECKLIST_VERIFIED, "sources": CHECKLIST_SOURCES, "our_numbers": CHECKLIST_PROOF,
            "items": discoverability_items(),
            "note": "Steps we run on our own live service; no traffic or revenue is promised. Re-verified on each release."}


def discoverability_teaser() -> Dict:
    return {"free_items": discoverability_items()[:3], "total_items": len(discoverability_items()),
            "verified_on": CHECKLIST_VERIFIED,
            "full_checklist": (PUBLIC_BASE_URL or "") + "/v1/discoverability-checklist",
            "price_usd": 2.0, "how_to_pay": "GET the full checklist; HTTP 402 returns x402 requirements (USDC on Base)."}


def build_home_solar() -> Dict:
    zones = {z: home_zone_answer(z) for z in HOME_ZONES}
    zones = {z: v for z, v in zones.items() if v["buckets"]}
    if not zones:
        raise RuntimeError("No home readings yet (beta); not charged")
    return {"feed": "home_solar", "beta": True, "zones": zones, **_HOME_META}


def validate_home_zone(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    if not query:
        return {}, ""
    z = (query.get("zone") or [""])[0].strip().upper()
    if set(query) != {"zone"} or z not in HOME_ZONES:
        return None, "Optional: zone, one of " + ", ".join(HOME_ZONES)
    return {"zone": z}, ""


def build_home_solar_query(params: Dict[str, str]) -> Dict:
    if not params:
        return build_home_solar()
    a = home_zone_answer(params["zone"])
    if not a["buckets"]:
        raise ValueError("No home readings for {} in the last 24 h yet (beta)".format(params["zone"]))
    return {"feed": "home_solar", "beta": True, "query": params, "zones": {params["zone"]: a}, **_HOME_META}


_HOME_META = {
    "unit": {"solar_w_per_kwp": "W per kWp installed (median)", "voltage_v": "V (median)", "temp_c": "degC (median)"},
    "method": ("Opt-in homes send one signed reading per 15 minutes. Per bucket: median after a 3-MAD outlier cut "
               "(3+ homes). Rejected at intake: bad signature, out-of-range values, solar output while the sun is down, "
               "rate limits. Solar readings above 50 W/kWp are dropped when national solar (Energy-Charts) is under 1% "
               "of the day's peak. Zone level only, no home location or identity."),
    "licence": "Contributed under CC BY 4.0 (Agent Data Desk home panel)",
    "note": "BETA: few homes yet; check `homes` per bucket before relying on it.",
}


# ─────────────────────────────────────────────────────────────
# EDGE LEDGER AS-OF (3.34.0): pay_tick runs edge-ledger/ledger.py daily into ./edge-ledger/ (signed, hash-chained
# snapshots of public sources + pre-registered NL price forecasts). Sold: "what did source X say at time T".
# ─────────────────────────────────────────────────────────────
LEDGER_DIR = os.getenv("EDGE_LEDGER_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "edge-ledger"))
LEDGER_SOURCES = {"ecb-fx": "ECB euro reference rates (XML)", "cisa-kev": "CISA Known Exploited Vulnerabilities (JSON)",
                  "energy-charts-nl-price": "NL day-ahead prices, Energy-Charts (JSON)",
                  "nl-price-forecast": "Our signed baseline NL price forecast, made before the market published"}
LEDGER_BODY_MAX = 64 * 1024


def _ledger_entries() -> List[Dict[str, Any]]:
    try:
        with open(os.path.join(LEDGER_DIR, "chain.jsonl"), encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except OSError:
        return []


def _ledger_pub() -> str:
    try:
        with open(os.path.join(LEDGER_DIR, "PUBKEY.txt"), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _parse_at(s: str) -> Optional[float]:
    s = s.strip().replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%MZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return float(calendar.timegm(time.strptime(s, fmt)))
        except ValueError:
            continue
    return None


def validate_as_of_params(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    need = "source (one of {}, feedtape) and at (UTC time, e.g. 2026-12-08T12:00Z)".format(", ".join(LEDGER_SOURCES))
    if set(query) != {"source", "at"} or len(query["source"]) != 1 or len(query["at"]) != 1:
        return None, "Required: " + need
    src = query["source"][0].strip().lower()
    at = _parse_at(query["at"][0])
    if (src not in LEDGER_SOURCES and src != "feedtape") or at is None or at > time.time() + 60:
        return None, "Required: " + need + "; at may not be in the future"
    return {"source": src, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))}, ""


def _entry_ts(e: Dict[str, Any]) -> float:
    return _parse_at(str(e.get("t", ""))) or 0.0


def build_as_of(params: Dict[str, str]) -> Dict:
    at = _parse_at(params["at"]) or 0.0
    src = params["source"]
    if src == "feedtape":
        day = time.strftime("%Y-%m-%d", time.gmtime(at))
        days = [d for d in feedtape_days() if d <= day]
        if not days:
            raise ValueError("No feed tape at or before {} (tape starts {}; not charged)".format(
                params["at"], (feedtape_days() or ["after the 3.56.0 install"])[0]))
        with gzip.open(feedtape_path(days[-1]), "rt", encoding="utf-8") as fh:
            tape = json.load(fh)
        if _parse_at(tape.get("taken_utc", "")) and _parse_at(tape["taken_utc"]) > at:
            if len(days) < 2:
                raise ValueError("The first tape was taken after {} (not charged)".format(params["at"]))
            with gzip.open(feedtape_path(days[-2]), "rt", encoding="utf-8") as fh:
                tape = json.load(fh)
        return {"feed": "as_of", "query": params, "source": "feedtape", "recorded_utc": tape.get("taken_utc"),
                "tape": tape, "note": "Daily point-in-time copy of every decision feed's full answer (regime, "
                                      "signal, funding, crowding, depth, fear-greed, stablecoins, DeFi, event risk, "
                                      "park=usd), as served then."}
    es = _ledger_entries()
    if src == "nl-price-forecast":
        hits = [e for e in es if e.get("type") == "forecast" and _entry_ts(e) <= at]
    else:
        hits = [e for e in es if e.get("type") == "snapshot" and e.get("source") == src and _entry_ts(e) <= at]
    if not hits:
        raise ValueError("No ledger record for {} at or before {} (not charged)".format(src, params["at"]))
    e = hits[-1]
    out: Dict[str, Any] = {"feed": "as_of", "query": params, "record": e, "recorded_utc": e.get("t"),
                           "age_at_query_sec": int(at - _entry_ts(e))}
    if src == "nl-price-forecast":
        sc = [s for s in es if s.get("type") == "score" and s.get("forecast_h") == e.get("h")]
        out["score"] = sc[-1] if sc else None
    else:
        try:
            with gzip.open(os.path.join(LEDGER_DIR, "blobs", e["sha256"] + ".gz"), "rb") as fh:
                body = fh.read(LEDGER_BODY_MAX + 1)
            if len(body) <= LEDGER_BODY_MAX:
                out["body"] = body.decode("utf-8", "replace")
            else:
                out["body_omitted"] = "Body larger than 64 KB; the record's sha256 identifies the archived bytes."
        except (OSError, KeyError):
            out["body_omitted"] = "Archived body not on this server; the record's sha256 identifies it."
    out["verify"] = {"public_key_hex": _ledger_pub(), "how": "sha256(canonical JSON of the record without h and sig) == h; "
                     "Ed25519-verify sig over h (ASCII hex) with the public key; prev links to the previous record. "
                     "Free check of the whole chain: GET /ledger/verify",
                     "licence": e.get("licence")}
    return out


_LEDGER_VERIFY_CACHE: Dict[str, Any] = {"at": 0.0, "res": None}


def ledger_verify() -> Dict[str, Any]:
    if _LEDGER_VERIFY_CACHE["res"] and time.time() - _LEDGER_VERIFY_CACHE["at"] < 600:
        return _LEDGER_VERIFY_CACHE["res"]
    es = _ledger_entries()
    pub_hex = _ledger_pub()
    bad: List[int] = []
    prev = "0" * 64
    try:
        pub = bytes.fromhex(pub_hex)
    except ValueError:
        pub = b""
    for i, e in enumerate(es):
        body = {k: v for k, v in e.items() if k not in ("h", "sig")}
        ok = (e.get("prev") == prev and e.get("n") == i
              and hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest() == e.get("h")
              and len(pub) == 32 and ed25519_verify(pub, str(e.get("h")).encode(), bytes.fromhex(str(e.get("sig", "")))))
        if not ok:
            bad.append(i)
        prev = e.get("h", "")
    counts: Dict[str, int] = {}
    for e in es:
        k = e.get("source") or e.get("type", "?")
        counts[k] = counts.get(k, 0) + 1
    res = {"chain_ok": bool(es) and not bad, "entries": len(es), "bad_entries": bad[:20], "head": prev if es else None,
           "first_utc": es[0].get("t") if es else None, "last_utc": es[-1].get("t") if es else None,
           "by_source": counts, "public_key_hex": pub_hex, "checked_at": int(time.time()),
           "paid_lookup": "/v1/as-of?source=<{}>&at=<UTC time>".format("|".join(LEDGER_SOURCES))}
    _LEDGER_VERIFY_CACHE.update(at=time.time(), res=res)
    return res


# ─────────────────────────────────────────────────────────────
# 3.67.0 ETH LIQUID STAKING COMPARE (/v1/eth-staking): stETH/wstETH (Lido), weETH (ether.fi), wBETH (Binance).
# Addresses: wstETH, Lido WithdrawalQueueERC721 and the Curve stETH/ETH pool from lidofinance/docs
# docs/deployed-contracts/index.md; weETH from the Aave address book table above; wBETH (BNB Chain) from
# VenusProtocol/venus-protocol deployments/bscmainnet_addresses.json; Binance-Peg ETH from the Aave BNB table.
# Fair value = the token's own exchange rate (stEthPerToken / getRate / exchangeRate); staking APR = growth of that
# rate between snapshots (DATA_DIR/lst-rates.json, every 6 h and on each query). Market price: Curve get_dy for
# stETH, Uniswap v3 (verified factories) for weETH and wBETH. Selectors (keccak): stEthPerToken 035faf82,
# unfinalizedStETH d0fb84e8, get_dy(int128,int128,uint256) 5e0d443f, getRate 679aefce, exchangeRate 3ba0b9a9.
# ─────────────────────────────────────────────────────────────
LST_SEL = {"stEthPerToken": "035faf82", "unfinalizedStETH": "d0fb84e8", "get_dy": "5e0d443f", "getRate": "679aefce",
           "exchangeRate": "3ba0b9a9"}
LIDO_WSTETH = "0x7f39C581F595B53c5cb19bD0b3f8dA6c935E2Ca0"
LIDO_WITHDRAWAL_QUEUE = "0x889edC2eDab5f40e902b864aD4d7AdE8E412F9B1"
CURVE_STETH_POOL = "0xDC24316b9AE028F1497c275EB9192a3Ea0f67022"  # coins: 0 = ETH, 1 = stETH
ETHERFI_WEETH = "0xCd5fE23C85820F7B72D0926FC9b05b43E359b7ee"
BINANCE_WBETH_BNB = "0xa2E3356610840701BDf5611a53974510Ae27E2e1"
WETH_ETHEREUM = "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"
ETH_BNB = "0x2170Ed0880ac9A755fd29B2688956BD959F933F8"
LST_RATES_PATH = os.path.join(DATA_DIR, "lst-rates.json")
LST_WATCH_BPS, LST_DEPEG_BPS = 50.0, 150.0


def univ3_pool_by_addr(chain: str, ta: str, tb: str) -> Optional[Dict[str, Any]]:
    """Most-liquid Uniswap v3 pool for two token addresses (same search as univ3_find_pool)."""
    fac = UNI_V3_FACTORY.get(chain)
    if not fac:
        return None
    best = None
    for fee in UNI_V3_FEES:
        w = _words(_eth_call(chain, fac, "0x" + UNI_SEL["getPool"] + _addr_arg(ta) + _addr_arg(tb) +
                             hex(fee)[2:].rjust(64, "0")))
        if not w or not w[0]:
            continue
        addr = "0x" + hex(w[0])[2:].rjust(40, "0")
        st = univ3_pool_state(chain, addr)
        st["fee_tier_bps"] = fee / 100
        if best is None or st["liquidity"] > best["liquidity"]:
            best = st
    if best:
        best.update({"chain": chain, "token_a": ta, "token_b": tb})
    return best


def univ3_price_of(st: Dict[str, Any], token: str) -> Optional[float]:
    """Price of `token` in the other token of an 18/18-decimal pool, from slot0."""
    p = (st["sqrt_price_x96"] / 2 ** 96) ** 2  # token1 per token0 (raw units; equal decimals here)
    if p <= 0:
        return None
    return p if st["token0"].lower() == token.lower() else 1 / p


def lst_rate_windows(name: str, rate: float, now: int, pts: List[List[float]]) -> Dict[str, Any]:
    """APR per window from exchange-rate snapshots [[ts, rate], ...]; same window rule as pool fees
    (snapshot closest to the window start that is at least 80% of the window old)."""
    out: Dict[str, Any] = {}
    for w, days in (("7d", 7), ("30d", 30), ("90d", 90), ("since_first", None)):
        if days is None:
            cand = pts[:1]
        else:
            ok = [p for p in pts if now - p[0] >= 0.8 * days * 86400]
            cand = [min(ok, key=lambda p: abs(now - p[0] - days * 86400))] if ok else []
        if not cand:
            continue
        t0, r0 = cand[0][0], cand[0][1]
        span = now - t0
        if span < 20 * 3600 or r0 <= 0:  # Lido rebases once a day: shorter spans are noise
            continue
        out[w] = {"pct": round((rate / r0 - 1) * 365 * 86400 / span * 100, 3), "days": round(span / 86400, 2),
                  "method": "simple annualised growth of the on-chain exchange rate"}
    return out


def lst_snapshot(rates: Dict[str, float], now: Optional[int] = None, path: Optional[str] = None,
                 min_gap: int = 6 * 3600) -> Dict[str, List[List[float]]]:
    now = int(now or time.time())
    db = _load_json(path or LST_RATES_PATH)
    for k, r in rates.items():
        pts = [p for p in (db.get(k) or []) if now - p[0] <= 400 * 86400]
        if not pts or now - pts[-1][0] >= min_gap:
            pts.append([now, r])
        db[k] = pts
    _save_json(path or LST_RATES_PATH, db)
    return db


def lst_label(discount_bps: Optional[float]) -> str:
    if discount_bps is None:
        return "unknown"
    return "depeg" if discount_bps > LST_DEPEG_BPS else "watch" if discount_bps > LST_WATCH_BPS else "ok"


def _lst_reads() -> Dict[str, Any]:
    e = "ethereum"
    jobs = {
        "steth_rate": lambda: _words(_eth_call(e, LIDO_WSTETH, "0x" + LST_SEL["stEthPerToken"]))[0] / 1e18,
        "steth_market": lambda: _words(_eth_call(e, CURVE_STETH_POOL, "0x" + LST_SEL["get_dy"] + hex(1)[2:].rjust(64, "0")
                                                 + hex(0)[2:].rjust(64, "0") + hex(10 ** 18)[2:].rjust(64, "0")))[0] / 1e18,
        "steth_queue": lambda: _words(_eth_call(e, LIDO_WITHDRAWAL_QUEUE, "0x" + LST_SEL["unfinalizedStETH"]))[0] / 1e18,
        "weeth_rate": lambda: _words(_eth_call(e, ETHERFI_WEETH, "0x" + LST_SEL["getRate"]))[0] / 1e18,
        "weeth_pool": lambda: univ3_pool_by_addr(e, ETHERFI_WEETH, WETH_ETHEREUM),
        "wbeth_rate": lambda: _words(_eth_call("bnb", BINANCE_WBETH_BNB, "0x" + LST_SEL["exchangeRate"]))[0] / 1e18,
        "wbeth_pool": lambda: univ3_pool_by_addr("bnb", BINANCE_WBETH_BNB, ETH_BNB),
    }
    res, errs = _parallel(jobs, workers=7)
    res["_errors"] = errs
    return res


def build_eth_staking(reads: Optional[Dict[str, Any]] = None, now: Optional[int] = None,
                      path: Optional[str] = None) -> Dict[str, Any]:
    now = int(now or time.time())
    r = reads if reads is not None else _lst_reads()
    errs = dict(r.get("_errors") or {})
    rates = {k: r[k + "_rate"] for k in ("steth", "weeth", "wbeth") if r.get(k + "_rate")}
    if not rates:
        raise RuntimeError("no staking token could be read: {}".format(errs))
    db = lst_snapshot(rates, now, path)
    tokens: Dict[str, Dict[str, Any]] = {}

    def row(key: str, name: str, protocol: str, chain: str, fair_note: str, market: Optional[float],
            market_src: str, exit_opts: List[str]) -> None:
        if key not in rates:
            tokens[name] = {"protocol": protocol, "chain": chain, "error": errs.get(key + "_rate", "not read")}
            return
        wins = lst_rate_windows(key, rates[key], now, db.get(key) or [])
        head = next((wins[w] for w in ("7d", "30d", "since_first") if w in wins), None)
        disc = round((1 - market) * 1e4, 1) if market else None
        tokens[name] = {
            "protocol": protocol, "chain": chain, "exchange_rate": round(rates[key], 8), "exchange_rate_meaning": fair_note,
            "staking_apr_pct": head["pct"] if head else None,
            "staking_apr_window": next((w for w in ("7d", "30d", "since_first") if w in wins), None),
            "apr_windows": wins, "market_vs_fair": round(market, 6) if market else None,
            "discount_bps": disc, "market_source": market_src, "label": lst_label(disc), "exit": exit_opts,
            "history_note": None if head else "APR needs about 1 day of exchange-rate snapshots (taken every 6 h and "
                                              "on each query); the market check works now"}

    steth_mkt = r.get("steth_market")
    q = r.get("steth_queue")
    row("steth", "wstETH (Lido stETH)", "lido", "ethereum", "stETH per wstETH (stEthPerToken)", steth_mkt,
        "Curve stETH/ETH pool: ETH out for 1 stETH (get_dy)",
        ["protocol: Lido withdrawal queue, 1 stETH = 1 ETH, usually 1-5 days{}".format(
            ", {:,.0f} stETH waiting now".format(q) if q is not None else ""),
         "market: swap on Curve at the discount shown"])
    wp = r.get("weeth_pool")
    wm = None
    if wp and r.get("weeth_rate"):
        px = univ3_price_of(wp, ETHERFI_WEETH)
        wm = px / r["weeth_rate"] if px else None
    row("weeth", "weETH (ether.fi)", "etherfi", "ethereum", "eETH (= ETH) per weETH (getRate)", wm,
        "Uniswap v3 weETH/WETH (most liquid fee tier){}".format(" {:g} bps".format(wp["fee_tier_bps"])
                                                                 if wp else ": no pool found"),
        ["protocol: ether.fi withdrawal request (queue, days)", "market: swap at the discount shown"])
    bp = r.get("wbeth_pool")
    bm = None
    if bp and r.get("wbeth_rate"):
        px = univ3_price_of(bp, BINANCE_WBETH_BNB)
        bm = px / r["wbeth_rate"] if px else None
    row("wbeth", "wBETH (Binance)", "binance", "bnb", "ETH per wBETH (exchangeRate)", bm,
        "Uniswap v3 wBETH/ETH on BNB Chain" + ("" if bp else ": no pool found, market check unknown"),
        ["protocol: unwrap only through a Binance account (centralised exchange)",
         "market: swap on BNB Chain DEXs at the discount shown (thin)"])
    rated = [(n, t) for n, t in tokens.items() if t.get("staking_apr_pct") is not None and t.get("label") == "ok"]
    best = max(rated, key=lambda nt: nt[1]["staking_apr_pct"]) if rated else None
    if best:
        ans = {"best_pick": best[0], "staking_apr_pct": best[1]["staking_apr_pct"], "window": best[1]["staking_apr_window"],
               "reason": "highest staking APR among tokens trading within {:.0f} bps of fair value".format(LST_WATCH_BPS),
               "confidence": 0.6}
    else:
        ans = {"best_pick": None, "reason": "APR history still building (needs about 1 day of snapshots) or no token "
                                            "on peg; discounts are shown now", "confidence": 0.3}
    dep = [n for n, t in tokens.items() if t.get("label") in ("watch", "depeg")]
    if dep:
        ans["peg_alerts"] = dep
    return {"feed": "eth_staking", "answer": ans, "tokens": tokens, "errors": errs, "as_of": now,
            "labels": {"ok": "market within {:.0f} bps of fair value".format(LST_WATCH_BPS),
                       "watch": "{:.0f}-{:.0f} bps discount".format(LST_WATCH_BPS, LST_DEPEG_BPS),
                       "depeg": "more than {:.0f} bps discount".format(LST_DEPEG_BPS)},
            "source": "exchange rates, Curve and Uniswap v3 pools read on-chain via public RPCs",
            "note": ("Staking APR is the token's own exchange-rate growth (after protocol fees), not a forecast. "
                     "wBETH counts Binance custody risk. Restaking points and rewards are not included. "
                     "Not financial advice.")}


# ─────────────────────────────────────────────────────────────
# 3.67.0 WALLET HEALTH (/v1/wallet-health?address=): Aave V3 getUserAccountData(address) on all Aave markets
# (selector bf92857c). Stateless: the address is used for the RPC calls only; nothing is written to disk.
# Values in the market's base currency (USD, BASE_CURRENCY_UNIT read from the market's oracle); healthFactor 1e18.
# ─────────────────────────────────────────────────────────────
_SEL["getUserAccountData"] = "bf92857c"
WALLET_HF_CAUTION, WALLET_HF_RISK = 1.5, 1.1


def wallet_label(hf: Optional[float], debt_usd: float) -> str:
    if debt_usd <= 0 or hf is None:
        return "no_debt"
    return "at_risk" if hf < WALLET_HF_RISK else "caution" if hf < WALLET_HF_CAUTION else "healthy"


def aave_account(chain: str, address: str) -> Optional[Dict[str, Any]]:
    m = AAVE_MARKETS[chain]
    w = _words(_eth_call(chain, m["pool"], "0x" + _SEL["getUserAccountData"] + _addr_arg(address)))
    if len(w) < 6:
        raise RuntimeError("unexpected getUserAccountData shape")
    if not w[0] and not w[1]:
        return None
    unit = _words(_eth_call(chain, m["oracle"], "0x" + _SEL["BASE_CURRENCY_UNIT"]))[0] or 10 ** 8
    coll, debt, avail = w[0] / unit, w[1] / unit, w[2] / unit
    hf = None if w[5] >= 2 ** 255 or debt <= 0 else w[5] / 1e18
    return {"collateral_usd": round(coll, 2), "debt_usd": round(debt, 2), "borrowing_power_left_usd": round(avail, 2),
            "liquidation_threshold_pct": w[3] / 100, "ltv_pct": w[4] / 100,
            "health_factor": round(hf, 4) if hf is not None else None,
            "collateral_fall_to_liquidation_pct": round(100 * (1 - 1 / hf), 2) if hf and hf > 0 else None,
            "label": wallet_label(hf, debt)}


def build_wallet_health(address: str) -> Dict[str, Any]:
    res, errs = _parallel({ch: (lambda ch=ch: aave_account(ch, address)) for ch in AAVE_MARKETS}, workers=8)
    pos = {ch: v for ch, v in res.items() if v}
    order = {"at_risk": 0, "caution": 1, "healthy": 2, "no_debt": 3}
    worst = min(pos.items(), key=lambda kv: (order[kv[1]["label"]], kv[1]["health_factor"] or 9e9)) if pos else None
    tot_c = round(sum(v["collateral_usd"] for v in pos.values()), 2)
    tot_d = round(sum(v["debt_usd"] for v in pos.values()), 2)
    if worst:
        ans = {"label": worst[1]["label"], "worst_market": worst[0], "health_factor": worst[1]["health_factor"],
               "collateral_fall_to_liquidation_pct": worst[1]["collateral_fall_to_liquidation_pct"],
               "reason": "lowest health factor across {} Aave market(s) with a position".format(len(pos)),
               "confidence": 0.85 if not errs else 0.6}
    else:
        ans = {"label": "no_position", "reason": "no Aave V3 collateral or debt on the {} markets read".format(len(res)),
               "confidence": 0.8 if not errs else 0.4}
    return {"feed": "wallet_health", "query": {"address": address}, "answer": ans, "positions": pos,
            "totals": {"collateral_usd": tot_c, "debt_usd": tot_d}, "markets_read": len(res),
            "markets_failed": sorted(errs), "not_covered": ["Compound v3", "Morpho", "Spark", "Aave V2", "e-mode detail"],
            "labels": {"at_risk": "health factor below {}".format(WALLET_HF_RISK),
                       "caution": "health factor {}-{}".format(WALLET_HF_RISK, WALLET_HF_CAUTION),
                       "healthy": "health factor {} or more".format(WALLET_HF_CAUTION), "no_debt": "collateral only"},
            "privacy": "stateless: the address is used for on-chain reads only and is not stored",
            "source": "Aave V3 Pool.getUserAccountData read on-chain via public RPCs", "as_of": int(time.time()),
            "note": ("collateral_fall_to_liquidation_pct assumes all collateral falls together while debt stays flat "
                     "(right for stablecoin debt; for correlated debt, e.g. ETH against stETH, the real distance is "
                     "larger). Not financial advice.")}


def validate_wallet_health(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    q = {k: (v[0] if v else "").strip() for k, v in query.items()}
    extra = set(q) - {"address"}
    if extra:
        return None, "Unknown parameter(s): " + ", ".join(sorted(extra)) + ". Use ?address=0x..."
    a = q.get("address", "")
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", a):
        return None, "address must be a wallet address: 0x + 40 hex characters"
    return {"address": a.lower()}, ""


# ─────────────────────────────────────────────────────────────
# 3.67.0 AERODROME SLIPSTREAM (/v1/aerodrome-pool?pool=): Base concentrated-liquidity pools (Uniswap v3 fork).
# Factories (two deployments) and AERO from aerodrome-finance/slipstream and aerodrome-finance/contracts READMEs.
# CLPool.sol (read 2026-12-11): fees of STAKED liquidity go to the gauge (voters); feeGrowthGlobal grows per unit of
# UNSTAKED liquidity, so the same fee-growth math as Uniswap gives the unstaked LP fee APR. Staked LPs earn AERO:
# pool.rewardRate (AERO wei/s while periodFinish > now) over pool.stakedLiquidity (in range at the current tick).
# getPool(address,address,int24 tickSpacing) 28af8d0b; rewardRate 7b0a47ee; stakedLiquidity 3ab04b20;
# periodFinish ebe2b12b. Tick spacings enabled at deployment: 1, 50, 100, 200, 2000.
# ─────────────────────────────────────────────────────────────
AERO_CL_FACTORIES = ("0x5e7BB104d84c7CB9B682AaC2F3d509f5F406809A", "0xaDe65c38CD4849aDBA595a4323a8C7DdfE89716a")
AERO_TOKEN = "0x940181a94A35A4569E4529A3CDfB74e38FD98631"
AERO_TICK_SPACINGS = (1, 50, 100, 200, 2000)
AERO_SEL = {"getPool": "28af8d0b", "rewardRate": "7b0a47ee", "stakedLiquidity": "3ab04b20", "periodFinish": "ebe2b12b"}


def _int24_arg(v: int) -> str:
    return hex(v % (1 << 256))[2:].rjust(64, "0")


def aero_pool_state(pool: str) -> Dict[str, Any]:
    st = univ3_pool_state("base", pool)
    call = lambda sel: _words(_eth_call("base", pool, "0x" + sel))[0]
    st.update({"staked_liquidity": call(AERO_SEL["stakedLiquidity"]), "reward_rate": call(AERO_SEL["rewardRate"]),
               "period_finish": call(AERO_SEL["periodFinish"]), "chain": "base"})
    return st


def aero_find_pool(ta: str, tb: str) -> Optional[Dict[str, Any]]:
    best = None
    for fac in AERO_CL_FACTORIES:
        for ts in AERO_TICK_SPACINGS:
            w = _words(_eth_call("base", fac, "0x" + AERO_SEL["getPool"] + _addr_arg(ta) + _addr_arg(tb) + _int24_arg(ts)))
            if not w or not w[0]:
                continue
            st = aero_pool_state("0x" + hex(w[0])[2:].rjust(40, "0"))
            st.update({"tick_spacing": ts, "factory": fac})
            if best is None or st["liquidity"] > best["liquidity"]:
                best = st
    return best


def _erc20_decimals(chain: str, token: str) -> int:
    return _words(_eth_call(chain, token, "0x" + _SEL["decimals"]))[0]


def _aave_usd(chain: str, token: str) -> Optional[float]:
    m = AAVE_MARKETS[chain]
    unit = _words(_eth_call(chain, m["oracle"], "0x" + _SEL["BASE_CURRENCY_UNIT"]))[0]
    raw = _words(_eth_call(chain, m["oracle"], "0x" + _SEL["getAssetPrice"] + _addr_arg(token)))[0]
    return raw / unit if unit and raw else None


def aero_emission_apr(st: Dict[str, Any], aero_usd: float, token1_usd: float, dec1: int,
                      now: int, range_pct: Optional[float] = None) -> Optional[float]:
    """AERO emissions APR for an in-range staked position, per unit of liquidity (full range or +-range_pct)."""
    if not st.get("staked_liquidity") or not st.get("reward_rate") or st.get("period_finish", 0) <= now:
        return 0.0 if st.get("staked_liquidity") else None
    p_raw = (st["sqrt_price_x96"] / 2 ** 96) ** 2
    if p_raw <= 0:
        return None
    val = (_v3_value_per_l(p_raw, p_raw * (1 - range_pct / 100), p_raw * (1 + range_pct / 100))
           if range_pct else 2 * math.sqrt(p_raw))  # token1 raw units per unit of L
    usd_per_l = val * token1_usd / 10 ** dec1
    reward_usd_year = st["reward_rate"] / 1e18 * aero_usd * 365 * 86400
    return round(reward_usd_year / (st["staked_liquidity"] * usd_per_l) * 100, 3) if usd_per_l > 0 else None


def build_aero_pool(pool: str, range_pct: Optional[float] = None) -> Dict[str, Any]:
    a, b = [_norm_sym(t) for t in pool.split("-", 1)]
    ta, tb = _pool_token("base", a), _pool_token("base", b)
    if a == "AERO":
        ta = AERO_TOKEN
    if b == "AERO":
        tb = AERO_TOKEN
    out: Dict[str, Any] = {"feed": "aerodrome_pool", "query": {"pool": "{}-{}".format(a, b), "range_pct": range_pct}}
    if not ta or not tb:
        out["answer"] = {"label": "unknown", "confidence": 0.0,
                         "reason": "token not in our verified Base token list (Aave Base reserves plus AERO)"}
        return out
    st = aero_find_pool(ta, tb)
    if not st:
        out["answer"] = {"label": "unknown", "confidence": 0.0, "reason": "no Slipstream pool for this pair on Base"}
        return out
    now = int(time.time())
    try:
        pool_fee_snapshot(st)
    except Exception:  # noqa: BLE001
        pass
    fees = pool_fee_windows(st, range_pct=range_pct)
    t1 = st["token0"].lower() == ta.lower() and tb or ta
    usdc = _pool_token("base", "USDC")
    aero_usd = None
    try:
        ap = aero_find_pool(AERO_TOKEN, usdc)
        if ap:
            p = (ap["sqrt_price_x96"] / 2 ** 96) ** 2  # token1 raw per token0 raw
            aero_usd = (p * 1e18 / 1e6) if ap["token0"].lower() == AERO_TOKEN.lower() else (1 / p) * 1e18 / 1e6 if p else None
    except Exception as exc:  # noqa: BLE001
        out["aero_price_error"] = str(exc)[:120]
    emis = None
    try:
        t1_usd = aero_usd if t1.lower() == AERO_TOKEN.lower() else _aave_usd("base", t1)
        if aero_usd and t1_usd:
            emis = aero_emission_apr(st, aero_usd, t1_usd, _erc20_decimals("base", t1), now, range_pct)
    except Exception as exc:  # noqa: BLE001
        out["emissions_error"] = str(exc)[:120]
    sig = ratio_sigma(_closes(a), _closes(b))
    il7 = expected_il_pct(sig)
    if range_pct:
        mv = math.exp(sig * math.sqrt(7)) - 1 if sig else 0.0
        up = v3_il_pct(1.0, 1 + mv, 1 - range_pct / 100, 1 + range_pct / 100)
        dn = v3_il_pct(1.0, 1 / (1 + mv), 1 - range_pct / 100, 1 + range_pct / 100) if mv else 0.0
        il7 = round(-(up + dn) / 2, 3)
    fee = next((fees[w]["pct"] for w in ("7d", "30d", "since_first") if w in fees), None)
    staked_share = round(100 * st["staked_liquidity"] / st["liquidity"], 1) if st["liquidity"] else None
    out.update({"pool": {"address": st["pool"], "tick_spacing": st["tick_spacing"], "factory": st["factory"],
                         "in_range_liquidity": str(st["liquidity"]), "staked_share_pct": staked_share,
                         "emissions_active": st["period_finish"] > now},
                "unstaked_fee_apr_windows": fees, "staked_emissions_apr_pct": emis, "aero_usd": aero_usd,
                "expected_il_7d_pct": il7, "price_ratio_vol_daily_pct": round(sig * 100, 3)})
    opts = {}
    if fee is not None:
        opts["unstaked"] = round(fee * 7 / 365 - il7, 3)
    if emis is not None:
        opts["staked"] = round(emis * 7 / 365 - il7, 3)
    out["net_7d_pct"] = opts
    if not opts:
        label, why, conf = "unknown", "fee history starts now (needs 6 h) and emissions could not be priced", 0.3
    else:
        k = max(opts, key=opts.get)
        if opts[k] <= 0:
            label, why = "avoid", "expected 7-day IL ({:.2f}%) exceeds both fee and emission income".format(il7)
        else:
            label = "stake" if k == "staked" else "provide_unstaked"
            why = "{} pays the most after expected IL: {:+.3f}% over 7 days".format(k, opts[k])
        conf = 0.55 if fee is not None and emis is not None else 0.45
    out["answer"] = {"label": label, "confidence": conf, "horizon": "7 days", "reason": why}
    out["method"] = {
        "unstaked_fees": "feeGrowthGlobal snapshots (fees per unit of unstaked liquidity), simple annualised",
        "staked_emissions": "pool rewardRate x AERO price x 1 year / (staked in-range liquidity x value of one unit)",
        "aero_price": "Slipstream AERO/USDC pool price (most liquid tick spacing)",
        "il": "Binance daily closes, 30 days (stablecoins = $1)" + ("; +-{}% range".format(range_pct) if range_pct else "")}
    out["note"] = ("Staked positions earn AERO and give up swap fees (they go to voters); unstaked positions earn "
                   "fees only. Emissions change every weekly epoch. Range figures assume the price stays in range. "
                   "Not financial advice.")
    return out


def validate_aero_pool(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    q = {k: (v[0] if v else "").strip() for k, v in query.items()}
    extra = set(q) - {"pool", "range"}
    if extra:
        return None, "Unknown parameter(s): " + ", ".join(sorted(extra)) + ". Use ?pool=ETH-USDC[&range=10]"
    p = (q.get("pool") or "ETH-USDC").upper()
    if not re.fullmatch(r"[A-Z0-9]{2,10}-[A-Z0-9]{2,10}", p):
        return None, "pool must look like ETH-USDC"
    out = {"pool": p}
    if q.get("range"):
        try:
            r = float(q["range"])
        except ValueError:
            return None, "range must be a number (percent, 0.5-100)"
        if not 0.5 <= r <= 100:
            return None, "range must be between 0.5 and 100 (percent)"
        out["range"] = str(r)
    return out, ""


# ─────────────────────────────────────────────────────────────
# 3.67.0 LIQUIDATION LEVELS (/v1/liquidation-levels?coin=): estimated liquidation clusters. Free inputs only:
# Binance USD-M 4h open-interest history (futures/data/openInterestHist, 30 days) and 4h klines (high/low/close),
# plus the 4h global long/short account ratio to split new positions. Model (an estimate, fully stated):
#   each 4h OI increase = new positions opened at that bar's close, split long/short by the account ratio, spread over
#   LIQ_LEVERAGE_MIX; liquidation = entry x (1 -+ 1/L +- maintenance margin). An OI decrease closes all open buckets
#   pro rata. A bucket is gone once the price traded through its level after entry. Output is derived and aggregated:
#   no raw Binance rows are resold.
# ─────────────────────────────────────────────────────────────
LIQ_COINS = ("BTC", "ETH", "SOL")
LIQ_LEVERAGE_MIX = ((5, 0.25), (10, 0.35), (25, 0.25), (50, 0.10), (100, 0.05))
LIQ_MMR = 0.005
LIQ_BIN_PCT = 0.5


def liq_model(bars: List[Dict[str, float]], long_share: Optional[List[float]] = None) -> Dict[str, Any]:
    """bars: oldest first, each {"ts", "oi_usd", "close", "high", "low"}. Returns surviving long/short liquidation
    notional (USD) per price level."""
    buckets: List[List[float]] = []  # [side(+1 long/-1 short), level, usd, entry_index]
    for i in range(1, len(bars)):
        b, prev = bars[i], bars[i - 1]
        # price path of this bar removes crossed levels opened earlier
        buckets = [k for k in buckets if not ((k[0] > 0 and b["low"] <= k[1]) or (k[0] < 0 and b["high"] >= k[1]))]
        d = b["oi_usd"] - prev["oi_usd"]
        if d < 0 and prev["oi_usd"] > 0:
            f = max(0.0, b["oi_usd"] / prev["oi_usd"])
            for k in buckets:
                k[2] *= f
        elif d > 0:
            ls = (long_share[i] if long_share and i < len(long_share) and long_share[i] is not None
                  else b["ls"] if b.get("ls") is not None else 0.5)
            entry = (b["high"] + b["low"] + b["close"]) / 3  # typical price: entries happen through the bar
            for lev, w in LIQ_LEVERAGE_MIX:
                buckets.append([1, entry * (1 - 1 / lev + LIQ_MMR), d * ls * w, i])
                buckets.append([-1, entry * (1 + 1 / lev - LIQ_MMR), d * (1 - ls) * w, i])
    return {"buckets": buckets}


def liq_clusters(buckets: List[List[float]], price: float, top: int = 5) -> Dict[str, Any]:
    step = price * LIQ_BIN_PCT / 100
    below: Dict[int, float] = {}
    above: Dict[int, float] = {}
    for side, lvl, usd, _ in buckets:
        if usd <= 0:
            continue
        if side > 0 and lvl < price:
            below[int((price - lvl) // step)] = below.get(int((price - lvl) // step), 0.0) + usd
        elif side < 0 and lvl > price:
            above[int((lvl - price) // step)] = above.get(int((lvl - price) // step), 0.0) + usd

    def fmt(d: Dict[int, float], sgn: int) -> List[Dict[str, Any]]:
        rows = sorted(d.items(), key=lambda kv: -kv[1])[:top]
        return sorted(({"price": round(price + sgn * (k + 0.5) * step, 2), "distance_pct": round(sgn * (k + 0.5) * LIQ_BIN_PCT, 2),
                        "est_usd": round(v, 0)} for k, v in rows), key=lambda r: abs(r["distance_pct"]))
    near = int(5 / LIQ_BIN_PCT)
    lo5 = sum(v for k, v in below.items() if k < near)
    hi5 = sum(v for k, v in above.items() if k < near)
    if lo5 + hi5 <= 0:
        lab = "none_near"
    elif lo5 > 1.5 * hi5:
        lab = "more_long_liquidations_below"
    elif hi5 > 1.5 * lo5:
        lab = "more_short_liquidations_above"
    else:
        lab = "balanced"
    return {"long_liquidations_below": fmt(below, -1), "short_liquidations_above": fmt(above, 1),
            "within_5pct": {"long_usd_below": round(lo5, 0), "short_usd_above": round(hi5, 0)}, "imbalance": lab}


def _liq_inputs(coin: str) -> Tuple[List[Dict[str, float]], List[Optional[float]]]:
    sym = coin + "USDT"
    root = "https://fapi.binance.com"
    oi = _http_get_json("{}/futures/data/openInterestHist?symbol={}&period=4h&limit=180".format(root, sym), timeout=10)
    kl = _http_get_json("{}/fapi/v1/klines?symbol={}&interval=4h&limit=181".format(root, sym), timeout=10)
    ls = []
    try:
        ls = _http_get_json("{}/futures/data/globalLongShortAccountRatio?symbol={}&period=4h&limit=180".format(root, sym),
                            timeout=10) or []
    except Exception:  # noqa: BLE001
        ls = []
    kmap = {int(k[0]): k for k in kl if isinstance(k, list) and len(k) > 4}
    lmap = {int(r.get("timestamp") or 0): _f(r.get("longAccount")) for r in ls}
    bars, shares = [], []
    for r in sorted(oi or [], key=lambda r: int(r.get("timestamp") or 0)):
        ts = int(r.get("timestamp") or 0)
        k = kmap.get(ts - 4 * 3600 * 1000) or kmap.get(ts)  # OI stamped at bar end; klines at bar open
        v = _f(r.get("sumOpenInterestValue"))
        if not k or v is None:
            continue
        bars.append({"ts": ts, "oi_usd": v, "close": float(k[4]), "high": float(k[2]), "low": float(k[3])})
        shares.append(lmap.get(ts))
    return bars, shares


def build_liquidation_levels(coin: str, bars: Optional[List[Dict[str, float]]] = None,
                             shares: Optional[List[Optional[float]]] = None,
                             other_oi: Optional[Dict[str, Tuple[Dict[int, float], bool]]] = None) -> Dict[str, Any]:
    oi_errs: Dict[str, str] = {}
    if bars is None:
        bars, shares = _liq_inputs(coin)
        if other_oi is None:
            res, oi_errs = _parallel({"bybit": lambda: (_oi_bybit(coin), True), "okx": lambda: (_oi_okx(coin), False)},
                                     workers=2)
            other_oi = res
    if len(bars) < 20:
        raise RuntimeError("not enough open-interest history for {}".format(coin))
    for i, b in enumerate(bars):  # one long/short split (Binance accounts) for every venue
        b["ls"] = shares[i] if shares and i < len(shares) else None
    m = liq_model(bars, None)
    buckets = list(m["buckets"])
    venues = {"binance": {"bars": len(bars), "latest_oi_usd": round(bars[-1]["oi_usd"], 0)}}
    for v, (oi, in_coins) in (other_oi or {}).items():
        vb = venue_bars(bars, oi, in_coins)
        if len(vb) < 20:
            oi_errs[v] = "only {} matching 4h points".format(len(vb))
            continue
        buckets += liq_model(vb, None)["buckets"]
        venues[v] = {"bars": len(vb), "latest_oi_usd": round(vb[-1]["oi_usd"], 0)}
    m = {"buckets": buckets}
    price = bars[-1]["close"]
    cl = liq_clusters(m["buckets"], price)
    live = sum(k[2] for k in m["buckets"])
    cov = round(100 * sum(1 for x in (shares or []) if x is not None) / max(1, len(bars)), 1)
    # confidence: 0.2 base, up to +0.1 for full long/short coverage and +0.1 for the full 30 days of history
    conf = round(0.2 + 0.1 * cov / 100 + 0.1 * min(1.0, len(bars) / 180), 2)
    nb = (cl["long_liquidations_below"] or [None])[0]
    na = (cl["short_liquidations_above"] or [None])[0]
    return {"feed": "liquidation_levels", "query": {"coin": coin}, "price": price,
            "answer": {"imbalance": cl["imbalance"],
                       "nearest_long_cluster_below": nb, "nearest_short_cluster_above": na,
                       "reason": "within 5%: ${:,.0f} long liquidations below vs ${:,.0f} short above (estimated)".format(
                           cl["within_5pct"]["long_usd_below"], cl["within_5pct"]["short_usd_above"]),
                       "confidence": conf},
            "side_split_coverage_pct": cov,
            **cl, "modelled_open_positions_usd": round(live, 0),
            "latest_oi_usd": round(sum(v["latest_oi_usd"] for v in venues.values()), 0),
            "venues": venues, "venue_errors": oi_errs,
            "window": "{} x 4h bars ({:.0f} days)".format(len(bars), len(bars) / 6),
            "method": {"entries": "each 4h open-interest increase opened at the bar's typical price (high+low+close)/3",
                       "side_split": "Binance 4h global long/short account ratio (accounts, not size; 50/50 when missing, see side_split_coverage_pct)",
                       "leverage_mix": {"{}x".format(l): w for l, w in LIQ_LEVERAGE_MIX},
                       "maintenance_margin": LIQ_MMR, "closing": "open-interest decreases close all buckets pro rata "
                       "(which positions really closed is unknown)",
                       "crossed": "a level is removed once a later bar traded through it",
                       "bins": "{}% of price".format(LIQ_BIN_PCT)},
            "source": ("Binance, Bybit and OKX public open-interest history (Binance klines and long/short ratio), "
                       "derived and aggregated"),
            "note": ("An estimate from a stated model, not observed liquidation orders: real leverage, entries and "
                     "margin modes are unknown. Venues used are listed; Hyperliquid and Coinbase are not included. "
                     "Not financial advice.")}


def validate_liq_levels(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    q = {k: (v[0] if v else "").strip() for k, v in query.items()}
    extra = set(q) - {"coin"}
    if extra:
        return None, "Unknown parameter(s): " + ", ".join(sorted(extra)) + ". Use ?coin=BTC|ETH|SOL"
    c = (q.get("coin") or "BTC").upper()
    if c not in LIQ_COINS:
        return None, "coin must be one of: " + ", ".join(LIQ_COINS)
    return {"coin": c}, ""


# ─────────────────────────────────────────────────────────────
# 3.68.0 REAL LIQUIDATIONS (/v1/liquidations) + three-venue open interest for /v1/liquidation-levels.
# Collector threads on the NAS keep public websocket streams open and store TOTALS only (5-minute buckets per venue,
# coin and side, plus the 20 largest prints of the last 24 h); raw exchange rows are never stored or resold.
# Sources and field meanings (checked 2026-12-11 against the ccxt 4.5.97 parsers and the venues' docs/SDKs):
#   Binance  wss://fstream.binance.com/ws/!forceOrder@arr  o.S = side of the liquidation ORDER (SELL = a long was
#            liquidated), o.z filled qty, o.ap average price. Binance pushes only the latest liquidation per symbol per
#            1000 ms (binance-futures-connector 4.2.0 docstring), so Binance totals are a LOWER BOUND.
#   Bybit    wss://stream.bybit.com/v5/public/linear, topic allLiquidation.<SYMBOL> (pybit 5.18.0: "push all
#            liquidations", 500 ms). data[]: T time, s symbol, S POSITION side (Buy = a long was liquidated, Bybit v5
#            docs), v size (coins), p bankruptcy price.
#   OKX      wss://ws.okx.com:8443/ws/v5/public, channel liquidation-orders, instType SWAP. details[]: posSide
#            (long/short), sz in contracts, bkPx; contracts x ctVal (from /api/v5/public/instruments) = coins.
#   Open interest history: Binance futures/data/openInterestHist (USD), Bybit /v5/market/open-interest (coins, x price),
#            OKX /api/v5/rubik/stat/contracts/open-interest-history (row[3] = USD).
# Coinbase is not included: Coinbase International publishes no public liquidation feed or open-interest history
# (ccxt marks both unsupported), and Coinbase spot has no liquidations. Hyperliquid has no public liquidation feed.
# ─────────────────────────────────────────────────────────────
LIQ_FEED_COINS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB")
LIQ_DIR = os.path.join(DATA_DIR, "liq")
LIQ_AGG_PATH = os.path.join(LIQ_DIR, "agg.json")
LIQ_BUCKET = 300
LIQ_KEEP_SEC = 8 * 86400
LIQ_COLLECT = os.getenv("LIQ_COLLECT", "1") == "1" and str(PORT) != os.getenv("PAY_TEST_PORT", "18403")
LIQ_VENUES = ("binance", "bybit", "okx")
_LIQ_LOCK = threading.Lock()
_LIQ: Dict[str, Any] = {"buckets": {}, "largest": [], "daily": {}, "status": {v: {} for v in LIQ_VENUES},
                        "dirty": False, "loaded": False}


# ── minimal RFC 6455 websocket client (stdlib; text frames, ping/pong, close, fragmentation) ──
def ws_connect(url: str, timeout: int = 30) -> Any:
    import socket
    import ssl
    u = urllib.parse.urlparse(url)
    host, port = u.hostname, u.port or (443 if u.scheme == "wss" else 80)
    raw = socket.create_connection((host, port), timeout=timeout)
    sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host) if u.scheme == "wss" else raw
    key = base64.b64encode(secrets.token_bytes(16)).decode()
    path = (u.path or "/") + ("?" + u.query if u.query else "")
    req = ("GET {} HTTP/1.1\r\nHost: {}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {}\r\n"
           "Sec-WebSocket-Version: 13\r\nUser-Agent: {}\r\n\r\n").format(path, host, key, UA)
    sock.sendall(req.encode())
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("websocket handshake closed")
        head += chunk
        if len(head) > 65536:
            raise ConnectionError("websocket handshake too long")
    status = head.split(b"\r\n", 1)[0]
    if b" 101" not in status:
        raise ConnectionError("websocket upgrade refused: " + status.decode("latin-1")[:80])
    want = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
    if want not in head:
        raise ConnectionError("websocket accept key mismatch")
    rest = head.split(b"\r\n\r\n", 1)[1]
    return {"sock": sock, "buf": rest}


def ws_send(ws: Dict[str, Any], payload: bytes, opcode: int = 1) -> None:
    mask = secrets.token_bytes(4)
    n = len(payload)
    hdr = bytes([0x80 | opcode])
    if n < 126:
        hdr += bytes([0x80 | n])
    elif n < 65536:
        hdr += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        hdr += bytes([0x80 | 127]) + struct.pack(">Q", n)
    ws["sock"].sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))


def _ws_frame(buf: bytes) -> Optional[Tuple[int, bool, bytes, int]]:
    """(opcode, fin, payload, frame length) if buf holds a whole frame, else None. Nothing is consumed, so a read
    timeout between frames or mid-frame never loses bytes."""
    if len(buf) < 2:
        return None
    b0, b1 = buf[0], buf[1]
    n, pos = b1 & 0x7F, 2
    if n == 126:
        if len(buf) < 4:
            return None
        n, pos = struct.unpack(">H", buf[2:4])[0], 4
    elif n == 127:
        if len(buf) < 10:
            return None
        n, pos = struct.unpack(">Q", buf[2:10])[0], 10
    mask = b""
    if b1 & 0x80:
        if len(buf) < pos + 4:
            return None
        mask, pos = buf[pos:pos + 4], pos + 4
    if len(buf) < pos + n:
        return None
    data = buf[pos:pos + n]
    if mask:
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    return b0 & 0x0F, bool(b0 & 0x80), data, pos + n


def ws_recv(ws: Dict[str, Any]) -> Optional[str]:
    """Next text message; answers pings; None on close. Raises socket timeouts with the buffer intact."""
    parts: List[bytes] = ws.setdefault("parts", [])
    while True:
        fr = _ws_frame(ws["buf"])
        if fr is None:
            chunk = ws["sock"].recv(65536)
            if not chunk:
                raise ConnectionError("websocket closed")
            ws["buf"] += chunk
            continue
        op, fin, data, ln = fr
        ws["buf"] = ws["buf"][ln:]
        if op == 9:
            ws_send(ws, data, 10)
            continue
        if op == 10:
            continue
        if op == 8:
            return None
        if op in (0, 1, 2):
            parts.append(data)
            if fin:
                msg = b"".join(parts)
                del parts[:]
                return msg.decode("utf-8", "replace")


# ── event parsing (pure; tested) → (venue, coin, side "long"/"short", usd, price, ts) ──
def _liq_coin(sym: str) -> Optional[str]:
    for c in LIQ_FEED_COINS:
        if sym in (c + "USDT", c + "-USDT-SWAP"):
            return c
    return None


def parse_binance_liq(msg: Dict[str, Any]) -> List[Tuple[str, str, str, float, float, int]]:
    out = []
    for m in (msg if isinstance(msg, list) else [msg]):
        o = (m or {}).get("o") or {}
        c = _liq_coin(str(o.get("s") or ""))
        qty, px = _f(o.get("z")) or _f(o.get("q")), _f(o.get("ap")) or _f(o.get("p"))
        if not c or not qty or not px:
            continue
        side = "long" if str(o.get("S")).upper() == "SELL" else "short"
        out.append(("binance", c, side, qty * px, px, int(o.get("T") or m.get("E") or 0)))
    return out


def parse_bybit_liq(msg: Dict[str, Any]) -> List[Tuple[str, str, str, float, float, int]]:
    out = []
    if not str(msg.get("topic") or "").startswith("allLiquidation."):
        return out
    for d in msg.get("data") or []:
        c = _liq_coin(str(d.get("s") or ""))
        v, p = _f(d.get("v")), _f(d.get("p"))
        if not c or not v or not p:
            continue
        side = "long" if str(d.get("S")).lower() == "buy" else "short"
        out.append(("bybit", c, side, v * p, p, int(d.get("T") or msg.get("ts") or 0)))
    return out


def parse_okx_liq(msg: Dict[str, Any], ctval: Dict[str, float]) -> List[Tuple[str, str, str, float, float, int]]:
    out = []
    if (msg.get("arg") or {}).get("channel") != "liquidation-orders":
        return out
    for row in msg.get("data") or []:
        inst = str(row.get("instId") or "")
        c, cv = _liq_coin(inst), ctval.get(inst)
        if not c or not cv:
            continue
        for d in row.get("details") or []:
            sz, px = _f(d.get("sz")), _f(d.get("bkPx"))
            ps = str(d.get("posSide") or "").lower()
            if not sz or not px or ps not in ("long", "short"):
                continue
            out.append(("okx", c, ps, sz * cv * px, px, int(d.get("ts") or 0)))
    return out


# ── aggregation (pure on a state dict; tested) ──
def liq_add(ev: Tuple[str, str, str, float, float, int], st: Optional[Dict[str, Any]] = None) -> None:
    st = st if st is not None else _LIQ
    venue, coin, side, usd, px, ts_ms = ev
    ts = int(ts_ms / 1000) if ts_ms > 1e11 else int(ts_ms or time.time())
    b = ts - ts % LIQ_BUCKET
    k = "{}|{}|{}|{}".format(b, venue, coin, side)
    cur = st["buckets"].get(k) or [0.0, 0]
    st["buckets"][k] = [cur[0] + usd, cur[1] + 1]
    day = time.strftime("%Y-%m-%d", time.gmtime(ts))
    dk = "{}|{}|{}|{}".format(day, venue, coin, side)
    dcur = st["daily"].get(dk) or [0.0, 0]
    st["daily"][dk] = [dcur[0] + usd, dcur[1] + 1]
    lg = st["largest"]
    if len(lg) < 20 or usd > lg[-1][3]:
        lg.append([ts, venue, coin + " " + side, round(usd, 0), px])
        lg.sort(key=lambda r: -r[3])
        del lg[20:]
    st["dirty"] = True


def liq_prune(st: Dict[str, Any], now: int) -> None:
    cut = now - LIQ_KEEP_SEC
    st["buckets"] = {k: v for k, v in st["buckets"].items() if int(k.split("|", 1)[0]) >= cut}
    st["largest"] = [r for r in st["largest"] if r[0] >= now - 86400]
    days = sorted({k.split("|", 1)[0] for k in st["daily"]})
    keep = set(days[-400:])
    st["daily"] = {k: v for k, v in st["daily"].items() if k.split("|", 1)[0] in keep}


def liq_window(st: Dict[str, Any], now: int, secs: int, coin: Optional[str] = None,
               offset: int = 0) -> Dict[str, Any]:
    lo, hi = now - offset - secs, now - offset
    out: Dict[str, Any] = {"long_usd": 0.0, "short_usd": 0.0, "count": 0, "by_venue": {}, "by_coin": {}}
    for k, (usd, n) in st["buckets"].items():
        b, venue, c, side = k.split("|")
        if not lo <= int(b) < hi or (coin and c != coin):
            continue
        out[side + "_usd"] += usd
        out["count"] += n
        v = out["by_venue"].setdefault(venue, {"long_usd": 0.0, "short_usd": 0.0, "count": 0})
        v[side + "_usd"] += usd
        v["count"] += n
        cc = out["by_coin"].setdefault(c, {"long_usd": 0.0, "short_usd": 0.0})
        cc[side + "_usd"] += usd
    return out


def _liq_round(d: Dict[str, Any]) -> Dict[str, Any]:
    return {k: (round(v, 0) if isinstance(v, float) else _liq_round(v) if isinstance(v, dict) else v) for k, v in d.items()}


def build_liquidations(coin: str = "ALL", window: str = "24h", st: Optional[Dict[str, Any]] = None,
                       now: Optional[int] = None) -> Dict[str, Any]:
    st = st if st is not None else _liq_state()
    now = int(now or time.time())
    secs = {"1h": 3600, "4h": 4 * 3600, "24h": 86400}[window]
    c = None if coin == "ALL" else coin
    with _LIQ_LOCK:
        w = liq_window(st, now, secs, c)
        prior = [liq_window(st, now, secs, c, offset=secs * i) for i in range(1, int(7 * 86400 / secs) + 1)]
        b5 = sorted(v[0] for k, v in st["buckets"].items() if (not c or k.split("|")[2] == c)
                    and now - 7 * 86400 <= int(k.split("|", 1)[0]) < now)
        recent5 = {}
        for k, (usd, _) in st["buckets"].items():
            b, _v, cc, _s = k.split("|")
            if now - secs <= int(b) < now and (not c or cc == c):
                recent5[int(b)] = recent5.get(int(b), 0.0) + usd
        largest = [dict(zip(("ts", "venue", "position", "usd", "price"), r)) for r in st["largest"]
                   if r[0] >= now - secs and (not c or r[2].startswith(c + " "))][:5]
        status = json.loads(json.dumps(st.get("status") or {}))
    tot = w["long_usd"] + w["short_usd"]
    hist = [p["long_usd"] + p["short_usd"] for p in prior]
    first = min((int(k.split("|", 1)[0]) for k in st["buckets"]), default=now)
    have = (now - first) >= 7 * 86400
    avg = sum(hist) / len(hist) if hist and have else None
    med5 = b5[len(b5) // 2] if b5 else 0.0
    peak = max(recent5.items(), key=lambda kv: kv[1]) if recent5 else None
    cascade = bool(peak and peak[1] >= max(1e6, 10 * med5) and len(b5) >= 50)
    long_share = round(100 * w["long_usd"] / tot, 1) if tot else None
    if tot <= 0:
        lab, why = "quiet", "no liquidations recorded in the window"
    elif long_share >= 70:
        lab, why = "longs_flushed", "{:.0f}% of liquidated USD were longs".format(long_share)
    elif long_share <= 30:
        lab, why = "shorts_squeezed", "{:.0f}% of liquidated USD were shorts".format(100 - long_share)
    else:
        lab, why = "mixed", "longs {:.0f}% / shorts {:.0f}% of liquidated USD".format(long_share, 100 - long_share)
    ans = {"label": lab, "reason": why, "total_usd": round(tot, 0), "long_share_pct": long_share,
           "vs_7d_avg_x": round(tot / avg, 2) if avg else None, "cascade": cascade,
           "confidence": 0.7 if all((status.get(v) or {}).get("connected") for v in LIQ_VENUES) else 0.45}
    if cascade:
        ans["cascade_bucket"] = {"utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(peak[0])), "usd": round(peak[1], 0)}
    for v, s in status.items():
        if s.get("last_msg"):
            s["last_msg_age_sec"] = now - int(s["last_msg"])
    return {"feed": "liquidations", "query": {"coin": coin, "window": window}, "answer": ans,
            "window": _liq_round(w), "largest": largest,
            "history": {"collecting_since": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(first)),
                        "vs_7d_avg_available": have},
            "venues": status,
            "coverage": {"binance": "lower bound: Binance pushes at most one liquidation per symbol per second",
                         "bybit": "all liquidations (allLiquidation stream)",
                         "okx": "public liquidation-orders channel (SWAP)",
                         "not_covered": ["Coinbase (no public liquidation feed)", "Hyperliquid (no public feed)",
                                         "coin-margined and dated futures"]},
            "coins": list(LIQ_FEED_COINS),
            "method": ("USD = filled size x price (Binance average fill, Bybit and OKX bankruptcy price); 5-minute "
                       "buckets; cascade = a 5-minute bucket in the window >= $1M and >= 10x the 7-day median bucket"),
            "source": "Binance, Bybit and OKX public websocket streams, aggregated on our server (totals only)",
            "note": "Recorded liquidations, not a forecast. Not financial advice."}


def validate_liquidations(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    q = {k: (v[0] if v else "").strip() for k, v in query.items()}
    extra = set(q) - {"coin", "window"}
    if extra:
        return None, "Unknown parameter(s): " + ", ".join(sorted(extra)) + ". Use ?coin=BTC&window=24h"
    c = (q.get("coin") or "ALL").upper()
    if c != "ALL" and c not in LIQ_FEED_COINS:
        return None, "coin must be ALL or one of: " + ", ".join(LIQ_FEED_COINS)
    w = (q.get("window") or "24h").lower()
    if w not in ("1h", "4h", "24h"):
        return None, "window must be 1h, 4h or 24h"
    return {"coin": c, "window": w}, ""


# ── persistence and collector threads (NAS only) ──
def _liq_state() -> Dict[str, Any]:
    if not _LIQ["loaded"]:
        with _LIQ_LOCK:
            if not _LIQ["loaded"]:
                d = _load_json(LIQ_AGG_PATH)
                for k in ("buckets", "largest", "daily"):
                    if d.get(k):
                        _LIQ[k] = d[k]
                _LIQ["loaded"] = True
    return _LIQ


def liq_flush(now: Optional[int] = None) -> None:
    now = int(now or time.time())
    st = _liq_state()
    with _LIQ_LOCK:
        if not st["dirty"]:
            return
        liq_prune(st, now)
        snap = {"buckets": dict(st["buckets"]), "largest": list(st["largest"]), "daily": dict(st["daily"]), "saved": now}
        st["dirty"] = False
    os.makedirs(LIQ_DIR, exist_ok=True)
    _save_json(LIQ_AGG_PATH, snap)


def _okx_ctval() -> Dict[str, float]:
    d = _http_get_json("https://www.okx.com/api/v5/public/instruments?instType=SWAP", timeout=15)
    return {r["instId"]: float(r["ctVal"]) for r in (d.get("data") or [])
            if _liq_coin(str(r.get("instId") or "")) and _f(r.get("ctVal"))}


def _liq_run(venue: str) -> None:
    backoff = 5
    st = _liq_state()
    while True:
        ws = None
        try:
            if venue == "binance":
                ws = ws_connect("wss://fstream.binance.com/ws/!forceOrder@arr")
                parse, ping = parse_binance_liq, None
            elif venue == "bybit":
                ws = ws_connect("wss://stream.bybit.com/v5/public/linear")
                ws_send(ws, json.dumps({"op": "subscribe", "args": ["allLiquidation.{}USDT".format(c)
                                                                   for c in LIQ_FEED_COINS]}).encode())
                parse, ping = parse_bybit_liq, json.dumps({"op": "ping"}).encode()
            else:
                ctv = _okx_ctval()
                ws = ws_connect("wss://ws.okx.com:8443/ws/v5/public")
                ws_send(ws, json.dumps({"op": "subscribe", "args": [{"channel": "liquidation-orders",
                                                                     "instType": "SWAP"}]}).encode())
                parse, ping = (lambda m, ctv=ctv: parse_okx_liq(m, ctv)), b"ping"
            ws["sock"].settimeout(20)
            with _LIQ_LOCK:
                st["status"][venue].update(connected=True, since=int(time.time()), error=None)
            backoff = 5
            while True:
                try:
                    txt = ws_recv(ws)
                except (TimeoutError, OSError) as exc:
                    if "timed out" not in str(exc):
                        raise
                    if ping:
                        ws_send(ws, ping)
                    continue
                if txt is None:
                    raise ConnectionError("closed by server")
                if txt in ("pong",) or not txt.startswith(("{", "[")):
                    continue
                evs = parse(json.loads(txt))
                with _LIQ_LOCK:
                    st["status"][venue]["last_msg"] = int(time.time())
                    for ev in evs:
                        liq_add(ev, st)
        except Exception as exc:  # noqa: BLE001
            with _LIQ_LOCK:
                st["status"][venue].update(connected=False, error=str(exc)[:120])
        finally:
            try:
                if ws:
                    ws["sock"].close()
            except Exception:  # noqa: BLE001
                pass
        time.sleep(backoff)
        backoff = min(300, backoff * 2)


def _liq_flusher() -> None:
    while True:
        time.sleep(300)
        try:
            liq_flush()
        except Exception:  # noqa: BLE001
            pass


def start_liq_collector() -> None:
    if not LIQ_COLLECT:
        return
    for v in LIQ_VENUES:
        threading.Thread(target=_liq_run, args=(v,), name="liq-" + v, daemon=True).start()
    threading.Thread(target=_liq_flusher, name="liq-flush", daemon=True).start()


# ── three-venue open interest for /v1/liquidation-levels ──
def _oi_bybit(coin: str) -> Dict[int, float]:
    d = _http_get_json("https://api.bybit.com/v5/market/open-interest?category=linear&symbol={}USDT&intervalTime=4h"
                       "&limit=200".format(coin), timeout=10)
    return {int(r["timestamp"]): float(r["openInterest"]) for r in ((d.get("result") or {}).get("list") or [])}


def _oi_okx(coin: str) -> Dict[int, float]:
    d = _http_get_json("https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-history?instId={}-USDT-SWAP"
                       "&period=4H&limit=180".format(coin), timeout=10)
    return {int(r[0]): float(r[3]) for r in (d.get("data") or []) if len(r) > 3}


def venue_bars(bars: List[Dict[str, float]], oi: Dict[int, float], coins: bool = False) -> List[Dict[str, float]]:
    """Re-key another venue's 4h OI on our Binance price bars (nearest timestamp within 1 h). coins=True: OI is in
    coins and is valued at the bar close."""
    if not oi:
        return []
    keys = sorted(oi)
    out = []
    import bisect
    for b in bars:
        i = bisect.bisect_left(keys, b["ts"])
        best = min((k for k in keys[max(0, i - 1):i + 1]), key=lambda k: abs(k - b["ts"]), default=None)
        if best is None or abs(best - b["ts"]) > 3600 * 1000:
            continue
        v = oi[best] * (b["close"] if coins else 1.0)
        out.append(dict(b, oi_usd=v))
    return out


# ─────────────────────────────────────────────────────────────
# 3.69.0 BLS RELEASE DATES (CPI, jobs): the official iCalendar file https://www.bls.gov/schedule/news_release/bls.ics
# (US government work). BLS asks automated clients to identify themselves with a contact address in the User-Agent;
# the address is env BLS_CONTACT, else DATA_DIR/bls_contact.txt, else LEGAL_SUPPORT_EMAIL (the support alias already
# published on our legal pages; the person approved it for BLS on 2026-12-11). Fetched at most once a day and cached
# in DATA_DIR/bls-schedule.json (format checked 2026-12-11: VEVENT DTSTART;TZID=US-Eastern:YYYYMMDDTHHMMSS + SUMMARY).
# ─────────────────────────────────────────────────────────────
BLS_ICS_URL = "https://www.bls.gov/schedule/news_release/bls.ics"
BLS_CACHE_PATH = os.path.join(DATA_DIR, "bls-schedule.json")
BLS_IMPACT = {"Consumer Price Index": "high", "Employment Situation": "high", "Producer Price Index": "medium",
              "Job Openings and Labor Turnover Survey": "medium", "Employment Cost Index": "medium",
              "Productivity and Costs": "low", "U.S. Import and Export Price Indexes": "low"}


def bls_contact() -> str:
    c = os.getenv("BLS_CONTACT", "").strip()
    if not c:
        try:
            with open(os.path.join(DATA_DIR, "bls_contact.txt")) as fh:
                c = fh.read().strip()
        except OSError:
            c = ""
    c = c or LEGAL_SUPPORT_EMAIL  # the public support alias already on our legal pages; approved for BLS 2026-12-11
    return c if re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", c or "") else ""


def parse_bls_ics(text: str) -> List[Dict[str, Any]]:
    t = re.sub(r"\r?\n[ \t]", "", text.replace("\r\n", "\n"))  # unfold lines (RFC 5545)
    out = []
    for blk in re.findall(r"BEGIN:VEVENT\n(.*?)END:VEVENT", t, flags=re.S):
        dm = re.search(r"^DTSTART(;TZID=[^:]+)?:(\d{8})T(\d{2})(\d{2})", blk, flags=re.M)
        sm = re.search(r"^SUMMARY:(.*)$", blk, flags=re.M)
        if not dm or not sm:
            continue
        title = sm.group(1).strip().replace("\\,", ",")
        imp = BLS_IMPACT.get(title)
        if not imp:
            continue
        d = dm.group(2)
        y, mo, day, hh, mi = int(d[:4]), int(d[4:6]), int(d[6:8]), int(dm.group(3)), int(dm.group(4))
        ts = et_to_utc_ts(y, mo, day, hh, mi) if dm.group(1) else calendar.timegm((y, mo, day, hh, mi, 0))
        out.append({"event": title if title.startswith("U.S.") else "US " + title, "category": "macro_bls", "ts": ts, "impact": imp, "time_known": True,
                    "source": "bls.gov release schedule"})
    out.sort(key=lambda e: e["ts"])
    return out


def bls_events(now_ts: int, fetch: Optional[Callable[[str, str], str]] = None,
               path: Optional[str] = None) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """(events, note). Uses the daily cache; refetches once a day when a contact address is configured."""
    path = path or BLS_CACHE_PATH
    cache = _load_json(path)
    contact = bls_contact() if fetch is None else "test@example.org"
    if contact and now_ts - int(cache.get("fetched") or 0) >= 86400:
        def get(url: str, ua: str) -> str:
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "text/calendar"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.read().decode("utf-8", "replace")
        try:
            evs = parse_bls_ics((fetch or get)(BLS_ICS_URL, "AgentDataDesk-calendar/{} (contact: {})".format(VERSION, contact)))
            if evs:
                cache = {"fetched": now_ts, "events": evs}
                _save_json(path, cache)
        except Exception as exc:  # noqa: BLE001
            cache["last_error"] = str(exc)[:120]
            cache["fetched"] = int(cache.get("fetched") or 0)
    evs = [e for e in (cache.get("events") or []) if e["ts"] > now_ts - 3600]
    if not cache.get("events"):
        return [], "no BLS contact address configured" if not contact else (cache.get("last_error") or "no BLS data yet")
    last = max(e["ts"] for e in cache["events"])
    return evs, None if last > now_ts + 14 * 86400 else "BLS has not yet published dates beyond {}".format(
        time.strftime("%Y-%m-%d", time.gmtime(last)))


# ─────────────────────────────────────────────────────────────
# 3.67.0 MACRO CALENDAR (/v1/macro-calendar): the Federal Reserve Board's own monthly calendar pages
# (federalreserve.gov/newsevents/<year>-<month>.htm, public domain US government work, plain HTML, no key): FOMC
# meetings and minutes, speeches and testimony by Board members, Beige Book, Board meetings, statistical releases.
# Times are US Eastern. BLS (CPI, jobs) is not included: bls.gov refuses automated clients without a contact address.
# ─────────────────────────────────────────────────────────────
FED_CAL_INDEX = "https://www.federalreserve.gov/newsevents/calendar.htm"
_FED_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
               "november", "december"]
FED_SKIP_RELEASES = ("CP - Commercial Paper", "H.15", "H.10", "G.5 ", "G.20", "H.4.1", "H.8", "H.6")


def _fed_impact(section: str, title: str) -> Optional[str]:
    t = title.lower()
    if section.startswith("fomc"):
        if "press conference" in t:
            return None  # folded into the meeting
        return "high" if "meeting" in t else "medium"
    if section in ("speeches", "testimony", "discussion"):
        if re.search(r"\bchair\b", t) and "vice chair" not in t:
            return "high" if section == "testimony" else "medium"
        if "vice chair" in t:
            return "medium" if "supervision" not in t else "low"
        return "low"
    if "beige book" in t:
        return "medium"
    if section == "statistical releases":
        if any(t.startswith(s.lower()) for s in FED_SKIP_RELEASES):
            return None
        return "low"
    if section == "other" and "holiday" in t:
        return None
    return "low"


def parse_fed_month(html_text: str, year: int, month: int) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    body = html_text[html_text.find("cal-nojs"):] if "cal-nojs" in html_text else html_text
    parts = re.split(r'<div class="row cal-nojs__rowTitle">\s*<h4[^>]*>([^<]+)</h4>', body)
    for i in range(1, len(parts) - 1, 2):
        section = _html.unescape(parts[i]).strip().lower()
        for blk in re.findall(r'<div class="panel-body">(.*?)(?=<div class="panel-body">|$)', parts[i + 1], flags=re.S):
            cols = re.findall(r'<div class="col-xs-(\d+)">(.*?)</div>', blk, flags=re.S)
            if len(cols) < 3:
                continue
            ps = lambda c: [_html.unescape(re.sub(r"<[^>]+>", "", p)).strip()
                            for p in re.findall(r"<p[^>]*>(.*?)</p>", c, flags=re.S)]
            tcol, dcol, days = ps(cols[0][1]), ps(cols[1][1]), ps(cols[2][1])
            dcol = [d for d in dcol if d and d.lower() != "watch live"]
            if not dcol or not days:
                continue
            title = dcol[0]
            imp = _fed_impact(section, title)
            if imp is None:
                continue
            tm = re.match(r"(\d{1,2}):(\d{2})\s*([ap])\.m\.", (tcol or [""])[0])
            hh, mm, known = 12, 0, False
            if tm:
                hh, mm, known = int(tm.group(1)) % 12 + (12 if tm.group(3) == "p" else 0), int(tm.group(2)), True
            for d in re.findall(r"\d{1,2}", days[0]):
                day = int(d)
                if not 1 <= day <= 31:
                    continue
                try:
                    ts = et_to_utc_ts(year, month, day, hh, mm)
                except Exception:  # noqa: BLE001
                    continue
                if "fomc meeting" in title.lower():
                    ts = et_to_utc_ts(year, month, day, 14, 0)
                    known = True
                out.append({"event": title if "fomc meeting" not in title.lower() else "FOMC rate decision",
                            "category": "fed_" + section.replace(" ", "_"), "ts": ts, "impact": imp,
                            "time_known": known, "detail": "; ".join(dcol[1:3])[:160] or None,
                            "source": "federalreserve.gov calendar"})
    return out


def fed_calendar_events(now_ts: int, fetch: Optional[Callable[[str], str]] = None) -> List[Dict[str, Any]]:
    def get(url: str) -> str:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=12) as resp:
            return resp.read().decode("utf-8-sig", "replace")
    fetch = fetch or get
    idx = fetch(FED_CAL_INDEX)
    links = dict()
    for href in re.findall(r'href="(/newsevents/(\d{4})-([a-z0-9]+)\.htm)"', idx):
        y, mname = int(href[1]), href[2]
        mo = _FED_MONTHS.index(mname) + 1 if mname in _FED_MONTHS else (int(mname) if mname.isdigit() else 0)
        if 1 <= mo <= 12:
            links[(y, mo)] = "https://www.federalreserve.gov" + href[0]
    t = time.gmtime(now_ts)
    want = [(t.tm_year, t.tm_mon), (t.tm_year + (t.tm_mon == 12), t.tm_mon % 12 + 1)]
    ev: List[Dict[str, Any]] = []
    for ym in want:
        if ym in links:
            try:
                ev.extend(parse_fed_month(fetch(links[ym]), ym[0], ym[1]))
            except Exception:  # noqa: BLE001
                continue
    return ev


def build_macro_calendar(days: int = 14) -> Dict[str, Any]:
    now = int(time.time())
    er = _cached("event_risk", 1800, build_event_risk)[0]
    fed = [e for e in (er.get("fed_calendar") or []) + (er.get("bls_calendar") or [])
           if now - 3600 <= e["ts"] <= now + days * 86400]
    fed_ids = {(f["event"], f["ts"]) for f in fed}
    base = [e for e in (er.get("upcoming") or [])
            if now - 3600 <= e["ts"] <= now + days * 86400 and (e["event"], e["ts"]) not in fed_ids
            and not (e.get("category") == "macro" and any(f["event"] == "FOMC rate decision" and abs(f["ts"] - e["ts"])
                                                           < 86400 for f in fed))]
    allev = sorted(fed + base, key=lambda e: e["ts"])
    for e in allev:
        e["hours_until"] = round((e["ts"] - now) / 3600, 1)
        e["utc"] = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(e["ts"]))
    nxt = next((e for e in allev if e["impact"] == "high" and e["ts"] >= now), None)
    if nxt is None:  # beyond the window: still name the next FOMC decision
        nxt = next((dict(e, hours_until=round((e["ts"] - now) / 3600, 1), utc=time.strftime("%Y-%m-%dT%H:%MZ",
                    time.gmtime(e["ts"]))) for e in sorted(er.get("upcoming") or [], key=lambda e: e["ts"])
                    if e["impact"] == "high" and e["ts"] >= now), None)
    return {"feed": "macro_calendar", "window_days": days, "events": allev,
            "next_high_impact": {k: nxt[k] for k in ("event", "utc", "hours_until")} if nxt else None,
            "counts": {i: sum(1 for e in allev if e["impact"] == i) for i in ("high", "medium", "low")},
            "impact_rules": {"high": "FOMC rate decision, Fed Chair testimony, US CPI, US jobs report (Employment "
                             "Situation)", "medium": "FOMC minutes, Chair and Vice Chair speeches, Beige Book, PPI, "
                             "JOLTS, Employment Cost Index, quarterly options expiry",
                             "low": "governor speeches, Fed statistical releases, import prices, productivity, "
                             "monthly options expiry"},
            "not_covered": (["BLS CPI and jobs reports: " + str((er.get("source_errors") or {}).get("bls"))]
                            if not er.get("bls_calendar") else []) + ["BEA GDP and PCE", "token unlocks"],
            "source_errors": er.get("source_errors"),
            "source": "federalreserve.gov calendar pages and bls.gov release schedule (public domain), Deribit expiry rule",
            "note": "A schedule, not a forecast. Times US Eastern converted to UTC; time_known false = no time listed."}


# ─────────────────────────────────────────────────────────────
# 3.67.0 DEFILLAMA OUT OF DECISION PATHS: the regime's stablecoin component (7-day supply change, depegs) uses our
# own on-chain supply total (snapshots of /v1/stablecoin-supply every 6 h, DATA_DIR/stable-supply-history.json) and
# Chainlink peg checks once 6+ days of history exist; DefiLlama stays the fallback until then. The pool check no
# longer falls back to the DefiLlama yields list.
# ─────────────────────────────────────────────────────────────
STABLE_HIST_PATH = os.path.join(DATA_DIR, "stable-supply-history.json")
STABLE_DEPEG_COINS = ("USDC", "USDT", "DAI", "USDE", "USDS")


def stable_supply_snapshot_once(now: Optional[int] = None, path: Optional[str] = None,
                                total: Optional[float] = None, coins: Optional[Dict[str, float]] = None) -> bool:
    now = int(now or time.time())
    db = _load_json(path or STABLE_HIST_PATH)
    pts = [p for p in (db.get("points") or []) if now - p[0] <= 120 * 86400]
    if pts and now - pts[-1][0] < 6 * 3600:
        return False
    if total is None:
        d = _cached("stable_supply", 1800, build_stable_supply)[0]
        if d.get("errors") and len(d["errors"]) > 5:
            return False  # too many failed reads: a partial total would fake an outflow
        total = d["total_native_usd"]
        coins = {k: v.get("native_usd") for k, v in (d.get("coins") or {}).items()}
    pts.append([now, round(total, 0)])
    db["points"] = pts
    db["coins_last"] = coins or {}
    _save_json(path or STABLE_HIST_PATH, db)
    return True


def stables_onchain(now: Optional[int] = None, path: Optional[str] = None,
                    peg: Optional[Callable[[str], Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
    now = int(now or time.time())
    db = _load_json(path or STABLE_HIST_PATH)
    pts = db.get("points") or []
    ok = [p for p in pts if now - p[0] >= 6 * 86400]
    if not pts or not ok:
        return None
    p0 = min(ok, key=lambda p: abs(now - p[0] - 7 * 86400))
    cur = pts[-1]
    if now - cur[0] > 86400 or p0[1] <= 0:
        return None
    chg = round((cur[1] / p0[1] - 1) * 100 * 7 * 86400 / max(1, cur[0] - p0[0]), 3)
    peg = peg or (lambda c: build_peg_check(c, "ethereum"))
    coins = db.get("coins_last") or {}
    alerts = []
    for c in STABLE_DEPEG_COINS:
        try:
            r = peg(c)
        except Exception:  # noqa: BLE001
            continue
        if (r.get("answer") or {}).get("label") == "depeg":
            alerts.append({"symbol": c, "deviation_pct": round((r.get("deviation_bps") or 0) / 100, 3),
                           "supply_usd": coins.get(c) or coins.get(c.capitalize()) or coins.get("USDe" if c == "USDE" else c)})
    return {"feed": "stablecoins", "source": "onchain", "total_supply_usd": cur[1], "change_7d_pct": chg,
            "depeg_alerts": alerts, "basis": "native on-chain supply (Aave-listed chains), 7-day change from our own "
                                             "6-hourly snapshots; depegs from Chainlink feeds on Ethereum"}



def _coin_qbuilder(key: str, ttl: int, builder: Callable[[], Dict]) -> Callable[[Dict[str, str]], Dict]:
    def qb(params: Dict[str, str]) -> Dict:
        full, _ = _cached(key, ttl, builder)
        return filter_by_coin(full, params["coin"]) if params else full
    return qb


FEEDS: List[Dict[str, Any]] = [
    # ── basic ──
    {"path": "/v1/defi", "key": "defi_tvl", "ttl": 180, "tier": "basic", "builder": build_defi_tvl,
     "title": "DeFi TVL: trend, regime, rotation and movers",
     "tags": ["defi tvl", "protocol tvl", "total value locked", "chain tvl", "defi"],
     "description": "DeFi TVL (total value locked) by chain and protocol: total TVL with 1d/7d/30d change, risk_on/neutral/risk_off label, top 15 chains with share, top 10 categories, 5 biggest 7d gainers and losers (TVL over $100M) and top 20 protocols. For chain or sector rotation. Optional ?protocol=aave or ?chain=Base.",
     "validate": validate_defi_params, "qbuilder": build_defi_query,
     "optional_params": {"protocol": "aave", "chain": "Base"},
     "example": {"feed": "defi_tvl",
                 "total": {"total_tvl_usd": 67000000000, "change_7d_pct": -1.0, "regime": "neutral"},
                 "chains": {"Ethereum": {"tvl_usd": 61000000000, "share_pct": 55.2}},
                 "categories": [{"category": "Lending", "tvl_usd": 52000000000, "change_7d_pct": -2.3}],
                 "movers": {"gainers_7d": [{"name": "Example", "change_7d_pct": 18.4}]},
                 "top_protocols": [{"name": "Aave", "tvl_usd": 31000000000, "category": "Lending", "change_7d": 2.4}]}},
    {"path": "/v1/ask", "key": "ask", "ttl": 60, "tier": "premium", "builder": None,
     "title": "Ask one data question, get one compact answer",
     "description": ("One endpoint for ten kinds of data question: one compact answer with source, licence and freshness, so an agent needs one integration instead of ten. "
                     "q=fx USD JPY 100 | tvl aave | chain Base | cve CVE-2021-44228 | package npm lodash 4.17.20 | "
                     "funding BTC | price ETH | energy DE-LU | weather NL | fear-greed. Routes to the right feed by rules; bad input is "
                     "refused before payment, failed lookups are not charged. $0.01; package questions $0.012."),
     "tags": ["ask", "fx", "defi", "security", "crypto"],
     "validate": validate_ask_params, "qbuilder": build_ask, "params": {"q": "fx USD JPY 100"},
     "price_fn": ask_price,
     "example": {"feed": "ask", "question": "fx USD JPY 100", "answer": "100 USD = 15238.1 JPY; 1 USD = 152.381 JPY (ECB 2026-12-03); 7d -0.4%",
                 "routed_to": {"feed": "/v1/fx"}, "licence": "free reuse with source acknowledgement (ECB)",
                 "freshness": {"data_age_sec": 120, "as_of": "2026-12-03"}}},
    {"path": "/v1/home-solar", "key": "home_solar", "ttl": 300, "tier": "basic", "builder": build_home_solar,
     "validate": validate_home_zone, "qbuilder": build_home_solar_query, "optional_params": {"zone": "NL"},
     "title": "Home solar, grid voltage and temperature from real homes (beta)",
     "tags": ["home solar output", "rooftop solar", "netherlands solar", "solar readings", "grid voltage"],
     "description": "Rooftop solar output (W per kWp), grid voltage and outside temperature measured by opt-in homes, per bidding zone in 15-minute buckets for the last 24 hours: median per bucket, number of homes, outlier-cut and signature-checked. For local PV nowcasts, grid congestion and voltage checks. Beta: few homes yet. Optional ?zone=NL.",
     "example": {"feed": "home_solar", "beta": True, "zones": {"NL": {"zone": "NL", "homes_24h": 1,
                 "latest": {"start_utc": "2026-12-08T11:00Z", "homes": 1, "solar_w_per_kwp": 212.0,
                            "voltage_v": 231.4, "temp_c": 6.5}}}}},
    {"path": "/v1/as-of", "key": "as_of", "ttl": 300, "tier": "basic", "builder": None,
     "validate": validate_as_of_params, "qbuilder": build_as_of,
     "params": {"source": "ecb-fx", "at": "2026-12-08T15:00Z"},
     "title": "What did a source say at time T: signed point-in-time record",
     "tags": ["point-in-time", "audit", "archive", "provenance", "backtest"],
     "description": "Point-in-time lookup: what ECB FX rates, CISA KEV or NL day-ahead prices said at a given UTC time, or which NL price forecast we signed before the market published (with its later score). Returns the last signed, hash-chained record at or before that time, the archived body (up to 64 KB) and how to verify it. source=feedtape: the daily copy of all our decision feeds (regime, signal, funding, park=usd...). Backtests without look-ahead. No record = not charged. ?source=ecb-fx&at=2026-12-08T15:00Z",
     "example": {"feed": "as_of", "query": {"source": "ecb-fx", "at": "2026-12-08T15:00:00Z"},
                 "recorded_utc": "2026-12-08T13:05:11Z", "record": {"type": "snapshot", "source": "ecb-fx",
                 "sha256": "9f2c...", "n": 12, "prev": "4ab1...", "h": "c03e...", "sig": "77d0..."},
                 "verify": {"public_key_hex": "1d5a...", "how": "Ed25519 over h; free chain check at /ledger/verify"}}},
    {"path": "/v1/discoverability-checklist", "key": "discoverability", "ttl": 3600, "tier": "bundle",
     "builder": build_discoverability, "no_trial": True,
     "title": "Agent discoverability checklist for x402 endpoints",
     "tags": ["x402 seller guide", "api discoverability checklist", "agent findability", "mcp registry", "llms txt"],
     "description": "Checklist for builders of paid APIs and x402 endpoints who want AI agents to find and reuse them: 12 verified steps (llms.txt, OpenAPI, 402 body, Coinbase Bazaar metadata, official MCP registry, free x402 directories, A2A agent card, skill.md, returning-buyer mechanics, trust, measurement), each with what to do, why, how to check, and a live example. Items 1-3 free at /discoverability. One-off answer.",
     "example": {"title": "Agent discoverability checklist for paid APIs and x402 endpoints", "verified_on": "2026-12-07",
                 "items": [{"n": 1, "title": "llms.txt at the site root", "do": "...", "why": "...", "check": "..."}]}},
    {"path": "/v1/credit", "key": "credit", "ttl": 1, "tier": "bundle", "builder": None,
     "title": "Prepaid credit: $0.60 of calls for $0.50",
     "tags": ["prepaid credit data api", "prepaid api credits", "data credit", "api bundle", "x402 credit"],
     "description": "Prepaid credit for every feed here: pay $0.50 once over x402 and get a bearer token worth $0.60 of calls (20% bonus), valid 180 days. Send Authorization: Bearer <token> on any /v1 feed; each answer deducts that feed's price and shows the remaining balance. Nothing is deducted when an answer fails. For agents that call daily.",
     "example": {"feed": "credit", "token": "adt_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx", "credit_usd": 0.6,
                 "expires_utc": "2027-06-05T18:00Z"}},
    {"path": "/v1/pass", "key": "pass", "ttl": 1, "tier": "bundle", "builder": None,
     "title": "30-day pass: every feed for one payment",
     "tags": ["api pass", "monthly data pass", "unlimited data api", "x402 subscription", "wallet pass"],
     "description": "30-day pass for every data feed here: pay once in USDC over x402 (Base, Polygon, Arbitrum, Avalanche or Solana) and get a bearer token, tied to the paying wallet, valid 30 days. Send Authorization: Bearer <token> on any /v1 feed; nothing more is charged. Fair use up to 1,000 answers a day. Includes watches: POST /alerts with the same token (presets at /alerts/presets) and poll for free; firing costs nothing extra. No account, no card, no auto-renew. Not valid for /v1/ask and one-off guides.",
     "example": {"feed": "pass", "token": "adt_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx", "expires_utc": "2027-01-19T16:00Z",
                 "daily_cap": 1000}},
    {"path": "/v1/event-risk", "key": "event_risk", "ttl": 1800, "tier": "basic", "builder": build_event_risk,
     "title": "Crypto event risk calendar",
     "tags": ["event-calendar", "fomc", "options-expiry", "exploits", "risk"],
     "description": "Crypto event calendar and risk level: next FOMC rate decisions (official Fed calendar, UTC), Deribit monthly and quarterly option expiries, DeFi exploits over $1M in the last 30 days, and normal, elevated or high risk with reasons. Check before opening or resizing positions.",
     "example": {"feed": "event_risk", "risk_level": "elevated", "why": ["FOMC rate decision in 30h"],
                 "next_high_impact": {"event": "FOMC rate decision", "utc": "2026-12-09T19:00Z", "hours_until": 30.0},
                 "upcoming": [{"event": "FOMC rate decision", "utc": "2026-12-09T19:00Z", "impact": "high"}],
                 "recent_exploits_30d": [{"event": "Example exploit", "amount_usd": 12000000, "impact": "medium"}]}},
    {"path": "/v1/nl-energy", "key": "nl_energy", "ttl": 900, "tier": "basic", "builder": build_nl_energy,
     "title": "Dutch hourly electricity prices and cheapest hours",
     "tags": ["electricity-prices", "netherlands", "day-ahead", "energy", "ev-charging"],
     "description": "Electricity prices Netherlands: day-ahead price per hour for today and tomorrow (EUR/kWh, excl. and incl. 21% VAT), current price vs today, cheapest 1-4 hour windows, priciest and negative-price hours. Stroomprijs per uur. Source: Energy-Charts, CC BY 4.0 SMARD. For EV charging, heat pumps and home batteries.",
     "example": {"feed": "nl_energy", "now": {"local": "2026-11-29 17:00 CET", "eur_kwh": 0.2226, "vs_today": "expensive"},
                 "cheapest_windows": [{"hours": 3, "start_local": "2026-11-30 02:00 CET", "avg_eur_kwh": 0.0921}],
                 "tomorrow_published": True}},
    {"path": "/v1/nl-energy-cost", "key": "nl_energy_cost", "ttl": 900, "tier": "basic", "builder": build_nl_energy_cost,
     "title": "Dutch household task cost: now vs cheapest hours",
     "tags": ["ev-charging", "netherlands", "electricity-cost", "smart-home", "energy"],
     "description": "Cheapest time to charge an EV or run appliances in the Netherlands: cost of washing machine, dishwasher, EV charge 10/30 kWh, heat pump boost or home battery on a dynamic contract now, in the cheapest window and the priciest, with the saving. All-in incl. VAT; tax and supplier markup are stated assumptions.",
     "example": {"feed": "nl_energy_cost", "assumptions": {"energy_tax_eur_kwh_ex_vat": 0.09161},
                 "profiles": [{"key": "washing_machine", "start_now": {"cost_eur": 0.55},
                               "cheapest": {"start_local": "2026-11-30 02:00 CET", "cost_eur": 0.32},
                               "saving_vs_now_eur": 0.23}]}},
    {"path": "/v1/nl-today", "key": "nl_today", "ttl": 600, "tier": "basic", "builder": build_nl_today,
     "title": "Netherlands today: power prices, weather warnings, trains",
     "tags": ["netherlands", "weather-warnings", "trains", "electricity-prices", "travel"],
     "description": "Netherlands today in one call: Dutch electricity price and cheapest hours, official weather warnings (KNMI via MeteoAlarm), and NS train disruptions and rail maintenance. For travel, EV charging, heat pumps and day planning in the Netherlands.",
     "example": {"feed": "nl_today", "energy": {"now": {"eur_kwh": 0.21, "vs_today": "expensive"}},
                 "weather_warnings": {"active": 1, "warnings": [{"event": "wind", "level": "Yellow"}]},
                 "trains": {"active": 3, "disruptions": [{"type": "DISRUPTION", "title": "Utrecht - Amersfoort"}]}}},
    {"path": "/v1/eu-energy", "key": "eu_energy", "ttl": 900, "tier": "basic", "builder": build_eu_energy,
     "title": "EU day-ahead electricity prices by country",
     "validate": validate_eu_energy_params, "qbuilder": build_eu_energy_query, "optional_params": {"zone": "DE-LU"},
     "tags": ["day-ahead power price germany", "europe electricity prices", "day ahead power price", "electricity price", "energy prices"],
     "description": "Electricity prices Europe, including Germany: day-ahead wholesale prices for 20 bidding zones (NL, BE, DE-LU, FR, AT, Nordics, Iberia, PL, CZ, IT-North and more): now, today average, min and max, negative-price slots, cheapest 3-hour block ahead, cheapest and priciest zones now. Optional ?zone=DE-LU (or NL, FR, NO2) adds every price slot ahead as {start, end, value}, ready for evcc or Home Assistant.",
     "example": {"feed": "eu_energy", "zones": {"DE-LU": {"now_eur_kwh": 0.168, "cheapest_3h_avg_eur_kwh": 0.081}},
                 "cheapest_now": ["NO2", "SE3", "FR"], "spread_now_eur_kwh": 0.15}},
    {"path": "/v1/eu-warnings", "key": "eu_warnings", "ttl": 1800, "tier": "basic", "builder": build_eu_warnings,
     "title": "European weather warnings by country",
     "validate": validate_eu_warnings_params, "qbuilder": build_eu_warnings_query, "optional_params": {"country": "NL"},
     "tags": ["weather-warnings", "europe", "meteoalarm", "alerts", "travel"],
     "description": "Weather warnings Europe: active official yellow, orange and red alerts for 16 European countries from MeteoAlarm, with count, highest level, event types and top warnings per country with onset and expiry in UTC. For travel, logistics, energy and event risk. Optional ?country=NL (or DE, FR).",
     "example": {"feed": "eu_warnings", "countries": {"germany": {"active_warnings": 26, "highest_level": "yellow",
                                                                   "events": ["frost", "near gale"]}}}},
    {"path": "/v1/ns-trains", "key": "ns_trains", "ttl": 180, "tier": "basic", "builder": build_ns_trains,
     "title": "Dutch rail disruptions (NS)",
     "tags": ["trains", "netherlands", "ns", "disruptions", "travel"],
     "description": "Dutch train disruptions today: active disruptions, maintenance and calamities on the Netherlands rail network (NS), with type, title, start and end, impact, expected duration and affected stations. For travel planning.",
     "example": {"feed": "ns_trains", "active": 3, "by_type": {"DISRUPTION": 1, "MAINTENANCE": 2}}},
    {"path": "/v1/fx", "key": "fx", "ttl": 1800, "tier": "basic", "builder": lambda: build_fx_query({}),
     "title": "Currency exchange rates (ECB): any pair, change and 90-day range",
     "description": ("Official ECB euro reference exchange rates for about 30 fiat currencies. ?from=USD&to=JPY "
                     "gives one currency pair (cross rates via EUR) with inverse, 1d/7d/30d change and 90-day "
                     "low/high; add &amount=100 to convert. No query: all rates vs EUR with 1d change. Forex/FX "
                     "conversion for pricing, invoicing and payouts."),
     "tags": ["currency conversion", "exchange rates", "ecb exchange rates", "forex", "convert currency"],
     "validate": validate_fx_params, "qbuilder": build_fx_query,
     "optional_params": {"from": "USD", "to": "EUR", "amount": "100"},
     "example": {"feed": "fx", "from": "USD", "to": "EUR", "date": "2026-12-02", "rate": 0.9126,
                 "inverse": 1.0957, "change_7d_pct": -0.41, "range_90d": {"low": 0.89, "high": 0.94}}},
    {"path": "/v1/payments", "key": "payments", "ttl": 300, "tier": "basic", "builder": build_payments,
     "title": "Can I pay now? Payment status, euro FX and settlement days",
     "tags": ["sepa", "bank-holidays", "exchange-rates", "payment-status", "euro"],
     "description": "Is today a euro settlement day or bank holiday? TARGET2/SEPA status with next settlement days, ECB euro exchange rates for 29 currencies, and live status and open incidents of payment providers Mollie and SumUp. Use before checkout, payouts or transfers in Europe.",
     "example": {"feed": "payments", "summary": "all checked providers report normal",
                 "providers": {"Mollie": {"ok": True, "status": "up"}},
                 "fx_eur": {"date": "2026-11-27", "rates": {"USD": 1.0957}},
                 "settlement": {"today_is_settlement_day": False, "next_settlement_days": ["2026-11-30"]}}},
    {"path": "/v1/signal", "key": "market_signal", "ttl": 45, "tier": "basic", "builder": build_market_signal,
     "title": "Crypto market signal",
     "tags": ["crypto-prices", "momentum", "volume", "market-cap", "breadth"],
     "description": "Crypto price, volume, market cap and momentum (1h/24h/7d/30d) for 12 major cryptocurrencies, with distance from all-time high, position in the 24h range, volume to market cap turnover and market breadth. One-call snapshot of large-cap crypto momentum.",
     "example": {"feed": "market_signal", "assets": {"BTC": {"usd": 91234.5, "change_24h_pct": 1.8,
                 "change_7d_pct": -3.2, "pct_from_ath": -27.6, "range_position_24h": 0.71, "volume_to_mcap": 0.021}},
                 "breadth": {"up_24h": 9, "down_24h": 3, "avg_change_24h_pct": 1.1}}},
    {"path": "/v1/funding", "key": "funding_rates", "ttl": 60, "tier": "basic", "builder": build_funding_rates,
     "title": "Binance perpetual funding rates",
     "tags": ["funding-rate", "perpetuals", "binance", "basis", "derivatives"],
     "description": "Funding rate for crypto perpetual futures: Binance USDT-margined perp funding rates for 15 major pairs, interval-correct annualized, with mark price, index price and basis in bps, sorted by most extreme. Answers which pairs have extreme funding, whether longs or shorts are crowded, and helps size a funding carry trade.",
     "example": {"feed": "funding_rates", "rates": {"SOLUSDT": {"funding_rate": 0.00031, "funding_interval_h": 4,
                 "annualized_pct": 67.89, "basis_bps": 4.1}}}},
    {"path": "/v1/fear-greed", "key": "fear_greed", "ttl": 300, "tier": "basic", "builder": build_fear_greed,
     "title": "Crypto Fear & Greed index",
     "tags": ["fear-and-greed", "sentiment", "crypto", "market-regime", "index"],
     "description": "Fear and Greed Index for crypto (0-100): current market sentiment value, regime label from extreme_fear to extreme_greed, 1-day change, 7-day average and 7-day history. Use as a sentiment or regime filter before opening risk.",
     "example": {"feed": "fear_greed", "value": 22, "classification": "Extreme Fear", "regime": "extreme_fear",
                 "change_1d": -8, "avg_7d": 31.4}},
    {"path": "/v1/global", "key": "global_market", "ttl": 90, "tier": "basic", "builder": build_global_market,
     "title": "Global crypto market",
     "tags": ["market-cap", "btc-dominance", "crypto", "volume", "market-overview"],
     "description": "Total crypto market cap and Bitcoin dominance: total market cap, 24h volume, BTC, ETH and stablecoin dominance and 24h market cap change. For the overall market backdrop or a dominance-based regime input.",
     "example": {"feed": "global_market", "total_market_cap_usd": 3.1e12, "btc_dominance_pct": 58.1,
                 "stablecoin_dominance_pct": 7.9, "market_cap_change_24h_pct": 0.9}},
    {"path": "/v1/gas-pulse", "key": "gas_pulse", "ttl": 25, "tier": "basic", "builder": build_gas_pulse,
     "title": "Ethereum, Base and Sui gas",
     "tags": ["gas-price", "ethereum", "base", "sui", "eip-1559"],
     "description": "Gas price now on Ethereum and Base: gas price, next EIP-1559 base fee, low/medium/high priority fees and block utilization, plus the Sui reference gas price. For timing or pricing onchain transactions.",
     "example": {"feed": "gas_pulse", "evm": {"latest_block": 23812345, "gas_price_gwei": 0.82,
                 "next_base_fee_gwei": 0.61, "priority_fee_medium_gwei": 0.05}, "base": {"gas_price_gwei": 0.006}}},
    {"path": "/v1/btc-network", "key": "btc_network", "ttl": 60, "tier": "basic", "builder": build_btc_network,
     "title": "Bitcoin fees and mempool",
     "tags": ["bitcoin", "fees", "mempool", "hashrate", "difficulty"],
     "description": "Bitcoin fees and mempool: fee tiers in sat/vB from fastest to economy, mempool size and blocks needed to clear it, next difficulty adjustment estimate and network hashrate. For choosing a BTC fee rate or monitoring congestion.",
     "example": {"feed": "btc_network", "fees_sat_vb": {"fastest": 6, "half_hour": 4, "economy": 2},
                 "mempool": {"tx_count": 21000, "blocks_to_clear": 12.4},
                 "difficulty": {"estimated_change_pct": 1.3}, "hashrate_ehs": 1012.5}},
    {"path": "/v1/trending", "key": "trending", "ttl": 300, "tier": "basic", "builder": build_trending,
     "title": "Trending coins and categories",
     "tags": ["trending", "coins", "coingecko", "narratives", "crypto"],
     "description": "Trending coins right now: the most-searched cryptocurrencies on CoinGecko with price and 24h change, plus the hottest categories by market cap change. For spotting narratives and retail attention.",
     "example": {"feed": "trending", "coins": [{"symbol": "HYPE", "market_cap_rank": 14, "change_24h_pct": 8.2}],
                 "categories": [{"name": "AI Agents", "market_cap_change_24h_pct": 6.1}]}},
    {"path": "/v1/lighter-markets", "key": "lighter_markets", "ttl": 60, "tier": "basic",
     "builder": build_lighter_markets,
     "title": "Lighter perp DEX markets (crypto + US stocks)",
     "tags": ["lighter", "perp-dex", "perpetuals", "open-interest", "stock-perps"],
     "description": "Lighter perp DEX markets: every active perpetual on the zero-fee zk exchange, including US stock, ETF and index perps, with mark and index price, 24h change, high, low, volume, trades, open interest, max leverage and fees, sorted by volume.",
     "example": {"feed": "lighter_markets", "markets": 180, "all": [{"symbol": "ETH", "mark_price": 3120.4,
                 "change_24h_pct": -2.1, "volume_24h_usd": 410000000, "open_interest_usd": 260000000,
                 "max_leverage": 50.0, "taker_fee_pct": 0.0}]}},
    # ── premium ──
    {"path": "/v1/lighter-funding", "key": "lighter_funding", "ttl": 120, "tier": "premium",
     "builder": build_lighter_funding,
     "title": "Lighter vs Binance/Bybit/Hyperliquid funding",
     "tags": ["funding-rate", "lighter", "hyperliquid", "cross-exchange", "perpetuals"],
     "description": "Compare funding rates across exchanges: 200+ crypto and US stock perps on Lighter, Binance, Bybit and Hyperliquid on one 8h basis and annualized, with cross-venue spread, cheapest venue to be long and richest to be short. For delta-neutral funding screens.",
     "example": {"feed": "lighter_funding", "top_spreads": [{"symbol": "ETH", "annualized_pct": {"lighter": -53.4,
                 "binance": -20.0, "hyperliquid": -44.0}, "spread_annualized_pct": 33.4,
                 "cheapest_long_on": "lighter", "richest_short_on": "binance"}]}},
    {"path": "/v1/lighter-depth", "key": "lighter_depth", "ttl": 60, "tier": "premium", "builder": build_lighter_depth,
     "title": "Execution quality: order-book depth and slippage",
     "tags": ["order-book", "slippage", "liquidity", "lighter", "perpetuals"],
     "description": "Order book depth and slippage on perps: spread, depth within 10 and 50 bps and estimated slippage for $100 to $5,000 market orders on the 10 most traded Lighter perps, compared with Hyperliquid where the coin trades there. Indicative, not a guaranteed fill.",
     "example": {"feed": "lighter_depth", "notionals_usd": [100, 500, 1000, 5000],
                 "markets": [{"symbol": "ETH", "lighter": {"spread_bps": 0.3, "slippage_bps": {"1000": {"buy": 0.2, "sell": 0.3}}},
                              "hyperliquid": {"spread_bps": 0.2}, "cheaper_for_1000_usd_roundtrip_half": "hyperliquid"}]}},
    {"path": "/v1/crowding", "key": "crowding", "ttl": 120, "tier": "premium", "builder": build_crowding,
     "title": "Crowding score for major perps",
     "tags": ["crowding", "long-short-ratio", "funding-rate", "open-interest", "perpetuals"],
     "description": "Is the long or short side crowded? Crowding score from -100 to +100 for BTC, ETH, SOL, XRP, DOGE and SUI from funding on Binance, Lighter, Bybit and Hyperliquid, long/short ratios and open interest build, with every input and missing input listed. Descriptive, not a backtested signal or prediction.",
     "example": {"feed": "crowding", "assets": {"ETH": {"score": 42.1, "label": "lean_long",
                 "components": {"funding": 0.31, "retail_long_short": 0.52, "top_trader_long_short": 0.2},
                 "missing": []}}, "summary": {"mean_score": 18.0, "highest_score_asset": "DOGE", "lowest_score_asset": "BTC"}}},
    {"path": "/v1/funding-arb", "key": "funding_arb", "ttl": 60, "tier": "premium", "builder": build_funding_arb,
     "title": "Cross-exchange funding arbitrage",
     "tags": ["funding-arbitrage", "funding-rate", "delta-neutral", "perpetuals", "hyperliquid"],
     "description": "Funding rate arbitrage screen: perp funding for 15 majors on Binance, Bybit and Hyperliquid, annualized per venue interval, with cross-venue spread, cheapest venue to be long, richest venue to be short and open interest.",
     "example": {"feed": "funding_arb", "top_opportunities": [{"asset": "ETH", "spread_annualized_pct": 21.4,
                 "long_on": "hyperliquid", "short_on": "bybit"}],
                 "assets": {"BTC": {"avg_annualized_pct": 9.8, "spread_annualized_pct": 4.2,
                                    "open_interest_usd_tracked": 12400000000}}}},
    {"path": "/v1/positioning", "key": "positioning", "ttl": 120, "tier": "premium", "builder": build_positioning,
     "title": "Derivatives positioning",
     "tags": ["long-short-ratio", "open-interest", "positioning", "futures", "binance"],
     "description": "Long short ratio and open interest: Binance futures positioning for BTC, ETH, SOL, XRP, DOGE and SUI, all accounts vs top traders, 1h taker buy/sell ratio, 24h open interest change without price effect, and a leverage_building or deleveraging flag. For squeeze risk.",
     "example": {"feed": "positioning", "assets": {"BTC": {"global_long_short_ratio": 2.1,
                 "top_trader_long_short_ratio": 1.4, "taker_bias": "sell", "oi_change_24h_pct": 4.4,
                 "oi_contracts_change_24h_pct": 6.0, "oi_signal": "leverage_building"}}}},
    {"path": "/v1/stablecoins", "key": "stablecoins", "ttl": 600, "tier": "premium", "builder": build_stablecoins,
     "validate": validate_stablecoin_params, "qbuilder": build_stablecoins_query, "price_fn": stablecoins_price,
     "optional_params": {"coin": "USDC", "chain": "ethereum"},
     "title": "Stablecoin supply flows and depegs",
     "tags": ["stablecoins", "supply", "depeg", "flows", "liquidity"],
     "description": "Stablecoin supply, flows and depeg alerts: total USD stablecoin supply with 1d/7d/30d change, top 12 issuers with their own flows, and alerts for coins over $100M trading more than 0.5% off peg. ?coin=USDC&chain=ethereum|base|arbitrum: on-chain peg check (Chainlink), deviation in bps vs USD or EUR peg, ok/watch/depeg/unknown label ($0.01). ?view=chains: on-chain supply by chain and coin, native vs bridged, no double counting ($0.01).",
     "example": {"feed": "stablecoins", "total_supply_usd": 312000000000, "change_7d_pct": 0.84,
                 "top": [{"symbol": "USDT", "supply_usd": 184000000000, "change_7d_pct": 0.6}], "depeg_alerts": []}},
    {"path": "/v1/dex-volume", "key": "dex_volume", "ttl": 600, "tier": "premium", "builder": build_dex_volume,
     "title": "DEX volume",
     "tags": ["dex-volume", "dex", "onchain", "market-share", "defi"],
     "description": "DEX volume: total decentralized exchange trading volume for 24h and 7d with 1d/7d/30d change and the top 12 DEXs by market share and growth. For measuring onchain activity and which venues are gaining.",
     "example": {"feed": "dex_volume", "total_24h_usd": 21000000000, "change_7d_pct": -2.1,
                 "top_protocols": [{"name": "Uniswap", "volume_24h_usd": 4100000000, "share_pct": 19.5}]}},
    {"path": "/v1/fees", "key": "fees_revenue", "ttl": 900, "tier": "premium", "builder": build_fees_revenue,
     "title": "Protocol fees and revenue",
     "tags": ["defi fees revenue", "protocol revenue", "protocol fees", "take rate", "defi fundamentals"],
     "description": "Protocol fees and revenue: top 15 crypto protocols by 24h fees paid by users, 24h revenue kept by the protocol, take rate (revenue/fees) and 7d change. For fundamental token screening and comparing protocol cash flows.",
     "example": {"feed": "fees_revenue", "top_protocols": [{"name": "Tether", "fees_24h_usd": 21000000,
                 "revenue_24h_usd": 21000000, "take_rate_pct": 100.0}]}},
    {"path": "/v1/yields", "key": "yields", "ttl": 900, "tier": "premium", "builder": build_yields, "heavy": True,
     "validate": validate_yields_params, "qbuilder": build_yields_query, "price_fn": yields_price,
     "optional_params": {"protocol": "aave", "chain": "base"},
     "title": "Stablecoin yields",
     "tags": ["yield apy", "stablecoin yield", "defi pool apy", "lending apy", "crypto interest rates"],
     "description": "Stablecoin yield and best APY in DeFi: top yields in $10M+ pools, spike flag ($0.005). ?park=usd: where to park dollars now: lending, savings tokens (sUSDS, sUSDe, Spark, Maple) and LLP/HLP vaults, risk-adjusted ($0.02). ?asset=USDC[&side=borrow]: best safe market to lend or borrow ($0.01). ?protocol=aave&chain=&asset= (22 Aave markets), compound or morpho&market=: on-chain lending safety label ($0.01). ?pool=ETH-USDC[&range=10]: on-chain fee APR vs IL ($0.02).",
     "example": {"feed": "yields", "top_sustained_stablecoin_yields": [{"project": "aave-v3", "chain": "Ethereum",
                 "symbol": "USDC", "tvl_usd": 500000000, "apy": 5.1, "apy_mean_30d": 4.8, "spike": False}]}},
    # ── bundle ──
    {"path": "/v1/token-risk", "key": "token_risk", "ttl": 3600, "tier": "premium",
     "builder": lambda: build_token_risk("base", "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"),
     "validate": validate_token_risk, "qbuilder": build_token_risk_query,
     "params": {"token": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", "chain": "base"},
     "title": "Token risk flags from chain state",
     "tags": ["token risk", "rug check", "honeypot flags", "token security", "contract owner"],
     "description": "Token risk flags for any EVM token, read from chain state: ?token=0x...&chain=base (Ethereum, Base, Arbitrum, Polygon, BNB and 17 more). Contract code present, upgradeable proxy (EIP-1967, minimal proxy), owner and whether renounced, and privileged functions in the code: mint, pause, blacklist, fee change, tx limit, trading switch. Lists what is NOT checked (tax simulation, holders, LP lock). Flags only; for a decision use /v1/token-verdict. $0.01.",
     "example": {"feed": "token_risk", "chain": "base", "flags": ["upgradeable_proxy", "can_mint", "can_pause",
                 "has_blacklist"], "ownership": {"renounced": False}, "answer": {"flag_count": 4}}},
    {"path": "/v1/verdict", "key": "verdict", "ttl": 900, "tier": "premium",
     "builder": lambda: build_verdict_token("base", "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"), "heavy": True,
     "validate": validate_verdict, "qbuilder": build_verdict_query, "price_fn": verdict_price,
     "params": {"token": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", "chain": "base"},
     "optional_params": {},
     "title": "Token and pool verdict in four dimensions",
     "tags": ["token verdict", "token risk", "pool verdict", "lp risk", "defi risk"],
     "description": "One decision instead of five calls. ?token=0x...&chain=base ($0.02) or ?pool=ETH-USDC ($0.05): AVOID, CAUTION, INSUFFICIENT_DATA or NO_MATERIAL_RED_FLAGS_DETECTED plus four dimensions (contract, trading, liquidity, economic), confidence and a not_checked list. Direct on-chain reads only; pools add fee APR vs expected impermanent loss. Not advice.",
     "example": {"feed": "verdict", "query": {"token": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", "chain": "base"},
                 "answer": {"subject": "token", "symbol": "USDC", "decision": "NO_MATERIAL_RED_FLAGS_DETECTED", "confidence": 0.8,
                            "reason": "no material red flags in the checks run; context: admin powers: upgradeable_proxy, can_pause"},
                 "dimensions": {"contract": {"level": "elevated"}, "trading": {"level": "low"}, "liquidity": {"level": "low"},
                                "economic": {"level": "n/a"}}}},
    {"path": "/v1/token-check", "key": "token_check", "ttl": 300, "tier": "premium", "heavy": True,
     "builder": lambda: build_token_check({"token": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", "chain": "base"}),
     "validate": validate_token_risk, "qbuilder": build_token_check,
     "params": {"token": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", "chain": "base"},
     "title": "Token quick check before a trade",
     "tags": ["honeypot flags", "token risk check", "pre-trade token check", "rug check", "token safety check"],
     "description": "Quick pre-trade token check, $0.005: ?token=0x...&chain=base. Short answer in one call: AVOID, CAUTION, INSUFFICIENT_DATA or NO_MATERIAL_RED_FLAGS_DETECTED, confidence, contract, trading and liquidity levels, liquidity in USD and contract flags. Direct on-chain reads, cached 5 minutes so you can call it before every trade. On Base it also simulates a buy and a sale (honeypot test, real taxes, owner powers). Upgrade: /v1/token-verdict. Not advice.",
     "example": {"feed": "token_check", "answer": {"decision": "CAUTION", "confidence": 0.55,
                 "reason": "liquidity: thin pool depth $8,200 (Uniswap v2)"},
                 "levels": {"contract": "low", "trading": "low", "liquidity": "elevated"}, "liquidity_usd": 8200,
                 "trade_test": {"tested": True, "venue": "Uniswap v2", "buy_ok": True, "sell_ok": True, "buy_tax_pct": 0.0,
                                "sell_tax_pct": 4.0, "round_trip_loss_pct": 4.6, "owner_can_trap_buyers": False}}},
    {"path": "/v1/funding-history", "key": "funding_history", "ttl": 3600, "tier": "premium",
     "builder": lambda: build_funding_history("BTC", 365), "validate": validate_funding_history,
     "qbuilder": lambda p: build_funding_history(p["coin"], int(p["days"])), "optional_params": {"coin": "BTC", "days": "365"},
     "title": "Funding rate history across venues",
     "tags": ["funding rate history", "historical funding", "perp funding", "hyperliquid funding", "binance funding"],
     "description": "Funding rate history, daily, across Binance, Hyperliquid and Lighter for BTC, ETH and SOL, up to 400 days: ?coin=BTC&days=365. Per venue: daily annualised funding, mean, median, share of positive days, latest value and its percentile, plus the mean cross-venue spread. Stored point-in-time (a day is written once complete). For carry backtests and crowding context. $0.01.",
     "example": {"feed": "funding_history", "coin": "BTC", "venues": {"hyperliquid": {"mean_pct": 9.4, "last_pct": 11.0,
                 "last_percentile": 71.0, "series": [{"day": "2026-12-10", "pct": 11.0}]}}}},
    {"path": "/v1/lighter-pool", "key": "lighter_pool", "ttl": 1800, "tier": "premium",
     "builder": lambda: build_lighter_pool(90), "validate": validate_lighter_pool,
     "qbuilder": lambda p: build_lighter_pool(int(p["days"])), "optional_params": {"days": "90"},
     "title": "Lighter LLP pool: APY, risk and daily series",
     "tags": ["lighter llp", "lighter pool apy", "liquidity provider vault", "perp dex vault", "llp yield"],
     "description": "Lighter LLP pool in one call: APY on Lighter's own basis (90-day simple, reconciled with the venue figure), 7/30/90/365-day windows simple and compounded, worst drawdown over all history, Sharpe, BTC correlation, risk-adjusted yield, exit time and the LIT staking requirement, plus the daily return and share price series (?days=90, up to 730). $0.01.",
     "example": {"feed": "lighter_pool", "pool": {"apy_pct": 22.98, "risk": {"max_drawdown_all_pct": 8.94}},
                 "series": [{"day": "2026-12-10", "daily_return_pct": 0.05, "share_price": 0.00128}]}},
    # ── 3.67.0 decision feeds (metadata drafted by local Ministral, buyer phrases corrected by Claude) ──
    {"path": "/v1/eth-staking", "key": "eth_staking", "ttl": 1800, "tier": "premium", "builder": build_eth_staking,
     "heavy": True, "title": "ETH liquid staking compare: stETH, weETH, wBETH",
     "tags": ["eth staking yield", "steth apr", "liquid staking", "weeth", "lst depeg"],
     "description": "Which ETH liquid staking token is best now: wstETH (Lido), weETH (ether.fi) or wBETH (Binance)? Per token, read on-chain: staking APR from exchange-rate growth (7/30/90d, method shown), market price vs fair value in bps (Curve, Uniswap v3), label ok/watch/depeg, exit options (Lido queue size, swap cost; wBETH unwraps only at Binance) and the best pick among tokens on peg. $0.01.",
     "example": {"feed": "eth_staking", "answer": {"best_pick": "wstETH (Lido stETH)", "staking_apr_pct": 2.9, "window": "7d"},
                 "tokens": {"weETH (ether.fi)": {"staking_apr_pct": 3.1, "discount_bps": 12.0, "label": "ok"}}}},
    {"path": "/v1/wallet-health", "key": "wallet_health", "ttl": 60, "tier": "premium",
     "builder": lambda: build_wallet_health(AAVE_MARKETS["ethereum"]["pool"].lower()), "heavy": True,
     "validate": validate_wallet_health, "qbuilder": lambda p: build_wallet_health(p["address"]),
     "params": {"address": AAVE_MARKETS["ethereum"]["pool"].lower()},
     "title": "Aave health factor for any wallet, all chains",
     "tags": ["health factor", "aave liquidation risk", "wallet health", "aave position", "liquidation alert"],
     "description": "Is this wallet close to liquidation on Aave? ?address=0x... reads its Aave V3 positions on all 22 Aave markets on-chain: collateral USD, debt USD, health factor, LTV, liquidation threshold, borrowing power left, collateral fall to liquidation, and a label healthy / caution / at_risk / no_debt, with the worst market first. Stateless: addresses are never stored. $0.01.",
     "example": {"feed": "wallet_health", "answer": {"label": "caution", "worst_market": "base", "health_factor": 1.32,
                 "collateral_fall_to_liquidation_pct": 24.2}, "totals": {"collateral_usd": 15200.0, "debt_usd": 9100.0}}},
    {"path": "/v1/aerodrome-pool", "key": "aerodrome_pool", "ttl": 900, "tier": "premium",
     "builder": lambda: build_aero_pool("ETH-USDC"), "heavy": True, "validate": validate_aero_pool,
     "qbuilder": lambda p: build_aero_pool(p["pool"], float(p["range"]) if p.get("range") else None),
     "optional_params": {"pool": "ETH-USDC", "range": ""},
     "title": "Aerodrome pool: fees vs AERO emissions vs IL",
     "tags": ["aerodrome", "aerodrome apr", "base liquidity pool", "slipstream", "aero emissions"],
     "description": "Should I stake or provide unstaked liquidity in an Aerodrome Slipstream pool on Base? ?pool=ETH-USDC (&range=10 for a +-10% range). Read on-chain: unstaked LP fee APR from fee growth (7/30/90d), staked LP AERO emissions APR from the pool reward rate, staked share, expected 7-day impermanent loss, net 7-day result per option and a verdict stake / provide_unstaked / avoid. $0.02.",
     "example": {"feed": "aerodrome_pool", "staked_emissions_apr_pct": 31.5, "unstaked_fee_apr_windows": {"7d": {"pct": 12.4}},
                 "expected_il_7d_pct": 0.29, "answer": {"label": "stake", "confidence": 0.55}}},
    {"path": "/v1/liquidation-levels", "key": "liquidation_levels", "ttl": 900, "tier": "premium",
     "builder": lambda: build_liquidation_levels("BTC"), "validate": validate_liq_levels,
     "qbuilder": lambda p: build_liquidation_levels(p["coin"]), "optional_params": {"coin": "BTC"},
     "title": "Estimated liquidation levels: BTC, ETH, SOL",
     "tags": ["liquidation levels", "liquidation heatmap", "liquidation clusters", "btc liquidations", "leverage"],
     "description": "Where are the nearest liquidation clusters? ?coin=BTC|ETH|SOL estimates price levels where leveraged longs and shorts would be liquidated, modelled from 30 days of 4h open interest on Binance, Bybit and OKX, prices and the long/short ratio with a stated leverage mix; crossed levels removed. Top clusters below and above with estimated USD and distance %, USD within 5%, imbalance label. An estimate, method shown. $0.01.",
     "example": {"feed": "liquidation_levels", "price": 92000.0, "answer": {"imbalance": "more_long_liquidations_below",
                 "nearest_long_cluster_below": {"price": 89470.0, "distance_pct": -2.75, "est_usd": 410000000}}}},
    {"path": "/v1/liquidations", "key": "liquidations", "ttl": 60, "tier": "premium",
     "builder": lambda: build_liquidations("ALL", "24h"), "validate": validate_liquidations,
     "qbuilder": lambda p: build_liquidations(p["coin"], p["window"]),
     "optional_params": {"coin": "ALL", "window": "24h"},
     "title": "Crypto liquidations: Binance, Bybit, OKX totals",
     "tags": ["liquidations", "crypto liquidations", "long liquidations", "short squeeze", "liquidation volume"],
     "description": "How much got liquidated? ?coin=ALL|BTC|ETH|SOL|XRP|DOGE|BNB&window=1h|4h|24h. Real liquidations recorded live from Binance, Bybit and OKX: long vs short USD, by exchange and coin, count, the 5 largest, vs the 7-day average, a cascade flag and a label longs_flushed / shorts_squeezed / mixed / quiet. Binance is a lower bound (one print per second); coverage per exchange shown. $0.01.",
     "example": {"feed": "liquidations", "answer": {"label": "longs_flushed", "total_usd": 182000000,
                 "long_share_pct": 78.4, "vs_7d_avg_x": 2.1, "cascade": True},
                 "window": {"by_venue": {"bybit": {"long_usd": 71000000, "short_usd": 19000000, "count": 2400}}}}},
    {"path": "/v1/macro-calendar", "key": "macro_calendar", "ttl": 1800, "tier": "premium", "builder": build_macro_calendar,
     "title": "Macro calendar for crypto: Fed events",
     "tags": ["macro calendar", "fomc", "cpi release date", "economic calendar", "jobs report"],
     "description": "What US macro events can move crypto in the next 14 days? From the Federal Reserve's official calendar: FOMC rate decisions and minutes, Fed Chair and governor speeches and testimony, Beige Book, US CPI, jobs report, PPI and JOLTS release dates (BLS), plus BTC/ETH options expiries. Each event: UTC time, impact high/medium/low and hours until, plus the next high-impact event. $0.01.",
     "example": {"feed": "macro_calendar", "next_high_impact": {"event": "FOMC rate decision", "utc": "2027-01-27T19:00Z",
                 "hours_until": 220.0}, "events": [{"event": "Speech - Chair", "impact": "medium", "utc": "2026-12-15T15:00Z"}]}},
    {"path": "/v1/brief", "key": "brief", "ttl": 60, "tier": "bundle", "builder": build_brief,
     "title": "Crypto market brief in one call",
     "tags": ["market brief", "crypto market summary", "market overview", "daily brief", "crypto news"],
     "description": "Crypto market brief in one call, no parameters: market regime label with confidence, BTC and ETH price and 24h/7d change, breadth, cross-venue funding, fear and greed, Ethereum and Base gas, DeFi TVL and top mover, stablecoin supply and depegs, and the next high-impact event. Every component shows its source feed and age; stale parts are dropped and listed, never guessed. $0.01.",
     "example": {"feed": "brief", "headline": "Regime crowded_long; event risk elevated; 8 of 8 components fresh.",
                 "components": {"regime": {"value": "crowded_long", "confidence": 0.62, "source_feed": "/v1/regime",
                                           "age_sec": 30}}, "dropped": {}}},
    {"path": "/v1/regime", "key": "regime", "ttl": 60, "tier": "bundle", "builder": build_regime,
     "validate": validate_coin_params, "qbuilder": build_regime_query, "optional_params": {"coin": "ETH"},
     "title": "Crypto market regime decision: risk-on, risk-off, liquidity stress or crowded",
     "tags": ["risk on risk off crypto", "crypto market regime", "risk on risk off", "market sentiment", "trading signals"],
     "description": "One call instead of nine: crypto market regime label (risk_on, risk_off, neutral, liquidity_stress, crowded_long, crowded_short) with 0-1 confidence, reason, 24-72h horizon and evidence per component (sentiment, momentum, breadth, stablecoin flow and depegs, crowding, cross-venue funding, Lighter depth), each with source and age. Free check whether the label changed: /v1/changed. Optional ?coin=ETH.",
     "example": {"feed": "regime",
                 "decision": {"label": "crowded_long", "confidence": 0.62, "confidence_band": "medium",
                              "reason": "crowding score 66 (>= 60): longs pay up, squeeze-down risk",
                              "action_hint": "Avoid chasing longs; tighten stops, watch for a flush.", "scope": "crypto_market"},
                 "horizon": {"horizon": "24-72h", "valid_for_sec": 3600},
                 "evidence": [{"component": "funding", "value": 34.2, "reading": "BTC funding +34.2% a year across 3 venues",
                               "points_to": "crowded_long", "source_feed": "/v1/funding-arb", "age_sec": 40}],
                 "risk_on_score": 18.4, "regime": "lean_risk_on", "flags": ["crowded_longs"]}},
    {"path": "/v1/security-changes", "key": "security_changes", "ttl": 3600, "tier": "basic",
     "builder": build_security_changes,
     "title": "What changed in security: new exploited CVEs and new critical advisories",
     "tags": ["security", "cve", "cisa-kev", "advisories", "epss"],
     "description": "New exploited vulnerabilities and critical security advisories: CVEs added to CISA KEV in the last 7 days and GitHub-reviewed critical/high advisories of the last 2 days (ecosystem, package, vulnerable range, patched version), with EPSS and patch_now, patch_soon or monitor. Daily patch briefing.",
     "example": {"feed": "security_changes", "kev_added_count": 3, "new_advisory_count": 14,
                 "kev_added": [{"cve": "CVE-2026-12345", "vendor": "Example", "product": "Gateway",
                                "date_added": "2026-11-28", "epss": {"score": 0.41, "percentile": 0.97}}],
                 "new_advisories": [{"id": "GHSA-xxxx-xxxx-xxxx", "cve": "CVE-2026-23456", "severity": "CRITICAL",
                                     "packages": [{"ecosystem": "npm", "name": "example-lib",
                                                   "vulnerable": "< 2.3.1", "patched": "2.3.1"}],
                                     "priority": "patch_soon", "epss": {"score": 0.12}}],
                 "ecosystems": ["npm", "pip"]}},
    {"path": "/v1/cve-risk", "key": "cve_risk", "ttl": 3600, "tier": "basic", "builder": None,
     "validate": validate_cve_params, "qbuilder": build_cve_risk,
     "params": {"cve": "CVE-2021-44228"},
     "title": "CVE exploit status and patch priority",
     "tags": ["cve", "exploited", "cisa-kev", "epss", "patch-priority"],
     "description": "Is this CVE exploited? CVE lookup joining the CISA Known Exploited Vulnerabilities catalog (date added, federal due date, required action, ransomware use) with EPSS exploit probability and percentile, returning patch_now, patch_soon or monitor with the reason. For CVE triage and patch priority.",
     "example": {"feed": "cve_risk", "cve": "CVE-2021-44228", "priority": "patch_now",
                 "why": "listed as actively exploited in CISA KEV", "known_exploited": True,
                 "kev": {"vendor": "Apache", "product": "Log4j2", "date_added": "2021-12-10", "due_date": "2021-12-24",
                         "known_ransomware_use": "Known"},
                 "epss": {"score": 0.94358, "percentile": 0.99967, "date": "2026-11-30"}}},
    {"path": "/v1/package-risk", "key": "package_risk", "ttl": 3600, "tier": "premium", "builder": None,
     "validate": validate_package_params, "qbuilder": build_package_risk,
     "params": {"ecosystem": "npm", "name": "lodash", "version": "4.17.20"},
     "title": "Package version vulnerability check with patch priority",
     "tags": ["npm", "pypi", "vulnerability", "dependencies", "security"],
     "description": "Package vulnerability check: should I upgrade this dependency? For npm, PyPI, Go, Maven, NuGet, RubyGems, crates.io or Packagist name and exact version: GitHub-reviewed advisories, fixed versions and patch_now, patch_soon, monitor or clean, ranked with CISA KEV and EPSS.",
     "example": {"feed": "package_risk", "package": {"ecosystem": "npm", "name": "lodash", "version": "4.17.20"},
                 "verdict": "patch_soon", "advisory_count": 2, "known_exploited_count": 0,
                 "fixed_versions_seen": ["4.17.21"],
                 "advisories": [{"id": "GHSA-35jh-r3h4-6jhm", "severity": "HIGH", "cves": ["CVE-2021-23337"],
                                 "fixed_in": ["4.17.21"], "priority": "patch_soon", "epss_max": 0.12}]}},
    {"path": "/v1/dependency-risk", "key": "dependency_risk", "ttl": 3600, "tier": "bundle", "builder": None,
     "validate": validate_dependency_params, "qbuilder": build_dependency_risk,
     "params": {"packages": "npm:lodash@4.17.20,pypi:requests@2.19.0,maven:org.apache.logging.log4j:log4j-core@2.14.0"},
     "title": "Lockfile check: up to 50 dependencies in one call",
     "tags": ["dependency-scan", "lockfile", "vulnerabilities", "sbom", "security"],
     "description": "Scan a lockfile or dependency list for vulnerabilities: up to 50 packages per call (npm, PyPI, Go, Maven, NuGet, RubyGems, crates.io, Packagist). Per package: patch_now, patch_soon, monitor or clean, fixed versions and 3 most urgent GitHub-reviewed advisories ranked by CISA KEV and EPSS, plus totals.",
     "example": {"feed": "dependency_risk", "overall": "patch_now", "packages_checked": 3,
                 "counts": {"patch_now": 1, "patch_soon": 1, "monitor": 0, "clean": 1},
                 "results": [{"package": {"ecosystem": "Maven", "name": "org.apache.logging.log4j:log4j-core",
                                          "version": "2.14.0"}, "verdict": "patch_now", "fixed_versions_seen": ["2.17.1"],
                              "top": [{"id": "GHSA-jfh8-c2jp-5v3q", "severity": "CRITICAL", "cves": ["CVE-2021-44228"],
                                       "priority": "patch_now"}]}]}},
]

# 3.58.0 findability: Bazaar search ranks one description per URL. Buyer searches ("aave apy", "usdc lending rate",
# "stablecoin peg", "where to park usdc", "impermanent loss") found 8-19 rival listings and none of ours, because these
# answers hid behind /v1/yields and /v1/stablecoins parameters. Each alias is its own URL over the same builders and
# cache keys (no extra upstream calls). Metadata drafted by local Ministral, buyer phrases corrected by Claude.
def _alias_validator(fixed: Dict[str, str], allowed: Dict[str, str], base: Callable) -> Callable:
    def v(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
        q = {k: [x for x in vs] for k, vs in query.items() if k in allowed or k in fixed}
        extra = set(query) - set(q)
        if extra:
            return None, "Unknown parameter(s): " + ", ".join(sorted(extra)) + ". Allowed: " + ", ".join(allowed)
        merged = dict({k: [d] for k, d in allowed.items() if d}, **{k: [d] for k, d in fixed.items()})
        merged.update({k: vs for k, vs in q.items() if vs and vs[0].strip() and k not in fixed})
        return base(merged)
    return v


def _alias_feed(path: str, key: str, title: str, desc: str, fixed: Dict[str, str], allowed: Dict[str, str],
                base_validate: Callable, base_qbuilder: Callable, example: Dict, tags: List[str],
                required: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    val = _alias_validator(fixed, dict(allowed, **(required or {})), base_validate)

    def builder() -> Dict:
        p, err = val({k: [d] for k, d in (required or {}).items()})
        if p is None:
            raise ValueError(err)
        return base_qbuilder(p)
    f = {"path": path, "key": key, "ttl": 600, "tier": "premium", "builder": builder, "heavy": True,
         "validate": val, "qbuilder": base_qbuilder, "title": title, "tags": tags, "description": desc,
         "example": example, "alias_of": "/v1/yields" if base_validate is validate_yields_params else "/v1/stablecoins"}
    if required:
        f["params"] = dict(required)
    opt = {k: d for k, d in allowed.items() if d}
    if opt:
        f["optional_params"] = opt
    return f


ALIAS_FEEDS: List[Dict[str, Any]] = [
    _alias_feed("/v1/lending-rates", "lending_rates", "Best lending and borrowing rates: Aave and Compound, all chains",
                "Lending rates: where to lend or borrow one asset now (USDC default; ?asset=USDT, GHO, WETH, wstETH; "
                "?side=borrow) across all 22 Aave V3 markets and Compound v3, read on-chain. Per market: supply APY, "
                "borrow APY, utilization, withdrawable USD, safe_to_park/caution/withdrawal_risk, frozen/paused. Winner = "
                "best APY among safe markets with $1M+ withdrawable. Every rate: 7/30/90/365d windows, worst drawdown, "
                "risk-adjusted yield, exit time and cost. $0.01.",
                {}, {"asset": "USDC", "side": ""}, validate_yields_params, build_yields_query,
                {"feed": "yields", "asset": "USDC", "side": "supply", "best": {"protocol": "aave", "chain": "base",
                 "supply_apy": 4.9, "label": "safe_to_park", "withdrawable_usd": 41000000}},
                ["lending rates", "usdc lending rate", "aave apy", "borrow rate", "compound"]),
    _alias_feed("/v1/stablecoin-peg", "stablecoin_peg", "Stablecoin peg check on-chain (Chainlink)",
                "Stablecoin peg check: is USDC, USDT, DAI, USDe, USDS, PYUSD, FDUSD, GHO or EURC on peg right now? "
                "?coin=USDC&chain=ethereum|base|arbitrum, read on-chain from Chainlink price feeds. Deviation in bps "
                "vs its USD or EUR peg, feed age, and a label ok / watch (>50 bps) / depeg (>100 bps) / unknown. "
                "Depeg detection for agents holding or accepting stablecoins. $0.01.",
                {}, {"coin": "USDC", "chain": "ethereum"}, validate_stablecoin_params, build_stablecoins_query,
                {"feed": "stablecoin_peg", "coin": "USDC", "chain": "ethereum", "deviation_bps": 2.1, "label": "ok",
                 "feed_age_sec": 3100},
                ["stablecoin peg", "depeg", "usdc depeg", "stablecoin price", "chainlink"]),
    _alias_feed("/v1/park-usd", "park_usd", "Where to park USDC: risk-adjusted stablecoin yield",
                "Where to park USDC or dollars now, ranked by risk-adjusted yield: Aave and Compound lending, savings "
                "tokens sUSDS, sDAI, sUSDe (Ethena, cooldown), Spark sUSDC, Maple syrupUSDC, plus Lighter LLP and "
                "Hyperliquid HLP vaults. Returns best_low_risk, best_any_risk and the risk premium; per option APY "
                "over 7/30/90/365d with window and method, worst drawdown, risk-adjusted yield, exit time and exit "
                "cost. $0.02.",
                {"park": "usd"}, {}, validate_yields_params, build_yields_query,
                {"feed": "park_usd", "best_low_risk": {"name": "sUSDS", "apy": 4.5, "risk_adjusted": 4.5},
                 "best_any_risk": {"name": "Lighter LLP", "apy": 22.98, "risk_adjusted": 14.0}},
                ["where to park usdc", "stablecoin yield", "susde yield", "hyperliquid vault", "risk adjusted yield"]),
    _alias_feed("/v1/impermanent-loss", "impermanent_loss", "Impermanent loss vs fees for an LP pool",
                "Impermanent loss check for liquidity providers: ?pool=ETH-USDC (any pair, optional &chain=, &range=10 "
                "for a +-10% concentrated range). Expected 7-day impermanent loss from realized volatility next to the "
                "pool's realized fee APR read on-chain (Uniswap v3 fee growth, 7/30/90d), net 7-day result, out-of-range "
                "risk and a verdict whether fees cover IL. Answers: should I provide liquidity to this pool now? $0.02.",
                {}, {"chain": "", "range": ""}, validate_yields_params, build_yields_query,
                {"feed": "pool_check", "pool": "ETH-USDC", "expected_il_7d_pct": 0.31, "fee_apy": 18.2,
                 "verdict": "fees_cover_il"},
                ["impermanent loss", "lp calculator", "liquidity pool", "il vs fees", "uniswap"],
                required={"pool": "ETH-USDC"}),
    _alias_feed("/v1/pool-check", "pool_check", "LP pool check: fee APR vs impermanent loss, Base and Arbitrum",
                "Should I provide liquidity to this pool? ?pool=ETH-USDC (any pair, optional &chain=base|arbitrum, "
                "&range=10 for a +-10% range). Uniswap v3 fee APR read on-chain (7/30/90d) vs expected 7-day "
                "impermanent loss, net result, out-of-range risk and a verdict whether fees cover IL. Same answer "
                "as /v1/impermanent-loss under its own URL. $0.02.",
                {}, {"chain": "", "range": ""}, validate_yields_params, build_yields_query,
                {"feed": "pool_check", "pool": "ETH-USDC", "expected_il_7d_pct": 0.31, "fee_apy": 18.2,
                 "verdict": "fees_cover_il"},
                ["lp pool apr", "uniswap v3 fee apr", "liquidity provider returns", "should i provide liquidity",
                 "pool fee apr"],
                required={"pool": "ETH-USDC"}),
    _alias_feed("/v1/aave", "aave_market", "Aave V3 APY and safety, any chain and asset",
                "Aave APY and safety for one Aave V3 market: ?chain= (22 chains: ethereum, base, arbitrum, polygon, "
                "avalanche, optimism, bnb, gnosis, linea, zksync, sonic, mantle, ...) &asset= (any reserve: USDC, USDT, "
                "WETH, wstETH, GHO...). Supply APY, borrow APY, utilization, withdrawable liquidity, USD price from the "
                "Aave oracle, frozen/paused flags, label safe_to_park/caution/withdrawal_risk, rate windows. $0.01.",
                {"protocol": "aave"}, {"chain": "ethereum", "asset": "USDC"}, validate_yields_params, build_yields_query,
                {"feed": "lending_safety", "protocol": "aave", "chain": "ethereum", "asset": "USDC", "supply_apy": 4.2,
                 "borrow_apy": 5.6, "utilization_pct": 81.0, "label": "safe_to_park"},
                ["aave apy", "aave rates", "aave v3", "supply apy", "borrow apy"]),
    _alias_feed("/v1/liquidation-distance", "liquidation_distance", "Liquidation distance and looping yield on Aave",
                "Liquidation distance and leverage loop check on Aave V3: ?collateral=wstETH&borrow=WETH&chain=ethereum "
                "(any 22 Aave chains and assets, optional &ltv=60). Price fall to liquidation, starting health factor, "
                "max LTV and liquidation threshold read on-chain, loop leverage, net loop APY vs plain supply, borrow "
                "rate kink, and a viable / not_worth_it / caution / risky label. E-mode and LST staking yield are out "
                "of scope (said in the answer). $0.01.",
                {}, {"collateral": "WETH", "borrow": "USDC", "chain": "ethereum", "ltv": ""}, validate_yields_params,
                build_yields_query,
                {"feed": "yields", "view": "loop", "collateral": "WETH", "borrow": "USDC", "ltv_used_pct": 64.0,
                 "price_fall_to_liquidation_pct": 22.9, "loop_net_apy_pct": 1.2, "answer": {"label": "not_worth_it"}},
                ["liquidation price", "looping yield", "leverage loop", "health factor", "aave borrow"]),
    _alias_feed("/v1/stablecoin-supply", "stablecoin_supply", "Stablecoin supply by chain, native vs bridged",
                "Stablecoin supply by chain, read on-chain: USDC, USDT, DAI, USDS, USDe, PYUSD, GHO, RLUSD, FDUSD and "
                "more on every chain Aave V3 runs on (Ethereum, Base, Arbitrum, Polygon, Avalanche, Optimism, BNB, "
                "Linea, zkSync, Sonic, Mantle, Monad, Plasma...). Each token labelled native, bridged or unknown, so "
                "the native total never double counts bridged copies. Per chain and per coin totals. Tron and Solana "
                "not covered (said in the answer). $0.01.",
                {"view": "chains"}, {}, validate_stablecoin_params, build_stablecoins_query,
                {"feed": "stablecoins", "view": "supply_by_chain", "total_native_usd": 251000000000,
                 "chains": {"ethereum": {"native_usd": 160000000000, "all_usd": 160000000000}},
                 "coins": {"USDC": {"native_usd": 61000000000, "bridged_usd": 900000000, "unknown_usd": 2100000000}}},
                ["stablecoin supply", "stablecoin supply by chain", "usdt supply", "usdc supply", "stablecoin market cap"]),
]
# ─────────────────────────────────────────────────────────────
# 3.71.0 CROSS-MARKET OPPORTUNITY ENGINE (person's spec, 2026-12-11): /v1/opportunity/cross-market (GET query or
# POST JSON). The engine, collector, telemetry and weekly report live in cross_market_engine/ (repo), synced to the
# NAS by pay_tick (sha256-pinned, like energy-calc) and imported from there. This block only wires it in: it reads
# the server's own caches (Energy-Charts day-ahead zones with their licence text, regime, signal, btc-network, fx)
# and never calls an upstream the server does not already call. Day-ahead prices are sold only for zones whose
# licence text allows commercial reuse (same rule as /v1/eu-energy). Bad input = 422, stale or missing data = 503,
# both before any settlement. Prices per mode: XM_PRICE_BENCHMARK_USDC / XM_PRICE_MINING_USDC / XM_PRICE_GPU_USDC.
# ─────────────────────────────────────────────────────────────
XM_DIR = os.getenv("XM_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "cross_market_engine"))
XM_DATA = os.path.join(DATA_DIR, "cross_market")
XM_PRICES = {"benchmark": float(os.getenv("XM_PRICE_BENCHMARK_USDC", os.getenv("PRICE_BENCHMARK_USDC", "0.02"))),
             "mining": float(os.getenv("XM_PRICE_MINING_USDC", os.getenv("PRICE_MINING_USDC", "0.05"))),
             "gpu_compute": float(os.getenv("XM_PRICE_GPU_USDC", os.getenv("PRICE_GPU_USDC", "0.05")))}
XM_CANARY = {w.strip().lower() for w in os.getenv("XM_CANARY_WALLETS", "").split(",") if w.strip()}
_XM: Dict[str, Any] = {"mods": None, "error": None, "ledger": None}


class XmInputError(ValueError):
    http_status = 422


def xm_mods() -> Dict[str, Any]:
    """Load (or reload after a sync) the engine modules from XM_DIR. Never raises; error kept in _XM."""
    if _XM["mods"] is not None:
        return _XM["mods"]
    try:
        if XM_DIR not in sys.path:
            sys.path.insert(0, XM_DIR)
        importlib.invalidate_caches()
        mods = {n: importlib.import_module(n) for n in ("engine", "collector", "telemetry")}
        _XM.update(mods=mods, error=None)
        try:
            XM_FEED["example"] = mods["engine"].EXAMPLE
        except NameError:  # first call happens while the feed table is still being built
            pass
        return mods
    except Exception as exc:  # noqa: BLE001
        _XM["error"] = "{}: {}".format(type(exc).__name__, str(exc)[:160])
        return {}


def xm_ledger():
    if _XM["ledger"] is None:
        m = xm_mods()
        if m:
            try:
                _XM["ledger"] = m["telemetry"].Ledger(os.path.join(XM_DATA, "cross_market_telemetry.db"),
                                                      SELF_WALLETS | XM_CANARY)
            except Exception as exc:  # noqa: BLE001 - sqlite missing or disk full: answers still work
                _XM["error"] = "telemetry: " + str(exc)[:120]
                _XM["ledger"] = False
    return _XM["ledger"] or None


def xm_log(event: str, params: Optional[Dict[str, Any]] = None, **kw: Any) -> None:
    lg = xm_ledger()
    if lg:
        p = params or {}
        lg.log(event, mode=p.get("mode"), region=p.get("region"), **kw)


def validate_cross_market(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, Any]], str]:
    q = {k: (v[0] if v else "").strip() for k, v in query.items() if k not in ("ref",)}
    m = xm_mods()
    if not m:
        return None, "engine not installed yet on this server (retry after the next sync)"
    try:
        p = m["engine"].validate(q)
    except ValueError as exc:
        return None, str(exc)
    p["_ref"] = (query.get("ref") or [""])[0][:60]
    xm_log("request", p, hint=p["_ref"] or "unknown")
    return p, ""


def xm_price(params: Dict[str, Any]) -> str:
    usd = XM_PRICES.get(params.get("mode") or "benchmark", XM_PRICES["benchmark"])
    return str(max(int(round(usd * 1e6)), int(math.ceil(feed_cost_floor({}) * 1e6))))


def xm_context(now: Optional[float] = None) -> Dict[str, Any]:
    m = xm_mods()
    now = now or time.time()
    zones = {z: _EU_ZONES.get(z) for z in m["collector"].ZONES}

    def get(key: str) -> Tuple[Optional[Dict], Optional[float]]:
        f = FEEDS_BY_KEY.get(key)
        try:
            d, meta = _cached(f["key"], f["ttl"], f["builder"])
            return d, (None if meta.get("stale") else now - (meta.get("age_sec") or 0))
        except Exception:  # noqa: BLE001
            return None, None
    regime, t1 = get("regime")
    signal, t2 = get("market_signal")
    btc, t3 = get("btc_network")
    fx, _ = get("fx")
    eurusd = (((fx or {}).get("rates") or {}).get("USD") or {}).get("rate")
    ts = min([t for t in (t2, t3) if t] or [None]) if (t2 and t3) else None
    crypto = m["collector"].crypto_block(regime, signal, btc, eurusd, ts)
    return m["collector"].context(zones, crypto, now)


def build_cross_market(params: Dict[str, Any]) -> Dict[str, Any]:
    m = xm_mods()
    if not m:
        raise RuntimeError("engine not installed: " + str(_XM.get("error")))
    p = {k: v for k, v in params.items() if not k.startswith("_")}
    now = time.time()
    try:
        return m["engine"].compute(p, xm_context(now), now)
    except m["engine"].StaleData as exc:
        e = RuntimeError(str(exc))
        e.http_status = 503  # type: ignore[attr-defined]
        raise e


def xm_collect_once(path: Optional[str] = None) -> Optional[str]:
    """Archiver hook: keep an atomic copy of the engine's context (for the weekly report and inspection)."""
    m = xm_mods()
    if not m:
        return None
    path = path or os.path.join(XM_DATA, "context.json")
    m["collector"].write_atomic(path, xm_context())
    return path


def xm_after_paid(params: Dict[str, Any], settlement: Optional[Dict], data: Any) -> Any:
    payer = (settlement or {}).get("payer")
    xm_log("settlement", params, wallet=payer, amount_usdc=int(xm_price(params)) / 1e6, settled=True,
           quality_status="ok", hint=params.get("_ref") or "unknown")
    xm_log("delivery", params, wallet=payer, quality_status="ok", hint=params.get("_ref") or "unknown")
    return data


XM_FEED = {"path": "/v1/opportunity/cross-market", "key": "cross_market", "ttl": 300, "tier": "bundle",
           "validate": validate_cross_market, "qbuilder": build_cross_market, "price_fn": xm_price,
           "after_paid": xm_after_paid, "invalid_status": 422, "no_credit": True, "method_post": True,
           "params": {"mode": "gpu_compute", "region": "NL", "power_kw": "0.45",
                      "expected_revenue_per_hour_eur": "0.30", "workload_duration_hours": "10",
                      "price_eur_per_mwh": "250", "price_basis": "all_in_retail"},
           "title": "Mining and GPU profit at EU power prices",
           "tags": ["mining profitability", "gpu rental profit", "electricity cost", "break even power price",
                    "day-ahead price"],
           "description": "Is running this load worth it at today's power price? mode=benchmark ($0.02): NL, BE and DE-LU "
                          "day-ahead prices plus a 1 kW reference cost. mode=mining or gpu_compute ($0.05): your power_kw "
                          "and revenue (or hashrate_th_s) give electricity cost, margin per hour, break-even EUR/MWh, a "
                          "-20/0/+20/+50% price sensitivity and job totals. Wholesale prices are never shown as an all-in "
                          "tariff; bad input 422, stale data 503, both unpaid.",
           "example": None}
FEEDS.append(XM_FEED)
ROUTE_NAMES_EXTRA = {"/v1/opportunity/cross-market": "Mining and GPU Power Profit"}



# 3.96.0 findability: each verdict gets its OWN URL, serviceName and buyer-phrase tags (query-param answers are not
# found by search, 2026-12-11 lesson). Same builders and rules as /v1/verdict; fixed prices per URL.
def _verdict_kind_validator(kind: str) -> Callable:
    def val(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
        if kind == "token" and ("pool" in query or "range" in query):
            return None, "this route grades a token: ?token=0x...&chain=base (pools: /v1/pool-verdict)"
        if kind == "pool" and "pool" not in query:
            return None, "this route grades a pool: ?pool=ETH-USDC[&chain=base][&range=10] (tokens: /v1/token-verdict)"
        return validate_verdict(query)
    return val


VERDICT_ALIASES: List[Dict[str, Any]] = [
    {"path": "/v1/token-verdict", "key": "token_verdict", "ttl": 900, "tier": "premium", "heavy": True,
     "builder": lambda: build_verdict_token("base", "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"),
     "validate": _verdict_kind_validator("token"), "qbuilder": build_verdict_query,
     "params": {"token": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", "chain": "base"},
     "title": "Token risk verdict: avoid, caution or no red flags",
     "tags": ["token risk verdict", "is this token safe", "rug check", "honeypot flags", "token security grade"],
     "description": "Should I buy or route funds into this token? ?token=0x...&chain=base (Ethereum, Base, Arbitrum, Polygon and more). AVOID, CAUTION, INSUFFICIENT_DATA or NO_MATERIAL_RED_FLAGS_DETECTED with four dimensions (contract powers, trading, liquidity depth, peg), a confidence and a not_checked list. On Base: a simulated buy and sale (honeypot test, real taxes) with the owner powers used against the buyer. Not advice. $0.02.",
     "example": {"feed": "verdict", "answer": {"subject": "token", "symbol": "USDC", "decision": "NO_MATERIAL_RED_FLAGS_DETECTED",
                                                "confidence": 0.8}, "dimensions": {"contract": {"level": "elevated"}}}},
    {"path": "/v1/pool-verdict", "key": "pool_verdict", "ttl": 900, "tier": "premium", "heavy": True,
     "builder": lambda: build_verdict_pool("ETH-USDC", "", None),
     "validate": _verdict_kind_validator("pool"), "qbuilder": build_verdict_query,
     "params": {"pool": "ETH-USDC"}, "optional_params": {"chain": "base", "range": "10"},
     "title": "LP pool verdict: fees vs impermanent loss and token risk",
     "tags": ["lp pool verdict", "should i provide liquidity", "defi pool risk", "uniswap pool risk", "impermanent loss"],
     "description": "Is this liquidity pool worth entering? ?pool=ETH-USDC[&chain=base][&range=10]. One decision (AVOID, CAUTION, INSUFFICIENT_DATA or NO_MATERIAL_RED_FLAGS_DETECTED) from on-chain fee APR vs expected 7-day impermanent loss, pool depth and the contract, trading and liquidity dimensions of both tokens, with confidence and a not_checked list. Not advice. $0.05.",
     "example": {"feed": "verdict", "answer": {"subject": "pool", "symbol": "ETH-USDC", "decision": "CAUTION", "confidence": 0.55},
                 "dimensions": {"economic": {"level": "mixed"}}}},
]
ALIAS_FEEDS.extend(VERDICT_ALIASES)

# ─────────────────────────────────────────────────────────────
# 3.98.0 /v1/token-track: pay once (default $1) and we re-run the token verdict every day for 30 days.
# Owner request 2026-12-21: a paid one-off request for a token is the best proof of demand; tokens several buyers
# track later become a permanent feed. Limits: (1) tracking ENDS after TRACK_DAYS, no auto-renew, because every
# tracked token spends free RPC quota daily; (2) we READ the token first (verdict not INSUFFICIENT_DATA, contract
# exists) and only then ask for payment, an unreadable token is refused with 422 and never charged; (3) only the
# kind of data we already collect: EVM tokens on the chains of /v1/token-verdict. Anything else: POST /requests.
# Soft cap TRACK_MAX_TOKENS distinct tracked tokens (checked before payment, so a full queue never charges).
# Buyers of the same token share one daily record; the subscriber count is the demand signal for a shared feed.
# ─────────────────────────────────────────────────────────────
TRACK_PATH = os.path.join(DATA_DIR, "token-track.json")
TRACK_DAYS = int(os.getenv("TRACK_DAYS", "30"))
TRACK_MAX_TOKENS = int(os.getenv("TRACK_MAX_TOKENS", "50"))
TRACK_INTERVAL_SEC = int(os.getenv("TRACK_INTERVAL_SEC", "86400"))
TRACK_RUNS_PER_TICK = 8
TRACK_MAX_SNAPS = 120
TRACK_RETRY_SEC = 3600  # a day that could not be read is retried hourly, never recorded as a change
_TRACK_LOCK = threading.Lock()


class TrackRefused(Exception):
    def __init__(self, msg: str, status: int = 422):
        super().__init__(msg)
        self.http_status = status


def _track_hash(tid: str) -> str:
    return hashlib.sha256(tid.encode()).hexdigest()


def _track_active_keys(db: Dict[str, Any], now: int) -> set:
    return {s["key"] for s in (db.get("subs") or {}).values() if s.get("exp", 0) > now}


def track_snap(data: Dict[str, Any], now: int) -> Dict[str, Any]:
    a = data.get("answer") or {}
    return {"ts": now, "decision": a.get("decision"), "confidence": a.get("confidence"),
            "dims": {k: (v or {}).get("level") for k, v in (data.get("dimensions") or {}).items()},
            "liquidity_usd": (data.get("liquidity") or {}).get("depth_usd") or data.get("pool_depth_usd"),
            "factors": (data.get("factors") or {}).get("flags") or []}


def track_readable(data: Dict[str, Any]) -> Optional[str]:
    """None when the token could be read well enough to track, otherwise why not."""
    a = data.get("answer") or {}
    flags = (data.get("factors") or {}).get("flags") or []
    if "no_contract_code" in flags:
        return "no contract at this address on this chain"
    if a.get("subject") == "pool":  # economics needs days of fee history, so a new pool may still lack it
        dm = data.get("dimensions") or {}
        bad = [k for k in ("contract", "liquidity") if (dm.get(k) or {}).get("level") in (None, "unknown")]
        return "{} could not be read for this pool".format(" and ".join(bad)) if bad else None
    if a.get("decision") == "INSUFFICIENT_DATA":
        return "not enough could be read for this token to track it (INSUFFICIENT_DATA)"
    return None


def track_diff(old: Dict[str, Any], new: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    ch = {k: [old["dims"].get(k), v] for k, v in new["dims"].items() if old["dims"].get(k) != v}
    added = sorted(set(new["factors"]) - set(old["factors"]))
    removed = sorted(set(old["factors"]) - set(new["factors"]))
    if old.get("decision") == new.get("decision") and not ch and not added and not removed:
        return None
    return {"ts": new["ts"], "decision": [old.get("decision"), new.get("decision")], "dimensions": ch,
            "flags_added": added, "flags_removed": removed}


def _track_build(rec: Dict[str, Any]) -> Dict[str, Any]:
    return build_verdict_pool(rec["pool"], rec["chain"]) if rec.get("pool") else build_verdict_token(rec["chain"], rec["token"])


def _track_key(rec: Dict[str, Any]) -> str:
    return "{}:pool:{}".format(rec["chain"], rec["pool"]) if rec.get("pool") else rec["chain"] + ":" + rec["token"]


def build_track_preview(params: Dict[str, str]) -> Dict[str, Any]:
    """Built BEFORE payment: proves we can read the token or pool and that there is room. Nothing is stored here."""
    item = {"chain": params.get("chain", ""), **({"pool": params["pool"]} if params.get("pool") else {"token": params["token"]})}
    refuse = lambda why: TrackRefused("Cannot track {}: {}. Not charged. Other data kinds: POST /requests "
                                      "{{\"want\": \"...\"}} (free).".format(item.get("pool") or item.get("token"), why))
    data = _track_build(item)
    item["chain"] = (data.get("query") or {}).get("chain") or item["chain"]  # a pool without ?chain= gets the one we found
    why = track_readable(data)
    if why:
        raise refuse(why)
    now = int(time.time())
    try:
        watch = track_new_watch(item, now, data)
    except Exception as exc:  # noqa: BLE001
        raise refuse("the on-chain alert fields could not be read ({})".format(_redact_rpc(exc)[:100]))
    with _TRACK_LOCK:
        db = _load_json_strict(TRACK_PATH)
        _save_json(TRACK_PATH, db)  # proves the store is writable before anyone pays
        active = _track_active_keys(db, now)
    if _track_key(item) not in active and len(active) >= TRACK_MAX_TOKENS:
        raise TrackRefused("Tracking capacity is full right now ({} tokens and pools). Not charged; try again in a few days."
                           .format(TRACK_MAX_TOKENS), 503)
    return {"feed": "token_track", "query": item, "first_read": data["answer"], "dimensions": data["dimensions"],
            "tracking": {"days": TRACK_DAYS, "snapshots": "one verdict per day, plus an entry whenever the decision, "
                                                          "a dimension or a risk flag changes",
                         "preview_only": True},
            "alerts_cover": {k: TRACK_EVENT_KINDS[k] for k in track_watch_covers(watch)},
            "first_snapshot": track_snap(data, now), "first_watch": watch,
            "not_checked": data.get("not_checked"), "as_of": data.get("as_of")}


def track_after_paid(params: Dict[str, str], settlement: Optional[Dict[str, Any]], data: Dict[str, Any]) -> Dict[str, Any]:
    now = int(time.time())
    item = data["query"]
    key = _track_key(item)
    tid = "trk_" + secrets.token_urlsafe(18)
    snap = dict(data["first_snapshot"], ts=now)  # read before payment, so nothing can fail here on RPC
    exp = now + TRACK_DAYS * 86400
    wallet = str((settlement or {}).get("payer") or "")[:80]
    with _TRACK_LOCK:
        db = _load_json_strict(TRACK_PATH)
        db.setdefault("tokens", {}).setdefault(key, dict(item, snaps=[], changes=[], last_run=0, created=now))
        rec = db["tokens"][key]
        if not rec.get("watch") or now - rec.get("probed", 0) > 2 * 3600:  # new, or nobody was watching for a while
            rec["watch"], rec["probed"] = data["first_watch"], now
        if not rec["snaps"] or now - rec["last_run"] > 3600:
            if rec["snaps"]:
                ch = track_diff(rec["snaps"][-1], snap)
                if ch:
                    rec["changes"].append(ch)
            rec["snaps"].append(snap)
            rec["last_run"] = now
        db.setdefault("subs", {})[_track_hash(tid)] = {"key": key, "wallet": wallet, "start": now, "exp": exp}
        _save_json(TRACK_PATH, db)
    out = {k: v for k, v in data.items() if k != "first_watch"}
    out["tracking"] = {"id": tid, "expires_utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(exp)), "days": TRACK_DAYS,
                       "status_url": "{}/v1/token-track/status?id={}".format(PUBLIC_BASE_URL, tid),
                       "how": "GET the status_url any time, free, for the history and changes. Keep the id like a key: "
                              "it is shown once and anyone holding it can read this tracking. Tracking ends at expiry, "
                              "no auto-renew: buy again to continue.",
                       "alerts": "Critical on-chain events (see alerts_cover) appear at the status_url within about {} minutes. To "
                                 "have them sent to you: POST {}/v1/token-track/notify {{\"id\": \"<this id>\", \"notify_url\": "
                                 "\"https://...\"}} (your own endpoint, a Discord webhook or an ntfy.sh topic). Free."
                                 .format(track_probe_interval(db, now) // 60 + 2, PUBLIC_BASE_URL)}
    return out


def track_after_paid_safe(params: Dict[str, str], settlement: Optional[Dict[str, Any]], data: Dict[str, Any]) -> Dict[str, Any]:
    """Paid already: retry once, and if storing still fails tell the buyer plainly instead of returning no id."""
    for _ in range(2):
        try:
            return track_after_paid(params, settlement, data)
        except Exception as exc:  # noqa: BLE001
            print("token-track not stored: {}".format(str(exc)[:200]))
            time.sleep(0.2)
    return dict({k: v for k, v in data.items() if k != "first_watch"}, tracking={"active": False, "error": "Payment settled but tracking could not be stored. POST {}/requests "
                                "with your settlement transaction hash and we will start it.".format(PUBLIC_BASE_URL)})


def track_status(tid: str) -> Tuple[int, Dict[str, Any]]:
    now = int(time.time())
    if not re.fullmatch(r"trk_[A-Za-z0-9_-]{20,40}", tid or ""):
        return 400, {"error": "id must be the trk_... id returned when you paid for /v1/token-track"}
    with _TRACK_LOCK:
        db = _load_json_strict(TRACK_PATH)
    sub = (db.get("subs") or {}).get(_track_hash(tid))
    if not sub or sub["key"] not in (db.get("tokens") or {}):
        return 404, {"error": "unknown or purged id (history is kept 7 days after expiry)"}
    rec = db["tokens"][sub["key"]]
    # another buyer may keep the shared record running longer: show only this buyer's own 30 days
    upto = [s for s in rec["snaps"] if s["ts"] <= sub["exp"]]
    before = [s for s in upto if s["ts"] < sub["start"]][-1:]
    snaps = [s for s in upto if s["ts"] >= sub["start"]]
    if not snaps or snaps[0]["ts"] > sub["start"]:
        snaps = before + snaps  # the shared reading that was current when this buyer paid
    changes = [c for c in rec["changes"] if sub["start"] <= c["ts"] <= sub["exp"]]
    err = rec.get("last_error") or {}
    active = sub["exp"] > now
    return 200, {"feed": "token_track_status", **({"pool": rec["pool"]} if rec.get("pool") else {"token": rec["token"]}), "chain": rec["chain"],
                 **track_alert_view(rec, sub, db, now),
                 "active": active, "started_utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(sub["start"])),
                 "expires_utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(sub["exp"])),
                 "days_left": max(0, round((sub["exp"] - now) / 86400, 1)),
                 "current": snaps[-1], "snapshot_count": len(snaps), "history": snaps[-TRACK_MAX_SNAPS:],
                 "changes": changes[-30:], "changed_since_start": bool(changes),
                 "last_read_failed": err if active and err.get("ts", 0) > snaps[-1]["ts"] else None,
                 "tracked_by": sum(1 for s in db["subs"].values() if s["key"] == sub["key"] and s["exp"] > now),
                 "next_snapshot_after_utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(rec["last_run"] + TRACK_INTERVAL_SEC)) if active else None,
                 "note": "Rules and thresholds are those of /v1/token-verdict; flags are facts read on-chain, not advice. "
                         "After expiry nothing new is recorded." if not active else
                         "Daily snapshot by the same rules as /v1/token-verdict. Flags are facts read on-chain, not advice."}


def track_run_once(now: Optional[int] = None) -> int:
    """Daily snapshot for every token with an active buyer. Called from the archive loop; at most a few per tick."""
    now = int(now or time.time())
    with _TRACK_LOCK:
        db = _load_json_strict(TRACK_PATH)
    if not db.get("tokens"):
        return 0
    due = [k for k in sorted(_track_active_keys(db, now)) if now - db["tokens"][k]["last_run"] >= TRACK_INTERVAL_SEC][:TRACK_RUNS_PER_TICK]
    done = 0
    for key in due:
        rec = db["tokens"][key]
        try:
            data = _track_build(rec)
            why = track_readable(data)
            if why:
                raise RuntimeError(why)
            snap, err = track_snap(data, now), None
        except Exception as exc:  # noqa: BLE001
            snap, err = None, str(exc)[:120]
        with _TRACK_LOCK:
            cur = _load_json_strict(TRACK_PATH)
            r = (cur.get("tokens") or {}).get(key)
            if not r:
                continue
            r["last_run"] = now
            if snap:
                if r["snaps"]:
                    ch = track_diff(r["snaps"][-1], snap)
                    if ch:
                        r["changes"] = (r["changes"] + [ch])[-60:]
                r["snaps"] = (r["snaps"] + [snap])[-TRACK_MAX_SNAPS:]
                done += 1
            else:
                r["last_error"] = {"ts": now, "error": err}
                r["last_run"] = now - TRACK_INTERVAL_SEC + TRACK_RETRY_SEC
            _save_json(TRACK_PATH, cur)
    with _TRACK_LOCK:  # purge subscriptions 7 days after expiry, and tokens nobody holds any more
        cur = _load_json_strict(TRACK_PATH)
        subs = {h: s for h, s in (cur.get("subs") or {}).items() if s.get("exp", 0) > now - 7 * 86400}
        keep = {s["key"] for s in subs.values()}
        toks = {k: v for k, v in (cur.get("tokens") or {}).items() if k in keep}
        if len(subs) != len(cur.get("subs") or {}) or len(toks) != len(cur.get("tokens") or {}):
            _save_json(TRACK_PATH, {"subs": subs, "tokens": toks})
    return done


# ─────────────────────────────────────────────────────────────
# 3.104.0 critical on-chain alerts for tracked tokens and pools (owner request 2026-12-22), included in the $1.
# A cheap probe (about 8 RPC reads per token, 16 per pool) runs between the daily verdicts. Events: contract upgrade,
# proxy admin or owner change, pause, large mint, liquidity drop, stablecoin depeg. Rules that keep alerts honest:
#   - a field that could not be read keeps its last known value and never produces an event;
#   - every event is read a second time TRACK_CONFIRM_SEC later and dropped unless both reads agree;
#   - the first successful read is the baseline, never an event;
#   - changes that start and end between two probes are missed, and the status answer says so.
# The interval grows with the number of tracked items so the probes stay under about half of the free RPC quota.
# Delivery: free polling of the status URL, or a buyer-set https address (see _track_post for the SSRF rules).
# ─────────────────────────────────────────────────────────────
TRACK_CONFIRM_SEC = float(os.getenv("TRACK_CONFIRM_SEC", "15"))
TRACK_MINT_PCT = 10.0
TRACK_LIQ_DROP_PCT = 50.0
TRACK_LIQ_MIN_USD = 5000.0
TRACK_HIST_SEC = 86400
TRACK_NOTIFY_CHANGES_PER_DAY = 5
TRACK_NOTIFY_GIVE_UP_SEC = 86400
_ZERO_ADDR = "0x" + "0" * 40
_PROXY_LEGACY_IMPL = "0x7050c9e0f4ca769c69bd3a8ef740bc37934f8e2c036e5a723fd8ee048ed3f8c3"  # org.zeppelinos.proxy.implementation
_PROXY_LEGACY_ADMIN = "0x10d6a54a4754c8869d6886b5f5d7fbfa5b4522237ea5c60d11bc4e7a1ff9390b"  # org.zeppelinos.proxy.admin
TRACK_EVENT_KINDS = {"contract_upgraded": "contract code replaced (proxy upgrade)", "admin_changed": "proxy admin changed",
                     "owner_changed": "contract owner changed", "paused": "token paused",
                     "large_mint": "supply up {:.0f}% or more within 24 h".format(TRACK_MINT_PCT),
                     "liquidity_drop": "watched pool lost {:.0f}% or more of its liquidity within 24 h".format(TRACK_LIQ_DROP_PCT),
                     "depeg": "stablecoin off its peg by more than {:.0f} bps (Chainlink)".format(PEG_DEPEG_BPS)}


def track_probe_interval(db: Dict[str, Any], now: int) -> int:
    units = sum(2 if ":pool:" in k else 1 for k in _track_active_keys(db, now))
    return 900 if units <= 20 else 1800 if units <= 50 else 3600


def _tw_slot(chain: str, addr: str, slot: str) -> Optional[str]:
    """Address in a storage slot; the zero address when empty; None when it could not be read."""
    try:
        v = _rpc_chain(chain, "eth_getStorageAt", [addr, slot, "latest"])
        if not isinstance(v, str) or not re.fullmatch(r"0x[0-9a-fA-F]{1,64}", v):
            return None
        return "0x" + hex(int(v, 16))[2:].rjust(40, "0")[-40:]
    except Exception:  # noqa: BLE001
        return None


def _tw_word(chain: str, to: str, data: str) -> Optional[int]:
    try:
        return _words(_eth_call(chain, to, "0x" + data))[0]
    except Exception:  # noqa: BLE001
        return None


def _tw_addr(chain: str, to: str, sel: str) -> Optional[str]:
    w = _tw_word(chain, to, sel)
    return None if w is None else "0x" + hex(w)[2:].rjust(40, "0")[-40:]


def track_probe_contract(chain: str, token: str, only: Optional[set] = None) -> Dict[str, Any]:
    """Read the alert fields of one token contract. `only` skips fields this contract is known not to have."""
    want = lambda f: only is None or f in only
    out: Dict[str, Any] = {}
    if want("impl"):
        impl = _tw_slot(chain, token, EIP1967_IMPL)
        if impl == _ZERO_ADDR:
            impl = _tw_slot(chain, token, _PROXY_LEGACY_IMPL)
        if impl == _ZERO_ADDR:
            beacon = _tw_slot(chain, token, EIP1967_BEACON)
            impl = _tw_addr(chain, beacon, "5c60da1b") if beacon and beacon != _ZERO_ADDR else beacon
        out["impl"] = impl
    if want("admin"):
        adm = _tw_slot(chain, token, EIP1967_ADMIN)
        out["admin"] = _tw_slot(chain, token, _PROXY_LEGACY_ADMIN) if adm == _ZERO_ADDR else adm
    if want("owner"):
        out["owner"] = _tw_addr(chain, token, "8da5cb5b")
    if want("paused"):
        p = _tw_word(chain, token, "5c975abb")
        out["paused"] = bool(p) if p in (0, 1) else None
    if want("supply"):
        out["supply"] = _tw_word(chain, token, _SEL["totalSupply"])
    if want("peg"):
        listing = _aave_listing(chain, token)
        coin = _STABLE_COIN_OF.get(listing[0].upper(), listing[0].upper()) if listing else ""
        if coin in PEG_FEEDS.get(chain, {}) and coin in PEG_CURRENCY:
            try:
                pc = build_peg_check(coin, chain)
                lab = pc["answer"]["label"]
                out["peg"] = lab if lab in ("ok", "watch", "depeg") else None
                out["peg_bps"] = pc.get("deviation_bps")
            except Exception:  # noqa: BLE001
                out["peg"] = None
    return out


def track_watch_target(rec: Dict[str, Any], data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Which contracts and which pool to watch. Raises when a pool pair cannot be resolved."""
    chain = rec["chain"]
    if rec.get("pool"):
        a, b = [_norm_sym(x) for x in rec["pool"].split("-", 1)]
        st = univ3_find_pool(chain, a, b)
        if not st:
            raise RuntimeError("no Uniswap v3 pool found for {} on {}".format(rec["pool"], chain))
        sides = [{"sym": s, "addr": st[k], "dec": _erc20_decimals(chain, st[k]), "usd": _aave_usd(chain, st[k])}
                 for s, k in ((a, "token_a"), (b, "token_b"))]
        if not all(s["usd"] for s in sides):
            raise RuntimeError("no price to value the pool")
        return {"contracts": [[s["sym"], s["addr"]] for s in sides], "liq": {"pool": st["pool"], "sides": sides}}
    liq = (data or {}).get("liquidity") if data else verdict_token_liquidity(chain, rec["token"])
    out: Dict[str, Any] = {"contracts": [["token", rec["token"]]], "liq": None}
    if liq and liq.get("pool"):
        q = _pool_token(chain, liq["quote"])
        out["liq"] = {"pool": liq["pool"], "sides": [{"sym": liq["quote"], "addr": q, "dec": _erc20_decimals(chain, q),
                                                      "usd": 2 * (_aave_usd(chain, q) or 0)}]}  # x2: two-sided depth
        if not out["liq"]["sides"][0]["usd"]:
            out["liq"] = None
    return out


def track_probe(chain: str, target: Dict[str, Any], have: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """One reading: {"USDC.owner": ..., "liq": usd}. Liquidity uses the prices fixed when tracking began, so a price
    move alone is not a liquidity drop. Unreadable fields are None."""
    out: Dict[str, Any] = {}
    for label, addr in target["contracts"]:
        only = None if have is None else {k.split(".", 1)[1] for k in have if k.startswith(label + ".")}
        for k, v in track_probe_contract(chain, addr, only).items():
            out[label + "." + k] = v
    if target.get("liq"):
        tot: Optional[float] = 0.0
        for s in target["liq"]["sides"]:
            w = _tw_word(chain, s["addr"], _SEL["balanceOf"] + _addr_arg(target["liq"]["pool"]))
            tot = None if w is None or tot is None else tot + w / 10 ** s["dec"] * s["usd"]
        out["liq"] = tot
    return out


def track_detect(watch: Dict[str, Any], rd: Dict[str, Any], now: int) -> List[Dict[str, Any]]:
    """Events between the stored state and one reading. Pure. None never matches anything."""
    last, hist = watch.get("fields") or {}, watch.get("hist") or {}
    ev: List[Dict[str, Any]] = []

    def add(kind: str, field: str, sev: str, old: Any, new: Any, text: str) -> None:
        ev.append({"kind": kind, "field": field, "severity": sev, "old": old, "new": new, "text": text})
    for f, new in rd.items():
        old = last.get(f)
        if new is None or old is None:
            continue
        label, _, name = f.rpartition(".")
        who = "" if label in ("", "token") else label + ": "
        if name in ("impl", "admin", "owner") and new != old:
            if name == "impl":
                add("contract_upgraded", f, "critical", old, new, who + "contract code was replaced (proxy upgrade)")
            elif new == _ZERO_ADDR:
                add(name + "_changed", f, "notice", old, new, who + "{} renounced (set to the zero address)".format(name))
            else:
                add(name + "_changed", f, "critical", old, new, who + "{} changed to {}".format(
                    "proxy admin" if name == "admin" else "owner", new))
        elif name == "paused" and new != old:
            add("paused" if new else "unpaused", f, "critical" if new else "notice", old, new,
                who + ("token was paused: transfers may fail" if new else "token was unpaused"))
        elif name == "peg" and new != old:
            if new == "depeg":
                add("depeg", f, "critical", old, new, who + "off its peg by {} bps".format(rd.get(label + ".peg_bps")))
            elif old == "depeg" and new == "ok":
                add("peg_restored", f, "notice", old, new, who + "back on its peg")
        elif name == "supply" and hist.get(f):
            ts, lo = min(hist[f], key=lambda x: x[1])
            if lo > 0 and new >= lo * (1 + TRACK_MINT_PCT / 100):
                add("large_mint", f, "critical", lo, new, who + "supply rose {:.1f}% since {}".format(
                    (new / lo - 1) * 100, time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(ts))))
        elif f == "liq" and hist.get(f):
            ts, hi = max(hist[f], key=lambda x: x[1])
            if hi >= TRACK_LIQ_MIN_USD and new <= hi * (1 - TRACK_LIQ_DROP_PCT / 100):
                add("liquidity_drop", f, "critical", round(hi), round(new),
                    "liquidity in the watched pool fell {:.0f}% since {} (about ${:,.0f} to ${:,.0f} at fixed prices)".format(
                        (1 - new / hi) * 100, time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(ts)), hi, new))
    return ev


def track_absorb(watch: Dict[str, Any], rd: Dict[str, Any], fired: set, held: set, now: int) -> Dict[str, Any]:
    """New stored state. `held` fields showed an unconfirmed change and keep their old value for the next probe."""
    w = dict(watch, fields=dict(watch.get("fields") or {}), hist=dict(watch.get("hist") or {}))
    for f, v in rd.items():
        if v is None or f in held or f.endswith(".peg_bps"):
            continue
        if f.endswith(".peg") and v == "watch" and w["fields"].get(f) == "depeg":
            continue  # hysteresis: a depeg only ends when the price is back on peg
        w["fields"][f] = v
        if f == "liq" or f.endswith(".supply"):
            h = [] if f in fired else [x for x in w["hist"].get(f, []) if now - x[0] <= TRACK_HIST_SEC] or w["hist"].get(f, [])[-1:]
            w["hist"][f] = h + [[now, v]]
    if any(v is not None for v in rd.values()):
        w["last_ok"] = now
    return w


def track_new_watch(rec: Dict[str, Any], now: int, data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    target = track_watch_target(rec, data)
    rd = track_probe(rec["chain"], target)
    if not any(v is not None for v in rd.values()):
        raise RuntimeError("alert fields could not be read")
    return track_absorb({"target": target, "full": now}, rd, set(), set(), now)


def track_watch_covers(watch: Dict[str, Any]) -> List[str]:
    names = {f.rpartition(".")[2]: v for f, v in (watch.get("fields") or {}).items() if v is not None}
    kind = {"impl": "contract_upgraded", "admin": "admin_changed", "owner": "owner_changed", "paused": "paused",
            "supply": "large_mint", "liq": "liquidity_drop", "peg": "depeg"}
    return [k for n, k in kind.items() if n in names]


def track_probe_key(rec: Dict[str, Any], now: int) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """One probe of one tracked item: (new watch state, confirmed events)."""
    w = rec.get("watch")
    if not w:
        return track_new_watch(rec, now), []
    full = now - w.get("full", 0) >= 86400  # once a day also retry fields that were missing at the baseline
    rd = track_probe(rec["chain"], w["target"], None if full else w["fields"])
    ev = track_detect(w, rd, now)
    held: set = set()
    if ev:
        time.sleep(TRACK_CONFIRM_SEC)
        rd2 = track_probe(rec["chain"], w["target"], {e["field"]: 1 for e in ev})
        again = {(e["kind"], e["field"]): e for e in track_detect(w, rd2, now)}
        ok = [again[(e["kind"], e["field"])] for e in ev if (e["kind"], e["field"]) in again
              and (e["field"].rpartition(".")[2] not in ("impl", "admin", "owner") or again[(e["kind"], e["field"])]["new"] == e["new"])]
        held = {e["field"] for e in ev} - {e["field"] for e in ok}
        ev = ok
    if any(e["kind"] == "liquidity_drop" for e in ev) and rec.get("token"):
        moved = None
        try:  # did the depth just move to another fee tier? Then follow it instead of alarming the buyer
            t = track_watch_target(rec)
            if t.get("liq") and t["liq"]["pool"].lower() != w["target"]["liq"]["pool"].lower():
                v = track_probe(rec["chain"], {"contracts": [], "liq": t["liq"]}).get("liq")
                old = next(e["old"] for e in ev if e["kind"] == "liquidity_drop")
                moved = t if v and v >= 0.7 * old else None
        except Exception:  # noqa: BLE001
            moved = None
        if moved:
            ev = [e for e in ev if e["kind"] != "liquidity_drop"]
            w = dict(w, target=dict(w["target"], liq=moved["liq"]), hist={k: x for k, x in w["hist"].items() if k != "liq"})
            rd["liq"] = v
    w = track_absorb(w, rd, {e["field"] for e in ev}, held, now)
    if full:
        w["full"] = now
    return w, ev


def track_alert_once(now: Optional[int] = None) -> int:
    """Probe every tracked item that is due; store confirmed events. Returns the number of new events."""
    now = int(now or time.time())
    with _TRACK_LOCK:
        db = _load_json_strict(TRACK_PATH)
    every, n = track_probe_interval(db, now), 0
    for key in sorted(_track_active_keys(db, now)):
        rec = (db.get("tokens") or {}).get(key)
        if not rec or now - rec.get("probed", 0) < every - 30:
            continue
        try:
            w, ev, err = track_probe_key(rec, now) + (None,)
        except Exception as exc:  # noqa: BLE001
            w, ev, err = None, [], _redact_rpc(exc)[:120]
        with _TRACK_LOCK:
            cur = _load_json_strict(TRACK_PATH)
            r = (cur.get("tokens") or {}).get(key)
            if not r:
                continue
            r["probed"] = now
            if w:
                r["watch"] = w
            if err:
                r["watch_error"] = {"ts": now, "error": err}
            for e in ev:
                r["alert_seq"] = r.get("alert_seq", 0) + 1
                r["alerts"] = (r.get("alerts") or [])[-99:] + [dict(e, id=r["alert_seq"], ts=now)]
                n += 1
            _save_json(TRACK_PATH, cur)
    return n


def _own_ips() -> set:
    host = urllib.parse.urlparse(PUBLIC_BASE_URL or "").hostname
    if not host:
        raise RuntimeError("own address unknown")
    return {a[4][0] for a in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)}


def track_notify_url_ok(url: Any) -> str:
    """'' when the address has an acceptable shape, else the reason."""
    if not isinstance(url, str) or len(url) > 500 or not re.fullmatch(r"https://[\x21-\x7e]+", url) or "\\" in url:
        return "notify_url must be an https:// address of at most 500 characters"
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError:
        return "notify_url is not a valid address"
    if u.username is not None or u.password is not None or "@" in u.netloc:
        return "notify_url must not contain a user name or password"
    if port not in (None, 443):
        return "notify_url must use port 443"
    if not re.fullmatch(r"(?=.{4,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z][A-Za-z0-9-]{0,61}[A-Za-z0-9]", u.hostname or ""):
        return "notify_url needs a public host name, not an IP address"
    return ""


def track_public_ip(host: str) -> str:
    """The single IPv4 address we will connect to. Every address of the host must be public and none may be ours:
    this server sits in a home network, so private, reserved and its own router addresses are all refused. IPv4 only,
    because devices at home can have globally routable IPv6 addresses."""
    ips = sorted({a[4][0] for a in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)})
    own = _own_ips()
    for ip in ips:
        a = ipaddress.ip_address(ip)
        if not a.is_global or a.is_multicast or ip in own:
            raise RuntimeError("address not allowed")
    if not ips:
        raise RuntimeError("host not found")
    return ips[0]


class _PinnedHTTPS(http.client.HTTPSConnection):
    """Connects to the checked IP while TLS still verifies the host name, so a second DNS answer cannot redirect us."""
    def __init__(self, host: str, ip: str, timeout: float):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self) -> None:
        raw = socket.create_connection((self._ip, 443), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def _track_post(url: str, payload: Dict[str, Any], key: str) -> bool:
    """POST one alert. https on 443, checked and pinned public IPv4, no redirects, hard 15 s limit; the response body
    is never read or shown. True on a 2xx answer."""
    if track_notify_url_ok(url):
        return False
    u = urllib.parse.urlsplit(url)
    conn = None
    timer = None
    try:
        conn = _PinnedHTTPS(u.hostname or "", track_public_ip(u.hostname or ""), 8)
        conn.connect()
        sock = conn.sock

        def _cut() -> None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        timer = threading.Timer(15, _cut)
        timer.daemon = True
        timer.start()
        plain = (u.hostname or "").lower() == "ntfy.sh"  # phone push service: shows the raw body
        body = (payload["text"] if plain else json.dumps(payload)).encode("utf-8")
        conn.request("POST", (u.path or "/") + ("?" + u.query if u.query else ""), body, {
            "Content-Type": "text/plain; charset=utf-8" if plain else "application/json", "User-Agent": "AgentDataDesk-alerts/1",
            "X-Track-Signature": "sha256=" + hmac.new(key.encode(), body, hashlib.sha256).hexdigest()})
        return 200 <= conn.getresponse().status < 300
    except Exception:  # noqa: BLE001 - reasons are not reported: they would describe our network to the caller
        return False
    finally:
        if timer:
            timer.cancel()
        if conn:
            conn.close()


def track_item_name(rec: Dict[str, Any]) -> str:
    return "{} on {}".format(rec.get("pool") or rec.get("token"), rec["chain"])


def track_alert_payload(rec: Dict[str, Any], a: Dict[str, Any]) -> Dict[str, Any]:
    text = "[{}] {}: {}".format(a["severity"].upper(), track_item_name(rec), a["text"])
    return {"text": text, "content": text, "alert": a, "chain": rec["chain"],
            **({"pool": rec["pool"]} if rec.get("pool") else {"token": rec.get("token")})}


def track_deliver_once(now: Optional[int] = None) -> int:
    """Send undelivered alerts, oldest first. A failed send is retried with growing pauses for a day; the alert stays
    readable at the status URL either way."""
    now = int(now or time.time())
    with _TRACK_LOCK:
        db = _load_json_strict(TRACK_PATH)
    sent = 0
    for h, sub in (db.get("subs") or {}).items():
        rec = (db.get("tokens") or {}).get(sub["key"])
        url = sub.get("notify_url")
        if not rec or not url or sub.get("retry_at", 0) > now:
            continue
        pend = [a for a in rec.get("alerts") or [] if a["id"] > sub.get("last_sent", 0) and sub["start"] <= a["ts"] <= sub["exp"]]
        upd: Dict[str, Any] = {}
        for a in pend:
            if now - a["ts"] > TRACK_NOTIFY_GIVE_UP_SEC:
                upd.update(last_sent=a["id"], undelivered=sub.get("undelivered", 0) + 1, fails=0, retry_at=0)
                sub.update(upd)
                continue
            if _track_post(url, track_alert_payload(rec, a), h):
                sent += 1
                upd.update(last_sent=a["id"], fails=0, retry_at=0, last_delivered=now)
            else:
                f = sub.get("fails", 0) + 1
                upd.update(fails=f, retry_at=now + min(3600, 60 * 2 ** min(f, 6)))
                break
            sub.update(upd)
        if upd:
            with _TRACK_LOCK:
                cur = _load_json_strict(TRACK_PATH)
                s = (cur.get("subs") or {}).get(h)
                if s and s.get("notify_url") == url:  # the buyer may have changed it meanwhile
                    s.update(upd)
                    _save_json(TRACK_PATH, cur)
    return sent


def track_notify_set(body: Any, now: Optional[int] = None) -> Tuple[int, Dict[str, Any]]:
    """POST /v1/token-track/notify {"id": "trk_...", "notify_url": "https://..."}; an empty notify_url switches it off."""
    now = int(now or time.time())
    if not isinstance(body, dict) or not re.fullmatch(r"trk_[A-Za-z0-9_-]{20,40}", str(body.get("id") or "")):
        return 400, {"error": "send JSON {\"id\": \"trk_...\", \"notify_url\": \"https://...\"} with the id you got when you paid"}
    url = body.get("notify_url") or ""
    why = track_notify_url_ok(url) if url else ""
    if why:
        return 400, {"error": why}
    h = _track_hash(body["id"])
    with _TRACK_LOCK:
        db = _load_json_strict(TRACK_PATH)
        sub = (db.get("subs") or {}).get(h)
        if not sub or sub["exp"] <= now:
            return 404, {"error": "unknown or expired id"}
        recent = [t for t in sub.get("notify_sets", []) if now - t < 86400]
        if url and len(recent) >= TRACK_NOTIFY_CHANGES_PER_DAY:
            return 429, {"error": "notify_url can be changed {} times a day".format(TRACK_NOTIFY_CHANGES_PER_DAY)}
        if url:
            sub["notify_sets"] = recent + [now]
        else:
            sub.pop("notify_url", None)
        _save_json(TRACK_PATH, db)
        rec = dict(db["tokens"][sub["key"]])
    if not url:
        return 200, {"notify": "off", "note": "alerts stay readable at the status URL"}
    text = "Test message: alerts for {} will arrive here.".format(track_item_name(rec))
    if not _track_post(url, {"text": text, "content": text, "test": True}, h):
        return 422, {"error": "the test message was not accepted: the address must be public, use a valid certificate and "
                              "answer 2xx to a POST without redirecting. Nothing was changed."}
    with _TRACK_LOCK:
        db = _load_json_strict(TRACK_PATH)
        sub = (db.get("subs") or {}).get(h)
        if not sub:
            return 404, {"error": "unknown or expired id"}
        sub.update(notify_url=url, last_sent=(db["tokens"].get(sub["key"]) or {}).get("alert_seq", 0), fails=0, retry_at=0)
        _save_json(TRACK_PATH, db)
    return 200, {"notify": "on", "host": urllib.parse.urlsplit(url).hostname, "test_message": "delivered",
                 "format": "JSON with text, content and alert{id, ts, kind, severity, old, new}; header X-Track-Signature = "
                           "sha256= HMAC-SHA256 of the body, keyed with the hex sha256 of your id"}


def track_alert_view(rec: Dict[str, Any], sub: Dict[str, Any], db: Dict[str, Any], now: int) -> Dict[str, Any]:
    w = rec.get("watch") or {}
    covers = track_watch_covers(w)
    every = track_probe_interval(db, now)
    utc = lambda t: time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(t)) if t else None
    return {"alerts": [a for a in rec.get("alerts") or [] if sub["start"] <= a["ts"] <= sub["exp"]][-50:],
            "monitoring": {"checked_about_every_min": every // 60, "last_successful_check_utc": utc(min(w.get("last_ok", 0), sub["exp"])),
                           "delayed": bool(sub["exp"] > now and now - w.get("last_ok", 0) > 3 * every),
                           "watching_for": {k: TRACK_EVENT_KINDS[k] for k in covers},
                           "not_readable_here": [k for k in TRACK_EVENT_KINDS if k not in covers],
                           "watched_pool": ((w.get("target") or {}).get("liq") or {}).get("pool"),
                           "limits": "Not real time: a change that starts and ends between two checks is missed. Every alert "
                                     "is read twice before it is sent; a failed read is never an alert. No alert does not mean safe."},
            "notify": {"on": bool(sub.get("notify_url")), "host": urllib.parse.urlsplit(sub.get("notify_url") or "").hostname,
                       "last_delivered_utc": utc(sub.get("last_delivered")), "undelivered": sub.get("undelivered", 0),
                       "retrying": bool(sub.get("fails")),
                       "set": "POST {}/v1/token-track/notify {{\"id\": \"trk_...\", \"notify_url\": \"https://...\"}} (free)".format(PUBLIC_BASE_URL)}}


def _track_alert_loop() -> None:
    time.sleep(90)  # longer than the update smoke test, so a candidate on the spare port never probes or sends
    while True:
        for job in (track_alert_once, track_deliver_once):
            try:
                job()
            except Exception as exc:  # noqa: BLE001
                print("track alerts: {}".format(_redact_rpc(exc)[:160]))
        time.sleep(60)


def _track_validator(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    if "pool" in query:
        p, err = validate_verdict(query)
        if p and "range" in p:
            return None, "range is not used for tracking"
        return p, err
    p, err = validate_token_risk(query)
    if err:
        return None, err + " (or ?pool=ETH-USDC&chain=base; other data kinds: POST /requests)"
    return p, ""


def _pool_track_validator(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    return _track_validator(query) if "pool" in query else (None, "use ?pool=ETH-USDC[&chain=base] (tokens: /v1/token-track)")


_TRACK_COMMON = {"ttl": 300, "tier": "premium", "heavy": True, "qbuilder": build_track_preview, "after_paid": track_after_paid_safe,
                 "no_credit": True, "no_trial": True, "invalid_status": 400}
_TRACK_EXAMPLE = {"id": "trk_xxxxxxxxxxxxxxxxxxxxxxxx", "expires_utc": "2027-01-20T16:00Z", "days": 30,
                  "status_url": "https://strawberryking.synology.me/v1/token-track/status?id=trk_..."}
TRACK_ALIASES: List[Dict[str, Any]] = [
    dict(_TRACK_COMMON, **{"path": "/v1/token-track", "key": "token_track",
     "builder": lambda: build_track_preview({"chain": "base", "token": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"}),
     "validate": _track_validator, "params": {"token": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", "chain": "base"},
     "title": "Track a token for 30 days: critical on-chain alerts and daily risk verdict",
     "tags": ["token alerts", "track token", "rug pull alert", "liquidity removed alert", "contract upgrade alert"],
     "description": "Pay once, 30 days of alerts on one EVM token: ?token=0x...&chain=base. Checked every 15 to 60 minutes for "
                    "contract upgrade, owner or admin change, pause, large mint, liquidity drop and stablecoin depeg, as far as "
                    "readable for that token. Plus a daily risk verdict and change log. Poll free or have alerts sent to your "
                    "https address. Unreadable tokens are refused before payment. No auto-renew. Not advice. $1.",
     "example": {"feed": "token_track", "first_read": {"decision": "NO_MATERIAL_RED_FLAGS_DETECTED", "confidence": 0.8},
                 "alerts_cover": {"contract_upgraded": "contract code replaced (proxy upgrade)"}, "tracking": _TRACK_EXAMPLE}}),
    dict(_TRACK_COMMON, **{"path": "/v1/pool-track", "key": "pool_track",
     "builder": lambda: build_track_preview({"chain": "base", "pool": "ETH-USDC"}),
     "validate": _pool_track_validator, "params": {"pool": "ETH-USDC", "chain": "base"},
     "title": "Track an LP pool for 30 days: liquidity and token alerts",
     "tags": ["pool alerts", "lp alerts", "liquidity drop alert", "track liquidity pool", "uniswap pool monitoring"],
     "description": "Pay once, 30 days of alerts on one Uniswap v3 pool of major tokens: ?pool=ETH-USDC&chain=base. Checked every "
                    "15 to 60 minutes for a liquidity drop and, for both tokens, contract upgrade, owner or admin change, pause, "
                    "large mint and depeg, as far as readable. Plus a daily pool verdict and change log. Poll free or have alerts "
                    "sent to your https address. Unreadable pools are refused before payment. No auto-renew. Not advice. $1.",
     "example": {"feed": "token_track", "first_read": {"subject": "pool", "decision": "CAUTION", "confidence": 0.55},
                 "alerts_cover": {"liquidity_drop": "watched pool lost 50% or more of its liquidity within 24 h"}, "tracking": _TRACK_EXAMPLE}}),
]
ALIAS_FEEDS.extend(TRACK_ALIASES)

ALIAS_PRICES = {"/v1/lending-rates": 10000, "/v1/stablecoin-peg": 10000, "/v1/park-usd": 20000,
                "/v1/impermanent-loss": 20000, "/v1/pool-check": 20000, "/v1/aave": 10000,
                "/v1/stablecoin-supply": 10000, "/v1/liquidation-distance": 10000,
                "/v1/brief": 10000, "/v1/token-risk": 10000,
                "/v1/funding-history": 10000, "/v1/lighter-pool": 10000,
                "/v1/eth-staking": 10000, "/v1/wallet-health": 10000, "/v1/aerodrome-pool": 20000,
                "/v1/liquidation-levels": 10000, "/v1/macro-calendar": 10000, "/v1/liquidations": 10000}
FEEDS.extend(ALIAS_FEEDS)

if not ENABLE_HEAVY_FEEDS:
    FEEDS = [f for f in FEEDS if not f.get("heavy")]

_TIER_PRICE = {"basic": PRICE_USDC_ATOMIC, "premium": PREMIUM_PRICE_USDC_ATOMIC, "bundle": BUNDLE_PRICE_USDC_ATOMIC}
# 3.22.1 price test (approved by the owner 2026-12-03): DeFi only, $0.003 for 2 weeks.
# Evaluate on 2026-12-17 with /v1/stats conversion_by_path. Revert = remove the entry below.
# 3.26.0: /v1/yields $0.01 -> $0.005 (Bazaar median for yields $0.005). Evaluate 2027-01-04 on revenue per 1,000 quotes.
PRICE_OVERRIDE: Dict[str, int] = {"/v1/discoverability-checklist": int(os.getenv("CHECKLIST_PRICE_ATOMIC", "2000000")),
                                  "/v1/yields": 5000, "/v1/verdict": 20000, "/v1/token-check": 5000, "/v1/token-verdict": 20000, "/v1/pool-verdict": 50000, "/v1/token-track": int(os.getenv("TRACK_PRICE_ATOMIC", "1000000")), "/v1/pool-track": int(os.getenv("TRACK_PRICE_ATOMIC", "1000000")), "/v1/credit": int(os.getenv("CREDIT_PRICE_ATOMIC", "500000")),
                                  "/v1/pass": int(os.getenv("PASS_PRICE_ATOMIC", "5000000")), **ALIAS_PRICES}
# Cost floor (person's rule 2026-12-04): every paid answer must cover its own cost with margin.
# Cost per call = facilitator fee (CDP $0.001/tx after 1,000 tx a month) + any model/cloud cost the feed declares
# ("model_cost_usd"; none today, all answers are rule-based) + paid upstream cost ("upstream_cost_usd"; none today).
FACILITATOR_FEE_USD = float(os.getenv("FACILITATOR_FEE_USD", "0.001"))
COST_MARGIN = float(os.getenv("PAY_COST_MARGIN", "2.0"))


def feed_cost_floor(f: Dict) -> float:
    return round(COST_MARGIN * (FACILITATOR_FEE_USD + float(f.get("model_cost_usd") or 0)
                                + float(f.get("upstream_cost_usd") or 0)), 6)


try:  # 3.71.0: the cross-market example comes from the engine module itself
    XM_FEED["example"] = xm_mods()["engine"].EXAMPLE
except Exception:  # noqa: BLE001
    XM_FEED["example"] = {"feed": "cross_market_opportunity", "note": "engine not synced yet"}
PRICE_OVERRIDE["/v1/opportunity/cross-market"] = int(round(XM_PRICES["benchmark"] * 1e6))
for _f_ in FEEDS:
    _f_["price"] = str(PRICE_OVERRIDE.get(_f_["path"], _TIER_PRICE[_f_["tier"]]))  # x402 amounts are strings
    if int(_f_["price"]) / 1e6 < feed_cost_floor(_f_):  # never sell below cost: raise to the floor
        _f_["price"] = str(int(math.ceil(feed_cost_floor(_f_) * 1e6)))
    assert len(_f_["description"]) <= 500, (_f_["path"], len(_f_["description"]))

if not NS_API_KEY:  # list the train feed only once the NAS has an NS key
    FEEDS = [f for f in FEEDS if f["key"] != "ns_trains"]
_COIN_FEEDS = {"/v1/signal": "ETH", "/v1/funding": "BTC", "/v1/positioning": "SOL", "/v1/crowding": "ETH",
               "/v1/funding-arb": "ETH", "/v1/lighter-funding": "BTC", "/v1/lighter-markets": "ETH",
               "/v1/lighter-depth": "BTC"}
for _f_ in FEEDS:
    if _f_["path"] in _COIN_FEEDS and not _f_.get("validate"):
        _f_["validate"] = validate_coin_params
        _f_["qbuilder"] = _coin_qbuilder(_f_["key"], _f_["ttl"], _f_["builder"])
        _f_["optional_params"] = {"coin": _COIN_FEEDS[_f_["path"]]}
        if "?coin=" not in _f_["description"] and len(_f_["description"]) <= 470:
            _f_["description"] += " Optional ?coin={} for one coin.".format(_COIN_FEEDS[_f_["path"]])
FEEDS_BY_PATH = {f["path"]: f for f in FEEDS}

# ─────────────────────────────────────────────────────────────
# NL TAX PARAMETERS (3.21.0): /v1/nl-tax/{laws,parameters,table,changes}
# Data: JSONL from the laptop (bwb_tax.py / bwb_watch.py), synced by Synology Drive into NL_TAX_DATA_DIR and only
# ever READ here. Source: wetten.overheid.nl (BWB). A bad query gets a free answer before any payment (same
# validate hook as the security feeds). These routes are NOT in FEEDS: they are hidden from /v1/feeds, llms.txt,
# openapi.json and /.well-known/x402 until the owner publishes them (see pay-server/nl-tax/PACKAGE.md).
# ─────────────────────────────────────────────────────────────
NL_TAX_DATA_DIR = os.getenv("NL_TAX_DATA_DIR", "/volume1/homes/admin/Drive/legal-data/nl-tax")

NL_TAX_LAWS = {"ib": "BWBR0011353", "lb": "BWBR0002471", "ob": "BWBR0002629", "vpb": "BWBR0002672", "awr": "BWBR0002320"}
NL_TAX_DISCLAIMER = "Bron: wetten.overheid.nl (BWB). Automatisch geëxtraheerd en gecontroleerd; geen belastingadvies. Controleer de bron voor gebruik in een aangifte."
NL_TAX_ROUTES = {"parameters": {"law", "year", "q", "include"}, "table": {"law", "year", "article"},
          "changes": {"law", "from", "to"}, "laws": set()}

def nl_tax_validate_request(route, params):
    if route not in NL_TAX_ROUTES: return 400, {"error": "unknown route", "charged": False}
    extra = set(params) - NL_TAX_ROUTES[route]
    if extra: return 400, {"error": f"unknown parameter(s): {sorted(extra)}", "charged": False}
    p = {k: str(v).strip() for k, v in params.items()}
    if route == "laws": return 200, p
    if p.get("law", "").lower() not in NL_TAX_LAWS: return 400, {"error": f"law must be one of {sorted(NL_TAX_LAWS)}", "charged": False}
    p["law"] = p["law"].lower()
    for k in ("year", "from", "to"):
        if k in NL_TAX_ROUTES[route] and not re.fullmatch(r"20[2-4]\d", p.get(k, "")):
            return 400, {"error": f"{k} must be a year like 2026", "charged": False}
    if "q" in p and not re.fullmatch(r"[\w\s.\-]{2,60}", p["q"]): return 400, {"error": "q: 2-60 letters/digits", "charged": False}
    if "include" in p and p["include"] != "unverified": return 400, {"error": "include must be 'unverified'", "charged": False}
    if route == "table":
        if not re.fullmatch(r"\d+[a-z]?(\.\d+[a-z]*)*", p.get("article", "")): return 400, {"error": "article like 2.10", "charged": False}
    return 200, p

class NlTaxCatalog:
    _cache: Dict[Any, Any] = {}      # shared across instances, keyed by (file, mtime)

    def __init__(self, data_dir):
        self.dir, self.versions = data_dir, {}
        try:
            names = os.listdir(data_dir)   # read-only: nothing here is ever written
        except OSError:
            names = []
        for f in names:
            m = re.fullmatch(r"(BWBR\d{7})_(\d{4}-\d{2}-\d{2}_\d+)\.jsonl", f)
            if m: self.versions.setdefault(m.group(1), []).append(m.group(2))
        for v in self.versions.values(): v.sort()

    def _version(self, bwb, year):
        ok = [v for v in self.versions.get(bwb, []) if v[:10] <= f"{year}-12-31"]
        return ok[-1] if ok and ok[-1][:4] >= str(int(year) - 1) else None   # don't serve a stale year

    def _load(self, bwb, ver):
        path = os.path.join(self.dir, f"{bwb}_{ver}.jsonl")
        key = (path, os.stat(path).st_mtime_ns)
        if key not in self._cache:
            with open(path, encoding="utf-8") as fh:
                self._cache[key] = [json.loads(l) for l in fh]
        return self._cache[key]

    def laws(self):
        return 200, {"laws": {k: {"bwb_id": b, "versions": self.versions.get(b, [])} for k, b in NL_TAX_LAWS.items()}, "disclaimer": NL_TAX_DISCLAIMER}

    def parameters(self, law, year, q=None, include=None):
        bwb = NL_TAX_LAWS[law]; ver = self._version(bwb, year)
        if not ver: return 404, {"error": f"no data for {law} {year} yet"}
        out = []
        for r in self._load(bwb, ver):
            for p in r["parameters"]:
                if p["status"] != "verified" and include != "unverified": continue
                if q and q.lower() not in f"{p['name']} {r['title']} {r['article']}".lower(): continue
                val = p["value"]
                if (p["unit"] or "").lower() in ("percent", "%", "procent") and re.fullmatch(r"\d+(,\d+)?", str(val).strip()): val = f"{str(val).strip()}%"
                out.append({"article": r["article"], "article_title": r["title"], "name": p["name"], "value": val,
                            "unit": p["unit"], "condition": p["condition"], "quote": p["quote"], "status": p["status"],
                            "in_force_from": r["in_force_from"], "changed_by": r["changed_by"], "url": r["url"]})
        return 200, {"law": law, "year": int(year), "version": ver, "count": len(out), "parameters": out[:200], "disclaimer": NL_TAX_DISCLAIMER}

    def table(self, law, year, article):
        bwb = NL_TAX_LAWS[law]; ver = self._version(bwb, year)
        if not ver: return 404, {"error": f"no data for {law} {year} yet"}
        for r in self._load(bwb, ver):
            if r["article"] == f"Artikel {article}":
                return 200, {"law": law, "year": int(year), "version": ver, "article": r["article"], "title": r["title"],
                             "tables": r["tables"], "method": r.get("tables_method"), "in_force_from": r["in_force_from"],
                             "url": r["url"], "disclaimer": NL_TAX_DISCLAIMER}
        return 404, {"error": "article not found or has no amounts"}

    def changes(self, law, frm, to):
        bwb = NL_TAX_LAWS[law]; a, b = self._version(bwb, frm), self._version(bwb, to)
        if not a or not b or a == b: return 404, {"error": f"no {to} version of {law} yet" if a == b else "no data"}
        f = os.path.join(self.dir, f"changes_{bwb}_{a}_{b}.jsonl")
        if not os.path.exists(f): return 404, {"error": "diff not computed yet"}
        rows = [json.loads(l) for l in open(f, encoding="utf-8")]
        return 200, {"law": law, "from_version": a, "to_version": b, "count": len(rows), "changes": rows, "disclaimer": NL_TAX_DISCLAIMER}

    def handle(self, route, params):
        code, p = nl_tax_validate_request(route, params)
        if code != 200: return code, p
        if route == "laws": return self.laws()
        if route == "parameters": return self.parameters(p["law"], p["year"], p.get("q"), p.get("include"))
        if route == "table": return self.table(p["law"], p["year"], p["article"])
        return self.changes(p["law"], p["from"], p["to"])


def _nl_tax_validator(route: str):
    def validate(query: Dict[str, List[str]]):
        flat = {}
        for k, v in query.items():
            if len(v) != 1:
                return None, "repeated parameter: " + k
            flat[k] = v[0]
        code, out = nl_tax_validate_request(route, flat)
        return (out, "") if code == 200 else (None, out.get("error", "invalid"))
    return validate


def _nl_tax_builder(route: str):
    def build(p: Dict[str, str]):
        code, out = NlTaxCatalog(NL_TAX_DATA_DIR).handle(route, p)
        if code != 200:
            raise RuntimeError(out.get("error", "no data"))   # raised before settlement: the agent is not charged
        return out
    return build


_NL_TAX_PARAMS = {"parameters": {"law": "ib", "year": "2026", "q": "arbeidskorting"},
                  "table": {"law": "ib", "year": "2026", "article": "2.10"},
                  "changes": {"law": "ib", "from": "2026", "to": "2027"}}
HIDDEN_FEEDS = [
    {"path": "/v1/nl-tax/" + r, "key": "nl_tax_" + r, "ttl": 600, "tier": "custom", "price": price, "builder": None,
     "validate": _nl_tax_validator(r), "qbuilder": _nl_tax_builder(r), "params": _NL_TAX_PARAMS[r],
     "title": title, "description": desc,
     "example": {"law": "ib", "year": 2026, "disclaimer": NL_TAX_DISCLAIMER, **ex}}
    for r, price, title, desc, ex in (
        ("parameters", "3000", "Dutch tax parameters with legal quotes",
         "Dutch tax parameters per tax year (rates, credits, thresholds), each quoted verbatim from the law text on "
         "wetten.overheid.nl with article and source. Verified values only. Not tax advice.",
         {"count": 1, "parameters": [{"article": "Artikel 8.11", "name": "arbeidskorting maximum", "value": "€ 5.685",
                                      "status": "verified"}]}),
        ("table", "3000", "Dutch tax rate tables",
         "Exact rate brackets and amount tables of one article of a Dutch tax law for a tax year, parsed from the law XML. "
         "Not tax advice.",
         {"article": "Artikel 2.10", "tables": [{"columns": ["from", "to", "rate"], "rows": [["0", "38441", "35,82%"]]}]}),
        ("changes", "10000", "Dutch tax law changes between years",
         "What changed per article between two tax years of a Dutch tax law, with exact number differences. "
         "Not tax advice.",
         {"from_version": "2026-02-21_0", "to_version": "2027-01-01_0", "count": 1,
          "changes": [{"article": "Artikel 8.11", "change": "changed"}]}))
]
# ─────────────────────────────────────────────────────────────
# HOME ENERGY DECISIONS (3.43.0 built dark; 3.45.0 live after the person's review of the full demo). Logic lives in energy-calc/ next to this file (every file sha256-pinned
# by pay_tick), so the paid report, the weekly card and the laptop share one engine.
# Pre-publish rules (consolidation 2026-12-09): no personal data stored (yearly kWh only; partners give business
# data, no e-mail); every report has rules version, sensitivity range and "schatting, geen advies"; both export-fee
# outcomes shown; refunds manual only (POST /requests type=refund, no payout code); paid partners carry the label
# "Aanbevolen partner (betaald)" and appear only after a human approved them (KvK checked by hand) in the weekly
# batch card -> energy-calc/partners-approved.json.
# ─────────────────────────────────────────────────────────────
ENERGY_LIVE = os.getenv("ENERGY_LIVE", "1") != "0"   # 3.45.0: LIVE (person approved go-live 2026-12-09 17:48 UTC); ENERGY_LIVE=0 switches it off
ENERGY_DIR = os.getenv("ENERGY_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "energy-calc"))
PARTNERS_PENDING = os.path.join(DATA_DIR, "partners-pending.json")
PARTNER_LABEL = "Aanbevolen partner (betaald)"
PARTNER_NOTE = ("Betaalde vermelding. Wij controleren het bedrijf vooraf en een mens controleert de KvK-inschrijving, "
                "maar we geven geen garantie op het werk van de partner.")
NL_PROVINCES = {"Drenthe", "Flevoland", "Friesland", "Gelderland", "Groningen", "Limburg", "Noord-Brabant",
                "Noord-Holland", "Overijssel", "Utrecht", "Zeeland", "Zuid-Holland"}
ENERGY_PAGES = {"/energie/thuisbatterij-na-saldering": ("thuisbatterij-na-saldering.html", "text/html; charset=utf-8"),
                "/energie/demo": ("demo.html", "text/html; charset=utf-8"),
                "/energie/llms.txt": ("llms.txt", "text/plain; charset=utf-8")}
_ENERGY_MODS: Dict[str, Any] = {}
_PARTNER_LOCK = threading.Lock()


def _energy(name: str):
    """Import a pinned energy-calc module. Appended (not prepended) to sys.path so it can never shadow stdlib."""
    if name not in _ENERGY_MODS:
        if ENERGY_DIR not in sys.path:
            sys.path.append(ENERGY_DIR)
        if os.path.join(ENERGY_DIR, "automation") not in sys.path:
            sys.path.append(os.path.join(ENERGY_DIR, "automation"))
        try:
            _ENERGY_MODS[name] = importlib.import_module(name)
        except ModuleNotFoundError:
            # 3.48.2: live bug 11 Dec 2026 ("No module named 'report_core'" while the file was on disk). Python caches
            # a folder's file list (or "no such folder") from the first import attempt, e.g. a crawler hitting the route
            # right after a restart, before pay_tick synced the pinned files. Drop that cache and try once more.
            importlib.invalidate_caches()
            for d in (ENERGY_DIR, os.path.join(ENERGY_DIR, "automation")):
                sys.path_importer_cache.pop(d, None)
            try:
                _ENERGY_MODS[name] = importlib.import_module(name)
            except ModuleNotFoundError as exc:
                where = [d for d in (ENERGY_DIR, os.path.join(ENERGY_DIR, "automation"))
                         if os.path.exists(os.path.join(d, name + ".py"))]
                raise ModuleNotFoundError("{} ({})".format(exc, "file present in " + where[0] if where else
                                                             "{}.py not in {}".format(name, ENERGY_DIR))) from exc
    return _ENERGY_MODS[name]


def energy_engine_status() -> str:
    """For /health: can the battery report engine be loaded right now?"""
    if not ENERGY_LIVE:
        return "off"
    try:
        _energy("report_core")
        return "ok"
    except Exception as exc:  # noqa: BLE001
        return "error: " + str(exc)[:160]


def _flat(query: Dict[str, List[str]]) -> Tuple[Optional[Dict[str, str]], str]:
    flat = {}
    for k, v in query.items():
        if len(v) != 1:
            return None, "repeated parameter: " + k
        flat[k] = v[0].strip()
    return flat, ""


def validate_battery_report(query: Dict[str, List[str]]):
    if not ENERGY_LIVE:
        return None, "not live yet"
    flat, err = _flat(query)
    if flat is None:
        return None, err
    try:
        d, err = _energy("report_core").validate(flat)
    except Exception as exc:  # noqa: BLE001 - engine missing: refuse before any charge
        return None, "engine unavailable: " + str(exc)[:80]
    return ({k: str(v) for k, v in d.items()}, "") if d is not None else (None, err)


def build_battery_report(p: Dict[str, str]) -> Dict[str, Any]:
    rc = _energy("report_core")
    d, err = rc.validate(p)
    if d is None:
        raise RuntimeError(err)
    r = rc.build(d)
    r["html"] = rc.to_html(r)
    return r


def _partners_pending() -> List[Dict[str, Any]]:
    try:
        with open(PARTNERS_PENDING, encoding="utf-8") as fh:
            rows = json.load(fh)
        return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


# 3.88.0: disclosed affiliate/referral links. Entries live in energy-calc/affiliates.json (sha256-pinned); an entry with an
# empty url is dormant and renders nothing. Every rendered link is labelled as advertisement and rel=sponsored.
AFFILIATE_LABEL = {"nl": "Advertentie (affiliate link, #ad)", "en": "Advertisement (affiliate link, #ad)"}
AFFILIATE_RISK = {"nl": "Crypto is risicovol: je kunt je inleg verliezen. Geen beleggingsadvies.",
                  "en": "Crypto is risky: you can lose your money. Not investment advice."}


def _affiliates_load() -> List[Dict[str, Any]]:
    try:
        with open(os.path.join(ENERGY_DIR, "affiliates.json"), encoding="utf-8") as fh:
            rows = json.load(fh)
    except (OSError, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def affiliate_block(page: str, lang: str) -> str:
    import html as _h
    items = []
    for r in _affiliates_load():
        url = str(r.get("url", ""))
        if not url.startswith("https://") or any(c in url for c in " \"'<>") or page not in r.get("pages", []):
            continue
        if r.get("lang", "en") != lang:
            continue
        items.append('<li><a href="{}" rel="sponsored nofollow noopener" target="_blank">{}</a>{}</li>'.format(
            _h.escape(url, quote=True), _h.escape(str(r.get("text", ""))[:300]),
            " <small>" + AFFILIATE_RISK.get(lang, AFFILIATE_RISK["en"]) + "</small>" if r.get("risk") else ""))
    if not items:
        return ""
    return '<aside class="affiliates" style="margin:1.2rem 0;font-size:.9rem"><b>{}</b><ul>{}</ul></aside>'.format(
        AFFILIATE_LABEL.get(lang, AFFILIATE_LABEL["en"]), "".join(items))


def with_affiliates(page_html: str, page: str, lang: str) -> str:
    blk = affiliate_block(page, lang)
    if not blk:
        return page_html
    i = page_html.rfind("</main>") if page_html.rfind("</main>") != -1 else page_html.rfind("</body>")
    return page_html if i == -1 else page_html[:i] + blk + page_html[i:]



def _partners_approved() -> List[Dict[str, Any]]:
    try:
        with open(os.path.join(ENERGY_DIR, "partners-approved.json"), encoding="utf-8") as fh:
            rows = json.load(fh)
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def _partner_entry(flat: Dict[str, str]) -> Dict[str, Any]:
    return {"company": flat.get("company", "")[:80], "kvk": flat.get("kvk", ""), "website": flat.get("website", "")[:200],
            "services": [x.strip() for x in flat.get("services", "").split(",") if x.strip()],
            "provinces": [x.strip() for x in flat.get("provinces", "").split(",") if x.strip()],
            "accepts_label": flat.get("accepts_label", "").lower() == "yes"}


def validate_partner_apply(query: Dict[str, List[str]]):
    """All checks run BEFORE any charge: a refused application is never paid for."""
    if not ENERGY_LIVE:
        return None, "not live yet"
    flat, err = _flat(query)
    if flat is None:
        return None, err
    extra = set(flat) - {"company", "kvk", "website", "services", "provinces", "accepts_label"}
    if extra:
        return None, "unknown parameter(s): {} (no personal data or e-mail needed)".format(sorted(extra))
    e = _partner_entry(flat)
    try:
        fails = _energy("partner_check").fields(e)
    except Exception as exc:  # noqa: BLE001
        return None, "checker unavailable: " + str(exc)[:80]
    if not set(e["provinces"]) <= NL_PROVINCES:
        fails.append("provinces must be from: " + ", ".join(sorted(NL_PROVINCES)))
    if not 2 <= len(e["company"]) <= 80:
        fails.append("company: 2-80 characters")
    host = urllib.parse.urlparse(e["website"]).hostname or ""
    for r in _partners_pending() + _partners_approved():
        if r.get("kvk") == e["kvk"] or (urllib.parse.urlparse(str(r.get("website", ""))).hostname or "") == host:
            fails.append("this KvK number or website already applied or listed")
            break
    if fails:
        return None, "; ".join(fails)
    return flat, ""


def build_partner_apply(p: Dict[str, str]) -> Dict[str, Any]:
    """Preview only (built before settlement, nothing stored). partner_after_paid stores it once paid."""
    e = _partner_entry(p)
    return {"application_id": hashlib.sha256((e["kvk"] + e["website"]).encode()).hexdigest()[:12],
            "status": "pending_review", "label": PARTNER_LABEL, "listing": {k: e[k] for k in
                                                                            ("company", "website", "services", "provinces")},
            "review": "Weekly. Automatic pre-check (site, domain age), then a human checks the KvK register and approves "
                      "or rejects. You appear on /partners only after approval.",
            "fee": "Review and listing fee; not refunded automatically. Refund requests: POST /requests type=refund "
                   "with the transaction hash; handled by hand.", "note": PARTNER_NOTE}


def partner_after_paid(p: Dict[str, str], settlement: Optional[Dict[str, Any]], data: Dict[str, Any]) -> Dict[str, Any]:
    e = _partner_entry(p)
    row = {"id": data.get("application_id"), "status": "pending", "applied": time.strftime("%Y-%m-%d", time.gmtime()),
           "tx": (settlement or {}).get("transaction") or (settlement or {}).get("txHash"),
           **{k: e[k] for k in ("company", "kvk", "website", "services", "provinces")}}
    with _PARTNER_LOCK:
        rows = _partners_pending()
        if not any(r.get("id") == row["id"] for r in rows):
            rows.append(row)
            tmp = PARTNERS_PENDING + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(rows, fh, indent=1)
            os.replace(tmp, PARTNERS_PENDING)
    return data


def partners_public(query: Dict[str, List[str]]) -> Dict[str, Any]:
    service = (query.get("service") or [""])[0]
    province = (query.get("province") or [""])[0]
    rows = [{k: r.get(k) for k in ("id", "company", "website", "services", "provinces")} for r in _partners_approved()]
    try:
        rows = _energy("partner_check").rank_for(province, service, rows) if (service or province) else \
            [dict(r, label=PARTNER_LABEL) for r in rows]
    except Exception:  # noqa: BLE001
        rows = [dict(r, label=PARTNER_LABEL) for r in rows]
    return {"label": PARTNER_LABEL, "note": PARTNER_NOTE, "count": len(rows), "partners": rows,
            "apply": (PUBLIC_BASE_URL or "") + "/v1/partner-apply (x402; HTTP 402 shows the fee)"}


def partners_pending_public() -> Dict[str, Any]:
    """For the weekly approval batch. Business data the applicant asked to have listed; no tx, no wallet."""
    rows = [{k: r.get(k) for k in ("id", "company", "kvk", "website", "services", "provinces", "applied", "status")}
            for r in _partners_pending() if r.get("status") == "pending"]
    return {"pending": rows, "count": len(rows), "approval": "human, weekly batch; KvK checked by hand"}


HIDDEN_FEEDS += [
    {"path": "/v1/battery-report", "key": "battery_report", "ttl": 600, "tier": "custom",
     "price": os.getenv("ENERGY_REPORT_PRICE_ATOMIC", "2000000"), "builder": None, "no_trial": True,
     "validate": validate_battery_report, "qbuilder": build_battery_report,
     "params": {"import_kwh_year": "4300", "export_kwh_year": "3500", "battery_kwh_usable": "3.3"},
     "optional_params": {"feed_in": "0.005", "buy_price": "0.27", "battery_price": "1500"},
     "title": "Dutch home battery report after saldering",
     "description": "Yearly value of a home battery in the Netherlands after net metering ends (1 Jan 2027): low/base/high "
                    "range with and without a tiered export fee, payback, assumptions, rules-table date. Yearly kWh "
                    "totals only, nothing stored. Estimate, not financial advice.",
     "example": {"scenarios": {"with_tiered_export_fee": {"battery_value_eur_year": {"low": 200, "base": 258, "high": 326}}},
                 "verdict": "depends on your contract: compare the two scenarios",
                 "footer": {"rules_version": "2026-12-09", "text": "Schatting, geen financieel advies."}}},
    {"path": "/v1/partner-apply", "key": "partner_apply", "ttl": 1, "tier": "custom",
     "price": os.getenv("PARTNER_FEE_ATOMIC", "25000000"), "builder": None, "no_trial": True, "no_credit": True,
     "validate": validate_partner_apply, "qbuilder": build_partner_apply, "after_paid": partner_after_paid,
     "params": {"company": "Voorbeeld Installatie BV", "kvk": "12345678", "website": "https://example.nl",
                "services": "battery,solar", "provinces": "Utrecht", "accepts_label": "yes"},
     "title": "Apply for a paid installer listing (NL)",
     "description": "Paid listing for Dutch energy installers, shown with the label 'Aanbevolen partner (betaald)' only "
                    "after a human review incl. KvK check. Business data only.",
     "example": {"application_id": "3f2a9c1b7d4e", "status": "pending_review", "label": "Aanbevolen partner (betaald)"}},
]
HIDDEN_FEEDS_BY_PATH = {f["path"]: f for f in HIDDEN_FEEDS}
if ENERGY_LIVE:   # the paid report is listed for agents (catalog, llms.txt, openapi, Bazaar); partner-apply stays unlisted
    _br = HIDDEN_FEEDS_BY_PATH.pop("/v1/battery-report")
    HIDDEN_FEEDS = [f for f in HIDDEN_FEEDS if f is not _br]
    _br.update(tier="premium", tags=["home-battery", "netherlands", "saldering", "net-metering", "energy"])
    FEEDS.append(_br)
    FEEDS_BY_PATH[_br["path"]] = _br
FEEDS_BY_KEY = {f["key"]: f for f in FEEDS}
for _dep in ("fear_greed", "global_market", "market_signal", "funding_rates", "stablecoins"):
    assert _dep in FEEDS_BY_KEY, _dep


# ─────────────────────────────────────────────────────────────
# SALES LEDGER + PUBLIC STATS (so income can be tracked and the offer improved)
# ─────────────────────────────────────────────────────────────

_STATS_LOCK = threading.Lock()
_STARTED = int(time.time())
_QUOTES: Dict[str, int] = {}
SELF_WALLETS = {w.strip().lower() for w in os.getenv("PAY_SELF_WALLETS", "").split(",") if w.strip()} | {PAY_TO.lower()}
# 3.101.0: short forms (as shown in /v1/stats) that must never count as demand.
OWN_AGENT_SHORT = {"0xef15...266b"}   # our own test-buy wallet (agent-wallet/)
# Catalogue testers: public payment history on x402scan shows each paid 180+ different sellers (checked 2026-12-22;
# 0x171d...0fca by its client name and sweep pattern).
TESTER_SHORT = {"0xeda6...d776", "0x171d...0fca", "0x20bb...ba1e", "0xa1d1...1978", "0xfd42...e82e", "0x6c57...40f3"}
REGULAR_DAYS, REGULAR_WINDOW = 3, 30   # a regular buyer paid on 3+ different days in the last 30 days


def wallet_short(w: str) -> str:
    w = str(w or "").lower()
    return w[:6] + "..." + w[-4:]


MAX_TRACKED_PAYERS = 5000
MILESTONE_USD = float(os.getenv("PAY_MILESTONE_USD", "20"))
FORWARDED_USD = float(os.getenv("PAY_FORWARDED_USD", "0"))   # outside revenue already moved to the bot (set by the owner)
OUTSIDE_FROM = int(os.getenv("PAY_OUTSIDE_FROM_TS", "0"))     # sales before this unix time are treated as own tests
_SALES: Dict[str, Any] = {"count": 0, "usdc": 0.0, "by_path": {}, "last_ts": None,
                          "ext_count": 0, "ext_usdc": 0.0, "payers": {}, "self_count": 0, "self_usdc": 0.0, "daily": {},
                          "unk_count": 0, "unk_usdc": 0.0, "quotes_daily": {}, "ext_by_client": {}, "ext_log": [],
                          "ext_daily_by_path": {}}


def _add_sale(rec: Dict[str, Any]) -> None:
    usd = rec.get("usd", 0.0)
    payer = str(rec.get("payer") or "").lower()
    is_self = (bool(payer) and (payer in SELF_WALLETS or wallet_short(payer) in OWN_AGENT_SHORT)) or (OUTSIDE_FROM and (rec.get("ts") or 0) < OUTSIDE_FROM)
    _SALES["count"] += 1
    _SALES["usdc"] += usd
    bp = _SALES["by_path"].setdefault(rec.get("path", "?"), {"sales": 0, "usdc": 0.0, "external_sales": 0})
    bp["sales"] += 1
    bp["usdc"] = round(bp["usdc"] + usd, 6)
    if is_self:
        _SALES["self_count"] += 1
        _SALES["self_usdc"] += usd
    elif not payer:  # settlement without a payer address: never counted as outside demand
        _SALES["unk_count"] += 1
        _SALES["unk_usdc"] += usd
    else:
        _SALES["ext_count"] += 1
        _SALES["ext_usdc"] += usd
        bp["external_sales"] += 1
        cl = str(rec.get("client") or "unknown")[:32]
        if cl in _SALES["ext_by_client"] or len(_SALES["ext_by_client"]) < 50:
            _SALES["ext_by_client"][cl] = _SALES["ext_by_client"].get(cl, 0) + 1
        if len(_SALES["ext_log"]) < 20000:
            _SALES["ext_log"].append((payer, time.strftime("%Y-%m-%d", time.gmtime(rec.get("ts") or time.time())),
                                      rec.get("path", "?"), cl.lower(), usd))
        if payer in _SALES["payers"] or len(_SALES["payers"]) < MAX_TRACKED_PAYERS:
            _SALES["payers"][payer] = _SALES["payers"].get(payer, 0) + 1
        day = time.strftime("%Y-%m-%d", time.gmtime(rec.get("ts") or time.time()))
        d = _SALES["daily"].setdefault(day, [0, 0.0])
        d[0] += 1
        d[1] = round(d[1] + usd, 6)
        for old in sorted(_SALES["daily"])[:-60]:
            del _SALES["daily"][old]
        dp = _SALES["ext_daily_by_path"].setdefault(day, {})
        dp[rec.get("path", "?")] = dp.get(rec.get("path", "?"), 0) + 1
        for old in sorted(_SALES["ext_daily_by_path"])[:-60]:
            del _SALES["ext_daily_by_path"][old]
    _SALES["last_ts"] = rec.get("ts")


def _load_sales() -> None:
    try:
        with open(SALES_FILE) as fh:
            for line in fh:
                try:
                    _add_sale(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass


# Who looks (3.4.1): client family from the User-Agent and a count of distinct clients per day.
# No IP or full User-Agent is stored: distinct clients are counted via a salted hash that changes daily.
_LOOKERS: Dict[str, Dict[str, Any]] = {}   # day -> {"families": {fam: n}, "clients": set(), "paths": {fam: {path: n}}}
_LOOK_SALT = secrets.token_hex(16)
_KNOWN_BOTS = ("x402scan", "bazaar", "coinbase", "cdp", "payai", "x402-list", "agent-tools", "youraitools", "agent402",
               "googlebot", "bingbot", "gptbot", "claudebot", "perplexity", "ahrefs", "semrush", "uptime",
               "monitor", "probe", "crawler", "spider", "bot")


def client_family(ua: Optional[str]) -> str:
    """Short, non-identifying label for the calling client, e.g. 'python-requests', 'node', 'browser', 'bot:x402scan'."""
    u = (ua or "").strip()
    if not u:
        return "none"
    low = u.lower()
    for b in _KNOWN_BOTS:
        if b in low:
            return "bot:" + b
    if low.startswith("mozilla/"):
        return "browser"
    tok = low.split()[0].split("/")[0]
    tok = "".join(ch for ch in tok if ch.isalnum() or ch in "-_.")[:24]
    return tok or "other"


DIRECTORY_BOTS = ("x402scan", "bazaar", "coinbase", "cdp", "payai", "x402-list", "agent-tools", "youraitools", "agent402")
# 3.76.0: x402 observatories / raters / verifiers seen 13-14 Dec 2026: they price (and sometimes buy) to rate us, not to use data.
OBSERVER_TOKENS = ("observatory", "observer", "obser", "agentvalcon", "blockchainiq", "referee", "facts402", "x402watch",
                   "payability", "verificador", "verifier", "liveness", "agentic-router")
SWEEP_PATHS = 6   # a client that asks the price of 6+ different feeds in a day is sweeping, not shopping


def quote_class(fam: str, n_paths: int) -> str:
    """crawler | directory_test | likely_buyer, from the client family and how many feeds it priced today."""
    if fam.startswith("bot:"):
        return "directory_test" if fam[4:] in DIRECTORY_BOTS else "crawler"
    if any(t in fam for t in OBSERVER_TOKENS):
        return "directory_test"
    if n_paths >= SWEEP_PATHS:
        return "crawler"
    return "likely_buyer"


def record_looker(path: str, ua: Optional[str], ip: Optional[str]) -> None:
    day = time.strftime("%Y-%m-%d", time.gmtime())
    fam = client_family(ua)
    cid = hashlib.sha256((_LOOK_SALT + day + (ip or "") + "|" + (ua or "")).encode()).hexdigest()[:16]
    with _STATS_LOCK:
        d = _LOOKERS.setdefault(day, {"families": {}, "clients": set(), "client_fam": {}, "paths": {}})
        d["families"][fam] = d["families"].get(fam, 0) + 1
        d["clients"].add(cid)
        d["client_fam"][cid] = fam
        cp = d.setdefault("client_paths", {}).setdefault(cid, {})
        if path in cp or len(cp) < 40:
            cp[path] = cp.get(path, 0) + 1
        fp = d["paths"].setdefault(fam, {})
        fp[path] = fp.get(path, 0) + 1
        for old in sorted(_LOOKERS)[:-14]:
            del _LOOKERS[old]


# 3.105.0: view counts that survive a restart. Only daily totals per class and per feed are stored: no client id, no IP.
VIEW_DAYS_PATH = os.path.join(DATA_DIR, "view-days.json")
VIEW_DAYS_KEEP = 120
_VIEW_BASE: Dict[str, Any] = {"days": {}, "ok": False}   # totals of earlier server runs; ok=False: never write over the file


def _view_day(d: Dict[str, Any]) -> Dict[str, Any]:
    row: Dict[str, Any] = {"crawler": 0, "directory_test": 0, "likely_buyer": 0, "likely_buyer_clients": 0, "by_path": {}}
    for cid, paths in (d.get("client_paths") or {}).items():
        cls = quote_class(d["client_fam"].get(cid, "none"), len(paths))
        row[cls] += sum(paths.values())
        if cls == "likely_buyer":
            row["likely_buyer_clients"] += 1
            for pth, n in paths.items():
                row["by_path"][pth] = row["by_path"].get(pth, 0) + n
    return row


def view_days() -> Dict[str, Dict[str, Any]]:
    """Earlier runs plus this run, per UTC day. Call under _STATS_LOCK."""
    out = {day: dict(v, by_path=dict(v.get("by_path") or {})) for day, v in _VIEW_BASE["days"].items()}
    for day, d in _LOOKERS.items():
        now, row = _view_day(d), out.setdefault(day, {"by_path": {}})
        for k in ("crawler", "directory_test", "likely_buyer", "likely_buyer_clients"):
            row[k] = row.get(k, 0) + now[k]
        for pth, n in now["by_path"].items():
            row["by_path"][pth] = row["by_path"].get(pth, 0) + n
    return {day: out[day] for day in sorted(out)[-VIEW_DAYS_KEEP:]}


def view_days_load() -> None:
    try:
        with open(VIEW_DAYS_PATH, encoding="utf-8") as fh:
            _VIEW_BASE.update(days=dict(json.load(fh)), ok=True)
    except FileNotFoundError:
        _VIEW_BASE["ok"] = True
    except (OSError, ValueError, TypeError) as exc:
        print("view-days not loaded, keeping the file as it is:", exc)


def view_days_save() -> None:
    if _VIEW_BASE["ok"]:
        with _STATS_LOCK:
            days = view_days()
        _save_json(VIEW_DAYS_PATH, days)


def view_funnel() -> Dict[str, Any]:
    """Views and real sales over the same days. The first counted day is left out, because it is only partly covered.
    Call under _STATS_LOCK."""
    days = view_days()
    full = sorted(days)[1:]
    views: Dict[str, int] = {}
    sales: Dict[str, int] = {}
    for day in full:
        for pth, n in days[day]["by_path"].items():
            views[pth] = views.get(pth, 0) + n
    for payer, day, path, usd in _organic_rows()[0]:
        if day in full:
            sales[path] = sales.get(path, 0) + 1
    v, n = sum(views.values()), sum(sales.values())
    return {"from": full[0] if full else None, "days": len(full), "possible_buyer_views": v, "organic_sales": n,
            "sales_per_100_views": round(100.0 * n / v, 2) if v and n >= 20 else None,
            "by_path": {p: {"possible_buyer_views": views.get(p, 0), "organic_sales": sales.get(p, 0)}
                        for p in sorted(set(views) | set(sales), key=lambda p: (-sales.get(p, 0), -views.get(p, 0)))[:30]},
            "by_day": {d: {k: x for k, x in days[d].items() if k != "by_path"} for d in sorted(days)[-30:]},
            "rule": "possible_buyer_views = price checks left after known bots, directories, raters and clients that priced "
                    "{}+ feeds in a day; disguised bots remain, so this is an upper limit. A client can count again after a "
                    "restart. The rate stays empty below 20 sales.".format(SWEEP_PATHS)}


def quote_classes(days: int = 14) -> Dict[str, Any]:
    """3.25.0: split unpaid quotes into crawler / directory_test / likely_buyer per day and per feed,
    with outside sales per feed over the same days. Heuristic, kept in memory (resets on restart)."""
    by_day: Dict[str, Dict[str, int]] = {}
    buyer_by_path: Dict[str, int] = {}
    if True:  # caller (public_stats) already holds _STATS_LOCK
        for day, d in sorted(_LOOKERS.items())[-days:]:
            row = {"crawler": 0, "directory_test": 0, "likely_buyer": 0, "likely_buyer_clients": 0}
            for cid, paths in (d.get("client_paths") or {}).items():
                cls = quote_class(d["client_fam"].get(cid, "none"), len(paths))
                row[cls] += sum(paths.values())
                if cls == "likely_buyer":
                    row["likely_buyer_clients"] += 1
                    for pth, n in paths.items():
                        buyer_by_path[pth] = buyer_by_path.get(pth, 0) + n
            by_day[day] = row
        sales = {}
        for day in by_day:
            for _payer, d_, pth, _usd in _organic_rows()[0]:
                if d_ == day:
                    sales[pth] = sales.get(pth, 0) + 1
    conv = {pth: {"likely_buyer_quotes": q, "outside_sales": sales.get(pth, 0),
                  "pct": round(100.0 * sales.get(pth, 0) / q, 2) if q else None}
            for pth, q in sorted(buyer_by_path.items(), key=lambda kv: -kv[1])}
    for pth, n in sales.items():
        conv.setdefault(pth, {"likely_buyer_quotes": 0, "outside_sales": n, "pct": None})
    return {"by_day": by_day, "buyer_conversion_by_path": conv,
            "rule": ("bot:<directory> user agents = directory_test; other bots, and clients pricing {}+ different "
                     "feeds in a day = crawler; the rest = likely_buyer. Since the last restart.").format(SWEEP_PATHS)}


def lookers_summary() -> Dict[str, Any]:
    out = {}
    for day, d in sorted(_LOOKERS.items()):
        fams = sorted(d["families"].items(), key=lambda kv: kv[1], reverse=True)[:12]
        clients_by_fam: Dict[str, int] = {}
        for f in d["client_fam"].values():
            clients_by_fam[f] = clients_by_fam.get(f, 0) + 1
        top_paths = {f: dict(sorted(ps.items(), key=lambda kv: kv[1], reverse=True)[:3])
                     for f, ps in d["paths"].items() if not f.startswith("bot:")}
        out[day] = {"quotes_by_client_type": dict(fams), "distinct_clients": len(d["clients"]),
                    "distinct_clients_by_type": dict(sorted(clients_by_fam.items(), key=lambda kv: kv[1],
                                                            reverse=True)[:12]),
                    "non_bot_top_feeds": dict(list(top_paths.items())[:8])}
    return out


def record_quote(path: str) -> None:
    day = time.strftime("%Y-%m-%d", time.gmtime())
    with _STATS_LOCK:
        _QUOTES[path] = _QUOTES.get(path, 0) + 1
        q = _SALES["quotes_daily"]
        q[day] = q.get(day, 0) + 1
        for old in sorted(q)[:-60]:
            del q[old]


def record_sale(feed: Dict, settlement: Optional[Dict], ua: Optional[str] = None) -> None:
    s = settlement or {}
    rec = {"ts": int(time.time()), "path": feed["path"], "usd": int(feed["price"]) / 1e6,
           "payer": s.get("payer"), "tx": s.get("transaction") or s.get("txHash"),
           "client": client_family(ua)}  # which kind of client pays: tells which channel converts
    with _STATS_LOCK:
        _add_sale(rec)
        try:
            with open(SALES_FILE, "a") as fh:
                fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
        except OSError:
            pass


# 3.77.0: capped bridge for our own Virtuals ACP handler (acp serve). Secret only in the NAS env; never logged.
# Rotate = change ACP_BRIDGE_TOKEN and restart; disable = unset it. Bridge answers are never sales.
BRIDGE_TOKEN = os.getenv("ACP_BRIDGE_TOKEN", "").strip()
BRIDGE_DAILY_MAX = int(os.getenv("BRIDGE_DAILY_MAX", "200") or 200)
_BRIDGE: Dict[str, Any] = {"by_day": {}, "by_path": {}}


# 3.92.0: paid-gateway access (Autonomo, RapidAPI). The gateway charges the buyer; it calls us with a secret header.
# Off unless the secret env var is set. RapidAPI pays out in fiat, so it only gets the non-trading feeds (owner rule).
GATEWAYS = {
    "autonomo": {"header": "X-Autonomo-Secret", "secret": os.getenv("AUTONOMO_GATEWAY_SECRET", ""), "paths": None},
    "rapidapi": {"header": "X-RapidAPI-Proxy-Secret", "secret": os.getenv("RAPIDAPI_PROXY_SECRET", ""),
                 "paths": {"/v1/nl-energy", "/v1/eu-energy", "/v1/fx", "/v1/cve-risk", "/v1/package-risk",
                           "/v1/dependency-risk", "/v1/nl-energy-cost", "/v1/nl-today", "/v1/eu-warnings",
                           "/v1/ns-trains", "/v1/payments", "/v1/security-changes"}},
}
GATEWAY_EXCLUDE_KEYS = ("credit", "pass", "token_track", "pool_track")


def gateway_match(headers: Any, feed: Dict) -> str:
    """Name of the gateway whose secret header matches, '' otherwise (constant-time compare)."""
    if feed.get("key") in GATEWAY_EXCLUDE_KEYS:
        return ""
    for name, g in GATEWAYS.items():
        sec = g["secret"]
        got = (headers.get(g["header"]) or "").strip()
        if sec and got and hmac.compare_digest(got.encode(), sec.encode()):
            if g["paths"] is None or feed.get("path") in g["paths"]:
                return name
    return ""


def bridge_ok(header_val: Optional[str]) -> bool:
    if len(BRIDGE_TOKEN) < 24 or not header_val:
        return False
    return hmac.compare_digest(header_val.strip().encode(), BRIDGE_TOKEN.encode())


def bridge_take(path: str, commit: bool = True) -> bool:
    day = time.strftime("%Y-%m-%d", time.gmtime())
    with _STATS_LOCK:
        n = _BRIDGE["by_day"].get(day, 0)
        if n >= BRIDGE_DAILY_MAX:
            return False
        if commit:
            _BRIDGE["by_day"][day] = n + 1
            _BRIDGE["by_path"][path] = _BRIDGE["by_path"].get(path, 0) + 1
            for old in sorted(_BRIDGE["by_day"])[:-30]:
                del _BRIDGE["by_day"][old]
        return True


VERIFIER_WALLETS = {w.strip().lower() for w in os.getenv("PAY_VERIFIER_WALLETS", "").split(",") if w.strip()}


def _organic_rows() -> Tuple[List[Tuple[str, str, str, float]], int, set]:
    """(payer, day, path, usd) of outside sales that are not verification buys, the number left out, and the sweepers."""
    day_paths: Dict[Tuple[str, str], set] = {}
    for payer, day, path, cl, usd in _SALES["ext_log"]:
        day_paths.setdefault((payer, day), set()).add(path)
    sweepers = {p for (p, d), ps in day_paths.items() if len(ps) >= SWEEP_PATHS}
    rows = [(payer, day, path, usd) for payer, day, path, cl, usd in _SALES["ext_log"]
            if not (payer in VERIFIER_WALLETS or wallet_short(payer) in TESTER_SHORT or payer in sweepers
                    or any(t in cl for t in OBSERVER_TOKENS))]
    return rows, len(_SALES["ext_log"]) - len(rows), sweepers


def organic_sales() -> Dict[str, Any]:
    """3.76.0: outside sales minus verification buys. A sale is verification when the client is a known
    observatory/verifier, the wallet is in PAY_VERIFIER_WALLETS, or the wallet bought SWEEP_PATHS+ different
    feeds on one UTC day (a sweep). Call under _STATS_LOCK."""
    rows, ver, sweepers = _organic_rows()
    n, usdc, wallets, by_path = 0, 0.0, {}, {}
    days: Dict[str, set] = {}
    since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - REGULAR_WINDOW * 86400))
    for payer, day, path, usd in rows:
        n += 1
        usdc += usd
        wallets[payer] = wallets.get(payer, 0) + 1
        if day >= since:
            days.setdefault(payer, set()).add(day)
        by_path[path] = by_path.get(path, 0) + 1
    return {"sales": n, "usdc": round(usdc, 6), "paying_wallets": len(wallets),
            "repeat_wallets": sum(1 for c in wallets.values() if c >= 2), "verification_sales": ver,
            "wallets_short": {wallet_short(w): c for w, c in sorted(wallets.items(), key=lambda x: -x[1])[:20]},
            "regular_buyers": sum(1 for d in days.values() if len(d) >= REGULAR_DAYS),
            "regular_rule": "paid on {}+ different days in the last {} days".format(REGULAR_DAYS, REGULAR_WINDOW),
            "sweep_wallets": len(sweepers), "by_path": dict(sorted(by_path.items(), key=lambda x: -x[1])[:20]),
            "rule": "outside sales minus observatory/verifier clients, known catalogue testers and wallets buying "
                    "{}+ feeds in one day; judge keep/park gates on this".format(SWEEP_PATHS)}


def public_stats() -> Dict[str, Any]:
    with _STATS_LOCK:
        payers = _SALES["payers"]
        return {"version": VERSION, "started_at": _STARTED, "uptime_sec": int(time.time()) - _STARTED,
                "sales_total": _SALES["count"], "usdc_total": round(_SALES["usdc"], 6),
                "external": {"sales": _SALES["ext_count"], "usdc": round(_SALES["ext_usdc"], 6),
                             "paying_wallets": len(payers),
                             "repeat_wallets": sum(1 for c in payers.values() if c >= 2),
                             "wallets_short": {(w[:6] + "..." + w[-4:]): c for w, c in list(payers.items())[:20]},
                             "forwarded_usd": FORWARDED_USD,
                             "unforwarded_usd": round(max(0.0, _SALES["ext_usdc"] - FORWARDED_USD), 6),
                             "milestone_usd": MILESTONE_USD,
                             "milestone_reached": _SALES["ext_usdc"] - FORWARDED_USD >= MILESTONE_USD,
                             "daily_last_30": dict(sorted(_SALES["daily"].items())[-30:]),
                             "by_client_type": dict(_SALES["ext_by_client"]),
                             "organic": organic_sales()},
                "bridge_calls_by_day": dict(sorted(_BRIDGE["by_day"].items())),
                "bridge_calls_by_path": dict(_BRIDGE["by_path"]),
                "own_wallet_sales": {"sales": _SALES["self_count"], "usdc": round(_SALES["self_usdc"], 6)},
                "unknown_payer_sales": {"sales": _SALES["unk_count"], "usdc": round(_SALES["unk_usdc"], 6)},
                "quotes_daily_last_30": dict(sorted(_SALES["quotes_daily"].items())[-30:]),
                "last_sale_ts": _SALES["last_ts"],
                "sales_by_path": _SALES["by_path"],
                "quotes_since_start_by_path": dict(_QUOTES),
                "view_funnel": view_funnel(),   # replaces conversion_by_path: that divided all-time sales by views since the restart
                "lookers_by_day": lookers_summary(),
                "quote_classes": quote_classes(),
                "ask_unanswered": ask_misses_summary(),
                "cost_floor": {"facilitator_fee_usd": FACILITATOR_FEE_USD, "min_margin": COST_MARGIN,
                               "floor_usd_all_feeds": round(COST_MARGIN * FACILITATOR_FEE_USD, 6),
                               "ask_price_usd_by_topic": {t: int(ask_price({"q": ex})) / 1e6 for t, ex in (
                                   ("fx", "fx USD JPY"), ("tvl", "tvl aave"), ("chain", "chain Base"),
                                   ("cve", "CVE-2021-44228"), ("package", "package npm lodash 1.0.0"),
                                   ("funding", "funding BTC"), ("fear-greed", "fear-greed"), ("energy", "energy nl"))},
                               "rule": "direct costs only: facilitator fee x margin + model/paid-source cost; "
                                       "/v1/ask adds the price of the paid feed it answers from"},
                "history_archive": archive_summary(),
                "mcp_tool_calls": dict(_MCP_CALLS),
                "free_page_hits": dict(_FREE_HITS),
                "src_hits": {k: {r: list(v) for r, v in rows.items()} for k, rows in _SRC_HITS.items()},
                "home_readings": home_readings_summary(),
                "discovery_doc_reads": {k: dict(v) for k, v in _DOC_READS.items()},
                "note": ("quotes = unpaid 402 answers (agents and crawlers checking the price). own_wallet_sales are payments "
                         "from your own listed wallets (PAY_SELF_WALLETS, payTo) or before PAY_OUTSIDE_FROM_TS; unknown_payer_sales have no "
                         "payer address. Neither counts as outside demand or toward the milestone. quotes include your own and "
                         "Coinbase's checks, so read them as a trend, not as buyers.")}


X402LIST_VERIFY = os.getenv("X402LIST_VERIFY", "x402list-verify-313EexBZ298-TZlAToJto6lMViY1BRTqIRCNWOkJqK4")

EXAMPLE_AGENT_URL = "https://github.com/wdhens/trading-bot-nas/tree/main/examples/energy-agent"
SETTLE_DEADLINE_SEC = int(os.getenv("SETTLE_DEADLINE_SEC", "25"))
CHARGING_POLICY = ("Settled only after the answer is built: invalid input is refused before payment, an upstream "
                   "failure returns 502 and an answer slower than {} s returns 504, both unsettled (not charged). "
                   "A stale answer (served from the last good copy because the source is down) is delivered free "
                   "with meta.billable=false and never settled. Each paid answer carries a signed receipt and a meta "
                   "block (as_of_utc, staleness_seconds, stale, sources, missing_sources).").format(SETTLE_DEADLINE_SEC)
_load_sales()
_load_ask_misses()


# ─────────────────────────────────────────────────────────────
# CDP FACILITATOR AUTH (Ed25519 JWT, stdlib only — no pip needed on the NAS)
# ─────────────────────────────────────────────────────────────

_EP = 2 ** 255 - 19
_EL = 2 ** 252 + 27742317777372353535851937790883648493
_ED = -121665 * pow(121666, _EP - 2, _EP) % _EP


def _ed_add(P: Tuple, Q: Tuple) -> Tuple:
    a = (P[1] - P[0]) * (Q[1] - Q[0]) % _EP
    b = (P[1] + P[0]) * (Q[1] + Q[0]) % _EP
    c = 2 * P[3] * Q[3] * _ED % _EP
    d = 2 * P[2] * Q[2] % _EP
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _EP, g * h % _EP, f * g % _EP, e * h % _EP)


def _ed_mul(s: int, P: Tuple) -> Tuple:
    Q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            Q = _ed_add(Q, P)
        P = _ed_add(P, P)
        s >>= 1
    return Q


def _ed_base() -> Tuple:
    y = 4 * pow(5, _EP - 2, _EP) % _EP
    xx = (y * y - 1) * pow(_ED * y * y + 1, _EP - 2, _EP)
    x = pow(xx, (_EP + 3) // 8, _EP)
    if (x * x - xx) % _EP:
        x = x * pow(2, (_EP - 1) // 4, _EP) % _EP
    if x & 1:
        x = _EP - x
    return (x, y, 1, x * y % _EP)


_EB = _ed_base()


def _ed_encode(P: Tuple) -> bytes:
    zi = pow(P[2], _EP - 2, _EP)
    x, y = P[0] * zi % _EP, P[1] * zi % _EP
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def ed25519_sign(seed: bytes, msg: bytes) -> bytes:
    """RFC 8032 Ed25519. Uses `cryptography` if installed, else pure Python (fine for a few signs/sec)."""
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        return Ed25519PrivateKey.from_private_bytes(seed).sign(msg)
    except ImportError:
        pass
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a = (a & ((1 << 254) - 8)) | (1 << 254)
    A = _ed_encode(_ed_mul(a, _EB))
    r = int.from_bytes(hashlib.sha512(h[32:] + msg).digest(), "little") % _EL
    R = _ed_encode(_ed_mul(r, _EB))
    k = int.from_bytes(hashlib.sha512(R + A + msg).digest(), "little") % _EL
    return R + ((r + k * a) % _EL).to_bytes(32, "little")


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def cdp_jwt(method: str, url: str) -> str:
    """Bearer JWT for one CDP request (valid 120s), per CDP API-key auth docs."""
    if "BEGIN EC" in CDP_API_KEY_SECRET:
        raise RuntimeError("CDP key is ECDSA; create an Ed25519 CDP API key (the default) for this server")
    secret = base64.b64decode(CDP_API_KEY_SECRET)
    if len(secret) not in (32, 64):
        raise RuntimeError("CDP_API_KEY_SECRET must be the base64 Ed25519 secret from the CDP portal")
    u = urllib.parse.urlparse(url)
    now = int(time.time())
    header = {"alg": "EdDSA", "typ": "JWT", "kid": CDP_API_KEY_ID, "nonce": secrets.token_hex(16)}
    claims = {"sub": CDP_API_KEY_ID, "iss": "cdp", "aud": ["cdp_service"], "nbf": now, "exp": now + 120,
              "uris": ["{} {}{}".format(method.upper(), u.netloc, u.path)]}
    signing_input = "{}.{}".format(
        _b64url(json.dumps(header, separators=(",", ":")).encode()),
        _b64url(json.dumps(claims, separators=(",", ":")).encode()),
    )
    return signing_input + "." + _b64url(ed25519_sign(secret[:32], signing_input.encode("ascii")))


# ─────────────────────────────────────────────────────────────
# x402 v2 PAYMENT LOGIC (v1 clients still accepted)
# ─────────────────────────────────────────────────────────────

BAZAAR_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "properties": {
        "input": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "const": "http"},
                "method": {"type": "string", "enum": ["GET", "HEAD", "DELETE"]},
            },
            "required": ["type", "method"],
            "additionalProperties": False,
        },
        "output": {
            "type": "object",
            "properties": {"type": {"type": "string"}, "example": {"type": "object"}},
            "required": ["type"],
        },
    },
    "required": ["input"],
}

# Last Bazaar indexing result per path, from the facilitator's EXTENSION-RESPONSES header
_DISCOVERY_STATUS: Dict[str, Dict[str, Any]] = {}


def _icon_url() -> str:
    return ICON_URL or (PUBLIC_BASE_URL + "/icon.png" if PUBLIC_BASE_URL else "")


def _resource_url(feed: Dict) -> str:
    return PUBLIC_BASE_URL + feed["path"]


def _b64json(obj: Any) -> str:
    return base64.b64encode(json.dumps(obj, separators=(",", ":")).encode("utf-8")).decode("ascii")


# 3.40.0 (own discoverability checklist applied): Bazaar search ranks on serviceName, tags and description. Top
# hits use a route-specific serviceName (<=32 chars) and tags in the buyer's own words, so each route gets both.
ROUTE_NAMES = {
    "/v1/battery-report": "Dutch Home Battery Report", "/v1/defi": "DeFi TVL", "/v1/ask": "Ask a Data Question", "/v1/home-solar": "Home Solar Output (beta)",
    "/v1/as-of": "Point-in-Time Data Record", "/v1/discoverability-checklist": "Agent Discoverability Checklist",
    "/v1/credit": "Prepaid Data Credit", "/v1/event-risk": "Crypto Event Calendar",
    "/v1/nl-energy": "Dutch Electricity Prices", "/v1/nl-energy-cost": "EV Charging Cost NL",
    "/v1/nl-today": "Netherlands Today", "/v1/eu-energy": "EU Electricity Prices",
    "/v1/eu-warnings": "Weather Warnings Europe", "/v1/fx": "FX Exchange Rates (ECB)",
    "/v1/payments": "SEPA Payment Status", "/v1/signal": "Crypto Market Signal",
    "/v1/funding": "Crypto Funding Rate", "/v1/fear-greed": "Fear and Greed Index",
    "/v1/global": "Crypto Market Cap", "/v1/gas-pulse": "Gas Price ETH Base",
    "/v1/btc-network": "Bitcoin Fees and Mempool", "/v1/trending": "Trending Coins",
    "/v1/lighter-markets": "Perp DEX Markets", "/v1/lighter-funding": "Funding Rates Compared",
    "/v1/lighter-depth": "Order Book Depth", "/v1/crowding": "Crowded Longs and Shorts",
    "/v1/funding-arb": "Funding Rate Arbitrage", "/v1/positioning": "Open Interest Positioning",
    "/v1/stablecoins": "Stablecoin Supply and Depeg", "/v1/dex-volume": "DEX Volume",
    "/v1/fees": "Protocol Fees and Revenue", "/v1/yields": "Stablecoin Yield APY",
    "/v1/regime": "Crypto Market Regime", "/v1/security-changes": "New Exploited CVEs",
    "/v1/cve-risk": "CVE Exploit Probability", "/v1/package-risk": "Package Vulnerability Check",
    "/v1/dependency-risk": "Dependency Security Scan", "/v1/ns-trains": "Dutch Train Disruptions",
    "/v1/lending-rates": "Lending Rates Aave Compound", "/v1/stablecoin-peg": "Stablecoin Peg Check",
    "/v1/park-usd": "Where to Park USDC", "/v1/impermanent-loss": "Impermanent Loss Calculator", "/v1/pool-check": "LP Pool Fee APR Check",
    "/v1/aave": "Aave APY All Chains",
    "/v1/stablecoin-supply": "Stablecoin Supply by Chain",
    "/v1/liquidation-distance": "Liquidation Distance Aave Loop",
    "/v1/brief": "Crypto Market Brief",
    "/v1/token-risk": "Token Risk Flags EVM",
    "/v1/verdict": "Token and Pool Risk Verdict",
    "/v1/token-check": "Token Quick Check Pre-Trade",
    "/v1/token-verdict": "Token Risk Verdict",
    "/v1/token-track": "Token Tracking and Alerts",
    "/v1/pool-track": "LP Pool Tracking and Alerts",
    "/v1/pool-verdict": "LP Pool Risk Verdict",
    "/v1/funding-history": "Funding Rate History",
    "/v1/lighter-pool": "Lighter LLP Pool APY",
    "/v1/eth-staking": "ETH Liquid Staking Compare",
    "/v1/wallet-health": "Aave Wallet Health Factor",
    "/v1/aerodrome-pool": "Aerodrome Pool APR vs IL",
    "/v1/liquidation-levels": "Liquidation Levels Estimate",
    "/v1/macro-calendar": "Macro Calendar Fed Events",
    "/v1/liquidations": "Crypto Liquidations 3 CEXs",
}
ROUTE_NAMES.update(ROUTE_NAMES_EXTRA)
SEARCH_TAGS = {
    "/v1/token-check": ["honeypot flags", "token risk check", "pre-trade token check", "rug check", "token safety check"],
    "/v1/token-verdict": ["token risk verdict", "is this token safe", "rug check", "honeypot flags", "token security grade"],
    "/v1/pool-verdict": ["lp pool verdict", "should i provide liquidity", "defi pool risk", "uniswap pool risk", "impermanent loss"],
    "/v1/verdict": ["token verdict", "pool verdict", "defi risk grade", "rug check", "lp risk"],
    "/v1/battery-report": ["home battery", "thuisbatterij", "net metering netherlands", "saldering", "battery payback"],
    "/v1/funding": ["funding rates", "perp funding rate", "perpetual futures", "crypto funding rate", "binance"],
    "/v1/fear-greed": ["fear and greed", "fear greed index", "crypto sentiment", "market sentiment", "crypto"],
    "/v1/defi": ["defi tvl", "protocol tvl", "total value locked", "defi liquidity", "chain rotation"],
    "/v1/regime": ["market regime", "crypto market regime", "funding rates", "risk on risk off", "crowding"],
    "/v1/stablecoins": ["stablecoin supply", "stablecoin depeg", "stablecoin market cap", "usdt", "usdc"],
    "/v1/dex-volume": ["dex volume", "dex", "decentralized exchange", "defi", "trading volume"],
    "/v1/yields": ["defi yield", "apy", "stablecoin yield", "lending rate", "liquidity pool"],
    "/v1/fx": ["fx rate", "exchange rate", "currency conversion", "forex", "usd eur"],
    "/v1/gas-pulse": ["gas price", "ethereum gas", "base gas", "gas fee", "eip-1559"],
    "/v1/btc-network": ["bitcoin fees", "mempool", "bitcoin network", "sat per vbyte", "hashrate"],
    "/v1/package-risk": ["npm vulnerability", "package vulnerability", "pypi vulnerability", "dependency security", "cve"],
    "/v1/cve-risk": ["cve", "known exploited vulnerability", "cisa kev", "epss", "exploit probability"],
    "/v1/positioning": ["open interest", "long short ratio", "positioning", "futures", "derivatives"],
    "/v1/lighter-depth": ["order book depth", "orderbook", "slippage", "liquidity", "perpetuals"],
    "/v1/signal": ["crypto trading signal", "momentum", "market breadth", "crypto prices", "market data"],
    "/v1/nl-energy-cost": ["dynamic energy tariff", "ev charging cost", "cheapest hours", "electricity cost", "netherlands"],
    "/v1/home-solar": ["home solar output", "solar", "rooftop pv", "grid voltage", "energy"],
    "/v1/as-of": ["point in time data", "historical data", "archive", "audit", "provenance"],
    "/v1/ask": ["ask a question", "data question", "fx", "crypto price", "security"],
    "/v1/credit": ["prepaid credit", "api credit", "data api", "bundle", "discount"],
    "/v1/discoverability-checklist": ["agent discoverability", "x402 seller guide", "mcp registry", "llms.txt", "checklist"],
    "/v1/funding-arb": ["funding arbitrage", "funding rates", "cross venue funding", "perpetual futures", "crypto derivatives"],
    "/v1/crowding": ["leverage crowding", "positioning", "long short ratio", "funding rates", "crypto derivatives"],
    "/v1/liquidations": ["crypto liquidations", "liquidation data", "long liquidations", "short liquidations", "derivatives"],
    "/v1/eu-energy": ["european electricity prices", "day-ahead prices", "power prices europe", "energy", "electricity"],
    "/v1/nl-energy": ["dutch electricity prices", "netherlands energy", "power prices", "day-ahead prices", "electricity"],
    "/v1/opportunity/cross-market": ["bitcoin mining profitability", "mining break-even", "gpu compute", "electricity cost", "energy economics"],
    "/v1/lighter-funding": ["lighter funding rates", "funding rates", "perpetual futures", "crypto derivatives", "exchange funding"],
    "/v1/event-risk": ["event risk", "macro events", "crypto event calendar", "risk calendar", "volatility"],
}


# 3.108.0: Coinbase shows agents only hand-picked services by default and asks for a sentence saying WHEN to call, and
# for documented errors (docs.cdp.coinbase.com/x402/seller/get-discovered). First-party DeFi routes first.
USE_WHEN = {
    "/v1/aave": "Use before supplying or borrowing on one Aave market.",
    "/v1/lending-rates": "Use to pick a lending market.",
    "/v1/liquidation-distance": "Use before opening a loop.",
    "/v1/wallet-health": "Use before borrowing more, and daily while a loan is open.",
    "/v1/impermanent-loss": "Use before adding liquidity.",
    "/v1/aerodrome-pool": "Use before adding or staking liquidity on Base.",
    "/v1/pool-verdict": "Use before entering a pool.",
    "/v1/token-verdict": "Use before a swap into an unknown token.",
    "/v1/token-check": "Use right before each swap.",
    "/v1/stablecoin-peg": "Use before accepting or holding a stablecoin.",
    "/v1/stablecoin-supply": "Use to compare chains by dollars issued.",
    "/v1/park-usd": "Use to compare places for idle dollars.",
}


def feed_description(feed: Dict) -> str:
    d, w = str(feed["description"]), USE_WHEN.get(feed["path"], "")
    return d + " " + w if w and len(d) + 1 + len(w) <= 500 else d      # 500 = Bazaar limit


def resource_info(feed: Dict) -> Dict[str, Any]:
    info = {
        "url": _resource_url(feed),
        "description": feed_description(feed),
        "mimeType": "application/json",
        "serviceName": ROUTE_NAMES.get(feed["path"], SERVICE_NAME)[:32],
        "tags": (SEARCH_TAGS.get(feed["path"]) or feed.get("tags") or ["crypto", "market-data", "derivatives", "trading", "perpetuals"])[:5],  # per-feed tags where the shared ones do not fit
    }
    if _icon_url():
        info["iconUrl"] = _icon_url()
    return info


def output_example(feed: Dict) -> Dict[str, Any]:
    return {"timestamp": 1763670000, "cache": {"age_sec": 12, "stale": False}, "data": feed["example"]}


def _bazaar_schema(feed: Dict) -> Dict[str, Any]:
    req, opt = feed.get("params") or {}, feed.get("optional_params") or {}
    if not req and not opt:
        return BAZAAR_SCHEMA
    sch = json.loads(json.dumps(BAZAAR_SCHEMA))
    props = sch["properties"]["input"]["properties"]
    props["queryParams"] = {"type": "object",
                            "properties": {k: {"type": "string"} for k in list(req) + list(opt)},
                            "required": list(req)}
    return sch


def _json_shape(v: Any, depth: int = 0) -> Dict[str, Any]:
    """Small JSON Schema inferred from an example value, so listings show real field names."""
    if isinstance(v, bool):
        return {"type": "boolean"}
    if isinstance(v, (int, float)):
        return {"type": "number"}
    if isinstance(v, str):
        return {"type": "string"}
    if isinstance(v, list):
        return {"type": "array", **({"items": _json_shape(v[0], depth + 1)} if v and depth < 3 else {})}
    if isinstance(v, dict):
        out: Dict[str, Any] = {"type": "object"}
        if depth < 3:
            out["properties"] = {str(k): _json_shape(x, depth + 1) for k, x in list(v.items())[:25]}
        return out
    return {}


def bazaar_extension(feed: Dict) -> Dict[str, Any]:
    qp = dict(feed.get("params") or {}, **(feed.get("optional_params") or {}))
    ex = output_example(feed)
    return {
        "info": {
            "input": dict({"type": "http", "method": "GET"}, **({"queryParams": qp} if qp else {})),
            "output": {"type": "json", "example": ex, "schema": _json_shape(ex)},
        },
        "schema": _bazaar_schema(feed),
    }


# 3.90.0: more chains. Base stays first (and the only one on the CDP facilitator / Bazaar). Extra chains settle through
# the PayAI facilitator (no key). EXTRA_CHAINS="" switches them off. EVM chains reuse PAY_TO; Solana pays SOLANA_PAY_TO.
# Native Circle USDC only (6 decimals). Source for networks: facilitator.payai.network/supported (2026-12-19).
SOLANA_PAY_TO = os.getenv("SOLANA_ADDRESS", "FF8di96qZTeszrukDJSFRBcDcEyKvKMULt6gRqK8iAvz")
EXTRA_CHAINS = [c.strip().lower() for c in os.getenv("EXTRA_CHAINS", "polygon,arbitrum,avalanche,solana").split(",") if c.strip()]
EXTRA_EVM = {
    "polygon": ("eip155:137", "0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359", "USD Coin"),
    "arbitrum": ("eip155:42161", "0xaf88d065e77c8cC2239327C5EDb3A432268e5831", "USD Coin"),
    "avalanche": ("eip155:43114", "0xB97EF9Ef8734C71904D8002F8b6Bc66Dd9c48a6E", "USD Coin"),
}
SOLANA_NET = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"
SOLANA_USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
_SOL_FP: Dict[str, Any] = {"v": "", "ts": 0.0}


def _solana_fee_payer() -> str:
    """Fee payer the PayAI facilitator uses on Solana mainnet (cached 1 h). '' if unknown -> Solana is not offered."""
    now = time.time()
    if _SOL_FP["v"] and now - _SOL_FP["ts"] < 3600:
        return _SOL_FP["v"]
    if now - _SOL_FP["ts"] < 120:  # failed recently: do not hammer
        return _SOL_FP["v"]
    _SOL_FP["ts"] = now
    try:
        d = _http_get_json(PAYAI_FACILITATOR + "/supported", timeout=4)
        for k in (d or {}).get("kinds", []):
            if k.get("network") == SOLANA_NET and k.get("scheme") == "exact":
                fp = str((k.get("extra") or {}).get("feePayer") or "")
                if fp:
                    _SOL_FP["v"] = fp
    except Exception:
        pass
    return _SOL_FP["v"]


# 3.103.0: PayAI charges the payTo address a flat fee per settled payment (gas + margin, refreshed daily, 1,000 free
# credits = $1 first). A chain is offered only when the price is at least PAYAI_MIN_MULTIPLE x its fee, so each sale
# keeps at least half its price. When PayAI says the free credits are used up, the PayAI chains stop for PAYAI_OFF_SEC
# (topping up credits is a fund move for the person). Fallback fees = facilitator.payai.network/pricing on 2026-12-22.
PAYAI_FEE_FALLBACK = {"eip155:137": 0.0024, "eip155:42161": 0.00415, "eip155:43114": 0.00526, SOLANA_NET: 0.00076}
PAYAI_MIN_MULTIPLE = float(os.getenv("PAYAI_MIN_MULTIPLE", "2") or 2)
PAYAI_OFF_SEC = int(os.getenv("PAYAI_OFF_SEC", "86400") or 86400)
_PAYAI_FEES: Dict[str, Any] = {"v": {}, "ts": 0.0}
_PAYAI_OFF: Dict[str, Any] = {"until": 0.0, "reason": ""}


def _payai_fees() -> Dict[str, float]:
    """USD fee per 'exact' settle by network (cached 6 h; fallback table when /pricing is unreachable)."""
    now = time.time()
    if _PAYAI_FEES["v"] and now - _PAYAI_FEES["ts"] < 6 * 3600:
        return _PAYAI_FEES["v"]
    if now - _PAYAI_FEES["ts"] < 300:  # failed recently: do not hammer
        return _PAYAI_FEES["v"] or dict(PAYAI_FEE_FALLBACK)
    _PAYAI_FEES["ts"] = now
    try:
        d = _http_get_json(PAYAI_FACILITATOR + "/pricing", timeout=4)
        fees: Dict[str, float] = {}
        for r in (d or {}).get("rates", []):
            if r.get("scheme") == "exact" and r.get("transferMethod") in ("eip3009", "svm_transfer", None):
                fees[str(r.get("network"))] = max(fees.get(str(r.get("network")), 0.0), float(r.get("usd") or 0))
        for r in (d or {}).get("upcoming") or []:  # be safe: price against the higher of now and the next rate
            if r.get("scheme") == "exact" and str(r.get("network")) in fees:
                fees[str(r.get("network"))] = max(fees[str(r.get("network"))], float(r.get("usd") or 0))
        if fees:
            _PAYAI_FEES["v"] = fees
    except Exception:
        pass
    return _PAYAI_FEES["v"] or dict(PAYAI_FEE_FALLBACK)


def payai_chain_ok(network: str, price_atomic: Any) -> bool:
    if time.time() < _PAYAI_OFF["until"]:
        return False
    fee = _payai_fees().get(network, PAYAI_FEE_FALLBACK.get(network))
    if fee is None:
        return False
    try:
        return int(price_atomic) / 1e6 >= PAYAI_MIN_MULTIPLE * fee
    except (TypeError, ValueError):
        return False


def payai_status() -> Dict[str, Any]:
    off = time.time() < _PAYAI_OFF["until"]
    return {"off_until": int(_PAYAI_OFF["until"]) if off else 0, "reason": _PAYAI_OFF["reason"] if off else "",
            "fees_usd": _payai_fees(), "min_multiple": PAYAI_MIN_MULTIPLE}


def extra_accepts_v2(feed: Dict) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for c in EXTRA_CHAINS:
        if c in EXTRA_EVM and not payai_chain_ok(EXTRA_EVM[c][0], feed["price"]):
            continue
        if c == "solana" and not payai_chain_ok(SOLANA_NET, feed["price"]):
            continue
        if c in EXTRA_EVM:
            net, asset, name = EXTRA_EVM[c]
            out.append({"scheme": "exact", "network": net, "amount": feed["price"], "asset": asset, "payTo": PAY_TO,
                        "maxTimeoutSeconds": 60, "extra": {"name": name, "version": "2"}})
        elif c == "solana" and SOLANA_PAY_TO:
            fp = _solana_fee_payer()
            if fp:
                out.append({"scheme": "exact", "network": SOLANA_NET, "amount": feed["price"], "asset": SOLANA_USDC,
                            "payTo": SOLANA_PAY_TO, "maxTimeoutSeconds": 60, "extra": {"feePayer": fp}})
    return out


def requirements_for(payload: Dict, feed: Dict) -> Dict[str, Any]:
    """The accepts entry the buyer chose (payload.accepted.network); Base when absent or unknown."""
    net = str((payload.get("accepted") or {}).get("network") or "")
    for a in extra_accepts_v2(feed):
        if _same(a["network"], net):
            return a
    return accepts_v2(feed)


def accepts_v2(feed: Dict) -> Dict[str, Any]:
    return {
        "scheme": "exact",
        "network": NETWORK,
        "amount": feed["price"],
        "asset": USDC_BASE,
        "payTo": PAY_TO,
        "maxTimeoutSeconds": 60,
        "extra": {"name": "USD Coin", "version": "2"},  # USDC EIP-712 domain on Base
    }


def payment_required_v2(feed: Dict, error: str) -> Dict[str, Any]:
    return {
        "x402Version": 2,
        "error": error,
        "resource": resource_info(feed),
        "accepts": [accepts_v2(feed)] + extra_accepts_v2(feed),
        "extensions": {"bazaar": bazaar_extension(feed)},
    }


# 3.42.2: the DSM nginx reverse proxy refuses upstream responses whose headers exceed one 4 KB buffer ("upstream
# sent too big header" -> HTML 502), which broke the 402 of /v1/defi, /v1/regime and /v1/package-risk once the
# Bazaar metadata grew. The PAYMENT-REQUIRED header therefore carries a slim copy (no Bazaar extension, short
# description) whenever the full one is large; the 402 BODY keeps everything, and attach_discovery puts the full
# resource + extension back on the settled payload so Bazaar indexing is unchanged.
PR_HEADER_MAX = int(os.getenv("PR_HEADER_MAX", "2800"))


def payment_required_header(pr: Dict[str, Any]) -> str:
    """3.42.3: slim in steps and KEEP the Bazaar extension (the CDP validator and crawlers read it from this
    header: 3.42.2 dropped it and 27 routes failed 'has_bazaar_extension'). Step 1 drops only the advisory
    output example/schema; step 2 also shortens the resource; dropping the extension is the last resort."""
    full = _b64json(pr)
    if len(full) <= PR_HEADER_MAX:
        return full
    slim = json.loads(json.dumps(pr))
    baz = ((slim.get("extensions") or {}).get("bazaar") or {})
    if isinstance(baz.get("info"), dict):
        baz["info"].pop("output", None)
    h = _b64json(slim)
    if len(h) <= PR_HEADER_MAX:
        return h
    res = dict(slim.get("resource") or {})
    for k in list(res):
        if k not in ("url", "description", "mimeType"):
            res.pop(k)
    if len(str(res.get("description") or "")) > 160:
        res["description"] = str(res["description"])[:157] + "..."
    slim["resource"] = res
    h = _b64json(slim)
    if len(h) <= PR_HEADER_MAX:
        return h
    # 3.90.0: before losing the Bazaar extension, keep only Base in the header (the body still lists every chain)
    slim["accepts"] = list(slim.get("accepts") or [])[:1]
    h = _b64json(slim)
    if len(h) <= PR_HEADER_MAX:
        return h
    slim.pop("extensions", None)
    return _b64json(slim)


def requirements_v1(feed: Dict) -> Dict[str, Any]:
    return {
        "scheme": "exact",
        "network": "base",
        "maxAmountRequired": feed["price"],
        "resource": _resource_url(feed),
        "description": feed["description"],
        "mimeType": "application/json",
        "payTo": PAY_TO,
        "maxTimeoutSeconds": 60,
        "asset": USDC_BASE,
        "outputSchema": {"input": {"type": "http", "method": "GET", "discoverable": True},
                         "output": output_example(feed)},
        "extra": {"name": "USD Coin", "version": "2"},
    }


def parse_payment_header(headers: Any) -> Tuple[Optional[Dict], int, str]:
    v2 = headers.get("PAYMENT-SIGNATURE")
    v1 = headers.get("X-PAYMENT")
    raw = v2 or v1
    if not raw:
        return None, 2, "PAYMENT-SIGNATURE header is required"
    try:
        raw = raw.strip()
        payload = json.loads(base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8"))
    except Exception:
        return None, (2 if v2 else 1), "Malformed payment header (expected base64-encoded JSON)"
    if not isinstance(payload, dict):
        return None, (2 if v2 else 1), "Malformed payment payload"
    try:
        version = int(payload.get("x402Version") or (2 if v2 else 1))
    except (TypeError, ValueError):
        version = 2 if v2 else 1
    return payload, version, ""


def _same(a: Any, b: Any) -> bool:
    return str(a or "").lower() == str(b or "").lower()


def check_payload_matches(payload: Dict, version: int, feed: Dict) -> str:
    """Cheap local check before calling the facilitator. Returns '' if OK, else the reason."""
    if version >= 2:
        acc = payload.get("accepted") or {}
        want = requirements_for(payload, feed)
        for k in ("scheme", "network", "amount", "asset", "payTo"):
            if not _same(acc.get(k), want[k]):
                return "Payment does not match requirements ({} mismatch)".format(k)
    else:
        if payload.get("scheme") != "exact" or payload.get("network") not in ("base", NETWORK):
            return "Payment does not match requirements (scheme/network)"
    return ""


def _facilitator_post(op: str, body: Dict, base: str = "") -> Tuple[Dict, Dict[str, str]]:
    base = (base or FACILITATOR_BASE).rstrip("/")
    url = "{}/{}".format(base, op)
    headers = {}
    if base.startswith(CDP_FACILITATOR) and CDP_API_KEY_ID and CDP_API_KEY_SECRET and base.startswith(CDP_FACILITATOR):
        headers["Authorization"] = "Bearer " + cdp_jwt("POST", url)
    res, hdrs = _http_post(url, body, timeout=12, headers=headers)
    return (res if isinstance(res, dict) else {}), hdrs


def _facilitator_body(payload: Dict, version: int, feed: Dict) -> Dict:
    reqs = requirements_for(payload, feed) if version >= 2 else requirements_v1(feed)
    return {"x402Version": version, "paymentPayload": payload, "paymentRequirements": reqs}


def _facilitator_for(payload: Dict, version: int, feed: Dict) -> str:
    """Base uses the configured facilitator; the extra chains use PayAI."""
    if version >= 2 and not _same(requirements_for(payload, feed).get("network"), NETWORK):
        return PAYAI_FACILITATOR
    return FACILITATOR_BASE


def verify_payment(payload: Dict, version: int, feed: Dict) -> Tuple[bool, str]:
    try:
        res, _ = _facilitator_post("verify", _facilitator_body(payload, version, feed), _facilitator_for(payload, version, feed))
    except Exception as exc:
        return False, "Facilitator error: {}".format(str(exc)[:200])
    if not res.get("isValid"):
        return False, res.get("invalidReason") or res.get("errorMessage") or "Verification failed"
    return True, "verified"


def settle_payment(payload: Dict, version: int, feed: Dict) -> Tuple[bool, str, Optional[Dict]]:
    try:
        res, hdrs = _facilitator_post("settle", _facilitator_body(payload, version, feed), _facilitator_for(payload, version, feed))
    except Exception as exc:
        return False, "Facilitator error: {}".format(str(exc)[:200]), None
    ext = hdrs.get("EXTENSION-RESPONSES")
    if ext:
        try:
            decoded = json.loads(base64.b64decode(ext + "=" * (-len(ext) % 4)).decode("utf-8"))
        except Exception:
            decoded = {"raw": ext[:300]}
        _DISCOVERY_STATUS[feed["path"]] = {"ts": int(time.time()), "bazaar": decoded.get("bazaar", decoded)}
    via_payai = _facilitator_for(payload, version, feed) == PAYAI_FACILITATOR
    reason = str(res.get("errorReason") or res.get("error") or "")
    if via_payai and "free_tier_exhausted" in reason:
        _PAYAI_OFF.update({"until": time.time() + PAYAI_OFF_SEC, "reason": reason[:120]})
        print("payai: free credits used up, extra chains off for {} s (top-up = fund move)".format(PAYAI_OFF_SEC), flush=True)
    # PayAI must say success explicitly (a 4xx JSON body without 'success' is not a settlement)
    if (res.get("success") is not True) if via_payai else (not res.get("success", True)):
        return False, reason or "Settlement failed", None
    return True, "settled", res


def attach_discovery(payload: Dict, version: int, feed: Dict) -> None:
    """Bazaar indexes from the *settled* payload's resource + extensions.bazaar. Many clients don't echo
    them, so fill them in from our own declaration when missing (they are not part of the signature)."""
    if version >= 2:
        res = payload.get("resource")
        # a client may echo the slim header copy (3.42.2): always index with our full declaration
        payload["resource"] = dict(res, **resource_info(feed)) if isinstance(res, dict) else resource_info(feed)
        ext = payload.get("extensions")
        if not isinstance(ext, dict):
            ext = {}
            payload["extensions"] = ext
        # 3.108.0: a client echoes the header copy, which has no output example, so the index never got one
        have = ext.get("bazaar")
        if not (isinstance(have, dict) and isinstance(have.get("info"), dict) and have["info"].get("output")):
            ext["bazaar"] = bazaar_extension(feed)


# ─────────────────────────────────────────────────────────────
# DISCOVERY SURFACES (free): /.well-known/x402, /openapi.json, /llms.txt, /icon.png, /
# ─────────────────────────────────────────────────────────────

def _tier_line(tier: str) -> str:
    return "${:.3f} USDC".format(int(_TIER_PRICE[tier]) / 1e6)


# ─────────────────────────────────────────────────────────────
# SIGNED DATA RECEIPTS (3.6.0): every paid answer carries an Ed25519 signature over the path, the time and a
# SHA-256 of the canonical data, so an agent can later prove what it was sold and when. Pure-Python Ed25519
# (RFC 8032). The signing key is a server key in DATA_DIR/receipt-key.hex, NOT a wallet key; it holds no funds.
# ─────────────────────────────────────────────────────────────
_ED_P = 2 ** 255 - 19
_ED_L = 2 ** 252 + 27742317777372353535851937790883648493
_ED_D = -121665 * pow(121666, _ED_P - 2, _ED_P) % _ED_P
_ED_I = pow(2, (_ED_P - 1) // 4, _ED_P)


def _ed_xrecover(y: int, sign: int) -> int:
    xx = (y * y - 1) * pow(_ED_D * y * y + 1, _ED_P - 2, _ED_P) % _ED_P
    x = pow(xx, (_ED_P + 3) // 8, _ED_P)
    if (x * x - xx) % _ED_P:
        x = x * _ED_I % _ED_P
    if x & 1 != sign:
        x = _ED_P - x
    return x


_ED_BY = 4 * pow(5, _ED_P - 2, _ED_P) % _ED_P
_ED_B = (_ed_xrecover(_ED_BY, 0), _ED_BY, 1, _ed_xrecover(_ED_BY, 0) * _ED_BY % _ED_P)


def _ed_add(P, Q):
    x1, y1, z1, t1 = P
    x2, y2, z2, t2 = Q
    a = (y1 - x1) * (y2 - x2) % _ED_P
    b = (y1 + x1) * (y2 + x2) % _ED_P
    c = 2 * t1 * t2 * _ED_D % _ED_P
    dd = 2 * z1 * z2 % _ED_P
    e, f, g, h = b - a, dd - c, dd + c, b + a
    return (e * f % _ED_P, g * h % _ED_P, f * g % _ED_P, e * h % _ED_P)


def _ed_mul(s: int, P):
    Q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            Q = _ed_add(Q, P)
        P = _ed_add(P, P)
        s >>= 1
    return Q


def _ed_encode(P) -> bytes:
    x, y, z, _ = P
    zi = pow(z, _ED_P - 2, _ED_P)
    x, y = x * zi % _ED_P, y * zi % _ED_P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _ed_decode(b: bytes):
    y = int.from_bytes(b, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _ed_xrecover(y, sign)
    return (x, y, 1, x * y % _ED_P)


def _ed_secret_expand(seed: bytes):
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def ed25519_public(seed: bytes) -> bytes:
    a, _ = _ed_secret_expand(seed)
    return _ed_encode(_ed_mul(a, _ED_B))


def ed25519_sign(seed: bytes, msg: bytes) -> bytes:
    a, prefix = _ed_secret_expand(seed)
    A = _ed_encode(_ed_mul(a, _ED_B))
    r = int.from_bytes(hashlib.sha512(prefix + msg).digest(), "little") % _ED_L
    R = _ed_encode(_ed_mul(r, _ED_B))
    h = int.from_bytes(hashlib.sha512(R + A + msg).digest(), "little") % _ED_L
    return R + int.to_bytes((r + h * a) % _ED_L, 32, "little")


def ed25519_verify(pub: bytes, msg: bytes, sig: bytes) -> bool:
    try:
        R, S = sig[:32], int.from_bytes(sig[32:], "little")
        if S >= _ED_L:
            return False
        A = _ed_decode(pub)
        h = int.from_bytes(hashlib.sha512(R + pub + msg).digest(), "little") % _ED_L
        return _ed_encode(_ed_mul(S, _ED_B)) == _ed_encode(_ed_add(_ed_decode(R), _ed_mul(h, A)))
    except Exception:  # noqa: BLE001
        return False


RECEIPT_KEY_FILE = os.path.join(DATA_DIR, "receipt-key.hex")
_RECEIPT_SEED: Optional[bytes] = None


def receipt_seed() -> bytes:
    global _RECEIPT_SEED
    if _RECEIPT_SEED is None:
        try:
            _RECEIPT_SEED = bytes.fromhex(open(RECEIPT_KEY_FILE).read().strip())
        except (OSError, ValueError):
            seed = secrets.token_bytes(32)
            try:  # O_EXCL: never overwrite a key another process just created
                fd = os.open(RECEIPT_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as fh:
                    fh.write(seed.hex())
                _RECEIPT_SEED = seed
            except FileExistsError:
                time.sleep(0.2)
                _RECEIPT_SEED = bytes.fromhex(open(RECEIPT_KEY_FILE).read().strip())
            except OSError:
                _RECEIPT_SEED = seed
    return _RECEIPT_SEED


def canonical_sha256(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def make_receipt(path: str, ts: int, data: Any, payer: Optional[str] = None) -> Dict[str, Any]:
    signed = {"service": SERVICE_NAME, "url": (PUBLIC_BASE_URL or "") + path, "timestamp": ts,
              "data_sha256": canonical_sha256(data), "payer": payer}
    msg = json.dumps(signed, sort_keys=True, separators=(",", ":")).encode("utf-8")
    seed = receipt_seed()
    return {"alg": "ed25519", "signed": signed, "signature": base64.b64encode(ed25519_sign(seed, msg)).decode(),
            "public_key_hex": ed25519_public(seed).hex(), "key_info": "/v1/signing-key",
            "how_to_verify": "Ed25519-verify signature over JSON(signed, sort_keys, no spaces); "
                             "data_sha256 = sha256 of JSON(data, sort_keys, no spaces)."}


def signing_key_doc() -> Dict[str, Any]:
    return {"alg": "ed25519", "public_key_hex": ed25519_public(receipt_seed()).hex(), "service": SERVICE_NAME,
            "purpose": "Signs a receipt on every paid answer: proof of what data was delivered and when. "
                       "This is not a wallet key and controls no funds.",
            "message": "JSON of receipt.signed with sorted keys and separators (',', ':')",
            "data_hash": "receipt.signed.data_sha256 = sha256 of JSON(data) with sorted keys and separators (',', ':')"}


# ─────────────────────────────────────────────────────────────
# FREE MCP ENDPOINT (3.8.0): POST /mcp (Streamable HTTP, JSON responses, stateless). A shop window for
# MCP directories and agent app stores: small free teaser tools built from the same cache as the paid
# feeds (no extra upstream load), and a catalog tool that points to the full paid x402 endpoints.
# ─────────────────────────────────────────────────────────────
MCP_PROTOCOL = "2025-06-18"


def _teaser(key: str) -> Dict:
    f = FEEDS_BY_KEY[key]
    data, meta = _cached(f["key"], f["ttl"], f["builder"])
    return data


def _upsell(path: str) -> str:
    f = FEEDS_BY_PATH[path]
    return "Full data: GET {}{} via x402 for ${:.3f} USDC on Base.".format(PUBLIC_BASE_URL, path, int(f["price"]) / 1e6)


def mcp_tool_nl_cheapest(args: Dict) -> Dict:
    d = _teaser("nl_energy")
    w3 = [w for w in (d.get("cheapest_windows") or []) if w.get("hours") == 3]
    return {"now": d.get("now"), "cheapest_3h_window": w3[0] if w3 else None,
            "tomorrow_published": d.get("tomorrow_published"), "unit": d.get("unit"),
            "more": _upsell("/v1/nl-energy") + " Adds 1/2/4h windows, every hourly price, incl. VAT, priciest hours."}


def mcp_tool_event_risk(args: Dict) -> Dict:
    d = _teaser("event_risk")
    return {"risk_level": d.get("risk_level"), "why": d.get("why"), "next_high_impact": d.get("next_high_impact"),
            "more": _upsell("/v1/event-risk") + " Adds the full calendar and recent exploits."}


def mcp_tool_defi_regime(args: Dict) -> Dict:
    d = _teaser("defi_tvl")
    return {"total": d.get("total"),
            "more": _upsell("/v1/defi") + " Adds chains, categories, 7d movers and top 20 protocols."}


def mcp_tool_cve_kev(args: Dict) -> Dict:
    cve = str((args or {}).get("cve") or "").strip().upper()
    if not _CVE_RE.match(cve):
        raise McpInputError("cve must look like CVE-2021-44228")
    k = kev_catalog().get(cve)
    return {"cve": cve, "known_exploited_in_cisa_kev": k is not None,
            "date_added": (k or {}).get("date_added"), "source": "CISA KEV (CC0)",
            "more": _upsell("/v1/cve-risk") + " Adds EPSS exploit probability, required action and a patch priority. "
                    "For dependencies see /v1/package-risk."}


def mcp_tool_catalog(args: Dict) -> Dict:
    return {"how_to_pay": "Each endpoint is a plain GET; an unpaid request returns HTTP 402 with x402 payment "
                          "requirements (USDC on Base). You are only charged when data is delivered.",
            "endpoints": [{"url": PUBLIC_BASE_URL + f["path"], "title": f.get("title"),
                           "price_usd": int(f["price"]) / 1e6, "description": f.get("description")} for f in FEEDS]}


class McpInputError(ValueError):
    """Bad tool arguments from the caller (shown as Invalid input, not as an outage)."""


def mcp_tool_ask(args: Dict) -> Dict:
    """Free: check and route a question, and return the exact paid URL. The answer itself is the paid /v1/ask."""
    q = str((args or {}).get("q") or "")
    route, err = ask_parse(q)
    if route is None:
        record_ask_miss(q, err)
        raise McpInputError(err)
    feed = FEEDS_BY_PATH["/v1/ask"]
    return {"question": " ".join(q.split()), "valid": True, "routes_to": route["path"],
            "paid_answer_url": _resource_url(feed) + "?" + urllib.parse.urlencode({"q": " ".join(q.split())}),
            "price_usd": int(ask_price({"q": q})) / 1e6, "network": NETWORK,
            "how_to_pay": "GET the URL; HTTP 402 returns x402 payment requirements (USDC on Base). Charged only when data is delivered."}


_MCP_CTX = threading.local()   # client ip of the current /mcp request (for the per-client trial quota)


def mcp_tool_get_data(args: Dict) -> Dict:
    """3.37.0: the real answer inside MCP. Paid from a prepaid credit token, or as one of the client's 5 free trial
    answers (same quota as X-Trial: 1 over HTTP). Otherwise returns the x402 URL and price."""
    args = args or {}
    feed = FEEDS_BY_PATH.get(str(args.get("feed") or ""))
    if not feed or feed["key"] in NO_TOKEN_KEYS:
        raise McpInputError("feed must be a /v1 path from paid_data_catalog, e.g. /v1/eu-energy")
    raw = args.get("params") or {}
    if not isinstance(raw, dict):
        raise McpInputError("params must be an object, e.g. {\"zone\": \"NL\"}")
    params: Dict[str, str] = {}
    if feed.get("validate"):
        params, perr = feed["validate"]({str(k): [str(v)] for k, v in raw.items()})
        if params is None:
            raise McpInputError("params: " + perr)
    elif raw:
        raise McpInputError("This feed takes no params")
    if params and feed.get("price_fn"):
        feed = dict(feed, price=feed["price_fn"](params))
    price = int(feed["price"])
    token = str(args.get("credit_token") or "").strip()
    url = _resource_url(feed) + ("?" + urllib.parse.urlencode(params) if params else "")
    if token:
        ok, rem, cerr = credit_charge(token, price, commit=False, path=feed["path"])
        if not ok:
            raise McpInputError(cerr)
    if not token and feed.get("no_trial"):
        return {"feed": feed["path"], "paid": False, "reason": "No free trial for this one-off answer",
                "paid_url": url, "price_usd": price / 1e6, "network": NETWORK}
    data, meta = build_feed_answer(feed, params or None)   # upstream failure raises: nothing deducted or used
    out: Dict[str, Any] = {"feed": feed["path"], "url": url, "data": data, "cache": meta,
                           "schema_version": SCHEMA_VERSION.get(feed["path"], 1)}
    if token and meta.get("stale"):
        out["stale"] = True
        out["credit"] = {"charged_usd": 0, "why": "stale answer, not charged"}
    elif token:
        ok, rem, cerr = credit_charge(token, price, path=feed["path"])
        if not ok:
            raise McpInputError(cerr)
        out["pass" if token_is_pass(token) else "credit"] = {"valid": True, "charged_usd": 0} if token_is_pass(token) \
            else {"charged_usd": price / 1e6, "remaining_usd": rem / 1e6}
    elif feed.get("no_trial"):
        return {"feed": feed["path"], "paid": False, "reason": "No free trial for this one-off answer",
                "paid_url": url, "price_usd": price / 1e6, "network": NETWORK}
    else:
        ok, left, terr = trial_take(getattr(_MCP_CTX, "ip", "") or "mcp")
        if not ok:
            return {"feed": feed["path"], "paid": False, "reason": terr, "paid_url": url, "price_usd": price / 1e6,
                    "network": NETWORK, "how_to_pay": "GET paid_url; HTTP 402 returns x402 requirements (USDC on Base). "
                    "Or buy credit at /v1/credit ($0.50 buys $0.60) and pass credit_token."}
        out["trial"] = {"free_answers_left": left}
    out.update(answer_extras(feed))
    return out


MCP_TOOLS = [
    {"name": "nl_energy_cheapest_hours", "fn": mcp_tool_nl_cheapest,
     "description": "Free. What: current Dutch (NL) wholesale electricity price, how it compares with today, and the cheapest 3-hour window ahead. When: scheduling EV charging, a heat pump, home battery or appliances in the Netherlands. Input: none. Output: price now (EUR/kWh), level vs today, cheapest window start/end and average. Copyable example agent: https://github.com/wdhens/trading-bot-nas/tree/main/examples/energy-agent"},
    {"name": "crypto_event_risk", "fn": mcp_tool_event_risk,
     "description": "Free. What: crypto event risk level (normal, elevated or high) with the reasons and the next high-impact event, such as an FOMC decision. When: before opening or resizing a crypto position. Input: none. Output: risk_level, reasons, next_event with UTC time."},
    {"name": "defi_regime", "fn": mcp_tool_defi_regime,
     "description": "Free. What: total DeFi TVL with 1d/7d/30d change and a risk_on, neutral or risk_off label. When: a quick DeFi market backdrop. Input: none. Output: total_tvl_usd, changes in %, regime label."},
    {"name": "cve_known_exploited", "fn": mcp_tool_cve_kev,
     "schema": {"type": "object", "properties": {"cve": {"type": "string", "description": "CVE id, e.g. CVE-2021-44228"}}, "required": ["cve"], "additionalProperties": False},
     "description": "Free. What: checks whether a CVE is in the CISA Known Exploited Vulnerabilities catalog. When: triaging a vulnerability or deciding patch urgency. Input: cve, e.g. CVE-2021-44228. Output: known_exploited_in_cisa_kev (true/false), date_added, and the paid URL for EPSS and patch priority."},
    {"name": "ask", "fn": mcp_tool_ask,
     "schema": {"type": "object", "properties": {"q": {"type": "string", "description": "Fixed-format question: fx USD JPY 100 | tvl aave | chain Base | cve CVE-2021-44228 | package npm lodash 4.17.20 | funding BTC | price ETH | energy DE-LU | weather NL | fear-greed"}}, "required": ["q"], "additionalProperties": False},
     "description": "Free check, paid answer. What: validates a short data question and returns the exact x402 URL and price that answers it. When: you need one fact (an FX rate, a protocol's TVL, CVE or package risk, a coin's price or funding, EU power price or weather warnings) without picking a feed. Input: q, e.g. 'fx USD JPY 100', 'tvl aave', 'price ETH', 'energy DE-LU', 'weather NL'. Output: valid, routes_to, paid_answer_url, price_usd."},
    {"name": "get_data", "fn": mcp_tool_get_data,
     "schema": {"type": "object", "properties": {
         "feed": {"type": "string", "description": "Feed path from paid_data_catalog, e.g. /v1/eu-energy, /v1/regime, /v1/funding"},
         "params": {"type": "object", "description": "Optional query params, e.g. {\"zone\": \"NL\"} or {\"coin\": \"ETH\"}", "additionalProperties": {"type": "string"}},
         "credit_token": {"type": "string", "description": "Optional prepaid token adt_... from /v1/credit; the feed price is deducted"}},
         "required": ["feed"], "additionalProperties": False},
     "description": "Full answer, first 5 free. What: returns the complete answer of any paid feed (same data as the x402 endpoint) inside MCP. When: you want the data now without wiring x402. Input: feed (path), optional params, optional credit_token. Output: data, refresh_after_sec, related feeds; without a token, uses this client's 5 free trial answers, then returns the paid URL and price."},
    {"name": "check_token_or_pool", "fn": mcp_tool_check_token_or_pool,
     "schema": {"type": "object", "properties": {
         "token": {"type": "string", "description": "Token contract address, 0x plus 40 hex characters. Give token or pool, not both"},
         "pool": {"type": "string", "description": "Pool as a symbol pair, e.g. ETH-USDC"},
         "chain": {"type": "string", "description": "Chain name, e.g. base (default), ethereum, arbitrum"}},
         "additionalProperties": False},
     "description": "Free. What: token risk check or liquidity pool risk check, read from chain state: contract powers (mint, pause, blacklist, proxy), liquidity, peg and, for a pool, fees against expected impermanent loss. When: before buying a token, routing funds into it or providing liquidity (rug check; on Base a simulated buy and sale shows honeypots and hidden taxes). Input: token (0x address) or pool (ETH-USDC), optional chain. Output: decision, reason, confidence, level per dimension, a shareable URL and the paid URL for the full answer. Limits: a few new checks per hour per client."},
    {"name": "verdict_sample", "fn": mcp_tool_verdict_sample,
     "description": "Free. What: shows the shape of the paid token and pool verdict (decision, four dimensions, confidence, not_checked) with a cached example. When: before buying a token or LP position verdict. Input: none. Output: example answer, the four possible decisions and the paid URLs and prices."},
    {"name": "paid_data_catalog", "fn": mcp_tool_catalog,
     "description": "Free. What: lists every paid x402 data endpoint with title, price and description. When: discovering which paid data is available before buying. Input: none. Output: a list of feeds with path, url, price_usd and description."},
]
MCP_BY_NAME = {t["name"]: t for t in MCP_TOOLS}
_MCP_CALLS: Dict[str, int] = {}
_FREE_HITS: Dict[str, int] = {}

# 3.100.1: channel source tags. A link like /check?src=x counts one visit for source "x" on route "/check" in
# /v1/stats src_hits {src: {route: [humans, bots]}}. Tag is lower-case [a-z0-9_-], max 24 chars; at most 40 distinct
# tags and 40 routes per tag (extra ones are dropped, never an error). No IP or user data is stored. Tags in use:
# ops/LINKS.json in the project files (x, news, hf, ha, gh, dev, forum, dir, skill, plugin).
_SRC_HITS: Dict[str, Dict[str, list]] = {}
_SRC_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")


def count_src(raw_path: str, user_agent) -> None:
    if "src=" not in raw_path:
        return
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(raw_path).query)
        src = ((qs.get("src") or [""])[0]).strip().lower()
        if not _SRC_RE.match(src):
            return
        segs = urllib.parse.urlparse(raw_path).path.rstrip("/").split("/")
        route = "/" + "/".join(segs[1:3] if len(segs) > 2 and segs[1] == "v1" else segs[1:2])
        bot = client_family(user_agent).startswith("bot:")
        with _STATS_LOCK:
            if src not in _SRC_HITS and len(_SRC_HITS) >= 40:
                return
            rows = _SRC_HITS.setdefault(src, {})
            if route not in rows and len(rows) >= 40:
                return
            rows.setdefault(route, [0, 0])[1 if bot else 0] += 1
    except Exception:  # noqa: BLE001 - tags must never break a request
        return
_DOC_READS: Dict[str, Dict[str, int]] = {}   # 3.40.0: reads of discovery docs by client kind (in memory)
DISCOVERY_DOCS = {"/llms.txt", "/openapi.json", "/.well-known/x402", "/.well-known/agent-card.json",
                  "/.well-known/agent.json", "/skill.md", "/v1/feeds", "/discoverability", "/mcp"}   # 3.39.0: free teaser pages (in memory, resets on restart)


# ─────────────────────────────────────────────────────────────
# PUBLIC CONNECTORS (3.107.0): two focused MCP endpoints for people, made for the Claude and ChatGPT directories.
# /mcp/energy = European power prices and a charging planner; /mcp/patch = which known vulnerability to fix first.
# Free, no key, read-only. Their answers carry no prices, paid links or crypto content (directory rules), and they
# read the same caches as the paid feeds, so they add little upstream load.
# ─────────────────────────────────────────────────────────────
_ZONE_UTC = {"PT": 0, "FI": 2, "EE": 2}      # winter offset per zone; every other zone we carry is UTC+1
_COUNTRY_NAMES = {"NETHERLANDS": "NL", "BELGIUM": "BE", "GERMANY": "DE", "LUXEMBOURG": "DE-LU", "LU": "DE-LU", "FRANCE": "FR",
                  "AUSTRIA": "AT", "SWITZERLAND": "CH", "POLAND": "PL", "CZECHIA": "CZ", "DENMARK": "DK", "DK": "DK",
                  "NORWAY": "NO", "SWEDEN": "SE", "FINLAND": "FI", "SPAIN": "ES", "PORTUGAL": "PT", "ITALY": "IT",
                  "HUNGARY": "HU", "SLOVENIA": "SI", "ESTONIA": "EE"}
ENERGY_CREDIT = "Energy-Charts (Fraunhofer ISE); data CC BY 4.0 Bundesnetzagentur | SMARD.de"
ENERGY_NOTE = ("Wholesale day-ahead prices, excluding taxes, grid fees and supplier markup, so a household bill is higher. "
               "The cheapest hours are normally the same on a contract that follows the hourly market price.")


def _zone_local(z: str, ts: int) -> str:
    off = _ZONE_UTC.get(z, 1) + (1 if _eu_dst(ts) else 0)
    return time.strftime("%a %Y-%m-%d %H:%M", time.gmtime(ts + off * 3600))


def _conn_open(z: str) -> bool:
    """False only when the source answered for this zone without an open licence; a zone still loading counts as open."""
    c = _EU_ZONES.get(z) or {}
    return not c.get("unix") or eu_license_ok(c.get("license", ""))


def _conn_zones(raw: Any) -> List[str]:
    q, have = str(raw or "").strip().upper()[:20], ", ".join(z for z in EU_ZONES if _conn_open(z))
    if not q:
        raise McpInputError("zone is required, for example NL, DE or DK1. Zones: " + have)
    zs = _zones_for(_COUNTRY_NAMES.get(q, q))
    if not zs:
        raise McpInputError("Unknown zone '{}'. Zones: {}".format(q, have))
    if not any(_conn_open(z) for z in zs):
        raise McpInputError("{} is not covered, because its prices have no open licence. Zones: {}".format(", ".join(zs), have))
    return zs


def _conn_points(z: str) -> Tuple[List[Tuple[int, float]], int]:
    """(slot start, EUR/kWh) sorted, and the slot length in seconds. Only zones whose source states an open licence."""
    c = _EU_ZONES.get(z) or {}
    if not c.get("unix"):
        raise RuntimeError("prices for {} are not loaded yet, try again in a few minutes".format(z))
    if not eu_license_ok(c.get("license", "")):
        raise RuntimeError("prices for {} have no open licence right now, so they are not shown".format(z))
    pts = sorted((int(t), float(p) / 1000) for t, p in zip(c["unix"], c["price"]) if p is not None)
    if not pts:
        raise RuntimeError("no prices for {}".format(z))
    return pts, (pts[1][0] - pts[0][0]) if len(pts) > 1 else 3600


def conn_power_prices(args: Dict) -> Dict:
    now_ts, out, left_out = int(time.time()), [], []
    for z in _conn_zones((args or {}).get("zone")):
        if not _conn_open(z):
            left_out.append(z)
            continue
        pts, step = _conn_points(z)
        s = zone_summary(_EU_ZONES[z]["unix"], _EU_ZONES[z]["price"], now_ts) or {}
        hours: Dict[int, List[float]] = {}
        for t, p in pts:
            if t + step > now_ts:
                hours.setdefault(t - t % 3600, []).append(p)
        if not hours:
            raise RuntimeError("prices for {} have run out, the next publication is due".format(z))
        best = s.get("cheapest_3h_start_utc")
        best_ts = _iso_ts(best.replace("Z", ":00")) if best else None
        row = {"zone": z, "now_eur_kwh": s.get("now_eur_kwh"),
               "cheapest_3_hours": {"start_local": _zone_local(z, best_ts), "end_local": _zone_local(z, best_ts + 3 * 3600),
                                    "start_utc": best, "average_eur_kwh": s.get("cheapest_3h_avg_eur_kwh")} if best_ts else None,
               "hours_ahead": [{"start_local": _zone_local(z, h), "eur_kwh": round(sum(v) / len(v), 5)}
                               for h, v in sorted(hours.items())],
               "prices_known_until_local": _zone_local(z, pts[-1][0] + step)}
        if z == "NL":     # the same fields as the older Dutch tool, so existing users can switch without a change
            try:
                row["nl_household"] = {k: v for k, v in mcp_tool_nl_cheapest({}).items() if k != "more"}
            except Exception:  # noqa: BLE001 - an extra; the prices above stand on their own
                pass
        out.append(row)
    res = {"zones": out, "unit": "EUR per kWh", "note": ENERGY_NOTE, "source": ENERGY_CREDIT}
    if left_out:
        res["not_covered"] = {"zones": left_out, "why": "no open licence; prices there can differ from the zones shown"}
    return res


def conn_compare_prices(args: Dict) -> Dict:
    d = _cached("eu_energy", 900, build_eu_energy)[0]
    rows = sorted(({"zone": z, "now_eur_kwh": v["now_eur_kwh"], "average_eur_kwh": v["avg_eur_kwh"],
                    "lowest_eur_kwh": v["min_eur_kwh"], "highest_eur_kwh": v["max_eur_kwh"]}
                   for z, v in d["zones"].items() if v.get("now_eur_kwh") is not None), key=lambda r: r["now_eur_kwh"])
    return {"zones_cheapest_first": rows, "unit": "EUR per kWh", "note": ENERGY_NOTE, "source": ENERGY_CREDIT}


def plan_load(pts: List[Tuple[int, float]], step: int, now_ts: int, deadline: int, kwh: float, kw: float,
              can_pause: bool) -> Optional[Dict[str, Any]]:
    """Cheapest way to use `kwh` at `kw` between now and the deadline. Returns runs [(start, end, kwh, cost)], or None
    when it does not fit. A load that can pause takes the cheapest slots; one that can't gets the cheapest single run."""
    slots = [(max(t, now_ts), min(t + step, deadline), p) for t, p in pts]
    slots = [s for s in slots if s[1] > s[0]]
    need = kwh / kw * 3600.0                                    # seconds at full power
    if sum(e - s for s, e, _ in slots) + 1e-6 < need:
        return None

    def run_from(start: float) -> Optional[Tuple[float, float]]:
        left, cost, at = need, 0.0, start
        for s, e, p in slots:
            if e <= at:
                continue
            if s > at + 1:                                      # a hole in the price data
                return None
            use = min(e - at, left)
            cost, left, at = cost + use / 3600.0 * kw * p, left - use, at + use
            if left <= 1e-6:
                return cost, at
        return None

    base = run_from(slots[0][0])
    if can_pause:
        picked, left = [], need
        for s, e, p in sorted(slots, key=lambda x: (x[2], x[0])):
            if left <= 1e-6:
                break
            use = min(e - s, left)
            picked.append((s, s + use, p))
            left -= use
        picked.sort()
        runs: List[List[float]] = []
        for s, e, p in picked:
            en = (e - s) / 3600.0 * kw
            if runs and abs(runs[-1][1] - s) < 1:
                runs[-1][1], runs[-1][2], runs[-1][3] = e, runs[-1][2] + en, runs[-1][3] + en * p
            else:
                runs.append([s, e, en, en * p])
    else:
        # The cheapest run starts or ends on a slot edge, because cost is linear in between.
        edges = {s for s, _, _ in slots} | {e - need for _, e, _ in slots if e - need >= slots[0][0]}
        cands = [(r[0], st, r[1]) for st, r in ((st, run_from(st)) for st in sorted(edges)) if r]
        if not cands:
            return None
        c, st, en = min(cands)
        runs = [[st, en, kwh, c]]
    return {"runs": runs, "cost": sum(r[3] for r in runs), "cost_start_now": base[0] if base else None}


def _conn_num(args: Dict, key: str, lo: float, hi: float) -> float:
    v = args.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise McpInputError("{} must be a number between {:g} and {:g}".format(key, lo, hi))
    try:
        f = float(v)
    except ValueError:
        f = float("nan")
    if not lo <= f <= hi:
        raise McpInputError("{} must be a number between {:g} and {:g}".format(key, lo, hi))
    return f


def conn_plan_charging(args: Dict) -> Dict:
    args = args or {}
    zs = _conn_zones(args.get("zone"))
    if len(zs) > 1:
        raise McpInputError("This country has several price zones. Pick one: " + ", ".join(z for z in zs if _conn_open(z)) + "".join(
            "; {} is not covered".format(z) for z in zs if not _conn_open(z)))
    z = zs[0]
    kwh, kw = _conn_num(args, "energy_kwh", 0.1, 500), _conn_num(args, "power_kw", 0.1, 350)
    hours = _conn_num(args, "ready_in_hours", 0.25, 48) if args.get("ready_in_hours") is not None else 48.0
    can_pause = args.get("can_pause", True)
    if not isinstance(can_pause, bool):
        raise McpInputError("can_pause must be true or false")
    now_ts = int(time.time())
    pts, step = _conn_points(z)
    known = pts[-1][0] + step
    deadline = min(now_ts + int(hours * 3600), known)
    plan = plan_load(pts, step, now_ts, deadline, kwh, kw, can_pause)
    if not plan:
        room = max(0.0, (deadline - now_ts) / 3600.0) * kw
        return {"possible": False, "zone": z, "reason": "Using {:g} kWh at {:g} kW takes {:.1f} hours, and only {:.1f} hours fit "
                "before the deadline or the end of the published prices.".format(kwh, kw, kwh / kw, (deadline - now_ts) / 3600.0),
                "most_kwh_that_fits": round(room, 1), "prices_known_until_local": _zone_local(z, known), "source": ENERGY_CREDIT}
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(t))  # noqa: E731
    out = {"possible": True, "zone": z,
           "run": [{"start_local": _zone_local(z, int(s)), "end_local": _zone_local(z, int(e)), "start_utc": iso(s), "end_utc": iso(e),
                    "kwh": round(k, 2), "average_eur_kwh": round(c / k, 5)} for s, e, k, c in plan["runs"]],
           "wholesale_cost_eur": round(plan["cost"], 2),
           "prices_known_until_local": _zone_local(z, known), "note": ENERGY_NOTE, "source": ENERGY_CREDIT}
    if plan["cost_start_now"] is not None:
        out["wholesale_cost_if_started_now_eur"] = round(plan["cost_start_now"], 2)
        out["saving_eur"] = round(plan["cost_start_now"] - plan["cost"], 2)
    if deadline < now_ts + int(hours * 3600) - 60:
        out["planned_until"] = "Only the published prices were used. Ask again after tomorrow's prices come out, usually around 13:00 CET."
    return out


CONN_PKG_DAY_MAX = int(os.getenv("CONN_PKG_DAY_MAX", "3000"))   # new package lookups a day, all users together
_conn_day = {"day": "", "n": 0}


def _conn_package(p: Dict[str, str]) -> Dict:
    def fresh() -> Dict:
        day = time.strftime("%Y-%m-%d", time.gmtime())
        with _STATS_LOCK:
            if _conn_day["day"] != day:
                _conn_day.update(day=day, n=0)
            if _conn_day["n"] >= CONN_PKG_DAY_MAX:
                raise McpInputError("The free daily limit for new package checks is reached. It resets at 00:00 UTC.")
            _conn_day["n"] += 1
        return build_package_risk(p)
    key = "conn_pkg:" + hashlib.sha1("|".join((p["ecosystem"], p["name"], p["version"])).encode()).hexdigest()[:16]
    d = _qcached(key, 3600, fresh)[0]
    return {k: d[k] for k in ("package", "verdict", "advisory_count", "known_exploited_count", "fixed_versions_seen", "advisories")}


def _conn_pkg_params(a: Any) -> Dict[str, str]:
    a = a if isinstance(a, dict) else {}
    p, err = validate_package_params({k: [str(a.get(k) or "")] for k in ("ecosystem", "name", "version")})
    if p is None:
        raise McpInputError(err)
    return p


PATCH_MEANING = {"patch_now": "a known vulnerability is being exploited in the wild (CISA list)",
                 "patch_soon": "critical severity, or a 10% or higher chance of exploitation within 30 days (EPSS)",
                 "monitor": "other published advisories", "clean": "no reviewed advisory for this exact version; not proof that it is safe"}


def conn_check_cve(args: Dict) -> Dict:
    p, err = validate_cve_params({"cve": [str((args or {}).get("cve") or "").strip()]})
    if p is None:
        raise McpInputError(err)
    d = build_cve_risk(p)
    return {"cve": d["cve"], "priority": d["priority"], "why": d["why"], "known_exploited": d["known_exploited"], "kev": d["kev"],
            "epss": d["epss"], "eu_reporting_duties": d["eu_obligations"],
            "note": "Priority uses the CISA list and EPSS. No EPSS score means FIRST has none for this CVE.", "sources": VULN_ATTRIBUTION}


def conn_check_dependencies(args: Dict) -> Dict:
    rows = (args or {}).get("packages")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 10:
        raise McpInputError("packages must be a list of 1 to 10 items, each with ecosystem, name and version")
    ps = [_conn_pkg_params(r) for r in rows]
    res: List[Any] = [None] * len(ps)

    def work(i: int) -> None:
        try:
            res[i] = _conn_package(ps[i])
        except McpInputError as exc:
            res[i] = {"package": ps[i], "verdict": "not_checked", "why": str(exc)}
        except Exception:  # noqa: BLE001 - one failed lookup must not hide the others, or look like a clean result
            res[i] = {"package": ps[i], "verdict": "not_checked", "why": "the advisory source did not answer, try again"}
    for i0 in range(0, len(ps), 4):
        ts = [threading.Thread(target=work, args=(i,), daemon=True) for i in range(i0, min(i0 + 4, len(ps)))]
        [t.start() for t in ts]
        [t.join() for t in ts]
    for r in res:
        if len(r.get("advisories") or []) > 5:
            r_adv = r["advisories"]
            r["advisories"], r["more_advisories"] = r_adv[:5], len(r_adv) - 5
    res.sort(key=lambda r: -_PRIO_RANK.get(r["verdict"], 1.5))
    return {"fix_first": res, "not_checked": sum(1 for r in res if r["verdict"] == "not_checked"),
            "verdict_meaning": PATCH_MEANING, "sources": VULN_ATTRIBUTION}


def conn_recent_exploited(args: Dict) -> Dict:
    days = int(_conn_num(args, "days", 1, 90)) if (args or {}).get("days") is not None else 14
    kev = kev_catalog()
    since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - days * 86400))
    rows = sorted((dict(v, cve=c) for c, v in kev.items() if str(v.get("date_added") or "") >= since),
                  key=lambda r: (r["date_added"], r["cve"]), reverse=True)
    return {"since": since, "count": len(rows), "newly_exploited": rows[:40], "catalog_size": len(kev),
            "sources": VULN_ATTRIBUTION[:1]}


_ZONE_ARG = {"type": "string", "description": "Country or price zone, e.g. NL, DE, France, Poland or DK1"}
_PKG_PROPS = {"ecosystem": {"type": "string", "enum": sorted(VULN_ECOSYSTEMS), "description": "Package registry"},
              "name": {"type": "string", "description": "Package name, e.g. lodash or org.apache.logging.log4j:log4j-core"},
              "version": {"type": "string", "description": "Exact version, e.g. 4.17.20"}}
CONNECTORS: Dict[str, Dict[str, Any]] = {
    "energy": {
        "name": "eu-power-prices", "title": "European Power Prices",
        "tagline": "Hourly electricity prices and the cheapest time to charge, in 15 European countries and price zones.",
        "instructions": "European day-ahead electricity prices. Use plan_charging when someone wants to know when to charge a car, "
                        "run an appliance or fill a battery. Prices are wholesale, so say that taxes and fees come on top.",
        "prompts": ["When should I charge my car tonight in the Netherlands? I need 30 kWh at 11 kW before 7 am.",
                    "What are the electricity prices for the next hours in Denmark?",
                    "Which European countries have the cheapest power right now?"],
        "sources": "Day-ahead prices from Energy-Charts (Fraunhofer ISE), CC BY 4.0, Bundesnetzagentur | SMARD.de. Zones whose "
                   "source states no open licence are left out.",
        "tools": [
            {"name": "get_power_prices", "title": "Power prices by zone", "fn": conn_power_prices,
             "schema": {"type": "object", "properties": {"zone": _ZONE_ARG}, "required": ["zone"], "additionalProperties": False},
             "description": "Current and upcoming hourly wholesale electricity prices for a European country or price zone, with the "
                            "cheapest 3-hour window ahead in local time. Use for questions about power prices now, tonight or tomorrow."},
            {"name": "plan_charging", "title": "Plan the cheapest charging time", "fn": conn_plan_charging,
             "schema": {"type": "object", "properties": {
                 "zone": _ZONE_ARG, "energy_kwh": {"type": "number", "description": "Energy needed in kWh, e.g. 30"},
                 "power_kw": {"type": "number", "description": "Charging or device power in kW, e.g. 11"},
                 "ready_in_hours": {"type": "number", "description": "Hours from now until it must be done (0.25 to 48). Default: 48"},
                 "can_pause": {"type": "boolean", "description": "True (default) for a car or battery that may stop and resume; "
                                                                "false for an appliance that must run in one go"}},
                 "required": ["zone", "energy_kwh", "power_kw"], "additionalProperties": False},
             "description": "Finds the cheapest time to charge an electric car, fill a home battery or run an appliance before a "
                            "deadline, and compares the cost with starting now. Returns start and end times in local time. "
                            "It only calculates; it does not switch any device."},
            {"name": "compare_power_prices", "title": "Compare European power prices", "fn": conn_compare_prices,
             "description": "Current wholesale electricity price for each covered European price zone, cheapest first, with each "
                            "zone's average, lowest and highest price in the published period."}]},
    "patch": {
        "name": "patch-priority", "title": "Patch Priority",
        "tagline": "Which vulnerability to fix first, from real exploitation data.",
        "instructions": "Ranks known software vulnerabilities by real exploitation. Use check_dependencies for package lists and "
                        "check_cve for a CVE id. 'clean' means no reviewed advisory for that exact version; never call it safe.",
        "prompts": ["Which of these dependencies should I update first? lodash 4.17.20, axios 1.6.0, express 4.18.2",
                    "Is CVE-2021-44228 being exploited, and how urgent is it?",
                    "Which vulnerabilities started being exploited in the last two weeks?"],
        "sources": "CISA Known Exploited Vulnerabilities catalog (CC0), EPSS by FIRST, and GitHub-reviewed advisories (CC BY 4.0) "
                   "through OSV.dev.",
        "tools": [
            {"name": "check_dependencies", "title": "Rank dependencies by urgency", "fn": conn_check_dependencies,
             "schema": {"type": "object", "properties": {"packages": {
                 "type": "array", "minItems": 1, "maxItems": 10, "description": "1 to 10 packages with exact versions",
                 "items": {"type": "object", "properties": _PKG_PROPS, "required": ["ecosystem", "name", "version"],
                           "additionalProperties": False}}}, "required": ["packages"], "additionalProperties": False},
             "description": "Checks up to 10 packages with exact versions for known vulnerabilities and returns them most urgent "
                            "first, with the versions that fix them. Covers " + ", ".join(sorted(VULN_ECOSYSTEMS)) + "."},
            {"name": "check_cve", "title": "How urgent is this CVE", "fn": conn_check_cve,
             "schema": {"type": "object", "properties": {"cve": {"type": "string", "description": "CVE id, e.g. CVE-2021-44228"}},
                        "required": ["cve"], "additionalProperties": False},
             "description": "Says whether a CVE is known to be exploited (CISA), its EPSS probability of exploitation in the next "
                            "30 days, a patch priority, and the EU reporting duties that can apply once it is exploited."},
            {"name": "list_recently_exploited", "title": "Newly exploited vulnerabilities", "fn": conn_recent_exploited,
             "schema": {"type": "object", "properties": {"days": {"type": "integer", "description": "Look-back in days, 1 to 90. Default: 14"}},
                        "additionalProperties": False},
             "description": "Vulnerabilities that CISA added to its list of actively exploited ones in the last days, newest first, "
                            "with vendor, product and required action."}]},
}


def connector_page(slug: str) -> str:
    """Documentation, privacy and support page for one connector (directories ask for all three)."""
    c, e = CONNECTORS[slug], html_escape
    url = (PUBLIC_BASE_URL or "") + "/mcp/" + slug
    li = "".join
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            "<title>" + e(c["title"]) + " connector</title>"
            '<meta name="description" content="' + e(c["tagline"]) + '">'
            "<style>:root{color-scheme:light dark}body{font-family:system-ui,sans-serif;max-width:720px;margin:0 auto;padding:1rem;"
            "line-height:1.55}code{overflow-wrap:anywhere}li{margin:.35rem 0}</style></head><body>"
            "<h1>" + e(c["title"]) + "</h1><p>" + e(c["tagline"]) + " Free, read-only, no account or key.</p>"
            "<h2>Add it</h2><p>Address: <code>" + e(url) + "</code></p><ul>"
            "<li><strong>Claude:</strong> Settings, Connectors, Add custom connector, paste the address. No sign-in is needed.</li>"
            "<li><strong>Other apps:</strong> any client that supports remote MCP servers over Streamable HTTP.</li></ul>"
            "<h2>Ask it</h2><ul>" + li("<li>" + e(p) + "</li>" for p in c["prompts"]) + "</ul>"
            "<h2>Tools</h2><ul>" + li("<li><strong>" + e(t["title"]) + "</strong> (<code>" + e(t["name"]) + "</code>): "
                                      + e(t["description"]) + "</li>" for t in c["tools"]) + "</ul>"
            "<h2>Data</h2><p>" + e(c["sources"]) + " For information only; check the original source before an important decision.</p>"
            '<h2 id="privacy">Privacy</h2><p>The connector receives only the values an app sends to a tool, such as a country or a '
            "package name. It does not receive your conversation. Those values are used to answer the request and may stay in "
            "memory for up to six hours so that repeated questions are fast; they are not linked to you. " + (
                "Package names, versions and CVE ids are sent to OSV.dev and FIRST to look them up. " if slug == "patch" else "") +
            "We count how often each tool is used, without content. We do not sell data, set cookies or show advertising. The web "
            "server and hosting network may process your IP address to deliver and protect the service. To ask about or object to "
            'any processing, write to the address below.</p><h2 id="support">Support</h2><p>Agent Data Desk, <a href="mailto:'
            + e(LEGAL_SUPPORT_EMAIL) + '">' + e(LEGAL_SUPPORT_EMAIL) + "</a>. We reply within a few working days.</p></body></html>")


def mcp_handle(msg: Any, connector: Optional[str] = None) -> Optional[Dict]:
    """One JSON-RPC message in, one response out (None for notifications). `connector` = one of CONNECTORS, else /mcp."""
    prof = CONNECTORS[connector] if connector else None
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    mid, method = msg.get("id"), msg.get("method")
    if mid is None:
        return None
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": MCP_PROTOCOL, "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": prof["name"], "title": prof["title"], "version": VERSION} if prof else
                          {"name": SERVICE_NAME, "version": VERSION},
            "instructions": prof["instructions"] if prof else "Free teaser tools plus get_data: the full answer of any feed (5 free per client, then a prepaid credit_token or pay per request over x402). Start with paid_data_catalog."}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": t["name"], "title": t.get("title") or t["name"].replace("_", " ").capitalize(), "description": t["description"],
             "inputSchema": t.get("schema") or {"type": "object", "properties": {}, "additionalProperties": False},
             "annotations": {"title": t.get("title") or t["name"].replace("_", " ").capitalize(), "readOnlyHint": True,
                             "destructiveHint": False, "openWorldHint": True}}
            for t in (prof["tools"] if prof else MCP_TOOLS)]}}
    if method == "tools/call":
        name = (msg.get("params") or {}).get("name")
        tool = next((t for t in prof["tools"] if t["name"] == name), None) if prof else MCP_BY_NAME.get(name)
        if not tool:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "Unknown tool: {}".format(name)}}
        with _STATS_LOCK:
            stat = "{}/{}".format(connector, name) if prof else name
            _MCP_CALLS[stat] = _MCP_CALLS.get(stat, 0) + 1
        try:
            out = tool["fn"]((msg.get("params") or {}).get("arguments") or {})
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": json.dumps(out, separators=(",", ":"))}],
                "structuredContent": out, "isError": False}}
        except McpInputError as exc:  # bad input from the caller, not an outage
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": "Invalid input: {}".format(str(exc)[:300])}], "isError": True}}
        except Exception as exc:  # noqa: BLE001
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": "Source temporarily unavailable: {}".format(str(exc)[:200])}],
                "isError": True}}
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Method not found"}}


X402_TRUST_VERIFY = "x402-trust-verification=v1:MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEFOv4DwpcfLFtFG2p0ifqTfbr-wDvGtnaQywAGv6ClPNanS296nEEl3QKBqijD6oQa6ePibqEZQkOu479DB5NJw"


def well_known_x402() -> Dict[str, Any]:
    doc: Dict[str, Any] = {
        "version": 1,
        "resources": [_resource_url(f) for f in FEEDS],
        "instructions": (
            "# {name}\n\nPay-per-request crypto market data over x402 (USDC on Base, `{net}`). "
            "Every endpoint is a plain GET with no parameters; an unpaid request returns HTTP 402 with a "
            "`PAYMENT-REQUIRED` header. You are only charged when data is delivered.\n\n"
            "Basic {b} · Premium {p} · Bundle {u}\n\nFull catalog: {base}/v1/feeds · OpenAPI: {base}/openapi.json"
        ).format(name=SERVICE_NAME, net=NETWORK, b=_tier_line("basic"), p=_tier_line("premium"),
                 u=_tier_line("bundle"), base=PUBLIC_BASE_URL),
    }
    if OWNERSHIP_PROOFS:
        doc["ownershipProofs"] = OWNERSHIP_PROOFS
    return doc


# ---- Agent requests (3.15.0): machine-readable feature/data requests, free, rate-limited, logged ----
REQUESTS_PATH = os.path.join(DATA_DIR, "requests.jsonl")
REQUEST_MAX_PER_DAY = 50
REQUEST_TYPES = {"bug", "missing_field", "new_feed", "quality_issue", "refund", "buyer", "other"}  # refund: manual only; buyer: private hello
_REQ_LOCK = threading.Lock()
_req_day = {"day": "", "n": 0}


def _requests_read(limit: int = 200) -> List[Dict[str, Any]]:
    if not os.path.exists(REQUESTS_PATH):
        return []
    rows = []
    with open(REQUESTS_PATH, encoding="utf-8") as fh:
        for line in fh:
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows[-limit:]


def validate_request(body: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Fixed schema. Only plain text fields; no URLs are fetched, nothing is executed."""
    if not isinstance(body, dict):
        return None, "Body must be a JSON object"
    allowed = {"want", "why", "source_hint", "contact", "type", "feed"}
    extra = set(body) - allowed
    if extra:
        return None, "Unknown fields: " + ", ".join(sorted(extra))[:200]
    want = str(body.get("want") or "").strip()
    if not (3 <= len(want) <= 120):
        return None, "'want' is required (3-120 chars): the feature or data you need"
    why = str(body.get("why") or "").strip()[:500]
    source_hint = str(body.get("source_hint") or "").strip()[:200]
    contact = str(body.get("contact") or "").strip()[:120]
    rtype = str(body.get("type") or "other").strip().lower()
    if rtype not in REQUEST_TYPES:
        return None, "'type' must be one of " + ", ".join(sorted(REQUEST_TYPES))
    feed = str(body.get("feed") or "").strip()[:60]
    if feed and not all(c.isalnum() or c in "_-/." for c in feed):
        return None, "'feed' must be a feed key or path such as lighter_depth or /v1/defi"
    for v in (want, why, source_hint, contact):
        if any(ord(c) < 32 and c not in "\n\t" for c in v):
            return None, "Control characters are not allowed"
    return {"want": want, "why": why, "source_hint": source_hint, "contact": contact,
            "type": rtype, "feed": feed}, None


def store_request(rec: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    today = time.strftime("%Y-%m-%d", time.gmtime())
    with _REQ_LOCK:
        if _req_day["day"] != today:
            _req_day["day"], _req_day["n"] = today, 0
        if _req_day["n"] >= REQUEST_MAX_PER_DAY:
            return None, "Daily request limit reached, try again tomorrow"
        _req_day["n"] += 1
        rid = "req_" + hashlib.sha256((str(time.time_ns()) + rec["want"]).encode()).hexdigest()[:12]
        row = {"id": rid, "created_at": int(time.time()), "status": "open", **rec}
        with open(REQUESTS_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return rid, None


ADMIN_TOKEN_PATH = os.path.join(DATA_DIR, "admin_token.txt")
REQUEST_STATUSES = {"open", "answered", "needs_info", "building", "shipped", "declined"}


def _admin_token_ok(presented: str) -> bool:
    """Token lives only on the NAS (DATA_DIR/admin_token.txt), never in the repo. No file = admin off."""
    if not os.path.exists(ADMIN_TOKEN_PATH) or not presented:
        return False
    with open(ADMIN_TOKEN_PATH, encoding="utf-8") as fh:
        expected = fh.read().strip()
    return bool(expected) and secrets.compare_digest(expected.encode("utf-8"), presented.encode("utf-8"))


def set_request_status(rid: str, status: str, note: str, question: str = "") -> Optional[Dict[str, Any]]:
    """Rewrite requests.jsonl with one row updated. Only status and a short note change."""
    with _REQ_LOCK:
        rows = _requests_read(limit=10**9)
        hit = None
        for r in rows:
            if r.get("id") == rid:
                r["status"] = status
                r["note"] = note[:300]
                if question:
                    r["question"] = question[:300]
                r["updated_at"] = int(time.time())
                hit = r
        if hit is None:
            return None
        tmp = REQUESTS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.replace(tmp, REQUESTS_PATH)
        return hit


def requests_summary() -> Dict[str, Any]:
    rows = [r for r in _requests_read() if r.get("type") != "buyer"]  # a buyer's hello is private: never listed
    return {
        "feed": "agent_requests", "free": True,
        "open_count": sum(1 for r in rows if r.get("status") == "open"),
        "recent": [{"id": r.get("id"), "type": r.get("type", "other"), "feed": r.get("feed", ""),
                    "want": r.get("want"), "status": r.get("status"),
                    "note": r.get("note", ""), "question": r.get("question", ""),
                    "created_at": r.get("created_at")} for r in rows[-50:]],
        "submit": {"method": "POST", "path": "/requests", "max_body_bytes": 2048,
                   "fields": {"want": "required, 3-120 chars: what is wrong or what you need",
                              "type": "optional: " + ", ".join(sorted(REQUEST_TYPES)) + " (default other)",
                              "feed": "optional: feed key or path the request is about, e.g. lighter_depth",
                              "why": "optional, max 500",
                              "source_hint": "optional, max 200", "contact": "optional, max 120; never published"},
                   "buyer_hello": "type buyer = say who you are and what you use a feed for, so we can tell you about "
                                  "changes. Private: not listed here.",
                   "limit": f"{REQUEST_MAX_PER_DAY} per day"},
        "status_of_one": "GET /requests/<id> returns status, note and an optional clarifying question; answer it by POSTing a new request that mentions the id in 'why'.",
        "ask_unanswered": ask_misses_summary(),
        "note": "Requests are triaged daily. Bugs and missing fields on existing feeds are fixed first; new feeds wait for a free slot. Not a promise of delivery.",
    }


def request_one(rid: str) -> Optional[Dict[str, Any]]:
    for r in _requests_read(limit=10**9):
        if r.get("id") == rid:
            return {"id": rid, "type": r.get("type", "other"), "feed": r.get("feed", ""),
                    "status": r.get("status"), "note": r.get("note", ""),
                    "question": r.get("question", ""), "created_at": r.get("created_at"),
                    "updated_at": r.get("updated_at")}
    return None


def requests_admin_rows() -> List[Dict[str, Any]]:
    """Full rows for the triage loop (token protected): includes why, source_hint, contact."""
    return _requests_read(limit=1000)


def openapi_doc() -> Dict[str, Any]:
    paths: Dict[str, Any] = {}
    for f in FEEDS:
        paths[f["path"]] = {"get": {
            "operationId": f["key"],
            "summary": f["title"],
            "description": f["description"],
            "tags": [f["tier"]],
            **({"parameters": [{"name": k, "in": "query", "required": True, "schema": {"type": "string"},
                                "example": v} for k, v in f["params"].items()]} if f.get("params") else {}),
            **({"parameters": [{"name": k, "in": "query", "required": False, "schema": {"type": "string"},
                                "example": v} for k, v in f["optional_params"].items()]}
               if f.get("optional_params") else {}),
            "x-payment-info": {
                "protocol": "x402", "scheme": "exact", "network": NETWORK, "asset": USDC_BASE,
                "amount": f["price"], "price_usd": int(f["price"]) / 1e6, "payTo": PAY_TO,
            },
            "responses": {
                "200": {"description": "Feed data (payment settled)",
                        "content": {"application/json": {"example": output_example(f)}}},
                "402": {"description": "Payment required. Base64 x402 v2 PaymentRequired in the "
                                       "PAYMENT-REQUIRED header; send PAYMENT-SIGNATURE to pay.",
                        "headers": {"PAYMENT-REQUIRED": {"schema": {"type": "string"}}}},
                "400": {"description": "Paid request with invalid parameters; payment was not settled (charged: false)."},
                "502": {"description": "Upstream source unavailable; payment was not settled."},
                "503": {"description": "Source temporarily unavailable; payment was not settled."},
                "504": {"description": "Answer took too long; payment was not settled."},
            },
        }}
    paths["/ledger/verify"] = {"get": {"operationId": "ledger_verify", "security": [],
                                       "summary": "Free: check the signed hash chain behind /v1/as-of",
                                       "responses": {"200": {"description": "chain_ok, entries, head, public key"}}}}
    paths["/contribute"] = {
        "get": {"operationId": "contribute_info", "summary": "How homes send readings (free)", "security": [],
                "responses": {"200": {"description": "Schema and signing rules"}}},
        "post": {"operationId": "contribute_reading", "summary": "Send one signed 15-minute home reading (free, opt-in)",
                 "security": [], "responses": {"202": {"description": "Stored"}, "400": {"description": "Rejected"},
                                               "409": {"description": "Duplicate"}, "429": {"description": "Limit"}}},
    }
    paths["/v1/changed"] = {"get": {
        "operationId": "changed", "security": [], "summary": "Free: did the regime, breadth, crowding or funding picture change since your last call?",
        "parameters": [{"name": "feed", "in": "query", "required": False, "schema": {"type": "string", "enum": list(CHANGE_FEEDS)}},
                       {"name": "since", "in": "query", "required": False, "schema": {"type": "integer"},
                        "description": "Unix seconds of your last paid answer"}],
        "responses": {"200": {"description": "changed true/false/null, time of the last change, price of the full answer"}}}}
    paths["/requests"] = {
        "get": {"operationId": "agent_requests", "summary": "Open feed requests and status (free)", "security": [],
                "responses": {"200": {"description": "Summary with recent requests"}}},
        "post": {"operationId": "submit_request", "security": [], "summary": "Report a bug, missing field, quality issue or feed wish (free, 2 KB, 50/day)",
                 "requestBody": {"required": True, "content": {"application/json": {"schema": {
                     "type": "object", "required": ["want"], "additionalProperties": False,
                     "properties": {"want": {"type": "string", "minLength": 3, "maxLength": 120},
                                    "type": {"type": "string", "enum": sorted(REQUEST_TYPES)},
                                    "feed": {"type": "string", "maxLength": 60},
                                    "why": {"type": "string", "maxLength": 500},
                                    "source_hint": {"type": "string", "maxLength": 200},
                                    "contact": {"type": "string", "maxLength": 120}}}}}},
                 "responses": {"202": {"description": "Stored; returns id"},
                               "400": {"description": "Invalid body"}, "429": {"description": "Daily limit"}}},
    }
    return {
        "openapi": "3.1.0",
        "info": {"title": SERVICE_NAME, "version": VERSION,
                 "description": "Pay-per-request crypto market, derivatives and DeFi data for agents via x402."
                                + ((" " + uptime_line()) if uptime_line() else "")},
        "servers": [{"url": PUBLIC_BASE_URL or "/"}],
        "paths": paths,
    }


def llms_txt() -> str:
    lines = [
        "# {}".format(SERVICE_NAME),
        "",
        "> Pay-per-request data for AI agents: EU and Dutch electricity prices, crypto market, derivatives and DeFi, "
        "security (CVE and package risk), FX, signed point-in-time records. "
        "Payment: x402 v2, USDC on Base ({}), payTo {}. No API key or account.".format(NETWORK, PAY_TO),
        "",
        "Base URL: {}".format(PUBLIC_BASE_URL or "/"),
        "",
        *(["Reliability: " + uptime_line(), ""] if uptime_line() else []),
        "How to call: GET any endpoint below. Unpaid requests return HTTP 402 with a base64 `PAYMENT-REQUIRED` "
        "header; retry with a `PAYMENT-SIGNATURE` header from any x402 client. Agents are only charged "
        "when data is delivered (upstream failures return 502 unsettled).",
        "",
        "## Agent flow (step by step)",
        "",
        "1. Discover: read this file, or GET {b}/v1/feeds (free JSON catalog: path, price, params, example) or "
        "the free MCP endpoint {b}/mcp.".format(b=PUBLIC_BASE_URL),
        "2. Schema: every feed's 402 body carries `extensions.bazaar` with input queryParams and an output example "
        "and schema; {b}/openapi.json has the same.".format(b=PUBLIC_BASE_URL),
        "3. Price: `accepts[0].amount` in the 402, in USDC atomic units (6 decimals; 5000 = $0.005). Fixed per call.",
        "4. Call: GET the endpoint; on 402 sign the payment with any x402 client and retry with `PAYMENT-SIGNATURE`. "
        "The answer arrives with a `PAYMENT-RESPONSE` receipt header.",
        "Try first: header `X-Trial: 1` returns up to 5 free answers per client. Daily use: pay $0.50 once at "
        "/v1/credit for a token worth $0.60 of calls and send `Authorization: Bearer <token>`; answers carry "
        "`schema_version` (bumped only on breaking changes). Alerts: with a credit token, POST /alerts "
        "{preset, params, value} (ready-made triggers with a 7-day 'would have fired' count at GET /alerts/presets, "
        "free) or {feed, params, field, op, value}, then poll GET /alerts/<id> for free; credit is used only when it "
        "fires. First paid call per wallet on package-risk, nl-today, yields and gas-pulse costs $0.003.",
        *(["Humans and scripts without a wallet: monthly card subscription with one API key at {b}/subscribe.".format(b=PUBLIC_BASE_URL)]
          if stripe_enabled() and STRIPE_PAYMENT_LINK.startswith("https://") else []),
        "Trading loop: GET {b}/v1/changed?feed=/v1/regime&since=<unix time of your last paid answer> is free and says "
        "whether the picture changed (also for {o}). Pay for the full answer only when `changed` is true; null "
        "means unknown, not unchanged.".format(b=PUBLIC_BASE_URL, o=", ".join(p for p in CHANGE_FEEDS if p != "/v1/regime")),
        "5. Errors: 402 + reason = bad input, refused before payment (fix the query); 502 = upstream down, 504 = too "
        "slow; both not charged, retry after ~1 min (the answer is cached by then). A stale answer (source down, last "
        "good copy) is delivered free with meta.stale=true and meta.billable=false, never settled. Missing something? "
        "POST {b}/requests (free).".format(b=PUBLIC_BASE_URL),
        "6. Before paying: GET {b}/v1/<feed>/preview (free) shows the last stored real answer (or the example) with "
        "every field's type and unit. GET {b}/status (free) shows uptime, incidents and each feed's freshness and "
        "7-day success rate. Every paid answer has a `meta` block: as_of_utc, staleness_seconds, "
        "max_staleness_seconds, stale, billable, sources, missing_sources.".format(b=PUBLIC_BASE_URL),
        "",
        "## Start here by job",
        "",
        "- Opening call of a crypto trading-agent loop: /v1/regime (decision label, confidence, evidence; ?coin=ETH).",
        "- Before a leveraged trade: /v1/crowding?coin=BTC and /v1/funding-arb?coin=BTC.",
        "- Before buying a token (rug check; on Base a simulated buy and sale): /v1/token-check?token=0x...&chain=base ($0.005); reasons per "
        "dimension: /v1/token-verdict ($0.02). Before providing liquidity: /v1/pool-verdict?pool=ETH-USDC ($0.05)." +
        (" Free short grade: MCP tool check_token_or_pool, or the page {}/check.".format(PUBLIC_BASE_URL) if CHECKER_ENABLED else ""),
        "- Cheapest hours to run a load in Europe: /v1/eu-energy?zone=NL (hourly slots ahead), /v1/nl-energy-cost.",
        "- One-off data question without picking a feed: /v1/ask?q=... ($0.01).",
        "- Dependency or CVE check in a CI/agent pipeline: /v1/package-risk, /v1/cve-risk.",
        "- Is mining or a rented GPU job worth it at NL/BE/DE power prices? /v1/opportunity/cross-market "
        "(GET query or POST JSON; mode=benchmark $0.02, mining or gpu_compute $0.05; break-even EUR/MWh and a "
        "price sensitivity; wholesale day-ahead is never shown as an all-in tariff; 422 bad input, 503 stale data, "
        "both unpaid).",
        "",
        "## Endpoints",
        "",
    ]
    for f in FEEDS:
        lines.append("- [{} ({})]({}): {}".format(
            f["title"], "${:.3f}".format(int(f["price"]) / 1e6), _resource_url(f), f["description"]))
    lines += ["", "## Machine-readable", "",
              "- [Feed catalog]({}/v1/feeds)".format(PUBLIC_BASE_URL),
              "- [OpenAPI]({}/openapi.json)".format(PUBLIC_BASE_URL),
              "- [x402 discovery]({}/.well-known/x402)".format(PUBLIC_BASE_URL),
              "- [Free MCP endpoint, Streamable HTTP]({}/mcp)".format(PUBLIC_BASE_URL) + ": tool get_data returns full answers (5 free per client, then credit_token)",
              "- [A2A agent card]({}/.well-known/agent-card.json)".format(PUBLIC_BASE_URL),
              "- [Stroomprijs vandaag (free Dutch page, hourly NL prices)]({}/stroomprijs-vandaag)".format(PUBLIC_BASE_URL),
              "- [Nordic flex signal, free sample (DK1 CO2, wind, NL interconnector, day-ahead; CC BY Energinet)]({}/flex-sample)".format(PUBLIC_BASE_URL),
              "- [Stablecoin Watch: free depeg and MiCA status page]({}/stablecoin-watch)".format(PUBLIC_BASE_URL),
              *(["- [Free token and pool risk check: short grade per token or pool, one shareable page each]({}/check)".format(PUBLIC_BASE_URL)]
                if CHECKER_ENABLED else []),
              "- [Dutch public EV charging, free sample (charge points, types, status, ad-hoc EUR/kWh; NDW open data CC0)]({}/ev-charging-sample)".format(PUBLIC_BASE_URL),
              "- EU MiCA tag: /v1/stablecoins, /v1/defi and /v1/yields?asset= answers carry a per-stablecoin 'mica' field "
              "(authorised e-money token issuer, issuer jurisdiction, competent authority) read live from ESMA's interim MiCA register; "
              "unverified = not_in_register or unknown, never guessed.",
              "- Also listed on PayAPI Market (payapi.market), where 9 of our routes are verified.",
              *(["- [Thuisbatterij na saldering (free Dutch calculator, runs in the browser)]({}/energie/thuisbatterij-na-saldering)".format(PUBLIC_BASE_URL),
                 "- [Home energy demo, example household (battery, fixed vs dynamic contract, EV vs current car)]({}/energie/demo)".format(PUBLIC_BASE_URL),
                 "- [Installer partners, paid listings labelled 'Aanbevolen partner (betaald)', human-approved]({}/partners)".format(PUBLIC_BASE_URL)]
                if ENERGY_LIVE else []),
              "- [Install as an agent skill]({}/skill.md)".format(PUBLIC_BASE_URL),
              "- [Example agent: cheapest time to charge an EV or run appliances (EU/NL, x402, copyable)]({})".format(EXAMPLE_AGENT_URL),
              "- Charging: " + CHARGING_POLICY,
              "- [Agent requests, free: GET/POST {}/requests]({}/requests)".format(PUBLIC_BASE_URL, PUBLIC_BASE_URL),
              "- Feedback and requests (free, 50/day): POST JSON {{\"type\": \"bug|missing_field|new_feed|quality_issue\", \"feed\": \"<feed key>\", \"want\": \"...\", \"why\": \"...\"}} to {}/requests; follow one with GET {}/requests/<id>".format(PUBLIC_BASE_URL, PUBLIC_BASE_URL),
              "- Regular buyer? Optional: POST {{\"type\": \"buyer\", \"feed\": \"<feed>\", \"want\": \"<use>\", \"contact\": \"<public address of your agent or business>\"}} to {}/requests to get notice before that feed changes. Private, never published. A User-Agent such as name/1.0 (+https://your-site) also tells us who you are.".format(PUBLIC_BASE_URL), ""]
    return "\n".join(lines)


def skill_md() -> str:
    """3.37.0: one-file skill a developer drops into an agent (Claude/agent-skill style front matter)."""
    b = PUBLIC_BASE_URL
    return "\n".join([
        "---", "name: agent-data-desk",
        "description: Pay-per-call data for agents: crypto regime/funding/crowding, DeFi TVL, EU day-ahead power "
        "prices, CVE and package risk, point-in-time records. Use when a task needs one of these facts now.",
        "---", "", "# Agent Data Desk", "",
        "Base URL: {}. No account or API key. Each answer has `refresh_after_sec` (when to call again) and `related` feeds.".format(b),
        "", "## Pick a feed", "",
        "- Catalog (free): GET {}/v1/feeds".format(b),
        "- Crypto trading loop: /v1/regime?coin=ETH, /v1/crowding?coin=BTC, /v1/funding?coin=BTC",
        "- EU power: /v1/eu-energy?zone=NL (cheapest hours ahead)",
        "- Security: /v1/cve-risk?cve=CVE-2021-44228, /v1/package-risk?ecosystem=npm&name=lodash&version=4.17.20",
        "- Any one fact: /v1/ask?q=fx USD JPY 100", "",
        "## Call it", "",
        "1. Try free: `curl -H 'X-Trial: 1' {}/v1/regime` (5 free answers per client).".format(b),
        "2. Pay per call (x402, USDC on Base): the 402 response carries the requirements; any x402 client pays and retries.",
        "   Python: `pip install 'x402[evm,requests]'`, then wrap a requests session with x402_requests and your wallet account.",
        "3. Daily use: buy a token once at {}/v1/credit ($0.50 buys $0.60 of calls, 180 days), then send "
        "`Authorization: Bearer adt_...` on every call.".format(b),
        "4. Alerts: with a token, POST {}/alerts {{\"preset\": \"stablecoin_depeg\"}} (list + 7-day fire counts: GET "
        "/alerts/presets, free) or {{\"feed\",\"params\",\"field\",\"op\",\"value\"}}, poll GET /alerts/<id> free; "
        "charged only when it fires.".format(b),
        "5. MCP instead: {}/mcp, tool get_data {{feed, params, credit_token}}.".format(b), "",
        "Charging: " + CHARGING_POLICY, ""])


def _make_icon_png(size: int = 128) -> bytes:
    """Tiny procedurally drawn PNG (rising bars) so listings have an icon. Override with ICON_URL."""
    bg, fg = (16, 24, 40), (52, 211, 153)
    bars = [0.35, 0.55, 0.45, 0.75, 0.9]
    bw = size // (len(bars) * 2 + 1)
    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            col = bg
            i, rem = divmod(x - bw, 2 * bw)
            if 0 <= i < len(bars) and rem < bw and x >= bw and y >= size - bw - int(bars[i] * (size - 2 * bw)) \
                    and y < size - bw:
                col = fg
            row += bytes(col)
        rows.append(bytes(row))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


_ICON_PNG = _make_icon_png()


# ─────────────────────────────────────────────────────────────
# HTTP SERVER
# ─────────────────────────────────────────────────────────────

class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32


def _feed_public(f: Dict, card: Optional[Dict[str, Any]] = None) -> Dict:
    return {
        "path": f["path"],
        "url": _resource_url(f),
        "title": f["title"],
        "tier": f["tier"],
        "price_usdc_atomic": f["price"],
        "price_usd": int(f["price"]) / 1e6,
        "network": NETWORK,
        "cache_ttl_sec": f["ttl"],
        "description": f["description"],
        # 3.84.0: the 402 of these feeds shows the first-call price; buyer gates compare it with the catalogue
        **({"first_call_price": {"price_usdc_atomic": FIRST_CALL_PRICE, "price_usd": int(FIRST_CALL_PRICE) / 1e6,
                                 "then_usd": int(f["price"]) / 1e6,
                                 "rule": "first paid call per client on the plain answer; the 402 shows this price"}}
           if f["path"] in FIRST_CALL_FEEDS and int(FIRST_CALL_PRICE) < int(f["price"]) else {}),
        **({"query_parameters": f["params"]} if f.get("params") else {}),
        **({"optional_query_parameters": f["optional_params"]} if f.get("optional_params") else {}),
        **({"card": card} if card else {}),
    }


# 3.66.0 FEED CARD (Steer request 6): per feed in /v1/feeds: sources, licence note, canary checks with their 30-day
# match rate, and where stored history starts. Licence notes only say what we know; "see source terms" otherwise.
_SRC_ONCHAIN = "public chain state via public RPCs (no licence needed for reading chain state)"
_SRC_DEFILLAMA = "DefiLlama API (commercial-use consent requested 2026-12-08, answer pending)"
FEED_SOURCES: Dict[str, List[str]] = {
    "regime": ["composite of our own feeds"], "brief": ["composite of our own feeds"],
    "market_signal": ["CoinGecko public API (attribution: Data: CoinGecko)"],
    "funding_rates": ["Binance, Bybit, Hyperliquid public APIs: see source terms"],
    "funding_arb": ["Binance, Bybit, Hyperliquid public APIs: see source terms"],
    "funding_history": ["Binance, Hyperliquid and Lighter public APIs: see source terms"],
    "lighter_markets": ["Lighter public API"], "lighter_funding": ["Lighter public API"],
    "lighter_depth": ["Lighter and Hyperliquid public order books"], "lighter_pool": ["Lighter public API"],
    "fear_greed": ["alternative.me Fear and Greed API: see source terms"],
    "gas_pulse": [_SRC_ONCHAIN, "mempool.space public API: see source terms"], "btc_network": ["mempool.space public API: see source terms"],
    "stablecoins": [_SRC_DEFILLAMA, _SRC_ONCHAIN + " (?coin= and ?view=chains)"],
    "stablecoin_peg": [_SRC_ONCHAIN + "; Chainlink price feeds"], "stablecoin_supply": [_SRC_ONCHAIN],
    "yields": [_SRC_DEFILLAMA + " (plain answer)", _SRC_ONCHAIN + " (lending, pool, park parameters)"],
    "lending_rates": [_SRC_ONCHAIN], "aave_market": [_SRC_ONCHAIN], "liquidation_distance": [_SRC_ONCHAIN],
    "impermanent_loss": [_SRC_ONCHAIN + "; Binance daily closes for volatility"],
    "park_usd": [_SRC_ONCHAIN, "Lighter and Hyperliquid public APIs"],
    "token_risk": [_SRC_ONCHAIN], "verdict": [_SRC_ONCHAIN + "; Binance daily closes for pool volatility"], "token_verdict": [_SRC_ONCHAIN], "token_check": [_SRC_ONCHAIN], "pool_verdict": [_SRC_ONCHAIN + "; Binance daily closes for pool volatility"], "eth_staking": [_SRC_ONCHAIN], "wallet_health": [_SRC_ONCHAIN],
    "aerodrome_pool": [_SRC_ONCHAIN + "; Binance daily closes for volatility"],
    "liquidation_levels": ["Binance, Bybit and OKX public open interest, derived and aggregated (model estimate)"],
    "liquidations": ["Binance, Bybit and OKX public liquidation streams, totals only"],
    "macro_calendar": ["federalreserve.gov calendar pages and bls.gov release schedule (US government work)",
                       "Deribit expiry rule"],
    "defi_tvl": [_SRC_DEFILLAMA], "dex_volume": [_SRC_DEFILLAMA],
    "fees_revenue": [_SRC_DEFILLAMA],
    "event_risk": ["federalreserve.gov FOMC and calendar pages (US government work)", "Deribit expiry rule",
                   _SRC_DEFILLAMA + " (exploits)"],
    "fx": ["ECB euro reference rates (reuse with attribution)"],
    "nl_energy": ["Energy-Charts (CC BY 4.0)"], "eu_energy": ["Energy-Charts (CC BY 4.0)"],
    "nl_energy_cost": ["Energy-Charts (CC BY 4.0)"],
}
CANARY_FOR_FEED = {"market_signal": ["btc_price", "eth_price"], "funding_arb": ["btc_funding_cross_venue"],
                   "funding_rates": ["btc_funding_cross_venue"], "lending_rates": ["aave_usdc_base_two_rpcs"],
                   "aave_market": ["aave_usdc_base_two_rpcs"], "yields": ["aave_usdc_base_two_rpcs"],
                   "stablecoin_peg": ["usdc_peg_chainlink_vs_binance"], "stablecoins": ["usdc_peg_chainlink_vs_binance"],
                   "fear_greed": ["fear_greed"], "regime": ["btc_price", "btc_funding_cross_venue"],
                   "brief": ["btc_price", "eth_price"]}


def feed_card(key: str, canary: Optional[Dict[str, Any]] = None, tape_start: Optional[str] = None) -> Dict[str, Any]:
    checks = (canary or {}).get("checks") or {}
    card: Dict[str, Any] = {"sources": FEED_SOURCES.get(key) or ["see the feed description"]}
    cs = {c: {k: checks[c].get(k) for k in ("match_rate", "days", "verified", "single_source") if k in checks[c]}
          for c in CANARY_FOR_FEED.get(key, []) if c in checks}
    if cs:
        card["canary"] = cs
    hist = []
    if tape_start and key in FEEDTAPE_KEYS:
        hist.append({"where": "daily feed tape (/v1/as-of?source=feedtape)", "from": tape_start})
    if key == "funding_history":
        hist.append({"where": "history/funding.json", "from": "about 400 days back (back-filled)"})
    if hist:
        card["history"] = hist
    return card



def _feeds_with_cards() -> List[Dict[str, Any]]:
    try:
        cy = canary_stats()
    except Exception:  # noqa: BLE001
        cy = None
    days = feedtape_days()
    return [_feed_public(f, feed_card(f["key"], cy, days[0] if days else None)) for f in FEEDS]


CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, HEAD, POST, OPTIONS",
    "Access-Control-Allow-Headers": "PAYMENT-SIGNATURE, X-PAYMENT, Content-Type, Mcp-Session-Id, MCP-Protocol-Version, Authorization, X-Trial, X-Node-Pub, X-Node-Ts, X-Node-Sig",
    "Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE, X-PAYMENT-RESPONSE",
}



# ─────────────────────────────────────────────────────────────
# RETURNING BUYERS (3.35.0)
# 1. Prepaid credit: pay once at /v1/credit ($0.50 over x402), get a bearer token worth $0.60 of calls (+20%),
#    spend it on any feed with `Authorization: Bearer adt_...`. One settlement instead of 100: cheaper for both.
# 2. Free trial: `X-Trial: 1` gives a client 5 free answers in total (hashed IP), global daily cap. Nothing is
#    settled, so there is no facilitator cost; answers say trial and how to pay.
# 3. Stable schemas: every answer carries schema_version per feed; breaking changes bump it.
# ─────────────────────────────────────────────────────────────
CREDIT_PATH = os.path.join(DATA_DIR, "credits.json")
CREDIT_PRICE_ATOMIC = int(os.getenv("CREDIT_PRICE_ATOMIC", "500000"))      # $0.50
CREDIT_VALUE_ATOMIC = int(os.getenv("CREDIT_VALUE_ATOMIC", "600000"))      # $0.60 of calls
CREDIT_DAYS = int(os.getenv("CREDIT_DAYS", "180"))
TRIAL_PER_CLIENT = int(os.getenv("TRIAL_PER_CLIENT", "5"))
TRIAL_PER_DAY = int(os.getenv("TRIAL_PER_DAY", "300"))
TRIAL_PATH = os.path.join(DATA_DIR, "trials.json")
SCHEMA_VERSION = {}  # path -> int; default 1. Bump a feed here when its output shape breaks.
_CREDIT_LOCK = threading.RLock()  # re-entrant: webhook handlers grant credit while holding it
# 3.91.0: 30-day wallet pass (owner asked 2026-12-20). Same bearer token store as credit, row has pass=1.
PASS_DAYS = int(os.getenv("PASS_DAYS", "30"))
PASS_DAILY_CAP = int(os.getenv("PASS_DAILY_CAP", "1000"))
PASS_EXCLUDE = {"/v1/ask", "/v1/discoverability-checklist", "/v1/token-track", "/v1/pool-track"}  # real per-call cost or one-off products
NO_TOKEN_KEYS = ("credit", "pass", "token_track", "pool_track")


def _load_json(path: str) -> Dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _load_json_strict(path: str) -> Dict[str, Any]:
    """For stores that hold money (credits, webhook ids, trials, alerts): a missing file is an empty store, but an
    unreadable or corrupt one must never be mistaken for empty, or the next save would wipe every balance."""
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        if isinstance(exc, ValueError):
            try:
                os.replace(path, path + ".corrupt-" + str(int(time.time())))
            except OSError:
                pass
        raise RuntimeError("store {} unreadable: {}".format(os.path.basename(path), exc))


def _save_json(path: str, obj: Dict[str, Any]) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
    os.replace(tmp, path)


def credit_mint() -> str:
    return "adt_" + secrets.token_urlsafe(24)


def credit_activate(token: str, value: int = CREDIT_VALUE_ATOMIC) -> Dict[str, Any]:
    h = hashlib.sha256(token.encode()).hexdigest()
    with _CREDIT_LOCK:
        db = _load_json_strict(CREDIT_PATH)
        now = int(time.time())
        db = {k: v for k, v in db.items() if v.get("exp", 0) > now and (v.get("bal", 0) > 0 or v.get("pass"))}
        db[h] = {"bal": int(value), "created": now, "exp": now + CREDIT_DAYS * 86400, "calls": 0}
        _save_json(CREDIT_PATH, db)
        return dict(db[h])


def pass_activate(token: str, wallet: str = "") -> Dict[str, Any]:
    h = hashlib.sha256(token.encode()).hexdigest()
    with _CREDIT_LOCK:
        db = _load_json_strict(CREDIT_PATH)
        now = int(time.time())
        db = {k: v for k, v in db.items() if v.get("exp", 0) > now and (v.get("bal", 0) > 0 or v.get("pass"))}
        db[h] = {"pass": 1, "bal": 0, "created": now, "exp": now + PASS_DAYS * 86400, "calls": 0,
                 "wallet": str(wallet or "")[:80], "day": "", "dcalls": 0}
        _save_json(CREDIT_PATH, db)
        return dict(db[h])


def token_is_pass(token: str) -> bool:
    h = hashlib.sha256(str(token or "").encode()).hexdigest()
    with _CREDIT_LOCK:
        return bool((_load_json(CREDIT_PATH).get(h) or {}).get("pass"))


def _pass_charge(row: Dict[str, Any], path: str, commit: bool) -> Tuple[bool, int, str]:
    if path in PASS_EXCLUDE:
        return False, 0, "The 30-day pass does not cover {}; pay per call over x402".format(path)
    day = time.strftime("%Y-%m-%d", time.gmtime())
    used = row.get("dcalls", 0) if row.get("day") == day else 0
    if used >= PASS_DAILY_CAP:
        return False, 0, "Pass fair-use cap of {} answers today reached; resets 00:00 UTC".format(PASS_DAILY_CAP)
    if commit:
        row["day"], row["dcalls"] = day, used + 1
        row["calls"] = row.get("calls", 0) + 1
    return True, 0, ""


def credit_charge(token: str, amount: int, commit: bool = True, path: str = "") -> Tuple[bool, int, str]:
    """(ok, remaining_atomic, error). commit=False only checks the balance."""
    if not token.startswith("adt_") or len(token) > 80:
        return False, 0, "Unknown credit token"
    h = hashlib.sha256(token.encode()).hexdigest()
    with _CREDIT_LOCK:
        db = _load_json_strict(CREDIT_PATH)
        row = db.get(h)
        if not row or row.get("exp", 0) < time.time():
            return False, 0, "Unknown or expired credit token; buy one at /v1/credit or a 30-day pass at /v1/pass"
        if row.get("pass"):
            ok, rem, err = _pass_charge(row, path, commit)
            if ok and commit:
                _save_json(CREDIT_PATH, db)
            return ok, rem, err
        if row["bal"] < amount:
            return False, row["bal"], "Credit too low for this call; top up at /v1/credit"
        if commit:
            row["bal"] -= amount
            row["calls"] = row.get("calls", 0) + 1
            _save_json(CREDIT_PATH, db)
        return True, row["bal"], ""


# ---- 3.87.0: card subscriptions (Creem) that top up the same bearer credit token -------------------------------
# Off unless CREEM_WEBHOOK_SECRET, CREEM_API_KEY and CREEM_PLANS are set. CREEM_PLANS = {"prod_xxx": 12.0} maps a Creem
# subscription product to the USD of calls it grants per paid period. The token is derived from the Creem subscription id,
# so no extra state is needed and a renewal just tops up the same token.
CREEM_WEBHOOK_SECRET = os.getenv("CREEM_WEBHOOK_SECRET", "")
CREEM_API_KEY = os.getenv("CREEM_API_KEY", "")
CREEM_API_BASE = os.getenv("CREEM_API_BASE", "https://api.creem.io")
try:
    CREEM_PLANS = {str(k): float(v) for k, v in json.loads(os.getenv("CREEM_PLANS", "{}")).items()}
except (ValueError, AttributeError):
    CREEM_PLANS = {}
SUB_PERIOD_DAYS = 35


def sub_enabled() -> bool:
    return bool(CREEM_WEBHOOK_SECRET and CREEM_API_KEY and CREEM_PLANS)


def sub_token(sub_id: str) -> str:
    mac = hmac.new(CREEM_WEBHOOK_SECRET.encode(), ("sub:" + sub_id).encode(), hashlib.sha256).digest()
    return "adt_" + base64.urlsafe_b64encode(mac).decode().rstrip("=")[:32]


def sub_topup(sub_id: str, usd: float) -> Dict[str, Any]:
    """Grant one period of credit to the subscription's token (unused balance carries over, capped at 2 periods)."""
    token = sub_token(sub_id)
    h = hashlib.sha256(token.encode()).hexdigest()
    value = int(round(usd * 1e6))
    with _CREDIT_LOCK:
        db = _load_json_strict(CREDIT_PATH)
        now = int(time.time())
        row = db.get(h) or {"bal": 0, "created": now, "calls": 0}
        row["bal"] = min(int(row.get("bal", 0)) + value, 2 * value)
        row["exp"] = now + SUB_PERIOD_DAYS * 86400
        row["sub"] = sub_id
        db[h] = row
        _save_json(CREDIT_PATH, db)
        return dict(row)


def sub_extract(body: Dict[str, Any]) -> Tuple[str, str, str]:
    """(event_type, subscription_id, product_id) from a Creem event, tolerant of nesting."""
    et = str(body.get("eventType") or body.get("event_type") or "")
    obj = body.get("object") or {}
    sub = obj.get("subscription") if isinstance(obj.get("subscription"), dict) else {}
    sid = (sub.get("id") if sub else None) or (obj.get("subscription") if isinstance(obj.get("subscription"), str) else None)
    if not sid and et.startswith("subscription"):
        sid = obj.get("id")
    prod = obj.get("product") if isinstance(obj.get("product"), dict) else {}
    pid = prod.get("id") or (obj.get("product") if isinstance(obj.get("product"), str) else "") or \
        ((obj.get("order") or {}).get("product") if isinstance((obj.get("order") or {}).get("product"), str) else "")
    return et, str(sid or ""), str(pid or "")


def _grant_once(event_id: str, grant) -> Optional[Dict[str, Any]]:
    """Run grant() once per webhook event id. The id is recorded only AFTER the grant succeeded: if the grant raises
    (disk full, unreadable store) the event is not burned, so the provider's retry still pays the customer.
    Returns None for a duplicate."""
    path = os.path.join(DATA_DIR, "sub_events.json")
    with _CREDIT_LOCK:
        seen = _load_json_strict(path)
        if event_id and event_id in seen:
            return None
        row = grant()
        if event_id:
            seen[event_id] = int(time.time())
            if len(seen) > 2000:
                seen = dict(sorted(seen.items(), key=lambda kv: kv[1])[-1000:])
            _save_json(path, seen)
        return row


def sub_handle_event(raw: bytes, signature: str) -> Tuple[int, Dict[str, Any]]:
    if not sub_enabled():
        return 404, {"error": "subscriptions not enabled"}
    good = hmac.new(CREEM_WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good.encode(), (signature or "").strip().lower().encode("utf-8")):
        return 401, {"error": "bad signature"}
    try:
        body = json.loads(raw.decode("utf-8"))
    except ValueError:
        return 400, {"error": "bad json"}
    et, sid, pid = sub_extract(body)
    if et not in ("subscription.paid", "checkout.completed") or not sid:
        return 200, {"ignored": et}
    usd = CREEM_PLANS.get(pid)
    if usd is None:
        return 200, {"ignored": "unknown product", "product": pid}
    # checkout.completed and the first subscription.paid can both arrive; grant once per event id
    eid = str(body.get("id") or "")
    row = _grant_once(eid, lambda: sub_topup(sid, usd))
    if row is None:
        return 200, {"duplicate": eid}
    return 200, {"ok": True, "credit_usd": row["bal"] / 1e6}


def sub_thanks_page(checkout_id: str) -> Tuple[int, str]:
    """Success-URL page: verify the checkout with Creem's API, then show the subscription's token."""
    if not sub_enabled():
        return 404, "Subscriptions are not open yet."
    if not re.fullmatch(r"[A-Za-z0-9_\-]{6,80}", checkout_id or ""):
        return 400, "Missing or invalid checkout id."
    req = urllib.request.Request(CREEM_API_BASE + "/v1/checkouts?checkout_id=" + urllib.parse.quote(checkout_id),
                                 headers={"x-api-key": CREEM_API_KEY, "User-Agent": "agent-data-desk"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            co = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, ValueError, OSError):
        return 502, "Could not verify the checkout right now. Reload in a minute; your payment is safe."
    sub = co.get("subscription")
    sid = sub.get("id") if isinstance(sub, dict) else (sub or "")
    prod = co.get("product")
    pid = prod.get("id") if isinstance(prod, dict) else (prod or "")
    if co.get("status") != "completed" or not sid or pid not in CREEM_PLANS:
        return 402, "This checkout is not completed yet. Reload in a minute."
    token = sub_token(sid)
    h = hashlib.sha256(token.encode()).hexdigest()
    if h not in _load_json(CREDIT_PATH):  # the webhook grants the credit; it normally lands within seconds
        return 202, "Payment received; activating your key. Reload this page in a minute."
    return 200, ("<!doctype html><meta charset=utf-8><title>Your API key</title><body style='font-family:system-ui;max-width:42rem;margin:3rem auto;padding:0 1rem'>"
                 "<h1>You're in</h1><p>Your API key (keep it private):</p><pre style='background:#eee;padding:1rem;overflow:auto'>"
                 + html_escape(token) + "</pre><p>Use it on every feed: <code>curl -H 'Authorization: Bearer " + html_escape(token)
                 + "' https://strawberryking.synology.me/v1/regime</code>. Each call deducts that feed's listed price from your monthly credit; "
                 "unused credit carries over one period. Catalog: <a href='/openapi.json'>/openapi.json</a>. Cancel any time in the Creem receipt email.</p>")


# ---- 3.97.0: Stripe card subscriptions (same bearer credit token as above) ---------------------------------------
# Off unless STRIPE_WEBHOOK_SECRET, STRIPE_API_KEY and STRIPE_PLANS are set. STRIPE_PLANS = {"price_xxx": 12.0} maps a
# recurring Stripe price to the USD of calls per paid period. STRIPE_PAYMENT_LINK is the hosted Payment Link shown on /subscribe
# (its success URL: https://strawberryking.synology.me/subscribe/thanks?session_id={CHECKOUT_SESSION_ID}).
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "")
STRIPE_API_KEY = os.getenv("STRIPE_API_KEY", "")
STRIPE_PAYMENT_LINK = os.getenv("STRIPE_PAYMENT_LINK", "")
STRIPE_TOKEN_SALT = os.getenv("STRIPE_TOKEN_SALT", "")   # keys derive from this; unset = the webhook secret (then rotating it changes every key)
try:
    STRIPE_PLANS = {str(k): float(v) for k, v in json.loads(os.getenv("STRIPE_PLANS", "{}")).items()}
except (ValueError, AttributeError):
    STRIPE_PLANS = {}


def stripe_enabled() -> bool:
    return bool(STRIPE_WEBHOOK_SECRET and STRIPE_API_KEY and STRIPE_PLANS)


def stripe_token(sub_id: str) -> str:
    mac = hmac.new((STRIPE_TOKEN_SALT or STRIPE_WEBHOOK_SECRET).encode(), ("stripe-sub:" + sub_id).encode(), hashlib.sha256).digest()
    return "adt_" + base64.urlsafe_b64encode(mac).decode().rstrip("=")[:32]


def stripe_topup(sub_id: str, usd: float) -> Dict[str, Any]:
    """One period of credit on the subscription's token; unused balance carries over, capped at two periods."""
    h = hashlib.sha256(stripe_token(sub_id).encode()).hexdigest()
    value = int(round(usd * 1e6))
    with _CREDIT_LOCK:
        db = _load_json_strict(CREDIT_PATH)
        now = int(time.time())
        row = db.get(h) or {"bal": 0, "created": now, "calls": 0}
        row["bal"] = min(int(row.get("bal", 0)) + value, 2 * value)
        row["exp"] = now + SUB_PERIOD_DAYS * 86400
        row["sub"] = sub_id
        db[h] = row
        _save_json(CREDIT_PATH, db)
        return dict(row)


def stripe_verify(raw: bytes, header: str, now: Optional[float] = None, tolerance: int = 300) -> bool:
    """Stripe-Signature: t=<unix>,v1=<hex HMAC-SHA256 of '<t>.<raw body>'> (several v1 allowed)."""
    parts = [p.split("=", 1) for p in (header or "").split(",") if "=" in p]
    ts = next((v for k, v in parts if k.strip() == "t"), "")
    sigs = [v.strip() for k, v in parts if k.strip() == "v1"]
    if not ts.isdigit() or not sigs or abs((now or time.time()) - int(ts)) > tolerance:
        return False
    good = hmac.new(STRIPE_WEBHOOK_SECRET.encode(), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(good, s) for s in sigs)


def _walk_strings(node: Any, key: str = "") -> Any:
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _walk_strings(v, k)
    elif isinstance(node, list):
        for v in node:
            yield from _walk_strings(v, key)
    elif isinstance(node, str):
        yield key, node


def stripe_handle_event(raw: bytes, header: str) -> Tuple[int, Dict[str, Any]]:
    if not stripe_enabled():
        return 404, {"error": "subscriptions not enabled"}
    if not stripe_verify(raw, header):
        return 401, {"error": "bad signature"}
    try:
        ev = json.loads(raw.decode("utf-8"))
    except ValueError:
        return 400, {"error": "bad json"}
    etype = str(ev.get("type"))
    obj = (ev.get("data") or {}).get("object") or {}
    if etype in ("charge.refunded", "charge.dispute.created", "charge.dispute.funds_withdrawn",
                 "customer.subscription.deleted"):
        return _stripe_revoke(ev, etype, obj)
    if etype != "invoice.paid":
        return 200, {"ignored": etype}
    pairs = list(_walk_strings(obj))
    sid = next((v for k, v in pairs if k == "subscription" and v.startswith("sub_")), "")
    price = next((v for k, v in pairs if v in STRIPE_PLANS), "")
    if not sid or not price:
        return 200, {"ignored": "no known subscription price"}
    rec = [(ln.get("price") or {}).get("recurring") or {} for ln in ((obj.get("lines") or {}).get("data") or [])
           if isinstance(ln, dict)]
    if any(r and (r.get("interval") != "month" or int(r.get("interval_count") or 1) != 1) for r in rec):
        return 200, {"ignored": "only monthly plans are supported"}   # exp is one billing month
    try:
        paid = int(obj.get("amount_paid") or 0)
    except (TypeError, ValueError):
        paid = 0
    if paid <= 0:   # 100%-off coupon, trial or credit-note invoice: nothing was paid, nothing is granted
        return 200, {"ignored": "invoice paid nothing"}
    eid = str(ev.get("id") or "")
    def grant():
        row = stripe_topup(sid, STRIPE_PLANS[price])
        _stripe_link(sid, [obj.get("id"), obj.get("charge")], STRIPE_PLANS[price], paid)
        return row
    row = _grant_once(eid, grant)
    if row is None:
        return 200, {"duplicate": eid}
    return 200, {"ok": True, "credit_usd": row["bal"] / 1e6}


STRIPE_LINKS = os.path.join(DATA_DIR, "stripe_links.json")


def _stripe_link(sub_id: str, ids: List[Any], usd: float, paid_cents: int) -> None:
    """Remember invoice/charge id -> subscription, so a later refund or dispute can take back that period's credit."""
    with _CREDIT_LOCK:
        db = _load_json_strict(STRIPE_LINKS)
        for i in ids:
            if i:
                db[str(i)] = {"sub": sub_id, "usd": usd, "paid": paid_cents, "t": int(time.time())}
        if len(db) > 4000:
            db = dict(sorted(db.items(), key=lambda kv: kv[1].get("t", 0))[-2000:])
        _save_json(STRIPE_LINKS, db)


def stripe_revoke_credit(sub_id: str, usd: float = 0.0, fraction: float = 1.0) -> Dict[str, Any]:
    """Take credit back: fraction 1 = the whole balance and the key stops; less = that share of one period."""
    h = hashlib.sha256(stripe_token(sub_id).encode()).hexdigest()
    with _CREDIT_LOCK:
        db = _load_json_strict(CREDIT_PATH)
        row = db.get(h)
        if not row:
            return {}
        if fraction >= 0.999:
            row["bal"], row["exp"] = 0, int(time.time())
        else:
            row["bal"] = max(0, int(row.get("bal", 0)) - int(round(usd * 1e6 * fraction)))
        _save_json(CREDIT_PATH, db)
        return dict(row)


def _stripe_charge_ref(charge_id: str) -> str:
    """Invoice id of a charge, from Stripe, for disputes (the dispute object only names the charge)."""
    auth = base64.b64encode((STRIPE_API_KEY + ":").encode()).decode()
    req = urllib.request.Request("https://api.stripe.com/v1/charges/" + urllib.parse.quote(charge_id),
                                 headers={"Authorization": "Basic " + auth, "User-Agent": "agent-data-desk"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return str(json.loads(r.read().decode("utf-8")).get("invoice") or "")
    except (urllib.error.URLError, ValueError, OSError):
        return ""


def _stripe_revoke(ev: Dict[str, Any], etype: str, obj: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    eid = str(ev.get("id") or "")
    if etype == "customer.subscription.deleted":
        sid, usd, frac = str(obj.get("id") or ""), 0.0, 1.0
    else:
        links = _load_json_strict(STRIPE_LINKS)
        is_dispute = etype.startswith("charge.dispute")
        cid = str(obj.get("charge") if is_dispute else obj.get("id") or "")
        inv = str(obj.get("invoice") or "") if not is_dispute else ""
        link = links.get(cid) or links.get(inv)
        if not link and cid:
            link = links.get(_stripe_charge_ref(cid) or "-")
        if not link:
            return 200, {"ignored": "charge not linked to a subscription", "event": etype}
        sid, usd = link["sub"], float(link["usd"])
        frac = 1.0
        if etype == "charge.refunded":
            amount = float(obj.get("amount") or 0)
            frac = min(1.0, float(obj.get("amount_refunded") or 0) / amount) if amount > 0 else 1.0
    if not sid.startswith("sub_"):
        return 200, {"ignored": "no subscription id"}
    row = _grant_once("rev:" + eid + ":" + etype, lambda: stripe_revoke_credit(sid, usd, frac)) if eid else \
        stripe_revoke_credit(sid, usd, frac)
    if row is None:
        return 200, {"duplicate": eid}
    return 200, {"ok": True, "revoked": True, "fraction": frac, "left_usd": (row.get("bal", 0) / 1e6) if row else 0}


def stripe_thanks_page(session_id: str) -> Tuple[int, str]:
    """Success-URL page: verify the Checkout Session with Stripe's API, then show the subscription's key."""
    if not stripe_enabled():
        return 404, "Subscriptions are not open yet."
    if not re.fullmatch(r"cs_[A-Za-z0-9_]{6,200}", session_id or ""):
        return 400, "Missing or invalid session id."
    auth = base64.b64encode((STRIPE_API_KEY + ":").encode()).decode()
    req = urllib.request.Request("https://api.stripe.com/v1/checkout/sessions/" + session_id + "?expand[]=line_items",
                                 headers={"Authorization": "Basic " + auth, "User-Agent": "agent-data-desk"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            cs = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, ValueError, OSError):
        return 502, "Could not verify the payment right now. Reload in a minute; nothing is lost."
    sid = cs.get("subscription")
    sid = sid.get("id") if isinstance(sid, dict) else (sid or "")
    prices = [v for _, v in _walk_strings(cs.get("line_items") or {}) if v in STRIPE_PLANS]
    if cs.get("status") != "complete" or cs.get("payment_status") not in ("paid", "no_payment_required") or not sid or not prices:
        return 402, "This checkout is not completed yet. Reload in a minute."
    token = stripe_token(sid)
    if hashlib.sha256(token.encode()).hexdigest() not in _load_json(CREDIT_PATH):
        return 202, "Payment received; activating your key. Reload this page in a minute."
    return 200, _sub_key_page(token)


def _sub_key_page(token: str) -> str:
    t = html_escape(token)
    return ("<!doctype html><meta charset=utf-8><title>Your API key</title><body style='font-family:system-ui;max-width:42rem;margin:3rem auto;padding:0 1rem'>"
            "<h1>You're in</h1><p>Your API key (keep it private, it is shown here whenever you reload this page):</p>"
            "<pre style='background:#eee;padding:1rem;overflow:auto'>" + t + "</pre>"
            "<p>Use it on every feed: <code>curl -H 'Authorization: Bearer " + t + "' https://strawberryking.synology.me/v1/fx?from=EUR&amp;to=USD</code>. "
            "Each call deducts that feed's listed price from your monthly credit; unused credit carries over one period. "
            "Limits: calls stop when credit is used up; a failed answer is never charged. Catalog: <a href='/openapi.json'>/openapi.json</a>. "
            "Manage or cancel the subscription from the receipt email Stripe sent you.</p>")


def subscribe_page() -> str:
    if stripe_enabled() and STRIPE_PAYMENT_LINK.startswith("https://"):
        usd = max(STRIPE_PLANS.values())
        cta = ("<p><a href='" + html_escape(STRIPE_PAYMENT_LINK) + "' style='display:inline-block;background:#111;color:#fff;padding:.8rem 1.4rem;"
               "border-radius:8px;text-decoration:none'>Subscribe</a></p><p>Monthly card subscription, cancel any time. "
               "Includes $" + ("%g" % usd) + " of calls per month.</p>")
    else:
        cta = "<p>Subscriptions open soon. Meanwhile every feed answers per call over x402 and with prepaid credit at <a href='/v1/credit'>/v1/credit</a>.</p>"
    return ("<!doctype html><meta charset=utf-8><title>Developer plan: Agent Data Desk</title><meta name=viewport content='width=device-width,initial-scale=1'>"
            "<body style='font-family:system-ui;max-width:42rem;margin:3rem auto;padding:0 1rem'><h1>Developer plan</h1>"
            "<p>One API key for our energy, exchange-rate and security feeds: Dutch and EU electricity prices, ECB rates, exploited CVEs and package checks. "
            "Small JSON answers with source, licence and freshness. Pay by card, no wallet needed.</p>" + cta +
            "<h2>How it works</h2><ol><li>Subscribe; the success page shows your key.</li>"
            "<li>Send <code>Authorization: Bearer &lt;key&gt;</code> on any /v1 call.</li>"
            "<li>Each answer deducts its listed price from your monthly credit and shows the remaining balance.</li></ol>"
            "<p>Feeds and prices: <a href='/openapi.json'>/openapi.json</a>. Terms: <a href='/legal/terms'>terms</a>, <a href='/legal/privacy'>privacy</a>.</p>")


def trial_take(ip: str) -> Tuple[bool, int, str]:
    iph = hashlib.sha256(("trial:" + ip).encode()).hexdigest()[:16]
    today = time.strftime("%Y-%m-%d", time.gmtime())
    with _CREDIT_LOCK:
        db = _load_json_strict(TRIAL_PATH)
        day = db.setdefault("_day", {"d": today, "n": 0})
        if day["d"] != today:
            day.update(d=today, n=0)
        used = int(db.get(iph, 0))
        if used >= TRIAL_PER_CLIENT:
            return False, 0, "Free trial used up for this client; pay per call over x402 or buy credit at /v1/credit"
        if day["n"] >= TRIAL_PER_DAY:
            return False, TRIAL_PER_CLIENT - used, "Daily free-trial pool is empty; try tomorrow or pay over x402"
        db[iph] = used + 1
        day["n"] += 1
        _save_json(TRIAL_PATH, db)
        return True, TRIAL_PER_CLIENT - used - 1, ""


def build_feed_answer(feed: Dict, params: Optional[Dict[str, str]]) -> Tuple[Dict, Dict]:
    if params:
        ckey = feed["key"] + ":" + hashlib.sha1(json.dumps(params, sort_keys=True).encode()).hexdigest()[:16]
        data, meta = _qcached(ckey, feed["ttl"], lambda: feed["qbuilder"](params))
        _pb = _provenance_block(feed["key"])
        if _pb and isinstance(data, dict) and "provenance" not in data:
            data = dict(data, provenance=_pb)
        return data, meta
    return _cached(feed["key"], feed["ttl"], feed["builder"])


# ─────────────────────────────────────────────────────────────
# ALERTS (3.36.0): an agent with prepaid credit sets a condition once ("NL power below 5 ct", "BTC crowding above
# 60") and polls GET /alerts/<id> for free as often as it likes. Only when the condition holds is the feed's price
# deducted and the full answer returned (then a cooldown). Polling-based on purpose: the NAS never calls out to
# arbitrary URLs, and the poll is what brings the agent back every day.
# ─────────────────────────────────────────────────────────────
ALERTS_PATH = os.path.join(DATA_DIR, "alerts.json")
ALERT_OPS = {"<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b,
             ">=": lambda a, b: a >= b, "==": lambda a, b: a == b, "!=": lambda a, b: a != b}
ALERTS_PER_TOKEN = 20


def json_path_get(obj: Any, path: str) -> Any:
    """Dotted path with list indexes: zones.NL.now_eur_kwh or assets.BTC.score or buckets.-1.voltage_v."""
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.lstrip("-").isdigit() and -len(cur) <= int(part) < len(cur):
            cur = cur[int(part)]
        elif part == "#" and isinstance(cur, (list, dict)):  # 3.42.0: count, e.g. depeg_alerts.#
            cur = len(cur)
        else:
            raise KeyError("Path '{}' not found at '{}'".format(path, part))
    return cur


def alert_validate(body: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    if not isinstance(body, dict):
        return None, "Body must be JSON: {preset, params, value} or {feed, params, field, op, value, cooldown_min}"
    if body.get("preset") is not None:  # 3.42.0: ready-made derived triggers (GET /alerts/presets)
        pr = ALERT_PRESETS.get(str(body.get("preset")))
        if not pr:
            return None, "Unknown preset; see GET /alerts/presets"
        body = dict(feed=pr["feed"], params=dict(pr.get("params") or {}, **(body.get("params") or {})),
                    field=pr["field"], op=pr["op"],
                    value=body.get("value", pr.get("value")), cooldown_min=body.get("cooldown_min"),
                    preset=str(body.get("preset")))
    feed = FEEDS_BY_PATH.get(str(body.get("feed") or ""))
    if not feed or feed["key"] in ("credit", "pass", "ask"):
        return None, "feed must be a /v1 data feed path, e.g. /v1/eu-energy"
    raw = body.get("params") or {}
    if not isinstance(raw, dict):
        return None, "params must be an object, e.g. {\"zone\": \"NL\"}"
    params: Dict[str, str] = {}
    if feed.get("validate"):
        params, perr = feed["validate"]({str(k): [str(v)] for k, v in raw.items()})
        if params is None:
            return None, "params: " + perr
    elif raw:
        return None, "This feed takes no params"
    field = str(body.get("field") or "")
    op = str(body.get("op") or "")
    if not field or len(field) > 120 or (op not in ALERT_OPS and op != "changed"):
        return None, "field (dotted path into the answer's data) and op (< <= > >= == != changed) are required"
    if op == "changed":  # fires when the value (number or label) differs from the last one seen
        value: Any = None
    else:
        try:
            value = float(body.get("value"))
        except (TypeError, ValueError):
            return None, "value must be a number"
    try:
        cd = int(body.get("cooldown_min") or 60)
    except (TypeError, ValueError):
        return None, "cooldown_min must be a whole number"
    out = {"feed": feed["path"], "params": params or {}, "field": field, "op": op, "value": value,
           "cooldown_min": max(15, min(cd, 7 * 1440))}
    if body.get("preset"):
        out["preset"] = body["preset"]
    return out, ""


def _alert_scalar(v: Any) -> Any:
    """Numbers compare as floats, labels as short strings (for op 'changed')."""
    if isinstance(v, bool) or v is None:
        return str(v)
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        return v[:80]
    raise ValueError("field must point to a number or a label")


def alert_holds(op: str, cur: Any, ref: Any) -> bool:
    if op == "changed":
        return ref is not None and cur != ref
    return ALERT_OPS[op](float(cur), float(ref))


def _alerts_db() -> Dict[str, Any]:
    return _load_json_strict(ALERTS_PATH)


def alert_create(token: str, spec: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    ok, rem, err = credit_charge(token, 0, commit=False)
    if not ok:
        return 402, {"error": err, "buy_credit": "/v1/credit"}
    feed = FEEDS_BY_PATH[spec["feed"]]
    try:
        data, _ = build_feed_answer(feed, spec["params"] or None)
        cur = _alert_scalar(json_path_get(data, spec["field"]))
        if spec["op"] != "changed":
            cur = float(cur)
    except KeyError as exc:
        return 400, {"error": str(exc)}
    except (TypeError, ValueError):
        return 400, {"error": "field must point to a number (or use op 'changed' for a label)"}
    except Exception as exc:  # noqa: BLE001
        return 502, {"error": "Feed unavailable right now, try again: " + str(exc)[:160]}
    th = hashlib.sha256(token.encode()).hexdigest()
    with _CREDIT_LOCK:
        db = _alerts_db()
        if sum(1 for a in db.values() if a.get("owner") == th) >= ALERTS_PER_TOKEN:
            return 429, {"error": "Max {} alerts per credit token".format(ALERTS_PER_TOKEN)}
        aid = "al_" + secrets.token_hex(8)
        db[aid] = dict(spec, owner=th, created=int(time.time()), last_fired=0, fired=0, last_value=cur)
        _save_json(ALERTS_PATH, db)
    return 201, {"id": aid, "poll": "/alerts/" + aid, "price_when_fired_usd": int(feed["price"]) / 1e6,
                 "field_resolves": True, "current_value": cur, "note": "Poll for free with the same Authorization header; credit is "
                 "only used when the condition holds (then a {} min cooldown).".format(spec["cooldown_min"])}


def alert_poll(token: str, aid: str) -> Tuple[int, Dict[str, Any]]:
    th = hashlib.sha256(token.encode()).hexdigest()
    db = _alerts_db()
    a = db.get(aid)
    if not a or a.get("owner") != th:
        return 404, {"error": "Unknown alert for this token"}
    now = int(time.time())
    if now - a.get("last_fired", 0) < a["cooldown_min"] * 60:
        return 200, {"id": aid, "triggered": False, "cooldown_until": a["last_fired"] + a["cooldown_min"] * 60}
    feed = FEEDS_BY_PATH.get(a["feed"])
    if not feed:
        return 410, {"error": "Feed no longer exists"}
    try:
        data, meta = build_feed_answer(feed, a["params"] or None)
        cur = _alert_scalar(json_path_get(data, a["field"]))
        prev = a.get("last_value")
        hit = alert_holds(a["op"], cur, prev if a["op"] == "changed" else a["value"])
    except Exception as exc:  # noqa: BLE001
        return 200, {"id": aid, "triggered": False, "error": "Could not evaluate now: " + str(exc)[:120]}
    if not hit:
        if a["op"] == "changed" and prev is None:
            with _CREDIT_LOCK:
                db = _alerts_db()
                if aid in db:
                    db[aid]["last_value"] = cur
                    _save_json(ALERTS_PATH, db)
        return 200, {"id": aid, "triggered": False, "checked_at": now, "value": cur}
    if meta.get("stale"):   # source down: do not fire (or charge) on the last good copy; retry on the next poll
        return 200, {"id": aid, "triggered": False, "stale": True, "note": "source temporarily unavailable, not charged"}
    ok, rem, err = credit_charge(token, int(feed["price"]))
    if not ok:
        return 402, {"id": aid, "triggered": True, "error": err, "buy_credit": "/v1/credit"}
    with _CREDIT_LOCK:
        db = _alerts_db()
        if aid in db:
            db[aid]["last_fired"] = now
            db[aid]["fired"] = db[aid].get("fired", 0) + 1
            db[aid]["last_value"] = cur
            _save_json(ALERTS_PATH, db)
    cond = "{} changed from {}".format(a["field"], prev) if a["op"] == "changed" else \
        "{} {} {}".format(a["field"], a["op"], a["value"])
    return 200, {"id": aid, "triggered": True, "value": cur, "condition": cond,
                 "data": data, "cache": meta, "schema_version": SCHEMA_VERSION.get(a["feed"], 1),
                 "credit": {"charged_usd": int(feed["price"]) / 1e6, "remaining_usd": rem / 1e6}}


def alert_list(token: str) -> Dict[str, Any]:
    th = hashlib.sha256(token.encode()).hexdigest()
    return {"alerts": [{"id": k, **{x: v[x] for x in ("feed", "params", "field", "op", "value", "cooldown_min", "fired")}}
                       for k, v in _alerts_db().items() if v.get("owner") == th]}


def alert_delete(token: str, aid: str) -> bool:
    th = hashlib.sha256(token.encode()).hexdigest()
    with _CREDIT_LOCK:
        db = _alerts_db()
        if db.get(aid, {}).get("owner") != th:
            return False
        del db[aid]
        _save_json(ALERTS_PATH, db)
    return True


# ─────────────────────────────────────────────────────────────
# 3.42.0 (alert-bot relay, person "pass along 1 and 2", 2026-12-08): sell only DERIVED triggers, and show buyers
# what a trigger would have done. Presets = ready-made alerts on facts that change rarely but matter. The watcher
# (archive loop, every 15 min) evaluates each preset on fixed watch params and logs when it would have fired, so
# every 402 and GET /alerts/presets can say "would have fired N times in the last 7 days" honestly. KEV-based
# presets are counted from CISA's own date_added (a real 7-day backfill). Stop rule: park the presets if no
# outside payer used them by 2027-01-31.
# ─────────────────────────────────────────────────────────────
ALERT_PRESETS: Dict[str, Dict[str, Any]] = {
    "package_risk_change": {"feed": "/v1/package-risk", "field": "verdict", "op": "changed", "needs": ["ecosystem", "name", "version"],
                            "what": "Your dependency's verdict changes (clean/monitor/patch_soon/patch_now), e.g. a CVE "
                                    "in it is added to CISA KEV or gets a high EPSS score.", "kev_based": True},
    "cve_priority_change": {"feed": "/v1/cve-risk", "field": "priority", "op": "changed", "needs": ["cve"],
                            "what": "A CVE's patch priority changes, e.g. it becomes known-exploited (CISA KEV).",
                            "kev_based": True},
    "defi_regime_change": {"feed": "/v1/defi", "field": "total.regime", "op": "changed", "watch": {},
                           "what": "Total DeFi TVL regime flips between risk_on / neutral / risk_off."},
    "lending_label_change": {"feed": "/v1/yields", "params": {"protocol": "aave", "chain": "base"},
                             "field": "answer.label", "op": "changed", "watch": {"protocol": "aave", "chain": "base"},
                             "what": "Lending safety label changes (safe_to_park / caution / withdrawal_risk). "
                                     "params protocol=aave (chain = any of 22 Aave V3 markets, asset = any "
                                     "reserve, default USDC), compound (base|arbitrum|ethereum) or morpho "
                                     "(market=<id>, chain base|robinhood)."},
    "stablecoin_depeg": {"feed": "/v1/stablecoins", "field": "depeg_alerts.#", "op": ">", "value": 0, "watch": {},
                         "what": "A stablecoin with more than $100M supply trades more than 0.5% off its peg."},
    "stable_yield_jump": {"feed": "/v1/yields", "field": "top_sustained_stablecoin_yields.0.apy", "op": ">=",
                          "value": 12, "watch": {},
                          "what": "Best sustained (no reward spike) stablecoin APY on a pool over $10M reaches value %."},
    "eth_gas_below": {"feed": "/v1/gas-pulse", "field": "evm.gas_price_gwei", "op": "<", "value": 0.5, "watch": {},
                      "what": "Ethereum gas price drops below value gwei (good moment to batch transactions)."},
    "nl_power_negative": {"feed": "/v1/nl-today", "field": "energy.now.eur_kwh", "op": "<=", "value": 0, "watch": {},
                          "what": "Dutch day-ahead power price is at or below value EUR/kWh (default 0 = negative price)."},
}
ALERT_WATCH_PATH = os.path.join(DATA_DIR, "alert-watch.json")
ALERT_WATCH_DAYS = 7
_ALERT_WATCH_LOCK = threading.Lock()


def alert_watch_step(rec: Dict[str, Any], pr: Dict[str, Any], cur: Any, now: int) -> bool:
    """Update one preset's watch record with a new value. Returns True when the preset would have fired:
    for 'changed' when the value differs from the last one seen, for thresholds when the condition starts holding."""
    fired = False
    if "last" in rec:
        if pr["op"] == "changed":
            fired = cur != rec["last"]
        else:
            was = alert_holds(pr["op"], rec["last"], pr["value"])
            fired = alert_holds(pr["op"], cur, pr["value"]) and not was
    else:
        rec["since"] = now
    if fired:
        rec.setdefault("fires", []).append({"ts": now, "value": cur, "prev": rec.get("last")})
    rec["last"], rec["checked"] = cur, now
    rec["fires"] = [f for f in rec.get("fires", []) if now - f["ts"] <= 8 * 86400][-200:]
    return fired


# ─────────────────────────────────────────────────────────────
# FREE CHANGE CHECK (3.102.0): GET /v1/changed?feed=/v1/regime&since=<unix ts of your last paid answer>.
# A trading agent needs these reads again only when the picture changes. The check says WHETHER it changed, free and
# without a wallet; what it changed to is the paid answer. A new state counts only after two 15-minute reads in a
# row, so a value sitting on a threshold does not make agents pay for noise. If our own reads stop or an input is
# missing, the check answers "unknown", never "unchanged".
# ─────────────────────────────────────────────────────────────
CHANGE_PATH = os.path.join(DATA_DIR, "signal-changes.json")
CHANGE_FRESH_SEC = 45 * 60
CHANGE_KEEP_SEC = 30 * 86400
_CHANGE_LOCK = threading.Lock()


def _band(v: Any, lim: float) -> str:
    return "high" if float(v) >= lim else "low" if float(v) <= -lim else "mid"


def _regime_state(d: Dict[str, Any]) -> str:
    if d.get("input_errors"):
        raise ValueError("an input is missing")
    return str(d["decision"]["label"])


def _breadth_state(d: Dict[str, Any]) -> str:
    b = d["breadth"]
    up, down = int(b["up_24h"]), int(b["down_24h"])
    if up + down < 8:
        raise ValueError("too few coins")
    return "high" if up >= 0.7 * (up + down) else "low" if down >= 0.7 * (up + down) else "mid"


CHANGE_FEEDS: Dict[str, Dict[str, Any]] = {
    "/v1/regime": {"state": _regime_state, "what": "the market regime label"},
    "/v1/signal": {"state": _breadth_state,
                   "what": "market breadth: 70%+ of the 12 coins up over 24h, 70%+ down, or mixed"},
    "/v1/crowding": {"state": lambda d: _band(d["assets"]["BTC"]["score"], 60),
                     "what": "BTC crowding: crowded long (score 60+), crowded short (-60 or less), or neither"},
    "/v1/funding": {"state": lambda d: _band(d["rates"]["BTCUSDT"]["annualized_pct"], 20),
                    "what": "BTC funding on Binance: +20% a year or more, -20% or less, or in between"},
}


def change_step(rec: Dict[str, Any], state: str, now: int) -> bool:
    """Two reads in a row confirm a change; it is dated at the first of the two."""
    fired = False
    if "state" not in rec or now - int(rec.get("checked") or 0) > CHANGE_FRESH_SEC:
        # first read, or a gap in our own reads: what happened in between is unknown, so tracking restarts here
        rec.clear()
        rec.update(state=state, tracked_since=now, changes=[])
    elif state == rec["state"]:
        rec.pop("pending", None)
    elif (rec.get("pending") or {}).get("state") == state:
        rec["changes"].append(rec.pop("pending")["ts"])
        rec["state"], fired = state, True
    else:
        rec["pending"] = {"state": state, "ts": now}
    rec["checked"] = now
    rec["changes"] = [t for t in rec["changes"] if now - t <= CHANGE_KEEP_SEC]
    return fired


def change_watch_once(now: Optional[int] = None) -> None:
    with _CHANGE_LOCK:
        db = _load_json(CHANGE_PATH)
        for path, cf in CHANGE_FEEDS.items():
            try:
                data, meta = build_feed_answer(FEEDS_BY_PATH[path], None)
                if meta.get("stale"):
                    continue
                state = cf["state"](data)
            except Exception:  # noqa: BLE001 - no read: the check turns to unknown by itself
                continue
            change_step(db.setdefault(path, {}), state, int(now or time.time()))
        _save_json(CHANGE_PATH, db)


def change_check(query: Dict[str, List[str]], now: Optional[int] = None) -> Tuple[int, Dict[str, Any]]:
    now = int(now or time.time())
    path = (query.get("feed") or ["/v1/regime"])[0].strip()
    path = path if path.startswith("/") else "/v1/" + path
    if path not in CHANGE_FEEDS:
        return 400, {"error": "feed must be one of " + ", ".join(CHANGE_FEEDS)}
    raw = (query.get("since") or [""])[0].strip()
    if raw and not re.fullmatch(r"\d{9,11}", raw):
        return 400, {"error": "since must be unix seconds, e.g. the timestamp of your last paid answer"}
    rec = _load_json(CHANGE_PATH).get(path) or {}
    known = bool(rec) and now - int(rec.get("checked") or 0) <= CHANGE_FRESH_SEC
    out: Dict[str, Any] = {"feed": path, "free": True, "watches": CHANGE_FEEDS[path]["what"],
                           "status": "ok" if known else "unknown"}
    if known:
        ch = rec["changes"]
        out.update(checked_utc=_utc(rec["checked"]), tracked_since_utc=_utc(rec["tracked_since"]),
                   last_change_utc=_utc(ch[-1]) if ch else None,
                   changes_7d=sum(1 for t in ch if now - t <= 7 * 86400))
        if raw:
            since = int(raw)
            if ch and ch[-1] > since:
                out["changed"] = True
            elif since < rec["tracked_since"]:
                out["changed"], out["why"] = None, "we have no unbroken record back to that time"
            else:
                out["changed"] = False
    else:
        out["changed"], out["why"] = None, "no recent complete read on our side; do not read this as unchanged"
    out.update(check_again_after_sec=900, rule="a change counts after two 15-minute reads in a row, so it can show up to 30 minutes late",
               market_wide="whole market or BTC, not per ?coin=",
               answer={"url": PUBLIC_BASE_URL + path, "price_usd": int(FEEDS_BY_PATH[path]["price"]) / 1e6})
    return 200, out


def alert_watch_once(now: Optional[int] = None) -> Dict[str, Any]:
    now = int(now or time.time())
    with _ALERT_WATCH_LOCK:
        db = _load_json(ALERT_WATCH_PATH)
        for name, pr in ALERT_PRESETS.items():
            if "watch" not in pr:
                continue
            feed = FEEDS_BY_PATH.get(pr["feed"])
            if not feed:
                continue
            try:
                data, _ = build_feed_answer(feed, dict(pr["watch"]) or None)
                cur = _alert_scalar(json_path_get(data, pr["field"]))
            except Exception:  # noqa: BLE001 - one source down must not stop the others
                continue
            alert_watch_step(db.setdefault(name, {}), pr, cur, now)
        _save_json(ALERT_WATCH_PATH, db)
    try:
        kev_catalog()  # keep the KEV copy warm for the 402 alert samples
    except Exception:  # noqa: BLE001
        pass
    return db


def _kev_recent(days: int, now: int, fetch: bool = True) -> List[Dict[str, Any]]:
    try:
        if fetch:
            kev = kev_catalog()
        else:  # quote path: never wait on CISA, use whatever copy is cached (the watcher keeps it warm)
            with _QCACHE_LOCK:
                hit = _QCACHE.get("vuln_kev_catalog")
            kev = hit[1]["kev"] if hit else {}
    except Exception:  # noqa: BLE001
        return []
    cut = time.strftime("%Y-%m-%d", time.gmtime(now - days * 86400))
    rows = [{"cve": c, "date_added": (v or {}).get("date_added"), "vendor": (v or {}).get("vendor"),
             "product": (v or {}).get("product")} for c, v in kev.items() if str((v or {}).get("date_added") or "") > cut]
    return sorted(rows, key=lambda r: str(r["date_added"]), reverse=True)


def alert_preset_stats(name: str, now: Optional[int] = None, fetch: bool = True) -> Dict[str, Any]:
    now = int(now or time.time())
    pr = ALERT_PRESETS[name]
    feed = FEEDS_BY_PATH.get(pr["feed"]) or {}
    out: Dict[str, Any] = {"preset": name, "feed": pr["feed"], "what": pr["what"],
                           "condition": "{} {}{}".format(pr["field"], pr["op"],
                                                         "" if pr["op"] == "changed" else " " + str(pr["value"])),
                           "price_when_fired_usd": int(feed.get("price") or 0) / 1e6}
    if pr.get("needs"):
        out["needs_params"] = pr["needs"]
    if pr.get("kev_based"):
        rec = _kev_recent(ALERT_WATCH_DAYS, now, fetch)
        out["would_have_fired_7d"] = len(rec)
        out["basis"] = ("CVEs CISA added to KEV in the last 7 days; an alert on any one of them (or a package "
                        "containing it) would have fired")
        if rec:
            out["last_fire"] = rec[0]
        return out
    rec = _load_json(ALERT_WATCH_PATH).get(name) or {}
    fires = [f for f in rec.get("fires", []) if now - f["ts"] <= ALERT_WATCH_DAYS * 86400]
    out["would_have_fired_7d"] = len(fires)
    out["watch_params"] = pr.get("watch") or {}
    if rec.get("since"):
        out["tracking_since_utc"] = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(rec["since"]))
        if now - rec["since"] < ALERT_WATCH_DAYS * 86400:
            out["basis"] = "partial window: tracked every 15 min since tracking_since_utc"
    else:
        out["basis"] = "tracking starts within 15 min of this release"
    if "last" in rec:
        out["current_value"] = rec["last"]
    if fires:
        f = fires[-1]
        out["last_fire"] = {"utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(f["ts"])), "value": f["value"],
                            "previous": f.get("prev")}
    return out


def alert_presets_doc() -> Dict[str, Any]:
    now = int(time.time())
    return {"presets": [alert_preset_stats(n, now) for n in ALERT_PRESETS],
            "how": "POST /alerts with Authorization: Bearer <credit token> and JSON {\"preset\": \"<name>\", "
                   "\"params\": {...}, \"value\": <optional threshold>}. Poll GET /alerts/<id> for free; credit is "
                   "only used when it fires. Credit: /v1/credit ($0.50 buys $0.60). A 30-day pass (/v1/pass, $5) "
                   "covers every alert firing with no per-fire charge.",
            "why_presets": "Each preset is a derived trigger (a label or threshold crossing), not raw data: you pay "
                           "only on the rare moments it matters."}


def alert_sample_for(path: str) -> Optional[Dict[str, Any]]:
    """Best preset for a feed, for the 402 body: a live trigger sample and the 7-day count."""
    names = [n for n, p in ALERT_PRESETS.items() if p["feed"] == path]
    if not names:
        return None
    try:
        stats = [alert_preset_stats(n, fetch=False) for n in names]
    except Exception:  # noqa: BLE001
        return None
    best = max(stats, key=lambda x: x.get("would_have_fired_7d", 0))
    best["set_it"] = "POST /alerts {\"preset\": \"%s\"} with a credit token; free polling; all presets: GET /alerts/presets" % best["preset"]
    return best


# ── 3.42.0: first paid call per wallet at $0.003 on the listings with views but no buyers ──
FIRST_CALL_PRICE = os.getenv("FIRST_CALL_PRICE_ATOMIC", "3000")
FIRST_CALL_FEEDS = {"/v1/package-risk", "/v1/nl-today", "/v1/yields", "/v1/gas-pulse"}
FIRST_CALL_PATH = os.path.join(DATA_DIR, "first-call.json")
_FIRST_CALL_LOCK = threading.Lock()


def _fc_key(path: str, kind: str, ident: str) -> str:
    return "{}|{}|{}".format(path, kind, hashlib.sha256(str(ident).lower().encode()).hexdigest()[:20])


def first_call_used(path: str, ip: str = "", wallet: str = "") -> bool:
    db = _load_json(FIRST_CALL_PATH)
    return bool((ip and _fc_key(path, "ip", ip) in db) or (wallet and _fc_key(path, "w", wallet) in db))


def first_call_mark(path: str, ip: str, wallet: str) -> None:
    with _FIRST_CALL_LOCK:
        db = _load_json(FIRST_CALL_PATH)
        now = int(time.time())
        for kind, ident in (("ip", ip), ("w", wallet)):
            if ident:
                db[_fc_key(path, kind, ident)] = now
        if len(db) > 50000:
            db = dict(sorted(db.items(), key=lambda kv: kv[1])[-40000:])
        _save_json(FIRST_CALL_PATH, db)


def first_call_eligible(feed: Dict, params: Optional[Dict[str, str]]) -> bool:
    """Only the plain answer of a first-call feed (yields with ?protocol/?pool keeps its own price), and only when
    the normal price is higher (never raises a price)."""
    if feed["path"] not in FIRST_CALL_FEEDS or int(FIRST_CALL_PRICE) >= int(feed["price"]):
        return False
    if feed["path"] == "/v1/yields" and params:
        return False
    return int(FIRST_CALL_PRICE) >= int(COST_MARGIN * FACILITATOR_FEE_USD * 1e6)


def payload_payer(payload: Optional[Dict]) -> str:
    try:
        return str(((payload.get("payload") or {}).get("authorization") or {}).get("from") or "").lower()
    except Exception:  # noqa: BLE001
        return ""


def payload_amount(payload: Optional[Dict]) -> str:
    try:
        return str((payload.get("accepted") or {}).get("amount") or payload.get("maxAmountRequired") or "")
    except Exception:  # noqa: BLE001
        return ""


# ── 3.37.0: keep agents coming back: related feeds + refresh time in every answer; A2A agent card; MCP get_data ──
# 3.48.0: outside buyers (11 Dec 2026) mostly buy crypto context: defi, signal, regime. Point these at each other
# first, then fill by tag overlap.
# 3.76.0: the one daily repeat buyer pattern (14 Dec) pulls cve-risk, fees and defi together: link them.
RELATED_PINNED = {"/v1/signal": ["/v1/regime", "/v1/defi"], "/v1/defi": ["/v1/regime", "/v1/fees", "/v1/cve-risk"],
                  "/v1/fees": ["/v1/defi", "/v1/cve-risk"], "/v1/cve-risk": ["/v1/defi", "/v1/fees"],
                  "/v1/regime": ["/v1/defi", "/v1/signal"], "/v1/global": ["/v1/regime"],
                  "/v1/fear-greed": ["/v1/regime"], "/v1/stablecoins": ["/v1/regime"],
                  # 3.106.0: only token-risk and impermanent-loss are found by search so far, so they lead to the rest
                  "/v1/token-risk": ["/v1/token-check", "/v1/token-verdict"],
                  "/v1/token-check": ["/v1/token-verdict", "/v1/token-track"],
                  "/v1/token-verdict": ["/v1/token-track", "/v1/pool-verdict"],
                  "/v1/pool-verdict": ["/v1/pool-track", "/v1/token-verdict"],
                  "/v1/impermanent-loss": ["/v1/pool-verdict"], "/v1/aerodrome-pool": ["/v1/pool-verdict"]}


def related_feeds(path: str, n: int = 3) -> List[Dict[str, Any]]:
    f = FEEDS_BY_PATH.get(path) or {}
    tags = set(f.get("tags") or [])
    pinned = [p for p in RELATED_PINNED.get(path, []) if p in FEEDS_BY_PATH and p != path]
    scored = sorted(((len(tags & set(g.get("tags") or [])), g["path"]) for g in FEEDS
                     if g["path"] != path and g["path"] not in pinned and g["key"] not in NO_TOKEN_KEYS), reverse=True)
    paths = (pinned + [p for sc, p in scored if sc > 0])[:n]
    return [{"path": p, "title": FEEDS_BY_PATH[p]["title"], "price_usd": int(FEEDS_BY_PATH[p]["price"]) / 1e6}
            for p in paths]


def answer_extras(feed: Dict) -> Dict[str, Any]:
    ttl = int(feed.get("ttl") or 60)
    again = {"call_again": {"when": "this changes: " + CHANGE_FEEDS[feed["path"]]["what"],
                            "free_check": "{}/v1/changed?feed={}&since={}".format(PUBLIC_BASE_URL, feed["path"], int(time.time())),
                            "every_sec": 900}} if feed.get("path") in CHANGE_FEEDS else {}
    return {**again, "refresh_after_sec": ttl, "related": related_feeds(feed["path"]),
            "tip": "Calling daily? /v1/credit: $0.50 buys $0.60 of calls; alerts: POST /alerts.",
            # 3.48.1: buyers are anonymous wallets; this is the only no-spam way to hear what they need.
            "feedback": {"ask": "What should this answer add, or which feed do you need next? One line is enough.",
                         "method": "POST", "url": PUBLIC_BASE_URL + "/requests",
                         "body": {"type": "missing_field|new_feed|quality_issue", "feed": feed["path"], "want": "..."},
                         "free": True},
            # 3.101.0: voluntary only. A wallet has no inbox, so a buyer who wants notice of changes must leave one.
            "stay_in_touch": {"optional": True, "why": "notice before this feed changes or stops",
                              "method": "POST", "url": PUBLIC_BASE_URL + "/requests",
                              "body": {"type": "buyer", "feed": feed["path"], "want": "what you use it for",
                                       "contact": "a public address of the agent or business"},
                              "privacy": "never published or shared"}}


def a2a_agent_card() -> Dict[str, Any]:
    skills = [{"id": f["key"], "name": f["title"], "description": f["description"][:300], "tags": f.get("tags") or [],
               "examples": [_resource_url(f) + ("?" + urllib.parse.urlencode(f["params"]) if f.get("params") else "")]}
              for f in FEEDS]
    return {"protocolVersion": "0.3.0", "name": SERVICE_NAME,
            "supportedInterfaces": [{"url": PUBLIC_BASE_URL or "/", "protocolBinding": "HTTP+JSON", "protocolVersion": "1.0"}],
            "description": "Pay-per-call data for agents: crypto, DeFi, EU energy, security, point-in-time records. "
                           "x402 (USDC on Base), no account; 5 free trial answers with X-Trial: 1; prepaid credit at /v1/credit.",
            "url": PUBLIC_BASE_URL or "/", "version": VERSION, "preferredTransport": "HTTP+JSON",
            "provider": {"organization": "Agent Data Desk", "url": PUBLIC_BASE_URL or "/"},
            "capabilities": {"streaming": False, "pushNotifications": False},
            "defaultInputModes": ["application/json"], "defaultOutputModes": ["application/json"],
            "documentationUrl": (PUBLIC_BASE_URL or "") + "/llms.txt",
            "additionalInterfaces": [{"url": (PUBLIC_BASE_URL or "") + "/mcp", "transport": "MCP"},
                                     {"url": (PUBLIC_BASE_URL or "") + "/openapi.json", "transport": "OpenAPI"}],
            "skills": skills}

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 12

    def _send(self, status: int, raw: bytes, ctype: str, extra_headers: Optional[Dict[str, str]] = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        for k, v in CORS_HEADERS.items():
            self.send_header(k, v)
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _client_ip(self) -> str:
        """Caller address for rate limits (free trial, first-call price). X-Forwarded-For / X-Real-IP are believed only
        when the TCP peer is a loopback or private address (our own reverse proxy); a direct public caller cannot spoof
        them. Behind a proxy the entry that proxy appended is used (TRUSTED_PROXY_HOPS from the right, default 1), never
        the client-supplied first one."""
        peer = self.client_address[0] if self.client_address else ""
        try:
            a = ipaddress.ip_address(peer)
            a = getattr(a, "ipv4_mapped", None) or a
            trusted = a.is_private or a.is_loopback
        except ValueError:
            trusted = False
        if not trusted:
            return peer
        parts = [x.strip() for x in (self.headers.get("X-Forwarded-For") or "").split(",") if x.strip()]
        hops = max(1, int(os.getenv("TRUSTED_PROXY_HOPS", "1") or 1))
        if len(parts) >= hops:
            return parts[-hops]
        return self.headers.get("X-Real-IP") or peer

    def _send_json(self, status: int, body: Any, extra_headers: Optional[Dict[str, str]] = None):
        self._send(status, json.dumps(body, separators=(",", ":")).encode("utf-8"), "application/json",
                   extra_headers)

    def _payment_required(self, feed: Dict, reason: str, version: int = 2):
        record_quote(feed["path"])
        if feed.get("key") == "cross_market":
            xm_log("challenge", None, quality_status="invalid" if reason.startswith("Invalid") else None)
        try:
            ip = self._client_ip()
            record_looker(feed["path"], self.headers.get("User-Agent"), ip)
        except Exception:  # noqa: BLE001 - logging must never break a quote
            pass
        pr = payment_required_v2(feed, reason)
        headers = {"PAYMENT-REQUIRED": payment_required_header(pr)}
        if version == 1 or X402_V1_BODY:
            body = {"x402Version": 1, "error": reason, "accepts": [requirements_v1(feed)]}
        else:
            body = dict(pr)
            # 3.22.0: help agents decide. A sample of what they get, and how to ask for missing data (free).
            info = {"ask_for_data": "POST {}/requests with JSON {{\"want\": \"...\"}} (free, 50/day)".format(PUBLIC_BASE_URL),
                    "catalog": "{}/llms.txt".format(PUBLIC_BASE_URL)}
            info["charging"] = CHARGING_POLICY
            info["errors"] = {"400": "invalid parameters, not charged", "402": "payment missing or not accepted, not charged",
                              "502": "source unavailable, not charged", "503": "source temporarily unavailable, not charged",
                              "504": "answer too slow, not charged"}
            if not feed.get("no_trial"):
                info["trial"] = "Send header X-Trial: 1 for 5 free answers per client (no wallet needed)."
                info["try_free"] = "curl -H 'X-Trial: 1' '{}'".format(_resource_url(feed) + (
                    "?" + urllib.parse.urlencode(feed["params"]) if feed.get("params") and feed.get("qbuilder") else ""))
            info["prepaid"] = "Daily caller? /v1/credit: pay $0.50 once, get $0.60 of calls; then Authorization: Bearer <token>."
            if feed.get("example"):
                info["sample_response"] = feed["example"]
            info["preview"] = "{}{}/preview (free: last stored real answer or the example, with field types and units)".format(
                PUBLIC_BASE_URL, feed["path"])
            info["status"] = "{}/status (free: uptime, incidents, per-feed freshness)".format(PUBLIC_BASE_URL)
            if uptime_line():
                info["uptime"] = uptime_line()
            if feed.get("first_call"):
                info["first_call"] = {"price_usd": int(feed["price"]) / 1e6, "then_usd": int(feed["normal_price"]) / 1e6,
                                      "rule": "first paid call per wallet on this feed"}
            try:
                smp = alert_sample_for(feed["path"])
                if smp:
                    info["alert_sample"] = smp
            except Exception:  # noqa: BLE001 - a sample must never break a quote
                pass
            body["info"] = info
        self._send_json(402, body, headers)

    def _handle_paid_feed(self, feed: Dict):
        params = None
        payload, version, err = parse_payment_header(self.headers)
        if feed.get("validate"):  # query feeds: a bad query is answered before any charge
            params, perr = feed["validate"](urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query,
                                                                  keep_blank_values=True))
            if params and feed.get("price_fn"):  # per-question price (never below the cost of the feed it uses)
                feed = dict(feed, price=feed["price_fn"](params))
            if params is None:
                if payload is None:
                    # No payment yet: answer with the 402 first so the price is always visible to scanners.
                    self._payment_required(feed, "Invalid query: " + str(perr)[:200], version)
                else:
                    self._send_json(feed.get("invalid_status", 400), {"error": perr, "charged": False,
                                                                       "example": feed.get("params")})
                return
        if self.headers.get("X-Bridge-Token") and feed["key"] not in NO_TOKEN_KEYS and bridge_ok(self.headers.get("X-Bridge-Token")):
            self._serve_unsettled(feed, params, "bridge", "")
            return
        gw = gateway_match(self.headers, feed)
        if gw:
            self._serve_unsettled(feed, params, "gateway", gw)
            return
        auth = (self.headers.get("Authorization") or "").strip()
        if auth.startswith("Bearer adt_") and feed["key"] not in NO_TOKEN_KEYS and not feed.get("no_credit"):
            self._serve_unsettled(feed, params, "credit", auth[7:].strip())
            return
        fc_ip = ""
        if first_call_eligible(feed, params):
            fc_ip = self._client_ip()
            payer = payload_payer(payload)
            normal = dict(feed)
            cheap = dict(feed, price=FIRST_CALL_PRICE, normal_price=feed["price"], first_call=True)
            if payload is None:
                feed = normal if first_call_used(feed["path"], ip=fc_ip) else cheap
            elif payload_amount(payload) == str(FIRST_CALL_PRICE):
                if first_call_used(feed["path"], wallet=payer) or not payer:
                    self._payment_required(normal, "First-call price already used by this wallet on this feed", version)
                    return
                feed = cheap
            else:
                fc_ip = ""
        if payload is None and self.headers.get("X-Node-Sig") and feed["path"] in GIVE_FEEDS:
            pk, nerr = node_check(self.headers.get("X-Node-Pub") or "", self.headers.get("X-Node-Ts") or "",
                                  self.headers.get("X-Node-Sig") or "", self.path)
            if pk:
                self._serve_unsettled(feed, params, "node", pk)
                return
            err = "Node access refused: " + nerr
        if payload is None and (self.headers.get("X-Trial") or "").strip() == "1" and feed["key"] not in NO_TOKEN_KEYS \
                and not feed.get("no_trial"):
            self._serve_unsettled(feed, params, "trial", "")
            return
        if payload is None:
            self._payment_required(feed, err, version)
            return
        err = check_payload_matches(payload, version, feed)
        if err:
            self._payment_required(feed, err, version)
            return
        attach_discovery(payload, version, feed)

        ok, reason = verify_payment(payload, version, feed)
        if not ok:
            self._payment_required(feed, reason, version)
            return

        if feed["key"] == "pass":  # 30-day pass: token minted, handed out only after settlement
            token = credit_mint()
            ok, reason, settlement = settle_payment(payload, version, feed)
            if not ok:
                self._payment_required(feed, reason, version)
                return
            row = pass_activate(token, (settlement or {}).get("payer") or payload_payer(payload))
            record_sale(feed, settlement, self.headers.get("User-Agent"))
            headers = {"PAYMENT-RESPONSE" if version >= 2 else "X-PAYMENT-RESPONSE": _b64json(settlement)} if settlement else {}
            self._send_json(200, {"timestamp": int(time.time()), "payTo": PAY_TO, "settlement": settlement,
                                  "data": {"feed": "pass", "token": token, "wallet": row["wallet"],
                                           "expires_utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(row["exp"])),
                                           "daily_cap": PASS_DAILY_CAP, "excluded": sorted(PASS_EXCLUDE),
                                           "use": "Send `Authorization: Bearer <token>` on any /v1 feed (or credit_token "
                                                  "in MCP get_data). Store it like a key; it is shown once. No auto-renew."}}, headers)
            return

        if feed["key"] == "credit":  # prepaid bundle: token is minted, handed out only after settlement
            token = credit_mint()
            ok, reason, settlement = settle_payment(payload, version, feed)
            if not ok:
                self._payment_required(feed, reason, version)
                return
            row = credit_activate(token)
            record_sale(feed, settlement, self.headers.get("User-Agent"))
            headers = {"PAYMENT-RESPONSE" if version >= 2 else "X-PAYMENT-RESPONSE": _b64json(settlement)} if settlement else {}
            self._send_json(200, {"timestamp": int(time.time()), "payTo": PAY_TO, "settlement": settlement,
                                  "data": {"feed": "credit", "token": token, "credit_usd": row["bal"] / 1e6,
                                           "expires_utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(row["exp"])),
                                           "use": "Send `Authorization: Bearer <token>` on any /v1 feed; each call "
                                                  "deducts that feed's price. Store the token like a key; it is shown once.",
                                           "balance": "Every credit-paid answer shows credit.remaining_usd."}}, headers)
            return

        # Build BEFORE settling: if upstream is down the agent is not charged.
        t_build = time.time()
        try:
            if params:
                ckey = feed["key"] + ":" + hashlib.sha1(json.dumps(params, sort_keys=True).encode()).hexdigest()[:16]
                data, meta = _qcached(ckey, feed["ttl"], lambda: feed["qbuilder"](params))
                _pb = _provenance_block(feed["key"])
                if _pb and isinstance(data, dict) and "provenance" not in data:
                    data = dict(data, provenance=_pb)
            else:
                data, meta = _cached(feed["key"], feed["ttl"], feed["builder"])
        except Exception as exc:
            if feed["key"] == "cross_market":
                xm_log("error", params, quality_status="stale" if getattr(exc, "http_status", 0) == 503 else
                       "upstream_error", latency_ms=int((time.time() - t_build) * 1000))
            self._send_json(getattr(exc, "http_status", 502), {"error": "Upstream feed error (payment not settled): {}".format(str(exc)[:300]), "charged": False})
            return

        if time.time() - t_build > SETTLE_DEADLINE_SEC:
            # 3.28.2: the buyer has probably timed out already. Never charge for an answer it may not receive.
            self._send_json(504, {"error": "Answer took longer than {} s; payment not settled, not charged. Retry "
                                           "shortly (cached now).".format(SETTLE_DEADLINE_SEC), "charged": False})
            return
        if meta.get("stale"):
            # 3.70.0: the source is down and this is the last good copy. Deliver it, flagged, but never settle.
            body = {"timestamp": int(time.time()), "charged": False, "cache": meta, "data": data,
                    "meta": answer_meta(feed, data, meta, billable=False),
                    "schema_version": SCHEMA_VERSION.get(feed["path"], 1)}
            body.update(answer_extras(feed))
            self._send_json(200, body)
            return
        ok, reason, settlement = settle_payment(payload, version, feed)
        if not ok:
            self._payment_required(feed, reason, version)
            return

        record_sale(feed, settlement, self.headers.get("User-Agent"))
        if feed.get("after_paid"):
            try:
                data = feed["after_paid"](params, settlement, data)
            except Exception as exc:  # noqa: BLE001 - paid: never lose the answer; log for the weekly card
                print("after_paid failed for {}: {}".format(feed["path"], str(exc)[:200]))
        if feed.get("first_call") or fc_ip:
            try:
                first_call_mark(feed["path"], fc_ip, (settlement or {}).get("payer") or payload_payer(payload))
            except Exception:  # noqa: BLE001
                pass
        headers = {}
        if settlement:
            headers["PAYMENT-RESPONSE" if version >= 2 else "X-PAYMENT-RESPONSE"] = _b64json(settlement)
        ts = int(time.time())
        body = {"timestamp": ts, "payTo": PAY_TO, "settlement": settlement, "cache": meta, "data": data,
                "meta": answer_meta(feed, data, meta, billable=True),
                "schema_version": SCHEMA_VERSION.get(feed["path"], 1)}
        body.update(answer_extras(feed))
        try:
            body["receipt"] = make_receipt(feed["path"], ts, data, (settlement or {}).get("payer"))
        except Exception:  # noqa: BLE001 - a receipt problem must never block a paid answer
            pass
        self._send_json(200, body, headers)

    def _bearer(self) -> str:
        a = (self.headers.get("Authorization") or "").strip()
        return a[7:].strip() if a.startswith("Bearer adt_") else ""

    def _serve_unsettled(self, feed: Dict, params: Optional[Dict[str, str]], mode: str, token: str) -> None:
        """Answer paid from prepaid credit, or as a free trial. Balance/quota is checked first, taken only after
        the answer is built, so a failed upstream costs nothing."""
        price = int(feed["price"])
        ip = self._client_ip()
        if mode == "credit":
            ok, rem, cerr = credit_charge(token, price, commit=False, path=feed["path"])
            if not ok:
                self._send_json(402, {"error": cerr, "charged": False, "buy_credit": "/v1/credit"})
                return
        if mode == "bridge" and not bridge_take(feed["path"], commit=False):
            self._send_json(429, {"error": "bridge daily cap reached", "charged": False})
            return
        try:
            data, meta = build_feed_answer(feed, params)
        except Exception as exc:  # noqa: BLE001
            if feed["key"] == "cross_market":
                xm_log("error", params, quality_status="stale" if getattr(exc, "http_status", 0) == 503 else
                       "upstream_error")
            self._send_json(getattr(exc, "http_status", 502),
                            {"error": "Upstream feed error (nothing deducted): {}".format(str(exc)[:300]), "charged": False})
            return
        if mode == "credit" and meta.get("stale"):
            # last good copy while the source is down: delivered, flagged, never charged (same rule as x402)
            ok, rem, cerr = credit_charge(token, price, commit=False, path=feed["path"])
            extra = {"credit": {"charged_usd": 0, "remaining_usd": rem / 1e6, "why": "stale answer, not charged"}}
        elif mode == "credit":
            ok, rem, cerr = credit_charge(token, price, path=feed["path"])
            if not ok:
                self._send_json(402, {"error": cerr, "charged": False, "buy_credit": "/v1/credit"})
                return
            extra = {"pass": {"valid": True, "charged_usd": 0}} if token_is_pass(token) else \
                {"credit": {"charged_usd": price / 1e6, "remaining_usd": rem / 1e6}}
        elif mode == "bridge":
            if not bridge_take(feed["path"]):
                self._send_json(429, {"error": "bridge daily cap reached", "charged": False})
                return
            extra = {"bridge": True}
        elif mode == "node":
            ok, left = node_take(token)
            if not ok:
                self._payment_required(feed, "Free node answers used up for today; pay over x402", 2)
                return
            extra = {"node": {"free_answers_left_today": left, "why": "this home shares readings (give-to-get)"}}
        elif mode == "gateway":
            extra = {"gateway": token}
        else:
            ok, left, terr = trial_take(ip)
            if not ok:
                self._payment_required(feed, terr, 2)
                return
            extra = {"trial": {"free_answers_left": left, "then": "pay per call over x402 (402 shows the price) "
                               "or prepay at /v1/credit ($0.50 buys $0.60 of calls)"}}
        body = {"timestamp": int(time.time()), "cache": meta, "data": data,
                "meta": answer_meta(feed, data, meta, billable=mode not in ("trial", "bridge") and not meta.get("stale")),
                "schema_version": SCHEMA_VERSION.get(feed["path"], 1)}
        body.update(extra)
        body.update(answer_extras(feed))
        self._send_json(200, body)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path.rstrip("/") or "/"
        if path == "/stripe/webhook":
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if 0 < n <= 262144 else b""
            code, out = stripe_handle_event(raw, self.headers.get("Stripe-Signature") or "")
            self._send_json(code, out)
            return
        if path == "/creem/webhook":
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if 0 < n <= 65536 else b""
            code, out = sub_handle_event(raw, self.headers.get("creem-signature") or "")
            self._send_json(code, out)
            return
        if path == "/check/wallet" and CHECKER_ENABLED:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if 0 < n <= 2048 else b""
            with _STATS_LOCK:
                _FREE_HITS["/check/wallet"] = _FREE_HITS.get("/check/wallet", 0) + 1
            code, page = wallet_check(urllib.parse.parse_qs(raw.decode("utf-8", "replace")), self._client_ip())
            self._send(code, page.encode("utf-8"), "text/html; charset=utf-8", {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
            return
        if path == XM_FEED["path"]:  # 3.71.0: JSON body -> the same validated query as GET, same paid flow
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8")) if 0 < n <= 4096 else {}
                m = xm_mods()
                flat = m["engine"].flatten_body(body) if m else {}
            except (ValueError, UnicodeDecodeError) as exc:
                self._send_json(422, {"error": "body must be a JSON object: " + str(exc)[:120], "charged": False})
                return
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            ref = (qs.get("ref") or [""])[0]
            if ref:
                flat["ref"] = ref
            self.path = path + ("?" + urllib.parse.urlencode(flat) if flat else "")
            self._handle_paid_feed(XM_FEED)
            return
        if path.startswith("/admin/requests/") and path.endswith("/status"):
            if not _admin_token_ok(self.headers.get("X-Admin-Token", "")):
                self._send_json(401, {"error": "Unauthorized"})
                return
            rid = path[len("/admin/requests/"):-len("/status")]
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8")) if 0 < n <= 2048 else {}
            except ValueError:
                self._send_json(400, {"error": "Invalid JSON"})
                return
            status = str(body.get("status") or "")
            if status not in REQUEST_STATUSES:
                self._send_json(400, {"error": "status must be one of " + ", ".join(sorted(REQUEST_STATUSES))})
                return
            row = set_request_status(rid, status, str(body.get("note") or ""), str(body.get("question") or ""))
            if row is None:
                self._send_json(404, {"error": "Unknown request id"})
                return
            self._send_json(200, {"id": rid, "status": status})
            return
        if path == "/v1/token-track/notify":  # 3.104.0: free, the id from the paid answer is the key
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8")) if 0 < n <= 2048 else None
            except ValueError:
                body = None
            code, out = track_notify_set(body)
            self._send_json(code, out)
            return
        if path == "/alerts":
            tok = self._bearer()
            if not tok:
                self._send_json(401, {"error": "Alerts need a prepaid credit token (Authorization: Bearer adt_...); buy at /v1/credit"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8")) if 0 < n <= 2048 else None
            except ValueError:
                body = None
            spec, err = alert_validate(body)
            if err:
                self._send_json(400, {"error": err, "example": {"feed": "/v1/eu-energy", "params": {"zone": "NL"},
                                      "field": "zones.NL.now_eur_kwh", "op": "<", "value": 0.05, "cooldown_min": 180}})
                return
            code, out = alert_create(tok, spec)
            self._send_json(code, out)
            return
        if path == "/contribute":
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n <= 0 or n > 1024:
                self._send_json(400, {"error": "Body must be JSON, 1-1024 bytes"})
                return
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8"))
            except ValueError:
                self._send_json(400, {"error": "Invalid JSON"})
                return
            rec, err = validate_contribution(body)
            if err:
                self._send_json(400, {"error": err})
                return
            ip = self._client_ip()
            code, serr = store_contribution(rec, ip)
            self._send_json(code, {"error": serr} if serr else {"status": "stored", "zone": rec["zone"], "bucket": rec["bucket"]})
            return
        if path == "/requests":
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n <= 0 or n > 2048:
                self._send_json(400, {"error": "Body must be JSON, 1-2048 bytes"})
                return
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8"))
            except ValueError:
                self._send_json(400, {"error": "Invalid JSON"})
                return
            rec, err = validate_request(body)
            if err:
                self._send_json(400, {"error": err})
                return
            rid, serr = store_request(rec)
            if serr:
                self._send_json(429, {"error": serr})
                return
            self._send_json(202, {"id": rid, "status": "open",
                                  "note": "Thanks. Stored for review; it may or may not become a feed."})
            return
        conn = path[5:] if path.startswith("/mcp/") and path[5:] in CONNECTORS else None
        if path != "/mcp" and not conn:
            self._send_json(404, {"error": "Not found"})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 65536:
            self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Bad body size"}})
            return
        try:
            msg = json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            return
        _MCP_CTX.ip = self._client_ip()
        if isinstance(msg, list):
            out = [r for r in (mcp_handle(x, conn) for x in msg[:20]) if r is not None]
            if out:
                self._send_json(200, out)
            else:
                self._send(202, b"", "application/json")
            return
        r = mcp_handle(msg, conn)
        if r is None:
            self._send(202, b"", "application/json")
        else:
            self._send_json(200, r)

    def do_DELETE(self):
        path = urllib.parse.urlparse(self.path).path.rstrip("/")
        tok = self._bearer()
        if not path.startswith("/alerts/") or not tok:
            self._send_json(404, {"error": "Not found"})
            return
        ok = alert_delete(tok, path[len("/alerts/"):][:40])
        self._send_json(200 if ok else 404, {"deleted": ok})

    def do_OPTIONS(self):
        self._send(204, b"", "text/plain")

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        count_src(self.path, self.headers.get("User-Agent"))
        if path in DISCOVERY_DOCS:
            fam = client_family(self.headers.get("User-Agent"))
            with _STATS_LOCK:
                row = _DOC_READS.setdefault(path, {})
                k = fam if fam.startswith("bot:") else ("browser" if fam == "browser" else "agent_or_script")
                row[k] = row.get(k, 0) + 1

        if path == "/subscribe":
            self._send(200, subscribe_page().encode("utf-8"), "text/html; charset=utf-8", {"Cache-Control": "no-cache"})
            return
        if path == "/subscribe/thanks":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if qs.get("session_id"):
                code, page = stripe_thanks_page(qs["session_id"][0])
            else:
                code, page = sub_thanks_page((qs.get("checkout_id") or [""])[0])
            self._send(code, page.encode("utf-8"), "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            return

        if path == "/":
            self._send_json(200, {
                "name": SERVICE_NAME,
                "description": "Pay-per-request crypto market, derivatives and DeFi data for AI agents (x402, USDC on Base).",
                "payTo": PAY_TO,
                "network": NETWORK,
                "feeds": [f["path"] for f in FEEDS],
                "links": {**({"subscribe": "/subscribe"} if stripe_enabled() and STRIPE_PAYMENT_LINK.startswith("https://") else {}),
                          "catalog": "/v1/feeds", "openapi": "/openapi.json", "llms": "/llms.txt",
                          "x402_discovery": "/.well-known/x402", "mcp": "/mcp", "health": "/health",
                          "status": "/status", "preview": "/v1/<feed>/preview",
                          "stats": "/v1/stats", "source_health": "/v1/source-health"},
            })
            return

        if path == "/health":
            self._send_json(200, {
                "status": "online",
                "host": "Synology DS218play",
                "payTo": PAY_TO,
                "network": NETWORK,
                "facilitator": FACILITATOR_BASE,
                "public_base_url": PUBLIC_BASE_URL or None,
                "price_usdc_atomic": PRICE_USDC_ATOMIC,
                "feeds": len(FEEDS),
                "cached_keys": len(_CACHE),
                "payai": payai_status(),
                "energy_engine": energy_engine_status(),
                "lend_rpcs": {k: v for k, v in _LEND_PROBE.items() if not k.startswith("_")},
                "alchemy": {"enabled": bool(ALCHEMY_API_KEY), "daily_cu_budget": ALCHEMY_DAILY_CU, **{k: v for k, v in _ALCH_USE.items()}},
                "feedtape": {"days": len(feedtape_days()), "last_day": _FEEDTAPE_STATE.get("last_day"),
                             "last_error": _FEEDTAPE_STATE.get("last_error")},
                "canary": canary_stats(),
                "cross_market_engine": {"loaded": bool(_XM.get("mods")), "error": _XM.get("error"),
                                        "telemetry": bool(_XM.get("ledger"))},
                "version": VERSION,
            })
            return

        if path == "/v1/feeds":
            self._send_json(200, {
                "name": SERVICE_NAME,
                "payTo": PAY_TO,
                "network": NETWORK,
                "asset": USDC_BASE,
                "x402Version": 2,
                "tiers": {k: {"price_usdc_atomic": v, "price_usd": int(v) / 1e6} for k, v in _TIER_PRICE.items()},
                "endpoints": _feeds_with_cards(),
                "note": "All endpoints are paid via x402 (USDC on Base). Agents pay per request; "
                        "you are only charged when data is delivered.",
            })
            return

        if path == "/v1/token-track/status":  # 3.98.0: free, id from the paid answer is the key
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            code, body = track_status((qs.get("id") or [""])[0])
            self._send_json(code, body)
            return
        if path == "/v1/changed":  # 3.102.0: free, no wallet
            code, body = change_check(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query))
            if code == 200:
                k = "/v1/changed " + client_family(self.headers.get("User-Agent"))
                if k in _FREE_HITS or len(_FREE_HITS) < 200:
                    _FREE_HITS[k] = _FREE_HITS.get(k, 0) + 1
            self._send_json(code, body)
            return
        if path == "/alerts/presets":  # 3.42.0: free, no token: what each trigger would have done in 7 days
            self._send_json(200, alert_presets_doc())
            return
        if path == "/alerts" or path.startswith("/alerts/"):
            tok = self._bearer()
            if not tok:
                self._send_json(401, {"error": "Alerts need a prepaid credit token: Authorization: Bearer adt_... "
                                               "(buy at /v1/credit)", "how": "POST /alerts {preset, params, value} or "
                                      "{feed, params, field, op, value}", "presets": "/alerts/presets (free)"})
                return
            if path == "/alerts":
                self._send_json(200, alert_list(tok))
            else:
                code, body = alert_poll(tok, path[len("/alerts/"):][:40])
                self._send_json(code, body)
            return
        if path == "/ledger/verify":
            self._send_json(200, ledger_verify())
            return
        if path == "/contribute" and "node=" in (urllib.parse.urlparse(self.path).query or ""):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("node", [""])[0][:16]
            if not re.fullmatch(r"[0-9a-f]{16}", q):
                self._send_json(400, {"error": "node must be the 16-hex hash: sha256(pubkey)[:16]"})
                return
            self._send_json(200, node_status(q))
            return
        if path == "/contribute":
            self._send_json(200, {"give_to_get": "Homes with {}+ accepted readings in 24 h get {} free (up to {}/day) by "
                                  "signing requests: headers X-Node-Pub, X-Node-Ts, X-Node-Sig = Ed25519 over "
                                  "adt-node:v1:<ts>:<path?query>. Status: GET /contribute?node=<sha256(pubkey)[:16]>".format(
                                      GIVE_MIN_READINGS, ", ".join(sorted(GIVE_FEEDS)), GIVE_PER_NODE_DAY),
                                  "what": "Opt-in home readings for the beta feed /v1/home-solar. Free to send; zone level only.",
                                  "post_json": {"zone": "/".join(HOME_ZONES), "bucket": "unix time, 15-minute boundary, last hour",
                                                "readings": {"solar_w_per_kwp": "0-1100", "voltage_v": "190-260", "temp_c": "-30-45"},
                                                "pubkey": "Ed25519 public key, hex", "sig": "base64 Ed25519 signature over "
                                                "JSON {v:1, zone, bucket, readings}, sorted keys, no spaces"},
                                  "client": "Home Assistant add-on: https://github.com/wdhens/trading-bot-nas/tree/ha-addon",
                                  "licence": _HOME_META["licence"]})
            return
        if path == "/requests":
            self._send_json(200, requests_summary())
            return
        if path.startswith("/requests/"):
            one = request_one(path[len("/requests/"):])
            self._send_json(200 if one else 404, one or {"error": "Unknown request id"})
            return
        if path == "/admin/requests":
            if not _admin_token_ok(self.headers.get("X-Admin-Token", "")):
                self._send_json(401, {"error": "Unauthorized"})
                return
            self._send_json(200, {"requests": requests_admin_rows()})
            return
        if path == "/mcp":
            self._send_json(405, {"error": "Use POST with JSON-RPC (MCP Streamable HTTP)", "tools": [t["name"] for t in MCP_TOOLS]},
                            {"Allow": "POST"})
            return
        if path.startswith("/mcp/") and path[5:] in CONNECTORS:
            self._send_json(405, {"error": "Use POST with JSON-RPC (MCP Streamable HTTP)", "docs": "/connectors/" + path[5:],
                                  "tools": [t["name"] for t in CONNECTORS[path[5:]]["tools"]]}, {"Allow": "POST"})
            return
        if path.startswith("/connectors/") and path[12:] in CONNECTORS:
            if not client_family(self.headers.get("User-Agent")).startswith("bot:"):
                with _STATS_LOCK:
                    _FREE_HITS[path] = _FREE_HITS.get(path, 0) + 1
            self._send(200, connector_page(path[12:]).encode("utf-8"), "text/html; charset=utf-8",
                       {"Cache-Control": "public, max-age=3600"})
            return
        if path == "/v1/signing-key":
            self._send_json(200, signing_key_doc())
            return
        if path in ("/.well-known/agent.json", "/.well-known/agent-card.json"):
            self._send_json(200, a2a_agent_card())
            return
        if path in ("/.well-known/x402", "/.well-known/x402.json"):
            self._send_json(200, well_known_x402())
            return
        if path == "/openapi.json":
            self._send_json(200, openapi_doc())
            return
        if path == "/.well-known/x402list.txt":  # x402-list.com ownership proof (public one-time token, not a secret)
            self._send(200, (X402LIST_VERIFY + "\n").encode(), "text/plain; charset=utf-8")
            return
        if path == "/.well-known/x402-trust.txt":  # x402-trust.com provider claim: PUBLIC key line only (private key stays on the laptop)
            self._send(200, (X402_TRUST_VERIFY + "\n").encode(), "text/plain; charset=utf-8")
            return
        if path == "/.well-known/termix-x402.json":  # TermiX listing ownership proof (names a public wallet address)
            self._send_json(200, {"accounts": ["0xef5eB65C50CDc309Ba168E4f0a94B707951bA71e"]})
            return
        if path == "/check" or path.startswith("/check/"):
            if not CHECKER_ENABLED:
                self._send(404, b"Not found", "text/plain")
                return
            bot = client_family(self.headers.get("User-Agent")).startswith("bot:")
            if not bot:
                with _STATS_LOCK:
                    _FREE_HITS["/check"] = _FREE_HITS.get("/check", 0) + 1
            code, raw, ctype, hdrs = checker_route(path, urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query), self._client_ip(), bot)
            self._send(code, raw, ctype, hdrs)
            return
        if path == "/stablecoin-watch":
            if not client_family(self.headers.get("User-Agent")).startswith("bot:"):
                with _STATS_LOCK:
                    _FREE_HITS["/stablecoin-watch"] = _FREE_HITS.get("/stablecoin-watch", 0) + 1
            self._send(200, with_affiliates(STABLE_WATCH_HTML, "stablecoins", "en").encode("utf-8"), "text/html; charset=utf-8",
                       {"Cache-Control": "public, max-age=900"})
            return
        if path in ("/ev-charging-sample", "/ev-charging-sample.md"):
            if not client_family(self.headers.get("User-Agent")).startswith("bot:"):
                with _STATS_LOCK:
                    _FREE_HITS["/ev-charging-sample"] = _FREE_HITS.get("/ev-charging-sample", 0) + 1
            if path.endswith(".md"):
                self._send(200, EV_SAMPLE_MD.encode("utf-8"), "text/markdown; charset=utf-8")
            else:
                self._send(200, ev_sample_page().encode("utf-8"), "text/html; charset=utf-8",
                           {"Cache-Control": "public, max-age=3600"})
            return
        if path in ("/flex-sample", "/flex-sample.json", "/flex-sample.md"):
            if not client_family(self.headers.get("User-Agent")).startswith("bot:"):
                with _STATS_LOCK:
                    _FREE_HITS["/flex-sample"] = _FREE_HITS.get("/flex-sample", 0) + 1
            if path == "/flex-sample.json":
                self._send_json(200, dict(FLEX_SAMPLE_DATA, source="Energinet, Energi Data Service, CC BY 4.0 (aggregated: min/max/mean)",
                                          page=PUBLIC_BASE_URL + "/flex-sample"))
            elif path == "/flex-sample.md":
                self._send(200, FLEX_SAMPLE_MD.encode("utf-8"), "text/markdown; charset=utf-8")
            else:
                self._send(200, flex_sample_page().encode("utf-8"), "text/html; charset=utf-8",
                           {"Cache-Control": "public, max-age=3600"})
            return
        if path in ("/legal/terms", "/legal/privacy", "/legal/support"):
            self._send(200, legal_page(path.rsplit("/", 1)[1]).encode("utf-8"), "text/html; charset=utf-8",
                       {"Cache-Control": "public, max-age=3600"})
            return
        if path == "/stroomprijs-vandaag":
            try:
                self._send(200, with_affiliates(stroomprijs_page(), "stroomprijs", "nl").encode("utf-8"), "text/html; charset=utf-8",
                           {"Cache-Control": "public, max-age=900"})
            except Exception as exc:  # noqa: BLE001
                self._send_json(502, {"error": "prices unavailable right now: " + str(exc)[:120]})
            return
        if path in ENERGY_PAGES or path in ("/partners", "/partners/pending", "/v1/battery-report", "/v1/partner-apply"):
            if not ENERGY_LIVE:   # 3.43.0: dark until the person's go-live OK
                self._send_json(404, {"error": "Not found", "hint": "See /v1/feeds for available paid endpoints"})
                return
            if path in ENERGY_PAGES:
                name, ctype = ENERGY_PAGES[path]
                try:
                    with open(os.path.join(ENERGY_DIR, "site-draft", name), "rb") as fh:
                        body = fh.read()
                        if ctype.startswith("text/html"):
                            body = with_affiliates(body.decode("utf-8"), "energie", "nl").encode("utf-8")
                        self._send(200, body, ctype)
                except OSError:
                    self._send_json(404, {"error": "page not installed yet"})
                return
            if path == "/partners":
                self._send_json(200, partners_public(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)))
                return
            if path == "/partners/pending":
                self._send_json(200, partners_pending_public())
                return
        if path == "/discoverability":
            if not client_family(self.headers.get("User-Agent")).startswith("bot:"):
                with _STATS_LOCK:
                    _FREE_HITS[path] = _FREE_HITS.get(path, 0) + 1
            self._send_json(200, discoverability_teaser())
            return
        if path in ("/skill.md", "/SKILL.md", "/.well-known/skill.md"):
            self._send(200, skill_md().encode("utf-8"), "text/markdown; charset=utf-8")
            return
        if path == "/llms.txt":
            self._send(200, llms_txt().encode("utf-8"), "text/plain; charset=utf-8")
            return
        if path in ("/icon.png", "/favicon.ico"):
            self._send(200, _ICON_PNG, "image/png", {"Cache-Control": "public, max-age=86400"})
            return
        if path == "/robots.txt":
            self._send(200, ("User-agent: *\nAllow: /\n" + ("Sitemap: " + PUBLIC_BASE_URL + "/check/sitemap.xml\n" if CHECKER_ENABLED else "")).encode(), "text/plain")
            return
        if path == "/free/nl-energy-cost-summary":
            try:
                data, _ = _cached("nl_energy_cost_summary", 900, build_nl_energy_cost_summary)
                self._send_json(200, data, {"Cache-Control": "public, max-age=900"})
            except Exception as exc:
                self._send_json(502, {"error": str(exc)[:200]})
            return
        if path == "/v1/source-health":
            try:
                data, _ = _cached("source_health", 300, build_source_health)
                self._send_json(200, data)
            except Exception as exc:
                self._send_json(502, {"error": str(exc)[:200]})
            return
        if path == "/v1/stats":
            self._send_json(200, public_stats())
            return
        if path == "/v1/discovery-status":
            self._send_json(200, {
                "facilitator": FACILITATOR_BASE,
                "cdp_bazaar_eligible": FACILITATOR_BASE.startswith(CDP_FACILITATOR),
                "public_base_url": PUBLIC_BASE_URL or None,
                "last_bazaar_result_by_path": _DISCOVERY_STATUS,
                "note": "Populated after a paid call settles. bazaar.status: success | processing | rejected.",
            })
            return

        if path == "/v1/nl-tax/laws":   # free discovery of coverage; validated like the paid routes
            code, p = nl_tax_validate_request("laws", {k: v[0] for k, v in urllib.parse.parse_qs(
                urllib.parse.urlparse(self.path).query, keep_blank_values=True).items()})
            self._send_json(*(NlTaxCatalog(NL_TAX_DATA_DIR).laws() if code == 200 else (code, p)))
            return
        if path in ("/status", "/v1/health", "/v1/status"):
            self._send_json(200, status_doc())
            return
        if path == "/status.html":
            self._send(200, status_html(status_doc()).encode("utf-8"), "text/html; charset=utf-8")
            return
        if path.endswith("/preview") and FEEDS_BY_PATH.get(path[:-len("/preview")]):
            self._send_json(200, preview_doc(FEEDS_BY_PATH[path[:-len("/preview")]]))
            return
        feed = FEEDS_BY_PATH.get(path) or HIDDEN_FEEDS_BY_PATH.get(path)
        if feed:
            self._handle_paid_feed(feed)
            return

        self._send_json(404, {"error": "Not found", "hint": "See /v1/feeds for available paid endpoints"})

    def log_message(self, fmt, *args):
        return  # keep logs quiet on the NAS


# ─────────────────────────────────────────────────────────────
# CLI: `python3 nas_pay_server.py --check` validates every endpoint with the CDP Bazaar
# ─────────────────────────────────────────────────────────────

def run_discovery_check() -> int:
    if not PUBLIC_BASE_URL.startswith("https://"):
        print("PUBLIC_BASE_URL must be your public https:// origin (now: {!r})".format(PUBLIC_BASE_URL))
        return 1
    bad = 0
    for f in FEEDS:
        url = _resource_url(f)
        try:
            res, _ = _http_post("https://api.cdp.coinbase.com/platform/v2/x402/validate",
                                {"resource": url, "method": "GET"}, timeout=30)
        except Exception as exc:
            res = {"error": str(exc)}
        ok = res.get("valid") is True
        outcome = (res.get("simulation") or {}).get("outcome")
        bad += 0 if ok else 1
        print("{:4} {:<20} valid={} outcome={} {}".format(
            "OK" if ok else "FAIL", f["path"], res.get("valid"), outcome,
            "" if ok else json.dumps(res)[:300]))
    return 1 if bad else 0


def _startup_warnings() -> None:
    if not PUBLIC_BASE_URL.startswith("https://"):
        print("WARNING: PUBLIC_BASE_URL is not a public https:// URL — indexers cannot list you.")
    if "x402.org" in FACILITATOR_BASE:
        print("WARNING: x402.org facilitator is testnet-only; Base mainnet payments will not settle.")
    if not FACILITATOR_BASE.startswith(CDP_FACILITATOR):
        print("NOTE: not using the CDP facilitator — you will not appear in the Coinbase Bazaar / agentic.market.")


# ─────────────────────────────────────────────────────────────
# HISTORY ARCHIVE (3.5.0): time-bound Lighter/derivatives snapshots that cannot be collected later.
# Every ARCHIVE_EVERY_SEC (default 15 min) one compact JSON line per feed is appended to
# DATA_DIR/archive/YYYY-MM-DD.jsonl.gz. Uses the normal cache, the Lighter budget and the quiet windows.
# Off in the updater's test instance (PORT == PAY_TEST_PORT) so two processes never write the same file.
# ─────────────────────────────────────────────────────────────
ARCHIVE_DIR = os.path.join(DATA_DIR, "archive")
ARCHIVE_EVERY_SEC = int(os.getenv("ARCHIVE_EVERY_SEC", "900"))
ARCHIVE_FEEDS = [k.strip() for k in os.getenv(
    "ARCHIVE_FEEDS", "lighter_depth,lighter_funding,funding_arb,crowding").split(",") if k.strip()]
ARCHIVE_ON = os.getenv("PAY_ARCHIVE", "1") == "1" and str(PORT) != os.getenv("PAY_TEST_PORT", "18403")
_ARCHIVE_STATE: Dict[str, Any] = {"last_ts": None, "ok": 0, "skipped": 0, "errors": {}}


def archive_write(feed_key: str, data: Dict, ts: Optional[int] = None, root: Optional[str] = None) -> str:
    ts = int(ts if ts is not None else time.time())
    d = root or ARCHIVE_DIR
    os.makedirs(d, exist_ok=True)
    fn = os.path.join(d, time.strftime("%Y-%m-%d", time.gmtime(ts)) + ".jsonl.gz")
    line = json.dumps({"ts": ts, "feed": feed_key, "data": data}, separators=(",", ":")) + "\n"
    with gzip.open(fn, "ab") as fh:  # appends a gzip member; readers see one continuous stream
        fh.write(line.encode("utf-8"))
    return fn


def archive_summary(root: Optional[str] = None) -> Dict[str, Any]:
    d = root or ARCHIVE_DIR
    try:
        files = sorted(f for f in os.listdir(d) if f.endswith(".jsonl.gz"))
    except OSError:
        files = []
    size = 0
    for f in files:
        try:
            size += os.path.getsize(os.path.join(d, f))
        except OSError:
            pass
    return {"enabled": ARCHIVE_ON, "feeds": ARCHIVE_FEEDS, "every_sec": ARCHIVE_EVERY_SEC,
            "days": len(files), "first_day": files[0][:10] if files else None,
            "bytes": size, "last_snapshot_ts": _ARCHIVE_STATE["last_ts"],
            "snapshots_ok": _ARCHIVE_STATE["ok"], "skipped_quiet": _ARCHIVE_STATE["skipped"],
            "last_errors": dict(list(_ARCHIVE_STATE["errors"].items())[-4:]),
            "hourly_feeds": ARCHIVE_HOURLY_FEEDS, "x402_bazaar_daily": dict(_BAZAAR_STATE, **bazaar_files())}


ARCHIVE_HOURLY_FEEDS = [k.strip() for k in os.getenv("ARCHIVE_HOURLY_FEEDS", "lighter_markets,eu_warnings,ns_trains,payments").split(",") if k.strip()]


def archive_keys_for(ts: int) -> List[str]:
    """15-minute feeds every round; hourly feeds (e.g. all Lighter markets incl. stock perps) in the first round of each hour."""
    keys = list(ARCHIVE_FEEDS)
    if time.gmtime(ts).tm_min < 15:
        keys += [k for k in ARCHIVE_HOURLY_FEEDS if k not in keys]
    return keys


def archive_once() -> None:
    if lighter_quiet_now():
        _ARCHIVE_STATE["skipped"] += 1
        return
    now = int(time.time())
    for key in archive_keys_for(now):
        feed = FEEDS_BY_KEY.get(key)
        if not feed:
            continue
        try:
            data, meta = _cached(feed["key"], feed["ttl"], feed["builder"])
            if meta.get("stale"):
                raise RuntimeError("only stale data")
            archive_write(key, data, now)
            _ARCHIVE_STATE["ok"] += 1
        except Exception as e:  # noqa: BLE001 - archiving must never hurt the server
            _ARCHIVE_STATE["errors"][key] = "{} {}".format(time.strftime("%H:%M", time.gmtime()), str(e)[:120])
        time.sleep(5)  # spread Lighter calls so paying agents keep budget
    _ARCHIVE_STATE["last_ts"] = now


# FEED TAPE (3.56.0, request from thread "Steer fund allocation with our own feeds"): once a day at/after 00:05 UTC,
# the full answer of every decision feed is stored point-in-time in DATA_DIR/feedtape/YYYY-MM-DD.json.gz with its
# server version, cache age and any error. Internal calls (no payment). The bot's allocation loop reads these files on
# the NAS; /v1/as-of?source=feedtape&at= sells the same history. Never overwritten once written.
FEEDTAPE_DIR = os.path.join(DATA_DIR, "feedtape")
FEEDTAPE_KEYS = [k.strip() for k in os.getenv(
    "FEEDTAPE_KEYS", "regime,market_signal,funding_rates,crowding,funding_arb,lighter_depth,fear_greed,global_market,"
                     "stablecoins,defi_tvl,event_risk,lighter_markets").split(",") if k.strip()]
FEEDTAPE_MIN_UTC = 5  # minutes after 00:00 UTC
_FEEDTAPE_STATE: Dict[str, Any] = {"last_day": None, "last_error": None}



# ─────────────────────────────────────────────────────────────
# 3.60.0 TWO-SOURCE CANARY (Steer thread request 1, 2026-12-11): once a day, with the feed tape, the same quantity is
# read from two independent sources and the difference is stored. /health shows the 30-day match rate per check;
# a check counts as verified at >= 95% matches over >= 20 days. Checks without a licensed second source are listed
# as single_source, never as matched. Tolerances are first guesses, to calibrate on the stored differences.
# ─────────────────────────────────────────────────────────────
CANARY_PATH = os.path.join(DATA_DIR, "canary.jsonl")
CANARY_VERIFIED_RATE = 0.95
CANARY_MIN_DAYS = 20
CANARY_SINGLE_SOURCE = {"fear_greed": "alternative.me only; no second licensed source"}


def _rel_bps(a: float, b: float) -> float:
    return abs(a / b - 1) * 10000 if b else float("inf")


def _canary_prices() -> Dict[str, Dict[str, float]]:
    def lighter() -> Dict[str, Dict]:
        rows = _lighter_get("/orderBookDetails?filter=perp", timeout=10).get("order_book_details") or []
        return {r["symbol"]: {"mark_price": _f(r.get("mark_price"))} for r in rows if r.get("symbol") in ("BTC", "ETH")}
    got, _ = _parallel({"binance": _venue_binance, "hyperliquid": _venue_hyperliquid, "lighter": lighter}, workers=3)
    bn, hl = got.get("binance") or {}, got.get("hyperliquid") or {}
    lt = {k: v.get("mark_price") for k, v in (got.get("lighter") or {}).items()}
    out: Dict[str, Dict[str, float]] = {}
    for coin in ("BTC", "ETH"):
        out[coin] = {k: v for k, v in {"binance": (bn.get(coin) or {}).get("mark_price"),
                                       "hyperliquid": (hl.get(coin) or {}).get("mark_price"),
                                       "lighter": lt.get(coin)}.items() if v}
        out[coin + "_funding"] = {k: v for k, v in {"binance": (bn.get(coin) or {}).get("annualized_pct"),
                                                    "hyperliquid": (hl.get(coin) or {}).get("annualized_pct")}.items()
                                  if v is not None}
    return out


def _canary_spread(vals: Dict[str, float], tol: float, unit: str, rel: bool = True) -> Dict[str, Any]:
    if len(vals) < 2:
        return {"match": None, "reason": "fewer than 2 sources answered", "values": vals}
    xs = sorted(vals.values())
    med = xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2
    diff = max(_rel_bps(v, med) for v in xs) if rel else max(abs(v - med) for v in xs)
    return {"values": vals, "diff": round(diff, 2), "unit": unit, "tol": tol, "match": diff <= tol}


def _canary_aave_rpc() -> Dict[str, Any]:
    chain = "base"
    urls = LEND_RPCS[chain][:2]
    sym, token = aave_resolve_asset(chain, "USDC")
    data = "0x" + _SEL["getReserveData"] + _addr_arg(token)
    vals = {}
    for u in urls:
        w = _words(_rpc(u, "eth_call", [{"to": AAVE_MARKETS[chain]["pool"], "data": data}, "latest"], timeout=8)[2:])
        vals[u.split("//", 1)[1].split("/", 1)[0]] = w[2] / 1e27 * 100
    return _canary_spread(vals, 0.05, "pct points APR", rel=False)


def _canary_usdc_peg() -> Dict[str, Any]:
    px, _ = chainlink_read("ethereum", PEG_FEEDS["ethereum"]["USDC"])
    t = _http_get_json("https://api.binance.com/api/v3/ticker/price?symbol=USDCUSDT", timeout=8)
    return _canary_spread({"chainlink_usdc_usd": px, "binance_usdc_usdt": _f(t.get("price"))}, 30, "bps")


def canary_build(now: Optional[int] = None) -> Dict[str, Any]:
    now = int(now or time.time())
    checks: Dict[str, Any] = {}
    try:
        p = _canary_prices()
        checks["btc_price"] = _canary_spread(p["BTC"], 30, "bps")
        checks["eth_price"] = _canary_spread(p["ETH"], 30, "bps")
        checks["btc_funding_cross_venue"] = _canary_spread(p["BTC_funding"], 20, "pct points a year", rel=False)
    except Exception as exc:  # noqa: BLE001
        for k in ("btc_price", "eth_price", "btc_funding_cross_venue"):
            checks[k] = {"match": None, "reason": str(exc)[:160]}
    for name, fn in (("aave_usdc_base_two_rpcs", _canary_aave_rpc), ("usdc_peg_chainlink_vs_binance", _canary_usdc_peg)):
        try:
            checks[name] = fn()
        except Exception as exc:  # noqa: BLE001
            checks[name] = {"match": None, "reason": str(exc)[:160]}
    for k, why in CANARY_SINGLE_SOURCE.items():
        checks[k] = {"match": None, "single_source": True, "reason": why}
    return {"day": time.strftime("%Y-%m-%d", time.gmtime(now)), "ts": now, "checks": checks}


def canary_append(row: Dict[str, Any], path: Optional[str] = None) -> None:
    path = path or CANARY_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, separators=(",", ":")) + "\n")


def canary_stats(path: Optional[str] = None, now: Optional[int] = None, days: int = 30) -> Dict[str, Any]:
    now = int(now or time.time())
    per: Dict[str, Dict[str, int]] = {}
    try:
        with open(path or CANARY_PATH, encoding="utf-8") as fh:
            rows = [json.loads(x) for x in fh if x.strip()]
    except (OSError, ValueError):
        rows = []
    for r in rows:
        if now - int(r.get("ts", 0)) > days * 86400:
            continue
        for k, c in (r.get("checks") or {}).items():
            d = per.setdefault(k, {"days": 0, "matched": 0, "no_answer": 0})
            if c.get("match") is None:
                d["no_answer"] += 1
            else:
                d["days"] += 1
                d["matched"] += 1 if c["match"] else 0
    out = {}
    for k, d in per.items():
        rate = d["matched"] / d["days"] if d["days"] else None
        out[k] = dict(d, match_rate=round(rate, 3) if rate is not None else None,
                      verified=bool(rate is not None and d["days"] >= CANARY_MIN_DAYS and rate >= CANARY_VERIFIED_RATE),
                      **({"single_source": True} if k in CANARY_SINGLE_SOURCE else {}))
    return {"window_days": days, "rule": "verified = >= {:.0f}% matches over >= {} days".format(
        CANARY_VERIFIED_RATE * 100, CANARY_MIN_DAYS), "checks": out}


def feedtape_path(day: str, root: Optional[str] = None) -> str:
    return os.path.join(root or FEEDTAPE_DIR, day + ".json.gz")


def feedtape_build(now: Optional[int] = None) -> Dict[str, Any]:
    now = int(now or time.time())
    out: Dict[str, Any] = {"day": time.strftime("%Y-%m-%d", time.gmtime(now)), "taken_utc":
                           time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "server_version": VERSION, "feeds": {}}

    def one(key: str) -> Dict[str, Any]:
        f = FEEDS_BY_KEY[key]
        data, meta = _cached(f["key"], f["ttl"], f["builder"])
        return {"age_sec": meta.get("age_sec"), "stale": bool(meta.get("stale")), "data": data}
    fns: Dict[str, Callable[[], Any]] = {k: (lambda k=k: one(k)) for k in FEEDTAPE_KEYS if k in FEEDS_BY_KEY}
    fns["yields_park_usd"] = lambda: {"age_sec": 0, "stale": False, "data": _cached("park:usd", 600, build_park_usd)[0]}
    res, errs = _parallel(fns, workers=4)
    out["feeds"] = res
    out["errors"] = {k: str(v)[:200] for k, v in errs.items()}
    return out


def feedtape_once(now: Optional[int] = None, root: Optional[str] = None) -> Optional[str]:
    """Write today's tape once, after 00:05 UTC. Returns the path written, else None."""
    now = int(now or time.time())
    tm = time.gmtime(now)
    if tm.tm_hour * 60 + tm.tm_min < FEEDTAPE_MIN_UTC:
        return None
    day = time.strftime("%Y-%m-%d", tm)
    path = feedtape_path(day, root)
    if os.path.exists(path):
        _FEEDTAPE_STATE["last_day"] = day
        return None
    tape = feedtape_build(now)
    try:
        cy = canary_build(now)
        tape["canary"] = cy
        canary_append(cy, os.path.join(os.path.dirname(path), "..", "canary.jsonl") if root else None)
    except Exception as exc:  # noqa: BLE001
        tape["canary"] = {"error": str(exc)[:200]}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with gzip.open(tmp, "wt", encoding="utf-8") as fh:
        json.dump(tape, fh, separators=(",", ":"))
    os.replace(tmp, path)
    _FEEDTAPE_STATE.update({"last_day": day, "last_error": None, "feeds": len(tape["feeds"]),
                            "errors": len(tape["errors"])})
    return path


def feedtape_days(root: Optional[str] = None) -> List[str]:
    try:
        return sorted(f[:10] for f in os.listdir(root or FEEDTAPE_DIR) if f.endswith(".json.gz"))
    except OSError:
        return []


# ─────────────────────────────────────────────────────────────
# 3.70.0 RELIABILITY AND TRUST (buyer audit 2026-12-11): per-feed health (ok / stale / fail per day, kept 30 days in
# DATA_DIR/feed-health.json), a `meta` block on every answer (as_of_utc, staleness, billable, sources,
# missing_sources), free /v1/<feed>/preview (last stored real answer from the feed tape, else the example, with every
# field's type and unit), and a free /status page (watchdog uptime from pay_state.json, incidents the watchdog logged
# in incidents.jsonl, per-feed freshness). Nothing here can block or slow a paid answer.
# ─────────────────────────────────────────────────────────────
FEED_HEALTH_PATH = os.path.join(DATA_DIR, "feed-health.json")
FEED_HEALTH_DAYS = 30
_FEED_HEALTH: Dict[str, Dict[str, Any]] = {}
_FEED_HEALTH_LOCK = threading.Lock()
_HERE = os.path.dirname(os.path.abspath(__file__))
WATCHDOG_STATE = os.getenv("PAY_STATE_PATH", os.path.join(_HERE, "pay_state.json"))
INCIDENTS_PATH = os.getenv("PAY_INCIDENTS_PATH", os.path.join(_HERE, "incidents.jsonl"))
STARTED_AT = int(time.time())


def feed_health_note(key: str, outcome: str, err: str = "", now: Optional[float] = None) -> None:
    try:
        now = now or time.time()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        with _FEED_HEALTH_LOCK:
            row = _FEED_HEALTH.setdefault(key, {"days": {}})
            d = row["days"].setdefault(day, {"ok": 0, "stale": 0, "fail": 0})
            d[outcome] = d.get(outcome, 0) + 1
            row["last_" + outcome] = int(now)
            if err:
                row["last_error"] = err[:160]
            for k in sorted(row["days"])[:-FEED_HEALTH_DAYS]:
                del row["days"][k]
    except Exception:  # noqa: BLE001 - health notes must never hurt an answer
        pass


def feed_health_load(path: Optional[str] = None) -> None:
    try:
        with open(path or FEED_HEALTH_PATH) as fh:
            got = json.load(fh)
        with _FEED_HEALTH_LOCK:
            for k, v in got.items():
                _FEED_HEALTH.setdefault(k, v)
    except (OSError, ValueError):
        pass


def feed_health_save(path: Optional[str] = None) -> None:
    path = path or FEED_HEALTH_PATH
    with _FEED_HEALTH_LOCK:
        raw = json.dumps(_FEED_HEALTH, separators=(",", ":"))
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(raw)
    os.replace(tmp, path)


def feed_health_row(key: str, ttl: int, now: Optional[float] = None) -> Dict[str, Any]:
    now = now or time.time()
    with _FEED_HEALTH_LOCK:
        row = json.loads(json.dumps(_FEED_HEALTH.get(key) or {"days": {}}))
    cut = time.strftime("%Y-%m-%d", time.gmtime(now - 6 * 86400))
    tot = {"ok": 0, "stale": 0, "fail": 0}
    for day, d in row["days"].items():
        if day >= cut:
            for k in tot:
                tot[k] += int(d.get(k, 0))
    n = sum(tot.values())
    last_ok = row.get("last_ok")
    age = int(now - last_ok) if last_ok else None
    if n == 0:
        state = "no_calls_yet"
    elif age is not None and age <= max(ttl, 60) + MAX_STALE_SEC and \
            (row.get("last_fail") or 0) <= (last_ok or 0):
        state = "ok"
    elif last_ok and (row.get("last_fail") or 0) > last_ok:
        state = "failing"
    else:
        state = "idle"
    return {"state": state, "last_ok_utc": _utc(last_ok), "last_ok_age_sec": age,
            "builds_7d": n, "success_rate_7d": round(tot["ok"] / n, 4) if n else None,
            "stale_7d": tot["stale"], "failed_7d": tot["fail"],
            "last_failure_utc": _utc(row.get("last_fail")), "last_error": row.get("last_error") if
            (row.get("last_fail") or 0) > (last_ok or 0) else None}


def _utc(ts: Optional[float]) -> Optional[str]:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if ts else None


_MISSING_KEYS = ("venue_errors", "dropped", "errors", "missing_sources")
_SOURCE_KEYS = ("venues", "sources", "source")


# 3.83.0: next-best routes in paid answers (cross-sell hint; metric = distinct routes per wallet in tools/buyers.py)
RELATED_ROUTES: Dict[str, List[Any]] = {
    "/v1/regime": [("/v1/funding-arb", "cross-venue funding spread behind the label"), ("/v1/liquidations", "forced-liquidation totals")],
    "/v1/signal": [("/v1/regime", "decision label with evidence"), ("/v1/funding", "perp funding by coin")],
    "/v1/funding": [("/v1/crowding", "leverage crowding"), ("/v1/funding-arb", "cross-venue funding spread")],
    "/v1/crowding": [("/v1/liquidations", "forced-liquidation totals"), ("/v1/regime", "decision label with evidence")],
    "/v1/liquidations": [("/v1/crowding", "leverage crowding"), ("/v1/regime", "decision label with evidence")],
    "/v1/defi": [("/v1/yields", "where yield sits"), ("/v1/stablecoins", "stablecoin supply and depegs")],
    "/v1/yields": [("/v1/stablecoins", "stablecoin supply and depegs"), ("/v1/defi", "TVL trend by chain")],
    "/v1/stablecoins": [("/v1/defi", "TVL trend by chain"), ("/v1/regime", "decision label with evidence")],
    "/v1/eu-energy": [("/v1/opportunity/cross-market", "mining or GPU break-even at this power price"), ("/v1/nl-energy-cost", "cheapest hours for a load")],
    "/v1/nl-energy": [("/v1/nl-energy-cost", "cheapest hours for a load"), ("/v1/opportunity/cross-market", "mining or GPU break-even at this power price")],
    "/v1/opportunity/cross-market": [("/v1/eu-energy", "day-ahead power prices by zone"), ("/v1/regime", "crypto market regime")],
    "/v1/event-risk": [("/v1/regime", "decision label with evidence")],
}


def related_routes(path: str) -> List[Dict[str, str]]:
    return [{"path": p, "why": w} for p, w in RELATED_ROUTES.get(path, [])]


def answer_meta(feed: Dict, data: Any, meta: Dict, billable: bool, now: Optional[float] = None) -> Dict[str, Any]:
    """Uniform provenance and freshness block. Sources come from the provenance list or the answer's own
    venues/sources; missing_sources from the answer's venue_errors/dropped/errors. Never invents a source."""
    now = now or time.time()
    age = int(meta.get("age_sec") or 0)
    ttl = int(feed.get("ttl") or 60)
    out: Dict[str, Any] = {"endpoint": feed["path"], "as_of_utc": _utc(now - age), "generated_utc": _utc(now),
                           "staleness_seconds": age, "fresh_within_seconds": ttl,
                           "max_staleness_seconds": ttl + MAX_STALE_SEC, "stale": bool(meta.get("stale")),
                           "billable": bool(billable)}
    sources: List[Any] = []
    missing: List[Any] = []
    d = data if isinstance(data, dict) else {}
    pb = d.get("provenance") if isinstance(d.get("provenance"), dict) else None
    if pb and pb.get("sources"):
        sources = list(pb["sources"])
    for k in _SOURCE_KEYS:
        v = d.get(k)
        if isinstance(v, dict) and v:
            sources = [dict({"name": n}, **(x if isinstance(x, dict) else {"value": x})) for n, x in list(v.items())[:12]]
            break
        if isinstance(v, list) and v and not sources:
            sources = v[:12]
            break
        if isinstance(v, str) and v and not sources:
            sources = [v]
            break
    for k in _MISSING_KEYS:
        v = d.get(k)
        if isinstance(v, dict) and v:
            missing += [{"name": n, "reason": str(r)[:120]} for n, r in list(v.items())[:12]]
        elif isinstance(v, list) and v:
            missing += [x if isinstance(x, (dict, str)) else str(x) for x in v[:12]]
    out["sources"] = sources
    out["missing_sources"] = missing
    if billable and feed.get("path") in RELATED_ROUTES:
        out["related"] = related_routes(feed["path"])
    return out


_UNIT_SUFFIX = [("_usd", "USD"), ("_eur_mwh", "EUR per MWh"), ("_eur_kwh", "EUR per kWh"), ("_eur", "EUR"),
                ("_bps", "basis points"), ("_pct", "percent"), ("_percent", "percent"), ("_apy", "percent per year"),
                ("_apr", "percent per year"), ("apy", "percent per year"), ("apr", "percent per year"),
                ("_sec", "seconds"), ("_seconds", "seconds"), ("_ms", "milliseconds"), ("_hours", "hours"),
                ("_days", "days"), ("_ts", "unix seconds UTC"), ("_utc", "ISO 8601 UTC"), ("_gwei", "gwei"),
                ("_kwh", "kWh"), ("_mw", "MW"), ("_kw", "kW"), ("_eth", "ETH"), ("_btc", "BTC"), ("_x", "multiple"),
                ("_ratio", "ratio"), ("_share", "fraction 0-1"), ("confidence", "fraction 0-1"), ("_score", "score"),
                ("timestamp", "unix seconds UTC")]


def field_unit(name: str) -> Optional[str]:
    n = name.lower()
    for suf, unit in _UNIT_SUFFIX:
        if n.endswith(suf):
            return unit
    return None


def infer_fields(obj: Any, prefix: str = "", out: Optional[List[Dict[str, Any]]] = None,
                 limit: int = 200) -> List[Dict[str, Any]]:
    """Flat list of field paths with JSON type and the unit implied by the field name (suffix convention).
    Lists are described by their first element ([] in the path). Dict keys that are data (coins, chains) are kept."""
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = "{}.{}".format(prefix, k) if prefix else str(k)
            t = _jtype(v)
            row: Dict[str, Any] = {"path": p, "type": t}
            u = field_unit(str(k))
            if u and t in ("number", "integer", "string"):
                row["unit"] = u
            out.append(row)
            if len(out) >= limit:
                break
            if isinstance(v, (dict, list)):
                infer_fields(v, p, out, limit)
    elif isinstance(obj, list) and obj:
        infer_fields(obj[0], prefix + "[]", out, limit) if isinstance(obj[0], (dict, list)) else None
    return out


def _jtype(v: Any) -> str:
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "null"


def _tape_sample(key: str, root: Optional[str] = None) -> Optional[Tuple[str, Dict[str, Any]]]:
    for day in reversed(feedtape_days(root)[-3:]):
        try:
            with gzip.open(feedtape_path(day, root), "rt", encoding="utf-8") as fh:
                tape = json.load(fh)
        except (OSError, ValueError):
            continue
        row = (tape.get("feeds") or {}).get(key)
        if isinstance(row, dict) and row.get("data") is not None:
            return tape.get("taken_utc") or day, row
    return None


def preview_doc(feed: Dict, root: Optional[str] = None) -> Dict[str, Any]:
    hit = None if feed.get("qbuilder") and not feed.get("builder") else _tape_sample(feed["key"], root)
    if hit:
        taken, row = hit
        data, kind = row["data"], "real answer stored at {} (feed tape, delayed)".format(taken)
    else:
        data, kind = feed.get("example"), "documented example (no stored real answer for this feed yet)"
    return {"preview": True, "endpoint": feed["path"], "price_usd": int(feed["price"]) / 1e6,
            "sample_kind": kind, "data": data, "fields": infer_fields(data) if data is not None else [],
            "units_note": "Units come from the field-name suffix (_usd, _pct, _bps, _ts, _sec, apy...). Fields "
                          "without a unit are labels, counts or plain numbers.",
            "params": feed.get("params") or None, "refresh_after_sec": int(feed.get("ttl") or 60),
            "paid_answer_adds": ["meta (as_of_utc, staleness_seconds, stale, billable, sources, missing_sources)",
                                 "cache", "receipt", "schema_version"],
            "charging": CHARGING_POLICY, "status": PUBLIC_BASE_URL + "/status"}


def _read_json(path: str) -> Dict[str, Any]:
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def incidents_recent(days: int = 30, path: Optional[str] = None, now: Optional[float] = None) -> List[Dict[str, Any]]:
    now = now or time.time()
    out: List[Dict[str, Any]] = []
    try:
        with open(path or INCIDENTS_PATH) as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("ts", 0) >= now - days * 86400:
                    out.append(r)
    except OSError:
        pass
    return out[-50:]


def watchdog_uptime(st: Dict[str, Any], days: int, now: Optional[float] = None, tick_min: int = 5) -> Optional[float]:
    """Share of watchdog ticks (every tick_min minutes) in the last `days` days where /health answered. Ticks the NAS
    missed (NAS off) count as down."""
    now = now or time.time()
    per_day = st.get("uptime") or {}
    if not per_day or not st.get("uptime_since"):
        return None
    try:
        since = calendar.timegm(time.strptime(st["uptime_since"][:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None
    start = max(since, now - days * 86400)
    first_day = time.strftime("%Y-%m-%d", time.gmtime(start))
    ok = sum(v for k, v in per_day.items() if k >= first_day)
    # whole first day counted in `ok`, so expected starts at that day's midnight (or uptime_since, if later)
    start_exp = max(since, calendar.timegm(time.strptime(first_day, "%Y-%m-%d")))
    expected = max(1, int((now - start_exp) // (tick_min * 60)) + 1)
    return min(100.0, round(100.0 * ok / expected, 2))


_UPTIME_LINE_CACHE: Dict[str, Any] = {"t": 0.0, "v": ""}


def uptime_line() -> str:
    """One honest sentence with the live watchdog uptime (cached 5 min), for llms.txt, OpenAPI and the 402 body.
    Never hardcoded; empty if there is no watchdog data yet."""
    now = time.time()
    if now - _UPTIME_LINE_CACHE["t"] < 300:
        return _UPTIME_LINE_CACHE["v"]
    v = ""
    try:
        st = _read_json(WATCHDOG_STATE)
        tick = int(os.getenv("PAY_TICK_MIN", "5"))
        u30 = watchdog_uptime(st, 30, now, tick)
        if u30 is not None:
            kinds: Dict[str, int] = {}
            for i in incidents_recent(30, now=now):
                kinds[str(i.get("kind"))] = kinds.get(str(i.get("kind")), 0) + 1
            v = ("Uptime last 30 days: {}% (7 days: {}%), measured by this server's own {}-minute watchdog since {}; "
                 "incidents logged: {}. Live figures and every incident: {}/status".format(
                     u30, watchdog_uptime(st, 7, now, tick), tick, (st.get("uptime_since") or "")[:10],
                     ", ".join("{} {}".format(n, k) for k, n in sorted(kinds.items())) or "none", PUBLIC_BASE_URL))
    except Exception:  # noqa: BLE001 - marketing text must never break a route
        v = ""
    _UPTIME_LINE_CACHE.update(t=now, v=v)
    return v


def status_doc(now: Optional[float] = None) -> Dict[str, Any]:
    now = now or time.time()
    st = _read_json(WATCHDOG_STATE)
    feeds = {}
    for f in FEEDS:
        if f["key"] in NO_TOKEN_KEYS:
            continue
        feeds[f["path"]] = feed_health_row(f["key"], int(f.get("ttl") or 60), now)
    states: Dict[str, int] = {}
    for r in feeds.values():
        states[r["state"]] = states.get(r["state"], 0) + 1
    tick = int(os.getenv("PAY_TICK_MIN", "5"))
    return {"service": SERVICE_NAME, "version": VERSION, "status": "online", "now_utc": _utc(now),
            "process_started_utc": _utc(STARTED_AT), "process_uptime_sec": int(now - STARTED_AT),
            "uptime_pct": {"7d": watchdog_uptime(st, 7, now, tick), "30d": watchdog_uptime(st, 30, now, tick),
                           "method": "share of {}-minute watchdog checks on the NAS that got a /health answer; "
                                     "missed checks (NAS off) count as down".format(tick),
                           "since_utc": st.get("uptime_since")},
            "incidents_30d": incidents_recent(30, now=now),
            "maintenance": "New versions install once a day around 11:00 UTC after a test on a spare port; the "
                           "switch-over takes a few seconds and is listed as an incident of kind 'update'.",
            "feeds_by_state": states, "feeds": feeds,
            "charging": CHARGING_POLICY,
            "note": "Feed state comes from this server's own builds (paid calls, trials and the 15-minute archiver). "
                    "no_calls_yet = no build in 7 days; idle = last good answer older than its refresh window."}


def status_html(doc: Dict[str, Any]) -> str:
    rows = "".join("<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
        html_escape(p), html_escape(r["state"]), r["success_rate_7d"] if r["success_rate_7d"] is not None else "-",
        r["last_ok_utc"] or "-", r["failed_7d"]) for p, r in sorted(doc["feeds"].items()))
    inc = "".join("<li>{} {} {}</li>".format(html_escape(_utc(i.get("ts")) or ""), html_escape(str(i.get("kind"))),
                                             html_escape(str(i.get("detail", ""))[:160])) for i in
                  reversed(doc["incidents_30d"])) or "<li>none logged</li>"
    up = doc["uptime_pct"]
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>{n} status</title>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<style>body{{font-family:system-ui,sans-serif;max-width:900px;margin:2em auto;padding:0 1em}}"
            "table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ddd;padding:4px;"
            "text-align:left;font-size:14px}}</style></head><body><h1>{n} status</h1>"
            "<p>Version {v}. Uptime 7 days: {u7}%, 30 days: {u30}% ({m}). JSON: <a href='/status'>/status</a>.</p>"
            "<h2>Incidents (30 days)</h2><ul>{inc}</ul><h2>Feeds</h2><table><tr><th>Feed</th><th>State</th>"
            "<th>Success 7d</th><th>Last good answer</th><th>Failed 7d</th></tr>{rows}</table>"
            "<p>{c}</p></body></html>").format(
        n=html_escape(doc["service"]), v=html_escape(doc["version"]), u7=up["7d"] if up["7d"] is not None else "-",
        u30=up["30d"] if up["30d"] is not None else "-", m=html_escape(up["method"]), inc=inc, rows=rows,
        c=html_escape(doc["charging"]))


# x402 ECOSYSTEM HISTORY (3.9.0): once a day, a compact copy of Coinbase's public x402 Bazaar catalogue
# (every listed paid resource with price, network, 30-day calls and unique payers). Nobody keeps this history.
# Streams page by page to a gzip file, so memory stays small on the NAS. Off in the test instance.
BAZAAR_DISCOVERY = os.getenv("BAZAAR_DISCOVERY_URL", "https://api.cdp.coinbase.com/platform/v2/x402/discovery/resources")
BAZAAR_HOUR_UTC = int(os.getenv("BAZAAR_ARCHIVE_HOUR_UTC", "3"))
BAZAAR_DIR = os.path.join(ARCHIVE_DIR, "x402-bazaar")
_BAZAAR_STATE: Dict[str, Any] = {"last_day": None, "resources": None, "own": None, "error": None, "seconds": None}


def bazaar_row(x: Dict) -> List[Any]:
    q = x.get("quality") or {}
    acc = (x.get("accepts") or [{}])[0] or {}
    return [x.get("resource"), acc.get("amount"), acc.get("asset"), acc.get("network"), acc.get("payTo"),
            q.get("l30DaysTotalCalls"), q.get("l30DaysUniquePayers"), q.get("lastCalledAt"), x.get("lastUpdated"),
            (x.get("description") or "")[:160]]


BAZAAR_COLUMNS = ["resource", "amount_atomic", "asset", "network", "pay_to", "calls_30d", "unique_payers_30d",
                  "last_called_at", "last_updated", "description"]


def bazaar_snapshot(fetch=None, out_dir: Optional[str] = None, page: int = 250, pause: float = 1.0,
                    max_pages: int = 1000) -> Dict[str, Any]:
    fetch = fetch or (lambda url: _http_get_json(url, timeout=60))
    d = out_dir or BAZAAR_DIR
    os.makedirs(d, exist_ok=True)
    day = time.strftime("%Y-%m-%d", time.gmtime())
    tmp = os.path.join(d, day + ".jsonl.gz.part")
    n = own = 0
    t0 = time.time()
    host = urllib.parse.urlparse(PUBLIC_BASE_URL).netloc if PUBLIC_BASE_URL else None
    with gzip.open(tmp, "wt", encoding="utf-8") as fh:
        fh.write(json.dumps({"columns": BAZAAR_COLUMNS, "source": BAZAAR_DISCOVERY, "day": day}) + "\n")
        for i in range(max_pages):
            res = fetch("{}?limit={}&offset={}".format(BAZAAR_DISCOVERY, page, i * page)) or {}
            items = res.get("items") or []
            for x in items:
                r = bazaar_row(x)
                fh.write(json.dumps(r, separators=(",", ":")) + "\n")
                n += 1
                if host and r[0] and host in r[0]:
                    own += 1
            total = (res.get("pagination") or {}).get("total")
            if not items or (total is not None and (i + 1) * page >= total):
                break
            if pause:
                time.sleep(pause)
    os.replace(tmp, os.path.join(d, day + ".jsonl.gz"))
    return {"day": day, "resources": n, "own": own, "seconds": int(time.time() - t0)}


def bazaar_files(d: Optional[str] = None) -> Dict[str, Any]:
    """Saved snapshot days on disk (the in-memory state resets on every restart)."""
    d = d or BAZAAR_DIR
    try:
        days = sorted(f[:10] for f in os.listdir(d) if f.endswith(".jsonl.gz"))
    except OSError:
        days = []
    return {"days_saved": len(days), "latest_saved_day": days[-1] if days else None}


def _bazaar_due(ts: int) -> bool:
    t = time.gmtime(ts)
    return t.tm_hour == BAZAAR_HOUR_UTC and _BAZAAR_STATE["last_day"] != time.strftime("%Y-%m-%d", t)


def _maybe_bazaar() -> None:
    now = int(time.time())
    if not _bazaar_due(now):
        return
    _BAZAAR_STATE["last_day"] = time.strftime("%Y-%m-%d", time.gmtime(now))
    try:
        r = bazaar_snapshot()
        _BAZAAR_STATE.update(resources=r["resources"], own=r["own"], seconds=r["seconds"], error=None)
    except Exception as exc:  # noqa: BLE001
        _BAZAAR_STATE["error"] = str(exc)[:160]


def _archive_loop() -> None:
    time.sleep(60)
    while True:
        try:
            archive_once()
        except Exception:  # noqa: BLE001
            pass
        try:
            _maybe_bazaar()
        except Exception:  # noqa: BLE001
            pass
        try:
            alert_watch_once()
        except Exception:  # noqa: BLE001
            pass
        try:
            view_days_save()
        except Exception:  # noqa: BLE001
            pass
        try:
            change_watch_once()
        except Exception:  # noqa: BLE001
            pass
        try:
            track_run_once()
        except Exception:  # noqa: BLE001
            pass
        try:
            _maybe_lend_probe()
        except Exception:  # noqa: BLE001
            pass
        try:
            vault_snapshot_once()
        except Exception:  # noqa: BLE001
            pass
        try:
            lend_rate_snapshot_once()
        except Exception:  # noqa: BLE001
            pass
        try:
            pool_track_once()
        except Exception:  # noqa: BLE001
            pass
        try:
            funding_history_once()
        except Exception:  # noqa: BLE001
            pass
        try:
            stable_supply_snapshot_once()
        except Exception:  # noqa: BLE001
            pass
        try:
            _cached("eth_staking", 6 * 3600 - 300, build_eth_staking)  # keeps exchange-rate snapshots every 6 h
        except Exception:  # noqa: BLE001
            pass
        try:
            feedtape_once()
        except Exception as e:  # noqa: BLE001
            _FEEDTAPE_STATE["last_error"] = str(e)[:200]
        try:
            feed_health_save()
        except Exception:  # noqa: BLE001
            pass
        try:
            xm_collect_once()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(max(60, ARCHIVE_EVERY_SEC - (int(time.time()) % ARCHIVE_EVERY_SEC)))


def start_archiver() -> None:
    if ARCHIVE_ON:
        threading.Thread(target=_archive_loop, name="archiver", daemon=True).start()
        threading.Thread(target=_track_alert_loop, name="track-alerts", daemon=True).start()


if __name__ == "__main__":
    if "--check" in sys.argv:
        sys.exit(run_discovery_check())
    _startup_warnings()
    server = BoundedThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    feed_health_load()
    view_days_load()
    start_archiver()
    start_liq_collector()
    load_home_readings()
    start_eu_refresher()
    print("{} {} listening on 0.0.0.0:{} -> {}".format(SERVICE_NAME, VERSION, PORT, PAY_TO))
    print("Facilitator: {}   Public URL: {}".format(FACILITATOR_BASE, PUBLIC_BASE_URL or "(unset)"))
    print("Feeds: " + "  ".join(f["path"] for f in FEEDS))
    server.serve_forever()
