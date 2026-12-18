"""Spoofed X-Forwarded-For must not give a caller a fresh identity (free trial, first-call price)."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pay_server as base
m = base.m


class H:
    def __init__(self, peer, headers):
        self.client_address = (peer, 1234)
        self.headers = headers
    _client_ip = m.Handler._client_ip


class ClientIp(unittest.TestCase):
    def test_public_peer_ignores_headers(self):
        h = H("8.8.8.8", {"X-Forwarded-For": "1.2.3.4", "X-Real-IP": "5.6.7.8"})
        self.assertEqual(h._client_ip(), "8.8.8.8")

    def test_proxy_appended_entry_wins_over_client_supplied(self):
        h = H("127.0.0.1", {"X-Forwarded-For": "1.2.3.4, 198.51.100.7"})
        self.assertEqual(h._client_ip(), "198.51.100.7")

    def test_private_peer_without_xff_uses_real_ip_then_peer(self):
        self.assertEqual(H("192.168.1.5", {"X-Real-IP": "198.51.100.8"})._client_ip(), "198.51.100.8")
        self.assertEqual(H("192.168.1.5", {})._client_ip(), "192.168.1.5")

    def test_mapped_loopback_is_trusted(self):
        self.assertEqual(H("::ffff:127.0.0.1", {"X-Forwarded-For": "198.51.100.7"})._client_ip(), "198.51.100.7")

    def test_non_ascii_admin_token_does_not_raise(self):
        self.assertFalse(m._admin_token_ok("tést"))


if __name__ == "__main__":
    unittest.main()
