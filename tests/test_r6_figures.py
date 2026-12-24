"""Figures III (Kelvin 0.3.64, the figures workstream): a figure's numbers, units and scales are right, or Kelvin
refuses with the fix. One place decides what a unit asked does to values (datatools.conversion): a unit of their own
converts, a temperature's other zero too (°C, °F and K), and values with no unit of their own are never just relabelled
(a journal figure 10^6 off: Kenji). One place draws a kept fit on its column's own values (datatools.on_column), so an
accepted fit with an x_unit lies on its data in reports and look_at (Lucas). A global fit is drawn one line per row
(Haines). Numbers keep one prefix for value and error, and a parameter the fit can't fix is said so.

Each class has a matrix or property test; the journeys replay the round's calls on the simulated lab; each finding has
a regression test whose docstring names its persona."""
import re

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("h5py")

from labharness import ScriptedApprover, datatools, plotting, units  # noqa: E402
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


def ran(rt, plan):
    return re.search(r"run (\S+) done", rt.run(plan)).group(1)


def imported(rt, tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    out = rt.import_data(str(path))
    assert out.startswith("imported "), out
    return re.search(r" as run (\S+): ", out).group(1)


N = 12
# each column: its unit and its values at point i (a ramp, so every conversion shows in the numbers)
COLUMNS = {"t.c": ("°C", lambda i: -20.0 + 10.0 * i), "t.k": ("K", lambda i: 250.0 + 5.0 * i),
           "t.f": ("°F", lambda i: 30.0 + 4.0 * i), "v.x": ("V", lambda i: 1e-4 * (1 + i)),
           "bare.x": ("", lambda i: 1.9e-4 * (1 + i) / N)}


def unit_run(rt, name="units"):
    """A run of columns in °C, K, °F, V and none, against a swept time and an outer gate (for a heat map)."""
    run_id = "20261224-120000-%s" % name
    rec = RunRecord(run_id, rt.runs.home / run_id, {"plan": name}, "op")
    rec.set_columns({"axes": [{"key": "g.v", "unit": "V"}, {"key": "sw.x", "unit": "s"}],
                     "measures": [{"key": k, "unit": u} for k, (u, _) in COLUMNS.items()]})
    for g in range(2):
        for i in range(N):
            rec.add(dict({"i": g * N + i, "t": float(g * N + i), "g.v": float(g), "sw.x": 0.5 * i},
                         **{k: f(i) * (1 + 0.01 * g) for k, (_, f) in COLUMNS.items()}))
    rec.finish(status="done", points=2 * N)
    return run_id


# ------------------------------------------------------------------ class 1 and 2: a unit asked, on every path

# (column, unit asked, what the values become; None: refused unless assume_unit takes them as they are)
CASES = [("t.c", "K", lambda v: v + 273.15), ("t.k", "°C", lambda v: v - 273.15),
         ("t.f", "K", lambda v: (v - 32.0) * 5.0 / 9.0 + 273.15), ("t.c", "mK", lambda v: (v + 273.15) * 1e3),
         ("v.x", "µV", lambda v: v * 1e6), ("bare.x", "µV", None), ("bare.x", "K", None)]


def _plot(rt, path, col, asked, **kw):
    """plot_runs or fit_run with a unit asked of col on one path; the drawn figure's values of col."""
    where = "g.v == 0"
    if path == "curve unit":
        return datatools.plot_runs(rt, [{"run": "last", "x": "sw.x", "y": col, "where": where, "unit": asked}], **kw)
    if path == "y_unit":
        return datatools.plot_runs(rt, [{"run": "last", "x": "sw.x", "y": col, "where": where}], y_unit=asked, **kw)
    if path == "y_label":
        return datatools.plot_runs(rt, [{"run": "last", "x": "sw.x", "y": col, "where": where}],
                                   y_label="Value (%s)" % asked, **kw)
    if path == "x_unit":
        return datatools.plot_runs(rt, [{"run": "last", "x": col, "y": "sw.x", "where": where}], x_unit=asked, **kw)
    if path == "x_label":
        return datatools.plot_runs(rt, [{"run": "last", "x": col, "y": "sw.x", "where": where}],
                                   x_label="Value (%s)" % asked, **kw)
    if path == "fit y_unit":
        return datatools.fit_run(rt, "last", "linear", x="sw.x", y=col, where=where, y_unit=asked, keep=False, **kw)
    if path == "fit x_unit":
        return datatools.fit_run(rt, "last", "linear", x=col, y="sw.x", where=where, x_unit=asked, keep=False, **kw)
    if path == "fit y_label":
        return datatools.fit_run(rt, "last", "linear", x="sw.x", y=col, where=where, y_label="Value (%s)" % asked,
                                 keep=False, **kw)
    if path == "heat map":
        return datatools.plot_runs(rt, [], heat_map={"run": "last", "x": "sw.x", "y": "g.v", "z": col,
                                                     "unit": asked}, **kw)
    if path == "rebuild_figure":   # a figure drawn again from its record does as the figure did
        _, text = datatools.plot_runs(rt, [{"run": "last", "x": "sw.x", "y": col, "where": where, "unit": asked}],
                                      name="again", **kw)
        _, again = datatools.rebuild_figure(rt, re.search(r"its record: (\S+)\.json", text).group(1))
        return None, again + "\n" + text
    raise AssertionError(path)


PATHS = ["curve unit", "y_unit", "y_label", "x_unit", "x_label", "fit y_unit", "fit x_unit", "fit y_label",
         "heat map", "rebuild_figure"]


def _shown(fig, path):
    """The values as the figure shows them: in its axis's unit (fit_run's picture takes a label's prefix by its
    axis's divisor, as plot_runs' figures draw a label's unit)."""
    panel = fig.panels[0]
    if path == "heat map":
        return np.asarray(panel.heat.z, dtype=float)[0]   # the row g.v = 0
    c = panel.curves[0]
    on_x = path.startswith(("x_", "fit x"))
    v = np.asarray(c.xs if on_x else c.ys, dtype=float)
    ax = plotting.axis(v, panel.x_unit if on_x else panel.y_unit, panel.x_label if on_x else panel.y_label, False,
                       fixed=True, given=panel.x_given if on_x else panel.y_given)
    return v / ax.scale[0]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("col, asked, becomes", CASES, ids=["%s in %s" % c[:2] for c in CASES])
def test_a_unit_asked_converts_or_is_refused_on_every_path(rt, drawn, path, col, asked, becomes):
    """The class: a unit asked (a curve's unit, y_unit, x_unit, a label's unit, fit_run's x_unit, y_unit and label, a
    heat map's) does the same on every path (datatools.conversion): a unit of their own converts, °C and °F to K with
    their zero (refused, the advice to take them as they are drew -20 °C as -20 K: Ngozi, W041); values with no unit
    of their own are refused unless assume_unit takes them as they are, said (relabelled, volts were called µV:
    Kenji, F163, F172, W030)."""
    unit_run(rt)
    own = np.array([COLUMNS[col][1](i) for i in range(N)])
    if becomes is None:
        with pytest.raises(datatools.ToolError) as e:
            _plot(rt, path, col, asked)
        said = str(e.value)
        assert "no unit of its own" in said and "assume_unit" in said, said
        assert 'unit(%s, "%s")' % (col, (units.split(asked) or (0, asked))[1]) in said, said
        _, text = _plot(rt, path, col, asked, assume_unit=True)
        assert "taken to be in %s as they are (assume_unit)" % asked in text or \
            "drawn in %s as it is, as its label says (assume_unit)" % asked in text, text
        assert np.allclose(_shown(drawn[-1], path), own), path
        return
    _, text = _plot(rt, path, col, asked)
    assert np.allclose(_shown(drawn[-1], path), becomes(own), rtol=1e-9), (path, _shown(drawn[-1], path))
    if path != "fit y_label" or units.converter(COLUMNS[col][0], asked)[1]:   # (a divisor alone is its axis's)
        assert "converted from %s to %s" % (COLUMNS[col][0], asked) in text, text


def test_an_earlier_figure_that_relabelled_a_bare_column_is_not_rebuilt_unasked(rt, drawn):
    """A figure an earlier Kelvin drew by taking a column with no unit in µV unasked (its record without assume_unit)
    is not drawn again so: rebuild_figure refuses, saying both ways on, and the record holds the curves to draw."""
    import json
    from pathlib import Path
    unit_run(rt)
    _, text = datatools.plot_runs(rt, [{"run": "last", "x": "sw.x", "y": "bare.x", "unit": "µV"}], name="old",
                                  assume_unit=True)
    base = re.search(r"its record: (\S+)\.json", text).group(1)
    path = Path(rt.data_dir) / "figures" / (base + ".json")
    record = json.loads(path.read_text(encoding="utf-8"))
    record["spec"].pop("assume_unit", None)   # as 0.3.63 kept it: no word that the values were taken as they were
    path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(datatools.ToolError, match="not rebuilt: bare.x has no unit of its own.*assume_unit.*plot_runs"):
        datatools.rebuild_figure(rt, base)


def test_journey_kenji_journal_figure_of_columns_without_a_unit(rt, tmp_path, drawn):
    """Kenji (F163, Y048, Q118, F172, F178, W030, Y052), replayed: an old setup's CSV of three lock-in scans in V with
    no unit in the file. fit_run with y_unit V had to take them as they are; the journal figure with unit µV, or only
    y_label 'Lock-in X (µV)', drew volts under µV, 10^6 off, with one note line or none. Now: a unit is never put on
    them unasked, the figure that contradicts the fit is refused, and unit(scan1_x, "V") converts them."""
    rng = np.random.default_rng(17)
    delays = np.round(np.arange(-3, 40.01, 0.5), 3)
    lines = ["delay_ps,scan1_X,scan2_X,scan3_X"]
    for t in delays:
        x = 1.9e-4 * (np.exp(-t / 6.2) if t >= 0 else 0.0)
        lines.append("%g,%s" % (t, ",".join("%.6e" % (x + rng.normal(0, 3e-6)) for _ in range(3))))
    run = imported(rt, tmp_path, "pp_old_setup.csv", "\n".join(lines) + "\n")
    avg = "scan1_x, scan2_x, scan3_x"
    with pytest.raises(datatools.ToolError, match="no unit of its own.*assume_unit: true"):
        datatools.fit_run(rt, run, "exponential", x="delay_ps", y=avg, average=True, y_unit="V", x_range=[0, 40])
    _, said = datatools.fit_run(rt, run, "exponential", x="delay_ps", y=avg, average=True, y_unit="V",
                                x_range=[0, 40], assume_unit=True, name="avg_exp")
    assert "kept in" in said and "taken to be in V as they are (assume_unit)" in said, said
    curve = {"run": run, "x": "delay_ps", "y": avg, "average": True, "fit": "avg_exp"}
    with pytest.raises(datatools.ToolError, match="the fit avg_exp took .* in V as it is.*in µV"):
        datatools.plot_runs(rt, [dict(curve, unit="µV")], assume_unit=True, style="journal")
    with pytest.raises(datatools.ToolError, match="y_label says µV, but .* has no unit of its own"):
        datatools.plot_runs(rt, [curve], y_label="Lock-in X (µV)", style="journal")
    _, text = datatools.plot_runs(rt, [dict(curve, unit="V")], assume_unit=True, style="journal")   # as the fit
    assert np.nanmax(drawn[-1].panels[0].curves[0].ys) < 1e-3, text
    converted = ", ".join('unit(%s, "V")' % c for c in ("scan1_x", "scan2_x", "scan3_x"))
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "delay_ps", "y": converted, "average": True}],
                                  y_label="Lock-in X (µV)", style="journal")
    ys = np.asarray(drawn[-1].panels[0].curves[0].ys, dtype=float)
    assert 150 < np.nanmax(ys) < 250 and "converted from V to µV" in text, (np.nanmax(ys), text)
    # taken as they are with assume_unit, their size is checked against the unit's base
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "delay_ps", "y": avg, "average": True, "unit": "µV"}],
                                  assume_unit=True)
    assert "check: taken as µV" in text and "were its values in V" in text, text


