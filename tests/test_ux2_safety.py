"""Ten simulated researchers on Kelvin 0.3.59's safety gate, its approval cards and validate_plan (2026-12-22, second
round): a leakage guard blind at a compliance no higher than it, a laser's guard never read while a set point warmed
the sample, cards that named the wrong trigger point or dropped an on_abort step, a ramp's own rates taken for a lost
level, an envelope that let an output go on into a level it doesn't cover, and what a card leaves unsaid."""
import re
import time
from datetime import datetime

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


# ------------------------------------------------------------------- F006, F016: a guard no higher than the compliance

def test_a_leakage_guard_trips_at_a_compliance_no_higher_than_it(lab, make_engine):
    """Sam (F006): with smu.compliance_I at 1 nA (where Hands on the sample leaves it) under the lab's 1 nA leakage
    guard, push_the_gate swept on through breakdown to 14 V, smu.I pinned at 1 nA for 8 points, and ended "done". A
    reading the source holds at its compliance trips the guard as one past it would."""
    lab.instrument("smu").write("compliance_I", 1e-9)
    engine, gate, approver = make_engine([True])
    report = engine.run(GATE_PUSH)
    assert report.status == "aborted", report.message
    assert "smu.V tripped at" in report.message and "at smu.compliance_I (1 nA)" in report.message, report.message
    assert lab.read("smu", "V") == 0 and lab.read("smu", "output") is False
    assert max(abs(r["smu.V"]) for r in report.rows) < 12.5, [r["smu.V"] for r in report.rows]


def test_a_compliance_above_the_guard_leaves_the_guard_as_it_was(lab, make_engine):
    """The guard still trips past its own limit, as before, when the compliance lets the current through (1 µA)."""
    lab.instrument("smu").write("compliance_I", 1e-6)
    engine, gate, approver = make_engine([True])
    report = engine.run(GATE_PUSH)
    assert report.status == "aborted" and "|smu.I| = 10.01 nA > 1 nA" in report.message, report.message
    assert "compliance" not in report.message


def test_a_compliance_well_under_the_guard_is_no_trip(lab, make_engine):
    """A forward-bias IV that reached its 10 mA compliance under a 100 mA guard stopped at its first point there ("the
    source holds smu.I there, so the guard can't see past it"), though its current can't pass 10 mA, well inside the
    guard. Only a compliance at the guard's own limit (F006: 1 nA under 1 nA) hides what the guard is there for."""
    from labharness.labconfig import Guard
    lab.instruments["smu"].config.guards["V"] = [Guard("smu", "I", 1e-6)]   # 1 µA
    lab.instrument("smu").write("compliance_I", 1e-8)                        # 10 nA, which the sweep reaches
    engine, gate, approver = make_engine([True])
    report = engine.run(GATE_PUSH)
    assert report.status == "done", report.message
    assert max(abs(r["smu.I"]) for r in report.rows) >= 0.99e-8, [r["smu.I"] for r in report.rows]
    assert "holds smu.I there" not in str(approver.requests[0])


def test_the_card_says_a_compliance_no_higher_than_the_guard_holds_the_reading_there(lab, make_engine):
    """Sam (F016): the card read "it applies smu.V and smu.compliance_I at 1 nA (as it is now)" and "stops if |smu.I|
    > 1e-09 A", with nothing to say the guard could never trip. A compliance the plan sets itself counts as set."""
    lab.instrument("smu").write("compliance_I", 1e-9)
    engine, gate, approver = make_engine([False, False])
    assert engine.run(GATE_PUSH).status == "declined"
    line = next(i for i in approver.requests[0].items if i.startswith("smu.V:"))
    assert "smu.compliance_I at 1 nA, no higher than the guard's 1 nA, holds smu.I there: a reading at 1 nA trips " \
           "the guard too" in line, line
    raised = dict(GATE_PUSH, setup={"smu.compliance_I": 1e-6, "smu.output": "on"})
    assert engine.run(raised).status == "declined"
    line = next(i for i in approver.requests[1].items if i.startswith("smu.V:"))
    assert "no higher than the guard" not in line, line


# ------------------------------------------------------------------- F067: an on_abort back past where it tripped

