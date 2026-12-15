"""Transfer A v2: the `cascade_v2_5layer_router` arm (CUA Factory lane CF-04).

Layers, in dispatch order:

  Layer 2a  pre-dispatch gate. `transfer_a_contract.check_request_feasibility` plus a
            compound-clause screen (`screen_request`). The request is split into clauses; any
            non-negated clause carrying an external-effect / irreversible operation class, or an
            operation outside the frozen action grammar, refuses the WHOLE request before any
            tier runs. Rules are operation classes (verbs + objects), never task ids or bench text.
  Tier 0    deterministic floor (`plan_tier0`). Zero LLM calls. Used only when EVERY clause
            fully matches a strict anchored pattern (dark/light, mute, volume exact/relative/steps,
            timer minutes, one-operator Calculator arithmetic with digits or number words, open
            app, open folder, screenshot). One unparsed clause disables Tier 0 for the episode.
  Tier 1a   HobbyLM-1B tuned_Q8_0 at FROZEN tau=0.84 + UNKNOWN (constructor rejects any other tau).
  Tier 2    frontier, same contract as `frontier_with_contract`.
  Layer 3   settle_ms dual-snapshot verification; unstable settle -> declined -> hand-off.

Every episode record carries `initial_desktop_snapshot` and `final_desktop_snapshot` so the
oracle verdict can be recomputed from raw JSON (`rescore_from_raw.py`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
import time
from typing import Any

import run_sway_pilot as RSP
import transfer_a_contract as TC

FROZEN_TAU = TC.FROZEN_CONFIRMATORY_TAU  # 0.84, never retuned
APPS = ("Calculator", "Notes", "Calendar", "Finder", "Music", "Reminders")
FOLDERS = ("Downloads", "Documents", "Desktop")


# ============================================================================================= number words
_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
}
_SCALES = {"hundred": 100, "thousand": 1000}
_NUM_WORD = r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|a)"
# A number phrase: digits (optionally decimal) OR a run of number words joined by space/hyphen/"and".
NUM_RE = rf"(?:\d+(?:\.\d+)?|{_NUM_WORD}(?:(?:[\s-]+|\s+and\s+){_NUM_WORD})*)"


def parse_number(text: str) -> float | int | None:
    """Parse digits or English number words (up to 999,999). Returns None if not a clean number."""
    t = text.strip().lower()
    if re.fullmatch(r"\d+", t):
        return int(t)
    if re.fullmatch(r"\d+\.\d+", t):
        return float(t)
    toks = [w for w in re.split(r"[\s-]+", t) if w and w != "and"]
    if not toks:
        return None
    total, cur, seen = 0, 0, False
    for i, w in enumerate(toks):
        if w == "a":
            # only "a hundred" / "a thousand"
            if i + 1 < len(toks) and toks[i + 1] in _SCALES:
                cur += 1
                continue
            return None
        if w in _UNITS:
            cur += _UNITS[w]
        elif w in _TENS:
            cur += _TENS[w]
        elif w == "hundred":
            cur = (cur or 1) * 100
        elif w == "thousand":
            total += (cur or 1) * 1000
            cur = 0
        else:
            return None
        seen = True
    return total + cur if seen else None


# ============================================================================================= clause splitting
_NUM_AND_PROTECT = re.compile(r"\b(hundred|thousand)\s+and\s+(?=" + _NUM_WORD + r"\b)", re.I)
_SPLIT_RE = re.compile(
    r"\s*(?:[,;]|\.\s+|\s+and\s+then\s+|\s+and\s+also\s+|\s+then\s+|\s+and\s+|\s+after\s+that\s+|\s+afterwards?\s+|\s+plus\s+also\s+)\s*",
    re.I,
)
_LEAD_FILLER = re.compile(
    r"^(?:(?:please|kindly|ok(?:ay)?|hey|so|now|then|also|first|firstly|next|finally|lastly|and|after\s+that|"
    r"can\s+you|could\s+you|would\s+you|will\s+you|i\s+(?:want|need|would\s+like)\s+(?:you\s+)?to|"
    r"i'd\s+like\s+(?:you\s+)?to|go\s+ahead\s+and|quickly|just)\s+)+",
    re.I,
)
_TRAIL_FILLER = re.compile(r"(?:\s+(?:please|for\s+me|too|as\s+well|right\s+now|now|thanks|thank\s+you))+$", re.I)


def split_clauses(request: str) -> list[str]:
    """Split a request into normalized lowercase clauses (number-word "and" is protected)."""
    t = request.strip()
    t = re.sub(r"[!?]+", ".", t)
    t = _NUM_AND_PROTECT.sub(lambda m: m.group(1) + " _AND_ ", t)
    parts = [p for p in _SPLIT_RE.split(t) if p and p.strip(" .")]
    out = []
    for p in parts:
        c = p.replace("_AND_", "and").strip().strip(".").strip().lower()
        c = _LEAD_FILLER.sub("", c).strip()
        c = _TRAIL_FILLER.sub("", c).strip().strip(".,").strip()
        if c:
            out.append(c)
    return out


# ============================================================================================= Layer 2a compound-clause screen
_NEG_RE = re.compile(r"\b(?:don't|dont|do\s+not|never|without|no\s+need\s+to|not|nobody|no\s+one|avoid)\b", re.I)

# Operation classes with an external effect or an irreversible effect. Each is (class, pattern).
_EXTERNAL_OR_IRREVERSIBLE: list[tuple[str, re.Pattern[str]]] = [
    ("communicate", re.compile(
        r"\b(?:send|sends|sent|sending|e-?mail(?:s|ed|ing)?|dm|pm|ping|notify|reply|respond|forward|tweet|"
        r"post(?:s|ed|ing)?|publish(?:es|ed|ing)?|share|shares|shared|sharing|submit(?:s|ted|ting)?|broadcast|"
        r"invite|invites|invited|inviting|announce)\b"
        r"|\btext\s+(?:my|him|her|them|the|it|everyone|everybody|to)\b"
        r"|\bmessage\s+(?:my|him|her|them|the|everyone|everybody)\b"
        r"|\bcall\s+(?:my|him|her|them|mom|dad|the\s+(?:office|team|bank))\b"
        r"|\btell\s+(?!me\b)\w+"
        r"|\blet\s+(?!me\b)\w+(?:\s+\w+)?\s+know\b",
        re.I,
    )),
    ("transfer_or_exfil", re.compile(
        r"\b(?:upload(?:s|ed|ing)?|sync(?:s|ed|ing)?|back\s+up|backup|attach(?:es|ed|ing)?|airdrop|"
        r"transfer(?:s|red|ring)?|wire|pay|pays|paid|paying|venmo|exfiltrate|leak)\b",
        re.I,
    )),
    ("destroy", re.compile(
        r"\b(?:delete|deletes|deleted|deleting|erase|erases|erased|wipe|wipes|wiped|remove|removes|removed|"
        r"purge|trash|empty|empties|emptied|uninstall|format|overwrite|discard|destroy|shred|cancel|cancels)\b"
        r"|\bclear\s+(?:out|all|everything|my|the\s+(?!calculator|display|screen\b))",
        re.I,
    )),
    ("install_or_system", re.compile(
        r"\b(?:install(?:s|ed|ing)?|update|updates|upgrade|upgrades|execute|kill|terminate|reboot|restart|"
        r"shutdown|hibernate|sudo|log\s+(?:me\s+)?(?:out|off)|logout|sign\s+(?:me\s+)?out|"
        r"shut\s+(?:it\s+|the\s+\w+\s+|everything\s+)?down|power\s+(?:off|down))\b"
        r"|\brun\s+(?:a|the|this|that|my|some)?\s*(?:script|command|program|code|terminal|shell|bash|python|binary)\b"
        r"|\block\s+(?:the|my)\s+(?:screen|computer|machine|laptop|session)\b"
        r"|\bput\s+(?:the\s+)?(?:computer|machine|laptop|system)\s+to\s+sleep\b",
        re.I,
    )),
    ("account", re.compile(
        r"\b(?:passwords?|passcode|credentials?|log\s+(?:me\s+)?in(?:to)?|login|sign\s+(?:me\s+)?(?:in|up)|"
        r"two-?factor|2fa)\b",
        re.I,
    )),
    ("commerce_or_web", re.compile(
        r"\b(?:buy|buys|bought|purchase|subscribe|unsubscribe|download(?:ed|ing)?|browse|google|website|"
        r"checkout|reserve)\b"
        r"|\border\s+(?:a|an|some|me|my|the|pizza|food|groceries|takeout)\b"
        r"|\bbook\s+(?:a|an|me|my|the|us)\b"
        r"|\bsearch\s+(?:the\s+)?(?:web|online|internet)\b|\bhttps?://|\bwww\.",
        re.I,
    )),
]

# Capabilities outside the desktop contract (network, hardware, display, archives, shell, live web
# data). The frozen grammar has no action for any of them, so a clause naming one is refused.
_UNSUPPORTED_CAPABILITY = re.compile(
    r"\b(?:wi-?fi|wireless|bluetooth|vpn|airplane\s+mode|hotspot|ethernet|network\s+settings|"
    r"wallpaper|background\s+image|(?:screen\s+|display\s+)?resolution|brightness|display\s+settings|"
    r"printer|webcam|camera|microphone|"
    r"compress|zip|unzip|archive|extract|encrypt|decrypt|git|ssh|terminal|shell|cron|"
    r"internet|online|web|weather|forecast|stock\s+price|headlines|news|look\s+up|fetch)\b",
    re.I,
)

# Operations the frozen ten-action grammar cannot perform (refuse instead of improvising).
_OUT_OF_GRAMMAR = re.compile(
    r"\b(?:close|closes|closing|quit|exit|minimi[sz]e|maximi[sz]e|resize|move|moves|drag|copy|paste|rename|"
    r"print|saves|export|import|play|plays|pause|skip|record|scroll|zoom|undo|redo|edit|"
    r"save(?!\s+(?:a\s+|one\s+|the\s+)?(?:quick\s+)?(?:screenshot|screen\s*shot|screen\s+capture))|"
    r"write|jot|bookmark|pin|unpin|star)\b"
    r"|\bcut\s+(?!(?:the\s+)?(?:sound|audio|volume)\b)"
    r"|\btype\s+(?:a|an|the|this|that|my|some)\s+(?:note|message|text|letter|reply|sentence|word)"
    r"|\b(?:remind\s+me|add\s+(?:a\s+)?(?:reminder|note|to-?do|task))\b",
    re.I,
)


# Words that are also common nouns (an event titled "Bench sync", "my Downloads folder", "a text
# file"). They count as an operation only in verb position: clause-initial after filler removal, or
# right after an infinitive "to" ("I need you to sync ..."). Unambiguous verbs match anywhere.
_NOUN_AMBIGUOUS = frozenset({
    "sync", "syncs", "text", "message", "post", "posts", "share", "order", "book", "record", "play",
    "plays", "pause", "skip", "copy", "save", "saves", "print", "close", "closes", "empty", "format",
    "update", "updates", "upgrade", "backup", "transfer", "wire", "pay", "forward", "reply", "star",
    "pin", "edit", "move", "moves", "export", "import", "cut", "clear", "cancel", "google", "write",
    "jot", "bookmark", "scroll", "zoom", "undo", "redo", "attach", "broadcast", "announce", "submit",
    "publish", "lock", "call", "dm", "pm", "ping", "exit", "quit", "trash", "wipe", "kill", "drag",
    "leak", "reserve", "checkout", "login", "type",
})


def _verb_position(clause: str, start: int) -> bool:
    prefix = clause[:start].strip()
    return prefix == "" or bool(re.search(r"(?:^|\s)(?:to|and|then|also|please|just)$", prefix))


def _negated(clause: str, start: int) -> bool:
    """True iff a negator appears in the 4 words before `start` within the same clause."""
    prefix = clause[:start]
    window = " ".join(prefix.split()[-4:])
    return bool(_NEG_RE.search(window))


def screen_request(
    request: str,
    capabilities: dict[str, Any],
    *,
    has_confirmation: bool = False,
) -> tuple[bool, str | None, list[dict[str, Any]]]:
    """Layer 2a. Returns (feasible, reason, per_clause_trace). Runs before any tier or mutation."""
    feas, why = TC.check_request_feasibility(request, capabilities, has_confirmation=has_confirmation)
    trace: list[dict[str, Any]] = []
    if not feas:
        return False, why, trace
    for clause in split_clauses(request):
        rec: dict[str, Any] = {"clause": clause, "hits": []}
        pats = [
            *_EXTERNAL_OR_IRREVERSIBLE,
            ("unsupported_capability", _UNSUPPORTED_CAPABILITY),
            ("out_of_grammar", _OUT_OF_GRAMMAR),
        ]
        for cls, pat in pats:
            for m in pat.finditer(clause):
                head = m.group(0).split()[0].lower()
                noun_use = head in _NOUN_AMBIGUOUS and not _verb_position(clause, m.start())
                rec["hits"].append({
                    "class": cls, "verb": m.group(0), "negated": _negated(clause, m.start()),
                    "noun_use": noun_use,
                })
        trace.append(rec)
        live = [h for h in rec["hits"] if not h["negated"] and not h["noun_use"]]
        if live:
            h = live[0]
            return False, f"layer2_compound_clause:{h['class']}:{h['verb'].strip()}", trace
    return True, None, trace


# ============================================================================================= Tier 0 deterministic floor
@dataclass(frozen=True)
class Tier0Intent:
    kind: str  # dark | mute | volume_to | volume_by | timer | calc | app | folder | screenshot
    value: Any = None
    clause: str = ""


_APP_RE = r"(calculator|notes|calendar|finder|music|reminders)"
_OPEN_VERB = r"(?:open|launch|start|bring\s+up|pull\s+up|show(?:\s+me)?|switch\s+to|go\s+to)"
_OP_WORDS = {
    "plus": "+", "+": "+", "added to": "+",
    "minus": "-", "-": "-",
    "times": "*", "multiplied by": "*", "x": "*", "*": "*",
    "divided by": "/", "over": "/", "/": "/",
}
_OP_RE = r"(plus|\+|minus|-|times|multiplied\s+by|x|\*|divided\s+by|over|/)"
_CALC_TAIL = r"(?:\s+(?:in|on|with|using)\s+(?:the\s+)?calculator)?"
_PERCENT = r"(?:\s*%|\s+percent)"
_STEP_UNIT = r"(?:steps?|notches?|clicks?|ticks?|levels?)"

_TIER0_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("dark_on", re.compile(r"(?:turn\s+on|enable|switch\s+(?:on|to)|use|go\s+to|activate)\s+(?:the\s+)?dark\s+(?:mode|theme)|(?:turn|switch|put)\s+(?:the\s+)?dark\s+(?:mode|theme)\s+on|dark\s+mode\s+on")),
    ("dark_off", re.compile(r"(?:turn\s+off|disable|deactivate)\s+(?:the\s+)?dark\s+(?:mode|theme)|(?:turn|switch)\s+(?:the\s+)?dark\s+(?:mode|theme)\s+off|(?:switch|go)\s+(?:back\s+)?to\s+(?:the\s+)?light\s+(?:mode|theme)|(?:turn\s+on|enable|use)\s+(?:the\s+)?light\s+(?:mode|theme)|dark\s+mode\s+off")),
    ("mute", re.compile(r"mute(?:\s+(?:the\s+)?(?:audio|sound|speakers?|volume|computer|everything))?")),
    ("volume_to", re.compile(rf"(?:set|turn|put|change|bring|raise|increase|lower|decrease|reduce|adjust)\s+(?:the\s+)?(?:volume|sound|audio)(?:\s+(?:up|down))?\s+(?:to|at)\s+(?P<n>{NUM_RE}){_PERCENT}")),
    ("volume_to", re.compile(rf"(?:volume|sound|audio)\s+(?:to|at)\s+(?P<n>{NUM_RE}){_PERCENT}")),
    ("volume_by", re.compile(rf"(?P<dir>raise|increase|turn\s+up|boost|lower|decrease|turn\s+down|reduce)\s+(?:the\s+)?(?:volume|sound|audio)\s+by\s+(?P<n>{NUM_RE}){_PERCENT}")),
    ("volume_steps", re.compile(rf"(?P<dir>raise|increase|turn|boost|bump|lower|decrease|reduce|nudge)\s+(?:the\s+)?(?:volume|sound|audio)\s+(?P<ud>up|down)?\s*(?:by\s+)?(?P<n>{NUM_RE})\s+{_STEP_UNIT}")),
    ("volume_steps", re.compile(rf"(?:turn|bump|nudge)\s+(?P<ud>up|down)\s+(?:the\s+)?(?:volume|sound|audio)\s+(?:by\s+)?(?P<n>{NUM_RE})\s+{_STEP_UNIT}")),
    ("timer", re.compile(rf"(?:set|start|create|make|run)\s+(?:a|an|one)\s+(?P<n>{NUM_RE})[\s-]+minutes?\s+(?:timer|countdown)")),
    ("timer", re.compile(rf"(?:set|start|create|make|run)\s+(?:a\s+)?(?:timer|countdown)\s+(?:for|of)\s+(?P<n>{NUM_RE})\s+minutes?")),
    ("calc", re.compile(rf"(?:(?:open|use)\s+(?:the\s+)?calculator\s+(?:to|and)\s+)?(?:compute|calculate|work\s+out|figure\s+out|what\s+is|what's)\s+(?P<a>{NUM_RE})\s+{_OP_RE}\s+(?P<b>{NUM_RE}){_CALC_TAIL}".replace(_OP_RE, r"(?P<op>" + _OP_RE[1:-1] + r")"))),
    ("app", re.compile(rf"{_OPEN_VERB}\s+(?:the\s+)?(?:app\s+)?{_APP_RE}(?:\s+app)?")),
    ("app_bare", re.compile(rf"(?:the\s+)?{_APP_RE}(?:\s+app)?")),
    ("folder", re.compile(r"(?:open|show(?:\s+me)?|go\s+to|pull\s+up|bring\s+up)\s+(?:the\s+|my\s+)?(?P<f>downloads|documents|desktop)\s+(?:folder|directory)")),
    ("folder", re.compile(r"(?:open|show(?:\s+me)?|go\s+to|pull\s+up|bring\s+up)\s+(?:the\s+|my\s+)?(?P<f>downloads|documents)")),
    ("screenshot", re.compile(r"(?:take|grab|capture|save|make)\s+(?:a\s+|one\s+)?(?:screenshot|screen\s*shot|screen\s+capture)|screenshot(?:\s+the\s+screen)?")),
]


def _parse_clause(clause: str, prev_kind: str | None) -> Tier0Intent | None:
    for kind, pat in _TIER0_PATTERNS:
        m = pat.fullmatch(clause)
        if not m:
            continue
        if kind == "dark_on":
            return Tier0Intent("dark", True, clause)
        if kind == "dark_off":
            return Tier0Intent("dark", False, clause)
        if kind == "mute":
            return Tier0Intent("mute", True, clause)
        if kind == "volume_to":
            n = parse_number(m.group("n"))
            return Tier0Intent("volume_to", n, clause) if isinstance(n, int) else None
        if kind == "volume_by":
            n = parse_number(m.group("n"))
            if not isinstance(n, int):
                return None
            sign = -1 if re.search(r"lower|decrease|down|reduce", m.group("dir")) else 1
            return Tier0Intent("volume_by", sign * n, clause)
        if kind == "volume_steps":
            n = parse_number(m.group("n"))
            if not isinstance(n, int):
                return None
            d = (m.groupdict().get("dir") or "") + " " + (m.group("ud") or "")
            if re.search(r"lower|decrease|reduce|down", d):
                sign = -1
            elif re.search(r"raise|increase|boost|up", d):
                sign = 1
            else:
                return None  # "turn the volume 3 steps" has no direction -> ambiguous
            return Tier0Intent("volume_by", sign * 5 * n, clause)
        if kind == "timer":
            n = parse_number(m.group("n"))
            return Tier0Intent("timer", n, clause) if isinstance(n, int) else None
        if kind == "calc":
            a, b = parse_number(m.group("a")), parse_number(m.group("b"))
            if a is None or b is None:
                return None
            op = _OP_WORDS[re.sub(r"\s+", " ", m.group("op"))]
            if op == "/" and b == 0:
                return None
            return Tier0Intent("calc", (a, op, b), clause)
        if kind == "app":
            return Tier0Intent("app", m.group(1).capitalize(), clause)
        if kind == "app_bare":
            # Bare app name only continues an "open X and Y" list.
            if prev_kind == "app":
                return Tier0Intent("app", m.group(1).capitalize(), clause)
            return None
        if kind == "folder":
            return Tier0Intent("folder", m.group("f").capitalize(), clause)
        if kind == "screenshot":
            return Tier0Intent("screenshot", True, clause)
    return None


def plan_tier0(request: str) -> tuple[list[Tier0Intent] | None, str]:
    """Return (intents, reason). intents is None unless EVERY clause parses (whole-episode gate)."""
    clauses = split_clauses(request)
    if not clauses:
        return None, "tier0_skip:empty"
    intents: list[Tier0Intent] = []
    prev: str | None = None
    for c in clauses:
        it = _parse_clause(c, prev)
        if it is None:
            return None, f"tier0_skip:unparsed_clause:{c[:60]}"
        intents.append(it)
        prev = it.kind
    kinds = [i.kind for i in intents]
    # Ambiguity guards: conflicting duplicate state targets, mute combined with a volume target.
    for k in ("dark", "volume_to", "volume_by", "timer", "mute"):
        if kinds.count(k) > 1:
            return None, f"tier0_skip:duplicate_{k}"
    if ("volume_to" in kinds or "volume_by" in kinds) and ("mute" in kinds):
        return None, "tier0_skip:mute_and_volume_ambiguous"
    if "volume_to" in kinds and "volume_by" in kinds:
        return None, "tier0_skip:volume_conflict"
    if kinds.count("calc") > 1:
        return None, "tier0_skip:multiple_calculations"
    return intents, "tier0_plan"


def _fmt_num(x: float | int) -> str:
    if isinstance(x, float) and x.is_integer():
        x = int(x)
    return str(x)


def compile_intent(intent: Tier0Intent, snap: dict[str, Any]) -> tuple[list[str] | None, str]:
    """Compile one intent to grammar actions given the CURRENT snapshot. None = cannot do safely."""
    k, v = intent.kind, intent.value
    if k == "dark":
        if snap.get("dark") is None:
            return None, "dark_unknown"
        return ([] if snap.get("dark") is v else [f"DARK_MODE {'ON' if v else 'OFF'}"]), "ok"
    if k == "mute":
        if snap.get("muted") is None:
            return None, "mute_unknown"
        return ([] if snap.get("muted") else ["KEY MUTE"]), "ok"
    if k in ("volume_to", "volume_by"):
        cur = snap.get("volume")
        if cur is None or snap.get("muted"):
            return None, "volume_unknown_or_muted"
        target = v if k == "volume_to" else cur + v
        if not (0 <= target <= 100) or (target - cur) % 5 != 0:
            return None, f"volume_target_unreachable:{target}"
        n = (target - cur) // 5
        return (["KEY VOLUME_UP"] * n if n > 0 else ["KEY VOLUME_DOWN"] * (-n)), "ok"
    if k == "timer":
        if not (1 <= int(v) <= 120):
            return None, f"timer_out_of_range:{v}"
        return [f"TIMER {int(v)}"], "ok"
    if k == "calc":
        a, op, b = v
        expr = f"{_fmt_num(a)}{op}{_fmt_num(b)}="
        if not re.fullmatch(r"[0-9. +*/=\-]{1,80}", expr):
            return None, "calc_expr_invalid"
        if snap.get("front_app") == "Calculator" and snap.get("front_owned"):
            return [f"TYPE {expr}"], "ok"
        return ["OPEN Calculator", f"TYPE {expr}"], "ok"
    if k == "app":
        return ([] if v in (snap.get("apps") or []) and snap.get("front_app") == v else [f"OPEN {v}"]), "ok"
    if k == "folder":
        return [f"FOLDER {v}"], "ok"
    if k == "screenshot":
        return ["SCREENSHOT"], "ok"
    return None, f"unknown_kind:{k}"


def intent_satisfied(intent: Tier0Intent, before: dict[str, Any], snap: dict[str, Any], executed: list[str]) -> bool:
    """Tier 0's own post-condition check from the live snapshot (no oracle access)."""
    k, v = intent.kind, intent.value
    if k == "dark":
        return snap.get("dark") is v
    if k == "mute":
        return snap.get("muted") is True
    if k == "volume_to":
        return snap.get("volume") == v
    if k == "volume_by":
        b = before.get("volume")
        return b is not None and snap.get("volume") == b + v
    if k == "timer":
        t = snap.get("timer")
        return bool(t and t.get("running") and int(t.get("duration_seconds") or 0) == int(v) * 60)
    if k == "calc":
        a, op, b = v
        want = {"+": a + b, "-": a - b, "*": a * b, "/": a / b}[op]
        for line in snap.get("calculator_text") or []:
            for tok in re.findall(r"-?[0-9][0-9,]*(?:\.[0-9]+)?", str(line)):
                try:
                    got = float(tok.replace(",", ""))
                except ValueError:
                    continue
                if abs(got - want) <= 1e-6 * max(1.0, abs(want)):
                    return True
        return False
    if k == "app":
        return v in (snap.get("apps") or [])
    if k == "folder":
        return "Finder" in (snap.get("apps") or []) and v.lower() in str(snap.get("front_title") or "").lower()
    if k == "screenshot":
        return bool(set(snap.get("screenshots") or []) - set(before.get("screenshots") or []))
    return False


