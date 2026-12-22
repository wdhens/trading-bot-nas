"""Offline tests for tools/desk_report.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import desk_report as d  # noqa: E402

STATS = {"version": "3.100.1", "external": {"wallets_short": {"0xeda6...d776": 44, "0x171d...0fca": 30, "0x20bb...ba1e": 21, "0xef15...266b": 11, "0xa1d1...1978": 5, "0xfd42...e82e": 1, "0x6c57...40f3": 1, "g": 2, "h": 1, "i": 1, "j": 1, "k": 1}},
         "src_hits": {"hf": {"/check": [3, 1]}}, "free_page_hits": {"/check": 7}}


class Desk(unittest.TestCase):
    def test_split_matches_review(self):
        s = d.organic_split(STATS["external"])
        self.assertEqual((s["verifier_calls"], s["organic_calls"], s["organic_wallets"]), (102, 6, 5))

    def test_report_uses_organic_numbers(self):
        t = d.build(STATS, "2026-12-22")
        self.assertIn("6 calls from 5 wallets", t)
        self.assertIn("- hf: 3 / 1", t)
        self.assertNotIn("12 outside", t)

    def test_new_busy_wallet_flagged_not_hidden(self):
        s = d.organic_split({"wallets_short": {"0xeda6...d776": 40, "new": 9}})
        self.assertEqual(s["check"], {"new": 9})
        self.assertEqual(s["organic_calls"], 9)

    def test_server_classification_wins(self):
        st = {"version": "3.101.0", "external": {"organic": {"sales": 6, "verification_sales": 113, "paying_wallets": 5, "repeat_wallets": 1,
                                                              "regular_buyers": 0, "wallets_short": {"w1": 3, "w2": 1}}}}
        t = d.build(st, "2026-12-22")
        self.assertIn("6 calls from 5 wallets", t)
        self.assertIn("server's own classification", t)
        self.assertIn("Regular buyers (paid on several different days): 0", t)

    def test_old_server_split_not_trusted(self):
        st = {"version": "3.93.0", "external": {"organic": {"sales": 13, "verification_sales": 106, "paying_wallets": 8},
                                                "wallets_short": {"0xa1d1...1978": 5, "0xaaaa...bbbb": 1}}}
        t = d.build(st, "2026-12-22")
        self.assertNotIn("13 calls", t)
        self.assertIn("1 calls from 1 wallets", t)

    def test_no_src_yet(self):
        self.assertIn("none yet", d.build({"version": "x", "external": {}}, "2026-12-22"))


if __name__ == "__main__":
    unittest.main()
