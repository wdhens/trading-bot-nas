#!/usr/bin/env python3
"""fulfil.py - USDC payment webhook -> HTML battery report. No wallet code, no payouts, no refunds (manual only).
GPT-OSS draft rewritten by Claude (wrong engine call, undefined variable, secret check at import time).
2026-12-09 pre-publish: report built by ../report_core.py (rules version, sensitivity range, both export-fee
outcomes, footer); only a SHA-256 of the order id is stored, never inputs, names or addresses.
On the NAS the pay server's x402 route /v1/battery-report uses the same report_core; this webhook is the fallback.
Run: WEBHOOK_SECRET=... python fulfil.py [--port 8787] | python fulfil.py --selftest"""
import hashlib, hmac, html, json, os, sys, threading, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
import report_core

SEEN, OUT = HERE / "state" / "seen_events.json", HERE / "out" / "reports"


def hid(eid):
    return hashlib.sha256(eid.encode()).hexdigest()[:32]


def make_handler(secret, min_amount):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def reply(self, code, obj):
            b = json.dumps(obj).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(b)

        def do_POST(self):
            raw = self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 20000))
            good = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(good, self.headers.get("X-Signature", "")):
                return self.reply(401, {"ok": False, "error": "signature"})
            try:
                p = json.loads(raw)
                eid = str(p["event_id"])
                if not eid.replace("-", "").replace("_", "").isalnum() or len(eid) > 64:
                    raise ValueError("event_id")
                if p["status"] != "paid" or p["currency"] != "USDC" or p["product"] != "battery_report" \
                        or float(p["amount"]) < min_amount:
                    raise ValueError("event not accepted")
                h = hid(eid)
                seen = set(json.loads(SEEN.read_text())) if SEEN.exists() else set()
                if h in seen:
                    return self.reply(200, {"ok": True, "report": f"{h}.html", "duplicate": True})
                d, err = report_core.validate(p["inputs"])
                if d is None:
                    raise ValueError(err)
                OUT.mkdir(parents=True, exist_ok=True); SEEN.parent.mkdir(exist_ok=True)
                (OUT / f"{h}.html").write_text(report_core.to_html(report_core.build(d)), encoding="utf-8")
                SEEN.write_text(json.dumps(sorted(seen | {h})))
                self.reply(200, {"ok": True, "report": f"{h}.html"})
            except (KeyError, ValueError, TypeError, json.JSONDecodeError) as e:
                self.reply(400, {"ok": False, "error": str(e)[:60]})
    return H


def selftest():
    secret = "selftest-secret"
    srv = HTTPServer(("127.0.0.1", 0), make_handler(secret, 9))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/"
    body = json.dumps({"event_id": "selftest-1", "status": "paid", "amount": 9, "currency": "USDC", "product": "battery_report",
                       "inputs": {"import_kwh_year": 4300, "export_kwh_year": 3500, "battery_kwh_usable": 3.3, "feed_in": 0.005}}).encode()

    def post(b, sig=None):
        sig = sig or hmac.new(secret.encode(), b, hashlib.sha256).hexdigest()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, b, {"X-Signature": sig})) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
    print("signed:", post(body), "| repeat:", post(body), "| bad signature:", post(body, "00"),
          "| underpaid:", post(body.replace(b'"amount": 9', b'"amount": 1')), "| report:", OUT / (hid("selftest-1") + ".html"))
    srv.shutdown()


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sec = os.getenv("WEBHOOK_SECRET")
        if not sec:
            sys.exit("WEBHOOK_SECRET not set")
        port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8787
        HTTPServer(("0.0.0.0", port), make_handler(sec, float(os.getenv("MIN_AMOUNT", "9")))).serve_forever()
