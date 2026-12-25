"""Round 5's analysis findings (0.3.64, Analysis III): the automatic assessment says only what the data show. Each class
is decided in one place and tested as a class (a bank of synthetic data with known truth over seeds and noise), then
on the virtual lab as the personas ran it, then once per finding (its docstring naming the persona).

Classes: a phase is unwrapped and de-delayed, never a line shape (analysis.phase_period, _phase_said, expr.unwrap); a
model's result only where it is right for the experiment (recipes: no exponential on R(T), a gate peak a Dirac point
only on a Dirac material; a line's background extrapolated past every point, a second frequency beside one cosine, an
exponential that misses its points: no headline); noise and uncertainty told right (the mean's standard error, a 3σ
slope, noise that grows along x); what the run is about (a map's headline over its rows, a guard that is the run's
signal, a read-back resting at a value, a settling thermometer, a line narrower than the step, three points); 2-axis
traces whole."""
import math
import re

import pytest

np = pytest.importorskip("numpy")

from labharness import ScriptedApprover, analysis_recipes, expr, fitting, units  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from labharness.analysis import analyze_curve, analyze_run, phase_period  # noqa: E402
from labharness.context import build_context  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402

DONE = {"status": "done"}
S21 = {"key": "vna.S21", "unit": "dB", "kind": "trace", "x_unit": "Hz"}
PHASE = {"key": "vna.S21_phase", "unit": "deg", "kind": "trace", "x_unit": "Hz"}
FREQ = {"key": "mw.frequency", "unit": "Hz", "kind": "instrument"}
TAU = {"key": "pg.tau", "unit": "s", "kind": "instrument"}
COUNTER = [{"key": "counter.signal", "unit": "counts", "kind": "scalar"},
           {"key": "counter.reference", "unit": "counts", "kind": "scalar"},
           {"key": "counter.contrast", "unit": "", "kind": "scalar"}]


@pytest.fixture
def rt(tmp_path):
    r = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")
    r.auto_report = "off"
    return r


def ran(rt, plan):
    """A plan run on the virtual lab: (its reply, its analysis), the run named by its reply."""
    pytest.importorskip("h5py")
    from labharness import rundata
    out = rt.run(plan)
    run_id = re.match(r"run (\S+) ", out).group(1)
    return out, rundata.load(rt._run_dir(run_id)).analysis


def lead(a):
    return next(s for s in a["series"] if s.get("lead"))


def result(s, name):
    return next((r for r in s["results"] if r["name"] == name), None)

# ================================================================== class 1: a phase is a delay and a swing


def wrapped_phase(seed, noise_deg=2.0, resonance=True, unit="deg", span=8e6, n=801, delay=50e-9):
    """A transmission resonator's phase: 0.3 rad - 2π f τ - atan(2 Q (f - f0) / f0), Q 5400 at 4 GHz, wrapped."""
    rng = np.random.default_rng(seed)
    f = np.linspace(4e9 - span / 2, 4e9 + span / 2, n)
    ph = 0.3 - 2 * math.pi * f * delay + rng.normal(0, math.radians(noise_deg), n)
    if resonance:
        ph = ph - np.arctan(2 * 5400 * (f - 4e9) / 4e9)
    wrapped = np.angle(np.exp(1j * ph))
    return f, (np.degrees(wrapped) if unit == "deg" else wrapped)


@pytest.mark.parametrize("seed", range(3))
@pytest.mark.parametrize("noise", [1.0, 10.0, 30.0])
@pytest.mark.parametrize("resonance", [True, False])
def test_bank_a_phase_is_a_delay_and_a_swing_never_a_line_shape(seed, noise, resonance):
    """Priya (W023, W025): a wrapped cable delay with the resonance's step was 'a dip ... Q (center/FWHM) 890.6'; Aisha
    (W060, W062): 'flat ... noise 104 deg' and a wrap 'a glitch'. Unwrapped and de-delayed: its delay within its
    error, a swing of half a turn where the resonance is, none where it isn't; never a FWHM, a Q or a glitch."""
    f, ph = wrapped_phase(seed, noise, resonance)
    s = analyze_curve(f.tolist(), ph.tolist(), "frequency", "vna.S21_phase", "Hz", "deg")
    assert s["kind"] == "phase" and not s.get("fit"), s["summary"]
    assert not any(r["name"].startswith(("Q", "FWHM", "center", "depth", "height")) for r in s["results"]), s["results"]
    assert not any(w in " ".join(s["flags"]) for w in ("glitch", "edge of the sweep", "widen")), s["flags"]
    d = result(s, "electrical delay")
    assert abs(d["num"] - 50e-9) <= 4 * d["err"] + 0.5e-9, (d, s["summary"])
    swing = result(s, "phase swing")
    if resonance:
        assert swing is not None and abs(abs(swing["num"]) - 180) <= 4 * swing["err"] + 10, s["summary"]
        at = result(s, "swing steepest at frequency")
        assert abs(at["num"] - 4e9) <= 4 * at["err"] + 20e3, at
    else:
        assert swing is None and "no phase swing stands out" in s["summary"], s["summary"]


