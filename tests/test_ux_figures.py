"""Figures as the ten simulated researchers of 2026-12-22 drew them: a kept fit on a curve whose y is scaled, a unit
given to an expression, repeats and there-and-back sweeps in look_at and the reports, Greek letters and superscripts
in PDFs, labels and legends as given, decades on log axes, a trace per row, the range asked for, tick labels for
unitless values, and the color scale's ticks."""
import importlib.util
import re
import zlib
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("h5py")

from labharness import ScriptedApprover, datatools, pictures, plotting  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from labharness.reports import chart, pdf as P  # noqa: E402
from labharness.reports.model import Report, RunPart  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402

GATE = ("plan: gate\nsetup: {lockin.amplitude: 0.05, smu.output: on}\nsweep: {smu.V: {from: 0, to: 3, points: 61}}\n"
        "settle: 0.5\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0}")
REPEAT = ("plan: rep\nsetup: {lockin.amplitude: 0.05, smu.output: on}\nrepeat: 3\nsweep: {smu.V: {from: 0, to: 3, "
          "points: 13}}\nmeasure: [lockin.X]\nafter: {smu.V: 0}")
BACK = ("plan: back\nsetup: {lockin.amplitude: 0.05, smu.output: on}\nsweep: {smu.V: {from: 0, to: 3, points: 13, "
        "back: true}}\nmeasure: [lockin.X]\nafter: {smu.V: 0}")
POWERS = ("plan: powers\nsetup: {vna.rf: on, vna.f_start: 3.99e9, vna.f_stop: 4.01e9, vna.points: 201}\n"
          "sweep: {vna.power: {values: [-30, -20]}}\nmeasure: [vna.S21]")


@pytest.fixture
def rt(tmp_path):
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 200), tmp_path / "data")


@pytest.fixture
def drawn(monkeypatch):
    """The figures plot_runs draws, as laid out."""
    figs = []
    real = plotting.to_png

    def keep(fig):
        figs.append(fig)
        return real(fig)
    monkeypatch.setattr(plotting, "to_png", keep)
    return figs


def ran(rt, plan):
    return re.search(r"run (\S+) done", rt.run(plan)).group(1)


def texts(ops):
    return [op[3] for op in ops if op[0] == "text"]

# ------------------------------------------------------------------ F1: a kept fit on a scaled curve


def test_a_kept_fit_is_drawn_as_its_curve_scales_x_and_y(rt, drawn):
    """Okafor: a fit kept on resistance (kOhm), drawn on the curve resistance * 1000 in Ω, came out a flat dashed line
    at 0 and stretched the axis to -1 kΩ."""
    run = ran(rt, GATE)
    datatools.fit_run(rt, run, "lorentzian", y="lockin.X", name="peak")
    datatools.plot_runs(rt, [{"run": run, "y": "lockin.X * 1e6", "unit": "µV", "fit": "peak"}])
    data, fit = drawn[-1].panels[0].curves
    assert fit.style == "fit" and np.max(fit.ys) == pytest.approx(np.max(data.ys), rel=0.1)
    datatools.plot_runs(rt, [{"run": run, "x": "smu.V * 1000", "y": "lockin.X", "fit": "peak"}])
    data, fit = drawn[-1].panels[0].curves
    assert fit.xs[int(np.argmax(fit.ys))] == pytest.approx(data.xs[int(np.argmax(data.ys))], rel=0.05)
    with pytest.raises(datatools.ToolError, match=r"peak was fitted on y = lockin\.X, not lockin\.X \*\* 2"):
        datatools.plot_runs(rt, [{"run": run, "y": "lockin.X ** 2", "fit": "peak"}])


