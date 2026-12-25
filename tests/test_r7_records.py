"""0.3.64, records IV: every condition a report, a page header, run_provenance or a comparison across runs states
comes from the run's own record, by one rule (reports.conditions.condition): swept is its range; a read-back the run
held and that stayed within tolerance is "held at" its measured mean; one that moved "drifted"; a set point not applied
(a heater off, Bring to safe's 0 K) or none is "free (A → B)". Only what a run held fixed is compared across runs.
A truth corpus of synthetic records first, then round 6's journeys (each docstring names its persona and item)."""
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from labharness.reports import conditions as C

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def vlab():
    from simlab import build_virtual_lab
    return build_virtual_lab(seed=1)


def record(plan, rows=(), start=None, end=None, held=None, setup=None):
    """A run's record as rundata.load gives it: its meta, plan, rows and snapshots."""
    import yaml
    parsed = yaml.safe_load(plan) or {}
    meta = {"held": held or {}, "setup": setup if setup is not None else dict(parsed.get("setup") or {})}
    return SimpleNamespace(meta=meta, plan_text=plan, rows=list(rows), snapshots={"start": start or {},
                                                                                     "end": end or {}})


def ramp(key, a, b, n=10, **other):
    return [dict({key: a + (b - a) * i / (n - 1)}, **other) for i in range(n)]


BASE = {"tc": {"setpoint": 0.0, "T_sample": 1.6, "heater_range": "off"}, "magnet": {"B": 0.0, "B_actual": 0.0},
        "smu": {"V": 0.0, "output": False}, "vna": {"power": -30.0}, "stage": {"position": 24.749}}


def snap(**over):
    out = {k: dict(v) for k, v in BASE.items()}
    for key, v in over.items():
        inst, param = key.split("__")
        out[inst][param] = v
    return out


