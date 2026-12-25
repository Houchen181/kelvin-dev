"""Fits, as ten simulated researchers used them on the virtual lab with Kelvin 0.3.59 (second UX round, 2026-12-22):
fit_run's x_unit and y_unit relabelled a run's columns instead of converting them; a fit's residuals sat beside its
points, not under them; exp_irf started from the wrong side of a pump-probe trace with little negative delay; a forced
exponential gave a rise-then-decay trace a decay length; a Lorentzian whose power fits below zero was kept by fit_run
and refused by analyze_run; a Rabi's π time ignored the fitted phase; a weighted fit whose sigma were too small said
only that; the noise was called rms; and a report gave one slope two ways."""
import math
import re

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("h5py")

from labharness import ScriptedApprover, datatools, fitting  # noqa: E402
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
    return re.search(r" as run (\S+): ", out).group(1)   # not the newest id: two made in one second sort by name


def value(text, name):
    """A parameter's value as fit_text writes it ('  R0 = 2.759973 ± 0.000066 kΩ'): the number before ±, in its unit
    without a prefix (2759.973)."""
    m = re.search(r"^  %s = \(?([-\d.]+)(?: ± [\d.]+\)?(e[-+]?\d+))?(?: ± [\d.]+)? ?(\S*)" % re.escape(name), text,
                  re.M)
    assert m, text
    unit = m.group(3)
    scale = {"k": 1e3, "M": 1e6, "m": 1e-3, "µ": 1e-6, "n": 1e-9}.get(unit[:1], 1) \
        if unit[1:] in ("Ω", "V", "A", "T", "s", "Hz") else 1
    return float(m.group(1) + (m.group(2) or "")) * scale

# ------------------------------------------------------------------ F002, F011: units asked are converted to


MR_LOG = "B (mT),R (kOhm)\n" + "".join(
    "%d,%.6f\n" % (b, 2.76 * (1 + 0.065 * (b / 1000.0) ** 2) + 0.0004 * math.sin(7 * k))
    for k, b in enumerate(range(-2000, 2001, 100)))


def test_fit_run_converts_a_columns_values_to_the_units_asked(rt, tmp_path):
    """Ngozi fitted a Jülich MR log in kOhm against mT with x_unit 'T' and y_unit 'Ohm': 'R0 = 2.75992' (kΩ, said
    as Ω), 'c2 = 6.5e-8' (per mT², said per T²), residuals '0.0005 Ohm rms' and an x axis '(kT)' from -2 to 2.
    datatools relabelled the columns (x_unit or the column's own) without converting them."""
    run = imported(rt, tmp_path, "mr_juelich.csv", MR_LOG)
    png, text = datatools.fit_run(rt, run, "R0*(1 + c2*x**2)", x="b", y="r", x_unit="T",
                                  y_unit="Ohm", name="MR_relative")
    assert abs(value(text, "R0") - 2760) < 1 and abs(value(text, "c2") - 0.065) < 0.001, text
    assert "b converted from mT to T" in text and "r converted from kΩ to Ω" in text, text
    # 0.3 Ω, not 0.0003 (Ohm as asked is Ω, and takes its prefix: 0.3.61)
    assert re.search(r"residuals (0\.[0-9]+ Ω|[1-9][0-9]{2}(\.[0-9]+)? mΩ) rms", text), text
    (kept,) = fitting.stored(rt._run_dir(run), with_data=True)
    assert kept["x_unit"] == "T" and kept["y_unit"] == "Ω" and abs(max(kept["x"]) - 2.0) < 1e-9, kept["x_unit"]
    # a model's own units follow: the curvature per T², not per mT² called T²
    _, text = datatools.fit_run(rt, run, "quadratic", x="b", y="r", x_unit="T",
                                y_unit="kOhm", keep=False)
    assert abs(value(text, "c") - 2.76 * 0.065) < 0.002 and "kΩ/T²" in text, text
    # a unit the values can't be given in is refused, never written over them
    with pytest.raises(datatools.ToolError, match="mT can't be shown in s"):
        datatools.fit_run(rt, run, "quadratic", x="b", y="r", x_unit="s")
    # an expression has the unit its columns give it (b / 1000 is in T), so nothing is taken on trust
    _, text = datatools.fit_run(rt, run, "quadratic", x="b / 1000", y="r", x_unit="T",
                                keep=False)
    assert abs(value(text, "c") - 2.76 * 0.065) < 0.002 and "no unit of its own" not in text, text
    # values with no unit of their own are never relabelled: refused, or with assume_unit taken in the one given, said
    # (0.3.64: Kenji's volts called µV, F163)
    bare = imported(rt, tmp_path, "bare.csv", "x,y\n" + "".join("%d,%.4f\n" % (k, 1 + 0.01 * k * k)
                                                                for k in range(-10, 11)))
    with pytest.raises(datatools.ToolError, match="x has no unit of its own.*assume_unit: true"):
        datatools.fit_run(rt, bare, "quadratic", x="x", x_unit="T", keep=False)
    _, text = datatools.fit_run(rt, bare, "quadratic", x="x", x_unit="T", keep=False, assume_unit=True)
    assert "x has no unit of its own: its values are taken to be in T as they are" in text, text


