#!/usr/bin/env python3
"""report_core.py - the one place that turns inputs into a paid battery report (pay server route and fulfil.py).
Pure stdlib, no network, stores nothing. Pre-publish rules (consolidation 2026-12-09):
- no personal data: inputs are yearly kWh numbers only; nothing is written to disk here;
- every report carries the rules version/date, a low/base/high sensitivity range and 'schatting, geen advies';
- the export fee question is unresolved, so BOTH outcomes are shown (with and without a tiered export fee);
- refunds are manual only (no payout code anywhere)."""
from __future__ import annotations
import html, json
from pathlib import Path

import calc

ENGINE_VERSION = "1.0.0"
_RULES = Path(__file__).with_name("rules.json")
LIMITS = {"import_kwh_year": (0, 30000), "export_kwh_year": (0, 30000), "battery_kwh_usable": (0.1, 100)}
OPTIONAL = {"feed_in": (0, 1), "buy_price": (0.05, 1), "battery_price": (0, 50000)}
FOOTER = ("Schatting op basis van je invoer en de regels hieronder, geen financieel advies. "
          "De uitkomst hangt af van je contract en je invoer.")
REFUNDS = ("Terugbetaling alleen na handmatige beoordeling: vraag het aan via POST /requests "
           "(type refund) met de transactie-hash.")


def rules_meta() -> dict:
    try:
        t = json.loads(_RULES.read_text(encoding="utf-8"))
        return {"table_checked": t.get("table_checked"), "schema_version": t.get("schema_version"),
                "rule_ids": [r["id"] for r in t.get("rules", [])]}
    except (OSError, ValueError, KeyError):
        return {"table_checked": None, "schema_version": None, "rule_ids": []}


def validate(params: dict):
    """-> (inputs, '') or (None, error). Unknown keys are refused so nothing else can be sent in."""
    allowed = set(LIMITS) | set(OPTIONAL) | {"feed_in_is_net"}
    extra = set(params) - allowed
    if extra:
        return None, "unknown parameter(s): {}".format(sorted(extra))
    d = {}
    for k, (lo, hi) in list(LIMITS.items()) + list(OPTIONAL.items()):
        if k not in params:
            if k in LIMITS:
                return None, "missing " + k
            continue
        try:
            v = float(str(params[k]).replace(",", "."))
        except ValueError:
            return None, k + " must be a number"
        if not lo <= v <= hi:
            return None, "{} must be between {} and {}".format(k, lo, hi)
        d[k] = v
    net = str(params.get("feed_in_is_net", "")).strip().lower()
    net = {"true": "yes", "false": "no"}.get(net, net)
    if net not in ("", "yes", "no"):
        return None, "feed_in_is_net must be yes or no"
    if net:
        d["feed_in_is_net"] = net == "yes"
    return d, ""


def _run(d: dict, tiered_fee: bool, **over) -> dict:
    x = {"import_kwh_year": d["import_kwh_year"], "export_kwh_year": d["export_kwh_year"],
         "battery_kwh_usable": d["battery_kwh_usable"], "measured": True}
    if "buy_price" in d:
        x["buy_price"] = d["buy_price"]
    if "feed_in" in d:  # feed_in_is_net only picks the verdict; both scenarios are always computed
        x["feed_in_tiers"] = [[calc.INF, d["feed_in"]]]
    if not tiered_fee:
        x["export_fee_tiers"] = [[calc.INF, 0.0]]
    x.update(over)
    return calc.post_saldering(x)


