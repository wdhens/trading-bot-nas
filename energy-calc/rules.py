#!/usr/bin/env python3
"""rules.py - loads rules.json and returns the rules/params valid on a date.
Separate from calc.py/compare.py so rules update without code changes.
Usage: python rules.py 2029-06-01
"""
from __future__ import annotations
import json, sys
from datetime import date, timedelta
from pathlib import Path

_PATH = Path(__file__).with_name("rules.json")
STALE_DAYS = 90


def load(path=_PATH) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def active_rules(on: date, table: dict | None = None, speculative: bool = False) -> list[dict]:
    t = table or load()
    out = []
    for r in t["rules"]:
        start = date.fromisoformat(r["effective_from"])
        end = date.fromisoformat(r["effective_to"]) if r["effective_to"] else None
        if not (start <= on and (end is None or on < end)):
            continue
        if r["status"] == "uncertain" and not speculative:
            continue
        flags = []
        if r["status"] != "enacted":
            flags.append("assumption:" + r["status"])
        if r["confidence"] == "low":
            flags.append("low_confidence")
        out.append({**r, "flags": flags})
    return out


def table_is_stale(table: dict | None = None, today: date | None = None) -> bool:
    t = table or load()
    return (today or date.today()) - date.fromisoformat(t["table_checked"]) > timedelta(days=STALE_DAYS)


def param(rules: list[dict], rule_id: str, key: str, default=None):
    for r in rules:
        if r["id"] == rule_id:
            return r["parameters"].get(key, default)
    return default


if __name__ == "__main__":
    d = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else date.today()
    t = load()
    print(f"Rules on {d} (table checked {t['table_checked']}, stale={table_is_stale(t, d)})")
    for r in active_rules(d, t):
        print(f"- {r['id']:<32}{r['confidence']:<7}{','.join(r['flags'])}")
