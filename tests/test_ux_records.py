"""What ten simulated researchers found in Kelvin's records (2026-12-22), kept fixed: the notebook's number check,
report headlines and tables, the page budget, kept fits, the run's held conditions, the ELN export, provenance, the
digest and the activity view."""
import re

import pytest

from labharness import numbercheck


# ------------------------------------------------------------------ NB: the notebook's number check

def test_the_number_check_reads_femtoseconds_and_a_fits_units_and_no_floor_matches_a_made_up_number():
    """Kenji: tau = 12.45 ps and IRF 513 fs, cited from the kept fit, were 'not found', while invented sub-picosecond
    values passed on any 0 the records held (a 1e-12 floor) and the fit's values stayed in ps, never scaled."""
    fit = {"values": [12.449, 1.0125, 0.5127], "errors": [0.2275, 0.0081, 0.0301], "units": ["ps", "ps", "ps"],
           "weighted": 0}
    r = numbercheck.check("tau = 12.45 ps, t0 = 1.0125 ps, irf = 0.51 ps, invented = 0.77 ps, invented2 = 0.004 ps",
                          [fit])
    assert r["found"] == ["12.45 ps", "1.0125 ps", "0.51 ps"] and r["missing"] == ["0.77 ps", "0.004 ps"], r
    r = numbercheck.check("tau = 12.45 ± 0.23 ps, IRF FWHM = 513 ± 30 fs", [fit])
    assert r["missing"] == [], r
    assert numbercheck.check("0 ps", [fit])["missing"] == []   # a zero by a written 0
    assert numbercheck.check("tau = 12.45 ns", [fit])["missing"] == ["12.45 ns"]


def test_the_number_check_reads_compound_units_whole_and_a_whole_numbers_rounding():
    """Mei: 'mobility 59100 cm²/(V·s)' was read as 59100 cm and 'not found', though the fit holds it as 5.91 m²/(V·s)
    and reports wrote it 59100 ± 900."""
    fit = {"params": ["R_c", "mu", "n0"], "values": [403.46, 5.91018, 3.2534e14], "errors": [22.4, 0.09, 6.4e12],
           "units": ["Ω", "m²/(V·s)", "m⁻²"],
           "derived": [{"name": "mobility", "value": 59101.79, "error": 911.1, "unit": "cm²/(V·s)"}]}
    r = numbercheck.check("mobility 59100 cm²/(V·s), 59100 ± 900 cm2/Vs, n0 3.25e10 cm⁻² (3.25e14 m⁻²), "
                          "R_c 403 Ohm", [fit])
    assert r["missing"] == [] and "59100 cm²/(V·s)" in r["found"], r
    r = numbercheck.check("mobility 59100 cm²/s, n0 3.25e10 V", [fit])   # like with like
    assert r["missing"] == ["59100 cm²/s", "3.25e10 V"], r
    assert numbercheck.check("1500 ± 300 K", [{"T": 1523.0, "err": 281.0}])["missing"] == []   # at its ±
    assert numbercheck.check("1500 K", [{"T": 1523.0}])["missing"] == ["1500 K"]   # two figures: as written
    assert numbercheck.numbers_in("from 5 V-3 V")[0][4] == "V"   # a bare power only on a length (cm-2)


# ------------------------------------------------------------------ the runtime the rest of the tests run on

@pytest.fixture
def rt(tmp_path):
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    r = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 200), tmp_path / "data")
    yield r
    r.close_instruments(5)


def meta_of(rt, run):
    from labharness import rundata
    return rundata.meta(rt._run_dir(run))


# ------------------------------------------------------------------ R-held: what a run held

def test_a_swept_set_point_never_holds_the_reading_its_readback_follows(rt):
    """Okafor: tc.setpoint swept 10 to 300 K said 'held: tc.T_sample 1.603 K', its start."""
    rt.run("plan: gate at base\nsweep: {smu.V: {from: 0, to: 0.2, step: 0.1}}\nmeasure: [smu.I]\n")
    assert "tc.T_sample" in meta_of(rt, rt.pick_runs(last=1)[-1])["held"]   # held while the gate swept
    said = rt.run("plan: warm\nsweep: {tc.setpoint: {from: 2, to: 4, step: 1}}\nmeasure: [lockin.X]\n")
    held = meta_of(rt, rt.pick_runs(last=1)[-1])["held"]
    assert "tc.T_sample" not in held and "tc.setpoint" not in held, (said, held)


# ------------------------------------------------------------------ R17, R16b: kept fits in reports and the ELN

