"""Round 3 of the simulated researchers (Kelvin 0.3.60, 2026-12-23) on safety, fixed as a class: one place for a drive
(gate.Place: set point and reading) in every decision whether it is at safe, and alarms nobody has said Got it to that
keep everything automatic off their instrument (gate.alarm_open), each checked on every path a change can take (a
single change, a raw command and a raw chain, a plan, a queue, auto mode), with the journeys that found them and a
test per finding."""
import re

import pytest

from labharness import EventLog, RunEngine, RunStore, SafetyGate, ScriptedApprover
from simlab import build_virtual_lab

WARM = "plan: warm\nsetup: {tc.heater_range: high}\nsweep: {tc.setpoint: {from: 12, to: 15, step: 3}}\nsettle: 1\n" \
       "measure: [tc.T_sample]\n"
GATE = "plan: recheck_gate\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 3, step: 1.5}}\nsettle: 1\n" \
       "measure: [smu.I]\nafter: {smu.V: 0, smu.output: off}\n"


class Recorder:
    """An approver that answers every card `answer` and keeps it, and what auto mode approved itself."""

    def __init__(self, answer=False):
        self.requests, self.informed, self.answer = [], [], answer

    def approve(self, request):
        self.requests.append(request)
        return self.answer

    def inform(self, request, reasons):
        self.informed.append(request)


def bare(lab, answers=(), tmp_path=None):
    approver = ScriptedApprover(list(answers))
    gate = SafetyGate(lab, approver, EventLog(None, lab.clock))
    return gate, approver


def runtime(tmp_path, approver=None, pin=True):
    pytest.importorskip("mcp")
    from labharness.accounts import OwnerPin
    from labharness.agent.runtime import LabRuntime
    rt = LabRuntime(build_virtual_lab(seed=1), approver or Recorder(True), tmp_path / "data")
    if pin:
        rt.owner = OwnerPin(tmp_path / "home")
        rt.owner.set("2468")
    return rt


# ------------------------------------------------------------------- the drive states of magnet.B

def at_safe(lab, gate):
    """magnet.B at 0 T and there."""


def lagging(lab, gate):
    """Sam's: magnet.B at 2 T, then Bring to safe: set to 0 T, its field still at ~1.95 T."""
    gate.set("magnet", "rate", 0.5)
    gate.set("magnet", "B", 2.0)
    gate.all_to_safe("human")
    assert lab.read("magnet", "B") == 0 and lab.read("magnet", "B_actual") > 1.5


def away(lab, gate):
    gate.set("magnet", "rate", 0.5)
    gate.set("magnet", "B", 1.0)


def unread(lab, gate, monkeypatch=None):
    """Set to 0 T, its reading can't be had now (a sensor fault, a hung bus): not known to be at safe."""
    inst = lab.instruments["magnet"]
    own = inst.read

    def read(param, *a, **k):
        if param == "B_actual":
            raise RuntimeError("magnet.B_actual: no answer")
        return own(param, *a, **k)
    inst.read = read


STATES = {"at safe": at_safe, "set to safe, reading away": lagging, "away": away, "reading unknown": unread}
SAFE_ONLY = {"at safe"}


def warm(path, lab, gate, engine):
    """Warm the sample to 15 K, under "T_sample < 10" for magnet.B, by one path. (it went, what was said)."""
    if path == "set_value":
        r = gate.set("tc", "heater_range", "high")
        if not r.ok:
            return False, r.message
        r = gate.set("tc", "setpoint", 15, wait=False)
        return r.ok, r.message
    if path == "raw":
        r = gate.raw("tc", "CONTrol:HEATer:RANGe high")
        if not r.ok:
            return False, r.message
        r = gate.raw("tc", "CONTrol:SETPoint 15")
        return r.ok, r.message
    if path == "raw chain":
        r = gate.raw("tc", "CONTrol:HEATer:RANGe high;:CONTrol:SETPoint 15")
        return r.ok, r.message
    if path == "plan":
        report = engine.run(WARM)
        return report.status == "done", report.message
    raise AssertionError(path)


