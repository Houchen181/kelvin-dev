"""Round 6's assessment-context findings (0.3.64, stream assess-context): what the automatic assessment analyses,
against what, and what it advises, decided in analysis.py for every surface (assessment, issues, describe_run, look_at,
reports' caveats, the next line). A scenario per finding (the persona's own call), then a corpus of synthetic runs
with known truth asserting the contract's invariants on each."""
import math
import re

import pytest

np = pytest.importorskip("numpy")

from labharness import ScriptedApprover  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from labharness.analysis import _next_step, _within_lab, analyze_curve, analyze_run  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402

DONE = {"status": "done"}
NOTHING = "nothing was measured"


@pytest.fixture
def rt(tmp_path):
    r = LabRuntime(build_virtual_lab(seed=7), ScriptedApprover([True] * 50), tmp_path / "data")
    r.auto_report = "off"
    return r


def ran(rt, plan):
    pytest.importorskip("h5py")
    from labharness import rundata
    out = rt.run(plan)
    run_id = re.match(r"run (\S+) ", out).group(1)
    return out, run_id, rundata.load(rt._run_dir(run_id)).analysis


def lead(a):
    return next(s for s in a["series"] if s.get("lead"))


def said(a):
    """Every sentence a run's analysis gives a reader: the assessment, its issues, the next line and its results."""
    rows = [a["assessment"], a["next"]] + list(a["issues"])
    for s in a["series"]:
        rows += [s["summary"]] + list(s["flags"]) + ["%s %s" % (r["name"], r["value"]) for r in s["results"]]
    return "\n".join(rows)


# ================================================================== scenarios, one per finding

STEP = "plan: tc_step_1p6_to_5K_low\nsetup: {tc.heater_range: low}\nsweep: {tc.setpoint: {ramp: [{to: 5, hold: " \
       "120}], every: 1}}\nmeasure: [tc.T_sample]\n"
STAIRS = "plan: tc_steps_medium\nsetup: { tc.heater_range: medium }\nsweep:\n  tc.setpoint:\n    ramp: [{to: 10, " \
         "hold: 60}, {to: 15, hold: 60}, {to: 12, hold: 60}]\n    every: 1\n    stall: 300\nmeasure: [tc.T_sample]\n"


def test_w072_f007_a_temperature_step_is_measured(rt):
    """Tom (W072, F007): 'assessment: Nothing was measured: the plan has no measure' for 186 T_sample points. A step
    response is told against time: its τ, never 'nothing was measured'."""
    out, run_id, a = ran(rt, STEP)
    assert NOTHING not in out.lower() and NOTHING not in said(a).lower()
    s = lead(a)
    assert s["kind"] == "relaxation" and s["x"] == "time"
    tau = next(r for r in s["results"] if r["name"].startswith("time constant"))
    assert abs(tau["num"] - 15.0) < 0.5 and tau["unit"] == "s"
    assert "Record at least one measured quantity" not in a["next"]


def test_w073_w074_f024_staircase_legs_everywhere(rt):
    """Tom (W073, W074, F024): the staircase's legs, each fitted against time; describe_run's issues, the report's
    caveats and look_at say it was measured (look_at drew nothing)."""
    out, run_id, a = ran(rt, STAIRS)
    legs = [s for s in a["series"] if s.get("leg")]
    assert [s["group"] for s in legs] == ["step to 10 K", "step to 15 K", "step to 12 K"]
    for s in legs:
        tau = next(r for r in s["results"] if r["name"].startswith("time constant"))
        assert abs(tau["num"] - 15.0) < 0.5
    assert NOTHING not in rt.describe_run(run_id).lower()
    png, caption = rt.look(run_id)
    assert png is not None and "nothing to plot" not in caption
    from test_r5_reports import pdf_text, report_of
    text = pdf_text(report_of(rt, rt.make_report(runs=[run_id], title="steps")))
    assert NOTHING not in text.lower()


def field_ramp_rows(n=25, tau_s=40.0, start=1.93, end=1.6, unit_x="T", span=1.0, every=5.0):
    """A field ramp at a steady rate; a held thermometer cooling in time (Sam's mr_field_ramp, W049)."""
    rng = np.random.default_rng(3)
    rows = []
    for i in range(n):
        t = i * every
        rows.append({"t": t, "magnet.B": span * i / (n - 1),
                     "lockin.X": 2.9e-5 * (1 + 0.2 * (i / (n - 1)) ** 2) + rng.normal(0, 3e-9),
                     "tc.T_sample": end + (start - end) * math.exp(-t / tau_s) + rng.normal(0, 3e-4)})
    return rows


