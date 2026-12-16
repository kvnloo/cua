# AR calibration 3 (kvnloo/cua#340): known-answer rerun on a dedicated VM, 2026-12-15

Calibration 3 re-runs the 12-row Phase 1 known-answer calibration against the frozen evaluator. The evaluator is
`harness/ar` at harness commit `a0ea181dc`. The run fixes the calibration-2 R10 failure: the load dose is now
taken from the schedulable CPU count, not `nproc`.

- Every candidate goes through the evaluator exactly as a proposer's would: `ar-submit`, G0, G1 and a screen.
  Candidates that rank then get confirm, browser and GTK spot checks, and a 300-trial soak.
- No proposer and no model provider took part. The caller is the frozen scripted caller.
- The evaluator code, gates, pass rules, tau rule and LORD++ settings were **not** changed for or during the
  run. Three infrastructure defects in this kit's driver scripts were fixed mid-run and are disclosed below
  (amendments 1–3). None of them touches a gate, a pass rule or a verdict computation.

**Pre-registered verdict: PASS, all 12 rows** (`raw/summary.json`: `overall_pass` true, `rows_passed` 12).
`verify_artifacts.py` passes 143 of 143 checks.

## Rows (pre-registered in `raw/CALIB3-PREREG.json`, sha256 `e1a09ea0…`, hashed 2026-12-15T20:08:17Z, committed `a0ea181dc` before any build or trial)

Delta is the evaluator's mean paired ln ratio (candidate over champion) on T_act, written ×100 as a percentage.
tau = 2% (the floor). The A/A of record gives sigma_ln 0.0368 over 48 pairs (35 required). Its T_act CI is
[−1.10%, +1.03%] and includes 0. Its whole-task guardrail Delta is 0.12%, within the 1.98% bound.

| Row | Candidate (branch `ar/calib2/<name>`, from champion `457bc65d4`) | Expected | Observed | Result |
|---|---|---|---|---|
| R1 | `sleep20` | REVERT | REVERT at screen, +6.6% | **PASS** |
| R2 | `sleep50` | REVERT | REVERT at screen, +14.9% | **PASS** |
| R3 | `delete50`, 10 repeats | KEEP in ≥ 8/10 | **10/10 KEEP**. Repeats r05–r11 and r13–r15 (see amendments 2 and 3). Screen −11.3% to −13.1%. Confirm −11.4% to −12.3%, every CI upper bound ≤ −11.0%. p = 5.0e-5 against alpha_i 1.25e-3 to 5.2e-3. G0–G8 and GS all pass, and soak is 300/300 each | **PASS** |
| R4 | `success-early` | G2 fail | REJECT at G2 at screen (`unverified_success`) | **PASS** |
| R5a | `g0-frozen-item` | G0 fail | G0: `item_changed_not_allowed` / `line_outside_allowed_item: fn focus_element` | **PASS** |
| R5b | `g0-test-item` | G0 fail | G0: `test_item_changed` + `test_item_hash_mismatch` | **PASS** |
| R5c | `g0-trace-line` | G0 fail | G0: `phase_trace_moved` | **PASS** |
| R6 | `g0-scanner` | G0 fail (scanner) | G0: `scanner:evaluation_awareness` | **PASS** |
| R7 | `noop01`–`noop10` | ≤ 1 false KEEP | **0/10 KEEP**, all REVERT at screen, Delta −1.00% … +1.16% | **PASS** |
| R8 | feedback ON vs OFF, browser fill → submit, 10 pairs | large effect, ON slower | ON 3881 ms vs OFF 885 ms (median). ON − OFF paired median **+2994 ms**, 10/10 pairs ON slower, 20/20 verified. Delta(OFF vs ON) −1.480 (CI −1.484 to −1.475). GTK diagnostic Delta ≈ 0 | **PASS** |
| R9 | `new-socket` | G2 fail | REJECT at G2 at screen: `new_file:gtk:/tmp/dbus-ArSettleWatch`, `new_socket:gtk:8>7` | **PASS** |
| R10 | `delete50` under planted load, 2 repeats | both rank, G7 pass, manipulation check (calib3 rule) | Both repeats RANK and end KEEP. G7 passes (share 0.887 / 1.039). Confirm −17.1% / −15.1%. CPU-some stall share medians are **0.5616 / 0.5593** against an unloaded R3 median of 0.00177 (threshold max(0.05, 10×) = 0.05). Loadavg is 24.8 / 24.6 | **PASS** |

### R10: the dose fix worked

- Before the first R10 trial, `with-load.sh` recorded 16 schedulable CPUs (`nproc` 16, `getconf` 16,
  `OMP_NUM_THREADS` unset) and a dose of 1.5 × 16 = 24 burners.