@pytest.mark.parametrize("auto", [False, True], ids=["ask", "auto"])
@pytest.mark.parametrize("state", list(STATES))
@pytest.mark.parametrize("path", ["set_value", "raw", "raw chain", "plan"])
def test_one_place_for_the_field_on_every_path(path, state, auto):
    """The class of F004/F012 (Sam, Tomás): every path that warms the sample past an interlock's condition decides
    whether its drive is up by one place, set point and reading. Only a field at 0 T and there lets the warm-up go;
    set to 0 T at 1.95 T, at 1 T, or with its reading unknown, it is refused, in auto mode too: never auto-approved."""
    lab = build_virtual_lab(seed=1)
    gate, approver = bare(lab, [True] * 20)
    STATES[state](lab, gate)
    gate.auto = auto
    asked = len(approver.requests)
    engine = RunEngine(gate, RunStore(None))
    engine.analyze = False
    went, said = warm(path, lab, gate, engine)
    assert went == (state in SAFE_ONLY), (path, state, said)
    if state not in SAFE_ONLY:
        assert "interlock" in said and "magnet.B" in said, said
        assert lab.read("tc", "setpoint") < 10, said   # nothing of it went out
        if state == "set to safe, reading away":
            assert "magnet.B_actual" in said, said      # where the field is, not only where it is set
    if auto:   # nothing automatic warmed the sample with the field up; at safe, nobody needed asking
        cards = approver.requests[asked:]
        assert not any("tc.setpoint" in str(c) and "15 K" in str(c) for c in cards) or state in SAFE_ONLY, cards


def test_sams_journey_bring_to_safe_then_warm_in_auto_mode():
    """F004, F012 (Sam): magnet at 2 T, Bring to safe ('ramping, ~10.0 min'), then in auto mode heater_range low and
    setpoint 15 K: 'auto-approved (auto mode: tc.setpoint stays within 5% of the way from safe to its limit)'. The
    interlock check read magnet.B 0 T while B_actual was 2 T. Now a refusal that names the interlock and the field."""
    lab = build_virtual_lab(seed=1)
    gate, approver = bare(lab, [True, True])
    lagging(lab, gate)
    gate.auto = True
    assert gate.set("tc", "heater_range", "low").ok   # with the set point at 1.6 K: it heats nothing past 10 K
    r = gate.set("tc", "setpoint", 15, wait=False)
    assert not r.ok and r.action == "refused", r.message
    assert "interlock: magnet.B (now 0 T, magnet.B_actual 1.95 T) needs tc.T_sample < 10" in r.message, r.message
    assert "wait until magnet.B_actual is at 0 T" in r.message, r.message
    assert lab.read("tc", "setpoint") == pytest.approx(1.6)


def test_the_plan_foresight_reads_the_field_not_its_set_point(make_engine, lab):
    """F004 (Tomás's watch_test): a plan warmed the sample to 22-24 K while magnet.B_actual was still -1.49 T on its
    way down; the plan's foresight read magnet.B's set point (0 T) and saw nothing up. Refused before it starts."""
    engine, gate, approver = make_engine([True, True])
    lagging(lab, gate)
    report = engine.run(WARM)
    assert report.status == "refused", report.message
    assert "interlock: magnet.B needs tc.T_sample < 10, but it would be at 0 T, magnet.B_actual 1.95 T" in \
        report.message, report.message


def test_lab_status_the_monitor_and_the_portal_agree_with_the_gate(tmp_path):
    """One place, every reader: after Bring to safe with the field still at 1.95 T, lab_status, the portal's Lab
    panel and the stop's account call magnet.B away, as the gate now does (the panel showed it at safe)."""
    rt = runtime(tmp_path)
    lagging(rt.lab, rt.gate)
    where = rt.gate.place(*rt.lab.resolve("magnet.B"))
    assert where.away() and where.lagging() and where.words() == "0 T, magnet.B_actual 1.95 T"
    status = rt.lab_status()
    assert re.search(r"away from safe now: [^;]*magnet\.B 0 T \(B_actual 1\.95 T", status), status
    rows = {r["name"]: r for r in rt.ui_state()["status"]["magnet"]}
    assert rows["B"]["away"] and rows["B_actual"]["away"], rows
    assert any(line.startswith("magnet.B 0 T (B_actual 1.95 T") for line in rt.left_on()), rt.left_on()


