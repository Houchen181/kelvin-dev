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


# ------------------------------------------------------------------- 2. nothing goes up after a person's Stop

ON_ABORT_UP = {"plan": "gate_sweep", "setup": {"smu.output": "on"}, "sweep": {"smu.V": {"values": [0.5, 1, 1.5, 2]}},
               "measure": ["smu.I"], "on_abort": {"smu.output": "on", "smu.V": 3}}


def test_auto_mode_never_raises_a_stopped_plans_on_abort_after_a_persons_stop(lab, make_engine):
    """A plan's on_abort that switched the output on and set 3 V ran, auto-approved, right after a person pressed Stop:
    the card it would have shown is declined (gate.ask), and auto mode stands in for no more than a person's yes."""
    engine, gate, approver = make_engine([])                             # any card shown fails the test
    gate.auto = True
    stop_at_point(engine, gate, 2)
    with gate.work_since(gate.stop_generation):                          # as the runtime runs a call of the lab
        report = engine.run(ON_ABORT_UP)
    assert report.status == "aborted"
    assert lab.read("smu", "V") == 0 and lab.read("smu", "output") is False
    assert "auto-approved" not in report.message.split("stop requested")[1]
    # never asked at all after a Stop, on the run as on its rehearsal (0.3.63: engine._on_abort decides it)
    assert "its on_abort's smu.output on, smu.V 3 V not done: after a stop (stop requested)" in report.message
    assert not approver.requests


def test_a_watchs_stop_declines_the_on_abort_and_says_the_watch_not_a_person(lab, make_engine):
    """Any stop since the work began declines its on_abort's move up, and says what stopped it: a lab watch's stop was
    once recorded as "a person pressed Stop", and auto mode's empty reason went into the request."""
    engine, gate, approver = make_engine([])
    gate.auto = True

    def progress(event):
        if event.get("event") == "point" and event.get("done") == 2:
            gate.request_abort("a watch (tc.T_sample above 5 K)")
    engine.progress = progress
    with gate.work_since(gate.stop_generation):
        report = engine.run(ON_ABORT_UP)
    assert report.status == "aborted" and lab.read("smu", "V") == 0 and lab.read("smu", "output") is False
    assert ("its on_abort's smu.output on, smu.V 3 V not done: after a stop (stopped by a watch (tc.T_sample above "
            "5 K)) on_abort never moves anything away from safe") in report.message, report.message
    assert "a person pressed Stop" not in report.message and not approver.requests
    # not even asked unshown: the engine leaves it undone, on the run as on its rehearsal (0.3.63)
    assert not [e for e in gate.log.events() if e.get("type") == "ask" and e.get("answer") == "declined"]


def test_the_envelope_never_raises_a_stopped_plans_on_abort_after_a_persons_stop(lab, make_engine):
    engine, gate, approver = make_engine([])
    plan = {"plan": "excite", "setup": {"lockin.amplitude": 0.05}, "time": {"every": 1, "points": 4},
            "measure": ["lockin.X"], "on_abort": {"lockin.amplitude": 0.1}}   # inside the project envelope
    stop_at_point(engine, gate, 2)
    with gate.work_since(gate.stop_generation):
        report = engine.run(plan)
    assert report.status == "aborted" and lab.read("lockin", "amplitude") == 0
    assert "inside the project envelope" not in report.message and not approver.requests


def test_a_stopped_plans_on_abort_still_goes_up_in_auto_mode_after_a_failure(lab, make_engine, monkeypatch):
    """No Stop came (the run failed): auto mode covers its on_abort as it covers any change in its auto range."""
    engine, gate, approver = make_engine([])
    gate.auto = True
    lockin, taken = lab.instruments["lockin"].backend, []

    def measure_X():
        taken.append(1)
        if len(taken) > 2:
            raise RuntimeError("the lock-in's reply was garbled")
        return 0.0
    monkeypatch.setattr(lockin, "measure_X", measure_X, raising=False)
    with gate.work_since(gate.stop_generation):
        report = engine.run(dict(ON_ABORT_UP, measure=["smu.I", "lockin.X"]))
    assert report.status == "aborted" and "garbled" in report.message
    assert lab.read("smu", "V") == 3 and lab.read("smu", "output") is True and not approver.requests


# ------------------------------------------------------------------- 3. a lab watch's then: is not a stop's hold

