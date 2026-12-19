#!/usr/bin/env bash
# cua-x11-session.sh <cmd...>: run <cmd> inside a fresh PRIVATE X11 + session D-Bus (+ AT-SPI) session and
# tear the whole session down when it exits (calibration-3 lanes kit, Ubuntu 24.04 VM).
#   Xvfb :N (first free N >= 99, 1920x1080x24, -nolisten tcp, cookie auth) + openbox + picom (xrender, no
#   config; the ci-jev-use.yml recipe) + a private dbus-daemon at unix:path=/tmp/dbus-<random> + (when
#   CUA_SESSION_ATSPI=1) at-spi-bus-launcher --launch-immediately, which serves org.a11y.Bus on that bus
#   with a unix:path= AT-SPI address under the private XDG_RUNTIME_DIR.
#   CUA_SESSION_EXTRA_ENV="K=V K2=V2" is exported into the session. Refuses to run next to a Wayland/Hyprland
#   session. Fails closed if any session component does not come up.
set -uo pipefail
[ -z "${WAYLAND_DISPLAY:-}" ] && [ -z "${HYPRLAND_INSTANCE_SIGNATURE:-}" ] || { echo "[session] refusing: host session variables" >&2; exit 97; }
[ $# -ge 1 ] || { echo "usage: cua-x11-session.sh <cmd...>" >&2; exit 2; }
RUN=$(mktemp -d "${TMPDIR:-/tmp}/x11-session.XXXXXX") || exit 96
pids=()
cleanup() {
  local rc=$?
  for ((i=${#pids[@]}-1; i>=0; i--)); do kill "${pids[$i]}" 2>/dev/null; done
  sleep 0.2
  for ((i=${#pids[@]}-1; i>=0; i--)); do kill -9 "${pids[$i]}" 2>/dev/null; wait "${pids[$i]}" 2>/dev/null; done
  [ -n "${DBUS_SOCK:-}" ] && rm -f "$DBUS_SOCK"
  rm -rf "$RUN"
  echo "[session] exit rc=$rc run_dir=$RUN" >&2
  exit $rc
}
trap cleanup EXIT
trap 'exit 143' TERM INT HUP
export XDG_RUNTIME_DIR=$RUN/xdg; mkdir -m 0700 "$XDG_RUNTIME_DIR"
export XAUTHORITY=$RUN/Xauthority; : > "$XAUTHORITY"
n=99; while [ -e /tmp/.X11-unix/X$n ] || [ -e /tmp/.X$n-lock ]; do n=$((n+1)); done
xauth -q -f "$XAUTHORITY" add ":$n" . "$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')" || exit 96
Xvfb ":$n" -screen 0 1920x1080x24 -nolisten tcp -auth "$XAUTHORITY" > "$RUN/xvfb.log" 2>&1 & pids+=($!)
for _ in $(seq 1 100); do [ -S /tmp/.X11-unix/X$n ] && break; sleep 0.05; done
[ -S /tmp/.X11-unix/X$n ] || { echo "[session] Xvfb :$n did not start" >&2; cat "$RUN/xvfb.log" >&2; exit 96; }
export DISPLAY=:$n
unset WAYLAND_DISPLAY
DBUS_SOCK=/tmp/dbus-$(tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 10)
exec 3> "$RUN/dbus.addr"
dbus-daemon --session --nofork --address="unix:path=$DBUS_SOCK" --print-address=3 > "$RUN/dbus.log" 2>&1 & pids+=($!)
exec 3>&-
for _ in $(seq 1 100); do [ -s "$RUN/dbus.addr" ] && break; sleep 0.05; done
DBUS_SESSION_BUS_ADDRESS=$(head -1 "$RUN/dbus.addr")
[ -n "$DBUS_SESSION_BUS_ADDRESS" ] || { echo "[session] dbus-daemon did not start" >&2; exit 96; }
export DBUS_SESSION_BUS_ADDRESS
if [ "${CUA_SESSION_ATSPI:-}" = 1 ]; then
  /usr/libexec/at-spi-bus-launcher --launch-immediately > "$RUN/atspi.log" 2>&1 & pids+=($!)
  ok=0
  for _ in $(seq 1 100); do
    gdbus call --session --dest org.a11y.Bus --object-path /org/a11y/bus --method org.a11y.Bus.GetAddress 2>/dev/null \
      | grep -q "unix:path=" && { ok=1; break; }
    sleep 0.05
  done
  [ $ok = 1 ] || { echo "[session] AT-SPI bus did not come up with a unix:path= address" >&2; cat "$RUN/atspi.log" >&2; exit 96; }
fi
openbox --sm-disable > "$RUN/openbox.log" 2>&1 & ob=$!; pids+=($ob)
picom --backend xrender --config /dev/null > "$RUN/picom.log" 2>&1 & pc=$!; pids+=($pc)
sleep 0.3
kill -0 $ob 2>/dev/null || { echo "[session] openbox died" >&2; cat "$RUN/openbox.log" >&2; exit 96; }
kill -0 $pc 2>/dev/null || { echo "[session] picom died" >&2; cat "$RUN/picom.log" >&2; exit 96; }
for kv in ${CUA_SESSION_EXTRA_ENV:-}; do export "$kv"; done
export GDK_BACKEND=x11 XDG_SESSION_TYPE=x11 NO_AT_BRIDGE=0
echo "[session] DISPLAY=$DISPLAY openbox=$ob picom=$pc dbus=$DBUS_SESSION_BUS_ADDRESS" >&2
"$@"