def test_the_monitor_takes_a_field_on_its_way_down_for_up(tmp_path):
    """The monitor decides by the same place: the sample warmed past 10 K (at the front panel) while the field set to
    0 T still reads over 1 T raises the interlock's alarm, as the gate refuses a warm-up there."""
    rt = runtime(tmp_path)
    lagging(rt.lab, rt.gate)
    tc = rt.lab.instrument("tc")
    tc.write("heater_range", "high")
    tc.write("setpoint", 30)
    rt.lab.clock.sleep(30)
    assert rt.lab.read("tc", "T_sample") > 10 and rt.lab.read("magnet", "B_actual") > 1
    rt.monitor.tick()
    alarm = next((a for a in rt.monitor.alarms if a.kind == "interlock"), None)
    assert alarm is not None and "magnet.B is at" in alarm.text and "(set to 0 T)" in alarm.text, rt.monitor.alarms


def test_a_reading_that_cant_be_had_is_not_known_at_safe(tmp_path):
    """A field set to 0 T whose reading fails counts as away for the gate (it refuses the warm-up), and the stop's
    account says the reading couldn't be read, never that nothing is left on."""
    rt = runtime(tmp_path)
    unread(rt.lab, rt.gate)
    where = rt.gate.place(*rt.lab.resolve("magnet.B"))
    assert where.away() and not where.known and "can't be read now" in where.words()
    assert "magnet.B 0 T (B_actual can't be read now (magnet.B_actual: no answer))" in rt.left_on(), rt.left_on()


def test_bring_to_safe_says_the_field_is_still_on_its_way_and_a_reset_waits_for_it(lab):
    """Bring to safe a second time said nothing of the field it had set to 0 T (still at 1.95 T); a *RST then went out
    with the field at 1.95 T, its set point at 0 T. Now the second says it is on its way, and the reset waits."""
    gate, approver = bare(lab, [True, True])
    lagging(lab, gate)
    said = [r.message for r in gate.all_to_safe("human")]
    assert any(m.startswith("magnet.B already set to 0 T, its safe value, and on its way there (magnet.B_actual")
               for m in said), said
    r = gate.raw("magnet", "*RST")
    assert r.ok and "magnet.B_actual reached 0 T" in r.message, r.message
    assert abs(lab.read("magnet", "B_actual")) <= 0.001


# ------------------------------------------------------------------- open alarms

def trip(gate):
    """Sam's: push the gate past breakdown, a person's yes; smu.V trips at 12.05 V."""
    assert gate.set("smu", "output", True).ok
    r = gate.set("smu", "V", 13.0)
    assert r.action == "tripped", r.message
    return r


def auto_path(path, rt):
    """A low-risk move on smu (smu.V 3 V, inside its auto range ±5 V) by one path. (auto-approved, what was said)."""
    gate = rt.gate
    informed = len(rt.approver.informed)
    if path == "set_value":
        said = rt.set("smu", "output", "on") + "\n" + rt.set("smu", "V", 3)
    elif path == "raw":
        said = rt.raw("smu", "OUTPut ON") + "\n" + rt.raw("smu", "SOURce:VOLTage 3")
    elif path == "raw chain":
        said = rt.raw("smu", "OUTPut ON;SOURce:VOLTage 3")
    elif path == "plan":
        said = rt.run(GATE)
    elif path == "queue":
        rt.queue_add(GATE)
        said = rt.queue_start()
        if rt._queue_thread is not None:
            rt._queue_thread.join(120)
    else:
        raise AssertionError(path)
    gate.auto = gate.auto   # (nothing)
    return len(rt.approver.informed) > informed, said


@pytest.mark.parametrize("alarm", ["none", "open trip", "acknowledged"])
@pytest.mark.parametrize("path", ["set_value", "raw", "raw chain", "plan", "queue"])
def test_an_open_alarm_keeps_auto_mode_off_its_instrument_on_every_path(tmp_path, path, alarm):
    """The class of F048 (Sam): after a trip at 12.05 V nobody had said Got it to, a plan and a 3 V step on the same
    gate went auto-approved. Whatever the path, an open alarm leaves the change to a person, on a card that names the
    alarm; once someone says Got it, auto mode covers it again (the owner's decision, 2026-12-23)."""
    rt = runtime(tmp_path, Recorder(True))
    if alarm != "none":
        trip(rt.gate)
        found = [a for a in rt.monitor.alarms if a.kind == "trip" and a.key == "smu.V"]
        assert found and not found[0].acknowledged
        if alarm == "acknowledged":
            assert rt.acknowledge_alarm(found[0].id, "Sam")
    rt.set_approval_mode("auto", "human", pin="2468")
    asked = len(rt.approver.requests)
    auto, said = auto_path(path, rt)
    cards = rt.approver.requests[asked:]
    if alarm == "open trip":
        assert not auto and cards, (path, said)
        assert any("smu has an alarm nobody has said Got it to yet: smu.V tripped at 12.05 V" in str(c)
                   for c in cards), [str(c) for c in cards]
    else:
        assert auto and not cards, (path, alarm, said, [str(c) for c in cards])


