"""Launch an ephemeral Spot Ubuntu 24.04 CPU VM (`n2-standard-8`, ~$0.11/hr) to run:
  - Phase 0: Fixed logprob/top_logprobs verification + 186-episode frozen tau=0.84 replay on tuned_Q8_0 & stock_Q8_0
  - Phase 1 & 2: Live 4-arm 50-task real-Sway desktop pilot with SSH reverse tunnel (-R 18749:127.0.0.1:8749)
    straight to Studio's live nemotron-3-ultra gateway (ZERO secrets ever touch the VM!).

Always deletes and confirms the Spot VM ABSENT in `finally:`, and deletes the ephemeral SSH keypair.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import subprocess as sp
import sys
import tarfile
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVAL_DIR = HERE.parent
SCRATCH = Path(
    "/Users/kvn/.t3/userdata/providers/antigravity/"
    "ac0a3dfd6dddb20962cecff6ee5fe65e19d3923be20e52c5ab52ff877f7e4c32/"
    "antigravity-acp/brain/22ed626e-dc29-42ac-a66f-977b8b0561b1/scratch"
)
EXP2_SIM = Path(
    "/Users/kvn/.t3/userdata/providers/antigravity/"
    "97f81140feefaccf1e7435718682af520bf6d1a03bfba6ea2eed5c2cabf8be73/"
    "antigravity-acp/brain/cfc4729a-6249-4f5d-a618-b846389abf49/scratch/cua_exp_ledger/exp2/code/sim.py"
)

PROJECT = "kraj-gpu-credits"
GCS_BASE = "gs://kraj-gpu-credits-phase0/hobbylm-embed-140m/cua_live_pilot"
TUNED_Q8_GCS = "gs://kraj-gpu-credits-phase0/hobbylm-embed-140m/cua_v2c/out/hobbylm1b_cua_v2_r16_lr12e5_e2-Q8_0.gguf"
ZONES = ("us-central1-a", "us-west1-b", "us-east1-b", "us-central1-b")
SPOT_N2_STD8_USD_HR = 0.11


def gc(*args: str, timeout: int = 120) -> sp.CompletedProcess[str]:
    return sp.run(["gcloud", *args, f"--project={PROJECT}", "--quiet"], timeout=timeout, capture_output=True, text=True)


def vm_info(name: str, zone: str) -> dict | None:
    r = gc("compute", "instances", "describe", name, f"--zone={zone}", "--format=json")
    if r.returncode != 0:
        return None
    return json.loads(r.stdout)


def delete_vm_confirm(name: str, zone: str) -> None:
    for _ in range(30):
        st = vm_info(name, zone)
        if st is None:
            print(f"[{name}] confirmed ABSENT in {zone}", flush=True)
            return
        gc("compute", "instances", "delete", name, f"--zone={zone}")
        time.sleep(5)
    raise RuntimeError(f"[{name}] teardown not confirmed!")


def build_bundle(tar_path: Path) -> str:
    agent_dir = EVAL_DIR.parents[1]
    with tarfile.open(tar_path, "w:gz") as tar:
        tar.add(EVAL_DIR / "harness.py", arcname="harness.py")
        tar.add(agent_dir / "cua_agent" / "loops" / "hobbylm.py", arcname="work/libs/python/agent/cua_agent/loops/hobbylm.py")
        tar.add(EVAL_DIR / "harness.py", arcname="work/libs/python/agent/examples/hobbylm_eval/harness.py")
        tar.add(EVAL_DIR / "tasks.json", arcname="work/libs/python/agent/examples/hobbylm_eval/tasks.json")
        for fn in ("pilot50_tasks.json", "llama_probs.py", "run_sway_pilot.py", "merge_stock_to_q8.py", "start_sway_guest.sh"):
            tar.add(HERE / fn, arcname=f"live_router_pilot/{fn}")
        tar.add(SCRATCH / "cua_exp3" / "stage" / "to_gguf_1b.py", arcname="to_gguf_1b.py")
        tar.add(SCRATCH / "cua_exp3" / "stage" / "bailingmoe2_decoupled_head_dim.patch", arcname="bailingmoe2_decoupled_head_dim.patch")
        tar.add(EXP2_SIM, arcname="sim_code/sim.py")
        tar.add(SCRATCH / "cua_exp3" / "paraphrase_tasks.json", arcname="paraphrase_tasks.json")
        tar.add(SCRATCH / "cua_v2" / "para_oos62.json", arcname="para_oos62.json")
    return hashlib.sha256(tar_path.read_bytes()).hexdigest()


def make_startup_script(gcs_root: str, sha: str, fuse_min: int, skip_phase0: bool = False) -> str:
    skip_phase0 = "1" if skip_phase0 else "0"
    return f"""#!/bin/bash
