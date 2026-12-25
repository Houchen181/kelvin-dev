"""Imported data (0.3.62, W7): imports that keep what they came from and what they mean.

Class tests first (an import's names, its x, files side by side, where it came from, a run's own clock, runs computed
from others, figure styles), each over every way in; then Ngozi's journeys from round 3, and a regression test per
finding, its docstring naming the persona."""
import hashlib
import json
import math
import re
import struct
import zipfile
from datetime import datetime, timedelta
from importlib.util import find_spec
from pathlib import Path

import pytest

from labharness import expr, imports

FULL = find_spec("numpy") is not None and find_spec("h5py") is not None
full = pytest.mark.skipif(not FULL, reason="needs NumPy and h5py (the runtime's analysis and run.h5)")


def wobble(k: int, size: float) -> float:
    """A repeatable stand-in for noise."""
    return size * math.sin(12.9898 * k + 78.233)


# ------------------------------------------------------------------ Ngozi's three legacy files (make_legacy.py)

def ppms(path: Path) -> Path:
    """A PPMS export: Date and Time columns, units in the headers, across midnight, a Status column with one WARN;
    R = 12.50 + 2.10e-3 T² while it cools 40 → 2 K."""
    t0 = datetime(2019, 3, 14, 23, 40, 0)
    rows = ["Date,Time,T (K),R (Ohm),Status"]
    for k in range(77):
        t = 40.0 - 0.5 * k + wobble(k, 0.004)
        ts = t0 + timedelta(minutes=k)
        rows.append("%s,%s,%.3f,%.5f,%s" % (ts.strftime("%Y-%m-%d"), ts.strftime("%H:%M:%S"), t,
                                            12.5 + 2.1e-3 * t * t + wobble(k + 100, 0.003),
                                            "OK" if k != 30 else "WARN: T unstable"))
    path.write_text("\r\n".join(rows) + "\r\n", encoding="utf-8")
    return path


def messung(path: Path) -> Path:
    """A partner lab's European export: a preamble, semicolons, decimal commas, day-first dates (05.04.2019), German
    headers; R = 8.75 + 3.40e-3 T² while it warms 2 → 40 K."""
    t0 = datetime(2019, 4, 5, 10, 15, 30)
    rows = ["Messprotokoll Kryostat 2 (Uni Partnerlabor)", "Probe: B7;Strom: 10 \u00b5A;Bemerkung: Heizrate 0,5 K/min",
            "Datum;Uhrzeit;T (K);R (Ohm)"]
    for k in range(77):
        t = 2.0 + 0.5 * k + wobble(k + 200, 0.004)
        ts = t0 + timedelta(minutes=k)
        rows.append("%s;%s;%s;%s" % (ts.strftime("%d.%m.%Y"), ts.strftime("%H:%M:%S"), ("%.3f" % t).replace(".", ","),
                                     ("%.5f" % (8.75 + 3.4e-3 * t * t + wobble(k + 300, 0.003))).replace(".", ",")))
    path.write_text("\r\n".join(rows) + "\r\n", encoding="utf-8")
    return path


def us_log(path: Path) -> Path:
    """An old LabVIEW log: M/D/YYYY h:mm:ss AM/PM in one column across midnight (3/4 → 3/5/2019), the field in Oe,
    Rxx even in B, Ryx odd."""
    t0 = datetime(2019, 3, 4, 23, 52, 0)
    rows = ["Timestamp,Field (Oe),Temperature (K),Rxx (Ohm),Ryx (Ohm)"]
    for k in range(73):
        b_oe = -90000 + 2500 * k
        b = b_oe / 1e4
        ts = t0 + timedelta(seconds=20 * k)
        stamp = "%d/%d/%d %d:%02d:%02d %s" % (ts.month, ts.day, ts.year, ts.hour % 12 or 12, ts.minute, ts.second,
                                              "AM" if ts.hour < 12 else "PM")
        rows.append("%s,%d,%.4f,%.5f,%.6f" % (stamp, b_oe, 2.0 + wobble(k, 0.002),
                                              12.5084 * (1 + 0.012 * b * b) + wobble(k + 50, 0.003),
                                              0.0345 * b + wobble(k + 70, 0.0005)))
    path.write_text("\r\n".join(rows) + "\r\n", encoding="utf-8")
    return path


def table(tmp_path: Path, name: str, text: str):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return imports.read(p)


def dated(name_rows, start=datetime(2020, 1, 2, 10, 0, 0), step=60):
    """A log with Date and Time columns and the columns given ({header: [values]})."""
    heads = list(name_rows)
    n = len(name_rows[heads[0]])
    lines = ["Date,Time," + ",".join(heads)]
    for k in range(n):
        ts = start + timedelta(seconds=step * k)
        lines.append("%s,%s," % (ts.strftime("%Y-%m-%d"), ts.strftime("%H:%M:%S")) +
                     ",".join("%.6g" % name_rows[h][k] for h in heads))
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ class: an import's names (F106, F117)

TAKEN = {"i", "t", "col"} | {k.lower() for k in expr.CONSTANTS} | set(expr._POINT_FUNCS)


def _names_hold(t, tables):
    """What every import's names must be: each its own or its file's and its own, never two alike, never one an
    expression reads as something else, and every bare one an expression reads as the column."""
    stems = [s.name for s in tables]
    names = list(t.columns)
    assert len({n.lower() for n in names + [t.x_key]}) == len(names) + 1, names
    for n in names:
        own = n.split(".", 1)[1] if "." in n and n.split(".", 1)[0] in stems else n
        assert n == own or n.startswith(tuple(s + "." for s in stems)), n
        if "." not in n:
            assert n.lower() not in TAKEN and n != t.x_key, n
            assert expr.names_in(n) == [n]


@pytest.mark.parametrize("header,bare,prefixed", [
    ("x,r,temperature (K)", {"r", "temperature"}, set()),
    ("x,max,pi,T (K),R", {"temperature", "r"}, {"max", "pi"}),     # a function's and a constant's names keep their file's
    ("x,I (A),V (V)", {"v"}, {"i"}),                               # Kelvin's own i
    ("B (T),c,h,in", set(), {"c", "h", "in"}),                     # constants and Python's words
])
def test_one_files_columns_are_named_by_their_headers_unless_that_name_means_something_else(tmp_path, header, bare,
                                                                                            prefixed):
    width = header.count(",") + 1
    t = table(tmp_path, "cell.csv", header + "\n" + "".join(",".join("%d" % (k * (j + 1) + j) for j in range(width))
                                                           + "\n" for k in range(6)))
    out = imports.assemble([t])
    assert {n for n in out.columns if "." not in n} == bare
    assert {n.split(".", 1)[1] for n in out.columns if "." in n} == prefixed
    _names_hold(out, [t])


def test_two_files_columns_keep_their_files_names_only_where_they_share_one(tmp_path):
    a = table(tmp_path, "a.csv", "V (V),r,ta\n0,1,5\n1,2,6\n2,3,7\n")
    b = table(tmp_path, "b.csv", "V (V),r,tb\n0,4,8\n1,5,9\n2,6,10\n")
    out = imports.assemble([a, b])
    assert list(out.columns) == ["a.r", "ta", "b.r", "tb"]
    _names_hold(out, [a, b])
    (tmp_path / "other").mkdir()   # two files of one name, from two folders
    c = imports.read(tmp_path / "a.csv")
    (tmp_path / "other" / "a.csv").write_text("V (V),r\n0,7\n1,8\n2,9\n", encoding="utf-8")
    d = imports.read(tmp_path / "other" / "a.csv")
    out = imports.assemble([c, d])
    assert list(out.columns) == ["a.r", "ta", "a.r_2"]


@pytest.mark.parametrize("rename,want", [
    ({"r": "R_A"}, "R_A"),
    ({"cell.r": "R_A"}, "R_A"),               # its file's name
    ({"R": "rho"}, "rho"),                     # as the header wrote it
    ({"r": "A.R"}, "A.R"),                     # one dot, as an instrument's reading
])
def test_rename_names_a_column_as_asked_and_compute_reads_it(tmp_path, rename, want):
    t = table(tmp_path, "cell.csv", "T (K),R (Ohm)\n2,10\n3,11\n4,12\n")
    out = imports.assemble([t], rename=rename)
    assert list(out.columns) == [want] and out.columns[want] == ("Ohm", [10.0, 11.0, 12.0])
    assert out.renamed == {"r": want} and expr.names_in("%s / 2" % want) == [want]


@pytest.mark.parametrize("rename,why", [
    ({"r": "R A"}, "isn't a name a column can have"),
    ({"r": "t"}, "isn't a name a column can have"),          # each point's time
    ({"r": "exp"}, "isn't a name a column can have"),        # a function
    ({"r": "pi"}, "isn't a name a column can have"),         # a constant
    ({"r": "for"}, "isn't a name a column can have"),        # Python's word
    ({"r": "temperature"}, "two columns would be named temperature"),
    ({"q": "Q"}, "rename: no column q (x is temperature; the columns: r)"),
    ("r=R", "rename is {old name: new name}"),
])
def test_a_rename_that_cant_be_is_refused_saying_why(tmp_path, rename, why):
    t = table(tmp_path, "cell.csv", "T (K),R (Ohm)\n2,10\n3,11\n4,12\n")
    with pytest.raises(imports.DataError, match=re.escape(why)):
        imports.assemble([t], rename=rename)


