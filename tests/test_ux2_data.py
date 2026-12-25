"""Data, imports, plots, units, labels and exports: what ten simulated researchers ran into on the virtual lab with
Kelvin 0.3.59 (2026-12-22, second round), kept fixed."""
import math
import re

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("h5py")

from labharness import ScriptedApprover, datatools, imports, plotting  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402


@pytest.fixture
def rt(tmp_path):
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")


def imported(rt, tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    out = rt.import_data(str(path))
    assert out.startswith("imported "), out
    return re.search(r" as run (\S+): ", out).group(1), out


def ran(rt, plan):
    return re.search(r"run (\S+) done", rt.run(plan)).group(1)


# ------------------------------------------------------------------ F003, F012: a tab log after a line of words

def _us_log():
    from datetime import datetime, timedelta
    lines = ["Persistent photoconductivity relaxation, sample B12, T = 10 K, LED off at 12:40:00 PM",
             "Timestamp\tR (Ohm)\tT (K)"]
    t0 = datetime(2018, 3, 12, 12, 40, 0)
    for k in range(121):
        t = t0 + timedelta(seconds=30 * k)
        stamp = "%d/%d/%d %d:%02d:%02d %s" % (t.month, t.day, t.year, t.hour % 12 or 12, t.minute, t.second,
                                              "AM" if t.hour < 12 else "PM")
        lines.append("%s\t%.2f\t%.3f" % (stamp, 1850 + 420 * np.exp(-30 * k / 900.0), 10.0))
    return "\n".join(lines) + "\n"


def test_a_tab_log_after_a_line_of_words_is_split_at_its_tabs(rt, tmp_path):
    """Ngozi: pc_relax_log_US_afternoon.txt (a line of words with '10 K' and '12:40:00 PM' in it, then a tab-separated
    log with US dates across 1 PM) was split at its spaces: the timestamp in three cells, its PM lost, the header's
    names on the wrong columns (r in seconds, t her resistance), and the assessment said 'r rises monotonically from
    0 s to -39.6 ks over timestamp 0 s to 0 s'. The line of words had outvoted every row of the log."""
    (tmp_path / "log.txt").write_text(_us_log(), encoding="utf-8")
    t = imports.read(tmp_path / "log.txt")
    assert (t.x_key, t.x_unit) == ("timestamp", "s") and t.x[-1] == 3600.0   # one hour on, across 1 PM
    assert {k: u for k, (u, _) in t.columns.items()} == {"log.r": "Ohm", "log.temperature": "K"}
    assert t.columns["log.r"][1][0] == pytest.approx(2270.0)
    assert not any("text column" in n for n in t.notes), t.notes
    _, out = imported(rt, tmp_path, "pc_relax_log_US_afternoon.txt", _us_log())
    assert "assessment: r relaxes exponentially" in out, out   # its own name, the file's in no column (0.3.62)


def test_a_tab_log_whose_rows_end_in_a_tab_or_not_is_split_at_its_tabs(tmp_path):
    """Review: two loggers appending to one file, two rows in three ending in a tab. Counted by their cells, the tab
    rows were of two widths and the rows split at spaces of one, so spaces won: x was the resistance (no unit), the
    header split at its spaces and the time column gone, without a note."""
    lines = ["Time (s)\tR (Ohm)\tT (K)"] + ["%d\t%.2f\t4.200%s" % (k, 100 + k, "\t" if k % 3 else "")
                                            for k in range(40)]
    (tmp_path / "ragged_tabs.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    t = imports.read(tmp_path / "ragged_tabs.txt")
    assert (t.x_key, t.x_unit, t.x[-1]) == ("time", "s", 39.0)
    assert {k: u for k, (u, _) in t.columns.items()} == {"ragged_tabs.r": "Ohm", "ragged_tabs.temperature": "K"}


def test_an_import_whose_x_never_changes_says_its_columns_may_be_misread(rt, tmp_path):
    """Ngozi: the analysis reported nonsense ('over timestamp 0 s to 0 s') without a word that the import looked
    broken. An x the same on every row is said first, so the assessment carries it."""
    flat = "day,R (Ohm)\n5,100\n5,101\n5,102\n5,103\n"
    (tmp_path / "flat.csv").write_text(flat, encoding="utf-8")
    t = imports.read(tmp_path / "flat.csv")
    said = "flat.csv: x (day) is the same on all 4 rows, so its columns may be misread: check the file's layout " \
           "(its separator, its header) before using these numbers"
    assert t.notes[0] == said
    _, out = imported(rt, tmp_path, "flat.csv", flat)
    assert said in out.split("\nassessment: ")[1].split("\n")[0], out
    (tmp_path / "ok.csv").write_text("day,R (Ohm)\n5,100\n6,101\n7,102\n", encoding="utf-8")
    assert not imports.read(tmp_path / "ok.csv").notes


# ------------------------------------------------------------------ F038, F098, F142: heat maps and ramps

MAP = ("plan: MR_gate_map\nsetup: {smu.compliance_I: 1.0e-8, smu.output: on, lockin.amplitude: 0.01, magnet.rate: 0.5}"
       "\nsweep:\n  smu.V: {values: [-8, -4, 0, 4, 8]}\n  magnet.B: {ramp: [{to: 0.4, rate: 0.5}, {to: 0, rate: 0.5}], "
       "every: 4}\nmeasure: [magnet.B_actual, lockin.X]\nafter: {smu.V: 0}")
UP_DOWN = ("plan: MR_up_down\nsetup: {lockin.amplitude: 0.01, magnet.rate: 0.5}\nsweep:\n  magnet.B: {ramp: [{to: 0.4, "
           "rate: 0.5}, {to: 0, rate: 0.5}], every: 4}\nmeasure: [magnet.B_actual, lockin.X]")


@pytest.fixture
def drawn(monkeypatch):
    figs = []
    real = plotting.to_png
    monkeypatch.setattr(plotting, "to_png", lambda fig: figs.append(fig) or real(fig))
    return figs


def test_a_heat_maps_unit_converts_its_values_and_the_caption_says_its_labels_unit(rt, drawn):
    """Tomás: heat_map unit µV on lockin.X (in V) captioned 'lockin.X (µV) ... 1.016 to 5.179' while the PNG's color
    bar read pV (uV: '×10⁻⁶ uV'): the unit's name replaced V and the values stayed in volts. Without a unit, the
    caption said '(V)' beside labels in µV."""
    run = ran(rt, MAP)
    _, text = datatools.plot_runs(rt, heat_map={"run": run, "x": "magnet.B_actual", "y": "smu.V", "z": "lockin.X",
                                                "unit": "µV"})
    heat = drawn[-1].panels[0].heat
    top, bottom, unit = plotting._heat_labels(np, heat)
    assert unit == "µV" and 0.5 < float(bottom) < float(top) < 10, (top, bottom, unit)
    assert "lockin.X (µV) as color (dark purple %s to yellow %s)" % (bottom, top) in text, text
    assert all(0.5 < float(label) < 10 for _, label in plotting._heat_ticks(np, heat))
    _, text = datatools.plot_runs(rt, heat_map={"run": run, "x": "magnet.B_actual", "y": "smu.V", "z": "lockin.X",
                                                "unit": "nV"})
    assert plotting._heat_labels(np, drawn[-1].panels[0].heat)[2] == "nV" and "lockin.X (nV)" in text
    _, text = datatools.plot_runs(rt, heat_map={"run": run, "x": "magnet.B_actual", "y": "smu.V", "z": "lockin.X"})
    assert "lockin.X (µV) as color" in text and "(V) as color" not in text, text
    with pytest.raises(datatools.ToolError, match="lockin.X is in V, which can't be shown in K"):
        datatools.plot_runs(rt, heat_map={"run": run, "x": "magnet.B_actual", "y": "smu.V", "z": "lockin.X",
                                          "unit": "K"})


def test_a_heat_map_of_a_field_ramp_has_no_gaps_where_every_point_was_measured(rt):
    """Tomás: a heat map of a field ramp at five gates, all 610 points recorded, said '12 points not measured (gray)'
    in stripes near 0 T: the field read 0.0333333333334 T on one gate's ramp and 0.0333333333333 on the next, each its
    own column. Values a float's rounding apart are one; readings that never land on the same values twice go onto
    the ramp's step."""
    run = ran(rt, "plan: MR_gate_map_2K\nsetup: {smu.compliance_I: 1.0e-8, smu.output: on, lockin.amplitude: 0.01, "
                  "lockin.tc: 0.3, magnet.rate: 0.5}\nsweep:\n  smu.V: {values: [-8, -4, 0, 4, 8], settle: 5}\n  "
                  "magnet.B: {ramp: [{to: 2, rate: 0.5}, {to: 0, rate: 0.5}], every: 4}\nmeasure: [magnet.B_actual, "
                  "lockin.X, lockin.Y, smu.I, tc.T_sample]\nafter: {smu.V: 0}")   # as Tomás ran it: 610 points
    _, text = datatools.plot_runs(rt, heat_map={"run": run, "x": "magnet.B_actual", "y": "smu.V", "z": "lockin.X"})
    assert "61 x 5 points" in text, text
    assert "not measured" not in text, text
    from labharness import pictures
    rows = [{"g": g, "b": b + noise, "z": g + b} for g in (0.0, 1.0, 2.0)
            for b, noise in zip([0.0, 0.1, 0.2, 0.3, 0.2, 0.1, 0.0], np.random.default_rng(int(g)).normal(0, 1e-3, 7))]
    outs, ins, z, step = pictures.grid_binned(rows, "g", "b", "z")
    assert step == pytest.approx(0.1, abs=0.01) and len(ins) == 4 and not np.isnan(z).any()
    stepped = [{"g": g, "b": b, "z": 1.0} for g in (0.0, 1.0) for b in (0.0, 0.1, 0.5)]   # a stepped sweep: as it is
    assert pictures.grid_binned(stepped, "g", "b", "z")[1:] == ([0.0, 0.1, 0.5], pytest.approx(np.ones((2, 3))), None)


def test_a_ramps_readings_stay_as_measured_where_no_caption_says_they_were_binned():
    """Review: every grid was binned, so analyze_map and look_at took a field ramp 0 -> 2 -> 0 T at nine gates, read as
    it moved, as one structured map, each way up hidden under its way down ('a dip at smu.V = 602 ± 129675 µV', no
    hysteresis said), and said nothing of it. Only plot_runs' heat map bins, and its caption says so."""
    from labharness import pictures
    from labharness.analysis import analyze_run
    rng = np.random.default_rng(3)
    up = np.linspace(0, 2, 31)
    rows = []
    for g in np.linspace(-8, 8, 9):
        for k, b in enumerate(np.concatenate([up, up[::-1][1:]])):
            z = 1e-6 * (1 + (0.1 + 0.02 * abs(g)) * b ** 2) + (2e-8 if k >= len(up) else 0.0) + rng.normal(0, 1e-9)
            rows.append({"i": len(rows), "t": 4.0 * len(rows), "smu.V": float(g),
                         "magnet.B_actual": float(b + rng.normal(0, 2e-4)), "lockin.X": z})
    assert len(pictures.grid_of(rows, "smu.V", "magnet.B_actual", "lockin.X")[1]) == len(rows)   # as measured
    assert pictures.grid_binned(rows, "smu.V", "magnet.B_actual", "lockin.X")[3] == pytest.approx(2 / 30, rel=0.05)
    a = analyze_run(rows, [{"key": "smu.V", "unit": "V", "kind": "instrument"},
                           {"key": "magnet.B_actual", "unit": "T", "kind": "ramp"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"}], {"status": "done"})
    assert "structured map" not in {s["kind"] for s in a["series"]}, a["assessment"]
    assert any("hysteresis" in i for i in a["issues"]), a["issues"]


def test_a_log_sweeps_lowest_values_are_columns_of_their_own():
    """Review: values were one column when a billionth of the axis' span apart, not of their own size: a stepped
    sweep from 1 mHz to 1 MHz, 10 a decade, put 1.26, 1.58 and 2 mHz in the 1 mHz column, and lost their points."""
    from labharness import pictures
    f = np.logspace(-3, 6, 91).tolist()
    rows = [{"g": g, "f": v, "z": 10 * g + k} for g in (0.0, 1.0, 2.0) for k, v in enumerate(f)]
    outs, ins, z = pictures.grid_of(rows, "g", "f", "z")
    assert ins == f and int(np.isfinite(z).sum()) == len(rows)
    near = [{"g": g, "f": v * (1 + 3e-12 * g), "z": 1.0} for g in (0.0, 1.0) for v in f]   # a float's rounding apart
    assert len(pictures.grid_of(near, "g", "f", "z")[1]) == len(f)
    back = [{"g": g, "b": b, "z": 1.0} for g, zero in ((0.0, 0.0), (1.0, 1.3e-14), (2.0, 1.9e-14))   # a ramp back to 0
            for b in (zero, 0.5, 1.0, 2.0)]
    assert pictures.grid_of(back, "g", "b", "z")[1] == [0.0, 0.5, 1.0, 2.0]


def test_a_ramp_there_and_back_is_drawn_as_its_way_up_and_its_way_down(rt):
    """Tomás: look_at drew MR_2K_up_down's field ramp to 2 T and back in one color, as one curve (a back: true sweep's
    legs were told apart, a ramp's weren't)."""
    run = ran(rt, UP_DOWN)
    (c,) = [c for c in rt._collector().run(run, []).charts if c.title == "lockin.X"]
    up, down = [s for s in c.series if not s.fit]
    assert (up.name, down.name) == ("up", "down")
    assert up.xs == sorted(up.xs) and down.xs == sorted(down.xs, reverse=True)
    _, caption = rt.look(run)
    assert "2 curves: up blue, down orange" in caption, caption
    one_way = ran(rt, UP_DOWN.replace("plan: MR_up_down", "plan: MR_up").replace(", {to: 0, rate: 0.5}", ""))
    (c,) = [c for c in rt._collector().run(one_way, []).charts if c.title == "lockin.X"]
    assert [s.name for s in c.series if not s.fit] == ["lockin.X"]


# ------------------------------------------------------------------ F058: the chain's R_xx in the exported files

CHAIN = {"excitation": {"source": "lockin.amplitude", "form": "rms", "series_resistor": 10e6},
         "readings": {"lockin.X": {"gain": 100, "name": "R_xx"}}}
SWEEP = ("plan: gate_sweep\nsetup: {lockin.amplitude: 0.05, smu.output: on}\nsweep: {smu.V: {from: 0, to: 2, "
         "points: 21}}\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0}")


def test_the_exported_files_hold_the_chains_named_reading_in_ohms(rt):
    """Ngozi: data.csv's header was 'i,t (s),tc.T_sample (K),lockin.X (V),lockin.Y (V)', though the report and
    every fit used R_xx in Ω: a collaborator had to redo the V/I conversion by hand."""
    import csv
    import zipfile
    from labharness import rundata
    rt.mount(None, {"id": "b12", "name": "B12"})
    rt.measurement_chain(chain=CHAIN)   # 50 mV rms through 10 MΩ: 5 nA; gain 100
    run = ran(rt, SWEEP)
    folder = rt._run_dir(run)
    x = rundata.columns(folder).numbers["lockin.X"]
    datatools.export_run(rt, run, "csv")
    rows = list(csv.reader((folder / "data.csv").read_text(encoding="utf-8-sig").splitlines()))
    assert rows[0][-1] == "R_xx (Ω)" and "lockin.X (V)" in rows[0], rows[0]
    assert [float(r[-1]) for r in rows[1:]] == pytest.approx(x / 100 / 5e-9, rel=1e-12)
    datatools.export_run(rt, run, "npz")
    data = np.load(folder / "data.npz")
    assert data["R_xx"] == pytest.approx(x / 100 / 5e-9, rel=1e-12)
    datatools.export_run(rt, run, "xlsx")
    with zipfile.ZipFile(folder / "data.xlsx") as z:
        sheet, about = z.read("xl/worksheets/sheet1.xml").decode(), z.read("xl/worksheets/sheet2.xml").decode()
    assert "R_xx (Ω)" in sheet and "from the measurement chain: R_xx = lockin.X / gain 100 / I" in about


# ------------------------------------------------------------------ F052, F085, F129: units of variables and fits

DELAY = ("plan: pp_delay\nsetup: {laser.power: 20 mW, laser.shutter: open}\nsweep:\n  delay: {from: -2 ps, to: 50 ps, "
         "step: 250 fs}\nsets: {stage.position: \"25 + delay/6.6713\"}\nmeasure: [lockin.X]\n"
         "after: {laser.shutter: closed, laser.power: 0 mW}")


def test_a_plan_variable_written_in_picoseconds_is_in_picoseconds(rt):
    """Kenji: sweep {delay: {from: -2 ps, to: 50 ps, step: 250 fs}} was 'needs from, to and a nonzero step or points
    ...; sets.stage.position: delay is not swept'; written as bare numbers, delay_ps had no unit, so its slopes read
    'V/1' and a fit's tau had no ps. A variable takes the unit its values are written in."""
    assert rt.validate(DELAY).startswith("ok: pp_delay, 209 points"), rt.validate(DELAY)
    run = ran(rt, DELAY)
    from labharness import rundata
    folder = rt._run_dir(run)
    assert rundata.columns(folder).numbers["delay"][:3].tolist() == [-2.0, -1.75, -1.5]
    assert rundata.columns(folder).numbers["stage.position"][0] == pytest.approx(25 - 2 / 6.6713)
    assert "key: delay\n  unit: ps" in rt.describe_run(run)
    _, text = datatools.fit_run(rt, run, "a*exp(-x/tau) + c", x="delay", y="lockin.X", keep=False,
                                start={"a": 1e-6, "tau": 5, "c": 0})
    assert re.search(r"tau = .* [fpnµm]?s\n", text), text   # in a time (on the lab's noise, its fit may fail)
    said = rt.validate(DELAY.replace("step: 250 fs", "step: 0"))   # its own error, never "delay is not swept"
    assert said.startswith("invalid plan: sweep.delay: needs from, to") and "not swept" not in said, said
    said = rt.validate(DELAY.replace("250 fs", "250 K"))
    assert said == "invalid plan: sweep.delay.step: '250 K' isn't a number in ps", said
    assert rt.validate(DELAY.replace("from: -2 ps, to: 50 ps, step: 250 fs", "from: -2, to: 50, step: 0.25, "
                                     "unit: ps")).startswith("ok: pp_delay, 209 points")
    bare = ran(rt, DELAY.replace("plan: pp_delay", "plan: pp_bare").replace(" ps", "").replace("250 fs", "0.25"))
    assert "V/1" not in rt.analyze(bare) and "1/1" not in rt.analyze(bare)
    from labharness import analysis, fitting
    assert analysis._per("V", "") == fitting._per("V", "") == "V" and analysis._per("", "s") == "1/s"


def test_an_expression_fits_parameters_have_the_units_its_form_fixes_also_on_a_db_trace(rt):
    """Priya: her own Lorentzian in dB, 10*log10(p0 + A/(1 + (2*(x - x0)/w)**2)), gave 'x0 = (3.999950 ±
    0.000029)e9' and 'w = (3.28 ± 0.65)e5': an expression's parameters had no units in fit_run, and in the report a
    dB y made its form contradict itself, so none."""
    f = np.linspace(3.999e9, 4.001e9, 201)
    y = 10 * np.log10(1e-4 + 0.03 / (1 + (2 * (f - 4e9) / 7e5) ** 2)) + np.random.default_rng(1).normal(0, 0.01, 201)
    _, text = datatools.fit_run(rt, model="10*log10(p0 + A/(1 + (2*(x - x0)/w)**2))", x_values=f.tolist(),
                                y_values=y.tolist(), x_unit="Hz", y_unit="dB",
                                start={"p0": 1e-4, "A": 0.03, "x0": 4e9, "w": 7e5})
    assert re.search(r"\n  x0 = \S+ ± \S+ GHz\n", text) and re.search(r"\n  w = \S+ ± \S+ kHz", text), text
    from labharness import units
    assert units.model_units("10*log10(p0 + A/(1 + (2*(x - x0)/w)**2))", ["p0", "A", "x0", "w"], "Hz", "dB") == \
        {"p0": "", "A": "", "x0": "Hz", "w": "Hz"}


def test_a_form_linear_in_db_keeps_its_parameters_db(rt):
    """Review: y's unit was dropped whenever it was dB, so a form linear in it lost the units it had: the report's kept
    fit of 'c + A/(1 + ((x - x0)/w)**2)' on vna.S21 read 'c -40.02 ± 0.03' and 'A 24.94 ± 0.12', and a + b*x had no
    dB/Hz slope. Only a form that can't be in dB (10*log10(...)) does without it."""
    from labharness import units
    assert units.model_units("a + b*x", ["a", "b"], "Hz", "dB") == {"a": "dB", "b": "dB/Hz"}
    run = ran(rt, RES)
    datatools.fit_run(rt, run, "c + A/(1 + ((x - x0)/w)**2)", y="vna.S21", row=0, name="own_lor",
                      start={"c": -15, "A": -25, "x0": 4e9, "w": 2e5})
    (table,) = [t for t in rt._collector().run(run, []).results if t.title.startswith("Kept fit")]
    # by its parameter: a lead the run's recipe names reads "resonance frequency (x0)" (Reports III)
    shown = dict((re.sub(r"^.* \((\w+)\)$", r"\1", r[0]), r[1]) for r in table.rows)
    assert shown["c"].endswith(" dB") and shown["A"].endswith(" dB") and shown["x0"].endswith("Hz"), table.rows


# ------------------------------------------------------------------ F086, F114, F120, F123, F125: labels and units

GATE = ("plan: gate\nsetup: {lockin.amplitude: 0.05, smu.output: on}\nsweep: {smu.V: {from: 0, to: 3, points: 61}}\n"
        "settle: 0.5\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0}")


def test_two_curves_names_are_listed_never_divided_and_the_y_axis_stays_near_the_data(rt):
    """Kenji: curves y '(scan1.x + scan2.x + scan3.x) / 3' and 'scan1.x', no y_label, gave the axis
    '(scan1.x + scan2.x + scan3.x) / 3 / scan1.x (µV)', which reads as a division by scan1.x; and data from -0.66 to
    11.7 had an axis from -5 to 15."""
    run = ran(rt, GATE)
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "lockin.X / 3", "unit": "µV"},
                                       {"run": run, "y": "lockin.X", "unit": "µV"}])
    assert text.startswith("Plot: lockin.X / 3; lockin.X (µV) vs smu.V (V)"), text
    ax = plotting.axis([-0.66, 11.72], "µV", "y", False, pad=True)
    assert -1.5 < ax.lo < -0.66 and 11.72 < ax.hi < 13 and ax.ticks == [0, 5, 10], (ax.lo, ax.hi, ax.ticks)
    ax = plotting.axis([0.1, 0.95], "V", "y", False, pad=True)   # a round end that costs little room: kept
    assert (ax.lo, ax.hi) == (0.0, pytest.approx(1.0))


def test_a_chains_reading_is_said_by_its_name_and_a_kept_fits_axis_by_its_quantity(rt):
    """Mei: the run's reply said 'lockin.X [peak]: ... height 8.72038 kΩ' (the raw column, the converted unit), the
    report's tables 'lockin.X vs smu.V' beside the R_xx plot, and its kept fit's y axis read 'Kept fit
    "graphene_hBN30nm" (kΩ)' instead of R_xx."""
    from labharness.reports import chart, pdf
    rt.mount(None, {"id": "gr01", "name": "Gr01"})
    rt.measurement_chain(chain=CHAIN)
    out = rt.run(SWEEP)
    run = re.search(r"run (\S+) done", out).group(1)
    assert re.search(r"\nR_xx \[\w+\]: .*Ω", out) and "\nlockin.X [" not in out, out
    part = rt._collector().run(run, [])
    assert any(t.title.startswith("R_xx vs smu.V") for t in part.results), [t.title for t in part.results]
    assert not any(t.title.startswith("lockin.X vs") for t in part.results)
    datatools.fit_run(rt, run, "quadratic", x="smu.V", y="R_xx", name="dirac")
    (kept,) = [c for c in rt._collector().run(run, []).charts if c.title.startswith("Kept fit")]
    assert kept.y_key == "R_xx" and chart.y_title(kept, "kΩ") == "Kept fit “dirac”: R_xx (kΩ)"
    assert chart.layout(kept, 300, 200, pdf.measure).title.startswith("Kept fit “dirac”: R_xx (")
    c = pdf.Canvas()
    pdf.plot(c, kept, 0, 0, 300)
    said = b" ".join(c.ops)
    assert re.search(rb"Tm /F\d+ [\d.]+ Tf \(R_xx \\\(", said) and b"Kept fit" not in said, said   # up the y axis


def test_a_lock_ins_y_stays_out_of_the_key_numbers_beside_its_x_named_by_its_chain(rt):
    """Review: once X's table was titled by its chain's name (R_xx vs smu.V), nothing matched lockin.Y to its X, and
    lockin.Y's centre, width and height were half the report's key numbers again (Mei's 'lockin.Y centre led
    reports')."""
    from labharness.reports.chart import picks
    rt.mount(None, {"id": "gr01", "name": "Gr01"})
    rt.measurement_chain(chain=CHAIN)
    run = ran(rt, SWEEP.replace("from: 0, to: 2, points: 21", "from: -3, to: 3, points: 61")
              .replace("[lockin.X, smu.I]", "[lockin.X, lockin.Y, smu.I]"))
    part = rt._collector().run(run, [])
    assert any(t.title.startswith("lockin.Y vs") for t in part.results)   # still shown, never a key number
    found = picks(part.results, part.guards)
    assert found and {q for _, _, q in found} == {"R_xx"}, found


def test_a_seconds_axis_is_drawn_in_minutes_or_hours_when_asked(rt):
    """Ngozi: x_unit 'min' on a column in seconds was 'not drawn: timestamp: s can't be shown in min'; she faked it
    with timestamp/60, which drew a 'no unit of its own' warning for each curve."""
    run = ran(rt, GATE)
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "t", "y": "lockin.X"}], x_unit="min")
    m = re.match(r"Plot: lockin\.X \(µV\) vs t \(min\); x from (\S+) min to (\S+) min,", text)
    from labharness import rundata, units
    t = rundata.columns(rt._run_dir(run)).numbers["t"]
    assert m and float(m.group(2)) == pytest.approx(t.max() / 60, rel=1e-4) and "no unit" not in text, text
    assert units.factor("s", "h") == pytest.approx(1 / 3600) and units.factor("min", "ms") == 60000
    with pytest.raises(ValueError, match="s can't be shown in K"):
        units.factor("s", "K")


