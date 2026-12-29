"""Power exchange prices left the free places. Netherlands today: no power prices, no charge without its sources."""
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

    def test_free_places_give_no_prices_and_ask_no_source(self):
        code, body = self.get("/stroomprijs-vandaag")
        self.assertEqual(code, 200)
        self.assertIn("Wanneer is stroom goedkoop?", body)
        self.assertNotRegex(body, r"\d,\d|\u20ac|EUR|Error")
        self.assertIn('rel="canonical" href="' + m.pages_base() + '/stroomprijs-vandaag"', body)
        code, body = self.get("/free/nl-energy-cost-summary")
        self.assertEqual(code, 410)
        self.assertIn("has stopped", json.loads(body)["error"])
        sample = m.flex_sample_page() + m.FLEX_SAMPLE_MD + json.dumps(m.FLEX_SAMPLE_DATA)
        for word in ("day-ahead", "day_ahead", "EUR/MWh"):
            self.assertNotIn(word, sample)
        m._http_get_json.assert_not_called()


# only the tests above, not the inherited ones again
for name in [n for n in dir(a.Attribution) if n.startswith("test_")]:
    setattr(PowerSourceDown, name, None)
del name

if __name__ == "__main__":
    unittest.main()