def test_an_on_abort_card_says_it_goes_back_past_where_the_guard_just_tripped(lab, make_engine):
    """Sam (F067): push_the_gate_again tripped at 12.05 V; its on_abort then asked "smu.V 0 V → 13 V" on a card that
    named the trip but not that 13 V goes through 12.05 V again, and one careless yes sent it there."""
    lab.instrument("smu").write("compliance_I", 1e-6)
    engine, gate, approver = make_engine([True, True, False])
    plan = dict(GATE_PUSH, plan="push_the_gate_again", on_abort={"smu.output": "on", "smu.V": 13})
    report = engine.run(plan)
    assert report.status == "aborted" and "smu.V tripped at 12.05 V" in report.message, report.message
    card = str(approver.requests[-1])
    assert "smu.V 0 V → 13 V" in card, card
    assert "smu.V 13 V is at or past 12.05 V, where it tripped its guard at " in card, card
    assert "(|smu.I| = 10.01 nA > 1 nA): it would go through there again" in card, card
    assert lab.read("smu", "V") == 0


def test_auto_mode_leaves_a_move_back_past_a_trip_point_to_a_person(lab, make_gate):
    """Short of where the drive tripped, its card says nothing of it; back past it, auto mode doesn't cover the move,
    even inside auto mode's own range (smu.V ±5 V here)."""
    gate, approver = make_gate([True, True, True])
    at_20_02 = datetime.now().replace(hour=20, minute=2).timestamp()
    gate._trip_points["smu.V"] = (3.05, "|smu.I| = 10.01 nA > 1 nA", at_20_02)
    gate.device_checked()   # a person said the device was checked since (auto_after_trip: checked, 0.3.63)
    assert gate.set("smu", "output", True).ok and gate.set("smu", "V", 2).ok
    assert "tripped its guard" not in str(approver.requests[1])
    gate.auto = True
    assert gate.set("smu", "V", 4).ok
    card = str(approver.requests[2])
    assert "smu.V 4 V is at or past 3.05 V, where it tripped its guard at 20:02" in card, card
    assert "Auto mode does not cover this: it goes back to where smu.V tripped its guard" in card, card


def test_a_trip_another_drive_set_off_is_no_trip_point(lab, make_gate):
    """laser.power tripped at 2 mW as tc.setpoint warmed the sample past 20 K. Cooled to 5 K, the card for laser.power
    2 mW said "it would go through there again", false at 5 K; auto mode would have left every such move to a person."""
    gate, approver = make_gate([True] * 8)
    for instr, param, value in (("laser", "emission", True), ("laser", "power", 2), ("tc", "heater_range", "high")):
        assert gate.set(instr, param, value).ok
    r = gate.set("tc", "setpoint", 30)
    assert r.action == "tripped" and r.message.startswith("laser.power tripped at 2 mW"), r.message
    assert gate.set("tc", "setpoint", 5).ok
    assert gate.set("laser", "emission", True).ok and gate.set("laser", "power", 2).ok
    assert not gate._trip_points and "tripped its guard" not in str(approver.requests[-1]), approver.requests[-1]


def test_a_guard_that_cannot_be_read_is_no_trip_point(lab, make_gate, monkeypatch):
    """A single smu.I read timeout tripped smu.V, and every smu.V at or past that level asked a person after it, auto
    mode's own range too, until Kelvin restarted: the level never tripped anything."""
    gate, approver = make_gate([True, True])
    assert gate.set("smu", "output", True).ok
    real = lab.read

    def read(instr, param, *a, **k):
        if (instr, param) == ("smu", "I") and lab.instrument("smu")._last.get("V", 0) > 1:
            raise TimeoutError("smu did not answer")
        return real(instr, param, *a, **k)
    monkeypatch.setattr(lab, "read", read)
    r = gate.set("smu", "V", 3)
    assert r.action == "tripped" and "smu.I can't be read (smu did not answer)" in r.message, r.message
    assert not gate._trip_points


def test_where_a_drive_tripped_goes_with_the_sample_a_person_takes_out(tmp_path):
    """Nothing cleared where a drive tripped: not mounting another sample, nor an unlock with one. An agent's mount
    keeps it (auto mode leaves a move back there to a person); a person's clears it."""
    rt = runtime(tmp_path)
    rt.gate._trip_points["smu.V"] = (3.05, "|smu.I| = 10.01 nA > 1 nA", time.time())
    rt.mount(None, {"id": "D1", "name": "D1"}, by="agent")
    assert "smu.V" in rt.gate._trip_points
    rt.mount(None, {"id": "D2", "name": "D2"}, by="human")
    assert not rt.gate._trip_points


