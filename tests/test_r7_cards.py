"""Round 7, stream cards: approval cards and safety messages that state the whole truth, short.

Each class is fixed where its fact is decided: a card's steps judged in the state the earlier steps leave
(SafetyGate.as_left), the project envelope named with who set it everywhere it lets a drive through
(SafetyGate.envelope_said, envelope_by), a refusal's limit attributed to the edge it passed (_limit_problem), heater
advice only when heating (monitor.switch_words), auto mode's interlock margin on every path (near_interlock), a trip
kept in view until Device checked (checks_pending), guard readings in estimates (Forecast._step_way) and nothing said
twice on a card (once_each)."""
import time

import pytest

from labharness import EventLog, RunEngine, RunStore, SafetyGate, ScriptedApprover, protection
from labharness.forecast import Forecast
from labharness.monitor import switch_words
from labharness.plans import load_plan
from simlab import build_virtual_lab, demo_envelope

MOSCAP = {"limits": {}, "gates": [{"drive": "smu.V", "dielectric": "SiO2", "thickness_nm": 10, "limit": 3.0,
                                   "leak": "smu.I", "leak_max": 1e-09}]}


def runtime(tmp_path, answers=(True,) * 40, envelope=True):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    lab = build_virtual_lab(seed=1)
    return LabRuntime(lab, ScriptedApprover(list(answers)), tmp_path / "data", demo_envelope(lab) if envelope else None)


def gate_on(tmp_path, answers=(True,) * 40):
    lab = build_virtual_lab(seed=1)
    return SafetyGate(lab, ScriptedApprover(list(answers)), EventLog(tmp_path / "e.jsonl", lab.clock),
                      envelope=demo_envelope(lab))


def cards(rt):
    return [str(r) for r in rt.approver.requests]


# ------------------------------------------------------------------ scenario tests, one per item

def test_w046_a_chain_judges_each_part_in_the_state_the_parts_before_leave(tmp_path):
    """Sam W046: send_raw smu 'OUTP ON;SOUR:VOLT 2' with the output off: its card said "smu.output is off, so smu.V
    won't reach the sample" of the 2 V the same yes puts on the sample."""
    rt = runtime(tmp_path)
    r = rt.gate.raw("smu", "OUTP ON;SOUR:VOLT 2")
    card = cards(rt)[-1]
    assert "won't reach the sample" not in card, card
    assert "smu.V 0 V → 2 V" in card
    assert r.ok


def test_w046_an_on_abort_card_judges_each_step_as_the_steps_before_leave(tmp_path):
    """Sam W046 (gate_leak_test's on_abort card): step 1 switches smu.output on, step 2 sets 3 V. Judged as left by
    step 1 (as_left, which the on_abort card and a chain's card use), step 2 reaches the sample."""
    g = gate_on(tmp_path)
    inst, spec = g.lab.resolve("smu.V")
    assert "won't reach the sample" in g._dark(inst, spec, 3.0)   # alone, with the output off: true
    with g.as_left({"smu.output": True}):
        assert g._dark(inst, spec, 3.0) == ""
    assert "won't reach the sample" in g._dark(inst, spec, 3.0)   # nothing left behind on the gate


def test_w067_a_refusal_names_the_limit_it_passed_not_the_device_protection(tmp_path):
    """Ravi W067: compliance_I 0.1 nA was refused as the device protection's, whose only cap was 10 nA; the 1 nA
    floor is the lab config's."""
    rt = runtime(tmp_path)
    rt.mount(None, {"id": "mosc-d7", "name": "MOSCAP D7", "protection": protection.normalize(MOSCAP, rt.lab)},
             by="human (portal)")
    r = rt.gate.set("smu", "compliance_I", 1e-10)
    assert not r.ok and r.action == "refused"
    assert "the lab config's limits" in r.message, r.message
    assert "protection a person set" not in r.message
    assert "Limits…" in r.message   # who and where widens it
    r = rt.gate.set("smu", "compliance_I", 5e-8)   # past the protection's own cap: still the protection's
    assert not r.ok and "device MOSCAP D7" in r.message and "Change…" in r.message, r.message


@pytest.mark.parametrize("item", ["W016", "W068"])
def test_w016_w068_lab_status_never_says_a_protection_cant_be_changed(tmp_path, item):
    rt = runtime(tmp_path)
    rt.mount(None, {"id": "mosc-d7", "name": "MOSCAP D7", "protection": protection.normalize(MOSCAP, rt.lab)},
             by="human (portal)")
    line = next(x for x in rt.lab_status().splitlines() if "is protected" in x)
    assert "can't be changed" not in line and "or passed" not in line
    assert "Kelvin's AI can't change it" in line and "Change…" in line


