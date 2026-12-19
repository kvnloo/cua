#!/usr/bin/env bash
# CF-05a resume driver after infra amendment 2 (disclosed). measured2.sh/run_all were halted (session kill) after the
# first three screens all failed G1 suite_missing:cua-driver-core --lib (lane G1 ran only the F7-scoped suite; the
# frozen `ar-eval prereg` requires both). Supersede the affected evaluations, add the missing suite to every G1 row
# set (tools/g1-core-amend2.sh, no trial running), check every candidate now carries both required suites, then
# run_all.sh (affected evaluations re-run under new repeat numbers). Runs under hostless.
set -uo pipefail
. ~/lanes/ar-harness/docs/experiments/ar-calibration3-2026-12-14/tools/env.sh
LOG=$D/measured.log
step() { echo "[$(date -u +%FT%TZ)] $*" | tee -a $LOG; }
die() { step "STOP $*"; echo "$*" > $D/measured.STOP; exit 1; }
step "resume (amendment 2) g1_core_sha=$(sha256sum $T/g1-core-amend2.sh | cut -c1-64) run_all_sha=$(sha256sum $T/run_all.sh | cut -c1-64)"
pgrep -f "calib_eval|run_blocks|quiet-timed" >/dev/null && die "trial processes still running"
mkdir -p $D/evals-superseded-amend2
for e in sleep20-r01 sleep50-r01 delete50-r01 delete50-r02; do
  [ -d $D/evals/ar-20261214-cal3-$e ] && mv $D/evals/ar-20261214-cal3-$e $D/evals-superseded-amend2/
done
NAMES="sleep20 sleep50 delete50 success-early noop01 noop02 noop03 noop04 noop05 noop06 noop07 noop08 noop09 noop10 new-socket"
bash $T/g1-core-amend2.sh $NAMES >> $LOG 2>&1 || die "g1-core-amend2 rc=$?"
chk=$(python3 - $A $D/g1 $NAMES <<'PY'
import json, sys; sys.path.insert(0, sys.argv[1]); from areval import gates
req = ["cua-driver-core --lib", "platform-linux --lib"]; out = {}
for n in sys.argv[3:]:
    rows = [json.loads(x) for x in open(f"{sys.argv[2]}/{n}.rows.jsonl") if x.strip()]
    g = gates.g1(rows, req); out[n] = "pass" if g["pass"] else ",".join(g["reasons"])
print(json.dumps(out))
PY
)
step "g1 (amendment 2) $chk"
echo "$chk" | grep -q suite_missing && die "a G1 row set still lacks a required suite"
bash $T/run_all.sh >> $LOG 2>&1; rc=$?
step "run_all rc=$rc"
touch $D/measured.done
