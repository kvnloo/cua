#!/usr/bin/env bash
# build-base.sh <smoke|champion|rebuild>: the champion-commit builds (run under hostless, flock cargo-build.lock).
#   smoke    -> bin/cua-driver-smoke-457bc65d4: PRE-FREEZE host verification only (probe.py, infra smoke);
#               never used by any calibration row, A/A or tau.
#   champion -> bin/cua-driver-ar-base-457bc65d4 (target cua-release-ar): the champion arm of every row and A/A base.
#   rebuild  -> bin/cua-driver-ar-aa-rebuild-457bc65d4: A/A rebuild arm; own detached worktree, own target dir,
#               4096-byte padding variable in the build environment (ar-aa-2026-10-02 design), so the binary differs.
set -uo pipefail
. "$(cd "$(dirname "$0")" && pwd)/env.sh"
mkdir -p $D/builds
case "$1" in
  smoke)    flock $LOCK nice -n 19 $L/build-driver.sh $L/ar-calib smoke-457bc65d4 smoke > $D/builds/smoke.build.out 2>&1 ;;
  champion) flock $LOCK nice -n 19 $L/build-driver.sh $L/ar-calib ar-base-457bc65d4 cua-release-ar > $D/builds/champion.build.out 2>&1 ;;
  rebuild)  [ -d $L/ar-aa-rebuild ] || git -C $H worktree add -q --detach $L/ar-aa-rebuild $CH
            AR_AA_PADDING=$(head -c 2048 /dev/urandom | od -An -tx1 | tr -d ' \n' | head -c 4096) \
              flock $LOCK nice -n 19 $L/build-driver.sh $L/ar-aa-rebuild ar-aa-rebuild-457bc65d4 aa-rebuild > $D/builds/rebuild.build.out 2>&1 ;;
  *) echo "usage: build-base.sh smoke|champion|rebuild" >&2; exit 2 ;;
esac
rc=$?
tail -3 $D/builds/$1.build.out
exit $rc
