"""A run's data as files other programs open, written by code (never copied through a model, which once took 100 s
for 164 rows, rounded to 6 digits): CSV, Excel and NumPy.

    data.csv        one row per point: i, t, each swept axis and each reading, units in the header ("smu.V (V)"),
                    then the readings the run's measurement chain names (R_xx, in Ω); a trace column gives each
                    point's number of samples, a camera column where its frame is
    <trace>.csv     each trace column, one line per sample: i, the swept axes, x and y (vna.S21.csv); a trace with
                    its phase (vna.S21_phase) is one complex quantity: the phase and the real and imaginary parts
                    beside y in the magnitude's file, none of its own
    data.xlsx       the same as sheets (data, one per trace, and run: what was swept and measured, units, the
                    assessment)
    data.npz        every column as an array (a trace 2-D, NaN-padded, with <key>.length when lengths differ and
                    <key>.x or <key>.axis), camera frames as 3-D arrays, and the run's meta and columns as JSON text
                    (numpy.load(path) reads it, no pickles)

Every run gets data.csv (and its traces' CSVs) when it ends; export_run, and Download in the Runs pane, write any of
them. Numbers are written in full (the shortest text that reads back as the same 64-bit float); a point without a
value is an empty cell. Files are written to a temporary name and renamed, so none is ever half there."""
from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

from . import rundata
from .cards import trace_x

FORMATS = {"csv": "text/csv", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
           "npz": "application/octet-stream", "zip": "application/zip", "s1p": "text/plain", "s2p": "text/plain"}
XLSX_ROWS = 1_048_576          # Excel's limit, the header included
_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")


class ExportError(ValueError):
    pass


def _number(v: Any) -> Optional[float]:
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)) and math.isfinite(v):
        return float(v)
    return None