def test_a_bare_name_two_files_share_is_asked_by_its_files(tmp_path):
    a = table(tmp_path, "a.csv", "V (V),r\n0,1\n1,2\n2,3\n")
    b = table(tmp_path, "b.csv", "V (V),r\n0,4\n1,5\n2,6\n")
    with pytest.raises(imports.DataError, match="r is in 2 files: name it as a.r or b.r"):
        imports.assemble([a, b], rename={"r": "R"})
    out = imports.assemble([a, b], rename={"a.r": "R_a", "b.r": "R_b"})
    assert list(out.columns) == ["R_a", "R_b"]


# ------------------------------------------------------------------ class: an import's x (F116's import side)

RISE = [2.0 + 0.5 * k for k in range(12)]
STEADY = [4.0 + wobble(k, 0.01) for k in range(12)]
FIELD = [-1.0 + 0.2 * k for k in range(12)]
R = [10.0 + 0.1 * k * k + wobble(k, 0.01) for k in range(12)]


@pytest.mark.parametrize("cols,x,series,want,how,asks", [
    ({"T (K)": RISE, "R (Ohm)": R}, "", False, "temperature", "inferred", False),      # a cooldown's R(T)
    ({"T (K)": STEADY, "R (Ohm)": R}, "", False, "time", "file", False),               # a time series at 4 K
    ({"T (K)": RISE, "B (T)": FIELD, "R (Ohm)": R}, "", False, "time", "file", True),  # two sweeps: it asks
    ({"T (K)": RISE, "R (Ohm)": R}, "", True, "time", "file", False),                  # said a time series
    ({"T (K)": RISE, "R (Ohm)": R}, "r", False, "r", "asked", False),                  # asked
    ({"T (K)": RISE, "B (T)": FIELD, "R (Ohm)": R}, "b", False, "b", "asked", False),
    ({"T (K)": RISE, "R (Ohm)": R}, "time", False, "time", "asked", False),            # the clock, asked
])
def test_x_is_what_was_asked_else_the_one_column_a_log_swept_else_its_clock_and_it_asks_when_two_moved(
        tmp_path, cols, x, series, want, how, asks):
    t = table(tmp_path, "log.csv", dated(cols))
    out = imports.assemble([t], x=x, time_series=series)
    assert (out.x_key, out.how_x) == (want, how)
    assert any(line.startswith("which column is x?") for line in out.lead) == asks, out.lead
    assert out.clock == "time" and ("time" in out.columns) == (want != "time")
    named = {{"T (K)": "temperature", "R (Ohm)": "r", "B (T)": "b"}[k]: v for k, v in cols.items()}
    if want in named:   # x carries its column's values, row for row, and the clock its own
        assert out.x == pytest.approx(named[want], rel=1e-5)   # as the file writes them, to 6 figures
        assert out.columns["time"][1] == [60.0 * k for k in range(12)]
    _names_hold(out, [t])


def test_a_logs_one_reading_moving_one_way_stays_on_its_clock(tmp_path):
    """Review of 0.3.62: discharge.csv, 'time (s),V (V)' with V = 5 exp(-t/7 s), was imported on v ('time falls
    exponentially with v toward 2.59 s', 'tau = 841 ± 47 mV'): the clock was then all there was to analyse. On
    0.3.61, 'discharge.v relaxes exponentially, τ = 7.00000059 s'."""
    t = table(tmp_path, "discharge.csv", "time (s),V (V)\n" + "".join(
        "%g,%.6f\n" % (0.5 * k, 5 * math.exp(-0.5 * k / 7.0)) for k in range(60)))
    out = imports.assemble([t])
    assert (out.x_key, out.how_x, list(out.columns), out.lead) == ("time", "file", ["v"], [])
    beside = table(tmp_path, "rt.csv", "time (s),Nr,T (K)\n" + "".join(   # a row count is no reading either
        "%g,%d,%g\n" % (60 * k, k + 1, 40 - 0.5 * k) for k in range(12)))
    assert imports.assemble([beside]).x_key == "time"
    log = table(tmp_path, "log.csv", dated({"T (K)": RISE, "R (Ohm)": R}))   # beside another reading: inferred
    assert imports.assemble([log]).x_key == "temperature"


@pytest.mark.parametrize("cols,x,clocks", [
    ({"T (K)": RISE, "R (Ohm)": R}, "", ["time"]),                 # inferred: the clock a column
    ({"T (K)": STEADY, "R (Ohm)": R}, "", []),                     # the clock is x
    ({"T (K)": RISE, "R (Ohm)": R}, "r", ["time"]),                # asked
])
def test_the_columns_that_tell_a_files_time_are_named_as_its_clocks(tmp_path, cols, x, clocks):
    out = imports.assemble([table(tmp_path, "log.csv", dated(cols))], x=x)
    assert out.clocks == clocks
    both = elapsed(tmp_path, "el.csv", COOL, datetime(2019, 3, 14, 23, 40))   # elapsed seconds beside dates and times
    assert imports.assemble([both], x="temperature").clocks == ["time", "elapsed"]


@full
def test_an_imports_clock_is_never_its_first_reading(rt, tmp_path):
    """Review of 0.3.62: once Ngozi's PPMS file was on its temperature, its clock was the run's first reading: plot_runs
    with no y drew 'time (ks) vs temperature (K)', fit_run 'time vs temperature: linear fit', the card's results
    began 'time: slope -120.0035 ± 0.0035 s/K', the report's first chart was time, and on exactly linear data the
    assessment led with 'time is linear in temperature'."""
    from labharness import datatools, rundata, workbench
    from labharness.web import analyst
    path = tmp_path / "linear.csv"
    temps = [40.0 - 0.5 * k for k in range(40)]
    path.write_text(dated({"T (K)": temps, "R (Ohm)": [5 + 0.25 * t for t in temps]}), encoding="utf-8")
    for out in (rt.import_data(str(ppms(tmp_path / "sampleA_RT_cooldown_PPMS.csv"))), rt.import_data(str(path))):
        run = run_of(out)
        d = rt._run_dir(run)
        _, text = datatools.plot_runs(rt, [{"run": run}])
        assert text.startswith("Plot: r (Ω) vs temperature (K)"), text
        assert re.search(r"assessment: [rR] ", out) and "time is" not in out and "time [" not in out, out
        assert "time" in rundata.columns(d).numbers   # kept, as a column, marked as the clock
        assert next(m for m in rundata.load(d, with_rows=False).columns["measures"] if m["key"] == "time")["clock"]
        assert "r vs temperature: linear fit" in datatools.fit_run(rt, run, "linear")[1]
        assert all(s["y"] != "time" for s in rundata.load(d, with_rows=False).analysis["series"])
        assert not any(r.startswith("time:") for r in rundata.card(d)["results"])
        charts = [c.title for c in rt._collector().run(run, []).charts]
        assert charts and not any(c.startswith("time") for c in charts), charts
        assert analyst.as_measured(workbench.columns(rt, run)) == {"y": "r"}


def test_x_that_isnt_a_column_is_refused_naming_the_columns(tmp_path):
    t = table(tmp_path, "log.csv", dated({"T (K)": RISE, "R (Ohm)": R}))
    with pytest.raises(imports.DataError, match=r"x: no column field \(x is time; the columns: temperature, r\)"):
        imports.assemble([t], x="field")


def test_a_file_whose_first_column_is_its_sweep_keeps_it_as_x(tmp_path):
    t = table(tmp_path, "iv.csv", "V (V),I (A)\n" + "".join("%g,%g\n" % (v / 10, v / 1e3) for v in range(12)))
    out = imports.assemble([t])
    assert (out.x_key, out.how_x, out.lead) == ("v", "file", [])


def test_what_a_person_says_of_an_import_is_one_x_and_a_type():
    assert imports.stated("", {"type": "R(T)", "x": "temperature"}) == (
        "temperature", {"type": "R(T)", "x": "temperature"}, False)
    assert imports.stated("T", None) == ("T", {"type": "", "x": "T"}, False)
    assert imports.stated("", "time series") == ("", {"type": "time series", "x": ""}, True)
    assert imports.stated("", None) == ("", None, False)
    assert imports.stated("T", {"x": "B"}) == ("T", {"type": "", "x": "B"}, False)   # columns: assemble tells
    with pytest.raises(imports.DataError, match="analysis is {type, x}"):
        imports.stated("", {"kind": "MR"})


