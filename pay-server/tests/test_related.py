"""3.83.0: related routes in paid answers point at real routes and only appear on billable answers."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pay_server as t  # noqa: E402  (loads the newest release as module m)

m = t.m


class RelatedTests(unittest.TestCase):
    def test_targets_exist(self):
        paths = set(m.FEEDS_BY_PATH)
        for src, items in m.RELATED_ROUTES.items():
            self.assertIn(src, paths)
            for p, why in items:
                self.assertIn(p, paths)
                self.assertNotEqual(p, src)
                self.assertTrue(why)

    def test_only_on_billable(self):
        feed = m.FEEDS_BY_PATH["/v1/stablecoins"]
        paid = m.answer_meta(feed, {}, {}, billable=True)
        free = m.answer_meta(feed, {}, {}, billable=False)
        self.assertEqual(len(paid["related"]), 1)
        self.assertNotIn("related", free)

    def test_other_routes_unchanged(self):
        feed = m.FEEDS_BY_PATH["/v1/fx"]
        self.assertNotIn("related", m.answer_meta(feed, {}, {}, billable=True))


if __name__ == "__main__":
    unittest.main()