def _text(v: Any) -> str:
    """A cell: a number to 15 significant figures (as a spreadsheet keeps it: every digit a measurement has, never a
    binary float's last noise, 4991.568707519999: Ngozi, F303; run.h5 keeps every bit), an integer as one, nothing for
    a missing value."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            return ""
        return str(int(v)) if v.is_integer() and abs(v) < 1e15 else "%.15g" % v
    return str(v)


class Table:
    """A run's columns as an export writes them: its scalar columns in order, its traces and its frames."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.rec = rundata.load(self.folder)
        rows = self.rec.rows
        self.info = rundata.column_info(self.rec.columns)
        self.axes = [a["key"] for a in self.rec.columns.get("axes") or [] if a.get("kind") != "repeat"]
        order = ["i", "t"] + [a["key"] for a in self.rec.columns.get("axes") or []] + \
            [m["key"] for m in self.rec.columns.get("measures") or []]
        keys = [k for k in dict.fromkeys(order + [k for r in rows for k in r]) if any(k in r for r in rows)]
        aux = {k for k in keys if k.endswith((".x", ".axis")) and k.rsplit(".", 1)[0] in keys}
        self.traces = [k for k in keys if k not in aux and any(isinstance(r.get(k), list) for r in rows)]
        self.frames = [k for k in keys if k not in aux and k not in self.traces and
                       any(isinstance(r.get(k), str) and ("frames/" in r[k]) for r in rows)]
        self.scalars = [k for k in keys if k not in aux and k not in self.traces]
        self.rows = rows
        self.derived = self._chain(keys)
        self.scalars += list(self.derived)

    def _chain(self, keys: List[str]) -> Dict[str, List[Optional[float]]]:
        """The readings the run's measurement chain names (R_xx = lockin.X / gain / I), in ohms at each point, as its
        reports, fits and plots give them (datatools.chain_columns): a collaborator's data.csv once lacked the R_xx
        every figure showed, and they redid the V/I by hand (Ngozi)."""
        from .chain import derived_readings
        meta = self.rec.meta
        try:
            derive = derived_readings(meta.get("chain"), meta.get("setup"), (self.rec.snapshots or {}).get("start"),
                                      self.rec.columns.get("measures"))
        except (TypeError, ValueError, KeyError):
            return {}
        out: Dict[str, List[Optional[float]]] = {}
        for key, d in derive.items():
            factor, name, unit, how = d
            if key not in self.scalars or name in keys or name in out:
                continue
            source, used = getattr(d, "source", ""), getattr(d, "value", 0.0)
            own = [_number(r.get(source)) for r in self.rows]
            swept = bool(used) and len({v for v in own if v is not None}) > 1   # each point over its own current
            values: List[Optional[float]] = []
            for r, o in zip(self.rows, own):
                v = _number(r.get(key))
                if v is None or (swept and not o):
                    values.append(None)
                else:
                    values.append(v * factor * (used / o if swept else 1.0))
            out[name] = values
            self.info[name] = {"unit": unit, "role": "derived", "quantity": "resistance", "how": how}
        return out

    def unit(self, key: str) -> str:
        return (self.info.get(key) or {}).get("unit", "")

    def head(self, key: str) -> str:
        unit = self.unit(key)
        if key in self.traces:
            return "%s (samples)" % key
        return "%s (%s)" % (key, unit) if unit else key

    def value(self, n: int, key: str) -> Any:
        """Point n's value of a scalar column: its own, or the chain's reading worked out from it."""
        return self.derived[key][n] if key in self.derived else self.rows[n].get(key)

    def cells(self) -> Iterator[List[Any]]:
        """Each point's scalar values (a trace as its length)."""
        for n in range(len(self.rows)):
            out = []
            for k in self.scalars:
                v = self.value(n, k)
                out.append(len(v) if isinstance(v, list) else v)
            yield out

    def phase_of(self, key: str) -> Optional[str]:
        """The trace that holds a trace's phase (vna.S21_phase beside vna.S21), or None: the two are one complex
        quantity, written together (trace_cells), never as two files a person joins by hand (Aisha, F323)."""
        if key.lower().endswith("_phase"):
            return None
        return next((k for k in self.traces if k.lower() == (key + "_phase").lower()), None)

    def phase_partner(self, key: str) -> bool:
        """Whether a trace is another's phase, written with it (phase_of)."""
        return key.lower().endswith("_phase") and any(self.phase_of(k) == key for k in self.traces)

    def _complex(self, key: str, phase: str) -> Tuple[bool, bool]:
        """How a magnitude and its phase make one complex value: (the magnitude in dB, the phase in radians)."""
        db = str((self.info.get(key) or {}).get("unit") or "").startswith("dB")
        rad = str((self.info.get(phase) or {}).get("unit") or "").lower() in ("rad", "radian", "radians")
        return db, rad

    def trace_cells(self, key: str) -> Iterator[List[Any]]:
        """A trace column one sample per line: i, the swept axes, x and y; with its phase (phase_of), the phase and
        the complex value's real and imaginary parts (the magnitude linear: 10^(dB/20) for one in dB) beside y."""
        phase = self.phase_of(key)
        db, rad = self._complex(key, phase) if phase else (False, False)
        for n, r in enumerate(self.rows):
            ys = r.get(key)
            if not isinstance(ys, list):
                continue
            xs = trace_x(r, key, len(ys))
            head = [r.get("i", n)] + [r.get(a) for a in self.axes]
            ph = r.get(phase) if phase else None
            if phase and not (isinstance(ph, list) and len(ph) == len(ys)):
                ph = [None] * len(ys)   # a point without its phase: its cells empty
            for k, (x, y) in enumerate(zip(xs, ys)):
                if not phase:
                    yield head + [x, y]
                    continue
                a = ph[k]
                if y is None or a is None:
                    yield head + [x, y, a, None, None]
                    continue
                amp = 10 ** (float(y) / 20.0) if db else float(y)
                turn = float(a) if rad else math.radians(float(a))
                yield head + [x, y, a, amp * math.cos(turn), amp * math.sin(turn)]

    def trace_head(self, key: str) -> List[str]:
        m = self.info.get(key) or {}
        x_unit, unit = m.get("x_unit", ""), m.get("unit", "")
        head = ["i"] + [self.head(a) for a in self.axes] + ["x (%s)" % x_unit if x_unit else "x",
                                                            "%s (%s)" % (key, unit) if unit else key]
        phase = self.phase_of(key)
        if phase:
            pu = (self.info.get(phase) or {}).get("unit", "")
            head += ["%s (%s)" % (phase, pu) if pu else phase, "Re %s" % key, "Im %s" % key]
        return head

    def meta_lines(self) -> List[Tuple[str, Any]]:
        """What the run sheet holds: the run, then each column with its unit, role and quantity."""
        meta = self.rec.meta
        out: List[Tuple[str, Any]] = [(k, meta.get(k)) for k in (
            "run_id", "plan", "status", "reason", "started", "finished", "points", "planned_points", "duration_s",
            "lab", "simulated", "project_name", "device_name") if meta.get(k) not in (None, "")]
        # who, in words by the one rule (provenance): an import's operator is not recorded and its importer named;
        # the record's raw "import" and "agent" read as people in the run sheet (Ngozi, round 5, W042)
        from .agent.approval import done_by
        from .provenance import importer_of, operator_of
        if meta.get("imported"):
            out += [("operator", operator_of(meta)[0]), ("imported by", importer_of(meta))]
        elif meta.get("operator"):
            out.append(("started by", done_by(meta.get("operator"), meta.get("user"))))
        analysis = self.rec.analysis or {}
        if analysis.get("assessment"):
            out.append(("assessment", analysis["assessment"]))
        for k in self.scalars + self.traces + self.frames:
            i = self.info.get(k) or {}
            out.append(("column " + k, ", ".join(x for x in (i.get("role"), i.get("unit"), i.get("quantity"),
                                                              "trace" if k in self.traces else "",
                                                              "camera frames (in data.npz and run.h5)"
                                                              if k in self.frames else "",
                                                              "from the measurement chain: " + i["how"]
                                                              if i.get("how") else "") if x)))
        out.append(("exported", datetime.now().isoformat(timespec="seconds")))
        return out