def test_journey_ngozi_room_temperature_in_c_beside_a_cooldown_in_k(rt, tmp_path, drawn):
    """Ngozi (F227, F229, W041, Y066, Q164), replayed: a probe station's R(T) in °C and a cooldown in K, plot_runs
    x_unit 'K' -> 'not drawn: temperature: °C can't be shown in K; ... say assume_unit: true to take its values in K as
    they are', which would have drawn -20 °C as -20 K. Both are drawn in K now, -20 °C at 253.15 K, and fit_run fits
    the room-temperature line in K."""
    room = imported(rt, tmp_path, "probestation_S7_RT_roomT.txt", "Probe station PS-2 export\tsample S7\n"
                    "T [°C]\tR [Ohm]\n" + "".join("%.1f\t%.3f\n" % (t, 96.157 + 0.33 * t) for t in range(-20, 85, 5)))
    cold = imported(rt, tmp_path, "S7_R_T_cooldown.csv", "T (K),R (Ohm)\n" +
                    "".join("%g,%.4f\n" % (t, 12.5 + 0.002 * t * t) for t in range(2, 42, 2)))
    assert datatools.Source(rt, room).units.get("temperature") == "°C"
    _, text = datatools.plot_runs(rt, [{"run": cold, "x": "temperature", "y": "r", "label": "Lab B (2-40 K)"},
                                       {"run": room, "x": "temperature", "y": "r", "label": "probe station"}],
                                  x_unit="K", x_label="T (K)", y_label="R (Ω)")
    room_curve = drawn[-1].panels[0].curves[1]
    assert np.isclose(min(room_curve.xs), 253.15) and np.isclose(max(room_curve.xs), 353.15), room_curve.xs
    assert "converted from °C to K" in text and "can't be shown" not in text, text
    _, said = datatools.fit_run(rt, room, "linear", x="temperature", y="r", x_unit="K", keep=False)
    assert "temperature converted from °C to K" in said, said
    assert drawn[-1].panels[0].curves[0].xs.min() > 250, drawn[-1].panels[0].curves[0].xs


