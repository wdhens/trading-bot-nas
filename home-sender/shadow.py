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

Daily summary (person 2026-12-09): after each UTC day, one row in shadow-daily.csv and a STATUS line: the day's
cost on the fixed contract, on a dynamic contract as the home ran, and on a dynamic contract WITH the optimiser:
  battery: usable kWh = SHADOW_BAT_KWH if set, else packNum from the Zendure report x SHADOW_PACK_KWH (1.92),
    else 3.3 (the person's SolarFlow 2400 AC with two packs); SHADOW_BAT_KW max (2.4), round trip
    SHADOW_BAT_EFF (0.85); charge in the cheapest hours, discharge in the dearest ones, never more than the home
    imported in that hour; only pairs that still pay after losses.
  sell-back (person 2026-12-11): separately, a grid-to-grid cycle on a dynamic contract: buy the battery full in
    the cheapest hours at the all-in import price, sell at spot minus SHADOW_DYN_EXPORT_FEE (0) in the dearest ones.
    Energy tax and VAT are paid on import but not earned on export, so it only pays on very wide spreads.
    Second figure: with the 2027 home-battery tax relief (government 7 Dec 2026; only if the supplier takes part):
    no energy tax on stored-and-fed-back kWh, tax stays on the round-trip losses.
  heat pump: SHADOW_HP_SHIFT (0.3) of the day's heat-pump kWh moved from the dearest to the cheapest hours (pre-heat).
A model, not a measurement: it says what the optimiser WOULD have done; nothing is switched.

Electric hot-water boiler (person 2026-12-09): it sits behind a HomeWizard Energy Socket (BOILER_HOST, default
192.168.0.150). Read only: GET /api/v1/data only, never PUT/switch. Hot water it makes
replaces gas: gas EUR SHADOW_GAS_EUR_M3 (1.284) / 9.8 kWh per m3 / SHADOW_GAS_EFF (0.9 gas boiler efficiency)
= about EUR 0.146 per kWh of heat. Hourly "boiler" column: run when the home exports (solar surplus) or the dynamic
import price is below that gas value. Daily: boiler kWh, gas it replaced, its value on the fixed contract as run,
and on a dynamic contract with the same kWh moved to surplus/cheapest hours.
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
          "imp_kwh,exp_kwh,fixed_eur,dyn_eur,boiler_w,boiler,mode\n")
GAS_EUR_M3 = float(os.environ.get("SHADOW_GAS_EUR_M3", "1.284"))
GAS_EFF = float(os.environ.get("SHADOW_GAS_EFF", "0.9"))
GAS_EUR_KWH_HEAT = GAS_EUR_M3 / 9.8 / GAS_EFF
FIX_IMP = float(os.environ.get("SHADOW_FIXED_IMPORT", "0.27"))
FIX_EXP = float(os.environ.get("SHADOW_FIXED_EXPORT", "0.005"))
DYN_MARKUP = float(os.environ.get("SHADOW_DYN_MARKUP", "0.02"))
DYN_TAX = float(os.environ.get("SHADOW_DYN_TAX", "0.09161"))
VAT = 1.21
DAILY = os.path.join(DIR, "shadow-daily.csv")
DAILY_HEADER = ("day_utc,fixed_eur,dynamic_eur,dynamic_opt_eur,saving_vs_fixed_eur,charge_h,discharge_h,preheat_h,"
                "boiler_kwh,gas_m3_saved,boiler_value_fixed_eur,boiler_value_dyn_opt_eur,boiler_h,arb_eur,arb_margin_eur_kwh,arb_relief_eur,arb_relief_margin_eur_kwh,dynamic_opt_2027_eur,mode\n")
PACK_KWH = float(os.environ.get("SHADOW_PACK_KWH", "1.92"))
BAT_KWH = float(os.environ.get("SHADOW_BAT_KWH") or 3.3)
BAT_KW = float(os.environ.get("SHADOW_BAT_KW", "2.4"))


def battery_kwh(st):
    if os.environ.get("SHADOW_BAT_KWH"):
        return BAT_KWH
    n = st.get("packs")
    return round(n * PACK_KWH, 2) if n else BAT_KWH
BAT_EFF = float(os.environ.get("SHADOW_BAT_EFF", "0.85"))
HP_SHIFT = float(os.environ.get("SHADOW_HP_SHIFT", "0.3"))


def dyn_import_price(spot):
    return (spot + DYN_MARKUP + DYN_TAX) * VAT


LAST_SELF_USE_KWH = 0.0   # battery kWh the last optimise_day() used for own consumption


