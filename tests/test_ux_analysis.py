"""What ten researchers found in the automatic analysis, the fits and the pulse-sequence checks (UX test
2026-12-22): a forced Lorentzian on a power sweep's noise-limited rows made a "center shift" out of single noise
spikes and asked for a finer step; an echo's per-window counts were called T2; the next step told people to rerun
after a breakdown, to extend a leakage test and to resweep a 2009 log; a flat run whose output was off said "check the
wiring"; a guarded leakage lost the headline to a flat thermometer; a Rabi was a parabola; unweighted fits judged
themselves with a unit-dependent chi²; and a counter window past the end of its laser pulse passed the checks."""
import math
import re
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

from labharness import fitting  # noqa: E402
from labharness.analysis import analyze_curve, analyze_run  # noqa: E402

S21 = {"key": "vna.S21", "unit": "dB", "kind": "trace", "x_unit": "Hz"}
POWER = [{"key": "vna.power", "unit": "dBm", "kind": "instrument"}]


def power_sweep(noises, seed=0):
    """A resonator's S21 in dB at each VNA power: a 12 dB line 750 kHz wide on -27 dB, 401 points over 4 MHz (10 kHz
    a step), with the noise in dB that power leaves (5 dB rms at -80 dBm, a few hundredths at -20)."""
    rng = np.random.default_rng(seed)
    f = np.linspace(3.998e9, 4.002e9, 401)
    line = 10 * np.log10(10 ** -2.7 + (10 ** -1.5 - 10 ** -2.7) / (1 + (2 * (f - 4e9) / 750e3) ** 2))
    rows = []
    for i, (p, noise) in enumerate(noises):
        rows.append({"i": i, "vna.power": p, "vna.S21": (line + rng.normal(0, noise, f.size)).tolist(),
                     "vna.S21.axis": [3.998e9, 4.002e9]})
    return rows

# ------------------------------------------------------------------ A1: fits that follow a single point


def test_a_lorentzian_narrower_than_the_step_fails_the_fit():
    """fit_run on a noise-limited row: 'fwhm = 13.2 ± 1.5 kHz ... warning: the fit follows a single point', and no
    FAILED, though data.md says a fit that leaves its width undetermined starts with FAILED."""
    x = np.arange(0.0, 101.0)
    y = np.random.default_rng(1).normal(0, 1, x.size)
    y[49:52] += [4.5, 30, 3.6]   # a noise spike, its neighbours a little up
    r = fitting.fit(fitting.MODELS["lorentzian"](), x, y)
    assert r["converged"]
    assert abs(next(p["value"] for p in r["params"] if p["name"] == "fwhm")) < 1
    assert r["failed"] and "narrower than the step between points" in r["failed"], r["failed"]
    assert fitting.fit_text(r)[0].startswith("FAILED: fwhm")
    wide = fitting.fit(fitting.MODELS["lorentzian"](), x, 10 / (1 + ((x - 50) / 4) ** 2) + y * 0.1)
    assert wide["failed"] is None


def test_a_forced_lorentzian_on_noise_limited_rows_is_no_result_and_no_trend():
    """analyze_run with model lorentzian on a power sweep: 'the peak center changes by up to 251 ± 31 kHz (at
    -60 dBm)', and 'the peak is under-resolved (FWHM 4.191 kHz ≈ 0.4 steps); use a step ≤ 838.2 Hz'."""
    rows = power_sweep([(-80, 5.0), (-70, 5.0), (-60, 5.0), (-40, 0.3), (-30, 0.1), (-20, 0.03)], seed=2)
    a = analyze_run(rows, POWER, [S21], {"status": "done", "points": 6}, force="lorentzian")
    by = {s["group"]: s for s in a["series"]}
    for p in ("-80 dBm", "-70 dBm", "-60 dBm"):
        s = by["vna.power = " + p]
        assert s["kind"] == "no fit" and not s.get("params"), (p, s["summary"])
        assert "under-resolved" not in " ".join(s["flags"])
    for p in ("-40 dBm", "-30 dBm", "-20 dBm"):
        assert by["vna.power = " + p]["kind"] == "peak"
    text = " ".join(a["trends"]) + a["assessment"] + a["next"]
    assert "under-resolved" not in text and "use a step" not in text, text
    assert a["trends"][0].startswith("from vna.power = -40 dBm to -20 dBm"), a["trends"]
    assert "noise-limited at -80 dBm, -70 dBm, -60 dBm: average more" in a["trends"][0], a["trends"]
    assert re.match(r"vna\.S21 \(vna\.power = -\d0 dBm\) has a peak", a["assessment"]), a["assessment"]   # (F140)

def test_a_trend_says_why_each_row_has_no_fit():
    """A T1 against temperature, a forced exponential, tau swept to 100 µs: at 4 K (T1 3 ms) 'no fit (R² 0.485)', and
    the trend '...; noise-limited at 4 K: average more'. Those points aren't noisy: the decay outlasts the sweep."""
    rng = np.random.default_rng(3)
    rows = []
    for temp, t1 in ((4.0, 3e-3), (6.0, 2e-3), (10.0, 40e-6), (20.0, 20e-6), (30.0, 10e-6)):
        for tau in np.linspace(0, 100e-6, 41):
            rows.append({"i": len(rows), "temp.T": temp, "pg.tau": tau,
                         "counter.contrast": 1 - 0.1 * (1 - math.exp(-tau / t1)) + rng.normal(0, 0.001)})
    a = analyze_run(rows, [{"key": "temp.T", "unit": "K", "kind": "instrument"}] + TAU,
                    [{"key": "counter.contrast", "unit": "", "kind": "scalar"}],
                    {"status": "done", "points": len(rows), "protocol": "t1"}, force="exponential")
    (trend,) = a["trends"]
    where = re.search(r"; at (4 K(, 6 K)?) the decay is longer than the sweep: extend pg.tau", trend)
    assert where and "noise-limited" not in trend, trend
    assert a["next"] == "Extend pg.tau at temp.T = %s: the decay there is longer than the sweep." % where.group(1), \
        a["next"]
    by = {s["group"]: s for s in a["series"]}
    assert by["temp.T = 4 K"]["limited"] == "beyond" and "100 µs sweep" in by["temp.T = 4 K"]["summary"]

# ------------------------------------------------------------------ A3: an echo's per-window counts are no T2

COUNTER = [{"key": "counter.signal", "unit": "counts", "kind": "scalar"},
           {"key": "counter.reference", "unit": "counts", "kind": "scalar"},
           {"key": "counter.contrast", "unit": "", "kind": "scalar"}]