# (name, plan, rows, start, end, held, key, how, must, never): the truth of each case
CASES = [
    ("held stable", "plan: a\nsetup: {tc.heater_range: medium, tc.setpoint: 2}\nsweep: {smu.V: {from: 0, to: 1, "
     "step: 0.5}}\nmeasure: [tc.T_sample]\n", ramp("tc.T_sample", 1.9999, 2.0001), snap(tc__T_sample=1.996),
     snap(), {"tc.setpoint": "2 K", "tc.T_sample": "1.996 K"}, "tc.T_sample", C.HELD, "held at 2 K", "1.996"),
    ("set, heater off", "plan: b\nsetup: {tc.setpoint: 20.04}\nsweep: {smu.V: {from: 0, to: 1, step: 0.5}}\n"
     "measure: [tc.T_sample]\n", ramp("tc.T_sample", 20.57, 1.98), snap(tc__T_sample=20.57), snap(),
     {"tc.setpoint": "20.04 K"}, "tc.setpoint", C.FREE, "free (20.57 K → 1.98 K)", "held"),
    ("held but drifting", "plan: c\nsetup: {tc.heater_range: medium, tc.setpoint: 2}\nsweep: {mw.frequency: "
     "{from: 2.8e9, to: 2.9e9, step: 5e7}}\nmeasure: [tc.T_sample]\n", ramp("tc.T_sample", 1.806, 1.999),
     snap(tc__T_sample=1.763), snap(), {"tc.T_sample": "1.763 K"}, "tc.T_sample", C.DRIFTED,
     "drifted 1.806 K → 1.999 K", "1.763"),
    ("bring to safe before", "plan: d\nsweep: {mw.frequency: {from: 2.8e9, to: 2.9e9, step: 5e7}}\n"
     "measure: [counter.rate]\n", [], snap(tc__T_sample=13.0), snap(tc__T_sample=2.0), {"tc.T_sample": "13 K"},
     "tc.T_sample", C.FREE, "free (13 K → 2 K)", "held"),
    ("free at base, steady", "plan: e\nsweep: {lockin.frequency: {values: [10, 20]}}\nmeasure: [tc.T_sample]\n",
     ramp("tc.T_sample", 1.602, 1.602), snap(tc__T_sample=1.602), snap(), {"tc.T_sample": "1.602 K"},
     "tc.T_sample", C.FREE, "free at 1.602 K", "held"),
    ("swept power", "plan: f\nsweep: {vna.power: {from: -80, to: -20, step: 10}}\nmeasure: [vna.S21]\n",
     ramp("vna.power", -80, -20, 7), snap(vna__power=-40.0), snap(), {}, "vna.power", C.SWEPT,
     "swept -80 dBm to -20 dBm", "-40 dBm"),
    ("sets: position", "plan: g\nsweep: {lockin.frequency: {values: [10, 20]}}\nsets: {stage.position: '22.2 + "
     "lockin.frequency / 10'}\nmeasure: [lockin.X]\n", ramp("stage.position", 22.2, 24.0), snap(), snap(), {},
     "stage.position", C.SWEPT, "swept", "24.749"),
    ("ramp field", "plan: h\nsweep: {magnet.B: {ramp: [{to: 2, rate: 0.5}]}}\nmeasure: [lockin.X]\n",
     ramp("magnet.B_actual", 0, 2), snap(), snap(), {}, "magnet.B_actual", C.SWEPT, "swept", "held"),
    ("held field at zero", "plan: i\nsweep: {smu.V: {from: 0, to: 1, step: 0.5}}\nmeasure: [smu.I]\n", [],
     snap(), snap(), {"magnet.B_actual": "0 T"}, "magnet.B_actual", C.HELD, "held at 0 T", "free"),
    ("field still ramping down", "plan: j\nsweep: {smu.V: {from: 0, to: 1, step: 0.5}}\nmeasure: [smu.I]\n", [],
     snap(magnet__B_actual=0.48), snap(magnet__B_actual=0.406), {"magnet.B_actual": "480 mT"}, "magnet.B_actual",
     C.DRIFTED, "drifted", "held"),
    ("gate applied", "plan: k\nsetup: {smu.output: on, smu.V: 1.5}\nsweep: {lockin.frequency: {values: [10, 20]}}\n"
     "measure: [lockin.X]\n", [], snap(), snap(), {"smu.V": "1.5 V"}, "smu.V", C.SET, "smu.V 1.5 V", "held"),
    ("held, not measured", "plan: l\nsetup: {tc.heater_range: medium, tc.setpoint: 4}\nsweep: {smu.V: {from: 0, "
     "to: 1, step: 0.5}}\nmeasure: [smu.I]\n", [], snap(tc__setpoint=4.0, tc__heater_range="medium",
                                                       tc__T_sample=4.001),
     snap(tc__T_sample=3.999), {"tc.setpoint": "4 K", "tc.T_sample": "4.001 K"}, "tc.T_sample", C.HELD,
     "held at 4 K", "free"),
]


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_truth_corpus_one_condition_rule(vlab, case):
    """Each synthetic run's condition is its known truth, and the rule's invariants hold: 'held' only where it held
    (and its value among what it measured), only held and set conditions fixed, what it swept by its range."""
    name, plan, rows, start, end, held, key, how, must, never = case
    rec = record(plan, rows, start, end, held)
    got = {c.key: c for c in C.of_record(rec, vlab)}
    reading = C._subject(vlab, key)[0]
    assert reading in got, (name, got)
    c = got[reading]
    assert c.how == how and must in c.text and never not in c.text, (name, c)
    assert ("held" in c.text) == (c.how == C.HELD), c
    assert c.fixed == (c.how in (C.HELD, C.SET))
    if c.how == C.HELD and rows:
        vals = [r[reading] for r in rows]
        assert min(vals) - 1e-9 <= c.value <= max(vals) + 1e-9
    # the headers' choice never states what it swept
    assert all(s.how != C.SWEPT for s in C.sample_conditions(list(got.values())))


