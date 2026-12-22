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


# ------------------------------------------------------------------- S2. the cards say what on_abort sets, apart

def test_a_plans_card_says_what_its_on_abort_sets_on_a_line_of_its_own(lab, make_engine):
    """Sam's run_plan card said "smu.V: now 0 V, plan uses 0 … 3 V" and nothing of on_abort {smu.output: on, smu.V: 8}."""
    engine, gate, approver = make_engine([False])
    report = engine.run(PUSH)
    assert report.status == "declined"
    [card] = approver.requests
    line = [i for i in card.items if "on_abort" in i]
    assert line == ["If it fails or a guard trips, its on_abort sets smu.output on and smu.V 8 V, away from safe (a "
                    "change of its own then: this approval doesn't cover it; never after a Stop)"], card.items
    assert any("plan uses 0 … 3 V" in i for i in card.items)


def test_validate_plan_shows_the_on_abort_line_too(tmp_path):
    rt = runtime(tmp_path)
    out = rt.validate(PUSH)
    assert "also on its card: If it fails or a guard trips, its on_abort sets smu.output on and smu.V 8 V" in out, out


def test_the_queues_card_keeps_on_abort_out_of_the_runs_ranges_and_still_covers_it(tmp_path):
    """The queue's card said "plan uses 0 … 8 V" for a 0 … 3 V sweep, with no word of on_abort: its 8 V was folded in."""
    rt = runtime(tmp_path, [False])
    rt.queue_add(PUSH)
    out = rt.queue_start()
    assert out.startswith("declined"), out
    [card] = rt.gate.approver.requests
    text = str(card)
    assert "plan uses 0 … 3 V" in text and "0 … 8 V" not in text, text
    assert "If push fails or a guard trips, its on_abort sets smu.output on and smu.V 8 V, away from safe (this " \
           "approval covers it; never after a Stop)" in text
    forecast = rt._queue_forecast(rt.queue.waiting())
    _, grants, _ = rt.gate.plan_approval(rt._queue_drives(rt.queue.waiting()), forecast=forecast, whole_path=True)
    assert grants["smu.V"].covers(8)                                  # after a failure in the night, still covered


def test_an_on_abort_alone_away_from_safe_still_shows_the_queues_card(tmp_path):
    """A measurement whose on_abort alone goes away from safe: its grant is never given without a card."""
    rt = runtime(tmp_path, [False])
    rt.queue_add("plan: look\ntime: { every: 0.1, points: 3 }\nmeasure: [smu.I]\non_abort: { smu.V: 2 }")
    out = rt.queue_start()
    assert out.startswith("declined"), out
    assert "its on_abort sets smu.V 2 V" in str(rt.gate.approver.requests[0])


def test_auto_mode_counts_what_a_plans_on_abort_sets(lab, make_engine):
    """Auto mode approved a 0 … 3 V sweep whose on_abort set 10 V and 2 T ("smu.V stays in its auto range"), while the
    queue's card for the same plan said auto mode doesn't cover it. Now both judge the on_abort's values."""
    engine, gate, approver = make_engine([False])
    gate.auto = True
    plan = dict(plan="gate sweep quick", setup={"smu.output": "on"}, sweep={"smu.V": {"values": [0, 1, 2, 3]}},
                measure=["smu.I"], on_abort={"smu.V": 10, "magnet.B": 2})
    report = engine.run(plan)
    assert report.status == "declined", report.message
    [card] = approver.requests
    said = [i for i in card.items if i.startswith("Auto mode does not cover this run")]
    assert said and "its on_abort: smu.V leaves its auto range" in said[0], card.items
    assert "If it fails or a guard trips, its on_abort sets smu.V 10 V" in str(card)   # magnet.B: held on a stop