TAU = [{"key": "pg.tau", "unit": "s", "kind": "instrument"}]


def echo_rows(taus, t2=40e-6, seed=3):
    """A Hahn echo as the test lab's counter reads it: each window's counts fall as the period (tau + 4 µs) grows at a
    fixed integration time; their ratio decays with T2 (10 % darker when the echo is gone)."""
    rng = np.random.default_rng(seed)
    rows = []
    for i, t in enumerate(taus):
        ref = 5e4 * 4e-6 / (t + 4e-6)
        sig = ref * (1 - 0.1 * 0.5 * (1 - math.exp(-(t / t2) ** 3)))
        r, s = round(ref + rng.normal(0, math.sqrt(ref))), round(sig + rng.normal(0, math.sqrt(sig)))
        rows.append({"i": i, "pg.tau": t, "counter.signal": s, "counter.reference": r, "counter.contrast": s / r})
    return rows


def test_an_echos_signal_and_reference_counts_are_never_its_t2_or_its_headline():
    """'counter.signal [relaxation]: time constant τ (T2) 11.17 ± 0.46 µs ... counter.reference ... (T2) 10.90 µs',
    and the report's headline '11.2 ± 0.5 µs time constant tau (T2), counter.signal': the counts fall only because
    the period grows at a fixed integration time."""
    a = analyze_run(echo_rows(np.linspace(2e-6, 100e-6, 50)), TAU, COUNTER,
                    {"status": "done", "points": 50, "protocol": "hahn_echo"})
    parts = [s for s in a["series"] if s["y"] in ("counter.signal", "counter.reference")]
    assert all("T2" not in s["summary"] and not any("T2" in r["name"] for r in s["results"]) for s in parts), \
        [s["summary"] for s in parts]
    assert a["assessment"].startswith("counter.contrast"), a["assessment"]
    assert a["series"][0]["y"] == "counter.contrast"   # its results first: a report's key result is the contrast's
    told = [i for i in a["issues"] if i.startswith("counter.signal") and "period lengthens" in i]
    assert told, a["issues"]
    contrast = a["series"][0]
    if contrast["kind"] == "relaxation":
        assert any("(T2)" in r["name"] for r in contrast["results"])

# ------------------------------------------------------------------ A5: a guarded reading with a trend over a flat one

GATE = [{"key": "smu.V", "unit": "V", "kind": "instrument"}]


def leakage_rows(n=31, seed=4):
    """A gate-leakage test at 5 K: smu.I rises 1 pA/V over the noise (25σ), the thermometer holds still."""
    rng = np.random.default_rng(seed)
    return [{"i": i, "smu.V": v, "smu.I": 1.0e-12 * v + rng.normal(0, 1.5e-13), "tc.T_sample": 5 + rng.normal(0, 2e-3)}
            for i, v in enumerate(np.linspace(0, 3, n))]


def test_a_guarded_reading_with_a_trend_leads_over_a_flat_housekeeping_channel():
    """gate_leakage_5K measured [smu.I, tc.T_sample] with a leakage guard on smu.I: 'tc.T_sample does not depend on
    smu.V ...' while smu.I's slope was 25 σ, and the report said 'No dependence on smu.V within the noise'."""
    a = analyze_run(leakage_rows(), GATE, [{"key": "smu.I", "unit": "A", "kind": "scalar"},
                                           {"key": "tc.T_sample", "unit": "K", "kind": "scalar"}],
                    {"status": "done", "points": 31, "guards": ["smu.I"]})
    assert a["assessment"].startswith("smu.I is linear in smu.V"), a["assessment"]
    assert "No dependence" not in a["next"] and "does not depend" not in a["assessment"], a["next"]

# ------------------------------------------------------------------ A6: the next step after a trip, a decline, a Stop


LEAK = [{"key": "smu.I", "unit": "A", "kind": "scalar"}]


@pytest.mark.parametrize("reason, said", [
    ("smu.V tripped at 12.05 V: |smu.I| = 10.01 nA > 1 nA; back to 0 V; output off",
     "smu.V tripped at 12.05 V (|smu.I| = 10.01 nA > 1 nA): check the device before going further; a jump in "
     "leakage can be breakdown."),
    ("declined: smu.V stays 500 mV", "A person declined a step the run asked for: look at the points it took before "
                                     "asking for more."),
    ("stop requested", "Stopped on request")])
def test_the_next_step_after_a_trip_a_decline_or_a_stop_never_says_rerun(reason, said):
    """Sam's leakage trip at 12.05 V (the toy gate's breakdown) and Alex's declined 8 V card both got 'Fix the cause
    of the stop, then rerun the remaining range.'"""
    rows = leakage_rows(25)
    a = analyze_run(rows, GATE, LEAK, {"status": "aborted", "points": 25, "planned_points": 29, "reason": reason,
                                       "guards": ["smu.I"]})
    assert said in a["next"] and "rerun" not in a["next"].lower(), a["next"]
    assert "500 mV" not in a["next"], a["next"]   # the reason is the assessment's; a declined step of any kind


def test_a_leakage_that_guards_the_sweep_is_never_told_to_extend_the_range():
    a = analyze_run(leakage_rows(), GATE, LEAK, {"status": "done", "points": 31, "guards": ["smu.I"]})
    assert a["assessment"].startswith("smu.I is linear in smu.V")
    assert "extend" not in a["next"] and "guards smu.V" in a["next"], a["next"]


GUARDED_SCRIPT = """
from kelvin import lab, record
lab.set("smu.output", True)
for k in range(11):
    lab.set("smu.V", 0.3 * k)
    record(V=0.3 * k, I=lab.get("smu.I"))
lab.set("smu.V", 0)
lab.set("smu.output", False)
"""


