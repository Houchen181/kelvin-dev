"""Data II (0.3.63): time, imports and computations that are right by construction.

Class tests first (a time plan's clock, dates on import, folder imports, compute's where, units through expressions
into fits, fits of given values, exports), each over the ways in; then journeys from round 4 (Lucas, Ngozi, Haines,
Aisha, Tomás) and a regression test per finding, its docstring naming the persona."""
import math
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("h5py")

from labharness import ScriptedApprover, datatools, expr, imports, rundata, units  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402


@pytest.fixture
def rt(tmp_path):
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")


def ran(rt, plan):
    out = rt.run(plan)
    m = re.search(r"run (\S+) (done|aborted)", out)
    assert m, out
    return m.group(1), out


def rows_of(rt, run):
    return rundata.load(rt._run_dir(run)).rows


def imported(rt, path, **kw):
    out = rt.import_data(str(path), **kw)
    assert out.startswith("imported "), out
    return re.search(r" as run (\S+): ", out).group(1), out


# ------------------------------------------------------------------ class: a time plan keeps to its clock (F004, F024)

@pytest.mark.parametrize("every,integration", [(0.02, 0.02), (0.02, 0.05), (0.1, 0.01), (0.5, 0.3), (0.05, 0.12)])
def test_a_time_plans_points_come_every_period_and_its_column_is_when_each_was_read(rt, every, integration):
    """The owner's decision: `every` is the period between points, never a rest after each reading, and the time
    column records the real elapsed time (Lucas: a 60 s trace every 0.02 s with 0.02 s readings took 120 s while its
    column said 60 s)."""
    length = 40 * every
    run, out = ran(rt, "plan: tt\nsetup: {counter.integration: %g}\ntime: {every: %g, for: %g}\nmeasure: [counter.rate]"
                   % (integration, every, length))
    rows = rows_of(rt, run)
    t = np.array([r["t"] for r in rows])
    time_ = np.array([r["time"] for r in rows])
    assert time_[0] == 0.0
    assert np.allclose(time_, t - t[0], atol=1e-6), "time is when each point was read, as t is"
    period = max(every, integration)
    assert np.median(np.diff(t)) == pytest.approx(period, rel=0.05)
    meta = rundata.load(rt._run_dir(run), with_rows=False).meta
    kept = meta["time_plan"]
    assert kept["every_s"] == every and kept["period_s"] == pytest.approx(period, rel=0.05)
    late = integration > every * 1.05
    assert (kept["late"] > 0) == late, kept
    said = [w for w in meta.get("warnings") or [] if "could not keep its period" in w]
    assert bool(said) == late, meta.get("warnings")
    if not late:   # it lasts what the plan said, never every + a reading's time a point
        assert meta["duration_s"] == pytest.approx(length, rel=0.05, abs=2 * every)


def test_a_time_series_inside_a_sweep_starts_its_clock_again_at_each_value(rt):
    """A loop outside a time series: each series' time runs from its own first reading."""
    run, _ = ran(rt, "plan: tt2\nsweep:\n  smu.V: {values: [0, 0.1]}\nsetup: {smu.output: on}\n"
                     "time: {every: 0.5, points: 4}\nmeasure: [smu.I]\nafter: {smu.V: 0}")
    rows = rows_of(rt, run)
    for v in (0.0, 0.1):
        mine = [r for r in rows if r["smu.V"] == pytest.approx(v)]
        assert [round(r["time"], 6) for r in mine] == pytest.approx([0.0, 0.5, 1.0, 1.5], abs=1e-6)


def test_f004_f005_f024_lucas_time_trace_at_2_psat_keeps_its_clock_and_its_tau_is_the_real_one(rt):
    """Lucas (F004, F005, F024): at 2 Psat a 60 s trace with 0.02 s bins ran 120 s, its time column said 60 s, and the
    automatic τ came out 7.5 s against fit_run's 15.0 s on the real time t. Now the trace lasts its 60 s and the
    automatic τ is the one fitted against t."""
    for k, v in (("emission", "on"), ("shutter", "open"), ("power", 4.03)):
        assert "approved" in rt.set("laser", k, v)
    run, out = ran(rt, "plan: timetrace_2Psat\nsetup: {counter.integration: 0.1}\ntime: {every: 0.1, for: 60}\n"
                       "measure: [counter.rate, laser.P_detected, tc.T_sample]\n")
    assert "601 points, 60 s" in out, out
    # the automatic τ, as the assessment or the run's series line gives it: since 0.3.63's analysis a held read-back
    # still settling as the run starts never leads, and its relaxation is said in its row ("time constant τ 15.04 ±")
    auto = float(re.search(r"τ =? ?([\d.]+) ±", out).group(1))
    _, fitted = datatools.fit_run(rt, run, "exponential", x="t", y="tc.T_sample", keep=False)
    real = float(re.search(r"tau = ([\d.]+) ±", fitted).group(1))
    assert auto == pytest.approx(real, rel=0.02) and real == pytest.approx(15.0, rel=0.05)


def test_a_time_plans_card_counts_each_point_as_the_longer_of_its_period_and_its_readings(rt):
    """The estimate follows the clock: readings inside the period are no extra time; longer ones set the pace."""
    from labharness.forecast import Forecast
    for every, integration in ((0.1, 0.02), (0.02, 0.1)):
        text = "plan: e\nsetup: {counter.integration: %g}\ntime: {every: %g, points: 41}\nmeasure: [counter.rate]" % (
            integration, every)
        estimate = Forecast(rt.engine).plan(rt._plan(text)).seconds
        run, _ = ran(rt, text)
        took = rundata.load(rt._run_dir(run), with_rows=False).meta["duration_s"]
        assert took == pytest.approx(40 * max(every, integration), rel=0.1)
        assert estimate == pytest.approx(took, rel=0.25), (every, integration, estimate, took)


def test_f228_tomas_a_ramps_turnaround_is_recorded_once(rt):
    """Tomás (F228): a field ramp there and back recorded its turnaround twice at one time, so the run had more points
    than planned (922/920). The next leg takes the point the leg before took that instant as its first."""
    run, out = ran(rt, "plan: mr\nsetup: {magnet.rate: 0.5}\nsweep:\n  magnet.B: {ramp: [{to: 0.5, rate: 0.5}, "
                       "{to: 0, rate: 0.5}], every: 6}\nmeasure: [magnet.B_actual, lockin.X]")
    rows = rows_of(rt, run)
    t = [r["t"] for r in rows]
    assert len(t) == len(set(t)), "no two points at one time"


