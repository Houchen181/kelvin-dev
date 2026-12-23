"""Round 3's analysis findings (0.3.62, W2: experiment-aware analysis): journeys on the virtual lab as the personas ran
them, and a regression test per finding, its docstring naming the persona. The analysis now decides what a run was
once (context.build_context: its x, its readings' roles, its type), looks for what that type's recipe names
(analysis_recipes), weighs the candidates by AICc, checks readings that share their physics against each other, and
says "ambiguous" or "no line" rather than something wrong beside "no problems found"."""
import re

import pytest

np = pytest.importorskip("numpy")

from labharness import ScriptedApprover  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from labharness.analysis import analyze_run  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402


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


def assessment(out):
    return re.search(r"^assessment: (.*)$", out, re.M).group(1)


def next_step(out):
    return re.search(r"^next: (.*)$", out, re.M).group(1)


def series(a, key):
    return next(s for s in a["series"] if s["y"] == key)


FREQ = {"key": "mw.frequency", "unit": "Hz", "kind": "instrument"}
COUNTER = [{"key": "counter.signal", "unit": "counts", "kind": "scalar"},
           {"key": "counter.reference", "unit": "counts", "kind": "scalar"},
           {"key": "counter.contrast", "unit": "", "kind": "scalar"},
           {"key": "counter.rate", "unit": "counts/s", "kind": "scalar"}]
ERIK = ("setup:\n  laser.emission: on\n  laser.power: 10\n  laser.shutter: open\n  mw.power: %s\n  mw.output: on\n"
        "  pg.protocol: cw\n  pg.running: on\n  counter.integration: %s\nsweep:\n  mw.frequency: %s\nsettle: 0.05\n"
        "measure: [counter.signal, counter.reference, counter.contrast, counter.rate]\n"
        "after: {pg.running: off, mw.output: off, laser.shutter: closed, laser.emission: off}\n")
CW_FINE = "plan: cw_odmr_fine\n" + ERIK % (-10, 0.5, "{from: 2.85 GHz, to: 2.89 GHz, step: 0.5 MHz}")


def counter_rows(f, contrast, seed, counts):
    rng = np.random.default_rng(seed)
    ref = np.full(f.size, counts)
    s, r = rng.poisson(ref * contrast).astype(float), rng.poisson(ref).astype(float)
    return [{"i": i, "mw.frequency": float(x), "counter.signal": a, "counter.reference": b, "counter.contrast": a / b,
             "counter.rate": a / 0.5} for i, (x, a, b) in enumerate(zip(f, s, r))]

# ------------------------------------------------------------------ Erik: CW ODMR's doublet, and the Rabi after it


def test_erik_cw_odmr_doublet_journey_fits_the_contrast_with_two_lines_and_sends_the_rabi_to_one(rt):
    """Erik (F001, F006, F007): cw_odmr_fine's contrast got one Lorentzian through a clear doublet (R² 0.920) while its
    signal and rate got two lines, 'no problems found', and the next step sent the Rabi to the single fit's centre,
    2.86992 GHz, the midpoint between the lines."""
    out, a = ran(rt, CW_FINE)
    contrast = series(a, "counter.contrast")
    assert a["recipe"] == "cw_odmr" and contrast.get("lead") and contrast.get("lines") == 2, contrast["summary"]
    lines = sorted(r["num"] for r in contrast["results"] if r["name"].startswith("center "))
    assert lines[0] == pytest.approx(2.868e9, abs=0.6e6) and lines[1] == pytest.approx(2.872e9, abs=0.6e6), lines
    nxt = next_step(out)
    target = float(re.search(r"lower line's centre \((2\.\d+)", nxt).group(1)) * 1e9
    assert abs(target - 2.868e9) < 0.6e6 and abs(target - 2.870e9) > 1e6, nxt   # a line, never the midpoint
    assert "lorentzian fit, R²" not in assessment(out), out
    for part in ("counter.signal", "counter.rate"):   # the parts agree with their ratio
        s = series(a, part)
        if s.get("lines") == 2:
            theirs = sorted(r["num"] for r in s["results"] if r["name"].startswith("center "))
            assert theirs == pytest.approx(lines, abs=0.8e6), (part, theirs, lines)


