"""One unit system and one curve resolver (Kelvin 0.3.61, W4 part 1): every tool decides an expression's unit,
converts it and picks the rows to draw or fit in one place (units.py, datatools.Source.quantity, datatools.resolve), so
a unit or a row can't be right in one tool and wrong in another. Three rounds of simulated researchers found the same
fact decided five ways (Kenji's average of three V columns 10^6 off, Priya's where on a trace ignored); these are the
class tests, the journeys of the round-3 report, and one regression test per finding."""
import math
import re

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("h5py")

from labharness import ScriptedApprover, datatools, numbercheck, plotting, units, workbench  # noqa: E402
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


# ------------------------------------------------------------------ the class: tool x expression x unit family

# each family: the unit its three columns are in, a unit it converts to (and the factor), or None where it can't be
# shown in any other (a level in dB is logarithmic; counts are counts)
FAMILIES = {"V": ("mV", 1e3), "A": ("mA", 1e3), "Ohm": ("kOhm", 1e-3), "T": ("mT", 1e3), "Oe": ("T", 1e-4),
            "Hz": ("kHz", 1e-3), "s": ("ms", 1e3), "ps": ("ns", 1e-3), "K": ("mK", 1e3), "W": ("mW", 1e3),
            "dBm": ("mW", None), "counts": ("V", None)}
N = 21


def family_run(rt, unit):
    """A run of three columns in one unit (u.a, u.b, u.c) against a swept time in s, as Kelvin keeps any run."""
    run_id = "20261223-120000-family_%s" % re.sub(r"\W", "", unit)
    rec = RunRecord(run_id, rt.runs.home / run_id, {"plan": "family"}, "op")
    rec.set_columns({"axes": [{"key": "sw.x", "unit": "s"}],
                     "measures": [{"key": "u.%s" % k, "unit": unit} for k in "abc"]})
    for i in range(N):
        rec.add({"i": i, "t": float(i), "sw.x": 0.1 * i, "u.a": 2.0 + 0.1 * i, "u.b": 1.0 + 0.05 * i,
                 "u.c": 3.0 - 0.02 * i})
    rec.finish(status="done", points=N)
    return run_id


def squared(unit):
    return (units.parse(unit) ** 2).text()


# each form: the expression, its unit from the family's (U), and how its asked unit is made from the family's target
FORMS = {
    "column": ("u.a", lambda u: u, lambda t: t),
    "sum": ("u.a + u.b", lambda u: u, lambda t: t),
    "difference": ("u.a - u.b", lambda u: u, lambda t: t),
    "average": ("(u.a + u.b + u.c) / 3", lambda u: u, lambda t: t),
    "times a number": ("u.a * 0.5", lambda u: u, lambda t: t),
    "mean": ("mean(u.a) + 0 * u.b", lambda u: u, lambda t: t),
    "function": ("abs(u.a)", lambda u: u, lambda t: t),
    "product": ("u.a * u.b", squared, squared),
    "ratio": ("u.a / u.b", lambda u: "", lambda t: t),
}


def unit_text(u):
    return units.parse(u).text() if u else ""


@pytest.mark.parametrize("family", list(FAMILIES))
def test_every_tool_gives_an_expression_the_same_unit(rt, family):
    """The unit of each form of expression of a family's columns, as Source.quantity, compute, the Analysis pane,
    value_of and run_python's units say it: one answer (Kenji's average was V in the pane, unknown in fit_run)."""
    run = family_run(rt, family)
    src = datatools.Source(rt, run)
    for form, (text, unit_of, _) in FORMS.items():
        want = unit_text(unit_of(family))
        assert unit_text(src.quantity(text).unit) == want, (family, form, src.quantity(text))
        said = rt.compute(run, text)
        if want:
            assert ", in %s" % want in said.split("\n")[0], (family, form, said)
        else:
            assert ", in " not in said.split("\n")[0], (family, form, said)
        pane = workbench.compute(rt, {"runs": [run], "x": "sw.x", "y": text})
        assert unit_text(pane["axes"]["y_unit"]) == want, (family, form, pane["axes"])
        value, unit = rt.quantity_of(run, "mean(%s)" % text)
        assert unit_text(unit) == want and math.isfinite(value), (family, form, unit)
    assert src.units["u.a"] == family


@pytest.mark.parametrize("family", list(FAMILIES))
def test_every_tool_converts_an_expression_the_same_way(rt, family, drawn):
    """A unit asked for converts the values the same way in plot_runs and fit_run (through units.factor alone), and
    is refused the same way where it can't be (a level in dBm in mW, counts in V); values with no unit of their own
    (a ratio) are refused, and with assume_unit taken in it as they are, and said."""
    run = family_run(rt, family)
    target, factor = FAMILIES[family]
    src = datatools.Source(rt, run)
    for form, (text, unit_of, asked_of) in FORMS.items():
        own, asked = unit_of(family), asked_of(target)
        values = src.quantity(text).values
        if factor is None and own:
            for call in (lambda: datatools.plot_runs(rt, [{"run": run, "x": "sw.x", "y": text, "unit": asked}]),
                         lambda: datatools.fit_run(rt, run, "linear", x="sw.x", y=text, y_unit=asked, keep=False)):
                with pytest.raises(datatools.ToolError, match="can't be shown in"):
                    call()
            continue
        k = 1.0 if not own else factor ** 2 if form == "product" else factor
        # values with no unit of their own (a ratio) are never relabelled: refused, or with assume_unit taken as they
        # are, said (0.3.64: a column of volts with no unit was called µV, Kenji's F163)
        kw = {} if own else {"assume_unit": True}
        if not own:
            for call in (lambda: datatools.plot_runs(rt, [{"run": run, "x": "sw.x", "y": text, "unit": asked}]),
                         lambda: datatools.fit_run(rt, run, "linear", x="sw.x", y=text, y_unit=asked, keep=False)):
                with pytest.raises(datatools.ToolError, match="no unit of its own.*assume_unit: true"):
                    call()
        _, text_out = datatools.plot_runs(rt, [{"run": run, "x": "sw.x", "y": text, "unit": asked}], **kw)
        assert np.allclose(drawn[-1].panels[0].curves[0].ys, values * k), (family, form)
        if not own:
            said = "has no unit of its own: its values are taken to be in %s as they are" % units.spelled(asked)
            assert said in text_out, text_out
        _, fitted = datatools.fit_run(rt, run, "linear", x="sw.x", y=text, y_unit=asked, keep=False, **kw)
        a = np.polyfit(np.arange(N) * 0.1, values, 1)[1] * k   # the intercept, in the unit asked
        m = re.search(r"\n\s*a = \(?(-?[\d.]+)(?: ± [\d.]+\))?(e[-+]?\d+)?(?: ± [\d.]+)?(?: (\S+))?\n", fitted)
        assert m, fitted
        shown = float(m.group(1) + (m.group(2) or "")) * (units.factor(m.group(3), asked) if m.group(3) else 1.0)
        assert shown == pytest.approx(a, rel=2e-3, abs=1e-9), (form, fitted)


