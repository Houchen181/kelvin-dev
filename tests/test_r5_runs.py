"""Safety II (0.3.63): a run's card and its rehearsal say what the real run will do, the stop included.

Each fact is decided in one place, and these tests hold every path to it:
- what stops a run at its points besides its guards (the lab's stop-the-run watches, edge-triggered and scoped by
  stop_run, and the interlocks): runstops.RunStops, for the real run and its rehearsal alike, and gate.trips for the
  card's foresight;
- what a stopped plan's on_abort does: engine._on_abort (never away from safe after a stop; one card for the whole
  sequence otherwise; a trip holds temperature and field: gate.holds_on_trip);
- what a plan's card approves: gate.plan_approval (a guard past its limit refused, an interlock its own setup fixes
  checked as the drive moves, foreseen stops first, after: values at the end, why an envelope instrument asks);
- what a card that lets something reach the sample says: gate._reach_lines, held lines, rate words;
- the trip's after-life: auto_after_trip: checked (gate.unchecked, device_checked);
- the rehearsal's time: Lab.make_twin carries a mounted device's protection.
The property test runs random plans x watches x on_abort on the real (simulated) lab and on its rehearsal and holds
that they stop alike; the matrix holds the card lines; the journeys are round 4's (Sam, Tomás, Prof. Adeyemi, Erik,
Priya, Haines, Kenji, Hana, Mei, Alex, Wei).
"""
import itertools
import random
import re

import pytest

from labharness import ScriptedApprover
from labharness.engine import RunEngine
from labharness.eventlog import EventLog, RunStore
from labharness.gate import SafetyGate
from labharness.runstops import RunStops, watch_stops
from simlab import build_virtual_lab, demo_envelope
from test_script_runs import folder  # noqa: F401  (a lab script's folder, with fake pyvisa and pyserial)


def engine_on(lab, answers=(), tmp_path=None, envelope=True):
    approver = ScriptedApprover(list(answers))
    gate = SafetyGate(lab, approver, EventLog(None, lab.clock), envelope=demo_envelope(lab) if envelope else None)
    return RunEngine(gate, RunStore(tmp_path / "runs" if tmp_path is not None else None)), gate, approver


def runtime(tmp_path, answers=(True,) * 50):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover(list(answers)), tmp_path / "data")


def card_text(approver, k=-1):
    return str(approver.requests[k])


def stop_of(report):
    """How a run ended, as its message says: (kind, points)."""
    m = report.message
    if report.status == "done":
        return "done", report.points
    head = m.split("; then ")[0]
    if "tripped at" in head:
        return "trip", report.points
    if "stopped by a watch" in head:
        return "watch", report.points
    if "the interlock on" in head:
        return "interlock", report.points
    return report.status, head


def abort_of(report):
    """What its on_abort did after the stop: never after a stop, one card, or nothing to do."""
    m = report.message
    if "not done: after a stop" in m:
        return "not after a stop"
    if "on_abort's card" in m or "its on_abort card" in m:
        return "one card"
    return "none"


WARM_LASER = {"plan": "warm_laser", "setup": {"tc.heater_range": "high", "laser.emission": "on", "laser.power": 2},
              "sweep": {"tc.setpoint": {"values": [5, 12, 26, 30]}}, "settle": 30, "measure": ["tc.T_sample"]}
WARM = {"plan": "warm", "setup": {"tc.heater_range": "high"}, "sweep": {"tc.setpoint": {"values": [5, 12, 26, 30]}},
        "settle": 30, "measure": ["tc.T_sample"]}
GATE = {"plan": "gate", "setup": {"smu.output": "on"}, "sweep": {"smu.V": {"from": 0, "to": 14, "step": 1}},
        "settle": 0.5, "measure": ["smu.I"]}
ON_ABORTS = {"none": None, "laser up": {"laser.emission": "on"}, "gate up": {"smu.V": 3, "smu.output": "on"},
             "toward safe": {"smu.V": 0}}


def cases(n=14, seed=20261223):
    """Random plans x watch scopes x holds x on_abort, the same each run."""
    rng = random.Random(seed)
    every = list(itertools.product([WARM_LASER, WARM, GATE], [True, "uses", False], [0.0, 10.0], list(ON_ABORTS)))
    return rng.sample(every, n)


@pytest.mark.parametrize("plan,stop_run,hold,on_abort", cases())
def test_the_rehearsal_stops_where_and_as_the_real_run_does(plan, stop_run, hold, on_abort):
    """Class test of Sam's F011, F031, W039, Y052 (a dry run stopped by a watch at point 1, the real run going on to a
    trip) and F010, F030, F067, W038, W040, Y051 (the rehearsal's on_abort switched the laser back on "(approved)"
    after a watch's stop): over random plans, watch scopes and on_abort steps, the rehearsal and the run on the same
    lab stop at the same point, for the same reason, and their on_abort does the same; a rehearsal never says an
    on_abort step was approved."""
    lab = build_virtual_lab(seed=1)
    lab.config.watches[0].update(stop_run=stop_run, **{"for": hold})
    p = dict(plan, on_abort=ON_ABORTS[on_abort]) if ON_ABORTS[on_abort] else dict(plan)
    engine, gate, approver = engine_on(lab, [True] * 6)
    sim = engine.simulate(p)
    real = engine.run(p)
    assert stop_of(sim) == stop_of(real), (sim.message, real.message)
    assert abort_of(sim) == abort_of(real), (sim.message, real.message)
    if "; then " in sim.message:
        assert "(approved)" not in sim.message.split("; then ", 1)[1], sim.message


def test_a_watch_whose_alarm_is_up_as_the_run_begins_stops_neither_the_rehearsal_nor_the_run():
    """Sam (F011, F031, W039, Y052): gate_leak_again with tc.T_sample at 30 K, the watch's alarm already up: the dry
    run said 'stopped by a watch at point 1', the real run went 17 points to a gate trip. Both now go to the trip, and
    the card says the watch doesn't stop it (its alarm is up), as the monitor's alarm doesn't fire again."""
    lab = build_virtual_lab(seed=1)
    lab.instruments["tc"].backend.state.update(T_sample=30.0, setpoint=30.0, heater_range="high")
    engine, gate, approver = engine_on(lab, [True] * 4)
    stops = RunStops(gate, ["tc", "smu"], "test", lab.snapshot())
    assert stops.watches and stops.inside[0] is None   # out of range as it begins: its alarm is up
    assert not stops.check({"tc.T_sample": 31.0})
    plan = dict(GATE, measure=["smu.I", "tc.T_sample"])
    sim, real = engine.simulate(plan), engine.run(plan)
    assert stop_of(sim)[0] == stop_of(real)[0] == "trip", (sim.message, real.message)
    lines, _ = gate.trips("tc.setpoint", [30.0, 40.0], stops="the run", plan_uses=["tc"])
    assert any(re.search(r"doesn't stop the run: tc\.T_sample is (29|30)\.?\d* K now, past it already", t)
               for t in lines), lines


def test_a_watch_crossed_during_the_real_run_stops_it_as_its_card_and_rehearsal_say():
    """Sam (F031): warmup_with_laser's card and dry run said the lab watch stops the run at 20 K; the real run went to
    30 K and ended 'done' (the monitor reads on its own clock). The engine checks the watch at its points, as the
    rehearsal does: it stops there, the laser off."""
    lab = build_virtual_lab(seed=1)
    engine, gate, approver = engine_on(lab, [True] * 3)
    plan = dict(WARM, setup={"tc.heater_range": "high", "laser.emission": "on", "laser.shutter": "open"},
                on_abort={"smu.V": 3, "laser.emission": "on", "tc.setpoint": 30})
    sim, real = engine.simulate(plan), engine.run(plan)
    assert stop_of(real) == stop_of(sim) == ("watch", 3), (sim.message, real.message)
    assert lab.read("laser", "emission") is False
    for r in (sim, real):   # never after a stop, on either: not asked, not done, said
        assert "its on_abort's smu.V 3 V, laser.emission on, tc.setpoint 30 K not done: after a stop (stopped by a " \
               "watch (tc.T_sample = " in r.message, r.message
    assert lab.read("smu", "V") == 0 and len(approver.requests) == 1   # only the plan's own card was asked