def optimise_day(hours, cap_kwh=None):
    """hours: list of {h, spot, imp, exp, hp_kwh}. Returns (saving_eur, charge_hours, discharge_hours, preheat_hours)."""
    if len(hours) < 12:
        return 0.0, [], [], []
    by_price = sorted(hours, key=lambda x: x["spot"])
    # battery: pair the cheapest charge hour with the dearest discharge hour while it pays after losses
    room, saving, ch, dis = (cap_kwh or BAT_KWH), 0.0, [], []
    lo, hi = 0, len(by_price) - 1
    while room > 0.01 and lo < hi:
        c, d = by_price[lo], by_price[hi]
        out_kwh = min(BAT_KW, room, d["imp"])  # can only avoid import that really happened
        if out_kwh <= 0.01:
            hi -= 1
            continue
        in_kwh = out_kwh / BAT_EFF
        gain = out_kwh * dyn_import_price(d["spot"]) - in_kwh * dyn_import_price(c["spot"])
        if gain <= 0:
            break
        saving += gain
        ch.append(c["h"])
        dis.append(d["h"])
        room -= out_kwh
        lo, hi = lo + 1, hi - 1
    global LAST_SELF_USE_KWH
    LAST_SELF_USE_KWH = (cap_kwh or BAT_KWH) - room
    # heat pump pre-heat: move a share of its energy from the dearest to the cheapest hours
    hp_total = sum(x["hp_kwh"] for x in hours)
    pre = []
    if hp_total > 0:
        shift = hp_total * HP_SHIFT
        dear = sorted((x for x in hours if x["hp_kwh"] > 0), key=lambda x: -x["spot"])
        moved, cost_out = 0.0, 0.0
        for x in dear:
            k = min(x["hp_kwh"], shift - moved)
            if k <= 0:
                break
            moved += k
            cost_out += k * dyn_import_price(x["spot"])
        cheap = by_price[:max(1, int(len(by_price) / 6))]
        cost_in = moved * sum(dyn_import_price(x["spot"]) for x in cheap) / len(cheap)
        if cost_out > cost_in:
            saving += cost_out - cost_in
            pre = [x["h"] for x in cheap]
    return round(saving, 3), sorted(ch), sorted(dis), sorted(pre)


EXPORT_FEE = float(os.environ.get("SHADOW_DYN_EXPORT_FEE", "0"))


def relief_import_price(spot):
    """From 2027 (government, 7 Dec 2026, supplier must take part): no energy tax on electricity that is only stored
    in a home battery and fed back. Tax (with its VAT) remains on the round-trip losses only, so per kWh bought:
    (spot + markup) x VAT + tax x VAT x (1 - eff). Used with grid_arbitrage, which divides by eff."""
    return (spot + DYN_MARKUP) * VAT + DYN_TAX * VAT * (1 - BAT_EFF)


def grid_arbitrage(hours, cap_kwh, bat_kw, eff, import_price, export_fee=0.0):
    """Buy from the grid in the cheapest hours, sell back in the dearest (dynamic contract). Drafted by local
    GPT-OSS, checked by Claude. Returns (gain_eur, best_pair_margin_eur_per_kwh, charge_hours, sell_hours);
    the margin is shown even when negative so the report says how far from paying it was."""
    if len(hours) < 2 or cap_kwh <= 0 or bat_kw <= 0 or not 0 < eff <= 1:
        return 0.0, None, [], []
    srt = sorted(((x["spot"], x["h"]) for x in hours), key=lambda t: t[0])
    best = round((srt[-1][0] - export_fee) - import_price(srt[0][0]) / eff, 3)
    i, j, room, gain, ch, se = 0, len(srt) - 1, cap_kwh, 0.0, [], []
    while i < j and room > 0.01:
        m = (srt[j][0] - export_fee) - import_price(srt[i][0]) / eff
        if m <= 0:
            break
        k = min(bat_kw, room)
        gain += k * m
        ch.append(srt[i][1])
        se.append(srt[j][1])
        room -= k
        i, j = i + 1, j - 1
    return round(gain, 3), best, sorted(ch), sorted(se)


def boiler_decision(price, grid_w):
    if grid_w != "" and grid_w is not None and float(grid_w) < -200:
        return "run(surplus)"
    if price is not None and dyn_import_price(price) < GAS_EUR_KWH_HEAT:
        return "run(cheap)"
    return "off"


