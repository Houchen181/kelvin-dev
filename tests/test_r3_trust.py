"""Round 3 (0.3.61), what the analysis and the reports said confidently that the data didn't support, fixed as
classes: each fact is decided in one place and every sentence, plot and headline that tells it asks there.

- what a guard reading is (analysis.guard_of): a thermometer is a temperature, never "a leakage ... breakdown";
- what a trip was (analysis.trip_of): one the run's own sweep drove into is said so, never "check the device";
- whether a run was cut short (analysis.cut_short): said first, preliminary, and never fitted as a decay;
- whether the excitation reached the sample (analysis.dark): a lock-in's own output at 0 V is named;
- a number's digits (reports.numbers.shown): set by its uncertainty, the ± always shown (the owner's decision);
- what may head a report (reports.chart.run_headlines): one rule for every report, the device and master reports
  and the digest; a kept fit, its warnings beside its numbers (collect.kept_table), outranks automatic results;
- any fit_run model can be accepted as a run's result (runtime._fit_run_result), and is headlined;
- a run a guard stopped is drawn with the guard's limit and the trip (collect._trip_marks).

The class tests run each rule over its cases; the journeys are round 3's researchers' own runs on the virtual lab."""
import math
import random
import re

import pytest

from labharness.reports.chart import Series, Table, not_a_headline, run_headlines, weighed
from labharness.reports.numbers import shown
from test_script_runs import folder, lab  # noqa: F401 (fixtures: a lab script on the simulated lab)

Q = ["Quantity", "Value"]


def needs_numpy():
    return pytest.importorskip("numpy")


@pytest.fixture
def rt(tmp_path):
    pytest.importorskip("numpy")
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    r = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")
    r.auto_report = "off"
    return r


def ran(rt, plan, stop_after=None):
    """A plan run on the virtual lab: (its reply, its run id, its record), the run named by its reply. stop_after: a
    person's Stop once that many points are recorded."""
    pytest.importorskip("h5py")
    from labharness import rundata
    if stop_after is not None:
        told = rt.engine.progress

        def watch(e):
            if told is not None:
                told(e)
            if e.get("event") == "point" and (e.get("done") or 0) >= stop_after:
                rt.gate.request_abort()
        rt.engine.progress = watch
    try:
        out = rt.run(plan)
    finally:
        if stop_after is not None:
            rt.engine.progress = told
    run_id = re.match(r"run (\S+) ", out).group(1)
    return out, run_id, rundata.load(rt._run_dir(run_id))


def said(out, what):
    return re.search(r"^%s: (.*)$" % what, out, re.M).group(1)


def pdf_text(path):
    from test_reports import pdf_strings
    return " ".join(pdf_strings(path))

# ------------------------------------------------------------------ digits (the owner's decision), F044 F126


def test_digits_are_set_by_the_uncertainty_and_the_pm_always_shows():
    """Every value with an uncertainty, over many magnitudes and units: the ± is shown, the uncertainty has one
    significant figure (two when it starts with 1) and the value ends at the same decimal place (Priya: '4.000 GHz'
    at every power hid a -109 kHz shift; Adeyemi: the centre '1.500 V' had no error bar)."""
    rng = random.Random(7)
    pattern = re.compile(r"^\(?(-?\d+(?:\.(\d+))?) ± (\d+(?:\.(\d+))?)\)?(e-?\d+)?(?: (\S+))?$")
    for _ in range(400):
        value = rng.choice([-1, 1]) * 10 ** rng.uniform(-13, 10)
        err = abs(value) * 10 ** rng.uniform(-8, 0.5)
        unit = rng.choice(["V", "Hz", "A", "Ω", "K", "", "A/V"])
        text = shown(value, err, unit)
        m = pattern.match(text)
        assert m, (value, err, unit, text)
        decimals_v, decimals_e = len(m.group(2) or ""), len(m.group(4) or "")
        assert decimals_v == decimals_e, text
        figures = m.group(3).replace(".", "").lstrip("0")
        if "." not in m.group(3):   # a whole uncertainty's trailing zeros only say where it ends (200 ± 300 V)
            figures = figures.rstrip("0") or "0"
        assert len(figures) == 1 or (len(figures) == 2 and figures[0] == "1"), text


def test_a_resonance_keeps_its_khz_and_a_centre_its_pm():
    """Priya's 4 GHz resonances and Adeyemi's 1.500 V centre, as a report's table shows them."""
    from labharness.reports.collect import results_tables
    assert shown(3.9999869e9, 6.5e3, "Hz") == "3.999987 ± 0.000007 GHz"
    assert shown(1.499966, 0.000029, "V") == "1.49997 ± 0.00003 V"
    analysis = {"series": [{"x": "smu.V", "y": "lockin.X", "kind": "peak", "fit": {"r2": 1.0}, "results": [
        {"name": "center", "value": "1.499966 ± 0.000029 V", "num": 1.499966, "err": 2.9e-5, "unit": "V"},
        {"name": "FWHM", "value": "1.60016 ± 0.00015 V", "num": 1.60016, "err": 1.5e-4, "unit": "V"}]}]}
    rows = dict(results_tables(analysis)[0].rows)
    assert rows == {"center": "1.49997 ± 0.00003 V", "FWHM": "1.60016 ± 0.00015 V"}


def test_adeyemis_dirac_centre_is_shown_with_its_pm_in_the_report(rt):
    """Prof. Adeyemi (F126): the PDF and ELN showed lockin.X 'center 1.500 V', 'FWHM 1.600 V' with no ±, beside
    lockin.Y's 'FWHM 1.591 ± 0.005 V'; the run itself had 1.499966 ± 0.000029 V."""
    out, run_id, _ = ran(rt, "plan: gate_sweep\nsetup: {lockin.amplitude: 0.1, smu.output: on}\n"
                             "sweep: {smu.V: {from: -2, to: 5, step: 0.05}}\nsettle: 0.6\nmeasure: [lockin.X]\n"
                             "after: {smu.V: 0, smu.output: off, lockin.amplitude: 0}\n")
    rt.write_scan_report(run_id)
    text = pdf_text(rt._run_dir(run_id) / "report.pdf")
    assert re.search(r"center 1\.\d{4,6} ± 0\.0000\d{1,2} V", text), text
    assert re.search(r"FWHM 1\.\d{3,6} ± 0\.000\d{1,2} V", text), text

# ------------------------------------------------------------------ what a guard reading is: F023 F053 F084 F131


@pytest.mark.parametrize("unit, drive_unit, noun, leak", [
    ("A", "V", "leakage", True), ("nA", "V", "leakage", True), ("A", "", "leakage", True),   # a drive not on record
    ("A", "A", "current", False), ("K", "mW", "temperature", False), ("mW", "mW", "power", False),
    ("V", "V", "voltage", False), ("", "V", "reading", False), ("counts/s", "mW", "reading", False)])
def test_a_guard_reading_is_told_as_the_quantity_it_is(unit, drive_unit, noun, leak):
    from labharness.analysis import guard_of
    g = guard_of("x.r", {"x.r": {"drives": ["x.d"], "drive_unit": drive_unit, "unit": unit, "limit": 20.0}})
    assert (g["noun"], g["leak"], g["drive"]) == (noun, leak, "x.d")
    assert g["within"].startswith("|x.r| ≤ ")


GUARD_CASES = [   # (reading, unit, drive, drive unit, limit)
    ("smu.I", "A", "smu.V", "V", 1e-9),
    ("tc.T_sample", "K", "laser.power", "mW", 20.0),
    ("pm.P", "W", "laser.power", "mW", 0.05)]


def _guard_rows(np, reading, shape):
    """A guard reading against a swept magnet.B: a structured bump with its largest change at the sweep's edge, a
    straight line, or (against time) a relaxation."""
    x = np.linspace(0.7, 1.5, 33) if shape != "relaxation" else np.arange(0, 600, 5.0)
    rng = np.random.default_rng(3)
    if shape == "edge":
        y = 2 + 0.4 * np.cos(6 * (x - 1.1)) + 0.6 * (x < 0.75) + rng.normal(0, 0.005, x.size)
    elif shape == "linear":
        y = 1 + 0.5 * x + rng.normal(0, 0.002, x.size)
    else:
        y = 8.4 - 0.35 * np.exp(-x / 15.0) + rng.normal(0, 0.0005, x.size)
    key = "time" if shape == "relaxation" else "magnet.B"
    return key, [{key: float(a), reading: float(b)} for a, b in zip(x, y)]