def test_a_figures_units_are_spelled_and_its_fits_share_one_legend_entry(rt, drawn):
    """Ngozi: her publication figure's axis read 'Resistance (kOhm)', and its legend ran to two rows with each kept
    fit's name ('B12, other lab (2019) fit (RT_hyperbolic)'); each fit is drawn in its curve's color, so one dashed
    'fits' entry says them all (the caption still names each)."""
    a = ran(rt, GATE)
    b = ran(rt, GATE.replace("plan: gate", "plan: gate2").replace("to: 3", "to: 2.5"))
    for run in (a, b):
        datatools.fit_run(rt, run, "lorentzian", y="lockin.X", name="peak")
    _, text = datatools.plot_runs(rt, [{"run": a, "y": "lockin.X", "label": "first", "style": "points", "fit": "peak"},
                                       {"run": b, "y": "lockin.X", "label": "second", "style": "points", "fit": "peak"}],
                                  y_label="Signal")
    words = [op[3] for op in plotting.layout(drawn[-1])[0] if op[0] == "text"]
    assert "first" in words and "second" in words and "fits" in words, words
    assert not any("lorentzian fit" in w for w in words) and "first lorentzian fit" in text
    assert "the fit peak kept with %s" % a in text, text   # the caption names each kept fit (0.3.63: not the legend)
    _, text = datatools.plot_runs(rt, [{"run": a, "y": "smu.V / smu.I", "unit": "kOhm", "where": "smu.V > 0"}])
    assert "(kΩ)" in text and "kOhm" not in text, text


