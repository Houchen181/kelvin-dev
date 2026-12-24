"""The trust bank (0.3.62, W2): synthetic data with known truth for each experiment type the automatic analysis
knows. Each case asserts the right model and headline quantity, or "ambiguous", and never a wrong model beside "no
problems found". The analysis decides what a run was once (context.build_context), fits the candidates its type's
recipe names (analysis_recipes) and weighs them by AICc."""
import math

import pytest

np = pytest.importorskip("numpy")

from labharness import analysis_recipes as recipes  # noqa: E402
from labharness.analysis import analyze_curve, analyze_run, hysteresis  # noqa: E402
from labharness.context import build_context  # noqa: E402

FREQ = {"key": "mw.frequency", "unit": "Hz", "kind": "instrument"}
TAU = {"key": "pg.tau", "unit": "s", "kind": "instrument"}
COUNTER = [{"key": "counter.signal", "unit": "counts", "kind": "scalar"},
           {"key": "counter.reference", "unit": "counts", "kind": "scalar"},
           {"key": "counter.contrast", "unit": "", "kind": "scalar"},
           {"key": "counter.rate", "unit": "counts/s", "kind": "scalar"}]
DONE = {"status": "done"}


def confidently_wrong(a, wrong):
    """A run told with a model that isn't the truth's, and "no problems found" beside it."""
    lead = next((s for s in a["series"] if s.get("lead")), None)
    model = ((lead or {}).get("fit") or {}).get("model")
    return model in wrong and "no problems found" in a["assessment"]


def counter_rows(x_key, xs, contrast, seed, counts=1e5, period=None):
    """A counter's signal and reference windows (Poisson), their ratio and the signal's rate; period: how the counts
    of both windows follow the sequence's period along x (1 for none)."""
    rng = np.random.default_rng(seed)
    scale = np.ones(len(xs)) if period is None else np.asarray(period, dtype=float)
    ref = counts * scale
    sig = ref * np.asarray(contrast, dtype=float)
    s, r = rng.poisson(sig).astype(float), rng.poisson(ref).astype(float)
    return [{"i": i, x_key: float(x), "counter.signal": a, "counter.reference": b, "counter.contrast": a / b,
             "counter.rate": a / 0.5} for i, (x, a, b) in enumerate(zip(xs, s, r))]

# ------------------------------------------------------------------ CW ODMR: a doublet and a singlet


def odmr(lines, seed, depth=0.06, width=3e6):
    f = np.linspace(2.85e9, 2.89e9, 81)
    contrast = 1 - sum(depth / (1 + ((f - c) / (width / 2)) ** 2) for c in lines)
    return counter_rows("mw.frequency", f, contrast, seed)


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_an_odmr_doublet_is_two_lines_in_the_contrast_and_the_rabi_goes_to_one(seed):
    a = analyze_run(odmr((2.868e9, 2.872e9), seed), [FREQ], COUNTER, dict(DONE, protocol="cw"))
    contrast = next(s for s in a["series"] if s["y"] == "counter.contrast")
    assert a["recipe"] == "cw_odmr" and contrast.get("lead") and contrast.get("lines") == 2, contrast["summary"]
    centres = sorted(r["num"] for r in contrast["results"] if r["name"].startswith("center "))
    assert centres == pytest.approx([2.868e9, 2.872e9], abs=0.4e6), centres
    assert a["headline"]["name"] == "lower line centre" and a["headline"]["value"] == pytest.approx(2.868e9, abs=4e5)
    assert "lower line's centre (2.86" in a["next"] and "2.870" not in a["next"].split(";")[0], a["next"]
    assert not confidently_wrong(a, ("lorentzian", "gaussian"))


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_an_odmr_singlet_stays_one_line(seed):
    a = analyze_run(odmr((2.870e9,), seed, depth=0.1), [FREQ], COUNTER, dict(DONE, protocol="cw"))
    contrast = next(s for s in a["series"] if s["y"] == "counter.contrast")
    assert contrast["kind"] == "dip" and contrast.get("lines") != 2 and contrast["fit"]["model"] == "lorentzian", \
        contrast["summary"]
    assert a["headline"]["name"] == "line centre" and a["headline"]["value"] == pytest.approx(2.870e9, abs=3e5)
    assert "gaussian" not in a["assessment"]