OKAFOR = {"name": "R0_over_1pT", "model": "expression", "formula": "R0/(1+x/T0)", "params": ["R0", "T0"],
          "values": [2993.2719987664927, 50.00274468423218], "errors": [0.3037257089815947, 0.00983817518556984],
          "units": ["", ""], "x_unit": "K", "y_unit": "Ω", "chi2": 0.9241347794395911, "chi2_red": 0.0486386726,
          "n": 21, "dof": 19, "weighted": 0, "held": [], "derived": [], "by": "agent",
          "stored": "2026-12-22T09:15:39", "spec": {"model": "R0/(1+x/T0)", "x": "tc.T_sample", "y": "lockin.X / 1e-8"},
          "x": [10.0, 100.0, 300.0], "y": [2500.0, 1000.0, 430.0], "fit": [2495.0, 997.0, 428.0]}


def test_a_kept_fits_parameters_keep_their_errors_and_units_and_an_unweighted_one_says_its_residual_rms():
    """Okafor: export_eln after fit_run gave '| R0 | 2993 |', '| T0 | 50.00 |' and '| reduced chi-squared | 0.04864 |'
    for R0 = 2993.27 ± 0.30 Ω, T0 = 50.0027 ± 0.0098 K, an unweighted fit; Kenji's report said 'reduced chi-squared
    5.706e-13' for one in volts."""
    pytest.importorskip("numpy")   # fit_run is NumPy's
    from labharness import fitting
    from labharness.reports.collect import Collector
    chart, table = Collector._kept_fit(dict(OKAFOR), fitting)
    rows = dict((r[0], r[1]) for r in table.rows)
    assert rows["R0"] == "2.9933 ± 0.0003 kΩ" and rows["T0"] == "50.003 ± 0.010 K", rows
    assert "reduced chi-squared" not in rows and rows["residual rms"] == "210 mΩ", rows
    assert "residual rms 210 mΩ" in chart.caption and "chi-squared" not in chart.caption
    weighted = dict(OKAFOR, weighted=1, chi2_red=1.07, units=["Ω", "K"])
    rows = dict((r[0], r[1]) for r in Collector._kept_fit(weighted, fitting)[1].rows)
    assert rows["reduced chi-squared"] == "1.07" and "residual rms" not in rows


# ------------------------------------------------------------------ R2, R1, R7: a run's device, its protection, notes

GATE = {"gates": [{"drive": "smu.V", "dielectric": "hBN", "thickness_nm": 20, "leak": "smu.I"}]}
IV = "plan: iv\nsweep: {smu.V: {from: 0, to: 1, step: 0.25}}\nmeasure: [smu.I]\n"


def test_a_run_keeps_its_devices_protection_and_the_eln_names_its_device_project_and_notes(rt):
    """Adeyemi: run_provenance and run.h5 kept 'device BLG-D7' and the guard smu.I with no limit, never 'smu.V within
    ±6 V (20 nm hBN), stops above 1 nA'; the ELN's run section never named the device. Kenji and Mei: the ELN left
    out the run's notes ('[key] Use fit avg_exp_irf…')."""
    from pathlib import Path
    from labharness import eln, protection
    rt.mount(None, {"id": "d7", "name": "BLG-D7", "protection": protection.normalize(GATE, rt.lab)})
    assert "done" in rt.run(IV)
    run = rt.pick_runs(last=1)[-1]
    kept = meta_of(rt, run)["protection"]
    assert any(line.startswith("Gate smu.V within ±6 V (20 nm hBN)") and "stops above" in line for line in kept), kept
    said = rt.run_provenance(run)
    assert "device protection while it measured: Gate smu.V within ±6 V (20 nm hBN)" in said, said
    rt.annotate(run, "use this one for Fig. 2", flag="key")
    text = Path(eln.export(rt, [run], by="Ada")["path"]).read_text(encoding="utf-8")
    assert "| Device | BLG-D7 |" in text and "| Project | General |" in text, text
    assert "| Device protection | Gate smu.V within ±6 V (20 nm hBN)" in text
    assert "## Notes on the run" in text and "- [key] use this one for Fig. 2 (" in text


# ------------------------------------------------------------------ PROV, R12, R5: which approval covered a run

QUEUE_ASK = {"type": "ask", "wall": "2026-12-22T09:17:30.397", "by": "agent", "answer": "approved",
             "request": "Run the queue: 1 scan, 2 scripts and 1 step, at least ~11.4 min\n  - tc.heater_range: now off"}
SCRIPT_ASK = {"type": "ask", "wall": "2026-12-22T09:17:30.582", "by": "queue (started by agent)", "answer": "approved",
              "request": "Run script iv_sweep.py?\n  - iv_sweep.py runs with this computer's Python; with VMAX = 1.0"}


