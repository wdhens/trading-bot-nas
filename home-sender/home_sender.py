#!/usr/bin/env python3
"""Home solar sender for the NAS: customer-zero feed for /v1/home-solar, no Home Assistant needed.

Run by pay_tick.py every 5 minutes. Each run takes one sample of the solar power; when a 15-minute
bucket closes, it sends the mean as one signed reading (same format as the Home Assistant add-on's
"share my readings") to the pay server on this NAS. Only solar W per kWp (and optional grid voltage)
leaves this script: no address, no account, no entity names.

Settings come only from the DSM task environment (never written to disk, never in the repo):
  HOME_SOLAR_SOURCE   enphase | solaredge | json_url   (unset = sender off)
  HOME_SOLAR_KWP      system size in kWp, e.g. 4.2
  HOME_SOLAR_ZONE     bidding zone, default NL
  enphase:    ENPHASE_EMAIL + ENPHASE_PASSWORD (Enlighten account; the token for firmware 7+ is then fetched
              and renewed automatically, the same way Home Assistant does it; MFA on the account must be off)
              or ENVOY_TOKEN (owner token from entrez.enphaseenergy.com). Firmware < 7 needs neither.
              Optional ENVOY_HOST (IP of the IQ Gateway/Envoy; found on the home network when unset).
  grid voltage (any source): a HomeWizard P1 meter on the home network is found and read automatically
              (local API v1, /api/v1/data). HOME_P1_HOST=1.2.3.4 pins it, HOME_P1_HOST=off turns it off.
  solaredge:  SOLAREDGE_API_KEY, SOLAREDGE_SITE_ID     (monitoring API, 300 calls/day limit; we use 288)
  json_url:   HOME_SOLAR_URL (local inverter/meter JSON), HOME_SOLAR_PATH (dotted path to watts, e.g.
              Body.Data.Site.P_PV for Fronius), optional HOME_SOLAR_SCALE (1000 if the value is kW),
              optional HOME_SOLAR_NEGATE=1 (meter reports production as negative)
The signing key (Ed25519 seed, not a wallet key, holds no funds) lives in ./home-sender/key.seed.
Python 3.8+ stdlib only.
"""
import base64
import concurrent.futures
import hashlib
import json
import os
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

D = os.path.dirname(os.path.abspath(__file__))
DIR = os.environ.get("HOME_SENDER_DIR", os.path.join(D, "home-sender"))
KEY = os.path.join(DIR, "key.seed")
STATE = os.path.join(DIR, "state.json")
POST_URL = os.environ.get("HOME_SENDER_POST", "http://127.0.0.1:{}/contribute".format(os.environ.get("PORT", "8402")))
BUCKET = 900

# ── pure-Python Ed25519 (RFC 8032), same as the pay server's ──
_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _xrec(y, sign):
    xx = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P:
        x = x * _I % _P
    if x & 1 != sign:
        x = _P - x
    return x


_BY = 4 * pow(5, _P - 2, _P) % _P
_B = (_xrec(_BY, 0), _BY, 1, _xrec(_BY, 0) * _BY % _P)


def _add(P, Q):
    x1, y1, z1, t1 = P
    x2, y2, z2, t2 = Q
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = 2 * t1 * t2 * _D % _P
    dd = 2 * z1 * z2 % _P
    e, f, g, h = b - a, dd - c, dd + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(s, P):
    Q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            Q = _add(Q, P)
        P = _add(P, P)
        s >>= 1
    return Q


def _enc(P):
    x, y, z, _ = P
    zi = pow(z, _P - 2, _P)
    x, y = x * zi % _P, y * zi % _P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _expand(seed):
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def ed_public(seed):
    return _enc(_mul(_expand(seed)[0], _B))


def ed_sign(seed, msg):
    a, prefix = _expand(seed)
    A = _enc(_mul(a, _B))
    r = int.from_bytes(hashlib.sha512(prefix + msg).digest(), "little") % _L
    R = _enc(_mul(r, _B))
    h = int.from_bytes(hashlib.sha512(R + A + msg).digest(), "little") % _L
    return R + int.to_bytes((r + h * a) % _L, 32, "little")


# ── readers: each returns solar power in W (and optionally a dict of extra readings) ──
_LAN_TLS = ssl.create_default_context()
_LAN_TLS.check_hostname = False          # the Envoy on the home LAN only has a self-signed certificate
_LAN_TLS.verify_mode = ssl.CERT_NONE


