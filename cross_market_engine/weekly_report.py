"""Weekly markdown summary of the cross-market ledger. Read-only: it changes no price, formula or endpoint.
Usage: python3 weekly_report.py /path/to/cross_market_telemetry.db"""
import calendar
import sqlite3
import sys
import time

GATE_WALLETS, GATE_REPEAT, REPEAT_WINDOW_DAYS = 10, 5, 30


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _pct(a, b):
    return "n/a" if not b else "{:.1f}%".format(100.0 * a / b)


def report(db_path, now_ts):
    c = sqlite3.connect(db_path)
    w7, w90 = _iso(now_ts - 7 * 86400), _iso(now_ts - 90 * 86400)
    ext = "is_owner_or_canary = 0"
    counts = dict(c.execute("SELECT event_type, COUNT(*) FROM events WHERE timestamp_utc >= ? AND " + ext +
                            " GROUP BY event_type", (w7,)).fetchall())
    rev = c.execute("SELECT COALESCE(SUM(amount_usdc),0) FROM events WHERE event_type='settlement' AND settled=1 AND "
                    "timestamp_utc >= ? AND " + ext, (w7,)).fetchone()[0]
    stale = c.execute("SELECT COUNT(*) FROM events WHERE quality_status='stale' AND timestamp_utc >= ? AND " + ext,
                      (w7,)).fetchone()[0]
    lines = ["# Cross-market opportunity engine: weekly report ({})".format(_iso(now_ts)[:10]), "",
             "## Last 7 days (owner and canary calls excluded)", ""]
    for e in ("request", "challenge", "settlement", "delivery", "error"):
        lines.append("- {}: {}".format(e, counts.get(e, 0)))
    lines += ["- challenge to settlement: {}".format(_pct(counts.get("settlement", 0), counts.get("challenge", 0))),
              "- revenue: ${:.3f} USDC".format(rev),
              "- error rate: {}".format(_pct(counts.get("error", 0), counts.get("request", 0))),
              "- stale rate: {}".format(_pct(stale, counts.get("delivery", 0))), "", "## By mode (7 days)", ""]
    for mode, n, r in c.execute("SELECT mode, COUNT(*), COALESCE(SUM(amount_usdc),0) FROM events WHERE "
                                "event_type='settlement' AND settled=1 AND timestamp_utc >= ? AND " + ext +
                                " GROUP BY mode ORDER BY mode", (w7,)):
        lines.append("- {}: {} paid, ${:.3f}".format(mode, n, r))
    rows = c.execute("SELECT wallet_hmac, timestamp_utc FROM events WHERE event_type='settlement' AND settled=1 AND "
                     "wallet_hmac IS NOT NULL AND timestamp_utc >= ? AND " + ext + " ORDER BY timestamp_utc",
                     (w90,)).fetchall()
    first = {}
    repeat = set()
    for w, ts in rows:
        t = calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))
        if w in first:
            if t - first[w][-1] <= REPEAT_WINDOW_DAYS * 86400:
                repeat.add(w)
            first[w].append(t)
        else:
            first[w] = [t]
    ok = len(first) >= GATE_WALLETS and len(repeat) >= GATE_REPEAT
    lines += ["", "## 90-day validation gate", "",
              "- paying wallets: {} (target {})".format(len(first), GATE_WALLETS),
              "- repeat within {} days: {} (target {})".format(REPEAT_WINDOW_DAYS, len(repeat), GATE_REPEAT),
              "- result: {}".format("PASS" if ok else "NOT YET"), "", "## Discovery hints (90 days)", ""]
    for hint, n in c.execute("SELECT discovery_source_hint, COUNT(*) FROM events WHERE event_type='settlement' AND "
                             "settled=1 AND timestamp_utc >= ? AND " + ext + " GROUP BY 1 ORDER BY 2 DESC", (w90,)):
        lines.append("- {}: {}".format(hint, n))
    lines += ["", "This report changes nothing: prices, formulas and endpoints stay as they are."]
    c.close()
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    print(report(sys.argv[1], time.time()))
