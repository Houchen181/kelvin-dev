"""The field parts of 0.3.62 (W7): what Priya, Kenji and Lucas do every day, without hand-written code (round 3).

Each fact is decided in one place and these tests hold every path to it:
- which resonator model fits a trace, and what Qi, Qc and the photon number are: fitting.py (S21_MODELS, s21_model,
  s21_mismatch, photon_number, the models' knowns), for fit_run's single fit, its each_row and the Analysis pane;
- a run's power and attenuation for that photon number: datatools._drive_knowns (the measurement chain);
- repeats averaged with their standard error: datatools.average_points, for plot_runs and fit_run alike, over a
  repeated sweep, several runs or several columns;
- the simulated VNA: center and span as well as start and stop, and S21's phase from its complex data, the dB trace
  unchanged;
- SciPy in run_python: the packaging (pyproject's extras, the app's PyInstaller recipe) and the sandbox's preload.
"""
import math
import re
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("h5py")

from labharness import ScriptedApprover, datatools, fitting, guide  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402
from simlab.twins import VNATwin  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
F = np.linspace(4e9 - 4e6, 4e9 + 4e6, 801)


@pytest.fixture
def rt(tmp_path):
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")


def ran(out):
    m = re.search(r"run (\S+) done", out)
    assert m, out
    return m.group(1)


def param(result, name):
    return next(p for p in result["params"] if p["name"] == name)


def derived(result, start):
    return next((d for d in result["derived"] if d["name"].startswith(start)), None)


def inline(qi, qc, line_db=-20.0, alpha=0.7, tau=50e-9, noise=2e-4, seed=0):
    """A transmission resonator's complex S21 (fitting._inline) with complex noise: (S21, Ql)."""
    ql = 1 / (1 / qi + 1 / qc)
    a = 10 ** (line_db / 20)
    z = fitting._inline(np, F, {"fr": 4e9, "Ql": ql, "A": a * ql / qc, "alpha": alpha, "tau": tau})
    rng = np.random.default_rng(seed)
    return z + noise * a * (rng.normal(0, 1, F.size) + 1j * rng.normal(0, 1, F.size)), ql


def notch(qi, qc, phi=0.1, noise=1e-3, seed=0):
    ql = 1 / (1 / qi + math.cos(phi) / qc)
    z = fitting._notch(np, F, {"fr": 4e9, "Ql": ql, "Qc": qc, "phi": phi, "a": 0.3, "alpha": 0.4, "tau": 40e-9})
    rng = np.random.default_rng(seed)
    return z + noise * (rng.normal(0, 1, F.size) + 1j * rng.normal(0, 1, F.size))

# ------------------------------------------------------------------ the model registry: one place, every name


@pytest.mark.parametrize("name,key", [("resonator", "resonator"), ("notch", "resonator"), ("hanger", "resonator"),
                                      ("circle", "resonator"), ("transmission", "transmission_resonator"),
                                      ("inline", "transmission_resonator"),
                                      ("transmission_resonator", "transmission_resonator"), ("tls", "tls"),
                                      ("qi_vs_n", "tls"), ("saturation", "saturation"),
                                      ("power_saturation", "saturation")])
def test_every_name_and_alias_of_the_new_models_reaches_one_model(name, key):
    """The brief: both resonators reachable by name and alias (notch, hanger, inline, transmission); the analysis
    workstream's recipes find models in this registry by name, with their parameters' units and derived values."""
    assert fitting.ALIASES.get(name, name) == key and key in fitting.MODELS
    m = fitting.MODELS[key]()
    units = m.units("Hz", "")
    assert set(units) == set(m.params) and m.formula and m.derived is not None or key == "saturation"


@pytest.mark.parametrize("key", sorted(fitting.S21_MODELS))
@pytest.mark.parametrize("phase", [True, False])
def test_each_resonator_has_a_complex_model_and_one_on_its_magnitude(key, phase):
    m = fitting.s21_model(key, phase)
    assert m.name == key and m.complex is phase and set(fitting.DRIVE_KNOWNS) <= set(m.knowns)

# ------------------------------------------------------------------ the transmission resonator: Qi and Qc


@pytest.mark.parametrize("qi,qc", [(2e4, 1e4), (1e4, 3e4), (5e4, 5e4)])   # over-, under- and critically coupled
@pytest.mark.parametrize("phase", [True, False])
def test_a_transmission_resonator_with_known_qi_and_qc_gives_them_back_within_error(qi, qc, phase):
    z, ql = inline(qi, qc)
    y = z if phase else np.abs(z)
    r = fitting.fit(fitting.s21_model("transmission_resonator", phase), F, y, fix={"line_dB": -20.0}, x_unit="Hz")
    assert not r["failed"], fitting.fit_text(r)
    for name, true in (("Qi", qi), ("Qc", qc)):
        d = derived(r, name)
        assert d is not None and abs(d["value"] - true) <= max(4 * d["error"], 0.01 * true), (name, d)
    assert abs(param(r, "Ql")["value"] - ql) <= 4 * param(r, "Ql")["error"] + 1e-3 * ql
    if phase:   # the cable delay too
        assert abs(param(r, "tau")["value"] - 50e-9) < 4 * param(r, "tau")["error"] + 1e-10


def test_without_the_lines_transmission_a_transmission_fit_gives_ql_and_says_what_qi_needs_never_guessing():
    """Priya's fit_run note: 'Kelvin has no model of a transmission resonator's internal and coupling Q ... which
    need its transmission at resonance calibrated'. The model says what it needs and gives no Qi without it."""
    z, ql = inline(2e4, 1e4)
    r = fitting.fit(fitting.s21_model("transmission_resonator", True), F, z, x_unit="Hz")
    assert not r["failed"] and derived(r, "Qi") is None and derived(r, "Qc") is None
    text = "\n".join(fitting.fit_text(r))
    assert "need the line's |S21| without the resonator: give fix: {line_dB: ...}" in text, text
    assert abs(param(r, "Ql")["value"] - ql) < 0.01 * ql