def test_a_scripts_leakage_column_is_known_as_the_guard_it_is(tmp_path):
    """Alex's iv_sweep.py (lab.set("smu.V", v); record(V=v, I=lab.get("smu.I")), smu.I guarding smu.V): 'next: The
    response is linear; extend the range to look for where it stops being linear.' A script names its own columns, so
    its run never knew I was the gate's leakage."""
    from test_script_runs import LAB, _python, write

    from labharness import rundata, scriptrun
    from labharness.analysis import guard_columns
    from labharness.clock import SimClock
    from labharness.eventlog import EventLog, RunStore
    from labharness.gate import SafetyGate, ScriptedApprover
    from labharness.homelab import builtin_registry
    from labharness.lab import Lab
    from labharness.labconfig import load_lab_config
    from labharness.sim.twin import World, sim_backend_factory
    guarded = LAB.replace("    rates: { V: 10 }\n",
                          "    rates: { V: 10 }\n    guards:\n      V: [{ read: I, max_abs: 1 }]\n")
    registry = builtin_registry()
    clock = SimClock()
    world = World(clock, 0)
    lab = Lab(load_lab_config(guarded, registry), registry, sim_backend_factory(world), clock, world)
    folder = tmp_path / "scripts"
    folder.mkdir()
    write(folder, "iv_sweep.py", GUARDED_SCRIPT)
    gate = SafetyGate(lab, ScriptedApprover([True]), EventLog(None, lab.clock))
    prep = scriptrun.prepare(lab, "iv_sweep.py", [folder], choose_python=_python)
    request, grants, problems = scriptrun.approval(gate, prep)
    assert not problems and gate.ask(request)
    report = scriptrun.ScriptRun(gate, prep, RunStore(tmp_path / "runs"), grants, set(prep.found.unknown)).execute()
    assert report.status == "done", report.message
    assert rundata.load(Path(report.path)).meta.get("guards") == ["I"]   # kept: a re-analysis knows it too
    if report.analysis["series"][0]["kind"] == "linear":   # what it guards: the drive itself (guard_of)
        assert report.analysis["next"].startswith("I, the reading that guards smu.V, is linear"), \
            report.analysis["next"]
    assert "extend the range" not in report.analysis["next"], report.analysis["next"]
    rows = [{"V": 0.1 * k, "I": 1e-12 * k, "T": 4.2} for k in range(5)]   # its numbers are the ones read from smu.I
    measures = [{"key": "I", "unit": "", "kind": "scalar"}, {"key": "T", "unit": "", "kind": "scalar"}]
    assert guard_columns(gate, ["smu.V"], {"smu.I": [r["I"] for r in rows]}, rows, measures) == ["I"]
    assert guard_columns(gate, ["laser.power"], {"smu.I": [r["I"] for r in rows]}, rows, measures) == []


def test_an_imported_log_gets_no_advice_for_a_sweep_it_never_was():
    """Okafor's 2009 cooldown log: 'Use the fitted τ to set the wait time (about 5 τ) before each point of the next
    sweep.'; a 2021 log: 'The response is linear; extend the range ...'."""
    t = np.arange(60) * 60.0
    rng = np.random.default_rng(5)
    rows = [{"i": i, "date": x, "log.t": 5 + 290 * math.exp(-x / 1800) + rng.normal(0, 0.01), "log.r": 100 - x / 60}
            for i, x in enumerate(t)]
    axes = [{"key": "date", "unit": "s", "kind": "imported"}]
    for key, unit in (("log.t", "K"), ("log.r", "Ohm")):
        a = analyze_run(rows, axes, [{"key": key, "unit": unit, "kind": "scalar"}], {"status": "done", "points": 60})
        assert a["series"][0]["kind"] in ("relaxation", "linear"), a["assessment"]
        assert "imported" in a["next"] and "sweep" not in a["next"] and "extend" not in a["next"], a["next"]

# ------------------------------------------------------------------ A7: no signal, and Kelvin knew why


@pytest.fixture
def rt(tmp_path):
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")


def test_no_signal_says_the_output_was_off_or_the_excitation_at_zero(rt):
    """Jordan's card said 'smu.output is off ... smu.V won't reach the sample', and the run's next step was 'No signal:
    raise the excitation or averaging, or check the wiring'; Mei's chain named lockin.amplitude, at 0 V, the same."""
    out = rt.run("plan: iv\nsweep: {smu.V: {from: 0, to: 1, points: 11}}\nmeasure: [smu.I]")
    assert "next: No signal: smu.output was off, so smu.V never reached the sample" in out, out
    run_id = rt.pick_runs(last=1)[-1]
    assert "next: No signal: smu.output was off" in rt.analyze(run_id)   # and when analysed again
    rt.measurement_chain("setup", {"excitation": {"source": "lockin.amplitude", "form": "rms", "series_resistor": 1e7},
                                   "readings": {"lockin.X": {"gain": 1, "name": "R_xx"}}})
    out = rt.run("plan: dirac\nsetup: {smu.output: on}\nsweep: {smu.V: {from: -1, to: 1, points: 21}}\n"
                 "measure: [lockin.X]\nafter: {smu.V: 0}")
    assert "the excitation lockin.amplitude was 0 V" in out and "check the wiring" not in out, out


def test_a_dead_reading_leads_over_the_guarded_leakage_beside_it(rt):
    """Mei's dirac_sweep measured [lockin.X, lockin.Y, smu.I] with smu.I guarding the gate and the chain's excitation
    at 0 V: 'smu.I is linear in smu.V ... All 101 points recorded; no problems found. next: smu.I, the reading that
    guards smu.V, is linear ...': the dead R_xx was nowhere, nor why."""
    rt.measurement_chain("setup", {"excitation": {"source": "lockin.amplitude", "form": "rms", "series_resistor": 1e7},
                                   "readings": {"lockin.X": {"gain": 1, "name": "R_xx"}}})
    out = rt.run("plan: dirac_sweep\nsetup: {smu.output: on}\nsweep: {smu.V: {from: -2, to: 2, step: 0.2}}\n"
                 "settle: 0.6\nmeasure: [lockin.X, lockin.Y, smu.I]\nafter: {smu.V: 0}")
    assessment = next(ln for ln in out.splitlines() if ln.startswith("assessment: "))
    assert assessment.startswith("assessment: lockin.X shows no signal above the noise"), out
    assert "no problems found" not in assessment, assessment
    assert "lockin.X, lockin.Y show no signal above the noise; only smu.I, which guards smu.V, shows one" \
        in assessment, assessment
    assert "next: No signal: the excitation lockin.amplitude was 0 V." in out, out
    rng = np.random.default_rng(13)   # beside a thermometer that holds still (A5) too, the dead reading leads
    rows = [dict(r, **{"lockin.X": float(rng.normal(0, 1e-9))}) for r in leakage_rows()]
    a = analyze_run(rows, GATE, [{"key": k, "unit": u, "kind": "scalar"} for k, u in
                                 (("smu.I", "A"), ("tc.T_sample", "K"), ("lockin.X", "V"))],
                    {"status": "done", "points": 31, "guards": ["smu.I"]})
    assert a["assessment"].startswith("lockin.X shows no signal above the noise"), a["assessment"]
    assert "no problems found" not in a["assessment"]