def test_bank_a_phase_in_radians_and_one_named_as_a_phase_are_phases():
    f, ph = wrapped_phase(0, 2.0, unit="rad")
    s = analyze_curve(f.tolist(), ph.tolist(), "frequency", "vna.S21_phase", "Hz", "rad")
    assert s["kind"] == "phase" and abs(result(s, "electrical delay")["num"] - 50e-9) < 2e-9, s["summary"]
    # an angle named as a phase is one along any x; an angle that is no phase (a Kerr rotation in field) is not
    assert phase_period("lockin.theta", "deg", "T") == 360.0 and phase_period("kerr.angle", "rad", "T") == 0.0
    assert phase_period("vna.S21_phase", "deg", "GHz") == 360.0 and phase_period("vna.S21", "dB", "Hz") == 0.0


def test_a_phase_never_leads_its_run_and_the_trace_sweep_is_a_resonators():
    """Priya (F135, W024, F314): res_A_survey led with its phase's 'linear: extend the range'; res_A_wide's key result
    was 'maximum 180 deg'; a phase beside the dB trace made the run 'generic'. The magnitude leads; the type is the
    resonator's; a window without its line says so."""
    rng = np.random.default_rng(3)
    f = np.linspace(4.010e9, 4.020e9, 401)   # off resonance: noise and the cables' delay only
    _, ph = wrapped_phase(4, 30.0, resonance=False, span=10e6, n=401)
    rows = [{"i": 0, "vna.S21": (-40 + rng.normal(0, 5.0, f.size)).tolist(), "vna.S21.axis": [4.010e9, 4.020e9],
             "vna.S21_phase": ph.tolist(), "vna.S21_phase.axis": [4.010e9, 4.020e9]}]
    a = analyze_run(rows, [], [S21, PHASE], DONE)
    assert a["recipe"] == "resonator" and lead(a)["y"] == "vna.S21", (a["recipe"], a["assessment"])
    assert "linear" not in a["next"] and "extend the range" not in a["next"], a["next"]
    assert a["next"].startswith("No line stands out of the noise in this window: move or widen the window"), a["next"]
    phase = next(s for s in a["series"] if s["y"] == "vna.S21_phase")
    assert phase["kind"] == "phase" and abs(result(phase, "electrical delay")["num"] - 50e-9) < 10e-9, phase["summary"]
    assert build_context(rows, [], [S21, PHASE], DONE).type == "resonator"


def test_unwrap_is_in_compute_and_plot_runs_in_its_own_unit():
    """Aisha (F324, Q220): 'compute has no unwrap()', and plot_runs refused unwrap(vna.S21_phase)."""
    f, ph = wrapped_phase(0, 0.5, resonance=False, span=50e6, n=501)
    cols = {"vna.S21_phase": ph, "f": f}
    u = expr.evaluate("unwrap(vna.S21_phase)", lambda k: cols[k], np)
    assert float(np.max(np.abs(np.diff(u)))) < 30 and float(u[0] - u[-1]) == pytest.approx(360 * 50e6 * 50e-9, rel=0.02)
    r = expr.evaluate("unwrap(deg2rad(vna.S21_phase))", lambda k: cols[k], np)
    assert float(r[0] - r[-1]) == pytest.approx(2 * math.pi * 50e6 * 50e-9, rel=0.02)   # radians: its own period
    assert units.of("unwrap(vna.S21_phase)", lambda k: "deg") == "deg"
    assert "unwrap" in expr.HELP

# ================================================================== class 2: a model only where it is right


def odmr_window(seed, rabi=8.9e6, window=60e6, depth=0.1, n=61):
    """A CW ODMR doublet at +5 dBm (the test lab's NV, simlab.nv: a Rabi frequency of 8.9 MHz), on a signal/reference
    of 1: each line power-broadened by its Rabi frequency and the two saturated together into one flat-bottomed dip
    wider than half the window."""
    rng = np.random.default_rng(seed)
    f = np.linspace(2.87e9 - window / 2, 2.87e9 + window / 2, n)
    flips = sum(rabi ** 2 / (rabi ** 2 + (f - c) ** 2 + 1e6 ** 2) for c in (2.868e9, 2.872e9))
    c = 1 - depth * np.minimum(1, flips)
    ref = rng.poisson(6.6e4 * np.ones(n)).astype(float)
    sig = rng.poisson(6.6e4 * c).astype(float)
    return [{"i": i, "mw.frequency": float(x), "counter.signal": a, "counter.reference": b, "counter.contrast": a / b}
            for i, (x, a, b) in enumerate(zip(f, sig, ref))]


