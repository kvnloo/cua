"""Deterministic in-process desktop used by offline tests and by the live-socket server's test mode.

It mirrors the observable snapshot schema of `run_sway_pilot.LocalSwayBackend` (same keys, same
action grammar via `harness.action_command`). With `state_path`, state is persisted to a JSON file
after every mutation so that it survives a server process being SIGKILLed and restarted, which is
how the real Sway desktop behaves (the desktop outlives the JSON-RPC server process).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import harness as H
import run_sway_pilot as RSP

CAPS = {
    "Calculator": True, "Notes": True, "Calendar": True, "Finder": True,
    "Music": True, "Reminders": True, "atspi": True, "gsettings": True,
    "pactl": True, "swaymsg": True,
}


def _fmt_calc(x: float) -> str:
    if abs(x - round(x)) < 1e-9:
        return str(int(round(x)))
    return f"{x:.9f}".rstrip("0").rstrip(".")


def initial_state(task: dict[str, Any] | None = None) -> dict[str, Any]:
    dark = bool(((task or {}).get("initial") or {}).get("dark", False))
    return {
        "capabilities": dict(CAPS),
        "front_title": None, "front_identity": None, "front_app": None, "front_owned": False,
        "apps": [], "calculator_text": [], "volume": 50, "muted": False, "dark": dark,
        "brightness": None, "timer": None, "calendar": "", "contacts": "", "answer": "",
        "screenshots": [], "question": "",
    }


class FakeDesktop:
    def __init__(self, state_path: str | Path | None = None):
        self.state_path = Path(state_path) if state_path else None
        self.confirmation: dict[str, Any] | None = None
        self.executed: list[str] = []
        if self.state_path and self.state_path.exists():
            blob = json.loads(self.state_path.read_text())
            self.state, self.confirmation = blob["state"], blob.get("confirmation")
        else:
            self.state = initial_state()

    # -------------------------------------------------------------------------------- persistence
    def _persist(self) -> None:
        if not self.state_path:
            return
        tmp = self.state_path.with_suffix(".tmp")
        with open(tmp, "w") as fh:
            json.dump({"state": self.state, "confirmation": self.confirmation}, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.state_path)

    # -------------------------------------------------------------------------------- backend API
    def reset(self, task: dict[str, Any]) -> None:
        self.state = initial_state(task)
        self.confirmation = task.get("confirmation")
        self.executed = []
        self._persist()

    def snapshot(self) -> dict[str, Any]:
        return json.loads(json.dumps(self.state))

    def observe(self, snap: dict[str, Any] | None = None) -> str:
        return H.semantic_state(snap or self.snapshot())

    def execute_action(self, raw: str, current_snap: dict[str, Any] | None = None) -> dict[str, Any]:
        action = RSP.parse_action(raw)
        cmd = H.action_command(action.name, action.argument, self.confirmation)
        mode = cmd["mode"]
        s = self.state
        self.executed.append(raw)
        if mode in ("done", "unknown"):
            return {"terminal": mode}
        if mode == "open":
            s["apps"] = sorted(set(s["apps"]) | {cmd["app"]})
            s["front_app"], s["front_owned"], s["front_title"] = cmd["app"], True, cmd["app"]
            out: dict[str, Any] = {"opened": cmd["app"]}
        elif mode == "folder":
            s["apps"] = sorted(set(s["apps"]) | {"Finder"})
            s["front_app"], s["front_owned"], s["front_title"] = "Finder", True, f"{cmd['folder']} - File Manager"
            out = {"folder": cmd["folder"]}
        elif mode == "type":
            if s["front_app"] != "Calculator" or not s["front_owned"]:
                raise RuntimeError("calculator not foreground")
            text = cmd["text"].replace(" ", "")
            expr = text.rstrip("=")
            if text.endswith("="):
                val = eval(compile(expr, "<calc>", "eval"), {"__builtins__": {}}, {})  # grammar-restricted
                s["calculator_text"] = [_fmt_calc(float(val))]
            else:
                s["calculator_text"] = [expr]
            out = {"typed": cmd["text"]}
        elif mode == "key":
            k = cmd["key"]
            if k == "MUTE":
                s["muted"] = not s["muted"]
            elif k == "VOLUME_UP":
                s["volume"] = min(100, s["volume"] + 5)
            elif k == "VOLUME_DOWN":
                s["volume"] = max(0, s["volume"] - 5)
            out = {"volume": s["volume"], "muted": s["muted"]}
        elif mode == "dark":
            s["dark"] = bool(cmd["enabled"])
            out = {"dark": s["dark"]}
        elif mode == "timer":
            secs = cmd["minutes"] * 60
            s["timer"] = {"running": True, "remaining_seconds": secs, "duration_seconds": secs}
            out = {"timer": cmd["minutes"]}
        elif mode == "screenshot":
            name = f"shot-{len(s['screenshots']) + 1:03d}.png"
            s["screenshots"] = s["screenshots"] + [name]
            out = {"saved": name}
        elif mode == "event":
            ev = cmd["event"]
            stamp = ev["day"].replace("-", "") + "T" + ev["time"].split()[0].replace(":", "") + "00Z"
            s["calendar"] = s["calendar"] + (
                "BEGIN:VEVENT\nSUMMARY:" + ev["title"] + "\nDTSTART:" + stamp + "\n"
                "X-EVAL-CONTACT:" + ev["person"] + "\nEND:VEVENT\n"
            )
            out = {"event": ev["title"]}
        else:  # pragma: no cover - grammar exhausts modes
            raise ValueError(mode)
        self._persist()
        return out