def test_a_peak_above_the_lines_own_transmission_is_said_and_gives_no_qi():
    z, _ = inline(2e4, 1e4, line_db=-20.0)
    r = fitting.fit(fitting.s21_model("transmission_resonator", True), F, z, fix={"line_dB": -40.0}, x_unit="Hz")
    # (0.3.64 round 7, W027: no Qi = inf printed; none of Qi, Qc, the insertion loss, and why)
    assert derived(r, "Qi") is None and derived(r, "Qc") is None and any(
        "no Qi, Qc or insertion loss: a passive resonator can't give these" in w for w in r["warnings"]), r["warnings"]


def test_a_known_value_is_given_never_fitted():
    z, _ = inline(2e4, 1e4)
    with pytest.raises(fitting.FitError, match="line_dB is given, not fitted: give it with fix"):
        fitting.fit(fitting.s21_model("transmission_resonator", True), F, z, start={"line_dB": -20})
    with pytest.raises(fitting.FitError, match="given with fix, never fitted: line_dB"):
        fitting.fit(fitting.s21_model("transmission_resonator", True), F, z, fix={"Line_dB": -20})
    with pytest.raises(fitting.FitError, match="resonator has no parameter line_dB"):
        fitting.fit(fitting.s21_model("resonator", True), F, notch(2e4, 1e4), fix={"line_dB": -20})

# ------------------------------------------------------------------ notch against transmission, both ways


@pytest.mark.parametrize("key,shape", [("resonator", "notch"), ("resonator", "inline"),
                                       ("transmission_resonator", "notch"), ("transmission_resonator", "inline")])
def test_notch_and_transmission_on_complex_data_each_fits_its_own_and_fails_the_other(key, shape):
    """The class: a resonator model on the other's shape gives numbers that mean nothing (the notch fitted a
    transmission peak's complex S21 at R² 0.9998, Qi = 2 ± 4848), so it is FAILED, naming the right one."""
    z = notch(2e4, 1e4) if shape == "notch" else inline(2e4, 1e4)[0]
    right = (key == "resonator") == (shape == "notch")
    why = fitting.s21_mismatch(key, np.abs(z))
    assert (why is None) is right, why
    if not right:
        assert ("fit transmission_resonator" if key == "resonator" else "fit resonator") in why
    else:
        r = fitting.fit(fitting.s21_model(key, True), F, z, fix={"line_dB": -20.0} if shape == "inline" else None,
                        x_unit="Hz")
        assert not r["failed"] and abs(derived(r, "Qi")["value"] - 2e4) < 0.03 * 2e4, fitting.fit_text(r)


def test_noise_alone_is_neither_peak_nor_dip():
    rng = np.random.default_rng(3)
    assert fitting.peak_or_dip(1 + rng.normal(0, 0.01, 501)) == 0


@pytest.mark.parametrize("tilt_db", [-4.0, 4.0])
def test_a_shallow_notch_on_a_cables_tilted_line_is_a_dip_in_any_order(tilt_db):
    """0.3.62's review: a 1.6 dB notch (Qi 2e5, Qc 1e6) on a 4 dB tilt read as a peak from the median of both ends, so
    fit_run marked the notch FAILED "fit transmission_resonator", which the dip itself would have passed. The line's
    own level is a straight line in dB through both ends."""
    f = np.linspace(4e9 - 5e6, 4e9 + 5e6, 1001)
    qi, qc, phi = 2e5, 1e6, 0.2
    ql = 1 / (1 / qi + math.cos(phi) / qc)
    z = fitting._notch(np, f, {"fr": 4e9, "Ql": ql, "Qc": qc, "phi": phi, "a": 1.0, "alpha": 0.4, "tau": 40e-9})
    rng = np.random.default_rng(0)
    z = z * 10 ** (np.linspace(0, tilt_db, f.size) / 20) + 1e-3 * (rng.normal(0, 1, f.size) +
                                                                    1j * rng.normal(0, 1, f.size))
    assert fitting.peak_or_dip(np.abs(z)) == -1
    order = rng.permutation(f.size)   # a column's points, in whatever order they were measured
    assert fitting.peak_or_dip(np.abs(z)[order], f[order]) == -1
    assert fitting.s21_mismatch("resonator", np.abs(z), f) is None
    assert "fit resonator" in fitting.s21_mismatch("transmission_resonator", np.abs(z), f)
    peak = np.abs(inline(2e4, 1e4)[0]) * 10 ** (np.linspace(0, tilt_db, F.size) / 20)
    assert fitting.peak_or_dip(peak, F) == 1


def test_a_complex_fit_whose_model_misses_the_shape_says_so():
    """0.3.62's review: the runs test was skipped for complex residuals, so a transmission fit of the simulated VNA's
    S21 (a Lorentzian in dB joined to a resonator's phase) at R² 0.98, Ql 30% off, warned of nothing. A complex fit's
    residuals are tested in their real and imaginary parts; a right model's are not flagged."""
    z, ql = inline(2e4, 1e4)
    good = fitting.fit(fitting.s21_model("transmission_resonator", True), F, z, fix={"line_dB": -20}, x_unit="Hz")
    assert "runs_z" in good and not any("long stretches" in w for w in good["warnings"]), good["warnings"]
    lorentz_db = -20 - 6 / (1 + (2 * ql * (F / 4e9 - 1)) ** 2)   # a dip's depth in dB, the phase a peak's
    bent = 10 ** (lorentz_db / 20) * np.exp(1j * np.angle(z))
    r = fitting.fit(fitting.s21_model("transmission_resonator", True), F, bent, fix={"line_dB": -20}, x_unit="Hz")
    assert any("the model misses part of the shape" in w for w in r["warnings"]), fitting.fit_text(r)

# ------------------------------------------------------------------ the photon number


def test_the_photon_number_is_the_textbook_formula_and_the_same_for_both_resonators():
    ql, qc, fr = 6666.7, 1e4, 4e9
    p_in = 10 ** ((-40 - 70 - 30) / 10)
    assert fitting.photon_number(-40, 70, fr, ql, qc) == pytest.approx(
        2 * ql ** 2 * p_in / (qc * 1.054571817e-34 * (2 * math.pi * fr) ** 2))
    z, _ = inline(2e4, 1e4)
    knowns = {"power_dBm": -40, "attenuation_dB": 70}
    t = fitting.fit(fitting.s21_model("transmission_resonator", True), F, z, fix=dict(knowns, line_dB=-20),
                    x_unit="Hz")
    n = fitting.fit(fitting.s21_model("resonator", True), F, notch(2e4, 1e4, phi=0.0), fix=dict(knowns), x_unit="Hz")
    for r in (t, n):
        want = fitting.photon_number(-40, 70, param(r, "fr")["value"], param(r, "Ql")["value"],
                                     derived(r, "Qc")["value"])
        assert derived(r, "photon number")["value"] == pytest.approx(want, rel=1e-9)
        assert fitting.PHOTON_ASSUMES in r["notes"]
    assert derived(t, "photon number")["value"] == pytest.approx(derived(n, "photon number")["value"], rel=0.02)


