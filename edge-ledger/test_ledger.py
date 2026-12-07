import os, sys, json, tempfile, unittest
from datetime import date, datetime, timedelta
sys.path.insert(0, os.path.dirname(__file__))
os.environ["EDGE_LEDGER_DIR"] = tempfile.mkdtemp()
import ledger

class T(unittest.TestCase):
    def test_rfc8032_vector(self):
        seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        self.assertEqual(ledger.pub_of(seed).hex(), "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        sig = ledger.sign(seed, b"")
        self.assertTrue(ledger.verify(ledger.pub_of(seed), b"", sig))
        self.assertFalse(ledger.verify(ledger.pub_of(seed), b"x", sig))
    def test_chain_and_tamper(self):
        ledger.append({"type": "snapshot", "source": "a"}); ledger.append({"type": "snapshot", "source": "b"})
        self.assertTrue(ledger.cmd_verify())
        f = ledger._p("chain.jsonl"); s = open(f).read().replace('"a"', '"z"'); open(f, "w").write(s)
        self.assertFalse(ledger.cmd_verify())
    def test_forecast_and_score(self):
        os.environ["EDGE_LEDGER_DIR"] = ledger.DIR = tempfile.mkdtemp()
        today = datetime.now(ledger.AMS).date(); fake = {}
        for k in range(-14, 1):
            for h in range(24): fake[(today + timedelta(k), h)] = 50 + h + k % 3
        ledger.hourly_prices = lambda days_back=14: dict(fake)
        ledger.cmd_forecast()
        fs = [e for e in ledger.entries() if e["type"] == "forecast"]
        self.assertEqual([f["target"] for f in fs], [str(today + timedelta(1)), str(today + timedelta(2))][-len(fs):])
        self.assertTrue(all(len(f["values"]) == 24 for f in fs))
        self.assertTrue(ledger.cmd_verify())
if __name__ == "__main__": unittest.main()
