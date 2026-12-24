"""What simulated researchers found in Kelvin's reports (2026-12-22, second round), kept fixed: which numbers head a
report, which plots a page limit keeps, what's next, the header's dates, a ramp's points, a queue's report, a device's
protection, settings as they were set and a pulse sequence's timing."""
import re
import zlib

import pytest

from labharness.reports.chart import Chart, Series, Table
from labharness.reports.model import Report, RunPart

Q = ["Quantity", "Value"]


def pdf_pages(path):
    """The text drawn on each page."""
    out = []
    for m in re.finditer(rb"stream\n(.*?)\nendstream", path.read_bytes(), re.S):
        try:
            ops = zlib.decompress(m.group(1))
        except zlib.error:
            continue
        found = [s.decode("cp1252") for s in re.findall(rb"\(((?:\\.|[^\\)])*)\) Tj", ops)]
        out.append(" ".join(s.replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\") for s in found))
    return out


def pptx_slides(path):
    """The text of each slide, a line a paragraph."""
    import zipfile
    with zipfile.ZipFile(path) as z:
        names = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                       key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
        return ["\n".join("".join(re.findall(r"<a:t>(.*?)</a:t>", p, re.S))
                          for p in re.findall(r"<a:p>(.*?)</a:p>", z.read(n).decode("utf-8"), re.S)) for n in names]


def part(plan, tables, issues=(), guards=(), charts=1, status="done", next_="", assessment="", used=("lockin",),
         when="Dec 22 2026, 19:50", at="2026-12-22T19:50:00"):
    """A run as reports see it: each chart a peak with its fit, 21 points."""
    xs = [i * 0.1 for i in range(21)]
    ys = [1.0 / (1 + (x - 1.0) ** 2 / 0.04) for x in xs]
    made = [Chart("lockin.X" if k == 0 else "lockin.R%d" % k, "smu.V", "V", "V",
                  [Series("lockin.X", xs, ys), Series("fit", xs, ys, fit=True)], "Dashed: lorentzian fit to lockin.X.")
            for k in range(charts)]
    run = RunPart(run_id="20261222-1950%02d-%s" % (len(plan), plan), plan=plan, status=status, when=when,
                  duration="9 s", points="21 of 21", operator="agent", charts=made, results=list(tables),
                  issues=list(issues), guards=list(guards), next=next_, used=list(used),
                  assessment=assessment or "lockin.X of %s, as found." % plan)
    run.at = at
    return run


def fit_table(rows, title, r2):
    t = Table(Q, rows, title)
    t.r2 = r2
    return t


PEAK = Table(Q, [["center", "2.870 GHz"], ["FWHM", "10.9 ± 0.8 MHz"]], "counter.contrast vs mw.frequency (dip)")
STEADY = Table(Q, [["mean", "200100 counts/s"], ["noise (rms)", "1406 counts/s"]],
               "counter.rate vs mw.frequency (steady)")


# ------------------------------------------------------------------ which numbers head a report

def test_a_reports_headline_leads_with_the_lines_found_not_a_failed_runs_level_or_a_guard():
    """Erik's two-page report headed '200100 counts/s mean, cw_odmr_survey', the survey that found nothing, before the
    ODMR line; Mei's '1.001 ± 0.003 pA/V slope, dirac_sweep', the gate leakage of her dead zero-excitation sweep, and
    its runs table gave that slope as the dead sweep's key result (2026-12-22)."""
    from labharness.reports.pdf import _key_result, key_numbers
    survey = part("cw_odmr_survey", [STEADY])
    zoom = part("cw_odmr_zoom", [PEAK])
    rabi = part("rabi_0dBm", [Table(Q, [["frequency", "5.45 ± 0.04 MHz"]], "counter.contrast vs pg.tau (oscillation)")])
    # the survey that found nothing (steady against the frequency it swept) heads nothing at all (0.3.61)
    head = [v for v, _ in key_numbers([survey, zoom, rabi])]
    assert head[:2] == ["2.870 GHz", "5.45 ± 0.04 MHz"] and "200100 counts/s" not in head, head
    leak = Table(Q, [["slope", "1.001 ± 0.003 pA/V"]], "smu.I vs smu.V (linear)")
    dead = part("dirac_sweep", [Table(Q, [["mean", "-400 ± 600 pV"]], "lockin.X vs smu.V (flat)"), leak],
                guards=["smu.I"], assessment="lockin.X shows no signal above the noise (7.78 nV rms). Settle 0 s.")
    good = part("dirac_sweep", [Table(Q, [["center", "1.500 V"]], "lockin.X vs smu.V (peak)"), leak], guards=["smu.I"])
    head = key_numbers([dead, good])
    assert head[0] == ("1.500 V", "center, dirac_sweep") and all("pA/V" not in v for v, _ in head), head
    assert _key_result(dead) == "lockin.X shows no signal above the noise (7.78 nV rms)"
    assert _key_result(good) == "center 1.500 V"


def test_a_result_its_runs_issues_question_or_a_poor_fit_heads_no_report():
    """Adeyemi's report headed '1.500 V center, gate_sweep', the sweep with settle 0 s whose peak reached its edge;
    Kenji's '-49 ± 8 nV/mm slope', a quadrature's line at R² 0.12, and his stage's read-back slope, '149.9 µm/1',
    from a delay scan whose sets: drove the stage (2026-12-22)."""
    from labharness.reports.pdf import key_numbers
    flawed = part("gate_sweep", [Table(Q, [["center", "1.500 V"]], "lockin.X vs smu.V (peak)")],
                  issues=["settle 0 s is under 5 × lockin.tc (5 × 100 ms = 0.5 s): each reading still lags",
                          "lockin.X: the peak reaches the edge of the sweep; widen the range"])
    field = part("field_sweep", [Table(Q, [["change at magnet.B = 1 T", "27.0 %"]],
                                       "lockin.X vs magnet.B (quadratic)")])
    assert [v for v, _ in key_numbers([flawed, field])] == ["27.0 %"]   # a questioned run's: none (0.3.61)
    poor = fit_table([["slope", "-49 ± 8 nV/mm"]], "scan1.y vs stage_position (linear)", 0.12)
    peak = Table(Q, [["maximum", "11.7 µV"]], "scan1.x vs stage_position (non-monotonic)")
    assert key_numbers([part("pp_oldsetup", [poor, peak])])[0] == ("11.7 µV", "maximum, pp_oldsetup")
    # an issue about another reading, or an imported file's note, questions nothing else
    from labharness.reports.pdf import questioned
    assert questioned(flawed, "lockin.X") and not questioned(field, "lockin.X")
    odmr = part("zoom", [PEAK], issues=["counter.rate: a possible dip at mw.frequency = 2.87004 GHz",
                                        "scan1.csv: date and time, as seconds from 2019-03-14"], used=["counter"])
    assert not questioned(odmr, "counter.contrast")


STAGED = """plan: gate_at_5mm
setup: { stage.position: 5, lockin.amplitude: 0.01, smu.output: on }
sweep: { smu.V: {from: 0, to: 2, step: 0.25} }
measure: [lockin.X, stage.position_actual]
after: { smu.V: 0, smu.output: off, lockin.amplitude: 0 }"""


def test_a_read_back_of_what_a_plan_sets_is_left_out_of_its_key_numbers(tmp_path):
    """Kenji: a delay scan's sets: drove stage.position, and stage.position_actual's slope against the delay was the
    run's key result in the runs table and in the report's headline (2026-12-22)."""
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from labharness.reports.chart import picks
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 5), tmp_path / "data")
    plan = {"sweep": {"delay_ps": {"from": 0, "to": 5, "step": 1}}, "sets": {"stage.position": "25 + delay_ps / 6.67"},
            "setup": {"magnet.B": 0.5, "smu.V": 1}}
    assert sorted(rt._collector()._readbacks(plan)) == ["magnet.B_actual", "stage.position_actual"]
    pytest.importorskip("numpy")   # the run's results are its analysis'
    out = rt.run(STAGED)
    run_id = re.search(r"run (\d{8}-\d{6}-gate_at_5mm)", out).group(1)
    run = rt._collector().run(run_id, [])
    assert [q for _, _, q in picks(run.results, run.guards)] and \
        all(q != "stage.position_actual" for _, _, q in picks(run.results, run.guards)), run.results