def test_a_queued_scripts_own_card_is_named_as_what_covered_it():
    """Alex: run_provenance credited 'the queue's approval, which covered it' for a queued script that had its own
    'Run script iv_sweep.py?' card, and left that card out."""
    from labharness import provenance
    meta = {"plan": "iv_sweep.py", "script": "C:/lab/iv_sweep.py", "started": "2026-12-22T09:17:30.585",
            "finished": "2026-12-22T09:17:32.639", "queue": {"item": "9b958709", "position": 1}}
    later = dict(SCRIPT_ASK, wall="2026-12-22T09:17:32.957", request=SCRIPT_ASK["request"].replace("1.0", "3.0"))
    lines = provenance._run_events(meta, {}, [QUEUE_ASK, SCRIPT_ASK, later])
    assert lines == ["09:17:30 the queue's approval, which started it: Run the queue: 1 scan, 2 scripts and 1 step, "
                     "at least ~11.4 min: approved; asked by Kelvin's AI; it allowed tc.heater_range: now off",
                     "09:17:30 its own card, which covered it: Run script iv_sweep.py?: approved; asked by queue "
                     "(started by Kelvin's AI)"], lines
    lines = provenance._run_events(dict(meta, plan="gate", script=None), {}, [QUEUE_ASK, SCRIPT_ASK])
    assert lines == ["09:17:30 the queue's approval, which covered it: Run the queue: 1 scan, 2 scripts and 1 step, "
                     "at least ~11.4 min: approved; asked by Kelvin's AI; it allowed tc.heater_range: now off"], lines


def test_approvals_say_the_cards_title_or_its_change_and_a_mount_its_device_and_protection(rt):
    """Adeyemi's day record: '09:05:33 approved (asked by agent): smu.output: now off, plan uses off, on; …' for the
    field sweep's card, and '09:04:59 Folake (portal): mount'. Sam's report listed declined cards as 'Approve drive
    change on smu?' alone. Jordan's run report left out the queue's card that covered his queued run."""
    from labharness.agent.runtime import event_line
    from labharness.reports.collect import Collector
    plan_ask = {"type": "ask", "wall": "2026-12-22T09:05:33", "by": "agent", "answer": "approved",
                "request": "Run plan field_sweep_D7_at_peak: 41 points, ~20.8 min\n  - smu.output: now off, plan uses"
                           " off, on; it applies smu.V"}
    assert event_line(plan_ask).endswith("approved (asked by Kelvin's AI): Run plan field_sweep_D7_at_peak: 41 points, "
                                         "~20.8 min")
    drive = {"type": "ask", "wall": "2026-12-22T09:11:08", "by": "agent", "answer": "declined",
             "request": "Approve drive change on smu?\n  - smu.output off → on; it applies smu.V at 0 V (its safe "
                        "value, set first)"}
    assert event_line(drive).endswith("declined (asked by Kelvin's AI): smu.output off → on; it applies smu.V at 0 V "
                                      "(its safe value, set first)")
    line = Collector(rt.data_dir, rt.lab, lambda r: None, lambda: [], event_line)._line(drive)[1]
    assert line == "Approve drive change on smu? smu.output off → on: declined (asked by Kelvin's AI)", line
    mount = {"type": "mount", "wall": "2026-12-22T09:04:59", "by": "Folake (portal)", "device": "BLG-D7",
             "project": "General", "protection": ["Gate smu.V within ±6 V (20 nm hBN), stops above 1 nA on smu.I"]}
    assert rt.sample_event_line(mount) == ("09:04:59 Folake (portal): mounted BLG-D7 (General): Gate smu.V within "
                                           "±6 V (20 nm hBN), stops above 1 nA on smu.I")
    # where the reader may not see its project: in words, never the sample's name (nor the raw "mount": 0.3.62)
    assert event_line(mount) == "09:04:59 Folake (portal): mounted a sample"
    assert rt.queue_add(IV).startswith("added")
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(120)
    run = rt.pick_runs(last=1)[-1]
    part = rt._collector().run(run, rt.gate.log.events())
    assert any(text.startswith("Run the queue: 1 scan") for _, text in part.events), part.events


# ------------------------------------------------------------------ R4, R6: the digest and the activity view

def test_the_digest_cites_each_run_with_what_it_found_and_says_what_bore_on_safety(rt):
    """Adeyemi: digest {since: 7d} said 'BLG-D7: 2 runs (2 done)', citing none though its description promises each
    run as [run:<id>], and said nothing of auto mode switched on, a refusal or a Bring to safe."""
    from labharness import protection
    rt.mount(None, {"id": "d7", "name": "BLG-D7", "protection": protection.normalize(GATE, rt.lab)})
    for _ in range(2):
        assert "done" in rt.run(IV)
    runs = rt.pick_runs(last=2)
    from labharness.accounts import OwnerPin
    rt.owner = OwnerPin(rt.data_dir.parent / "owner-home")   # auto mode needs the lab owner's PIN (2026-12-23)
    rt.owner.set("2468")
    rt.set_approval_mode("auto", by="Emeka", pin="2468")
    refused = rt.run("plan: too far\nsweep: {smu.V: {from: 0, to: 9, step: 3}}\nmeasure: [smu.I]\n")
    rt.bring_to_safe(by="Folake")
    said = rt.digest("7d")
    lines = said.splitlines()
    assert "- BLG-D7: 2 runs (2 done)" in lines, said
    for r in runs:
        assert any(line.startswith("  [run:%s] iv, done" % r) for line in lines), said
    safety = said.split("- safety and approvals:")[1]
    assert "Emeka: approvals: auto mode on" in safety and "Folake: Bring to safe" in safety, said
    assert "mounted BLG-D7" in safety and ("refused" in safety or "not run" in refused), (refused, said)


