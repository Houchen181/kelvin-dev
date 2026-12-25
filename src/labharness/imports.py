"""Data Kelvin didn't measure, made into a run, so Kelvin's own tools work on it (describe_run, get_run_data,
compute, look_at, plot_runs, fit_run, run_python, reports, the automatic fits):
- tables: CSV, TSV and text, with or without a header row or a row of units, after a preamble of the instrument's
  settings, with dates and times (as seconds from the first), a decimal comma, and text columns (left out, and said);
  a long table of a 2-D scan (x, y, value rows) becomes a 2-D run;
- Excel workbooks (.xlsx): the first sheet with numbers, or an Arbin export's Channel sheets;
- makers' files: BioLogic's EC-Lab .mpt and .mpr, Gamry's .dta, Arbin's CSV and Excel exports, LabVIEW's measurement
  files (.lvm) and NI's TDMS (.tdms: read with npTDMS, which Kelvin installs on demand) (importers/), and
  LightField's .spe spectra;
- MATLAB's .mat files, read by Kelvin itself (matfile.py): a Special Measure run as its scan lays it out
  (importers/specialmeasure.py: x its inner loop's set channel, its outer loop a 2-D scan's slow axis), else the
  file's numeric variables as a .npz's arrays;
- NumPy's .npy and .npz, and TIFF images: an array of numbers, a table, or camera frames (a frame or a stack of them,
  one point per frame, which look_at shows).

Several files with the same x values go into one run side by side, to compare, normalise or subtract; files on their
elapsed seconds whose dates don't say they started together (different, or not given) only on a column they share
(assemble). Every import's columns are named and its x chosen in one place (assemble), and each file it read is kept
by the SHA-256 of the bytes it was read from, its own dates and a copy (read_kept, keep_copies).

Only numbers are read: a file's words never reach the model except as column names (letters, digits and _), and the
units of its columns (a few characters of a unit's own). What a maker's file says about how it was measured reaches
the model only as Kelvin's own words for it (a technique's name, when it started, an electrode's area)."""
from __future__ import annotations

import contextlib
import contextvars
import csv
import functools
import os
import re
import stat
import struct
import zlib
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

MAX_BYTES = 200 * 2 ** 20
MAX_ROWS = 200000
MAX_FRAMES = 5000
UNIT = re.compile(r"^(.*?)\s*[\(\[]\s*([^\)\]]{1,20})\s*[\)\]]\s*$")   # "Wavelength (nm)", "Intensity [counts]"
DATA_SUFFIXES = (".csv", ".tsv", ".txt", ".dat", ".asc", ".xlsx", ".xlsm", ".mpt", ".mpr", ".dta", ".npy", ".npz",
                 ".tif", ".tiff", ".spe", ".lvm", ".tdms", ".mat")
# a folder's files that are no data, never read for an import (and named as such): every other one is tried, a .log or
# an .out as the text table it may be
NOT_DATA = (".h5", ".hdf5", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".zip", ".7z", ".docx",
            ".doc", ".pptx", ".ppt", ".opj", ".opju", ".py", ".ipynb", ".m", ".md", ".json", ".yaml", ".yml", ".exe",
            ".dll", ".lnk", ".ini", ".html", ".htm", ".xml", ".vi", ".lvproj", ".sha256", ".lock")
WHAT = ("tables (CSV, TSV, text, Excel .xlsx), BioLogic's .mpt and .mpr, Gamry's .dta, Arbin's CSV and Excel "
        "exports, LabVIEW's .lvm and TDMS (.tdms, with npTDMS installed), LightField's .spe, MATLAB's .mat (Special "
        "Measure's runs too), NumPy's .npy and .npz, and TIFF images")


class DataError(ValueError):
    """Not imported: the message says why (in words for the model and the person)."""


@dataclass
class Table:
    name: str                                     # the file's, as a column prefix
    x_key: str
    x_unit: str
    x: List[float]
    columns: Dict[str, Tuple[str, List[float]]] = field(default_factory=dict)   # key: (unit, values)
    notes: List[str] = field(default_factory=list)
    outer: Optional[Tuple[str, str, List[float]]] = None   # a 2-D table's slow axis: key, unit, its value at each row
    frames: Optional[Tuple[str, str, List[Any]]] = None    # camera frames, one per point: key, unit, the 2-D arrays
    # whether Kelvin's automatic fits suit it: they are made for its sweeps, and mislead on a voltammogram, an
    # impedance spectrum, a cycler's record or a stack of frames (fit_run fits those with a model a person chooses)
    fits: bool = True
    started: Optional[datetime] = None   # when it was measured: the first date and time of its x (or a column of them)
    ended: Optional[datetime] = None     # and its last
    clock: str = ""                      # the key of the file's own clock (its dates or times as seconds), if it has one
    # what assemble decided, for the reply and the run's record: the line that says how x was chosen (or asks which),
    # how x was chosen (asked, one column moved one way, the file's), the names asked for, and how files were paired
    lead: List[str] = field(default_factory=list)
    how_x: str = ""
    renamed: Dict[str, str] = field(default_factory=dict)
    paired_on: str = ""
    # the columns that tell the files' time (a clock, an elapsed time x was moved off), by their names in the run: kept
    # as columns, never a reading (the run's measures mark them: rundata.readings)
    clocks: List[str] = field(default_factory=list)
    day: Optional[str] = None            # the day it was measured, where its file gives that alone (EC-Lab's .mpr)


def converted(table: Table, conversions: Sequence[Any]) -> Table:
    """An import's x as this lab declared it (units.conversion_for: a stage's position in mm as a delay in ps): the
    converted values its x, so its automatic fit, plots, reports and exports are in ps; the file's column kept beside
    it, never a reading. Any other table as it was (Kenji: tau 1.78 mm, an expression in every call)."""
    from . import units
    c = units.conversion_for(table.x_key, table.x_unit, conversions)
    if c is None or table.frames or c.key in table.columns or not table.x:
        return table
    old, unit = table.x_key, table.x_unit
    table.columns = dict([(old, (unit, list(table.x)))] + list(table.columns.items()))
    table.clocks = list(table.clocks) + [old]   # kept as a column, never a reading to fit or plot
    table.x, table.x_key, table.x_unit = c.apply(list(table.x)), c.key, c.unit
    said = "x: %s, as this lab declared it; %s (%s) kept as a column" % (c.words(), old, unit)
    lead = [i for i, line in enumerate(table.lead) if str(line).startswith("x: ")]
    if lead:   # the reply's x line says the delay, never the position it was asked by
        table.lead[lead[0]] = said
    else:
        table.lead = [said] + list(table.lead)
    return table


def key_of(text: Any, fallback: str) -> str:
    """A column's name as compute takes it: letters, digits and _, starting with a letter, at most 40 long."""
    key = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_]+", "_", str(text or "").strip())).strip("_").lower()[:40]
    key = key.strip("_") or fallback
    return key if key[0].isalpha() else "f_" + key


def column_key(name: Any, fallback: str) -> str:
    """key_of, keeping what a column's symbols say: -Im(Z) is minus_im_z, |Z| abs_z, <I> i_mean."""
    text = str(name or "").strip()
    text = re.sub(r"\|([^|]+)\|", r"abs_\1", text)
    text = re.sub(r"<([^<>]+)>", r"\1_mean", text)
    text = re.sub(r"^[-−]\s*(?=[A-Za-z(])", "minus_", text)
    return key_of(text, fallback)


def header_key(name: Any, unit: str, fallback: str) -> str:
    """column_key of a header's name with its unit: a temperature's T (T (K), T_mK, T (°C)) is temperature, where its
    key t sat beside Kelvin's own t, each point's time, and read as it. A T in seconds (Gamry's) stays t."""
    if str(name or "").strip() in ("T", "t") and unit:
        from .units import _name, split
        parts = split(_name(unit))
        if unit == "°C" or (parts is not None and parts[1] == "K"):
            return "temperature"
    return column_key(name, fallback)


# ------------------------------------------------------------------ units

# units as columns' headers write them ("time/s", "(sec)"), and the few written another way
UNITS = {"s", "ms", "us", "µs", "ns", "min", "h", "sec", "secs", "V", "mV", "uV", "µV", "kV", "A", "mA", "uA", "µA",
         "nA", "pA", "K", "mK", "°C", "C", "mC", "Oe", "T", "mT", "G", "Hz", "kHz", "MHz", "GHz", "Ohm", "ohm", "Ω",
         "kOhm", "MOhm", "mOhm", "Ohm-1", "S", "mS", "uS", "µS", "deg", "°", "rad", "%", "m", "cm", "mm", "um", "µm",
         "nm", "W", "mW", "uW", "µW", "dB", "dBm", "a.u.", "au", "arb.u.", "counts", "cps", "Pa", "kPa", "mbar", "bar",
         "Torr", "Ah", "mAh", "A.h", "mA.h", "Wh", "mWh", "W.h", "mW.h", "F", "mF", "uF", "µF", "nF", "pF", "µF-2",
         "Ohm.cm", "Ohm.cm²", "mS/cm", "V/s", "mV/s", "A/cm²", "mA/cm²", "cm²", "cm^2", "g", "mg", "eV", "meV",
         "L", "mL", "ppm", "1/s", "ps", "fs", "pW", "nW", "fW", "pm", "THz", "nT", "µT", "uT", "nV", "pV", "fA",
         "GOhm", "mHz", "ks"}
# an SI prefix a header's unit after an _ may carry (delay_ps, power_nW: _prefixed), and the units it may prefix; never
# P, E or T (a temp_PT is no petatesla), a THz the one T kept (UNITS)
_PREFIXES = "fpnuµmkMG"
_PREFIXED = {"s", "V", "A", "W", "Hz", "m", "K", "T", "Ω", "F", "S", "g", "Pa", "eV", "J"}
_SAME = {"sec": "s", "secs": "s", "seconds": "s", "ohm": "Ohm", "ohms": "Ohm", "Ω": "Ohm", "°": "deg",
         "degree": "deg", "degrees": "deg", "Deg": "deg", "mA.h": "mAh", "A.h": "Ah", "W.h": "Wh", "mW.h": "mWh",
         "cm^2": "cm²", "us": "µs", "uV": "µV", "uA": "µA", "uS": "µS", "um": "µm", "uW": "µW", "uF": "µF",
         "au": "a.u.", "degC": "°C", "℃": "°C", "degF": "°F", "deg C": "°C"}
_UNIT_TEXT = re.compile(r"^[A-Za-zµ°%Ω²³·.\-/^*0-9]{1,12}$")
# a unit after the column's name, as BioLogic writes them ("Ewe/V", "Q charge/discharge/mA.h"), longest first
_SLASHED = sorted(UNITS, key=len, reverse=True)
# or after an _, as a script's header writes it (stage_position_mm, lockin_X_V): an SI unit only, so a name's last
# word (Vg_min, photon_counts) stays the name's
_UNDERSCORED = re.compile(r"^(.+?)_+([A-Za-zµΩ]{1,4})$")
# a one-letter unit after an _ is more often a symbol's index (R_s a sheet resistance, n_s a sheet density, V_T a
# threshold voltage, f_T, R_K, rho_s): it is read after the symbol it is the unit of (B_T, T_K, t_s, P_W), or after a
# word (heater_W, sample_K, lockin_X_V), never T after a word, a temperature's symbol too (sample_T, mxc_T). (A lock-in's
# X_V stays x_v: read as X in V it would be the column x, which an expression reads as its x values)
_SYMBOL_UNIT = {"B": "T", "T": "K", "t": "s", "P": "W"}
_GREEK = {"alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta", "iota", "kappa", "lambda", "omicron",
          "rho", "sigma", "tau", "upsilon", "phi", "chi", "psi", "omega"}


def unit_of(text: Any) -> str:
    """A unit as Kelvin keeps it: a few characters of a unit's own (anything else is no unit: a file's words never
    pass as one), the few written another way in Kelvin's way ("sec" is s, "ohm" Ohm)."""
    text = str(text or "").strip().strip("()[]").strip()
    if not text or not _UNIT_TEXT.match(text) or text.replace(".", "").replace("-", "").isdigit():
        return ""
    return _SAME.get(text, text)


_TEMPERATURE_NAME = re.compile(r"^(t|temp|temperature|temperatur|.*_temp|.*_t)$", re.I)
# a lock-in's outputs: X_V is X in volts, kept as x_v (x alone is what an expression reads as its x values)
_CHANNELS = {"X", "Y", "R"}


def split_unit(title: Any) -> Tuple[str, str]:
    """A column's header as (name, unit): "Wavelength (nm)", "I [nA]", "Ewe/V", delay_ps and a lock-in's X_V carry
    their units; a temperature's C is °C ("T [C]"), never coulombs."""
    name, unit = _split_unit(title)
    if unit == "C" and _TEMPERATURE_NAME.match(name.strip()):
        unit = "°C"
    return name, unit