def test_w049_a_thermometer_cooling_during_a_field_ramp_is_told_in_time():
    """Sam (W049): 'tc.T_sample [relaxation]: 1/e over 124.1 ± 1.2 mT'. A passive read-back's settling is a drift in
    time: its τ in s, never a length in mT."""
    a = analyze_run(field_ramp_rows(), [{"key": "magnet.B", "unit": "T", "kind": "ramp"}],
                    [{"key": "lockin.X", "unit": "V"}, {"key": "tc.T_sample", "unit": "K"}], DONE,
                    readbacks={"tc.setpoint": "tc.T_sample"})
    t = next(s for s in a["series"] if s["y"] == "tc.T_sample")
    text = said(a)
    assert not re.search(r"1/e over [\d.]+ (± [\d.]+ )?mT", text)
    assert all(r.get("unit") != "T" for r in t["results"] if r["name"].startswith(("1/e", "time constant")))
    tau = next(r for r in t["results"] if r["name"].startswith("time constant"))
    assert tau["unit"] == "s" and abs(tau["num"] - 40.0) < 8
    assert "drift in time" in t["summary"]


def test_w025_a_thermometer_warming_during_a_frequency_sweep_is_told_in_time():
    """Erik (W025): 'tc.T_sample [relaxation]: 1/e over 7.478 ± 0.089 MHz' as the laser warmed the sample."""
    rng = np.random.default_rng(5)
    rows = [{"t": 2.0 * i, "mw.frequency": 2.85e9 + 4e5 * i,
             "counter.signal": 3e4 + rng.normal(0, 150),
             "tc.T_sample": 2.2 - 0.19 * math.exp(-2.0 * i / 20.0) + rng.normal(0, 5e-4)} for i in range(101)]
    a = analyze_run(rows, [{"key": "mw.frequency", "unit": "Hz", "kind": "instrument"}],
                    [{"key": "counter.signal", "unit": "counts"}, {"key": "tc.T_sample", "unit": "K"}], DONE,
                    readbacks={"tc.setpoint": "tc.T_sample"})
    assert not re.search(r"1/e over [\d.]+ (± [\d.]+ )?[kMG]?Hz", said(a))


def test_w058_repeated_readings_at_one_setting_are_repeats():
    """Alex (W058): 'X varies non-monotonically: max 12.5 nV at VG = 3 V, min -2.164 nV at VG = 3 V' for five rows all
    at VG = 3 V. They are repeats: a mean and a spread."""
    xs = [12.5e-9, -2.164e-9, 4.1e-9, 6.3e-9, 1.0e-9]
    rows = [{"t": float(i), "VG": 3.0, "X": x} for i, x in enumerate(xs)]
    a = analyze_run(rows, [{"key": "VG", "unit": "V", "kind": "instrument"}], [{"key": "X", "unit": "V"}], DONE)
    text = said(a)
    assert "varies" not in text and "structured" not in text
    s = lead(a)
    assert "5 repeated readings at VG = 3 V" in s["summary"]
    assert "repeats" in a["next"]


def test_w066_a_leakage_level_ten_times_the_noise_is_a_leakage(rt):
    """Ravi (W066): 'No leakage above the noise: smu.I ... stays within its noise (302.4 fA rms)' while the mean was
    2.974 ± 0.060 pA. The level and its drift, each as what it is."""
    plan = "plan: gate_cvs_3V_D7\nsetup:\n  smu.compliance_I: 1.0e-9\n  smu.nplc: 1\n  smu.output: true\n  smu.V: 3\n" \
           "time: {every: 5, for: 120}\nmeasure: [smu.I]\nafter:\n  smu.V: 0\n  smu.output: false\n"
    out, run_id, a = ran(rt, plan)
    assert "No leakage above the noise" not in out
    assert re.search(r"^Leakage [\d.]+ ± [\d.]+ pA( at smu.V = 3 V)?, steady \(drift -?[\d.]+ ± [\d.]+ fA/s\)\.$",
                     a["next"]), a["next"]


def vna_edge_rows(seed=1):
    """A power sweep of VNA traces whose peak sits at the window's upper edge (Priya's res_power_sweep_fine)."""
    rng = np.random.default_rng(seed)
    f = np.linspace(3.997e9, 4.003e9, 601)
    return [{"t": 0.0, "vna.power": p, "vna.S21_mag.axis": [3.997e9, 4.003e9],
             "vna.S21_mag": (0.1 + 1.0 / (1 + ((f - 4.0029e9) / 4e5) ** 2) + rng.normal(0, 0.003, f.size)).tolist()}
            for p in (-80.0, -50.0, -20.0)]


VNA_EDGES = {"vna.power": {"above": [0.0, "vna.power's upper limit (the lab config's)"],
                           "below": [-90.0, "vna.power's lower limit (the lab config's)"]}}