def test_a_contrast_that_shows_one_line_where_its_parts_show_two_is_an_issue_and_the_rabi_goes_to_a_line():
    """Erik (F001, F007), the cross-column check: where the contrast's noise can't hold two lines that its parts show,
    the two readings disagree, which is an issue (never "no problems found"), and the next step takes the parts'
    lines, never the contrast's single centre between them."""
    from labharness.analysis import _cross_check, _next_step
    from labharness.context import build_context
    f = np.linspace(2.85e9, 2.89e9, 81)
    two = 1 - sum(0.06 / (1 + ((f - c) / 1.5e6) ** 2) for c in (2.868e9, 2.872e9))
    rows = counter_rows(f, two, 3, 1e5)
    ctx = build_context(rows, [FREQ], COUNTER, {"status": "done", "protocol": "cw"})
    lead = {"y": "counter.contrast", "kind": "dip", "flags": [], "results": [
        {"name": "center", "num": 2.870e9, "err": 1e5, "unit": "Hz", "value": "2.8700 ± 0.0001 GHz"},
        {"name": "FWHM", "num": 8e6, "err": 5e5, "unit": "Hz", "value": "8 MHz"}]}
    part = {"y": "counter.signal", "kind": "dip", "lines": 2, "flags": [], "results": [
        {"name": "center 1", "num": 2.868e9, "err": 8e4, "unit": "Hz", "value": "2.86800 ± 0.00008 GHz"},
        {"name": "center 2", "num": 2.872e9, "err": 8e4, "unit": "Hz", "value": "2.87200 ± 0.00008 GHz"}]}
    found = [lead, part]
    issues = _cross_check(found, ctx, [dict(r, **{"counter.contrast": 1.0}) for r in rows],   # a ratio too noisy
                          FREQ, ctx.recipe, None)
    assert issues and "counter.contrast shows one line" in issues[0] and "lies between them" in issues[0], issues
    nxt = _next_step(found[0], issues, [], "cw", {}, False, {"context": ctx})
    assert "lower line's centre (2.86800" in nxt and "as counter.signal shows it" in nxt, nxt


def test_erik_a_faint_odmr_line_is_no_line_above_the_noise_never_does_not_depend():
    """Erik (F096): cw_odmr_coarse's contrast with a faint dip at 2.867/2.872 GHz was 'does not depend on mw.frequency
    ... next: widen its range, or check that it reaches the sample'; for an expected NV line the better advice is more
    microwave power or a finer step."""
    f = np.linspace(2.80e9, 2.94e9, 141)
    faint = 1 - sum(0.004 / (1 + ((f - c) / 1.5e6) ** 2) for c in (2.868e9, 2.872e9))
    a = analyze_run(counter_rows(f, faint, 0, 3e4), [FREQ], COUNTER, {"status": "done", "protocol": "cw"})
    contrast = series(a, "counter.contrast")
    if contrast["kind"] in ("steady", "flat"):
        assert "does not depend" not in contrast["summary"] and "no line above the noise" in contrast["summary"]
        assert "widen" not in a["next"] and "mw.power" in a["next"], a["next"]
    else:   # where the points do show it, it is a line
        assert contrast["kind"] == "dip", contrast["summary"]

# ------------------------------------------------------------------ Erik: a written sequence's period artifact


XY4_SEQUENCE = ("sequence: xy4_test\nlet: { spacing: tau / 4 }\nsteps:\n  - mw: t_pi / 2\n  - repeat: 4\n    steps:\n"
                "      - wait: spacing / 2\n      - mw: t_pi\n      - wait: spacing / 2\n  - mw: t_pi / 2\n"
                "  - wait: 20 ns\n  - laser: t_laser\n    gate:\n      - { for: t_gate, window: signal }\n"
                "      - { start: t_laser - t_gate, for: t_gate, window: reference }\n  - wait: t_wait\n")
