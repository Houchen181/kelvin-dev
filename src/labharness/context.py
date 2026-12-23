"""What a run was, decided once for every caller of the automatic analysis: the engine after a plan, a re-analysis
(runtime.analyze), a lab script's run and an import all reach analysis.analyze_run, which builds the run's RunContext
here first and reads every fact below from it (four callers once built a run's meta four ways, and an imported R(T)
was analysed against its file's clock).

A RunContext holds the x axis and its quantity (for an import: the axis it states, else the column the file swept, a
temperature in a cooldown, never its clock unless it says it is a time series), each reading's role (signal,
reference, ratio, rate, read-back, guard, clock, monitor, spread), the families of readings that share their physics (a
ratio with its parts and their rate; a lock-in's X and R), the experiment type (stated in the run's `analysis:`, else
inferred, and how), whether the run repeats without a way back, whether its swept time changes a pulse sequence's
period, whether its x was sampled in time (a ramp), whether it ended before its sweep did, and the run of the same
readings before it (for the averaging rule)."""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import analysis_recipes as recipes

# a unit's quantity, for the x axis and the experiment type (prefixes are taken off first)
_QUANTITY = {"s": "time", "K": "temperature", "°C": "temperature", "T": "field", "Oe": "field", "G": "field",
             "Hz": "frequency", "V": "voltage", "A": "current", "W": "power", "dBm": "power", "m": "position",
             "deg": "angle", "°": "angle", "rad": "angle", "Ω": "resistance", "Ohm": "resistance", "ohm": "resistance"}
_PREFIXES = {"f", "p", "n", "u", "µ", "μ", "m", "k", "M", "G"}
_MONITOR = {"temperature", "pressure"}
# what an imported table may be swept in (a temperature in a cooldown, a field): never a reading's own quantity
_SWEEPABLE = {"temperature", "field", "frequency", "voltage", "current", "position", "angle", "power"}
_CLOCK_NAMES = re.compile(r"^(time|timestamp|datetime|date|clock|t|uhrzeit|zeit|elapsed|seconds?)(_s)?$", re.I)
_TRANSVERSE = re.compile(r"(xy|yx|hall)", re.I)
TIME_SERIES = "time_series"
PREVIOUS_LOOKED = 12   # run folders looked back through for the run of the same readings before this one


def quantity(unit: Any) -> str:
    """A unit's quantity ("time" for ps, "field" for Oe, "" for one Kelvin doesn't know)."""
    u = str(unit or "").strip()
    if u in _QUANTITY:
        return _QUANTITY[u]
    if len(u) > 1 and u[0] in _PREFIXES and u[1:] in _QUANTITY:
        return _QUANTITY[u[1:]]
    if u in ("mbar", "Pa", "Torr", "bar"):
        return "pressure"
    return ""


@dataclass
class RunContext:
    x: Optional[Dict[str, Any]] = None          # {key, unit, quantity, kind}: what each curve is told against
    outer: Optional[Dict[str, Any]] = None      # the outer loop's axis, for a run that has one
    axes: List[Dict[str, Any]] = field(default_factory=list)       # the run's real axes (no repeat), x last
    measures: List[Dict[str, Any]] = field(default_factory=list)   # what is analysed (an import's sweep taken out)
    swept: Optional[Dict[str, Any]] = None      # an imported table's column that is its x, beside its clock
    clock: str = ""                             # an imported table's clock column, where x is not it
    roles: Dict[str, str] = field(default_factory=dict)
    ratios: Dict[str, Tuple[str, str]] = field(default_factory=dict)   # {ratio: (numerator, denominator)}
    families: List[List[str]] = field(default_factory=list)            # readings sharing physics, the lead first
    guards: Set[str] = field(default_factory=set)
    held: Dict[str, str] = field(default_factory=dict)                 # {read-back: the setting the run held}
    protocol: Optional[str] = None
    sequence: str = ""                          # a written pulse sequence the run played
    period: bool = False                        # its swept time changes the sequence's period (its parts follow it)
    repeat: bool = False                        # a repeat: loop over its sweep
    sampled: bool = False                       # x read during a ramp, at times, not chosen point by point
    type: str = "generic"
    stated: bool = False
    why: str = ""                               # how the type was decided, in words
    signal: str = ""                            # the reading the run says is its signal (analysis: signal:)
    imported: bool = False
    partial: bool = False
    cut: Optional[Dict[str, Any]] = None        # analysis.cut_short's, decided once
    previous: Optional[Dict[str, Any]] = None   # the run of the same readings before it: {run_id, per_point_s, noise}

    @property
    def recipe(self) -> recipes.Recipe:
        return recipes.get(self.type)

    def as_dict(self) -> Dict[str, Any]:
        """For the run's analysis (JSON): what the reports and the results workstream read."""
        return {"type": self.type, "title": self.recipe.title, "stated": self.stated, "why": self.why,
                "x": dict(self.x) if self.x else None, "outer": dict(self.outer) if self.outer else None,
                "clock": self.clock or None, "roles": dict(self.roles),
                "ratios": {k: list(v) for k, v in self.ratios.items()}, "families": [list(f) for f in self.families],
                "protocol": self.protocol, "sequence": self.sequence or None, "period": self.period,
                "repeat": self.repeat, "sampled": self.sampled, "imported": self.imported, "partial": self.partial,
                "signal": self.signal or None,
                "previous": dict(self.previous) if isinstance(self.previous, dict) else None}


