"""What a run was, decided once for every caller of the automatic analysis: the engine after a plan, a re-analysis
(runtime.analyze), a lab script's run and an import all reach analysis.analyze_run, which builds the run's RunContext
here first and reads every fact below from it (four callers once built a run's meta four ways, and an imported R(T)
was analysed against its file's clock).

A RunContext holds the x axis and its quantity (the column the run states, a plan's or a script's too; for an import
else the column the file swept, a temperature in a cooldown, never its clock unless it says it is a time series: clock()
decides what a clock is), each reading's role (signal,
reference, ratio, rate, read-back, guard, clock, monitor, spread), the families of readings that share their physics (a
ratio with its parts and their rate; a lock-in's X and R), the experiment type (stated in the run's `analysis:`, else
inferred, and how), whether the run repeats without a way back, whether its swept time changes a pulse sequence's
period, whether its x was sampled in time (a ramp), whether it ended before its sweep did, and the run of the same
measurement before it (for the averaging rule: previous_run)."""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from . import analysis_recipes as recipes

# a unit's quantity, for the x axis and the experiment type (prefixes are taken off first; a log's minutes and hours
# are a time too: imports keep them as written)
_QUANTITY = {"s": "time", "min": "time", "h": "time", "K": "temperature", "°C": "temperature", "T": "field",
             "Oe": "field", "G": "field",
             "Hz": "frequency", "V": "voltage", "A": "current", "W": "power", "dBm": "power", "m": "position",
             "deg": "angle", "°": "angle", "rad": "angle", "Ω": "resistance", "Ohm": "resistance", "ohm": "resistance"}
_PREFIXES = recipes.PREFIXES
_MONITOR = {"temperature", "pressure"}
# what an imported table may be swept in (a temperature in a cooldown, a field): never a reading's own quantity
_SWEEPABLE = {"temperature", "field", "frequency", "voltage", "current", "position", "angle", "power"}
_CLOCK_NAMES = re.compile(r"^(time|timestamp|datetime|date|clock|t|uhrzeit|zeit|elapsed|seconds?)(_s)?$", re.I)
_TRANSVERSE = re.compile(r"(xy|yx|hall)", re.I)
TIME_SERIES = "time_series"
PREVIOUS_LOOKED = 12   # run folders looked back through for the run of the same readings before this one
# settings that only change how long each point is averaged: two runs that differ in these alone are comparable for
# the averaging rule (a VNA's IF bandwidth and averages, a counter's integration, a lock-in's time constant)
_AVERAGING = re.compile(r"^(ifbw|if_?bw|bandwidth|bw|avg|avgs|averages?|averaging|integration|int_time|"
                        r"integration_time|nplc|aperture|tc|time_constant|timeconstant|dwell|samples|navg)$", re.I)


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


def clock(key: Any, unit: Any) -> bool:
    """A column that says when each point was taken, not what was swept, decided here for every path: a time (in any
    prefix, minutes or hours) or no unit, named as a clock is (time, t, elapsed, timestamp...). A time named otherwise
    is a sweep's (an exported Rabi's tau, a delay), and a log's clock in minutes is still its clock (a cooldown with
    'Time (min)' was told against it, F039)."""
    u = str(unit or "").strip()
    return (not u or quantity(u) == "time") and bool(_CLOCK_NAMES.match(str(key or "").rsplit(".", 1)[-1]))


def transverse(key: Any) -> bool:
    """A transverse reading by its name (R_xy, a Hall voltage): its slope in field is a Hall slope, a longitudinal
    reading's never is."""
    return bool(_TRANSVERSE.search(str(key or "")))