DELAY = """plan: pp_delay
sweep: { delay_ps: {from: 0, to: 30, step: 3} }
sets: { stage.position: "25 + delay_ps / 6.67" }
measure: [lockin.X, stage.position_actual]"""


def test_the_digest_cites_a_run_as_its_reports_do_never_a_read_back(tmp_path):
    """Review: Kenji's delay scan, whose only result was its stage's read-back, had its assessment in the report's runs
    table, but the digest still cited '149.9 µm/1 slope, stage.position_actual' (2026-12-22)."""
    pytest.importorskip("numpy")   # the run's results are its analysis'
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from labharness.reports.pdf import _key_result
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 5), tmp_path / "data")
    run_id = re.search(r"run (\d{8}-\d{6}-pp_delay)", rt.run(DELAY)).group(1)
    cited = rt._cited_result({"run_id": run_id})
    assert not cited.endswith("slope, stage.position_actual"), cited   # its assessment, as the runs table gives it
    assert cited == _key_result(rt._collector().run(run_id, [])), cited


# ------------------------------------------------------------------ which plots a page limit keeps

def test_a_page_limit_fills_its_pages_with_the_plots_it_left_out(tmp_path):
    """Erik's two pages left rabi_0dBm and pulsed_odmr_pi92 without a plot 'for room' while page 2 held four lines of
    what's next; Tomás's two pages left four of his six runs without one, page 2 85 % blank (2026-12-22)."""
    from labharness.reports.pdf import write_pdf
    runs = [part(p, [Table(Q, [["center", "%d.000 V" % k], ["FWHM", "1.600 V"]], "lockin.X vs smu.V (peak)")],
                 assessment=("lockin.X has a peak at smu.V = %d.000 V (FWHM 1.600 V; lorentzian fit, R² 0.999). "
                             "All 21 points recorded; no problems found. " % k) * 3)
            for k, p in enumerate(["survey", "zoom", "rabi", "pulsed"], 1)]
    report = Report("NV bring-up", "4 runs", "Dec 22 2026", "Virtual Lab", True, ["Four measurements."], runs)
    path = tmp_path / "two.pdf"
    assert write_pdf(report, path, pages=2) <= 2
    assert report.left_out == [], report.left_out
    assert " ".join(pdf_pages(path)).count("lockin.X vs smu.V") >= 4