XY4_PLAN = ("plan: xy4_decay_lower\nsetup:\n  laser.emission: on\n  laser.power: 10\n  laser.shutter: open\n"
            "  mw.frequency: 2.86778 GHz\n  mw.power: -10\n  mw.output: on\n  pg.sequence: xy4_test\n  pg.t_pi: 314 ns\n"
            "  pg.running: on\n  counter.integration: 0.5\nsweep:\n  pg.tau: {from: 0.4 us, to: 8 us, points: 39}\n"
            "settle: 0.05\nmeasure: [counter.signal, counter.reference, counter.contrast]\n"
            "after: {pg.running: off, pg.sequence: none, mw.output: off, laser.shutter: closed, laser.emission: off}\n")


def test_erik_a_written_sequences_counts_are_no_relaxation_and_never_the_headline(rt):
    """Erik (F014, F028): xy4_decay_lower, a hand-written sequence swept in pg.tau: signal and reference fall as
    1/period (8322 → 3697 counts, the period's 0.44), told as 'relaxation: τ 4.60 ± 0.19 µs', the report's headline,
    with 'measure ≥ 5 τ'. The protocol's runs had the rule; a written sequence didn't."""
    saved = rt.save_sequence(XY4_SEQUENCE)
    assert "xy4_test" in saved, saved
    out, a = ran(rt, XY4_PLAN)
    assert a["recipe"] == "written_sequence" and a["context"]["period"], a["context"]
    for key in ("counter.signal", "counter.reference"):
        s = series(a, key)
        assert s["kind"] != "relaxation" and s.get("not_a_result"), s["summary"]
        assert not any("time constant" in r["name"] or "1/e" in r["name"] for r in s["results"]), s["results"]
    assert "τ =" not in out and "measure ≥ 5 τ" not in out, out
    head = a.get("headline")
    assert head is None or head["reading"] == "counter.contrast", head
    from labharness.reports.pdf import key_numbers   # and the report's key numbers hold no window's "time constant"
    run_id = re.match(r"run (\S+) ", out).group(1)
    numbers = key_numbers([rt._collector().run(run_id, [])])
    assert not any("time constant" in label or "µs" in value for value, label in numbers), numbers

# ------------------------------------------------------------------ Kenji: repeated noise


def test_kenji_a_repeated_noise_sweep_has_no_hysteresis(rt):
    """Kenji (F018): stage_arrival_check, delay values [-5, 0, 50, 150, 600, 1800] ps twice (repeat: 2, no back:),
    noise only: 'lockin.X: hysteresis: up and down sweeps differ by up to 16.68 nV at -5 ps (72% ...)'. The repeat's
    jump back to -5 ps and its small first step to 0 ps made a 'way down'."""
    out, a = ran(rt, "plan: stage_arrival_check\nrepeat: 2\nsweep:\n  delay: {values: [-5, 0, 50, 150, 600, 1800], "
                     "unit: ps}\nsets:\n  stage.position: \"5 + delay/6.6713\"\n"
                     "measure: [stage.position_actual, lockin.X]\n")
    assert "hysteresis" not in out, out
    from labharness.analysis import hysteresis
    xs = [-5, 0, 50, 150, 600, 1800] * 2
    rng = np.random.default_rng(11)
    for _ in range(20):   # whatever the noise: a repeat has no way back
        assert hysteresis(xs, rng.normal(0, 5e-9, 12).tolist(), "ps", "V") is None
    ys = [0.0, 1.0, 0.0, 0.0, 0.0, 9.0, 0.0, -8.0, 0.0, 0.0, 0.0, 9.0]   # its 1800, -5, 0 ps once made a way down
    assert hysteresis(xs, [1e-9 * y for y in ys], "ps", "V") is None