@dataclass
class RunContext:
    x: Optional[Dict[str, Any]] = None          # {key, unit, quantity, kind}: what each curve is told against
    outer: Optional[Dict[str, Any]] = None      # the outer loop's axis, for a run that has one
    axes: List[Dict[str, Any]] = field(default_factory=list)       # the run's real axes (no repeat), x last
    planned: List[Dict[str, Any]] = field(default_factory=list)    # the axes it swept, as recorded (its stop's)
    measures: List[Dict[str, Any]] = field(default_factory=list)   # what is analysed (an import's sweep taken out)
    swept: Optional[Dict[str, Any]] = None      # an imported table's column that is its x, beside its clock
    clock: str = ""                             # an imported table's clock column, where x is not it
    roles: Dict[str, str] = field(default_factory=dict)
    ratios: Dict[str, Tuple[str, str]] = field(default_factory=dict)   # {ratio: (numerator, denominator)}
    families: List[List[str]] = field(default_factory=list)            # readings sharing physics, the lead first
    guards: Set[str] = field(default_factory=set)
    held: Dict[str, str] = field(default_factory=dict)                 # {read-back: the setting the run held}
    # {read-back: {setting, value, tol, applied, switch}}: each set point as the run measured (engine.setpoints),
    # for the condition rule (reports/conditions.py): held only applied and within its tolerance
    setpoints: Dict[str, Dict[str, Any]] = field(default_factory=dict)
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
    peak: Optional[Dict[str, Any]] = None       # a peak a recent run of the device found (recent_peak)
    material: str = ""                          # the sample's material, where its record says (sample_material)
    key: str = ""                               # the result its plan declares its key (analysis: {key: R at base})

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
                "signal": self.signal or None, "material": self.material or None, "key": self.key or None,
                "previous": dict(self.previous) if isinstance(self.previous, dict) else None}