def test_auto_mode_still_approves_a_plan_whose_on_abort_stays_in_its_auto_range(lab, make_engine):
    engine, gate, approver = make_engine([])
    gate.auto = True
    plan = dict(plan="gate sweep quick", setup={"smu.output": "on"}, sweep={"smu.V": {"values": [0, 1, 2]}},
                measure=["smu.I"], on_abort={"smu.V": 1})
    report = engine.run(plan)
    assert report.status == "done", report.message
    assert not approver.requests


# ------------------------------------------------------------------- S7. the notice after a Stop says what is on now

def stop_notice(rt):
    """A person's Stop, and its notice of what it left on (_after_stop, waited for)."""
    rt.stop("human (portal)")
    assert wait_until(lambda: (rt.incident or {}).get("kind") == "stop", 10)


def test_the_notice_after_a_stop_drops_what_was_set_to_safe_since(tmp_path, monkeypatch):
    """Tomás set magnet.B to 0 after a Stop, and lab_status still said "AFTER THE STOP …: still on: … magnet.B -1 T"
    above "magnet: B 0 T". The notice says what is on now, by the latest readings, and goes once nothing is."""
    from labharness.agent import runtime as module
    monkeypatch.setattr(module, "LAB_STATUS_S", 0.0)                 # each look reads again: the field moves unasked
    rt = runtime(tmp_path, [True, True, True])
    assert rt.gate.set("smu", "output", True).ok and rt.gate.set("smu", "V", 1.0).ok
    rt.lab.instruments["magnet"].backend.state.update(B=-1.0, B_actual=-1.0)
    stop_notice(rt)
    assert "smu.V 1 V" in rt.incident_lines()[0] and "magnet.B -1 T" in rt.incident_lines()[0]
    assert rt.gate.set("smu", "V", 0).ok
    status = rt.lab_status()
    assert "smu.V 1 V" not in status and "AFTER THE STOP" in status and "smu.output on" in status
    rt.lab.instruments["magnet"].backend.state.update(B=0.5, B_actual=0.5)      # moved, still on: said as it is now
    status = rt.lab_status()
    assert "magnet.B 500 mT" in status and "-1 T" not in status, status
    assert rt.gate.set("smu", "output", False).ok
    rt.lab.instruments["magnet"].backend.state.update(B=0.0, B_actual=0.0)
    status = rt.lab_status()
    assert "AFTER THE STOP" not in status and rt.incident is None, status


def test_hands_on_after_a_stop_leaves_only_what_it_kept_in_the_notice(tmp_path):
    """Sam's notice said "still on: smu.V 8 V, smu.output on … magnet.B 500 mT" after Hands on had sent the smu to safe."""
    rt = runtime(tmp_path, [True, True])
    assert rt.gate.set("smu", "output", True).ok and rt.gate.set("smu", "V", 1.0).ok
    rt.lab.instruments["magnet"].backend.state.update(B=0.5, B_actual=0.5)
    stop_notice(rt)
    rt.hands_on("Sam")
    status = rt.lab_status()
    line = next(l for l in status.splitlines() if l.startswith("AFTER THE STOP"))
    assert "magnet.B 500 mT" in line and "smu." not in line, line
    rt.hands_off("Sam")


# ------------------------------------------------------------------- Q1. one scan, one card

def test_a_scan_that_writes_a_switch_as_a_word_asks_once_in_the_queue(tmp_path):
    """Jordan's scan from the editor (smu.output: 'on', a quoted word) asked twice: the queue's card, then the plan's for
    the same change. The queue granted the word "on"; the run, its values converted (engine.validate), checked True."""
    rt = runtime(tmp_path, [True])                                   # one answer: a second card fails the item
    rt.queue_add("plan: my first IV\nsetup:\n  smu.output: 'on'\nsweep:\n  smu.V:\n    from: 0\n    to: 1\n"
                 "    points: 11\nmeasure:\n- smu.I\n")
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(60)
    [item] = rt.queue.items
    assert item.status == "done", item.message
    [card] = rt.gate.approver.requests
    assert card.title.startswith("Run the queue") and rt.lab.read("smu", "output") is True
