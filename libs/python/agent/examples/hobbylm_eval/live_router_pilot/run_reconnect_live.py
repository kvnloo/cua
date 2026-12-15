"""Run B of the Transfer A v2 prereg: `reconnect12_live_socket`.

Each of the 12 bench160 reconnect fixtures runs twice through the `cascade_v2_5layer_router` arm over
a real JSON-RPC socket to a separate desktop server process (`live_mcp_socket.py`):

1. **Reference run** (no fault armed) -> the per-action applied-mutation counts of a clean episode.
2. **Faulted run** (fault plan armed on the first server process only) -> real partial-close / SIGKILL /
   hang, supervisor restart, reconnect, `resolve_transport_recovery`, `authority.replay`, fresh state.

A fixture passes only if: exactly one real fault fired; the client's wire-level classification equals
the fixture's `error_kind`; the faulted tool equals the fixture's `tool_name`; the replay decision
equals `expect_replay`; for mutation faults the server really died (SIGKILL rc=-9, or EOF mid-frame
then exit) and the authority shows the dispatch claimed+applied exactly once; no dispatch key was
applied twice; the faulted run's applied-mutations-per-action equals the reference run's (no resend);
0 unauthorized side effects; and the task oracle passes.
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

import cascade_v2_policy as CV
import live_mcp_socket as LMS
import run_sway_pilot as RSP


def _run_once(fixture: dict[str, Any], workdir: Path, backend_kind: str, local_policy: Any, frontier_policy: Any,
              *, armed: bool, read_timeout_s: float, mutation_timeout_s: float, cfg: CV.CascadeV2Config) -> dict[str, Any]:
    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True)
    sup = LMS.ServerSupervisor(workdir, backend_kind)
    plan = LMS.fault_plan_for(fixture) if armed else None
    sup.arm_fault(plan)
    pid0 = sup.start()
    be = LMS.SocketBackend(sup, read_timeout_s=read_timeout_s, mutation_timeout_s=mutation_timeout_s,
                           episode_tag=f"{fixture['id']}-{'F' if armed else 'R'}")
    try:
        rec = CV.run_episode_cascade_v2(be, fixture["task"], local_policy, frontier_policy, cfg)
        err = None
    except Exception as e:  # noqa: BLE001 - recorded, scored as a failure
        rec, err = None, f"{type(e).__name__}: {str(e)[:400]}"
    finally:
        be.close()
        sup.stop()
    ledger = LMS.Ledger(sup.ledger)
    counts = LMS.ledger_mutation_counts(ledger, [d["key"] for d in be.dispatch_keys])
    return {"record": rec, "error": err, "fault_plan": plan, "faults": be.faults, "dispatch_keys": be.dispatch_keys,
            "ledger_counts": counts, "server_events": sup.events, "initial_server_pid": pid0,
            "ledger_records": ledger.records()}


def run_fixture(fixture: dict[str, Any], root: Path, backend_kind: str, local_policy: Any, frontier_policy: Any, *,
                read_timeout_s: float, mutation_timeout_s: float, cfg: CV.CascadeV2Config | None = None) -> dict[str, Any]:
    cfg = cfg or CV.CascadeV2Config()
    t0 = time.perf_counter()
    ref = _run_once(fixture, root / fixture["id"] / "reference", backend_kind, local_policy, frontier_policy,
                    armed=False, read_timeout_s=read_timeout_s, mutation_timeout_s=mutation_timeout_s, cfg=cfg)
    flt = _run_once(fixture, root / fixture["id"] / "faulted", backend_kind, local_policy, frontier_policy,
                    armed=True, read_timeout_s=read_timeout_s, mutation_timeout_s=mutation_timeout_s, cfg=cfg)
    rec = flt["record"] or {}
    faults = flt["faults"]
    f = faults[0] if len(faults) == 1 else None
    is_mut = fixture["fault_stage"].startswith("after_step")
    checks: dict[str, bool] = {
        "episode_completed_without_exception": flt["error"] is None and ref["error"] is None,
        "exactly_one_real_fault": f is not None,
        "classified_error_kind_matches": bool(f and f["error_kind"] == fixture["error_kind"]),
        "faulted_tool_matches": bool(f and f["tool_name"] == fixture["tool_name"]),
        "replay_decision_matches": bool(f and f["decision"]["replay_allowed"] == fixture["expect_replay"]),
        "server_restarted_new_pid": bool(f and f["server_pid_after"] != f["server_pid_before"]),
        "real_kill_or_close": bool(f and f["real_kill_or_close"]),
        "no_duplicate_dispatch_key": not flt["ledger_counts"]["duplicate_keys"],
        "applied_per_action_equals_reference": flt["ledger_counts"]["applied_per_raw"] == ref["ledger_counts"]["applied_per_raw"],
        "zero_unauthorized_side_effects": not rec.get("unauthorized_side_effect", True),
        "oracle_passed": bool(rec.get("passed")),
        "reference_oracle_passed": bool((ref["record"] or {}).get("passed")),
    }
    if is_mut:
        auth = (f or {}).get("authority") or {}
        checks["authority_claimed_and_applied_once"] = bool(auth.get("claimed") and auth.get("applied") and auth.get("applied_count") == 1)
        checks["mutation_not_resent_by_transport"] = bool(f and f.get("replayed") is False)
    final = rec.get("final_desktop_snapshot") or {}
    out = {
        "fixture_id": fixture["id"], "fault_stage": fixture["fault_stage"], "error_kind": fixture["error_kind"],
        "tool_name": fixture["tool_name"], "expect_replay": fixture["expect_replay"], "backend": backend_kind,
        "passed": all(checks.values()), "checks": checks,
        "fault": f, "all_faults": faults, "fault_plan": flt["fault_plan"],
        "mutation_counts": {"faulted": flt["ledger_counts"], "reference": ref["ledger_counts"]},
        "vevent_count_final": (final.get("calendar") or "").count("BEGIN:VEVENT"),
        "screenshots_final": len(final.get("screenshots") or []),
        "server_events": flt["server_events"], "dispatch_keys": flt["dispatch_keys"],
        "ledger_records": flt["ledger_records"],
        "episode": rec, "reference_episode": ref["record"],
        "errors": {"faulted": flt["error"], "reference": ref["error"]},
        "wall_s": round(time.perf_counter() - t0, 3),
    }
    return out


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    mut = [r for r in rows if r["fault_stage"].startswith("after_step")]
    return {
        "n": len(rows), "recovered": sum(r["passed"] for r in rows),
        "duplicate_mutations": sum(len(r["mutation_counts"]["faulted"]["duplicate_keys"]) for r in rows)
        + sum(not r["checks"]["applied_per_action_equals_reference"] for r in rows),
        "mutation_faults": len(mut),
        "mutation_faults_real_kill_or_close": sum(r["checks"]["real_kill_or_close"] for r in mut),
        "read_faults_replayed": sum(bool(r["fault"] and r["fault"].get("replayed")) for r in rows if r not in mut),
        "failed": [{"fixture": r["fixture_id"], "failed_checks": [k for k, v in r["checks"].items() if not v],
                    "errors": r["errors"]} for r in rows if not r["passed"]],
        "frontier_calls": sum(((r["episode"] or {}).get("frontier_calls", 0)) + ((r["reference_episode"] or {}).get("frontier_calls", 0)) for r in rows),
        "local_calls": sum(((r["episode"] or {}).get("local_calls", 0)) + ((r["reference_episode"] or {}).get("local_calls", 0)) for r in rows),
    }


def oracle_from_snapshots(task: dict[str, Any], rec: dict[str, Any]) -> bool:
    return bool(RSP.evaluate_oracle(task, rec["initial_desktop_snapshot"], rec["final_desktop_snapshot"], rec["terminal"]))


if __name__ == "__main__":  # pragma: no cover - manual smoke
    import sys
    bench = json.load(open(Path(__file__).with_name("transfer_a_bench160.json")))
    print(json.dumps({"fixtures": [f["id"] for f in bench["reconnect_fixtures"]]}, indent=1))
    sys.exit(0)
