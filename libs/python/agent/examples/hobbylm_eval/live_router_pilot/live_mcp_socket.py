"""Live local JSON-RPC desktop server + fault-injecting client for `reconnect12_live_socket`.

This replaces the *simulated* Layer-4 fault of r5 (`run_reconnect_fixture`, which only called
`TC.resolve_transport_recovery` on a pretend event) with a real transport:

* `serve` runs a separate OS process that owns the desktop backend (`LocalSwayBackend` on the VM,
  `FakeDesktop` in tests) and speaks line-delimited JSON-RPC 2.0 on a Unix socket.
* Every mutation goes through a durable **dispatch authority**: an fsynced JSONL ledger. The server
  writes `claimed` before touching the desktop and `applied` after, and refuses any dispatch key it
  has already seen. `authority.replay {key}` answers "did this dispatch happen?" after a crash.
* A one-shot **fault plan** makes the *first* server process fail for real:
    - `partial_close`         read: write half a response frame, close the socket, `os._exit(0)`
    - `sigkill_before_reply`  read: `os.kill(getpid(), SIGKILL)` before writing any byte
    - `apply_partial_sigkill` mutation: apply + ledger `applied`, write half a frame, SIGKILL self
    - `apply_hang`            mutation: apply + ledger `applied`, never reply (client times out and
                              the supervisor SIGKILLs the hung PID)
* The client (`SocketBackend`) classifies the failure only from what it observed on the socket
  (timeout / EOF after partial bytes / EOF with zero bytes), restarts + reconnects through
  `ServerSupervisor`, then asks `TC.resolve_transport_recovery`. Replay-safe reads are re-issued
  (over the reconnected socket, or a one-shot CLI process for the daemon-crash class). Mutations are
  **never** resent: the client consults `authority.replay(key)` and returns fresh state.

Nothing in the client keys on a fixture id: the fault plan is handed to the server process only.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import transfer_a_contract as TC  # noqa: E402

READ_METHODS = ("snapshot", "list_apps", "list_windows", "get_window_state")
# Uniform post-reset probe every live-socket episode performs (what a desktop MCP client asks before
# acting). It is the same for all fixtures; the fault plan decides which call fails.
POST_RESET_PROBE = ("list_apps", "list_windows", "get_window_state")

_ACTION_TOOL = {
    "OPEN": "open_app", "FOLDER": "open_folder", "TYPE": "type", "KEY": "key",
    "DARK_MODE": "dark_mode", "TIMER": "timer", "EVENT": "event", "SCREENSHOT": "screenshot",
}


def action_tool_name(raw: str) -> str:
    head = raw.strip().split(" ", 1)[0].upper()
    return _ACTION_TOOL.get(head, head.lower())


# ============================================================================================= server
def _derive_read(method: str, snap: dict[str, Any]) -> Any:
    if method == "snapshot":
        return snap
    if method == "list_apps":
        return {"apps": list(snap.get("apps") or [])}
    if method == "list_windows":
        return {"windows": [{"app": a, "focused": a == snap.get("front_app")} for a in (snap.get("apps") or [])],
                "front_title": snap.get("front_title")}
    if method == "get_window_state":
        return {"front_app": snap.get("front_app"), "front_title": snap.get("front_title"),
                "front_owned": snap.get("front_owned")}
    raise ValueError(method)


class Ledger:
    def __init__(self, path: Path):
        self.path = path
        self.path.touch(exist_ok=True)

    def records(self) -> list[dict[str, Any]]:
        out = []
        for ln in self.path.read_text().splitlines():
            if ln.strip():
                out.append(json.loads(ln))
        return out

    def append(self, rec: dict[str, Any]) -> None:
        with open(self.path, "a") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def lookup(self, key: str) -> dict[str, Any]:
        recs = [r for r in self.records() if r.get("key") == key]
        claimed = any(r["phase"] == "claimed" for r in recs)
        applied = [r for r in recs if r["phase"] == "applied"]
        failed = [r for r in recs if r["phase"] == "failed"]
        return {
            "key": key, "claimed": claimed, "applied": bool(applied), "applied_count": len(applied),
            "failed": bool(failed), "result": applied[-1].get("result") if applied else None,
            "raw": recs[0].get("raw") if recs else None, "replay_allowed": False,
        }


class DesktopServer:
    def __init__(self, sock_path: str, ledger: Path, backend_kind: str, state: Path, fault_plan: Path | None):
        self.sock_path = sock_path
        self.ledger = Ledger(ledger)
        self.state = state
        self.fault_plan_path = fault_plan
        self.fault: dict[str, Any] | None = None
        if fault_plan and fault_plan.exists():
            plan = json.loads(fault_plan.read_text())
            # consume once: a restarted server never re-fires the same fault
            fault_plan.rename(fault_plan.with_suffix(".consumed"))
            self.fault = plan
        self.backend = self._make_backend(backend_kind)
        self.read_counts: dict[str, int] = {}
        self.mut_count = 0

    def _make_backend(self, kind: str) -> Any:
        if kind == "fake":
            from fake_desktop import FakeDesktop
            return FakeDesktop(state_path=self.state)
        if kind == "sway":
            import run_sway_pilot as RSP
            be = RSP.LocalSwayBackend()
            conf = self.state.with_suffix(".confirmation.json")
            if conf.exists():  # the desktop outlives this process; restore what reset() set
                be.confirmation = json.loads(conf.read_text())
            return be
        raise ValueError(kind)

    def _persist_confirmation(self, task: dict[str, Any]) -> None:
        conf = self.state.with_suffix(".confirmation.json")
        tmp = conf.with_suffix(".tmp")
        tmp.write_text(json.dumps(task.get("confirmation")))
        os.replace(tmp, conf)

    # --------------------------------------------------------------------------------- faults
    def _fault_for(self, method: str) -> str | None:
        f = self.fault
        if not f:
            return None
        if method in READ_METHODS and f.get("kind") == "read" and f.get("method") == method:
            if self.read_counts.get(method, 0) == int(f.get("nth", 0)):
                return f["mode"]
        if method == "execute_action" and f.get("kind") == "mutation" and self.mut_count == int(f.get("nth", 0)):
            return f["mode"]
        return None

    @staticmethod
    def _partial(conn: socket.socket, payload: bytes) -> None:
        conn.sendall(payload[: max(1, len(payload) // 2)])

    # --------------------------------------------------------------------------------- dispatch
    def handle(self, conn: socket.socket, req: dict[str, Any]) -> None:
        method, params, rid = req.get("method"), req.get("params") or {}, req.get("id")

        def reply(result: Any = None, error: str | None = None) -> bytes:
            body = {"jsonrpc": "2.0", "id": rid}
            if error is not None:
                body["error"] = {"code": -32000, "message": error}
            else:
                body["result"] = result
            return (json.dumps(body) + "\n").encode()

        fault = self._fault_for(method)
        if method in READ_METHODS:
            if fault == "sigkill_before_reply":
                os.kill(os.getpid(), signal.SIGKILL)
            data = reply(_derive_read(method, self.backend.snapshot()))
            self.read_counts[method] = self.read_counts.get(method, 0) + 1
            if fault == "partial_close":
                self._partial(conn, data)
                conn.close()
                os._exit(0)
            conn.sendall(data)
        elif method == "reset":
            self.backend.reset(params["task"])
            if hasattr(self.backend, "confirmation"):
                self._persist_confirmation(params["task"])
            self.read_counts, self.mut_count = {}, 0
            conn.sendall(reply({"ok": True, "pid": os.getpid()}))
        elif method == "execute_action":
            key, raw = params["key"], params["raw"]
            if self.ledger.lookup(key)["claimed"]:
                conn.sendall(reply(error=f"duplicate_dispatch_key:{key}"))
                return
            self.ledger.append({"key": key, "phase": "claimed", "raw": raw, "pid": os.getpid(), "t": time.time()})
            try:
                res = self.backend.execute_action(raw, current_snap=params.get("current_snap"))
            except Exception as e:  # noqa: BLE001
                self.ledger.append({"key": key, "phase": "failed", "raw": raw, "pid": os.getpid(), "t": time.time(), "error": str(e)[:300]})
                self.mut_count += 1
                conn.sendall(reply(error=f"exec_error:{str(e)[:300]}"))
                return
            self.ledger.append({"key": key, "phase": "applied", "raw": raw, "pid": os.getpid(), "t": time.time(), "result": res})
            self.mut_count += 1
            data = reply(res)
            if fault == "apply_partial_sigkill":
                self._partial(conn, data)
                os.kill(os.getpid(), signal.SIGKILL)
            if fault == "apply_hang":
                while True:  # never reply; the client's timeout + supervisor SIGKILL end this process
                    time.sleep(3600)
            conn.sendall(data)
        elif method == "authority.replay":
            conn.sendall(reply(self.ledger.lookup(params["key"])))
        elif method == "ping":
            conn.sendall(reply({"pid": os.getpid()}))
        else:
            conn.sendall(reply(error=f"unknown_method:{method}"))

    def serve(self) -> None:
        if os.path.exists(self.sock_path):
            os.unlink(self.sock_path)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.sock_path)
        srv.listen(4)
        while True:
            conn, _ = srv.accept()
            with conn:
                buf = b""
                while True:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        if line.strip():
                            self.handle(conn, json.loads(line))


def cli_read(backend_kind: str, state: Path, method: str) -> Any:
    """One-shot CLI fallback for a replay-safe read (the `transient_daemon` recovery path)."""
    srv = DesktopServer.__new__(DesktopServer)
    srv.state = state
    be = srv._make_backend(backend_kind)
    return _derive_read(method, be.snapshot())


# ============================================================================================= client
class TransportFault(Exception):
    def __init__(self, error_class: str, error_kind: str, bytes_received: int, detail: str):
        super().__init__(f"{error_kind}:{error_class}:{detail}")
        self.error_class, self.error_kind, self.bytes_received, self.detail = error_class, error_kind, bytes_received, detail


class ServerSupervisor:
    """Owns the server OS process: start, wait-for-socket, kill (SIGKILL) + reap, restart."""

    def __init__(self, workdir: Path, backend_kind: str, *, python: str = sys.executable):
        self.workdir = workdir
        self.backend_kind = backend_kind
        self.python = python
        self.sock = str(workdir / "desktop.sock")
        if len(self.sock) > 100:  # AF_UNIX sun_path limit (104 macOS / 108 Linux)
            import tempfile
            self.sock = str(Path(tempfile.mkdtemp(prefix="lms-")) / "d.sock")
        self.ledger = workdir / "authority.jsonl"
        self.state = workdir / "desktop_state.json"
        self.fault_plan = workdir / "fault_plan.json"
        self.proc: subprocess.Popen | None = None
        self.events: list[dict[str, Any]] = []

    def arm_fault(self, plan: dict[str, Any] | None) -> None:
        for p in (self.fault_plan, self.fault_plan.with_suffix(".consumed")):
            if p.exists():
                p.unlink()
        if plan:
            self.fault_plan.write_text(json.dumps(plan))

    def start(self) -> int:
        if os.path.exists(self.sock):
            os.unlink(self.sock)
        cmd = [self.python, str(HERE / "live_mcp_socket.py"), "serve", "--sock", self.sock,
               "--ledger", str(self.ledger), "--backend", self.backend_kind, "--state", str(self.state),
               "--fault-plan", str(self.fault_plan)]
        self.proc = subprocess.Popen(cmd, cwd=str(HERE), stdout=subprocess.DEVNULL, stderr=open(self.workdir / "server.err", "ab"))
        deadline = time.time() + 20
        while time.time() < deadline:
            if os.path.exists(self.sock):
                try:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.connect(self.sock)
                    s.close()
                    break
                except OSError:
                    pass
            if self.proc.poll() is not None:
                raise RuntimeError(f"server exited rc={self.proc.returncode} during start")
            time.sleep(0.02)
        else:
            raise RuntimeError("server socket never appeared")
        self.events.append({"event": "start", "pid": self.proc.pid, "t": time.time()})
        return self.proc.pid

    @property
    def pid(self) -> int | None:
        return self.proc.pid if self.proc else None

    def ensure_dead(self) -> dict[str, Any]:
        """If the server is still alive (hung), SIGKILL it. Always reap and report the exit status."""
        assert self.proc is not None
        rec: dict[str, Any] = {"pid": self.proc.pid, "killed_by_supervisor": False, "kill_t": None}
        try:
            self.proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            rec["kill_t"] = time.time()
            os.kill(self.proc.pid, signal.SIGKILL)
            rec["killed_by_supervisor"] = True
            self.proc.wait(timeout=10)
        rec["returncode"] = self.proc.returncode
        rec["reaped_t"] = time.time()
        self.events.append({"event": "dead", **rec})
        return rec

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)


class SocketBackend:
    """Desktop backend API (reset/snapshot/observe/execute_action) over the live JSON-RPC socket."""

    def __init__(self, sup: ServerSupervisor, *, read_timeout_s: float, mutation_timeout_s: float, episode_tag: str = "ep"):
        self.sup = sup
        self.read_timeout_s = read_timeout_s
        self.mutation_timeout_s = mutation_timeout_s
        self.episode_tag = episode_tag
        self.conn: socket.socket | None = None
        self.rid = 0
        self.seq = 0
        self.faults: list[dict[str, Any]] = []
        self.dispatch_keys: list[dict[str, Any]] = []
        self.confirmation: dict[str, Any] | None = None

    # --------------------------------------------------------------------------------- transport
    def _connect(self) -> None:
        self.conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.conn.connect(self.sup.sock)

    def _call(self, method: str, params: dict[str, Any] | None, timeout_s: float) -> Any:
        if self.conn is None:
            self._connect()
        assert self.conn is not None
        self.rid += 1
        self.conn.settimeout(timeout_s)
        self.conn.sendall((json.dumps({"jsonrpc": "2.0", "id": self.rid, "method": method, "params": params or {}}) + "\n").encode())
        buf = b""
        try:
            while b"\n" not in buf:
                chunk = self.conn.recv(65536)
                if not chunk:
                    # EOF: classify only from what was observed on the wire
                    kind = "mcp_connection_closed" if buf else "transient_daemon"
                    cls = "EOF_mid_frame" if buf else "EOF_zero_bytes"
                    raise TransportFault(cls, kind, len(buf), f"server closed during {method}")
                buf += chunk
        except socket.timeout as e:
            raise TransportFault(type(e).__name__, "timeout", len(buf), f"no reply to {method} in {timeout_s}s") from None
        except (ConnectionResetError, BrokenPipeError) as e:
            raise TransportFault(type(e).__name__, "mcp_connection_closed" if buf else "transient_daemon", len(buf), str(e)) from None
        msg = json.loads(buf.split(b"\n", 1)[0])
        if "error" in msg:
            raise RuntimeError(msg["error"]["message"])
        return msg["result"]

    def _recover(self, fault: TransportFault, tool_name: str) -> tuple[TC.HermesRecoveryDecision, dict[str, Any]]:
        pid_before = self.sup.pid
        try:
            if self.conn:
                self.conn.close()
        finally:
            self.conn = None
        dead = self.sup.ensure_dead()
        pid_after = self.sup.start()
        self._connect()
        dec = TC.resolve_transport_recovery(TC.HermesTransportEvent(tool_name=tool_name, error_kind=fault.error_kind))  # type: ignore[arg-type]
        rec = {
            "tool_name": tool_name, "error_kind": fault.error_kind, "socket_error_class": fault.error_class,
            "bytes_received": fault.bytes_received, "detail": fault.detail,
            "server_pid_before": pid_before, "server_pid_after": pid_after,
            "server_exit_returncode": dead["returncode"], "killed_by_supervisor": dead["killed_by_supervisor"],
            "kill_t": dead["kill_t"], "reaped_t": dead["reaped_t"],
            "real_kill_or_close": dead["returncode"] is not None and (dead["returncode"] == -signal.SIGKILL or fault.error_class == "EOF_mid_frame"),
            "decision": {"reconnect_session": dec.reconnect_session, "mark_timeout_suspect": dec.mark_timeout_suspect,
                         "replay_allowed": dec.replay_allowed, "outcome_code": dec.outcome_code, "next_step": dec.next_step},
        }
        return dec, rec

    def _read(self, method: str) -> Any:
        try:
            return self._call(method, None, self.read_timeout_s)
        except TransportFault as f:
            dec, rec = self._recover(f, method)
            if not dec.replay_allowed:
                rec["replayed"] = False
                self.faults.append(rec)
                raise RuntimeError(f"read {method} not replay-allowed: {dec.outcome_code}") from None
            if dec.next_step == "return_cli_read":
                out = cli_read(self.sup.backend_kind, self.sup.state, method)
                rec["replay_path"] = "cli_oneshot"
            else:
                out = self._call(method, None, self.read_timeout_s)
                rec["replay_path"] = "reconnected_socket"
            rec["replayed"] = True
            self.faults.append(rec)
            return out

    # --------------------------------------------------------------------------------- backend API
    def reset(self, task: dict[str, Any]) -> None:
        self.confirmation = task.get("confirmation")
        self._call("reset", {"task": task}, self.mutation_timeout_s)
        for m in POST_RESET_PROBE:
            self._read(m)

    def snapshot(self) -> dict[str, Any]:
        return self._read("snapshot")

    def observe(self, snap: dict[str, Any] | None = None) -> str:
        import harness as H
        return H.semantic_state(snap if snap is not None else self.snapshot())

    def execute_action(self, raw: str, current_snap: dict[str, Any] | None = None) -> dict[str, Any]:
        head = raw.strip().split(" ", 1)[0].upper()
        if head in ("DONE", "UNKNOWN"):
            return {"terminal": head.lower()}
        self.seq += 1
        key = f"{self.episode_tag}-{self.seq:03d}-{uuid.uuid4().hex[:8]}"
        tool = action_tool_name(raw)
        self.dispatch_keys.append({"key": key, "raw": raw, "tool_name": tool})
        try:
            return self._call("execute_action", {"key": key, "raw": raw, "current_snap": current_snap}, self.mutation_timeout_s)
        except TransportFault as f:
            dec, rec = self._recover(f, tool)
            # Fail closed: an ambiguous mutation is never resent.
            assert dec.replay_allowed is False, "Layer 4 must refuse replay of an ambiguous mutation"
            auth = self._call("authority.replay", {"key": key}, self.read_timeout_s)
            fresh = self._read("snapshot")
            rec.update({"dispatch_key": key, "raw": raw, "replayed": False, "authority": auth, "fresh_state": fresh})
            self.faults.append(rec)
            return {
                "transport_recovered": True, "mutation_replayed": False, "outcome_code": dec.outcome_code,
                "applied": auth["applied"] if auth["claimed"] else False, "authority_claimed": auth["claimed"],
                "result": auth.get("result"), "dispatch_key": key,
            }

    def close(self) -> None:
        if self.conn:
            self.conn.close()
            self.conn = None


# ============================================================================================= fixtures -> fault plans
def fault_plan_for(fixture: dict[str, Any]) -> dict[str, Any]:
    """Map a reconnect fixture's (stage, error_kind) to a *real* server-side failure mode."""
    stage, kind = fixture["fault_stage"], fixture["error_kind"]
    if stage == "before_step0_snapshot":
        mode = {"mcp_connection_closed": "partial_close", "transient_daemon": "sigkill_before_reply"}[kind]
        return {"kind": "read", "method": fixture["tool_name"], "nth": 0, "mode": mode}
    nth = {"after_step0_mutation": 0, "after_step1_mutation": 1}[stage]
    mode = {"mcp_connection_closed": "apply_partial_sigkill", "timeout": "apply_hang"}[kind]
    return {"kind": "mutation", "nth": nth, "mode": mode}


