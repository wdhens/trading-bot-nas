"""Offline tests for the vulnerability feeds (3.13.0). Run: python3 -m unittest discover -s pay-server/tests"""
import http.client
import os
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PUBLIC_BASE_URL", "https://example.test")
from test_pay_server import m  # noqa: E402  (loads the newest release once)


def kev_raw(n=600, with_log4j=True):
    rows = [{"cveID": "CVE-2020-{:04d}".format(i), "vulnerabilityName": "x"} for i in range(n)]
    if with_log4j:
        rows.append({"cveID": "CVE-2021-44228", "vulnerabilityName": "Log4Shell", "vendorProject": "Apache",
                     "product": "Log4j2", "dateAdded": "2021-12-10", "dueDate": "2021-12-24",
                     "requiredAction": "Apply updates", "knownRansomwareCampaignUse": "Known"})
    return {"vulnerabilities": rows}


class Validation(unittest.TestCase):
    def test_cve_ok_and_normalised(self):
        p, e = m.validate_cve_params({"cve": ["cve-2021-44228"]})
        self.assertEqual(p, {"cve": "CVE-2021-44228"})

    def test_cve_rejects(self):
        for q in ({}, {"cve": ["bad"]}, {"cve": ["CVE-2021-1"]}, {"cve": ["CVE-2021-44228", "CVE-2021-44229"]},
                  {"cve": ["CVE-2021-44228"], "x": ["1"]}):
            p, e = m.validate_cve_params(q)
            self.assertIsNone(p, q)
            self.assertTrue(e)

    def test_package_ok(self):
        p, e = m.validate_package_params({"ecosystem": ["PyPI"], "name": ["requests"], "version": ["2.19.0"]})
        self.assertEqual(p, {"ecosystem": "PyPI", "name": "requests", "version": "2.19.0"})
        p, e = m.validate_package_params({"ecosystem": ["npm"], "name": ["@scope/pkg"], "version": ["1.0.0-beta.1"]})
        self.assertEqual(p["ecosystem"], "npm")

    def test_package_rejects(self):
        base = {"ecosystem": ["npm"], "name": ["lodash"], "version": ["4.17.20"]}
        for k, v in (("ecosystem", ["cobol"]), ("name", ["a b"]), ("name", ["x" * 300]), ("version", ["1;rm"]),
                     ("version", [""])):
            q = dict(base)
            q[k] = v
            p, e = m.validate_package_params(q)
            self.assertIsNone(p, (k, v))
        q = dict(base)
        del q["version"]
        self.assertIsNone(m.validate_package_params(q)[0])


class Parsing(unittest.TestCase):
    def test_kev_parse(self):
        k = m.parse_kev(kev_raw())
        self.assertEqual(k["CVE-2021-44228"]["product"], "Log4j2")
        self.assertEqual(k["CVE-2021-44228"]["known_ransomware_use"], "Known")

    def test_kev_truncated_refused(self):
        with self.assertRaises(RuntimeError):
            m.parse_kev(kev_raw(n=10))
        with self.assertRaises(RuntimeError):
            m.parse_kev({"x": 1})

    def test_epss_parse(self):
        e = m.parse_epss({"data": [{"cve": "CVE-2021-44228", "epss": "0.94358", "percentile": "0.99967",
                                    "date": "2026-11-30"}, {"cve": "bad", "epss": None}]})
        self.assertEqual(e["CVE-2021-44228"]["score"], 0.94358)
        self.assertEqual(len(e), 1)
        with self.assertRaises(RuntimeError):
            m.parse_epss({"nope": 1})

    def test_ghsa_record(self):
        rec = {"id": "GHSA-1", "summary": "s", "aliases": ["CVE-2021-23337", "other"],
               "database_specific": {"severity": "HIGH"},
               "affected": [{"package": {"ecosystem": "npm", "name": "Lodash"},
                             "ranges": [{"events": [{"introduced": "0"}, {"fixed": "4.17.21"}]}]},
                            {"package": {"ecosystem": "npm", "name": "other"},
                             "ranges": [{"events": [{"fixed": "9.9.9"}]}]}]}
        r = m.parse_ghsa_record(rec, "npm", "lodash")
        self.assertEqual(r["cves"], ["CVE-2021-23337"])
        self.assertEqual(r["fixed_in"], ["4.17.21"])
        self.assertEqual(r["severity"], "HIGH")


