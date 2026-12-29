#!/usr/bin/env python3
"""Watchdog + automatic updater for the x402 pay server on the Synology NAS.

Separate from the trading bot on purpose: own folder, own Task Scheduler task, own update
file. Nothing here touches the trading bot, and the bot's updater never touches this.

Run by the DSM task "pay-server" every 5 minutes (10 also works) (as admin, the user the server runs as):
  * if the server does not answer on /health, (re)start it,
  * once a day (11:xx UTC) look for a new version in
    https://raw.githubusercontent.com/wdhens/trading-bot-nas/main/pay-server/latest.json.
    A new version is checked (sha256), then started on a spare port and tested
    (/health, /v1/feeds, an unpaid feed must answer 402 with a v2 PAYMENT-REQUIRED header).
    Only then is the live server switched over; if the new one does not come up, the
    previous file is put back and restarted.
  * once a day after 13:00 UTC, run the edge ledger (edge-ledger/ledger.py, pinned by sha256): signed
    point-in-time snapshots of free sources and a pre-registered NL day-ahead price forecast, written to
    ./edge-ledger/ (key.seed stays there; PUBKEY.txt is public). No payments, read-only fetches.
  * every run, if HOME_SOLAR_SOURCE is set in the task, run the home solar sender (home-sender/home_sender.py,
    pinned by sha256): one sample of this home's solar output; each closed 15-minute bucket goes as one signed,
    zone-level reading to this server's /contribute (beta feed /v1/home-solar). Its key stays in ./home-sender/.
  * once a day, if PUBLIC_BASE_URL is a public https URL, run Coinbase's listing check
    (`nas_pay_server.py --check`) and note the result.
A short status goes to pay-server-STATUS.txt in the same folder. Settings and keys come
only from the DSM task's environment and are never written anywhere.
Python 3.8+ stdlib only (DSM's own python3).
"""
import base64
import datetime as dt
import glob
import hashlib
import json
import os
import py_compile
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

D = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(D, "nas_pay_server.py")
STATE = os.path.join(D, "pay_state.json")
LOG = os.path.join(D, "server.log")
TICKLOG = os.path.join(D, "pay_tick.log")
STATUS = os.path.join(D, "pay-server-STATUS.txt")
PIDFILE = os.path.join(D, "pay_server.pid")
INCIDENTS = os.path.join(D, "incidents.jsonl")  # read by the server's free /status page
PORT = int(os.environ.get("PORT", "8402"))
TEST_PORT = int(os.environ.get("PAY_TEST_PORT", "18403"))
URL = os.environ.get("PAY_UPDATE_URL",
                     "https://raw.githubusercontent.com/wdhens/trading-bot-nas/main/pay-server/latest.json")