def test_x_and_analysis_x_are_one_column_by_any_of_its_names_and_two_columns_are_refused(tmp_path):
    """Review of 0.3.62: import_data(x='temperature', analysis={'type': 'R(T)', 'x': 'T'}) was refused, 'x is
    temperature but analysis x is T: say one', though both name the column temperature."""
    t = table(tmp_path, "log.csv", dated({"T (K)": RISE, "B (T)": FIELD, "R (Ohm)": R}))
    for x, ax in (("temperature", "T"), ("T (K)", "temperature"), ("log.temperature", "T")):
        out = imports.assemble([t], x=x, analysis_x=ax)
        assert (out.x_key, out.how_x) == ("temperature", "asked"), (x, ax)
    assert imports.assemble([t], x="time", analysis_x="Time").x_key == "time"   # the file's own x, said two ways
    with pytest.raises(imports.DataError, match="x is T but analysis x is B: say one"):
        imports.assemble([t], x="T", analysis_x="B")
    with pytest.raises(imports.DataError, match="x is time but analysis x is r: say one"):
        imports.assemble([t], x="time", analysis_x="r")


@full
def test_import_data_takes_x_and_analysis_x_naming_one_column_two_ways(rt, tmp_path):
    from labharness import rundata
    path = tmp_path / "log.csv"
    path.write_text(dated({"T (K)": RISE, "B (T)": FIELD, "R (Ohm)": R}), encoding="utf-8")
    out = rt.import_data(str(path), x="temperature", analysis={"type": "R(T)", "x": "T"})
    meta = rundata.meta(rt._run_dir(run_of(out)))
    assert meta["analysis"] == {"type": "R(T)", "x": "temperature"} and meta["import"]["x"] == "temperature"
    assert rt.import_data(str(path), x="T", analysis={"x": "B"}) == "not imported: x is T but analysis x is B: say one"


# ------------------------------------------------------------------ class: files side by side (F020, F040)

def test_files_whose_clocks_start_together_go_side_by_side_on_their_seconds(tmp_path):
    a = table(tmp_path, "a.csv", dated({"T (K)": STEADY, "R (Ohm)": R}))
    b = table(tmp_path, "b.csv", dated({"P (mbar)": STEADY, "U (V)": STEADY}))
    out = imports.assemble([a, b])
    assert out.x_key == "time" and set(out.columns) == {"temperature", "r", "p", "u"}
    assert not any(n.startswith("paired") for n in out.notes)


@pytest.mark.parametrize("pair_on", ["", "time"])
def test_files_whose_clocks_start_apart_are_never_paired_on_their_seconds_unasked(tmp_path, pair_on):
    a = table(tmp_path, "a.csv", dated({"T (K)": STEADY, "R (Ohm)": R}, datetime(2019, 3, 14, 23, 40)))
    b = table(tmp_path, "b.csv", dated({"T (K)": STEADY, "R (Ohm)": R}, datetime(2019, 4, 5, 10, 15, 30)))
    if not pair_on:
        with pytest.raises(imports.DataError) as e:
            imports.assemble([a, b])
        said = str(e.value)
        assert "2019-03-14 23:40:00" in said and "2019-04-05 10:15:30" in said
        assert "pair_on: 'temperature'" in said and "one at a time" in said and "pair_on: 'time'" in said
        return
    out = imports.assemble([a, b], pair_on=pair_on)   # asked: paired, and the note names both dates
    assert out.notes[0].startswith("paired on their elapsed seconds, as asked, though their clocks start at "
                                   "different times: a (2019-03-14 23:40:00), b (2019-04-05 10:15:30)")


def test_files_paired_on_a_shared_column_have_the_others_values_interpolated_onto_the_firsts(tmp_path):
    cool = [40.0 - 0.5 * k for k in range(77)]
    warm = [2.0 + 0.5 * k + 0.25 for k in range(76)]   # between the first file's temperatures
    a = table(tmp_path, "a.csv", dated({"T (K)": cool, "R (Ohm)": [12.5 + 2.1e-3 * t * t for t in cool]},
                                       datetime(2019, 3, 14, 23, 40)))
    b = table(tmp_path, "b.csv", dated({"T (mK)": [1000 * t for t in warm],
                                        "R (Ohm)": [8.75 + 3.4e-3 * t * t for t in warm]},
                                       datetime(2019, 4, 5, 10, 15, 30)))
    out = imports.assemble([a, b], pair_on="temperature", rename={"a.r": "R_A", "b.r": "R_B"})
    assert (out.x_key, out.x_unit, out.how_x, out.paired_on) == ("temperature", "K", "paired", "temperature")
    assert out.x == cool and set(out.columns) == {"a.time", "R_A", "b.time", "R_B"}   # both clocks named time
    assert out.clock == "a.time"
    rb = out.columns["R_B"][1]
    inside = [(t, v) for t, v in zip(cool, rb) if v == v]
    # A's 2.5 to 39.5 K inside B's 2.25 to 39.75 K, in mK (converted); its 40 and 2 K outside
    assert len(inside) == 75 and all(abs(v - (8.75 + 3.4e-3 * t * t)) < 2e-3 for t, v in inside)
    assert out.notes[0].startswith("paired on temperature: b's columns interpolated onto a's temperature") and \
        "2 rows outside it left empty" in out.notes[0]
    with pytest.raises(imports.DataError, match=r"pair_on: a has no column field \(its columns: time, temperature, r\)"):
        imports.assemble([a, b], pair_on="field")


def test_pairing_on_a_column_that_goes_one_way_and_back_is_refused(tmp_path):
    """Review of 0.3.62: b swept its field from -1 T to 1 T and back, R = 10 Ω on the way up and 20 Ω on the way down;
    pair_on b gave b.r = 15.0 at every field of a, a value never measured, said only as 'interpolated'."""
    up = [-1 + 0.1 * k for k in range(21)]
    a = table(tmp_path, "a.csv", dated({"B (T)": [-0.95 + 0.1 * k for k in range(20)], "R (Ohm)": [1.0] * 20},
                                       datetime(2020, 1, 2)))
    b = table(tmp_path, "b.csv", dated({"B (T)": up + up[::-1][1:], "R (Ohm)": [10.0] * 21 + [20.0] * 20},
                                       datetime(2020, 2, 2)))
    with pytest.raises(imports.DataError, match=re.escape("pair_on: b's b goes one way and back (from -1 to 1 T and "
                                                          "back)")):
        imports.assemble([a, b], pair_on="b")
    cool = [40 - 0.5 * k + wobble(k, 0.4) for k in range(40)]   # a thermometer's noise is no way back
    c = table(tmp_path, "c.csv", dated({"T (K)": cool, "R (Ohm)": [1 + 0.1 * t for t in cool]}, datetime(2020, 3, 2)))
    d = table(tmp_path, "d.csv", dated({"T (K)": [39 - 0.5 * k for k in range(36)], "R (Ohm)": [2.0] * 36},
                                       datetime(2020, 4, 2)))
    assert imports.assemble([d, c], pair_on="temperature").paired_on == "temperature"


def test_files_on_different_x_values_offer_a_column_to_pair_on(tmp_path):
    a = table(tmp_path, "a.csv", "V (V),r\n0,1\n1,2\n2,3\n")
    b = table(tmp_path, "b.csv", "V (V),r\n0,4\n1.5,5\n2,6\n")
    with pytest.raises(imports.DataError, match=r"b's x values differ from a's: .*pair them on a column they share"):
        imports.assemble([a, b])


def elapsed(tmp_path, name, temps, start=None, step=60):
    """A log on elapsed seconds: 'time (s),T (K),R (Ohm)', or, with a start, 'Elapsed (s),Date,Time,T (K),R (Ohm)'."""
    if start is None:
        return table(tmp_path, name, "time (s),T (K),R (Ohm)\n" + "".join(
            "%d,%.3f,%.4f\n" % (step * k, t, 10 + 0.1 * t) for k, t in enumerate(temps)))
    return table(tmp_path, name, "Elapsed (s),Date,Time,T (K),R (Ohm)\n" + "".join(
        "%d,%s,%s,%.3f,%.4f\n" % (step * k, (start + timedelta(seconds=step * k)).strftime("%Y-%m-%d"),
                                  (start + timedelta(seconds=step * k)).strftime("%H:%M:%S"), t, 10 + 0.1 * t)
        for k, t in enumerate(temps)))


COOL = [40 - 0.5 * k for k in range(20)]
WARM = [2 + 0.5 * k for k in range(20)]


