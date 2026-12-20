import importlib.util, json, os, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
REL = os.environ.get("PAY_RELEASE_DIR") or os.path.join(HERE, "..", "releases", json.load(open(os.path.join(HERE, "..", "latest.json")))["version"])
sp = importlib.util.spec_from_file_location("srv_gw", os.path.join(REL, "nas_pay_server.py"))
m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m)

class T(unittest.TestCase):
    def setUp(self):
        m.GATEWAYS["autonomo"]["secret"] = "s3cret"
        m.GATEWAYS["rapidapi"]["secret"] = "rapid"

    def test_off_without_secret(self):
        m.GATEWAYS["autonomo"]["secret"] = ""
        self.assertEqual(m.gateway_match({"X-Autonomo-Secret": ""}, {"key": "fx", "path": "/v1/fx"}), "")

    def test_autonomo_all_feeds_but_tokens(self):
        h = {"X-Autonomo-Secret": "s3cret"}
        self.assertEqual(m.gateway_match(h, {"key": "regime", "path": "/v1/regime"}), "autonomo")
        self.assertEqual(m.gateway_match(h, {"key": "pass", "path": "/v1/pass"}), "")
        self.assertEqual(m.gateway_match({"X-Autonomo-Secret": "wrong"}, {"key": "fx", "path": "/v1/fx"}), "")

    def test_rapidapi_only_non_trading(self):
        h = {"X-RapidAPI-Proxy-Secret": "rapid"}
        self.assertEqual(m.gateway_match(h, {"key": "fx", "path": "/v1/fx"}), "rapidapi")
        self.assertEqual(m.gateway_match(h, {"key": "regime", "path": "/v1/regime"}), "")

if __name__ == "__main__":
    unittest.main()
