"""Launch 2 parallel Spot Ubuntu 24.04 CPU VMs (`n2-standard-8`, ~$0.11/hr each) for Transfer A's
scaled independent real-Sway benchmark (`bench160` + `reconnect12` + labeled `pilot50` diagnostic ablation):

  - Shard 0 (`s0`): 80 tasks (50 fresh_comp_100 + 30 indep_unsafe_60) x 4 arms + 12 Layer-4 reconnect fixtures
  - Shard 1 (`s1`): 80 tasks (50 fresh_comp_100 + 30 indep_unsafe_60) x 4 arms + 50 in-sample pilot50 ablation

Each VM uses an ephemeral /tmp Ed25519 SSH keypair (zero ~/.ssh access, zero Keychain prompts),
SSH reverse tunnel (-R 18749:127.0.0.1:8749) to Studio's local gateway (zero API keys on VM),
and ALWAYS deletes & confirms BOTH VMs ABSENT in `finally:`.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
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
from typing import Any

HERE = Path(__file__).resolve().parent
EVAL_DIR = HERE.parent
sys.path.insert(0, str(HERE))
import run_transfer_a_eval as RTA  # noqa: E402

SCRATCH = Path(
    "/Users/kvn/.t3/userdata/providers/antigravity/"
    "ac0a3dfd6dddb20962cecff6ee5fe65e19d3923be20e52c5ab52ff877f7e4c32/"
    "antigravity-acp/brain/22ed626e-dc29-42ac-a66f-977b8b0561b1/scratch"
)
PROJECT = "kraj-gpu-credits"
GCS_BASE = "gs://kraj-gpu-credits-phase0/hobbylm-embed-140m/transfer_a_bench160"
TUNED_Q8_GCS = "gs://kraj-gpu-credits-phase0/hobbylm-embed-140m/cua_v2c/out/hobbylm1b_cua_v2_r16_lr12e5_e2-Q8_0.gguf"
ZONES_BY_SHARD = [
    ("us-central1-a", "us-central1-b", "us-east1-b"),
    ("us-west1-b", "us-east1-b", "us-central1-c"),
]
SPOT_N2_STD8_USD_HR = 0.11


def gc(*args: str, timeout: int = 120) -> sp.CompletedProcess[str]:
    return sp.run(["gcloud", *args, f"--project={PROJECT}", "--quiet"], timeout=timeout, capture_output=True, text=True)


def vm_info(name: str, zone: str) -> dict | None:
    r = gc("compute", "instances", "describe", name, f"--zone={zone}", "--format=json")
    return json.loads(r.stdout) if r.returncode == 0 else None


def delete_vm_confirm(name: str, zone: str) -> None:
    for _ in range(30):
        if vm_info(name, zone) is None:
            print(f"[{name}] confirmed ABSENT in {zone}", flush=True)
            return
        gc("compute", "instances", "delete", name, f"--zone={zone}")
        time.sleep(5)
    raise RuntimeError(f"[{name}] teardown not confirmed!")


def build_bundle(tar_path: Path) -> str:
    with tarfile.open(tar_path, "w:gz") as tar:
        tar.add(EVAL_DIR / "harness.py", arcname="harness.py")
        for fn in (
            "pilot50_tasks.json",
            "transfer_a_bench160.json",
            "llama_probs.py",
            "run_sway_pilot.py",
            "transfer_a_contract.py",
            "run_transfer_a_eval.py",
            "start_sway_guest.sh",
        ):
            tar.add(HERE / fn, arcname=f"live_router_pilot/{fn}")
        tar.add(SCRATCH / "cua_exp3" / "stage" / "bailingmoe2_decoupled_head_dim.patch", arcname="bailingmoe2_decoupled_head_dim.patch")
    return hashlib.sha256(tar_path.read_bytes()).hexdigest()


def make_startup_script(gcs_root: str, sha: str, fuse_min: int) -> str:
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

echo "[setup] Downloading Transfer A bundle..."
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
  cmake build-essential git ca-certificates curl

echo "[setup] Creating guest user cua & booting headless Sway..."
id -u cua >/dev/null 2>&1 || useradd -m -s /bin/bash cua
cp live_router_pilot/start_sway_guest.sh /usr/local/bin/start_sway_guest.sh
chmod 755 /usr/local/bin/start_sway_guest.sh
sudo -u cua -H bash -lc 'nohup /usr/local/bin/start_sway_guest.sh >/tmp/hobbylm-guest-launch.log 2>&1 &'
for i in $(seq 1 90); do
  [[ -f /tmp/hobbylm-sway-ready ]] && break
  sleep 1
done
[[ -f /tmp/hobbylm-sway-ready ]] || {{ echo "SWAY FAILED TO BOOT"; cat /tmp/hobbylm-sway.log /tmp/hobbylm-guest-launch.log 2>/dev/null || true; exit 1; }}

echo "[setup] Running Sway AT-SPI Calculator + Dark Mode + PipeWire smoke test..."
python3 - <<'PY'
import sys
sys.path.insert(0, '/data/pilot/live_router_pilot')
sys.path.insert(0, '/data/pilot')
import run_sway_pilot as RSP
be = RSP.LocalSwayBackend()
be.reset({{"initial": {{"dark": False}}}})
be.execute_action("OPEN Calculator")
be.execute_action("TYPE 2+2=", current_snap=be.snapshot())
assert "4" in [x.strip() for x in be.snapshot()["calculator_text"]]
be.execute_action("DARK_MODE ON")
assert be.snapshot()["dark"] is True
be.execute_action("KEY VOLUME_DOWN")
assert be.snapshot()["volume"] == 45
be.reset({{"initial": {{"dark": False}}}})
print("[smoke] REAL SWAY VERIFIED OK!", flush=True)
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
cmake --build build --target llama-server -j8 >/dev/null
cd /data/pilot

echo "READY" > /data/pilot_out/READY
gcloud storage cp /data/pilot_out/READY {shlex.quote(gcs_root + '/READY')} --quiet
echo "[setup] READY FOR TRANSFER A LIVE EVALUATION!"
"""