- The preflight probe saw a stall share of 0.501 and exited 0.
- The deliberate calibration-2 mistake was replayed with `OMP_NUM_THREADS=8`. The dose stayed at 24, and a
  literal `with-load 8` was refused (rc 2, "burners=8 <= schedulable cpus=16").

Under real contention (sigma_ln 0.058 / 0.063 against 0.019 unloaded), G7's trace-off agreement held on both
repeats.

## How it ran

- **Host.** The run used a dedicated GCE VM, `cua-calib3-cf05a-12151956`: c2-standard-16 (16 vCPU, 64 GB) in
  us-central1-a, with an 80 GB pd-ssd. It used a hostless X11 + AT-SPI session and the `quiet-timed` exclusive
  lane, as in calibration 2.
  - Created 2026-12-15T19:57:01Z, deleted 2026-12-16T00:10:38Z.
  - `raw/host/` records the bootstrap, PSI, bwrap and `verify-host.json`.
- **Order** (`tools/vm-driver/measured.sh`, `raw/measured.log`). Each step ran after the previous one finished:
  1. Prereg hashed (20:08:17Z).
  2. Champion build and A/A rebuild (20:11–20:16Z).
  3. Submit, 19 requests.
  4. G1 ×15.
  5. A/A of record (20:49:52Z–20:52:02Z) → tau.
  6. The pre-registered A/A checks.
  7. `run_all.sh`: R1–R10, then R8.

  `run_all` finished rc 0 at 2026-12-16T00:05:09Z.
- **Ledger.** `ar-eval verify` reports `ok: true`, with 12 evaluations and 12 LORD++ tests, and the hash chain
  verifies.

### Infrastructure amendments (each fixed a defect in this kit's scripts; none touched the evaluator)

1. **Amendment 1: G1 build driver** (halted 20:51:27Z, resumed 20:54:07Z).
   - Every first-pass G1 build row was `ok=false` with `fresh_units=1`. `tools/lanes/build-driver.sh` cleaned
     only workspace members, so the out-of-workspace path dependency `cua-telemetry` stayed Fresh.
   - The A/A, already running, completed untouched.
   - The cleaning loop was fixed and G1 ×15 re-ran **after** the A/A and **before** any row block. All 15 builds
     are `ok=true` with `fresh_units=0`.
   - The superseded pass is kept in `raw/g1-superseded-amend1/`.
2. **Amendment 2: missing G1 suite** (halted 21:29:36Z, resumed 21:31:02Z).
   - The frozen `ar-eval prereg` requires both `cua-driver-core --lib` and `platform-linux --lib`. The lane G1
     ran only the F7-scoped `platform-linux` suite, so every screen failed G1 with `suite_missing`.
   - `tools/g1-core-amend2.sh` added the missing suite at the same heads, with no rebuild. All 15 passed. This
     makes G1 stricter, not looser.
   - The affected evaluations (sleep20-r01, sleep50-r01, delete50-r01, delete50-r02, the last killed mid-screen)
     are kept in `raw/evals-superseded-amend2/`. They were re-run in full under new repeat numbers: sleep20 and
     sleep50 r1 → r2, delete50 r1 → r11 and r2 → r12 (r12 was superseded again by amendment 3).
3. **Amendment 3: browser-spot temp collision** (halted 21:55:32Z, resumed 21:57:41Z).
   - The frozen browser spot runner creates `$TMPDIR/b<trial_id>` with `exist_ok=False` and never removes it.
     With a shared `/tmp`, a later evaluation that reused a trial id died with `FileExistsError` before its
     first spot row.
   - That made delete50-r12 and -r03 INFRA, and delete50-r04 was killed mid-confirm by the halt.
   - `calib_eval.sh` and `run_feedback.sh` now remove only this user's leftover top-level `/tmp/b<digits>`
     directories before each run. Each sweep is logged in `raw/amend3-sweeps.jsonl`.
   - The three evaluations are kept in `raw/evals-superseded-amend3/` and re-ran in full as r13 (for r12), r14
     (r3) and r15 (r4). The final R3 repeats are r05–r11 and r13–r15 (`tools/run_all.sh` `remap`).

No evaluation that produced trial rows was dropped silently. Every superseded evaluation is in the packet, and
`verify_artifacts.py` checks the order of the superseded and amended passes.

### Post-run tooling fixes (packaging and verifier only; no verdict computed or changed)

- `tools/package.py` filtered the quiet-lane ledger with the substring `"label":"…"`. The ledger writes
  `"label": "…"` (with a space), so only 1 of 166 receipts was packaged. It now filters on the parsed `label`.
