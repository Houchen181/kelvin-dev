"""The automatic assessment of a run, as ten simulated researchers met it on the virtual lab (UX test 2026-12-22,
second round): a 240σ resonance "noise-limited: average longer", a 39σ ODMR dip "steady"; hysteresis made of a
repeat: without back:, and worded against the signal's level; a stage's read-back of a sets: target fitted as the
result; a thermometer still settling under "no problems found"; a gate's breakdown asked for a finer step; a parabola
on a peak's flank asked about its curvature; a gate map told by its dullest slice; an import's swept field fitted
against the clock; and the next step after pulsed ODMR."""
import math
import re

import pytest

np = pytest.importorskip("numpy")

from labharness import ScriptedApprover  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from labharness.analysis import analyze_curve, analyze_run, hysteresis  # noqa: E402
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

# ------------------------------------------------------------------ hysteresis


PUMP_PROBE = ("plan: pp_delay_nonuniform\nsetup: {laser.power: 20 mW, laser.shutter: open, lockin.tc: 300 ms}\n"
              "sweep:\n  delay_ps: {values: [-2, -1, -0.5, -0.25, 0, 0.1, 0.2, 0.3, 0.5, 0.75, 1, 1.5, 2, 3, 4, 6, 8, 10, "
              "15, 20, 30, 40, 50]}\nsets: {stage.position: \"25 + delay_ps/6.6713\"}\nrepeat: 4\nsettle: 1.5\n"
              "measure: [lockin.X, lockin.Y, stage.position_actual]\nafter: {laser.shutter: closed, laser.power: 0 mW}\n")


def test_a_sweep_repeated_without_back_has_no_hysteresis(rt):
    """Kenji's pp_delay_nonuniform (F025, F051): delay_ps swept 4 times (repeat: 4, no back:) read "lockin.X:
    hysteresis: up and down sweeps differ by up to 13.14 nV (78% of the signal)": the jump back to the start was
    taken for a way down, and one repeat's noise paired with another's."""
    out, a = ran(rt, PUMP_PROBE)
    assert "hysteresis" not in out, out
    x = [-2, -1, 0, 1, 2, 3, 4, 5]   # the same in plain numbers: four repeats of one way, drifting from one to the next
    assert hysteresis(x * 4, [math.exp(-max(v, 0) / 10) + 0.05 * k for k in range(4) for v in x], "ps", "V") is None
    there_and_back = x + x[-2::-1]
    assert "hysteresis" in hysteresis(there_and_back, [math.exp(-max(v, 0) / 10) + 0.05 * (i > 7) for i, v in
                                                       enumerate(there_and_back)], "ps", "V")


def test_hysteresis_needs_more_than_noise_makes_somewhere_and_is_told_against_the_change():
    """Tomás's MR_gate_map_2K (F141): 'up and down sweeps differ by up to 15.79 nV (7% of the signal)' on a 1.2 µV
    reading, 7% only of how much it changes; and the same run's 2 mK thermometer read 'hysteresis ... 8.473 mK (79% of
    the signal)', the largest of 60 noisy differences."""
    b = np.linspace(0, 2, 61)
    xs = b.tolist() + b[-2::-1].tolist()
    rng = np.random.default_rng(4)
    noisy = [hysteresis(xs, (2.0 + rng.normal(0, 0.002, len(xs))).tolist(), "T", "K") for _ in range(30)]
    assert noisy == [None] * 30, [n for n in noisy if n]
    level = 1.2e-6 + 0.2e-6 * (np.array(xs) / 2) ** 2
    late = level + np.where(np.arange(len(xs)) > 60, 0.03e-6 * np.sin(np.pi * np.array(xs) / 2), 0.0)
    said = hysteresis(xs, late.tolist(), "T", "V")
    assert said and re.search(r"differ by up to 30 nV at 1 T \(15% of the 200(\.\d+)? nV it changes over the "
                              r"sweep\)", said), said


def test_a_sweep_there_and_back_says_its_ways_agree(rt):
    """Mei's dirac_fine_updown (F119): a back: sweep fitted both ways at once, 'no problems found', and nothing said
    about whether up and down agreed; she split it by row index (where: i < 141) to find out."""
    out, a = ran(rt, "plan: dirac_updown\nsetup: {lockin.amplitude: 0.1, smu.output: on, lockin.tc: 0.1}\n"
                     "sweep: {smu.V: {from: -2, to: 5, step: 0.1, back: true}}\nsettle: 0.5\n"
                     "measure: [lockin.X, smu.I]\nafter: {smu.V: 0}\n")
    head = assessment(out)
    assert head.startswith("lockin.X has a peak at smu.V = ") and "its up and down sweeps agree" in head, head
    assert "hysteresis" not in out