def test_a_lab_watch_sends_a_drive_the_lab_holds_on_a_stop_to_safe(lab, make_gate):
    """safe_actions: {magnet.B: hold} is for stops. A lab watch that names magnet.B in its then: sends it to safe, as an
    interlock does: the field stayed at 1 T, and the alarm only said it stopped the running plan."""
    gate, _ = make_gate([])
    assert lab.config.safe_actions["magnet.B"] == "hold"
    monitor = Monitor(lab, gate, lambda *a: None)
    monitor.add(Watch("tc.T_sample", above=5, every=1, then=[("magnet", "B", 0.0)], stop_run=True, source="lab"))
    lab.instruments["magnet"].backend.state.update(B=1.0, B_actual=1.0)
    lab.instruments["tc"].backend.state.update(T_sample=7.0)            # warmer than the watch allows, under 10 K
    monitor.tick()
    assert monitor.safe_done(30)
    assert lab.read("magnet", "B") == 0
    assert any(a.startswith("magnet.B 1 T → 0 T") for a in monitor.alarms[0].actions), monitor.alarms[0].actions


# ------------------------------------------------------------------- 4. Hands on the sample holds nothing up

def test_hands_on_the_sample_takes_an_excitation_the_lab_holds_on_a_stop_to_safe(tmp_path):
    """safe_actions: {lockin.amplitude: hold} left 80 mV on the sample under a person's hands, and the lines Hands on
    gave never named the lock-in. The lab's hold is for stops, as at Bring to safe."""
    rt = runtime(tmp_path)
    rt.lab.config.safe_actions["lockin.amplitude"] = "hold"
    rt.lab.instruments["lockin"].backend.state.update(amplitude=0.08)
    lines = rt.hands_on("human (portal)")
    assert rt.lab.read("lockin", "amplitude") == 0
    assert any(line.startswith("lockin.amplitude 80 mV → 0 V") for line in lines), lines


def test_the_restart_cards_safe_takes_an_excitation_the_lab_holds_on_a_stop_to_safe(tmp_path):
    rt = runtime(tmp_path)
    rt.lab.config.safe_actions["lockin.amplitude"] = "hold"
    rt.lab.instruments["lockin"].backend.state.update(amplitude=0.08)
    lines = rt.incident_safe("human (portal)")                           # a person's press, as at Hands on
    assert rt.lab.read("lockin", "amplitude") == 0
    assert any(line.startswith("lockin.amplitude 80 mV → 0 V") for line in lines), lines


# ------------------------------------------------------------------- 5. a set point its switch can't bring a reading to

def test_a_set_point_lowered_with_its_heater_off_is_not_waited_for_when_the_sample_is_colder(lab, make_gate):
    """tc.setpoint left at 300 K, the heater off, the sample at 1.6 K: setting 10 K waited ten minutes, raised a stall
    alarm a person had to answer, and a plan setting it in its setup aborted after 602 s."""
    gate, _ = make_gate([])
    alarms = []
    gate.alarm = lambda kind, key, text, actions=None, **more: alarms.append((kind, text))
    tc = lab.instruments["tc"]
    tc.write("setpoint", 300)                                           # from the front panel, the heater off
    t0 = lab.clock.now()
    r = gate.set("tc", "setpoint", 10)
    assert lab.clock.now() - t0 < 60 and alarms == []
    assert not r.ok and "tc.heater_range is off, so nothing brings T_sample" in r.message
    assert tc.read("setpoint") == 10                                    # set, toward safe: never set back


def test_a_set_point_lowered_with_its_heater_off_is_waited_for_while_the_sample_cools(lab, make_gate):
    gate, _ = make_gate([])
    tc = lab.instruments["tc"]
    tc.write("setpoint", 300)
    lab.instruments["tc"].backend.state.update(T_sample=10.3)           # warmer than the target: it cools there
    r = gate.set("tc", "setpoint", 10)
    assert "didn't wait for it" not in r.message


# ------------------------------------------------------------------- 6. a plan's durations are numbers

SWEEP = {"plan": "a", "sweep": {"lockin.tc": {"values": [0.1, 0.2]}}, "measure": ["lockin.X"]}


@pytest.mark.parametrize("settle", [math.inf, math.nan, -5])
def test_a_plans_settle_must_be_a_number_of_seconds(settle):
    with pytest.raises(PlanError, match="settle: must be"):
        load_plan(dict(SWEEP, settle=settle))


@pytest.mark.parametrize("bad", [{"within": math.nan}, {"within": math.inf}, {"for": math.inf}, {"for": math.nan},
                                 {"timeout": math.inf}, {"timeout": math.nan}])
def test_a_stabilize_must_be_finite(bad):
    stabilize = dict({"read": "lockin.X", "within": 1, "for": 1}, **bad)
    plan = {"plan": "a", "sweep": {"lockin.tc": {"values": [0.1], "stabilize": stabilize}}, "measure": ["lockin.X"]}
    with pytest.raises(PlanError, match="within, for and timeout must be positive numbers"):
        load_plan(plan)


def test_a_plans_settle_as_written_still_loads():
    assert load_plan(dict(SWEEP, settle=0.5)).settle == 0.5 and load_plan(SWEEP).settle == 0
    assert load_plan(dict(SWEEP, settle=None)).settle == 0