@pytest.mark.parametrize("family", ["V", "Oe", "dBm", "counts"])
def test_every_tool_refuses_an_unknown_unit_the_same_way(rt, family, drawn):
    """A unit Kelvin can't tell (a power of ten no prefix says: a gain, or a conversion by hand) is never relabelled:
    plot_runs, fit_run and the heat map refuse a unit asked, naming assume_unit, and take it as they are with it; the
    Analysis pane and compute say they can't tell."""
    run = family_run(rt, family)
    text = "u.a * 10"
    src = datatools.Source(rt, run)
    q = src.quantity(text)
    assert q.unit is None and "10¹" in q.why, q
    for call in (lambda **kw: datatools.plot_runs(rt, [{"run": run, "x": "sw.x", "y": text, "unit": "V"}], **kw),
                 lambda **kw: datatools.fit_run(rt, run, "linear", x="sw.x", y=text, y_unit="V", keep=False, **kw)):
        with pytest.raises(datatools.ToolError, match="can't be told.*assume_unit: true"):
            call()
        _, said = call(assume_unit=True)
        assert "taken to be in V as they are (assume_unit)" in said, said
    pane = workbench.compute(rt, {"runs": [run], "x": "sw.x", "y": text})
    assert pane["axes"]["y_unit"] == "" and any("can't be told" in n for n in pane["notes"]), pane["notes"]
    assert "its unit can't be told" in rt.compute(run, text)
    assert rt.quantity_of(run, "mean(%s)" % text)[1] is None


def test_run_pythons_units_are_the_runs_own(rt):
    """run_python gets a dict of each run's column units beside its arrays (runs[id].units), the same units every
    other tool reads."""
    run = family_run(rt, "Oe")
    _, out = datatools.run_python(rt, "r = runs[%r]\nprint('UNITS', r.units['u.a'], r.units['sw.x'])" % run, [run])
    assert "UNITS Oe s" in out, out


# ------------------------------------------------------------------ Kenji's journey: an old LabVIEW table, averaged

def kenji_table():
    """Kenji's 'old LabVIEW' pump-probe scans, three repeats in V (A = 5 µV, tau = 23.5 ps)."""
    import random
    random.seed(7)
    a, tau, t0, sig, off, noise = 5.0e-6, 23.5, 0.30, 0.51, 0.05e-6, 0.15e-6

    def model(t):
        z = (sig * sig / tau - (t - t0)) / (math.sqrt(2) * sig)
        return a / 2 * math.exp(sig * sig / (2 * tau * tau) - (t - t0) / tau) * math.erfc(z) + off
    delays = [round(-5 + 0.2 * k, 3) for k in range(51)] + [float(d) for d in range(6, 151, 2)]
    lines = ["Delay (ps),X_scan1 (V),X_scan2 (V),X_scan3 (V)"]
    for d in delays:
        lines.append("%s,%s" % (d, ",".join("%.6e" % (model(d) + random.gauss(0, noise)) for _ in range(3))))
    return "\n".join(lines) + "\n"


AVG = "(x_scan1 + x_scan2 + x_scan3) / 3"


def test_kenjis_journey_an_average_of_v_columns_fits_and_draws_in_uv(rt, tmp_path, drawn):
    """Kenji: fit_run exp_irf on '(x_scan1 + x_scan2 + x_scan3) / 3' with y_unit 'uV' gave 'A = (5.010 ± 0.025)e-6
    uV' (the V values called µV), and plot_runs with unit uV drew the average flat at 0 µV under the single scans."""
    run = imported(rt, tmp_path, "pp_sampleB.csv", kenji_table())
    _, text = datatools.fit_run(rt, run, "exp_irf", x="delay", y=AVG, y_unit="uV", keep=False)
    m = re.search(r"\n\s*A = ([\d.]+) ± [\d.]+ (\S+)", text)
    assert m and m.group(2) == "µV" and 4.8 < float(m.group(1)) < 5.2, text
    assert "converted from V to µV" in text and "no unit of its own" not in text, text
    datatools.plot_runs(rt, [{"run": run, "x": "delay", "y": "x_scan1", "unit": "uV"},
                             {"run": run, "x": "delay", "y": AVG, "unit": "uV"}])
    one, avg = drawn[-1].panels[0].curves
    assert 4.0 < np.nanmax(avg.ys) < 6.0 and abs(np.nanmax(avg.ys) - np.nanmax(one.ys)) < 1.0
    assert "V" in rt.compute(run, AVG).split("\n")[0]


# ------------------------------------------------------------------ Priya's journey: a power sweep's row by where

POWERS = ("plan: powers\nsetup: {vna.rf: on, vna.f_start: 3.99e9, vna.f_stop: 4.01e9, vna.points: 201}\n"
          "sweep: {vna.power: {values: [-80, -60, -40, -20]}}\nmeasure: [vna.S21]")


def test_priyas_journey_where_on_a_trace_draws_the_rows_it_picks(rt, drawn):
    """Priya: plot_runs of vna.S21 with where 'vna.power == -40' drew row 6 (-20 dBm) under her '-40 dBm' label; an
    impossible where drew the last row too."""
    run = ran(rt, POWERS)
    src = datatools.Source(rt, run)
    power = src.quantity("vna.power").values
    row = int(np.flatnonzero(power == -40)[0])
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "vna.S21", "where": "vna.power == -40", "label": "-40 dBm"}])
    (curve,) = drawn[-1].panels[0].curves
    assert np.allclose(curve.ys, src.trace("vna.S21", row)[1]) and curve.label == "-40 dBm"
    assert "the trace at row %d (vna.power = -40 dBm)" % row in text, text
    with pytest.raises(datatools.ToolError, match="no row of .* meets where vna.power == -45"):
        datatools.plot_runs(rt, [{"run": run, "y": "vna.S21", "where": "vna.power == -45"}])
    # a where that picks several rows draws each, named by its power
    datatools.plot_runs(rt, [{"run": run, "y": "vna.S21", "where": "vna.power < -50"}])
    assert [c.label for c in drawn[-1].panels[0].curves] == ["vna.power = -80 dBm", "vna.power = -60 dBm"]


