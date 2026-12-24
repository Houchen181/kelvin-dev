"""Round 4's analysis findings (0.3.63, Analysis II): never confidently wrong on standard data. Each class is decided
in one place and tested as a class (a bank of synthetic data with known truth over seeds, noise levels and shapes),
then on the virtual lab as the personas ran it, then once per finding (its docstring naming the persona).

Classes: a line is weighed against a parabola (analyze_curve.bends); a line in a noisy trace is found without a model
and a spike never makes one (analysis._extreme_line, NOISY_DB); rows told different ways compare by their centre
(_trend); a forced model says why each row fails (unfounded); a misfit is never "noise" (fitting.systematic_misfit);
a map's edge or a coarse step makes no spot (analyze_map); next steps respect the lab's watches, interlocks, Hands on
the sample, a leakage guard and a pump (lab_edges, _within_lab, dark); noise is taken per way of a there-and-back
sweep, a settling reading is the run's start, a negative value changes in size, a turn among tied rows is said as
tied; a saturation curve is told as one, a time plan against real time."""
import json
import math
import re

import pytest

np = pytest.importorskip("numpy")

from labharness import ScriptedApprover, fitting  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from labharness.analysis import (_trend, analyze_curve, analyze_map, analyze_run, dark,  # noqa: E402
                                 lab_edges, NOISY_DB)
from simlab import build_virtual_lab  # noqa: E402
from test_script_runs import folder, lab  # noqa: E402,F401 (fixtures: a lab script on the simulated lab)

S21 = {"key": "vna.S21", "unit": "dB", "kind": "trace", "x_unit": "Hz"}
POWER = [{"key": "vna.power", "unit": "dBm", "kind": "instrument"}]
DONE = {"status": "done"}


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


def confidently_wrong(a, words):
    """Something wrong said beside "no problems found"."""
    return any(w in a["assessment"] for w in words) and "no problems found" in a["assessment"]

# ================================================================== class 1: a line is weighed against a parabola


def parabola_far_from_vertex(seed, n=400, noise=0.37):
    """Tomás's MR upsweep: R = R0 (1 + 0.2 B²) from 1.5 T to 2.5 T, its vertex outside the sweep."""
    rng = np.random.default_rng(seed)
    b = np.linspace(1.5, 2.5, n)
    return b, 2877.0 * (1 + 0.2 * b * b) + rng.normal(0, noise, n)


def sparse_rt(seed):
    """Hana's cooldown: 9 points unevenly spaced in T (a ramp sampled every 10 s), R = 300 - 4.22 T + 0.0707 T²."""
    rng = np.random.default_rng(seed)
    t = np.array([18.95, 10.7, 7.1, 5.46, 4.0, 3.2, 2.6, 2.3, 2.08])
    return t, 300 - 9.0 * t + 0.2 * t * t + rng.normal(0, 0.08, t.size)


@pytest.mark.parametrize("seed", range(4))
def test_bank_a_parabola_is_never_linear_however_high_the_lines_r2(seed):
    x, y = parabola_far_from_vertex(seed)
    s = analyze_curve(x.tolist(), y.tolist(), "magnet.B", "R_xx", "T", "Ω")
    assert s["kind"] == "quadratic" and "linear" not in s["summary"], s["summary"]
    # nine points a parabola and an exponential tell alike: either, or ambiguous between the two, never a line
    x, y = sparse_rt(seed)
    s = analyze_curve(x.tolist(), y.tolist(), "tc.T_sample", "R_xx", "K", "Ω")
    assert s["kind"] in ("quadratic", "ambiguous") and "linear" not in s["summary"], s["summary"]
    if s["kind"] == "ambiguous":
        assert set(s["ambiguous"]) == {"quadratic", "exponential"}, s["ambiguous"]


@pytest.mark.parametrize("seed", range(4))
def test_bank_a_straight_line_stays_a_line(seed):
    rng = np.random.default_rng(seed)
    x = np.linspace(-1, 1, 41)
    s = analyze_curve(x.tolist(), (2.0 + 3.0 * x + rng.normal(0, 0.01, x.size)).tolist(), "smu.V", "smu.I", "V", "A")
    assert s["kind"] == "linear", s["summary"]
    assert s["params"]["slope"][0] == pytest.approx(3.0, abs=5 * s["params"]["slope"][1])

# ================================================================== class 2: a line in a noisy trace


def vna_row(noise, seed, span=8e6, n=401, center=4e9, height=25.0):
    """The test lab's resonance: a 25 dB Lorentzian in dB, 2 MHz wide, on -40 dB, with this much noise per point."""
    rng = np.random.default_rng(seed)
    f = np.linspace(4e9 - span / 2, 4e9 + span / 2, n)
    return f, -40 + height / (1 + (2 * (f - center) / 2e6) ** 2) + rng.normal(0, noise, n)


@pytest.mark.parametrize("noise", [0.05, 1.0, 3.0, 5.0])
@pytest.mark.parametrize("seed", range(5))
def test_bank_a_25_db_line_is_found_at_every_noise_and_placed_within_its_error(noise, seed):
    f, y = vna_row(noise, seed)
    s = analyze_curve(f.tolist(), y.tolist(), "frequency", "vna.S21", "Hz", "dB")
    assert s["kind"] == "peak", (noise, seed, s["summary"])
    c, e, _ = s["params"]["center"]
    assert abs(c - 4e9) <= 4 * e + 2e3, (noise, seed, c, e)
    if noise >= NOISY_DB:   # no shape's width or Q from a trace this noisy, and no fit on power drawn
        assert "hides its shape" in s["summary"] and not s.get("fit"), s["summary"]
        assert not any(r["name"].startswith(("FWHM", "Q")) for r in s["results"]), s["results"]


@pytest.mark.parametrize("seed", range(6))
def test_bank_rows_at_the_same_noise_read_alike(seed):
    """Priya (F062, F129): rows at the same 5 dB noise read peak, steady or noise-limited by chance."""
    kinds = set()
    for k in range(4):
        f, y = vna_row(5.0, 10 * seed + k)
        kinds.add(analyze_curve(f.tolist(), y.tolist(), "frequency", "vna.S21", "Hz", "dB")["kind"])
    assert kinds == {"peak"}, kinds


@pytest.mark.parametrize("seed", range(6))
def test_bank_a_spike_in_noise_is_never_a_line(seed):
    """Aisha (W062): a single point 20 dB up on 4.6 dB of noise headed a row as its "peak" and made a 74 kHz shift."""
    rng = np.random.default_rng(seed)
    f = np.linspace(3.996e9, 4.004e9, 801)
    y = -38 + rng.normal(0, 4.6, f.size)
    y[300] += 20
    s = analyze_curve(f.tolist(), y.tolist(), "frequency", "vna.S21", "Hz", "dB")
    assert s["kind"] not in ("peak", "dip"), s["summary"]


AISHA = ("plan: res_power_fine_100Hz\nsetup: {vna.f_start: 3.996 GHz, vna.f_stop: 4.004 GHz, vna.points: 801, "
         "vna.ifbw: 100 Hz, vna.rf: on}\nsweep:\n  vna.power: {from: -60, to: -10, step: 5}\nmeasure: [vna.S21]\n"
         "after: {vna.rf: off, vna.power: -90}\n")


@pytest.mark.parametrize("seed", [1, 2, 4])
def test_aisha_w062_no_row_of_her_power_sweep_is_headed_by_its_noise(tmp_path, seed):
    """Aisha (W062), the case itself (review, 0.3.63: the bank above has a spike but no line beside it): her power
    sweep's -45 dBm row was headed by one noise spike, 'the vna.S21 peak center shifts by -74 ± 18 kHz' of a line
    that never moved. Every row's centre is the line's, within its error, and no trend shifts it."""
    from labharness import rundata
    pytest.importorskip("h5py")
    rt = LabRuntime(build_virtual_lab(seed=seed), ScriptedApprover([True] * 50), tmp_path / "data")
    rt.auto_report = "off"
    out = rt.run(AISHA)
    a = rundata.load(rt._run_dir(re.match(r"run (\S+) ", out).group(1))).analysis
    for s in a["series"]:
        c, e, _ = s["params"]["center"]
        assert s["kind"] == "peak" and abs(c - 4e9) <= 4 * e + 5e3, (s["group"], s["summary"])
    assert not any("shifts by" in t for t in a["trends"]), a["trends"]


