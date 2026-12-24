"""Round 3's analysis findings (0.3.62, W2: experiment-aware analysis): journeys on the virtual lab as the personas ran
them, and a regression test per finding, its docstring naming the persona. The analysis now decides what a run was
once (context.build_context: its x, its readings' roles, its type), looks for what that type's recipe names
(analysis_recipes), weighs the candidates by AICc, checks readings that share their physics against each other, and
says "ambiguous" or "no line" rather than something wrong beside "no problems found"."""
import math
import random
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
        # no line it can tell is never "no problems found" (0.3.62's review: it still was)
        assert "no problems found" not in a["assessment"] and "can be told" in a["assessment"], a["assessment"]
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
    # a one-file import's columns have short names since 0.3.62 (r, not file.r): either is the file's
    r = next(s for s in a["series"] if s["y"].split(".")[-1] == "r")
    assert r["x"].split(".")[-1] == "temperature" and a["recipe"] == "rt", (r["x"], a["recipe"])
    _, text = datatools.fit_run(rt, run_id, "quadratic", keep=False)
    assert re.search(r"(?<![\w.])(\S+\.)?r vs (\S+\.)?temperature", text) and "kK" not in text, text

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


def test_a_ramps_spacing_next_step_names_the_ramp_not_a_traces_own_x():
    """0.3.62's review: a tc.T_sample ramp with a VNA trace at each point, spread badly: the issue named tc.T_sample,
    but the next step read 'Take the points again spread over frequency'."""
    rng = np.random.default_rng(0)
    f = np.linspace(3.997e9, 4.003e9, 401)
    rows = []
    for i, t in enumerate([1.6, 9.6, 16.0, 16.3, 16.6, 16.9, 17.2, 17.5, 17.8, 18.0]):
        power = 1e-4 + (10 ** -1.5 - 1e-4) / (1 + (2 * (f - 4e9 + 1e4 * t) / 1e6) ** 2)
        rows.append({"i": i, "tc.T_sample": t, "vna.S21": (10 * np.log10(power) + rng.normal(0, 0.05, f.size)).tolist(),
                     "vna.S21.axis": [3.997e9, 4.003e9]})
    a = analyze_run(rows, [{"key": "tc.T_sample", "unit": "K", "kind": "ramp"}],
                    [{"key": "vna.S21", "unit": "dB", "kind": "trace", "x_unit": "Hz"}],
                    {"status": "done", "points": 10})
    assert any("spread badly over tc.T_sample" in i for i in a["issues"]), a["issues"]
    assert a["next"].startswith("Take the points again spread over tc.T_sample"), a["next"]

# ------------------------------------------------------------------ 0.3.62's review of the experiment-aware analysis


def test_a_reading_in_time_is_looked_at_for_every_shape_never_stable_past_a_signal():
    """A time: run types its reading a time series, whose recipe tried only a line, an exponential and a step: a
    lock-in's 20σ pick-up oscillation at 1.4 Hz was 'stable over 59.9 s ... no problems found', next 'Stable: go ahead
    with the measurement', and a 30σ transient stable too."""
    rng = np.random.default_rng(4)
    t = np.arange(0, 60, 0.1)
    for clean, kind in ((1e-6 + 2e-8 * np.cos(2 * math.pi * 1.4 * t), "oscillation"),
                        (1e-6 + 3e-8 * np.exp(-0.5 * ((t - 30) / 1.5) ** 2), "peak")):
        y = clean + rng.normal(0, 1e-9, t.size)
        rows = [{"i": i, "time": float(a), "lockin.X": float(b)} for i, (a, b) in enumerate(zip(t, y))]
        a = analyze_run(rows, [{"key": "time", "unit": "s", "kind": "time"}],
                        [{"key": "lockin.X", "unit": "V", "kind": "scalar"}], {"status": "done", "points": len(rows)})
        s = series(a, "lockin.X")
        assert a["recipe"] == "time_series" and s["kind"] == kind, s["summary"]
        assert "stable" not in a["assessment"] and not a["next"].startswith("Stable"), (a["assessment"], a["next"])
        assert (a["headline"] or {}).get("name") != "mean", a["headline"]   # no mean of what moves


