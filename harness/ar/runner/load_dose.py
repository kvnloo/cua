"""CPU-contention dose and manipulation check for loaded calibration rows (calibration 3).

Why this exists (calibration 2, row R10, FAILED manipulation check):
the R10 prereg dosed "10 burners, one per core" from `nproc`. On the lanes host `nproc` printed 10 only
because `OMP_NUM_THREADS=10` caps it (GNU coreutils honours OMP_NUM_THREADS / OMP_THREAD_LIMIT); the host
has 20 schedulable logical CPUs (affinity 0-19, no cgroup cpu.max). Ten busy loops on 20 CPUs never make a
runnable task wait, so the confirm task trials' median CPU "some" PSI stall share came out 0.00166 / 0.00108
against 0.00352 unloaded: the planted load did not load anything. R10b (30 burners) and the owner-ruled
R10c (1.5 x getconf _NPROCESSORS_ONLN = 30) both raised it to 0.65-0.81 and passed.

R10c fixed the dose by hand inside one packet script, pinned to 20 CPUs. This module makes the fix durable:
  * `effective_cpus()` counts the CPUs this process can actually run on (sched affinity, then a cgroup v2
    cpu.max quota), and never reads OMP_NUM_THREADS or nproc.
  * `burner_dose()` returns ceil(factor x effective CPUs) with factor > 1 required, so the dose always
    oversubscribes.
  * `probe_contention()` runs the burners for a short window BEFORE any loaded trial and fails closed when
    the host PSI does not show contention, so a no-op dose can no longer be discovered only at analysis.
  * `manipulation_check()` replays the calibration-2 rule (strict `>`) and a calibration-3 rule that also
    requires an absolute floor and a ratio over the unloaded baseline (R10's 0.0017 vs 0.0035 fails both
    rules; the noise-level `>` alone would have let a 0.0036 pass).

CLI (JSON on stdout):
  python3 load_dose.py dose [--factor 1.5]
  python3 load_dose.py probe [--factor 1.5] [--seconds 3]
  python3 load_dose.py check --loaded 0.65 0.66 --unloaded 0.0035 [--rule calib3]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from statistics import median
from typing import Iterable, Literal, Sequence

DEFAULT_FACTOR = 1.5
# Calibration-3 manipulation rule: loaded median CPU-some stall share must clear an absolute floor AND be
# RATIO x the unloaded median. Calibration 2 measured unloaded 0.0035 and loaded (working dose) 0.65-0.81,
# so the margins are >2 orders of magnitude on both sides of these thresholds.
CALIB3_FLOOR = 0.05
CALIB3_RATIO = 10.0
PSI_CPU = Path("/proc/pressure/cpu")
CGROUP_ROOT = Path("/sys/fs/cgroup")

Rule = Literal["calib2_strict", "calib3"]


class DoseError(RuntimeError):
    """The host cannot be dosed safely (unknown CPU count, factor <= 1, no PSI, probe saw no contention)."""


def _cgroup_cpu_quota(root: Path = CGROUP_ROOT, proc_cgroup: Path = Path("/proc/self/cgroup")) -> float | None:
    """CPUs allowed by the cgroup v2 cpu.max quota of this process (None when unlimited or not cgroup v2)."""
    try:
        rel = None
        for line in proc_cgroup.read_text().splitlines():
            hier, _, path = line.split(":", 2)
            if hier == "0":
                rel = path
        if rel is None:
            return None
        cur = (root / rel.lstrip("/")).resolve()
        best: float | None = None
        # The tightest quota on the path to the root wins.
        while True:
            f = cur / "cpu.max"
            if f.exists():
                quota, period = (f.read_text().split() + ["100000"])[:2]
                if quota != "max" and int(period) > 0:
                    q = int(quota) / int(period)
                    best = q if best is None else min(best, q)
            if cur == root.resolve() or cur.parent == cur:
                break
            cur = cur.parent
        return best
    except (OSError, ValueError):
        return None


def effective_cpus(*, affinity: Iterable[int] | None = None, quota: float | None | str = "auto",
                   cpu_count: int | None = None) -> int:
    """Logical CPUs this process can run on. Ignores OMP_NUM_THREADS / OMP_THREAD_LIMIT / nproc on purpose."""
    if affinity is None and hasattr(os, "sched_getaffinity"):
        affinity = os.sched_getaffinity(0)
    n = len(set(affinity)) if affinity is not None else (cpu_count if cpu_count is not None else os.cpu_count())
    if not n or n < 1:
        raise DoseError("cannot determine schedulable CPU count")
    q = _cgroup_cpu_quota() if quota == "auto" else quota
    if q is not None and q > 0:
        n = min(n, max(1, math.ceil(q)))
    return int(n)


def burner_dose(factor: float = DEFAULT_FACTOR, cpus: int | None = None) -> int:
    """Number of busy-loop burners that oversubscribes the CPUs by `factor` (> 1 required)."""
    if not (isinstance(factor, (int, float)) and math.isfinite(factor) and factor > 1.0):
        raise DoseError(f"factor must be a finite number > 1 so burners outnumber CPUs, got {factor!r}")
    c = effective_cpus() if cpus is None else int(cpus)
    if c < 1:
        raise DoseError(f"cpus must be >= 1, got {c}")
    return max(c + 1, math.ceil(factor * c))


def read_psi_cpu_some_total_us(path: Path = PSI_CPU) -> int:
    """Cumulative CPU 'some' stall time in microseconds from /proc/pressure/cpu."""
    try:
        text = path.read_text()
    except OSError as e:
        raise DoseError(f"PSI unavailable at {path}: {e}") from e
    for line in text.splitlines():
        if line.startswith("some "):
            for tok in line.split():
                if tok.startswith("total="):
                    return int(tok.split("=", 1)[1])
    raise DoseError(f"no 'some total=' line in {path}")


def stall_share(stall_us: float | None, t_spawn_ns: int | None, t_exit_ns: int | None) -> float | None:
    """Per-trial CPU-some stall share, same definition as calibration-2 analyze.py."""
    dur = (t_exit_ns or 0) - (t_spawn_ns or 0)
    if stall_us is None or dur <= 0:
        return None
    return stall_us * 1000 / dur


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    burners: int
    cpus: int
    seconds: float
    stall_share: float
    floor: float
    reason: str


def probe_contention(*, factor: float = DEFAULT_FACTOR, seconds: float = 3.0, floor: float = CALIB3_FLOOR,
                     psi_path: Path = PSI_CPU) -> ProbeResult:
    """Run the dose for `seconds` and measure the host CPU-some stall share. Fails closed (ok=False)."""
    cpus = effective_cpus()
    n = burner_dose(factor, cpus)
    try:
        before = read_psi_cpu_some_total_us(psi_path)
    except DoseError as e:
        return ProbeResult(False, n, cpus, 0.0, 0.0, floor, f"psi_unavailable: {e}")
    procs = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(n)]
    t0 = time.monotonic()
    try:
        time.sleep(seconds)
        after = read_psi_cpu_some_total_us(psi_path)
        wall = time.monotonic() - t0
    finally:
        for p in procs:
            p.kill()
        for p in procs:
            p.wait()
    share = (after - before) / (wall * 1e6) if wall > 0 else 0.0
    ok = share >= floor
    return ProbeResult(ok, n, cpus, round(wall, 3), share, floor,
                       "contention_observed" if ok else "dose_did_not_contend")


@dataclass(frozen=True)
class ManipulationResult:
    ok: bool
    rule: Rule
    unloaded_median: float | None
    per_repeat: list[dict] = field(default_factory=list)
    reason: str = ""


def manipulation_check(loaded: Sequence[float | None], unloaded: Sequence[float | None], *,
                       rule: Rule = "calib3", floor: float = CALIB3_FLOOR,
                       ratio: float = CALIB3_RATIO) -> ManipulationResult:
    """Did the planted load actually load the confirm task? Every loaded repeat must pass (fail closed)."""
    base = [x for x in unloaded if x is not None and math.isfinite(x)]
    if not base:
        return ManipulationResult(False, rule, None, [], "no_unloaded_baseline")
    if not loaded:
        return ManipulationResult(False, rule, median(base), [], "no_loaded_repeats")
    b = median(base)
    per = []
    for x in loaded:
        if x is None or not math.isfinite(x):
            per.append({"share": x, "ok": False, "why": "missing_share"})
            continue
        if rule == "calib2_strict":
            ok, why = x > b, ("above_unloaded" if x > b else "not_above_unloaded")
        elif rule == "calib3":
            need = max(floor, ratio * b)
            ok, why = x >= need, (f">= {need:.6g}" if x >= need else f"below {need:.6g}")
        else:
            raise ValueError(f"unknown rule {rule!r}")
        per.append({"share": x, "ok": ok, "why": why})
    ok = all(p["ok"] for p in per)
    return ManipulationResult(ok, rule, b, per, "all_repeats_loaded" if ok else "manipulation_failed")


def _main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dose")
    d.add_argument("--factor", type=float, default=DEFAULT_FACTOR)
    p = sub.add_parser("probe")
    p.add_argument("--factor", type=float, default=DEFAULT_FACTOR)
    p.add_argument("--seconds", type=float, default=3.0)
    c = sub.add_parser("check")
    c.add_argument("--loaded", type=float, nargs="+", required=True)
    c.add_argument("--unloaded", type=float, nargs="+", required=True)
    c.add_argument("--rule", choices=["calib2_strict", "calib3"], default="calib3")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "dose":
            cpus = effective_cpus()
            out = {"cpus": cpus, "factor": a.factor, "burners": burner_dose(a.factor, cpus),
                   "omp_num_threads_env": os.environ.get("OMP_NUM_THREADS")}
            print(json.dumps(out))
            return 0
        if a.cmd == "probe":
            r = probe_contention(factor=a.factor, seconds=a.seconds)
            print(json.dumps(asdict(r)))
            return 0 if r.ok else 3
        r = manipulation_check(a.loaded, a.unloaded, rule=a.rule)
        print(json.dumps(asdict(r)))
        return 0 if r.ok else 1
    except DoseError as e:
        print(json.dumps({"error": str(e)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(_main())