def test_a_trip_point_from_another_day_says_its_date(lab, make_gate):
    """Its time was HH:MM alone, so a trip from days ago read as today's. A lab switched (take_over) keeps it, as the
    sample stays."""
    old, _ = make_gate()
    days_ago = time.time() - 3 * 86400
    old._trip_points["smu.V"] = (3.05, "|smu.I| = 10.01 nA > 1 nA", days_ago)
    gate, approver = make_gate([True, True])
    gate.take_over(old)
    assert gate.set("smu", "output", True).ok and gate.set("smu", "V", 4).ok
    card = str(approver.requests[1])
    assert "smu.V 4 V is at or past 3.05 V, where it tripped its guard at %s (|smu.I|" % time.strftime(
        "%Y-%m-%d %H:%M", time.localtime(days_ago)) in card, card


# ------------------------------------------------------------------- F007, F017: a guard read whichever drive moves

def test_a_lasers_guard_trips_while_a_set_point_warms_the_sample_in_a_run(lab, make_engine):
    """Sam (F007, F017): PL_vs_T swept tc.setpoint to 30 K with the laser at 20 mW under its guard |tc.T_sample| ≤ 20 K,
    and ended "done ... no problems found" at 30.3 K: the guard was read only while laser.power itself ramped. Now the
    run's guarded drives are read whichever drive moves, and the laser goes to safe as the sample passes 20 K."""
    engine, gate, approver = make_engine([True])
    report = engine.run(PL_VS_T)
    assert report.status == "aborted", report.message
    assert "laser.power tripped at 20 mW: |tc.T_sample| = 20." in report.message, report.message
    assert lab.read("laser", "power") == 0 and lab.read("laser", "emission") is False
    assert all(r["tc.T_sample"] < 21 for r in report.rows), [r["tc.T_sample"] for r in report.rows]


def test_a_lasers_guard_trips_while_a_set_point_warms_the_sample_by_itself(lab, make_gate):
    """The same for a change of its own: its card said the laser's guard fails at 30 K, and nothing read it while the
    set point warmed the sample. The laser goes to safe, and the set point stops where its reading is."""
    gate, approver = make_gate([True] * 5)
    for instr, param, value in (("laser", "emission", True), ("laser", "shutter", True), ("laser", "power", 20),
                                ("tc", "heater_range", "high")):
        assert gate.set(instr, param, value).ok
    r = gate.set("tc", "setpoint", 30)
    assert not r.ok and r.action == "tripped", r.message
    assert r.message.startswith("laser.power tripped at 20 mW: |tc.T_sample| = 20."), r.message
    assert "tc.setpoint set back to 20." in r.message, r.message
    assert lab.read("laser", "power") == 0 and lab.read("laser", "emission") is False
    assert lab.read("tc", "setpoint") < 21


def _overshoot(lab, monkeypatch, hot):
    """tc.T_sample read at 25 K, past the laser's 20 K guard, while hot() holds: an overshoot over in a few readings."""
    real = lab.read

    def read(instr, param, *a, **k):
        return 25.0 if (instr, param) == ("tc", "T_sample") and hot() else real(instr, param, *a, **k)
    monkeypatch.setattr(lab, "read", read)


def test_a_guard_is_read_while_a_stabilize_waits(lab, make_engine, monkeypatch):
    """A stabilize read only its own reading: tc.T_sample at 25 K six times while it settled, past the laser's 20 K
    guard, and the run ended "done", the laser at 2 mW (the same overshoot in a plain settle tripped it)."""
    engine, gate, approver = make_engine([True])
    waiting, reads = [False], [0]
    stabilize = engine._stabilize

    def stab(*a, **k):
        waiting[0] = True
        try:
            return stabilize(*a, **k)
        finally:
            waiting[0] = False

    def hot():
        if waiting[0] and reads[0] < 6:
            reads[0] += 1
            return True
        return False
    monkeypatch.setattr(engine, "_stabilize", stab)
    _overshoot(lab, monkeypatch, hot)
    plan = dict(plan="pl_stab", setup={"laser.emission": "on", "laser.power": 2, "tc.heater_range": "high"},
                sweep={"tc.setpoint": {"values": [5, 8], "stabilize": {"read": "tc.T_sample", "within": 0.5,
                                                                         "for": 20, "timeout": 300}}},
                measure=["laser.P_detected"], after={"laser.power": 0, "laser.emission": "off"})
    report = engine.run(plan)
    assert report.status == "aborted", report.message
    assert "laser.power tripped at 2 mW: |tc.T_sample| = 25 K > 20 K" in report.message, report.message
    assert lab.read("laser", "power") == 0 and lab.read("laser", "emission") is False