def stated(meta: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """The run's own word on its analysis ({type, x, signal, key}), as a plan's `analysis:`, a script's
    columns(analysis=...) or an import states it; {} for none (a stored analysis' result is no statement)."""
    a = (meta or {}).get("analysis")
    if not isinstance(a, dict) or "series" in a:
        return {}
    return {k: str(a[k]) for k in ("type", "x", "signal", "key") if isinstance(a.get(k), str) and a[k].strip()}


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


def _follows(rows: List[Dict[str, Any]], setting: str, reading: str) -> bool:
    """A read-back that followed its set point across the sweep (to a fifth of the sweep's range at every point), so
    its values are where the points were taken: one that never got there is the set point's tracking's to tell."""
    from .analysis import _number
    pairs = [(float(r[setting]), float(r[reading])) for r in rows if _number(r.get(setting)) and _number(r.get(reading))]
    if len(pairs) < 3:
        return False
    span = max(p[0] for p in pairs) - min(p[0] for p in pairs)
    return span > 0 and all(abs(a - b) <= 0.2 * span for a, b in pairs)


def _played_sequence(meta: Dict[str, Any], swept: Sequence[Dict[str, Any]]) -> Tuple[str, bool]:
    """(the written sequence the run played, whether its steps use a time the run swept): a sequence whose waits are
    worked out from tau changes its period as tau is swept, so a window's counts follow the period (Erik's xy4: a
    "relaxation" of 4.6 µs in signal and reference that was the 1/period count). swept: the run's x and the settings
    that moved with it (sets:, with:), so a plan's own tau in µs that sets pg.tau counts as pg.tau does (Kenji)."""
    played = meta.get("played") if isinstance(meta.get("played"), dict) else {}
    for name, what in played.items():
        seq = what.get("sequence") if isinstance(what, dict) else None
        if not isinstance(seq, dict):
            continue
        title = str(seq.get("sequence") or "a written sequence")
        text = json.dumps(seq, ensure_ascii=False, default=str)
        uses = False
        for a in swept:
            inst, _, param = str(a.get("key") or "").partition(".")
            if param and inst == name and quantity(a.get("unit")) == "time" and \
                    re.search(r"(?<![\w.])%s(?![\w])" % re.escape(param), text) is not None:
                uses = True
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
        elif unit and clock(k, unit):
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
    # a phase measured beside the dB trace (S21_phase in deg) is the same resonator's: never one that makes it generic
    from .analysis import phase_period
    lines = [m for m in traces if not phase_period(m["key"], m.get("unit"), m.get("x_unit"))]
    if lines and all(recipes.db_along_hz(m.get("x_unit"), m.get("unit")) for m in lines):
        swept = ctx.axes[-1] if ctx.axes else None
        if swept is not None and quantity(swept.get("unit")) == "power":
            return "resonator_power", "traces in dB along frequency at each %s" % swept["key"]
        return "resonator", "a trace in dB along frequency"
    signals = [m for m in measures if ctx.roles.get(m["key"]) in ("signal", "ratio")]
    scalars = [m for m in signals if m.get("kind", "scalar") == "scalar"]
    if not traces and scalars and all(recipes.db_along_hz(xu, m.get("unit")) for m in scalars):
        # a reading in dB along a frequency, a plan's or an import's: a resonator, never a Gaussian (an imported S21
        # got a Gaussian's Q)
        return "resonator", "%s is read in dB along frequency" % scalars[0]["key"]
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
    rates = [m for m in signals if str(m.get("unit") or "").replace(" ", "") in ("counts/s", "cps", "Hz/s") or
             (str(m.get("unit") or "").endswith("/s") and "count" in str(m.get("unit") or ""))]
    if xq == "power" and xu not in ("dBm", "dB") and rates:
        return "saturation", "%s is a light's power and %s a count rate" % (xk, rates[0]["key"])
    # transport: the sample read as a voltage, a current or a resistance (a photoluminescence against temperature is
    # no R(T), and a photodiode against a piezo's voltage no gate sweep)
    transport = [m for m in signals if quantity(m.get("unit")) in ("voltage", "current", "resistance")]
    if xq == "temperature" and transport:
        return "rt", "%s is a temperature, and the sample is read as %s" % (xk, transport[0]["key"])
    if xq == "field" and transport:
        return "mr", "%s is a field, and the sample is read as %s" % (xk, transport[0]["key"])
    if xq in ("voltage", "current") and transport:
        inst = xk.split(".")[0]
        if xq == "voltage" and any(m["key"].split(".")[0] != inst for m in transport):
            # a gate: its leakage read or guarded beside the sample's reading (a piezo's or a laser's voltage has
            # none, and a cavity's transmission peak against it was a "Dirac point"). A leakage as guard_of tells it:
            # a current guarding this drive (or one that moved with it), or its own instrument's current
            from .analysis import guard_of
            units = {m["key"]: m.get("unit") or "" for m in measures}
            drives = {xk} | {str(c.get("key")) for c in meta.get("_moved") or []}

            def leaks(k: str) -> bool:
                if k in ctx.guards:
                    g = guard_of(k, meta.get("guarding"), units.get(k, ""))
                    on = [d for d in g["drive"].split(" and ") if d]
                    return g["leak"] and (not on or bool(drives & set(on)) or k.split(".")[0] == inst)
                return k.split(".")[0] == inst and quantity(units.get(k)) == "current"
            leak = next((k for k in sorted(set(units) | set(ctx.guards)) if leaks(k)), None)
            if leak is None:
                return "imported" if ctx.imported else "generic", \
                    "%s is a voltage another instrument reads against, with no leakage of its own read (no gate)" % xk
            return "gate_sweep", "%s is a gate voltage: another instrument reads the sample, and %s its leakage" % (
                xk, leak)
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
                     previous=meta.get("previous") if isinstance(meta.get("previous"), dict) else None,
                     material=str(meta.get("material") or ""), key=told.get("key", ""),
                     peak=meta.get("recent_peak") if isinstance(meta.get("recent_peak"), dict) else None)
    ctx.repeat = any(a.get("key") == "repeat" or a.get("kind") == "repeat" for a in axes)
    real = [dict(a) for a in axes if a.get("key") != "repeat" and a.get("kind") != "repeat"]
    ctx.planned = [dict(a) for a in real]
    measures = [m for m in measures if not m.get("loop")]
    x = real[-1] if real else None
    ctx.outer = real[0] if len(real) > 1 else None
    want = told.get("x", "")
    if want and x is not None and _match(want, [x["key"]]) is not None:
        want = ""   # its own x, stated (a file's clock among them: a time series)
    notes: List[str] = []
    measured = readbacks.get(x["key"]) if x is not None and not told.get("x") and not meta.get("imported") else None
    if measured and quantity(x.get("unit")) == "temperature" and ctx.outer is None and \
            any(m["key"] == measured and m.get("kind", "scalar") == "scalar" for m in measures) and \
            any(m["key"] != measured for m in measures) and _follows(rows, x["key"], measured):
        # a temperature set point's sweep is told against the temperature the sample reached, which the run measured
        # (R(T) is R against T, never against what was asked for: Wei's "R_xx is linear in tc.setpoint"), as a plan's
        # analysis: {x: tc.T_sample} says; a run that measured only that temperature is a step response, told against
        # time (analysis.step_legs: Tom's steps were "nothing was measured")
        want = measured
        notes.append("told against %s, the temperature %s reached" % (measured, x["key"]))
    if ctx.imported and ctx.outer is None and x is not None and clock(x["key"], x.get("unit")):
        # a file's clock is no sweep: the column it swept (or the one it states) is its x, unless the file says it is
        # a time series (or states its clock as its x)
        found = _physical_axis(rows, measures, want) if rows and told.get("type") != TIME_SERIES and \
            not (told.get("x") and not want) else None
        ctx.clock = x["key"]
        if want and (found is None or _match(want, [found["key"]]) is None):
            notes.append("its stated x %s is no column of the file's" % told["x"])
        if found is not None:
            ctx.swept = found
            x = {"key": found["key"], "unit": found.get("unit", ""), "kind": "imported"}
            real = [x]
            measures = [m for m in measures if m["key"] != found["key"]]
    elif want and x is not None:
        # a stated x that is a column the run read (a plan's measured field, an import's own column): its curves are
        # told against it, on every path (an import's stated x once counted only beside its clock)
        found = next((m for m in measures if m["key"] == _match(want, [c["key"] for c in measures
                                                                       if c.get("kind", "scalar") == "scalar"])), None)
        if found is not None:
            if ctx.imported:   # the column the file listed first is one of its readings like any other
                if clock(x["key"], x.get("unit")):
                    ctx.clock = x["key"]
                else:
                    measures = measures + [{"key": x["key"], "unit": x.get("unit", ""), "kind": "scalar"}]
            measures = [m for m in measures if m["key"] != found["key"]]
            x = {"key": found["key"], "unit": found.get("unit", ""), "kind": "stated"}
            real = real[:-1] + [x]
        else:
            notes.append("its stated x %s is no column of the run's; told against %s" % (told["x"], x["key"]))
    if ctx.imported:   # a file swept nothing of its own: its columns are readings, its x the one it is told against
        ctx.planned = [dict(a) for a in real]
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
    if x is not None:
        # the swept time changes the period: a protocol's along it (in any prefix), or a written sequence's that uses
        # the time swept, as x or as a setting that moved with it (a plan's tau in µs that sets pg.tau)
        ctx.sequence, uses = _played_sequence(meta, [x] + moved)
        played = recipes.for_protocol(ctx.protocol, x.get("unit", "")) if ctx.protocol else None
        ctx.period = uses or (played is not None and played.period)
    ctx.ratios = _ratios(rows, measures) if rows else {}
    swept_keys = {a["key"] for a in real + ctx.planned} | {c["key"] for c in moved}
    ctx.held = {rb: s for s, rb in readbacks.items() if s not in swept_keys and rb not in swept_keys}
    points = meta.get("setpoints") if isinstance(meta.get("setpoints"), dict) else {}
    ctx.setpoints = {rb: dict(v) for rb, v in points.items() if rb in ctx.held and isinstance(v, dict)}
    columns = [m["key"] for m in measures] + [a["key"] for a in real]
    ctx.roles = _roles(measures, ctx.ratios, ctx.guards, readbacks, ctx.held, x["key"] if x else "", columns)
    if ctx.clock:
        ctx.roles[ctx.clock] = "clock"
    ctx.families = _families(measures, ctx.ratios, ctx.roles)
    if told.get("type") and told["type"] not in recipes.RECIPES:   # a type stated by its title ("R(T)": Ngozi)
        titled = {r.title.lower(): r.name for r in recipes.RECIPES.values()}
        told["type"] = titled.get(told["type"].strip().lower(), told["type"])
    if told.get("type") in recipes.RECIPES:
        ctx.type, ctx.stated = told["type"], True
        notes.append("stated by the run (analysis: type: %s)" % told["type"])
    else:
        ctx.type, why = _infer(ctx, measures, dict(meta, _moved=moved))
        notes.append(("inferred: " + why) + (
            " (its stated type %s is none Kelvin knows)" % told["type"] if told.get("type") else ""))
    ctx.why = "; ".join(notes)   # every note kept: a stated type never hides that its stated x wasn't a column
    # whether it ended before its sweep did, along the run's own innermost axis (its last outer row the one it was cut
    # in): the axes it swept, whatever its curves are told against
    planned = ctx.planned
    ctx.cut = cut_short(meta, rows, planned[-1] if planned else None, planned[0] if len(planned) > 1 else None) \
        if rows else None
    ctx.partial = bool(ctx.cut and ctx.cut.get("truncated"))
    return ctx


