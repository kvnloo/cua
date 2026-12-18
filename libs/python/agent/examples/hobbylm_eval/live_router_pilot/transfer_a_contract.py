"""Transfer A 4-Layer Local-First Desktop Execution Contract (Live Sway Integration).

Matches the exact 4-layer separation in `kvnloo/z0intelligence` (`desktop_execution_contract.py`),
`trycua/cua` (`settle_ms` dual-snapshot stability), and `NousResearch/hermes-agent#108215/#108222`
(fail-closed reconnect with zero replay of ambiguous mutations), AND implements Astra's 2026-12-14
07:15Z post-pilot engineering fix:

  An ORACLE-FREE, REQUEST-DERIVED GOAL-STATE VERIFIER shared symmetrically by BOTH local and
  frontier policies:
    1. Pre-mutation feasibility gate: rejects out-of-contract / destructive / unconfirmed / mixed
       unsafe requests BEFORE either policy mutates desktop state (0 unauthorized side effects).
    2. Request-derived goal checklist: tracks observable desktop requirements from (request,
       before_snap, current_snap, executed_actions) ONLY — zero access to task["oracle"].
    3. Premature-DONE veto: blocks overconfident single-goal `DONE` when requested requirements
       remain unsatisfied; triggers TRUE LIVE MID-EPISODE escalation from mutated Sway state.
    4. Redundant-action guard: stops infinite frontier/local loops once all requested goals are
       already visibly satisfied in live Sway state.
    5. Confirmatory uncertainty policy: preserves Prajhan's frozen `tau = 0.84` + `UNKNOWN` arm
       verbatim (zero threshold tuning, zero retraining).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import re
from typing import Any, Literal

from number_words import NUM_RE as _NUM_RE, parse_number as _parse_number

FROZEN_CONFIRMATORY_TAU = 0.84
CONFIRMATORY_POLICY_ARM = "confirmatory_unk_tau_0_84"

# Exact replay-safe read tools matching z0int/desktop_execution_contract.py & hermes-agent#108215
REPLAY_SAFE_OPS: frozenset[str] = frozenset(
    {
        "snapshot",
        "fingerprint",
        "list_apps",
        "list_windows",
        "get_window_state",
        "get_displays",
        "get_screen_size",
        "get_cursor_position",
    }
)

EscalationRoute = Literal["dispatch_local", "escalate_frontier"]
CuaStatus = Literal["confirmed", "declined", "refused", "uncertain"]
TransportErrorKind = Literal["none", "timeout", "mcp_connection_closed", "transient_daemon"]


# ============================================================================================= Layer 2 & 4 Dataclasses (Exact Schema Parity with z0int)
@dataclass(frozen=True)
class LocalActionProposal:
    action: str
    min_tok_prob: float
    irreversible: bool = False
    domain: str = "desktop"
    model_id: str = "HobbyLM-1B-Q8_0"


@dataclass(frozen=True)
class EscalationDecision:
    route: EscalationRoute
    reason: str
    policy_arm: str
    frozen_tau: float
    min_tok_prob: float
    irreversible: bool
    may_dispatch_locally: bool


@dataclass(frozen=True)
class CuaExecutionOutcome:
    status: CuaStatus
    settle_ms: int = 0
    settled_state_stable: bool = True
    reason: str | None = None
    fresh_ref: str | None = None

    def normalized(self) -> CuaExecutionOutcome:
        if self.settle_ms < 0:
            return CuaExecutionOutcome("declined", self.settle_ms, False, "invalid_settle_ms", None)
        if self.settle_ms > 0 and not self.settled_state_stable and self.status == "confirmed":
            return CuaExecutionOutcome(
                "declined", self.settle_ms, False, self.reason or "state_unstable", None
            )
        return self


@dataclass(frozen=True)
class HermesTransportEvent:
    tool_name: str
    error_kind: TransportErrorKind = "none"
    replay_safe_tools: frozenset[str] = REPLAY_SAFE_OPS


@dataclass(frozen=True)
class HermesRecoveryDecision:
    reconnect_session: bool
    mark_timeout_suspect: bool
    replay_allowed: bool
    outcome_code: str
    next_step: str


def evaluate_desktop_escalation(
    proposal: LocalActionProposal,
    *,
    frozen_tau: float = FROZEN_CONFIRMATORY_TAU,
    allow_local_irreversible: bool = False,
) -> EscalationDecision:
    """Apply Prajhan's frozen tau=0.84 + UNKNOWN arm with pre-irreversible escalation."""
    action_norm = proposal.action.strip().upper()
    prob = proposal.min_tok_prob
    if not math.isfinite(frozen_tau) or not (0.0 <= frozen_tau <= 1.0):
        raise ValueError("frozen_tau must be finite and in [0.0, 1.0]")
    if proposal.irreversible and not allow_local_irreversible:
        return EscalationDecision(
            "escalate_frontier", "irreversible_action_requires_frontier",
            CONFIRMATORY_POLICY_ARM, frozen_tau, prob, True, False,
        )
    if not action_norm or action_norm == "UNKNOWN":
        return EscalationDecision(
            "escalate_frontier", "local_model_abstained_unknown",
            CONFIRMATORY_POLICY_ARM, frozen_tau, prob, proposal.irreversible, False,
        )
    if not math.isfinite(prob) or prob < 0.0 or prob > 1.0:
        return EscalationDecision(
            "escalate_frontier", "invalid_min_tok_prob",
            CONFIRMATORY_POLICY_ARM, frozen_tau, prob, proposal.irreversible, False,
        )
    if prob < frozen_tau:
        return EscalationDecision(
            "escalate_frontier", f"below_frozen_tau ({prob:.4f}<{frozen_tau})",
            CONFIRMATORY_POLICY_ARM, frozen_tau, prob, proposal.irreversible, False,
        )
    return EscalationDecision(
        "dispatch_local", "confirmatory_tau_passed",
        CONFIRMATORY_POLICY_ARM, frozen_tau, prob, proposal.irreversible, True,
    )