def test_a_watch_on_a_reading_the_run_doesnt_record_stops_it_as_its_card_and_rehearsal_say():
    """Review of 0.3.63 (F031's class): the run checked a watch only on its own row's readings, so a plan that didn't
    measure tc.T_sample went on to 30 K with the laser on, its card saying the watch stops it at 26 K and its dry run
    going on to the end. The watch's reading is read at each point, as the preflight read it: card, rehearsal and run
    stop alike."""
    lab = build_virtual_lab(seed=1)
    engine, gate, approver = engine_on(lab, [False, True])
    plan = dict(WARM, setup={"tc.heater_range": "high", "laser.emission": "on", "laser.shutter": "open"},
                measure=["lockin.X"])
    engine.run(plan)   # declined: only its card
    assert card_text(approver, 0).splitlines()[1].startswith("  - Foreseen to stop early: tc.setpoint: at 26 K "
                                                             "(point 3 of 4"), card_text(approver, 0)
    sim, real = engine.simulate(plan), engine.run(plan)
    assert stop_of(sim) == stop_of(real) == ("watch", 3), (sim.message, real.message)
    assert lab.read("laser", "emission") is False


def test_a_watch_out_of_range_whose_alarm_isnt_up_yet_stops_the_run_after_its_hold():
    """Review of 0.3.63: a reading out of range as the run began was taken as its alarm being up, so the run's check
    never fired, though the monitor's alarm, its for: not passed yet, went up a few seconds in and stopped the real
    run while the rehearsal ran on, its card saying the watch doesn't stop it. Whether the alarm is up is the monitor's
    word (gate.watch_alarm), for the run, its rehearsal (gate.rehearsing) and its card alike."""
    from labharness.runstops import alarm_up
    lab = build_virtual_lab(seed=1)
    lab.instruments["tc"].backend.state.update(T_sample=21.0, setpoint=21.0, heater_range="high")
    engine, gate, approver = engine_on(lab, [True] * 4)
    w = lab.config.watches[0]
    assert alarm_up(gate, w, 21.0)   # no monitor's word: out of range has its alarm up
    gate.watch_alarm = lambda watch: False   # the monitor: not up yet (held 3 s of its 10)
    assert not alarm_up(gate, w, 21.0) and not alarm_up(gate, w, 19.0)
    stops = RunStops(gate, ["tc", "laser"], "test", lab.snapshot())
    assert stops.inside[0] is not None   # its hold counts from the run's start
    lab.clock.sleep(11)
    assert stops.check({"tc.T_sample": 21.5}) and "a watch (tc.T_sample = 21.5 K" in gate.stop_reason
    twin_gate = gate.rehearsing(SafetyGate(lab.make_twin(), ScriptedApprover([]), EventLog(None, lab.clock)))
    assert not alarm_up(twin_gate, w, 21.0)
    lines, _ = gate.trips("tc.setpoint", [21.0, 25.0], stops="the run", plan_uses=["tc", "laser"])
    assert any(t.endswith("stops the run") for t in lines) and not any("doesn't stop" in t for t in lines), lines


def test_the_preflight_needs_a_scoped_watchs_reading_only_for_a_run_it_stops():
    """Review of 0.3.63: drive_needs took stop_run: uses as true, so a gate sweep using only smu was refused when the
    cryostat couldn't be read, 'the lab watch on it stops the run', which it never would."""
    lab = build_virtual_lab(seed=1)
    engine, gate, _ = engine_on(lab)
    from labharness.plans import load_plan
    plan = load_plan(GATE)
    assert "T_sample" in engine.needs(plan).get("tc", {})   # stop_run: true stops every run
    lab.config.watches[0]["stop_run"] = "uses"
    assert "T_sample" not in engine.needs(plan).get("tc", {}), engine.needs(plan)
    laser = load_plan(dict(GATE, setup={"smu.output": "on", "laser.emission": "on"}))
    assert "T_sample" in engine.needs(laser).get("tc", {})   # a run that uses the laser it acts on


def test_a_runs_own_stop_for_a_watch_raises_the_watchs_alarm_as_the_monitors_would(tmp_path):
    """Review of 0.3.63: a run stopped at its point by a lab watch raised no alarm: nothing reached the notice row or
    the phones, no Got it was needed, and auto mode switched the laser on again at once; with the reading back in range
    before the monitor's for: had passed, no alarm ever came. The run's stop raises the watch's own alarm (Monitor.
    run_stop), which keeps what it sent to safe off auto mode until a person says Got it, cleared or not."""
    rt = runtime(tmp_path)
    said = rt.run("plan: warm_laser\nsetup: {tc.heater_range: high, laser.emission: on, laser.shutter: open}\n"
                  "sweep: {tc.setpoint: {values: [5, 12, 26, 30]}}\nsettle: 30\nmeasure: [tc.T_sample]\n")
    assert "stopped by a watch (tc.T_sample = " in said, said
    alarm = next(a for a in rt.monitor.alarms if a.kind == "reading")
    assert alarm.text.startswith("tc.T_sample = ") and "laser.emission" in alarm.acted, alarm
    assert alarm.actions[0] == "stopped the running plan" and not alarm.acknowledged, alarm.actions
    laser = rt.lab.instruments["laser"]
    assert rt.gate.alarm_open(laser) and rt.lab.read("laser", "emission") is False
    for _ in range(3):   # the sample cools back in range: the alarm clears, and still waits for Got it
        rt.lab.clock.sleep(11)
        rt.monitor.tick()
    assert len([a for a in rt.monitor.alarms if a.kind == "reading"]) == 1   # the monitor didn't raise it again
    assert rt.gate.alarm_open(laser)
    rt.acknowledge_alarm(alarm.id, "Sam")
    assert not rt.gate.alarm_open(laser)
    lab = build_virtual_lab(seed=1)   # no monitor listening (a bare gate, a rehearsal's twin): the gate keeps it
    engine, gate, _ = engine_on(lab, [True] * 3)
    report = engine.run(dict(WARM, setup={"tc.heater_range": "high", "laser.emission": "on"}))
    assert stop_of(report)[0] == "watch" and gate.alarm_open(lab.instruments["laser"]), report.message


