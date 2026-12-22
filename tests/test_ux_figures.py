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