UPDATE_HOUR = int(os.environ.get("PAY_UPDATE_HOUR", "11"))
PY = sys.executable or "python3"
TICK_MIN = int(os.environ.get("PAY_TICK_MIN", "5"))  # how often DSM runs this task (for the uptime %)
HISTORY = os.path.join(D, "pay-stats-history.jsonl")
LEDGER_URL = "https://raw.githubusercontent.com/wdhens/trading-bot-nas/main/edge-ledger/ledger.py"
LEDGER_SHA256 = "4b261ed648b7e8a364287a2e36cf9267d520359a891dbbb648af37a23eca570b"
LEDGER_HOUR = int(os.environ.get("EDGE_LEDGER_HOUR", "13"))  # UTC; after 14:00 Amsterdam (D+1 prices known)
LEDGER = os.path.join(D, "edge_ledger.py")
HOME_URL = "https://raw.githubusercontent.com/wdhens/trading-bot-nas/main/home-sender/home_sender.py"
HOME_SHA256 = "f077d93b0ab07e61b037c27153acaafe7d57f2982d99a52bfc660e047471ad5d"
HOME = os.path.join(D, "home_sender.py")
# Shadow run of a home energy optimiser (person-approved 2026-12-09): READ-ONLY GETs on P1, Zendure and Quatt,
# one CSV row per hour in home-sender/shadow.csv with what it WOULD do. Never writes to a device.
SHADOW_URL = "https://raw.githubusercontent.com/wdhens/trading-bot-nas/main/home-sender/shadow.py"
SHADOW_SHA256 = "5ac77ce4e93f7a657b1106bbb2a58b55280bd5e728b5ca2a17a01b55af03e686"
SHADOW = os.path.join(D, "home_shadow.py")
# Telegram alert bot (person: "you decide", 2026-12-17): long-running process, started here when TELEGRAM_BOT_TOKEN is set in the
# DSM task. Subscriptions are paid in Telegram Stars. State in ./telegram-bot/. Script pinned by sha256.
TG_URL = "https://raw.githubusercontent.com/wdhens/trading-bot-nas/main/telegram-bot/tg_alert_bot.py"
TG_SHA256 = "bbf8d8704b3e0a3ba5967c01eba5702d06287b15812ab5122375583a36ef9918"
TG = os.path.join(D, "tg_alert_bot.py")
# Energy decision package (person "go" 2026-12-09): weekly, read-only. Golden tests of the calculators, a watcher that
# hashes the government pages behind rules.json, and a 7-day shadow summary -> energy-weekly-card.md. Never publishes,
# posts, moves money or edits rules.json. Every file is pinned by sha256; ENERGY_RUN=0 turns it off.
ENERGY_BASE = "https://raw.githubusercontent.com/wdhens/trading-bot-nas/main/energy-calc/"
ENERGY_FILES = {
    "affiliates.json": "577a7c2ebf64c2e26253ab5ae316bad824b2a7375e4a561dadfd2a4177daaa4f",
    "automation/fulfil.py": "b22ce9c0765512b96745ac03b7728cc27101496d9b920049379c88167627d5fb",
    "automation/golden_tests.py": "88a09a7a5f34463989d4a8d1d10d573ee6ff1064c1b019436811ce2f4040d02a",
    "automation/partner_check.py": "e0ad5ccc34f25863b9e13d46d2fae97525e3555a60cb2118211d866349f84cf2",
    "automation/post_queue.py": "57e8efc55d76467a5aaea63e3da7f5068936e064dba0db126959b15accd811eb",
    "automation/rules_watcher.py": "4a1b5807bc7fba5507b4a6bdce77c6d542c74d5df428dd7b9aebe80ceea83526",
    "automation/run_all.py": "ab6dc41f6ee22e78c785644c4d659ba15637efc40a6d57e280d92192a911bf8a",
    "automation/textgen.py": "2bb6f9896817bd56a3cd312da58b151eebf8cd5a614965fd42012fe94fe7ef98",
    "calc.py": "50574bc53f0d8a8f36491f36bff64f865616242ec4e80b0926f091473de4d8dc",
    "car_tco.py": "82188a913b3ab7156f6c5da2d4e669dd42d52add2a6716fcc325d97564f08173",
    "compare.py": "97e00dd89339ac238450ef635fb57f36aecc4f4a648959e4dc51e44920297bff",
    "dynamic_export_battery.py": "5cb048765e7db91c71bd0863a6f8f1afcb472b007d7046857661dae281e150f8",
    "ev_advice.py": "028a87a07b57475c19971a5a624bc72858425e69ca472d2e6fb7943e5fc89621",
    "ev_scenario.py": "d0d3f9ad988a347ac6f79ca87576cad4a6e5361a1b43453a625f487cda37559e",
    "heat_hybrid.py": "ecc1d4beffb7edb89a791947229ac0ed0367ccb7f7c833951d5d253f2e4dddef",
    "p1_vs_dynamic.py": "f14c5d75b1333d1c16fadab7506c00fdc8c9e85633c4645bd29c5e1979a3a7dc",
    "partners-approved.json": "37517e5f3dc66819f61f5a7bb8ace1921282415f10551d2defa5c3eb0985b570",
    "report_core.py": "43bc98ec6818d7b692f1b805f3b4353ca22c60f0c9b9706a61396623595f02db",
    "rules.json": "8bdaf6caa818044734474f6aae2750b2eb26aa8df9082ebd4372d23ca0476ddd",
    "rules.py": "ee74efebe308e09ec12d1cf7e76d684745e90e849bf5acbcfeebf30ad5d9fa3b",
    "site-draft/demo.html": "c4e1279868f6d5c46dd6a65bb5764b3754e01d501ef97115836f4111eec161b7",
    "site-draft/llms.txt": "954b619ddb36429999e138e714b207641b9a54dc2b84884a98d07dc3ec34c36a",
    "site-draft/thuisbatterij-na-saldering.html": "eae1f83c1e1fb8ad53e3a43e603ab30c277921b921390b901aa61b91ee58da4e",
}
ENERGY_DIR = os.path.join(D, "energy-calc")
# 3.71.0: cross-market opportunity engine, imported by the pay server from ./cross_market_engine (sha256-pinned).
XM_BASE = "https://raw.githubusercontent.com/wdhens/trading-bot-nas/main/cross_market_engine/"
XM_FILES = {
    "collector.py": "330eb18e37631f27761c6d7d457820ce533d29e003a62ed607e49b575eeb0c12",
    "engine.py": "2eb7b851014e1d9b4e6d6d9dbec2a291e415cb6c4d0880eb7917d0f8a0709320",
    "telemetry.py": "8d44162b5db72d20c1d2a7bbce62009b51f3d09f06d90713b11ccbaa51f9fd9d",
    "weekly_report.py": "c1de9f2d97e16324d967f76d0172ea42f406f0020e3d78cd7b9e7c7b1fa66992",
}
XM_DIR = os.path.join(D, "cross_market_engine")
ENERGY_WEEKDAY = int(os.environ.get("ENERGY_WEEKDAY", "0"))  # Monday
ENERGY_HOUR = int(os.environ.get("ENERGY_HOUR", "12"))  # UTC, after the 11:00 update


