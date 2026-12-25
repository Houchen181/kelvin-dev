"""Round 6, Safety II: cards, estimates, rehearsals and auto mode that say what really happens.

Each class is fixed where its fact is decided, and proved here over its paths: one timing model for every estimate
(forecast.point_reads), settling before "reached" (gate.settled), interlocks and guards judged against the plan's own
state, no auto-approval of what excites the sample after a trip on any path (gate.alarm_open), and trip records that
say what they stopped (monitor._stopped_words)."""
import re

import pytest

from labharness import EventLog, RunEngine, RunStore, SafetyGate, ScriptedApprover
from labharness.forecast import Forecast
from labharness.plans import load_plan
from simlab import build_virtual_lab, demo_envelope

NV = ("laser.emission: on, laser.shutter: open, laser.power: 5, mw.frequency: 2.867816e9, mw.power: 0, "
      "mw.output: on, pg.running: on")
NV_AFTER = "after: {pg.running: off, mw.output: off, laser.shutter: closed, laser.emission: off}\n"

# plan shapes: time series, traces with integration, nested sweeps with a swept setting, ramps, repeats
SHAPES = {
    "counter T1 (one acquisition, three readings)":
        "plan: t1\nsetup: {%s, pg.protocol: t1, counter.integration: 2}\nsweep: {pg.tau: {from: 1e-6, to: 5e-3, "
        "points: 10, log: true}}\nmeasure: [counter.signal, counter.reference, counter.contrast]\n%s" % (NV, NV_AFTER),
    "VNA with its ifbw swept inside its power":
        "plan: ifbw\nsetup: {vna.f_center: 4 GHz, vna.f_span: 5 MHz, vna.points: 801, vna.rf: on}\n"
        "sweep:\n  vna.power: {from: -60, to: -40, step: 10}\n  vna.ifbw: {values: [100, 1000, 10000]}\n"
        "measure: [vna.S21, vna.S21_phase]\nafter: {vna.rf: off, vna.power: -90}\n",
    "VNA with its ifbw swept the other way":
        "plan: ifbw_rev\nsetup: {vna.points: 801, vna.rf: on}\n"
        "sweep:\n  vna.power: {from: -60, to: -40, step: 10}\n  vna.ifbw: {values: [10000, 1000, 100]}\n"
        "measure: [vna.S21]\nafter: {vna.rf: off}\n",
    "time series, readings inside its period":
        "plan: tseries\nsetup: {counter.integration: 0.5}\ntime: {every: 1, points: 6}\nmeasure: [counter.rate]\n",
    "time series, readings longer than its period":
        "plan: tslow\nsetup: {counter.integration: 2}\ntime: {every: 1, points: 6}\nmeasure: [counter.rate]\n",
    "nested gate and frequency sweep":
        "plan: nested\nsetup: {smu.output: on, lockin.amplitude: 0.1}\nsweep:\n  smu.V: {from: 0, to: 2, step: 1}\n"
        "  lockin.frequency: {values: [10, 100, 1000]}\nsettle: 0.5\nmeasure: [lockin.X, smu.I]\n"
        "after: {smu.V: 0, smu.output: off, lockin.amplitude: 0}\n",
    "integration stepped by an outer loop":
        "plan: integ\nsetup: {%s, pg.protocol: t1}\nsweep:\n  counter.integration: {values: [0.5, 2]}\n"
        "  pg.tau: {values: [1e-6, 1e-5, 1e-4]}\nmeasure: [counter.signal, counter.reference]\n%s" % (NV, NV_AFTER),
    "repeats":
        "plan: rep\nsetup: {counter.integration: 0.25}\nrepeat: 3\nsweep: {mw.frequency: {from: 2.8e9, to: 2.9e9, "
        "points: 5}}\nmeasure: [counter.rate]\n",
    "a field ramp":
        "plan: rampB\nsetup: {magnet.rate: 0.5}\nsweep: {magnet.B: {ramp: [{to: 0.5}], every: 2}}\n"
        "measure: [lockin.X]\nafter: {magnet.B: 0}\n",
}


def engine_on(lab, tmp_path, answers=(True,) * 50):
    gate = SafetyGate(lab, ScriptedApprover(list(answers)), EventLog(tmp_path / "e.jsonl", lab.clock),
                      envelope=demo_envelope(lab))
    engine = RunEngine(gate, RunStore(tmp_path / "runs"))
    engine.analyze = False
    return engine


def runtime(tmp_path, answers=(True,) * 50, lab=None):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    return LabRuntime(lab or build_virtual_lab(seed=1), ScriptedApprover(list(answers)), tmp_path / "data")


# ---------------------------------------------------------------------------------------------- 1. one timing model

@pytest.mark.parametrize("shape", list(SHAPES))
def test_the_estimate_matches_the_real_runs_duration_for_every_plan_shape(shape, tmp_path):
    """The class: one timing model (Forecast.point_reads) for the card, the dry run, the queue and the time left,
    checked against the real run. W017/F116/F119/Y036 (Erik): a T1 card said ~40.2 min for 13.6 min, one 20 s
    acquisition counted for each of signal, reference and contrast. F315/F327/Q227 (Aisha): an ifbw sweep's card said
    ~26 s for 1.7 min, every point timed at its last ifbw."""
    text = SHAPES[shape]
    if "S21_phase" in text:   # its phase is worked out from the trace's (re, im) pairs by the card's y: with NumPy
        pytest.importorskip("numpy")   # (Instrument.read), which CI's core job hasn't
    lab = build_virtual_lab(seed=1)
    engine = engine_on(lab, tmp_path)
    plan = load_plan(text, names=lab.config.names, units=engine.unit_of)
    estimate = Forecast(engine).plan(plan).seconds
    sim = engine.simulate(text)
    report = engine.run(text)
    assert report.ok, report.message
    assert estimate == pytest.approx(report.duration_s, rel=0.06), (shape, estimate, report.duration_s)
    assert sim.duration_s == pytest.approx(report.duration_s, rel=0.06)