def stated(meta: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """The run's own word on its analysis ({type, x, signal}), as a plan's `analysis:`, a script's
    columns(analysis=...) or an import states it; {} for none (a stored analysis' result is no statement)."""
    a = (meta or {}).get("analysis")
    if not isinstance(a, dict) or "series" in a:
        return {}
    return {k: str(a[k]) for k in ("type", "x", "signal") if isinstance(a.get(k), str) and a[k].strip()}


def _match(name: str, keys: Sequence[str]) -> Optional[str]:
    """A column by its key or the last part of it (an import's 'temperature' for its file's prefixed column)."""
    if name in keys:
        return name
    low = name.lower()
    return next((k for k in keys if k.rsplit(".", 1)[-1].lower() == low), None)


def _monotonic(np: Any, values: Sequence[Any]) -> bool:
    """A column that moves one way across the file, by far more than its noise (a temperature in a cooldown, a
    field's sweep), its steps' sign kept at 95 % of them at least."""
    from .analysis import noise_estimate
    v = np.asarray([float(x) for x in values], dtype=float)
    if v.size < 6 or not np.all(np.isfinite(v)):
        return False
    d = np.diff(v)
    moving = d[d != 0]
    if moving.size < 0.8 * d.size:
        return False
    same = max(int((moving > 0).sum()), int((moving < 0).sum()))
    return same >= 0.95 * moving.size and float(np.ptp(v)) > 20 * max(noise_estimate(v.tolist()), 1e-300)


def _physical_axis(rows: List[Dict[str, Any]], measures: List[Dict[str, Any]], want: str
                   ) -> Optional[Dict[str, Any]]:
    """An imported table's x beside the clock its file kept: the column it states (want), else the one that steps one
    way in equal steps (analysis._swept_column), else one in a quantity a sweep is made in that moves one way across
    the file (a cooldown's temperature, never a resistance that falls with it), a temperature or field first."""
    from .analysis import _number, _swept_column
    np = _np()
    scalars = [m for m in measures if m.get("kind", "scalar") == "scalar"]
    if want:
        key = _match(want, [m["key"] for m in scalars])
        if key is not None:
            return next(m for m in scalars if m["key"] == key)
    if len(scalars) < 2:   # a file's only column stays its finding, against the clock
        return None
    even = _swept_column(rows, measures)
    if even is not None:
        return even
    order = ("temperature", "field")
    found = []
    for m in scalars:
        q = quantity(m.get("unit"))
        values = [r.get(m["key"]) for r in rows]
        if q in _SWEEPABLE and all(_number(v) for v in values) and _monotonic(np, values):
            found.append((order.index(q) if q in order else len(order), m))
    return min(found, key=lambda f: f[0])[1] if found else None


def _np() -> Any:
    import numpy
    return numpy


def _played_sequence(meta: Dict[str, Any], x_key: str) -> Tuple[str, bool]:
    """(the written sequence the run played, whether its steps use the swept parameter): a sequence whose waits are
    worked out from tau changes its period as tau is swept, so a window's counts follow the period (Erik's xy4: a
    "relaxation" of 4.6 µs in signal and reference that was the 1/period count)."""
    played = meta.get("played") if isinstance(meta.get("played"), dict) else {}
    inst, _, param = x_key.partition(".")
    for name, what in played.items():
        seq = what.get("sequence") if isinstance(what, dict) else None
        if not isinstance(seq, dict):
            continue
        title = str(seq.get("sequence") or "a written sequence")
        uses = bool(param) and name == inst and re.search(r"(?<![\w.])%s(?![\w])" % re.escape(param),
                                                         json.dumps(seq, ensure_ascii=False, default=str)) is not None
        return title, uses
    return "", False


def _roles(measures: List[Dict[str, Any]], ratios: Dict[str, Tuple[str, str]], guards: Set[str],
           readbacks: Dict[str, str], held: Dict[str, str], x_key: str, columns: Sequence[str]) -> Dict[str, str]:
    from .analysis import spread_column
    parts = {p: c for c, pair in ratios.items() for p in pair}
    families = {k.split(".")[0] for c, pair in ratios.items() for k in (c,) + pair}
    out: Dict[str, str] = {}
    for m in measures:
        k, unit = m["key"], m.get("unit") or ""
        if k in guards:
            role = "guard"
        elif k in ratios:
            role = "ratio"
        elif k in parts:
            num, den = ratios[parts[k]]
            role = "reference" if k == den else "signal"
        elif k in readbacks.values() or k in held:
            role = "read-back"
        elif spread_column(k, columns):
            role = "spread"
        elif unit.endswith("/s") and k.split(".")[0] in families:
            role = "rate"
        elif unit == "s" and _CLOCK_NAMES.match(k.rsplit(".", 1)[-1]):
            role = "clock"
        elif quantity(unit) in _MONITOR and k != x_key:
            role = "monitor"
        else:
            role = "signal"
        out[k] = role
    return out


def _families(measures: List[Dict[str, Any]], ratios: Dict[str, Tuple[str, str]], roles: Dict[str, str]
              ) -> List[List[str]]:
    """Readings that share their physics, the one that leads first: a ratio, its parts and the same instrument's rate
    (a counter's contrast, signal, reference and rate show one ODMR line at one place); a lock-in's X and R."""
    keys = [m["key"] for m in measures]
    out: List[List[str]] = []
    for c, (a, b) in ratios.items():
        inst = c.split(".")[0]
        out.append([c, a, b] + [k for k in keys if roles.get(k) == "rate" and k.split(".")[0] == inst])
    by: Dict[str, Dict[str, str]] = {}
    for k in keys:
        base, _, last = k.rpartition(".")
        if base and last in ("X", "R", "x", "r"):
            by.setdefault(base, {})[last.upper()] = k
    for base, ks in by.items():
        if "X" in ks and "R" in ks:
            out.append([ks["X"], ks["R"]])
    return out


def _infer(ctx: RunContext, measures: List[Dict[str, Any]], meta: Dict[str, Any]) -> Tuple[str, str]:
    """(the experiment type, how it was told) from what the run measured, swept and played."""
    x = ctx.x or {}
    xq, xu, xk = x.get("quantity", ""), x.get("unit", ""), str(x.get("key", ""))
    if ctx.protocol:
        r = recipes.for_protocol(ctx.protocol, xu)
        if r is not None:
            return r.name, "the pulse generator played its %s protocol along %s" % (ctx.protocol, xk)
    if ctx.period:
        return "written_sequence", "the run played the written sequence %s, whose waits follow %s" % (
            ctx.sequence, xk)
    traces = [m for m in measures if m.get("kind") == "trace"]
    if traces and all(str(m.get("unit") or "").strip() == "dB" and m.get("x_unit") == "Hz" for m in traces):
        swept = ctx.axes[-1] if ctx.axes else None
        if swept is not None and quantity(swept.get("unit")) == "power":
            return "resonator_power", "traces in dB along frequency at each %s" % swept["key"]
        return "resonator", "a trace in dB along frequency"
    if ctx.imported and ctx.x is not None and ctx.x.get("key") == ctx.clock:
        return TIME_SERIES, "no column of the file was swept: it is told against its clock"
    if xq == "time":
        if xk == "time" or x.get("kind") == "time":
            return TIME_SERIES, "the run measured against time"
        if "delay" in xk.lower() or xu in ("ps", "fs"):
            return "pump_probe", "%s is a delay" % xk
        return "generic", "%s is a time no protocol or sequence says more of" % xk
    if xq == "position" and any("delay" in str(c.get("key", "")).lower() for c in meta.get("_moved") or []):
        return "pump_probe", "%s moves a delay line" % xk
    signals = [m for m in measures if ctx.roles.get(m["key"]) in ("signal", "ratio")]
    # transport: the sample read as a voltage, a current or a resistance (a photoluminescence against temperature is
    # no R(T), and a photodiode against a piezo's voltage no gate sweep)
    transport = [m for m in signals if quantity(m.get("unit")) in ("voltage", "current", "resistance")]
    if xq == "temperature" and transport:
        return "rt", "%s is a temperature, and the sample is read as %s" % (xk, transport[0]["key"])
    if xq == "field" and transport:
        return "mr", "%s is a field, and the sample is read as %s" % (xk, transport[0]["key"])
    if xq in ("voltage", "current") and transport:
        signals = transport
        inst = xk.split(".")[0]
        if xq == "voltage" and any(m["key"].split(".")[0] != inst for m in signals):
            return "gate_sweep", "%s is a voltage, and another instrument reads the sample" % xk
        return "iv", "%s is a %s, and its own instrument reads the %s" % (
            xk, xq, "current" if xq == "voltage" else "voltage")
    if ctx.imported:
        return "imported", "an imported table"
    return "generic", "nothing the run measured or swept names its kind"


def build_context(rows: List[Dict[str, Any]], axes: List[Dict[str, Any]], measures: List[Dict[str, Any]],
                  meta: Optional[Dict[str, Any]] = None, readbacks: Optional[Dict[str, str]] = None,
                  moved: Optional[Sequence[Dict[str, Any]]] = None) -> RunContext:
    """The run's context from what any caller has: its rows, axes and readings with their units, its meta (protocol,
    played sequence, guards, coverage, status, a stated analysis, the run before it), the cards' read-backs and the
    settings that moved with the sweep."""
    from .analysis import _ratios, cut_short
    meta = meta or {}
    readbacks = readbacks or {}
    moved = [c for c in moved or [] if isinstance(c, dict) and c.get("key")]
    told = stated(meta)
    ctx = RunContext(imported=bool(meta.get("imported")) or any(a.get("kind") == "imported" for a in axes),
                     protocol=meta.get("protocol") if isinstance(meta.get("protocol"), str) else None,
                     guards=set(meta.get("guards") or []), signal=told.get("signal", ""),
                     previous=meta.get("previous") if isinstance(meta.get("previous"), dict) else None)
    ctx.repeat = any(a.get("key") == "repeat" or a.get("kind") == "repeat" for a in axes)
    real = [dict(a) for a in axes if a.get("key") != "repeat" and a.get("kind") != "repeat"]
    measures = [m for m in measures if not m.get("loop")]
    x = real[-1] if real else None
    ctx.outer = real[0] if len(real) > 1 else None
    if ctx.imported and ctx.outer is None and x is not None and x.get("unit") == "s" and \
            told.get("type") != TIME_SERIES:   # a file's clock is no sweep: the column it swept is its x
        found = _physical_axis(rows, measures, told.get("x", "")) if rows else None
        if found is not None:
            ctx.swept, ctx.clock = found, x["key"]
            x = {"key": found["key"], "unit": found.get("unit", ""), "kind": "imported"}
            real = [x]
            measures = [m for m in measures if m["key"] != found["key"]]
        else:
            ctx.clock = x["key"]
    elif told.get("x") and x is not None and told["x"] != x["key"]:
        ctx.why = "its stated x %s is no axis of the run; told against %s" % (told["x"], x["key"])
    ctx.axes, ctx.measures = real, measures
    if x is not None:
        ctx.x = dict(x, quantity=quantity(x.get("unit")))
        ctx.sampled = x.get("kind") == "ramp"
    traces = [m for m in measures if m.get("kind") == "trace"]
    if traces and all(m.get("x_unit") for m in traces):   # a trace's own x is what its curves are told against
        t = traces[0]
        ctx.outer = ctx.x
        ctx.x = {"key": "frequency" if t.get("x_unit") == "Hz" else "x", "unit": t.get("x_unit", ""),
                 "quantity": quantity(t.get("x_unit")), "kind": "trace"}
    if ctx.outer is not None:
        ctx.outer = dict(ctx.outer, quantity=quantity(ctx.outer.get("unit")))
    if x is not None:   # the swept time changes the period: a protocol's along it, or a written sequence's that uses it
        ctx.sequence, uses = _played_sequence(meta, x["key"])
        played = recipes.for_protocol(ctx.protocol, "s") if ctx.protocol else None
        ctx.period = x.get("unit") == "s" and (uses or (played is not None and played.period))
    ctx.ratios = _ratios(rows, measures) if rows else {}
    swept_keys = {a["key"] for a in real} | {c["key"] for c in moved}
    ctx.held = {rb: s for s, rb in readbacks.items() if s not in swept_keys and rb not in swept_keys}
    columns = [m["key"] for m in measures] + [a["key"] for a in real]
    ctx.roles = _roles(measures, ctx.ratios, ctx.guards, readbacks, ctx.held, x["key"] if x else "", columns)
    if ctx.clock:
        ctx.roles[ctx.clock] = "clock"
    ctx.families = _families(measures, ctx.ratios, ctx.roles)
    if told.get("type") in recipes.RECIPES:
        ctx.type, ctx.stated = told["type"], True
        ctx.why = "stated by the run (analysis: type: %s)" % told["type"]
    else:
        ctx.type, why = _infer(ctx, measures, dict(meta, _moved=moved))
        ctx.why = (ctx.why + "; " if ctx.why else "") + ("inferred: " + why) + (
            " (its stated type %s is none Kelvin knows)" % told["type"] if told.get("type") else "")
    # whether it ended before its sweep did, along the run's own innermost axis (its last outer row the one it was cut in)
    ctx.cut = cut_short(meta, rows, real[-1] if real else None, real[0] if len(real) > 1 else None) if rows else None
    ctx.partial = bool(ctx.cut and ctx.cut.get("truncated"))
    return ctx


def previous_run(runs_dir: Any, run_id: str, axes: Sequence[Dict[str, Any]], measures: Sequence[Dict[str, Any]],
                 meta: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """The run before this one of the same readings over the same sweep (its run folders looked back through, a few
    at most), for the averaging rule: {run_id, per_point_s, noise: {reading: its point-to-point noise}}; None for
    none. Priya's second resonator trace averaged ten times longer at the same noise and was told "Average longer"
    again."""
    from . import rundata
    try:   # (a convenience: never in an analysis' way)
        folder = Path(runs_dir)
        names = sorted((d.name for d in folder.iterdir() if d.is_dir() and d.name < run_id), reverse=True)
    except (OSError, TypeError, ValueError):
        return None
    want_axes = [a.get("key") for a in axes if a.get("key") != "repeat"]
    want = sorted(m.get("key") for m in measures)
    for name in names[:PREVIOUS_LOOKED]:
        try:
            rec = rundata.load(folder / name, with_rows=False)
        except Exception:   # a folder that is no run, or one that can't be read now
            continue
        cols = rec.columns or {}
        if sorted(m.get("key") for m in cols.get("measures") or []) != want or \
                [a.get("key") for a in cols.get("axes") or [] if a.get("key") != "repeat"] != want_axes:
            continue
        points, took = rec.meta.get("points"), rec.meta.get("duration_s")
        noise = {}
        for s in (rec.analysis or {}).get("series") or []:
            v = s.get("scatter")
            if isinstance(v, (int, float)) and math.isfinite(v) and v > 0 and s.get("y") not in noise:
                noise[s["y"]] = float(v)
        if not noise or not isinstance(points, (int, float)) or not points or not isinstance(took, (int, float)):
            return None
        return {"run_id": name, "per_point_s": float(took) / float(points), "noise": noise}
    return None
