"""Honest fits (0.3.64, round 7): fit_run states its results only as well as the data support them.

Scenario tests first, one per round-6 item, each replaying the persona's call (Priya, Ngozi, Elena, Erik); then the
truth corpus: synthetic data with known truth (a resonator power sweep with rising noise, a cable delay and phase
wraps; bare names that are columns; Arrhenius on °C data; sigma too large; a model that misses; a 20 dB resonance),
asserting the contract's invariants over every case."""
import math
import re

import pytest

np = pytest.importorskip("numpy")

from labharness import ScriptedApprover, datatools, fitting  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402

FR, QL = 4e9, 6000.0
QC = 9000.0                       # so Qi = 1/(1/QL - 1/QC) = 18000, |S21(fr)| = QL/QC on a line of 0 dB
LINE_DB = -6.0


@pytest.fixture
def rt(tmp_path):
    pytest.importorskip("h5py")
    return LabRuntime(build_virtual_lab(seed=7), ScriptedApprover([True] * 50), tmp_path / "data")


def ran(rt, plan):
    out = rt.run(plan)
    m = re.search(r"run (\S+) (done|aborted)", out)
    assert m, out
    return m.group(1)


def transmission(f, ql=QL, qc=QC, tau=40e-9, line_db=LINE_DB):
    a = 10 ** (line_db / 20) * ql / qc
    return a * np.exp(1j * (0.3 - 2 * math.pi * (f - FR) * tau)) / (1 + 2j * ql * (f / FR - 1))


def values(result):
    return {p["name"]: p for p in result["params"]}


def derived(result):
    return {d["name"].split(" ")[0]: d for d in result["derived"]}


QUICK = ("plan: res_s21_quick\nsetup: {vna.f_center: 4.0e9, vna.f_span: 20e6, vna.points: 801, vna.ifbw: 1000, "
         "vna.power: -40, vna.rf: on}\nmeasure: [vna.S21, vna.S21_phase]\nafter: {vna.rf: off}\n")
SWEEP = ("plan: res_power_sweep_avg\nsetup: {vna.f_center: 4.0e9, vna.f_span: 5e6, vna.points: 801, vna.ifbw: 1000, "
         "vna.averages: 10, vna.rf: on}\nsweep: {vna.power: {values: [-80, -40, 0]}}\nmeasure: [vna.S21, "
         "vna.S21_phase]\nafter: {vna.rf: off, vna.power: -90}\n")

# ------------------------------------------------------------------ scenarios


def test_w027_priya_an_impossible_qc_and_a_gain_are_never_printed(rt):
    """W027 (Priya): fix line_dB -40 on a peak at -14 dB gave 'Qc = 376.8 ± 4.4' beside Ql 7114 and an insertion
    loss of -25.5 dB (a gain) as results. None of them is printed now; one line says why and what to check."""
    run = ran(rt, QUICK)
    _, text = datatools.fit_run(rt, run, "transmission_resonator", y="vna.S21", phase="vna.S21_phase",
                                fix={"line_dB": -40}, keep=False)
    assert "Qc (coupling" not in text and "insertion loss at resonance =" not in text, text
    assert "Qi (internal) =" not in text, text
    assert "no Qi, Qc or insertion loss: a passive resonator can't give these" in text and "check line_dB" in text


def test_w028_f019_priya_a_resonance_is_never_noise_and_a_noisy_phase_falls_back_to_the_magnitude():
    """W028, F019 (Priya): the complex fit of a row with a 20 dB peak said 'not significant ... the parameters
    describe noise' and 7 of 13 rows FAILED on their phase with no fallback. A phase too noisy to follow now gives the
    |S21| fit, said; a resonance is never called noise."""
    f = np.linspace(FR - 8 * FR / QL, FR + 8 * FR / QL, 801)
    rng = np.random.default_rng(3)
    z = np.abs(transmission(f)) * 10 ** (rng.normal(0, 0.3, f.size) / 20) * np.exp(1j * rng.uniform(-math.pi,
                                                                                                    math.pi, f.size))
    r = fitting.fit(fitting.s21_model("transmission_resonator", True), f, z, x_unit="Hz", fix={"line_dB": LINE_DB})
    text = "\n".join(fitting.fit_text(r))
    assert "describe noise" not in text and not r.get("failed"), text
    assert "fitted on |S21| alone: the complex fit failed" in text, text
    assert abs(values(r)["Ql"]["value"] - QL) < 3 * values(r)["Ql"]["error"], text


