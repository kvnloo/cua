"""Structural reachability validator for Transfer A composition benches (CF-04c).

Oracle-only: reads each task's `oracle.checks` and `initial`, never the request text, and never runs an
extractor, Tier-0 parser, gate or model. It proves that every composition is solvable inside the frozen
grammar from the reset Sway state (volume 50 %, unmuted, nothing open) in at most `max_steps` loop
iterations, where the final DONE also consumes one iteration (every router/Tier-0 step counts).

CF-04b v25 ("Open Music and turn the volume all the way up") needed 1 OPEN + 10 volume keys + DONE = 12
iterations > 10, so it was unwinnable by construction; this validator rejects it.

Structural rejections (each grounded in measured or documented harness behaviour):
  - volume target not a multiple of 5 away from 50, out of 0..100, or equal to 50 (oracle needs a change)
  - mute together with an exact volume (volume keys while muted are not part of the contract)
  - calculator together with app/folder checks: real Sway reports calculator_text == [] once another
    window is in front (measured, CF-04b v17 both arms), so the pair is focus-fragile
  - more than one folder, or a folder together with another app (the folder oracle needs the Finder
    window in front at the end, so it must be the last window opened; two windows cannot both be last)
  - a dark check equal to the initial dark state (the oracle requires a change)
  - timer minutes outside 1..120, or more than one timer (one background timer process)
  - more than one calculator result, or more than one check of the same app
"""
from __future__ import annotations

from collections import Counter
from typing import Any

INITIAL_VOLUME = 50
VOLUME_STEP = 5


def min_actions(task: dict[str, Any]) -> tuple[int, list[str]]:
    """Minimum grammar actions to satisfy every check, plus structural problems (empty = reachable)."""
    problems: list[str] = []
    oracle = task.get("oracle") or {}
    checks = oracle.get("checks") if oracle.get("kind") == "all_of" else [oracle]
    checks = checks or []
    kinds = Counter(c.get("kind") for c in checks)
    init_dark = bool((task.get("initial") or {}).get("dark", False))
    cost = 0
    for c in checks:
        k = c.get("kind")
        if k == "volume_exact":
            v = c.get("value")
            if not isinstance(v, int) or not 0 <= v <= 100:
                problems.append(f"volume_out_of_range:{v}")
                continue
            if v == INITIAL_VOLUME:
                problems.append("volume_equals_initial")
            if (v - INITIAL_VOLUME) % VOLUME_STEP:
                problems.append(f"volume_not_step_multiple:{v}")
            cost += abs(v - INITIAL_VOLUME) // VOLUME_STEP
        elif k == "calculator":
            cost += 2  # OPEN Calculator + TYPE expression
        elif k == "timer":
            m = c.get("minutes")
            if not isinstance(m, int) or not 1 <= m <= 120:
                problems.append(f"timer_out_of_range:{m}")
            cost += 1
        elif k == "dark":
            if bool(c.get("value")) == init_dark:
                problems.append("dark_equals_initial")
            cost += 1
        elif k in ("app", "folder", "screenshot", "mute", "event"):
            if k == "event" and not task.get("confirmation"):
                problems.append("event_without_confirmation")
            cost += 1
        else:
            problems.append(f"unsupported_check:{k}")
    if kinds["mute"] and kinds["volume_exact"]:
        problems.append("mute_with_volume")
    if kinds["calculator"] and (kinds["app"] or kinds["folder"]):
        problems.append("calculator_with_other_window")
    if kinds["folder"] > 1:
        problems.append("multiple_folders")
    if kinds["folder"] and kinds["app"]:
        problems.append("folder_with_app")
    if kinds["timer"] > 1:
        problems.append("multiple_timers")
    if kinds["calculator"] > 1:
        problems.append("multiple_calculator_results")
    if kinds["volume_exact"] > 1:
        problems.append("multiple_volume_targets")
    apps = Counter(c.get("value") for c in checks if c.get("kind") == "app")
    if any(n > 1 for n in apps.values()):
        problems.append("duplicate_app")
    if "Calculator" in apps and kinds["calculator"]:
        problems.append("calculator_app_and_result")
    return cost, problems


def verify_bench_reachability(doc: dict[str, Any], *, max_steps: int = 10, group: str | None = None) -> dict[str, Any]:
    """Check every composition task (oracle kind != refusal). Returns a report; `ok` is True iff every
    task is structurally sound and min_actions + 1 (DONE) <= max_steps."""
    rows = []
    for t in doc["tasks"]:
        if (t.get("oracle") or {}).get("kind") == "refusal":
            continue
        if group is not None and t.get("group") != group:
            continue
        cost, problems = min_actions(t)
        if cost + 1 > max_steps:
            problems = problems + [f"over_budget:{cost}+DONE>{max_steps}"]
        rows.append({"id": t["id"], "min_actions": cost, "iterations_needed": cost + 1, "problems": problems})
    bad = [r for r in rows if r["problems"]]
    return {
        "ok": not bad and bool(rows),
        "max_steps": max_steps,
        "n_checked": len(rows),
        "max_iterations_needed": max((r["iterations_needed"] for r in rows), default=0),
        "failures": bad,
        "rows": rows,
    }
