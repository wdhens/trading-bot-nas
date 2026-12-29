"""3.131.1: a caller without free answers left gets the price before any work is done, and the number of requests at once has a limit."""
import http.client, json, os, socket, sys, tempfile, threading, time, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PUBLIC_BASE_URL", "https://example.test")
import test_pay_server as base
m = base.m
UA = {"User-Agent": "Mozilla/5.0 test"}


class Limits(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.trials = os.path.join(t.name, "t.json")
        self.builds, self.fail, self.gate = [], False, None

        def build(feed, params):
            self.builds.append(params)
            if self.gate:
                self.gate.wait(10)
            if self.fail:
                raise RuntimeError("source down")
            return {"params": params}, {"age_sec": 0}
        for p in (mock.patch.object(m, "TRIAL_PATH", self.trials), mock.patch.object(m, "build_feed_answer", build)):
            p.start()
            self.addCleanup(p.stop)
        getattr(m, "_TRIAL_REFUNDS", {}).clear()

    def serve(self):
        srv = m.BoundedThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv

    def get(self, srv, path="/v1/eu-warnings?country=NL&trial=1"):
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=20)
        c.request("GET", path, headers=UA)
        r = c.getresponse()
        return r.status, r.read().decode()

    def test_no_work_for_a_used_up_trial(self):
        srv = self.serve()
        for _ in range(m.TRIAL_PER_CLIENT):
            self.assertEqual(self.get(srv)[0], 200)
        for _ in range(10):
            st, body = self.get(srv)
            self.assertEqual(st, 402)
        self.assertTrue(json.loads(body)["error"].startswith("Free trial used up"))
        self.assertEqual(len(self.builds), m.TRIAL_PER_CLIENT)

    def test_no_work_for_a_used_up_trial_over_mcp(self):
        m._MCP_CTX.ip = "203.0.113.90"
        self.addCleanup(setattr, m._MCP_CTX, "ip", "")
        for _ in range(m.TRIAL_PER_CLIENT):
            self.assertIn("trial", m.mcp_tool_get_data({"feed": "/v1/fear-greed"}))
        for _ in range(10):
            self.assertFalse(m.mcp_tool_get_data({"feed": "/v1/fear-greed"})["paid"])
        self.assertEqual(len(self.builds), m.TRIAL_PER_CLIENT)

    def test_many_at_once_do_not_get_past_the_limit(self):
        srv, self.gate, codes = self.serve(), threading.Event(), []
        ts = [threading.Thread(target=lambda: codes.append(self.get(srv)[0])) for _ in range(20)]
        [t.start() for t in ts]
        time.sleep(1)
        self.gate.set()
        [t.join() for t in ts]
        self.assertEqual(len(self.builds), m.TRIAL_PER_CLIENT)
        self.assertEqual((codes.count(200), codes.count(402)), (m.TRIAL_PER_CLIENT, 20 - m.TRIAL_PER_CLIENT))

    def test_a_failed_answer_is_given_back_but_not_for_ever(self):
        srv, self.fail = self.serve(), True
        self.assertEqual(self.get(srv)[0], 502)
        self.fail = False
        self.assertEqual(json.loads(self.get(srv)[1])["trial"]["free_answers_left"], m.TRIAL_PER_CLIENT - 1)
        self.fail = True
        codes = [self.get(srv)[0] for _ in range(40)]
        self.assertEqual(codes[-1], 402)
        self.assertLessEqual(len(self.builds), 1 + m.TRIAL_PER_CLIENT + m.TRIAL_REFUNDS_PER_DAY)

    def test_requests_at_once_have_a_limit_and_slots_come_back(self):
        with mock.patch.object(m, "MAX_CONNECTIONS", 3):
            srv = self.serve()
        port, held = srv.server_address[1], []
        for _ in range(3):                                      # three connections that send nothing hold a slot each
            held.append(socket.create_connection(("127.0.0.1", port), 5))
        time.sleep(0.3)
        s = socket.create_connection(("127.0.0.1", port), 5)
        self.assertTrue(s.recv(200).startswith(b"HTTP/1.1 503"))
        s.close()
        [h.close() for h in held]
        time.sleep(0.3)
        for _ in range(8):
            self.assertEqual(self.get(srv, "/robots.txt")[0], 200)


if __name__ == "__main__":
    unittest.main()
