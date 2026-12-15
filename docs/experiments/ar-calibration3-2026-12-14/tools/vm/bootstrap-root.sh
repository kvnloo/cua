#!/usr/bin/env bash
# bootstrap-root.sh (run once as root on the fresh calibration-3 VM, Ubuntu 24.04): fuse, packages, host fixes.
# Every host change is logged to /var/log/calib3-bootstrap.log (copied into the receipts).
set -euxo pipefail
exec > >(tee -a /var/log/calib3-bootstrap.log) 2>&1
# In-guest fuse (in addition to --max-run-duration=25200s / --instance-termination-action=DELETE)
shutdown -h +410 "calib3 in-guest fuse" || true
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q --no-install-recommends \
  xvfb xauth dbus-x11 at-spi2-core openbox picom xdotool x11-utils libglib2.0-bin \
  python3-gi gir1.2-gtk-3.0 gir1.2-atspi-2.0 libatk-bridge2.0-0 libatk-adaptor libgtk-3-0 \
  clang libclang-dev pkg-config build-essential libdbus-1-dev libpipewire-0.3-dev libspa-0.2-dev libei-dev \
  libx11-dev libxi-dev libxtst-dev libxext-dev libxkbcommon-dev libwayland-dev libssl-dev \
  bubblewrap jq git curl ca-certificates python3-venv fonts-dejavu-core util-linux procps
curl -fsSL -o /tmp/chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
apt-get install -y -q /tmp/chrome.deb; rm -f /tmp/chrome.deb
test -x /opt/google/chrome/chrome
# Host fix 1 (documented): Ubuntu 24.04 restricts unprivileged user namespaces through AppArmor, which
# breaks bwrap for a normal user. The sandbox (sandbox-driver.sh / session-pidns.sh) is unchanged.
if [ "$(sysctl -n kernel.apparmor_restrict_unprivileged_userns 2>/dev/null || echo 0)" != 0 ]; then
  sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
  echo 'kernel.apparmor_restrict_unprivileged_userns=0' > /etc/sysctl.d/60-calib3-userns.conf
fi
# Host fix 2 (documented): sandbox-driver.sh builds the sandbox root from /usr with /lib64 -> usr/lib (the
# Arch layout of the original lane host). On Debian/Ubuntu the ELF interpreter lives only in
# /usr/lib/x86_64-linux-gnu (and /usr/lib64); add the Arch-layout path so /lib64/ld-linux-x86-64.so.2
# resolves inside the sandbox. Host-side symlink only; the sandbox script is unchanged.
[ -e /usr/lib/ld-linux-x86-64.so.2 ] || ln -s x86_64-linux-gnu/ld-linux-x86-64.so.2 /usr/lib/ld-linux-x86-64.so.2
# Non-root lane user
id ar >/dev/null 2>&1 || useradd -m -s /bin/bash ar
test -r /proc/pressure/cpu && cat /proc/pressure/cpu
echo BOOTSTRAP_OK