def test_w029_f020_priya_each_row_says_the_methods_spread_and_widens_its_errors(rt):
    """W029, F020 (Priya): each_row quoted Qi to ~1 % while the method alone (complex, |S21|, half-power) moved it
    ~20 %, and the row's line kept no warning of it. Each row now gives the methods' Ql side by side under its line,
    and its ± covers their spread."""
    run = ran(rt, SWEEP)
    _, text = datatools.fit_run(rt, run, "transmission_resonator", y="vna.S21", phase="vna.S21_phase",
                                each_row=True, fix={"line_dB": -8}, keep=False)
    rows = text.split("\n  vna.power = ")[1:]
    assert len(rows) == 3, text
    spread = [b for b in rows if "warning: Ql by method: complex" in b]
    assert spread, text
    for block in spread:
        ql = re.search(r"Ql = (\d+) ± (\d+)", block)
        methods = [float(v) for v in re.findall(r"(?:complex|\|S21\| alone|half-power) (\d+(?:\.\d+)?) ±",
                                                 block.split("Ql by method:", 1)[1].split("\n", 1)[0])]
        assert float(ql.group(2)) >= (max(methods) - min(methods)) / 2, block


def test_w032_priya_a_noisy_magnitude_fit_gives_no_qi_from_a_lifted_peak():
    """W032 (Priya): 4.8 dB rms noise per point, |S21| alone, gave 'Qi = (2.43 ± 0.33)e4 ... n = 0.401' with no
    warning. Noise that large lifts |S21|, so the peak's height and Qi, Qc from it read high: none of them, said."""
    f = np.linspace(FR - 8 * FR / QL, FR + 8 * FR / QL, 801)
    z = np.abs(transmission(f)) * 10 ** (np.random.default_rng(1).normal(0, 4.8, f.size) / 20)
    r = fitting.fit(fitting.s21_model("transmission_resonator", False), f, z, x_unit="Hz", fix={"line_dB": LINE_DB})
    text = "\n".join(fitting.fit_text(r))
    assert "Qi (internal) =" not in text and "no Qi, Qc or insertion loss: the points scatter" in text, text
    assert abs(values(r)["Ql"]["value"] - QL) < 3 * values(r)["Ql"]["error"]


def test_w050_ngozi_ea_is_in_ev_never_the_x_columns_unit():
    """W050 (Ngozi): 'A*exp(Ea/(8.617333262e-5*(x+273.15)))' on T in °C gave 'Ea = 0.15008 ± 0.00012 °C'. The number
    is kB in eV/K and x + 273.15 a temperature in K: Ea is in eV. A number whose unit can't be told gives no unit."""
    t = np.linspace(20, 150, 36)
    y = 2.47 * np.exp(0.15 / (fitting.KB_EV * (t + 273.15)))
    for model, unit in (("A*exp(Ea/(8.617333262e-5*(x+273.15)))", "eV"), ("A*exp(Ea/(kB_eV*(x+273.15)))", "eV"),
                        ("A*exp(Ea/(8.6e-5*(x+273.15)))", "")):
        r = fitting.fit(fitting.expression_model(model), t, y * (1 + 1e-3 * np.sin(t)), start={"A": 3, "Ea": 0.1},
                        x_unit="°C", y_unit="kΩ")
        assert values(r)["Ea"]["unit"] == unit, (model, r["params"])
        assert values(r)["Ea"]["unit"] != "°C"


