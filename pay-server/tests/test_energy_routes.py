"""3.43.0 home-energy routes: dark by default, pre-publish rules enforced (no personal data, footer, both outcomes,
manual refunds, paid-partner label, human approval)."""
import importlib.util, json, os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
REL = os.environ.get("PAY_RELEASE_DIR") or os.path.join(
    HERE, "..", "releases", json.load(open(os.path.join(HERE, "..", "latest.json")))["version"])
TMP = tempfile.mkdtemp()


def load(live):
    os.environ.update(ENERGY_LIVE="1" if live else "0", ENERGY_DIR=os.path.join(ROOT, "energy-calc"), PAY_DATA_DIR=TMP)
    sp = importlib.util.spec_from_file_location("nas_pay_server_energy_%d" % live, os.path.join(REL, "nas_pay_server.py"))
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    return m


m = load(True)
dark = load(False)
Q = {"import_kwh_year": ["4300"], "export_kwh_year": ["3500"], "battery_kwh_usable": ["3.3"], "feed_in": ["0.005"]}
P = {"company": ["Voorbeeld Installatie BV"], "kvk": ["12345678"], "website": ["https://example.nl"],
     "services": ["battery,solar"], "provinces": ["Utrecht"], "accepts_label": ["yes"]}


class EnergyRoutes(unittest.TestCase):
    def test_live_by_default_and_listed(self):
        os.environ.pop("ENERGY_LIVE", None)
        sp = importlib.util.spec_from_file_location("nas_pay_server_energy_default", os.path.join(REL, "nas_pay_server.py"))
        d = importlib.util.module_from_spec(sp)
        sp.loader.exec_module(d)
        self.assertTrue(d.ENERGY_LIVE)
        self.assertIn("/v1/battery-report", d.FEEDS_BY_PATH)
        self.assertNotIn("/v1/partner-apply", d.FEEDS_BY_PATH)   # unlisted, linked from /partners and llms.txt
        self.assertIn("/energie/demo", d.llms_txt())
        self.assertEqual(d._partners_approved(), [])                 # nobody listed until a human approves

    def test_off_switch(self):
        self.assertEqual(dark.validate_battery_report(Q), (None, "not live yet"))
        self.assertEqual(dark.validate_partner_apply(P), (None, "not live yet"))
        for path in ("/v1/battery-report", "/v1/partner-apply"):
            self.assertNotIn(path, dark.FEEDS_BY_PATH)  # never in catalogs, llms.txt or openapi
            for doc in (json.dumps(dark.openapi_doc()), dark.llms_txt(), json.dumps(dark.well_known_x402())):
                self.assertNotIn(path, doc)

    def test_report_has_footer_range_and_both_outcomes(self):
        p, err = m.validate_battery_report(Q)
        self.assertEqual(err, "")
        r = m.build_battery_report(p)
        self.assertEqual(set(r["scenarios"]), {"with_tiered_export_fee", "without_export_fee"})
        b = r["scenarios"]["with_tiered_export_fee"]["battery_value_eur_year"]
        self.assertLess(b["low"], b["base"])
        self.assertLess(b["base"], b["high"])
        self.assertAlmostEqual(b["base"], 257.89, places=2)   # same as golden test
        self.assertTrue(r["footer"]["rules_version"])
        self.assertIn("geen financieel advies", r["footer"]["text"])
        self.assertIn("handmatige", r["footer"]["refunds"])
        self.assertIn("Regeltabel gecontroleerd", r["html"])
        dc = r["dynamic_contract"]   # same method as the laptop's dynamic_export_battery.py
        self.assertEqual(dc["supplier_fee_range_eur_kwh"], [0.0, 0.04])
        self.assertFalse(dc["fee_range_verified"])
        self.assertIn("charged", dc["negative_prices"])
        self.assertEqual(dc["hybrid_heat_switch"]["estimate_saving_eur_9_months"], [23, 100])

    def test_report_refuses_extra_or_personal_fields(self):
        self.assertIsNone(m.validate_battery_report(dict(Q, postcode=["1234AB"]))[0])
        self.assertIsNone(m.validate_battery_report(dict(Q, import_kwh_year=["999999"]))[0])

    def test_partner_flow_label_and_human_approval(self):
        self.assertIsNone(m.validate_partner_apply(dict(P, accepts_label=["no"]))[0])
        self.assertIsNone(m.validate_partner_apply(dict(P, contact_email=["a@b.nl"]))[0])
        self.assertIsNone(m.validate_partner_apply(dict(P, provinces=["Atlantis"]))[0])
        p, err = m.validate_partner_apply(P)
        self.assertEqual(err, "")
        data = m.build_partner_apply(p)
        self.assertEqual(data["label"], "Aanbevolen partner (betaald)")
        self.assertFalse(os.path.exists(m.PARTNERS_PENDING))       # nothing stored before payment
        m.partner_after_paid(p, {"transaction": "0xabc"}, data)
        pend = m.partners_pending_public()
        self.assertEqual(pend["count"], 1)
        self.assertNotIn("tx", pend["pending"][0])
        self.assertEqual(m.partners_public({})["count"], 0)          # not shown until a human approves
        self.assertIsNone(m.validate_partner_apply(P)[0])            # duplicate refused before any charge
        feed = m.HIDDEN_FEEDS_BY_PATH["/v1/partner-apply"]
        self.assertTrue(feed["no_trial"] and feed["no_credit"])

    def test_net_feed_in_matches_laptop_engine(self):
        p, err = m.validate_battery_report(dict(Q, import_kwh_year=["4000"], feed_in_is_net=["yes"]))
        self.assertEqual(err, "")
        r = m.build_battery_report(p)   # params pass through str() between validate and build
        self.assertEqual(r["applies"], "without_export_fee")
        b = r["scenarios"]["without_export_fee"]["battery_value_eur_year"]
        self.assertEqual((round(b["low"]), round(b["base"]), round(b["high"])), (105, 163, 231))  # laptop demo numbers

    def test_ev_advice_matches_laptop(self):
        sys.path.append(os.path.join(ROOT, "energy-calc"))
        import ev_advice
        best = min(ev_advice.run(), key=lambda x: x["ev_minus_current_per_year"])
        self.assertTrue(best["option"].startswith("Gebruikte kleine EV"))
        self.assertEqual(best["ev_minus_current_per_year"], -589)

    def test_refund_is_a_request_type(self):
        self.assertIn("refund", m.REQUEST_TYPES)