def test_sams_trip_then_auto_journey(tmp_path):
    """F048 (Sam): ALARM smu.V tripped at 12.05 V; then 'auto-approved ... Run plan recheck_gate' and 'auto-approved
    ... smu.V 0 V → 3 V', Got it said only at 10:30:58. Now both ask, until Got it; then auto mode goes on."""
    rt = runtime(tmp_path, Recorder(False))
    rt.approver.answer = True
    trip(rt.gate)
    rt.approver.answer = False
    rt.set_approval_mode("auto", "human", pin="2468")
    assert rt.run(GATE).startswith("declined"), "the plan went unasked"
    assert "declined" in rt.set("smu", "output", "on")
    card = str(rt.approver.requests[-1])
    assert "Auto mode does not cover this: smu has an alarm nobody has said Got it to yet (said above)" in card, card
    alarm = next(a for a in rt.monitor.alarms if a.kind == "trip")
    rt.acknowledge_alarm(alarm.id, "Sam")
    assert "(auto-approved)" in rt.set("smu", "output", "on")


def test_auto_after_trip_never_keeps_auto_mode_off_until_another_sample(tmp_path):
    """The lab-config option the owner asked for: auto_after_trip: never keeps auto mode off a tripped drive after Got
    it too, until another sample is mounted (the trip points go with the sample)."""
    from labharness.labconfig import load_lab_config
    lab = build_virtual_lab(seed=1)
    assert lab.config.auto_after_trip == "acknowledged"
    lab.config.auto_after_trip = "never"
    gate, approver = bare(lab, [True, True, True, True])
    trip(gate)
    gate.got_it()
    gate.auto = True
    assert gate.set("smu", "output", True).message.endswith("(approved)")
    card = str(approver.requests[-1])
    assert "auto_after_trip: never" in card, card
    gate.forget_trip_points()   # another sample
    assert gate.set("smu", "V", 2).message.endswith("(auto-approved)")
    with pytest.raises(Exception, match="auto_after_trip"):
        load_lab_config({"lab": "x", "instruments": {}, "auto_after_trip": "sometimes"}, lab.registry)


def test_a_queues_approval_and_the_envelope_dont_cover_an_instrument_with_an_open_alarm(lab, make_gate):
    """A queue a person approved before the trip, and the project envelope, are no one's look at a change made while
    its alarm waits: it asks."""
    from labharness.labconfig import Allowed
    gate, approver = make_gate([True, True, False])
    trip(gate)
    with gate.standing({"smu.V": Allowed(0, 3), "smu.output": Allowed(values=frozenset([True, False]))}):
        r = gate.set("smu", "output", True)
    assert r.action == "declined" and "smu has an alarm nobody has said Got it to yet" in str(approver.requests[-1])


# ------------------------------------------------------------------- the PIN

def test_auto_mode_needs_the_owners_pin_and_lab_status_says_so(tmp_path):
    """F134 (Sam): auto mode and unlocking went through with no PIN, and lab_status never said none is set (the
    simulated lab's runtime had no PIN store). The owner decided: auto mode needs a PIN; with none, it can't go on."""
    from labharness.accounts import NoOwnerPin
    rt = runtime(tmp_path, pin=False)
    assert "no lab owner's PIN is set: auto mode can't be turned on" in rt.lab_status()
    with pytest.raises(NoOwnerPin, match="Lab owner's PIN"):
        rt.set_approval_mode("auto", "human")
    assert not rt.gate.auto and "none is set" in rt.approval_mode()["rule"]
    rt2 = runtime(tmp_path / "2")
    with pytest.raises(PermissionError):
        rt2.set_approval_mode("auto", "human")
    assert rt2.set_approval_mode("auto", "human", pin="2468")["mode"] == "auto"
    assert "owner's PIN" not in rt2.lab_status()


# ------------------------------------------------------------------- cards