def wide_dip(seed):
    """Erik's pulsed ODMR: a power-broadened dip 30 MHz wide in a 16 MHz window, on 2 % noise per point."""
    rng = np.random.default_rng(seed)
    f = np.linspace(2.862e9, 2.878e9, 81)
    return f, 0.98 - 0.3 / (1 + ((f - 2.870e9) / 15e6) ** 2) + rng.normal(0, 0.02, f.size)


@pytest.mark.parametrize("seed", range(4))
def test_bank_a_dip_wider_than_its_window_is_a_dip_to_widen_never_noise(seed):
    """Erik (F017, W021): a pulsed-ODMR dip on 2 % noise per point, wider than its 16 MHz window, was 'noise-limited
    ... average longer'."""
    f, contrast = wide_dip(seed)
    s = analyze_curve(f.tolist(), contrast.tolist(), "mw.frequency", "counter.contrast", "Hz", "",
                      protocol="pulsed_odmr")
    assert s["kind"] == "dip" and "wider than the sweep" in s["summary"], s["summary"]
    assert s["params"]["center"][0] == pytest.approx(2.870e9, abs=max(4 * s["params"]["center"][1], 0.5e6))


def power_rows(noises, seed):
    rows = []
    for i, (p, noise) in enumerate(noises):
        f, y = vna_row(noise, 100 * seed + i)
        rows.append({"i": i, "vna.power": p, "vna.S21": y.tolist(), "vna.S21.axis": [float(f[0]), float(f[-1])]})
    return rows


@pytest.mark.parametrize("seed", range(3))
def test_bank_a_power_sweeps_trend_compares_every_row_that_shows_the_line(seed):
    """Priya (F007, F027, W025): rows told by another shape read 'no peak inside the sweep ... it moves out of the
    window'; the line never moved."""
    rows = power_rows([(-80, 5.0), (-70, 5.0), (-60, 3.0), (-50, 1.5), (-40, 0.5), (-30, 0.15), (-20, 0.05)], seed)
    a = analyze_run(rows, POWER, [S21], dict(DONE, points=7))
    (trend,) = a["trends"]
    assert "inside the sweep" not in trend and "shifts by" not in trend and "noise-limited" not in trend, trend
    assert "from vna.power = -80 dBm to -20 dBm" in trend, trend
    assert "moves out" not in a["next"], a["next"]
    assert all(s["kind"] == "peak" for s in a["series"]), [s["kind"] for s in a["series"]]

# ================================================================== class 3: a forced model says why


def test_bank_a_forced_model_says_why_each_row_fails_and_never_no_problems_found():
    """Priya (F008, F029, W030, Q110): with a forced Lorentzian 6 of 7 rows were a bare '[no fit]' and the noisiest
    row's 'Q ≈ 5997 ... no problems found' headed the run."""
    rows = power_rows([(-80, 5.0), (-70, 3.2), (-60, 1.5), (-50, 1.0), (-40, 0.5), (-30, 0.3), (-20, 0.15)], 1)
    a = analyze_run(rows, POWER, [S21], dict(DONE, points=7), force="lorentzian")
    failed = [s for s in a["series"] if s["kind"] == "no fit"]
    assert failed and all(s.get("why") for s in failed), [(s["group"], s.get("why")) for s in a["series"]]
    assert "no problems found" not in a["assessment"], a["assessment"]
    assert any("the lorentzian model asked for describes" in i for i in a["issues"]), a["issues"]
    noisy = next(s for s in a["series"] if s["group"].endswith("-80 dBm"))
    assert noisy["kind"] == "no fit" and "spikes" in noisy["why"], noisy.get("why")


def test_the_reply_lists_a_rows_reason_and_every_row():
    """Priya (F204): 13 rows, 12 listed, the -50 dBm one never said; the rows said '[no fit]' with no reason."""
    from labharness.agent.runtime import LabRuntime as R
    a = {"assessment": "x", "next": "y", "series": [
        {"y": "vna.S21", "group": "vna.power = -70 dBm", "kind": "no fit", "why": "its noise puts spikes ...",
         "results": [{"name": "noise (rms, point to point)", "value": "5 dB"}]}]}
    lines = R._analysis_lines(a)
    assert "[no fit]: its noise puts spikes" in lines[2], lines
    rows = power_rows([(-80 + 5 * k, 0.1) for k in range(13)], 0)
    out = analyze_run(rows, POWER, [S21], dict(DONE, points=13))
    # since 0.3.64 every row is looked at while time allows (Aisha, F321), and one left out is named by its loop
    assert len(out["series"]) == 13 and not any("of its 13" in i for i in out["issues"]), out["issues"]
    import labharness.analysis as analysis_module
    spare, analysis_module.TRACE_SPARE = analysis_module.TRACE_SPARE, 0.0
    try:
        out = analyze_run(rows, POWER, [S21], dict(DONE, points=13))
    finally:
        analysis_module.TRACE_SPARE = spare
    assert any("12 of its 13 rows (not at vna.power = " in i for i in out["issues"]), out["issues"]

# ================================================================== class 4: a misfit is never noise


def test_bank_a_monotonic_misfit_is_never_parameters_that_describe_noise():
    """Prof. Haines (W066, Y084): a power law on five points falling 25 %, leaving 221 Ω of curvature, was 'not
    significant ... the parameters describe noise'."""
    m = fitting.expression_model("a*x**p")
    r = fitting.fit(m, [2.0002, 5.0002, 10.0002, 14.9993, 19.0003], [9616.2, 9090.0, 8332.6, 7690.0, 7245.7],
                    start={"a": 10000, "p": -0.1}, x_unit="K", y_unit="Ohm")
    said = " ".join(r["warnings"])
    assert "describe noise" not in said and "doesn't describe these points" in said, said
    assert r.get("misfit")


@pytest.mark.parametrize("seed", range(4))
def test_bank_a_fit_to_pure_noise_still_says_it_describes_noise(seed):
    rng = np.random.default_rng(seed)
    x = np.linspace(-5, 5, 41)
    r = fitting.fit(fitting.MODELS["lorentzian"](), x, rng.normal(0, 1, x.size))
    if r["p_flat"] is not None and r["p_flat"] > fitting.SIGNIFICANT:
        assert any("describe noise" in w for w in r["warnings"]) and not r.get("misfit"), r["warnings"]

# ================================================================== class 5: maps


def gate_field_map(v_step, b_step, seed=0):
    """Tomás's gate x field map: R_xx a Lorentzian in the gate at 1.5 V (FWHM 1.6 V) times (1 + 0.2 B²)."""
    rng = np.random.default_rng(seed)
    v = np.arange(-8, 8.001, v_step)
    b = np.arange(-1, 1.001, b_step)
    z = np.array([[(1e3 + 8.7e3 / (1 + ((vv - 1.5) / 0.8) ** 2)) * (1 + 0.2 * bb * bb) for bb in b] for vv in v])
    return v, b, z + rng.normal(0, 1.0, z.shape)


def test_bank_a_coarse_gate_field_map_is_no_spot_and_states_no_gaussian_centre():
    """Tomás (F033, W014, W015, Y017): 'a spot at magnet.B = -986 ± 90 mT, smu.V = 1.708 ± 0.018 V ... widen it',
    a ridge along the gate rising as B² at every gate, its CNP 11 errors off."""
    v, b, z = gate_field_map(2.0, 0.1)
    s = analyze_map(v.tolist(), b.tolist(), z, {"key": "magnet.B", "unit": "T"}, {"key": "smu.V", "unit": "V"},
                    {"key": "R_xx", "unit": "Ω"})
    assert s["kind"] not in ("spot", "spots", "dark spot"), s["summary"]
    assert "widen it" not in " ".join(s["flags"]), s["flags"]
    m = re.search(r"smu\.V = ([\d.]+) ± ([\d.]+) V", s["summary"])
    if m:   # where it says where along the coarse axis, its error covers the truth
        assert abs(float(m.group(1)) - 1.5) <= 3 * float(m.group(2)), s["summary"]