def test_w031_w033_a_traces_frequency_edge_never_cites_the_power_limit():
    """Priya (W031, W033): 'the peak reaches the edge of the sweep; widen the range ...; but the lab lets vna.power go
    only to 0 dBm here'. The trace's frequency is what to widen; vna.power's limit has nothing to do with it."""
    a = analyze_run(vna_edge_rows(), [{"key": "vna.power", "unit": "dBm", "kind": "instrument"}],
                    [{"key": "vna.S21_mag", "unit": "", "kind": "trace", "x_unit": "Hz"}], dict(DONE, edges=VNA_EDGES))
    assert "vna.power go only" not in said(a) and "vna.power's" not in said(a)
    assert any("runs off the sweep's upper end; widen frequency past 4.003 GHz" in i for i in a["issues"]), a["issues"]
    assert a["next"] == "Widen frequency past 4.003 GHz to see the whole peak."


def test_w063_extending_an_amplitude_names_its_upper_limit():
    """Alex (W063): 'extend the range ...; but the lab lets amplitude go only to 0 V here (lockin.amplitude's lower
    limit)'. Going up meets the upper limit."""
    said_x = dict(edges={"lockin.amplitude": {"above": [0.1, "lockin.amplitude's upper limit (the lab config's)"],
                                              "below": [0.0, "lockin.amplitude's lower limit (the lab config's)"]}},
                  range={"lockin.amplitude": (0.01, 0.06)}, x="lockin.amplitude", drive={},
                  units={"lockin.amplitude": "V"})
    out = _within_lab("The response is linear; extend the range to look for where it stops being linear.", said_x)
    assert "0 V" not in out and "lower limit" not in out
    assert "100 mV" in out and "upper limit" in out


def test_w064_mei_a_microvolt_signal_on_a_one_volt_sensitivity_is_an_issue():
    """Dr. Larsen (W064), Mei: 'All 45 points recorded; no problems found' with 2.2-2.9 µV on a 1 V sensitivity."""
    rng = np.random.default_rng(2)
    rows = [{"t": 5.0 * i, "tc.T_sample": 2 + 0.2 * i, "lockin.X": 2.2e-6 + 1.5e-8 * i + rng.normal(0, 2e-9)}
            for i in range(45)]
    meta = dict(DONE, full_scale={"lockin.X": [1.0, "lockin.sensitivity"]})
    a = analyze_run(rows, [{"key": "tc.T_sample", "unit": "K", "kind": "instrument"}],
                    [{"key": "lockin.X", "unit": "V"}], meta)
    assert "no problems found" not in a["assessment"]
    assert any(i.startswith("lockin.X is at most 2.") and "on a 1 V sensitivity (2." in i and
               "ppm of full scale): set lockin.sensitivity to 5 µV, then repeat" in i
               for i in a["issues"]), a["issues"]
    assert a["next"] == "Set lockin.sensitivity to 5 µV, then repeat.", a["next"]


def test_an_overloaded_lock_in_leads_the_next_step_and_no_signal_is_no_sensitivity_issue():
    """At full scale the points are clipped: raise the sensitivity first. A reading with no signal says that, not
    'set the sensitivity near the signal'."""
    rows = [{"t": float(i), "smu.V": 0.1 * i, "lockin.X": min(1e-3, 2e-4 * i)} for i in range(11)]
    a = analyze_run(rows, [{"key": "smu.V", "unit": "V", "kind": "instrument"}], [{"key": "lockin.X", "unit": "V"}],
                    dict(DONE, full_scale={"lockin.X": [1e-3, "lockin.sensitivity"]}))
    assert any("lockin.X reaches the 1 mV full scale of lockin.sensitivity (overload)" in i for i in a["issues"])
    assert a["next"] == "Raise lockin.sensitivity, then repeat."
    rng = np.random.default_rng(0)
    rows = [{"t": float(i), "smu.V": 0.1 * i, "lockin.X": float(rng.normal(0, 5e-9))} for i in range(21)]
    a = analyze_run(rows, [{"key": "smu.V", "unit": "V", "kind": "instrument"}], [{"key": "lockin.X", "unit": "V"}],
                    dict(DONE, full_scale={"lockin.X": [1.0, "lockin.sensitivity"]}))
    assert not any("sensitivity" in i for i in a["issues"]) and "sensitivity" not in a["next"]


def test_w064_the_engine_knows_the_lock_ins_sensitivity(rt):
    """Through the engine: the sensitivity the run measured at reaches the analysis (the lock-in set to 1 V)."""
    plan = "plan: tiny_x\nsetup: {lockin.amplitude: 0.001, lockin.sensitivity: 1}\n" \
           "sweep: {smu.V: {from: 0, to: 1, step: 0.1}}\nmeasure: [lockin.X]\nafter: {lockin.amplitude: 0}\n"
    out, run_id, a = ran(rt, plan)
    assert "no problems found" not in a["assessment"]
    assert any("sensitivity" in i for i in a["issues"]), a["issues"]