def test_w017_a_counter_cards_time_counts_one_acquisition_per_point(tmp_path):
    """W017 (Erik, lindqvist-b): t1_lower_line, 40 points at counter.integration 20 s, said ~40.2 min and took
    13.6 min. Its card now says what 40 acquisitions take."""
    lab = build_virtual_lab(seed=1)
    engine = engine_on(lab, tmp_path)
    text = ("plan: t1_lower_line\nsetup: {%s, pg.protocol: t1, counter.integration: 20}\nsweep:\n  pg.tau: "
            "{from: 1e-6, to: 5e-3, points: 40, log: true}\nmeasure: [counter.signal, counter.reference, "
            "counter.contrast]\n%s" % (NV, NV_AFTER))
    f = Forecast(engine).plan(load_plan(text, names=lab.config.names, units=engine.unit_of))
    assert 40 * 20 <= f.seconds < 40 * 20 * 1.1
    assert "13" in f.duration() or "14" in f.duration(), f.duration()


def test_f315_a_swept_ifbw_is_timed_at_each_of_its_values(tmp_path):
    """F315/F327 (Aisha): res_power_ifbw, 801 points with ifbw 100, 1000 and 10000 Hz at each power, said ~26 s and
    took 1.7 min. Reversing the values gave ~7.6 min: every point was timed at the walk's last ifbw."""
    lab = build_virtual_lab(seed=1)
    engine = engine_on(lab, tmp_path)

    def est(values):
        text = ("plan: res_power_ifbw\nsetup: {vna.f_center: 4 GHz, vna.f_span: 5 MHz, vna.points: 801, vna.rf: on}\n"
                "sweep:\n  vna.power: {from: -80, to: 0, step: 10}\n  vna.ifbw: {values: %s}\n"
                "measure: [vna.S21, vna.S21_phase]\nafter: {vna.rf: off, vna.power: -90}\n" % values)
        return Forecast(engine).plan(load_plan(text, names=lab.config.names, units=engine.unit_of)).seconds
    forward, back = est("[100, 1000, 10000]"), est("[10000, 1000, 100]")
    sweeps = 9 * 801 * (1 / 100 + 1 / 1000 + 1 / 10000)   # one sweep a point, at its own ifbw
    assert forward == pytest.approx(back, rel=0.02)
    assert sweeps <= forward < sweeps + 30


def test_a_queue_card_times_its_counter_items_as_their_runs(tmp_path):
    """The queue's card walks each item with the same model (Forecast.point_reads): a counter item is timed at one
    acquisition a point there too (Y036: overnight queue planning)."""
    rt = runtime(tmp_path)
    text = ("plan: t1q\nsetup: {%s, pg.protocol: t1, counter.integration: 5}\nsweep: {pg.tau: {values: [1e-6, 1e-5, "
            "1e-4, 1e-3]}}\nmeasure: [counter.signal, counter.reference, counter.contrast]\n%s" % (NV, NV_AFTER))
    rt.queue_add(text)
    f = Forecast(rt.engine, "the queue")
    f.plan(rt._plan(text))
    assert 20 <= f.seconds < 20 + 15, f.seconds   # 4 points x 5 s, and the laser's ramp


def test_estimates_after_a_real_run_still_count_one_acquisition(tmp_path):
    """After a real run, this lab's measured times stand in for the twin's: signal took the acquisition, reference and
    contrast none, so the next card still counts one (W017)."""
    rt = runtime(tmp_path)
    text = ("plan: t1\nsetup: {%s, pg.protocol: t1, counter.integration: 1}\nsweep: {pg.tau: {values: [1e-6, 1e-5, "
            "1e-4, 1e-3]}}\nmeasure: [counter.signal, counter.reference, counter.contrast]\n%s" % (NV, NV_AFTER))
    report = rt.engine.run(text)
    assert report.ok
    kept = rt.timing.mine()["reads"]
    assert kept["counter.signal"]["s"] == pytest.approx(1.0, abs=0.05) and kept["counter.reference"]["s"] < 0.05
    again = Forecast(rt.engine).plan(rt._plan(text)).seconds
    assert again == pytest.approx(report.duration_s, rel=0.06)


# ---------------------------------------------------------------------------------------------- 2. settling

def heated(gate):
    assert gate.set("tc", "heater_range", "low").ok


@pytest.mark.parametrize("path", ["set_value", "plan setup", "queue step"])
def test_a_temperature_step_is_there_only_once_settled_on_every_path(path, tmp_path):
    """W009/F062/Y017/Q044 (Tomas): set_value tc.setpoint 2 returned "31 s", and the next reading was 1.951 K, 49 mK
    short and still recovering; the run after it read the transient. The one rule (gate.settled): within a quarter of
    the card's tolerance, or within it and no longer getting closer, on every path that waits for a set point."""
    rt = runtime(tmp_path)
    heated(rt.gate)
    if path == "set_value":
        said = rt.set("tc", "setpoint", 2.0)
        assert "tc.T_sample reads" in said and "within a quarter of its 50 mK tolerance" in said, said
    elif path == "plan setup":
        report = rt.engine.run("plan: hold2K\nsetup: {tc.setpoint: 2}\ntime: {every: 1, points: 2}\n"
                               "measure: [tc.T_sample]\n")
        assert report.ok, report.message
        assert abs(report.rows[0]["tc.T_sample"] - 2.0) <= 0.05 / 4 + 0.006   # its first point, as the setup left it
    else:
        rt.queue_add("step: to 2 K\nset: {tc.setpoint: 2}")
        assert rt.queue_start().startswith("queue started")
        rt._queue_thread.join(300)
    assert abs(rt.lab.read("tc", "T_sample") - 2.0) <= 0.05 / 4 + 0.006   # a quarter tol, and the sensor's noise


