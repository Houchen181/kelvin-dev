"""0.3.64 gap pass, runtruth: a run's outcome and conditions told truly.

- W056/F018 (Ngozi b, Dr. Larsen): a run with all its points whose after: set 0 K waited ten minutes, was "aborted
  after 9/9 points", told to "rerun the remaining range", and left a stall alarm. 0 K is never waited for, and an
  after: step that falls short leaves a complete run complete.
- W044/W048 (Sam): "the read-back of tc.setpoint, which the run held" with the heater off. Held only where applied
  and within its tolerance (reports/conditions.py's rule); free said as free.
- w64/runs review: gate.settled never fired on 5 s polls (a PPMS settling 30 mK off timed out) and called a slow
  approach there at the edge of its tolerance; the "had not settled" caveat of a held read-back came back."""
import math
from collections import deque

import pytest

from labharness import EventLog, RunEngine, RunStore, SafetyGate, ScriptedApprover, builtin_registry
from labharness.clock import SimClock
from labharness.gate import arrive_window, settled
from simlab import build_virtual_lab

FILM = ("plan: film_RT_here_2-18K\nsetup:\n  lockin.amplitude: 0.1\n  tc.heater_range: medium\nsweep:\n"
        "  tc.setpoint:\n    from: 2\n    to: 18\n    step: 2\n"
        "    stabilize: {read: tc.T_sample, within: 0.05, for: 20, timeout: 300}\n"
        "measure: [lockin.X, lockin.Y, tc.T_sample]\nafter:\n  lockin.amplitude: 0\n  tc.setpoint: %s\n"
        "  tc.heater_range: \"off\"\n")


def engine_on(tmp_path, seed=7):
    lab = build_virtual_lab(seed=seed)
    gate = SafetyGate(lab, ScriptedApprover([True] * 50), EventLog(tmp_path / "e.jsonl", lab.clock))
    return RunEngine(gate, RunStore(tmp_path / "runs"))


# ------------------------------------------------------------------------------------- 1. the end set point

def test_w056_f018_a_complete_run_whose_after_sets_0_k_is_done_with_no_stall_or_rerun(tmp_path):
    engine = engine_on(tmp_path)
    r = engine.run(FILM % 0)
    assert r.status == "done" and r.points == 9, r.message
    assert not any("rerun" in w or "not got closer" in w for w in r.warnings), r.warnings
    assert not engine.gate.alarm_open(engine.lab.instruments["tc"]), "a stall alarm was left on tc"
    text = (r.analysis or {}).get("assessment", "")
    assert "Stopped" not in text and "preliminary" not in text, text


def test_an_after_step_that_falls_short_keeps_a_complete_run_complete_and_goes_to_safe(tmp_path):
    """The class: any after: set point that isn't reached (1 K under a 1.6 K base) once every point is taken."""
    engine = engine_on(tmp_path)
    r = engine.run(FILM % 1.0)
    assert r.status == "done" and r.points == 9, r.message
    assert any(w.startswith("at the end, tc.setpoint") and w.endswith("the data are complete") for w in r.warnings), \
        r.warnings
    assert engine.lab.instruments["tc"].read("heater_range") == "off"   # still at safe


@pytest.mark.parametrize("value", [0, 0.0])
def test_a_set_point_toward_0_k_is_never_waited_for_and_one_away_from_safe_still_is(value, tmp_path):
    engine = engine_on(tmp_path)
    gate, clock = engine.gate, engine.lab.clock
    assert gate.set("tc", "heater_range", "medium").ok
    t0 = clock.now()
    up = gate.set("tc", "setpoint", 4.0)   # away from safe: waited for, as before
    assert up.ok and clock.now() - t0 > 20, up.message
    t0 = clock.now()
    down = gate.set("tc", "setpoint", value)
    assert down.ok and "not waited for: no cryostat reaches 0 K" in down.message, down.message
    assert clock.now() - t0 < 5 and not gate.alarm_open(engine.lab.instruments["tc"]), down.message


# ----------------------------------------------------------------------------------------- 3. the settle rule

def _first_there(tau, poll, tol=0.05, target=2.0, offset=0.0, noise=None):
    recent, t, window = deque(), 0.0, arrive_window(poll)
    while t < 30 * tau:
        # from below onto the target, or from above onto a steady offset (never crossing a quarter of tol)
        v = (target + offset + 0.4 * math.exp(-t / tau) if offset else target - 0.4 * math.exp(-t / tau)) + \
            (noise(t) if noise else 0.0)
        recent.append((t, v))
        while len(recent) > 2 and recent[-1][0] - recent[1][0] >= window:
            recent.popleft()
        how = settled(tol, target, list(recent), window)
        if how:
            return t, abs(v - target), 0.4 / tau * math.exp(-t / tau), how
        t += poll
    return None


@pytest.mark.parametrize("tau", [15.0, 30.0, 60.0, 120.0])
@pytest.mark.parametrize("poll", [0.2, 0.6, 5.0])
def test_a_first_order_approach_is_there_only_near_its_target_or_once_it_stops_closing(tau, poll):
    """The review's corpus: an approach still closing is never "no longer getting closer" at the edge of its
    tolerance (it was at 100% of it for tau 60 s and more)."""
    got = _first_there(tau, poll)
    assert got is not None
    t, off, closing, how = got
    assert off <= 0.05 * 0.3 or closing * arrive_window(poll) <= 0.05 / 100 * 1.5, got


