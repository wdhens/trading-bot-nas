"""Cross-market opportunity engine (pure, deterministic, stdlib only).

Answers "is running this load (crypto mining or rented GPU compute) worth it at this electricity price?" for
NL, BE and DE-LU. No network calls here: the pay server passes a context built by collector.py from its own caches.
Wholesale day-ahead prices are never presented as a retail or all-in tariff.

Formulas (per hour):
  electricity_cost_per_hour_eur = power_kw * price_eur_per_mwh / 1000
  operating_margin_per_hour_eur = gross_revenue_per_hour_eur - electricity_cost_per_hour_eur - other_cost_per_hour_eur
  break_even_electricity_price_eur_mwh = (gross_revenue_per_hour_eur - other_cost_per_hour_eur) / power_kw * 1000
  max_viable_electricity_price_eur_mwh = max(0, break_even)
Mining from hashrate: revenue/h = hashrate_th_s*1e12 / network_hashrate_hs * 6 blocks/h * subsidy_btc * btc_eur
  * (1 - pool_fee_pct/100). Transaction fees are excluded (conservative).
"""
import math

MODES = ("benchmark", "mining", "gpu_compute")
REGIONS = ("NL", "BE", "DE-LU")
PRICE_BASES = ("all_in_retail", "wholesale_day_ahead", "fixed_contract", "other")
SENSITIVITY = (-20, 0, 20, 50)
BLOCK_SUBSIDY_BTC = 3.125          # since the April 2024 halving; next halving expected 2028
BLOCKS_PER_HOUR = 6
MAX_AGE = {"dayahead": 6 * 3600, "crypto": 900}
SCHEMA_VERSION = 1

PARAMS = {
    "mode": "benchmark | mining | gpu_compute (default benchmark)",
    "region": "NL | BE | DE-LU (default NL)",
    "power_kw": "load power in kW, > 0 (mining, gpu_compute)",
    "expected_revenue_per_hour_eur": "gross revenue per hour in EUR (gpu_compute; or mining instead of hashrate)",
    "hashrate_th_s": "mining only: your hashrate in TH/s (SHA-256), instead of expected_revenue_per_hour_eur",
    "pool_fee_pct": "mining only: pool fee in percent, 0-20 (default 0)",
    "other_cost_per_hour_eur": "other running cost per hour in EUR, >= 0 (default 0)",
    "workload_duration_hours": "gpu_compute only: job length in hours, > 0",
    "price_eur_per_mwh": "optional: your own electricity price in EUR/MWh; needs price_basis",
    "price_basis": "with price_eur_per_mwh: " + " | ".join(PRICE_BASES),
}


class InputError(ValueError):
    """Bad caller input: answer 422, never charge."""


class StaleData(RuntimeError):
    """Required upstream data missing or too old: answer 503, never charge."""
    http_status = 503


def _num(q, name, lo=None, hi=None, required=False, default=None):
    v = q.get(name)
    if v is None or v == "":
        if required:
            raise InputError("{} is required".format(name))
        return default
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise InputError("{} must be a number".format(name))
    if math.isnan(x) or math.isinf(x):
        raise InputError("{} must be a finite number".format(name))
    if lo is not None and x < lo or hi is not None and x > hi:
        raise InputError("{} must be between {} and {}".format(name, lo, hi))
    return x


def flatten_body(body):
    """POST JSON -> flat params. Accepts electricity: {price_eur_per_mwh, price_basis}."""
    if not isinstance(body, dict):
        raise InputError("body must be a JSON object")
    out = {k: v for k, v in body.items() if k != "electricity" and not isinstance(v, (dict, list))}
    el = body.get("electricity")
    if isinstance(el, dict):
        for k in ("price_eur_per_mwh", "price_basis"):
            if el.get(k) is not None:
                out[k] = el[k]
    return {k: str(v) for k, v in out.items()}