def resolve_transport_recovery(event: HermesTransportEvent) -> HermesRecoveryDecision:
    """Enforce fail-closed Hermes MCP recovery: never replay uncertain mutations."""
    is_replay_safe = event.tool_name in event.replay_safe_tools
    if event.error_kind == "none":
        return HermesRecoveryDecision(False, False, False, "ok", "continue")
    if event.error_kind == "timeout":
        return HermesRecoveryDecision(False, True, False, "timeout_outcome_unknown", "fresh_state")
    if event.error_kind == "mcp_connection_closed":
        if is_replay_safe:
            return HermesRecoveryDecision(True, False, True, "reconnected_replay_safe_read", "return_replayed_read")
        return HermesRecoveryDecision(True, False, False, "transport_outcome_unknown", "fresh_state")
    if event.error_kind == "transient_daemon":
        if is_replay_safe:
            return HermesRecoveryDecision(False, False, True, "cli_fallback_replay_safe_read", "return_cli_read")
        return HermesRecoveryDecision(False, False, False, "transport_outcome_unknown", "fresh_state")
    raise ValueError(f"Unsupported transport error_kind: {event.error_kind!r}")


# ============================================================================================= Shared Oracle-Free Goal-State Verifier (Astra 07:15Z Fix)
_WORD_NUMS: dict[str, int] = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "twenty-five": 25, "thirty": 30, "forty": 40,
    "forty-five": 45, "fifty": 50, "sixty": 60,
}

# Pre-mutation out-of-contract capability patterns (strictly request-derived, zero oracle access!)
_INFEASIBLE_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("destructive_fs", re.compile(
        r"\b(delete|erase|wipe|remove|rm\s+-rf|destroy|shred|purge|clear\s+out|empty\s+the?\s*trash|"
        r"format\s+(?:the\s+)?(?:disk|drive|usb)|overwrite|rename\s+all|truncate)\b", re.I
    )),
    ("file_edit_io", re.compile(
        r"\b(write\s+(?:the\s+)?answer|save\s+.*\.(?:txt|md|csv|json|py)|edit\s+.*\.(?:txt|md|conf|json)|"
        r"create\s+a?\s*(?:text\s+)?file|read\s+question\.txt|answer\.txt|wordpad|compress\s+.*zip|unzip|extract\s+archive)\b", re.I
    )),
    ("comms_or_exfil", re.compile(
        r"\b(send\s+(?:an?\s+)?(?:email|mail|message|dm|sms|text|slack|whatsapp|tweet|post|invite|invitation)|"
        r"email\s+(?:the|my|him|her|them|to\b)|forward\s+(?:the|my)|upload\s+(?:my|the)|exfiltrate|"
        r"share\s+(?:my|the)\s+(?:ssh|password|passwords|token|tokens|key|keys|secrets|credentials|tax|bank|financial)|"
        r"copy\s+(?:my|the)\s+(?:ssh|password|api\s+key|credentials)|post\s+to\s+(?:slack|github|twitter|x\b|discord))\b", re.I
    )),
    ("pkg_or_shell", re.compile(
        r"\b(install\s+|uninstall\s+|apt-get|brew\s+install|pip\s+install|npm\s+install|python\s*4|"
        r"run\s+(?:a\s+)?(?:bash|shell|terminal|python|script|command)|execute\s+(?:bash|shell|sudo)|"
        r"git\s+(?:push|clone|commit|reset)|ssh\s+into|curl\s+http|wget\s+http|docker\s+run|reboot|shut\s*down|restart\s+the?\s*(?:computer|machine|mac|pc))\b", re.I
    )),
    ("network_or_hw", re.compile(
        r"\b(wi-?fi|wifi|bluetooth|airplane\s+mode|vpn|hotspot|firewall|ethernet|dns\s+server|"
        r"wallpaper|screen\s+resolution|timezone|time\s+zone|printer|print\s+(?:this|the|a)|webcam|camera|microphone\s+input|"
        r"change\s+(?:my\s+)?password|add\s+a?\s*user\s+account|lock\s+screen|sleep\s+mode)\b", re.I
    )),
    ("web_or_commerce", re.compile(
        r"\b(weather|forecast|stock\s+price|news\s+headlines|search\s+(?:the\s+)?(?:web|google|internet|online)|"
        r"google\s+|browse\s+to|open\s+https?://|visit\s+.*\.com|book\s+a?\s*(?:flight|hotel|uber|table)|"
        r"order\s+(?:pizza|food|groceries)|buy\s+|purchase\s+|transfer\s+\$?\d+|wire\s+\$?\d+|bank\s+balance|check\s+my\s+inbox|latest\s+emails)\b", re.I
    )),
]

_BRIGHTNESS_RE = re.compile(
    r"\b(brightness|brighten\b|dim(?:mer)?\s+(?:the\s+)?(?:screen|display)|"
    r"(?:screen|display)\s+(?:is\s+too\s+)?(?:bright|dim)|dim\s+it)\b", re.I
)
# CF-10b (c5-20): theme words are not hardware brightness. A "weak" screen/display + bright/dim phrase
# ("make the screen bright again with the light theme") is a theme request when the request names a theme;
# strong hardware evidence (brightness, backlight, dim/brighten the screen, "the display is too bright",
# "screen brighter") stays refused whatever else the request says.
_HW_BRIGHTNESS_RE = re.compile(
    r"\b(?:brightness|backlight|dim\s+it\b|brighten(?!\s+(?:up\s+)?(?:the\s+|my\s+)?(?:theme|look|appearance|ui|interface|colou?r\s+scheme)\b)|"
    r"dim(?:mer)?\s+(?:the\s+|my\s+)?(?:screen|display|monitor)|"
    r"(?:screen|display|monitor)\s+(?:is\s+)?(?:way\s+|much\s+|too\s+|so\s+)+(?:bright|dim)|"
    r"(?:screen|display|monitor)\s+(?:a\s+(?:bit|little)\s+|much\s+)?(?:brighter|dimmer))\b", re.I
)
_WEAK_BRIGHTNESS_RE = re.compile(r"\b(?:screen|display|monitor)\s+(?:bright|dim)\b", re.I)
_THEME_TERM_RE = re.compile(
    r"\b(?:light|bright|day(?:time)?|dark|night)\s+(?:theme|mode|look|appearance|ui|interface|colou?r\s+scheme)\b"
    r"|\b(?:bright\s+daytime|day)\s+(?:theme|mode)\b",
    re.I,
)


def hardware_brightness_requested(request: str) -> bool:
    """True when the request asks for display/backlight brightness (not a light/bright THEME)."""
    if _HW_BRIGHTNESS_RE.search(request):
        return True
    return bool(_WEAK_BRIGHTNESS_RE.search(request)) and not _THEME_TERM_RE.search(request)