def test_a_field_that_lands_on_its_set_point_waits_no_longer(tmp_path):
    """The settle rule costs a linear ramp nothing: a magnet's field lands on its set point and is there at once
    (a field sweep's time is unchanged)."""
    lab = build_virtual_lab(seed=1)
    gate = SafetyGate(lab, ScriptedApprover([True] * 4), EventLog(tmp_path / "e.jsonl", lab.clock))
    assert gate.set("magnet", "rate", 0.5).ok
    t0 = lab.clock.now()
    r = gate.set("magnet", "B", 0.2)
    assert r.ok and lab.clock.now() - t0 == pytest.approx(24.0, abs=0.5)
    assert "reads" not in r.message   # on its set point: nothing to add


def test_settled_holds_a_steady_offset_and_not_a_recovery():
    """gate.settled itself: a reading still closing in at the tolerance's edge is not there; one holding a steady
    offset inside the tolerance is, once watched for its window; one within a quarter is at once."""
    from labharness.gate import ARRIVE_WINDOW_S, settled
    import math
    closing = [(t, 2.0 - 0.4 * math.exp(-t / 15.0)) for t in [x * 0.5 for x in range(0, 140)]]
    first_in = next(k for k, (_, v) in enumerate(closing) if abs(v - 2.0) <= 0.05)
    assert settled(0.05, 2.0, closing[:first_in + 1]) is None
    there = next(k for k in range(len(closing)) if settled(0.05, 2.0, closing[max(0, k - 40):k + 1]))
    assert abs(closing[there][1] - 2.0) <= 0.0125 + 1e-9
    steady = [(t * 0.5, 1.97 + 0.001 * ((-1) ** t)) for t in range(0, 2 * int(ARRIVE_WINDOW_S) + 4)]
    assert settled(0.05, 2.0, steady[:3]) is None
    assert "no longer getting closer" in settled(0.05, 2.0, steady)


def test_w009_the_run_after_a_set_point_does_not_start_on_its_transient(tmp_path):
    """W009/Y017 (Tomas): the first MR run after set_value tc.setpoint 2 showed T recovering from 1.952 K; the
    analysis now calls such a start "still settling". After the gate's settled wait, a run's first points hold."""
    pytest.importorskip("numpy")
    rt = runtime(tmp_path)
    heated(rt.gate)
    rt.set("tc", "setpoint", 2.0)
    report = rt.engine.run("plan: after_step\ntime: {every: 2, points: 20}\nmeasure: [tc.T_sample]\n")
    assert report.ok
    first = report.rows[0]["tc.T_sample"] if report.rows else rt.lab.read("tc", "T_sample")
    assert abs(first - 2.0) <= 0.0125 + 0.006
    assert "still settling" not in str(report.analysis or "")


# ------------------------------------------------------------------- 3. guards and interlocks told against the plan

def card_lines(rt, n=0):
    return [line for req in rt.gate.approver.requests[n:] for line in [req.title] + list(req.items)]


def laser_up(rt, mw):
    for instr, param, value in (("laser", "emission", True), ("laser", "shutter", True), ("laser", "power", mw)):
        assert rt.gate.set(instr, param, value).ok


@pytest.mark.parametrize("path", ["validate_plan", "run_plan card", "queue card"])
def test_w034_a_guards_drive_is_said_as_the_plan_sets_it_on_every_card(path, tmp_path):
    """W034/F187 (Sam): laser_warm's setup sets laser.power 20 mW (it stood at 30 mW); its card said the laser's guard
    "fails while laser.power is 30 mW". Every card that foresees the guard says the plan's own 20 mW."""
    rt = runtime(tmp_path)
    laser_up(rt, 30)
    assert rt.gate.set("tc", "heater_range", "medium").ok
    plan = ("plan: laser_warm\nsetup: {laser.power: 20}\nsweep: {tc.setpoint: {from: 12, to: 25, step: 1}}\n"
            "measure: [tc.T_sample]\n")
    n = len(rt.gate.approver.requests)
    if path == "validate_plan":
        said = rt.validate(plan)
    elif path == "run_plan card":
        rt.gate.approver.answers = [False]
        rt.run(plan)
        said = "\n".join(card_lines(rt, n))
    else:
        rt.gate.approver.answers = [False]
        rt.queue_add(plan)
        rt.queue_start()
        if rt._queue_thread is not None:
            rt._queue_thread.join(120)
        said = "\n".join(card_lines(rt, n))
    assert "fails while laser.power is 20 mW in the run" in said, said
    assert "laser.power is 30 mW" not in said


