"""A run's data: one HDF5 file per run (run.h5), written from the record kept while the run is measured.

While a plan runs, every point is appended to the run's record (record.bin) the moment it is measured: written and
flushed at once, and synced to disk about once a second. A crash loses at most the point being measured, a power cut
at most the last second or so. When the run ends, Kelvin writes run.h5 from the record, checks it, and removes the
record (and the camera frames it packed in). A run cut short by a crash is finished the same way at Kelvin's next
start, with the status "interrupted".

run.h5 is the run's one data file. h5py, MATLAB (h5read), Igor Pro, Origin and HDFView open it:

    /                attributes: the run (format, run_id, plan, status, started, finished, points, project,
                     device...); meta_json holds all of it as JSON
    /plan            the plan as run (YAML text)
    /points/<key>    one 1-D array per scalar column (i, t, each swept axis and each reading), with the
                     attributes unit, role (index, time, axis or measured), kind and quantity; a / in a key is
                     written %2F, a % %25 (h5_name), the key itself in the attribute key; a list of names or of
                     lists is JSON text (attribute type json)
    /traces/<key>    one 2-D array (points x samples) per trace reading, NaN-padded; <key>.length when the
                     traces' lengths differ, and <key>.x (each point's x values) or <key>.axis (start and stop)
    /frames/<key>    one 3-D array (points x rows x columns) per camera reading, compressed
    /conditions      start and end: every instrument setting at the start and the end (JSON text)
    /analysis        the automatic fits and assessment (JSON text)
    /card            what an AI reads first about the run (JSON text)

Once kept, run.h5 is sealed and never changes again: its SHA-256 goes into run.h5.sha256 beside it (`sha256sum -c
run.h5.sha256` checks it) and into the lab's record with the run's end, and both files are marked read-only. What comes
of the run afterwards (a fit kept, a re-analysis and its card) goes into derived.h5 beside it, which names the run
(uuid) and the run.h5 it came from (run_sha256).

Without h5py (Kelvin's core alone) a run keeps its record, and everything here reads that instead."""
from __future__ import annotations

import atexit
import hashlib
import json
import logging
import math
import os
import re
import shutil
import stat
import struct
import sys
import threading
import time
import zlib
from array import array
from contextlib import contextmanager
from datetime import datetime
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

RUN_FILE = "run.h5"
RECORD = "record.bin"
LOCK = "record.lock"     # held while a Kelvin records the run
FORMAT = "kelvin-run/1"
DERIVED = "derived.h5"          # what came of a kept run afterwards (fits, a re-analysis): run.h5 never changes
SEAL = RUN_FILE + ".sha256"     # run.h5's SHA-256 as `sha256sum -c` reads it, written when run.h5 is kept
DERIVED_LOCK = threading.RLock()   # one writer of a run's derived.h5 at a time in this Kelvin
MAGIC = b"KELVIN-RECORD 1\n"
_HEAD = struct.Struct("<II")     # a frame: payload length, CRC-32 of the payload
SYNC_EVERY = 1.0                 # seconds between syncs of the record to disk
LEGACY = ("data.jsonl", "meta.json", "plan.yaml", "analysis.json", "snapshot_start.json", "snapshot_end.json",
          "data.csv", "conditions.csv")
INTERRUPTED = "interrupted"      # status of a run that ended with Kelvin (a crash, a power cut)
CRASH_REASON = "Kelvin stopped while this run was measured (a crash or a power cut); every point up to then is kept"


_H5: Optional[bool] = None


def have_h5() -> bool:
    """Whether h5py (and numpy) are there to keep runs as run.h5."""
    global _H5
    if _H5 is None:
        try:
            import h5py  # noqa: F401
            import numpy  # noqa: F401
            _hook_exit()
            _H5 = True
        except ImportError:
            _H5 = False
    return _H5


# ------------------------------------------------------------------ run.h5 while Python exits

EXIT_WAIT_S = 30.0      # the longest Python's exit waits for the run.h5 work begun before it
_GATE = threading.Condition()
_open = 0               # run.h5 files open in this Kelvin now, in any thread
_closing = False        # Python is exiting: no run.h5 is opened any more
_hooked = False


def _hook_exit() -> None:
    """_at_exit, once h5py is imported: registered after h5py's own exit (its import registers that), so it runs
    first."""
    global _hooked
    with _GATE:
        if not _hooked:
            atexit.register(_at_exit)
            _hooked = True


def _at_exit() -> None:
    """Python is exiting: no run.h5 is opened from now on, the ones open end first, and then no other thread runs
    h5py at all (EXIT_WAIT_S for both, at most). This runs before h5py's own exit, after which a run.h5's text can't
    be read ("Failed to find converter for 8 -> b'PYTHON:OBJECT'"), and a thread in HDF5 meanwhile crashes Python
    (a segmentation fault) or hangs it: the automatic reports rewritten 20 s after a run (flush_reports), a tidy, a
    queue ending its run. A run's record stays until its run.h5 is written and read back (finish), so a run cut off
    here is finished at the next start."""
    global _closing
    deadline = time.monotonic() + EXIT_WAIT_S
    with _GATE:
        _closing = True
        _GATE.wait_for(lambda: _open == 0, timeout=EXIT_WAIT_S)
    _hold_h5py(deadline)


def before_exit() -> None:
    """What Python's exit does for run.h5 files (_at_exit), for a Kelvin that then quits at once (desktop._leave)."""
    _at_exit()


def _hold_h5py(deadline: float) -> None:
    """h5py's lock (phil), taken for good by the thread exiting Python. h5py's own exit unregisters its converters
    in HDF5 without that lock or the GIL, and HDF5 here serves one thread at a time: a thread still releasing h5py
    objects then (a dataset of a run.h5 just read) crashed Python inside H5Tunregister. Every other thread now
    waits at h5py's lock until Python is gone; this one may still take it again (it is re-entrant)."""
    try:
        from h5py._objects import phil
    except ImportError:
        return
    while not phil.acquire(False):
        if time.monotonic() > deadline:
            return
        time.sleep(0.005)


@contextmanager
def h5_file(path: Any, mode: str = "r") -> Iterator[Any]:
    """h5py.File(path, mode): how Kelvin opens every run.h5, so that none is open as Python exits (_at_exit).
    OSError: Python is exiting."""
    import h5py
    global _open
    _hook_exit()
    with _GATE:
        if _closing:
            raise OSError("Kelvin is closing: %s is left as it is" % Path(path).name)
        _open += 1
    try:
        with h5py.File(path, mode) as f:
            yield f
    finally:
        with _GATE:
            _open -= 1
            _GATE.notify_all()


def _jsonable(v: Any) -> Any:
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, (set, frozenset)):
        return sorted(_jsonable(x) for x in v)
    if isinstance(v, tuple):
        return [_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_jsonable(x) for x in v]
    try:
        json.dumps(v)
        return v
    except TypeError:
        return str(v)


def _numbers(v: Any) -> Optional[array]:
    """A list of numbers (a trace) as 64-bit floats (None as NaN), or None when it isn't one."""
    if not isinstance(v, (list, tuple)) or not v:
        return None
    out = array("d")
    for x in v:
        if x is None:
            out.append(float("nan"))
        elif isinstance(x, (int, float)) and not isinstance(x, bool):
            out.append(float(x))
        else:
            return None
    return out


# ------------------------------------------------------------------ the record (while measuring)

def make_frame(kind: str, fields: Optional[Dict[str, Any]] = None, values: Optional[Dict[str, Any]] = None) -> bytes:
    """One frame of a record, made (its values as they are now), to be written later (Recorder.write_frame)."""
    return _frame(kind, fields, values)


def _frame(kind: str, fields: Optional[Dict[str, Any]] = None, values: Optional[Dict[str, Any]] = None) -> bytes:
    """One frame of a record: its length and CRC-32, then a JSON line, then the trace values as little-endian
    64-bit floats (head["blobs"] names them and their counts)."""
    head: Dict[str, Any] = {"t": kind}
    head.update({k: _jsonable(v) for k, v in (fields or {}).items()})
    blobs: List[Tuple[str, array]] = []
    if values is not None:
        plain: Dict[str, Any] = {}
        for k, v in values.items():
            nums = _numbers(v)
            if nums is not None:
                blobs.append((k, nums))
            else:
                plain[k] = _jsonable(v)
        head["v"] = plain
        if blobs:
            head["blobs"] = [[k, len(a)] for k, a in blobs]
    payload = json.dumps(head, ensure_ascii=False).encode("utf-8") + b"\n"
    for _, a in blobs:
        if sys.byteorder == "big":
            a.byteswap()
        payload += a.tobytes()
    return _HEAD.pack(len(payload), zlib.crc32(payload) & 0xFFFFFFFF) + payload