@pytest.mark.parametrize("reading, unit, drive, drive_unit, limit", GUARD_CASES)
@pytest.mark.parametrize("shape", ["edge", "linear", "relaxation"])
def test_every_guard_sentence_is_worded_by_the_guards_quantity(reading, unit, drive, drive_unit, limit, shape):
    """The class: whatever the guard reading shows, every sentence about it (its flags, the no-signal issue, the next
    step) speaks of leakage and breakdown only for a current guarding a voltage, names the drive it guards (never the
    swept axis it doesn't), and never tells a thermometer or a power meter to 'check the device'. Tomás's laser
    warm-up: 'tc.T_sample, which guards time, changes beyond a leakage, and a jump in leakage can be breakdown'; Sam's
    pl_vs_field: 'tc.T_sample, which guards magnet.B, ...'."""
    np = needs_numpy()
    from labharness.analysis import analyze_run
    key, rows = _guard_rows(np, reading, shape)
    meta = {"status": "done", "points": len(rows), "guards": [reading],
            "guarding": {reading: {"drives": [drive], "drive_unit": drive_unit, "unit": unit, "limit": limit}}}
    a = analyze_run(rows, [{"key": key, "unit": "s" if key == "time" else "T", "kind": "instrument"}],
                    [{"key": reading, "unit": unit, "kind": "scalar"}], meta)
    text = " ".join([a["assessment"], a["next"]] + a["issues"])
    leak = unit == "A"
    if not leak:
        assert "leakage" not in text and "breakdown" not in text and "check the device" not in text, text
        assert "guards magnet.B" not in text and "guards time" not in text, text
        assert "guards %s" % drive in a["next"], a["next"]
    assert "widen" not in a["next"].lower() and "extend" not in a["next"].lower(), a["next"]


def test_tomas_laser_warm_up_tells_the_thermometer_as_a_temperature(rt):
    """Tomás (F023, F053): interlock_check_laser_warm, the laser on and the sample's temperature watched for 10 min:
    'next: Check the device before going further: tc.T_sample, which guards time, changes beyond a leakage, and a jump
    in leakage can be breakdown', in the chat and in the PDF's What's next."""
    out, run_id, rec = ran(rt, "plan: interlock_check_laser_warm\nsetup: {laser.emission: on, laser.shutter: open, "
                               "laser.power: 20}\ntime: {every: 5, for: 120}\nmeasure: [tc.T_sample, magnet.B_actual, "
                               "laser.P_detected]\nafter: {laser.power: 0, laser.shutter: closed, laser.emission: off}\n")
    assert rec.meta["guarding"]["tc.T_sample"] == {"drives": ["laser.power"], "drive_unit": "mW", "unit": "K",
                                                   "limit": 20.0}
    for text in (out, rt.analyze(run_id)):   # as the run said it, and analysed again
        nxt = said(text, "next")
        assert "leakage" not in text and "breakdown" not in text and "which guards time" not in text, text
        if nxt.startswith("tc.T_sample"):
            assert nxt.startswith("tc.T_sample is the temperature that guards laser.power (|tc.T_sample| ≤ 20 K)"), nxt


def test_sams_thermometer_under_the_lasers_guard_never_guards_the_field(rt):
    """Sam (F084, F131): pl_vs_field, the laser at 30 mW and magnet.B swept, measuring tc.T_sample: 'Check the device
    before going further: tc.T_sample, which guards magnet.B, changes beyond a leakage, and a jump in leakage can be
    breakdown'."""
    out, run_id, _ = ran(rt, "plan: pl_vs_field\nsetup: {laser.emission: on, laser.shutter: open, laser.power: 30}\n"
                             "sweep: {magnet.B: {from: 0.7, to: 1.5, step: 0.1}}\nmeasure: [tc.T_sample]\n"
                             "after: {laser.power: 0, laser.shutter: closed, laser.emission: off, magnet.B: 0}\n")
    assert said(out, "next").startswith("tc.T_sample is the temperature that guards laser.power"), out
    text = out + "\n" + rt.analyze(run_id)
    assert "leakage" not in text and "breakdown" not in text and "guards magnet.B" not in text, text
    assert "check the device" not in text.lower(), text

# ------------------------------------------------------------------ after a trip: F059 F097 (and Sam's F050 words)


TRIPS = [   # (reason, swept, readbacks, starts, never)
    ("smu.V tripped at 12.05 V: |smu.I| = 10.01 nA > 1 nA; back to 0 V; output off", {"smu.V"}, {},
     "smu.V tripped at 12.05 V (|smu.I| = 10.01 nA > 1 nA): check the device before going further; a jump in "
     "leakage can be breakdown.", ()),
    ("laser.power tripped at 5 mW: |tc.T_sample| = 20.02 K > 20 K; back to 0 mW; emission off", {"tc.setpoint"},
     {"tc.setpoint": "tc.T_sample"}, "The sweep of tc.setpoint took tc.T_sample past laser.power's guard "
     "(|tc.T_sample| = 20.02 K > 20 K)", ("check the device", "leakage", "breakdown")),
    ("laser.power tripped at 25 mW: |tc.T_sample| = 20.1 K > 20 K; back to 0 mW; emission off", {"laser.power"}, {},
     "The sweep of laser.power reached its guard at 25 mW", ("check the device", "leakage", "breakdown")),
    ("laser.power tripped at 5 mW: |tc.T_sample| = 20.1 K > 20 K; back to 0 mW; emission off", {"magnet.B"}, {},
     "laser.power tripped at 5 mW (|tc.T_sample| = 20.1 K > 20 K): find out what took tc.T_sample past its guard",
     ("check the device", "leakage", "breakdown"))]


@pytest.mark.parametrize("reason, swept, readbacks, starts, never", TRIPS)
def test_the_advice_after_a_trip_says_what_took_the_reading_there(reason, swept, readbacks, starts, never):
    """The class: a leakage's trip is a device's (breakdown); a trip the run's own sweep drove into says the sweep
    reached the guard and the points before it stand; any other asks what took the reading there. Erik's pl_vs_T
    swept the set point into laser.power's 20 K guard, as the card said it would, and was told 'check the device'."""
    from labharness.analysis import _trip_next, trip_of
    t = trip_of({"status": "aborted", "reason": reason}, swept, readbacks)
    nxt = _trip_next(t)
    assert nxt.startswith(starts), nxt
    assert not any(w in nxt for w in never), nxt


def test_eriks_set_point_sweep_into_the_lasers_guard_is_no_fault_to_check(rt):
    """Erik (F059, F097): pl_vs_T, tc.setpoint 2 -> 30 K with the laser on; its card said laser.power's guard fails
    at 22 K. 'next: laser.power tripped at 5 mW (|tc.T_sample| = 20.02 K > 20 K): check the device before going
    further.'"""
    out, run_id, rec = ran(rt, "plan: pl_vs_T\nsetup: {laser.emission: on, laser.power: 5, laser.shutter: open, "
                               "tc.heater_range: medium}\nsweep:\n  tc.setpoint: {from: 2, to: 30, step: 2, stabilize: "
                               "{read: tc.T_sample, within: 0.05, for: 5, timeout: 120}}\nmeasure: [laser.P_detected, "
                               "tc.T_sample]\nafter: {laser.shutter: closed, laser.emission: off, tc.heater_range: off}\n")
    assert rec.meta["status"] == "aborted" and rec.meta["reason"].startswith("laser.power tripped"), rec.meta
    nxt, head = said(out, "next"), said(out, "assessment")
    assert nxt.startswith("The sweep of tc.setpoint took tc.T_sample past laser.power's guard"), nxt
    assert "check the device" not in nxt and "breakdown" not in nxt, nxt
    assert head.startswith("Stopped at tc.setpoint = ") and "laser.power's 20 K guard" in head, head
    planned = rec.meta["coverage"]["tc.setpoint"]["planned"]
    assert planned == [2, 30], rec.meta["coverage"]
    # its plot of the thermometer draws the guard's 20 K and where it tripped
    part = rt._collector().run(run_id, [])
    chart = next(c for c in part.charts if c.title == "tc.T_sample")
    guides = [s for s in chart.series if s.guide]
    assert any(s.name.startswith("guard |tc.T_sample| ≤ 20 K") and set(s.ys) == {20.0} for s in guides), guides
    assert any(s.name.startswith("tripped") and len(s.xs) == 1 for s in guides), guides

# ------------------------------------------------------------------ no excitation: F094