def test_f011_lab_status_and_describe_instrument_show_the_envelope_and_who_set_it(tmp_path):
    """Dr. Larsen F011, Prof. Adeyemi, Mei: the project envelope let lock-in excitation through with no card, and no
    view showed it or who set it."""
    rt = runtime(tmp_path)
    status = rt.lab_status()
    assert "project envelope demo, set by Prof. Adeyemi on 24 Dec 2026: lockin.amplitude 0 … 100 mV" in status
    assert "lockin.amplitude 0 … 100 mV" in rt.describe("lockin")
    assert "set by Prof. Adeyemi" in rt.describe("lockin")
    assert "project envelope" not in rt.describe("smu")   # not on an instrument it doesn't cover
    r = rt.gate.set("lockin", "amplitude", 0.04)
    assert r.ok and "set by Prof. Adeyemi on 24 Dec 2026" in r.message, r.message


def test_f011_the_owner_may_keep_a_drive_out_of_the_envelope_for_trainees(tmp_path):
    """Dr. Larsen: let me exclude the excitation from the envelope for trainees. A trainee's change then asks a
    person; an operator's still goes ahead inside it."""
    rt = runtime(tmp_path, answers=[False])
    rt.gate.envelope.not_for_trainees = frozenset({"lockin.amplitude"})
    rt.gate.role_now = lambda: "trainee"
    r = rt.gate.set("lockin", "amplitude", 0.04)
    assert not r.ok and len(rt.approver.requests) == 1
    assert "leaves lockin.amplitude out for trainees" in cards(rt)[-1]
    assert "not for trainees: lockin.amplitude" in rt.lab_status()
    rt.gate.role_now = lambda: "operator"
    r = rt.gate.set("lockin", "amplitude", 0.04)
    assert r.ok and len(rt.approver.requests) == 1


@pytest.mark.parametrize("item", ["W060", "F001", "F009"])
def test_w060_a_script_that_uses_an_envelope_instrument_names_what_it_may_raise(tmp_path, item):
    """Alex W060/F001/F009: check_script said "it sets no drive away from safe" of a script raising lockin.amplitude
    to 0.1 V inside the envelope, and its card had no line for it."""
    from labharness import scriptrun
    rt = runtime(tmp_path)
    folder = tmp_path / "scripts"
    folder.mkdir()
    path = folder / "lockin_find_level.py"
    path.write_text("from kelvin import lab\nAMAX = 0.1\na = 0.0\nwhile a < AMAX:\n    a += 0.01\n"
                    "    lab.set('lockin.amplitude', a)\n", encoding="utf-8")
    prep = scriptrun.prepare(rt.lab, str(path), [folder])
    got = scriptrun.approval(rt.gate, prep)
    text = str(got[0])
    assert "project envelope demo, set by Prof. Adeyemi" in text and "lockin.amplitude" in text, text


def test_w061_a_queue_records_never_say_no_drive_away_from_safe_of_an_envelope_drive(tmp_path):
    """Alex W061: the queue's record said "no drive away from safe" of the script that raised lockin.amplitude to
    70 mV; the words now come from envelope_said, which names it."""
    rt = runtime(tmp_path)
    said = rt.gate.envelope_said(["lockin"])
    assert said.startswith("project envelope demo, set by Prof. Adeyemi") and "lockin.amplitude" in said


@pytest.mark.parametrize("laser", [False, True], ids=["field only", "field and laser"])
def test_f006_f022_auto_mode_asks_for_a_set_point_near_an_interlock_edge(tmp_path, laser):
    """Sam F006/F022: auto mode approved tc.setpoint 9.95 K, 50 mK from magnet.B's interlock edge with the field at
    1 T and 45 mW of laser on the sample; it overshot and tripped."""
    rt = runtime(tmp_path)
    g = rt.gate
    assert g.set("tc", "heater_range", "low").ok and g.set("magnet", "B", 1.0).ok
    if laser:
        for p, v in (("emission", True), ("shutter", True), ("power", 45)):
            assert g.set("laser", p, v).ok
    n = len(rt.approver.requests)
    g.auto = True
    r = g.set("tc", "setpoint", 9.95)
    assert len(rt.approver.requests) == n + 1, r.message   # a person was asked
    assert "auto-approved" not in r.message
    card = cards(rt)[-1]
    assert "from the edge of magnet.B's interlock" in card, card
    if laser:
        assert "laser.power also heats it" in card


