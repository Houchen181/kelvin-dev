"""One unit system (Kelvin 0.3.64, the units stream): a number is never shown under a unit it isn't in.

A unit asked converts values whose unit is known (V in µV multiplies by 1e6; °C in K adds 273.15) and assume_unit only
takes values with no known unit, the figure then saying the unit is assumed; a temperature is never taken in another
unit as it is. Imports read a header's unit (X_V, delay_ps, T (°C), stage_mm), take one set at import, read a text
file by its bytes whatever its name, skip a folder's files already imported, and pair files on columns named
differently. Log axes are chosen for log-spaced sweeps and for |I| over decades; a figure draws its math glyphs, and
a legend inside the plot never sits on its points.

Each item has a scenario test that replays the persona's call; the truth corpus checks the invariant over every pairing
of a column's unit, a unit asked and assume_unit."""
import re

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("h5py")

from labharness import ScriptedApprover, datatools, imports, plotting  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from labharness.eventlog import RunRecord  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402


@pytest.fixture
def rt(tmp_path):
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")


@pytest.fixture
def drawn(monkeypatch):
    figs = []
    real = plotting.to_png
    monkeypatch.setattr(plotting, "to_png", lambda fig: figs.append(fig) or real(fig))
    return figs


def imported(rt, tmp_path, name, text, **kw):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    out = rt.import_data(str(path), **kw)
    assert out.startswith("imported "), out
    return re.search(r" as run (\S+): ", out).group(1)


def _kenji_scan(k):
    rows = ["# LabVIEW pump-probe v3.2, scan %d" % k, "position_mm,X_V,Y_V"]
    for i in range(40):
        x = 11.55 + 0.4 * i
        v = 1.9e-6 * np.exp(-max(0.0, x - 12.3) / 1.8) * (x > 12.3) + 1e-9 * k
        rows.append("%.4f,%.6e,%.6e" % (x, v, 0.1 * v))
    return "\n".join(rows) + "\n"


# ------------------------------------------------------------------ scenarios: the personas' own calls

def test_W035_F004_F014_imported_X_V_columns_are_volts_and_uV_converts(rt, tmp_path, drawn):
    """Kenji a, c16 and c19: three LabVIEW scans with 'X_V' columns, averaged and drawn in uV under 'Pump-probe signal
    (uV)' in a journal figure. They were drawn as volts under a uV label (ticks 0 to 0.000002); they are volts, and
    uV multiplies by 1e6."""
    paths = []
    for k in (1, 2, 3):
        p = tmp_path / ("pp_scan%d.csv" % k)
        p.write_text(_kenji_scan(k), encoding="utf-8")
        paths.append(str(p))
    out = rt.import_data(";".join(paths), name="GaAs_QW07", x="position_mm", analysis={"type": "pump_probe"})
    assert "pp_scan1.x_v" in out
    run = re.search(r" as run (\S+): ", out).group(1)
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "pp_scan1.x_v, pp_scan2.x_v, pp_scan3.x_v",
                                        "average": True, "unit": "uV"}], y_label="Pump-probe signal (uV)",
                                  style="journal", name="fig_GaAs_QW07_decay")
    assert "converted from V to µV" in text
    assert "as they are" not in text and "assumed" not in text
    ys = np.asarray(drawn[-1].panels[0].curves[0].ys, dtype=float)
    assert 1.5 < np.nanmax(ys) < 2.5   # about 1.9 µV, never 1.9e-6
    # c20: x_v * 1e6 is in µV now (it read 'ppm'), so the label takes it as it is
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "pp_scan1.x_v * 1e6"}], y_label="Signal (µV)")
    assert "ppm" not in text


