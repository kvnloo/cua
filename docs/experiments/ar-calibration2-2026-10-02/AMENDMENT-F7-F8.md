# Amendment F7/F8 (Wave 2B-3): the as-run calibration-2 tools were fixed after the packet was frozen.

The evaluations in `raw/` ran the tools below with the SHA-256 values in the left column (the pre-fix, as-run files).
`MANIFEST.sha256` now pins the post-fix files; the as-run hashes are kept here so provenance is not lost.

| tool | as-run SHA-256 | post-fix SHA-256 |
|---|---|---|
| `tools/g1-all.sh` | `fed79cc21d6537acb9e3c1cf8675ab2d0bb34bc41d0befab0bdf87aedeaf783d` | `bf6dcfd6401b38baa8b3163e77d7e88fc879ecadc8501b8e741db3a0ca4e85c1` |
| `tools/tests-in-session.sh` | `240e0d94637abe69ad9f0dcb0564aae565f645179ea05f7b3bccc1e010a87e2c` | `6d3f0e96d011244be29b02cd3e86cedb60c94d2c56b2fb913ac7862ed74aa602` |
| `tools/calib_eval.sh` | `387f4b79a1db0dd1743f5b8c620e3f2fcc23fdcc65792bd4e38edff93b3ab97f` | `73ea183686f40a5a06dda489447762b1f78d15cf2689f31156954e2ef65b9c0a` |

Changes: F7 = G1 runs only the crates the diff can change (+ dependents) via `harness/ar/areval/g1_scope.py`, a failed
suite is retried once and gates.g1 accepts fail-then-pass as `flaky_suites`; F8 = `run_blocks.py` retries a session that
died before its first trial row once, and the calib_eval stamps record `retries`. No raw row in this packet was re-run or edited.