def test_errors_and_sigma_take_the_scale_alone(rt, drawn):
    """An error bar or a sigma is a difference: converted from °C to K it keeps its size (2 K of error is 2 °C), never
    moved by 273.15 as a value is (conversion, spread)."""
    unit_run(rt)
    datatools.plot_runs(rt, [{"run": "last", "x": "sw.x", "y": "t.c", "errors": "t.c * 0 + 0.5", "where": "g.v == 0",
                              "unit": "K"}])
    c = drawn[-1].panels[0].curves[0]
    assert np.allclose(c.yerr, 0.5) and np.allclose(c.ys, np.array([COLUMNS["t.c"][1](i) for i in range(N)]) +
                                                     273.15)
    _, text = datatools.fit_run(rt, "last", "linear", x="sw.x", y="t.c", where="g.v == 0", y_unit="K", sigma=0.5,
                                keep=False)
    assert "reduced" in text and np.allclose(drawn[-1].panels[0].curves[0].yerr, 0.5), text


def test_a_kept_fit_in_another_zero_lies_on_its_column(rt, drawn):
    """A fit kept in K of a column in °C is drawn on the column's own values again (its offset kept with its factor:
    _own_units), and on the curve shown in K it lies on the points."""
    unit_run(rt)
    _, text = datatools.fit_run(rt, "last", "linear", x="t.c", y="v.x", where="g.v == 0", x_unit="K", name="in_k")
    assert "kept in" in text, text
    datatools.plot_runs(rt, [{"run": "last", "x": "t.c", "y": "v.x", "where": "g.v == 0", "fit": "in_k"}])
    data, fit = drawn[-1].panels[0].curves[0], drawn[-1].panels[0].curves[1]
    assert fit.style == "fit"
    assert np.allclose(np.interp(data.xs, fit.xs, fit.ys), data.ys, rtol=1e-6)   # in °C, on its points
    datatools.plot_runs(rt, [{"run": "last", "x": "t.c", "y": "v.x", "where": "g.v == 0", "fit": "in_k"}],
                        x_unit="K")
    data, fit = drawn[-1].panels[0].curves[0], drawn[-1].panels[0].curves[1]
    assert min(data.xs) > 250 and np.allclose(np.interp(data.xs, fit.xs, fit.ys), data.ys, rtol=1e-6)