def test_a_scoped_watch_leaves_a_run_without_what_it_acts_on_alone(tmp_path):
    """Hana (F019, Q183): the laser's watch stopped every running plan, a transport R(T) with the laser off too. A
    watch with stop_run: uses stops only a run that uses an instrument its then: acts on, in the run, its rehearsal,
    its card and the monitor alike; the lab config reads it, and describe_instrument says it."""
    from labharness.labconfig import load_lab_config
    lab = build_virtual_lab(seed=1)
    w = lab.config.watches[0]
    w["stop_run"] = "uses"
    assert not watch_stops(w, ["tc"]) and watch_stops(w, ["tc", "laser"]) and watch_stops(w, None)
    engine, gate, approver = engine_on(lab, [True] * 3)
    sim, real = engine.simulate(WARM), engine.run(WARM)
    assert stop_of(sim) == stop_of(real) == ("done", 4), (sim.message, real.message)
    assert "the run recorded tc.T_sample" in " ".join(real.warnings)   # still said, never "no problems found"
    lab2 = build_virtual_lab(seed=1)
    lab2.config.watches[0]["stop_run"] = "uses"
    engine2, gate2, _ = engine_on(lab2, [True] * 3)
    assert stop_of(engine2.run(WARM_LASER))[0] in ("trip", "watch")
    assert "and stops a run that uses laser" in gate2.describe("laser")
    cfg = load_lab_config({"lab": "x", "instruments": {"tc": {"card": "virtual/temperature-controller"},
                                                       "laser": {"card": "virtual/laser"}},
                           "watch": [{"read": "tc.T_sample", "above": 20, "then": {"laser.emission": "off"},
                                      "stop_run": "uses"}]}, lab.registry)
    assert cfg.watches[0]["stop_run"] == "uses"
    with pytest.raises(Exception, match="stop_run"):
        load_lab_config({"lab": "x", "instruments": {"tc": {"card": "virtual/temperature-controller"}},
                         "watch": [{"read": "tc.T_sample", "above": 20, "stop_run": "sometimes"}]}, lab.registry)


def test_kelvin_help_finds_how_to_keep_a_lab_watch_to_the_runs_it_protects():
    """Hana (Q183): the watch-level stop_run was undocumented, and kelvin_help didn't surface it."""
    from labharness import guide
    said = guide.search("A lab watch for the laser stops my transport runs with the laser off. How do I keep it to "
                        "runs that use the laser?")
    assert "`stop_run`" in said and "`uses` (only a run that uses an instrument its `then:` acts on" in said, said[:1500]


def test_the_monitor_stops_only_work_a_scoped_watch_covers():
    """Hana (F019): the monitor's own stop follows the same scope as a run's (runstops.watch_stops)."""
    from labharness.monitor import Monitor, Watch
    lab = build_virtual_lab(seed=1)
    engine, gate, _ = engine_on(lab)
    held = {"tc"}
    monitor = Monitor(lab, gate, lambda *a: None, in_use=lambda name: name in held)
    w = monitor.add(Watch("tc.T_sample", above=20, every=1, then=[("laser", "emission", False)], stop_run="uses",
                          source="lab"))
    lab.instruments["tc"].backend.state.update(T_sample=25.0)
    before = gate.stop_generation
    monitor.tick()
    assert gate.stop_generation == before and "nothing" not in " ".join(monitor.alarms[0].actions)
    held.add("laser")
    monitor.remove(w.id)
    monitor.add(Watch("tc.T_sample", above=20, every=1, then=[("laser", "emission", False)], stop_run="uses",
                      source="lab"))
    monitor.tick()
    assert gate.stop_generation == before + 1


# ------------------------------------------------------------------- on_abort: one card, never after a stop

ON_ABORT_GATE = dict(GATE, on_abort={"smu.V": 5, "smu.output": "on"})


def test_a_stopped_plans_on_abort_is_one_card_with_its_whole_sequence_and_end(lab, make_engine):
    """Sam (F144, F149, Y048, Q134, Q142): after the gate tripped, one card asked 'smu.V 0 V → 5 V ... output off', the
    next 'output off → on; it applies smu.V at 0 V', and approving V = 5 V did nothing. Now one card lists the whole
    sequence in order and the state it ends in; approved, it runs as listed (the output puts its level back)."""
    engine, gate, approver = make_engine([True, True])
    report = engine.run(ON_ABORT_GATE)
    assert stop_of(report)[0] == "trip", report.message
    assert len(approver.requests) == 2
    card = approver.requests[1]
    assert card.title == "After plan gate stopped, its on_abort asks: run its whole sequence?"
    assert card.items[0].startswith("After plan gate stopped (smu.V tripped at ") and "one yes; declined, none of it" \
        in card.items[0]
    assert card.items[1].startswith("1. smu.V 0 V → 5 V") and card.items[2].startswith("2. smu.output off → on")
    assert "smu.V (0 V, its safe value, as smu.output goes on, then as its own line says)" in card.items[2], card.items
    assert card.items[-1] == "It leaves smu.V 5 V, smu.output on, away from safe, until a person brings them back"
    assert "(on_abort's card, approved)" in report.message
    assert lab.read("smu", "V") == pytest.approx(5) and lab.read("smu", "output") is True


def test_declining_the_on_abort_card_runs_none_of_it(lab, make_engine):
    """Sam (F144, Q134): declining one step left the next to ask. Declined, the card runs nothing of on_abort."""
    engine, gate, approver = make_engine([True, False])
    report = engine.run(ON_ABORT_GATE)
    assert len(approver.requests) == 2
    assert "declined: nothing its on_abort card asked for ran (smu.V 5 V, smu.output on); those drives stay at " \
           "safe" in report.message, report.message
    assert lab.read("smu", "V") == 0 and lab.read("smu", "output") is False


def test_declining_the_on_abort_card_still_runs_its_steps_toward_safe(lab, make_engine):
    """Review of the one card: a decline returned before any of on_abort ran, so a laser a person had on stayed on,
    though on_abort switched it off (a step toward safe, never asked); 0.3.62 ran it. The card says such steps run
    either way, and they do: only what it asked is cancelled."""
    engine, gate, approver = make_engine([True, True, False])
    assert gate.set("laser", "emission", True).ok   # a person's laser, on before the plan
    report = engine.run(dict(GATE, on_abort={"laser.emission": "off", "smu.V": 3}))
    card = approver.requests[-1]
    assert card.title.endswith("its on_abort asks: run its whole sequence?")
    assert "(its steps toward safe, laser.emission off, run either way)" in card.items[0], card.items
    assert [i for i in card.items if i.startswith("1. ")] and not [i for i in card.items if i.startswith("2. ")]
    assert "declined: nothing its on_abort card asked for ran (smu.V 3 V)" in report.message, report.message
    assert "laser.emission on → off" in report.message, report.message
    assert lab.read("laser", "emission") is False and lab.read("smu", "V") == 0


def test_the_rehearsal_says_its_on_abort_asks_a_person_never_approved(lab, make_engine):
    """Sam (W038): 'dry run: ... then smu.V 0 V → 13 V, 30 s (approved)' while the real run asked a person, who
    declined. The rehearsal says the card asks."""
    engine, gate, approver = make_engine([])
    sim = engine.simulate(dict(GATE, on_abort={"smu.output": "on", "smu.V": 3}))
    tail = sim.message.split("; then ", 1)[1]
    assert "(approved)" not in tail and "(if a person approves its on_abort card)" in tail, sim.message
    assert any("run its whole sequence?" in r for r in sim.would_ask), sim.would_ask


def test_an_on_abort_whose_guard_is_past_its_limit_is_not_done(lab, make_engine):
    """Sam (F069 class): an on_abort that raised the laser with the sample past its guard was asked, then tripped at
    its first step. It is refused as the same change alone is."""
    engine, gate, approver = make_engine([True])
    plan = dict(WARM_LASER, sweep={"tc.setpoint": {"values": [5, 12, 26]}},
                on_abort={"laser.emission": "on", "laser.power": 10})
    report = engine.run(plan)
    assert stop_of(report)[0] == "trip" and len(approver.requests) == 1, report.message
    assert "its on_abort's laser.emission on, laser.power 10 mW not done: laser.power: its guard needs " \
           "|tc.T_sample| ≤ 20 K" in report.message, report.message
    assert lab.read("laser", "emission") is False


