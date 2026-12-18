#!/usr/bin/env bash
# Boot an owned headless Sway + PipeWire + AT-SPI session as uid `cua` on Ubuntu 24.04.
# Preserves guest-start.sh invariants: xwayland disabled, HEADLESS-1 1440x1000, dummy null sink, owned marker.
set -euo pipefail
export HOME=/home/cua USER=cua LOGNAME=cua
export XDG_RUNTIME_DIR=/tmp/hobbylm-runtime
export XDG_CONFIG_HOME=/tmp/hobbylm-config XDG_CACHE_HOME=/tmp/hobbylm-cache
export XDG_CURRENT_DESKTOP=sway XDG_SESSION_TYPE=wayland
export GDK_BACKEND=wayland QT_QPA_PLATFORM=wayland
export WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1
export LIBSEAT_BACKEND=noop
export NO_AT_BRIDGE=0 GTK_MODULES=gail:atk-bridge GSETTINGS_BACKEND=keyfile
unset DISPLAY WAYLAND_DISPLAY SWAYSOCK HYPRLAND_INSTANCE_SIGNATURE WAYLAND_SOCKET

rm -rf "$XDG_RUNTIME_DIR" "$XDG_CONFIG_HOME" "$XDG_CACHE_HOME"
mkdir -p "$XDG_RUNTIME_DIR" "$XDG_CONFIG_HOME" "$XDG_CACHE_HOME"
chmod 700 "$XDG_RUNTIME_DIR"

cat > "$XDG_CONFIG_HOME/sway.conf" <<'EOF'
xwayland disable
output HEADLESS-1 mode 1440x1000
seat seat0 xcursor_theme Adwaita 24
EOF

if [[ -z ${DBUS_SESSION_BUS_ADDRESS:-} ]]; then
    exec dbus-run-session -- "$0"
fi

# Start AT-SPI accessibility bus explicitly for headless GTK3 mate-calc
if [[ -x /usr/libexec/at-spi-bus-launcher ]]; then
    /usr/libexec/at-spi-bus-launcher --launch-immediately > /tmp/hobbylm-atspi.log 2>&1 &
fi
gsettings set org.gnome.desktop.interface toolkit-accessibility true || true
gsettings set org.gnome.desktop.interface gtk-theme Adwaita || true
gsettings set org.gnome.desktop.interface color-scheme default || true

sway --unsupported-gpu --config "$XDG_CONFIG_HOME/sway.conf" > /tmp/hobbylm-sway.log 2>&1 &
sway_pid=$!
trap 'kill "$sway_pid" 2>/dev/null || true' EXIT

for attempt in $(seq 1 120); do
    sockets=("$XDG_RUNTIME_DIR"/sway-ipc.*.sock)
    wayland=("$XDG_RUNTIME_DIR"/wayland-*)
    if [[ -S ${sockets[0]:-/nonexistent} && -S ${wayland[0]:-/nonexistent} ]]; then
        export SWAYSOCK=${sockets[0]} WAYLAND_DISPLAY=${wayland[0]##*/}
        break
    fi
    kill -0 "$sway_pid" || { cat /tmp/hobbylm-sway.log >&2; exit 1; }
    sleep 0.1
done
[[ -S ${SWAYSOCK:-/nonexistent} && -S "$XDG_RUNTIME_DIR/${WAYLAND_DISPLAY:-missing}" ]]
swaymsg -s "$SWAYSOCK" -t get_outputs > /tmp/hobbylm-outputs.json

printf '%s\n' '{"owner":"HobbyCuaEval","environment":"owned-linux-sway-v1"}' > /tmp/hobbylm-eval-owned.json
{
    printf 'export XDG_RUNTIME_DIR=%q\n' "$XDG_RUNTIME_DIR"
    printf 'export SWAYSOCK=%q\n' "$SWAYSOCK"
    printf 'export WAYLAND_DISPLAY=%q\n' "$WAYLAND_DISPLAY"
    printf 'export DBUS_SESSION_BUS_ADDRESS=%q\n' "$DBUS_SESSION_BUS_ADDRESS"
    printf 'export HOME=%q GDK_BACKEND=wayland QT_QPA_PLATFORM=wayland XDG_CURRENT_DESKTOP=sway XDG_SESSION_TYPE=wayland\n' "$HOME"
    printf 'export XDG_CONFIG_HOME=%q GSETTINGS_BACKEND=keyfile NO_AT_BRIDGE=0 GTK_MODULES=gail:atk-bridge\n' "$XDG_CONFIG_HOME"
    printf 'unset DISPLAY\n'
} > /tmp/hobbylm-desktop.env

# Start private dummy audio sink (PulseAudio / PipeWire)
if command -v pipewire >/dev/null 2>&1; then
    pipewire > /tmp/hobbylm-pipewire.log 2>&1 &
    sleep 0.5
    pipewire-pulse > /tmp/hobbylm-pulse.log 2>&1 &
    if command -v wireplumber >/dev/null 2>&1; then
        wireplumber > /tmp/hobbylm-wireplumber.log 2>&1 &
    fi
fi
for attempt in $(seq 1 100); do
    pactl info >/dev/null 2>&1 && break
    sleep 0.1
done
pactl load-module module-null-sink sink_name=hobbylm >/tmp/hobbylm-sink-id
pactl set-default-sink hobbylm
pactl set-sink-volume hobbylm 50%
pactl set-sink-mute hobbylm 0

echo "SWAY_GUEST_READY" > /tmp/hobbylm-sway-ready
wait "$sway_pid"
