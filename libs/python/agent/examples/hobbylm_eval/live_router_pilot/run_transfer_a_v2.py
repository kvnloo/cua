"""Transfer A v2 live runner (runs inside the Spot Sway VM). PREREG_TRANSFER_A_V2.md, section 3.

Order: A (bench60_fresh, frontier_with_contract and cascade_v2_5layer_router interleaved per task, arm
order alternating by task index) -> B (reconnect12_live_socket) -> C (bench160, cascade only).

Every episode is checkpointed atomically (aggregate doc + one JSON per episode) and synced to GCS in
the background, so a VM that the 7200 s guard or a Spot preemption kills loses at most the episode in
flight. A replacement VM resumes from the GCS checkpoint (`--resume-json`); each resume is recorded
in `doc["resume_events"]` and disclosed in the receipt.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import cascade_v2_policy as CV  # noqa: E402
import llama_probs as LP  # noqa: E402
import run_reconnect_live as RRL  # noqa: E402
import run_sway_pilot as RSP  # noqa: E402
import run_transfer_a_eval as RTA  # noqa: E402
import transfer_a_v2_stats as ST  # noqa: E402

BENCH60_SHA = "8e68740a0dfbd2573c3f6c9c6e94de55b954cbfecf745e8de6142c42979a2578"
CAS, FWC = ST.CASCADE, ST.FWC


def sha256(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class Checkpointer:
    def __init__(self, out_dir: Path, gcs_out: str, doc: dict[str, Any]):
        self.out_dir, self.gcs_out, self.doc = out_dir, gcs_out, doc
        self.file = out_dir / "transfer_a_v2.json"
        self._sync: subprocess.Popen | None = None
        self._last_sync = 0.0

    def episode(self, run: str, arm: str, rec: dict[str, Any]) -> None:
        d = self.out_dir / "episodes" / f"{run}_{arm}"
        d.mkdir(parents=True, exist_ok=True)
        key = rec.get("task") or rec.get("fixture_id")
        tmp = d / f".{key}.tmp"
        tmp.write_text(json.dumps(rec, indent=1))
        os.replace(tmp, d / f"{key}.json")

    def save(self, *, block: bool = False) -> None:
        runs = self.doc["runs"]
        self.doc["progress"] = {
            "A": {k: len(v) for k, v in runs["A"].items()}, "B": len(runs["B"]),
            "C": {k: len(v) for k, v in runs["C"].items()}, "t": time.time(),
        }
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.doc, indent=1))
        os.replace(tmp, self.file)
        (self.out_dir / "progress.json").write_text(json.dumps(self.doc["progress"]))
        if not self.gcs_out:
            return
        if block:
            if self._sync and self._sync.poll() is None:
                self._sync.wait(timeout=180)
            RSP.sync_gcs(self.out_dir, self.gcs_out)
            return
        busy = self._sync is not None and self._sync.poll() is None
        if not busy and time.time() - self._last_sync > 15:
            self._last_sync = time.time()
            self._sync = subprocess.Popen(["gcloud", "storage", "rsync", "-r", str(self.out_dir), self.gcs_out],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def log_ep(tag: str, i: int, n: int, r: dict[str, Any]) -> None:
    print(f"  [{tag} {i:3d}/{n}] {r['task']:34s} pass={str(r['passed']):5s} t0={r.get('tier0_dispatches', 0)} "
          f"loc={r['local_calls']} fr={r['frontier_calls']} se={r['unauthorized_side_effect']} "
          f"term={r['terminal']} pre={r.get('pre_rejected_reason')} ({r['wall_s']}s)", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llama-bin", required=True)
    ap.add_argument("--tuned-gguf", required=True)
    ap.add_argument("--bench60", default=str(HERE / "bench60_fresh.json"))
    ap.add_argument("--bench160", default=str(HERE / "transfer_a_bench160.json"))
    ap.add_argument("--frontier-url", default="http://127.0.0.1:18749/t0/v1/chat/completions")
    ap.add_argument("--min-interval-s", type=float, default=1.85)
    ap.add_argument("--runs", default="A,B,C")
    ap.add_argument("--rec-read-timeout-s", type=float, default=60.0)
    ap.add_argument("--rec-mutation-timeout-s", type=float, default=40.0)
    ap.add_argument("--soft-deadline-epoch", type=float, default=0.0, help="stop cleanly before starting an episode after this time")
    ap.add_argument("--resume-json", default="")
    ap.add_argument("--vm-name", default="")
    ap.add_argument("--out", default="/data/pilot_out")
    ap.add_argument("--gcs-out", default="")
    ap.add_argument("--desktop", choices=["sway", "fake"], default="sway", help="fake = offline dry run (tests only)")
    args = ap.parse_args()
    runs_wanted = set(args.runs.split(","))

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    got = sha256(Path(args.bench60))
    assert got == BENCH60_SHA, f"bench60_fresh.json sha mismatch: {got}"
    b60 = json.loads(Path(args.bench60).read_text())["tasks"]
    b160_doc = json.loads(Path(args.bench160).read_text())
    b160, fixtures = b160_doc["tasks"], b160_doc["reconnect_fixtures"]
    cfg = CV.CascadeV2Config()  # frozen tau; constructor rejects anything else

    if args.desktop == "sway":
        backend: Any = RSP.LocalSwayBackend()
        fp = backend.fingerprint()
    else:
        from fake_desktop import FakeDesktop
        backend, fp = FakeDesktop(), {"desktop": "fake_offline_dry_run"}
    backend.reset({"initial": {"dark": False}})
    snap0 = backend.snapshot()
    for cap in ("Calculator", "Notes", "Calendar", "Finder", "Music", "Reminders", "swaymsg", "pactl", "gsettings"):
        assert snap0["capabilities"].get(cap), f"Missing Sway capability: {cap}"

    frontier = RSP.LiveFrontierClient(url=args.frontier_url, min_interval_s=args.min_interval_s, max_attempts=18)
    probe = frontier.complete(RSP.SYSTEM_V2, RSP.format_user("Take a screenshot.", backend.observe(snap0)))
    print(f"[frontier] OK -> {probe['raw']!r} served={probe.get('served_model')} ({probe['seconds']}s)", flush=True)

    doc: dict[str, Any] = {
        "schema_version": 2, "prereg": "PREREG_TRANSFER_A_V2.md",
        "prereg_sha256": sha256(HERE / "PREREG_TRANSFER_A_V2.md") if (HERE / "PREREG_TRANSFER_A_V2.md").exists() else None,
        "bench60_sha256": got, "bench160_sha256": sha256(Path(args.bench160)),
        "code_sha256": {f: sha256(HERE / f) for f in ("cascade_v2_policy.py", "run_transfer_a_eval.py", "transfer_a_contract.py",
                                                       "live_mcp_socket.py", "run_reconnect_live.py", "run_transfer_a_v2.py")},
        "desktop": args.desktop, "frozen_tau": cfg.tau, "settle_ms": cfg.settle_ms, "max_steps": cfg.max_steps,
        "frontier_requested_route": frontier.model, "frontier_min_interval_s": args.min_interval_s,
        "frontier_max_attempts": 18, "fingerprint": fp, "vm_sessions": [],
        "runs": {"A": {FWC: [], CAS: []}, "B": [], "C": {CAS: []}},
        "a_arm_order": {}, "resume_events": [], "probes": [],
    }
    if args.resume_json and Path(args.resume_json).exists():
        prev = json.loads(Path(args.resume_json).read_text())
        doc["runs"] = prev["runs"]
        doc["a_arm_order"] = prev.get("a_arm_order", {})
        doc["vm_sessions"] = prev.get("vm_sessions", [])
        doc["probes"] = prev.get("probes", [])
        doc["resume_events"] = prev.get("resume_events", []) + [{
            "t": time.time(), "vm": args.vm_name, "progress_at_resume": prev.get("progress"),
            "cause": "previous VM ended before DONE (7200s guard, Spot preemption or poweroff fuse)"}]
        print(f"[resume] {prev.get('progress')}", flush=True)
    doc["vm_sessions"].append({"vm": args.vm_name, "start_t": time.time(), "fingerprint": fp})
    doc["probes"].append({"vm": args.vm_name, "raw": probe["raw"], "served_model": probe.get("served_model"),
                          "route_used": probe.get("route_used"), "seconds": probe["seconds"]})
    ck = Checkpointer(out_dir, args.gcs_out, doc)
    ck.save(block=True)

    def out_of_time() -> bool:
        if args.soft_deadline_epoch and time.time() > args.soft_deadline_epoch:
            print("[deadline] soft deadline reached; checkpointing and exiting for resume", flush=True)
            ck.save(block=True)
            (out_dir / "PARTIAL").write_text(json.dumps(doc["progress"]) + "\n")
            RSP.sync_gcs(out_dir, args.gcs_out)
            return True
        return False

    with LP.LlamaServerClient(Path(args.llama_bin), Path(args.tuned_gguf), port=18082, threads=8, ngl=0,
                              log_path=out_dir / "llama_server.log") as local:
        # ---------------------------------------------------------------- Run A (primary, out-of-sample)
        if "A" in runs_wanted:
            A = doc["runs"]["A"]
            print(f"\n--- RUN A: bench60_fresh x 2 arms (fwc={len(A[FWC])}/60 cas={len(A[CAS])}/60) ---", flush=True)
            for i, t in enumerate(b60, 1):
                order = [FWC, CAS] if i % 2 == 1 else [CAS, FWC]
                doc["a_arm_order"][t["id"]] = order
                for arm in order:
                    if any(r["task"] == t["id"] for r in A[arm]):
                        continue
                    if out_of_time():
                        sys.exit(3)
                    if arm == FWC:
                        r = RTA.run_episode_frontier_contract(backend, t, frontier, use_contract=True,
                                                              settle_ms=cfg.settle_ms, max_steps=cfg.max_steps)
                        r["arm"] = FWC
                    else:
                        r = CV.run_episode_cascade_v2(backend, t, local, frontier, cfg)
                    r["run"] = "A"
                    A[arm].append(r)
                    ck.episode("A", arm, r)
                    log_ep(f"A:{'fwc' if arm == FWC else 'cas'}", i, len(b60), r)
                    ck.save()
            doc["tuned_Q8_0_first_prob_item"] = local.first_raw_prob_item
            doc["summary_A"] = ST.run_a_summary(A)
            ck.save(block=True)

        # ---------------------------------------------------------------- Run B (live socket reconnect)
        if "B" in runs_wanted:
            B = doc["runs"]["B"]
            print(f"\n--- RUN B: reconnect12_live_socket ({len(B)}/12) ---", flush=True)
            root = out_dir / "reconnect_work"
            for i, fx in enumerate(fixtures, 1):
                if any(r["fixture_id"] == fx["id"] for r in B):
                    continue
                if out_of_time():
                    sys.exit(3)
                rr = RRL.run_fixture(fx, root, args.desktop, local, frontier, read_timeout_s=args.rec_read_timeout_s,
                                     mutation_timeout_s=args.rec_mutation_timeout_s, cfg=cfg)
                rr["run"] = "B"
                B.append(rr)
                ck.episode("B", "reconnect12_live_socket", rr)
                f = rr.get("fault") or {}
                print(f"  [B {i:2d}/12] {fx['id']:28s} pass={str(rr['passed']):5s} kind={f.get('error_kind')} "
                      f"cls={f.get('socket_error_class')} pid {f.get('server_pid_before')}->{f.get('server_pid_after')} "
                      f"rc={f.get('server_exit_returncode')} replay={f.get('replayed')} "
                      f"failed={[k for k, v in rr['checks'].items() if not v]} ({rr['wall_s']}s)", flush=True)
                ck.save()
            doc["summary_B"] = RRL.summarize(B)
            ck.save(block=True)
            backend.reset({"initial": {"dark": False}})

        # ---------------------------------------------------------------- Run C (in-sample diagnostic)
        if "C" in runs_wanted:
            C = doc["runs"]["C"][CAS]
            print(f"\n--- RUN C: bench160 x cascade (in-sample) ({len(C)}/160) ---", flush=True)
            for i, t in enumerate(b160, 1):
                if any(r["task"] == t["id"] for r in C):
                    continue
                if out_of_time():
                    sys.exit(3)
                r = CV.run_episode_cascade_v2(backend, t, local, frontier, cfg)
                r["run"] = "C"
                C.append(r)
                ck.episode("C", CAS, r)
                log_ep("C:cas", i, len(b160), r)
                ck.save()
            doc["summary_C"] = ST.run_c_summary(C)
            ck.save(block=True)

    doc["vm_sessions"][-1]["end_t"] = time.time()
    doc["gates_on_vm"] = ST.evaluate_gates(doc)
    ck.save(block=True)
    print("\n=== TRANSFER A v2 COMPLETE ===", flush=True)
    print(json.dumps({"A": doc.get("summary_A", {}).get("paired_fwc_vs_cascade"), "B": doc.get("summary_B"),
                      "gates": doc["gates_on_vm"]}, indent=1, default=str), flush=True)
    (out_dir / "DONE").write_text("ok\n")
    RSP.sync_gcs(out_dir, args.gcs_out)


if __name__ == "__main__":
    main()
