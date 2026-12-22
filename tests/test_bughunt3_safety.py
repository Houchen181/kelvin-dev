"""Bug hunt 3, safety gate, run engine and lab core: an auto range in nanoamps that rounding widened, auto mode and the
envelope raising a stopped plan's on_abort after a person's Stop, a lab watch whose then: a stop's hold undid, Hands on
the sample that left a held excitation on, a set point lowered with its heater off waited on for ten minutes, and a
plan's settle and stabilize that took inf and NaN."""
import math

import pytest

from labharness import ScriptedApprover
from labharness.labconfig import Allowed, Envelope
from labharness.monitor import Monitor, Watch
from labharness.plans import PlanError, load_plan
from simlab import build_virtual_lab


def runtime(tmp_path, answers=()):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover(list(answers)), tmp_path / "data", None)


def stop_at_point(engine, gate, k):
    """A person's Stop as the run's k-th point is taken."""
    def progress(event):
        if event.get("event") == "point" and event.get("done") == k:
            gate.request_abort()
    engine.progress = progress


# ------------------------------------------------------------------- 1. a range's rounding is the range's own

def test_a_range_in_nanoamps_covers_no_value_past_it():
    """Allowed.covers rounded by 1e-9 in the drive's own unit at least: in amps that is a whole nanoamp, so an auto range
    of [1, 2] nA covered 2.9 nA and one of ±10 pA covered 1 nA."""
    assert not Allowed(lo=1e-9, hi=2e-9).covers(2.9e-9)
    assert not Allowed(lo=-1e-11, hi=1e-11).covers(1e-9)
    assert not Allowed(lo=1e-9, hi=1e-9).covers(1.99e-9)
    assert Allowed(lo=1e-9, hi=2e-9).covers(2e-9 * (1 + 1e-12))          # a value's last digits still count
    assert Allowed(lo=-5, hi=5).covers(5 + 1e-12) and not Allowed(lo=-5, hi=5).covers(5.001)
    assert Allowed(lo=0, hi=0).covers(0) and Allowed(lo=0, hi=1e-9).covers(-1e-30)


def test_auto_mode_asks_for_a_compliance_past_its_auto_range_in_nanoamps(lab, make_gate):
    gate, approver = make_gate([False])
    lab.config.instruments["smu"].auto["compliance_I"] = Allowed(lo=1e-9, hi=2e-9)
    assert gate.set("smu", "compliance_I", 1e-9).ok                      # toward safe
    gate.auto = True
    r = gate.set("smu", "compliance_I", 2.9e-9)
    assert r.action == "declined" and len(approver.requests) == 1
    assert "leaves its auto range" in str(approver.requests[0])
    assert lab.read("smu", "compliance_I") == 1e-9


def test_the_envelope_covers_no_compliance_past_it_in_nanoamps(lab, make_gate):
    gate, approver = make_gate([False])
    lab.config.instruments["smu"].trust = "envelope"
    gate.envelope = Envelope("p", {"smu.compliance_I": Allowed(lo=1e-9, hi=1e-9)})
    assert gate.set("smu", "compliance_I", 1e-9).ok
    r = gate.set("smu", "compliance_I", 1.99e-9)
    assert r.action == "declined" and len(approver.requests) == 1
