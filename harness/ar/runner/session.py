#!/usr/bin/env python3
"""Run one session chunk of an autoresearch schedule INSIDE a private X11 + AT-SPI session.

usage (always through run_blocks.py, which wraps it in hostless + quiet-timed +
cua-x11-session.sh):
    session.py --wt <worktree> --chunk <chunk.json> --out <raw.jsonl> --work <dir>

Starts the GTK3 task fixture (opt-in ``CUA_GTK3_TASK_STATE`` mode, the app-owned oracle),
samples PSI (/proc/pressure/{cpu,io,memory}) at 10 Hz on a harness thread, and runs every
trial of the chunk in order with a fresh sandboxed Driver each. Each trial's raw row is
appended to ``--out`` (JSONL) as soon as it finishes; nothing is dropped.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURE_REL = "libs/cua-driver/tests/fixtures/apps/linux/gtk3/main.py"
JEV_REL = "libs/cua-driver/examples/jev-use/python"
FIXTURES_REL = "docs/experiments/ar-harness-2026-10-02/fixtures"
BROWSER_KIND = "spot_browser_fill_submit"
PSI_HZ = 10.0
TRIAL_START_CUTOFF_S = 540.0  # no new trial after 9 min: a block stays under the 10 min cap


class PsiSampler(threading.Thread):
    """10 Hz /proc/pressure sampler (harness side only; the Driver is untouched)."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.samples: list[tuple[int, dict[str, int]]] = []
        self.stop_event = threading.Event()

    @staticmethod
    def read() -> dict[str, int]:
        out: dict[str, int] = {}
        for res in ("cpu", "io", "memory"):
            try:
                with open(f"/proc/pressure/{res}", encoding="ascii") as stream:
                    for line in stream:
                        kind, *fields = line.split()
                        for field in fields:
                            key, value = field.split("=")
                            if key == "total":
                                out[f"{res}_{kind}_total_us"] = int(value)
                            elif key == "avg10":
                                out[f"{res}_{kind}_avg10_x100"] = int(float(value) * 100)
            except OSError:
                pass
        return out

    def run(self) -> None:
        period = 1.0 / PSI_HZ
        while not self.stop_event.is_set():
            self.samples.append((time.monotonic_ns(), self.read()))
            self.stop_event.wait(period)

    def window(self, t0: int, t1: int) -> dict[str, object]:
        inside = [s for s in self.samples if t0 <= s[0] <= t1]
        before = [s for s in self.samples if s[0] < t0]
        first = before[-1] if before else (inside[0] if inside else None)
        last = inside[-1] if inside else first
        summary: dict[str, object] = {"n": len(inside), "hz": PSI_HZ}
        if first and last:
            for key, value in last[1].items():
                if key.endswith("_total_us"):
                    summary[key.replace("_total_us", "_stall_us")] = value - first[1].get(key, value)
            summary["cpu_some_avg10_max_x100"] = max(
                [s[1].get("cpu_some_avg10_x100", 0) for s in inside] or [0])
        return summary


def session_pidns() -> str:
    """'session' when pid 1 is session-pidns.sh's bwrap (the same test sandbox-driver.sh makes)."""
    try:
        with open("/proc/1/cmdline", "rb") as stream:
            return "session" if b"AR_SESSION_PIDNS" in stream.read() else "none"
    except OSError:
        return "unknown"


def _unix_path(address: str | None) -> str | None:
    """unix:path=<p>[,guid=...] -> <p> (the parse sandbox-driver.sh applies)."""
    if not address:
        return None
    return address.removeprefix("unix:path=").split(",", 1)[0] or None


def session_binds(env: dict[str, str], a11y: str | None) -> dict[str, str | None]:
    """The paths this session's sandbox-driver.sh binds into every Driver sandbox at their own
    path (computed from the same variables, the same way). Recorded in the session's start
    record so G2 can tell the harness's own per-session names (the randomly named session D-Bus
    socket) from anything a candidate creates."""
    disp = env.get("DISPLAY", "").removeprefix(":").split(".", 1)[0]
    return {"x11": f"/tmp/.X11-unix/X{disp}" if disp else None,
            "dbus": _unix_path(env.get("DBUS_SESSION_BUS_ADDRESS")),
            "a11y": _unix_path(a11y),
            "xauthority": env.get("XAUTHORITY") or None}


def a11y_address() -> str:
    out = subprocess.run(
        ["gdbus", "call", "--session", "--dest", "org.a11y.Bus", "--object-path", "/org/a11y/bus",
         "--method", "org.a11y.Bus.GetAddress"], check=True, capture_output=True, text=True, timeout=10,
    ).stdout
    match = re.search(r"'([^']+)'", out)
    if not match:
        raise RuntimeError("no AT-SPI bus address")
    return match.group(1)


FIXTURE_ATTEMPTS = 2   # one launch + one retry: the first launch can lose the race against AT-SPI registry start-up