def test_a_shortened_report_plots_each_measurements_most_telling_run_and_says_which_runs_it_left_out(tmp_path):
    """Mei's one page plotted her dead zero-excitation dirac_sweep, not the good one that came later, said 'dirac_sweep
    ... have no plot here' beside a dirac_sweep plot, and still gave the dead run's 'No signal: raise the excitation'
    as what's next (2026-12-22)."""
    from labharness.reports.pdf import write_pdf
    dead = part("dirac_sweep", [Table(Q, [["mean", "-400 ± 600 pV"]], "lockin.X vs smu.V (flat)"),
                                Table(Q, [["slope", "1.001 pA/V"]], "smu.I vs smu.V (linear)")], guards=["smu.I"],
                next_="No signal: raise the excitation or averaging, or check the wiring, before sweeping again.")
    good = part("dirac_sweep", [Table(Q, [["center", "1.500 V"]], "lockin.X vs smu.V (peak)")],
                next_="The peak is well resolved; next, track how it moves with a second parameter.")
    noise = part("dirac_noise", [Table(Q, [["mean", "9.690 kΩ"]], "lockin.X vs time (steady)")])
    report = Report("MC-Gr01", "3 runs", "Dec 22 2026", "Virtual Lab", True, ["First cool-down. " * 40],
                    [dead, good, noise])
    path = tmp_path / "one.pdf"
    assert write_pdf(report, path, pages=1) == 1
    text = pdf_pages(path)[0]
    assert "raise the excitation" not in text and "The peak is well resolved" in text, text
    assert "1.500 V" in text and "-400 ± 600 pV" not in text, text   # the good sweep's plot and numbers
    assert "dirac_sweep" not in report.left_out, report.left_out   # one of its runs has a plot here
    assert all(r == "dirac_sweep (1 of its 2 runs)" or r == "dirac_noise" for r in report.left_out), report.left_out
    from labharness.reports.pdf import _wanted
    assert _wanted(report, 4)[:2] == [(1, 0), (2, 0)]   # the good sweep, then the steady trace; the dead one last


