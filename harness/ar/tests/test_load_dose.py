"""Calibration-3 R10 fix: burner dose ignores OMP_NUM_THREADS/nproc; manipulation check replays calib2 values.

Run: cd harness/ar && python3 -m unittest tests.test_load_dose
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
AR = HERE.parent
ROOT = AR.parent.parent
sys.path.insert(0, str(AR / "runner"))

import load_dose as ld  # noqa: E402

CALIB2 = ROOT / "docs/experiments/ar-calibration2-2026-10-02/raw/summary.json"

# Values copied from calibration-2 raw/summary.json (also re-read live below when the packet is present).
UNLOADED_R3 = 0.003515295317694063
R10 = [0.0016573604486188873, 0.001081868405929377]
R10B = [0.8101819440679525, 0.7052955580611906]
R10C = [0.6516238013695816, 0.6665733523718576]


class DoseTests(unittest.TestCase):
    def test_lanes_host_20_logical_cpus_dose_is_30(self):
        # The R10c owner ruling: 1.5 x 20 logical CPUs = 30 burners.
        self.assertEqual(ld.burner_dose(1.5, 20), 30)

    def test_omp_num_threads_does_not_change_dose(self):
        # Root cause of R10: `nproc` honours OMP_NUM_THREADS=10 and under-counted the 20-CPU host.
        aff = set(range(20))
        with mock.patch.dict(os.environ, {"OMP_NUM_THREADS": "10", "OMP_THREAD_LIMIT": "10"}):
            self.assertEqual(ld.effective_cpus(affinity=aff, quota=None), 20)
            self.assertEqual(ld.burner_dose(1.5, ld.effective_cpus(affinity=aff, quota=None)), 30)

    def test_nproc_is_fooled_but_effective_cpus_is_not(self):
        # Demonstrates the defect mechanism on this machine when GNU nproc exists.
        nproc = subprocess.run(["sh", "-c", "command -v nproc"], capture_output=True, text=True).stdout.strip()
        if not nproc:
            self.skipTest("nproc not installed")
        env = dict(os.environ, OMP_NUM_THREADS="1")
        out = subprocess.run([nproc], capture_output=True, text=True, env=env).stdout.strip()
        if out != "1":
            self.skipTest(f"this nproc ignores OMP_NUM_THREADS (printed {out})")
        with mock.patch.dict(os.environ, {"OMP_NUM_THREADS": "1"}):
            self.assertGreaterEqual(ld.effective_cpus(quota=None), 1)
            self.assertEqual(ld.effective_cpus(quota=None),
                             len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count())

    def test_old_r10_dose_does_not_oversubscribe(self):
        # The calib2 R10 dose (10) on 20 CPUs is <= CPUs; the fixed dose never is.
        self.assertLessEqual(10, ld.effective_cpus(affinity=set(range(20)), quota=None))  # calib2 R10 dose
        for cpus in (1, 2, 4, 10, 20, 64, 128):
            self.assertGreater(ld.burner_dose(1.5, cpus), cpus)

    def test_factor_must_exceed_one(self):
        for bad in (1.0, 0.5, 0, -2, float("nan"), float("inf")):
            with self.assertRaises(ld.DoseError):
                ld.burner_dose(bad, 20)

    def test_affinity_subset_and_cgroup_quota_cap(self):
        self.assertEqual(ld.effective_cpus(affinity={0, 1, 2, 3}, quota=None), 4)
        self.assertEqual(ld.effective_cpus(affinity=set(range(20)), quota=6.5), 7)
        self.assertEqual(ld.effective_cpus(affinity=set(range(20)), quota=400.0), 20)

    def test_cgroup_v2_cpu_max_parsing(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a/b").mkdir(parents=True)
            (root / "cpu.max").write_text("max 100000\n")
            (root / "a/cpu.max").write_text("800000 100000\n")
            (root / "a/b/cpu.max").write_text("max 100000\n")
            pc = root / "cgroup"
            pc.write_text("0::/a/b\n")
            self.assertEqual(ld._cgroup_cpu_quota(root, pc), 8.0)
            (root / "a/cpu.max").write_text("max 100000\n")
            self.assertIsNone(ld._cgroup_cpu_quota(root, pc))
            pc.write_text("1:cpu:/x\n")
            self.assertIsNone(ld._cgroup_cpu_quota(root, pc))


class PsiTests(unittest.TestCase):
    def test_read_psi_total(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cpu"
            p.write_text("some avg10=1.00 avg60=0.50 avg300=0.10 total=123456\n"
                         "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
            self.assertEqual(ld.read_psi_cpu_some_total_us(p), 123456)
            p.write_text("garbage\n")
            with self.assertRaises(ld.DoseError):
                ld.read_psi_cpu_some_total_us(p)
            with self.assertRaises(ld.DoseError):
                ld.read_psi_cpu_some_total_us(Path(td) / "missing")

    def test_probe_fails_closed_without_psi(self):
        r = ld.probe_contention(factor=1.5, seconds=0.01, psi_path=Path("/nonexistent/pressure/cpu"))
        self.assertFalse(r.ok)
        self.assertTrue(r.reason.startswith("psi_unavailable"))

    def test_stall_share_matches_calib2_definition(self):
        self.assertAlmostEqual(ld.stall_share(500, 0, 1_000_000), 0.5)
        self.assertIsNone(ld.stall_share(None, 0, 10))
        self.assertIsNone(ld.stall_share(5, 10, 10))


class ManipulationTests(unittest.TestCase):
    def test_r10_fails_both_rules(self):
        for rule in ("calib2_strict", "calib3"):
            r = ld.manipulation_check(R10, [UNLOADED_R3], rule=rule)
            self.assertFalse(r.ok, rule)
            self.assertEqual(r.reason, "manipulation_failed")

    def test_r10b_and_r10c_pass_both_rules(self):
        for vals in (R10B, R10C):
            for rule in ("calib2_strict", "calib3"):
                self.assertTrue(ld.manipulation_check(vals, [UNLOADED_R3], rule=rule).ok, (vals, rule))

    def test_calib3_rejects_noise_level_increase_that_calib2_accepts(self):
        tiny = [UNLOADED_R3 * 1.05, UNLOADED_R3 * 1.10]
        self.assertTrue(ld.manipulation_check(tiny, [UNLOADED_R3], rule="calib2_strict").ok)
        self.assertFalse(ld.manipulation_check(tiny, [UNLOADED_R3], rule="calib3").ok)

    def test_one_unloaded_repeat_fails_whole_row(self):
        self.assertFalse(ld.manipulation_check([R10C[0], R10[0]], [UNLOADED_R3]).ok)

    def test_fail_closed_on_missing_data(self):
        self.assertEqual(ld.manipulation_check(R10C, []).reason, "no_unloaded_baseline")
        self.assertEqual(ld.manipulation_check([], [UNLOADED_R3]).reason, "no_loaded_repeats")
        self.assertFalse(ld.manipulation_check([None, R10C[0]], [UNLOADED_R3]).ok)
        self.assertFalse(ld.manipulation_check([float("nan")], [UNLOADED_R3]).ok)

    def test_replays_live_calib2_summary(self):
        if not CALIB2.exists():
            self.skipTest("calibration-2 packet not present")
        s = json.loads(CALIB2.read_text())
        r10 = next(r for r in s["rows"] if r["row"] == "R10")["detail"]
        base = r10["unloaded_R3_cpu_some_share_median"]
        loaded = [x["cpu_some_share_median"] for x in r10["repeats"]]
        self.assertFalse(ld.manipulation_check(loaded, [base], rule="calib2_strict").ok)
        self.assertFalse(ld.manipulation_check(loaded, [base]).ok)
        # The calib2 analyzer's own per-repeat verdict agrees with calib2_strict.
        self.assertEqual([x["manipulation_ok"] for x in r10["repeats"]],
                         [p["ok"] for p in ld.manipulation_check(loaded, [base], rule="calib2_strict").per_repeat])
        for amend in s["amendment_rows"]:
            vals = [x["cpu_some_share_median"] for x in amend["detail"]["repeats"]]
            self.assertTrue(ld.manipulation_check(vals, [base]).ok, amend.get("row"))


class CliTests(unittest.TestCase):
    def _run(self, *args, env=None):
        return subprocess.run([sys.executable, str(AR / "runner/load_dose.py"), *args],
                              capture_output=True, text=True, env=env)

    def test_cli_dose_ignores_omp(self):
        p = self._run("dose", env=dict(os.environ, OMP_NUM_THREADS="1"))
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout)
        self.assertEqual(out["omp_num_threads_env"], "1")
        self.assertGreater(out["burners"], out["cpus"])

    def test_cli_check_exit_codes(self):
        bad = self._run("check", "--loaded", *map(str, R10), "--unloaded", str(UNLOADED_R3))
        good = self._run("check", "--loaded", *map(str, R10C), "--unloaded", str(UNLOADED_R3))
        self.assertEqual((bad.returncode, good.returncode), (1, 0))
        self.assertFalse(json.loads(bad.stdout)["ok"])

    def test_cli_bad_factor_exit_2(self):
        p = self._run("dose", "--factor", "1.0")
        self.assertEqual(p.returncode, 2)
        self.assertIn("error", json.loads(p.stdout))


if __name__ == "__main__":
    unittest.main()