def test_where_and_row_on_a_trace_pick_alike_in_every_tool(rt):
    """The curve resolver is one: fit_run and the Analysis pane take where on a trace as plot_runs does; fit_run,
    which fits one trace, says which rows a where picks; a row that doesn't meet where, or a key the branch can't use,
    is an error, never ignored."""
    run = ran(rt, POWERS)
    _, text = datatools.fit_run(rt, run, "lorentzian", y="vna.S21", where="vna.power == -40", keep=False)
    assert "the trace at row 2 (vna.power = -40 dBm)" in text, text
    with pytest.raises(datatools.ToolError, match="picks 2 rows .* fit_run takes one trace"):
        datatools.fit_run(rt, run, "lorentzian", y="vna.S21", where="vna.power < -50", keep=False)
    with pytest.raises(datatools.ToolError, match="row 3 of .* doesn't meet where"):
        datatools.fit_run(rt, run, "lorentzian", y="vna.S21", where="vna.power == -40", row=3, keep=False)
    pane = workbench.compute(rt, {"runs": [run], "y": "vna.S21", "where": "vna.power == -40"})
    assert [c["label"].split(" · ")[1] for c in pane["curves"]] == ["row 2"]
    with pytest.raises(datatools.ToolError, match="x doesn't apply to vna.S21, a trace"):
        datatools.plot_runs(rt, [{"run": run, "y": "vna.S21", "x": "vna.power"}])
    with pytest.raises(datatools.ToolError, match="a curve takes .*; not wher"):
        datatools.plot_runs(rt, [{"run": run, "y": "vna.S21", "wher": "vna.power == -40"}])
    gate = ran(rt, "plan: g\nsweep: {smu.V: {from: 0, to: 1, points: 5}}\nmeasure: [lockin.X]")
    with pytest.raises(datatools.ToolError, match="row picks a trace's point"):
        datatools.plot_runs(rt, [{"run": gate, "y": "lockin.X", "row": 2}])


# ------------------------------------------------------------------ the findings, one test each

def test_F002_an_average_of_v_columns_is_fitted_in_the_unit_asked_on_a_measured_run(rt):
    """Kenji (F002): fit_run on a measured run with y '(lockin.X + lockin.Y) / 2', y_unit 'nV' read 'residuals
    0.004436 fV rms ... b = (8 ± 41)e-13 nV/ps': the V values were called nV."""
    run = ran(rt, "plan: g\nsetup: {lockin.amplitude: 0.05, smu.output: on}\nsweep: {smu.V: {from: 0, to: 3, "
                  "points: 31}}\nmeasure: [lockin.X, lockin.Y]")
    _, text = datatools.fit_run(rt, run, "linear", x="smu.V", y="(lockin.X + lockin.Y) / 2", y_unit="nV", keep=False)
    assert "converted from V to nV" in text and "fV" not in text, text
    mean = abs(float(np.nanmean(datatools.Source(rt, run).quantity("(lockin.X + lockin.Y) / 2").values)))
    m = re.search(r"residuals ([\d.]+) (\S+) rms", text)
    assert m and m.group(2) in ("nV", "µV", "mV"), text   # the scatter of microvolt readings, not femtovolts
    assert mean > 1e-9


def test_F009_compute_plot_runs_and_the_pane_agree_on_an_averages_unit(rt, tmp_path):
    """Kenji (F009): an average of V columns was V in the Analysis pane and unitless in fit_run, plot_runs and
    compute, contrary to data.md."""
    run = imported(rt, tmp_path, "pp_sampleB.csv", kenji_table())
    assert datatools.Source(rt, run).quantity(AVG).unit == "V"
    assert workbench.compute(rt, {"runs": [run], "x": "delay", "y": AVG})["axes"]["y_unit"] == "V"
    assert "values, in V" in rt.compute(run, AVG)
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "delay", "y": AVG, "unit": "uV"}])
    assert "no unit of its own" not in text and "converted from V to µV" in text, text


def test_F003_where_on_a_trace_curve_draws_the_row_it_picks_under_the_label(rt, drawn):
    """Priya (F003): where 'vna.power < -75' with label 'should be -80 dBm' drew the -20 dBm trace (the last row)."""
    run = ran(rt, POWERS)
    datatools.plot_runs(rt, [{"run": run, "y": "vna.S21", "where": "vna.power < -75", "label": "should be -80 dBm"}])
    (curve,) = drawn[-1].panels[0].curves
    assert np.allclose(curve.ys, datatools.Source(rt, run).trace("vna.S21", 0)[1])


def test_F010_a_comparison_of_rows_by_where_draws_each_its_own_row(rt, drawn):
    """Priya (F010): a 3-curve comparison with where -40 and -20 dBm drew row 6 twice, one under the -40 dBm legend."""
    run = ran(rt, POWERS)
    src = datatools.Source(rt, run)
    datatools.plot_runs(rt, [{"run": run, "y": "vna.S21", "where": "vna.power == %d" % p, "label": "%d dBm" % p}
                             for p in (-80, -40, -20)])
    curves = drawn[-1].panels[0].curves
    for c, row in zip(curves, (0, 2, 3)):
        assert np.allclose(c.ys, src.trace("vna.S21", row)[1]), c.label
    assert len({tuple(np.round(c.ys, 6)) for c in curves}) == 3


