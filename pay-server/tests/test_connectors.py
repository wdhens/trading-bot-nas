"""3.107.0: the two public connectors (/mcp/energy and /mcp/patch) and their pages."""
import http.client
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

from test_pay_server import m

T0 = 1798020000 - 1798020000 % 3600            # a full hour, 23 Dec 2026
BANNED = ("x402", "usdc", "crypto", "wallet", "defi", "paid", "price_usd", "http 402", "strawberryking", "wdhens")


def call(conn, name, args=None):
    r = m.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}}, conn)
    return r["result"]


def pts(prices, step=3600, start=T0):
    return [(start + i * step, p) for i, p in enumerate(prices)]


class PlanTests(unittest.TestCase):
    def test_pausable_load_takes_the_cheapest_slots(self):
        r = m.plan_load(pts([.30, .10, .40, .05, .50]), 3600, T0, T0 + 5 * 3600, 20, 10, True)
        self.assertEqual([(a - T0, b - T0) for a, b, _, _ in r["runs"]], [(3600, 7200), (10800, 14400)])
        self.assertAlmostEqual(r["cost"], 1.5)
        self.assertAlmostEqual(r["cost_start_now"], 4.0)

    def test_one_run_is_contiguous_and_optimal(self):
        r = m.plan_load(pts([.30, .10, .40, .05, .50]), 3600, T0, T0 + 5 * 3600, 20, 10, False)
        self.assertEqual(len(r["runs"]), 1)
        self.assertAlmostEqual(r["cost"], 4.0)                     # .30+.10 beats .10+.40, .40+.05 and .05+.50

    def test_one_run_matches_brute_force(self):
        import random
        rnd = random.Random(7)
        for _ in range(60):
            p = [rnd.randint(-5, 40) / 100 for _ in range(12)]
            kwh, now = rnd.choice([3, 7.5, 11, 25]), T0 + rnd.choice([0, 600, 2400])
            r = m.plan_load(pts(p), 3600, now, T0 + 12 * 3600, kwh, 10, False)
            need, best = kwh / 10 * 3600, None
            for st in range(now, T0 + 12 * 3600 - int(need) + 1, 60):
                c = sum(max(0, min(st + need, t + 3600) - max(st, t)) / 3600 * 10 * x for t, x in pts(p))
                best = c if best is None else min(best, c)
            self.assertLessEqual(r["cost"], best + 1e-6)
            self.assertAlmostEqual(r["cost"], best, places=2)

    def test_energy_adds_up_and_the_deadline_holds(self):
        r = m.plan_load(pts([.2, .1, .3, .1], 900), 900, T0 + 300, T0 + 3000, 6, 11, True)
        self.assertAlmostEqual(sum(x[2] for x in r["runs"]), 6)
        self.assertTrue(all(T0 + 300 <= a < b <= T0 + 3000 for a, b, _, _ in r["runs"]))

    def test_does_not_fit(self):
        self.assertIsNone(m.plan_load(pts([.1, .1]), 3600, T0, T0 + 7200, 50, 10, True))