def test_a_run_that_sweeps_the_excitation_is_never_told_it_was_at_zero(rt):
    """amp_sweep, lockin.amplitude from 0 V to 0.5 V: 'next: No dependence on lockin.amplitude: the excitation
    lockin.amplitude was 0 V.' It was at 0 only as the run started."""
    rt.measurement_chain("setup", {"excitation": {"source": "lockin.amplitude", "form": "rms", "series_resistor": 1e7},
                                   "readings": {"lockin.X": {"gain": 1, "name": "R_xx"}}})
    out = rt.run("plan: amp_sweep\nsweep: {lockin.amplitude: {from: 0, to: 0.5, points: 11}}\n"
                 "measure: [tc.T_sample]\nafter: {lockin.amplitude: 0}")
    assert "was 0 V" not in out and "next: No dependence on lockin.amplitude" in out, out
    from labharness.analysis import dark
    axes = [{"key": "lockin.amplitude", "unit": "V", "kind": "instrument"}]
    chain = {"excitation": {"source": "lockin.amplitude"}}
    assert dark(rt.gate, axes, {}, {"lockin": {"amplitude": 0.0}}, chain) == []
    assert dark(rt.gate, [{"key": "smu.V", "unit": "V"}], {}, {"lockin": {"amplitude": 0.0}}, chain) == \
        ["the excitation lockin.amplitude was 0 V"]
    with_ = [{"key": "smu.V", "unit": "V"}, {"key": "lockin.amplitude", "unit": "V", "with": "smu.V"}]
    assert dark(rt.gate, with_, {}, {"lockin": {"amplitude": 0.0}}, chain) == []   # moved with the sweep (with:)

# ------------------------------------------------------------------ A2: one physical model for resonances and ODMR


def toy_vna_sweep(noises, seed=0):
    """The test lab's VNA (simlab.twins.VNATwin): a 25 dB line on -40 dB, 2 MHz wide in dB, over 10 MHz in 401
    points, with each power's noise in dB (8 dB rms at -80 dBm)."""
    rng = np.random.default_rng(seed)
    f = np.linspace(3.995e9, 4.005e9, 401)
    line = -40 + 25 / (1 + (2 * (f - 4e9) / 2e6) ** 2)
    return [{"i": i, "vna.power": p, "vna.S21": (line + rng.normal(0, noise, f.size)).tolist(),
             "vna.S21.axis": [3.995e9, 4.005e9]} for i, (p, noise) in enumerate(noises)]


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_a_power_sweeps_resonance_is_never_a_parabola_nor_two_lines_made_of_noise(seed):
    """Priya's res_power_sweep: -80…-50 dBm 'quadratic', -40 'structured', -30 'peak'; res_power_sweep_avg's result
    'vna.S21 has two peaks … 429 ± 10 kHz apart' from the noise spikes of its -55 dBm row."""
    rows = toy_vna_sweep([(-80, 8.0), (-70, 6.0), (-60, 4.0), (-55, 2.0), (-50, 1.1), (-40, 0.3), (-30, 0.13),
                          (-20, 0.03)], seed=seed)
    a = analyze_run(rows, POWER, [S21], {"status": "done", "points": 8})
    kinds = [s["kind"] for s in a["series"]]
    assert "quadratic" not in kinds and not any(s.get("lines") == 2 for s in a["series"]), kinds
    assert re.match(r"vna\.S21 \(vna\.power = -\d0 dBm\) has a peak at frequency = ", a["assessment"]), \
        a["assessment"]   # the row it tells, named (UX test 2026-12-22, F140)
    lead = next(s for s in a["series"] if s.get("lead"))
    assert lead["params"]["center"][0] == pytest.approx(4e9, abs=50e3)
    # one model, where any: the test lab's line (a Lorentzian in dB) is one no line on linear power follows, so its
    # rows have none, and no Gaussian's Q (UX test 2026-12-22, F059)
    assert len({s["fit"]["model"] for s in a["series"] if s.get("fit")}) <= 1


def narrow_vna_sweep(noises, seed=0):
    """Priya's res_power_sweep window: the test lab's line (25 dB on -40 dB, 2 MHz wide in dB) over 4 MHz in 401
    points, each power's noise in dB."""
    rng = np.random.default_rng(seed)
    f = np.linspace(3.998e9, 4.002e9, 401)
    line = -40 + 25 / (1 + (2 * (f - 4e9) / 2e6) ** 2)
    return [{"i": i, "vna.power": p, "vna.S21": (line + rng.normal(0, noise, f.size)).tolist(),
             "vna.S21.axis": [3.998e9, 4.002e9]} for i, (p, noise) in enumerate(noises)]


@pytest.mark.parametrize("seed", [3, 4, 5])
def test_a_power_sweeps_noisy_rows_are_noise_limited_and_the_next_step_says_average(seed):
    """Priya's res_power_sweep: -40 dBm 'structured: maximum -11.53 dB at 4 GHz; minimum -38.07 dB at 4.002 GHz' (the
    noise's own extremes), the trend over -30…-20 dBm only, and 'next: Nothing changes with vna.power over this range:
    widen it, or try another parameter.' The -40 dBm row's 25 dB line on 1.5 dB of noise is no noise-limited row,
    though (UX test 2026-12-22, F031): a peak, whose shape no line tried follows or the noise hides, with no width.
    Nor, since 0.3.63, are the 5 dB rows: their 25 dB line stands 20σ out of the trace smoothed, found without a model
    (a fit on 10^(dB/10) follows the noise's spikes), its centre in the trend with the others' (Priya, round 4)."""
    rows = narrow_vna_sweep([(-80, 5.0), (-60, 5.0), (-40, 1.5), (-30, 0.5), (-20, 0.15)], seed=seed)
    a = analyze_run(rows, POWER, [S21], {"status": "done", "points": 5})
    by = {s["group"].split(" = ")[1]: s for s in a["series"]}
    assert by["-40 dBm"]["kind"] == "peak" and "its shape" in by["-40 dBm"]["summary"], by["-40 dBm"]["summary"]
    assert not any(s["kind"] == "structured" for s in a["series"]), [s["kind"] for s in a["series"]]
    for p in ("-80 dBm", "-60 dBm"):   # the line is there at 5 dB of noise: found, placed, with no width
        s = by[p]
        assert s["kind"] == "peak" and "hides its shape" in s["summary"], s["summary"]
        c, e, _ = s["params"]["center"]
        assert abs(c - 4e9) < max(4 * e, 20e3) and not any(r["name"].startswith(("FWHM", "Q")) for r in s["results"])
    (trend,) = a["trends"]
    assert "from vna.power = -80 dBm to -20 dBm" in trend and "noise-limited" not in trend, trend
    assert "widen" not in a["next"] and "Nothing changes" not in a["next"], a["next"]