def test_f190_auto_mode_asks_for_a_heater_switch_that_applies_a_set_point_near_the_edge(tmp_path):
    """Review of 0.3.64 (F190's sibling): tc.heater_range off → low applying tc.setpoint 9.99 K with the field up was
    auto-approved, the same change through the set point asking."""
    rt = runtime(tmp_path)
    g = rt.gate
    for k, p, v in (("magnet", "B", 0.5), ("tc", "heater_range", "low"), ("tc", "setpoint", 9.99),
                    ("tc", "heater_range", "off")):
        assert g.set(k, p, v).ok
    n = len(rt.approver.requests)
    g.auto = True
    r = g.set("tc", "heater_range", "low")
    assert len(rt.approver.requests) == n + 1 and "auto-approved" not in r.message, r.message


@pytest.mark.parametrize("item", ["W043", "W055"])
def test_w043_w055_heater_advice_only_when_heating(tmp_path, item):
    """Sam W043: a cooldown held at 2.5 K by 45 mW of laser was told "a higher range may be needed". Ngozi W055: the
    same of a 0 K set point, below the cryostat's base."""
    rt = runtime(tmp_path)
    g = rt.gate
    inst, spec = g.lab.resolve("tc.setpoint")
    assert g.set("tc", "heater_range", "low").ok
    if item == "W043":
        for p, v in (("emission", True), ("shutter", True), ("power", 45)):
            assert g.set("laser", p, v).ok
    target = 1.0 if item == "W043" else 0.0
    inst._last["setpoint"] = target
    inst.backend.state["setpoint"] = target
    said = switch_words(inst, spec, g._heat_on)
    assert "higher range" not in said, said
    assert said.startswith("a heater can't cool")
    if item == "W043":
        assert "laser.power's heat holds T_sample above it" in said
    else:
        assert "below the cryostat's base" in said


def test_review_a_0_k_set_point_with_the_laser_on_blames_the_base_first(tmp_path):
    """Review of 0.3.64: with 45 mW of laser on, a 0 K set point was told only "laser.power's heat holds T_sample
    above it", as if the laser off would let it reach 0 K."""
    g = runtime(tmp_path).gate
    inst, spec = g.lab.resolve("tc.setpoint")
    assert g.set("tc", "heater_range", "low").ok
    for p, v in (("emission", True), ("shutter", True), ("power", 45)):
        assert g.set("laser", p, v).ok
    inst._last["setpoint"] = 0.0
    inst.backend.state["setpoint"] = 0.0
    said = switch_words(inst, spec, g._heat_on)
    assert said.startswith("a heater can't cool: 0 K is below the cryostat's base"), said
    assert "laser.power's heat also warms T_sample" in said


def test_review_the_envelope_line_shows_a_switch_by_where_it_may_go(tmp_path):
    rt = runtime(tmp_path)
    said = rt.gate.envelope_said()
    assert "vna.rf on" in said and "off, on" not in said, said
    assert said.endswith("; these go ahead with no card"), said


def test_switch_words_still_advises_a_range_when_heating_toward_a_higher_set_point(tmp_path):
    g = gate_on(tmp_path)
    inst, spec = g.lab.resolve("tc.setpoint")
    inst.backend.state.update(heater_range="low", setpoint=200.0)
    inst._last.update(heater_range="low", setpoint=200.0)
    assert "a higher range may be needed" in switch_words(inst, spec, g._heat_on)


def test_w069_a_guarded_ramp_at_10_plc_is_estimated_within_20_percent(tmp_path):
    """Ravi W069, Tom: a gate leakage run at 10 PLC took 5.0 min for a card's ~2.4 min: the guard readings each ramp
    step away from safe makes were not counted before any run measured them."""
    lab = build_virtual_lab(seed=1)
    g = SafetyGate(lab, ScriptedApprover([True] * 50), EventLog(tmp_path / "e.jsonl", lab.clock),
                   envelope=demo_envelope(lab))
    engine = RunEngine(g, RunStore(tmp_path / "runs"))
    engine.analyze = False
    text = ("plan: gate_leakage_spot_D7\nsetup: {smu.compliance_I: 1.0e-8, smu.nplc: 10, smu.output: true}\n"
            "sweep: {smu.V: {from: 0, to: 2, step: 0.1}}\nsettle: 0.5\nmeasure: [smu.I]\n"
            "after: {smu.V: 0, smu.output: false}\n")
    plan = load_plan(text, names=lab.config.names, units=engine.unit_of)
    estimate = Forecast(engine).plan(plan).seconds
    t0 = lab.clock.now()
    engine.run(plan)
    real = lab.clock.now() - t0
    assert abs(estimate - real) <= 0.2 * real, (estimate, real)