def _write(path: Path, data: bytes) -> Path:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return path


def _csv(header: Sequence[str], rows: Iterator[Sequence[Any]], bom: bool = True) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow([_text(v) for v in r])
    # with its mark, so Excel reads µ and Ω; without (bom false) for readers that take it for the first header's
    # (Python's csv read '\ufeffi': Aisha, F243)
    return buf.getvalue().encode("utf-8-sig" if bom else "utf-8")


def trace_file(key: str) -> str:
    return re.sub(r"[^\w.-]+", "_", key) + ".csv"


def write_csv(folder: Path, table: Optional[Table] = None, bom: bool = True) -> List[Path]:
    """data.csv and one CSV per trace column, in the run's folder; a trace's phase in its magnitude's CSV
    (Table.phase_of), not one of its own."""
    t = table or Table(folder)
    out = [_write(Path(folder) / "data.csv", _csv([t.head(k) for k in t.scalars], t.cells(), bom))]
    for key in t.traces:
        if t.phase_partner(key):
            continue
        out.append(_write(Path(folder) / trace_file(key), _csv(t.trace_head(key), t.trace_cells(key), bom)))
    return out

# ------------------------------------------------------------------ Touchstone (.s1p, .s2p), for RF tools


_SPARAM = re.compile(r"^(.+)\.S([12])([12])$", re.I)   # vna.S21: an S-parameter's magnitude trace
_FREQ = {"hz": "HZ", "khz": "KHZ", "mhz": "MHZ", "ghz": "GHZ"}