def test_gate_output_off_is_no_condition(vlab):
    rec = record("plan: m\nsetup: {smu.V: 1.5}\nsweep: {lockin.frequency: {values: [10, 20]}}\nmeasure: "
                 "[lockin.X]\n", [], snap(), snap(), {"smu.V": "1.5 V"})
    assert all(c.key != "smu.V" for c in C.of_record(rec, vlab))


def test_runs_are_compared_only_by_what_each_held(vlab):
    """fixed_state: a swept setting (where the stage was before its sets: sweep), a set point not applied (Bring to
    safe's 0 K) and a temperature nothing held are no condition to compare runs by; a held one is its mean."""
    state = {"stage.position": (24.749, "24.749 mm", "mm", True, 0.0), "tc.setpoint": (0.0, "0 K", "K", True, 0.0),
             "tc.T_sample": (13.0, "13 K", "K", False, 0.05), "mw.power": (-6.0, "-6 dBm", "dBm", True, 0.0)}
    plan = {"sweep": {"lockin.frequency": {"values": [10, 20]}}, "sets": {"stage.position": "x"}}
    rec = record("plan: n\nsweep: {lockin.frequency: {values: [10, 20]}}\nsets: {stage.position: x}\n"
                 "measure: [counter.rate]\n", [], snap(tc__T_sample=13.0), snap(tc__T_sample=2.0),
                 {"tc.T_sample": "13 K"})
    got = C.fixed_state(state, C.of_record(rec, vlab), plan, vlab)
    assert set(got) == {"mw.power"}, got
    rec = record("plan: o\nsetup: {tc.heater_range: medium, tc.setpoint: 2}\nsweep: {smu.V: {from: 0, to: 1, "
                 "step: 0.5}}\nmeasure: [tc.T_sample]\n", ramp("tc.T_sample", 1.9999, 2.0001),
                 snap(tc__T_sample=1.996), snap(), {"tc.setpoint": "2 K", "tc.T_sample": "1.996 K"})
    state = {"tc.setpoint": (2.0, "2 K", "K", True, 0.0), "tc.T_sample": (1.996, "1.996 K", "K", False, 0.05)}
    got = C.fixed_state(state, C.of_record(rec, vlab), {"sweep": {"smu.V": {}}}, vlab)
    assert abs(got["tc.T_sample"][0] - 2.0) < 1e-6 and got["tc.T_sample"][1] == "2 K", got


# ------------------------------------------------------------------ journeys on the simulated lab

def lab(tmp_path):
    pytest.importorskip("numpy")
    pytest.importorskip("h5py")
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 80), tmp_path / "data")
    rt.auto_report = "off"
    return rt


def ran(rt, plan):
    out = rt.run(plan)
    m = re.search(r"run (\d{8}-\d{6}-[\w.-]+) (done|stopped|aborted)", out)
    assert m, out
    return m.group(1)


def pdf_of(rt, out):
    from test_r5_reports import pdf_text
    m = re.search(r"report: (\S+\.pdf)", out)
    assert m, out
    return " ".join(pdf_text(rt.report_path(m.group(1))).split())