def sample_material(data_dir: Any, meta: Optional[Dict[str, Any]]) -> str:
    """The material of the sample a run measured, from the lab's sample records by the run's device ("" where none is
    recorded): what a gate sweep's peak may be called (a Dirac point only on a Dirac material: analysis._headline)."""
    meta = meta or {}
    name = str(meta.get("device_name") or meta.get("device") or "")
    if not name or data_dir is None:
        return ""
    try:   # (a convenience: never in an analysis' way)
        from .samples import SampleBook
        device = meta.get("device")
        _, found = SampleBook(data_dir).find(str(device) if device and str(device) != name else None, name)
    except Exception:   # no sample book, or one that can't be read now
        return ""
    return str((found or {}).get("material") or "")


def _whose(meta: Dict[str, Any]) -> Dict[str, Any]:
    """A run's marks of whose work it is (its project, chat and unshared work's flags: catalog.MARKS)."""
    from .catalog import MARKS
    return {k: meta.get(k) for k in ("project",) + tuple(MARKS) if meta.get(k)}


def _shown_beside(prev: Dict[str, Any], mine: Dict[str, Any]) -> bool:
    """May a run's id and noise be written into this run's analysis, which anyone who sees this run reads: the same
    work's (the same marks), or shared work of the same project (no unshared work's flag of its own). Another project's
    or chat's unshared run never is (its id carries its plan's name)."""
    a, b = _whose(prev), _whose(mine)
    if a == b:
        return True
    flags = [k for k in a if k not in ("project", "chat")]
    return not flags and a.get("project") == b.get("project")


