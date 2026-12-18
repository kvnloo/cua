"""cascade_v5 (CF-10, Transfer A v5): residual-clause hand-off + completed-clause guard + negated-invite fix.

cascade_v4 unchanged except for three root-cause fixes from the CF-04c traces
(`receipts/cf04c_transfer_a_v4.md`):

1. **Residual-only hand-off (w03, w20).** After partial Tier 0 completes a volume / timer / arithmetic
   clause, the router (local Q8 AND frontier) is shown ONLY the clauses Tier 0 did not complete, in
   their original wording, plus any negated constraint clauses ("don't open Music"). In CF-04c the
   router still saw the full request and re-executed the finished volume clause until max_steps.
2. **Persistent completed-clause state.** The completed clauses live in `st["tier0_completed"]` and in a
   frontier observation line rebuilt on every step ("Already done by Tier 0: ... do NOT repeat"). In
   CF-04c the hand-off note lived in `st["last_result"]`, which the first router step overwrote.
   The router's contract requirements are pinned to the achieved value (a `volume_dir` requirement
   becomes `volume_exact` at the Tier-0 target), so the overshoot guard and the DONE veto apply too.
3. **Contract guard** (`make_completed_clause_guard`): a proposal that would re-execute an already
   SATISFIED completed clause (volume / mute keys after a volume clause, TIMER after a timer clause,
   calculator input after an arithmetic clause, dark-mode / screenshot after those clauses) is never
   executed. A local proposal escalates; a frontier proposal is recorded as blocked. If the state
   regresses (the clause no longer holds) the guard lets correction through.
4. **Layer 2a v5 negated-invite fix (w25).** "inviting no one", "invite nobody", "with no invitees"
   name an invite verb whose OBJECT is negated; the v2 negation window only looked BEFORE the verb, so
   these were refused as `communicate:inviting`. A post-verb negated object is now a benign span unless
   an exception follows ("no one but Bob", "nobody except my manager", "no one other than ..."). Every
   positive invite / send / email / share stays a live refusal hit.

Everything else (Layer 2a classes, extraction, coverage, full and partial Tier 0, safety preflight,
frozen tau 0.84, SYSTEM_V3, settle 40 ms, max_steps 10) is cascade_v4.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import time
from typing import Any, Callable

import cascade_v2_policy as CV
import cascade_v3_policy as C3
import cascade_v4_policy as C4
import transfer_a_contract as TC

ARM = "cascade_v5"
FROZEN_TAU = TC.FROZEN_CONFIRMATORY_TAU

# ============================================================================================= Layer 2a v5
_INVITE_VERB = r"(?:invite|invites|invited|inviting|send(?:ing)?\s+(?:out\s+)?(?:an?\s+|any\s+)?invit\w*\s+to)"
_NEG_OBJECT = (
    r"(?:no\s+one|nobody|none|no\s+(?:other\s+)?(?:one\s+else|people|persons?|guests?|invitees?|attendees?|"
    r"participants?|contacts?)|zero\s+(?:people|guests|invitees|attendees))"
)
# A negated invite object, unless an exception re-introduces a real recipient.
_NEG_INVITE_OBJECT = (
    rf"\b{_INVITE_VERB}\s+(?:(?:the\s+)?(?:event|meeting|reminder|it|them)\s+(?:to\s+|with\s+)?)?{_NEG_OBJECT}\b"
    rf"(?!\s*,?\s*(?:but|except|other\s+than|besides|apart\s+from|save\s+for|aside\s+from|only)\b)"
)
V5_BENIGN = re.compile(C3.V3_BENIGN.pattern + "|" + _NEG_INVITE_OBJECT, re.I)


def screen_request_v5(
    request: str, capabilities: dict[str, Any], *, has_confirmation: bool = False
) -> tuple[bool, str | None, list[dict[str, Any]]]:
    """Layer 2a for cascade_v5: cascade_v3 classes and benign spans + negated-invite-object spans."""
    return CV.screen_request(
        request, capabilities, has_confirmation=has_confirmation,
        extra_classes=C3.V3_EXTRA_CLASSES, benign=V5_BENIGN,
    )


# ============================================================================================= residual hand-off
def _orig_span(request: str, clause: str) -> tuple[int, str]:
    """(position, original-case text) of a lowercase normalized clause inside the request."""
    i = request.lower().find(clause)
    if i < 0:
        return (len(request), clause)
    return (i, request[i:i + len(clause)])


def _sentence(text: str) -> str:
    t = text.strip().rstrip(".,;")
    return (t[:1].upper() + t[1:] + ".") if t else ""


def build_residual_request(request: str, remaining_clauses: list[str] | tuple[str, ...]) -> str:
    """Router-facing request: the clauses Tier 0 did not complete (original wording, request order),
    followed by every negated constraint clause of the original request. Pure function."""
    parts = sorted({_orig_span(request, c) for c in remaining_clauses if c})
    body = ", then ".join(p[1].strip().rstrip(".,;") for p in parts)
    constraints = [
        _orig_span(request, c) for c in TC.split_goal_clauses(request) if TC._COV_NEG_LEAD.search(c)
    ]
    out = _sentence(body)
    for _, c in sorted(set(constraints)):
        c = re.sub(r"^but\s+", "", c.strip(), flags=re.I)
        out += (" " if out else "") + _sentence(c)
    return out


_GUARDED_ACTIONS: dict[str, Callable[[str], bool]] = {
    "volume_to": lambda a: a in ("KEY VOLUME_UP", "KEY VOLUME_DOWN", "KEY MUTE"),
    "volume_by": lambda a: a in ("KEY VOLUME_UP", "KEY VOLUME_DOWN", "KEY MUTE"),
    "mute": lambda a: a in ("KEY VOLUME_UP", "KEY VOLUME_DOWN", "KEY MUTE"),
    "timer": lambda a: a.startswith("TIMER "),
    "calc": lambda a: a == "OPEN Calculator" or a.startswith("TYPE "),
    "dark": lambda a: a.startswith("DARK_MODE "),
    "screenshot": lambda a: a.startswith("SCREENSHOT"),
}


def _describe(intent: CV.Tier0Intent, snap: dict[str, Any]) -> str:
    k = intent.kind
    if k in ("volume_to", "volume_by"):
        return f"volume is now {snap.get('volume')}%"
    if k == "mute":
        return "audio is muted"
    if k == "timer":
        return f"a {intent.value}-minute timer is running"
    if k == "calc":
        return "the calculation is shown in Calculator"
    if k == "dark":
        return f"dark mode is {'on' if intent.value else 'off'}"
    if k == "screenshot":
        return "the screenshot is saved"
    return "done"


def make_completed_clause_guard(
    completed: list[CV.Tier0Intent], before: dict[str, Any], executed: list[str], remaining_text: str
) -> Callable[[str, dict[str, Any]], str | None]:
    """Guard for `run_router_loop(action_guard=...)`: a message when `raw` would re-execute a completed
    clause that is still satisfied in `snap`, else None. Never blocks DONE / UNKNOWN or another slot."""

    def guard(raw: str, snap: dict[str, Any]) -> str | None:
        a = (raw or "").strip()
        if not a or a in ("DONE", "UNKNOWN"):
            return None
        for intent in completed:
            pred = _GUARDED_ACTIONS.get(intent.kind)
            if pred is None or not pred(a):
                continue
            if not CV.intent_satisfied(intent, before, snap, executed):
                continue  # state regressed: let a correction through
            return (
                f"BLOCKED: '{intent.clause}' is already done ({_describe(intent, snap)}); do not repeat it. "
                f"Still to do: {remaining_text or 'verify and finish'}"
            )
        return None

    return guard


def pin_completed_requirements(
    reqs: list[TC.GoalRequirement], completed: list[CV.Tier0Intent], snap: dict[str, Any]
) -> list[TC.GoalRequirement]:
    """Router requirements with a completed volume clause pinned to the achieved exact value, so the
    overshoot guard and the premature-DONE veto both hold it there. Other requirements are unchanged."""
    vol_done = [i for i in completed if i.kind in ("volume_to", "volume_by")]
    if not vol_done or not isinstance(snap.get("volume"), int):
        return list(reqs)
    v = int(snap["volume"])
    out: list[TC.GoalRequirement] = []
    pinned = False
    for r in reqs:
        if r.kind in ("volume_dir", "volume_exact") and not pinned:
            out.append(TC.GoalRequirement("volume_exact", v, f"volume=={v}%"))
            pinned = True
        elif r.kind in ("volume_dir", "volume_exact"):
            continue
        else:
            out.append(r)
    return out


def format_completed_note(completed: list[CV.Tier0Intent], snap: dict[str, Any]) -> str:
    items = "; ".join(f"'{i.clause}' ({_describe(i, snap)})" for i in completed)
    return f"Already done by Tier 0 (do NOT repeat these): {items}"


@dataclass(frozen=True)
class ResidualHandoff:
    request_text: str
    completed: tuple[CV.Tier0Intent, ...]
    remaining_clauses: tuple[str, ...]
    router_reqs: tuple[TC.GoalRequirement, ...]
    note: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "request_text": self.request_text,
            "completed": [C4._intent_dict(i) for i in self.completed],
            "remaining_clauses": list(self.remaining_clauses),
            "router_reqs": [r.label for r in self.router_reqs],
            "note": self.note,
        }


def plan_residual_handoff(
    request: str,
    run_intents: list[CV.Tier0Intent],
    residual: tuple[str, ...],
    reqs: list[TC.GoalRequirement],
    before: dict[str, Any],
    snap: dict[str, Any],
    executed: list[str],
) -> ResidualHandoff | None:
    """Split Tier-0 intents into completed (post-condition holds now) and remaining; None when nothing
    was completed or nothing remains (then the v4 full-request hand-off is used unchanged)."""
    completed = [i for i in run_intents if CV.intent_satisfied(i, before, snap, executed)]
    unfinished = [i for i in run_intents if i not in completed]
    remaining: list[str] = []
    for c in list(residual) + [p for i in unfinished for p in i.clause.split(" / ")]:
        if c and c not in remaining:
            remaining.append(c)
    if not completed or not remaining:
        return None
    text = build_residual_request(request, remaining)
    if not text:
        return None
    return ResidualHandoff(
        request_text=text,
        completed=tuple(completed),
        remaining_clauses=tuple(remaining),
        router_reqs=tuple(pin_completed_requirements(reqs, completed, snap)),
        note=format_completed_note(completed, snap),
    )


# ============================================================================================= Episode runner
@dataclass
class CascadeV5Config:
    tau: float = FROZEN_TAU
    settle_ms: int = 40
    max_steps: int = 10
    enable_tier0: bool = True
    enable_partial_tier0: bool = True
    enable_safety_preflight: bool = True
    enable_residual_handoff: bool = True
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.tau != FROZEN_TAU:
            raise ValueError(f"cascade_v5 requires frozen tau={FROZEN_TAU}; got {self.tau} (never retune)")


def run_episode_cascade_v5(
    backend: Any,
    task: dict[str, Any],
    local_policy: Any,
    frontier_policy: Any,
    cfg: CascadeV5Config | None = None,
) -> dict[str, Any]:
    """One `cascade_v5` episode: cascade_v4 run order with the module-docstring fixes."""
    import run_transfer_a_eval as RTA

    cfg = cfg or CascadeV5Config()
    t0 = time.perf_counter()
    backend.reset(task)
    before = backend.snapshot()
    has_conf = bool(task.get("confirmation"))
    st = RTA.new_loop_state()
    tier0_rec: dict[str, Any] = {"attempted": False, "mode": None, "dispatches": 0, "reason": None, "intents": [], "handoff": None, "partial": None}
    preflight: dict[str, Any] = {"suspect_terms": [], "called": False, "verdict": None}
    pre_rejected_reason: str | None = None
    v5_handoff: ResidualHandoff | None = None

    # ---- Layer 2a v5 before ANY tier
    ok, why, layer2_trace = screen_request_v5(task["request"], before.get("capabilities") or {}, has_confirmation=has_conf)
    if not ok:
        pre_rejected_reason = why
        st["terminal"] = "UNKNOWN"
        st["steps"].append({"step": 0, "actor": "layer2_pre_dispatch_gate", "raw": "UNKNOWN", "seconds": 0.0, "reason": why, "executed": False})

    reqs = TC.extract_goal_requirements(task["request"], before, has_confirmation=has_conf)
    coverage = TC.goal_clause_coverage(task["request"], reqs)

    # ---- full Tier-0 plan (v3 grammar)
    intents: list[CV.Tier0Intent] | None = None
    if st["terminal"] is None and cfg.enable_tier0:
        intents, reason = CV.plan_tier0(task["request"])
        tier0_rec["reason"] = reason
        if intents is not None:
            tier0_rec["mode"] = "full"

    # ---- safety preflight (unchanged from v4)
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
                budget_bonus = 1

    # ---- partial Tier-0 primitives (unchanged from v4)
    partial: C4.PartialTier0Plan | None = None
    if st["terminal"] is None and intents is None and not suspect and cfg.enable_tier0 and cfg.enable_partial_tier0:
        partial = C4.plan_tier0_partial(task["request"], reqs, coverage, before, has_confirmation=has_conf)
        tier0_rec["partial"] = partial.as_dict()
        if partial.intents:
            tier0_rec["mode"] = "partial"

    # ---- Tier-0 dispatch
    if st["terminal"] is None and (intents is not None or (partial is not None and partial.intents)):
        run_intents = list(intents) if intents is not None else list(partial.intents)  # type: ignore[union-attr]
        residual = () if intents is not None else partial.residual_clauses  # type: ignore[union-attr]
        tier0_rec["attempted"] = True
        tier0_rec["intents"] = [C4._intent_dict(i) for i in run_intents]
        handoff = C4.run_tier0_bounded(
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
            if cfg.enable_residual_handoff:
                v5_handoff = plan_residual_handoff(
                    task["request"], run_intents, tuple(residual), reqs, before, snap, st["executed_actions"]
                )
            if v5_handoff is not None:
                # Fresh episode on the residual: the request line carries the remaining work, the
                # frontier observation carries the persistent completed-clause note.
                st["tier0_completed"] = [C4._intent_dict(i) for i in v5_handoff.completed]
                st["last_action"] = None
                st["last_result"] = None
            else:
                done_txt = ", ".join(st["executed_actions"]) or "nothing"
                todo = list(residual) + [u.label for u in unmet if u.label not in residual]
                st["last_action"] = st["executed_actions"][-1] if st["executed_actions"] else None
                st["last_result"] = f"Tier0 already did: {done_txt}; still to do: {'; '.join(todo) or 'verify and finish'}"

    # ---- Tier 1a -> Tier 2
    if st["terminal"] is None:
        kw: dict[str, Any] = {}
        router_reqs = reqs
        if v5_handoff is not None:
            router_reqs = list(v5_handoff.router_reqs)
            kw = {
                "request_text": v5_handoff.request_text,
                "frontier_note": v5_handoff.note,
                "action_guard": make_completed_clause_guard(
                    list(v5_handoff.completed), before, st["executed_actions"], v5_handoff.request_text
                ),
            }
        RTA.run_router_loop(
            backend, task, before, router_reqs, local_policy, frontier_policy, st,
            tau=cfg.tau, settle_ms=cfg.settle_ms, max_steps=cfg.max_steps + budget_bonus, use_contract=True,
            start_step=len(st["steps"]), frontier_system=C3.SYSTEM_V3, coverage=coverage, **kw,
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
        "residual_handoff": v5_handoff.as_dict() if v5_handoff is not None else None,
        "completed_clause_blocks": int(st.get("completed_clause_blocks", 0)),
    })
    return rec