def build(d: dict) -> dict:
    buy = d.get("buy_price", calc.DEFAULTS["buy_price"])
    out = {"engine_version": ENGINE_VERSION, "rules": rules_meta(), "inputs": d, "scenarios": {}}
    for name, tiered in (("with_tiered_export_fee", True), ("without_export_fee", False)):
        base = _run(d, tiered)
        lo = _run(d, tiered, buy_price=buy - 0.03, battery_days_per_year_with_surplus=160)
        hi = _run(d, tiered, buy_price=buy + 0.03, battery_days_per_year_with_surplus=280)
        s = {"battery_value_eur_year": {"low": lo["battery_value_eur_year"], "base": base["battery_value_eur_year"],
                                        "high": hi["battery_value_eur_year"]},
             "value_per_self_consumed_kwh": base["value_per_self_consumed_kwh"],
             "export_fee_eur_year": base["export_fee_eur_year"], "net_export_eur_year": base["net_export_eur_year"]}
        if d.get("battery_price"):
            v = base["battery_value_eur_year"]
            s["payback_years"] = round(d["battery_price"] / v, 1) if v > 0 else None
        out["scenarios"][name] = s
    # Same method as the laptop's dynamic_export_battery.py (2026-12-09): on a dynamic contract every exported
    # quarter-hour is priced at that quarter's spot minus a supplier fee, and negative-price quarters are charged.
    out["dynamic_contract"] = {"export_pricing": "per quarter-hour at day-ahead spot minus supplier export fee",
                               "supplier_fee_range_eur_kwh": [0.0, 0.04], "fee_range_verified": False,
                               "negative_prices": "charged (export during negative quarters costs money)",
                               "hybrid_heat_switch": {
                                   "what": "a hybrid heat pump that switches to gas in expensive quarter-hours lowers the "
                                           "cost of a dynamic contract",
                                   "estimate_saving_eur_9_months": [23, 100], "cop_range": [3.5, 2.5],
                                   "basis": "example household, 9 months (7 Mar - 9 Dec 2026), heat-pump use estimated "
                                            "from total import; likely higher over a full year with a whole winter",
                                   "exact_needs": "your own heat-pump electricity data, for example from a heat-pump "
                                                  "or shadow-run log"},
                               "note": "This report values the battery on your contract inputs; a fixed versus dynamic "
                                       "comparison needs quarter-hour meter data and is not part of this report."}
    out["assumptions"] = base["assumptions"] + [
        "sensitivity: buy price -/+ 0.03 EUR/kWh and 160/280 surplus days for low/high",
        "both export-fee scenarios shown: check whether your contract charges a tiered daily export fee"]
    net = d.get("feed_in_is_net")
    if net is True:     # a net feed-in rate already contains any export fee (laptop engine, person 2026-12-09)
        out["applies"] = "without_export_fee"
        out["verdict"] = "your feed-in rate is net of export fees: use the scenario without_export_fee"
    elif net is False:
        out["applies"] = "with_tiered_export_fee"
        out["verdict"] = "your contract charges a tiered export fee on top: use the scenario with_tiered_export_fee"
    else:
        out["applies"] = None
        out["verdict"] = "depends on your contract: compare the two scenarios (send feed_in_is_net=yes|no to pick one)"
    out["footer"] = {"text": FOOTER, "refunds": REFUNDS,
                     "rules_version": out["rules"]["table_checked"], "engine_version": ENGINE_VERSION}
    return out


def to_html(r: dict) -> str:
    e = lambda x: html.escape(str(x))
    rows = ""
    for name, s in r["scenarios"].items():
        b = s["battery_value_eur_year"]
        rows += "<tr><td>{}</td><td>{} / {} / {}</td><td>{}</td><td>{}</td></tr>".format(
            e(name.replace("_", " ")), e(b["low"]), e(b["base"]), e(b["high"]), e(s["export_fee_eur_year"]),
            e(s.get("payback_years", "-")))
    notes = "".join("<li>{}</li>".format(e(a)) for a in r["assumptions"])
    f = r["footer"]
    return ('<!DOCTYPE html><html lang="nl"><meta charset="utf-8"><title>Thuisbatterij-rapport</title>'
            "<h1>Thuisbatterij na saldering</h1><p>Invoer: {}</p>"
            "<table border=1><tr><th>Scenario</th><th>Waarde EUR/jaar laag / basis / hoog</th><th>Terugleverkosten EUR/jaar</th>"
            "<th>Terugverdientijd (jaar)</th></tr>{}</table><p>{}</p><h2>Aannames</h2><ul>{}</ul>"
            "<footer><p><b>{}</b></p><p>Regeltabel gecontroleerd {}, engine {}.</p><p>{}</p></footer></html>").format(
        e(json.dumps(r["inputs"])), rows, e(r["verdict"]), notes, e(f["text"]), e(f["rules_version"]),
        e(f["engine_version"]), e(f["refunds"]))


if __name__ == "__main__":
    d, err = validate({"import_kwh_year": "4300", "export_kwh_year": "3500", "battery_kwh_usable": "3.3",
                       "feed_in": "0.005", "battery_price": "1500"})
    print(json.dumps(build(d), indent=1))
