#!/usr/bin/env python3
"""Agent Data Desk Telegram alert bot (stdlib only, runs on the Synology NAS next to the pay server).

Started and kept alive by pay_tick.py when TELEGRAM_BOT_TOKEN is set. One long-running process, one lock file.
  * Subscribers pay in Telegram Stars (monthly subscription, Telegram's own rule for digital goods) and get
    data alerts in a private chat: stablecoin depegs, extreme perp funding, Fear & Greed zone changes, and a daily digest.
  * Optional free channel (TG_FREE_CHANNEL=@name or -100id): same alerts after a delay + the daily digest, as a teaser.
  * Free for everyone: a token check. In a group, "/check <address>" or a message that is only an address; in any other
    chat "@bot <address>" (inline mode). The answer comes from our own pay server on this machine (/check, same limits).
  * For subscribers: /watch <wallet> re-reads the wallet's loans every hour and warns when a liquidation comes closer.
  * It never writes to a chat first: groups add it themselves, and it only answers there.
  * Data only, never advice. State is one JSON file. Stored about a user: ids, expiry and the wallets they asked us
    to watch (/unwatch deletes them).
Env: TELEGRAM_BOT_TOKEN (required), TG_FREE_CHANNEL, TG_ADMIN_ID (gets /stats and error pings), TG_PRICE_STARS (default 150),
TG_FREE_DELAY_MIN (60), TG_TRIAL_DAYS (3), TG_BOT_DIR (state dir).
"""
import hashlib
import json
import os
import queue
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(" \t\r\n'\"")      # pasted by hand: a stray space or quote must not break it


def log(text):
    """Everything this program writes goes through here: an error text can hold the whole address, and the token is part of that."""
    print(re.sub(r"\d{5,}:[A-Za-z0-9_-]{8,}", "***", (str(text).replace(TOKEN, "***") if len(TOKEN) > 8 else str(text))), flush=True)