# ------------------------------------------------------------------ a line no shape tried follows


VNA_SETUP = "setup: {vna.f_start: 3.996 GHz, vna.f_stop: 4.004 GHz, vna.points: %d, vna.ifbw: 1 kHz, vna.rf: on%s}\n"


def test_a_resonance_far_above_the_noise_is_never_noise_limited(rt):
    """Priya's res_zoom_m30dBm (F013, F030): 'vna.S21 is noise-limited (0.5104 dB rms): no line clear enough of it to
    fit ... a possible peak ... (240.8σ, but it holds only 81% of the curve's variation)', next 'Average longer'. The
    test lab's line is a Lorentzian in dB, which no line on linear power follows: it is said where it is, with no width
    or Q from a shape, and the next step fits a model of its own shape. Since 0.3.63 its loaded Q comes from its
    half-power points, which need no shape (Priya's −3 dB Q_L, round 4): the test lab's is 4 GHz / 0.74 MHz."""
    out, a = ran(rt, "plan: res_zoom\n" + VNA_SETUP % (1601, ", vna.power: -30 dBm") + "measure: [vna.S21]\n")
    head, nxt = assessment(out), next_step(out)
    assert re.match(r"vna\.S21 has a peak at frequency = 4\.0000|vna\.S21 has a peak at frequency = 3\.9999", head), head
    # (a resonator is never a Gaussian since 0.3.62: the shapes tried are a resonator's, each said in words)
    assert "but no Lorentzian, pair of Lorentzians or transmission resonator on 10^(dB/10) follows its shape" in head, head
    assert "noise-limited" not in out and "possible" not in out and "verage longer" not in nxt, out
    assert nxt.startswith("Its loaded Q comes from its half-power points; fit a model that follows its shape"), nxt
    (s,) = a["series"]
    assert s["kind"] == "peak" and set(s["params"]) <= {"center", "FWHM of the linear power", "Q"} and \
        not s.get("fit"), s
    if "Q" in s["params"]:
        q, eq, _ = s["params"]["Q"]
        assert q == pytest.approx(4e9 / (0.37 * 2e6), abs=4 * eq + 0.03 * q), s["params"]


def test_a_power_sweeps_clear_rows_are_peaks_and_its_noise_is_the_noise(rt):
    """Priya's res_power_sweep_avg (F031, F059): '-40 dBm [steady] ... noise 1.238 dB' for a 24 dB peak, the noisy
    rows' 'noise (rms) 8.857 dB' (the spread of a 5 dB noise around the line), 'a possible peak ... (19.8σ, but it holds
    only 0% of the curve's variation)', and the clean rows' 'gaussian fit on 10^(dB/10) ... Q ≈ 5084' with a background
    5 dB above the wings the Gaussian missed."""
    out, a = ran(rt, "plan: res_power_sweep_avg\n" + VNA_SETUP % (401, "") +
                 "sweep:\n  vna.power:\n    values: [-80, -70, -60, -50, -40, -30, -20]\n    with:\n"
                 "      vna.ifbw: { values: [100, 100, 300, 1000, 1000, 1000, 1000] }\n"
                 "      vna.averages: { values: [10, 10, 4, 4, 2, 1, 1] }\nsettle: 1\nmeasure: [vna.S21]\n"
                 "after: { vna.power: -90, vna.rf: off }\n")
    by = {s["group"].split(" = ")[1]: s for s in a["series"]}
    for p in ("-40 dBm", "-30 dBm", "-20 dBm"):   # 25 dB lines on 1.1 dB of noise or less
        s = by[p]
        assert s["kind"] == "peak" and "follows its shape" in s["summary"], (p, s["summary"])
        # no shape's Q nor background; a loaded Q from the half-power points only (0.3.63), near the test lab's
        assert not any(r["name"].startswith(("Q", "background")) and "half-power" not in r["name"]
                       for r in s["results"]), s["results"]
        if "Q" in s.get("params", {}):
            q, eq, _ = s["params"]["Q"]
            assert q == pytest.approx(4e9 / (0.37 * 2e6), abs=4 * eq + 0.05 * q), (p, s["params"])
    for s in a["series"]:
        noise = next((r["num"] for r in s["results"] if r["name"] == "noise (rms)"), None)
        assert noise is None or noise < 6, (s["group"], s["results"])   # at most the 5 dB the VNA adds
        assert "holds only 0%" not in " ".join(s["flags"]), s["flags"]
    assert "Q ≈" not in out and "steady" not in [by[p]["kind"] for p in ("-40 dBm", "-30 dBm", "-20 dBm")]


