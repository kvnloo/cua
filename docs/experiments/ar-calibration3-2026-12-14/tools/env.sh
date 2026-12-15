# env.sh: sourced by every calibration-3 tool on the dedicated VM (paths of the calibration-3 lanes kit).
L=${AR_LANES:-$HOME/lanes}; H=$L/ar-harness; A=$H/harness/ar; REPO=$L/ar-calib
X=$H/docs/experiments/ar-calibration3-2026-12-14; T=$X/tools
D=${AR_CAL3_DIR:-$HOME/calib3}
CH=457bc65d45b2a87ac080b281ea777f8914002c29
IC=$HOME/targets/itemcheck/release/itemcheck
TAU=$D/aa/tau.json
CHAMP=$L/bin/cua-driver-ar-base-457bc65d4
PREREG=$X/raw/CALIB3-PREREG.json
LOCK=$L/locks/cargo-build.lock
export TMPDIR=/tmp PYTHONDONTWRITEBYTECODE=1 AR_LANES=$L CARGO_HOME=$HOME/.cargo AR_TARGETS=$HOME/targets \
  AR_QUIET_RECEIPTS=$D/quiet-lane-receipts.jsonl PATH=$HOME/.cargo/bin:$HOME/.local/bin:$PATH
mkdir -p "$L/locks" "$D"
