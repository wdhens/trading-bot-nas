#!/usr/bin/env python3
"""Shadow run of a home energy optimiser: READ-ONLY. Never writes to any device.

Once an hour (called by pay_tick, pinned by sha256) it does HTTP GET on:
  * HomeWizard P1   http://<p1>/api/v1/data           (host from HOME_P1_HOST or home-sender's state.json)
  * Zendure battery http://<zendure>/properties/report (host from ZENDURE_HOST, else a one-time LAN probe)
  * Quatt CIC       http://<quatt>/beta/feed/data.json (QUATT_HOST, default 192.168.0.77:8080)
  * NL day-ahead prices (Energy-Charts, CC BY 4.0, the same source /v1/nl-energy serves)
and appends ONE small CSV row to home-sender/shadow.csv with what an optimiser WOULD do now
(charge / discharge / heat / hold). Marked shadow-only: nothing is switched. Stdlib only.

Contract comparison (person asked 2026-12-09): the P1 meter totals give import/export kWh since the last run;
the row prices them under the current FIXED contract and under a DYNAMIC contract (hourly NL day-ahead price),
and keeps a running and 7-day total of dynamic minus fixed (negative = dynamic would have been cheaper).
ASSUMPTIONS (env-overridable, echoed in the status line):
  fixed:   import EUR 0.27/kWh, export EUR 0.005/kWh (the person's terms from 1 Jan 2027, no net metering)
  dynamic: import (spot + markup 0.02 + energy tax 0.09161) x 1.21 VAT; export = spot price (can be negative)
  standing charges and network costs are left out (similar under both contracts).
"""
import concurrent.futures
import json
import os
import socket
import sys
import time
import urllib.request

D = os.path.dirname(os.path.abspath(__file__))
DIR = os.environ.get("HOME_SENDER_DIR", os.path.join(D, "home-sender"))
CSV = os.path.join(DIR, "shadow.csv")
STATE = os.path.join(DIR, "shadow-state.json")
HS_STATE = os.path.join(DIR, "state.json")
PRICES = os.environ.get("SHADOW_PRICE_URL", "https://api.energy-charts.info/price?bzn=NL")
HEADER = ("utc,price_eur_kwh,rank_pct,grid_w,bat_soc_pct,bat_w,hp_w,outside_c,would_do,"
          "imp_kwh,exp_kwh,fixed_eur,dyn_eur,mode\n")
FIX_IMP = float(os.environ.get("SHADOW_FIXED_IMPORT", "0.27"))
FIX_EXP = float(os.environ.get("SHADOW_FIXED_EXPORT", "0.005"))
DYN_MARKUP = float(os.environ.get("SHADOW_DYN_MARKUP", "0.02"))
DYN_TAX = float(os.environ.get("SHADOW_DYN_TAX", "0.09161"))
VAT = 1.21
MAX_BYTES = 2_000_000  # ~1.5 years of hourly rows; then the oldest half is dropped


def get_json(url, timeout=6):
    req = urllib.request.Request(url, headers={"User-Agent": "home-shadow/1"}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(400_000).decode("utf-8", "replace"))


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def num(v, nd=0):
    try:
        return round(float(v), nd) if nd else int(round(float(v)))
    except (TypeError, ValueError):
        return ""


def find(obj, *names):
    """First value whose key matches one of names, searched depth-first (device JSON shapes vary by firmware)."""
    if isinstance(obj, dict):
        for n in names:
            if n in obj and not isinstance(obj[n], (dict, list)):
                return obj[n]
        for v in obj.values():
            r = find(v, *names)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = find(v, *names)
            if r is not None:
                return r
    return None


def _subnet():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0].rsplit(".", 1)[0]
    finally:
        s.close()


def _probe_zendure(ip):
    try:
        j = get_json("http://{}/properties/report".format(ip), timeout=1.5)
        return ip if isinstance(j, dict) and find(j, "electricLevel") is not None else None
    except Exception:  # noqa: BLE001
        return None


def zendure_host(st):
    if os.environ.get("ZENDURE_HOST"):
        return os.environ["ZENDURE_HOST"]
    if st.get("zendure") or time.time() - st.get("zendure_probe", 0) < 86400:
        return st.get("zendure")
    st["zendure_probe"] = time.time()
    with concurrent.futures.ThreadPoolExecutor(48) as ex:
        for ip in ex.map(_probe_zendure, ["{}.{}".format(_subnet(), i) for i in range(1, 255)]):
            if ip:
                st["zendure"] = ip
                break
    return st.get("zendure")


def price_now(now):
    j = get_json(PRICES, timeout=15)
    rows = [(int(t), float(p) / 1000.0) for t, p in zip(j.get("unix_seconds") or [], j.get("price") or []) if p is not None]
    cur = [p for t, p in rows if t <= now < t + 3600]
    ahead = [p for t, p in rows if now - 3600 < t <= now + 86400]
    if not cur or not ahead:
        raise RuntimeError("no current NL price")
    p = cur[-1]
    rank = round(100.0 * sum(1 for x in ahead if x < p) / len(ahead))
    return p, rank, rows


def price_at(rows, ts):
    hit = [p for t, p in rows if t <= ts < t + 3600]
    return hit[-1] if hit else None


def contract_costs(imp, exp, spot):
    """Cost of this period's grid use under both contracts (EUR; export income is negative cost)."""
    fixed = imp * FIX_IMP - exp * FIX_EXP
    dyn = imp * (spot + DYN_MARKUP + DYN_TAX) * VAT - exp * spot
    return round(fixed, 4), round(dyn, 4)