def test_a_kept_fit_has_its_plot_where_the_pages_asked_for_have_room(tmp_path):
    """Priya asked for four pages: the report came to three, without her kept lor_m30 fit (Q 6089), a run's one plot
    each (2026-12-22)."""
    from labharness.reports.pdf import write_pdf
    kept = Chart("Kept fit “lor_m30”", "frequency", "Hz", "", [Series("vna.S21", [1.0, 2.0, 3.0], [0.0, 1.0, 0.0]),
                                                               Series("fit", [1.0, 2.0, 3.0], [0.0, 1.0, 0.0],
                                                                      fit=True)], "Dashed: the lorentzian fit.")
    table = Table(Q, [["Q (center/FWHM)", "6090 ± 40"]], "Kept fit “lor_m30” vs frequency: lorentzian fit, kept")
    runs = [part(p, [Table(Q, [["center", "4.000 GHz"]], "lockin.X vs smu.V (peak)")], charts=3,
                 assessment="A resonance. " * 30) for p in ("zoom", "sweep", "sweep_avg", "Ql_vs_n")]
    runs[0].charts.append(kept)
    runs[0].results.append(table)
    report = Report("PN-R3", "4 runs", "Dec 22 2026", "Virtual Lab", True, [], runs)
    path = tmp_path / "four.pdf"
    assert write_pdf(report, path, pages=4) <= 4
    text = " ".join(pdf_pages(path))
    assert "6090 ± 40" in text and "vna.S21" in text, text   # its numbers, with its plot (the legend names its curve)


# ------------------------------------------------------------------ the header's dates

US_LOG = "Timestamp,Temperature [K],Resistance [kOhm]\n" + "".join(
    "03/09/2021 11:%02d:00 PM,%.2f,%.4f\n" % (45 + k, 250 - 5 * k, 2.985 / (1 + (250 - 5 * k) / 50.5))
    for k in range(12))
OHM_LOG = "Date,Time,T (K),R (Ohm)\n" + "".join(
    "2009-03-14,23:%02d:00,%.3f,%.2f\n" % (40 + 2 * k, 300 - 20 * k, 2950 / (1 + (300 - 20 * k) / 48))
    for k in range(10))


def test_a_reports_dates_run_from_its_earliest_data_to_its_latest(tmp_path):
    """Okafor: 'B12: legacy data vs this lab' was headed 'Mar 14 2019 to Mar 9 2018', its first and last runs in the
    table's order, leaving out the 2017 data, and its subtitle said the day of the imports (2026-12-22)."""
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([]), tmp_path / "data")
    ids = []
    for name, text in (("US_partner_log_B7.csv", US_LOG), ("collab_2009_film_B7_RT.csv", OHM_LOG)):   # 2021 first
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        out = rt.import_data(str(path))
        ids.append(re.search(r" as run (\S+): ", out).group(1))
    said = rt.make_report(ids, title="B7: legacy data")
    name = re.search(r"report: (\S+\.pdf)", said).group(1)
    first = pdf_pages(rt.reports_dir / name)[0]
    assert "Mar 14 2009 to Mar 9 2021" in first and "Mar 9 2021 to Mar 14 2009" not in first, first
    assert "2 runs, Mar 14 2009 to Mar 9 2021" in first, first


