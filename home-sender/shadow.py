#!/usr/bin/env python3
"""Shadow run of a home energy optimiser: READ-ONLY. Never writes to any device.

Once an hour (called by pay_tick, pinned by sha256) it does HTTP GET on:
  * HomeWizard P1   http://<p1>/api/v1/data           (host from HOME_P1_HOST or home-sender's state.json)
  * Zendure battery http://<zendure>/properties/report (host from ZENDURE_HOST, else a one-time LAN probe)
  * Quatt CIC       http://<quatt>/beta/feed/data.json (QUATT_HOST, default 192.168.0.77:8080)
  * NL day-ahead prices (Energy-Charts, CC BY 4.0, the same source /v1/nl-energy serves)
and appends ONE small CSV row to home-sender/shadow.csv with what an optimiser WOULD do now
(charge / discharge / heat / hold). Marked shadow-only: nothing is switched. Stdlib only.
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
HEADER = "utc,price_eur_kwh,rank_pct,grid_w,bat_soc_pct,bat_w,hp_w,outside_c,would_do,mode\n"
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
    return p, rank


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
    got, miss = {}, []
    try:
        got["price"], got["rank"] = price_now(now)
    except Exception:  # noqa: BLE001
        miss.append("price")
    p1 = os.environ.get("HOME_P1_HOST") or load(HS_STATE, {}).get("hosts", {}).get("p1")
    if p1 and p1.lower() != "off":
        try:
            got["grid_w"] = num(get_json("http://{}/api/v1/data".format(p1)).get("active_power_w"))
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
    row = ",".join(str(x) for x in (
        time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(now)), "" if price is None else round(price, 4),
        got.get("rank", ""), got.get("grid_w", ""), got.get("soc", ""), got.get("bat_w", ""),
        got.get("hp_w", ""), got.get("out_c", ""), would, "shadow-only")) + "\n"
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
        "; no data from " + ", ".join(miss) if miss else "; all devices read"))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print("shadow failed: {}".format(str(e)[:150]))
        sys.exit(0)
