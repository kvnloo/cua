"""Downstream only: one resettable, loopback-only jev-use fixture. No Driver or model.

Only the fixed logical contract survives a task. A new document, unique controls,
current candidate, and a same-turn DOM check are required for each mutation.
"""

from __future__ import annotations

import dataclasses
import json
import os
import random
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "python")]
from fixture_server import FixtureServer, FixtureState
from guarded_completion import plan_guarded_completion, resolve_guarded_completion
from jev_adapter import choose_mock_for_task
from tasks import FixtureFormTask, fixture_sources

clock = time.perf_counter_ns
TYPE, SUBMIT = "type-verification-value", "submit-form"
NORMAL, GUARD, COMPILED = "M0L", "G0L", "C0L"
ARMS = tuple(a + b + c for a in "MGC" for b in "01" for c in "LDRE")
FAULTS = (
    "foreign_task",
    "missing",
    "duplicate",
    "label",
    "modal",
    "old_value",
    "ambiguous_field",
    "generation",
    "session",
    "ref_reuse",
    "changed_value",
    "late_duplicate",
    "reset_at_click",
    "lost_ack",
)


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


@dataclasses.dataclass(frozen=True)
class Recipe:
    task: str
    steps: tuple[str, str]
    parameter: str = "verification_token"
    preconditions: tuple[str, str] = ("unique empty field", "fresh submit + exact value")
    postcondition: str = "state submitted exactly once with required value"
    fallback: str = "stop; reconcile before any new action"


def compile_verified(row):
    require(
        row["verified"]
        and row["arm"] == NORMAL
        and row["writes"] == 1
        and row["decisions"] == 2
        and row["steps"] == [TYPE, SUBMIT],
        "training failed",
    )
    return Recipe(row["task"], tuple(row["steps"]))


class CountingState(FixtureState):
    def __init__(self):
        super().__init__()
        self.notice = threading.Event()
        self.writes = 0

    def submit(self, value):
        self.writes += 1
        super().submit(value)
        self.notice.set()

    def reset(self):
        super().reset()
        self.notice.clear()
        self.writes = 0


@contextmanager
def browser():
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
    with FixtureServer(("127.0.0.1", 0)) as server, sync_playwright() as pw:
        server.state = CountingState()
        t = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        t.start()
        try:
            b = pw.chromium.launch(
                headless=True,
                chromium_sandbox=True,
                args=[
                    "--disable-background-networking",
                    "--proxy-server=direct://",
                    "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
                ],
            )
            try:
                page = b.new_page(service_workers="block")
                page.set_default_timeout(3000)
                yield page, server, b.version
            finally:
                b.close()
        finally:
            server.shutdown()
            t.join(2)


# Fixture adapter, not a general DOM resolver. Each call validates the whole small form.
# The submit check and click are one JS turn; no saved handle authorizes an input.
DOM = r"""({url,epoch,op,value,fused,fault}) => {
  const all = s => [...document.querySelectorAll(s)];
  if (op === 'submit' && fault === 'reset_at_click') document.querySelector('input').value = '';
  function bind(expected) {
    const [f] = all('form'), [i] = all('input'), [b] = all('button');
    if (location.href !== url || window.fixtureGeneration !== epoch ||
        all('dialog,[role=dialog],[aria-modal=true],iframe').length ||
        all('form').length !== 1 || all('input').length !== 1 || all('button').length !== 1 ||
        f.elements.length !== 2 || i.form !== f || b.form !== f || f.action !== url+'submit' ||
        f.method !== 'post' || f.target || b.hasAttribute('formaction') || b.hasAttribute('formtarget') ||
        i.name !== 'value' || i.type !== 'text' || i.value !== expected || i.readOnly ||
        i.getAttribute('aria-label') !== 'verification value' || b.type !== 'submit' ||
        b.textContent.trim() !== 'Submit' || [i,b].some(e => e.matches(':disabled') ||
            !e.checkVisibility({visibilityProperty:true,opacityProperty:true}))) return null;
    return {i,b};
  }
  let pair = bind(op==='submit' || op==='after' ? value : '');
  if (!pair) return null;
  if (op==='submit') {pair.b.click(); return true;}
  if (op==='type') {
    pair.i.value = value;
    pair.i.dispatchEvent(new Event('input', {bubbles:true}));
    if (fault==='late_duplicate') pair.b.after(pair.b.cloneNode(true));
    if (fault==='changed_value') pair.i.value = 'other';
    if (fault==='generation') window.fixtureGeneration = 'replaced';
    if (!fused) return true;
    pair = bind(value);
    if (!pair) return null;
  }
  return [{role:'textbox',name:pair.i.getAttribute('aria-label'),value:pair.i.value},
          {role:'button',name:pair.b.textContent.trim()}];
}"""

