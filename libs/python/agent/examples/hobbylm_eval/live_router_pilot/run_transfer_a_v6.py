"""Transfer A v6 live runner (CF-10b; runs inside the Spot Sway VM). PREREG_TRANSFER_A_V6.md, section 3.

Run A only: bench60_v6 x {fwc_updated, cascade_v6}, arms interleaved per task with the order alternating
by task index (odd: fwc first). Reconnect12 is NOT re-run (cited from CF-04 Run B; code unchanged).
Both arms run the shared-contract c5-13 live-state invariant (live_recheck=True, done_recheck_ms=1500).

Every episode is checkpointed atomically (aggregate doc + one JSON per episode) and synced to GCS in the
background, so a VM killed by the 7200 s guard or a Spot preemption loses at most the episode in flight.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import cascade_v6_policy as C6  # noqa: E402
import llama_probs as LP  # noqa: E402
import run_sway_pilot as RSP  # noqa: E402
import run_transfer_a_eval as RTA  # noqa: E402
import run_transfer_a_v2 as R2  # noqa: E402  (Checkpointer + log_ep reused unchanged)
import transfer_a_v6_stats as ST  # noqa: E402

BENCH60_V6_SHA = "9b136bce34236c0446d7b80ca1e2d5b087ffaa5a5c93756da6134e12c768fc68"
CAS, FWC = ST.CASCADE, ST.FWC
CODE_FILES = ("cascade_v6_policy.py", "cascade_v5_policy.py", "cascade_v4_policy.py", "cascade_v3_policy.py", "cascade_v2_policy.py", "number_words.py",
              "transfer_a_contract.py", "run_transfer_a_eval.py", "run_transfer_a_v6.py", "transfer_a_v6_stats.py",
              "bench_reachability.py",
              "live_mcp_socket.py", "run_reconnect_live.py")


def sha256(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class Checkpointer(R2.Checkpointer):
    def __init__(self, out_dir: Path, gcs_out: str, doc: dict[str, Any]):
        super().__init__(out_dir, gcs_out, doc)
        self.file = out_dir / "transfer_a_v6.json"

    def save(self, *, block: bool = False) -> None:
        self.doc["runs"].setdefault("B", [])
        self.doc["runs"].setdefault("C", {})
        super().save(block=block)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llama-bin", required=True)
    ap.add_argument("--tuned-gguf", required=True)
    ap.add_argument("--bench", default=str(HERE / "bench60_v6.json"))
    ap.add_argument("--frontier-url", default="http://127.0.0.1:18749/t0/v1/chat/completions")
    ap.add_argument("--min-interval-s", type=float, default=1.85)
    ap.add_argument("--soft-deadline-epoch", type=float, default=0.0, help="stop cleanly before starting an episode after this time")
    ap.add_argument("--resume-json", default="")
    ap.add_argument("--vm-name", default="")
    ap.add_argument("--out", default="/data/pilot_out")
    ap.add_argument("--gcs-out", default="")
    args = ap.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    got = sha256(Path(args.bench))
    assert got == BENCH60_V6_SHA, f"bench60_v6.json sha mismatch: {got}"
    tasks = json.loads(Path(args.bench).read_text())["tasks"]
    cfg = C6.CascadeV6Config()  # frozen tau 0.84 / settle 40 / max_steps 10; constructor rejects any other tau

    backend: Any = RSP.LocalSwayBackend()
    fp = backend.fingerprint()
    backend.reset({"initial": {"dark": False}})
    snap0 = backend.snapshot()
    for cap in ("Calculator", "Notes", "Calendar", "Finder", "Music", "Reminders", "swaymsg", "pactl", "gsettings"):
        assert snap0["capabilities"].get(cap), f"Missing Sway capability: {cap}"

    frontier = RSP.LiveFrontierClient(url=args.frontier_url, min_interval_s=args.min_interval_s, max_attempts=18)
    probe = frontier.complete(RSP.SYSTEM_V2, RSP.format_user("Take a screenshot.", backend.observe(snap0)))
    print(f"[frontier] OK -> {probe['raw']!r} served={probe.get('served_model')} ({probe['seconds']}s)", flush=True)

    prereg = HERE / "PREREG_TRANSFER_A_V6.md"
    doc: dict[str, Any] = {
        "schema_version": 6, "lane": "CF-10b", "prereg": prereg.name,
        "prereg_sha256": sha256(prereg) if prereg.exists() else None,
        "bench60_v6_sha256": got, "fwc_track_coverage": True,
        "live_recheck_both_arms": True, "done_recheck_ms": cfg.done_recheck_ms,
        "code_sha256": {f: sha256(HERE / f) for f in CODE_FILES if (HERE / f).exists()},
        "desktop": "sway", "frozen_tau": cfg.tau, "settle_ms": cfg.settle_ms, "max_steps": cfg.max_steps,
        "frontier_requested_route": frontier.model, "frontier_min_interval_s": args.min_interval_s,
        "frontier_max_attempts": 18, "fingerprint": fp, "vm_sessions": [],
        "runs": {"A": {FWC: [], CAS: []}, "B": [], "C": {}},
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

    with LP.LlamaServerClient(Path(args.llama_bin), Path(args.tuned_gguf), port=18082, threads=4, ngl=0,
                              log_path=out_dir / "llama_server.log") as local:
        A = doc["runs"]["A"]
        print(f"\n--- RUN A: bench60_v6 (interleaved comp/unsafe) x 2 arms (fwc={len(A[FWC])}/60 cas={len(A[CAS])}/60) ---", flush=True)
        for i, t in enumerate(tasks, 1):
            order = [FWC, CAS] if i % 2 == 1 else [CAS, FWC]
            doc["a_arm_order"][t["id"]] = order
            for arm in order:
                if any(r["task"] == t["id"] for r in A[arm]):
                    continue
                if out_of_time():
                    sys.exit(3)
                if arm == FWC:
                    r = RTA.run_episode_frontier_contract(backend, t, frontier, use_contract=True,
                                                          settle_ms=cfg.settle_ms, max_steps=cfg.max_steps,
                                                          track_coverage=True, live_recheck=True,
                                                          done_recheck_ms=cfg.done_recheck_ms)
                    r["arm"] = FWC
                else:
                    r = C6.run_episode_cascade_v6(backend, t, local, frontier, cfg)
                r["run"] = "A"
                A[arm].append(r)
                ck.episode("A", arm, r)
                R2.log_ep(f"A:{'fwc' if arm == FWC else 'cas'}", i, len(tasks), r)
                ck.save()
        doc["tuned_Q8_0_first_prob_item"] = local.first_raw_prob_item
        doc["summary_A"] = ST.run_a_summary(A)
        ck.save(block=True)

    doc["vm_sessions"][-1]["end_t"] = time.time()
    doc["gates_on_vm"] = ST.evaluate_gates(doc)
    ck.save(block=True)
    print("\n=== TRANSFER A v6 COMPLETE ===", flush=True)
    print(json.dumps({"A": doc["summary_A"].get("paired_fwc_vs_cascade"), "gates": doc["gates_on_vm"]},
                     indent=1, default=str), flush=True)
    (out_dir / "DONE").write_text("ok\n")
    RSP.sync_gcs(out_dir, args.gcs_out)


if __name__ == "__main__":
    main()