def test_a_heating_card_names_the_held_fields_interlock_and_its_margin(lab, make_gate):
    """F051 (Tomás): with magnet.B at -874 mT under "T_sample < 10", the card for tc.setpoint 8 → 9.5 K said only
    "tc.setpoint 8 K → 9.5 K; at its own rate", and the laser plan's named only its own 20 K guard."""
    gate, approver = make_gate([True] * 5 + [False, False])
    gate.set("magnet", "rate", 0.5)
    gate.set("magnet", "B", -0.874)
    gate.set("tc", "heater_range", "low")
    assert gate.set("tc", "setpoint", 8, wait=False).ok
    r = gate.set("tc", "setpoint", 9.5, wait=False)
    card = str(approver.requests[-1])
    assert "magnet.B is -874 mT, and its interlock needs tc.T_sample < 10 (now " in card, card
    assert "this takes tc.T_sample to 9.5 K, 500 mK from its edge" in card, card
    engine = RunEngine(gate, RunStore(None))
    plan = ("plan: laser_warm\nsetup: {laser.emission: on, laser.shutter: open}\nsweep: {laser.power: {from: 1, "
            "to: 3, step: 1}}\nmeasure: [tc.T_sample]\n")
    assert engine.run(plan).status == "declined"
    line = next(i for i in approver.requests[-1].items if i.startswith("laser.power:"))
    assert "magnet.B is -874 mT, and its interlock needs tc.T_sample < 10" in line, line
    assert "laser.power can warm it (its guard reads tc.T_sample)" in line, line


def test_a_plan_card_says_the_field_is_held_on_a_stop(lab, make_engine):
    """F137 (Tomás): the magnet.B line on the plan and queue cards showed its range, rate and interlock, not that the
    lab holds it where it is on a stop (safe_actions), which describe_instrument says."""
    engine, gate, approver = make_engine([False])
    assert engine.run("plan: field\nsweep: {magnet.B: {from: 0, to: 0.2, step: 0.1}}\nmeasure: [lockin.X]\n"
                      ).status == "declined"
    line = next(i for i in approver.requests[0].items if i.startswith("magnet.B:"))
    assert "held where it is on a stop (safe_actions)" in line, line


def test_a_raw_command_off_the_card_on_an_instrument_whose_interlock_fails_is_refused(lab, make_gate):
    """F049 (Sam): with T_sample at 18.9 K, 'FIELD:TARGET:PERSISTENT 1.0' was refused (the field's family), but
    'CONF:CURR:TARG 40;RAMP' only asked, its card silent on the failing interlock."""
    gate, approver = make_gate([True, True, False])
    gate.set("tc", "heater_range", "high")
    gate.set("tc", "setpoint", 18.9)
    r = gate.raw("magnet", "CONF:CURR:TARG 40")
    assert r.action == "refused" and "its interlock fails now (needs tc.T_sample < 10 (now 18." in r.message, r.message
    r = gate.raw("magnet", "CONF:CURR:TARG 40;RAMP")
    assert r.action == "refused" and "interlock fails now" in r.message, r.message
    gate.set("tc", "setpoint", 1.6)
    r = gate.raw("magnet", "CONF:CURR:TARG 40")   # the interlock holds: its card says it, and a person decides
    assert r.action == "declined"
    assert "magnet.B's interlock needs tc.T_sample < 10 (now 1.6" in str(approver.requests[-1]), approver.requests[-1]


def test_one_card_says_one_thing_of_what_switching_the_output_on_applies(lab, make_engine):
    """F083, F130 (Sam): smu.V left at 10 V by an on_abort, auto mode on: the card said 'it applies smu.V at 0 V first'
    and, a line later, 'Auto mode does not cover this run: switching smu.output on applies smu.V 10 V'."""
    engine, gate, approver = make_engine([False])
    lab.instrument("smu").write("V", 10)
    gate.auto = True
    assert engine.run(GATE).status in ("declined", "done")
    card = "\n".join(str(r) for r in approver.requests)
    assert "switching smu.output on applies smu.V 10 V" not in card, card