def test_a_fit_kept_after_the_analysis_panes_scale_is_drawn_at_its_curves_scale(rt, drawn):
    """Review: a fit kept in the Analysis pane after a scale step (to µV) was scaled again onto lockin.X * 1e6, 10^6
    times too large; after a step that is no scale (a derivative) it was refused as fitted on lockin.X."""
    from labharness import workbench
    run = ran(rt, GATE)
    spec = {"runs": [run], "x": "smu.V", "y": "lockin.X", "steps": [{"op": "crop", "lo": 0.2},
                                                                    {"op": "scale", "factor": 1e6, "unit": "µV"}],
            "fit": {"model": "lorentzian"}}
    workbench.keep(rt, spec, name="peak_uV")
    for y, unit in (("lockin.X * 1e6", "µV"), ("lockin.X", "µV"), ("lockin.X", "")):
        datatools.plot_runs(rt, [{"run": run, "y": y, "unit": unit, "fit": "peak_uV"}])
        data, fit = drawn[-1].panels[0].curves
        assert np.nanmax(fit.ys) == pytest.approx(np.nanmax(data.ys), rel=0.1), (y, unit)
    workbench.keep(rt, dict(spec, steps=[{"op": "deriv"}], fit={"model": "line"}), name="slope")
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "lockin.X", "fit": "slope"}])
    assert "slope was fitted after the Analysis pane's steps (deriv): drawn as fitted" in text

# ------------------------------------------------------------------ F2: a unit given to an expression


def test_a_unit_given_to_a_unitless_expression_is_its_values_unit_as_they_are(rt):
    """Kenji: unit µV on an average of unitless columns gave a pV axis, off by 10^6, without a word."""
    run = ran(rt, GATE)
    # i * 1.5: values with no unit of their own are refused a unit (0.3.64: never relabelled, Kenji's F163), and with
    # assume_unit taken to be in the one given as they are, and said
    with pytest.raises(datatools.ToolError, match="no unit of its own.*assume_unit: true"):
        datatools.plot_runs(rt, [{"run": run, "y": "i * 1.5", "unit": "µV"}])
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "i * 1.5", "unit": "µV"}], assume_unit=True)
    assert "Plot: i * 1.5 (µV, assumed) vs smu.V (V)" in text
    assert "i * 1.5 has no unit of its own: its values are taken to be in µV" in text
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "i * 1.5", "unit": "V"}],   # in V: shown in a prefix of it
                                  assume_unit=True)
    assert "Plot: i * 1.5 (V, assumed) vs smu.V (V)" in text and "taken to be in V as they are" in text
    # lockin.X * 1.5: a pure number keeps the column's unit (0.3.61), so it converts as a column does
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "lockin.X * 1.5", "unit": "µV"}])
    assert "Plot: lockin.X * 1.5 (µV) vs smu.V (V)" in text and "no unit of its own" not in text, text
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "lockin.X", "unit": "µV"}])   # a column's unit converts
    assert "Plot: lockin.X (µV) vs smu.V (V)" in text and "no unit of its own" not in text
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "lockin.X + 0", "unit": "µV"}])   # and an expression's own
    assert "Plot: lockin.X + 0 (µV) vs smu.V (V)" in text and "no unit of its own" not in text

# ------------------------------------------------------------------ F3: repeats and there-and-back sweeps


def test_repeats_are_a_curve_each_and_a_there_and_back_sweep_its_way_up_and_down(rt):
    """Kenji: look_at and the report joined a repeat's sweeps with straight lines back to the start; Adeyemi and Mei:
    a back: true sweep's way up and way down were one line in one color."""
    rep = ran(rt, REPEAT)
    (c,) = [c for c in rt._collector().run(rep, []).charts if c.title == "lockin.X"]
    curves = [s for s in c.series if not s.fit]
    assert [s.name for s in curves] == ["repeat 1", "repeat 2", "repeat 3"]
    assert all(s.xs == curves[0].xs and len(s.xs) == 13 for s in curves)
    back = ran(rt, BACK)
    (c,) = [c for c in rt._collector().run(back, []).charts if c.title == "lockin.X"]
    up, down = [s for s in c.series if not s.fit]
    assert (up.name, down.name) == ("up", "down")
    assert up.xs == sorted(up.xs) and down.xs == sorted(down.xs, reverse=True) and up.xs[-1] == down.xs[0] == 3
    _, caption = rt.look(back)
    assert "2 curves: up blue, down orange; 13 points per curve" in caption