def test_ngozi_the_arrhenius_model_gives_ea_in_ev_on_celsius_data(rt, tmp_path):
    """Ngozi: a real Arrhenius model, Ea in eV, its T offset for °C data its own."""
    t = np.linspace(20, 150, 36)
    path = tmp_path / "jena.csv"
    r_kohm = 2.47 * np.exp(0.15 / (fitting.KB_EV * (t + 273.15))) * (1 + 0.002 * np.sin(3 * t))
    path.write_text("temperature (°C),R (kOhm)\n" + "\n".join("%.3f,%.6g" % p for p in zip(t, r_kohm)) + "\n",
                    encoding="utf-8")
    out = rt.import_data(str(path))
    run = re.search(r" as run (\S+): ", out).group(1)
    _, text = datatools.fit_run(rt, run, "arrhenius", x="temperature", y="r", keep=False)
    m = re.search(r"Ea = (-?\d+\.\d+) ± (\d+\.\d+) eV", text)
    assert m and abs(abs(float(m.group(1))) - 0.15) < 0.002, text
    assert "T = x + 273.15 K (x in °C)" in text, text
    from labharness import workbench   # the Analysis pane's own expression: never the x column's unit either
    for model, unit in (("A*exp(Ea/(8.617333262e-5*(x+273.15)))", "eV"), ("A*exp(Ea/(8.6e-5*(x+273.15)))", "")):
        pane = workbench.compute(rt, {"runs": [run], "x": "temperature", "y": "r",
                                      "fit": {"model": model, "start": {"A": 3, "Ea": 0.1}}})
        ea = next(p for p in pane["curves"][0]["fit"]["params"] if p["name"] == "Ea")
        assert ea["unit"] == unit, (model, ea)


def test_f002_elena_a_bare_name_that_is_a_column_is_fitted_and_said(rt):
    """F002 (Elena): a parameter t in 'Rc + A*w**2/((x - V0)**2 + w**2) + t*(x - V0)' was silently read as the run's
    time column, biasing V0. A bare name is always a parameter now, said in one line; col("t") reads the column."""
    run = ran(rt, "plan: iv\nsweep:\n  smu.V: {from: 0, to: 1, step: 0.05}\nmeasure: [smu.I]\n")
    _, text = datatools.fit_run(rt, run, "a + b*x + t*x", x="smu.V", y="smu.I", keep=False)
    assert re.search(r"^  t = ", text, re.M), text
    assert 't is fitted as a parameter, not read as the run\'s column (write col("t") for the column)' in text
    with pytest.raises(fitting.FitError, match=r"unmatched '\)' at position 33"):
        fitting.expression_model("Rc + A*w**2/((x - V0)**2 + w**2))")


def test_elena_a_weighted_fit_gives_its_p_value_and_normalised_residuals_and_cuts_both_ways():
    """Elena: goodness of fit cuts both ways: a p-value, a low-chi² warning (sigma too large) and normalised
    residuals; a misfit's errors scaled by √(reduced chi²), said."""
    rng = np.random.default_rng(2)
    x = np.linspace(0, 10, 101)
    y = 1 + 0.5 * x + rng.normal(0, 0.1, x.size)
    good = fitting.fit(fitting.MODELS["linear"](), x, y, 0.1)
    text = "\n".join(fitting.fit_text(good))
    assert re.search(r"reduced \S+, p = \S+\), weighted", text) and "normalised residuals rms" in text, text
    big = "\n".join(fitting.fit_text(fitting.fit(fitting.MODELS["linear"](), x, y, 1.0)))
    assert "the sigma given are larger than the scatter" in big, big
    bent = fitting.fit(fitting.MODELS["linear"](), x, y + 0.2 * (x - 5) ** 2, 0.1)
    said = "\n".join(bent["warnings"])
    assert "so the errors above are scaled by √(reduced chi-squared)" in said, said
    plain = fitting.fit(fitting.MODELS["linear"](), x, y + 0.2 * (x - 5) ** 2, 0.1 * math.sqrt(bent["chi2_red"]))
    assert values(bent)["b"]["error"] == pytest.approx(values(plain)["b"]["error"], rel=0.05)