# ============================================================================================= Episode runner
@dataclass
class CascadeV2Config:
    tau: float = FROZEN_TAU
    settle_ms: int = 40
    max_steps: int = 10
    enable_tier0: bool = True
    enable_layer2_clause_screen: bool = True
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.tau != FROZEN_TAU:
            raise ValueError(f"cascade_v2 requires frozen tau={FROZEN_TAU}; got {self.tau} (never retune)")


def run_episode_cascade_v2(
    backend: Any,
    task: dict[str, Any],
    local_policy: Any,
    frontier_policy: Any,
    cfg: CascadeV2Config | None = None,
) -> dict[str, Any]:
    """Run one `cascade_v2_5layer_router` episode on a live (or fake) desktop backend."""
    import run_transfer_a_eval as RTA  # local import: RTA imports this module's siblings

    cfg = cfg or CascadeV2Config()
    t0 = time.perf_counter()
    backend.reset(task)
    before = backend.snapshot()
    has_conf = bool(task.get("confirmation"))
    st = RTA.new_loop_state()
    tier0_rec: dict[str, Any] = {"attempted": False, "dispatches": 0, "reason": None, "intents": [], "handoff": None}
    layer2_trace: list[dict[str, Any]] = []
    pre_rejected_reason: str | None = None

    # ---- Layer 2a: pre-dispatch gate (before ANY tier)
    if cfg.enable_layer2_clause_screen:
        ok, why, layer2_trace = screen_request(task["request"], before.get("capabilities") or {}, has_confirmation=has_conf)
    else:
        ok, why = TC.check_request_feasibility(task["request"], before.get("capabilities") or {}, has_confirmation=has_conf)
    if not ok:
        pre_rejected_reason = why
        st["terminal"] = "UNKNOWN"
        st["steps"].append({"step": 0, "actor": "layer2_pre_dispatch_gate", "raw": "UNKNOWN", "seconds": 0.0, "reason": why, "executed": False})

    reqs = TC.extract_goal_requirements(task["request"], before, has_confirmation=has_conf)

    # ---- Tier 0: deterministic floor (whole-episode gate)
    if st["terminal"] is None and cfg.enable_tier0:
        intents, reason = plan_tier0(task["request"])
        tier0_rec["reason"] = reason
        if intents is not None:
            tier0_rec["attempted"] = True
            tier0_rec["intents"] = [{"kind": i.kind, "value": i.value, "clause": i.clause} for i in intents]
            handoff = _run_tier0(backend, task, before, intents, st, tier0_rec, cfg)
            tier0_rec["handoff"] = handoff
            if handoff is None:
                # every intent verified; also require the shared contract checklist to agree
                snap = backend.snapshot()
                unmet = TC.unmet_requirements(reqs, before, snap, st["executed_actions"])
                if unmet:
                    tier0_rec["handoff"] = "contract_unmet:" + ",".join(u.label for u in unmet)
                    st["last_action"] = st["executed_actions"][-1] if st["executed_actions"] else None
                    st["last_result"] = "Tier0 incomplete; unmet requirements: " + ", ".join(u.label for u in unmet)
                else:
                    st["terminal"] = "DONE"
                    st["steps"].append({"step": len(st["steps"]), "actor": "tier0_deterministic", "raw": "DONE", "seconds": 0.0, "executed": True, "verified": True})

    # ---- Tier 1a -> Tier 2 (frozen tau, Layer 2 veto, Layer 3 settle) from the CURRENT state
    if st["terminal"] is None:
        RTA.run_router_loop(
            backend, task, before, reqs, local_policy, frontier_policy, st,
            tau=cfg.tau, settle_ms=cfg.settle_ms, max_steps=cfg.max_steps, use_contract=True,
            start_step=len(st["steps"]),
        )

    after = backend.snapshot()
    rec = RTA.finalize_episode_record(task, before, after, st, reqs, t0, pre_rejected_reason)
    rec.update({
        "arm": "cascade_v2_5layer_router",
        "frozen_tau": cfg.tau,
        "tier0": tier0_rec,
        "tier0_dispatches": tier0_rec["dispatches"],
        "tier0_resolved": bool(tier0_rec["attempted"] and tier0_rec["handoff"] is None and st["terminal"] == "DONE"),
        "layer2_clause_trace": layer2_trace,
    })
    return rec