def write_touchstone(folder: Path, table: Optional[Table] = None) -> Tuple[List[Path], List[str]]:
    """Each S-parameter trace with its phase (vna.S21 in dB or linear, vna.S21_phase in degrees or radians) as a
    Touchstone file scikit-rf and resonator fitters read: an analyzer's S11 alone as .s1p, else .s2p, the parameters
    it didn't measure written 0 and said so in the file and the answer; one file per point when the run has several
    (a power sweep's traces), named by the point. A trace without its phase is left out, said: Touchstone holds
    complex values, and a phase of 0 would be one nobody measured (Aisha's export: 'format must be csv...', Y083)."""
    t = table or Table(folder)
    out: List[Path] = []
    notes: List[str] = []
    by_instr: Dict[str, Dict[str, str]] = {}
    for key in t.traces:
        m = _SPARAM.match(key)
        if m:
            by_instr.setdefault(m.group(1), {})["S%s%s" % (m.group(2), m.group(3))] = key
    if not by_instr:
        raise ExportError("Touchstone holds S-parameters: this run has no S-parameter trace (vna.S21 and its phase)")
    for instr, mags in sorted(by_instr.items()):
        with_phase: Dict[str, Tuple[str, str]] = {}
        for name, key in sorted(mags.items()):
            phase = t.phase_of(key)
            if phase is None:
                notes.append("%s: no phase measured beside it (%s_phase): Touchstone holds complex values" % (key, key))
                continue
            with_phase[name] = (key, phase)
        if not with_phase:
            continue
        ports = 1 if set(with_phase) == {"S11"} else 2
        order = ["S11"] if ports == 1 else ["S11", "S21", "S12", "S22"]
        missing = [n for n in order if n not in with_phase]
        unit = _FREQ.get(str((t.info.get(next(iter(with_phase.values()))[0]) or {}).get("x_unit") or "").lower())
        if unit is None:
            notes.append("%s: its traces' x is no frequency in Hz, kHz, MHz or GHz" % instr)
            continue
        rows = [n for n, r in enumerate(t.rows) if all(isinstance(r.get(k), list) for k, _ in with_phase.values())]
        for n in rows:
            r = t.rows[n]
            label = ", ".join("%s = %s %s" % (a, _text(r.get(a)), t.unit(a)) for a in t.axes if a in r)
            lines = ["! Kelvin run %s, point i=%s%s" % (t.folder.name, r.get("i", n), " (%s)" % label if label else ""),
                     "! %s as measured: %s, each with its phase" % (instr, ", ".join(sorted(with_phase)))]
            if missing:
                lines.append("! not measured, written as 0: %s" % ", ".join(missing))
            lines.append("! reference impedance 50 Ohm, as analyzers use it (the run doesn't record one)")
            columns = {}
            length = None
            for name, (key, phase) in with_phase.items():
                mag, ang = r[key], r[phase]
                info, pinfo = t.info.get(key) or {}, t.info.get(phase) or {}
                db = str(info.get("unit") or "").startswith("dB")
                rad = str(pinfo.get("unit") or "").lower() in ("rad", "radian", "radians")
                xs = trace_x(r, key, len(mag))
                length = len(mag) if length is None else min(length, len(mag))
                columns[name] = [(None if v is None else (10 ** (float(v) / 20.0) if db else float(v)),
                                  None if a is None else (math.degrees(float(a)) if rad else float(a)))
                                 for v, a in zip(mag, ang)]
                freqs = xs
            body = []
            for k in range(length or 0):
                vals = []
                for name in order:
                    if name not in columns:
                        vals += [0.0, 0.0]
                        continue
                    amp, deg = columns[name][k]
                    if amp is None or deg is None:
                        vals = None
                        break
                    rad_ = math.radians(deg)
                    vals += [amp * math.cos(rad_), amp * math.sin(rad_)]
                if vals is not None:
                    body.append(" ".join(_text(float(v)) for v in [freqs[k]] + vals))
            text = "\n".join(lines + ["# %s S RI R 50" % unit] + body) + "\n"
            name = "%s%s.s%dp" % (re.sub(r"[^\w.-]+", "_", instr), "_point%s" % r.get("i", n) if len(rows) > 1 else "",
                                  ports)
            out.append(_write(Path(folder) / name, text.encode("ascii", "replace")))
        if missing and rows:
            notes.append("%s: %s not measured, written as 0 in its .s2p" % (instr, ", ".join(missing)))
    if not out:
        raise ExportError("no Touchstone file: %s" % "; ".join(notes))
    return out, notes

# ------------------------------------------------------------------ Excel, written as its XML (no package needed)


def _col(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _sheet(header: Sequence[str], rows: Iterator[Sequence[Any]], limit: int) -> Tuple[bytes, int, bool]:
    """A worksheet's XML: header in bold, numbers as numbers, text inline. (xml, rows written, cut short)."""
    parts = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<worksheet xmlns="http://schemas.openxmlformats'
             '.org/spreadsheetml/2006/main"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
             'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><sheetData>']

    def row(n: int, values: Sequence[Any], bold: bool = False) -> str:
        cells = []
        for k, v in enumerate(values):
            ref = "%s%d" % (_col(k), n)
            num = _number(v) if not isinstance(v, str) else None
            if num is not None:
                cells.append('<c r="%s"><v>%s</v></c>' % (ref, repr(num) if not num.is_integer() or abs(num) >= 1e15
                                                           else str(int(num))))
            elif v not in (None, ""):
                cells.append('<c r="%s" t="inlineStr"%s><is><t xml:space="preserve">%s</t></is></c>' % (
                    ref, ' s="1"' if bold else "", escape(_BAD_XML.sub("", str(v)))))
        return '<row r="%d">%s</row>' % (n, "".join(cells))
    parts.append(row(1, header, True))
    n, cut = 1, False
    for values in rows:
        if n >= limit:
            cut = True
            break
        n += 1
        parts.append(row(n, values))
    parts.append("</sheetData></worksheet>")
    return "".join(parts).encode("utf-8"), n - 1, cut


