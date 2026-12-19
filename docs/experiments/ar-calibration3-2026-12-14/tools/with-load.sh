#!/usr/bin/env bash
# with-load.sh <n|auto> <cmd...>: run <cmd> with CPU burners alive for exactly its duration.
# Calibration 3: `auto` derives the dose from harness/ar/runner/load_dose.py (1.5 x schedulable logical
# CPUs, never nproc/OMP_NUM_THREADS; calib2 R10 root cause) and refuses a numeric dose that does not
# oversubscribe the CPUs. Kills only the burners it started.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
LD=${AR_LOAD_DOSE:-$HERE/../../../../harness/ar/runner/load_dose.py}
n=$1; shift
dose=$(python3 "$LD" dose --factor "${AR_CAL_LOAD_FACTOR:-1.5}") || { echo "[with-load] ABORT dose: $dose" >&2; exit 2; }
cpus=$(printf '%s' "$dose" | python3 -c 'import json,sys;print(json.load(sys.stdin)["cpus"])')
if [ "$n" = auto ]; then
  n=$(printf '%s' "$dose" | python3 -c 'import json,sys;print(json.load(sys.stdin)["burners"])')
elif [ "$n" -le "$cpus" ]; then
  echo "[with-load] ABORT burners=$n <= schedulable cpus=$cpus: load would not contend (calib2 R10)" >&2; exit 2
fi
pids=()
for _ in $(seq 1 "$n"); do ( while :; do :; done ) & pids+=($!); done
echo "[with-load] burners=$n cpus=$cpus dose=$dose started loadavg=$(cat /proc/loadavg 2>/dev/null)" >&2
"$@"; rc=$?
echo "[with-load] cmd rc=$rc loadavg=$(cat /proc/loadavg 2>/dev/null)" >&2
kill "${pids[@]}" 2>/dev/null
wait "${pids[@]}" 2>/dev/null
exit $rc