class Priority(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(m.cve_priority(True, 0.0, None)[0], "patch_now")
        self.assertEqual(m.cve_priority(False, 0.1, "LOW")[0], "patch_soon")
        self.assertEqual(m.cve_priority(False, 0.01, "CRITICAL")[0], "patch_soon")
        self.assertEqual(m.cve_priority(False, 0.01, "HIGH")[0], "monitor")
        self.assertEqual(m.cve_priority(False, None, None)[0], "monitor")

    def test_summarize_orders_and_verdict(self):
        v = [{"id": "A", "severity": "LOW", "cves": ["CVE-2020-0001"], "fixed_in": []},
             {"id": "B", "severity": "HIGH", "cves": ["CVE-2021-44228"], "fixed_in": ["2.17"]},
             {"id": "C", "severity": "HIGH", "cves": [], "fixed_in": []}]
        kev = {"CVE-2021-44228": {}}
        epss = {"CVE-2020-0001": {"score": 0.5}}
        s = m.summarize_package(v, kev, epss)
        self.assertEqual(s["verdict"], "patch_now")
        self.assertEqual([x["id"] for x in s["advisories"]], ["B", "A", "C"])
        self.assertEqual(s["advisories"][1]["priority"], "patch_soon")
        self.assertEqual(m.summarize_package([], {}, {})["verdict"], "clean")


class Builders(unittest.TestCase):
    def setUp(self):
        self.k, self.e, self.o = m.kev_catalog, m.epss_for, m._osv_vulns
        m.kev_catalog = lambda: m.parse_kev(kev_raw())
        m.epss_for = lambda cves: {c: {"score": 0.9, "percentile": 0.99, "date": "d"} for c in cves
                                   if c == "CVE-2021-44228"}

    def tearDown(self):
        m.kev_catalog, m.epss_for, m._osv_vulns = self.k, self.e, self.o

    def test_cve_risk(self):
        r = m.build_cve_risk({"cve": "CVE-2021-44228"})
        self.assertEqual(r["priority"], "patch_now")
        self.assertTrue(r["known_exploited"])
        self.assertEqual(r["epss"]["score"], 0.9)
        self.assertTrue(r["attribution"])
        self.assertIn("2024/2847", r["eu_obligations"]["cra_manufacturers"]["law"])

    def test_cve_unknown(self):
        r = m.build_cve_risk({"cve": "CVE-2099-0001"})
        self.assertFalse(r["known_exploited"])
        self.assertIsNone(r["epss"])
        self.assertEqual(r["priority"], "monitor")
        self.assertIsNone(r["eu_obligations"])

    def test_package_risk(self):
        m._osv_vulns = lambda eco, name, ver: [{
            "id": "GHSA-x", "summary": "log4shell", "aliases": ["CVE-2021-44228"],
            "database_specific": {"severity": "CRITICAL"},
            "affected": [{"package": {"ecosystem": "Maven", "name": "org.apache.logging.log4j:log4j-core"},
                          "ranges": [{"events": [{"fixed": "2.17.1"}]}]}]}]
        r = m.build_package_risk({"ecosystem": "Maven", "name": "org.apache.logging.log4j:log4j-core",
                                  "version": "2.14.0"})
        self.assertEqual(r["verdict"], "patch_now")
        self.assertEqual(r["known_exploited_count"], 1)
        self.assertEqual(r["fixed_versions_seen"], ["2.17.1"])

    def test_package_clean(self):
        m._osv_vulns = lambda eco, name, ver: []
        r = m.build_package_risk({"ecosystem": "npm", "name": "left-pad", "version": "1.3.0"})
        self.assertEqual(r["verdict"], "clean")
        self.assertEqual(r["advisory_count"], 0)


class OsvFilter(unittest.TestCase):
    def test_only_ghsa_used_and_hydrated(self):
        calls = []
        old_post, old_get = m._http_post, m._http_get_json
        m._http_post = lambda url, body, timeout=10, headers=None: (
            {"vulns": [{"id": "GHSA-a", "modified": "x"}, {"id": "CGA-b"}, {"id": "GHSA-c", "aliases": [],
                                                                            "affected": []}]}, {})
        m._http_get_json = lambda url, timeout=8, headers=None: calls.append(url) or {
            "id": "GHSA-a", "aliases": ["CVE-2020-0001"], "affected": []}
        try:
            out = m._osv_vulns("npm", "x", "1.0.0")
        finally:
            m._http_post, m._http_get_json = old_post, old_get
        self.assertEqual([v["id"] for v in out], ["GHSA-a", "GHSA-c"])
        self.assertEqual(len(calls), 1)  # only the slim record is fetched in full
        self.assertEqual(out[0]["aliases"], ["CVE-2020-0001"])


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("GET", path)
        r = c.getresponse()
        body = r.read()
        return r.status, dict(r.getheaders()), body

    def test_bad_query_is_402_with_reason(self):
        # Since 3.22 bad input answers 402-first with the reason, so directories that probe still see the price;
        # nothing is charged because verify/settle never run for an invalid query.
        for path in ("/v1/cve-risk", "/v1/cve-risk?cve=bad", "/v1/package-risk?ecosystem=npm&name=x"):
            st, h, b = self.get(path)
            self.assertEqual(st, 402, path)
            self.assertNotIn(b"PAYMENT-SIGNATURE header is required", b, path)

    def test_valid_unpaid_is_402_with_price(self):
        st, h, b = self.get("/v1/cve-risk?cve=CVE-2021-44228")
        self.assertEqual(st, 402)
        self.assertIn("PAYMENT-REQUIRED", h)
        st, h, b = self.get("/v1/package-risk?ecosystem=npm&name=lodash&version=4.17.20")
        self.assertEqual(st, 402)

    def test_listed_everywhere(self):
        paths = {f["path"] for f in m.FEEDS}
        self.assertIn("/v1/cve-risk", paths)
        self.assertIn("/v1/package-risk", paths)
        o = m.openapi_doc()["paths"]["/v1/package-risk"]["get"]
        self.assertEqual({p["name"] for p in o["parameters"]}, {"ecosystem", "name", "version"})
        self.assertIn("queryParams", m.bazaar_extension(m.FEEDS_BY_PATH["/v1/cve-risk"])["info"]["input"])
        self.assertEqual({p["name"] for p in m.openapi_doc()["paths"]["/v1/stablecoins"]["get"]["parameters"]},
                         {"view"})  # 3.132.0: the peg check by coin is off sale
        sch = m.bazaar_extension(m.FEEDS_BY_PATH["/v1/cve-risk"])["schema"]
        self.assertIn("queryParams", sch["properties"]["input"]["properties"])
        self.assertNotIn("queryParams", m.BAZAAR_SCHEMA["properties"]["input"]["properties"])

    def test_mcp_tool(self):
        tl = m.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        t = [x for x in tl if x["name"] == "cve_known_exploited"][0]
        self.assertEqual(t["inputSchema"]["required"], ["cve"])
        old = m.kev_catalog
        m.kev_catalog = lambda: m.parse_kev(kev_raw())
        try:
            r = m.mcp_handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                              "params": {"name": "cve_known_exploited", "arguments": {"cve": "CVE-2021-44228"}}})
        finally:
            m.kev_catalog = old
        self.assertTrue(r["result"]["structuredContent"]["known_exploited_in_cisa_kev"])
        r = m.mcp_handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                          "params": {"name": "cve_known_exploited", "arguments": {"cve": "x"}}})
        self.assertTrue(r["result"]["isError"])