def test_an_odmr_dip_is_a_lorentzian_told_by_its_linewidth_and_contrast_not_a_q():
    """Lindqvist's CW ODMR: 'counter.contrast has a dip … (FWHM 10.56 ± 0.52 MHz; gaussian fit, R² 0.928), Q ≈ 272'."""
    rng = np.random.default_rng(6)
    f = np.linspace(2.84e9, 2.90e9, 61)
    omega, width = 2.8e6, 1e6
    flips = sum(omega ** 2 / (omega ** 2 + (f - c) ** 2 + width ** 2) for c in (2.868e9, 2.872e9))
    contrast = 1 - 0.1 * np.minimum(1, flips) + rng.normal(0, 0.006, f.size)
    a = analyze_run([{"i": i, "mw.frequency": x, "counter.contrast": y} for i, (x, y) in enumerate(zip(f, contrast))],
                    [{"key": "mw.frequency", "unit": "Hz", "kind": "instrument"}],
                    [{"key": "counter.contrast", "unit": "", "kind": "scalar"}],
                    {"status": "done", "points": 61, "protocol": "cw"})
    (s,) = a["series"]
    # (0.3.64: two lines 4 MHz apart and wider than that are one flat-bottomed dip: no line's centre or width)
    flat = s["fit"] is None and "flat-bottomed" in s["summary"]
    assert s["kind"] == "dip" and (flat or s["fit"]["model"] in ("lorentzian", "double_lorentzian")), s["summary"]
    assert "Q" not in s["summary"] and not any(r["name"].startswith("Q") for r in s["results"]), s["summary"]
    if not flat and s["fit"]["model"] == "lorentzian":
        share = next(r for r in s["results"] if r["name"] == "contrast")
        assert share["unit"] == "%" and share["num"] == pytest.approx(10, abs=2.5)
        assert "contrast" in s["summary"]

# ------------------------------------------------------------------ A4: a Rabi too short to fit is no parabola


def test_a_rabi_with_too_few_turns_asks_for_a_longer_tau_never_a_parabola():
    """rabi_on_upper_line (2.83 MHz, swept to 400 ns): 'counter.contrast rises quadratically on both sides of a minimum
    of 0.9094 at pg.tau = 204.0 ± 4.6 ns ... next: The response is quadratic in pg.tau; next, see how its curvature
    changes with a second parameter.'"""
    rng = np.random.default_rng(7)
    taus = np.linspace(0, 400e-9, 101)
    contrast = 1 - 0.1 * 0.5 * (1 - np.cos(2 * math.pi * 2.83e6 * taus) * np.exp(-taus / 1.5e-6))
    rows = [{"i": i, "pg.tau": t, "counter.contrast": c + rng.normal(0, 0.012)} for i, (t, c) in
            enumerate(zip(taus, contrast))]
    a = analyze_run(rows, TAU, [{"key": "counter.contrast", "unit": "", "kind": "scalar"}],
                    {"status": "done", "points": 101, "protocol": "rabi"})
    (s,) = a["series"]
    assert s["kind"] == "structured" and "quadratic" not in a["assessment"], a["assessment"]
    assert "less than ~1.5 periods" in a["assessment"] and "curvature" not in a["next"], a["next"]
    assert a["next"].startswith("Extend pg.tau to at least 3× the apparent π time (to ~5"), a["next"]


@pytest.mark.parametrize("top, seed", [(120e-9, 5), (130e-9, 8), (170e-9, 6)])
def test_a_rabi_short_of_its_first_turn_asks_for_tau_past_the_sweeps_end(top, seed):
    """Swept to 120 ns, a 2.83 MHz Rabi (π time 177 ns) 'turns at pg.tau = -56 ± 14 ns ... (to ~167.4 ns)'; to 170 ns,
    at '3.1 ± 3.0 ns ... (to ~9.207 ns)': a parabola's vertex outside the sweep or at its start, where the cosine starts
    at its top, and a target at or below the sweep's own end."""
    rng = np.random.default_rng(seed)
    taus = np.linspace(0, top, 41)
    contrast = 1 - 0.1 * 0.5 * (1 - np.cos(2 * math.pi * 2.83e6 * taus) * np.exp(-taus / 1.5e-6))
    rows = [{"i": i, "pg.tau": t, "counter.contrast": float(c + rng.normal(0, 0.002 if seed != 8 else 0.003))}
            for i, (t, c) in enumerate(zip(taus, contrast))]
    a = analyze_run(rows, TAU, [{"key": "counter.contrast", "unit": "", "kind": "scalar"}],
                    {"status": "done", "points": 41, "protocol": "rabi"})
    (s,) = a["series"]
    assert "turns at" not in s["summary"] and "doesn't turn inside the sweep" in s["summary"], s["summary"]
    assert a["next"].startswith("Extend pg.tau to at least 3× the sweep's end (to ~%.0f ns)" % (3e9 * top)), a["next"]

# ------------------------------------------------------------------ A8: a forced model the data don't support


def test_a_forced_exponential_that_describes_nothing_is_never_resolved():
    """analyze_run(model='exponential') on a pump-probe scan in ps: 'falls exponentially with delay toward -19.11 ±
    0.94 µV, by 1/e over 9.433e+06 Gs (R² 0.000) ... next: The exponential scale is resolved'. (Gs is the ps axis's
    unit right: the 1/e scale was 9e27 ps.)"""
    rng = np.random.default_rng(8)
    t = np.linspace(-5, 95, 76)
    rise = np.where(t < 1, np.exp(-((t - 1) / 0.6) ** 2), 1.0)
    y = 47e-6 * rise * np.exp(-np.clip(t - 1, 0, None) / 12) - 2e-6 + rng.normal(0, 1.5e-6, t.size)
    axes = [{"key": "delay", "unit": "ps", "kind": "imported"}]
    measure = [{"key": "scan.x", "unit": "V", "kind": "scalar"}]
    rows = [{"i": i, "delay": a, "scan.x": b} for i, (a, b) in enumerate(zip(t, y))]
    line = [{"i": i, "delay": a, "scan.x": 1e-6 * a + rng.normal(0, 1e-8)} for i, a in enumerate(t)]
    for data in (rows, line):
        a = analyze_run(data, axes, measure, {"status": "done", "points": 76}, force="exponential")
        (s,) = a["series"]
        if s["kind"] == "relaxation":   # a decay it does describe: its 1/e scale inside the sweep's reach
            assert s["params"]["τ"][0] < 300, s["summary"]
            continue
        assert s["kind"] == "no fit" and "the exponential fit doesn't describe these data" in s["summary"], s["summary"]
        assert "resolved" not in a["next"] and "Gs" not in a["assessment"], a["next"]
    a = analyze_run(line, axes, measure, {"status": "done", "points": 76}, force="exponential")
    (s,) = a["series"]   # Kenji's read "its 1/e scale (9.433e+06 Gs) lies far beyond the sweep (105.4 ps)"
    assert re.search(r"its 1/e scale is (over 10\^\d+|\d+) times the 100 ps sweep: no decay", s["summary"]), \
        s["summary"]
    assert a["next"].startswith("These data were imported"), a["next"]
    a = analyze_run(rows, axes, measure, {"status": "done", "points": 76}, force="exponential")
    (s,) = a["series"]   # a rise, then a decay: a decay from the first point misses it, whatever R² noise allows
    assert s["kind"] == "no fit" and "rises to" in s["summary"] and "before it decays" in s["summary"], s["summary"]