@pytest.mark.parametrize("unit,scale", [("Hz", 1.0), ("MHz", 1e-6), ("GHz", 1e-9)])
def test_the_photon_number_takes_fr_in_its_own_unit_and_grows_tenfold_per_10_db(unit, scale):
    z, _ = inline(2e4, 1e4)
    got = []
    for p in (-50, -40):
        r = fitting.fit(fitting.s21_model("transmission_resonator", True), F * scale, z, x_unit=unit,
                        fix={"line_dB": -20, "power_dBm": p, "attenuation_dB": 70})
        got.append(derived(r, "photon number")["value"])
    assert got[1] == pytest.approx(10 * got[0], rel=1e-6) and got[1] == pytest.approx(1334, rel=0.02)


def test_a_resonance_whose_x_has_no_unit_gives_no_photon_number_and_no_hertz_guessed():
    """0.3.62's review: x in GHz without a unit was taken as Hz: "fr = 4.000 Hz", "linewidth 600 µHz" and 1.3e21
    photons (about 1334 in truth). Without a frequency's unit there is no photon number, and fr is in x's own."""
    z, _ = inline(2e4, 1e4)
    knowns = {"line_dB": -20, "power_dBm": -40, "attenuation_dB": 70}
    bare = fitting.fit(fitting.s21_model("transmission_resonator", True), F / 1e9, z, fix=knowns)
    assert derived(bare, "photon number") is None and param(bare, "fr")["unit"] == "" and \
        derived(bare, "linewidth")["unit"] == "", fitting.fit_text(bare)
    assert any(n.startswith("no photon number: x is in no unit") and "x_unit" in n for n in bare["notes"])
    ghz = fitting.fit(fitting.s21_model("transmission_resonator", True), F / 1e9, z, fix=knowns, x_unit="GHz")
    assert derived(ghz, "photon number")["value"] == pytest.approx(1334, rel=0.02)


def test_the_photon_numbers_name_and_assumptions_are_drawn_and_printed_as_they_read():
    """0.3.62's review: "photon number ⟨n⟩" read "photon number ?n?" on each_row's figure (the plot font has no ⟨⟩) and
    in every PDF report's kept-fit table (cp1252); ħ in its assumptions too."""
    from labharness import pictures
    from labharness.reports import pdf
    face = pictures._face(False)
    assert all(pictures._char(c, face) != "?" for c in fitting.PHOTONS), fitting.PHOTONS
    for text in (fitting.PHOTONS, fitting.PHOTON_ASSUMES):
        assert b"?" not in pdf.encode(text), pdf.encode(text)
    z, _ = inline(2e4, 1e4)
    r = fitting.fit(fitting.s21_model("transmission_resonator", True), F, z, x_unit="Hz",
                    fix={"line_dB": -20, "power_dBm": -40, "attenuation_dB": 70})
    assert derived(r, "photon number")["name"] == fitting.PHOTONS


def test_without_the_attenuation_there_is_no_photon_number_and_the_fit_says_how_to_give_it():
    r = fitting.fit(fitting.s21_model("resonator", True), F, notch(2e4, 1e4), fix={"power_dBm": -40}, x_unit="Hz")
    assert derived(r, "photon number") is None
    assert any(n.startswith("no photon number: the attenuation") and "attenuation_dB" in n for n in r["notes"])

# ------------------------------------------------------------------ Qi against n: the TLS model


def tls_qi(n, fd=4e-5, nc=100.0, qo=1e6, beta=0.5):
    return 1 / (fd / (1 + np.asarray(n) / nc) ** beta + 1 / qo)


def test_the_tls_model_gives_back_its_loss_and_critical_photon_number_from_a_synthetic_power_sweep():
    n = np.logspace(-2, 6, 12)
    rng = np.random.default_rng(5)
    qi = tls_qi(n) * (1 + rng.normal(0, 0.01, n.size))
    r = fitting.fit(fitting.MODELS["tls"](), n, qi, sigma=0.01 * tls_qi(n), fix={"fr": 4e9, "T": 0.02})
    assert not r["failed"] and r["weighted"], fitting.fit_text(r)
    for name, true in (("Fd", 4e-5), ("n_c", 100.0), ("Q_other", 1e6)):
        p = param(r, name)
        assert abs(p["value"] - true) <= 4 * p["error"], (name, p)
    assert param(r, "beta")["held"] and derived(r, "F·δ⁰_TLS")["value"] == pytest.approx(
        param(r, "Fd")["value"] / math.tanh(6.62607015e-34 * 4e9 / (2 * 1.380649e-23 * 0.02)))
    flat = fitting.fit(fitting.MODELS["tls"](), n, 2e4 * (1 + rng.normal(0, 0.01, n.size)))
    assert flat["failed"] or flat.get("p_flat", 0) > fitting.SIGNIFICANT, fitting.fit_text(flat)


def test_the_tls_fit_says_what_fd_includes_until_fr_and_t_are_given():
    n = np.logspace(-2, 6, 12)
    r = fitting.fit(fitting.MODELS["tls"](), n, tls_qi(n))
    assert any("Fd is F·δ⁰_TLS·tanh" in n_ for n_ in r["notes"]) and derived(r, "F·δ⁰_TLS") is None

# ------------------------------------------------------------------ the saturation model