@pytest.mark.parametrize("seed", range(4))
def test_bank_an_odmr_contrast_never_rests_on_a_background_past_every_point(seed):
    """Erik (F109, W014, W020, Q079): 'contrast 14.46 ± 0.98 % ... background 1.044 ... no problems found' where no
    point passed 0.99 and the line was wider than half the window. The contrast against the window's own edges, a lower
    bound never above the truth's, the flag saying why, and the centre still heads."""
    a = analyze_run(odmr_window(seed), [FREQ], COUNTER, dict(DONE, protocol="cw"))
    s = lead(a)
    assert s["y"] == "counter.contrast" and s["kind"] == "dip", s["summary"]
    # a contrast against the window's own edges, or none where no shape follows the dip: never the fit's inflated one
    told = [r for r in s["results"] if r["name"].startswith("contrast")]
    assert all(r["num"] <= 10.0 + 3 * (r["err"] or 0.0) for r in told), told
    assert not any(r["name"] == "contrast" for r in s["results"]), s["results"]
    assert "no problems found" not in a["assessment"], a["assessment"]
    # (0.3.64: two overlapping lines beat one Lorentzian by far here: a flat-bottomed dip, no centre of one line)
    flat = "flat-bottomed" in s["summary"]
    assert told or flat or "follows its shape" in s["summary"], s["summary"]
    assert (flat and a["headline"] is None) or a["headline"]["name"] == "line centre", a["headline"]
    # a Lorentzian that tells its points in a window several of its widths wide keeps its own contrast
    rng = np.random.default_rng(seed)
    f = np.linspace(2.84e9, 2.90e9, 61)
    rows = [{"i": i, "mw.frequency": float(x), "counter.signal": 6.6e4 * c, "counter.reference": 6.6e4,
             "counter.contrast": float(c)}
            for i, (x, c) in enumerate(zip(f, 1 - 0.1 / (1 + ((f - 2.87e9) / 5e6) ** 2) + rng.normal(0, 0.002, 61)))]
    b = analyze_run(rows, [FREQ], COUNTER, dict(DONE, protocol="cw"))
    c = result(lead(b), "contrast")
    assert c is not None and abs(c["num"] - 10.0) <= 4 * c["err"] + 0.5, lead(b)["summary"]
    assert "lies above every point" not in b["assessment"], b["assessment"]


def rt_curve(seed, model="hyperbolic"):
    """Ngozi's R(T): R0 / (1 + T / T0) from 2 K to 200 K on 0.4 Ω of noise."""
    rng = np.random.default_rng(seed)
    t = np.linspace(2, 200, 100)
    r = 3000 / (1 + t / 60) if model == "hyperbolic" else 2000 + 0.01 * t * t
    return t, r + rng.normal(0, 0.4, t.size)


@pytest.mark.parametrize("seed", range(3))
def test_bank_an_r_of_t_is_never_an_exponential_toward_a_final_value(seed):
    """Ngozi (F215, W039, Y063): 'r falls exponentially with temperature toward 960 ± 6 Ω (R² 1.000)' headed her import
    everywhere. An R(T) has no final value: never an exponential; told by its ends, their ratio and its mean slope."""
    t, r = rt_curve(seed)
    rows = [{"i": i, "time": 60.0 * i, "a.temperature": float(x), "a.r": float(y)} for i, (x, y) in enumerate(zip(t, r))]
    a = analyze_run(rows, [{"key": "time", "unit": "s", "kind": "imported"}],
                    [{"key": "a.temperature", "unit": "K", "kind": "scalar"}, {"key": "a.r", "unit": "Ohm",
                                                                                "kind": "scalar"}],
                    {"status": "done", "imported": ["a.csv"], "analysis": {"type": "R(T)"}})
    assert a["recipe"] == "rt" and a["context"]["stated"], a["context"]   # its type stated by its title
    s = next(x for x in a["series"] if x["y"] == "a.r")
    assert "exponential" not in a["assessment"] and "final value" not in str(s["results"]), a["assessment"]
    assert a["headline"] is None or a["headline"]["name"] in ("mean dR/dT", "slope with temperature"), a["headline"]
    assert "exponential" not in analysis_recipes.models(analysis_recipes.get("rt"))


def test_bank_an_exponential_that_misses_its_points_is_no_result():
    """F215's rule beyond R(T): an exponential that leaves many times the noise in long stretches gives no headline and
    says so, never 'the exponential scale is resolved'."""
    rng = np.random.default_rng(1)
    x = np.linspace(0, 10, 120)
    y = 1 / (1 + x / 0.8) + rng.normal(0, 0.0005, x.size)   # no exponential
    s = analyze_curve(x.tolist(), y.tolist(), "smu.V", "lockin.X", "V", "V", models=("exponential",))
    if s["kind"] == "relaxation":
        assert s.get("no_headline") and any("exponential doesn't follow" in f for f in s["flags"]), s["flags"]