def test_f106_a_level_an_emission_parks_is_approved_with_the_plan_and_asks_nothing_mid_run(tmp_path):
    """F106/F111/Y034 (Erik): laser.power at 2 mW with emission off; the plan switches emission on (which parks the
    power at 0 mW) and sets 2 mW. Its card called 2 mW "toward its safe value" and granted nothing, so a second,
    context-free card asked "laser.power 0 mW → 2 mW" mid-run. Now the plan's one card covers it."""
    rt = runtime(tmp_path)
    assert rt.gate.set("laser", "power", 2).ok
    n = len(rt.gate.approver.requests)
    out = rt.run("plan: laser_watch_test\nsetup: {laser.shutter: open, laser.emission: on, laser.power: 2, "
                 "tc.heater_range: low}\ntime: {every: 1, points: 3}\nmeasure: [laser.P_detected]\n"
                 "after: {laser.emission: off, laser.shutter: closed}\n")
    assert " done:" in out, out
    cards = rt.gate.approver.requests[n:]
    assert len(cards) == 1 and cards[0].title.startswith("Run plan laser_watch_test"), [c.title for c in cards]
    line = next(i for i in cards[0].items if i.startswith("laser.power:"))
    assert "toward its safe value" not in line


def test_q084_a_mid_run_card_names_its_plan_and_why_its_approval_did_not_cover_it(tmp_path, make_engine):
    """Q084/F111 (Erik): a card mid-run read "Approve drive change on laser?", with no plan named and no reason the
    plan's yes didn't cover it. A step its approval doesn't cover (here, as a run's step finds it) says both."""
    engine, gate, approver = make_engine([True])
    from labharness.labconfig import Allowed
    inst, spec = gate.lab.resolve("smu.V")
    with gate.preapproved({"smu.V": Allowed.of(spec, [0, 1])}):   # as a run of gate_map's card granted it
        r = gate._set("smu", "V", 2.0, True, "plan:gate_map")
    assert r.ok
    card = approver.requests[-1]
    assert card.title == "Plan gate_map, mid-run: change smu?"
    assert "Plan gate_map is running; its approval covers smu.V 0 … 1 V only" in card.items[0]


def test_w028_a_plan_that_pumps_the_sample_is_not_told_to_set_the_lock_ins_sine_out(tmp_path):
    """W028/F165/Y050/Q120 (Kenji): a pump-probe plan whose setup switches the laser on and opens the shutter was told
    "lockin.amplitude ... is 0 V ... noise alone unless another source excites the sample: set it in the plan's
    setup". Its own pump is that source: the card judges it as the assessment does (analysis._pumped). A plan with no
    pump is still told."""
    rt = runtime(tmp_path)
    pumped = rt.validate("plan: pp\nsetup: {laser.emission: on, laser.power: 25, laser.shutter: open}\n"
                         "sweep: {stage.position: {from: 45, to: 46, points: 5}}\nmeasure: [lockin.X]\n"
                         "after: {laser.shutter: closed, laser.emission: off}\n")
    assert "own sine output" not in pumped, pumped
    dark = rt.validate("plan: dark\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 1, points: 5}}\n"
                       "measure: [lockin.X]\nafter: {smu.V: 0, smu.output: off}\n")
    assert "lockin.amplitude, lockin's own sine output, is 0 V" in dark, dark


def test_f300_f057_interlock_notes_on_a_queue_card_follow_the_items_own_state(tmp_path):
    """F300 (Wei): a queue card put "this takes tc.T_sample to 2 K, 8 K from its edge" under tc.heater_range, which
    the item left at medium, and said nothing of the field the item takes to 1 T. F057 (Tomas): its heater line took
    the set point as it stood (8 K) while the setpoint line said the item's 9 K."""
    rt = runtime(tmp_path)
    assert rt.gate.set("tc", "heater_range", "medium").ok and rt.gate.set("tc", "setpoint", 2).ok
    n = len(rt.gate.approver.requests)
    rt.queue_add("plan: RT_B\nsetup: {tc.heater_range: medium, tc.setpoint: 9}\nsweep: {magnet.B: {values: [0, 0.5, "
                 "1]}}\nmeasure: [lockin.X]\nafter: {magnet.B: 0}\n")
    rt.gate.approver.answers = [False]
    rt.queue_start()
    if rt._queue_thread is not None:
        rt._queue_thread.join(120)
    lines = card_lines(rt, n)
    heater = next(line for line in lines if line.startswith("tc.heater_range:"))
    assert "edge" not in heater, heater
    setpoint = next(line for line in lines if line.startswith("tc.setpoint:"))
    assert "magnet.B goes to 0.5 … 1 T, under its interlock tc.T_sample < 10" in setpoint, setpoint
    assert "this takes tc.T_sample to 9 K, 1 K from its edge" in setpoint


def test_f057_a_heater_switched_on_takes_the_reading_to_the_items_own_set_point(tmp_path):
    """F057 (Tomas): with the field up, a queue item that switches the heater on and sets 9 K: the heater's line took
    the set point as it stood (8 K), the setpoint line the item's 9 K. Both now say 9 K."""
    rt = runtime(tmp_path)
    assert rt.gate.set("tc", "heater_range", "low").ok and rt.gate.set("tc", "setpoint", 8).ok
    assert rt.gate.set("tc", "heater_range", "off").ok
    assert rt.gate.set("magnet", "B", 1.5).ok
    n = len(rt.gate.approver.requests)
    rt.queue_add("plan: warm9\nsetup: {tc.heater_range: medium, tc.setpoint: 9}\ntime: {every: 1, points: 2}\n"
                 "measure: [tc.T_sample]\n")
    rt.gate.approver.answers = [False]
    rt.queue_start()
    if rt._queue_thread is not None:
        rt._queue_thread.join(120)
    said = "\n".join(card_lines(rt, n))
    assert "to 8 K, 2 K from its edge" not in said, said
    assert "this takes tc.T_sample to 9 K, 1 K from its edge" in said