if __name__ == "__main__":
    unittest.main()


class FlexSampleTests(unittest.TestCase):
    def test_page_renders_with_credit_and_table(self):
        h = m.flex_sample_page()
        self.assertIn("<table>", h)
        self.assertIn("CC BY 4.0", h)
        self.assertIn("/flex-sample.json", h)
        self.assertNotIn("**", h)

    def test_listed_in_llms_txt(self):
        self.assertIn("/flex-sample", m.llms_txt())


class EngineCacheTests(unittest.TestCase):
    def test_engine_recovers_when_file_appears_after_first_failed_import(self):
        import shutil, sys as _sys
        d = tempfile.mkdtemp()
        old_dir, old_mods = m.ENERGY_DIR, dict(m._ENERGY_MODS)
        try:
            m.ENERGY_DIR = os.path.join(d, "energy-calc")   # does not exist yet, like right after a restart
            m._ENERGY_MODS.pop("flexprobe_mod", None)
            with self.assertRaises(ModuleNotFoundError):
                m._energy("flexprobe_mod")
            os.makedirs(m.ENERGY_DIR)
            with open(os.path.join(m.ENERGY_DIR, "flexprobe_mod.py"), "w") as fh:
                fh.write("X = 1\n")
            self.assertEqual(m._energy("flexprobe_mod").X, 1)
        finally:
            m.ENERGY_DIR = old_dir
            m._ENERGY_MODS.clear(); m._ENERGY_MODS.update(old_mods)
            _sys.modules.pop("flexprobe_mod", None)
            shutil.rmtree(d, ignore_errors=True)

    def test_health_reports_engine(self):
        self.assertEqual(m.energy_engine_status(), "ok")
