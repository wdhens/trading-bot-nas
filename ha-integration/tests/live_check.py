"""Ask both real sources once and print counts, never prices. Fails only when neither has a price for this hour."""
import asyncio
from datetime import datetime
import json
import sys
import urllib.request

from test_prices import NL, p


async def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"accept": "application/json"}), timeout=30) as r:
        return json.load(r)


async def without(name, now):
    async def some(url):
        if name in url:
            raise OSError("left out on purpose")
        return await get(url)
    try:
        hours, src = await p.fetch(some, now)
        print("OK", src, len(hours), "hours; cheapest window found:", bool(p.summary(hours, now)["cheapest_3h_window"]))
        return True
    except Exception as err:
        print("FAILED without", name, str(err)[:300])
        return False


moment = datetime.now(NL)
results = [asyncio.run(without(n, moment)) for n in ("smard", "energy-charts")]
sys.exit(0 if any(results) else 1)