# ------------------------------------------------------------------ F129: a trace's extremes; a run of a trace alone

RES = ("plan: res\nsetup: {vna.rf: on, vna.f_start: 3.99e9, vna.f_stop: 4.01e9, vna.points: 2001}\n"
       "sweep: {vna.power: {values: [-30]}}\nmeasure: [vna.S21]")


def test_a_traces_extremes_are_said_at_their_frequency_and_a_trace_only_run_is_fitted_on_its_trace(rt):
    """Priya: get_value vna.S21 said 'min -41.53 dB at #1852; max -14.13 dB at #999' (points, not frequencies), and
    fit_run with no y on a run that measured only S21 said 'measured no scalar column: say y'."""
    run = ran(rt, RES)
    said = rt.get("vna", "S21")
    m = re.search(r"min \S+ dB at (\d\.\d{5}) GHz \(#(\d+)\); max \S+ dB at (\d\.\d{5}) GHz \(#(\d+)\)", said)
    assert m, said   # to the step between points: 10 kHz
    assert float(m.group(1)) == pytest.approx(3.99 + 0.02 * int(m.group(2)) / 2000, abs=1e-5)
    assert float(m.group(3)) == pytest.approx(3.99 + 0.02 * int(m.group(4)) / 2000, abs=1e-5)
    assert "GHz (#" in rt.trace(run, 0, "vna.S21", 10).split("\n")[0]
    _, text = datatools.fit_run(rt, run, "lorentzian", keep=False)
    assert "vna.S21 vs frequency: lorentzian fit" in text and "say y" not in text, text
    _, text = datatools.plot_runs(rt, [{"run": run}])
    assert "vna.S21" in text and "say y" not in text, text


