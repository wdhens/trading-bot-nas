#!/usr/bin/env python3
"""rules_watcher.py [--dry] - read-only watcher for the sources behind ../rules.json.
GPT-OSS draft fixed after Claude QA (it reported every URL as changed, printed a boolean as the
stale age, never retried and used cwd-relative paths). Never modifies rules.json.
Exit 0 = nothing to review, 2 = changes, failures or stale table (needs the weekly human review)."""
import hashlib, json, re, sys, time, urllib.request
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).parent
RULES = HERE.parent / "rules.json"
STATE = HERE / "state"


def text_of(html):
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def fetch(url):
    last = None
    for _ in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "energy-rules-watcher/1.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read().decode("utf-8", "ignore"), None
        except Exception as e:
            last = str(e)[:120]
            time.sleep(2)
    return None, last


def main(dry=False):
    STATE.mkdir(exist_ok=True)
    rules = json.loads(RULES.read_text(encoding="utf-8"))
    age = (date.today() - datetime.strptime(rules["table_checked"], "%Y-%m-%d").date()).days
    stale = age > 90
    hf = STATE / "hashes.json"
    old = json.loads(hf.read_text()) if hf.exists() else {}
    by_url = {}
    for r in rules["rules"]:
        by_url.setdefault(r["source_url"], []).append(r["id"])
    changed, failed, first = {}, {}, []
    new = dict(old)
    if not dry:
        for url, ids in sorted(by_url.items()):
            html, err = fetch(url)
            time.sleep(2)
            if err:
                failed[url] = err
                continue
            h = hashlib.sha256(text_of(html).encode()).hexdigest()
            if url not in old:
                first.append(url)
            elif old[url] != h:
                changed[url] = ids
            new[url] = h
        hf.write_text(json.dumps(new, indent=1))
    lines = [f"# Rules watcher {date.today()}", f"Table checked {rules['table_checked']} ({age} days old)" + (" **STALE**" if stale else "")]
    if changed:
        lines += ["", "## Pages whose text changed (review needed; daily timestamps cause false alarms)"] + \
                 [f"- {u} -> rules {', '.join(i)}" for u, i in changed.items()]
    if failed:
        lines += ["", "## Pages that could not be fetched"] + [f"- {u}: {e}" for u, e in failed.items()]
    if first:
        lines += ["", f"First run for {len(first)} pages (baseline stored)."]
    if not (changed or failed or stale):
        lines += ["", "Nothing to review."]
    (STATE / "changes.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"urls={len(by_url)} changed={len(changed)} failed={len(failed)} stale={stale} age_days={age}")
    return 2 if (changed or failed or stale) else 0


if __name__ == "__main__":
    sys.exit(main("--dry" in sys.argv))
