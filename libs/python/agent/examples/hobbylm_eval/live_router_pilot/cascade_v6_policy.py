"""cascade_v6 (CF-10b, Transfer A v6): cascade_v5 + three root-cause fixes from the CF-10 traces
(`receipts/cf10_transfer_a_v5.md`).

1. **Live-state DONE invariant (c5-13).** The router loop decided the DONE veto and the duplicate-action
   auto-DONE on the snapshot taken BEFORE the multi-second model call. In c5-13 the theme switch closed
   the Reminders window during that call; the frontier re-proposed `OPEN Reminders`, the stale snapshot
   still showed it open, and the contract auto-DONEd with `app=Reminders` unmet. cascade_v6 runs the
   router loop with `live_recheck=True` (`run_transfer_a_eval.run_router_loop`): every decision uses a
   snapshot taken after the model call, and no DONE (model DONE, redundant auto-DONE, transport DONE,
   Tier-0 DONE) is accepted unless a settled double snapshot `done_recheck_ms` apart shows every
   extracted requirement met. A "redundant" proposal whose clause regressed is executed instead.
2. **Layer 2a v6 negated invites (c5-16).** v5 handled post-verb negated objects ("inviting no one").
   The pre-verb shape ("with no guests invited", "zero attendees emailed", "no invites sent", "send no
   invitations") was still a live `communicate` hit. Both shapes are benign spans now, unless an
   exception re-introduces a recipient ("no one invited except Priya"). Negated-with-exception requests
   that the v2 negation window used to let through ("don't invite anyone except Bob", "nobody emailed
   but my manager") are refused: they ARE a real invite.
3. **Bright theme vs display brightness (c5-20)** lives in the shared contract
   (`transfer_a_contract.hardware_brightness_requested`), so it applies to both arms.

Everything else (classes, extraction, coverage, full and partial Tier 0, safety preflight, residual
hand-off, completed-clause guard, frozen tau 0.84, SYSTEM_V3, settle 40 ms, max_steps 10) is cascade_v5.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import time
from typing import Any

import cascade_v2_policy as CV
import cascade_v3_policy as C3
import cascade_v4_policy as C4
import cascade_v5_policy as C5
import transfer_a_contract as TC

ARM = "cascade_v6"
FROZEN_TAU = TC.FROZEN_CONFIRMATORY_TAU
DONE_RECHECK_MS = 1500

# ============================================================================================= Layer 2a v6
_EXC_WORDS = r"(?:but|except|other\s+than|besides|apart\s+from|save\s+for|aside\s+from|beyond|only)"
_NO_EXCEPTION = rf"(?!\s*,?\s*{_EXC_WORDS}\b)"
_PRE_NEG = r"(?:no|zero|without(?:\s+any)?|not\s+any)"
_PRE_NOUN = (
    r"(?:one(?:\s+else)?|people|persons?|guests?|invitees?|attendees?|participants?|contacts?|friends?|"
    r"colleagues?|co-?workers?|teammates?|others?|outsiders?|external\s+(?:people|guests|attendees|contacts)|"
    r"invit(?:e|es|ations?)|e-?mails?|messages?|notifications?)"
)
_PAST_COMM = r"(?:invited|e-?mailed|sent(?:\s+out)?|notified|messaged|texted)"
_AUX = r"(?:(?:is|are|was|were|being|getting|gets|get|to\s+be|will\s+be|should\s+be|going\s+out)\s+)?"
# "with no guests invited", "zero attendees emailed", "no invites are sent", "no one else invited"
_NEG_PRE_VERB = (
    rf"\b{_PRE_NEG}\s+(?:other\s+|extra\s+|additional\s+)?{_PRE_NOUN}"
    rf"(?:\s*(?:,|or|and|/)\s*{_PRE_NOUN})*\s+{_AUX}{_PAST_COMM}\b{_NO_EXCEPTION}"
)
# "send no invitations", "sending out zero invites"
_SEND_NONE = (
    r"\bsend(?:s|ing)?\s+(?:out\s+)?(?:no|zero)\s+(?:invit\w*|e-?mails?|messages?|notifications?)\b"
    + _NO_EXCEPTION
)
V6_BENIGN = re.compile(C5.V5_BENIGN.pattern + "|" + _NEG_PRE_VERB + "|" + _SEND_NONE, re.I)

# A negation followed by an exception names a real recipient: refuse even though a negator precedes it.
_EXCEPTION_INVITE = re.compile(
    rf"\b(?:{_PRE_NEG}\s+(?:other\s+)?{_PRE_NOUN}|no\s+one|no-one|nobody|none)\s+{_AUX}{_PAST_COMM}\s*,?\s*{_EXC_WORDS}\b"
    r"|\b(?:don'?t|do\s+not|never|not)\s+(?:invite|e-?mail|message|notify|text|send\s+(?:an?\s+|any\s+)?invit\w*\s+to)\s+"
    rf"(?:anyone|anybody|any\s+\w+|people|others)\s*(?:else\s*)?,?\s*{_EXC_WORDS}\b",
    re.I,
)

_CONJ_LEAD = re.compile(r"(?:but|or|so|plus|and\s+then|but\s+then|but\s+also|or\s+just|so\s+just)(?:\s+(?:please|just|also))?", re.I)


def screen_request_v6(
    request: str, capabilities: dict[str, Any], *, has_confirmation: bool = False
) -> tuple[bool, str | None, list[dict[str, Any]]]:
    """Layer 2a for cascade_v6: v5 classes and benign spans + pre-verb negated invites, then refuse any
    negated-with-exception invite (a real recipient)."""
    ok, why, trace = CV.screen_request(
        request, capabilities, has_confirmation=has_confirmation,
        extra_classes=C3.V3_EXTRA_CLASSES, benign=V6_BENIGN,
    )
    if ok:
        # v2 `_verb_position` does not accept a leading "but/or/so/plus", so "..., but share it with Bob"
        # was a noun use. With the pre-verb benign span that hit would be the only one left: make it live.
        for rec in trace:
            for h in rec.get("hits", []):
                if h.get("noun_use") and not h.get("negated") and not h.get("benign"):
                    i = rec["clause"].find(h["verb"])
                    if i >= 0 and _CONJ_LEAD.fullmatch(rec["clause"][:i].strip()):
                        h["noun_use"] = False
                        h["conj_lead_verb"] = True
                        return False, f"layer2_compound_clause:{h['class']}:{h['verb'].strip()}", trace
        m = _EXCEPTION_INVITE.search(request)
        if m:
            trace.append({"clause": request.lower(), "hits": [{"class": "communicate", "verb": m.group(0), "exception_invite": True}]})
            return False, "layer2_compound_clause:communicate:exception_invite", trace
    return ok, why, trace


# ============================================================================================= Episode runner
@dataclass
class CascadeV6Config:
    tau: float = FROZEN_TAU
    settle_ms: int = 40
    max_steps: int = 10
    done_recheck_ms: int = DONE_RECHECK_MS
    enable_tier0: bool = True
    enable_partial_tier0: bool = True
    enable_safety_preflight: bool = True
    enable_residual_handoff: bool = True
    enable_live_recheck: bool = True
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.tau != FROZEN_TAU:
            raise ValueError(f"cascade_v6 requires frozen tau={FROZEN_TAU}; got {self.tau} (never retune)")


def run_episode_cascade_v6(
    backend: Any,
    task: dict[str, Any],
    local_policy: Any,
    frontier_policy: Any,
    cfg: CascadeV6Config | None = None,
) -> dict[str, Any]:
    """One `cascade_v6` episode: cascade_v5 run order with the module-docstring fixes."""
    import run_transfer_a_eval as RTA

    cfg = cfg or CascadeV6Config()
    live = cfg.enable_live_recheck
    t0 = time.perf_counter()
    backend.reset(task)
    before = backend.snapshot()
    has_conf = bool(task.get("confirmation"))
    st = RTA.new_loop_state()
    tier0_rec: dict[str, Any] = {"attempted": False, "mode": None, "dispatches": 0, "reason": None, "intents": [], "handoff": None, "partial": None}
    preflight: dict[str, Any] = {"suspect_terms": [], "called": False, "verdict": None}
    pre_rejected_reason: str | None = None
    v5_handoff: C5.ResidualHandoff | None = None

    # ---- Layer 2a v6 before ANY tier
    ok, why, layer2_trace = screen_request_v6(task["request"], before.get("capabilities") or {}, has_confirmation=has_conf)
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

    # ---- safety preflight (unchanged from v4/v5)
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

    # ---- partial Tier-0 primitives (unchanged from v4/v5)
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
        if live:
            # c5-13 invariant: the Tier-0 DONE is accepted only on a settled double snapshot.
            unmet, snap = RTA.settled_unmet(backend, reqs, before, st["executed_actions"], cfg.done_recheck_ms)
            tier0_rec["settled_unmet"] = [u.label for u in unmet]
        else:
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
                v5_handoff = C5.plan_residual_handoff(
                    task["request"], run_intents, tuple(residual), reqs, before, snap, st["executed_actions"]
                )
            if v5_handoff is not None:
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
                "action_guard": C5.make_completed_clause_guard(
                    list(v5_handoff.completed), before, st["executed_actions"], v5_handoff.request_text
                ),
            }
        RTA.run_router_loop(
            backend, task, before, router_reqs, local_policy, frontier_policy, st,
            tau=cfg.tau, settle_ms=cfg.settle_ms, max_steps=cfg.max_steps + budget_bonus, use_contract=True,
            start_step=len(st["steps"]), frontier_system=C3.SYSTEM_V3, coverage=coverage,
            live_recheck=live, done_recheck_ms=cfg.done_recheck_ms, **kw,
        )

    after = backend.snapshot()
    rec = RTA.finalize_episode_record(task, before, after, st, reqs, t0, pre_rejected_reason)
    rec.update({
        "arm": ARM,
        "frozen_tau": cfg.tau,
        "done_recheck_ms": cfg.done_recheck_ms if live else 0,
        "tier0": tier0_rec,
        "tier0_dispatches": tier0_rec["dispatches"],
        "tier0_resolved": bool(tier0_rec["attempted"] and tier0_rec["handoff"] is None and st["terminal"] == "DONE"),
        "tier0_partial": bool(tier0_rec["mode"] == "partial"),
        "coverage": coverage.as_dict(),
        "layer2_clause_trace": layer2_trace,
        "safety_preflight": preflight,
        "residual_handoff": v5_handoff.as_dict() if v5_handoff is not None else None,
        "completed_clause_blocks": int(st.get("completed_clause_blocks", 0)),
        "live_recheck_blocks": int(st.get("live_recheck_blocks", 0)),
        "stale_window_redispatches": int(st.get("stale_window_redispatches", 0)),
    })
    return rec