def test_W041_assume_unit_on_values_with_no_unit_says_assumed_on_the_figure(rt, tmp_path, drawn):
    """Kenji b, c26: bare X_scan columns drawn in µV with assume_unit. The figure carried 'ΔX (µV)' as fact; a unit
    taken as asked is marked assumed on the axis and in the caption, and a kept fit that took the same values in V
    refuses the figure, saying one of them is 10⁶ off."""
    rows = ["stage_mm,X_scan1,X_scan2"] + ["%.4f,%.6e,%.6e" % (21.75 + 0.15 * i, 4e-6 * np.exp(-0.2 * i),
                                                                4.1e-6 * np.exp(-0.2 * i)) for i in range(30)]
    run = imported(rt, tmp_path, "pp_GaAs.csv", "\n".join(rows) + "\n")
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "x_scan1", "unit": "µV", "assume_unit": True}],
                                  y_label="ΔX (µV)")
    assert drawn[-1].panels[0].y_assumed
    assert "ΔX (µV, assumed)" in text
    datatools.fit_run(rt, run, "exponential", y="x_scan1", y_unit="V", assume_unit=True, name="in_volts")
    with pytest.raises(datatools.ToolError, match="one of them is a factor of 1e\\+06 off|one of them is .* off"):
        datatools.plot_runs(rt, [{"run": run, "y": "x_scan1", "unit": "µV", "assume_unit": True, "fit": "in_volts"}])


def test_units_set_at_import_by_rename(rt, tmp_path):
    """A file whose header says no unit takes one at import: rename {"x_scan1": "(V)"}, or a new name with it."""
    rows = ["stage_mm,X_scan1,X_scan2"] + ["%.2f,%.3e,%.3e" % (21 + i, 1e-6 * i, 2e-6 * i) for i in range(10)]
    path = tmp_path / "scan.csv"
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    out = rt.import_data(str(path), rename={"x_scan1": "(V)", "x_scan2": "X2 (V)"})
    assert out.startswith("imported "), out
    run = re.search(r" as run (\S+): ", out).group(1)
    src = datatools.Source(rt, run)
    assert src.units.get("x_scan1") == "V" and src.units.get("X2") == "V"


def test_W053_a_text_file_named_xls_is_read_by_its_bytes(rt, tmp_path):
    """Ngozi a, c25: an old program's tab-separated text saved as .xls was refused as an Excel 97-2003 workbook."""
    text = "Sample\tfilm17-B2\n\nTemperature [K]\tResistance [Ohm]\n" + "".join(
        "%.2f\t%.3f\n" % (300 - 7.5 * i, 428 + 10 * i) for i in range(20))
    run = imported(rt, tmp_path, "film17_B2_warmup_oldprog.xls", text)
    assert "temperature" in rt.describe_run(run)
    ole = tmp_path / "real.xls"
    ole.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600)
    assert "Excel 97-2003" in rt.import_data(str(ole))


def _jena(tmp_path):
    rows = ["Datum;Uhrzeit;T (°C);R (kOhm)"] + ["05.04.2019;09:%02d:00;%s;%s" % (12 + i, str(25 + 5 * i).replace(
        ".", ","), str(round(800 * np.exp(-i / 10.0) + 80, 3)).replace(".", ",")) for i in range(30)]
    path = tmp_path / "Jena_ZnO12_RT.csv"
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def test_W054_F005_F016_celsius_converts_to_kelvin_in_fit_run_and_plot_runs(rt, tmp_path, drawn):
    """Ngozi a, c7 and c14: fit_run and plot_runs with x_unit K on a temperature in °C were refused, with advice
    (assume_unit) that would put 25 °C at 25 K. °C converts with its zero, and no temperature is ever offered to
    assume_unit."""
    out = rt.import_data(str(_jena(tmp_path)), name="Jena ZnO-12 R(T)")
    run = re.search(r" as run (\S+): ", out).group(1)
    _, text = datatools.fit_run(rt, run, "A*exp(Ea/(8.617333262e-5*x))", x="temperature", y="r", x_unit="K",
                                start={"A": 3.0, "Ea": 0.1}, keep=False)
    assert "converted from °C to K" in text and "can't be shown" not in text
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "temperature", "y": "r"}], x_unit="K")
    xs = np.asarray(drawn[-1].panels[0].curves[0].xs, dtype=float)
    assert abs(xs[0] - 298.15) < 1e-6
    with pytest.raises(datatools.ToolError) as e:
        datatools.plot_runs(rt, [{"run": run, "x": "temperature", "y": "r"}], x_unit="mV")
    assert "assume_unit" not in str(e.value)
    with pytest.raises(datatools.ToolError) as e:
        datatools.plot_runs(rt, [{"run": run, "x": "temperature", "y": "r", "assume_unit": True}], x_unit="mV")
    assert "assume_unit" not in str(e.value)