def test_a_sigma_given_as_a_number_is_in_ys_own_unit_as_one_given_as_text(rt, tmp_path):
    """The review: with y_unit 'Ohm' on a kOhm column, sigma "0.0004" was converted with y (reduced chi-squared 0.506)
    and sigma 0.0004 was not (5.06e+05, its errors 700 times too small). In 0.3.59 both were in the column's unit."""
    run = imported(rt, tmp_path, "mr_juelich.csv", MR_LOG)
    reds = []
    for sigma in (0.0004, "0.0004"):
        _, text = datatools.fit_run(rt, run, "quadratic", x="b", y="r", x_unit="T", y_unit="Ohm",
                                    sigma=sigma, keep=False)
        reds.append(float(re.search(r"\(reduced ([\d.e+-]+)[,)]", text).group(1)))   # (0.3.64: ", p = ...")
    assert reds[0] == pytest.approx(reds[1]) and reds[0] < 2, reds


def test_a_fit_kept_in_converted_units_is_drawn_on_its_column_in_its_own(rt, tmp_path):
    """The fit kept in T and Ω, drawn over the column in mT and kOhm (plot_runs with fit), lies over the points: in
    the column's own units again, not 1000 times off."""
    run = imported(rt, tmp_path, "mr_juelich.csv", MR_LOG)
    datatools.fit_run(rt, run, "R0*(1 + c2*x**2)", x="b", y="r", x_unit="T", y_unit="Ohm",
                      name="MR_relative")
    src = datatools.Source(rt, run)
    (kept,) = fitting.stored(src.folder, with_data=True)
    fx, fy = fitting.kept_curve(kept)
    fx, fy = datatools._own_units(kept, fx, fy)
    assert abs(fx.min() + 2000) < 1e-6 and abs(fx.max() - 2000) < 1e-6, (fx.min(), fx.max())
    assert abs(fy.min() - 2.76) < 0.001 and abs(fy.max() - 2.76 * 1.26) < 0.002, (fy.min(), fy.max())
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "b", "y": "r", "fit": "MR_relative"}])
    assert "failed" not in text, text

# ------------------------------------------------------------------ F090: residuals under their points