def test_F034_F066_labels_that_name_their_unit_are_kept_as_given(rt, tmp_path, drawn):
    """Kenji (F034, F066): x_label 'Pump-probe delay (ps)' and y_label 'ΔX (µV)' read 'ΔX (µV) (µV) vs Pump-probe
    delay (ps) (ps)' in the caption and on the axes."""
    run = imported(rt, tmp_path, "pp_sampleB.csv", kenji_table())
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "delay", "y": AVG, "unit": "uV"}],
                                  x_label="Pump-probe delay (ps)", y_label="ΔX (µV)")
    assert text.startswith("Plot: ΔX (µV) vs Pump-probe delay (ps);"), text
    words = [op[3] for op in plotting.layout(drawn[-1])[0] if op[0] == "text"]
    assert "ΔX (µV)" in words and "Pump-probe delay (ps)" in words and not any("(µV) (" in w for w in words)
    # a label's unit is its axis's: the values are drawn in it, never relabelled
    datatools.plot_runs(rt, [{"run": run, "x": "delay", "y": AVG}], y_label="ΔX (µV)")
    panel = drawn[-1].panels[0]
    ys = panel.curves[0].ys
    assert 4.0 < np.nanmax(ys) < 6.0 and panel.y_unit == "µV", (np.nanmax(ys), panel.y_unit)
    ax = plotting.axis(ys, panel.y_unit, panel.y_label, False, fixed=panel.y_fixed, given=panel.y_given)
    assert ax.title == "ΔX (µV)" and 3.0 <= max(float(t) for t in ax.labels) < 7.0, (ax.title, ax.labels)
    with pytest.raises(datatools.ToolError, match="y_label says µV but .* is asked in mV"):
        datatools.plot_runs(rt, [{"run": run, "x": "delay", "y": AVG, "unit": "mV"}], y_label="ΔX (µV)")


def test_F072_an_x_label_with_its_unit_is_not_given_it_twice(rt, tmp_path):
    """Ngozi (F072): x_label 'T (K)' drew 'T (K) (K)' in the PNG, PDF and SVG; 'R / R(2 K)' holds a number in its
    bracket, so it is no unit: the values' own is said after it, once (rt.r / 102 is in Ω by its column, a number
    being a pure number; a ratio of columns has none)."""
    table = "T (K),R (Ohm)\n" + "".join("%d,%.1f\n" % (t, 100 + t) for t in range(2, 40))
    run = imported(rt, tmp_path, "rt.csv", table)
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "temperature", "y": "r / 102"}], x_label="T (K)",
                                  y_label="R / R(2 K)", formats=["png", "svg"])
    assert text.startswith("Plot: R / R(2 K) (Ω) vs T (K);") and "(K) (K)" not in text, text
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "temperature", "y": "r / interp(2, temperature, r)"}],
                                  x_label="T (K)", y_label="R / R(2 K)")
    assert text.startswith("Plot: R / R(2 K) vs T (K);"), text
    # a column's or an expression's own name still gets its unit: it is no label anyone gave
    assert plotting.axis([1, 2], "V", "abs(lockin.X)", False).title == "abs(lockin.X) (V)"
    assert units.label_unit("R / R(2 K)") is None and units.label_unit("T (K)") == "K"


def test_F089_a_percent_label_is_not_given_its_unit_again(rt):
    """Tomás (F089): y '100 * (lockin.X / min(lockin.X) - 1)' with y_label 'MR (%)' drew 'MR (%) (%)'."""
    run = ran(rt, "plan: mr\nsetup: {lockin.amplitude: 0.05}\nsweep: {magnet.B: {from: 0, to: 1, points: 11}}\n"
                  "measure: [magnet.B_actual, lockin.X]")
    curve = {"run": run, "x": "magnet.B_actual", "y": "100 * (lockin.X / min(lockin.X) - 1)"}
    _, text = datatools.plot_runs(rt, [curve], y_label="MR (%)")
    assert text.startswith("Plot: MR (%) vs magnet.B_actual (") and "(%) (%)" not in text, text


def test_F055_a_cards_range_has_a_unit_on_both_ends(rt):
    """Alex (F055): check_script's card read 'the script uses 0.001 … 10 mA; 10 mA is beyond its limits (1e-09 …
    100 µA)': each lower end in A beside an upper end in mA."""
    from labharness.labconfig import Allowed
    from labharness.scriptrun import _beyond_limits
    _, spec = rt.lab.resolve("smu.compliance_I")
    assert Allowed(lo=0.001, hi=0.01).show(spec) == "1 … 10 mA"
    lo, hi = rt.lab.instruments["smu"].limits("compliance_I")
    said = _beyond_limits(rt.lab, "smu.compliance_I", [0.01])
    assert "(%s)" % units.range_text(lo, hi, "A") in said and "e-0" not in said, said
    assert units.range_text(1e-9, 1e-4, "A") == "1 nA … 100 µA"
    assert units.range_text(-5, 5, "V") == "-5 … 5 V"


def test_F071_the_device_reports_ranges_explored_have_units(rt):
    """Mei (F071): the device report's Ranges explored read 'lockin.amplitude 0.1 0.1 3' and 'smu.compliance_I 1e-08
    1e-08 1', no unit on either end."""
    from labharness.reports import kinds
    rt.mount(None, {"id": "mc", "name": "MC-G1"})
    run = ran(rt, "plan: g\nsetup: {lockin.amplitude: 0.1, smu.compliance_I: 1.0e-8, smu.output: on}\n"
                  "sweep: {smu.V: {from: -1, to: 1, points: 5}}\nmeasure: [lockin.X]\nafter: {smu.V: 0}")
    dg = kinds.digest(rt._run_dir(run))
    table = kinds._ranges([dg], lambda key: getattr(rt._spec(key), "unit", "") or "")
    rows = {r[0]: r[1:3] for r in table.rows}
    assert rows["lockin.amplitude"] == ["100 mV", "100 mV"] and rows["smu.compliance_I"] == ["10 nA", "10 nA"], rows
    assert rows["smu.V"] == ["-1 V", "1 V"], rows


def test_F078_the_caption_gives_its_ranges_in_the_axis_unit(rt):
    """Priya (F078): 'Plot: vna.S21 (dB) vs frequency (GHz); x from 3.995e+09 to 4.005e+09': Hz under a GHz axis."""
    run = ran(rt, POWERS)
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "vna.S21", "where": "vna.power < -75"}])
    assert re.search(r"vs frequency \(GHz\); x from 3\.99 GHz to 4\.01 GHz", text), text
    assert "e+09" not in text


def test_F085_a_caption_range_has_the_figures_that_tell_its_ends_apart():
    """Sam (F085): look_at said 'y from 12.5 mW to 12.5 mW' for a laser power that changed in its fourth figure."""
    from labharness.pictures import charts_caption
    from labharness.reports.chart import Chart, Series
    ch = Chart("laser.P_detected", "tc.setpoint", "K", "W",
               [Series("laser.P_detected", [4, 8, 12, 16, 20],
                       [0.0124973, 0.0124991, 0.0125002, 0.0125013, 0.0125021])])
    said = charts_caption([ch])
    assert "y from 12.497 mW to 12.502 mW" in said and "x from 4 K to 20 K" in said, said
    assert units.ends(1.0, 1.0, "V") == ("1 V", "1 V")