def test_averages_of_runs_in_c_and_k_are_put_in_the_first_ones_unit(rt, drawn):
    """Averaging the same quantity of runs kept in °C and in K puts each in the first's unit with its zero
    (_mean), never relabelled."""
    ids = []
    for n, (unit, shift) in enumerate((("°C", 0.0), ("K", 273.15 + 1.0))):
        run_id = "20261224-12000%d-temp%d" % (n, n)
        rec = RunRecord(run_id, rt.runs.home / run_id, {"plan": "temp"}, "op")
        rec.set_columns({"axes": [{"key": "sw.x", "unit": "s"}], "measures": [{"key": "t.c", "unit": unit}]})
        for i in range(N):
            rec.add({"i": i, "t": float(i), "sw.x": 0.5 * i, "t.c": COLUMNS["t.c"][1](i) + shift})
        rec.finish(status="done", points=N)
        ids.append(run_id)
    _, text = datatools.plot_runs(rt, [{"run": ids, "x": "sw.x", "y": "t.c", "average": True}])
    c = drawn[-1].panels[0].curves[0]
    assert np.allclose(c.ys, np.array([COLUMNS["t.c"][1](i) for i in range(N)]) + 0.5), c.ys
    assert "converted from K to °C" in text, text


def test_the_analysis_panes_scale_step_converts_with_a_zero_and_keeps_the_persons_word():
    """The Analysis pane's scale step takes the conversion of a unit given alone from the same place (°C in K adds
    273.15), and on values with no unit of their own its unit stays the person's word there, said."""
    notes = []
    assert datatools.scale_step({"op": "scale", "unit": "K"}, "°C", "t", notes) == (1.0, 273.15, "K")
    assert datatools.scale_step({"op": "scale", "unit": "µV"}, "", "x", notes)[2] == "µV"
    assert any("no unit of its own" in n and "as the scale step gives it" in n for n in notes), notes


# ------------------------------------------------------------------ class 3: a kept fit on its column's own values

SAT = """plan: saturation_curve
setup: {laser.emission: on, laser.shutter: open, counter.integration: 0.5}
sweep:
  laser.power: {values: [0, 0.1, 0.2, 0.3, 0.5, 0.7, 1, 1.5, 2, 3, 4, 5, 7, 10, 13, 16, 20], settle: 0.5}
measure: [counter.rate, laser.P_detected]
after: {laser.power: 0.5, laser.emission: off, laser.shutter: closed}
"""


