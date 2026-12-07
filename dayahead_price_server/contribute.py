"""Opt-in: send one signed, coarse reading per 15 minutes to the Agent Data Desk home panel (beta feed /v1/home-solar).

Only zone-level data leaves the house: solar output per kWp, grid voltage and outside temperature, rounded,
signed with a key that lives in this add-on's /data folder. No address, no entity names, no account.
"""
import base64
import json
import os
import threading
import time
import urllib.request

from Crypto.PublicKey import ECC
from Crypto.Signature import eddsa

BASE = os.getenv("DATA_DESK_URL", "https://strawberryking.synology.me")
KEY_PATH = "/data/contrib-ed25519.seed"


def _key():
    try:
        with open(KEY_PATH, "rb") as fh:
            seed = fh.read()
    except OSError:
        seed = os.urandom(32)
        with open(KEY_PATH, "wb") as fh:
            fh.write(seed)
    return ECC.construct(curve="Ed25519", seed=seed)


def _ha_state(entity: str):
    req = urllib.request.Request("http://supervisor/core/api/states/" + entity,
                                 headers={"Authorization": "Bearer " + os.environ.get("SUPERVISOR_TOKEN", "")})
    with urllib.request.urlopen(req, timeout=10) as r:
        s = json.load(r)
    v = float(s["state"])
    unit = (s.get("attributes") or {}).get("unit_of_measurement") or ""
    return v, unit


def read_once(opts: dict) -> dict:
    out = {}
    if opts.get("solar_power_entity") and float(opts.get("solar_kwp") or 0) > 0:
        w, unit = _ha_state(opts["solar_power_entity"])
        w = w * 1000 if unit.lower() == "kw" else w
        out["solar_w_per_kwp"] = round(max(0.0, w) / float(opts["solar_kwp"]), 1)
    if opts.get("voltage_entity"):
        out["voltage_v"] = round(_ha_state(opts["voltage_entity"])[0], 1)
    if opts.get("temperature_entity"):
        out["temp_c"] = round(_ha_state(opts["temperature_entity"])[0], 1)
    return out


def sign_payload(key, zone: str, bucket: int, readings: dict) -> dict:
    msg = json.dumps({"v": 1, "zone": zone, "bucket": bucket, "readings": readings},
                     sort_keys=True, separators=(",", ":")).encode()
    return {"zone": zone, "bucket": bucket, "readings": readings,
            "pubkey": key.public_key().export_key(format="raw").hex(),
            "sig": base64.b64encode(eddsa.new(key, "rfc8032").sign(msg)).decode()}


def loop(opts: dict, zone: str) -> None:
    key = _key()
    print("Sharing readings for zone {} (opt-in). Public key {}".format(
        zone, key.public_key().export_key(format="raw").hex()[:16]))
    while True:
        now = time.time()
        bucket = int(now // 900 * 900)
        time.sleep(max(5.0, bucket + 900 + 60 - now))  # just after the next bucket ends
        try:
            readings = read_once(opts)
            if readings:
                body = json.dumps(sign_payload(key, zone, bucket + 900, readings)).encode()
                req = urllib.request.Request(BASE + "/contribute", data=body, method="POST",
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=15).read()
        except Exception as exc:  # never stop the price server over a reading
            print("reading not sent:", str(exc)[:160])


def node_headers(target: str) -> dict:
    """Signed headers for give-to-get: free energy answers while this home shares readings."""
    key = _key()
    ts = int(time.time())
    msg = "adt-node:v1:{}:{}".format(ts, target).encode()
    return {"X-Node-Pub": key.public_key().export_key(format="raw").hex(), "X-Node-Ts": str(ts),
            "X-Node-Sig": base64.b64encode(eddsa.new(key, "rfc8032").sign(msg)).decode()}


def start(opts: dict, zone: str) -> None:
    if opts.get("share_readings"):
        threading.Thread(target=loop, args=(opts, zone), daemon=True).start()