# ------------------------------------------------------------------ a ramp's points

RAMP = """plan: rt_ramp
setup: {tc.heater_range: medium}
sweep:
  tc.setpoint: {ramp: [{to: 3, hold: 4}], every: 2, read: tc.T_sample}
measure: [lockin.X]
after: {tc.setpoint: 1.6, tc.heater_range: 'off'}
"""


def test_a_ramp_with_no_estimate_has_no_planned_count(tmp_path):
    """Okafor's ramp to 19 K, every 2 s, read '51 of about 1' in the runs table and 'started, 1 points' in the lab log:
    a ramp the engine had no estimate for counted one point a leg (2026-12-22)."""
    from labharness import ScriptedApprover, rundata
    from labharness.agent.runtime import LabRuntime
    from labharness.reports.collect import planned_of
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 5), tmp_path / "data")
    out = rt.run(RAMP)
    run_id = re.search(r"run (\d{8}-\d{6}-rt_ramp)", out).group(1)
    meta = rundata.meta(rt._run_dir(run_id))
    assert meta.get("planned_points") is None and meta["points"] > 1, meta
    said = rt.make_report([run_id])
    text = " ".join(pdf_pages(rt.reports_dir / re.search(r"report: (\S+\.pdf)", said).group(1)))
    assert "of about" not in text and "started, 1 points" not in text and "%s started" % run_id in text, text
    assert ", %d points" % meta["points"] in rt.list_runs(1) and "None" not in rt.list_runs(1)
    # a run recorded before: one point a leg is no count
    plan = {"sweep": {"tc.setpoint": {"ramp": [{"to": 19, "hold": 10}], "every": 2}}}
    assert planned_of({"planned_points": 1}, plan) is None and planned_of({"planned_points": 360}, plan) == 360


def test_a_ramp_recorded_before_has_no_planned_count_anywhere(tmp_path, monkeypatch):
    """Review: Okafor's ramp recorded before (planned_points 1) read '51' in a report's runs table, but 'started, 1
    points' in its lab log, 'done, 51/1 points' in list_runs and '51 of 1' on its card; and a ramp inside an outer
    loop, or written as one target, kept its count of one point a leg (2026-12-22)."""
    from pathlib import Path
    from labharness import ScriptedApprover, rundata
    from labharness.agent.runtime import LabRuntime
    from labharness.rundata import planned_of
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 5), tmp_path / "data")
    run_id = re.search(r"run (\d{8}-\d{6}-rt_ramp)", rt.run(RAMP)).group(1)
    load = rundata.load

    def recorded_before(folder, *args, **kwargs):   # as Kelvin kept it then: one point a leg
        rec = load(folder, *args, **kwargs)
        if Path(folder).name == run_id:
            rec.meta = dict(rec.meta, planned_points=1)
        return rec
    monkeypatch.setattr(rundata, "load", recorded_before)
    c = rt._collector()
    events = c.events()
    c.events = lambda: [dict(e, points=1) if e.get("type") == "run_start" else e for e in events]
    report = c.report([run_id])
    rec = rundata.load(rt._run_dir(run_id), with_rows=False)
    done = rec.meta["points"]
    assert report.runs[0].points == str(done) and any(t.endswith("run %s started" % run_id) for _, t in report.log), \
        report.log
    assert "%s: done, %d points" % (run_id, done) in rt.list_runs(1), rt.list_runs(1)
    assert rundata.make_card(rec)["points"] == done
    assert rundata.recounted({"points": "%d of 1" % done}, rec.meta, rec.plan_text)["points"] == done
    outer = {"sweep": {"magnet.B": {"values": [0, 1, 2]}, "tc.setpoint": {"ramp": [{"to": 19}], "every": 2}}}
    single = {"sweep": {"tc.setpoint": {"ramp": 19, "every": 2}}}
    assert planned_of({"planned_points": 3}, outer) is None and planned_of({"planned_points": 1}, single) is None
    assert planned_of({"planned_points": 360}, single) == 360 and planned_of({"planned_points": 3}, {}) == 3