def test_an_imported_scope_trace_and_an_exported_rabi_are_told_by_their_shape(rt, tmp_path):
    """rt.import_data of a scope's 'Time (s),CH1 (V)', a 0.2 V ringdown on 2 mV of noise, was 'shows no signal above
    the noise (63.52 mV rms)'; an exported Rabi, 'tau (s),contrast', 'does not depend on tau ... no problems found'
    with the mean as its headline: a time series tried no oscillation, and a swept tau in s was taken for a clock."""
    pytest.importorskip("h5py")
    from labharness import rundata
    rnd = random.Random(0)
    scope = "Time (s),CH1 (V)\n" + "".join(
        "%.9e,%.6f\n" % (t, 0.2 * math.exp(-t / 8e-6) * math.cos(2 * math.pi * 0.5e6 * t) + rnd.gauss(0, 0.002))
        for t in (i * 5e-8 for i in range(400)))
    rabi = "tau (s),contrast\n" + "".join(
        "%.9e,%.6f\n" % (t, 1 - 0.15 * (1 - math.cos(2 * math.pi * 2e6 * t)) / 2 + rnd.gauss(0, 0.004))
        for t in (i * 2e-8 for i in range(101)))
    for name, text, x, freq in (("scope_ringdown.csv", scope, "time", 0.5e6), ("rabi_export.csv", rabi, "tau", 2e6)):
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        out = rt.import_data(str(path))
        run_id = re.search(r" as run (\S+): ", out).group(1)
        a = rundata.load(rt._run_dir(run_id)).analysis
        lead = next(s for s in a["series"] if s.get("lead"))
        assert lead["kind"] == "oscillation" and lead["x"] == x, lead["summary"]
        got = next(r for r in lead["results"] if r["name"] == "frequency")
        assert got["num"] == pytest.approx(freq, rel=0.01), got
        assert "does not depend" not in out and "no signal" not in out, out
    assert a["recipe"] != "time_series" and not a["context"]["clock"], a["context"]   # tau is no clock


def cooldown_rows(seed=0):
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(77):
        t = 40.0 - 0.5 * i + rng.normal(0, 0.005)
        rows.append({"i": i, "time": float(i), "a.temperature": t, "a.r": 10.0 + 0.004 * t * t + rng.normal(0, 0.002)})
    return rows


@pytest.mark.parametrize("unit", ["min", "h"])
def test_an_imported_log_whose_clock_is_in_minutes_or_hours_is_told_against_its_temperature(unit):
    """F039's sibling: an import's clock was one only in s, so a log with 'Time (min)' was 'a.r falls exponentially
    with time toward 8.451 Ohm, by 1/e over 43.02 min', the same file with its clock in s an R(T)."""
    a = analyze_run(cooldown_rows(), [{"key": "time", "unit": unit, "kind": "imported"}],
                    [{"key": "a.temperature", "unit": "K", "kind": "scalar"},
                     {"key": "a.r", "unit": "Ohm", "kind": "scalar"}], {"status": "done", "imported": ["a.csv"]})
    r = series(a, "a.r")
    assert a["recipe"] == "rt" and r["x"] == "a.temperature" and a["context"]["clock"] == "time", r["summary"]
    assert "exponentially" not in a["assessment"], a["assessment"]