def test_bank_a_real_localised_spot_is_still_a_spot():
    rng = np.random.default_rng(4)
    x = np.linspace(-5, 5, 41)
    y = np.linspace(-5, 5, 41)
    z = np.array([[1e4 * math.exp(-((xx - 1) ** 2 + (yy + 2) ** 2) / 0.8) for xx in x] for yy in y])
    s = analyze_map(y.tolist(), x.tolist(), z + rng.normal(0, 30, z.shape), {"key": "stage.x", "unit": "mm"},
                    {"key": "stage.y", "unit": "mm"}, {"key": "counter.rate", "unit": "counts/s"})
    assert s["kind"] == "spot", s["summary"]
    assert s["params"]["center"][0] == pytest.approx(1.0, abs=0.1)

# ================================================================== class 6: advice that respects the lab


def test_lab_edges_say_the_watch_and_the_interlock_where_their_drive_is_up(rt):
    """Wei (W059, W060, F158, Q206): 'widen tc.setpoint past 19.5 K' under the 20 K watch; 'extend the range' of a 2 T
    R(T) into the magnet's interlock (T_sample < 10 K)."""
    axes = [{"key": "tc.setpoint", "unit": "K"}]
    edges = lab_edges(rt.gate, axes, {"magnet.B": 2.0}, {})
    assert edges["tc.setpoint"]["above"][0] == 10 and "interlock on magnet.B" in edges["tc.setpoint"]["above"][1]
    edges = lab_edges(rt.gate, axes, {"magnet.B": 0.0}, {"magnet.B": 0.0})
    assert edges["tc.setpoint"]["above"][0] == 20 and "watch on tc.T_sample" in edges["tc.setpoint"]["above"][1]


def rt_rows(t_hi, seed=0, field=0.0):
    rng = np.random.default_rng(seed)
    t = np.arange(2.0, t_hi + 0.01, 0.5)
    return [{"i": i, "tc.setpoint": float(x), "magnet.B": field,
             "lockin.X": float(3e-5 - 4e-7 * x + 7e-9 * x * x + rng.normal(0, 2e-10))} for i, x in enumerate(t)]


def test_bank_next_steps_never_cross_a_watch_or_an_interlock(rt):
    x = [{"key": "tc.setpoint", "unit": "K", "kind": "instrument"}]
    meas = [{"key": "lockin.X", "unit": "V", "kind": "scalar"}]
    for t_hi, setup, edge in ((19.5, {"magnet.B": 0.0}, "20 K"), (9.0, {"magnet.B": 2.0}, "10 K")):
        meta = dict(DONE, edges=lab_edges(rt.gate, x, setup, setup))
        a = analyze_run(rt_rows(t_hi), x, meas, meta)
        assert re.search(r"\b(widen|extend)\b", a["next"]) is None or edge in a["next"], a["next"]


def test_hands_on_the_sample_is_said_in_the_next_step_and_for_no_signal():
    """Jordan (W004, F270, Q020): 'Stable: go ahead with the measurement' with Hands on the sample locked, and 'No
    signal: raise the excitation' when the lock held the smu at safe."""
    rng = np.random.default_rng(1)
    hands = "Jordan Patel has hands on the sample (since 19:55)"
    t = [{"i": i, "time": 10.0 * i, "tc.T_sample": float(1.6 + rng.normal(0, 0.001))} for i in range(20)]
    a = analyze_run(t, [{"key": "time", "unit": "s", "kind": "time"}],
                    [{"key": "tc.T_sample", "unit": "K", "kind": "scalar"}], dict(DONE, hands_on=hands))
    assert a["next"].startswith(hands) and "until it is unlocked" in a["next"], a["next"]
    i = [{"i": k, "time": 10.0 * k, "smu.I": float(rng.normal(0, 7e-15))} for k in range(20)]
    a = analyze_run(i, [{"key": "time", "unit": "s", "kind": "time"}],
                    [{"key": "smu.I", "unit": "A", "kind": "scalar"}], dict(DONE, hands_on=hands, hands_held=True))
    assert a["next"].startswith("No signal: " + hands) and "raise the excitation" not in a["next"], a["next"]


def test_a_flat_leakage_guard_holds_the_gate_and_is_never_told_to_raise_the_excitation():
    """Alex (W050): his leak check's I, the leakage that guards smu.V, showed none: 'raise the excitation'."""
    rng = np.random.default_rng(0)
    rows = [{"i": k, "V": 0.1 * k, "I": float(rng.normal(0, 3e-13))} for k in range(8)]
    meta = dict(DONE, guards=["I"], guarding={"I": {"drives": ["smu.V"], "drive_unit": "V", "unit": "A",
                                                    "limit": 1e-9}})
    a = analyze_run(rows, [{"key": "V", "unit": "V", "kind": "instrument"}],
                    [{"key": "I", "unit": "A", "kind": "scalar"}], meta)
    assert a["next"].startswith("No leakage above the noise") and "raise" not in a["next"], a["next"]


def test_a_pumped_run_never_blames_the_lock_ins_own_output(rt):
    """Kenji (W033, F102, F189, Y040): 'No signal: lockin.amplitude was 0 V, so the lock-in's own output drove
    nothing' with the pump laser on, and with the measurement chain naming laser.power as the excitation."""
    axes = [{"key": "delay", "unit": "ps"}]
    pumped = dark(rt.gate, axes, {"laser.emission": True, "laser.power": 20, "laser.shutter": "open",
                                  "lockin.amplitude": 0}, {}, None, ["lockin.X"])
    assert not any("lock-in's own output" in d for d in pumped), pumped
    chained = dark(rt.gate, axes, {"lockin.amplitude": 0}, {}, {"excitation": {"source": "laser.power"}},
                   ["lockin.X"])
    assert not any("lockin.amplitude" in d for d in chained), chained
    bare = dark(rt.gate, axes, {"lockin.amplitude": 0}, {"laser": {"emission": False, "power": 0}}, None,
                ["lockin.X"])
    assert any("lock-in's own output drove nothing" in d for d in bare), bare   # (nothing else drove it)

# ================================================================== class 7: noise, settling and trends


def test_bank_signal_to_noise_of_a_there_and_back_sweep_is_per_way():
    """Mei (W010, F055, F116, Y010): 'signal / noise 110.4' for a gate sweep with back: true; about 15000."""
    rng = np.random.default_rng(3)
    up = np.arange(-1, 4.001, 0.05)
    v = np.concatenate([up, up[::-1]])
    r = 968.7 + 8720 / (1 + ((v - 1.5) / 0.8) ** 2) + rng.normal(0, 0.6, v.size)
    s = analyze_curve(v.tolist(), r.tolist(), "smu.V", "R_xx", "V", "Ω")
    sn = next(x["num"] for x in s["results"] if x["name"] == "signal / noise")
    assert 8720 / 0.6 / 1.5 < sn < 8720 / 0.6 * 1.5, (sn, s["summary"])


def test_bank_a_negative_slope_that_steepens_is_larger_in_size_never_falls():
    """Wei (W058, Y079): 'the R_xx linear slope falls by 38.7 ± 1.5 Ω/K (-79%)' for a slope 79 % steeper."""
    rows = [{"y": "R_xx", "group": "magnet.B = %s T" % b, "kind": "linear", "fit": {"model": "linear"},
             "params": {"slope": [v, 0.5, "Ω/K"], "intercept": [3000.0, 1.0, "Ω"]}}
            for b, v in ((0, -48.81), (0.5, -51.2), (1, -58.4), (2, -87.5))]
    text = _trend(rows, "R_xx")
    assert "79% larger in size" in text and "falls" not in text and "-79%" not in text, text


def test_bank_a_turn_among_rows_equal_within_their_errors_is_said_as_tied():
    """Tomás (W013, Y013, Q042): 'curvature peaks at smu.V = 3 V' and 'minimum is highest at smu.V = 0 V', the two
    within 1.5σ of each other."""
    rows = [{"y": "R_xx", "group": "smu.V = %s V" % v, "kind": "quadratic", "fit": {"model": "quadratic"},
             "params": {"curvature": [c, 0.021, "Ω/T²"]}}
            for v, c in ((-6, 29.22), (-3, 79.55), (0, 574.921), (3, 574.953), (6, 79.53))]
    text = _trend(rows, "R_xx")
    assert "between smu.V = 0 V and 3 V" in text and "peaks at smu.V = 3 V" not in text, text