def test_f228_a_ramps_turnaround_is_recorded_once_when_its_commands_take_time(rt):
    """The review of 0.3.63: the turnaround's point was taken again unless setting the next leg's rate and target
    took no time, which only the simulated lab's do; a real magnet's take some, and the run had a point too many each
    turnaround. Points of a ramp come a period apart, at a turnaround too."""
    clock, gate_set = rt.engine.lab.clock, rt.gate._set

    def slow(*args, **kwargs):   # a command over GPIB: 50 ms
        clock.sleep(0.05)
        return gate_set(*args, **kwargs)
    rt.gate._set = slow
    run, _ = ran(rt, "plan: mr\nsetup: {magnet.rate: 0.5}\nsweep:\n  magnet.B: {ramp: [{to: 0.5, rate: 0.5}, "
                     "{to: 0, rate: 0.5}], every: 6}\nmeasure: [magnet.B_actual, lockin.X]")
    t = np.array([r["t"] for r in rows_of(rt, run)])
    assert np.diff(t).min() > 6 * 0.9, np.diff(t)


# ------------------------------------------------------------------ class: dates on import (F025, W045, Q151, Q163)

def _dated_file(path, sep, stamps, order="dmy"):
    """A log of dates with the year last, written in order (dmy or mdy), one row a minute from each stamp."""
    rows = ["Date,Time,B (T),R (Ohm)"]
    for k, ts in enumerate(stamps):
        d = ("%02d%s%02d%s%04d" % (ts.day, sep, ts.month, sep, ts.year) if order == "dmy" else
             "%02d%s%02d%s%04d" % (ts.month, sep, ts.day, sep, ts.year))
        rows.append("%s,%s,%g,%g" % (d, ts.strftime("%H:%M:%S"), 0.1 * k, 50 + k))
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


AMBIGUOUS = [datetime(2019, 4, 5, 14, 10) + timedelta(minutes=k) for k in range(6)]          # 05/04: day or month
DAY_ABOVE = [datetime(2019, 4, 25, 14, 10) + timedelta(minutes=k) for k in range(6)]         # 25/04: day first
MIDNIGHT = [datetime(2019, 4, 5, 23, 57) + timedelta(minutes=k) for k in range(6)]           # 05/04 -> 06/04


@pytest.mark.parametrize("stamps,written,stated,start,said", [
    (AMBIGUOUS, "dmy", "", datetime(2019, 5, 4, 14, 10), "read month first (MM/DD), a guess"),   # nothing tells
    (AMBIGUOUS, "dmy", "dmy", datetime(2019, 4, 5, 14, 10), "read day first (DD/MM), as date_order says"),
    (AMBIGUOUS, "mdy", "mdy", datetime(2019, 4, 5, 14, 10), "read month first (MM/DD), as date_order says"),
    (AMBIGUOUS, "mdy", "", datetime(2019, 4, 5, 14, 10), "read month first (MM/DD), a guess"),
    (DAY_ABOVE, "dmy", "", datetime(2019, 4, 25, 14, 10), "read day first (DD/MM): a date in it has a day above 12"),
    (DAY_ABOVE, "mdy", "", datetime(2019, 4, 25, 14, 10), "read month first (MM/DD): a date in it has a day above"),
    (DAY_ABOVE, "dmy", "dmy", datetime(2019, 4, 25, 14, 10), "read day first (DD/MM), as date_order says"),
    (MIDNIGHT, "dmy", "", datetime(2019, 4, 5, 23, 57), "read day first (DD/MM): its clock crosses midnight"),
    (MIDNIGHT, "mdy", "", datetime(2019, 4, 5, 23, 57), "read month first (MM/DD): its clock crosses midnight"),
])
@pytest.mark.parametrize("sep", ["/", "-"])
def test_dates_with_the_year_last_are_read_as_stated_or_said_how_they_were_read(tmp_path, stamps, written, stated,
                                                                              start, said, sep):
    """Every way a date with the year last is read is said in the import's note, and a stated order wins: the UK
    file's 05/04/2019 was 4 May with no way to say otherwise (Ngozi, F025), and a day-first file read so was never said
    to be (Q163)."""
    p = _dated_file(tmp_path / "d.csv", sep, stamps, written)
    with imports.dates(stated):
        t = imports.read(p)
    assert t.started == start
    note = next(n for n in t.notes if "as seconds from" in n)
    assert said in note, note


def test_a_stated_date_order_that_a_date_contradicts_is_refused_naming_the_date(tmp_path):
    p = _dated_file(tmp_path / "d.csv", "/", DAY_ABOVE, "dmy")
    with pytest.raises(imports.DataError) as e:
        with imports.dates("mdy"):
            imports.read(p)
    assert "'25/04/2019" in str(e.value) and "month first" in str(e.value)
    with pytest.raises(imports.DataError):
        imports.date_order("sideways")
    assert imports.date_order("DD/MM/YYYY") == "dmy" and imports.date_order("month first") == "mdy"


def test_a_makers_header_date_follows_the_stated_order():
    assert imports.parse_time("05/04/2019 14:10:00") == datetime(2019, 5, 4, 14, 10)
    with imports.dates("dmy"):
        assert imports.parse_time("05/04/2019 14:10:00") == datetime(2019, 4, 5, 14, 10)


def _uk_hall(path):
    """Ngozi's UK Hall file (legacy2/uk_hall_D2.csv): measured 5 April 2019, written day first, no day above 12."""
    rows = ["Date,Time,B (T),Rxy (Ohm)"]
    for k in range(11):
        b = -1.0 + 0.2 * k
        rows.append("05/04/2019,%s,%.1f,%.2f" % ((datetime(2019, 4, 5, 14, 10) + timedelta(seconds=30 * k)).strftime(
            "%H:%M:%S"), b, 52.1 * b + 0.01 * math.sin(k)))
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def test_w045_y055_f025_ngozi_a_uk_file_is_imported_on_its_day_and_a_wrong_guess_corrected_with_who_and_why(
        rt, tmp_path):
    """Ngozi (W045, Y055, F025, Q151): uk_hall_D2.csv, measured 5 April 2019, was dated 4 May ('a guess'), and nothing
    could correct it: find_runs since/until 2019-04-05 left it out. Now date_order reads it day first, and a run
    imported with the guess is corrected by redate, kept with who and why, and found on its day."""
    path = _uk_hall(tmp_path / "uk_hall_D2.csv")
    guessed, out = imported(rt, path, name="UK_Hall_D2")
    assert "2019-05-04 14:10:00" in out and "a guess" in out and "date_order: dmy" in out, out
    assert guessed not in rt.find_runs(since="2019-04-05", until="2019-04-05")
    said = rt.redate(guessed, date_order="dmy", why="a UK lab's file, written day first")
    assert "measured 2019-04-05T14:10:00.000" in said and "was 2019-05-04T14:10:00.000" in said, said
    assert guessed in rt.find_runs(since="2019-04-05", until="2019-04-05")
    assert "2019-04-05T14:10:00.000" in rt.describe_run(guessed)
    prov = rt.run_provenance(guessed)
    assert "measured (as its file says): 2019-04-05 14:10:00" in prov, prov
    assert "a UK lab's file, written day first" in prov and "date_order dmy" in prov, prov
    assert any(e.get("type") == "run_redated" and e.get("run") == guessed for e in rt.gate.log.events())
    # a person's measured_at moves the start, its end with it
    said = rt.redate(guessed, measured_at="2019-04-05T09:00:00", why="the logbook says 9:00")
    assert "measured 2019-04-05T09:00:00.000 to 2019-04-05T09:05:00.000" in said, said
    assert rt.redate(guessed, why="") .startswith("not corrected: say why")
    stated, out = imported(rt, path, name="UK_Hall_D2_dmy", date_order="dmy")
    assert "2019-04-05 14:10:00; read day first (DD/MM), as date_order says" in out, out
    assert "already imported: uk_hall_D2.csv is the file of run %s" % guessed in out, out