def test_no_signal_names_a_lock_ins_own_output_at_zero_without_a_chain(rt):
    """Alex (F094): 'next: No signal: raise the excitation or averaging, or check the wiring' with lockin.amplitude at
    0 V throughout and no measurement chain on record (a chain's excitation was already named, A7)."""
    out, run_id, _ = ran(rt, "plan: gate_leak\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 2, step: 0.2}}\n"
                             "settle: 0.6\nmeasure: [lockin.X]\nafter: {smu.V: 0, smu.output: off}\n")
    for text in (out, rt.analyze(run_id)):
        nxt = said(text, "next")
        assert nxt.startswith("No signal: lockin.amplitude was 0 V, so the lock-in's own output drove nothing"), nxt
        assert "lockin.amplitude was 0 V" in said(text, "assessment"), text
    # an output the run turned up, or swept, is never said to have been at 0
    out = ran(rt, "plan: lit\nsetup: {smu.output: on, lockin.amplitude: 0.1}\nsweep: {smu.V: {from: 0, to: 2, "
                  "step: 0.2}}\nsettle: 0.6\nmeasure: [lockin.X]\nafter: {smu.V: 0, smu.output: off}\n")[0]
    assert "lockin.amplitude was 0 V" not in out, out


GATE_LEAK = """
from kelvin import lab, record, columns

columns(axes=("V",), units={"V": "V", "X": "V"})
lab.set("smu.output", "on")
try:
    for k in range(11):
        got = lab.set("smu.V", 0.2 * k)
        record(V=got, X=lab.get("lockin.X"))
finally:
    lab.set("smu.V", 0.0)
    lab.set("smu.output", "off")
"""


def test_alexs_lab_script_reading_a_lock_in_at_zero_names_it(lab, folder, tmp_path):
    """Alex (F094): gate_leak.py read lockin.X through kelvin's lab.get, lockin.amplitude at 0 V all along: 'No signal:
    raise the excitation or averaging, or check the wiring'."""
    needs_numpy()
    from test_script_runs import run, write
    write(folder, "gate_leak.py", GATE_LEAK)
    _, _, report = run(lab, folder, tmp_path, "gate_leak.py")
    assert report.status == "done", report.message
    assert report.analysis["next"].startswith("No signal: lockin.amplitude was 0 V, so the lock-in's own output "
                                              "drove nothing"), report.analysis["next"]

# ------------------------------------------------------------------ a run cut short: F024 F052


@pytest.mark.parametrize("reason", ["stop requested", "stopped by the lab watch on tc.T_sample",
                                    "declined: magnet.B stays -875 mT", "error: lockin.X read timed out",
                                    "magnet.B tripped at -875 mT: |tc.T_sample| = 10.1 K > 10 K; holding"])
def test_a_sweep_cut_short_is_never_a_decay_whatever_stopped_it(reason):
    """The class: half a parabola fits an exponential at R² 0.999. Whatever ended the run early, its analysis says
    so first (where, of what was planned), fits no decay to the truncated sweep, and gives no next step from the
    curve's shape (Tomás's stopped MR sweep: 'falls exponentially with magnet.B_actual ... by 1/e over 524 mT ...
    measure ≥ 5 τ')."""
    np = needs_numpy()
    from labharness.analysis import analyze_run
    rng = np.random.default_rng(3)
    b = np.linspace(-1, 1, 81)[:34]
    rows = [{"magnet.B": float(x), "lockin.R": float(100 * (1 + 0.2 * x * x) + rng.normal(0, 0.02))} for x in b]
    meta = {"status": "aborted", "points": len(rows), "planned_points": 81, "reason": reason,
            "coverage": {"magnet.B": {"planned": [-1.0, 1.0], "covered": [-1.0, float(b[-1])]}}}
    a = analyze_run(rows, [{"key": "magnet.B", "unit": "T", "kind": "instrument"}],
                    [{"key": "lockin.R", "unit": "Ohm", "kind": "scalar"}], meta)
    kinds = {s["kind"] for s in a["series"]}
    assert "relaxation" not in kinds and "exponential" not in a["assessment"], a["assessment"]
    assert a["assessment"].startswith("Stopped"), a["assessment"]
    if "tripped" not in reason:
        assert "of the planned -1 T to 1 T (34 of 81 points): preliminary." in a["assessment"], a["assessment"]
    for shaped in ("τ", "curvature", "Widen", "widen", "wait time", "second parameter"):
        assert shaped not in a["next"], a["next"]
    assert "1/e" not in " ".join(a["issues"]), a["issues"]


def test_a_decay_its_protocol_expects_is_still_fitted_when_stopped():
    """A T1 stopped half way is still a T1 (its protocol says the decay): its τ is fitted, the run still preliminary."""
    np = needs_numpy()
    from labharness.analysis import analyze_run
    rng = np.random.default_rng(1)
    t = np.linspace(0, 200e-6, 41)[:30]
    rows = [{"pg.tau": float(x), "counter.contrast": float(0.3 * math.exp(-x / 60e-6) + 0.7 + rng.normal(0, 0.002))}
            for x in t]
    a = analyze_run(rows, [{"key": "pg.tau", "unit": "s", "kind": "instrument"}],
                    [{"key": "counter.contrast", "unit": "", "kind": "scalar"}],
                    {"status": "aborted", "points": 30, "planned_points": 41, "reason": "stop requested",
                     "protocol": "t1"})
    assert a["series"][0]["kind"] == "relaxation" and a["assessment"].startswith("Stopped on request"), a


def test_tomas_mr_sweep_stopped_half_way_is_preliminary_with_no_exponential(rt):
    """Tomás (F024, F052): MR_T8K stopped by a person mid-ramp at 47 of 122 points: 'R_xx falls exponentially with
    magnet.B_actual toward 24.676 Ω, by 1/e over 524 mT ... measure ≥ 5 τ to pin down the final value', for a
    quadratic magnetoresistance."""
    plan = ("plan: MR_stopped\nsetup: {lockin.amplitude: 0.1}\nsweep: {magnet.B: {from: -1, to: 1, step: 0.05}}\n"
            "settle: 0.6\nmeasure: [lockin.X]\nafter: {magnet.B: 0, lockin.amplitude: 0}\n")
    out, run_id, rec = ran(rt, plan, stop_after=16)
    assert rec.meta["status"] == "aborted" and rec.meta["reason"] == "stop requested", rec.meta
    assert rec.meta["coverage"]["magnet.B"]["planned"] == [-1, 1], rec.meta["coverage"]
    for text in (out, rt.analyze(run_id)):
        head = said(text, "assessment")
        assert head.startswith("Stopped on request at magnet.B = "), head
        assert "of the planned -1 T to 1 T" in head and ": preliminary." in head, head
        assert "exponential" not in text and "1/e" not in text and "τ" not in text, text
    part = rt._collector().run(run_id, [])
    assert part.preliminary.startswith("Stopped on request at magnet.B"), part.preliminary
    from labharness.reports.pdf import key_numbers
    assert key_numbers([part]) == []   # a preliminary run heads no report

# ------------------------------------------------------------------ a kept fit's warnings: F038


def _kept(warnings=("the residuals run in long stretches above and below zero (runs test z = -6.2): the model "
                    "misses part of the shape",), **more):
    f = {"name": "graphene_2T", "model": "graphene", "params": ["R_c", "mu", "n0", "V_D", "C_g", "aspect"],
         "values": [250.0, 0.559, 3.41e15, 1.5, 1.21e-4, 1.0], "errors": [20.0, 0.007, 5e-13, 0.001, 0.0, 0.0],
         "units": ["Ω", "m²/(V·s)", "m⁻²", "V", "F/m²", ""], "held": ["C_g", "aspect"],
         "derived": [{"name": "mobility", "value": 5590.0, "error": 70.0, "unit": "cm²/(V·s)"}],
         "warnings": list(warnings), "chi2": 1.0, "n": 281, "weighted": False, "stored": "2026-12-23T10:18:00",
         "by": "agent", "spec": {"x": "smu.V", "y": "R_xx"}}
    f.update(more)
    return f


def test_a_kept_fits_warning_goes_with_its_numbers_and_it_leads_automatic_results():
    """The class: a kept fit's table carries its warnings right under its numbers (so report.pdf, the slides, the
    device and master reports, the ELN and the digest, which show its table or its headline, show them); its main
    parameter (the mobility, from its derived values) heads before every automatic result, its warning beside it,
    unless it warns: then a clean automatic result heads first (0.3.63: Mei's and Priya's warned fits headed)."""
    from labharness.reports.collect import kept_table
    t = kept_table(_kept())
    names = [r[0] for r in t.rows]
    assert names.index("warning") == names.index("mobility") + 1 < names.index("points"), names
    assert t.lead == "mobility" and t.kept == "graphene_2T"
    peak = Table(Q, [["center", "1.500 V"]], "R_xx vs smu.V (peak)")
    top = weighed([peak, t])
    assert top[0][1] == "center" and top[1][0].startswith("5590 ± 70") and \
        top[1][1] == "mobility (the fit warns: the model misses part of the shape)", top
    clean = kept_table(_kept(warnings=[]))
    assert weighed([peak, clean])[0][0].startswith("5590 ± 70")   # one that doesn't warn leads, as before
    assert not_a_headline(kept_table(_kept(failed="the data can't tell mu from n0")))   # a failed fit heads nothing
    assert kept_table(_kept(model="exp_irf", derived=[], params=["y0", "A", "tau", "t0", "irf"], held=[],
                            values=[0, 1, 2.36e-11, 0, 1e-12], errors=[0, 0, 2e-13, 0, 0],
                            units=["V", "V", "s", "s", "s"])).lead == "tau"   # what the model is for


