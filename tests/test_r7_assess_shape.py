"""Kelvin 0.3.64, the automatic assessment's claims (claims.vet): a shape, a law, a model's numbers or "no signal" only
where a check passed. Scenario tests replay the round-6 personas' calls (their own data files where they imported them);
the truth corpus runs synthetic curves of known truth through analyze_run, the entry point the run's end and an import
use, and asserts the contract's invariants on every one."""
from __future__ import annotations

import math
import os
import re

import pytest

np = pytest.importorskip("numpy")

from labharness import claims  # noqa: E402
from labharness.analysis import analyze_curve, analyze_run  # noqa: E402

DONE = {"status": "done"}
HERE = os.path.dirname(os.path.abspath(__file__))
FREQ = {"key": "mw.frequency", "unit": "Hz", "kind": "instrument"}
TAU = {"key": "pg.tau", "unit": "s", "kind": "instrument"}
COUNTER = [{"key": "counter.signal", "unit": "counts", "kind": "scalar"},
           {"key": "counter.reference", "unit": "counts", "kind": "scalar"},
           {"key": "counter.contrast", "unit": "", "kind": "scalar"}]


def run1(xs, ys, x="smu.V", y="lockin.X", xu="V", yu="V", meta=None, kind="instrument"):
    rows = [{"i": i, x: float(a), y: float(b)} for i, (a, b) in enumerate(zip(xs, ys))]
    return analyze_run(rows, [{"key": x, "unit": xu, "kind": kind}], [{"key": y, "unit": yu, "kind": "scalar"}],
                       dict(DONE, **(meta or {})))


def lead(a):
    return next(s for s in a["series"] if s.get("lead"))


def told(a):
    """Everything the run says: its assessment, next step, issues, and each curve's summary, flags and results."""
    parts = [a.get("assessment", ""), a.get("next", "")] + list(a.get("issues") or [])
    for s in a["series"]:
        parts += [s.get("summary", "")] + list(s.get("flags") or [])
        parts += ["%s %s" % (r.get("name"), r.get("value")) for r in s.get("results") or []]
    return "\n".join(parts)


LAW = (("rise_decay", r"rises, then decays"), ("saturating", r"as A/\(1 \+"), ("power", r"goes as a power of"),
       ("exponential", r"exponentially"), ("line", r"is linear in"), ("oscillation", r"oscillates"),
       ("doublet", r"has two (dips|peaks)"), ("lorentzian", r"has a (peak|dip) at"))


def law_of(summary):
    for name, pat in LAW:
        if re.search(pat, summary):
            return name
    return None


def noisy(seed, xs, f, sigma):
    rng = np.random.default_rng(seed)
    return f(xs) + rng.normal(0, sigma, xs.size)

# ---------------------------------------------------------------------------- the truth corpus


def lorentz(x, c, w):
    return 1 / (1 + ((x - c) / (w / 2)) ** 2)


def exp_irf(x, t0, tau, irf):
    from math import erf
    out = []
    for t in x:
        z = (t - t0) / tau
        s = irf / tau
        out.append(0.5 * math.exp(-z + s * s / 2) * (1 + erf((t - t0 - irf * irf / tau) / (irf * math.sqrt(2)))))
    return np.array(out)


def odmr(seed, rabi, window=50e6, n=101, depth=0.1, counts=1e5):
    rng = np.random.default_rng(seed)
    f = np.linspace(2.87e9 - window / 2, 2.87e9 + window / 2, n)
    flips = sum(rabi ** 2 / (rabi ** 2 + (f - c) ** 2 + 0.5e6 ** 2) for c in (2.868e9, 2.872e9))
    c = 1 - depth * np.minimum(1, flips)
    ref = rng.poisson(counts * np.ones(n)).astype(float)
    sig = rng.poisson(counts * c).astype(float)
    return [{"i": i, "mw.frequency": float(x), "counter.signal": a, "counter.reference": b, "counter.contrast": a / b}
            for i, (x, a, b) in enumerate(zip(f, sig, ref))]


