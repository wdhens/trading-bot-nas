"""Offline tests for channel source tags (3.99.2)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PUBLIC_BASE_URL", "https://example.test")
from test_pay_server import m  # noqa: E402

BROWSER = "Mozilla/5.0 (X11; Linux x86_64) Chrome/120"


class SrcTags(unittest.TestCase):
    def setUp(self):
        m._SRC_HITS.clear()

    def test_counts_human_visit_on_route(self):
        m.count_src("/check?src=X", BROWSER)
        m.count_src("/check/token/base/0xabc?src=x", BROWSER)
        self.assertEqual(m._SRC_HITS["x"]["/check"], [2, 0])

    def test_v1_route_keeps_two_segments(self):
        m.count_src("/v1/verdict?token=0x1&src=hf", BROWSER)
        self.assertIn("/v1/verdict", m._SRC_HITS["hf"])

    def test_bad_tags_ignored(self):
        for bad in ("", "a b", "x" * 25, "-x", "<script>", "a/b"):
            m.count_src("/check?src=" + bad, BROWSER)
        m.count_src("/check", BROWSER)
        self.assertEqual(m._SRC_HITS, {})

    def test_caps(self):
        for i in range(100):
            for w in ("x", "hf", "gh"):
                m.count_src("/check?src=%s%d" % (w, i), BROWSER)
        self.assertEqual(len(m._SRC_HITS), m.SRC_TAG_CAP)
        m._SRC_HITS.clear()
        for i in range(60):
            m.count_src("/p%d?src=x" % i, BROWSER)          # pages that we don't have: one row together
        self.assertEqual(m._SRC_HITS["x"], {"other-page": [60, 0]})
        for f in m.FEEDS:
            m.count_src(f["path"] + "?src=x", BROWSER)
        self.assertEqual(len(m._SRC_HITS["x"]), min(40, 1 + len(m.FEEDS)))


if __name__ == "__main__":
    unittest.main()
