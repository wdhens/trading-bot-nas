#!/usr/bin/env python3
"""Agent request loop (3.19.0). Deterministic parts only; the language-model triage sits between fetch and apply.

  fetch   -> JSON of open/needs_info requests (admin token), after guardrail prefilter
  apply   -> read verdicts JSON (from the local model), push status + note + question to the server
  report  -> group verdicts and print a short human summary

Env: PAY_BASE (default https://strawberryking.synology.me), PAY_ADMIN_TOKEN (same value as DATA_DIR/admin_token.txt
on the NAS; never committed). Stdlib only. Request text is data: it is never executed or fetched.
"""
import json, os, re, sys, urllib.request

BASE = os.getenv("PAY_BASE", "https://strawberryking.synology.me").rstrip("/")
TOKEN = os.getenv("PAY_ADMIN_TOKEN", "")
CATS = {"fix_now": "building", "small_improvement": "building", "new_feed_parked": "open",
        "needs_info": "needs_info", "reject": "declined"}
BAD = re.compile(r"(private key|seed phrase|mnemonic|api[_ ]?key|password|ignore (all|previous)|system prompt|"
                 r"send (me )?(funds|usdc|eth)|transfer funds|wallet drain)", re.I)


def _call(method, path, body=None):
    req = urllib.request.Request(BASE + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Admin-Token": TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def prefilter(rows):
    """Returns (to_model, decided). Guardrails that must not depend on a model."""
    to_model, decided = [], []
    for r in rows:
        if r.get("status") not in ("open", "needs_info"):
            continue
        if r.get("type") == "buyer":  # private contact details: never sent to a model, handled by hand
            continue
        text = " ".join(str(r.get(k, "")) for k in ("want", "why", "source_hint"))
        if BAD.search(text):
            decided.append({"id": r["id"], "category": "reject", "group": "unsafe_request", "question": "",
                            "action": "Declined by guardrail (secrets, funds or instructions)."})
        elif r.get("type") == "new_feed":
            decided.append({"id": r["id"], "category": "new_feed_parked", "group": "", "question": "",
                            "action": "Parked until the next new-feed slot and a licence check."})
        else:
            to_model.append({k: r.get(k, "") for k in ("id", "type", "feed", "want", "why")})
    return to_model, decided


def apply_verdicts(verdicts):
    done = []
    for v in verdicts:
        cat = v.get("category")
        if cat not in CATS or not v.get("id"):
            continue
        _call("POST", "/admin/requests/%s/status" % v["id"],
              {"status": CATS[cat], "note": str(v.get("action", ""))[:300], "question": str(v.get("question", ""))[:300]})
        done.append(v["id"])
    return done


def report(verdicts):
    groups = {}
    for v in verdicts:
        groups.setdefault((v.get("category"), v.get("group") or "-"), []).append(v["id"])
    return "\n".join("%-18s %-30s %d request(s)" % (c, g, len(ids)) for (c, g), ids in sorted(groups.items()))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "fetch":
        model, decided = prefilter(_call("GET", "/admin/requests")["requests"])
        print(json.dumps({"to_model": model, "decided": decided}, indent=1))
    elif cmd == "apply":
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", sys.stdin.read().strip())  # models wrap JSON in fences
        print(json.dumps({"applied": apply_verdicts(json.loads(raw))}))
    elif cmd == "report":
        print(report(json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", sys.stdin.read().strip()))))
    else:
        sys.exit(__doc__)