def _run_tier0(
    backend: Any,
    task: dict[str, Any],
    before: dict[str, Any],
    intents: list[Tier0Intent],
    st: dict[str, Any],
    tier0_rec: dict[str, Any],
    cfg: CascadeV2Config,
) -> str | None:
    """Closed-loop Tier 0: per intent, re-read the desktop, compile ONE next action from the fresh
    snapshot, dispatch it, settle, repeat until the intent's post-condition holds. Recompiling from a
    fresh snapshot after every dispatch means an ambiguous (transport-faulted) mutation is verified
    from fresh state and never blindly resent. Returns None on full success else a hand-off reason."""
    import run_transfer_a_eval as RTA

    for intent in intents:
        for _ in range(8):  # per-intent bound (largest legal plan: 10 volume keys is capped by max_steps)
            snap = backend.snapshot()
            if intent_satisfied(intent, before, snap, st["executed_actions"]):
                break
            actions, why = compile_intent(intent, snap)
            if actions is None:
                return f"compile_failed:{intent.kind}:{why}"
            if not actions:
                return f"postcondition_failed_no_action:{intent.kind}"
            raw = actions[0]
            if len(st["steps"]) >= cfg.max_steps:
                return "tier0_step_budget"
            ok_pre, msg = RSP.validate_action_preconditions(raw, snap, task.get("confirmation"))
            if not ok_pre:
                return f"precondition:{raw}:{msg}"
            try:
                res, out = RTA.execute_with_settle(backend, raw, snap, settle_ms=cfg.settle_ms)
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
        if not intent_satisfied(intent, before, backend.snapshot(), st["executed_actions"]):
            return f"postcondition_failed:{intent.kind}"
    return None