def test_a_fits_residuals_sit_under_its_points():
    """Ngozi's quadratic on the Jülich MR: the main panel's x = -2 tick at about px 46, the residual panel's at 68,
    x = 0 at 488 and 499. Each panel took its left margin from its own y labels (2.95 against -0.5)."""
    from labharness import plotting
    from labharness.reports.chart import AXIS
    b = np.arange(-2000.0, 2001.0, 100.0)
    r = 2759.9 * (1 + 0.065 * (b / 1000) ** 2) + 0.4 * np.sin(7 * np.arange(b.size))
    result = fitting.fit(fitting.MODELS["quadratic"](), b, r, x_unit="mT", y_unit="Ohm")
    ops, _ = plotting.layout(plotting.fit_figure(result, fitting.curve(fitting.MODELS["quadratic"](), result), "B",
                                                 "R"))
    # each panel's y axis: the long vertical line at its plot's left edge
    lefts = [op[1][0][0] for op in ops if op[0] == "line" and op[2] == AXIS and len(op[1]) == 2 and
             op[1][0][0] == op[1][1][0] and abs(op[1][1][1] - op[1][0][1]) > 40]
    assert len(lefts) == 2 and lefts[0] == lefts[1], lefts

# ------------------------------------------------------------------ F001, F010: exp_irf's start on a pump-probe scan


def pump_probe(sign=1.0, start=24.7, seed=7):
    """Kenji's old-setup scan: stage position in mm (6.6713 ps per mm), t0 at 25.000 mm, tau 8.5 ps (1.274 mm), the
    IRF 0.35 ps FWHM, 12 µV on 0.2 µV with 0.3 µV of noise, from `start` to 32.5 mm every 25 µm (from 24.7: 4 % of
    the scan before time zero)."""
    from math import erfc
    x = np.round(np.arange(start, 32.5 + 1e-9, 0.025), 4)
    s, tau = 0.35 / (2 * math.sqrt(2 * math.log(2))), 8.5
    t = (x - 25.0) * 6.6713
    y = np.array([6.0 * math.exp(s * s / (2 * tau * tau) - ti / tau) * erfc((s * s / tau - ti) / (s * math.sqrt(2)))
                  for ti in t])
    return x, sign * y + 0.2 + np.random.default_rng(seed).normal(0, 0.3, x.size)


@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_exp_irf_starts_from_the_transient_with_little_negative_delay(sign):
    """fit_run exp_irf on scan1.x against stage_position: 'FAILED: tau is not determined by the data (4 ±
    25615035536 Gm)', A = -5.95 µV (a step down), irf 1.65 mm. The start's baseline was the median of the scan's first
    tenth, which took in the peak and the decay's start; the largest excursion from it was the scan's far end."""
    x, y = pump_probe(sign)
    m = fitting.MODELS["exp_irf"]()
    r = fitting.fit(m, x, y, x_unit="mm", y_unit="µV")
    v = {p["name"]: (p["value"], p["error"]) for p in r["params"]}
    assert r["failed"] is None, fitting.fit_text(r)
    assert abs(v["tau"][0] - 8.5 / 6.6713) < 4 * v["tau"][1], v["tau"]
    assert abs(v["t0"][0] - 25.0) < 0.01 and v["A"][0] * sign > 11, (v["t0"], v["A"])
    # a scan with most of it before time zero starts as well
    x, y = pump_probe(sign, start=20.0)
    r = fitting.fit(m, x, y, x_unit="mm", y_unit="µV")
    assert r["failed"] is None and abs(r["params"][2]["value"] - 1.274) < 0.1, fitting.fit_text(r)

# ------------------------------------------------------------------ F027, F054: a forced exponential on a rise


