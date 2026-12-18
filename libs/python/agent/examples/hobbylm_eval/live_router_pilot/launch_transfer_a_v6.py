"""Launch Transfer A v6 (CF-10b, PREREG_TRANSFER_A_V6.md) on exactly ONE Spot 4-vCPU VM.

Derived from launch_transfer_a_v5.py (CF-10, incl. the CF-04c Python-side prefix filtering fix) with:
- VM name `hobbylm-ta6-cf10b-<MMDDHHMM>`; Spot `n2-standard-4`, falling back to `e2-standard-4` only if no
  zone can provision n2 (both ~$0.04-0.06/h Spot).
- Preflight: 0 existing `hobbylm-ta6-*` VMs AND 0 `hobbylm-ta6-*` disks AND total active `cua-*`/`hobbylm-*`
  VMs (incl. the new one) <= 2. Other lanes' VMs (e.g. CF-11 `hobbylm-cf11-*`) are only listed, never touched.
- MAX_VMS = 1 (no resume VM), `--max-run-duration=7200s`, `--instance-termination-action=DELETE`, in-guest
  `sudo shutdown -h +115` fuse, budget $0.50 (hard cap), runner soft deadline 5 min before the fuse.
- Cleanup trap: SIGTERM/SIGHUP/SIGINT raise SystemExit so `finally:` always runs; it deletes ONLY this lane's
  VM by exact name, confirms it ABSENT, deletes a leftover boot disk of that exact name if any, then confirms
  0 `hobbylm-ta6-*` VMs and 0 `hobbylm-ta6-*` disks (all listings filtered by prefix in Python).
- Run A only (bench60_v6 x {fwc_updated, cascade_v6}); runner = run_transfer_a_v6.py (llama threads=4).

gcloud runs with the caller's environment; set CLOUDSDK_CONFIG when the default config dir is not writable.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import signal
import subprocess as sp
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
EVAL_DIR = HERE.parent
SCRATCH = Path(
    "/Users/kvn/.t3/userdata/providers/antigravity/"
    "ac0a3dfd6dddb20962cecff6ee5fe65e19d3923be20e52c5ab52ff877f7e4c32/"
    "antigravity-acp/brain/22ed626e-dc29-42ac-a66f-977b8b0561b1/scratch"
)
PATCH = SCRATCH / "cua_exp3" / "stage" / "bailingmoe2_decoupled_head_dim.patch"
PROJECT = "kraj-gpu-credits"
GCS_BASE = "gs://kraj-gpu-credits-phase0/hobbylm-embed-140m/transfer_a_v6"
TUNED_Q8_GCS = "gs://kraj-gpu-credits-phase0/hobbylm-embed-140m/cua_v2c/out/hobbylm1b_cua_v2_r16_lr12e5_e2-Q8_0.gguf"
ZONES = ("us-central1-a", "us-central1-b", "us-central1-c", "us-east1-b", "us-west1-b")
MACHINE_TYPES = ("n2-standard-4",)  # CF-10b brief: Spot n2-standard-4 only (no e2 fallback)
SPOT_4VCPU_USD_HR = 0.06  # conservative upper bound for Spot n2-/e2-standard-4 in these zones
PD_SSD_50GB_USD_HR = 50 * 0.17 / 730.0
MAX_RUN_S = 7200
FUSE_MIN = 115
BUDGET_USD = 0.50
MAX_VMS = 1
MAX_ACTIVE_VMS_TOTAL = 2
# CF-04c: the unquoted gcloud filter `name~^(cua-|hobbylm-)` (used through v3) silently matches NOTHING, which
# made the v3 preflight count and post-teardown check vacuous. List every instance and filter by prefix here.
VM_PREFIXES = ("cua-", "hobbylm-")
LANE_PREFIX = "hobbylm-ta6-"
OUT_LOCAL_BASE = Path("/Users/kvn/workspace/sandbox/cua_factory/transfer_a_v6")
BUNDLE_FILES = (
    "pilot50_tasks.json", "transfer_a_bench160.json", "bench60_fresh.json", "PREREG_TRANSFER_A_V2.md",
    "llama_probs.py", "run_sway_pilot.py", "transfer_a_contract.py", "run_transfer_a_eval.py",
    "cascade_v2_policy.py", "fake_desktop.py", "live_mcp_socket.py", "run_reconnect_live.py",
    "run_transfer_a_v2.py", "transfer_a_v2_stats.py", "rescore_from_raw.py", "start_sway_guest.sh",
    "number_words.py", "cascade_v3_policy.py", "bench60_v3.json", "PREREG_TRANSFER_A_V3.md",
    "run_transfer_a_v3.py", "transfer_a_v3_stats.py", "cascade_v4_policy.py", "bench_reachability.py",
    "bench60_v4.json", "PREREG_TRANSFER_A_V4.md", "run_transfer_a_v4.py", "transfer_a_v4_stats.py",
    "cascade_v5_policy.py", "bench60_v5.json", "PREREG_TRANSFER_A_V5.md", "run_transfer_a_v5.py", "transfer_a_v5_stats.py",
    "cascade_v6_policy.py", "bench60_v6.json", "PREREG_TRANSFER_A_V6.md", "run_transfer_a_v6.py", "transfer_a_v6_stats.py",
)


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def gc(*args: str, timeout: int = 120) -> sp.CompletedProcess[str]:
    return sp.run(["gcloud", *args, f"--project={PROJECT}", "--quiet"], timeout=timeout, capture_output=True, text=True)


def gs(*args: str, timeout: int = 120) -> sp.CompletedProcess[str]:
    return sp.run(["gcloud", "storage", *args], timeout=timeout, capture_output=True, text=True)


def my_vms() -> list[str]:
    r = gc("compute", "instances", "list", "--format=value(name,zone,status)")
    if r.returncode != 0:
        raise RuntimeError(f"instances list failed: {r.stderr[-400:]}")
    rows = [ln for ln in r.stdout.splitlines() if ln.strip()]
    if not rows:
        raise RuntimeError("instances list returned 0 rows for the whole project; refusing to trust it")
    return [ln for ln in rows if ln.split()[0].startswith(VM_PREFIXES)]  # every status: a stopped VM still exists


def active(vms: list[str]) -> list[str]:
    return [v for v in vms if len(v.split()) < 3 or v.split()[2] not in ("TERMINATED", "STOPPED", "SUSPENDED")]


def vm_info(name: str, zone: str) -> dict | None:
    r = gc("compute", "instances", "describe", name, f"--zone={zone}", "--format=json")
    return json.loads(r.stdout) if r.returncode == 0 else None


def delete_vm_confirm(name: str, zone: str) -> float:
    for _ in range(40):
        if vm_info(name, zone) is None:
            t = time.time()
            log(f"[{name}] confirmed ABSENT in {zone}")
            return t
        gc("compute", "instances", "delete", name, f"--zone={zone}", timeout=240)
        time.sleep(5)
    raise RuntimeError(f"[{name}] teardown NOT confirmed")


def lane_vms(vms: list[str]) -> list[str]:
    return [v for v in vms if v.split()[0].startswith(LANE_PREFIX)]


def lane_disks() -> list[str]:
    r = gc("compute", "disks", "list", "--format=value(name,zone.basename())")
    if r.returncode != 0:
        raise RuntimeError(f"disks list failed: {r.stderr[-400:]}")
    return [ln for ln in r.stdout.splitlines() if ln.strip() and ln.split()[0].startswith(LANE_PREFIX)]


def delete_lane_disk(name: str, zone: str) -> None:
    assert name.startswith(LANE_PREFIX), name
    for _ in range(12):
        if not any(d.split()[0] == name for d in lane_disks()):
            return
        gc("compute", "disks", "delete", name, f"--zone={zone}", timeout=240)
        time.sleep(5)
    raise RuntimeError(f"[{name}] disk teardown NOT confirmed")


def preflight() -> dict[str, Any]:
    vms = my_vms()
    if lane_vms(vms):
        raise RuntimeError(f"refusing to launch: existing {LANE_PREFIX}* VMs: {lane_vms(vms)}")
    if lane_disks():
        raise RuntimeError(f"refusing to launch: existing {LANE_PREFIX}* disks: {lane_disks()}")
    if len(active(vms)) + 1 > MAX_ACTIVE_VMS_TOTAL:
        raise RuntimeError(f"refusing to launch: {len(active(vms))} active cua-/hobbylm- VMs, +1 would exceed {MAX_ACTIVE_VMS_TOTAL}: {vms}")
    gw = sp.run(["curl", "-sS", "--max-time", "8", "-o", "/dev/null", "-w", "%{http_code}", "http://127.0.0.1:8749/t0/v1/models"],
                capture_output=True, text=True)
    if gw.stdout.strip() != "200":
        raise RuntimeError(f"Studio gateway not healthy: {gw.stdout!r} {gw.stderr[-200:]}")
    free_gib = shutil.disk_usage("/").free / 2**30
    if free_gib < 15:
        raise RuntimeError(f"Studio disk free {free_gib:.1f} GiB < 15 GiB")
    return {"existing_vms": vms, "existing_vm_count": len(vms), "existing_active_vm_count": len(active(vms)), "gateway_http": 200, "studio_disk_free_gib": round(free_gib, 1), "t": time.time()}


def build_bundle(tar_path: Path) -> str:
    with tarfile.open(tar_path, "w:gz") as tar:
        tar.add(EVAL_DIR / "harness.py", arcname="harness.py")
        for fn in BUNDLE_FILES:
            tar.add(HERE / fn, arcname=f"live_router_pilot/{fn}")
        tar.add(PATCH, arcname="bailingmoe2_decoupled_head_dim.patch")
    return hashlib.sha256(tar_path.read_bytes()).hexdigest()


def make_startup_script(gcs_root: str, sha: str) -> str:
    return f"""#!/bin/bash