# ------------------------------------------------------------------ F111: a lock-in's X leads over its Y

def test_an_imported_lock_ins_x_leads_its_assessment_over_its_quadrature(rt, tmp_path):
    """Kenji: three pump-probe scans (X, the transient; Y, 5 % of it and noise) imported with the assessment led by
    'scan1.y is linear in stage_position (R² 0.1172)', the weak quadrature, rather than the X transient."""
    import math
    rng = np.random.default_rng(7)
    x = np.round(np.arange(24.7, 32.5 + 1e-9, 0.025), 4)
    sig = 0.35 / (2 * math.sqrt(2 * math.log(2)))
    t = (x - 25.0) * 6.6713
    y = np.array([6 * math.exp(sig ** 2 / (2 * 8.5 ** 2) - ti / 8.5) * math.erfc((sig ** 2 / 8.5 - ti) /
                                                                                (sig * math.sqrt(2))) for ti in t])
    y = y + 0.2 + rng.normal(0, 0.3, size=y.size)
    yq = 0.05 * y + rng.normal(0, 0.3, size=y.size)
    text = "# pump 800 nm, probe 400 nm\nstage position (mm),X (uV),Y (uV)\n" + "".join(
        "%.4f,%.5f,%.5f\n" % row for row in zip(x, y, yq))
    _, out = imported(rt, tmp_path, "scan1.csv", text)
    assert out.split("\nassessment: ")[1].startswith("x "), out   # its X, named bare since 0.3.62, beside its y
    from labharness.analysis import analyze_run
    rows = [{"i": i, "f.V": v, "lockin.X": 1e-6 * (1 + 0.01 * i), "lockin.Y": 1e-9 * i ** 2 / 50}
            for i, v in enumerate(np.linspace(0, 1, 21))]
    a = analyze_run(rows, [{"key": "f.V", "unit": "V", "kind": "instrument"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"}, {"key": "lockin.Y", "unit": "V",
                                                                       "kind": "scalar"}], {"status": "done"})
    assert a["assessment"].startswith("lockin.X "), a["assessment"]   # a line, beside its Y's parabola