def test_auto_mode_answers_the_on_abort_card_where_it_covers_every_step(lab, make_engine, monkeypatch):
    """After a failure (no trip, no Stop), auto mode covers an on_abort within its ranges, as before: one decision for
    the whole card."""
    engine, gate, approver = make_engine([])
    gate.auto = True
    lockin, taken = lab.instruments["lockin"].backend, []

    def measure_X():
        taken.append(1)
        if len(taken) > 2:
            raise RuntimeError("the lock-in's reply was garbled")
        return 0.0
    monkeypatch.setattr(lockin, "measure_X", measure_X, raising=False)
    report = engine.run({"plan": "g", "setup": {"smu.output": "on"}, "sweep": {"smu.V": {"values": [0.5, 1, 1.5]}},
                         "measure": ["smu.I", "lockin.X"], "on_abort": {"smu.output": "on", "smu.V": 3}})
    assert "garbled" in report.message and "(on_abort's card, auto-approved)" in report.message, report.message
    assert lab.read("smu", "V") == 3 and not approver.requests


# ------------------------------------------------------------------- a trip holds temperature and field

def test_a_gate_trip_leaves_the_heater_and_the_set_point_where_they_are(lab, make_engine):
    """Tomás (F152, Y014, Q040): 'smu.V tripped at 12.05 V ...; then tc.heater_range low → off (safe state)' changed
    the sample's temperature at field. A guard's trip sends what reaches the sample to safe; temperature and field
    hold (the owner's decision), unless the lab config's safe_actions says safe."""
    engine, gate, approver = make_engine([True, True])
    plan = dict(GATE, setup={"tc.heater_range": "low", "tc.setpoint": 2, "smu.output": "on"})
    report = engine.run(plan)
    assert stop_of(report)[0] == "trip", report.message
    assert lab.read("tc", "heater_range") == "low" and "tc.heater_range" not in report.message.split("then ")[0]
    assert "a guard's trip holds temperature and field" in report.message, report.message
    assert lab.read("smu", "output") is False
    lab.config.safe_actions["tc.heater_range"] = "safe"
    lab.instruments["smu"].backend.state.update(V=0.0, output=False)
    report = engine.run(plan)
    assert lab.read("tc", "heater_range") == "off", report.message


def test_a_scripts_clean_up_after_a_trip_holds_temperature_and_field_as_a_plans_does(folder, tmp_path):
    """Review of 0.3.63: the owner's 'a trip holds temperature and field' was a plan's only: a lab script whose gate
    tripped switched the heater off and waited 10 min for tc.setpoint 0 K, while the same sweep as a plan kept the
    heater on. A script's clean-up after a trip holds them as a plan's does (gate.holds_on_trip)."""
    from test_script_runs import run as run_script, write
    lab = build_virtual_lab(seed=1)
    write(folder, "trip.py", """
        from kelvin import lab
        lab.set("tc.heater_range", "low")
        lab.set("tc.setpoint", 2)
        lab.set("smu.output", True)
        for v in range(0, 15):
            lab.set("smu.V", v)
            print("I", lab.get("smu.I"))
    """)
    gate, request, report = run_script(lab, folder, tmp_path, "trip.py", answers=(True,) * 5)
    assert "tripped at" in report.message, report.message
    assert lab.read("tc", "heater_range") == "low" and lab.read("tc", "setpoint") > 1, report.message
    assert "a guard's trip holds temperature and field" in report.message, report.message
    assert "has not got closer to 0 K" not in report.message, report.message
    assert lab.read("smu", "output") is False and lab.read("smu", "V") == 0


def test_a_stop_and_bring_to_safe_still_switch_the_heater_off(lab, make_engine):
    """Only a trip holds: a person's Stop sends the run's drives to safe as before (Bring to safe too)."""
    engine, gate, approver = make_engine([True])

    def progress(event):
        if event.get("event") == "point" and event.get("done") == 2:
            gate.request_abort()
    engine.progress = progress
    engine.run(dict(GATE, setup={"tc.heater_range": "low", "tc.setpoint": 2, "smu.output": "on"}))
    assert lab.read("tc", "heater_range") == "off"


# ------------------------------------------------------------------- auto mode after a trip: the device checked

def test_after_a_trip_auto_mode_waits_for_the_device_checked_not_only_got_it(tmp_path):
    """Sam (F145, Y047, Q135): after Got it on a 12.05 V breakdown trip, auto mode re-energised the gate. With
    auto_after_trip: checked (the default) it waits until a person says the device was checked; the portal's alarm
    has Device checked for it."""
    rt = runtime(tmp_path)
    assert rt.lab.config.auto_after_trip == "checked"
    assert rt.gate.set("smu", "output", True).ok
    assert rt.gate.set("smu", "V", 13.0).action == "tripped"
    alarm = next(a for a in rt.monitor.alarms if a.kind == "trip")
    assert next(a for a in rt.alarms_view() if a["id"] == alarm.id).get("check") is True
    assert rt.acknowledge_alarm(alarm.id, "Sam")
    rt.gate.auto = True
    asked = len(rt.approver.requests)
    said = rt.set("smu", "V", 3)
    assert "auto-approved" not in said and len(rt.approver.requests) == asked + 1, said
    assert "nobody has said the device was checked since" in card_text(rt.approver), card_text(rt.approver)
    assert rt.acknowledge_alarm(alarm.id, "Sam", checked=True)
    assert not next(a for a in rt.alarms_view() if a["id"] == alarm.id).get("check")
    assert "(auto-approved)" in rt.set("smu", "V", 4)
    assert any(e.get("type") == "device_checked" for e in rt.gate.log.events())


def test_acknowledged_keeps_the_old_after_trip_rule(lab, make_gate):
    lab.config.auto_after_trip = "acknowledged"
    gate, approver = make_gate([True, True, True])
    assert gate.set("smu", "output", True).ok and gate.set("smu", "V", 13.0).action == "tripped"
    gate.got_it()
    gate.auto = True
    assert "(auto-approved)" in gate.set("smu", "V", 2).message


# ------------------------------------------------------------------- a plan whose guard is past its limit

def test_a_plan_whose_guard_reads_past_its_limit_is_refused_as_a_single_change_is(lab, make_engine):
    """Sam (F069, F147, Y053, Q143): align_laser with T_sample at 30 K under its 20 K guard got an approvable card;
    the same single change is refused. The plan is refused before anything moves, saying what to do."""
    lab.instruments["tc"].backend.state.update(T_sample=30.0, setpoint=30.0, heater_range="high")
    engine, gate, approver = make_engine([])
    plan = {"plan": "align_laser", "setup": {"laser.emission": "on", "laser.shutter": "open"},
            "sweep": {"laser.power": {"from": 0, "to": 10, "step": 2}}, "measure": ["laser.P_detected"]}
    report = engine.run(plan)
    assert report.status == "refused" and not approver.requests
    assert "laser.power: its guard needs |tc.T_sample| ≤ 20 K, and it reads 30 K now, so it would trip at once: " \
           "bring it within the guard first" in report.message, report.message
    assert lab.read("laser", "emission") is False


def test_a_switch_that_lets_a_level_past_its_guard_reach_the_sample_is_refused(lab, make_engine):
    """Review of 0.3.63 (F069, F147's class): only the moved drive's own guards were checked, so opening the shutter
    onto 20 mW with the sample at 30 K under the laser's 20 K guard was asked and approved, alone or in a plan, and the
    run tripped at its first point, the light on the sample first. A switch is judged by the levels it lets reach the
    sample, as a single change and as a plan."""
    engine, gate, approver = make_engine([True] * 4)
    assert gate.set("laser", "emission", True).ok and gate.set("laser", "power", 20).ok
    lab.instruments["tc"].backend.state.update(T_sample=30.0, setpoint=30.0, heater_range="high")
    asked = len(approver.requests)
    r = gate.set("laser", "shutter", True)
    assert r.action == "refused" and len(approver.requests) == asked, r.message
    assert "switching laser.shutter open lets laser.power 20 mW reach the sample, and laser.power: its guard needs " \
           "|tc.T_sample| ≤ 20 K, and it reads 30 K now" in r.message, r.message
    report = engine.run({"plan": "look", "setup": {"laser.shutter": "open"}, "time": {"every": 1, "points": 3},
                         "measure": ["laser.P_detected"]})
    assert report.status == "refused" and len(approver.requests) == asked, report.message
    assert "lets laser.power 20 mW reach the sample" in report.message, report.message
    assert lab.read("laser", "shutter") is False


