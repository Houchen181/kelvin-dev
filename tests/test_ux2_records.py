"""What ten simulated researchers found in Kelvin 0.3.59's records (2026-12-22, second round), kept fixed: what a run's
record, run_provenance, describe_run, reports, the ELN export, the event log and notebook entries say of the
conditions a run ran under and the approvals it had."""
import importlib.util
import re

import pytest


@pytest.fixture
def rt(tmp_path):
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    r = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 200), tmp_path / "data")
    yield r
    r.close_instruments(5)


def run_id(said):
    """The run a reply names (never the newest id: runs made in the same second sort by name)."""
    return re.search(r"run (\d{8}-\d{6}-\S+?)(?::| done| aborted| stopped)", said).group(1)


def meta_of(rt, run):
    from labharness import rundata
    return rundata.meta(rt._run_dir(run))


# ------------------------------------------------------------------ F004, F014: settings that move with a loop

POWER_SWEEP = ("plan: res_power_sweep_avg\nsetup: {vna.f_start: 3.996 GHz, vna.f_stop: 4.004 GHz, vna.points: 401, "
               "vna.rf: on}\nsweep:\n  vna.power:\n    values: [-80, -70, -60, -50, -40, -30, -20]\n    with:\n"
               "      vna.ifbw: {values: [100, 100, 300, 1000, 1000, 1000, 1000]}\n"
               "      vna.averages: {values: [10, 10, 4, 4, 2, 1, 1]}\nsettle: 1\nmeasure: [vna.S21]\n"
               "after: {vna.power: -90, vna.rf: off}\n")


def test_settings_a_loop_moves_with_it_are_said_as_swept_never_as_found(rt):
    """Priya: a power sweep set vna.ifbw and vna.averages per point with with:, and run_provenance and report.pdf
    said 'vna (settings the plan left as they were): ifbw 1 kHz, averages 1', their values before the run, while
    get_run_data showed ifbw 100 Hz to 1 kHz and averages 10 to 1."""
    said = rt.run(POWER_SWEEP)
    run = run_id(said)
    text = rt.run_provenance(run)
    found = [line for line in text.splitlines() if "left as they were" in line]
    assert not any("ifbw" in line or "averages" in line for line in found), text
    swept = next(line for line in text.splitlines() if line.strip().startswith("swept:"))
    assert "vna.ifbw with vna.power: 100 Hz, 100 Hz, 300 Hz, 1 kHz" in swept, swept
    assert "vna.averages with vna.power: 10, 10, 4, 4, 2, 1, … (7 values)" in swept, swept
    part = rt._collector().run(run, [])
    assert not any("ifbw" in values or "averages" in values for _, values in part.found), part.found
    assert any(s.startswith("vna.ifbw with vna.power") for s in part.sweep), part.sweep
    from labharness.reports.collect import Collector
    c = Collector(None, rt.lab, lambda r: None, lambda: [], str)
    lines = c._sweep_lines({"sweep": {"stage.y": {"from": 70, "to": 72, "points": 3, "with": {
        "stage.x": {"from": 93, "to": 81}}}}, "sets": {"smu.V": "0.1*n"}})
    assert lines[1].startswith("stage.x with stage.y: 93") and lines[2] == "smu.V worked out at each point: 0.1*n", \
        lines
    assert c._stepped({"sweep": {"n": {"from": 0, "to": 1, "points": 2}}, "sets": {"smu.V": "0.1*n"}}) == ["n", "smu.V"]


# ------------------------------------------------------------------ F005, F015: a reading that moved is never held

GATE_SWEEP = ("plan: gate_sweep_D7\nsetup: {lockin.amplitude: 0.01, smu.output: true}\nsweep: {smu.V: {from: 0, to: "
              "1.4, step: 0.05}}\nsettle: 0.5\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0, smu.output: false, "
              "lockin.amplitude: 0}\n")


