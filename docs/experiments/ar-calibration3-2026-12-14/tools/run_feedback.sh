#!/usr/bin/env bash
# R8 positive control: plan + one quiet-timed block per session through feedback_session.py (run under hostless).
# usage: run_feedback.sh <out-dir> <kind: browser|gtk> <pairs> <seed>
set -euo pipefail
OUT=$1; KIND=$2; PAIRS=$3; SEED=$4
. "$(cd "$(dirname "$0")" && pwd)/env.sh"
BIN=$CHAMP
PY=$H/libs/cua-driver/examples/jev-use/.venv/bin/python
mkdir -p $OUT/chunks $OUT/raw $OUT/work $OUT/logs
# Infra amendment 3 (README): the frozen browser spot runner (harness/ar/runner/caller.py) makes the per-trial
# TMPDIR "$TMPDIR/b<trial_id>" with exist_ok=False and never removes it. This kit's TMPDIR is the shared /tmp (env.sh),
# so a later run whose plan reuses a trial id died with FileExistsError before its first spot row (INFRA). Each
# evaluation / feedback run now starts with no such leftover from an earlier one. Only this user's top-level
# /tmp/b<digits> directories are removed; no trial's environment changes.
sweep_browser_tmp() {
  local n; n=$(find /tmp -maxdepth 1 -type d -user "$(id -u)" -regextype posix-extended -regex '/tmp/b[0-9]+' | wc -l)
  find /tmp -maxdepth 1 -type d -user "$(id -u)" -regextype posix-extended -regex '/tmp/b[0-9]+' -exec rm -rf {} +
  printf '{"run":"%s","removed":%d,"left":%d,"utc":"%s"}\n' "$1" "$n" \
    "$(find /tmp -maxdepth 1 -type d -regextype posix-extended -regex '/tmp/b[0-9]+' | wc -l)" "$(date -u +%FT%TZ)" >> $D/amend3-sweeps.jsonl
}
sweep_browser_tmp "cal3-feedback-$KIND"
if [ "$KIND" = browser ]; then
  python3 $H/harness/ar/runner/plan.py --eval-id cal3-feedback-browser --champion $BIN --candidate $BIN --pairs 0 \
    --spot-browser-pairs $PAIRS --no-controls --seed $SEED --out $OUT/plan.json
else
  python3 $H/harness/ar/runner/plan.py --eval-id cal3-feedback-gtk --champion $BIN --candidate $BIN --pairs $PAIRS \
    --seed $SEED --out $OUT/plan.json
fi
n=$(python3 -c "import json,sys; print(len(json.load(open(sys.argv[1]))['sessions']))" $OUT/plan.json)
for k in $(seq 0 $((n-1))); do
  python3 -c "import json,sys; p=json.load(open(sys.argv[1])); open(sys.argv[2],'w').write(json.dumps(p['sessions'][int(sys.argv[3])]))" $OUT/plan.json $OUT/chunks/s$k.json $k
  pidns=$(python3 -c "import json,sys; print('1' if json.load(open(sys.argv[1]))['pidns'] else '0')" $OUT/chunks/s$k.json)
  pre=(); [ "$pidns" = 1 ] && pre=($H/harness/ar/sandbox/session-pidns.sh)
  t0=$(date +%s%3N)
  set +e
  ( cd $OUT && $L/bin/quiet-timed cal3-feedback-$KIND-s$k "${pre[@]}" env CUA_SESSION_ATSPI=1 CUA_SESSION_EXTRA_ENV=CUA_SESSION_ATSPI=1 \
      $L/cua-x11-session.sh $PY $T/feedback_session.py --wt $H --chunk $OUT/chunks/s$k.json --out $OUT/raw/s$k.jsonl --work $OUT/work/s$k ) > $OUT/logs/s$k.log 2>&1
  rc=$?
  set -e
  printf '{"session":%d,"label":"cal3-feedback-%s-s%d","rc":%d,"wall_ms":%d,"finished":"%s"}\n' $k $KIND $k $rc $(( $(date +%s%3N) - t0 )) "$(date -u +%FT%TZ)" >> $OUT/blocks.jsonl
done