# ------------------------------------------------------------------ Ngozi: an imported R(T)


COOLDOWN = "Date,Time,T (K),R (Ohm),Status\n" + "".join(
    "2019-03-14,%02d:%02d:00,%.3f,%.5f,OK\n" % (23 + (40 + i) // 60, (40 + i) % 60, 40 - 0.5 * i + 0.003 * ((i * 7) % 5),
                                                10 + 0.004 * (40 - 0.5 * i) ** 2)
    for i in range(77))


def test_ngozi_an_imported_r_of_t_is_told_against_its_temperature_and_fit_run_defaults_to_it(rt, tmp_path):
    """Ngozi (F039, F116): sampleA_RT_cooldown_PPMS.csv: 'r relaxes exponentially toward 11.685 Ohm with τ = 2.585 ks
    ... measure ≥ 5 τ' against the file's clock, and fit_run quadratic with no x or y fitted 'temperature vs time ...
    level at the vertex = -54 ± 51 kK'."""
    pytest.importorskip("h5py")
    from labharness import datatools, rundata
    path = tmp_path / "sampleA_RT_cooldown_PPMS.csv"
    path.write_text(COOLDOWN, encoding="utf-8")
    out = rt.import_data(str(path))
    run_id = re.search(r" as run (\S+): ", out).group(1)
    a = rundata.load(rt._run_dir(run_id)).analysis
    head = assessment(out)
    assert "relaxes" not in out and "τ" not in head and "/s" not in head, out
    r = next(s for s in a["series"] if s["y"].endswith(".r"))
    assert r["x"].endswith(".temperature") and a["recipe"] == "rt", (r["x"], a["recipe"])
    _, text = datatools.fit_run(rt, run_id, "quadratic", keep=False)
    assert re.search(r"\.r vs \S+\.temperature", text) and "kK" not in text, text

# ------------------------------------------------------------------ Priya: a resonator, its averaging, its trend


VNA = ("setup: {vna.f_start: 3.998e9, vna.f_stop: 4.002e9, vna.points: 801, vna.ifbw: %d, vna.averages: %d, "
       "vna.power: %d, vna.rf: on}\nmeasure: [vna.S21]\nafter: {vna.rf: off}\n")


def test_priya_a_resonator_is_never_a_gaussian_and_gets_no_gaussians_q(rt):
    """Priya (F045): res4G_S21_m40dBm_avg50: 'gaussian fit on 10^(dB/10), R² 0.993), Q ≈ 5187 ± 21', a third Q for
    one trace. A resonator is a Lorentzian or a notch, never a Gaussian."""
    out, a = ran(rt, "plan: res4G_S21_m40dBm_avg50\n" + VNA % (100, 50, -40))
    s = a["series"][0]
    assert a["recipe"] == "resonator" and "gaussian" not in out.lower(), out
    assert (s.get("fit") or {}).get("model") != "gaussian" and "Q ≈" not in out, s["summary"]
    assert s["kind"] == "peak" and s["params"]["center"][0] == pytest.approx(4e9, abs=2e4), s["summary"]