def test_a_field_still_ramping_down_is_said_to_have_moved_never_held(rt):
    """Adeyemi: Bring to safe left magnet.B_actual ramping down from 480 mT; her gate sweep then said 'held:
    magnet.B_actual: 479.6 mT' in describe_run and run_provenance (run.h5's end had 0.3297 T), its assessment 'no
    problems found', and no report mentioned the field."""
    assert "approved" in rt.set("magnet", "B", 0.48)
    rt.bring_to_safe(by="Folake")
    said = rt.run(GATE_SWEEP)
    run = run_id(said)
    meta = meta_of(rt, run)
    assert "magnet.B_actual" not in meta["held"] and "tc.T_sample" in meta["held"], meta["held"]
    assert set(meta["drifted"]) == {"magnet.B_actual"}, meta.get("drifted")
    assert any(w.startswith("magnet.B_actual moved ") and "not taken at a held field" in w
               for w in meta["warnings"]), meta["warnings"]
    text = rt.run_provenance(run)
    held = next(line for line in text.splitlines() if line.startswith("held while it measured"))
    assert "B_actual" not in held and "warning: magnet.B_actual moved" in text, text
    assert "magnet.B_actual moved" in rt.describe_run(run)
    if importlib.util.find_spec("numpy") is not None:   # a report's issues are its automatic analysis's (NumPy)
        part = rt._collector().run(run, [])
        assert any("magnet.B_actual moved" in i for i in part.issues) and "no problems found" not in part.assessment


def test_a_field_still_ramping_down_is_said_to_have_moved_when_the_setup_sets_its_rate(rt):
    """Review: the same gate sweep with magnet.rate in its setup kept no field in held and no drift, warnings []."""
    assert "approved" in rt.set("magnet", "B", 0.48)
    rt.bring_to_safe(by="Folake")
    run = run_id(rt.run(GATE_SWEEP.replace("setup: {", "setup: {magnet.rate: 0.1, ")))
    meta = meta_of(rt, run)
    assert set(meta.get("drifted") or {}) == {"magnet.B_actual"} and "magnet.B_actual" not in meta["held"], meta
    assert any(w.startswith("magnet.B_actual moved ") for w in meta["warnings"]), meta["warnings"]


def test_a_reading_a_plans_setup_changed_is_no_condition_read_before_it():
    """With the drift check: a set point the setup changed takes its reading away from where the run's start read
    it, so that start value is never held (nor said to have moved while it measured)."""
    from labharness.engine import RunEngine
    from labharness.plans import load_plan
    from simlab import build_virtual_lab
    from labharness import SafetyGate, ScriptedApprover
    lab = build_virtual_lab(seed=1)
    engine = RunEngine(SafetyGate(lab, ScriptedApprover([])))
    plan = load_plan("plan: warm\nsetup: {tc.setpoint: 10}\nsweep: {smu.V: {from: 0, to: 1, step: 1}}\n"
                     "measure: [smu.I]\n")
    start = {"tc": {"setpoint": 1.6, "T_sample": 1.6, "heater_range": "medium"}, "magnet": {"B": 0.0, "B_actual": 0.0}}
    measuring = {"tc": {"setpoint": 10.0, "T_sample": 1.6, "heater_range": "medium"},
                 "magnet": {"B": 0.0, "B_actual": 0.0}}
    held = engine.held(plan, measuring, start)
    assert "tc.T_sample" not in held and "magnet.B_actual" in held and "tc.setpoint" in held, held
    end = {"tc": {"setpoint": 10.0, "T_sample": 10.0}, "magnet": {"B": 0.0, "B_actual": 0.0004}}
    assert engine.drifted(plan, held, start, end, False) == {}   # within magnet.B's 1 mT
    end["magnet"]["B_actual"] = 0.002
    assert engine.drifted(plan, held, start, end, False) == {"magnet.B_actual": "0 T → 2 mT"}
    after = load_plan("plan: f\nsweep: {smu.V: {from: 0, to: 1, step: 1}}\nmeasure: [smu.I]\nafter: {magnet.B: 0.5}\n")
    assert engine.drifted(after, held, start, end, False) == {}   # its after: may have moved it
    after = load_plan("plan: f\nsweep: {smu.V: {from: 0, to: 1, step: 1}}\nmeasure: [smu.I]\nafter: {magnet.B: 0}\n")
    assert set(engine.drifted(after, held, start, end, False)) == {"magnet.B_actual"}   # where it was: not its after:


def test_a_setup_that_moves_no_readings_own_drive_keeps_it_held_and_checked():
    """Review: a setup that set magnet.rate, or heater_range off (YAML's False) with the heater off already, took
    the field and the temperature off held, and so off the drift check: magnet.B_actual went 460 → 421 mT under
    Adeyemi's gate sweep (setup {magnet.rate: 0.1, smu.output: true}) and nothing in its record said so."""
    from labharness.engine import RunEngine
    from labharness.plans import load_plan
    from simlab import build_virtual_lab
    from labharness import SafetyGate, ScriptedApprover
    engine = RunEngine(SafetyGate(build_virtual_lab(seed=1), ScriptedApprover([])))
    plan = load_plan("plan: g\nsetup: {magnet.rate: 0.1, tc.heater_range: off, smu.output: true}\nsweep: {smu.V: "
                     "{from: 0, to: 1, step: 1}}\nmeasure: [smu.I]\n")
    start = {"tc": {"heater_range": "off", "setpoint": 1.6, "T_sample": 1.6},
             "magnet": {"B": 0.0, "rate": 0.2, "B_actual": 0.46}}
    measuring = {"tc": {"heater_range": False, "setpoint": 1.6, "T_sample": 1.6},
                 "magnet": {"B": 0.0, "rate": 0.1, "B_actual": 0.46}}
    held = engine.held(plan, measuring, start)
    assert held.get("magnet.B_actual") == "460 mT" and held.get("tc.T_sample") == "1.6 K", held
    end = {"tc": {"heater_range": "off", "setpoint": 1.6, "T_sample": 1.6},
           "magnet": {"B": 0.0, "rate": 0.1, "B_actual": 0.421}}
    assert engine.drifted(plan, held, start, end, False) == {"magnet.B_actual": "460 mT → 421 mT"}
    assert engine.moved_readings(load_plan("plan: w\nsetup: {tc.setpoint: 1.6, magnet.B: 0.2}\nsweep: {smu.V: "
                                           "{from: 0, to: 1, step: 1}}\nmeasure: [smu.I]\n").setup, start) \
        == {"magnet.B_actual"}


def test_a_reading_the_plan_measures_is_never_said_to_have_moved():
    """Review: a warm-up logged with time: and measure: [tc.T_sample, smu.I] had its assessment and describe_run lead
    with 'tc.T_sample moved 1.641 K → 19.69 K while it measured: the run was not taken at a held temperature'; that
    change was what it measured."""
    from labharness.engine import RunEngine
    from labharness.plans import load_plan
    from simlab import build_virtual_lab
    from labharness import SafetyGate, ScriptedApprover
    engine = RunEngine(SafetyGate(build_virtual_lab(seed=1), ScriptedApprover([])))
    held, start, end = {"tc.T_sample": "1.641 K"}, {"tc": {"T_sample": 1.641}}, {"tc": {"T_sample": 19.69}}
    logged = load_plan("plan: warmup_log\ntime: {every: 2, for: 60}\nmeasure: [tc.T_sample, smu.I]\n")
    assert engine.drifted(logged, held, start, end, False) == {}
    beside = load_plan("plan: noise\ntime: {every: 2, for: 60}\nmeasure: [smu.I]\n")
    assert engine.drifted(beside, held, start, end, False) == {"tc.T_sample": "1.641 K → 19.69 K"}


# ------------------------------------------------------------------ F019: a setting as it was set