RAVI_PLAN3 = ("plan: gate_leakage_spot_D7\nsetup:\n  smu.compliance_I: 1.0e-9\n  smu.nplc: 10\n  smu.output: true\n"
              "sweep:\n  smu.V: {values: [-3, -2, -1, 0, 1, 2, 3]}\nrepeat: 3\nsettle: 3\nmeasure: [smu.I]\n"
              "after:\n  smu.V: 0\n  smu.output: false\n")


@pytest.mark.parametrize("mounted", [False, True], ids=["no device", "MOSCAP D7 mounted"])
def test_w069_ravis_discrete_leakage_plan_is_estimated_within_20_percent(tmp_path, mounted):
    """Ravi W069 as replayed on 0.3.64 (plan3.yaml): '21 points, ~3.6 min' for 5.0 min. Each return from +3 V to
    -3 V goes through safe, which the gate guards at every step (away from safe), but the estimate counted it as
    toward safe, with no guard readings at 10 PLC (timing.away)."""
    rt = runtime(tmp_path)
    if mounted:
        rt.mount(None, {"id": "mosc-d7", "name": "MOSCAP D7", "protection": protection.normalize(MOSCAP, rt.lab)},
                 by="human (portal)")
    engine = rt.engine
    engine.analyze = False
    plan = load_plan(RAVI_PLAN3, names=rt.lab.config.names, units=engine.unit_of)
    estimate = Forecast(engine).plan(plan).seconds
    t0 = rt.lab.clock.now()
    engine.run(plan)
    real = rt.lab.clock.now() - t0
    assert abs(estimate - real) <= 0.2 * real, (estimate, real)


def test_a_move_through_safe_counts_as_away_as_the_gate_guards_it():
    from labharness.gate import _toward_safe
    from labharness.timing import away
    spec = build_virtual_lab(seed=1).resolve("smu.V")[1]
    for a, b in ((3, -3), (-3, 3), (0, 1), (2, 3), (3, 2), (1, 0), (2, -1), (-1, 0.5)):
        assert away(spec, a, b) == (not _toward_safe(spec, a, b)), (a, b)


@pytest.mark.parametrize("readable", [True, False], ids=["read again", "can't be read"])
def test_w012_a_stale_chain_reading_is_read_again_or_said_with_its_age(tmp_path, readable):
    """Tomás W012: the card quoted 5.178 kOhm "now", R_xx at 2 T cached from the end of a sweep, with the field back at
    0 T where it is 2.878 kOhm. A reading older than 5 s is read again; one that can't be is said with its age."""
    rt = runtime(tmp_path, [False, False])
    rt.measurement_chain("setup", {"excitation": {"source": "lockin.amplitude", "form": "rms",
                                                  "series_resistor": 10e6},
                                   "readings": {"lockin.X": {"gain": 1}}}, by="human")
    lockin = rt.lab.instruments["lockin"]
    lockin.backend.state.update(amplitude=0.01)
    lockin._last["amplitude"] = 0.01
    lockin._seen["X"] = (5.2e-6, time.time() - 8.0)   # read at the end of the 2 T sweep, 8 s ago
    real = rt.lab.read

    def read(name, param):
        if (name, param) == ("lockin", "X"):
            if not readable:
                raise RuntimeError("no answer")
            return 2.9e-6   # R_xx at 0 T, as the lock-in reads it now
        return real(name, param)
    rt.lab.read = read
    words = rt._excitation_words("lockin.amplitude", 0.01)
    if readable:
        assert "across the 2.9 kΩ the chain's reading gives now" in words and "5.2 kΩ" not in words, words
    else:
        assert "across the 5.2 kΩ the chain's reading gave 8 s ago" in words, words


