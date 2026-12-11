#!/usr/bin/env python3
"""run_all.py [--dry] - one automated cycle: golden tests, rules watcher, shadow-data summary, weekly card.
Kill switch: create the file automation/KILL and nothing runs (and nothing is published).
Output: automation/state/weekly_card.md - the ONLY thing a human has to read, once a week.
It never moves money, publishes, posts or edits rules.json; those stay human decisions."""
import csv, json, os, subprocess, sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).parent
STATE = HERE / "state"
dry = "--dry" in sys.argv


def run(script, *args):
    p = subprocess.run([sys.executable, "-I", str(HERE / script), *args], capture_output=True, text=True, timeout=600)
    return p.returncode, (p.stdout + p.stderr).strip()


def shadow_summary(path=None):
    """Last 7 days of the NAS shadow run (home-sender/shadow-daily.csv). Code drafted by local GPT-OSS,
    fixed after Claude QA (its file handle shadowed the helper and it always said '7 days')."""
    path = Path(path or os.environ.get("ENERGY_SHADOW_DAILY") or HERE.parent.parent / "home-sender" / "shadow-daily.csv")
    if not path.exists():
        return "No shadow data yet."

    def num(row, key):
        try:
            v = (row.get(key) or "").strip()
            return float(v) if v else 0.0
        except ValueError:
            return 0.0

    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))[-7:]
    if not rows:
        return "Shadow daily file has no rows yet."
    fx, dy, op = (sum(num(r, k) for r in rows) for k in ("fixed_eur", "dynamic_eur", "dynamic_opt_eur"))
    bk, gm, ar, rr, o27 = (sum(num(r, k) for r in rows)
                           for k in ("boiler_kwh", "gas_m3_saved", "arb_eur", "arb_relief_eur", "dynamic_opt_2027_eur"))
    return (f"{len(rows)} days {rows[0].get('day_utc', '?')}..{rows[-1].get('day_utc', '?')}: fixed EUR {fx:.2f}, "
            f"dynamic EUR {dy:.2f}, dynamic+optimiser EUR {op:.2f} (dynamic+optimiser minus fixed {op - fx:+.2f}); "
            f"boiler {bk:.1f} kWh, gas saved {gm:.1f} m3; battery sell-back to grid would have earned EUR {ar:.2f} "
            f"(EUR {rr:.2f} with the 2027 battery tax relief, if the supplier takes part). "
            f"2027 view, optimiser + sell-back with relief: dynamic EUR {o27:.2f} vs fixed EUR {fx:.2f} ({o27 - fx:+.2f}).")


def partner_section():
    """Pending paid partner applications (pay server partners-pending.json): automatic pre-check, then a HUMAN checks
    KvK and approves or rejects in the weekly batch card. Nothing is approved here."""
    f = Path(os.environ.get("ENERGY_PARTNERS_PENDING") or "/nonexistent")
    if not f.exists():
        return ["- Partner applications: none"]
    try:
        pend = [p for p in json.loads(f.read_text(encoding="utf-8")) if p.get("status") == "pending"]
    except ValueError:
        return ["- Partner applications: file unreadable"]
    if not pend:
        return ["- Partner applications: none pending"]
    sys.path.insert(0, str(HERE))
    import partner_check
    out = [f"- Partner applications: {len(pend)} pending (approve or reject in the weekly batch card; check KvK by hand)"]
    vets = {}
    for p in pend:
        e = {"company": p.get("company"), "kvk": p.get("kvk"), "website": p.get("website"), "services": p.get("services"),
             "provinces": p.get("provinces"), "accepts_label": True}
        v = partner_check.vet(e, network=not dry)
        vets[p.get("id")] = v
        out.append(f"  - {p.get('id')} {p.get('company')} KvK {p.get('kvk')} {p.get('website')}: pre-check {v['outcome']}"
                   + (f" (failed: {'; '.join(v['failed'])})" if v["failed"] else "") + "; KvK: verify by hand")
    (STATE / "partner_vet.json").write_text(json.dumps(vets, indent=1), encoding="utf-8")
    return out


def refund_section():
    """Refunds are manual only: list open refund requests (POST /requests type=refund). No payout code exists."""
    f = Path(os.environ.get("ENERGY_REQUESTS") or "/nonexistent")
    rows = []
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("type") == "refund" and r.get("status", "open") in ("open", "new", ""):
                rows.append(r)
    if not rows:
        return ["- Refund requests: none open (refunds are handled by hand only)"]
    return [f"- Refund requests: {len(rows)} open, handle by hand (no automatic refunds)"] + \
           [f"  - {str(r.get('id', '?'))[:16]}: {str(r.get('want', ''))[:120]}" for r in rows[-10:]]


def main():
    STATE.mkdir(exist_ok=True)
    if (HERE / "KILL").exists():
        print("KILL switch present: nothing run.")
        return 0
    g_rc, g_out = run("golden_tests.py")
    w_rc, w_out = run("rules_watcher.py", *(["--dry"] if dry else []))
    changes = (STATE / "changes.md").read_text(encoding="utf-8") if (STATE / "changes.md").exists() else ""
    card = [f"# Weekly review card {date.today()}", "",
            "## Needs your decision",
            "- Rules table: " + ("changes, failures or stale table, see below" if w_rc else "nothing to review"),
            *partner_section(), *refund_section(),
            "", "## Automatic checks",
            f"- Golden tests: {'ALL PASS' if g_rc == 0 else 'FAILURES - publishing blocked'}",
            f"- Shadow data: {shadow_summary()}", "", "## Details", "```", g_out, "```", "", changes]
    (STATE / "weekly_card.md").write_text("\n".join(card), encoding="utf-8")
    print(f"golden={'pass' if g_rc == 0 else 'FAIL'} watcher_rc={w_rc} card=state/weekly_card.md")
    return 1 if g_rc else 0


if __name__ == "__main__":
    sys.exit(main())