class SecurityChanges(unittest.TestCase):
    GH = [{"ghsa_id": "GHSA-aaaa", "cve_id": "CVE-2021-44228", "severity": "critical", "summary": "s",
           "published_at": "2026-11-29T10:00:00Z", "html_url": "u",
           "vulnerabilities": [{"package": {"ecosystem": "maven", "name": "log4j-core"},
                                "vulnerable_version_range": "< 2.17.1", "first_patched_version": "2.17.1"}]},
          {"ghsa_id": "GHSA-bbbb", "cve_id": None, "severity": "high", "summary": "t",
           "vulnerabilities": [{"package": {"ecosystem": "npm", "name": "x"},
                                "first_patched_version": {"identifier": "1.2.3"}}]},
          {"ghsa_id": "nope"}]

    def test_parse_gh(self):
        r = m.parse_gh_advisories(self.GH)
        self.assertEqual([a["id"] for a in r], ["GHSA-aaaa", "GHSA-bbbb"])
        self.assertEqual(r[0]["packages"][0]["patched"], "2.17.1")
        self.assertEqual(r[1]["packages"][0]["patched"], "1.2.3")
        self.assertIsNone(r[1]["cve"])
        with self.assertRaises(RuntimeError):
            m.parse_gh_advisories({"message": "rate limited"})

    def test_summary(self):
        now = 1796040000  # 2026-11-30
        kev = {"CVE-2021-44228": {"date_added": "2021-12-10"},
               "CVE-2026-0001": {"date_added": time_str(now - 86400)},
               "CVE-2026-0002": {"date_added": time_str(now - 10 * 86400)}}
        adv = m.parse_gh_advisories(self.GH)
        s = m.security_changes_summary(kev, adv, {"CVE-2026-0001": {"score": 0.2}}, now)
        self.assertEqual([x["cve"] for x in s["kev_added"]], ["CVE-2026-0001"])
        self.assertEqual(s["kev_added"][0]["epss"]["score"], 0.2)
        self.assertEqual(s["new_advisories"][0]["id"], "GHSA-aaaa")
        self.assertEqual(s["new_advisories"][0]["priority"], "patch_now")
        self.assertEqual(s["new_advisories"][1]["priority"], "monitor")
        self.assertEqual(s["ecosystems"], ["maven", "npm"])

    def test_feed_listed(self):
        self.assertIn("/v1/security-changes", m.FEEDS_BY_PATH)