def test_a_saturation_curve_gives_back_its_saturation_level_and_power():
    p = np.linspace(0, 50, 60)
    rng = np.random.default_rng(2)
    y = 1000 * p / (p + 8) + 2 * p + 30 + rng.normal(0, 5, p.size)
    r = fitting.fit(fitting.MODELS["saturation"](), p, y, sigma=5.0, x_unit="mW", y_unit="Hz")
    assert not r["failed"], fitting.fit_text(r)
    for name, true in (("I_sat", 1000), ("P_sat", 8), ("b", 2), ("c", 30)):
        assert abs(param(r, name)["value"] - true) <= 4 * param(r, name)["error"], (name, param(r, name))
    assert param(r, "P_sat")["unit"] == "mW" and param(r, "b")["unit"] == "Hz/mW"

# ------------------------------------------------------------------ the simulated VNA


def test_the_simulated_vna_sets_its_sweep_by_center_and_span_and_reads_them_back(rt):
    """F125, Priya: 'describe_instrument vna lists f_start, f_stop, points, ifbw, averages, power, rf, S21 (dB,
    read-only)': no center/span, no phase."""
    lab = rt.gate.lab
    out = rt.run("plan: cs\nsetup: {vna.f_center: 4.001e9, vna.f_span: 2e6, vna.points: 101, vna.rf: on, "
                 "vna.power: -20}\nmeasure: [vna.S21]")
    row = datatools.Source(rt, ran(out)).rows()[0]
    assert row["vna.S21.axis"] == pytest.approx([4.000e9, 4.002e9])
    assert lab.read("vna", "f_center") == pytest.approx(4.001e9) and lab.read("vna", "f_span") == pytest.approx(2e6)
    lab.instrument("vna").write("f_start", 3.99e9)   # start and stop move them too
    assert lab.read("vna", "f_center") == pytest.approx(3.996e9) and lab.read("vna", "f_span") == pytest.approx(1.2e7)
    described = rt.describe("vna")   # what describe_instrument answers
    for name in ("f_center", "f_span", "S21_phase"):
        assert name in lab.instrument("vna").card.params and re.search(r"^\s*%s\s" % name, described, re.M), described
    assert re.search(r"^\s*S21_phase\s+measure\s+deg", described, re.M), described


def test_the_vnas_db_trace_is_as_before_and_its_phase_is_the_same_sweeps(tmp_path):
    """The dB reading the tests and personas know is unchanged when the phase is read beside it (one sweep, its time
    once), and the phase is a transmission resonator's through resonance with the cable delay."""
    plan = ("plan: p\nsetup: {vna.f_center: 4e9, vna.f_span: 8e6, vna.points: 401, vna.ifbw: 100, vna.averages: 10, "
            "vna.rf: on, vna.power: -10}\nmeasure: [%s]")
    alone = LabRuntime(build_virtual_lab(seed=7), ScriptedApprover([True] * 9), tmp_path / "a")
    both = LabRuntime(build_virtual_lab(seed=7), ScriptedApprover([True] * 9), tmp_path / "b")
    said_a, said_b = alone.run(plan % "vna.S21"), both.run(plan % "vna.S21, vna.S21_phase")
    a, b = datatools.Source(alone, ran(said_a)), datatools.Source(both, ran(said_b))
    assert np.array_equal(a.trace("vna.S21", 0)[1], b.trace("vna.S21", 0)[1])
    took = [float(re.search(r"done: 1 points?, ([\d.]+) s", s).group(1)) for s in (said_a, said_b)]
    assert took[0] == took[1] < 60, took   # 401 points at 100 Hz, 10 averages (40 s): one sweep, never two
    f, ph, xu, pu, _ = b.trace("vna.S21_phase", 0)
    assert (xu, pu) == ("Hz", "deg") and ph.size == 401 and np.all(np.abs(ph) <= 180)
    unwrapped = np.unwrap(np.deg2rad(ph)) + 2 * math.pi * f * VNATwin.DELAY   # the cable delay taken out
    turn = unwrapped[:50].mean() - unwrapped[-50:].mean()   # the resonance turns the phase by nearly π
    assert 0.8 * math.pi < turn < 1.05 * math.pi, turn


def test_a_transmission_fit_on_the_simulated_vnas_complex_s21_gives_its_resonance(rt):
    rt.measurement_chain("", {"excitation": {"source": "vna.power", "attenuation_dB": 70}}, by="agent")
    out = rt.run("plan: c\nsetup: {vna.f_center: 4e9, vna.f_span: 4e6, vna.points: 401, vna.ifbw: 100, "
                 "vna.averages: 10, vna.rf: on, vna.power: -20}\nmeasure: [vna.S21, vna.S21_phase]")
    _, text = datatools.fit_run(rt, ran(out), "inline", y="vna.S21", phase="vna.S21_phase", fix={"line_dB": -10},
                                keep=False)
    assert "FAILED" not in text and "no phase given" not in text, text
    assert abs(float(re.search(r"fr = ([\d.]+)", text).group(1)) - 4.0) < 1e-4, text
    for said in ("Qi (internal) = ", "Qc (coupling, both ports) = ", "photon number n = ",
                 "power_dBm = -20 dBm (given)", "attenuation_dB = 70 dB (given)",
                 "note: attenuation_dB: the device's measurement chain"):
        assert said in text, (said, text)

def test_a_kept_fits_given_values_and_what_its_photon_number_assumes_go_with_it_everywhere(rt):
    """0.3.62's review: a kept fit's table in every report, and an accepted fit's results in the catalog and digest,
    listed Qi, Qc and n without the line_dB, power and attenuation given for them, or what n assumes."""
    from labharness.reports.collect import kept_table
    rt.measurement_chain("", {"excitation": {"source": "vna.power", "attenuation_dB": 70}}, by="agent")
    run = ran(rt.run("plan: c\nsetup: {vna.f_center: 4e9, vna.f_span: 4e6, vna.points: 201, vna.rf: on, "
                     "vna.power: -20}\nmeasure: [vna.S21, vna.S21_phase]"))
    _, text = datatools.fit_run(rt, run, "transmission", y="vna.S21", phase="vna.S21_phase", fix={"line_dB": -10},
                                name="t")
    (kept,) = fitting.stored(datatools.Source(rt, run).folder, with_data=True)
    rows = [list(r) for r in kept_table(kept).rows]
    shown = {r[0]: r[1] for r in rows}
    for name, value, unit in (("line_dB", -10, "dB"), ("power_dBm", -20, "dBm"), ("attenuation_dB", 70, "dB")):
        number, said, given = shown[name].split(" ")
        assert float(number) == value and (said, given) == (unit, "(given)"), (name, rows)
    assert ["note", fitting.PHOTON_ASSUMES] in rows, rows
    series = LabRuntime._fit_as_series(kept, fitting)
    named = {r["name"]: r for r in series["results"]}
    assert named["line_dB (given)"]["num"] == -10 and named["attenuation_dB (given)"]["unit"] == "dB", named
    rt.analyze(run, model="transmission_resonator", accept=True)   # the run's result now: what reports headline
    analysis = datatools.Source(rt, run).rec.analysis
    assert any(r["name"] == "line_dB (given)" for s in analysis["series"] for r in s.get("results") or []), analysis