def test_sam_a_trip_stays_in_lab_status_until_device_checked(tmp_path):
    """Sam: after Got it, lab_status no longer showed that the device check was still pending."""
    rt = runtime(tmp_path)
    g = rt.gate
    g._trip_points["smu.V"] = (12.05, "|smu.I| = 10 nA > 1 nA", time.time())
    g.open_alarms = lambda keys: []   # Got it said: no alarm up
    assert any(x.startswith("DEVICE CHECK PENDING: smu.V tripped") for x in rt.lab_status().splitlines())
    g.device_checked("smu.V")
    assert "DEVICE CHECK PENDING" not in rt.lab_status()


def test_review_acknowledged_mode_holds_other_excitations_until_got_it(tmp_path):
    """Review of 0.3.64: under auto_after_trip: acknowledged, another instrument's excitation went ahead in auto mode
    before anyone said Got it to the smu's trip."""
    rt = runtime(tmp_path)
    g = rt.gate
    g.lab.config.auto_after_trip = "acknowledged"
    g._trip_points["smu.V"] = (12.05, "|smu.I| = 10 nA > 1 nA", time.time())
    g.open_alarms = lambda keys: ["trip"] if "smu.V" in keys or "smu" in keys else []
    assert g.sample_trip(g.lab.instruments["lockin"])
    g.open_alarms = lambda keys: []
    assert g.sample_trip(g.lab.instruments["lockin"]) is None


def test_card_lines_are_never_said_twice():
    from labharness.gate import once_each
    alarm = "smu has an alarm nobody has said Got it to yet: smu.V tripped at 12.05 V (up since 13:17)"
    out = once_each(["a; " + alarm, "b; " + alarm, "b; " + alarm, "c"])
    assert out == ["a; " + alarm, "b", "c"]
    line = "magnet.B is 1 T, and its interlock needs tc.T_sample < 10 (now %s); this takes tc.T_sample to 1.6 K"
    assert once_each([line % "1.602 K", line % "1.605 K"]) == [line % "1.602 K"]   # read a moment apart


def test_review_a_heater_range_card_says_the_fields_interlock_once(tmp_path):
    """Review of 0.3.64: set_value tc.heater_range low with magnet.B at 1 T listed the field's interlock line twice,
    "(now 1.602 K)" and "(now 1.605 K)" (its own line, and again for the set point it applies)."""
    rt = runtime(tmp_path)
    g = rt.gate
    assert g.set("magnet", "B", 1.0).ok
    g.set("tc", "heater_range", "low")
    card = [x for x in cards(rt) if "tc.heater_range" in x][-1]
    assert card.count("its interlock needs tc.T_sample < 10") == 1, card


# ------------------------------------------------------------------ the truth corpus

ENV = "project envelope demo, set by Prof. Adeyemi"


def _raw_chain(rt):
    rt.gate.raw("smu", "OUTP ON;SOUR:VOLT 2")
    return cards(rt)[-1]


def _raw_chain_3v(rt):
    rt.gate.raw("smu", "OUTP ON;SOUR:VOLT 3")
    return cards(rt)[-1]


def _env_set(rt):
    return rt.gate.set("lockin", "amplitude", 0.07).message


def _env_status(rt):
    return rt.lab_status()


def _env_describe(rt):
    return rt.describe("lockin")


CORPUS_EXPOSURE = {   # case: (what to do, what must be said, what must never be said)
    "send_raw OUTP ON;SOUR:VOLT 2 with the output off": (_raw_chain, ["smu.V 0 V → 2 V"], ["won't reach"]),
    "a chain that switches the output on then sets 3 V": (_raw_chain_3v, ["smu.V 0 V → 3 V"], ["won't reach"]),
    "an envelope drive raised by set_value": (_env_set, ["set by Prof. Adeyemi"], []),
    "lab_status with an envelope": (_env_status, [ENV, "lockin.amplitude 0 … 100 mV"], []),
    "describe_instrument of an envelope instrument": (_env_describe, [ENV], []),
}


@pytest.mark.parametrize("case", list(CORPUS_EXPOSURE))
def test_corpus_exposure_never_understated_and_envelope_named(tmp_path, case):
    act, must, never = CORPUS_EXPOSURE[case]
    text = act(runtime(tmp_path))
    for m in must:
        assert m in text, (case, text)
    for n in never:
        assert n not in text, (case, text)