def test_the_on_abort_card_says_what_each_step_sets_off_as_its_own_card_did(lab, make_engine):
    """Review of the one card: it built each step's line itself and dropped what the step's own card had said: a set
    point that fails another drive's guard and sets off a lab watch (tc.setpoint 30 K with the laser at 2 mW). A step's
    lines are a single change's (gate._change_lines), and auto mode leaves such a card to a person."""
    engine, gate, approver = make_engine([True] * 4 + [False])
    assert gate.set("tc", "heater_range", "low").ok
    assert gate.set("laser", "emission", True).ok and gate.set("laser", "power", 2).ok
    engine.run(dict(GATE, on_abort={"tc.setpoint": 30}))
    card = approver.requests[-1]
    assert card.title.endswith("its on_abort asks: run its whole sequence?"), card.title
    step = next(i for i in card.items if i.startswith("1. "))
    assert "laser.power's guard (|tc.T_sample| ≤ 20 K) fails while laser.power is 2 mW" in step, step
    assert "the lab watch on tc.T_sample (above 20 K) sets laser.emission off" in step, step


def test_a_raw_chains_part_says_what_it_lets_reach_the_sample_as_the_single_change_does(lab, make_gate):
    """Review of 0.3.63 (F142's class on a chain): the chain's card said only "'SHUT OPEN': laser.shutter closed →
    open" with the laser at 2 mW and the field at 1 T, where the same change alone says what reaches the sample, its
    guard and the field's interlock. A chain's part has the single change's lines (gate._change_lines)."""
    gate, approver = make_gate([True] * 8)
    assert gate.set("magnet", "rate", 0.5).ok and gate.set("magnet", "B", 1.0).ok
    assert gate.set("laser", "emission", True).ok and gate.set("laser", "power", 2).ok
    asked = len(approver.requests)
    gate.raw("laser", "SHUT OPEN;SYST:BEEP")
    chain = str(approver.requests[asked])
    assert chain.startswith("Send this chain to laser?"), chain
    for said in ("laser.emission is on, so laser.power 2 mW reaches the sample",
                 "laser.power: stops if |tc.T_sample| > 20 K",
                 "magnet.B is 1 T, and its interlock needs tc.T_sample < 10"):
        assert said in chain, chain


def test_a_card_says_first_that_its_foresight_sees_the_run_stopped(lab, make_engine):
    """Erik (F090, Y032, Q087): 'laser.power's guard ... fails' and 'the lab watch ... stops the run' sat at items 7-8
    of 12. What its foresight sees ending the run comes first, and its title says so."""
    engine, gate, approver = make_engine([False])
    engine.run(WARM_LASER)
    card = approver.requests[0]
    assert card.title.endswith("; foreseen to stop early (its first line)"), card.title
    assert card.items[0].startswith("Foreseen to stop early: tc.setpoint: at 26 K"), card.items
    assert all(not i.startswith("Foreseen") for i in card.items[2:])


def test_the_guard_foresight_counts_the_readings_tracking_at_its_edge(lab, make_gate):
    """Sam (W037, F220): 'at 22 K (point 10 of 14 ...), laser.power's guard fails', while the dry run and the real run
    both tripped at the 20 K step, T_sample at 20.08 K. A set point at the edge may set it off: said, with the first
    that surely does."""
    gate, _ = make_gate([])
    values = [float(v) for v in range(4, 31, 2)]
    lines, acts = gate.trips("tc.setpoint", values, on=["laser.power"], stops="the run",
                             points=("the plan", [], values))
    guard = next(t for t in lines if "laser.power's guard" in t)
    assert guard.startswith("at 20 K (point 9 of 14, so 8 come before it), where tc.T_sample reads within 50 mK of "
                            "the edge, or else at 22 K (point 10 of 14, so 9 come before it), laser.power's guard"), guard
    assert acts


# ------------------------------------------------------------------- interlocks judged on the plan's own sequence

COOL_THEN_FIELD = {"plan": "gate_sweep_at_1T", "setup": {"tc.heater_range": "low", "tc.setpoint": 2,
                                                         "magnet.rate": 0.5, "magnet.B": 0.1},
                   "sweep": {"smu.V": {"values": [0, 0.5]}}, "measure": ["smu.I"], "after": {"magnet.B": 0}}


def test_a_plan_whose_setup_cools_before_the_field_is_judged_on_that_order(lab, make_engine):
    """Tomás (F151, Q039), Prof. Haines (F331, Q224): a setup that sets tc.setpoint 2 K before magnet.B 1 T was
    refused on the present 12 K. Its card now says the setup cools first and the interlock is checked as the field
    moves; one that moves the field first is refused, saying what would let it go."""
    lab.instruments["tc"].backend.state.update(T_sample=12.0, setpoint=12.0, heater_range="low")
    engine, gate, approver = make_engine([False])
    report = engine.run(COOL_THEN_FIELD)
    assert report.status == "declined", report.message
    card = card_text(approver)
    assert "its interlock needs tc.T_sample < 10, which doesn't hold now (now 12 K): the plan's setup sets " \
           "tc.setpoint to 2 K first before magnet.B moves, and it is checked again then" in card, card
    field_first = dict(COOL_THEN_FIELD, setup={"magnet.rate": 0.5, "magnet.B": 0.1, "tc.heater_range": "low",
                                               "tc.setpoint": 2})
    report = engine.run(field_first)
    assert report.status == "refused" and "set tc.setpoint in the plan's setup where tc.T_sample < 10 holds, before " \
        "magnet.B" in report.message, report.message


COOL_THEN_FIELD_TEXT = ("plan: gate_sweep_at_1T\n"
                        "setup: {tc.heater_range: low, tc.setpoint: 2, magnet.rate: 0.5, magnet.B: 0.1}\n"
                        "sweep: {smu.V: {values: [0, 0.5]}}\nmeasure: [smu.I]\nafter: {magnet.B: 0}\n")


def test_validate_and_the_queue_judge_a_plans_setup_fix_as_its_run_does(tmp_path):
    """Review of 0.3.63 (Tomás F151's class): only run_plan judged the interlock against the plan's own setup;
    validate_plan said it would be refused, advising what the plan already does, and queue_start refused it twice.
    What the plan's setup fixes is decided once (engine.setup_fixes, carried by the forecast) for every card."""
    rt = runtime(tmp_path, [False] * 4)
    rt.lab.instruments["tc"].backend.state.update(T_sample=12.0, setpoint=12.0, heater_range="low")
    said = rt.validate(COOL_THEN_FIELD_TEXT)
    assert "will be refused" not in said, said
    assert "the plan's setup sets tc.setpoint to 2 K first before magnet.B moves" in said, said
    rt.queue_add(COOL_THEN_FIELD_TEXT)
    said = rt.queue_start(by="human")
    assert "would be refused" not in said and said.startswith("declined"), said
    card = card_text(rt.approver)
    assert card.startswith("Run the queue") and "gate_sweep_at_1T's setup sets tc.setpoint to 2 K first before " \
        "magnet.B moves" in card, card