def test_meis_graphene_fit_warning_is_in_report_pdf_next_to_its_numbers(rt, tmp_path):
    """Mei (F038): fit_run said 'warning: the residuals run in long stretches ... the model misses part of the shape';
    report.pdf's 'Kept fit graphene_2T' table showed 'mobility 5590 ± 70 cm2/(V s)' with only 'residual rms 184 Ω'."""
    from labharness import datatools
    out, run_id, _ = ran(rt, "plan: dirac_sweep\nsetup: {lockin.amplitude: 0.1, smu.output: on}\nsweep: {smu.V: "
                             "{from: -2, to: 5, step: 0.05}}\nsettle: 0.6\nmeasure: [lockin.X]\nafter: {smu.V: 0, "
                             "smu.output: off, lockin.amplitude: 0}\n")
    _, text = datatools.fit_run(rt, run_id, "quadratic", "smu.V", "lockin.X", "", None, None, None, None, None, None,
                                "", "parabola", True, None, None, "", "")
    assert "misses part of the shape" in text, text
    rt.write_scan_report(run_id)
    pdf = pdf_text(rt._run_dir(run_id) / "report.pdf")
    assert "Kept fit “parabola”" in pdf and "misses part of the shape" in pdf, pdf
    part = rt._collector().run(run_id, [])
    table = next(t for t in part.results if t.kept == "parabola")
    rows = [r[0] for r in table.rows]
    assert "warning" in rows and rows.index("warning") < rows.index("points"), rows
    from labharness.reports.pdf import key_numbers
    head = key_numbers([part])
    # a kept fit that warns follows the clean automatic result (0.3.63: Mei's PI would quote its ±), with its warning
    assert "the fit warns" not in head[0][1] and any(
        "the fit warns: the model misses part of the shape; its ± is statistical only" in w for _, w in head), head
    assert rt._cited_result({"run_id": run_id}).split(", ")[0] in head[0][0] + " " + head[0][1]   # the digest alike
    from labharness import eln
    assert "misses part of the shape" in "\n".join(eln.run_markdown(part, [], {}))   # the ELN export's table too

# ------------------------------------------------------------------ what may head a report: F109 F135 F021 F077 F044


EXCLUDED = [   # tables that may never head a report
    Table(Q, [["mean", "300 ± 400 pV"]], "lockin.X vs smu.V (flat)"),                       # Mei's dead sweep
    Table(Q, [["mean", "-874 mT"]], "magnet.B_actual vs time (steady)", key="magnet.B_actual"),   # a held read-back
    Table(Q, [["mean", "10.00 mW"]], "laser.P_detected vs stage.position (steady)"),       # no dependence on x
    Table(Q, [["largest difference from the set value", "0 T"]], "magnet.B_actual vs magnet.B (tracking)"),
    Table(Q, [["slope", "-7.1 ± 1.6"]], "q_vs_n.q_loaded_err vs p_vna_dbm (linear)"),       # an error column
    Table(Q, [["curvature", "(2.362 ± 0.002)e-7 Ohm/s²"]], "probe.r vs uhrzeit (quadratic)",
          excluded="a curvature against the clock")]                                          # a file's clock
GOOD = Table(Q, [["center", "1.50006 ± 0.00004 V"]], "lockin.X vs smu.V (peak)")


@pytest.mark.parametrize("table", EXCLUDED, ids=lambda t: t.title)
def test_no_chooser_ever_heads_with_an_excluded_number(table):
    """The class, on the one rule every chooser calls (chart.run_headlines: report.pdf's key numbers, the runs table,
    the scan, device and master reports and their index, the digest): a no-signal reading, a read-back, a steady
    level against a swept axis, a tracking, an uncertainty column, a curvature against a file's clock."""
    from labharness.reports.pdf import key_numbers
    from labharness.reports.model import RunPart
    assert run_headlines([table], guards=["magnet.B_actual"]) == [] or \
        all(w < 0 for *_, w in run_headlines([table], guards=["magnet.B_actual"]))
    run = RunPart("a", "survey", "done", "", "", "41 of 41", "agent", results=[table, GOOD],
                  guards=["magnet.B_actual"])
    assert [v for v, _ in key_numbers([run])] == ["1.50006 ± 0.00004 V"]


def test_an_uncertainty_column_leads_no_assessment():
    """Priya (F077): her Q-against-photon-number table's assessment led with 'q_vs_n.q_loaded_err is linear in
    p_vna_dbm: slope -7.1 ± 1.6', its error column, and the master report took that slope as the key result."""
    np = needs_numpy()
    from labharness.analysis import analyze_run
    rng = np.random.default_rng(2)
    p = np.arange(-80.0, -19.0, 6.0)
    rows = [{"p_vna_dbm": float(x), "q_vs_n.q_loaded": float(5200 + 4 * x + rng.normal(0, 3)),
             "q_vs_n.q_loaded_err": float(300 - 3 * x + rng.normal(0, 1))} for x in p]
    a = analyze_run(rows, [{"key": "p_vna_dbm", "unit": "", "kind": "imported"}],
                    [{"key": "q_vs_n.q_loaded_err", "unit": "", "kind": "scalar"},
                     {"key": "q_vs_n.q_loaded", "unit": "", "kind": "scalar"}], {"status": "done", "imported": True})
    assert a["assessment"].startswith("q_vs_n.q_loaded is"), a["assessment"]
    from labharness.reports.collect import results_tables
    assert all(not p[2].endswith("_err") for p in run_headlines(results_tables(a))), run_headlines(results_tables(a))


@pytest.mark.parametrize("status, flag, issues, ok", [
    ("done", "", [], True), ("aborted", "", [], False), ("done", "bad", [], False), ("done", "check", [], False),
    ("done", "key", [], True), ("done", "", ["lockin.X: the peak reaches the edge of the sweep"], False),
    ("done", "", ["counter.rate: a possible dip"], True)])
def test_a_stopped_flagged_or_questioned_runs_number_heads_nothing(status, flag, issues, ok):
    assert bool(run_headlines([GOOD], status=status, flag=flag, issues=issues, used=["lockin"])) == ok


def test_a_kept_fit_outranks_the_automatic_results_and_an_accepted_one_all():
    from labharness.reports.collect import kept_table
    kept = kept_table(_kept(warnings=()))
    accepted = Table(Q, [["tau", "23.6 ± 0.2 ps"], ["t0", "1.2 ± 0.1 ps"]], "scan.x vs delay (exp_irf), the accepted fit")
    top = weighed([GOOD, kept, accepted])
    assert [p[0] for p in top[:3]] == ["23.6 ± 0.2 ps", "5590 ± 70 cm²/(V·s)", "1.50006 ± 0.00004 V"], top


def test_meis_device_report_never_heads_with_a_dead_sweep(tmp_path):
    """Mei (F109): MC-G1.pdf's top numbers were '300 ± 400 pV mean, gate_sweep_first' (the sweep with no excitation)
    beside '1.500 V center, dirac_sweep'."""
    needs_numpy()
    from test_structured_reports import D3, runtime
    rt, _ = runtime(tmp_path)
    rt.mount("p1", D3)
    dead = "plan: gate_sweep_first\nsetup: {smu.output: on}\nsweep: {smu.V: {from: -2, to: 5, step: 0.1}}\n" \
           "settle: 0.6\nmeasure: [lockin.X]\nafter: {smu.V: 0, smu.output: off}"
    rt.run(dead)
    rt.run(dead.replace("gate_sweep_first", "dirac_sweep").replace("smu.output: on}", "smu.output: on, "
                                                                     "lockin.amplitude: 0.1}"))
    from labharness.reports import kinds
    ds = rt._digests()
    metrics = kinds._key_numbers(ds)
    assert metrics and all("gate_sweep_first" not in label for _, label in metrics), metrics
    first = next(d for d in ds if d.plan == "gate_sweep_first")
    assert "pV" not in first.key_result() and "mean" not in first.key_result(), first.key_result()
    said_ = rt.digest("7d")
    # who ran it, then what it found (provenance.people_said: nobody signed in, so what submitted it)
    assert "gate_sweep_first, done, submitted by Kelvin's AI: lockin.X shows no signal" in said_, said_
    rt.flush_reports()
    device = pdf_text(rt.reports_dir / "Graphene" / "devices" / "D3.pdf")
    assert "mean, gate_sweep_first" not in device, device


