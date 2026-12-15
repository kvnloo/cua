"""English number words shared by the transfer contract (`transfer_a_contract`) and the cascade
policies (`cascade_v2_policy`, `cascade_v3_policy`). Kept in its own module so the shared contract
can parse "seventy percent" without importing a policy module (no circular import)."""
from __future__ import annotations

import re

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