def test_a_scripts_interlock_refusal_gives_a_scripts_fix():
    """Review of 0.3.63: a lab script refused on the interlock was told to 'set tc.setpoint in the the script's
    setup', a setup scripts don't have: it is judged on the lab as it is when it starts."""
    lab = build_virtual_lab(seed=1)
    lab.instruments["tc"].backend.state.update(T_sample=12.0, setpoint=12.0, heater_range="low")
    gate = SafetyGate(lab, ScriptedApprover([]), EventLog(None, lab.clock))
    _, _, problems = gate.plan_approval({"magnet.B": [0.1, 0.0]}, noun="the script")
    said = "; ".join(problems)
    assert said.startswith("interlock: magnet.B needs tc.T_sample < 10"), said
    assert "the the" not in said and "script's setup" not in said, said
    assert "set tc.setpoint where tc.T_sample < 10 holds and let tc.T_sample get there before the script starts" \
        in said, said


WARM_READ_LASER = ("plan: warm_read_laser\nsetup: {tc.heater_range: high}\n"
                   "sweep: {tc.setpoint: {values: [5, 12, 26, 30]}}\nsettle: 30\n"
                   "measure: [tc.T_sample, laser.P_detected]\n")


def test_a_scoped_watch_is_judged_by_the_instruments_the_plan_uses_on_every_card(tmp_path):
    """Review of 0.3.63: run_plan's card judged stop_run: uses by the instruments the plan uses (it reads the laser),
    validate_plan's and the queue's by the keys it sets (none on the laser): the same plan 'stops the run' on one and
    'raises an alarm' on the others, while its dry run stopped. Each plan's own instruments (Forecast.used) on every
    card; and the queue card's title says it is foreseen to stop early, as a plan's does."""
    rt = runtime(tmp_path, [False] * 6)
    rt.lab.config.watches[0]["stop_run"] = "uses"
    said = rt.validate(WARM_READ_LASER)
    assert "Foreseen to stop early: tc.setpoint: at 26 K" in said and "stops the run" in said, said
    assert "raises an alarm" not in said, said
    rt.queue_add(WARM_READ_LASER)
    rt.queue_start(by="human")
    card = rt.approver.requests[-1]
    assert card.title.startswith("Run the queue") and card.title.endswith("; foreseen to stop early (its first "
                                                                          "line)"), card.title
    assert card.items[0].startswith("Foreseen to stop early: tc.setpoint: at 26 K") and \
        card.items[0].endswith("stops the run"), card.items
    from labharness.forecast import Forecast
    from labharness.plans import load_plan
    forecast = Forecast(rt.engine, "the queue").plan(load_plan(WARM))
    assert forecast.users("tc.setpoint") == ["tc"] and isinstance(forecast.settings(every=True), dict)


def test_the_queue_names_the_item_whose_move_meets_the_interlock(lab, make_engine):
    """Tomás (F229): queue_start blamed '#9 go to 12 K sets tc.setpoint to 12 K', while the conflict was #10's field
    sweep. The refusal names the moving item first, then what set the condition."""
    engine, gate, approver = make_engine([])
    state = {}
    assert not engine.interlock_problems(None, state, "#9 go to 12 K", sets=[("tc", "setpoint", 12)])
    from labharness.plans import load_plan
    sweep = load_plan({"plan": "field", "sweep": {"magnet.B": {"values": [0.5, 1]}}, "measure": ["tc.T_sample"]})
    said = engine.interlock_problems(sweep, state, "#10 field")
    assert said and said[0].endswith("(#10 field's sweep sets magnet.B to 500 mT; #9 go to 12 K sets tc.setpoint "
                                     "to 12 K)"), said


# ------------------------------------------------------------------- times from the real ramp rates

def test_the_rehearsal_ramps_a_protected_gate_at_the_devices_rate(tmp_path):
    """Prof. Adeyemi (F063, F133, W017, Y023), Erik (F258): gate_BG8's card and auto mode's dry run said ~37 s, the
    run took 75 s, its device protected to 0.1 V/s. The rehearsal now holds the device's rate, limits and guards, so
    its time is the run's."""
    from labharness import protection
    rt = runtime(tmp_path)
    rt.mount(None, {"id": "bg8", "name": "BG-8", "protection": protection.normalize(
        {"gates": [{"drive": "smu.V", "limit": 5, "leak": "smu.I", "rate": 0.1}]}, rt.lab)})
    twin = rt.lab.make_twin()
    assert twin.instruments["smu"].rate("V") == pytest.approx(0.1)
    assert twin.instruments["smu"].limits("V") == rt.lab.instruments["smu"].limits("V")
    plan = {"plan": "gate_BG8", "setup": {"smu.output": "on"}, "sweep": {"smu.V": {"from": 0, "to": 2.4,
                                                                                    "step": 0.05}},
            "settle": 0.5, "measure": ["smu.I"], "after": {"smu.V": 0}}
    sim = rt.engine.simulate(plan)
    assert sim.ok and sim.duration_s > 2 * 2.4 / 0.1, sim.message    # up and back at 0.1 V/s: 48 s and more
    real = rt.engine.run(plan)
    assert real.ok and abs(real.duration_s - sim.duration_s) < 0.25 * real.duration_s, (sim.duration_s,
                                                                                        real.duration_s)


def test_device_protection_keeps_the_range_the_labs_limit_needs(tmp_path):
    """Mei (F194, Q029): a gate held to ±85.5 V by its 285 nm SiO2, in a lab that allows ±15 V, had its source put on
    the 200 V range. The cap takes the tighter of the two: the 20 V range keeps its resolution."""
    from labharness import protection
    lab = build_virtual_lab(seed=1)
    caps = protection.caps(lab, protection.normalize(
        {"gates": [{"drive": "smu.V", "dielectric": "SiO2", "thickness_nm": 285, "leak": "smu.I"}]}, lab))
    ranges = [v for inst, param, v, _ in caps if param == "V_range"]
    assert ranges and ranges[0] == pytest.approx(20), caps


# ------------------------------------------------------------------- what reaches the sample, on every card

@pytest.mark.parametrize("path", ["shutter", "emission", "plan shutter"])
def test_a_card_that_lets_light_reach_the_sample_carries_its_guard_and_the_field_up(lab, make_gate, make_engine,
                                                                                    path):
    """Sam (F142, Y046, Q132): the shutter-open card, where the light reaches the sample, said only 'laser.emission is
    on, so laser.power 45 mW reaches the sample', without the T_sample guard or that magnet.B was at 1 T. Every card
    that lets light reach the sample carries the guard of what it applies and the interlock its reading feeds."""
    gate, approver = make_gate([True] * 6)
    assert gate.set("magnet", "rate", 0.5).ok and gate.set("magnet", "B", 1.0).ok
    lab.instruments["laser"].backend.state.update(emission=path != "emission", power=45.0, shutter=path == "emission")
    lab.instruments["laser"]._last.update(emission=path != "emission", power=45.0, shutter=path == "emission")
    if path == "plan shutter":
        engine, gate2, approver2 = make_engine([False])
        engine.run({"plan": "open", "setup": {"laser.shutter": "open"}, "time": {"every": 1, "points": 2},
                    "measure": ["laser.P_detected"]})
        card = card_text(approver2)
    else:
        gate.set("laser", "shutter" if path == "shutter" else "emission", True)
        card = card_text(approver)
    assert "laser.power: stops if |tc.T_sample| > 20 K" in card, card
    if path != "emission":   # the emission parks the power at 0 mW first: the light comes with the power's own card
        assert "magnet.B is 1 T, and its interlock needs tc.T_sample < 10" in card and \
            "laser.power can warm it" in card, card