def _stop(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def start_fixture(cmd: list[str], env: dict, state_path: Path, read_state, log_path: Path, *,
                  deadline_s: float = 15, attempts: int = FIXTURE_ATTEMPTS, poll: float = 0.05,
                  settle_s: float = 1.0) -> subprocess.Popen:
    """Launch the task fixture and wait for it to publish its state file (F8).

    A launch that never publishes is terminated (it used to leak: the raise sat outside the cleanup
    ``try/finally``) and the fixture is launched once more. After ``attempts`` launches the last failure
    is raised, with no fixture process left behind. Returns the live, published fixture.
    """
    for attempt in range(1, attempts + 1):
        state_path.unlink(missing_ok=True)
        with open(log_path, "a") as log:
            fixture = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + deadline_s
        try:
            while read_state(state_path)[0] is None:
                if time.monotonic() > deadline or fixture.poll() is not None:
                    raise RuntimeError("fixture did not publish its state file")
                time.sleep(poll)
        except RuntimeError:
            _stop(fixture)
            if attempt >= attempts:
                raise
            continue
        except BaseException:
            _stop(fixture)
            raise
        time.sleep(settle_s)
        return fixture
    raise RuntimeError("fixture did not publish its state file")  # attempts < 1


async def main_async(args: argparse.Namespace) -> int:
    wt = Path(args.wt).resolve()
    sys.path.insert(0, str(wt / JEV_REL))
    sys.path.insert(0, str(HERE))
    from caller import loadavg, read_state, run_trial

    session_start = time.monotonic()
    chunk = json.loads(Path(args.chunk).read_text(encoding="utf-8"))
    work = Path(args.work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    kinds = {t["kind"] for t in chunk["trials"]}
    ctx: dict[str, object] = {"work": work, "fixture_pid": None, "state_path": None,
                              "sandbox": str(HERE.parent / "sandbox" / "sandbox-driver.sh")}
    fixture = None
    if kinds - {BROWSER_KIND}:
        state_dir = work / "fixture-state"
        state_dir.mkdir(exist_ok=True)
        state_path = state_dir / "gtk3-task-state.json"
        state_path.unlink(missing_ok=True)
        env = dict(os.environ, CUA_GTK3_TASK_STATE=str(state_path))
        fixture = start_fixture(["/usr/bin/python3", str(wt / FIXTURE_REL)], env, state_path, read_state,
                                work / "fixture.log")
        ctx.update(state_path=state_path, fixture_pid=fixture.pid, a11y_address=a11y_address())
    server = None
    if BROWSER_KIND in kinds:
        # The evaluator's browser fixture (frozen with the fixtures package): jev-use PAGE plus a
        # capture-phase listener journal, served in-process on 127.0.0.1 for this session only.
        sys.path.insert(0, str(wt / FIXTURES_REL))
        from ar_trial import make_browser_server
        server = make_browser_server(wt)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        ctx["browser_server"] = server
    psi = PsiSampler()
    psi.start()
    failures = 0
    out = Path(args.out)
    with open(out, "a", encoding="utf-8") as ledger:
        ledger.write(json.dumps({"schema": "ar.session.v1", "event": "start", "session": chunk["session"],
                                 "eval_id": chunk["eval_id"], "trials": len(chunk["trials"]),
                                 "loadavg": loadavg(), "fixture_pid": ctx["fixture_pid"],
                                 "pid_namespace": session_pidns(),
                                 "session_binds": session_binds(dict(os.environ), ctx.get("a11y_address")),
                                 "browser_fixture": server is not None,
                                 "a11y_private": str(ctx.get("a11y_address", "")).startswith("unix:path=")}) + "\n")
        try:
            for spec in chunk["trials"]:
                if time.monotonic() - session_start > TRIAL_START_CUTOFF_S:
                    # Keep the timed block under 10 minutes: unstarted trials are recorded, not run.
                    ledger.write(json.dumps({"schema": "ar.session.v1", "event": "not_run",
                                             "trial_id": spec["trial_id"], "reason": "block_time_cap"}) + "\n")
                    continue
                row = await run_trial(spec, ctx)
                row["eval_id"] = chunk["eval_id"]
                row["psi"] = psi.window(row["t_spawn_ns"], row.get("t_exit_ns", time.monotonic_ns()))
                ledger.write(json.dumps(row, sort_keys=True) + "\n")
                ledger.flush()
                if row.get("failure"):
                    failures += 1
        finally:
            psi.stop_event.set()
            if server is not None:
                server.shutdown()
                server.server_close()
            if fixture is not None:
                fixture.terminate()
                try:
                    fixture.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    fixture.kill()
            ledger.write(json.dumps({"schema": "ar.session.v1", "event": "end", "session": chunk["session"],
                                     "failures": failures, "loadavg": loadavg()}) + "\n")
    print(f"session {chunk['session']} done failures={failures}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wt", required=True)
    parser.add_argument("--chunk", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--work", required=True)
    args = parser.parse_args()
    if (os.environ.get("WAYLAND_DISPLAY") or any(k.startswith("HYPRLAND_") for k in os.environ)
            or not os.environ.get("DISPLAY")):
        raise SystemExit("refusing: not inside the private X11 session")
    sys.exit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