def test_the_runs_one_fit_over_its_repeats_is_dark_in_the_pdf_and_every_repeat_keeps_its_line(rt):
    """Review: in the scan report's PDF the run's one fit, after its last repeat (or its way down), was drawn in that
    curve's color, that curve lost its line, and the legend said 'fits' for one fit. (The way there and back is the
    same Lorentzian line at 1.5 V as the repeats: its noise taken along each way, 0.3.63, it is no parabola.)"""
    for plan, names, model in ((REPEAT, ["repeat 1", "repeat 2", "repeat 3"], "lorentzian"),
                               (BACK, ["up", "down"], "lorentzian")):
        (ch,) = [c for c in rt._collector().run(ran(rt, plan), []).charts if c.title == "lockin.X"]
        assert [s.name for s in ch.series if not s.fit] == names
        assert [s.fit for s in ch.series] == [False] * len(names) + [True]
        c = P.Canvas()
        P.plot(c, ch, 0, 0, 300)
        curves = [op for op in c.ops if b" S Q" in op and op.count(b" l ") >= 5]   # polylines, not ticks or samples
        for k in range(len(names)):
            assert any(op.startswith(b"q %s RG" % P._rgb(P.SERIES[k]).encode()) and b" d " not in op for op in curves)
        (fit,) = [op for op in curves if b"[2.9 2.2] 0 d" in op]
        assert fit.startswith(b"q %s RG" % P._rgb(P.NEAR_BLACK).encode())
        said = b" ".join(op for op in c.ops if op.startswith(b"BT"))
        assert b"(%s fit) Tj" % model.encode() in said and b"(fits) Tj" not in said


def test_no_stroke_back_to_the_start_in_look_at_reports_or_slides():
    """The plots of look_at, the PDF and the slides break a curve where x jumps back, as plot_runs does."""
    xs = [9.0, 13.0, 17.0, 21.0, 25.0] * 3
    ys = [1.0, 2.0, 3.0, 2.5, 1.5] * 3
    ch = chart.Chart("lockin.X", "stage.position", "mm", "V", [chart.Series("lockin.X", xs, ys)])
    ((_, _, segments),) = chart.layout(ch, 400, 300, P.measure).lines   # pictures and pptx draw this
    assert [len(s) for s in segments] == [5, 5, 5]
    c = P.Canvas()
    P.plot(c, ch, 0, 0, 300)
    strokes = [op for op in c.ops if op.startswith(b"q %s RG" % P._rgb(P.SERIES[0]).encode())]
    assert len(strokes) == 3
    down = chart.Chart("x", "smu.V", "V", "V", [chart.Series("x", [4.0, 3.0, 2.0, 1.0, 0.0] * 2, [1.0, 2.0, 3.0, 4.0,
                                                                                               5.0] * 2)])
    assert [len(s) for s in chart.layout(down, 400, 300, P.measure).lines[0][2]] == [5, 5]   # a sweep downward too

# ------------------------------------------------------------------ F4: Greek letters and superscripts in PDFs


def pdf_ops(data):
    out = b""
    for m in re.finditer(rb"stream\n(.*?)\nendstream", data, re.S):
        try:
            out += zlib.decompress(m.group(1))
        except zlib.error:
            pass
    return out


def test_pdfs_draw_greek_letters_and_a_superscript_minus(tmp_path):
    """Kenji: 'ΔR' printed as 'Delta R' in plot_runs' PDF; Mei: 'm⁻²' as 'm?²' in the scan report."""
    c = P.Canvas()
    c.text(10, 20, "ΔR, τ = 3 ps, n0 3.25e14 m⁻²", 9, "serif")
    (op,) = c.ops
    assert b"Delta" not in op and b"tau" not in op and b"?" not in op
    assert b"/F6 9 Tf (D) Tj" in op and b"/F6 9 Tf (t) Tj" in op and re.search(rb"Ts \(-\) Tj", op)
    assert P.measure("Δ", 10, "serif") == pytest.approx(6.12)
    part = RunPart("a", "dirac", "done", "", "", "1 of 1", "agent",
                   results=[chart.Table(["Quantity", "Value"], [["n0", "(3.25 ± 0.06)e14 m⁻²"], ["ΔR", "2 Ω"]])])
    report = Report("ΔR of graphene", "1 run", "Dec 22 2026", "lab", False, runs=[part])
    assert P.unshown(report) == ""
    path = tmp_path / "r.pdf"
    P.write_pdf(report, path)
    ops = pdf_ops(path.read_bytes())
    assert b"Delta" not in ops and b"m?" not in ops and b"(D) Tj" in ops
    fig = plotting.Figure([plotting.Panel([plotting.Curve([0, 1, 2], [1e-6, 3e-6, 2e-6])], "delay", "ps", "ΔR", "V")])
    data = plotting.to_pdf(fig)   # plot_runs' PDF, in Helvetica
    ops = pdf_ops(data)
    assert b"/BaseFont /Symbol" in data and b"Delta" not in ops and b"(D) Tj" in ops