R_T_LOG = "time (s),R (Ohm),T (K),R_err (Ohm)\n" + "\n".join(   # a thermometer's own scatter: no sweep but the clock
    "%g,%.6f,%.5f,%.5f" % (t, 8.75 + 3.4e-3 * (2 + 0.0083 * t) ** 2 + 0.0005 * math.sin(7 * t),
                           2 + 0.0083 * t + 0.04 * math.cos(13 * t), 0.002 + 1e-5 * t)
    for t in [30.0 * k for k in range(77)])


def test_okafors_curvature_against_a_files_clock_is_never_a_headline(rt, tmp_path):
    """Okafor (F021): make_report of 4 runs headed '(2.362 ± 0.002)e-7 Ohm/s² curvature, B7_R_T_partner_lab', an
    R(T) log's curvature against its clock, over the fits she kept; Priya's (F077) 'slope -7.1 ± 1.6' of an error
    column. Kept fits outrank it all."""
    path = tmp_path / "B7_R_T.csv"
    path.write_text(R_T_LOG, encoding="utf-8")
    # said to be a time series: its T, moving one way, would else be its x (0.3.62), and nothing against the clock
    got = rt.import_data(str(path), analysis={"type": "time series"})
    run_id = re.search(r"as run (\S+):", got).group(1)
    part = rt._collector().run(run_id, [])
    told = {t.title: t for t in part.results}
    # since 0.3.62 the analysis tells the log against the temperature it swept, never its clock (F039): no curvature
    # against the clock is left to keep out of the headline; one that is is kept out
    assert not any(" vs time (" in title and ("(linear)" in title or "(quadratic)" in title) and not t.excluded
                   for title, t in told.items()), told
    assert any(re.search(r"(?:^|\.)r vs (?!time )\S+ \(", title) for title in told), told   # r or file.r
    from labharness.reports.pdf import key_numbers
    head = key_numbers([part])
    assert all("/s²" not in v and "/s" not in v for v, _ in head), head
    assert all("R_err" not in label and "r_err" not in label for _, label in head), head
    assert "/s²" not in rt._cited_result({"run_id": run_id})

# ------------------------------------------------------------------ any fit_run model as the run's result: F019 F036


def _transient_csv(path):
    import math as m
    lines = ["delay,x_scan1"]
    for k in range(124):
        t = -5 + k * 1.0
        s = 0.8   # the instrument's response (FWHM)
        sig = s / 2.3548
        u = (sig / 23.6 - t / sig) / m.sqrt(2)
        y = 5.0 * 0.5 * m.exp(sig * sig / (2 * 23.6 ** 2) - t / 23.6) * m.erfc(u) + 0.01 * m.sin(3 * k)
        lines.append("%g,%.6f" % (t, y))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_kenjis_exp_irf_is_accepted_as_the_runs_result_and_headlined(rt, tmp_path):
    """Kenji (F019, F036): fit_run said 'analyze_run with accept makes a fit the run's result'; analyze_run {model:
    'exp_irf', accept: true} answered "unknown model 'exp_irf'", and the report headlined '10.00 mW mean,
    find_t0_coarse', leaving out tau."""
    from labharness import datatools, rundata
    path = tmp_path / "pp_sampleB.csv"
    _transient_csv(path)
    run_id = re.search(r"as run (\S+):", rt.import_data(str(path))).group(1)
    _, text = datatools.fit_run(rt, run_id, "exp_irf", "delay", "x_scan1", "", None, None, None, None, None,
                                None, "", "avg_exp_irf", True, None, None, "", "")
    assert "tau" in text, text
    said_ = rt.analyze(run_id, model="exp_irf", accept=True)
    assert "unknown model" not in said_ and "kept as the run's fit" in said_, said_
    analysis = rundata.load(rt._run_dir(run_id), with_rows=False).analysis
    assert analysis["accepted_fit"]["name"] == "avg_exp_irf"
    mine = next(s for s in analysis["series"] if s.get("accepted"))
    assert [r["name"] for r in mine["results"]][:1] == ["tau"], mine["results"]   # what reports and the catalog read
    part = rt._collector().run(run_id, [])
    from labharness.reports.pdf import key_numbers
    head = key_numbers([part])
    assert head[0][1].startswith("tau, ") and head[0][0].endswith(("ps", "")), head
    assert rt._cited_result({"run_id": run_id}).split(",")[0].endswith("tau"), rt._cited_result({"run_id": run_id})
    # analyze_run without accept only looks; an unknown model is still named as such, with fit_run's listed
    assert "unknown model 'nope'" in rt.analyze(run_id, model="nope") and "exp_irf" in rt.analyze(run_id, model="nope")

# ------------------------------------------------------------------ a run a guard stopped, drawn as it was: F050


def test_sams_gate_breakdown_report_leads_with_the_trip_and_draws_the_guard(rt):
    """Sam (F050): gate_push's report.pdf headline was '993 ± 6 GΩ resistance', a straight line to 12 V; the 10 nA
    trip and the 1 nA guard were drawn nowhere, so a breakdown looked like a clean result."""
    out, run_id, rec = ran(rt, "plan: gate_push\nsetup: {smu.compliance_I: 1.0e-8, smu.output: on}\nsweep: {smu.V: "
                               "{from: 0, to: 14, step: 0.5}}\nsettle: 0.6\nmeasure: [smu.I]\nafter: {smu.V: 0, "
                               "smu.output: off}\n")
    assert rec.meta["status"] == "aborted" and "tripped" in rec.meta["reason"], rec.meta
    head = said(out, "assessment")
    assert head.startswith("Stopped at smu.V = ") and "smu.I" in head.split(". ")[0] and "guard" in \
        head.split(". ")[0], head
    part = rt._collector().run(run_id, [])
    chart = next(c for c in part.charts if c.title == "smu.I")
    guides = [s for s in chart.series if s.guide]
    assert any(s.name.startswith("guard |smu.I| ≤ ") for s in guides), [s.name for s in guides]
    assert any(s.name.startswith("tripped at smu.V = ") and len(s.xs) == 1 for s in guides), [s.name for s in guides]
    assert "Red:" in chart.caption, chart.caption
    from labharness.reports.pdf import key_numbers
    assert key_numbers([part]) == [], key_numbers([part])   # a breakdown is no clean resistance
    rt.write_scan_report(run_id)
    pdf = pdf_text(rt._run_dir(run_id) / "report.pdf")
    assert "guard |smu.I|" in pdf and "Stopped at smu.V" in pdf, pdf
    # look_at draws it too, and its caption says so (the ranges are the data's, not the guard's)
    png, caption = rt.look(run_id)
    assert png and "Red: guard |smu.I|" in caption, caption


def test_a_trip_mark_is_drawn_in_every_writer():
    """The guides are drawn by the PDF plot, the slides' and look_at's layout alike: a dashed line for a limit, a
    mark for the trip, each named in the legend."""
    from labharness.reports.chart import Chart, layout
    chart = Chart("smu.I", "smu.V", "V", "A", [Series("smu.I", [0, 1, 2], [1e-12, 2e-12, 3e-12]),
                                                Series("guard |smu.I| ≤ 1 nA", [0, 2], [1e-9, 1e-9], guide=True),
                                                Series("tripped at smu.V = 2 V", [2], [1e-8], guide=True)])
    geo = layout(chart, 400, 300, lambda t, s: len(t) * s * 0.5)
    names = [name for name, *_ in geo.legend]
    assert "guard |smu.I| ≤ 1 nA" in names and "tripped at smu.V = 2 V" in names, names
    assert any(dashed for _, dashed, _ in geo.lines) and len(geo.markers) == 2, geo

# ------------------------------------------------------------------ the review of these fixes (0.3.61)


T_GUARD = {"tc.T_sample": {"drives": ["laser.power"], "drive_unit": "mW", "unit": "K", "limit": 20.0}}
BLIND = [   # (the gate's reason, swept, readbacks): a guard that couldn't be read, or read no number
    ("laser.power tripped at 25 mW: tc.T_sample can't be read (read timed out after 2 s); back to 0 mW; emission off",
     {"laser.power"}, {}),
    ("laser.power tripped at 5 mW: tc.T_sample reads nan, not a number; back to 0 mW; emission off", {"tc.setpoint"},
     {"tc.setpoint": "tc.T_sample"}),
    ("smu.V tripped at 3 V: smu.I can't be read (timeout); back to 0 V; output off", {"smu.V"}, {})]