def rabi_rows(seed, damped, n=51):
    rng = np.random.default_rng(seed)
    t = np.linspace(0, 500e-9, n)
    env = np.exp(-t / 250e-9) if damped else 1.0
    c = 1 - 0.05 * (1 - env * np.cos(2 * math.pi * 5e6 * t)) / 2 + rng.normal(0, 0.0014, n)
    return [{"i": i, "pg.tau": float(x), "counter.signal": 6e4 * v, "counter.reference": 6e4, "counter.contrast": v}
            for i, (x, v) in enumerate(zip(t, c))]


def corpus_case(name, seed):
    """(analysis, truth: the laws it may claim (None: none at all), SNR, whether it saturates)."""
    x = np.linspace(0, 1.5, 41)
    if name == "pure_noise":
        return run1(x, noisy(seed, x, lambda v: 0 * v, 1e-7)), {None, "line"}, 0.0, False
    if name == "line":
        return run1(x, noisy(seed, x, lambda v: 2e-6 + 5e-6 * v, 5e-8)), {"line"}, 150, False
    if name == "exp_decay":
        t = np.linspace(0, 5e-3, 41)
        a = run1(t, noisy(seed, t, lambda v: 1.0 + 2.0 * np.exp(-v / 1e-3), 0.01), x="time", y="tc.T_sample",
                 xu="s", yu="K", kind="time")
        return a, {"exponential"}, 200, True
    if name == "rise_decay":   # Kenji's pump-probe: 4 µV, 0.15 µV of noise, IRF-limited rise
        s = np.linspace(21.75, 27.75, 41)
        return run1(s, noisy(seed, s, lambda v: 4e-6 * exp_irf(v, 22.55, 1.2, 0.05), 1.5e-7), x="stage",
                    y="x_scan1", xu="mm", meta={"imported": ["pp.csv"]}, kind="imported"), \
            {"rise_decay", None}, 27, False
    if name == "saturating_rt":   # Ngozi's R(T) = R0/(1 + T/T0)
        t = np.linspace(10, 300, 40)
        return run1(t, noisy(seed, t, lambda v: 3080 / (1 + v / 48.5), 0.5), x="tc.T", y="dmm.R", xu="K",
                    yu="Ω"), {"saturating", None}, 5000, False
    if name == "power_law":
        t = np.linspace(1, 10, 40)
        return run1(t, noisy(seed, t, lambda v: 2.0 * v ** 1.5, 0.05), x="tc.T", y="dmm.R", xu="K", yu="Ω"), \
            {"power", None}, 1000, False
    if name == "lorentz_peak":
        v = np.linspace(0, 3, 61)
        return run1(v, noisy(seed, v, lambda u: 1e-6 + 5e-6 * lorentz(u, 1.5, 0.4), 1e-7)), \
            {"lorentzian"}, 50, False
    if name == "lorentz_dip":
        v = np.linspace(0, 3, 61)
        return run1(v, noisy(seed, v, lambda u: 6e-6 - 4e-6 * lorentz(u, 1.5, 0.4), 1e-7)), \
            {"lorentzian"}, 40, False
    if name == "strain_doublet":   # Erik's cw_odmr_fine at -5 dBm: two lines 4 MHz apart, one flat-bottomed dip
        return analyze_run(odmr(seed, 3.5e6), [FREQ], COUNTER, dict(DONE, protocol="cw")), \
            {"doublet", None}, 30, False
    if name == "power_broadened":
        return analyze_run(odmr(seed, 9e6, window=80e6), [FREQ], COUNTER, dict(DONE, protocol="cw")), \
            {"doublet", None}, 30, False
    if name == "s_flank":   # Prof. Adeyemi: the rising flank of a peak at 1.5 V, swept 0 to 1.5 V
        v = np.linspace(0, 1.5, 31)
        return run1(v, noisy(seed, v, lambda u: 8e-6 * lorentz(u, 1.5, 1.0), 1e-7)), \
            {None, "lorentzian", "saturating", "power"}, 70, False
    if name == "damped_cosine":
        return analyze_run(rabi_rows(seed, True), [TAU], COUNTER, dict(DONE, protocol="rabi")), \
            {"oscillation"}, 30, False
    if name == "undamped_cosine":
        return analyze_run(rabi_rows(seed, False), [TAU], COUNTER, dict(DONE, protocol="rabi")), \
            {"oscillation"}, 30, False
    if name == "quadrature_scatter":   # Dr. Larsen's lockin.Y: a slope at R² 0.5
        t = np.linspace(80, 300, 45)
        return run1(t, noisy(seed, t, lambda v: -8e-10 * (v - 190), 4.4e-8), x="tc.T_sample", y="lockin.Y",
                    xu="K"), {None}, 2, False
    if name == "signal_4uV":
        v = np.linspace(-1, 1, 41)
        return run1(v, noisy(seed, v, lambda u: 4e-6 * np.exp(-u ** 2 / 0.08), 1.5e-7)), \
            {"lorentzian", None}, 27, False
    raise KeyError(name)