def test_a_folder_import_skips_files_already_imported(rt, tmp_path):
    """Ngozi a, c24: a folder imported after its files made a second run of each (flagged by hand, c33)."""
    folder = tmp_path / "legacy"
    folder.mkdir()
    a = _jena(folder)
    (folder / "LabB.csv").write_text("T (K),R (Ohm)\n" + "".join("%d,%d\n" % (2 + i, 3000 - 10 * i)
                                                                 for i in range(20)), encoding="utf-8")
    first = rt.import_data(str(a))
    run = re.search(r" as run (\S+): ", first).group(1)
    out = rt.import_data(str(folder))
    assert "already imported, by its SHA-256: Jena_ZnO12_RT.csv is run %s" % run in out
    assert out.count("\n\nimported ") == 1 and "imported LabB.csv" in out
    again = rt.import_data(str(folder))
    assert again.startswith("nothing new")


def test_pair_on_takes_a_column_for_each_file(rt, tmp_path):
    """Ngozi: two labs' thermometers named differently (temperature, sample_temp) are paired with pair_on naming
    each file's."""
    a = tmp_path / "laba.csv"
    b = tmp_path / "labb.csv"
    a.write_text("temperature,r\n" + "".join("%d,%d\n" % (2 + i, 3000 - 10 * i) for i in range(20)), encoding="utf-8")
    b.write_text("time,sample_temp,u\n" + "".join("%d,%.1f,%d\n" % (i, 2.5 + i, 50 + i) for i in range(20)),
                 encoding="utf-8")
    for how in ("temperature; sample_temp", "laba.csv: temperature; labb.csv: sample_temp"):
        out = rt.import_data("%s;%s" % (a, b), pair_on=how)
        assert out.startswith("imported "), out
        assert "paired on temperature" in out
    out = rt.import_data("%s;%s" % (a, b), pair_on="temperature")
    assert "labb has no column temperature" in out


def _sweep_run(rt, name, xs, ys, xu="Hz", yu="A", key="smu.I"):
    run_id = "20261225-120000-%s" % name
    rec = RunRecord(run_id, rt.runs.home / run_id, {"plan": name}, "op")
    rec.set_columns({"axes": [{"key": "f", "unit": xu}], "measures": [{"key": key, "unit": yu}]})
    for i, (x, y) in enumerate(zip(xs, ys)):
        rec.add({"i": i, "t": float(i), "f": float(x), key: float(y)})
    rec.finish(status="done", points=len(xs))
    return run_id


def test_log_spaced_sweeps_draw_on_log_axes(rt, drawn):
    """Jordan: a sweep log-spaced over decades (10 Hz to 1 MHz) was drawn on a linear axis; Priya's Qi over decades
    too. A linear sweep stays linear, and x_log: false is kept."""
    xs = np.logspace(1, 6, 26)
    run = _sweep_run(rt, "logsweep", xs, 1.0 / (1 + (xs / 1e3) ** 2) + 1e-4)
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "f", "y": "smu.I"}])
    p = drawn[-1].panels[0]
    assert p.x_log and p.y_log
    assert "x on a log axis: its sweep is log-spaced" in text
    datatools.plot_runs(rt, [{"run": run, "x": "f", "y": "smu.I"}], x_log=False, y_log=False)
    assert not drawn[-1].panels[0].x_log and not drawn[-1].panels[0].y_log
    lin = _sweep_run(rt, "linsweep", np.linspace(0, 10, 26), np.linspace(1, 2, 26))
    datatools.plot_runs(rt, [{"run": lin, "x": "f", "y": "smu.I"}])
    assert not drawn[-1].panels[0].x_log and not drawn[-1].panels[0].y_log