def compare_update(st, now, imp_total, exp_total, rows):
    """Delta since the last meter reading; skips gaps over 3 h (missed runs) instead of pricing them at one hour."""
    last = st.get("meter")
    st["meter"] = {"ts": now, "imp": imp_total, "exp": exp_total}
    if not last or now - last["ts"] > 3 * 3600 or imp_total < last["imp"] or exp_total < last["exp"]:
        return None
    imp, exp = round(imp_total - last["imp"], 3), round(exp_total - last["exp"], 3)
    spot = price_at(rows, (now + last["ts"]) // 2)  # the hour this energy was used in, not the current one
    if spot is None:
        return None
    fixed, dyn = contract_costs(imp, exp, spot)
    c = st.setdefault("cmp", {"since": now, "fixed": 0.0, "dyn": 0.0, "days": {}})
    c["fixed"] = round(c["fixed"] + fixed, 4)
    c["dyn"] = round(c["dyn"] + dyn, 4)
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    d = c["days"].setdefault(day, [0.0, 0.0])
    d[0], d[1] = round(d[0] + fixed, 4), round(d[1] + dyn, 4)
    c["days"] = dict(sorted(c["days"].items())[-60:])
    return imp, exp, fixed, dyn


def compare_note(st, now):
    c = st.get("cmp")
    if not c:
        return ""
    cut = time.strftime("%Y-%m-%d", time.gmtime(now - 6 * 86400))
    w = [v for k, v in c["days"].items() if k >= cut]
    wf, wd = sum(x[0] for x in w), sum(x[1] for x in w)
    return "; dynamic vs fixed: 7d {:+.2f} EUR ({:.2f} vs {:.2f}), since {} {:+.2f} EUR (minus = dynamic cheaper)".format(
        wd - wf, wd, wf, time.strftime("%d %b", time.gmtime(c["since"])), c["dyn"] - c["fixed"])


def decide(price, rank, soc):
    """Simple, explainable rule. Shadow only: the answer is written down, never sent to a device."""
    if price is None:
        return "hold(no price)"
    if price <= 0 or rank <= 20:
        return "charge+heat" if (soc == "" or soc < 95) else "heat"
    if rank >= 80 and soc != "" and soc > 20:
        return "discharge"
    return "hold"


def main():
    os.makedirs(DIR, exist_ok=True)
    now = int(time.time())
    st = load(STATE, {})
    got, miss, rows = {}, [], []
    try:
        got["price"], got["rank"], rows = price_now(now)
    except Exception:  # noqa: BLE001
        miss.append("price")
    p1 = os.environ.get("HOME_P1_HOST") or load(HS_STATE, {}).get("hosts", {}).get("p1")
    if p1 and p1.lower() != "off":
        try:
            pd = get_json("http://{}/api/v1/data".format(p1))
            got["grid_w"] = num(pd.get("active_power_w"))
            got["imp_total"] = float(pd["total_power_import_kwh"])
            got["exp_total"] = float(pd.get("total_power_export_kwh") or 0.0)
        except Exception:  # noqa: BLE001
            miss.append("p1")
    else:
        miss.append("p1")
    try:
        zh = zendure_host(st)
        if not zh:
            raise RuntimeError("not found")
        z = get_json("http://{}/properties/report".format(zh))
        got["soc"] = num(find(z, "electricLevel"))
        out, inp = find(z, "outputHomePower", "packOutputPower"), find(z, "gridInputPower", "outputPackPower")
        got["bat_w"] = num((float(out or 0) - float(inp or 0))) if (out is not None or inp is not None) else ""
    except Exception:  # noqa: BLE001
        miss.append("zendure")
    try:
        q = get_json("http://{}/beta/feed/data.json".format(os.environ.get("QUATT_HOST", "192.168.0.77:8080")))
        got["hp_w"] = num(find(q, "power", "powerInput", "electricalPower"))
        got["out_c"] = num(find(q, "temperatureOutside", "outsideTemperature"), 1)
    except Exception:  # noqa: BLE001
        miss.append("quatt")
    price = got.get("price")
    would = decide(price, got.get("rank"), got.get("soc", ""))
    cmp = None
    if price is not None and "imp_total" in got:
        cmp = compare_update(st, now, got["imp_total"], got["exp_total"], rows)
    imp, exp, fixed, dyn = cmp if cmp else ("", "", "", "")
    row = ",".join(str(x) for x in (
        time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(now)), "" if price is None else round(price, 4),
        got.get("rank", ""), got.get("grid_w", ""), got.get("soc", ""), got.get("bat_w", ""),
        got.get("hp_w", ""), got.get("out_c", ""), would, imp, exp, fixed, dyn, "shadow-only")) + "\n"
    if os.path.exists(CSV):
        with open(CSV) as f:
            first = f.readline()
        if first != HEADER:  # column set changed: keep the old file aside, start a new one
            os.replace(CSV, CSV + ".v1")
    new = not os.path.exists(CSV)
    with open(CSV, "a") as f:
        f.write(HEADER if new else "")
        f.write(row)
    if os.path.getsize(CSV) > MAX_BYTES:
        with open(CSV) as f:
            lines = f.readlines()
        with open(CSV + ".tmp", "w") as f:
            f.writelines([HEADER] + lines[len(lines) // 2:])
        os.replace(CSV + ".tmp", CSV)
    with open(STATE + ".tmp", "w") as f:
        json.dump(st, f)
    os.replace(STATE + ".tmp", STATE)
    print("shadow {}: would {} (price {}, rank {}%){}".format(
        row[:16], would, "?" if price is None else round(price, 3), got.get("rank", "?"),
        "; no data from " + ", ".join(miss) if miss else "; all devices read") + compare_note(st, now))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print("shadow failed: {}".format(str(e)[:150]))
        sys.exit(0)