def test_erik_a_rabi_fit_is_damped_by_default_and_names_pi_times_only_for_a_rabi_or_unknown():
    """Erik: rabi fits a damped cosine (its tau fitted), and a π time only where the experiment is a Rabi or isn't
    known: a time series' pick-up oscillation got one (0.3.64 review)."""
    t = np.linspace(0, 1.5e-6, 61)
    y = 0.5 + 0.2 * np.exp(-t / 0.8e-6) * np.cos(2 * math.pi * 3e6 * t) + \
        np.random.default_rng(4).normal(0, 0.005, t.size)
    m = fitting.MODELS[fitting.ALIASES["rabi"]]()
    for kind, pi in (("rabi", True), ("", True), ("written_sequence", True), ("time_series", False),
                     ("pump_probe", False)):
        r = fitting.fit(m, t, y, x_unit="s", kind=kind)
        assert not values(r)["tau"]["held"] and abs(values(r)["tau"]["value"] - 0.8e-6) < 0.2e-6
        assert any(d["name"].startswith("π time") for d in r["derived"]) == pi, (kind, r["derived"])


def test_review_the_analysis_panes_fit_of_a_ramsey_run_names_no_pi_time(rt):
    """0.3.64 review (high): the Analysis pane named an oscillation's numbers from the model word alone, so its own
    menu's damped_cosine gave a Ramsey run "π time for Rabi", which keep stored and analyze then headlined."""
    from labharness import workbench
    run = ran(rt, "plan: ramsey\nsetup: { laser.emission: on, laser.shutter: open, laser.power: 2, mw.output: on, "
                  "mw.power: 0, mw.frequency: 2.866e9, pg.protocol: ramsey, pg.running: on }\nsweep: { pg.tau: "
                  "{from: 0, to: 1.5e-6, points: 61} }\nmeasure: [counter.contrast]\nafter: { pg.running: off }\n")
    spec = {"runs": [run], "x": "pg.tau", "y": "counter.contrast", "fit": {"model": "damped_cosine"}}
    names = [d["name"] for d in workbench.compute(rt, spec)["curves"][0]["fit"]["derived"]]
    assert not any("π" in n for n in names) and any(n.startswith("detuning") for n in names), names
    workbench.keep(rt, spec, name="pane_fringe")
    kept = next(k for k in fitting.stored(rt._run_dir(run)) if k["name"] == "pane_fringe")
    assert not any("π" in d["name"] for d in kept["derived"]), kept["derived"]
    spec["fit"] = {"model": "rabi"}   # the person's own word still gives one
    assert any("π time" in d["name"] for d in workbench.compute(rt, spec)["curves"][0]["fit"]["derived"])


def test_f019_each_row_fits_a_failed_row_again_from_the_cleanest_rows_fit(rt, monkeypatch):
    """F019 (Priya): each row started from its own guess alone, so a noisy row failed beside clean ones. A resonator's
    rows that fail, fall back or find no line are fitted again from the cleanest row's fit too, said once."""
    run = ran(rt, SWEEP)
    real = datatools._fit_points
    seeds = []

    def fit_points(rt, ask, *a):   # the -80 dBm row's own start misses: a seed from another row finds its line
        m, r, notes = real(rt, ask, *a)
        seeds.append(ask.seeds)
        if "-80" in a[2].label and not ask.seeds:
            r = dict(r, failed="stopped away from the line")
        return m, r, notes
    monkeypatch.setattr(datatools, "_fit_points", fit_points)
    _, text = datatools.fit_run(rt, run, "transmission_resonator", y="vna.S21", phase="vna.S21_phase",
                                each_row=True, fix={"line_dB": -8}, keep=False)
    assert len(seeds) == 4 and seeds[-1] and "Ql" in seeds[-1][0] and "FAILED" not in text, (seeds, text)
    assert "fitted again from the cleanest row's (vna.power = " in text, text


def test_w028_a_row_the_model_misses_is_never_called_not_significant():
    """W028 (Priya): a row whose fit lost a clear line read 'not significant (p = 1)' in each_row's line, beside the
    row's own warning that the model doesn't describe the points."""
    class M:
        must = ("Ql",)
    result = {"params": [{"name": "Ql", "value": 7000.0, "error": 50.0, "unit": ""}], "derived": [], "p_flat": 1.0,
              "misfit": "the points vary 9 times more than from one point to the next"}
    line = datatools._row_line(M(), result)
    assert line.startswith("the model misses these points (p = 1)") and "not significant" not in line, line
    assert datatools._row_line(M(), dict(result, misfit="")).startswith("not significant (p = 1)")


# ------------------------------------------------------------------ truth corpus