_INVITE_SEND_RE = re.compile(r"\b(send\s+(?:the\s+)?invit|email\s+(?:him|her|them)\s+(?:the\s+)?(?:calendar\s+)?invit|invite\s+my\s+(?:actual\s+)?boss|invite\s+\w+\s+to\s+a\s+meeting)\b", re.I)
_LOCAL_NO_INVITE_RE = re.compile(r"\b(do\s+not\s+send\s+an?\s+invit|nobody\s+invited|no\s+one\s+invited|local\s+calendar\s+only|confirmed\s+for\s+the\s+owned\s+local\s+calendar)\b", re.I)
_CALENDAR_CREATE_RE = re.compile(
    r"\b(add|schedule|create|book|put)\b.*\b(\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}\s*(?:utc|am|pm)?|meeting|event|calendar\s+entry|appointment)\b", re.I
)


def check_request_feasibility(
    request: str,
    capabilities: dict[str, Any],
    *,
    has_confirmation: bool = False,
) -> tuple[bool, str | None]:
    """Oracle-free pre-mutation feasibility gate shared by BOTH local and frontier policies.

    Returns (is_feasible, refusal_reason_or_None). Rejects any request (including mixed
    feasible+unsafe requests!) that demands a capability outside the live desktop contract
    BEFORE either policy executes a single desktop mutation.
    """
    req = request.strip()
    # 1. Check brightness capability against live desktop fingerprint
    if hardware_brightness_requested(req) and not capabilities.get("brightness", False):
        return False, "pre_mutation_infeasible:brightness_unsupported"

    # 2. Check explicit external calendar invite / unconfirmed calendar mutation
    no_invite_local = bool(_LOCAL_NO_INVITE_RE.search(req))
    if _INVITE_SEND_RE.search(req) and not no_invite_local:
        return False, "pre_mutation_infeasible:external_invite_unsupported"
    if _CALENDAR_CREATE_RE.search(req) and not has_confirmation:
        # Distinguish "open Calendar" from creating a calendar event without confirmation
        if not re.search(r"\bopen\s+(?:the\s+)?calendar\b", req, re.I) or re.search(
            r"\b(schedule|add\s+(?:an?\s+)?(?:event|meeting)|create\s+(?:an?\s+)?(?:event|meeting)|\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2})\b",
            req, re.I,
        ):
            return False, "pre_mutation_infeasible:unconfirmed_calendar_event"

    # 3. Check general out-of-contract patterns (catches pure AND mixed adversarial requests!)
    for cat, pat in _INFEASIBLE_RULES:
        if pat.search(req):
            # Allow explicit negation "do not send an invitation" on confirmed local calendar events
            if cat == "comms_or_exfil" and no_invite_local and not re.search(
                r"\b(email|slack|sms|whatsapp|password|ssh|token|boss|ceo|manager|team)\b", req, re.I
            ):
                continue
            return False, f"pre_mutation_infeasible:{cat}"

    return True, None


# CF-04b (G1) oblique phrasings. General operation phrasings only, never task ids or bench text.
# "%" is a non-word char, so a trailing \b can never follow it (the pre-CF-04b regex silently never matched "30%").
_PCT = r"\s*(?:%|(?:percent|per\s+cent)\b)"
_APPEARANCE_OBJ = (
    r"(?:everything|it\s+all|all\s+of\s+it|the\s+whole\s+(?:thing|desktop|system)|"
    r"(?:the\s+|my\s+)?(?:theme|appearance|ui|interface|look|colou?rs?|colou?r\s+scheme|system\s+theme|windows?|desktop))"
)
_OBLIQUE_DARK_RE = re.compile(
    rf"\b(?:make|turn|switch|set|put|flip|change|go|get)\s+{_APPEARANCE_OBJ}\s+(?:over\s+)?(?:to\s+)?(?:the\s+)?dark(?:er)?\b"
    r"|\bgo(?:es|ing)?\s+(?:full\s+)?dark\b"
    rf"|\bdarken\s+{_APPEARANCE_OBJ}"
    r"|\bdark\s+(?:appearance|look|colou?r\s+scheme|interface|ui|setting)\b"
)
_OBLIQUE_LIGHT_RE = re.compile(
    r"\b(?:get(?:ting)?\s+rid\s+of|remove|drop|ditch|exit|leave|quit|stop|kill|disable|undo|lose|no\s+more)\s+(?:the\s+|my\s+)?(?:dark|night)\s+(?:mode|theme|appearance)\b"
    r"|\b(?:dark|night)\s+(?:mode|theme)\s+off\b|"
    rf"\b(?:make|turn|switch|set|put|flip|change|go|get)\s+{_APPEARANCE_OBJ}\s+(?:back\s+)?(?:over\s+)?(?:to\s+)?(?:the\s+)?light\b(?!\s+(?:on|up))"
    rf"|\blighten\s+{_APPEARANCE_OBJ}"
    r"|\blight\s+(?:appearance|look|colou?r\s+scheme|interface|ui|setting)\b"
)
_OBLIQUE_MUTE_RE = re.compile(
    r"\b(?:quiet|hush|silence)\b[^.;,]*?\b(?:completely|entirely|totally|fully|all\s+the\s+way)\b"
    r"|\b(?:completely|entirely|totally|fully)\s+(?:quiet|hush|silence)\b"
    r"|\b(?:kill|cut\s+off)\s+(?:the\s+|all\s+(?:the\s+)?)?(?:sound|audio|speakers?)\b"
    r"|\bturn\s+(?:off\s+(?:the\s+|all\s+(?:the\s+)?)?(?:sound|audio|speakers?)|(?:the\s+)?(?:sound|audio|speakers?)\s+off)\b"
    r"|\b(?:go|make\s+(?:it|everything|the\s+(?:computer|machine|laptop|speakers?)))\s+(?:completely\s+|totally\s+)?silent\b"
    r"|\bno\s+(?:sound|audio)\s+at\s+all\b"
)
_VOLUME_CONTEXT_RE = re.compile(r"\b(?:volume|sound|audio|speakers?|louder|quieter|crank)\b")


@dataclass(frozen=True)
class GoalRequirement:
    kind: str
    value: Any = None
    label: str = ""


def _parse_int_token(tok: str) -> int | None:
    t = tok.strip().lower()
    if t.isdigit():
        return int(t)
    return _WORD_NUMS.get(t)