@pytest.mark.parametrize("x_unit, kx", [("uW", 1e3), ("W", 1e-3), ("", 1.0)])
def test_an_accepted_fit_with_an_x_unit_lies_on_its_data(rt, x_unit, kx):
    """Lucas (F280, W055, Y081): fit_run {model: saturation, x: laser.P_detected, x_unit: uW}, then analyze_run
    {column: counter.rate, model: saturation, accept: true}: look_at and report.pdf drew the axis 'laser.P_detected
    (W)', the data squeezed at 0 and the dashed fit from 0 to 25. The accepted fit's curve is on the column's own
    values (datatools.on_column), in every unit it was fitted in."""
    from labharness import rundata
    run = ran(rt, SAT)
    _, said = datatools.fit_run(rt, run, "saturation", x="laser.P_detected", y="counter.rate", x_unit=x_unit,
                                name="sat_vs_Pdet")
    assert "kept in" in said, said
    if x_unit == "uW":   # Lucas (F283): P_sat in the µW asked, beside b per µW, never 'P_sat = 1.0001 ± 0.0045 mW'
        line = next(s for s in said.splitlines() if s.strip().startswith("P_sat"))
        assert line.rstrip().endswith(" µW") and "counts/s/µW" in said, said
    out = rt.analyze(run, column="counter.rate", model="saturation", accept=True)
    assert "kept as the run's fit" in out, out
    rec = rundata.load(rt._run_dir(run), with_rows=True)
    data_x = [r["laser.P_detected"] for r in rec.rows if isinstance(r.get("laser.P_detected"), float)]
    series = next(s for s in rec.analysis["series"] if (s.get("fit") or {}).get("name") == "sat_vs_Pdet")
    fx = [v for v in series["fit"]["x"] if v == v]
    assert min(data_x) - 1e-9 <= min(fx) and max(fx) <= max(data_x) * 1.0001, (min(fx), max(fx), max(data_x))
    # and the report's chart of counter.rate draws them on one axis, in mW
    (chart,) = [c for c in rt._collector().run(run, []).charts if c.title == "counter.rate"]
    fit = next(s for s in chart.series if s.fit)
    assert chart.x_unit == "mW" and max(v for v in fit.xs if v == v) <= max(data_x) * 1.0001, chart.x_unit
    rt.write_scan_report(run, "pdf")
    from test_r5_reports import pdf_text
    text = pdf_text(rt._run_dir(run) / "report.pdf")
    assert "laser.P_detected (mW)" in text and "laser.P_detected (W)" not in text, text[:2000]


def test_a_global_fit_is_drawn_a_line_per_row(rt, drawn):
    """Prof. Haines (F333, F338, Y094, Q233): fit_run of '(bg + A/(1 + ((x - x0)/(w/2))**2)) / (1 + tc.T_sample/T0)' on
    gate_vs_T drew its dashed fit as one zig-zag line through the 2 K and 19 K rows at every x, a dark band; in
    fit_run's picture, plot_runs and the report's kept fit alike. Each row's fit is a line of its own now."""
    from labharness import fitting
    from labharness.reports.collect import kept_chart
    run_id = "20261224-120000-gate_vs_T"
    rec = RunRecord(run_id, rt.runs.home / run_id, {"plan": "gate_vs_T"}, "op")
    rec.set_columns({"axes": [{"key": "tc.setpoint", "unit": "K"}, {"key": "smu.V", "unit": "V"}],
                     "measures": [{"key": "r.xx", "unit": "Ω"}, {"key": "tc.T_sample", "unit": "K"}]})
    rng = np.random.default_rng(3)
    vs = np.linspace(-5, 5, 41)
    i = 0
    for t in (2.0, 19.0):
        for v in vs:
            ts = t + rng.normal(0, 0.01)
            r = (1000 + 9000 / (1 + ((v - 1.5) / 0.8) ** 2)) / (1 + ts / 40) + rng.normal(0, 5)
            rec.add({"i": i, "t": float(i), "tc.setpoint": t, "smu.V": float(v), "r.xx": float(r),
                     "tc.T_sample": float(ts)})
            i += 1
    rec.finish(status="done", points=i)
    _, said = datatools.fit_run(rt, run_id, "(bg + A/(1 + ((x - x0)/(w/2))**2)) / (1 + tc.T_sample/T0)", x="smu.V",
                                y="r.xx", start={"bg": 1000, "A": 9000, "x0": 1.5, "w": 1.6, "T0": 40},
                                name="global_T", keep=True)
    assert "kept in" in said, said

    def lines(xs, ys):
        """The polyline's pieces between gaps, each running one way along x."""
        xs, ys = np.asarray(xs, dtype=float), np.asarray(ys, dtype=float)
        cut = np.flatnonzero(~np.isfinite(xs))
        parts = [p for p in np.split(np.arange(xs.size), cut) if p.size]
        parts = [p[np.isfinite(xs[p])] for p in parts]
        return [(xs[p], ys[p]) for p in parts if p.size]
    picture = drawn[-1].panels[0].curves[1]
    assert picture.style == "fit"
    pieces = lines(picture.xs, picture.ys)
    assert len(pieces) == 2 and all(np.all(np.diff(x) > 0) for x, _ in pieces), len(pieces)
    kept = next(f for f in fitting.stored(rt._run_dir(run_id), with_data=True) if f["name"] == "global_T")
    assert len(lines(*fitting.kept_curve(kept))) == 2
    fit = next(s for s in kept_chart(kept, fitting).series if s.fit)
    assert len(lines(fit.xs, fit.ys)) == 2
    datatools.plot_runs(rt, [{"run": run_id, "x": "smu.V", "y": "r.xx", "group": "tc.setpoint", "fit": "global_T"}])
    fit = next(c for c in drawn[-1].panels[0].curves if c.style == "fit")
    assert len(lines(fit.xs, fit.ys)) == 2