CASES = ["pure_noise", "line", "exp_decay", "rise_decay", "saturating_rt", "power_law", "lorentz_peak", "lorentz_dip",
         "strain_doublet", "power_broadened", "s_flank", "damped_cosine", "undamped_cosine", "quadrature_scatter",
         "signal_4uV"]


@pytest.mark.parametrize("seed", range(3))
@pytest.mark.parametrize("name", CASES)
def test_corpus_claims_only_what_a_check_passed(name, seed):
    a, laws, snr, saturates = corpus_case(name, seed)
    s = lead(a)
    said = told(a)
    law = law_of(s["summary"])
    # the claimed law is the true one, or the text says it can't tell
    assert law in laws, (name, s["summary"])
    # never "no problems found" beside a model the claims layer found wrong for the shape
    if any("doesn't describe the shape" in f for f in s["flags"]):
        assert "no problems found" not in a["assessment"], a["assessment"]
    # no extrapolated final value for a law that doesn't saturate
    if not saturates:
        assert not any(r["name"] == "final value" for x in a["series"] for r in x.get("results") or []), said
        assert "final value" not in a["assessment"], a["assessment"]
    # no "no signal" where the signal stands 5 times above its noise
    if snr > 5:
        assert "no signal" not in said.lower(), said
        assert s["kind"] != "flat", s["summary"]
    if name == "quadrature_scatter":
        assert "is linear in" not in said and a.get("headline") is None, said
    if name == "s_flank":
        assert "extend the range" not in a["next"] and "is linear" not in said, said
    if name == "damped_cosine":
        assert "decaying" in s["summary"] or "falling by 1/e" in s["summary"], s["summary"]
    if name in ("strain_doublet", "power_broadened"):
        assert not re.search(r"has a dip at mw\.frequency", s["summary"]), s["summary"]
        assert "no problems found" not in a["assessment"], a["assessment"]


def test_corpus_noise_is_point_to_point():
    """The noise a curve is told with is point to point, never its spread about the mean (W038)."""
    x = np.linspace(0, 1, 41)
    y = 4e-6 * np.exp(-x / 0.3) + np.random.default_rng(1).normal(0, 1.5e-7, 41)
    assert claims.noise(y) == pytest.approx(1.5e-7, rel=0.4)
    assert float(np.std(y)) > 5 * claims.noise(y)


def test_goodness_fails_a_line_through_a_curve_and_passes_noise():
    x = np.linspace(0, 1, 41)
    rng = np.random.default_rng(3)
    y = x ** 2 + rng.normal(0, 0.005, 41)
    line = np.polyval(np.polyfit(x, y, 1), x)
    assert not claims.goodness(y, line, 2, claims.noise(y))["ok"]
    y2 = 2 * x + rng.normal(0, 0.005, 41)
    assert claims.goodness(y2, np.polyval(np.polyfit(x, y2, 1), x), 2, claims.noise(y2))["ok"]

# ---------------------------------------------------------------------------- the personas' calls


PERSONAS = os.environ.get("KELVIN_PERSONAS6", "C:/Users/xu/AppData/Local/Temp/claude/s/736409161234/scratchpad/"
                          "personas6")


def table(path, x, y):
    if not os.path.exists(path):
        pytest.skip("the persona's data file is not on this machine")
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = [ln for ln in f if ln.strip() and not ln.startswith("#")]
    head, xs, ys = None, [], []
    for ln in lines:
        parts = [p.strip() for p in ln.replace("\t", ",").split(",")]
        if head is None:
            head = parts if x in parts else None
            continue
        try:
            xs.append(float(parts[head.index(x)]))
            ys.append(float(parts[head.index(y)]))
        except (ValueError, IndexError):
            pass
    return xs, ys