class DependencyRisk(unittest.TestCase):
    def test_validate(self):
        p, e = m.validate_dependency_params({"packages": [
            "npm:lodash@4.17.20, npm:@scope/pkg@1.0.0,maven:org.apache.logging.log4j:log4j-core@2.14.0,npm:lodash@4.17.20"]})
        self.assertEqual(p["packages"].split(","), sorted(["npm:lodash@4.17.20", "npm:@scope/pkg@1.0.0",
                                                           "Maven:org.apache.logging.log4j:log4j-core@2.14.0"]))
        for bad in ("", "lodash@1", "npm:lodash", "cobol:x@1", "npm:a b@1", ",".join(["npm:x{}@1".format(i) for i in range(51)])):
            self.assertIsNone(m.validate_dependency_params({"packages": [bad]})[0], bad)
        self.assertIsNone(m.validate_dependency_params({"pkgs": ["npm:x@1"]})[0])

    def test_build(self):
        old = (m._http_post, m._http_get_json, m.kev_catalog, m.epss_for)
        m._http_post = lambda url, body, timeout=10, headers=None: ({"results": [
            {"vulns": [{"id": "GHSA-log"}, {"id": "CVE-x"}]}, {}]}, {})
        m._http_get_json = lambda url, timeout=8, headers=None: {
            "id": "GHSA-log", "aliases": ["CVE-2021-44228"], "database_specific": {"severity": "CRITICAL"},
            "affected": [{"package": {"ecosystem": "Maven", "name": "org.apache.logging.log4j:log4j-core"},
                          "ranges": [{"events": [{"fixed": "2.17.1"}]}]}]}
        m.kev_catalog = lambda: m.parse_kev(kev_raw())
        m.epss_for = lambda c: {}
        try:
            r = m.build_dependency_risk({"packages": "Maven:org.apache.logging.log4j:log4j-core@2.14.0,npm:left-pad@1.3.0"})
        finally:
            m._http_post, m._http_get_json, m.kev_catalog, m.epss_for = old
        self.assertEqual(r["overall"], "patch_now")
        self.assertEqual(r["counts"], {"patch_now": 1, "patch_soon": 0, "monitor": 0, "clean": 1})
        self.assertEqual(r["results"][0]["fixed_versions_seen"], ["2.17.1"])
        self.assertTrue(r["complete"])

    def test_batch_shape_checked(self):
        old = m._http_post
        m._http_post = lambda url, body, timeout=10, headers=None: ({"results": []}, {})
        try:
            with self.assertRaises(RuntimeError):
                m._osv_batch([{"ecosystem": "npm", "name": "x", "version": "1"}])
        finally:
            m._http_post = old

    def test_provenance_licences(self):
        pb = m._provenance_block("dependency_risk")
        self.assertIn("CC0", pb["licence"])
        self.assertIn("CC BY 4.0", pb["licence"])
        self.assertEqual(m._provenance_block("nl_energy")["licence"], "CC BY 4.0")
        self.assertIn("check upstream", m._provenance_block("lighter_markets")["licence"])

    def test_http_free_400_and_402(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), m.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
            c.request("GET", "/v1/dependency-risk?packages=bad")
            self.assertEqual(c.getresponse().status, 402)  # 402-first with the reason, never settled
            c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
            c.request("GET", "/v1/dependency-risk?packages=npm:lodash@4.17.20,pypi:requests@2.19.0")
            self.assertEqual(c.getresponse().status, 402)
        finally:
            srv.shutdown()


def time_str(ts):
    import time
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


if __name__ == "__main__":
    unittest.main()