# ------------------------------------------------------------------ F124: a date and its clock, as one time

def test_a_date_and_its_clock_are_one_time_named_for_the_clock(rt, tmp_path):
    """Ngozi: B12_RT_cooldown_oldcryo.csv (Date,Time,T (K),R (Ohm)) ran on 'date', so its plots read 'date (ks)' for
    the seconds of a cooldown. Joined, the two columns are named for the clock; with no header, as before."""
    log = "Date,Time,T (K),R (Ohm)\n" + "".join("2019-03-14,23:%02d:00,%.2f,%.1f\n" % (40 + k, 40 - k, 1700 + 30 * k)
                                                 for k in range(10))
    run, out = imported(rt, tmp_path, "B12_RT_cooldown_oldcryo.csv", log)
    # the cooldown's T is its x (0.3.62: the one column that moves one way through it), the joined clock a column
    assert " points of temperature (K), columns time, r" in out and \
        "date and time, as seconds from 2019-03-14 23:40:00" in out, out
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "time", "y": "r"}])
    assert "vs time (s)" in text and "date" not in text.split("\n")[0], text
    # without an x, the run's own, as fit_run, look_at and the reports take it
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "r"}])
    assert "vs temperature (K)" in text, text
    assert "measured_at: '2019-03-14T23:40:00.000'" in rt.describe_run(run)


