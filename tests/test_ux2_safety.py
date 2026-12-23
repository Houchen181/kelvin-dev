"""Ten simulated researchers on Kelvin 0.3.59's safety gate, its approval cards and validate_plan (2026-12-22, second
round): a leakage guard blind at a compliance no higher than it, a laser's guard never read while a set point warmed
the sample, cards that named the wrong trigger point or dropped an on_abort step, a ramp's own rates taken for a lost
level, an envelope that let an output go on into a level it doesn't cover, and what a card leaves unsaid."""
import pytest

from labharness import ScriptedApprover
from simlab import build_virtual_lab


def runtime(tmp_path, answers=(), lab=None, envelope=None):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    return LabRuntime(lab or build_virtual_lab(seed=1), ScriptedApprover(list(answers)), tmp_path / "data", envelope)


GATE_PUSH = dict(plan="push_the_gate", setup={"smu.output": "on"}, sweep={"smu.V": {"from": 10, "to": 14, "step": 0.5}},
                 settle=1, measure=["smu.I"], after={"smu.V": 0, "smu.output": "off"})

PL_VS_T = dict(plan="PL_vs_T", setup={"laser.emission": "on", "laser.shutter": "open", "laser.power": 20,
                                      "tc.heater_range": "high"},
               sweep={"tc.setpoint": {"from": 5, "to": 30, "step": 2.5}}, settle=30,
               measure=["laser.P_detected", "tc.T_sample"],
               after={"laser.power": 0, "laser.shutter": "closed", "laser.emission": "off", "tc.setpoint": 2,
                      "tc.heater_range": "off"})


# ------------------------------------------------------------------- F133: the auto rule as a mounted device has it

def test_the_auto_rule_says_the_range_a_mounted_device_leaves_auto_mode(tmp_path):
    """Prof. Adeyemi (F133): set_approval_mode said "Own auto ranges: smu.V -5 … 5 V" while D7 held the gate to
    ±1.5 V, where auto mode went no further than ±0.375 V (25% of the way to the device's limit)."""
    rt = runtime(tmp_path)
    assert "smu.V -5 … 5 V." in rt.approval_mode()["rule"] or "smu.V -5 … 5 V," in rt.approval_mode()["rule"]
    rt.lab.instruments["smu"].device_limits["V"] = (-1.5, 1.5)
    rule = rt.approval_mode()["rule"]
    assert "smu.V -5 … 5 V (-375 mV … 375 mV while the mounted device's limits hold: auto mode stays within 25% of " \
           "the way to them)" in rule, rule
    rt.gate.auto = True                                                # and that is where auto mode stops
    assert rt.gate.auto_verdict(rt.lab.instruments["smu"], rt.lab.instruments["smu"].spec("V"), [0.375])[0]
    assert not rt.gate.auto_verdict(rt.lab.instruments["smu"], rt.lab.instruments["smu"].spec("V"), [0.4])[0]


# ------------------------------------------------------------------- F094: an on_abort step on a held drive

def test_a_cards_on_abort_line_says_the_step_the_lab_holds(lab, make_engine):
    """Sam (F094): on_abort {smu.V: 12, smu.output: on, magnet.B: 2} was said as "sets smu.V 12 V and smu.output on",
    magnet.B 2 T gone without a word, though the lab config holds magnet.B on a stop and the step never goes."""
    engine, gate, approver = make_engine([False, False])
    plan = dict(plan="gate_at_field", setup={"smu.output": "on"}, sweep={"smu.V": {"values": [0, 0.5]}},
                measure=["smu.I"], on_abort={"smu.V": 12, "smu.output": "on", "magnet.B": 2})
    assert engine.run(plan).status == "declined"
    line = next(i for i in approver.requests[0].items if "on_abort" in i)
    assert "sets smu.V 12 V and smu.output on, away from safe" in line, line
    assert line.endswith("; not magnet.B 2 T, which the lab config holds where it is on a stop"), line
    held = dict(plan, on_abort={"magnet.B": 2})
    assert engine.run(held).status == "declined"
    line = next(i for i in approver.requests[1].items if "on_abort" in i)
    assert line == "If it fails or a guard trips, its on_abort sets nothing away from safe: not magnet.B 2 T, which " \
                   "the lab config holds where it is on a stop", line