def odmr_rows(seed):
    """Erik's cw_odmr_zoom as the test lab's counter reads it: two lines 4 MHz apart under one dip, flattened where the
    flip probability saturates at 1, and Poisson counts."""
    rng = np.random.default_rng(seed)
    f = np.linspace(2.84e9, 2.90e9, 61)
    om = 5e6 * 10 ** (-5 / 20)
    flip = np.minimum(1.0, sum(om ** 2 / (om ** 2 + (f - c) ** 2 + 1e6 ** 2) for c in (2.868e9, 2.872e9)))
    mean = 2e5 * (1 - 0.1 * flip) * 0.5
    rate = (mean + rng.normal(0, np.sqrt(mean))) / 0.5
    ref = np.full(f.size, 5e4)
    sig = ref * (1 - 0.1 * flip)
    s, r = sig + rng.normal(0, np.sqrt(sig)), ref + rng.normal(0, np.sqrt(ref))
    return [{"i": i, "mw.frequency": x, "counter.contrast": a / b, "counter.rate": c}
            for i, (x, a, b, c) in enumerate(zip(f, s, r, rate))]


@pytest.mark.parametrize("seed", [0, 10, 11])
def test_a_clear_odmr_dip_in_the_count_rate_is_never_steady(seed):
    """Erik's cw_odmr_zoom (F077, F102): 'counter.rate: a possible dip at 2.87004 GHz (39.2σ, but it holds only 97% of
    the curve's variation)' and 'counter.rate [steady]: mean 1.9525e5, noise 501 counts/s' for a 2.0e5 → 1.79e5 dip."""
    a = analyze_run(odmr_rows(seed), [{"key": "mw.frequency", "unit": "Hz", "kind": "instrument"}],
                    [{"key": "counter.contrast", "unit": "", "kind": "scalar"},
                     {"key": "counter.rate", "unit": "counts/s", "kind": "scalar"}],
                    {"status": "done", "points": 61, "protocol": "cw"})
    rate = next(s for s in a["series"] if s["y"] == "counter.rate")
    assert rate["kind"] == "dip" and rate["params"]["center"][0] == pytest.approx(2.87e9, abs=1e6), rate["summary"]
    text = " ".join([rate["summary"]] + rate["flags"] + a["issues"])
    assert "possible" not in text and "noise-limited" not in text and "Q" not in rate["params"], text
    # (the two lines under the dip are two dips where the points resolve them: CW ODMR always tries a doublet, 0.3.62)
    # (0.3.64: or one flat-bottomed dip, where two overlapping lines beat one and neither is resolved)
    assert a["assessment"].startswith(("counter.contrast has a dip", "counter.contrast has two dips",
                                       "counter.contrast has a flat-bottomed dip")), a["assessment"]


def test_a_physical_resonance_is_still_a_lorentzian_with_its_q():
    """F059's other side: a resonance that is a Lorentzian in linear power, recorded in dB, is fitted as one, with its
    own Q and background (a Gaussian wins only a line that isn't one, as the test lab's)."""
    f = np.linspace(3.996e9, 4.004e9, 401)
    power = 1e-4 + (10 ** -1.5 - 1e-4) / (1 + (2 * (f - 4e9) / 800e3) ** 2)   # 25 dB on -40 dB, Q 5000
    y = 10 * np.log10(power) + np.random.default_rng(1).normal(0, 0.15, f.size)
    s = analyze_curve(f.tolist(), y.tolist(), "frequency", "vna.S21", "Hz", "dB")
    assert s["kind"] == "peak" and s["fit"]["model"] == "lorentzian", s["summary"]
    assert s["params"]["Q"][0] == pytest.approx(5000, rel=0.03) and s["params"]["background"][0] == \
        pytest.approx(-40, abs=1.5), s["params"]