def test_a_cooldowns_hours_are_drawn_in_hours(rt, tmp_path):
    """Review (F124): look_at and the reports drew a 10 h cooldown on 'time (ks)', 0 to 36. Seconds that would read
    ks are drawn in minutes, hours or days; a short run keeps its seconds."""
    from datetime import datetime, timedelta
    t0 = datetime(2019, 3, 14, 13, 0, 0)
    # the thermometer relaxes as a cooldown's does; said to be a time series, the clock stays its axis (0.3.62: else
    # the one column that moves one way through it, its T, would be)
    log = "Date,Time,T (K),R (Ohm)\n" + "".join("%s,%.2f,%.1f\n" % ((t0 + timedelta(minutes=10 * k)).strftime(
        "%Y-%m-%d,%H:%M:%S"), 4 + 296 * math.exp(-k / 15), 1700 + 30 * k) for k in range(61))
    (tmp_path / "B12_RT_cooldown_oldcryo.csv").write_text(log, encoding="utf-8")
    out = rt.import_data(str(tmp_path / "B12_RT_cooldown_oldcryo.csv"), analysis={"type": "time series"})
    run = re.search(r" as run (\S+): ", out).group(1)
    (c,) = [c for c in rt._collector().run(run, []).charts if c.title.split(" vs ")[0] == "r"]
    assert c.x_unit == "h" and max(c.series[0].xs) == pytest.approx(10.0), (c.x_unit, max(c.series[0].xs))
    _, caption = rt.look(run, "r")
    assert "vs time (h); x from 0 h to 10 h" in caption, caption
    short = ran(rt, GATE)
    assert all(c.x_unit != "h" for c in rt._collector().run(short, []).charts)
    from labharness.reports import chart
    two = chart.Chart("x", "t", "s", "V", [chart.Series("x", [0.0, 3000.0], [1.0, 2.0])])
    assert (chart.clocked(two).x_unit, chart.clocked(two).series[0].xs) == ("min", [0.0, 50.0])


