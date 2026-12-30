"""3.133.0: new feed texts, the old free energy tool answers with an update text, the RapidAPI link, $1 warnings on the check page."""
import http.client
import json
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

from test_pay_server import m

TOKEN = "0x" + "ab" * 20


def summary(**kw):
    return dict({"query": {"token": TOKEN, "chain": "bnb"}, "subject": "token", "symbol": "ABC", "decision": "CAUTION", "reason": "x", "confidence": 0.8,
                 "ts": int(time.time()), "dims": {"contract": "low", "trading": "low", "liquidity": "low"}}, **kw)


class Texts(unittest.TestCase):
    def test_every_feed_has_a_new_text(self):
        for f in m.FEEDS:
            self.assertEqual(f["description"], m.FEED_TEXTS[f["path"]])
            self.assertLessEqual(len(f["description"]), 500)
        self.assertIn("Optional ?coin=ETH", m.FEEDS_BY_PATH["/v1/regime"]["description"])

    def test_gas_text_has_no_sui(self):
        self.assertNotIn("Sui", m.FEEDS_BY_PATH["/v1/gas-pulse"]["description"])


class OldEnergyTool(unittest.TestCase):
    def test_old_home_assistant_reads_unknown_prices_and_the_update_text(self):
        with mock.patch.object(m, "build_nl_energy", side_effect=AssertionError("asked")):
            res = m.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "nl_energy_cheapest_hours", "arguments": {}}})["result"]
        d = res["structuredContent"]
        self.assertEqual((d["now"]["eur_kwh"], d["now"]["eur_kwh_incl_vat"]), (None, None))
        for text in (res["content"][0]["text"], d["now"]["vs_today"], d["cheapest_3h_window"]["end_local"]):
            self.assertIn("0.2.0 in HACS", text)
        self.assertNotIn("start_utc", d["cheapest_3h_window"])

    def test_not_listed(self):
        tools = m.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        self.assertNotIn("nl_energy_cheapest_hours", [t["name"] for t in tools])
        self.assertNotIn("nl_energy_cheapest_hours", m.llms_txt() if hasattr(m, "llms_txt") else "")


class RapidLink(unittest.TestCase):
    def test_one_fixed_address(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            for q in ("", "?src=llms", "?url=https://evil.example", "?src=subscribe&to=//evil.example"):
                c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=10)
                c.request("GET", "/go/rapidapi" + q)
                r = c.getresponse()
                r.read()
                self.assertEqual((r.status, r.getheader("Location")), (302, m.RAPIDAPI_URL))
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual((m.own_tag("llms"), m.own_tag("subscribe"), m.own_tag("check"), m.src_route("/go/rapidapi")), ("llms", "subscribe", "check", "/go"))
        self.assertIn("/go/rapidapi?src=subscribe", m.subscribe_page())


class WatchCard(unittest.TestCase):
    def card(self, **kw):
        s = summary(**kw)
        with mock.patch.object(m, "track_sales_stop", lambda: ""):
            return m.watch_card(s, s["query"]["chain"], TOKEN)

    def test_only_where_it_is_sold(self):
        c = self.card()
        self.assertIn('data-url="/v1/token-track?token=' + TOKEN, c)
        self.assertIn("Pay $1 with your wallet", c)
        self.assertIn("Not advice", c)
        self.assertIn("within about 17 minutes", c)
        with mock.patch.object(m, "track_probe_interval", lambda *a: 3600):          # many trackings: checked less often, and the card says so
            self.assertIn("within about 62 minutes", self.card())
        self.assertEqual(self.card(query={"token": TOKEN, "chain": "base"}), "")
        self.assertEqual(self.card(decision="AVOID"), "")
        self.assertEqual(self.card(dims={"liquidity": "unknown"}), "")
        with mock.patch.object(m, "track_sales_stop", lambda: "switch"):
            self.assertEqual(m.watch_card(summary(), "bnb", TOKEN), "")

    def test_the_button_keeps_the_low_limit_for_everything_else(self):
        js = m.pay_js()
        self.assertIn("MAX=100000n", js)
        self.assertIn("TRACK.test(url)?1000000n:MAX", js)
        self.assertNotIn("__", js)


if __name__ == "__main__":
    unittest.main()