@pytest.mark.parametrize("q", [40, 20])
def test_a_slightly_asymmetric_resonance_keeps_its_q(q):
    """F059's fix judged a line on its dB values alone (R² 0.98 there), and dropped the Q of a real resonance only a
    little asymmetric (a Fano q of 40 or 20), a Lorentzian in power to R² 0.999 and 0.995: 'no Lorentzian ... follows
    its shape (the closest, a lorentzian, tells 98% of the curve ...)'."""
    f = np.linspace(3.996e9, 4.004e9, 401)
    e = 2 * (f - 4e9) / 800e3
    power = 1e-4 + (1e-2 - 1e-4) * (q + e) ** 2 / ((1 + q * q) * (1 + e * e))   # 20 dB on -40 dB, Q 5000
    y = 10 * np.log10(power) + np.random.default_rng(1).normal(0, 0.05, f.size)
    s = analyze_curve(f.tolist(), y.tolist(), "frequency", "vna.S21", "Hz", "dB")
    assert s["kind"] == "peak" and "follows its shape" not in s["summary"], s["summary"]
    assert s["params"]["Q"][0] == pytest.approx(5000, rel=0.03), s["params"]


def test_a_clear_line_of_another_shape_is_never_noise_limited():
    """The rest of F013: a 20 dB Fano line (q = 4) on 0.05 dB of noise, whose closest Lorentzian holds 89 % of its power
    but 37 % of its dB trace, was 'vna.S21 is noise-limited (0.048 dB rms): no line clear enough of it to fit' and 'a
    possible peak ... (68.4σ, but it holds only 37% ...): average longer'."""
    f = np.linspace(3.996e9, 4.004e9, 401)
    e = 2 * (f - 4e9) / 800e3
    power = 1e-4 + (1e-2 - 1e-4) * (4 + e) ** 2 / (17 * (1 + e * e))
    y = 10 * np.log10(power) + np.random.default_rng(1).normal(0, 0.05, f.size)
    s = analyze_curve(f.tolist(), y.tolist(), "frequency", "vna.S21", "Hz", "dB")
    text = " ".join([s["summary"]] + s["flags"])
    assert s["kind"] == "peak" and "follows its shape" in s["summary"], s["summary"]
    assert "noise-limited" not in text and "possible" not in text and "verage longer" not in text, text
    assert s["unfollowed"].startswith("Fit the peak with a model that follows its shape (fit_run)"), s["unfollowed"]

# ------------------------------------------------------------------ read-backs and guards


def test_the_read_back_of_a_sets_target_is_checked_not_fitted_and_never_leads(rt):
    """Kenji's pp_delay_nonuniform (F026, F051): 'stage.position_actual is linear in delay_ps: slope 0.149895822 ±
    0.000000000 mm/1 (R² 1.0000)' led the assessment and the report, next 'The response is linear; extend the range
    to look for where it stops being linear': the stage's read-back of the position sets: worked out from delay_ps."""
    out, a = ran(rt, PUMP_PROBE)
    stage = next(s for s in a["series"] if s["y"] == "stage.position_actual")
    assert stage["kind"] == "tracking" and "is the read-back of stage.position" in stage["summary"], stage["summary"]
    assert not assessment(out).startswith("stage.position_actual") and "linear" not in next_step(out), out
    lead = next(s for s in a["series"] if s.get("lead"))
    assert lead["y"].startswith("lockin."), lead


def test_a_held_set_points_read_back_that_drifts_is_an_issue_not_no_problems_found(rt):
    """Ngozi's B12_MR_4K2_here (F126): 'tc.T_sample [relaxation]: ... final value 4.20107 K; amplitude -45.7 mK'
    beside 'All 11 points recorded; no problems found.': the thermometer under the setup's 4.2 K set point was still
    settling over the first points of the field sweep."""
    out, a = ran(rt, "plan: B12_MR_4K2_here\nsetup: {lockin.amplitude: 1.0, tc.heater_range: low, tc.setpoint: 4.2, "
                     "magnet.rate: 0.5}\nsweep:\n  magnet.B: {from: 0, to: 1, step: 0.1}\nsettle: 2\n"
                     "measure: [lockin.X, tc.T_sample, magnet.B_actual]\n"
                     "after: {magnet.B: 0, lockin.amplitude: 0, tc.setpoint: 1.6, tc.heater_range: off}\n")
    head = assessment(out)
    assert head.startswith("lockin.X rises as magnet.B²") and "no problems found" not in head, head
    assert re.search(r"tc\.T_sample: the read-back of tc\.setpoint, which the run held, went from 4\.1\d* K at the "
                     r"first point to 4\.(19|20)\d* K at the last: it had not settled", head), head