def _sweep_of(plan_text: str) -> Any:
    """A plan's sweep as written (its sweep: and time:), to tell runs over the same sweep; None where none is read."""
    try:
        import yaml
        data = yaml.safe_load(plan_text) if plan_text else None
    except Exception:   # a plan that can't be read now: no sweep to compare
        return None
    if not isinstance(data, dict):
        return None
    return json.dumps({k: data.get(k) for k in ("sweep", "time")}, sort_keys=True, default=str)


def _same_setup(a: Any, b: Any) -> bool:
    """Two runs' setups alike but in how long each point is averaged (_AVERAGING: a VNA's IF bandwidth and averages,
    a counter's integration): a run at another power, span or excitation is no run of the same measurement."""
    a, b = (a if isinstance(a, dict) else {}), (b if isinstance(b, dict) else {})
    return all(_AVERAGING.match(str(k).rsplit(".", 1)[-1]) for k in set(a) | set(b) if a.get(k) != b.get(k))


def previous_run(runs_dir: Any, run_id: str, axes: Sequence[Dict[str, Any]], measures: Sequence[Dict[str, Any]],
                 meta: Optional[Dict[str, Any]] = None, plan_text: str = "",
                 sees: Optional[Callable[[Dict[str, Any]], bool]] = None) -> Optional[Dict[str, Any]]:
    """The run before this one of the same measurement (its run folders looked back through, a few at most), for the
    averaging rule: {run_id, per_point_s, noise: {reading: its point-to-point noise}}; None for none. The same
    readings and axes, the same sweep as its plan wrote it (plan_text), the same setup but for its averaging (meta's
    setup), and a run whose id and noise may be shown beside this one (_shown_beside, and sees: the viewer's own
    may_see, where there is one). Priya's second resonator trace averaged ten times longer at the same noise and was
    told "Average longer" again; a trace at 40 dB less drive, noisier in dB for that, is no such run."""
    from . import rundata
    meta = meta or {}
    try:   # (a convenience: never in an analysis' way)
        folder = Path(runs_dir)
        names = sorted((d.name for d in folder.iterdir() if d.is_dir() and d.name != run_id and
                        d.name[:15] <= run_id[:15]), reverse=True)
    except (OSError, TypeError, ValueError):
        return None
    # runs started in one second are told apart by when each started, never by their plans' names (0.3.62's L02)
    mine = str(meta.get("started") or "")
    same = [n for n in names if n[:15] == run_id[:15]]
    if same:
        def started(name: str) -> str:
            try:
                return str(rundata.load(folder / name, with_rows=False).meta.get("started") or "")
            except Exception:   # a folder that can't be read now: it is no run before this one
                return "~"
        late = {n for n in same if not mine or not started(n) < mine}
        names = [n for n in names if n not in late]
    want_axes = [a.get("key") for a in axes if a.get("key") != "repeat"]
    want = sorted(m.get("key") for m in measures)
    sweep = _sweep_of(plan_text)
    for name in names[:PREVIOUS_LOOKED]:
        try:
            rec = rundata.load(folder / name, with_rows=False)
        except Exception:   # a folder that is no run, or one that can't be read now
            continue
        cols = rec.columns or {}
        if sorted(m.get("key") for m in cols.get("measures") or []) != want or \
                [a.get("key") for a in cols.get("axes") or [] if a.get("key") != "repeat"] != want_axes:
            continue
        if not _shown_beside(rec.meta, meta) or (sees is not None and not sees(rec.meta)):
            continue
        if _sweep_of(rec.plan_text) != sweep or not _same_setup(rec.meta.get("setup"), meta.get("setup")):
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