NGOZI = PERSONAS + "/okafor-a/Kelvin/users/Ngozi_Okafor/data/runs/"
B2 = NGOZI + "20261224-132223-film17-B2_warm-up_old_program_/source/film17_B2_warmup_oldprog.txt"
LABB = NGOZI + "20261224-131646-LabB_film17_cooldown_2019_/source/LabB_film17_cooldown.csv"


@pytest.mark.parametrize("path,x,y", [(B2, "Temperature [K]", "Resistance [Ohm]"), (LABB, "T (K)", "R (Ohm)")])
def test_w051_w052_w057_rt_is_never_a_falling_exponential_with_a_final_value(path, x, y):
    """Ngozi (W051, W052, W057, F017): 'resistance falls exponentially with temperature toward 459 ± 14 Ω ... no
    problems found'. The film's R(T) is R0/(1 + T/T0): that law, no final value, no exponential."""
    xs, ys = table(path, x, y)
    a = run1(xs, ys, x="temperature", y="resistance", xu="K", yu="Ω", meta={"imported": ["f.csv"]}, kind="imported")
    s = lead(a)
    assert "exponentially" not in told(a) and "final value" not in told(a), told(a)
    assert "as A/(1 + temperature/x0)" in s["summary"], s["summary"]
    assert a["headline"] is None or a["headline"]["name"] != "final value"


def test_w038_w039_kenji_pump_probe_import_is_a_decay_not_flat():
    """Kenji (W038, W039, F015): 'x_scan1 shows no signal above the noise (1.513e-06 rms, about the mean) ... a possible
    peak at stage = 22.766 mm: average longer'. A 4 µV decay on 0.15 µV: a rise, then a decay."""
    xs, ys = table(PERSONAS + "/kenji-b/olddata/pp_GaAs_2026-12-17.csv", "stage_mm", "X_scan1")
    a = run1(xs, ys, x="stage", y="x_scan1", xu="mm", meta={"imported": ["pp.csv"]}, kind="imported")
    s = lead(a)
    said = told(a)
    assert "no signal" not in said and "about the mean" not in said and "possible peak" not in said, said
    assert s["kind"] != "flat" and "rises, then decays" in s["summary"], s["summary"]


def test_w036_forced_exponential_on_a_rise_says_it_rises_first():
    """Kenji (W036): analyze_run exponential on pp_scan1 said 'its 1/e scale is over 10^21 times the 15.75 mm sweep: no
    decay is measured' of a trace that clearly decays after its rise."""
    xs, ys = table(PERSONAS + "/kenji-a/olddata/pp_scan1.csv", "position_mm", "X_V")
    out = analyze_curve(xs, ys, "position", "x_v", "mm", "V", force="exponential")
    assert "no decay is measured" not in out.get("why", ""), out
    assert "before it decays" in out.get("why", ""), out


def test_w040_accepted_fit_clears_the_issues_it_contradicts():
    """Kenji (W040): after analyze_run accept: true, describe_run's issues still said 'no measured column shows a
    signal above the noise'. Accepting clears what the accepted fit contradicts."""
    analysis = {"series": [{"y": "x_scan1", "kind": "relaxation", "accepted": {"by": "agent"}, "results": []}],
                "issues": ["no measured column shows a signal above the noise", "x_scan1: a possible peak at stage = "
                           "22.766 ± 0.024 mm (8.3σ): average longer"],
                "quality": [], "assessment": "x_scan1 shows no signal above the noise (1.513 µV rms, about the mean). "
                "No measured column shows a signal above the noise.",
                "accepted_said": {"assessment": "x_scan1 is told best by exp_irf: tau = 1.17 mm."}}
    out = claims.accepted(analysis)
    assert out["issues"] == [] and "no signal" not in out["assessment"], out
    assert out["assessment"].startswith("x_scan1 is told best by exp_irf"), out["assessment"]


def test_w040_accept_through_the_runtime_clears_issues():
    """The same through the runtime's accept (its one hook calls claims.accepted)."""
    import inspect
    from labharness.agent import runtime
    assert "claims.accepted(" in inspect.getsource(runtime.LabRuntime._accept_fit)