def test_a_held_set_points_read_back_that_the_sweep_drives_is_a_finding_not_unsettled():
    """The other side of F126: a thermometer the swept laser heats (20 mK per mW, the heater off) was 'the read-back of
    tc.setpoint, which the run held, went from 1.602 K ... to 2.601 K: it had not settled ...; let it settle', and could
    no longer lead: waiting settles no reading the sweep itself drives. Settling is a relaxation."""
    rng = np.random.default_rng(2)
    rows = [{"laser.power": float(p), "tc.T_sample": 1.6 + 0.02 * p + rng.normal(0, 0.002),
             "laser.P_detected": 0.5 * p + rng.normal(0, 0.001)} for p in np.arange(0, 50.01, 2.5)]
    a = analyze_run(rows, [{"key": "laser.power", "unit": "mW", "kind": "instrument"}],
                    [{"key": "tc.T_sample", "unit": "K", "kind": "scalar"},
                     {"key": "laser.P_detected", "unit": "mW", "kind": "scalar"}],
                    {"status": "done", "points": len(rows)}, readbacks={"tc.setpoint": "tc.T_sample"})
    assert a["assessment"].startswith("tc.T_sample is linear in laser.power: slope 0.0199"), a["assessment"]
    assert "had not settled" not in a["assessment"] and "no problems found" in a["assessment"], a["assessment"]


def test_a_gate_breakdown_is_never_asked_for_a_finer_step_and_a_settling_thermometer_never_leads(rt):
    """Sam's push_the_gate (F036, F068): 'Issue: smu.I: the step is under-resolved ... use a step <= 62.5 mV between
    11.31 V and 12.81 V' through the gate's breakdown (the docs: the leakage that guards a sweep is never told to go
    further), and the headline 'tc.T_sample falls exponentially with smu.V ... 1/e over 1.42 V' of a thermometer still
    cooling after the run before."""
    ran(rt, "plan: warm\nsetup: {tc.heater_range: low, tc.setpoint: 3}\ntime: {every: 5, for: 60}\n"
            "measure: [tc.T_sample]\n")
    out, a = ran(rt, "plan: push_the_gate\nsetup: {tc.heater_range: off, smu.compliance_I: 1.0e-9, smu.output: on}\n"
                     "sweep: {smu.V: {from: 0, to: 14, step: 0.25}}\nsettle: 2\nmeasure: [smu.I, tc.T_sample]\n"
                     "after: {smu.V: 0, smu.output: off}\n")
    head, nxt = assessment(out), next_step(out)
    # the guard now trips where the leakage reaches the compliance it equals (F006), so the run stops at the breakdown;
    # the trip is said first, before any fit (Sam's F050, 0.3.61)
    assert head.startswith("Stopped at smu.V = 12") and "smu.I reached its 1 nA guard" in head, head
    text = " ".join([head, nxt] + a["issues"])
    assert "use a step" not in text and "check range or sensitivity" not in text and "Refine" not in nxt, text
    assert nxt.startswith("smu.V tripped at 12") and "check the device before going further" in nxt, nxt
    thermo = next(s for s in a["series"] if s["y"] == "tc.T_sample")
    # its heater off: free, never "the read-back of tc.setpoint, which the run held" (0.3.64 runtruth, W048)
    assert thermo["kind"] == "relaxation" and "nothing held it (tc.heater_range off)" in " ".join(a["issues"]) and \
        "the read-back of tc.setpoint" not in " ".join(a["issues"]), a["issues"]
    # the scan report's key numbers are the leakage's, never the thermometer's
    from labharness.agent.runtime import event_line
    from labharness.reports import Collector
    from labharness.reports.chart import picks
    from labharness.reports.pdf import _key_result
    part = Collector(rt.runs, rt.lab, lambda r: None, lambda: [], event_line).run(re.match(r"run (\S+) ", out).group(1),
                                                                                [])
    key = picks(part.results, part.guards, part.settling)
    assert key[0][2] == "smu.I" and "tc.T_sample" not in [q for _, _, q in key], key
    # an aborted run's key result is where and why it stopped, as its assessment says it first: the runs table and
    # the device and master reports' indexes give its RunResult's alike (0.3.62)
    assert _key_result(part).startswith("Stopped at smu.V = 12") and "1 nA guard" in _key_result(part), \
        _key_result(part)