def test_bank_a_thermometer_settling_at_the_runs_start_is_no_feature_along_the_sweep():
    """Tomás (F155, Y019) and Kenji (W032, F103, Q123): a setup wait's settling read as 'a possible dip at
    magnet.B_actual = 53.5 mT'; a laser warm-up in the first repeat as 'the largest change is at the edge of the sweep
    (-5 ps): go no further toward its limit'."""
    rng = np.random.default_rng(5)
    b = np.concatenate([np.linspace(0, 1, 40), np.linspace(1, -1, 80), np.linspace(-1, 0, 40)])
    t = 9.995 - 0.04 * np.exp(-np.arange(b.size) / 3.0) + rng.normal(0, 0.002, b.size)
    rows = [{"i": i, "magnet.B": float(x), "lockin.X": float(1e-4 * (1 + 0.27 * x * x) + rng.normal(0, 1e-8)),
             "tc.T_sample": float(y)} for i, (x, y) in enumerate(zip(b, t))]
    a = analyze_run(rows, [{"key": "magnet.B", "unit": "T", "kind": "instrument"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"}, {"key": "tc.T_sample", "unit": "K",
                                                                         "kind": "scalar"}], DONE)
    t_row = next(s for s in a["series"] if s["y"] == "tc.T_sample")
    assert t_row.get("unsettled") and "still settling as the run started" in t_row["flags"][0], t_row["flags"]
    assert t_row["kind"] in ("steady", "flat"), t_row["summary"]
    assert lead(a)["y"] == "lockin.X" and "possible dip" not in a["assessment"], a["assessment"]

# ================================================================== class 8: recipes


def test_bank_a_saturation_curve_is_told_as_one_with_its_saturation_rate():
    """Lucas (W054, F110, Y075, Q192): 'counter.rate rises exponentially ... toward 3.469e5 counts/s', the true
    saturation 4.01e5 counts/s at P_sat 2.02 mW."""
    rng = np.random.default_rng(0)
    p = np.array([0, 0.1, 0.2, 0.3, 0.5, 0.7, 1, 1.5, 2, 3, 4, 5, 7, 10, 13, 16, 20])
    rate = 4.01e5 * p / (p + 2.02) + rng.normal(0, 1500, p.size)
    rows = [{"i": i, "laser.power": float(x), "counter.rate": float(y)} for i, (x, y) in enumerate(zip(p, rate))]
    a = analyze_run(rows, [{"key": "laser.power", "unit": "mW", "kind": "instrument"}],
                    [{"key": "counter.rate", "unit": "counts/s", "kind": "scalar"}], DONE)
    assert a["recipe"] == "saturation" and "exponential" not in a["assessment"], a["assessment"]
    assert a["headline"]["name"] == "saturation count rate", a["headline"]
    assert a["headline"]["value"] == pytest.approx(4.01e5, abs=4 * a["headline"]["error"] + 3e3)


def test_bank_a_time_plan_is_told_against_the_time_each_point_was_read():
    """Lucas (W055, W056, W057, Y074): a trace 'every 0.02' s whose points came every 40 ms: τ 7.5 s for a real 15 s,
    'stable over 60 s' for 120 s, and 'no problems found'."""
    rng = np.random.default_rng(1)
    n = 3001
    rows = [{"i": i, "time": 0.02 * i, "t": 0.04 * i,
             "tc.T_sample": float(1.68 + 0.038 * math.exp(-0.04 * i / 15.0) + rng.normal(0, 0.001)),
             "counter.rate": float(2.67e5 + rng.normal(0, 3700))} for i in range(n)]
    a = analyze_run(rows, [{"key": "time", "unit": "s", "kind": "time"}],
                    [{"key": "counter.rate", "unit": "counts/s", "kind": "scalar"},
                     {"key": "tc.T_sample", "unit": "K", "kind": "scalar"}], dict(DONE, points=n))
    assert "the points came every 40 ms, not every 20 ms" in a["issues"][0], a["issues"]
    assert "no problems found" not in a["assessment"] and "over 120 s" in a["assessment"], a["assessment"]
    t_row = next(s for s in a["series"] if s["y"] == "tc.T_sample")
    tau = t_row["params"]["τ"]
    assert tau[0] == pytest.approx(15.0, abs=4 * tau[1] + 0.3), tau
    assert lead(a)["y"] == "counter.rate", lead(a)["y"]   # a monitor's settling never leads (F283)

# ================================================================== journeys on the virtual lab


PRIYA = ("plan: power_sweep_res4GHz\nsetup: {vna.f_start: 3.996e9, vna.f_stop: 4.004e9, vna.points: 401, vna.ifbw: "
         "1000, vna.rf: true}\nsweep:\n  vna.power: {from: -80, to: -20, step: 10}\nmeasure: [vna.S21]\n"
         "after: {vna.rf: false, vna.power: -90}\n")


def test_priya_power_sweep_journey_finds_the_line_in_every_row(rt):
    """Priya (F009, F028, F062, F129, W029, W031, Y037): the naive power sweep called its -80 to -50 dBm rows
    'steady' and 'noise-limited' at the same 5 dB noise as rows it called '[peak]'."""
    out, a = ran(rt, PRIYA)
    assert all(s["kind"] == "peak" for s in a["series"]), [(s["group"], s["kind"]) for s in a["series"]]
    for s in a["series"]:
        c, e, _ = s["params"]["center"]
        assert abs(c - 4e9) <= 4 * e + 5e3, (s["group"], c, e)
    assert "noise-limited" not in out and "steady" not in out, out


WEI = ("plan: RT_zero_field\nsetup: { lockin.amplitude: 0.1, tc.heater_range: medium, magnet.B: 0 }\nsweep:\n"
       "  tc.setpoint: { from: 2, to: 19.5, step: 1.5, stabilize: { read: tc.T_sample, within: 0.05, for: 5, "
       "timeout: 300 } }\nmeasure: [lockin.X, tc.T_sample]\nafter: { lockin.amplitude: 0, tc.setpoint: 2 }\n")


def test_wei_rt_journey_is_told_against_the_measured_temperature_and_never_past_the_watch(rt):
    """Wei (W059, F157, Q204): 'It curves without turning inside the sweep: widen tc.setpoint past 19.5 K', under
    the lab's 20 K watch, and R plotted and fitted against the set point."""
    out, a = ran(rt, WEI)
    assert a["context"]["x"]["key"] == "tc.T_sample", a["context"]["x"]
    nxt = re.search(r"^next: (.*)$", out, re.M).group(1)
    assert not re.search(r"\b(widen|extend)\b", nxt) or "20 K" in nxt, nxt
    # a thermometer is never what is widened: the set point that swept it is (review, 0.3.63)
    assert not re.search(r"\b(widen|extend) tc\.T_sample\b", nxt), nxt


TOMAS = ("plan: MR_upsweep\nsetup: {lockin.amplitude: 0.1, magnet.rate: 0.5}\nsweep:\n  magnet.B: {from: 1.5, to: "
         "2.5, step: 0.02}\nsettle: 0.5\nmeasure: [lockin.X, magnet.B_actual]\nafter: {magnet.B: 0, lockin.amplitude: "
         "0}\n")


def test_tomas_mr_upsweep_journey_is_curving_never_linear(rt):
    """Tomás (W012, F032, Y013): 'R_xx is linear in magnet.B_actual ... no problems found. next: The response is
    linear; extend the range' on a quadratic MR."""
    out, a = ran(rt, TOMAS)
    assert lead(a)["kind"] == "quadratic" and "is linear" not in a["assessment"], a["assessment"]
    assert "The response is linear" not in out, out

# ================================================================== one regression per finding