class Recorder:
    """Appends a run's frames to its record: each one flushed at once, synced to disk about once a second. While it
    records, it holds a lock on the run (record.lock), so no Kelvin takes the run for one a crash ended."""

    def __init__(self, folder: Path):
        self.path = Path(folder) / RECORD
        self._lock = _hold(Path(folder) / LOCK)
        new = not self.path.exists()
        self._f = open(self.path, "ab")
        if new:
            self._f.write(MAGIC)
        self._synced = time.monotonic()

    def write(self, kind: str, fields: Optional[Dict[str, Any]] = None, values: Optional[Dict[str, Any]] = None,
              sync: bool = False) -> None:
        self.write_frame(make_frame(kind, fields, values), sync)

    def write_frame(self, data: bytes, sync: bool = False) -> None:
        """A frame made already (make_frame): written and flushed, synced as write does."""
        self._f.write(data)
        self._f.flush()
        now = time.monotonic()
        if sync or now - self._synced >= SYNC_EVERY:
            os.fsync(self._f.fileno())
            self._synced = now

    def close(self) -> None:
        if not self._f.closed:
            self._f.flush()
            os.fsync(self._f.fileno())
            self._f.close()

    def release(self) -> None:
        """Let go of the run (after close, once it is kept as it should be)."""
        self.close()
        if self._lock is not None:
            _let_go(self._lock)
            self._lock = None
            try:
                (self.path.parent / LOCK).unlink()
            except OSError:
                pass


def _hold(path: Path) -> Optional[Any]:
    """Lock a file for as long as it stays open (the system lets go when the process ends, even in a crash).
    None when another Kelvin, or this one elsewhere, holds it."""
    try:
        f = open(path, "a+b")
    except OSError:
        return None
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def _let_go(f: Any) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    f.close()


def being_recorded(folder: Path) -> bool:
    """Whether a Kelvin (this one or another) is recording this run now."""
    path = Path(folder) / LOCK
    if not path.exists() or not (Path(folder) / RECORD).exists():
        return False
    held = _hold(path)
    if held is None:
        return True
    _let_go(held)
    return False


def closed(folder: Path) -> bool:
    """Whether a run's record ends with its finish frame (a look at the end of the file only)."""
    path = Path(folder) / RECORD
    with open(path, "rb") as f:
        f.seek(max(0, path.stat().st_size - (1 << 18)))
        return b'{"t": "finish"' in f.read()


@dataclass
class Recorded:
    """What a record holds (or a run.h5 read back): the run as Kelvin keeps it."""
    plan_text: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)
    columns: Dict[str, Any] = field(default_factory=lambda: {"axes": [], "measures": []})
    snapshots: Dict[str, Any] = field(default_factory=dict)
    rows: List[Dict[str, Any]] = field(default_factory=list)
    analysis: Optional[Dict[str, Any]] = None
    finished: bool = False
    torn: bool = False          # the record ended mid-frame (a crash while writing the last point)
    whole: int = 0              # bytes of the record up to its last whole frame


def _frames(data: bytes) -> Iterator[Tuple[Dict[str, Any], bytes, int]]:
    if not data.startswith(MAGIC):
        raise ValueError("not a Kelvin run record")
    pos = len(MAGIC)
    while pos < len(data):
        if pos + _HEAD.size > len(data):
            raise EOFError
        n, crc = _HEAD.unpack_from(data, pos)
        payload = data[pos + _HEAD.size:pos + _HEAD.size + n]
        if len(payload) < n or zlib.crc32(payload) & 0xFFFFFFFF != crc:
            raise EOFError
        nl = payload.index(b"\n")
        pos += _HEAD.size + n
        yield json.loads(payload[:nl].decode("utf-8")), payload[nl + 1:], pos


def read_record(folder: Path) -> Recorded:
    """A run's record, up to its last whole frame."""
    rec = Recorded(whole=len(MAGIC))
    try:
        for head, blob, end in _frames((Path(folder) / RECORD).read_bytes()):
            kind = head.get("t")
            if kind == "start":
                rec.plan_text = str(head.get("plan") or "")
                rec.meta.update(head.get("meta") or {})
            elif kind == "columns":
                rec.columns = head.get("columns") or rec.columns
            elif kind == "snapshot":
                rec.snapshots[str(head.get("kind"))] = head.get("data") or {}
            elif kind == "row":
                row = dict(head.get("v") or {})
                off = 0
                for name, count in head.get("blobs") or []:
                    vals = array("d")
                    vals.frombytes(blob[off:off + 8 * count])
                    if sys.byteorder == "big":
                        vals.byteswap()
                    off += 8 * count
                    row[name] = [None if math.isnan(x) else x for x in vals]
                rec.rows.append(row)
            elif kind == "meta":
                rec.meta.update(head.get("meta") or {})
            elif kind == "analysis":
                rec.analysis = head.get("analysis")
            elif kind == "finish":
                rec.meta.update(head.get("meta") or {})
                rec.finished = True
            rec.whole = end
    except EOFError:
        rec.torn = True
    return rec


# ------------------------------------------------------------------ what each column is

QUANTITY_BY_UNIT = {"V": "voltage", "A": "current", "K": "temperature", "T": "magnetic_field", "Hz": "frequency",
                    "s": "time", "W": "power", "mW": "power", "dBm": "power", "dB": "ratio", "Ω": "resistance",
                    "Ohm": "resistance", "deg": "phase", "°": "phase", "rad": "phase", "m": "position",
                    "mm": "position", "µm": "position", "um": "position", "nm": "wavelength",
                    "counts": "counts", "counts/s": "count_rate", "Pa": "pressure", "mbar": "pressure",
                    "Torr": "pressure", "T/min": "field_rate", "K/min": "temperature_rate", "PLC": "integration"}


def quantity_of(key: str, unit: str) -> str:
    """A plain physical quantity for a column (voltage, temperature...), so runs from different instruments and
    labs compare: from its unit, else its name."""
    name = key.rsplit(".", 1)[-1].lower()
    if unit == "nm" and not any(w in name for w in ("wave", "lambda", "wl")):
        return "position"
    q = QUANTITY_BY_UNIT.get(unit or "")
    if not q and unit:   # a prefixed unit, or one spelled out: kOhm and kΩ are a resistance, mA a current
        from . import units
        parts = units.split(units._name(unit))
        q = QUANTITY_BY_UNIT.get(parts[1]) if parts else ""
    if q:
        return q
    for word, q in (("temp", "temperature"), ("field", "magnetic_field"), ("freq", "frequency"),
                    ("phase", "phase"), ("power", "power"), ("count", "counts"), ("wave", "wavelength")):
        if word in name:
            return q
    return ""