set -euo pipefail
mkdir -p /data/pilot /data/pilot_out /data/models
cd /data/pilot
exec > /data/pilot_out/setup.log 2>&1
shutdown -h +{fuse_min}

sync_log() {{
  timeout 60 gcloud storage cp /data/pilot_out/setup.log {shlex.quote(gcs_root + '/setup.log')} --quiet || true
}}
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

echo "[setup] Downloading bundle..."
gcloud storage cp {shlex.quote(gcs_root + '/bundle.tar.gz')} . --quiet
printf '%s  bundle.tar.gz\\n' {shlex.quote(sha)} | sha256sum -c -
tar xzf bundle.tar.gz
chmod +x live_router_pilot/start_sway_guest.sh

echo "[setup] Installing Ubuntu 24.04 headless Sway + apps + PipeWire + AT-SPI + build tools..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends \\
  sway grim mate-calc mousepad thunar orage parole xfce4-notes \\
  python3-gi python3-pyatspi gir1.2-atspi-2.0 at-spi2-core libatk-adaptor \\
  pulseaudio-utils pipewire pipewire-pulse wireplumber dbus-user-session \\
  fonts-dejavu-core gsettings-desktop-schemas libglib2.0-bin dconf-gsettings-backend dconf-cli \\
  cmake build-essential git ca-certificates curl python3-venv python3-pip

echo "[setup] Creating unprivileged guest user cua & booting headless Sway..."
id -u cua >/dev/null 2>&1 || useradd -m -s /bin/bash cua
cp live_router_pilot/start_sway_guest.sh /usr/local/bin/start_sway_guest.sh
chmod 755 /usr/local/bin/start_sway_guest.sh
sudo -u cua -H bash -lc 'nohup /usr/local/bin/start_sway_guest.sh >/tmp/hobbylm-guest-launch.log 2>&1 &'
for i in $(seq 1 90); do
  [[ -f /tmp/hobbylm-sway-ready ]] && break
  sleep 1
done
[[ -f /tmp/hobbylm-sway-ready ]] || {{ echo "SWAY FAILED TO BOOT"; cat /tmp/hobbylm-sway.log /tmp/hobbylm-guest-launch.log 2>/dev/null || true; exit 1; }}
echo "[setup] Headless Sway READY! Running AT-SPI Calculator 2+2=4 smoke test..."
python3 - <<'PY'
import sys
sys.path.insert(0, '/data/pilot/live_router_pilot')
sys.path.insert(0, '/data/pilot')
import run_sway_pilot as RSP
be = RSP.LocalSwayBackend()
fp = be.fingerprint()
print("[smoke] sway:", fp["sway"].get("human_readable"), "outputs:", fp["outputs"], flush=True)
be.reset({{"initial": {{"dark": False}}}})
s0 = be.snapshot()
print("[smoke] caps:", s0["capabilities"], "vol:", s0["volume"], "dark:", s0["dark"], flush=True)
be.execute_action("OPEN Calculator")
s1 = be.snapshot()
be.execute_action("TYPE 2+2=", current_snap=s1)
s2 = be.snapshot()
print("[smoke] calc_text after 2+2=:", s2["calculator_text"], flush=True)
assert "4" in [x.strip() for x in s2["calculator_text"]], f"AT-SPI Calculator smoke failed: {{s2}}"
be.execute_action("DARK_MODE ON")
s3 = be.snapshot()
assert s3["dark"] is True, f"Dark mode failed: {{s3}}"
be.execute_action("KEY VOLUME_DOWN")
s4 = be.snapshot()
assert s4["volume"] == 45, f"Volume failed: {{s4}}"
be.reset({{"initial": {{"dark": False}}}})
print("[smoke] REAL SWAY + AT-SPI CALCULATOR + DARK_MODE + PIPEWIRE ALL VERIFIED OK!", flush=True)
PY