def test_a_stated_x_is_honoured_on_every_path_and_its_note_kept():
    """An import's stated analysis.x counted only beside its clock: one listing a.T (4 K throughout) first and stating
    {type: mr, x: a.B} was 'a.R varies non-monotonically: max 120 Ohm at a.T = 4 K, min 100 Ohm at a.T = 4 K'. A plan's
    stated x was ignored, and a stated type overwrote the note that a stated x was no column of the run."""
    rng = np.random.default_rng(0)
    rows = [{"i": i, "a.T": 4.0, "a.B": -2 + 0.1 * i, "a.R": 100 + 5 * (-2 + 0.1 * i) ** 2 + rng.normal(0, 0.01)}
            for i in range(41)]
    cols = [{"key": "a.B", "unit": "T", "kind": "scalar"}, {"key": "a.R", "unit": "Ohm", "kind": "scalar"}]
    meta = {"status": "done", "imported": ["b.csv"], "analysis": {"type": "mr", "x": "a.B"}}
    a = analyze_run(rows, [{"key": "a.T", "unit": "K", "kind": "imported"}], cols, meta)
    r = series(a, "a.R")
    assert a["context"]["x"]["key"] == "a.B" and r["x"] == "a.B" and r["kind"] == "quadratic", r["summary"]
    # a plan's: its curves told against the field it measured, not the current it swept
    plan_rows = [{"i": i, "psu.I": 0.1 * i, "magnet.B": -2 + 0.1 * i + rng.normal(0, 1e-4),
                  "lockin.X": 1e-4 * (1 + 0.2 * (-2 + 0.1 * i) ** 2) + rng.normal(0, 1e-8)} for i in range(41)]
    b = analyze_run(plan_rows, [{"key": "psu.I", "unit": "A", "kind": "instrument"}],
                    [{"key": "magnet.B", "unit": "T", "kind": "scalar"}, {"key": "lockin.X", "unit": "V",
                                                                           "kind": "scalar"}],
                    {"status": "done", "analysis": {"x": "magnet.B"}})
    assert series(b, "lockin.X")["x"] == "magnet.B" and b["recipe"] == "mr", (b["context"], b["assessment"])
    # a stated x that is no column: said, beside the stated type
    c = analyze_run(rows, [{"key": "a.T", "unit": "K", "kind": "imported"}], cols,
                    dict(meta, analysis={"type": "mr", "x": "a.nothing"}))
    assert "a.nothing" in c["context"]["why"] and "stated by the run" in c["context"]["why"], c["context"]["why"]


def test_an_imported_resonator_in_db_is_never_a_gaussian():
    """F045's sibling: an imported f (Hz), vna.s21 (dB) took the imported recipe, whose Gaussian gave 'gaussian fit on
    10^(dB/10), R² 1.000), Q ≈ 3995.3 ± 2.9 ... no problems found'; the same points measured got no Q."""
    rng = np.random.default_rng(0)
    f = np.linspace(3.997e9, 4.003e9, 601)
    power = 1e-4 + (10 ** -1.5 - 1e-4) * np.exp(-4 * math.log(2) * ((f - 4e9) / 1e6) ** 2)
    db = 10 * np.log10(power) + rng.normal(0, 0.05, f.size)
    phase = np.degrees(np.arctan2(1e6, 2 * (4e9 - f))) + rng.normal(0, 0.1, f.size)
    for cols in ([{"key": "vna.s21", "unit": "dB", "kind": "scalar"}],
                 [{"key": "vna.s21", "unit": "dB", "kind": "scalar"}, {"key": "vna.phase", "unit": "deg",
                                                                        "kind": "scalar"}]):
        rows = [{"i": i, "f": float(a), "vna.s21": float(b), "vna.phase": float(p)}
                for i, (a, b, p) in enumerate(zip(f, db, phase))]
        a = analyze_run(rows, [{"key": "f", "unit": "Hz", "kind": "imported"}], cols,
                        {"status": "done", "imported": ["res.csv"]})
        s = series(a, "vna.s21")
        assert (s.get("fit") or {}).get("model") != "gaussian" and "gaussian" not in s["summary"], s["summary"]
        # no shape's Q; since 0.3.63 one from the half-power points, which need no shape, at most
        assert not any(r["name"].startswith("Q") and "half-power" not in r["name"] for r in s["results"]), \
            s["results"]
        assert s["kind"] == "peak" and s["params"]["center"][0] == pytest.approx(4e9, abs=2e4), s["summary"]
    assert analyze_run(rows, [{"key": "f", "unit": "Hz", "kind": "imported"}], cols[:1],
                       {"status": "done", "imported": ["res.csv"]})["recipe"] == "resonator"


XY4_PLAYED = {"pg": {"delays": {}, "sequence": {"sequence": "xy4_test", "let": {"spacing": "tau / 4"}, "steps": [
    {"mw": "t_pi / 2"}, {"repeat": 4, "steps": [{"wait": "spacing / 2"}, {"mw": "t_pi"}, {"wait": "spacing / 2"}]},
    {"mw": "t_pi / 2"}, {"wait": "20 ns"}, {"laser": "t_laser", "gate": [{"for": "t_gate", "window": "signal"}]},
    {"wait": "t_wait"}]}}}


