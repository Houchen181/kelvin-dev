"""Kelvin's analysis tools on kept runs (the MCP server's fit_run, plot_runs, export_run and run_python): finding a
run's columns and units, then putting fitting.py, plotting.py, export.py and sandbox.py to work on them.

None of them touches an instrument or waits for the lab. They read runs and write only their own results: a fit into
its run's run.h5 (/fits/<name>), figures into the data folder's figures/, exports into the run's folder, and
run_python's files into its scratch folder."""
from __future__ import annotations

import inspect
import json
import math
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

from . import expr, rundata, units
from .cards import trace_x

FIT_S = 60.0               # a fit's time limit
DB_UNITS = ("dB", "dBm", "dBc", "dBV", "dBW")
DEG = ("deg", "°", "degree", "degrees")


class ToolError(ValueError):
    pass


def _np() -> Any:
    try:
        import numpy
    except ImportError:
        raise ToolError("this needs NumPy, which this Kelvin does not have")
    return numpy


def run_id_of(rt: Any, run_id: str) -> str:
    run_id = str(run_id or "").strip() or "last"
    if run_id == "last":
        ids = rt.pick_runs(last=1)
        if not ids:
            raise ToolError("no runs yet")
        return ids[-1]
    return run_id


def chain_columns(rec: Any, measures: Any, table: Any) -> Dict[str, str]:
    """The readings a run's measurement chain names (R_xx = lockin.X / gain / I), put among its columns (table, a
    rundata.Columns) as its plots and assessment show them, in ohms: {name: unit}. A run that swept the excitation
    itself has each point's own current, as its analysis has (analysis.py). Nothing when it carries no chain."""
    from .chain import derived_readings, resistance
    try:
        derive = derived_readings(rec.meta.get("chain"), rec.meta.get("setup"), (rec.snapshots or {}).get("start"),
                                  measures)
    except (TypeError, ValueError, KeyError):
        return {}
    out: Dict[str, str] = {}
    for key, d in derive.items():
        name, unit = d[1], d[2]
        if key not in table.numbers or name in table.numbers or name in table.texts or name in table.sizes:
            continue
        table.numbers[name] = resistance(table.numbers[key], d, table.numbers.get(d.source))
        table.order.append(name)
        out[name] = unit
    return out


CONVERSIONS = "conversions.json"   # the lab's declared conversions (set_conversion), in its data folder


def declared(rt: Any) -> List[units.Conversion]:
    """The conversions this lab declared once: each instrument card's convert: under a parameter (stage's position:
    {to: delay, unit: ps, t0: 12.3 mm, passes: 2}), then set_conversion's (they win). Every surface reads them here:
    fit_run, plot_runs, compute, imports, reports, approval cards (Kenji: ps by hand in every call)."""
    out: Dict[str, units.Conversion] = {}
    lab = getattr(rt, "lab", None)
    for name, inst in list((getattr(lab, "instruments", None) or {}).items()):
        card = getattr(inst, "card", None)
        params = ((getattr(card, "data", None) or {}).get("parameters") or {}) if card is not None else {}
        for param, p in params.items() if isinstance(params, dict) else ():
            if isinstance(p, dict) and isinstance(p.get("convert"), dict):
                try:
                    c = units.conversion("%s.%s" % (name, param), p["convert"], str(p.get("unit") or ""))
                except (units.UnitError, ValueError):
                    continue
                out[c.source] = c
    path = Path(getattr(rt, "data_dir", "") or ".") / CONVERSIONS
    try:
        saved = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        saved = {}
    for source, spec in (saved.items() if isinstance(saved, dict) else ()):
        try:
            out[source] = units.conversion(source, spec)
        except (units.UnitError, ValueError, TypeError):
            continue
    return list(out.values())


def set_conversion(rt: Any, column: str, to: str = "", unit: str = "", t0: Any = 0.0, per: Any = None,
                   passes: Any = None, remove: bool = False) -> str:
    """Declare once how a column reads as another quantity (stage.position -> delay in ps): every run's fits, plots,
    imports, reports and approval cards then show it beside the column. Kept in the lab's data folder."""
    column = str(column or "").strip()
    if not column:
        raise ToolError("set_conversion needs the column it converts (stage.position)")
    path = Path(rt.data_dir) / CONVERSIONS
    try:
        saved = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        saved = {}
    if remove:
        saved.pop(column, None)
        path.write_text(json.dumps(saved, indent=1, ensure_ascii=False), encoding="utf-8")
        return "%s: no conversion now" % column
    own = ""
    if "." in column:
        try:
            own = rt.lab.resolve(column)[1].unit or ""
        except Exception:
            own = ""
    spec = {"to": to, "unit": unit, "t0": t0, "from_unit": own}
    if per not in (None, ""):
        spec["per"] = per
    if passes not in (None, ""):
        spec["passes"] = passes
    try:
        c = units.conversion(column, spec, own)
    except units.UnitError as e:
        raise ToolError("set_conversion: %s" % e)
    if not c.source_unit:
        raise ToolError("set_conversion: say the column's unit in t0 (t0: 12.3 mm)")
    saved[column] = c.spec()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved, indent=1, ensure_ascii=False), encoding="utf-8")
    if getattr(rt, "gate", None) is not None:
        rt.gate.log.write("conversion", by="agent", column=column, spec=c.spec())
    return "%s. Fits, plots, imports, reports and approval cards now show %s beside %s." % (c.words(), c.key, column)


def conversion_columns(src: "Source", conversions: Sequence[units.Conversion]) -> Dict[str, str]:
    """The declared conversions of a run's columns, put among them ({key: unit}): stage.delay in ps beside
    stage.position in mm. A run that has the converted column already (an import made it its x) keeps its own."""
    out: Dict[str, str] = {}
    for key in list(src.table.numbers):
        c = units.conversion_for(key, src.units.get(key, ""), conversions)
        if c is None or c.key in src.table.numbers or c.key in src.table.texts or c.key in src.table.sizes:
            continue
        src.table.numbers[c.key] = (src.table.number(key) - c.t0) * c.per
        src.table.order.append(c.key)
        src.units[c.key] = c.unit
        src.converted[key] = c
        out[c.key] = c.unit
    return out


class Source:
    """One run's data for these tools: its scalar columns as arrays (an expression of them too), its traces, units;
    with the readings its measurement chain names (R_xx), as columns of their own (chain_columns)."""

    def __init__(self, rt: Any, run_id: str):
        self.run_id = run_id_of(rt, run_id)
        try:
            self.folder = rt._run_dir(self.run_id)
            self.rec = rundata.load(self.folder, with_rows=False)
            self.cols = rt._columns(self.rec)
            self.table = rundata.columns(self.folder)
        except KeyError as e:
            raise ToolError(e.args[0] if e.args else "no run %r" % run_id)
        except (OSError, ValueError) as e:
            raise ToolError("run %s can't be read: %s" % (self.run_id, e))
        self._real_time()
        self.units = {"t": "s", "i": ""}
        for c in (self.cols.get("axes") or []) + (self.cols.get("measures") or []):
            self.units[c["key"]] = c.get("unit") or ""
        self.units.update(chain_columns(self.rec, self.cols.get("measures"), self.table))
        self.converted: Dict[str, units.Conversion] = {}   # a column's declared conversion: stage.delay (ps)
        conversion_columns(self, declared(rt))
        self.kinds = {m["key"]: m.get("kind", "scalar") for m in self.cols.get("measures") or []}
        self.x_units = {m["key"]: m.get("x_unit", "") for m in self.cols.get("measures") or []}
        self._rows: Optional[List[Dict[str, Any]]] = None

    def _real_time(self) -> None:
        """A time plan's time column as the time each point was read (analysis.real_clock), as its analysis, its
        reports and the portal take it: fit_run's τ on the plan's clock came out half the analysis's."""
        from .analysis import real_clock
        axes = [a for a in self.cols.get("axes") or [] if isinstance(a, dict) and a.get("key")]
        key = next((a["key"] for a in axes if a.get("kind") == "time"), None)
        if key is None or key not in self.table.numbers or "t" not in self.table.numbers:
            return
        others = [self.table.number(a["key"]) for a in axes if a["key"] != key and a["key"] in self.table.numbers]
        told, _ = real_clock(self.table.number(key).tolist(), self.table.number("t").tolist(),
                             list(zip(*[o.tolist() for o in others])) if others else None)
        if told is not None:
            self.table.numbers[key] = _np().asarray(told, dtype=float)

    @property
    def axes(self) -> List[str]:
        return [a["key"] for a in self.cols.get("axes") or [] if a.get("kind") != "repeat"]

    @property
    def scalars(self) -> List[str]:
        """Its readings of one number a point (an import's clock, a column of its own, is none: rundata.readings)."""
        return [m["key"] for m in rundata.readings(self.cols.get("measures")) if m.get("kind", "scalar") == "scalar"]

    @property
    def traces(self) -> List[str]:
        return [k for k, kind in self.table.kinds.items() if kind == "trace"]

    def quantity(self, text: str, rows: Any = None, per_point: bool = True) -> units.Quantity:
        """A column, or an expression of the run's columns (expr.py), with its unit, as every tool works it out
        (units.evaluate: (x1 + x2 + x3) / 3 is in V, r - 1849.92 in Ω, lockin.X / 1e-6 in µV; None, with why, where
        it can't be told: lockin.X + tc.T). rows: at those points only (compute's where: mean() over them);
        per_point: one value per point, as a curve needs (compute takes one number, or a diff, as it comes)."""
        np = _np()
        text = str(text or "").strip()
        n = self.table.n if rows is None else len(rows)

        def column(key: str) -> Any:
            v = self.table.number(key)
            return v if rows is None else v[rows]

        def unit_of(key: str) -> str:
            if key not in self.table.numbers:
                raise KeyError(key)
            return self.units.get(key, "")
        text = self.header_of(text)
        if text in self.table.numbers:   # its unit as an expression of it says it: kOhm is kΩ in both
            return units.Quantity(np.asarray(column(text), dtype=float), units.spelled(self.units.get(text, "")))
        try:
            q = units.evaluate(text, column, unit_of, np)
        except ValueError as e:
            raise ToolError("%s: %s" % (text, self._lacks(e)))
        v = np.asarray(q.values, dtype=float)
        if per_point:
            if v.ndim == 0:
                v = np.full(n, float(v))
            if v.shape != (n,):
                raise ToolError("%s doesn't give one value per point" % text)
        return units.Quantity(v, q.unit, q.why)

    def header_of(self, text: str) -> str:
        """A column named as its file's header wrote it, with its unit (delay_ps for the column delay in ps, as an
        import names it since 0.3.64), as the column; any other text as it is."""
        if text in self.table.numbers or not text or not self.rec.meta.get("imported"):
            return text
        from .imports import column_key, split_unit
        stem, unit = split_unit(text)
        key = column_key(stem, "") if unit else ""
        return key if key in self.table.numbers and units.same(self.units.get(key, ""), unit) else text

    def shown(self, text: str, mask: Any) -> Tuple[units.Quantity, List[str], List[str], str]:
        """An expression for the points mask picks (compute's where), worked out on every point (expr.shown_at): its
        references (interp anywhere, a max or mean inside another) use the whole run, and a result of one number takes
        its outer statistics over mask's points. (its Quantity, the statistics over mask, the reductions over every
        point, the functions that made where pick the points first, as a diff: its values are mask's points' alone)."""
        np = _np()
        text = str(text or "").strip()

        def unit_of(key: str) -> str:
            if key not in self.table.numbers:
                raise KeyError(key)
            return self.units.get(key, "")
        try:
            values, narrowed, refs, first = expr.shown_at(text, self.table.number, np, mask)
            unit, why = units.unit_and_why(text, unit_of)
        except ValueError as e:
            raise ToolError("%s: %s" % (text, self._lacks(e)))
        if text in self.table.numbers:
            unit, why = units.spelled(self.units.get(text, "")), ""
        return units.Quantity(np.asarray(values, dtype=float), unit, why), narrowed, refs, first

    def values(self, text: str) -> Tuple[Any, Optional[str]]:
        """A column's or an expression's values at every point, and its unit: None where it can't be told, never ""
        (an unknown unit read as none relabelled an average of V columns 10^6 off: Kenji, 0.3.60)."""
        q = self.quantity(text)
        return q.values, q.unit

    def _lacks(self, e: ValueError) -> str:
        """An expression's error, a column the run lacks named with the run, in a column or a where alike (Tomás: "no
        column R_xx", of which run?)."""
        return re.sub(r"^no column ('[^']*'|\S+)", lambda m: "run %s has no column %s" % (self.run_id, m.group(1)),
                      str(e))

    def mask(self, where: str) -> Any:
        np = _np()
        if not where:
            return np.ones(self.table.n, dtype=bool)
        try:
            m = np.asarray(expr.evaluate(where, self.table.number, np))
        except ValueError as e:
            raise ToolError("where: %s" % self._lacks(e))
        if m.dtype != bool:
            raise ToolError("where needs a condition, e.g. smu.V > 1")
        return np.broadcast_to(m, (self.table.n,)).copy()

    def rows(self) -> List[Dict[str, Any]]:
        if self._rows is None:
            self._rows = rundata.load(self.folder).rows
        return self._rows

    def trace(self, key: str, row: Optional[int]) -> Tuple[Any, Any, str, str, int]:
        """One point's trace: (x, y, x unit, y unit, the point). row None: the last point that has one."""
        np = _np()
        if key not in self.traces:
            raise ToolError("%s is not a trace of %s (traces: %s)" % (key, self.run_id, ", ".join(self.traces) or
                                                                      "none"))
        sizes = self.table.sizes[key]
        if row is None:
            have = [i for i, s in enumerate(sizes) if s]
            if not have:
                raise ToolError("%s has no %s trace yet" % (self.run_id, key))
            row = have[-1]
        if not 0 <= int(row) < len(sizes):
            raise ToolError("row must be 0…%d" % (len(sizes) - 1))
        one = rundata.trace_row(self.folder, key, int(row))
        if one is None:
            one = self.rows()[int(row)]
        ys = one.get(key)
        if not isinstance(ys, list) or not ys:
            raise ToolError("%s has no %s trace at row %d" % (self.run_id, key, row))
        xs = trace_x(one, key, len(ys))
        y = np.array([np.nan if v is None else float(v) for v in ys])
        return np.asarray(xs, dtype=float), y, self.x_units.get(key, ""), self.units.get(key, ""), int(row)

# ------------------------------------------------------------------ a unit asked for, and the curves a spec picks


ASSUME = "assume_unit: true"
ASSUME_FIELDS = ("x", "y", "errors")


def assumed(value: Any) -> Any:
    """assume_unit as given: true or false (every field or none), or the fields it is said of ("errors", ["x",
    "errors"]), as a frozenset: taken for the errors alone, it once switched off y's conversion too, and the axis read
    1000 times too high (Lucas, Y076)."""
    if value is None or isinstance(value, bool):
        return bool(value)
    if isinstance(value, (int, float)):
        return bool(value)
    items = value if isinstance(value, (list, tuple, set, frozenset)) else str(value).replace(",", " ").split()
    words = [str(v).strip().lower() for v in items if str(v).strip()]
    if len(words) == 1 and words[0] in ("true", "yes", "all"):
        return True
    if len(words) == 1 and words[0] in ("false", "no", "none"):
        return False
    bad = [w for w in words if w not in ASSUME_FIELDS]
    if bad:
        raise ToolError("assume_unit is true, false or the fields it is for (%s), not %s" % (
            ", ".join(ASSUME_FIELDS), ", ".join(bad)))
    return frozenset(words)


def assumes(assume: Any, what: str) -> bool:
    """Whether assume_unit (assumed) takes this field's values as they are: x, y or errors."""
    return assume if isinstance(assume, bool) else what in assume


def _chain_hint(own: Optional[str], asked: str, why: str = "") -> str:
    """For a voltage asked as a resistance, the fix that makes it one: the device's measurement chain (its excitation
    and series resistor), with which its next runs give the lock-in's reading in ohms. A refusal of "lockin.X / 1e-8"
    in kΩ offered only assume_unit (Prof. Adeyemi, F103, Q074). own: the values' unit; for one a power of ten left
    untold, why names it (units._ten_words: "... no SI prefix says on V: ..."). "" for any other pair of units."""
    base = own or (re.search(r"no SI prefix says on (\S+):", str(why or "")) or [None, ""])[1]
    try:
        units.factor(str(base or ""), "V")
        units.factor(asked, "Ohm")
    except (units.UnitError, ValueError, TypeError):
        return ""
    return ("; or, for a lock-in's voltage across the sample, record the device's measurement chain "
            "(measurement_chain: its excitation and series resistor), and its next runs give that reading as the "
            "sample's resistance, in ohms")


def conversion(own: Optional[str], asked: str, what: str, notes: List[str], assume: bool = False, why: str = "",
               values: Any = None, by: str = "") -> Tuple[float, float, Optional[str]]:
    """What a unit a tool was asked for (fit_run's x_unit and y_unit, plot_runs' x_unit, y_unit and a curve's unit, a
    label's, a heat map's) does to values in own: (scale, offset, the unit they are then in), a value v becoming
    v * scale + offset. The one place a unit asked is applied (in_unit applies it). A unit of their own converts
    (units.converter: mT asked as T is divided by 1000, Oe as T is μ0H, °C as K adds 273.15: refused as "can't be
    shown in K", the advice to take them as they are drew -20 °C as -20 K, Ngozi W041). Values with no unit of their
    own (""), or an unknown one (None: why says what the algebra couldn't tell), or one that can't be shown in the unit
    asked (a hand-converted expression: lockin.X / 100 / 1e-8 is µV by its columns, asked in Ω), are never relabelled:
    ToolError saying how to go on, unless assume (assume_unit) takes the values in it as they are, said (a column of
    volts with no unit was called µV with one note line, a journal figure 10⁶ off: Kenji, F163, W030); values given,
    a size check says where they would read as in the unit's base (3.6e-06 µV is 3.6 µV as V). by: where the unit
    came from, for the refusal ("y_label says µV, but "). A unit read from a power of ten (why: how) is said with
    the conversion it makes."""
    asked = units.spelled(str(asked or "").strip())   # uV as typed is µV in every answer
    if not asked:
        return 1.0, 0.0, own
    if own is None:
        if assume:
            notes.append("%s: its unit can't be told (%s); its values are taken to be in %s as they are (assume_unit)"
                         % (what, why or "its parts' units don't make one", asked))
            return 1.0, 0.0, asked
        raise ToolError("%s%s: its unit can't be told (%s), so Kelvin won't call its values %s; if they are in %s as "
                        "they are, say %s (or ask a column's own unit in %s, which converts)%s"
                        % (by, what, why or "its parts' units don't make one", asked, asked, ASSUME, asked,
                           _chain_hint(None, asked, why)))
    if not own:
        if units.arbitrary(asked):   # a.u.: any values are drawn in them as they are
            notes.append("%s has no unit of its own: its values are drawn in %s as they are" % (what, asked))
            return 1.0, 0.0, asked
        if not assume:
            first, base = _unit_hint(what or "x", asked)
            raise ToolError("%s%s has no unit of its own, so Kelvin won't call its values %s: if they are in %s as "
                            "they are, say %s; if they are in another unit, write it in the expression, as "
                            "unit(%s, \"%s\"), and they are converted to %s" % (
                                by, what, asked, asked, ASSUME, first, base, asked))
        notes.append("%s has no unit of its own: its values are taken to be in %s as they are (assume_unit)"
                     % (what, asked))
        check = _size_check(values, asked, what)
        if check:
            notes.append(check)
        return 1.0, 0.0, asked
    try:
        scale, offset = units.converter(own, asked)
    except units.UnitError as e:
        if units.temperature(own) or units.temperature(asked):   # 25 °C is never 25 K, nor 25 mV (Ngozi, W054)
            raise ToolError("%s%s is in %s, which can't be shown in %s" % (by, what, units.spelled(own), asked))
        if assume:
            notes.append("%s is in %s by its columns; its values are taken to be in %s as they are (assume_unit)"
                         % (what, own, asked))
            return 1.0, 0.0, asked
        # (unit() first: a count rate's shot noise over its integration time needed assume_unit, which never said
        # unit() would carry the seconds through: Lucas, F289)
        raise ToolError("%s%s: %s; if a number in it carries a unit of its own (an integration time, a gain, a "
                        "current: converted by hand), write it with its unit, unit(0.5, \"s\"), which carries it "
                        "through; or say %s to take its values in %s as they are%s" % (by, what, e, ASSUME, asked,
                                                                                       _chain_hint(own, asked)))
    if not units.same(own, asked):   # the reading of a power of ten said where it changes the values (kV to µV)
        notes.append("%s converted from %s to %s%s%s" % (what, units.spelled(own), units.spelled(asked),
                                                           " as μ0H (1 Oe is 0.1 mT)" if units.via_mu0(own, asked)
                                                           else "", " (%s)" % why if why else ""))
    return scale, offset, asked