@pytest.mark.parametrize("lock", ["flat", "rising"])
def test_a_straight_leakage_at_its_compliance_is_never_told_to_go_further(lock):
    """A gate leakage that rises as a line up to its 1 nA compliance and sits there: with its clipping flag reworded
    for a guard, the next step was the ohmic leakage's 'work within it, and go further only as far as the measurement
    needs', or, with a lock-in's line leading, 'extend the range'."""
    rng = np.random.default_rng(1)
    rows = [{"smu.V": float(v), "smu.I": min(1e-9, 75e-12 * v + rng.normal(0, 2e-12)),
             "lockin.X": (1e-6 if lock == "flat" else 1e-7 * v) + rng.normal(0, 1e-9)}
            for v in np.arange(0, 14.01, 0.25)]
    a = analyze_run(rows, [{"key": "smu.V", "unit": "V", "kind": "instrument"}],
                    [{"key": "smu.I", "unit": "A", "kind": "scalar"},
                     {"key": "lockin.X", "unit": "V", "kind": "scalar"}],
                    {"status": "done", "points": len(rows), "guards": ["smu.I"]})
    assert any("smu.I sits at 1 nA for 3 points: at a limit" in i for i in a["issues"]), a["issues"]
    assert a["next"].startswith("Check the device before going further: smu.I, which guards smu.V, sits at a limit"), \
        a["next"]
    assert "further only as far" not in a["next"] and "extend the range" not in a["next"], a["next"]

# ------------------------------------------------------------------ a run's rows: the one that shows most leads