def test_the_activity_view_gives_a_ramps_steps_one_line(rt):
    """Adeyemi: 'activity since today' was 132 events, about 45 of them 'magnet.B 1.3 T → 1.4 T, 30 s (plan
    approval)', with 'Emeka turned auto mode on' near the end."""
    assert "done" in rt.run("plan: field\nsweep: {magnet.B: {from: 0, to: 0.5, step: 0.1}}\nmeasure: [lockin.X]\n")
    said = rt.activity(since="today")
    steps = [line for line in said.splitlines() if "magnet.B" in line and "→" in line]
    assert len(steps) == 1 and "magnet.B 0 T → 500 mT in 5 steps" in steps[0], said
    every = rt.activity(since="today", kinds="settings")
    assert len([line for line in every.splitlines() if "magnet.B" in line and "→" in line]) == 5, every


# ------------------------------------------------------------------ PTS, SWEPT, R13, R9: how records say things

def test_points_past_an_estimate_or_of_no_known_total_read_as_counts():
    """Tomás: a ramp stopped at 'point 361 of 360', its ELN '| Points | 361 of 360 |'; Alex: a stopped background
    script '16 of 0 points kept'."""
    from labharness.reports.collect import points_text
    assert points_text(361, 360) == "361 of about 360" and points_text(63, 63) == "63 of 63"
    assert points_text(16, None) == points_text(16, 0) == "16"


def test_a_there_and_back_sweep_says_where_it_turned(rt):
    """Alex: describe_run said 'swept: key: smu.V from: 0.0 to: 0.0 min: 0.0 max: 3.0', find_runs 'swept V 0→0'."""
    assert "done" in rt.run("plan: leak\nsweep: {smu.V: {values: [0, 1.5, 3, 1.5, 0]}}\nmeasure: [smu.I]\n")
    run = rt.pick_runs(last=1)[-1]
    assert "path: 0 → 3 → 0 V" in rt.describe_run(run)
    rt.catalog.add(rt._run_dir(run))
    assert "swept smu.V 0→3→0 V" in rt.find_runs(text="leak"), rt.find_runs(text="leak")


def test_a_reports_prose_and_its_tables_say_a_resistance_alike():
    """Jordan: 'R = 1105 ± 235 GΩ.' in the assessment came out '1100 ± 200 GΩ.' beside the table's 1.1 ± 0.2 TΩ: the
    sentence's full stop was read as part of its unit."""
    from labharness.reports import numbers
    assert numbers.prose("R = 1105 ± 235 GΩ. All 11 points") == "R = 1.1 ± 0.2 TΩ. All 11 points"


def test_the_device_report_takes_the_samples_own_description(rt):
    """Mei: update_sample gave MC-G1 a description, and its device report still said 'No description yet'."""
    from labharness.reports import kinds
    rt.update_sample("MC-G1", material="hBN/graphene/hBN", description="Mei's first graphene Hall bar")
    seen = {}
    real = kinds.device_document

    def spy(device, *args, **kwargs):
        seen.update(device)
        return real(device, *args, **kwargs)
    kinds.device_document = spy
    try:
        rt.mount(None, {"id": "mc-g1", "name": "MC-G1"})
        assert "done" in rt.run(IV)
        rt.refresh_reports([None], "pdf")
    finally:
        kinds.device_document = real
    assert seen.get("description") == "Mei's first graphene Hall bar" and seen.get("material") == "hBN/graphene/hBN"


# ------------------------------------------------------------------ R3: a length asked never drops runs silently

def test_a_length_asked_names_the_runs_it_left_without_a_slide_or_plot(rt):
    """Adeyemi: make_report {format: pptx, pages: 3} said '(2 runs, 3 slides)', the field sweep, her main result,
    without a slide; Okafor: '(4 runs, 1 pages)' while the PDF said 'Shortened to 2 pages'."""
    for plan in ("first", "second", "third"):
        assert "done" in rt.run(IV.replace("plan: iv", "plan: " + plan))
    ids = rt.pick_runs(last=3)
    deck = rt.make_report(ids, fmt="pptx", pages=3)
    # named by measurement (0.3.63, L05): third is one of the three runs of one measurement, whatever their plans
    assert "(3 runs, 3 slides); third (1 of its 3 runs) has no slide here (pages: 4 gives every run a slide)" in deck, \
        deck
    deck = rt.make_report(ids, fmt="pptx", pages=4)
    assert "(3 runs, 4 slides)" in deck and "no slide" not in deck, deck
    one = rt.make_report(ids, pages=1)
    assert "(3 runs, 1 page" in one and "1 pages" not in one, one


