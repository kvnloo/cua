#!/usr/bin/env bash
# Infra amendment 2 (2026-12-15, disclosed in README): G1 rows must carry every suite the frozen harness gate
# requires. `ar-eval prereg` (harness/ar/areval/cli.py) writes g1_required_suites = [cua-driver-core --lib,
# platform-linux --lib] and screen.py / gates.evaluate check that list, but g1-all.sh ran only the F7-scoped set
# (g1_scope.py: platform-linux for every candidate), so every screen failed G1 with suite_missing:cua-driver-core.
# This adds the missing suite for each candidate at the same head as its amended G1 build (no rebuild: the build
# rows from g1-all.sh stay as they are), in the same private X11+AT-SPI session and retry rule (tests-in-session.sh),
# and regenerates g1/<name>.rows.jsonl from the build output plus BOTH test logs. Scoped rows kept as
# g1/<name>.rows-scoped.jsonl. No gate, pass rule, tau or sandbox is touched; G1 only gets stricter.
set -uo pipefail
. "$(cd "$(dirname "$0")" && pwd)/env.sh"
WT=$REPO
ms() { date +%s%3N; }
for name in "$@"; do
  git -C $WT switch -q --detach ar/calib2/$name || exit 1
  head=$(git -C $WT rev-parse HEAD)
  want=$(jq -r --arg n "$name" 'select(.name==$n) | .head' $D/g1/timing.jsonl | tail -1)
  [ "$head" = "$want" ] || { echo "head mismatch for $name: $head vs amended G1 $want"; exit 1; }
  t0=$(ms)
  ( export CARGO_TARGET_DIR=$AR_TARGETS/ar-calib-test
    cd $WT/libs/cua-driver/rust && flock $LOCK nice -n 19 cargo test --locked --offline -j 6 --no-run -p cua-driver-core --lib ) > $D/g1/$name.compile-core.log 2>&1; crc=$?
  t1=$(ms)
  env CUA_SESSION_ATSPI=1 CUA_SESSION_EXTRA_ENV=CUA_SESSION_ATSPI=1 $L/cua-x11-session.sh $T/tests-in-session.sh cua-driver-core > $D/g1/$name.tests-core.log 2>&1; trc=$?
  t2=$(ms)
  [ -f $D/g1/$name.rows-scoped.jsonl ] || cp $D/g1/$name.rows.jsonl $D/g1/$name.rows-scoped.jsonl
  python3 $H/harness/ar/runner/g1_rows.py --build-out $D/g1/$name.build.out \
    --test-log $D/g1/$name.tests.log $D/g1/$name.tests-core.log --out $D/g1/$name.rows.jsonl > /dev/null
  printf '{"name":"%s","head":"%s","compile_rc":%d,"session_rc":%d,"test_compile_ms":%d,"test_run_ms":%d,"finished":"%s"}\n' \
    "$name" "$head" $crc $trc $((t1-t0)) $((t2-t1)) "$(date -u +%FT%TZ)" >> $D/g1/timing-core-amend2.jsonl
done
git -C $WT switch -q --detach $CH