def validate(q):
    """q: flat dict of strings. Returns normalised params or raises InputError."""
    unknown = sorted(set(q) - set(PARAMS))
    if unknown:
        raise InputError("unknown parameter(s): {}".format(", ".join(unknown)))
    mode = (q.get("mode") or "benchmark").strip().lower()
    if mode not in MODES:
        raise InputError("mode must be one of " + ", ".join(MODES))
    region = (q.get("region") or "NL").strip().upper()
    if region not in REGIONS:
        raise InputError("region must be one of " + ", ".join(REGIONS))
    p = {"mode": mode, "region": region}
    price = _num(q, "price_eur_per_mwh", -500, 5000)
    basis = (q.get("price_basis") or "").strip().lower() or None
    if price is not None and basis not in PRICE_BASES:
        raise InputError("price_basis is required with price_eur_per_mwh: " + " | ".join(PRICE_BASES))
    if price is None and basis:
        raise InputError("price_basis given without price_eur_per_mwh")
    if mode == "benchmark":
        extra = [k for k in q if k not in ("mode", "region")]
        if extra:
            raise InputError("benchmark takes only mode and region")
        return p
    p["power_kw"] = _num(q, "power_kw", 0.001, 100000, required=True)
    p["other_cost_per_hour_eur"] = _num(q, "other_cost_per_hour_eur", 0, 1e6, default=0.0)
    if price is not None:
        p["price_eur_per_mwh"], p["price_basis"] = price, basis
    rev = _num(q, "expected_revenue_per_hour_eur", 0, 1e6)
    if mode == "mining":
        hr = _num(q, "hashrate_th_s", 0.000001, 1e9)
        if (rev is None) == (hr is None):
            raise InputError("mining needs exactly one of expected_revenue_per_hour_eur or hashrate_th_s")
        p["pool_fee_pct"] = _num(q, "pool_fee_pct", 0, 20, default=0.0)
        if rev is not None:
            p["expected_revenue_per_hour_eur"] = rev
        else:
            p["hashrate_th_s"] = hr
        if q.get("workload_duration_hours"):
            raise InputError("workload_duration_hours is for gpu_compute")
    else:
        if rev is None:
            raise InputError("gpu_compute needs expected_revenue_per_hour_eur")
        if q.get("hashrate_th_s") or q.get("pool_fee_pct"):
            raise InputError("hashrate_th_s and pool_fee_pct are for mining")
        p["expected_revenue_per_hour_eur"] = rev
        p["workload_duration_hours"] = _num(q, "workload_duration_hours", 0.01, 8760, required=True)
    return p


def margins(power_kw, price_eur_mwh, revenue_h, other_h):
    cost = power_kw * (price_eur_mwh / 1000.0)
    be = ((revenue_h - other_h) / power_kw) * 1000.0 if power_kw > 0 else None
    return {"electricity_cost_per_hour_eur": round(cost, 6),
            "operating_margin_per_hour_eur": round(revenue_h - cost - other_h, 6),
            "break_even_electricity_price_eur_mwh": round(be, 3) if be is not None else None,
            "max_viable_electricity_price_eur_mwh": round(max(0.0, be), 3) if be is not None else None}


def sensitivity(power_kw, price_eur_mwh, revenue_h, other_h):
    out = []
    for d in SENSITIVITY:
        pr = price_eur_mwh * (1 + d / 100.0) if price_eur_mwh >= 0 else price_eur_mwh * (1 - d / 100.0)
        m = margins(power_kw, pr, revenue_h, other_h)
        out.append({"price_change_pct": d, "price_eur_mwh": round(pr, 3),
                    "electricity_cost_per_hour_eur": m["electricity_cost_per_hour_eur"],
                    "operating_margin_per_hour_eur": m["operating_margin_per_hour_eur"],
                    "profitable": m["operating_margin_per_hour_eur"] > 0})
    return out


def _fresh(block, kind, now):
    if not block or block.get("ts") is None:
        raise StaleData("{} data is not loaded yet; nothing charged, retry in a few minutes".format(kind))
    age = int(now - block["ts"])
    if age > MAX_AGE[kind]:
        raise StaleData("{} data is {} s old (max {} s); nothing charged".format(kind, age, MAX_AGE[kind]))
    return age


def _prov(source, ts, now, kind, verified, licence=None):
    return {"source": source, "fetched_at_utc": _iso(ts), "age_seconds": int(now - ts),
            "max_age_seconds": MAX_AGE[kind], "commercial_reuse_verified": bool(verified),
            "licence": licence}


def _iso(ts):
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def region_price(ctx, region, now):
    """Wholesale day-ahead price block for a region, or None when reuse is not verified for it."""
    z = (ctx.get("dayahead") or {}).get(region)
    if not z or not z.get("verified"):
        return None
    _fresh(z, "dayahead", now)
    return z