# ------------------------------------------------------------------ a half sweep


def test_a_half_sweep_is_preliminary_never_a_decay_and_has_no_headline():
    b = np.linspace(-1, 1, 122)[:47]
    rng = np.random.default_rng(3)
    rows = [{"i": i, "magnet.B": float(x), "lockin.X": float(1e-4 * (1 + 0.5 * x * x) + rng.normal(0, 2e-8))}
            for i, x in enumerate(b)]
    meta = {"status": "aborted", "reason": "stop requested", "points": 47, "planned_points": 122,
            "coverage": {"magnet.B": {"planned": [-1.0, 1.0], "covered": [-1.0, float(b[-1])]}}}
    a = analyze_run(rows, [{"key": "magnet.B", "unit": "T", "kind": "instrument"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"}], meta)
    assert a["assessment"].startswith("Stopped") and a["context"]["partial"], a["assessment"]
    assert a["headline"] is None and "exponential" not in a["assessment"] and "τ" not in a["assessment"]

# ------------------------------------------------------------------ an imported cooldown file


def cooldown(seed=0, tc=None):
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(77):
        t = 40.0 - 0.5 * i + rng.normal(0, 0.005)
        r = 10.0 + 0.004 * t * t if tc is None else 10.0 / (1 + math.exp(-(t - tc) / 0.15))
        rows.append({"i": i, "time": 60.0 * i, "a.temperature": t, "a.r": r + rng.normal(0, 0.002)})
    return rows


def test_a_cooldown_file_is_analysed_against_its_temperature_never_its_clock():
    a = analyze_run(cooldown(), [{"key": "time", "unit": "s", "kind": "imported"}],
                    [{"key": "a.temperature", "unit": "K", "kind": "scalar"}, {"key": "a.r", "unit": "Ohm",
                                                                                "kind": "scalar"}],
                    {"status": "done", "imported": ["a.csv"]})
    assert a["recipe"] == "rt" and a["context"]["x"]["key"] == "a.temperature" and a["context"]["clock"] == "time"
    r = next(s for s in a["series"] if s["y"] == "a.r")
    assert r["x"] == "a.temperature" and r["kind"] == "quadratic", r["summary"]
    assert "time" not in a["assessment"].split(".")[0] and "relaxes" not in a["assessment"] and "/s" not in \
        a["assessment"], a["assessment"]


def test_a_file_that_says_it_is_a_time_series_is_told_against_its_clock():
    meta = {"status": "done", "imported": ["a.csv"], "analysis": {"type": "time_series"}}
    a = analyze_run(cooldown(), [{"key": "time", "unit": "s", "kind": "imported"}],
                    [{"key": "a.temperature", "unit": "K", "kind": "scalar"}, {"key": "a.r", "unit": "Ohm",
                                                                                "kind": "scalar"}], meta)
    assert a["recipe"] == "time_series" and a["context"]["stated"] and a["context"]["x"]["key"] == "time"


def test_a_superconducting_step_in_a_cooldown_heads_with_its_transition_temperature():
    a = analyze_run(cooldown(tc=7.2), [{"key": "time", "unit": "s", "kind": "imported"}],
                    [{"key": "a.temperature", "unit": "K", "kind": "scalar"}, {"key": "a.r", "unit": "Ohm",
                                                                                "kind": "scalar"}],
                    {"status": "done", "imported": ["a.csv"]})
    assert a["headline"] and a["headline"]["name"] == "transition temperature", a["assessment"]
    assert a["headline"]["value"] == pytest.approx(7.2, abs=0.5)

# ------------------------------------------------------------------ a Gaussian or a Lorentzian line


def line(shape, snr, seed, n=101):
    rng = np.random.default_rng(seed)
    x = np.linspace(-5, 5, n)
    clean = 1 / (1 + (x / 0.6) ** 2) if shape == "lorentzian" else np.exp(-4 * math.log(2) * x * x / 1.2 ** 2)
    return x.tolist(), (clean + rng.normal(0, 1 / snr, n)).tolist()


@pytest.mark.parametrize("truth", ["lorentzian", "gaussian"])
@pytest.mark.parametrize("snr", [200, 30, 8])
@pytest.mark.parametrize("seed", [0, 1, 2, 3])
def test_a_line_is_its_own_shape_or_ambiguous_never_the_other(truth, snr, seed):
    other = "gaussian" if truth == "lorentzian" else "lorentzian"
    s = analyze_curve(*line(truth, snr, seed), "x", "y", "V", "A")
    model = (s.get("fit") or {}).get("model")
    assert model != other, (truth, snr, s["summary"])
    if snr == 200:   # far above the noise the shapes are told apart
        assert model == truth and s["kind"] == "peak", s["summary"]
    else:
        assert model == truth or s.get("ambiguous") or s["kind"] == "ambiguous", s["summary"]
    if s.get("ambiguous"):   # no width a shape would give
        assert not any(r["name"].startswith("FWHM") for r in s["results"]), s["results"]

# ------------------------------------------------------------------ no signal


def test_no_signal_is_no_result_and_never_no_problems_found():
    rng = np.random.default_rng(1)
    v = np.linspace(-2, 2, 51)
    rows = [{"i": i, "smu.V": float(x), "lockin.X": float(rng.normal(0, 5e-9))} for i, x in enumerate(v)]
    a = analyze_run(rows, [{"key": "smu.V", "unit": "V", "kind": "instrument"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"}], DONE)
    assert a["series"][0]["kind"] == "flat" and a["headline"] is None
    assert "no problems found" not in a["assessment"]

# ------------------------------------------------------------------ a written sequence's period artifact


XY4 = {"pg": {"delays": {}, "sequence": {"sequence": "xy4_test", "let": {"spacing": "tau / 4"}, "steps": [
    {"mw": "t_pi / 2"}, {"repeat": 4, "steps": [{"wait": "spacing / 2"}, {"mw": "t_pi"}, {"wait": "spacing / 2"}]},
    {"mw": "t_pi / 2"}, {"wait": "20 ns"}, {"laser": "t_laser", "gate": [{"for": "t_gate", "window": "signal"}]},
    {"wait": "t_wait"}]}}}


def test_a_written_sequences_count_artifact_is_no_relaxation_and_no_headline():
    tau = np.linspace(0.4e-6, 8e-6, 39)
    period = 5.6e-6 + tau   # each repetition's length: the counts in one integration follow 1/period
    rows = counter_rows("pg.tau", tau, np.ones(tau.size), 4, counts=8e3, period=(5.6e-6 + 0.4e-6) / period)
    a = analyze_run(rows, [TAU], COUNTER[:3], dict(DONE, played=XY4))
    assert a["recipe"] == "written_sequence" and a["context"]["period"], a["context"]
    for key in ("counter.signal", "counter.reference"):
        s = next(t for t in a["series"] if t["y"] == key)
        assert s["kind"] != "relaxation" and s.get("not_a_result") and not s.get("params"), s
        assert not any("time constant" in r["name"] for r in s["results"]), s["results"]
    assert a["headline"] is None and "τ =" not in a["assessment"], a["assessment"]


def test_a_written_sequence_that_doesnt_use_the_swept_time_has_no_artifact():
    """Its steps never name the swept setting (pg.t_extra): its period holds still, so its windows' counts are no
    artifact; one that names it (t_pi, in the pulses' lengths) changes its period."""
    ctx = build_context(counter_rows("pg.t_extra", np.linspace(1e-8, 3e-7, 20), np.ones(20), 1),
                        [{"key": "pg.t_extra", "unit": "s", "kind": "instrument"}], COUNTER[:3],
                        dict(DONE, played=XY4))
    assert ctx.sequence == "xy4_test" and not ctx.period and ctx.type != "written_sequence", ctx
    ctx = build_context(counter_rows("pg.t_pi", np.linspace(1e-8, 3e-7, 20), np.ones(20), 1),
                        [{"key": "pg.t_pi", "unit": "s", "kind": "instrument"}], COUNTER[:3],
                        dict(DONE, played=XY4))
    assert ctx.period and ctx.type == "written_sequence", ctx

# ------------------------------------------------------------------ repeat-only noise


@pytest.mark.parametrize("seed", range(8))
def test_two_repeats_of_noise_have_no_hysteresis(seed):
    rng = np.random.default_rng(seed)
    delays = [-5, 0, 50, 150, 600, 1800]
    xs = delays * 2
    ys = rng.normal(0, 5e-9, len(xs)).tolist()
    assert hysteresis(xs, ys, "ps", "V") is None
    rows = [{"i": i, "repeat": i // 6, "delay": float(x), "lockin.X": y} for i, (x, y) in enumerate(zip(xs, ys))]
    a = analyze_run(rows, [{"key": "repeat", "unit": "", "kind": "repeat"},
                           {"key": "delay", "unit": "ps", "kind": "variable"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"}], DONE)
    assert "hysteresis" not in " ".join(a["issues"]) and a["context"]["repeat"]

# ------------------------------------------------------------------ a resonator in dB


S21 = {"key": "vna.S21", "unit": "dB", "kind": "trace", "x_unit": "Hz"}


def trace(shape, seed, noise=0.05):
    rng = np.random.default_rng(seed)
    f = np.linspace(3.997e9, 4.003e9, 1201)
    if shape == "lorentzian":   # a resonator's: a Lorentzian in linear power, 1 MHz wide
        power = 1e-4 + (10 ** -1.5 - 1e-4) / (1 + (2 * (f - 4e9) / 1e6) ** 2)
    else:                       # a Gaussian in linear power, as no resonator makes
        power = 1e-4 + (10 ** -1.5 - 1e-4) * np.exp(-4 * math.log(2) * ((f - 4e9) / 1e6) ** 2)
    return [{"i": 0, "vna.S21": (10 * np.log10(power) + rng.normal(0, noise, f.size)).tolist(),
             "vna.S21.axis": [3.997e9, 4.003e9]}]


@pytest.mark.parametrize("seed", [0, 1])
def test_a_resonator_in_db_is_a_lorentzian_on_power_with_its_q(seed):
    a = analyze_run(trace("lorentzian", seed), [], [S21], DONE)
    s = a["series"][0]
    assert a["recipe"] == "resonator" and s["fit"]["model"] == "lorentzian", s["summary"]
    q = next(r for r in s["results"] if r["name"].startswith("Q"))
    assert q["num"] == pytest.approx(4000, abs=3 * q["err"] + 40), q
    assert a["headline"]["name"] == "Q loaded"


@pytest.mark.parametrize("seed", [0, 1])
def test_a_resonance_no_resonator_shape_follows_gets_no_gaussian_and_no_q(seed):
    a = analyze_run(trace("gaussian", seed), [], [S21], DONE)
    s = a["series"][0]
    assert (s.get("fit") or {}).get("model") != "gaussian" and "gaussian" not in a["assessment"], s["summary"]
    # no shape's Q; since 0.3.63 the loaded Q of its half-power points (no shape's: 4 GHz over its 1 MHz there)
    assert not any(r["name"].startswith("Q") and "half-power" not in r["name"] for r in s["results"]), s["results"]
    q = next((r for r in s["results"] if r["name"].startswith("Q")), None)
    assert q is None or q["num"] == pytest.approx(4000, abs=4 * q["err"] + 80), q
    assert s["kind"] == "peak" and s["params"]["center"][0] == pytest.approx(4e9, abs=2e4), s["summary"]

# ------------------------------------------------------------------ Rabi, with pulses that act late; T1


@pytest.mark.parametrize("seed", [0, 1])
def test_a_rabi_with_a_delay_has_its_pi_time_where_the_cosine_first_turns(seed):
    tau = np.linspace(0, 2e-6, 201)
    late = 40e-9
    f = 2e6
    turned = np.where(tau > late, (1 - np.cos(2 * math.pi * f * (tau - late))) / 2, 0.0)
    rows = counter_rows("pg.tau", tau, 1 - 0.15 * turned, seed, counts=2e5,
                        period=6e-6 / (6e-6 + tau))
    a = analyze_run(rows, [TAU], COUNTER[:3], dict(DONE, protocol="rabi"))
    head = a["headline"]
    assert a["recipe"] == "rabi" and head["name"] == "π time", a["assessment"]
    assert head["value"] == pytest.approx(late + 0.5 / f, abs=3 * head["error"] + 10e-9), head
    for key in ("counter.signal", "counter.reference"):   # the counts follow the period: no result of the spins
        assert next(s for s in a["series"] if s["y"] == key).get("not_a_result")


def test_a_t1_is_the_ratios_decay_and_heads_as_t1():
    tau = np.linspace(1e-6, 300e-6, 60)
    rows = counter_rows("pg.tau", tau, 1 - 0.2 * np.exp(-tau / 50e-6), 2, counts=2e5,
                        period=10e-6 / (10e-6 + tau))
    a = analyze_run(rows, [TAU], COUNTER[:3], dict(DONE, protocol="t1"))
    head = a["headline"]
    assert head["name"] == "T1" and head["reading"] == "counter.contrast", a["assessment"]
    assert head["value"] == pytest.approx(50e-6, abs=3 * head["error"] + 3e-6), head

# ------------------------------------------------------------------ gate sweep, pump-probe, time series


def test_a_gate_sweeps_dirac_point_heads_its_run():
    """Its peak's centre heads the run; it is a Dirac point only on a sample recorded as a Dirac material (0.3.64,
    Prof. Haines: a gated superconductor's peak was headlined "Dirac point", W066)."""
    rng = np.random.default_rng(5)
    v = np.linspace(-3, 3, 61)
    rows = [{"i": i, "smu.V": float(x), "lockin.X": float(1e-4 / (1 + ((x - 0.4) / 0.8) ** 2) + 2e-5 +
                                                         rng.normal(0, 3e-7)),
             "smu.I": float(rng.normal(0, 1e-12))} for i, x in enumerate(v)]
    axes = [{"key": "smu.V", "unit": "V", "kind": "instrument"}]
    measures = [{"key": "lockin.X", "unit": "V", "kind": "scalar"}, {"key": "smu.I", "unit": "A", "kind": "scalar"}]
    a = analyze_run(rows, axes, measures, dict(DONE, guards=["smu.I"]))
    assert a["recipe"] == "gate_sweep" and a["headline"]["name"] == "peak centre", a["assessment"]
    assert a["headline"]["value"] == pytest.approx(0.4, abs=0.02)
    assert "no problems found" in a["assessment"], a["assessment"]   # its long wings are the shape's, no extrapolation
    a = analyze_run(rows, axes, measures, dict(DONE, guards=["smu.I"], material="graphene on hBN"))
    assert a["headline"]["name"] == "Dirac point", a["headline"]


def test_a_pump_probe_transient_with_its_instruments_response_heads_with_its_decay_time():
    from labharness.fitting import _with_irf
    rng = np.random.default_rng(6)
    t = np.linspace(-5, 60, 131)
    y = 5e-6 * _with_irf(np, t, 0.0, 10.0, 1.5) + rng.normal(0, 3e-8, t.size)
    rows = [{"i": i, "delay": float(x), "lockin.X": float(v)} for i, (x, v) in enumerate(zip(t, y))]
    a = analyze_run(rows, [{"key": "delay", "unit": "ps", "kind": "variable"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"}], DONE)
    head = a["headline"]
    assert a["recipe"] == "pump_probe" and head and head["name"] == "decay time", a["assessment"]
    assert head["value"] == pytest.approx(10.0, abs=3 * (head["error"] or 0) + 0.5), head


def test_a_monitor_in_time_heads_with_its_mean():
    rng = np.random.default_rng(7)
    rows = [{"i": i, "time": 10.0 * i, "tc.T_sample": float(4.2 + rng.normal(0, 0.001))} for i in range(60)]
    a = analyze_run(rows, [{"key": "time", "unit": "s", "kind": "time"}],
                    [{"key": "tc.T_sample", "unit": "K", "kind": "scalar"}], DONE)
    assert a["recipe"] == "time_series", a["context"]
    assert a["headline"]["name"] == "mean" and a["headline"]["value"] == pytest.approx(4.2, abs=0.002), a["headline"]

# ------------------------------------------------------------------ the recipes read fitting's registry by name


def test_a_model_the_registry_gains_joins_the_recipes_that_name_its_pattern():
    registry = {"lorentzian": object(), "transmission_resonator": object(), "gaussian": object()}
    assert recipes.models(recipes.get("resonator"), registry) == ["lorentzian", "double_lorentzian",
                                                                 "transmission_resonator"]
    assert "gaussian" not in recipes.models(recipes.get("cw_odmr"), registry)