# ------------------------------------------------------------------ a power sweep: every row, Qi against n


def physical_vna(monkeypatch, line_db=-10.0, qc=2e4, att=70.0):
    """The twin made a physical transmission resonator whose internal Q follows the TLS model with its photon number
    (which depends on Ql, so solved for): what a real power sweep shows, and the toy twin's fixed linewidth doesn't."""
    def sweep(self):
        n_pts = self.state["points"]
        f = np.linspace(self.state["f_start"], self.state["f_stop"], n_pts)
        qi = 2e4
        for _ in range(60):
            ql = 1 / (1 / qi + 1 / qc)
            n = fitting.photon_number(self.state["power"], att, 4e9, ql, qc)
            qi = float(tls_qi(n))
        ql = 1 / (1 / qi + 1 / qc)
        a = 10 ** (line_db / 20)
        z = fitting._inline(np, f, {"fr": 4e9, "Ql": ql, "A": a * ql / qc, "alpha": 0.3, "tau": 50e-9})
        noise = 2e-5 * a
        z = z + noise * np.array([complex(self.world.noise(1), self.world.noise(1)) for _ in range(n_pts)])
        return z

    def measure_s21(self):
        self._z = sweep(self)
        return list(20 * np.log10(np.abs(self._z)))

    def measure_phase(self):
        z = getattr(self, "_z", None)
        if z is None or len(z) != self.state["points"]:
            z = sweep(self)
        self._z = None
        return [v for c in z for v in (c.real, c.imag)]
    monkeypatch.setattr(VNATwin, "measure_S21", measure_s21)
    monkeypatch.setattr(VNATwin, "measure_S21_phase", measure_phase)


def test_a_power_sweep_fits_every_row_and_gives_qi_against_n_with_its_tls_fit(rt, monkeypatch):
    """F011, Priya: 'Kelvin has no model of a transmission resonator's internal and coupling Q ... nor of its photon
    number'; she wrote the photon number and Qi herself in run_python. Now one fit_run does the power sweep."""
    physical_vna(monkeypatch)
    rt.measurement_chain("", {"excitation": {"source": "vna.power", "attenuation_dB": 70}}, by="agent")
    out = rt.run("plan: ps\nsetup: {vna.f_center: 4e9, vna.f_span: 4e6, vna.points: 401, vna.rf: on}\n"
                 "sweep:\n  vna.power: {values: [-90, -80, -70, -60, -50, -40, -30, -20, -10]}\n"
                 "measure: [vna.S21, vna.S21_phase]")
    run = ran(out)
    png, text = datatools.fit_run(rt, run, "transmission", y="vna.S21", phase="vna.S21_phase",
                                  fix={"line_dB": -10}, each_row=True, name="res")
    assert png and text.startswith("%s: transmission fitted to each of its 9 traces" % run), text
    assert text.count("photon number n = ") == 9 and "FAILED" not in text, text
    assert "tls fit (1 / (Fd / (1 + x/n_c)^beta + 1/Q_other))" in text and "Qi vs photon number" in text, text
    kept = {f["name"]: f for f in fitting.stored(datatools.Source(rt, run).folder)}
    assert "res @ vna.power = -90 dBm" in kept and "res Qi vs n" in kept, sorted(kept)
    tls = kept["res Qi vs n"]
    values = dict(zip(tls["params"], tls["values"]))
    errors = dict(zip(tls["params"], tls["errors"]))
    assert abs(values["Fd"] - 4e-5) <= 4 * errors["Fd"] + 1e-6 and abs(values["n_c"] - 100) <= 4 * errors["n_c"] + 5


def test_each_rows_tls_fit_takes_fr_from_the_rows_and_t_from_fix_as_its_note_asks(rt, monkeypatch):
    """0.3.62's review: the tls fit said "give fix: {fr: ..., T: ...}", but each_row gave fix to the resonator, which
    has no T: every row was refused. T is the tls fit's, fr its rows' own resonance."""
    physical_vna(monkeypatch)
    rt.measurement_chain("", {"excitation": {"source": "vna.power", "attenuation_dB": 70}}, by="agent")
    run = ran(rt.run("plan: ps\nsetup: {vna.f_center: 4e9, vna.f_span: 4e6, vna.points: 201, vna.rf: on}\nsweep:\n"
                     "  vna.power: {values: [-90, -70, -50, -40, -30, -10]}\nmeasure: [vna.S21, vna.S21_phase]"))
    _, text = datatools.fit_run(rt, run, "transmission", y="vna.S21", phase="vna.S21_phase",
                                fix={"line_dB": -10, "T": 0.02}, each_row=True, keep=False)
    assert "not fitted" not in text and "fr = 4 GHz (given)" in text and "T = 20 mK (given)" in text, text
    assert "F·δ⁰_TLS (tanh(h·fr/2kB·T) taken out) = " in text and "give fix: {" not in text, text
    _, alone = datatools.fit_run(rt, run, "transmission", y="vna.S21", phase="vna.S21_phase", fix={"line_dB": -10},
                                 each_row=True, keep=False)
    assert "Fd is F·δ⁰_TLS·tanh(h·fr/2kB·T): give fix: {T: ...} (K)" in alone, alone