def log(msg):
    line = "{} {}".format(dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M"), msg)
    print(line)
    try:
        with open(TICKLOG, "a") as f:
            f.write(line + "\n")
        with open(TICKLOG) as f:
            lines = f.readlines()
        if len(lines) > 3000:
            with open(TICKLOG, "w") as f:
                f.writelines(lines[-2000:])
    except OSError:
        pass


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(st):
    with open(STATE + ".tmp", "w") as f:
        json.dump(st, f, indent=1)
    os.replace(STATE + ".tmp", STATE)


def aux_check(now, pattern=("/volume*/homes/*/trading-bot-nas.tgz", "/volume*/*/trading-bot-nas.tgz")):
    """One word about the other task on this NAS, from the age of two files: "look" if its ALERT file is under 48 hours old, "ok" if its OK file
    is under 60 minutes old, else "unknown". Never reads what is in them. Same folder rule as that task: next to the newest package."""
    d = os.environ.get("AUX_STATUS_DIR")
    if not d:
        found = [p for g in pattern for p in glob.glob(g)]
        if not found:
            return "unknown"
        d = os.path.dirname(max(found, key=os.path.getmtime))

    def age(name):
        try:
            return now - os.path.getmtime(os.path.join(d, name))
        except OSError:
            return None
    alert, ok = age("trading-bot-ALERT.txt"), age("trading-bot-OK.txt")
    if alert is not None and alert < 48 * 3600:
        return "look" if alert >= -60 else "unknown"
    return "ok" if ok is not None and -60 <= ok < 3600 else "unknown"


def status(lines):
    try:
        with open(STATUS, "w") as f:
            f.write("Pay server op de NAS, {} UTC\n".format(dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M")))
            f.write("\n".join(lines) + "\n")
    except OSError:
        pass


def get(url, timeout=6):
    """(status, headers, body) of a local GET; (0, {}, b'') if it does not answer."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, {k.upper(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.upper(): v for k, v in e.headers.items()}, e.read()
    except Exception:
        return 0, {}, b""


def incident(kind, detail, now=None, **extra):
    """One line per event the outside world could notice: down, restart, recovered, nas_gap, update."""
    row = dict({"ts": int((now or time.time())), "kind": kind, "detail": str(detail)[:200]}, **extra)
    try:
        with open(INCIDENTS, "a") as f:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")
    except OSError:
        pass


def health(port, timeout=10):
    code, _, body = get("http://127.0.0.1:{}/health".format(port), timeout=timeout)
    if code != 200:
        return None
    try:
        return json.loads(body.decode())
    except ValueError:
        return None


def start(path, port, logfile):
    env = dict(os.environ, PORT=str(port))
    out = open(logfile, "a")
    p = subprocess.Popen([PY, path], cwd=D, env=env, stdout=out, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    for _ in range(20):
        time.sleep(1)
        h = health(port)
        if h:
            return p, h
        if p.poll() is not None:
            break
    return p, None


def stop_live():
    """Stop the running live server: ours via its pid file, an older one (the former boot task)
    via its command line."""
    pids = set()
    try:
        with open(PIDFILE) as f:
            pids.add(int(f.read().strip()))
    except (OSError, ValueError):
        pass
    try:
        out = subprocess.run(["pgrep", "-f", "nas_pay_server.py"], stdout=subprocess.PIPE,
                             universal_newlines=True).stdout
        for x in out.split():
            try:  # only real python processes running the server file, never shells or editors
                with open("/proc/{}/cmdline".format(x), "rb") as f:
                    argv = [a.decode("utf-8", "replace") for a in f.read().split(b"\0") if a]
            except OSError:
                continue
            if argv and "python" in os.path.basename(argv[0]) and \
                    any(a.endswith("nas_pay_server.py") and "pay-update" not in a for a in argv[1:3]):
                pids.add(int(x))
    except (OSError, ValueError):
        pass
    pids.discard(os.getpid())
    pids.discard(os.getppid())
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    for _ in range(10):
        if not health(PORT):
            return True
        time.sleep(1)
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    time.sleep(2)
    return not health(PORT)


def start_live():
    p, h = start(SERVER, PORT, LOG)
    if h:
        with open(PIDFILE, "w") as f:
            f.write(str(p.pid))
    return h


def smoke_test(path):
    """Start a candidate on the spare port and check what agents and indexers see."""
    try:
        py_compile.compile(path, doraise=True)
    except py_compile.PyCompileError as e:
        return False, "does not compile: {}".format(str(e)[:200])
    p, h = start(path, TEST_PORT, os.path.join(D, "pay_test.log"))
    try:
        if not h:
            return False, "does not start (see pay_test.log)"
        code, _, body = get("http://127.0.0.1:{}/v1/feeds".format(TEST_PORT))
        if code != 200:
            return False, "/v1/feeds answered {}".format(code)
        feeds = json.loads(body.decode()).get("endpoints") or []
        if not feeds:
            return False, "no feeds listed"
        code, hdr, _ = get("http://127.0.0.1:{}{}".format(TEST_PORT, feeds[0]["path"]))
        if code != 402 or "PAYMENT-REQUIRED" not in hdr:
            return False, "unpaid feed answered {} without a payment request".format(code)
        pr = json.loads(base64.b64decode(hdr["PAYMENT-REQUIRED"]).decode())
        if pr.get("x402Version") != 2 or not pr.get("accepts"):
            return False, "payment request is not x402 v2"
        return True, "version {}, {} feeds, 402 OK".format(h.get("version"), len(feeds))
    except Exception as e:
        return False, "test error: {}".format(str(e)[:200])
    finally:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except OSError:
            pass


def fetch(url, timeout=60):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def update(st):
    m = json.loads(fetch(URL).decode())
    if m.get("version") == st.get("version"):
        return "update: {} is the newest version".format(m.get("version"))
    new = os.path.join(D, "pay-update")
    shutil.rmtree(new, ignore_errors=True)
    os.makedirs(new)
    files = m.get("files") or {}
    for name, f in files.items():
        if name not in ("nas_pay_server.py", "pay_tick.py"):
            return "update {}: unexpected file {}, NOT installed".format(m.get("version"), name)
        data = fetch(f["url"])
        if hashlib.sha256(data).hexdigest() != f["sha256"]:
            shutil.rmtree(new, ignore_errors=True)
            return "update {}: checksum wrong, NOT installed".format(m.get("version"))
        with open(os.path.join(new, name), "wb") as out:
            out.write(data)
    if "nas_pay_server.py" in files:
        ok, why = smoke_test(os.path.join(new, "nas_pay_server.py"))
        if not ok:
            shutil.rmtree(new, ignore_errors=True)
            return "update {}: test failed, NOT installed ({})".format(m.get("version"), why)
        if os.path.exists(SERVER):
            shutil.copy2(SERVER, SERVER + ".previous")
        shutil.move(os.path.join(new, "nas_pay_server.py"), SERVER)
        t0 = time.time()
        stop_live()
        if start_live():
            incident("update", "installed {}; switch-over {:.0f} s".format(m.get("version"), time.time() - t0),
                     down_sec=int(time.time() - t0))
        else:
            # roll back: the previous version keeps earning
            if os.path.exists(SERVER + ".previous"):
                shutil.copy2(SERVER + ".previous", SERVER)
            stop_live()
            start_live()
            incident("update", "{} did not start; previous version restored after {:.0f} s".format(
                m.get("version"), time.time() - t0), down_sec=int(time.time() - t0))
            shutil.rmtree(new, ignore_errors=True)
            return "update {}: did not start live, previous version restored".format(m.get("version"))
    if "pay_tick.py" in files:
        py_compile.compile(os.path.join(new, "pay_tick.py"), doraise=True)
        shutil.move(os.path.join(new, "pay_tick.py"), os.path.join(D, "pay_tick.py"))
    shutil.rmtree(new, ignore_errors=True)
    st["version"] = m.get("version")
    return "update: installed {} (tested on port {} first)".format(m.get("version"), TEST_PORT)


def ledger_run(st, today):
    """Once a day: snapshot, forecast, score, verify. Never raises; returns a one-line note."""
    if st.get("ledger_day") == today:
        return None
    st["ledger_day"] = today
    have = None
    if os.path.exists(LEDGER):
        with open(LEDGER, "rb") as f:
            have = hashlib.sha256(f.read()).hexdigest()
    if have != LEDGER_SHA256:
        data = fetch(LEDGER_URL)
        if hashlib.sha256(data).hexdigest() != LEDGER_SHA256:
            return "ledger: download checksum wrong, not run"
        with open(LEDGER + ".tmp", "wb") as f:
            f.write(data)
        os.replace(LEDGER + ".tmp", LEDGER)
    env = dict(os.environ, EDGE_LEDGER_DIR=os.path.join(D, "edge-ledger"))
    out = []
    for cmd in ("snapshot", "forecast", "score", "verify"):
        try:
            p = subprocess.run([PY, LEDGER, cmd], cwd=D, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=120)
            lines = p.stdout.decode(errors="replace").strip().splitlines()
            out.append("{}: {}".format(cmd, (lines[-1] if lines else "rc {}".format(p.returncode))[:80]))
        except Exception as e:
            out.append("{}: failed {}".format(cmd, str(e)[:60]))
    return "ledger " + "; ".join(out)


def tg_run(st):
    """Keep the Telegram alert bot running (detached, own lock file) when TELEGRAM_BOT_TOKEN is set. Never raises."""
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        return None
    have = None
    if os.path.exists(TG):
        with open(TG, "rb") as f:
            have = hashlib.sha256(f.read()).hexdigest()
    restart = False
    if have != TG_SHA256:
        data = fetch(TG_URL)
        if hashlib.sha256(data).hexdigest() != TG_SHA256:
            return "telegram bot: download checksum wrong, not run"
        with open(TG + ".tmp", "wb") as f:
            f.write(data)
        os.replace(TG + ".tmp", TG)
        restart = True
    # a changed token or TG_ setting restarts the bot by itself; only a fingerprint is kept, in this folder
    env = hashlib.sha256("|".join(k + "=" + v for k, v in sorted(os.environ.items()) if k.startswith(("TG_", "TELEGRAM_"))).encode()).hexdigest()
    if st.get("tg_env") != env:
        st["tg_env"] = env
        restart = True
    d = os.path.join(D, "telegram-bot")
    os.makedirs(d, exist_ok=True)
    lock = os.path.join(d, "bot.lock")
    pid = 0
    try:
        with open(lock) as f:
            pid = int(f.read().strip() or 0)
        os.kill(pid, 0)
        with open("/proc/{}/cmdline".format(pid), "rb") as f:
            if b"tg_alert_bot" not in f.read():
                pid = 0                              # after a reboot the number can belong to any program
    except Exception:
        pid = 0
    if pid and restart:
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
        time.sleep(2)
        pid = 0
    if pid:
        return "telegram bot running (pid {})".format(pid)
    try:
        os.remove(lock)
    except OSError:
        pass
    out = open(os.path.join(d, "bot.log"), "ab")
    p = subprocess.Popen([PY, TG], cwd=D, env=dict(os.environ, TG_BOT_DIR=d), stdout=out, stderr=subprocess.STDOUT,
                         start_new_session=True)
    return "telegram bot started (pid {})".format(p.pid)


def home_run(st):
    """Every tick when HOME_SOLAR_SOURCE is set: sample + send closed buckets. Never raises."""
    if not os.environ.get("HOME_SOLAR_SOURCE"):
        return None
    have = None
    if os.path.exists(HOME):
        with open(HOME, "rb") as f:
            have = hashlib.sha256(f.read()).hexdigest()
    if have != HOME_SHA256:
        data = fetch(HOME_URL)
        if hashlib.sha256(data).hexdigest() != HOME_SHA256:
            return "home solar: download checksum wrong, not run"
        with open(HOME + ".tmp", "wb") as f:
            f.write(data)
        os.replace(HOME + ".tmp", HOME)
    env = dict(os.environ, HOME_SENDER_DIR=os.path.join(D, "home-sender"), PORT=str(PORT))
    p = subprocess.run([PY, HOME], cwd=D, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=150)
    lines = p.stdout.decode(errors="replace").strip().splitlines()
    return (lines[-1] if lines else "home solar: rc {}".format(p.returncode))[:340]


def shadow_run(st, now):
    """Once an hour when HOME_SOLAR_SOURCE is set (or SHADOW_RUN=1; SHADOW_RUN=0 turns it off). Never raises."""
    flag = os.environ.get("SHADOW_RUN", "")
    if flag == "0" or not (flag == "1" or os.environ.get("HOME_SOLAR_SOURCE")):
        return None
    hour = now.strftime("%Y-%m-%dT%H")
    if st.get("shadow_hour") == hour:
        return None
    st["shadow_hour"] = hour
    have = None
    if os.path.exists(SHADOW):
        with open(SHADOW, "rb") as f:
            have = hashlib.sha256(f.read()).hexdigest()
    if have != SHADOW_SHA256:
        data = fetch(SHADOW_URL)
        if hashlib.sha256(data).hexdigest() != SHADOW_SHA256:
            return "shadow: download checksum wrong, not run"
        with open(SHADOW + ".tmp", "wb") as f:
            f.write(data)
        os.replace(SHADOW + ".tmp", SHADOW)
    env = dict(os.environ, HOME_SENDER_DIR=os.path.join(D, "home-sender"))
    p = subprocess.run([PY, SHADOW], cwd=D, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
    lines = p.stdout.decode(errors="replace").strip().splitlines()
    keep = [x[:300] for x in lines if x.startswith("shadow")][-2:]  # hourly line + daily summary line
    return "\n".join(keep) if keep else (lines[-1] if lines else "shadow: rc {}".format(p.returncode))[:340]


def xm_sync():
    """Keep ./cross_market_engine equal to the pinned files. Only a hash check unless a release changed them."""
    changed = []
    for rel, want in sorted(XM_FILES.items()):
        dst = os.path.join(XM_DIR, rel)
        have = None
        if os.path.exists(dst):
            with open(dst, "rb") as f:
                have = hashlib.sha256(f.read()).hexdigest()
        if have == want:
            continue
        data = fetch(XM_BASE + rel)
        if hashlib.sha256(data).hexdigest() != want:
            return "cross-market engine: checksum wrong for {}, not installed".format(rel)
        os.makedirs(XM_DIR, exist_ok=True)
        with open(dst + ".tmp", "wb") as f:
            f.write(data)
        os.replace(dst + ".tmp", dst)
        changed.append(rel)
    return "cross-market engine: synced {}".format(", ".join(changed)) if changed else None


def energy_run(st, now):
    """Weekly (Monday >= 12 UTC, and once right after install). Never raises."""
    if os.environ.get("ENERGY_RUN", "") == "0":
        return None
    # 3.43.0: keep the pinned files in sync every tick (only a hash check unless a release changed them), because the
    # pay server reads report_core / partner_check / site pages from here; the weekly run itself stays weekly.
    for rel, want in sorted(ENERGY_FILES.items()):
        dst = os.path.join(ENERGY_DIR, *rel.split("/"))
        have = None
        if os.path.exists(dst):
            with open(dst, "rb") as f:
                have = hashlib.sha256(f.read()).hexdigest()
        if have == want:
            continue
        data = fetch(ENERGY_BASE + rel)
        if hashlib.sha256(data).hexdigest() != want:
            return "energy weekly: download checksum wrong for {}, not run".format(rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst + ".tmp", "wb") as f:
            f.write(data)
        os.replace(dst + ".tmp", dst)
    week = now.strftime("%G-W%V")
    due = not st.get("energy_week") or (now.weekday() == ENERGY_WEEKDAY and now.hour >= ENERGY_HOUR)
    if not due or st.get("energy_week") == week:
        return None
    st["energy_week"] = week
    data_dir = os.environ.get("PAY_DATA_DIR") or D
    env = dict(os.environ, ENERGY_SHADOW_DAILY=os.path.join(D, "home-sender", "shadow-daily.csv"),
               ENERGY_PARTNERS_PENDING=os.path.join(data_dir, "partners-pending.json"),
               ENERGY_REQUESTS=os.path.join(data_dir, "requests.jsonl"))
    p = subprocess.run([PY, os.path.join(ENERGY_DIR, "automation", "run_all.py")], cwd=ENERGY_DIR, env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=240)
    lines = p.stdout.decode(errors="replace").strip().splitlines()
    card = os.path.join(ENERGY_DIR, "automation", "state", "weekly_card.md")
    if os.path.exists(card):
        with open(card, "rb") as f, open(os.path.join(D, "energy-weekly-card.md"), "wb") as g:
            g.write(f.read())
    return "energy weekly {}: {}".format(week, (lines[-1] if lines else "rc {}".format(p.returncode))[:340])


def listing_check():
    base = os.environ.get("PUBLIC_BASE_URL", "")
    if not base.startswith("https://"):
        return "listing check: PUBLIC_BASE_URL is not set to your https address yet"
    p = subprocess.run([PY, SERVER, "--check"], cwd=D, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       universal_newlines=True, timeout=600)
    lines = p.stdout.strip().splitlines()
    ok = sum(1 for l in lines if l.startswith("OK"))
    bad = [l[:160] for l in lines if l.startswith("FAIL")]
    return "listing check: {} OK, {} FAIL{}".format(ok, len(bad), ("; " + " | ".join(bad[:3])) if bad else "")


def uptime_note(st, ok, now):
    """Share of ticks in the last 30 days where the server answered (missed ticks = NAS off)."""
    days = st.setdefault("uptime", {})
    today = now.date().isoformat()
    days[today] = days.get(today, 0) + (1 if ok else 0)
    for k in sorted(days)[:-32]:  # a 30-day window touches 31 calendar days; keep one spare
        del days[k]
    first = st.setdefault("uptime_since", now.isoformat())
    start = max(dt.datetime.fromisoformat(first), now - dt.timedelta(days=30))
    first_day = max(start.date().isoformat(), min(days))  # whole first day is counted, so expect it from midnight
    start = max(dt.datetime.fromisoformat(first), dt.datetime.fromisoformat(first_day + "T00:00:00+00:00"))
    expected = max(1, int((now - start).total_seconds() // (TICK_MIN * 60)) + 1)
    return min(100.0, round(100.0 * sum(v for k, v in days.items() if k >= first_day) / expected, 1))


def stats_note(st, today):
    code, _, body = get("http://127.0.0.1:{}/v1/stats".format(PORT))
    if code != 200:
        return ""
    s = json.loads(body)
    if st.get("last_history") != today:
        st["last_history"] = today
        with open(HISTORY, "a") as f:
            f.write(json.dumps({"date": today, "stats": s}, separators=(",", ":")) + "\n")
        c2, _, b2 = get("http://127.0.0.1:{}/v1/source-health".format(PORT), timeout=30)
        if c2 == 200:
            h = json.loads(b2)
            bad = [k for k, v in h.get("sources", {}).items() if not v.get("ok")]
            st["last_sources"] = "databronnen: {}/{} bereikbaar{}".format(
                h.get("ok"), h.get("total"), ("; stuk: " + ", ".join(bad)) if bad else "")
    if "external" in s:  # server 3.3+
        e = s["external"]
        out = ("verkopen van anderen: {} (${:.2f}) van {} betalers, {} terugkerend; eigen testbetalingen: {}; "
               "zonder betaleradres: {}").format(
            e.get("sales", 0), e.get("usdc", 0.0), e.get("paying_wallets", 0), e.get("repeat_wallets", 0),
            s.get("own_wallet_sales", {}).get("sales", 0), s.get("unknown_payer_sales", {}).get("sales", 0))
        if e.get("milestone_reached"):
            out += ("\nMIJLPAAL: nog ${:.2f} van anderen niet doorgestort. Controleer eerst of de betalers (zie /v1/stats) "
                    "niet jouw eigen wallets zijn. Vraag Claude om door te storten naar de bot (jij keurt goed).").format(
                e.get("unforwarded_usd", 0.0))
        return out
    return "verkopen: {} (${:.2f}) van {} betalers".format(
        s.get("sales_total", 0), s.get("usdc_total", 0.0), s.get("unique_payers", 0))


def main():
    st = load_state()
    now = dt.datetime.now(dt.timezone.utc)
    lines = []
    last_tick = st.get("last_tick_ts")
    if last_tick and now.timestamp() - last_tick > 3 * TICK_MIN * 60:
        # the NAS (or its task scheduler) did not run us: NAS off, rebooting or asleep. Outside checks failed then.
        incident("nas_gap", "watchdog did not run for {:.0f} min (NAS off, reboot or scheduler)".format(
            (now.timestamp() - last_tick) / 60), now.timestamp(), gap_min=int((now.timestamp() - last_tick) / 60))
    st["last_tick_ts"] = int(now.timestamp())
    h = health(PORT)
    if not h:
        time.sleep(10)  # one slow answer under load is not an outage
        h = health(PORT, timeout=20)
    if not h:
        st.setdefault("down_since", int(now.timestamp()))
        incident("down", "/health did not answer twice (10 s and 20 s timeouts)", now.timestamp())
        # 3.70.0: a hung server keeps the port, so a plain start fails forever. Stop it first (pid file, then
        # its command line, then SIGKILL), then start.
        stopped = stop_live()
        log("server not answering on port {}: restarting it (old one stopped: {})".format(PORT, stopped))
        h = start_live()
        msg = "server restarted (version {})".format(h.get("version")) if h else "server does NOT start: see server.log"
        incident("restart", msg)
        log(msg)
        lines.append(msg)
    if h and st.get("down_since"):
        incident("recovered", "answering again after {:.0f} min".format(
            (time.time() - st["down_since"]) / 60), down_min=int((time.time() - st["down_since"]) / 60))
        st.pop("down_since", None)
    try:
        st["aux_check"] = [aux_check(now.timestamp()), int(now.timestamp())]
    except Exception:
        st["aux_check"] = ["unknown", int(now.timestamp())]
    today = now.date().isoformat()
    if (now.hour == UPDATE_HOUR or not st.get("version")) and st.get("last_update") != today:
        st["last_update"] = today
        try:
            msg = update(st)
        except Exception as e:
            msg = "update check failed: {}".format(str(e)[:200])
        log(msg)
        lines.append(msg)
        st["last_update_msg"] = msg
        try:
            msg = listing_check()
        except Exception as e:
            msg = "listing check failed: {}".format(str(e)[:200])
        log(msg)
        lines.append(msg)
        st["last_listing"] = msg
    if now.hour >= LEDGER_HOUR:
        try:
            msg = ledger_run(st, today)
        except Exception as e:
            msg = "ledger failed: {}".format(str(e)[:200])
        if msg:
            log(msg)
            lines.append(msg)
            st["last_ledger"] = msg
    try:
        msg = tg_run(st)
    except Exception as e:
        msg = "telegram bot failed: {}".format(str(e)[:160])
    if msg and msg != st.get("last_tg"):
        log(msg)
    st["last_tg"] = msg
    try:
        msg = home_run(st)
    except Exception as e:
        msg = "home solar failed: {}".format(str(e)[:160])
    if msg:
        if msg != st.get("last_home"):
            log(msg)
        st["last_home"] = msg
    try:
        msg = shadow_run(st, now)
    except Exception as e:
        msg = "shadow failed: {}".format(str(e)[:160])
    if msg:
        st["last_shadow"] = msg
    try:
        msg = xm_sync()
    except Exception as e:
        msg = "cross-market sync failed: {}".format(str(e)[:160])
    if msg:
        log(msg)
        st["last_xm"] = msg
    try:
        msg = energy_run(st, now)
    except Exception as e:
        msg = "energy weekly failed: {}".format(str(e)[:160])
    if msg:
        log(msg)
        st["last_energy"] = msg
    h = health(PORT)
    up = uptime_note(st, bool(h), now)
    try:
        sales = stats_note(st, today)
    except Exception as e:
        sales = "verkopen: onbekend ({})".format(str(e)[:80])
    save_state(st)
    if lines or not h or now.minute < TICK_MIN:
        last = st.get("last_update_msg", "")
        out = [x for x in lines if x != last] + [last,
               "nu: " + ("online, versie {}".format(h.get("version")) if h else "OFFLINE") +
               (", ENERGY ENGINE: {}".format(h.get("energy_engine"))
                if h and h.get("energy_engine") not in (None, "ok", "off") else ""),
               "bereikbaar (30 dagen): {}%".format(up), sales, st.get("last_sources", ""), st.get("last_listing", ""),
               st.get("last_ledger", ""), st.get("last_home", ""), st.get("last_shadow", ""), st.get("last_energy", "")]
        status([x for x in out if x])


if __name__ == "__main__":
    main()