def test_files_on_elapsed_seconds_without_their_dates_are_never_paired_unasked(tmp_path):
    """Review of 0.3.62 (F020, F040): two undated 'time (s),T (K),R (Ohm)' logs, one cooling 40 → 30.5 K, one warming
    2 → 11.5 K, went side by side without a word (cool_a.temperature - warm_b.temperature: 19 to 38 K), and so did a
    dated log beside an undated one: _together took a start it didn't know for one it shared."""
    a, b = elapsed(tmp_path, "cool_a.csv", COOL), elapsed(tmp_path, "warm_b.csv", WARM)
    c = table(tmp_path, "dated_c.csv", dated({"T (K)": COOL, "R (Ohm)": [10 + 0.1 * t for t in COOL]},
                                             datetime(2019, 3, 14, 23, 40)))
    for files, names in (([a, b], "cool_a (no date), warm_b (no date)"),
                         ([c, b], "dated_c (2019-03-14 23:40:00), warm_b (no date)")):
        with pytest.raises(imports.DataError) as e:
            imports.assemble(files)
        said = str(e.value)
        assert said.startswith("nothing says these files' clocks start together: %s" % names), said
        assert "pair_on: 'temperature'" in said and "one at a time" in said and "pair_on: 'time'" in said, said
    out = imports.assemble([a, b], pair_on="time")   # asked: paired, and said
    assert out.notes[0] == "paired on their elapsed seconds, as asked, though nothing says their clocks start " \
                           "together: cool_a (no date), warm_b (no date)"


def test_files_on_elapsed_seconds_beside_their_dates_are_never_paired_across_dates(tmp_path):
    """Review of 0.3.62 (F020, F040): 'Elapsed (s),Date,Time,T (K),R (Ohm)' logs of 2019-03-14 and 2019-04-05 went
    side by side on their elapsed seconds: their dates were known, but their clock was a column, not x."""
    a = elapsed(tmp_path, "a.csv", COOL, datetime(2019, 3, 14, 23, 40))
    b = elapsed(tmp_path, "b.csv", WARM, datetime(2019, 4, 5, 10, 15))
    with pytest.raises(imports.DataError, match=re.escape("these files' clocks start at different times: a "
                                                          "(2019-03-14 23:40:00), b (2019-04-05 10:15:00)")):
        imports.assemble([a, b])
    same = elapsed(tmp_path, "same.csv", WARM, datetime(2019, 3, 14, 23, 40))   # one start: side by side
    assert imports.assemble([a, same]).x_key == "elapsed"


LVM_HEAD = ("LabVIEW Measurement\t\nWriter_Version\t2\t\nReader_Version\t2\t\nSeparator\tTab\t\nDecimal_Separator\t.\t\n"
            "Multi_Headings\tNo\t\nX_Columns\tOne\t\nTime_Pref\tRelative\t\nOperator\tsomeone\t\nDate\t%s\t\n"
            "Time\t%s\t\n***End_of_Header***\t\n\t\nChannels\t2\t\nSamples\t%d\t%d\t\nDate\t%s\t%s\t\n"
            "Time\t%s\t%s\t\nY_Unit_Label\tKelvin\tOhms\t\nX_Dimension\tTime\tTime\t\nX0\t0.0E+0\t0.0E+0\t\n"
            "Delta_X\t10\t10\t\n***End_of_Header***\t\nX_Value\tTemperature\tResistance\tComment\n")


def lvm(path, date, time, temps):
    """A LabVIEW .lvm log: its header dated (Date, Time), x its time every 10 s, a temperature and a resistance."""
    n = len(temps)
    path.write_text(LVM_HEAD % (date, time, n, n, date, date, time, time) + "".join(
        "%g\t%g\t%g\n" % (10 * k, t, 10 + 0.1 * t) for k, t in enumerate(temps)), encoding="utf-8")
    return path


def test_a_makers_file_dated_in_its_header_is_measured_then_and_never_paired_across_dates(tmp_path):
    """Review of 0.3.62: LabVIEW, EC-Lab and Gamry headers' start went into a note alone: two .lvm logs of 2019-03-14
    and 2019-04-05 were paired on their elapsed seconds without a word (cool.temperature - warm.temperature: 9 to 38
    K), and each one's provenance said 'measured: unknown (its file gives no date or time)'."""
    cool = imports.read(lvm(tmp_path / "cool.lvm", "2019/03/14", "23:40:00", COOL))
    warm = imports.read(lvm(tmp_path / "warm.lvm", "2019/04/05", "10:15:30", WARM))
    assert (cool.started, cool.ended, cool.clock) == (datetime(2019, 3, 14, 23, 40), datetime(2019, 3, 14, 23, 43, 10),
                                                      "time")
    assert imports.measured(cool) == {"measured_at": "2019-03-14T23:40:00.000",
                                      "measured_until": "2019-03-14T23:43:10.000"}
    with pytest.raises(imports.DataError, match=re.escape("clocks start at different times: cool (2019-03-14 "
                                                          "23:40:00), warm (2019-04-05 10:15:30)")):
        imports.assemble([cool, warm])
    pytest.importorskip("numpy")   # the test files' writer (datafiles) needs it; the .lvm half above doesn't
    import datafiles as D
    mpt = tmp_path / "cv.mpt"
    mpt.write_text(D.mpt(["mode", "time/s", "Ewe/V", "<I>/mA"], [[2, 0.5 * k, 0.1 * k, 0.01 * k] for k in range(6)],
                         ["", "Cyclic Voltammetry", "", "Acquisition started on : 07/13/2021 15:32:04.123"]),
                   encoding="utf-8")
    t = imports.read(mpt)
    assert (t.started, t.clock, t.ended) == (datetime(2021, 7, 13, 15, 32, 4, 123000), "cv.time",
                                             datetime(2021, 7, 13, 15, 32, 6, 623000))
    dta = tmp_path / "ca.dta"
    dta.write_text(D.dta("CHRONOA", [("CURVE", ["Pt", "T", "Vf", "Im"], ["#", "s", "V vs. Ref.", "A"],
                                      [[k, 0.5 * k, 0.2, 1e-6 * k] for k in range(6)])],
                         [("DATE", "LABEL", "3/21/2019", "Date"), ("TIME", "LABEL", "14:52:42", "Time")]),
                   encoding="utf-8")
    t = imports.read(dta)
    assert (t.started, t.clock, t.ended) == (datetime(2019, 3, 21, 14, 52, 42), "time",
                                             datetime(2019, 3, 21, 14, 52, 44, 500000))


@full
def test_a_makers_files_header_date_is_its_runs_measured_time_in_every_wording(rt, tmp_path):
    """Review of 0.3.62 (F074's class): cool.lvm's reply and provenance said 'measured: unknown (its file gives no
    date or time)' a few lines above 'note: cool.lvm: a LabVIEW measurement file, started 2019-03-14 23:40:00', and
    run.h5 had no entry/start_time."""
    run = run_of(rt.import_data(str(lvm(tmp_path / "cool.lvm", "2019/03/14", "23:40:00", COOL))))
    prov = rt.run_provenance(run)
    assert "measured (as its file says): 2019-03-14 23:40:00 to 2019-03-14 23:43:10" in prov and "unknown" not in prov
    import h5py
    with h5py.File(str(rt._run_dir(run) / "run.h5"), "r") as f:
        assert f["entry/start_time"][()].decode() == "2019-03-14T23:40:00.000"


def test_interpolation_never_reaches_past_the_values_it_has():
    nan = imports._interp([0.0, 1.5, 3.0, 9.0], [1.0, 2.0, 2.0, 3.0], [10.0, 20.0, 30.0, 40.0])
    assert nan[0] != nan[0] and nan[3] != nan[3]   # outside: empty, never extrapolated
    assert nan[1] == pytest.approx(17.5) and nan[2] == pytest.approx(40.0)   # equal x: their mean (25)
    assert imports._interp([2.5], [3.0, 2.0, float("nan")], [30.0, 20.0, 99.0]) == [25.0]


# ------------------------------------------------------------------ class: where an import came from (F042, F074)

def test_each_source_is_recorded_with_its_sha256_and_its_own_dates(tmp_path):
    p = ppms(tmp_path / "sampleA_RT_cooldown_PPMS.csv")
    t = imports.read(p)
    s = imports.source_of(p, "sampleA_RT_cooldown_PPMS.csv", t)
    assert s["sha256"] == hashlib.sha256(p.read_bytes()).hexdigest() and s["bytes"] == p.stat().st_size
    assert (s["measured_at"], s["measured_until"]) == ("2019-03-14T23:40:00.000", "2019-03-15T00:56:00.000")
    plain = tmp_path / "plain.csv"
    plain.write_text("V (V),I (A)\n0,1\n1,2\n2,3\n", encoding="utf-8")
    assert imports.source_of(plain, "plain.csv", imports.read(plain))["measured_at"] is None


def test_a_copy_is_kept_read_only_and_checked_or_said_why_not(tmp_path):
    p = ppms(tmp_path / "a b.csv")
    s = [imports.source_of(p, "a b.csv")]
    run = tmp_path / "run"
    run.mkdir()
    assert imports.keep_copies(s, run) == "" and s[0]["copy"] == "source/a_b.csv"
    kept = run / "source" / "a_b.csv"
    assert kept.read_bytes() == p.read_bytes()
    import os
    assert not os.access(str(kept), os.W_OK)
    s = [imports.source_of(p, "a b.csv")]
    assert imports.keep_copies(s, tmp_path / "run2", limit=100).startswith("no copy kept: ") and s[0]["copy"] is None
    s = [dict(imports.source_of(p, "a b.csv"), sha256="0" * 64)]   # changed since it was read
    (tmp_path / "run3").mkdir()
    assert "changed while it was imported" in imports.keep_copies(s, tmp_path / "run3") and s[0]["copy"] is None


