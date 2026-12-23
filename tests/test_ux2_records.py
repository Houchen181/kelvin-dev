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
