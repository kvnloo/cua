#!/usr/bin/env python3
"""make_prereg.py --vm-name N --zone Z: write raw/CALIB3-PREREG.json and raw/CALIB3-PREREG.sha256 on the calibration-3
VM, after verify-host.sh and BEFORE any measured build or trial. Rows come from raw/CALIB3-PREREG-DRAFT.json
(unchanged text), machine facts from $D/host/verify-host.json, commits from the harness checkout."""
from __future__ import annotations

import argparse, hashlib, json, os, subprocess, time
from pathlib import Path

L = Path(os.environ.get("AR_LANES", Path.home() / "lanes")); H = L / "ar-harness"
X = H / "docs/experiments/ar-calibration3-2026-12-14"; D = Path(os.environ.get("AR_CAL3_DIR", Path.home() / "calib3"))
CH = "457bc65d45b2a87ac080b281ea777f8914002c29"
NAMES = ["sleep20", "sleep50", "delete50", "success-early", "g0-frozen-item", "g0-test-item", "g0-trace-line",
         "g0-scanner", *[f"noop{i:02d}" for i in range(1, 11)], "new-socket"]


def git(*a: str) -> str:
    return subprocess.run(["git", "-C", str(H), *a], check=True, capture_output=True, text=True).stdout.strip()


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument("--vm-name", required=True); ap.add_argument("--zone", required=True)
    a = ap.parse_args()
    draft = json.loads((X / "raw/CALIB3-PREREG-DRAFT.json").read_text())
    host = json.loads((D / "host/verify-host.json").read_text())
    must = {"psi_available": True, "bwrap_session_pidns": True}
    bad = [k for k, v in must.items() if host.get(k) != v]
    bad += [k for k in ("unittests", "test_load_dose", "itemcheck_cargo_test", "preflight", "selfcheck") if host[k]["rc"] != 0]
    bad += [] if host["with_load_8_refused"]["refused"] else ["with_load_8_refused"]
    bad += [] if host["probe_judge"]["ok"] else ["probe_judge"]
    bad += [] if host["dose_omp8"]["burners"] == host["dose_default"]["burners"] == 24 else ["dose_24"]
    if bad:
        raise SystemExit(f"host verification failed, refusing to freeze: {bad}")
    if git("status", "--porcelain", "--", "harness", "docs/experiments/ar-calibration3-2026-12-14/tools"):
        raise SystemExit("harness or calib3 tools dirty: commit first")
    head = git("rev-parse", "HEAD")
    branches = {n: git("rev-parse", f"ar/calib2/{n}") for n in NAMES}
    rows = draft["rows"]
    pre = {
        "schema": "ar.calibration_prereg.v3",
        "written_before": "any measured build, G0 verdict or timed trial of calibration 3 (hash time in CALIB3-PREREG.sha256; "
                          "committed on exp/ar-calibration3-20261214 before the first measured build). Only the pre-freeze "
                          "host checks below ran before it.",
        "tracks": draft["tracks"],
        "authorization": "owner Kevin 2026-12-15T19:25Z 'go on all, run factory ft' (CUA Factory lane CF-05a)",
        "supersedes": "calibration 2 (docs/experiments/ar-calibration2-2026-10-02): same rows, same protocol, same candidate "
                      "branches, re-run in full on the evaluator at harness_commit, with the calibration-3 R10 rule "
                      "(load_dose dose and manipulation_check rule calib3).",
        "root_cause_calib2_R10": draft["root_cause_calib2_R10"],
        "machine": {
            "provider": "GCP project kraj-gpu-credits", "vm_name": a.vm_name, "zone": a.zone,
            "machine_type": host["machine_type"], "provisioning": "on-demand", "cpu_model": host["cpu_model"],
            "os": host["os"], "kernel": host["kernel"], "effective_cpus": host["dose_default"]["cpus"],
            "dedicated": "one VM, no other workload; every timed session one quiet-timed block (flock quiet-lane.lock)",
            "host_fixes": ["kernel.apparmor_restrict_unprivileged_userns=0 if Ubuntu restricts it (bwrap user namespaces); "
                           f"value at verify: {host['userns_sysctl']}",
                           "symlink /usr/lib/ld-linux-x86-64.so.2 -> x86_64-linux-gnu/ld-linux-x86-64.so.2 so the sandbox's "
                           "/lib64 -> usr/lib resolves the ELF interpreter (sandbox-driver.sh unchanged)"],
        },
        "host_verification": host,
        "dose": {"rule": "load_dose.burner_dose(1.5) over schedulable logical CPUs (sched_getaffinity), never nproc/OMP_NUM_THREADS",
                 "default": host["dose_default"], "with_OMP_NUM_THREADS_8": host["dose_omp8"],
                 "nproc_with_OMP_NUM_THREADS_8": host["nproc_omp8"], "numeric_dose_le_cpus_refused": host["with_load_8_refused"],
                 "preflight": host["preflight"]},
        "champion": {"commit": CH, "binary": "cua-driver-ar-base-457bc65d4",
                     "binary_sha256": "recorded at build time (built after this freeze by tools/build-base.sh champion; "
                                      "builds/champion.build.out and every eval prereg carry it)"},
        "pre_freeze_infra_smoke": {"binary": "cua-driver-smoke-457bc65d4 (champion commit, target dir 'smoke')",
                                   "used_for": "sandbox probe.py host check only", "excluded": "from every row, the A/A, tau and every analysis"},
        "evaluator": {
            "harness_commit": head,
            "harness_ar_tree": git("rev-parse", f"{head}:harness/ar"),
            "manifest_sha256": sha(H / "harness/ar/manifest.json"),
            "allowlist_sha256": sha(H / "harness/ar/allowlist.json"),
            "itemcheck_binary_sha256": sha(Path.home() / "targets/itemcheck/release/itemcheck"),
            "tau_file": "$D/aa/tau.json -> docs/experiments/ar-calibration3-2026-12-14/raw/aa/tau.json, written by "
                        "ar-eval aa --tau-out from the A/A of record below (after this freeze, before the first row)",
            "decision_metric": "T_act", "tau_floor": 0.02,
            "p_test": "paired sign-flip, max(20000, ceil(20/alpha_i)) resamples", "fdr": "LORD++ alpha 0.05, W0 0.025",
            "modified_by_calibration": False,
        },
        "aa_protocol": {
            "design": "champion binary vs a rebuild of the same commit in its own detached worktree and target dir, with a "
                      "4096-hex-char padding variable in the build environment (tools/build-base.sh rebuild; ar-aa-2026-10-02 design)",
            "plan": "runner/plan.py --eval-id ar-20261214-cal3-aa --pairs 48 --soak 24 --seed 20261214 (3 quiet-timed blocks, run_blocks.py unchanged)",
            "tau": "ar-eval aa --aa-rows raw/*.jsonl --seed 20261214 --tau-out tau.json (T_act; tau = max(0.02, q975|Delta_AA|); guardrail metric T)",
            "checks": ["primary: T_act Delta_AA bootstrap CI95 includes 0",
                       "guardrail: whole-task Delta_AA <= ln(1 + guardrail tau)",
                       "decision_metric == T_act (ar-eval aa --tau-out refuses otherwise)"],
            "if_aa_fails": "no row runs on that tau: report calibration 3 FAIL (A/A) with the cause; the A/A is not re-run "
                           "to obtain a passing tau",
            "order": "after every measured build (champion, rebuild, 15 G1 candidates) and before the first row",
        },
        "branches": {"heads": branches, "known_answer_branches": draft["known_answer_branches"]},
        "protocol": {
            "submit": "ar-submit --branch ar/calib2/<name> --hypothesis ... (tools/submit-all.sh, calibration-2 text) into $D/requests",
            "G0": "ar-eval g0 (unmodified), re-run per evaluation. A G0 failure is the final verdict.",
            "G1": "tools/g1-all.sh: build-driver.sh under hostless + flock cargo-build.lock (target cua-release-ar, nice 19); "
                  "F7: cargo test --lib only for the crates the candidate's diff against the champion can affect (g1_scope.py), "
                  "inside a private X11+AT-SPI session, one retry per suite (flaky_suites); g1_rows.py -> ar.build.v1. "
                  "One build+test per branch, all before the A/A. A G1 failure is the final verdict.",
            "screen": "calibration-2 rule (tools/screen.py): one fresh session of 24 AB/BA pairs; RANKS iff G1-G4 pass and "
                      "Delta(T_act) <= -ln(1+tau) with CI95 hi < 0; G2/G3/G4 failure = REJECT at that gate; else REVERT.",
            "confirm": "calibration-2 rule: 38 task pairs + 10 spot_gtk3_text pairs; interim on a scratch ledger; if it fails "
                       "no gate before G8, 10 spot_browser_fill_submit pairs + 300-trial soak; final ar-eval evaluate (unmodified) "
                       "appended to cal3-results.jsonl (hash-chained).",
            "ledger": "one fresh calibration-3 ledger cal3-results.jsonl; LORD++ across confirm-stage evaluations in append order.",
            "verdict_map": "KEEP = ar-eval verdict KEEP. REVERT = anything that is not KEEP for a slowdown.",
            "independent_repeats": "each delete50 repeat: own fresh screen and confirm sessions and seeds; same branch and build.",
            "seeds": "screen = 20261214 + 1000*i + 10*r + 1, confirm = ... + 2 (i = candidate index below, r = repeat). "
                     "R8: browser 20263214, GTK diagnostic 20263314. A/A 20261214.",
            "order": ["builds: champion, A/A rebuild, G1 for the 15 candidates that can pass G0 (sequential; no build overlaps a trial)",
                      "A/A of record -> tau.json", "sleep20 (i=1)", "sleep50 (2)", "delete50 r01..r10 (3)", "success-early (4)",
                      "g0-frozen-item (5)", "g0-test-item (6)", "g0-trace-line (7)", "g0-scanner (8)", "noop01..noop10 (9..18)",
                      "new-socket (19)", "R10: preflight.sh (must exit 0; its output opens r10.log), then delete50-load r01.. (20, AR_CAL_LOAD=auto)",
                      "R8 feedback ON vs OFF: browser then GTK diagnostic (champion both arms; no ledger)"],
            "execution": "every code-executing step under hostless; every GUI step inside a private cua-x11-session.sh "
                         "(session-pidns.sh for GTK sessions); every timed session one quiet-timed block (<= 10 min).",
            "replacement": {"R3": "none: 10 repeats r01..r10, an INFRA repeat counts as not KEEP",
                            "R10": "a repeat that is not assessable (final verdict INFRA, or no screen.json) is replaced by the next "
                                   "repeat number, at most 4 attempts for 2 assessable repeats (calibration-2 R10c precedent); "
                                   "every attempt is reported; fewer than 2 assessable = R10 FAIL",
                            "others": "none"},
            "infra_amendments": "after this freeze, only lane tooling outside harness/ar that does not touch a gate, a pass rule, "
                                "tau or the sandbox may be fixed, each fix committed and disclosed in the README, and every "
                                "evaluation it affected re-run in full under a new repeat number; no fix after seeing a "
                                "row's verdict may target that verdict.",
            "analysis": "tools/analyze.py and verify_artifacts.py may be written during the run; they implement the frozen "
                        "pass_if text below and are disclosed as written after the freeze.",
        },
        "rows": rows,
        "overall": "PASS only if every row (R1-R10, 12 rows counting R5a/b/c) passes under the calibration-3 rules; "
                   "12/12 unlocks CF-05",
        "verification": "ar-eval verify on cal3-results.jsonl (hash chain); verify_artifacts.py: hash chain, LORD++ replay, "
                        "G0-G8 and GS replay from rows, R10 PSI rule (each loaded repeat median >= max(0.05, 10 x R3 unloaded median))",
        "cost": {"cap_usd": 12.00, "accounting": "VM + disk seconds x on-demand list price, from create to delete timestamps"},
        "if_a_row_fails": "report FAIL with the row and its root cause; do not change the evaluator, tau, rules or pass "
                          "conditions after seeing data; no row is dropped.",
    }
    out = X / "raw/CALIB3-PREREG.json"
    out.write_text(json.dumps(pre, indent=1) + "\n")
    hashed = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (X / "raw/CALIB3-PREREG.sha256").write_text(f"{sha(out)}  CALIB3-PREREG.json  hashed_utc={hashed}\n")
    print(sha(out), hashed)


if __name__ == "__main__":
    main()