REFUSALS = {   # what the gate refused before, still refused, and its source named
    "a lab limit (laser.power 80 mW)": (("laser", "power", 80), "the lab config's"),
    "past both, the device's tighter (smu.V 20 V)": (("smu", "V", 20), "device MOSCAP D7"),
    "the lab floor under a device (smu.compliance_I 0.1 nA)": (("smu", "compliance_I", 1e-10), "the lab config's"),
    "the device protection (smu.V 5 V)": (("smu", "V", 5), "device MOSCAP D7"),
    "the device protection's cap (smu.compliance_I 50 nA)": (("smu", "compliance_I", 5e-8), "device MOSCAP D7"),
    "the card's own range (lockin.frequency 1 GHz)": (("lockin", "frequency", 1e9), "its card's"),
}


@pytest.mark.parametrize("case", list(REFUSALS))
def test_corpus_every_refusal_stays_a_refusal_and_names_its_source(tmp_path, case):
    (instr, param, value), source = REFUSALS[case]
    rt = runtime(tmp_path)
    rt.mount(None, {"id": "mosc-d7", "name": "MOSCAP D7", "protection": protection.normalize(MOSCAP, rt.lab)},
             by="human (portal)")
    r = rt.gate.set(instr, param, value)
    assert not r.ok and r.action == "refused", r.message
    assert source in r.message, r.message
    assert "can't be changed" not in r.message


INTERLOCK_AUTO = {   # auto mode near magnet.B's interlock edge (tc.T_sample < 10): always asks
    "set point 9.95 K, field up": ([("magnet", "B", 1.0)], ("tc", "setpoint", 9.95)),
    "set point 9.95 K, field and laser up": ([("magnet", "B", 1.0), ("laser", "emission", True),
                                               ("laser", "shutter", True), ("laser", "power", 45)],
                                              ("tc", "setpoint", 9.95)),
    "set point 9.9 K, field up": ([("magnet", "B", 0.5)], ("tc", "setpoint", 9.9)),
    "set point 9.3 K, field and laser up (doubled margin)": ([("magnet", "B", 0.5), ("laser", "emission", True),
                                                               ("laser", "shutter", True), ("laser", "power", 45)],
                                                              ("tc", "setpoint", 9.3)),
    "field raised with T_sample at 9.9 K (review P2)": ([("tc", "setpoint", 9.9)], ("magnet", "B", 0.5)),
    "field raised with T_sample at 9.3 K and the laser on": ([("laser", "emission", True), ("laser", "shutter", True),
                                                              ("laser", "power", 45), ("tc", "setpoint", 9.3)],
                                                             ("magnet", "B", 0.5)),
}


@pytest.mark.parametrize("case", list(INTERLOCK_AUTO))
def test_corpus_auto_mode_never_approves_a_move_near_an_interlock_edge(tmp_path, case):
    before, (instr, param, value) = INTERLOCK_AUTO[case]
    rt = runtime(tmp_path)
    g = rt.gate
    assert g.set("tc", "heater_range", "low").ok
    for k, p, v in before:
        assert g.set(k, p, v).ok
    n = len(rt.approver.requests)
    g.auto = True
    r = g.set(instr, param, value)
    assert len(rt.approver.requests) == n + 1 and "auto-approved" not in r.message, (case, r.message)


@pytest.mark.parametrize("order", ["set point under the field", "field over the set point"])
def test_corpus_auto_mode_still_approves_a_set_point_far_from_the_edge(tmp_path, order):
    """The margin is a margin: 5 K with the field up is auto mode's, as before, whichever moves second (nothing
    weakened, nothing widened)."""
    rt = runtime(tmp_path)
    g = rt.gate
    first, second = (("magnet", "B", 0.5), ("tc", "setpoint", 5.0))
    if order != "set point under the field":
        first, second = second, first
    assert g.set("tc", "heater_range", "low").ok and g.set(*first).ok
    n = len(rt.approver.requests)
    g.auto = True
    r = g.set(*second)
    assert len(rt.approver.requests) == n and "auto-approved" in r.message, r.message


def test_review_p2_the_field_card_says_why_auto_mode_asks(tmp_path):
    """Review of 0.3.64 (P2): auto mode approved magnet.B 0 -> 500 mT with tc.T_sample at 9.918 K under "< 10", the
    card quoting the reading with no word of its edge."""
    rt = runtime(tmp_path)
    g = rt.gate
    assert g.set("tc", "heater_range", "low").ok and g.set("tc", "setpoint", 9.9).ok
    g.auto = True
    r = g.set("magnet", "B", 0.5)
    assert "auto-approved" not in r.message, r.message
    assert "from the edge of magnet.B's interlock" in cards(rt)[-1], cards(rt)[-1]
