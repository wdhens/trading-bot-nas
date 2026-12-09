#!/usr/bin/env python3
"""partner_check.py <listing.json> | --selftest - automated pre-vetting. Outcome is 'review' or 'reject', never 'approved'
(a human approves in the weekly batch). GPT-OSS draft rewritten by Claude (it rejected everyone because the unimplemented
KvK step was never 'pass'; unknown checks must go to a human, not to reject). KvK lookup is NOT implemented.
2026-12-09: no contact e-mail collected (no personal data); the pay server stores applications, this vets them weekly."""
import json, os, re, sys, urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).parent
SERVICES = {"solar", "battery", "heatpump", "ev_charger", "ev_lease", "insurance"}
OUT = HERE / "out"


def fields(e):
    f = []
    if not re.fullmatch(r"\d{8}", str(e.get("kvk", ""))): f.append("kvk must be 8 digits")
    if urlparse(str(e.get("website", ""))).scheme != "https" or not urlparse(str(e.get("website", ""))).hostname: f.append("website must be https")
    s = e.get("services")
    if not s or not set(s) <= SERVICES: f.append("bad services")
    if e.get("accepts_label") is not True: f.append("must accept the 'Aanbevolen partner (betaald)' label")
    if not e.get("company") or not isinstance(e.get("provinces"), list): f.append("company/provinces missing")
    return f


def probe(e):
    try:
        with urllib.request.urlopen(urllib.request.Request(e["website"], headers={"User-Agent": "partner-check/1.0"}), timeout=10) as r:
            t = r.read(400000).decode("utf-8", "ignore").lower()
        return ("pass", "") if e["company"].lower() in t or e["kvk"] in t else ("fail", "company name/KvK not on page")
    except Exception as x:
        return "fail", f"site unreachable or certificate invalid: {str(x)[:60]}"


def domain_age(host):
    try:
        with urllib.request.urlopen(f"https://rdap.org/domain/{host}", timeout=10) as r:
            ev = json.load(r).get("events", [])
        reg = next(x for x in ev if x.get("eventAction") == "registration")
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(reg["eventDate"].replace("Z", "+00:00"))).days
        return ("pass", "") if age >= 365 else ("fail", f"domain only {age} days old")
    except Exception as x:
        return "unknown", f"RDAP lookup failed: {str(x)[:50]}"


def vet(e, network=True):
    fails, unknown = fields(e), []
    if not fails and network:
        host = urlparse(e["website"]).hostname
        for st, why in (probe(e), domain_age(host)):
            (fails if st == "fail" else unknown if st == "unknown" else []).append(why) if st != "pass" else None
        pf = OUT / "partners.json"
        if pf.exists() and any(p.get("kvk") == e["kvk"] or p.get("domain") == host for p in json.loads(pf.read_text())):
            fails.append("duplicate kvk or domain")
    unknown.append("KvK register check: needs KVK_API_KEY (not implemented), human must verify")
    return {"outcome": "reject" if fails else "review", "failed": fails, "unknown": unknown,
            "company": e.get("company"), "at": datetime.now(timezone.utc).isoformat()}


def rank_for(region, service, partners):
    out = [dict(p, label="Aanbevolen partner (betaald)", fit=2 * (service in p.get("services", [])) + (region in p.get("provinces", [])))
           for p in partners]
    return sorted(out, key=lambda p: -p["fit"])


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        good = {"company": "Test BV", "kvk": "12345678", "website": "https://example.com", "services": ["battery"],
                "provinces": ["Utrecht"], "accepts_label": True}
        print("good (no network):", vet(good, network=False)["outcome"])
        print("bad:", vet(dict(good, kvk="12ab", website="http://x.nl", accepts_label=False), network=False))
        print("rank:", [(p["company"], p["fit"]) for p in rank_for("Utrecht", "battery", [dict(good, company="B", provinces=["Zeeland"]), good])])
    else:
        res = vet(json.load(open(sys.argv[1], encoding="utf-8")))
        OUT.mkdir(exist_ok=True)
        f = OUT / "partner_reviews.json"
        f.write_text(json.dumps((json.loads(f.read_text()) if f.exists() else []) + [res], indent=1))
        print(res)