def test_a_chosen_model_on_noisy_points_it_describes_gives_its_numbers():
    """analyze_run(model='exponential') on a noisy T1 (τ 20 µs, 200 points) was 'no fit: it tells only 30% of the
    curve (R² 0.295)' while the automatic analysis gave τ = 20.5 ± 5.4 µs; a forced Lorentzian on 801 noisy points
    (962 ± 60 mV, FWHM 1.06 ± 0.11 MHz) 'no fit (R² 0.316)'. Noise keeps R² low under the right model."""
    rng = np.random.default_rng(21)
    t = np.linspace(0, 100e-6, 200)
    y = 1 - 0.05 * (1 - np.exp(-t / 20e-6)) + rng.normal(0, 0.025, t.size)
    rows = [{"i": i, "pg.tau": a, "counter.contrast": float(b)} for i, (a, b) in enumerate(zip(t, y))]
    a = analyze_run(rows, TAU, [{"key": "counter.contrast", "unit": "", "kind": "scalar"}],
                    {"status": "done", "points": 200, "protocol": "t1"}, force="exponential")
    (s,) = a["series"]
    assert s["kind"] == "relaxation" and s["params"]["τ"][0] == pytest.approx(20e-6, abs=2 * s["params"]["τ"][1])
    f = np.linspace(-5e6, 5e6, 801)
    v = 1 / (1 + (2 * f / 1e6) ** 2) + rng.normal(0, 0.35, f.size)
    a = analyze_run([{"i": i, "f": x, "v": float(z)} for i, (x, z) in enumerate(zip(f, v))],
                    [{"key": "f", "unit": "Hz", "kind": "instrument"}], [{"key": "v", "unit": "V", "kind": "scalar"}],
                    {"status": "done", "points": 801}, force="lorentzian")
    (s,) = a["series"]
    assert s["kind"] == "peak" and s["params"]["FWHM"][0] == pytest.approx(1e6, rel=0.3), s["summary"]
    noise = rng.normal(0, 0.35, f.size)   # on noise alone it still gives nothing
    a = analyze_run([{"i": i, "f": x, "v": float(z)} for i, (x, z) in enumerate(zip(f, noise))],
                    [{"key": "f", "unit": "Hz", "kind": "instrument"}], [{"key": "v", "unit": "V", "kind": "scalar"}],
                    {"status": "done", "points": 801}, force="lorentzian")
    assert a["series"][0]["kind"] == "no fit", a["series"][0]["summary"]


def test_a_line_sampled_finely_inside_a_coarse_sweep_is_measured_not_a_single_point():
    """Points 100 kHz apart over ±5 MHz, 25 kHz apart over ±0.5 MHz (a segmented VNA sweep), a line 90 kHz wide:
    fit_run 'FAILED: fwhm is narrower than the step between points: the fit follows a single point' at R² 0.9986, and
    analyze_run 'no fit ... under the 100 kHz step': the median step is the coarse one."""
    rng = np.random.default_rng(3)
    x = np.concatenate([np.linspace(-5e6, -0.6e6, 45), np.linspace(-0.5e6, 0.5e6, 41), np.linspace(0.6e6, 5e6, 45)])
    y = 1 + 4 / (1 + (2 * x / 90e3) ** 2) + rng.normal(0, 0.02, x.size)
    r = fitting.fit(fitting.MODELS["lorentzian"](), x, y, x_unit="Hz", y_unit="V")
    assert r["failed"] is None and not fitting.fit_text(r)[0].startswith("FAILED"), r["failed"]
    rows = [{"i": i, "f": a, "v": float(b)} for i, (a, b) in enumerate(zip(x, y))]
    for force in (None, "lorentzian"):
        a = analyze_run(rows, [{"key": "f", "unit": "Hz", "kind": "instrument"}],
                        [{"key": "v", "unit": "V", "kind": "scalar"}], {"status": "done", "points": len(rows)},
                        force=force)
        (s,) = a["series"]
        assert s["kind"] == "peak" and s["params"]["FWHM"][0] == pytest.approx(90e3, rel=0.05), (force, s["summary"])
    spike = rng.normal(0, 1, x.size)   # a noise spike in the fine part still follows one point of it
    spike[72:75] += [4.5, 30, 3.6]
    r = fitting.fit(fitting.MODELS["lorentzian"](), x, spike, x_unit="Hz")
    assert r["failed"] and "narrower than the step" in r["failed"], r["failed"]
    a = analyze_run([{"i": i, "f": a, "v": float(b)} for i, (a, b) in enumerate(zip(x, spike))],
                    [{"key": "f", "unit": "Hz", "kind": "instrument"}], [{"key": "v", "unit": "V", "kind": "scalar"}],
                    {"status": "done", "points": len(x)}, force="lorentzian")
    assert "under the 25 kHz step there" in a["series"][0]["summary"], a["series"][0]["summary"]

# ------------------------------------------------------------------ A12a: a tool's reply says it left rows out


