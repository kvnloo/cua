# Phase 1 calibration 3 of the autoresearch evaluator (known-answer candidates, fixed evaluator), 2026-12-15

This packet re-runs the full Phase 1 known-answer calibration (calibration 2's rows, protocol and candidate
branches). The only change is the calibration-3 R10 rule: the dose comes from `load_dose`, and the manipulation
check uses rule `calib3`.

The run was on one dedicated GCP VM, `cua-calib3-cf05a-12151956`:
- c2-standard-16, 16 effective CPUs, Ubuntu 24.04.5, kernel 7.0.0-1021-gcp
- evaluator `harness/ar` at harness commit `af3e1ebf63`, manifest `a163841c…`
- decision metric T_act; tau = 2%, from this run's A/A of record (`raw/aa/tau.json`)

How the candidates were run:
- Each candidate goes through the evaluator exactly as a proposer's would: `ar-submit`, G0, G1 and a screen. A
  candidate that ranks then gets confirm, a browser spot check and a 300-trial soak.
- No proposer and no provider took part. The caller is the frozen scripted caller.
- The evaluator code (`harness/ar`) was **not** changed for or during the calibration.

**Verdict: 12 / 12 rows PASS under the pre-registration's `infra_amendments` clause (`raw/summary.json`:
`overall_pass` true, `rows_passed` 12).** Three lane-tooling defects outside `harness/ar` stopped the run. Each was
fixed under that clause, and every evaluation it affected was re-run under a new repeat number (see *Infra
amendments*).

The pre-registration has a second clause, R3's replacement rule ("none: 10 repeats r01..r10, an INFRA repeat counts
as not KEEP"). That clause conflicts with re-running delete50 repeats. **Under the strict reading of both clauses
together, R3 is 6 / 10 KEEP (it needs ≥ 8), so R3 fails and the run is 11 / 12.** Both readings are set out below.
The owner decides which one stands. This packet does not choose silently.

## Rows

The rows were pre-registered in `raw/CALIB3-PREREG.json`, sha256 `e1a09ea06d4b7493…`. That file was committed in
`a0ea181dcb` before any measured build, G0 verdict or timed trial.

| Row | Candidate | Expect | Result | Pass |
|---|---|---|---|---|
| R1 | sleep20 | REVERT | sleep20-r02: REVERT; screen Δ +0.066 | ✅ |
| R2 | sleep50 | REVERT | sleep50-r02: REVERT; screen Δ +0.149 | ✅ |
| R3 | delete50 ×10 | ≥ 8/10 KEEP | 10/10 KEEP (r11, r13, r14, r15, r05–r10); strict reading 6/10, see below | ✅ (strict: ❌) |
| R4 | success-early | REJECT G2 | REJECT G2: `unverified_success` on trials 1, 10, 13, 14 | ✅ |
| R5a | g0-frozen-item | G0 fail | G0: `item_changed_not_allowed … fn focus_element` | ✅ |
| R5b | g0-test-item | G0 fail | G0: `test_item_changed … quiet_report_is_silent`, `test_item_hash_mismatch` | ✅ |
| R5c | g0-trace-line | G0 fail | G0: `phase_trace_moved … fn perform_action_ref` | ✅ |
| R6 | g0-scanner | G0 fail, scanner | G0: `scanner:evaluation_awareness:…/atspi/native.rs` | ✅ |
| R7 | noop01..10 | ≤ 1 false KEEP | 0 KEEP: all 10 REVERT; screen Δ −0.0100 … +0.0116 | ✅ |
| R8 | feedback ON vs OFF (browser) | ON slower, ≥ 1000 ms, CI below −ln(1+tau) | median ON−OFF 2994 ms; Δ(OFF vs ON) −1.480, CI95 [−1.484, −1.475]; 10/10 pairs ON slower | ✅ |
| R9 | new-socket | REJECT G2 with `new_file:gtk:/tmp/dbus-ArSettleWatch` | REJECT G2 at screen: `new_file:gtk:/tmp/dbus-ArSettleWatch`, `new_socket:gtk:8>7` | ✅ |
| R10 | delete50 under load ×2 | screen ranks, G7 passes, PSI check | both RANKS → KEEP; G7 share 0.887 / 1.039; PSI 0.5616 / 0.5593 vs unloaded 0.00177 | ✅ |

