#!/usr/bin/env bash
# Runs the candidate worktree's crate lib tests inside the private X11+AT-SPI session (precompiled).
set -uo pipefail
[ -n "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ] && [ -z "${HYPRLAND_INSTANCE_SIGNATURE:-}" ] || { echo refusing; exit 97; }
export CARGO_HOME=<mnt>/cargo-home-cua CARGO_TARGET_DIR=<mnt>/cargo-targets/ar-calib-test
export PATH=<home>/.cargo/bin:$PATH
cd <lanes>/ar-calib/libs/cua-driver/rust
echo "head=$(git rev-parse HEAD)"
# usage: tests-in-session.sh [<pkg>...]   (default: both crates; g1-all.sh passes the scoped set from g1_scope.py)
# F7: a failed suite is re-run ONCE (a transient failure under fleet load must not reject a candidate by
# itself); both attempts stay in the log, one "### cargo test" section each, and gates.g1 accepts
# fail-then-pass as `flaky_suites` and rejects anything else. A passing suite is never re-run.
PKGS=("$@"); [ ${#PKGS[@]} -gt 0 ] || PKGS=(cua-driver-core platform-linux)
for pkg in "${PKGS[@]}"; do
  for attempt in 1 2; do
    echo "### cargo test -p $pkg --lib"
    nice -n 19 cargo test --locked --offline -j 4 -p "$pkg" --lib 2>&1 | grep -E '^test result|FAILED|panicked|^error|^failures:|^    [a-z_:]+$'
    rc=${PIPESTATUS[0]}
    echo "rc=$rc"
    [ "$rc" -eq 0 ] && break
  done
done