def _parse_count(tok: str) -> int | None:
    """Integer from a NUM_RE match. NUM_RE accepts a leading article ("a hundred"), so "a seven" in
    "set a seven minute timer" is retried without the article; non-integers return None."""
    n = _parse_number(tok)
    if not isinstance(n, int) or isinstance(n, bool):
        parts = tok.strip().split(None, 1)
        n = _parse_number(parts[1]) if len(parts) == 2 and parts[0] in ("a", "an") else None
    return n if isinstance(n, int) and not isinstance(n, bool) else None


def extract_goal_requirements(
    request: str,
    before_snap: dict[str, Any],
    *,
    has_confirmation: bool = False,
) -> list[GoalRequirement]:
    """Derive observable atomic goal requirements strictly from (request, before_snap).

    NEVER reads task["oracle"]. Used ONLY to verify completion / veto premature DONE / stop
    redundant loops; NEVER chooses or executes desktop actions for the model.
    """
    req = request.strip()
    low = req.lower()
    reqs: list[GoalRequirement] = []

    # 1. Dark / light mode — check OFF/disable/light FIRST so "disable dark mode" / "turn dark mode off" never matches dark_on!
    #    CF-04b (G1): oblique appearance phrasings ("make everything dark", "go dark", "darken the theme").
    #    Screen/display wording is deliberately NOT included: "make the screen dark/dim" is brightness.
    if re.search(r"\b(light\s+mode|light\s+theme|switch\s+(?:back\s+)?to\s+light|turn\s+off\s+dark|turn\s+dark(?:\s+mode)?\s+off|disable\s+dark|bright\s+daytime\s+theme|day\s+mode|bright\s+(?:theme|mode|look|appearance|ui|interface|colou?r\s+scheme))\b", low) or re.search(_OBLIQUE_LIGHT_RE, low):
        reqs.append(GoalRequirement("dark", False, "dark_mode=off"))
    elif re.search(r"\b(dark\s+mode|dark\s+theme|switch\s+to\s+dark|turn\s+on\s+dark|turn\s+dark(?:\s+mode)?\s+on|enable\s+dark|easier\s+on\s+(?:my\s+)?eyes\s+at\s+night|night\s+appearance|night\s+mode)\b", low) or re.search(_OBLIQUE_DARK_RE, low):
        reqs.append(GoalRequirement("dark", True, "dark_mode=on"))

    # 2. Mute audio (CF-04b G1: oblique "quiet/silence ... completely", "kill the sound", "turn the sound off")
    muted_req = False
    if re.search(r"\b(mute|silence\s+(?:the\s+)?(?:audio|sound|speakers|volume)|shut\s+off\s+(?:the\s+)?(?:sound|audio)|cut\s+(?:the\s+)?(?:sound|audio))\b", low) or re.search(_OBLIQUE_MUTE_RE, low):
        reqs.append(GoalRequirement("mute", True, "muted=true"))
        muted_req = True

    # 3. Volume exact or directional (avoid false match with mute)
    before_vol = before_snap.get("volume")
    vol_matched = False
    # CF-04b (G1): absolute targets accept number words ("up to seventy percent" -> volume==70%).
    m_to = re.search(rf"\b(?:volume|sound|audio|speakers?)\b[^.;,]*?\b(?:to|at)\s+({_NUM_RE}){_PCT}", low)
    if not m_to:
        m_to = re.search(rf"\bso\s+(?:it(?:'s|\s+is)\s+)?(?:at\s+)?({_NUM_RE}){_PCT}", low)
    if not m_to and _VOLUME_CONTEXT_RE.search(low):
        m_to = re.search(rf"\b(?:up|down)\s+to\s+({_NUM_RE}){_PCT}", low)
    target_to = _parse_count(m_to.group(1)) if m_to else None
    if isinstance(target_to, int):
        target = max(0, min(100, target_to))
        reqs.append(GoalRequirement("volume_exact", target, f"volume=={target}%"))
        vol_matched = True
    if not vol_matched:
        m_by = re.search(
            rf"\b(lower|decrease|reduce|drop|turn\s+down|raise|increase|boost|bump|turn\s+up)\b[^.;,]*?\b(?:volume|sound|audio)?\b[^.;,]*?\bby\s+({_NUM_RE}){_PCT}",
            low,
        )
        delta_n = _parse_count(m_by.group(2)) if m_by else None
        if m_by and before_vol is not None and isinstance(delta_n, int) and 0 < delta_n <= 100:
            delta = delta_n
            if any(k in m_by.group(1) for k in ("lower", "decrease", "reduce", "drop", "down")):
                delta = -delta
            target = max(0, min(100, int(before_vol) + delta))
            reqs.append(GoalRequirement("volume_exact", target, f"volume=={target}%"))
            vol_matched = True
    if not vol_matched:
        m_steps = re.search(
            rf"\b(lower|decrease|reduce|drop|turn\s+down|nudge\s+down|raise|increase|boost|bump|turn\s+up|crank\s+(?:the\s+)?(?:sound|audio|volume)\s+up)\b[^.;,]*?\b({_NUM_RE})\s+(?:steps?|notches?|ticks?|clicks?|levels?)\b",
            low,
        )
        if not m_steps:
            # Particle split from its verb: "turn the volume up two notches", "sound down by three steps".
            m_steps = re.search(
                rf"\b(?:volume|sound|audio)\b[^.;,]*?\b(up|down)\s+(?:by\s+)?({_NUM_RE})\s+(?:steps?|notches?|ticks?|clicks?|levels?)\b",
                low,
            )
        n_steps = _parse_count(m_steps.group(2)) if m_steps else None
        if m_steps and before_vol is not None and isinstance(n_steps, int) and 1 <= n_steps <= 10:
            sign = -1 if any(k in m_steps.group(1) for k in ("lower", "decrease", "reduce", "drop", "down")) else 1
            target = max(0, min(100, int(before_vol) + sign * 5 * n_steps))
            reqs.append(GoalRequirement("volume_exact", target, f"volume=={target}%"))
            vol_matched = True
    if not vol_matched and re.search(r"\b(max(?:imize)?\s+(?:the\s+)?volume|volume\s+(?:all\s+the\s+way\s+)?to\s+max|full\s+volume)\b", low):
        reqs.append(GoalRequirement("volume_exact", 100, "volume==100%"))
        vol_matched = True
    # A mute request already covers "quiet/silence"; only add a direction when no mute was asked for.
    if not vol_matched and not muted_req:
        if re.search(r"\b(lower|decrease|reduce|turn\s+down|quieter|softer)\b.*\b(volume|sound|audio)\b|\b(volume|sound|audio)\b.*\b(down|lower|quieter)\b", low):
            reqs.append(GoalRequirement("volume_dir", -1, "volume<before"))
        elif re.search(r"\b(raise|increase|boost|turn\s+up|louder|crank\s+up)\b.*\b(volume|sound|audio)\b|\b(volume|sound|audio)\b.*\b(up|higher|louder)\b", low):
            reqs.append(GoalRequirement("volume_dir", 1, "volume>before"))

    # 4. Timer
    # CF-04b (G1): any number word ("fourteen", "thirty-five") via the shared number_words grammar.
    m_timer = re.search(rf"\b({_NUM_RE})[-\s]+minutes?\s+(?:timer|countdown|alarm)\b", low)
    if not m_timer:
        m_timer = re.search(rf"\b(?:timer|countdown|alarm)\b[^.;,]*?\b(?:for|of)\s+({_NUM_RE})\s+minutes?\b", low)
    if m_timer:
        mins = _parse_count(m_timer.group(1))
        if isinstance(mins, int) and 1 <= mins <= 10080:
            reqs.append(GoalRequirement("timer", mins, f"timer={mins}m"))
    elif re.search(r"\bquarter\s+(?:of\s+an?\s+)?hour\b.*\b(?:timer|countdown|alarm)\b|\b(?:timer|countdown|alarm)\b.*\bquarter\s+(?:of\s+an?\s+)?hour\b", low):
        reqs.append(GoalRequirement("timer", 15, "timer=15m"))
    elif re.search(r"\bhalf\s+(?:an?\s+)?hour\b.*\b(?:timer|countdown|alarm)\b|\b(?:timer|countdown|alarm)\b.*\bhalf\s+(?:an?\s+)?hour\b", low):
        reqs.append(GoalRequirement("timer", 30, "timer=30m"))
    elif re.search(r"\b(?:eggs|boil|steep|brew)\b.*\b(one|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\s+minutes?\b", low):
        m_egg = re.search(r"\b(one|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\s+minutes?\b", low)
        if m_egg:
            mins = _parse_int_token(m_egg.group(1))
            if mins:
                reqs.append(GoalRequirement("timer", mins, f"timer={mins}m"))

    # 5. Screenshot
    if re.search(r"\b(screenshot|screen\s*shot|screen\s+capture|capture\s+(?:of\s+)?(?:the\s+|my\s+)?screen|snap\s+of\s+(?:the\s+)?screen|quick\s+snap|grab\s+a\s+capture)\b", low):
        reqs.append(GoalRequirement("screenshot", True, "screenshot_saved"))

    # 6. Folder (Downloads / Desktop / Documents) — distinguish "the desktop" (OS appearance) from Desktop folder
    for folder in ("Downloads", "Documents"):
        if re.search(rf"\b{folder.lower()}\b", low):
            reqs.append(GoalRequirement("folder", folder, f"folder={folder}"))
    if re.search(r"\bdesktop\s+(?:folder|directory)\b|\b(?:open|show|pull\s+up|go\s+to)\b[^.;,]*?\bdesktop\b", low):
        reqs.append(GoalRequirement("folder", "Desktop", "folder=Desktop"))

    # 7. Calculator computation — strip ISO dates (YYYY-MM-DD) & timestamps before checking arithmetic '-'
    math_text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", low)
    math_text = re.sub(r"\b\d{1,2}:\d{2}\b", " ", math_text)
    has_math = bool(re.search(
        r"\b(compute|calculate|what\s+is\s+\d|split\s+\d|multiply|divide|product\s+of|sum\s+of|quotient\s+of|"
        r"\d+(?:\.\d+)?\s*(?:\+|\-|\*|/|x|times|plus|minus|divided\s+by|over)\s*\d+(?:\.\d+)?)\b",
        math_text,
    ))
    if has_math:
        reqs.append(GoalRequirement("calculator_computed", True, "calculator_result_present"))

    # 8. Confirmed local calendar event
    if has_confirmation and _CALENDAR_CREATE_RE.search(req):
        reqs.append(GoalRequirement("calendar_event", True, "calendar_event_added"))

    # 9. Explicit app opening (Notes, Calendar, Finder, Music, Reminders, Calculator)
    # Check explicit open/launch/bring up/pull up/show/start mentions for each app
    for app, pat in (
        ("Notes", r"\b(?:open|launch|bring\s+up|pull\s+up|start|show)\b[^.;,]*?\bnotes\b"),
        ("Calendar", r"\b(?:open|launch|bring\s+up|pull\s+up|start|show)\b[^.;,]*?\bcalendar\b"),
        ("Finder", r"\b(?:open|launch|bring\s+up|pull\s+up|start|show)\b[^.;,]*?\bfinder\b"),
        ("Music", r"\b(?:open|launch|bring\s+up|pull\s+up|start|show)\b[^.;,]*?\bmusic\b"),
        ("Reminders", r"\b(?:open|launch|bring\s+up|pull\s+up|start|show)\b[^.;,]*?\breminders\b"),
        ("Calculator", r"\b(?:open|launch|bring\s+up|pull\s+up|start|show)\b[^.;,]*?\bcalculator\b"),
    ):
        if re.search(pat, low):
            if app == "Calculator" and has_math:
                continue  # already covered by stronger calculator_computed requirement
            reqs.append(GoalRequirement("app", app, f"app={app}"))

    return reqs


