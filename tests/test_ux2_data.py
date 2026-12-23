"""Data, imports, plots, units, labels and exports: what ten simulated researchers ran into on the virtual lab with
Kelvin 0.3.59 (2026-12-22, second round), kept fixed."""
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
    assert "pc_relax_log_us_afternoon.r relaxes exponentially" in out, out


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
    with pytest.raises(datatools.ToolError, match="lockin.X: V can't be shown in K"):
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
    assert re.search(r"tau = .* [fpn]?s\n", text), text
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