def test_a_guard_is_read_between_the_points_of_a_ramp_toward_safe(lab, make_engine, monkeypatch):
    """A ramp's leg toward safe slept its whole every: between its points nothing read the laser's guard."""
    engine, gate, approver = make_engine([True, True])
    assert gate.set("magnet", "B", 0.5).ok                              # up, and there
    first = []
    emit = engine._emit

    def emitted(**e):
        if e.get("event") == "point" and not first:
            first.append(lab.clock.now())
        return emit(**e)
    monkeypatch.setattr(engine, "_emit", emitted)
    _overshoot(lab, monkeypatch, lambda: bool(first) and first[0] + 10 < lab.clock.now() < first[0] + 30)
    plan = dict(plan="B_down", setup={"laser.emission": "on", "laser.power": 2},
                sweep={"magnet.B": {"ramp": [{"to": 0}], "every": 60}}, measure=["magnet.B_actual"],
                after={"laser.power": 0, "laser.emission": "off"})
    report = engine.run(plan)
    assert report.status == "aborted", report.message
    assert "laser.power tripped at 2 mW: |tc.T_sample| = 25 K > 20 K" in report.message, report.message
    assert len(report.rows) == 1, report.rows


def test_a_guard_whose_drive_is_dark_does_not_stop_a_run(lab, make_engine):
    """A guarded drive that doesn't reach the sample (the laser's emission off) is not tripped by its guard's reading:
    the run that warms the sample with the laser off goes on."""
    engine, gate, approver = make_engine([True])
    plan = dict(PL_VS_T, setup={"tc.heater_range": "high"}, sweep={"tc.setpoint": {"values": [5, 25]}},
                measure=["tc.T_sample"], after={"tc.setpoint": 2, "tc.heater_range": "off"})
    lab.instrument("laser").write("power", 20)   # set, but its emission stays off
    # the lab's laser watch scoped to runs that use the laser (0.3.63: the run checks its stop-the-run watches itself)
    lab.config.watches[0]["stop_run"] = "uses"
    report = engine.run(plan)
    assert report.status == "done", report.message


# ------------------------------------------------------------------- F033: an output the envelope covers, its level not

def test_the_envelope_covers_an_output_going_on_only_with_what_it_applies(lab, make_gate):
    """Priya (F033): vna.power -5 dBm was approved on a card that said "vna.rf is off, so vna.power won't reach the
    sample"; then vna.rf on went "(envelope)", unasked, applying -5 dBm outside the envelope's -90 … -10 dBm."""
    gate, approver = make_gate([True, True])
    assert gate.set("vna", "power", -5).ok
    r = gate.set("vna", "rf", True)
    assert r.ok and "envelope)" not in r.message, r.message
    card = str(approver.requests[1])
    assert "switching vna.rf on applies vna.power -5 dBm, outside the project envelope (vna.power -90 … -10 dBm, " \
           "project demo), so a person approves it" in card, card


def test_a_plans_card_says_why_an_output_the_envelope_covers_asks(lab, make_engine):
    """The same on a plan's card: vna.rf asked, its line saying only "vna.rf: now off, plan uses on for the run, off at
    the end", nothing of the -5 dBm it puts on the device, outside the envelope's -90 … -10 dBm."""
    engine, gate, approver = make_engine([True, False])
    assert gate.set("vna", "power", -5).ok
    plan = dict(plan="s21", setup={"vna.rf": "on"}, sweep={"vna.averages": {"values": [1, 2]}},
                measure=["vna.S21"], after={"vna.rf": "off"})
    assert engine.run(plan).status == "declined"
    line = next(i for i in approver.requests[1].items if i.startswith("vna.rf:"))
    assert line.endswith("; switching vna.rf on applies vna.power -5 dBm, outside the project envelope (vna.power "
                         "-90 … -10 dBm, project demo)"), line


