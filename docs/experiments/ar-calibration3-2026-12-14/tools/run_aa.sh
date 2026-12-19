#!/usr/bin/env bash
# A/A of record for calibration 3 (run under hostless, after the prereg is frozen and after every build):
#   champion base vs padded rebuild of the same commit, plan.py --pairs 48 --soak 24 --seed 20261214
#   (3 quiet-timed blocks, ar-fix-2026-10-02 short-A/A design), then ar-eval aa --tau-out -> $D/aa/tau.json.
#   Pre-registered checks: T_act Delta_AA CI95 includes 0 (primary); whole-task Delta_AA <= ln(1+guardrail tau).
set -uo pipefail
. "$(cd "$(dirname "$0")" && pwd)/env.sh"
REB=$L/bin/cua-driver-ar-aa-rebuild-457bc65d4
[ -x $CHAMP ] && [ -x $REB ] || { echo "missing A/A binaries"; exit 2; }
mkdir -p $D/aa
python3 $A/runner/plan.py --eval-id ar-20261214-cal3-aa --champion $CHAMP --candidate $REB --pairs 48 --soak 24 \
  --seed 20261214 --out $D/aa/plan.json > /dev/null || exit 3
python3 $A/runner/run_blocks.py --plan $D/aa/plan.json --out-dir $D/aa --wt $H --label ar-20261214-cal3-aa > $D/aa/run_blocks.out 2>&1
rc=$?
echo "{\"run_blocks_rc\":$rc,\"utc\":\"$(date -u +%FT%TZ)\"}" >> $D/aa/aa.log
[ $rc -eq 0 ] || exit $rc
python3 $A/ar-eval aa --aa-rows $D/aa/raw/*.jsonl --out $D/aa/aa-summary.json --tau-out $D/aa/tau.json --seed 20261214 | tee -a $D/aa/aa.log