def test_a_forced_exponential_on_a_rise_then_decay_is_no_result():
    """analyze_run model exponential on the pump-probe scan: 'scan1.x falls exponentially ... by 1/e over 3.47 ±
    0.63 mm (R² 0.591)' and 'the sweep covers only 2.3 τ; measure ≥ 5 τ'. The decay is 1.274 mm and the scan covers
    6 τ: the exponential, counted from the scan's start, can't follow the rise before it (Kenji)."""
    from labharness.analysis import analyze_curve
    x, y = pump_probe()
    a = analyze_curve(x, y * 1e-6, "stage_position", "scan1.x", "mm", "V", force="exponential")
    assert a["kind"] == "no fit" and a["limited"] == "model", a["summary"]
    assert "rises to 1" in a["summary"] and "at stage_position = 25.0" in a["summary"], a["summary"]
    assert "exp_irf" in a["summary"] and not any("covers only" in f for f in a["flags"]), (a["summary"], a["flags"])
    # from the peak on, the decay is the result
    k = int(np.argmax(y))
    a = analyze_curve(x[k:], y[k:] * 1e-6, "stage_position", "scan1.x", "mm", "V", force="exponential")
    assert a["kind"] == "relaxation" and "by 1/e over 1.2" in a["summary"], a["summary"]
    # a decay from its first point, however noisy, is never taken for a rise
    rng = np.random.default_rng(0)
    t = np.linspace(0, 5e-6, 101)
    for _ in range(50):
        a = analyze_curve(t, 1 + 3 * np.exp(-t / 1e-6) + rng.normal(0, 0.3, t.size), "pg.tau", "y", "s", "",
                          force="exponential")
        assert a.get("limited") != "model", a["summary"]

# ------------------------------------------------------------------ F032, F060, F128: a line's power below zero


def test_a_lorentzian_whose_power_fits_below_zero_fails_in_fit_run_as_in_analyze_run():
    """Priya: fit_run lorentzian on the -30 dBm trace kept 'y0 = (-5.81 ± 0.37)e-4' without a word, while analyze_run
    model lorentzian said of every row, even -20 dBm at 0.16 dB of noise, 'its power fits below zero'. (The virtual
    VNA's line is a Lorentzian in dB, which no Lorentzian in power follows into its wings.)"""
    from labharness.analysis import analyze_curve
    f = np.linspace(3.996e9, 4.004e9, 1601)
    db = -40 + 25 / (1 + (2 * (f - 4e9) / 2e6) ** 2) + np.random.default_rng(1).normal(0, 0.16, f.size)
    _, text = datatools.fit_run(None, "", "lorentzian", x_values=f.tolist(), y_values=db.tolist(), x_unit="Hz",
                                y_unit="dB")
    assert text.startswith("FAILED: its power fits below zero (") and "a line's power is never negative" in text, text
    a = analyze_curve(f, db, "frequency", "vna.S21", "Hz", "dB", force="lorentzian")
    assert a["kind"] == "no fit" and "its power fits below zero" in a["summary"], a["summary"]
    # a line in power whose wings come near zero is a line: its background is no failure
    line = 10 * np.log10(1e-6 + 0.03 / (1 + (2 * (f - 4e9) / 0.6e6) ** 2))
    line += np.random.default_rng(2).normal(0, 0.05, f.size)
    _, text = datatools.fit_run(None, "", "lorentzian", x_values=f.tolist(), y_values=line.tolist(), x_unit="Hz",
                                y_unit="dB")
    assert "FAILED" not in text and "below zero" not in text, text


@pytest.mark.parametrize("seed", [3, 4])
def test_a_dip_whose_power_fits_below_zero_within_its_error_is_kept_by_both(seed):
    """The review: an overcoupled notch's deep dip in power, |1 - 0.995/(1 + i d)|² with complex noise of 0.02, in dB.
    fit_run kept it, its power 'below zero (-0.0025 ± 0.0088 at x = 4 GHz), within twice its error'; analyze_run
    model lorentzian refused it, 'its power fits below zero' (8 seeds of 30), as it refused any power below zero."""
    from labharness.analysis import analyze_curve
    f = np.linspace(3.996e9, 4.004e9, 401)
    d = 2 * (f - 4e9) / 1e6
    rng = np.random.default_rng(seed)
    db = 10 * np.log10(np.abs(1 - 0.995 / (1 + 1j * d) + rng.normal(0, 0.02, f.size) +
                              1j * rng.normal(0, 0.02, f.size)) ** 2)
    _, text = datatools.fit_run(None, "", "lorentzian", x_values=f.tolist(), y_values=db.tolist(), x_unit="Hz",
                                y_unit="dB")
    assert not text.startswith("FAILED") and "within twice its error" in text, text
    a = analyze_curve(f, db, "frequency", "vna.S21", "Hz", "dB", force="lorentzian")
    assert a["kind"] == "dip", a["summary"]