def _get(url, timeout=15, headers=None, lan=False):
    h = {"User-Agent": "home-sender/1", "Accept": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    ctx = _LAN_TLS if (lan and url.startswith("https://")) else None
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        return r.read().decode("utf-8", "replace")


def _get_json(url, timeout=15, headers=None, lan=False):
    return json.loads(_get(url, timeout, headers, lan))


# ── finding devices on the home network (once; cached in state.json) ──
def _subnet():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))      # no packet is sent; just picks the LAN interface
        ip = s.getsockname()[0]
    finally:
        s.close()
    return ip.rsplit(".", 1)[0]


def _probe(ip):
    try:
        j = _get_json("http://{}/api".format(ip), timeout=1.5)
        if str(j.get("product_type", "")).upper().startswith("HWE-P1"):
            return "p1", ip
    except Exception:  # noqa: BLE001
        pass
    for scheme in ("https", "http"):
        try:
            body = _get("{}://{}/info".format(scheme, ip), timeout=1.5, lan=True)
            if "<envoy_info>" in body or "Envoy" in body or "IQ Gateway" in body:
                return "envoy", ip
            break
        except Exception:  # noqa: BLE001
            continue
    return None


def discover():
    found = {}
    with concurrent.futures.ThreadPoolExecutor(48) as ex:
        for r in ex.map(_probe, ["{}.{}".format(_subnet(), i) for i in range(1, 255)]):
            if r and r[0] not in found:
                found[r[0]] = r[1]
    return found


def device_host(env, st, kind, env_name):
    if env.get(env_name):
        return env[env_name]
    if kind not in st.get("hosts", {}) and time.time() - st.get("discovered_at", 0) > 1800:
        st["hosts"] = discover()
        st["discovered_at"] = time.time()
    return st.get("hosts", {}).get(kind)


def _dig(obj, path):
    for part in path.split("."):
        obj = obj[int(part)] if isinstance(obj, list) else obj[part]
    return obj


ENLIGHTEN_LOGIN = "https://enlighten.enphaseenergy.com/login/login.json?"
ENTREZ_TOKENS = "https://entrez.enphaseenergy.com/tokens"
TOKEN_FILE_NAME = "envoy-token.txt"


def envoy_serial(host):
    body = _get("https://{}/info".format(host), timeout=10, lan=True)
    a = body.find("<sn>")
    b = body.find("</sn>", a)
    if a < 0 or b < 0:
        raise RuntimeError("Enphase gateway serial not found in /info")
    return body[a + 4:b].strip()