def test_w017_flank_of_a_peak_is_not_linear_extend_the_range():
    """Prof. Adeyemi (W017): 'key result: lockin.X is linear in smu.V: slope 5.03 ± 0.19 µV/V (R² 0.9799) ... next: The
    response is linear; extend the range' of the rising flank of a Lorentzian peak at 1.500 V."""
    v = np.linspace(0, 1.5, 31)
    y = 8e-6 * lorentz(v, 1.5, 1.0) + np.random.default_rng(7).normal(0, 1e-7, 31)
    a = run1(v, y)
    assert "is linear" not in told(a) and "extend the range" not in a["next"], told(a)
    assert a["headline"] is None or a["headline"]["name"] != "slope", a["headline"]
    assert "no problems found" not in a["assessment"], a["assessment"]


def test_w065_quadrature_scatter_is_no_linear_law():
    """Dr. Larsen (W065): 'lockin.Y is linear in tc.T_sample: slope -790 ± 120 pV/K (R² 0.5058)'."""
    t = np.linspace(80, 300, 45)
    y = -8e-10 * (t - 190) + np.random.default_rng(2).normal(0, 4.4e-8, 45)
    a = run1(t, y, x="tc.T_sample", y="lockin.Y", xu="K")
    s = lead(a)
    assert "is linear" not in told(a), told(a)
    assert a["headline"] is None, a["headline"]
    assert "scatter" in s["summary"], s["summary"]


@pytest.mark.parametrize("seed", range(3))
def test_w020_flat_bottomed_doublet_is_not_one_clean_lorentzian(seed):
    """Erik (W020, F012): 'dip at 2.86999 +- 0.00015 GHz (FWHM 11.05 MHz; lorentzian fit, R² 0.935), contrast 11.57 %.
    ... no problems found' of the zero-field strain doublet at -5 dBm, flat-bottomed."""
    a = analyze_run(odmr(seed, 3.5e6), [FREQ], COUNTER, dict(DONE, protocol="cw"))
    s = lead(a)
    assert "no problems found" not in a["assessment"], a["assessment"]
    assert not re.search(r"has a dip at mw\.frequency = [\d.]+ ± ", s["summary"]), s["summary"]
    assert not any(r["name"] == "contrast" and r.get("err") and abs(r["num"] - 10) > 3 * r["err"]
                   for r in s["results"]), s["results"]


@pytest.mark.parametrize("seed", range(3))
def test_w024_no_line_centres_from_a_power_broadened_dip(seed):
    """Erik (W024): 'Use the lower line's centre (2.86702 ± 0.00022 GHz, as counter.signal shows it) as the microwave
    frequency' of two Lorentzians forced onto a power-broadened, flat-bottomed pulsed ODMR dip (π pulse 90 ns)."""
    a = analyze_run(odmr(seed, 9e6, window=60e6, n=61, counts=3e4), [FREQ], COUNTER,
                    dict(DONE, protocol="pulsed_odmr"))
    assert "lower line's centre" not in a["next"] and "line's center" not in a["next"], a["next"]
    for s in a["series"]:
        if s.get("lines") == 2:
            v = {r["name"]: r["num"] for r in s["results"]}
            assert v["splitting"] >= 0.5 * (v.get("FWHM 1", 0) + v.get("FWHM 2", 0)), s["summary"]


@pytest.mark.parametrize("seed", range(3))
def test_w023_damped_rabi_beats_an_undamped_cosine(seed):
    """Erik (W023): 'oscillates with pg.tau at 4.83 ± 0.13 MHz ... its R² is low because of the noise' where a damped
    cosine beats it by ΔAICc 16 and gives 5.00 MHz."""
    a = analyze_run(rabi_rows(seed, True), [TAU], COUNTER, dict(DONE, protocol="rabi"))
    s = lead(a)
    assert "because of the noise" not in s["summary"], s["summary"]
    fr = next(r for r in s["results"] if r["name"] == "frequency")
    assert abs(fr["num"] - 5e6) <= 3 * fr["err"] + 0.05e6, fr
    assert "decaying" in s["summary"], s["summary"]