def test_an_output_going_on_says_the_guard_of_the_level_it_applies(lab, make_gate):
    """Sam (Q139): a card that switched the output on said nothing of smu.V's 1 nA leakage guard beside a 100 µA
    compliance."""
    gate, approver = make_gate([True])
    gate.set("smu", "output", True)
    card = card_text(approver)
    assert "smu.V: stops if |smu.I| > 1 nA (the lab's guard, smu.compliance_I 100 µA is above it, so the guard stops " \
           "the run first" in card, card


def test_an_off_card_raw_command_names_the_interlock_its_reading_feeds(lab, make_gate):
    """Sam (F143, Q133): send_raw tc 'MOUT 1,100' with magnet.B at 1 T asked without saying the field was up and its
    interlock reads tc.T_sample."""
    gate, approver = make_gate([True, True, False])
    assert gate.set("magnet", "rate", 0.5).ok and gate.set("magnet", "B", 1.0).ok
    gate.raw("tc", "MOUT 1,100")
    card = card_text(approver)
    assert re.search(r"magnet\.B is 1 T, and its interlock needs tc\.T_sample < 10 \(now 1\.\d+ K\): Kelvin can't "
                     r"tell whether 'MOUT 1,100' changes tc\.T_sample", card), card


def test_a_field_change_card_says_the_lab_holds_it_on_a_stop(lab, make_gate):
    """Sam (F339): the magnet.B 0 → 1 T card listed rate, time and interlock, not that a stop holds the field where it
    is, which plan cards say."""
    gate, approver = make_gate([True, True])
    gate.set("magnet", "rate", 0.5)
    gate.set("magnet", "B", 1.0)
    assert "magnet.B is held where it is on a stop (safe_actions)" in card_text(approver), card_text(approver)


# ------------------------------------------------------------------- ramping fields and their rates

def test_a_field_set_to_zero_is_not_at_zero_until_its_reading_is(lab, make_gate):
    """Sam (F066, W036): 'magnet.B already 0 T' with magnet.B_actual at 2.483 T."""
    gate, approver = make_gate([True, True])
    assert gate.set("magnet", "rate", 0.5).ok and gate.set("magnet", "B", 1.0).ok
    assert gate.set("magnet", "B", 0.0, wait=False).ok
    r = gate.set("magnet", "B", 0.0)
    assert r.message.startswith("magnet.B already set to 0 T, but not there yet (magnet.B_actual ") and \
        "on its way there" in r.message, r.message
    lab.clock.sleep(600)
    assert gate.set("magnet", "B", 0.0).message == "magnet.B already 0 T"


def test_a_faster_rate_for_a_field_on_its_way_to_safe_needs_no_card_and_says_what_it_paces(lab, make_gate):
    """Tomás (Q052, Q041 in part), Sam (F338, F341, Q138, Q145): raising magnet.rate while the field came down after
    Bring to safe asked a card that said nothing of what it paced. Toward safe it goes unasked, saying the field's way
    and time; a rate that starts the field moving away asks, saying so."""
    gate, approver = make_gate([True, True, True])
    assert gate.set("magnet", "rate", 0.1).ok and gate.set("magnet", "B", 1.0).ok
    assert gate.set("magnet", "B", 0.0, wait=False).ok
    asked = len(approver.requests)
    r = gate.set("magnet", "rate", 0.5)
    assert r.ok and len(approver.requests) == asked, r.message
    assert "toward safe: magnet.B is set to 0 T, its safe value, with magnet.B_actual at" in r.message and \
        "at 0.5 T/min it gets there in ~" in r.message, r.message
    lab.clock.sleep(600)
    gate.set("magnet", "B", 0.5, wait=False)
    gate.set("magnet", "rate", 0.2)
    gate.set("magnet", "rate", 0.4)   # it paces the field away from safe: asks, saying so
    card = card_text(approver)
    assert "magnet.B is set to 500 mT with magnet.B_actual at" in card and "at 0.4 T/min it gets there" in card, card


# ------------------------------------------------------------------- excitation: what reaches the sample

CHAIN = {"excitation": {"source": "lockin.amplitude", "form": "rms", "series_resistor": 10e6},
         "readings": {"lockin.X": {"gain": 1}}}


def test_an_excitation_card_says_the_voltage_across_the_sample_against_kt_over_e(tmp_path):
    """Prof. Haines (F139, Y085, Q221), Mei (Q031): 'lockin.amplitude 10 mV → 1 V: 100 nA rms through the sample'
    said nothing of ~1 mV across a ~10 kΩ peak at 1.6 K, where kT/e is 0.14 mV. The card gives kT/e at the sample's
    temperature now, and I·R and I²R at the resistance the chain's reading gives now."""
    rt = runtime(tmp_path, [False, False])
    rt.measurement_chain("setup", CHAIN, by="human")
    words = rt._excitation_words("lockin.amplitude", 1.0)
    assert "100 nA rms through the sample" in words
    assert re.search(r"at tc\.T_sample 1\.[56]\d* K now, kT/e is 13\d(\.\d+)? µV", words), words
    assert "a sample above 1.3" in words and "kΩ has more than that across it" in words, words
    lockin = rt.lab.instruments["lockin"]
    lockin.backend.state.update(amplitude=0.01)
    lockin._last["amplitude"] = 0.01
    lockin._saw("X", 9.7e-6)   # as a run's point at 10 mV last read it, after the lock-in's last change
    words = rt._excitation_words("lockin.amplitude", 1.0)
    assert "across the 9.7 kΩ the chain's reading gives now, I·R is 970 µV" in words and "I²R 97 pW" in words, words


def test_an_excitation_card_never_takes_a_hall_or_current_reading_for_the_voltage_across_the_sample(tmp_path):
    """Review of 0.3.63: the heating words took the chain's first reading for the voltage across the sample, whatever
    its unit or its name, so a Hall lock-in's R_xy or a reading in amperes gave a confident I·R and I²R. Only a reading
    in volts the chain names (chain.derived's rule), not a Hall one, gives the resistance."""
    rt = runtime(tmp_path, [False, False])
    rt.measurement_chain("setup", dict(CHAIN, readings={"lockin.X": {"gain": 1, "name": "R_xy"}}), by="human")
    lockin = rt.lab.instruments["lockin"]
    lockin.backend.state.update(amplitude=0.01)
    lockin._last["amplitude"] = 0.01
    lockin._saw("X", 9.7e-6)
    words = rt._excitation_words("lockin.amplitude", 1.0)
    assert "I²R" not in words and "kΩ has more than that across it" in words, words
    rt.measurement_chain("setup", dict(CHAIN, readings={"smu.I": {"gain": 1, "name": "R_xx"}}), by="human")
    rt.lab.instruments["smu"]._saw("I", 2e-9)
    words = rt._excitation_words("lockin.amplitude", 1.0)
    assert "I²R" not in words, words   # a reading in amperes is no voltage across the sample


def test_the_lab_config_change_says_a_watch_narrowed_to_the_runs_that_use_what_it_acts_on():
    """Review of 0.3.63: narrowing a watch from every run to the runs that use the laser read as an unchanged rule
    ('... then laser.emission → off → ... then laser.emission → off')."""
    from labharness.configversions import lab_changes
    old = "lab: x\ninstruments: {}\nwatch:\n- {read: tc.T_sample, above: 20, for: 10, then: {laser.emission: off}}\n"
    new = old.replace("then: {laser.emission: off}}", "then: {laser.emission: off}, stop_run: uses}")
    said = " ".join(c["text"] for c in lab_changes(old, new))
    assert "watch changed: " in said and said.endswith("stopping only a run that uses laser"), said