def test_a_kept_fit_whose_power_goes_below_zero_is_failed_and_its_plot_says_why(rt):
    """Priya's kept lor_m30, drawn over the trace in dB, dropped to -50 dB at ±2.5 MHz from the centre: its fitted
    power crosses zero there. Such a fit now fails (kept only when asked, marked failed), and the plot says why it
    falls away."""
    out = rt.run("plan: vna\nsetup: {vna.rf: on, vna.power: -20, vna.f_start: 3.99e9, vna.f_stop: 4.01e9, "
                 "vna.points: 401}\nmeasure: [vna.S21]")
    run = re.search(r"run (\S+) done", out).group(1)
    _, text = datatools.fit_run(rt, run, "lorentzian", y="vna.S21", name="lor")
    assert "FAILED: its power fits below zero" in text and "not kept: the fit failed" in text, text
    _, text = datatools.fit_run(rt, run, "lorentzian", y="vna.S21", name="lor", keep=True)
    assert "kept in" in text
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "vna.S21", "fit": "lor"}])
    assert "lor fits a power at or below zero over part of its range: in dB it falls away there" in text, text
    assert "the kept fit lor failed (its power fits below zero" in text, text

# ------------------------------------------------------------------ F044, F078: a Rabi's π time with its phase


def rabi(start, delay=8e-9, seed=3):
    """A Rabi of 5 MHz whose pulses act 8 ns short of their length (a rise time): contrast 1 - 0.1·P(t - 8 ns), so
    the π pulse is 108 ns, not the half period's 100; 0.3 % of noise, from `start` to 1 µs every 10 ns."""
    t = np.arange(start, 1e-6 + 1e-12, 10e-9)
    p = 0.5 * (1 - np.cos(2 * math.pi * 5e6 * (t - delay)) * np.exp(-t / 1.5e-6))
    return t, 1 - 0.1 * p + np.random.default_rng(seed).normal(0, 0.003, t.size)


@pytest.mark.parametrize("start", [0.0, 20e-9, 60e-9])
def test_a_rabis_pi_time_is_where_its_fitted_cosine_turns(start):
    """Erik: fit_run damped_cosine gave f = 5.447 MHz, phi = -0.20 ± 0.11 rad and 'half period (π time for Rabi) =
    91.79 ns', where the fitted curve's first minimum lies at 97.6 ns; analyze_run's 'half period (π time)' and its
    'Use the half period as the π pulse' too. The π time is where the fitted cosine turns, its phase counted in, from
    the extreme it starts at with no pulse (wherever the sweep starts)."""
    from labharness.analysis import analyze_curve
    t, y = rabi(start)
    r = fitting.fit(fitting.MODELS["damped_cosine"](), t, y, x_unit="s")
    d = {q["name"]: (q["value"], q["error"]) for q in r["derived"]}
    assert d["half period"][0] == pytest.approx(100e-9, abs=3e-9), d
    pi, err = d["π time for Rabi (the fit's first turn)"]
    assert abs(pi - 108e-9) < max(3 * err, 2e-9) and err < 5e-9, (pi, err)
    assert abs(d["π/2 time for Rabi"][0] - 58e-9) < 5e-9, d["π/2 time for Rabi"]
    a = analyze_curve(t, y, "pg.tau", "counter.contrast", "s", "", protocol="rabi")
    got = {q["name"]: q for q in a["results"]}
    assert abs(got["π time (the fit's first turn)"]["num"] - 108e-9) < 4e-9, a["results"]
    assert "; π time 10" in a["summary"] and "half period (π time)" not in a["summary"], a["summary"]


