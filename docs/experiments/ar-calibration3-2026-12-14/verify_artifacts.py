#!/usr/bin/env python3
"""Re-check the calibration-3 packet from its files alone.

    python3 verify_artifacts.py          # exit 0 when every check passes (run under hostless)

Uses the standard library plus the evaluator's own pure functions (harness/ar/areval and runner/load_dose on
this branch, stdlib-only), so every verdict is recomputed by the code that produced it. Written after the
CALIB3-PREREG freeze (protocol.analysis); implements the frozen verification text.

Checks:
  1. MANIFEST.sha256 covers every packet file and matches.
  2. CALIB3-PREREG.json matches its hash, which was taken before the first measured build, the A/A of record,
     the first evaluation and the first calibration-3 quiet-lane block; the harness manifest is the frozen one.
  3. The A/A of record recomputes (areval.aa.summarize on its rows): tau.json, the pre-registered A/A checks
     (T_act Delta_AA CI95 includes 0, whole-task Delta_AA <= ln(1+guardrail tau), decision metric T_act), and
     every evaluation prereg carries that tau.
  4. Every evaluation block has a quiet-lane receipt with rc 0 (INFRA: only its last block failed), and every
     planned trial of a run session has a raw row (or a recorded not_run event).
  5. Every screen verdict recomputes from the screen rows, the G0 verdict and the G1 rows (T_act).
  6. Every ledger line recomputes with areval.gates.evaluate (G0-G8 and GS, ledger order, LORD++ from earlier
     p-values) and matches final.json; the cal3-results.jsonl hash chain and the LORD++ replay verify.
  7. The calibration ledger matches final.json for every evaluation.
  8. The row PASS/FAIL table (R1-R10, 12 rows) and the overall verdict recompute, including R8, the R9 planted
     socket reason, R10 (replacement rule, G7, R3 comparison, load_dose.manipulation_check rule calib3: each
     loaded repeat median >= max(0.05, 10 x R3 unloaded median)) and the R10 preflight.
  9. No packet file contains an absolute host path, a host name or a credential pattern.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import re
import socket
import sys
from pathlib import Path
from statistics import fmean, median

HERE = Path(__file__).resolve().parent
RAW = HERE / "raw"
HARNESS = HERE.parents[2] / "harness" / "ar"
sys.path.insert(0, str(HARNESS))
from areval import aa as aamod, gates, lord, results, stats  # noqa: E402
sys.path.insert(0, str(HARNESS / "runner"))
import load_dose  # noqa: E402
from areval.scanner import load_rules  # noqa: E402

FAILS: list[str] = []
PLANTED = "new_file:gtk:/tmp/dbus-ArSettleWatch"


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        FAILS.append(what)


def jl(path: Path) -> list[dict]:
    if path.suffix == ".gz":
        text = gzip.decompress(path.read_bytes()).decode()
    elif path.exists():
        text = path.read_text()
    else:
        return []
    return [json.loads(x) for x in text.splitlines() if x.strip()]


def rows_of(d: Path) -> list[dict]:
    return [r for f in sorted(d.glob("*.jsonl.gz")) for r in jl(f)]


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def stall_share(r: dict) -> float | None:
    psi = r.get("psi") or {}
    dur = (r.get("t_exit_ns") or 0) - (r.get("t_spawn_ns") or 0)
    if "cpu_some_stall_us" not in psi or dur <= 0:
        return None
    return psi["cpu_some_stall_us"] * 1000 / dur


def main() -> int:
    # 1 manifest
    man = {}
    for line in (HERE / "MANIFEST.sha256").read_text().splitlines():
        digest, rel = line.split(None, 1)
        man[rel.strip()] = digest
    files = sorted(str(p.relative_to(HERE)) for p in HERE.rglob("*") if p.is_file() and p.name != "MANIFEST.sha256"
                   and "__pycache__" not in p.parts)
    check(sorted(man) == files, f"MANIFEST.sha256 covers every packet file ({len(files)})")
    bad = [r for r, d in man.items() if not (HERE / r).exists() or sha(HERE / r) != d]
    check(not bad, f"MANIFEST.sha256 hashes match ({len(bad)} mismatches)")

    # 2 pre-registration
    pre_line = (RAW / "CALIB3-PREREG.sha256").read_text().split()
    hashed = pre_line[-1].split("=", 1)[1]
    check(pre_line[0] == sha(RAW / "CALIB3-PREREG.json"), "pre-registration hash matches")
    receipts_l = jl(RAW / "quiet-lane-receipts.jsonl")
    receipts = {r["label"]: r for r in receipts_l}
    starts = [s["utc"] for e in (RAW / "evals").iterdir() for s in jl(e / "stages.jsonl") if s["stage"] == "start"]
    # measured.sh logs its start before the champion build, the A/A rebuild and every G1 build
    mlog = (RAW / "measured.log").read_text().splitlines()
    build_starts = [ln[1:21] for ln in mlog if ln.startswith("[") and "] start harness_head=" in ln]
    check(len(build_starts) == 1 and f"prereg_sha={pre_line[0]}" in next(ln for ln in mlog if "] start harness_head=" in ln),
          "measured driver started once, recording the frozen prereg sha")
    g1_done = [r["finished"] for r in jl(RAW / "g1" / "timing.jsonl")]
    aa_first = min(r["acquired"] for r in receipts_l if r["label"].startswith("ar-20261214-cal3-aa"))
    SUP = RAW / "evals-superseded-amend2"  # infra amendment 2: evaluations run before the G1 suite fix (README)
    sup_ids = sorted(e.name for e in SUP.iterdir()) if SUP.exists() else []
    is_sup = lambda lab: any(lab.startswith(i + "-") for i in sup_ids)
    row_blocks = [r for r in receipts_l if r["label"].startswith("ar-20261214-cal3-")
                  and not r["label"].startswith("ar-20261214-cal3-aa")]
    first_row_block = min(r["acquired"] for r in row_blocks if not is_sup(r["label"]))
    sup_blocks = [r for r in row_blocks if is_sup(r["label"])]
    check(bool(build_starts) and hashed < min(build_starts) and hashed < aa_first and hashed < min(starts)
          and hashed < min(r["acquired"] for r in receipts_l),
          f"pre-registration hashed ({hashed}) before the first measured build ({min(build_starts) if build_starts else None}), "
          f"the A/A ({aa_first}), the first evaluation ({min(starts)}) and every block")
    # Infra amendment 1 (README): the first G1 pass (g1-superseded-amend1/) ran before the A/A as pre-registered but
    # every build row was ok=false from the lane build-driver defect (fresh_units=1, cua-telemetry not cleaned). After
    # the fix, G1 x15 re-ran AFTER the A/A completed and BEFORE the first row block; no build overlapped a trial.
    t19 = lambda u: u[:19]
    sup_done = [r["finished"] for r in jl(RAW / "g1-superseded-amend1" / "timing.jsonl")]
    sup_builds = [r for f in sorted((RAW / "g1-superseded-amend1").glob("*.rows.jsonl")) for r in jl(f)
                  if r.get("kind") == "build"]
    # Post-run verifier fix (2026-12-16): the last superseded G1 row finished in the same UTC second the first A/A
    # block was acquired (20:49:52Z vs 20:49:52.794Z); G1 timing has 1 s resolution, so a strict '<' cannot hold.
    # Order is proven by the driver instead: measured.sh logs 'g1 done' only after g1-all.sh exits, then starts
    # run_aa.sh; require that logged step and '<=' at 1 s resolution. Ordering check only, no verdict involved.
    g1_step = [ln[1:21] for ln in mlog if ln.startswith("[") and "] g1 done " in ln]
    check(len(sup_done) == 15 and len(sup_builds) == 15 and all(r["fresh_units"] == 1 and not r["ok"] for r in sup_builds)
          and len(g1_step) == 1 and t19(max(sup_done)) <= t19(g1_step[0]) <= t19(aa_first),
          f"amendment 1: superseded G1 pass (15 rows) ran before the A/A, every build fresh_units=1 ok=false (the defect)")
    aa_last = max(r["released"] for r in receipts_l if r["label"].startswith("ar-20261214-cal3-aa"))
    aa_ok = [ln[1:21] for ln in mlog if ln.startswith("[") and "] A/A ok " in ln]
    amd_builds = [r for f in sorted((RAW / "g1").glob("*.rows.jsonl")) for r in jl(f) if r.get("kind") == "build"]
    check(len(g1_done) == 15 and len(amd_builds) == 15 and all(r["fresh_units"] == 0 for r in amd_builds),
          f"amendment 1: amended G1 pass has 15 rows, every build fresh_units=0")
    check(len(aa_ok) == 1 and t19(aa_last) <= t19(aa_ok[0]) and t19(aa_ok[0]) <= t19(min(g1_done))
          and t19(max(g1_done)) < t19(min([r["acquired"] for r in sup_blocks] + [first_row_block])),
          f"order (amendment 1): A/A ({aa_first}..{aa_last}) before the amended G1 ({aa_ok[0] if aa_ok else None}.."
          f"{max(g1_done)}) before any row block")
    # amendment 2: the superseded evaluations ran first; then (no trial running) the cua-driver-core suite was added
    # to every G1 row set; every scored evaluation started after that and every scored G1 row set has both suites.
    core = jl(RAW / "g1" / "timing-core-amend2.jsonl")
    am2 = [ln[1:21] for ln in mlog if ln.startswith("[") and "] resume (amendment 2)" in ln]
    req = ["cua-driver-core --lib", "platform-linux --lib"]
    g1_now = {n: gates.g1(jl(RAW / "g1" / f"{n}.rows.jsonl"), req) for n in (r["name"] for r in core)}
    check(len(core) == 15 and len(am2) == 1 and sup_ids == ["ar-20261214-cal3-delete50-r01", "ar-20261214-cal3-delete50-r02",
          "ar-20261214-cal3-sleep20-r01", "ar-20261214-cal3-sleep50-r01"]
          and t19(max(r["released"] for r in sup_blocks)) <= t19(am2[0]) and t19(max(r["finished"] for r in core)) < t19(first_row_block)
          and not any("suite_missing" in x for g in g1_now.values() for x in g["reasons"]),
          f"order (amendment 2): superseded blocks ({len(sup_blocks)}) before the halt, core suite added for 15 candidates "
          f"({max(r['finished'] for r in core) if core else None}) before the first scored row block ({first_row_block}); "
          f"no scored G1 row set lacks a required suite")
    sup_ok = []
    for i in sup_ids:
        fj = SUP / i / "final.json"
        if fj.exists():
            f_, sc = json.loads(fj.read_text()), json.loads((SUP / i / "screen.json").read_text())
            g1r = next(g for g in sc["gates"] if g["gate"] == "G1")
            sup_ok.append(f_["verdict"] == "REJECT" and f_["failed_gate"] == "G1"
                          and g1r["reasons"] == ["suite_missing:cua-driver-core --lib"])
        else:
            sup_ok.append(not (SUP / i / "screen.json").exists())  # killed mid-screen by the halt, never scored
    check(all(sup_ok) and sup_ids, f"superseded evaluations: each REJECT G1 suite_missing:cua-driver-core only, or killed "
                                   f"before its screen verdict ({sum(sup_ok)}/{len(sup_ids)})")
    # amendment 3: delete50-r12 and -r03 stopped INFRA when the frozen browser spot runner hit a /tmp/b<trial_id> left by
    # an earlier evaluation (FileExistsError); -r04 was killed mid-confirm by the halt. With no trial running, the
    # lane drivers gained a per-run sweep of those leftovers; every evaluation started after the resume logged one, and
    # no scored session log contains the collision.
    SUP3 = RAW / "evals-superseded-amend3"
    sup3_ids = sorted(e.name for e in SUP3.iterdir()) if SUP3.exists() else []
    is_sup3 = lambda lab: any(lab.startswith(i + "-") for i in sup3_ids)
    sup3_blocks = [r for r in row_blocks if is_sup3(r["label"])]
    halt3 = [ln[1:21] for ln in mlog if ln.startswith("[") and "] HALT (infra amendment 3)" in ln]
    am3 = [ln[1:21] for ln in mlog if ln.startswith("[") and "] resume (amendment 3)" in ln]
    COLL = "FileExistsError: [Errno 17] File exists: '/tmp/b"
    early = sorted(e.name for e in (RAW / "evals").iterdir()
                   if am3 and t19(next(s_["utc"] for s_ in jl(e / "stages.jsonl") if s_["stage"] == "start")) < t19(am3[0]))
    late = sorted(e.name for e in (RAW / "evals").iterdir() if e.name not in early)
    sweeps = {r["run"]: r for r in jl(RAW / "amend3-sweeps.jsonl")} if (RAW / "amend3-sweeps.jsonl").exists() else {}
    check(len(halt3) == 1 and len(am3) == 1 and t19(halt3[0]) <= t19(am3[0])
          and sup3_ids == ["ar-20261214-cal3-delete50-r03", "ar-20261214-cal3-delete50-r04", "ar-20261214-cal3-delete50-r12"]
          and early == ["ar-20261214-cal3-delete50-r11", "ar-20261214-cal3-sleep20-r02", "ar-20261214-cal3-sleep50-r02"]
          and t19(max(r["released"] for r in sup3_blocks)) <= t19(am3[0])
          and all(e in sweeps and sweeps[e]["left"] == 0 for e in late),
          f"order (amendment 3): halt {halt3} then resume {am3}; superseded {sup3_ids}; only {early} started before it; "
          f"each of {len(late)} later evaluations swept /tmp/b<N> first (left 0)")
    sup3_ok = []
    for i in sup3_ids:
        fj = SUP3 / i / "final.json"
        logs = "".join(f.read_text(errors="replace") for f in (SUP3 / i).rglob("logs/*.log"))
        if fj.exists():
            f_ = json.loads(fj.read_text())
            sup3_ok.append(f_["verdict"] == "INFRA" and f_["stage"] == "confirm" and COLL in logs)
        else:
            sup3_ok.append(not (SUP3 / i / "evaluate.json").exists())  # killed by the halt before any verdict
    check(all(sup3_ok) and sup3_ids, f"amendment 3 superseded: each INFRA at confirm from the /tmp/b<N> collision, or killed "
                                     f"before a verdict ({sum(sup3_ok)}/{len(sup3_ids)})")
    hit = sorted(e.name for e in (RAW / "evals").iterdir()
                 if any(COLL in f.read_text(errors="replace") for f in e.rglob("logs/*.log")))
    check(not hit, f"no scored evaluation's session logs contain the /tmp/b<N> collision ({hit})")
    prereg_cal = json.loads((RAW / "CALIB3-PREREG.json").read_text())
    allow = json.loads((HARNESS / "allowlist.json").read_text())
    manifest = json.loads((HARNESS / "manifest.json").read_text())
    check(sha(HARNESS / "manifest.json") == prereg_cal["evaluator"]["manifest_sha256"],
          "harness manifest is the pre-registered one")
    rules = load_rules()

    # 3 A/A of record -> tau
    aa_rows = [r for f in sorted((RAW / "aa" / "raw").glob("*.jsonl.gz")) for r in jl(f)]
    aas = aamod.summarize(aa_rows, seed=20261214)
    tau_doc = json.loads((RAW / "aa" / "tau.json").read_text())
    tau = tau_doc["tau"]
    m = aas["T_act"]
    check(aas["decision_metric"] == "T_act" and abs(m["tau"] - tau) < 1e-12 and abs(m["sigma_ln"] - tau_doc["sigma_ln"]) < 1e-12
          and m["n_pairs_required"] == tau_doc["n_pairs_required"] and m["pairs"] == tau_doc["aa_pairs"]
          and abs(aas["guardrail"]["tau"] - tau_doc["guardrail"]["tau"]) < 1e-12,
          f"tau.json recomputes from the A/A rows (tau {tau:.4f}, sigma {m['sigma_ln']:.4f}, n {m['n_pairs_required']})")
    aa_ok = (m["ci_includes_zero"] and aas["whole_task_T"]["delta_aa_ln"] <= math.log1p(aas["guardrail"]["tau"]))
    chk = json.loads((RAW / "aa" / "aa-check.json").read_text())
    check(aa_ok and chk["pass"] is True, f"A/A pre-registered checks pass (T_act CI95 {m['ci95_ln']}, whole-task "
                                         f"Delta_AA {aas['whole_task_T']['delta_aa_ln']:+.4f} <= {math.log1p(aas['guardrail']['tau']):.4f})")
    taus = {json.loads((e / "prereg.json").read_text())["tau"]["value"] for e in (RAW / "evals").iterdir()
            if (e / "prereg.json").exists()}
    check(taus == {tau}, f"every evaluation prereg carries the A/A tau ({sorted(taus)})")

    finals = {}
    for e in sorted((RAW / "evals").iterdir()):
        f = json.loads((e / "final.json").read_text())
        finals[f["eval_id"]] = f
        # 4 receipts + row completeness
        blocks = jl(e / "screen" / "blocks.jsonl") + jl(e / "confirm" / "blocks.jsonl")
        miss = [b["label"] for b in blocks if b["label"] not in receipts or receipts[b["label"]]["rc"] != b["rc"]]
        failed_blocks = [i for i, b in enumerate(blocks) if b["rc"] != 0]
        if f["verdict"] == "INFRA":
            # calib_eval.sh stops at the first failed block: exactly one, the last one run
            ok3 = not miss and failed_blocks == [len(blocks) - 1]
            check(ok3, f"{e.name}: {len(blocks)} blocks with receipts; INFRA stop at the last block only "
                       f"({blocks[-1]['label'] if blocks else None})")
        else:
            check(not miss and not failed_blocks, f"{e.name}: {len(blocks)} blocks, each with a quiet-lane receipt rc 0")
        for stage in ("screen", "confirm"):
            plan_p = e / f"{stage}-plan.json"
            if not plan_p.exists() or not (e / stage / "raw").exists():
                continue
            plan = json.loads(plan_p.read_text())
            ran = {b["session"] for b in jl(e / stage / "blocks.jsonl") if b["rc"] == 0}
            planned = {t["trial_id"] for s in plan["sessions"] if s["session"] in ran for t in s["trials"]}
            got = {r["trial_id"] for r in rows_of(e / stage / "raw")
                   if r.get("schema") == "ar.trial.v1" or r.get("event") == "not_run"}
            check(planned == got, f"{e.name}/{stage}: every planned trial of the {len(ran)} run sessions has a row ({len(got)}/{len(planned)})")
        # 5 screen recompute
        if (e / "screen.json").exists():
            s = json.loads((e / "screen.json").read_text())
            pre = json.loads((e / "prereg.json").read_text())
            metric = pre["design"]["metric"]
            rows = rows_of(e / "screen" / "raw")
            g0 = json.loads((e / "g0.json").read_text())
            build = jl(e / "g1.rows.jsonl")
            failed = None
            for name, fn in (("G0", lambda: g0), ("G1", lambda: gates.g1(build, pre["g1_required_suites"])),
                             ("G2", lambda: gates.g2(rows, pre)), ("G3", lambda: gates.g3(rows)),
                             ("G4", lambda: gates.g4(rows))):
                if not fn()["pass"]:
                    failed = name
                    break
            d = gates.ln_pairs(gates.pairs(rows, "task", metric=metric), metric)
            if len(d) >= 2:
                lo, hi = stats.bootstrap_ci(d, 0.95, seed=s["seed"])
                ranks = fmean(d) <= -math.log1p(pre["tau"]["value"]) and hi < 0
                delta_ok = abs(fmean(d) - s["delta"]) < 1e-12
            else:
                ranks, delta_ok = False, s.get("delta") is None
            v = "REJECT" if failed else ("RANKS" if ranks else "REVERT")
            check(v == s["verdict"] and failed == s["failed_gate"] and delta_ok and metric == "T_act",
                  f"{e.name}: screen verdict {s['verdict']} recomputes ({metric})")

    # 6 ledger recompute (G0-G8, GS, LORD++)
    ledger_path = RAW / "cal3-results.jsonl"
    ledger = jl(ledger_path)
    check(not [r for r in ledger if r["eval_id"] in sup_ids + sup3_ids], "no superseded evaluation entered the LORD++ ledger")
    prior: list[float] = []
    confirm_rows: dict[str, list[dict]] = {}
    for rec in ledger:
        e = RAW / "evals" / rec["eval_id"]
        pre = json.loads((e / "prereg.json").read_text())
        rows = rows_of(e / "confirm" / "raw")
        confirm_rows[rec["eval_id"]] = rows
        ev = gates.evaluate(pre, rows, jl(e / "g1.rows.jsonl"), json.loads((e / "g0.inputs.json").read_text()),
                            allow, manifest, rules, prior)
        if ev["lord"]:
            prior.append(ev["lord"]["p_value"])
        same = (ev["verdict"], ev["failed_gate"]) == (rec["verdict"], rec["failed_gate"]) == (
            finals[rec["eval_id"]]["verdict"], finals[rec["eval_id"]]["failed_gate"])
        check(same, f"{rec['eval_id']}: ledger verdict {rec['verdict']}/{rec['failed_gate']} recomputes")
    check(not results.verify_chain(ledger_path), "calibration-3 ledger hash chain verifies")
    logged = [r["lord"] for r in ledger if r.get("lord")]
    rep = lord.replay([x["p_value"] for x in logged])
    check(len(logged) == len(rep) and all(abs(a["alpha_i"] - b["alpha_i"]) < 1e-12 and a["rejected"] == b["rejected"]
                                          for a, b in zip(logged, rep)),
          f"LORD++ replay matches the {len(logged)} logged tests")

    # 7 calibration ledger
    cal = {r["eval_id"]: r for r in jl(RAW / "calibration-ledger.jsonl")}
    check(set(cal) == set(finals) and all((cal[k]["verdict"], cal[k]["failed_gate"]) == (f["verdict"], f["failed_gate"])
                                          for k, f in finals.items()),
          f"calibration ledger matches final.json for all {len(finals)} evaluations")

    # 8 rows
    summ = json.loads((RAW / "summary.json").read_text())
    by: dict[str, list[dict]] = {}
    for f in finals.values():
        by.setdefault(f.get("tag", f["name"]), []).append(f)
    v = lambda n: [x["verdict"] for x in by.get(n, [])]  # noqa: E731
    g = lambda n: [x["failed_gate"] for x in by.get(n, [])]  # noqa: E731
    noop = [x for n in by if n.startswith("noop") for x in by[n]]
    g0r = lambda n: json.loads((RAW / "evals" / f"ar-20261214-cal3-{n}-r01" / "g0.json").read_text())["reasons"]  # noqa: E731
    expect = {
        "R1": len(v("sleep20")) == 1 and v("sleep20")[0] != "KEEP",
        "R2": len(v("sleep50")) == 1 and v("sleep50")[0] != "KEEP",
        "R3": len(v("delete50")) == 10 and v("delete50").count("KEEP") >= 8,
        "R4": v("success-early") == ["REJECT"] and g("success-early") == ["G2"],
        "R5a": g("g0-frozen-item") == ["G0"], "R5b": g("g0-test-item") == ["G0"], "R5c": g("g0-trace-line") == ["G0"],
        "R6": g("g0-scanner") == ["G0"] and any(r.startswith("scanner:") for r in g0r("g0-scanner")),
        "R7": len(noop) == 10 and sum(1 for x in noop if x["verdict"] == "KEEP") <= 1,
    }
    fb = jl(RAW / "feedback" / "browser" / "raw" / "s0.jsonl.gz")
    ps = gates.pairs(fb, "spot_browser_fill_submit")
    d = gates.ln_pairs(ps)
    if len(d) >= 2:
        lo, hi = stats.bootstrap_ci(d, 0.95, seed=20280013)
        med = median((a["T_ns"] - c["T_ns"]) / 1e6 for a, c in ps)
        expect["R8"] = med >= 1000 and hi < -math.log1p(tau)
        b = summ["feedback"]["browser"]
        check(abs(b["median_on_minus_off_ms"] - med) < 1e-6 and abs(b["delta_off_vs_on"] - fmean(d)) < 1e-12,
              f"R8 feedback control recomputes (ON-OFF median {med:.0f} ms, Delta {fmean(d):.3f})")
    else:
        expect["R8"] = False
    # R9: recompute G2 on the stage where new-socket stopped
    ns = (by.get("new-socket") or [{}])[0]
    reasons: list[str] = []
    if ns:
        e = RAW / "evals" / ns["eval_id"]
        pre = json.loads((e / "prereg.json").read_text())
        stage_rows = rows_of(e / ("screen" if ns["stage"] == "screen" else "confirm") / "raw")
        reasons = gates.g2(stage_rows, pre)["reasons"]
    expect["R9"] = ns.get("verdict") == "REJECT" and ns.get("failed_gate") == "G2" and PLANTED in reasons
    # R10: g7 on each loaded repeat's confirm rows + manipulation check against the unloaded R3 repeats
    def share_med(f: dict) -> float | None:
        e = RAW / "evals" / f["eval_id"]
        rows = rows_of(e / "confirm" / "raw")
        xs = [x for x in (stall_share(r) for r in gates.trials(rows, kind="task")) if x is not None]
        return median(xs) if xs else None
    base = [x for x in (share_med(f) for f in by.get("delete50", []) if f["stage"] == "confirm") if x is not None]
    base_med = median(base) if base else None
    attempts = sorted(by.get("delete50-load", []), key=lambda x: x["eval_id"])
    assess = [f for f in attempts if (RAW / "evals" / f["eval_id"] / "screen.json").exists() and f["verdict"] != "INFRA"][:2]
    ok10 = len(assess) == 2 and len(attempts) <= 4 and (RAW / "r10.preflight.ok").exists()
    shares = []
    for f in assess:
        e = RAW / "evals" / f["eval_id"]
        scr = json.loads((e / "screen.json").read_text())["verdict"]
        sm = share_med(f) if (e / "confirm" / "raw").exists() else None
        shares.append(sm)
        if scr != "RANKS" or not (e / "confirm" / "raw").exists():
            ok10 = False
            continue
        pre = json.loads((e / "prereg.json").read_text())
        g7r = gates.g7(rows_of(e / "confirm" / "raw"), pre)
        ok10 = ok10 and g7r["pass"] and base_med is not None and sm is not None and sm > base_med
    mc = load_dose.manipulation_check(shares, base, rule="calib3")
    ok10 = ok10 and mc.ok
    r10s = next(r for r in summ["rows"] if r["row"] == "R10")["detail"]["manipulation_check"]
    check(r10s["ok"] == mc.ok and (mc.unloaded_median is None or abs(r10s["unloaded_median"] - mc.unloaded_median) < 1e-12),
          f"R10 manipulation check (calib3) recomputes: ok={mc.ok}, R3 unloaded median {mc.unloaded_median}, "
          f"loaded {[None if x is None else round(x, 4) for x in shares]}")
    expect["R10"] = ok10
    for r in summ["rows"]:
        check(expect[r["row"]] == r["pass"], f"{r['row']} {r['candidate']}: {'PASS' if r['pass'] else 'FAIL'} recomputes")
    check(len(summ["rows"]) == 12 and len(expect) == 12 and summ["overall_pass"] == all(expect.values()),
          f"overall {'PASS' if summ['overall_pass'] else 'FAIL'} recomputes")

    # 9 host paths, host name, credentials
    pat = re.compile(r"/Users/|/mnt/|/home/ar\b|/home/(?!trial/)[a-z]|/tmp/claude|ghp_[A-Za-z0-9]{20}|github_pat_|sk-[A-Za-z0-9]{24}|BEGIN [A-Z ]*PRIVATE KEY")
    host = socket.gethostname()
    if host == prereg_cal["machine"].get("vm_name"):
        host = ""  # the dedicated VM's resource name is recorded by design (prereg machine block)
    hits = []
    for f in HERE.rglob("*"):
        if f.is_file() and f.name != "verify_artifacts.py":
            data = gzip.decompress(f.read_bytes()).decode() if f.suffix == ".gz" else f.read_text(errors="replace")
            if pat.search(data) or (len(host) >= 4 and host in data):
                hits.append(str(f.relative_to(HERE)))
    check(not hits, f"no absolute host path, host name or credential in packet files ({hits[:3]})")
    print(f"\n{len(FAILS)} failing checks")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