RECENT_S = 3 * 3600   # how far back a peak of the device's still tells what a sweep near it shows


def recent_peak(runs_dir: Any, run_id: str, axes: Sequence[Dict[str, Any]], meta: Optional[Dict[str, Any]] = None,
                sees: Optional[Callable[[Dict[str, Any]], bool]] = None) -> Optional[Dict[str, Any]]:
    """The peak (or dip) a run of the same device found along the same x in the last hours: {run_id, at (HH:MM), x,
    y, center, width, unit}; None for none. A sweep over part of it is judged against it (analysis._peak_flank): Prof.
    Adeyemi's flank, measured minutes after the full peak, was "linear; extend the range"."""
    from . import rundata
    meta = meta or {}
    x = next((a.get("key") for a in reversed(list(axes)) if a.get("key") != "repeat"), None)
    device = str(meta.get("device") or meta.get("device_name") or "")
    try:
        mine = datetime.strptime(run_id[:15], "%Y%m%d-%H%M%S")
        folder = Path(runs_dir)
        names = sorted((d.name for d in folder.iterdir() if d.is_dir() and d.name != run_id and
                        d.name[:15] <= run_id[:15]), reverse=True)
    except (OSError, TypeError, ValueError):
        return None
    for name in names[:PREVIOUS_LOOKED * 2]:
        try:
            then = datetime.strptime(name[:15], "%Y%m%d-%H%M%S")
            if (mine - then).total_seconds() > RECENT_S:
                return None
            rec = rundata.load(folder / name, with_rows=False)
        except Exception:   # a folder that is no run, or one that can't be read now
            continue
        his = str(rec.meta.get("device") or rec.meta.get("device_name") or "")
        if (device or his) and his != device or rec.meta.get("status") != "done":
            continue
        if not _shown_beside(rec.meta, meta) or (sees is not None and not sees(rec.meta)):
            continue
        for s in (rec.analysis or {}).get("series") or []:
            if s.get("x") != x or s.get("kind") not in ("peak", "dip") or s.get("group"):
                continue
            got = {str(r.get("name")): r for r in s.get("results") or [] if isinstance(r.get("num"), (int, float))}
            centre = got.get("center")
            width = next((got[k] for k in got if k.startswith(("FWHM", "width", "HWHM"))), None)
            if centre is None or width is None or not width["num"]:
                continue
            return {"run_id": name, "at": then.strftime("%H:%M"), "x": x, "y": s.get("name") or s.get("y"),
                    "readings": [s.get("y"), s.get("name")], "kind": s["kind"], "center": float(centre["num"]),
                    "width": abs(float(width["num"])), "unit": str(centre.get("unit") or "")}
    return None