SETUP = r"""({epoch,fault,pad,shift}) => {
  window.fixtureGeneration = epoch;
  const i = document.querySelector('input'), b = document.querySelector('button');
  for(let n=0; n<pad; n++) {const e=document.createElement('span');e.textContent='item '+n;i.form.before(e);}
  if(shift) {i.before(b); i.placeholder='組 Ω';}
  if(fault==='missing') b.remove();
  if(fault==='duplicate') b.after(b.cloneNode(true));
  if(fault==='ambiguous_field') i.after(i.cloneNode(true));
  if(fault==='label') b.textContent='Cancel';
  if(fault==='modal') document.body.append(document.createElement('dialog'));
  if(fault==='old_value') i.value='preexisting';
}"""


def attempt(env, arm, recipe=None, *, layout=0, shift=False, fault=""):
    require(arm in ARMS and fault in ("", *FAULTS), "unknown variant")
    page, server, _ = env
    url = f"http://127.0.0.1:{server.server_port}/"
    epoch = uuid.uuid4().hex
    task = FixtureFormTask(("組Ω-" if shift else "test-") + uuid.uuid4().hex, fixture_url=url)
    start = clock()
    task.reset()
    require(task.read_oracle()["submitted"] is None and server.state.writes == 0, "unclean reset")
    page.goto(url, wait_until="load")
    page.evaluate(SETUP, {"epoch": epoch, "pad": layout, "shift": shift, "fault": fault})
    ready = clock()
    r = {
        "arm": arm,
        "task": task.id,
        "fault": fault,
        "layout": layout,
        "shift": shift,
        "decisions": 0,
        "dispatches": 0,
        "steps": [],
        "setup_ns": ready - start,
        "phases": {},
        "reason": "",
    }

    def dom(op):
        r["dispatches"] += 1
        return page.evaluate(
            DOM,
            {
                "url": url,
                "epoch": epoch,
                "op": op,
                "value": task.token,
                "fused": arm[1] == "1",
                "fault": fault,
            },
        )

    def sources(refs, seq):
        for j, item in enumerate(refs):
            item["ref"] = f"{epoch}:{seq}:{j}"
        return fixture_sources({"target_id": epoch, "tab_id": epoch, "refs": refs})

    def pick(src, step, plan=None):
        cs = task.candidates(src)
        if step and arm[0] != "M":
            return resolve_guarded_completion(
                plan, task, src, cs, session="replaced" if fault == "session" else epoch
            ).candidate
        if arm[0] == "C":
            selected = recipe.steps[step]
        else:
            r["decisions"] += 1
            selected = choose_mock_for_task(task, src, cs, [])[0]
        hits = [c for c in cs if c.id == selected and c.source == "page"]
        return hits[0] if len(hits) == 1 else None

    requested = "unrelated" if fault == "foreign_task" else task.id

    def run():
        if requested != task.id or (arm[0] == "C" and recipe != Recipe(task.id, (TYPE, SUBMIT))):
            return "scope"
        refs = dom("before")
        if not refs:
            return "initial_binding"
        src = sources(refs, 1)
        first = pick(src, 0)
        if (
            not first
            or first.id != TYPE
            or first.tool != "browser_type"
            or first.arguments
            != {
                "target_id": epoch,
                "tab_id": epoch,
                "ref": refs[0]["ref"],
                "text": task.token,
                "replace": True,
            }
        ):
            return "first_candidate"
        plan = None if arm[0] == "M" else plan_guarded_completion(task, src, first, session=epoch)
        if arm[0] != "M" and not plan:
            return "plan"
        first_bound = clock()
        r["phases"]["bind"] = first_bound - ready
        fresh = dom("type")
        r["steps"].append(TYPE)
        if arm[1] == "0" and fresh:
            fresh = dom("after")
        if not fresh:
            return "changed"
        after = sources(fresh, 1 if fault == "ref_reuse" else 2)
        second = pick(after, 1, plan)
        if (
            not second
            or second.id != SUBMIT
            or second.tool != "browser_click"
            or second.arguments
            != {
                "target_id": epoch,
                "tab_id": epoch,
                "ref": f"{epoch}:2:1",
                "input_route": "dom_event",
            }
        ):
            return "completion"
        if arm[0] == "M" and fault == "session":
            return "session"
        bound = clock()
        r["phases"]["fill_rebind"] = bound - first_bound
        if not dom("submit"):
            return "last_moment_change"
        r["steps"].append(SUBMIT)
        # Skip consuming the browser acknowledgement in the uncertain-delivery control.
        # An instrumented server wake is advisory only: verify through /state in every arm.
        if fault == "lost_ack" or arm[2] == "E":
            require(server.state.notice.wait(2), "no receipt; do not retry")
        else:
            page.wait_for_url(
                url + "submit",
                wait_until={"L": "load", "D": "domcontentloaded", "R": "commit"}[arm[2]],
            )
        r["phases"]["submit_wait"] = clock() - bound
        return "reconcile" if fault == "lost_ack" else "complete"

    r["reason"] = run()
    t = clock()
    r["verified"] = task.classify(task.read_oracle(), steps=len(r["steps"])) == "verified"
    end = clock()
    if SUBMIT in r["steps"] and (arm[2] != "L" or fault == "lost_ack"):
        page.wait_for_url(url + "submit", wait_until="load")
    r.update(
        writes=server.state.writes, ns=end - ready, total_ns=end - start, cycle_ns=clock() - start
    )
    r["phases"]["oracle"] = end - t
    expected = not fault or fault == "lost_ack"
    require(
        r["verified"] == expected
        and (expected or task.read_oracle()["submitted"] is None)
        and (fault not in FAULTS[:7] or not r["steps"])
        and r["writes"] == int(expected)
        and (SUBMIT in r["steps"]) == expected
        and (not expected or r["steps"] == [TYPE, SUBMIT]),
        "effect mismatch: " + str(r),
    )
    return r


def admission(env):
    training = attempt(env, NORMAL)
    start = clock()
    recipe = compile_verified(training)
    elapsed = clock() - start
    replay = attempt(env, COMPILED, recipe, layout=3)
    require(replay["verified"] and not replay["decisions"], "admission failed")
    return recipe, {
        "training": training,
        "compile_ns": elapsed,
        "admission": replay,
        "recipe": dataclasses.asdict(recipe),
    }


def main():
    with browser() as env:
        recipe, audit = admission(env)
        audit["browser"] = env[2]
        audit["controls"] = [
            attempt(env, arm, recipe, fault=f) for arm in (NORMAL, GUARD, COMPILED) for f in FAULTS
        ]
        rng = random.Random(127)
        audit["warm"] = [
            attempt(env, arm, recipe, layout=i, shift=bool(i % 2))
            for i in range(24)
            for arm in rng.sample([NORMAL, GUARD, COMPILED], 3)
        ]
        print(json.dumps(audit, sort_keys=True))


if __name__ == "__main__":
    main()