def test_a_precise_set_frequency_is_recorded_as_set(rt):
    """Erik: his plan set mw.frequency 2.86994 GHz, and run_provenance and report.pdf said 'set by the plan: ...
    mw.frequency 2.87 GHz'."""
    said = rt.run("plan: rabi\nsetup: {mw.frequency: 2.86994 GHz}\nsweep: {smu.V: {from: 0, to: 0.2, step: 0.1}}\n"
                  "measure: [smu.I]\n")
    run = run_id(said)
    text = rt.run_provenance(run)
    assert "set by the plan: mw.frequency 2.86994 GHz" in text, text
    part = rt._collector().run(run, [])
    assert "mw.frequency 2.86994 GHz" in part.setup, part.setup
    c = rt._collector()
    assert c._show("smu.V", 0.30000000000000004) == "300 mV" and c._show("tc.T_sample", 1.60234) == "1.602 K"


def test_a_setting_read_back_keeps_four_figures_never_a_float32_registers_noise(rt):
    """Review: with every setting shown to ten figures, a Modbus controller's set point read back from a float32
    register (1.600000023841858) said 'setpoint 1.600000024 K' in run_provenance, the report and the ELN."""
    import struct

    def single(x):
        return struct.unpack("<f", struct.pack("<f", x))[0]
    c = rt._collector()
    start, end = {"tc": {"setpoint": single(1.6)}}, {"tc": {"setpoint": single(2.2)}}
    assert c._conditions(start) == [("tc", "setpoint 1.6 K*")], c._conditions(start)
    assert c._found(start, {"measure": ["tc.T_sample"]}) == [("tc", "setpoint 1.6 K")]
    assert c._away(start) == ["tc.setpoint 1.6 K"] and c._changes(start, end) == ["tc.setpoint 1.6 K → 2.2 K"]
    assert c._show("tc.setpoint", 1.6234567, True) == "1.6234567 K"   # the plan's own number: as it was set


def test_a_drive_the_setup_set_is_held_as_it_was_set():
    """Review: a plan with setup {smu.output: true, smu.V: 1.23456} said 'held while it measured: smu.V 1.235 V' in
    run_provenance, then 'set by the plan: ... smu.V 1.23456 V'; describe_run and the catalog kept 1.235 V."""
    from labharness.engine import RunEngine
    from labharness.plans import load_plan
    from simlab import build_virtual_lab
    from labharness import SafetyGate, ScriptedApprover
    engine = RunEngine(SafetyGate(build_virtual_lab(seed=1), ScriptedApprover([])))
    plan = load_plan("plan: held_gate\nsetup: {smu.output: true, smu.V: 1.23456}\nsweep: {lockin.amplitude: {from: "
                     "0.001, to: 0.003, step: 0.001}}\nmeasure: [smu.I]\n")
    start = {"smu": {"V": 0.0, "output": False}, "tc": {"setpoint": 1.23456, "T_sample": 1.6, "heater_range": "low"}}
    measuring = {"smu": {"V": 1.23456, "output": True},
                 "tc": {"setpoint": 1.23456, "T_sample": 1.6, "heater_range": "low"}}
    held = engine.held(plan, measuring, start)
    assert held["smu.V"] == "1.23456 V" and held["smu.output"] == "on", held
    assert held["tc.setpoint"] == "1.23456 K", held   # read back, a setting: every digit it holds (0.3.63, W026)


# ------------------------------------------------------------------ F037, F069: what a stopped plan's on_abort asked

PUSH = ("plan: push_the_gate_again\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 10, to: 14, step: 0.25}}\n"
        "settle: 2\nmeasure: [smu.I]\nafter: {smu.V: 0, smu.output: off}\non_abort: {smu.output: on, smu.V: 13}\n")