# ------------------------------------------------------------------- F107, F112, F108: what a run's card leaves unsaid

LOOK = dict(plan="cw_look", setup={"laser.shutter": "open"}, sweep={"lockin.frequency": {"values": [10, 20]}},
            measure=["laser.P_detected"], after={"laser.shutter": "closed"})


def test_a_card_that_opens_a_shutter_says_the_laser_already_on_behind_it(lab, make_engine):
    """Erik (F107): the cw_odmr_zoom card listed only "laser.shutter: closed -> open"; the laser emitting 2 mW behind
    it went unsaid, as it didn't change. The shutter's line says what passes through it."""
    engine, gate, approver = make_engine([True, True, False])
    assert gate.set("laser", "emission", True).ok and gate.set("laser", "power", 2).ok
    assert engine.run(LOOK).status == "declined"
    line = next(i for i in approver.requests[2].items if i.startswith("laser.shutter:"))
    assert line.endswith("; laser.emission is on, so laser.power 2 mW reaches the sample"), line


def test_a_cards_end_says_what_stays_on_as_before_the_run(lab, make_engine):
    """Kenji (F112): "At the end everything it changed is back at safe: laser.power 0 mW, laser.shutter closed", the
    emission it left on unsaid (only the report's "as found" showed it)."""
    engine, gate, approver = make_engine([True, True, False])
    assert gate.set("laser", "emission", True).ok and gate.set("laser", "power", 2).ok
    assert engine.run(LOOK).status == "declined"
    end = next(i for i in approver.requests[2].items if i.startswith("At the end"))
    assert end == "At the end everything it changed is back at safe: laser.shutter closed; as before the plan, still " \
                  "on: laser.emission on, laser.power 2 mW", end


def test_an_outputs_line_says_its_level_starts_at_safe_whatever_it_was(lab, make_engine):
    """Jordan (F108): "smu.output: now off, plan uses on; it applies smu.V and smu.compliance_I at 1 nA (as it is now)"
    beside "smu.V: now 2 V": read as 2 V on the sample the moment the output went on. The gate parks it at 0 V first."""
    engine, gate, approver = make_engine([True, False])
    assert gate.set("smu", "V", 2).ok                                  # with the output off
    plan = dict(plan="my_first_IV", setup={"smu.output": "on"}, sweep={"smu.V": {"values": [0, 1, 2]}},
                measure=["smu.I"])
    assert engine.run(plan).status == "declined"
    line = next(i for i in approver.requests[1].items if i.startswith("smu.output:"))
    assert "it applies smu.V at 0 V first (its safe value), then as its own line says and smu.compliance_I at " \
           "100 µA (as it is now)" in line, line


# ------------------------------------------------------------------- F039: a ramp's legs set their own rates

def test_a_ramp_whose_legs_set_their_own_rates_is_no_level_lost(lab, make_engine):
    """Tomás (F039): setup magnet.rate 0.05 T/min, then legs at 0.05 and 0.5 T/min: the run warned "magnet.rate reads
    0.5 T/min, not the 0.05 T/min the plan set: points may not have been measured at the approved level"."""
    engine, gate, approver = make_engine([True])
    plan = dict(plan="MR", setup={"magnet.rate": 0.05},
                sweep={"magnet.B": {"ramp": [{"to": 0.2, "rate": 0.05}, {"to": 0, "rate": 0.5}], "every": 5}},
                measure=["magnet.B_actual"])
    report = engine.run(plan)
    assert report.status == "done", report.message
    assert not any("magnet.rate" in w for w in report.warnings), report.warnings