def test_F120_a_field_in_oe_is_shown_in_tesla_as_mu0_h(rt, tmp_path):
    """Ngozi (F120): x_unit 'T' on a field in Oe was 'Oe can't be shown in T' with no way forward; field/10000 'worked'
    by being taken as T as it was. Oe converts (μ0H), and a hand conversion asks for assume_unit, saying so."""
    run = imported(rt, tmp_path, "mr_2k_log_us.csv", "Field (Oe),R (Ohm)\n" + "".join(
        "%d,%.2f\n" % (h, 100 + 1e-6 * h * h) for h in range(-5000, 5001, 500)))
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "field", "y": "r"}], x_unit="T")
    assert "vs μ0·field (T); x from -0.5 T to 0.5 T" in text, text
    assert "converted from Oe to T as μ0H" in text
    with pytest.raises(datatools.ToolError, match="a column's own unit in T, which converts"):
        datatools.plot_runs(rt, [{"run": run, "x": "field / 10000", "y": "r"}], x_unit="T")
    assert units.factor("kOe", "mT") == pytest.approx(100) and units.factor("G", "T") == pytest.approx(1e-4)
    with pytest.raises(units.UnitError, match="logarithmic"):
        units.factor("dBm", "mW")


def test_F136_a_hand_converted_expression_is_drawn_in_its_unit_with_assume_unit(rt, drawn):
    """Tomás (F136): 'lockin.X / 100 / 1e-8: uV can't be shown in Ohm' for his R = V / gain / I; and 'R_xx: no column
    R_xx' without naming the run that lacked it."""
    run = ran(rt, "plan: g\nsetup: {lockin.amplitude: 0.05}\nsweep: {smu.V: {from: 0, to: 1, points: 5}}\n"
                  "measure: [lockin.X]")
    with pytest.raises(datatools.ToolError, match="µV can't be shown in Ω.*assume_unit: true"):
        datatools.plot_runs(rt, [{"run": run, "y": "lockin.X / 100 / 1e-8", "unit": "Ohm"}])
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "lockin.X / 100 / 1e-8", "unit": "Ohm", "assume_unit": True}])
    values = datatools.Source(rt, run).quantity("lockin.X / 100 / 1e-8").values
    assert np.allclose(drawn[-1].panels[0].curves[0].ys, values) and "(Ω, assumed)" in text.split("\n")[0], text
    assert "is in µV by its columns; its values are taken to be in Ω as they are (assume_unit)" in text
    with pytest.raises(datatools.ToolError, match="run %s has no column 'R_xx'" % run):
        datatools.plot_runs(rt, [{"run": run, "y": "R_xx * 2"}])


def test_F070_a_kept_fits_caption_names_the_quantity_plotted(rt):
    """Mei (F070): look_at captioned an R_xx plot 'Dashed: lorentzian fit to lockin.X'."""
    chain = {"excitation": {"source": "lockin.amplitude", "form": "rms", "series_resistor": 10e6},
             "readings": {"lockin.X": {"gain": 100, "name": "R_xx"}}}
    rt.mount(None, {"id": "gr01", "name": "Gr01"})
    rt.measurement_chain(chain=chain)
    run = ran(rt, "plan: dirac\nsetup: {lockin.amplitude: 0.05, smu.output: on}\nsweep: {smu.V: {from: 0, to: 3, "
                  "points: 61}}\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0}")
    (chart,) = [c for c in rt._collector().run(run, []).charts if c.title == "R_xx"]
    assert "lockin.X" not in chart.caption.split(" From the measurement chain")[0], chart.caption
    if "Dashed:" in chart.caption:
        assert "fit to R_xx." in chart.caption, chart.caption


def test_F068_the_number_check_reads_cm2_per_volt_second_as_written_in_ascii():
    """Mei (F068): 'mobility 5590 cm^2/(V s)' was 'not found: 5590 cm^2' beside a kept fit of 5590 ± 65 cm2/(V s);
    'cm²/(V·s)' passed."""
    fit = {"params": ["mobility"], "values": [5590.4], "errors": [65.0], "units": ["cm²/(V·s)"]}
    for written in ("5590 cm^2/(V s)", "5590 cm²/(V·s)", "5590 cm2/(V s)"):
        assert numbercheck.check("mobility %s" % written, [fit])["missing"] == [], written
    assert numbercheck.check("mobility 5590 cm^2/(V s)", [{"values": [5590.4], "errors": [65.0],
                                                           "units": ["cm2/(V s)"]}])["missing"] == []
    assert numbercheck.check("mobility 7000 cm^2/(V s)", [fit])["missing"] == ["7000 cm^2/(V s)"]


def test_F080_the_number_check_reads_tera_ohm_as_reports_print_it():
    """Adeyemi (F080): '1.008 TΩ' was rejected beside the run's '1007.5 ± 9.0 GΩ' (its report prints 1.008 ± 0.009
    TΩ)."""
    result = {"name": "resistance (1/slope)", "num": 1.0075e12, "err": 9.0e9, "unit": "Ω"}
    assert numbercheck.check("the leakage resistance is about 1.008 TΩ", [result])["missing"] == []
    assert numbercheck.check("about 1.008 TOhm", [result])["missing"] == []
    assert numbercheck.check("about 2.1 TΩ", [result])["missing"] == ["2.1 TΩ"]
    from labharness.reports import numbers
    assert numbers.prose("R = 1007.5 ± 9.0 GΩ") == "R = 1.008 ± 0.009 TΩ"


def test_F124_the_number_check_reads_ranges_and_spans_in_words():
    """Priya (F124): 'from 3.998 to 4.002 GHz' gave 'not found: 3.998 to', and 'over 4 MHz' (the sweep's span) 'not
    found: 4 MHz'."""
    plan = ("plan: s21\nsetup: {vna.f_start: 3.998e9, vna.f_stop: 4.002e9, vna.points: 401, vna.averages: 50}\n"
            "measure: [vna.S21]")
    assert numbercheck.check("S21 from 3.998 to 4.002 GHz", [plan])["missing"] == []
    assert numbercheck.check("S21 at -40 dBm over 4 MHz with 50 averages", [plan, {"power": -40}])["missing"] == []
    assert numbercheck.check("S21 over 7 MHz", [plan])["missing"] == ["7 MHz"]   # a span nobody swept
    assert numbercheck.check("from -80 to -20 dBm", [{"sweep": {"from": -80, "to": -20}}])["missing"] == []