# ------------------------------------------------------------------ R-head: what a report leads with

def test_a_reports_key_numbers_lead_with_the_telling_curve_never_a_read_back_or_the_quadrature():
    """Tomás's gate map led with '-0.222 fT largest difference from the set value, magnet.B_actual'; Mei's with
    '1.502 V center, lockin.Y'; Adeyemi's magnetoresistance with its vertex, '9.691 ± 0.003 µV minimum', while
    +108 % at 2 T was only in the text."""
    from labharness.reports.chart import Table, picks
    q = ["Quantity", "Value"]
    tracking = Table(q, [["largest difference from the set value", "-0.222 fT"], ["mean difference", "0 T"]],
                     "magnet.B_actual vs magnet.B (tracking)")
    mr = Table(q, [["minimum", "9.691 ± 0.003 µV"], ["at magnet.B", "0.4 ± 0.6 mT"], ["curvature", "2.6 µV/T²"],
                   ["change at magnet.B = 2 T", "+108 %"]], "lockin.X vs magnet.B (quadratic)")
    assert picks([tracking, mr])[0] == ("+108 %", "change at magnet.B = 2 T", "lockin.X")
    assert all(q != "magnet.B_actual" for _, _, q in picks([tracking, mr]))
    x = Table(q, [["center", "1.500 V"], ["FWHM", "1.600 V"]], "lockin.X vs smu.V (peak)")
    y = Table(q, [["center", "1.502 V"]], "lockin.Y vs smu.V (peak)")
    line = Table(q, [["slope", "2 pA/V"]], "smu.I vs smu.V (linear)")
    assert [p[:3] for p in picks([line, y, x])][:3] == [("1.500 V", "center", "lockin.X"), ("2 pA/V", "slope", "smu.I"),
                                                        ("1.600 V", "FWHM", "lockin.X")]
    accepted = Table(q, [["slope", "3 pA/V"]], "smu.I vs smu.V (linear), the accepted fit")
    assert picks([x, accepted])[0] == ("3 pA/V", "slope", "smu.I")


# ------------------------------------------------------------------ R11, R10: tables and what reports show of a run

def test_a_grouped_table_fills_a_result_at_the_other_sign_and_says_the_rows_it_cut():
    """Tomás: 'change at magnet.B = 2 T' was blank for the rows whose fit gave the change at -2 T. Priya: rows with
    empty cells, and the rest cut without a word."""
    from labharness.reports.collect import MAX_GROUPS, Collector
    def group(v, sign):
        return {"y": "lockin.X", "x": "magnet.B", "kind": "quadratic", "group": "smu.V = %d V" % v,
                "results": [{"name": "minimum", "num": 1e-6, "unit": "V"},
                            {"name": "change at magnet.B = %s2 T" % sign, "num": 80.0 + v, "unit": "%"}]}
    series = [group(v, "-" if v % 2 else "") for v in range(MAX_GROUPS + 2)]
    (table,) = Collector._results(None, {"series": series})
    # a parabola's change across the sweep first, as it heads (0.3.64: each row's own main result before the rest)
    assert table.header == ["", "change at magnet.B = 2 T", "minimum"], table.header
    assert table.rows[1][1] == "81.0 % (magnet.B = -2 T)" and all(r[1] for r in table.rows[:MAX_GROUPS])
    # the rows it leaves out named, the first and the last row kept (Tomás's last gate value, round 4)
    assert table.rows[-1][0] == "… 2 more: smu.V = 2 V, smu.V = 7 V (run.h5 has them)", table.rows[-1]
    assert len(table.rows) == MAX_GROUPS + 1 and table.rows[MAX_GROUPS - 1][0] == "smu.V = %d V" % (MAX_GROUPS + 1)


def test_a_runs_report_shows_the_instruments_it_used_and_a_computed_run_says_so_on_itself(rt):
    """Tomás: a queue report of 5 runs ran 10 pages, 4 of them instrument dumps of NV, VNA and pulse instruments the
    runs never used. Priya: a 3-run report was headed 'computed by run_python, not measured' though 2 were measured."""
    pytest.importorskip("numpy")   # run_python's table is NumPy's
    assert "done" in rt.run(IV)
    run = rt.pick_runs(last=1)[-1]
    part = rt._collector().run(run, [])
    assert part.used == ["smu"] and {c[0] for c in part.conditions} > {"smu", "vna", "pg"}, part.used
    assert not part.badge
    import re
    from labharness import datatools
    code = ("import numpy as np\nnp.savetxt('scaled.csv', np.c_[run['smu.V'], 2 * run['smu.I']], delimiter=',', "
            "header='V,I2', comments='')\n")
    _, text = datatools.run_python(rt, code, [run])
    folder = re.search(r"its folder: (.*)", text).group(1).strip()
    computed = re.search(r"as run (\S+):", rt.import_data(folder + "/scaled.csv")).group(1)
    assert rt._collector().run(computed, []).badge == "computed by run_python, not measured"
    made = rt.report([run, computed], title="Both", fmt="pdf")
    from test_reports import pdf_strings
    words = " ".join(pdf_strings(rt.reports_dir / made[0]["name"]))
    assert "computed by run_python, not measured" in words and "Virtual Lab, computed" not in words, words


