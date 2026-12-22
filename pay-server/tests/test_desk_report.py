"""Offline tests for tools/desk_report.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import desk_report as d  # noqa: E402

STATS = {"version": "3.100.1", "external": {"wallets_short": {"a": 44, "b": 30, "c": 21, "e": 11, "f": 5, "g": 2, "h": 1, "i": 1, "j": 1, "k": 1, "l": 1, "m": 1}},
         "src_hits": {"hf": {"/check": [3, 1]}}, "free_page_hits": {"/check": 7}}


class Desk(unittest.TestCase):
    def test_split_matches_review(self):
        s = d.organic_split(STATS["external"])
        self.assertEqual((s["verifier_calls"], s["organic_calls"], s["organic_wallets"]), (106, 13, 8))

    def test_report_uses_organic_numbers(self):
        t = d.build(STATS, "2026-12-22")
        self.assertIn("13 calls from 8 wallets", t)
        self.assertIn("- hf: 3 / 1", t)
        self.assertNotIn("12 outside", t)

    def test_no_src_yet(self):
        self.assertIn("none yet", d.build({"version": "x", "external": {}}, "2026-12-22"))


if __name__ == "__main__":
    unittest.main()