def boiler_day(hours):
    """(kwh, gas m3 saved, value fixed as run, value dynamic optimised, hours used). Value = gas avoided - power cost."""
    kwh = sum(x.get("boiler_kwh", 0.0) for x in hours)
    if kwh <= 0.01:
        return 0.0, 0.0, 0.0, 0.0, []
    gas = kwh * GAS_EUR_KWH_HEAT
    # as run on the fixed contract: own-solar kWh cost the forgone export price, the rest the import price
    cost_fixed = sum(min(x.get("boiler_kwh", 0.0), x["exp"]) * FIX_EXP
                     + max(0.0, x.get("boiler_kwh", 0.0) - x["exp"]) * FIX_IMP for x in hours)
    # optimised on a dynamic contract: fill surplus hours first (forgone spot), then the cheapest hours
    left, cost_dyn, used = kwh, 0.0, []
    for x in sorted(hours, key=lambda x: -x["exp"]):
        if left <= 0 or x["exp"] <= 0.05:
            break
        k = min(left, x["exp"])
        cost_dyn += k * x["spot"]
        left -= k
        used.append(x["h"])
    power = float(os.environ.get("SHADOW_BOILER_KW", "2.0"))
    for x in sorted(hours, key=lambda x: x["spot"]):
        if left <= 0:
            break
        k = min(left, power)
        cost_dyn += k * dyn_import_price(x["spot"])
        left -= k
        used.append(x["h"])
    return round(kwh, 2), round(kwh / 9.8 / GAS_EFF, 2), round(gas - cost_fixed, 2), round(gas - cost_dyn, 2), \
        sorted(set(used))


def daily_rollup(st, now):
    """When the UTC day changed, summarise the finished day. Returns the STATUS text or ''."""
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    hrs = st.get("hours", {})
    done = sorted(d for d in hrs if d < day)
    note = ""
    for d in done:
        hours = hrs.pop(d)
        fixed = sum(x["fixed"] for x in hours)
        dyn = sum(x["dyn"] for x in hours)
        sav, ch, dis, pre = optimise_day(hours, battery_kwh(st))
        opt = dyn - sav
        bk, bm3, bvf, bvd, bh = boiler_day(hours)
        arb, marg, ach, ase = grid_arbitrage(hours, battery_kwh(st), BAT_KW, BAT_EFF, dyn_import_price, EXPORT_FEE)
        rarb, rmarg, rch, rse = grid_arbitrage(hours, battery_kwh(st), BAT_KW, BAT_EFF, relief_import_price, EXPORT_FEE)
        # 2027 view (person 2026-12-11): optimiser for own use first, then sell back with the leftover battery
        # capacity under the home-battery tax relief. Shared capacity, so the two are never double-counted.
        left = max(0.0, battery_kwh(st) - LAST_SELF_USE_KWH)
        extra = grid_arbitrage(hours, left, BAT_KW, BAT_EFF, relief_import_price, EXPORT_FEE)[0] if left > 0.01 else 0.0
        opt27 = opt - extra
        hh = lambda xs: "+".join("{:02d}".format(x) for x in xs)  # noqa: E731
        row = "{},{:.2f},{:.2f},{:.2f},{:.2f},{},{},{},{},{},{},{},{},{:.2f},{},{:.2f},{},{:.2f},shadow-only{}\n".format(
            d, fixed, dyn, opt, fixed - opt, hh(ch), hh(dis), hh(pre), bk, bm3, bvf, bvd, hh(bh),
            arb, "" if marg is None else marg, rarb, "" if rmarg is None else rmarg, opt27,
            "" if len(hours) >= 20 else "(partial day)")
        if os.path.exists(DAILY):
            with open(DAILY) as f:
                if f.readline() != DAILY_HEADER:   # columns changed: keep the old file, start a new one
                    os.replace(DAILY, DAILY.replace(".csv", "-v1.csv"))
        new = not os.path.exists(DAILY)
        with open(DAILY, "a") as f:
            f.write(DAILY_HEADER if new else "")
            f.write(row)
        st["last_day"] = ("day {} ({}h logged): fixed {:.2f} EUR, dynamic {:.2f}, dynamic+optimiser {:.2f} "
                          "(battery {} kWh: charge {} / discharge {} UTC, pre-heat {})").format(
            d, len(hours), fixed, dyn, opt, battery_kwh(st), hh(ch) or "-", hh(dis) or "-", hh(pre) or "-")
        res = lambda g, m, c, x: ("{:+.2f} EUR (buy {} / sell {} UTC)".format(g, hh(c), hh(x)) if g > 0 else  # noqa: E731
                                  "did not pay (best pair {} EUR/kWh)".format("n/a" if m is None else "{:+.3f}".format(m)))
        st["last_day"] += ("; sell-back to grid ({:.0%} round trip): with double energy tax {}; with 2027 battery tax "
                           "relief (supplier must join) {}").format(BAT_EFF, res(arb, marg, ach, ase),
                                                                   res(rarb, rmarg, rch, rse))
        st["last_day"] += "; 2027 view (optimiser + sell-back with tax relief): dynamic {:.2f} EUR vs fixed {:.2f}".format(
            opt27, fixed)
        if bk:
            st["last_day"] += "; boiler {} kWh = {} m3 gas saved, worth {:+.2f} EUR as run (fixed), {:+.2f} if " \
                              "steered on dynamic (hours {})".format(bk, bm3, bvf, bvd, hh(bh) or "-")
        note = st["last_day"]
    return note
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