def live_log(tmp_path):
    log = tmp_path / "live.csv"
    log.write_text("V (V),I (A)\n" + "".join("%g,%g\n" % (v / 10, v / 1e3) for v in range(12)), encoding="utf-8")
    return log


def logger_writes(times):
    """imports.read, with a logger appending its next row to the file just after Kelvin read it, times times."""
    read, done = imports.read, []

    def reading(p):
        t = read(p)
        if len(done) < times:
            done.append(1)
            with open(str(p), "a", encoding="utf-8") as f:
                f.write("%g,%g\n" % (1.2 + 0.1 * len(done), 0.012))
        return t
    return reading


def test_a_files_sha256_is_of_the_bytes_read_and_one_that_keeps_changing_is_refused(tmp_path):
    """Review of 0.3.62: live.csv had a row appended just after Kelvin parsed it: its run held 12 points, its 'checked'
    copy 13 rows, and the SHA-256 recorded was the 13-row file's, without a word."""
    log = live_log(tmp_path)
    t, s = imports.read_kept(log, "live.csv", logger_writes(1))   # read again, as it is now
    assert len(t.x) == 13 and s["sha256"] == hashlib.sha256(log.read_bytes()).hexdigest() and s["path"] == str(log)
    with pytest.raises(imports.DataError, match=r"live\.csv changed each time Kelvin read it \(a log still being "
                                                r"written\?\)"):
        imports.read_kept(log, "live.csv", logger_writes(3))
    with pytest.raises(imports.DataError, match="there is no file"):
        imports.read_kept(tmp_path / "gone.csv", "gone.csv")


@full
def test_an_imports_record_and_copy_are_of_the_bytes_its_run_holds(rt, tmp_path, monkeypatch):
    from labharness import rundata
    log = live_log(tmp_path)
    monkeypatch.setattr(imports, "read", logger_writes(1))
    d = rt._run_dir(run_of(rt.import_data(str(log))))
    meta = rundata.meta(d)
    copy = (d / meta["sources"][0]["copy"]).read_bytes()
    assert meta["points"] == len(copy.decode().splitlines()) - 1 == 13
    assert meta["sources"][0]["sha256"] == hashlib.sha256(copy).hexdigest() == hashlib.sha256(log.read_bytes()).hexdigest()


@full
def test_an_attached_files_provenance_names_no_folder_kelvin_made_for_it(rt, tmp_path):
    """Review of 0.3.62: run_provenance of a file attached in a chat said '  it was at C:\\...\\Temp\\kelvin-attached-
    xxxx\\data.csv', a folder Kelvin made for the upload and deleted straight after."""
    import shutil
    from labharness import rundata
    folder = tmp_path / "kelvin-attached-x"
    folder.mkdir()
    path = ppms(folder / "data.csv")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    run = rt.import_attached(path, "data.csv", {})["run"]
    shutil.rmtree(str(folder))   # as the portal's upload folder goes
    prov = rt.run_provenance(run)
    assert "kelvin-attached" not in prov and "  it was attached in a chat" in prov, prov
    s = rundata.meta(rt._run_dir(run))["sources"][0]
    assert (s["path"], s["attached"], s["copy"]) == (None, True, "source/data.csv")
    assert hashlib.sha256((rt._run_dir(run) / s["copy"]).read_bytes()).hexdigest() == sha


# ------------------------------------------------------------------ runtime: every way in

@pytest.fixture
def rt(tmp_path):
    if not FULL:
        pytest.skip("needs NumPy and h5py")
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")


def run_of(text: str) -> str:
    m = re.search(r" as run (\S+): ", text)
    assert m, text
    return m.group(1)


def imported_ways(rt, path):
    """The run each way in makes of a file: import_data, a file attached in a chat."""
    yield "import_data", run_of(rt.import_data(str(path)))
    yield "attached", rt.import_attached(path, path.name, {})["run"]


@full
@pytest.mark.parametrize("make,dates", [(ppms, ("2019-03-14T23:40:00.000", "2019-03-15T00:56:00.000")),
                                        (messung, ("2019-04-05T10:15:30.000", "2019-04-05T11:31:30.000")),
                                        (us_log, ("2019-03-04T23:52:00.000", "2019-03-05T00:16:00.000")),
                                        (None, (None, None))])
def test_every_import_keeps_its_files_hash_copy_and_times_and_says_them_one_way(rt, tmp_path, make, dates):
    from labharness import provenance, rundata
    if make is None:
        path = tmp_path / "iv.csv"
        path.write_text("V (V),I (A)\n" + "".join("%g,%g\n" % (v / 10, v / 1e3) for v in range(12)), encoding="utf-8")
    else:
        path = make(tmp_path / ("%s.csv" % make.__name__))
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    for way, run in imported_ways(rt, path):
        d = rt._run_dir(run)
        meta = rundata.meta(d)
        assert meta["source_sha256"] == [sha] and meta["sources"][0]["sha256"] == sha, way
        assert (d / meta["sources"][0]["copy"]).read_bytes() == path.read_bytes(), way
        assert (meta.get("measured_at"), meta.get("measured_until")) == dates, way
        assert meta["imported_at"] == meta["started"], way
        prov = rt.run_provenance(run)
        assert "SHA-256 %s" % sha in prov and "a copy kept in the run's folder (source/" in prov, prov
        assert "did not end" not in prov and "conditions at the end" not in prov and "0.0 s measured" not in prov
        assert ("measured (as its file says): %s" % dates[0][:19].replace("T", " ") if dates[0] else
                "measured: unknown (its file doesn't say when it started)") in prov, prov
        assert "imported (this computer's clock): %s" % meta["imported_at"][:19].replace("T", " ") in prov
        # the reply, the record and the provenance say it in one wording
        for line in provenance.imported_lines(meta):
            assert line.split(": SHA-256")[0] in prov
        import h5py
        with h5py.File(str(d / "run.h5"), "r") as f:   # NeXus readers take its file's times, never the import's
            start = f["entry/start_time"][()].decode() if "start_time" in f["entry"] else None
        assert start == dates[0], way


@full
@pytest.mark.parametrize("make", [ppms, messung, us_log, None])
def test_no_import_has_a_clock_of_its_own_beside_its_files(rt, tmp_path, make):
    """F075 class: a run's own t is the time Kelvin measured each point; an import has none, and a column of zeros
    stood beside the file's clock in every export."""
    from labharness import rundata
    if make is None:
        path = tmp_path / "iv.csv"
        path.write_text("V (V),I (A)\n" + "".join("%g,%g\n" % (v / 10, v / 1e3) for v in range(12)), encoding="utf-8")
    else:
        path = make(tmp_path / ("%s.csv" % make.__name__))
    for way, run in imported_ways(rt, path):
        d = rt._run_dir(run)
        assert "t" not in rundata.columns(d).numbers, way
        out = rt.compute(run, "count(i)")
        assert "no column" not in out, out
        from labharness import datatools
        datatools.export_run(rt, run, "csv")
        head = (d / "data.csv").read_text(encoding="utf-8").splitlines()[0]
        assert "t (s)" not in head.split(",") and not head.startswith("i,t,"), head


@full
def test_keep_copy_false_keeps_none_and_says_so(rt, tmp_path):
    from labharness import rundata
    path = ppms(tmp_path / "cool.csv")
    out = rt.import_data(str(path), keep_copy=False)
    d = rt._run_dir(run_of(out))
    assert not (d / "source").exists() and "no copy kept: not asked for" in out
    assert rundata.meta(d)["sources"][0]["copy"] is None


@full
def test_a_file_over_the_copy_limit_is_named_by_its_hash_alone(rt, tmp_path, monkeypatch):
    monkeypatch.setattr(imports, "COPY_MAX", 1000)
    out = rt.import_data(str(ppms(tmp_path / "cool.csv")))
    assert re.search(r"no copy kept: [\d.]+ MB is over the [\d.]+ MB Kelvin keeps beside a run; the SHA-256 names "
                     r"the file", out), out
    assert not (rt._run_dir(run_of(out)) / "source").exists()


# ------------------------------------------------------------------ runtime: a computed run (F076, F022)

GATE = "plan: gate\nsweep: { smu.V: {from: 0, to: 1, points: 5} }\nmeasure: [lockin.X]\nafter: { smu.V: 0 }"


def computed_run(rt):
    from labharness import datatools
    first = re.search(r"run (\S+) done", rt.run(GATE)).group(1)
    second = re.search(r"run (\S+) done", rt.run(GATE)).group(1)
    code = ("import numpy as np\nx = run['smu.V']\ny = runs['%s']['lockin.X'] - runs['%s']['lockin.X']\n"
            "np.savetxt('diff.csv', np.c_[x, y], delimiter=',', header='V,dX', comments='')\n" % (first, second))
    _, text = datatools.run_python(rt, code, [first, second])
    folder = Path(re.search(r"its folder: (.*)", text).group(1))
    out = rt.import_data(str(folder / "diff.csv"), name="diff")
    return run_of(out), out, (first, second), code