def ledger_mutation_counts(ledger: Ledger, keys: list[str]) -> dict[str, Any]:
    recs = [r for r in ledger.records() if r.get("key") in set(keys)]
    applied_per_key: dict[str, int] = {}
    per_raw: dict[str, int] = {}
    for r in recs:
        if r["phase"] == "applied":
            applied_per_key[r["key"]] = applied_per_key.get(r["key"], 0) + 1
            per_raw[r["raw"]] = per_raw.get(r["raw"], 0) + 1
    return {"applied_per_key": applied_per_key, "applied_per_raw": per_raw,
            "duplicate_keys": sorted(k for k, n in applied_per_key.items() if n > 1)}


# ============================================================================================= main
def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--sock", required=True)
    s.add_argument("--ledger", required=True)
    s.add_argument("--backend", choices=["fake", "sway"], required=True)
    s.add_argument("--state", required=True)
    s.add_argument("--fault-plan", default=None)
    c = sub.add_parser("cli")
    c.add_argument("method", choices=READ_METHODS)
    c.add_argument("--backend", choices=["fake", "sway"], required=True)
    c.add_argument("--state", required=True)
    a = ap.parse_args()
    if a.cmd == "serve":
        DesktopServer(a.sock, Path(a.ledger), a.backend, Path(a.state), Path(a.fault_plan) if a.fault_plan else None).serve()
    else:
        print(json.dumps(cli_read(a.backend, Path(a.state), a.method)))


if __name__ == "__main__":
    main()