set -euo pipefail
sudo shutdown -h +{FUSE_MIN}
mkdir -p /data/pilot /data/pilot_out /data/models
cd /data/pilot
exec > /data/pilot_out/setup.log 2>&1
sync_log() {{ timeout 60 gcloud storage cp /data/pilot_out/setup.log {shlex.quote(gcs_root + '/setup.log')} --quiet || true; }}
on_exit() {{
  rc=$?
  kill "$pulse" 2>/dev/null || true
  sync_log
  if [[ "$rc" -ne 0 ]]; then
    printf 'FAILED rc=%d\\n' "$rc" > /data/pilot_out/FAILED
    timeout 30 gcloud storage cp /data/pilot_out/FAILED {shlex.quote(gcs_root + '/FAILED')} --quiet || true
  fi
}}
(while :; do sync_log; sleep 20; done) & pulse=$!
trap on_exit EXIT
echo "[setup] poweroff fuse armed: +{FUSE_MIN} min"
gcloud storage cp {shlex.quote(gcs_root + '/bundle.tar.gz')} . --quiet
printf '%s  bundle.tar.gz\\n' {shlex.quote(sha)} | sha256sum -c -
tar xzf bundle.tar.gz
chmod +x live_router_pilot/start_sway_guest.sh
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends \\
  sway grim mate-calc mousepad thunar orage parole xfce4-notes \\
  python3-gi python3-pyatspi gir1.2-atspi-2.0 at-spi2-core libatk-adaptor \\
  pulseaudio-utils pipewire pipewire-pulse wireplumber dbus-user-session \\
  fonts-dejavu-core gsettings-desktop-schemas libglib2.0-bin dconf-gsettings-backend dconf-cli \\
  cmake build-essential git ca-certificates curl