def _probe_socket(ip):
    try:
        j = get_json("http://{}/api".format(ip), timeout=1.5)
        return ip if str(j.get("product_type", "")).upper().startswith("HWE-SKT") else None
    except Exception:  # noqa: BLE001
        return None


def boiler_host(st):
    """The HomeWizard Energy Socket the boiler is on: BOILER_HOST (default 192.168.0.150, the person's boiler socket;
    socket 2 feeds the battery, so the order is never trusted), 'auto' = first socket with its local API on."""
    host = os.environ.get("BOILER_HOST", "192.168.0.150")
    if host.lower() == "off":
        return None
    if host.lower() != "auto":
        return host
    if st.get("boiler") or time.time() - st.get("boiler_probe", 0) < 86400:
        return st.get("boiler")
    st["boiler_probe"] = time.time()
    with concurrent.futures.ThreadPoolExecutor(48) as ex:
        for ip in ex.map(_probe_socket, ["{}.{}".format(_subnet(), i) for i in range(1, 255)]):
            if ip:
                st["boiler"] = ip
                break
    return st.get("boiler")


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
    """Delta since the last meter reading; skips gaps over 3 h (missed runs) instead of pricing them at one hour.
    Without a spot price the kWh are still returned, with empty costs: the meter is a measurement of its own."""
    last = st.get("meter")
    st["meter"] = {"ts": now, "imp": imp_total, "exp": exp_total}
    if not last or now - last["ts"] > 3 * 3600 or imp_total < last["imp"] or exp_total < last["exp"]:
        return None
    imp, exp = round(imp_total - last["imp"], 3), round(exp_total - last["exp"], 3)
    spot = price_at(rows, (now + last["ts"]) // 2)  # the hour this energy was used in, not the current one
    if spot is None:
        return imp, exp, "", ""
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
        packs = find(z, "packNum")
        if packs is None and isinstance(z.get("packData"), list):
            packs = len(z["packData"])
        if packs:
            st["packs"] = int(packs)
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
    bh = boiler_host(st)
    if bh:
        try:
            bd = get_json("http://{}/api/v1/data".format(bh))
            got["boiler_w"] = num(bd.get("active_power_w"))
            got["boiler_total"] = float(bd.get("total_power_import_kwh") or 0.0)
        except Exception:  # noqa: BLE001
            miss.append("boiler")
    else:
        miss.append("boiler")
    price = got.get("price")
    would = decide(price, got.get("rank"), got.get("soc", ""))
    cmp = None
    if "imp_total" in got:
        cmp = compare_update(st, now, got["imp_total"], got["exp_total"], rows)
    imp, exp, fixed, dyn = cmp if cmp else ("", "", "", "")
    boiler_kwh = 0.0
    if "boiler_total" in got:
        prev = st.get("boiler_total")
        if prev is not None and 0 <= got["boiler_total"] - prev < 10:
            boiler_kwh = round(got["boiler_total"] - prev, 3)
        st["boiler_total"] = got["boiler_total"]
    daily_rollup(st, now)
    if cmp and fixed != "":                      # the day comparison needs a price
        hp_kwh = max(0.0, float(got.get("hp_w") or 0)) / 1000.0
        last_ts = now - 3600
        st.setdefault("hours", {}).setdefault(time.strftime("%Y-%m-%d", time.gmtime(last_ts)), []).append(
            {"h": int(time.strftime("%H", time.gmtime(last_ts))), "spot": round(price_at(rows, last_ts) or price, 5),
             "imp": imp, "exp": exp, "hp_kwh": round(hp_kwh, 3), "fixed": fixed, "dyn": dyn,
             "boiler_kwh": boiler_kwh})
    row = ",".join(str(x) for x in (
        time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(now)), "" if price is None else round(price, 4),
        got.get("rank", ""), got.get("grid_w", ""), got.get("soc", ""), got.get("bat_w", ""),
        got.get("hp_w", ""), got.get("out_c", ""), would, imp, exp, fixed, dyn, got.get("boiler_w", ""),
        boiler_decision(price, got.get("grid_w", "")), "shadow-only")) + "\n"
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
        "; no data from " + ", ".join(miss) if miss else "; all devices read") + compare_note(st, now)
        + ("\nshadow " + st["last_day"] if st.get("last_day") else ""))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print("shadow failed: {}".format(str(e)[:150]))
        sys.exit(0)
