# Can this single jev-use fixture dispense with both choices?

Downstream R2-07 investigation for [the research thread](https://github.com/kvnloo/cua/issues/93) and [whole-task accounting](https://github.com/kvnloo/cua/issues/10). **Not a Driver patch or benchmark of a real model.** This directory adds no CLI switches and changes no defaults. No live accounts or desktop input. The browser is Chromium Headless Shell; a tightly scoped DOM adapter substitutes for Driver. Candidate construction, guarded resolution, deterministic mock chooser, fixture form and HTTP oracle come from jev-use. Synthetic local refs are minted per observation; the adapter does not test Driver token semantics.

## Reproduce

From this directory, using uv and Python 3.11+:

```sh
uv run --no-project --with playwright==1.57.0 playwright install chromium --only-shell
uv run --no-project --with playwright==1.57.0 python -IB probe.py
```

`receipt.json` is one run, not a golden timing threshold. Warm measurement starts on a reset, loaded form, ends on the independent HTTP `/state` oracle and checks exactly one submission. `total_ns` includes setup; `cycle_ns` also charges any outstanding navigation. Browser launch is excluded. `decisions` counts deterministic mock chooser invocations, not model requests. Each trial uses a fresh document, generation and synthetic value. The DOM adapter validates the form again in the same JS turn as each action. Never reuse a recipe as authorization. Missing proof stops this toy routine; no automatic fallback or retry.

| Warm path | Verified | Mock choices | Ready to verified, median |
| --- | ---: | ---: | ---: |
| ordinary M0L | 24/24 | 48 | 6.017 ms |
| guarded G0L | 24/24 | 24 | 6.038 ms |
| compiled C0L | 24/24 | 0 | 5.991 ms |

Training took 16.801 ms, compilation 6.208 µs, clean-reset admission 9.726 ms (ready-to-verified times). No timing or break-even claim: these differences are small, the chooser is a mock, and the fixed series is descriptive. In 39 negative controls there were zero submissions. In three suppressed-ack controls there was exactly one submission each and no replay; the local server event only wakes the reader, not proof. This models ignoring an acknowledgment, not a broken connection. The adapter checks state immediately at action time; it cannot prove stability over an arbitrary subsequent interval.

`attempt()` also exposes independent experimental cuts for paired testing: split (`0`) vs fused (`1`) fill + post-state sample, and browser load (`L`), DOM ready (`D`), navigation commit (`R`) or an instrumented same-process server notice (`E`). E is an instrumented lower-bound probe, not a facility assumed on other sites. Every path still requires an independently verified effect. Re-run on a real isolated Driver and actual provider before considering upstream use.