def _split_unit(title: Any) -> Tuple[str, str]:
    title = str(title or "").strip()
    m = UNIT.match(title)
    if m and unit_of(m.group(2)):
        return m.group(1).strip(), unit_of(m.group(2))
    for u in _SLASHED:
        if title.endswith("/" + u) and len(title) > len(u) + 1:
            return title[:-len(u) - 1].strip(), unit_of(u)
    tail = _UNDERSCORED.match(title) if m is None else None
    if tail and tail.group(2).upper() == "V" and tail.group(1).upper() in _CHANNELS:   # x_v as X_V (Kenji, F014)
        return title, "V"
    if tail and tail.group(2) == "C" and _TEMPERATURE_NAME.match(tail.group(1)):   # T_C as T [C]: °C
        return tail.group(1), "°C"
    if tail and _unit_after(tail.group(1), tail.group(2)):
        return tail.group(1), unit_of(tail.group(2))
    return (m.group(1).strip() if m else title), ""


def _prefixed(unit: str) -> bool:
    """Whether a header's last part is an SI unit with a prefix a lab writes (_PREFIXES, _PREFIXED): delay_ps, power_nW
    and field_nT are in ps, nW and nT. UNITS had ns but no ps, so an ultrafast lab's delay_ps imported "(no unit)" and
    its decay went unseen (Kenji, F157, F181)."""
    from .units import _name, split
    parts = split(_name(unit))
    return parts is not None and len(unit) > 1 and unit[0] in _PREFIXES and parts[1] in _PREFIXED


def _unit_after(name: str, unit: str) -> bool:
    """Whether a header's last part after an _ is its unit (split_unit): an SI unit; one letter long only after the
    symbol it is the unit of (B_T), or after a word of three letters or more that isn't a Greek letter's name, and
    never T there (_SYMBOL_UNIT). A single A, C or G is more often a name's (R_A)."""
    from .units import _name, split
    if not (unit in UNITS or _prefixed(unit)) or split(_name(unit_of(unit))) is None:
        return False
    if len(unit) > 1 or _SYMBOL_UNIT.get(name) == unit:
        return True
    return unit in ("V", "K", "s", "W") and len(name.replace("_", "")) >= 3 and \
        name.split("_")[0].lower() not in _GREEK


# ------------------------------------------------------------------ cells: numbers, dates and times

_MISSING = {"", "-", "--", "na", "n/a", "#n/a", "null", "none", "#div/0!", "#value!", "#ref!", "#num!", "#name?",
            "#null!", "nil"}
_TIME = r"(?:[T ]+(\d{1,2}):(\d{2})(?::(\d{2}(?:[.,]\d*)?))?\s*([AaPp][Mm])?)?"
_YMD = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})" + _TIME + r"\s*(Z|[+-]\d{2}:?\d{2})?$")   # ISO 8601's offset
_DMY = re.compile(r"^(\d{1,2})([/.-])(\d{1,2})\2(\d{4}|\d{2})" + _TIME + "$")
_HMS = re.compile(r"^(\d{1,3}):(\d{2})(?::(\d{2}(?:[.,]\d*)?))?\s*([AaPp][Mm])?$")
_DHMS = re.compile(r"^(\d{1,3}):(\d{1,2}):(\d{2}):(\d{2}(?:[.,]\d*)?)$")   # day:hours:minutes:seconds (IRIG)


def number_of(cell: Any, comma: bool = False) -> Optional[float]:
    """A cell's number, or None. comma: the file may write a decimal comma ("1,5" is 1.5)."""
    if isinstance(cell, bool):
        return float(cell)
    if isinstance(cell, (int, float)):
        return float(cell)
    if not isinstance(cell, str):
        return None
    s = cell.strip().replace("−", "-")
    if not s or "_" in s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    if comma and s.count(",") == 1 and "." not in s:
        try:
            return float(s.replace(",", "."))
        except ValueError:
            return None
    return None


def time_kind(text: str) -> Optional[str]:
    """Whether a cell is a date (ymd: year first; dmy: day and month in either order, then the year), a time of day
    or a time span (hms), or day:h:m:s (dhms)."""
    s = text.strip()
    if len(s) < 4 or len(s) > 40:
        return None
    for kind, pattern in (("ymd", _YMD), ("dmy", _DMY), ("hms", _HMS), ("dhms", _DHMS)):
        if pattern.match(s):
            return kind
    return None


def _clock(h: Any, m: Any, s: Any, ampm: Any) -> float:
    hours = int(h or 0)
    if ampm:
        hours = hours % 12 + (12 if ampm.lower() == "pm" else 0)
    return hours * 3600 + int(m or 0) * 60 + float((s or "0").replace(",", "."))


def _offset(text: Optional[str]) -> float:
    """An ISO 8601 time's UTC offset in seconds ("Z", "+02:00", "-0530"); 0 without one."""
    if not text or text == "Z":
        return 0.0
    digits = text[1:].replace(":", "")
    return (-1 if text[0] == "-" else 1) * (int(digits[:2]) * 3600 + int(digits[2:]) * 60)


# the order of a date written with its year last, as a person states it for an import (date_order): its readers all
# read dates through seconds_of and parse_time, which take it from here while the files are read (dates)
DATE_ORDERS = ("dmy", "mdy", "ymd")
_ORDER: "contextvars.ContextVar[str]" = contextvars.ContextVar("kelvin_date_order", default="")
_ORDER_WORDS = {"dmy": "dmy", "day first": "dmy", "day_first": "dmy", "dd/mm/yyyy": "dmy", "dd.mm.yyyy": "dmy",
                "dd-mm-yyyy": "dmy", "mdy": "mdy", "month first": "mdy", "month_first": "mdy", "mm/dd/yyyy": "mdy",
                "ymd": "ymd", "yyyy-mm-dd": "ymd", "iso": "ymd"}


def date_order(text: Any) -> str:
    """A date order as people say it (dmy, day first, DD/MM/YYYY; mdy, month first; ymd): one of DATE_ORDERS, or ""
    for none. DataError for anything else."""
    said = str(text or "").strip().lower()
    if not said:
        return ""
    if said not in _ORDER_WORDS:
        raise DataError("date_order is dmy (day first, 05/04/2019 is 5 April), mdy (month first, 4 May) or ymd "
                        "(year first), not %r" % text)
    return _ORDER_WORDS[said]


@contextlib.contextmanager
def dates(order: str) -> Iterator[None]:
    """Files read inside it take their dates in this order (date_order): every reader, makers' headers too."""
    token = _ORDER.set(date_order(order))
    try:
        yield
    finally:
        _ORDER.reset(token)


def _date(kind: str, m: Any, day_first: bool) -> Optional[datetime]:
    if kind == "ymd":
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        clock = m.groups()[3:7]
    else:
        a, b, y = int(m.group(1)), int(m.group(3)), int(m.group(4))
        d, mo = (a, b) if day_first else (b, a)
        y = y + (2000 if y < 70 else 1900) if y < 100 else y
        clock = m.groups()[4:8]
    try:
        return datetime(y, mo, d) + timedelta(seconds=_clock(*clock))
    except (ValueError, OverflowError):
        return None


# how the dates of a file's header were read (parse_time), while read reads it: (the date as written, how), which read
# puts in its notes, as seconds_of's reading of a column is (a Gamry header's 05/04/2019 was 4 May, unsaid)
_HEADER: "contextvars.ContextVar[Optional[List[Tuple[str, str]]]]" = contextvars.ContextVar("kelvin_header_dates",
                                                                                            default=None)


def parse_time(text: Any, order: str = "") -> Optional[datetime]:
    """One date and time, as a maker's file writes it in its settings (month first unless the day can't be one, or
    the import's date_order says: dates; a date that can't be read so is refused, DataError). How it was read is kept
    for the file's notes (read says it: date_note), a guess said as one."""
    if isinstance(text, datetime):
        return text
    s = str(text or "").strip()
    kind = time_kind(s)
    if kind == "ymd":
        return _date(kind, _YMD.match(s), False)
    if kind != "dmy":
        return None
    m = _DMY.match(s)
    order = order or _ORDER.get()
    first, second = int(m.group(1)), int(m.group(3))
    if order in ("dmy", "mdy"):
        day_first, how = order == "dmy", order + ":stated"
    elif m.group(2) == ".":
        day_first, how = True, "dmy:dots"
    elif first > 12 or second > 12:
        day_first, how = first > 12, "dmy:day" if first > 12 else "mdy:day"
    else:   # nothing tells, unless both are one number
        day_first, how = False, "" if first == second else "dmy?"
    when = _date(kind, m, day_first)
    if when is None and order in ("dmy", "mdy"):
        raise DataError("%r is no date read %s first, as date_order %s says" % (
            s, "day" if order == "dmy" else "month", order))
    said = _HEADER.get()
    if said is not None and when is not None and how and (s, how) not in said:
        said.append((s, how))
    return when


# how a column of dates with the year last was read (seconds_of's third value), in the import's notes: every way it
# can be read is said, never only the guess (Ngozi: "05.04.2019" read day first, said nowhere, Q163)
_DATE_HOW = {
    "dmy:stated": "read day first (DD/MM), as date_order says",
    "mdy:stated": "read month first (MM/DD), as date_order says",
    "dmy:dots": "read day first (DD.MM), as dates with dots are written",
    "dmy:day": "read day first (DD/MM): a date in it has a day above 12 first",
    "dmy:midnight": "read day first (DD/MM): its clock crosses midnight into the next day read so, into the next "
                    "month read month first",
    "mdy:day": "read month first (MM/DD): a date in it has a day above 12 second",
    "mdy:midnight": "read month first (MM/DD): its clock crosses midnight into the next day read so",
    "dmy?": "read month first (MM/DD), a guess: nothing in the file tells day from month; if it was written day "
            "first, import it again with date_order: dmy (redate corrects a run already imported)",
    # read day first its rows are other times apart (a row a day: 9 days, not 273): its time column changes, which a
    # run's redate never does, so only an import again with the order said corrects it
    "dmy?apart": "read month first (MM/DD), a guess: nothing in the file tells day from month; if it was written day "
                 "first, import it again with date_order: dmy (read so, its rows are other times apart)"}


def date_note(how: str) -> str:
    """What to say of how a column of dates was read ("" where nothing needs saying: year first, times of day)."""
    return _DATE_HOW.get(how, "")