def test_hana_w051_sparse_rt_curvature_is_resolved_not_linear():
    """Hana (W051, F092, Y072): 'R_xx is linear in tc.T_sample: slope -4.22 ± 0.12 Ω/K (R² 0.9942) ... no problems
    found. next: extend the range to look for where it stops being linear'."""
    t, r = sparse_rt(0)
    rows = [{"i": i, "tc.T_sample": float(x), "R": float(y)} for i, (x, y) in enumerate(zip(t, r))]
    a = analyze_run(rows, [{"key": "tc.T_sample", "unit": "K", "kind": "ramp"}],
                    [{"key": "R", "unit": "Ω", "kind": "scalar"}], DONE)
    assert lead(a)["kind"] in ("quadratic", "ambiguous") and "is linear" not in a["assessment"], a["assessment"]
    assert "no problems found" not in a["assessment"] and "stops being linear" not in a["next"], a["next"]


def test_aisha_f036_a_nested_sweeps_rows_name_both_loops():
    """Aisha (F036, F076): 'noise-limited at -70 dBm, -50 dBm, -50 dBm' and two '-50 dBm' issues of an IF bandwidth x
    power sweep."""
    rows = []
    for i, (ifbw, p) in enumerate([(1000, -70), (1000, -50), (100, -70), (100, -50)]):
        f, y = vna_row(0.2, i)
        rows.append({"i": i, "vna.ifbw": ifbw, "vna.power": p, "vna.S21": y.tolist(),
                     "vna.S21.axis": [float(f[0]), float(f[-1])]})
    a = analyze_run(rows, [{"key": "vna.ifbw", "unit": "Hz", "kind": "instrument"}] + POWER, [S21], DONE)
    groups = [s["group"] for s in a["series"]]
    assert len(set(groups)) == 4 and all(g.startswith("vna.ifbw = ") for g in groups), groups
    assert all(t.count("at vna.ifbw = ") <= 2 for t in a["trends"]), a["trends"]


def test_erik_f169_a_rabis_parts_carry_no_shape_flags():
    """Erik (F169): 'counter.signal deviates from a straight line beyond the noise (R² 0.928): look for curvature'
    for a Rabi's oscillating window counts, an issue of the run's report."""
    rng = np.random.default_rng(0)
    tau = np.linspace(0, 2e-6, 101)
    period = 6e-6 / (6e-6 + tau)
    ref = rng.poisson(1e4 * period).astype(float)
    sig = rng.poisson(1e4 * period * (1 - 0.04 * (1 - np.cos(2 * math.pi * 5.35e6 * tau)) / 2)).astype(float)
    rows = [{"i": i, "pg.tau": float(x), "counter.signal": a_, "counter.reference": b_, "counter.contrast": a_ / b_}
            for i, (x, a_, b_) in enumerate(zip(tau, sig, ref))]
    out = analyze_run(rows, [{"key": "pg.tau", "unit": "s", "kind": "instrument"}],
                      [{"key": "counter.signal", "unit": "counts", "kind": "scalar"},
                       {"key": "counter.reference", "unit": "counts", "kind": "scalar"},
                       {"key": "counter.contrast", "unit": "", "kind": "scalar"}], dict(DONE, protocol="rabi"))
    assert not any("straight line" in i for i in out["issues"]), out["issues"]


def test_kenji_f191_a_stage_read_back_equal_to_rounding_follows_exactly():
    """Kenji (F191): 'largest difference from the set value 49.82 fm; mean difference 0.3308 fm'."""
    rows = [{"i": i, "stage.position": 10 + 0.01 * i, "stage.position_actual": 10 + 0.01 * i + 4.9e-14 * (i % 3)}
            for i in range(30)]
    a = analyze_run(rows, [{"key": "stage.position", "unit": "mm", "kind": "instrument"}],
                    [{"key": "stage.position_actual", "unit": "mm", "kind": "scalar"}], DONE,
                    readbacks={"stage.position": "stage.position_actual"})
    s = a["series"][0]
    assert s["kind"] == "tracking" and "exactly" in s["summary"] and "fm" not in s["summary"], s["summary"]


def test_erik_y027_the_wide_dips_next_step_widens_or_lowers_the_power():
    """Erik (Y027, Q073): a dip filling the window: 'no line, average longer'; the remedy is to widen the sweep."""
    f, contrast = wide_dip(7)
    rows = [{"i": i, "mw.frequency": float(x), "counter.contrast": float(c)} for i, (x, c) in enumerate(
        zip(f, contrast))]
    a = analyze_run(rows, [{"key": "mw.frequency", "unit": "Hz", "kind": "instrument"}],
                    [{"key": "counter.contrast", "unit": "", "kind": "scalar"}], dict(DONE, protocol="pulsed_odmr"))
    assert a["next"].startswith("Widen the sweep") and "microwave power" in a["next"], a["next"]
    assert "Average longer" not in a["next"], a["next"]


@pytest.mark.parametrize("noise", [0.2, 1.0])
def test_l01_a_resonances_flank_is_never_noise_limited(noise):
    """0.3.62's follow-up (L01): a resonance moved past the window's edge by the field, only its flank in the window
    (about 34σ), was 'noise-limited'."""
    f, y = vna_row(noise, 3, center=4.0055e9)
    s = analyze_curve(f.tolist(), y.tolist(), "frequency", "vna.S21", "Hz", "dB")
    assert s["kind"] in ("monotonic", "peak") and "noise-limited" not in s["summary"], s["summary"]
    if s["kind"] == "monotonic":
        assert "upper edge" in s["summary"] and "flank" in s["summary"], s["summary"]


def test_erik_f170_a_decay_time_past_the_points_is_said_undetermined():
    """Erik (F170): 'tau = 2.891e+06 Gs' from fit_run damped_cosine on a Rabi whose decay the points don't show."""
    rng = np.random.default_rng(2)
    t = np.linspace(0, 2e-6, 101)
    y = 0.95 + 0.04 * np.cos(2 * math.pi * 5.35e6 * t) + rng.normal(0, 0.004, t.size)
    r = fitting.fit(fitting.MODELS["damped_cosine"](), t, y, start={"tau": 1e3}, x_unit="s")
    tau = next(p for p in r["params"] if p["name"] == "tau")
    if tau["value"] > 100 * 2e-6:
        assert any("over 100 times the points' span" in w for w in r["warnings"]), r["warnings"]


def test_l02_runs_started_in_one_second_are_ordered_by_when_they_started(tmp_path, monkeypatch):
    """0.3.62's follow-up (L02): previous_run took 'the run before' by folder-name order, so of two runs started in
    one second the one whose plan's name sorts first was always the earlier."""
    from pathlib import Path
    from types import SimpleNamespace
    from labharness import context, rundata
    started = {"20261223-120000-a_plan": "2026-12-23T12:00:00.900", "20261223-120000-z_plan": "2026-12-23T12:00:00.100"}
    for name in started:
        (tmp_path / name).mkdir()
    axes = [{"key": "smu.V", "unit": "V"}]
    measures = [{"key": "lockin.X", "unit": "V"}]

    def load(path, with_rows=True):
        return SimpleNamespace(meta={"started": started[Path(path).name], "points": 10, "duration_s": 10.0},
                               columns={"axes": axes, "measures": measures}, plan_text="",
                               analysis={"series": [{"y": "lockin.X", "scatter": 1e-9}]})
    monkeypatch.setattr(rundata, "load", load)
    prev = context.previous_run(tmp_path, "20261223-120000-a_plan", axes, measures,
                                {"started": started["20261223-120000-a_plan"]})
    assert prev is not None and prev["run_id"] == "20261223-120000-z_plan", prev
    assert context.previous_run(tmp_path, "20261223-120000-z_plan", axes, measures,
                                {"started": started["20261223-120000-z_plan"]}) is None


SATURATION = ("plan: saturation_curve\nsetup: {laser.emission: on, laser.shutter: open, counter.integration: 0.5}\n"
              "sweep:\n  laser.power: {values: [0, 0.2, 0.5, 1, 1.5, 2, 3, 4, 6, 8, 10, 14, 18]}\n"
              "measure: [counter.rate]\nafter: {laser.power: 0, laser.shutter: closed, laser.emission: off}\n")