# ------------------------------------------------------------------ R16b: legends

def test_a_legends_long_name_is_cut_to_its_plot_and_clear_of_the_top_tick():
    """Kenji: the legend's '(delay_scan_1.lockin_x_v + … delay_scan_3…' ran into the 'irf 510 ± 30 fs' row beside
    the plot; Adeyemi: a slide's legend sat on the top y tick."""
    from labharness.reports.chart import Chart, Series, layout
    from labharness.reports.pdf import measure
    name = "(delay_scan_1.lockin_x_v + delay_scan_2.lockin_x_v + delay_scan_3.lockin_x_v) / 3"
    chart = Chart("signal", "t", "ps", "V", [Series(name, [0, 1, 2], [0, 1, 0]), Series("fit", [0, 1, 2], [0, 1, 0],
                                                                                        fit=True)])
    geo = layout(chart, 200, 150, lambda t, size: measure(t, size), 8.0)
    words = [n for n, _, _, _ in geo.legend]
    assert words[0].endswith("…") and measure(words[0], 8.0 * 0.95) <= 200, words
    last_row = max(y for _, _, _, (_, y) in geo.legend)
    top_tick = min(y for y, _ in geo.y_ticks)
    assert top_tick - 8.0 * 0.7 > last_row + 8.0 * 0.7, (top_tick, last_row)   # the tick's label clears the legend


# ------------------------------------------------------------------ the review of these fixes (2026-12-22)

def test_a_device_report_never_takes_another_projects_sample_description(rt):
    """An NDA project's update_sample gave its D1 'Acme NDA wafer lot 7', and a General device also named D1 printed
    it in reports/General/devices/D1.pdf: the description matched by name in any project."""
    from labharness.reports import kinds
    from labharness.samples import SampleBook
    book = SampleBook(rt.data_dir)
    book.update("nda-d1", "D1", {"description": "Acme NDA wafer lot 7, partner process"}, by="agent",
                project="p-nda")
    seen = {}
    real = kinds.device_document

    def spy(device, *args, **kwargs):
        seen[device["name"]] = dict(device)
        return real(device, *args, **kwargs)
    kinds.device_document = spy
    try:
        rt.mount(None, {"id": None, "name": "D1"})
        assert "done" in rt.run(IV)
        rt.refresh_reports([None], "pdf")
    finally:
        kinds.device_document = real
    assert seen["D1"].get("description") == "", seen
    samples = dict(book.all(), **{"name:d1": {"name": "D1", "description": "the General D1"}})   # of no project
    assert rt._project_sample(samples, {"id": None, "name": "D1"}, None)["description"] == "the General D1"
    assert rt._project_sample(samples, {"id": None, "name": "d1"}, "p-nda")["description"].startswith("Acme")
    assert rt._project_sample(samples, {"id": None, "name": "D1"}, "p-other")["description"] == "the General D1"
    assert rt._project_sample(samples, {"id": "nda-d1", "name": "D1"}, None) == {}   # its id, another project's
    assert rt._project_sample(samples, {"id": "nda-d1", "name": "D1"}, "p-nda")["description"].startswith("Acme")


def test_the_number_check_matches_a_number_as_written_only_in_an_expression():
    """Mei's run holds points 201: 'gap 201 µeV', 'R = 401 kΩ' and 'T = 20 mK' all passed, a bare count matching a
    number in any prefixed unit. Kenji's '10 mm' and '6.6713 ps' are the numbers of his fit's x expression."""
    run = {"points": 201, "planned_points": 201, "V_range": 20, "duration_s": 401.0,
           "assessment": "R_xx has a peak. All 201 points recorded; no problems found.",
           "plan": "plan: dirac\nsweep:\n  smu.V: {from: -10, to: 10, step: 0.1}\n"}
    r = numbercheck.check("gap 201 µeV, R = 401 kΩ, T = 20 mK", [run])
    assert r["missing"] == ["201 µeV", "401 kΩ", "20 mK"], r
    fit = {"spec": {"model": "exp_irf", "x": "(stage_position_mm - 10) * 6.6713",
                    "y": "(delay_scan_1.lockin_x_v + delay_scan_2.lockin_x_v) / 2"},
           "values": [12.449], "errors": [0.2275], "units": ["ps"], "n": 76}
    r = numbercheck.check("t = 0 at 10 mm, converted at 6.6713 ps/mm, 6.6713 ps a mm; tau 12.45 ps; 76 µV", [fit])
    assert r["missing"] == ["76 µV"] and "10 mm" in r["found"] and "6.6713 ps" in r["found"], r
    assert numbercheck.expression_numbers(["all 201 points recorded", "points: 201", "201", "cm-2", "1/s"]) == []
    assert numbercheck.expression_numbers({"x": "lockin.X / 1e-7"}) == [1e-7]