def test_a_replys_rows_say_how_many_more_there_are_and_keep_the_leading_one():
    """run_plan res_power_sweep (7 powers), analyze_run on 16: six 'vna.S21 (vna.power = …)' lines, -20 dBm among the
    missing, and no word of the rest (runtime._analysis_lines took series[:6])."""
    from labharness.agent.runtime import LabRuntime
    noises = [(p, min(8.0, 0.03 * 10 ** ((-20 - p) / 20))) for p in range(-80, -15, 5)]   # 13 powers, 12 looked at
    a = analyze_run(toy_vna_sweep(noises, seed=1), POWER, [S21], {"status": "done", "points": len(noises)})
    rows = [ln for ln in LabRuntime._analysis_lines(a) if ln.startswith("vna.S21 (")]
    assert len(rows) == 6
    lead = next(s for s in a["series"] if s.get("lead"))
    assert any(ln.startswith("vna.S21 (%s)" % lead["group"]) for ln in rows), (lead["group"], rows)
    more = len([s for s in a["series"] if s["results"]]) - 6
    assert LabRuntime._analysis_lines(a)[-1] == "… and %d more rows (query_runs lists each row's results)" % more


def test_a_reanalysis_lists_its_other_rows_never_query_runs_own():
    """analyze_run(model='gaussian') on res_power_sweep_avg: six rows and '… and 6 more rows (query_runs lists each
    row's results)'; query_runs holds the run's own automatic analysis, other numbers."""
    from labharness.agent.runtime import LabRuntime
    noises = [(p, min(8.0, 0.03 * 10 ** ((-20 - p) / 20))) for p in range(-80, -15, 5)]
    a = analyze_run(toy_vna_sweep(noises, seed=1), POWER, [S21], {"status": "done", "points": len(noises)},
                    force="gaussian")
    lines = LabRuntime._analysis_lines(a, kept=False)
    told = [s for s in a["series"] if s["results"]]
    head = next(i for i, ln in enumerate(lines) if ln.startswith("… and "))
    assert lines[head] == "… and %d more rows of this analysis (query_runs lists the run's own, not these):" % (
        len(told) - 6), lines[head]
    rest = lines[head + 1:]
    assert len(rest) == len(told) - 6 and all(ln.startswith("  vna.S21 (vna.power = ") for ln in rest), rest
    assert not any("query_runs lists each row" in ln for ln in lines)

# ------------------------------------------------------------------ A16a: an unweighted fit's chi² judges nothing


def test_an_unweighted_fit_gives_its_residuals_in_the_datas_unit_not_a_unit_dependent_chi2():
    """fit_run 'R0/(1+x/T0)' on a kΩ column: 'chi² 1.25e-05 for 43 degrees of freedom (reduced 2.91e-07), unweighted
    (errors from the scatter)'; the same data in Ω: 'chi² 12.5 (reduced 0.291)'."""
    rng = np.random.default_rng(9)
    t = np.linspace(30, 250, 45)
    kohm = 3.0 / (1 + t / 50) + rng.normal(0, 5e-4, t.size)
    model = fitting.expression_model("R0/(1+x/T0)")
    lines = {}
    for unit, scale in (("kΩ", 1.0), ("Ω", 1e3)):
        r = fitting.fit(model, t, kohm * scale, start={"R0": 3 * scale, "T0": 40}, x_unit="K", y_unit=unit)
        lines[unit] = fitting.fit_text(r)[0]
        assert "(reduced " not in lines[unit] and "chi² %.4g" % r["chi2"] not in lines[unit], lines[unit]
        assert "rms, unweighted" in lines[unit], lines[unit]
    assert "residuals 5" in lines["Ω"] and " mΩ rms" in lines["Ω"], lines["Ω"]   # 0.5 Ω, as the data's own unit
    weighted = fitting.fit(model, t, kohm, sigma=5e-4, start={"R0": 3, "T0": 40}, y_unit="kΩ")
    head = fitting.fit_text(weighted)[0]
    assert "(reduced " in head and "weighted by the sigma given" in head

# ------------------------------------------------------------------ NV1, NV2: what a sequence's checks say

XY4 = """
sequence: xy4_test
let: { spacing: tau / 4 }
steps:
  - mw: t_pi / 2
  - repeat: 4
    steps: [{wait: spacing / 2}, {mw: t_pi}, {wait: spacing / 2}]
  - mw: t_pi / 2
  - laser: t_laser
    gate: [{for: t_gate}, {start: %s, for: t_gate}]
  - wait: t_wait
"""


def test_a_counter_window_past_the_end_of_its_laser_pulse_fails_the_checks():
    """show_sequence with the reference window at 't_laser - 100 ns': 'laser: 2.725 µs → 5.725 µs ... reference
    5.625 µs → 5.925 µs / checks: ok'."""
    from labharness import pulses
    times = {"t_pi": 145e-9, "tau": 2e-6}
    bad = pulses.parse(XY4 % "t_laser - 100 ns").build(times)
    problems = pulses.check(bad)
    assert any("reference window" in p and "laser pulse" in p and "5.925 µs" in p for p in problems), problems
    assert pulses.check(pulses.parse(XY4 % "t_laser - t_gate").build(times)) == []
    for protocol in pulses.PROTOCOLS:   # every protocol's windows lie in its light, wherever a late AOM is started
        for delays in (None, {"laser": 500e-9, "gate": 20e-9}, {"laser": 4.5e-7}):   # (a lag that wraps it round)
            for tau in (2e-7, 1e-6):
                seq = pulses.build(protocol, {"tau": tau, "t_pi": 1e-7}, delays)
                assert pulses.check(seq) == [], (protocol, delays)
    good = pulses.parse(XY4 % "t_laser - t_gate").build(times)
    assert "note:" not in pulses.describe(good)
    lit = pulses.parse(XY4.replace("  - mw: t_pi / 2\n  - laser: t_laser", "  - mw: t_pi / 2\n    laser: t_laser")
                       % "t_laser - t_gate").build(times)   # the last π/2 pulse under the readout's light
    assert any(n.startswith("the mw pulse 2.6525 µs → 2.725 µs overlaps the readout's laser pulse")
               for n in pulses.notes(lit)), pulses.notes(lit)
    assert "note: the mw pulse" in pulses.describe(lit)


def test_a_duty_cycle_just_over_the_limit_is_told_apart_from_it():
    """A long Rabi with t_wait 0: 'the microwave is on 50% of the time, above the lab's 50% limit (heating)'."""
    from labharness import pulses
    seq = pulses.build("rabi", {"tau": 3.03e-6, "t_wait": 0, "t_laser": 3e-6})
    (said,) = [p for p in pulses.check(seq) if "microwave is on" in p]
    assert "on 50.1% of the time, above the lab's 50% limit" in said, said

# ------------------------------------------------------------------ A21: a settle shorter than the lock-in's tc


