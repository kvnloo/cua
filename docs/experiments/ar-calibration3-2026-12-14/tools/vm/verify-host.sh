#!/usr/bin/env bash
# verify-host.sh (lane user, BEFORE the prereg freeze): every host check the prereg records.
# Writes $D/host/verify-host.json (one object of check -> result) and the raw logs beside it.
# Requires bin/cua-driver-smoke-457bc65d4 (tools/build-base.sh smoke) for the sandbox probe.
set -uo pipefail
. "$(cd "$(dirname "$0")/.." && pwd)/env.sh"
O=$D/host; mkdir -p $O; cd $H
res() { python3 - "$O/verify-host.json" "$1" "$2" <<'PY'
import json, sys, pathlib
p = pathlib.Path(sys.argv[1]); d = json.loads(p.read_text()) if p.exists() else {}
try: v = json.loads(sys.argv[3])
except Exception: v = sys.argv[3]
d[sys.argv[2]] = v; p.write_text(json.dumps(d, indent=1, sort_keys=True) + "\n")
PY
}
res utc "\"$(date -u +%FT%TZ)\""
res kernel "\"$(uname -r)\""
res cpu_model "\"$(lscpu | sed -n 's/^Model name: *//p')\""
res machine_type "\"$(curl -fs -H Metadata-Flavor:Google http://metadata.google.internal/computeMetadata/v1/instance/machine-type | sed 's#.*/##')\""
res os "\"$(. /etc/os-release; echo $PRETTY_NAME)\""
# 1 PSI
cat /proc/pressure/cpu > $O/psi.txt 2>&1 && res psi_available true || res psi_available false
# 2 bwrap user namespaces (session-pidns.sh and a sandbox-shaped bwrap)
res userns_sysctl "\"$(sysctl -n kernel.apparmor_restrict_unprivileged_userns 2>/dev/null || echo n/a)\""
$A/sandbox/session-pidns.sh sh -c 'tr "\0" " " </proc/1/cmdline; echo; cat /proc/self/status | grep NSpid' > $O/bwrap.txt 2>&1 \
  && res bwrap_session_pidns true || res bwrap_session_pidns false
# 3 harness unit tests (README "Unit tests")
$L/bin/hostless env AR_ITEMCHECK=$IC python3 -m unittest discover -s harness/ar/tests -t harness/ar/tests > $O/unittests.log 2>&1; rc=$?
res unittests "{\"rc\":$rc,\"summary\":\"$(grep -E '^Ran [0-9]+ tests' $O/unittests.log) $(tail -1 $O/unittests.log)\"}"
(cd harness/ar/tests && $L/bin/hostless python3 -m unittest -v test_load_dose) > $O/test_load_dose.log 2>&1; rc=$?
res test_load_dose "{\"rc\":$rc,\"summary\":\"$(grep -E '^Ran [0-9]+ tests' $O/test_load_dose.log) $(tail -1 $O/test_load_dose.log)\"}"
(cd harness/ar/itemcheck && CARGO_TARGET_DIR=$HOME/targets/itemcheck $L/bin/hostless cargo test --offline --release) > $O/itemcheck-test.log 2>&1; rc=$?
res itemcheck_cargo_test "{\"rc\":$rc,\"summary\":\"$(grep -E '^test result' $O/itemcheck-test.log | tr '\n' ';')\"}"
# 4 dose / preflight (24 burners on 16 CPUs) and the calib2 root cause (OMP_NUM_THREADS=8)
$T/preflight.sh > $O/preflight.log 2>&1; rc=$?
res preflight "{\"rc\":$rc,\"probe\":$(tail -1 $O/preflight.log)}"
res dose_default "$(python3 $A/runner/load_dose.py dose --factor 1.5)"
res dose_omp8 "$(OMP_NUM_THREADS=8 python3 $A/runner/load_dose.py dose --factor 1.5)"
res nproc_omp8 "\"$(OMP_NUM_THREADS=8 nproc)\""
OMP_NUM_THREADS=8 $T/with-load.sh 8 true > $O/with-load-8.log 2>&1; rc=$?
res with_load_8_refused "{\"rc\":$rc,\"refused\":$([ $rc -eq 2 ] && echo true || echo false),\"msg\":\"$(tail -1 $O/with-load-8.log)\"}"
# 5 sandbox probe with the PRE-FREEZE smoke binary, exactly as a GTK session runs (hostless + session-pidns + x11 session)
SM=$L/bin/cua-driver-smoke-457bc65d4
rm -rf $O/probe; mkdir -p $O/probe
$L/bin/hostless $A/sandbox/session-pidns.sh env CUA_SESSION_ATSPI=1 CUA_SESSION_EXTRA_ENV=CUA_SESSION_ATSPI=1 \
  $L/cua-x11-session.sh $H/libs/cua-driver/examples/jev-use/.venv/bin/python $A/sandbox/probe.py --wt $H --driver $SM \
  --results-dir $O/probe/results --work $O/probe/work --out $O/probe/probe.json > $O/probe/probe.log 2>&1; rc=$?
res probe_rc $rc
python3 $T/vm/judge_probe.py $O/probe/probe.json > $O/probe/judge.json; res probe_judge "$(cat $O/probe/judge.json)"
# 6 harness selfcheck against the (regenerated, committed) manifest
python3 $A/ar-eval selfcheck --wt $H > $O/selfcheck.log 2>&1; rc=$?
res selfcheck "{\"rc\":$rc,\"tail\":\"$(tail -1 $O/selfcheck.log | tr -d '"')\"}"
cat $O/verify-host.json