def _asked_axis(label: str, own: Optional[str], asked: str, what: str, axis_: str, assume: bool, notes: List[str],
                values: Any = None, why: str = "") -> Tuple[float, float, Optional[str], str, Optional[str], bool]:
    """The one rule for an axis of plot_runs (a curve's, a heat map's): the unit asked (x_unit, y_unit, a curve's unit)
    or its label's, applied by conversion. A label's unit is a unit asked: it converts values with a unit of their own,
    and over values with none is refused unless assume_unit takes them in it (volts were drawn silently under "Lock-in
    X (µV)": Kenji, F172, W030); one its values can't be shown in is refused, never drawn with theirs after it ("(ps)
    (mm)": Kenji, W034). (scale, offset, the unit drawn, the unit asked, the label's unit, assumed: in it only by
    assume_unit)."""
    said = units.label_unit(label, own) if own else units.label_claims(label) if label else None
    if said is None and not asked:
        said = _claimed(label, own, axis_, what, assume)
    ask = asked or (said if said and not units.arbitrary(said) else "")
    by = "" if asked or not ask else "%s_label says %s, but " % (axis_, ask)
    scale, offset, shown = conversion(own, ask, what, notes, assume, why, values, by)
    return scale, offset, shown, ask, said, assumed_as(own, ask)


def _unit_hint(what: str, asked: str) -> Tuple[str, str]:
    """The column and unit a refusal's unit(column, "unit") example names: the first column (an average's, without
    "of <run>"), and the unit its name says (delay_ps: ps; unit(delay_ps, "s") scaled ps delays by 10¹²: review of
    0.3.64), else the base of the unit asked."""
    from .imports import split_unit
    first = _split_group(what)[0].split(" of ")[0].strip() or what
    named = split_unit(first.split(".")[-1])[1]
    try:
        if named:
            units.converter(named, asked)
            return first, units.spelled(named)
    except (units.UnitError, ValueError, ZeroDivisionError):
        pass
    parts = units.split(asked)
    return first, parts[1] if parts else asked


def assumed_as(own: Optional[str], asked: str) -> bool:
    """Whether values in own, drawn in the unit asked, are in it only by assume_unit: they have no unit Kelvin knows,
    or one that can't be shown in it. Their axis then says the unit is assumed: a figure never carries a unit as fact
    that its values were only taken to be in (Kenji, W041)."""
    asked = str(asked or "").strip()
    if not asked or units.arbitrary(asked):
        return False
    if not own:
        return True
    try:
        units.converter(own, asked)
    except (units.UnitError, ValueError, ZeroDivisionError):
        return True
    return False


def _size_check(values: Any, asked: str, what: str) -> str:
    """A word where values with no unit, taken in a prefixed unit as they are, read as if in its base: 3.6e-06 taken
    as µV is 3.6 µV as V (Kenji's lock-in columns, F163); "" where they don't, or no values were given."""
    parts = units.split(asked)
    if values is None or parts is None or not parts[0]:
        return ""
    np = _np()
    try:
        v = np.asarray(values, dtype=float).ravel()
    except (TypeError, ValueError):
        return ""
    v = np.abs(v[np.isfinite(v)])
    big = float(v.max()) if v.size else 0.0
    as_base = big * 10.0 ** -parts[0]
    if not big or 1e-3 <= big < 1e4 or not 1e-3 <= as_base < 1e4:
        return ""
    from .cards import num
    return ("check: taken as %s, %s reaches %s %s; were its values in %s, they would reach %s %s (unit(%s, \"%s\") "
            "converts them)" % (asked, what, num(big), asked, parts[1], num(as_base), asked,
                                _split_group(what)[0] if what else "x", parts[1]))


def in_unit(values: Any, own: Optional[str], asked: str, what: str, notes: List[str], assume: bool = False,
            why: str = "", spread: bool = False, by: str = "") -> Tuple[Any, Optional[str]]:
    """Values in the unit a tool was asked for, and that unit (conversion decides it). spread: a difference of values
    (an error bar, a sigma), which a scale's zero never moves: 2 K of error is 2 °C of it."""
    scale, offset, unit = conversion(own, asked, what, notes, assume, why, None if spread else values, by)
    if scale == 1.0 and (spread or not offset):
        return values, unit
    return values * scale + (0.0 if spread else offset), unit


def _row_of(row: Any, n: int) -> int:
    try:
        r = int(row)
    except (TypeError, ValueError):
        raise ToolError("row is a point's number, 0…%d" % (n - 1))
    if not 0 <= r < n:
        raise ToolError("row must be 0…%d" % (n - 1))
    return r


def _context(src: Source) -> Dict[str, Any]:
    """The run's context as its analysis kept it (context.RunContext.as_dict): its x and what leads."""
    c = (src.rec.analysis or {}).get("context") if isinstance(src.rec.analysis, dict) else None
    return c if isinstance(c, dict) else {}


def _run_type(src: Source) -> str:
    """The run's experiment type as its analysis decided it (context.build_context), else as the run states it or its
    pulse protocol says (a run analysed before Kelvin kept its context)."""
    from . import analysis_recipes
    from .context import stated
    kept = _context(src).get("type")
    if isinstance(kept, str) and kept:
        return kept
    told = stated(src.rec.meta).get("type")
    if told in analysis_recipes.RECIPES:
        return told
    return analysis_recipes.PROTOCOLS.get(str(src.rec.meta.get("protocol") or ""), "")


def _default_x(src: Source, y: str) -> str:
    """A curve's x when none is given: an import's y against the column its analysis told it against (its swept
    field or temperature, never the clock its file kept: a "parabola" of an R(T) file's temperature against its time
    gave a vertex at -54 kK, Ngozi), else the innermost swept axis, else each point's time."""
    if src.rec.meta.get("imported"):
        told = next((s.get("x") for s in (src.rec.analysis or {}).get("series") or [] if s.get("y") == y
                     and not s.get("group") and s.get("kind") != "tracking"), None)
        x = (_context(src).get("x") or {}).get("key")
        for c in (told, x):
            if c and c in src.table.numbers and c != y:
                return src.converted[c].key if c in src.converted else c
    x = src.axes[-1] if src.axes else "t"
    return src.converted[x].key if x in src.converted else x   # a stage's delay in ps, as declared (Kenji)


def _default_y(src: Source) -> str:
    """A curve's y when none is given: the reading the run's analysis led with where it is a column of numbers that
    isn't the x (an import's resistance, not the temperature its file listed first), else the first reading."""
    if not src.rec.meta.get("imported"):
        return src.scalars[0] if src.scalars else ""
    lead = next((s.get("y") for s in (src.rec.analysis or {}).get("series") or [] if s.get("lead")), None) \
        if isinstance(src.rec.analysis, dict) else None
    x = (_context(src).get("x") or {}).get("key")
    if lead and lead in src.scalars and lead != x:
        return lead
    return next((c for c in src.scalars if c != x), src.scalars[0] if src.scalars else "")


def default_group(src: Source, x: str) -> str:
    """What the Analysis pane draws a run per when its spec leaves group out: a map a curve per value of its outer axes
    (the swept axes x doesn't use; all but the innermost when it uses none), anything else one curve ("")."""
    try:
        used = set(expr.names_in(x)) & set(src.axes)
    except expr.ExprError:
        used = set()
    return ", ".join([a for a in src.axes if a not in used] if used else src.axes[:-1])


def _split_group(group: str) -> List[str]:
    """A group's columns: several are comma-separated (a comma inside brackets is an expression's)."""
    parts, depth, part = [], 0, ""
    for ch in group:
        depth += 1 if ch in "([" else -1 if ch in ")]" else 0
        if ch == "," and depth == 0:
            parts.append(part)
            part = ""
        else:
            part += ch
    return [p.strip() for p in parts + [part] if p.strip()]


def groups(src: Source, group: str, mask: Any) -> List[Tuple[str, Any]]:
    """One curve per value of the group's column (per set of values, for several, comma-separated), in the order they
    were measured: (its label, "magnet.B = 1 T", its points' indices)."""
    np = _np()
    cols = [(k,) + tuple(src.quantity(k)[:2]) for k in _split_group(group)]
    ok = mask.copy()
    for _, v, _ in cols:
        ok &= np.isfinite(v)
    at = np.flatnonzero(ok)
    if not at.size:
        return []
    values = np.column_stack([v[at] for _, v, _ in cols]) + 0.0   # -0.0 is 0
    _, first, inverse = np.unique(values, axis=0, return_index=True, return_inverse=True)
    inverse = inverse.reshape(-1)
    counts = np.bincount(inverse, minlength=first.size)
    ends = np.cumsum(counts)
    members = np.argsort(inverse, kind="stable")   # each group's points together, in the order measured
    order = list(np.argsort(first, kind="stable"))
    picked = [at[members[ends[g] - counts[g]:ends[g]]] for g in order]
    # each column's values in one prefix, to the figures that tell them apart (units.axis_texts)
    texts = [units.axis_texts([float(v[idx[0]]) for idx in picked], unit or "", own=k in src.axes)
             for k, v, unit in cols]
    return [(", ".join("%s = %s" % (k, t[n]) for (k, _, _), t in zip(cols, texts)), idx)
            for n, idx in enumerate(picked)]


MAX_TRACES = 50     # a trace column's rows drawn a curve each
MAX_REPEATS = 2000  # a trace's rows averaged into one curve, at most (more are said, never dropped unsaid)


class Piece(NamedTuple):
    """One curve: its label (what sets it apart: "vna.power = -40 dBm", "" for the run's one), x, y, error bars, a
    trace's row, and a column's points (their indices in the run); an averaged curve's repeats at each x (n) and the
    rows or points of its first run (Picked.src) it was made of (rows)."""
    label: str
    x: Any
    y: Any
    err: Any
    row: Optional[int]
    idx: Any
    n: Any = None
    rows: Any = None


class Repeats(NamedTuple):
    """One averaged curve's repeats before they are averaged (resolve's average): what sets the curve apart (key: the
    other axes' names and values, which match it with the same curve of another run; label), each repeat's x and y,
    and the run's rows (a trace's) or points they are."""
    key: Tuple[Any, ...]
    label: str
    xs: List[Any]
    ys: List[Any]
    rows: List[int]


@dataclass
class Picked:
    """The curves a spec picks from one run (resolve), or averaged from several (pick): its x and y, their units
    (None: can't be told, why says why) and each curve; the runs they were taken from, and an average's repeats
    before _mean averages them."""
    src: Source
    trace: bool
    xn: str
    yn: str
    xu: Optional[str]
    yu: Optional[str]
    pieces: List[Piece]
    group: str = ""
    why_x: str = ""
    why_y: str = ""
    notes: List[str] = field(default_factory=list)
    runs: List[str] = field(default_factory=list)
    repeats: List[Repeats] = field(default_factory=list)


def _row_labels(src: Source, rows: Sequence[int], group: str) -> List[str]:
    """Each of a trace's rows named by the run's axes there (and its repeat, in a repeated sweep), or by the column
    given; rows still named alike are told apart by their row."""
    from .cards import num
    keys = src.axes if group in ("", "outer") else _split_group(group)
    named = [(k,) + tuple(src.quantity(k)[:2]) for k in keys]
    repeats = [src.quantity(a["key"]).values for a in src.cols.get("axes") or [] if a.get("kind") == "repeat"
               and group in ("", "outer") and a["key"] in src.table.numbers]
    repeats = [r for r in repeats if len({float(r[i]) for i in rows[:MAX_TRACES]}) > 1]   # drawn more than once
    # each axis's values in one prefix, to the figures that tell them apart (units.axis_texts)
    texts = [units.axis_texts([float(v[i]) for i in rows], u or "", own=k in src.axes) for k, v, u in named]
    labels = [", ".join(["%s = %s" % (k, t[n]) for (k, _, _), t in zip(named, texts)] +
                        ["repeat %s" % num(float(r[i])) for r in repeats]) or "row %d" % i for n, i in enumerate(rows)]
    alike = {lab for lab in labels if labels.count(lab) > 1}
    return [lab + (" (row %d)" % i if lab in alike else "") for lab, i in zip(labels, rows)]


def _spread(src: Source, rows: Sequence[int]) -> str:
    """What a trace's rows are, by the run's outer axes, for saying what a where could pick."""
    labels = _row_labels(src, rows, "")
    if len(labels) <= 6:
        return "its rows: " + "; ".join("%d: %s" % (i, lab) for i, lab in zip(rows, labels))
    return "its rows: %d: %s … %d: %s" % (rows[0], labels[0], rows[-1], labels[-1])


def average_points(x: Any, y: Any) -> Tuple[Any, Any, Any, Any]:
    """The points at each x averaged, as a repeated sweep's repeats are: (each x, the mean there, its standard error,
    sd/√n with n - 1 in the sd, and n), x ascending. Points are at the same x when they match to 1e-9 of the values'
    size: a set value repeats exactly, a reading taken as it moved never does (no average there). The one place
    repeats are averaged: plot_runs and fit_run (average), across a run's repeats, several runs or columns."""
    np = _np()
    x, y = np.asarray(x, dtype=float).ravel(), np.asarray(y, dtype=float).ravel()
    ok = np.isfinite(x) & np.isfinite(y)
    x, y = x[ok], y[ok]
    if not x.size:
        return x, y, y, np.zeros(0, dtype=int)
    order = np.argsort(x, kind="stable")
    xs, ys = x[order], y[order]
    tol = 1e-9 * max(float(np.ptp(xs)), float(np.abs(xs).max()), 1e-300)
    starts = np.r_[0, np.flatnonzero(np.diff(xs) > tol) + 1]
    counts = np.diff(np.r_[starts, xs.size])
    mean = np.add.reduceat(ys, starts) / counts
    ux = np.add.reduceat(xs, starts) / counts
    ss = np.add.reduceat((ys - np.repeat(mean, counts)) ** 2, starts)
    with np.errstate(invalid="ignore", divide="ignore"):
        se = np.where(counts > 1, np.sqrt(ss / np.maximum(counts - 1, 1)) / np.sqrt(counts), np.nan)
    return ux, mean, se, counts


def _averaged(label: str, xs: Sequence[Any], ys: Sequence[Any], what: str, notes: List[str]) -> Piece:
    """One curve's points (several repeats' together) averaged at each x (average_points), x values only one repeat
    has left out, said."""
    np = _np()
    ux, mean, se, n = average_points(np.concatenate([np.asarray(v, dtype=float).ravel() for v in xs]),
                                     np.concatenate([np.asarray(v, dtype=float).ravel() for v in ys]))
    keep = n > 1
    if not keep.any():
        raise ToolError("%s%s has no x value measured more than once: nothing to average (a repeated sweep, several "
                        "runs or several columns at the same x values; a reading taken as it moved never repeats "
                        "exactly: average against the setting swept)" % (what, " (%s)" % label if label else ""))
    lo, hi = int(n[keep].min()), int(n[keep].max())
    notes.append("%s%s: the mean of %s at each of its %d x values, with its standard error (sd/√n) as error bars%s" % (
        what, " (%s)" % label if label else "", "%d repeats" % lo if lo == hi else "%d to %d repeats" % (lo, hi),
        int(keep.sum()), "; %d x values only one repeat has are left out" % int((~keep).sum()) if (~keep).any()
        else ""))
    return Piece(label, ux[keep], mean[keep], se[keep], None, None, n[keep])


def _repeats(src: Source) -> List[str]:
    return [a["key"] for a in src.cols.get("axes") or [] if a.get("kind") == "repeat" and a["key"] in src.table.numbers]


def _same(v: float) -> float:
    """A setting's value as it matches the same setting of another run (-0.0 is 0, a last digit's noise none)."""
    return float("%.12g" % (float(v) + 0.0))


def _passes(what: str, src: Source) -> None:
    """Refused: an average one of whose repeats came by a setting twice (a sweep there and back, or values listed
    twice): its two ways are no repeats of each other, and averaged they hid a hysteresis and were called repeats. One
    repeat is the points alike in the run's repeat, the whole run when it has none (back: true without repeat: was
    averaged as 2 repeats, 0.3.62's review)."""
    raise ToolError("%s of %s: an x value comes more than once in one repeat (a sweep there and back%s): average each "
                    "way apart (where)" % (what, src.run_id, "" if _repeats(src) else "; a run without repeat: is one "
                                           "repeat"))


def _one_pass(src: Source, what: str, x: Any, y: Any, idx: Any) -> None:
    """A column's points of one curve, each x once in each repeat (_passes)."""
    np = _np()
    reps = [src.table.numbers[r][idx] for r in _repeats(src)]
    if reps:
        _, which = np.unique(np.column_stack(reps) + 0.0, axis=0, return_inverse=True)
        which = which.reshape(-1)
    else:
        which = np.zeros(len(idx), dtype=int)
    for k in np.unique(which):
        n = average_points(x[which == k], y[which == k])[3]
        if n.size and int(n.max()) > 1:
            _passes(what, src)


def _key_of(src: Source, keys: Sequence[str], at: int) -> Tuple[Any, ...]:
    return tuple((k, _same(src.quantity(k).values[at])) for k in keys)


def resolve(src: Source, x: str = "", y: str = "", where: str = "", row: Any = None, group: Optional[str] = "",
            errors: str = "", one: bool = False, tool: str = "", lenient: bool = False, assume: bool = False,
            average: bool = False) -> Picked:
    """The curves a spec picks from a run, as fit_run, plot_runs, compute's caller and the Analysis pane all pick them:
    the run's rows (where, row, group), then a trace (one curve per row picked) or its columns (one curve per value of
    group), each named. where on a trace picks its rows: a curve each, or, where the tool needs one (one: fit_run), an
    error naming them; nothing meeting it is an error, never the last row drawn under its label (Priya's -40 dBm
    curve, 0.3.60). A key the branch can't use is an error, never ignored (lenient: a saved figure's, drawn again, is
    left out and said: the Kelvin that drew it took no notice of it). group None: the run's default (a map a curve per
    value of its outer axes: default_group). Error bars are in y's own unit, converted from theirs as fit_run's sigma
    is (in_unit; assume: as they are where they can't be). average: each curve's points averaged at each x
    (average_points), a repeated sweep's repeats together: a column's per value of the outer axes other than the
    repeat, a trace's rows alike but for their repeat; its error bars the standard error (_mean, as pick averages
    several runs or columns)."""
    picked = _picked(src, x, y, where, row, group, errors, one, tool, lenient, assume, average)
    return _mean([picked], one, tool, assume) if average else picked