def test_a_rabis_next_step_uses_the_pi_time():
    """analyze_run's next step said 'Use the half period as the π pulse (and half of it for π/2)'."""
    from labharness.analysis import analyze_run
    t, y = rabi(0.0)
    rows = [{"i": i, "pg.tau": a, "counter.contrast": b} for i, (a, b) in enumerate(zip(t, y))]
    a = analyze_run(rows, [{"key": "pg.tau", "unit": "s", "kind": "instrument"}],
                    [{"key": "counter.contrast", "unit": "", "kind": "scalar"}],
                    {"status": "done", "points": len(rows), "protocol": "rabi"})
    assert a["next"].startswith("Use the π time as the π pulse (and the π/2 time for π/2)"), a["next"]


def test_a_rabi_whose_pulses_act_late_turns_from_the_level_it_starts_at():
    """The review: a 20 MHz Rabi whose pulses act 15 ns late (flat at the bright level until then) fits a cosine at
    -0.6π at no pulse, whose nearest extreme is the dark one at -10 ns: both tools gave a π time of 14.2 ns, where the
    fitted curve is bright again. The points at the shortest pulse sit at the bright level, so the π pulse is the
    first dark one after it, at 40 ns."""
    from labharness.analysis import analyze_curve
    t = np.arange(0.0, 1e-6 + 1e-12, 2e-9)
    p = 0.5 * (1 - np.cos(2 * math.pi * 20e6 * np.clip(t - 15e-9, 0, None)) * np.exp(-t / 1.5e-6))
    y = 1 - 0.1 * p + np.random.default_rng(3).normal(0, 0.003, t.size)
    r = fitting.fit(fitting.MODELS["damped_cosine"](), t, y, x_unit="s")
    d = {q["name"]: q["value"] for q in r["derived"]}
    assert abs(d["π time for Rabi (the fit's first turn)"] - 40e-9) < 2e-9, d
    assert abs(d["π/2 time for Rabi"] - 27.5e-9) < 2e-9, d
    a = analyze_curve(t, y, "pg.tau", "counter.contrast", "s", "", protocol="rabi")
    got = {q["name"]: q["num"] for q in a["results"]}
    assert abs(got["π time (the fit's first turn)"] - 40e-9) < 2e-9, a["results"]
    # pulses that act 8 ns late (a fifth of a period) still turn from the extreme nearest no pulse, as before
    p = 0.5 * (1 - np.cos(2 * math.pi * 20e6 * np.clip(t - 8e-9, 0, None)) * np.exp(-t / 1.5e-6))
    y = 1 - 0.1 * p + np.random.default_rng(3).normal(0, 0.003, t.size)
    r = fitting.fit(fitting.MODELS["damped_cosine"](), t, y, x_unit="s")
    d = {q["name"]: q["value"] for q in r["derived"]}
    assert abs(d["π time for Rabi (the fit's first turn)"] - 33e-9) < 2e-9, d

# ------------------------------------------------------------------ F113: sigma from a few repeats


