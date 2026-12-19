"""Regression tests for the three ar-harness defects found in Wave 1 (Exp 4B): F7, F8, calib1 KeyError.

Written RED-first (each test names the located defect); the fixes make them green.
Run: python3 -m unittest discover -s harness/ar/tests -t harness/ar/tests -p 'test_f7_f8_calib1.py'
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
AR = HERE.parent                      # harness/ar
ROOT = AR.parent.parent               # repo root of the extracted copy
CALIB2_TOOLS = ROOT / "docs/experiments/ar-calibration2-2026-10-02/tools"
sys.path.insert(0, str(AR))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(AR / "runner"))

from areval import gates  # noqa: E402
from areval.scanner import load_rules  # noqa: E402
import synth  # noqa: E402

RULES = load_rules()
NO_PYC = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")


# =============================================================== calib1: gates.py:463 KeyError 'metric'
class Calib1LegacyPrereg(unittest.TestCase):
    """The calibration-1 prereg predates F1-F3: no design.metric, no guardrail (decision metric was T)."""

    @staticmethod
    def legacy():
        p = synth.prereg()
        del p["design"]["metric"]
        del p["guardrail"]
        return p

    def test_evaluate_does_not_crash_and_reports_legacy_metric_T(self):
        out = gates.evaluate(self.legacy(), synth.rows(sigma=0.005), synth.build_rows(),
                             synth.g0_inputs(), synth.ALLOW, synth.MANIFEST, RULES, [])
        self.assertEqual(out["metric"], "T")

    def test_g6_legacy_has_p90_only_no_whole_task_guardrail(self):
        r = gates.g6(synth.rows(), self.legacy())
        self.assertTrue(r["pass"], r["reasons"])
        self.assertEqual(r["metrics"]["metric"], "T")
        self.assertIsNone(r["metrics"]["whole_task_delta"])

    def test_explicit_metric_still_wins(self):
        r = gates.g6(synth.rows(), synth.prereg())
        self.assertEqual(r["metrics"]["metric"], "T_act")
        self.assertIsNotNone(r["metrics"]["whole_task_delta"])


# =============================================================== F7
FAKE_CARGO = textwrap.dedent("""\
    #!/usr/bin/env bash
    # fake cargo: `cargo test ... -p <pkg> --lib`; fails the first run of $FAIL_FIRST (if set), or every run of $FAIL_ALWAYS
    pkg=""; while [ $# -gt 0 ]; do [ "$1" = "-p" ] && pkg=$2; shift; done
    echo "$pkg" >> "$FAKE_DIR/calls.log"
    n=$(grep -c "^$pkg$" "$FAKE_DIR/calls.log")
    if [ "$pkg" = "${FAIL_ALWAYS:-}" ] || { [ "$pkg" = "${FAIL_FIRST:-}" ] && [ "$n" -eq 1 ]; }; then
      echo "running 6 tests"; echo "test history::flaky ... FAILED"; echo "failures:"; echo "    history::flaky"
      echo "test result: FAILED. 5 passed; 1 failed; 0 ignored"; exit 101
    fi
    echo "test result: ok. 6 passed; 0 failed; 0 ignored"; exit 0
""")


def run_tests_in_session(args, **env):
    """Run calib2/tools/tests-in-session.sh with its <placeholders> bound to a temp sandbox + a fake cargo."""
    text = (CALIB2_TOOLS / "tests-in-session.sh").read_text()
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        for name in ("tmp", "mnt", "lanes", "home"):
            (td / name).mkdir()
        (td / "lanes/ar-calib/libs/cua-driver/rust").mkdir(parents=True)
        (td / "home/.cargo/bin").mkdir(parents=True)
        cargo = td / "home/.cargo/bin/cargo"
        cargo.write_text(FAKE_CARGO)
        cargo.chmod(cargo.stat().st_mode | stat.S_IXUSR)
        for name in ("tmp", "mnt", "lanes", "home"):
            text = text.replace(f"<{name}>", str(td / name))
        script = td / "tests-in-session.sh"
        script.write_text(text)
        fake = td / "fake"
        fake.mkdir()
        (fake / "calls.log").write_text("")
        e = dict(os.environ, DISPLAY=":99", FAKE_DIR=str(fake), **env)
        e.pop("WAYLAND_DISPLAY", None)
        e.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
        p = subprocess.run(["bash", str(script), *args], capture_output=True, text=True, env=e, timeout=60)
        calls = (fake / "calls.log").read_text().split()
        return p, calls


class F7SessionTestRunner(unittest.TestCase):
    """tests-in-session.sh:9-12 ran every lib suite for every candidate, with no scoping and no retry."""

    def test_scoped_to_named_package_only(self):
        p, calls = run_tests_in_session(["platform-linux"])
        self.assertEqual(calls, ["platform-linux"], p.stdout + p.stderr)

    def test_default_without_args_still_runs_both(self):
        p, calls = run_tests_in_session([])
        self.assertEqual(calls, ["cua-driver-core", "platform-linux"], p.stdout + p.stderr)

    def test_flaky_failure_is_retried_once_and_both_attempts_are_logged(self):
        p, calls = run_tests_in_session(["cua-driver-core"], FAIL_FIRST="cua-driver-core")
        self.assertEqual(calls, ["cua-driver-core", "cua-driver-core"], p.stdout + p.stderr)
        self.assertEqual(p.stdout.count("### cargo test -p cua-driver-core --lib"), 2)
        self.assertIn("1 failed", p.stdout)
        self.assertTrue(p.stdout.rstrip().endswith("rc=0"), p.stdout)

    def test_persistent_failure_is_retried_exactly_once_not_forever(self):
        p, calls = run_tests_in_session(["platform-linux"], FAIL_ALWAYS="platform-linux")
        self.assertEqual(calls, ["platform-linux", "platform-linux"], p.stdout + p.stderr)
        self.assertTrue(p.stdout.rstrip().endswith("rc=101"), p.stdout)

    def test_passing_suite_is_not_rerun(self):
        p, calls = run_tests_in_session(["platform-linux"])
        self.assertEqual(calls, ["platform-linux"])


class F7G1Gate(unittest.TestCase):
    """gates.py:87-99: g1 rejected on any failed != 0 and could not tell a bounded retry from a real failure."""
    req = ["cua-driver-core --lib", "platform-linux --lib"]
    core = "cua-driver-core --lib"

    def rows(self, core_attempts):
        base = synth.build_rows()
        rows = [base[0], base[2]]
        for ok in core_attempts:
            rows.append({"schema": "ar.build.v1", "kind": "test", "suite": self.core, "ok": ok,
                         "passed": 816 if ok else 815, "failed": 0 if ok else 1, "rc": 0 if ok else 101})
        return rows

    def test_fail_then_pass_is_accepted_and_flagged_flaky(self):
        r = gates.g1(self.rows([False, True]), self.req)
        self.assertTrue(r["pass"], r["reasons"])
        self.assertEqual(r["metrics"]["flaky_suites"], [self.core])

    def test_fail_then_fail_is_rejected(self):
        r = gates.g1(self.rows([False, False]), self.req)
        self.assertFalse(r["pass"])
        self.assertIn(f"suite_failed:{self.core}", r["reasons"])

    def test_pass_then_fail_is_rejected(self):
        self.assertFalse(gates.g1(self.rows([True, False]), self.req)["pass"])

    def test_more_than_one_retry_is_rejected(self):
        r = gates.g1(self.rows([False, False, True]), self.req)
        self.assertFalse(r["pass"])
        self.assertIn(f"suite_retry_exceeded:{self.core}", r["reasons"])

    def test_clean_run_reports_no_flaky_suites(self):
        r = gates.g1(synth.build_rows(), self.req)
        self.assertTrue(r["pass"])
        self.assertEqual(r["metrics"]["flaky_suites"], [])


class F7Scope(unittest.TestCase):
    """g1-all.sh:18 compiled/ran both suites unconditionally. A G0-passing diff can only reach platform-linux."""
    C = "libs/cua-driver/rust/crates/"

    def scope(self):
        from areval import g1_scope  # noqa: E402
        return g1_scope

    def test_platform_linux_only_needs_only_platform_linux(self):
        self.assertEqual(self.scope().suites_for([self.C + "platform-linux/src/atspi/native.rs"]),
                         ["platform-linux --lib"])

    def test_core_change_also_needs_its_dependents(self):
        self.assertEqual(self.scope().suites_for([self.C + "cua-driver-core/src/history.rs"]),
                         ["cua-driver-core --lib", "platform-linux --lib"])

    def test_unknown_or_empty_falls_back_to_the_full_set(self):
        full = ["cua-driver-core --lib", "platform-linux --lib"]
        self.assertEqual(self.scope().suites_for([]), full)
        self.assertEqual(self.scope().suites_for(["Cargo.lock"]), full)
        self.assertEqual(self.scope().suites_for([self.C + "platform-linux/src/a.rs", "tools/x.sh"]), full)

    def test_every_allowlisted_path_scopes_to_platform_linux_only(self):
        allow = json.loads((AR / "allowlist.json").read_text())["items"]
        self.assertEqual(self.scope().suites_for(sorted(allow)), ["platform-linux --lib"])

    def test_pkgs_cli_prints_cargo_package_names(self):
        p = subprocess.run([sys.executable, "-I", str(AR / "areval/g1_scope.py"), "--pkgs",
                            self.C + "platform-linux/src/atspi/native.rs"], capture_output=True, text=True)
        self.assertEqual(p.stdout.split(), ["platform-linux"], p.stderr)


class F7Wiring(unittest.TestCase):
    """The shell drivers must use the scope + retry (static check; they need the fleet to run for real)."""

    def test_g1_all_no_unconditional_core_and_platform_compile(self):
        text = (CALIB2_TOOLS / "g1-all.sh").read_text()
        self.assertNotRegex(text, r"--no-run -p cua-driver-core -p platform-linux --lib")
        self.assertIn("g1_scope.py", text)

    def test_calib_eval_required_suites_come_from_scope(self):
        text = (CALIB2_TOOLS / "calib_eval.sh").read_text()
        self.assertNotIn("['cua-driver-core --lib','platform-linux --lib']", text)
        self.assertIn("g1_scope.py", text)

    def test_g1_rows_keeps_every_attempt(self):
        import g1_rows
        log = textwrap.dedent("""\
            head=abc
            ### cargo test -p cua-driver-core --lib
            test result: FAILED. 815 passed; 1 failed; 0 ignored
            rc=101
            ### cargo test -p cua-driver-core --lib
            test result: ok. 816 passed; 0 failed; 0 ignored
            rc=0
            """)
        rows = g1_rows.test_rows(log)
        self.assertEqual([(r["suite"], r["ok"]) for r in rows],
                         [("cua-driver-core --lib", False), ("cua-driver-core --lib", True)])
        build = [{"schema": "ar.build.v1", "kind": "build", "ok": True}]
        platform = [{"schema": "ar.build.v1", "kind": "test", "suite": "platform-linux --lib", "ok": True,
                     "passed": 599, "failed": 0}]
        r = gates.g1(build + rows + platform, ["cua-driver-core --lib", "platform-linux --lib"])
        self.assertTrue(r["pass"], r["reasons"])
        self.assertEqual(r["metrics"]["flaky_suites"], ["cua-driver-core --lib"])


# =============================================================== F8
def fixture_script(td: Path, publish_on_launch: int | None) -> list[str]:
    """A stand-in fixture: records its pid per launch; publishes the state file only on launch #publish_on_launch."""
    code = textwrap.dedent(f"""
        import os, sys, time, json, pathlib
        td = pathlib.Path({str(td)!r}); state = pathlib.Path(os.environ["CUA_GTK3_TASK_STATE"])
        n = len(list(td.glob("launch-*"))) + 1
        (td / f"launch-{{n}}").write_text(str(os.getpid()))
        if {publish_on_launch!r} == n:
            state.parent.mkdir(parents=True, exist_ok=True); state.write_text(json.dumps({{"schema": "x"}}))
        time.sleep(60)
    """)
    return [sys.executable, "-c", code]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class F8Fixture(unittest.TestCase):
    """session.py:146-147 raised on a fixture-start timeout, leaked the fixture process, and never retried."""

    def start(self, td, publish_on_launch, attempts=2):
        import session
        from caller import read_state
        state = Path(td) / "state" / "gtk3-task-state.json"
        env = dict(os.environ, CUA_GTK3_TASK_STATE=str(state))
        return session.start_fixture(fixture_script(Path(td), publish_on_launch), env, state, read_state,
                                     Path(td) / "fixture.log", deadline_s=1.0, attempts=attempts, settle_s=0.0)

    def test_second_launch_succeeds_after_first_never_publishes(self):
        with tempfile.TemporaryDirectory() as td:
            proc = self.start(td, publish_on_launch=2)
            try:
                pids = [int(p.read_text()) for p in sorted(Path(td).glob("launch-*"))]
                self.assertEqual(len(pids), 2)
                self.assertFalse(alive(pids[0]), "the failed first fixture must be terminated, not leaked")
                self.assertTrue(alive(pids[1]))
                self.assertEqual(proc.pid, pids[1])
            finally:
                proc.kill()
                proc.wait()

    def test_exhausted_attempts_raise_and_leak_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(RuntimeError, "fixture did not publish its state file"):
                self.start(td, publish_on_launch=None)
            pids = [int(p.read_text()) for p in sorted(Path(td).glob("launch-*"))]
            self.assertEqual(len(pids), 2, "bounded: exactly 2 launches")
            for pid in pids:
                self.assertFalse(alive(pid), f"fixture pid {pid} leaked")


FAKE_QUIET_TIMED = textwrap.dedent("""\
    #!/usr/bin/env bash
    # fake quiet-timed: label then the real command, which we ignore. Behaviour per label from $FAKE_DIR/plan.
    label=$1; out=""; prev=""
    for a in "$@"; do [ "$prev" = "--out" ] && out=$a; prev=$a; done
    echo "$label" >> "$FAKE_DIR/launches.log"
    n=$(grep -c "^$label$" "$FAKE_DIR/launches.log")
    mode=$(awk -v l="$label" '$1==l{print $2}' "$FAKE_DIR/plan")
    mkdir -p "$(dirname "$out")"
    echo '{"schema":"ar.session.v1","event":"start","session":0}' >> "$out"
    case "$mode" in
      fail_once_early)  [ "$n" -eq 1 ] && exit 1 ;;
      fail_always_early) exit 1 ;;
      fail_after_trial) echo '{"schema":"ar.trial.v1","trial_id":"t0"}' >> "$out"; exit 1 ;;
    esac
    echo '{"schema":"ar.trial.v1","trial_id":"t0"}' >> "$out"
    echo '{"schema":"ar.session.v1","event":"end"}' >> "$out"
    exit 0
""")


def run_blocks(plan_modes: dict[str, str], sessions: int = 2):
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        lanes = td / "lanes"
        (lanes / "bin").mkdir(parents=True)
        qt = lanes / "bin/quiet-timed"
        qt.write_text(FAKE_QUIET_TIMED)
        qt.chmod(qt.stat().st_mode | stat.S_IXUSR)
        fake = td / "fake"
        fake.mkdir()
        (fake / "plan").write_text("".join(f"{k} {v}\n" for k, v in plan_modes.items()))
        (fake / "launches.log").write_text("")
        plan = {"eval_id": "e", "sessions": [
            {"session": k, "pidns": False, "eval_id": "e",
             "trials": [{"kind": "task", "pair_id": k, "trial_id": f"t{k}"}]} for k in range(sessions)]}
        (td / "plan.json").write_text(json.dumps(plan))
        out = td / "out"
        env = dict(os.environ, CUA_HOSTLESS="1", AR_LANES=str(lanes), FAKE_DIR=str(fake), PYTHONDONTWRITEBYTECODE="1")
        p = subprocess.run([sys.executable, str(AR / "runner/run_blocks.py"), "--plan", str(td / "plan.json"),
                            "--out-dir", str(out), "--wt", str(td / "wt"), "--label", "L"],
                           capture_output=True, text=True, env=env, timeout=60)
        receipts = [json.loads(x) for x in (out / "blocks.jsonl").read_text().splitlines()] \
            if (out / "blocks.jsonl").exists() else []
        launches = (fake / "launches.log").read_text().split()
        raw = sorted(x.name for x in (out / "raw").iterdir())
        raw_rows = {x.name: x.read_text() for x in (out / "raw").iterdir()}
        return p, receipts, launches, raw, raw_rows


class F8RunBlocks(unittest.TestCase):
    """run_blocks.py:85-86 `if rc != 0: return rc` aborted every remaining session on the first start-up failure."""

    def test_session_failing_before_its_first_trial_is_retried_once_and_the_run_continues(self):
        p, receipts, launches, raw, _ = run_blocks({"L-s000": "fail_once_early"})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(launches, ["L-s000", "L-s000", "L-s001"])
        self.assertEqual([(r["session"], r["rc"], r.get("attempt")) for r in receipts],
                         [(0, 1, 1), (0, 0, 2), (1, 0, 1)])
        self.assertEqual(receipts[0].get("retry"), "no_trial_rows_before_failure")

    def test_retry_does_not_mix_the_failed_attempts_partial_raw_into_the_evaluated_files(self):
        _, _, _, raw, raw_rows = run_blocks({"L-s000": "fail_once_early"})
        jsonl = [n for n in raw if n.endswith(".jsonl")]
        self.assertEqual(jsonl, ["s000.jsonl", "s001.jsonl"])
        self.assertEqual(raw_rows["s000.jsonl"].count('"event":"start"'), 1)
        self.assertTrue(any(n.startswith("s000.attempt1") and not n.endswith(".jsonl") for n in raw), raw)

    def test_retry_is_bounded_to_one(self):
        p, receipts, launches, _, _ = run_blocks({"L-s000": "fail_always_early"})
        self.assertEqual(p.returncode, 1)
        self.assertEqual(launches, ["L-s000", "L-s000"])
        self.assertEqual(len(receipts), 2)

    def test_session_that_produced_trial_rows_is_never_replayed(self):
        p, receipts, launches, _, _ = run_blocks({"L-s000": "fail_after_trial"})
        self.assertEqual(p.returncode, 1)
        self.assertEqual(launches, ["L-s000"], "no blind replay of a session with trial rows")
        self.assertEqual(len(receipts), 1)


class F8CalibEval(unittest.TestCase):
    """calib_eval.sh:60,75,85 marked INFRA on any rc!=0; the stamps must now say how many sessions were retried."""

    def test_end_stamps_carry_retry_counts(self):
        text = (CALIB2_TOOLS / "calib_eval.sh").read_text()
        for stage in ("screen_end", "confirm_task_end", "confirm_rest_end"):
            line = next(l for l in text.splitlines() if f"stamp {stage}" in l)
            self.assertIn("retries", line, line)
        self.assertIn("session_retries()", text)


if __name__ == "__main__":
    unittest.main()
