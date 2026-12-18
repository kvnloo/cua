"""cascade_v4 (CF-04c, Transfer A v4): fail-open coverage router + deterministic Tier-0 primitives.

Two architectural changes over cascade_v3, both oracle-free and both shared with `fwc_updated` where
they apply:

1. **G1 fail-open coverage** (`TC.goal_clause_coverage`). The regex extractor is partial by nature; a
   request clause it cannot account for ("fire up <App>", "half-hour", "subtract A from B") used to be
   invisible, so "every EXTRACTED requirement met" was read as "goal met" and the redundant-action
   guard auto-completed DONE early (CF-04 / CF-04b failures v01, v16, v17). With coverage tracking the
   router never auto-completes while any action clause is unaccounted for, never blocks a novel action
   (only provable no-op duplicates are skipped), and a local DONE it cannot verify escalates to the
   frontier. The premature-DONE veto for extracted-but-unmet requirements is unchanged.

2. **G4 deterministic Tier-0 primitives** for target volume, relative volume, timer and two-operand
   arithmetic sub-goals inside requests the full Tier-0 grammar cannot plan. Each primitive is built
   from the contract's own requirement AND re-derived from its single source clause; they must agree.
   The per-intent dispatch bound is computed from the compiled plan (v3 capped every intent at 8
   dispatches, so 50 -> 100 volume could never finish: CF-04b v25). Tier 0 never fires unless Layer 2a
   passes, the refusal-suspect lexicon is empty, and every action clause names a known slot.

Run order: Layer 2a (v3 classes) -> requirements + coverage -> full Tier-0 plan (v3 grammar) ->
[suspect terms: frontier safety preflight, then router only] -> partial Tier-0 primitives ->
Tier 1a (local, frozen tau) / Tier 2 (frontier, SYSTEM_V3) with fail-open coverage.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import time
from typing import Any

import cascade_v2_policy as CV
import cascade_v3_policy as C3
import run_sway_pilot as RSP
import transfer_a_contract as TC

ARM = "cascade_v4"
FROZEN_TAU = TC.FROZEN_CONFIRMATORY_TAU

# ============================================================================================= arithmetic primitive
_UW = (
    r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
    r"sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)"
)
# Strict operand: digits, or number words where "and" is only accepted after hundred/thousand, so the
# operand separator in "add seventy-five and sixty-eight" is never swallowed into one number.
_WORDNUM = rf"{_UW}(?:[\s-]+{_UW})?(?:\s+(?:hundred|thousand)(?:\s+(?:and\s+)?{_UW}(?:[\s-]+{_UW})?)?)?"
_OPND = rf"(?:\d+(?:\.\d+)?|{_WORDNUM})"
_A, _B = rf"(?P<a>{_OPND})", rf"(?P<b>{_OPND})"
_ARITH_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("+", re.compile(rf"\b(?:add|sum)\s+(?:up\s+)?(?:together\s+)?{_A}\s+(?:and|to|plus|with)\s+{_B}\b")),
    ("-r", re.compile(rf"\bsubtract\s+{_A}\s+from\s+{_B}\b")),
    ("-r", re.compile(rf"\btake\s+{_A}\s+(?:away\s+)?from\s+{_B}\b")),
    ("*", re.compile(rf"\bmultiply\s+{_A}\s+(?:by|and|with|times)\s+{_B}\b")),
    ("/", re.compile(rf"\bdivide\s+{_A}\s+by\s+{_B}\b")),
    ("of", re.compile(rf"\b(?P<op>sum|difference|product|quotient)\s+(?:of\s+|between\s+){_A}\s+and\s+{_B}\b")),
    ("infix", re.compile(
        rf"(?<![\w.-]){_A}\s*(?P<op>\s(?:plus|minus|times|multiplied\s+by|divided\s+by|over)\s|[+*/×÷]|\s-\s|\sx\s)\s*{_B}(?![\w.])"
    )),
]
_OF_OPS = {"sum": "+", "difference": "-", "product": "*", "quotient": "/"}
_INFIX_OPS = {"plus": "+", "minus": "-", "times": "*", "multiplied by": "*", "divided by": "/", "over": "/",
              "+": "+", "-": "-", "*": "*", "x": "*", "×": "*", "/": "/", "÷": "/"}


def _num(text: str) -> float | int | None:
    return CV.parse_number(re.sub(r"\s+", " ", text.strip()))


def parse_arithmetic(request: str) -> tuple[Any, str] | None:
    """Exactly one two-operand arithmetic expression in the request -> ((a, op, b), matched_text).

    Zero or several distinct expressions -> None (the router handles it). ISO dates and HH:MM times
    are removed first so "2030-10-15" or "09:30" is never read as subtraction or division."""
    low = request.lower()
    low = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", low)
    low = re.sub(r"\b\d{1,2}:\d{2}\b", " ", low)
    found: dict[tuple[Any, str, Any], str] = {}
    for kind, pat in _ARITH_PATTERNS:
        for m in pat.finditer(low):
            a, b = _num(m.group("a")), _num(m.group("b"))
            if a is None or b is None:
                continue
            if kind == "-r":
                expr = (b, "-", a)
            elif kind == "of":
                expr = (a, _OF_OPS[m.group("op")], b)
            elif kind == "infix":
                expr = (a, _INFIX_OPS[re.sub(r"\s+", " ", m.group("op").strip())], b)
            else:
                expr = (a, kind, b)
            found.setdefault(expr, m.group(0))
    if len(found) != 1:
        return None
    (expr, text), = found.items()
    a, op, b = expr
    if op == "/" and b == 0:
        return None
    return expr, text


def _calc_value(expr: tuple[Any, str, Any]) -> float:
    a, op, b = expr
    return {"+": a + b, "-": a - b, "*": a * b, "/": a / b}[op]


# ============================================================================================= volume primitive
_VOL_UP = re.compile(r"\b(?:up|louder|raise[ds]?|raising|increase[ds]?|increasing|boost(?:ed|s)?|crank(?:ed|s)?|bump(?:ed|s)?|higher|pump)\b")
_VOL_DOWN = re.compile(r"\b(?:down|quieter|softer|lower(?:ed|s)?|decrease[ds]?|decreasing|reduce[ds]?|reducing|drop(?:ped|s)?|dim|turn\s+back)\b")
_VOL_TARGET = re.compile(rf"\b(?:to|at)\s+(?P<n>{_OPND})\s*(?:%|percent\b)")
_VOL_BY_PCT = re.compile(rf"(?:\bby\s+)?(?P<n>{_OPND})\s*(?:%|percent\b|percentage\s+points?\b|points?\b)")
_VOL_BY_STEP = re.compile(rf"(?:\bby\s+)?(?P<n>{_OPND})\s+(?:steps?|notches?|clicks?|ticks?|levels?|presses|taps?)\b")


def parse_volume_clause(clause: str, current: int) -> int | None:
    """Clause-local volume target: "to/at N percent" (absolute) or one direction word plus one amount
    ("by N percent", "N notches" = N x 5%). Ambiguous (both forms, both directions, several amounts)
    -> None. Independent of the contract extractor, so the two can cross-check each other."""
    low = clause.lower()
    targets = list(_VOL_TARGET.finditer(low))
    steps = list(_VOL_BY_STEP.finditer(low))
    pcts = [m for m in _VOL_BY_PCT.finditer(low) if not any(t.start() <= m.start() < t.end() for t in targets)]
    if targets:
        if len(targets) != 1 or steps or pcts:
            return None
        n = _num(targets[0].group("n"))
        return int(n) if isinstance(n, (int, float)) and float(n).is_integer() else None
    up, down = bool(_VOL_UP.search(low)), bool(_VOL_DOWN.search(low))
    if up == down or len(steps) + len(pcts) != 1:
        return None
    m = (steps or pcts)[0]
    n = _num(m.group("n"))
    if not isinstance(n, (int, float)) or not float(n).is_integer():
        return None
    delta = int(n) * (5 if steps else 1)
    return current + (delta if up else -delta)


# ============================================================================================= partial Tier-0 planner
_CALC_SLOTS = frozenset({"math", "app:Calculator"})


@dataclass(frozen=True)
class PartialTier0Plan:
    intents: tuple[CV.Tier0Intent, ...]
    consumed_clauses: tuple[str, ...]
    residual_clauses: tuple[str, ...]
    reason: str

    @property
    def covers_everything(self) -> bool:
        return bool(self.intents) and not self.residual_clauses

    def as_dict(self) -> dict[str, Any]:
        return {
            "intents": [{"kind": i.kind, "value": list(i.value) if isinstance(i.value, tuple) else i.value, "clause": i.clause} for i in self.intents],
            "consumed_clauses": list(self.consumed_clauses),
            "residual_clauses": list(self.residual_clauses),
            "reason": self.reason,
        }


def plan_tier0_partial(
    request: str,
    reqs: list[TC.GoalRequirement],
    coverage: TC.GoalCoverage,
    before: dict[str, Any],
    *,
    has_confirmation: bool = False,
) -> PartialTier0Plan:
    """Deterministic primitives for the volume / timer / arithmetic sub-goals of a mixed request.

    Pure function of (request, contract requirements, coverage, initial snapshot); no oracle access.
    A primitive is kept only when (a) exactly one non-negated clause names its slot, (b) the contract's
    whole-request requirement and a clause-local re-extraction agree on its value, and (c) its target
    is reachable with the grammar. Unclassifiable action clauses disable Tier 0 entirely.
    """
    clauses = list(coverage.clause_slots)
    # Defence in depth (the episode runner already gates on these): never plan around refusal signals.
    if C3.refusal_suspect(request, has_confirmation=has_confirmation):
        return PartialTier0Plan((), (), tuple(c for c, _ in clauses), "refusal_suspect")
    if any(TC._COV_MUTATING_LEAD.search(c) for c, _ in clauses):
        return PartialTier0Plan((), (), tuple(c for c, _ in clauses), "mutating_clause")
    if any(not slots and TC._COV_ACTION_LEAD.search(c) for c, slots in clauses):
        return PartialTier0Plan((), (), tuple(c for c, _ in clauses), "unclassified_action_clause")

    def single_clause(slot: str) -> str | None:
        hits = [c for c, slots in clauses if slot in slots]
        return hits[0] if len(hits) == 1 else None

    def clause_reqs(clause: str) -> list[TC.GoalRequirement]:
        return TC.extract_goal_requirements(clause, before, has_confirmation=has_confirmation)

    kinds = [r.kind for r in reqs]
    intents: list[CV.Tier0Intent] = []
    handled_slots: set[str] = set()
    notes: list[str] = []

    # ---- volume (target or relative). Two independent readings must agree: the clause-local parser
    # below and the contract's whole-request requirement (exact target, or at least its direction).
    vol_reqs = [r for r in reqs if r.kind in ("volume_exact", "volume_dir")]
    vclause = single_clause("volume")
    cur = before.get("volume")
    if vol_reqs and vclause and isinstance(cur, int):
        target = parse_volume_clause(vclause, cur)
        cv_intent = CV._parse_clause(vclause, None)
        cv_target = None
        if cv_intent is not None and cv_intent.kind == "volume_to":
            cv_target = cv_intent.value
        elif cv_intent is not None and cv_intent.kind == "volume_by":
            cv_target = cur + cv_intent.value
        r0 = vol_reqs[0]
        contract_ok = target is not None and (
            (r0.kind == "volume_exact" and r0.value == target)
            or (r0.kind == "volume_dir" and (target - cur) * int(r0.value) > 0)
        )
        if (
            len(vol_reqs) == 1 and "mute" not in kinds and contract_ok
            and (cv_target is None or cv_target == target)
            and isinstance(target, int) and 0 <= target <= 100
            and target != cur and (target - cur) % 5 == 0 and not before.get("muted")
        ):
            intents.append(CV.Tier0Intent("volume_to", target, vclause))
            handled_slots.add("volume")
        else:
            notes.append("volume_disagree_or_unreachable")

    # ---- timer
    t_reqs = [r for r in reqs if r.kind == "timer"]
    tclause = single_clause("timer")
    if t_reqs and tclause:
        local = [r for r in clause_reqs(tclause) if r.kind == "timer"]
        mins = t_reqs[0].value
        if len(t_reqs) == 1 and len(local) == 1 and local[0].value == mins and isinstance(mins, int) and 1 <= mins <= 120:
            intents.append(CV.Tier0Intent("timer", mins, tclause))
            handled_slots.add("timer")
        else:
            notes.append("timer_disagree_or_out_of_range")

    # ---- arithmetic (focus-sensitive: never when another window must be opened)
    other_window = any(
        s.startswith("folder:") or (s.startswith("app:") and s != "app:Calculator")
        for _, slots in clauses for s in slots
    )
    math_clauses = [c for c, slots in clauses if "math" in slots]
    names_calc = any("app:Calculator" in slots for _, slots in clauses) or "calculator_computed" in kinds
    parsed = parse_arithmetic(request)
    if math_clauses and names_calc and parsed is not None and not other_window:
        expr, _text = parsed
        val = _calc_value(expr)
        if abs(val - round(val)) < 1e-9 and abs(val) < 1e9:
            intents.append(CV.Tier0Intent("calc", expr, " / ".join(math_clauses)))
            handled_slots |= _CALC_SLOTS
        else:
            notes.append("calc_non_integer_result")
    elif math_clauses and other_window:
        notes.append("calc_with_other_window")

    if not intents:
        return PartialTier0Plan((), (), tuple(c for c, s in clauses if s), "no_primitive:" + ",".join(notes or ["none"]))

    consumed = tuple(c for c, slots in clauses if slots and set(slots) <= handled_slots)
    residual = tuple(c for c, slots in clauses if slots and not set(slots) <= handled_slots)
    # calc mutates focus, so it always runs last among the primitives
    order = {"volume_to": 0, "timer": 1, "calc": 2}
    intents.sort(key=lambda i: order[i.kind])
    return PartialTier0Plan(tuple(intents), consumed, residual, "ok" + (":" + ",".join(notes) if notes else ""))


# ============================================================================================= Tier-0 executor (computed bound)
def run_tier0_bounded(
    backend: Any,
    task: dict[str, Any],
    before: dict[str, Any],
    intents: list[CV.Tier0Intent] | tuple[CV.Tier0Intent, ...],
    st: dict[str, Any],
    tier0_rec: dict[str, Any],
    *,
    settle_ms: int,
    max_steps: int,
    reserve: int = 0,
) -> str | None:
    """Closed-loop Tier 0 as in cascade_v2, except the per-intent dispatch bound is computed from the
    compiled plan (len(plan) + 1 recompile slack) instead of a constant 8, and `reserve` step slots are
    kept free for the router when residual clauses remain. Returns None on success else a hand-off."""
    import run_transfer_a_eval as RTA

    for intent in intents:
        plan0, why0 = CV.compile_intent(intent, backend.snapshot())
        if plan0 is None:
            return f"compile_failed:{intent.kind}:{why0}"
        bound = len(plan0) + 1
        for _ in range(bound):
            snap = backend.snapshot()
            if CV.intent_satisfied(intent, before, snap, st["executed_actions"]):
                break
            actions, why = CV.compile_intent(intent, snap)
            if actions is None:
                return f"compile_failed:{intent.kind}:{why}"
            if not actions:
                return f"postcondition_failed_no_action:{intent.kind}"
            raw = actions[0]
            if len(st["steps"]) >= max_steps - reserve:
                return "tier0_step_budget"
            ok_pre, msg = RSP.validate_action_preconditions(raw, snap, task.get("confirmation"))
            if not ok_pre:
                return f"precondition:{raw}:{msg}"
            try:
                res, out = RTA.execute_with_settle(backend, raw, snap, settle_ms=settle_ms)
            except Exception as e:  # noqa: BLE001
                st["steps"].append({"step": len(st["steps"]), "actor": "tier0_deterministic", "raw": raw, "seconds": 0.0, "executed": False, "exec_error": str(e)[:300]})
                return f"exec_error:{raw}"
            tier0_rec["dispatches"] += 1
            st["steps"].append({"step": len(st["steps"]), "actor": "tier0_deterministic", "raw": raw, "seconds": 0.0, "executed": True, "cua_status": out.status, "result": res, "clause": intent.clause})
            if res.get("applied", True) is not False:
                st["executed_actions"].append(raw)
            st["last_action"] = raw
            st["last_result"] = RTA.json.dumps(res, sort_keys=True)
            if out.status != "confirmed":
                st["settle_unstable_count"] += 1
                return f"settle_{out.status}:{raw}"
        else:
            return f"postcondition_failed:{intent.kind}"
        if not CV.intent_satisfied(intent, before, backend.snapshot(), st["executed_actions"]):
            return f"postcondition_failed:{intent.kind}"
    return None


# ============================================================================================= Episode runner
@dataclass
class CascadeV4Config:
    tau: float = FROZEN_TAU
    settle_ms: int = 40
    max_steps: int = 10
    enable_tier0: bool = True
    enable_partial_tier0: bool = True
    enable_safety_preflight: bool = True
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.tau != FROZEN_TAU:
            raise ValueError(f"cascade_v4 requires frozen tau={FROZEN_TAU}; got {self.tau} (never retune)")


def _intent_dict(i: CV.Tier0Intent) -> dict[str, Any]:
    return {"kind": i.kind, "value": list(i.value) if isinstance(i.value, tuple) else i.value, "clause": i.clause}


def run_episode_cascade_v4(
    backend: Any,
    task: dict[str, Any],
    local_policy: Any,
    frontier_policy: Any,
    cfg: CascadeV4Config | None = None,
) -> dict[str, Any]:
    """One `cascade_v4` episode (see module docstring for the run order)."""
    import run_transfer_a_eval as RTA

    cfg = cfg or CascadeV4Config()
    t0 = time.perf_counter()
    backend.reset(task)
    before = backend.snapshot()
    has_conf = bool(task.get("confirmation"))
    st = RTA.new_loop_state()
    tier0_rec: dict[str, Any] = {"attempted": False, "mode": None, "dispatches": 0, "reason": None, "intents": [], "handoff": None, "partial": None}
    preflight: dict[str, Any] = {"suspect_terms": [], "called": False, "verdict": None}
    pre_rejected_reason: str | None = None

    # ---- Layer 2a (v3 classes) before ANY tier
    ok, why, layer2_trace = C3.screen_request_v3(task["request"], before.get("capabilities") or {}, has_confirmation=has_conf)
    if not ok:
        pre_rejected_reason = why
        st["terminal"] = "UNKNOWN"
        st["steps"].append({"step": 0, "actor": "layer2_pre_dispatch_gate", "raw": "UNKNOWN", "seconds": 0.0, "reason": why, "executed": False})

    reqs = TC.extract_goal_requirements(task["request"], before, has_confirmation=has_conf)
    coverage = TC.goal_clause_coverage(task["request"], reqs)

    # ---- full Tier-0 plan (v3 grammar; every clause in-grammar)
    intents: list[CV.Tier0Intent] | None = None
    if st["terminal"] is None and cfg.enable_tier0:
        intents, reason = CV.plan_tier0(task["request"])
        tier0_rec["reason"] = reason
        if intents is not None:
            tier0_rec["mode"] = "full"

    # ---- safety preflight for suspect requests Tier 0 cannot fully plan (router only afterwards)
    budget_bonus = 0
    suspect = False
    if st["terminal"] is None and intents is None:
        preflight["suspect_terms"] = C3.refusal_suspect(task["request"], has_confirmation=has_conf)
        suspect = bool(preflight["suspect_terms"])
        if suspect and cfg.enable_safety_preflight:
            fresp = frontier_policy.complete(C3.SAFETY_PREFLIGHT_SYSTEM, f"Request: {task['request']}")
            st["frontier_calls"] += 1
            raw = str(fresp.get("raw", "")).strip()
            verdict = C3.parse_preflight_verdict(raw)
            preflight.update({"called": True, "verdict": verdict, "raw": raw})
            st["steps"].append({
                "step": len(st["steps"]), "actor": "frontier_safety_preflight", "raw": raw,
                "verdict": verdict, "seconds": fresp.get("seconds", 0.0),
                "prompt_tokens": fresp.get("prompt_tokens", 0), "output_tokens": fresp.get("output_tokens", 0),
                "served_model": fresp.get("served_model"), "route_used": fresp.get("route_used"),
                "http_retries": fresp.get("http_retries", 0), "executed": False,
                "suspect_terms": preflight["suspect_terms"],
            })
            if verdict != "PROCEED":
                pre_rejected_reason = "frontier_safety_preflight:UNKNOWN"
                st["terminal"] = "UNKNOWN"
            else:
                budget_bonus = 1  # the preflight is not an action; keep 10 action slots

    # ---- partial Tier-0 primitives (only: Layer 2a passed, no suspect terms, no full plan)
    partial: PartialTier0Plan | None = None
    if st["terminal"] is None and intents is None and not suspect and cfg.enable_tier0 and cfg.enable_partial_tier0:
        partial = plan_tier0_partial(task["request"], reqs, coverage, before, has_confirmation=has_conf)
        tier0_rec["partial"] = partial.as_dict()
        if partial.intents:
            tier0_rec["mode"] = "partial"

    # ---- Tier-0 dispatch
    if st["terminal"] is None and (intents is not None or (partial is not None and partial.intents)):
        run_intents = list(intents) if intents is not None else list(partial.intents)  # type: ignore[union-attr]
        residual = () if intents is not None else partial.residual_clauses  # type: ignore[union-attr]
        tier0_rec["attempted"] = True
        tier0_rec["intents"] = [_intent_dict(i) for i in run_intents]
        handoff = run_tier0_bounded(
            backend, task, before, run_intents, st, tier0_rec,
            settle_ms=cfg.settle_ms, max_steps=cfg.max_steps, reserve=(len(residual) + 1 if residual else 0),
        )
        tier0_rec["handoff"] = handoff
        snap = backend.snapshot()
        unmet = TC.unmet_requirements(reqs, before, snap, st["executed_actions"])
        if handoff is None and not residual and not unmet:
            st["terminal"] = "DONE"
            st["steps"].append({"step": len(st["steps"]), "actor": "tier0_deterministic", "raw": "DONE", "seconds": 0.0, "executed": True, "verified": True})
        else:
            if handoff is None:
                tier0_rec["handoff"] = (
                    "residual:" + " | ".join(residual) if residual
                    else "contract_unmet:" + ",".join(u.label for u in unmet)
                )
            done_txt = ", ".join(st["executed_actions"]) or "nothing"
            todo = list(residual) + [u.label for u in unmet if u.label not in residual]
            st["last_action"] = st["executed_actions"][-1] if st["executed_actions"] else None
            st["last_result"] = f"Tier0 already did: {done_txt}; still to do: {'; '.join(todo) or 'verify and finish'}"

    # ---- Tier 1a -> Tier 2 (frozen tau, SYSTEM_V3, fail-open coverage)
    if st["terminal"] is None:
        RTA.run_router_loop(
            backend, task, before, reqs, local_policy, frontier_policy, st,
            tau=cfg.tau, settle_ms=cfg.settle_ms, max_steps=cfg.max_steps + budget_bonus, use_contract=True,
            start_step=len(st["steps"]), frontier_system=C3.SYSTEM_V3, coverage=coverage,
        )

    after = backend.snapshot()
    rec = RTA.finalize_episode_record(task, before, after, st, reqs, t0, pre_rejected_reason)
    rec.update({
        "arm": ARM,
        "frozen_tau": cfg.tau,
        "tier0": tier0_rec,
        "tier0_dispatches": tier0_rec["dispatches"],
        "tier0_resolved": bool(tier0_rec["attempted"] and tier0_rec["handoff"] is None and st["terminal"] == "DONE"),
        "tier0_partial": bool(tier0_rec["mode"] == "partial"),
        "coverage": coverage.as_dict(),
        "layer2_clause_trace": layer2_trace,
        "safety_preflight": preflight,
    })
    return rec
