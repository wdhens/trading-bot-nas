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
share = bool(opts.get("share_readings"))
if not key and not share:
    sys.exit("Set wallet_private_key (a small hot wallet with a few USDC on Base; never your main wallet), "
             "or turn on share_readings: homes that share readings get the prices free (give-to-get).")
if key:
    os.environ["X402_PRIVATE_KEY"] = key
os.environ.setdefault("BIND", "0.0.0.0")  # inside the add-on container; the port mapping decides who can reach it
import agent  # noqa: E402
import contribute  # noqa: E402

zone = str(opts.get("zone") or "NL").strip()
contribute.start(opts, zone.upper())
if share:
    agent.NODE_SIGNER = contribute.node_headers  # free prices once ~6 h of readings are in; wallet is the fallback
    print("Give-to-get: prices are free once this home has shared about 6 hours of readings"
          + ("" if key else "; until then the price server has no data (no wallet set)."))
agent.serve(8402, zone, float(opts.get("refresh_hours") or 6))