def test_two_figures_made_in_one_second_under_one_name_are_both_kept(rt, monkeypatch):
    """Review: plot_runs named its files by the second and the name, so a second figure 'cmp' made in the same second
    replaced the first's PNG and record, while both replies named the same file and rebuild_figure drew the second."""
    from datetime import datetime
    from pathlib import Path

    class Still(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 22, 12, 0, 0)
    monkeypatch.setattr(datatools, "datetime", Still)
    run = ran(rt, GATE)
    said = [datatools.plot_runs(rt, [{"run": run, "y": y}], name="cmp", formats=["png", "svg"])[1]
            for y in ("lockin.X", "smu.I")]
    records = [re.search(r"its record: (\S+)\.json", s).group(1) for s in said]
    assert records[0] != records[1] and all(r.startswith("20261222-120000-cmp") for r in records), records
    files = [re.search(r"saved: (.+)\n", s).group(1).split("; ") for s in said]
    assert not set(files[0]) & set(files[1]) and all(Path(f).is_file() for f in files[0] + files[1]), files
    _, text = datatools.rebuild_figure(rt, records[0])
    assert re.search(r"\nPlot: lockin\.X \(", text) and "smu.I" not in text, text


# ------------------------------------------------------------------ F127: run_python's plot()

def test_run_pythons_plot_draws_error_bars_and_a_failed_fit_without_scipy_names_fit_run(tmp_path, monkeypatch):
    """Priya: run_python had no scipy (curve_fit: NameError), and plot() had no error bars, so a flat Q against
    photon number looked like it fell. plot() takes (x, y, label, yerr); the answer names fit_run when SciPy is
    missing and the code failed."""
    import importlib.util
    from pathlib import Path
    from labharness import sandbox
    path = Path(plotting.__file__).parent / "data" / "sandbox" / "kelvin_sandbox.py"
    spec = importlib.util.spec_from_file_location("kelvin_sandbox_ux2", path)
    ks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ks)
    ns = ks._namespace({"runs": {}}, str(tmp_path), {"numpy": True})
    figs = []
    monkeypatch.setattr(plotting, "to_png", lambda fig: figs.append(fig) or b"")
    ns["plot"](([1e2, 1e3, 1e4], [5000.0, 5100.0, 4950.0], "Ql", [300.0, 250.0, 280.0]), x_label="photons",
               y_label="Ql", x_log=True)
    (curve,) = figs[-1].panels[0].curves
    assert list(curve.yerr) == [300.0, 250.0, 280.0] and figs[-1].panels[0].y_label == "Ql"
    with pytest.raises(ValueError, match=r"\(x, y, label, yerr\)"):
        ns["plot"](([1], [2], "a", [0.1], "extra"))
    failed = sandbox.Outcome("error", 1.0, tmp_path, available={"numpy": "2", "scipy": None, "lmfit": None})
    assert "(fit_run fits Kelvin's models, or an expression of your own, without them)" in failed.text()
    assert "fit_run" not in sandbox.Outcome("ok", 1.0, tmp_path, available={"scipy": None}).text()