def test_a_current_through_zero_over_decades_draws_as_abs_I_on_a_log_axis(rt, drawn):
    """Ravi: a diode's I(V) through zero over eight decades needs log |I|."""
    v = np.linspace(-1, 0.6, 41)
    i = 1e-12 * (np.exp(v / 0.0259) - 1)
    run = _sweep_run(rt, "diode", v, i, xu="V", yu="A")
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "f", "y": "smu.I"}])
    p = drawn[-1].panels[0]
    assert p.y_log and np.all(np.asarray(p.curves[0].ys) >= 0)
    assert "|smu.I|" in text


def test_legend_inside_sits_where_no_points_are(rt, drawn):
    """Priya: a legend in the top right corner hid the data there; it goes to the corner with no points, or above."""
    xs = np.linspace(0, 10, 50)
    fig = plotting.Figure([plotting.Panel([plotting.Curve(xs, xs, "rising"), plotting.Curve(xs, xs * 0.9, "b")])],
                          "", style=plotting.style_of("", legend="inside"))
    ops, _ = plotting.layout(fig)
    rects = [op for op in ops if op[0] == "rect" and op[5] == "ffffff"][1:]
    assert rects, "a legend box"
    _, lx, ly, w, h, _ = rects[-1]
    left_box = [op for op in ops if op[0] == "line" and len(op[1]) == 2 and op[1][0][0] == op[1][1][0]]
    assert left_box
    plot_left = min(op[1][0][0] for op in left_box)
    assert lx - plot_left < 3 * fig.style.font   # the top left: the curve rises to the top right


def test_math_glyphs_are_drawn_never_as_question_marks():
    """Kenji: 'exp ⊗ IRF', τ and ΔR/R in a figure's legend; ⊗ was drawn as ?."""
    from labharness.pictures import _char, _face
    for bold in (False, True):
        face = _face(bold)
        for ch in "⊗⊕τΔμΩµ":
            assert _char(ch, face) != "?", ch
    fig = plotting.Figure([plotting.Panel([plotting.Curve([0, 1, 2], [0, 1, 4], "exp ⊗ IRF fit, τ = 7.8 ps")],
                                          "Delay τ", "ps", "ΔR/R", "")], "μ Ω ⊗")
    ops, caption = plotting.layout(fig)
    assert plotting.unshown(ops) == ""
    assert not any("drawn as ?" in line for line in caption)
    assert b"\\304" in __import__("zlib").decompress(re.search(rb"stream\n(.*?)\nendstream", plotting.to_pdf(fig)[
        plotting.to_pdf(fig).find(b"/FlateDecode >>"):], re.S).group(1))


def test_heat_map_axes_take_a_label_unit_as_curves_do(rt, drawn):
    """Review of 0.3.64 (high): a heat map's bare axes under 'Gate (mV)' and 'Bias (µV)' were relabelled silently; a
    curve's were refused. They are refused alike, and drawn as assumed with assume_unit; °C under 'T (K)' converts."""
    run_id = "20261225-130000-map"
    rec = RunRecord(run_id, rt.runs.home / run_id, {"plan": "map"}, "op")
    rec.set_columns({"axes": [{"key": "g.v", "unit": ""}, {"key": "sw.x", "unit": "°C"}],
                     "measures": [{"key": "z.z", "unit": "V"}]})
    k = 0
    for g in range(3):
        for i in range(5):
            rec.add({"i": k, "t": float(k), "g.v": 0.001 * g, "sw.x": -20.0 + 10 * i, "z.z": float(g + i)})
            k += 1
    rec.finish(status="done", points=k)
    with pytest.raises(datatools.ToolError, match="no unit of its own"):
        datatools.plot_runs(rt, [], heat_map={"run": run_id, "x": "sw.x", "y": "g.v", "z": "z.z"},
                            y_label="Bias (µV)")
    _, text = datatools.plot_runs(rt, [], heat_map={"run": run_id, "x": "sw.x", "y": "g.v", "z": "z.z"},
                                  x_label="T (K)", y_label="Bias (µV)", assume_unit=True)
    p = drawn[-1].panels[0]
    assert p.y_assumed and abs(float(np.min(p.heat.xs)) - 253.15) < 1e-6
    assert "(°C)" not in text


# ------------------------------------------------------------------ the truth corpus

