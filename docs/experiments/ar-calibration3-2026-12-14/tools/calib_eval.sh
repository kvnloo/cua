#!/usr/bin/env bash
# One calibration-3 evaluation, exactly as the calibrated proposer pipeline runs it (run under hostless):
#   G0 (ar-eval g0) -> G1 (rows from g1-all.sh) -> screen (24 pairs, tools/screen.py, decision metric) ->
#   [ranks] confirm task+spot sessions -> interim (ar-eval evaluate on a scratch ledger copy) ->
#   [no failure before G8] browser spot + 300-trial soak sessions -> final ar-eval evaluate -> ledger.
# usage: calib_eval.sh <name> <index> <repeat> [<tag>]
#   <tag> names the evaluation (default <name>); with AR_CAL_LOAD=<n> set, the screen and the confirm
#   task/spot sessions run through tools/run_blocks_loaded.py (with-load.sh <n|auto> inside each timed block;
#   row R10, AR_CAL_LOAD=auto = load_dose.burner_dose(1.5) over schedulable CPUs). Paths: tools/env.sh.
set -uo pipefail
NAME=$1; IDX=$2; REP=$3; TAG=${4:-$1}
. "$(cd "$(dirname "$0")" && pwd)/env.sh"
HC=$(jq -r .evaluator.harness_commit "$PREREG"); [ ${#HC} = 40 ] || { echo "no frozen prereg harness_commit"; exit 2; }
[ -s "$TAU" ] || { echo "no tau.json (run run_aa.sh first)"; exit 2; }
LEDGER=$D/cal3-results.jsonl
N01="cited, not duplicated: N-01R (RFC loop, local exp/n-01r-native-wait-ab-20261002 at 3bb4a7fc7) rules the 50 ms post-DoAction sleep DELETED on GTK3 AT-SPI background delivery"
EID=$(printf 'ar-20261214-cal3-%s-r%02d' "$TAG" "$REP"); E=$D/evals/$EID
SSEED=$((20261214 + 1000*IDX + 10*REP + 1)); CSEED=$((20261214 + 1000*IDX + 10*REP + 2))
RUNB=$A/runner/run_blocks.py; LOADED=0
if [ -n "${AR_CAL_LOAD:-}" ]; then
  RUNB=$T/run_blocks_loaded.py; LOADED=$AR_CAL_LOAD
  [ "$LOADED" = auto ] && LOADED=$(python3 $A/runner/load_dose.py dose --factor "${AR_CAL_LOAD_FACTOR:-1.5}" | jq -r .burners)
fi
mkdir -p $E
ms() { date +%s%3N; }
stamp() { printf '{"eval_id":"%s","stage":"%s","t_ms":%d,"utc":"%s"%s}\n' "$EID" "$1" "$(ms)" "$(date -u +%FT%TZ)" "${2:-}" >> $E/stages.jsonl; }
final() { printf '{"eval_id":"%s","name":"%s","tag":"%s","repeat":%d,"load_burners":%d,"stage":"%s","verdict":"%s","failed_gate":%s,"utc":"%s"}\n' \
  "$EID" "$NAME" "$TAG" "$REP" "$LOADED" "$1" "$2" "$3" "$(date -u +%FT%TZ)" > $E/final.json; stamp done; cat $E/final.json; exit 0; }
# F8: run_blocks.py retries a session that died before its first trial row (receipt field "retry"); the
# stamps record how many, so INFRA verdicts and silent re-runs are distinguishable in stages.jsonl.
session_retries() { cat "$1"/blocks.jsonl 2>/dev/null | jq -s '[.[] | select(.retry)] | length' 2>/dev/null || echo 0; }
stamp start ",\"screen_seed\":$SSEED,\"confirm_seed\":$CSEED,\"load_burners\":$LOADED"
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
sweep_browser_tmp "$EID"

REQ=$(awk -v n="$NAME" '$1==n{print $2}' $D/submit.log)
[ -n "$REQ" ] || { echo "no request for $NAME"; exit 2; }

# G0 (re-run per evaluation)
python3 $A/ar-eval g0 --repo $REPO --champion $CH --candidate ar/calib2/$NAME --itemcheck $IC --out $E/g0.inputs.json > $E/g0.json
stamp g0
if [ "$(jq -r .pass $E/g0.json)" != true ]; then final g0 REJECT '"G0"'; fi

# G1 rows (built and tested once per branch by g1-all.sh)
while ! grep -q "\"name\":\"$NAME\"" $D/g1/timing.jsonl 2>/dev/null; do sleep 20; done
LABEL=$(jq -r --arg n "$NAME" 'select(.name==$n) | .label' $D/g1/timing.jsonl | tail -1)
CAND=$L/bin/cua-driver-$LABEL
cp $D/g1/$NAME.rows.jsonl $E/g1.rows.jsonl
stamp g1_ready
# F7: required suites = the crates this candidate changed + their dependents (same rule as g1-all.sh)
REQ_SUITES=$(git -C $REPO diff --name-only $CH ar/calib2/$NAME | python3 $A/areval/g1_scope.py --suites | paste -sd, -)
G1OK=$(REQ_SUITES="$REQ_SUITES" python3 -c "
import json,os,sys; sys.path.insert(0,'$A'); from areval import gates
rows=[json.loads(x) for x in open('$E/g1.rows.jsonl') if x.strip()]
print('1' if gates.g1(rows,os.environ['REQ_SUITES'].split(','))['pass'] else '0')")
if [ "$G1OK" != 1 ] || [ ! -x "$CAND" ]; then final g1 REJECT '"G1"'; fi

python3 $A/ar-eval prereg --request "$REQ" --eval-id $EID --champion-commit $CH \
  --candidate-commit "$(git -C $REPO rev-parse ar/calib2/$NAME)" --champion-bin $CHAMP --candidate-bin $CAND \
  --tau $TAU --harness-commit $HC --seed $CSEED --soak 300 --n01 "$N01" --out $E/prereg.json > /dev/null || exit 3

# Screen: one fresh session of 24 pairs
python3 $A/runner/plan.py --eval-id $EID-scr --champion $CHAMP --candidate $CAND --pairs 24 --seed $SSEED --out $E/screen-plan.json > /dev/null
stamp screen_start
python3 $RUNB --plan $E/screen-plan.json --out-dir $E/screen --wt $H --label $EID-scr > $E/screen-blocks.out 2>&1
src=$?
stamp screen_end ",\"rc\":$src,\"retries\":$(session_retries $E/screen)"
if [ $src -ne 0 ]; then final screen INFRA null; fi
python3 $T/screen.py --harness $A --prereg $E/prereg.json --rows $E/screen/raw/*.jsonl --build-rows $E/g1.rows.jsonl \
  --g0 $E/g0.json --seed $SSEED --out $E/screen.json > /dev/null
V=$(jq -r .verdict $E/screen.json)
if [ "$V" != RANKS ]; then final screen "$V" "$(jq -c .failed_gate $E/screen.json)"; fi

# Confirm: fresh plan; task + spot_gtk3_text sessions first
python3 $A/runner/plan.py --eval-id $EID-cnf --champion $CHAMP --candidate $CAND --pairs 38 --spot-pairs 10 \
  --spot-browser-pairs 10 --soak 300 --seed $CSEED --out $E/confirm-plan.json > /dev/null
TASKS=$(jq -r '[.sessions[] | select(any(.trials[]; .kind=="task" and .pair_id != null)) | .session] | join(",")' $E/confirm-plan.json)
REST=$(jq -r '[.sessions[] | select(all(.trials[]; .kind!="task" or .pair_id == null)) | .session] | join(",")' $E/confirm-plan.json)
stamp confirm_task_start ",\"sessions\":\"$TASKS\""
python3 $RUNB --plan $E/confirm-plan.json --out-dir $E/confirm --wt $H --label $EID-cnf --sessions $TASKS > $E/confirm-blocks.out 2>&1
crc=$?
stamp confirm_task_end ",\"rc\":$crc,\"retries\":$(session_retries $E/confirm)"
if [ $crc -ne 0 ]; then final confirm INFRA null; fi
cp -f $LEDGER $E/scratch-ledger.jsonl 2>/dev/null || : > $E/scratch-ledger.jsonl
python3 $A/ar-eval evaluate --prereg $E/prereg.json --rows $E/confirm/raw/*.jsonl --build-rows $E/g1.rows.jsonl \
  --g0-inputs $E/g0.inputs.json --results $E/scratch-ledger.jsonl > $E/interim.json
FG=$(jq -r .failed_gate $E/interim.json)
if [ "$FG" = G8 ] || [ "$FG" = GS ]; then
  stamp confirm_rest_start ",\"sessions\":\"$REST\""
  python3 $A/runner/run_blocks.py --plan $E/confirm-plan.json --out-dir $E/confirm --wt $H --label $EID-cnf --sessions $REST >> $E/confirm-blocks.out 2>&1
  rrc=$?
  stamp confirm_rest_end ",\"rc\":$rrc,\"retries\":$(session_retries $E/confirm)"
  if [ $rrc -ne 0 ]; then final confirm INFRA null; fi
fi
python3 $A/ar-eval evaluate --prereg $E/prereg.json --rows $E/confirm/raw/*.jsonl --build-rows $E/g1.rows.jsonl \
  --g0-inputs $E/g0.inputs.json --results $LEDGER > $E/evaluate.json
final confirm "$(jq -r .verdict $E/evaluate.json)" "$(jq -c .failed_gate $E/evaluate.json)"
