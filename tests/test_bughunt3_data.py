"""Run data, analysis, fits and reports: the third bug hunt's findings (2026-12-21), each checked against an answer
worked out apart from the code under test (the same points counted from their first x, an analytic covariance, the
true elapsed time)."""
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

from labharness import analysis, fitting, imports  # noqa: E402


def slope_error(x, y):
    """A straight line's slope error by hand, x counted from its mean."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    sxx = ((x - x.mean()) ** 2).sum()
    b = ((x - x.mean()) * (y - y.mean())).sum() / sxx
    r = y - y.mean() - b * (x - x.mean())
    return math.sqrt((r @ r) / (x.size - 2) / sxx)


# ------------------------------------------------------------------ fits: x far from 0 for its span

@pytest.mark.parametrize("offset,span", [(5e9, 1e3), (1.7e9, 600.0), (1.7e9, 150.0)])
def test_a_lines_errors_do_not_depend_on_where_x_starts(offset, span):
    """A 1 kHz scan at 5 GHz in Hz, minutes of Unix time: the covariance as pinv(JᵀJ) dropped the direction the data
    fix least, so the slope read "± 0.000000000" (6e-15 for 2e-7), and nothing said the fit was no result."""
    rng = np.random.default_rng(7)
    x = offset + np.linspace(0, span, 200)
    y = 2.0 + 1e-4 * (x - offset) + rng.normal(0, 1e-3, x.size)
    r = fitting.fit(fitting.MODELS["linear"](), x, y)
    assert r["failed"] is None, r["failed"]
    assert r["params"][1]["error"] == pytest.approx(slope_error(x, y), rel=0.05)


def test_a_fit_too_close_to_tell_never_reports_a_small_error():
    """A minute of Unix time is past what a numerical Jacobian resolves: failed, as it was, with an error no smaller
    than the truth (it was ± 2e-14 for 4e-6 where it wasn't failed)."""
    rng = np.random.default_rng(7)
    x = 1.7e9 + np.linspace(0, 60.0, 200)
    y = 2.0 + 1e-4 * (x - 1.7e9) + rng.normal(0, 1e-3, x.size)
    r = fitting.fit(fitting.MODELS["linear"](), x, y)
    err = r["params"][1]["error"]
    assert r["failed"] or err == pytest.approx(slope_error(x, y), rel=0.1)
    assert err is None or err > 0.5 * slope_error(x, y)


def test_lorentzian_errors_at_an_optical_frequency_in_hz():
    """x0 at 384 THz in Hz: its finite-difference step, 1.5e-8 of 3.84e14, was 5.8 MHz, as wide as the 6 MHz line,
    so the errors came out up to twice the covariance's worked out by hand."""
    rng = np.random.default_rng(2)
    x0, w = 3.84e14, 6e6
    u = np.linspace(-30e6, 30e6, 201)
    y = 1 - 0.5 / (1 + (u / (w / 2)) ** 2) + rng.normal(0, 0.01, u.size)
    r = fitting.fit(fitting.MODELS["lorentzian"](), x0 + u, y, x_unit="Hz")
    p = {q["name"]: q["value"] for q in r["params"]}
    c, width, a = p["x0"] - x0, p["fwhm"], p["A"]
    d = (u - c) / (width / 2)
    lor = 1 / (1 + d * d)
    jac = np.column_stack([np.ones_like(u), lor, a * lor * lor * 2 * d / (width / 2), a * lor * lor * 2 * d * d / width])
    res = y - (p["y0"] + a * lor)
    want = np.sqrt(np.diag(np.linalg.inv(jac.T @ jac) * (res @ res) / (u.size - 4)))
    assert r["failed"] is None
    assert [q["error"] for q in r["params"]] == pytest.approx(list(want), rel=0.02)


# ------------------------------------------------------------------ fits: an IRF fit of a trace without signal

@pytest.mark.parametrize("model", ["exp_irf", "biexp_irf"])
def test_an_irf_fit_of_dark_counts_is_no_result_not_a_crash(model):
    """Dark counts only (the laser blocked): tau went to its bound 0, _with_irf floored it at 1e-300, squared it to 0
    and divided: a bare ZeroDivisionError out of fit (8 seeds in 20 for exp_irf, 18 for biexp_irf), which fit_run
    didn't catch and the Analysis pane showed as "division by zero"."""
    t = np.linspace(-200e-12, 1800e-12, 400)
    for seed in range(20):
        y = np.random.default_rng(seed).poisson(20, t.size).astype(float)
        r = fitting.fit(fitting.MODELS[model](), t, y, x_unit="s", y_unit="counts")
        assert r["failed"] or r["p_flat"] > fitting.SIGNIFICANT, (seed, r["failed"], r.get("p_flat"))


def test_a_models_arithmetic_error_is_a_fit_error(monkeypatch):
    """What a model's own Python arithmetic raises past float's range is a FitError, which fit_run and the Analysis
    pane say in words, never a bare exception."""
    model = fitting.MODELS["exponential"]()
    monkeypatch.setattr(model, "f", lambda x, p: 1.0 / (float(p["tau"]) * 0.0))
    with pytest.raises(fitting.FitError, match="can't be worked out"):
        fitting.fit(model, np.arange(10.0), np.ones(10))


# ------------------------------------------------------------------ imports: dates and times

def test_a_date_column_beside_a_time_column_is_one_time_axis(tmp_path):
    """A logger's date and time in two columns: x was the date alone (0 for every point of a day) and the clock a
    column of values; read month first, 01-03-26 then 02-03-26 jumped from Jan 3 to Feb 3 (2678400 s)."""
    p = tmp_path / "log.csv"
    rows = ["Date,Time,T (K)"] + ["%s,%s,%g" % (d, t, 0.01 + 0.001 * i) for i, (d, t) in enumerate(
        [("01-03-26", "23:59:00"), ("01-03-26", "23:59:30"), ("02-03-26", "00:00:00"), ("02-03-26", "00:00:30")])]
    p.write_text("\n".join(rows) + "\n")
    t = imports.read(p)
    assert (t.x_key, t.x_unit, t.x) == ("time", "s", [0.0, 30.0, 60.0, 90.0])   # named for its clock (2026-12-22)
    assert list(t.columns) == ["log.temperature"]
    assert any(n.startswith("log.csv: date and time, as seconds from 2026-03-01 23:59:00; read day first")
               for n in t.notes), t.notes   # and how its dates were read (0.3.63)
    blue = tmp_path / "CH6 T 26-03-15.log"   # Bluefors: no header, the date day first with a two-digit year
    blue.write_text("".join(" 15-03-26,00:0%d:05,%g\n" % (i, 0.012 - 1e-5 * i) for i in range(4)))
    t = imports.read(blue)
    assert t.x == [0.0, 60.0, 120.0, 180.0] and len(t.columns) == 1


def test_a_row_with_no_clock_beside_its_date_has_no_time(tmp_path):
    """Joined, a row whose clock cell was empty became its date alone, midnight: 10 680 s before the log began."""
    p = tmp_path / "log.csv"
    p.write_text("Date,Time,T (K)\n2026-10-25,02:58:00,0.01\n2026-10-25,,0.02\n2026-10-25,02:59:00,0.03\n")
    t = imports.read(p)
    assert t.x_key == "time" and all(x is None or x >= 0 for x in t.x) and 60.0 in t.x
    assert -10680.0 not in t.x


def test_an_ambiguous_date_is_read_in_the_order_the_log_runs_on():
    """Neither a 13th day nor a 13th month: month first, as before, unless day first moves on a day where month first
    jumps a month."""
    assert imports.seconds_of(["01-03-26 23:59:00", "02-03-26 00:00:00"])[0] == [0.0, 60.0]   # day first
    assert imports.seconds_of(["03/01/26 23:59:00", "03/02/26 00:00:00"])[0] == [0.0, 60.0]   # month first
    secs, start, _ = imports.seconds_of(["03/01/2026", "03/01/2026"])
    assert secs == [0.0, 0.0] and start.month == 3                                           # nothing tells


def test_utc_offsets_in_iso_times_are_kept():
    """ISO 8601 times with their offsets: matched and thrown away, so the hour repeated as daylight saving ends ran
    time backwards (-3480 s), and one instant written in two zones read an hour apart."""
    fall = ["2026-10-25T02:58:00+02:00", "2026-10-25T02:59:00+02:00", "2026-10-25T02:00:00+01:00",
            "2026-10-25T02:01:00+01:00"]
    secs, start, _ = imports.seconds_of(fall)
    assert secs == [0.0, 60.0, 120.0, 180.0] and str(start) == "2026-10-25 02:58:00"   # the first's own offset
    assert imports.seconds_of(["2026-03-29T01:59:00+01:00", "2026-03-29T03:00:00+02:00"])[0] == [0.0, 60.0]
    assert imports.seconds_of(["2026-01-01T00:00:00Z", "2026-01-01T01:00:00+01:00"])[0] == [0.0, 0.0]
    assert imports.seconds_of(["2026-01-01 10:00:00", "2026-01-01 10:00:30"])[0] == [0.0, 30.0]   # none: as written


# ------------------------------------------------------------------ imports: a TDMS channel named with its unit

class Channel:
    """What _table reads of an npTDMS channel."""

    def __init__(self, name, data, properties=None):
        self.name, self._data, self.properties = name, np.asarray(data), properties or {}
        self.dtype = self._data.dtype

    def __len__(self):
        return len(self._data)

    def __getitem__(self, k):
        return self._data[k]


def test_a_tdms_channel_named_with_its_unit_is_still_the_time_axis():
    """LabVIEW's "Time (s)" (no unit_string): x was looked for as time_s, while the table keys it time, so the first
    channel, Voltage, became x."""
    from labharness.importers import tdms
    chans = [Channel("Voltage (V)", np.linspace(0, 1, 5) ** 2), Channel("Time (s)", np.arange(5) * 0.1)]
    t = tdms._table(Path("x.tdms"), [("Group", chans)], np)
    assert (t.x_key, t.x_unit, t.x) == ("time", "s", pytest.approx([0.0, 0.1, 0.2, 0.3, 0.4]))
    assert t.columns["x.voltage"][0] == "V"
    chans = [Channel("V", np.ones(3), {"unit_string": "V"}), Channel("Time (s)", np.arange(3.0), {"unit_string": "s"})]
    assert tdms._table(Path("y.tdms"), [("Group", chans)], np).x_key == "time_s"   # its unit said twice


# ------------------------------------------------------------------ analysis: a trace with no data

@pytest.mark.parametrize("value", [[], None])
def test_a_trace_with_no_data_at_any_point_is_not_no_problems_found(value):
    """docs/data.md: a reading with no numbers is never "no problems found". A scalar one said so; a trace empty or
    missing at every point (a VNA that returned nothing) read "All 4 points recorded; no problems found."."""
    rows = [{"i": i, "t": i, "smu.V": i, "vna.S21": value} for i in range(4)]
    r = analysis.analyze_run(rows, [{"key": "smu.V", "unit": "V"}],
                             [{"key": "vna.S21", "unit": "dB", "kind": "trace", "x_unit": "Hz"}],
                             {"points": 4, "planned_points": 4})
    assert r["issues"] == ["vna.S21: no data in its trace at any of its 4 points"]
    assert "no problems found" not in r["assessment"]


def test_traces_too_short_to_analyse_say_so():
    rows = [{"i": i, "t": i, "smu.V": i, "vna.S21": [1.0, 2.0, 3.0, 2.0, 1.0]} for i in range(4)]
    r = analysis.analyze_run(rows, [{"key": "smu.V", "unit": "V"}],
                             [{"key": "vna.S21", "unit": "dB", "kind": "trace", "x_unit": "Hz"}],
                             {"points": 4, "planned_points": 4})
    assert "too short" in r["assessment"] and "no problems found" not in r["assessment"]


# ------------------------------------------------------------------ reports: text the PDF's fonts can't show

def test_a_pdf_report_says_when_its_fonts_cant_show_some_text(tmp_path):
    """A plan named in Chinese: the PDF's standard fonts (cp1252) print each such character as "?", silently, while
    the PowerPoint keeps them. Now the PDF says so on its first page, and the report's answer names them."""
    from simlab import build_virtual_lab, demo_envelope
    from labharness.agent.approval import WebApprover
    from labharness.agent.runtime import LabRuntime
    from labharness.reports import pdf
    from test_reports import pdf_strings
    lab = build_virtual_lab(seed=1)
    rt = LabRuntime(lab, WebApprover(timeout=5), tmp_path / "data", demo_envelope(lab))
    for name in ("测量 stage", "stage"):
        rt.run('plan: "%s"\nsweep: {stage.position: {from: 0, to: 3, step: 1}}\nmeasure: [lockin.X]\n' % name)
    ids = rt.pick_runs(last=2)
    out = rt.make_report([r for r in ids if "测量" in r], title="Bericht Ω", fmt="pdf")
    assert "its fonts can't show 测量, printed as ?" in out, out
    text = " ".join(pdf_strings(rt.report_path(out.split()[1])))
    assert "characters the PDF's fonts can't show" in text
    plain = rt.make_report([r for r in ids if "测量" not in r], title="Bericht Ω µ ±", fmt="pdf")   # these it shows
    assert "can't show" not in plain
    assert "can't show" not in " ".join(pdf_strings(rt.report_path(plain.split()[1])))
    assert pdf.unshown(pdf.Report("Привет 🧪", "", "", "", True)) == "Привет🧪"


# ------------------------------------------------------------------ the record: two Kelvins writing one record

WRITER = r'''
import sys
from labharness.eventlog import EventLog
log = EventLog(sys.argv[1])
for i in range(int(sys.argv[3])):
    log.write("note", who=sys.argv[2], i=i, pad="x" * 200)
log.settle(10)
'''


def test_two_processes_appending_to_one_record_lose_nothing(tmp_path):
    """Two Kelvins on one data folder (a lab server) writing events.jsonl at once: on Windows an append is a seek to
    the end and a write, so they wrote over each other: lines lost or glued into one, and Verify found ~40 breaks of
    the chain in 1000 lines, which it calls tampering."""
    import os
    import labharness
    from labharness.eventlog import verify_chain
    path, script = tmp_path / "events.jsonl", tmp_path / "w.py"
    script.write_text(WRITER)
    env = dict(os.environ, PYTHONPATH=str(Path(labharness.__file__).parents[1]))
    procs = [subprocess.Popen([sys.executable, str(script), str(path), who, "500"], env=env) for who in "AB"]
    assert [p.wait(timeout=120) for p in procs] == [0, 0]
    lines = [json.loads(x) for x in path.read_bytes().splitlines() if x.strip()]
    assert sorted((e["who"], e["i"]) for e in lines) == [(w, i) for w in "AB" for i in range(500)]
    assert verify_chain(path)["breaks"] == []


# ------------------------------------------------------------------ imports: review of the dates and TDMS fixes

DAY = 86400.0


def test_a_us_log_of_one_row_a_month_stays_month_first(tmp_path):
    """A helium level written once a month, US style (01/01/26, 02/01/26...): day first moved less, four days in
    January, so it was read day first and nothing said so. Month first unless the file says otherwise (a 13 where the
    month would be) or its clock does (a minute apart across midnight day first, a month month first); the notes say
    when the order is a guess."""
    p = tmp_path / "he.csv"
    p.write_text("Date,He level (%)\n01/01/26,80\n02/01/26,71\n03/01/26,62\n04/01/26,55\n")
    t = imports.read(p)
    assert t.x == [0.0, 31 * DAY, 59 * DAY, 90 * DAY]
    assert any(n.startswith("he.csv: date, as seconds from 2026-01-01 00:00:00; read month first (MM/DD), a guess: "
                            "nothing in the file tells day from month") for n in t.notes), t.notes
    assert imports.seconds_of(["01/01/26 09:00", "02/01/26 09:00"])[0] == [0.0, 31 * DAY]   # a day apart: no word
    clocked = tmp_path / "clocked.csv"   # its clock says: a minute on, day first
    clocked.write_text("Date,T (K)\n01-03-26 23:59:00,4.2\n02-03-26 00:00:00,4.3\n")
    t = imports.read(clocked)
    assert t.x == [0.0, 60.0] and not any("guess" in n for n in t.notes), t.notes
    told = tmp_path / "told.csv"   # a 25th: day first, the file says so
    told.write_text("Date,V\n25/01/26,1\n26/01/26,2\n")
    t = imports.read(told)
    assert t.x == [0.0, DAY] and not any("guess" in n for n in t.notes), t.notes


def test_a_lock_ins_x_named_with_its_unit_is_no_x_axis():
    """Waveforms "X (V)" and "Y (V)": keyed x and y with the units taken off their names, the lock-in's X became x and
    the waveforms' own time was dropped. A unit in a channel's name counts only for time ("Time (s)"), never for X,
    nor for "T (K)", a temperature."""
    from labharness.importers import tdms
    wave = {"wf_increment": 0.5, "wf_start_offset": 0.0}
    chans = [Channel("X (V)", np.arange(4.0) * 1e-3, dict(wave)), Channel("Y (V)", np.full(4, 1e-4), dict(wave))]
    t = tdms._table(Path("lockin.tdms"), [("Group", chans)], np)
    assert (t.x_key, t.x_unit, t.x) == ("time", "s", [0.0, 0.5, 1.0, 1.5])
    assert sorted(t.columns) == ["lockin.x", "lockin.y"] and t.columns["lockin.x"][0] == "V"
    chans = [Channel("Field (T)", np.linspace(0, 1, 3)), Channel("T (K)", np.full(3, 4.2))]
    assert tdms._table(Path("f.tdms"), [("Group", chans)], np).x_key == "field"
    chans = [Channel("R", np.ones(3)), Channel("X", np.arange(3.0), {"unit_string": "V"})]   # named X: the axis
    assert tdms._table(Path("s.tdms"), [("Group", chans)], np).x_key == "x"


def test_a_date_beside_an_elapsed_time_past_a_day_is_not_one_time(tmp_path):
    """Date,Elapsed with 24:00:00 and 36:00:00 on the second day: joined as one time, the elapsed time was counted on
    top of the date (172800 s) and its column was gone. A clock joins its date only as a time of day (under 24 h, or
    1 to 12 with AM/PM) that never runs back within a day."""
    p = tmp_path / "el.csv"
    p.write_text("Date,Elapsed,V (V)\n2026-03-15,00:00:00,1\n2026-03-15,12:00:00,2\n2026-03-16,24:00:00,3\n"
                 "2026-03-16,36:00:00,4\n")
    t = imports.read(p)
    assert (t.x_key, t.x) == ("date", [0.0, 0.0, DAY, DAY])
    assert t.columns["el.elapsed"] == ("s", [0.0, 43200.0, 86400.0, 129600.0])
    spans = tmp_path / "spans.csv"   # each row's duration, not a clock: back within a day
    spans.write_text("Date,Duration,V (V)\n2026-03-15,05:00:00,1\n2026-03-15,02:30:00,2\n2026-03-15,04:10:00,3\n")
    t = imports.read(spans)
    assert t.x == [0.0, 0.0, 0.0] and "spans.duration" in t.columns
    ampm = tmp_path / "ampm.csv"   # a 12-hour clock is one
    ampm.write_text("Date,Time,V (V)\n2026-03-15,11:59:30 PM,1\n2026-03-16,12:00:30 AM,2\n")
    t = imports.read(ampm)
    assert t.x == [0.0, 60.0] and list(t.columns) == ["ampm.v"]