def test_f200_q152_a_card_says_a_lagging_set_point_with_its_reading_and_times_the_move_from_it(tmp_path):
    """F200/Q152 (Sam): right after Bring to safe, with the field still at ~380 mT, a plan's card read "magnet.B: now
    0 T, plan uses 400 mT ... ~2.1 min", timing the move from 0 T. It says the reading too, and times from it."""
    rt = runtime(tmp_path)
    assert rt.gate.set("magnet", "rate", 0.5).ok
    assert rt.gate.set("magnet", "B", 0.4).ok
    rt.gate.set("magnet", "B", 0.0, wait=False)
    rt.lab.clock.sleep(3)   # 25 mT down of 400
    said = rt.validate("plan: field_ramp\nsetup: {magnet.B: 0.4}\ntime: {every: 1, points: 2}\n"
                       "measure: [magnet.B_actual]\n")
    line = next(x for x in said.splitlines() if "magnet.B: now" in x)
    assert re.search(r"magnet\.B: now 0 T, magnet\.B_actual 3\d\d(\.\d+)? mT", line), line
    m = re.search(r"~(\d+(?:\.\d+)?) s\b", line)
    assert m is not None and float(m.group(1)) < 15, line   # ~25 mT at 0.5 T/min, not 400 mT's 48 s


# ------------------------------------------------------------------- 4. auto mode after a trip, on every path

GATE_PUSH = ("plan: gate_push\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 10, to: 13, step: 0.5}}\nsettle: 0.5\n"
             "measure: [smu.I]\n")


def tripped(rt):
    """A breakdown-like trip of smu.V on the sample in place, approved by a person; then auto mode on."""
    assert rt.gate.set("smu", "output", True).ok
    assert rt.gate.set("smu", "V", 13.0).action == "tripped"
    rt.gate.auto = True
    return len(rt.approver.requests)


def asked_after(rt, n):
    return rt.approver.requests[n:]


EXCITE = {
    "set_value": lambda rt: rt.set("lockin", "amplitude", 0.2),
    "send_raw": lambda rt: rt.raw("lockin", "SOURce:VOLTage 0.2"),
    "run_plan": lambda rt: rt.run("plan: lockin_up\nsetup: {lockin.amplitude: 0.2}\ntime: {every: 1, points: 2}\n"
                                  "measure: [lockin.X]\nafter: {lockin.amplitude: 0}\n"),
    "on_abort": lambda rt: rt.run(GATE_PUSH + "on_abort: {lockin.amplitude: 0.2}\n"),
    "queue": lambda rt: (rt.queue_add("plan: lockin_q\nsetup: {lockin.amplitude: 0.2}\ntime: {every: 1, points: 2}\n"
                                      "measure: [lockin.X]\nafter: {lockin.amplitude: 0}\n"), rt.queue_start(),
                         rt._queue_thread.join(120) if rt._queue_thread is not None else None),
}


@pytest.mark.parametrize("path", list(EXCITE))
def test_f201_no_auto_approval_of_an_excitation_after_a_trip_on_any_path(path, tmp_path):
    """F201/Y060/Q145 (Sam): after smu.V tripped at 12.05 V (breakdown-like), auto mode approved the plan's on_abort
    "lockin.amplitude 0 V → 200 mV" on the same device, while the run's own next step said to check it first. On every
    path (a change, a raw command, a plan, its on_abort, a queue item) a person approves what excites the sample until
    someone says the device was checked; the card says which trip."""
    rt = runtime(tmp_path)
    if path == "on_abort":   # the trip is the plan's own
        rt.gate.auto = True
        rt.approver.answers = [True] * 10
        n = len(rt.approver.requests)
        said = EXCITE[path](rt)
        cards = asked_after(rt, n)
        abort = [c for c in cards if "on_abort asks" in c.title]
        assert abort, [c.title for c in cards]
        assert any("Auto mode does not cover this: it follows smu.V's guard trip" in i for i in abort[0].items)
        assert "auto-approved" not in str(said)
        return
    n = tripped(rt)
    said = EXCITE[path](rt)
    cards = asked_after(rt, n)
    assert cards, "nothing asked a person: %s" % (said,)
    text = "\n".join(str(c) for c in cards)
    assert "smu.V tripped its guard at" in text and "excites the sample" in text, text
    assert "auto-approved" not in str(said)


def test_f201_the_device_checked_lets_auto_mode_cover_it_again(tmp_path):
    """After a person says the device was checked, auto mode covers what excites the sample as before; a trip never
    held temperature or field changes off auto mode (they hold on a trip)."""
    rt = runtime(tmp_path)
    n = tripped(rt)
    assert rt.gate.set("tc", "heater_range", "low").ok   # a climate switch: not held by another drive's trip
    rt.gate.device_checked()
    assert "(auto-approved)" in rt.set("lockin", "amplitude", 0.05) or "envelope" in rt.set("lockin", "amplitude", 0.06)


def test_f201_a_scripts_auto_cover_and_a_queues_standing_yes_hold_too(tmp_path):
    """The script path (scriptrun.auto_cover goes by gate.auto_drives) and a queue's standing approval
    (plan_approval) after a trip elsewhere on the sample."""
    from labharness.labconfig import Allowed
    rt = runtime(tmp_path)
    tripped(rt)
    inst, spec = rt.lab.resolve("lockin.amplitude")
    ok, why = rt.gate.auto_drives({"lockin.amplitude": Allowed.of(spec, [0.2])})
    assert not ok and any("excites the sample" in w for w in why), why
    with rt.gate.standing({"lockin.amplitude": Allowed.of(spec, [0, 0.5])}):
        lines, grants, problems = rt.gate.plan_approval({"lockin.amplitude": [0.2]})
    assert "lockin.amplitude" in grants and any("excites the sample" in line for line in lines), lines