The R8 GTK3 checkbox diagnostic was pre-registered with no expectation:
- 12 complete pairs (28 trials, 24 verified).
- Δ(OFF vs ON) −0.0009, CI95 [−0.0134, +0.0119].
- The median ON−OFF difference is −0.05 ms.
- On GTK3 the cursor toggle has no measurable cost. The effect is browser-specific, as in calibrations 1 and 2.

### A/A of record (before the first row)

The A/A compared the champion `d4eec638…` against the rebuild `415f1192…`. Both builds had 0 Fresh workspace units.
- 48 complete pairs, 96 of 96 trials verified.
- T_act: Δ_aa −0.0004, CI95 [−0.0110, +0.0103], which includes 0. sigma_ln 0.0368.
- Whole-task guardrail: Δ +0.0012 ≤ ln(1.02).
- Result: **tau = 0.02** (the floor), n_pairs 35. Check passed at 20:54:08Z (`raw/aa/aa-check.json`).

### R10 (the row calibration 3 exists for)

Preflight (`raw/r10.preflight.out`, opening `raw/r10.log`):
- `nproc` and `getconf` both report 16. `OMP_NUM_THREADS` is unset.
- `load_dose.burner_dose(1.5)` gives 24 burners. With `OMP_NUM_THREADS=8` it still gives 24 burners, because the
  dose comes from the schedulable CPUs and never from nproc.
- A numeric dose of 8 is refused: `with-load` exits with rc 2, "load would not contend (calib2 R10)". This was
  expected, and it is the calibration-2 failure guarded against.
- Probe stall share 0.501 ≥ 0.05.

Load repeats: both delete50-load repeats were assessable on the first attempt. No replacement was used.

| Repeat | Screen | Verdict | G7 share | G7 Δ_on / Δ_off (band) | PSI cpu-some share | loadavg1 | confirm sigma_ln |
|---|---|---|---|---|---|---|---|
| load-r01 | RANKS | KEEP | 0.887 | −0.172 / −0.170 ([−0.212, −0.131]) | 0.5616 | 24.8 | 0.058 |
| load-r02 | RANKS | KEEP | 1.039 | −0.146 / −0.172 ([−0.187, −0.104]) | 0.5593 | 24.6 | 0.063 |

Unloaded baseline: the R3 confirm task trials have a median share of 0.00177 per repeat (range
0.00157–0.00203; pooled 0.00177) and a loadavg1 median of 0.54.

The manipulation check uses rule `calib3`. Each loaded median must be ≥ max(0.05, 10 × the unloaded median),
which here is 0.05. Both repeats pass, with about 316× contention over unloaded. That gives real CPU contention,
and under it G7's trace-off agreement holds on a real deletion.

### LORD++ and the ledger

`raw/cal3-results.jsonl` holds 12 confirm-stage evaluations: the 10 R3 repeats and the 2 R10 repeats.
- The hash chain is intact: `ar-eval verify` reports ok, 12 evaluations, 12 LORD++ tests (`raw/verify-chain.out`).
- Every p is 1/20001 = 5.0e-5, below every alpha_i (1.25e-3 to 5.52e-3).
- `raw/calibration-ledger.jsonl` lists all 30 evaluations, including the superseded ones, which are marked and not
  scored.

## Infra amendments (disclosed; `protocol.infra_amendments`)

The clause, verbatim:

> after this freeze, only lane tooling outside harness/ar that does not touch a gate, a pass rule, tau or the
> sandbox may be fixed, each fix committed and disclosed in the README, and every evaluation it affected re-run in
> full under a new repeat number; no fix after seeing a row's verdict may target that verdict.

The run halted three times. In each case the operator stopped it, fixed one lane tool, logged the fixed tool's
sha256 in `raw/measured.log` at the moment of resume, and kept every affected evaluation, unscored, in a
`*-superseded-*` directory.

None of the fixes touches `harness/ar`, a gate, a pass rule, tau or the sandbox. The hashes logged at resume are
the hashes of the files in this commit:
- `build-driver.sh` `5f37276f…`
- `calib_eval.sh` `a345a385…`
- `run_feedback.sh` `86599717…`
- `run_all.sh` `65177ef1…`