def test_sofia_a_peak_whose_flank_runs_off_the_sweep_is_flagged():
    """Sofia (F320): a peak at 1.5 V with a 1.6 V FWHM swept to 2 V: its right half maximum past the end was 'no
    problems found'."""
    rng = np.random.default_rng(4)
    v = np.linspace(-1.0, 2.0, 61)
    y = 1e-6 + 8e-6 / (1 + ((v - 1.5) / 0.8) ** 2) + rng.normal(0, 5e-9, v.size)
    rows = [{"t": float(i), "smu.V": float(x), "lockin.X": float(z)} for i, (x, z) in enumerate(zip(v, y))]
    a = analyze_run(rows, [{"key": "smu.V", "unit": "V", "kind": "instrument"}], [{"key": "lockin.X", "unit": "V"}],
                    DONE)
    assert "no problems found" not in a["assessment"]
    assert any("runs off the sweep's upper end; widen smu.V past 2 V" in i for i in a["issues"]), a["issues"]
    assert a["next"].startswith("Widen smu.V past 2 V")


def test_sofia_a_maps_profile_peak_running_off_the_map_is_flagged():
    """Sofia (F320): her gate x field map's peak along smu.V (1.5 V, FWHM 1.6 V) swept to 2 V was 'no problems
    found'; the 3 µV signal sat on a 1 V sensitivity too."""
    rng = np.random.default_rng(8)
    rows, t = [], 0.0
    for b in np.linspace(-1, 1, 11):
        for v in np.linspace(-2, 2, 41):
            rows.append({"t": t, "magnet.B": float(b), "smu.V": float(v),
                         "lockin.X": float((1 + 0.2 * b * b) * (1e-6 + 8e-6 / (1 + ((v - 1.5) / 0.8) ** 2)) +
                                           rng.normal(0, 1.5e-8))})
            t += 1.0
    a = analyze_run(rows, [{"key": "magnet.B", "unit": "T", "kind": "instrument"},
                           {"key": "smu.V", "unit": "V", "kind": "instrument"}], [{"key": "lockin.X", "unit": "V"}],
                    dict(DONE, full_scale={"lockin.X": [1.0, "lockin.sensitivity"]}))
    assert "no problems found" not in a["assessment"]
    assert "lockin.X: the peak runs off the sweep's upper end; widen smu.V past 2 V" in a["issues"], a["issues"]
    assert any(i.startswith("lockin.X is at most ") and "1 V sensitivity" in i for i in a["issues"])
    assert a["next"] == "Set lockin.sensitivity to 20 µV, then repeat."   # the sensitivity first
    a = analyze_run(rows, [{"key": "magnet.B", "unit": "T", "kind": "instrument"},
                           {"key": "smu.V", "unit": "V", "kind": "instrument"}], [{"key": "lockin.X", "unit": "V"}],
                    DONE)
    assert a["next"] == "Widen smu.V past 2 V to see the whole peak."


def test_a_guard_readings_peak_off_the_edge_is_never_told_to_go_further():
    """Safety: a leakage that guards the gate, its peak running off the sweep's end, is never told to widen the gate
    toward it (what the guard wording refused before is still refused)."""
    rng = np.random.default_rng(9)
    v = np.linspace(0.0, 2.0, 41)
    i = 1e-12 + 4e-11 / (1 + ((v - 1.9) / 0.4) ** 2) + rng.normal(0, 2e-14, v.size)
    rows = [{"t": float(k), "smu.V": float(x), "smu.I": float(y)} for k, (x, y) in enumerate(zip(v, i))]
    meta = dict(DONE, guards=["smu.I"], guarding={"smu.I": {"unit": "A", "drives": ["smu.V"], "drive_unit": "V",
                                                            "limit": 1e-9}})
    a = analyze_run(rows, [{"key": "smu.V", "unit": "V", "kind": "instrument"}], [{"key": "smu.I", "unit": "A"}],
                    meta)
    assert any("runs off the sweep's upper end" in f for f in lead(a)["flags"]), lead(a)["flags"]
    assert not re.search(r"\bwiden\b", said(a)) and not re.search(r"\b(widen|extend)\b", a["next"]), said(a)


def gate_rows(seed=0):
    rng = np.random.default_rng(seed)
    v = np.linspace(0, 3, 31)
    y = 1e-6 + 8e-6 / (1 + ((v - 1.5) / 0.5) ** 2) + rng.normal(0, 5e-9, v.size)
    return [{"t": float(i), "smu.V": float(x), "lockin.X": float(z)} for i, (x, z) in enumerate(zip(v, y))]


