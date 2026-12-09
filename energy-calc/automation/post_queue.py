#!/usr/bin/env python3
"""post_queue.py - writes DRAFT social posts to out/post_queue.json. No network code, never sends, never approves.
A human sets status 'approved'; a separate publisher (Buffer, @AgentDataDesk only) reads approved_batch().
GPT-OSS draft rewritten by Claude (it took 'numbers' from a regex over the result text, which gave nonsense)."""
import json, os, sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
import calc

Q = HERE / "out" / "post_queue.json"
URL = os.getenv("SITE_URL", "https://strawberryking.synology.me/energie/thuisbatterij-na-saldering")
BAD = ("garantie", "gegarandeerd", "altijd")
HOUSES = [(3000, 2500, 2.5), (4000, 3500, 3.3), (5000, 4500, 5.0)]


def load():
    return json.loads(Q.read_text(encoding="utf-8")) if Q.exists() else []


def candidates():
    days = (date(2027, 1, 1) - date.today()).days
    out = []
    if days > 0:
        out.append((f"Nog {days} dagen tot het einde van de salderingsregeling. Wat levert een thuisbatterij daarna op? Reken het zelf na", {days}))
    for imp, exp, bat in HOUSES:
        r = calc.post_saldering({"import_kwh_year": imp, "export_kwh_year": exp, "battery_kwh_usable": bat,
                                 "feed_in_tiers": [[calc.INF, 0.005]], "export_fee_tiers": [[calc.INF, 0.0]]})  # 0.005 is NET of fee (user confirmed)
        v = round(r["battery_value_eur_year"])
        out.append((f"Huishouden met {imp} kWh afname, {exp} kWh teruglevering en een batterij van {bat} kWh: "
                    f"ongeveer {v} euro per jaar waarde na saldering", {imp, exp, bat, v}))
    return out


def ok(text, allowed):
    import re
    if any(w in text.lower() for w in BAD):
        return False
    nums = {float(n.replace(",", ".")) for n in re.findall(r"\d+(?:[.,]\d+)?", text)}
    return nums <= ({float(a) for a in allowed} | {2027.0, 0.0})


def add_today():
    """GPT-OSS (local) added the partner flag: partner items start with '#ad' and carry the paid label."""
    q, today = load(), date.today().isoformat()
    n = sum(1 for p in q if p["created"] == today)
    added = []
    for body, allowed, *rest in candidates():
        partner = bool(rest[0]) if rest else False
        if n + len(added) >= 2:
            break
        text = "{}{}{}. Schatting, geen advies. {}".format("#ad " if partner else "", body,
                                                         " (Aanbevolen partner, betaald)" if partner else "", URL)
        if len(text) > 280 or any(p["text"] == text for p in q + added) or not ok(body, allowed):
            continue
        added.append({"id": f"{today}-{len(q) + len(added) + 1}", "text": text, "link": URL, "status": "draft",
                      "created": today, "partner": partner})
    if added:
        Q.parent.mkdir(exist_ok=True)
        Q.write_text(json.dumps(q + added, ensure_ascii=False, indent=1), encoding="utf-8")
    return added


def approved_batch():
    return [p for p in load() if p.get("status") == "approved"]


if __name__ == "__main__":
    for p in add_today() or []:
        print("-", p["text"])
    print("approved waiting:", len(approved_batch()))