def test_a_written_sequences_parts_in_an_outer_loop_are_no_relaxation_in_any_row():
    """F014/F028's sibling: an XY4 at two microwave powers kept, in each row, 'counter.signal relaxes exponentially
    toward 2562 counts with τ = 4.52 ± 0.17 µs' and its 'time constant τ', and the assessment said 'the counter.signal
    relaxation does not change within the errors'."""
    rng = np.random.default_rng(5)
    tau = np.linspace(0.4e-6, 8e-6, 39)
    period = (5.6e-6 + 0.4e-6) / (5.6e-6 + tau)
    rows = []
    for p in (-12.0, -10.0):
        s, r = rng.poisson(8e3 * period).astype(float), rng.poisson(8e3 * period).astype(float)
        for x, a, b in zip(tau, s, r):
            rows.append({"i": len(rows), "mw.power": p, "pg.tau": float(x), "counter.signal": a,
                         "counter.reference": b, "counter.contrast": a / b})
    a = analyze_run(rows, [{"key": "mw.power", "unit": "dBm", "kind": "instrument"},
                           {"key": "pg.tau", "unit": "s", "kind": "instrument"}], COUNTER[:3],
                    {"status": "done", "played": XY4_PLAYED, "points": len(rows)})
    parts = [s for s in a["series"] if s["y"] in ("counter.signal", "counter.reference")]
    assert len(parts) == 4 and all(s.get("group") for s in parts), [s.get("group") for s in parts]
    for s in parts:
        assert s["kind"] != "relaxation" and s.get("not_a_result") and not s.get("params") and not s.get("fit"), s
        assert not any("time constant" in r["name"] or "1/e" in r["name"] for r in s["results"]), s["results"]
    assert "relaxation" not in a["assessment"] and not any("counter.signal" in t or "counter.reference" in t
                                                           for t in a["trends"]), (a["assessment"], a["trends"])


def test_kenji_a_written_sequence_swept_through_a_plan_variable_gets_the_period_rule(rt):
    """Kenji wrote his XY4 with 'sweep: tau: {from: 0.4, to: 8, points: 39, unit: us}' and 'sets: pg.tau: "tau *
    1e-6"': the period rule matched only the x key's own pg.tau, in s, so it was 'generic', and 'counter.signal falls
    exponentially with tau toward 2978 counts, by 1/e over 4.02 us'."""
    assert "xy4_test" in rt.save_sequence(XY4_SEQUENCE)
    plan = XY4_PLAN.replace("plan: xy4_decay_lower", "plan: xy4_by_variable").replace(
        "sweep:\n  pg.tau: {from: 0.4 us, to: 8 us, points: 39}\n",
        "sweep:\n  tau: {from: 0.4, to: 8, points: 39, unit: us}\nsets:\n  pg.tau: \"tau * 1e-6\"\n")
    out, a = ran(rt, plan)
    assert a["recipe"] == "written_sequence" and a["context"]["period"], a["context"]
    for key in ("counter.signal", "counter.reference"):
        s = series(a, key)
        assert s["kind"] != "relaxation" and s.get("not_a_result"), s["summary"]
    assert "exponentially" not in out and "1/e over" not in out, out


def vna_run(name, ifbw, averages, power):
    return "plan: %s\n" % name + VNA % (ifbw, averages, power)