@pytest.mark.parametrize("material,label", [("", "peak centre"), ("graphene", "Dirac point")])
def test_w015_a_dirac_point_only_on_a_mounted_dirac_material(material, label):
    """Prof. Adeyemi (W015): 'key result: Dirac point 1.5003 ± 0.0002 V' with no device mounted."""
    meta = dict(DONE, analysis={"type": "gate_sweep"}, **({"material": material} if material else {}))
    a = analyze_run(gate_rows(), [{"key": "smu.V", "unit": "V", "kind": "instrument"}],
                    [{"key": "lockin.X", "unit": "V"}], meta)
    assert a["headline"]["name"] == label
    if not material:
        assert "Dirac" not in said(a)


def test_w021_never_a_rabi_at_the_centre_of_one_line_through_two():
    """Erik (W021): 'Set the microwave to a line's center (2.86999 ± 0.00015 GHz) and run a Rabi there' where that
    centre lay between two lines 5 MHz apart."""
    rng = np.random.default_rng(6)
    f = np.linspace(2.855e9, 2.885e9, 101)
    y = 1 - 0.08 / (1 + ((f - 2.8675e9) / 2.5e6) ** 2) - 0.08 / (1 + ((f - 2.8725e9) / 2.5e6) ** 2) + \
        rng.normal(0, 0.003, f.size)
    s = analyze_curve(f.tolist(), y.tolist(), "mw.frequency", "counter.contrast", "Hz", "", "lorentzian")
    s["y"] = "counter.contrast"
    nxt = _next_step(s, [], protocol="cw")
    assert "run a Rabi there" not in nxt
    assert "never a Rabi between them" in nxt


# ================================================================== the truth corpus

def corpus():
    """(name, rows, axes, measures, meta, readbacks, check): synthetic runs with known truth."""
    cases = []
    for seed in range(3):
        rng = np.random.default_rng(seed)
        # a tc staircase whose only reading is the ramp's own (recorded as its axis)
        rows, t, T = [], 0.0, 1.6
        legs = []
        for to in (5.0, 10.0, 8.0):
            legs.append({"to": to, "began_t": t})
            T0 = T
            for k in range(120):
                T = to + (T0 - to) * math.exp(-k / 15.0)
                rows.append({"t": t, "tc.T_sample": T + rng.normal(0, 2e-3)})
                t += 1.0
        cases.append(("staircase-%d" % seed, rows, [{"key": "tc.T_sample", "unit": "K", "kind": "ramp"}], [],
                      dict(DONE, legs=legs), {}, "legs"))
        # a field sweep whose T_sample drifts in time
        cases.append(("field-drift-%d" % seed, field_ramp_rows(tau_s=30 + 10 * seed),
                      [{"key": "magnet.B", "unit": "T", "kind": "ramp"}],
                      [{"key": "lockin.X", "unit": "V"}, {"key": "tc.T_sample", "unit": "K"}], DONE,
                      {"tc.setpoint": "tc.T_sample"}, "in-time"))
        # a frequency sweep with T_sample warming
        rows = [{"t": 2.0 * i, "mw.frequency": 2.85e9 + 4e5 * i, "counter.signal": 3e4 + rng.normal(0, 150),
                 "tc.T_sample": 2.2 - 0.19 * math.exp(-2.0 * i / (15.0 + 5 * seed)) + rng.normal(0, 5e-4)}
                for i in range(101)]
        cases.append(("freq-warming-%d" % seed, rows, [{"key": "mw.frequency", "unit": "Hz", "kind": "instrument"}],
                      [{"key": "counter.signal", "unit": "counts"}, {"key": "tc.T_sample", "unit": "K"}], DONE,
                      {"tc.setpoint": "tc.T_sample"}, "in-time"))
        # 5 repeated readings at one VG
        rows = [{"t": float(i), "VG": 3.0, "X": float(rng.normal(4e-9, 6e-9))} for i in range(5)]
        cases.append(("repeats-%d" % seed, rows, [{"key": "VG", "unit": "V", "kind": "instrument"}],
                      [{"key": "X", "unit": "V"}], DONE, {}, "repeats"))
        # a peak cut off at the sweep's end
        v = np.linspace(-1.0, 2.0, 61)
        y = 1e-6 + 8e-6 / (1 + ((v - 1.5 - 0.05 * seed) / 0.8) ** 2) + rng.normal(0, 5e-9, v.size)
        rows = [{"t": float(i), "smu.V": float(x), "lockin.X": float(z)} for i, (x, z) in enumerate(zip(v, y))]
        cases.append(("cut-peak-%d" % seed, rows, [{"key": "smu.V", "unit": "V", "kind": "instrument"}],
                      [{"key": "lockin.X", "unit": "V"}], DONE, {}, "edge"))
        # 3 µV at 1 V sensitivity
        rows = [{"t": 5.0 * i, "tc.T_sample": 2 + 0.2 * i, "lockin.X": 3e-6 + 1e-8 * i + rng.normal(0, 2e-9)}
                for i in range(45)]
        cases.append(("sensitivity-%d" % seed, rows, [{"key": "tc.T_sample", "unit": "K", "kind": "instrument"}],
                      [{"key": "lockin.X", "unit": "V"}], dict(DONE, full_scale={"lockin.X": [1.0,
                                                                                         "lockin.sensitivity"]}),
                      {}, "scale"))
        # a leakage level ten times its noise, no drift
        rows = [{"t": 5.0 * i, "time": 5.0 * i, "smu.I": 3e-12 + rng.normal(0, 3e-13)} for i in range(25)]
        cases.append(("leak-level-%d" % seed, rows, [{"key": "time", "unit": "s", "kind": "time"}],
                      [{"key": "smu.I", "unit": "A"}],
                      dict(DONE, guards=["smu.I"], guarding={"smu.I": {"unit": "A", "drives": ["smu.V"],
                                                                       "drive_unit": "V", "limit": 1e-9}}),
                      {}, "leak"))
        # a gate sweep with no device, and one on graphene
        cases.append(("gate-bare-%d" % seed, gate_rows(seed), [{"key": "smu.V", "unit": "V", "kind": "instrument"}],
                      [{"key": "lockin.X", "unit": "V"}], dict(DONE, analysis={"type": "gate_sweep"}), {}, "no-dirac"))
        cases.append(("gate-graphene-%d" % seed, gate_rows(seed),
                      [{"key": "smu.V", "unit": "V", "kind": "instrument"}], [{"key": "lockin.X", "unit": "V"}],
                      dict(DONE, analysis={"type": "gate_sweep"}, material="graphene"), {}, "dirac"))
        # an amplitude sweep with a linear response whose upper limit is 0.1 V
        a = np.linspace(0.01, 0.06, 11)
        rows = [{"t": float(i), "lockin.amplitude": float(x), "lockin.X": float(1e-4 * x + rng.normal(0, 1e-9))}
                for i, x in enumerate(a)]
        cases.append(("amplitude-%d" % seed, rows, [{"key": "lockin.amplitude", "unit": "V", "kind": "instrument"}],
                      [{"key": "lockin.X", "unit": "V"}],
                      dict(DONE, edges={"lockin.amplitude": {
                          "above": [0.1, "lockin.amplitude's upper limit (the lab config's)"],
                          "below": [0.0, "lockin.amplitude's lower limit (the lab config's)"]}}), {}, "upper"))
        cases.append(("vna-edge-%d" % seed, vna_edge_rows(seed), [{"key": "vna.power", "unit": "dBm",
                                                                   "kind": "instrument"}],
                      [{"key": "vna.S21_mag", "unit": "", "kind": "trace", "x_unit": "Hz"}],
                      dict(DONE, edges=VNA_EDGES), {}, "trace-edge"))
    return cases


