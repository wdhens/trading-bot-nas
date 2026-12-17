import importlib.util, json, os, sys, tempfile, unittest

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
        self.assertIn("risky", m.affiliate_block("stablecoins", "en"))
        out = m.with_affiliates("<main>p</main></body>", "stroomprijs", "nl")
        self.assertLess(out.index("affiliates"), out.index("</main>"))

if __name__ == "__main__":
    unittest.main()