def test_the_envelope_covers_a_shutter_only_with_what_passes_through_it(lab, tmp_path):
    """The same through a shutter: laser.power 20 mW, approved while the shutter was closed and outside the envelope's
    0 … 1 mW, reached the sample as laser.shutter opened "(inside the project envelope)", unasked."""
    from labharness import EventLog, SafetyGate
    from labharness.labconfig import Allowed, Envelope
    lab.instruments["laser"].config.trust = "envelope"
    env = Envelope(project="p", ranges={"laser.emission": Allowed(values=frozenset([True, False])),
                                        "laser.shutter": Allowed(values=frozenset([True, False])),
                                        "laser.power": Allowed(lo=0, hi=1)})
    approver = ScriptedApprover([True, True])
    gate = SafetyGate(lab, approver, EventLog(tmp_path / "events.jsonl", lab.clock), envelope=env)
    assert gate.set("laser", "emission", True).ok and gate.set("laser", "power", 20).ok
    r = gate.set("laser", "shutter", True)
    assert r.ok and "envelope)" not in r.message, r.message
    card = str(approver.requests[1])
    assert "switching laser.shutter open applies laser.power 20 mW, outside the project envelope (laser.power 0 … " \
           "1 mW, project p), so a person approves it" in card, card
    assert gate.set("laser", "shutter", False).ok and gate.set("laser", "power", 0.5).ok   # toward safe
    r = gate.set("laser", "shutter", True)                             # 0.5 mW: inside the envelope
    assert r.ok and INSIDE.search(r.message) and len(approver.requests) == 2, r.message


# what a change the envelope covers says, and since 0.3.64 who set the envelope (gate.envelope_by)
INSIDE = re.compile(r"\(inside the project envelope: the ranges this project lets go ahead without asking"
                    r"(, set by [^()]+|, who set it isn't recorded[^()]*)?\)$")


def test_the_envelope_still_covers_an_output_whose_level_it_covers(lab, make_gate):
    """And what the envelope covers says so in words (Mei, F117: set_value answered "lockin.amplitude 0 V → 100 mV
    (envelope)", which meant nothing to her)."""
    gate, approver = make_gate([])
    assert lab.read("vna", "power") == -30                             # inside the envelope's -90 … -10 dBm
    r = gate.set("vna", "rf", True)
    assert r.ok and INSIDE.search(r.message) and not approver.requests, r.message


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


# ------------------------------------------------------------------- F093: the first point that fails a guard

def test_a_cards_guard_line_names_the_first_point_that_fails_it(lab, make_engine):
    """Sam (F093): "tc.setpoint: at 30 K, laser.power's guard (|tc.T_sample| ≤ 20 K) fails" beside the watch's "at
    20 K (point 7 of 11)": the guard fails first at 22.5 K, the sweep's 8th point."""
    engine, gate, approver = make_engine([False])
    assert engine.run(PL_VS_T).status == "declined"
    line = next(i for i in approver.requests[0].items if "laser.power's guard" in i)
    # first on the card (0.3.63), and the 20 K step, at the edge, may set it off already (Sam, W037)
    assert line.startswith("Foreseen to stop early: tc.setpoint: at 20 K (point 7 of 11, so 6 come before it), where "
                           "tc.T_sample reads within 50 mK of the edge, or else at 22.5 K (point 8 of 11, so 7 come "
                           "before it), laser.power's guard (|tc.T_sample| ≤ 20 K) fails"), line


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
    # with the guard of what passes through it (Sam, F142, 0.3.63)
    assert "; laser.emission is on, so laser.power 2 mW reaches the sample; laser.power: stops if |tc.T_sample| > " \
           "20 K" in line, line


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
    assert "it applies smu.V (0 V, its safe value, as smu.output goes on, then as its own line says) and " \
           "smu.compliance_I at 100 µA (as it is now)" in line, line   # whole, never a riddle (Mei, F111)


# ------------------------------------------------------------------- F029, F055, F115, F116: said before the run

