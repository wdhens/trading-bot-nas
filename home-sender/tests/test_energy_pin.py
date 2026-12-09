"""Pins in the current pay_tick must match the files in the repo, or the NAS refuses to run them."""
import hashlib, importlib.util, json, os, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REL = json.loads((ROOT / "pay-server" / "latest.json").read_text())["version"]


def _tick():
    spec = importlib.util.spec_from_file_location("pay_tick_pin", ROOT / "pay-server" / "releases" / REL / "pay_tick.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class PinTests(unittest.TestCase):
    def test_helper_pins_match_repo(self):
        t = _tick()
        self.assertEqual(t.HOME_SHA256, sha(ROOT / "home-sender" / "home_sender.py"))
        self.assertEqual(t.SHADOW_SHA256, sha(ROOT / "home-sender" / "shadow.py"))
        self.assertEqual(t.LEDGER_SHA256, sha(ROOT / "edge-ledger" / "ledger.py"))

    def test_energy_pins_cover_package(self):
        t = _tick()
        pkg = ROOT / "energy-calc"
        on_disk = {str(p.relative_to(pkg)).replace(os.sep, "/") for p in pkg.rglob("*")
                   if p.is_file() and p.suffix in (".py", ".json", ".html", ".txt") and "state" not in p.parts and "__pycache__" not in p.parts}
        self.assertEqual(set(t.ENERGY_FILES), on_disk)
        for rel, want in t.ENERGY_FILES.items():
            self.assertEqual(want, sha(pkg / rel), rel)

    def test_golden_tests_pass(self):
        import subprocess
        p = subprocess.run([sys.executable, "-I", str(ROOT / "energy-calc" / "automation" / "golden_tests.py")],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout)

    def test_shadow_summary_reads_nas_daily_csv(self):
        sys.path.insert(0, str(ROOT / "energy-calc" / "automation"))
        import run_all
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "shadow-daily.csv"
            self.assertEqual(run_all.shadow_summary(f), "No shadow data yet.")
            f.write_text("day_utc,fixed_eur,dynamic_eur,dynamic_opt_eur,saving_vs_fixed_eur,charge_h,discharge_h,preheat_h,"
                         "boiler_kwh,gas_m3_saved,boiler_value_fixed_eur,boiler_value_dyn_opt_eur,boiler_h,mode\n"
                         "2026-12-10,2.00,1.80,1.50,0.5,1,1,0,3.0,0.3,,,1,shadow\n"
                         "2026-12-11,1.00,,0.90,,0,0,0,,,,,0,shadow\n")
            s = run_all.shadow_summary(f)
        self.assertIn("2 days 2026-12-10..2026-12-11", s)
        self.assertIn("fixed EUR 3.00", s)
        self.assertIn("minus fixed -0.60", s)
        self.assertIn("boiler 3.0 kWh", s)


if __name__ == "__main__":
    unittest.main()