# ------------------------------------------------------------------ the review of 0.3.61, one test each

def lockin_run(rt):
    """A lock-in's X in V (about 5 µV), its phase in deg and a counter's rate in counts/s, against smu.V."""
    run_id = "20261223-120000-lk"
    rec = RunRecord(run_id, rt.runs.home / run_id, {"plan": "lk"}, "op")
    rec.set_columns({"axes": [{"key": "smu.V", "unit": "V"}],
                     "measures": [{"key": "lockin.X", "unit": "V"}, {"key": "lockin.theta", "unit": "deg"},
                                  {"key": "ctr.rate", "unit": "counts/s"}, {"key": "smu.I", "unit": "A"},
                                  {"key": "dx", "unit": "uV"}]})
    for i in range(11):
        rec.add({"i": i, "t": float(i), "smu.V": 0.1 * i, "lockin.X": 5e-6 + 1e-7 * i, "lockin.theta": 10.0 + i,
                 "ctr.rate": 25000.0 + 100 * i, "smu.I": 1e-6 * i, "dx": 0.2})
    rec.finish(status="done", points=11)
    return run_id


def y_axis(fig):
    p = fig.panels[0]
    return plotting.axis([v for c in p.curves for v in c.ys], p.y_unit, p.y_label, False, fixed=p.y_fixed,
                         given=p.y_given)


def test_review_a_label_whose_bracket_names_no_unit_gets_the_values_unit(rt, drawn):
    """The review (high): 'Signal (uV rms)', 'X (lock-in)' and 'Count rate (kcps)' drew raw volts and counts/s under
    the person's words, no unit anywhere (0.3.60 added the unit and rescaled). A bracket naming a unit, with a word
    after it or before a bracket of words, is the axis's unit; any other gets the values' own after it."""
    run = lockin_run(rt)
    for label, y, title, top in (("Signal (uV rms)", "lockin.X", "Signal (uV rms)", 6.0),
                                 ("X (lock-in)", "lockin.X", "X (lock-in) (µV)", 6.0),
                                 ("Resistance (sample A)", "lockin.X", "Resistance (sample A) (µV)", 6.0),
                                 ("Voltage (mV) [lock-in]", "lockin.X", "Voltage (mV) [lock-in]", 0.006),
                                 ("Count rate (kcps)", "ctr.rate", "Count rate (kcps)", 26.0)):
        _, text = datatools.plot_runs(rt, [{"run": run, "x": "smu.V", "y": y}], y_label=label)
        ax = y_axis(drawn[-1])
        assert ax.title == title, (label, ax.title)
        assert max(float(t) for t in ax.labels) == pytest.approx(top), (label, ax.labels)
        assert text.startswith("Plot: %s vs" % title), text
    # run_python's plot draws a run's column under a label the same way (plotting.axis)
    assert plotting.axis([5e-6, 6e-6], "V", "X (lock-in)", False, given=True).title == "X (lock-in) (µV)"
    assert units.label_unit("Signal (uV rms)") == "uV" and units.label_unit("Voltage (mV) [lock-in]") == "mV"


def test_review_a_label_in_another_spelling_of_the_values_unit_draws_them(rt, drawn):
    """The review: 'Phase (°)' on a lock-in's phase in deg, 'Count rate (cps)' and 'Intensity (a.u.)' on counts/s were
    refused as units of another kind, talking of gains; 'I(V)' names its argument, not the unit of a current."""
    run = lockin_run(rt)
    assert units.same("deg", "°") and units.same("counts/s", "cps") and units.factor("kcps", "counts/s") == 1e3
    for label, y, title, top in (("Phase (°)", "lockin.theta", "Phase (°)", 20.0),
                                 ("Count rate (cps)", "ctr.rate", "Count rate (cps)", 26000.0),
                                 ("Intensity (a.u.)", "ctr.rate", "Intensity (a.u.)", 26000.0),   # as they are
                                 ("I(V)", "smu.I", "I(V) (µA)", 10.0)):
        datatools.plot_runs(rt, [{"run": run, "x": "smu.V", "y": y}], y_label=label)
        ax = y_axis(drawn[-1])
        assert ax.title == title, (label, ax.title)
        assert max(float(t) for t in ax.labels) == pytest.approx(top), (label, ax.labels)
    # a label naming another unit of the kind asked is still refused, never drawn wrong
    with pytest.raises(datatools.ToolError, match="y_label says mV but lockin.X is asked in uV"):
        datatools.plot_runs(rt, [{"run": run, "x": "smu.V", "y": "lockin.X", "unit": "uV"}], y_label="X (mV)")


def test_review_a_figure_kept_by_0360_with_keys_it_took_no_notice_of_is_drawn_again(rt):
    """The review: a figure 0.3.60 kept with a curve's color and marker (keys it ignored), 'row' on a column or 'x' on
    a trace in its record, was 'not rebuilt: a curve takes run, x, y, …'. Drawn again, they are left out and said;
    a new figure is still refused them."""
    import json
    from pathlib import Path
    run = lockin_run(rt)
    powers = ran(rt, POWERS)
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "smu.V", "y": "lockin.X"},
                                       {"run": powers, "y": "vna.S21", "where": "vna.power == -40"}], name="old")
    record = re.search(r"its record: (\S+)\.json", text).group(1)
    path = Path(rt.data_dir) / "figures" / (record + ".json")
    saved = json.loads(path.read_text(encoding="utf-8"))
    curves = saved["spec"]["curves"]
    saved["spec"].pop("looks", None)                          # a record from before a curve's look was drawn (0.3.63)
    curves[0].update(color="red", marker="o", row=2)          # as 0.3.60 kept them, drawing without them
    curves[1].update(x="vna.power")
    path.write_text(json.dumps(saved), encoding="utf-8")
    _, text = datatools.rebuild_figure(rt, record)
    assert "left out color, marker" in text and "left out row 2" in text and "left out x vna.power" in text, text
    with pytest.raises(datatools.ToolError, match="a curve takes .*; not colour"):   # a key no curve takes
        datatools.plot_runs(rt, [{"run": run, "x": "smu.V", "y": "lockin.X", "colour": "red"}])