def test_kenji_f182_accept_with_a_column_takes_the_newest_fit_kept_of_an_expression_of_it(rt):
    """Kenji (F182): analyze_run {column: mos2_pp_scan1.x, model: exp_irf, accept: true} right after fit_run kept
    avg_exp_irf on the averaged data fitted the bare column again instead of taking that fit."""
    from labharness import datatools
    out, a = ran(rt, SATURATION)
    run_id = re.match(r"run (\S+) ", out).group(1)
    assert a["recipe"] == "saturation" and a["headline"]["name"] == "saturation count rate", a["assessment"]
    datatools.fit_run(rt, run_id, "saturation", y="counter.rate * 1", name="sat_of_expression")
    said = rt.analyze(run_id, column="counter.rate", model="saturation", accept=True)
    assert "the fit kept as “sat_of_expression”" in said, said


def test_wei_f159_a_sparse_fast_ramp_is_said_never_no_problems_found():
    """Wei (F159, Q208): a warming ramp of 10 points over 17.5 K in 3 minutes was 'All 10 points recorded; no problems
    found', with no word of sparse sampling or thermal lag."""
    rng = np.random.default_rng(0)
    t = np.linspace(2, 19.5, 10)
    rows = [{"i": i, "t": 18.0 * i, "tc.T_sample": float(x), "lockin.X": float(3e-5 - 4e-7 * x + rng.normal(0, 1e-9))}
            for i, x in enumerate(t)]
    a = analyze_run(rows, [{"key": "tc.T_sample", "unit": "K", "kind": "ramp"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"}], dict(DONE, points=10))
    assert any(i.startswith("only 10 points over tc.T_sample") and "/min" in i for i in a["issues"]), a["issues"]
    assert "no problems found" not in a["assessment"], a["assessment"]


def test_erik_f252_a_poor_rabi_fit_says_what_its_low_r2_means():
    """Erik (F252, Q074): 'R² 0.382' reported without a word of what it means; a second, detuned frequency was in it."""
    rng = np.random.default_rng(4)
    t = np.linspace(0, 2e-6, 101)
    c = 0.95 + 0.02 * np.cos(2 * math.pi * 4.9e6 * t) + 0.012 * np.cos(2 * math.pi * 6.4e6 * t) + \
        rng.normal(0, 0.008, t.size)
    s = analyze_curve(t.tolist(), c.tolist(), "pg.tau", "counter.contrast", "s", "", protocol="rabi")
    if s["kind"] == "oscillation" and s["fit"]["r2"] < 0.8:
        said = s["summary"] + " ".join(s["flags"])
        assert "second frequency" in said or "its R² is low" in said, said

# ================================================================== the review's follow-up: one place, every path


def time_rows(traces, every, took, key=None, values=()):
    """A time plan's rows: each trace's clock from 0 in steps of every, its points read took apart on the run's t."""
    rows, t = [], 0.0
    for k in range(traces):
        for j in range(31):
            r = {"i": len(rows), "time": every * j, "t": t, "smu.I": float(1e-9 * math.exp(-took * j / 15.0))}
            if key:
                r[key] = values[k]
            rows.append(r)
            t += took
        t += 2.0   # the time between two traces
    return rows


@pytest.mark.parametrize("traces, key, values", [(2, "repeat", (1, 2)), (2, "magnet.B", (0.0, 0.2))])
def test_a_repeated_or_nested_time_plan_is_told_trace_by_trace(traces, key, values):
    """Review (0.3.63): a time plan with repeat: 2, its points 2.0 s apart as planned, read 'The points came every
    1.984 s, not every 983.6 ms as planned: the run took 121 s for its 60 s', its second repeat at 62 to 122 s."""
    axes = [{"key": key, "unit": "T" if key != "repeat" else "", "kind": "repeat" if key == "repeat" else
             "instrument"}, {"key": "time", "unit": "s", "kind": "time"}]
    meas = [{"key": "smu.I", "unit": "A", "kind": "scalar"}]
    a = analyze_run(time_rows(traces, 2.0, 2.0, key, values), axes, meas, dict(DONE, points=62))
    assert not any("the points came every" in i for i in a["issues"]), a["issues"]
    assert max(max(s["fit"]["x"]) for s in a["series"] if s.get("fit")) <= 60.0 + 1e-9
    a = analyze_run(time_rows(traces, 2.0, 4.0, key, values), axes, meas, dict(DONE, points=62))
    assert "the points came every 4 s, not every 2 s" in a["issues"][0], a["issues"]
    assert max(max(s["fit"]["x"]) for s in a["series"] if s.get("fit")) == pytest.approx(120.0)


def test_a_time_plans_report_chart_and_fit_run_take_the_time_each_point_was_read(rt):
    """Review (0.3.63, W055 on sibling paths): the report drew the analysis's fit on real seconds over its points on
    the plan's (0 to 120 s over 0 to 60 s), and fit_run's τ on the plan's clock came out half the analysis's."""
    from pathlib import Path
    from labharness import datatools
    from labharness.reports.collect import Collector
    rows = [{"i": i, "time": 0.1 * i, "t": 0.2 * i, "tc.T_sample": float(1.68 + 0.038 * math.exp(-0.2 * i / 15.0))}
            for i in range(601)]
    cols = {"axes": [{"key": "time", "unit": "s", "kind": "time"}],
            "measures": [{"key": "tc.T_sample", "unit": "K", "kind": "scalar"}]}
    a = analyze_run(rows, cols["axes"], cols["measures"], dict(DONE, points=601))
    (chart,) = Collector(Path("."), None, lambda r: None, lambda: [], str)._charts(rows, cols, {}, a)
    ends = {s.name: (min(s.xs), max(s.xs)) for s in chart.series}
    assert ends["fit"] == pytest.approx(ends["tc.T_sample"]) and ends["fit"][1] == pytest.approx(120.0), ends
    # fit_run on a stored run whose points came slower than its every: t against its time is t's own clock
    out, _ = ran(rt, "plan: slow_trace\nsetup: {counter.integration: 1}\ntime: {every: 0.5, points: 21}\n"
                     "measure: [counter.rate]\n")
    run_id = re.match(r"run (\S+) ", out).group(1)
    said = datatools.fit_run(rt, run_id, "linear", y="t", keep=False)[1]
    slope = float(re.search(r"\bb = ([-\d.]+)", said).group(1))
    assert slope == pytest.approx(1.0, abs=0.01), said


@pytest.mark.parametrize("noise", [0.5, 1.5, 2.5, 5.0])
def test_bank_a_noisy_db_trace_is_no_fit_on_power_wherever_it_is_fitted(noise):
    """Review (0.3.63): the 2 dB rule (NOISY_DB) was the analysis's alone; fit_run fitted a 5.2 dB row on power."""
    from labharness.analysis import spiky_power
    f, y = vna_row(noise, 3)
    why = spiky_power(f.tolist(), y.tolist(), "Hz", "dB")
    assert bool(why) == (noise >= NOISY_DB), why
    if why:
        c = float(re.search(r"a peak stands at ([\d.]+) ± ([\d.]+) GHz", why).group(1))
        assert c == pytest.approx(4.0, abs=1e-4), why
    assert not spiky_power(f.tolist(), (10 ** (y / 10)).tolist(), "Hz", "")   # a linear trace is fitted as it is


def test_priyas_noisy_rows_fit_run_fails_on_power_one_row_and_each_row(rt):
    """Review (0.3.63): fit_run lorentzian row=2 (-60 dBm, 5.16 dB of noise) gave 'fwhm = 25.4 ± 3.8 kHz; Q = (1.57
    ± 0.24)e5', kept; each_row then 'x0 against vna.power: 3.9998962 ± 0.0000018 GHz at -60 dBm; ...', an 84 kHz shift
    at 11σ, for a line about 740 kHz wide that never moved."""
    from labharness import datatools
    out, a = ran(rt, PRIYA)
    run_id = re.match(r"run (\S+) ", out).group(1)
    noisy = [s["group"] for s in a["series"] if s["scatter"] >= NOISY_DB]
    assert "vna.power = -60 dBm" in noisy, [(s["group"], s["scatter"]) for s in a["series"]]
    said = datatools.fit_run(rt, run_id, "lorentzian", y="vna.S21", row=2)[1]
    assert "FAILED: its noise (" in said and "a peak stands at" in said and "not kept" in said, said
    said = datatools.fit_run(rt, run_id, "lorentzian", y="vna.S21", each_row=True, keep=False)[1]
    for group in noisy:
        row = next(line for line in said.splitlines() if line.strip().startswith(group + ":"))
        assert "FAILED (its noise (" in row, row
        trend = next((line for line in said.splitlines() if " against vna.power: " in line), "")
        assert "at %s" % group.split(" = ")[1] not in trend, trend


def test_hands_on_held_the_run_only_where_it_was_on_as_the_run_started():
    """Review (0.3.63): the lock pressed after 12 points of a run that drove the sample (smu.output on, magnet.B at
    275 mT) was told 'every drive was held at safe and nothing drove the sample'."""
    from types import SimpleNamespace
    from labharness.analysis import hands_known
    lab = SimpleNamespace(hands_on={"by": "Jordan (portal)", "since": "2026-12-23T23:06:00"})
    assert hands_known(lab, "2026-12-23T23:07:12.250")["hands_held"] is True
    for started in ("2026-12-23T23:05:10.120", "2026-12-23T23:06:00.400", "", None):   # before it, in its second
        known = hands_known(lab, started)
        assert "has hands on the sample (since 23:06)" in known["hands_on"] and not known.get("hands_held"), known
    assert hands_known(SimpleNamespace(hands_on=None), "2026-12-23T23:07:12") == {}
    rng = np.random.default_rng(2)
    rows = [{"i": k, "magnet.B": 0.025 * k, "smu.I": float(rng.normal(0, 3e-13))} for k in range(12)]
    a = analyze_run(rows, [{"key": "magnet.B", "unit": "T", "kind": "instrument"}],
                    [{"key": "smu.I", "unit": "A", "kind": "scalar"}],
                    dict(DONE, **hands_known(lab, "2026-12-23T23:05:10.120")))
    assert "nothing drove the sample" not in a["next"] and "until it is unlocked; then: " in a["next"], a["next"]


def test_a_run_stopped_by_hands_on_never_says_the_lock_held_it(rt):
    """Review (0.3.63): Hands on pressed after 12 points of a field sweep with smu.output on; its stored next step
    blamed the flat signal on the lock."""
    import threading
    pytest.importorskip("h5py")
    from labharness import rundata
    told, fired = rt.engine.progress, []

    def watch(e):
        if told is not None:
            told(e)
        if e.get("event") == "point" and (e.get("done") or 0) >= 12 and not fired:
            fired.append(threading.Thread(target=rt.hands_on, args=("Jordan (portal)",), daemon=True))
            fired[0].start()
            fired[0].join(0.5)
    rt.engine.progress = watch
    out = rt.run("plan: flatcheck\nsetup: {smu.output: on, smu.V: 0}\nsweep:\n  magnet.B: {from: 0, to: 0.5, step: "
                 "0.025}\nsettle: 0.5\nmeasure: [smu.I]\nafter: {magnet.B: 0, smu.output: off}\n")
    fired[0].join(30)
    a = rundata.load(rt._run_dir(re.match(r"run (\S+) ", out).group(1))).analysis
    assert "has hands on the sample" in a["next"] and "nothing drove the sample" not in a["next"], a["next"]


def test_a_reanalysis_under_hands_on_says_the_lock_as_the_run_did(rt):
    """Review (0.3.63, W004 through the re-analysis): with the lock still on, analyze_run answered 'next: Stable: go
    ahead with the measurement.'"""
    rt.hands_on("Jordan (portal)")
    out, a = ran(rt, "plan: temperature_log\ntime: {every: 2, points: 20}\nmeasure: [tc.T_sample]\n")
    assert "has hands on the sample" in a["next"], a["next"]
    said = rt.analyze(re.match(r"run (\S+) ", out).group(1))
    nxt = re.search(r"^next: (.*)$", said, re.M).group(1)
    assert "has hands on the sample" in nxt and "until it is unlocked" in nxt, said


@pytest.mark.parametrize("inst, level, switch", [("laser", ("power", 5.0), "emission"),
                                                 ("mw", ("power", -10.0), "output")])
def test_a_pumps_level_with_its_switch_off_pumps_nothing(rt, inst, level, switch):
    """Review (0.3.63): laser.power at 5 mW with laser.emission off (the gate: 'won't reach the sample') counted as a
    pump, so a lock-in at 0 V was never named and the next step said 'check the wiring' (F094, Alex)."""
    for on in (False, True):   # the lab as the run found it (its start snapshot)
        said = dark(rt.gate, [{"key": "smu.V"}], {"lockin.amplitude": 0}, {inst: {level[0]: level[1], switch: on}},
                    None, ["lockin.X"])
        assert any("lock-in's own output drove nothing" in d for d in said) != on, (on, said)
    swept = dark(rt.gate, [{"key": "%s.%s" % (inst, level[0])}], {"lockin.amplitude": 0}, {inst: {switch: False}},
                 None, ["lockin.X"])
    assert any("lock-in's own output drove nothing" in d for d in swept), swept


@pytest.mark.parametrize("seed", range(3))
def test_bank_advice_to_go_further_respects_the_lab_in_the_issues_as_in_the_next_step(rt, seed):
    """Review (0.3.63): a peak at the end of a field sweep that ends at the magnet's limit read 'widen the range to see
    its full shape' in the assessment and the issues, beside the next step's 'not possible here'; and 'X's limits
    ... stops'."""
    rng = np.random.default_rng(seed)
    b = np.linspace(0, 3, 121)
    y = 1e-6 + 5e-7 / (1 + ((b - 2.96) / 0.15) ** 2) + rng.normal(0, 2e-9, b.size)
    axes = [{"key": "magnet.B", "unit": "T", "kind": "instrument"}]
    a = analyze_run([{"i": i, "magnet.B": float(x), "lockin.X": float(v)} for i, (x, v) in enumerate(zip(b, y))],
                    axes, [{"key": "lockin.X", "unit": "V", "kind": "scalar"}],
                    dict(DONE, edges=lab_edges(rt.gate, axes, {}, {})))
    said = [t for t in a["issues"] + [a["assessment"], a["next"]] if re.search(r"\b(widen|extend)\b", t, re.I)]
    assert said and a["next"] in said, (a["issues"], a["next"])
    for text in said:
        assert "not possible here: magnet.B's upper limit (the lab config's) stops magnet.B at 3 T" in text, text
        assert text.count("not possible here") == 1, text


def test_an_odmr_lines_widen_the_sweep_is_checked_against_the_lab():
    """Review (0.3.63): 'Widen the sweep: ...' (an ODMR dip wider than its window) matched none of the phrases the
    lab's edges were checked for."""
    f, contrast = wide_dip(7)
    edges = {"mw.frequency": {"above": [2.878e9, "mw.frequency's upper limit (the card's)"],
                              "below": [2.862e9, "mw.frequency's lower limit (the card's)"]}}
    a = analyze_run([{"i": i, "mw.frequency": float(x), "counter.contrast": float(c)}
                     for i, (x, c) in enumerate(zip(f, contrast))],
                    [{"key": "mw.frequency", "unit": "Hz", "kind": "instrument"}],
                    [{"key": "counter.contrast", "unit": "", "kind": "scalar"}],
                    dict(DONE, protocol="pulsed_odmr", edges=edges))
    assert a["next"].startswith("Widen the sweep") and "not possible here: mw.frequency's" in a["next"], a["next"]


LINEAR_SCRIPT = """
import random
from kelvin import lab, record, columns

columns(axes=("V",), units={"V": "V", "Y": "V"})
lab.set("smu.output", "on")
try:
    for k in range(21):
        got = lab.set("smu.V", 0.5 * k)
        record(V=got, Y=2.0 * float(got) + random.gauss(0, 1e-3))
finally:
    lab.set("smu.V", 0.0)
    lab.set("smu.output", "off")
"""


def test_a_lab_scripts_own_columns_are_checked_against_the_drives_they_record(lab, folder, tmp_path):
    """Review (0.3.63): a script sweeping smu.V to its 10 V limit, recorded as V, was told 'extend the range to look
    for where it stops being linear' with no word of the limit, by its run and by its re-analysis alike."""
    from pathlib import Path
    from test_script_runs import run, write
    write(folder, "lin.py", LINEAR_SCRIPT)
    _, _, report = run(lab, folder, tmp_path, "lin.py")
    assert report.status == "done", report.message
    limit = "not possible here: smu.V's upper limit (the lab config's) stops V at 10 V"
    assert limit in report.analysis["next"], report.analysis["next"]
    said = LabRuntime(lab, ScriptedApprover([True] * 5), tmp_path).analyze(Path(report.path).name)
    assert limit in re.search(r"^next: (.*)$", said, re.M).group(1), said


def test_a_nested_trace_sweeps_report_chart_draws_its_rows_fit():
    """Review (0.3.63): with rows named by both loops ('vna.ifbw = 100 Hz, vna.power = -20 dBm'), the report's trace
    chart looked its fit up by the inner loop alone and drew none."""
    from pathlib import Path
    from labharness.reports.collect import Collector
    axes = [{"key": "vna.ifbw", "unit": "Hz", "kind": "instrument"}] + POWER
    rows = []
    f = np.linspace(3.996e9, 4.004e9, 401)
    for i, (ifbw, p) in enumerate([(1000, -30), (1000, -20), (100, -30), (100, -20)]):   # a Lorentzian in power
        y = 10 * np.log10(1e-4 + 1e-2 / (1 + (2 * (f - 4e9) / 7.4e5) ** 2)) + \
            np.random.default_rng(i).normal(0, 0.05, f.size)
        rows.append({"i": i, "vna.ifbw": ifbw, "vna.power": p, "vna.S21": y.tolist(),
                     "vna.S21.axis": [float(f[0]), float(f[-1])]})
    a = analyze_run(rows, axes, [S21], dict(DONE, points=4))
    assert lead(a) and a["series"][-1].get("fit"), [(s["group"], s["kind"]) for s in a["series"]]
    (chart,) = Collector(Path("."), None, lambda r: None, lambda: [], str)._charts(rows, {"axes": axes,
                                                                                         "measures": [S21]}, {}, a)
    # its rows overlaid (0.3.63's figures), each named as the analysis names it, the last drawn with its fit
    names = [s.name for s in chart.series]
    # (each loop's values in its one prefix, the largest's: 0.1 kHz beside 1 kHz, as the Analysis pane names them)
    assert names[-1] == "fit" and names[-2] == "vna.ifbw = 0.1 kHz, vna.power = -20 dBm", names
    assert chart.caption.startswith("Dashed: lorentzian fit to vna.S21 (vna.ifbw = 0.1 kHz, vna.power = -20 dBm)"), \
        chart.caption


def test_accepting_a_reanalysis_of_a_run_analysed_before_replaces_its_rows_named_the_old_way(rt):
    """Review (0.3.63): a nested sweep analysed before 0.3.63 kept its rows as 'vna.power = …'; accepting a
    re-analysis kept them beside the new 'vna.ifbw = …, vna.power = …' rows, each row shown twice."""
    from labharness import rundata
    out, a = ran(rt, "plan: ifbw_power\nsetup: {vna.f_start: 3.996e9, vna.f_stop: 4.004e9, vna.points: 201, vna.rf: "
                     "true}\nsweep:\n  vna.ifbw: {values: [1000, 100]}\n  vna.power: {values: [-30, -20]}\n"
                     "measure: [vna.S21]\nafter: {vna.rf: false, vna.power: -90}\n")
    run_id = re.match(r"run (\S+) ", out).group(1)
    groups = [s["group"] for s in a["series"]]
    assert len(set(groups)) == 4 and all(g.startswith("vna.ifbw = ") for g in groups), groups
    old = dict(a, series=[dict(s, group=s["group"].split(", ")[-1]) for s in a["series"]])   # as 0.3.62 named them
    rundata.set_analysis(rt._run_dir(run_id), old)
    said = rt.analyze(run_id, column="vna.S21", accept=True)
    assert "kept as the run's fit" in said, said
    kept = [s["group"] for s in rundata.load(rt._run_dir(run_id)).analysis["series"]]
    assert sorted(kept) == sorted(groups), kept


def test_a_forced_models_rows_say_why_in_the_reports_tables_too():
    """Review (0.3.63): only the chat's reply showed a [no fit] row's reason; once accepted, the reports' tables listed
    such rows as bare '—' cells (and the portal as '— no fit' with its noise)."""
    from labharness.reports.collect import results_tables
    rows = power_rows([(-80, 5.0), (-70, 3.2), (-60, 1.5), (-50, 1.0), (-40, 0.5), (-30, 0.3), (-20, 0.15)], 1)
    a = analyze_run(rows, POWER, [S21], dict(DONE, points=7), force="lorentzian")
    failed = [s for s in a["series"] if s["kind"] == "no fit"]
    (table,) = results_tables(a)
    for s in failed:
        row = next(r for r in table.rows if r[0].startswith(s["group"]))
        assert row[0] == "%s (no fit: %s)" % (s["group"], s["why"]), row
    one = analyze_run(rows[:1], POWER, [S21], dict(DONE, points=1), force="lorentzian")
    (table,) = results_tables(one)
    assert table.rows[0] == ["no fit", one["series"][0]["why"]] and table.numbers[0] is None, table.rows


def test_the_portals_run_view_shows_why_a_row_has_no_fit(tmp_path):
    """Review (0.3.63): the portal's run view listed a forced model's rows as 'vna.S21 · vna.power = -80 dBm — no fit'
    with only its noise beside it."""
    from test_bughunt3_webui import H, JS, _between, _node, _scope, needs_node  # noqa: F401
    if needs_node.args[0]:
        pytest.skip("node runs the page's own functions")
    code = _between(JS, "  const KIND_LABEL = {", "  function rvFold(")
    a = {"assessment": "x", "next": "y", "issues": ["z"], "series": [
        {"y": "vna.S21", "group": "vna.power = -80 dBm", "kind": "no fit", "fit": None,
         "why": "its noise (4.546 dB per point) puts spikes many times the power into a fit on 10^(dB/10)",
         "results": [{"name": "noise (rms, point to point)", "value": "4.546 dB"}]}]}
    out = _node(tmp_path, H + _scope(code, {"h": "h", "icon": "(() => h('i', {}))", "window": "({})"},
                                     ["analysisBlock"])
                + "console.log(JSON.stringify(k.analysisBlock(%s).table.textContent));" % json.dumps(a))
    assert "no fit" in out and "puts spikes many times the power" in out, out


def test_accepting_a_columns_fit_takes_its_own_never_a_later_fit_of_another_quantity(rt):
    """Review (0.3.63): fit_run saturation of counter.rate, then of counter.rate / counter.reference (kept later);
    analyze_run {column: counter.rate, model: saturation, accept: true} made the ratio's fit counter.rate's result. An
    expression of the column in its own unit (Kenji's average, F182) is still taken."""
    from labharness import datatools
    out, a = ran(rt, SATURATION)
    run_id = re.match(r"run (\S+) ", out).group(1)
    datatools.fit_run(rt, run_id, "saturation", y="counter.rate", name="sat_rate")
    # (the test lab's counter has no reference here: the ratio's fit is kept as fit_run keeps one, without a unit)
    p = np.array([0, 0.2, 0.5, 1, 1.5, 2, 3, 4, 6, 8, 10, 14, 18])
    ratio = fitting.fit(fitting.MODELS["saturation"](), p, 0.9 * p / (p + 2.0) + 1e-3 * np.cos(p), x_unit="mW")
    fitting.store(rt._run_dir(run_id), "sat_ratio", ratio, {"model": "saturation", "x": "laser.power",
                                                             "y": "counter.rate / counter.reference"})
    said = rt.analyze(run_id, column="counter.rate", model="saturation")
    assert "the fit kept as “sat_rate”" in said, said
    # (named to come after them: fits kept in one second are in name order)
    datatools.fit_run(rt, run_id, "saturation", y="(counter.rate + counter.rate) / 2", name="sat_scans_mean")
    said = rt.analyze(run_id, column="counter.rate", model="saturation")
    assert "the fit kept as “sat_scans_mean”" in said, said