def replay(persona, run):
    """A persona's recorded run analysed again as its end did (its rows, columns and meta from run.h5)."""
    pytest.importorskip("h5py")
    import glob
    from labharness import rundata
    found = glob.glob("%s/%s/Kelvin/users/*/data/runs/%s" % (PERSONAS, persona, run))
    if not found:
        pytest.skip("the persona's run is not on this machine")
    rec = rundata.load(found[0])
    return analyze_run(rec.rows, rec.columns["axes"], rec.columns["measures"], dict(rec.meta))


def test_w020_erik_cw_odmr_fine_replayed():
    a = replay("lindqvist-a", "20261224-130215-cw_odmr_fine")
    assert "no problems found" not in a["assessment"] and a["headline"] is None, a["assessment"]
    assert "flat-bottomed dip" in lead(a)["summary"] and "11.5" not in told(a), told(a)


def test_w023_erik_rabi_upper_line_replayed():
    a = replay("lindqvist-b", "20261224-130434-rabi_upper_line")
    s = lead(a)
    fr = next(r for r in s["results"] if r["name"] == "frequency")
    assert abs(fr["num"] - 5.0e6) <= 2 * fr["err"] and "decaying" in s["summary"], s["summary"]


def test_w024_erik_pulsed_odmr_replayed():
    a = replay("lindqvist-b", "20261224-131057-pulsed_odmr_tpi90")
    assert "2.86702" not in told(a) and "lower line's centre" not in a["next"], told(a)
    assert a["headline"] is None, a["headline"]

# ---------------------------------------------------------------------------- the verifier's follow-up (W024 seed 11,
# a degenerate law, the pump-probe's key result, accept's reach, a gate peak's advice, scatter's words)

VERIFIED = os.environ.get("KELVIN_W65_VERIFY", "C:/Users/xu/AppData/Local/Temp/claude/s/736409161234/scratchpad/w65/"
                          "verify-assess-shape/home-erik/Kelvin/users/Erik/data/runs/20261225-021633-pulsed_odmr_tpi90")


def test_w024_seed_11_pulsed_odmr_replayed_has_no_line_centres():
    """W024 came back on harness seed 11: 'counter.contrast has two dips ... 6.29 ± 0.27 MHz apart ... FWHM 5.514 MHz
    and 6.99 MHz', next 'Use the lower line's centre (2.86655 ± 0.00019 GHz)', while counter.signal said 'two
    unresolved lines'. 6.29 MHz against 6.25 MHz of width is no resolution."""
    pytest.importorskip("h5py")
    from labharness import rundata
    if not os.path.isdir(VERIFIED):
        pytest.skip("the verifier's seed-11 run is not on this machine")
    rec = rundata.load(VERIFIED)
    a = analyze_run(rec.rows, rec.columns["axes"], rec.columns["measures"], dict(rec.meta))
    assert "lower line" not in a["next"] and "2.86655" not in told(a), told(a)
    assert a["headline"] is None, a["headline"]
    assert not any(s.get("lines") == 2 for s in a["series"]), told(a)
    assert "microwave power" in a["next"], a["next"]


def doublet_rows(seed, ratio, w=4e6, depth=0.1, counts=1e5, n=121):
    rng = np.random.default_rng(seed)
    f = np.linspace(2.85e9, 2.89e9, n)
    c = 1 - depth * (lorentz(f, 2.87e9 - ratio * w / 2, w) + lorentz(f, 2.87e9 + ratio * w / 2, w)) / 2
    ref = rng.poisson(counts * np.ones(n)).astype(float)
    sig = rng.poisson(counts * c).astype(float)
    return [{"i": i, "mw.frequency": float(x), "counter.signal": a, "counter.reference": b, "counter.contrast": a / b}
            for i, (x, a, b) in enumerate(zip(f, sig, ref))]


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("ratio", [0.5, 0.8, 1.0, 1.2, 1.5, 2.0])
def test_doublet_resolution_never_flips_on_a_hair(ratio, seed):
    """Two Lorentzians, gap/FWHM 0.5 to 2: centres only where the data resolve them (claims.resolved), signal and
    contrast always say the same, lines clearly apart are always two."""
    a = analyze_run(doublet_rows(seed, ratio), [FREQ], COUNTER, dict(DONE, protocol="cw"))
    lines = {s["y"]: s.get("lines") for s in a["series"] if s["kind"] in ("peak", "dip")}
    assert lines.get("counter.signal") == lines.get("counter.contrast"), (lines, told(a))
    if ratio <= 0.5:
        assert 2 not in lines.values(), told(a)
    if ratio >= 1.5:
        assert lines.get("counter.contrast") == 2, told(a)