CASES = corpus()


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_corpus_invariants(case):
    name, rows, axes, measures, meta, readbacks, check = case
    a = analyze_run(rows, axes, measures, meta, readbacks=readbacks)
    text = said(a)
    assert NOTHING not in text.lower()   # points recorded are measured
    assert not re.search(r"1/e over [-\d.]+ (± [\d.]+ )?(mT|T|[kMG]?Hz)\b", text)   # never a length along x
    if check == "legs":
        legs = [s for s in a["series"] if s.get("leg")]
        assert len(legs) == 3 and all(s["x"] == "time" for s in legs)
        for s in legs:
            tau = next(r for r in s["results"] if r["name"].startswith("time constant"))
            assert abs(tau["num"] - 15.0) < 1.0
    elif check == "in-time":
        t = next(s for s in a["series"] if s["y"] == "tc.T_sample")
        assert all(r.get("unit") in ("s", "K", "K/s", "") for r in t["results"]), t["results"]
    elif check == "repeats":
        assert "varies" not in text and "repeated readings at VG = 3 V" in text
    elif check == "edge":
        assert "no problems found" not in a["assessment"]
        assert any("runs off the sweep's upper end" in i for i in a["issues"])
    elif check == "scale":
        assert "no problems found" not in a["assessment"]
        assert any("sensitivity" in i for i in a["issues"])
    elif check == "leak":
        assert "No leakage above the noise" not in text
        assert "leakage" not in a["next"].lower() or re.match(r"Leakage [23]\.\d+ ± [\d.]+ pA, steady", a["next"])
    elif check == "no-dirac":
        assert "Dirac" not in text and (a["headline"] or {}).get("name") != "Dirac point"
    elif check == "dirac":
        assert a["headline"]["name"] == "Dirac point"
    elif check == "trace-edge":
        assert "vna.power" not in a["next"] and not any("vna.power go" in i for i in a["issues"])
        assert any("widen frequency past 4.003 GHz" in i for i in a["issues"])
    elif check == "upper":
        nxt = a["next"]
        assert " 0 V" not in nxt and "lower limit" not in nxt
        if "the lab lets" in nxt or "not possible here" in nxt:
            assert "100 mV" in nxt