def test_the_run_before_is_one_of_the_same_measurement_and_one_this_runs_readers_may_see(rt):
    """F123's rule compared unlike runs: run 1 at -40 dBm, run 2 at -80 dBm with ten times the averaging: 'Averaging
    longer didn't lower the noise: 5.284 dB rms here, with 47 times the time per point of run ...-res_m40, which had
    1.495 dB rms' (the lower drive raised the noise in dB). And any run in the folder counted, another project's
    confidential one too, its id (its plan's name) written into this run's next step and analysis."""
    def run_of(out):
        return re.match(r"run (\S+) ", out).group(1)
    ran(rt, vna_run("avg_a_m40", 1000, 1, -40))
    out2, b = ran(rt, vna_run("avg_b_m80", 100, 10, -80))
    assert b["context"]["previous"] is None and "didn't lower the noise" not in out2, (b["context"], out2)
    out3, c = ran(rt, vna_run("avg_c_m80", 100, 50, -80))   # the same, averaged longer: compared
    assert (c["context"]["previous"] or {}).get("run_id") == run_of(out2), c["context"]
    rt.attribution = {"project": "P1", "chat": "chat-A", "confidential": True}
    try:
        out4, _ = ran(rt, vna_run("avg_d_m80", 100, 50, -80))
    finally:
        rt.attribution = {"chat": "chat-B"}
    out5, e = ran(rt, vna_run("avg_e_m80", 100, 50, -80))
    secret = run_of(out4)
    assert (e["context"]["previous"] or {}).get("run_id") != secret and secret not in out5, (e["context"], out5)


def test_a_lock_ins_x_out_of_phase_is_no_line_missing_beside_its_r():
    """The cross-check said 'no line above its noise' of any lead that was no peak or dip: a lock-in's X with its
    phase 0.6 rad off, a 900 nV dispersive feature (told 'structured', 180σ), was 'lockin.X shows no line above its
    noise where lockin.R ... shows one line ...: the two don't tell one story'."""
    rng = np.random.default_rng(6)
    f = np.linspace(9.9e3, 10.1e3, 201)
    z = 1e-6 / (1 - 1j * (f - 1e4) / 5.0) * np.exp(0.6j) + rng.normal(0, 5e-9, f.size) + \
        1j * rng.normal(0, 5e-9, f.size)
    rows = [{"i": i, "fg.frequency": float(a), "lockin.X": float(b.real), "lockin.R": float(abs(b))}
            for i, (a, b) in enumerate(zip(f, z))]
    a = analyze_run(rows, [{"key": "fg.frequency", "unit": "Hz", "kind": "instrument"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"}, {"key": "lockin.R", "unit": "V",
                                                                           "kind": "scalar"}], {"status": "done"})
    assert series(a, "lockin.X")["kind"] not in ("flat", "steady", "peak", "dip")
    assert not any("no line above its noise" in i for i in a["issues"]), a["issues"]


def test_an_ambiguous_line_has_no_headline_even_where_its_shapes_agree_on_its_centre():
    """_headline left out ambiguous curves by their kind only: one whose Lorentzian and Gaussian agreed on its centre
    kept kind 'peak', and had the headline {name: 'center', value: 0.0295 mm} that docs/data.md says it has none of."""
    found = 0
    for seed in range(30):
        rng = np.random.default_rng(seed)
        x = np.linspace(-5, 5, 101)
        y = 1e-3 * (1 / (1 + (x / 0.6) ** 2) + rng.normal(0, 1 / 8, x.size))
        rows = [{"i": i, "stage.x": float(a), "pd.P": float(b)} for i, (a, b) in enumerate(zip(x, y))]
        a = analyze_run(rows, [{"key": "stage.x", "unit": "mm", "kind": "instrument"}],
                        [{"key": "pd.P", "unit": "W", "kind": "scalar"}], {"status": "done"})
        s = a["series"][0]
        if s.get("ambiguous"):
            found += s["kind"] in ("peak", "dip")
            assert a["headline"] is None, (seed, a["headline"], s["summary"])
    assert found, "no ambiguous line whose shapes agree on its centre among the seeds"


