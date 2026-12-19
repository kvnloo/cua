#!/usr/bin/env python3
"""Copy the calibration-3 run (dedicated VM) into the packet directory with VM home paths replaced
(<lanes>, <home>) and raw JSONL gzipped. Run under hostless on the VM. Written after the CALIB3-PREREG freeze
(protocol.analysis); it only copies and redacts, it computes no verdict.

usage: package.py --run-dir D --packet P --quiet-ledger LEDGER --repo CANDIDATE_REPO [--tools-src DIR]

/tmp is NOT rewritten: trial paths under /tmp are evidence (the R9 planted socket reason is a /tmp path).
"""

from __future__ import annotations

import argparse
import gzip
import json
import shutil
import subprocess
from pathlib import Path

HOME = str(Path.home())
SUBS = [(HOME + "/lanes", "<lanes>"), (HOME, "<home>")]
CH = "457bc65d45b2a87ac080b281ea777f8914002c29"
# Post-run packaging fix (2026-12-16, before any harvest): the ledger writes '"label": "..."' with a space, so the
# original substring PREFIXES ('"label":"ar-...') matched 1 of 166 receipts. Filter on the parsed label instead.
# Packaging only: no verdict, gate or prereg value depends on this filter.
PREFIXES = ("ar-20261214-cal3-", "cal3-feedback-")


def clean(text: str) -> str:
    for a, b in SUBS:
        text = text.replace(a, b)
    return text


def put(src: Path, dst: Path, gz: bool = False) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    data = clean(src.read_text(encoding="utf-8", errors="replace"))
    if gz:
        with open(str(dst) + ".gz", "wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as f:
            f.write(data.encode())
    else:
        dst.write_text(data)


def skip(rel: Path) -> bool:
    return any(p in ("work", "chunks") for p in rel.parts) or rel.name in ("scratch-ledger.jsonl", "done")


def copy_tree(src: Path, dst: Path) -> None:
    for f in sorted(src.rglob("*")):
        rel = f.relative_to(src)
        if f.is_file() and not skip(rel):
            put(f, dst / rel, gz=(f.suffix == ".jsonl" and "raw" in rel.parts))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--run-dir", required=True)
    p.add_argument("--packet", required=True)
    p.add_argument("--quiet-ledger", required=True)
    p.add_argument("--repo", required=True)
    p.add_argument("--tools-src", default=None, help="extra driver scripts to disclose (measured.sh)")
    a = p.parse_args()
    D, P = Path(a.run_dir), Path(a.packet)
    raw = P / "raw"
    keep = {"CALIB3-PREREG.json", "CALIB3-PREREG.sha256"}  # committed before any build or trial; never rewritten
    if raw.exists():
        for child in raw.iterdir():
            if child.name in keep:
                continue
            shutil.rmtree(child) if child.is_dir() else child.unlink()
    for name in sorted(keep):
        if not (raw / name).exists():
            raise SystemExit(f"{name} missing from the packet (it must be the committed pre-registration)")
    for name in ("cal3-results.jsonl", "summary.json", "calibration-ledger.jsonl", "submit.log", "run_all.log",
                 "measured.log", "measured2.out", "measured3.out", "measured4.out",
                 "amend3-sweeps.jsonl", "r10.log", "r10.preflight.out", "r10.preflight.ok"):
        if (D / name).exists():
            put(D / name, raw / name)
    for sub in ("aa", "builds", "host", "requests", "g1", "g1-superseded-amend1", "smoke"):
        if (D / sub).exists():
            copy_tree(D / sub, raw / sub)
    for e in sorted((D / "evals").iterdir()):
        if (e / "final.json").exists():
            copy_tree(e, raw / "evals" / e.name)
    for amd in ("amend2", "amend3"):  # infra amendments 2 and 3: superseded evaluations kept, reported, never scored
        sup = D / f"evals-superseded-{amd}"
        for e in sorted(sup.iterdir()) if sup.exists() else []:
            copy_tree(e, raw / f"evals-superseded-{amd}" / e.name)
    for kind in ("browser", "gtk"):
        base = D / "feedback" / kind
        for f in sorted(base.rglob("*")) if base.exists() else []:
            rel = f.relative_to(base)
            if f.is_file() and (rel.parts[0] in ("raw", "logs") or f.name in ("plan.json", "blocks.jsonl")):
                put(f, raw / "feedback" / kind / rel, gz=(rel.parts[0] == "raw" and f.suffix == ".jsonl"))
    lines = [x for x in Path(a.quiet_ledger).read_text().splitlines()
             if x.strip() and str(json.loads(x).get("label", "")).startswith(PREFIXES)]
    (raw / "quiet-lane-receipts.jsonl").write_text(clean("\n".join(lines) + "\n"))
    if a.tools_src:
        for f in sorted(Path(a.tools_src).glob("*.sh")):
            put(f, P / "tools" / "vm-driver" / f.name)
    cands = P / "candidates"
    if cands.exists():
        shutil.rmtree(cands)
    cands.mkdir(parents=True)
    refs = subprocess.run(["git", "-C", a.repo, "for-each-ref", "--format=%(refname:short) %(objectname)",
                           "refs/heads/ar/calib2/"], capture_output=True, text=True, check=True).stdout.split("\n")
    index = []
    for line in filter(None, refs):
        ref, sha = line.split()
        diff = subprocess.run(["git", "-C", a.repo, "diff", "--no-color", f"{CH}..{ref}"], capture_output=True,
                              text=True, check=True).stdout
        name = ref.split("/", 2)[2]
        (cands / f"{name}.diff").write_text(diff)
        index.append({"branch": ref, "commit": sha, "diff": f"candidates/{name}.diff"})
    (cands / "index.json").write_text(json.dumps(index, indent=1) + "\n")
    print(f"packaged {sum(1 for _ in raw.rglob('*') if _.is_file())} raw files, {len(index)} candidate diffs")


if __name__ == "__main__":
    main()