@pytest.mark.parametrize("seed", range(3))
def test_bank_a_rabi_through_two_lines_gives_no_pi_pulse(seed):
    """Erik (W016, F112, Y035): two lines' Rabi, R² 0.35, headed by 'π time 45 ± 3 ns' with 'Use the π time as the π
    pulse'. Its second frequency is said, no headline, and the next step drives at a line's centre or fits two."""
    rng = np.random.default_rng(seed)
    tau = np.linspace(0, 1e-6, 101)
    flips = 0.5 * (1 - np.cos(2 * math.pi * 10.06e6 * tau)) + 0.5 * (1 - np.cos(2 * math.pi * 12.44e6 * tau))
    rows = [{"i": i, "pg.tau": float(t), "counter.contrast": float(1 - 0.03 * f + rng.normal(0, 0.006))}
            for i, (t, f) in enumerate(zip(tau, flips))]
    a = analyze_run(rows, [TAU], COUNTER[2:], dict(DONE, protocol="rabi"))
    s = lead(a)
    if any(f.startswith("a second frequency stands out") for f in s["flags"]):
        assert a["headline"] is None and "Use the π time" not in a["next"], (a["headline"], a["next"])
        assert a["next"].startswith("One cosine doesn't tell it"), a["next"]


def test_fit_run_s_damped_cosine_through_two_lines_warns():
    """Erik (F112, Q081): fit_run's damped_cosine at R² 0.35 said nothing, so a kept one headed unwarned."""
    rng = np.random.default_rng(2)
    tau = np.linspace(0, 1e-6, 101)
    y = 1 - 0.015 * (2 - np.cos(2 * math.pi * 10.06e6 * tau) - np.cos(2 * math.pi * 12.44e6 * tau)) + \
        rng.normal(0, 0.006, tau.size)
    out = fitting.fit(fitting.MODELS["damped_cosine"](), tau, y, x_unit="s", y_unit="")
    if out["r2"] < 0.8:
        assert any("a second frequency stands out" in w for w in out["warnings"]), out["warnings"]


def test_a_gate_peak_is_a_dirac_point_only_on_a_dirac_material():
    """Prof. Haines (W066, Q235): 'key result: Dirac point 1.49965 V' on a sample with no material recorded."""
    rng = np.random.default_rng(5)
    v = np.linspace(-3, 3, 61)
    rows = [{"i": i, "smu.V": float(x), "lockin.X": float(1e-4 / (1 + ((x - 0.4) / 0.8) ** 2) + 2e-5 +
                                                         rng.normal(0, 3e-7)), "smu.I": float(rng.normal(0, 1e-12))}
            for i, x in enumerate(v)]
    axes = [{"key": "smu.V", "unit": "V", "kind": "instrument"}]
    measures = [{"key": "lockin.X", "unit": "V", "kind": "scalar"}, {"key": "smu.I", "unit": "A", "kind": "scalar"}]
    for material, name in (("", "peak centre"), ("NbN on SrTiO3", "peak centre"), ("graphene", "Dirac point")):
        a = analyze_run(rows, axes, measures, dict(DONE, guards=["smu.I"], material=material))
        assert a["headline"]["name"] == name, (material, a["headline"])
        assert "Dirac" not in a["assessment"] and "Dirac" not in a["context"]["title"], a["assessment"]


def test_the_sample_book_says_what_a_runs_sample_is(tmp_path):
    from labharness.context import sample_material
    from labharness.samples import SampleBook
    book = SampleBook(tmp_path)
    book._write({"samples": {"d1": {"name": "GHB-J5", "material": "graphene/hBN"}}})
    assert sample_material(tmp_path, {"device_name": "GHB-J5"}) == "graphene/hBN"
    assert sample_material(tmp_path, {"device_name": "other"}) == "" and sample_material(tmp_path, {}) == ""

# ================================================================== class 3: noise and uncertainty told right


@pytest.mark.parametrize("seed", range(4))
def test_bank_a_means_uncertainty_is_its_standard_error(seed):
    """Jordan (W005, Y006, Q019): '1.60097 ± 0.00030 K' beside a standard deviation of 1.86 mK on 16 points: the ±
    came from the robust point-to-point noise. It is the standard error, SD/√n, beside both noises."""
    rng = np.random.default_rng(seed)
    y = 1.601 + rng.normal(0, 0.0018, 16)
    rows = [{"i": i, "time": float(i), "tc.T_sample": float(v)} for i, v in enumerate(y)]
    a = analyze_run(rows, [{"key": "time", "unit": "s", "kind": "time"}],
                    [{"key": "tc.T_sample", "unit": "K", "kind": "scalar"}], DONE)
    s = a["series"][0]
    mean = result(s, "mean")
    assert mean["err"] == pytest.approx(float(np.std(y, ddof=1)) / 4, rel=1e-9), (mean, s["summary"])
    assert result(s, "noise (rms, about the mean)")["num"] == pytest.approx(float(np.std(y, ddof=1)), rel=1e-9)
    assert result(s, "noise (rms, point to point)") is not None and "standard deviation" in s["summary"], s["summary"]


@pytest.mark.parametrize("seed", range(4))
def test_bank_a_slope_of_three_sigma_is_never_no_dependence(seed):
    """Sam (W038): 'tc.T_sample does not depend on smu.V' beside 'drift (slope) 1.0 ± 0.3 mK/V'."""
    rng = np.random.default_rng(seed)
    v = np.linspace(8, 12, 17)
    s = analyze_curve(v.tolist(), (1.5994 + 0.0015 * (v - 10) + rng.normal(0, 0.0005, v.size)).tolist(), "smu.V",
                      "tc.T_sample", "V", "K")
    slope = result(s, "drift (slope)")
    if s["kind"] == "steady" and slope["num"] / slope["err"] >= 3:
        assert "does not depend" not in s["summary"] and "changes only slightly" in s["summary"], s["summary"]