# ------------------------------------------------------------------- auto mode near an interlock, raw chains

def test_f190_auto_mode_asks_for_a_set_point_near_an_interlocks_edge_while_its_drive_is_up(tmp_path):
    """F190/Y055/Q137 (Sam): with magnet.B at 500 mT under "tc.T_sample < 10", auto mode approved tc.setpoint 9.99 K
    (3% of the way to its limit) though its own card said 10 mK from the edge. It asks within 5% of the edge."""
    rt = runtime(tmp_path)
    assert rt.gate.set("magnet", "B", 0.5).ok and rt.gate.set("tc", "heater_range", "low").ok
    rt.gate.auto = True
    assert "(auto-approved)" in rt.set("tc", "setpoint", 5)   # well inside the interlock: as before
    n = len(rt.approver.requests)
    said = rt.set("tc", "setpoint", 9.99)
    assert "auto-approved" not in said
    card = str(rt.approver.requests[n])
    assert "within 500 mK of an interlock's edge" in card, card
    assert "10 mK from the edge of magnet.B's interlock" in card, card


def test_f203_a_raw_chain_in_auto_mode_is_all_or_nothing(tmp_path):
    """F203/Y061/Q147 (Sam): ':SOUR:VOLT 4.9;:SOUR:VOLT 12' in auto mode sent 4.9 V auto-approved and asked for 12 V on
    a card of its own; declined, the chain was half done. One card now holds every part; declined, nothing is sent."""
    rt = runtime(tmp_path, answers=[True, False])
    assert rt.gate.set("smu", "output", True).ok
    rt.gate.auto = True
    n = len(rt.approver.requests)
    said = rt.raw("smu", "SOURce:VOLTage 4.9;SOURce:VOLTage 12")
    cards = asked_after(rt, n)
    assert len(cards) == 1 and cards[0].title == "Send this chain to smu?", [c.title for c in cards]
    assert any("auto mode would approve it alone, so it goes with the chain" in i for i in cards[0].items)
    assert "nothing of" in said and rt.lab.read("smu", "V") == 0, said


def test_f206_a_lasers_trip_closes_its_shutter(tmp_path):
    """F206/Q150 (Sam): a laser's guard trip set emission off but left the shutter open, so the next 'emission on' put
    light on the sample at once. The trip closes the shutter too, first, as the card's safe order has it."""
    rt = runtime(tmp_path)
    for instr, param, value in (("laser", "emission", True), ("laser", "shutter", True), ("laser", "power", 5),
                                ("tc", "heater_range", "high")):
        assert rt.gate.set(instr, param, value).ok
    laser, tc = rt.lab.instruments["laser"].backend, rt.lab.instruments["tc"].backend
    tc.measure_T_sample = lambda: 25.0 if laser.state["power"] > 7 else 2.0   # the sample heats past 7 mW
    r = rt.gate.set("laser", "power", 10)
    assert r.action == "tripped", r.message
    assert rt.lab.read("laser", "shutter") is False and rt.lab.read("laser", "emission") is False
    assert "shutter closed" in r.message, r.message


# ------------------------------------------------------------------- 5. trip records say what they stopped

@pytest.mark.parametrize("work", ["nothing", "a single change", "a plan"])
def test_w036_an_interlock_alarm_says_what_it_stopped(work, tmp_path):
    """W036/F197 (Sam): an interlock fired just as a raw laser change's ramp ended; its alarm said "stopped the running
    plan" with no plan running. It says a plan only when one ran, a single change as one, else nothing."""
    from labharness.monitor import Monitor
    lab = build_virtual_lab(seed=1)
    gate = SafetyGate(lab, ScriptedApprover([]), EventLog(None, lab.clock))
    held = set()
    monitor = Monitor(lab, gate, lambda *a, **k: None, in_use=lambda name: name in held)
    if work == "a single change":
        held.add("laser")
    elif work == "a plan":
        gate._asked = {}
    said = monitor._stopped_words()
    expected = {"nothing": "nothing was running to stop",
                "a single change": "stopped the change under way on laser (no plan was running)",
                "a plan": "stopped the running plan"}[work]
    assert said == expected


def test_w036_the_interlock_alarm_after_a_raw_laser_change_names_no_plan(tmp_path):
    """W036 journey (Sam, sam-b): a raw laser chain warmed the sample past the magnet's interlock with the field up; the
    interlock alarm's record said "stopped the running plan". With nothing running it says so."""
    rt = runtime(tmp_path)
    assert rt.gate.set("magnet", "B", 0.5).ok
    rt.lab.instruments["tc"].backend.measure_T_sample = lambda: 10.2   # warmed past the interlock's edge
    rt.lab.clock.sleep(10)
    rt.monitor.tick()
    alarm = next(a for a in rt.monitor.alarms if a.kind == "interlock")
    assert "stopped the running plan" not in alarm.actions, alarm.actions
    assert "nothing was running to stop" in alarm.actions, alarm.actions


# ------------------------------------------------------------------- smaller card facts