def compute(p, ctx, now):
    """p from validate(); ctx from collector.context(). Returns the answer dict; raises StaleData (503)."""
    mode, region = p["mode"], p["region"]
    lim = ["Wholesale day-ahead prices exclude energy tax, VAT, network tariffs and supplier markup; a household or "
           "business all-in price is usually far higher. Pass your own price_eur_per_mwh with price_basis for a real "
           "decision.", "Deterministic arithmetic on the inputs; no forecast of future prices, difficulty or revenue.",
           "Not financial, tax or investment advice."]
    out = {"feed": "cross_market_opportunity", "schema_version": SCHEMA_VERSION, "mode": mode, "region": region,
           "formulas": {"electricity_cost_per_hour_eur": "power_kw * price_eur_per_mwh / 1000",
                        "operating_margin_per_hour_eur": "gross_revenue_per_hour_eur - electricity_cost_per_hour_eur "
                                                         "- other_cost_per_hour_eur",
                        "break_even_electricity_price_eur_mwh": "(gross_revenue_per_hour_eur - "
                                                                "other_cost_per_hour_eur) / power_kw * 1000",
                        "max_viable_electricity_price_eur_mwh": "max(0, break_even)"},
           "provenance": [], "assumptions_and_limitations": lim}
    if mode == "benchmark":
        rows, not_resold = {}, {}
        for r in REGIONS:
            z = (ctx.get("dayahead") or {}).get(r)
            if not z or not z.get("verified"):
                not_resold[r] = "commercial reuse not verified for this zone's source" if z else "not loaded"
                continue
            try:
                _fresh(z, "dayahead", now)
            except StaleData as e:
                not_resold[r] = str(e)
                continue
            rows[r] = {"price_kind": "wholesale_day_ahead", "price_basis": "wholesale_day_ahead",
                       "price_now_eur_mwh": z.get("now"), "price_avg_today_eur_mwh": z.get("avg"),
                       "price_min_today_eur_mwh": z.get("min"), "price_max_today_eur_mwh": z.get("max"),
                       "reference_1kw_cost_now_eur_per_hour": round(z["now"] / 1000.0, 6) if z.get("now") is not
                       None else None,
                       "reference_note": "1.0 kW reference load at the wholesale price; not your tariff"}
            out["provenance"].append(dict(_prov(z.get("source"), z["ts"], now, "dayahead", True, z.get("licence")),
                                          region=r))
        if not rows:
            raise StaleData("no region has fresh day-ahead prices with verified reuse; nothing charged")
        out["regions"] = rows
        out["regions_not_resold"] = not_resold
        nows = sorted((v["price_now_eur_mwh"], k) for k, v in rows.items() if v["price_now_eur_mwh"] is not None)
        out["cheapest_region_now"] = nows[0][1] if nows else None
        out["crypto_context"] = crypto_summary(ctx, now)
        return out
    # caller price or wholesale day-ahead
    if p.get("price_eur_per_mwh") is not None:
        price, basis, kind = p["price_eur_per_mwh"], p["price_basis"], "caller_supplied"
        out["provenance"].append({"source": "caller", "fetched_at_utc": _iso(now), "age_seconds": 0,
                                  "max_age_seconds": None, "commercial_reuse_verified": True, "licence": None})
    else:
        z = region_price(ctx, region, now)
        if z is None:
            raise StaleData("no day-ahead price with verified reuse for {}; pass price_eur_per_mwh and "
                            "price_basis instead. Nothing charged".format(region))
        if z.get("now") is None:
            raise StaleData("no current day-ahead slot for {}; nothing charged".format(region))
        price, basis, kind = z["now"], "wholesale_day_ahead", "wholesale_day_ahead_now"
        out["provenance"].append(_prov(z.get("source"), z["ts"], now, "dayahead", True, z.get("licence")))
        lim.insert(0, "Electricity price is the {} wholesale day-ahead price for the current slot, NOT an all-in "
                      "tariff; the margin shown is an upper bound.".format(region))
    revenue = p.get("expected_revenue_per_hour_eur")
    if mode == "mining" and revenue is None:
        c = ctx.get("crypto") or {}
        age = _fresh(c, "crypto", now)
        if not c.get("network_hashrate_hs") or not c.get("btc_eur"):
            raise StaleData("bitcoin network hashrate or BTC/EUR price missing; nothing charged")
        share = p["hashrate_th_s"] * 1e12 / c["network_hashrate_hs"]
        gross = share * BLOCKS_PER_HOUR * BLOCK_SUBSIDY_BTC * c["btc_eur"]
        revenue = gross * (1 - p["pool_fee_pct"] / 100.0)
        out["mining_revenue_model"] = {"hashrate_th_s": p["hashrate_th_s"], "network_hashrate_hs": c[
            "network_hashrate_hs"], "btc_eur": round(c["btc_eur"], 2), "block_subsidy_btc": BLOCK_SUBSIDY_BTC,
            "blocks_per_hour": BLOCKS_PER_HOUR, "pool_fee_pct": p["pool_fee_pct"],
            "gross_before_pool_fee_per_hour_eur": round(gross, 6), "fees_excluded": True}
        out["provenance"].append({"source": c.get("source"), "fetched_at_utc": _iso(c["ts"]), "age_seconds": age,
                                  "max_age_seconds": MAX_AGE["crypto"], "commercial_reuse_verified":
                                  bool(c.get("verified")), "licence": c.get("licence")})
        lim.append("Mining revenue uses the block subsidy only (transaction fees excluded) and today's network "
                   "hashrate; difficulty changes every ~2 weeks.")
    elif mode == "mining" and p.get("pool_fee_pct"):
        revenue = revenue * (1 - p["pool_fee_pct"] / 100.0)
    other = p["other_cost_per_hour_eur"]
    m = margins(p["power_kw"], price, revenue, other)
    out["electricity"] = {"price_eur_per_mwh": round(price, 3), "price_basis": basis, "price_kind": kind}
    out["inputs"] = {k: v for k, v in p.items() if k not in ("mode", "region")}
    out["gross_revenue_per_hour_eur"] = round(revenue, 6)
    out.update(m)
    out["verdict"] = "profitable_at_this_price" if m["operating_margin_per_hour_eur"] > 0 else \
        "not_profitable_at_this_price"
    out["sensitivity"] = sensitivity(p["power_kw"], price, revenue, other)
    if mode == "gpu_compute":
        h = p["workload_duration_hours"]
        out["workload_totals"] = {"hours": h, "electricity_kwh": round(p["power_kw"] * h, 3),
                                  "electricity_cost_eur": round(m["electricity_cost_per_hour_eur"] * h, 4),
                                  "gross_revenue_eur": round(revenue * h, 4),
                                  "operating_margin_eur": round(m["operating_margin_per_hour_eur"] * h, 4)}
    out["crypto_context"] = crypto_summary(ctx, now)
    return out