def test_courier_and_a_pdfs_metadata_write_a_power_after_a_caret_and_every_greek_letter_by_name(tmp_path):
    """Review: in Courier (a plan's code) and the PDF's /Title, '10⁴' printed '104', another number; and Greek letters
    Courier has no spelling for ('ε', 'η', 'ρ') printed '?' with no word on the first page."""
    assert P.encode("10⁴ m⁻² 10⁻¹² m² ε Λ") == "10^4 m^-2 10^-12 m² epsilon Lambda".encode("cp1252")
    part = RunPart("a", "ε sweep", "done", "", "", "1 of 1", "agent",
                   plan_text="plan: ε sweep\n# n0 near 10⁴ m⁻², η and ρ below\nsweep: {smu.V: {from: 0, to: 1}}")
    report = Report("ρ at 10⁴", "1 run", "Dec 22 2026", "lab", False, runs=[part])
    assert P.unshown(report) == ""
    path = tmp_path / "r.pdf"
    P.write_pdf(report, path)
    data = path.read_bytes()
    ops = pdf_ops(data)
    assert b"near 10^4 m^-2, eta and rho below" in ops and b"?" not in ops
    assert b"/Title (rho at 10^4)" in data
    fig = plotting.Figure([plotting.Panel([plotting.Curve([0, 1], [1, 2])], "t", "s", "n", "")], title="n at 10⁴")
    assert b"/Title (n at 10^4)" in plotting.to_pdf(fig)
    c = P.Canvas()
    c.text(0, 10, "m⁻²", 9, "serif")   # Times still raises it
    assert re.search(rb"\(m\) Tj /F5 5.85 Tf 2.52 Ts \(-\) Tj 0 Ts", c.ops[0])

# ------------------------------------------------------------------ F5: labels as given


def test_labels_as_given_a_named_curve_in_the_legend_and_decades_on_log_axes(rt, drawn):
    """Priya: '(row 1)' added to her label; her one curve's label not shown; ticks '100000, 1e+06'; '(log)' in the
    axis title."""
    run = ran(rt, POWERS)
    datatools.plot_runs(rt, [{"run": run, "y": "vna.S21", "row": 1, "label": "4 MHz span, 1 avg"}])
    (curve,) = drawn[-1].panels[0].curves
    assert curve.label == "4 MHz span, 1 avg"
    assert "4 MHz span, 1 avg" in texts(plotting.layout(drawn[-1])[0])   # in the legend
    datatools.plot_runs(rt, [{"run": run, "y": "vna.S21", "row": 1}])
    (curve,) = drawn[-1].panels[0].curves
    assert curve.label == "" and "vna.S21 (row 1)" not in texts(plotting.layout(drawn[-1])[0])
    ax = plotting.axis([1e3, 1e6], "", "mean photon number", True)
    assert ax.labels == ["10³", "10⁴", "10⁵", "10⁶"] and ax.title == "mean photon number"
    assert plotting.axis([1e-3, 1], "Hz", "f", True).labels == ["10⁻³", "10⁻²", "10⁻¹", "10⁰"]
    gate = ran(rt, GATE)
    _, text = datatools.plot_runs(rt, [{"run": gate, "y": "smu.V / smu.I", "unit": "Ω", "where": "smu.V > 0"}],
                                  y_log=True)
    assert "(Ω, log)" in text   # the caption still says so