@pytest.mark.parametrize("seed", range(12))
def test_w024_pulsed_odmr_seed_sweep_signal_and_contrast_agree(seed):
    """A power-broadened pulsed ODMR dip over twelve seeds: no 'lower line's centre' unless both readings resolve
    two lines, and never one reading's two dips beside the other's unresolved ones."""
    a = analyze_run(odmr(seed, 9e6, window=30e6, n=61, counts=3e4), [FREQ], COUNTER,
                    dict(DONE, protocol="pulsed_odmr"))
    lines = {s["y"]: s.get("lines") for s in a["series"] if s["kind"] in ("peak", "dip")}
    assert (lines.get("counter.signal") == 2) == (lines.get("counter.contrast") == 2), told(a)
    if "lower line" in a["next"]:
        assert all(v == 2 for v in lines.values()), told(a)


def test_agree_withdraws_a_doublet_its_sibling_calls_unresolved():
    """claims.agree: one verdict on two lines across a family (the run-level choke point)."""
    rows = doublet_rows(0, 2.0)
    a = analyze_run(rows, [FREQ], COUNTER, dict(DONE, protocol="pulsed_odmr"))
    series = [dict(s) for s in a["series"]]
    sig = next(s for s in series if s["y"] == "counter.signal")
    con = next(s for s in series if s["y"] == "counter.contrast")
    assert con.get("lines") == 2
    sig["unresolved"] = -0.2
    claims.agree(series, [["counter.contrast", "counter.signal", "counter.reference"]], rows,
                 FREQ, {"counter.contrast": ""}, "pulsed_odmr")
    assert con.get("lines") is None and con.get("no_headline") and "two unresolved lines" in con["summary"], con
    assert "π pulse" in con["misfit_next"]


def test_degenerate_power_law_is_never_claimed():
    """R = 100 - 3 ln T (a Kondo-like log): the power law's exponent comes out -0.003 ± 0.003, A 967 ± 891 against c
    -867 ± 891. Its 'r goes as a power of temperature (R² 0.9999)' was a headline where the base withdrew the fit."""
    t = np.linspace(2, 40, 60)
    a = run1(t, noisy(4, t, lambda v: 100 - 3 * np.log(v), 0.02), x="temperature", y="r", xu="K", yu="Ω",
             meta={"imported": ["k.csv"]}, kind="imported")
    said = told(a)
    assert "goes as a power" not in said and "exponent" not in said, said
    assert a["headline"] is None, a["headline"]


def test_degenerate_marks_an_insignificant_shape():
    assert claims._degenerate("power law", [("c", -867.0, 891.0), ("A", 967.0, 891.0), ("p", -0.0031, 0.0029)],
                              38.0, 40.0)
    assert not claims._degenerate("saturating", [("c", 1.0, 2.0), ("A", 3080.0, 5.0), ("x0", 48.5, 0.2)], 290.0, 300.0)
    assert claims._degenerate("exponential", [("final value", 1.0, 0.1), ("amplitude", 2.0, 0.1),
                                              ("1/e scale", 500.0, 10.0)], 5.0, 5.0)


def test_rise_decay_key_result_is_its_decay_time():
    """Kenji's import of pp_GaAs_2026-12-17.csv: 'key result: y0 (0 ± 40)e-9' for a 1.14 mm decay. The rise-decay's
    first result, and the run's headline, is tau."""
    xs, ys = table(PERSONAS + "/kenji-b/olddata/pp_GaAs_2026-12-17.csv", "stage_mm", "X_scan1")
    a = run1(xs, ys, x="stage", y="x_scan1", xu="mm", meta={"imported": ["pp.csv"]}, kind="imported")
    s = lead(a)
    assert "rises, then decays" in s["summary"], s["summary"]
    assert s["results"][0]["name"] == "tau", s["results"]
    assert a["headline"] is None or a["headline"]["result"] == "tau", a["headline"]