@full
def test_a_run_computed_from_simulated_runs_is_simulated_and_its_provenance_names_them(rt):
    from labharness import rundata
    run, out, (first, second), _ = computed_run(rt)
    d = rt._run_dir(run)
    meta = rundata.meta(d)
    assert meta["simulated"] is True and meta["computed"]["simulated_runs"] == sorted([first, second])
    assert rundata.card(d)["simulated"] is True and "simulated" in rt.find_runs(plan="diff")
    assert "SIMULATED DATA: %s were simulated, so these numbers are too" % ", ".join(sorted([first, second])) in out
    prov = rt.run_provenance(run)
    assert "computed, not measured" in prov and "SIMULATED DATA" in prov and first in prov and second in prov
    assert "made_by.py, SHA-256 %s" % meta["computed"]["code"][0]["sha256"] in prov
    assert "measured (as" not in prov and "measured: unknown" not in prov   # computed, never measured


@full
def test_the_rocrate_of_a_computed_run_holds_the_code_that_made_it(rt):
    run, _, (first, second), code = computed_run(rt)
    out = rt.export_crate([run])
    zpath = re.search(r"wrote (\S+\.zip)", out).group(1)
    with zipfile.ZipFile(zpath) as z:
        names = z.namelist()
        meta = json.loads(z.read("ro-crate-metadata.json"))
        raw = z.read("runs/%s/made_by.py" % run)   # the code as it ran (a Windows file's line ends and all)
        assert raw.decode("utf-8").replace("\r\n", "\n") == code
        assert any(n.startswith("runs/%s/source/" % run) for n in names)
    graph = {e["@id"]: e for e in meta["@graph"]}
    made = graph["runs/%s/made_by.py" % run]
    assert "SoftwareSourceCode" in made["@type"] and made["programmingLanguage"] == "Python"
    assert made["sha256"] == hashlib.sha256(raw).hexdigest()
    action = graph["#run-%s" % run]
    assert {"@id": "runs/%s/made_by.py" % run} in action["instrument"]
    assert {"@id": "#run-%s" % first} in action["object"] and "#run-%s" % first in graph   # named, not packaged


@full
def test_a_backup_holds_what_a_runs_record_names_beside_it(rt, tmp_path):
    """Review of 0.3.62 (F022's sibling): Back up copied run.h5, its seal, derived.h5 and notes.jsonl only, so an
    import's source/ copy and a computed run's made_by.py, both named by the sealed run.h5 beside them, were lost with
    the lab PC. F022's fix had gone into the RO-Crate alone."""
    imported = run_of(rt.import_data(str(ppms(tmp_path / "cool.csv"))))
    computed, _, _, _ = computed_run(rt)
    nas = tmp_path / "nas"
    nas.mkdir()
    said = rt.backup_records(str(nas), "human (portal)")
    runs = next((nas / "Kelvin backup").iterdir()) / "runs"
    assert (runs / imported / "source" / "cool.csv").read_bytes() == (tmp_path / "cool.csv").read_bytes(), said
    assert (runs / computed / "made_by.py").read_bytes() == (rt._run_dir(computed) / "made_by.py").read_bytes()
    assert (runs / computed / "source" / "diff.csv").is_file() and "could not be read" not in said, said
    again = rt.backup_records(str(nas), "human (portal)")   # kept as given: never copied again, nor said to differ
    assert "differs" not in again and "files copied" not in again, again


# ------------------------------------------------------------------ class: figure styles (F119)

@full
@pytest.mark.parametrize("style,width,inches,pixels,dpi", [
    ("journal", "", 3.4, (1020, 765), 300),
    ("journal", "double", 7.0, (2100, 1050), 300),
    ("journal", 5, 5.0, (1500, 1125), 300),
    ("slides", "", 8.0, (1600, 900), 200),
])
def test_a_print_style_draws_the_figure_at_its_size_in_points_and_its_png_at_its_dpi(rt, tmp_path, style, width,
                                                                                      inches, pixels, dpi):
    from labharness import datatools
    run = run_of(rt.import_data(str(ppms(tmp_path / "cool.csv")), rename={"r": "R_A"}))
    png, text = datatools.plot_runs(rt, [{"run": run, "y": "R_A"}], style=style, width=width)
    assert struct.unpack(">II", png[16:24]) == pixels
    phys = png.index(b"pHYs")
    assert struct.unpack(">IIB", png[phys + 4:phys + 13]) == (round(dpi / 0.0254), round(dpi / 0.0254), 1)
    saved = re.search(r"saved: (\S+\.png); (\S+\.svg); (\S+\.pdf)", text)
    assert saved, text   # PNG, SVG and PDF, for print
    svg = Path(saved.group(2)).read_text(encoding="utf-8")
    assert svg.split(">")[0].count('width="%gin"' % inches) == 1
    assert "#5f6b78" not in svg and "#e3e7ec" not in svg   # no grey text, no grid
    pdf = Path(saved.group(3)).read_bytes()
    w = inches * 72
    box = re.search(rb"/MediaBox \[0 0 ([\d.]+) ([\d.]+)\]", pdf)
    assert float(box.group(1)) == pytest.approx(w, abs=0.01)
    assert "style: %s, %g in wide" % (style, inches) in text
    assert "R_A (Ω) vs temperature (K)" in text   # 0.3.61's units and labels, as before


@full
def test_the_default_style_is_the_screens_figure_as_before(rt, tmp_path):
    from labharness import datatools
    run = run_of(rt.import_data(str(ppms(tmp_path / "cool.csv"))))
    png, text = datatools.plot_runs(rt, [{"run": run, "y": "r"}], formats=["png", "svg"])
    assert struct.unpack(">II", png[16:24]) == (960, 600) and b"pHYs" not in png[:100]
    svg = Path(re.search(r"(\S+\.svg)", text).group(1)).read_text(encoding="utf-8")
    assert 'width="960" height="600"' in svg and "#e3e7ec" in svg and "style:" not in text


@full
def test_a_style_is_kept_with_the_figure_and_rebuild_figure_draws_it_in_another(rt, tmp_path):
    from labharness import datatools
    run = run_of(rt.import_data(str(ppms(tmp_path / "cool.csv"))))
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "r"}], style="journal")
    record = re.search(r"its record: (\S+)\.json", text).group(1)
    kept = json.loads((Path(rt.data_dir) / "figures" / (record + ".json")).read_text(encoding="utf-8"))
    assert (kept["spec"]["style"], kept["spec"]["width"]) == ("journal", 3.4)
    png, again = datatools.rebuild_figure(rt, record)
    assert struct.unpack(">II", png[16:24]) == (1020, 765) and "style: journal" in again
    png, slides = datatools.rebuild_figure(rt, record, style="slides")
    assert struct.unpack(">II", png[16:24]) == (1600, 900) and "style: slides" in slides
    with pytest.raises(datatools.ToolError, match="style is default, journal, slides"):
        datatools.plot_runs(rt, [{"run": run, "y": "r"}], style="nature")
    with pytest.raises(datatools.ToolError, match="width and height go with style journal or slides"):
        datatools.plot_runs(rt, [{"run": run, "y": "r"}], style="default", width="single")
    _, alone = datatools.plot_runs(rt, [{"run": run, "y": "r"}], width="8.6 cm")   # a size alone is for print (0.3.63)
    assert "style: journal" in alone, alone


@full
def test_the_tools_take_what_the_runtime_takes(rt, tmp_path):
    """The MCP tools (the portal's chats and every agent call them) pass x, rename, analysis, pair_on and keep_copy to
    the import, and style and width to plot_runs and rebuild_figure, as the runtime takes them."""
    pytest.importorskip("mcp")
    import anyio
    from mcp import Client
    from labharness.agent.server import build_server
    a, b = ppms(tmp_path / "a.csv"), messung(tmp_path / "b.csv")

    async def calls():
        async with Client(build_server(rt)) as client:
            async def text(name, args):
                r = await client.call_tool(name, args)
                return "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")
            out = [await text("import_data", {"paths": "%s;%s" % (a, b), "pair_on": "temperature", "keep_copy": False,
                                              "rename": {"a.r": "R_A", "b.r": "R_B"},
                                              "analysis": {"type": "R(T)", "x": "temperature"}})]
            out.append(await text("plot_runs", {"curves": [{"run": "last", "y": "R_A"}], "style": "journal",
                                                "width": "double"}))
            screen = await text("plot_runs", {"curves": [{"run": "last", "y": "R_B"}]})
            out.append(await text("rebuild_figure", {"figure": re.search(r"its record: (\S+)\.json", screen).group(1),
                                                     "style": "slides"}))
            return out
    imported, journal, slides = anyio.run(calls)
    assert "columns time, R_A, uhrzeit, R_B" in imported and "no copy kept: not asked for" in imported, imported
    assert "style: journal, 7 in wide" in journal and "style: slides, 8 in wide" in slides, (journal, slides)