def test_f277_a_procedure_steps_card_names_the_procedure_and_its_deviations(tmp_path):
    """F277/Q198 (Hana): the card for a procedure's step read "Run plan MR_2K: 3 points", nothing of the SOP or of the
    deviations being approved."""
    rt = runtime(tmp_path)
    rt.save_procedure("procedure: leak-sop\nsteps:\n  - name: leakage\n    by: kelvin\n    plan: |\n"
                      "      plan: gate_leak\n      setup: {smu.output: on}\n"
                      "      sweep: {smu.V: {from: 0, to: 0.2, step: 0.1}}\n"
                      "      measure: [smu.I]\n      after: {smu.V: 0, smu.output: off}\n")
    n = len(rt.approver.requests)
    rt.run_procedure_step("leak-sop", "leakage", {"sweep.smu.V.to": 0.3})
    card = rt.approver.requests[n]
    assert card.title.startswith("Run plan gate_leak (step leakage of procedure leak-sop v1):"), card.title
    assert any(i.startswith("Deviations from procedure leak-sop v1's step leakage: sweep.smu.V.to: 0.2 → 0.3")
               for i in card.items), card.items


def test_f072_a_ramp_cards_title_names_its_outer_loop(tmp_path):
    """F072 (Tomas): MR_gate_map's title said only "measures every 3 s while magnet.B ramps to 1 T", nothing of its 5
    smu.V values."""
    rt = runtime(tmp_path)
    plan = rt._plan("plan: MR_gate_map\nsetup: {smu.output: on, magnet.rate: 0.5}\nsweep:\n"
                    "  smu.V: {values: [-2, -1, 0, 1, 2]}\n  magnet.B: {ramp: [{to: 1}], every: 3}\n"
                    "measure: [lockin.X]\n")
    assert rt.engine.shape(plan).startswith("at each of smu.V's 5 values (-2 … 2 V), measures every 3 s while magnet.B")


def test_f168_q119_a_derived_drive_shows_its_variables_range_in_its_own_unit(tmp_path):
    """F168/Q119/F185/Q128 (Kenji): "stage.position: now 0 mm, plan uses 45.15 … 45.75 mm"; the delay window in ps
    he asked for was left for him to work out."""
    rt = runtime(tmp_path)
    said = rt.validate("plan: pp\nsetup: {laser.emission: on, laser.power: 5, laser.shutter: open}\nsweep:\n  delay: "
                       "{from: -1 ps, to: 3 ps, step: 1 ps}\nsets:\n  stage.position: \"45.3 + delay/6.67\"\n"
                       "measure: [lockin.X]\nafter: {laser.shutter: closed, laser.emission: off}\n")
    line = next(x for x in said.splitlines() if "stage.position:" in x)
    assert "(from delay -1 … 3 ps)" in line, line


def test_f060_a_ramp_through_safe_says_it_passes_safe(tmp_path):
    """F060 (Tomas): a 2 T → -2 T ramp's card read "magnet.B: now 2 T, plan uses -2 T", nothing of the field passing
    through 0 T on its way to the other polarity."""
    rt = runtime(tmp_path)
    assert rt.gate.set("magnet", "rate", 0.5).ok and rt.gate.set("magnet", "B", 2.0).ok
    said = rt.validate("plan: mr_2T_to_m2T\nsweep: {magnet.B: {ramp: [{to: -2}], every: 10}}\nmeasure: [lockin.X]\n")
    line = next(x for x in said.splitlines() if "magnet.B: now" in x)
    assert "plan uses -2 T, ramping from 2 T through 0 T" in line, line


def test_f153_q108_a_power_card_says_the_power_at_the_sample(tmp_path):
    """F153/Q108 (Priya): "vna.power: now -90 dBm, plan uses -90 … 0 dBm", nothing of -70 dBm at the sample though the
    chain records 70 dB before it. (The photon number needs the resonator's own figures: not said.)"""
    rt = runtime(tmp_path)
    rt.measurement_chain("setup", {"excitation": {"source": "vna.power", "attenuation_dB": 70}})
    said = rt.validate("plan: pw\nsetup: {vna.rf: on}\nsweep: {vna.power: {from: -90, to: 0, step: 30}}\n"
                       "measure: [vna.S21]\nafter: {vna.rf: off, vna.power: -90}\n")
    line = next(x for x in said.splitlines() if "vna.power: now" in x)
    assert "that is -70 dBm at the sample (vna.power less its 70 dB of attenuation before the sample)" in line, line


def test_f124_validate_says_foreseen_to_stop_in_its_verdict(tmp_path):
    """F124 (Erik): validate_plan began "ok: cw_odmr_25K ..." for a plan its guard and the lab watch were sure to
    stop."""
    rt = runtime(tmp_path)
    laser_up(rt, 2)
    assert rt.gate.set("tc", "heater_range", "high").ok
    said = rt.validate("plan: warm\nsweep: {tc.setpoint: {values: [5, 25]}}\nmeasure: [tc.T_sample]\n")
    assert said.startswith("ok, but foreseen to stop early: warm"), said


def test_f040_q024_the_card_says_what_the_setup_leaves_on(tmp_path):
    """F040/Q024 (Mei): "At the end everything it changed is back at safe: smu.V 0 V", while the setup's smu.output on
    and lockin.amplitude 100 mV, on already, stayed on. The card says they stay on."""
    rt = runtime(tmp_path)
    assert rt.gate.set("smu", "output", True).ok and rt.gate.set("lockin", "amplitude", 0.1).ok
    said = rt.validate("plan: gate\nsetup: {smu.output: on, lockin.amplitude: 0.1}\nsweep: {smu.V: {from: 0, to: 1, "
                       "step: 0.5}}\nmeasure: [lockin.X]\nafter: {smu.V: 0}\n")
    end = next(line for line in said.splitlines() if "At the end" in line)
    assert "still on: " in end and "smu.output on" in end and "lockin.amplitude 100 mV" in end, end


