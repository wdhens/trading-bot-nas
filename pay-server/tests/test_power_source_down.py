"""Power price source down: visitors get plain words. Netherlands today: no power prices, no charge without its sources."""
import json, os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_attribution as a
m = a.m


class PowerSourceDown(a.Attribution):
    def setUp(self):
        real = m.build_feed_answer
        super().setUp()
        for p in (mock.patch.object(m, "build_feed_answer", real), mock.patch.dict(m._CACHE, {}, clear=True), mock.patch.dict(m._EU_ZONES, {}, clear=True),
                  mock.patch.object(m, "_http_get_json", mock.Mock(side_effect=OSError("HTTP Error 503")))):
            p.start()
            self.addCleanup(p.stop)

    def test_page_says_it_in_plain_dutch(self):
        code, body = self.get("/stroomprijs-vandaag")
        self.assertEqual(code, 503)
        self.assertIn("tijdelijk niet beschikbaar", body)
        self.assertNotIn("Error", body)
        code, body = self.get("/free/nl-energy-cost-summary")
        self.assertEqual(code, 503)
        self.assertIn("temporarily unavailable", json.loads(body)["error"])
        self.assertNotIn("HTTP Error", body)

    def test_netherlands_today_has_no_power_prices_and_is_not_charged_without_its_sources(self):
        settle = mock.Mock(return_value=(True, "", {"payer": "0x" + "1" * 40}))
        pay = {"PAYMENT-SIGNATURE": m._b64json({"x402Version": 2, "payload": {}, "accepted": {"network": "eip155:8453"}})}
        with mock.patch.object(m, "check_payload_matches", lambda *x: ""), mock.patch.object(m, "attach_discovery"), \
                mock.patch.object(m, "first_call_eligible", lambda *x: False), mock.patch.object(m, "verify_payment", lambda *x: (True, "")), \
                mock.patch.object(m, "settle_payment", settle), mock.patch.object(m, "record_sale"):
            with mock.patch.object(m.urllib.request, "urlopen", side_effect=OSError("down")):
                code, body = self.get("/v1/nl-today", **pay)
            self.assertEqual((code, json.loads(body)["charged"]), (502, False))
            settle.assert_not_called()
            with mock.patch.object(m.urllib.request, "urlopen"), mock.patch.object(m, "parse_meteoalarm", lambda *x: []), \
                    mock.patch.object(m, "fetch_ns_disruptions", lambda: []):
                code, body = self.get("/v1/nl-today", **pay)
        self.assertEqual(code, 200)
        self.assertNotIn("energy", json.loads(body)["data"])
        self.assertNotIn("eur_kwh", body)


# only the two tests above, not the inherited ones again
for name in [n for n in dir(a.Attribution) if n.startswith("test_")]:
    setattr(PowerSourceDown, name, None)
del name

if __name__ == "__main__":
    unittest.main()