def test_a_weighted_fit_says_when_its_sigma_scatter_and_how_far_its_errors_would_grow():
    """Kenji weighted exp_irf on the mean of three scans by their standard error: tau 8.436 ± 0.033 ps, reduced chi²
    4.89, half the error from the scatter, with only 'the residuals are larger than the sigma given'. A standard
    deviation of three repeats scatters by half: the points whose sigma came out smallest weigh most."""
    x = pump_probe(seed=1)[0]
    scans = np.array([pump_probe(seed=s)[1] for s in (1, 2, 3)])
    mean, sem = scans.mean(axis=0), scans.std(axis=0, ddof=1) / math.sqrt(3)
    r = fitting.fit(fitting.MODELS["exp_irf"](), x, mean, sigma=sem, x_unit="mm", y_unit="µV")
    text = "\n".join(fitting.fit_text(r))
    assert r["chi2_red"] > 3, r["chi2_red"]
    # (0.3.64 round 7: the errors are scaled by √(reduced chi-squared), said, no longer only "would be")
    assert "so the errors above are scaled by √(reduced chi-squared) = %.2g" % math.sqrt(r["chi2_red"]) in text, text
    assert "the sigma given scatter from point to point" in text and "a few repeats" in text, text
    # one sigma for all, or sigma that change smoothly, say neither
    r = fitting.fit(fitting.MODELS["exp_irf"](), x, mean, sigma=0.3 / math.sqrt(3), x_unit="mm", y_unit="µV")
    assert not any("scatter from point to point" in w for w in r["warnings"]), r["warnings"]
    r = fitting.fit(fitting.MODELS["exp_irf"](), x, mean, sigma=0.17 + 0.01 * mean, x_unit="mm", y_unit="µV")
    assert not any("scatter from point to point" in w for w in r["warnings"]), r["warnings"]


def test_one_sigma_in_db_is_not_told_it_scatters_once_it_is_the_powers():
    """The review: a Lorentzian in power recorded in dB with 2 dB of noise, fitted with sigma 2 (one for all, in dB),
    was told its sigma 'scatter from point to point' (by 1.5) and to use 'one sigma for all': fit_run made it the
    power's at each point, P·ln10/10·2 dB, which follows each point's noisy power."""
    f = np.linspace(3.996e9, 4.004e9, 801)
    power = 1e-4 + 0.03 / (1 + (2 * (f - 4e9) / 0.6e6) ** 2)
    db = 10 * np.log10(power) + np.random.default_rng(5).normal(0, 2.0, f.size)
    _, text = datatools.fit_run(None, "", "lorentzian", x_values=f.tolist(), y_values=db.tolist(), x_unit="Hz",
                                y_unit="dB", sigma=2.0)
    assert "scatter from point to point" not in text, text

# ------------------------------------------------------------------ F073: one slope, one way


def test_a_reports_sentence_and_table_give_a_slope_alike():
    """Alex's I-V report: the headline and the table '1.00 ± 0.04 pA/V', the Result line 'slope 990 ± 40 fA/V (R²
    0.9594)'. The fit is 9.9501e-13 A/V. The sentence, written '(9.95 ± 0.38)e-13 A/V', was rounded again from its
    9.95, which in a float scaled to fA was 994.9999999999999: to the tens, 990."""
    from labharness.analysis import analyze_curve
    from labharness.reports import numbers
    v = np.linspace(0, 3, 31)
    i = 9.9501e-13 * v + np.random.default_rng(4).normal(0, 2e-13, v.size)
    s = analyze_curve(v, i, "smu.V", "smu.I", "V", "A")
    slope = next(r for r in s["results"] if r["name"] == "slope")
    table = numbers.result(slope)
    m = re.search(r"slope (\S+ ± \S+ \S+)", numbers.prose(s["summary"], s["results"]))
    assert m and m.group(1) == table, (s["summary"], numbers.prose(s["summary"], s["results"]), table)
    # as written in the persona's report, and without the results to go by
    exact = {"name": "slope", "num": 9.9501e-13, "err": 3.8e-14, "unit": "A/V"}
    said = "smu.I is linear in smu.V: slope (9.95 ± 0.38)e-13 A/V (R² 0.9594)"
    assert numbers.result(exact) == "1.00 ± 0.04 pA/V"
    assert numbers.prose(said, [exact]) == numbers.prose(said) == \
        "smu.I is linear in smu.V: slope 1.00 ± 0.04 pA/V (R² 0.9594)"
    # a slope the sentence rounded up past the table's: the result it was written from decides
    near = {"name": "slope", "num": 9.9451e-13, "err": 3.8e-14, "unit": "A/V"}
    assert numbers.prose("slope (9.95 ± 0.38)e-13 A/V", [near]) == "slope %s" % numbers.result(near)