def test_an_on_abort_card_is_recorded_with_what_it_asked(rt):
    """Sam: after a trip, run_provenance said 'After plan push_the_gate_again stopped, its on_abort asks: change
    smu?: approved' and report.pdf '... asks for:: approved (asked by agent)', the values it set lost; the event log
    the same."""
    from labharness.agent.runtime import event_line
    from labharness.gate import card_said
    said = rt.run(PUSH)
    assert "aborted" in said, said
    run = run_id(said)
    text = rt.run_provenance(run)
    # one card for its whole sequence (Sam, F144, 0.3.63), each step said by its move
    lines = [line for line in text.splitlines() if "its on_abort asks" in line]
    assert len(lines) == 1 and "run its whole sequence? 1. smu.output off → on, then 2. smu.V 0 V → 13 V: approved; " \
        "asked by Kelvin's AI" in lines[0], text
    part = rt._collector().run(run, rt.gate.log.events())
    asked = [t for _, t in part.events if "on_abort asks" in t]
    assert "After plan push_the_gate_again stopped, its on_abort asks: run its whole sequence? 1. smu.output off → on, " \
           "then 2. smu.V 0 V → 13 V: approved (asked by Kelvin's AI)" in asked, asked
    assert not any("asks for" in t for t in asked), asked
    logged = [event_line(e) for e in rt.gate.log.events()
              if e.get("type") == "ask" and "its on_abort asks" in e["request"]]
    assert len(logged) == 1 and all("asks for" not in line and "→ 13 V" in line and "off → on" in line
                                    for line in logged), logged
    assert card_said("Send raw command?\n  - smu: OUTP ON") == ("Send raw command?", "smu: OUTP ON")


# ------------------------------------------------------------------ F076: a run's own card once, and unshown declines

def test_a_scripts_own_card_is_listed_once_and_a_decline_nobody_saw_says_so():
    """Alex: run_provenance of his script listed '20:00:39 its approval: Run script iv_gate_v2.py?' and then the same
    card again (it was asked in the run's first millisecond), and the drive changes declined as the run stopped, which
    nobody saw, as 'Approve drive change on smu?: declined ... asked by agent'."""
    from labharness import provenance
    own = {"type": "ask", "wall": "2026-12-22T20:00:39.925", "by": "agent", "answer": "approved",
           "request": "Run script iv_gate_v2.py?\n  - iv_gate_v2.py runs with this computer's Python"}
    unshown = {"type": "ask", "wall": "2026-12-22T20:00:40.196", "by": "agent", "answer": "declined", "unshown": True,
               "note": "the script's run is stopping (raw 'SOUR:VOLT 9' → declined: smu.V stays 0 V)",
               "request": "Approve drive change on smu?\n  - smu.V 0 V → 8 V; ramp 0.5 V/s (~16 s)"}
    meta = {"plan": "iv_gate_v2.py", "script": "C:/lab/iv_gate_v2.py", "started": "2026-12-22T20:00:39.925",
            "finished": "2026-12-22T20:00:40.434"}
    lines = provenance._run_events(meta, {}, [own, unshown])
    assert lines == ["20:00:39 its approval: Run script iv_gate_v2.py?: approved; asked by Kelvin's AI",
                     "20:00:40 Approve drive change on smu? smu.V 0 V → 8 V: declined, never shown to anyone (the "
                     "script's run is stopping (raw 'SOUR:VOLT 9' → declined: smu.V stays 0 V)); asked by "
                     "Kelvin's AI"], lines


def test_the_gate_records_a_decline_it_never_showed():
    """The gate's side of Alex's case: a card declined as the script's run stopped, or as a Stop landed, is logged
    unshown; a person's own no is not."""
    from labharness import SafetyGate, ScriptedApprover
    from labharness.gate import ApprovalRequest
    from labharness.scriptrun import _Declines
    from simlab import build_virtual_lab
    gate = SafetyGate(build_virtual_lab(seed=1), ScriptedApprover([False]))
    assert not gate.ask(ApprovalRequest("Approve drive change on smu?", ["smu.V 0 V → 1 V"]))
    gate.approver = _Declines("the script's run is stopping")
    assert not gate.ask(ApprovalRequest("Approve drive change on smu?", ["smu.V 0 V → 2 V"]))
    with gate.work_since(gate.stop_generation):
        gate.request_abort()
        assert not gate.ask(ApprovalRequest("Approve drive change on smu?", ["smu.V 0 V → 3 V"]))
    asks = [e for e in gate.log.events() if e.get("type") == "ask"]
    assert [bool(e.get("unshown")) for e in asks] == [False, True, True], asks