def test_stale_compliance_after_a_raw_reset_is_never_on_a_card(lab, make_gate):
    """F013 (Alex): after a raw *RST raised smu.compliance_I to 100 µA, cards said both 'compliance_I at 100 µA (as it
    is now)' and 'compliance_I at 1 nA ... holds smu.I there' (the gate's own memory of what it last set)."""
    gate, approver = make_gate([False])
    gate.set("smu", "compliance_I", 1e-9)   # toward safe: no card
    r = gate.raw("smu", "*RST")
    assert r.ok and "smu.compliance_I 1 nA → 100 µA" in r.message, r.message
    engine = RunEngine(gate, RunStore(None))
    assert engine.run(GATE).status == "declined"
    card = str(approver.requests[-1])
    assert "holds smu.I there" not in card and "smu.compliance_I at 100 µA (as it is now)" in card, card


def test_a_reset_is_refused_while_only_moves_toward_safe_go(lab, make_gate):
    """F054 (Alex): a script's *RST went out while its run was stopping and raised compliance_I from its safe 1 nA to
    100 µA without asking, though a stopping script's clean-up lets only moves toward safe through."""
    gate, approver = make_gate([])
    gate.set("smu", "compliance_I", 1e-9)
    with gate.toward_safe_only("the script's run is stopping (stop requested)"):
        r = gate.raw("smu", "*RST")
    assert r.action == "refused" and "only moves toward safe go now" in r.message, r.message
    assert lab.read("smu", "compliance_I") == pytest.approx(1e-9)
    assert gate.raw("smu", "*RST").ok   # otherwise as before


def test_a_laser_change_behind_a_closed_shutter_says_it_wont_reach_the_sample(lab, make_gate, make_engine):
    """F133 (Sam): 'laser.power 0 mW → 15 mW; ramp 5 mW/s (~3 s); stops if |tc.T_sample| > 20 K' with the shutter
    closed, while the SMU's output-off case said 'won't reach the sample'."""
    gate, approver = make_gate([True, True])
    assert gate.set("laser", "emission", True).ok
    r = gate.set("laser", "power", 15)
    card = str(approver.requests[-1])
    assert "laser.shutter is closed, so laser.power won't reach the sample" in card, card
    assert "won't reach the sample" in r.message
    engine, gate2, approver2 = make_engine([False])
    plan = "plan: p\nsetup: {laser.emission: on}\nsweep: {laser.power: {from: 1, to: 3, step: 1}}\nmeasure: [laser.P_detected]\n"
    engine.run(plan)
    assert "laser.shutter is closed, and the plan doesn't open it: laser.power won't reach the sample" in \
        str(approver2.requests[-1]), approver2.requests[-1]


def test_the_run_card_shows_the_swept_microwave_range(lab, make_engine):
    """F100 (Erik): the cw_odmr_coarse card listed its drives and sequence edges, not 'mw.frequency 2.80 → 2.94 GHz'
    (a measure-class setting it sweeps)."""
    engine, gate, approver = make_engine([False])
    plan = ("plan: cw_odmr\nsetup: {mw.output: on, mw.power: -20}\nsweep: {mw.frequency: {from: 2.80e9, to: 2.94e9, "
            "step: 0.07e9}}\nmeasure: [counter.rate]\n")
    engine.run(plan)
    card = str(approver.requests[-1])
    assert re.search(r"mw\.frequency: now 2\.87 GHz, plan uses \S+ … 2\.94 GHz", card), card


def test_the_rehearsal_stops_where_the_card_says_the_lab_watch_stops_the_run(lab, make_engine):
    """F073, F118 (Ngozi): the card said 'at 20 K (point 19 of 24 ...), the lab watch on tc.T_sample (above 20 K)
    stops the run', while the dry run in the same reply was 'done: 24 points' with tc.T_sample max 24.99 K."""
    engine, gate, approver = make_engine([])
    plan = ("plan: RT_2to25K\nsetup: {tc.heater_range: medium}\nsweep: {tc.setpoint: {from: 2, to: 25, step: 1}}\n"
            "settle: 60\nmeasure: [tc.T_sample]\n")
    sim = engine.simulate(plan)
    assert sim.status != "done", sim.message
    assert "a watch (tc.T_sample = " in sim.message and "is above 20 K" in sim.message, sim.message
    assert max(r["tc.T_sample"] for r in sim.rows) < 23, [r["tc.T_sample"] for r in sim.rows]