def _picked(src: Source, x: str, y: str, where: str, row: Any, group: Optional[str], errors: str, one: bool,
            tool: str, lenient: bool, assume: bool, average: bool) -> Picked:
    """resolve's curves; with average, each curve's repeats, not yet averaged (Picked.repeats)."""
    np = _np()
    x, y, where, errors = (str(v or "").strip() for v in (x, y, where, errors))
    x, y = src.header_of(x), src.header_of(y)   # delay_ps, as its file's header wrote it: the column delay in ps
    group = None if group is None else str(group).strip()
    row = None if row is None or row == "" else row
    tool = tool or "this tool"
    left: List[str] = []
    if (y and y in src.traces) or (not y and src.traces and (row is not None or not src.scalars)):
        key = y or src.traces[0]
        xn = "frequency" if src.x_units.get(key) == "Hz" else "x"
        if x and x not in (xn, "x", key + ".x") and lenient:
            left.append("x %s" % x)
        elif x and x not in (xn, "x", key + ".x"):
            raise ToolError("x doesn't apply to %s, a trace: it is drawn against its own %s (row or where picks its "
                            "point)" % (key, xn))
        if errors and lenient:
            left.append("errors %s" % errors)
        elif errors:
            raise ToolError("errors don't apply to %s, a trace (one number per sample: sigma)" % key)
        sizes = src.table.sizes[key]
        have = [i for i, s in enumerate(sizes) if s]
        if not have:
            raise ToolError("%s has no %s trace yet" % (src.run_id, key))
        mask = src.mask(where) if where else None
        if average and row is not None:
            raise ToolError("average takes a trace's rows together (its repeats): pick them with where, not row")
        if row is not None:
            r = _row_of(row, len(sizes))
            if r not in have:
                raise ToolError("%s has no %s trace at row %d" % (src.run_id, key, r))
            if mask is not None and not mask[r]:
                meet = [i for i in have if mask[i]]
                raise ToolError("row %d of %s doesn't meet where %s (%s)" % (
                    r, src.run_id, where, "rows that do: %s" % ", ".join(map(str, meet[:12])) if meet else
                    "no row does"))
            picked = [r]
        elif mask is not None:
            picked = [i for i in have if mask[i]]
            if not picked:
                raise ToolError("no row of %s with a %s trace meets where %s (%s)" % (src.run_id, key, where,
                                                                                      _spread(src, have)))
        else:
            picked = have if group or average else have[-1:]
        if average:
            return _trace_repeats(src, key, xn, picked, group or "", _left_out(src, left))
        labels = _row_labels(src, picked[:MAX_TRACES], group or "")
        if one and len(picked) > 1:
            raise ToolError("where %s picks %d rows of %s's %s (%s): %s takes one trace: give row, or a where that "
                            "picks one" % (where, len(picked), src.run_id, key, "; ".join(
                                "%d: %s" % (i, lab) for i, lab in zip(picked[:6], labels[:6])) +
                                ("; …" if len(picked) > 6 else ""), tool))
        pieces: List[Piece] = []
        xu: Optional[str] = ""
        yu: Optional[str] = ""
        for i, label in zip(picked[:MAX_TRACES], labels):
            xv, yv, xu, yu, _ = src.trace(key, i)
            pieces.append(Piece(label, xv, yv, None, i, None))
        notes = _left_out(src, left)
        if len(picked) > MAX_TRACES:
            notes.append("%s: the first %d of its %d traces (where picks others)" % (key, MAX_TRACES, len(picked)))
        if len(pieces) == 1:
            notes.append("%s of %s: the trace at row %d%s" % (key, src.run_id, picked[0], " (%s)" % labels[0]
                                                               if not labels[0].startswith("row ") else ""))
        return Picked(src, True, xn, key, xu, yu, pieces, group or "", notes=notes, runs=[src.run_id])
    if row is not None and lenient:
        left.append("row %s" % row)
    elif row is not None:
        raise ToolError("row picks a trace's point; %s is a column of numbers: pick its points with where" %
                        (y or src.run_id + "'s first reading"))
    yn = y or _default_y(src)
    if not yn:
        raise ToolError("%s measured no scalar column: say y (a column or an expression)" % src.run_id)
    xn = x or _default_x(src, yn)
    qx, qy = src.quantity(xn), src.quantity(yn)
    err = None
    if errors:   # in y's own unit, from theirs, as fit_run's sigma (dx in µV on a V curve was drawn 10^6 too long)
        qe = src.quantity(errors)
        err, _ = in_unit(qe.values, qe.unit if qe.unit or qe.unit is None else qy.unit, qy.unit or "", "errors %s"
                         % errors, [], assumes(assume, "errors"), qe.why, spread=True)
    mask = src.mask(where)
    if where and not mask.any():
        raise ToolError("no points of %s meet where %s (of %d)" % (src.run_id, where, src.table.n))
    if average and errors:
        raise ToolError("errors don't go with average: its error bars are the standard error of the mean")
    if group == "outer":
        group = src.axes[0] if len(src.axes) > 1 else ""
    elif group is None or (average and not group):   # averaged per setting of the other axes, never across them
        group = default_group(src, xn)
    parts = groups(src, group, mask) if group else [("", np.flatnonzero(mask))]
    if one and len(parts) > 1:
        raise ToolError("%s takes one curve; %s makes %d%s" % (tool, group, len(parts), ": pick one with where"
                                                                 if average else ""))
    if average:   # each curve's repeats, checked here, averaged by _mean with those of other runs or columns
        keys = _split_group(group) if group else []
        sets = []
        for label, idx in parts:
            _one_pass(src, yn, qx.values[idx], qy.values[idx], idx)
            sets.append(Repeats(_key_of(src, keys, int(idx[0])) if len(idx) else (), label, [qx.values[idx]],
                                [qy.values[idx]], list(idx)))
        return Picked(src, False, xn, yn, qx.unit, qy.unit, [], group, qx.why, qy.why, _left_out(src, left),
                      [src.run_id], sets)
    pieces = [Piece(label, qx.values[idx], qy.values[idx], err[idx] if err is not None else None, None, idx)
              for label, idx in parts]
    return Picked(src, False, xn, yn, qx.unit, qy.unit, pieces, group, qx.why, qy.why, _left_out(src, left),
                  [src.run_id])


def _left_out(src: Source, left: List[str]) -> List[str]:
    return ["%s: left out %s, which the Kelvin that drew it first took no notice of" % (src.run_id, ", ".join(left))
            ] if left else []


def _trace_repeats(src: Source, key: str, xn: str, rows: Sequence[int], group: str, notes: List[str]) -> Picked:
    """A trace's rows as an average's repeats: rows alike in the run's swept axes (or in group's columns) but for their
    repeat are one curve's, sample by sample at matching x; two alike in their repeat too came by one setting twice
    (_passes). Every repeat is taken, up to MAX_REPEATS, said beyond (the first 50 were, unsaid: 0.3.62's review)."""
    keys = _split_group(group) if group and group != "outer" else src.axes
    named = [(k, src.quantity(k)) for k in keys]
    reps = [src.table.numbers[r] for r in _repeats(src)]
    by: Dict[Tuple[float, ...], List[int]] = {}
    for i in rows:
        by.setdefault(tuple(float(q.values[i]) for _, q in named), []).append(i)
    sets: List[Repeats] = []
    xu: Optional[str] = ""
    yu: Optional[str] = ""
    texts = [units.axis_texts([vals[j] for vals in by], q.unit or "", own=k in src.axes)
             for j, (k, q) in enumerate(named)]
    for n, (values, members) in enumerate(by.items()):
        label = ", ".join("%s = %s" % (k, t[n]) for (k, _), t in zip(named, texts))
        passes = [tuple(float(r[i]) for r in reps) for i in members]
        if len(set(passes)) < len(passes):
            _passes("%s%s" % (key, " (%s)" % label if label else ""), src)
        use = members[:MAX_REPEATS]
        if len(members) > MAX_REPEATS:
            notes.append("%s%s: the first %d of its %d repeats averaged" % (key, " (%s)" % label if label else "",
                                                                         MAX_REPEATS, len(members)))
        traces = [src.trace(key, i) for i in use]
        xu, yu = traces[0][2], traces[0][3]
        sets.append(Repeats(tuple((k, _same(v)) for k, v in zip(keys, values)), label, [t[0] for t in traces],
                            [t[1] for t in traces], list(use)))
    return Picked(src, True, xn, key, xu, yu, [], group, notes=notes, runs=[src.run_id], repeats=sets)


def _mean(parts: List[Picked], one: bool, tool: str, assume: bool = False, what: str = "") -> Picked:
    """The one place an average is made, of one run's repeats or of several runs' or columns' (pick): each part's
    curves' repeats, in the first part's units (in_unit), put together by what sets each curve apart (its other axes'
    values: per value of them, never across: two runs of a field sweep once gave B = 0 T and 1 T as repeats), then
    averaged at each x (average_points) with their standard error."""
    np = _np()
    first = parts[0]
    notes: List[str] = []
    by: Dict[Tuple[Any, ...], Tuple[str, List[Any], List[Any], List[int]]] = {}
    for p in parts:
        if p.trace != first.trace:
            raise ToolError("%s is a trace and %s a column of numbers: they are no repeats of each other" % (
                (first.yn, p.yn) if first.trace else (p.yn, first.yn)))
        if p.xn != first.xn:   # each run's own default x: never one run's points matched on another's axis
            raise ToolError("%s of %s is against %s, of %s against %s: say x" % (
                first.yn, first.src.run_id, first.xn, p.src.run_id, p.xn))
        # each in the first's units, a temperature in °C beside one in K with its zero (conversion)
        kx, cx, _ = conversion(p.xu, first.xu or "", "%s of %s" % (p.xn, p.src.run_id), notes, assumes(assume, "x"),
                               p.why_x)
        ky, cy, _ = conversion(p.yu, first.yu or "", "%s of %s" % (p.yn, p.src.run_id), notes, assumes(assume, "y"),
                               p.why_y)
        for r in p.repeats:
            label, xs, ys, rows = by.setdefault(r.key, (r.label, [], [], []))
            xs += [np.asarray(v, dtype=float) * kx + cx for v in r.xs]
            ys += [np.asarray(v, dtype=float) * ky + cy for v in r.ys]
            if p is first:   # Piece.rows: the first run's, at which its columns are read (a power swept)
                rows += r.rows
    what = what or first.yn
    pieces = [_averaged(label, xs, ys, what, notes)._replace(rows=rows) for label, xs, ys, rows in by.values()]
    if not pieces:
        raise ToolError("%s: no points to average" % what)
    if one and len(pieces) > 1:
        raise ToolError("%s takes one curve; the average makes %d (%s): pick one with where" % (
            tool, len(pieces), "; ".join(p.label for p in pieces[:4]) + ("; …" if len(pieces) > 4 else "")))
    runs = list(dict.fromkeys(p.src.run_id for p in parts))
    said: List[str] = []
    if len(parts) > 1:
        columns = len(parts) // len(runs)
        said.append("averaged: %s, %s together" % (", ".join(runs), "%d columns" % columns if len(runs) == 1 else
                                                   "%d runs" % len(runs) if columns == 1 else
                                                   "%d runs of %d columns, %d" % (len(runs), columns, len(parts))))
    return Picked(first.src, first.trace, first.xn, what, first.xu, first.yu, pieces, first.group, first.why_x,
                  first.why_y, list(dict.fromkeys(said + [n for p in parts for n in p.notes] + notes)), runs)


def _run_names(run: Any) -> List[str]:
    """A curve's run: one id, or several (a list, or ids separated by commas) to average."""
    items = run if isinstance(run, (list, tuple)) else str(run or "last").split(",")
    return [str(r).strip() for r in items if str(r).strip()] or ["last"]


def pick(rt: Any, run: Any, x: str = "", y: str = "", where: str = "", row: Any = None, group: Optional[str] = "",
         errors: str = "", one: bool = False, tool: str = "", lenient: bool = False, assume: bool = False,
         average: bool = False) -> Picked:
    """resolve for one run, or, with average, the same column of several runs or several columns of one run (y: a, b,
    c), each one repeat (a repeated sweep its own several), averaged as one run's repeats are: each picked and checked
    as resolve picks them, then put together and averaged by _mean, in the first's units. A run or a column named
    twice is refused: it is no repeat of itself."""
    runs = _run_names(run)
    ys = _split_group(str(y or "")) if average else [y]
    if len(runs) == 1 and len(ys) <= 1:
        return resolve(Source(rt, runs[0]), x, y, where, row, group, errors, one, tool, lenient, assume, average)
    if not average:
        raise ToolError("several runs or columns are averaged (average: true); to overlay them, give a curve each")
    if errors:
        raise ToolError("errors don't go with average: its error bars are the standard error of the mean")
    sources = [Source(rt, name) for name in runs]
    ids = [s.run_id for s in sources]
    for named, what in ((ids, "run"), (ys, "column")):
        twice = [v for v in dict.fromkeys(named) if named.count(v) > 1]
        if twice:   # "run: [back, back]" was averaged as 2 to 4 repeats
            raise ToolError("%s %s named twice: each %s is one repeat (or its own repeats), named once" % (
                what, ", ".join(map(str, twice)), what))
    parts = [_picked(s, x, one_y, where, row, group, "", False, tool, lenient, assume, True)
             for s in sources for one_y in ys or [""]]
    return _mean(parts, one, tool, assume, ", ".join(ys) if len(ys) > 1 else "")

# ------------------------------------------------------------------ fit_run


def _numbers(v: Any, what: str) -> Any:
    np = _np()
    try:
        return np.asarray([float("nan") if x is None else float(x) for x in v], dtype=float)
    except (TypeError, ValueError):
        raise ToolError("%s must be a list of numbers" % what)


@dataclass
class _Ask:
    """What fit_run was asked, as each curve it fits takes it."""
    model: str
    key: str
    sigma: Any
    start: Optional[Dict[str, Any]]
    fix: Optional[Dict[str, Any]]
    bounds: Optional[Dict[str, Any]]
    x_range: Optional[Sequence[Any]]
    phase: str
    where: str
    x_unit: str
    y_unit: str
    assume: bool
    average: bool
    seeds: Tuple[Dict[str, Any], ...] = ()   # more starts: each_row's cleanest row's fit


@dataclass
class _Points:
    """One curve's points as a fit takes them: in the units asked (by the factors kx, ky, and the offsets cx, cy of a
    temperature's other zero), windowed, with their sigma and phase; the trace's row, the column's points (idx), the
    run's columns for an expression model; what was said."""
    x: Any
    y: Any
    sig: Any
    ph: Any
    pu: str
    xu: Optional[str]
    yu: Optional[str]
    kx: float
    ky: float
    idx: Any
    row: Optional[int]
    columns: Sequence[str]
    notes: List[str]
    cx: float = 0.0
    cy: float = 0.0
    cross_ph: Any = None   # a resonator fitted on |S21| alone: the run's own phase beside it, to compare (_s21_fit)


def fit_run(rt: Any, run_id: Any = "last", model: str = "", x: str = "", y: str = "", where: str = "",
            sigma: Any = None, start: Optional[Dict[str, Any]] = None, fix: Optional[Dict[str, Any]] = None,
            bounds: Optional[Dict[str, Any]] = None, x_range: Optional[Sequence[Any]] = None,
            row: Optional[int] = None, phase: str = "", name: str = "", keep: Optional[bool] = None,
            x_values: Optional[Sequence[Any]] = None, y_values: Optional[Sequence[Any]] = None,
            x_unit: str = "", y_unit: str = "", assume_unit: bool = False, average: bool = False,
            each_row: bool = False, x_label: str = "", y_label: str = "", from_runs: Any = None
            ) -> Tuple[Optional[bytes], str]:
    """The fit_run tool: (a picture of the fit and its residuals, the fit in words). keep: None keeps it unless it
    failed; True keeps even a failed fit (marked failed); False only looks. assume_unit: values whose unit can't be
    told, or can't be shown in x_unit or y_unit, are taken to be in them as they are (in_unit). average: the points
    averaged at each x, a repeated sweep's repeats (or several runs, run_id "a, b", or columns, y "a, b": pick), fitted
    with their standard error as sigma. each_row: the model fitted to each row picked (a power sweep's traces), the
    rows' results in a table and, for a resonator, its Qi against its photon number with the tls fit of it. x_label,
    y_label: the picture's axes as the person names them (numbers given are otherwise named by x and y: Haines, Q228).
    x_values, y_values: numbers given (named by x and y), kept with their fit as a run of their own, marked computed
    from from_runs (_keep_values), so reports and the notebook's number check can cite it."""
    from . import plotting
    x_label, y_label = (plotting.markup(str(t)) if t else "" for t in (x_label, y_label))
    from . import fitting
    if not str(model or "").strip():
        raise ToolError("say which model: %s, or an expression in x such as a*exp(-x/tau) + c" %
                        ", ".join(fitting.MODELS))
    model = str(model).strip()
    told: List[str] = []
    if x_values is not None and y_values is not None:
        # numbers given have no unit but the one the person says: in x_unit, else in the unit their label names, said
        for axis_, label_ in (("x", x_label), ("y", y_label)):
            named = units.label_claims(label_) if label_ and not (x_unit if axis_ == "x" else y_unit) else None
            if named and not units.arbitrary(named):
                told.append("%s_values are taken to be in %s, as %s_label says" % (axis_, named, axis_))
                x_unit, y_unit = (named, y_unit) if axis_ == "x" else (x_unit, named)
    ask = _Ask(model, fitting.ALIASES.get(model.lower(), model.lower()), sigma, start, fix, bounds, x_range, phase,
               where, x_unit, y_unit, bool(assume_unit), bool(average))
    if x_values is not None or y_values is not None:   # numbers given, not a run's (Hc2 against T from several runs)
        if x_values is None or y_values is None:
            raise ToolError("give both x_values and y_values")
        if average or each_row:
            raise ToolError("average and each_row work on a run's points; x_values and y_values are fitted as given")
        said_run = []
        if str(run_id or "").strip() not in ("", "last") and not from_runs:
            # a run named beside values given is where they came from: ignored, the fit said "from values given" and
            # its provenance "from no run named" (Prof. Haines, F337)
            from_runs = str(run_id).strip()
            said_run = ["run_id %s with x_values: the values are taken as that run's results (from_runs)" % from_runs]
        xv, yv = _numbers(x_values, "x_values"), _numbers(y_values, "y_values")
        sig = _numbers(sigma, "sigma") if isinstance(sigma, (list, tuple)) else sigma
        pts = _Points(xv, yv, sig, None, "", units.spelled(x_unit), units.spelled(y_unit), 1.0, 1.0, None, None, (),
                      [])
        from .imports import header_key
        # named as an import's columns are (T in K is temperature), never i or t, each point's number and time
        xn, yn = (header_key(n, units.spelled(u), d) if str(n or "").strip() else d
                  for n, u, d in ((x, x_unit, "x"), (y, y_unit, "y")))
        xn, yn = ("%s_%s" % (d, n) if n in ("i", "t") else n for n, d in ((xn, "x"), (yn, "y")))
        if yn == xn:
            yn = yn + "_2"
        given = _label_units(x_label, y_label, x_unit, y_unit, xn, yn, ask.assume)
        m, result, notes = _fit_points(rt, ask, None, None, None, pts, xn, yn)
        lines = fitting.fit_text(result, "%s vs %s" % (yn, xn), _asked(ask)) + [
            "note: " + n for n in told + notes + said_run + _taken(given, (xn, yn))]
        if rt is not None and keep is not False:   # (no lab: a fit worked out only)
            why = _not_kept(result, keep)
            lines.append("not kept: " + why if why else _keep_values(rt, m, result, name, ask, pts, xn, yn, from_runs))
        return _fit_picture(m, result, x_label or xn, y_label or yn, "", lines, given=given), "\n".join(lines)
    if each_row and row is not None:
        raise ToolError("each_row fits every row: leave row out (where picks some)")
    # the rows and the curve as plot_runs and the Analysis pane pick them (resolve): a run that measured only a trace
    # (Priya's S21) fits that trace; where on a trace picks its row, and one that picks several says so
    picked = pick(rt, run_id, x, y, where, row, "outer" if each_row else "", "", one=not each_row, tool="fit_run",
                  assume=bool(assume_unit), average=bool(average))
    if each_row:
        return _each_row(rt, ask, picked, name, keep)
    src, piece = picked.src, picked.pieces[0]
    xn, yn = picked.xn, picked.yn
    # a label in a unit on a scale with another zero (T (K) over °C) is fitted in it: a picture's axis converts by a
    # divisor alone, never by an offset
    for axis_, label_, own_u in (("x", x_label, picked.xu), ("y", y_label, picked.yu)):
        named = units.label_claims(label_) if label_ and own_u and not getattr(ask, axis_ + "_unit") else None
        if named and not units.arbitrary(named):
            try:
                offset = units.converter(own_u, named)[1]
            except units.UnitError:
                offset = 0.0
            if offset:
                setattr(ask, axis_ + "_unit", named)
    # a label checked before the fit is kept: one its values can't be shown in is refused, never drawn after it
    given = _label_units(x_label, y_label, ask.x_unit or picked.xu, ask.y_unit or picked.yu, xn, yn, ask.assume)
    pts = _points(src, picked, piece, ask)
    m, result, notes = _fit_points(rt, ask, src, picked, piece, pts, xn, yn)
    notes = picked.notes + notes
    lines = ["%s:" % src.run_id] + fitting.fit_text(result, "%s vs %s" % (yn, xn), _asked(ask)) + [
        "note: " + n for n in notes + _taken(given, (xn, yn))]   # the picture's, not kept with the fit
    if keep is not False:   # one rule keeps a fit (_not_kept), the run's, each row's and values given alike
        why = _not_kept(result, keep)
        lines.append("not kept: " + why if why else _keep_fit(rt, src, m, result, name, _spec(ask, picked, pts, notes)))
    # an H field in Oe fitted in T is μ0H, named so on its axis as plot_runs names it (Ngozi, F200)
    x_shown = "μ0·%s" % xn if picked.xu and x_unit and units.via_mu0(picked.xu, x_unit) else xn
    # values taken in a unit by assume_unit: its picture says "assumed", as plot_runs' does (Kenji, 'Lock-in X (V)')
    guess = tuple(ask.assume and assumed_as(own, g or a) for own, g, a in (
        (picked.xu, given[0], ask.x_unit), (picked.yu, given[1], ask.y_unit)))
    return _fit_picture(m, result, x_label or x_shown, y_label or yn, src.run_id, lines, given=given,
                        assumed=guess), "\n".join(lines)


def _asked(ask: _Ask) -> Tuple[str, ...]:
    """The units fit_run was asked for with a prefix (µW, ps): its values in them are said in them (fit_text)."""
    named = [units.spelled(u) for u in (ask.x_unit, ask.y_unit) if u]
    return tuple(u for u in named if (units.split(u) or (0, ""))[0])


def _label_units(x_label: str, y_label: str, xu: Optional[str], yu: Optional[str], xn: str, yn: str,
                 assume: Any) -> Tuple[Optional[str], Optional[str]]:
    """The units fit_run's labels are drawn in: None where no label is given; "" for the values' own (a label that
    names a unit they convert to is drawn in it: axis); a label's unit they can't be shown in with assume_unit
    (_claimed)."""
    return tuple(None if not label else _claimed(label, u, axis_, what, assumes(assume, axis_), True) or ""
                 for label, u, axis_, what in ((x_label, xu, "x", xn), (y_label, yu, "y", yn)))