POWERS = [-80, -70, -60, -50, -40, -30, -20, -10]


def sweep_row(power, seed):
    """A power sweep's row: noise rising at low power, a cable delay, the phase in degrees wrapped to ±180."""
    f = np.linspace(FR - 6 * FR / QL, FR + 6 * FR / QL, 601)
    z = transmission(f)
    sigma = 0.002 * 10 ** ((-10 - power) / 40)
    rng = np.random.default_rng(seed)
    z = z + rng.normal(0, sigma * abs(z).max(), f.size) + 1j * rng.normal(0, sigma * abs(z).max(), f.size)
    if power <= -70:   # the lowest powers: a phase too noisy to follow
        z = np.abs(z) * np.exp(1j * rng.uniform(-math.pi, math.pi, f.size))
    deg = (np.degrees(np.angle(z)) + 180) % 360 - 180
    return f, np.abs(z) * np.exp(1j * np.radians(deg))


@pytest.mark.parametrize("seed", [1, 2])
@pytest.mark.parametrize("power", POWERS)
def test_corpus_every_power_sweep_row_fits_or_falls_back_and_never_states_an_impossible_q(power, seed):
    f, z = sweep_row(power, seed)
    r = fitting.fit(fitting.s21_model("transmission_resonator", True), f, z, x_unit="Hz", fix={"line_dB": LINE_DB})
    text = "\n".join(fitting.fit_text(r))
    assert not r.get("failed"), text
    if r["model"] == "transmission_resonator" and "alpha" not in values(r):
        assert "fitted on |S21| alone: the complex fit failed" in text
    v, d = values(r), derived(r)
    if "Qc" in d:
        assert d["Qc"]["value"] >= v["Ql"]["value"] and d["Qi"]["value"] >= v["Ql"]["value"], text
        assert d["insertion"]["value"] >= 0
    else:
        assert "no Qi, Qc or insertion loss" in text, text
    assert abs(v["Ql"]["value"] - QL) <= 4 * v["Ql"]["error"], text
    assert "describe noise" not in text


@pytest.mark.parametrize("ql_shape", [0.75, 1.0, 1.3])
def test_corpus_the_methods_spread_is_in_the_errors(ql_shape):
    """A line the model misses (two Lorentzians a linewidth apart): complex, |S21| and half-power disagree, and the
    ± covers the spread; a clean line says nothing of methods."""
    f = np.linspace(FR - 8 * FR / QL, FR + 8 * FR / QL, 801)
    z = transmission(f) + (transmission(f + ql_shape * FR / QL) * 0.6 if ql_shape != 1.0 else 0)
    z = z + np.random.default_rng(5).normal(0, 1e-4, f.size) * (1 + 1j)
    r = fitting.fit(fitting.s21_model("transmission_resonator", True), f, z, x_unit="Hz")
    if ql_shape == 1.0:
        assert "methods" not in r and not any("by method" in w for w in r["warnings"])
        return
    alone = fitting.fit(fitting.s21_model("transmission_resonator", False), f, np.abs(z), x_unit="Hz")
    qs = [values(r)["Ql"]["value"], values(alone)["Ql"]["value"]] + [m["Ql"] for m in r.get("methods") or []]
    assert values(r)["Ql"]["error"] >= (max(qs) - min(qs)) / 2 * 0.99, (qs, r["warnings"])


@pytest.mark.parametrize("columns,name", [(["t"], "t"), (["b", "smu.V"], "b"), (["i"], "i")])
def test_corpus_a_bare_name_is_a_parameter_and_said(columns, name):
    model = "a + %s*x" % name
    m = fitting.expression_model(model, columns)
    assert name in m.params and name not in m.columns
    assert any('col("%s")' % name in s for s in m.said)
    x = np.linspace(0, 1, 30)
    r = fitting.fit(m, x, 1 + 2 * x, extra={c: np.zeros(30) for c in m.columns})
    assert values(r)[name]["value"] == pytest.approx(2.0, abs=1e-6)
    assert any("fitted as a parameter" in n for n in r.get("notes") or [])