# each column: its unit, values, a unit of its kind scaled (and its factor and offset), a unit of another kind
COLS = {"v": ("V", "mV", 1e3, 0.0, "K"), "a": ("A", "nA", 1e9, 0.0, "V"), "k": ("K", "°C", 1.0, -273.15, "s"),
        "c": ("degC", "K", 1.0, 273.15, "V"), "mm": ("mm", "µm", 1e3, 0.0, "ps"), "s": ("s", "ms", 1e3, 0.0, "Hz"),
        "hz": ("Hz", "kHz", 1e-3, 0.0, "V"), "bare": ("", "µV", None, None, "K")}
N = 10


def _value(col, i):
    return {"k": 250.0, "c": -20.0}.get(col, 1e-3) + (5.0 if col in ("k", "c") else 1e-3) * i


@pytest.fixture(scope="module")
def corpus_rt(tmp_path_factory):
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path_factory.mktemp("c") / "data")


@pytest.fixture(scope="module")
def corpus_run(corpus_rt):
    rt = corpus_rt
    run_id = "20261225-140000-corpus"
    rec = RunRecord(run_id, rt.runs.home / run_id, {"plan": "corpus"}, "op")
    rec.set_columns({"axes": [{"key": "sw.x", "unit": "s"}],
                     "measures": [{"key": "c_" + k, "unit": u[0]} for k, u in COLS.items()]})
    for i in range(N):
        rec.add(dict({"i": i, "t": float(i), "sw.x": 0.5 * i}, **{"c_" + k: _value(k, i) for k in COLS}))
    rec.finish(status="done", points=N)
    return run_id


CORPUS = [(col, kind, assume) for col in COLS for kind in ("scaled", "other", "none") for assume in (False, True)]


@pytest.mark.parametrize("col, kind, assume", CORPUS, ids=["%s-%s-%s" % c for c in CORPUS])
@pytest.mark.parametrize("path", ["unit", "label"])
def test_corpus_drawn_values_and_label_agree_or_refuse(corpus_rt, drawn, corpus_run, col, kind, assume, path):
    """For every column unit x unit asked (its kind scaled, another kind, none) x assume_unit: the values drawn are
    the column's in the unit on the axis, or the call refuses in words; a unit taken as asked says assumed; a
    temperature is never offered to, nor taken by, assume_unit."""
    own, scaled, k, c, other = COLS[col]
    asked = {"scaled": scaled, "other": other, "none": ""}[kind]
    values = np.array([_value(col, i) for i in range(N)])
    curve = {"run": corpus_run, "x": "sw.x", "y": "c_" + col, "assume_unit": assume}
    kw = {}
    if path == "unit":
        curve["unit"] = asked
    elif asked:
        kw["y_label"] = "Value (%s)" % asked
    known = bool(own)
    hot = own in ("K", "degC") or asked in ("K", "°C")
    convertible = kind == "scaled" and known
    if kind == "none":
        expect, unit_shown, marked = values, own, False
    elif convertible:
        expect, unit_shown, marked = values * k + c, asked, False
    elif assume and not (known and hot):
        expect, unit_shown, marked = values, asked, True
    else:
        expect = None
    rt = corpus_rt
    if expect is None:
        with pytest.raises(datatools.ToolError) as e:
            datatools.plot_runs(rt, [curve], **kw)
        why = str(e.value)
        assert len(why) > 20
        if hot and known:
            assert "assume_unit" not in why
        return
    _, text = datatools.plot_runs(rt, [curve], **kw)
    p = drawn[-1].panels[0]
    ys = np.asarray(p.curves[0].ys, dtype=float)
    assert np.allclose(ys, expect, rtol=1e-9, atol=1e-12), (ys[:3], expect[:3])
    if unit_shown:
        from labharness import units
        assert units.same(p.y_unit, units.spelled(unit_shown)) or p.y_unit == units.spelled(unit_shown), p.y_unit
    assert p.y_assumed == marked
    assert ("assumed" in text.split("\n")[0]) == marked