def test_w047_w026_a_set_point_not_applied_is_free_in_every_record(tmp_path):
    """Sam (W047): 'held setpoint 20.04 K' on a run whose heater was off while the sample cooled; Erik (W026): 'held
    tc.T_sample 1.763 K', below every value the run measured. The report's header, its result's conditions and
    run_provenance say the temperature was free, from what the run measured, and never held at the set point."""
    rt = lab(tmp_path)
    try:
        rt.set("tc", "heater_range", "medium")
        rt.set("tc", "setpoint", 12)
        rt.lab.clock.sleep(600) if hasattr(rt.lab.clock, "sleep") else None
        rt.set("tc", "heater_range", "off")
        rt.set("tc", "setpoint", 20.04)   # set, never applied: the heater is off
        run = ran(rt, "plan: gate_leak_test\nsweep: {lockin.frequency: {values: [10, 20, 30, 40, 50, 60]}}\n"
                      "settle: 20\nmeasure: [tc.T_sample, lockin.X]\n")
        part = rt._collector().run(run, [])
        said = part.result.conditions
        assert "setpoint 20.04 K" not in said and "held" not in said.split("B_actual")[0], said
        assert "tc.T_sample free" in said, said
        prov = rt.run_provenance(run)
        held = next((line for line in prov.splitlines() if line.startswith("held while it measured")), "")
        assert "T_sample" not in held and "tc.setpoint" not in held, prov
        assert "not held: tc.T_sample free" in prov, prov
        text = pdf_of(rt, rt.make_report(runs=[run], title="leak"))
        assert "held tc.setpoint" not in text and "T_sample free" in text, text[:1500]
        # describe_run, which the AI reads and repeats, says it by the same rule (verifier of 0.3.64)
        card = rt.describe_run(run).split("plan as run:")[0]
        held = card.split("held:", 1)[1].split("not held:")[0] if "\nheld:" in card else ""
        assert "20.04" not in held and "T_sample" not in held, card
        assert "not held:" in card and "tc.T_sample free" in card, card
        # the ELN heads them as conditions, never 'Held:' before a free temperature
        from labharness.eln import run_markdown
        md = "\n".join(run_markdown(part, [], {}))
        assert "Held:" not in md and "Conditions: " in md and "T_sample free" in md, md
    finally:
        rt.close_instruments(5)


def test_w010_runs_held_at_a_temperature_are_told_by_its_measured_mean(tmp_path):
    """Tomás (W010): his T series was labelled by each run's start reading (1.996 K for a run whose T_sample averaged
    1.99992 K). Runs held at 2 K and 4 K are said 'held at' their measured mean and told apart by it."""
    rt = lab(tmp_path)
    try:
        plan = ("plan: MR_T\nsetup: {tc.heater_range: medium, tc.setpoint: %g}\nsweep: {lockin.frequency: {values: "
                "[10, 20, 30]}}\nsettle: 1\nmeasure: [lockin.X, tc.T_sample]\n")
        runs = [ran(rt, plan % 2), ran(rt, plan % 4)]
        c = rt._collector()
        parts = [c.run(r, []) for r in runs]
        from labharness import rundata
        spec = rt.lab.resolve("tc.T_sample")[1]
        for r, p, t in zip(runs, parts, (2, 4)):
            vals = [row["tc.T_sample"] for row in rundata.load(rt._run_dir(r)).rows]
            mean = sum(vals) / len(vals)
            assert abs(mean - t) < 0.05
            assert "tc.T_sample held at %s" % spec.show(mean) in p.result.conditions, (p.result.conditions, mean)
            assert "tc.T_sample" not in p.state or abs(p.state["tc.T_sample"][0] - mean) < 1e-9, p.state
    finally:
        rt.close_instruments(5)


def test_w045_a_guard_trip_is_the_labs_guard_never_kelvins_ai():
    """Sam (W045): 'Kelvin's AI: smu.V tripped at 12.05 V' in the report and the digest; the lab's guard tripped."""
    from labharness.agent.runtime import event_line
    line = event_line({"type": "trip", "by": "agent", "wall": "2026-12-24T13:15:46.000",
                       "message": "smu.V tripped at 12.05 V: |smu.I| = 10.01 nA > 1 nA; back to 0 V; output off"})
    assert "Kelvin's AI" not in line and line.startswith("13:15:46 the lab's guard: smu.V tripped"), line


def test_w071_a_headline_pair_never_mixes_two_fits():
    """Elena (W071): '969.5 ± 0.6 -> 969 ± 2 Ω Rc, kept fit “petrova_lorentz_bg”, over tc' paired two different
    kept fits as a change with tc. A pair of two fits is no key number; one fit's pair still is."""
    from labharness.reports.result import Finding, Story, measurement
    a = Finding("Rc", "969.5 ± 0.6 Ω", 969.5, 0.6, "Ω", source="kept", reading="lockin.X", label="kept fit",
                fit="petrova_lorentz_bg")
    b = Finding("Rc", "969 ± 2 Ω", 969.0, 2.0, "Ω", source="kept", reading="lockin.X", label="kept fit",
                fit="petrova_lorentz_bg_fine")
    story = Story("lockin.tc", "s", ["r1", "r2"], ["p1", "p2"], [(0.1, "100 ms"), (0.3, "300 ms")], [("Rc", [a, b])])
    assert story.tile(measurement(a)) is None
    story.rows = [("Rc", [a, Finding(**dict(b.__dict__, fit="petrova_lorentz_bg"))])]
    assert story.tile(measurement(a)) is not None