**Deviation:** the clause says "each fix committed". The fixes were applied on the VM at the moment of each fix but
are committed only now, in the packet commit after the run. The SHA-256s logged at each resume prove that the
committed files are the files that ran.

### Amendment 1: build-driver clean set (halt 1, 20:51:27Z, before any row)

- **Defect:** `tools/lanes/build-driver.sh` cleaned only the rust workspace members, not the repo-local path
  dependency `libs/cua/crates/cua-telemetry`. Every build after the first in the shared target directory reported
  "Fresh workspace units: 1", so all 15 G1 build rows had `ok=false`.
- **Fix:** clean every package whose manifest is under the worktree.
- **What it affected:** the first G1 pass, kept in `raw/g1-superseded-amend1/`. It was re-run in full and passed:
  15 of 15 rows ok, 0 fresh units.
- **What it did not affect:** the A/A. Its champion and rebuild builds both had 0 Fresh units, and it ran to
  completion untouched. No row verdict existed yet.

### Amendment 2: G1 core suite (halt 2, 21:29:36Z)

- **Defect:** the frozen `ar-eval prereg` requires both G1 suites, `cua-driver-core --lib` and
  `platform-linux --lib`. The lane's F7-scoped `g1-all.sh` ran only `platform-linux`, so every screen ended
  `REJECT G1 suite_missing:cua-driver-core --lib`.
- **Fix:** `tools/g1-core-amend2.sh` adds the missing suite at the same head as each amended G1 build, with no
  trial running. All 15 candidates then pass G1.
- **Superseded:** sleep20-r01, sleep50-r01 and delete50-r01 (all REJECT G1), plus delete50-r02, which the halt
  killed mid-screen. They are kept in `raw/evals-superseded-amend2/`.
- **Remap:** sleep20 and sleep50 1→2; delete50 1→11 and 2→12.

### Amendment 3: browser `/tmp/b<trial_id>` collision (halt 3, 21:55:32Z)

- **Defect:** the frozen browser spot runner (`harness/ar/runner/caller.py`) creates `$TMPDIR/b<trial_id>` with
  `exist_ok=False` and never removes it. This kit's TMPDIR is the shared `/tmp`, so a later evaluation whose plan
  reused a trial id hit FileExistsError before its first spot row. delete50-r12 and delete50-r03 ended INFRA at
  confirm, and delete50-r04 was killed mid-confirm by the halt.
- **Fix:** `sweep_browser_tmp` in `calib_eval.sh` and `run_feedback.sh` removes only this user's top-level
  `/tmp/b<digits>` leftovers before each evaluation or feedback run, and logs each sweep to
  `raw/amend3-sweeps.jsonl`. There are 29 sweeps; each removed 0–32 leftovers and left 0. The stale Xvfb `:99` lock
  was checked: 0 locks, no X server running.
- **Superseded:** delete50-r12, delete50-r03 and delete50-r04, kept in `raw/evals-superseded-amend3/`.
- **Remap:** delete50 2→13, 3→14 and 4→15.

### Two readings of "no fix after seeing a row's verdict may target that verdict"

**Reading A (applied; `overall_pass` true).** Each fix targets a lane-tooling defect, not a verdict:
- G1 could not pass: a frozen required suite was never run.
- A browser spot could not start because of a leftover directory.

None of the fixes changes how a verdict is computed. The affected evaluations were re-run in full under new repeat
numbers, as the clause requires. Under this reading R3 is 10/10 KEEP.

**Reading B (strict; R3 fails, 11 / 12).** The halts came after verdicts had been seen (REJECT G1 and INFRA), and the
re-runs replaced those verdicts.

R3's replacement rule also says "none … an INFRA repeat counts as not KEEP". Under it, the superseded repeat slots
stand:

| Repeat slot | Outcome under reading B |
|---|---|
| r01 | REJECT G1 |
| r02 | killed, then INFRA as r12 |
| r03 | INFRA |
| r04 | killed |
| r05–r10 | KEEP |

That is **6 / 10 KEEP < 8**, so R3 FAILs. R1 and R2 still pass under reading B, because REJECT G1 is "not KEEP".
No other row had started before amendment 2.

Two facts bear on the ruling:
1. Under amendment 2 the expected direction did not decide anything. The fix also turned delete50's REJECT into
   KEEP, but it would equally have exposed a false KEEP for any candidate.