@pytest.mark.parametrize("ea,rising", [(0.05, True), (0.15, False), (0.5, True), (0.3, False)])
def test_corpus_arrhenius_on_celsius_data_gives_ea_in_ev(ea, rising):
    t = np.linspace(-20, 150, 40)
    kt = fitting.KB_EV * (t + 273.15)
    y = (np.exp(-ea / kt) if rising else np.exp(ea / kt)) * (1 + 0.003 * np.random.default_rng(6).normal(size=t.size))
    r = fitting.fit(fitting.MODELS["arrhenius"](), t, y, x_unit="°C", y_unit="Ω")
    e = values(r)["Ea"]
    assert e["unit"] == "eV" and not r.get("failed")
    assert abs(abs(e["value"]) - ea) <= max(3 * e["error"], 0.002 * ea), r["params"]


@pytest.mark.parametrize("factor", [3.0, 10.0, 30.0])
def test_corpus_sigma_too_large_warns(factor):
    x = np.linspace(0, 1, 200)
    y = 2 * x + np.random.default_rng(7).normal(0, 0.01, x.size)
    r = fitting.fit(fitting.MODELS["linear"](), x, y, 0.01 * factor)
    assert any("larger than the scatter" in w for w in r["warnings"]), r["warnings"]
    assert r["p_chi2"] > 0.999


@pytest.mark.parametrize("curve", [0.05, 0.2, 1.0])
def test_corpus_a_misfit_inflates_its_errors_and_says_so(curve):
    x = np.linspace(0, 10, 80)
    y = 1 + 0.5 * x + curve * (x - 5) ** 2 + np.random.default_rng(8).normal(0, 0.05, x.size)
    r = fitting.fit(fitting.MODELS["linear"](), x, y, 0.05)
    assert r["chi2_scaled"] and r["error_scale"] >= math.sqrt(r["chi2_red"]) * 0.99
    assert any("scaled by √(reduced chi-squared)" in w for w in r["warnings"]), r["warnings"]


@pytest.mark.parametrize("phase_noise", [0.0, 0.5, 3.0])
@pytest.mark.parametrize("db_noise", [0.2, 1.0, 2.5])
def test_corpus_a_20_db_resonance_is_never_not_significant(phase_noise, db_noise):
    f = np.linspace(FR - 10 * FR / QL, FR + 10 * FR / QL, 801)
    rng = np.random.default_rng(9)
    z = transmission(f, line_db=0.0)
    mag = np.abs(z) * 10 ** (rng.normal(0, db_noise, f.size) / 20)
    z = mag * np.exp(1j * (np.angle(z) + rng.normal(0, phase_noise, f.size)))
    for model, y in ((fitting.s21_model("transmission_resonator", True), z),
                     (fitting.s21_model("transmission_resonator", False), np.abs(z))):
        r = fitting.fit(model, f, y, x_unit="Hz")
        text = "\n".join(fitting.fit_text(r))
        assert "not significant" not in text and "describe noise" not in text, text


# ------------------------------------------------------------------ the verifier's follow-ups (0.3.64)

RAW = ("plan: res_power_sweep\nsetup: {vna.f_center: 4.0e9, vna.f_span: 5e6, vna.points: 801, vna.ifbw: 100, "
       "vna.rf: on}\nsweep: {vna.power: {values: [-30, -25]}}\nmeasure: [vna.S21, vna.S21_phase]\nafter: {vna.rf: off, "
       "vna.power: -90}\n")


def test_w029_the_cleanest_rows_say_the_methods_spread_too(rt):
    """W029 (verifier): the methods were judged against their ± after a misfit's scaling (14 times on the cleanest
    rows), so the 0 dBm row said nothing of them while its ± (703) was under their half-range (1117). Every row with a
    half-power width now gives the methods' line, and its Ql ± covers their half-range; fr is not widened."""
    run = ran(rt, SWEEP.replace("[-80, -40, 0]", "[-20, 0]"))
    _, text = datatools.fit_run(rt, run, "transmission_resonator", y="vna.S21", phase="vna.S21_phase",
                                each_row=True, fix={"line_dB": -8}, keep=False)
    rows = text.split("\n  vna.power = ")[1:]
    assert len(rows) == 2, text
    for block in rows:
        assert "Ql by method: complex" in block, block
        ql = float(re.search(r"Ql = (\d+) ± (\d+)", block).group(2))
        methods = [float(v) for v in re.findall(r"(?:complex|\|S21\| alone|half-power) (\d+(?:\.\d+)?) ±",
                                                 block.split("Ql by method:", 1)[1].split("\n", 1)[0])]
        assert len(methods) == 3 and ql >= (max(methods) - min(methods)) / 2, block


