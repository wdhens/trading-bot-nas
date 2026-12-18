#!/usr/bin/env python3
"""Agent Data Desk Telegram alert bot (stdlib only, runs on the Synology NAS next to the pay server).

Started and kept alive by pay_tick.py when TELEGRAM_BOT_TOKEN is set. One long-running process, one lock file.
  * Subscribers pay in Telegram Stars (monthly subscription, Telegram's own rule for digital goods) and get
    data alerts in a private chat: stablecoin depegs, extreme perp funding, Fear & Greed zone changes, and a daily digest.
  * Optional free channel (TG_FREE_CHANNEL=@name or -100id): same alerts after a delay + the daily digest, as a teaser.
  * Data only, never advice. State is one JSON file. Nothing else is stored about a user than ids and expiry.
Env: TELEGRAM_BOT_TOKEN (required), TG_FREE_CHANNEL, TG_ADMIN_ID (gets /stats and error pings), TG_PRICE_STARS (default 150),
TG_FREE_DELAY_MIN (60), TG_TRIAL_DAYS (3), TG_BOT_DIR (state dir).
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
DIR = os.environ.get("TG_BOT_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "telegram-bot")
STATE_F = os.path.join(DIR, "state.json")
LOCK_F = os.path.join(DIR, "bot.lock")
LEDGER_F = os.path.join(DIR, "payments.jsonl")
CHANNEL = os.environ.get("TG_FREE_CHANNEL", "")
ADMIN = os.environ.get("TG_ADMIN_ID", "")
PRICE = int(os.environ.get("TG_PRICE_STARS", "150"))
FREE_DELAY = int(os.environ.get("TG_FREE_DELAY_MIN", "60")) * 60
TRIAL_DAYS = int(os.environ.get("TG_TRIAL_DAYS", "3"))
MONTH = 2592000  # the only subscription period Telegram allows (30 days)
DIGEST_HOUR = 7  # UTC
DISCLAIMER = "Data alerts, not financial advice. Source data can be wrong or late."
BRAND = "Agent Data Desk"


# ---------- plumbing ----------
def now():
    return int(time.time())


def http_json(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "AgentDataDesk-alerts/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def api(method, **params):
    """Telegram Bot API call. Returns the 'result'; raises RuntimeError on API errors."""
    body = json.dumps(params).encode()
    req = urllib.request.Request("https://api.telegram.org/bot%s/%s" % (TOKEN, method), data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=params.get("timeout", 0) + 20) as r:
            d = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read().decode())
        except Exception:
            d = {"ok": False, "description": "http %s" % e.code}
    if not d.get("ok"):
        raise RuntimeError("%s: %s" % (method, d.get("description")))
    return d["result"]


def load():
    try:
        with open(STATE_F) as f:
            s = json.load(f)
    except Exception:
        s = {}
    for k, v in (("offset", 0), ("users", {}), ("cool", {}), ("queue", []), ("fng", ""), ("digest_day", ""), ("stats", {})):
        s.setdefault(k, v)
    return s


def save(s):
    os.makedirs(DIR, exist_ok=True)
    s["queue"] = s["queue"][-200:]
    s["cool"] = {k: v for k, v in s["cool"].items() if v > now() - 3 * 86400}
    with open(STATE_F + ".tmp", "w") as f:
        json.dump(s, f)
    os.replace(STATE_F + ".tmp", STATE_F)


def send(chat, text, **kw):
    try:
        return api("sendMessage", chat_id=chat, text=text, disable_web_page_preview=True, **kw)
    except RuntimeError as e:
        return {"error": str(e)}


def active(u, t=None):
    return (u.get("until") or 0) > (t or now()) and not u.get("muted")


# ---------- detectors (pure: take fetched data, return alert dicts {key, text}) ----------
def detect_depeg(data, min_supply=1e8, min_dev=0.5):
    out = []
    for a in (data or {}).get("peggedAssets", []):
        if a.get("pegType") != "peggedUSD" or a.get("price") is None:
            continue
        supply = ((a.get("circulating") or {}).get("peggedUSD")) or 0
        dev = (float(a["price"]) - 1) * 100
        if supply >= min_supply and abs(dev) >= min_dev:
            out.append({"key": "depeg:%s" % a.get("symbol"), "cool": 6 * 3600, "sev": abs(dev),
                        "text": "Stablecoin off peg: %s trades at $%.4f (%+.2f%% vs $1), supply $%.0fm. Source: DefiLlama (aggregated price, venues can differ)."
                                % (a.get("symbol"), float(a["price"]), dev, supply / 1e6)})
    return sorted(out, key=lambda x: -x["sev"])[:3]


def detect_funding(premium, tickers, intervals, min_ann=100.0, min_vol=5e7):
    vol = {t["symbol"]: float(t.get("quoteVolume") or 0) for t in tickers or []}
    out = []
    for p in premium or []:
        s = p.get("symbol", "")
        if not s.endswith("USDT") or vol.get(s, 0) < min_vol:
            continue
        rate = float(p.get("lastFundingRate") or 0)
        h = intervals.get(s, 8)
        ann = rate * (8760 / h) * 100
        if abs(ann) >= min_ann:
            side = "longs pay shorts (crowded long)" if rate > 0 else "shorts pay longs (crowded short)"
            out.append({"key": "fund:%s" % s, "cool": 8 * 3600, "sev": abs(ann) / 100,
                        "text": "Funding spike on Binance %s perp: %.3f%% per %dh = %+.0f%% annualised; %s. 24h volume $%.0fm."
                                % (s, rate * 100, h, ann, side, vol[s] / 1e6)})
    return sorted(out, key=lambda x: -x["sev"])[:3]


def fng_zone(d):
    try:
        x = d["data"][0]
        return int(x["value"]), x["value_classification"]
    except Exception:
        return None


def detect_fng(d, last_zone):
    z = fng_zone(d)
    if not z:
        return [], last_zone
    val, name = z
    out = []
    if last_zone and name != last_zone:
        out.append({"key": "fng", "cool": 12 * 3600, "sev": 1,
                    "text": "Crypto Fear & Greed moved from %s to %s (index %d). Source: alternative.me." % (last_zone, name, val)})
    return out, name


# ---------- fetch (each source isolated: one failure never stops the others) ----------
def fetch_all():
    g = {}
    for name, url in (("peg", "https://stablecoins.llama.fi/stablecoins?includePrices=true"),
                      ("prem", "https://fapi.binance.com/fapi/v1/premiumIndex"),
                      ("tick", "https://fapi.binance.com/fapi/v1/ticker/24hr"),
                      ("info", "https://fapi.binance.com/fapi/v1/fundingInfo"),
                      ("fng", "https://api.alternative.me/fng/?limit=1")):
        try:
            g[name] = http_json(url, timeout=20)
        except Exception as e:
            g[name] = None
            print("fetch %s failed: %s" % (name, str(e)[:80]))
    return g


def run_detectors(g, s):
    alerts = detect_depeg(g.get("peg"))
    iv = {i["symbol"]: int(i.get("fundingIntervalHours") or 8) for i in (g.get("info") or []) if i.get("symbol")}
    alerts += detect_funding(g.get("prem"), g.get("tick"), iv)
    a, zone = detect_fng(g.get("fng"), s.get("fng"))
    alerts += a
    if zone:
        s["fng"] = zone
    return alerts


def digest_text(g):
    lines = ["%s daily digest" % BRAND]
    z = fng_zone(g.get("fng"))
    if z:
        lines.append("Fear & Greed: %d (%s)" % z)
    prem = [p for p in (g.get("prem") or []) if p.get("symbol", "").endswith("USDT")]
    vol = {t["symbol"]: float(t.get("quoteVolume") or 0) for t in g.get("tick") or []}
    prem = [p for p in prem if vol.get(p["symbol"], 0) >= 5e7]
    prem.sort(key=lambda p: -abs(float(p.get("lastFundingRate") or 0)))
    if prem:
        lines.append("Most extreme Binance funding: " + ", ".join(
            "%s %+.3f%%" % (p["symbol"].replace("USDT", ""), float(p["lastFundingRate"]) * 100) for p in prem[:3]))
    off = [a for a in (g.get("peg") or {}).get("peggedAssets", []) if a.get("pegType") == "peggedUSD" and a.get("price")
           and ((a.get("circulating") or {}).get("peggedUSD") or 0) >= 1e8 and abs(float(a["price"]) - 1) >= 0.002]
    lines.append("Stablecoins >0.2%% off peg (supply >$100m): %s" % (", ".join(
        "%s %+.2f%%" % (a["symbol"], (float(a["price"]) - 1) * 100) for a in off[:5]) or "none"))
    lines.append(DISCLAIMER)
    return "\n".join(lines)


# ---------- delivery ----------
def deliver(s, alerts, t=None):
    t = t or now()
    for a in alerts:
        if a["key"] in s["cool"] and s["cool"][a["key"]] > t - a["cool"]:
            continue
        s["cool"][a["key"]] = t
        txt = "ALERT: %s\n\n%s" % (a["text"], DISCLAIMER)
        for uid, u in s["users"].items():
            if active(u, t) and not send(u["chat"], txt).get("error"):
                s["stats"]["alerts_sent"] = s["stats"].get("alerts_sent", 0) + 1
        s["queue"].append({"t": t, "text": a["text"], "sent": False})


def free_channel_flush(s, t=None):
    t = t or now()
    if not CHANNEL:
        return
    for q in s["queue"]:
        if not q["sent"] and q["t"] <= t - FREE_DELAY:
            r = send(CHANNEL, "%s (delayed %d min; live alerts for subscribers in @%s)\n\n%s" % (
                q["text"], FREE_DELAY // 60, BOTNAME(), DISCLAIMER))
            if not r.get("error"):  # keep it queued on failure so the next loop retries (queue is capped at 200)
                q["sent"] = True


_BOTNAME = []


def BOTNAME():
    if not _BOTNAME:
        try:
            _BOTNAME.append(api("getMe")["username"])
        except Exception:
            _BOTNAME.append("bot")
    return _BOTNAME[0]


def maybe_digest(s, g, t=None):
    t = t or now()
    day = time.strftime("%Y-%m-%d", time.gmtime(t))
    if time.gmtime(t).tm_hour < DIGEST_HOUR or s["digest_day"] == day or not g.get("fng"):
        return
    s["digest_day"] = day
    txt = digest_text(g)
    if CHANNEL:
        send(CHANNEL, txt + "\n\nLive alerts in private chat: @%s" % BOTNAME())
    for u in s["users"].values():
        if active(u, t):
            send(u["chat"], txt)


# ---------- commands ----------
def invoice_link():
    return api("createInvoiceLink", title="%s alerts, 30 days" % BRAND,
               description="Instant data alerts: stablecoin depegs, funding spikes, Fear & Greed changes, daily digest. Renews monthly; cancel any time in Telegram Settings > Subscriptions.",
               payload="sub30", currency="XTR", prices=[{"label": "30 days", "amount": PRICE}],
               subscription_period=MONTH)


WELCOME = ("%s sends data alerts for crypto markets the moment they fire: stablecoin depegs, extreme perp funding, "
           "Fear & Greed zone changes, plus a daily digest.\n\n/trial  free %d days\n/subscribe  %d Stars per 30 days\n/status  your access\n"
           "/stop  mute alerts\n/paysupport  payment help\n/terms\n\n%s")


def handle_message(s, m, t=None):
    t = t or now()
    chat = m["chat"]["id"]
    uid = str((m.get("from") or {}).get("id", chat))
    if m["chat"].get("type") != "private":
        return
    u = s["users"].setdefault(uid, {"chat": chat, "until": 0, "trial": False, "joined": t})
    sp = m.get("successful_payment")
    if sp:
        charge = sp.get("telegram_payment_charge_id")
        if charge and charge in u.setdefault("charges", []):
            return  # Telegram redelivered an update we already booked (e.g. crash before save)
        if charge:
            u["charges"] = (u["charges"] + [charge])[-12:]
        exp = sp.get("subscription_expiration_date") or t + MONTH
        u["until"] = max(u.get("until", 0), int(exp))
        u["muted"] = False
        u["paid_n"] = u.get("paid_n", 0) + 1
        s["stats"]["stars"] = s["stats"].get("stars", 0) + int(sp.get("total_amount", 0))
        os.makedirs(DIR, exist_ok=True)
        with open(LEDGER_F, "a") as f:
            f.write(json.dumps({"t": t, "user": uid, "stars": sp.get("total_amount"), "charge": sp.get("telegram_payment_charge_id"),
                                "first": sp.get("is_first_recurring"), "recurring": sp.get("is_recurring")}) + "\n")
        send(chat, "Thank you. Alerts are on until %s UTC. Cancel renewal any time in Telegram Settings > Subscriptions." %
             time.strftime("%Y-%m-%d", time.gmtime(u["until"])))
        if ADMIN:
            send(ADMIN, "Payment: %s Stars (total %s)" % (sp.get("total_amount"), s["stats"]["stars"]))
        return
    cmd = (m.get("text") or "").strip().split()[:1]
    cmd = cmd[0].split("@")[0].lower() if cmd else ""
    if cmd in ("/start", "/help"):
        send(chat, WELCOME % (BRAND, TRIAL_DAYS, PRICE, DISCLAIMER))
    elif cmd == "/trial":
        if u["trial"]:
            send(chat, "The free trial was already used. /subscribe to continue.")
        else:
            u["trial"] = True
            u["muted"] = False
            u["until"] = max(u.get("until", 0), t + TRIAL_DAYS * 86400)
            send(chat, "Trial on for %d days. You will get alerts here as they fire. /subscribe to keep them." % TRIAL_DAYS)
    elif cmd == "/subscribe":
        try:
            link = invoice_link()
            send(chat, "%d Stars per 30 days, renews monthly.\nPay here: %s" % (PRICE, link))
        except RuntimeError as e:
            send(chat, "Payment link failed, try again later.")
            if ADMIN:
                send(ADMIN, "invoice error: %s" % e)
    elif cmd == "/status":
        if u.get("until", 0) > t:
            send(chat, "Access until %s UTC. Alerts %s." % (time.strftime("%Y-%m-%d %H:%M", time.gmtime(u["until"])),
                                                           "muted (/start to read help, /trial or pay to unmute)" if u.get("muted") else "on"))
        else:
            send(chat, "No active access. /trial or /subscribe.")
    elif cmd == "/stop":
        u["muted"] = True
        send(chat, "Alerts muted. Paid renewal is cancelled in Telegram Settings > Subscriptions. /subscribe unmutes.")
    elif cmd == "/paysupport":
        send(chat, "Payments are in Telegram Stars. For a refund or payment problem reply here with your question; we answer within 2 days. Refund for a month with no alert delivered is granted.")
        if ADMIN:
            send(ADMIN, "paysupport from user %s" % uid)
    elif cmd == "/terms":
        send(chat, "%s alerts are automated data notices from public sources. %s Not an offer, advice or recommendation. No guarantee of delivery or accuracy. Subscription renews every 30 days until you cancel in Telegram Settings > Subscriptions." % (BRAND, DISCLAIMER))
    elif cmd == "/stats" and uid == ADMIN:
        act = sum(1 for x in s["users"].values() if active(x, t))
        paid = sum(1 for x in s["users"].values() if x.get("paid_n"))
        send(chat, "users %d, active %d, ever paid %d, stars %d, alerts sent %d" % (
            len(s["users"]), act, paid, s["stats"].get("stars", 0), s["stats"].get("alerts_sent", 0)))
    elif cmd.startswith("/"):
        send(chat, "Unknown command. /start")


def handle_update(s, up, t=None):
    if "pre_checkout_query" in up:
        q = up["pre_checkout_query"]
        try:
            api("answerPreCheckoutQuery", pre_checkout_query_id=q["id"], ok=True)
        except RuntimeError as e:
            print("precheckout: %s" % e)
    elif "message" in up:
        handle_message(s, up["message"], t)


# ---------- main loop ----------
def acquire_lock():
    os.makedirs(DIR, exist_ok=True)
    try:
        with open(LOCK_F) as f:
            pid = int(f.read().strip() or 0)
        if pid and pid != os.getpid():
            os.kill(pid, 0)
            return False
    except (FileNotFoundError, ValueError, ProcessLookupError):
        pass
    except PermissionError:
        return False
    with open(LOCK_F, "w") as f:
        f.write(str(os.getpid()))
    return True


def main():
    if not TOKEN:
        print("TELEGRAM_BOT_TOKEN not set")
        return 2
    if not acquire_lock():
        print("already running")
        return 0
    s = load()
    last_poll = 0
    g = {}
    while True:
        try:
            with open(LOCK_F) as f:
                if int(f.read().strip() or 0) != os.getpid():
                    return 0  # someone else took the lock
            for up in api("getUpdates", offset=s["offset"], timeout=25, allowed_updates=["message", "pre_checkout_query"]):
                s["offset"] = up["update_id"] + 1
                handle_update(s, up)
            t = now()
            if t - last_poll >= 300:
                last_poll = t
                g = fetch_all()
                deliver(s, run_detectors(g, s), t)
                maybe_digest(s, g, t)
            free_channel_flush(s, t)
            save(s)
        except Exception as e:  # keep running; the watchdog restarts us if we die
            print("loop error: %s" % str(e)[:160])
            time.sleep(10)


if __name__ == "__main__":
    sys.exit(main())