def test_a_range_with_a_unit_at_each_end_checks_both_ends():
    """'between 2 mm-4 mm' was read as 2 mm⁻⁴ and 'R 1 kOhm-3 kOhm' as 1 Ohm⁻³: flagged though the records hold
    them, and the second end never checked."""
    held = [{"a": {"value": 2, "unit": "mm"}, "b": {"value": 4, "unit": "mm"}, "c": {"value": 1, "unit": "kΩ"},
             "d": {"value": 3, "unit": "kΩ"}}]
    r = numbercheck.check("between 2 mm-4 mm, R 1 kOhm-3 kOhm", held)
    assert r["found"] == ["2 mm", "4 mm", "1 kOhm", "3 kOhm"] and not r["missing"], r
    assert numbercheck.check("between 2 mm-5 mm", held)["missing"] == ["5 mm"]
    units = [f[4] for f in numbercheck.numbers_in("n 3.2e10 cm-2 at 4 K, 3e10 cm-2 s-1, 5 m-3, 59100 cm2/Vs")]
    assert units == ["m-2", "K", "m-2", "m-3", "V-1.m2.s-1"], units   # a length's bare power still reads


def test_a_custom_report_says_what_else_was_away_from_safe(rt):
    """Kenji's t0 search named the lock-in and the stage, so its Run details counted the pump laser, on at 20 mW,
    among '8 others in run.h5', beside 'No signal: raise the excitation'."""
    assert "on" in rt.set("laser", "emission", True)
    assert "done" in rt.run(IV)
    run = rt.pick_runs(last=1)[-1]
    part = rt._collector().run(run, [])
    assert part.used == ["smu"] and "laser.emission on" in part.elsewhere(), part.elsewhere()
    from test_reports import pdf_strings
    made = rt.report([run], title="Run", fmt="pdf")
    words = " ".join(pdf_strings(rt.reports_dir / made[0]["name"]))
    assert "Also not at safe" in words and "laser.emission on" in words, words
    from labharness.reports.pptx import _by_instrument
    assert _by_instrument(["laser.emission on", "laser.power 20 mW", "tc.setpoint 1.6 K"]) == [
        "laser emission on, power 20 mW", "tc setpoint 1.6 K"]


def test_a_one_run_deck_suggests_a_length_that_gives_its_run_a_slide(rt):
    """make_report {runs: [one], fmt: pptx, pages: 2} said 'pages: 2 gives every run a slide', the length that had
    just left it out: below 3 slides a deck is its summary alone."""
    assert "done" in rt.run(IV)
    run = rt.pick_runs(last=1)
    deck = rt.make_report(run, fmt="pptx", pages=2)
    assert "iv has no slide here (pages: 3 gives every run a slide)" in deck, deck
    deck = rt.make_report(run, fmt="pptx", pages=3)
    assert "(1 run, 3 slides)" in deck and "no slide" not in deck, deck


def test_records_say_what_a_card_asked_where_its_title_doesnt():
    """The day record, the events feed and the digest read 'Send raw command?' without its command, 'Undo: Approve
    drive change on smu?' without its change, and 'Keep this notebook entry?' without the entry."""
    from labharness.agent.runtime import event_line
    from labharness.reports.collect import Collector

    def ask(request, answer="approved"):
        return {"type": "ask", "wall": "2026-12-22T09:00:00", "by": "agent", "answer": answer, "request": request}
    said = lambda r: event_line(ask(r)).split(": ", 1)[1]   # noqa: E731
    assert said("Send raw command?\n  - smu: OUTP ON") == "Send raw command? smu: OUTP ON"
    assert said("Undo: Approve drive change on smu?\n  - smu.V 3 V → 0 V; it applies") == "Undo: smu.V 3 V → 0 V; " \
                                                                                           "it applies"
    assert said("Change a setting on lockin?\n  - lockin.tc: 100 ms → 1 s") == "Change a setting on lockin? lockin." \
                                                                               "tc: 100 ms → 1 s"
    assert said("Keep this notebook entry?\n  - GaAs lifetime\n  - the body") == "Keep this notebook entry? GaAs " \
                                                                                 "lifetime"
    assert said("Run plan x: 3 points, ~5 s\n  - smu.output: now off") == "Run plan x: 3 points, ~5 s"
    line = Collector(None, None, lambda r: None, lambda: [], event_line)._line(
        ask("Undo: Approve drive change on smu?\n  - smu.V 3 V → 0 V; it applies", "declined"))[1]
    assert line == "Undo: Approve drive change on smu? smu.V 3 V → 0 V: declined (asked by Kelvin's AI)", line


