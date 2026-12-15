#!/usr/bin/env python3
"""Which lib suites G1 must run for a candidate (F7).

g1-all.sh / tests-in-session.sh used to compile and run BOTH `cua-driver-core` and `platform-linux`
for every candidate. A G0-passing diff only touches allowlisted items, all in `platform-linux`; the
core crate is then byte-identical to the champion's, and re-running its (fleet-load-sensitive) suite
adds only flake exposure. The rule is the crate dependency graph (platform-linux depends on
cua-driver-core): a candidate must pass the suite of every crate it changed plus every dependent.
Any path outside a known crate (Cargo.lock, tools, harness...) falls back to the full set.

usage: g1_scope.py [--pkgs | --suites] <changed path>...      (paths from stdin when none are given)
  --suites  one required-suite id per line, e.g. "platform-linux --lib" (default)
  --pkgs    one cargo package name per line, e.g. "platform-linux"
"""

from __future__ import annotations

import argparse
import re
import sys

# crate -> crates that depend on it (they must be re-tested when it changes)
DEPENDENTS = {"cua-driver-core": ("platform-linux",), "platform-linux": ()}
FULL = ["cua-driver-core", "platform-linux"]          # build order; also the fallback
_CRATE = re.compile(r"^libs/cua-driver/rust/crates/([^/]+)/")


def packages_for(paths: list[str]) -> list[str]:
    changed: set[str] = set()
    for p in paths:
        m = _CRATE.match(p.strip())
        if not m or m.group(1) not in DEPENDENTS:
            return list(FULL)
        changed.add(m.group(1))
    if not changed:
        return list(FULL)
    need = set(changed)
    for c in changed:
        need.update(DEPENDENTS[c])
    return [c for c in FULL if c in need]


def suites_for(paths: list[str]) -> list[str]:
    return [f"{c} --lib" for c in packages_for(paths)]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pkgs", action="store_true")
    ap.add_argument("--suites", action="store_true")
    ap.add_argument("paths", nargs="*")
    a = ap.parse_args()
    paths = a.paths or [x for x in sys.stdin.read().split() if x]
    out = packages_for(paths) if a.pkgs else suites_for(paths)
    print("\n".join(out))


if __name__ == "__main__":
    main()