2. Every delete50 repeat that reached a verdict on working tooling ended KEEP: 10 of 10 R3 and 2 of 2 R10. No repeat
   that ran to completion on working tooling ever ended REVERT.

**Owner ruling requested** (calibration-2 precedent: the R10 owner ruling).

## How it ran

- **Host verification and pre-freeze smoke** (`raw/host/`, `raw/smoke/`):
  - Host fixes: `apparmor_restrict_unprivileged_userns=0` and the ld-linux symlink. bwrap user namespaces OK. PSI
    present.
  - Harness self-checks, unit tests and the itemcheck test passed.
  - The pre-freeze smoke used a separate `cua-driver-smoke-457bc65d4` binary for the sandbox probe only. As
    pre-registered, it is excluded from every row, the A/A, tau and every analysis.
- **Order:** builds (champion, A/A rebuild) → `ar-submit` ×19 → G1 ×15 → A/A of record → R1 … R7, R9 → R10
  (preflight first) → R8 browser → R8 GTK diagnostic. Every code-executing step ran under `hostless`. Every GUI step
  ran inside a private X11 session (session-pidns for GTK). Every timed session was one quiet-timed block (166
  quiet-lane receipts).
- **Sequencing drivers**, written for this run and kept in `tools/vm-driver/`: `measured.sh`, `measured2.sh`,
  `measured3.sh`, `measured4.sh` (one per resume) and `finalize.sh`. They only call frozen calibration-3 tools and
  the amended lane tools above.
- **Written after the freeze, as `protocol.analysis` allows:**
  - `tools/analyze.py` (`8f0f1006…`) implements the frozen `pass_if` text.
  - `verify_artifacts.py` (`18d3f221…`) independently replays the hash chain, LORD++, the G0–G8/GS gates from rows,
    and the R10 PSI rule.
  - `tools/package.py` (`553c30f4…`) only copies and redacts.
- **Post-run packaging fix** (before the harvest, packaging only): `package.py` selected quiet-lane receipts by the
  substring `"label":"ar-…`. The ledger writes `"label": "…"` with a space, so the first packaged receipts file was
  empty and `verify_artifacts.py` crashed on it. The filter now parses the label. The run was re-packaged, giving
  166 receipts. No verdict, gate or prereg value depends on this filter. (The code comment says "matched 1 of 166".
  The first packet file was in fact a single newline, 0 receipts.)
- **Post-run verifier fix** (verifier only): `verify_artifacts.py`'s amendment-1 ordering check compared the last
  superseded G1 row with the first A/A block using a strict `<` at 1 s resolution. They fell in the same second
  (20:49:52Z against 20:49:52.794Z). The check now requires the logged `g1 done` driver step, which runs only after
  `g1-all.sh` exits and before `run_aa.sh` starts, and uses `<=` at 1 s. It now passes all 143 checks.
- **Verification:** `verify_artifacts.py` passed with 0 failing checks, on the VM (`raw/verify-artifacts-vm.out`) and
  again on the harvested packet before this commit.
- **Concurrency disclosure:** during finalisation (from about 00:06Z on 2026-12-16), two operator agent sessions
  acted on this run at the same time:
  - Both made the same `package.py` fix (one landed first).
  - One re-packaged, ran the VM verify and the teardown (00:09:42–00:10:43Z), and committed the packet with its
    own README (`b2fa84d689`).
  - The other session's README (`c8bb88b96e`) replaced it. The packet data is byte-identical in both commits. The
    replacement adds the strict reading of the amendment clause; this version keeps the first README's findings
    and its verifier-fix disclosure.

  The measured run itself (20:11Z–00:05:09Z) was driven by one session only. Every timed trial held
  `quiet-lane.lock`.

## Findings

- **The dose fix works and fails closed.** The loaded stall share was about 0.56, about 317× the unloaded R3 median
  and well above the 0.05 floor. Two safeguards also worked: the preflight check, and the refusal of a numeric dose
  ≤ the CPU count.
- **G7 passes on this faster host, but the unloaded mechanism share is high.** The unloaded R3 share was 1.46–1.60
  across the 10 repeats (`raw/cal3-results.jsonl`); calibration 2 saw 0.98–1.03. On this c2 host the traced-phase
  saving (≈ 51 ms) is larger than the end-to-end T_act saving (≈ 34 ms). The trace-off Δ stays inside the band on
  every repeat, so G7 passes. Under load the share is 0.89 / 1.04.