def test_the_digest_cites_a_runs_key_result_as_reports_pick_it_and_lists_a_refused_command(rt):
    """Adeyemi's digest cited her field sweep by its vertex, 'minimum 9.6908 ± 0.0032 µV', where reports lead with
    '+108 % at 2 T', and left out her interlock refusal, a 'command' event."""
    pytest.importorskip("numpy")   # the result it cites is the automatic analysis's, which is NumPy's
    from labharness import protection
    rt.mount(None, {"id": "d7", "name": "BLG-D7", "protection": protection.normalize(GATE, rt.lab)})
    # (settled past 5 × lockin.tc: a run its own issues question heads nothing, chart.run_headlines)
    assert "done" in rt.run("plan: field\nsetup: {lockin.amplitude: 0.1}\nsweep: {magnet.B: {from: 0, to: 1, step: "
                            "0.1}}\nsettle: 0.6\nmeasure: [lockin.X]\n")
    assert "done" in rt.run("plan: gate\nsetup: {lockin.amplitude: 0.1, smu.output: true}\nsweep: {smu.V: {from: 0, "
                            "to: 3, step: 0.1}}\nsettle: 0.6\nmeasure: [lockin.X, smu.I]\n")
    assert rt.set("smu", "V", 1000).startswith("refused")
    said = rt.digest("7d")
    field, gate = rt.pick_runs(last=2)
    # who ran it too (provenance.people_said: nobody signed in, so what submitted it), then its key result
    assert "[run:%s] field, done, submitted by Kelvin's AI: 20.0 %% change at magnet.B = 1 T, lockin.X" % field \
        in said, said
    # the centre with the ± and the digits its uncertainty sets (the owner, 2026-12-23), as reports write it
    assert re.search(r"\[run:%s\] gate, done, submitted by Kelvin's AI: 1\.\d{4,6} ± 0\.0000\d+ V center, lockin\.X"
                     % gate, said), said
    safety = said.split("- safety and approvals:")[1]
    assert "refused: smu.V 1 kV (1000 V) is outside" in safety, said


def test_a_queued_runs_report_credits_only_the_cards_its_provenance_does(rt):
    """Sam ran 'gate sweep in field' directly, then queued it: the queued runs' reports listed the direct run's
    auto-approved card besides the queue's, which run_provenance rightly left out."""
    assert "done" in rt.run(IV)
    assert rt.queue_add(IV).startswith("added")
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(120)
    queued = rt.pick_runs(last=1)[-1]
    part = rt._collector().run(queued, rt.gate.log.events())
    asked = [text for _, text in part.events if text.startswith("Run ")]
    assert asked and all(text.startswith("Run the queue") for text in asked), part.events
    said = rt.run_provenance(queued)
    assert "Run plan iv:" not in said, said


def test_key_numbers_leave_out_the_reading_a_run_guarded_on():
    """Mei's Dirac sweep: '1.007 ± 0.002 pA/V slope, smu.I', its gate leakage guard, came second, where the
    quadrature had been."""
    from labharness.reports.chart import Table, picks
    q = ["Quantity", "Value"]
    peak = Table(q, [["center", "1.500 V"], ["FWHM", "1.600 V"]], "lockin.X vs smu.V (peak)")
    leak = Table(q, [["slope", "1.007 ± 0.002 pA/V"]], "smu.I vs smu.V (linear)")
    assert [p[2] for p in picks([peak, leak], ["smu.I"])] == ["lockin.X", "lockin.X"]
    assert picks([leak], ["smu.I"])[0] == ("1.007 ± 0.002 pA/V", "slope", "smu.I")   # a leakage test's own


def test_a_loop_through_both_signs_says_both_extremes(rt):
    """A hysteresis loop 0 → 3 → -3 → 0 V was still 'smu.V 0→0 V'."""
    from labharness.agent.runtime import LabRuntime
    g = lambda v: "%g" % v   # noqa: E731
    assert LabRuntime._path({"from": 0, "to": 0, "min": -3, "max": 3}, g) == "0 → -3…3 → 0"
    assert LabRuntime._path({"from": 0, "to": 0, "min": 0, "max": 3}, g, "→") == "0→3→0"
    assert "done" in rt.run("plan: loop\nsweep: {smu.V: {values: [0, 1.5, 3, 0, -3, 0]}}\nmeasure: [smu.I]\n")
    run = rt.pick_runs(last=1)[-1]
    assert "path: 0 → -3…3 → 0 V" in rt.describe_run(run)
    rt.catalog.add(rt._run_dir(run))
    assert "swept smu.V 0→-3…3→0 V" in rt.find_runs(text="loop"), rt.find_runs(text="loop")