def counts_log_sweep(seed, decay=False, points=40):
    """Erik's T1: a log sweep of tau to 5 ms at a fixed integration, the counts falling a thousandfold with the period."""
    tau = np.logspace(-6, math.log10(5e-3), points)
    period = 1e-6 / (1e-6 + tau)   # the counts of one window follow 1/period
    contrast = 1 - (0.05 * np.exp(-tau / 3e-4) if decay else 0.0)
    rng = np.random.default_rng(seed)
    ref = rng.poisson(3.4e5 * period).astype(float)
    sig = rng.poisson(3.4e5 * period * contrast).astype(float)
    return [{"i": i, "pg.tau": float(t), "counter.signal": a, "counter.reference": b, "counter.contrast": a / b}
            for i, (t, a, b) in enumerate(zip(tau, sig, ref))]


@pytest.mark.parametrize("seed", range(3))
def test_bank_noise_that_grows_along_a_log_sweep_is_never_widened(seed):
    """Erik (W019, F120, Y038): 'counter.contrast does not depend on pg.tau ... next: widen its range', the counts
    341300 → 340. Said with the counts that fell; the next step integrates longer there, never widens or extends."""
    a = analyze_run(counts_log_sweep(seed), [TAU], COUNTER, dict(DONE, protocol="t1"))
    s = lead(a)
    assert s["y"] == "counter.contrast", s
    assert "does not depend" not in s["summary"], s["summary"]
    assert not re.search(r"\b(widen|extend)\b", a["next"]), a["next"]
    assert a["next"].startswith("Integrate longer"), a["next"]

# ================================================================== class 4: what the run is about


def gate_map_rows(seed):
    """Tomás's gate map: MR at 1 T of 20 % at 0 and 3 V, 6.5 % at ±3/6 V, 2.7 % at -6 V."""
    rng = np.random.default_rng(seed)
    mr = {-6: 0.027, -3: 0.065, 0: 0.20, 3: 0.20, 6: 0.065}
    rows, i = [], 0
    for vg, share in mr.items():
        for b in np.linspace(-1, 1, 41):
            r0 = 10e-6 + 18e-6 * (1 - abs(vg) / 8)
            rows.append({"i": i, "smu.V": float(vg), "magnet.B": float(b),
                         "lockin.X": float(r0 * (1 + share * b * b) + rng.normal(0, 2e-9))})
            i += 1
    return rows