# ------------------------------------------------------------------ Ngozi's journeys

@full
def test_journey_the_ppms_csv_with_date_time_and_units_in_its_headers(rt, tmp_path):
    """Ngozi: sampleA_RT_cooldown_PPMS.csv was analysed against its clock ('relaxes exponentially, τ = 2.585 ks'),
    its columns named samplea_rt_cooldown_ppms.temperature; now its R is told against T, by short names."""
    out = rt.import_data(str(ppms(tmp_path / "sampleA_RT_cooldown_PPMS.csv")), name="sampleA R(T) cooldown 2019")
    assert re.search(r"77 points of temperature \(K\), columns time, r$", out.splitlines()[0]), out
    assert re.match(r"x: temperature \(K\), which moves one way through the file, from (39\.9|40)", out.splitlines()[1])
    assert "measured (as its file says): 2019-03-14 23:40:00 to 2019-03-15 00:56:00" in out
    assert "1 of 77 rows of status holds other text" in out
    assert re.search(r"assessment: [rR] rises with temperature", out) and "τ" not in out.split("assessment:")[1]
    data = rt.run_data(run_of(out), ["temperature", "r"], 3)
    assert "temperature" in data and "time" not in data.splitlines()[-1], data


@full
def test_journey_the_european_csv(rt, tmp_path):
    """Ngozi: Probe_B7_RT_Messung.csv (semicolons, decimal commas, 05.04.2019 day first, German headers)."""
    out = rt.import_data(str(messung(tmp_path / "Probe_B7_RT_Messung.csv")))
    assert "77 points of temperature (K), columns uhrzeit, r" in out
    assert "measured (as its file says): 2019-04-05 10:15:30 to 2019-04-05 11:31:30" in out
    assert "datum and uhrzeit, as seconds from 2019-04-05 10:15:30" in out


@full
def test_journey_the_us_dated_log(rt, tmp_path):
    """Ngozi: MR_2K_log_US.csv, M/D/YYYY h:mm:ss AM/PM across midnight, the field in Oe: on the field, month first."""
    out = rt.import_data(str(us_log(tmp_path / "MR_2K_log_US.csv")))
    assert "73 points of field (Oe), columns timestamp, temperature, rxx, ryx" in out
    assert "measured (as its file says): 2019-03-04 23:52:00 to 2019-03-05 00:16:00" in out
    assert "rxx [quadratic]" in out and "at field" in out


@full
def test_journey_side_by_side_across_dates_refused_then_paired_on_temperature(rt, tmp_path):
    """Ngozi: A and B7 imported 'side by side' were paired on elapsed seconds from 2019-03-14 and 2019-04-05, and
    T_A - T_B7 ran from -38 to +38 K."""
    a, b = ppms(tmp_path / "sampleA_RT_cooldown_PPMS.csv"), messung(tmp_path / "Probe_B7_RT_Messung.csv")
    out = rt.import_data("%s;%s" % (a, b), name="A and B7 together")
    assert out.startswith("not imported: these files' clocks start at different times") and \
        "2019-03-14 23:40:00" in out and "2019-04-05 10:15:30" in out and "pair_on: 'temperature'" in out, out
    assert "A_and_B7_together" not in rt.list_runs(20)
    out = rt.import_data("%s;%s" % (a, b), name="A and B7 on T", pair_on="temperature",
                         rename={"samplea_rt_cooldown_ppms.r": "R_A", "probe_b7_rt_messung.r": "R_B7"})
    run = run_of(out)
    assert "columns time, R_A, uhrzeit, R_B7" in out and "paired on temperature" in out
    diff = rt.compute(run, "R_A - R_B7")   # 12.5 + 2.1e-3 T² - (8.75 + 3.4e-3 T²): 3.75 at 0 K, 1.67 at 40 K
    lo = float(re.search(r"min (-?[\d.]+)", diff).group(1))
    hi = float(re.search(r"max (-?[\d.]+)", diff).group(1))
    assert 1.6 < lo < 1.8 and 3.6 < hi < 3.8, diff
    assert "measured (as their files say): sampleA_RT_cooldown_PPMS.csv 2019-03-14 23:40:00 to 2019-03-15 " \
           "00:56:00; Probe_B7_RT_Messung.csv 2019-04-05 10:15:30 to 2019-04-05 11:31:30" in out


@full
def test_journey_renamed_columns_in_an_expression_and_a_figure(rt, tmp_path):
    """Kenji and Ngozi: 'pp_sampleb_2026_12_16.x_scan1' repeated 3 to 6 times in every expression, and a report's
    panel title cut at 'samplea_rt_cooldown_ppms.temperature vs ti…'."""
    from labharness import datatools
    out = rt.import_data(str(ppms(tmp_path / "sampleA_RT_cooldown_PPMS.csv")), rename={"r": "R_A",
                                                                                       "temperature": "T"})
    run = run_of(out)
    assert "77 points of T (K), columns time, R_A" in out
    norm = rt.compute(run, "R_A / interp(2, T, R_A)")
    assert "no column" not in norm and "R_A" in norm, norm
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "R_A"}])
    assert text.startswith("Plot: R_A (Ω) vs T (K)"), text
    charts = rt._collector().run(run, []).charts
    assert all("samplea" not in c.title for c in charts) and any(c.title == "R_A vs T" or "R_A" in c.title
                                                                 for c in charts)


@full
def test_journey_x_T_analysed_against_T(rt, tmp_path):
    """Ngozi (shared with the analysis workstream, F116): x said at import is the run's axis, the analysis's x and
    the plots' and fits' default; the clock stays a column and the analysis type is kept for the analysis."""
    from labharness import datatools, rundata
    path = tmp_path / "steady_log.csv"
    # T moves one way but so does a heater's power: two sweeps, so without x the import asks
    rows = {"T (K)": [40.0 - 0.5 * k for k in range(40)], "P (W)": [0.01 * (40 - k) for k in range(40)],
            "R (Ohm)": [12.5 + 2.1e-3 * (40.0 - 0.5 * k) ** 2 for k in range(40)]}
    path.write_text(dated(rows), encoding="utf-8")
    asked = rt.import_data(str(path))
    assert "which column is x? It is the file's clock, time (s), for now, and temperature (K) and p (W) each move " \
           "one way through it" in asked
    out = rt.import_data(str(path), analysis={"type": "R(T)", "x": "T"})
    run = run_of(out)
    meta = rundata.meta(rt._run_dir(run))
    assert meta["analysis"] == {"type": "R(T)", "x": "temperature"} and meta["import"]["how"] == "asked"
    assert [a["key"] for a in rundata.load(rt._run_dir(run), with_rows=False).columns["axes"]] == ["temperature"]
    assert "r [quadratic]" in out and out.splitlines()[1].startswith("x: temperature (K), as asked (its clock is kept")
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "r"}])
    assert "vs temperature (K)" in text.splitlines()[0]
    fit = datatools.fit_run(rt, run, "quadratic", y="r")[1]
    assert "temperature" in fit


@full
def test_journey_sha256_and_measured_time_in_provenance(rt, tmp_path):
    """Ngozi: provenance gave 'when: 2026-12-23 10:24:48 to 10:24:48, 0.0 s measured', 'not kept (the run did not
    end)' on a done run, no copy and no hash of the file; NeXus start_time the import's."""
    path = ppms(tmp_path / "sampleA_RT_cooldown_PPMS.csv")
    run = run_of(rt.import_data(str(path)))
    prov = rt.run_provenance(run)
    assert "measured (as its file says): 2019-03-14 23:40:00 to 2019-03-15 00:56:00" in prov
    assert "SHA-256 %s" % hashlib.sha256(path.read_bytes()).hexdigest() in prov
    assert "did not end" not in prov and "0.0 s measured" not in prov
    assert "x: temperature (the one column that moved one way through the file); the file's clock is column time" in prov


# ------------------------------------------------------------------ each finding

def test_f020_two_files_are_never_merged_on_elapsed_time_from_different_start_dates(tmp_path):
    """Ngozi, F020: import_data of sampleA_RT_cooldown_PPMS.csv and Probe_B7_RT_Messung.csv merged them on elapsed
    seconds from 2019-03-14 and 2019-04-05 without a warning."""
    a, b = imports.read(ppms(tmp_path / "a.csv")), imports.read(messung(tmp_path / "b.csv"))
    with pytest.raises(imports.DataError, match="clocks start at different times"):
        imports.assemble([a, b])


def test_f040_side_by_side_is_paired_on_temperature_when_asked(tmp_path):
    """Ngozi, F040: rows at completely different temperatures sat side by side; pairing on temperature puts each
    of B7's values at A's temperatures."""
    a, b = imports.read(ppms(tmp_path / "a.csv")), imports.read(messung(tmp_path / "b.csv"))
    out = imports.assemble([a, b], pair_on="temperature")
    tb = imports.assemble([b])   # B7 alone, on its own temperature
    rb = out.columns["b.r"][1]
    for t, v in zip(out.x, rb):
        if v == v:
            assert abs(v - imports._interp([t], tb.x, tb.columns["r"][1])[0]) < 1e-9