def fetch_envoy_token(env, host):
    """Owner token from Enlighten with the account's email + password (same flow as Home Assistant/pyenphase)."""
    form = urllib.parse.urlencode({"user[email]": env["ENPHASE_EMAIL"],
                                   "user[password]": env["ENPHASE_PASSWORD"]}).encode()
    req = urllib.request.Request(ENLIGHTEN_LOGIN, data=form, method="POST",
                                 headers={"User-Agent": "home-sender/1", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            login = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise RuntimeError("Enlighten sign-in refused (HTTP {}): check ENPHASE_EMAIL/ENPHASE_PASSWORD".format(e.code))
    sid = login.get("session_id")
    if not sid:
        raise RuntimeError("Enlighten sign-in gave no session: wrong email/password, or turn off two-step login (MFA)")
    body = json.dumps({"session_id": sid, "serial_num": envoy_serial(host),
                       "username": env["ENPHASE_EMAIL"]}).encode()
    req = urllib.request.Request(ENTREZ_TOKENS, data=body, method="POST",
                                 headers={"User-Agent": "home-sender/1", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        tok = r.read().decode("utf-8", "replace").strip()
    if tok.count(".") != 2:
        raise RuntimeError("Enphase token service gave no token")
    return tok


def _token_path():
    return os.path.join(DIR, TOKEN_FILE_NAME)


def _looks_like_jwt(tok):
    return bool(tok) and tok.count(".") == 2 and len(tok) > 100


def envoy_token(env, host, refresh=False):
    """Returns (token or None, where it came from)."""
    if _looks_like_jwt(env.get("ENVOY_TOKEN", "").strip()):
        return env["ENVOY_TOKEN"].strip(), "ENVOY_TOKEN"
    if not (env.get("ENPHASE_EMAIL") and env.get("ENPHASE_PASSWORD")):
        if env.get("ENVOY_TOKEN"):
            raise RuntimeError("ENVOY_TOKEN is not a token (too short; the gateway serial is not the token)")
        return None, "none"
    if not refresh:
        try:
            with open(_token_path()) as f:
                tok = f.read().strip()
            if tok:
                return tok, "cached"
        except OSError:
            pass
    tok = fetch_envoy_token(env, host)
    with open(_token_path() + ".tmp", "w") as f:
        f.write(tok)
    try:
        os.chmod(_token_path() + ".tmp", 0o600)
    except OSError:
        pass
    os.replace(_token_path() + ".tmp", _token_path())
    return tok, "fetched"


def envoy_session(host, tok):
    """Like Home Assistant/pyenphase: validate the token at /auth/check_jwt and keep the cookie it sets."""
    req = urllib.request.Request("https://{}/auth/check_jwt".format(host),
                                 headers={"Authorization": "Bearer " + tok, "User-Agent": "home-sender/1"})
    with urllib.request.urlopen(req, timeout=15, context=_LAN_TLS) as r:
        cookies = [c.split(";", 1)[0] for c in (r.headers.get_all("Set-Cookie") or [])]
    return "; ".join(c for c in cookies if "=" in c)


def _watts_from(url, j):
    if "wattsNow" in j:
        return float(j["wattsNow"])
    for item in j.get("production", []):               # /production.json
        if item.get("type") in ("inverters", "eim") and item.get("wNow") is not None:
            return float(item["wNow"])
    raise KeyError("no production watts in " + url)


def env_names_note(env):
    """Return a short one-line note naming which settings the process sees, never values."""
    keys = ["HOME_SOLAR_SOURCE", "HOME_SOLAR_KWP", "ENPHASE_EMAIL", "ENPHASE_PASSWORD", "ENVOY_TOKEN", "ENVOY_HOST"]
    seen = [k for k in keys if str(env.get(k) or "").strip()]
    missing = [k for k in keys if k not in seen]
    similar = sorted(k for k in env if k not in keys
                     and any(sub in k.lower() for sub in ("enphase", "envoy", "enlighten")))
    parts = ["seen: " + ", ".join(sorted(seen)), "missing: " + ", ".join(sorted(missing))]
    if similar:
        parts.append("similar: " + ", ".join(similar))
    return "; ".join(parts)


def read_enphase(env, st):
    host = device_host(env, st, "envoy", "ENVOY_HOST")
    if not host:
        raise RuntimeError("no Enphase gateway found on the home network (set ENVOY_HOST)")
    urls = ["https://{}/api/v1/production".format(host), "https://{}/production.json".format(host)]
    last = ""
    for attempt in (0, 1):
        tok, src = envoy_token(env, host, refresh=attempt == 1)
        hdr = {}
        if tok:
            hdr["Authorization"] = "Bearer " + tok
            try:
                cookie = envoy_session(host, tok)
                if cookie:
                    hdr["Cookie"] = cookie
            except urllib.error.HTTPError as e:
                last = "check_jwt {} ({} token)".format(e.code, src)
                if src == "ENVOY_TOKEN" or attempt == 1:
                    raise RuntimeError("Enphase gateway rejects the {} token: {}".format(src, last))
                continue                                   # cached token stale: fetch a new one
            except (OSError, ValueError):
                pass                                       # old firmware has no check_jwt; try the data anyway
        for url in urls:
            try:
                return _watts_from(url, _get_json(url, headers=hdr, lan=True))
            except urllib.error.HTTPError as e:
                if e.code not in (401, 403, 404):
                    raise
                last = "{} {} ({} token)".format(url.rsplit("/", 1)[1], e.code, src)
            except (OSError, ValueError, KeyError):
                st.get("hosts", {}).pop("envoy", None)     # maybe its IP changed: look again next time
                raise
        if src in ("none", "ENVOY_TOKEN") or attempt == 1:
            break
    if src == "none":
        raise RuntimeError("Enphase gateway needs a token; task env " + env_names_note(env))
    raise RuntimeError("Enphase gateway refused: " + last)


def read_p1_voltage(env, st):
    if (env.get("HOME_P1_HOST") or "").lower() == "off":
        return None
    host = device_host(env, st, "p1", "HOME_P1_HOST")
    if not host:
        return None
    v = _get_json("http://{}/api/v1/data".format(host), timeout=5).get("active_voltage_l1_v")
    return float(v) if v else None


def read_solaredge(env, st):
    url = "https://monitoringapi.solaredge.com/site/{}/overview?api_key={}".format(
        env["SOLAREDGE_SITE_ID"], env["SOLAREDGE_API_KEY"])
    return float(_get_json(url)["overview"]["currentPower"]["power"] or 0.0)


def read_json_url(env, st):
    v = _dig(_get_json(env["HOME_SOLAR_URL"]), env["HOME_SOLAR_PATH"])
    w = float(v or 0.0) * float(env.get("HOME_SOLAR_SCALE") or 1)
    if env.get("HOME_SOLAR_NEGATE") == "1":
        w = -w
    return w


READERS = {"enphase": read_enphase, "solaredge": read_solaredge, "json_url": read_json_url}


# ── state, signing, sending ──
def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_state(st):
    with open(STATE + ".tmp", "w") as f:
        json.dump(st, f)
    os.replace(STATE + ".tmp", STATE)


def key_seed():
    try:
        with open(KEY, "rb") as f:
            seed = f.read()
        if len(seed) == 32:
            return seed
    except OSError:
        pass
    seed = os.urandom(32)
    with open(KEY, "wb") as f:
        f.write(seed)
    try:
        os.chmod(KEY, 0o600)
    except OSError:
        pass
    return seed


def signed_body(seed, zone, bucket, readings):
    msg = json.dumps({"v": 1, "zone": zone, "bucket": bucket, "readings": readings},
                     sort_keys=True, separators=(",", ":")).encode()
    return {"zone": zone, "bucket": bucket, "readings": readings,
            "pubkey": ed_public(seed).hex(), "sig": base64.b64encode(ed_sign(seed, msg)).decode()}


def post(body):
    req = urllib.request.Request(POST_URL, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:160]


def tick(env=None, now=None, reader=None, sender=post, volt_reader=read_p1_voltage):
    """One run: sample now, send the previous bucket if it just closed. Returns a one-line note."""
    env = os.environ if env is None else env
    now = time.time() if now is None else now
    src = (env.get("HOME_SOLAR_SOURCE") or "").strip().lower()
    if not src:
        return None
    if src not in READERS and reader is None:
        return "home solar: unknown HOME_SOLAR_SOURCE '{}'".format(src[:20])
    kwp = float(env.get("HOME_SOLAR_KWP") or 0)
    if kwp <= 0:
        return "home solar: set HOME_SOLAR_KWP"
    zone = (env.get("HOME_SOLAR_ZONE") or "NL").upper()
    os.makedirs(DIR, exist_ok=True)
    st = load(STATE, {})
    cur = int(now // BUCKET * BUCKET)
    note = st.get("last_note", "")
    samples = st.get("samples", [])
    volts = st.get("volts", [])
    if st.get("bucket") is not None and st["bucket"] != cur and samples:
        end = st["bucket"] + BUCKET          # label = the boundary the bucket closes on, like the add-on
        if now - end <= 3000:
            w = sum(samples) / len(samples)
            readings = {"solar_w_per_kwp": round(max(0.0, w) / kwp, 1)}
            if volts:
                readings["voltage_v"] = round(sum(volts) / len(volts), 1)
            code, err = sender(signed_body(key_seed(), zone, end, readings))
            ok = code in (200, 202, 409)
            st["sent"] = st.get("sent", 0) + (1 if code in (200, 202) else 0)
            note = "home solar {}: {} W/kWp{} at {} UTC -> {}{}".format(
                zone, readings["solar_w_per_kwp"],
                ", {} V".format(readings["voltage_v"]) if "voltage_v" in readings else "",
                time.strftime("%H:%M", time.gmtime(end)),
                "ok" if ok else code, "" if ok else " " + err)
        samples, volts = [], []
    try:
        w = (reader or READERS[src])(env, st)
        samples = samples + [max(0.0, float(w))]
    except Exception as e:  # noqa: BLE001 - a bad read never breaks the tick
        note = "home solar: read failed ({})".format(str(e)[:300])
    try:
        v = volt_reader(env, st) if volt_reader else None
        if v and 190 <= v <= 260:
            volts = volts + [v]
    except Exception:  # noqa: BLE001 - voltage is optional
        pass
    st.update(bucket=cur, samples=samples, volts=volts, last_note=note)
    save_state(st)
    return note


if __name__ == "__main__":
    os.makedirs(DIR, exist_ok=True)
    if len(sys.argv) > 1 and sys.argv[1] == "pubkey":
        print(ed_public(key_seed()).hex())
    elif len(sys.argv) > 1 and sys.argv[1] == "discover":
        print(json.dumps(discover()))
    else:
        print(tick() or "home solar: off (HOME_SOLAR_SOURCE not set)")