# ------------------------------------------------------------------ a queue's report

SWEEP = """plan: gate_sweep
setup: { smu.output: on }
sweep: { smu.V: {from: 0, to: 1, step: 0.5} }
measure: [lockin.X, smu.I]
after: { smu.V: 0, smu.output: off }"""


def test_a_queues_report_says_how_the_queue_went_and_keeps_only_its_runs_events(tmp_path):
    """Alex: the 'Queue of 22 Dec 2026' report headed '1 run' and its results; that the queue paused with three items
    never run showed only in queue_show's account, and its lab log held a script declined at an earlier, separate
    start of the queue, called 'plan iv_gate.py declined' (2026-12-22)."""
    pytest.importorskip("mcp")
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime, event_line
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([False, True]), tmp_path / "data")
    rt.auto_report = "pdf"
    assert "declined" in rt.run(SWEEP.replace("gate_sweep", "other_sweep"))   # declined just before the queue's start
    rt.queue_add(SWEEP, then_pause=True)
    rt.queue_add(SWEEP.replace("to: 1,", "to: 2,"))
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(120)
    assert [i.status for i in rt.queue.items] == ["done", "waiting"]
    (name,) = [r["name"] for r in rt.reports_index() if r["name"].startswith("queues/")]
    text = " ".join(pdf_pages(rt.reports_dir / name))
    assert "paused" in text and "Not run: #2 gate_sweep" in text, text
    assert "other_sweep" not in text, text
    assert event_line({"type": "run_declined", "plan": "iv_gate.py", "wall": "2026-12-22T20:02:26"}).endswith(
        "script iv_gate.py declined")
    assert event_line({"type": "run_declined", "plan": "gate_sweep", "wall": "2026-12-22T20:02:26"}).endswith(
        "plan gate_sweep declined")


# ------------------------------------------------------------------ a device's report

GATE = """plan: gate_sweep_D7
setup: { lockin.amplitude: 0.01, smu.output: on }
sweep: { smu.V: {from: 0, to: 0.2, step: 0.1} }
settle: 0.1
measure: [lockin.X, smu.I]
after: { smu.V: 0, smu.output: off, lockin.amplitude: 0 }"""


def test_a_device_report_says_what_protects_the_device(tmp_path):
    """Adeyemi's D7_hBN_graphene.pdf showed its mount history and results, but not 'Gate smu.V within ±1.5 V (5 nm
    hBN)' (2026-12-22)."""
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 10), tmp_path / "data")
    rt.mount(None, {"id": "D7", "name": "D7", "protection": {"limits": {}, "gates": [
        {"drive": "smu.V", "dielectric": "hBN", "thickness_nm": 5.0, "limit": 1.5, "leak": "smu.I", "leak_max": 1e-9,
         "rate": 0.1}]}}, by="Folake Adeyemi")
    assert "done" in rt.run(GATE)
    said = rt.make_report(kind="device", device="D7", fmt="pdf")
    text = " ".join(pdf_pages(rt.reports_dir / re.search(r"report: (\S+\.pdf)", said).group(1)))
    assert "Protection" in text and "Gate smu.V within ±1.5 V (5 nm hBN)" in text, text


# ------------------------------------------------------------------ settings, and the pulse sequence a run played