def test_review_counts_after_span_words_are_counts():
    """The review: 'smoothed over 5 points and averaged over 3 sweeps', 'waited over 2 hours' were 'not found' (0.3.60
    checked none of them): a span is a number in a unit, the rest are counts as anywhere else."""
    rec = {"plan": "g", "sweep": {"smu.V": {"from": 0, "to": 1, "points": 21}}, "value": 4.2, "unit": "K"}
    assert numbercheck.check("The trace was smoothed over 5 points and averaged over 3 sweeps.", [rec]) == {
        "checked": 0, "found": [], "missing": []}
    assert numbercheck.check("We waited over 2 hours for the fridge.", [rec])["missing"] == []
    assert numbercheck.check("The gate swept over 1 V.", [rec])["missing"] == []   # a span still is one


def test_review_a_mean_of_any_number_of_columns_keeps_their_unit_and_a_prefix_read_is_said(rt):
    """The review: an average of ten or a hundred V columns over 10 or 100 had no unit (fit_run refused µV, naming
    assume_unit, which would call volts µV); x / 1000 read as kV converted to µV without saying a gain of 1000 would
    leave it in V."""
    run_id = "20261223-120000-scans"
    rec = RunRecord(run_id, rt.runs.home / run_id, {"plan": "scans"}, "op")
    keys = ["s%d.x" % k for k in range(10)]
    rec.set_columns({"axes": [{"key": "delay", "unit": "ps"}], "measures": [{"key": k, "unit": "V"} for k in keys]})
    for i in range(11):
        rec.add(dict({"i": i, "t": float(i), "delay": float(i)}, **{k: 5e-6 + 1e-9 * i for k in keys}))
    rec.finish(status="done", points=11)
    src = datatools.Source(rt, run_id)
    for text in ("(%s) / 10" % " + ".join(keys), "(%s) * 0.1" % " + ".join(keys), "(s0.x + s1.x) / 2"):
        assert src.quantity(text).unit == "V", text
    _, said = datatools.fit_run(rt, run_id, "linear", x="delay", y="(%s) / 10" % " + ".join(keys), y_unit="uV",
                                keep=False)
    assert re.search(r"\n\s*a = 5\.000\d* ± [\d.]+ µV", said) and "converted from V to µV" in said, said
    _, said = datatools.fit_run(rt, run_id, "linear", x="delay", y="s0.x / 1000", y_unit="uV", keep=False)
    assert "s0.x / 1000 converted from kV to µV (its 10⁻³ read as a change of prefix, kV for V: were it a gain or a " \
           "count, it would be in V)" in said, said
    assert src.quantity("s0.x / 100").unit is None   # a power of ten no prefix says: still can't be told


def test_review_a_fit_kept_by_0360_on_an_expression_is_drawn_on_its_data(rt, drawn):
    """The review: a fit 0.3.60 kept on an average of V columns asked in µV was fitted on the volts as they were (it
    called the average unitless); drawn by 0.3.61, which reads the average in V, it was scaled by 10⁻⁶, flat at zero
    under its data. The factor a fit applied is kept with it, and an older fit's notes say what it converted."""
    from labharness import fitting
    run = family_run(rt, "V")
    src = datatools.Source(rt, run)
    avg = "(u.a + u.b + u.c) / 3"
    x, y = src.quantity("sw.x").values, src.quantity(avg).values
    result = fitting.fit(fitting.MODELS["linear"](), x, y, x_unit="s", y_unit="mV")
    fitting.store(src.folder, "avg_mv", result, {      # as 0.3.60 kept it: on the values as they were
        "model": "linear", "x": "sw.x", "y": avg, "x_unit": "", "y_unit": "mV", "notes": [
            "%s has no unit of its own: its values are taken to be in mV as they are (scale the expression to convert "
            "them)" % avg]})
    datatools.plot_runs(rt, [{"run": run, "x": "sw.x", "y": avg, "unit": "mV", "fit": "avg_mv"}])
    data, fit = drawn[-1].panels[0].curves
    assert np.nanmax(fit.ys) == pytest.approx(np.nanmax(data.ys), rel=0.05), (np.nanmax(fit.ys), np.nanmax(data.ys))
    # one 0.3.60 converted is undone by what its notes say; one kept now by the factor it keeps
    assert datatools._fitted_factor({"y": "b", "y_unit": "T", "notes": ["b converted from mT to T"]}, "y") == 1e-3
    _, said = datatools.fit_run(rt, run, "linear", x="sw.x", y=avg, y_unit="mV", name="avg_now")
    (kept,) = [f for f in fitting.stored(src.folder) if f["name"] == "avg_now"]
    assert kept["spec"]["y_factor"] == pytest.approx(1e3) and kept["spec"]["x_factor"] == 1.0


def test_review_the_number_check_reads_prefixed_rad_deg_bar_and_torr():
    """The review: '2.5 mrad', '5.2 mTorr', '12.5 mdeg', '1.5 kbar' were found by 0.3.60 and missing in 0.3.61, whose
    shared prefixes covered only units.BASES."""
    for text, rec in (("rotation 2.5 mrad", {"theta": 0.0025, "unit": "rad"}),
                      ("base pressure 5.2 mTorr", {"pressure": 0.0052, "unit": "Torr"}),
                      ("CD 12.5 mdeg", {"cd": 0.0125, "unit": "deg"}),
                      ("pressure 1.5 kbar", {"p": 1500.0, "unit": "bar"}),
                      ("chamber at 5 mbar", {"p": 5, "unit": "mbar"})):
        assert numbercheck.check(text, [rec])["missing"] == [], text
    assert numbercheck.check("rotation 2.5 rad", [{"theta": 0.0025, "unit": "rad"}])["missing"] == ["2.5 rad"]