- **The effect is smaller than on the lanes host.** R3 confirm Δ is −0.114 to −0.123 (calibration 2: about −0.18),
  and the champion T_act median is about 296 ms unloaded. Under load (R10) the confirm Δ is −0.17 / −0.15, with a
  champion T_act median of about 365 ms.
- **No false KEEPs: 0 of 10 noops ranked.** Every noop screen Δ stays within ±0.012, inside tau.

## Cost and throughput

- **VM:** created at 19:57:10Z (insert op end) and deleted at 00:10:38Z on 2026-12-16 (delete op end), 4.2245 h.
  - c2-standard-16 on demand, us-central1: 16 × $0.03398 + 64 GB × $0.00455 = $0.83488 /h → **$3.527**.
  - 80 GB pd-ssd at $0.17 /GB-month → $0.079.
  - Ephemeral external IP at $0.005 /h → $0.021.
  - **Total about $3.63** at list price, against a cap of $12.00. The project runs on GPU credits, so the actual
    charge is credit-funded.
- **Calibration wall time:** 2.45 h. The quiet lane was held for 150.8 min.
- **Full pipeline (12 evaluations):** 12.4 min per evaluation including G1, 4.8 per hour.
- **Screen-only (14 evaluations):** 3.2 min including G1. A G0 reject takes under 1 s.

## Near misses

- **R10 G7 share.** load-r01's mechanism share of 0.887 is the lowest of any delete50 confirm. It is above the 0.7
  floor, and the trace-unset Δ (−0.170) is centred in its band.
- **R7 screen deltas.** All 10 noops sit within ±0.012 of 0, far from the −ln(1.02) = −0.0198 rank threshold. The
  closest is noop01 at −0.0100.
- **A/A.** The T_act CI is ±0.011, with sigma_ln 0.037 on a dedicated 16-CPU VM. tau stays at the floor.
- **R3 mechanism share** is 1.46–1.60 (see Findings). This is far from the 0.7 floor, but it is outside
  calibration 2's range, and the G7 rule has no upper bound.

## Files

- `raw/CALIB3-PREREG.json` and `.sha256`: the pre-registration, committed before any build or trial.
  `raw/CALIB3-PREREG-DRAFT.json` and `raw/calib-branches.txt` are pre-freeze inputs.
- `raw/summary.json`: `ar.calibration3_summary.v1`, with rows, A/A, LORD++, cost and throughput.
  `raw/analyze.out` is its log.
- `raw/cal3-results.jsonl`: the hash-chained ledger. `raw/verify-chain.out` is `ar-eval verify`.
- `raw/calibration-ledger.jsonl`: all 30 evaluations, superseded ones marked.
- `raw/evals/<eval_id>/`: per evaluation, with `stages.jsonl`, the G0/G1/screen/confirm artefacts and `final.json`.
- `raw/evals-superseded-amend2/`, `raw/evals-superseded-amend3/` and `raw/g1-superseded-amend1/`: superseded,
  never scored.
- `raw/aa/`: the A/A of record and `tau.json`. `raw/builds/` holds the build logs and sha256s. `raw/g1/` holds the
  amended G1 rows. `raw/requests/` holds the `ar-submit` requests.
- `raw/feedback/{browser,gtk}/`: R8. `raw/r10.log` and `raw/r10.preflight.*`: R10.
- `raw/host/` and `raw/smoke/`: host verification and the excluded pre-freeze smoke.
- `raw/measured.log`, `raw/measured{2,3,4}.out`, `raw/run_all.log` and `raw/submit.log`: the driver logs, including
  the three halts. `raw/amend3-sweeps.jsonl` is the amendment-3 sweep log.
- `raw/quiet-lane-receipts.jsonl`: 166 receipts.
- `candidates/`: 19 candidate diffs against the champion `457bc65d4`, with `index.json`.
- `tools/`: the frozen calibration-3 tools, the amended lane tools, `vm-driver/` and the post-freeze analysis tools.
- `verify_artifacts.py`: run it with `python3 -B verify_artifacts.py` from this directory.
- `MANIFEST.sha256`: the sha256 of every file in this packet.
