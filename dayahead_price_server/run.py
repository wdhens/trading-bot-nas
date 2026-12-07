"""Home Assistant add-on entry: read the add-on options and start the local price server."""
import json
import os
import sys

sys.path.insert(0, "/app")
opts = {}
try:
    with open("/data/options.json", encoding="utf-8") as fh:
        opts = json.load(fh)
except OSError:
    pass
key = (opts.get("wallet_private_key") or os.getenv("X402_PRIVATE_KEY") or "").strip()
if not key and opts.get("share_readings"):  # share-only mode: no price server, just the opt-in readings
    import time
    import contribute
    contribute.start(opts, str(opts.get("zone") or "NL").strip().upper())
    print("No wallet key: sharing readings only; the price server is off.")
    while True:
        time.sleep(3600)
if not key:
    sys.exit("Set wallet_private_key in the add-on Configuration tab: a small hot wallet with a few USDC on Base. "
             "Never use your main wallet.")
os.environ["X402_PRIVATE_KEY"] = key
os.environ.setdefault("BIND", "0.0.0.0")  # inside the add-on container; the port mapping decides who can reach it
import agent  # noqa: E402
import contribute  # noqa: E402

zone = str(opts.get("zone") or "NL").strip()
contribute.start(opts, zone.upper())
agent.serve(8402, zone, float(opts.get("refresh_hours") or 6))