RABI = """plan: rabi_short
setup: {pg.protocol: rabi, pg.t_wait: 1.0e-06, mw.frequency: 2869940000.0, mw.output: true, pg.running: true}
sweep: {pg.tau: {from: 0, to: 2.0e-07, step: 1.0e-07}}
measure: [counter.contrast]
after: {pg.running: false, mw.output: false}
"""


def test_a_run_report_shows_its_settings_as_set_and_the_pulse_sequence_it_played(tmp_path):
    """Erik's Rabi report said 'Set ... mw.frequency 2.87 GHz' and run_provenance the same, for a plan that set
    2869940000.0, the line's centre; and it had no timing of the sequence played, only 'pg as found: sequence none,
    t_pi 100 ns, ...', with t_wait under Set (2026-12-22)."""
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 10), tmp_path / "data")
    out = rt.run(RABI)
    run_id = re.search(r"run (\d{8}-\d{6}-rabi_short)", out).group(1)
    text = " ".join(pdf_pages(rt._run_dir(run_id) / "report.pdf"))
    assert "mw.frequency 2.86994 GHz" in text and "2.87 GHz" not in text, text
    assert "Timing" in text and "rabi: t_pi 100 ns, tau 200 ns" in text and "(at pg.tau = 200 ns, the sweep's last)" \
        in text, text
    assert "gate: signal 220 ns" in text and "period 4.22 µs" in text, text   # every edge, and its drawing
    assert "mw.frequency 2.86994 GHz" in rt.run_provenance(run_id)
    c = rt._collector()
    assert c._show("mw.frequency", 2.87e9, True) == "2.87 GHz" and c._show("smu.V", 1.0, True) == "1 V"


PODMR = """plan: podmr_scan
setup: {pg.protocol: pulsed_odmr, mw.output: true, pg.running: true}
sweep: {mw.frequency: {from: 2.86e9, to: 2.88e9, points: 21}}
measure: [counter.contrast]
after: {pg.running: false, mw.output: false}
"""
FIELD = """plan: field_scan
sweep: {magnet.B: {from: 0, to: 0.2, points: 5}}
measure: [lockin.X]
after: {magnet.B: 0}
"""


def test_a_scan_report_keeps_to_its_page_and_times_only_a_generator_its_plan_ran(tmp_path):
    """Review: a Rabi's and a pulsed ODMR's scan reports ran to two pages with their Timing rows and diagram, drawn at
    40 % on a tight page (labels of 4 pt); and a field sweep after a plan that left the generator running got its
    'Timing pg: pulsed_odmr ...' and a second page (2026-12-22)."""
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from labharness.reports.pdf import TOP, Flow
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 10), tmp_path / "data")
    left_on = PODMR.replace("podmr_scan", "podmr_left").replace("points: 21", "points: 3")
    left_on = left_on.replace("pg.running: false, ", "")   # after it, the generator plays on
    ids = [re.search(r"run (\d{8}-\d{6}-%s)" % name, rt.run(text)).group(1)
           for name, text in (("rabi_short", RABI), ("podmr_scan", PODMR), ("podmr_left", left_on),
                              ("field_scan", FIELD))]
    pages = [pdf_pages(rt._run_dir(i) / "report.pdf") for i in ids]
    texts = [" ".join(p) for p in pages]
    # one page, or (0.3.63, Erik: the timing played was the first thing cut) the one page and, after it, the timing
    # whole on a page of its own: never the drawing shrunk, never the one-pager's content run onto a second page
    for p in pages:
        assert len(p) == 1 or (len(p) == 2 and p[1].startswith("Timing") and "\nTiming\n" not in p[0]), p
    assert "gate: signal 220 ns" in texts[0], texts[0]   # the Rabi's has room for every edge
    assert "Timing" not in texts[3] and "pulsed_odmr" not in texts[3], texts[3]
    # its deck: every line of it, none cut (the Conditions slide's tenth fact ended it at 'mw: 0 → 200 ns')
    deck = "\n".join(pptx_slides(rt._run_dir(ids[0]) / "report.pptx"))
    assert "(at pg.tau = 200 ns, the sweep's last)\n" in deck and "gate: signal 220 ns → 520 ns" in deck, deck
    tight, roomy = Flow("t", tight=2), Flow("t")
    for flow in (tight, roomy):
        flow.drawing(760.0, 192.0, [])
    assert tight.y - TOP == roomy.y - TOP > 120
    # a report of runs' deck: its Conditions slide had no timing at all (review)
    said = rt.make_report([ids[0]], fmt="pptx")
    deck = pptx_slides(rt.reports_dir / re.search(r"report: (\S+\.pptx)", said).group(1))
    (conditions,) = [s for s in deck if "\nConditions\n" in s]
    assert "\nTiming\n" in conditions and "gate: signal 220 ns → 520 ns, reference 2.92 µs → 3.22 µs" in conditions \
        and "(at pg.tau = 200 ns, the sweep's last)" in conditions, conditions