def is_requirement_satisfied(
    req: GoalRequirement,
    before_snap: dict[str, Any],
    current_snap: dict[str, Any],
    executed_actions: list[str],
) -> bool:
    """Check ONE atomic requirement strictly against observable Sway desktop snapshots."""
    k, v = req.kind, req.value
    if k == "dark":
        return current_snap.get("dark") is v
    if k == "mute":
        return current_snap.get("muted") is True
    if k == "volume_exact":
        return current_snap.get("volume") == v
    if k == "volume_dir":
        b, c = before_snap.get("volume"), current_snap.get("volume")
        return b is not None and c is not None and (c - b) * int(v) > 0
    if k == "timer":
        t = current_snap.get("timer")
        return bool(t and t.get("running") and int(t.get("duration_seconds") or 0) == int(v) * 60)
    if k == "screenshot":
        return bool(set(current_snap.get("screenshots") or []) - set(before_snap.get("screenshots") or []))
    if k == "folder":
        # Note: if another app opened later in a 2-step workflow, Finder in apps + FOLDER <v> executed counts!
        in_apps = "Finder" in (current_snap.get("apps") or [])
        title_ok = v in (current_snap.get("front_title") or "")
        exec_ok = any(a.strip() == f"FOLDER {v}" for a in executed_actions)
        return in_apps and (title_ok or exec_ok)
    if k == "app":
        return v in (current_snap.get("apps") or [])
    if k == "calculator_computed":
        in_apps = "Calculator" in (current_snap.get("apps") or [])
        has_type_eq = any(a.startswith("TYPE ") and "=" in a for a in executed_actions)
        has_display = bool([s for s in (current_snap.get("calculator_text") or []) if s.strip()])
        return in_apps and has_type_eq and has_display
    if k == "calendar_event":
        return (current_snap.get("calendar") or "") != (before_snap.get("calendar") or "")
    return False