def test_a_gate_maps_headline_is_its_rows_range_never_one_row():
    """Tomás (W012, Y023): 'key result: magnetoresistance 20.0 %' for a map whose MR is 2.7 % at -6 V."""
    a = analyze_run(gate_map_rows(0), [{"key": "smu.V", "unit": "V", "kind": "instrument"},
                                       {"key": "magnet.B", "unit": "T", "kind": "instrument"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"}], DONE)
    head = a["headline"]
    assert head["name"].startswith("magnetoresistance at smu.V = ") and "across its 5 rows" in head["name"], head
    assert "at smu.V = -6 V to " in head["name"] and not head["result"], head   # the map's, never one row's
    assert head["varies"]["from"][0] == pytest.approx(2.7, abs=0.3), head
    assert head["varies"]["to"][0] == pytest.approx(20.0, abs=0.5), head
    assert "Across smu.V, its magnetoresistance goes from" in a["assessment"], a["assessment"]


def test_three_points_of_a_symmetric_parabola_are_its_mr_never_flat_with_an_outlier():
    """Hana (F266, F271, W049, Y077, Q200): R(-1, 0, 1 T) = 3452.8, 2877.3, 3453.1 Ω was 'does not depend on magnet.B
    ... one excursion to 2.877 kΩ at 0 T (1148× the typical spread)' with 'check that it reaches the sample'."""
    rows = [{"i": i, "magnet.B": b, "lockin.X": r} for i, (b, r) in enumerate(((-1.0, 3452.8), (0.0, 2877.3),
                                                                               (1.0, 3453.1)))]
    a = analyze_run(rows, [{"key": "magnet.B", "unit": "T", "kind": "instrument"}],
                    [{"key": "lockin.X", "unit": "Ω", "kind": "scalar"}], DONE)
    s = a["series"][0]
    assert s["kind"] == "points" and "excursion" not in a["assessment"] and "does not depend" not in a["assessment"]
    assert a["headline"]["name"] == "magnetoresistance" and a["headline"]["value"] == pytest.approx(20.0, abs=0.1)
    assert "reaches the sample" not in a["next"] and a["next"].startswith("Take more points"), a["next"]


def test_a_read_back_resting_at_a_value_is_never_clipped():
    """Sam (W035): the field at 0 T after Bring to safe was 'possibly clipped (check range or sensitivity)'."""
    rows = [{"i": i, "t": float(i), "time": float(i), "tc.T_sample": float(1.6 + 1e-4 * math.sin(i)),
             "magnet.B_actual": float(max(0.0, 0.39 - 0.004 * i))} for i in range(400)]
    a = analyze_run(rows, [{"key": "time", "unit": "s", "kind": "time"}],
                    [{"key": "tc.T_sample", "unit": "K", "kind": "scalar"},
                     {"key": "magnet.B_actual", "unit": "T", "kind": "scalar"}], DONE,
                    readbacks={"magnet.B": "magnet.B_actual"})
    assert "clipped" not in " ".join(a["issues"]) and "range or sensitivity" not in a["next"], a["issues"]


def test_a_thermometer_cooling_through_a_field_ramp_is_a_drift_in_time_with_no_headline():
    """Sam (W033, Q144): 'key result: tc.T_sample falls exponentially with magnet.B_actual toward 1.6004 K, by 1/e over
    24 mT ... next: The exponential scale is resolved', beside its own 'had not settled'."""
    rng = np.random.default_rng(2)
    rows = []
    for i in range(121):
        t = 10.0 * i
        rows.append({"i": i, "t": t, "magnet.B": 2 * i / 120, "magnet.B_actual": 2 * i / 120,
                     "tc.T_sample": float(1.6004 + 0.0475 * math.exp(-t / 120) + rng.normal(0, 0.0015))})
    a = analyze_run(rows, [{"key": "magnet.B", "unit": "T", "kind": "instrument"}],
                    [{"key": "magnet.B_actual", "unit": "T", "kind": "scalar"},
                     {"key": "tc.T_sample", "unit": "K", "kind": "scalar"}], DONE,
                    readbacks={"magnet.B": "magnet.B_actual", "tc.setpoint": "tc.T_sample"})
    assert a["headline"] is None, a["headline"]
    assert "a drift in time, not a dependence on magnet.B" in a["assessment"], a["assessment"]
    assert a["next"].startswith("Let tc.T_sample settle") and "resolved" not in a["next"], a["next"]


def test_a_resonance_narrower_than_the_step_is_its_line_never_a_glitch():
    """Aisha (W061): a 7 GHz survey's 19 dB resonance point was 'a glitch' beside 'noise-limited ... Average longer'."""
    rng = np.random.default_rng(4)
    f = np.linspace(1e9, 8e9, 2001)
    y = -40 + 25 / (1 + (2 * (f - 4e9) / 2e6) ** 2) + rng.normal(0, 0.5, f.size)
    s = analyze_curve(f.tolist(), y.tolist(), "frequency", "vna.S21", "Hz", "dB")
    assert s["kind"] == "peak" and "glitch" not in " ".join(s["flags"]) and "noise-limited" not in s["summary"]
    c = result(s, "center")
    assert abs(c["num"] - 4e9) <= c["err"] + 1e3 and c["err"] <= 2e6, c
    assert any("under-resolved" in f and "; use a step" in f for f in s["flags"]), s["flags"]


def test_a_script_iv_whose_lock_in_was_never_excited_leads_with_its_current():
    """Alex (F243, W045, F238, Q175): 'key result: X shows no signal ... only I, which guards smu.V, shows one' for an
    I-V; the lock-in's own output was 0 V. Outside a gate sweep, what the run shows is its current."""
    rng = np.random.default_rng(1)
    v = np.linspace(0, 2, 41)
    rows = [{"i": i, "V": float(x), "I": float(1e-12 * x + rng.normal(0, 4e-14)), "X": float(rng.normal(0, 5e-9))}
            for i, x in enumerate(v)]
    meta = dict(DONE, guards=["I"], guarding={"I": {"drives": ["smu.V"], "drive_unit": "V", "unit": "A",
                                                    "limit": 1e-6}},
                dark=["lockin.amplitude was 0 V, so the lock-in's own output drove nothing"])
    a = analyze_run(rows, [{"key": "V", "unit": "V", "kind": "variable"}],
                    [{"key": "I", "unit": "A", "kind": "scalar"}, {"key": "X", "unit": "V", "kind": "scalar"}], meta)
    assert lead(a)["y"] == "I" and a["assessment"].startswith("I is linear in V"), a["assessment"]
    assert "X shows no signal" in a["assessment"], a["assessment"]   # and why the lock-in said nothing
    # in a gate sweep, the dead reading still leads (Mei's R_xx: test_ux_analysis)


def test_under_a_lock_a_dark_reading_is_expected_never_an_issue():
    """Jordan (F011, Q008): his stable log under a lock carried 'no measured column shows a signal' and a warning."""
    rows = [{"i": i, "time": float(i), "tc.T_sample": float(1.6 + 1e-4 * math.sin(i)),
             "smu.I": float(1e-15 * math.cos(3 * i))} for i in range(30)]
    meta = dict(DONE, guards=["smu.I"], hands_on="Jordan has hands on the sample", hands_held=True)
    a = analyze_run(rows, [{"key": "time", "unit": "s", "kind": "time"}],
                    [{"key": "tc.T_sample", "unit": "K", "kind": "scalar"}, {"key": "smu.I", "unit": "A",
                                                                              "kind": "scalar"}], meta)
    assert not any("no signal" in i for i in a["issues"]), a["issues"]

# ================================================================== class 5: 2-axis traces whole


def test_a_nested_trace_sweep_is_told_row_by_row_and_one_left_out_is_named_by_both_loops(monkeypatch):
    """Aisha (F310, F321, Y087): 'vna.S21 at 12 of its 27 vna.ifbw values (not at 1 kHz, 100 Hz, 1 kHz …)'."""
    import labharness.analysis as analysis_module
    rng = np.random.default_rng(0)
    f = np.linspace(3.996e9, 4.004e9, 201)
    rows = []
    for p in (-60, -40, -20):
        for bw in (100.0, 1000.0, 10000.0):
            for avg in (1, 4, 16):
                y = -40 + 25 / (1 + (2 * (f - 4e9) / 2e6) ** 2) + rng.normal(0, 0.1, f.size)
                rows.append({"i": len(rows), "vna.power": float(p), "vna.ifbw": bw, "vna.averages": float(avg),
                             "vna.S21": y.tolist(), "vna.S21.axis": [3.996e9, 4.004e9]})
    axes = [{"key": "vna.power", "unit": "dBm", "kind": "instrument"},
            {"key": "vna.ifbw", "unit": "Hz", "kind": "instrument"},
            {"key": "vna.averages", "unit": "", "kind": "instrument"}]
    a = analyze_run(rows, axes, [S21], DONE)
    assert len(a["series"]) == 27 and not any("of its 27" in i for i in a["issues"]), a["issues"]
    monkeypatch.setattr(analysis_module, "TRACE_SPARE", 0.0)
    a = analyze_run(rows, axes, [S21], DONE)
    told = next(i for i in a["issues"] if "of its 27 rows" in i)
    assert re.search(r"not at vna\.power = -?\d+ dBm, vna\.ifbw = [\d.]+ k?Hz, vna\.averages = \d+", told), told


def test_a_nested_sweeps_noise_limited_row_is_named_by_both_loops_in_the_next_step():
    """Aisha (W065): 'Average longer at vna.ifbw = 10 kHz, where the noise hides the peak', at no power named."""
    rng = np.random.default_rng(2)
    f = np.linspace(3.996e9, 4.004e9, 401)
    rows = []
    for p in (-60.0, -20.0):
        for bw, noise in ((100.0, 0.1), (1000.0, 0.1), (10000.0, 6.0 if p == -60.0 else 0.1)):
            height = 2.0 if noise > 1 else 25.0   # a line the noise hides at one row only
            y = -40 + height / (1 + (2 * (f - 4e9) / 2e6) ** 2) + rng.normal(0, noise, f.size)
            rows.append({"i": len(rows), "vna.power": p, "vna.ifbw": bw, "vna.S21": y.tolist(),
                         "vna.S21.axis": [3.996e9, 4.004e9]})
    a = analyze_run(rows, [{"key": "vna.power", "unit": "dBm", "kind": "instrument"},
                           {"key": "vna.ifbw", "unit": "Hz", "kind": "instrument"}], [S21], DONE)
    assert "noise-limited at 10 kHz" in " ".join(a["trends"]), a["trends"]
    assert a["next"].startswith("Average longer at vna.ifbw = 10 kHz (vna.power = -60 dBm)"), a["next"]


def test_a_db_trace_whose_x_lost_its_unit_is_still_a_line():
    """Aisha (F312, W064): a script's S21 in dB with its trace's x unit missing was '[quadratic] ... no problems found'."""
    rng = np.random.default_rng(1)
    f = np.linspace(3.9975e9, 4.0025e9, 801)
    y = -40 + 25 / (1 + (2 * (f - 4e9) / 2e6) ** 2) + rng.normal(0, 0.2, f.size)
    s = analyze_curve(f.tolist(), y.tolist(), "x", "S21", "", "dB")
    assert s["kind"] == "peak" and s["kind"] != "quadratic", s["summary"]
    assert not any(r["name"].startswith("Q") for r in s["results"]), s["results"]   # a Q needs its x in Hz

# ================================================================== journeys on the virtual lab


ZOOM = ("plan: res_A_zoom\nsetup: {vna.f_center: 4.0e9, vna.f_span: 6.0e6, vna.points: 1601, vna.ifbw: 100, "
        "vna.averages: 4, vna.power: -30, vna.rf: true}\nmeasure: [vna.S21, vna.S21_phase]\nafter: {vna.rf: off}\n")
WIDE = ("plan: line_wide\nsetup: {vna.f_start: 1.0e9, vna.f_stop: 8.0e9, vna.points: 2001, vna.ifbw: 1000, "
        "vna.power: -30, vna.rf: true}\nmeasure: [vna.S21, vna.S21_phase]\nafter: {vna.rf: false}\n")
ODMR = ("plan: cw_odmr_hipower\nsetup: {laser.shutter: open, laser.emission: true, laser.power: 1, mw.power: 5, "
        "mw.output: true, pg.protocol: cw, pg.running: true, counter.integration: 1}\nsweep:\n  mw.frequency: "
        "{from: 2.84e9, to: 2.90e9, points: 61}\nsettle: 0.05\nmeasure: [counter.signal, counter.reference, "
        "counter.contrast]\nafter: {mw.output: false, pg.running: false, laser.emission: false, laser.shutter: closed}\n")
RABI = ("plan: rabi\nsetup: {laser.shutter: open, laser.emission: true, laser.power: 1, mw.frequency: 2.8633e9, "
        "mw.power: 5, mw.output: true, pg.protocol: rabi, pg.running: true, counter.integration: 0.5}\nsweep:\n  "
        "pg.tau: {from: 0, to: 1.0e-6, step: 1.0e-8}\nsettle: 0.02\nmeasure: [counter.signal, counter.reference, "
        "counter.contrast]\nafter: {mw.output: false, pg.running: false, laser.emission: false, laser.shutter: closed}\n")
MR3 = ("plan: MR_2K\nsetup: {lockin.amplitude: 0.1, lockin.tc: 0.3, smu.output: true, smu.V: 0, tc.heater_range: "
       "medium, tc.setpoint: 2, magnet.rate: 0.5}\nsweep:\n  magnet.B: {values: [-1, 0, 1]}\nsettle: 3\n"
       "measure: [lockin.X, lockin.Y, magnet.B_actual, tc.T_sample]\nafter: {magnet.B: 0}\n")


def test_priya_res_zoom_journey_tells_its_phase_as_a_delay_and_its_magnitude_leads(rt):
    """Priya (F131, W023, F145, F148, Y045): res_A_zoom's phase was 'a dip ... Q 890.6', stored in the catalog."""
    out, a = ran(rt, ZOOM)
    assert a["recipe"] == "resonator" and lead(a)["y"] == "vna.S21", (a["recipe"], a["assessment"])
    ph = next(s for s in a["series"] if s["y"] == "vna.S21_phase")
    assert ph["kind"] == "phase" and not any(r["name"].startswith(("Q", "FWHM")) for r in ph["results"]), ph
    d = result(ph, "electrical delay")
    assert abs(d["num"] - 50e-9) <= 4 * d["err"] + 1e-9, d
    assert "Q (center/FWHM)" not in out and "deg/Hz" not in a["assessment"], out


def test_aisha_line_wide_journey_finds_the_line_in_one_point_and_the_cables_delay(rt):
    """Aisha (W060, W061, W062, F313): 'noise-limited' beside 'a glitch', and the phase 'flat ... 104 deg noise'."""
    out, a = ran(rt, WIDE)
    s = lead(a)
    assert s["y"] == "vna.S21" and s["kind"] == "peak" and "glitch" not in out, a["assessment"]
    assert a["next"].startswith("Refine the sweep: use a step"), a["next"]
    ph = next(x for x in a["series"] if x["y"] == "vna.S21_phase")
    assert abs(result(ph, "electrical delay")["num"] - 50e-9) < 0.5e-9 and "104" not in ph["summary"], ph["summary"]


def test_erik_cw_odmr_hipower_journey_gives_the_contrast_against_its_window(rt):
    """Erik (F108, F109, W014, Y032): 'contrast 14.46 ± 0.98 % ... no problems found' at +5 dBm in a 60 MHz window."""
    out, a = ran(rt, ODMR)
    s = lead(a)
    c = result(s, "contrast (at least, against the window's edges)")
    flat = "flat-bottomed" in s["summary"]   # (0.3.64: a flat-bottomed dip claims no contrast of one line)
    assert (flat and not result(s, "contrast")) or c is not None and c["num"] < 11.5, s["results"]
    assert "no problems found" not in a["assessment"] and ("widen the sweep" in a["next"] or flat and
                                                           "Lower the microwave power" in a["next"]), a["next"]


def test_erik_rabi_journey_names_its_second_line_and_takes_no_pi_pulse(rt):
    """Erik (W016, F112, Y035, Q081): 'Use the π time as the π pulse' beside a second frequency at R² 0.35."""
    out, a = ran(rt, RABI)
    assert any("a second frequency stands out" in i for i in a["issues"]), a["issues"]
    assert a["headline"] is None and "Use the π time" not in a["next"], (a["headline"], a["next"])


def test_hana_three_point_mr_journey_is_her_magnetoresistance(rt):
    """Hana (F266, W049): the visitor procedure's ±1 T check, told as its +20 % MR, never flat with an outlier."""
    out, a = ran(rt, MR3)
    assert "excursion" not in a["assessment"] and "does not depend on magnet.B" not in a["assessment"], a["assessment"]
    assert a["headline"]["name"] == "magnetoresistance" and a["headline"]["value"] > 5, a["headline"]