def column_info(columns: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    info: Dict[str, Dict[str, str]] = {"i": {"role": "index", "unit": "", "kind": "scalar"},
                                       "t": {"role": "time", "unit": "s", "kind": "scalar"}}
    for a in columns.get("axes") or []:
        info[a["key"]] = {"role": "axis", "unit": a.get("unit") or "", "kind": a.get("kind") or "instrument"}
    for m in columns.get("measures") or []:
        info[m["key"]] = {"role": "measured", "unit": m.get("unit") or "", "kind": m.get("kind") or "scalar",
                          "x_unit": m.get("x_unit") or ""}
    for s in columns.get("set") or []:   # moved with a loop (with:) or worked out (sets:): set, not measured
        info[s["key"]] = {"role": "set", "unit": s.get("unit") or "", "kind": "scalar"}
    for k, v in info.items():
        v["quantity"] = quantity_of(k, v["unit"])
    return info


# ------------------------------------------------------------------ the card: what an AI reads first

def _round(v: Any) -> Any:
    """Four significant digits: enough to see what happened, cheap to read."""
    if isinstance(v, float) and math.isfinite(v):
        return float("%.4g" % v)
    return v


def column_stats(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Each scalar column's count, range and mean; each trace column's count and length."""
    out: Dict[str, Dict[str, Any]] = {}
    for k in dict.fromkeys(k for r in rows for k in r):
        vals = [r.get(k) for r in rows]
        nums = [float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)
                and math.isfinite(float(v))]
        if nums:
            out[k] = {"n": len(nums), "min": min(nums), "max": max(nums), "mean": sum(nums) / len(nums),
                      "first": nums[0], "last": nums[-1]}
        elif any(isinstance(v, list) for v in vals):
            lengths = [len(v) for v in vals if isinstance(v, list)]
            out[k] = {"n": len(lengths), "samples": max(lengths) if lengths else 0, "trace": True}
    return out


# an import's note of its file's first date and time ("log.csv: date and time, as seconds from 2009-03-14 23:50:00")
_FILE_DATED = re.compile(r": (\w+)(?: and \w+)?, as seconds from "
                         r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?)")


def measured_at(meta: Dict[str, Any], x: str = "") -> str:
    """When an imported run was measured, as its file says: its measured_at, or for a run imported before runs kept
    one, the first date and time its import's note gives ("timestamp, as seconds from 2021-03-09 23:45:00"), its x's
    (x: the key it runs on) before any other column's. "" for a run Kelvin measured, and an import with no dates."""
    if meta.get("measured_at"):
        return str(meta["measured_at"])
    if not meta.get("imported"):
        return ""
    found = [m for m in (_FILE_DATED.search(str(w)) for w in meta.get("warnings") or []) if m]
    own = x[2:] if x.startswith("x_") else x   # an x named t or i keeps its numbers as x_t, x_i
    m = next((m for m in found if m.group(1) in (x, own)), found[0] if found else None)
    try:
        return datetime.fromisoformat(m.group(2)).isoformat(timespec="milliseconds") if m else ""
    except ValueError:
        return ""


def dated(card: Dict[str, Any], meta: Dict[str, Any]) -> Dict[str, Any]:
    """A run's card with an import's measured_at after its started, kept before runs kept one (measured_at)."""
    if card.get("measured_at"):
        return card
    when = measured_at(meta, ((card.get("swept") or [{}])[-1] or {}).get("key") or "")
    if not when:
        return card
    out: Dict[str, Any] = {}
    for k, v in card.items():
        out[k] = v
        if k == "started":
            out["measured_at"] = when
    out.setdefault("measured_at", when)
    return out


def planned_of(meta: Dict[str, Any], plan: Any) -> Any:
    """A run's planned points, as its record keeps them; none for a ramp Kelvin had no estimate for, which runs
    recorded as one point a leg, times its other loops', before Kelvin recorded none ("51 of about 1": Okafor,
    2026-12-22). plan: the plan as it ran, a mapping or its text."""
    n = meta.get("planned_points")
    if not isinstance(n, (int, float)) or isinstance(n, bool) or "ramp" not in str(plan):
        return n
    try:
        import yaml
        data = yaml.safe_load(plan) if isinstance(plan, str) else plan
        sweep = data.get("sweep") if isinstance(data, dict) else None
        if not isinstance(sweep, dict) or not any(isinstance(s, dict) and "ramp" in s for s in sweep.values()):
            return n
        from .plans import _axes
        legs = _axes(data, [], make=False)[1]   # each loop's count, a ramp's one a leg: what such a run recorded
    except Exception:
        return n
    return None if n == legs else n


def kept_beside(folder: Path, meta: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    """The files a run keeps beside its run.h5 that its record names: (what, its path in the run's folder, the record's
    entry for it), "code" the code that computed it (made_by.py: meta computed.code) and "source" a copy of a file it
    was imported from (source/...: meta sources' copy). Only those in the run's own folder that are there. What goes
    with run.h5 wherever it goes, an RO-Crate and a backup alike (a backup left them out: review of 0.3.62)."""
    folder = Path(folder)
    out: List[Tuple[str, str, Dict[str, Any]]] = []
    computed = meta.get("computed") if isinstance(meta.get("computed"), dict) else {}
    for c in computed.get("code") or []:
        name = str(c.get("code") or "") if isinstance(c, dict) else ""
        if name and not any(ch in name for ch in "/\\:") and (folder / name).is_file():
            out.append(("code", name, c))
    for s in meta.get("sources") or []:
        copy = str(s.get("copy") or "") if isinstance(s, dict) else ""
        if copy.startswith("source/") and ".." not in copy and not any(ch in copy[7:] for ch in "/\\:") and \
                (folder / copy).is_file():
            out.append(("source", copy, s))
    return out


def readings(measures: Any) -> List[Dict[str, Any]]:
    """A run's measures that are readings: an import's clock (its file's time kept as a column, marked clock by
    imports.assemble) left out, as a run's own t is, unless it is all there is. What plots and fits take when no y is
    given, what the analysis tells and what reports chart: the clock led them all once an import's x was its
    temperature ('time is linear in temperature: slope -20 s/K', review of 0.3.62)."""
    ms = [m for m in measures or [] if isinstance(m, dict)]
    return [m for m in ms if not m.get("clock")] or ms


def recounted(card: Dict[str, Any], meta: Dict[str, Any], plan_text: str) -> Dict[str, Any]:
    """A card kept before Kelvin knew a ramp with no estimate has no planned count, with its points as make_card
    gives them now: never "51 of 1" (Okafor, review 2026-12-22)."""
    if " of " in str(card.get("points", "")) and not planned_of(meta, plan_text):
        card["points"] = meta.get("points", card["points"])
    return card


def series_label(series: Dict[str, Any]) -> str:
    """What an analysed series' results are of, as every view names them: the name its measurement chain gives the
    reading (R_xx, in the unit its results are in), else the reading itself, and its group. describe_run's card said
    "lockin.X: height 8.72070 ± 0.00024 kΩ", a voltage's name beside a resistance (Mei, 2026-12-23)."""
    label = str(series.get("name") or series.get("y") or "")
    return label + (" (%s)" % series["group"] if series.get("group") else "")


def card_results(analysis: Any) -> List[str]:
    """A card's results: each analysed series' fitted results, by the name every view gives it (series_label)."""
    out = []
    for series in (analysis.get("series") or []) if isinstance(analysis, dict) else []:
        for r in series.get("results") or []:
            out.append("%s: %s %s" % (series_label(series), r.get("name"), r.get("value")))
    return out[:12]


def relabelled(card: Dict[str, Any], analysis: Any) -> Dict[str, Any]:
    """A kept card's results as make_card gives them now, from the analysis it was made from: a run kept before
    0.3.63 named its chained reading's results by the reading ("lockin.X: height 8.7138 ± 0.0055 kΩ") in describe_run
    and the catalog, though its analysis named them R_xx (Mei; review of 0.3.63)."""
    if card.get("results") and isinstance(analysis, dict) and analysis.get("series"):
        card["results"] = card_results(analysis)
    return card


def make_card(rec: Recorded, stats: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The run in a few lines, for an AI to read before it asks for any data: what was swept and measured (with
    units and ranges), the conditions held, the fitted results with uncertainties, the assessment and the issues."""
    meta, info = rec.meta, column_info(rec.columns)
    stats = stats if stats is not None else column_stats(rec.rows)
    swept = []
    for a in rec.columns.get("axes") or []:
        s = stats.get(a["key"]) or {}
        swept.append({k: _round(v) for k, v in (("key", a["key"]), ("unit", a.get("unit") or ""),
                                                ("from", s.get("first")), ("to", s.get("last")),
                                                ("min", s.get("min")), ("max", s.get("max"))) if v not in (None, "")})
    measured = []
    for m in rec.columns.get("measures") or []:
        s = stats.get(m["key"]) or {}
        item = {"key": m["key"], "unit": m.get("unit") or "", "kind": m.get("kind") or "scalar",
                "quantity": info.get(m["key"], {}).get("quantity", ""), "clock": True if m.get("clock") else None}
        if "min" in s:
            item.update(min=_round(s["min"]), max=_round(s["max"]), mean=_round(s["mean"]))
        if s.get("trace"):
            item["samples"] = s.get("samples")
        measured.append({k: v for k, v in item.items() if v not in (None, "")})
    a = rec.analysis or {}
    results = card_results(a)
    done, planned = meta.get("points", len(rec.rows)), planned_of(meta, rec.plan_text)
    card = {"run": meta.get("run_id"), "plan": meta.get("plan"), "status": meta.get("status"),
            "points": "%s of %s" % (done, planned) if planned else done,
            "started": meta.get("started"),
            "measured_at": measured_at(meta, swept[-1]["key"] if swept else ""),   # an import's, from its file
            "measured_until": meta.get("measured_until") if meta.get("imported") else None,
            "imported_at": meta.get("imported_at") if meta.get("imported") else None,   # beside started, the same
            "sources": ["%s (SHA-256 %s…)" % (s.get("file"), str(s.get("sha256") or "?")[:16])
                        for s in meta.get("sources") or [] if isinstance(s, dict)],
            "duration_s": meta.get("duration_s"),
            "device": meta.get("device_name"), "project": meta.get("project_name"),
            "lab": meta.get("lab"), "simulated": meta.get("simulated"),
            "swept": swept, "measured": measured, "held": meta.get("held") or {},
            "results": results[:12], "assessment": a.get("assessment") or "",
            "issues": list(dict.fromkeys((a.get("issues") or [])[:8] + list(meta.get("warnings") or [])[:4])),
            "reason": meta.get("reason"), "file": RUN_FILE}
    return {k: v for k, v in card.items() if v not in (None, "", [], {})}


# ------------------------------------------------------------------ run.h5

def _attr(v: Any) -> Any:
    """A value HDF5 can keep as an attribute (lists and dicts as JSON; text without NULs, which it can't keep)."""
    if isinstance(v, str):
        return v.replace("\x00", "")
    if isinstance(v, (bool, int, float)):
        return v
    return json.dumps(_jsonable(v), ensure_ascii=False)


def h5_name(key: str) -> str:
    """A column's dataset name in run.h5: its key, with each / written %2F (HDF5 makes groups of a /), a NUL %00
    and a % %25, so that every key is one dataset and reads back as it was (a card's dI/dV once lost its run)."""
    return key.replace("%", "%25").replace("/", "%2F").replace("\x00", "%00")


def key_of(name: str) -> str:
    """The column key a run.h5 dataset name stands for (h5_name)."""
    return re.sub("%(25|2F|00)", lambda m: {"25": "%", "2F": "/", "00": "\x00"}[m.group(1)], name)


def datasets(group: Any) -> List[Tuple[str, Any]]:
    """A run.h5 group's datasets (points, traces) with the column keys they hold. An older run.h5 kept a key with
    a / in it as groups inside groups: those read back as that key."""
    if group is None:
        return []
    import h5py
    out: List[Tuple[str, Any]] = []
    group.visititems(lambda path, item: out.append((key_of(path), item)) if isinstance(item, h5py.Dataset) else None)
    return out


def _trace_column(vals: List[Any]) -> bool:
    """Whether a column's values are traces: lists of numbers (None for a missing one), at one point or more."""
    lists = [v for v in vals if isinstance(v, list)]
    return bool(lists) and all(x is None or isinstance(x, (int, float)) for v in lists for x in v)


def _from_json(text: str) -> Any:
    try:
        return json.loads(text) if text else None
    except ValueError:
        return text


def write_h5(folder: Path, rec: Recorded) -> Path:
    """Write run.h5 from a run's record (or rows read from older files); returns its path. Written to a temporary
    name and renamed, so a run.h5 is never half there."""
    import h5py
    import numpy as np
    folder = Path(folder)
    info = column_info(rec.columns)
    rows = rec.rows
    n = len(rows)
    meta = dict(rec.meta)
    meta.setdefault("points", n)
    stats = column_stats(rows)
    card = make_card(rec, stats)
    order = ["i", "t"] + [a["key"] for a in rec.columns.get("axes") or []] + \
        [m["key"] for m in rec.columns.get("measures") or []]
    keys = list(dict.fromkeys(order + [k for r in rows for k in r]))
    keys = [k for k in keys if any(k in r for r in rows)]
    frame_keys = [k for k in keys if any(isinstance(r.get(k), str) and r.get(k, "").startswith("frames/")
                                         for r in rows)]
    traced = {k for k in keys if k not in frame_keys and _trace_column([r.get(k) for r in rows])}
    aux = [k for k in keys if (k.endswith(".x") or k.endswith(".axis")) and k.rsplit(".", 1)[0] in traced
           and k in traced]
    tmp = folder / (RUN_FILE + ".tmp")
    with h5_file(tmp, "w") as f:
        f.attrs["format"] = FORMAT
        for k in ("run_id", "plan", "status", "started", "finished", "points", "planned_points", "duration_s",
                  "reason", "operator", "user", "lab", "simulated", "project", "project_name", "device",
                  "device_name", "labharness", "uuid"):
            if meta.get(k) is not None:
                f.attrs[k] = _attr(meta[k])
        f.attrs["meta_json"] = json.dumps(_jsonable(meta), ensure_ascii=False)
        f.attrs["columns_json"] = json.dumps(_jsonable(rec.columns), ensure_ascii=False)
        text = h5py.string_dtype()
        f.create_dataset("plan", data=(rec.plan_text or "").replace("\x00", ""), dtype=text)
        cond = f.create_group("conditions")
        for kind in ("start", "end"):
            cond.create_dataset(kind, data=json.dumps(_jsonable(rec.snapshots.get(kind) or {}), ensure_ascii=False),
                                dtype=text)
        f.create_dataset("analysis", data=json.dumps(_jsonable(rec.analysis) if rec.analysis else None), dtype=text)
        f.create_dataset("card", data=json.dumps(_jsonable(card), ensure_ascii=False), dtype=text)
        points, traces, framed = f.create_group("points"), f.create_group("traces"), f.create_group("frames")
        for k in keys:
            if k in frame_keys or k in aux:
                continue
            vals = [r.get(k) for r in rows]
            col = info.get(k, {"role": "measured", "unit": "", "kind": "scalar", "quantity": quantity_of(k, "")})
            name = h5_name(k)
            if k in traced:
                ds = _traces(traces, name, vals, np)
                for a in (".x", ".axis"):
                    if k + a in aux:
                        _traces(traces, name + a, [r.get(k + a) for r in rows], np)
                if col.get("x_unit"):
                    ds.attrs["x_unit"] = _attr(col["x_unit"])
            elif all(v is None or isinstance(v, (int, float)) for v in vals):
                is_bool = any(isinstance(v, bool) for v in vals)
                ds = points.create_dataset(name, data=np.array([float("nan") if v is None else float(v) for v in vals],
                                                               dtype="f8"), chunks=n > 4096 or None)
                if is_bool:
                    ds.attrs["type"] = "bool"
            elif any(isinstance(v, (list, dict)) for v in vals):   # names, lists of lists: as JSON, read back so
                ds = points.create_dataset(name, data=["" if v is None else json.dumps(_jsonable(v), ensure_ascii=False)
                                                       for v in vals], dtype=text)
                ds.attrs["type"] = "json"
            else:   # text, without the NULs HDF5 can't keep (an instrument's reply padded with them)
                ds = points.create_dataset(name, data=["" if v is None else str(v).replace("\x00", "") for v in vals],
                                           dtype=text)
            if name != k:   # the key as it is, for whoever opens run.h5 elsewhere
                ds.attrs["key"] = _attr(k)
            for a in ("unit", "role", "kind", "quantity"):
                ds.attrs[a] = _attr(col.get(a) or "")
            if col.get("unit"):
                ds.attrs["units"] = _attr(col["unit"])   # as NeXus names it
        for k in frame_keys:
            _frames_into(framed, folder, h5_name(k), [r.get(k) for r in rows], np)
            framed[h5_name(k)].attrs.update({"role": "measured", "kind": "image",
                                             "unit": _attr(info.get(k, {}).get("unit", ""))})
        _nexus(f, rec, meta)
    os.replace(tmp, folder / RUN_FILE)
    return folder / RUN_FILE


def _nexus(f: Any, rec: Recorded, meta: Dict[str, Any]) -> None:
    """NeXus's view of the run beside Kelvin's own layout, so NeXus readers (h5web, silx, NeXpy, NOMAD) open and plot
    it without Kelvin: /entry (NXentry) with /entry/data (NXdata: the first reading against the innermost swept axis),
    /entry/sample (NXsample: the device) and /entry/instrument (NXinstrument: every setting at the start), each a
    link to what Kelvin keeps: nothing is copied."""
    import h5py
    points = f["points"]
    axes = [a["key"] for a in rec.columns.get("axes") or []]
    measures = [m["key"] for m in rec.columns.get("measures") or []]
    signal = next((m for m in measures if h5_name(m) in points and points[h5_name(m)].dtype.kind in "fiu"), None)
    axis = next((a for a in reversed(axes) if h5_name(a) in points), None) or ("t" if "t" in points else None)
    f.attrs["default"] = "entry"
    f.attrs["creator"] = "Kelvin %s" % (meta.get("labharness") or "")
    entry = f.create_group("entry")
    entry.attrs["NX_class"] = "NXentry"
    text = h5py.string_dtype()
    # an import's measurement times are its file's (none when it gives none): never the import's own, which NeXus
    # readers took for when it was measured (Ngozi, F042)
    timed = (("start_time", "measured_at"), ("end_time", "measured_until")) if meta.get("imported") else (
        ("start_time", "started"), ("end_time", "finished"))
    for name, key in (("title", "plan"),) + timed:
        if meta.get(key):
            entry.create_dataset(name, data=str(meta[key]), dtype=text)
    if meta.get("uuid"):
        entry.create_dataset("entry_identifier", data=str(meta["uuid"]), dtype=text)
    if signal:
        entry.attrs["default"] = "data"
        data = entry.create_group("data")
        data.attrs["NX_class"] = "NXdata"
        data[h5_name(signal)] = h5py.SoftLink("/points/" + h5_name(signal))
        data.attrs["signal"] = h5_name(signal)
        if axis:
            data[h5_name(axis)] = h5py.SoftLink("/points/" + h5_name(axis))
            data.attrs["axes"] = [h5_name(axis)]
    sample = entry.create_group("sample")
    sample.attrs["NX_class"] = "NXsample"
    if meta.get("device_name"):
        sample.create_dataset("name", data=str(meta["device_name"]), dtype=text)
    instrument = entry.create_group("instrument")
    instrument.attrs["NX_class"] = "NXinstrument"
    instrument["settings_at_start"] = h5py.SoftLink("/conditions/start")


def _traces(group: Any, key: str, vals: List[Any], np: Any) -> Any:
    lengths = [len(v) if isinstance(v, list) else 0 for v in vals]
    width = max(lengths) if lengths else 0
    data = np.full((len(vals), width), np.nan)
    for i, v in enumerate(vals):
        if isinstance(v, list) and v:
            data[i, :len(v)] = [float("nan") if x is None else float(x) for x in v]
    ds = group.create_dataset(key, data=data, chunks=(1, max(1, width)) if width and len(vals) > 1 else None,
                              compression="gzip" if data.size > 100000 else None)
    if len(set(lengths)) > 1:
        group.create_dataset(key + ".length", data=np.array(lengths, dtype="i4"))
    return ds


def _frames_into(group: Any, folder: Path, key: str, refs: List[Any], np: Any) -> None:
    arrays = []
    for ref in refs:
        try:
            arrays.append(np.load(str(folder / str(ref)), allow_pickle=False) if ref else None)
        except (OSError, ValueError):
            arrays.append(None)
    shapes = {(a.shape, a.dtype.str) for a in arrays if a is not None}
    if len(shapes) == 1 and all(a is not None for a in arrays):
        (shape, dtype), = shapes
        ds = group.create_dataset(key, shape=(len(arrays),) + tuple(shape), dtype=dtype,
                                  chunks=(1,) + tuple(shape), compression="gzip", compression_opts=4)
        for i, a in enumerate(arrays):
            ds[i] = a
    else:   # frames of different sizes, or some missing: one dataset per point
        sub = group.create_group(key)
        for i, a in enumerate(arrays):
            if a is not None:
                sub.create_dataset("%05d" % i, data=a, compression="gzip", compression_opts=4)


def read_h5(folder: Path, with_rows: bool = True) -> Recorded:
    """run.h5 read back as the record it came from (rows as Kelvin keeps them, frames as their place in run.h5), with
    the run's latest analysis: a re-analysis kept in derived.h5 comes before the one run.h5 was kept with."""
    rec = _read_run(folder, with_rows)
    later = derived_text(folder, "analysis")
    if later:
        try:
            rec.analysis = json.loads(later)
        except ValueError:   # a re-analysis that can't be read: the one the run was kept with
            pass
    fixes = derived_text(folder, "redated")
    if fixes:
        try:
            fixes = json.loads(fixes)
            redated(rec.meta, fixes)
            if isinstance(rec.analysis, dict):   # its verdict quotes its import's notes too
                rec.analysis = dict(rec.analysis, **{k: renoted(rec.analysis[k], fixes) for k in ("assessment",
                                                                                                    "issues")
                                                     if rec.analysis.get(k)})
        except (ValueError, TypeError, KeyError, IndexError):   # one that can't be read: the dates it was kept with
            pass
    return rec


def renoted(said: Any, fixes: List[Dict[str, Any]]) -> Any:
    """A text (or a list of them) with each import note a date-order correction read anew in its place (redate's
    notes: [as it said, as read now]): 'read month first, a guess' stayed in the card's issues and verdict of a run
    redated to day first (review of 0.3.63)."""
    if isinstance(said, list):
        return [renoted(s, fixes) for s in said]
    if not isinstance(said, str):
        return said
    for fix in fixes:
        for was, now in (fix.get("notes") or []) if isinstance(fix, dict) else []:
            said = said.replace(str(was), str(now))
    return said


def redated(meta: Dict[str, Any], fixes: List[Dict[str, Any]]) -> Dict[str, Any]:
    """An imported run's meta with its measured_at as corrected since (LabRuntime.redate, kept in derived.h5:
    run.h5 never changes): the latest correction's dates, each file's too, its import's notes of how its dates were
    read (renoted), and every correction (redated) for its provenance. Every reader of the run (find_runs, the catalog,
    reports, provenance, run_python) reads it so."""
    if not fixes:
        return meta
    last = fixes[-1]
    meta["measured_at"], meta["measured_until"] = last.get("to"), last.get("until")
    files = {str(s.get("file")): s for s in last.get("sources") or [] if isinstance(s, dict)}
    for s in meta.get("sources") or []:
        if isinstance(s, dict) and str(s.get("file")) in files:
            s.update({k: files[str(s.get("file"))].get(k) for k in ("measured_at", "measured_until")})
    if meta.get("warnings"):
        meta["warnings"] = renoted(list(meta["warnings"]), fixes)
    meta["redated"] = fixes
    return meta


def _read_run(folder: Path, with_rows: bool) -> Recorded:
    rec = Recorded(finished=True)
    with h5_file(Path(folder) / RUN_FILE, "r") as f:
        rec.meta = json.loads(f.attrs.get("meta_json", "{}"))
        rec.columns = json.loads(f.attrs.get("columns_json", '{"axes": [], "measures": []}'))
        rec.plan_text = _text(f.get("plan"))
        rec.snapshots = {k: json.loads(_text(f["conditions"][k]) or "{}") for k in ("start", "end")
                         if "conditions" in f and k in f["conditions"]}
        rec.analysis = json.loads(_text(f.get("analysis")) or "null")
        if not with_rows:
            return rec
        points = dict(datasets(f.get("points")))
        n = int(points["i"].shape[0]) if "i" in points else int(rec.meta.get("points") or 0)
        rows: List[Dict[str, Any]] = [{} for _ in range(n)]
        for k, ds in points.items():
            vals = ds[()]
            if ds.dtype.kind in ("O", "S", "U"):
                as_json = ds.attrs.get("type") == "json"
                for i in range(n):
                    v = vals[i]
                    v = v.decode("utf-8") if isinstance(v, bytes) else str(v)
                    rows[i][k] = _from_json(v) if as_json else v
            else:
                as_bool = ds.attrs.get("type") == "bool"
                for i in range(n):
                    v = float(vals[i])
                    rows[i][k] = None if math.isnan(v) else (bool(v) if as_bool else
                                                             (int(v) if k == "i" else v))
        traces = dict(datasets(f.get("traces")))
        for k, ds in traces.items():
            if k.endswith(".length"):
                continue
            data = ds[()]
            lengths = traces[k + ".length"][()] if k + ".length" in traces else [data.shape[1]] * n
            for i in range(min(n, data.shape[0])):
                rows[i][k] = [None if math.isnan(x) else float(x) for x in data[i, :int(lengths[i])]]
        for name in f.get("frames", {}):
            for i in range(n):
                rows[i][key_of(name)] = "%s:/frames/%s[%d]" % (RUN_FILE, key_of(name), i)
        rec.rows = rows
    return rec


def _text(ds: Any) -> str:
    if ds is None:
        return ""
    v = ds[()]
    return v.decode("utf-8") if isinstance(v, bytes) else str(v)


# ------------------------------------------------------------------ finishing a run

def finish(folder: Path) -> Optional[Path]:
    """Keep a run that has ended as run.h5: write it from the record, check it, then remove the record and the
    frames packed into it. A run a crash or a power cut ended is kept the same way, with the status interrupted
    (Kelvin does this at its next start). Returns run.h5's path, or None without h5py: the run then keeps its record
    (closed as interrupted, if it was), which Kelvin reads instead."""
    folder = Path(folder)
    if not (folder / RECORD).exists():
        return None
    rec = read_record(folder)
    if not rec.finished:   # Kelvin ended while this run was measured
        last = datetime.fromtimestamp((folder / RECORD).stat().st_mtime)
        rec.meta.update(status=INTERRUPTED, points=len(rec.rows), reason=CRASH_REASON,
                        finished=last.isoformat(timespec="milliseconds"))
        if rec.rows and isinstance(rec.rows[-1].get("t"), (int, float)):
            rec.meta["duration_s"] = round(float(rec.rows[-1]["t"]), 3)
        if not have_h5():   # closed as interrupted, after its last whole frame
            with open(folder / RECORD, "r+b") as f:
                f.truncate(rec.whole)
                f.seek(0, 2)
                f.write(_frame("finish", {"meta": rec.meta}))
                f.flush()
                os.fsync(f.fileno())
            return None
        rec.finished = True
    if not have_h5():
        return None
    path = write_h5(folder, rec)
    keys = {k for r in rec.rows for k in r}
    wanted = {k for k in keys if not (k.endswith((".x", ".axis")) and k.rsplit(".", 1)[0] in keys)}
    try:   # the run's own, with every column read back by its key, before its record goes
        if read_h5(folder, with_rows=False).meta.get("run_id") != rec.meta.get("run_id"):
            raise ValueError("another run's")
        lost = wanted - set(columns(folder).order)
        if lost:
            raise ValueError("without %s" % ", ".join(sorted(lost)))
    except Exception as e:   # the record stays the run's: a run.h5 that doesn't read back never stands in for it
        path.unlink()
        raise ValueError("run.h5 did not read back as written (%s)" % e)
    (folder / RECORD).unlink()
    shutil.rmtree(folder / "frames", ignore_errors=True)
    try:
        (folder / LOCK).unlink()   # left by a crash (a Kelvin recording it deletes its own)
    except OSError:
        pass
    try:
        seal(folder)
    except OSError:   # kept all the same: Kelvin seals it when it next finds it unsealed (tidy_runs)
        pass
    return path


def upgrade(folder: Path, columns: Optional[Dict[str, Any]] = None) -> Optional[Path]:
    """A run folder from before run.h5 (data.jsonl, meta.json, plan.yaml...) as run.h5. The older files are moved
    into legacy/ inside the run folder, not deleted. columns: its axes and readings with units, when the lab still
    knows them (else from the plan, without units). None when there is nothing to upgrade."""
    folder = Path(folder)
    if (folder / RUN_FILE).exists() or not (folder / "data.jsonl").exists() or not have_h5():
        return None
    rec = Recorded(finished=True)
    rec.plan_text = (folder / "plan.yaml").read_text(encoding="utf-8") if (folder / "plan.yaml").exists() else ""
    rec.meta = _read_json(folder / "meta.json") or {}
    if not rec.meta:   # Kelvin stopped while measuring it (its meta was only written when a run ended)
        rec.meta = {"status": INTERRUPTED, "reason": CRASH_REASON, "started": _started(folder.name),
                    "plan": _plan_name(rec.plan_text) or folder.name.split("-", 2)[-1]}
    rec.meta.setdefault("run_id", folder.name)
    rec.analysis = _read_json(folder / "analysis.json")
    rec.snapshots = {k: _read_json(folder / ("snapshot_%s.json" % k)) or {} for k in ("start", "end")}
    rec.rows = _jsonl_rows(folder / "data.jsonl")
    rec.columns = columns or _guess_columns(rec)
    write_h5(folder, rec)
    if len(read_h5(folder).rows) != len(rec.rows):
        (folder / RUN_FILE).unlink()
        raise ValueError("run.h5 did not read back with every point")
    legacy = folder / "legacy"
    legacy.mkdir(exist_ok=True)
    for name in LEGACY + ("frames",):
        p = folder / name
        if p.exists():
            os.replace(str(p), str(legacy / name))
    for p in folder.glob("*.csv"):   # each trace's CSV
        os.replace(str(p), str(legacy / p.name))
    try:
        seal(folder)
    except OSError:
        pass
    return folder / RUN_FILE


def started_at(run_id: str) -> Optional[float]:
    """When a run started, from its name, as seconds since 1970 (the name is in this computer's time zone)."""
    try:
        return datetime.strptime(run_id[:15], "%Y%m%d-%H%M%S").timestamp()
    except ValueError:
        return None


def _started(run_id: str) -> Optional[str]:
    """When a run started, from its name (YYYYMMDD-HHMMSS-plan)."""
    try:
        return datetime.strptime(run_id[:15], "%Y%m%d-%H%M%S").isoformat(timespec="milliseconds")
    except ValueError:
        return None


def _plan_name(plan_text: str) -> Optional[str]:
    try:
        import yaml
        return (yaml.safe_load(plan_text) or {}).get("plan")
    except Exception:
        return None


def _guess_columns(rec: Recorded) -> Dict[str, Any]:
    """Axes and readings of an older run, from its plan (no lab needed; units as far as the plan knows none)."""
    axes, measures = [], []
    try:
        import yaml
        plan = yaml.safe_load(rec.plan_text) or {}
        sweep = plan.get("sweep") or {}
        for key in (sweep if isinstance(sweep, dict) else {}):
            axes.append({"key": str(key), "unit": "", "kind": "instrument"})
        for key in plan.get("measure") or []:
            measures.append({"key": str(key), "unit": "", "kind": "scalar"})
    except Exception:
        pass
    return {"axes": axes, "measures": measures}


def _read_json(p: Path) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _jsonl_rows(path: Path) -> List[Dict[str, Any]]:
    """An older run's points (data.jsonl), up to a last line cut short by a crash."""
    rows: List[Dict[str, Any]] = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    break   # the last line of a crashed run
    return rows


# ------------------------------------------------------------------ reading a run, whatever it is kept as

def is_run(folder: Path) -> bool:
    folder = Path(folder)
    return (folder / RUN_FILE).exists() or (folder / RECORD).exists() or (folder / "meta.json").exists() or \
        (folder / "data.jsonl").exists()


def load(folder: Path, with_rows: bool = True) -> Recorded:
    """A run as Kelvin keeps it: from run.h5, else its record (still measuring, or no h5py), else older files."""
    folder = Path(folder)
    if (folder / RUN_FILE).exists() and have_h5():
        return read_h5(folder, with_rows)
    if (folder / RECORD).exists():
        rec = read_record(folder)
        if not rec.finished and not rec.meta.get("status"):   # measuring now, or ended by a crash
            rec.meta["status"] = "running" if being_recorded(folder) else INTERRUPTED
        return rec
    if (folder / "meta.json").exists() or (folder / "data.jsonl").exists():   # before run.h5
        rec = Recorded(finished=(folder / "meta.json").exists())
        rec.meta = _read_json(folder / "meta.json") or {}
        rec.plan_text = (folder / "plan.yaml").read_text(encoding="utf-8") if (folder / "plan.yaml").exists() else ""
        rec.analysis = _read_json(folder / "analysis.json")
        rec.snapshots = {k: _read_json(folder / ("snapshot_%s.json" % k)) or {} for k in ("start", "end")}
        if with_rows and (folder / "data.jsonl").exists():
            rec.rows = _jsonl_rows(folder / "data.jsonl")
        rec.columns = _guess_columns(rec)
        return rec
    raise KeyError("no run in %s" % folder.name)


class Columns:
    """A run's columns, for reading numbers out without its traces: each scalar column as a numpy array (text
    columns as text), and each trace's length (or a camera frame) at each point."""

    def __init__(self, n: int, numbers: Dict[str, Any], texts: Dict[str, List[str]], sizes: Dict[str, List[int]],
                 kinds: Dict[str, str], order: List[str]):
        self.n, self.numbers, self.texts, self.sizes, self.kinds, self.order = n, numbers, texts, sizes, kinds, order

    def number(self, key: str) -> Any:
        """A column of numbers (numpy, NaN where a point has none); KeyError, saying why, for anything else."""
        if key in self.numbers:
            return self.numbers[key]
        if key in self.sizes:
            raise KeyError("%s is a %s, not a column of numbers (get_trace reads one trace)" % (key, self.kinds[key]))
        if key in self.texts:
            raise KeyError("%s holds text, not numbers" % key)
        raise KeyError("no column %r (have: %s)" % (key, ", ".join(self.order)))

    def cell(self, key: str, i: int) -> str:
        """One value as the AI reads it: numbers to 12 significant figures, so that a sweep's close steps (200 Hz
        at 4 GHz) stay apart."""
        if key in self.numbers:
            v = float(self.numbers[key][i])
            return "" if v != v else str(int(v)) if key == "i" else "%.12g" % v
        if key in self.sizes:
            return "trace[%d]" % self.sizes[key][i] if self.kinds[key] == "trace" else "frame"
        return self.texts[key][i] if key in self.texts else ""


def columns(folder: Path) -> Columns:
    """A run's columns (Columns): from run.h5 without reading its traces, else from its rows."""
    import numpy as np
    folder = Path(folder)
    numbers: Dict[str, Any] = {}
    texts: Dict[str, List[str]] = {}
    sizes: Dict[str, List[int]] = {}
    kinds: Dict[str, str] = {}
    if (folder / RUN_FILE).exists() and have_h5():
        with h5_file(folder / RUN_FILE, "r") as f:
            cols = json.loads(f.attrs.get("columns_json", "{}"))
            for k, ds in datasets(f.get("points")):
                if ds.dtype.kind in "fiub":
                    numbers[k] = ds[()].astype(float)
                else:
                    texts[k] = [x.decode("utf-8") if isinstance(x, bytes) else str(x) for x in ds[()]]
            traces = dict(datasets(f.get("traces")))
            for k, ds in traces.items():
                if k.endswith((".length", ".x", ".axis")) and k.rsplit(".", 1)[0] in traces:
                    continue
                width = int(ds.shape[1]) if ds.ndim > 1 else 0
                lengths = traces[k + ".length"][()] if k + ".length" in traces else [width] * int(ds.shape[0])
                sizes[k] = [int(x) for x in lengths]
                kinds[k] = "trace"
            for name, item in f.get("frames", {}).items():
                k = key_of(name)
                sizes[k], kinds[k] = [1] * (int(item.shape[0]) if hasattr(item, "shape") else len(item)), "frame"
        n = len(numbers["i"]) if "i" in numbers else max([len(v) for v in list(numbers.values()) +
                                                           list(texts.values()) + list(sizes.values())] or [0])
    else:
        rec = load(folder)
        rows, cols, n = rec.rows, rec.columns, len(rec.rows)
        keys = list(dict.fromkeys(k for r in rows for k in r))
        for k in keys:
            vals = [r.get(k) for r in rows]
            if k.endswith((".x", ".axis")) and k.rsplit(".", 1)[0] in keys:
                continue
            if _trace_column(vals):
                sizes[k], kinds[k] = [len(v) if isinstance(v, list) else 0 for v in vals], "trace"
            elif any(isinstance(v, str) and v.startswith("frames/") for v in vals):
                sizes[k], kinds[k] = [1] * n, "frame"
            elif all(v is None or isinstance(v, (int, float)) for v in vals):
                numbers[k] = np.array([np.nan if v is None else float(v) for v in vals])
            elif any(isinstance(v, (list, dict)) for v in vals):   # as run.h5 keeps them (write_h5)
                texts[k] = ["" if v is None else json.dumps(_jsonable(v), ensure_ascii=False) for v in vals]
            else:
                texts[k] = ["" if v is None else str(v) for v in vals]
    known = ["i", "t"] + [a["key"] for a in cols.get("axes") or []] + [m["key"] for m in cols.get("measures") or []]
    present = list(numbers) + list(texts) + list(sizes)
    order = [k for k in dict.fromkeys(known + present) if k in present]
    return Columns(n, numbers, texts, sizes, kinds, order)


def trace_row(folder: Path, key: str, i: int) -> Optional[Dict[str, Any]]:
    """One point's trace with its x values or axis, as a row ({key: values, key.x or key.axis: ...}), read from
    run.h5 alone; None when the run is not kept as run.h5. KeyError: no such trace; IndexError(points): no such
    point."""
    folder = Path(folder)
    if not (folder / RUN_FILE).exists() or not have_h5():
        return None
    with h5_file(folder / RUN_FILE, "r") as f:
        traces = dict(datasets(f.get("traces")))
        if key not in traces or key.endswith(".length"):
            raise KeyError(key)
        ds = traces[key]
        if not 0 <= i < ds.shape[0]:
            raise IndexError(int(ds.shape[0]))
        row: Dict[str, Any] = {}
        for k in (key, key + ".x", key + ".axis"):
            if k in traces:
                width = int(traces[k + ".length"][i]) if k + ".length" in traces else traces[k].shape[1]
                row[k] = [None if math.isnan(x) else float(x) for x in traces[k][i, :width]]
        return row


def frame(folder: Path, ref: str) -> Any:
    """One camera frame of a run, as a NumPy array, by the reference its row keeps: frames/<file>.npy while the run
    is measured, run.h5:/frames/<key>[i] once it is packed. ValueError: not a frame of this run."""
    import numpy as np
    folder = Path(folder)
    head, sep, rest = str(ref).partition(":/frames/")
    if sep and head == RUN_FILE and rest.endswith("]") and "[" in rest:
        key, _, i = rest[:-1].rpartition("[")
        import h5py
        with h5_file(folder / RUN_FILE, "r") as f:
            item = f["frames"][h5_name(key) if h5_name(key) in f["frames"] else key]
            if isinstance(item, h5py.Group):   # frames of different sizes: one dataset per point
                return item["%05d" % int(i)][()]
            return item[int(i)]
    p = (folder / str(ref)).resolve()
    if p.suffix.lower() != ".npy" or folder.resolve() not in p.parents:
        raise ValueError("not a frame of this run: %s" % ref)
    return np.load(str(p), allow_pickle=False)


def meta(folder: Path) -> Dict[str, Any]:
    """A run's meta (status, points, times, project, device...), without reading its points."""
    return load(folder, with_rows=False).meta


def card(folder: Path) -> Dict[str, Any]:
    folder = Path(folder)
    if (folder / RUN_FILE).exists() and have_h5():
        kept: Optional[Dict[str, Any]] = None
        analysis: Any = None   # the analysis the kept card was made from: its results' names as they are now
        later = derived_text(folder, "card")   # after a re-analysis
        if later:
            try:
                kept = json.loads(later or "{}")
            except ValueError:   # one that can't be read: the card the run was kept with
                pass
            else:
                analysis = _json_or_none(derived_text(folder, "analysis"))
        if kept is not None and " of " not in str(kept.get("points", "")):
            return relabelled(kept, analysis)
        with h5_file(folder / RUN_FILE, "r") as f:
            if kept is None and "card" in f:
                kept, analysis = json.loads(_text(f["card"]) or "{}"), _json_or_none(_text(f.get("analysis")))
            if kept is not None:   # one kept before: a ramp's points and its results' names as make_card gives them
                return relabelled(recounted(kept, json.loads(f.attrs.get("meta_json", "{}")), _text(f.get("plan"))),
                                  analysis)
    return make_card(load(folder))


def _json_or_none(text: Optional[str]) -> Any:
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def set_analysis(folder: Path, analysis: Dict[str, Any]) -> None:
    """Keep a run's analysis (and its card) up to date after a re-analysis: in its derived.h5, beside the analysis
    run.h5 was kept with, which stays as it was."""
    folder = Path(folder)
    if (folder / RUN_FILE).exists() and have_h5():
        rec = read_h5(folder)
        rec.analysis = analysis
        text = json.dumps(_jsonable(make_card(rec)), ensure_ascii=False)
        write_derived(folder, {"analysis": json.dumps(_jsonable(analysis), ensure_ascii=False), "card": text})
    elif (folder / RECORD).exists():
        r = Recorder(folder)
        try:
            r.write("analysis", {"analysis": analysis})
        finally:
            r.close()


# ------------------------------------------------------------------ the seal, and what came of a run afterwards

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(4 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _read_only(path: Path) -> None:
    """Mark a kept file read-only (on Windows its read-only attribute), so that no program changes it by mistake."""
    try:
        os.chmod(str(path), stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
    except OSError:
        pass


def sealed(folder: Path) -> Optional[str]:
    """run.h5's SHA-256 as its seal keeps it; None for a run not sealed (from before seals, or not kept yet)."""
    try:
        text = (Path(folder) / SEAL).read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return None
    m = re.match(r"\s*([0-9a-f]{64})\b", text)
    return m.group(1) if m else None


def seal(folder: Path) -> Optional[Dict[str, Any]]:
    """Seal a kept run: run.h5's SHA-256 in run.h5.sha256 beside it, and both marked read-only. A run is sealed once,
    when it is kept (an older run when Kelvin first finds it unsealed); a seal is never written over. Returns
    {"sha256", "bytes", "new"}; None without run.h5, or when a seal file is there that can't be read."""
    folder = Path(folder)
    path = folder / RUN_FILE
    if not path.exists():
        return None
    there = sealed(folder)
    if there:
        return {"sha256": there, "bytes": path.stat().st_size, "new": False}
    if (folder / SEAL).exists():   # a seal that doesn't read as one: Verify says so; it is never replaced
        return None
    digest = sha256_file(path)
    tmp = folder / (SEAL + ".tmp")
    tmp.write_bytes(("%s *%s\n" % (digest, RUN_FILE)).encode("ascii"))
    os.replace(str(tmp), str(folder / SEAL))
    _read_only(path)
    _read_only(folder / SEAL)
    return {"sha256": digest, "bytes": path.stat().st_size, "new": True}


SIDE_RECORDS = ("script.py", "output.txt", "commands.jsonl")   # a script run's own account of what ran, beside run.h5


def seal_files(folder: Path) -> Dict[str, str]:
    """A run's own records beside run.h5 (SIDE_RECORDS: the script as it ran, what it printed, every command it sent),
    by name with each one's SHA-256, once the run is over and they are written for good: kept in run.h5's meta and the
    record's run_end, which Verify checks them against (integrity.check_runs). A person-approved script rewrote an
    earlier run's commands.jsonl, and Verify said nothing (Alex, 2026-12-23)."""
    out: Dict[str, str] = {}
    for name in SIDE_RECORDS:
        path = Path(folder) / name
        try:
            if path.is_file():
                out[name] = sha256_file(path)
        except OSError:   # one that can't be read now is not sealed; Verify says it is not there as kept
            continue
    return out


def check_files(folder: Path, kept: Dict[str, str]) -> List[Tuple[str, str]]:
    """Each of a run's sealed side records (seal_files) that isn't as it was kept: (name, "changed" or "gone")."""
    out: List[Tuple[str, str]] = []
    for name, digest in sorted((kept or {}).items()):
        path = Path(folder) / str(name)
        if "/" in str(name) or "\\" in str(name) or not path.is_file():
            out.append((str(name), "gone"))
            continue
        try:
            if sha256_file(path) != digest:
                out.append((str(name), "changed"))
        except OSError:
            out.append((str(name), "gone"))
    return out


def check_seal(folder: Path) -> Tuple[str, str]:
    """Whether a kept run is as it was sealed: ("intact", sha256), ("changed", its SHA-256 now), ("unsealed", ""),
    ("unreadable", why) for a seal file that isn't one, or ("gone", "") when its run.h5 is not there."""
    folder = Path(folder)
    path = folder / RUN_FILE
    digest = sealed(folder)
    if digest is None:
        if (folder / SEAL).exists():
            return "unreadable", "%s is not a SHA-256 line" % SEAL
        return ("unsealed", "") if path.exists() else ("gone", "")
    if not path.exists():
        return "gone", ""
    now = sha256_file(path)
    return ("intact", now) if now == digest else ("changed", now)


def derived_text(folder: Path, name: str) -> Optional[str]:
    """A text dataset of the run's derived.h5 (its latest analysis, its card); None when it has none, or when
    derived.h5 can't be read: the run is then read as it was kept. A damaged derived.h5 made the intact, sealed run
    unreadable by everything until someone deleted it by hand (audit 0.3.52, D12)."""
    path = Path(folder) / DERIVED
    if not path.exists() or not have_h5():
        return None
    try:
        with DERIVED_LOCK, h5_file(path, "r") as f:
            return _text(f[name]) if name in f else None
    except (OSError, ValueError, KeyError, RuntimeError) as e:   # cut short, not HDF5, a dataset that isn't text
        logging.getLogger("kelvin").warning("%s can't be read (%s): the run as it was kept", path, e)
        return None


def derived_head(f: Any, folder: Path) -> None:
    """What a run's derived.h5 says it came from: the run (its folder's name and uuid) and run.h5 by its seal."""
    folder = Path(folder)
    f.attrs["format"] = "kelvin-derived/1"
    f.attrs["run_id"] = folder.name
    digest = sealed(folder)
    if digest:
        f.attrs["run_sha256"] = digest
    try:
        uid = meta(folder).get("uuid")
    except Exception:   # an older run, or one being kept: what it came from is its folder
        uid = None
    if uid:
        f.attrs["run_uuid"] = _attr(uid)


@contextmanager
def changing_derived(folder: Path) -> Iterator[Any]:
    """The run's derived.h5 open to change (made when needed): the changes go into a copy of it, which takes its place
    once they are all in. It was changed in place, so Kelvin ending inside a change (a crash, a power cut) could leave
    it cut short, and the sealed run unreadable with it (audit 0.3.52, D12). One that can't be opened is kept aside as
    derived.h5.damaged, and a new one begun. The caller holds DERIVED_LOCK; BlockingIOError: another program has the
    file now."""
    folder = Path(folder)
    path, part = folder / DERIVED, folder / (DERIVED + ".part")
    if part.exists():   # what a change Kelvin ended inside left
        part.unlink()
    if path.exists():
        shutil.copyfile(str(path), str(part))
        try:
            with h5_file(part, "a"):
                pass
        except BlockingIOError:
            part.unlink()
            raise
        except OSError as e:
            part.unlink()
            logging.getLogger("kelvin").warning("%s can't be read (%s): kept aside, a new one begun", path, e)
            os.replace(str(path), str(folder / (DERIVED + ".damaged")))
    try:
        with h5_file(part, "a") as f:
            yield f
    except BaseException:
        try:
            part.unlink()
        except OSError:
            pass
        raise
    for attempt in range(20):   # a reader in another program may have it open for a moment
        try:
            os.replace(str(part), str(path))
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)


def write_derived(folder: Path, items: Dict[str, str]) -> None:
    """Text datasets into the run's derived.h5 (made when needed), each replacing its earlier one (changing_derived:
    a crash inside never leaves it cut short)."""
    import h5py
    folder = Path(folder)
    last: Optional[Exception] = None
    for _ in range(20):   # another reader may hold the file for a moment
        try:
            with DERIVED_LOCK, changing_derived(folder) as f:
                derived_head(f, folder)
                for name, value in items.items():
                    if name in f:
                        del f[name]
                    f.create_dataset(name, data=value, dtype=h5py.string_dtype())
            return
        except BlockingIOError as e:
            last = e
            time.sleep(0.1)
    raise OSError("could not write %s: %s" % (DERIVED, last))