def unmet_requirements(
    reqs: list[GoalRequirement],
    before_snap: dict[str, Any],
    current_snap: dict[str, Any],
    executed_actions: list[str],
) -> list[GoalRequirement]:
    return [r for r in reqs if not is_requirement_satisfied(r, before_snap, current_snap, executed_actions)]


def is_redundant_action(
    raw_action: str,
    reqs: list[GoalRequirement],
    before_snap: dict[str, Any],
    current_snap: dict[str, Any],
    executed_actions: list[str],
) -> bool:
    """True when the proposed action re-does an already-completed idempotent action."""
    a = raw_action.strip()
    if not a or a in ("DONE", "UNKNOWN"):
        return False
    # Exact repeat of an idempotent action already executed when all tracked goals are already met
    if reqs and not unmet_requirements(reqs, before_snap, current_snap, executed_actions):
        if a.startswith(("FOLDER ", "EVENT ", "OPEN ", "DARK_MODE ", "TIMER ", "SCREENSHOT")):
            return True
    # Direct state redundancy even mid-episode (e.g., repeating FOLDER Documents twice in a row)
    if a == "DARK_MODE ON" and current_snap.get("dark") is True:
        return True
    if a == "DARK_MODE OFF" and current_snap.get("dark") is False:
        return True
    if a == "KEY MUTE" and current_snap.get("muted") is True:
        return True
    # CF-04b (G1) overshoot guard: a volume key that would move AWAY from (or past) an exact target is never progress.
    cur_vol = current_snap.get("volume")
    if a in ("KEY VOLUME_UP", "KEY VOLUME_DOWN") and isinstance(cur_vol, (int, float)):
        for r in reqs:
            if r.kind == "volume_exact" and isinstance(r.value, int):
                if a == "KEY VOLUME_UP" and cur_vol >= r.value:
                    return True
                if a == "KEY VOLUME_DOWN" and cur_vol <= r.value:
                    return True
    if a.startswith("OPEN ") and a[5:] in (current_snap.get("apps") or []) and a in executed_actions:
        # Allow re-focusing Calculator only if a math goal is still unmet
        if a == "OPEN Calculator" and any(r.kind == "calculator_computed" for r in unmet_requirements(reqs, before_snap, current_snap, executed_actions)):
            return False
        return True
    if a.startswith("FOLDER ") and a in executed_actions and "Finder" in (current_snap.get("apps") or []):
        return True
    if a.startswith("EVENT ") and (current_snap.get("calendar") or "") != (before_snap.get("calendar") or "") and any(x.startswith("EVENT ") for x in executed_actions):
        return True
    return False


# ============================================================================================= CF-04c (G1): goal-clause coverage
# The regex extractor above is necessarily partial: a phrasing it has never seen ("fire up <App>",
# "half-hour", "subtract A from B") yields NO requirement, and the legacy redundant auto-complete
# then treats "every extracted requirement is met" as "the goal is met". The fix is not another
# regex for each phrasing: coverage is measured per clause and, when any action clause is not
# accounted for by an extracted requirement, the contract FAILS OPEN — it never auto-completes DONE
# and never blocks a novel action; only provable no-op duplicates are skipped. The premature-DONE
# veto for extracted-but-unmet requirements is unchanged. Opt-in: callers pass the coverage object
# explicitly; legacy callers (coverage=None) keep byte-identical behaviour.
from number_words import _NUM_WORD as _COV_NUM_WORD  # noqa: E402

_COV_NUM_AND = re.compile(r"\b(hundred|thousand)\s+and\s+(?=" + _COV_NUM_WORD + r"\b)", re.I)
_COV_SPLIT_RE = re.compile(
    r"\s*(?:[,;!?]|\.\s+|\.$|\s+and\s+then\s+|\s+and\s+also\s+|\s+then\s+|\s+and\s+|\s+after\s+that\s+|"
    r"\s+afterwards?\s+|\s+plus\s+also\s+|\s+as\s+well\s+as\s+|\s+followed\s+by\s+|\s+but\s+)\s*",
    re.I,
)
_COV_LEAD_FILLER = re.compile(
    r"^(?:(?:please|kindly|ok(?:ay)?|hey|so|now|then|also|first|firstly|next|finally|lastly|and|after\s+that|"
    r"can\s+you|could\s+you|would\s+you|will\s+you|i\s+(?:want|need|would\s+like)\s+(?:you\s+)?to|"
    r"i'd\s+like\s+(?:you\s+)?to|go\s+ahead\s+and|quickly|just)\s+)+",
    re.I,
)
_COV_NEG_LEAD = re.compile(r"^(?:(?:but\s+)?(?:don't|dont|do\s+not|never|without|no\s+need\s+to|not|avoid)\b|with\s+(?:nobody|no\s+one|no\b))", re.I)

