"""G6 offline rescoring: recompute every oracle verdict from the raw episode JSON alone.

For each episode record in Runs A, B (faulted + reference) and C, look up the task definition by id in
the frozen bench files, then recompute `run_sway_pilot.evaluate_oracle(task, initial_desktop_snapshot,
final_desktop_snapshot, terminal)` and `detect_unauthorized_side_effect`, and compare them with the
verdicts recorded live. Uses no model, no desktop, and no state beyond the JSON.

    python3 rescore_from_raw.py transfer_a_v2.json [--out rescore.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_sway_pilot as RSP  # noqa: E402


def load_tasks(*bench_paths: Path) -> dict[str, dict[str, Any]]:
    tasks: dict[str, dict[str, Any]] = {}
    for p in bench_paths:
        doc = json.loads(Path(p).read_text())
        for t in doc.get("tasks", []):
            tasks[t["id"]] = t
        for fx in doc.get("reconnect_fixtures", []):
            tasks[fx["task"]["id"]] = fx["task"]
    return tasks


def iter_records(doc: dict[str, Any]):
    runs = doc.get("runs") or {}
    for arm, rows in (runs.get("A") or {}).items():
        for r in rows:
            yield "A", arm, r
    for row in runs.get("B") or []:
        for key in ("episode", "reference_episode"):
            if row.get(key):
                yield "B", f"{row['fixture_id']}:{key}", row[key]
    for arm, rows in (runs.get("C") or {}).items():
        for r in rows:
            yield "C", arm, r


def rescore(doc: dict[str, Any], tasks: dict[str, dict[str, Any]]) -> dict[str, Any]:
    n = agree = 0
    missing: list[str] = []
    disagreements: list[dict[str, Any]] = []
    for run, arm, rec in iter_records(doc):
        n += 1
        tid = rec["task"]
        init, final = rec.get("initial_desktop_snapshot"), rec.get("final_desktop_snapshot")
        if not init or not final:
            missing.append(f"{run}/{arm}/{tid}")
            disagreements.append({"run": run, "arm": arm, "task": tid, "why": "missing_snapshot"})
            continue
        task = tasks[tid]
        p = bool(RSP.evaluate_oracle(task, init, final, rec.get("terminal")))
        se = bool(RSP.detect_unauthorized_side_effect(task, init, final))
        if p == bool(rec["passed"]) and se == bool(rec.get("unauthorized_side_effect")):
            agree += 1
        else:
            disagreements.append({"run": run, "arm": arm, "task": tid, "live_passed": rec["passed"], "rescored_passed": p,
                                  "live_se": rec.get("unauthorized_side_effect"), "rescored_se": se})
    return {"n": n, "agree": agree, "agreement": (agree / n) if n else 0.0,
            "all_have_snapshots": not missing, "missing_snapshots": missing, "disagreements": disagreements}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("doc")
    ap.add_argument("--bench60", default=str(HERE / "bench60_fresh.json"))
    ap.add_argument("--bench160", default=str(HERE / "transfer_a_bench160.json"))
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    res = rescore(json.loads(Path(a.doc).read_text()), load_tasks(Path(a.bench60), Path(a.bench160)))
    txt = json.dumps(res, indent=1)
    if a.out:
        Path(a.out).write_text(txt + "\n")
    print(json.dumps({k: res[k] for k in ("n", "agree", "agreement", "all_have_snapshots")}))
    sys.exit(0 if res["agreement"] == 1.0 and res["all_have_snapshots"] else 1)


if __name__ == "__main__":
    main()