# ------------------------------------------------------------------ F079: the noise says how it was measured


JORDAN_I = [1.58567832723e-16, 1.33371274537e-14, 3.78810582266e-15, 1.60169789075e-15, -5.59244804327e-15,
            -9.78845744297e-15, 1.25097534923e-14, 3.89004416167e-15, -1.0770869203e-14, -9.76485364611e-15,
            6.97664434468e-15, -1.15139873422e-14, 7.21887902631e-15, -8.42008596869e-15, 1.26305754463e-15,
            1.14956973151e-14, -1.76126845692e-14, -1.93658595354e-15, 1.79284225096e-16, 1.08174669882e-14,
            3.14735046313e-15]


def test_a_flat_runs_noise_says_it_is_measured_point_to_point():
    """Jordan's first I-V with the output off: the report's 'noise (rms) 11.4 fA', where the CSV's 21 currents have a
    standard deviation of 8.9 fA. The number is a robust estimate from second differences (insensitive to a drift),
    labelled as if it were the values' rms."""
    from labharness.analysis import analyze_curve
    from labharness.reports import numbers
    v = np.round(np.arange(21) * 0.1, 1)
    s = analyze_curve(v, JORDAN_I, "smu.V", "smu.I", "V", "A")
    names = [r["name"] for r in s["results"]]
    assert s["kind"] == "flat" and "noise (rms, point to point)" in names and "noise (rms)" not in names, names
    noise = next(r for r in s["results"] if r["name"] == "noise (rms, point to point)")
    assert noise["num"] == pytest.approx(11.4e-15, abs=0.1e-15), noise
    assert "rms, point to point)" in s["summary"], s["summary"]
    assert numbers.prose(s["summary"], s["results"]).endswith("(11.4 fA rms, point to point)"), s["summary"]
    assert "noise (rms, point to point)" in numbers.SECONDARY
    # slow fluctuations no shape tells (a temperature log): their standard deviation, said so
    import random
    rng, t, walk = random.Random(6), 1.6, []
    [rng.gauss(0, 1e-9) for _ in range(50)]   # test_analysis's log, draw for draw
    for _ in range(31):
        t = 1.6 + 0.7 * (t - 1.6) + rng.gauss(0, 0.002)
        walk.append(t)
    s = analyze_curve([10.0 * i for i in range(31)], walk, "time", "tc.T_sample", "s", "K")
    spread = next(r for r in s["results"] if r["name"].startswith("noise (rms, "))
    assert s["kind"] == "steady" and spread["name"] == "noise (rms, about the mean)", s["results"]
    assert spread["num"] == pytest.approx(float(np.std(walk, ddof=1))), spread

# ------------------------------------------------------------------ F062: a transmission resonator (left to decide)


def test_the_notch_models_note_on_a_transmission_peak_says_what_lorentzian_gives(rt):
    """Priya: the notch model failed on her transmission peak with the note 'fit lorentzian', which gives only the
    loaded Q, and she worked out the photon number by hand. The owner decided Kelvin gets a transmission resonator's
    model (0.3.62): the notch on a peak is FAILED and names it (test_r4_field has its fits)."""
    out = rt.run("plan: vna\nsetup: {vna.rf: on, vna.power: -20, vna.f_start: 3.995e9, vna.f_stop: 4.005e9, "
                 "vna.points: 401}\nmeasure: [vna.S21]")
    run = re.search(r"run (\S+) done", out).group(1)
    _, text = datatools.fit_run(rt, run, "resonator", y="vna.S21", keep=False)
    assert text.split("\n")[1].startswith("FAILED: the trace rises at its resonance, a transmission peak"), text
    assert "fit transmission_resonator (Ql; Qi and Qc with fix line_dB)" in text, text
    assert "no model of a transmission resonator" not in text, text
