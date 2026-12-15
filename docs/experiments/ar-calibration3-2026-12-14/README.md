# AR calibration 3 (DRAFT, kvnloo/cua#340)

Status: **draft prereg, not frozen, no trials run.** Calibration 3 reruns the known-answer calibration
(`raw/CALIB3-PREREG-DRAFT.json`, rows R1-R10 = 12 scored rows incl. R5a-c) on the `ar/calib*` branches
(`raw/calib-branches.txt`) after fixing the calibration-2 R10 failed manipulation check.

## R10 root cause (calibration 2)
The dose was "one burner per core" from `nproc`. On the lanes host `nproc` printed 10 because GNU `nproc`
honours `OMP_NUM_THREADS=10`; the host has 20 schedulable logical CPUs. Ten busy loops on 20 CPUs never make a
runnable task wait: the confirm-task median CPU-some stall share was 0.00166 / 0.00108 against 0.00352 unloaded,
so the manipulation check failed while G7 passed (0.982 / 0.986). R10b (30 burners) and owner-ruled R10c
(1.5 x getconf = 30) reached 0.65-0.81 and passed.

## Fix (durable, harness-level)
- `harness/ar/runner/load_dose.py`: `effective_cpus()` (sched affinity + cgroup v2 cpu.max; never nproc or
  OMP_NUM_THREADS), `burner_dose(factor>1)`, PSI reader, fail-closed `probe_contention()`, and
  `manipulation_check()` with the calib2 strict rule and the calib3 rule (>= max(0.05, 10 x unloaded)).
- `tools/with-load.sh auto` takes the dose from `load_dose.py` and refuses any numeric dose <= CPUs.
- `tools/preflight.sh` probes contention before the first R10 trial and exits non-zero if PSI shows none.
- Tests: `harness/ar/tests/test_load_dose.py` replays the calib2 values (R10 fails, R10b/R10c pass).

## Not yet done
The live rerun needs the lanes host (hostless, quiet-timed, cua-x11-session, champion binaries; calib2 took
about 5 h wall). Freeze this prereg with owner sign-off before the first trial.