def test_run_pythons_plot_names_its_axes_by_their_columns(tmp_path, monkeypatch):
    """Priya: run_python's plot() labelled its axes 'x (log)' and 'y'."""
    path = Path(plotting.__file__).parent / "data" / "sandbox" / "kelvin_sandbox.py"
    spec = importlib.util.spec_from_file_location("kelvin_sandbox_test", path)
    ks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ks)
    ns = ks._namespace({"runs": {"r1": {"folder": str(tmp_path)}}}, str(tmp_path), {"numpy": True})
    run = ns["run"]
    run._loaded = True   # read on first use: given here instead
    run._data.update({"smu.V": np.linspace(1, 3, 5), "lockin.X": np.linspace(1e-6, 3e-6, 5)})
    run._units.update({"smu.V": "V", "lockin.X": "V"})
    figs = []
    monkeypatch.setattr(plotting, "to_png", lambda fig: figs.append(fig) or b"")
    ns["plot"]((run["smu.V"], run["lockin.X"]), x_log=True)
    p = figs[-1].panels[0]
    assert (p.x_label, p.x_unit, p.y_label, p.y_unit) == ("smu.V", "V", "lockin.X", "V")
    ns["plot"]((np.arange(3), np.arange(3) ** 2))   # not a run's column: no name made up
    p = figs[-1].panels[0]
    assert (p.x_label, p.y_label) == ("", "")

# ------------------------------------------------------------------ F6: fits matched to their curves


def test_each_kept_fit_takes_its_curves_color_and_name_and_the_legend_its_style(rt, drawn):
    """Okafor: every fit a black dash named 'expression fit'; Kenji and Mei: a line in the legend for points."""
    a = ran(rt, GATE)
    b = ran(rt, GATE.replace("plan: gate", "plan: gate2").replace("to: 3", "to: 2.5"))
    for run in (a, b):
        datatools.fit_run(rt, run, "lorentzian", y="lockin.X", name="peak")
    datatools.plot_runs(rt, [{"run": a, "y": "lockin.X", "label": "first", "style": "points", "fit": "peak"},
                             {"run": b, "y": "lockin.X", "label": "second", "style": "points", "fit": "peak"}])
    curves = drawn[-1].panels[0].curves
    # the kept fit's own name is the caption's, never the legend's (Kenji's 'exp_irf fit (decay_irf_avg3)', F108)
    assert [(c.label, c.style) for c in curves] == [("first", "points"), ("first lorentzian fit", "fit"),
                                                     ("second", "points"), ("second lorentzian fit", "fit")]
    # each fit dark, a colour none of the curves has, over its curve: in its curve's colour it vanished into that
    # curve's points and error bars (Kenji, round 3; 0.3.62)
    from labharness.reports.chart import FIT
    assert curves[1].color == curves[3].color == FIT and curves[0].color != curves[2].color and \
        FIT not in (curves[0].color, curves[2].color)
    ops = plotting.layout(drawn[-1])[0]
    at = {op[3]: i for i, op in enumerate(ops) if op[0] == "text"}
    # one dark dashed "fits" in the legend says them all (Ngozi, 2026-12-22, second round)
    assert ops[at["first"] - 1][0] == "dots" and ops[at["fits"] - 1][0] == "line"
    assert ops[at["fits"] - 1][4] is True and ops[at["fits"] - 1][2] == FIT and "first lorentzian fit" not in at

# ------------------------------------------------------------------ F7, F8: a trace per row; the range asked for


def test_group_on_a_trace_draws_a_curve_per_row(rt, drawn):
    """Priya: group 'outer' on a trace drew only the last trace, without a word."""
    run = ran(rt, POWERS)
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "vna.S21", "group": "outer"}])
    assert [c.label for c in drawn[-1].panels[0].curves] == ["vna.power = -30 dBm", "vna.power = -20 dBm"]
    assert "2 curves" in text
    # review: a repeated run's rows were named alike, 'vna.power = -30 dBm' twice
    run = ran(rt, POWERS.replace("plan: powers", "plan: powers2\nrepeat: 2"))
    datatools.plot_runs(rt, [{"run": run, "y": "vna.S21", "group": "outer"}])
    assert [c.label for c in drawn[-1].panels[0].curves] == [
        "vna.power = -30 dBm, repeat 1", "vna.power = -20 dBm, repeat 1", "vna.power = -30 dBm, repeat 2",
        "vna.power = -20 dBm, repeat 2"]
    datatools.plot_runs(rt, [{"run": run, "y": "vna.S21", "group": "vna.power"}])   # a column that repeats
    assert [c.label for c in drawn[-1].panels[0].curves] == [
        "vna.power = -30 dBm (row 0)", "vna.power = -20 dBm (row 1)", "vna.power = -30 dBm (row 2)",
        "vna.power = -20 dBm (row 3)"]