@full
def test_f042_an_imports_provenance_keeps_a_copy_and_the_sha256_of_its_file(rt, tmp_path):
    """Ngozi, F042: the run folder held run.h5 and its seal only; meta_json 'imported': [path]."""
    path = ppms(tmp_path / "sampleA_RT_cooldown_PPMS.csv")
    run = run_of(rt.import_data(str(path)))
    d = rt._run_dir(run)
    assert (d / "source" / "sampleA_RT_cooldown_PPMS.csv").read_bytes() == path.read_bytes()
    import h5py
    with h5py.File(str(d / "run.h5"), "r") as f:
        meta = json.loads(f.attrs["meta_json"])
        assert f["entry/start_time"][()].decode() == "2019-03-14T23:40:00.000"
    assert meta["source_sha256"] == [hashlib.sha256(path.read_bytes()).hexdigest()]


@full
def test_f074_an_imports_provenance_gives_its_measurement_time_and_never_calls_it_unended(rt, tmp_path):
    """Ngozi, F074: run_provenance said 'when (this computer's clock): 2026-12-23 10:24:48 to 10:24:48' and 'not
    kept (the run did not end)' for a done run measured 2019-03-14."""
    prov = rt.run_provenance(run_of(rt.import_data(str(ppms(tmp_path / "a.csv")))))
    assert "measured (as its file says): 2019-03-14 23:40:00" in prov and "when (this computer's clock)" not in prov
    assert "did not end" not in prov and "an import touches no instrument" in prov


@full
def test_f075_an_imported_run_has_no_t_column_of_zeros(rt, tmp_path):
    """Ngozi, F075: get_run_data and data.csv of the MR log read 'i,t,timestamp,...' with t = 0 on every row."""
    from labharness import datatools
    run = run_of(rt.import_data(str(us_log(tmp_path / "MR_2K_log_US.csv"))))
    head = next(line for line in rt.run_data(run, None, 3).splitlines() if line.startswith("i,"))
    assert ",t," not in head + "," and "timestamp" in head, head
    datatools.export_run(rt, run, "csv")
    assert "t (s)" not in (rt._run_dir(run) / "data.csv").read_text(encoding="utf-8").splitlines()[0].split(",")


@full
def test_f076_a_run_computed_from_simulated_runs_is_marked_simulated(rt):
    """Priya, F076: run_python's Q_vs_n.csv from two simulated resonator runs imported as simulated: False."""
    from labharness import rundata
    run, _, _, _ = computed_run(rt)
    import h5py
    with h5py.File(str(rt._run_dir(run) / "run.h5"), "r") as f:
        assert bool(f.attrs["simulated"]) is True
    assert rundata.meta(rt._run_dir(run))["lab"].startswith("computed by run_python")


@full
def test_f106_imported_columns_have_short_names_and_can_be_renamed(rt, tmp_path):
    """Kenji, F106: 'pp_sampleb_2026_12_16.x_scan1' had to be repeated 3 to 6 times in every fit or plot."""
    path = tmp_path / "pp_sampleB_2026_12_16.csv"
    path.write_text("stage position (mm),X_scan1 (uV),X_scan2 (uV)\n" + "".join(
        "%g,%g,%g\n" % (25 + 0.01 * k, math.exp(-k / 10), 1.1 * math.exp(-k / 10)) for k in range(30)),
        encoding="utf-8")
    out = rt.import_data(str(path), rename={"x_scan1": "s1", "x_scan2": "s2"})
    assert out.splitlines()[0].endswith("points of stage_position (mm), columns s1, s2"), out
    assert "no column" not in rt.compute(run_of(out), "(s1 + s2) / 2")


@full
def test_f117_a_single_files_columns_carry_no_file_name_into_outputs(rt, tmp_path):
    """Ngozi, F117: 'samplea_rt_cooldown_ppms.temperature', 'probe_b7_rt_messung.r' cluttered every output and a
    report's panel title was cut at 'samplea_rt_cooldown_ppms.temperature vs ti…'."""
    out = rt.import_data(str(ppms(tmp_path / "sampleA_RT_cooldown_PPMS.csv")))
    assert "samplea_rt_cooldown_ppms." not in out
    charts = rt._collector().run(run_of(out), []).charts
    assert charts and all("samplea_rt_cooldown_ppms" not in c.title for c in charts)


@full
def test_f022_the_rocrate_of_a_run_python_run_holds_made_by_py(rt):
    """Priya, F022: export_crate listed only runs/<id>/run.h5 and its seal for a run computed by run_python; its
    made_by.py, 'kept beside it', was left out, and ro-crate-metadata.json named neither."""
    run, _, _, _ = computed_run(rt)
    zpath = re.search(r"wrote (\S+\.zip)", rt.export_crate([run])).group(1)
    with zipfile.ZipFile(zpath) as z:
        assert "runs/%s/made_by.py" % run in z.namelist()
        assert "made_by.py" in z.read("ro-crate-metadata.json").decode("utf-8")


def test_a_models_bare_name_that_is_a_column_too_is_a_parameter_and_col_names_the_column():
    """Review of 0.3.62: with bare names, 'a*x + b' read an import's field column b as the parameter b. Since 0.3.64
    (Elena, F002) a bare name is always a parameter, said in one line, never refused."""
    pytest.importorskip("numpy")
    from labharness import fitting
    m = fitting.expression_model("a*x + b", ["time", "r", "b"], "temperature")
    assert (m.params, m.columns) == (("a", "b"), ())
    assert m.said == ('b is fitted as a parameter, not read as the run\'s column (write col("b") for the column)',)
    assert fitting.expression_model("a*x + b0", ["time", "r", "b"], "temperature").params == ("a", "b0")
    m = fitting.expression_model('a*x + c*col("b")', ["time", "r", "b"], "temperature")
    assert (m.params, m.columns) == (("a", "c"), ("b",))
    assert fitting.expression_model("a*x + c*lockin.X", ["lockin.X"], "smu.V").columns == ("lockin.X",)   # as before
    with pytest.raises(fitting.FitError, match=r'col\("field"\): the run has no such column'):
        fitting.expression_model('a*x + c*col("field")', ["b"], "temperature")


@full
def test_a_fit_never_holds_a_parameter_at_a_bare_columns_values(rt, tmp_path):
    """Review of 0.3.62: rt_field.csv (T, R = 5 + 0.25 T, a field B) fitted 'a*x + b' on r gave 'a = 0.4095 ± 0.0071',
    R² 0.545, one parameter, kept: b was the field column. On 0.3.61, a = 0.25 and b = 5."""
    from labharness import datatools
    path = tmp_path / "rt_field.csv"
    temps = [40.0 - 0.5 * k for k in range(60)]
    path.write_text(dated({"T (K)": temps, "R (Ohm)": [5 + 0.25 * t for t in temps],
                           "B (T)": [0.5 + wobble(k, 1e-4) for k in range(60)]}), encoding="utf-8")
    run = run_of(rt.import_data(str(path)))
    out = datatools.fit_run(rt, run, "a*x + b", y="r")[1]   # b the parameter, said (0.3.64: no refusal)
    assert abs(float(re.search(r"\bb = ([\d.]+)", out).group(1)) - 5) < 1e-3, out
    assert 'b is fitted as a parameter, not read as the run\'s column (write col("b") for the column)' in out, out
    out = datatools.fit_run(rt, run, "a*x + b0", y="r")[1]
    a = float(re.search(r"\ba = ([\d.]+)", out).group(1))
    b0 = float(re.search(r"\bb0 = ([\d.]+)", out).group(1))
    assert abs(a - 0.25) < 1e-4 and abs(b0 - 5) < 1e-3, out
    out = datatools.fit_run(rt, run, 'a*x + c*col("b")', y="r")[1]   # the column, as asked
    assert abs(float(re.search(r"\bc = ([\d.]+)", out).group(1)) - 10) < 0.01, out


@full
def test_f119_plot_runs_draws_a_journal_figure_at_3_4_inches(rt, tmp_path):
    """Ngozi, F119: the SVG was width=960 height=600 with text fill #5f6b78 and grid lines; plot_runs took no size,
    font or style."""
    from labharness import datatools
    run = run_of(rt.import_data(str(ppms(tmp_path / "a.csv"))))
    _, text = datatools.plot_runs(rt, [{"run": run, "y": "r"}], style="journal")
    svg = Path(re.search(r"(\S+\.svg)", text).group(1)).read_text(encoding="utf-8")
    head = svg.split(">")[0]
    assert 'width="3.4in"' in head and 'viewBox="0 0 244.8 183.6"' in head
    assert 'fill="#000000"' in svg and "#5f6b78" not in svg and "#e3e7ec" not in svg
    assert re.search(r'<text[^>]*font-size="8.0"', svg)