class EnergyConnectorTests(unittest.TestCase):
    """The connector has stopped; its code is still checked, with the stop lifted here only."""
    def run(self, result=None):
        with mock.patch.dict(m.CONNECTOR_STOPPED, clear=True):
            return super().run(result)

    def setUp(self):
        z = {"unix": [T0 + i * 3600 for i in range(24)], "price": [100 + 10 * ((i * 7) % 24) for i in range(24)],
             "ts": T0, "license": "CC BY 4.0"}
        shut = dict(z, license="private use only")
        self.ps = [mock.patch.dict(m._EU_ZONES, {"FI": z, "DE-LU": z, "SE3": shut, "SE4": z, "FR": shut, "DK1": z, "DK2": z}, clear=True),
                   mock.patch.object(m.time, "time", lambda: T0 + 60)]
        [p.start() for p in self.ps]
        self.addCleanup(lambda: [p.stop() for p in self.ps])

    def test_prices_for_country_names_and_local_time(self):
        r = call("energy", "get_power_prices", {"zone": "Germany"})["structuredContent"]["zones"]
        self.assertEqual([z["zone"] for z in r], ["DE-LU"])
        self.assertEqual(len(r[0]["hours_ahead"]), 24)
        de = r[0]["hours_ahead"][0]["start_local"]
        fi = call("energy", "get_power_prices", {"zone": "FI"})["structuredContent"]["zones"][0]["hours_ahead"][0]["start_local"]
        self.assertEqual((int(fi[-5:-3]) - int(de[-5:-3])) % 24, 1)
        self.assertEqual(len(call("energy", "get_power_prices", {"zone": "denmark"})["structuredContent"]["zones"]), 2)
        se = call("energy", "get_power_prices", {"zone": "sweden"})["structuredContent"]
        self.assertEqual(([z["zone"] for z in se["zones"]], se["not_covered"]["zones"]), (["SE4"], ["SE3"]))

    def test_zone_without_open_licence_is_not_shown(self):
        r = call("energy", "get_power_prices", {"zone": "FR"})
        self.assertTrue(r["isError"])
        self.assertIn("no open licence", r["content"][0]["text"])
        self.assertNotIn("FR,", r["content"][0]["text"].split("Zones:")[1])
        r = call("energy", "plan_charging", {"zone": "SE", "energy_kwh": 1, "power_kw": 1})     # never plan on the wrong zone
        self.assertIn("Pick one: SE4; SE3 is not covered", r["content"][0]["text"])

    def test_plan(self):
        r = call("energy", "plan_charging", {"zone": "DE", "energy_kwh": 22, "power_kw": 11})["structuredContent"]
        self.assertTrue(r["possible"])
        self.assertAlmostEqual(sum(x["kwh"] for x in r["run"]), 22, places=1)
        self.assertGreaterEqual(r["saving_eur"], 0)
        self.assertIn("planned_until", r)
        r = call("energy", "plan_charging", {"zone": "DE", "energy_kwh": 90, "power_kw": 3, "ready_in_hours": 6})["structuredContent"]
        self.assertFalse(r["possible"])

    def test_bad_input_is_explained(self):
        for a in ({}, {"zone": "XX", "energy_kwh": 1, "power_kw": 1}, {"zone": "SE", "energy_kwh": 1, "power_kw": 1},
                  {"zone": "DE", "energy_kwh": "nan", "power_kw": 1}, {"zone": "DE", "energy_kwh": 1, "power_kw": True},
                  {"zone": "DE", "energy_kwh": 1, "power_kw": 1, "can_pause": "no"}):
            r = call("energy", "plan_charging", a)
            self.assertTrue(r["isError"] and "Invalid input" in r["content"][0]["text"], a)


class PatchConnectorTests(unittest.TestCase):
    PKG = {"ecosystem": "npm", "name": "lodash", "version": "4.17.20"}

    def fake(self, p):
        if p["name"] == "down":
            raise RuntimeError("offline")
        return {"package": p, "verdict": "clean" if p["name"] == "ok" else "patch_soon", "advisory_count": 7, "known_exploited_count": 0,
                "fixed_versions_seen": ["9"], "advisories": [{"id": i} for i in range(7)]}

    def test_order_failure_and_shortening(self):
        m._QCACHE.clear()
        with mock.patch.object(m, "build_package_risk", side_effect=self.fake):
            r = call("patch", "check_dependencies", {"packages": [dict(self.PKG, name=n) for n in ("ok", "down", "lodash")]})["structuredContent"]
        self.assertEqual([x["verdict"] for x in r["fix_first"]], ["patch_soon", "not_checked", "clean"])
        self.assertEqual(r["not_checked"], 1)                       # a failed lookup never looks clean
        self.assertEqual((len(r["fix_first"][0]["advisories"]), r["fix_first"][0]["more_advisories"]), (5, 2))
        with mock.patch.object(m, "build_package_risk", side_effect=AssertionError("must come from cache")):
            call("patch", "check_dependencies", {"packages": [dict(self.PKG, name="lodash")]})

    def test_daily_limit(self):
        m._QCACHE.clear()
        with mock.patch.object(m, "build_package_risk", side_effect=self.fake), mock.patch.object(m, "CONN_PKG_DAY_MAX", 0):
            r = call("patch", "check_dependencies", {"packages": [self.PKG]})["structuredContent"]
        self.assertEqual(r["fix_first"][0]["verdict"], "not_checked")
        self.assertIn("daily limit", r["fix_first"][0]["why"])

    def test_bad_input(self):
        for a in ({}, {"packages": []}, {"packages": [self.PKG] * 11}, {"packages": ["lodash"]}, {"packages": [{"name": "x"}]}):
            self.assertTrue(call("patch", "check_dependencies", a)["isError"], a)
        self.assertTrue(call("patch", "check_cve", {"cve": "log4shell"})["isError"])

    def test_cve_and_recent(self):
        kev = {"CVE-2021-44228": {"name": "Log4Shell", "date_added": "2021-12-10"},
               "CVE-2026-1": {"name": "New", "date_added": m.time.strftime("%Y-%m-%d", m.time.gmtime())}}
        with mock.patch.object(m, "kev_catalog", return_value=kev), mock.patch.object(m, "epss_for", return_value={}):
            r = call("patch", "check_cve", {"cve": "cve-2021-44228"})["structuredContent"]
            self.assertEqual((r["priority"], r["known_exploited"]), ("patch_now", True))
            r = call("patch", "list_recently_exploited")["structuredContent"]
            self.assertEqual([x["cve"] for x in r["newly_exploited"]], ["CVE-2026-1"])