@pytest.mark.parametrize("seed", range(3))
def test_corpus_odmr_doublet_no_rabi_at_the_centre(seed):
    """An ODMR doublet told as one line: never a Rabi at its centre, between the two."""
    rng = np.random.default_rng(seed)
    f = np.linspace(2.855e9, 2.885e9, 101)
    split = 4.5e6 + 0.5e6 * seed
    y = 1 - 0.08 / (1 + ((f - 2.87e9 + split / 2) / 2.5e6) ** 2) - \
        0.08 / (1 + ((f - 2.87e9 - split / 2) / 2.5e6) ** 2) + rng.normal(0, 0.003, f.size)
    s = analyze_curve(f.tolist(), y.tolist(), "mw.frequency", "counter.contrast", "Hz", "", "lorentzian")
    s["y"] = "counter.contrast"
    for protocol in ("cw", "pulsed_odmr"):
        nxt = _next_step(s, [], protocol=protocol)
        assert "run a Rabi there" not in nxt and "Use a line's center" not in nxt


# ================================================================== the verifier's follow-ups

ERIK_CW = "plan: cw_odmr_fine\nsetup:\n  laser.emission: on\n  laser.shutter: open\n  laser.power: 1\n" \
          "  mw.power: -5\n  mw.output: on\n  pg.protocol: cw\n  counter.integration: 0.5\n  pg.running: on\n" \
          "sweep:\n  mw.frequency: {from: 2.845e9, to: 2.895e9, step: 0.5e6}\n" \
          "measure: [counter.signal, counter.reference, counter.contrast]\n" \
          "analysis: {type: cw_odmr, x: mw.frequency, signal: counter.contrast}\n" \
          "after:\n  pg.running: off\n  mw.output: off\n  laser.shutter: closed\n  laser.emission: off\n"


def test_w021_eriks_own_plan_never_sends_the_rabi_to_the_midpoint(rt):
    """Erik (W021), his exact plan on the simulated lab: one 10.6 MHz Lorentzian (R² 0.948) over the strain-split
    doublet was 'Set the microwave to a line's center (2.86997 GHz) and run a Rabi there'."""
    out, run_id, a = ran(rt, ERIK_CW)
    assert "run a Rabi there" not in a["next"] and "run a Rabi there" not in out
    assert a["next"].startswith("Two lines (") and "never between them" in a["next"], a["next"]
    assert "no problems found" not in a["assessment"]
    c1, _, c2, _ = lead(a)["pair"]
    assert 2.865e9 < c1 < 2.8695e9 < 2.8705e9 < c2 < 2.875e9


@pytest.mark.parametrize("seed", range(3))
def test_one_true_odmr_line_still_gets_its_rabi(seed):
    """The pair check is no caveat on every line: one Lorentzian with noise keeps 'run a Rabi there'."""
    rng = np.random.default_rng(seed)
    f = np.linspace(2.80e9, 2.84e9, 101)
    y = 1 - 0.1 / (1 + ((f - 2.82e9) / 3e6) ** 2) + rng.normal(0, 0.008, f.size)
    rows = [{"t": float(i), "mw.frequency": float(x), "counter.contrast": float(z)} for i, (x, z) in
            enumerate(zip(f, y))]
    a = analyze_run(rows, [{"key": "mw.frequency", "unit": "Hz", "kind": "instrument"}],
                    [{"key": "counter.contrast", "unit": ""}], dict(DONE, analysis={"type": "cw_odmr"}))
    assert "pair" not in lead(a) and "run a Rabi there" in a["next"], a["next"]


def test_an_overloaded_reading_heads_nothing_and_asks_no_wider_sweep():
    """A peak's falling side under a 5 µV clip was 'key result: lockin.X has a dip at smu.V = 2.96 V' beside
    'widen smu.V past 3 V' and the overload issue. The clip is no line, edge or headline."""
    v = np.linspace(1.2, 3.0, 37)
    rows = [{"t": float(i), "smu.V": float(x), "lockin.X": float(min(5e-6, 1e-6 + 8e-6 / (1 + ((x - 1.5) / 0.8) ** 2)))}
            for i, x in enumerate(v)]
    a = analyze_run(rows, [{"key": "smu.V", "unit": "V", "kind": "instrument"}], [{"key": "lockin.X", "unit": "V"}],
                    dict(DONE, full_scale={"lockin.X": [5e-6, "lockin.sensitivity"]}))
    text = said(a)
    assert a["headline"] is None
    assert not re.search(r"\b(dip|peak)\b", a["assessment"]) and "widen" not in text, text
    assert "clipped at the 5 µV full scale of lockin.sensitivity" in lead(a)["summary"]
    assert a["next"] == "Raise lockin.sensitivity, then repeat."