def test_w002_a_folders_reports_are_all_counted(tmp_path):
    """Jordan (W002): '2 runs and 0 reports in this folder' beside four queue report files and each run's own."""
    from labharness.agent.runtime import count_reports
    d = tmp_path / "data"
    (d / "reports" / "queues").mkdir(parents=True)
    for n in ("a.pdf", "a.pptx", "b.pdf", "b.pptx"):
        (d / "reports" / "queues" / n).write_bytes(b"x")
    for r in ("r1", "r2"):
        (d / "runs" / r).mkdir(parents=True)
        (d / "runs" / r / "report.pdf").write_bytes(b"x")
    assert count_reports(d) == 4


def test_w018_the_version_stamp_is_the_packages_own():
    """Prof. Adeyemi (W018): a run's stamp named 0.3.62 in a 0.3.63 session. The stamp is labharness._version, and
    the package's metadata says the same version."""
    from labharness import __version__
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^version = "([^"]+)"', text, re.M).group(1) == __version__


def test_w037_w070_an_import_without_a_date_is_measured_unknown():
    """Kenji (W037), Elena (W070): 'Measured: Dec 24 2026, 13:06', an import's own time, for data with no date."""
    from labharness.reports.collect import when_measured, when_said
    blind = {"started": "2026-12-24T13:06:00", "imported": True}
    assert when_measured(blind) == "" and when_said(blind).startswith("not known (imported")


def test_w001_w006_a_declined_card_of_a_scan_that_never_ran_is_in_no_later_runs_record(tmp_path):
    """Jordan (W001, W006, F003, F013): the queue card he declined for a gate sweep that never ran was listed under
    the Approvals and alarms of the two runs he queued after it. Only a run's own cards are in its record."""
    from labharness.provenance import run_cards
    declined = {"type": "ask", "wall": "2026-12-24T12:54:00.052", "request": "Run the queue: 1 scan, ~4 s",
                "answer": "declined"}
    events = [declined, {"type": "queue_start", "wall": "2026-12-24T12:55:09.960"},
              {"type": "run_start", "wall": "2026-12-24T12:55:10.095", "run": "r1"}]
    meta = {"run_id": "r1", "started": "2026-12-24T12:55:10.028", "queue": {"item": "x", "position": 1}}
    assert run_cards(meta, "watch fridge", events) == (None, None)


def test_a_setting_read_before_its_setup_is_no_condition(vlab):
    """Priya (verifier of 0.3.64): two runs whose setups set vna.f_center and f_span were told apart by vna.f_start
    as read before the setup (3.99 GHz, then 3.997 GHz). A setting the setup changed through another one, read at the
    start, is neither a condition nor what runs are told apart by."""
    start = snap(vna__f_start=3.99e9, vna__f_center=4e9, vna__f_span=2e7)
    end = snap(vna__f_start=3.997e9, vna__f_center=4e9, vna__f_span=6e6)
    setup = {"vna.f_center": 4e9, "vna.f_span": 6e6}
    assert "vna.f_start" in C.predates_setup(start, end, setup)
    assert "vna.power" not in C.predates_setup(start, end, setup)
    rec = record("plan: p\nsetup: {vna.f_center: 4.0e9, vna.f_span: 6.0e6}\nsweep: {vna.power: {from: -80, to: -20, "
                 "step: 10}}\nmeasure: [vna.S21]\n", [], start, end, {"vna.f_start": "3.99 GHz"}, setup)
    assert all(c.key != "vna.f_start" for c in C.of_record(rec, vlab))
    state = {"vna.f_start": (3.99e9, "3.99 GHz", "Hz", True, 0.0), "vna.f_center": (4e9, "4 GHz", "Hz", True, 0.0),
             "tc.T_sample": (1.6, "1.6 K", "K", False, 0.05)}
    got = C.fixed_state(state, C.of_record(rec, vlab), {"sweep": {"vna.power": {}}}, vlab,
                        C.predates_setup(start, end, setup))
    assert set(got) == {"vna.f_center"}, got