class StoppedConnectorTests(unittest.TestCase):
    def test_energy_says_that_it_has_stopped(self):
        with mock.patch.object(m, "_http_get_json", side_effect=AssertionError("no source may be asked")):
            for t in m.CONNECTORS["energy"]["tools"]:
                r = m.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": t["name"], "arguments": {}}}, "energy")["result"]
                self.assertTrue(r["isError"])
                self.assertIn("has stopped", r["content"][0]["text"])
            r = m.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, "energy")["result"]
        self.assertIn("has stopped", r["instructions"])
        self.assertIn("has stopped", m.connector_page("energy"))
        self.assertNotIn("/mcp/energy", m.connector_page("energy"))


class DirectoryRulesTests(unittest.TestCase):
    def test_tools_carry_what_directories_ask_for(self):
        for slug, c in m.CONNECTORS.items():
            tools = m.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, slug)["result"]["tools"]
            if slug in m.CONNECTOR_STOPPED:
                self.assertEqual(tools, [])
                continue
            self.assertEqual([t["name"] for t in tools], [t["name"] for t in c["tools"]])
            for t in tools:
                self.assertTrue(t["title"] and t["annotations"]["readOnlyHint"] and len(t["name"]) <= 64)
                self.assertFalse(t["annotations"]["destructiveHint"])
                self.assertFalse(t["inputSchema"]["additionalProperties"])

    def test_no_crypto_paid_or_personal_words(self):
        for slug in m.CONNECTORS:
            text = json.dumps([m.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": x}, slug) for x in ("initialize", "tools/list")])
            with mock.patch.object(m, "PUBLIC_BASE_URL", "https://example.org"):
                text += m.connector_page(slug)
            for w in BANNED:
                self.assertNotIn(w, text.lower(), (slug, w))

    def test_connectors_do_not_reach_the_main_tools(self):
        r = m.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_data"}}, "patch")
        self.assertEqual(r["error"]["code"], -32602)
        r = m.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "plan_charging"}})
        self.assertEqual(r["error"]["code"], -32602)

    def test_over_http(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), next(v for v in vars(m).values() if isinstance(v, type) and hasattr(v, "do_POST")))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)

        def req(method, path, body=None):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=10)
            c.request(method, path, body, {"Content-Type": "application/json"})
            r = c.getresponse()
            return r.status, r.read().decode()
        for slug in m.CONNECTORS:
            code, body = req("POST", "/mcp/" + slug, json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}))
            self.assertEqual((code, json.loads(body)["result"]["serverInfo"]["name"]), (200, m.CONNECTORS[slug]["name"]))
            self.assertEqual(req("GET", "/mcp/" + slug)[0], 405)
            code, body = req("GET", "/connectors/" + slug)
            self.assertEqual(code, 200)
            self.assertEqual('id="privacy"' in body, slug not in m.CONNECTOR_STOPPED)
            self.assertIn(m.LEGAL_SUPPORT_EMAIL, body)
        self.assertEqual(req("POST", "/mcp/nope", "{}")[0], 404)


if __name__ == "__main__":
    unittest.main()