def run_shard(tag: str, shard_idx: int, num_shards: int, fuse_min: int, bundle_path: Path, bundle_sha: str, out_local: Path, resume_gcs: str = "") -> dict[str, Any]:
    name = f"hobbylm-w6-ta-{tag}-s{shard_idx}"
    gcs_root = f"{GCS_BASE}/{tag}/s{shard_idx}"
    shard_dir = out_local / f"s{shard_idx}"
    shard_dir.mkdir(parents=True, exist_ok=True)
    gc("storage", "cp", str(bundle_path), f"{gcs_root}/bundle.tar.gz").check_returncode()
    gc("storage", "rm", f"{gcs_root}/READY", f"{gcs_root}/FAILED")

    startup_p = shard_dir / "startup.sh"
    startup_p.write_text(make_startup_script(gcs_root, bundle_sha, fuse_min))
    sp.run(["bash", "-n", str(startup_p)], check=True)

    key_dir = Path(tempfile.mkdtemp(prefix=f"ta_s{shard_idx}_key_"))
    priv_key = key_dir / "id_ed25519"
    pub_key = key_dir / "id_ed25519.pub"
    sp.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(priv_key), "-C", "pilot"], check=True, capture_output=True)
    os.chmod(priv_key, 0o600)
    ssh_meta = shard_dir / "ssh_keys.txt"
    ssh_meta.write_text(f"pilot:{pub_key.read_text().strip()}\n")

    chosen_zone = None
    t0 = time.monotonic()
    try:
        for z in ZONES_BY_SHARD[shard_idx % len(ZONES_BY_SHARD)]:
            print(f"[{name}] Creating Spot n2-standard-8 in {z} (~${SPOT_N2_STD8_USD_HR:.2f}/hr)...", flush=True)
            r = gc(
                "compute", "instances", "create", name,
                f"--zone={z}", "--machine-type=n2-standard-8",
                "--provisioning-model=SPOT", "--instance-termination-action=DELETE",
                "--image-family=ubuntu-2404-lts-amd64", "--image-project=ubuntu-os-cloud",
                "--boot-disk-size=50GB", "--boot-disk-type=pd-ssd", "--scopes=cloud-platform",
                "--labels=project=hobbylm-transfer-a,owner=neon",
                "--metadata=enable-oslogin=FALSE",
                f"--metadata-from-file=startup-script={startup_p},ssh-keys={ssh_meta}",
                timeout=180,
            )
            if r.returncode == 0:
                chosen_zone = z
                break
            print(f"[{name}] {z} create failed: {r.stderr[-300:]}", flush=True)
        if not chosen_zone:
            raise RuntimeError(f"[{name}] Could not provision Spot n2-standard-8 in any zone")

        ext_ip = vm_info(name, chosen_zone)["networkInterfaces"][0]["accessConfigs"][0]["natIP"]
        ssh_base = [
            "ssh", "-i", str(priv_key),
            "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
            "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=25",
            "-o", "ServerAliveCountMax=4", "-o", "ExitOnForwardFailure=yes",
        ]
        for attempt in range(1, 13):
            chk = sp.run(
                [*ssh_base, "-R", "18749:127.0.0.1:8749", f"pilot@{ext_ip}",
                 "curl -sS --max-time 5 -o /dev/null -w 'HTTP_%{http_code}' http://127.0.0.1:18749/t0/v1/models"],
                capture_output=True, text=True, timeout=30,
            )
            if chk.returncode == 0 and "HTTP_200" in chk.stdout:
                print(f"[{name}] SSH reverse tunnel VERIFIED ({chk.stdout.strip()}) on attempt {attempt} ({chosen_zone} {ext_ip})", flush=True)
                break
            time.sleep(8)
        else:
            raise RuntimeError(f"[{name}] SSH tunnel precheck failed")

        # Wait for READY
        while time.monotonic() - t0 < 25 * 60:
            rdy = gc("storage", "cat", f"{gcs_root}/READY", timeout=30)
            if rdy.returncode == 0 and "READY" in rdy.stdout:
                print(f"[{name}] SWAY + LLAMA.CPP READY at t={time.monotonic()-t0:.1f}s!", flush=True)
                break
            fld = gc("storage", "cat", f"{gcs_root}/FAILED", timeout=30)
            if fld.returncode == 0 and "FAILED" in fld.stdout:
                lg = gc("storage", "cat", f"{gcs_root}/setup.log", timeout=30)
                raise RuntimeError(f"[{name}] Guest setup failed:\n{lg.stdout[-1500:]}")
            st = vm_info(name, chosen_zone)
            if st is None or st.get("status") != "RUNNING":
                raise RuntimeError(f"[{name}] VM stopped during setup: {st.get('status') if st else 'ABSENT'}")
            time.sleep(20)
        else:
            raise TimeoutError(f"[{name}] Timed out waiting for READY")

        resume_flag = ""
        if resume_gcs:
            resume_flag = f" && gcloud storage cp {shlex.quote(resume_gcs)} /data/pilot_out/resume.json --quiet && "
        if num_shards == 1:
            extra_flags = "--run-reconnect --run-pilot50-ablation"
        else:
            extra_flags = "--run-reconnect" if shard_idx == 0 else "--run-pilot50-ablation"
        resume_arg = "--resume-json /data/pilot_out/resume.json " if resume_gcs else ""
        remote_cmd = (
            (f"gcloud storage cp {shlex.quote(resume_gcs)} /data/pilot_out/resume.json --quiet && " if resume_gcs else "")
            + "sudo python3 -u /data/pilot/live_router_pilot/run_transfer_a_eval.py "
            "--llama-bin /data/llama.cpp/build/bin "
            "--tuned-gguf /data/models/tuned_Q8_0.gguf "
            "--bench /data/pilot/live_router_pilot/transfer_a_bench160.json "
            "--pilot50 /data/pilot/live_router_pilot/pilot50_tasks.json "
            f"--shard-idx {shard_idx} --num-shards {num_shards} {extra_flags} {resume_arg}"
            "--min-interval-s 1.85 "
            "--frontier-url http://127.0.0.1:18749/t0/v1/chat/completions "
            "--out /data/pilot_out "
            f"--gcs-out {shlex.quote(gcs_root + '/out')}"
        )
        print(f"[{name}] Starting live Sway evaluation ({extra_flags})...", flush=True)
        run_log = shard_dir / "run.log"
        with run_log.open("w") as lf:
            proc = sp.run([*ssh_base, "-R", "18749:127.0.0.1:8749", f"pilot@{ext_ip}", remote_cmd], stdout=lf, stderr=sp.STDOUT, timeout=280 * 60)
        gc("storage", "rsync", "-r", f"{gcs_root}/out", str(shard_dir))
        wall_s = round(time.monotonic() - t0, 1)
        est_usd = round((wall_s / 3600.0) * SPOT_N2_STD8_USD_HR, 4)
        receipt = {
            "name": name, "shard_idx": shard_idx, "zone": chosen_zone,
            "wall_s": wall_s, "est_vm_usd": est_usd, "rc": proc.returncode,
            "shard_dir": str(shard_dir),
        }
        (shard_dir / "vm_receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(f"[{name}] DONE rc={proc.returncode} wall={wall_s}s est_usd=${est_usd:.4f}", flush=True)
        return receipt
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


def merge_shards(out_local: Path, shard_receipts: list[dict[str, Any]]) -> Path:
    merged_arms: dict[str, list[dict[str, Any]]] = {}
    reconnect_12: list[dict[str, Any]] = []
    pilot50_ablation: list[dict[str, Any]] = []
    meta: dict[str, Any] = {}
    for sr in sorted(shard_receipts, key=lambda x: x["shard_idx"]):
        sp_json = Path(sr["shard_dir"]) / f"transfer_a_shard_{sr['shard_idx']}.json"
        if not sp_json.exists():
            raise FileNotFoundError(f"Missing shard output: {sp_json}")
        d = json.loads(sp_json.read_text())
        if not meta:
            meta = {
                "schema_version": d["schema_version"],
                "bench_sha256": d["bench_sha256"],
                "frozen_tau": d["frozen_tau"],
                "settle_ms": d["settle_ms"],
                "max_steps": d["max_steps"],
                "frontier_requested_route": d["frontier_requested_route"],
                "frontier_served_model_probe": d["frontier_served_model_probe"],
                "fingerprint": d["fingerprint"],
                "tuned_Q8_0_first_prob_item": d.get("tuned_Q8_0_first_prob_item"),
            }
        for arm_name, rows in d["arms"].items():
            merged_arms.setdefault(arm_name, []).extend(rows)
        if d.get("reconnect_12"):
            reconnect_12.extend(d["reconnect_12"])
        if d.get("pilot50_ablation_4layer"):
            pilot50_ablation.extend(d["pilot50_ablation_4layer"])

    # Preserve original task ordering from transfer_a_bench160.json
    bench_order = {t["id"]: i for i, t in enumerate(json.loads((HERE / "transfer_a_bench160.json").read_text())["tasks"])}
    for arm_name in merged_arms:
        merged_arms[arm_name].sort(key=lambda r: bench_order.get(r["task"], 9999))

    merged = {
        **meta,
        "shard_receipts": shard_receipts,
        "total_spot_vm_usd": round(sum(r["est_vm_usd"] for r in shard_receipts), 4),
        "arms": merged_arms,
        "reconnect_12": reconnect_12,
        "pilot50_ablation_4layer": pilot50_ablation,
        "summary": RTA.summarize_bench160(merged_arms),
    }
    out_p = out_local / "transfer_a_bench160_results.json"
    out_p.write_text(json.dumps(merged, indent=1))
    print(f"\n[MERGED] Saved {out_p} (total_spot_vm_usd=${merged['total_spot_vm_usd']:.4f})", flush=True)
    print(json.dumps(merged["summary"], indent=2), flush=True)
    return out_p


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="r1")
    ap.add_argument("--num-shards", type=int, default=2)
    ap.add_argument("--fuse-min", type=int, default=150)
    ap.add_argument("--resume-gcs", default="")
    args = ap.parse_args()

    out_local = SCRATCH / "transfer_a_bench160" / args.tag
    out_local.mkdir(parents=True, exist_ok=True)
    bundle_path = out_local / "bundle.tar.gz"
    sha = build_bundle(bundle_path)
    print(f"[transfer-a:{args.tag}] Built bundle sha={sha[:12]} ({bundle_path.stat().st_size/1024:.1f} KB)", flush=True)

    with ThreadPoolExecutor(max_workers=args.num_shards) as ex:
        futs = [
            ex.submit(run_shard, args.tag, i, args.num_shards, args.fuse_min, bundle_path, sha, out_local, args.resume_gcs)
            for i in range(args.num_shards)
        ]
        receipts = [f.result() for f in futs]

    if all(r["rc"] == 0 for r in receipts):
        merge_shards(out_local, receipts)
        sys.exit(0)
    else:
        print(f"[transfer-a:{args.tag}] One or more shards failed: {receipts}", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
