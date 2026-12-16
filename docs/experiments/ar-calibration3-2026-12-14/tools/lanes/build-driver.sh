#!/usr/bin/env bash
# build-driver.sh <worktree> <label> <target-name>: one clean release build of the cua-driver binary for G1
# (calibration-3 lanes kit). Every workspace unit is cleaned first, so the log must show
# "Fresh workspace units: 0"; prints the lines runner/g1_rows.py parses and copies the binary to
# $AR_LANES/bin/cua-driver-<label>.
set -uo pipefail
WT=$1; LABEL=$2; TGT=$3
L=${AR_LANES:-$(cd "$(dirname "$0")" && pwd)}
export CARGO_HOME=${CARGO_HOME:-$HOME/.cargo} CARGO_TARGET_DIR=${AR_TARGETS:-$HOME/targets}/$TGT
export PATH=$CARGO_HOME/bin:$PATH
cd "$WT/libs/cua-driver/rust" || exit 2
echo "build start label=$LABEL head=$(git rev-parse HEAD)"
rustc --version; cargo --version
t0=$(date +%s)
# Clean every package whose source is under $WT: the workspace members AND the repo-local path
# dependencies outside the rust workspace (e.g. libs/cua/crates/cua-telemetry). The check below counts every
# Fresh unit under $WT, so the clean set must cover the same packages. (Infra amendment 1, 2026-12-15: the
# earlier --no-deps loop missed cua-telemetry, so every build after the first in a target dir reported
# "Fresh workspace units: 1".)
for p in $(cargo metadata --locked --offline --format-version 1 | jq -r --arg wt "$WT/" \
             '.packages[] | select(.manifest_path | startswith($wt)) | .name' | sort -u); do
  cargo clean --release --offline -p "$p" 2>/dev/null
done
cargo build --locked --offline --release -v -p cua-driver --features portal-input 2>&1 | tee "$CARGO_TARGET_DIR/.build-$LABEL.log"
rc=${PIPESTATUS[0]}
fresh=$(grep -E '^\s+Fresh ' "$CARGO_TARGET_DIR/.build-$LABEL.log" | grep -c "($WT" )
echo "Fresh workspace units: $fresh"
echo "rc=$rc"
[ $rc -eq 0 ] || exit $rc
bin=$CARGO_TARGET_DIR/release/cua-driver
sha=$(sha256sum "$bin" | cut -d' ' -f1)
mkdir -p "$L/bin"; cp -f "$bin" "$L/bin/cua-driver-$LABEL"
echo "build done label=$LABEL seconds=$(( $(date +%s) - t0 )) sha256=$sha"
