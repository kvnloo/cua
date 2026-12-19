#!/usr/bin/env bash
# Runs every calibration-3 evaluation in the pre-registered order (run under hostless):
# rows R1-R7, R9 (calib_eval.sh), then R10 (preflight.sh first; delete50 under planted load, AR_CAL_LOAD=auto),
# then R8 (run_feedback.sh). Skips evaluations that already have final.json (resume after a crash).
set -uo pipefail
. "$(cd "$(dirname "$0")" && pwd)/env.sh"
LOG=$D/run_all.log
list=("sleep20 1 1" "sleep50 2 1")
for r in 1 2 3 4 5 6 7 8 9 10; do list+=("delete50 3 $r"); done
list+=("success-early 4 1" "g0-frozen-item 5 1" "g0-test-item 6 1" "g0-trace-line 7 1" "g0-scanner 8 1")
for i in 01 02 03 04 05 06 07 08 09 10; do list+=("noop$i $((8 + 10#$i)) 1"); done
list+=("new-socket 19 1")
# Infra amendment 2 (README): the evaluations it affected (G1 suite_missing before the fix; delete50-r02 killed
# mid-screen by the halt) are kept in evals-superseded-amend2/ and re-run in full under a new repeat number.
# Infra amendment 3 (README): delete50-r12 and -r03 (INFRA: browser spot /tmp/b<trial_id> collision) and -r04 (killed
# mid-confirm by the halt) are kept in evals-superseded-amend3/ and re-run in full under new repeat numbers 13-15.
remap() { case "$1 $2" in "sleep20 1"|"sleep50 1") echo 2 ;; "delete50 1") echo 11 ;; "delete50 2") echo 13 ;;
  "delete50 3") echo 14 ;; "delete50 4") echo 15 ;; *) echo $2 ;; esac; }
for item in "${list[@]}"; do
  set -- $item
  set -- $1 $2 $(remap $1 $3)
  eid=$(printf 'ar-20261214-cal3-%s-r%02d' "$1" "$3")
  [ -f $D/evals/$eid/final.json ] && continue
  $T/calib_eval.sh "$1" "$2" "$3" >> $LOG 2>&1
done
# R10: preflight FIRST (its JSON lines open the R10 log); it must exit 0 before any R10 trial.
R10LOG=$D/r10.log
if [ ! -f $D/r10.preflight.ok ]; then
  $T/preflight.sh > $D/r10.preflight.out 2>&1; prc=$?
  cat $D/r10.preflight.out >> $R10LOG
  # the calib2 root cause must stay dead: OMP_NUM_THREADS=8 must not change the dose, and a dose <= CPUs is refused
  echo "{\"omp8_dose\":$(OMP_NUM_THREADS=8 python3 $A/runner/load_dose.py dose)}" >> $R10LOG
  OMP_NUM_THREADS=8 $T/with-load.sh 8 true >> $R10LOG 2>&1; wrc=$?
  echo "{\"preflight_rc\":$prc,\"with_load_8_rc\":$wrc,\"utc\":\"$(date -u +%FT%TZ)\"}" >> $R10LOG
  if [ $prc -ne 0 ] || [ $wrc -eq 0 ]; then echo "R10_PREFLIGHT_FAILED prc=$prc wrc=$wrc" | tee -a $R10LOG >> $LOG; R10_BLOCKED=1
  else touch $D/r10.preflight.ok; fi
fi
if [ -z "${R10_BLOCKED:-}" ]; then
  # 2 assessable repeats; a repeat that stops INFRA before its confirm task rows exist is replaced by the next
  # repeat number, at most twice (pre-registered; same rule as calibration-2 R10c). All attempts are reported.
  assessable() { ls "$D/evals/$1/confirm/raw/"*.jsonl >/dev/null 2>&1 || ls "$D/evals/$1/screen.json" >/dev/null 2>&1 && [ "$(jq -r .verdict $D/evals/$1/final.json)" != INFRA ]; }
  ok=0; r=1
  while [ $ok -lt 2 ] && [ $r -le 4 ]; do
    eid=$(printf 'ar-20261214-cal3-%s-r%02d' delete50-load "$r")
    [ -f $D/evals/$eid/final.json ] || AR_CAL_LOAD=auto $T/calib_eval.sh delete50 20 "$r" delete50-load >> $R10LOG 2>&1
    if assessable $eid; then ok=$((ok+1)); else echo "{\"eval_id\":\"$eid\",\"not_assessable\":true}" >> $R10LOG; fi
    r=$((r+1))
  done
fi
echo ROWS_DONE >> $LOG
# R8 positive control (champion binary in both arms; neither ledger nor candidate build)
[ -f $D/feedback/browser/blocks.jsonl ] || $T/run_feedback.sh $D/feedback/browser browser 10 20263214 >> $LOG 2>&1
[ -f $D/feedback/gtk/blocks.jsonl ] || $T/run_feedback.sh $D/feedback/gtk gtk 12 20263314 >> $LOG 2>&1
echo ALL_DONE >> $LOG