# ------------------------------------------------------------------ numbers: one prefix, undetermined, x's unit

@pytest.mark.parametrize("value, err, unit, expected", [
    (3.19e-13, 5.6e-10, "V", "0 ± 560 pV"),        # Kenji's flat lock-in (F159), never "319 ± 559882 fV"
    (3e-8, 5.571e-5, "T", "0 ± 56 µT"),            # Tomás's assessment (F068), never "30 ± 55710 nT"
    (1.5023, 0.0041, "V", "1.5023 ± 0.0041 V"),
    (1.0001e-3, 4.487e-6, "W", "1.0001 ± 0.0045 mW"),
    (3e-8, 5e-5, "", "(0.0 ± 5.0)e-5"),
])
def test_value_and_error_share_one_prefix(value, err, unit, expected):
    """A value with its error in one prefix, the larger's, and one power of ten (analysis._fmt_pm, which fit_text,
    the assessment and kept tables use)."""
    from labharness.analysis import _fmt_pm
    assert _fmt_pm(value, err, unit) == expected


@pytest.mark.parametrize("written, spelled", [("Ohm/K²", "Ω/K²"), ("mOhm/T²", "mΩ/T²"), ("kOhm", "kΩ"),
                                              ("uV/(K·s)", "µV/(K·s)"), ("counts/s", "counts/s"), ("a.u.", "a.u.")])
def test_a_compound_unit_is_spelled_as_kelvin_writes_it(written, spelled):
    """Ngozi (Q169): reply lines said 'curvature 0.0042008 ± 0.0000019 Ohm/K²' and 'mOhm/T²' beside tables in Ω. A
    unit is spelled one way, compound ones too (units.spelled, which every formatter reads)."""
    from labharness.analysis import _fmt_pm
    assert units.spelled(written) == spelled
    if "/" in written:   # (a simple unit takes the prefix its value has: 0.0042 kΩ is 4.2 Ω)
        assert _fmt_pm(0.0042008, 1.9e-6, written).endswith(" " + spelled)


def test_a_number_written_in_another_prefix_is_rounded_from_the_kept_one():
    """Lucas (F285): report.pdf's caption said 'P_sat 1.000 ± 0.005 mW' over the table's '1.000 ± 0.004 mW' (kept
    error 4.487 µW): the caption's number, written in mW, was never matched to the result kept in µW and was rounded
    again from its two written digits."""
    from labharness.reports import numbers
    kept = [{"name": "P_sat", "num": 1000.1, "err": 4.487, "unit": "µW"}]
    assert numbers.prose("saturation fit: P_sat 1.0001 ± 0.0045 mW", kept) == \
        "saturation fit: P_sat %s" % numbers.shown(1000.1, 4.487, "µW") == "saturation fit: P_sat 1.000 ± 0.004 mW"


def test_curves_far_apart_in_size_are_said(rt, drawn):
    """Ngozi (F232, Q167): an overlay of curves 200 times apart drew the small ones flat at 0 without a word."""
    unit_run(rt)
    _, text = datatools.plot_runs(rt, [{"run": "last", "x": "sw.x", "y": "t.k", "where": "g.v == 0"},
                                       {"run": "last", "x": "sw.x", "y": "t.k / 200", "where": "g.v == 0"}])
    assert "the curves differ about 200 times in size on one axis" in text, text


def test_a_parameter_the_data_dont_fix_is_said_undetermined():
    """Kenji (F175): fit_run biexp_irf -> 'tau1 = 44.520549869 ± 0.000000000 ks', a parameter the data can't fix
    read as known exactly. Its error is none now, the parameter said undetermined."""
    from labharness import fitting
    x = np.linspace(0, 10, 40)
    y = 2.0 * x + 1.0
    m = fitting.expression_model("a*x + b + 0*c")   # c touches nothing: the Jacobian's rank is 2 of 3
    result = fitting.fit(m, x, y + np.random.default_rng(1).normal(0, 0.01, x.size))
    c = next(p for p in result["params"] if p["name"] == "c")
    assert c["undetermined"] and c["error"] is None, c
    lines = "\n".join(fitting.fit_text(result))
    assert "c = " in lines and "(undetermined" in lines and "± 0.000000000" not in lines, lines


def test_a_fits_location_warning_gives_xs_unit():
    """Kenji (F176): 't0 = 1.817 ns' over 'warning: t0 = 1816.562 lies outside the points (-2 to 100)': the warning
    gives the place in x's unit, as the parameter's line does."""
    from labharness import fitting
    out = {"params": [{"name": "t0", "value": 1816.562, "held": False}], "warnings": [], "x_start": None,
           "x_unit": "ps"}
    fitting._shape(np, out, fitting.MODELS["exp_irf"](), np.linspace(-2, 100, 50))
    said = "; ".join(out["warnings"])
    assert "t0 = 1.816562 ns lies outside the points (-2 ps to 100 ps)" in said or \
        re.search(r"t0 = 1\.81656\d* ns lies outside the points \(-2 .*ps to 100 ps\)", said), said