def test_a_runs_own_readings_past_an_interlock_are_never_no_problems_found(lab, make_engine):
    """F087 (Tomás, Sam's request): a laser at 45 mW warmed the sample to 10.4 K with magnet.B held at -874 mT under
    "T_sample < 10", no monitor running, and the run said 'All 121 points recorded; no problems found'. Its assessment
    now checks its own readings against the lab's interlocks (and watches)."""
    engine, gate, approver = make_engine([True] * 4)
    gate.set("magnet", "rate", 0.5)
    gate.set("magnet", "B", -0.874)
    rows = [{"tc.T_sample": 9.2}, {"tc.T_sample": 10.4}, {"tc.T_sample": 10.39}]
    start = {"magnet": {"B": -0.874, "B_actual": -0.874}}
    said = engine.breaches(rows, start, start)
    assert said and said[0].startswith("interlock: magnet.B needs tc.T_sample < 10, but the run recorded "
                                       "tc.T_sample 10.4 K at point 2 while magnet.B was -874 mT"), said
    assert engine.breaches(rows, {"magnet": {"B": 0.0, "B_actual": 0.0}}, {}) == []   # the field at safe: nothing
    lagging_rows = [dict(r, **{"magnet.B": 0.0, "magnet.B_actual": -0.5}) for r in rows]
    assert "magnet.B was 0 T, magnet.B_actual -500 mT" in engine.breaches(lagging_rows, {}, {})[0]
    hot = engine.breaches([{"tc.T_sample": 24.99}], {}, {})
    assert hot == ["the run recorded tc.T_sample 24.99 K at point 1, above the lab watch's 20 K"], hot
    assert engine.breaches([{"tc.T_sample": 24.99}], {}, {}, "stopped by a watch (tc.T_sample = 20.1 K ...)") == []


def test_a_lock_in_sweep_at_zero_excitation_says_so_without_a_chain_on_record(lab, make_engine):
    """F037 (Mei): with no measurement chain recorded, a lock-in sweep with lockin.amplitude at 0 V had only the
    settle warning on its card, and after the run 'No signal: raise the excitation or averaging, or check the
    wiring'. A measured lock-in's own sine output stands for the chain's excitation."""
    engine, gate, approver = make_engine([False])
    plan = "plan: gate_sweep\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 1, step: 0.5}}\nsettle: 1\n" \
           "measure: [lockin.X]\n"
    assert engine.run(plan).status == "declined"
    card = str(approver.requests[-1])
    assert "lockin.amplitude, lockin's own sine output, is 0 V and the plan doesn't set it, so what the run reads " \
           "through lockin is noise alone" in card, card
    from labharness.analysis import dark
    from labharness.engine import own_chain
    said = dark(gate, [{"key": "smu.V"}], {"smu.output": "on"}, {"lockin": {"amplitude": 0.0}},
                own_chain(lab, ["lockin.X"]))   # the run's assessment: "No signal: the excitation ... was 0 V"
    assert "the excitation lockin.amplitude was 0 V" in said, said


def test_after_bring_to_safe_the_next_cards_say_the_heater_is_off(lab, make_gate):
    """F138 (Tomás): Bring to safe also switched the heater off (tc.heater_range low → off), so the next queue needed a
    heater step. Going to safe stays as it is (the owner's call); the next cards say the heater is off and the set
    point won't reach the sample, a single change's and a plan's alike."""
    gate, approver = make_gate([True, False, False])
    gate.set("tc", "heater_range", "low")
    gate.all_to_safe("human")
    assert lab.read("tc", "heater_range") == "off"
    gate.set("tc", "setpoint", 5)
    card = str(approver.requests[-1])
    assert "tc.heater_range is off, so nothing brings T_sample" in card, card
    engine = RunEngine(gate, RunStore(None))
    engine.run("plan: next\nsweep: {tc.setpoint: {from: 4, to: 6, step: 1}}\nmeasure: [tc.T_sample]\n")
    card = str(approver.requests[-1])
    assert "tc.heater_range is off, and the plan doesn't switch it on: tc.setpoint won't reach the sample" in card, card


def test_describe_instrument_quotes_the_auto_range_a_mounted_device_leaves(lab, make_gate):
    """F079 (Adeyemi): describe_instrument quoted 'auto: -5 … 5 V' with FA-hBN-07 mounted (gate limit ±6 V), where
    approval_mode said '-1.5 V … 1.5 V while the mounted device's limits hold'."""
    gate, approver = make_gate([])
    lab.instruments["smu"].device_limits["V"] = (-6.0, 6.0)
    text = gate.describe("smu")
    assert "auto: -5 … 5 V (-1.5 V … 1.5 V while the mounted device's limits hold" in text, text
