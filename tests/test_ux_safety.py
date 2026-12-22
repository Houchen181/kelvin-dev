"""Ten simulated researchers on the safety gate, Stop and the approval cards (2026-12-22): a queued plan's on_abort that
went up again after a person's Stop under the queue's approval, cards silent about on_abort, a stale "still on" after a
Stop, a scan the queue's card covered asking again, an on_abort card after a trip with no context, a raw chain sent part
by part, a reset under Hands on the sample, an interlock shown only after a yes, and the cards' wording."""
import threading
import time

import pytest

from labharness import ScriptedApprover
from simlab import build_virtual_lab


def runtime(tmp_path, answers=(), lab=None):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    return LabRuntime(lab or build_virtual_lab(seed=1), ScriptedApprover(list(answers)), tmp_path / "data", None)


def stop_at_point(engine, gate, k, stop=None):
    """A Stop as the run's k-th point is taken (stop: how, else the gate's own)."""
    def progress(event):
        if event.get("event") == "point" and event.get("done") == k:
            (stop or gate.request_abort)()
    engine.progress = progress


def wait_until(check, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return check()


PUSH = """plan: push
setup: { smu.output: on }
sweep: { smu.V: {from: 0, to: 3, step: 0.5} }
settle: 0.1
measure: [smu.I]
on_abort: { smu.output: on, smu.V: 8 }"""


# ------------------------------------------------------------------- S1. nothing goes up after a Stop, in a queue too

def test_a_queued_plans_on_abort_moves_nothing_away_from_safe_after_a_persons_stop(tmp_path):
    """Sam's queue: a person's Stop mid-sweep, then the plan's on_abort switched the output on and ramped the gate to
    8 V "(queue approval)". The queue's standing approval stands in for no yes after a Stop: both are declined."""
    rt = runtime(tmp_path, [True])                                   # the queue's card; any other card fails the test
    rt.queue_add(PUSH)
    stop_at_point(rt.engine, rt.gate, 2, lambda: rt.stop("human (portal)", report=False))
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(60)
    [item] = rt.queue.items
    assert item.status == "stopped", item.message
    assert rt.lab.read("smu", "V") == 0 and rt.lab.read("smu", "output") is False
    assert "(queue approval)" not in item.message
    assert "declined: smu.output stays off (a person pressed Stop" in item.message
    assert len(rt.gate.approver.requests) == 1