def seconds_of(cells: Sequence[Any], order: str = "") -> Tuple[List[Optional[float]], Optional[datetime], str]:
    """A column of dates or times as seconds from its first, that first date (None for times of day or spans), and
    how it was read (date_note says it). Day and month, with the year last: as order (or the import's date_order:
    dates) says, a date that can't be read so refused (DataError); else day first where a day comes first
    ("25/01/2004", "25.01.2004"), else month first, unless nothing tells and the clock says day first: a row a minute
    on across midnight read day first, a month on read month first (01-03-26 23:59 then 02-03-26 00:00). Month first
    with nothing to tell is a guess, "dmy?". Times with a UTC offset ("+02:00", "Z") are taken at it: a log across a
    change of daylight saving runs on, the start said at the first one's offset."""
    order = date_order(order) or _ORDER.get()
    texts = [c.strip() if isinstance(c, str) else c for c in cells]
    sample = texts[::max(1, len(texts) // 2000)]
    kinds = Counter(k for k in (("dt" if isinstance(c, datetime) else time_kind(c) if isinstance(c, str) else None)
                                for c in sample) if k)
    if not kinds:
        return [None] * len(cells), None, ""
    kind = kinds.most_common(1)[0][0]
    out: List[Optional[float]] = []
    if kind in ("hms", "dhms"):
        wrap = 0.0
        last = None
        for c in texts:
            m = (_HMS if kind == "hms" else _DHMS).match(c) if isinstance(c, str) else None
            if not m:
                out.append(None)
                continue
            value = _clock(*m.groups()) if kind == "hms" else int(m.group(1)) * 86400 + _clock(*m.groups()[1:], None)
            if last is not None and value + wrap < last - 43200:   # past midnight
                wrap += 86400
            last = value + wrap
            out.append(last)
        first = next((v for v in out if v is not None), 0.0)
        return [None if v is None else v - first for v in out], None, kind
    pattern = _YMD if kind == "ymd" else _DMY
    matches = [pattern.match(c) if isinstance(c, str) else None for c in texts]

    def read(day_first: bool) -> Tuple[List[Optional[float]], float]:
        """The column in seconds since the start of year 1 (UTC where it says its offset), and the first's offset."""
        values: List[Optional[float]] = []
        zone = None
        for c, m in zip(texts, matches):   # a day's number, then its clock
            if isinstance(c, datetime):
                values.append(c.toordinal() * 86400.0 + c.hour * 3600 + c.minute * 60 + c.second +
                              c.microsecond / 1e6)
                zone = 0.0 if zone is None else zone
                continue
            if m is None:
                values.append(None)
                continue
            shift = 0.0
            if kind == "ymd":
                y, month, day, clock = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.groups()[3:7]
                shift = _offset(m.group(8))
            else:
                a, b, y = int(m.group(1)), int(m.group(3)), int(m.group(4))
                day, month = (a, b) if day_first else (b, a)
                y = y + (2000 if y < 70 else 1900) if y < 100 else y
                clock = m.groups()[4:8]
            number = _day(y, month, day)
            if number is not None and zone is None:
                zone = shift
            values.append(None if number is None else number * 86400.0 + _clock(*clock) - shift)
        return values, zone or 0.0
    if kind == "dmy" and order in ("dmy", "mdy"):   # as the person said: a date that can't be so is refused
        out, zone = read(order == "dmy")
        bad = next((c for c, m, v in zip(texts, matches, out) if m and v is None), None)
        if bad is not None:
            raise DataError("%r is no date read %s first, as date_order %s says" % (
                bad, "day" if order == "dmy" else "month", order))
        kind = order + ":stated"
        first = next((v for v in out if v is not None), None)
        if first is None:
            return [None] * len(cells), None, kind
        start = datetime.fromordinal(int((first + zone) // 86400)) + timedelta(seconds=(first + zone) % 86400)
        return [None if v is None else v - first for v in out], start, kind
    if kind == "dmy" and order == "ymd":
        raise DataError("the dates (%s) are written with the year last, not first as date_order ymd says: say dmy or "
                        "mdy" % next(c for c, m in zip(texts, matches) if m))
    # the whole column says which comes first: a 13th of the month late in a log settles it
    day_first = kind == "dmy" and any(m.group(2) == "." or int(m.group(1)) > 12 for m in matches if m)
    out, zone = read(day_first)
    if day_first:
        kind = "dmy:dots" if any(m.group(2) == "." for m in matches if m) else "dmy:day"
    elif kind == "dmy" and any(int(m.group(3)) > 12 for m in matches if m):
        kind = "mdy:day"
    elif kind == "dmy":
        # nothing in a date tells: month first, unless the log's clock says day first and never month first. A US
        # log of one row a month (01/01/26, 02/01/26) moves less read day first, and is month first all the same
        other, _ = read(True)
        day, month = _overnight(other, out), _overnight(out, other)
        if day and not month:
            out, kind = other, "dmy:midnight"
        elif month and not day:
            kind = "mdy:midnight"
        elif (day or not month) and any(m.group(1) != m.group(3) for m in matches if m):
            # a guess, which the import's notes say, and whether a redate could correct it (its start alone moves)
            gaps = [[b - a for a, b in zip(r, r[1:]) if a is not None and b is not None] for r in (out, other)]
            kind = "dmy?" if gaps[0] == gaps[1] else "dmy?apart"
    first = next((v for v in out if v is not None), None)
    if first is None:
        return [None] * len(cells), None, kind
    start = datetime.fromordinal(int((first + zone) // 86400)) + timedelta(seconds=(first + zone) % 86400)
    return [None if v is None else v - first for v in out], start, kind


def _overnight(one: Sequence[Optional[float]], other: Sequence[Optional[float]]) -> bool:
    """Whether some row is under a day after the one before read one way and a month after it read the other: across
    midnight (01-03-26 23:59 then 02-03-26 00:00, a minute on day first, a month on month first)."""
    pairs = [(a, b) for a, b in zip(one, other) if a is not None and b is not None]
    return any(0 < a2 - a1 < 86400 and b2 - b1 > 27 * 86400 for (a1, b1), (a2, b2) in zip(pairs, pairs[1:]))


@functools.lru_cache(maxsize=4096)
def _day(year: int, month: int, day: int) -> Optional[int]:
    """A date's number of days since the start of year 1 (None: no such date), worked out once per day."""
    try:
        return datetime(year, month, day).toordinal()
    except ValueError:
        return None


def _scan(cell: Any, comma: bool) -> str:
    """n: a number, t: a date or time, "": empty, w: words."""
    if cell is None:
        return ""
    if isinstance(cell, datetime):
        return "t"
    if isinstance(cell, (bool, int, float)):
        return "n"
    s = str(cell).strip()
    if s.lower() in _MISSING:
        return ""
    if number_of(s, comma) is not None:
        return "n"
    return "t" if time_kind(s) else "w"


# ------------------------------------------------------------------ reading a file

def _found(path: Any) -> Path:
    """A file to import, or DataError: there is none."""
    p = Path(str(path)).expanduser()
    if not p.is_file():
        raise DataError("there is no file %s" % path)
    return p


def read(path: Any) -> Table:
    """A file as a Table. DataError: not imported, saying why in plain words, also for a file damaged in a way no
    reader foresaw (never a bare error)."""
    p = _found(path)
    if p.stat().st_size > MAX_BYTES:
        raise DataError("%s is bigger than Kelvin imports (%d MB)" % (p.name, MAX_BYTES // 2 ** 20))
    said: List[Tuple[str, str]] = []   # its header's dates, as parse_time read them
    token = _HEADER.set(said)
    try:
        table = _read(p)
    except DataError:
        raise
    except (ValueError, IndexError, KeyError, struct.error, zlib.error, EOFError, UnicodeError) as e:
        raise DataError("%s could not be read: it looks damaged, or isn't what its name says (%s)" % (
            p.name, str(e).splitlines()[0][:120] if str(e) else type(e).__name__))
    finally:
        _HEADER.reset(token)
    table.notes += ["%s: its date %s %s" % (p.name, text, date_note(how)) for text, how in said if date_note(how)]
    return table


def _read(p: Path) -> Table:
    suffix = p.suffix.lower()
    with open(p, "rb") as f:
        head = f.read(520)   # MATLAB 7.3's HDF5 starts at 512
    from . import matfile
    from .importers import arrays, biologic, tiff
    if suffix == ".tdms" or head.startswith(b"TDSm"):
        from .importers import tdms
        return tdms.read_tdms(p)
    if suffix == ".spe":
        return read_spe(p)
    if head.startswith(b"BIO-LOGIC MODULAR FILE"):
        return biologic.read_mpr(p)
    if suffix == ".mpr":
        raise DataError("%s is not an EC-Lab .mpr file" % p.name)
    if tiff.is_tiff(head):
        return read_tiff(p)
    if suffix in (".tif", ".tiff"):
        raise DataError("%s is not a TIFF file" % p.name)
    if suffix == ".npy" or head.startswith(b"\x93NUMPY"):
        return arrays.read_npy(p)
    if suffix == ".npz":
        return arrays.read_npz(p)
    if suffix in (".xlsx", ".xlsm"):
        return read_xlsx(p)
    if suffix == ".xls" and not head.startswith(b"\xd0\xcf\x11\xe0"):   # no workbook by its bytes (Ngozi, W053)
        if _text_like(head):   # an old program's tab-separated text, or Excel's "Unicode Text", named .xls
            return read_table(p)
        raise DataError("%s is named .xls, but its bytes are neither an Excel workbook nor a table Kelvin can read"
                        % p.name)
    if suffix == ".xls":
        raise DataError("%s is an Excel 97-2003 workbook (.xls), which Kelvin doesn't read: save it as .xlsx or CSV "
                        "in Excel, then import that" % p.name)
    if suffix == ".res":
        raise DataError("%s is Arbin's own database (.res), which Kelvin doesn't read: export the test from MITS Pro "
                        "or Data Watcher as Excel (.xlsx) or CSV, then import that" % p.name)
    if suffix == ".mat" or matfile.is_mat(head):
        return read_mat(p)
    if suffix in (".h5", ".hdf5", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".zip", ".docx", ".pptx",
                  ".opj", ".opju"):
        raise DataError("%s: Kelvin imports %s" % (p.name, WHAT))
    return read_table(p)


def _text_like(head: bytes) -> bool:
    """Whether a file's first bytes are text (bytes without NUL, or UTF-16 after its BOM; never an Excel 97-2003
    compound file): read as a table whatever its name says."""
    if not head or head.startswith(b"\xd0\xcf\x11\xe0"):
        return False
    for bom, codec in ((b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"), (b"\xef\xbb\xbf", "utf-8")):
        if head.startswith(bom):   # UTF-16 text, as Excel saves "Unicode Text"
            body = head[len(bom):]
            text = body[:len(body) - len(body) % 2].decode(codec, errors="replace") if codec != "utf-8" else \
                body.decode(codec, errors="replace")
            return sum(ch < "\t" or "\r" < ch < " " for ch in text) < 3
    if b"\x00" in head:
        return False
    return sum(b < 9 or 13 < b < 32 for b in head) < 3


def takes(name: Any, data: bytes) -> bool:
    """Whether an attached file is one of the kinds Kelvin imports (by its name, or its first bytes)."""
    from . import matfile
    from .importers import tiff
    suffix = Path(str(name or "")).suffix.lower()
    return suffix in DATA_SUFFIXES or tiff.is_tiff(data[:4]) or data[:6] == b"\x93NUMPY" or \
        data[:22] == b"BIO-LOGIC MODULAR FILE" or data[:4] == b"TDSm" or matfile.is_mat(data[:520])


def may_be_data(p: Path) -> bool:
    """Whether a file in a folder given to import_data may be data, to be read (and imported, or said why not): one
    of the kinds Kelvin imports (takes), or any other text (a .log, an .out: the table it may be), never a picture or a
    document (NOT_DATA), nor another program's binary file (Thumbs.db), which refused a folder's pair_on import and
    hid its subfolders (review of 0.3.63). One that can't be opened may be: its reading says why."""
    suffix = p.suffix.lower()
    if suffix in NOT_DATA:
        return False
    if suffix in DATA_SUFFIXES or suffix in (".xls", ".res"):   # (those two: _read says what to do with them)
        return True
    try:
        with open(p, "rb") as f:
            head = f.read(4096)
    except OSError:
        return True
    return takes(p.name, head) or head[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" not in head


_TOKENS = re.compile(r"[\s,;\t]+")


def notes_only(p: Path) -> bool:
    """Whether a text file in a folder is notes in words, no table: fewer than three of its lines (in its first 64 kB)
    are numbers in the main (two or more, half its words or more). A TRUTH.txt of three lines of prose beside a lab's
    logs became a run of its own, a date in its words its clock (Ngozi, F214). A table, a maker's file, any file
    other than text: False (read as data)."""
    if p.suffix.lower() not in (".txt", "") or p.suffix.lower() in NOT_DATA:
        return False
    try:
        with open(p, "rb") as f:
            raw = f.read(65536)
        text = text_of(raw, p.name)
    except (OSError, DataError):
        return False
    rows = 0
    worded = 0
    for line in text.splitlines():
        words = [w for w in _TOKENS.split(line.strip()) if w]
        if not words:
            continue
        numbers = sum(1 for w in words if number_of(w) is not None)
        if numbers >= 2 and numbers * 2 >= len(words):
            rows += 1
            if rows >= 3:
                return False
        elif any(c.isalpha() for c in line):
            worded += 1
    return worded > 0


# ------------------------------------------------------------------ tables

def text_of(raw: bytes, name: str) -> str:
    """A text file's text: UTF-8 or UTF-16 (with its mark), else Windows' Western encoding (makers' programs)."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = raw.decode("utf-16", errors="replace")
    elif b"\x00" in raw[:4096]:
        raise DataError("%s is not a text table" % name)
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
    return text.replace("\r\r\n", "\n")   # line ends doubled by a copy: no blank line between each (EC-Lab counts them)


def read_table(p: Path) -> Table:
    text = text_of(p.read_bytes(), p.name)
    first = text.lstrip()[:40]
    from .importers import biologic, gamry, lvm
    if first.startswith(lvm.MARK):   # a .lvm LabVIEW wrote without headers is a table, read as one below
        return lvm.read_lvm(p, text.lstrip())
    if first.startswith(("EC-Lab ASCII FILE", "BT-Lab ASCII FILE")):
        return biologic.read_mpt(p, text)
    if p.suffix.lower() == ".mpt":
        raise DataError("%s is not an EC-Lab text file (its first line isn't EC-Lab's)" % p.name)
    if first.startswith("EXPLAIN"):
        return gamry.read_dta(p, text)
    if p.suffix.lower() == ".dta":
        raise DataError("%s is not a Gamry data file (it doesn't start with EXPLAIN)" % p.name)
    rows, comma = split_rows(text)
    return table_from_rows(key_of(p.stem, "data"), p.name, rows, comma=comma)


class _Comment(list):
    """A comment line's cells: never data, but it may name the columns (numpy.savetxt writes "# x y")."""


def _cells(lines: List[str], sep: Optional[str]) -> List[List[str]]:
    if sep is None:
        return [ln.split() for ln in lines]
    return [r for r in csv.reader(lines, delimiter=sep)]


def split_rows(text: str) -> Tuple[List[List[str]], bool]:
    """A text table's lines as rows of cells, split where its numbers are: by tab, comma, semicolon, | or spaces
    (whichever gives the most lines of numbers filling as many cells as most of them, the fewest words among them: a
    line of settings with a number and a time in it, split at its spaces, once outvoted a tab-separated log's every
    row). Returns the rows, and whether a decimal comma may be written (cells aren't split at commas)."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    hint = None
    if lines and re.match(r"^\s*sep=.\s*$", lines[0]):   # Excel's hint of the separator
        hint, lines = lines[0].strip()[4], lines[1:]
    comment = [ln.lstrip().startswith(("#", "%", "//")) for ln in lines]
    sample = [ln for ln, c in zip(lines, comment) if not c][:2000]
    best: Optional[Tuple[Tuple[int, int, int], Optional[str]]] = None
    choices: List[Optional[str]] = [hint] if hint else ["\t", ",", ";", "|", None]
    for rank, sep in enumerate(choices):
        comma = sep != ","
        widths: Counter = Counter()   # lines of numbers by their number of filled cells, and the words among them
        worded: Counter = Counter()   # (filled: a tab log's rows, some ending in a tab, are as wide as split at spaces)
        for row in _cells(sample, sep):
            kinds = [_scan(c, comma) for c in row]
            if sum(1 for k in kinds if k in ("n", "t")) >= 2:
                filled = sum(1 for c in row if c.strip())
                widths[filled] += 1
                worded[filled] += kinds.count("w")
        width, ok = widths.most_common(1)[0] if widths else (0, 0)
        words = worded[width]
        score = (ok, -words, -rank)
        if best is None or score > best[0]:
            best = (score, sep)
    sep = best[1] if best else None
    rows: List[List[str]] = []
    plain = _cells([ln for ln, c in zip(lines, comment) if not c], sep)
    k = 0
    for ln, c in zip(lines, comment):
        if c:
            inside = ln.lstrip().lstrip("#%/").strip()
            rows.append(_Comment(_cells([inside], sep)[0] if inside else []))
        else:
            rows.append(plain[k])
            k += 1
    return rows, sep != ","


def _trim(row: Sequence[Any]) -> List[Any]:
    out = [c.strip() if isinstance(c, str) else c for c in row]
    while out and out[-1] in (None, ""):
        out.pop()
    return out


def _start(rows: List[List[Any]], comma: bool) -> int:
    """The first row of the block of numbers: the first of four rows in a row that each hold at least two numbers
    (or dates), so a line of settings with two numbers in it ("Range: 0 10") isn't taken for data. A short file
    without four such rows starts at its longest stretch of them. -1: no row holds two numbers."""
    known: Dict[int, bool] = {}

    def data(i: int) -> bool:
        if i not in known:
            r = rows[i]
            known[i] = not isinstance(r, _Comment) and sum(1 for c in r if _scan(c, comma) in ("n", "t")) >= 2
        return known[i]
    stretches: List[Tuple[int, int]] = []
    i, n = 0, len(rows)
    while i < n:
        if not data(i):
            i += 1
            continue
        j = i
        while j < n and j - i < 4 and data(j):
            j += 1
        if j - i >= 4:
            return i
        stretches.append((i, j - i))
        i = j
    if not stretches:
        return -1
    longest = max(length for _, length in stretches)
    return next(start for start, length in stretches if length == longest)


def _units_like(row: Sequence[Any]) -> bool:
    """A row of units under the names: "(sec)", "[V]", "Ohm"... and nothing else."""
    cells = [c for c in row if c not in (None, "")]
    if not cells:
        return False
    for c in cells:
        s = str(c).strip()
        if s == "#":   # a count
            continue
        inner = s.strip("()[]").strip()
        wrapped = (s[:1], s[-1:]) in (("(", ")"), ("[", "]"))
        if not unit_of(inner) or not (wrapped or inner in UNITS or inner in _SAME):
            return False
    return True


def _names_like(row: Optional[Sequence[Any]], width: int, comma: bool) -> bool:
    """A row that names the columns: about as wide as the data, mostly words, not a setting ("Sample: ...")."""
    if not row:
        return False
    n = len(row)
    if n < max(1, width - 1) or n > width + 1:
        return False
    kinds = [_scan(c, comma) for c in row]
    if kinds.count("w") < max(1, (n + 1) // 2):
        return False
    return not str(row[0]).rstrip().endswith(":")


COUNTERS = ("", "i", "index", "idx", "no", "nr", "n", "point", "points", "pt", "data_point", "datapoint", "num",
            "number", "row", "record")


def counts_rows(values: Sequence[Optional[float]], name: str) -> bool:
    """A column that only counts the rows (0, 1, 2... or 1, 2, 3...), under a name that says so."""
    if re.sub(r"[^a-z_]", "", name.lower()) not in COUNTERS:
        return False
    if not values or values[0] not in (0.0, 1.0):
        return False
    return all(v is not None and v == values[0] + i for i, v in enumerate(values))


def table_from_rows(stem: str, filename: str, rows: List[List[Any]], comma: bool = True,
                    header: Optional[Sequence[Any]] = None, units: Optional[Sequence[Any]] = None,
                    prefer: Sequence[str] = (), drop: Sequence[str] = (), grid: bool = True) -> Table:
    """Rows of cells (a text file's, or a workbook's values) as a Table. Without a header given, the row that names
    the columns is the one just above the numbers (with a row of units between, if there is one). Columns of numbers
    are kept, dates and times as seconds from their first; text columns are left out, and rows whose x isn't a
    number are skipped, both said in the notes. prefer: keys to take as x, in order; drop: keys left out."""
    from .importers import arbin
    rows = [r if isinstance(r, _Comment) else _trim(r) for r in rows]
    rows = [r for r in rows if r or isinstance(r, _Comment)]
    found = header is None   # a table found in a file, not one a maker's reader laid out
    if header is None:
        start = _start(rows, comma)
        if start < 0:
            if any(not isinstance(r, _Comment) and any(_scan(c, comma) in ("n", "t") for c in r) for r in rows):
                raise DataError("%s has one column: Kelvin needs x and at least one value" % filename)
            raise DataError("%s holds no rows of numbers" % filename)
        body = [r for r in rows[start:] if not isinstance(r, _Comment)]
        width = Counter(len(r) for r in body[:200]).most_common(1)[0][0]
        above = rows[start - 1] if start >= 1 else None
        two_above = rows[start - 2] if start >= 2 else None
        if above is not None and _units_like(above) and _names_like(two_above, width, comma):
            header, units = list(two_above or []), list(above)
        elif _names_like(above, width, comma):
            header = list(above or [])
    else:
        body = [r for r in rows if not isinstance(r, _Comment)]
        if not body:
            raise DataError("%s holds no rows of numbers" % filename)
        width = max(len(_trim(header)), Counter(len(r) for r in body[:200]).most_common(1)[0][0])
    header = list(header or [])
    width = max(width, len(_trim(header))) if header else width
    if width < 2:
        raise DataError("%s has one column: Kelvin needs x and at least one value" % filename)
    names: List[str] = []
    unit_list: List[str] = []
    for k in range(width):
        title = header[k] if k < len(header) and header[k] is not None else ""
        name, unit = split_unit(title)
        if not unit and units and k < len(units) and units[k] not in (None, ""):
            unit = unit_of(units[k])
        names.append(name)
        unit_list.append(unit)
    keys: List[str] = []
    for k, name in enumerate(names):
        key = header_key(name, unit_list[k], "x" if k == 0 else "y%d" % k)
        base, n = key, 2
        while key in keys:
            key, n = "%s_%d" % (base, n), n + 1
        keys.append(key)
    if len(body) > MAX_ROWS * 2:
        raise DataError("%s has more than %d rows" % (filename, MAX_ROWS))
    cells = [[r[k] if k < len(r) else None for r in body] for k in range(width)]
    kinds: List[str] = []   # each column's: n numbers, t dates or times, w words (most of its cells), "" empty
    step = max(1, len(body) // 4000)   # judged on rows spread through the file: a cycler's 200 000 in a moment
    for k in range(width):
        counts = Counter(_scan(c, comma) for c in cells[k][::step])
        filled = counts["n"] + counts["t"] + counts["w"]
        kinds.append("" if not filled else "n" if counts["n"] > filled / 2 else
                     "t" if counts["t"] > filled / 2 else "w")
    joined: Dict[int, int] = {}
    said = list(keys)   # each column's key as the notes name it (a date and its clock: "date and time")
    for k in range(width - 1):   # a logger's date and clock in columns of their own (Bluefors: 15-03-26,00:00:05) are
        # one time: the date alone was x, the same for a whole day, and the clock a column of values
        if kinds[k] == kinds[k + 1] == "t" and _date_then_clock(cells[k], cells[k + 1]):
            cells[k] = ["%s %s" % (d.strip(), t.strip()) if isinstance(d, str) and isinstance(t, str) and t.strip()
                        else None for d, t in zip(cells[k], cells[k + 1])]   # no clock: no time (never midnight)
            kinds[k + 1] = ""
            joined[k] = k + 1
            if names[k + 1]:   # named for its clock: seconds on, not a date ('date (ks)' on Ngozi's plots)
                keys[k] = keys[k + 1]
    values: Dict[int, List[Optional[float]]] = {}
    starts: Dict[int, Tuple[Optional[datetime], str]] = {}
    for k in range(width):
        if kinds[k] == "n":
            values[k] = [number_of(c, comma) for c in cells[k]]
        elif kinds[k] == "t":
            values[k], first, how = seconds_of(cells[k])
            starts[k] = (first, how)
            unit_list[k] = "s"
    kept = [k for k in range(width) if k in values and keys[k] not in drop]
    lowered = [n.lower() for n in names]
    if "intensity" in lowered and "wavelength" in lowered and any(n in lowered for n in ("frame", "row")):
        return _lightfield_csv(stem, filename, {lowered[k]: values[k] for k in kept}, unit_list[lowered.index(
            "wavelength")])
    if len(kept) < 2:
        if not kept:
            raise DataError("%s holds no rows of numbers" % filename)
        raise DataError("%s has one column of numbers: Kelvin needs x and at least one value" % filename)
    maker = ""
    choice = next((k for want in prefer for k in kept if keys[k] == want), None)
    if choice is None and arbin.is_arbin(keys[k] for k in kept):
        maker = "an Arbin cycler's export"
        kept = [k for k in kept if keys[k] not in arbin.LEFT_OUT]
        unit_list = [arbin.unit(names[k], unit_list[k]) for k in range(width)]
        choice = next((k for want in arbin.X for k in kept if keys[k] == want), None)
    if choice is None:
        choice = kept[0]
        if len(kept) > 2 and kinds[choice] == "n" and counts_rows(values[choice], names[choice]):
            kept = kept[1:]
            # Kelvin's own export: i, t, then the swept axes
            choice = kept[1] if keys[choice] == "i" and keys[kept[0]] == "t" and len(kept) > 2 else kept[0]
    others = [k for k in kept if k != choice]
    use = [i for i, v in enumerate(values[choice]) if v is not None]
    skipped = len(body) - len(use)
    if not use:
        raise DataError("%s holds no rows of numbers" % filename)
    if found and len(use) < 2:   # a line of a note with two numbers in it ("5 V and 10 mA") is no table
        raise DataError("%s holds one row of numbers: Kelvin needs at least two" % filename)
    if len(use) > MAX_ROWS:
        raise DataError("%s has more than %d rows" % (filename, MAX_ROWS))
    nan = float("nan")

    def column(k: int) -> List[float]:
        v = values[k]
        return [nan if v[i] is None else v[i] for i in use]
    table = Table(stem, keys[choice], unit_list[choice], column(choice))
    if grid and not prefer and not maker and len(others) >= 2:
        one, two = column(choice), column(others[0])
        pair = (choice, others[0]) if _outer(one, two) else (others[0], choice) if _outer(two, one) else None
        if pair is not None:
            slow, fast = pair
            table = Table(stem, keys[fast], unit_list[fast], column(fast))
            table.outer = (keys[slow], unit_list[slow], column(slow))
            others = [k for k in others if k not in (slow, fast)]
            blocks = len(set(table.outer[2]))
            table.notes.append("%s: a 2-D scan, %d values of %s, each over %d of %s" % (
                filename, blocks, keys[slow], len(use) // blocks, keys[fast]))
    for k in others:
        table.columns["%s.%s" % (stem, keys[k])] = (unit_list[k], column(k))
    if maker:
        table.notes.insert(0, "%s: %s" % (filename, maker))
        table.fits = False
    if skipped:
        table.notes.append("%s: %d rows that weren't numbers left out" % (filename, skipped))
    words = [keys[k] for k in range(width) if kinds[k] == "w"]
    if words:
        table.notes.append("%s: text column%s left out: %s" % (filename, "" if len(words) == 1 else "s",
                                                               ", ".join(words)))
        table.notes += ["%s: %s" % (filename, odd) for odd in (_odd_rows(keys[k], cells[k], use) for k in range(width)
                                                               if kinds[k] == "w") if odd]
    dated = [(k, first) for k, (first, _) in sorted(starts.items(), key=lambda kv: kv[0] != choice)
             if k in kept and first]
    table.started = dated[0][1] if dated else None
    if dated:   # its last date and time too: the measurement's span, as its provenance gives it
        span = [v for v in values[dated[0][0]] if v is not None]
        table.ended = table.started + timedelta(seconds=max(span)) if span else None
    clocked = [k for k in sorted(starts, key=lambda k: k != choice) if k in kept]
    if clocked and table.outer is None:   # the file's own clock, as x or among its columns
        k = clocked[0]
        table.clock = keys[k] if k == choice else "%s.%s" % (stem, keys[k])
    for k, (first, how) in starts.items():
        if k in kept:
            table.notes.append("%s: %s, as seconds from %s%s" % (
                filename, said[k] + (" and " + said[joined[k]] if k in joined else ""),
                first.isoformat(sep=" ", timespec="seconds") if first else "its first time",
                "; " + date_note(how) if date_note(how) else ""))
    held = {v for v in table.x if v == v}
    if found and table.outer is None and len(use) > 2 and len(held) == 1:   # said first: the fits on it mean nothing
        table.notes.insert(0, "%s: x (%s) is the same on all %d rows, so its columns may be misread: check the file's "
                              "layout (its separator, its header) before using these numbers" % (
                                  filename, table.x_key, len(use)))
    return table


def _odd_rows(key: str, cells: Sequence[Any], use: Optional[Sequence[int]] = None) -> str:
    """Where a text column left out holds something other than its usual value (a status column's one warning among
    its OKs, a log's few comments), never by its words (a file's words don't reach the model): by the run's own point
    number i, as get_run_data and where count them, with its data row in the file (Ngozi read "data row 18" where the
    tables said i=17, Q157); use: the data rows kept, in order. "" when its rows are all alike, or are mostly
    different (names)."""
    values = ["" if c is None else str(c).strip() for c in cells]
    usual = Counter(values).most_common(1)[0][0] if values else ""
    odd = [i for i, v in enumerate(values) if v and v != usual]
    if not odd or len(odd) > max(3, len(values) // 10):
        return ""
    at = {row: i for i, row in enumerate(use)} if use is not None else {row: row for row in range(len(values))}
    where = ["i=%d (data row %d)" % (at[row], row + 1) if row in at else "data row %d (left out)" % (row + 1)
             for row in odd]
    return "%d of %d rows of %s %s other text than the rest: point%s %s (read %s in the file)" % (
        len(odd), len(values), key, "holds" if len(odd) == 1 else "hold", "" if len(odd) == 1 else "s",
        ", ".join(where), "it" if len(odd) == 1 else "them")


def _date_then_clock(dates: Sequence[Any], clocks: Sequence[Any]) -> bool:
    """Whether a column of dates without a time of day is followed by one of times of day: each before 24:00 (1 to 12
    with AM or PM), never back within a day by more than daylight saving's hour. An elapsed time past a day, or each
    row's duration, is a column of its own: joined, it was counted on top of the date."""
    d = next((c.strip() for c in dates if isinstance(c, str) and c.strip()), "")
    m = _YMD.match(d) or _DMY.match(d)
    if m is None or m.group(4 if m.re is _YMD else 5) is not None:
        return False
    last: Tuple[Any, float] = (None, 0.0)
    clocked = False
    for day, c in zip(dates, clocks):
        t = _HMS.match(c.strip()) if isinstance(c, str) else None
        if t is None:
            continue
        h, mi, s, ampm = t.groups()
        if not (1 <= int(h) <= 12 if ampm else int(h) < 24) or int(mi) > 59 or int((s or "0")[:2]) > 60:
            return False
        day, at = day.strip() if isinstance(day, str) else day, _clock(h, mi, s, ampm)
        if day == last[0] and at < last[1] - 3600:
            return False
        last, clocked = (day, at), True
    return clocked


def _blocks(values: List[float]) -> bool:
    """Whether a column is held in equal blocks of rows (a 2-D scan's slow axis)."""
    n = len(values)
    size = next((i for i, v in enumerate(values) if v != values[0]), n)
    if size < 2 or size >= n or n % size:
        return False
    for b in range(0, n, size):
        block = values[b:b + size]
        if any(v != block[0] for v in block) or (b and block[0] == values[b - 1]):
            return False
    return True


def _outer(slow: List[float], fast: List[float]) -> bool:
    """Whether slow is held in equal blocks while fast runs over the same values in each (either way round, for a
    scan that goes back and forth): a 2-D scan written one row per point."""
    if not _blocks(slow):
        return False
    size = next(i for i, v in enumerate(slow) if v != slow[0])
    first = fast[:size]
    finite = [v for v in first if v == v]
    span = (max(finite) - min(finite)) if finite else 0.0
    if span <= 0:
        return False
    tol = 0.01 * span
    back = first[::-1]
    for b in range(size, len(fast), size):
        block = fast[b:b + size]
        if not (all(abs(u - v) <= tol for u, v in zip(block, first)) or
                all(abs(u - v) <= tol for u, v in zip(block, back))):
            return False
    return True


def table_from_columns(stem: str, filename: str, named: Sequence[Tuple[str, Any]], prefer: Sequence[str] = (),
                       drop: Sequence[str] = ()) -> Table:
    """Columns already read as numbers ([(header, values)], as a maker's binary file holds them) as a Table."""
    keys: List[str] = []
    cols: List[Tuple[str, str, List[float]]] = []
    for title, values in named:
        name, unit = split_unit(title)
        key = header_key(name, unit, "y%d" % len(keys))
        if key in drop:
            continue
        base, n = key, 2
        while key in keys:
            key, n = "%s_%d" % (base, n), n + 1
        keys.append(key)
        cols.append((key, unit, [float(v) for v in values]))
    if len(cols) < 2:
        raise DataError("%s has fewer than two columns of numbers" % filename)
    choice = next((c for want in prefer for c in cols if c[0] == want), cols[0])
    table = Table(stem, choice[0], choice[1], choice[2])
    for c in cols:
        if c is not choice:
            table.columns["%s.%s" % (stem, c[0])] = (c[1], c[2])
    return table


def frames_table(stem: str, filename: str, frames: List[Any], what: str) -> Table:
    """Camera frames as a Table: a point per frame (x: its number, from 0), the frames kept as a run's camera frames
    are; with several, each one's mean and highest value as columns, so how they change reads as numbers."""
    import numpy as np
    if not frames:
        raise DataError("%s holds no frame" % filename)
    if len(frames) > MAX_FRAMES:
        raise DataError("%s has more than %d frames" % (filename, MAX_FRAMES))
    first = np.asarray(frames[0])
    unit = "counts" if first.dtype.kind in "biu" else ""
    key = "%s.frame" % stem
    table = Table(stem, "frame", "", [float(i) for i in range(len(frames))], frames=(key, unit, frames), fits=False)
    if len(frames) > 1:
        table.columns["%s.mean" % stem] = (unit, [float(np.mean(f)) for f in frames])
        table.columns["%s.max" % stem] = (unit, [float(np.max(f)) for f in frames])
    low = min(float(np.nanmin(f)) for f in frames)
    high = max(float(np.nanmax(f)) for f in frames)
    shapes = {np.asarray(f).shape[:2] for f in frames}
    size = "%dx%d" % (first.shape[1], first.shape[0]) if len(shapes) == 1 else "different sizes"
    table.notes.append("%s: %s, %d frame%s of %s pixels (%s%s), values %g to %g" % (
        filename, what, len(frames), "" if len(frames) == 1 else "s", size, first.dtype.name,
        ", colour" if first.ndim == 3 else "", low, high))
    return table


def read_mat(p: Path) -> Table:
    """A MATLAB .mat file (matfile.py reads it): a Special Measure run as its scan lays it out
    (importers/specialmeasure.py), else its numeric variables as a .npz's arrays are read (importers/arrays.py)."""
    import numpy as np
    from . import matfile
    from .importers import arrays, specialmeasure
    variables = matfile.load(p)
    if specialmeasure.is_scan(variables.get("scan")):
        return specialmeasure.run_table(p, variables)
    if specialmeasure.is_scan(variables.get("smscan")) and len(variables) == 1:
        raise DataError("%s holds a Special Measure scan (smscan), not a run: its runs are the NNN_name.mat files "
                        "smrun saves" % p.name)
    return arrays.from_variables(key_of(p.stem, "data"), p.name, variables, np)


def read_tiff(p: Path) -> Table:
    from .importers import tiff
    frames = tiff.read(p.read_bytes(), p.name)
    return frames_table(key_of(p.stem, "image"), p.name, frames, "a TIFF image" if len(frames) == 1 else
                        "a TIFF stack")


def read_xlsx(p: Path) -> Table:
    """An Arbin export's Channel sheets one after another, else the workbook's first sheet with numbers."""
    from .importers import arbin, xlsx
    try:
        sheets = xlsx.sheets(p)
    except DataError as e:
        raise DataError("%s: %s" % (p.name, e))
    stem = key_of(p.stem, "data")
    channel = arbin.points_sheets(sheets)
    if channel:
        table = table_from_rows(stem, p.name, arbin.joined(channel), comma=False, grid=False)
        if len(channel) > 1:
            table.notes.append("%s: %d sheets of points, one after another" % (p.name, len(channel)))
        return table
    problems = []
    for n, (_, rows) in enumerate(sheets):
        if not any(any(c not in (None, "") for c in r) for r in rows):
            continue
        try:
            table = table_from_rows(stem, p.name, rows, comma=False)
        except DataError as e:
            problems.append(str(e))
            continue
        if len(sheets) > 1:
            table.notes.append("%s: sheet %d of %d read (the first with numbers)" % (p.name, n + 1, len(sheets)))
        return table
    raise DataError(problems[0] if len(problems) == 1 else "%s holds no sheet with rows of numbers" % p.name)


def _lightfield_csv(stem: str, filename: str, cols: Dict[str, List[Optional[float]]], wl_unit: str) -> Table:
    """LightField's long CSV export (a row per pixel, with Frame and Row): each frame's rows summed per wavelength,
    the frames averaged, as LightField shows a spectrum."""
    wl, it, fr = cols["wavelength"], cols["intensity"], cols.get("frame")
    sums: Dict[float, Dict[float, float]] = {}
    for i, w in enumerate(wl):
        if w is None or it[i] is None:
            continue
        frame = fr[i] if fr is not None and fr[i] is not None else 0.0
        sums.setdefault(w, {}).setdefault(frame, 0.0)
        sums[w][frame] += it[i]
    xs = sorted(sums)
    table = Table(stem, "wavelength", wl_unit or "nm", xs)
    table.columns["%s.counts" % stem] = ("counts", [sum(sums[x].values()) / len(sums[x]) for x in xs])
    frames = len({v for v in fr if v is not None}) if fr is not None else 1
    table.notes.append("%s: LightField's export, rows summed and %d frame%s averaged" % (
        filename, frames, "" if frames == 1 else "s"))
    return table


# ------------------------------------------------------------------ LightField's .spe

SPE_TYPES = {0: "<f4", 1: "<i4", 2: "<i2", 3: "<u2", 5: "<f8", 6: "<u1", 8: "<u4"}
PIXELS = {"MonochromeUnsigned16": "<u2", "MonochromeUnsigned32": "<u4", "MonochromeFloating32": "<f4"}


def read_spe(p: Path) -> Table:
    """A LightField (SPE 3.0) or WinSpec (2.x) file: each frame's rows summed per column, the frames averaged; the
    wavelengths from its calibration (SPE 3.0), else pixel numbers."""
    import numpy as np
    raw = p.read_bytes()
    if len(raw) < 4100:
        raise DataError("%s is too short for an .spe file" % p.name)
    head = np.frombuffer(raw[:4100], dtype=np.uint8)

    def at(offset: int, kind: str) -> Any:
        return np.frombuffer(head[offset:offset + np.dtype(kind).itemsize].tobytes(), dtype=kind)[0]
    width, height = int(at(42, "<u2")), int(at(656, "<u2"))
    frames, version = int(at(1446, "<i4")), float(at(1992, "<f4"))
    kind = SPE_TYPES.get(int(at(108, "<i2")))
    stride = width * height * (np.dtype(kind).itemsize if kind else 0)
    wavelengths: List[float] = []
    notes = []
    if version >= 3.0:
        footer = raw[int(at(678, "<u8")):]
        frames, width, height, kind, stride, wavelengths = _spe3_layout(footer, frames, width, height, kind, stride)
    if not kind or width <= 0 or height <= 0 or frames <= 0:
        raise DataError("%s: Kelvin can't read this .spe file's layout" % p.name)
    size = width * height * np.dtype(kind).itemsize
    spectra = []
    for k in range(frames):
        start = 4100 + k * stride
        block = raw[start:start + size]
        if len(block) < size:
            break
        image = np.frombuffer(block, dtype=kind).astype(float).reshape(height, width)
        spectra.append(image.sum(axis=0))
    if not spectra:
        raise DataError("%s holds no complete frame" % p.name)
    spectrum = np.mean(spectra, axis=0)
    stem = key_of(p.stem, "spectrum")
    if len(wavelengths) == width:
        table = Table(stem, "wavelength", "nm", [float(w) for w in wavelengths])
    else:
        table = Table(stem, "pixel", "", [float(i) for i in range(width)])
        notes.append("%s: no wavelength calibration in the file; x is the pixel number" % p.name)
    table.columns["%s.counts" % stem] = ("counts", [float(v) for v in spectrum])
    notes.append("%s: %d frame%s of %dx%d, rows summed%s" % (p.name, len(spectra), "" if len(spectra) == 1 else "s",
                                                          width, height, ", frames averaged" if len(spectra) > 1 else ""))
    table.notes += notes
    return table


def _spe3_layout(footer: bytes, frames: int, width: int, height: int, kind: Any, stride: int) -> Tuple[Any, ...]:
    """SPE 3.0's XML footer: the frame's layout (the first region) and the wavelength of each of its columns."""
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(footer.decode("utf-8", errors="replace").strip("\x00 \r\n"))
    except ET.ParseError:
        return frames, width, height, kind, stride, []

    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]
    frame = next((e for e in root.iter() if local(e.tag) == "DataBlock" and e.get("type") == "Frame"), None)
    region = next((e for e in frame.iter() if local(e.tag) == "DataBlock" and e.get("type") == "Region"), None) \
        if frame is not None else None
    if frame is not None:
        frames = int(frame.get("count") or frames)
        kind = PIXELS.get(frame.get("pixelFormat") or "", kind)
        stride = int(frame.get("stride") or frame.get("size") or stride)
    if region is not None:
        width, height = int(region.get("width") or width), int(region.get("height") or height)
    wavelengths: List[float] = []
    for e in root.iter():
        if local(e.tag) == "Wavelength" and e.text and "," in e.text:
            wavelengths = [float(v) for v in e.text.split(",") if v.strip()]
            break
    mapping = next((e for e in root.iter() if local(e.tag) == "SensorMapping"), None)
    if wavelengths and len(wavelengths) != width and mapping is not None:   # a region of the sensor, maybe binned
        x0, step = int(mapping.get("x") or 0), max(1, int(mapping.get("xBinning") or 1))
        picked = [sum(wavelengths[x0 + k * step:x0 + (k + 1) * step]) / step for k in range(width)
                  if x0 + (k + 1) * step <= len(wavelengths)]
        wavelengths = picked if len(picked) == width else wavelengths
    return frames, width, height, kind, stride, wavelengths


# ------------------------------------------------------------------ an import's columns: names, x, files side by side

# the quantities a sweep moves: a column of one of them that moves one way through a log is what was swept, not read
SWEPT = ("temperature", "magnetic_field", "voltage", "current", "frequency", "wavelength", "position", "angle",
         "power")
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}(\.[A-Za-z][A-Za-z0-9_]{0,39})?$")   # a name compute reads bare
_CLOCK_NAME = re.compile(r"time|zeit|elapsed|stamp|^sec|^datum$|^date$", re.I)
_SERIES = re.compile(r"^\s*(time[\s_-]*series|timeseries|monitor(ing)?)\s*$", re.I)
PAIR_AS_IS = ("time", "x", "elapsed", "row", "rows")   # pair_on: the files' x values as they are, as asked


@dataclass
class _Col:
    """A column of one of the files, by its own name (its key without the file's), until assemble names it."""
    owner: int
    short: str
    unit: str
    values: List[float]
    name: str = ""
    clock: bool = False   # its file's time (its clock, or its x in elapsed seconds), not a reading


def _taken() -> set:
    """Names a column never has bare: Kelvin's own i and t, and what an expression reads as something else (its
    functions, its constants, Python's own words)."""
    import keyword
    from . import expr
    return {"i", "t", "col"} | {k.lower() for k in expr.CONSTANTS} | set(expr._POINT_FUNCS) | set(keyword.kwlist)


def series(kind: Any) -> bool:
    """Whether an import's analysis type says it is a time series (the clock is its x, by the person's word)."""
    return bool(_SERIES.match(str(kind or "")))


# what an analysis type written as y(x) names as its x (R(T): a temperature), or by its word
_TYPED_X = {"T": "temperature", "B": "magnetic_field", "H": "magnetic_field", "f": "frequency",
            "λ": "wavelength", "lambda": "wavelength", "V": "voltage", "Vg": "voltage", "I": "current"}
_TYPED_WORDS = (("magnetoresistance", "magnetic_field"), ("hall", "magnetic_field"), ("cooldown", "temperature"),
                ("warm", "temperature"))


def typed_x(kind: Any) -> str:
    """The quantity an import's analysis type says its x is (rundata.quantity_of's words): R(T) a temperature, R(B)
    and magnetoresistance a field; "" when it says none."""
    text = str(kind or "").strip()
    m = re.search(r"\(\s*([A-Za-zλ_]+)\s*\)\s*$", text)
    if m:
        return _TYPED_X.get(m.group(1), "")   # as written: R(t) is against time, R(T) a temperature
    low = text.lower()
    return next((q for w, q in _TYPED_WORDS if w in low), "")


def _cols(n: int, t: Table) -> List[_Col]:
    prefix = t.name + "."
    return [_Col(n, k[len(prefix):] if k.startswith(prefix) else k, u, list(v), clock=k == t.clock)
            for k, (u, v) in t.columns.items()]


def _close(a: Sequence[float], b: Sequence[float]) -> bool:
    return len(a) == len(b) and all(abs(u - v) <= 1e-6 * max(1.0, abs(u)) or (u != u and v != v) for u, v in zip(a, b))


def _timed(t: Table) -> bool:
    """Whether a file's x is its time: its clock (dates and times as seconds), or seconds named as a time (time (s),
    Elapsed (s), t (s)), its own or a column of dates beside it."""
    return t.x_unit == "s" and (t.clock == t.x_key or t.x_key in ("t", "x_t") or bool(_CLOCK_NAME.search(t.x_key)))


def _apart(tables: List[Table]) -> str:
    """Whether files' clocks may start apart: "" when their dates say they start together (within a second, or a
    row's step of the first's clock); "different" when they say otherwise; "unknown" when a file gives no date. A
    start not known was taken for one shared: two undated logs, one cooling and one warming, went side by side."""
    starts = [t.started for t in tables if t.started is not None]
    steps = [abs(b - a) for a, b in zip(tables[0].x, tables[0].x[1:]) if a == a and b == b and b != a]
    step = sorted(steps)[len(steps) // 2] if steps else 0.0
    if starts and (max(starts) - min(starts)).total_seconds() > max(1.0, step):
        return "different"
    return "unknown" if len(starts) < len(tables) else ""


def together(a: Table, b: Table) -> bool:
    """Whether two files of a folder are one measurement's, to go side by side in one run: both dated, their dates
    say they started together (_apart), on the same x values; anything else is a run of its own (import_data)."""
    if a.started is None or b.started is None or a.frames or b.frames or (a.outer is None) != (b.outer is None):
        return False
    return not _apart([a, b]) and _close(a.x, b.x)


def dated_by_header(table: Table, when: Optional[datetime]) -> Table:
    """A maker's file's start as its header gives it (LabVIEW's Date and Time, EC-Lab's "Acquisition started on",
    Gamry's DATE and TIME) as when it was measured: its clock (its x, or its time column, in s) and its end by that
    clock. Kept only in a note, it was 'measured: unknown (its file gives no date or time)' a few lines above the
    note's date, and two LabVIEW logs of two dates went side by side on their elapsed seconds (review of 0.3.62)."""
    if when is None or table.started is not None:
        return table
    timed = [k for k, (u, _) in table.columns.items() if u == "s" and _CLOCK_NAME.search(k.rsplit(".", 1)[-1])]
    key = table.x_key if table.x_unit == "s" and _CLOCK_NAME.search(table.x_key) else min(
        timed, key=lambda k: k.rsplit(".", 1)[-1] != "time", default="")   # time before EC-Lab's step time
    table.started = when
    if key:
        table.clock = key
        finite = [v for v in (table.x if key == table.x_key else table.columns[key][1]) if v == v]
        table.ended = when + timedelta(seconds=max(finite) - min(finite)) if finite else None
    return table


def _when(t: Table) -> str:
    return t.started.isoformat(sep=" ", timespec="seconds") if t.started else "no date"


def _turns(values: Sequence[float], noise: float = 0.05) -> bool:
    """Whether a column goes one way and then back by more than its noise (a field swept up and down, a cooldown then
    a warm-up): the most it ever goes back, whichever its way, over 5 % of its span."""
    vals = [v for v in values if v == v]
    span = (max(vals) - min(vals)) if vals else 0.0
    if span <= 0:
        return False
    up = down = 0.0   # the most it falls back from a high on the way up, and rises back from a low on the way down
    hi = lo = vals[0]
    for v in vals:
        hi, lo = max(hi, v), min(lo, v)
        up, down = max(up, hi - v), max(down, v - lo)
    return min(up, down) > noise * span


def _interp(at: Sequence[float], xs: Sequence[float], ys: Sequence[float]) -> List[float]:
    """ys (at xs) at the values `at`, linearly between neighbours; NaN outside xs' range (never extrapolated). Equal
    xs: their ys' mean."""
    import bisect
    nan = float("nan")
    pts: Dict[float, List[float]] = {}
    for a, b in zip(xs, ys):
        if a == a and b == b:
            pts.setdefault(a, []).append(b)
    keys = sorted(pts)
    vals = [sum(pts[k]) / len(pts[k]) for k in keys]
    out: List[float] = []
    for v in at:
        if v != v or not keys or v < keys[0] or v > keys[-1]:
            out.append(nan)
            continue
        j = bisect.bisect_left(keys, v)
        if keys[j] == v:
            out.append(vals[j])
            continue
        x0, x1, y0, y1 = keys[j - 1], keys[j], vals[j - 1], vals[j]
        out.append(y0 + (y1 - y0) * (v - x0) / (x1 - x0))
    return out


def _pair(tables: List[Table], pair_on: str) -> Tuple[Tuple[str, str, List[float]], Any, List[_Col], List[str], str]:
    """The files side by side: (x as (key, unit, values), the outer axis, every column, the notes, how they were
    paired: "" for one file, "x" on their x values, else the column they were paired on). On their x values as they
    are when those agree and their clocks start together, or when pair_on says "time" (said, with both dates); on a
    column every file has (pair_on: temperature), the first's values as x and the others' columns interpolated onto
    them. Files on their elapsed seconds are paired on them unasked only when their dates say they started together
    (_apart): row k of one sat beside row k of the other, measured weeks apart at another temperature (Ngozi, F020),
    and so did undated logs. DataError: refused, saying why and what would do."""
    first = tables[0]
    notes = [n for t in tables for n in t.notes]
    x = (first.x_key, first.x_unit, list(first.x))
    if len(tables) == 1:
        return x, first.outer, _cols(0, first), notes, ""
    framed = next((t for t in tables if t.frames), None)
    if framed is not None:
        raise DataError("%s holds camera frames: import it on its own" % framed.name)
    how = str(pair_on or "").strip()
    # on their elapsed seconds only when their dates say they started together: a file's x in seconds of its own
    # (time (s), Elapsed beside its dates, a maker's) from another day, or from a day it doesn't give, is another
    # measurement's row k (F020, F040; the review of 0.3.62)
    apart = _apart(tables) if any(_timed(t) for t in tables) else ""
    names = ", ".join("%s (%s)" % (t.name, _when(t)) for t in tables)
    known = apart == "different"
    if not how or how.lower() in PAIR_AS_IS:
        if apart and not how:
            from .rundata import quantity_of
            shared = sorted(set.intersection(*[{c.short for c in _cols(n, t)} | {t.x_key} for n, t in
                                               enumerate(tables)]) - {first.x_key})
            units = {c.short: c.unit for c in _cols(0, first)}
            shared = [s for s in shared if quantity_of(s, units.get(s, "")) in SWEPT] or shared   # an axis, not R
            raise DataError(
                "%s: %s. Side by side on their elapsed seconds, row k of one would sit beside row k of the other, "
                "%smeasured at another time. Import them one at a time, as runs of their own, or pair them on a "
                "column they share (pair_on: %s, the others' values interpolated onto the first's)%s, or say pair_on: "
                "'time' to pair them on elapsed seconds all the same" % (
                    "these files' clocks start at different times" if known else
                    "nothing says these files' clocks start together", names, "" if known else "perhaps ",
                    " or ".join("'%s'" % s for s in shared[:3]) if shared else "the name of a column every file has",
                    "" if shared else " (they share none)"))
        for t in tables[1:]:
            if not _close(t.x, first.x):
                raise DataError("%s's x values differ from %s's: import them one at a time, or pair them on a column "
                                "they share (pair_on)" % (t.name, first.name))
            if (t.outer is None) != (first.outer is None) or (t.outer is not None and first.outer is not None
                                                              and not _close(t.outer[2], first.outer[2])):
                raise DataError("%s's scan differs from %s's: import them one at a time" % (t.name, first.name))
        if apart:
            notes.insert(0, "paired on their elapsed seconds, as asked, though %s: %s" % (
                "their clocks start at different times" if known else "nothing says their clocks start together",
                names))
        return x, first.outer, [c for n, t in enumerate(tables) for c in _cols(n, t)], notes, "x"
    if any(t.outer for t in tables):
        raise DataError("2-D scans are paired only on their own axes: import them one at a time")
    wants = _pair_columns(how, tables)
    want = wants[0]
    picked: List[Tuple[str, List[float], List[_Col]]] = []   # each file's pair column: (unit, values, its others)
    for n, t in enumerate(tables):
        cols = [_Col(n, t.x_key, t.x_unit, list(t.x), clock=_timed(t))] + _cols(n, t)
        hit = [c for c in cols if c.short.lower() == wants[n]]
        if not hit:
            raise DataError("pair_on: %s has no column %s (its columns: %s)" % (
                t.name, wants[n], ", ".join(c.short for c in cols)))
        picked.append((hit[0].unit, hit[0].values, [c for c in cols if c is not hit[0]]))
    how = next(c.short for c in [_Col(0, first.x_key, first.x_unit, [])] + _cols(0, first) if c.short.lower() == want)
    unit, base, out = picked[0][0], picked[0][1], list(picked[0][2])
    said = []
    for n, (u, values, cols) in enumerate(picked[1:], 1):
        if u != unit and u and unit:
            from .units import converter
            try:   # a temperature in °C beside one in K: its offset too (0.3.62's follow-up, L10)
                k, zero = converter(u, unit)
            except (ValueError, KeyError, TypeError):
                raise DataError("pair_on: %s's %s is in %s, %s's in %s, which don't convert" % (
                    tables[n].name, how, u, first.name, unit))
            values = [v * k + zero for v in values]
        finite = [v for v in values if v == v]
        if not finite:
            raise DataError("pair_on: %s's %s holds no numbers" % (tables[n].name, how))
        lo, hi = min(finite), max(finite)
        if _turns(finite):   # two values at one field: interpolated, its way up and way down were averaged, unsaid
            raise DataError("pair_on: %s's %s goes one way and back (from %g to %g%s and back), so at one %s it has a "
                            "value on each way, and they can't be put at %s's %s as one: import its ways one at a "
                            "time (each a file of its own), or pair on a column that runs one way through it" % (
                                tables[n].name, how, finite[0], hi if abs(hi - finite[0]) > abs(lo - finite[0]) else
                                lo, " " + unit if unit else "", how, first.name, how))
        outside = sum(1 for v in base if v == v and not lo <= v <= hi)
        for c in cols:
            c.values = _interp(base, values, c.values)
        out += cols
        said.append("%s's columns interpolated onto %s's %s (linearly, within its %s from %g to %g%s%s%s)" % (
            tables[n].name, first.name, how, how, lo, hi, " " + unit if unit else "",
            ", converted from %s" % u if u and unit and u != unit else "",
            "; %d row%s outside it left empty" % (outside, "" if outside == 1 else "s") if outside else ""))
    hit = next(c for c in [_Col(0, first.x_key, first.x_unit, [])] + _cols(0, first) if c.short.lower() == want)
    notes[:0] = ["paired on %s: %s" % (hit.short, "; ".join(said))]
    return (hit.short, unit, list(base)), None, out, notes, hit.short


def new_files(read: List[Tuple[str, Any, Dict[str, Any]]], known: Dict[str, List[Tuple[str, str]]]
              ) -> Tuple[List[Tuple[str, Any, Dict[str, Any]]], List[str]]:
    """A folder's files read (path, table, source) less those a run already holds, by their SHA-256 (known: its first
    16 characters to (run, when)), and those named with their run: a folder imported after its files made a second
    run of each (Ngozi, c24). In the folder itself only one file saved twice under one name (warmup.txt and its
    byte-identical warmup.xls) is one: two files of their own that happen to hold the same bytes (a logger's ch1.csv
    and ch2.csv) are both imported, side by side when they started together."""
    fresh, again = [], []
    seen: Dict[Tuple[str, str], str] = {}   # this folder's own copies, by (SHA-256, name without its extension)
    for item in read:
        sha = str(item[2].get("sha256") or "")[:16]
        runs = known.get(sha) or [] if sha else []
        twice = (sha, Path(item[0]).stem.lower())
        if runs:
            again.append("%s is run %s" % (Path(item[0]).name, runs[-1][0]))
        elif sha and twice in seen:
            again.append("%s is the same file as %s" % (Path(item[0]).name, seen[twice]))
        else:
            fresh.append(item)
            if sha:
                seen[twice] = Path(item[0]).name
    return fresh, again


def _pair_columns(how: str, tables: List[Table]) -> List[str]:
    """pair_on's column in each file: one name for all ("temperature"), or one per file, in order ("temperature;
    sample_temp") or by file ("laba.csv: temperature; labb.csv: sample_temp"): two labs name one thermometer
    differently (Ngozi)."""
    parts = [p.strip() for p in re.split(r"[;,]", how) if p.strip()]
    if len(parts) <= 1 and ":" not in how:
        return [how.strip().lower()] * len(tables)
    by_file = {}
    for p in parts:
        if ":" in p:
            f, c = p.rsplit(":", 1)
            by_file[key_of(Path(f.strip()).stem, "_")] = c.strip().lower()
    if by_file:
        out = [by_file.get(t.name.lower(), by_file.get(key_of(t.name, "_"), "")) for t in tables]
        missing = [t.name for t, c in zip(tables, out) if not c]
        if missing:
            raise DataError("pair_on names no column for %s" % ", ".join(missing))
        return out
    if len(parts) != len(tables):
        raise DataError("pair_on names %d columns for %d files: one, or one for each file in order" % (
            len(parts), len(tables)))
    return [p.lower() for p in parts]


def _sweeps(c: _Col) -> bool:
    """Whether a column moves strictly one way through a log and is of a quantity a sweep moves (a temperature as a
    cryostat cools, a field ramped): what was swept, not read, beside the file's clock."""
    from .rundata import quantity_of
    vals = [v for v in c.values if v == v]
    if len(vals) < 5 or c.unit == "s" or counts_rows(vals, c.short) or quantity_of(c.short, c.unit) not in SWEPT:
        return False
    d = [b - a for a, b in zip(vals, vals[1:])]
    return all(v > 0 for v in d) or all(v < 0 for v in d)


def _renames(rename: Any) -> Dict[str, str]:
    if not rename:
        return {}
    if not isinstance(rename, dict):
        raise DataError("rename is {old name: new name}, e.g. {\"samplea.r\": \"R_A\"}")
    import keyword
    from . import expr
    out = {str(k).strip(): str(v).strip() for k, v in rename.items()}
    for old, new in out.items():
        name, unit = rename_unit(new)
        if unit and not name:   # {"x_scan1": "(V)"}: its unit set at import, its name kept
            continue
        new = name
        if not _NAME.match(new) or new in ("i", "t") or any(keyword.iskeyword(p) for p in new.split(".")) \
                or ("." not in new and (new in expr.CONSTANTS or new in expr._POINT_FUNCS or new == "col")):
            raise DataError("rename: %r isn't a name a column can have: letters, digits and _, starting with a letter "
                            "(one . allowed), never i or t (each point's number and time), nor a function's or a "
                            "constant's name in an expression (exp, max, pi, h...)" % new)
    return out


def rename_unit(new: Any) -> Tuple[str, str]:
    """A rename's new name and the unit it sets: "X2 (V)" and "(V)" set V, set off from the name; "R(T)" is a name,
    never R in tesla. ("R(T)", "") for one that sets none."""
    new = str(new or "").strip()
    if not new.endswith((")", "]")):
        return new, ""
    name, unit = split_unit(new)
    if not unit or (name.strip() and not re.search(r"\s[(\[][^()\[\]]*[)\]]$", new)):
        return new, ""
    return name.strip(), unit


def _set_unit(name: str, own: str, values: List[float], unit: str, notes: List[str]
              ) -> Tuple[List[float], str]:
    """A column's values and unit once a rename set its unit: taken in it where it had none, converted where it had one
    (Ω to mΩ, K to °C), refused where its unit can't be shown in it. A rename over a known unit relabelled it without
    converting: r (Ohm) renamed 'r (V)' read 1 kV (review of 0.3.64). The unit set is said."""
    from . import units
    if not own or units.same(own, unit):
        if not own:
            notes.append("%s in %s, as rename says" % (name, units.spelled(unit)))
        return values, unit
    try:
        scale, offset = units.converter(own, unit)
    except (units.UnitError, ValueError, ZeroDivisionError):
        raise DataError("rename: %s is in %s by its header, which can't be shown in %s: rename it without a unit, or "
                        "with one %s converts to" % (name, units.spelled(own), units.spelled(unit),
                                                     units.spelled(own)))
    notes.append("%s converted from %s to %s, as rename says" % (name, units.spelled(own), units.spelled(unit)))
    return [v * scale + offset for v in values], unit


def _paired_names(tables: List[Table], renames: Dict[str, str], pair_on: str
                  ) -> Tuple[List[Table], Dict[str, str], Dict[str, str]]:
    """A rename to the name pair_on gives, applied to each file before they are paired: two labs' thermometers
    (sample_temp beside temperature) pair once one is renamed, as the person asked. pair_on looked for the name before
    rename ran, and refused (Ngozi, F226). (the files, the renames left for after, what was renamed: {file.old: new})."""
    want = str(pair_on or "").strip().lower()
    early = {old: new for old, new in renames.items() if want and new.lower() == want}
    if not early:
        return tables, renames, {}
    out: List[Table] = []
    done: Dict[str, str] = {}
    used = set()
    for t in tables:
        prefix = t.name + "."
        for old, new in early.items():
            said = old.strip().lower()
            short = said[len(prefix):] if said.startswith(prefix.lower()) else said
            if "." in short and not said.startswith(prefix.lower()):   # another file's column
                continue
            shorts = {(k[len(prefix):] if k.startswith(prefix) else k).lower(): k for k in [t.x_key] + list(t.columns)}
            hits = {shorts[s] for s in (short, column_key(split_unit(old)[0], "_").lower()) if s in shorts}
            if len(hits) != 1 or want in shorts:   # none, or the file has the name already
                continue
            k = hits.pop()
            named = (prefix + new) if k.startswith(prefix) else new
            if k == t.x_key:
                t = replace(t, x_key=named)
            else:
                t = replace(t, columns={(named if c == k else c): v for c, v in t.columns.items()},
                            clock=named if t.clock == k else t.clock)
            done["%s.%s" % (t.name, k[len(prefix):] if k.startswith(prefix) else k)] = new
            used.add(old)
        out.append(t)
    return out, {k: v for k, v in renames.items() if k not in used}, done


def assemble(tables: List[Table], x: str = "", rename: Any = None, pair_on: str = "",
             time_series: bool = False, analysis_x: str = "", analysis_type: str = "") -> Table:
    """An import's table, the one place its columns get their names and its x: import_data, a file attached in a chat
    and Special Measure's runs alike.
    - several files side by side: _pair;
    - names: each column's own (its header's key), prefixed by its file's only where another file's column, the run's
      x, Kelvin's own i and t, or a word an expression reads as something else has it: 'samplea_rt_cooldown_ppms.r'
      was repeated in every expression (Kenji, Ngozi, F106, F117); rename ({old: new}) then names any as asked;
    - x: the column asked (by its name before or after rename; analysis_x, said too, the same column by any of its
      names: x temperature and analysis x T are one); else, where the file's x is its time and one column
      of a quantity a sweep moves (temperature, field...) moves one way through it beside another reading, that
      column, said; two or more such: the clock stays, and lead asks which; one alone (a discharge's V(t)): the clock
      stays. time_series: the person said so, and the clock stays;
    - clocks: the columns that tell the files' time, kept as columns but never a reading (rundata.readings).
    DataError: not imported, saying why."""
    if not tables:
        raise DataError("no file to import")
    renames = _renames(rename)
    tables, renames, early = _paired_names(tables, renames, pair_on)
    first = tables[0]
    (xk, xu, xv), outer, cols, notes, paired = _pair(tables, pair_on)
    if xk in ("i", "t"):   # an x named I (a current) or T (a temperature) keeps its numbers under another name
        xk = "x_" + xk
    if outer and outer[0] in ("i", "t"):
        outer = ("x_" + outer[0],) + tuple(outer[1:])
    taken = _taken() | {xk.lower()} | ({outer[0].lower()} if outer else set())
    count = Counter(c.short.lower() for c in cols)
    used: set = set()
    for c in cols:
        name = c.short if count[c.short.lower()] == 1 and c.short.lower() not in taken else \
            "%s.%s" % (tables[c.owner].name, c.short)
        base, n = name, 2
        while name.lower() in used:   # two files of one name
            name, n = "%s_%d" % (base, n), n + 1
        used.add(name.lower())
        c.name = name
    frames = first.frames
    on_column = paired not in ("", "x")   # paired on a column: the first file's own x is a column now
    timed = not on_column and _timed(first)   # x is the files' time: a column of one moving one way may be x
    clock = ""   # the file's clock, by its name in the run
    if first.clock and first.clock == first.x_key and not on_column:
        clock = xk
    elif first.clock:
        own = first.clock[len(first.name) + 1:] if first.clock.startswith(first.name + ".") else first.clock
        clock = next((c.name for c in cols if c.owner == 0 and c.short == own), "")
    own_x = first.x_key.lower() if not on_column else xk.lower()

    def find(name: str, what: str) -> Optional[_Col]:
        """The column a person named, by its name now, its file's and its own (when only one file has it); None
        for the run's x. DataError: no such column, or two."""
        want = name.strip().lower()
        said, unit = split_unit(name)   # as the file's header wrote it: T (K), or T for a temperature in K
        if want in (xk.lower(), own_x) or header_key(said, unit or xu, "_").lower() == own_x:
            return None
        hits = [c for c in cols if want in (c.name.lower(), "%s.%s" % (tables[c.owner].name, c.short.lower()))]
        hits = hits or [c for c in cols if c.short.lower() == want]
        hits = hits or [c for c in cols if header_key(said, unit or c.unit, "_").lower() == c.short.lower()]
        if len(hits) == 1:
            return hits[0]
        if hits:
            raise DataError("%s: %s is in %d files: name it as %s" % (what, name, len(hits), " or ".join(
                c.name for c in hits)))
        raise DataError("%s: no column %s (x is %s; the columns: %s)" % (what, name, xk, ", ".join(
            c.name for c in cols) or "none"))
    renamed: Dict[str, str] = dict(early)
    for old, new in renames.items():
        c = find(old, "rename")
        new, unit = rename_unit(new)   # "X2 (V)", "(V)": a unit set
        new = new or (xk if c is None else c.name)
        if c is None:
            if unit:
                xv, xu = _set_unit(xk, xu, list(xv), unit, notes)
            renamed[xk] = new if not unit else "%s (%s)" % (new, unit)
            clock = new if clock == xk else clock
            xk = own_x = new
        else:
            if unit:
                c.values, c.unit = _set_unit(c.name, c.unit, list(c.values), unit, notes)
            renamed[c.name] = new if not unit else "%s (%s)" % (new, unit)
            clock = new if clock == c.name else clock
            c.name = new
    finals = [xk] + [c.name for c in cols] + ([outer[0]] if outer else [])
    twice = [k for k, v in Counter(n.lower() for n in finals).items() if v > 1]
    if twice:
        raise DataError("rename: two columns would be named %s" % ", ".join(twice))
    lead: List[str] = []
    how = "paired" if on_column else "file"
    chosen: Optional[_Col] = None
    other = analysis_x if analysis_x and analysis_x.strip().lower() != x.strip().lower() else ""
    if x and (outer is not None or frames is not None):
        if any(n.strip().lower() not in (xk.lower(), first.x_key.lower()) for n in [x] + ([other] if other else [])):
            raise DataError("x: a 2-D scan's or a stack of frames' axes are set by its layout: import it without x")
    elif x:
        chosen = find(x, "x")
        how = "asked"
        if other and find(other, "analysis x") is not chosen:   # one column, said two ways, is one x
            raise DataError("x is %s but analysis x is %s: say one" % (x, other))
        if chosen is None:
            lead.append("x: %s%s, as asked" % (xk, " (%s)" % xu if xu else ""))
    elif not time_series and outer is None and frames is None and timed and all(t.fits for t in tables):
        # (a maker's record, a cycler's or a potentiostat's, runs on its time: its voltage rising is no sweep)
        readings = [c for c in cols if not c.clock and not counts_rows(c.values, c.short)]
        moving = [c for c in readings if _sweeps(c)]
        told = typed_x(analysis_type)
        if told and len(moving) > 1:   # R(T) says which of them: the measured voltage moving with R is no axis
            # (with R(T) and no x, an import asked "which column is x?" of temperature and u: Ngozi, F218)
            from .rundata import quantity_of
            typed = [c for c in moving if quantity_of(c.short, c.unit) == told]
            if len(typed) == 1:
                moving, how = typed, "typed"
        # one reading alone that moves one way is what the log followed through time (a discharge V(t), a heat
        # pulse's T(t)): x stays the clock, or the clock was all the analysis had ('time falls exponentially with v')
        if len(moving) == 1 and (len(readings) > 1 or how == "typed"):
            chosen, how = moving[0], "typed" if how == "typed" else "inferred"
        elif len(moving) > 1:
            lead.append("which column is x? It is the file's clock, %s (s), for now, and %s each move one way through "
                        "it: import it again with x (one of them), or with analysis type 'time series' to keep the "
                        "clock" % (xk, " and ".join("%s%s" % (c.name, " (%s)" % c.unit if c.unit else "")
                                                    for c in moving)))
    if chosen is not None:   # the file's own x becomes a column, by its name, in the chosen one's place
        cols = [_Col(0, xk, xu, xv, xk, clock=timed) if c is chosen else c for c in cols]
        ok = [i for i, v in enumerate(chosen.values) if v == v]
        lo, hi = chosen.values[ok[0]] if ok else 0.0, chosen.values[ok[-1]] if ok else 0.0
        kept = " (its clock is kept as column %s, in s)" % xk if xk == clock else " (%s is kept as a column)" % xk
        if how == "asked":
            lead.append("x: %s%s, as asked%s" % (chosen.name, " (%s)" % chosen.unit if chosen.unit else "", kept))
        else:
            lead.append("x: %s%s, which moves one way through the file, from %g to %g%s%s%s. Say x, or analysis "
                        "type 'time series', to import it on another" % (
                            chosen.name, " (%s)" % chosen.unit if chosen.unit else "", lo, hi,
                            " " + chosen.unit if chosen.unit else "",
                            ", as analysis type %s says" % analysis_type if how == "typed" else "", kept))
            how = "inferred"   # (the record's word for an x Kelvin chose)
        if len(ok) < len(chosen.values):   # a point without an x is no point of the run
            gone = len(chosen.values) - len(ok)
            notes.append("%d row%s without a %s left out" % (gone, "" if gone == 1 else "s", chosen.name))
            for c in cols:
                c.values = [c.values[i] for i in ok]
        xk, xu, xv = chosen.name, chosen.unit, [chosen.values[i] for i in ok]
    started = [t.started for t in tables if t.started is not None]
    ended = [t.ended for t in tables if t.ended is not None]
    out = Table(first.name, xk, xu, xv, {c.name: (c.unit, c.values) for c in cols}, notes, outer, frames,
                all(t.fits for t in tables), min(started) if started else None, max(ended) if ended else None,
                clock, lead, how, renamed, paired, clocks=[c.name for c in cols if c.clock])
    days = [t.day for t in tables if t.day]
    if not started and days:   # files that give only the day they were measured (an EC-Lab .mpr)
        out.day = min(days)
    return out


def merge(tables: List[Table], pair_on: str = "") -> Table:
    """The files' columns side by side (assemble, with nothing else asked)."""
    return assemble(tables, pair_on=pair_on)


# ------------------------------------------------------------------ where an import came from

COPY_MAX = 20 * 2 ** 20   # the files a run keeps copies of, in all: a bigger one is named by its SHA-256 alone


def stated(x: Any, analysis: Any) -> Tuple[str, Optional[Dict[str, str]], bool]:
    """What a person said of an import: (its x, the analysis asked, {type, x}, None when nothing was said; whether it
    is a time series). analysis: {type, x}, or its type alone. x and analysis x name one column, each in its own words
    (temperature, T): assemble checks they do, as it alone knows the columns. DataError: not as {type, x}."""
    a: Any = analysis or {}
    if isinstance(a, str):
        a = {"type": a}
    if not isinstance(a, dict) or set(a) - {"type", "x"}:
        raise DataError("analysis is {type, x}: what the data are (e.g. 'R(T)', 'magnetoresistance', 'time series') "
                        "and the column they are analysed against")
    kind, ax, x = str(a.get("type") or "").strip()[:60], str(a.get("x") or "").strip(), str(x or "").strip()
    return x or ax, ({"type": kind, "x": ax or x} if kind or x or ax else None), series(kind)


def measured(table: Optional[Table]) -> Dict[str, Optional[str]]:
    """When a file's own dates say it was measured, from and to (None: it gives none); a file that gives the day alone
    (EC-Lab's .mpr: "recorded on 2021-07-13"), that day, written as a date with no clock: never midnight."""
    stamp = lambda d: d.isoformat(timespec="milliseconds") if d else None  # noqa: E731
    day = getattr(table, "day", None) if table is not None and table.started is None else None
    return {"measured_at": stamp(table.started if table else None) or day,
            "measured_until": stamp(table.ended if table else None)}


def differs(a: Table, b: Table) -> str:
    """The first column whose numbers differ between two readings of one file (its x, its slow axis, a column: by its
    key), "" when none does: a date order read anew that moves its clock between rows changes its run's data, never
    only when it started (LabRuntime.redate)."""
    same = lambda u, v: len(u) == len(v) and all(p == q or (p != p and q != q) for p, q in zip(u, v))  # noqa: E731
    if not same(a.x, b.x):
        return a.x_key
    if (a.outer is None) != (b.outer is None) or (a.outer and b.outer and not same(a.outer[2], b.outer[2])):
        return (a.outer or b.outer)[0]
    for key in dict.fromkeys(list(a.columns) + list(b.columns)):
        if key not in a.columns or key not in b.columns or not same(a.columns[key][1], b.columns[key][1]):
            return key
    return ""


def _sha256(p: Path) -> Tuple[str, int]:
    """A file's SHA-256 and size, read as it is now."""
    import hashlib
    h, size = hashlib.sha256(), 0
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(4 << 20), b""):
            h.update(block)
            size += len(block)
    return h.hexdigest(), size


def source_of(path: Any, shown: str, table: Optional[Table] = None, attached: bool = False) -> Dict[str, Any]:
    """One file an import read, as its run records it: its name (as the person gave or attached it), where it was
    (none for a file attached in a chat: the folder it was put in for the import is gone with it, and named a place
    that never held the person's file), its SHA-256 and size, and when its own dates say it was measured (measured;
    None: it gives none). read_kept takes it of the very bytes read."""
    p = Path(str(path)).expanduser()
    sha, size = _sha256(p)
    return dict({"file": str(shown or p.name), "path": None if attached else str(path), "sha256": sha, "bytes": size},
                **dict(measured(table), **({"attached": True} if attached else {})))


def read_kept(path: Any, shown: str = "", reader: Any = None, attached: bool = False) -> Tuple[Table, Dict[str, Any]]:
    """A file read for an import (read, or the reader given), with its record (source_of) of the bytes it was read
    from: hashed before it is read and again after, so the SHA-256, and the copy checked against it (keep_copies), are
    of what the run holds. A file that changes as it is read (a log still being written) is read again, three times at
    most, then refused: live.csv's run held 12 points beside a 13-row copy and the 13-row file's SHA-256, unsaid
    (review of 0.3.62)."""
    p = _found(path)
    for _ in range(3):
        source = source_of(path, shown, attached=attached)
        table = (reader or read)(p)
        if _sha256(p)[0] == source["sha256"]:
            source.update(measured(table))
            return table, source
    raise DataError("%s changed each time Kelvin read it (a log still being written?): import it once it is "
                    "still" % (shown or p.name))


def keep_copies(sources: List[Dict[str, Any]], folder: Any, limit: Optional[int] = None,
                paths: Optional[Sequence[Any]] = None) -> str:
    """A copy of each source file in the run's folder (source/<name>, read-only), checked against the SHA-256 taken as
    it was read; each source's copy says where (None: none kept). Returns what to say of it ("" when all were kept).
    limit: the bytes kept in all (COPY_MAX); paths: where each file is read from now, when its record keeps none (a
    file attached in a chat), else its record's path."""
    import hashlib
    import shutil
    limit = COPY_MAX if limit is None else limit
    total = sum(int(s.get("bytes") or 0) for s in sources)
    for s in sources:
        s["copy"] = None
    if folder is None:
        return "no copy kept: the run has no folder"
    if total > limit:
        return "no copy kept: %g MB is over the %g MB Kelvin keeps beside a run; the SHA-256 names the file" % (
            round(total / 2 ** 20, 1), round(limit / 2 ** 20, 3))
    where = Path(folder) / "source"
    used: set = set()
    changed = []
    for k, s in enumerate(sources):
        stem, suffix = Path(s["file"]).stem, Path(s["file"]).suffix[:8]
        name = re.sub(r"[^\w.-]+", "_", stem)[:32].strip("._") or "data"
        base, n = name, 2
        while (name + suffix).lower() in used:
            name, n = "%s_%d" % (base, n), n + 1
        used.add((name + suffix).lower())
        target = where / (name + suffix)
        try:
            where.mkdir(exist_ok=True)
            src = paths[k] if paths is not None and k < len(paths) else s.get("path")
            if not src:
                raise OSError("Kelvin no longer has %s to copy" % s["file"])
            shutil.copyfile(str(Path(str(src)).expanduser()), str(target))
            if hashlib.sha256(target.read_bytes()).hexdigest() != s["sha256"]:
                target.unlink()
                changed.append(s["file"])
                continue
            os.chmod(str(target), stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
            s["copy"] = "source/" + target.name
        except OSError as e:
            return "no copy kept: %s" % (e.strerror or e)
    return "no copy kept of %s: it changed while it was imported (import it again)" % ", ".join(changed) \
        if changed else ""