echo "[setup] Pulling tuned Q8_0 GGUF from GCS..."
gcloud storage cp {shlex.quote(TUNED_Q8_GCS)} /data/models/tuned_Q8_0.gguf --quiet

echo "[setup] Building patched llama.cpp@63bef272 (CPU-only Release, -j8)..."
git clone -q https://github.com/ggml-org/llama.cpp.git /data/llama.cpp
cd /data/llama.cpp
git checkout -q 63bef2728d5714a5c2fe1524ad39d81b693890f3
git apply /data/pilot/bailingmoe2_decoupled_head_dim.patch
cmake -B build -DCMAKE_BUILD_TYPE=Release \\
  -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF \\
  -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DGGML_CURL=OFF >/dev/null
cmake --build build --target llama-quantize llama-server -j8 >/dev/null
cd /data/pilot

echo "[setup] Building pinned stock HobbyLM-1B Q8_0 GGUF..."
if gcloud storage cp gs://kraj-gpu-credits-phase0/hobbylm-embed-140m/cua_live_pilot/models/stock_Q8_0.gguf /data/models/stock_Q8_0.gguf --quiet 2>/dev/null; then
  echo "[setup] Pulled cached stock_Q8_0.gguf from GCS."
else
  python3 -m venv /data/conv_venv
  /data/conv_venv/bin/pip install -q --upgrade pip
  /data/conv_venv/bin/pip install -q torch --index-url https://download.pytorch.org/whl/cpu
  /data/conv_venv/bin/pip install -q safetensors huggingface_hub numpy gguf sentencepiece transformers
  /data/conv_venv/bin/python -u live_router_pilot/merge_stock_to_q8.py \\
    --work /data/stock_build \\
    --to-gguf /data/pilot/to_gguf_1b.py \\
    --llama-cpp /data/llama.cpp \\
    --out-gguf /data/models/stock_Q8_0.gguf
  rm -rf /data/stock_build
  gcloud storage cp /data/models/stock_Q8_0.gguf gs://kraj-gpu-credits-phase0/hobbylm-embed-140m/cua_live_pilot/models/stock_Q8_0.gguf --quiet || true
fi

if [[ "{skip_phase0}" != "1" ]]; then
  echo "[setup] Running Phase 0: fixed logprob verification + 186-episode frozen tau=0.84 replay..."
  python3 -u live_router_pilot/run_sway_pilot.py \\
    --llama-bin /data/llama.cpp/build/bin \\
    --tuned-gguf /data/models/tuned_Q8_0.gguf \\
    --stock-gguf /data/models/stock_Q8_0.gguf \\
    --sim-dir /data/pilot/sim_code \\
    --para93 /data/pilot/paraphrase_tasks.json \\
    --oos62 /data/pilot/para_oos62.json \\
    --out /data/pilot_out \\
    --gcs-out {shlex.quote(gcs_root + '/out')} \\
    --skip-phase2
fi