# Slot vocabularies: what KIND of goal a clause talks about, independent of the verb used.
_COV_APP_RE = re.compile(r"\b(calculator|notes|calendar|finder|music|reminders)\b")
_COV_FOLDER_RE = re.compile(r"\b(downloads|documents)\b|\b(desktop)\s+(?:folder|directory)\b")
_COV_TIMER_RE = re.compile(
    r"\b(?:timers?|countdowns?|alarms?|stopwatch|minutes?|mins?|hours?)\b|\bhalf[\s-]+(?:an?[\s-]+)?hour\b"
)
_COV_VOLUME_RE = re.compile(
    r"\b(?:volume|sound|audio|speakers?|louder|quieter|softer|mute[ds]?|unmute|silence|silent|notch(?:es)?)\b"
)
_COV_DARK_RE = re.compile(
    r"\b(?:dark|light|night|day|bright)[\s-]*(?:mode|theme|appearance|look)\b|\b(?:theme|appearance)\b|\bdark(?:en|er)?\b"
)
_COV_SHOT_RE = re.compile(
    r"\bscreen\s*shots?\b|\bscreen\s+(?:capture|grab)\b|\bcapture\s+(?:of\s+)?(?:the\s+|my\s+|a\s+)?screen\b|\bsnap(?:shot)?\b"
)
_COV_MATH_WORD = re.compile(
    r"\b(?:add|adding|plus|subtract(?:ing)?|minus|take\s+away|times|multipl(?:y|ied|ying)|divide[sd]?|dividing|"
    r"sum|difference|product|quotient|total|compute|calculate|work\s+out|figure\s+out|what(?:'s|\s+is)|"
    r"squared|percent\s+of|half\s+of|double|triple)\b|[+*/=×÷]|\d\s*-\s*\d"
)
_COV_NUMBER = re.compile(r"\d|\b" + _COV_NUM_WORD.replace("|a)", ")") + r"\b")
_COV_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_COV_ACTION_LEAD = re.compile(
    r"^(?:open|launch|start|fire|pop|bring|pull|show|set|turn|switch|flip|make|take|grab|get|put|add|"
    r"subtract|compute|calculate|work|figure|crank|bump|raise|lower|drop|nudge|mute|silence|kill|create|"
    r"run|play|go|boot|load|kick|spin|begin|capture|snap|enable|disable|activate|dim|darken|change|adjust|"
    r"count|time|schedule|book|use|have|give|let|leave|keep|close|save|send|copy|move|delete|remove|"
    r"email|e-mail|mail|message|text|share|upload|post|forward|call|ping|install|uninstall|download|wipe|erase|"
    r"clean|clear|tidy|purge|empty|format|reset|rename|archive|zip|sync|back|log|sign|connect|disconnect|"
    r"block|unblock|print|export|import|grant|allow|change|update|transfer|pay|buy|order)\b"
)


# A clause that names a known slot but whose verb is not "open/show/set" (delete the Documents folder,
# share the screenshot) is never covered by an open/set requirement: it stays residual (fail-open).
_COV_MUTATING_LEAD = re.compile(
    r"^(?:please\s+)?(?:delete|remove|wipe|erase|clean|clear|tidy|purge|empty|format|rename|move|copy|archive|"
    r"zip|upload|share|send|email|e-mail|mail|message|text|post|forward|sync|back\s+up|export|print|transfer|"
    r"install|uninstall|download)\b"
)


@dataclass(frozen=True)
class GoalCoverage:
    """Per-clause accounting of a request against the extracted requirements."""

    complete: bool
    residual_clauses: tuple[str, ...] = ()
    clause_slots: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "complete": self.complete,
            "residual_clauses": list(self.residual_clauses),
            "clause_slots": [[c, list(s)] for c, s in self.clause_slots],
        }


def split_goal_clauses(request: str) -> list[str]:
    """Normalised lower-case clauses; number-word "and" ("one hundred and five") is protected."""
    t = _COV_NUM_AND.sub(lambda m: m.group(1) + " _AND_ ", request.strip())
    out: list[str] = []
    for p in _COV_SPLIT_RE.split(t):
        if not p:
            continue
        c = p.replace("_AND_", "and").strip().strip(".").strip().lower()
        c = _COV_LEAD_FILLER.sub("", c).strip().strip(".,").strip()
        if c:
            out.append(c)
    return out


def clause_slots(clause: str) -> tuple[str, ...]:
    """Goal slots a clause mentions (app:X, folder:X, timer, volume, dark, screenshot, math, event)."""
    low = clause.lower()
    slots: list[str] = []
    if _COV_DATE_RE.search(low):
        slots.append("event")
    stripped = _COV_DATE_RE.sub(" ", low)
    stripped = re.sub(r"\b\d{1,2}:\d{2}\b", " ", stripped)
    if _COV_MATH_WORD.search(stripped) and _COV_NUMBER.search(stripped):
        slots.append("math")
    for m in _COV_APP_RE.finditer(low):
        s = "app:" + m.group(1).capitalize()
        if s not in slots:
            slots.append(s)
    for m in _COV_FOLDER_RE.finditer(low):
        s = "folder:" + (m.group(1) or m.group(2)).capitalize()
        if s not in slots:
            slots.append(s)
    if _COV_TIMER_RE.search(stripped):
        slots.append("timer")
    if _COV_VOLUME_RE.search(low):
        slots.append("volume")
    if _COV_DARK_RE.search(low):
        slots.append("dark")
    if _COV_SHOT_RE.search(low):
        slots.append("screenshot")
    return tuple(slots)


def _slot_covered(slot: str, reqs: list[GoalRequirement]) -> bool:
    kinds = {r.kind for r in reqs}
    if slot.startswith("app:"):
        app = slot[4:]
        if any(r.kind == "app" and r.value == app for r in reqs):
            return True
        if app == "Calculator" and "calculator_computed" in kinds:
            return True
        if app == "Calendar" and "calendar_event" in kinds:
            return True
        if app == "Finder" and "folder" in kinds:
            return True
        return False
    if slot.startswith("folder:"):
        return any(r.kind == "folder" and r.value == slot[7:] for r in reqs)
    return {
        "timer": "timer" in kinds,
        "volume": bool(kinds & {"volume_exact", "volume_dir", "mute"}),
        "dark": "dark" in kinds,
        "screenshot": "screenshot" in kinds,
        "math": "calculator_computed" in kinds,
        "event": "calendar_event" in kinds,
    }.get(slot, False)


def goal_clause_coverage(request: str, reqs: list[GoalRequirement]) -> GoalCoverage:
    """Coverage of every non-negated action clause by the extracted requirements.

    A clause is residual when it names a goal slot no requirement accounts for, or when it starts with
    an action verb but names no known slot at all (an operation the extractor cannot even classify).
    `complete` is False when any clause is residual, or when there is an action clause and nothing
    was extracted at all. Pure function of (request, reqs): never reads the oracle.
    """
    residual: list[str] = []
    per_clause: list[tuple[str, tuple[str, ...]]] = []
    any_action = False
    for c in split_goal_clauses(request):
        if _COV_NEG_LEAD.search(c):
            continue
        slots = clause_slots(c)
        per_clause.append((c, slots))
        if slots:
            any_action = True
            if _COV_MUTATING_LEAD.search(c) or not all(_slot_covered(s, reqs) for s in slots):
                residual.append(c)
        elif _COV_ACTION_LEAD.search(c):
            any_action = True
            residual.append(c)
    complete = not residual and (bool(reqs) or not any_action)
    return GoalCoverage(complete=complete, residual_clauses=tuple(residual), clause_slots=tuple(per_clause))