def test_a_gate_maps_headline_is_its_strongest_slice_and_names_it():
    """Tomás's MR_gate_map_2K (F140): 'lockin.X rises as magnet.B_actual² from 1.022 uV ... +7% at 2 T (quadratic
    fit, R² 0.9753)', the -8 V slice, the map's dullest; the 0 V slice rose 80%. The field ramps up and down, read
    back between the way up's values: sorted, its points are unevenly spaced, and the steepest slice's point-to-point
    noise came out six times too high (+55% at 4 V led)."""
    rng = np.random.default_rng(5)
    rows = []
    up = np.linspace(0, 2, 31)
    for v, share in ((-8, 0.07), (-4, 0.19), (0, 0.8), (4, 0.55), (8, 0.14)):
        for b in np.concatenate([up, (up[:-1] + 0.02)[::-1]]):
            level = 1e-6 * (1 + 1.9 * math.exp(-(v / 3) ** 2))
            rows.append({"smu.V": v, "magnet.B": float(b),
                         "lockin.X": level * (1 + share * (b / 2) ** 2) + rng.normal(0, 3e-9)})
    a = analyze_run(rows, [{"key": "smu.V", "unit": "V", "kind": "instrument"},
                           {"key": "magnet.B", "unit": "T", "kind": "instrument"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"}], {"status": "done", "points": len(rows)})
    assert a["assessment"].startswith("lockin.X (smu.V = 0 V) rises as magnet.B² from 2.9"), a["assessment"]
    assert "+80% at magnet.B = 2 T" in a["assessment"], a["assessment"]
    (lead,) = [s for s in a["series"] if s.get("lead")]
    assert lead["group"] == "smu.V = 0 V", lead["group"]
    assert [s["group"] for s in a["series"]][:2] == ["smu.V = -8 V", "smu.V = -4 V"]   # the rows keep their order
    by = {s["group"]: s for s in a["series"]}
    # each slice's noise is taken along each way of its ramp, never across the two (0.3.63: Mei's "signal / noise 110"
    # of a 15000 line), so the steepest slice's is the simulated 3 nV, no longer six times it
    assert all(1.5e-9 < s["scatter"] < 6e-9 for s in by.values()), {g: s["scatter"] for g, s in by.items()}

# ------------------------------------------------------------------ the next step follows the protocol that ran


@pytest.mark.parametrize("protocol, then", [("pulsed_odmr", "Use a line's center (2.870"),
                                            ("cw", "Set the microwave to a line's center (2.870")])
def test_the_next_step_after_odmr_follows_the_protocol_that_ran(protocol, then):
    """Erik's pulsed_odmr_pi92 (F106): 'next: Set the microwave to a line's center ... for the pulsed measurements',
    after a pulsed measurement that had its π pulse; after CW ODMR the Rabi comes next."""
    rng = np.random.default_rng(3)
    f = np.linspace(2.855e9, 2.885e9, 61)
    rows = [{"i": i, "mw.frequency": x, "counter.contrast": 1 - 0.1 / (1 + ((x - 2.87e9) / 5e6) ** 2) +
             rng.normal(0, 0.004)} for i, x in enumerate(f)]
    a = analyze_run(rows, [{"key": "mw.frequency", "unit": "Hz", "kind": "instrument"}],
                    [{"key": "counter.contrast", "unit": "", "kind": "scalar"}],
                    {"status": "done", "points": 61, "protocol": protocol})
    assert a["series"][0]["kind"] == "dip" and a["next"].startswith(then), a["next"]
    assert "for the pulsed measurements" not in a["next"]
    assert ("Ramsey, Hahn echo and T1" in a["next"]) == (protocol == "pulsed_odmr") and \
        ("Rabi" in a["next"]) == (protocol == "cw"), a["next"]


def test_fit_run_gives_an_odmr_line_no_resonators_q(rt):
    """Erik's pulsed_odmr_pi92 (F106): fit_run's Lorentzian on the spin line listed 'Q (center/FWHM) = 262', though an
    ODMR line is told by its FWHM and contrast, never a resonator's Q."""
    from labharness import datatools
    out, _ = ran(rt, "plan: cw_odmr\nsetup: {laser.emission: on, laser.shutter: open, laser.power: 2, mw.output: on, "
                     "mw.power: 0, pg.protocol: cw, pg.running: on}\n"
                     "sweep: {mw.frequency: {from: 2.84e9, to: 2.90e9, points: 61}}\n"
                     "measure: [counter.signal, counter.reference, counter.contrast]\nafter: {pg.running: off}\n")
    _, text = datatools.fit_run(rt, re.match(r"run (\S+) ", out).group(1), "lorentzian", y="counter.contrast",
                                keep=False)
    assert "fwhm" in text.lower() and "Q (center/FWHM)" not in text, text

# ------------------------------------------------------------------ an imported table's sweep


def test_an_imported_tables_swept_field_is_its_axis_not_the_clock(rt, tmp_path):
    """Ngozi's Messung_B12_MR_4K2_Juelich.csv (F057): B from -2000 to 2000 mT in equal steps beside the date and time
    the file kept, and every column was fitted against the clock: 'curvature (1.79466 ± 0.00067)e-5 kOhm/s²; change at
    datum = 400 s 26.01 %', the report's key result."""
    pytest.importorskip("h5py")
    from labharness import rundata
    lines = ["Messprogramm MR-Mess 1.7;;;;;", "Probe;B12;;;;", "Datum;Uhrzeit;B (mT);R (kOhm);T_Probe (K);Status"]
    rng = np.random.default_rng(5)
    for k in range(41):
        b = (-2000 + 100 * k) / 1000
        r, t = 2.76 * (1 + 0.065 * b * b) + rng.normal(0, 4e-4), 4.2 + rng.normal(0, 0.002)
        lines.append("03.04.2017;22:%02d:%02d;%d;%s;%s;OK" % ((10 * k) // 60, (10 * k) % 60, -2000 + 100 * k,
                                                             ("%.6f" % r).replace(".", ","),
                                                             ("%.3f" % t).replace(".", ",")))
    path = tmp_path / "Messung_B12_MR_4K2_Juelich.csv"
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("cp1252"))
    out = rt.import_data(str(path))
    run_id = re.search(r" as run (\S+): ", out).group(1)
    head = assessment(out)
    assert re.match(r"r rises as b² from 2\.76 kΩ", head), head   # its columns by their own names (0.3.62), kOhm as kΩ (0.3.63)
    assert "datum" not in head and "/s" not in out, out
    # since 0.3.62 the import makes the field the run's x itself, and says so: the one column that moves one way
    assert "x: b (mT), which moves one way through the file, from -2000 to 2000 mT" in out, out
    axes = rundata.load(rt._run_dir(run_id), with_rows=False).columns["axes"]
    assert [a["key"] for a in axes] == ["b"]
    # its plot (the report's, look_at's) and fit_run go by the same axis: a fit in mT once lay across a plot against
    # datum in s, and fit_run fitted against the clock
    from labharness import datatools
    chart = next(c for c in rt._collector().run(run_id, []).charts if c.title == "r")
    assert chart.x_key == "b" and chart.x_unit == "mT", (chart.x_key, chart.x_unit)
    for s in chart.series:
        xs = [x for x in s.xs if x is not None]
        assert min(xs) >= -2000.5 and max(xs) <= 2000.5, (s.name, min(xs), max(xs))
    _, text = datatools.fit_run(rt, run_id, "quadratic", y="r", keep=False)
    assert "r vs b" in text, text


def test_an_imported_tables_row_counter_is_never_its_sweep(rt, tmp_path):
    """A log whose rows are numbered (Nr 1, 2, 3 ... beside B from -2000 to 2000 mT) took the counter, the first
    column to step evenly, for the sweep: 'mr_log.r rises quadratically on both sides of a minimum of 2.76 kOhm at
    mr_log.nr = 21.0012', with the field itself 'linear in' the counter."""
    lines = ["Datum;Uhrzeit;Nr;B (mT);R (kOhm)"]
    rng = np.random.default_rng(5)
    for k in range(41):
        b = (-2000 + 100 * k) / 1000
        lines.append("03.04.2017;22:%02d:%02d;%d;%d;%s" % ((10 * k) // 60, (10 * k) % 60, k + 1, -2000 + 100 * k,
                                                           ("%.6f" % (2.76 * (1 + 0.065 * b * b) +
                                                                      rng.normal(0, 4e-4))).replace(".", ",")))
    path = tmp_path / "mr_log.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    head = assessment(rt.import_data(str(path)))
    assert re.match(r"r rises as b² from 2\.76 kΩ", head), head   # its columns by their own names (0.3.62), kOhm as kΩ (0.3.63)
    assert not re.search(r"\bnr\b", head), head

# ------------------------------------------------------------------ a parabola that doesn't follow the curve


def test_a_parabola_on_a_peaks_flank_is_no_curvature_and_the_next_step_widens(rt):
    """Prof. Adeyemi's gate_sweep_D7 (F066): 0 to 1.4 V on the flank of the peak at 1.5 V read 'curving (quadratic fit,
    R² 0.9968) ... no problems found; next, see how its curvature changes with a second parameter', and 'curvature
    2.00 µV/V²' became the device report's headline, though the plot showed S-shaped residuals."""
    out, a = ran(rt, "plan: gate_sweep_D7\nsetup: {lockin.amplitude: 0.01, lockin.tc: 0.1, smu.output: on}\n"
                     "sweep: {smu.V: {from: 0, to: 1.4, step: 0.05}}\nsettle: 0.5\nmeasure: [lockin.X, lockin.Y, smu.I]\n"
                     "after: {smu.V: 0, smu.output: off, lockin.amplitude: 0}\n")
    head, nxt = assessment(out), next_step(out)
    assert head.startswith("lockin.X rises with smu.V from ") and "no problems found" not in head, head
    assert "a parabola doesn't follow its shape closely" in head and "curvature" not in nxt, (head, nxt)
    assert nxt.startswith("It curves without turning inside the sweep: widen smu.V beyond 0 V to 1.4 V"), nxt
    x = next(s for s in a["series"] if s["y"] == "lockin.X")
    assert not any(r["name"] == "curvature" for r in x["results"]) and "curvature" not in x["params"], x["results"]


def test_a_parabola_that_follows_the_curve_keeps_its_curvature():
    """The other side of F066: a magnetoresistance that is B² (and a curving fall that a parabola follows) keeps its
    curvature, and a curve that only bends toward one end is told where to widen."""
    rng = np.random.default_rng(2)
    b = np.linspace(0, 2, 61)
    mr = analyze_curve(b.tolist(), (2.9e-6 * (1 + 0.2 * b ** 2) + rng.normal(0, 3e-9, b.size)).tolist(), "magnet.B",
                       "lockin.X", "T", "V")
    assert mr["kind"] == "quadratic" and "curvature" in mr["params"] and not mr["flags"], (mr["summary"], mr["flags"])
    t = np.linspace(2, 19, 51)
    rt_ = analyze_curve(t.tolist(), (2900 - 40 * t + 0.6 * t ** 2 + rng.normal(0, 1, t.size)).tolist(), "tc.T_sample",
                        "R", "K", "Ω")
    assert "curvature" in rt_["params"] and rt_["turns_beyond"] == "past 19 K", rt_


def test_a_parabola_that_turns_near_an_end_of_the_sweep_is_never_told_it_turns_beyond_it():
    """A minimum at 1 V of a sweep from 0 to 10 V, with 4 points before it, was 'It curves without turning inside the
    sweep: widen smu.V below 0 V': the turn lies inside the sweep."""
    rng = np.random.default_rng(3)
    v = np.arange(0, 10.01, 0.25)
    rows = [{"smu.V": float(x), "lockin.X": 1e-6 * (1 + 0.05 * (x - 1) ** 2) + rng.normal(0, 2e-9)} for x in v]
    a = analyze_run(rows, [{"key": "smu.V", "unit": "V", "kind": "instrument"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"}], {"status": "done", "points": len(rows)})
    (s,) = a["series"]
    assert s["kind"] == "quadratic" and s["params"]["vertex"][0] == pytest.approx(1, abs=0.05), s["summary"]
    assert "without turning inside the sweep" not in a["next"] and not s.get("turns_beyond"), a["next"]