def _mr_runs(rt, at):
    plan = ("plan: MRg_%s\nsetup: {tc.heater_range: medium, tc.setpoint: %g, smu.output: on, smu.V: %g, "
            "lockin.amplitude: 0.1}\nsweep: {magnet.B: {from: -1, to: 1, step: 0.2}}\nsettle: 1\n"
            "measure: [lockin.X, tc.T_sample]\n")
    return [ran(rt, plan % (name, t, v)) for name, t, v in at]


def test_tomas_runs_at_another_gate_are_labelled_and_never_one_trend(tmp_path):
    """Tomás (blocker, W014; verifier of 0.3.64): MRg_2K and MRg_4K at smu.V 0 V and MRg_9K at 2 V made one T trend
    ('20.0 -> 26.0 % change ... over T_sample 2 K to 9 K (3 runs)'), the 9 K run labelled '(T_sample 9 K)' alone.
    Runs that differ in a gate their plans set are labelled by it, and a trend is drawn only among runs set alike."""
    from labharness.reports.result import across, tell_apart
    rt = lab(tmp_path)
    try:
        runs = _mr_runs(rt, (("2K", 2, 0), ("4K", 4, 0), ("9K", 9, 2)))
        c = rt._collector()
        parts = [c.run(r, []) for r in runs]
        labels = tell_apart(parts)
        assert "smu.V 2 V" in labels[runs[2]] and "smu.V 0 V" in labels[runs[0]], labels
        stories = across(parts)
        assert stories, labels
        for story in stories:
            assert runs[2] not in story.runs or len(story.runs) == 1, (story.runs, story.span)
            assert story.within == "smu.V 0 V" and "smu.V 0 V" in story.span, story.span
            # a feature's position all within its error of 0 (the field of the minimum) is no trend (W009)
            assert not any(name.startswith("at ") for name, _ in story.rows), story.rows
        text = pdf_of(rt, rt.make_report(runs=runs, title="gate and T"))
        assert "to 9 K (3 runs)" not in text and "smu.V 2 V" in text, text[:2000]
    finally:
        rt.close_instruments(5)


def test_erik_runs_of_two_protocols_are_told_apart_by_it(tmp_path):
    """Erik (W022): cw_odmr_m12 (pg.protocol cw, -12 dBm) and podmr_m6 (pulsed_odmr, -6 dBm) were labelled by power
    alone, so their width difference read as a power effect. Both settings label them and no trend joins them."""
    from labharness.reports.result import across, tell_apart
    rt = lab(tmp_path)
    try:
        plan = ("plan: %s\nsetup: {pg.protocol: %s, mw.power: %g}\nsweep: {mw.frequency: {from: 2.86e9, to: 2.88e9, "
                "step: 4e6}}\nmeasure: [counter.rate]\n")
        runs = [ran(rt, plan % ("cw_odmr_m12", "cw", -12)), ran(rt, plan % ("podmr_m6", "pulsed_odmr", -6))]
        c = rt._collector()
        parts = [c.run(r, []) for r in runs]
        labels = tell_apart(parts)
        assert "protocol cw" in labels[runs[0]] and "protocol pulsed_odmr" in labels[runs[1]], labels
        assert "-12 dBm" in labels[runs[0]], labels
        assert not across(parts), [s.span for s in across(parts)]
    finally:
        rt.close_instruments(5)
