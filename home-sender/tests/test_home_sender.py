import importlib.util
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


hs = _load("home_sender", os.path.join(ROOT, "home-sender", "home_sender.py"))
srv = _load("nas_pay_server", os.path.join(ROOT, "pay-server", "releases", "pay-20261209-2100", "nas_pay_server.py"))


class SenderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        hs.DIR = self.tmp
        hs.KEY = os.path.join(self.tmp, "key.seed")
        hs.STATE = os.path.join(self.tmp, "state.json")
        self.sent = []

    def sender(self, body):
        self.sent.append(body)
        return 202, ""

    def env(self):
        return {"HOME_SOLAR_SOURCE": "enphase", "HOME_SOLAR_KWP": "4.0", "HOME_SOLAR_ZONE": "NL"}

    def test_off_without_source(self):
        self.assertIsNone(hs.tick(env={}, sender=self.sender))

    def test_mean_of_bucket_is_signed_and_server_accepts_it(self):
        t0 = 1781085600  # 2026-06-10 10:00 UTC, sun up in NL
        watts = iter([1000, 2000, 3000, 500])
        volts = iter([230.0, 232.0, 234.0, 231.0])
        for i in range(4):  # samples at 10:00, 10:05, 10:10 -> sent at 10:15
            hs.tick(env=self.env(), now=t0 + i * 300, reader=lambda e, s: next(watts),
                    sender=self.sender, volt_reader=lambda e, s: next(volts))
        self.assertEqual(len(self.sent), 1)
        body = self.sent[0]
        self.assertEqual(body["bucket"], t0 + 900)
        self.assertEqual(body["readings"], {"solar_w_per_kwp": 500.0, "voltage_v": 232.0})
        rec, err = srv.validate_contribution(body, now=t0 + 900)
        self.assertEqual(err, "")
        self.assertEqual(rec["zone"], "NL")

    def test_bad_read_does_not_send_or_crash(self):
        def boom(e, s):
            raise OSError("down")
        note = hs.tick(env=self.env(), now=1781085600, reader=boom, sender=self.sender, volt_reader=None)
        self.assertIn("read failed", note)
        self.assertEqual(self.sent, [])

    def test_stale_bucket_is_dropped(self):
        t0 = 1781085600
        hs.tick(env=self.env(), now=t0, reader=lambda e, s: 800, sender=self.sender, volt_reader=None)
        hs.tick(env=self.env(), now=t0 + 4 * 3600, reader=lambda e, s: 800, sender=self.sender, volt_reader=None)
        self.assertEqual(self.sent, [])

    def test_key_is_stable(self):
        a = hs.key_seed()
        self.assertEqual(a, hs.key_seed())
        self.assertEqual(len(hs.ed_public(a)), 32)


class EnphaseTokenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        hs.DIR = self.tmp
        self.calls = []
        self._orig = (hs._get_json, hs.fetch_envoy_token, hs.envoy_session)
        self.good = None

        def session(host, tok):
            import urllib.error
            if self.good is not None and tok != self.good:
                raise urllib.error.HTTPError("check_jwt", 401, "no", {}, None)
            return "sessionId=abc"
        hs.envoy_session = session

    def tearDown(self):
        hs._get_json, hs.fetch_envoy_token, hs.envoy_session = self._orig

    def fake_gateway(self, good_token):
        import urllib.error

        def get_json(url, timeout=15, headers=None, lan=False):
            self.calls.append((headers or {}).get("Authorization"))
            if (headers or {}).get("Authorization") != "Bearer " + good_token:
                raise urllib.error.HTTPError(url, 401, "no", {}, None)
            return {"wattsNow": 1234}
        return get_json

    def test_fetches_token_with_account_and_caches_it(self):
        fetched = []
        hs._get_json = self.fake_gateway("a.b.c")
        hs.fetch_envoy_token = lambda env, host: fetched.append(host) or "a.b.c"
        env = {"ENPHASE_EMAIL": "x@example.test", "ENPHASE_PASSWORD": "pw", "ENVOY_HOST": "10.0.0.5"}
        self.assertEqual(hs.read_enphase(env, {}), 1234.0)
        self.assertEqual(hs.read_enphase(env, {}), 1234.0)
        self.assertEqual(fetched, ["10.0.0.5"])  # second read uses the cached token

    def test_expired_cached_token_is_renewed_once(self):
        with open(os.path.join(self.tmp, hs.TOKEN_FILE_NAME), "w") as f:
            f.write("old.old.old")
        hs._get_json = self.fake_gateway("new.new.new")
        hs.fetch_envoy_token = lambda env, host: "new.new.new"
        env = {"ENPHASE_EMAIL": "x@example.test", "ENPHASE_PASSWORD": "pw", "ENVOY_HOST": "10.0.0.5"}
        self.assertEqual(hs.read_enphase(env, {}), 1234.0)
        self.assertEqual(self.calls[-1], "Bearer new.new.new")  # both endpoints tried with the old one first

    def test_no_credentials_gives_clear_error(self):
        hs._get_json = self.fake_gateway("a.b.c")
        env = {"ENVOY_HOST": "10.0.0.5", "HOME_SOLAR_SOURCE": "enphase", "ENPHASE_PASSWORD": "  ",
               "enphase_email": "secret@example.test"}
        with self.assertRaises(RuntimeError) as cm:
            hs.read_enphase(env, {})
        msg = str(cm.exception)
        self.assertIn("missing: ENPHASE_EMAIL, ENPHASE_PASSWORD", msg)
        self.assertIn("similar: enphase_email", msg)
        self.assertNotIn("secret", msg)  # names only, never values

    def test_serial_in_envoy_token_is_ignored_when_account_is_set(self):
        hs._get_json = self.fake_gateway("a.b.c")
        hs.fetch_envoy_token = lambda env, host: "a.b.c"
        env = {"ENVOY_TOKEN": "122301234567", "ENPHASE_EMAIL": "x@example.test", "ENPHASE_PASSWORD": "pw",
               "ENVOY_HOST": "10.0.0.5"}
        self.assertEqual(hs.read_enphase(env, {}), 1234.0)

    def test_serial_as_token_without_account_says_so(self):
        with self.assertRaises(RuntimeError) as cm:
            hs.read_enphase({"ENVOY_TOKEN": "122301234567", "ENVOY_HOST": "10.0.0.5"}, {})
        self.assertIn("serial", str(cm.exception))

    def test_stale_cached_token_rejected_at_check_jwt_is_renewed(self):
        with open(os.path.join(self.tmp, hs.TOKEN_FILE_NAME), "w") as f:
            f.write("old.old.old")
        self.good = "new.new.new"
        hs._get_json = self.fake_gateway("new.new.new")
        hs.fetch_envoy_token = lambda env, host: "new.new.new"
        env = {"ENPHASE_EMAIL": "x@example.test", "ENPHASE_PASSWORD": "pw", "ENVOY_HOST": "10.0.0.5"}
        self.assertEqual(hs.read_enphase(env, {}), 1234.0)

    def test_production_json_fallback(self):
        import urllib.error

        def get_json(url, timeout=15, headers=None, lan=False):
            if url.endswith("/api/v1/production"):
                raise urllib.error.HTTPError(url, 401, "no", {}, None)
            return {"production": [{"type": "inverters", "wNow": 777}]}
        hs._get_json = get_json
        hs.fetch_envoy_token = lambda env, host: "a.b.c"
        env = {"ENPHASE_EMAIL": "x@example.test", "ENPHASE_PASSWORD": "pw", "ENVOY_HOST": "10.0.0.5"}
        self.assertEqual(hs.read_enphase(env, {}), 777.0)

    def test_old_firmware_needs_no_token(self):
        hs._get_json = lambda url, timeout=15, headers=None, lan=False: {"wattsNow": 50}
        self.assertEqual(hs.read_enphase({"ENVOY_HOST": "10.0.0.5"}, {}), 50.0)


if __name__ == "__main__":
    unittest.main()