@pytest.mark.parametrize("poll", [0.2, 1.0, 5.0])
def test_a_steady_offset_inside_its_tolerance_is_there_on_any_poll(poll):
    """A PPMS settling 30 mK off a 2 K set point (tol 50 mK), polled every 5 s, timed out and raised a stall alarm."""
    got = _first_there(15.0, poll, offset=0.03, noise=lambda t: 0.002 * math.sin(7.3 * t))
    assert got is not None and "no longer getting closer" in got[3], got


def test_a_ppms_set_point_with_a_rate_settling_off_its_target_arrives():
    lab = build_virtual_lab(clock=SimClock(), config={"lab": "test", "instruments": {
        "cryo": {"card": "qd/multivu", "limits": {"T_set": [1.8, 350], "B_set": [-9, 9]}}}},
        registry=builtin_registry())
    gate = SafetyGate(lab, ScriptedApprover([True] * 10), EventLog(None, lab.clock), operator="test")
    assert gate.set("cryo", "T_rate", 2.0).ok and gate.set("cryo", "T_set", 10.0).ok
    inst = lab.instruments["cryo"]
    real = inst.read
    inst.read = lambda p, *a, **k: (lambda v: v + 0.03 if p == "T" and isinstance(v, float) and abs(v - 2) < 0.05
                                    else v)(real(p, *a, **k))
    r = gate.set("cryo", "T_set", 2.0)
    assert r.ok and "no longer getting closer" in r.message, r.message
    assert not gate.alarm_open(lab.instruments["cryo"])


# -------------------------------------------------------------------------------- 2. held, drifted and free

def _analysis(points, rows):
    from labharness.analysis import analyze_run
    return analyze_run(rows, [{"key": "magnet.B", "unit": "T", "kind": "instrument"}],
                       [{"key": "lockin.X", "unit": "V", "kind": "scalar"},
                        {"key": "tc.T_sample", "unit": "K", "kind": "scalar"}],
                       {"status": "done", "points": len(rows), "setpoints": points},
                       readbacks={"tc.setpoint": "tc.T_sample"})["assessment"]


def _cooling_rows(start, level, n=14):
    return [{"magnet.B": 0.1 * i, "t": 14.0 * i, "lockin.X": 1e-4 * (1 + 0.2 * (0.1 * i) ** 2),
             "tc.T_sample": level + (start - level) * math.exp(-i / 2.0) + 0.0005 * math.sin(3.1 * i)}
            for i in range(n)]


def test_w048_a_read_back_under_a_set_point_its_heater_kept_off_is_free_never_held():
    pytest.importorskip("numpy")
    rows = _cooling_rows(1.93, 1.601)
    free = {"tc.T_sample": {"setting": "tc.setpoint", "value": 20.04, "shown": "20.04 K", "tol": 0.05,
                            "applied": False, "switch": "tc.heater_range off"}}
    text = _analysis(free, rows)
    assert "which the run held" not in text and "let it settle" not in text, text
    assert "nothing held it (tc.heater_range off)" in text, text


def test_w044_a_read_back_past_its_set_points_tolerance_drifted_and_one_within_it_was_held():
    pytest.importorskip("numpy")
    rows = _cooling_rows(1.818, 1.6)
    point = {"setting": "tc.setpoint", "value": 1.6, "shown": "1.6 K", "tol": 0.05, "applied": True, "switch": ""}
    text = _analysis({"tc.T_sample": point}, rows)
    assert "which the run held" not in text and "(set to 1.6 K) drifted" in text, text
    rows = _cooling_rows(1.63, 1.6)
    text = _analysis({"tc.T_sample": point}, rows)
    assert "which the run held" in text, text


def test_a_heater_off_set_point_is_no_held_condition_of_the_run(tmp_path):
    engine = engine_on(tmp_path)
    r = engine.run("plan: cool_look\nsweep: {lockin.frequency: {values: [10, 20, 30]}}\n"
                   "measure: [lockin.X, tc.T_sample]\n")
    from labharness import rundata
    meta = rundata.load(r.path).meta
    assert "tc.setpoint" not in meta.get("held", {}), meta.get("held")
    assert meta["setpoints"]["tc.T_sample"]["applied"] is False, meta.get("setpoints")


# ------------------------------------------------------------------------- 4. the watchdog during planned ramps

def test_w011_a_set_point_set_again_between_the_watchdogs_looks_is_a_new_approach_not_a_stall(tmp_path):
    """Tomás (W011): "magnet.B_actual has not got closer to 2 T for 68 min: it reads -1.617 T" while a plan ramped
    the magnet 2 T, -2 T, 2 T between two looks of the monitor. A field that really stops still alarms."""
    from labharness.monitor import Monitor
    lab = build_virtual_lab(seed=1)
    gate = SafetyGate(lab, ScriptedApprover([True] * 20), EventLog(tmp_path / "e.jsonl", lab.clock))
    monitor = Monitor(lab, gate, lambda *a, **k: None)
    clock, inst = lab.clock, lab.instruments["magnet"]
    assert gate.set("magnet", "rate", 0.2).ok
    assert gate.set("magnet", "B", 2.0, wait=False).ok
    clock.sleep(300)
    monitor.tick()                                    # it sees 2 T coming
    for target in (-2.0, 2.0, -2.0, 2.0):             # a plan's legs, none of them seen by the monitor
        assert gate.set("magnet", "B", target, wait=False).ok
        clock.sleep(900)
    monitor.tick()
    assert not [a for a in monitor.active() if "has not got closer" in a.text], [a.text for a in monitor.active()]
    inst.backend.state["rate"] = 0.0                  # the magnet stops on its way: still told
    clock.sleep(1300)
    monitor.tick()
    clock.sleep(1300)
    monitor.tick()
    assert [a for a in monitor.active() if "has not got closer to 2 T" in a.text], [a.text for a in monitor.active()]