# ------------------------------------------------------------------ figure layout: titles, bars, legends, order

@pytest.mark.parametrize("style", ["slides", "journal", "default"])
def test_a_long_title_wraps_inside_the_figure(style):
    """Adeyemi, Lucas (F094, Q077, F284): a slides title 'Gate dependence at 1.6 K (100 mV through 10 MOhm = 10 nA)'
    was cut at the figure's right edge. Every title row now fits the figure's width, every word drawn."""
    title = "Saturation curve (I_sat = 400 kcps, P_sat = 1.00 mW at sample) and the gate dependence at 1.6 K" + (
        ", with 100 mV through 10 MOhm = 10 nA on every gate and the field held at 0 T" if style == "default" else "")
    fig = plotting.Figure([plotting.Panel([plotting.Curve([0, 1, 2], [1, 2, 3], "a")], "x", "V", "y", "A")],
                          title, style=plotting.style_of(style))
    ops, _ = plotting.layout(fig)
    rows = [op for op in ops if op[0] == "text" and op[7] and op[4] > fig.style.font]   # the bold title's runs
    assert len({round(op[2], 1) for op in rows}) >= 2, rows
    for op in rows:
        assert op[1] + plotting._measure(op[3], op[4]) * 1.1 <= fig.width, (op[3], fig.width)
    drawn = " ".join(op[3] for op in rows)
    for word in ("sample)", "1.6", "K"):
        assert word in drawn, drawn


def test_error_bars_stay_inside_the_axes_and_a_log_axis_keeps_to_the_points():
    """Kenji (F158, Q122): with y_log and x_range [0, 40], the error bars of points at negative delays stood left of
    the y axis, one small lower end stretched the axis to 1e-6, and the caption said 'y from -0.0186 µV' on a log
    axis."""
    x = np.linspace(-5, 40, 46)
    y = np.where(x < 0, -0.02, np.exp(-x / 10.0) + 1e-3)
    e = np.where(x < 0, 0.01, 0.999 * y)
    fig = plotting.Figure([plotting.Panel([plotting.Curve(x, y * 1e-6, "data", "2a78d6", "points", e * 1e-6)],
                                          "delay", "ps", "X", "V", y_log=True, x_range=(0, 40))])
    ops, caption = plotting.layout(fig)
    ax, ay = plotting._axes(np, fig.panels[0], 400)
    assert ay.lo >= 1e-4 * 1e-6, ay.lo   # not stretched by a lower end just above zero
    bars = [op for op in ops if op[0] == "line" and op[2] == "2a78d6" and op[1][0][0] == op[1][-1][0]]   # stems
    lefts = [op for op in ops if op[0] == "line" and op[2] != "2a78d6" and len(op[1]) == 2 and op[1][0][0] ==
             op[1][1][0]]
    axis_x = min(p[0] for op in lefts for p in op[1])
    assert bars and all(p[0] >= axis_x - 1e-6 for op in bars for p in op[1]), "a bar left of the y axis"
    assert "from -" not in caption[0].split("y from")[1].split(";")[0], caption[0]


def test_fits_told_apart_keep_their_own_legend_entries():
    """Ngozi (F220, Y065, Q159): plot_runs with two curves, each with its kept fit in its own colour or named with
    fit_label, gave one grey 'fits' legend entry. Dark unnamed fits still share one."""
    def legend(fits):
        curves = [plotting.Curve([0, 1], [0, 1], "film A", "2a78d6"), plotting.Curve([0, 1], [1, 2], "film B",
                                                                                     "eb6834")] + fits
        ops, _ = plotting.layout(plotting.Figure([plotting.Panel(curves, "T", "K", "R", "Ω")]))
        return [op[3] for op in ops if op[0] == "text"]
    from labharness.reports.chart import FIT
    words = legend([plotting.Curve([0, 1], [0, 1], "A fit", "2a78d6", "fit"),
                    plotting.Curve([0, 1], [1, 2], "B fit", "eb6834", "fit")])
    assert "A fit" in words and "B fit" in words and "fits" not in words, words
    words = legend([plotting.Curve([0, 1], [0, 1], "τ = 6.23 ps", FIT, "fit", keyed=True),
                    plotting.Curve([0, 1], [1, 2], "τ = 7.1 ps", FIT, "fit", keyed=True)])
    assert "τ = 6.23 ps" in words and "τ = 7.1 ps" in words and "fits" not in words, words
    words = legend([plotting.Curve([0, 1], [0, 1], "A fit", FIT, "fit"), plotting.Curve([0, 1], [1, 2], "B fit", FIT,
                                                                                       "fit")])
    assert "fits" in words and "A fit" not in words, words