def test_review_every_range_has_the_figures_that_tell_its_ends_apart(rt):
    """The review: F085's rule reached only two captions: '2.87 … 2.87 GHz' on a card, '12.5 mW to 12.5 mW' in the
    device report, look_at's map and the Analysis pane's analyst."""
    from labharness.pictures import map_caption
    from labharness.reports import kinds
    from labharness.web import analyst
    assert units.range_text(2.86994e9, 2.86996e9, "Hz") == "2.8699 … 2.8700 GHz"
    assert units.range_text(0.0124973, 0.0125021, "W") == "12.497 … 12.502 mW"
    assert units.range_text(-0.2, 0.6, "V") == "-200 … 600 mV"   # the potentiostat's card (test_techniques)
    z = np.array([[0.0124973, 0.0125002], [0.0125013, 0.0125021]])
    said = map_caption("P", [1.0, 2.0], [3.9995e9, 4.0004e9], z, "vna.f", "Hz", "stage.y", "mm", "W")
    assert "dark purple 12.497 mW to yellow 12.502 mW" in said and "3.999 GHz to 4 GHz" in said, said
    seen = analyst.seen({"axes": {"x_unit": "K", "y_unit": "W"}, "curves": [
        {"label": "pl", "x": [4.0, 8.0, 20.0], "y": [0.0124973, 0.0125002, 0.0125021]}]}, lambda r: "P vs T")
    assert "y from 12.497 mW to 12.502 mW" in seen, seen
    table = kinds._ranges([type("D", (), {"ranges": {"vna.f": (2.86994e9, 2.86996e9)}, "setup": {},
                                          "units": {"vna.f": "Hz"}})()])
    assert table.rows[0][1:3] == ["2.8699 GHz", "2.8700 GHz"], table.rows


def test_review_ranges_on_cards_reports_and_the_config_history_say_their_unit(rt):
    """The review: 'outside the device's limits (-1e-08 to 1e-08)', a fit's 'window 3.998e+09 to 4.002e+09' under a
    GHz axis, 'limits widened, [1e-09, 0.0001] → [1e-09, 0.001]': bare ends beside values in units."""
    from labharness import protection
    from labharness.configversions import card_changes, lab_changes
    from labharness.reports.collect import _fit_words
    assert protection.summary({"limits": {"smu.I": [-1e-8, 1e-8]}}, rt.lab) == ["smu.I from -10 to 10 nA"]
    assert _fit_words({"fit": {"model": "lorentzian", "window": [3.998e9, 4.002e9]}}, "Hz") == \
        "lorentzian (window 3.998 to 4.002 GHz)"
    lab = "lab: Bench\ninstruments:\n  smu:\n    card: keithley/2400\n    limits: { compliance_I: [1.0e-9, 1.0e-4] }\n"
    found = lab_changes(lab, lab.replace("1.0e-4", "1.0e-3"), lambda key: getattr(rt._spec(key), "unit", ""))
    assert [c["text"] for c in found] == ["smu.compliance_I: limits widened, [1 nA, 100 µA] → [1 nA, 1 mA]"]
    card = "card: 1\nid: my/h\nparameters:\n  P: {kind: drive, unit: W, limits: [0, 2]}\n"
    assert [c["text"] for c in card_changes(card, card.replace("[0, 2]", "[0, 20]"))] == [
        "my/h P: limits widened, [0, 2 W] → [0, 20 W]"]


def test_review_error_bars_are_drawn_in_ys_unit_from_their_own(rt, drawn):
    """The review: error bars in µV on a curve in V were drawn 0.2 V long (scaled by y's factor, never converted from
    their own unit, as fit_run's sigma is)."""
    run = lockin_run(rt)
    datatools.plot_runs(rt, [{"run": run, "x": "smu.V", "y": "lockin.X", "errors": "dx"}])
    (c,) = drawn[-1].panels[0].curves
    assert np.allclose(c.yerr, 2e-7), c.yerr


def test_review_the_panes_scale_step_converts_a_unit_given_alone(rt, drawn):
    """The review: the Analysis pane's scale step with unit 'uV' on V values called the volts µV (y 5e-06, 'uV', no
    note). A unit given alone converts, as fit_run's y_unit does, and is refused where it can't be; a fit kept after
    it is drawn on its column again."""
    run = lockin_run(rt)
    spec = {"runs": [run], "x": "smu.V", "y": "lockin.X", "steps": [{"op": "scale", "unit": "uV"}]}
    out = workbench.compute(rt, spec)
    assert out["axes"]["y_unit"] == "µV" and out["curves"][0]["y"][0] == pytest.approx(5.0), out["axes"]
    assert "lockin.X converted from V to µV" in out["notes"], out["notes"]
    with pytest.raises(workbench.AnalysisError, match="lockin.X is in V, which can't be shown in Ω"):
        workbench.compute(rt, dict(spec, steps=[{"op": "scale", "unit": "Ω"}]))
    spec = {"runs": [run], "x": "smu.V", "y": "lockin.X", "steps": [{"op": "scale", "unit": "uV"}],
            "fit": {"model": "linear"}}
    workbench.keep(rt, spec, name="lin_uv")
    datatools.plot_runs(rt, [{"run": run, "x": "smu.V", "y": "lockin.X", "fit": "lin_uv"}])
    data, fit = drawn[-1].panels[0].curves
    assert np.nanmax(fit.ys) == pytest.approx(np.nanmax(data.ys), rel=0.02), (np.nanmax(fit.ys), np.nanmax(data.ys))


def test_review_a_where_naming_a_column_a_run_lacks_names_the_run(rt):
    """The review: F136's naming reached a curve's column, not its where: 'where: no column 'magnet.B_actual''."""
    a = ran(rt, "plan: a\nsweep: {smu.V: {from: 0, to: 1, points: 5}}\nmeasure: [lockin.X, magnet.B_actual]")
    b = ran(rt, "plan: b\nsweep: {smu.V: {from: 0, to: 1, points: 5}}\nmeasure: [lockin.X]")
    with pytest.raises(datatools.ToolError, match="where: run %s has no column 'magnet.B_actual'" % b):
        datatools.plot_runs(rt, [{"run": r, "y": "lockin.X", "where": "magnet.B_actual >= 0"} for r in (a, b)])


def test_review_a_long_word_in_a_record_is_read_once():
    """The review: span_values tried its key pattern from every character of a long word (a run's base64 note of
    42668 characters took 69 s on every write_entry)."""
    import time
    blob = "Ab9" * 20000
    t = time.perf_counter()
    assert numbercheck.span_values({"note": blob, "plan": "sweep: {smu.V: {from: 0, to: 2}}"}) == [(2.0, None)]
    assert time.perf_counter() - t < 2.0


def test_review_a_scripts_setting_in_ghz_is_read_against_a_drive_in_hz():
    """The review: a script setting commented in GHz or MHz wasn't checked against the drive's limits for its card:
    the comment's units were read with a prefix table of its own, without G, M or f."""
    from labharness.scriptrun import _scale_in
    assert _scale_in("stop frequency, GHz", "Hz") == 1e9 and _scale_in("span, MHz", "Hz") == 1e6
    assert _scale_in("bias, uA", "A") == pytest.approx(1e-6) and _scale_in("ramp rate, V/s", "V") is None