# ------------------------------------------------------------------ F080: who asked for a queue a person started

def test_a_queue_a_person_started_is_asked_by_them(rt):
    """Jordan: his run, started with Run in the portal, had in its report 'Run the queue: 1 scan, ~4 s: approved by a
    person (portal) at 19:51:32 (asked by agent)', beside 'started by human (portal)'."""
    rt.auto_report = "off"
    assert rt.queue_add("plan: my first IV\nsweep: {smu.V: {from: 0, to: 0.5, step: 0.25}}\nmeasure: [smu.I]\n"
                        ).startswith("added")
    assert rt.queue_start(by="human (portal)").startswith("queue started")
    rt._queue_thread.join(120)
    run = rt.queue.items[-1].run_id
    part = rt._collector().run(run, rt.gate.log.events())
    asked = [text for _, text in part.events if text.startswith("Run the queue")]
    assert asked and asked[0].endswith("(asked by a person (portal))"), part.events
    assert "asked by a person (portal)" in rt.run_provenance(run)


# ------------------------------------------------------------------ F034, F065: a refused change in the day's records

def test_an_interlock_refusal_is_in_the_days_record_and_a_reports_lab_log(rt):
    """Adeyemi: set_value tc.setpoint 15 K with magnet.B at 0.5 T was refused by the interlock; export_eln {day:
    today} and make_report {day: today} went from 19:50:57 to 19:51:13 without it, though refused plans are kept."""
    from pathlib import Path
    from labharness import eln
    assert "approved" in rt.set("magnet", "B", 0.5)
    refused = rt.set("tc", "setpoint", 15)
    assert refused.startswith("refused: interlock"), refused
    assert rt.get("smu", "nothing").startswith("refused")   # a read of a name mistyped is no refusal to keep
    said = rt.run("plan: iv\nsweep: {smu.V: {from: 0, to: 0.5, step: 0.25}}\nmeasure: [smu.I]\n")
    text = Path(eln.export(rt, day="today")["path"]).read_text(encoding="utf-8")
    kept = [line for line in text.splitlines() if "refused" in line]
    assert len(kept) == 1 and kept[0].endswith("Kelvin's AI: " + refused), kept
    log = rt._collector().report([run_id(said)]).log
    assert [text for _, text in log if "refused" in text] == ["Kelvin's AI: " + refused], log


def test_the_notebooks_day_record_has_a_refused_change_as_the_eln_does(rt, tmp_path):
    """Review: Adeyemi's tc.setpoint 15 K, refused by the interlock, was in export_eln's day record, but the Analysis
    pane's Notebook for that day, whose download is that record, still went from 19:50:57 to 19:51:13 without it."""
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient
    from labharness.web.app import create_app
    from labharness.web.settings import Settings
    from labharness.web.store import ChatStore
    settings = Settings(tmp_path / "settings.json")
    client = TestClient(create_app(rt, settings, ChatStore(tmp_path / "chats"), hosts=["testserver"]))
    assert "approved" in rt.set("magnet", "B", 0.5)
    refused = rt.set("tc", "setpoint", 15)
    assert refused.startswith("refused: interlock"), refused
    day = client.get("/api/notebook", headers={"X-Kelvin-Token": settings.access_key}).json()
    assert any(line.endswith("Kelvin's AI: " + refused) for line in day["record"]), day["record"]