def test_priya_averaging_that_didnt_lower_the_noise_is_never_told_average_longer_again(rt):
    """Priya (F123): run 1 at 1 kHz IFBW, 1 average, 1.63 dB of noise; run 2 at 100 Hz and 10 averages, 1.518 dB; both
    'next: Average longer to see the peak's shape'. The run before of the same readings over the same sweep is
    compared: more time per point and no lower noise is said, never 'average longer' again."""
    out1, _ = ran(rt, "plan: res4G_S21_m40dBm\n" + VNA % (1000, 1, -40))
    out2, b = ran(rt, "plan: res4G_S21_m40dBm_avg\n" + VNA % (100, 10, -40))
    assert "verage longer" not in next_step(out1) and "verage longer" not in next_step(out2), (out1, out2)
    before = b["context"]["previous"]   # the run before of the same readings over the same sweep, as context keeps it
    assert before and before["run_id"] in out1 and before["noise"]["vna.S21"] > 0, b["context"]
    # where the next step would average (no line out of the noise), the run before says whether that helped
    rng = np.random.default_rng(2)
    f = np.linspace(3.998e9, 4.002e9, 801)   # the test lab's line at -75 dBm: 5 dB of noise, whatever the averaging
    trace = [{"i": 0, "vna.S21": (-40 + 25 / (1 + (2 * (f - 4e9) / 2e6) ** 2) + rng.normal(0, 5.0, f.size)).tolist(),
              "vna.S21.axis": [3.998e9, 4.002e9]}]
    s21 = [{"key": "vna.S21", "unit": "dB", "kind": "trace", "x_unit": "Hz"}]
    meta = {"status": "done", "points": 1, "duration_s": 80.0}
    alone = analyze_run(trace, [], s21, meta)
    assert re.search(r"[Aa]verage longer", alone["next"]), alone["next"]
    same = analyze_run(trace, [], s21, dict(meta, previous={"run_id": "r1", "per_point_s": 0.8,
                                                            "noise": {"vna.S21": 5.1}}))
    assert same["next"].startswith("Averaging longer didn't lower the noise") and "100 times" in same["next"], \
        same["next"]
    helped = analyze_run(trace, [], s21, dict(meta, previous={"run_id": "r1", "per_point_s": 0.8,
                                                              "noise": {"vna.S21": 50.0}}))
    assert re.search(r"[Aa]verage longer", helped["next"]), helped["next"]   # it did lower it: averaging goes on


def test_priya_a_change_of_37_sigma_is_never_within_the_errors():
    """Priya (F121): analyze_run lorentzian: '-70 dBm ... Q loaded 4901 ± 520', '-60 dBm ... Q loaded 7345 ± 419',
    and 'From vna.power = -70 dBm to -60 dBm, the vna.S21 peak does not change within the errors'."""
    from labharness.analysis import _trend
    rows = [{"y": "vna.S21", "x": "frequency", "kind": "peak", "group": "vna.power = %d dBm" % p, "fit": {"model":
             "lorentzian"}, "scatter": 0.5, "params": {"center": [4e9, 2e4, "Hz"], "Q": [q, e, ""]}}
            for p, q, e in ((-70, 4901.0, 520.0), (-60, 7345.0, 419.0))]
    text = _trend(rows, "vna.S21")
    assert "does not change within the errors" not in text and "3.7σ" in text, text
    calm = [dict(rows[0]), dict(rows[1], params={"center": [4e9, 2e4, "Hz"], "Q": [5000.0, 419.0, ""]})]
    assert "does not change within the errors" in _trend(calm, "vna.S21")

# ------------------------------------------------------------------ Prof. Adeyemi: a ramp's badly spread points


def test_adeyemi_a_ramps_badly_spread_points_are_an_issue_not_no_problems_found(rt):
    """Prof. Adeyemi (F128): RT_zero_field_FA07, a ramp to 18 K read every 10 s: one point between 1.6 K and 9.6 K,
    seven within 16-18 K, 'no problems found'."""
    out, a = ran(rt, "plan: RT_zero_field_FA07\nsetup: {smu.output: on, smu.V: 1.5, lockin.amplitude: 0.1, "
                     "tc.heater_range: medium}\nsweep:\n  tc.setpoint: {ramp: [{to: 18}], every: 10}\n"
                     "measure: [lockin.X, lockin.Y, smu.I, tc.T_sample]\n"
                     "after: {tc.setpoint: 1.6, tc.heater_range: 'off', smu.V: 0, smu.output: off, "
                     "lockin.amplitude: 0}\n")
    head = assessment(out)
    assert "no problems found" not in head and "spread badly over tc.T_sample" in out, out
    assert next_step(out).startswith("Take the points again spread over tc.T_sample"), next_step(out)