def test_accept_clears_only_what_it_contradicts_about_its_own_curve():
    """Accepting sigB's fit cleared sigA's 'a possible peak' and lockin.Y's 'no signal' too."""
    out = claims.accepted({"series": [{"y": "sigB", "kind": "relaxation", "accepted": True},
                                      {"y": "sigA", "kind": "flat"}],
                           "issues": ["sigA: a possible peak at delay = 4.2 ps (4.1σ): average longer",
                                      "lockin.Y shows no signal above the noise",
                                      "sigB: a possible peak at delay = 1 ps (5σ)",
                                      "no measured column shows a signal above the noise"],
                           "assessment": "sigB shows no signal above the noise. sigA: a possible peak at delay = 4.2 "
                                         "ps.", "accepted_said": {"assessment": "Accepted: tau 2.0 ps."}})
    assert out["issues"] == ["sigA: a possible peak at delay = 4.2 ps (4.1σ): average longer",
                             "lockin.Y shows no signal above the noise"], out["issues"]
    assert out["assessment"] == "Accepted: tau 2.0 ps. sigA: a possible peak at delay = 4.2 ps.", out["assessment"]


def test_flat_topped_gate_peak_gets_no_microwave_advice():
    """Two overlapping Lorentzians in gate voltage: 'a flat-bottomed peak ... one power-broadened', next 'Lower the
    microwave power (or lengthen the π pulse)'. A peak is flat-topped; a gate sweep has no microwave."""
    v = np.linspace(0, 3, 121)
    y = noisy(1, v, lambda u: 0.05 + 2 * (lorentz(u, 1.4, 0.5) + lorentz(u, 1.65, 0.5)), 0.005)
    out = analyze_curve(v.tolist(), y.tolist(), "smu.V", "lockin.X", "V", "V")
    said = out["summary"] + " " + (out.get("misfit_next") or "")
    assert "microwave" not in said and "π pulse" not in said and "flat-bottomed peak" not in said, said
    a = run1(v, y)
    assert "microwave" not in a["next"] and "π pulse" not in a["next"], a["next"]


def test_cw_odmr_advice_has_no_pi_pulse():
    a = analyze_run(odmr(0, 3.5e6), [FREQ], COUNTER, dict(DONE, protocol="cw"))
    if "microwave power" in a["next"]:
        assert "π pulse" not in a["next"], a["next"]


def test_weak_slope_words_and_no_linear_fit_or_headline():
    """'The scatter is most of it' of a 22σ Hall slope at R² 0.72; the report's 'lockin.Y linear fit' caption and its
    key result 'slope 2.09 ± 0.09 µV/T' beside a 'weak' series."""
    from labharness.reports.chart import Table, not_a_headline
    b = np.linspace(-1, 1, 201)
    a = run1(b, noisy(9, b, lambda u: 2.1e-6 * u, 0.7e-6), x="b", y="vxy", xu="T", meta={"imported": ["h.csv"]},
             kind="imported")
    s = lead(a)
    if s["kind"] == "weak":
        r2 = float(re.search(r"R² ([\d.]+)", s["summary"]).group(1))
        assert ("most of it" in s["summary"]) == (r2 < 0.5), s["summary"]
        assert s.get("fit") is None and a["headline"] is None, s
    assert not_a_headline(Table(["Quantity", "Value"], [["slope", "2.09 ± 0.09 µV/T"]], "vxy vs b (weak)"))


def test_withdrawn_model_does_not_say_its_reason_twice():
    """'a line doesn't describe the shape (it leaves 24.7 times the noise); no simple law tried ... the best, a line,
    it leaves 24.7 times the noise' (Prof. Adeyemi's gate check): the reason once."""
    v = np.linspace(0, 1.5, 16)
    a = run1(v, 10e-6 * lorentz(v, 1.5, 1.0) + np.random.default_rng(3).normal(0, 3e-8, 16))
    flag = lead(a)["flags"][0]
    assert "doesn't describe the shape" in flag and flag.count("times the noise") == 1, flag