def test_every_row_of_another_model_is_drawn_against_its_swept_setting(rt):
    out = rt.run("plan: g\nsetup: {smu.output: on, lockin.amplitude: 0.1}\nsweep:\n  magnet.B: {values: [0, 0.5, 1]}\n"
                 "  smu.V: {from: 0, to: 3, step: 0.1}\nmeasure: [lockin.X]\nafter: {smu.V: 0, magnet.B: 0}")
    png, text = datatools.fit_run(rt, ran(out), "lorentzian", x="smu.V", y="lockin.X", each_row=True, keep=False)
    assert png and text.count("x0 = ") == 3 and "x0 against magnet.B: " in text, text

# ------------------------------------------------------------------ repeats averaged with their standard error


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_average_points_is_the_mean_and_standard_error_at_each_x(seed):
    rng = np.random.default_rng(seed)
    xs = np.repeat(np.arange(20.0), 4) * (1 + 1e-13 * rng.normal(size=80))   # repeats a hair apart are one x
    ys = rng.normal(0, 1, 80)
    ux, mean, se, n = datatools.average_points(xs, ys)
    assert ux.size == 20 and np.all(n == 4)
    groups = ys.reshape(20, 4)
    assert np.allclose(mean, groups.mean(axis=1)) and np.allclose(se, groups.std(axis=1, ddof=1) / 2)


def repeated(rt):
    return ran(rt.run("plan: rep\nsetup: {smu.output: on, lockin.amplitude: 0.1}\nrepeat: 3\nsweep:\n"
                      "  smu.V: {from: 0, to: 3, step: 0.1}\nmeasure: [lockin.X]\nafter: {smu.V: 0}"))


def test_a_repeated_sweeps_average_is_drawn_with_standard_error_bars_in_the_unit_asked(rt, monkeypatch):
    """F033, Kenji: 'I wrote the mean and sd expressions by hand in fit_run and plot_runs, and used run_python for the
    measured run.' The average is one key on a curve, its error bars the standard error, in the unit asked."""
    from labharness import plotting
    run = repeated(rt)
    figs = []
    real = plotting.to_png
    monkeypatch.setattr(plotting, "to_png", lambda fig: figs.append(fig) or real(fig))
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "smu.V", "y": "lockin.X", "average": True, "unit": "uV"}])
    assert "lockin.X: the mean of 3 repeats at each of its 31 x values, with its standard error" in text, text
    (curve,) = figs[-1].panels[0].curves
    src = datatools.Source(rt, run)
    v, x = src.table.number("lockin.X"), src.table.number("smu.V")
    want = np.array([v[np.isclose(x, k)].mean() for k in curve.xs]) * 1e6
    err = np.array([v[np.isclose(x, k)].std(ddof=1) / math.sqrt(3) for k in curve.xs]) * 1e6
    assert np.allclose(curve.ys, want) and np.allclose(curve.yerr, err) and figs[-1].panels[0].y_unit == "µV"


def test_kenjis_repeated_delay_scan_is_averaged_against_its_delay_in_ps(rt):
    """F033, Kenji's own plan (pp_delay_scan): repeat: 3 over a delay variable in ps that sets the stage. The average
    is over the repeats at each delay, in ps, never across the delays."""
    out = rt.run("plan: pp_delay_scan\nrepeat: 3\nsweep:\n  delay: {from: -10 ps, to: 200 ps, step: 2 ps}\nsets:\n"
                 "  stage.position: \"5 + delay/6.67\"\nsettle: 0.3\nmeasure: [lockin.X, lockin.Y]\n")
    run = ran(out)
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "delay", "y": "lockin.X", "average": True}])
    assert "lockin.X: the mean of 3 repeats at each of its 106 x values" in text, text
    assert re.search(r"vs delay \(ps\)", text), text


def test_a_repeated_sweeps_average_is_fitted_weighted_by_its_smoothed_standard_error(rt):
    run = repeated(rt)
    _, text = datatools.fit_run(rt, run, "lorentzian", x="smu.V", y="lockin.X", average=True, keep=False)
    assert "weighted by the sigma given" in text and "sigma: the standard error at each x, smoothed" in text, text
    assert "the sigma given scatter from point to point" not in text, text   # never Kelvin's warning on its own
    _, one = datatools.fit_run(rt, run, "lorentzian", x="smu.V", y="lockin.X", average=True, sigma=1e-7, keep=False)
    assert "smoothed" not in one and "weighted by the sigma given" in one, one


