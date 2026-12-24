"""3.117.0: token pages that can be found: question title, tested list, hub, symbol redirects, JSON-LD, visit counts."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PUBLIC_BASE_URL", "https://example.test")
from test_pay_server import m  # noqa: E402

A = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
B = "0x940181a94a35a4569e4529a3cdfb74e38fd98631"
TT = {"tested": True, "venue": "Uniswap v2", "buy_ok": True, "sell_ok": True, "buy_tax_pct": 0.0, "sell_tax_pct": 0.0,
      "round_trip_loss_pct": 0.6, "owner_can_trap_buyers": False, "sale_left_after_owner_exit_pct": None}


def row(addr, sym, dec="CAUTION", trade=TT, chain="base"):
    return {"key": "token:%s:%s" % (chain, addr), "subject": "token", "symbol": sym, "decision": dec, "confidence": 0.9, "reason": "r",
            "dims": {"contract": "elevated", "trading": "low", "liquidity": "low", "economic": "n/a"}, "trade": trade,
            "query": {"token": addr, "chain": chain}, "ts": int(time.time())}


class Pages(unittest.TestCase):
    def setUp(self):
        self.old = (m.CHECKER_ENABLED, dict(m.CHECKER_SYMBOLS))
        m.CHECKER_ENABLED = True
        m._CHECKER_STATE.update({"loaded": True, "results": {}, "day": "", "used": 0, "ip": {}})
        for r in (row(A, "USDC"), row(B, "AERO", "NO_MATERIAL_RED_FLAGS_DETECTED"), row("0x" + "1" * 40, "<script>x", trade=None)):
            m._CHECKER_STATE["results"][r["key"]] = r

    def tearDown(self):
        m.CHECKER_ENABLED = self.old[0]
        m.CHECKER_SYMBOLS.clear()
        m.CHECKER_SYMBOLS.update(self.old[1])

    def get(self, path):
        code, raw, _, h = m.checker_route(path, {}, "1.1.1.1")
        return code, raw.decode(), h

    def test_title_asks_the_question_only_when_a_sale_was_simulated(self):
        code, page, _ = self.get("/check/token/base/" + A)
        self.assertEqual(code, 200)
        self.assertIn("<title>Can you sell USDC (0x8335...2913)? Base token check,", page)
        _, page2, _ = self.get("/check/token/base/0x" + "1" * 40)
        self.assertNotIn("Can you sell", page2)

    def test_two_questions_are_answered_from_the_measurement_only(self):
        _, page, _ = self.get("/check/token/base/" + A)
        self.assertIn("<h2>Can you sell USDC?</h2><p>Measured on ", page)
        self.assertIn("<h2>Is USDC safe?</h2><p>No check can tell you that.", page)
        self.assertEqual(page.count("Trade test:"), 1)
        _, page2, _ = self.get("/check/token/base/0x" + "1" * 40)
        self.assertNotIn("Can you sell", page2)          # no sale was simulated: the question is not raised
        self.assertIn("A simulated buy and sale: not run", page2)
        r = row(A, "USDC", "AVOID", dict(TT, sell_ok=False))
        m._CHECKER_STATE["results"][r["key"]] = r
        _, page3, _ = self.get("/check/token/base/" + A)
        self.assertIn("could be bought but not sold", page3)
        self.assertIn("High risk found", page3)
        self.assertNotIn("avoid", page3.lower())

    def test_indexnow_sends_each_address_once_per_host(self):
        import json
        import tempfile
        from unittest import mock
        sent = []

        class Resp:
            status = 202
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake(req, timeout=0):
            sent.append(json.loads(req.data.decode()))
            return Resp()

        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "DATA_DIR", d), \
                mock.patch.object(m, "PUBLIC_BASE_URL", "https://example.test"), mock.patch.object(m.urllib.request, "urlopen", fake):
            self.assertEqual(m.indexnow_submit()["status"], 202)
            self.assertIn("https://example.test/check/token/base/" + A, sent[0]["urlList"])
            self.assertEqual(sent[0]["keyLocation"], "https://example.test/%s.txt" % m.INDEXNOW_KEY)
            self.assertIsNone(m.indexnow_submit())
            with mock.patch.object(m, "PUBLIC_BASE_URL", "https://new.test"):
                m.indexnow_submit()
            self.assertEqual(sent[1]["host"], "new.test")
            self.assertEqual(m.indexnow_summary()["new.test"]["last"]["status"], 202)

    def test_indexnow_never_sends_the_personal_address(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "DATA_DIR", d), \
                mock.patch.object(m.urllib.request, "urlopen") as post:
            for base in ("https://strawberryking.synology.me", "https://Strawberryking.Synology.me:443"):
                with mock.patch.object(m, "PUBLIC_BASE_URL", base):
                    self.assertIsNone(m.indexnow_submit())
            post.assert_not_called()
            self.assertEqual(m.indexnow_summary(), {})

    def test_pages_move_to_the_neutral_name_only_after_proof(self):
        import io
        import json
        import tempfile
        from unittest import mock
        old, new = "https://strawberryking.synology.me", "https://agentdatadesk.synology.me"
        posts, answer = [], {"text": "somebody else"}

        class Resp(io.BytesIO):
            status = 200

        def fake(req, timeout=0):
            if req.data:
                posts.append(json.loads(req.data.decode()))
                return Resp(b"")
            return Resp((m.ADDRESS_PROOF if req.full_url.startswith(old) else answer["text"]).encode())

        ips = {"strawberryking.synology.me": "192.0.2.1", "agentdatadesk.synology.me": "192.0.2.9"}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "DATA_DIR", d), mock.patch.object(m, "PUBLIC_BASE_URL", old), \
                mock.patch.dict(m._PAGES, {"proven_at": 0}), mock.patch.object(m.urllib.request, "urlopen", fake), \
                mock.patch.object(m.socket, "gethostbyname", ips.__getitem__):
            self.assertFalse(m.pages_address_check())                  # points elsewhere
            ips["agentdatadesk.synology.me"] = "192.0.2.1"
            self.assertFalse(m.pages_address_check())                  # another server answers
            self.assertEqual(m.pages_base(), old)
            self.assertIn('rel="canonical" href="%s/check/token/base/%s"' % (old, A), self.get("/check/token/base/" + A)[1])
            answer["text"] = m.ADDRESS_PROOF
            self.assertTrue(m.pages_address_check())
            for path in ("/check", "/check/tokens/base", "/check/token/base/" + A, "/check/sitemap.xml"):
                page = self.get(path)[1]
                self.assertIn(new, page)
                self.assertNotIn("strawberryking", page, path)
            self.assertEqual(m.PUBLIC_BASE_URL, old)                   # the paid feeds keep their catalogue address
            self.assertEqual(m.indexnow_submit()["status"], 200)
            self.assertEqual(posts[0]["host"], "agentdatadesk.synology.me")
            self.assertTrue(all(u.startswith(new) for u in posts[0]["urlList"]))
            m._PAGES["proven_at"] = 0                                  # a restart remembers it
            m.pages_address_load()
            self.assertEqual(m.pages_base(), new)
            m._PAGES["proven_at"] -= m.PAGES_KEEP_S + 1                # gone for days: back to the address that works
            self.assertEqual(m.pages_base(), old)

    def test_address_proof_is_served(self):
        self.assertEqual(self.get("/check/address-proof")[1], m.ADDRESS_PROOF)

    def test_indexnow_failure_is_tried_again(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as d, mock.patch.object(m, "DATA_DIR", d), \
                mock.patch.object(m, "PUBLIC_BASE_URL", "https://example.test"), \
                mock.patch.object(m.urllib.request, "urlopen", side_effect=OSError("down")):
            self.assertIsNone(m.indexnow_submit()["status"])
            self.assertIsNotNone(m.indexnow_submit())
            self.assertEqual(m.indexnow_summary()["example.test"]["accepted_urls"], 0)

    def test_hostile_symbol_is_dropped_everywhere(self):
        _, page, _ = self.get("/check/token/base/0x" + "1" * 40)
        self.assertNotIn("<script>x", page)
        self.assertNotIn("&lt;script&gt;x", page)
        self.assertEqual(page.count('application/ld+json'), 1)
        self.assertNotIn("</script><", page.split("ld+json")[1].split("</script>")[0])

    def test_tested_and_not_tested_lists(self):
        _, page, _ = self.get("/check/token/base/" + A)
        self.assertIn("What this check covered", page)
        self.assertIn("simulated on Uniswap v2", page)
        self.assertIn("What it did not cover", page)
        self.assertIn("Pools and exchanges we do not read", page)
        _, page2, _ = self.get("/check/token/base/0x" + "1" * 40)
        self.assertIn("A simulated buy and sale: not run", page2)

    def test_jsonld_has_date_and_canonical(self):
        _, page, _ = self.get("/check/token/base/" + A)
        self.assertIn('"dateModified": "', page)
        self.assertIn('"url": "https://example.test/check/token/base/' + A, page)

    def test_hub_lists_checked_tokens_and_is_in_sitemap(self):
        code, page, h = self.get("/check/tokens/base")
        self.assertEqual(code, 200)
        self.assertIn("/check/token/base/" + A, page)
        self.assertIn("/check/token/base/" + B, page)
        self.assertNotIn("<script>x", page)
        self.assertIn('content="index,follow"', page)
        self.assertIn("https://example.test/check/tokens/base", m.checker_sitemap())
        self.assertEqual(self.get("/check/tokens/mars")[0], 404)
        self.assertEqual(self.get("/check/tokens/BAD CHAIN")[0], 404)
        self.assertIn("/check/tokens/base", self.get("/check")[1])

    def test_can_mint_note(self):
        r = row(B, "AERO")
        r["reason"] = "contract: admin powers: can_mint"
        page = m.checker_result_page(r)
        self.assertLess(page.index("Trade test:"), page.index("More of this token can be created"))
        self.assertIn("by design", page)
        self.assertIn("the simulated sale above went through", page)
        bad = row("0x" + "3" * 40, "MINTY", trade=dict(TT, sell_ok=False))      # unknown token that cannot be sold: no reassurance
        bad["reason"] = r["reason"]
        page = m.checker_result_page(bad)
        self.assertIn("More of this token can be created", page)
        self.assertNotIn("by design", page)
        self.assertNotIn("went through", page)
        r["reason"] = "contract: admin powers: active_owner"
        self.assertNotIn("More of this token can be created", m.checker_result_page(r))

    def test_partial_sale_is_not_called_a_full_one(self):
        r = row(B, "AERO", trade=dict(TT, largest_sale_that_worked_pct=50))
        r["reason"] = "contract: admin powers: can_mint"
        page = m.checker_result_page(r)
        self.assertIn("only a sale of 50% of the purchase went through", page)
        self.assertNotIn("both went through", page)
        self.assertNotIn("the simulated sale above went through", page)

    def test_untested_chain_keeps_note_and_has_no_pay_button(self):
        page = m.checker_result_page(row(A, "X", trade=None, chain="polygon"))
        self.assertIn(m.html_escape(m.CHECK_UNTESTED_NOTE), page)
        self.assertNotIn('class="paybox"', page)

    def test_age_of_pool_money_is_listed_when_read(self):
        r = row(A, "USDC")
        self.assertNotIn("How long the money", m.checker_result_page(r))
        self.assertIn("more than an hour", m.checker_result_page(dict(r, pool_money="older")))
        self.assertIn("less than an hour before", m.checker_result_page(dict(r, pool_money="1 hour")))

    def test_noindex_results_stay_out_of_hub(self):
        r = row("0x" + "2" * 40, "GONE", dec="NO_CONTRACT")
        m._CHECKER_STATE["results"][r["key"]] = r
        self.assertNotIn("0x" + "2" * 40, self.get("/check/tokens/base")[1])

    def test_symbol_redirect_only_from_checked_table(self):
        m.CHECKER_SYMBOLS.clear()
        self.assertEqual(self.get("/check/token/base/AERO")[0], 400)
        m.CHECKER_SYMBOLS[("base", "AERO")] = B
        code, _, h = self.get("/check/token/base/aero")
        self.assertEqual((code, h["Location"]), (302, "/check/token/base/" + B))

    def test_dutch_pages_in_sitemap_counted_and_kept_over_a_restart(self):
        import tempfile
        from unittest import mock
        page = "/energie/thuisbatterij-na-saldering"
        with mock.patch.object(m, "ENERGY_LIVE", True):
            self.assertIn("https://example.test" + page + "<", m.checker_sitemap())
            self.assertIn("https://example.test/stroomprijs-vandaag<", m.checker_sitemap())
        with mock.patch.object(m, "ENERGY_LIVE", False):
            self.assertNotIn(page, m.checker_sitemap())
        with mock.patch.object(m, "CHECK_VISITS_PATH", os.path.join(tempfile.mkdtemp(), "v", "visits.json")):
            m._CHECK_VISITS.update(days={}, pages={}, ok=True)
            m.check_visit(page, "Mozilla/5.0", "https://www.google.nl/")
            m.check_visit(page, "python-requests/2", None)
            m.check_visit(page, None, None)
            m.check_visits_save()
            m._CHECK_VISITS.update(days={}, pages={}, ok=False)
            m.check_visits_load()
        s = m.check_visits_summary()
        self.assertEqual(list(s["by_day"].values()), [{"battery_nl|search": 1, "battery_nl|script_bot": 2}])
        self.assertEqual(s["top_pages"][page], {"human": 1, "crawler": 2})

    def test_visit_classes(self):
        c = m.check_source_class
        self.assertEqual(c("Mozilla/5.0 (compatible; Googlebot/2.1)", None), "search_bot")
        self.assertEqual(c("GPTBot/1.0", None), "ai_bot")
        self.assertEqual(c("Mozilla/5.0", "https://www.google.com/"), "search")
        self.assertEqual(c("Mozilla/5.0", "https://chatgpt.com/"), "ai")
        self.assertEqual(c("Mozilla/5.0", "https://t.co/x"), "social")
        self.assertEqual(c("Mozilla/5.0", None), "direct")
        m._CHECK_VISITS.update(days={}, pages={})
        m.check_visit("/check/token/base/" + A, "Mozilla/5.0", "https://www.bing.com/")
        m.check_visit("/check/token/base/" + A, "Googlebot/2.1", None)
        s = m.check_visits_summary()
        day = next(iter(s["by_day"]))
        self.assertEqual(s["by_day"][day], {"token|search": 1, "token|search_bot": 1})
        self.assertEqual(s["top_pages"]["/check/token/base/" + A], {"human": 1, "crawler": 1})


if __name__ == "__main__":
    unittest.main()


class Coverage(unittest.TestCase):
    def test_baked_rows_parse_and_symbol_table_points_at_known_rows(self):
        rows = {**m.census_results(), **m.census_results(m.COVERAGE_FINDINGS)}
        self.assertEqual(len(rows), 122)
        self.assertFalse({"CLANK", "NOB"} & {r["symbol"] for r in rows.values()})
        for (chain, sym), addr in m.CHECKER_SYMBOLS.items():
            self.assertRegex(addr, r"^0x[0-9a-f]{40}$")
            r = rows.get(m.checker_key("token", chain, addr))
            self.assertIsNotNone(r, sym)
            self.assertEqual(r["symbol"].upper(), sym)
        for r in m.census_results(m.COVERAGE_FINDINGS).values():
            self.assertIn("pool_money", r)                 # else the clean ones would count as answers from before 3.115.5
        for r in rows.values():
            self.assertEqual(r["query"]["token"], r["query"]["token"].lower())
            self.assertIn(r["decision"], ("AVOID", "CAUTION", "NO_MATERIAL_RED_FLAGS_DETECTED"))
