import hashlib, importlib.util, json, os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
def load(rows):
    d = tempfile.mkdtemp(); ed = os.path.join(d, "energy-calc"); os.makedirs(ed)
    json.dump(rows, open(os.path.join(ed, "affiliates.json"), "w"))
    os.environ.update(PAY_DATA_DIR=d)
    rel = sorted(os.listdir(os.path.join(HERE, "..", "releases")))[-1]
    spec = importlib.util.spec_from_file_location("srv_aff", os.path.join(HERE, "..", "releases", rel, "nas_pay_server.py"))
    m = importlib.util.module_from_spec(spec); sys.modules["srv_aff"] = m; spec.loader.exec_module(m)
    m.ENERGY_DIR = ed
    return m

class T(unittest.TestCase):
    def test_dormant_and_live(self):
        m = load([{"id": "a", "lang": "nl", "url": "", "pages": ["stroomprijs"], "text": "x"}])
        self.assertEqual(m.affiliate_block("stroomprijs", "nl"), "")
        self.assertEqual(m.with_affiliates("<body></body>", "stroomprijs", "nl"), "<body></body>")
        m = load([{"id": "a", "lang": "nl", "url": "https://x.example/r?c=1&d=2", "pages": ["stroomprijs"], "text": "T <b>"},
                  {"id": "bad", "lang": "nl", "url": "javascript:alert(1)", "pages": ["stroomprijs"], "text": "no"},
                  {"id": "q", "lang": "nl", "url": "https://x.example/\"onx", "pages": ["stroomprijs"], "text": "no"},
                  {"id": "c", "lang": "en", "url": "https://c.example/r", "pages": ["stablecoins"], "text": "C", "risk": True}])
        b = m.affiliate_block("stroomprijs", "nl")
        self.assertIn("#ad", b); self.assertIn('rel="sponsored nofollow noopener"', b)
        self.assertIn("&amp;d=2", b); self.assertNotIn("javascript", b); self.assertNotIn("onx", b); self.assertIn("T &lt;b&gt;", b)
        self.assertEqual(m.affiliate_block("stroomprijs", "en"), "")
        self.assertEqual(m.affiliate_block("stablecoins", "en"), "")                    # no paid link to a financial product
        out = m.with_affiliates("<main>p</main></body>", "stroomprijs", "nl")
        self.assertLess(out.index("affiliates"), out.index("</main>"))

    def test_no_exchange_link_in_the_file_or_from_an_old_copy(self):
        root = os.path.join(HERE, "..", "..")
        path = os.path.join(root, "energy-calc", "affiliates.json")
        raw = open(path, "rb").read()
        self.assertNotRegex(raw.decode().lower(), "bitvavo|lighter|\"risk\"")
        rel = json.load(open(os.path.join(HERE, "..", "latest.json")))["version"]
        self.assertIn(hashlib.sha256(raw).hexdigest(), open(os.path.join(HERE, "..", "releases", rel, "pay_tick.py")).read())   # else the NAS keeps the old copy
        old = json.loads(raw) + [{"id": i, "lang": l, "url": "https://e.example/?referral=1", "pages": ["stablecoins", "stroomprijs"], "risk": True, "text": "XCH"}
                                 for i, l in (("a", "en"), ("b", "nl"))]
        m = load(old)
        self.assertEqual(m.affiliate_block("stablecoins", "en"), "")
        nl = m.affiliate_block("stroomprijs", "nl")
        self.assertNotIn("XCH", nl)
        self.assertIn("vandebron.nl", nl)

if __name__ == "__main__":
    unittest.main()