def _taken(given: Tuple[Optional[str], Optional[str]], names: Tuple[str, str]) -> List[str]:
    """What fit_run's picture takes from its labels, said: values drawn as they are in a label's unit."""
    return ["%s is drawn in %s as it is, as its label says (assume_unit)" % (n, u) for n, u in zip(names, given) if u]


def _claimed(label: str, unit: Optional[str], axis_: str, what: str, assume: bool, whole: bool = False
             ) -> Optional[str]:
    """The unit a label given names that its values (in unit) can't be shown in ("Pump-probe delay (ps)" over a
    stage's mm): theirs taken in it as they are with assume_unit; refused without, never drawn with their unit after it
    ("(ps) (mm)", its caption in mm: Kenji, W034). None for a label naming none, a.u., or a unit they convert to (the
    axis is drawn in it). whole: assume_unit is true or false (fit_run), not by field. The one rule for plot_runs and
    fit_run."""
    other = units.label_claims(label) if label else None
    if not other or units.arbitrary(other):
        return None
    flag = "true" if whole else "[%s] (or true)" % axis_
    if not unit:   # no unit of their own, or none Kelvin can tell: the label's would only relabel them (conversion)
        if assume:
            return other
        first, base = _unit_hint(what or axis_, other)
        raise ToolError("%s_label says %s, but %s has %s, so Kelvin won't call its values %s: if they are in %s as "
                        "they are, say assume_unit: %s; if they are in another unit, write it in the expression, as "
                        "unit(%s, \"%s\"), and they are converted to %s" % (
                            axis_, other, what, "no unit of its own" if unit == "" else "no unit Kelvin can tell",
                            other, other, flag, first, base, other))
    if units.label_unit(label, unit) is not None:
        return None
    if units.temperature(unit) or units.temperature(other):   # 25 °C is never 25 K as it is (Ngozi, W054)
        raise ToolError("%s_label says %s, but %s is in %s, which can't be shown in %s" % (
            axis_, other, what, units.spelled(unit), other))
    if assume:
        return other
    raise ToolError("%s_label says %s, but %s is in %s, which can't be shown in %s: if its values are in %s as they "
                    "are, say assume_unit: %s; else name the label in %s" % (
                        axis_, other, what, unit, other, other, flag, unit))


def _not_kept(result: Dict[str, Any], keep: Optional[bool]) -> str:
    """Why fit_run keeps no fit ("" when it keeps it), keep being None (fit_run's default) or True: by default one
    that failed, or is no better than a flat line, is no result for the run's report (a Lorentzian on one noise spike,
    'Q = 2.4e5', was kept and shown there: Priya, F061); keep: true keeps any, a failed one marked failed. One rule
    for a run's fit, each row's and values given: each_row kept every row's that didn't fail (review of 0.3.63)."""
    from . import fitting
    if keep:
        return ""
    if result.get("failed"):
        return "the fit failed (keep: true keeps it anyway, marked failed)"
    if (result.get("p_flat") or 0.0) > fitting.SIGNIFICANT:
        return "it is not significant (keep: true keeps it anyway)"
    return ""


def _keep_values(rt: Any, m: Any, result: Dict[str, Any], name: str, ask: _Ask, pts: _Points, xn: str, yn: str,
                 from_runs: Any) -> str:
    """A fit of numbers given (x_values, y_values) kept: the numbers as a run of their own, marked computed (from the
    runs named, simulated if any is: LabRuntime.values_run), and the fit in its derived.h5, so its report shows it,
    find_runs finds it and a notebook entry citing [run:<id>] checks its numbers against it. A scaling fit across
    slices was kept nowhere, and the notebook's check rejected the thesis numbers (Prof. Haines, Y086, F141). The
    same values under the same name are the run kept before (values_run), its fit of the name replaced."""
    runs = [str(r).strip() for r in (from_runs if isinstance(from_runs, (list, tuple)) else
                                     str(from_runs or "").split(",")) if str(r).strip()]
    sig = pts.sig if getattr(pts.sig, "ndim", 0) == 1 else None   # one sigma for each point: kept beside them
    try:
        made = rt.values_run(name or "%s_vs_%s" % (yn, xn), xn, pts.xu or "", list(map(float, pts.x)), yn,
                             pts.yu or "", list(map(float, pts.y)), None if sig is None else list(map(float, sig)),
                             runs)
    except (KeyError, ValueError, OSError) as e:
        return "not kept: %s" % (e.args[0] if e.args else e)
    run_id = made["run"]
    src = Source(rt, run_id)
    spec = {"model": ask.model, "x": xn, "y": yn, "sigma": ask.sigma if isinstance(ask.sigma, (int, float)) else
            ("sigma" if sig is not None else None), "start": ask.start, "fix": ask.fix, "bounds": ask.bounds,
            "x_range": list(ask.x_range) if ask.x_range else None, "x_unit": ask.x_unit, "y_unit": ask.y_unit,
            "x_factor": 1.0, "y_factor": 1.0, "values": True, "from_runs": runs or None}
    # (other values are a run of their own: the same name replaces a fit of these)
    kept = _keep_fit(rt, src, m, result, name, spec).replace("with the same name replaces it",
                                                             "with the same name and values replaces it", 1)
    others = made.get("others") or []
    return "the values %s run %s (computed%s: cite it as [run:%s]%s); its fit %s" % (
        "are those of" if made.get("again") else "kept as", run_id,
        " from %s" % ", ".join(runs) if runs else ", from values given", run_id,
        "; %s of this name hold%s other values" % (", ".join(others), "s" if len(others) == 1 else "")
        if others else "", kept)


def _spec(ask: _Ask, picked: Picked, pts: _Points, notes: List[str]) -> Dict[str, Any]:
    """How a kept fit was asked for, with the factors its points were fitted in (drawn on its column again), and the
    runs its points came from (an average's several: _keep_fit keeps none of those)."""
    runs = picked.runs or [picked.src.run_id]
    sigma = ask.sigma if isinstance(ask.sigma, (int, float, str)) else None
    return {"model": ask.model, "x": picked.xn, "y": picked.yn, "where": ask.where, "sigma": sigma,
            "start": ask.start, "fix": ask.fix, "bounds": ask.bounds,
            "x_range": list(ask.x_range) if ask.x_range else None, "row": pts.row, "phase": ask.phase,
            "x_unit": ask.x_unit, "y_unit": ask.y_unit, "x_factor": float(pts.kx), "y_factor": float(pts.ky),
            "x_offset": float(pts.cx) if pts.cx else None, "y_offset": float(pts.cy) if pts.cy else None,
            "assume_unit": True if ask.assume else None, "average": True if ask.average else None,
            "runs": runs if len(runs) > 1 else None, "notes": notes or None}


def _fit_picture(m: Any, result: Dict[str, Any], xn: str, yn: str, run: str, lines: List[str],
                 log_x: bool = False, given: Tuple[Optional[str], Optional[str]] = (None, None),
                 assumed: Tuple[bool, bool] = (False, False)) -> Optional[bytes]:
    """The fit drawn over its points with its residuals; the numbers stand without it (said in lines). given: the
    units fit_run's x_label and y_label are drawn in (_label_units), None where the label is no person's own.
    assumed: an axis in its unit only by assume_unit, whose title says so, as plot_runs' does (assumed_as)."""
    from . import fitting, plotting
    try:
        drawn = dict(result, **{k + "_unit": u for k, u in zip("xy", given) if u})   # a label's taken as it is
        fig = plotting.fit_figure(drawn, fitting.curve(m, result), xn, yn, "%s%s vs %s: %s" % (
            (run + ": ") if run else "", plotting.plain(yn), plotting.plain(xn), plotting.fit_name(result)),
            x_given=given[0] is not None, y_given=given[1] is not None)
        for panel in fig.panels:
            panel.x_log = log_x
            panel.x_assumed, panel.y_assumed = assumed
        return plotting.to_png(fig)
    except Exception as e:
        lines.append("(no picture: %s)" % e)
        return None


def _average_sigma(se: Any, n: Any, notes: List[str]) -> Any:
    """An average's sigma for its fit: its standard error at each x, smoothed along x when there are few repeats,
    whose own errors scatter so much that the points whose error came out smallest would weigh most (the fit's own
    warning on sigma that scatter, which Kelvin's own average once drew: Kenji)."""
    from .expr import moving_average
    np = _np()
    se = np.asarray(se, dtype=float)
    reps = int(np.median(n)) if n is not None and len(n) else 0
    if 0 < reps < 10 and se.size > 3:
        sig = np.sqrt(moving_average(np, se * se, 7))
        notes.append("sigma: the standard error at each x, smoothed over 7 neighbouring x values (the errors of %d "
                     "repeats scatter too much to weigh points by one at a time)" % reps)
    else:
        sig = se
        notes.append("sigma: the standard error of the mean at each x")
    positive = sig[np.isfinite(sig) & (sig > 0)]
    if positive.size and (sig <= 0).any():   # repeats that agree exactly: no zero sigma, which no fit can take
        sig = np.maximum(sig, 1e-3 * float(np.median(positive)))
    return sig


def _points(src: Source, picked: Picked, piece: Piece, ask: _Ask) -> _Points:
    """A curve's points as its fit takes them (_Points)."""
    np = _np()
    notes: List[str] = []
    xn, yn, yu0 = picked.xn, picked.yn, picked.yu
    sigma, phase = ask.sigma, ask.phase
    if ask.average and phase:
        raise ToolError("phase doesn't go with average: S21's mean is not made of its magnitude's and its phase's "
                        "means; average the magnitude, or fit one trace with its phase")
    if ask.average and isinstance(sigma, str) and sigma.strip():
        raise ToolError("with average, sigma is the standard error of the mean at each x (or give one number)")
    # the factors (and a temperature's offsets) applied are kept with the fit, so it is drawn on its column again as
    # it was fitted (on_column)
    kx, cx, xu = conversion(picked.xu, ask.x_unit, xn, notes, ask.assume, picked.why_x, piece.x)
    asked_y = ask.y_unit
    if not asked_y and ask.key == "hall" and yu0 and not units.same(yu0, "Ω"):
        from .fitting import _ohms   # a Hall resistance in any unit of one (kΩ, mV/µA) is fitted in Ω: R_H in Ω/T
        asked_y = "Ω" if _ohms(yu0) is not None else ""
    ky, cy, yu = conversion(yu0, asked_y, yn, notes, ask.assume, picked.why_y, piece.y)
    xv, yv = piece.x * kx + cx, piece.y * ky + cy
    idx = piece.idx
    columns: Sequence[str] = ()
    row = None
    if picked.trace:
        row = piece.row   # kept with the fit: the point whose trace it was
        ph = src.trace(phase, piece.row)[1] if phase else None
        pu = src.units.get(phase, "") if phase else ""
        sig = sigma if sigma is None or isinstance(sigma, (int, float)) else None
        if isinstance(sigma, str) and sigma.strip():
            raise ToolError("a trace's sigma is one number (the same for every sample)")
    else:
        if isinstance(sigma, str) and sigma.strip():
            qs = src.quantity(sigma)
            sig = qs.values[idx]
            if qs.unit or yu0:   # in y's unit as fitted (a sigma column without a unit is in y's own)
                sig, _ = in_unit(sig, qs.unit if qs.unit or qs.unit is None else yu0, yu or "", "sigma", [],
                                 ask.assume, qs.why, spread=True)
        else:
            sig = sigma
        if phase:
            qp = src.quantity(phase)
            ph, pu = qp.values[idx], qp.unit or ""
        else:
            ph, pu = None, ""
        columns = list(src.table.numbers)
    if isinstance(sig, (int, float)) and not isinstance(sig, bool):
        # one number is in y's own unit too, as a column or an expression is (and as all were in 0.3.59): left as
        # it was, a kOhm column's 0.0004 fitted in Ohm read reduced chi-squared 5.06e+05, "0.0004" 0.506
        sig = in_unit(float(sig), yu0 or "", yu or "", "sigma", [], True, spread=True)[0]
    if ask.average and sig is None and piece.err is not None:
        sig = _average_sigma(np.asarray(piece.err, dtype=float) * ky, piece.n, notes)
    mask = np.ones(np.asarray(xv).size, dtype=bool)
    if ask.x_range:
        lo, hi = (list(ask.x_range) + [None, None])[:2]
        with np.errstate(invalid="ignore"):
            if lo is not None:
                mask &= xv >= float(lo)
            if hi is not None:
                mask &= xv <= float(hi)
    if not mask.any():
        raise ToolError("no points of %s are left in the window (where, x_range)" % src.run_id)
    total = np.asarray(xv).size if picked.trace or ask.average else src.table.n
    if mask.sum() < total:
        notes.append("window: %d of %d points%s%s" % (int(mask.sum()), total, " where " + ask.where if ask.where and
                                                      not picked.trace else "",
                                                      " with x in %s" % list(ask.x_range) if ask.x_range else ""))
    xv, yv = xv[mask], yv[mask]
    if isinstance(sig, np.ndarray):
        sig = sig[mask]
    if ph is not None:
        ph = np.asarray(ph, dtype=float)[mask]
    cross = None   # |S21| alone asked of a run that has its phase: the complex fit beside it, a second method
    other = yn + "_phase"
    if ph is None and ask.key in S21_KEYS and not ask.average and other in src.table.kinds:
        try:
            got = src.trace(other, piece.row)[1] if picked.trace else src.quantity(other).values[idx]
            cross = (np.asarray(got, dtype=float)[mask], src.units.get(other, ""))
        except Exception:   # (no phase that lines up with the magnitude: |S21| alone, as asked)
            cross = None
        if cross is not None and cross[0].size != np.asarray(xv).size:
            cross = None
    if idx is not None:
        idx = idx[mask]
    return _Points(xv, yv, sig, ph, pu, xu, yu, float(kx), float(ky), idx, row, columns, notes, float(cx), float(cy),
                   cross)


