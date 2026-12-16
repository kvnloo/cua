#!/usr/bin/env bash
# CF-05a resume driver after infra amendment 3 (disclosed). measured3.sh/run_all were halted (session kill) after
# delete50-r12 and delete50-r03 both stopped INFRA at confirm: the frozen browser spot runner creates
# $TMPDIR/b<trial_id> with exist_ok=False and leaves it; this kit's TMPDIR is the shared /tmp, so a later evaluation
# reusing a trial id hit FileExistsError. delete50-r04 was killed mid-confirm by the halt. Supersede those three, clear
# the stale Xvfb :99 lock the kill left (no X server running), then run_all.sh: calib_eval.sh / run_feedback.sh now
# sweep this user's /tmp/b<digits> first; affected evaluations re-run under new repeat numbers. Runs under hostless.
set -uo pipefail
. ~/lanes/ar-harness/docs/experiments/ar-calibration3-2026-12-14/tools/env.sh
LOG=$D/measured.log
step() { echo "[$(date -u +%FT%TZ)] $*" | tee -a $LOG; }
die() { step "STOP $*"; echo "$*" > $D/measured.STOP; exit 1; }
step "resume (amendment 3) calib_eval_sha=$(sha256sum $T/calib_eval.sh | cut -c1-64) run_feedback_sha=$(sha256sum $T/run_feedback.sh | cut -c1-64) run_all_sha=$(sha256sum $T/run_all.sh | cut -c1-64)"
pgrep -f "calib_eval|run_blocks|quiet-timed|session.py|Xvfb" >/dev/null && die "trial processes still running"
mkdir -p $D/evals-superseded-amend3
for e in delete50-r12 delete50-r03 delete50-r04; do
  [ -d $D/evals/ar-20261214-cal3-$e ] && mv $D/evals/ar-20261214-cal3-$e $D/evals-superseded-amend3/
done
for f in /tmp/.X99-lock /tmp/.X11-unix/X99; do [ -O "$f" ] && rm -f "$f"; done
step "superseded (amendment 3) $(ls $D/evals-superseded-amend3 | tr '\n' ' ')stale_x99=$(ls /tmp/.X99-lock /tmp/.X11-unix/X99 2>/dev/null | wc -l)"
bash $T/run_all.sh >> $LOG 2>&1; rc=$?
step "run_all rc=$rc"
touch $D/measured.done
