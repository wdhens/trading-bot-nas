"""3.132.0: sources whose terms are silent on resale are off sale; weather warnings follow MeteoAlarm's terms."""
import json
import time
import unittest
from unittest import mock

from test_pay_server import m

ATOM = """<feed xmlns="http://www.w3.org/2005/Atom" xmlns:cap="urn:oasis:names:tc:emergency:cap:1.2"><entry><title>Yellow Wind Warning issued for Netherlands - Zeeland</title>
<link href="https://evil.example/x"/><link href="https://feeds.meteoalarm.org/feeds/x?geocode=NL804"/><link type="application/cap+xml" href="https://feeds.meteoalarm.org/api/v1/warnings/feeds-netherlands/abc"/>
<cap:areaDesc>Zeeland</cap:areaDesc><cap:event>wind</cap:event><cap:severity>Moderate</cap:severity><cap:sent>2030-01-01T06:00:00+00:00</cap:sent>
<cap:onset>2030-01-01T10:00:00+00:00</cap:onset><cap:expires>2030-01-01T20:00:00+00:00</cap:expires><cap:identifier>1</cap:identifier></entry></feed>"""


class Warnings(unittest.TestCase):
    def full(self, age=0):
        row = m.parse_meteoalarm(ATOM, 1)[0]
        return {"feed": "eu_warnings", "read_at": int(time.time()) - age, "attribution": "EUMETNET \u2013 MeteoAlarm", "link": "https://www.meteoalarm.org",
                "disclaimer": m.WARN_DISCLAIMER, "countries": {"netherlands": {"source": "KNMI", "warnings": [row]}}}

    def test_each_warning_has_its_issue_time_and_the_original(self):
        row = self.full()["countries"]["netherlands"]["warnings"][0]
        self.assertEqual((row["issued"], row["original"]), ("2030-01-01T06:00:00+00:00", "https://feeds.meteoalarm.org/api/v1/warnings/feeds-netherlands/abc"))
        self.assertTrue(row["original_title"].startswith("Yellow Wind Warning issued"))

    def test_source_link_and_disclaimer(self):
        with mock.patch.object(m, "WARN_COUNTRIES", ["netherlands"]), mock.patch.object(m.urllib.request, "urlopen", side_effect=lambda *a, **k: m_resp()), \
                mock.patch.object(m.time, "sleep"):
            d = m.build_eu_warnings()
        self.assertEqual((d["attribution"], d["link"], d["countries"]["netherlands"]["source"]), ("EUMETNET \u2013 MeteoAlarm", "https://www.meteoalarm.org", "KNMI"))
        self.assertTrue(d["disclaimer"].startswith("Time delays between this website and the www.meteoalarm.org website are possible."))
        with mock.patch.object(m, "_cached", lambda *a: (self.full(), {})):
            one = m.build_eu_warnings_query({"country": "netherlands"})
        self.assertEqual((one["attribution"], one["disclaimer"], one["link"]), ("KNMI", m.WARN_DISCLAIMER, "https://www.meteoalarm.org"))
        self.assertFalse(set(m.WARN_COUNTRIES) - set(m.WARN_SERVICE))

    def test_never_older_than_ten_minutes(self):
        f = m.FEEDS_BY_PATH["/v1/eu-warnings"]
        self.assertLessEqual(240 + f["ttl"], 300)
        with mock.patch.object(m, "_cached", lambda *a: (self.full(500), {"stale": True})):
            self.assertRaises(RuntimeError, m.warnings_fresh)
            self.assertRaises(RuntimeError, m.build_eu_warnings_query, {"country": "netherlands"})


    def test_no_old_copy_when_the_source_is_down(self):
        f, now = m.FEEDS_BY_PATH["/v1/eu-warnings"], time.time()
        for key in ("eu_warnings", "eu_warnings_out"):
            m._CACHE[key] = {"ts": now - 600, "data": self.full(600)}
        self.addCleanup(m._CACHE.clear)
        with mock.patch.object(m, "build_eu_warnings", side_effect=OSError("down")):
            self.assertRaises(RuntimeError, m.build_feed_answer, f, None)
            self.assertRaises(RuntimeError, m.build_feed_answer, f, {"country": "netherlands"})
        self.assertEqual(m.answer_meta(f, {}, {}, billable=True)["max_staleness_seconds"], f["ttl"])
        self.assertEqual(m.max_stale("fx"), m.MAX_STALE_SEC)


class OffSale(unittest.TestCase):
    def test_no_alert_on_the_stopped_peg_check(self):
        body = {"feed": "/v1/stablecoins", "params": {"coin": "USDC"}, "field": "deviation_bps", "op": ">", "value": 50}
        self.assertIn("no longer for sale", m.alert_validate(body)[1])
        self.assertEqual(m.alert_validate(dict(body, params={"view": "chains"}, field="total"))[1], "")

    def test_peg_by_the_other_door(self):
        self.assertEqual(m.stop_reason("/v1/stablecoins", {"coin": "USDC"})[0], 410)
        self.assertEqual(m.stop_reason("/v1/stablecoins", {"coin": ["USDC"]})[0], 410)
        self.assertIsNone(m.stop_reason("/v1/stablecoins", {"view": "chains"}))
        self.assertIsNone(m.stop_reason("/v1/stablecoins", None))

    def test_no_public_text_names_the_stopped_sources_or_routes(self):
        text = m.llms_txt() + m.skill_md() + json.dumps([m._feed_public(f) for f in m.FEEDS]) + json.dumps(m.openapi_doc())
        for word in ("Lighter", "Hyperliquid", "mempool.space", "/v1/regime", "/v1/lighter", "/v1/brief", "/v1/btc-network", "/v1/nl-today", "/v1/stablecoin-peg", "stablecoins?coin"):
            self.assertNotIn(word, text)

    def test_sold_answers_do_not_ask_them(self):
        def ask(url, *a, **k):
            url = getattr(url, "full_url", url)
            for host in ("zklighter", "hyperliquid", "mempool.space", "ns.nl", "sui.io"):
                assert host not in url, url
            raise OSError("offline")
        with mock.patch.object(m.urllib.request, "urlopen", ask):
            for f in m.FEEDS:
                if f.get("builder") and f["path"] not in ("/v1/pass", "/v1/credit"):
                    m._CACHE.clear()
                    try:
                        f["builder"]()
                    except AssertionError:
                        raise
                    except Exception:  # noqa: BLE001 - offline, only who is asked counts
                        pass


class m_resp:
    def __enter__(self):
        import io
        return io.BytesIO(ATOM.encode())

    def __exit__(self, *a):
        return False


if __name__ == "__main__":
    unittest.main()