echo "SETUP_AND_PHASE0_READY" > /data/pilot_out/READY
gcloud storage cp /data/pilot_out/READY {shlex.quote(gcs_root + '/READY')} --quiet
echo "[setup] READY FOR PHASE 2 LIVE REVERSE-TUNNEL RUN!"
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="v1")
    ap.add_argument("--fuse-min", type=int, default=120)
    ap.add_argument("--skip-phase0", action="store_true")
    args = ap.parse_args()

    name = f"hobbylm-w6-sway-pilot-{args.tag}"
    gcs_root = f"{GCS_BASE}/{args.tag}"
    out_local = SCRATCH / "sway_live_pilot" / args.tag
    out_local.mkdir(parents=True, exist_ok=True)

    tar_path = out_local / "bundle.tar.gz"
    sha = build_bundle(tar_path)
    print(f"[{name}] Built bundle sha={sha[:12]} ({tar_path.stat().st_size/1024:.1f} KB)", flush=True)
    gc("storage", "cp", str(tar_path), f"{gcs_root}/bundle.tar.gz").check_returncode()
    gc("storage", "rm", f"{gcs_root}/READY", f"{gcs_root}/FAILED", f"{gcs_root}/out/DONE")

    startup_p = out_local / "startup.sh"
    startup_p.write_text(make_startup_script(gcs_root, sha, args.fuse_min, skip_phase0=args.skip_phase0))
    sp.run(["bash", "-n", str(startup_p)], check=True)

    # Ephemeral Ed25519 key in temp dir (zero ~/.ssh access, zero Keychain prompt!)
    key_dir = Path(tempfile.mkdtemp(prefix="sway_pilot_key_"))
    priv_key = key_dir / "id_ed25519"
    pub_key = key_dir / "id_ed25519.pub"
    sp.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(priv_key), "-C", "pilot"], check=True, capture_output=True)
    os.chmod(priv_key, 0o600)
    ssh_meta = out_local / "ssh_keys.txt"
    ssh_meta.write_text(f"pilot:{pub_key.read_text().strip()}\n")

    chosen_zone = None
    ext_ip = None
    t0 = time.monotonic()
    try:
        for z in ZONES:
            print(f"[{name}] Creating Spot n2-standard-8 (Ubuntu 24.04) in {z} (~${SPOT_N2_STD8_USD_HR:.2f}/hr)...", flush=True)
            r = gc(
                "compute", "instances", "create", name,
                f"--zone={z}",
                "--machine-type=n2-standard-8",
                "--provisioning-model=SPOT",
                "--instance-termination-action=DELETE",
                "--image-family=ubuntu-2404-lts-amd64",
                "--image-project=ubuntu-os-cloud",
                "--boot-disk-size=50GB",
                "--boot-disk-type=pd-ssd",
                "--scopes=cloud-platform",
                "--labels=project=hobbylm-sway-pilot,owner=neon",
                "--metadata=enable-oslogin=FALSE",
                f"--metadata-from-file=startup-script={startup_p},ssh-keys={ssh_meta}",
                timeout=180,
            )
            if r.returncode == 0:
                chosen_zone = z
                break
            print(f"[{name}] {z} create failed: {r.stderr[-400:]}", flush=True)
        if not chosen_zone:
            raise RuntimeError("Could not provision Spot n2-standard-8 in any zone")

        info = vm_info(name, chosen_zone)
        ext_ip = info["networkInterfaces"][0]["accessConfigs"][0]["natIP"]
        print(f"[{name}] LIVE in {chosen_zone} ip={ext_ip}! Pre-verifying SSH reverse tunnel...", flush=True)

        ssh_base = [
            "ssh",
            "-i", str(priv_key),
            "-o", "IdentitiesOnly=yes",
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "ConnectTimeout=15",
            "-o", "ServerAliveInterval=25",
            "-o", "ServerAliveCountMax=4",
            "-o", "ExitOnForwardFailure=yes",
        ]
        # Fail-fast SSH + reverse-tunnel verification at t=20s BEFORE waiting for build!
        tunnel_ok = False
        last_ssh_err = ""
        for attempt in range(1, 13):
            chk = sp.run(
                [*ssh_base, "-R", "18749:127.0.0.1:8749", f"pilot@{ext_ip}",
                 "curl -sS --max-time 5 -o /dev/null -w 'HTTP_%{http_code}' http://127.0.0.1:18749/t0/v1/models"],
                capture_output=True, text=True, timeout=30,
            )
            if chk.returncode == 0 and "HTTP_200" in chk.stdout:
                print(f"[{name}] SSH reverse tunnel VERIFIED ({chk.stdout.strip()}) on attempt {attempt}!", flush=True)
                tunnel_ok = True
                break
            last_ssh_err = f"rc={chk.returncode} out={chk.stdout.strip()!r} err={chk.stderr.strip()[-300:]!r}"
            print(f"[{name}] SSH tunnel attempt {attempt}/12: {last_ssh_err}", flush=True)
            time.sleep(8)
        if not tunnel_ok:
            raise RuntimeError(f"SSH reverse tunnel precheck failed: {last_ssh_err}")

        # Wait for SETUP_AND_PHASE0_READY
        last_len = 0
        while time.monotonic() - t0 < 45 * 60:
            rdy = gc("storage", "cat", f"{gcs_root}/READY", timeout=30)
            if rdy.returncode == 0 and "READY" in rdy.stdout:
                print(f"[{name}] SETUP + SWAY AT-SPI SMOKE READY at t={time.monotonic()-t0:.1f}s!", flush=True)
                break
            fld = gc("storage", "cat", f"{gcs_root}/FAILED", timeout=30)
            if fld.returncode == 0 and "FAILED" in fld.stdout:
                lg_err = gc("storage", "cat", f"{gcs_root}/setup.log", timeout=30)
                raise RuntimeError(f"Guest setup failed ({fld.stdout.strip()}):\n{lg_err.stdout[-1500:]}")
            lg = gc("storage", "cat", f"{gcs_root}/setup.log", timeout=30)
            if lg.returncode == 0 and len(lg.stdout) > last_len:
                for ln in lg.stdout[last_len:].strip().splitlines()[-6:]:
                    print(f"  [{name}] {ln}", flush=True)
                last_len = len(lg.stdout)
            st = vm_info(name, chosen_zone)
            if st is None or st.get("status") != "RUNNING":
                raise RuntimeError(f"VM stopped during setup: {st.get('status') if st else 'ABSENT'}")
            time.sleep(20)
        else:
            raise TimeoutError("Timed out waiting for READY")

        # Run Phase 2 directly through the SAME SSH reverse-tunnel session (zero background tunnel race!)
        remote_cmd = (
            "sudo python3 -u /data/pilot/live_router_pilot/run_sway_pilot.py "
            "--llama-bin /data/llama.cpp/build/bin "
            "--tuned-gguf /data/models/tuned_Q8_0.gguf "
            "--stock-gguf /data/models/stock_Q8_0.gguf "
            "--tasks /data/pilot/live_router_pilot/pilot50_tasks.json "
            "--frontier-url http://127.0.0.1:18749/t0/v1/chat/completions "
            "--out /data/pilot_out "
            f"--gcs-out {shlex.quote(gcs_root + '/out')} "
            "--skip-phase0"
        )
        print(f"[{name}] Running Phase 2 (all 4 arms x 50 real-Sway tasks over live -R 18749 tunnel)...", flush=True)
        p2 = sp.run([*ssh_base, "-R", "18749:127.0.0.1:8749", f"pilot@{ext_ip}", remote_cmd], timeout=100 * 60)
        print(f"[{name}] Phase 2 exited rc={p2.returncode}", flush=True)

        gc("storage", "rsync", "-r", f"{gcs_root}/out", str(out_local))
        wall_s = round(time.monotonic() - t0, 1)
        est_usd = round((wall_s / 3600.0) * SPOT_N2_STD8_USD_HR, 4)
        receipt = {
            "name": name,
            "zone": chosen_zone,
            "machine_type": "n2-standard-8 (Spot)",
            "wall_s": wall_s,
            "est_vm_usd": est_usd,
            "phase2_rc": p2.returncode,
            "gcs_root": gcs_root,
            "out_local": str(out_local),
        }
        (out_local / "vm_receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(f"[{name}] COMPLETE wall={wall_s}s est_vm_usd=${est_usd:.4f} -> {out_local}", flush=True)
        sys.exit(0 if p2.returncode == 0 else 1)
    finally:
        if chosen_zone is not None:
            delete_vm_confirm(name, chosen_zone)
        for p in (priv_key, pub_key):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
        try:
            key_dir.rmdir()
        except Exception:
            pass


if __name__ == "__main__":
    main()