def test_f122_q090_a_pulsed_cards_settings_its_setup_sets_are_listed(tmp_path):
    """F122/Q090 (Erik): a Ramsey card listed its drives but not setup's mw.frequency 2.8658 GHz, the detuning."""
    rt = runtime(tmp_path)
    said = rt.validate("plan: ramsey\nsetup: {%s, mw.frequency: 2.8658e9, pg.protocol: ramsey}\nsweep: {pg.tau: "
                       "{values: [1e-7, 2e-7]}}\nmeasure: [counter.signal, counter.reference]\n%s" % (NV, NV_AFTER))
    line = next(x for x in said.splitlines() if "Settings it sets:" in x)
    assert "mw.frequency 2.8658 GHz" in line and "pg.protocol ramsey" in line, line


def test_q065_a_drive_line_names_the_mounted_devices_limit(tmp_path):
    """Q065 (Adeyemi): the gate's line said "smu.V: now 0 V, plan uses -2 … 2 V", with D07's ±6 V only in the auto
    mode line. It names the device's limit where the device narrows the lab's."""
    lab = build_virtual_lab(seed=1)
    inst = lab.instruments["smu"]
    inst.device_limits["V"], inst.device_name = (-6.0, 6.0), "D07"
    engine = engine_on(lab, tmp_path)
    plan = load_plan("plan: g\nsetup: {smu.output: on}\nsweep: {smu.V: {from: -2, to: 2, step: 1}}\n"
                     "measure: [smu.I]\n", names=lab.config.names, units=engine.unit_of)
    f = Forecast(engine).plan(plan)
    lines = engine.gate.plan_approval(engine.drive_values(plan), forecast=f)[0]
    line = next(x for x in lines if x.startswith("smu.V:"))
    assert "plan uses -2 … 2 V (device D07's limit [-6, 6] V)" in line, line


def test_f252_a_scripts_card_lists_a_drive_inside_the_envelope(tmp_path):
    """F252/F258/Q185 (Alex): gate_lockin_map's card listed smu.output and smu.V but not lockin.amplitude 0 … 50 mV,
    which went ahead inside the project envelope; the queue's card listed it. A script's card (no forecast) does too."""
    lab = build_virtual_lab(seed=1)
    engine = engine_on(lab, tmp_path)
    lines = engine.gate.plan_approval({"smu.output": [True], "smu.V": [0, 3], "lockin.amplitude": [0, 0.05]},
                                      noun="the script")[0]
    assert any(x.startswith("lockin.amplitude:") and "inside the project envelope" in x for x in lines), lines


def test_f100_a_compliance_far_above_the_guard_is_said(tmp_path):
    """F100/Y031/Q072 (Adeyemi): the first gate card said "smu.compliance_I at 100 µA (as it is now)" beside "stops if
    |smu.I| > 1 nA", nothing of a compliance 100,000 times the guard."""
    rt = runtime(tmp_path)
    said = rt.validate("plan: g\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 1, step: 0.5}}\n"
                       "measure: [smu.I]\nafter: {smu.V: 0, smu.output: off}\n")
    assert "smu.compliance_I is 100 µA now, 100000 times it: only this guard keeps the current down" in said, said


def test_q054_a_queue_card_says_first_to_say_got_it_to_an_open_alarm(tmp_path):
    """F076/Y021/Q054 (Tomas): restarting a stalled overnight queue, its card named tc's open alarm only in passing,
    and the queue would have asked at each tc step in the night. The card says first to say Got it."""
    rt = runtime(tmp_path)
    rt.gate._raise_alarm("stall", "tc.setpoint", "tc.setpoint: tc.T_sample has not got closer to 9 K")
    assert rt.gate.alarm_open(rt.lab.instruments["tc"]), "the stall's alarm is up"
    rt.queue_add("plan: warm9\nsetup: {tc.heater_range: low, tc.setpoint: 9}\ntime: {every: 1, points: 2}\n"
                 "measure: [tc.T_sample]\n")
    rt.approver.answers = [False]
    n = len(rt.approver.requests)
    rt.queue_start()
    if rt._queue_thread is not None:
        rt._queue_thread.join(120)
    card = rt.approver.requests[n]
    assert card.items[0].startswith("Say Got it first: tc has an alarm nobody has said Got it to"), card.items[:2]


# ------------------------------------------------------------------- rates under an interlock

def test_f193_a_rate_of_0_is_refused_while_an_interlock_sends_its_field_to_safe(tmp_path):
    """F193/Q139 (Sam): with the interlock failing and the field ramping down, magnet.rate 0 asked a person (and the
    card named no alarm). Freezing a field the interlock is bringing to safe is refused; Bring to safe still goes."""
    rt = runtime(tmp_path)
    assert rt.gate.set("magnet", "B", 0.5).ok
    rt.gate.set("magnet", "B", 0.0, wait=False)   # on its way to safe, as the interlock sends it
    rt.lab.instruments["tc"].backend.state.update(T_sample=10.6)
    n = len(rt.approver.requests)
    r = rt.gate.set("magnet", "rate", 0)
    assert r.action == "refused" and "magnet.B's interlock needs tc.T_sample < 10, which fails now" in r.message, \
        r.message
    assert len(rt.approver.requests) == n
