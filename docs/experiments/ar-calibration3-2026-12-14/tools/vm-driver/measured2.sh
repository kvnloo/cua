#!/usr/bin/env bash
# CF-05a measured phase, resume driver after infra amendment 1 (disclosed). measured.sh was halted (kill -9) after
# g1-all because every G1 build row had ok=false from a lane-tooling defect (tools/lanes/build-driver.sh cleaned only
# the rust workspace members, not the repo-local path dependency cua-telemetry, so "Fresh workspace units: 1").
# The A/A of record (champion vs rebuild, both built with Fresh units 0, unaffected) ran to completion untouched.
# This driver: wait for run_aa.sh, apply the identical pre-registered A/A check (fail => STOP, never re-run), keep the
# defective G1 outputs in g1-superseded-amend1/, re-run G1 x15 with the fixed build-driver.sh (after the A/A, before
# the first row; no build overlaps a trial), then run_all.sh. Runs under hostless.
set -uo pipefail
. ~/lanes/ar-harness/docs/experiments/ar-calibration3-2026-12-14/tools/env.sh
LOG=$D/measured.log
step() { echo "[$(date -u +%FT%TZ)] $*" | tee -a $LOG; }
die() { step "STOP $*"; echo "$*" > $D/measured.STOP; exit 1; }
step "resume (amendment 1) build_driver_sha=$(sha256sum $L/build-driver.sh | cut -c1-64)"
while pgrep -f tools/run_aa.sh >/dev/null; do sleep 5; done
[ -s $D/aa/tau.json ] || die "run_aa produced no tau.json: $(tail -3 $D/aa/aa.log)"
python3 - "$D/aa/aa-summary.json" "$D/aa/tau.json" > $D/aa/aa-check.json <<'PY' || die "A/A pre-registered checks FAILED: $(cat $D/aa/aa-check.json)"
import json, math, sys
s = json.load(open(sys.argv[1])); t = json.load(open(sys.argv[2]))
act, whole = s["T_act"], s["whole_task_T"]
c = {"primary_T_act_ci_includes_zero": bool(act["ci_includes_zero"]), "T_act_ci95_ln": act["ci95_ln"],
     "guardrail_whole_task_delta_aa_ln": whole["delta_aa_ln"], "guardrail_bound_ln": math.log1p(t["guardrail"]["tau"]),
     "decision_metric": s["decision_metric"], "tau": t["tau"], "n_pairs_required": t["n_pairs_required"]}
c["guardrail_ok"] = whole["delta_aa_ln"] <= c["guardrail_bound_ln"]
c["pass"] = c["primary_T_act_ci_includes_zero"] and c["guardrail_ok"] and c["decision_metric"] == "T_act"
print(json.dumps(c)); sys.exit(0 if c["pass"] else 1)
PY
step "A/A ok $(cat $D/aa/aa-check.json)"
mv $D/g1 $D/g1-superseded-amend1 || die "cannot move superseded g1"
bash $T/g1-all.sh sleep20 sleep50 delete50 success-early noop01 noop02 noop03 noop04 noop05 noop06 noop07 noop08 noop09 noop10 new-socket >> $LOG 2>&1 || die "g1-all rc=$?"
nf=$(cat $D/g1/*.rows.jsonl | grep '"kind": "build"' | grep -vc '"fresh_units": 0,')
step "g1 (amended) done $(wc -l < $D/g1/timing.jsonl) rows; build rows ok=true: $(cat $D/g1/*.rows.jsonl | grep '"kind": "build"' | grep -c '"ok": true') of 15; fresh_units!=0: $nf"
[ "$nf" = 0 ] || die "build-driver still reports fresh workspace units ($nf rows); tooling not fixed"
bash $T/run_all.sh >> $LOG 2>&1; rc=$?
step "run_all rc=$rc"
touch $D/measured.done
