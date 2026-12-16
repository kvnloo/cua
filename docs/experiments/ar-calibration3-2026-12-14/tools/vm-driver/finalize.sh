#!/usr/bin/env bash
# finalize.sh (calibration 3, VM, under hostless; written after the prereg freeze, disclosed in the packet):
# ledger chain check, analysis, packaging. Computes no verdict itself.
set -uo pipefail
. ~/lanes/ar-harness/docs/experiments/ar-calibration3-2026-12-14/tools/env.sh
[ -e $D/measured.done ] || { echo "measured run not done"; exit 2; }
sudo -n cat /var/log/calib3-bootstrap.log > $D/host/calib3-bootstrap.log 2>/dev/null || echo "bootstrap log unavailable" > $D/host/calib3-bootstrap.log
python3 $A/ar-eval verify --results $D/cal3-results.jsonl > $D/verify-chain.out 2>&1; echo "ar-eval verify rc=$?" | tee -a $D/verify-chain.out
python3 $T/analyze.py --run-dir $D --harness $A --prereg $PREREG --tau $TAU --quiet-ledger $D/quiet-lane-receipts.jsonl \
  --out $D/summary.json > $D/analyze.out 2>&1; echo "analyze rc=$?" | tee -a $D/analyze.out
python3 $T/package.py --run-dir $D --packet $X --quiet-ledger $D/quiet-lane-receipts.jsonl --repo $REPO \
  --tools-src $HOME/calib3-driver; echo "package rc=$?"
cp $D/verify-chain.out $D/analyze.out $X/raw/ 2>/dev/null
sed -i "s#$HOME/lanes#<lanes>#g; s#$HOME#<home>#g" $X/raw/verify-chain.out $X/raw/analyze.out
tar -C $X -czf $HOME/calib3-packet.tgz raw candidates tools/vm-driver
ls -la $HOME/calib3-packet.tgz
