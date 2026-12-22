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

# ------------------------------------------------------------------ F2: a unit given to an expression


def test_a_unit_given_to_a_unitless_expression_is_its_values_unit_as_they_are(rt):
    """Kenji: unit µV on an average of unitless columns gave a pV axis, off by 10^6, without a word."""
    run = ran(rt, GATE)
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "lockin.X + 0", "unit": "µV"}])
    assert "Plot: lockin.X + 0 (µV) vs smu.V (V)" in text
    assert "lockin.X + 0 has no unit of its own: its values are taken to be in µV" in text
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "lockin.X", "unit": "µV"}])   # a column's unit converts
    assert "Plot: lockin.X (µV) vs smu.V (V)" in text and "no unit of its own" not in text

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