def test_the_sensitivity_leads_the_assessment_and_the_next_step_over_a_settle_issue():
    """probe_sens_1V: a 9.7 µV peak on 1 V, its settle issue first, lost the sensitivity from the assessment, and
    'next' called the peak well resolved."""
    rng = np.random.default_rng(1)
    v = np.linspace(0, 3, 31)
    y = 1e-6 + 8.7e-6 / (1 + ((v - 1.5) / 0.8) ** 2) + rng.normal(0, 1e-8, v.size)
    rows = [{"t": float(i), "smu.V": float(x), "lockin.X": float(z)} for i, (x, z) in enumerate(zip(v, y))]
    a = analyze_run(rows, [{"key": "smu.V", "unit": "V", "kind": "instrument"}], [{"key": "lockin.X", "unit": "V"}],
                    dict(DONE, full_scale={"lockin.X": [1.0, "lockin.sensitivity"]},
                         warnings=["settle 0.3 s is under 5 × lockin.tc: settle ≥ 0.5 s"]))
    assert "1 V sensitivity" in a["assessment"], a["assessment"]
    assert a["next"] == "Set lockin.sensitivity to 20 µV, then repeat.", a["next"]


def test_w064_larsens_procedure_at_the_one_volt_she_found(rt):
    """Dr. Larsen (W064), her RvsT plan with the lock-in at 1 V as she found it: the issue, the next step fixes the
    sensitivity first (it said 'widen tc.T_sample past 17.98 K'), and the reading is named as her chain reads it."""
    rt.set("lockin", "sensitivity", 1)
    plan = "plan: phys401_RvsT\npreconditions: [\"tc.T_sample < 25\"]\nsetup: {lockin.amplitude: 0.01, lockin.tc: " \
           "0.3, tc.heater_range: medium, tc.setpoint: 18}\nsweep:\n  tc.setpoint: {ramp: [{to: 1.6}], every: 2, " \
           "read: tc.T_sample, within: 0.05}\nmeasure: [lockin.X, lockin.Y, tc.T_sample]\n" \
           "after: {lockin.amplitude: 0, tc.heater_range: off}\n"
    out, run_id, a = ran(rt, plan)
    assert "no problems found" not in a["assessment"]
    assert re.search(r"lockin\.X is at most [\d.]+ [nµ]V on a 1 V sensitivity", a["assessment"]), a["assessment"]
    assert re.match(r"Set lockin\.sensitivity to \d+ [nµ]V, then repeat\.$", a["next"]), a["next"]


def test_repeats_at_one_inner_setting_are_compared_along_the_outer_loop():
    """probe_repeat_2d: magnet.B [0, 0.5] x smu.V [3, 3, 3, 3] was 'lockin.X ... at smu.V = 3 V, 3 V, 3 V' and 'Take
    more points across the range'; X moved 5 % with the field, unsaid."""
    rng = np.random.default_rng(3)
    rows, t = [], 0.0
    for b, level in ((0.0, 2.90e-6), (0.5, 3.04e-6)):
        for _ in range(4):
            rows.append({"t": t, "magnet.B": b, "smu.V": 3.0, "lockin.X": level + float(rng.normal(0, 4e-9))})
            t += 1.0
    a = analyze_run(rows, [{"key": "magnet.B", "unit": "T", "kind": "instrument"},
                           {"key": "smu.V", "unit": "V", "kind": "instrument"}], [{"key": "lockin.X", "unit": "V"}],
                    DONE)
    s = lead(a)
    assert "4 repeats at each magnet.B" in s["summary"] and "changes by 1" in s["summary"], s["summary"]
    assert "smu.V = 3 V, 3 V" not in said(a) and "across the range" not in a["next"]
    assert a["next"].startswith("These are repeats at smu.V = 3 V; lockin.X changes by "), a["next"]
    assert a["next"].endswith("sweep magnet.B over more values to tell how.")


def test_a_scripts_own_column_named_after_a_lock_in_reading_has_its_full_scale():
    """Mei: the sensitivity check never ran for script runs. A script's column X, read from lockin.X, is checked."""
    from labharness.analysis import full_scales
    lab = build_virtual_lab(seed=1)
    got = full_scales(lab, {"lockin.sensitivity": 1.0}, {}, [{"key": "X", "unit": "V"}], ["lockin.X", "smu.V"])
    assert got == {"X": [1.0, "lockin.sensitivity"]}
    assert full_scales(lab, {"lockin.sensitivity": 1.0}, {}, [{"key": "X", "unit": "V"}]) == {}