SEQ = """sequence: my_seq
steps:
  - mw: t_pi
  - wait: 20 ns
  - laser: t_laser
    gate: [{for: t_gate}, {start: t_laser - t_gate, for: t_gate}]
  - wait: t_wait
"""
PLAYED = """plan: my_seq_scan
setup: {pg.sequence: my_seq, mw.output: true, pg.running: true}
sweep: {mw.frequency: {from: 2.86e9, to: 2.88e9, points: 3}}
measure: [counter.contrast]
after: {pg.running: false, mw.output: false}
"""


def test_a_reports_timing_is_what_the_run_played_not_the_sequence_as_it_reads_now(tmp_path):
    """Review: a report built the timing again from the lab's written sequence and the generator's delays as they are
    when it is made, so one made after sequences/my_seq.yaml or the delays changed showed edges the run never played,
    with nothing saying so (2026-12-22)."""
    pytest.importorskip("numpy")   # a written sequence's times are expressions
    from labharness import ScriptedApprover, pulses
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    library = dict(pulses.LIBRARY)
    try:
        rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 10), tmp_path / "data")
        assert rt.save_sequence(SEQ).startswith("saved my_seq")
        run_id = re.search(r"run (\d{8}-\d{6}-my_seq_scan)", rt.run(PLAYED)).group(1)
        assert "mw: 0 → 100 ns" in rt._collector().run(run_id, []).timing
        assert rt.save_sequence(SEQ.replace("mw: t_pi", "mw: 2 * t_pi")).startswith("saved my_seq")
        rt.lab.instruments["pg"].backend.delays = {"mw": 50e-9, "laser": 0.0, "gate": 0.0}
        timing = rt._collector().run(run_id, []).timing
        assert "mw: 0 → 100 ns" in timing and "my_seq" in timing[0], timing
    finally:
        pulses.LIBRARY.clear()
        pulses.LIBRARY.update(library)


def test_a_setting_as_found_reads_as_a_reading(tmp_path):
    """Review: a setting as found is read from the instrument, and every digit of a float32 one (Modbus 'READ 40001
    float32') is noise: the scan report and run_provenance said 'tc 100.00000149 ms' and 'setpoint 4.19999980927 K'.
    Only what a plan set keeps every digit (2026-12-22)."""
    import struct
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab

    def f32(x):
        return struct.unpack(">f", struct.pack(">f", x))[0]
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([]), tmp_path / "data")
    plan = {"setup": {"lockin.amplitude": 0.01}, "measure": ["lockin.X", "tc.T_sample"]}
    found = dict(rt._collector()._found({"lockin": {"tc": f32(0.1), "frequency": f32(17.78)},
                                         "tc": {"setpoint": f32(4.2)}}, plan))
    assert found == {"lockin": "tc 100 ms, frequency 17.78 Hz", "tc": "setpoint 4.2 K"}, found