@pytest.mark.parametrize("reason, swept, readbacks", BLIND)
def test_a_guard_that_went_blind_is_a_fault_to_find_never_where_the_sweep_reached(reason, swept, readbacks):
    """Review: a guard nobody can watch is the fault the gate stops for, yet a thermometer that read nan, or timed
    out, was told 'the sweep of laser.power reached its guard ... not a fault to look for', or 'took tc.T_sample past
    laser.power's guard'."""
    from labharness.analysis import _trip_next, trip_of
    t = trip_of({"status": "aborted", "reason": reason, "guarding": T_GUARD}, swept, readbacks)
    nxt = _trip_next(t)
    assert t["blind"] and not t["by"] and not t["planned"], t
    assert "check the device before going further" in nxt and "gave no number" in nxt, nxt
    for said_ in ("reached its guard", "past", "not a fault", "points before it stand"):
        assert said_ not in nxt, nxt


SWEPT_INTO = [   # (reason, swept, readbacks, guarding, coverage, planned)
    ("psu.I tripped at 40 A: |psu.V| = 5.2 V > 5 V; holding", {"psu.I"}, {},   # a magnet's coil voltage: a quench
     {"psu.V": {"drives": ["psu.I"], "drive_unit": "A", "unit": "V", "limit": 5.0}},
     {"psu.I": {"planned": [0, 60]}}, False),
    ("smu.I tripped at 50 µA: |smu.V| = 10.3 V > 10 V; back to 0 A; output off", {"smu.I"}, {},   # an open contact
     {"smu.V": {"drives": ["smu.I"], "drive_unit": "A", "unit": "V", "limit": 10.0}}, {}, False),
    ("laser.power tripped at 25 mW: |tc.T_sample| = 20.1 K > 20 K; back to 0 mW; emission off", {"laser.power"}, {},
     T_GUARD, {"laser.power": {"planned": [0, 30]}}, False),
    # a set point's own guard on its read-back, swept past the guard's limit as its card said: the plan took it there
    ("tc.setpoint tripped at 22 K: |tc.T_sample| = 20.1 K > 20 K; holding", {"tc.setpoint"},
     {"tc.setpoint": "tc.T_sample"}, {"tc.T_sample": {"drives": ["tc.setpoint"], "drive_unit": "K", "unit": "K",
                                                      "limit": 20.0}}, {"tc.setpoint": {"planned": [2, 30]}}, True),
    ("tc.setpoint tripped at 16 K: |tc.T_sample| = 20.1 K > 20 K; holding", {"tc.setpoint"},   # an overshoot
     {"tc.setpoint": "tc.T_sample"}, {"tc.T_sample": {"drives": ["tc.setpoint"], "drive_unit": "K", "unit": "K",
                                                      "limit": 20.0}}, {"tc.setpoint": {"planned": [2, 18]}}, False)]


@pytest.mark.parametrize("reason, swept, readbacks, guarding, coverage, planned", SWEPT_INTO)
def test_a_guard_its_own_sweep_reached_is_no_fault_only_where_the_plan_took_it_there(reason, swept, readbacks,
                                                                                      guarding, coverage, planned):
    """Review: any guard that is no leakage, on a drive the run swept, was 'where the guard stops it, not a fault to
    look for': a magnet's coil voltage on its current ramp (a quench), a four-probe voltage on a current sweep (an open
    contact). Only a trip the plan's own range said it would reach (a swept setting that is the guard's reading or
    drives it, planned past its limit, as the card says) is none; any other asks what took the reading there."""
    from labharness.analysis import _trip_next, trip_of
    t = trip_of({"status": "aborted", "reason": reason, "guarding": guarding, "coverage": coverage}, swept, readbacks)
    nxt = _trip_next(t)
    assert t["by"] == t["drive"] and t["planned"] == planned, t
    assert nxt.startswith("The sweep of %s reached its guard at " % t["drive"]), nxt
    assert ("not a fault to look for" in nxt) == planned, nxt
    if not planned:
        assert "find out what took %s past its guard before going further" % t["reading"] in nxt, nxt
    assert "check the device" not in nxt and "breakdown" not in nxt, nxt


def test_a_maps_last_row_stopped_half_way_is_never_a_decay():
    """Review (F024 with an outer loop): truncated was decided over every row, so once an earlier row covered the
    field's range, the last row, stopped half way, was 'falls exponentially with magnet.B toward 53.74 ± 0.27 µV, by 1/e
    over 632 ± 19 mT'."""
    np = needs_numpy()
    from labharness.analysis import analyze_run, cut_short
    rng = np.random.default_rng(3)
    b = np.linspace(-1, 1, 81)
    rows = [{"tc.setpoint": t, "magnet.B": float(x), "lockin.R": float(100 * (1 + 0.2 * x * x) + rng.normal(0, 0.02))}
            for t in (8.0, 12.0) for x in (b if t == 8.0 else b[:34])]
    meta = {"status": "aborted", "points": len(rows), "planned_points": 162, "reason": "lockin.X read timed out",
            "coverage": {"tc.setpoint": {"planned": [8.0, 12.0], "covered": [8.0, 12.0]},
                         "magnet.B": {"planned": [-1.0, 1.0], "covered": [-1.0, 1.0]}}}
    axes = [{"key": "tc.setpoint", "unit": "K", "kind": "instrument"}, {"key": "magnet.B", "unit": "T",
                                                                         "kind": "instrument"}]
    assert cut_short(meta, rows, axes[1], axes[0])["truncated"]   # the row it was cut in
    assert not cut_short(meta, rows[:81], axes[1], axes[0])["truncated"]   # stopped after a whole row: none
    a = analyze_run(rows, axes, [{"key": "lockin.R", "unit": "Ohm", "kind": "scalar"}], meta)
    text = " ".join([a["assessment"], a["next"]] + a["issues"] + [s["summary"] for s in a["series"]])
    assert "relaxation" not in {s["kind"] for s in a["series"]}, [s["kind"] for s in a["series"]]
    assert "exponential" not in text and "1/e" not in text and "τ" not in text, text
    assert a["next"].startswith("The run ended early"), a["next"]   # never from the half-measured curve's shape


def test_tomas_mr_map_stopped_in_its_second_field_sweep_is_never_a_decay(rt):
    """Review: MR_map over two excitations, a person's Stop at 57 of 82 points: 'lockin.X (lockin.amplitude = 200 mV):
    the sweep covers only 1.2 τ; measure ≥ 5 τ', 'falls exponentially with magnet.B toward 53.74 ± 0.27 µV'."""
    plan = ("plan: MR_map\nsetup: {lockin.amplitude: 0.1}\nsweep:\n  lockin.amplitude: {values: [0.1, 0.2]}\n"
            "  magnet.B: {from: -1, to: 1, step: 0.05}\nsettle: 0.6\nmeasure: [lockin.X]\n"
            "after: {magnet.B: 0, lockin.amplitude: 0}\n")
    out, run_id, rec = ran(rt, plan, stop_after=41 + 16)
    assert rec.meta["status"] == "aborted" and rec.meta["coverage"]["magnet.B"]["covered"] == [-1, 1], rec.meta
    for text in (out, rt.analyze(run_id)):
        assert said(text, "assessment").startswith("Stopped on request at magnet.B = "), text
        assert "exponential" not in text and "1/e" not in text and "τ" not in text, text


