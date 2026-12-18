"""Spend guard for the restricted agent wallet (USDC on Base). Stdlib only.

The wallet holds only a small budget. Every spend must pass check_spend() first and be
recorded with record_spend() afterwards. Limits live in limits.json; every change is
appended to limits_log.jsonl with its reason. Nothing here moves funds or holds keys.
Rules: balance never goes negative, caps cannot exceed what the person funded,
only allowlisted payees, auto-pause on anomaly. Topping up is a fund move for the person.
"""
import json, os, time
from datetime import datetime, timezone

DIR = os.environ.get("WALLET_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "state"))
LIMITS = os.path.join(DIR, "limits.json")
LIMITS_LOG = os.path.join(DIR, "limits_log.jsonl")
SPEND_LOG = os.path.join(DIR, "spend_log.jsonl")
DEFAULTS = {"daily_usd": 2.0, "monthly_usd": 20.0, "funded_usd": 20.0, "max_single_usd": 1.0,
            "max_spends_per_hour": 10, "allow": [], "paused": False, "pause_reason": ""}


def _now(now=None):
    return now if now is not None else time.time()


def _ts(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _append(path, obj):
    os.makedirs(DIR, exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(obj, sort_keys=True) + "\n")


def load_limits():
    lim = dict(DEFAULTS)
    if os.path.exists(LIMITS):
        with open(LIMITS) as f:
            lim.update(json.load(f))
    lim["allow"] = [a.lower() for a in lim["allow"]]
    return lim


def _save(lim):
    os.makedirs(DIR, exist_ok=True)
    tmp = LIMITS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(lim, f, indent=1, sort_keys=True)
    os.replace(tmp, LIMITS)


def spends(since=0.0):
    if not os.path.exists(SPEND_LOG):
        return []
    with open(SPEND_LOG) as f:
        out = [json.loads(l) for l in f if l.strip()]
    return [s for s in out if s["t"] >= since]


def _month_start(t):
    d = datetime.fromtimestamp(t, timezone.utc)
    return datetime(d.year, d.month, 1, tzinfo=timezone.utc).timestamp()


def totals(now=None):
    n = _now(now)
    month_start = _month_start(n)
    rows = spends(min(n - 86400, month_start))  # one read of the log
    day = sum(s["usd"] for s in rows if s["t"] >= n - 86400)
    month = sum(s["usd"] for s in rows if s["t"] >= month_start)
    hour = sum(1 for s in rows if s["t"] >= n - 3600)
    return day, month, hour


def set_limits(reason, now=None, **changes):
    """Change limits (daily_usd, monthly_usd, funded_usd, max_single_usd, ...). Reason is mandatory.
    funded_usd is what the person actually sent: raise it only after a confirmed top-up."""
    if not reason or len(reason.strip()) < 10:
        raise ValueError("a reason (10+ chars) is required for every limit change")
    lim = load_limits()
    before = dict(lim)
    lim.update(changes)
    if "allow" in changes:
        lim["allow"] = [a.lower() for a in changes["allow"]]
    if not (0 < lim["daily_usd"] <= lim["monthly_usd"] <= lim["funded_usd"]):
        raise ValueError("need 0 < daily <= monthly <= funded (cap can never exceed funded money)")
    if lim["max_single_usd"] > lim["daily_usd"]:
        raise ValueError("max_single_usd cannot exceed daily_usd")
    _save(lim)
    _append(LIMITS_LOG, {"t": _ts(_now(now)), "reason": reason, "before": before, "after": lim})
    return lim


def pause(reason, now=None):
    lim = load_limits()
    lim["paused"], lim["pause_reason"] = True, reason
    _save(lim)
    _append(LIMITS_LOG, {"t": _ts(_now(now)), "reason": "PAUSE: " + reason})


def resume(reason, now=None):
    lim = load_limits()
    lim["paused"], lim["pause_reason"] = False, ""
    _save(lim)
    _append(LIMITS_LOG, {"t": _ts(_now(now)), "reason": "RESUME: " + reason})


def check_spend(to, usd, balance_usd, now=None):
    """Return (ok, reason). balance_usd is the live on-chain USDC balance, passed by the caller."""
    n = _now(now)
    lim = load_limits()
    if lim["paused"]:
        return False, "paused: " + lim["pause_reason"]
    if not (usd > 0):
        return False, "amount must be > 0"
    if to.lower() not in lim["allow"]:
        return False, "payee not on allowlist"
    if usd > balance_usd:
        return False, "would overdraw balance"
    if usd > lim["max_single_usd"]:
        pause("single spend %.4f above max_single %.4f" % (usd, lim["max_single_usd"]), n)
        return False, "anomaly: single spend too large, wallet paused"
    day, month, hour = totals(n)
    if hour >= lim["max_spends_per_hour"]:
        pause("more than %d spends in an hour" % lim["max_spends_per_hour"], n)
        return False, "anomaly: spend rate, wallet paused"
    if day + usd > lim["daily_usd"]:
        return False, "daily cap"
    if month + usd > lim["monthly_usd"]:
        return False, "monthly cap"
    return True, "ok"


def record_spend(to, usd, purpose, tx, now=None):
    _append(SPEND_LOG, {"t": _now(now), "to": to.lower(), "usd": usd, "purpose": purpose, "tx": tx})