def _fit_points(rt: Any, ask: _Ask, src: Optional[Source], picked: Optional[Picked], piece: Optional[Piece],
                pts: _Points, xn: str, yn: str) -> Tuple[Any, Dict[str, Any], List[str]]:
    """The model fitted to a curve's points: (the model, the fit, what was said). A resonator's S21 is fitted on its
    linear amplitude with its phase when given (fitting.s21_model), with the power and attenuation of the run for its
    photon number (_drive_knowns); one whose trace is the other shape (a peak for the notch) is FAILED, saying which
    to fit (fitting.s21_mismatch)."""
    from . import fitting
    np = _np()
    notes = list(pts.notes)
    key, model = ask.key, ask.model
    xv, yv, sig, ph, pu, xu, yu = pts.x, pts.y, pts.sig, pts.ph, pts.pu, pts.xu, pts.yu
    fix = dict(ask.fix or {})
    power = False   # a line in dB, fitted on its linear power
    cross = None    # |S21| alone: the complex S21 of the run's own phase, to compare
    spiky = ""      # why it is no fit on that power (analysis.spiky_power), as the run's analysis says
    if key in fitting.S21_MODELS:   # S21: magnitude (dB or linear) and, when given, phase
        mag = 10 ** (yv / 20) if yu in DB_UNITS else yv
        if yu in DB_UNITS and sig is not None:   # a sigma in dB, as the amplitude's: d|S21| = |S21|·ln10/20·d(dB)
            sig = np.asarray(sig, dtype=float) * mag * (math.log(10) / 20)
        if ph is not None:
            rad = np.deg2rad(ph) if pu in DEG else ph
            yv = mag * np.exp(1j * rad)
        else:
            yv = mag
            notes.append("no phase given: fitted on |S21| alone, so the cable delay and alpha are not fitted")
            if pts.cross_ph is not None:
                cph, cpu = pts.cross_ph
                cross = mag * np.exp(1j * (np.deg2rad(cph) if cpu in DEG else cph))
        m = fitting.s21_model(key, ph is not None)
        if yu in DB_UNITS:
            notes.append("%s in %s fitted as the linear amplitude 10^(dB/20)" % (yn, yu))
        yu = ""
        if src is not None and picked is not None and piece is not None:
            notes += _drive_knowns(rt, src, picked, piece, fix)
    elif key in fitting.MODELS:
        m = fitting.MODELS[key]()
        if yu in DB_UNITS and key in ("lorentzian", "gaussian", "double_lorentzian"):
            from .analysis import spiky_power
            power = True
            spiky = spiky_power(xv, yv, xu or "", yu)
            yv = 10 ** (yv / 10)   # a resonance is a Lorentzian in power, not in dB
            if sig is not None:    # its sigma in dB too, as the power's: dP = P·ln10/10·d(dB)
                sig = np.asarray(sig, dtype=float) * yv * (math.log(10) / 10)
            notes.append("%s in %s fitted as linear power 10^(dB/10): its widths are linewidths (a fit on dB values "
                         "gives a width of the dB curve, not a linewidth)" % (yn, yu))
            yu = ""
    elif re.fullmatch(r"[A-Za-z_]\w*", model) and model not in pts.columns:   # a name, not an expression in x
        raise ToolError("no model %r; models: %s, or an expression in x such as a*exp(-x/tau) + c" % (
            model, ", ".join(fitting.MODELS)))
    else:
        try:
            m = fitting.expression_model(model, [c for c in pts.columns if c not in (xn,)], xn)
        except fitting.FitError as e:
            raise ToolError(str(e))
    extra = None
    if src is not None and m.columns:
        if pts.idx is None:   # an average's points are no run's points
            raise ToolError("a model that reads the run's columns (%s) takes the run's own points, not an average"
                            % ", ".join(m.columns))
        extra = {c: src.quantity(c).values[pts.idx] for c in m.columns}
    for axis, u, said, why in (("x", xu, xn, picked and picked.why_x), ("y", yu, yn, picked and picked.why_y)):
        if u is None:   # its parameters are given without units rather than in a guessed one
            notes.append("the unit of %s (%s) can't be told (%s): its parameters are given without units" % (
                axis, said, why or "its parts' units don't make one"))
    kind = _kind(ask, src)
    told: Optional[Dict[str, str]] = None
    if src is not None and m.name == "expression":   # the columns it reads by their units, x by its own name too
        told = {c: u for c, u in ((c, src.quantity(c).unit) for c in m.columns) if u}
        if xu:
            told[xn] = xu
    try:
        # a unit that can't be told goes as None: no parameter takes the model's own (the hall model's Ω: Ngozi)
        result = fitting.fit(m, xv, yv, sig, ask.start, fix, ask.bounds, extra, xu, yu,
                             deadline=time.monotonic() + FIT_S, power=power, kind=kind, extra_units=told,
                             seeds=ask.seeds, cross=cross,
                             drive=_drive_of(rt, src, picked, piece) if m.name == "damped_cosine" and src is not None
                             and picked is not None and piece is not None else "")
    except fitting.FitError as e:
        raise ToolError(str(e))
    if key in ("lorentzian", "gaussian") and not ask.start and np.size(xv) >= 12:
        # started again from the line the smoothed points show: from the largest point alone, a single noise spike
        # was fitted (fwhm 16.7 kHz, 'Q = 2.4e5': Priya, F061, Q098); the better of the two fits is kept
        order = np.argsort(np.asarray(xv, dtype=float))
        xs, ys = np.asarray(xv, dtype=float)[order], np.asarray(yv, dtype=float)[order]
        ok = np.isfinite(xs) & np.isfinite(ys)
        if ok.sum() >= 12:
            b, a, c, w, _ = fitting._peak(np, xs[ok], fitting._smooth(np, ys[ok], max(3, int(ok.sum()) // 25)))
            try:   # (both shapes' parameters: y0, A, x0, fwhm)
                other = fitting.fit(m, xv, yv, sig, {k: v for k, v in (("y0", b), ("A", a), ("x0", c), ("fwhm", w))
                                                     if k not in fix}, fix, ask.bounds, extra, xu, yu,
                                    deadline=time.monotonic() + FIT_S, power=power)
            except fitting.FitError:
                other = None
            if other is not None and not other.get("failed") and (
                    result.get("failed") or other["chi2"] < 0.999 * result["chi2"]):
                result = other
                notes.append("started from the line the smoothed points show (x0 near %s) as well as from the largest "
                             "point: this fit is the better of the two" % fitting.fmt(c, None, xu or ""))
    if spiky:   # never kept by default, never in each_row's trend: a spike's 25 kHz "line" made an 84 kHz shift
        result["failed"] = spiky
    if src is not None and _run_type(src) in ("cw_odmr", "pulsed_odmr"):
        # an ODMR line is told by its FWHM and contrast, never a resonator's Q ("Q (center/FWHM) = 262": Erik), whether
        # its protocol says so or the run states it (a script's columns(analysis=...), a plan's analysis:, an import)
        result["derived"] = [d for d in result.get("derived") or [] if not str(d.get("name")).startswith("Q ")]
    if key in fitting.S21_MODELS:
        # the other resonator's shape: its Qi and Qc mean nothing, whatever its R² (a notch on Priya's transmission
        # peak, with its phase, fitted at R² 0.98 and gave "Qi = 561 ± 499190789")
        why = fitting.s21_mismatch(key, np.abs(yv), xv)
        if why:
            result["failed"] = why
    return m, result, notes


KINDS = ("rabi", "ramsey", "hahn_echo", "t1", "written_sequence")   # experiments whose fits name their own numbers


def _kind(ask: _Ask, src: Optional[Source]) -> str:
    """What experiment a fit's points are of, for what its numbers are named (fitting.fit's kind): the model as the
    person named it (rabi, ramsey), else the run's own type (_run_type). A Ramsey run's damped cosine gave a "π time
    for Rabi" that its report headlined (Erik, W018)."""
    said = str(ask.model or "").strip().lower()
    if said in ("rabi", "ramsey"):
        return said
    # any type the run is known to be (a time series, a pump-probe), not only KINDS: a 3 Hz pick-up in a lock-in log
    # got "π time for Rabi" (0.3.64 review); a written sequence, whose experiment isn't known, keeps them
    return _run_type(src) if src is not None else ""


def _rows_of(piece: Piece) -> List[int]:
    """The run's rows (or points) a curve was taken from: a trace's row, a column's points, an average's members."""
    if piece.row is not None:
        return [piece.row]
    if piece.idx is not None:
        return list(piece.idx)
    return list(piece.rows or [])


S21_KEYS = ("resonator", "transmission_resonator")   # fitting.S21_MODELS' keys, without importing it here


def _drive_of(rt: Any, src: Source, picked: Picked, piece: Piece) -> str:
    """The drive frequency the points were taken at, as the run says ("mw.frequency = 2.87225 GHz"): a frequency
    setting held over the fitted points, a column of the run or set once by its plan; '' for none or more than one. A
    Rabi's π time is that transition's own (Erik)."""
    from .cards import si
    from .chain import setting_in_run
    meta = src.rec.meta or {}
    setup = meta.get("setup") if isinstance(meta.get("setup"), dict) else {}
    start = (src.rec.snapshots or {}).get("start") or {}
    found: Dict[str, float] = {}
    for key in dict.fromkeys(list(src.table.numbers) + [str(k) for k in setup]):
        if key == picked.xn or "." not in key or key.rsplit(".", 1)[1] not in ("frequency", "freq"):
            continue
        v: Any = None
        if key in src.table.numbers:
            col = src.table.number(key)
            vals = {float(col[i]) for i in _rows_of(piece) if math.isfinite(float(col[i]))}
            v = vals.pop() if len(vals) == 1 else None
        else:
            v = setting_in_run(key, {"setup": setup}, start)
            spec = _setting_spec(rt, key)
            if isinstance(v, str) and spec is not None:   # a plan's "2.87 GHz"
                try:
                    v = spec.coerce(v)
                except ValueError:
                    v = None
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
            found[key] = float(v)
    if len(found) != 1:
        return ""
    key, value = found.popitem()
    spec = _setting_spec(rt, key)
    unit = src.units.get(key) or (spec.unit if spec is not None else "") or ""
    return "%s = %s" % (key, si(value, unit, None))


def _setting_spec(rt: Any, key: str) -> Any:
    inst, _, param = key.partition(".")
    try:
        return rt.gate.lab.instrument(inst).spec(param)
    except Exception:   # an instrument this lab no longer has: the run's own unit, if any
        return None


def _in_dbm(value: Any, unit: str) -> Optional[float]:
    """A power in dBm, from dBm, dBW or watts (W, mW, µW...); None for anything else."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    if unit == "dBm":
        return v
    if unit == "dBW":
        return v + 30.0
    try:
        watts = v * units.factor(unit, "W")
    except (units.UnitError, ValueError, TypeError):
        return None
    return 10 * math.log10(watts / 1e-3) if watts > 0 else None


def _drive_knowns(rt: Any, src: Source, picked: Picked, piece: Piece, fix: Dict[str, Any]) -> List[str]:
    """The power driving a resonator and the attenuation before it, from the run, for its photon number, where fix
    doesn't give them (put into fix), each said: the power setting the device's measurement chain names as its
    excitation (else the analyzer's own power, vna.power beside vna.S21), its value at the fitted row when the run
    swept it, else as the run set it; the attenuation_dB the chain gives that excitation. Never a guessed one."""
    from .chain import POWER, setting_in_run
    meta = src.rec.meta or {}
    chain = meta.get("chain") if isinstance(meta.get("chain"), dict) else {}
    exc = chain.get("excitation") if isinstance(chain.get("excitation"), dict) else {}
    source = str(exc.get("source") or "") if exc.get("form") == POWER else ""
    if not source and "." in picked.yn:
        source = picked.yn.split(".", 1)[0] + ".power"
    notes: List[str] = []
    spec = _setting_spec(rt, source)
    if "power_dBm" not in fix:
        value, how = None, ""
        if source in src.table.numbers:
            col = src.table.number(source)
            at = _rows_of(piece)
            found = {float(col[i]) for i in at if math.isfinite(float(col[i]))}
            if len(found) == 1:
                value, how = found.pop(), "at the fitted %s" % ("row" if piece.row is not None else "points")
        elif "." in source:   # set once for the run, not a column of it (a swept power's curve without one: none)
            setup = meta.get("setup") if isinstance(meta.get("setup"), dict) else {}
            v = setting_in_run(source, {"setup": setup}, (src.rec.snapshots or {}).get("start") or {})
            if isinstance(v, str) and spec is not None:   # a plan's "-40 dBm"
                try:
                    v = spec.coerce(v)
                except ValueError:
                    v = None
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                value, how = float(v), "as the run set it"
        unit = src.units.get(source) if source in src.units else (spec.unit if spec is not None else "")
        dbm = _in_dbm(value, unit or "") if value is not None else None
        if dbm is not None:
            fix["power_dBm"] = dbm
            notes.append("power_dBm: %s %s" % (source, how))
    if "attenuation_dB" not in fix and exc.get("form") == POWER and exc.get("source") == source and \
            exc.get("attenuation_dB") is not None:
        fix["attenuation_dB"] = float(exc["attenuation_dB"])
        notes.append("attenuation_dB: the device's measurement chain (%s, attenuated before the sample)" % source)
    return notes


def _row_x(src: Source, picked: Picked, piece: Piece) -> Tuple[str, Optional[float], str]:
    """What sets a row apart, as a number to draw its results against: the first of the run's swept axes (other than
    x) whose value is one along the row; (name, value or None, unit)."""
    for axis in src.axes:
        if axis == picked.xn:
            continue
        values = src.table.number(axis)
        at = _rows_of(piece)
        found = {float(values[i]) for i in at if math.isfinite(float(values[i]))}
        if len(found) == 1:
            return axis, found.pop(), src.units.get(axis, "")
    return "", None, ""


def _each_row(rt: Any, ask: _Ask, picked: Picked, name: str, keep: Optional[bool]) -> Tuple[Optional[bytes], str]:
    """fit_run's each_row: the model fitted to each row, a line each; for a resonator, Qi (or Ql) against the photon
    number (or the row's power) with the tls fit of Qi against n when four rows or more give both; the rows' fits kept
    as "<name> @ <row>", the tls fit as "<name> Qi vs n", and the run's report written once."""
    from dataclasses import replace
    from . import fitting, plotting
    np = _np()
    src = picked.src
    lines = ["%s: %s fitted to each of its %d %s (%s vs %s)" % (
        src.run_id, ask.model, len(picked.pieces), "traces" if picked.trace else "curves", picked.yn, picked.xn)]
    said: List[str] = list(picked.notes)
    tls_known: Dict[str, Any] = {}
    if ask.key in fitting.S21_MODELS and isinstance(ask.fix, dict) and "T" in ask.fix:
        # the sample's temperature, for the tls fit's F·δ⁰_TLS, as its note asks: no resonator's parameter (given to
        # each row's fit, every row was refused: 0.3.62's review)
        fix = dict(ask.fix)
        tls_known["T"] = fix.pop("T")
        ask = replace(ask, fix=fix)
    done: List[Tuple[Piece, _Points, Any, Dict[str, Any]]] = []
    fitted: List[Any] = []   # each row's (label, piece, points, model, fit, notes), or (label, why not fitted)
    for piece in picked.pieces:
        label = piece.label or ("row %d" % piece.row if piece.row is not None else src.run_id)
        try:
            pts = _points(src, picked, piece, ask)
            fitted.append((label, piece, pts) + _fit_points(rt, ask, src, picked, piece, pts, picked.xn, picked.yn))
        except ToolError as e:
            fitted.append((label, str(e)))
    if ask.key in fitting.S21_MODELS:
        _seed_rows(rt, ask, src, picked, fitted, said)
    for row in fitted:
        if len(row) == 2:
            lines.append("  %s: not fitted (%s)" % row)
            continue
        label, piece, pts, m, result, notes = row
        # the fit's own notes (what it lacks, what n assumes) and the curve's, each once for every row
        said += [n for n in (result.get("notes") or []) + notes if n not in said]
        done.append((piece, pts, m, result))
        lines.append("  %s: %s" % (label, _row_line(m, result)))
        # each row's own warnings under its line, as a fit alone says them: the rows' summary dropped a misfit that
        # derived.h5 kept (runs test z = -28: Aisha, F317); its line says already when it is no better than flat
        lines += ["    warning: " + w for w in result.get("warnings") or [] if not w.startswith("not significant")]
    if not done:
        raise ToolError("no row could be fitted: %s" % "; ".join(lines[1:])[:600])
    base = fitting.fit_name(name) or fitting.fit_name("%s %s" % (picked.yn, done[0][3]["model"]))
    trend, tls = _row_trend(src, picked, ask, done, tls_known)
    if tls_known and tls is None:
        said.append("T (given) is the tls fit's, of Qi against the photon number, which needs four rows or more that "
                    "give both: none was made")
    picture = None
    if trend is not None:
        xs, ys, es, xname, xunit, yname, yunit = trend
        if tls is not None:
            if "T" in tls_known:
                tls["warnings"] += _held_against_run(rt, src, "T", tls_known["T"])
            lines += fitting.fit_text(tls, "%s vs %s" % (yname, xname))
            picture = _fit_picture(fitting.MODELS["tls"](), tls, xname, yname, src.run_id, lines, log_x=True)
        else:
            lines.append("%s against %s: %s" % (yname, xname, "; ".join(
                "%s at %s" % (fitting.fmt(float(v), float(e) if math.isfinite(e) else None, yunit),
                              fitting.fmt(float(x), None, xunit)) for x, v, e in zip(xs, ys, es))))
            try:
                curve = plotting.Curve(xs, ys, "", plotting.colors_for(1)[0], "both",
                                       es if np.all(np.isfinite(es)) else None)
                fig = plotting.Figure([plotting.Panel([curve], xname, xunit, yname, yunit,
                                                      x_log=bool(xname == fitting.PHOTONS and np.all(xs > 0)))],
                                      "%s: %s against %s" % (src.run_id, yname, xname))
                picture = plotting.to_png(fig)
            except Exception as e:   # the numbers stand without the picture
                lines.append("(no picture: %s)" % e)
    lines += ["note: " + n for n in said]
    if keep is False:
        return picture, "\n".join(lines)
    kept: List[str] = []
    left: Dict[str, int] = {}   # the rows' fits not kept, by why (_not_kept: as a run's fit alone)
    for piece, pts, m, result in done:
        if _not_kept(result, keep):
            why = "failed" if result.get("failed") else "not significant"
            left[why] = left.get(why, 0) + 1
            continue
        label = piece.label or ("row %d" % piece.row if piece.row is not None else "")
        said_one = _keep_fit(rt, src, m, result, "%s @ %s" % (base, label) if label else base,
                             _spec(ask, picked, pts, said), report=False)
        if said_one.startswith("kept"):
            kept.append(label)
        else:
            lines.append(said_one)
            break
    unkept = ", ".join("%d %s" % (n, why) for why, n in left.items())
    if unkept:
        unkept = "%s, not kept (keep: true keeps them%s)" % (unkept, ", a failed one marked failed"
                                                              if "failed" in left else "")
    if kept:
        lines.append("kept %d fit%s in %s as /fits/%s @ <row> (one per row)%s" % (
            len(kept), "" if len(kept) == 1 else "s", src.folder / rundata.DERIVED, base,
            "; " + unkept if unkept else ""))
    elif unkept:
        lines.append("no row's fit kept: " + unkept)
    if tls is not None and kept:
        why = _not_kept(tls, keep)
        lines.append("the tls fit of Qi against n not kept: " + why if why else _keep_fit(
            rt, src, fitting.MODELS["tls"](), tls, "%s Qi vs n" % base, {
                "model": "tls", "x": fitting.PHOTONS, "y": "Qi", "from": "%s @ <row>" % base,
                "fix": {g["name"]: g["value"] for g in tls.get("given") or []} or None}, report=False))
    if kept:
        lines.append(_report_again(rt, src.run_id).lstrip("; ") or "")
    lines.append(_keep_rows(rt, src, picked, done, base))
    return picture, "\n".join(line for line in lines if line)


def _held_against_run(rt: Any, src: Source, name: str, value: Any) -> List[str]:
    """A temperature held in a fit (the tls fit's T, in K) beside the one the run itself read: the median of its
    sample's temperature column, else that reading as the run started (a thermometer's setting in its snapshot). A
    warning when they differ by over half (a T of 20 mK held while tc.T_sample read 1.6 K went unsaid: Priya, F154);
    [] when the run read none, or they agree."""
    from .rundata import quantity_of
    try:
        held = float(value)
    except (TypeError, ValueError):
        return []
    found: List[Tuple[str, float]] = []
    for key, unit in src.units.items():
        if key in src.table.numbers and quantity_of(key, unit) == "temperature":
            v = _np().asarray(src.table.number(key), dtype=float)
            v = v[_np().isfinite(v)]
            if v.size:
                found.append((key, float(_np().median(v)) * _in_kelvin(unit)))
    if not found:
        start = (src.rec.snapshots or {}).get("start") or {}
        for inst, params in start.items() if isinstance(start, dict) else []:
            for param, v in (params or {}).items() if isinstance(params, dict) else []:
                key = "%s.%s" % (inst, param)
                spec = _setting_spec(rt, key)
                unit = getattr(spec, "unit", "") or ""
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and \
                        quantity_of(key, unit) == "temperature" and _in_kelvin(unit):
                    found.append((key, float(v) * _in_kelvin(unit)))
    found = [(k, v) for k, v in found if v > 0]
    if not found or not held > 0:
        return []
    key, read = sorted(found, key=lambda kv: "sample" not in kv[0].lower())[0]   # the sample's own first
    if max(held, read) / min(held, read) < 1.5:
        return []
    from .fitting import fmt
    return ["%s = %s was given, but the run's own %s read %s: what follows from %s takes the %s given" % (
        name, fmt(held, None, "K"), key, fmt(read, None, "K"), name, name)]


def _in_kelvin(unit: str) -> float:
    """The factor taking a temperature in unit to K (0 for one that isn't: °C has an offset)."""
    try:
        return units.factor(unit or "K", "K")
    except (units.UnitError, ValueError, TypeError, KeyError):
        return 0.0


def _column_name(text: str) -> str:
    """A fit's result as a column's name an expression reads bare: its words before a bracket, letters, digits and _
    ("Qi (internal)" is Qi, "photon number n" photon_number_n, "linewidth fr/Ql" linewidth_fr_Ql)."""
    head = str(text).split(" (", 1)[0].replace("π", "pi").replace("*", "_star")
    key = re.sub(r"[^A-Za-z0-9_]+", "_", head).strip("_")[:40]
    return key if key[:1].isalpha() else "f_" + key


def _keep_rows(rt: Any, src: Source, picked: Picked, done: List[Tuple[Piece, _Points, Any, Dict[str, Any]]],
               base: str) -> str:
    """each_row's results kept as a run of their own (computed from the run: LabRuntime.values_run), one point a row:
    the row's setting (its swept axis) as x, and each parameter and derived value with its error (Ql, Ql_err, Qi,
    photon_number_n...), so plot_runs draws Qi against n, export_run writes the table and fit_run fits it, as any
    run. A row's results were a chat line and a PNG, never an array (Aisha, F330, Q226; Priya's Qi against n needed
    run_python and import_data: F137, Q100). The rows that failed, or are no better than flat, are left out, as they
    are from the trend. "" when fewer than two rows are left, or the rows have no setting apart."""
    good = [(p, pts, m, r) for p, pts, m, r in done if not _not_kept(r, None)]
    if len(good) < 2 or rt is None or not hasattr(rt, "values_run"):
        return ""
    xs: List[float] = []
    axis, xunit = "", ""
    for p, _, _, _ in good:
        name, value, unit = _row_x(src, picked, p)
        if value is None or (axis and name != axis):
            return ""
        axis, xunit = name, unit
        xs.append(value)
    columns: Dict[str, Tuple[str, List[float]]] = {}
    nan = float("nan")
    for k, (_, _, m, r) in enumerate(good):
        found = [(p["name"], p["value"], p["error"], p["unit"]) for p in r["params"] if not p["held"]] + \
            [(d["name"], d["value"], d["error"], d["unit"]) for d in r["derived"]]
        for name, value, err, unit in found:
            key = _column_name(name)
            if key == axis:
                continue
            for col, v in ((key, value), (key + "_err", err)):
                if col not in columns:
                    columns[col] = (unit or "", [nan] * len(good))
                columns[col][1][k] = nan if v is None or not math.isfinite(float(v)) else float(v)
    columns = {k: v for k, v in columns.items() if any(math.isfinite(x) for x in v[1])}
    if not columns:
        return ""
    names = list(columns)
    lead = names[0]
    try:
        made = rt.values_run("%s rows" % base, axis, xunit, xs, lead, columns[lead][0], columns[lead][1], None,
                             [src.run_id], more=[(k, columns[k][0], columns[k][1]) for k in names[1:]],
                             what="the results of fit_run's each_row (%s), a row each" % base)
    except (KeyError, ValueError, OSError) as e:
        return "the rows' results not kept as a run: %s" % (e.args[0] if e.args else e)
    run = made["run"]
    return "the rows' results %s run %s (computed from %s: %s against %s; cite it as [run:%s]): plot_runs, " \
           "export_run and fit_run take it as any run" % (
               "are those of" if made.get("again") else "kept as", run, src.run_id,
               ", ".join(k for k in names if not k.endswith("_err")), axis, run)


def _seed_rows(rt: Any, ask: _Ask, src: Source, picked: Picked, fitted: List[Any], said: List[str]) -> None:
    """A resonator's rows that failed, fell back to |S21| alone or found no line, fitted again with the cleanest
    row's fit (the highest R²) as one more start, the better fit kept: a power sweep's noisy rows started from their
    own noisy guess alone (Priya, F019)."""
    from dataclasses import replace
    from . import fitting
    good = [r for r in fitted if len(r) == 6 and not r[4].get("failed") and not r[4].get("fallback") and
            (r[4].get("p_flat") or 0.0) <= fitting.SIGNIFICANT]
    if not good:
        return
    best = max(good, key=lambda r: r[4]["r2"])
    seed = {p["name"]: p["value"] for p in best[4]["params"] if not p.get("held")}
    for k, row in enumerate(fitted):
        if len(row) != 6 or row is best:
            continue
        label, piece, pts, m, result, notes = row
        if not (result.get("failed") or result.get("fallback") or
                (result.get("p_flat") or 0.0) > fitting.SIGNIFICANT):
            continue
        try:
            m2, again, notes2 = _fit_points(rt, replace(ask, seeds=(seed,)), src, picked, piece, pts, picked.xn,
                                            picked.yn)
        except ToolError:
            continue
        if again.get("failed") or (again.get("p_flat") or 0.0) > fitting.SIGNIFICANT:
            continue
        if result.get("failed") or (again.get("fallback") is None) > (result.get("fallback") is None) or \
                (result.get("p_flat") or 0.0) > fitting.SIGNIFICANT or again["chi2"] < 0.999 * result["chi2"]:
            fitted[k] = (label, piece, pts, m2, again, notes2)
            note = "rows that didn't fit from their own start were fitted again from the cleanest row's (%s)" % best[0]
            if note not in said:
                said.append(note)


def _row_line(m: Any, result: Dict[str, Any]) -> str:
    """One row's fit in a line: what it is for (the model's must) and what follows from it."""
    from . import fitting
    values = {p["name"]: p for p in result["params"]}
    parts = ["%s = %s" % (k, fitting.fmt(values[k]["value"], values[k]["error"], values[k]["unit"]))
             for k in m.must if k in values]
    parts += ["%s = %s" % (d["name"], fitting.fmt(d["value"], d["error"], d["unit"])) for d in result["derived"]]
    if result.get("failed"):
        return "FAILED (%s): %s" % (result["failed"], "; ".join(parts))
    if (result.get("p_flat") or 0.0) > fitting.SIGNIFICANT:   # a misfit is no noise (its warning says so)
        return "%s (p = %.2g): %s" % ("the model misses these points" if result.get("misfit") else "not significant",
                                      result["p_flat"], "; ".join(parts))
    return "; ".join(parts)


def _row_trend(src: Source, picked: Picked, ask: _Ask, done: List[Tuple[Piece, _Points, Any, Dict[str, Any]]],
               tls_known: Optional[Dict[str, Any]] = None) -> Tuple[Any, Optional[Dict[str, Any]]]:
    """The rows' results against what sets them apart: (x, y, y's errors, x's name, x's unit, y's name) or None, and
    the tls fit of Qi against the photon number (or None), given the rows' resonance (their median fr, in Hz) and what
    tls_known gives (T). A resonator's Qi (else Ql) against its photon number (else the power); another model's first
    result against the row's swept setting. Rows whose fit failed or is no better than a flat line are left out, as
    they are from what is kept (_not_kept): a row of noise is no point of a trend."""
    from . import fitting
    np = _np()
    good = [(p, pts, m, r) for p, pts, m, r in done if not _not_kept(r, None)]
    if len(good) < 2:
        return None, None

    def derived(r: Dict[str, Any], start: str) -> Optional[Dict[str, Any]]:
        return next((d for d in r["derived"] if str(d["name"]).startswith(start)), None)

    def param(r: Dict[str, Any], k: str) -> Optional[Dict[str, Any]]:
        return next((p for p in r["params"] if p["name"] == k), None)
    xs: List[float] = []
    ys: List[float] = []
    es: List[float] = []
    if ask.key in fitting.S21_MODELS:
        qi = [derived(r, "Qi") for _, _, _, r in good]
        ns = [derived(r, "photon number") for _, _, _, r in good]
        given = [{g["name"]: g["value"] for g in r.get("given") or []} for _, _, _, r in good]
        use_qi = all(q is not None and math.isfinite(q["value"]) for q in qi)
        use_n = all(n is not None and math.isfinite(n["value"]) and n["value"] > 0 for n in ns)
        if not use_n and not all("power_dBm" in g for g in given):
            return None, None
        for (p, pts, m, r), q, n, g in zip(good, qi, ns, given):
            y = q if use_qi else param(r, "Ql")
            xs.append(n["value"] if use_n else g["power_dBm"])
            ys.append(y["value"])
            es.append(y["error"] if y["error"] is not None else math.nan)
        trend = (np.asarray(xs), np.asarray(ys), np.asarray(es), fitting.PHOTONS if use_n else "power_dBm",
                 "" if use_n else "dBm", "Qi" if use_qi else "Ql", "")
        tls = None
        e = np.asarray(es)
        if use_qi and use_n and len(xs) >= 4:
            sig = e if np.all(np.isfinite(e) & (e > 0)) else None
            known = dict(tls_known or {})
            frs = [param(r, "fr") for _, _, _, r in good]
            hz = {pts.xu for _, pts, _, _ in good}
            if len(hz) == 1 and next(iter(hz)) in fitting.HERTZ and all(f is not None for f in frs):
                known["fr"] = float(np.median([f["value"] for f in frs])) * fitting.HERTZ[next(iter(hz))]
            try:
                tls = fitting.fit(fitting.MODELS["tls"](), np.asarray(xs), np.asarray(ys), sig, fix=known or None)
            except fitting.FitError:
                tls = None
        return trend, tls
    m0 = good[0][2]
    lead = next((k for k in m0.must), m0.params[0] if m0.params else "")
    axis, unit, yunit = "", "", ""
    for p, pts, m, r in good:
        name, value, unit = _row_x(src, picked, p)
        prm = param(r, lead)
        if value is None or prm is None:
            return None, None
        axis, yunit = name, prm["unit"]
        xs.append(value)
        ys.append(prm["value"])
        es.append(prm["error"] if prm["error"] is not None else math.nan)
    return (np.asarray(xs), np.asarray(ys), np.asarray(es), axis, unit, lead, yunit), None


def _keep_fit(rt: Any, src: Source, model: Any, result: Dict[str, Any], name: str, spec: Dict[str, Any],
              report: bool = True) -> str:
    """The fit into the run's run.h5, where a run that has finished keeps it, with who kept it (the agent, for the
    person signed in) and when; then the run's scan report is written again, so it shows the fit (kept fits are the
    run's other fits: the accepted one, analyze_run's, is its result). report False: written once by the caller,
    after a row's fits are all kept (each_row)."""
    from . import fitting
    folder = src.folder
    runs = [str(r) for r in spec.get("runs") or []]
    if len(runs) > 1:   # kept in the first run, it showed the others' points as that run's, in its report and result,
        # to whoever may see that run but not them (0.3.62's review): a fit kept belongs to one run's record
        return "not kept: it averages %d runs (%s), and a kept fit is one run's, shown in its report and taken as " \
               "its result; fit each run (keep), or draw the average with plot_runs, whose record names every run" % (
                   len(runs), ", ".join(runs))
    if not (folder / rundata.RUN_FILE).exists() or not rundata.have_h5():
        return "not kept: this run has no run.h5 yet (it is still being measured, or this Kelvin has no h5py)"
    if rundata.being_recorded(folder):
        return "not kept: the run is still being measured; fit it again once it has finished to keep the fit"
    default = "%s %s" % (spec.get("y") or "", result["model"] if result["model"] != "expression" else "model")
    account = getattr(rt, "user", None)
    try:
        actor = getattr(rt, "_actor_now", None)
        kept = fitting.store(folder, name or default.strip(), result, spec, by="agent", account=account,
                             ai=actor() if actor else None)
    except Exception as e:
        return "not kept: %s" % e
    rt.gate.log.write("fit_kept", by="agent", account=account, run=src.run_id, fit=kept, model=result["model"])
    return "kept in %s as /fits/%s (with its covariance and residuals; run.h5 itself never changes); fit_run again " \
           "with the same name replaces it%s" % (folder / rundata.DERIVED, kept,
                                                 _report_again(rt, src.run_id) if report else "")


_REPORTS = threading.Lock()   # a run's scan report, written again by one fit at a time (two may be kept at once)


def _report_again(rt: Any, run_id: str) -> str:
    """The run's result changed (a fit kept or accepted, its flag set, cleared or corrected): its record keeps the new
    one (derived.h5: result) whatever Kelvin does with reports, and its scan report is written again where Kelvin
    keeps scan reports up to date. Never fails the fit or the note: they are kept whatever happens to the report.
    The catalog reads the run again at once: query_runs and find_runs said the result before an accept for 30 s."""
    try:
        rt.catalog.add(rt._run_dir(run_id))
    except Exception:   # the catalog catches up at its next look at the run folders
        pass
    if "scan" not in getattr(rt, "report_kinds", ()) or getattr(rt, "auto_report", "off") == "off":
        _keep_result(rt, run_id)
        return ""
    try:
        with _REPORTS:
            made = rt.write_scan_report(run_id)   # its result into its record too
    except Exception as e:
        _keep_result(rt, run_id)
        return "; its scan report was not written again: %s" % (str(e).splitlines()[0][:160] if str(e) else e)
    return "; its scan report shows it now (%s)" % ", ".join(made) if made else ""


def _keep_result(rt: Any, run_id: str) -> None:
    """The run's result into its record (reports.result.keep) where no scan report is written to keep it: with scan
    reports off, a fit kept left the record's result as it was (round 4's review)."""
    try:
        from .reports.result import keep, of_run
        folder = rt._run_dir(run_id)
        keep(folder, of_run(folder, rt.lab))
    except Exception as e:   # the record says why it lacks it; what reads the run later builds it again (of_run)
        log = getattr(getattr(rt, "gate", None), "log", None)
        if log is not None:
            log.write("report_failed", by="kelvin (automatic)", run=run_id,
                      error="its result was not kept: %s" % str(e)[:200])

# ------------------------------------------------------------------ plot_runs


def _slug(text: str) -> str:
    return re.sub(r"[^\w.-]+", "_", text).strip("_")[:40] or "figure"


CURVE_KEYS = ("run", "x", "y", "unit", "where", "label", "group", "errors", "row", "fit", "style", "assume_unit",
              "average", "color", "marker", "marker_size", "open", "line_width", "fit_label", "fit_params", "fit_color",
              "normalize", "change", "on_top", "marker_every")
# a curve's look, taken since 0.3.63: a figure an earlier Kelvin kept with them drew without them, and is drawn again so
LOOK_KEYS = ("color", "marker", "marker_size", "open", "line_width", "fit_label", "fit_params", "fit_color",
             "normalize", "change", "on_top", "marker_every")


def _normalized(pieces: List[Piece], spec: Dict[str, Any], yn: str, yu: Optional[str], unit_given: str,
                notes: List[str]) -> Tuple[List[Piece], str, str, str]:
    """A curve as a ratio to one of its own points (normalize: first, last, max, min, or the x to take it at), or its
    change from it (change: true, MR = R(B)/R(0) - 1), shown in % when its unit is: an overlay of normalised curves
    needed a hand-made expression and assume_unit, refused on its factor of 100 (Adeyemi, F323, Q063)."""
    np = _np()
    how = spec.get("normalize")
    change = bool(spec.get("change"))
    if unit_given and unit_given not in ("%", "ppm", "percent"):
        raise ToolError("a normalised curve has no unit: give unit % (or ppm), or none")
    k = 100.0 if unit_given in ("%", "percent") else 1e6 if unit_given == "ppm" else 1.0
    out = []
    for p in pieces:
        y = np.asarray(p.y, dtype=float)
        x = np.asarray(p.x, dtype=float)
        ok = np.isfinite(y) & np.isfinite(x)
        if not ok.any():
            out.append(p)
            continue
        word = str(how).strip().lower()
        if word in ("first", "true", "1", "yes"):
            at = int(np.flatnonzero(ok)[0])
        elif word == "last":
            at = int(np.flatnonzero(ok)[-1])
        elif word in ("max", "min"):
            at = int(np.nanargmax(np.where(ok, y, -np.inf)) if word == "max" else np.nanargmin(np.where(ok, y, np.inf)))
        else:
            try:
                x0 = float(how)
            except (TypeError, ValueError):
                raise ToolError("normalize is first, last, max, min or the x to take it at, not %s" % how)
            at = int(np.nanargmin(np.where(ok, np.abs(x - x0), np.inf)))
        ref = float(y[at])
        if not ref:
            raise ToolError("%s is 0 at the point to normalize by (x = %g): no ratio to it" % (yn, float(x[at])))
        out.append(p._replace(y=(y / ref - (1.0 if change else 0.0)) * k,
                              err=None if p.err is None else np.asarray(p.err, dtype=float) / abs(ref) * k))
        notes.append("%s%s: %s divided by its value at %s = %s (%s)%s" % (
            yn, " (%s)" % p.label if p.label else "", yn, "x", units.axis_texts([float(x[at])], "")[0],
            units.axis_texts([ref], yu or "")[0], ", less 1" if change else ""))
    if spec.get("fit"):
        raise ToolError("a kept fit is drawn on its curve's own values, not on a normalised curve: leave one out")
    name = "%s / %s(ref)%s" % (yn, yn, " - 1" if change else "")
    return out, name, ("%" if k == 100.0 else "ppm" if k == 1e6 else ""), ""
# colours by name, as people ask for them: the palette's own (plotting's caption names them so), and print's plain ones
COLORS = {"blue": "2a78d6", "orange": "eb6834", "green": "1baf7a", "yellow": "eda100", "pink": "e87ba4",
          "dark green": "008300", "purple": "6250d6", "red": "e34948", "black": "000000", "gray": "7f7f7f",
          "grey": "7f7f7f", "dark blue": "1b365d", "brown": "8b4513", "cyan": "17becf", "magenta": "c51b8a"}
MARKER_NAMES = {"circle": "o", "dot": "o", "square": "s", "triangle": "^", "triangle up": "^", "triangle down": "v",
                "diamond": "d", "cross": "x", "plus": "+", "D": "d"}


def _color(value: Any) -> str:
    """A curve's colour as asked: a name (blue, red, black, ...), or hex (#1f77b4)."""
    text = str(value).strip().lower()
    if text in COLORS:
        return COLORS[text]
    if re.fullmatch(r"#?[0-9a-f]{6}", text):
        return text.lstrip("#")
    if re.fullmatch(r"#?[0-9a-f]{3}", text):
        return "".join(c * 2 for c in text.lstrip("#"))
    raise ToolError("color is a name (%s) or hex (#1f77b4), not %s" % (", ".join(COLORS), value))


def _marker(value: Any) -> str:
    """A curve's marker as asked: o s ^ v d x +, or its name (circle, square, triangle, diamond, cross, plus)."""
    text = str(value).strip()
    shape = MARKER_NAMES.get(text, MARKER_NAMES.get(text.lower(), text.lower()))
    from .plotting import MARKERS
    if shape not in MARKERS:
        raise ToolError("marker is one of %s (or circle, square, triangle, diamond, cross, plus), not %s" % (
            " ".join(MARKERS), value))
    return shape


def _length(value: Any, what: str, lo: float, hi: float) -> float:
    try:
        v = float(str(value).lower().replace("pt", "").replace("px", "").strip())
    except ValueError:
        raise ToolError("%s is a number, not %s" % (what, value))
    if not lo <= v <= hi:
        raise ToolError("%s is %g to %g, not %s" % (what, lo, hi, value))
    return v


def _fit_values(f: Dict[str, Any]) -> str:
    """A kept fit's values with their errors, as a legend says them (Lucas's meeting figures, Q201)."""
    from .fitting import fmt
    names, values = list(f.get("params") or []), list(f.get("values") or [])
    errors = list(f.get("errors") or []) + [None] * len(values)
    units_ = list(f.get("units") or []) + [""] * len(values)
    return ", ".join("%s = %s" % (k, fmt(v, e, str(u or ""))) for k, v, e, u in zip(names, values, errors, units_))


def _label_says(label: str, asked: str) -> Optional[str]:
    """The unit a label names that contradicts the unit asked for its axis (µV beside mV asked), or None: one that
    names none, the same unit, a.u., or a unit of another kind (I(V) on a current asked in µA names its argument)."""
    said = units.label_unit(label, asked) if label and asked else None
    if said is None and label and asked:   # a title's unit of another kind ("Delay (ps)" asked in mm): never both
        said = units.label_claims(label)
    return said if said and not units.arbitrary(said) and not units.same(units.spelled(said), asked) else None


def _onto(src: Source, fitted: str, shown: str, axis: str, name: str) -> Tuple[float, float]:
    """How a kept fit's x or y (fitted) maps onto a curve's (shown): (k, c) with shown = k * fitted + c at every point
    of the run (resistance * 1000 is 1000 times resistance). ToolError when the curve isn't one of those."""
    if not fitted or fitted == shown:
        return 1.0, 0.0
    np = _np()
    # an average's columns, each to each: x_v * 1e6 of three scans is a multiple of their fit's x_v (Kenji, F014)
    pairs = list(zip(_split_group(shown), _split_group(fitted)))
    if len(pairs) != len(_split_group(fitted)) or len(_split_group(shown)) != len(pairs):
        pairs = []
    found = set()
    for one_shown, one_fitted in pairs:
        try:
            a, b = src.quantity(one_shown).values, src.quantity(one_fitted).values
        except ToolError:
            break
        ok = np.isfinite(a) & np.isfinite(b)
        if ok.sum() < 2 or float(np.ptp(b[ok])) <= 0:
            break
        k, c = np.polyfit(b[ok], a[ok], 1)
        if float(np.max(np.abs(a[ok] - (k * b[ok] + c)))) > 1e-6 * float(np.max(np.abs(a[ok]))):
            break
        top = float(np.max(np.abs(a[ok])))
        found.add((float("%.6g" % k), float("%.6g" % c) if abs(c) > 1e-6 * top else 0.0))
    else:
        if len(found) == 1:
            return found.pop()
    raise ToolError("%s was fitted on %s = %s, not %s: draw it on a curve of %s (or a multiple of it)" % (
        name, axis, fitted, shown, fitted))


def _fit_says_other(kept: Dict[str, Any], axis: str, own: Optional[str], asked: str, what: str) -> None:
    """Refused: a curve whose values have no unit (or none Kelvin can tell), taken as they are in the unit asked, drawn
    with a kept fit that took the same values as they are in another unit of the kind: fit_run's y_unit V and the
    figure's µV say two things of one column, one of them 10⁶ off (Kenji's journal figure, F163)."""
    if own or not asked:
        return
    spec = kept.get("spec") if isinstance(kept.get("spec"), dict) else {}
    fitted = units.spelled(str(kept.get(axis + "_unit") or ""))
    if str(spec.get(axis) or "") != what or not fitted or units.arbitrary(fitted) or units.same(fitted, asked):
        return
    if _fitted_factor(spec, axis) != 1.0 or _fitted_offset(spec, axis):   # converted from a unit of their own
        return
    try:
        k, c = units.converter(fitted, asked)
    except units.UnitError:
        return
    from .cards import num
    raise ToolError("the fit %s took %s to be in %s as it is, and this figure takes the same values in %s: one of "
                    "them is %s off. Draw them in %s, as the fit has them, or write their unit in the expression, as "
                    "unit(%s, \"%s\"), and they are converted to %s" % (
                        kept.get("name"), what, fitted, asked, "a factor of %s" % num(k) if not c else "an offset",
                        fitted, _split_group(what)[0], fitted, asked))


def _own_units(kept: Dict[str, Any], fx: Any, fy: Any) -> Tuple[Any, Any]:
    """A kept fit's curve on its columns' own values, where fit_run converted them to units asked for (T for a field in
    mT, K for a temperature in °C): less the offset and divided by the factor it applied (_fitted_factor), never one
    worked out again from the units as Kelvin reads them now (a fit 0.3.60 kept on an average of V columns asked in µV,
    taken as it was, was drawn 10⁶ too small once the average was in V: 0.3.61's review)."""
    np = _np()
    spec = kept.get("spec") if isinstance(kept.get("spec"), dict) else {}
    return ((np.asarray(fx, dtype=float) - _fitted_offset(spec, "x")) / _fitted_factor(spec, "x"),
            (np.asarray(fy, dtype=float) - _fitted_offset(spec, "y")) / _fitted_factor(spec, "y"))


def _fitted_offset(spec: Dict[str, Any], axis: str) -> float:
    """The offset fit_run added to a column's values before fitting them (273.15 for °C asked in K), 0 for none."""
    c = spec.get(axis + "_offset")
    return float(c) if isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) else 0.0


def on_column(kept: Dict[str, Any]) -> Optional[Tuple[List[float], List[float]]]:
    """A kept fit's curve (fitting.kept_curve) on its columns' own values, as the run's data are drawn: the conversion
    fit_run applied undone (_own_units), and the Analysis pane's scale steps (_before_steps); None where its steps made
    values that are no map of the column (a derivative). An accepted fit fitted in µW was drawn on the run's mW axis,
    1000 times off its data, in report.pdf and look_at (Lucas, F280); plot_runs undoes it the same way."""
    from .fitting import kept_curve
    np = _np()
    fx, fy = _own_units(kept, *kept_curve(kept))
    spec = kept.get("spec") if isinstance(kept.get("spec"), dict) else {}
    undo = _before_steps(spec.get("steps") if isinstance(spec.get("steps"), list) else [], spec)
    if undo is None:
        return None
    with np.errstate(invalid="ignore"):
        fy = (np.asarray(fy, dtype=float) - undo[1]) / undo[0]
    return [float(v) for v in fx], [float(v) for v in fy]


_CONVERTED = re.compile(r"^(?P<what>.*) converted from (?P<own>\S+) to (?P<asked>\S+)(?: .*)?$")


def _fitted_factor(spec: Dict[str, Any], axis: str) -> float:
    """The factor fit_run multiplied a column's values by before fitting them (µV asked of V: 1e6), as its fit's spec
    keeps it; for a fit kept before it kept one (0.3.60), what its notes say it converted, and 1 where they say none
    (no unit asked, values with none of their own, or taken as they are). A fit kept in the Analysis pane: 1, its
    steps say the rest (_before_steps)."""
    k = spec.get(axis + "_factor")
    if isinstance(k, (int, float)) and not isinstance(k, bool) and k and math.isfinite(k):
        return float(k)
    if spec.get("steps") or not spec.get(axis + "_unit"):
        return 1.0
    for note in spec.get("notes") or []:
        m = _CONVERTED.match(str(note))
        if m and m.group("what") == str(spec.get(axis) or ""):
            try:
                return units.factor(m.group("own"), m.group("asked"))
            except units.UnitError:
                return 1.0
    return 1.0


def scale_step(s: Dict[str, Any], yu: Optional[str], what: str, notes: List[str]
               ) -> Tuple[float, float, Optional[str]]:
    """What the Analysis pane's scale step does to y in yu: (factor, offset, y's unit after it), the one place it is
    worked out (the step itself, and a fit kept after it drawn on its column: _before_steps). A factor scales the
    values, its power of ten moving the prefix (units.scaled); a unit given with it is the person's word on the
    result's, said where Kelvin reads another (a gain of 1000: V, not kV). A unit given alone converts the values to it
    as fit_run's y_unit does (V in µV is 10⁶ times; relabelled, the volts were called µV: 0.3.61's review), takes
    values with no unit of their own, or none Kelvin can tell, in it as they are (said), and refuses one they can't be
    shown in."""
    try:
        factor = 1.0 if s.get("factor") in (None, "") else float(s["factor"])
        offset = float(s.get("offset") or 0.0)
    except (TypeError, ValueError):
        raise ToolError("a scale step's factor and offset are numbers")
    unit = units.spelled(str(s.get("unit") or "").strip())   # uV as typed is µV, as in every answer
    if factor != 1.0:
        read = units.scaled(yu, factor)
        if unit and not (read is not None and units.same(read, unit)):
            notes.append("%s × %g would be %s; taken to be in %s as the scale step gives it" % (
                what, factor, "in %s" % (read or "no unit") if read is not None else "in no unit Kelvin can tell",
                unit))
        return factor, offset, unit or read
    if not unit:
        return 1.0, offset, yu
    if yu is None:
        notes.append("the unit of %s can't be told: taken to be in %s as the scale step gives it" % (what, unit))
        return 1.0, offset, unit
    if not yu:   # the person's word in the pane on values with none (fit_run and plot_runs ask for assume_unit)
        notes.append("%s has no unit of its own: its values are taken to be in %s as the scale step gives it" % (
            what, unit))
        return 1.0, offset, unit
    try:
        k, c, shown = conversion(yu, unit, what, notes)   # °C in K with its zero
    except ToolError:
        raise ToolError("%s is in %s, which can't be shown in %s: give the scale step a factor too, and the unit is "
                        "then the one given" % (what, yu, unit))
    return float(k), float(c) + offset, shown


def _before_steps(steps: Sequence[Any], kept: Optional[Dict[str, Any]] = None) -> Optional[Tuple[float, float]]:
    """What the Analysis pane's steps did to the values a fit was kept on, where they only cropped, binned, smoothed or
    scaled them: (k, c), the fitted values being k * the column's + c (a scale to µV: 1e6, 0). None after any other
    step (a derivative, a background taken off, normalized): the fitted values are no map of the column's. A fit kept
    since 0.3.61 says (k, c) itself (its spec's "scaled", worked out by scale_step as the steps ran); before, a scale
    step's unit only relabelled, so only its factor and offset count."""
    said = (kept or {}).get("scaled")
    if isinstance(said, list) and len(said) == 2 and all(isinstance(v, (int, float)) for v in said):
        k, c = float(said[0]), float(said[1])
        return (k, c) if k and math.isfinite(k) and math.isfinite(c) else None
    k, c = 1.0, 0.0
    for s in steps:
        op = str(s.get("op") or "").strip().lower() if isinstance(s, dict) else ""
        if op in ("crop", "bin", "smooth"):
            continue
        if op != "scale":
            return None
        try:
            factor = 1.0 if s.get("factor") in (None, "") else float(s["factor"])
            offset = float(s.get("offset") or 0.0)
        except (TypeError, ValueError):
            return None
        k, c = k * factor, c * factor + offset
    return (k, c) if k and math.isfinite(k) and math.isfinite(c) else None


def scaled_by(steps: Sequence[Any], yu: Optional[str]) -> Optional[Tuple[float, float]]:
    """(k, c) the Analysis pane's steps make of a column's values in yu, where they only cropped, binned, smoothed or
    scaled them (scale_step, as they ran); None after any other step. Kept with a fit, as its spec's "scaled"."""
    k, c = 1.0, 0.0
    for s in steps:
        op = str(s.get("op") or "").strip().lower() if isinstance(s, dict) else ""
        if op in ("crop", "bin", "smooth"):
            continue
        if op != "scale":
            return None
        try:
            factor, offset, yu = scale_step(s, yu, "y", [])
        except ToolError:
            return None
        k, c = k * factor, c * factor + offset
    return (k, c) if k and math.isfinite(k) and math.isfinite(c) else None


def plot_runs(rt: Any, curves: Optional[List[Dict[str, Any]]] = None, title: str = "", x_label: str = "",
              y_label: str = "", x_unit: str = "", y_unit: str = "", x_log: Any = None, y_log: Any = None,
              x_range: Optional[Sequence[Any]] = None, y_range: Optional[Sequence[Any]] = None,
              heat_map: Optional[Dict[str, Any]] = None, formats: Optional[Sequence[str]] = None,
              name: str = "", assume_unit: Any = False, style: str = "", width: Any = "", height: Any = "",
              font_size: Any = None, grid: Any = None, ticks: str = "", legend: str = "",
              _saved: bool = False, _looks: bool = True) -> Tuple[Optional[bytes], str]:
    """The plot_runs tool: (the figure as PNG, its caption and the files it was saved as). assume_unit (or a curve's
    own): values whose unit can't be told, or can't be shown in the unit asked, are drawn in it as they are; true for
    every field, or the fields it is for (x, y, errors). style: default (the screen's), journal or slides
    (plotting.STYLES), at width and height (single, double, or a length in in, cm or mm), its font_size, grid, ticks
    (in, out) and legend (above, inside, off); saved as PNG at its dpi, SVG and PDF unless formats say otherwise. Each
    curve may say its color, marker (o s ^ v d x +), marker_size, open (markers), line_width, fit_label (its kept fit's
    legend) and fit_params (the fit's values in its legend). Labels take T_{c}, m^{2} and μ0 as lowered or raised.
    _saved: a figure's record drawn again (rebuild_figure), whose keys an earlier Kelvin took no notice of are left
    out."""
    from . import plotting
    from .fitting import S21_MODELS, kept_curve, stored
    from .reports.chart import FIT
    try:
        look = plotting.style_of(style, width, height, font_size, grid, ticks, legend)
    except ValueError as e:
        raise ToolError(str(e))
    assume_unit = assumed(assume_unit)
    title, x_label, y_label = (plotting.markup(t) if t else t for t in (title, x_label, y_label))
    np = _np()
    curves = list(curves or [])
    if not curves and not heat_map:
        curves = [{"run": "last"}]
    drawn: List[plotting.Curve] = []
    # each kept fit's curve, the one curve it was fitted to (None: several), and the colour asked for it
    owners: List[Tuple[Any, Any, str]] = []
    notes: List[str] = []
    xs_seen: List[str] = []
    ys_seen: List[str] = []
    units_y: List[str] = []
    units_x: List[str] = []
    fixed = {"x": False, "y": False}   # a column shown in the unit asked for (µV), not rescaled to another prefix
    guessed = {"x": False, "y": False}   # an axis in a unit only by assume_unit: its title says "assumed"
    several = len({str(c.get("run") or "last") for c in curves if isinstance(c, dict)}) > 1
    # a label that names its unit names its axis's (units.label_unit: "Pump-probe delay (ps)", "Signal (uV rms)"): shown
    # in it, never appended again ("(ps) (ps)": Kenji, Ngozi, Tomás); one that names another unit of the same kind as
    # the one asked is refused, never drawn wrong; a bracket that names no unit the values can take gets theirs after it
    if x_unit and _label_says(x_label, x_unit):
        raise ToolError("x_label says %s but x_unit is %s: say one" % (_label_says(x_label, x_unit), x_unit))
    lenient = bool(_saved)   # a figure's record drawn again: what an earlier Kelvin drew without is left out, said
    for n, spec in enumerate(curves):
        if not isinstance(spec, dict):
            raise ToolError("each curve is an object such as {run: 'last', x: 'smu.V', y: 'lockin.X / smu.I'}")
        takes = CURVE_KEYS if _looks else tuple(k for k in CURVE_KEYS if k not in LOOK_KEYS)
        bad = sorted(k for k in spec if k not in takes)
        if bad and lenient:   # left out of the figure's new record too
            notes.append("curve %d: left out %s, which the Kelvin that drew it first took no notice of" % (
                n + 1, ", ".join(bad)))
            spec = curves[n] = {k: v for k, v in spec.items() if k in takes}
        elif bad:   # a key no curve takes is never ignored (a where misspelled drew every row)
            raise ToolError("a curve takes %s; not %s" % (", ".join(CURVE_KEYS), ", ".join(bad)))
        assume = assumed(spec.get("assume_unit", assume_unit))
        average = bool(spec.get("average"))
        picked = pick(rt, spec.get("run") or "last", spec.get("x"), spec.get("y"), spec.get("where"), spec.get("row"),
                      str(spec.get("group") or ""), spec.get("errors"), tool="plot_runs", lenient=lenient,
                      assume=assume, average=average)
        src = picked.src
        xn, yn, xu, yu, pieces = picked.xn, picked.yn, picked.xu, picked.yu, picked.pieces
        notes += picked.notes
        unit_given = str(spec.get("unit") or y_unit or "").strip()
        if spec.get("normalize") not in (None, "", False):   # a ratio to one of its points, or its change, in %
            pieces, yn, yu, unit_given = _normalized(pieces, spec, yn, yu, unit_given, notes)
        if unit_given and _label_says(y_label, unit_given):
            raise ToolError("y_label says %s but %s is asked in %s: say one" % (_label_says(y_label, unit_given), yn,
                                                                                unit_given))
        every = lambda vs: np.concatenate([np.asarray(v, dtype=float).ravel() for v in vs]) if vs else None  # noqa
        xfactor, x_off, shown_x, ask_x, said_x, guess_x = _asked_axis(
            x_label, xu, x_unit, xn, "x", assumes(assume, "x"), notes, every([p.x for p in pieces]), picked.why_x)
        factor, y_off, shown_unit, ask_y, said_y, guess_y = _asked_axis(
            y_label, yu, unit_given, yn, "y", assumes(assume, "y"), notes, every([p.y for p in pieces]), picked.why_y)
        said = {"x": said_x, "y": said_y}
        guessed["x"], guessed["y"] = guessed["x"] or guess_x, guessed["y"] or guess_y
        for u, asked, what, why, word in ((xu, ask_x, xn, picked.why_x, said["x"]),
                                          (yu, ask_y, yn, picked.why_y, said["y"])):
            if u is None and not asked:
                notes.append("the unit of %s can't be told (%s): %s" % (what, why, "drawn as they are under its "
                                                                         "label's %s" % word if word else
                                                                         "its axis has none"))
        # a column's unit asked for is the axis's; values with none, in a unit given with its prefix (µV), stay in it,
        # and in a bare one (V) take the axis's prefix as a column's would
        fixed["y"] = fixed["y"] or bool(ask_y and (yu or plotting.prefixed(ask_y)))
        fixed["x"] = fixed["x"] or bool(ask_x and (xu or plotting.prefixed(ask_x)))
        x_named = "μ0·%s" % xn if xu and ask_x and units.via_mu0(xu, ask_x) else xn   # Oe shown in T is μ0H
        # how the curve is drawn, as asked: a marker alone draws points (a style says otherwise)
        look_of = {"marker": _marker(spec["marker"]) if spec.get("marker") not in (None, "") else "",
                   "hollow": bool(spec.get("open")),
                   "size": _length(spec["marker_size"], "marker_size", 0.3, 30) / 2.0
                   if spec.get("marker_size") not in (None, "") else 0.0,
                   "width": _length(spec["line_width"], "line_width", 0.1, 20)
                   if spec.get("line_width") not in (None, "") else 0.0,
                   "top": spec.get("on_top") not in (None, "", False, "false", "no"),
                   "every": int(_length(spec["marker_every"], "marker_every", 1, 1000))
                   if spec.get("marker_every") not in (None, "") else 1}
        style = str(spec.get("style") or ("points" if look_of["marker"] or look_of["hollow"] else "line"))
        if style not in ("line", "points", "both"):
            raise ToolError("style is line, points or both")
        color = _color(spec["color"]) if spec.get("color") not in (None, "") else ""
        given_label = plotting.markup(str(spec["label"])) if spec.get("label") else ""
        named = str(given_label or ("%s %s" % (src.run_id, yn) if several else yn) +
                    (" (mean ± standard error)" if average else ""))
        for p in pieces:
            if len(pieces) > 1:   # each row or value by what sets it apart, after the label given
                label = "%s, %s" % (given_label, p.label) if given_label else p.label
            elif picked.trace and not average and len(src.table.sizes[yn]) > 1 and not given_label:
                label = "%s (%s)" % (named, p.label)   # which row: "vna.S21 (vna.power = -40 dBm)"
            else:
                label = p.label if p.label and not given_label else named
            drawn.append(plotting.Curve(p.x * xfactor + x_off, p.y * factor + y_off, label,
                                        color if len(pieces) == 1 else "", style,
                                        p.err * factor if p.err is not None else None, **look_of))
        mine = drawn[-1] if len(pieces) == 1 else None
        if spec.get("fit"):
            fits = {f["name"]: f for f in stored(src.folder, with_data=True)}
            f = fits.get(str(spec["fit"]))
            if f is None:
                raise ToolError("%s keeps no fit %r (it keeps: %s)" % (src.run_id, spec["fit"], ", ".join(fits) or
                                                                       "none"))
            for axis_, own_u, asked_u, what in (("x", xu, ask_x, xn), ("y", yu, ask_y, yn)):
                _fit_says_other(f, axis_, own_u, asked_u, what)
            fx, fy = _own_units(f, *kept_curve(f))
            if yu in DB_UNITS and f.get("y_unit") not in DB_UNITS:
                # fitted on the column's linear values (fit_run and the Analysis pane fit a line in dB on its power,
                # a resonator on its |S21|): drawn in dB again, over the curve, not in linear power along its bottom
                fy = np.asarray(fy, dtype=float)
                if np.any(fy <= 0):   # in dB it plunges toward the crossing, then has no value (Priya's "cliff")
                    notes.append("%s fits a power at or below zero over part of its range: in dB it falls away there, "
                                 "and is drawn only where its power is above zero" % f["name"])
                with np.errstate(divide="ignore", invalid="ignore"):
                    fy = (20 if f.get("model") in S21_MODELS else 10) * np.log10(fy)   # |S21|: an amplitude
            fitted = f.get("spec") if isinstance(f.get("spec"), dict) else {}   # drawn as the curve scales its x and y
            fx, fy = np.asarray(fx, dtype=float), np.asarray(fy, dtype=float)
            steps = fitted.get("steps") if isinstance(fitted.get("steps"), list) else []
            undo = _before_steps(steps, fitted)   # fitted in the Analysis pane after its steps: their scale undone
            if undo is None:
                notes.append("%s was fitted after the Analysis pane's steps (%s): drawn as fitted, on the values they "
                             "made, not mapped onto %s" % (f["name"], ", ".join(
                                 str(st.get("op")) for st in steps if isinstance(st, dict)), yn))
            else:
                fy = (fy - undo[1]) / undo[0]
                kx, cx = _onto(src, str(fitted.get("x") or ""), xn, "x", f["name"])
                ky, cy = _onto(src, str(fitted.get("y") or ""), yn, "y", f["name"])
                fx, fy = fx * kx + cx, fy * ky + cy
            model = "" if f.get("model") in (None, "", "expression") else "%s " % f["model"]   # its curve's, by name
            # its legend in words, never its kept name (that is the caption's): "exp_irf fit (decay_irf_avg3)" put
            # an internal name in a paper's legend (Kenji, F108); fit_label as asked, fit_params its values (Q201)
            said_fit = plotting.markup(str(spec["fit_label"])) if spec.get("fit_label") else "%s%sfit%s" % (
                named + " " if len(curves) > 1 else "", model, " (failed)" if f.get("failed") else "")
            if spec.get("fit_params") and not f.get("failed"):
                said_fit += ": " + _fit_values(f)
            drawn.append(plotting.Curve(np.asarray(fx) * xfactor + x_off, np.asarray(fy) * factor + y_off, said_fit,
                                        FIT, "fit", width=look_of["width"], keyed=bool(spec.get("fit_label"))))
            asked_color = str(spec.get("fit_color") or "").strip().lower()
            owners.append((drawn[-1], mine, asked_color if asked_color in ("", "curve") else _color(asked_color)))
            notes.append("dashed %s: the fit %s kept with %s" % (said_fit, f["name"], src.run_id))
            if f.get("failed"):
                notes.append("the kept fit %s failed (%s): it is no result" % (f["name"], f["failed"]))
        xs_seen.append(x_named)
        ys_seen.append(yn)
        units_y.append(shown_unit or "")
        units_x.append(shown_x or "")
    real = [c for c in drawn if c.style != "fit"]
    free = [c for c in real if not c.color]   # a colour asked is kept; the others take the palette's, in order
    for c, color in zip(free, [k for k in plotting.colors_for(len(real)) if k not in {c.color for c in real}]):
        c.color = color
    # each kept fit dark, a colour none of the curves has, over the curve it fits, in the legend as a fit (plotting:
    # one entry for several): dashed in its curve's colour it vanished into that curve's points and error bars
    # (Kenji's fig_sampleB_decay_v2, round 3); fit_color says another (its curve's: "curve"), drawn over the points
    # all the same (Ngozi, Q164)
    for fit, mine, asked_color in owners:
        fit.color = (mine.color if mine is not None and mine.color else FIT) if asked_color == "curve" else \
            asked_color or FIT
    if len(drawn) == len(real) == 1 and not any(isinstance(c, dict) and c.get("label") for c in curves):
        real[0].label = ""   # one curve, no label given: the axis names it, and no legend
    if len({plotting.spelled(u) for u in units_y if u}) > 1 and not all(units.same(u, units_y[0]) for u in units_y):
        notes.append("the curves are in different units (%s) on one axis" % ", ".join(sorted(set(u for u in units_y
                                                                                                if u))))
    sizes = [float(np.nanmax(np.abs(v))) for v in (np.asarray(c.ys, dtype=float).ravel() for c in real)
             if np.isfinite(v).any() and np.nanmax(np.abs(v)) > 0]
    if len(sizes) > 1 and max(sizes) >= 100 * min(sizes) and not y_log:
        # said, never left flat at 0 under the largest (Ngozi's kΩ curve over two in Ω, 200 times apart: F232)
        from .cards import num
        notes.append("the curves differ about %s times in size on one axis: the smaller lie flat at this scale "
                     "(y_log, normalize, or a figure each)" % num(max(sizes) / min(sizes), 2))
    heat = None
    if heat_map:
        heat, hx, hy, hux, huy, more = _heat(rt, heat_map, assume_unit, lenient)
        if lenient:   # its new record without what it was drawn without
            heat_map = {k: v for k, v in heat_map.items() if k in HEAT_KEYS}
        # its axes take a unit asked, or a label's, as a curve's do: converted, or refused, or assumed and said so;
        # a map's bare axes under "Bias (µV)" were relabelled silently (review of 0.3.64)
        h_assume = assumed(heat_map.get("assume_unit", assume_unit))
        kx, cx, hux, ask_hx, _, guess_x = _asked_axis(x_label, hux, x_unit, hx, "x", assumes(h_assume, "x"), more,
                                                      np.asarray(heat.xs, dtype=float))
        ky, cy, huy, ask_hy, _, guess_y = _asked_axis(y_label, huy, y_unit, hy, "y", assumes(h_assume, "y"), more,
                                                      np.asarray(heat.ys, dtype=float))
        heat.xs = np.asarray(heat.xs, dtype=float) * kx + cx
        heat.ys = np.asarray(heat.ys, dtype=float) * ky + cy
        hux, huy = hux or "", huy or ""
        guessed["x"], guessed["y"] = guessed["x"] or guess_x, guessed["y"] or guess_y
        fixed["x"] = fixed["x"] or bool(ask_hx and plotting.prefixed(ask_hx))
        fixed["y"] = fixed["y"] or bool(ask_hy and plotting.prefixed(ask_hy))
        notes += more
        xs_seen.append(hx)
        ys_seen.append(hy)
        units_x.append(hux)
        units_y.append(huy)
    logs_asked = (x_log, y_log)   # the record keeps them as asked: rebuild_figure makes the same choice (|I|, log)
    x_log, y_log, y_title = _log_axes(real, drawn, x_log, y_log, units_y, ys_seen, notes, heat_map, y_label)
    lim = lambda r: tuple((list(r) + [None, None])[:2]) if r else None   # noqa: E731
    # several curves' names side by side, never " / ": "(a + b + c) / 3 / scan1.x" read as a division (Kenji)
    panel = plotting.Panel(drawn, x_label or "; ".join(dict.fromkeys(xs_seen)), units_x[0] if units_x else x_unit,
                           y_title or "; ".join(dict.fromkeys(ys_seen)), units_y[0] if units_y else "",
                           bool(x_log), bool(y_log), lim(x_range), lim(y_range), heat, x_fixed=fixed["x"],
                           y_fixed=fixed["y"], x_given=bool(x_label), y_given=bool(y_label),
                           x_assumed=guessed["x"], y_assumed=guessed["y"])
    for c in drawn:
        if (x_log and np.any(np.asarray(c.xs) <= 0)) or (y_log and np.any(np.asarray(c.ys) <= 0)):
            notes.append("values at or below 0 are left out on a log axis")
            break
    fig = plotting.Figure([panel], title or (heat_map and "map") or "", notes=list(dict.fromkeys(notes)), style=look)
    # a figure for print or slides goes as its vectors too, unless asked otherwise
    formats = [f.lower().lstrip(".") for f in (formats or (list(plotting.FORMATS) if look.inches else ["png"]))]
    bad = [f for f in formats if f not in plotting.FORMATS]
    if bad:
        raise ToolError("formats are png, svg and pdf, not %s" % ", ".join(bad))
    folder = Path(rt.data_dir) / "figures"
    folder.mkdir(parents=True, exist_ok=True)
    stem = "%s-%s" % (datetime.now().strftime("%Y%m%d-%H%M%S"),
                      _slug(name or plotting.plain(title) or ("%s map" % panel.heat.label if panel.heat is not None and
                                                              not drawn else ys_seen[0] if ys_seen else "figure")))
    base, n = stem, 1
    while any((folder / ("%s.%s" % (base, f))).exists() for f in ("json",) + tuple(plotting.FORMATS)):
        n += 1   # never over a figure made in the same second under the same name: its files and record were replaced
        base = "%s-%d" % (stem, n)
    saved = []
    from . import derivations
    sources: List[Dict[str, Any]] = []
    asked = [dict(c) for c in curves or [] if isinstance(c, dict)]
    for c in asked:   # each run by its id (not "last"), so the record draws the same figure again
        try:
            ids = [run_id_of(rt, r) for r in _run_names(c.get("run"))]   # an average's several
            c["run"] = ids[0] if len(ids) == 1 else ids
            for rid in ids:
                if rid not in [s["run"] for s in sources]:
                    sources.append(derivations.source(rt, rid))
        except (KeyError, ToolError):
            pass
    heat = dict(heat_map) if isinstance(heat_map, dict) else None
    if heat:
        try:
            heat["run"] = run_id_of(rt, str(heat.get("run") or "last"))
            sources.append(derivations.source(rt, heat["run"]))
        except (KeyError, ToolError):
            pass
    fid = str(__import__("uuid").uuid4())
    png = derivations.tag_png(plotting.to_png(fig), "%s %s" % (fid, base))
    for f in formats:
        path = folder / ("%s.%s" % (base, f))
        path.write_bytes(png if f == "png" else plotting.RENDER[f](fig))
        saved.append(str(path))
    actor = getattr(rt, "_actor_now", None)
    spec = {"curves": asked or None, "title": title, "x_label": x_label, "y_label": y_label, "x_unit": x_unit,
            "y_unit": y_unit, "x_log": logs_asked[0], "y_log": logs_asked[1],
            "x_range": list(x_range) if x_range else None,
            "y_range": list(y_range) if y_range else None, "heat_map": heat, "formats": formats, "name": name,
            "assume_unit": (sorted(assume_unit) if isinstance(assume_unit, frozenset) else True) if assume_unit
            else None, "style": look.name if look.inches else None,
            "width": look.inches if look.inches else None,
            # the figure's look as asked, so rebuild_figure draws it again the same
            "height": round(look.inches * look.aspect, 4) if look.inches and height not in (None, "") else None,
            "font_size": look.font if font_size not in (None, "") else None,
            "grid": look.grid if grid not in (None, "") else None, "ticks": ticks or None, "legend": legend or None,
            "looks": 1}   # its curves' look keys are this Kelvin's own (LOOK_KEYS), drawn again as asked
    derivations.keep_figure(folder, base, spec, sources, [Path(s).name for s in saved], "agent",
                            getattr(rt, "user", None), actor() if actor else None, fid)
    rt.gate.log.write("figure", by="agent", files=[Path(s).name for s in saved], figure=fid,
                      runs=[s["run"] for s in sources] or None)
    drawn_as = ("\nstyle: %s, %.3g in wide (%.3g x %g in; %g x %g cm), %g pt text, black on white, %s, ticks %s; the "
                "PNG at %d dpi (%d x %d pixels), the SVG and PDF as vectors" % (
                    look.name, look.inches, look.inches, round(fig.height / 72.0, 2), round(look.inches * 2.54, 2),
                    round(fig.height / 72.0 * 2.54, 2), look.font, "a grid" if look.grid else "no grid",
                    "in" if look.ticks_in else "out", look.dpi, round(fig.width * look.dpi / 72.0),
                    round(fig.height * look.dpi / 72.0))) if look.inches else ""
    return png, plotting.caption(fig) + drawn_as + "\nsaved: " + "; ".join(saved) + "\nits record: %s.json (its runs " \
        "and how it was drawn: rebuild_figure draws it again)" % base


def _log_axes(real: List[Any], drawn: List[Any], x_log: Any, y_log: Any, units_y: List[str], ys_seen: List[str],
              notes: List[str], heat_map: Any, y_label: str = "") -> Tuple[bool, bool, str]:
    """plot_runs' log axes: as asked, and where not asked, x on a log axis for a log-spaced sweep (10 Hz to 1 MHz drawn
    linear: Jordan), y beside it where its values are all above zero over two decades, and a current over three
    decades on a log axis, as |I| where it passes through zero (Ravi's diode). ys_seen: y's names, |I| where taken.
    (x_log, y_log, y's title: y_label, as |Gate current| (A) where its values were taken absolute: 'Gate current'
    over flipped signs said what they weren't, review of 0.3.64)."""
    from . import plotting
    np = _np()
    if heat_map or not real:
        return bool(x_log), bool(y_log), y_label
    auto_x = x_log is None and all(plotting.log_spaced(c.xs) for c in real)
    if auto_x:
        notes.append("x on a log axis: its sweep is log-spaced (x_log: false draws it linear)")
    ys = [np.asarray(c.ys, dtype=float).ravel() for c in real]
    if y_log is None:
        current = bool(units_y) and all(_current(u) for u in units_y)
        if current and all(plotting.decades(v) >= 3 for v in ys):
            if any(np.nanmin(v) < 0 for v in ys if np.isfinite(v).any()):
                for c in drawn:
                    c.ys = np.abs(np.asarray(c.ys, dtype=float))
                ys_seen[:] = ["|%s|" % n for n in ys_seen]
                notes.append("y drawn as |%s| on a log axis: it spans %d decades through zero (y_log: false draws "
                             "it as it is)" % ("; ".join(n.strip("|") for n in ys_seen), int(min(
                                 plotting.decades(v) for v in ys))))
                y_label = _absolute(y_label)
            else:
                notes.append("y on a log axis: it spans decades (y_log: false draws it linear)")
            return bool(x_log) or auto_x, True, y_label
        if auto_x and all(np.isfinite(v).any() and np.nanmin(v) > 0 and plotting.decades(v) >= 2 for v in ys):
            return True, True, y_label
    return bool(x_log) or auto_x, bool(y_log), y_label


def _absolute(label: str) -> str:
    """A label over absolute values: |Gate current| (A), its unit kept outside the bars; "" stays ""."""
    label = str(label or "").strip()
    if not label or label.startswith("|"):
        return label
    m = re.match(r"^(.*?\S)\s*([(\[][^()\[\]]*[)\]])$", label)
    return "|%s| %s" % (m.group(1), m.group(2)) if m else "|%s|" % label


def _current(unit: Any) -> bool:
    """Whether a unit is a current's (A, nA, µA)."""
    try:
        units.factor(str(unit or ""), "A")
    except (units.UnitError, ValueError, ZeroDivisionError):
        return False
    return bool(unit)


def rebuild_figure(rt: Any, figure: str, style: str = "", width: Any = "", height: Any = "", font_size: Any = None,
                   grid: Any = None, ticks: str = "", legend: str = "") -> Tuple[Optional[bytes], str]:
    """A saved figure drawn again from the raw data its record names, once each run is checked to be as it was
    sealed (derivations.py); in another style (and width) when asked: a screen figure again for a journal; its height,
    font_size, grid, ticks and legend as asked, else as it was drawn."""
    from . import derivations
    try:
        _, record = derivations.find_figure(Path(rt.data_dir) / "figures", figure)
    except KeyError as e:
        raise ToolError(e.args[0])
    problems = derivations.check_sources(rt, record.get("runs") or [])
    if problems:
        raise ToolError("not rebuilt: " + "; ".join(problems))
    takes = set(inspect.signature(plot_runs).parameters) - {"rt", "_saved", "_looks"}
    looks = bool((record.get("spec") or {}).get("looks"))   # kept by a Kelvin that drew a curve's color, marker...
    spec = {k: v for k, v in dict(record.get("spec") or {}).items() if k in takes}
    spec["name"] = "%s rebuilt" % (spec.get("name") or record.get("figure") or "figure")
    if style or width:   # drawn in the style asked, its files as that style's (all three, for print)
        spec.update(style=style or spec.get("style") or "", width=width or ("" if style else spec.get("width") or ""))
        spec.pop("formats", None)
        if style and not height:   # another style's own shape, unless a height is asked too
            spec.pop("height", None)
    for k, v in (("height", height), ("font_size", font_size), ("grid", grid), ("ticks", ticks), ("legend", legend)):
        if v not in (None, ""):
            spec[k] = v
    spec = {k: v for k, v in spec.items() if v is not None}
    # drawn as the record says, and what the Kelvin that first drew it took no notice of (a curve's color, x on a
    # trace) left out and said: refused, a figure 0.3.60 kept could no longer be drawn again (0.3.61's review)
    try:
        png, text = plot_runs(rt, _saved=True, _looks=looks, **spec)
    except ToolError as e:   # a unit an earlier Kelvin put on values with none, unasked (conversion): never again
        raise ToolError("not rebuilt: %s (its record holds its curves: plot_runs draws them as you ask)" % e)
    return png, "rebuilt %s from %d run%s, each as it was sealed\n%s" % (
        record.get("figure"), len(record.get("runs") or []), "" if len(record.get("runs") or []) == 1 else "s", text)


HEAT_KEYS = ("run", "x", "y", "z", "where", "unit", "log", "assume_unit")


def _z_assumed(spec: Dict[str, Any], assume_unit: Any) -> bool:
    """Whether assume_unit (the heat map's own, else the figure's) takes a map's z, its color, as it is: z is the value
    a map draws, its y as a curve's is (true or ['y']), on both kinds of map. A figure's ['errors'] once switched it on
    for a map of two swept columns and never for a trace's (0.3.63's review)."""
    return assumes(assumed(spec.get("assume_unit", assume_unit)), "y")


def _heat(rt: Any, spec: Dict[str, Any], assume_unit: Any = False, lenient: bool = False
          ) -> Tuple[Any, str, str, str, str, List[str]]:
    """A heat map's color, its axes' names and units, and what the caption adds. lenient: a saved figure's, whose keys
    no heat map takes are left out, said, as the Kelvin that drew it first took no notice of them."""
    from . import plotting
    from .pictures import grid_binned
    notes: List[str] = []
    bad = sorted(k for k in spec if k not in HEAT_KEYS)
    if bad and lenient:
        notes.append("heat map: left out %s, which the Kelvin that drew it first took no notice of" % ", ".join(bad))
    elif bad:
        raise ToolError("heat_map takes %s; not %s" % (", ".join(HEAT_KEYS), ", ".join(bad)))
    src = Source(rt, str(spec.get("run") or "last"))
    zt = str(spec.get("z") or "")
    if zt in src.traces or (not zt and src.traces and not src.scalars) or \
            (not zt and src.traces and len(src.axes) < 2 and not (spec.get("x") and spec.get("y"))):
        return _trace_heat(src, spec, zt or src.traces[0], assume_unit, notes)
    if len(src.axes) < 2 and not (spec.get("x") and spec.get("y")):
        raise ToolError("%s swept one axis: a heat map needs two (give x and y), or a trace against the one it swept "
                        "(z: a trace column%s)" % (src.run_id, ": " + ", ".join(src.traces) if src.traces else
                                                   "; this run has none"))
    xn = str(spec.get("x") or src.axes[-1])
    yn = str(spec.get("y") or src.axes[0])
    zn = str(spec.get("z") or (src.scalars[0] if src.scalars else ""))
    if not zn:
        raise ToolError("say z, the value to color")
    (xv, xu, _), (yv, yu, _), qz = src.quantity(xn), src.quantity(yn), src.quantity(zn)
    # converted, as a curve's y is: the unit's name alone once put V's values on a µV scale
    zv, zu = in_unit(qz.values, qz.unit, str(spec.get("unit") or ""), zn, notes, _z_assumed(spec, assume_unit),
                     qz.why)
    zu = zu or ""
    own = qz.unit
    fixed = bool(spec.get("unit")) and bool(own or plotting.prefixed(zu))   # shown in the unit asked for
    mask = src.mask(str(spec.get("where") or ""))
    rows = [{"x": a, "y": b, "z": c} for a, b, c, m in zip(xv.tolist(), yv.tolist(), zv.tolist(), mask) if m]
    grid = grid_binned(rows, "y", "x", "z")
    if grid is None:
        raise ToolError("the points of %s don't form a grid over %s and %s" % (src.run_id, xn, yn))
    outs, ins, z, step = grid
    if step is not None:
        from .cards import si
        notes.append("%s binned in steps of %s (read as it moved, it never takes the same values at two %s); a "
                     "cell measured more than once shows its latest point" % (xn, si(step, xu or ""), yn))
    return plotting.Heat(ins, outs, z, zn, zu, bool(spec.get("log")), fixed), xn, yn, xu or "", yu or "", notes


def _trace_heat(src: Source, spec: Dict[str, Any], key: str, assume_unit: Any, notes: List[str]
                ) -> Tuple[Any, str, str, str, str, List[str]]:
    """A trace against the column a run swept with it, as a map: the trace's own x across (frequency), the swept
    column up (vna.power), the trace as colour, a row per point. The resonator's power or flux map, which a heat map
    of two swept columns couldn't draw (Priya, Aisha: Y039, F161). Rows on other x are put on one grid (interpolated,
    said); a value of the column measured more than once shows its latest row."""
    from . import plotting
    np = _np()
    xname = "frequency" if src.x_units.get(key) == "Hz" else "x"
    x = str(spec.get("x") or "").strip()
    if x and x not in (xname, "x", key + ".x"):
        raise ToolError("%s is a trace: its map's x is its own %s (give y, the column it was swept against, e.g. %s)"
                        % (key, xname, ", ".join(src.axes) or "vna.power"))
    yn = str(spec.get("y") or next((a for a in reversed(src.axes) if a in src.table.numbers), "") or "i")
    try:
        qy = src.quantity(yn)
    except ToolError as e:
        raise ToolError("y: %s" % e)
    mask = src.mask(str(spec.get("where") or ""))
    rows = [i for i, s in enumerate(src.table.sizes[key]) if s and mask[i] and np.isfinite(qy.values[i])]
    if len(rows) < 2:
        raise ToolError("%s has %d %s trace%s%s: a map needs two or more" % (
            src.run_id, len(rows), key, "" if len(rows) == 1 else "s", " meeting where" if spec.get("where") else ""))
    if len(rows) > 2000:
        notes.append("%s: the first 2000 of its %d traces mapped" % (key, len(rows)))
        rows = rows[:2000]
    traces = [src.trace(key, i) for i in rows]
    xs0 = traces[0][0]
    same = all(t[0].shape == xs0.shape and np.allclose(t[0], xs0, rtol=0, atol=1e-9 * (np.ptp(xs0) or 1.0))
               for t in traces)
    if same:
        grid = xs0
        z = np.vstack([t[1] for t in traces])
    else:   # rows on other x (a window moved): onto one grid over them all, NaN outside each
        lo = min(float(np.nanmin(t[0])) for t in traces)
        hi = max(float(np.nanmax(t[0])) for t in traces)
        grid = np.linspace(lo, hi, max(t[0].size for t in traces))
        z = np.vstack([np.interp(grid, t[0], t[1], left=np.nan, right=np.nan) if np.all(np.diff(t[0]) > 0) else
                       np.interp(grid, t[0][::-1], t[1][::-1], left=np.nan, right=np.nan) for t in traces])
        notes.append("%s's rows are on different %s: each is put on one grid of %d points over %s (interpolated)" % (
            key, xname, grid.size, " to ".join(units.range_ends(lo, hi, src.x_units.get(key, "")))))
    ys = np.asarray([float(qy.values[i]) for i in rows])
    order = np.argsort(ys, kind="stable")
    ys, z = ys[order], z[order]
    keep = np.append(ys[1:] != ys[:-1], True)   # a value measured twice: its latest row
    if not keep.all():
        notes.append("a %s value measured more than once shows its latest %s row" % (yn, key))
        last = {}
        for k, v in enumerate(ys):
            last[v] = k
        idx = sorted(last.values())
        ys, z = ys[idx], z[idx]
    yu = qy.unit
    zv, zu = in_unit(z, src.units.get(key, ""), str(spec.get("unit") or ""), key, notes, _z_assumed(spec, assume_unit),
                     "")
    zu = zu or ""
    fixed = bool(spec.get("unit"))
    notes.append("Map: %s against %s, a row per point (%d), its own %s across" % (key, yn, len(ys), xname))
    return plotting.Heat(grid, ys, zv, key, zu, bool(spec.get("log")), fixed), xname, yn, \
        src.x_units.get(key, "") or "", yu or "", notes

# ------------------------------------------------------------------ export_run


def export_run(rt: Any, run_id: str = "last", format: str = "csv",   # noqa: A002 - the tool's own word
               bom: bool = True) -> str:
    from . import export
    rid = run_id_of(rt, run_id)
    try:
        folder = rt._run_dir(rid)
    except KeyError as e:
        raise ToolError(e.args[0] if e.args else "no run %r" % run_id)
    try:
        paths, notes = export.export(folder, format, bom, getattr(rt, "lab", None))
    except export.ExportError as e:
        raise ToolError(str(e))
    except ImportError:
        raise ToolError("%s needs NumPy, which this Kelvin does not have (csv and xlsx don't)" % format)
    rt.gate.log.write("export", by="agent", run=rid, files=[p.name for p in paths])
    live = " (a snapshot: the run is still being measured)" if rundata.being_recorded(folder) else ""
    said = "note: " if paths and paths[0].suffix in (".s1p", ".s2p") else "left out: "   # Touchstone says what it did
    return "\n".join(["%s exported%s:" % (rid, live)] + ["  %s (%s)" % (p, _size(p.stat().st_size)) for p in paths] +
                     [said + n for n in notes] +
                     ["The person can also download it from the run's tab in the Runs pane (CSV, Excel, NumPy)."]
                     [:0 if paths and paths[0].name.startswith("map") else 1])   # a map's grid: not offered there


def _size(n: int) -> str:
    for unit in ("bytes", "kB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%d %s" % (n, unit) if unit == "bytes" else "%.1f %s" % (n, unit)
        n /= 1024.0
    return "%d" % n


# ------------------------------------------------------------------ run_python


def run_python(rt: Any, code: str, runs: Optional[Sequence[str]] = None, timeout_s: float = 60.0
               ) -> Tuple[List[bytes], str]:
    """The run_python tool: (the pictures it made, what it printed and saved)."""
    from . import sandbox
    names = [str(r) for r in (runs if runs is not None else ["last"]) if str(r).strip()]
    folders: Dict[str, Path] = {}
    for name in names:
        rid = run_id_of(rt, name)
        try:
            folders[rid] = rt._run_dir(rid)
        except KeyError as e:
            raise ToolError(e.args[0] if e.args else "no run %r" % name)
    gen = rt.gate.stop_generation
    call = getattr(getattr(rt, "_client", None), "call", None)

    def stopped() -> bool:   # a person's Stop, or the MCP client cancelling the call
        return rt.gate.stop_generation != gen or bool(call is not None and call.cancelled)
    out = sandbox.run(code, folders, Path(rt.data_dir) / "python", timeout_s=timeout_s, stopped=stopped)
    # Kelvin's own record of what ran: the runs it read and its code's SHA-256 as written before it ran, which
    # import_data trusts over anything in its folder (the code may rewrite that)
    rt.gate.log.write("run_python", by="agent", runs=list(folders), seconds=round(out.seconds, 2),
                      status=out.status, folder=str(out.folder), code_chars=len(code or ""),
                      code_sha256=out.code_sha256 or None)
    return out.images, out.text()