def test_a_curve_on_top_is_drawn_over_the_others(rt, drawn):
    """Priya (F156, Q112): the clean -20 dBm reference, listed first, was buried under three noisy traces. A curve
    with on_top: true is drawn after the others' points (fits still over all)."""
    unit_run(rt)
    datatools.plot_runs(rt, [{"run": "last", "x": "sw.x", "y": "t.k", "where": "g.v == 0", "label": "ref",
                              "color": "black", "on_top": True},
                             {"run": "last", "x": "sw.x", "y": "t.k", "where": "g.v == 1", "label": "noisy",
                              "color": "red"}])
    ops, _ = plotting.layout(drawn[-1])
    order = [op[2] for op in ops if op[0] in ("line", "dots") and op[2] in ("000000", "e34948")
             and len(op[1]) > 2]
    assert order and order[-1] == "000000", order


def test_markers_on_every_nth_point(rt, drawn):
    """Ngozi (Q159): marker thinning, a marker on every n-th point while the line runs through them all."""
    unit_run(rt)
    datatools.plot_runs(rt, [{"run": "last", "x": "sw.x", "y": "t.k", "where": "g.v == 0", "style": "both",
                              "marker_every": 3, "color": "black"}])
    ops, _ = plotting.layout(drawn[-1])
    dots = [op for op in ops if op[0] == "dots" and op[2] == "000000"]
    lines_ = [op for op in ops if op[0] == "line" and op[2] == "000000" and len(op[1]) > 2]
    assert len(dots) == 1 and len(dots[0][1]) == 4 and len(lines_[0][1]) == N, (dots, lines_)


@pytest.mark.parametrize("label, plain_", [
    ("$Q_\\mathrm{i}$ ($10^3$)", "Q_i (10³)"),
    ("Mean photon number $\\langle n \\rangle$", "Mean photon number ⟨n⟩"),
    ("Q\u1d62 (10\u00b3)", "Q_i (10³)"),
    ("$\\Delta R / R_0$ (%)", "ΔR/R_0 (%)"),   # (math ignores its spaces)
])
def test_math_and_unicode_subscripts_draw_in_every_format(label, plain_):
    """Priya (F143, F144, F150, Y046, Q112): '$Q_\\mathrm{i}$ ($10^3$)' was drawn literally; 'Qᵢ' and '⟨n⟩' drew as
    'Q?' and '?n?' in the PNG and PDF while the caption said they were drawn. A label's $...$ is read as its characters
    and sub- and superscripts, Unicode's subscript letters are drawn lowered, ⟨ ⟩ as the font's nearest brackets, and
    any glyph still missing is said."""
    text = plotting.markup(label)
    assert plotting.plain(text) == plain_, plotting.plain(text)
    fig = plotting.Figure([plotting.Panel([plotting.Curve([1, 2, 3], [1, 2, 3], "a")], "x", "", text, "",
                                          y_given=True)], "")
    ops, caption = plotting.layout(fig)
    assert not plotting.unshown(ops), plotting.unshown(ops)
    assert "$" not in " ".join(str(op[3]) for op in ops if op[0] == "text")
    for render in (plotting.to_png, plotting.to_svg, plotting.to_pdf):
        assert render(fig)


def test_a_glyph_the_font_lacks_is_said():
    """Priya (F143, F144): a character no format can draw, or math Kelvin doesn't read, is said in the caption, never a
    '?' or a literal command left unsaid."""
    fig = plotting.Figure([plotting.Panel([plotting.Curve([1, 2], [1, 2], "a")], "x", "", "温度", "")], "")
    _, caption = plotting.layout(fig)
    assert any("has no 温 度: drawn as ?" in c for c in caption), caption
    label = plotting.markup("$\\overline{n}$ (a.u.)")
    fig = plotting.Figure([plotting.Panel([plotting.Curve([1, 2], [1, 2], "a")], "x", "", label, "")], "")
    _, caption = plotting.layout(fig)
    assert any("\\overline is no math Kelvin draws" in c for c in caption), caption


def test_report_curves_under_fits_are_drawn_one_way():
    """Tomás (F059): a custom report's gate map drew its 227-point smu.V = -4 V row as dots under its fit, a '•' in the
    legend beside the 302-point rows' lines. Curves under fits are drawn alike in a chart."""
    from labharness.reports import pdf
    from labharness.reports.chart import Chart, Series
    xs = list(np.linspace(0, 1, 302))
    short = list(np.linspace(0, 1, 227))
    series = [Series("smu.V = -5 V", xs, [1.0] * 302, color="2a78d6"), Series("fit", xs, [1.0] * 302, fit=True,
                                                                              color="2a78d6"),
              Series("smu.V = -4 V", short, [2.0] * 227, color="eb6834"),
              Series("fit", short, [2.0] * 227, fit=True, color="eb6834")]
    real = pdf.Canvas.dots
    calls = []
    pdf.Canvas.dots = lambda self, pts, *a, **k: calls.append(len(pts)) or real(self, pts, *a, **k)
    try:
        pdf.plot(pdf.Canvas(), Chart("R", "B", "T", "Ω", series), 0, 0, 400)
    finally:
        pdf.Canvas.dots = real
    assert not [n for n in calls if n > 1], calls   # no curve's points as dots, nor a '•' key: both rows are lines