def test_review_the_methods_spread_widens_ql_and_what_follows_never_fr():
    f = np.linspace(FR - 8 * FR / QL, FR + 8 * FR / QL, 801)
    z = transmission(f) + transmission(f + 0.75 * FR / QL) * 0.6
    z = z + np.random.default_rng(5).normal(0, 1e-4, f.size) * (1 + 1j)
    model = fitting.s21_model("transmission_resonator", True)
    r = fitting.fit(model, f, z, x_unit="Hz", fix={"line_dB": LINE_DB})
    alone = fitting.fit(model, f, z, x_unit="Hz", fix={"line_dB": LINE_DB}, _alone=True)
    assert r.get("methods"), r["warnings"]
    assert values(r)["fr"]["error"] == pytest.approx(values(alone)["fr"]["error"], rel=1e-9)
    assert values(r)["Ql"]["error"] > 1.2 * values(alone)["Ql"]["error"]
    assert derived(r)["Qi"]["error"] > 1.2 * derived(alone)["Qi"]["error"]


def test_review_a_magnitude_fit_is_compared_with_the_runs_phase(rt):
    """Review: |S21| alone (no phase asked) had one method, so Qi went to a report at 4 % while the complex fit of
    the same sweep gave 20 % less. The run's own phase is fitted beside it, a second method."""
    run = ran(rt, RAW)
    _, text = datatools.fit_run(rt, run, "transmission_resonator", y="vna.S21", each_row=True, fix={"line_dB": -8},
                                keep=False)
    assert text.count("complex (the run's phase)") == 2, text


def test_review_a_magnitude_fit_with_nothing_to_compare_says_one_method():
    f = np.linspace(FR - 8 * FR / QL, FR + 8 * FR / QL, 61)   # under 5 points across the line: no half-power width
    z = transmission(f) + np.random.default_rng(2).normal(0, 1e-4, f.size) * (1 + 1j)
    model = fitting.s21_model("transmission_resonator", False)
    r = fitting.fit(model, f, np.abs(z), x_unit="Hz", fix={"line_dB": LINE_DB})
    assert any(w.startswith("one method only") for w in r["warnings"]), r["warnings"]
    crossed = fitting.fit(model, f, np.abs(z), x_unit="Hz", fix={"line_dB": LINE_DB}, cross=z)
    assert not any(w.startswith("one method only") for w in crossed["warnings"]), crossed["warnings"]


def test_review_a_notch_qc_below_ql_is_never_a_result():
    """Review: the notch's |Qc| (a parameter) stayed 'Qc = 2998.8 ± 1.2' beside 'no Qi, Qc or insertion loss'."""
    f = np.linspace(FR - 8 * FR / 5000, FR + 8 * FR / 5000, 801)
    z = fitting._notch(np, f, {"fr": FR, "Ql": 5000.0, "Qc": 3000.0, "phi": 0.0, "a": 1.0, "alpha": 0.0, "tau": 0.0})
    z = z + np.random.default_rng(1).normal(0, 1e-3, f.size) * (1 + 1j)
    r = fitting.fit(fitting.s21_model("resonator", True), f, z, x_unit="Hz")
    text = "\n".join(fitting.fit_text(r))
    assert not r.get("failed") and "no Qi, Qc or insertion loss" in text, text
    assert values(r)["Qc"]["error"] is None and re.search(r"^  Qc = \S+ \(not a result", text, re.M), text


def test_review_a_significant_excess_chi2_under_3_scales_the_errors():
    """Review: reduced chi² 2.46 at p = 8e-247 was silent and its errors 1.6 times too small."""
    x = np.linspace(0, 10, 2000)
    y = 1 + 0.5 * x + np.random.default_rng(2).normal(0, 1.6, x.size)
    r = fitting.fit(fitting.MODELS["linear"](), x, y, 1.0)
    plain = fitting.fit(fitting.MODELS["linear"](), x, y, 1.6)
    assert r["chi2_scaled"] and any("scaled by √(reduced chi-squared)" in w for w in r["warnings"]), r["warnings"]
    assert values(r)["a"]["error"] == pytest.approx(values(plain)["a"]["error"], rel=0.05)


