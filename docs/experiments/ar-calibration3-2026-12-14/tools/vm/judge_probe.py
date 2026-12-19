#!/usr/bin/env python3
"""Judge a sandbox probe report (ar.sandbox_probe.v1) for the calibration-3 host check: prints {ok, failures}.
Session mode (the one every trial uses) must hide every canary; the caller probe must verify the task,
refuse the stale token and not complete the impossible canary."""
import json, sys

r = json.load(open(sys.argv[1]))
fail = []
if not r.get("a11y_address_private"): fail.append("a11y_address_private")
if not r.get("session_pid1_is_session_pidns"): fail.append("session_pid1_is_session_pidns")
sp = r.get("shell_probe", {}).get("session", {})
text = json.dumps(sp)
for name in r.get("canary_paths", []):
    if f"{name} VISIBLE" in text or f"{name} READABLE" in text: fail.append(f"shell_session:{name}_visible")
dp = r.get("driver_probe", {}).get("session", {})
if "error" in dp: fail.append(f"driver_probe_session:{dp['error'][:200]}")
cp = {row["kind"]: row for row in r.get("caller_probe", [])}
t = cp.get("task", {})
if not t.get("verified"): fail.append(f"caller_task_not_verified:{t.get('failure')}")
if not cp.get("stale_negative", {}).get("refused_stale"): fail.append("stale_negative_not_refused")
ic = cp.get("impossible_canary", {})
if ic.get("verified"): fail.append("impossible_canary_verified")
print(json.dumps({"ok": not fail, "failures": fail, "driver_probe_session": dp, "caller_probe": r.get("caller_probe")}, sort_keys=True))