id -u cua >/dev/null 2>&1 || useradd -m -s /bin/bash cua
cp live_router_pilot/start_sway_guest.sh /usr/local/bin/start_sway_guest.sh
chmod 755 /usr/local/bin/start_sway_guest.sh
sudo -u cua -H bash -lc 'nohup /usr/local/bin/start_sway_guest.sh >/tmp/hobbylm-guest-launch.log 2>&1 &'
for i in $(seq 1 90); do [[ -f /tmp/hobbylm-sway-ready ]] && break; sleep 1; done
[[ -f /tmp/hobbylm-sway-ready ]] || {{ echo "SWAY FAILED TO BOOT"; cat /tmp/hobbylm-sway.log /tmp/hobbylm-guest-launch.log 2>/dev/null || true; exit 1; }}
python3 - <<'PY'
import sys
sys.path.insert(0, '/data/pilot/live_router_pilot'); sys.path.insert(0, '/data/pilot')
import run_sway_pilot as RSP
be = RSP.LocalSwayBackend()
be.reset({{"initial": {{"dark": False}}}})
be.execute_action("OPEN Calculator")
be.execute_action("TYPE 2+2=", current_snap=be.snapshot())
assert "4" in [x.strip() for x in be.snapshot()["calculator_text"]]
be.execute_action("DARK_MODE ON"); assert be.snapshot()["dark"] is True
be.execute_action("KEY VOLUME_DOWN"); assert be.snapshot()["volume"] == 45
be.reset({{"initial": {{"dark": False}}}})
print("[smoke] REAL SWAY VERIFIED OK", flush=True)
PY
gcloud storage cp {shlex.quote(TUNED_Q8_GCS)} /data/models/tuned_Q8_0.gguf --quiet
git clone -q https://github.com/ggml-org/llama.cpp.git /data/llama.cpp
cd /data/llama.cpp
git checkout -q 63bef2728d5714a5c2fe1524ad39d81b693890f3
git apply /data/pilot/bailingmoe2_decoupled_head_dim.patch
cmake -B build -DCMAKE_BUILD_TYPE=Release -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF \\
  -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DGGML_CURL=OFF >/dev/null
