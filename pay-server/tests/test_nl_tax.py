"""Offline tests for the NL tax routes inside the pay server (nas_pay_server.py, section NL TAX PARAMETERS)."""
import importlib.util, json, os, sys, tempfile, unittest, urllib.parse
HERE = os.path.dirname(os.path.abspath(__file__))
REL = os.environ.get("PAY_RELEASE_DIR") or os.path.join(
    HERE, "..", "releases", json.load(open(os.path.join(HERE, "..", "latest.json")))["version"])
os.environ.setdefault("PAY_DATA_DIR", tempfile.mkdtemp())
_sp = importlib.util.spec_from_file_location("nas_pay_server_nltax", os.path.join(REL, "nas_pay_server.py"))
A = importlib.util.module_from_spec(_sp); sys.modules["nas_pay_server_nltax"] = A; _sp.loader.exec_module(A)

def rec(article, params, tables=None, h="h1", ver="2026-02-21_0"):
    return {"article": article, "title": "t", "parameters": params, "tables": tables or [], "tables_method": None,
            "in_force_from": "2026-01-01", "changed_by": "Stcrt.2025-1", "url": "u", "text_hash": h, "version": ver}

P = lambda n, v, s="verified": {"name": n, "value": v, "unit": "EUR", "condition": None, "quote": "q", "status": s}

class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        with open(os.path.join(self.d, "BWBR0011353_2026-02-21_0.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps(rec("Artikel 8.11", [P("arbeidskorting maximum", "€ 5.685"), P("x", "1", "needs_review")])) + "\n")
            f.write(json.dumps(rec("Artikel 2.10", [], [{"columns": [], "rows": [["a", "b"]]}])) + "\n")
        with open(os.path.join(self.d, "BWBR0011353_2027-01-01_0.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps(rec("Artikel 8.11", [P("arbeidskorting maximum", "€ 5.800")], h="h2", ver="2027-01-01_0")) + "\n")
        with open(os.path.join(self.d, "changes_BWBR0011353_2026-02-21_0_2027-01-01_0.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"article": "Artikel 8.11", "change": "changed"}) + "\n")
        self.c = A.NlTaxCatalog(self.d)

    def test_validation(self):
        self.assertEqual(A.nl_tax_validate_request("parameters", {"law": "IB", "year": "2026"})[0], 200)
        for bad in [("parameters", {"law": "xx", "year": "2026"}), ("parameters", {"law": "ib", "year": "26"}),
                    ("parameters", {"law": "ib", "year": "2026", "evil": "1"}), ("table", {"law": "ib", "year": "2026", "article": "2.10;drop"}),
                    ("nope", {}), ("parameters", {"law": "ib", "year": "2026", "q": "<script>"})]:
            code, body = A.nl_tax_validate_request(*bad); self.assertEqual(code, 400); self.assertFalse(body["charged"])

    def test_year_picks_version(self):
        self.assertEqual(self.c.handle("parameters", {"law": "ib", "year": "2026"})[1]["parameters"][0]["value"], "€ 5.685")
        self.assertEqual(self.c.handle("parameters", {"law": "ib", "year": "2027"})[1]["parameters"][0]["value"], "€ 5.800")
        self.assertEqual(self.c.handle("parameters", {"law": "ib", "year": "2024"})[0], 404)
        self.assertEqual(self.c.handle("parameters", {"law": "ib", "year": "2030"})[0], 404)

    def test_verified_only_by_default(self):
        self.assertEqual(self.c.handle("parameters", {"law": "ib", "year": "2026"})[1]["count"], 1)
        self.assertEqual(self.c.handle("parameters", {"law": "ib", "year": "2026", "include": "unverified"})[1]["count"], 2)
        self.assertEqual(self.c.handle("parameters", {"law": "ib", "year": "2026", "q": "arbeidskorting"})[1]["count"], 1)

    def test_table_and_changes(self):
        self.assertEqual(self.c.handle("table", {"law": "ib", "year": "2026", "article": "2.10"})[1]["tables"][0]["rows"], [["a", "b"]])
        self.assertEqual(self.c.handle("table", {"law": "ib", "year": "2026", "article": "9.99"})[0], 404)
        self.assertEqual(self.c.handle("changes", {"law": "ib", "from": "2026", "to": "2027"})[1]["count"], 1)
        self.assertEqual(self.c.handle("changes", {"law": "ob", "from": "2026", "to": "2027"})[0], 404)
        self.assertIn("ib", self.c.handle("laws", {})[1]["laws"])




class Integration(T):
    def test_hidden_from_public_lists(self):
        paths = {f["path"] for f in A.FEEDS}
        self.assertFalse([p for p in paths if "nl-tax" in p])
        for doc in (json.dumps(A.openapi_doc()), A.llms_txt(), json.dumps(A.well_known_x402())):
            self.assertNotIn("nl-tax", doc)
        tax = {p: f for p, f in A.HIDDEN_FEEDS_BY_PATH.items() if "/nl-tax/" in p}   # 3.43.0 adds dark energy routes
        self.assertEqual(sorted(tax), ["/v1/nl-tax/changes", "/v1/nl-tax/parameters", "/v1/nl-tax/table"])
        self.assertEqual({p.rsplit("/", 1)[1]: f["price"] for p, f in tax.items()},
                         {"parameters": "3000", "table": "3000", "changes": "10000"})

    def test_hook_validates_before_payment(self):
        v = A.HIDDEN_FEEDS_BY_PATH["/v1/nl-tax/parameters"]["validate"]
        self.assertEqual(v({"law": ["ib"], "year": ["2026"]})[0]["law"], "ib")
        self.assertIsNone(v({"law": ["ib"], "year": ["2026", "2027"]})[0])
        self.assertIsNone(v({"law": ["zz"], "year": ["2026"]})[0])

    def test_builder_raises_when_no_data_so_nothing_is_charged(self):
        A.NL_TAX_DATA_DIR = self.d
        b = A.HIDDEN_FEEDS_BY_PATH["/v1/nl-tax/parameters"]["qbuilder"]
        self.assertEqual(b({"law": "ib", "year": "2026"})["count"], 1)
        with self.assertRaises(RuntimeError):
            b({"law": "ib", "year": "2030"})
        A.NL_TAX_DATA_DIR = os.path.join(self.d, "missing")
        self.assertEqual(A.NlTaxCatalog(A.NL_TAX_DATA_DIR).versions, {})

    def test_dir_is_never_written(self):
        before = sorted(os.listdir(self.d)); self.c.handle("parameters", {"law": "ib", "year": "2026"})
        self.assertEqual(before, sorted(os.listdir(self.d)))

if __name__ == "__main__": unittest.main()
