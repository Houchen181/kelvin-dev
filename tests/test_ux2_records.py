"""What ten simulated researchers found in Kelvin 0.3.59's records (2026-12-22, second round), kept fixed: what a run's
record, run_provenance, describe_run, reports, the ELN export, the event log and notebook entries say of the
conditions a run ran under and the approvals it had."""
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
    part = rt._collector().run(run, [])
    assert any("magnet.B_actual moved" in i for i in part.issues) and "no problems found" not in part.assessment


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
    start = {"tc": {"setpoint": 1.6, "T_sample": 1.6}, "magnet": {"B": 0.0, "B_actual": 0.0}}
    measuring = {"tc": {"setpoint": 10.0, "T_sample": 1.6}, "magnet": {"B": 0.0, "B_actual": 0.0}}
    held = engine.held(plan, measuring, start)
    assert "tc.T_sample" not in held and "magnet.B_actual" in held and "tc.setpoint" in held, held
    end = {"tc": {"setpoint": 10.0, "T_sample": 10.0}, "magnet": {"B": 0.0, "B_actual": 0.0004}}
    assert engine.drifted(plan, held, start, end, False) == {}   # within magnet.B's 1 mT
    end["magnet"]["B_actual"] = 0.002
    assert engine.drifted(plan, held, start, end, False) == {"magnet.B_actual": "0 T → 2 mT"}
    after = load_plan("plan: f\nsweep: {smu.V: {from: 0, to: 1, step: 1}}\nmeasure: [smu.I]\nafter: {magnet.B: 0}\n")
    assert engine.drifted(after, held, start, end, False) == {}   # its after: may have moved it