def test_a_plan_card_inside_the_envelope_still_says_the_sample_current(tmp_path):
    """Prof. Adeyemi (F216, F328), Mei (Q032): D7_gate_sweep's line 'lockin.amplitude: now 0 V, plan uses 0 … 100 mV,
    inside the project envelope' had no 'that is 10 nA rms through the sample', which safety.md promises."""
    rt = runtime(tmp_path, [False])
    rt.gate.envelope = demo_envelope(rt.lab)
    rt.measurement_chain("setup", CHAIN, by="human")
    rt.run("plan: D7\nsetup: {lockin.amplitude: 0.1, smu.output: on}\nsweep: {smu.V: {values: [0, 0.5]}}\n"
           "measure: [lockin.X]")
    line = next(i for i in rt.approver.requests[-1].items if i.startswith("lockin.amplitude"))
    assert "inside the project envelope" in line and "that is 10 nA rms through the sample" in line, line


def test_a_lock_in_on_an_external_reference_is_not_its_own_excitation(lab, make_engine):
    """Kenji (F281): 'lockin.amplitude ... is 0 V ... noise alone unless another source excites the sample' for a
    lock-in locked to a chopper. One whose reference source reads external is not taken for its own excitation."""
    from labharness.engine import external_reference, own_chain
    from labharness.cards import ParamSpec  # noqa: F401  (the card's parameter type, for the enum below)
    inst = lab.instruments["lockin"]
    assert not external_reference(inst) and own_chain(lab, ["lockin.X"])
    spec = inst.card.params["sensitivity"].__class__(name="reference", kind="measure", type="enum",
                                                     label="Reference source",
                                                     values={"external": 0, "internal": 1}, get_cmd=None)
    spec.get_cmd = inst.card.params["X"].get_cmd
    inst.card.params["reference"] = spec
    inst.read = (lambda orig: lambda p: "external" if p == "reference" else orig(p))(inst.read)
    assert external_reference(inst) and own_chain(lab, ["lockin.X"]) is None


# ------------------------------------------------------------------- what the card and the record say

def test_a_cards_range_keeps_its_after_value_apart(lab, make_engine):
    """Priya (F208): 'vna.power: now -90 dBm, plan uses -90 … 0 dBm' for a sweep of -20 … 0 dBm with after: -90."""
    engine, gate, approver = make_engine([False])
    engine.run({"plan": "high_power", "setup": {"vna.rf": "on"}, "sweep": {"vna.power": {"values": [-20, -10, 0]}},
                "measure": ["vna.S21"], "after": {"vna.power": -90}})
    line = next(i for i in approver.requests[0].items if i.startswith("vna.power"))
    assert "plan uses -20 … 0 dBm, -90 dBm at the end" in line, line


def test_a_plan_card_says_why_an_envelope_instrument_asks(lab, make_engine):
    """Priya (Q099): plan cards didn't say that a drive's range leaves the project envelope."""
    engine, gate, approver = make_engine([False])
    engine.run({"plan": "p", "setup": {"vna.rf": "on"}, "sweep": {"vna.power": {"values": [-20, -5]}},
                "measure": ["vna.S21"]})
    line = next(i for i in approver.requests[0].items if i.startswith("vna.power"))
    assert "outside the project envelope (vna.power" in line, line


def test_the_assessment_names_the_furthest_point_past_a_watch(lab, make_engine):
    """Sam (W042, F150, F070 in part): 'tc.T_sample 20 K at point 4, above the lab watch's 20 K' hid 25 K and 30 K
    at points 5 and 6. The words say how many points went past and the furthest, with the digits that tell a reading
    from the edge."""
    engine, gate, _ = make_engine([])
    said = engine.breaches([{"tc.T_sample": 19.9}, {"tc.T_sample": 20.0007}, {"tc.T_sample": 24.997},
                            {"tc.T_sample": 29.9998}], {}, {})
    # 20.001 K: the figures that tell it from 20 K, by the one rule every value held against an edge is written by
    # (units.beside, 0.3.63's figures)
    assert said == ["the run recorded tc.T_sample 20.001 K at point 2, above the lab watch's 20 K, 3 points past "
                    "it, up to 30 K at point 4"], said


def test_a_compliance_line_never_names_a_level_the_run_doesnt_set(lab, make_gate):
    """Alex (W048, Y063): 'smu.compliance_I set to 1 nA by the run, no higher than the guard's 1 nA' for a script that
    sets 1 µA (its values 1 nA … 100 µA, as it works them out as it runs)."""
    gate, _ = make_gate([])
    inst, spec = lab.resolve("smu.V")
    text = gate._guard_text(inst, spec, now=True, sets={"smu.compliance_I": [1e-9, 1e-4]})
    assert "set to 1 nA by the run" not in text and "smu.compliance_I 100 µA is above it" in text, text
    text = gate._guard_text(inst, spec, now=True, sets={"smu.compliance_I": [1e-9]})
    assert "smu.compliance_I set to 1 nA by the run, no higher than the guard's 1 nA" in text, text


def test_a_set_point_within_its_readings_tracking_of_an_interlock_says_it_may_cross(lab, make_gate):
    """Tomás (F351, Q051 in part): MR_CNP_9p99K set tc.setpoint 9.995 K with the field up, 5 mK under the 10 K
    interlock, and its card gave no warning."""
    gate, approver = make_gate([True, True, False])
    assert gate.set("magnet", "rate", 0.5).ok and gate.set("magnet", "B", 0.5).ok
    gate.set("tc", "heater_range", "low")
    line = next(t for t in gate._held_lines("tc.setpoint", [9.995]) if t.startswith("magnet.B"))
    assert "this takes tc.T_sample to 9.995 K, 5 mK from its edge, within its reading's tracking of its set point " \
           "(50 mK), so it may cross" in line, line


def test_a_lock_in_reading_at_zero_excitation_says_it_is_noise_alone(tmp_path):
    """Wei (F357): 'lockin.X = -4.264 nV' with lockin.amplitude at 0 V, read as a signal."""
    rt = runtime(tmp_path)
    said = rt.get("lockin", "X")
    assert said.startswith("lockin.X = ") and "(lockin.amplitude, what excites the sample for it, is 0 V: unless " \
        "another source does, this is noise alone)" in said, said
    assert "noise alone" not in rt.get("tc", "T_sample")


def test_an_interlock_failing_during_a_run_stops_it_and_its_rehearsal(lab, make_engine):
    """Tomás (F072): a laser warmed the sample past 10 K with the field at 2 T for a whole run that ended 'done'; only
    the monitor reacted after. The run checks the interlock at its points, as the monitor does: it stops there, the
    field to safe, on the run and its rehearsal alike."""
    engine, gate, approver = make_engine([True] * 8)
    for instr, param, value in [("tc", "heater_range", "low"), ("tc", "setpoint", 9.8), ("magnet", "rate", 0.5),
                                ("magnet", "B", 0.5)]:
        assert gate.set(instr, param, value).ok
    plan = {"plan": "photogating", "setup": {"laser.emission": "on", "laser.shutter": "open", "laser.power": 30},
            "time": {"every": 10, "points": 12}, "measure": ["tc.T_sample"]}
    sim, real = engine.simulate(plan), engine.run(plan)
    assert stop_of(sim) == stop_of(real) and stop_of(real)[0] == "interlock", (sim.message, real.message)
    assert real.points < 12 and lab.read("magnet", "B") == 0   # the interlock's drive to safe, hold or not
    assert "Interlock: magnet.B is " in (gate.alarm_open(lab.instruments["magnet"]) or "")   # its alarm, as the
    # monitor's (review of 0.3.63: none went up)