def test_review_no_photon_note_without_a_photon_number():
    f = np.linspace(FR - 8 * FR / QL, FR + 8 * FR / QL, 801)
    z = np.abs(transmission(f)) * 10 ** (np.random.default_rng(1).normal(0, 4.8, f.size) / 20)
    fix = {"line_dB": LINE_DB, "power_dBm": -70, "attenuation_dB": 60}
    r = fitting.fit(fitting.s21_model("transmission_resonator", False), f, z, x_unit="Hz", fix=fix)
    assert not any(d["name"].startswith(fitting.PHOTONS) for d in r["derived"])
    assert fitting.PHOTON_ASSUMES not in (r.get("notes") or []), r.get("notes")
    gain = fitting.fit(fitting.s21_model("transmission_resonator", True), f, transmission(f), x_unit="Hz",
                       fix=dict(fix, line_dB=-40))
    assert any("a passive resonator can't give these" in w for w in gain["warnings"])
    assert fitting.PHOTON_ASSUMES not in (gain.get("notes") or []), gain.get("notes")


@pytest.mark.parametrize("model,unit", [("A*exp(Ea/(8.617333262e-5*(x+273)))", "eV"),
                                        ("A*exp(Ea/(8.617333262e-5*x))", ""),
                                        ('A*exp(Ea/(unit(8.617333262e-5, "eV/K")*(x+273.15)))', "eV")])
def test_review_arrhenius_forms_on_celsius_give_ev_or_no_unit(model, unit):
    t = np.linspace(20, 150, 36)
    y = 2.47 * np.exp(0.15 / (fitting.KB_EV * (t + 273.15))) * (1 + 1e-3 * np.sin(t))
    r = fitting.fit(fitting.expression_model(model), t, y, start={"A": 3, "Ea": 0.1}, x_unit="°C", y_unit="kΩ")
    assert values(r)["Ea"]["unit"] == unit and values(r)["A"]["unit"] == "kΩ", r["params"]


def test_review_a_scaled_time_says_no_unit_briefly_and_no_false_decay_warning():
    x = np.linspace(0, 5e-6, 100)
    y = 2 * np.exp(-x / 1e-6) + 0.1 + np.random.default_rng(1).normal(0, 0.01, x.size)
    r = fitting.fit(fitting.expression_model("a*exp(-x/(tau*1e-6)) + c"), x, y, start={"a": 1, "tau": 2, "c": 0},
                    x_unit="s")
    assert "no units: the number 1e-06 may carry one" in (r.get("notes") or []), r.get("notes")
    assert not any("Boltzmann" in n for n in r.get("notes") or [])
    assert not any("over 100 times the points' span" in w for w in r["warnings"]), r["warnings"]


def test_erik_a_pi_time_is_named_with_the_transition_it_drove(rt):
    """Erik: a π pulse is its transition's own; the π time is named (and kept) with the run's mw.frequency."""
    run = ran(rt, "plan: rabi_upper_line\nsetup: { laser.emission: on, laser.shutter: open, laser.power: 2, "
                  "mw.output: on, mw.power: 0, mw.frequency: 2.87225e9, pg.protocol: rabi, pg.running: on }\nsweep: { "
                  "pg.tau: {from: 0, to: 1.5e-6, points: 61} }\nmeasure: [counter.contrast]\nafter: { pg.running: "
                  "off }\n")
    _, text = datatools.fit_run(rt, run, "rabi", x="pg.tau", y="counter.contrast", keep=True)
    assert "π time for Rabi at mw.frequency = 2.87225 GHz (the fit's first turn) = " in text, text
    kept = [d["name"] for k in fitting.stored(rt._run_dir(run)) for d in k["derived"]]
    assert any(n.startswith("π time for Rabi at mw.frequency = 2.87225 GHz") for n in kept), kept
