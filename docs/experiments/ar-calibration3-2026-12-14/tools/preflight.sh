#!/usr/bin/env bash
# preflight.sh: run BEFORE any calibration-3 R10 trial. Records the dose inputs and fails closed (exit != 0)
# when the dose does not produce host CPU-some PSI contention >= 0.05 within a short probe.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
LD=${AR_LOAD_DOSE:-$HERE/../../../../harness/ar/runner/load_dose.py}
echo "{\"utc\":\"$(date -u +%FT%TZ)\",\"nproc\":\"$(nproc 2>/dev/null)\",\"getconf\":\"$(getconf _NPROCESSORS_ONLN)\",\"omp\":\"${OMP_NUM_THREADS:-}\"}"
python3 "$LD" dose --factor "${AR_CAL_LOAD_FACTOR:-1.5}" || exit 2
python3 "$LD" probe --factor "${AR_CAL_LOAD_FACTOR:-1.5}" --seconds "${AR_PROBE_SECONDS:-3}"