def test_a_set_to_a_name_mistyped_or_a_value_of_the_wrong_kind_is_no_refusal_to_keep(rt):
    """Review: set smu.Vg 1 and smu.nplc 'fast' landed in the ELN day record ("agent: refused: virtual/source-meter
    has no parameter 'Vg' ...", "agent: refused: nplc needs a number in PLC, got 'fast'"), though the same name
    mistyped in a read is left out; the day record keeps what the safety gate refused."""
    from pathlib import Path
    from labharness import eln
    slips = [rt.set("smu", "Vg", 1), rt.set("smu", "nplc", "fast"), rt.set("smu", "I", 1)]
    assert all(s.startswith("refused") for s in slips), slips
    assert "approved" in rt.set("magnet", "B", 0.5)
    refused = rt.set("tc", "setpoint", 15)
    said = rt.run("plan: iv\nsweep: {smu.V: {from: 0, to: 0.5, step: 0.25}}\nmeasure: [smu.I]\n")
    text = Path(eln.export(rt, day="today")["path"]).read_text(encoding="utf-8")
    kept = [line for line in text.splitlines() if "refused" in line]
    assert len(kept) == 1 and kept[0].endswith("Kelvin's AI: " + refused), kept
    log = rt._collector().report([run_id(said)]).log
    assert [text for _, text in log if "refused" in text] == ["Kelvin's AI: " + refused], log


# ------------------------------------------------------------------ F092: a number as the report prints it

def test_a_notebook_entry_may_cite_a_result_as_its_report_prints_it():
    """Adeyemi: 'R about 950 GΩ' was 'not found' for her gate sweep, whose report prints 'resistance (1/slope) 950
    ± 80 GΩ' (the record holds 952 ± 82 GΩ)."""
    from labharness import numbercheck
    from labharness.reports.numbers import result
    res = {"name": "resistance (1/slope)", "value": "952 ± 82 GΩ", "num": 952.1e9, "err": 82.4e9, "unit": "Ω"}
    assert result(res) == "950 ± 80 GΩ"
    r = numbercheck.check("R about 950 GΩ, 952 GΩ; not 960 GΩ nor 1000 GΩ", [{"series": [{"results": [res]}]}])
    assert r["missing"] == ["960 GΩ", "1000 GΩ"], r
    fit = {"values": [952.3e9], "errors": [82.4e9], "units": ["Ω"]}   # a kept fit's, as its table shows it
    assert numbercheck.check("R 950 GΩ", [fit])["missing"] == []
    assert numbercheck.check("R 950 GΩ", [dict(fit, errors=[0.0])])["missing"] == ["950 GΩ"]
    assert numbercheck.check("1500 K", [{"T": 1523.0}])["missing"] == ["1500 K"]   # a bare value still as written


# ------------------------------------------------------------------ F134: who approved what, in a few lines

def test_activity_keeps_a_sweeps_steps_one_line_unless_settings_alone_are_asked(rt):
    """Adeyemi: activity with kinds 'approvals,stops,lab,people,settings' gave 118 events, most of them a gate
    sweep's steps ('plan:gate_sweep_D7: smu.V 50 mV → 100 mV, 1 s (plan approval)'), around who approved what."""
    assert "done" in rt.run("plan: gate\nsweep: {smu.V: {from: 0, to: 0.5, step: 0.1}}\nmeasure: [smu.I]\n")
    mixed = rt.activity(since="today", kinds="approvals,stops,lab,people,settings")
    # whose steps, as the Lab panel says them: "plan gate", never the record's "plan:gate" (0.3.63)
    steps = [line for line in mixed.splitlines() if "smu.V" in line and "→" in line and "plan gate:" in line]
    assert len(steps) == 1 and "smu.V 0 V → 500 mV, 6 values" in steps[0], mixed
    assert any("Run plan gate:" in line and "approved; asked by Kelvin's AI" in line
               for line in mixed.splitlines()), mixed
    every = rt.activity(since="today", kinds="settings")
    assert len([line for line in every.splitlines() if "plan gate: smu.V" in line and "→" in line]) == 5, every