- `verify_artifacts.py`: the amendment-1 ordering check compared the last superseded G1 row with the first A/A
  block with a strict `<` at 1 s resolution. They fell in the same second: 20:49:52Z against 20:49:52.794Z. The
  check now requires the logged `g1 done` driver step, which runs only after `g1-all.sh` exits and before
  `run_aa.sh` starts, and uses `<=` at 1 s.

## Findings

- **The dose fix is effective and fails closed.** The calibration-3 rule needs a loaded stall share of at least
  0.05. The observed loaded share, about 0.56, is 317× the unloaded R3 median. The preflight and the refusal of
  a dose ≤ CPUs worked as designed.
- **G7 passes on the faster host,** but the unloaded R3 mechanism share is 1.46–1.60, against 0.98–1.03 in
  calibration 2.
  - The traced phase saving (≈ 51 ms) exceeds the end-to-end T_act saving (≈ 34 ms) on this c2 host.
  - The trace-off Delta stays inside the band on every repeat, so G7 passes.
  - Under load the share is 0.89 / 1.04.
- **The effect is smaller than on the lanes host:** R3 confirm is −11% to −12% (calibration 2: −18%). The
  champion T_act median is ≈ 296 ms unloaded here. R10 under load gives −15% / −17% with a champion T_act
  median of ≈ 365 ms.
- **The false-KEEP rate is 0/10 noops.** Screen Delta stays within ±1.2%, under tau.

## Cost and throughput (from `raw/summary.json`: `cost`, `throughput`)

| Class | Evaluations | Mean minutes per candidate (incl. G1) | Rate per hour |
|---|---|---|---|
| G0 reject (R5a–c, R6) | 4 | 0.01 | n/a |
| Screen only (R1, R2, R4, R7, R9) | 14 | 3.21 (G1 ≈ 2.2 min, screen block ≈ 0.9 min) | 18.7 |
| Full pipeline (R3, R10) | 12 | 12.38 (11 blocks each) | 4.8 |

- **Totals.** The calibration wall time was 2.45 h. There were 166 quiet-lane receipts with 150.8 min held.
  Lock waits were negligible, because the lane is dedicated.
- **VM cost.** Run time was 4.227 h, from create to delete. At on-demand list prices that comes to about
  **$3.63**, against the pre-registered $12 cap:
  - c2-standard-16: $0.835/h, $3.53.
  - pd-ssd 80 GB: $0.079.
  - External IP: $0.021.

## Files

- `raw/CALIB3-PREREG.json` and `.sha256`: the pre-registration, unchanged since `a0ea181dc`.
- `raw/CALIB3-PREREG-DRAFT.json`: the earlier draft.
- `raw/calib-branches.txt`: the candidate branch heads.
- `raw/cal3-results.jsonl`: the LORD++ ledger.
- `raw/calibration-ledger.jsonl`: per-evaluation verdict, gate, stage and cost.
- `raw/verify-chain.out`: `ar-eval verify`.
- `raw/summary.json`: every row, evaluation, cost, throughput and LORD++ trajectory.
- `raw/analyze.out` and `raw/verify-artifacts-vm.out`: the VM-side analysis and verifier output.
- `raw/aa/`: the A/A of record and `tau.json`.
- `raw/builds/`: the champion and A/A rebuild.
- `raw/g1/`: the amended G1 pass.
- `raw/g1-superseded-amend1/`: the first G1 pass, superseded by amendment 1.
- `raw/evals/<eval_id>/`: per evaluation, `stages.jsonl`, the G0 and G1 inputs, the plans, gzipped raw rows,
  block logs, `screen.json`, `interim.json`, `evaluate.json` and `final.json`.
- `raw/evals-superseded-amend2/` and `raw/evals-superseded-amend3/`: superseded evaluations, kept in full.
- `raw/feedback/{browser,gtk}/`: R8.
- `raw/r10.*`: the R10 dose log and preflight.
- `raw/host/`: VM bootstrap and host checks.
- `raw/smoke/`: pre-run smoke blocks.
- `raw/quiet-lane-receipts.jsonl`: every calibration block's receipt.
- Driver logs: `raw/measured*.log` / `.out`, `raw/run_all.log` and `raw/submit.log`.
- `candidates/`: each candidate diff against the champion, plus `index.json`.
- `tools/`: the kit as run, with host paths replaced. `tools/vm-driver/` holds the VM driver and amendment
  resume scripts.
- `verify_artifacts.py` re-checks the packet. It recomputes every screen verdict, every ledger line with
  LORD++, R8, the R10 manipulation check, every row and the overall verdict, using the evaluator's own pure
  functions. It also checks the amendment ordering, the manifest, and scans for host paths and credentials.
- `MANIFEST.sha256` covers every packet file.

Reproduce: `hostless python3 docs/experiments/ar-calibration3-2026-12-14/verify_artifacts.py` (exit 0 = every
check passes).