@pytest.mark.parametrize("settle, said, axis, waits", [
    ("settle: 0.1", "settle 0.1 s is under", "", ""), ("settle: 1.6", None, "", ""),
    ("", "settle 0 s is under", "", ""),   # none at all, the worst: a plan without a settle line was never told
    ("settle: 2", "settle 0.1 s is under", "settle: [0.1, 0.1, 0.1]", ""),   # its axis's own, one per value
    ("settle: 0.2", "the shortest settle, 0.1 s, is under", "settle: {11: 0.1}", ""),
    ("settle: 0.2", None, "settle: {11: 0.1}", "stabilize: {read: lockin.X, within: 1, for: 2}")])
def test_a_settle_shorter_than_five_lock_in_time_constants_is_told(settle, said, axis, waits):
    """Kenji's plan with lockin.tc 0.3 s and settle 0.1 s ran without a word: a pump-probe decay smeared along its
    delay axis. Then a plan with no settle, which waits 0 s, and one with a settle per value, were not told: a short
    settle was, and taking it out silenced it."""
    from labharness import RunEngine, SafetyGate, ScriptedApprover
    from labharness.clock import SimClock
    from labharness.plans import load_plan
    from simlab import build_virtual_lab
    engine = RunEngine(SafetyGate(build_virtual_lab(clock=SimClock(), seed=3), ScriptedApprover([True] * 5)))
    plan = ("plan: scan\nsetup: {lockin.tc: 0.3}\nsweep: {stage.position: {values: [10, 10.5, 11]%s%s}}\n%s\n"
            "measure: [lockin.X]" % (", " + axis if axis else "", ", " + waits if waits else "", settle))
    why, told = engine.checked(load_plan(plan))
    lags = [t for t in told if "lockin.tc" in t]
    assert why is None and bool(lags) == bool(said), told
    if said:
        assert lags[0].startswith(said + " 5 × lockin.tc (5 × 300 ms = 1.5 s): each reading still lags the step "
                                  "before it"), lags
    if said and not axis:
        r = engine.run(plan)
        assert r.status == "done" and any("lockin.tc" in i for i in r.analysis["issues"]), r.analysis["issues"]

# ------------------------------------------------------------------ A14, A15: fit_run's models and words


def test_fit_run_knows_quadratic_and_says_no_model_for_a_name_it_doesnt_know():
    """fit_run model 'quadratic' (the automatic analysis's word): 'not fitted: the model must use x (the x values),
    e.g. a*exp(-x/tau) + c'."""
    from labharness import datatools
    from labharness.datatools import ToolError
    b = np.linspace(-2, 2, 41)
    y = (14.5e-6 * (1 + 0.2 * (b - 0.1) ** 2) + np.random.default_rng(10).normal(0, 2e-9, b.size)).tolist()
    for name in ("quadratic", "parabola"):
        _, text = datatools.fit_run(None, "", name, x_values=b.tolist(), y_values=y, x_unit="T", y_unit="V")
        assert "quadratic fit (a + b·x + c·x²)" in text and "FAILED" not in text, text
        vertex = next(ln for ln in text.splitlines() if ln.strip().startswith("vertex ="))
        assert "vertex = 99.9" in vertex and vertex.endswith(" mT"), vertex   # 0.1 T
        assert any(ln.strip().startswith("curvature =") and "V/T²" in ln for ln in text.splitlines()), text
    with pytest.raises(ToolError) as e:
        datatools.fit_run(None, "", "quadratc", x_values=b.tolist(), y_values=y)
    assert str(e.value).startswith("no model 'quadratc'; models: linear, quadratic, lorentzian"), str(e.value)


def test_not_significant_says_the_threshold_it_is_above():
    """'not significant: a flat line fits these points about as well (p = 0.0013)': read as significant, since the
    threshold (1 in 1000) went unsaid."""
    t = np.linspace(0, 4e-7, 41)
    r = fitting.fit(fitting.MODELS["damped_cosine"](), t, 1 + np.random.default_rng(3).normal(0, 0.01, t.size),
                    x_unit="s")
    said = next(w for w in r["warnings"] if w.startswith("not significant"))
    assert "above Kelvin's 1-in-1000 threshold" in said, said

# ------------------------------------------------------------------ A9, A22a: what a trend and a slope say


def test_a_dependence_that_peaks_inside_the_outer_loop_is_said_to_peak_not_rise_between_its_ends():
    """'From smu.V = -4 V to 4 V, the lockin.X quadratic curvature rises by ... (+347%)', but the per-gate fits peaked
    at +2 V (1.87e-5 V/T²) and dropped at +4 V (2.4e-6)."""
    rng = np.random.default_rng(11)
    bend = {-4.0: 0.4, -2.0: 0.8, 0.0: 1.6, 2.0: 4.0, 4.0: 1.8}   # MR's curvature in 1/T², per gate voltage
    rows = [{"i": i, "smu.V": v, "magnet.B": b, "lockin.X": 5e-6 * (1 + k * b * b) + rng.normal(0, 3e-9)}
            for i, (v, k, b) in enumerate((v, k, b) for v, k in bend.items() for b in np.linspace(-2, 2, 21))]
    a = analyze_run(rows, [{"key": "smu.V", "unit": "V", "kind": "instrument"},
                           {"key": "magnet.B", "unit": "T", "kind": "instrument"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"}], {"status": "done", "points": len(rows)})
    assert all(s["kind"] == "quadratic" for s in a["series"]), [s["kind"] for s in a["series"]]
    (trend,) = a["trends"]
    assert "curvature peaks at smu.V = 2 V" in trend and "curvature rises by" not in trend, trend


def test_a_slope_between_two_unitless_columns_has_no_unit():
    """A script's run (record(V=v, I=i_meas)): 'I [linear]: slope (9.82 ± 0.67)e-13 1/1'."""
    rng = np.random.default_rng(12)
    rows = [{"i": i, "V": v, "I": 1e-12 * v + rng.normal(0, 3e-14)} for i, v in enumerate(np.linspace(0, 2, 21))]
    a = analyze_run(rows, [{"key": "V", "unit": "", "kind": "instrument"}],
                    [{"key": "I", "unit": "", "kind": "scalar"}], {"status": "done", "points": 21})
    (s,) = a["series"]
    assert s["kind"] == "linear" and "1/1" not in s["summary"], s["summary"]
    slope = next(r for r in s["results"] if r["name"] == "slope")
    assert slope["unit"] == "" and not slope["value"].endswith(" "), slope
    flat = analyze_curve(list(range(30)), [1.0 + 0.001 * ((-1) ** k) for k in range(30)], "V", "I")
    assert all("1/1" not in r["value"] for r in flat["results"]), flat["results"]