HEADERS = [("X_V", "x_v", "V"), ("Y (V)", "y", "V"), ("delay_ps", "delay", "ps"), ("T(°C)", "temperature", "°C"),
           ("stage_mm", "stage", "mm"), ("T (K)", "temperature", "K"), ("T(degC)", "temperature", "°C"),
           ("T [C]", "temperature", "°C"), ("Y_V", "y_v", "V"), ("lockin_X_V", "lockin_x", "V"),
           ("Q (C)", "q", "C"), ("X_scan1", "x_scan1", ""), ("x_v", "x_v", "V"), ("y_v", "y_v", "V"),
           ("T_C", "temperature", "°C"), ("Q_C", "q_c", "")]


@pytest.mark.parametrize("header, key, unit", HEADERS)
def test_corpus_header_units_are_read(header, key, unit):
    """A header's unit, as labs write it: after an _, in brackets, as degC or a temperature's C."""
    name, u = imports.split_unit(header)
    assert (imports.header_key(name, u, "f"), u) == (key, unit)


def test_corpus_header_units_reach_the_run(rt, tmp_path):
    """The headers of one file, imported: each column in its unit."""
    run = imported(rt, tmp_path, "headers.csv", "stage_mm,X_V,Y (V),delay_ps,T(°C)\n" + "".join(
        "%d,%g,%g,%g,%g\n" % (i, 1e-6 * i, 2e-6 * i, 0.5 * i, 20 + i) for i in range(10)))
    src = datatools.Source(rt, run)
    got = {k: src.units.get(k) for k in ("x_v", "y", "delay", "temperature")}
    assert got == {"x_v": "V", "y": "V", "delay": "ps", "temperature": "°C"}


def test_a_refusal_names_the_unit_a_column_name_says(rt, tmp_path):
    """Review of 0.3.64 (medium): a bare delay_ps asked in ps was told to write unit(delay_ps, "s"), which scales ps
    delays by 10¹²; an average's advice named 'lockin.X of <run>', no expression."""
    run_id = "20261225-150000-bare"
    rec = RunRecord(run_id, rt.runs.home / run_id, {"plan": "bare"}, "op")
    rec.set_columns({"axes": [{"key": "delay_ps", "unit": ""}], "measures": [{"key": "sig", "unit": ""}]})
    for i in range(10):
        rec.add({"i": i, "t": float(i), "delay_ps": float(i), "sig": float(i * i)})
    rec.finish(status="done", points=10)
    with pytest.raises(datatools.ToolError) as e:
        datatools.plot_runs(rt, [{"run": run_id, "x": "delay_ps", "y": "sig"}], x_unit="ps")
    assert 'unit(delay_ps, "ps")' in str(e.value) and 'unit(delay_ps, "s")' not in str(e.value)
    assert datatools._unit_hint("lockin.X of 20261224-120004-bare", "µV") == ("lockin.X", "V")


# ------------------------------------------------------------------ the verifier's follow-up (0.3.64)

def _rt_file(tmp_path, name="rt.csv"):
    p = tmp_path / name
    p.write_text("temperature (K),r (Ohm)\n" + "".join("%d,%d\n" % (t, 1000 + t) for t in range(2, 40)),
                 encoding="utf-8")
    return p


def test_a_rename_never_relabels_a_known_unit(rt, tmp_path):
    """A rename carrying a unit overwrote a header's unit without converting: R(T) read as R in tesla (1.002 kT),
    'r (V)' read 1 kV, and '(°C)' over K drew 2 K at 2 °C. Over a known unit it converts or refuses; R(T) is a name."""
    p = _rt_file(tmp_path)
    assert "isn't a name a column can have" in rt.import_data(str(p), rename={"r": "R(T)"})
    out = rt.import_data(str(p), rename={"r": "r (V)"})
    assert out.startswith("not imported") and "r is in Ω by its header, which can't be shown in V" in out
    out = rt.import_data(str(p), rename={"temperature": "(°C)", "r": "(mOhm)"})
    assert out.startswith("imported "), out
    assert "r converted from Ω to mΩ, as rename says" in out
    assert "temperature converted from K to °C, as rename says" in out
    src = datatools.Source(rt, re.search(r" as run (\S+): ", out).group(1))
    assert np.allclose(src.table.number("r")[:2], [1002e3, 1003e3])
    assert np.allclose(src.table.number("temperature")[:2], [2 - 273.15, 3 - 273.15])
    bare = tmp_path / "bare.csv"
    bare.write_text("t_s,sig\n" + "".join("%d,%g\n" % (i, 1e-6 * i) for i in range(10)), encoding="utf-8")
    out = rt.import_data(str(bare), rename={"sig": "(V)"})
    assert "sig in V, as rename says" in out