def _sheet_name(key: str, used: set) -> str:
    name = re.sub(r"[\[\]:*?/\\]", "_", key)[:31] or "sheet"
    base, k = name, 2
    while name.lower() in used:
        suffix = " (%d)" % k
        name, k = base[:31 - len(suffix)] + suffix, k + 1
    used.add(name.lower())
    return name


def write_xlsx(folder: Path, table: Optional[Table] = None, limit: int = XLSX_ROWS) -> Tuple[Path, List[str]]:
    """data.xlsx: the points (sheet data), each trace (a sheet of its own) and the run (sheet run). Returns the path
    and what had to be left out (Excel holds 1 048 576 rows a sheet: data.npz holds everything)."""
    t = table or Table(folder)
    used: set = set()
    sheets: List[Tuple[str, bytes]] = []
    notes: List[str] = []
    xml, _, cut = _sheet([t.head(k) for k in t.scalars], t.cells(), limit)
    sheets.append((_sheet_name("data", used), xml))
    if cut:
        notes.append("data: only the first %d points (Excel's limit)" % (limit - 1))
    for key in t.traces:
        if t.phase_partner(key):   # on its magnitude's sheet
            continue
        xml, n, cut = _sheet(t.trace_head(key), t.trace_cells(key), limit)
        sheets.append((_sheet_name(key, used), xml))
        if cut:
            notes.append("%s: only the first %d samples (Excel's limit; data.npz has them all)" % (key, n))
    meta = t.meta_lines() + [("left out", n) for n in notes]
    xml, _, _ = _sheet(["what", "value"], ([k, v if isinstance(v, (int, float, str)) else json.dumps(v)]
                                           for k, v in meta), limit)
    sheets.append((_sheet_name("run", used), xml))
    names = [s[0] for s in sheets]
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Types xmlns="http://schemas.openxmlformats.org/'
          'package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
          'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/'
          'workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
          '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.'
          'spreadsheetml.styles+xml"/>' + "".join(
              '<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="application/vnd.openxmlformats-'
              'officedocument.spreadsheetml.worksheet+xml"/>' % (i + 1) for i in range(len(sheets))) + "</Types>")
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.'
            'openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.'
            'openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>')
    book = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<workbook xmlns="http://schemas.openxmlformats.'
            'org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships"><sheets>' + "".join(
                '<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (escape(n, {'"': "&quot;"}), i + 1, i + 1)
                for i, n in enumerate(names)) + "</sheets></workbook>")
    book_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.'
                 'openxmlformats.org/package/2006/relationships">' + "".join(
                     '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                     'relationships/worksheet" Target="worksheets/sheet%d.xml"/>' % (i + 1, i + 1)
                     for i in range(len(sheets))) +
                 '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
                 'styles" Target="styles.xml"/></Relationships>' % (len(sheets) + 1))
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<styleSheet xmlns="http://schemas.'
              'openxmlformats.org/spreadsheetml/2006/main"><fonts count="2"><font><sz val="11"/><name val="Calibri"/>'
              '</font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill '
              'patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills><borders count="1">'
              '<border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf '
              'numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="2"><xf numFmtId="0" '
              'fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="0" borderId="0" '
              'xfId="0" applyFont="1"/></cellXfs></styleSheet>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", rels)
        z.writestr("xl/workbook.xml", book)
        z.writestr("xl/_rels/workbook.xml.rels", book_rels)
        z.writestr("xl/styles.xml", styles)
        for i, (_, xml) in enumerate(sheets):
            z.writestr("xl/worksheets/sheet%d.xml" % (i + 1), xml)
    return _write(Path(folder) / "data.xlsx", buf.getvalue()), notes

# ------------------------------------------------------------------ NumPy