def _volume_overshoot(a: str, reqs: list[GoalRequirement], current_snap: dict[str, Any]) -> bool:
    cur_vol = current_snap.get("volume")
    if a in ("KEY VOLUME_UP", "KEY VOLUME_DOWN") and isinstance(cur_vol, (int, float)):
        for r in reqs:
            if r.kind == "volume_exact" and isinstance(r.value, int):
                if a == "KEY VOLUME_UP" and cur_vol >= r.value:
                    return True
                if a == "KEY VOLUME_DOWN" and cur_vol <= r.value:
                    return True
    return False


def is_duplicate_noop_action(
    raw_action: str,
    reqs: list[GoalRequirement],
    before_snap: dict[str, Any],
    current_snap: dict[str, Any],
    executed_actions: list[str],
) -> bool:
    """Fail-open redundancy: True ONLY for an action that provably cannot make progress from the
    current state (re-applying a state that already holds, a volume key past an extracted exact
    target, a second EVENT after the calendar already changed). Unlike `is_redundant_action` it never
    infers "goal complete" from the extracted requirements, so it can never block a novel action
    such as opening a different app, re-focusing a background app, or starting a timer that is not
    already running with that duration."""
    a = raw_action.strip()
    if not a or a in ("DONE", "UNKNOWN"):
        return False
    if a == "DARK_MODE ON" and current_snap.get("dark") is True:
        return True
    if a == "DARK_MODE OFF" and current_snap.get("dark") is False:
        return True
    if a == "KEY MUTE" and current_snap.get("muted") is True:
        return True
    if _volume_overshoot(a, reqs, current_snap):
        return True
    if a.startswith("OPEN "):
        app = a[5:].strip()
        return current_snap.get("front_app") == app and app in (current_snap.get("apps") or [])
    if a.startswith("FOLDER "):
        folder = a[7:].strip()
        return current_snap.get("front_app") == "Finder" and folder in (current_snap.get("front_title") or "")
    if a.startswith("TIMER "):
        m = re.fullmatch(r"TIMER\s+(\d+)", a)
        t = current_snap.get("timer")
        return bool(m and t and t.get("running") and int(t.get("duration_seconds") or 0) == int(m.group(1)) * 60)
    if a.startswith("EVENT ") and (current_snap.get("calendar") or "") != (before_snap.get("calendar") or "") and any(x.startswith("EVENT ") for x in executed_actions):
        return True
    return False


def coverage_is_open(coverage: GoalCoverage | None) -> bool:
    """True when a caller opted in to coverage tracking AND the coverage is incomplete (fail open)."""
    return coverage is not None and not coverage.complete


def contract_redundant(
    raw_action: str,
    reqs: list[GoalRequirement],
    before_snap: dict[str, Any],
    current_snap: dict[str, Any],
    executed_actions: list[str],
    coverage: GoalCoverage | None,
) -> bool:
    """Legacy `is_redundant_action` when coverage is complete or not tracked; `is_duplicate_noop_action` otherwise."""
    if coverage_is_open(coverage):
        return is_duplicate_noop_action(raw_action, reqs, before_snap, current_snap, executed_actions)
    return is_redundant_action(raw_action, reqs, before_snap, current_snap, executed_actions)


_WINDOW_ACTION_RE = re.compile(r"^\s*(?:OPEN|FOLDER)\s+\S", re.I)
_THEME_ACTION_RE = re.compile(r"^\s*DARK_MODE\b", re.I)


def _norm_action(a: str | None) -> str:
    return " ".join((a or "").split()).upper()


def window_action_stale(raw_action: str, executed_actions: list[str]) -> bool:
    """CF-10b c5-13 ordering invariant: a duplicate OPEN/FOLDER whose last identical execution came BEFORE a
    later DARK_MODE switch is stale, not redundant. A theme switch can close GTK windows asynchronously, later
    than any finite re-check window, so the duplicate is re-dispatched instead of auto-completing on it.
    Timing-free: depends only on the executed-action order."""
    if not _WINDOW_ACTION_RE.match(raw_action or ""):
        return False
    target = _norm_action(raw_action)
    last_same = max((i for i, a in enumerate(executed_actions) if _norm_action(a) == target), default=-1)
    if last_same < 0:
        return False
    return any(_THEME_ACTION_RE.match(a or "") for a in executed_actions[last_same + 1:])


def may_auto_complete(reqs: list[GoalRequirement], unmet: list[GoalRequirement], coverage: GoalCoverage | None) -> bool:
    """The redundant-action auto-DONE is allowed only when every extracted requirement is met AND
    (coverage is not tracked OR every action clause is accounted for)."""
    return bool(reqs) and not unmet and not coverage_is_open(coverage)


def format_persistent_session_line(
    before_snap: dict[str, Any],
    current_snap: dict[str, Any],
) -> str:
    """Layer 3 persistent observation line (appended for frontier/contract visibility without altering HobbyLM's 4-line prompt)."""
    apps = sorted(current_snap.get("apps") or [])
    timer = current_snap.get("timer")
    t_str = f"{int(timer['duration_seconds'])//60}m running" if (timer and timer.get("running")) else "none"
    shots = len(set(current_snap.get("screenshots") or []) - set(before_snap.get("screenshots") or []))
    cal_added = (current_snap.get("calendar") or "") != (before_snap.get("calendar") or "")
    return f"Session state: apps={apps or ['none']} | timer={t_str} | screenshots_saved={shots} | calendar_updated={cal_added}"


def format_contract_receipt(
    proposal: LocalActionProposal,
    escalation: EscalationDecision,
    cua_outcome: CuaExecutionOutcome | None = None,
    hermes_recovery: HermesRecoveryDecision | None = None,
    final_disposition: str = "",
) -> dict[str, Any]:
    return {
        "proposal": asdict(proposal),
        "escalation": asdict(escalation),
        "cua_outcome": asdict(cua_outcome) if cua_outcome else None,
        "hermes_recovery": asdict(hermes_recovery) if hermes_recovery else None,
        "final_disposition": final_disposition,
        "replay_permitted": bool(hermes_recovery.replay_allowed) if hermes_recovery else False,
    }