def test_a_redate_reads_its_import_notes_anew_and_run_python_reads_its_date(rt, tmp_path):
    """The review of 0.3.63: after redate(date_order dmy) the card's issues and verdict still said 'as seconds from
    2019-05-04 ...; read month first (MM/DD), a guess', and run_python's run.meta['measured_at'] was the date the
    correction replaced."""
    run, _ = imported(rt, _uk_hall(tmp_path / "uk_hall_D2.csv"), name="UK_Hall_D2")
    assert "measured 2019-04-05" in rt.redate(run, date_order="dmy", why="a UK lab's file")
    card = rt.describe_run(run)
    assert "a guess" not in card and "as seconds from 2019-05-04" not in card, card
    assert "as seconds from 2019-04-05 14:10:00; read day first (DD/MM), as date_order says" in card, card
    _, said = datatools.run_python(rt, "print('at', run.meta['measured_at'])", [run])
    assert "at 2019-04-05T14:10:00.000" in said, said


def test_a_redate_that_would_move_its_rows_apart_is_refused_and_said_at_import(rt, tmp_path):
    """The review of 0.3.63: one row a day, 01/04 to 10/04/2019 written day first, imported as the guess (Jan 4 to
    Oct 4); redate(dmy) said it was measured 1 to 10 April while its time column still spanned 273 days and its slope
    was 30 times too small. Its rows' times are its data, which a run never changes: refused, with the way to go."""
    p = tmp_path / "pressure_daily.csv"
    p.write_text("Date,Time,P (mbar)\n" + "".join("%02d/04/2019,09:00:00,%g\n" % (1 + k, 1e-6 * (1 + k))
                                                  for k in range(10)), encoding="utf-8")
    run, out = imported(rt, p)
    assert "import it again with date_order: dmy (read so, its rows are other times apart)" in out, out
    said = rt.redate(run, date_order="dmy", why="a UK lab")
    assert said.startswith("not corrected: read day first, pressure_daily.csv spans 9 days, not 273 days") and \
        "import it again with date_order: dmy" in said, said
    assert "2019-01-04" in rt.describe_run(run)   # as it was


def test_a_redate_of_a_runs_start_moves_each_files_dates_with_it(rt, tmp_path):
    """The review of 0.3.63: two files started together, imported as one run, then redate(measured_at): its
    provenance listed each file at its old date, right above the correction."""
    for name in ("ch1.csv", "ch2.csv"):
        _rt_log(tmp_path / name, datetime(2019, 5, 4, 14, 10), 4.0, 0.1, n=10)
    out = rt.import_data("%s;%s" % (tmp_path / "ch1.csv", tmp_path / "ch2.csv"))
    run = re.search(r" as run (\S+): ", out).group(1)
    assert "measured 2019-04-05T14:10:00.000" in rt.redate(run, measured_at="2019-04-05T14:10:00", why="logbook")
    prov = rt.run_provenance(run)
    assert "ch1.csv 2019-04-05 14:10:00 to 2019-04-05 14:19:00; ch2.csv 2019-04-05 14:10:00" in prov, prov
    assert "2019-05-04 14:10:00 to" not in prov, prov
    rt.redate(run, measured_at="2019-04-06", why="the logbook's day")   # a day alone: whole days, each clock kept
    assert "ch1.csv 2019-04-06 14:10:00 to 2019-04-06 14:19:00" in rt.run_provenance(run)


def _dta(path, date):
    rows = ["EXPLAIN", "TAG\tCV", "DATE\tLABEL\t%s\tDate" % date, "TIME\tLABEL\t14:10:00\tTime", "CURVE1\tTABLE",
            "\tPt\tT\tVf\tIm", "\t#\ts\tV vs. Ref.\tA"]
    rows += ["\t%d\t%g\t%g\t%g" % (k, 0.1 * k, -0.5 + 0.05 * k, 1e-6 * k) for k in range(20)]
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("date,stated,start,said", [
    ("05/04/2019", "", datetime(2019, 5, 4, 14, 10), "read month first (MM/DD), a guess"),
    ("05/04/2019", "dmy", datetime(2019, 4, 5, 14, 10), "read day first (DD/MM), as date_order says"),
    ("25/04/2019", "", datetime(2019, 4, 25, 14, 10), "read day first (DD/MM): a date in it has a day above 12"),
    ("04/25/2019", "", datetime(2019, 4, 25, 14, 10), "read month first (MM/DD): a date in it has a day above 12"),
])
def test_a_makers_header_date_is_said_how_it_was_read(tmp_path, date, stated, start, said):
    """The review of 0.3.63: a Gamry .DTA's 'DATE 05/04/2019' from a UK computer was read 4 May with no word of a
    guess, and a stated order went unsaid: every reading of a date is said, a header's as a column's."""
    with imports.dates(stated):
        t = imports.read(_dta(tmp_path / "cv.DTA", date))
    assert t.started == start
    note = next(n for n in t.notes if "its date %s 14:10:00" % date in n)
    assert said in note, t.notes
    with pytest.raises(imports.DataError) as e:   # a stated order a header's date can't be read in
        with imports.dates("mdy"):
            imports.read(_dta(tmp_path / "uk.DTA", "25/04/2019"))
    assert "'25/04/2019 14:10:00' is no date read month first" in str(e.value)


def test_l11_an_ec_lab_mpr_that_gives_its_day_alone_is_dated_that_day_never_its_midnight():
    """0.3.62's follow-up (L11): an .mpr gives only 'recorded on 2021-07-13', and its run's measured_at stayed
    unknown. It is that day now, said as a day, never as midnight."""
    from labharness import provenance
    t = imports.Table("e", "x", "s", [0.0, 1.0], {"v": ("V", [1.0, 2.0])}, day="2021-07-13")
    assert imports.measured(t)["measured_at"] == "2021-07-13"
    lines = provenance.imported_lines({"imported": ["e.mpr"], "measured_at": "2021-07-13", "sources": [
        {"file": "e.mpr", "sha256": "0" * 64, "bytes": 10}]})
    assert "measured (as its file says): 2021-07-13" in lines