def test_several_runs_and_several_columns_are_averaged_as_repeats_in_one_unit(rt, tmp_path):
    """Kenji's three scans of an old LabVIEW file, x_scan1..3: averaged by naming them, not by hand."""
    rng = np.random.default_rng(4)
    t = np.arange(-2.0, 60.0, 0.5)
    sig = 5e-6 * np.exp(-np.clip(t, 0, None) / 23.5) * (t > 0)
    rows = ["delay (ps),x_scan1 (V),x_scan2 (uV),x_scan3 (V)"] + [
        "%g,%.6e,%.6e,%.6e" % (tt, s + rng.normal(0, 1e-7), (s + rng.normal(0, 1e-7)) * 1e6, s + rng.normal(0, 1e-7))
        for tt, s in zip(t, sig)]
    (tmp_path / "pp.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    out = rt.import_data(str(tmp_path / "pp.csv"))
    run = re.search(r" as run (\S+): ", out).group(1)
    cols = "x_scan1, x_scan2, x_scan3"
    _, text = datatools.fit_run(rt, run, "exponential", x="delay", y=cols, average=True, x_range=[1, 60], keep=False)
    assert "averaged: %s, 3 columns together" % run in text and "x_scan2 of %s converted from µV to V" % run in text
    tau = float(re.search(r"tau = ([\d.]+) ± ([\d.]+) ps", text).group(1))
    assert abs(tau - 23.5) < 1.5, text
    first = repeated(rt)
    second = repeated(rt)
    _, text = datatools.plot_runs(rt, [{"run": [first, second], "x": "smu.V", "y": "lockin.X", "average": True}])
    assert "averaged: %s, %s, 2 runs together" % (first, second) in text and "mean of 6 repeats" in text, text
    record = re.search(r"its record: (\S+)\.json", text).group(1)   # drawn again from both runs, as kept
    _, again = datatools.rebuild_figure(rt, record)
    assert again.startswith("rebuilt %s from 2 runs" % record) and "mean of 6 repeats" in again, again


TWO_AXES = ("plan: two\nsetup: {smu.output: on, lockin.amplitude: 0.1}\nsweep:\n  magnet.B: {values: [0, 1]}\n"
            "  smu.V: {from: 0, to: 3, step: 0.5}\nmeasure: [lockin.X, lockin.Y]\nafter: {smu.V: 0, magnet.B: 0}")


def test_several_runs_or_columns_are_averaged_per_value_of_their_other_axes_as_one_runs_repeats_are(rt):
    """0.3.62's review: two runs of a field-and-gate sweep averaged as one curve, "the mean of 4 repeats", B = 0 T's
    values with B = 1 T's; the same run alone averages per field. Several runs or columns go through the same path."""
    a, b = ran(rt.run(TWO_AXES)), ran(rt.run(TWO_AXES))
    picked = datatools.pick(rt, [a, b], "smu.V", "lockin.X", average=True, tool="plot_runs")
    assert [p.label for p in picked.pieces] == ["magnet.B = 0 T", "magnet.B = 1 T"], picked.notes
    sa, sb = datatools.Source(rt, a), datatools.Source(rt, b)
    for p, field in zip(picked.pieces, (0.0, 1.0)):
        want = [np.mean([s.table.number("lockin.X")[(s.table.number("magnet.B") == field) &
                                                     np.isclose(s.table.number("smu.V"), v)] for s in (sa, sb)])
                for v in p.x]
        assert np.all(p.n == 2) and np.allclose(p.y, want), (field, p.y, want)
    _, text = datatools.plot_runs(rt, [{"run": a, "x": "smu.V", "y": "lockin.X, lockin.Y", "average": True}])
    assert "lockin.X, lockin.Y (magnet.B = 0 T): the mean of 2 repeats" in text and \
        "lockin.X, lockin.Y (magnet.B = 1 T): the mean of 2 repeats" in text, text
    with pytest.raises(datatools.ToolError, match="fit_run takes one curve; the average makes 2 \\(magnet.B = 0 T"):
        datatools.fit_run(rt, [a, b], "linear", x="smu.V", y="lockin.X", average=True, keep=False)
    _, one = datatools.fit_run(rt, [a, b], "linear", x="smu.V", y="lockin.X", where="magnet.B == 1", average=True,
                               keep=False)
    assert "lockin.X (magnet.B = 1 T): the mean of 2 repeats" in one, one


def test_several_repeated_trace_runs_average_every_repeat_of_each(rt):
    """0.3.62's review: two VNA runs of 3 repeats each gave "vna.S21 (row 2): the mean of 2 repeats", each run's last
    row alone; and a trace repeated 60 times was "the mean of 50 repeats", 10 dropped unsaid."""
    plan = ("plan: v\nrepeat: %d\nsetup: {vna.f_center: 4e9, vna.f_span: 8e6, vna.points: 21, vna.rf: on, "
            "vna.power: -20}\nmeasure: [vna.S21]")
    a, b = ran(rt.run(plan % 3)), ran(rt.run(plan % 3))
    _, text = datatools.plot_runs(rt, [{"run": [a, b], "y": "vna.S21", "average": True}])
    assert "vna.S21: the mean of 6 repeats at each of its 21 x values" in text, text
    many = ran(rt.run(plan % 60))
    _, text = datatools.plot_runs(rt, [{"run": many, "y": "vna.S21", "average": True}])
    assert "vna.S21: the mean of 60 repeats" in text, text


def test_a_run_or_a_column_named_twice_is_no_repeat_of_itself(rt):
    run = repeated(rt)
    with pytest.raises(datatools.ToolError, match="run %s named twice" % run):
        datatools.plot_runs(rt, [{"run": [run, run], "x": "smu.V", "y": "lockin.X", "average": True}])
    with pytest.raises(datatools.ToolError, match="column lockin.X named twice"):
        datatools.fit_run(rt, run, "linear", x="smu.V", y="lockin.X, lockin.X", average=True, keep=False)


def test_a_fit_averaged_over_several_runs_is_kept_in_no_one_runs_record(rt):
    """0.3.62's review: fit_run(run_id "A, B", average) kept the fit in A alone: A's report, its result and every
    viewer of A then showed B's points as A's, B's marks left behind. A kept fit is one run's."""
    from labharness import fitting as fits
    a, b = repeated(rt), repeated(rt)
    _, text = datatools.fit_run(rt, "%s, %s" % (a, b), "linear", x="smu.V", y="lockin.X", average=True, keep=True)
    assert "the mean of 6 repeats" in text and "not kept: it averages 2 runs (%s, %s)" % (a, b) in text, text
    assert fits.stored(datatools.Source(rt, a).folder) == [] and fits.stored(datatools.Source(rt, b).folder) == []
    _, own = datatools.fit_run(rt, a, "linear", x="smu.V", y="lockin.X", average=True, keep=True)
    assert "kept in" in own and len(fits.stored(datatools.Source(rt, a).folder)) == 1, own


def test_an_average_refuses_what_it_cant_average(rt):
    out = rt.run("plan: back\nsetup: {smu.output: on, lockin.amplitude: 0.1}\nrepeat: 2\nsweep:\n"
                 "  smu.V: {from: 0, to: 1, step: 0.25, back: true}\nmeasure: [lockin.X]\nafter: {smu.V: 0}")
    with pytest.raises(datatools.ToolError, match="more than once in one repeat \\(a sweep there and back\\)"):
        datatools.plot_runs(rt, [{"run": ran(out), "x": "smu.V", "y": "lockin.X", "average": True}])
    # 0.3.62's review: without repeat: its two ways were averaged as 2 repeats, its hysteresis hidden
    once = ran(rt.run("plan: back1\nsetup: {smu.output: on, lockin.amplitude: 0.1}\nsweep:\n"
                      "  smu.V: {from: 0, to: 1, step: 0.25, back: true}\nmeasure: [lockin.X]\nafter: {smu.V: 0}"))
    twice = ran(rt.run("plan: back1\nsetup: {smu.output: on, lockin.amplitude: 0.1}\nsweep:\n"
                       "  smu.V: {from: 0, to: 1, step: 0.25, back: true}\nmeasure: [lockin.X]\nafter: {smu.V: 0}"))
    for run in (once, [once, twice]):
        with pytest.raises(datatools.ToolError, match="more than once in one repeat \\(a sweep there and back; a run "
                                                      "without repeat: is one repeat\\)"):
            datatools.plot_runs(rt, [{"run": run, "x": "smu.V", "y": "lockin.X", "average": True}])
    single = ran(rt.run("plan: one\nsetup: {smu.output: on}\nsweep:\n  smu.V: {from: 0, to: 1, step: 0.25}\n"
                        "measure: [lockin.X]\nafter: {smu.V: 0}"))
    with pytest.raises(datatools.ToolError, match="no x value measured more than once"):
        datatools.fit_run(rt, single, "linear", x="smu.V", y="lockin.X", average=True)
    with pytest.raises(datatools.ToolError, match="several runs or columns are averaged \\(average: true\\)"):
        datatools.plot_runs(rt, [{"run": [single, single], "y": "lockin.X"}])


def test_the_fit_run_tool_takes_average_and_each_row_as_a_persona_calls_it(rt):
    """Kenji's and Priya's calls through the MCP tool itself, as the personas make them."""
    pytest.importorskip("mcp")
    import anyio
    from mcp import Client
    from labharness.agent.server import build_server
    run = repeated(rt)
    sweep = ran(rt.run("plan: ps\nsetup: {vna.f_center: 4e9, vna.f_span: 4e6, vna.points: 201, vna.rf: on}\nsweep:\n"
                       "  vna.power: {values: [-30, -20]}\nmeasure: [vna.S21, vna.S21_phase]"))

    async def main():
        async with Client(build_server(rt)) as client:
            avg = await client.call_tool("fit_run", {"model": "lorentzian", "run_id": run, "x": "smu.V",
                                                     "y": "lockin.X", "average": True, "keep": False})
            rows = await client.call_tool("fit_run", {"model": "transmission", "run_id": sweep, "y": "vna.S21",
                                                      "phase": "vna.S21_phase", "each_row": True, "keep": False})
            plot = await client.call_tool("plot_runs", {"curves": [{"run": run, "x": "smu.V", "y": "lockin.X",
                                                                    "average": True}]})
            return ["\n".join(c.text for c in r.content if getattr(c, "text", None)) for r in (avg, rows, plot)]
    avg, rows, plot = anyio.run(main)
    assert "weighted by the sigma given" in avg and "the mean of 3 repeats" in avg, avg
    assert "transmission fitted to each of its 2 traces" in rows and rows.count("Ql = ") == 2, rows
    assert "the mean of 3 repeats" in plot, plot


def test_kelvin_help_finds_how_to_average_repeats():
    """F033, Kenji: kelvin_help on 'average the repeats ... with error bars' returned plot_runs and resonance
    passages, nothing on averaging."""
    said = guide.search("How do I average the repeats of a repeated sweep with error bars and fit the average?")
    assert "average: true" in said, said[:1500]

# ------------------------------------------------------------------ SciPy in run_python


def test_an_installed_kelvin_brings_scipy_for_run_python():
    """F043, Priya: 'in this Python: numpy 2.5.5, h5py 3.16.0; not installed: scipy, lmfit, matplotlib', and her
    first script failed with "name 'curve_fit' is not defined". The owner decided SciPy is in run_python: the app's
    recipe bundles it, and the extras an installation from source uses bring it; lmfit stays optional."""
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for extra in ("agent", "web"):
        block = re.search(r"^%s = \[(.*?)\]\n(?=\S)" % extra, pyproject, re.M | re.S).group(1)
        assert '"scipy>=' in block, (extra, block)
    assert re.search(r'^lmfit = \["lmfit', pyproject, re.M)
    spec = (ROOT / "packaging" / "kelvin.spec").read_text(encoding="utf-8")
    assert '("scipy", "scipy", ())' in spec
    excludes = re.search(r"excludes=\[(.*?)\]", spec, re.S).group(1)
    assert '"scipy"' not in excludes and '"lmfit"' not in spec.split("PACKAGES = [")[1].split("]\n")[0]


def test_run_python_imports_a_package_kelvins_python_has_under_its_guard(rt, tmp_path, monkeypatch):
    """The sandbox loads SciPy (and lmfit) before its guard starts, so code imports them as it imports NumPy: here a
    stand-in package of that name on Kelvin's path, so the test holds where SciPy isn't installed."""
    fake = tmp_path / "fakepkgs"
    (fake / "scipy").mkdir(parents=True)
    (fake / "scipy" / "__init__.py").write_text("__version__ = '0.0-stand-in'\n", encoding="utf-8")
    (fake / "scipy" / "optimize.py").write_text(
        "import numpy as np\n\ndef curve_fit(f, x, y):\n    a, b = np.polyfit(x, y, 1)\n    return (a, b), None\n",
        encoding="utf-8")
    if "scipy" in sys.modules:
        pytest.skip("SciPy is loaded in this Python: the real one is tested below")
    monkeypatch.syspath_prepend(str(fake))
    run = ran(rt.run("plan: lin\nsetup: {smu.output: on}\nsweep:\n  smu.V: {from: 0, to: 1, step: 0.25}\n"
                     "measure: [smu.I]\nafter: {smu.V: 0}"))
    _, text = datatools.run_python(rt, "from scipy.optimize import curve_fit\nprint('fit', curve_fit(None, "
                                       "run['smu.V'], 2 * run['smu.V'] + 1)[0])", [run])
    assert "run_python finished" in text and "fit (" in text and "scipy 0.0-stand-in" in text, text


def test_scipys_curve_fit_runs_in_run_python(rt):
    pytest.importorskip("scipy")
    run = ran(rt.run("plan: lin\nsetup: {smu.output: on}\nsweep:\n  smu.V: {from: 0, to: 1, step: 0.25}\n"
                     "measure: [smu.I]\nafter: {smu.V: 0}"))
    code = ("from scipy.optimize import curve_fit\nx = run['smu.V']\np, _ = curve_fit(lambda x, a, b: a * x + b, x, "
            "3 * x + 1)\nprint('slope %.3f' % p[0])\nimport scipy.signal, scipy.special\nprint('ok')")
    _, text = datatools.run_python(rt, code, [run])
    assert "slope 3.000" in text and "\nok" in text.replace("\r", ""), text