def test_a_photodiode_against_a_piezo_is_no_gate_sweep_and_a_longitudinal_slope_no_hall_slope():
    """A reading in volts against a voltage another instrument set was a gate sweep: a cavity's transmission peak on a
    photodiode against a piezo's voltage was headlined 'Dirac point'. And the MR recipe named every slope a 'Hall
    slope', lockin.X's (longitudinal) too."""
    rng = np.random.default_rng(2)
    v = np.linspace(0, 10, 201)
    rows = [{"i": i, "piezo.V": float(a), "pd.V": float(0.02 + 1 / (1 + ((a - 4.3) / 0.15) ** 2) + rng.normal(0, 3e-3))}
            for i, a in enumerate(v)]
    a = analyze_run(rows, [{"key": "piezo.V", "unit": "V", "kind": "instrument"}],
                    [{"key": "pd.V", "unit": "V", "kind": "scalar"}], {"status": "done"})
    assert a["recipe"] != "gate_sweep" and a["headline"]["name"] != "Dirac point", (a["recipe"], a["headline"])
    assert a["headline"]["value"] == pytest.approx(4.3, abs=0.01)
    b = np.linspace(-2, 2, 81)
    for key, name in (("lockin.X", "slope"), ("hall.V_xy", "Hall slope")):
        rows = [{"i": i, "magnet.B": float(x), key: float(1e-4 + 3e-6 * x + rng.normal(0, 2e-8))}
                for i, x in enumerate(b)]
        a = analyze_run(rows, [{"key": "magnet.B", "unit": "T", "kind": "instrument"}],
                        [{"key": key, "unit": "V", "kind": "scalar"}], {"status": "done"})
        assert a["recipe"] == "mr" and a["headline"]["name"] == name, (key, a["headline"])


def test_an_accepted_fit_is_the_runs_headline_never_the_automatic_one_beside_it(rt):
    """_accept_fit merged only the new series: after a person kept a re-analysis, the run's headline (W3 builds the
    run's result from it) was still the automatic one, contradicting the fit they kept."""
    pytest.importorskip("h5py")
    from labharness import rundata
    from labharness.agent.runtime import LabRuntime
    out, a = ran(rt, CW_FINE)
    run_id = re.match(r"run (\S+) ", out).group(1)
    assert a["headline"]["name"] == "lower line centre", a["headline"]
    rt.analyze(run_id, column="counter.contrast", model="lorentzian", accept=True)
    kept = rundata.load(rt._run_dir(run_id)).analysis
    head = kept["headline"]
    fit = next(s for s in kept["series"] if s["y"] == "counter.contrast" and s.get("accepted"))
    centre = next(r for r in fit["results"] if r["name"] == "center")
    assert head["source"] == "accepted" and head["name"] == "line centre" and head["value"] == centre["num"], head
    # a fit_run model kept (no analysis of its own): its first number, of the reading the run leads with
    lead = {"y": "lockin.X", "lead": True, "results": []}
    fresh = [{"y": "lockin.X", "results": [{"name": "tau", "num": 10.2, "err": 0.4, "unit": "ps", "value": "10.2"}]}]
    head = LabRuntime._accepted_headline({"series": [lead], "headline": {"name": "decay time", "reading": "lockin.X",
                                                                         "value": 9.0}}, {"series": fresh}, fresh)
    assert head["name"] == "tau" and head["value"] == 10.2 and head["source"] == "accepted", head


def test_a_stated_odmr_line_has_no_q_in_fit_run_whatever_its_protocol(rt):
    """fit_run's 'an ODMR line has no Q' read meta.protocol only: a run that says what it is (analysis: {type:
    pulsed_odmr}, a frequency sweep at a fixed pulse played by the rabi protocol; a script's columns(analysis=...))
    was an ODMR line to analyze_run and got 'Q (center/FWHM)' from fit_run lorentzian."""
    pytest.importorskip("h5py")
    from labharness import datatools
    plan = ("plan: odmr_at_pi\nanalysis: {type: pulsed_odmr}\nsetup:\n  laser.emission: on\n  laser.power: 10\n"
            "  laser.shutter: open\n  mw.power: -10\n  mw.output: on\n  pg.protocol: rabi\n  pg.tau: 120 ns\n"
            "  pg.running: on\n  counter.integration: 0.5\nsweep:\n  mw.frequency: {from: 2.85 GHz, to: 2.89 GHz, "
            "step: 1 MHz}\nsettle: 0.05\nmeasure: [counter.signal, counter.reference, counter.contrast]\n"
            "after: {pg.running: off, mw.output: off, laser.shutter: closed, laser.emission: off}\n")
    out, a = ran(rt, plan)
    run_id = re.match(r"run (\S+) ", out).group(1)
    assert a["recipe"] == "pulsed_odmr" and a["context"]["protocol"] == "rabi", a["context"]
    _, text = datatools.fit_run(rt, run_id, "lorentzian", y="counter.contrast", keep=False)
    assert "lorentzian" in text and "Q (center/FWHM)" not in text, text