def crypto_summary(ctx, now):
    c = ctx.get("crypto") or {}
    if not c.get("ts") or now - c["ts"] > MAX_AGE["crypto"]:
        return {"available": False, "note": "crypto context older than {} s, left out".format(MAX_AGE["crypto"])}
    return {"available": True, "age_seconds": int(now - c["ts"]), "regime_label": c.get("regime_label"),
            "btc_usd": c.get("btc_usd"), "btc_change_24h_pct": c.get("btc_change_24h_pct"),
            "network_hashrate_ehs": round(c["network_hashrate_hs"] / 1e18, 2) if c.get("network_hashrate_hs") else
            None}


EXAMPLE = {"feed": "cross_market_opportunity", "schema_version": 1, "mode": "gpu_compute", "region": "NL",
           "electricity": {"price_eur_per_mwh": 250.0, "price_basis": "all_in_retail",
                           "price_kind": "caller_supplied"},
           "inputs": {"power_kw": 0.45, "other_cost_per_hour_eur": 0.02, "expected_revenue_per_hour_eur": 0.3,
                      "workload_duration_hours": 10},
           "gross_revenue_per_hour_eur": 0.3, "electricity_cost_per_hour_eur": 0.1125,
           "operating_margin_per_hour_eur": 0.1675, "break_even_electricity_price_eur_mwh": 622.222,
           "max_viable_electricity_price_eur_mwh": 622.222, "verdict": "profitable_at_this_price",
           "sensitivity": [{"price_change_pct": 50, "price_eur_mwh": 375.0, "electricity_cost_per_hour_eur": 0.16875,
                            "operating_margin_per_hour_eur": 0.11125, "profitable": True}],
           "workload_totals": {"hours": 10, "electricity_kwh": 4.5, "electricity_cost_eur": 1.125,
                               "gross_revenue_eur": 3.0, "operating_margin_eur": 1.675}}
