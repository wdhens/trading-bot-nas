#!/usr/bin/env python3
"""Cheapest time to charge an EV or run an appliance, from live European day-ahead power prices.

A small, copyable agent. It buys one answer per run over x402 (USDC on Base, about $0.005)
and prints a plan: start now or wait, when to start, and what you save.

    pip install "x402[evm,requests]"
    export X402_PRIVATE_KEY=0x...        # a wallet holding a little USDC on Base; never your main wallet
    python agent.py --kwh 30 --hours 3              # Netherlands, EV charge of 30 kWh within 3 hours
    python agent.py --zone DE-LU --kwh 1 --hours 2  # Germany, washing machine

Free test without a wallet: python agent.py --free   (uses the free MCP teaser tool, NL only)
Local price server for evcc / Home Assistant / EMHASS: python agent.py --serve 8402 --zone NL
  (buys one fresh answer every --refresh hours, default 6, so about $0.02 a day; see README)
Data: Energy-Charts (Fraunhofer ISE), CC BY 4.0. Wholesale prices; your contract adds taxes and markup.
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.getenv("DATA_DESK_URL", "https://strawberryking.synology.me")


NODE_SIGNER = None  # optional: callable(target) -> headers; the HA add-on sets it when the home shares readings


def node_get(path: str):
    """Give-to-get: a home that shares readings gets energy answers free with a signed request. None = not eligible."""
    if NODE_SIGNER is None:
        return None
    try:
        with urllib.request.urlopen(urllib.request.Request(BASE + path, headers=NODE_SIGNER(path)), timeout=30) as r:
            return json.load(r)["data"]
    except Exception:  # noqa: BLE001  (402 = not yet eligible or cap reached: fall back to paying)
        return None


def paid_get(path: str) -> dict:
    d = node_get(path)
    if d is not None:
        return d
    from eth_account import Account
    from x402 import x402ClientSync
    from x402.http.clients.requests import x402_requests
    from x402.mechanisms.evm.exact import ExactEvmScheme
    from x402.mechanisms.evm.signers import EthAccountSigner

    key = os.environ.get("X402_PRIVATE_KEY")
    if not key:
        raise RuntimeError("Set X402_PRIVATE_KEY (a small hot wallet with USDC on Base), or run with --free")
    client = x402ClientSync()
    client.register("eip155:*", ExactEvmScheme(EthAccountSigner(Account.from_key(key))))
    r = x402_requests(client).get(BASE + path, timeout=30)
    r.raise_for_status()  # 502/504 = not charged; just retry later
    return r.json()["data"]


def free_mcp() -> dict:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "nl_energy_cheapest_hours", "arguments": {}}}).encode()
    req = urllib.request.Request(BASE + "/mcp", data=body, method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)["result"]["structuredContent"]


def plan_nl(d: dict, kwh: float, hours: int) -> str:
    now = (d.get("now") or {}).get("eur_kwh")  # wholesale, excl. VAT, same basis as the windows
    wins = [w for w in d.get("cheapest_windows") or [] if w.get("hours") == hours] or d.get("cheapest_windows") or []
    if now is None or not wins:
        return "No price data right now; try again later."
    w = wins[0]
    avg = w.get("avg_eur_kwh")
    save = (now - avg) * kwh
    start = "{} (Amsterdam time)".format(w.get("start_local"))
    if save <= 0.01:
        return "Start now: now is as cheap as it gets ({:.3f} EUR/kWh).".format(now)
    return "Wait: start at {} ({:.3f} vs {:.3f} EUR/kWh now, wholesale). Saves about EUR {:.2f} on {:g} kWh before VAT.".format(
        start, avg, now, save, kwh)


def plan_zone(d: dict, kwh: float) -> str:
    out = []
    for zone, z in (d.get("zones") or {}).items():
        now, cheap = z.get("now_eur_kwh"), z.get("cheapest_3h_avg_eur_kwh")
        when = z.get("cheapest_3h_start_utc") or "the cheapest 3-hour block"
        if now is None or cheap is None:
            out.append("{}: no data now".format(zone))
        elif now - cheap <= 0.002:
            out.append("{}: start now ({:.3f} EUR/kWh wholesale)".format(zone, now))
        else:
            out.append("{}: wait for {} ({:.3f} vs {:.3f} now), saves about EUR {:.2f} on {:g} kWh".format(
                zone, when, cheap, now, (now - cheap) * kwh, kwh))
    return "\n".join(out) or "No data for that zone right now."


def serve(port: int, zone: str, refresh_h: float) -> None:
    """Local-only HTTP server. GET /evcc -> [{start, end, value}] (EUR/kWh wholesale) for evcc's custom tariff;
    GET /ha -> {"now": value, "slots": [...]} for a Home Assistant REST sensor or EMHASS. Kept in memory only."""
    state = {"slots": [], "at": 0.0, "err": None}
    lock = threading.Lock()

    def refresh() -> None:
        with lock:
            if time.time() - state["at"] < refresh_h * 3600 and state["slots"]:
                return
            try:
                d = paid_get("/v1/eu-energy?zone=" + zone)
                z = next(iter((d.get("zones") or {}).values()), {})
                state.update(slots=z.get("slots_ahead") or [], at=time.time(), err=None)
            except Exception as exc:  # 502/504 are not charged; keep the old slots and retry next request
                state["err"] = str(exc)[:200] + (" (payment failed: does the wallet hold USDC on Base?)"
                                                  if "402" in str(exc) else "")

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            refresh()
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            slots = [s for s in state["slots"] if s["end"] > now]
            if self.path.startswith("/evcc"):
                body = slots
            elif self.path.startswith("/ha"):
                body = {"now": slots[0]["value"] if slots else None, "unit": "EUR/kWh", "zone": zone,
                        "slots": slots, "error": state["err"]}
            else:
                self.send_error(404, "use /evcc or /ha")
                return
            raw = json.dumps(body).encode()
            self.send_response(200 if slots else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *a):
            pass

    print("Serving {} prices on http://127.0.0.1:{}/evcc and /ha".format(zone, port))
    ThreadingHTTPServer((os.getenv("BIND", "127.0.0.1"), port), H).serve_forever()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--zone", default="NL", help="NL (default) or an EU bidding zone such as DE-LU, BE, FR, NO2")
    ap.add_argument("--kwh", type=float, default=10.0, help="energy the task uses, e.g. 30 for an EV top-up")
    ap.add_argument("--hours", type=int, default=3, choices=[1, 2, 3, 4], help="how long the task runs (NL)")
    ap.add_argument("--free", action="store_true", help="use the free MCP teaser instead of a paid call (NL)")
    ap.add_argument("--serve", type=int, metavar="PORT", help="run a local price server for evcc / Home Assistant")
    ap.add_argument("--refresh", type=float, default=6.0, help="hours between paid refreshes in --serve mode")
    a = ap.parse_args()
    if a.serve:
        serve(a.serve, a.zone, a.refresh)
    elif a.free:
        print(json.dumps(free_mcp(), indent=1))
    elif a.zone.upper() in ("NL", "NETHERLANDS"):
        print(plan_nl(paid_get("/v1/nl-energy"), a.kwh, a.hours))
    else:
        print(plan_zone(paid_get("/v1/eu-energy?zone=" + a.zone), a.kwh))


if __name__ == "__main__":
    main()