@pytest.mark.parametrize("guarding", [None, T_GUARD], ids=["not on record", "on record"])
def test_a_guard_at_its_limit_is_told_by_what_it_is_whatever_is_on_record(guarding):
    """Review: the next step after a guard at a limit matched its issue's words, not what the guard is, so a
    thermometer pinned at 20 K whose drive wasn't on record (a run re-analysed after the lab's guards changed) was
    'Check the device before going further: tc.T_sample, which guards magnet.B, sits at a limit ..., and a jump in
    leakage can be breakdown'. A leakage at its compliance is still the device's to check."""
    np = needs_numpy()
    from labharness.analysis import analyze_run
    rng = np.random.default_rng(5)
    rows = [{"magnet.B": float(b), "lockin.X": float(1e-6 / (1 + ((b - 0.7) / 0.05) ** 2) + rng.normal(0, 1e-9)),
             "tc.T_sample": float(min(2.0 + 30 * b, 20.0))} for b in np.linspace(0.0, 1.5, 31)]
    meta = dict({"status": "done", "points": len(rows), "guards": ["tc.T_sample"]},
                **({"guarding": guarding} if guarding else {}))
    a = analyze_run(rows, [{"key": "magnet.B", "unit": "T", "kind": "instrument"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"},
                     {"key": "tc.T_sample", "unit": "K", "kind": "scalar"}], meta)
    text = " ".join([a["next"]] + a["issues"])
    assert "leakage" not in text and "breakdown" not in text and "check the device" not in text.lower(), text
    assert "guards magnet.B" not in text, text
    assert a["next"].startswith("tc.T_sample, the temperature that guards %s" % (
        "laser.power (|tc.T_sample| ≤ 20 K)" if guarding else "the run's drives")), a["next"]
    leak = [{"smu.V": float(v), "lockin.X": float(1e-6 / (1 + ((v - 5) / 0.4) ** 2) + rng.normal(0, 1e-9)),
             "smu.I": float(1e-12 * v if v < 10 else 1e-9)} for v in np.linspace(0, 14, 57)]
    a = analyze_run(leak, [{"key": "smu.V", "unit": "V", "kind": "instrument"}],
                    [{"key": "lockin.X", "unit": "V", "kind": "scalar"},
                     {"key": "smu.I", "unit": "A", "kind": "scalar"}],
                    {"status": "done", "points": len(leak), "guards": ["smu.I"]})
    assert a["next"].startswith("Check the device before going further: smu.I, which guards smu.V, sits at a "
                                "limit"), (a["next"], a["issues"])


def _sr860():
    """A lab of one bundled SR860 card (its sine out's amplitude, and its DC offset, both drives in volts)."""
    from pathlib import Path
    from types import SimpleNamespace

    import labharness
    from labharness.cards import load_card
    card = load_card(Path(labharness.__file__).parent / "data" / "cards" / "instruments" / "srs_sr860.yaml")

    class Lab:
        instruments = {"lockin": SimpleNamespace(name="lockin", card=card)}

        def resolve(self, key):
            name, _, param = key.partition(".")
            return self.instruments[name], card.params[param]
    return SimpleNamespace(lab=Lab()), card


def test_a_lock_ins_dc_offset_at_zero_is_never_its_output_at_zero():
    """Review: every drive of a lock-in card in volts counted as its own output, so an SR860 whose sine out drove the
    sample at 100 mV, its DC offset at its usual 0 V, was 'No signal: lockin.offset was 0 V, so the lock-in's own
    output drove nothing'. Its sine out's amplitude is its output; an offset or an AUX output never is."""
    from labharness.analysis import dark, sine_out
    gate, card = _sr860()
    assert [p.name for p in card.drives if sine_out(p)] == ["amplitude"]
    assert dark(gate, [{"key": "smu.V"}], {"lockin.amplitude": 0.1}, {"lockin": {"amplitude": 0.1, "offset": 0.0}},
                None, ["lockin.X"]) == []
    assert dark(gate, [{"key": "smu.V"}], {}, {"lockin": {"amplitude": 0.0, "offset": 0.0}}, None,
                ["lockin.X"]) == ["lockin.amplitude was 0 V, so the lock-in's own output drove nothing"]
    from types import SimpleNamespace as P
    assert sine_out(P(name="amplitude", label="Output amplitude", unit="V"))   # an MFLI's
    assert not any(sine_out(P(name=n, label=lab, unit="V")) for n, lab in (
        ("aux_out1", "AUX output 1"), ("offset", "Sine out DC offset"), ("dc", "DC level"), ("bias", "Bias")))


@pytest.mark.parametrize("key, others, spread", [
    ("hall.sigma_xy", ["B", "hall.T"], False), ("sigma_xx", ["B"], False), ("sigma", ["B"], False),
    ("V_noise", ["f"], False), ("noise.psd_noise", ["f"], False), ("noise", ["f"], False),
    ("amp.noise_temp", ["temp"], False),
    ("sigma_x", ["x"], True), ("lockin.X_noise", ["lockin.X"], True), ("R_sigma", ["R"], True),
    ("q_vs_n.q_loaded_err", [], True), ("R_err", [], True), ("err_R", [], True), ("T_std", [], True),
    ("unc", [], True), ("R_stderr", [], True)])
def test_a_column_is_an_uncertainty_only_where_its_name_says_so(key, others, spread):
    """Review: 'sigma' and 'noise' marked every such column an uncertainty, so a Hall conductivity σ_xy (or a noise
    thermometer's V_noise) headed nothing and was left out of its own assessment. An error column is one by its name;
    a sigma or a noise only beside the column it is of."""
    from labharness.analysis import spread_column
    assert spread_column(key, others + [key]) == spread


def test_a_hall_conductivity_leads_its_assessment_and_heads_its_report():
    """Review: an import of σ_xy against B beside a steady thermometer read 'hall.T does not depend on B: 1.59989 ±
    0.00015 K ... no problems found', and its key numbers were none."""
    np = needs_numpy()
    from labharness.analysis import analyze_run
    from labharness.reports.collect import results_tables
    rng = np.random.default_rng(1)
    rows = [{"B": float(b), "hall.sigma_xy": float(3.9 * b + rng.normal(0, 0.01)),
             "hall.T": float(1.6 + rng.normal(0, 0.001)), "hall.T_noise": float(0.001 + rng.normal(0, 1e-5))}
            for b in np.linspace(0, 2, 41)]
    measures = [{"key": k, "unit": u, "kind": "scalar"} for k, u in (("hall.sigma_xy", "S"), ("hall.T", "K"),
                                                                      ("hall.T_noise", "K"))]
    columns = {"axes": [{"key": "B", "unit": "T", "kind": "imported"}], "measures": measures}
    a = analyze_run(rows, columns["axes"], measures, {"status": "done", "imported": True})
    assert a["assessment"].startswith("hall.sigma_xy is linear in B"), a["assessment"]
    heads = run_headlines(results_tables(a, columns, True))
    assert heads and heads[0][2] == "hall.sigma_xy", heads
    assert all(q != "hall.T_noise" for *_, q, _ in heads), heads   # the thermometer's noise, beside it, is none


def test_the_runs_table_gives_the_key_result_the_one_rule_gives():
    """Review: report.pdf's runs table chose its 'Key result' by its own rule, and gave a run flagged bad, or one
    whose issues question its peak, '1.50006 ± 0.00004 V' that every other chooser and the device index left out."""
    from labharness.reports import kinds
    from labharness.reports.model import RunPart
    from labharness.reports.pdf import _key_result, key_numbers
    said_ = "lockin.X has a peak at 1.50006 ± 0.00004 V."
    for flag, issues in (("bad", []), ("check", []), ("", ["settle 0 s is under 5 × lockin.tc: every reading lags"]),
                         ("", ["lockin.X: the peak reaches the edge of the sweep"])):
        run = RunPart("r1", "gate_sweep", "done", "", "", "41 of 41", "agent", results=[GOOD], used=["lockin", "smu"],
                      issues=issues, assessment=said_, flag=flag)
        d = kinds.Digest("r1", "gate_sweep", "done", "2026-12-23T10:00:00", "", "41 of 41", "agent", "", None, "P",
                         None, "", said_, "", issues=issues, tables=[GOOD], flag=flag, used=["lockin", "smu"])
        assert key_numbers([run]) == [] and _key_result(run) == d.key_result(), (_key_result(run), d.key_result())
        assert not _key_result(run).startswith("center"), _key_result(run)
        assert _key_result(run).startswith("flagged %s: " % flag) == bool(flag), _key_result(run)
    run = RunPart("r1", "gate_sweep", "done", "", "", "41 of 41", "agent", results=[GOOD], used=["lockin", "smu"])
    assert _key_result(run) == "center 1.50006 ± 0.00004 V"


def _digest(run_id, plan, device, analysis, started, flag="", columns=None):
    """A run's digest as kinds.digest makes it from its analysis (its results, and its tables as reports show them)."""
    from labharness.reports import kinds
    from labharness.reports.collect import results_tables
    results = [{"y": s.get("y"), "group": s.get("group"), "name": r["name"], "value": r.get("value"),
                "num": r.get("num"), "err": r.get("err"), "unit": r.get("unit", "")}
               for s in analysis["series"] for r in s.get("results") or []]
    return kinds.Digest(run_id, plan, "done", started, "", "11", "agent", "", "p1", "P", "d1", device,
                        analysis.get("assessment", ""), "", results=results, flag=flag,
                        tables=results_tables(analysis, columns or {}, bool(columns)))


def _res(name, num, err, unit):
    return {"name": name, "value": "", "num": num, "err": err, "unit": unit}


def test_the_master_and_device_reports_compare_and_follow_only_what_may_head_one():
    """Review (F044, F077, F109 in the master report's Devices compared and the device report's Trends): they took
    every result: Priya's read-back '0 T', the error column's 'slope -7.1 ± 1.6', a run flagged bad."""
    from labharness.reports import kinds
    imported = {"axes": [{"key": "p_vna_dbm", "unit": "", "kind": "imported"}], "measures": []}
    ds = []
    for k, day in enumerate(("2026-12-21T09:00:00", "2026-12-22T09:00:00")):
        ds += [_digest("f%d" % k, "res4G_field_check", "Res4G-A", {"series": [
                   {"x": "magnet.B", "y": "magnet.B_actual", "kind": "tracking",
                    "results": [_res("largest difference from the set value", 0.0, None, "T")]}]}, day),
               _digest("q%d" % k, "res4G_Q_vs_n", "Res4G-A", {"series": [
                   {"x": "p_vna_dbm", "y": "q_vs_n.q_loaded_err", "kind": "linear",
                    "results": [_res("slope", -7.1 + k, 1.6, "")]},
                   {"x": "p_vna_dbm", "y": "q_vs_n.q_loaded", "kind": "linear",
                    "results": [_res("slope", 4.0 + k, 0.3, "")]}]}, day, columns=imported),
               _digest("p%d" % k, "res4G_power_sweep", "Res4G-A", {"series": [
                   {"x": "vna.power", "y": "vna.s21", "kind": "dip",
                    "results": [_res("center", 4.0e9 + 1e3 * k, 7e3, "Hz")]}]}, day, flag="bad")]
    table = kinds._devices_compared([{"name": "Res4G-A", "material": "Nb"}], ds).tables[0]
    assert table.header[4:] == ["q_vs_n.q_loaded slope"], table.header   # what was measured, whatever the plan
    assert table.rows[0][4:] == ["5.0 ± 0.3"], table.rows
    charts, lines = kinds._trends(ds)
    assert [c.title for c in charts] == ["res4G_Q_vs_n: q_vs_n.q_loaded slope"], [c.title for c in charts]
    assert all("_err" not in line and "B_actual" not in line and "s21" not in line for line in lines), lines


def test_a_fit_accepted_as_the_runs_result_heads_with_what_it_warns_of():
    """Review (F038 through F019/F036): an exp_irf kept with 'the model misses part of the shape' and accepted as the
    run's result headed report.pdf, the scan report, the indexes and the digest as '23.6 ± 0.3 ps tau', no warning."""
    from labharness import fitting
    from labharness.agent.runtime import LabRuntime
    from labharness.reports.collect import kept_table, results_tables
    f = {"name": "avg_exp_irf", "model": "exp_irf", "params": ["y0", "A", "tau", "t0", "irf"],
         "values": [0.0, 5.0, 2.36e-11, 0.0, 8e-13], "errors": [1e-3, 0.05, 3e-13, 1e-14, 2e-14],
         "units": ["V", "V", "s", "s", "s"], "held": [], "derived": [],
         "warnings": ["the residuals run in long stretches above and below zero (runs test z = -6.2): the model "
                      "misses part of the shape"], "n": 124, "stored": "2026-12-23T10:18:00", "by": "agent",
         "spec": {"x": "delay", "y": "pp.x_scan1"}}
    series = dict(LabRuntime._fit_as_series(f, fitting), accepted={"by": "agent", "model": "exp_irf"})
    kept = kept_table(f)
    kept.excluded = "the run's accepted result, among its results"   # as the reports mark it
    heads = run_headlines(results_tables({"series": [series], "accepted_fit": {"name": "avg_exp_irf"}}) + [kept])
    assert heads[0][0] == "23.6 ± 0.3 ps", heads
    assert heads[0][1] == "tau (the fit warns: the model misses part of the shape)", heads


def test_a_result_is_questioned_by_the_reading_it_is_of_whatever_it_is_called():
    """Review: questioned was keyed on the label a headline shows, so a reading its chain names R_xx, and a kept fit
    ('kept fit “peak_fit”'), were never questioned: a lagging run headed with R_xx, or with a kept fit of the lagging
    lockin.X whose automatic centre was left out."""
    from labharness.reports.collect import kept_table
    lags = ["settle 0 s is under 5 × lockin.tc: every reading lags the step before it"]
    chained = Table(Q, [["center", "1.50006 ± 0.00004 V"]], "R_xx vs smu.V (peak)", key="lockin.X")
    for issues in (lags, ["lockin.X: the peak reaches the edge of the sweep"],
                   ["R_xx: the peak reaches the edge of the sweep"]):
        assert run_headlines([chained], issues=issues, used=["lockin", "smu"]) == [], issues
    f = {"name": "peak_fit", "model": "lorentzian", "params": ["x0", "fwhm", "A", "c"],
         "values": [1.5, 1.6, 1e-6, 0.0], "errors": [3e-5, 1.5e-4, 1e-9, 1e-10], "units": ["V", "V", "V", "V"],
         "held": [], "derived": [], "warnings": [], "n": 141, "stored": "2026-12-23T10:18:00", "by": "agent",
         "spec": {"x": "smu.V", "y": "lockin.X"}}
    assert run_headlines([GOOD, kept_table(f)], issues=lags, used=["lockin", "smu"]) == []
    assert run_headlines([GOOD, kept_table(f)], issues=["counter.rate: a possible dip"], used=["lockin", "smu"])


def test_a_kept_fit_too_wide_for_its_tile_is_shortened_never_dropped():
    """Review: a key number too wide for the line was skipped, the next drawn instead: a kept fit's mobility with its
    two warnings measured 585 pt of 510, and report.pdf's tiles showed the automatic centre alone."""
    from labharness.reports.pdf import Flow
    items = [("5590 ± 70 cm²/(V·s)", "mobility (the fit warns: the data can't tell them apart; the model misses part "
                                     "of the shape), kept fit “graphene_2T”"),
             ("1.49997 ± 0.00003 V", "center, lockin.X")]
    flow = Flow("t")
    drawn = []
    real = flow.c.text
    flow.c.text = lambda x, y, s, *a, **k: drawn.append(s) or real(x, y, s, *a, **k)
    flow.metrics(items)
    assert drawn[0] == "5590 ± 70 cm²/(V·s)" and drawn[1].startswith("mobility (the fit warns: "), drawn


def test_a_stopped_run_analysed_before_says_preliminary_first_in_its_scan_report():
    """Review: a stopped run analysed by Kelvin before 0.3.61 had no 'Stopped ...: preliminary' in its assessment,
    and its scan report said so nowhere but 'aborted: stop requested' in its subtitle."""
    from labharness.reports import kinds
    from labharness.reports.model import RunPart
    part = RunPart("r1", "MR_T8K", "aborted", "Dec 23 2026, 10:00", "", "47 of 122", "agent", reason="stop requested",
                   assessment="lockin.X falls exponentially with magnet.B toward 24.676 Ω.")
    part.preliminary = "stopped after 47 of 122: preliminary"
    d = kinds.Digest("r1", "MR_T8K", "aborted", "2026-12-23T10:00:00", "", "47 of 122", "agent", "stop requested",
                     None, "P", None, "", part.assessment, "")
    result = kinds.scan_document(part, d, [], "lab", True).sections[0]
    assert result.paras[0] == "Stopped after 47 of 122: preliminary.", result.paras
    part.assessment = "Stopped on request at magnet.B = -250 mT (47 of 122 points): preliminary. lockin.X rises."
    part.preliminary = "Stopped on request at magnet.B = -250 mT (47 of 122 points): preliminary"
    assert kinds.scan_document(part, d, [], "lab", True).sections[0].paras == [part.assessment]


def test_an_accepted_fit_run_model_that_fails_is_never_kept(rt, tmp_path):
    """Review: analyze_run with accept and no kept fit asked fit_run to keep even a failed fit (keep: true), so
    'nothing kept as the run's result: the fit failed' came with 'Kept fit “exp_irf result” (failed)' in its report."""
    from labharness import fitting
    rng = random.Random(5)
    path = tmp_path / "noise.csv"
    path.write_text("delay,x_scan1\n" + "\n".join("%g,%.6f" % (k - 5.0, rng.gauss(0, 1)) for k in range(80)) + "\n",
                    encoding="utf-8")
    run_id = re.search(r"as run (\S+):", rt.import_data(str(path))).group(1)
    reply = rt.analyze(run_id, model="exp_irf", accept=True)
    assert "nothing kept as the run's result" in reply, reply
    assert [f.get("name") for f in fitting.stored(rt._run_dir(run_id))] == [], reply