DIR = os.environ.get("TG_BOT_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "telegram-bot")
STATE_F = os.path.join(DIR, "state.json")
STATUS_F = os.path.join(DIR, "status.json")      # counts only, read by the pay server for /health and the link on /check
LOCK_F = os.path.join(DIR, "bot.lock")
LEDGER_F = os.path.join(DIR, "payments.jsonl")
CHANNEL = os.environ.get("TG_FREE_CHANNEL", "")
ADMIN = os.environ.get("TG_ADMIN_ID", "").strip()
SUPPORT_MAIL = "claude.patriot489@passinbox.com"     # the public support address of the pay server's legal pages
ASK_CHARS, ASK_DAYS, ASK_PER_USER, ASK_MAX = 1000, 90, 5, 500
PRICE = int(os.environ.get("TG_PRICE_STARS", "150"))
FREE_DELAY = int(os.environ.get("TG_FREE_DELAY_MIN", "60")) * 60
PAID = os.environ.get("TG_PAID", "1") != "0"   # owner approved charging 150 Stars/30d on 2026-12-22 18:47 UTC; TG_PAID=0 switches it off
REF_DAYS = int(os.environ.get("TG_REF_DAYS", "3"))     # bonus days for both sides when an invited person starts a trial
REF_MAX = 10                                          # invites that earn the inviter days (30 days at most)
IGNORE = {x for x in ([os.environ.get("TG_ADMIN_ID", "")] + os.environ.get("TG_TEST_IDS", "").replace(" ", "").split(",")) if x}   # owner and test accounts: not counted as customers
REPORT_PRICE = int(os.environ.get("TG_REPORT_STARS", "40"))   # one-off full token report, ~USD 0.52 to us; costs us about nothing per read
REPORT_CHAINS = {"bnb": True, "sui": True}   # where our check passed its accuracy test; every answer of the server updates this (accuracy_tested)
REPORT_KEY = __import__("hashlib").sha256(("tgfull:" + TOKEN).encode()).hexdigest()   # shared secret with the pay server on this NAS
TRIAL_DAYS = int(os.environ.get("TG_TRIAL_DAYS", "3"))
MONTH = 2592000  # the only subscription period Telegram allows (30 days)
DIGEST_HOUR = 7  # UTC
RENEW_GRACE = 6 * 3600  # a renewal can be booked a little after the old period ends: wait before saying it was not renewed
DISCLAIMER = "Data alerts, not financial advice. Source data can be wrong or late."
BRAND = "Agent Data Desk"
DESK = os.environ.get("TG_DESK_URL") or "http://127.0.0.1:%s" % os.environ.get("PORT", "8402")
GROUP_HOURLY = 20        # answers per chat per hour, so the bot can never flood a group
REPEAT_SEC = 600         # the same bare address is answered once per 10 minutes per chat
WATCH_EVERY = 3600
WATCH_PER_USER = 2
WATCH_TOTAL = int(os.environ.get("TG_WATCH_TOTAL", "40"))   # each reading costs the NAS about 100 chain reads
WATCH_LEVELS = (20.0, 10.0, 5.0)                            # percent of price fall left; assumptions, stated in /watch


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
    for k, v in (("offset", 0), ("users", {}), ("cool", {}), ("queue", []), ("fng", ""), ("digest_day", ""), ("stats", {}), ("groups", {}), ("orders", {}), ("asks", {}), ("ask_n", 0)):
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
            log("fetch %s failed: %s" % (name, str(e)[:80]))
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
_ME = {}
with open(os.path.abspath(__file__), "rb") as _f:
    _BUILD = hashlib.sha256(_f.read()).hexdigest()[:12]     # which version runs, compare with TG_SHA256 in pay_tick.py


def cust(s):
    """People who talked to the bot in private, without the owner and test accounts. Counts only; ids never leave the state file."""
    return sum(1 for k in s["users"] if k not in IGNORE)


def write_status(s, error=""):
    """What the owner can see from outside: is the bot alive, how much is it used. No ids, no addresses, no payments."""
    if not _ME:
        try:
            _ME.update(api("getMe"))
        except Exception:  # noqa: BLE001
            pass
    st = s["stats"]
    d = {"t": now(), "username": _ME.get("username"), "inline": bool(_ME.get("supports_inline_queries")), "groups": len(s["groups"]),
         "checks": st.get("checks", 0), "inline_checks": st.get("inline", 0), "chats": len(s["users"]),
         "build": _BUILD, "paid": PAID,
         "customers": cust(s), "trials": sum(1 for k, u in s["users"].items() if k not in IGNORE and u.get("trial")),
         "subscribers": sum(1 for k, u in s["users"].items() if k not in IGNORE and u.get("paid_n")),
         "subscribers_active": sum(1 for k, u in s["users"].items() if k not in IGNORE and u.get("paid_n") and active(u)),
         "reports": st.get("reports", 0), "refunds": st.get("refunds", 0), "report_errors": st.get("report_errors", 0),
         "questions_open": sum(1 for a in s.get("asks", {}).values() if a["uid"] not in IGNORE),
         "error": "conflict" if "onflict" in error else "error" if error else ""}
    with open(STATUS_F + ".tmp", "w") as f:
        json.dump(d, f)
    os.replace(STATUS_F + ".tmp", STATUS_F)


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


def renewal_link():
    """The payment link, or None when Telegram does not give one now, so that the next round tries again."""
    try:
        return invoice_link()
    except RuntimeError as e:
        log("renewal link: %s" % e)
        return None


def lifecycle(s, t=None):
    """Messages to people who asked for access themselves (/trial or paid): trial ending, access ended, weekly recap.
    Each goes out once per period, so nobody gets nagged. Never to groups or people who never started a private chat."""
    t = t or now()
    link = None
    for uid, u in s["users"].items():
        if u.get("muted") or not u.get("until"):
            continue
        left = u["until"] - t
        if 0 < left <= 86400 and not u.get("paid_n") and u.get("ending_for") != u["until"]:
            link = link or renewal_link()
            if link is None:
                continue
            u["ending_for"] = u["until"]
            if link:
                send(u["chat"], "Your free %s access ends within a day. To keep the alerts and wallet warnings: %d Stars per 30 days, renews monthly, cancel any time.\n%s" % (BRAND, PRICE, link))
        elif left <= (-RENEW_GRACE if u.get("paid_n") else 0) and u.get("ended_for") != u["until"]:
            link = link or renewal_link()
            if link is None:
                continue
            u["ended_for"] = u["until"]
            send(u["chat"], ("Your subscription was not renewed, so alerts stopped." if u.get("paid_n") else "Your free access has ended, so alerts stopped.") +
                 (" Restart any time: %d Stars per 30 days.\n%s" % (PRICE, link) if link else " Paid alerts open soon."))
            s["stats"]["lapsed"] = s["stats"].get("lapsed", 0) + 1
        elif left > 0 and t - u.get("recap", u.get("joined", t)) >= 7 * 86400:
            u["recap"] = t
            week = [q for q in s["queue"] if q["t"] > t - 7 * 86400]
            if week:
                body = "%d alerts in the last 7 days. Latest:\n- %s" % (len(week), "\n- ".join(q["text"].split("\n")[0][:140] for q in week[-3:]))
            else:
                body = "A quiet week: no depeg, funding spike or Fear & Greed change crossed our thresholds. Silence means nothing to report, the checks kept running every 5 minutes."
            send(u["chat"], "Weekly note from %s.\n%s\n\n%s" % (BRAND, body, DISCLAIMER))


# ---------- free token check ----------
POOL = ThreadPoolExecutor(2)
DONE = queue.Queue()     # finished wallet readings; only the main loop touches the state
_ANSWERED = {}           # chat -> [times]; memory only
_REPEATS = {}            # (chat, token) -> time; memory only
_B58 = r"[1-9A-HJ-NP-Za-km-z]{32,44}"
TOKEN_RE = re.compile(r"(?<![0-9A-Za-z])(0x[0-9a-fA-F]{1,64}::[A-Za-z]\w{0,60}::[A-Za-z]\w{0,60}|0x[0-9a-fA-F]{40}|[EU]Q[A-Za-z0-9_-]{46}|%s)(?![0-9A-Za-z:_-])" % _B58)
MARK = {"AVOID": "\U0001F534", "CAUTION": "\U0001F7E0", "THIN_POOL": "\U0001F7E0", "NO_MATERIAL_RED_FLAGS_DETECTED": "\U0001F7E2"}


def desk(path, who, form=None):
    """Ask our own server on this machine. `who` keeps the free limits per chat. Returns (status, dict)."""
    data = urllib.parse.urlencode(form).encode() if form else None
    req = urllib.request.Request(DESK + path, data=data, headers={"User-Agent": "desk-telegram/1.0", "X-Real-IP": who})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:
            return e.code, {}
    except Exception:
        return 0, {}


def token_check(token, who):
    code, d = desk("/check?" + urllib.parse.urlencode({"token": token, "chain": "auto", "format": "json", "src": "telegram"}), who)
    if code == 200 and isinstance(d.get("accuracy_tested"), bool) and d.get("chain"):
        REPORT_CHAINS[str(d["chain"])] = d["accuracy_tested"]
    return code, d


def report_open(chain):
    return bool(REPORT_CHAINS.get(str(chain)))


def check_text(d):
    """The answer in a chat. The symbol is text from a stranger's contract: strip all that could become a link or a mention."""
    sym = re.sub(r"[^A-Za-z0-9$_+-]", "", str(d.get("symbol") or ""))[:16]
    lines = ["%s %s on %s: %s" % (MARK.get(d["decision"], "\u26AA"), sym or d["token"][:10] + "...", d["chain"], d["label"])]
    if d["decision"] in ("NO_CONTRACT", "THIN_POOL"):
        lines.append(d["meaning"])
    elif d.get("reason") and d["reason"] != "no material red flags in the checks run":
        why = d["reason"].replace("no material red flags in the checks run; context: ", "").replace("_", " ")
        lines.append(why[:1].upper() + why[1:] + ".")
    if d["decision"] != "NO_CONTRACT":
        lines.append(d.get("trade") or "We did not simulate a sale of this token.")
        if d.get("accuracy_note"):                       # the server knows per chain what our check has and has not shown
            lines.append(str(d["accuracy_note"])[:200])
        elif not report_open(d.get("chain")):
            lines.append("We have not yet compared our results on this chain with other tools, so treat this one as untested.")
    lines.append("Automatic check, not advice and not a safety guarantee.")
    return "\n".join(lines)


def check_buttons(d):
    rep = "rep-%s-%s" % (d.get("chain"), d.get("token"))
    rows = [[{"text": "Full report, %d Stars" % REPORT_PRICE, "url": "https://t.me/%s?start=%s" % (BOTNAME(), rep)}]] if (
        PAID and report_open(d.get("chain")) and re.fullmatch(r"[A-Za-z0-9_-]{8,64}", rep) and d.get("decision") not in ("NO_CONTRACT", "INSUFFICIENT_DATA")) else []
    return {"inline_keyboard": [[{"text": "Open the check", "url": d["url"] + "?src=telegram"}]] + rows + [
                                [{"text": "Alerts for coins and loans", "url": "https://t.me/%s?start=check" % BOTNAME()}],
                                [{"text": "Share this free checker", "url": "https://t.me/share/url?url=%s&text=%s" % (
                                    urllib.parse.quote("https://t.me/%s" % BOTNAME(), safe=""), urllib.parse.quote("Free token and pool check in Telegram", safe=""))}]]}


def allow_answer(chat, token, asked, t):
    """Flood guard. asked = someone used /check, so a repeat is wanted."""
    hits = [x for x in _ANSWERED.get(chat, []) if x > t - 3600]
    if len(hits) >= GROUP_HOURLY or (not asked and _REPEATS.get((chat, token), 0) > t - REPEAT_SEC):
        return False
    if len(_REPEATS) > 5000:
        _REPEATS.clear()
        _ANSWERED.clear()
    _ANSWERED[chat] = hits + [t]
    _REPEATS[(chat, token)] = t
    return True


def answer_check(chat, msg_id, token, asked, private):
    code, d = token_check(token, "tg-%s" % chat)
    if code != 200 or "decision" not in d:
        if asked:
            send(chat, d.get("error") or "The check is not available right now. Try again in a few minutes.", reply_to_message_id=msg_id)
        return
    if d["decision"] == "NO_CONTRACT" and not asked:
        return                                   # someone shared a wallet address: nothing to say in a group
    txt = check_text(d)
    if private and d["decision"] == "NO_CONTRACT" and re.fullmatch(r"0x[0-9a-fA-F]{40}", token):
        txt += "\nIs this a wallet with a loan? /watch %s" % token
    send(chat, txt, reply_to_message_id=msg_id, allow_sending_without_reply=True, reply_markup=check_buttons(d))


def answer_inline(qid, uid, token):
    code, d = token_check(token, "tg-u%s" % uid)
    if code != 200 or "decision" not in d:
        return
    try:
        api("answerInlineQuery", inline_query_id=qid, cache_time=300, results=[
            {"type": "article", "id": "1", "title": check_text(d).split("\n")[0], "description": d.get("reason") or d["meaning"],
             "input_message_content": {"message_text": check_text(d), "link_preview_options": {"is_disabled": True}},
             "reply_markup": check_buttons(d)}])
    except RuntimeError as e:                    # Telegram forgets a query after some seconds; the result is cached for the next one
        log("inline: %s" % e)


def handle_check(s, m, t):
    """True when the message was a token check."""
    text = (m.get("text") or "").strip()
    private = m["chat"].get("type") == "private"
    cmd = text.split()[0].lower() if text else ""
    name, _, at = cmd.partition("@")
    if at and at != BOTNAME().lower():
        return False
    asked = name == "/check"
    hit = TOKEN_RE.search(text)
    chat = m["chat"]["id"]
    if asked and not hit:
        send(chat, "Send /check with a token address. Works for Base, Ethereum, Robinhood Chain, Arbitrum, Solana, Sui and more.")
        return True
    if not hit or (not asked and hit.group(0) != text):
        return False
    if allow_answer(chat, hit.group(0), asked or private, t):
        s["stats"]["checks"] = s["stats"].get("checks", 0) + 1
        POOL.submit(answer_check, chat, m.get("message_id"), hit.group(0), asked or private, private)
    return True


# ---------- wallet watch ----------
def watch_level(d):
    """0 = more than 20% of price fall left, 1 to 3 = 20, 10, 5% or less, 3 also when a loan can be liquidated now. None = no verdict."""
    if d.get("liquidatable_now"):
        return 3
    f = d.get("fall_pct")
    if f is None:
        return None if d.get("partial") else 0
    lvl = sum(1 for x in WATCH_LEVELS if f <= x)
    return lvl if lvl or not d.get("partial") else None


def watch_text(addr, d):
    short = addr[:6] + "..." + addr[-4:]
    if d.get("liquidatable_now"):
        return "Wallet %s: a loan can be liquidated right now on %s." % (short, ", ".join(d["liquidatable_now"]))
    if d.get("fall_pct") is None:
        return "Wallet %s: %s." % (short, "some lenders did not answer, no complete reading yet" if d.get("partial") else
                                   "no loan found that a fall in crypto prices would liquidate")
    return "Wallet %s: if crypto prices fall about %.1f%%, liquidation can start (%s)." % (short, d["fall_pct"], d["where"])


WATCH_NOTE = ("Read about once an hour from Aave, Compound, Moonwell and the larger Morpho markets. Prices can move faster than that, "
              "so do not rely on this alone.")


def read_wallet(uid, addr):
    code, d = desk("/check/wallet", "tg-watch", {"address": addr, "format": "json"})
    DONE.put((uid, addr, d if code == 200 and "label" in d else None))


def watch_schedule(s, t):
    """Start at most one due reading per round."""
    for uid, u in s["users"].items():
        if u.get("watch") and not active(u, t) and not u.get("watch_off"):
            u["watch_off"] = True
            send(u["chat"], "Wallet watch is paused: %s /subscribe turns it on again." % (
                "alerts are muted." if u.get("until", 0) > t else "your access has ended."))
    due = [(w["t"], uid, w) for uid, u in s["users"].items() if active(u, t) for w in u.get("watch", []) if w["t"] <= t - WATCH_EVERY]
    if due:
        _, uid, w = min(due, key=lambda x: x[0])
        w["t"] = t
        POOL.submit(read_wallet, uid, w["a"])


def watch_result(s, uid, addr, d, t):
    u = s["users"].get(uid) or {}
    w = next((x for x in u.get("watch", []) if x["a"] == addr), None)
    if not w or not active(u, t):
        return
    u.pop("watch_off", None)
    lvl = watch_level(d) if d else None
    if lvl is None:
        w["miss"] = w.get("miss", 0) + 1
        if w["miss"] == 3:
            send(u["chat"], "I could not fully read wallet %s...%s for about 3 hours, so I cannot warn you about it now. I keep trying." % (addr[:6], addr[-4:]))
        return
    missed, w["miss"] = w.get("miss", 0) >= 3, 0
    old = w.get("lvl")
    if old is not None and lvl < old and not d.get("liquidatable_now") and d.get("fall_pct") is not None and d["fall_pct"] <= WATCH_LEVELS[old - 1] + 2:
        lvl = old                                # just above the line: no back and forth
    if old is None or missed:
        send(u["chat"], "%s\n\n%s\n%s" % (watch_text(addr, d), WATCH_NOTE, DISCLAIMER))
    elif lvl > old or (lvl >= 2 and t - w.get("said", 0) >= 86400):
        send(u["chat"], "LOAN WARNING: %s\n\n%s" % (watch_text(addr, d), DISCLAIMER))
        s["stats"]["loan_warnings"] = s["stats"].get("loan_warnings", 0) + 1
    elif lvl < old and old >= 2:
        send(u["chat"], "More room again. %s" % watch_text(addr, d))
    else:
        w["lvl"] = lvl
        return
    w["lvl"], w["said"] = lvl, t


def watch_command(s, u, chat, cmd, arg, t):
    ws = u.setdefault("watch", [])
    addr = arg.lower()
    if cmd == "/wallets":
        send(chat, "Watching: %s. /unwatch stops and deletes them." % ", ".join(w["a"] for w in ws) if ws else "No wallet watched. /watch 0x... starts.")
    elif cmd == "/unwatch":
        u["watch"] = [w for w in ws if addr and w["a"] != addr]
        send(chat, "Deleted. Still watching %d wallet(s)." % len(u["watch"]))
    elif not re.fullmatch(r"0x[0-9a-f]{40}", addr):
        send(chat, "Send /watch and the public address of a wallet with a DeFi loan (0x...). I warn you when a price fall of 20%, 10% or 5% "
                   "would be enough to start a liquidation. " + WATCH_NOTE + " Never share a private key or seed phrase.")
    elif not active(u, t):
        send(chat, "Wallet watch is part of the alerts: /trial (%d days free) or /subscribe." % TRIAL_DAYS)
    elif any(w["a"] == addr for w in ws):
        send(chat, "I already watch that wallet.")
    elif len(ws) >= WATCH_PER_USER:
        send(chat, "You can watch %d wallets. /unwatch 0x... removes one." % WATCH_PER_USER)
    elif sum(len(x.get("watch", [])) for x in s["users"].values()) >= WATCH_TOTAL:
        send(chat, "All places for wallet watch are taken right now. The free check is at /check/wallet on our site.")
    else:
        ws.append({"a": addr, "t": t})
        send(chat, "Watching. The first reading follows in a minute or two. I store this address to do it; /unwatch deletes it.")
        POOL.submit(read_wallet, str(chat), addr)


# ---------- commands ----------
def invoice_link():
    if not PAID:
        return ""
    return api("createInvoiceLink", title="%s alerts, 30 days" % BRAND,
               description="Instant data alerts: stablecoin depegs, funding spikes, Fear & Greed changes, wallet loan warnings, daily digest. Renews monthly; cancel any time in Telegram Settings > Subscriptions.",
               payload="sub30", currency="XTR", prices=[{"label": "30 days", "amount": PRICE}],
               subscription_period=MONTH)


WELCOME = ("%s sends data alerts for crypto markets the moment they fire: stablecoin depegs, extreme perp funding, "
           "Fear & Greed zone changes, plus a daily digest. It can also watch a wallet and warn when its loan comes close to liquidation.\n\n"
           "Free, also in groups: /check and a token address. In any chat: type the bot's name and an address.\n\n/watch  loan warnings for a wallet\n/trial  free %d days\n/subscribe  %d Stars per 30 days\n/status  your access\n"
           "/stop  mute alerts\n/paysupport  payment help\n/terms\n\n%s")


def uid_int(uid):
    try:
        return int(uid)
    except ValueError:
        return None


def report_invoice(chat, chain, token):
    """One-off purchase in Stars: the full answer of our paid token verdict (reasons per dimension, liquidity, what was not checked)."""
    return api("sendInvoice", chat_id=chat, title="Full token report", description="Reasons for each of the four levels, liquidity in USD, trade test, "
               "what was NOT checked, sources. One report for %s on %s. Data, not advice." % (token[:10] + "...", chain),
               payload="rep:%s:%s" % (chain, token), provider_token="", currency="XTR", prices=[{"label": "Full report", "amount": REPORT_PRICE}])


def report_text(v, trade=None):
    a = v.get("answer") or {}
    sym = re.sub(r"[^A-Za-z0-9$_+-]", "", str(a.get("symbol") or ""))[:16]
    lines = ["Full report %s on %s: %s (confidence %s)" % (sym or "token", (v.get("query") or {}).get("chain"), a.get("decision"), a.get("confidence")),
             str(a.get("reason") or "")[:400], ""]
    for k, dd in (v.get("dimensions") or {}).items():
        if dd.get("level") != "n/a":
            lines.append("%s: %s. %s" % (k, dd.get("level"), str(dd.get("why") or "")[:200]))
    f = v.get("factors") or {}
    if f.get("pool_depth_usd") is not None:
        lines.append("Pool depth: about $%s" % format(int(f["pool_depth_usd"]), ","))
    if trade:
        lines.append("Trade test: %s" % str(trade)[:300])
    if f.get("flags"):
        lines.append("Flags: %s" % ", ".join(str(x) for x in f["flags"])[:300])
    lines.append("")
    lines.append("Not checked: " + "; ".join(str(x) for x in (v.get("not_checked") or []))[:500])
    lines.append("Automatic on-chain screen, not advice and not a safety guarantee. " + DISCLAIMER)
    return "\n".join(lines)[:3900]


REP_DONE = queue.Queue()   # outcomes of report orders; only the main loop touches the state
_REP_BUSY = set()          # charges a worker is on right now (memory only)


def deliver_report(order):
    """Worker thread: gives the buyer the report or the Stars back. Never touches the state; the outcome goes to REP_DONE."""
    charge, chat = order["charge"], order["chat"]
    out = "refunded"
    try:
        _, chain, token = order["payload"].split(":", 2)
        req = urllib.request.Request(DESK + "/internal/tg-full?" + urllib.parse.urlencode({"token": token, "chain": chain}),
                                     headers={"User-Agent": "desk-telegram/1.0", "X-Desk-Key": REPORT_KEY})
        with urllib.request.urlopen(req, timeout=90) as r:
            v = json.loads(r.read().decode())
        decision = (v.get("answer") or {}).get("decision")
        if decision and decision != "INSUFFICIENT_DATA":
            code, free = token_check(token, "tg-%s" % chat)
            trade = free.get("trade") if code == 200 else None
            if not send(chat, report_text(v, trade)).get("error"):
                send(chat, "Want this kind of warning before it happens? /trial gives %d days of alerts free." % TRIAL_DAYS)
                out = "delivered"
            else:
                why = "Telegram refused the report"
        else:
            why = "we could not read enough about this token to judge it"
    except Exception as e:  # noqa: BLE001 - whatever failed, the buyer must not pay for nothing
        why = "we could not read this token right now"
    if out != "delivered":
        try:
            api("refundStarPayment", user_id=int(order["uid"]), telegram_payment_charge_id=charge)
            send(chat, "Your %d Stars were refunded: %s." % (REPORT_PRICE, why))
        except Exception as e2:  # noqa: BLE001
            out = "refund_failed"
            send(chat, "We could not deliver the report and the automatic refund failed. Write /paysupport.")
            if ADMIN:
                send(ADMIN, "REFUND FAILED %s: %s" % (charge, str(e2)[:120]))
    REP_DONE.put((charge, out, str(order.get("uid"))))


def report_orders(s, t):
    """Main loop: book finished orders, and (re)start open ones, e.g. after the bot was restarted between payment and delivery."""
    while not REP_DONE.empty():
        charge, out, who = REP_DONE.get()
        _REP_BUSY.discard(charge)
        k = {"delivered": "reports", "refunded": "refunds"}.get(out, "report_errors")
        if who not in IGNORE:
            s["stats"][k] = s["stats"].get(k, 0) + 1
        s["orders"].pop(charge, None)       # a failed refund is also closed: the admin was told and retrying would not help
    for charge, o in list(s["orders"].items()):
        if charge in _REP_BUSY or o.get("started", 0) > t - 600:
            continue
        o["started"] = t
        _REP_BUSY.add(charge)
        POOL.submit(deliver_report, dict(o, charge=charge))


# ---------- questions people type to the bot ----------
def ask_store(s, uid, chat, m, t):
    """Keep a private message that is no command and no token check. The text stays in the state file on this machine; outside only a count shows."""
    text = " ".join((m.get("text") or m.get("caption") or "").split())[:ASK_CHARS]
    if not text:
        if any(k in m for k in ("photo", "document", "voice", "video", "sticker")):
            send(chat, "I can only read text. Send a token address for a free check, or type your question.")
        return
    s["asks"] = {k: a for k, a in s["asks"].items() if a["t"] > t - ASK_DAYS * 86400}
    if sum(1 for a in s["asks"].values() if a["uid"] == uid) >= ASK_PER_USER or len(s["asks"]) >= ASK_MAX:
        send(chat, "We already have several open questions, so this one was not saved. Please mail %s and include your Telegram id %s." % (SUPPORT_MAIL, uid))
        return
    s["ask_n"] += 1
    n = str(s["ask_n"])
    s["asks"][n] = {"uid": uid, "chat": chat, "t": t, "text": text}
    send(chat, "Saved as question %s. If you need an answer, for example about a payment, mail %s with this number; we answer mail within 2 days. For a token check send its contract address." % (n, SUPPORT_MAIL))
    if ADMIN:
        send(ADMIN, "Question %s: %s\n\n/answer %s your text, or /done %s" % (n, text, n, n))


def ask_admin(s, chat, cmd, text):
    """Only for the owner's own account (TG_ADMIN_ID): /open lists, /answer N text replies to the person, /done N closes without a reply."""
    parts = text.split(None, 2)
    if cmd == "/open":
        rows = ["%s (%s): %s" % (n, time.strftime("%d %b", time.gmtime(a["t"])), a["text"][:300]) for n, a in list(s["asks"].items())[:10]]
        send(chat, "%d open questions\n\n%s" % (len(s["asks"]), "\n\n".join(rows)))
        return
    a = s["asks"].get(parts[1]) if len(parts) > 1 else None
    if not a or (cmd == "/answer" and len(parts) < 3):
        send(chat, "Use /open, /answer 12 your text, or /done 12.")
        return
    if cmd == "/answer":
        r = send(a["chat"], "Answer to your question %s:\n%s" % (parts[1], parts[2]))
        if isinstance(r, dict) and r.get("error"):
            send(chat, "Not delivered, the question stays open: %s" % r["error"])
            return
    del s["asks"][parts[1]]
    send(chat, "Question %s closed." % parts[1])


def handle_message(s, m, t=None):
    t = t or now()
    chat = m["chat"]["id"]
    uid = str((m.get("from") or {}).get("id", chat))
    if (m.get("from") or {}).get("is_bot") or handle_check(s, m, t) or m["chat"].get("type") != "private":
        return
    known = uid in s["users"]
    u = s["users"].setdefault(uid, {"chat": chat, "until": 0, "trial": False, "joined": t})
    sp = m.get("successful_payment")
    if sp and str(sp.get("invoice_payload") or "").startswith("rep:"):
        charge = sp.get("telegram_payment_charge_id")
        if charge and charge in u.setdefault("charges", []):
            return
        if charge:
            u["charges"] = (u["charges"] + [charge])[-12:]
        s["stats"]["report_stars"] = s["stats"].get("report_stars", 0) + int(sp.get("total_amount", 0))
        s["orders"][charge or "x%s" % t] = {"uid": uid, "chat": chat, "payload": sp["invoice_payload"], "t": t}   # open until delivered or refunded
        os.makedirs(DIR, exist_ok=True)
        with open(LEDGER_F, "a") as f:
            f.write(json.dumps({"t": t, "user": uid, "stars": sp.get("total_amount"), "charge": charge, "report": True}) + "\n")
        report_orders(s, t)
        return
    if sp:
        charge = sp.get("telegram_payment_charge_id")
        if charge and charge in u.setdefault("charges", []):
            return  # Telegram redelivered an update we already booked (e.g. crash before save)
        if charge:
            u["charges"] = (u["charges"] + [charge])[-12:]
        exp = sp.get("subscription_expiration_date") or t + MONTH
        u["until"] = max(u.get("until", 0), int(exp))
        u["muted"] = False
        u["recap"] = t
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
    words = (m.get("text") or "").strip().split()
    cmd = words[0].split("@")[0].lower() if words else ""
    if cmd == "/start" and len(words) > 1 and words[1].startswith("ref_") and not known and words[1][4:] != uid and words[1][4:] in s["users"]:
        u["ref"] = words[1][4:]   # counts only once the invited person starts the trial
    if cmd == "/myid" and chat == uid_int(uid):
        send(chat, "Your Telegram id: %s" % uid)   # so the owner can be left out of the customer counts (TG_TEST_IDS)
    elif cmd == "/invite":
        send(chat, "Invite a friend: when they start their free trial through your link, you both get %d extra days (up to %d invites).\nhttps://t.me/%s?start=ref_%s" % (REF_DAYS, REF_MAX, BOTNAME(), uid))
    elif cmd == "/start" and len(words) > 1 and words[1].startswith("rep-") and PAID:
        parts = words[1].split("-", 2)
        if len(parts) == 3 and report_open(parts[1]) and re.fullmatch(r"[A-Za-z0-9_-]{8,64}", parts[2]):
            try:
                report_invoice(chat, parts[1], parts[2])
            except RuntimeError as e:
                send(chat, "Payment could not start, try again later.")
                if ADMIN:
                    send(ADMIN, "report invoice error: %s" % e)
        else:
            send(chat, "There is no full report for that link; we only sell it on chains where we tested our own results. Send /check and a token address for the free check.")
    elif cmd in ("/start", "/help"):
        send(chat, WELCOME % (BRAND, TRIAL_DAYS, PRICE, DISCLAIMER))
    elif cmd == "/trial":
        if u["trial"]:
            send(chat, "The free trial was already used. /subscribe to continue.")
        else:
            u["trial"] = True
            u["muted"] = False
            bonus = REF_DAYS if u.get("ref") in s["users"] else 0
            u["until"] = max(u.get("until", 0), t + (TRIAL_DAYS + bonus) * 86400)
            send(chat, "Trial on for %d days. You will get alerts here as they fire. /subscribe to keep them. /invite gives you a link that adds %d days for you and a friend." % (TRIAL_DAYS + bonus, REF_DAYS))
            r = s["users"].get(u.get("ref")) if bonus else None
            if r and r.get("refs", 0) < REF_MAX:
                r["refs"] = r.get("refs", 0) + 1
                r["until"] = max(r.get("until", 0), t) + REF_DAYS * 86400
                s["stats"]["referrals"] = s["stats"].get("referrals", 0) + 1
                send(r["chat"], "A friend started a trial through your link: +%d days on your access." % REF_DAYS)
    elif cmd == "/subscribe":
        try:
            link = invoice_link()
            if not link:
                send(chat, "Paid alerts are not open yet. /trial gives %d days free, token checks stay free." % TRIAL_DAYS)
                return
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
        send(chat, "Alerts and wallet warnings muted. Paid renewal is cancelled in Telegram Settings > Subscriptions. /subscribe unmutes.")
    elif cmd in ("/watch", "/unwatch", "/wallets"):
        watch_command(s, u, chat, cmd, words[1] if len(words) > 1 else "", t)
    elif cmd == "/paysupport":
        send(chat, "Payments are in Telegram Stars. For a refund or payment problem mail %s and include your Telegram id %s; we answer within 2 days. "
                   "You can also type your question here and we save it. Refund for a month with no alert delivered is granted." % (SUPPORT_MAIL, uid))
        if ADMIN:
            send(ADMIN, "paysupport from user %s" % uid)
    elif cmd in ("/open", "/answer", "/done") and uid == ADMIN:
        ask_admin(s, chat, cmd, m["text"].strip())
    elif cmd == "/terms":
        send(chat, "%s alerts are automated data notices from public sources. %s Not an offer, advice or recommendation. No guarantee of delivery or accuracy. Subscription renews every 30 days until you cancel in Telegram Settings > Subscriptions." % (BRAND, DISCLAIMER))
    elif cmd == "/stats" and uid == ADMIN:
        act = sum(1 for x in s["users"].values() if active(x, t))
        paid = sum(1 for x in s["users"].values() if x.get("paid_n"))
        send(chat, "users %d, active %d, ever paid %d, stars %d, alerts sent %d, groups %d, checks %d, inline %d, loan warnings %d" % (
            len(s["users"]), act, paid, s["stats"].get("stars", 0), s["stats"].get("alerts_sent", 0), len(s["groups"]),
            s["stats"].get("checks", 0), s["stats"].get("inline", 0), s["stats"].get("loan_warnings", 0)))
    elif cmd.startswith("/"):
        send(chat, "Unknown command. /start")
    elif uid != ADMIN:
        ask_store(s, uid, chat, m, t)


def handle_update(s, up, t=None):
    if "pre_checkout_query" in up:
        q = up["pre_checkout_query"]
        what = str(q.get("invoice_payload") or "").split(":")
        try:
            if what[0] == "rep" and not report_open(what[1] if len(what) > 1 else ""):      # an old invoice of a chain that is closed now
                api("answerPreCheckoutQuery", pre_checkout_query_id=q["id"], ok=False, error_message="We no longer sell this report. The free check still works: send the token address.")
            else:
                api("answerPreCheckoutQuery", pre_checkout_query_id=q["id"], ok=True)
        except RuntimeError as e:
            log("precheckout: %s" % e)
    elif "inline_query" in up:
        q = up["inline_query"]
        hit = TOKEN_RE.fullmatch((q.get("query") or "").strip())
        if hit and allow_answer("u%s" % q["from"]["id"], hit.group(0), True, t or now()):
            s["stats"]["inline"] = s["stats"].get("inline", 0) + 1
            POOL.submit(answer_inline, q["id"], q["from"]["id"], hit.group(0))
    elif "my_chat_member" in up:                 # a group added or removed the bot
        c = up["my_chat_member"]
        if c["chat"].get("type") in ("group", "supergroup"):
            gid = str(c["chat"]["id"])
            if c["new_chat_member"]["status"] in ("member", "administrator"):
                if gid not in s["groups"]:
                    s["groups"][gid] = t or now()
                    send(c["chat"]["id"], "Thanks for adding me. Send /check and a token address, and I read the chain: who controls the token, "
                                          "is there liquidity, and on most chains what a simulated sale does. The check can miss traps.")
            else:
                s["groups"].pop(gid, None)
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
            with open("/proc/%d/cmdline" % pid, "rb") as f:      # after a reboot the number can belong to any program
                if b"tg_alert_bot" in f.read():
                    return False
    except (FileNotFoundError, ValueError, ProcessLookupError):
        pass
    except PermissionError:
        return False
    with open(LOCK_F, "w") as f:
        f.write(str(os.getpid()))
    return True


PROFILE = {   # what Telegram shows on the bot's profile, in its empty chat and in search
    "Name": {"name": "Token Check & Crypto Alerts"},
    "ShortDescription": {"short_description": "Free token and pool check, plus crypto alerts. AI-run. Data, not advice."},
    "Description": {"description": "Free token and pool check: send a contract address (or add me to a group and send /check and the address) and get a risk grade, the main reason and a liquidity read in seconds. "
                                   "The check can miss some traps.\n\n"
                                   "Optional alerts: stablecoin depegs, extreme funding, Fear & Greed changes and loan liquidation warnings. 3 days free, then 150 Stars per 30 days.\n\n"
                                   "Automatic data from public chains, not financial advice. AI-run service."},
}


def set_profile():
    """People searching Telegram for a token check should find the bot. Reads each text first and sets only what differs,
    because Telegram limits how often a name can change. A failed or refused call never stops the bot from starting."""
    for what, want in PROFILE.items():
        try:
            key = next(iter(want))
            have = api("getMy" + what)
            if isinstance(have, dict) and have.get(key) == want[key]:
                continue
            api("setMy" + what, **want)
        except Exception as e:  # noqa: BLE001
            log("profile %s: %s" % (what, str(e)[:100]))


def main():
    if not re.fullmatch(r"\d{5,}:[A-Za-z0-9_-]{8,}", TOKEN):
        log("TokenShapeError: TELEGRAM_BOT_TOKEN is missing or does not look like 123456:letters")      # /health shows the first word
        return 2
    if not acquire_lock():
        log("already running")
        return 0
    s = load()
    for o in s["orders"].values():
        o.pop("started", None)      # the bot was restarted: open orders are retried at once
    set_profile()
    try:
        api("setMyCommands", commands=[{"command": c, "description": d} for c, d in (
            ("check", "Check a token: /check and its address"), ("watch", "Loan warnings for a wallet"), ("trial", "Alerts free for %d days" % TRIAL_DAYS),
            ("subscribe", "Alerts, %d Stars per 30 days" % PRICE), ("status", "Your access"), ("unwatch", "Stop and delete watched wallets"),
            ("invite", "Invite a friend, both get free days"), ("stop", "Mute alerts"), ("help", "What this bot does"))])
    except Exception as e:  # noqa: BLE001
        log("setMyCommands: %s" % str(e)[:120])
    last_poll = 0
    g = {}
    while True:
        try:
            with open(LOCK_F) as f:
                if int(f.read().strip() or 0) != os.getpid():
                    return 0  # someone else took the lock
            for up in api("getUpdates", offset=s["offset"], timeout=25, allowed_updates=["message", "pre_checkout_query", "inline_query", "my_chat_member"]):
                s["offset"] = up["update_id"] + 1
                try:
                    handle_update(s, up)
                finally:
                    save(s)                      # the next getUpdates tells Telegram that this one is done, so it must be on disk
            t = now()
            if t - last_poll >= 300:
                last_poll = t
                g = fetch_all()
                deliver(s, run_detectors(g, s), t)
                maybe_digest(s, g, t)
            while not DONE.empty():
                watch_result(s, *DONE.get(), t)
            watch_schedule(s, t)
            free_channel_flush(s, t)
            report_orders(s, t)
            lifecycle(s, t)
            save(s)
            write_status(s)
        except Exception as e:  # keep running; the watchdog restarts us if we die
            log("loop error: %s" % str(e)[:160])
            try:
                write_status(s, str(e))
            except OSError:
                pass
            time.sleep(10)


if __name__ == "__main__":
    sys.exit(main())