def write_npz(folder: Path, table: Optional[Table] = None, path: Optional[Path] = None) -> Path:
    """data.npz (or path): every column as an array, traces NaN-padded with their lengths and x values, camera
    frames, and the run's meta and columns as JSON text (numpy.load reads it without pickles)."""
    import numpy as np
    t = table or Table(folder)
    arrays: Dict[str, Any] = {}
    for k in t.scalars:
        vals = [t.value(n, k) for n in range(len(t.rows))]
        if all(v is None or isinstance(v, (int, float)) for v in vals):
            arrays[k] = np.array([np.nan if v is None else float(v) for v in vals], dtype=float)
        elif k not in t.frames:
            arrays[k] = np.array(["" if v is None else str(v) for v in vals])
    for k in t.traces:
        for name in (k, k + ".x", k + ".axis"):
            vals = [r.get(name) for r in t.rows]
            if not any(isinstance(v, list) for v in vals):
                continue
            lengths = [len(v) if isinstance(v, list) else 0 for v in vals]
            data = np.full((len(vals), max(lengths) if lengths else 0), np.nan)
            for i, v in enumerate(vals):
                if isinstance(v, list) and v:
                    data[i, :len(v)] = [np.nan if x is None else float(x) for x in v]
            arrays[name] = data
            if name == k and len(set(lengths)) > 1:
                arrays[k + ".length"] = np.array(lengths, dtype=np.int64)
    for k in t.frames:
        frames = []
        for r in t.rows:
            try:
                frames.append(rundata.frame(t.folder, str(r.get(k))) if r.get(k) else None)
            except (OSError, ValueError, KeyError):
                frames.append(None)
        shapes = {(f.shape, f.dtype.str) for f in frames if f is not None}
        if len(shapes) == 1 and all(f is not None for f in frames):
            arrays[k] = np.stack(frames)
        else:
            for i, f in enumerate(frames):
                if f is not None:
                    arrays["%s[%d]" % (k, i)] = f
    arrays["meta.json"] = np.array(json.dumps(rundata._jsonable(t.rec.meta), ensure_ascii=False))
    arrays["columns.json"] = np.array(json.dumps({k: t.info.get(k) or {} for k in t.scalars + t.traces + t.frames},
                                                 ensure_ascii=False))
    buf = io.BytesIO()
    np.savez_compressed(buf, **arrays)
    return _write(Path(path) if path else Path(folder) / "data.npz", buf.getvalue())


def export(folder: Path, fmt: str, bom: bool = True, lab: Any = None) -> Tuple[List[Path], List[str]]:
    """Write the run's data as fmt (csv, xlsx, npz, touchstone, or netcdf/grid for a 2-D sweep) into its folder: (the
    files, what was left out). bom: a CSV's UTF-8 mark (for Excel). lab: whose cards tell a map's settings from its
    readings (maps.export_grid)."""
    fmt = (fmt or "csv").lower().lstrip(".")
    if fmt in ("excel", "xls"):
        fmt = "xlsx"
    if fmt in ("numpy", "npy"):
        fmt = "npz"
    if fmt in ("s1p", "s2p", "snp", "ts"):
        fmt = "touchstone"
    if fmt in ("netcdf", "nc", "xarray", "cdf", "grid"):   # a 2-D sweep on its grid, with its settings after setup
        from .maps import export_grid
        try:
            return export_grid(folder, fmt, lab)
        except ValueError as e:
            raise ExportError(str(e))
    if fmt not in ("csv", "xlsx", "npz", "touchstone"):
        raise ExportError("format: csv, xlsx, npz, touchstone or netcdf/grid (a 2-D sweep), not %r" % fmt)
    t = Table(folder)
    if not t.rows:
        raise ExportError("the run has no points to export")
    if fmt == "touchstone":
        return write_touchstone(folder, t)
    if fmt == "csv":
        return write_csv(folder, t, bom), []
    if fmt == "xlsx":
        path, notes = write_xlsx(folder, t)
        return [path], notes
    return [write_npz(folder, t)], []


def download(folder: Path, fmt: str) -> Tuple[bytes, str, str]:
    """The export as one file to hand a browser: (its bytes, its name, its media type). CSV with traces comes as a
    zip of data.csv and the traces' CSVs."""
    paths, _ = export(folder, fmt)
    run_id = Path(folder).name
    if len(paths) == 1:
        p = paths[0]
        return p.read_bytes(), "%s-%s" % (run_id, p.name), FORMATS[p.suffix.lstrip(".")]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in paths:
            z.write(p, p.name)
    return buf.getvalue(), "%s-csv.zip" % run_id, FORMATS["zip"]