def test_the_caption_gives_the_range_asked_for(rt):
    """Priya: x_range [3994, 4006] MHz, and the caption said 'x from 3990 to 4010'."""
    run = ran(rt, GATE)
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "lockin.X"}], x_range=[1, 2])
    assert "x from 1 V to 2 V (as asked)" in text and "x from 0 V to 3 V" not in text
    # review: one end asked for, and the caption called the axis's other end '(as asked)' too
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "lockin.X"}], x_range=[1, None])
    assert "x from 1 V (as asked) to the data's 3 V," in text
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "lockin.X"}], x_range=[None, 2])
    assert "x from the data's 0 V to 2 V (as asked)," in text

# ------------------------------------------------------------------ F9: tick labels for unitless values


def test_unitless_small_values_tick_in_a_power_of_ten():
    """Alex: a script run's y ticks read '0.0000000000020' with no unit."""
    assert chart.scale_of([0, 1e-12, 2e-12], "") == (1e-12, "×10⁻¹²")
    assert chart.scale_of([0, 2e5], "counts") == (1e5, "×10⁵ counts")
    assert chart.scale_of([0, 0.5], "") == (1.0, "") and chart.scale_of([0, 2e-12], "A") == (1e-12, "pA")
    ch = chart.Chart("I", "V", "", "", [chart.Series("I", [0, 1, 2], [0, 1e-12, 2e-12])])
    geo = chart.layout(ch, 400, 300, P.measure)
    assert geo.title == "I (×10⁻¹²)" and [t for _, t in geo.y_ticks] == ["0", "0.5", "1.0", "1.5", "2.0"]
    assert plotting.axis([0, 2e-12], "", "I", False).title == "I (×10⁻¹²)"


def test_the_caption_names_an_axis_without_its_power_of_ten_beside_the_values_as_they_are(rt):
    """Review: the caption said 'lockin.X * 1e-7 (×10⁻¹²)' beside y from 1.45018e-12, which reads as 1.45e-24."""
    ax = plotting.axis([0, 2e5], "counts", "N", False)
    assert (ax.title, ax.said) == ("N (×10⁵ counts)", "N (counts)")
    assert plotting.axis([0, 2e-6], "V", "X", False).said == ""   # an SI prefix: as before
    _, text = datatools.plot_runs(rt, [{"run": ran(rt, GATE), "y": "lockin.X * 1e-7"}])
    # y in its own numbers, never beside the axis's power of ten; its ends are the data's, whose last digits are the
    # simulated noise (0.3.63's runs reads a lab watch at each point, which moves its draws)
    assert re.search(r"Plot: lockin\.X \* 1e-7 vs smu\.V \(V\); x from 0 V to 3 V, y from 1\.4\d+e-12 to 4\.8\d+e-12",
                     text) and "×10" not in text, text

# ------------------------------------------------------------------ F10: the color scale; report overlays


def test_the_color_scale_has_ticks_and_report_overlays_have_colors(rt, drawn, monkeypatch):
    """Tomás: only the ends of the color bar labeled; a 5-gate overlay in the report in near-identical grays."""
    plan = ("plan: map\nsweep: {smu.V: {from: 0, to: 1, points: 9}, laser.power: {from: 0, to: 0.001, points: 9}}\n"
            "measure: [counter.rate]")
    run = ran(rt, plan)
    datatools.plot_runs(rt, heat_map={"run": run, "z": "counter.rate"})
    heat = drawn[-1].panels[0].heat
    marks = plotting._heat_ticks(np, heat)
    assert len(marks) >= 3 and all(label in texts(plotting.layout(drawn[-1])[0]) for _, label in marks)
    said = []
    real = pictures.Canvas.text
    monkeypatch.setattr(pictures.Canvas, "text", lambda self, x, y, s, *a, **k: said.append(s) or real(self, x, y, s,
                                                                                                        *a, **k))
    outs, ins, z = [0.0, 1.0, 2.0], [float(i) for i in range(10)], np.arange(30, dtype=float).reshape(3, 10)
    pictures.map_png("z", outs, ins, z, "x", "", "y", "", "")
    assert {"0", "10", "20"} <= set(said)
    rgb = [tuple(int(c[i:i + 2], 16) for i in (0, 2, 4)) for c in P.SERIES[:5]]
    assert len(set(P.SERIES[:5])) == 5 and all(max(c) - min(c) > 60 for c in rgb)   # five colors, no grays