cmake --build build --target llama-server -j4 >/dev/null
cd /data/pilot
echo READY > /data/pilot_out/READY
gcloud storage cp /data/pilot_out/READY {shlex.quote(gcs_root + '/READY')} --quiet
echo "[setup] READY"
"""


class Tunnel:
    def __init__(self, ssh_base: list[str], host: str, logf: Path):
        self.ssh_base, self.host, self.logf = ssh_base, host, logf
        self.proc: sp.Popen | None = None
        self.restarts = 0

    def ensure(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            return
        if self.proc is not None:
            self.restarts += 1
            log(f"tunnel exited rc={self.proc.returncode}; restarting (#{self.restarts})")
        self.proc = sp.Popen([*self.ssh_base, "-N", "-R", "18749:127.0.0.1:8749", self.host],
                             stdout=sp.DEVNULL, stderr=open(self.logf, "ab"))

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except sp.TimeoutExpired:
                self.proc.kill()


def run_vm(tag: str, attempt: int, bundle: Path, sha: str, out_local: Path, gcs_out: str, resume: bool,
           sink: list[dict[str, Any]]) -> dict[str, Any]:
    name = f"{LANE_PREFIX}cf10b-{tag}"
    gcs_root = f"{GCS_BASE}/{tag}/vm{attempt}"
    vdir = out_local / f"vm{attempt}"
    vdir.mkdir(parents=True, exist_ok=True)
    gs("cp", str(bundle), f"{gcs_root}/bundle.tar.gz").check_returncode()
    startup = vdir / "startup.sh"
    startup.write_text(make_startup_script(gcs_root, sha))
    sp.run(["bash", "-n", str(startup)], check=True)
    key_dir = Path(tempfile.mkdtemp(prefix="ta6key_"))
    priv = key_dir / "id_ed25519"
    sp.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(priv), "-C", "pilot"], check=True, capture_output=True)
    ssh_meta = vdir / "ssh_keys.txt"
    ssh_meta.write_text(f"pilot:{(key_dir / 'id_ed25519.pub').read_text().strip()}\n")
    rec: dict[str, Any] = {"name": name, "attempt": attempt, "resume": resume, "zone": None, "create_t": None,
                           "delete_confirmed_t": None, "outcome": None, "tunnel_restarts": 0,
                           "machine_type": None}
    sink.append(rec)  # recorded even if this VM fails, so its cost is never dropped from the receipt
    tunnel: Tunnel | None = None
    try:
        for mt, z in [(m, z) for m in MACHINE_TYPES for z in ZONES]:
            log(f"[{name}] create Spot {mt} in {z}")
            t_req = time.time()
            r = gc("compute", "instances", "create", name, f"--zone={z}", f"--machine-type={mt}",
                   "--provisioning-model=SPOT", "--instance-termination-action=DELETE", f"--max-run-duration={MAX_RUN_S}s",
                   "--image-family=ubuntu-2404-lts-amd64", "--image-project=ubuntu-os-cloud",
                   "--boot-disk-size=50GB", "--boot-disk-type=pd-ssd", "--scopes=cloud-platform",
                   "--labels=project=hobbylm-transfer-a-v6,owner=neon,lane=cf-10b", "--metadata=enable-oslogin=FALSE",
                   f"--metadata-from-file=startup-script={startup},ssh-keys={ssh_meta}", timeout=240)
            if r.returncode == 0:
                rec["zone"], rec["create_t"], rec["machine_type"] = z, t_req, mt
                break
            if vm_info(name, z) is not None:  # create errored but the VM exists: own it so finally deletes it
                rec["zone"], rec["create_t"], rec["machine_type"] = z, t_req, mt
                break
            log(f"[{name}] {z} create failed: {r.stderr.strip()[-300:]}")
        if not rec["zone"]:
            raise RuntimeError(f"no zone could provision Spot {MACHINE_TYPES}")
        info = vm_info(name, rec["zone"]) or {}
        rec["scheduling"] = info.get("scheduling")
        ip = info["networkInterfaces"][0]["accessConfigs"][0]["natIP"]
        ssh_base = ["ssh", "-F", "/dev/null", "-i", str(priv), "-o", "IdentitiesOnly=yes", "-o", "ControlMaster=no", "-o", "ControlPath=none", "-o", "BatchMode=yes",
                    "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "ConnectTimeout=15",
                    "-o", "ServerAliveInterval=20", "-o", "ServerAliveCountMax=3", "-o", "ExitOnForwardFailure=yes"]
        host = f"pilot@{ip}"
        for i in range(1, 41):
            try:
                chk = sp.run([*ssh_base, "-R", "18749:127.0.0.1:8749", host,
                              "curl -sS --max-time 5 -o /dev/null -w 'HTTP_%{http_code}' http://127.0.0.1:18749/t0/v1/models"],
                             capture_output=True, text=True, timeout=40)
            except sp.TimeoutExpired:
                log(f"[{name}] tunnel precheck {i}: ssh timeout")
                continue
            if chk.returncode == 0 and "HTTP_200" in chk.stdout:
                log(f"[{name}] reverse tunnel verified (attempt {i}, {rec['zone']})")
                break
            log(f"[{name}] tunnel precheck {i}: rc={chk.returncode} out={chk.stdout.strip()[-120:]!r} err={chk.stderr.strip()[-240:]!r}")
            time.sleep(8)
        else:
            raise RuntimeError("SSH tunnel precheck failed")
        t0 = time.time()
        while True:
            if gs("cat", f"{gcs_root}/READY", timeout=30).returncode == 0:
                rec["ready_t"] = time.time()
                log(f"[{name}] READY after {rec['ready_t'] - rec['create_t']:.0f}s")
                break
            if gs("cat", f"{gcs_root}/FAILED", timeout=30).returncode == 0:
                lg = gs("cat", f"{gcs_root}/setup.log", timeout=30)
                raise RuntimeError(f"guest setup failed:\n{lg.stdout[-1500:]}")
            st = vm_info(name, rec["zone"])
            if st is None or st.get("status") != "RUNNING":
                raise RuntimeError(f"VM not running during setup: {st.get('status') if st else 'ABSENT'}")
            if time.time() - t0 > 30 * 60:
                raise TimeoutError("READY timeout")
            time.sleep(20)

        if resume:
            # keep the previous VM's logs and clear its PARTIAL marker so it is not mistaken for this VM's
            for fn in ("run.log", "llama_server.log", "PARTIAL"):
                gs("cp", f"{gcs_out}/{fn}", f"{gcs_out}/prev_vm{attempt - 1}_{fn}", timeout=60)
            gs("rm", f"{gcs_out}/PARTIAL", timeout=60)
        tunnel = Tunnel(ssh_base, host, vdir / "tunnel.err")
        tunnel.ensure()
        soft_deadline = rec["create_t"] + min(MAX_RUN_S, FUSE_MIN * 60) - 300
        runner = (
            "python3 -u /data/pilot/live_router_pilot/run_transfer_a_v6.py "
            "--llama-bin /data/llama.cpp/build/bin --tuned-gguf /data/models/tuned_Q8_0.gguf "
            "--frontier-url http://127.0.0.1:18749/t0/v1/chat/completions --min-interval-s 1.85 "
            f"--soft-deadline-epoch {soft_deadline:.0f} --vm-name {name} "
            f"--out /data/pilot_out --gcs-out {shlex.quote(gcs_out)}"
            + (" --resume-json /data/resume.json" if resume else "")
        )
        pre = f"gcloud storage cp {shlex.quote(gcs_out + '/transfer_a_v6.json')} /data/resume.json --quiet; " if resume else ""
        remote = f"sudo bash -c {shlex.quote(pre + 'setsid nohup ' + runner + ' > /data/pilot_out/run.log 2>&1 < /dev/null & echo started')}"
        st = sp.run([*ssh_base, host, remote], capture_output=True, text=True, timeout=120)
        if "started" not in st.stdout:
            raise RuntimeError(f"runner start failed: {st.stdout} {st.stderr[-500:]}")
        rec["runner_start_t"] = time.time()
        log(f"[{name}] runner detached; soft deadline in {soft_deadline - time.time():.0f}s")
        last = None
        while True:
            time.sleep(30)
            tunnel.ensure()
            if gs("cat", f"{gcs_out}/DONE", timeout=30).returncode == 0:
                rec["outcome"] = "DONE"
                break
            if gs("cat", f"{gcs_out}/PARTIAL", timeout=30).returncode == 0:
                rec["outcome"] = "PARTIAL_SOFT_DEADLINE"
                break
            pr = gs("cat", f"{gcs_out}/progress.json", timeout=30)
            if pr.returncode == 0 and pr.stdout != last:
                last = pr.stdout
                log(f"[{name}] progress {pr.stdout.strip()[:200]}")
            info = vm_info(name, rec["zone"])
            if info is None or info.get("status") not in ("RUNNING", "PROVISIONING", "STAGING"):
                rec["outcome"] = f"VM_ENDED:{info.get('status') if info else 'ABSENT'}"
                break
            # runner process died without DONE/PARTIAL?
            alive = sp.run([*ssh_base, host, "pgrep -f '[r]un_transfer_a_v6.py' >/dev/null && echo alive || echo dead"],
                           capture_output=True, text=True, timeout=40)
            if alive.returncode == 0 and "dead" in alive.stdout:
                time.sleep(10)  # allow final rsync of DONE
                if gs("cat", f"{gcs_out}/DONE", timeout=30).returncode == 0:
                    rec["outcome"] = "DONE"
                else:
                    rec["outcome"] = "RUNNER_DIED"
                    sp.run([*ssh_base, host, f"sudo gcloud storage cp /data/pilot_out/run.log {shlex.quote(gcs_out + '/run_vm' + str(attempt) + '_crash.log')} --quiet"],
                           capture_output=True, text=True, timeout=90)
                break
        return rec
    finally:
        if tunnel:
            rec["tunnel_restarts"] = tunnel.restarts
            tunnel.close()
        if rec["zone"]:
            rec["delete_confirmed_t"] = delete_vm_confirm(name, rec["zone"])
            delete_lane_disk(name, rec["zone"])
            wall = rec["delete_confirmed_t"] - rec["create_t"]
            rec["wall_s"] = round(wall, 1)
            rec["est_usd"] = round(wall / 3600 * (SPOT_4VCPU_USD_HR + PD_SSD_50GB_USD_HR), 4)
        shutil.rmtree(key_dir, ignore_errors=True)
        (vdir / "vm_receipt.json").write_text(json.dumps(rec, indent=1, default=str) + "\n")


def _install_cleanup_trap() -> None:
    def _bail(signum, _frame):
        log(f"signal {signum}: exiting through finally (teardown)")
        raise SystemExit(128 + signum)
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, _bail)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=time.strftime("%m%d%H%M"))
    ap.add_argument("--out-local", default="")
    a = ap.parse_args()
    out_local = Path(a.out_local or (OUT_LOCAL_BASE / a.tag))
    out_local.mkdir(parents=True, exist_ok=True)
    gcs_out = f"{GCS_BASE}/{a.tag}/out"
    _install_cleanup_trap()
    assert (MAX_RUN_S / 3600) * (SPOT_4VCPU_USD_HR + PD_SSD_50GB_USD_HR) <= BUDGET_USD
    receipt: dict[str, Any] = {"tag": a.tag, "gcs_out": gcs_out, "vms": [], "launcher_start_t": time.time()}
    receipt["preflight"] = preflight()
    log(f"preflight ok: {receipt['preflight']}")
    bundle = out_local / "bundle.tar.gz"
    sha = build_bundle(bundle)
    receipt["bundle_sha256"] = sha
    spent = 0.0
    try:
        for attempt in range(1, MAX_VMS + 1):
            if attempt > 1:
                if lane_vms(my_vms()):
                    raise RuntimeError(f"refusing resume: a {LANE_PREFIX}* VM still exists")
                if spent + (MAX_RUN_S / 3600) * (SPOT_4VCPU_USD_HR + PD_SSD_50GB_USD_HR) > BUDGET_USD:
                    raise RuntimeError("refusing resume: would exceed budget")
            rec = run_vm(a.tag, attempt, bundle, sha, out_local, gcs_out, resume=attempt > 1, sink=receipt["vms"])
            spent = sum(v.get("est_usd", 0.0) for v in receipt["vms"])
            log(f"VM {attempt} outcome={rec['outcome']} wall={rec.get('wall_s')}s est_usd=${rec.get('est_usd')}")
            if rec["outcome"] == "DONE" or rec["outcome"] == "RUNNER_DIED":
                break
    finally:
        gs("rsync", "-r", gcs_out, str(out_local / "out"), timeout=600)
        all_vms = my_vms()
        remaining = lane_vms(all_vms)
        receipt["post_teardown_all_cua_hobbylm_vms"] = all_vms
        receipt["post_teardown_lane_vm_list"] = remaining
        receipt["post_teardown_lane_vm_count"] = len(remaining)
        disks = lane_disks()
        receipt["post_teardown_lane_disk_list"] = disks
        receipt["post_teardown_lane_disk_count"] = len(disks)
        receipt["post_teardown_check_t"] = time.time()
        spent = sum(v.get("est_usd", 0.0) for v in receipt["vms"])
        receipt["est_total_usd"] = round(spent, 4)
        (out_local / "launch_receipt.json").write_text(json.dumps(receipt, indent=1, default=str) + "\n")
        log(f"teardown check: {len(remaining)} {LANE_PREFIX}* VMs, {len(disks)} {LANE_PREFIX}* disks (all cua-/hobbylm-: {all_vms}); est total ${spent:.4f}; receipt {out_local / 'launch_receipt.json'}")


if __name__ == "__main__":
    main()