CHAIN = {"excitation": {"source": "lockin.amplitude", "form": "rms", "series_resistor": 1e7},
         "readings": {"lockin.X": {"gain": 1, "name": "R_xx"}}}
DIRAC = "plan: dirac_sweep\nsetup: {smu.output: on}\nsweep: {smu.V: {from: -1, to: 1, step: 0.5}}\n" \
        "measure: [lockin.X, lockin.Y, smu.I]"


def test_validate_and_the_card_say_the_chains_excitation_is_at_zero(tmp_path):
    """Mei (F029, F055): the chain named lockin.amplitude as the excitation, at 0 V; validate_plan said "ok" and the
    card listed only smu.output and smu.V; "lockin.X shows no signal" came after a wasted 77 s run, though the
    quickstart says an excitation at 0 is among the card's warnings."""
    rt = runtime(tmp_path, [False])
    rt.measurement_chain("setup", CHAIN, by="human")
    assert rt.lab.read("lockin", "amplitude") == 0
    said = rt.validate(DIRAC)
    assert "note: the measurement chain's excitation, lockin.amplitude, is 0 V and the plan doesn't set it, so what " \
           "the run reads through it is noise alone: set it in the plan's setup" in said, said
    assert rt.run(DIRAC).startswith("declined")
    assert any("the measurement chain's excitation, lockin.amplitude, is 0 V" in i
               for i in rt.gate.approver.requests[0].items), rt.gate.approver.requests[0]
    lit = DIRAC.replace("setup: {smu.output: on}", "setup: {smu.output: on, lockin.amplitude: 0.01}")
    assert "excitation" not in rt.validate(lit)


def test_the_excitation_note_is_only_for_a_plan_that_reads_through_the_chain(tmp_path):
    """A gate-leakage plan that read smu.I alone was told to set the chain's excitation (lockin.amplitude, through
    10 MΩ to lockin.X), which would only drive a current through the sample for nothing."""
    rt = runtime(tmp_path, [False])
    rt.measurement_chain("setup", CHAIN, by="human")
    leak = "plan: leak\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 2, step: 0.5}}\nsettle: 1\n" \
           "measure: [smu.I]"
    assert "excitation" not in rt.validate(leak)
    assert rt.run(leak).startswith("declined")
    assert not any("excitation" in i for i in rt.gate.approver.requests[0].items), rt.gate.approver.requests[0]


def test_validate_and_the_card_say_a_settle_shorter_than_the_lockins_time_constant(tmp_path):
    """Mei (F115): "settle 0 s is under 5 × lockin.tc" came only in the run's result; validate_plan and the card were
    silent."""
    rt = runtime(tmp_path, [False])
    said = rt.validate(DIRAC)
    assert "note: settle 0 s is under 5 × lockin.tc (5 × 100 ms = 0.5 s): each reading still lags the step before " \
           "it; settle ≥ 0.5 s" in said, said
    assert rt.run(DIRAC).startswith("declined")
    assert any("settle 0 s is under 5 × lockin.tc" in i for i in rt.gate.approver.requests[0].items)
    assert "lags" not in rt.validate(DIRAC + "\nsettle: 1")


def test_an_excitations_card_says_what_the_chain_drives_through_the_sample(tmp_path):
    """Mei (F116): "lockin.amplitude 100 mV → 1 V ... outside the project envelope" said nothing of 100 nA rms through
    the device, which the chain on record (10 MΩ in series) told."""
    rt = runtime(tmp_path, [False, False])
    rt.measurement_chain("setup", CHAIN, by="human")
    assert not rt.gate.set("lockin", "amplitude", 1.0).ok
    card = str(rt.gate.approver.requests[0])
    assert "through the measurement chain on record, that is 100 nA rms through the sample (lockin.amplitude = 1 V " \
           "rms through 10 MΩ = 100 nA rms)" in card, card
    assert rt.run("plan: exc\nsetup: {lockin.amplitude: 0.5}\nsweep: {smu.nplc: {values: [1, 2]}}\n"
                  "measure: [lockin.X]").startswith("declined")
    assert "that is 50 nA rms through the sample" in str(rt.gate.approver.requests[1])


# ------------------------------------------------------------------- F063: a set point elsewhere still on its way