def test_a_temperature_converted_by_hand_is_never_converted_again(rt, tmp_path, drawn):
    """Ngozi c15: 'temperature + 273.15' on a °C column was read as °C and converted to K again (ZnO at 746 K)."""
    out = rt.import_data(str(_jena(tmp_path)))
    run = re.search(r" as run (\S+): ", out).group(1)
    for kw in ({"x_unit": "K"}, {"x_label": "T (K)"}, {"x_unit": "K", "assume_unit": ["x"]}):
        _, text = datatools.plot_runs(rt, [{"run": run, "x": "temperature + 273.15", "y": "r"}], **kw)
        xs = np.asarray(drawn[-1].panels[0].curves[0].xs, dtype=float)
        assert np.isclose(xs.min(), 298.15) and np.isclose(xs.max(), 298.15 + 145), (kw, xs.min(), xs.max())
        assert "converted from °C" not in text
    from labharness import units
    assert units.of("temperature + 273.15", {"temperature": "°C"}.__getitem__) == "K"
    assert units.of("tk - 273.15", {"tk": "K"}.__getitem__) == "°C"
    assert units.of("temperature - 0.3", {"temperature": "°C"}.__getitem__) == "°C"


def test_an_arrhenius_energy_is_never_a_temperature():
    """Ngozi c07, c08: Ea in A*exp(Ea/(8.617e-5*x)) was given x's unit: 150 mK, or 0.150 °C."""
    from labharness import units
    for xu in ("K", "°C"):
        found = units.model_units("A*exp(Ea/(8.617333262e-5*x))", ["A", "Ea"], xu, "Ohm")
        assert found == {"A": "Ω"}, found
        assert "Ea" not in units.model_units("A*exp(-Ea/(kB*x))", ["A", "Ea"], xu, "Ohm") or xu == "K"
    assert units.model_units("a + b*x", ["a", "b"], "°C", "Ohm") == {"a": "Ω", "b": "Ω/°C"}
    assert units.model_units("a*exp(-x/tau) + c", ["a", "tau", "c"], "s", "V") == {"a": "V", "tau": "s", "c": "V"}


def test_abs_I_under_a_label_says_abs_and_rebuilds_the_same(rt, drawn):
    """A current through zero drawn as |I| kept the label 'Gate current (A)' over flipped signs; its rebuild drew
    another figure (signed, log, the negative half left out)."""
    v = np.linspace(-3, 3, 61)
    run = _sweep_run(rt, "gate", v, 1e-12 * np.sinh(4 * v), xu="V", yu="A")
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "f", "y": "smu.I"}], y_label="Gate current (A)")
    p = drawn[-1].panels[0]
    assert p.y_log and p.y_label == "|Gate current| (A)" and len(p.curves[0].ys) == 61
    assert "Plot: |Gate current| (A" in text
    record = re.search(r"its record: (\S+)\.json", text).group(1)
    _, again = datatools.rebuild_figure(rt, record)
    q = drawn[-1].panels[0]
    assert q.y_log and q.y_label == "|Gate current| (A)", again
    assert np.allclose(np.asarray(q.curves[0].ys, dtype=float), np.asarray(p.curves[0].ys, dtype=float))


def test_a_utf16_text_named_xls_is_read(rt, tmp_path):
    """Excel's 'Unicode Text' save named .xls (UTF-16 with its BOM) was called an Excel 97-2003 workbook."""
    text = "temperature (K)\tr (Ohm)\r\n" + "".join("%d\t%d\r\n" % (t, 1000 + t) for t in range(2, 30))
    p = tmp_path / "u16.xls"
    p.write_bytes(b"\xff\xfe" + text.encode("utf-16-le"))
    out = rt.import_data(str(p))
    assert out.startswith("imported "), out
    junk = tmp_path / "junk.xls"
    junk.write_bytes(bytes(range(256)) * 4)
    out = rt.import_data(str(junk))
    assert "Excel 97-2003" not in out and "neither an Excel workbook nor a table" in out