def test_l10_files_in_kelvin_and_in_celsius_pair_on_their_temperature(tmp_path):
    """0.3.62's follow-up (L10): pair_on 'temperature' refused a file in K beside one in °C ('which don't
    convert'): units.factor knew no offsets. units.converter does, and the pairing says it converted."""
    a = tmp_path / "a.csv"
    b = tmp_path / "b.csv"
    a.write_text("T (K),R (Ohm)\n" + "".join("%g,%g\n" % (280 + k, 10 + k) for k in range(10)), encoding="utf-8")
    b.write_text("T (°C),R (Ohm)\n" + "".join("%g,%g\n" % (5 + k, 20 + k) for k in range(12)), encoding="utf-8")
    t = imports.assemble([imports.read(a), imports.read(b)], pair_on="temperature")
    rb = t.columns["b.r"][1]
    assert rb[0] == pytest.approx(20 + (280 - 278.15), abs=1e-9)   # 280 K is 6.85 °C
    assert "converted from °C" in t.notes[0], t.notes
    assert units.converter("°C", "K") == (1.0, 273.15) and units.converter("mK", "K") == (1e-3, 0.0)


# ------------------------------------------------------------------ class: folder imports (Y058, F057, F121, Q161)

def _rt_log(path, start, t0, step, n=40):
    rows = ["Date,Time,T (K),R (Ohm)"]
    for k in range(n):
        ts = start + timedelta(minutes=k)
        rows.append("%s,%s,%.3f,%.4f" % (ts.strftime("%Y-%m-%d"), ts.strftime("%H:%M:%S"), t0 + step * k,
                                         10 + 0.01 * (t0 + step * k) ** 2))
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def _hall_log(path):
    """hall_sweep_US.log: a line of words, then tab-separated, month-first dates with AM/PM across midnight."""
    rows = ["Hall sweep - sample A - T = 5 K - I = 100 uA (logged by HallLog v2.1)", "Timestamp\tField (T)\tVxy (mV)"]
    t0 = datetime(2018, 12, 3, 23, 55)
    for k in range(41):
        ts = t0 + timedelta(seconds=30 * k)
        b = -2.0 + 0.1 * k
        rows.append("%02d/%02d/%d %d:%02d:%02d %s\t%.3f\t%.4f" % (
            ts.month, ts.day, ts.year, ts.hour % 12 or 12, ts.minute, ts.second, "AM" if ts.hour < 12 else "PM",
            b, 0.6252 * b + 0.05 + 0.0003 * math.sin(k)))
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def test_y058_f057_ngozi_a_folder_becomes_a_run_per_measurement_and_no_file_is_left_out_unsaid(rt, tmp_path):
    """Ngozi (Y058, F057): a folder of two films measured three weeks apart and a .log became one run paired row by
    row, dated by one film, and the .log (which imported alone) was left out without a word. Now each film is its own
    run, the .log is imported, and a file that isn't data is named."""
    folder = tmp_path / "legacy"
    folder.mkdir()
    _rt_log(folder / "sampleA_RT_PPMS.csv", datetime(2019, 3, 14, 23, 40), 300.0, -2.0)
    _rt_log(folder / "ProbeB_RT_Messung.csv", datetime(2019, 4, 3, 23, 50), 10.0, 2.0)
    _hall_log(folder / "hall_sweep_US.log")
    (folder / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    (folder / "readme.txt").write_text("Measured by the partner lab.\nSee the logbook.\n", encoding="utf-8")
    out = rt.import_data(str(folder))
    runs = re.findall(r"^imported (\S+) as run (\S+):", out, re.M)
    assert sorted(f for f, _ in runs) == ["ProbeB_RT_Messung.csv", "hall_sweep_US.log", "sampleA_RT_PPMS.csv"], out
    assert "3 runs from 3 files" in out, out   # (readme.txt is notes in words: 0.3.64, F214)
    assert "photo.png (not a data file Kelvin reads)" in out and "readme.txt (notes in words" in out, out
    for f, run in runs:
        meta = rundata.load(rt._run_dir(run), with_rows=False).meta
        assert [s["file"] for s in meta["sources"]] == [f]
    # imported again: each says the run that already holds its file
    again = rt.import_data(str(folder / "hall_sweep_US.log"))
    hall = dict(runs)["hall_sweep_US.log"]
    assert "already imported: hall_sweep_US.log is the file of run %s" % hall in again, again


def test_a_folders_stray_files_are_named_never_refusing_its_import_nor_hiding_its_folders(rt, tmp_path):
    """The review of 0.3.63: a folder's files were every one not a picture or a document, so with pair_on a Thumbs.db
    or an old .bak refused the whole import, a folder of a Thumbs.db beside day1/ no longer named day1, and such files
    counted toward the 20."""
    folder = tmp_path / "cooldowns"
    folder.mkdir()
    _rt_log(folder / "cool.csv", datetime(2019, 3, 14, 10, 0), 300.0, -5.0, n=30)
    _rt_log(folder / "warm.csv", datetime(2019, 3, 15, 10, 0), 155.0, 5.0, n=30)
    (folder / "Thumbs.db").write_bytes(b"\xd0\xcf\x11\xe0" + b"\x00" * 600)
    (folder / "cool.csv.bak").write_text("old copy\n", encoding="utf-8")
    out = rt.import_data(str(folder), pair_on="temperature")
    assert out.startswith("imported cool.csv, warm.csv as run "), out
    assert "Thumbs.db (not a data file Kelvin reads)" in out and "cool.csv.bak (cool.csv.bak holds no rows" in out, out
    project = tmp_path / "project"
    (project / "day1").mkdir(parents=True)
    _rt_log(project / "day1" / "a.csv", datetime(2019, 3, 14, 10, 0), 300.0, -5.0)
    (project / "Thumbs.db").write_bytes(b"\xd0\xcf\x11\xe0" + b"\x00" * 600)
    assert "the folders in it: day1" in rt.import_data(str(project))
    (project / "notes.txt").write_text("sample B, second cooldown\n", encoding="utf-8")   # text, tried: not a table
    out = rt.import_data(str(project))
    assert "notes.txt (" in out and "the folders in it: day1" in out, out
    many = tmp_path / "many"
    many.mkdir()
    _rt_log(many / "a.csv", datetime(2019, 3, 14, 10, 0), 300.0, -5.0)
    for k in range(25):   # another program's binary files: not data, never counted toward the 20
        (many / ("cache%02d.bin" % k)).write_bytes(b"\x01\x00\x00\x00" * 64)
    assert rt.import_data(str(many)).startswith("1 run from 1 file")


def test_a_folder_of_one_measurements_files_started_together_is_one_run_side_by_side(rt, tmp_path):
    """A logger that writes a file per channel, all starting together on one clock: one measurement, one run."""
    folder = tmp_path / "channels"
    folder.mkdir()
    start = datetime(2020, 1, 2, 10, 0)
    for name, t0 in (("ch1.csv", 4.0), ("ch2.csv", 4.0)):
        _rt_log(folder / name, start, t0, 0.1, n=20)
    out = rt.import_data(str(folder))
    assert "1 run from 2 files" in out and "imported ch1.csv, ch2.csv as run" in out, out


# ------------------------------------------------------------------ class: compute's where (W043, Y057, F056, F118)

def _mr_file(path):
    """Ngozi's us_MR_sampleC.csv: R(B) at 2 K, field in Oe from -20000 to 20000, MR about 72 % at ±2 T."""
    rows = ["Timestamp,Field (Oe),Resistance (Ohm),Temp (K)"]
    t0 = datetime(2019, 4, 5, 23, 50)
    for k in range(41):
        b = -20000 + 1000 * k
        ts = t0 + timedelta(seconds=30 * k)
        rows.append("%02d/%02d/%d %d:%02d:%02d %s,%d,%.2f,2.000" % (
            ts.month, ts.day, ts.year, ts.hour % 12 or 12, ts.minute, ts.second, "AM" if ts.hour < 12 else "PM", b,
            2651.31 * (1 + 0.7245 * (b / 20000.0) ** 2)))
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


MR_0 = 2651.31   # R(0) of _mr_file, and its R at B Oe: MR_0 * (1 + 0.7245 * (B / 20000) ** 2)


@pytest.mark.parametrize("expression,where,expect,over,whole", [
    ("100 * (resistance / interp(0, field, resistance) - 1)", "abs(field) > 19000", [72.45, 72.45], "", "interp()"),
    ("resistance / max(resistance)", "field > 19000", [1.0], "", "max()"),
    ("resistance - mean(resistance)", "field == 0", [MR_0 - MR_0 * (1 + 0.7245 * 0.35)], "", "mean()"),
    ("max(100 * (resistance / interp(0, field, resistance) - 1))", "abs(field) > 19000", 72.45, "max()", "interp()"),
    ("mean(resistance)", "field > 0", MR_0 * (1 + 0.7245 * sum((k / 20) ** 2 for k in range(1, 21)) / 20), "mean()",
     ""),
    # the review of 0.3.63: interp beside a statistic, as one number, took R(0) from the where points (MR 0 %)
    ("100 * (max(resistance) / interp(0, field, resistance) - 1)", "abs(field) > 19000", 72.45, "max()", "interp()"),
    ("100 * (mean(resistance) / interp(0, field, resistance) - 1)", "field > 15000",
     100 * (sum(1 + 0.7245 * (b / 20) ** 2 for b in range(16, 21)) / 5 - 1), "mean()", "interp()"),
    ("interp(0, field, resistance)", "field != 0", MR_0, "", "interp()"),   # y at 0 on the run's curve
    ("at_max(resistance, field)", "field < 0", -20000, "at_max()", ""),
])
def test_where_picks_the_points_and_references_use_every_point_unless_asked(rt, tmp_path, expression, where, expect,
                                                                           over, whole):
    """where never changes what interp/min/max see without saying so: the expression is worked out on every point,
    where picks those shown (and those a result of one number's statistics are taken over), interp is y at x0 on the
    run's whole curve, and the answer names each (Ngozi: an MR of 72 % read ±0.05 %, its R(0) interpolated between the
    two ±2 T points: W043, Y057; as one number, max(R) / interp(0, B, R) read 0 %: review of 0.3.63)."""
    run, _ = imported(rt, _mr_file(tmp_path / "us_MR_sampleC.csv"))
    out = rt.compute(run, expression, where=where)
    if isinstance(expect, list):
        values = [float(line.rsplit(",", 1)[1]) for line in out.splitlines() if re.match(r"^\d+,", line)]
        assert values == pytest.approx(expect, rel=2e-3), out
    else:
        value = float(re.search(r" = ([-\d.e+]+)", out).group(1))
        assert value == pytest.approx(expect, rel=2e-3), out
    n = int(re.search(r"over (\d+) points where", out).group(1))
    assert (("%s taken over those %d points" % (over, n)) in out) == bool(over), out
    assert (("%s worked out over all 41 points of the run" % whole) in out) == bool(whole), out
    first = rt.compute(run, expression, where=where, where_first=True)
    if "interp(0" in expression and "abs(field)" in where:   # as before, said
        assert "where_first: the whole expression" in first and "interp()" in first, first


@pytest.mark.parametrize("expression,where,expect", [
    ("max(diff(r))", "b < 0.35", 5.0),               # the steps 1, 3, 5 of those 4 points; never the run's 39
    ("diff(r)", "b > 1.75", [37.0, 39.0]),
    ("diff(r)", "b < 0.25", [1.0, 3.0]),
])
def test_a_diff_under_where_is_of_where_points_and_said(rt, tmp_path, expression, where, expect):
    """diff gives one value fewer than the points, which where can't pick: the whole expression is worked on where's
    points, said, never the run's every difference under a where it didn't keep (review of 0.3.63)."""
    p = tmp_path / "steps.csv"
    p.write_text("B (T),R (Ohm)\n" + "".join("%g,%g\n" % (0.1 * k, 10 + k * k) for k in range(21)), encoding="utf-8")
    run, _ = imported(rt, p)
    out = rt.compute(run, expression, where=where)
    assert "diff() gives no value per point, so where picked the points first" in out, out
    if isinstance(expect, list):
        values = [float(line.rsplit(",", 1)[1]) for line in out.splitlines() if re.match(r"^\d+,", line)]
        assert values == pytest.approx(expect), out
    else:
        assert float(re.search(r" = ([-\d.e+]+)", out).group(1)) == pytest.approx(expect), out


def test_w043_y057_ngozi_the_mr_at_2_t_is_72_percent_and_says_where_its_reference_came_from(rt, tmp_path):
    """Ngozi (W043, Y057, F056, F118, Q155): '100 * (R / interp(0, B, R) - 1) where abs(B) > 19000' gave ±0.0497 %
    to 12 digits, with no word that interp() saw only the two ±2 T points."""
    run, _ = imported(rt, _mr_file(tmp_path / "us_MR_sampleC.csv"))
    out = rt.compute(run, "100 * (resistance / interp(0, field, resistance) - 1)", where="abs(field) > 19000")
    assert "0.0496" not in out and "min 72.4" in out, out
    assert "interp() worked out over all 41 points of the run" in out, out


# ------------------------------------------------------------------ class: units through expressions into fits

@pytest.mark.parametrize("text,unit", [
    ("vxy / unit(100, 'uA')", "kΩ"), ("vxy / unit(100e-6, 'A')", "mΩ"), ("vxy / i_src", "mΩ"),
    ("3 / r / (qe**2/h)", ""), ("h / qe**2", "Ω"), ("vxy / unit(1, 'nA')", "MΩ"),
    ("vxy * unit(2, 'mA')", "mV·mA"), ("deriv(vxy, b)", "mV/T"), ("vxy / 100e-6", None),
])
def test_an_expressions_unit_follows_its_numbers_units_and_says_itself_simply(text, unit):
    """units.unit_and_why: a number may carry its unit (unit(100, 'uA')), and a compound unit the SI says more simply
    is said so (J·s/(Ω·C²) is none: Mei's filling factor, F195; mV/µA is kΩ: Ngozi's Hall resistance, W046)."""
    own = {"vxy": "mV", "i_src": "A", "r": "Ω", "b": "T"}
    got = units.unit_and_why(text, lambda k: own[k])[0]
    assert got == unit, (text, got)


def test_w046_y059_f059_ngozi_a_hall_fit_of_an_expression_is_in_ohms_per_tesla_or_has_no_unit_at_all(rt, tmp_path):
    """Ngozi (W046, Y059, F059, Q168): fit_run hall on 'vxy / 100e-6' (vxy in mV) printed R_H = 6252.2 Ω/T and a
    density 1000 times off, beside a note that its parameters had no units. A unit that can't be told now gives no
    unit and no density, and says how to give one; the current written with its unit gives R_H in Ω/T."""
    path = _hall_log(tmp_path / "hall_sweep_US.log")
    run, _ = imported(rt, path, x="field")
    _, text = datatools.fit_run(rt, run, "hall", x="field", y="vxy / 100e-6", keep=False)
    params = [line for line in text.splitlines() if line.startswith(("  R0", "  R_H"))]
    assert len(params) == 2 and not any("Ω" in line for line in params), text
    assert "carrier density" not in text.split("warning:")[0] and "no carrier density" in text, text
    _, text = datatools.fit_run(rt, run, "hall", x="field", y="vxy / unit(100, 'uA')", keep=False)
    rh = re.search(r"R_H = ([\d.]+) ± [\d.]+ Ω/T", text)
    assert rh and float(rh.group(1)) == pytest.approx(6.252, rel=1e-3), text
    n = re.search(r"carrier density n = 1/\(e·\|R_H\|\) = \(([\d.]+) ± [\d.]+\)e13 cm⁻²", text)
    assert n and float(n.group(1)) == pytest.approx(9.98, rel=2e-3), text
    _, text = datatools.fit_run(rt, run, "hall", x="field", y="vxy / 100e-6", y_unit="mV/A", assume_unit=True,
                                keep=False)
    assert "(9.98" in text and "e13 cm⁻²" in text, text   # a resistance in any unit of one gives the density


def test_f195_mei_a_ratio_of_units_that_cancel_has_none(rt):
    """Mei (F195): min(3 / R_xx / (qe**2/h)) came out '7.99 J·s/(Ω·C²)'; a filling factor has no unit."""
    run, _ = ran(rt, "plan: g\nsetup: {smu.output: on}\nsweep:\n  smu.V: {from: 0, to: 0.2, points: 3}\n"
                     "measure: [smu.I]\nafter: {smu.V: 0}")
    out = rt.compute(run, "min(3 / (smu.V / smu.I) / (qe**2/h))", where="smu.V > 0")
    assert "J·s" not in out and "C²" not in out and not out.startswith("not computed"), out


# ------------------------------------------------------------------ class: fits of values given are kept (Y086, F141)

def test_y086_f141_haines_a_scaling_fit_of_values_given_is_kept_and_the_notebook_can_cite_it(rt):
    """Prof. Haines (Y086, F141): R_peak against T from several runs' slices, fitted with x_values/y_values, was kept
    nowhere: write_entry said 'not found: 10.00072 kOhm, 49.947 K, 2596.11 Ohm/T^2'. Now the values become a run of
    their own, marked computed from the runs named, holding the fit; an entry citing it checks out."""
    source, _ = ran(rt, "plan: g\nsetup: {smu.output: on}\nsweep:\n  smu.V: {from: 0, to: 0.2, points: 3}\n"
                        "measure: [smu.I]\nafter: {smu.V: 0}")
    _, text = datatools.fit_run(rt, "", "linear", x="T", y="R_peak", x_values=[2, 4, 6, 8, 10],
                                y_values=[10.1, 10.3, 10.5, 10.68, 10.9], x_unit="K", y_unit="kOhm",
                                from_runs=[source], name="Rpeak_vs_T")
    run = re.search(r"the values kept as run (\S+) \(computed from %s" % source, text).group(1)
    assert "kept in" in text and "/fits/Rpeak_vs_T" in text, text
    assert "r_peak vs temperature" in text, text   # T in K is a temperature, never Kelvin's own t
    meta = rundata.load(rt._run_dir(run), with_rows=False).meta
    assert meta["lab"] == "computed by fit_run, not measured" and meta["simulated"] is True
    assert meta["computed"]["from_runs"] == [source]
    slope = re.search(r"b = ([\d.]+) ± [\d.]+ kΩ/K", text).group(1)
    said = rt.write_entry(title="R_peak scaling", body="R_peak rises %s kΩ/K [run:%s]." % (slope, run))
    assert "every number" in said and "not found" not in said, said
    assert "values given to fit_run" in rt.run_provenance(run)
    assert run in rt.find_runs(text="Rpeak_vs_T")


def test_models_tried_on_one_set_of_values_under_one_name_keep_one_run(rt):
    """The review of 0.3.63: four fits of the same values named Rpeak_vs_T made four runs, each reply saying the same
    name replaced the fit. The same values under the same name are the run kept before; other values a run of their
    own, said."""
    given = dict(x="T", y="R_peak", x_values=[2, 4, 6, 8, 10], y_values=[10.1, 10.3, 10.5, 10.68, 10.9], x_unit="K",
                 y_unit="kOhm", name="Rpeak_vs_T")
    made = set()
    for model in ("linear", "quadratic", "linear", "a + b*x"):
        _, text = datatools.fit_run(rt, "", model, **given)
        made.add(re.search(r"cite it as \[run:(\S+)\]", text).group(1))
        assert "fit_run again with the same name and values replaces it" in text, text
    assert len(made) == 1, made
    run = made.pop()
    assert len(re.findall(r"^\S+-Rpeak_vs_T", rt.find_runs(text="Rpeak_vs_T"), re.M)) == 1
    _, text = datatools.fit_run(rt, "", "linear", **dict(given, y_values=[10.0, 10.2, 10.4, 10.6, 10.8]))
    assert "cite it as [run:%s]" % run not in text and "%s of this name holds other values" % run in text, text


def test_f061_each_row_and_values_keep_a_fit_by_one_rule(rt, tmp_path):
    """The review of 0.3.63: F061's rule (a fit no better than a flat line is not kept, nor shown in the report,
    unless keep: true) held for one run's fit alone: each_row kept a row of noise's 'fit' and drew it in report.pdf,
    which the same row fitted alone didn't keep."""
    rng = np.random.default_rng(7)
    f = np.linspace(3.995e9, 4.005e9, 201)
    rows = ["P (dBm),f (Hz),S (V)"]
    for p, depth in ((-70, 0.0), (-50, 0.6), (-30, 0.6)):
        y = 1.0 - depth / (1 + ((f - 4.0012e9) / 0.6e6) ** 2) + rng.normal(0, 0.03, f.size)
        rows += ["%g,%.1f,%.6f" % (p, a, b) for a, b in zip(f, y)]
    (tmp_path / "sweep.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    run, _ = imported(rt, tmp_path / "sweep.csv")
    _, text = datatools.fit_run(rt, run, "lorentzian", x="f", y="s", each_row=True)
    assert "p = -70 dBm: not significant" in text, text
    assert "kept 2 fits in" in text and "1 not significant, not kept (keep: true keeps them)" in text, text
    assert "-70 dBm;" not in text.split("x0 against p:")[-1].split("\n")[0], text   # nor a point of the trend
    from labharness import fitting
    kept = [k["name"] for k in fitting.stored(rt._run_dir(run))]
    assert len(kept) == 2 and not any("-70" in k for k in kept), kept
    _, text = datatools.fit_run(rt, "", "linear", x_values=[1, 2, 3, 4], y_values=[5.0, 5.3, 4.8, 5.1])
    assert "not kept: it is not significant" in text and "kept as run" not in text, text


# ------------------------------------------------------------------ Touchstone and CSV (Y083, F077, Q210, F243, Q220)

def test_y083_f077_aisha_s21_with_its_phase_exports_as_touchstone_and_csv_can_go_without_its_mark(rt):
    """Aisha (Y083, F077, Q210): export_run format s2p was refused ('format must be csv, xlsx or npz'), so the traces
    didn't plug into scikit-rf. Now each point's S21 and phase is a .s2p (complex, the parameters not measured written
    0 and said); a magnitude without phase is refused, never given a phase of 0. F243, Q220: bom false."""
    run, _ = ran(rt, "plan: s21\nsweep:\n  vna.power: {values: [-40, -20]}\nmeasure: [vna.S21, vna.S21_phase]\n")
    out = datatools.export_run(rt, run, "s2p")
    folder = rt._run_dir(run)
    files = sorted(p.name for p in folder.glob("*.s2p"))
    assert files == ["vna_point0.s2p", "vna_point1.s2p"], out
    assert "S11, S12, S22 not measured, written as 0" in out, out
    text = (folder / "vna_point1.s2p").read_text()
    lines = [ln for ln in text.splitlines() if ln and not ln.startswith(("!", "#"))]
    assert "# HZ S RI R 50" in text and "vna.power = -20 dBm" in text
    rows = rows_of(rt, run)
    db, ph = np.array(rows[1]["vna.S21"]), np.array(rows[1]["vna.S21_phase"])
    first = [float(v) for v in lines[0].split()]
    assert len(first) == 9 and first[1:3] == [0.0, 0.0] and first[5:] == [0.0] * 4
    z = 10 ** (db[0] / 20) * np.exp(1j * np.deg2rad(ph[0]))
    assert first[3] == pytest.approx(z.real, rel=1e-9, abs=1e-15) and first[4] == pytest.approx(z.imag, rel=1e-9,
                                                                                                abs=1e-15)
    assert len(lines) == len(db)
    alone, _ = ran(rt, "plan: s21m\nmeasure: [vna.S21]\n")
    with pytest.raises(datatools.ToolError) as e:
        datatools.export_run(rt, alone, "touchstone")
    assert "no phase measured" in str(e.value)
    datatools.export_run(rt, run, "csv", bom=False)
    assert (folder / "data.csv").read_bytes()[:2] == b"i,"
    datatools.export_run(rt, run, "csv")
    assert (folder / "data.csv").read_bytes()[:3] == b"\xef\xbb\xbf"   # Excel's, by default


# ------------------------------------------------------------------ smaller findings

def test_f061_q098_priya_a_lorentzian_starts_from_the_smoothed_line_and_a_fit_of_noise_is_not_kept(rt, tmp_path):
    """Priya (F061, Q098): fit_run's Lorentzian started at the largest point, a single noise spike (fwhm 16.7 kHz,
    'Q = 2.4e5'), and that insignificant fit was kept and shown in the report. It now also starts from the line the
    smoothed points show and keeps the better fit; one no better than a flat line is not kept unless asked."""
    rng = np.random.default_rng(4)
    f = np.linspace(3.995e9, 4.005e9, 401)
    y = 1.0 - 0.6 / (1 + ((f - 4.0012e9) / 0.6e6) ** 2) + rng.normal(0, 0.03, f.size)
    y[57] += 0.5   # one spike, the largest excursion from the edges
    p = tmp_path / "trace.csv"
    p.write_text("f (Hz),S (V)\n" + "".join("%.1f,%.6f\n" % (a, b) for a, b in zip(f, y)), encoding="utf-8")
    run, _ = imported(rt, p)
    _, text = datatools.fit_run(rt, run, "lorentzian", x="f", y="s", keep=False)
    x0 = re.search(r"x0 = \(?([\d.]+)", text).group(1)
    assert float(x0) == pytest.approx(4.0012, abs=0.0005), text   # GHz: the line, not the spike at 3.9964 GHz
    flat = tmp_path / "flat.csv"
    flat.write_text("f (Hz),S (V)\n" + "".join("%.1f,%.6f\n" % (a, b) for a, b in zip(f, 1 + rng.normal(0, 0.03, 401)))
                    , encoding="utf-8")
    run, _ = imported(rt, flat)
    _, text = datatools.fit_run(rt, run, "lorentzian", x="f", y="s")
    if "not significant" in text:
        assert "not kept: it is not significant" in text and "kept in" not in text, text


def test_f187_kenji_an_accepted_fit_is_said_to_be_kept_where_it_is(rt):
    """Kenji (F187): analyze_run accept said run.h5 never changes, then 'kept as the run's fit (in run.h5)'."""
    run, _ = ran(rt, SWEEP_IV)
    said = rt.analyze(run, "smu.I", "linear", accept=True)
    assert "(in run.h5)" not in said and "kept as the run's fit (in derived.h5" in said, said


SWEEP_IV = ("plan: iv\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 1, points: 11}}\nmeasure: [smu.I]\n"
            "after: {smu.V: 0}")
CHAIN = {"excitation": {"source": "lockin.amplitude", "form": "rms", "series_resistor": 10e6},
         "readings": {"lockin.X": {"gain": 100, "name": "R_xx"}}}


def test_f175_f198_f227_f231_a_chains_results_are_filed_under_its_name_and_f300_run_python_reads_it(rt):
    """Hana, Mei, Tomás (F175, F198, F227, F231): R_xx results ('minimum 287.789 Ω') were labelled lockin.X (in V) in
    describe_run and filed under lockin.X in the catalog. Ngozi (F300, Q156): run_python's data had no R_xx."""
    rt.mount(None, {"id": "b12", "name": "B12"})
    rt.measurement_chain(chain=CHAIN)
    run, _ = ran(rt, "plan: gate_sweep\nsetup: {lockin.amplitude: 0.05, smu.output: on}\nsweep: {smu.V: {from: 0, to: "
                     "2, points: 21}}\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0}")
    card = rt.describe_run(run)
    results = card.split("results:")[1].split("assessment:")[0]
    assert "R_xx:" in results and "lockin.X:" not in results, results
    rows = rt.query_runs("SELECT DISTINCT reading FROM results WHERE run_id = '%s'" % run)
    assert "R_xx" in rows and "lockin.X" not in rows, rows
    _, said = datatools.run_python(rt, "print(sorted(run.keys()), run.units['R_xx'])", [run])
    assert "'R_xx'" in said and "Ω" in said, said


def test_a_chains_results_are_titled_by_its_name_in_the_runs_pane_and_old_catalog_rows_read_again(rt):
    """The review of 0.3.63: the Runs pane titled a reading's results by its raw column (lockin.X, its Ω results
    beneath), and runs indexed before the catalog filed them under R_xx kept lockin.X, so a query of R_xx missed
    them: the catalog reads every run again once what it reads of one changes."""
    import sqlite3
    import labharness
    js = (Path(labharness.__file__).parent / "web" / "static" / "app.js").read_text(encoding="utf-8")
    block = js[js.index("function analysisBlock("):js.index("function rvFold(")]
    assert "(s.name || s.y) + (s.group" in block
    rt.mount(None, {"id": "b12", "name": "B12"})
    rt.measurement_chain(chain=CHAIN)
    run, _ = ran(rt, "plan: gate_sweep\nsetup: {lockin.amplitude: 0.05, smu.output: on}\nsweep: {smu.V: {from: 0, to: "
                     "2, points: 21}}\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0}")
    assert "R_xx" in rt.query_runs("SELECT DISTINCT reading FROM results WHERE run_id = '%s'" % run)
    con = sqlite3.connect(str(rt.catalog.path))   # as a catalog of 0.3.62 kept it
    con.execute("UPDATE results SET reading = 'lockin.X' WHERE run_id = ?", (run,))
    con.execute("PRAGMA user_version = 0")
    con.commit()
    con.close()
    rows = rt.query_runs("SELECT DISTINCT reading FROM results WHERE run_id = '%s'" % run)
    assert "R_xx" in rows and "lockin.X" not in rows, rows


def test_special_measures_runs_imported_again_say_the_runs_that_hold_them(rt, tmp_path):
    """The review of 0.3.63: From Special Measure... imported a file whose bytes a run held (sm-imports.json lost,
    the files copied anew) with no word of it, which import_data says."""
    import matfiles
    data = tmp_path / "SpecialMeasure" / "data"
    data.mkdir(parents=True)
    gate = matfiles.loop(npoints=5, setchan=["Vbg"], getchan=["X_A"], ranges=[(-1, 1)])
    matfiles.write(data / "007_gate.mat", matfiles.sm_run([gate], [np.arange(5.0).reshape(5, 1)], name="gate"))
    first = rt.import_sm_runs(str(data.parent), ["data"])
    run = first["imported"][0]["run"]
    assert not first["again"] and "already" not in first["imported"][0], first
    (rt.data_dir / "sm-imports.json").unlink()
    again = rt.import_sm_runs(str(data.parent), ["data"])
    assert again["again"] == 1 and again["imported"][0]["already"] == [run], again


def test_q100_q109_priya_a_variable_that_sets_a_setting_as_it_is_takes_its_unit(rt):
    """Priya (Q100, Q109): P mapped to vna.power had no unit in legends, tables and find_runs. A variable set as it is
    into a setting (sets: {vna.power: P}) takes that setting's unit; one worked into it (10 + d/6.67) doesn't."""
    run, _ = ran(rt, "plan: pw\nsweep:\n  P: {values: [-40, -30]}\nsets: {vna.power: P}\nmeasure: [vna.S21]\n")
    axes = rundata.load(rt._run_dir(run), with_rows=False).columns["axes"]
    assert [(a["key"], a["unit"]) for a in axes] == [("P", "dBm")], axes


def test_f301_q157_ngozi_an_imports_odd_rows_are_numbered_as_the_tables_number_them(rt, tmp_path):
    """Ngozi (F301, Q157): the import note said 'data row 18' where get_run_data showed i=17."""
    p = tmp_path / "status.csv"
    rows = ["B (T),R (Ohm),Status"] + ["%g,%g,%s" % (0.1 * k, 10 + k, "WARN" if k == 17 else "OK") for k in range(30)]
    p.write_text("\n".join(rows) + "\n", encoding="utf-8")
    run, out = imported(rt, p)
    assert "point i=17 (data row 18)" in out, out
    assert rt.run_data(run, ["i", "b"], 50, "i == 17").splitlines()[-1].startswith("17,1.7"), out


def test_q209_wei_a_power_laws_amplitude_has_a_unit_once_its_exponent_is_held():
    """Wei (Q209): a*x**n fitted to an MR in % gave 'a = 19.98' with no unit: with n fitted it has none. Held at 2
    (fix), a is in %/T²."""
    b = [0.5, 1.0, 1.5, 2.0]
    mr = [20 * v ** 2 for v in b]
    _, text = datatools.fit_run(None, "", "a*x**n", x_values=b, y_values=mr, x_unit="T", y_unit="%",
                                fix={"n": 2})
    assert re.search(r"a = [\d.]+( ± \S+)? %/T²", text), text


def test_f107_kenji_a_stage_in_mm_is_a_delay_in_ps_with_its_factors_unit_written():
    """Kenji (F107, partly): '(stage_position - 12.59) * 6.6713' stayed in mm, so every fit and plot in ps needed
    assume_unit. The factor written with its unit makes the expression ps."""
    own = {"stage_position": "mm"}
    unit, _ = units.unit_and_why("(stage_position - 12.59) * unit(6.6713, 'ps/mm')", lambda k: own[k])
    assert unit == "ps"
    with pytest.raises(expr.ExprError):
        expr.evaluate("x * unit(2, 'parsecs per fortnight')", lambda k: np.ones(3), np)