def test_a_runs_card_says_a_field_still_coming_down_outside_the_run(tmp_path):
    """Prof. Adeyemi (F063): gate_sweep_D7's card, 44 s after Bring to safe, listed the smu, lockin and envelope lines
    and nothing of magnet.B_actual, ~480 mT, still ramping to 0 T. The card and validate_plan say it."""
    rt = runtime(tmp_path, [True, False])
    assert rt.gate.set("magnet", "B", 0.5).ok                          # up, and there
    assert rt.gate.set("magnet", "B", 0, wait=False).ok                # on its way down, as Bring to safe leaves it
    assert rt.lab.read("magnet", "B_actual") > 0.4
    note = "Meanwhile, outside this run: magnet.B is still on its way to 0 T, its safe value (magnet.B_actual "
    assert "note: " + note in rt.validate(DIRAC)
    assert rt.run(DIRAC).startswith("declined")
    card = rt.gate.approver.requests[1]   # shown, or in its details (brief_card: at most 5 lines shown)
    assert any(i.startswith(note) for i in card.items + card.details), card


def test_a_set_point_that_got_there_is_not_said(tmp_path):
    rt = runtime(tmp_path, [True])
    assert rt.gate.set("magnet", "B", 0.5).ok
    assert "Meanwhile" not in rt.validate(DIRAC)


# ------------------------------------------------------------------- the new lines, in a reader's language

@pytest.mark.parametrize("english", [
    "smu.output: now off, plan uses on; it applies smu.V (0 V, its safe value, as smu.output goes on, then as its own line "
    "says) and smu.compliance_I (as its own line says)",
    "smu.V: now 0 V, plan uses -1 … 1 V; ramp 0.5 V/s; stops if |smu.I| > 1 nA (the lab's guard, smu.compliance_I "
    "1 µA is above it, so the guard stops the run first, now 10.71 fA)",
    "smu.V: now 0 V, plan uses 0 … 14 V; ramp 0.5 V/s; stops if |smu.I| > 1e-09 A (now 10.71 fA); smu.compliance_I "
    "at 1 nA, no higher than the guard's 1 nA, holds smu.I there: a reading at 1 nA trips the guard too",
    "tc.setpoint: at 22.5 K (point 8 of 11, so 7 come before it), laser.power's guard (|tc.T_sample| ≤ 20 K) fails "
    "while laser.power is away from safe in the run",
    "smu.V 0 V → 13 V; ramp 0.5 V/s (~30 s)",
    "smu.V 13 V is at or past 12.05 V, where it tripped its guard at 20:02 (|smu.I| = 10.01 nA > 1 nA): it would go "
    "through there again",
    "smu.V 13 V is at or past 12.05 V, where it tripped its guard at 2026-12-19 20:02 (|smu.I| = 10.01 nA > 1 nA): it "
    "would go through there again",
    "laser.shutter: now closed, plan uses open; laser.emission is on, so laser.power 2 mW reaches the sample",
    "At the end everything it changed is back at safe: laser.shutter closed; as before the plan, still on: "
    "laser.emission on, laser.power 2 mW",
    "the measurement chain's excitation, lockin.amplitude, is 0 V and the plan doesn't set it, so what the run reads "
    "through it is noise alone: set it in the plan's setup",
    "settle 0 s is under 5 × lockin.tc (5 × 100 ms = 0.5 s): each reading still lags the step before it; "
    "settle ≥ 0.5 s",
    "Meanwhile, outside this run: magnet.B is still on its way to 0 T, its safe value (magnet.B_actual 480 mT now)",
    "through the measurement chain on record, that is 100 nA rms through the sample (lockin.amplitude = 1 V rms "
    "through 10 MΩ = 100 nA rms)",
])
def test_the_new_card_lines_read_in_chinese(english):
    """The lines these fixes put on cards read in a person's language as the others do (cardlang), every number,
    key and sign kept."""
    import re
    from labharness import cardlang
    zh = cardlang.line(english, "zh-Hans")
    assert zh != english, english
    keys = re.compile(r"[A-Za-z_][\w-]*\.\w+")
    assert not re.search(r"\b(?!(?:on|off|rms|open|closed)\b)[a-z]{4,}\b", keys.sub("", zh)), zh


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