def test_a_folder_makes_one_run_of_a_file_saved_twice_and_an_x_asked_imports_again(rt, tmp_path):
    """Ngozi c24: a folder's .txt and its byte-identical .xls became two runs; a folder imported again with x
    answered 'nothing new' and dropped the x asked."""
    folder = tmp_path / "legacy"
    folder.mkdir()
    text = "time (s)\ttemperature (K)\tresistance (Ohm)\n" + "".join(
        "%d\t%.1f\t%d\n" % (i, 300 - 5 * i, 400 + 7 * i) for i in range(30))
    for name in ("warmup.txt", "warmup.xls"):
        (folder / name).write_text(text, encoding="utf-8")
    out = rt.import_data(str(folder))
    assert out.count("imported warmup") == 1, out
    assert re.search(r"warmup\.(txt|xls) is the same file as warmup\.(txt|xls)", out)
    again = rt.import_data(str(folder), x="temperature")
    assert not again.startswith("nothing new") and "x: temperature" in again, again
    assert rt.import_data(str(folder)).startswith("nothing new")


def test_F014_a_fit_on_an_average_draws_on_a_multiple_of_its_curve(rt, tmp_path, drawn):
    """Kenji a, pl2: a fit kept on the average of three x_v columns was refused over x_v * 1e6, the refusal inviting
    'a multiple of it' while refusing exactly that."""
    paths = []
    for k in (1, 2, 3):
        p = tmp_path / ("pp_scan%d.csv" % k)
        p.write_text(_kenji_scan(k), encoding="utf-8")
        paths.append(str(p))
    out = rt.import_data(";".join(paths), name="GaAs_QW07", x="position_mm")
    run = re.search(r" as run (\S+): ", out).group(1)
    group = "pp_scan1.x_v, pp_scan2.x_v, pp_scan3.x_v"
    datatools.fit_run(rt, run, "a*exp(-(x - 12.3)/tau) + c", y=group, average=True, x_range=[12.7, 27],
                      start={"a": 1.7e-6, "tau": 1.8, "c": 0.0}, name="avg3")
    times = ", ".join("pp_scan%d.x_v * 1e6" % k for k in (1, 2, 3))
    _, text = datatools.plot_runs(rt, [{"run": run, "y": times, "average": True, "fit": "avg3"}])
    fit = drawn[-1].panels[0].curves[1:]   # the dashed fit beside the averaged points
    assert fit and 1.0 < np.nanmax(np.asarray(fit[0].ys, dtype=float)) < 2.5, text


def test_fit_run_picture_says_assumed_as_plot_runs_does(rt, tmp_path, drawn):
    """Kenji b, b_fit2: values taken in V by assume_unit were titled 'Lock-in X (V)' as fact in fit_run's picture."""
    rows = ["stage_mm,X_scan1"] + ["%.4f,%.6e" % (21.75 + 0.15 * i, 4e-6 * np.exp(-0.2 * i) + 1e-8 * (i % 3))
                                   for i in range(30)]
    run = imported(rt, tmp_path, "pp_b.csv", "\n".join(rows) + "\n")
    datatools.fit_run(rt, run, "exponential", y="x_scan1", y_unit="V", assume_unit=True, keep=False,
                      y_label="Lock-in X (V)")
    assert drawn[-1].panels[0].y_assumed and not drawn[-1].panels[0].x_assumed


def test_pdf_writes_parallel_and_ell_never_as_question_marks():
    """The PNG drew ∥ and ℓ; the PDF of the same label printed '?'."""
    fig = plotting.Figure([plotting.Panel([plotting.Curve([0, 1, 2], [0, 1, 4], "E ∥ c, ℓ = 2")], "x", "", "y", "")],
                          "")
    pdf = plotting.to_pdf(fig)
    body = __import__("zlib").decompress(re.search(rb"stream\n(.*?)\nendstream", pdf[pdf.find(b"/FlateDecode >>"):],
                                                   re.S).group(1))
    assert b"||" in body and b"(?)" not in body and b" ?" not in body
