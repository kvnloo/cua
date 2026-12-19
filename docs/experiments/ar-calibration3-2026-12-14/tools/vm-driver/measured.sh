#!/usr/bin/env bash
# CF-05a measured phase driver (sequencing only; every step is a frozen calib3 tool). Runs under hostless.
# Order from CALIB3-PREREG protocol.order: champion build, A/A rebuild, submit, G1 x15, A/A of record -> tau,
# A/A pre-registered checks (fail => stop, report FAIL(A/A), never re-run), then run_all.sh (R1..R10, R8).
set -uo pipefail
. ~/lanes/ar-harness/docs/experiments/ar-calibration3-2026-12-14/tools/env.sh
LOG=$D/measured.log
step() { echo "[$(date -u +%FT%TZ)] $*" | tee -a $LOG; }
die() { step "STOP $*"; echo "$*" > $D/measured.STOP; exit 1; }
step "start harness_head=$(git -C $H rev-parse HEAD) prereg_sha=$(sha256sum $PREREG | cut -c1-64)"
bash $T/build-base.sh champion >> $LOG 2>&1 || die "champion build rc=$?"
bash $T/build-base.sh rebuild  >> $LOG 2>&1 || die "rebuild build rc=$?"
step "builds done champion=$(sha256sum $CHAMP | cut -c1-64) rebuild=$(sha256sum $L/bin/cua-driver-ar-aa-rebuild-457bc65d4 | cut -c1-64)"
bash $T/submit-all.sh > $D/submit.log 2>&1 || die "submit-all rc=$?"
step "submitted $(wc -l < $D/submit.log)"
bash $T/g1-all.sh sleep20 sleep50 delete50 success-early noop01 noop02 noop03 noop04 noop05 noop06 noop07 noop08 noop09 noop10 new-socket >> $LOG 2>&1 || die "g1-all rc=$?"
step "g1 done $(wc -l < $D/g1/timing.jsonl) rows"
bash $T/run_aa.sh >> $LOG 2>&1 || die "run_aa rc=$?"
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
bash $T/run_all.sh >> $LOG 2>&1; rc=$?
step "run_all rc=$rc"
touch $D/measured.done
