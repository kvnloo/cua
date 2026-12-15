#!/usr/bin/env bash
# setup-lanes.sh <bundle> (run as the lane user): repo, worktrees, toolchains, venv, itemcheck, lane wrappers.
set -euxo pipefail
B=$1
L=$HOME/lanes; H=$L/ar-harness; CH=457bc65d45b2a87ac080b281ea777f8914002c29
mkdir -p $L/bin $L/locks $HOME/targets
if [ ! -d $H/.git ]; then
  git clone -q --no-checkout "$B" $H
  git -C $H fetch -q "$B" 'refs/remotes/origin/ar/calib*:refs/heads/ar/calib*' 'refs/heads/*:refs/heads/*'
  git -C $H checkout -q exp/ar-calibration3-20261214
fi
git -C $H cat-file -e $CH^{commit}
[ -d $L/ar-calib ] || git -C $H worktree add -q --detach $L/ar-calib $CH
# lane wrappers
X=$H/docs/experiments/ar-calibration3-2026-12-14/tools
install -m 0755 $X/lanes/quiet-timed $X/lanes/hostless $L/bin/
install -m 0755 $X/lanes/cua-x11-session.sh $X/lanes/build-driver.sh $L/
# toolchains
command -v rustup >/dev/null || curl -fsSL https://sh.rustup.rs | sh -s -- -y -q --profile minimal --default-toolchain 1.97.1
. $HOME/.cargo/env
rustup toolchain install 1.97.1 --profile minimal -c rustfmt
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH=$HOME/.local/bin:$PATH
(cd $L/ar-calib/libs/cua-driver/rust && cargo fetch --locked)
(cd $H/harness/ar/itemcheck && cargo fetch --locked && CARGO_TARGET_DIR=$HOME/targets/itemcheck cargo build --locked --offline --release)
# The jev-use venv (python of every session) is created in the harness checkout, from its lockfile.
(cd $H/libs/cua-driver/examples/jev-use && uv sync --frozen)
for d in $H $L/ar-calib; do git -C $d log -1 --format='%H %s' ; done
echo SETUP_OK
