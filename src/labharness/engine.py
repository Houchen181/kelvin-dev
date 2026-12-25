"""The run engine: validate → preflight → dry run on twins → one approval → execute → log.

Every set goes through the safety gate, so limits, ramps, guards and
interlocks apply inside plans exactly as they do for direct commands.
"""
from __future__ import annotations

import math
import re
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from . import expr, frames, pulses, techniques, words
from ._version import __version__
from .analysis import analyze_run, card_readbacks, dark, full_scales, guarding as guard_readings, hands_known, \
    lab_edges
from .cards import num
from .chain import derived_readings
from .conditions import typed
from .reports.conditions import applied
from .context import previous_run
from .eventlog import EventLog, RunFolderError, RunStore, plan_text
from .forecast import Forecast, action_of, floats, runs
from .gate import (SETTINGS_SET, ApprovalRequest, SafetyGate, SimulationApprover, _dur, _same, _toward_safe,
                   applied_by, drive_place, feeds_of, paces, place_of)
from .instrument import InstrumentOff, SensorError, Stopped
from .lab import error_words
from .labconfig import Allowed
from .monitor import Approach, rate_per_s, switch_words
from .plans import MAX_POINTS, Axis, Plan, PlanError, Stabilize, Step, load_plan
from .runstops import RunStops
from .timing import Took, away as away_from_safe, settings_of, steps as timing_steps

# An instrument that passed its health check is checked again only after this long (or after a run on it fails):
# checked before it is used, as at the bench, not before every scan of a series or a queue.
HEALTHY_FOR = 600.0
# A set point in a plan's setup that holds the run longer than this before its first point is said in the report:
# nothing is measured on the way (a ramp: sweep measures while it ramps).
LONG_WAIT_S = 120.0
# A ramp away from safe reads its drive's guards at every point and between points, as often as a set point's wait
# reads them (gate._wait): a 50th of the leg's time, at least every this many lab seconds.
GUARD_EVERY_S = 5.0


class _Abort(Exception):
    pass


class _Tripped(_Abort):
    """A guard's trip ended the run: key, the drive that tripped (its clean-up holds temperature and field)."""

    def __init__(self, message: str, key: str = ""):
        super().__init__(message)
        self.key = key


def _transient(e: BaseException) -> bool:
    """A fault that can pass, worth a plan's retry: an instrument that didn't answer in time, a garbled reply, a link
    that dropped for a moment. Not a sensor that says it is faulty, a stop, an instrument switched off, or a bug."""
    return not isinstance(e, (_Abort, SensorError, Stopped, InstrumentOff, KeyError, TypeError, AttributeError,
                              NameError))


def _num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def canonical(lab: Any, key: str) -> str:
    """instr.param for a key as plans, interlocks and watches write it (the lab's own name for it too)."""
    try:
        inst, spec = lab.resolve(str(key))
    except KeyError:
        return str(key)
    return "%s.%s" % (inst.name, spec.name)


def need(lab: Any, out: Dict[str, Dict[str, str]], key: str, why: str) -> None:
    """A reading work needs, added to out ({instr: {reading: what for}}); the first reason given for it is kept."""
    instr, dot, param = canonical(lab, key).partition(".")
    if dot:
        out.setdefault(instr, {}).setdefault(param, why)


def reading_takes(lab: Any, key: str, why: str) -> List[Tuple[str, str]]:
    """A reading work reads, with what asking it takes: the switch it is read only under (read_when), a trace's x
    axis (its start and stop, origin and step, or x values) and the readings its values are worked out from (y:)."""
    out = [(key, why)]
    try:
        inst, spec = lab.resolve(key)
    except KeyError:
        return out
    key = "%s.%s" % (inst.name, spec.name)
    takes = [spec.read_when] + list(spec.axis or ()) + list(spec.axis_step or ()) + [spec.x_values]
    if spec.y:   # its own raw numbers aside, the card's readings its expression names
        takes += [n for n in re.findall(r"[A-Za-z_]\w*", spec.y) if n in inst.card.params]
    return out + [("%s.%s" % (inst.name, p), "reading %s takes it" % key) for p in dict.fromkeys(takes)
                  if p and p != spec.name]


def watch_edge(lab: Any, w: Dict[str, Any]) -> str:
    """A lab watch's edges in words, with the reading's unit: "attodry.T above 10 K"."""
    try:
        show = lab.resolve(w["read"])[1].show
    except KeyError:
        show = num
    edges = (["below %s" % show(w["below"])] if w.get("below") is not None else []) + (
        ["above %s" % show(w["above"])] if w.get("above") is not None else [])
    return "%s %s" % (w["read"], " or ".join(edges))


@dataclass
class RunReport:
    status: str                     # done | aborted | refused | declined
    plan: str
    message: str
    run_id: Optional[str] = None
    points: int = 0
    duration_s: float = 0.0
    rows: List[Dict[str, Any]] = field(default_factory=list)
    path: Optional[str] = None
    would_ask: List[str] = field(default_factory=list)
    dry_run: Optional["RunReport"] = None
    analysis: Optional[Dict[str, Any]] = None
    warnings: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "done"

    def __str__(self) -> str:
        return self.message


def external_reference(inst: Any) -> bool:
    """A lock-in locked to an external reference (an SR830's reference source set to external: a chopper, a pump's
    modulation): its own sine output is no excitation of what it reads, so its amplitude at 0 V says nothing of
    the run (Kenji, F281). Read from the card's reference-source setting, when it has one."""
    for p in inst.card.params.values():
        if p.type != "enum" or p.get_cmd is None:
            continue
        words = ("%s %s" % (p.name, p.label)).lower()
        if not ("ref" in words and ("source" in words or p.name.lower() in ("reference", "ref", "ref_source"))):
            continue
        try:
            now = inst.read(p.name)
        except Exception:
            continue
        if "ext" in str(now).lower():
            return True
    return False


def own_chain(lab: Any, measured: Iterable[str], chain: Any = None) -> Any:
    """The measurement chain to judge a run's excitation by: the one on record, else, for a run that reads a lock-in,
    that lock-in's own sine output (its one numeric drive) as the excitation of the readings it takes. A beginner's
    lock-in sweep with lockin.amplitude at 0 V and no chain on record had no word of it on its card, and was told
    "raise the excitation or averaging, or check the wiring" after (Mei, 2026-12-23). None when neither tells."""
    if isinstance(chain, dict) and (chain.get("excitation") or {}).get("source"):
        return chain
    keys = [canonical(lab, k) for k in measured]
    for name in dict.fromkeys(k.split(".")[0] for k in keys):
        inst = lab.instruments.get(name)
        if inst is None or "lock-in" not in str(inst.card.kind).lower() or external_reference(inst):
            continue
        outs = [p for p in inst.card.drives if p.numeric and p.set_cmd is not None and p.safe == 0]
        if len(outs) == 1:
            return {"excitation": {"source": "%s.%s" % (name, outs[0].name), "own": True},
                    "readings": {k: {} for k in keys if k.split(".")[0] == name}}
    return chain


def driven_by(lab: Any, keys: Iterable[str], actions: Iterable[Tuple[str, str]] = ()) -> Dict[str, str]:
    """The instruments work drives, each with one thing it drives there ({instr: "instr.param"}): those whose drives
    it sets (keys), and those whose card's action it does that drives the sample (actions: (instr, action)). What a
    lab watch scoped to the runs that drive its own instruments goes by (runstops.watch_stops, RunEngine.driven)."""
    out: Dict[str, str] = {}
    for raw in keys:
        try:
            inst, spec = lab.resolve(raw)
        except KeyError:
            continue
        if spec.is_drive:
            out.setdefault(inst.name, "%s.%s" % (inst.name, spec.name))
    for instr, name in actions:
        try:
            action = lab.instruments[instr].card.actions[name]
        except KeyError:
            continue
        if action.drives:
            out.setdefault(instr, "%s.%s" % (instr, name))
    return out


def breaches(lab: Any, rows: List[Dict[str, Any]], start: Dict[str, Any], end: Dict[str, Any],
             reason: str = "") -> List[str]:
    """What a run's own recorded readings show of the lab's interlocks and watches, in words for its assessment (a
    plan's, a lab script's): the first point where an interlock's condition failed while its drive was away from safe
    (by the drive's place in that row, else at the run's start or end: gate.Place), and the first where a lab watch's
    reading left its range, unless that watch is what stopped it. A laser warmed the sample to 10.4 K with the field
    held at -874 mT under "T_sample < 10", and the run said "no problems found" (Tomás, 2026-12-23: no monitor ran);
    the same sweep as a lab script still did after that was fixed for plans (review of 0.3.61). Where more points went
    past, how many and the furthest too, with the digits that tell a reading from the edge: "20 K at point 4, above
    the lab watch's 20 K" hid 25 K and 30 K at points 5 and 6 (Sam, W042)."""
    from .gate import shown_against
    out: List[str] = []

    def at(snap: Dict[str, Any], key: str) -> Any:
        instr, _, param = key.partition(".")
        v = (snap.get(instr) or {}).get(param) if isinstance(snap, dict) else None
        return None if isinstance(v, str) else v

    def furthest(spec: Any, past: List[Tuple[int, float]], edge: Any) -> str:
        """", 3 points past it, up to 30 K at point 6" for more than one point past an edge; "" for one."""
        if len(past) < 2 or not _num(edge):
            return ""
        k, v = max(past, key=lambda p: abs(p[1] - edge))
        return ", %d points past it, up to %s at point %d" % (len(past), shown_against(spec, v, edge), k)

    for lock in lab.config.interlocks:
        cond = canonical(lab, lock.require.key)
        if "the interlock on %s" % lock.drive in (reason or ""):
            continue   # it is what stopped the run: said as such
        try:
            inst, spec = lab.resolve(lock.drive)
        except KeyError:
            continue
        back = "%s.%s" % (inst.name, spec.readback) if spec.readback else ""
        ends = [place_of(lock.drive, spec, at(s, lock.drive), at(s, back) if back else None)
                for s in (start, end) if at(s, lock.drive) is not None]
        first, past = None, []
        for k, row in enumerate(rows, 1):
            value = row.get(cond)
            if not _num(value) or lock.require.check(lambda _i, _p: value)[0]:
                continue
            if lock.drive in row or back in row:
                where = place_of(lock.drive, spec, row.get(lock.drive, at(start, lock.drive)), row.get(back),
                                 "" if back in row else "not recorded")
                up = where.set is not None and where.away()
            else:
                where = next((p for p in ends if p.away()), None)
                up = where is not None
            if not up:
                continue
            past.append((k, value))
            if first is None:   # where it was set says it, when that is away and its reading wasn't recorded (a
                # script's own column)
                shown = spec.show(where.set) if back not in row and lock.drive in row and \
                    spec.distance(where.set) > 0 else where.words()
                first = (k, value, shown)
        if first is not None:
            cspec = lab.resolve(cond)[1]
            out.append("interlock: %s needs %s, but the run recorded %s %s at point %d while %s was %s%s: the "
                       "monitor brings %s to safe when it is watching (is it running?)" % (
                           lock.drive, lock.require.text, cond, shown_against(cspec, first[1], lock.require.value),
                           first[0], lock.drive, first[2], furthest(cspec, past, lock.require.value), lock.drive))
    for w in lab.config.watches:
        key = canonical(lab, w["read"])
        if "a watch" in (reason or "") and key in reason:
            continue   # it is what stopped the run: said as such
        found, over_at = None, []
        for k, row in enumerate(rows, 1):
            value = row.get(key)
            if not _num(value):
                continue
            over = w.get("above") is not None and value > w["above"]
            under = w.get("below") is not None and value < w["below"]
            if over or under:
                over_at.append((k, value))
                found = found or (k, value, "above" if over else "below")
        if found is not None:
            rspec = lab.resolve(key)[1]
            limit = w["above"] if found[2] == "above" else w["below"]
            out.append("the run recorded %s %s at point %d, %s the lab watch's %s%s" % (
                key, shown_against(rspec, found[1], limit), found[0], found[2], rspec.show(limit),
                furthest(rspec, over_at, limit)))
    return out


def ramp_rates(lab: Any, plan: Plan) -> Dict[str, List[Any]]:
    """The rates a plan's ramps set, on each card's rate parameter ({magnet.rate: [0.5]}), in their legs' order: the
    one place what a ramp's legs set is known, so the run's approval, its held conditions, what it put back, its
    provenance and its reports all read the rate that ran. A plan whose legs set magnet.rate to 0.5 T/min was held at
    its start's 0.2 T/min in its provenance (Prof. Adeyemi, 2026-12-23)."""
    out: Dict[str, List[Any]] = {}
    for a in plan.axes:
        if a.kind != "ramp":
            continue
        try:
            rate_param = lab.resolve(a.key)[1].rate_param
        except (KeyError, ValueError):
            continue
        rates = [leg.rate for leg in a.segments if leg.rate is not None]
        if rate_param and rates:
            out.setdefault("%s.%s" % (a.instr, rate_param), []).extend(rates)
    return out


def legs_rates(lab: Any, plan: Plan) -> Tuple[Dict[str, Any], Set[str]]:
    """(the rate parameters a plan's ramps hold at one rate, {magnet.rate: 0.5}; those they move between several): a
    run held the one at its legs' rate, and the others moved as a sweep's own setting does (RunEngine.held,
    held_as_ran)."""
    rates = ramp_rates(lab, plan)
    return ({k: rs[0] for k, rs in rates.items() if len(set(rs)) == 1},
            {k for k, rs in rates.items() if len(set(rs)) > 1})


def held_as_ran(lab: Any, held: Dict[str, Any], plan_text: str) -> Dict[str, Any]:
    """A run's held conditions (its meta's held, its card's) with its ramps' rates as their legs set them (legs_rates),
    as RunEngine.held keeps them since 0.3.63: one rate held at it, several not held at all. A run kept before still
    read "held while it measured: magnet.rate 0.2 T/min" for a 0.5 T/min ramp, in its provenance and describe_run
    (Prof. Adeyemi; review of 0.3.63). A plan this lab can't read now: held as it was kept."""
    if not held or "ramp" not in str(plan_text or ""):
        return held
    try:
        at, moved = legs_rates(lab, load_plan(plan_text))
    except Exception:
        return held
    out = {k: v for k, v in held.items() if k not in moved}
    for key, rate in at.items():
        try:
            spec = lab.resolve(key)[1]
            if spec.distance(rate) > 0:
                out[key] = spec.show_set(rate)
            else:   # at its safe value: no condition, as held() leaves it out
                out.pop(key, None)
        except Exception:
            continue
    return out


def _nothing() -> Any:
    import contextlib
    return contextlib.nullcontext()


class RunEngine:
    def __init__(self, gate: SafetyGate, store: Optional[RunStore] = None):
        self.gate = gate
        self.lab = gate.lab
        self.store = store or RunStore(None)
        # called with {"event": "start" | "point" | "end", ...} so a UI can follow a run live
        self.progress: Optional[Callable[[Dict[str, Any]], None]] = None
        self.analyze = True
        self._healthy: Dict[str, float] = {}   # instrument -> when (monotonic) it last passed a health check
        # what the run says while it only writes files (its record finished, its timings kept): it uses no instrument
        # then (LabLock.aside, given by the runtime), so Bring to safe never waits on a data folder that stalled
        self.files_only: Callable[[], Any] = _nothing
        # the instruments the plan running now drives (driven), while it runs; None between runs: what a lab watch
        # scoped to the runs that drive its own goes by, the monitor's on the real run and a rehearsal's
        self.driving: Optional[Set[str]] = None

    def _emit(self, **event: Any) -> None:
        if self.progress is not None:
            try:
                self.progress(event)
            except Exception:
                pass  # a broken display must never stop an experiment

    def followed(self, axis: Axis) -> Optional[str]:
        """The reading a ramp follows (instr.param): its read:, else its card's readback; None when there is none."""
        if axis.read:
            return "%s.%s" % axis.read
        try:
            readback = self.lab.resolve(axis.key)[1].readback
        except KeyError:
            return None
        return "%s.%s" % (axis.instr, readback) if readback else None

    def moved_readings(self, steps: List[Step], was: Dict[str, Any]) -> Set[str]:
        """The readings (instr.param) whose own drive these steps take away from where `was` (a snapshot) had it:
        tc.setpoint 1.6 → 10 K moves tc.T_sample. Compared as the card reads them: magnet.rate moves no reading, nor
        a heater_range `off` (YAML's False) that was "off" already; both once took the reading off held."""
        out: Set[str] = set()
        for s in steps:
            try:
                inst, spec = self.lab.resolve(s.key)
            except (KeyError, ValueError):
                continue
            if not spec.readback:
                continue
            values = was.get(inst.name) if isinstance(was.get(inst.name), dict) else {}
            try:
                a, b = spec.coerce(s.value), spec.coerce(values.get(spec.name))
                same = abs(a - b) <= max(spec.tol or 0.0, 1e-9 * max(abs(a), abs(b))) if spec.numeric else a == b
            except Exception:   # not read (an error, none): it may have moved
                same = False
            if not same:
                out.add("%s.%s" % (inst.name, spec.readback))
        return out

    def held(self, plan: Plan, snapshot: Dict[str, Any], before: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
        """The conditions a run was taken in, with units: every drive away from its safe value that the plan
        doesn't sweep, and the temperature and field readings (for the run's card and catalog), never the reading a
        swept drive's readback follows (a set point swept 10 to 300 K held T_sample at its start, 1.6 K: Okafor,
        2026-12-22). before: the lab as the run started, before its setup; a reading whose own drive the setup
        moved was read before that move, so it is no condition the run measured in."""
        swept = {a.key for a in plan.axes} | {self.followed(a) for a in plan.axes if a.kind == "ramp"} \
            | {k for k, _ in plan.swept_settings()}
        for key in list(swept):
            try:
                inst, spec = self.lab.resolve(str(key))
            except (KeyError, ValueError):
                continue
            if spec.readback:
                swept.add("%s.%s" % (inst.name, spec.readback))
        moved = self.moved_readings(plan.setup, before) if before is not None else set()
        setup = {s.key for s in plan.setup}   # held as the plan set it: smu.V 1.23456 V, never 1.235 V
        # a ramp's rate as its legs set it (one rate: held at it; several: it moved, as a sweep's own setting does),
        # never the rate the run found before its legs set theirs (Prof. Adeyemi's 0.2 T/min for a 0.5 T/min ramp)
        set_by_legs, moved_rates = legs_rates(self.lab, plan)
        swept |= moved_rates
        out: Dict[str, str] = {}
        for name, values in (snapshot or {}).items():
            inst = self.lab.instruments.get(name)
            if inst is None or not isinstance(values, dict):
                continue
            for pname, v in values.items():
                key = "%s.%s" % (name, pname)
                if key in set_by_legs:
                    setup.add(key)
                    v = set_by_legs[key]
                if key in swept or isinstance(v, (list, dict)) or v is None:
                    continue
                try:
                    spec = inst.spec(pname)
                    if spec.is_drive and spec.applies_when and not applied(self.lab, key, values):
                        continue   # a set point its switch keeps off the sample holds nothing (Sam's 20 K, heater off)
                    if (spec.is_drive and spec.distance(v) > 0) or (not spec.is_drive and spec.unit in ("K", "T")
                                                                    and key not in moved):
                        out[key] = spec.show_set(v) if key in setup else spec.show(v)
                except Exception:
                    continue
        return out

    def setpoints(self, plan: Plan, snapshot: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """Each set point with a read-back the run measured under and did not sweep, as it measured: {read-back:
        {setting, value, shown, tol, applied, switch}}. For the analysis's condition rule (reports/conditions.py):
        held only where applied and every reading within its tolerance, free where its switch is off."""
        swept = {a.key for a in plan.axes} | {k for k, _ in plan.swept_settings()}
        out: Dict[str, Dict[str, Any]] = {}
        for name, values in (snapshot or {}).items():
            inst = self.lab.instruments.get(name)
            if inst is None or not isinstance(values, dict):
                continue
            for spec in inst.card.params.values():
                key = "%s.%s" % (name, spec.name)
                v = values.get(spec.name)
                if not (spec.is_drive and spec.readback) or key in swept or not _num(v):
                    continue
                rb = inst.card.params.get(spec.readback)
                tol = max([float(spec.tol or 0.0), float(getattr(rb, "tol", 0.0) or 0.0)] +
                          [float(p.tol or 0.0) for p in inst.card.params.values() if p.readback == spec.readback])
                on = applied(self.lab, key, values)
                sw = inst.card.params.get(spec.applies_when) if spec.applies_when else None
                out["%s.%s" % (name, spec.readback)] = {
                    "setting": key, "value": float(v), "shown": spec.show(v), "tol": tol, "applied": on,
                    "switch": "" if on or sw is None else "%s.%s %s" % (name, sw.name, sw.show(values.get(sw.name)))}
        return out

    def drifted(self, plan: Plan, held: Dict[str, Any], start: Dict[str, Any], end: Dict[str, Any],
                aborted: bool) -> Dict[str, str]:
        """The readings held() kept from the run's start (a temperature, a field) that its end shows moved: {key:
        "479.8 mT → 406.2 mT"}. A field still ramping down after Bring to safe was "held" at its start value through
        a gate sweep that took it 150 mT lower (Adeyemi, 2026-12-22). Moved means by more than the tolerance of the
        drive it reads back (magnet.B's 1 mT, tc.setpoint's 50 mK) and 1 % of the reading. Left out: a reading whose
        own drive the plan's after: moved, or on an instrument a stop's clean-up changed (that, not the run, may have
        moved it), and one the plan measures, whose change is its data (a warm-up logged as it went)."""
        skip = self.moved_readings(plan.after, start) | {"%s.%s" % m for m in plan.measure} \
            | {"%s.%s" % m for a in plan.axes for m in a.measure}
        cleaned = {k.split(".")[0] for k in self.drive_values(plan)} | {s.instr for s in plan.on_abort or []} \
            if aborted else set()
        out: Dict[str, str] = {}
        for key in held:
            name, _, pname = key.partition(".")
            inst = self.lab.instruments.get(name)
            if inst is None or key in skip or name in cleaned:
                continue
            a, b = (start.get(name) or {}).get(pname), (end.get(name) or {}).get(pname)
            if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in (a, b)):
                continue
            try:
                spec = inst.spec(pname)
            except KeyError:
                continue
            if spec.is_drive:   # a drive nothing set stays where it was: a reading follows it, or not
                continue
            tol = max([spec.tol or 0.0, 0.01 * max(abs(a), abs(b))] +
                      [p.tol or 0.0 for p in inst.card.params.values() if p.readback == pname])
            if abs(b - a) > tol:
                out[key] = "%s → %s" % (spec.show(a), spec.show(b))
        return out

    def measured_with(self, plan: Plan, measuring: Dict[str, Any]) -> Dict[str, Any]:
        """What the automatic analysis needs to know about how a run measured, kept with the run so a re-analysis
        knows it too: the protocol a pulse generator played (protocol: rabi, ramsey...; not a sequence written out,
        whose meaning Kelvin doesn't know), and the readings that guarded its drives (guards: a gate's leakage
        current, which leads the assessment only when nothing else was measured). measuring: the settings it
        measured with (its start, with the plan's setup applied)."""
        out: Dict[str, Any] = {}
        for name, inst in self.lab.instruments.items():
            values = measuring.get(name) if isinstance(measuring.get(name), dict) else {}
            if inst.card.kind != "pulse-generator" or "protocol" not in inst.card.params:
                continue
            playing = self._plays(name, values, plan)
            written = str(values.get("sequence") or pulses.NONE).strip().lower() not in (pulses.NONE, "")
            if playing and not written and isinstance(values.get("protocol"), str):
                out["protocol"] = values["protocol"].strip().lower()
        guards = set()
        for key in self.drive_values(plan):
            try:
                inst, spec = self.lab.resolve(key)
            except KeyError:
                continue
            guards.update(g.key for g in inst.guards(spec.name))
        if guards:
            out["guards"] = sorted(guards)
            # what each guards and where it trips (a thermometer under a laser's guard is no gate's leakage)
            out["guarding"] = guard_readings(self.lab, self.drive_values(plan))
        if getattr(plan, "analysis", None):   # the plan's own word on what the run is (its type, x, signal)
            out["analysis"] = dict(plan.analysis)
        return out

    def coverage(self, plan: Plan, cols: Dict[str, List[Dict[str, str]]], rows: List[Dict[str, Any]],
                 start: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """What a run that ended early covered of each swept axis against what its plan would have ({column:
        {planned: [lo, hi], covered: [lo, hi]}}), for its analysis and reports (analysis.cut_short): a sweep stopped
        half way shows half a curve, preliminary. A ramp's planned range runs from where it started through its
        legs' targets."""
        out: Dict[str, Dict[str, Any]] = {}
        for a, col in zip(plan.axes, cols.get("axes") or []):
            values = [v for v in (a.values or []) if isinstance(v, (int, float)) and not isinstance(v, bool)]
            if a.kind == "ramp":
                first = (start.get(a.instr) or {}).get(a.param) if isinstance(start.get(a.instr), dict) else None
                values += [first] if isinstance(first, (int, float)) and not isinstance(first, bool) else []
            seen = [r.get(col["key"]) for r in rows]
            seen = [v for v in seen if isinstance(v, (int, float)) and not isinstance(v, bool)]
            if values and seen:
                out[col["key"]] = {"planned": [min(values), max(values)], "covered": [min(seen), max(seen)]}
        return out

    @staticmethod
    def _plays(name: str, values: Dict[str, Any], plan: Plan) -> bool:
        """Whether a pulse generator plays while the run measures: running then, or a loop of the plan's runs it."""
        return values.get("running") in (True, 1, "1", "on", "ON", "true") or \
            any(a.instr == name and a.param == "running" for a in plan.axes)

    def played(self, plan: Plan, measuring: Dict[str, Any]) -> Dict[str, Any]:
        """What each pulse generator the run plays played that the lab may change after it, kept with the run for
        its reports (Collector._timing): its channels' delays and its written sequence. A report drew them as they
        were when it was made: one made after the sequence was edited showed edges the run never played (review,
        2026-12-22). measuring: as measured_with's."""
        out: Dict[str, Any] = {}
        for name, inst in self.lab.instruments.items():
            values = measuring.get(name) if isinstance(measuring.get(name), dict) else {}
            if not pulses.is_generator(inst) or not self._plays(name, values, plan):
                continue
            try:   # one whose sequence can't be looked up: its reports go without its timing
                kept: Dict[str, Any] = {"delays": pulses.delays_of(inst)}
                written = str(values.get("sequence") or pulses.NONE).strip().lower()
                if written not in (pulses.NONE, ""):
                    kept["sequence"] = pulses.program(written).source
                out[name] = kept
            except Exception:
                continue
        return out

    def units(self, snapshot: Dict[str, Any]) -> Dict[str, str]:
        """The unit of every setting and reading in a snapshot (instrument.parameter: unit), so a run's conditions
        read without the lab's cards."""
        out: Dict[str, str] = {}
        for name, values in (snapshot or {}).items():
            inst = self.lab.instruments.get(name)
            if inst is None or not isinstance(values, dict):
                continue
            for pname in values:
                try:
                    unit = inst.spec(pname).unit
                except Exception:
                    continue
                if unit:
                    out["%s.%s" % (name, pname)] = unit
        return out

    def columns(self, plan: Plan) -> Dict[str, List[Dict[str, str]]]:
        """Axis and measured columns with units, as analysis and plots need them. A ramp's column is the reading it
        follows (R against the temperature reached, not against the set point). A reading a loop takes once per
        value (its measure:) says which loop (loop:); the settings that move with a loop or that sets: works out are
        columns of their own (with: their loop, or "sets"), neither an axis nor a reading."""
        def unit(key: str) -> str:
            try:
                return self.lab.resolve(key)[1].unit
            except KeyError:
                return ""
        def variable_unit(a: Axis) -> str:
            """A plan variable's unit: its own, else the unit of a setting it is set straight onto (sets: {vna.power:
            P}: P in dBm; its legends, tables and listings said 'P = -70': Priya, F311, Q100), never one it is worked
            into (10 + delay/6.67 is no mm)."""
            if a.unit:
                return a.unit
            onto = {unit(c.key) for c in plan.sets if str(c.text).strip() == a.key}
            return onto.pop() if len(onto) == 1 else ""
        axes = []
        for a in plan.axes:
            key = (self.followed(a) or a.key) if a.kind == "ramp" else a.key
            axes.append({"key": key, "unit": "s" if a.kind == "time" else "" if a.kind == "repeat" else
                         variable_unit(a) if a.kind == "variable" else techniques.axis_unit(self.lab, a)
                         if a.kind == "technique" else unit(key), "kind": a.kind})
        ramped = {c["key"] for c in axes if c["kind"] == "ramp"}

        def measured(instr: str, param: str) -> Dict[str, str]:
            key = "%s.%s" % (instr, param)
            spec = self.lab.resolve(key)[1]
            m = {"key": key, "unit": spec.unit, "kind": "trace" if spec.type == "trace" else
                 "image" if spec.type == "image" else "scalar"}
            if spec.axis or spec.axis_step or spec.x_values:
                m["x_unit"] = unit("%s.%s" % (instr, (spec.axis or spec.axis_step or (spec.x_values,))[0]))
            return m
        measures = []
        for instr, param in plan.measure:
            if "%s.%s" % (instr, param) in ramped:
                continue   # it is the ramp's own column, read at every point
            measures.append(measured(instr, param))
        measures += techniques.columns(self.lab, plan)   # a technique's buffers: traces, against its x
        measures += [dict(measured(i, p), loop=a.key) for a in plan.axes for i, p in a.measure]
        moved = [{"key": w.key, "unit": unit(w.key), "with": a.key} for a in plan.axes for w in a.with_] + \
            [{"key": c.key, "unit": unit(c.key), "with": "sets"} for c in plan.sets]
        return dict({"axes": axes, "measures": measures}, **({"set": moved} if moved else {}))

    # ------------------------------------------------------------------ checks

    def validate(self, plan: Plan) -> List[str]:
        """Static checks; also converts values to each parameter's type."""
        errors: List[str] = []
        lab = self.lab
        for instr, name in plan.trigger:
            if instr in lab.instruments and name not in lab.instruments[instr].card.actions:
                errors.append("trigger: %s has no action %s (it has: %s)" % (
                    instr, name, ", ".join(lab.instruments[instr].card.actions) or "none"))
        for name in plan.requires:
            if name not in lab.instruments:
                errors.append("unknown instrument %r" % name)
            elif lab.instruments[name].unavailable:
                errors.append("%s is not connected (%s); reconnect_instrument once that is fixed"
                              % (name, lab.instruments[name].unavailable))
            elif not lab.instruments[name].enabled:
                errors.append("%s is disconnected from Kelvin in the Lab panel; a person connects it there to use it" % name)

        def settable(instr: str, param: str, where: str):
            try:
                inst, spec = lab.resolve("%s.%s" % (instr, param))
            except KeyError as e:
                errors.append("%s: %s" % (where, e.args[0]))
                return None, None
            if spec.set_cmd is None:
                errors.append("%s: %s.%s is read-only" % (where, instr, param))
                return None, None
            return inst, spec

        ranges: Dict[str, Optional[float]] = {}

        def fixed_range(inst, spec):
            """The range a source runs the plan in, while it is fixed: as the plan's setup sets it, else as it is."""
            key = "%s.%s" % (inst.name, spec.name)
            if key not in ranges:
                planned = {s.param: s.value for s in plan.setup if s.instr == inst.name}
                auto = planned.get(spec.autorange_param) if spec.autorange_param else None
                try:
                    if auto is not None and inst.spec(spec.autorange_param).coerce(auto):
                        ranges[key] = None
                    elif spec.range_param in planned:
                        ranges[key] = float(planned[spec.range_param])
                    else:
                        ranges[key] = self.gate.fixed_range(inst, spec) if spec.range_param else None
                except Exception:   # can't tell now: the gate checks each change as it comes
                    ranges[key] = None
            return ranges[key]

        def check_value(inst, spec, value, where):
            try:
                v = spec.coerce(value)
            except ValueError as e:
                errors.append("%s: %s" % (where, e))
                return value
            problem = self.gate._limit_problem(inst, spec, v)
            if not problem and spec.is_drive and spec.range_param:
                rng = fixed_range(inst, spec)
                problem = self.gate._fixed_range_problem(inst, spec, v, rng) if rng is not None else None
            if problem:
                errors.append("%s: %s" % (where, problem))
            return v

        for group, steps in (("setup", plan.setup), ("after", plan.after), ("on_abort", plan.on_abort or [])):
            for step in steps:
                action = action_of(lab, step.instr, step.param)
                if action is not None:   # the card's action, run once (a waveform started), on the run's own card
                    if not runs(step.value):
                        errors.append("%s: %s is one of %s's actions: write %s: run" % (group, step.key, step.instr,
                                                                                       step.key))
                    elif group == "on_abort" and action.drives:
                        errors.append("on_abort: %s drives the sample; after a stop only actions that don't can run"
                                      % step.key)
                    continue
                inst, spec = settable(step.instr, step.param, group)
                if spec:
                    step.value = check_value(inst, spec, step.value, group)
        def check_all(item: Any, where: str) -> Any:
            """Every value a sweep gives one setting (a loop's own, a with:, a sets:): one message is enough."""
            inst, spec = settable(item.instr, item.param, where)
            if spec:
                before = len(errors)
                numbers = floats(spec, item.values) if item.values else None
                if numbers is not None:   # a limit and a fixed range are ranges of values: when the least and the
                    for v in (min(numbers), max(numbers)):   # greatest are within them, every value is
                        check_value(inst, spec, v, where)
                if numbers is not None and len(errors) == before:
                    item.values = numbers   # a million-point sweep was checked value by value
                else:
                    del errors[before:]
                    values, first = [], None   # first: the value the one message is about
                    for v in item.values:
                        n = len(errors)
                        values.append(check_value(inst, spec, v, where))
                        if first is None and len(errors) > n:
                            first = values[-1]
                    item.values = values
                    lim = inst.limits(spec.name) if numbers is not None else None
                    out = [v for v in numbers if not lim[0] <= v <= lim[1]] if lim else []
                    # the first value outside, and how far they go (Kenji's 300.0007 mm; 312.3 mm): the values
                    # outside the limits only, after a refusal of the limits only (a fixed range's refusal of a value
                    # inside them once named it "the furthest outside them": 0.3.63's review)
                    if len(out) > 1 and first is not None and not lim[0] <= first <= lim[1]:
                        far = max(out, key=lambda v: max(lim[0] - v, v - lim[1]))
                        errors[before] += "; %d of its values are outside them, the furthest %s" % (
                            len(out), spec.show(far))
                del errors[before + 1:]
            return spec

        for axis in plan.axes:
            for w in axis.with_:
                check_all(w, "sweep.%s.with" % axis.key)
        for c in plan.sets:
            before = len(errors)
            if check_all(c, "sets") is not None and len(errors) > before:
                errors[before] += self._sets_note(plan, c)
        for axis in plan.instrument_axes:
            spec = check_all(axis, "sweep")
            st = axis.stabilize
            if spec and st and st.near is not None and self._set_point_of(st) is None and not self._same_unit(
                    axis.key, st.key):
                errors.append("sweep.%s.stabilize: near: compares %s with its set point, but neither %s has a set "
                              "point it reads back nor does %s set one in its unit" % (axis.key, st.key, st.instr,
                                                                                         axis.key))
        ramp = plan.ramp
        if ramp is not None:
            self._check_ramp(ramp, settable, check_value, errors)
        reads = plan.measure + [(c.instr, c.param) for c in plan.preconditions] \
            + [(a.stabilize.instr, a.stabilize.param) for a in plan.axes if a.stabilize] \
            + [tuple(k.split(".", 1)) for r in plan.rules() for k in r.keys]
        for instr, param in reads:
            try:
                _, spec = lab.resolve("%s.%s" % (instr, param))
                if spec.get_cmd is None:
                    errors.append("%s.%s cannot be read" % (instr, param))
            except KeyError as e:
                errors.append(e.args[0])
        for axis in plan.axes:   # a reading a loop takes once per value is kept on every point inside: a number
            for instr, param in axis.measure:
                try:
                    _, spec = lab.resolve("%s.%s" % (instr, param))
                except KeyError as e:
                    errors.append("sweep.%s.measure: %s" % (axis.key, e.args[0]))
                    continue
                if spec.get_cmd is None:
                    errors.append("sweep.%s.measure: %s.%s cannot be read" % (axis.key, instr, param))
                elif spec.type in ("trace", "image") or spec.acquires:
                    errors.append("sweep.%s.measure: %s.%s is a trace, a frame or an acquisition, recorded at each "
                                  "point (measure:), not once per value of a loop" % (axis.key, instr, param))
        # a switch's or a mode's word in a condition, as its reading gives it: "tc.heater_range == off"
        for where, conds in [("preconditions", plan.preconditions)] + [
                (r.text, [t for group in r.any_of for t in group]) for r in plan.rules()]:
            for c in conds:
                try:
                    typed(c, lab.resolve(c.key)[1])
                except KeyError:
                    pass   # said above
                except ValueError as e:
                    errors.append("%s: %s" % (where, e))
        if ramp is not None and not errors:
            ramp.estimate = self._estimate(ramp)
        if not errors:   # a technique's values and levels, at every value its sweep gives them
            errors += techniques.check(self.gate, plan)
        if not errors:   # a generator it plays, at every value its sweep gives it, before anything plays
            errors += pulses.plan_problems(lab, plan)
        return errors

    def _sets_note(self, plan: Plan, c: Any) -> str:
        """For a sets: value outside its limits: the loop values that give it, and those that keep it inside, in the
        loop's own terms. "stage.position -499.3 µm is outside its card's limits [0, 300] mm" named the position, not
        the delay that made it nor the delays the stage can reach (Kenji, F108). "" where one loop can't tell."""
        from .cards import si
        try:
            inst, spec = self.lab.resolve(c.key)
            axes = [a for a in plan.axes if a.key in c.names or any(w.key in c.names for w in a.with_)]
            if len(axes) != 1 or len(c.values) != len(axes[0].values) or not c.values:
                return ""
            axis = axes[0]
            bad = []
            for i, v in enumerate(c.values):
                try:
                    if self.gate._limit_problem(inst, spec, spec.coerce(v)):
                        bad.append(i)
                except (TypeError, ValueError):
                    bad.append(i)
            if not bad:
                return ""
            if axis.kind in ("instrument", "ramp", "technique"):
                own = self.lab.resolve(axis.key)[1]
                show = own.show
            else:
                show = (lambda v: si(float(v), axis.unit) if isinstance(v, (int, float)) and not isinstance(v, bool)
                        else str(v))
            good = [i for i in range(len(c.values)) if i not in set(bad)]
            from .words import span
            said = " — %s = %s at %s" % (c.key, c.text, span(axis.values, bad, show, axis.key))
            return said + ("; %s keeps it within its limits" % span(axis.values, good, show, axis.key) if good
                           else "; no value of %s keeps it within them" % axis.key)
        except Exception:   # a refusal is never lost to its note
            return ""

    def _check_ramp(self, axis: Axis, settable: Any, check_value: Any, errors: List[str]) -> None:
        """A ramp sweep's set point, the reading it follows, how close counts as there, and its legs' rates."""
        where = "sweep.%s" % axis.key
        inst, spec = settable(axis.instr, axis.param, where)
        if not spec:
            return
        if spec.ramp == "gate" or not spec.numeric:
            errors.append("%s: %s" % (where, "Kelvin ramps %s itself, a step at a time, so nothing is measured on "
                                             "the way: sweep it with {from, to, step} instead" % axis.key
                                      if spec.numeric else "only a number can be ramped"))
            return
        before = len(errors)
        axis.values = [check_value(inst, spec, v, where) for v in axis.values]
        del errors[before + 1:]
        for leg, value in zip(axis.segments, axis.values):
            leg.to = value
        reading = self.followed(axis)
        if reading is None:
            errors.append("%s: say which reading to follow while it ramps (read: instrument.parameter); %s's card "
                          "names none" % (where, axis.key))
        else:
            try:
                rspec = self.lab.resolve(reading)[1]
                if rspec.get_cmd is None or not rspec.numeric:
                    errors.append("%s: %s can't be followed: it is not a reading of a number" % (where, reading))
            except KeyError as e:
                errors.append("%s: %s" % (where, e.args[0]))
        tol = axis.within if axis.within is not None else spec.tol
        if not tol or tol <= 0:
            errors.append("%s: say how close to each target counts as there (within: in %s)" % (
                where, spec.unit or "its unit"))
        rates = [leg.rate for leg in axis.segments if leg.rate is not None]
        if rates and not spec.rate_param:
            errors.append("%s: rate: %s" % (where, self._no_rate(inst, spec, axis.key)))
        elif rates:
            rinst, rspec = settable(axis.instr, spec.rate_param, where + ".rate")
            if rspec:
                before = len(errors)
                for leg in axis.segments:
                    if leg.rate is not None:
                        leg.rate = check_value(rinst, rspec, leg.rate, where + ".rate")
                del errors[before + 1:]

    @staticmethod
    def _no_rate(inst: Any, spec: Any, key: str) -> str:
        """Why a ramp's rate can't be set, with the fix that applies to this instrument: a setting of its own that
        reads as a rate (named or in a unit per time) set in setup:, else ramping at the instrument's own pace or
        stepping instead. "set the rate in setup: instead" was said of a controller with no rate setting at all, so
        it couldn't be followed (Wei, W061, F238). Its own pace only where its card says it ramps by itself (ramp:
        instrument); a set point that goes straight to each value (a microwave source's frequency) has none, so
        leaving rate: out measures nothing on the way (0.3.63's review)."""
        params = getattr(getattr(inst, "card", None), "params", {}) or {}
        rate = [p for name, p in params.items() if name != spec.name and p.set_cmd is not None and p.numeric and (
            re.search(r"rate|ramp|velocity|speed", name, re.I) or re.search(r"/\s*(?:s|min|h)\b", p.unit or ""))]
        name = key.split(".", 1)[0]
        if rate:
            return ("%s's card doesn't say which setting paces %s, so a ramp's rate can't go on its legs: leave rate: "
                    "out and set %s in setup: instead" % (name, key, " or ".join(
                        "%s.%s (%s)" % (name, p.name, p.unit) if p.unit else "%s.%s" % (name, p.name) for p in rate)))
        settings = ", ".join(sorted(n for n, p in params.items() if p.set_cmd is not None)) or "none"
        if spec.ramp != "instrument":
            return ("%s has no rate setting Kelvin can set (its settings: %s), and %s goes straight to each value it "
                    "is set to, so there is nothing to measure on the way: step it with {from, to, step} and a settle "
                    "instead" % (name, settings, key))
        return ("%s has no rate setting Kelvin can set (its settings: %s), so it ramps at its own pace: leave rate: "
                "out, and the run measures at every interval on the way; or step %s with {from, to, step} and a "
                "settle" % (name, settings, key))

    def _estimate(self, axis: Axis) -> Optional[int]:
        """How many points a ramp records: its legs' ramp times (from the reading now, at each leg's rate or the
        instrument's) and holds, over its interval; None when a rate or the reading is unknown."""
        try:
            inst, spec = self.lab.resolve(axis.key)
            at = self.lab.read(*self.followed(axis).split(".", 1))
        except Exception:
            return None
        seconds, rate = 0.0, None
        for leg in axis.segments:
            rate = leg.rate if leg.rate is not None else rate
            per_s = rate_per_s(inst, spec, rate)
            if per_s is None or not _num(at) or not _num(leg.to):
                return None
            seconds += abs(leg.to - at) / per_s + leg.hold
            at = leg.to
        return int(seconds / axis.every) + len(axis.segments)

    def _set_point_of(self, st: Stabilize) -> Optional[str]:
        """The set point a stabilize's reading reads back (instr.param), if its instrument has one."""
        try:
            inst = self.lab.instrument(st.instr)
        except KeyError:
            return None
        drive = next((p for p in inst.card.params.values() if p.is_drive and p.readback == st.param), None)
        return "%s.%s" % (st.instr, drive.name) if drive is not None else None

    def _same_unit(self, a: str, b: str) -> bool:
        try:
            ua, ub = self.lab.resolve(a)[1].unit, self.lab.resolve(b)[1].unit
        except KeyError:
            return False
        return bool(ua) and ua == ub

    def ordered(self, steps: List[Step]) -> List[Step]:
        """Steps in the order they can be applied: a switch that applies other drives to the sample (an output, an
        RF or laser emission: its card's enables; a heater range, which a set point's applies_when names) is switched
        on before the levels it applies. Switching an output on parks those levels at safe first, so a level set before
        its switch would end up at safe, and the run measure dark; a set point set while its heater is off is never
        reached, and a setup that set it first was stopped for it. A rate goes before the set point it paces (a field
        doesn't move at a rate of 0). Otherwise as written."""
        where: Dict[str, int] = {}
        for i, s in enumerate(steps):
            where.setdefault(s.key, i)
        ranked = []
        for i, s in enumerate(steps):
            rank: float = i
            try:
                inst, spec = self.lab.resolve(s.key)
                applies = list(spec.enables) + ([p.name for p in inst.card.drives if p.applies_when == spec.name]
                                                if spec.type in ("bool", "enum") else [])   # a switch (gate._switch_of)
                on = bool(applies) and spec.is_drive and spec.distance(spec.coerce(s.value)) > 0
                paced = paces(inst.card, spec.name)
            except (KeyError, ValueError):
                on, paced, applies = False, None, []
            if on:
                levels = [where[k] for k in ("%s.%s" % (s.instr, d) for d in applies) if k in where]
                if levels and min(levels) < i:
                    rank = min(levels) - 0.5
            elif paced is not None and where.get("%s.%s" % (s.instr, paced.name), i) < i:
                rank = where["%s.%s" % (s.instr, paced.name)] - 0.5
            ranked.append((rank, i, s))
        return [s for _, _, s in sorted(ranked, key=lambda r: (r[0], r[1]))]

    def planned(self, plan: Plan) -> set:
        """The settings a plan sets before and while it measures (its setup and sweep): a switch it turns on takes the
        set points it applies to the plan's levels, not to where they were (gate._planned)."""
        return {s.key for s in plan.setup} | {a.key for a in plan.axes if a.kind in ("instrument", "ramp")} \
            | {k for k, _ in plan.swept_settings()}

    def guarding(self, plan: Plan) -> List[str]:
        """The drives on the plan's instruments that have guards (a laser's on the sample's temperature): read at its
        every point, while it settles and while its set points move, whichever drive moves (gate.run_guard_trip)."""
        out = []
        for name in plan.requires:
            inst = self.lab.instruments.get(name)
            if inst is not None:
                out += ["%s.%s" % (name, d.name) for d in inst.card.drives if inst.guards(d.name)]
        return out

    def interlock_problems(self, plan: Optional[Plan], state: Optional[Dict[str, Any]] = None, who: str = "the plan",
                           sets: Optional[List[Tuple[str, str, Any]]] = None) -> List[str]:
        """Where a plan would break an interlock, foreseen before it runs (a temperature series with a 12 K step at
        -2.5 T ran 1.6 h before its interlock, T < 10 K, stopped it): a moment when an interlock's drive is away from
        safe while the plan has its condition failing, by setting it or the set point that drives it (tc.setpoint
        drives tc.T_sample: labs write interlocks on the reading), or by switching on what applies a set point (a
        heater range on takes tc.T_sample to tc.setpoint, where it was left unless the plan sets it). Setup and after
        steps in the engine's order; every value of a sweep meets every other (its loops are nested). A condition that
        fails already, before the plan, is the gate's to refuse (plan_approval). state: what the walk starts from,
        updated as it goes (a queue's items, each from where the one before leaves the lab); who: what the lines name;
        sets: a queue's step between scans (instr, param, value), in place of a plan."""
        locks = self.lab.config.interlocks
        state = {} if state is None else state
        if not locks:
            return []
        problems: List[str] = []
        done: set = set()
        planned = self.planned(plan) if plan is not None else set()

        def now(key: str) -> Tuple[Any, Optional[str]]:
            """(its value, what in the walk set it: None for the lab as it is now)."""
            if key not in state:
                try:
                    state[key] = (self.lab.read(*key.split(".", 1)), None)
                except Exception:
                    state[key] = (None, None)
            return state[key]

        def values(changes: List[Tuple[str, Any, str]]) -> Dict[str, List[Tuple[Any, Optional[str]]]]:
            """Each key these changes decide, with every value it takes and what sets it."""
            out: Dict[str, List[Tuple[Any, Optional[str]]]] = {}
            for key, value, where in changes:
                try:
                    inst, spec = self.lab.resolve(key)
                    v = spec.coerce(value)
                except (KeyError, ValueError):
                    continue
                cause = "%s sets %s to %s" % (where, key, spec.show(v))
                for k in feeds_of(inst, spec):
                    out.setdefault(k, []).append((v, cause))
                deps = [d for d in applied_by(inst, spec) if "%s.%s" % (inst.name, d.name) not in planned]
                if deps and spec.distance(v) > 0:   # a switch going on: its set points take their readings there
                    try:
                        was = now(key)[0]
                        off = was is None or spec.distance(was) == 0
                    except (TypeError, ValueError):   # it reads what it can't be set to
                        off = True
                    for d in deps if off else []:
                        level = now("%s.%s" % (inst.name, d.name))[0]
                        out.setdefault("%s.%s" % (inst.name, d.readback), []).append(
                            (level, "%s, with %s.%s at %s" % (cause, inst.name, d.name, d.show(level))))
            return out

        placed: Dict[str, Any] = {}   # each interlocked drive's place in the lab as it is now (gate.Place)

        def up_now(key: str) -> Optional[str]:
            """Where an interlocked drive the walk hasn't set is away from safe now, in words, or None at safe: by its
            place, set point and reading (a field set to 0 T still at 1.49 T is up: a plan warmed the sample to 24 K
            there, Tomás 2026-12-23), and one whose place isn't known counts as up."""
            if key not in placed:
                try:
                    inst, spec = self.lab.resolve(key)
                    placed[key] = drive_place(self.gate, inst, spec) if inst.enabled else None
                except Exception:
                    placed[key] = None
            where = placed[key]
            return "a place Kelvin can't read now" if where is None else where.words() if where.away() else None

        def check(moment: Dict[str, List[Tuple[Any, Optional[str]]]]) -> None:
            for i, lock in enumerate(locks):
                try:
                    dspec = self.lab.resolve(lock.drive)[1]
                except KeyError:
                    continue
                if i in done:
                    continue
                walked = moment.get(lock.drive) or ([state[lock.drive]] if lock.drive in state and
                                                    state[lock.drive][1] is not None else [])
                moving = None   # this moment's own move of the drive, which meets the condition as it stands
                if walked:   # what the walk sets it to (a plan's setup waits for its reading to get there)
                    up_at = next(((d, cause) for d, cause in walked if d is not None and dspec.distance(d) > 0), None)
                    up = dspec.show(up_at[0]) if up_at else None
                    if up_at and lock.drive in moment:
                        moving = up_at[1]
                else:
                    up = up_now(lock.drive)
                conds = moment.get(lock.require.key) or [now(lock.require.key)]
                bad = next(((c, cause) for c, cause in conds if c is not None and cause is not None
                            and not lock.require.check(lambda _i, _p: c)[0]), None)
                if up is not None and bad is not None:
                    done.add(i)
                    # the item whose move meets it first, then what set the condition: a queue's refusal blamed the
                    # step that set 12 K, not the field sweep two items later (Tomás, F229)
                    causes = [moving] if moving and lock.require.key not in moment else []
                    problems.append("interlock: %s needs %s, but it would be at %s while %s is at %s (%s)" % (
                        lock.drive, lock.require.text, up, lock.require.key,
                        self.lab.resolve(lock.require.key)[1].show(bad[0]), "; ".join(causes + [bad[1]])))

        def go(changes: List[Tuple[str, Any, str]], together: bool = False) -> None:
            """Setup or after steps one at a time, as the engine sets them; a sweep's values all together."""
            if not changes:
                return
            for moment in [values(changes)] if together else [values([one]) for one in changes]:
                check(moment)
                for k, vs in moment.items():
                    state[k] = vs[-1]   # as it leaves it

        watched = {lock.drive for lock in locks} | {lock.require.key for lock in locks}

        def looked_at(key: str) -> bool:
            """Whether an interlock looks at what a sweep of this key decides (itself, the reading it drives, those
            of the set points it switches on). One it doesn't is walked at its last value only, where it leaves the
            lab: a million-point sweep was walked value by value."""
            try:
                inst, spec = self.lab.resolve(key)
            except KeyError:
                return False
            decides = feeds_of(inst, spec) + ["%s.%s" % (inst.name, d.readback) for d in applied_by(inst, spec)]
            return any(k in watched for k in decides)

        if plan is None:
            go([("%s.%s" % (instr, param), value, who) for instr, param, value in sets or []])
            return problems
        go([(s.key, s.value, "%s's setup" % who) for s in self.ordered(plan.setup)
            if action_of(self.lab, s.instr, s.param) is None])
        go([(key, v, "%s's sweep" % who) for key, values in plan.swept_settings() + [
            (a.key, a.values) for a in plan.axes if a.kind == "ramp"]
            for v in (values if looked_at(key) else values[-1:])], together=True)
        go([(s.key, s.value, "%s's after steps" % who) for s in plan.after
            if action_of(self.lab, s.instr, s.param) is None])
        return problems

    def setup_fixes(self, plan: Plan, who: str = "the plan") -> Dict[str, str]:
        """The interlocked drives the plan moves whose condition fails now, but which its own setup makes hold before
        they move (a cool-down set before the field: tc.setpoint 2 K, then magnet.B 1 T), each with what does it in
        words (who: whose setup it is, "the plan" or a queue item's name). The gate checks their interlock as they
        move instead of refusing the plan on the reading now (Tomás, F151; Haines, F331); one that still fails then
        stops the run there (gate._set). Every card that judges the plan takes it from its forecast (Forecast.fixed):
        validate_plan and the queue once refused what run_plan approved."""
        from .gate import interlock_problem
        out: Dict[str, str] = {}
        drives = self.drive_values(plan)
        steps = [s for s in self.ordered(plan.setup) if action_of(self.lab, s.instr, s.param) is None]
        for lock in self.lab.config.interlocks:
            if lock.drive not in drives:
                continue
            fix = None
            for s in steps:
                if s.key == lock.drive:
                    break   # the drive moves first, the condition failing: refused as it is
                try:
                    inst, spec = self.lab.resolve(s.key)
                    v = spec.coerce(s.value)
                except (KeyError, ValueError):
                    continue
                if canonical(self.lab, lock.require.key) in feeds_of(inst, spec):
                    holds = lock.require.check(lambda _i, _p: v)[0]
                    fix = "%s's setup sets %s to %s first" % (who, s.key, spec.show(v)) if holds else None
            try:   # (asked only of a plan whose setup works on it)
                if fix and interlock_problem(self.lab, lock) is not None:
                    out[lock.drive] = fix
            except Exception:
                continue
        return out

    def readback_problems(self, steps: List[Step], skip: Any = ()) -> List[str]:
        """The drives that don't read back what these steps set (a switch parked its level at safe, the instrument
        clipped or refused it): one line each, saying which drive and what it reads. The run must not measure at a
        level other than the one approved and shown. skip: keys the plan changes again (its sweep axes)."""
        last: Dict[str, Step] = {}
        for s in steps:
            if action_of(self.lab, s.instr, s.param) is None:   # an action reads back nothing
                last[s.key] = s
        out = []
        for key, s in last.items():
            if key in skip:
                continue
            try:
                inst, spec = self.lab.resolve(key)
                if not spec.is_drive:
                    continue
                want = spec.coerce(s.value)
                now = inst.read(spec.name)
            except Exception as e:
                out.append("%s could not be read back: %s" % (key, str(e).splitlines()[0][:120] if str(e) else e))
                continue
            if now is None:   # read only while its switch is on, and that is off: nothing to compare
                continue
            if spec.numeric:   # a set point reads back as set, give or take its rounding: 2 pA is not 50 nA
                lim = inst.limits(spec.name)
                close = max(spec.tol, 0.01 * abs(want), 1e-9 * (lim[1] - lim[0]) if lim else 0.0, 1e-15)
                same = isinstance(now, (int, float)) and abs(now - want) <= close
            else:
                try:
                    same = spec.coerce(now) == want
                except ValueError:
                    same = False
            if not same:
                out.append("%s reads %s, not the %s the plan set" % (key, spec.show(now), spec.show(want)))
        return out

    def drive_values(self, plan: Plan, after: bool = True) -> Dict[str, List[Any]]:
        """Every value the plan sets each drive to, in order. after=False: while it measures (its setup and sweep),
        not what its after: leaves, for what holds during the run (a guard's drive as the plan sets it, W034)."""
        out: Dict[str, List[Any]] = {}

        drive: Dict[str, bool] = {}   # each key resolved once: a million-point sweep is one key, not a million lookups

        def settings(steps: List[Step]) -> List[Tuple[str, Any]]:   # not the card's actions a step may name
            return [(s.key, s.value) for s in steps if action_of(self.lab, s.instr, s.param) is None]

        def put(key: str, values: Any) -> None:
            if key not in drive:
                drive[key] = self.lab.resolve(key)[1].is_drive
            if drive[key]:
                out.setdefault(key, []).extend(values)
        for key, value in settings(plan.setup):
            put(key, [value])
        for key, values in plan.swept_settings():
            put(key, values)
        for key, value in self._ramp_values(plan) + techniques.drive_values(self.lab, plan) + \
                (settings(plan.after) if after else []):
            put(key, [value])
        return out

    def _ramp_values(self, plan: Plan) -> List[Tuple[str, Any]]:
        """A ramp's targets, and its legs' rates on the card's rate parameter (a drive itself on a magnet supply, so
        the plan's one approval covers them)."""
        ramp = plan.ramp
        if ramp is None:
            return []
        return [(ramp.key, v) for v in ramp.values] + [(k, r) for k, rates in self.ramp_rates(plan).items()
                                                        for r in rates]

    def ramp_rates(self, plan: Plan) -> Dict[str, List[Any]]:
        """The rates a plan's ramps set (ramp_rates)."""
        return ramp_rates(self.lab, plan)

    def preflight(self, names: Optional[List[str]] = None, fresh: bool = False,
                  needs: Optional[Dict[str, Dict[str, str]]] = None):
        """Health-check these instruments (all if none are named). One that passed within HEALTHY_FOR seconds is not
        asked again unless fresh (a person's or the agent's own health check always asks). needs: what the work it is
        for needs of their readings (needs, drive_needs): the record says whether that work may go on (judge), and
        names the readings that failed which it doesn't need."""
        wanted = list(names) if names else [n for n, i in self.lab.instruments.items() if i.enabled]
        now = time.monotonic()
        todo = wanted if fresh else [n for n in wanted if now - self._healthy.get(n, float("-inf")) > HEALTHY_FOR]
        results = self.lab.health_check(todo) if todo else []
        for r in results:
            if r.ok:
                self._healthy[r.instr] = now
            else:
                self._healthy.pop(r.instr, None)
        if todo:
            stop, told = self.judge(results, needs) if needs is not None else ([], [])
            # Kelvin's own check, whoever asked for the work: never the AI's (Jordan's portal Run read "Kelvin's AI:
            # preflight ok" with no AI connected, 2026-12-23)
            self.gate.log.write("preflight", by="kelvin",
                                ok=all(r.ok for r in results) if needs is None else not stop,
                                results=[str(r) for r in results],
                                recent=sorted(set(wanted) - set(todo)) or None, not_needed=told or None)
        return results

    def judge(self, results: Iterable[Any], needs: Optional[Dict[str, Dict[str, str]]],
              unused: str = "this run doesn't need it") -> Tuple[List[str], List[str]]:
        """A preflight's results (HealthResult) for work that needs these of the instruments' readings ({instr:
        {reading: what for}}: needs, drive_needs): (why it can't start, what it is told). A reading that failed while
        its instrument answered (a sensor unplugged) stops only work that needs it; the work is told of the others
        (unused: what such a line ends with). Anything else wrong with an instrument it uses stops it, as it always
        has, and so does a reading it needs that the instrument can't give in the state it is in now (not_now)."""
        results = list(results)
        stop: List[str] = []
        told: List[str] = []
        for r in results:
            s, t = r.for_work((needs or {}).get(r.instr, {}), unused)
            stop += s
            told += t
        if not stop:   # a reading the card's checks keep from being asked now
            stop = [r.not_now[p] for r in results for p in sorted((needs or {}).get(r.instr, {}))
                    if p in getattr(r, "not_now", {})]
        return stop, told

    def needs(self, plan: Plan) -> Dict[str, Dict[str, str]]:
        """The readings this plan can't run without, by instrument: {instr: {reading: what it needs it for}}. What it
        measures, waits on, follows or decides by (its preconditions, until: and while:), with what asking those
        takes (a trace's axis, the switch a reading is asked under); and what changing its settings reads, the guards,
        interlocks and lab watches on what it drives among them (drive_needs). A reading that fails stops only a plan
        that needs it; the preflight tells the plan of the others."""
        lab, out = self.lab, {}   # type: Any, Dict[str, Dict[str, str]]

        def read(key: str, why: str) -> None:
            for k, w in reading_takes(lab, key, why):
                need(lab, out, k, w)
        for instr, param in list(plan.measure) + [m for a in plan.axes for m in a.measure]:
            read("%s.%s" % (instr, param), "it measures it")
        for a in plan.axes:
            if a.stabilize is not None:
                read(a.stabilize.key, "it waits for it to settle")
                own = self._set_point_of(a.stabilize) if a.stabilize.near is not None else None
                if own:
                    need(lab, out, own, "it waits for %s to get near it" % a.stabilize.key)
            if a.kind == "ramp":
                followed = self.followed(a)
                if followed:
                    read(followed, "its ramp follows it")
        for cond in plan.preconditions:
            read(cond.key, "its precondition %s reads it" % cond.text)
        for rule in plan.rules():
            for k in rule.keys:
                read(k, "its %r reads it" % rule.text)
        settings, actions, driving = self._work_of(plan)
        for instr, readings in self.drive_needs(settings, actions, driving, plan.requires,
                                                self.driven(plan)).items():
            for reading, why in readings.items():
                out.setdefault(instr, {}).setdefault(reading, why)
        return out

    def _work_of(self, plan: Plan) -> Tuple[List[str], List[Tuple[str, str]], bool]:
        """What a plan changes: (the settings it sets, the cards' actions it does, whether a technique of it drives
        the sample on the instrument's own clock)."""
        lab = self.lab
        steps = plan.all_steps()
        settings = [s.key for s in steps if action_of(lab, s.instr, s.param) is None] \
            + [k for k, _ in plan.swept_settings()]
        try:
            settings += [k for k, _ in self._ramp_values(plan)] + [k for k, _ in techniques.drive_values(lab, plan)]
            driving = bool(techniques.driving(lab, plan))
        except (KeyError, ValueError):   # a plan validate refuses: what it names is said there
            driving = False
        actions = [(s.instr, s.param) for s in steps if action_of(lab, s.instr, s.param) is not None] \
            + list(plan.trigger)
        return settings, actions, driving

    def driven(self, plan: Plan) -> set:
        """The instruments a plan drives (driven_by), for a lab watch scoped to the runs that drive its own
        (stop_run: drives, runstops.watch_stops): the one set its card, its dry run, a queue's rehearsal of it, its
        preflight, its own check at its points (RunStops) and the monitor (driving, while it runs) go by. The monitor
        once stopped a run that only read the laser, which its card and dry run said the laser's watch wouldn't stop
        (review of 0.3.63)."""
        settings, actions, _ = self._work_of(plan)
        try:   # a technique that drives the sample on its instrument's own clock drives that instrument
            clocked = {k.split(".")[0] for k in techniques.driving(self.lab, plan)}
        except (KeyError, ValueError):
            clocked = set()
        return set(driven_by(self.lab, settings, actions)) | clocked

    def drive_needs(self, keys: Iterable[str], actions: Iterable[Tuple[str, str]] = (),
                    driving: bool = False, used: Optional[Iterable[str]] = None,
                    run_drives: Optional[Iterable[str]] = None) -> Dict[str, Dict[str, str]]:
        """What changing these settings reads, by instrument ({instr: {reading: what for}}): each one itself (read
        before it moves and back after); what its card ties to it (the reading a set point takes there, the switch it
        acts through, its rate, its range and current limit, the levels a switch applies); the guards, interlocks and
        lab watches on it; and the interlocks whose reading it changes, with their drives (read, to know whether they
        are up). actions: the cards' actions the work does (instr, action): the switch one drives the sample under.
        A lab watch that sends a drive of an instrument it drives to safe (then:) is needed too, whether or not it
        stops runs: it protects what the work drives there. Once anything drives the sample (a drive among keys, an
        action that drives, or driving), the lab watches that stop it are needed too: they are what stops it, each
        in its scope (runstops.watch_stops; used: the instruments the work uses, None when not known; run_drives: those
        it drives, the plan's RunEngine.driven, else driven_by of these). A watch with stop_run: uses once refused a
        transport run whose cryostat couldn't be read, though it would never stop it."""
        from .runstops import watch_stops
        lab, out = self.lab, {}   # type: Any, Dict[str, Dict[str, str]]
        interlocks, watches = lab.config.interlocks, lab.config.watches
        keys, actions = list(dict.fromkeys(keys)), list(actions)
        driven = driven_by(lab, keys, actions)   # the instruments it drives, each with a drive it sets there
        driving = driving or bool(driven)
        for raw in keys:
            try:
                inst, spec = lab.resolve(raw)
            except KeyError:
                continue   # a plan validate refuses: said there
            key = "%s.%s" % (inst.name, spec.name)
            mine = inst.name + "."
            if spec.get_cmd is not None:
                need(lab, out, key, "it sets it, and Kelvin reads it before it moves and back after")
            ties = [(spec.readback, "it sets %s, whose reading it is" % key),
                    (spec.applies_when, "%s acts on the sample only while it is on" % key),
                    (spec.rate_param, "it paces %s" % key),
                    (spec.read_when, "%s is read only while it is on" % key),
                    (spec.range_param, "it is %s's range, which Kelvin checks as it moves" % key),
                    (spec.autorange_param, "it is %s's autorange, which Kelvin checks as it moves" % key),
                    (spec.current_limit, "it is %s's current limit, which Kelvin checks as it moves" % key)]
            ties += [(d, "switching %s on parks it at safe and applies it again" % key) for d in spec.enables]
            applied = applied_by(inst, spec)
            ties += [(d.name, "switching %s on takes it to the sample" % key) for d in applied]
            for param, why in ties:
                if param and param in inst.card.params and inst.card.params[param].get_cmd is not None:
                    need(lab, out, mine + param, why)
            for g in inst.guards(spec.name):
                need(lab, out, g.key, "the guard on %s (|%s| ≤ %s) reads it" % (key, g.key, num(g.max_abs)))
            feeds = feeds_of(inst, spec) + [mine + d.readback for d in applied]
            for lock in interlocks:
                if canonical(lab, lock.drive) == key:
                    need(lab, out, lock.require.key, "the interlock on %s (%s) reads it" % (key, lock.require.text))
                elif canonical(lab, lock.require.key) in feeds:   # what it sets changes that interlock's reading
                    need(lab, out, lock.require.key, "the interlock on %s (%s) reads it, and %s changes it" % (
                        lock.drive, lock.require.text, key))
                    need(lab, out, lock.drive, "its interlock (%s) reads %s, which %s changes: Kelvin reads it to "
                                               "know whether it is up" % (lock.require.text, lock.require.key, key))
            for w in watches:
                if any(canonical(lab, "%s.%s" % (i, p)) == key for i, p, _ in w["then"]):
                    need(lab, out, w["read"], "the lab watch on it brings %s to safe" % key)
        for instr, name in actions:
            try:
                action = lab.instruments[instr].card.actions[name]
            except KeyError:
                continue
            if action.drives and action.drives_when:
                need(lab, out, "%s.%s" % (instr, action.drives_when),
                     "its action %s.%s drives the sample only while it is on" % (instr, name))
        for w in watches:   # one that sends a drive of an instrument it drives to safe: it protects what it drives
            sent = [canonical(lab, "%s.%s" % (i, p)) for i, p, _ in w["then"]]
            there = next((k for k in sent if k.split(".")[0] in driven), None)
            if there is not None:
                need(lab, out, w["read"], "the lab watch on it brings %s to safe, on %s, which it drives (%s)" % (
                    there, there.split(".")[0], driven[there.split(".")[0]]))
        if driving:
            for w in watches:   # one scoped to other instruments' runs doesn't stop this one
                if watch_stops(w, used, driven if run_drives is None else run_drives):
                    need(lab, out, w["read"], "the lab watch on it stops the run (%s)" % watch_edge(lab, w))
        return out

    def read_needed(self, names: Iterable[str], needs: Dict[str, Dict[str, str]]) -> List[str]:
        """Instruments work doesn't use itself whose readings it needs (a lab watch that stops runs, an interlock or a
        guard on what it drives, reads one): each of those readings read now, as the protection will read it. Why the
        work can't start, a line each: the instrument isn't in the lab, connected or switched on, or a reading it
        needs fails, however (nothing that protects a drive is set aside). Its other readings aren't asked, nor its
        error queue: other work may be using it."""
        out: List[str] = []
        for name in names:
            wanted = needs.get(name) or {}
            inst = self.lab.instruments.get(name)
            away = "not in this lab" if inst is None else (self.lab.away(name) or "switched off in the Lab panel") \
                if not inst.enabled else ""
            if away:
                out.append("%s is %s; %s" % (name, away, "; ".join("it needs %s.%s: %s" % (name, p, why)
                                                                  for p, why in wanted.items())))
                continue
            for param, why in wanted.items():
                try:
                    self.lab.read(name, param)
                except Exception as e:
                    out.append("%s.%s can't be read (%s); it needs it: %s" % (name, param, error_words(name, e), why))
        return out

    def checked(self, plan: Plan, fresh: Optional[bool] = None) -> Tuple[Optional[str], List[str]]:
        """What refuses this plan before anything is asked or set, read now: the plan itself (validate), the
        instruments it uses (preflight, for what it needs of them: needs), and its preconditions. (why it is refused,
        None when it may go on; what it is told: readings that failed which it doesn't need). Only reads. fresh: ask
        an instrument that passed lately again (by default when the plan drives the sample: it checks them now). Told
        too: a measured instrument's time constant (a lock-in's) that the settle after each step doesn't cover five
        times over, so each reading still lags the step before it (a pump-probe decay smeared along its delay)."""
        errors = self.validate(plan)
        if errors:
            return "plan invalid: " + "; ".join(errors[:5]), []
        needs = self.needs(plan)
        # a plan that drives the sample always checks its instruments now; one that only measures trusts a check
        # from the last HEALTHY_FOR seconds (if one has died since, its reading fails and the scan just stops)
        results = self.preflight(plan.requires, fresh=bool(self.drive_values(plan)) if fresh is None else fresh,
                                 needs=needs)
        stop, told = self.judge(results, needs)
        # what protects it on instruments it doesn't use itself (a lab watch that stops runs, on a cryostat it doesn't
        # set): read now, as that protection will read it
        stop += self.read_needed([i for i in needs if i not in plan.requires], needs)
        if stop:
            return "preflight failed: " + "; ".join(stop), told
        return self._preconditions_problem(plan), list(told) + self.lags(plan)

    def lags(self, plan: Plan) -> List[str]:
        """A measured instrument's time constant (a lock-in's) that the settle after each step doesn't cover five times
        over, so each reading still lags the step before it, in words; read now. Said before the run too (validate_plan,
        its card), not only after it (a beginner's settle 0 under a 100 ms time constant was told after 77 s)."""
        told: List[str] = []
        # the shortest hold after a step of the inner sweep, as the run takes them (settle_first, else the plan's
        # settle; 0 s, none, is the worst: a plan without a settle line was never told), and a stabilize's least wait
        inner = next((a for a in reversed(plan.axes) if a.kind == "instrument"), None)
        holds = [plan.settle if h is None else h for h in (inner.settle_first(k) for k in range(len(inner.values)))] \
            if inner is not None and inner.values else [plan.settle]
        hold = min(holds) + (inner.stabilize.duration if inner is not None and inner.stabilize else 0.0)
        wait = "the wait after each step (settle and stabilize), %s," if inner is not None and inner.stabilize else \
            "the shortest settle, %s," if len(set(holds)) > 1 else "settle %s"
        set_up = {(s.instr, s.param): s.value for s in plan.setup}
        for name in dict.fromkeys(i for i, _ in plan.measure) if inner is not None else ():
            inst = self.lab.instruments.get(name)
            spec = next((p for p in inst.card.params.values() if p.name in ("tc", "time_constant") or
                         p.label.lower() == "time constant"), None) if inst is not None else None
            if spec is None:
                continue
            try:
                value = set_up[(name, spec.name)] if (name, spec.name) in set_up else self.lab.read(name, spec.name)
                text = str(spec.show(value) if not isinstance(value, str) else value).replace("us", "µs")
                number, unit = re.match(r"\s*([-+0-9.eE]+)\s*(\S*)", text).groups()
                seconds = float(number) * {"s": 1.0, "ms": 1e-3, "µs": 1e-6, "ks": 1e3}[unit or "s"]
            except Exception:   # not read now, or no time it gives: nothing told
                continue
            if hold < 5 * seconds:
                told.append("%s is under 5 × %s.%s (5 × %s = %s): each reading still lags the step before it; "
                            "settle ≥ %s" % (wait % (num(hold) + " s"), name, spec.name, text, num(5 * seconds) + " s",
                                             num(5 * seconds) + " s"))
        return told

    def unexcited(self, plan: Plan, chain: Any) -> List[str]:
        """The measurement chain's excitation at 0 as the run would measure (its setup doesn't set it, nor does it
        sweep it), in words: a beginner's gate sweep measured lockin.X through an excitation at 0 V for 77 s, and heard
        of it only after, though the chain named lockin.amplitude. Only for a plan that reads one of the chain's
        readings, where it names them: a gate-leakage plan that read smu.I alone was told to switch on an excitation
        it doesn't read through. [] otherwise."""
        measured = {canonical(self.lab, "%s.%s" % tuple(m)) for m in list(plan.measure) + [m for a in plan.axes
                                                                                           for m in a.measure]}
        chain = own_chain(self.lab, measured, chain)   # none on record: a lock-in's own sine output
        exc = (chain.get("excitation") or {}) if isinstance(chain, dict) else {}
        through = {canonical(self.lab, k) for k in (chain.get("readings") or {})} if exc else set()
        if not exc.get("source") or not measured or (through and not measured & through):
            return []
        try:
            inst, spec = self.lab.resolve(exc["source"])
        except KeyError:
            return []
        key = "%s.%s" % (inst.name, spec.name)
        swept = {canonical(self.lab, a.key) for a in plan.axes if a.kind in ("instrument", "ramp")} | {
            canonical(self.lab, k) for k, _ in plan.swept_settings()}
        if key in swept:
            return []
        set_up = {canonical(self.lab, s.key): s.value for s in plan.setup}
        try:
            value = spec.coerce(set_up[key]) if key in set_up else self.lab.read(inst.name, spec.name)
        except Exception:   # it can't be read now: nothing said
            return []
        if not _num(value) or value != 0:
            return []
        if exc.get("own") and self._pumped(plan, swept):   # the plan's own pump (or one on now) excites it: a
            # pump-probe card was told to set the sine out its own laser and shutter made needless (Kenji, W028)
            return []
        if exc.get("own"):   # no chain on record: the lock-in's own sine output, said as such
            return ["%s, %s's own sine output, is %s%s, so what the run reads through %s is noise alone unless another "
                    "source excites the sample: set it in the plan's setup (measurement_chain records what excites "
                    "it)" % (key, inst.name, spec.show(value), " in the plan's setup" if key in set_up else
                             " and the plan doesn't set it", inst.name)]
        return ["the measurement chain's excitation, %s, is %s%s, so what the run reads through it is noise alone: "
                "set it in the plan's setup" % (key, spec.show(value), " in the plan's setup" if key in set_up else
                                                " and the plan doesn't set it")]

    def _pumped(self, plan: Plan, swept: Set[str]) -> bool:
        """Whether a light or a microwave reaches the sample in this run, by the rule the assessment uses after it
        (analysis._pumped): as the plan's setup sets it, else as the lab stands now. Its card and its assessment
        judge the lock-in's own output alike."""
        from .analysis import PUMPS, _pumped
        setup: Dict[str, Any] = {}
        for s in self.ordered(plan.setup):
            try:
                setup[canonical(self.lab, s.key)] = self.lab.resolve(s.key)[1].coerce(s.value)
            except (KeyError, ValueError):
                continue
        start: Dict[str, Dict[str, Any]] = {}
        for name, inst in self.lab.instruments.items():   # only the pumps' drives are read, as the card has them
            if not any(p in str(inst.card.kind) for p in PUMPS):
                continue
            for d in inst.card.drives:
                try:
                    start.setdefault(name, {})[d.name] = self.gate._current(inst, d)
                except Exception:
                    continue
        try:
            return _pumped(self.gate, {"setup": setup}, start, swept)
        except Exception:   # a card is never lost to it
            return False

    def _preconditions_problem(self, plan: Plan) -> Optional[str]:
        """Why the plan's preconditions don't hold now, in words; None when they do."""
        for cond in plan.preconditions:
            try:
                ok, actual = cond.check(self.lab.read)
            except Exception as e:   # a reading that failed since its instrument's check
                return "precondition %s can't be checked: %s" % (cond.text, error_words(cond.instr, e))
            if not ok:
                _, spec = self.lab.resolve(cond.key)
                return "precondition %s not met (now %s)" % (cond.text, spec.show(actual))
        return None

    # ------------------------------------------------------------------ dry run and run

    def unit_of(self, key: str) -> Optional[str]:
        """A number setting's unit, for a plan's values written with theirs (plans.with_units); None for any other."""
        try:
            spec = self.lab.resolve(key)[1]
        except KeyError:
            return None
        return spec.unit if spec.numeric else None

    def simulate(self, plan: Any) -> RunReport:
        """Run the plan on a simulated copy of the lab. The real lab is untouched."""
        plan = plan if isinstance(plan, Plan) else load_plan(plan, names=self.lab.config.names, units=self.unit_of)
        twin = self.lab.make_twin()
        approver = SimulationApprover()
        gate = self.gate.rehearsing(SafetyGate(twin, approver, EventLog(None, twin.clock), envelope=self.gate.envelope,
                                               operator="dry-run"))
        engine = RunEngine(gate, RunStore(None))
        engine.analyze = False  # the twin's numbers are not the sample's
        report = engine.run(plan, dry_run=False)   # the lab's watches and interlocks stop it as the run (RunStops)
        report.would_ask = [str(r) for r in approver.requests]
        report.message = "dry run: " + report.message
        return report

    def _as_recorded(self, source: Dict[str, Any]) -> Dict[str, Any]:
        """The plan as its record keeps it: a list setting's value by its card's name (YAML reads a bare off as false:
        tc.heater_range went to off, and the plan as it ran said false)."""
        out = dict(source)
        for part in ("setup", "after", "on_abort"):
            if not isinstance(out.get(part), dict):
                continue
            named = {}
            for key, value in out[part].items():
                try:
                    spec = self.lab.resolve(key)[1] if isinstance(value, bool) else None
                    named[key] = spec.coerce(value) if spec is not None and spec.type == "enum" else value
                except (KeyError, ValueError):
                    named[key] = value
            out[part] = named
        return out

    def run(self, plan: Any, dry_run: bool = False, meta: Optional[Dict[str, Any]] = None,
            folder: Any = None, since: Optional[Tuple[int, int]] = None, notes: Iterable[str] = (),
            checked: Optional[Tuple[Optional[str], List[str]]] = None) -> RunReport:
        """Validate, check the instruments, ask once for the drive ranges, run, log, analyse. No dry run unless asked
        (dry_run), or in auto mode for a run nobody approves: there the dry run stands in for the person's look.
        Caution for drives comes from the limits, the approval, ramps and guard readings, not a rehearsal.
        folder: where the run's folder goes (its chat's folder; else the data folder's runs/). since: (the gate's stop
        generation, the lab's stops) from when the caller began (a queue picking its item): a stop since then ends
        it. notes: lines its card adds, if it asks (a dry run of it that just failed). checked: what checked() said of
        this plan just before (the queue's, which reports the item running only once that passed): not asked again."""
        # a stop while it is checked or approved ends it too: its card, then, is never shown (gate.work_since)
        since = since or (self.gate.stop_generation, self.lab.stops.count)
        try:
            plan = plan if isinstance(plan, Plan) else load_plan(plan, names=self.lab.config.names, units=self.unit_of)
        except PlanError as e:
            return self._refuse("?", "plan invalid: %s" % e)
        why, told = checked if checked is not None else self.checked(plan)
        if why:   # the plan, its instruments (what it needs of them) or a precondition: said before anything is asked
            return self._refuse(plan.name, why)
        drives = self.drive_values(plan)
        # what the run changes, how fast, how long, what it leaves on; the instruments a scoped watch goes by and what
        # its own setup fixes, as every card that judges it has them
        forecast = Forecast(self).plan(plan)
        techniques.account(forecast, self.lab, plan)   # its techniques' time, which the walk doesn't count
        # a technique that drives the sample runs at every point on the instrument's own clock: on this card, a
        # person's to approve (a queue's card that showed it covers it)
        running = [k for k in techniques.driving(self.lab, plan) if not self.gate.action_covered(k)]
        firing = ["%s.%s (%s)" % (i, a, self.lab.instruments[i].card.actions[a].label) for i, a in plan.trigger
                  if self.lab.instruments[i].card.actions[a].drives]
        # set-up that drives the sample (a waveform started) is on this card, not a card of its own; a queue's card
        # that showed it covers it
        starting = [k for k in forecast.driving_actions() if not self.gate.action_covered(k)]
        try:   # what a lab watch scoped to the runs that drive its own goes by, as on the run (driving)
            driven: Optional[Set[str]] = self.driven(plan)
        except Exception:
            driven = None
        items, grants, problems = self.gate.plan_approval(
            drives, forecast=forecast, asking=bool(firing or starting or running), driven=driven,
            ends={s.key: s.value for s in plan.after if action_of(self.lab, s.instr, s.param) is None})
        problems += self.interlock_problems(plan)   # a step that would break an interlock: refused now, not hours in
        if problems:
            return self._refuse(plan.name, "; ".join(problems))
        if firing:   # an action that drives the sample at every point: the person approves the run
            items = list(items) + ["At every point, after settling: %s, which drive the sample" % ", ".join(firing)]
        if starting:
            items = list(items) + forecast.action_lines(starting)
        if running or (items and plan.techniques):
            items = list(items) + techniques.lines(self.gate, plan)
        # an action that drives the sample on an instrument whose alarm nobody has said Got it to: the card names the
        # alarm (and a queue's yes doesn't cover it then: action_covered)
        for name in dict.fromkeys([k.split(".")[0] for k in running + starting] + [
                i for i, a in plan.trigger if self.lab.instruments[i].card.actions[a].drives]):
            opened = self.gate.alarm_open(self.lab.instruments[name], acting=True) if name in self.lab.instruments \
                else None
            if opened and not any(opened in str(i) for i in items):
                items = list(items) + [opened]
        if items:   # what would leave its readings empty or lagging, said before the yes, not after the run
            items = list(items) + forecast.closing() + self.unexcited(plan, (meta or {}).get("chain")) + [
                t for t in told if " lags the step before it" in t] + list(notes)
        sim = None
        # auto mode needs a clean dry run, unless a drive is on an instrument Kelvin isn't sure about (a person asks)
        could_auto = self.gate.auto and not any(self.gate.unsure(self.lab.resolve(k)[0]) for k in grants)
        if dry_run or (items and could_auto):
            sim = self.simulate(plan)
            if sim.status == "refused":
                return self._refuse(plan.name, "refused by %s" % sim.message, sim)
        if items:
            proc = (meta or {}).get("procedure") if isinstance((meta or {}).get("procedure"), dict) else None
            title = "Run plan %s%s: %s" % (plan.name, " (step %s of procedure %s v%s)" % (
                proc.get("step"), proc.get("name"), proc.get("version")) if proc else "", self.shape(plan))
            if proc:   # an SOP's step says so, and what of it this run changes (Hana, F277, Q198): a change first,
                # so whoever confirms it reads it before the rest, on every surface (Dr. Larsen, F076)
                dev = proc.get("deviations") or []
                said = ["%s procedure %s v%s's step %s%s" % (
                    "Deviations from" if dev else "As written in", proc.get("name"), proc.get("version"),
                    proc.get("step"), ": " + "; ".join(str(d) for d in dev) if dev else "")]
                items = said + list(items) if dev else list(items) + said
            if sim is not None and not sim.ok:   # what its dry run met, on a line of its own: a title once carried the
                # whole abort narrative, 600 characters (Sam, F132)
                title += "; its dry run stopped early (see below)"
                items = list(items) + ["Its dry run: %s" % sim.message]
            elif sim is not None:
                title += ", ~%s" % _dur(sim.duration_s)
            else:   # no dry run: the forecast's ramps, settling and waits
                title += forecast.duration()
            # a guard or a watch it is foreseen to meet: in its title, its first line says where (Erik, Q087)
            title += forecast.stop_title()
            request = ApprovalRequest(title, items, fixes=forecast.fixes())
            pulses.illustrate_plan(request, self.lab, plan)   # a generator it plays: its timing, drawn and exact
            auto, why = self.gate.auto_plan(grants, sim)
            if self.gate.auto and forecast.aborts:   # what its on_abort sets after a failure, judged as a queue's is
                ok, said = self.gate.auto_drives({k: Allowed.of(self.lab.resolve(k)[1], vs)
                                                  for k, vs in forecast.aborts.items()})
                if not ok:
                    auto, why = False, (list(why or []) if not auto else []) + ["its on_abort: " + w for w in said]
            if firing:
                auto, why = False, list(why or []) + ["it fires %s" % ", ".join(firing)]
            if starting:   # as do_action: an action that drives the sample is a person's to start
                auto, why = False, list(why or []) + ["it starts %s" % ", ".join(starting)]
            if running:   # nothing watches inside it: a person approves it
                auto, why = False, list(why or []) + ["it runs %s, which drives the sample on the instrument's own "
                                                      "clock" % ", ".join(running)]
            if auto:
                self.gate.auto_approve(request, why)
            elif why:
                request.items.append("Auto mode does not cover this run: " + words.reasons(why))
            with self.gate.work_since(since[0]):
                asked = auto or self.gate.ask(request)
            if not asked:
                why = " (%s)" % request.note if request.note else ""
                report = RunReport("declined", plan.name, "declined: plan %s not run%s" % (plan.name, why), dry_run=sim)
                # who declined, and their reason, as its card's note says: the digest lists this line alone
                self.gate.log.write("run_declined", by=self.gate.operator, plan=plan.name, note=request.note or None)
                return report
            # its preconditions again, as it starts: they held when it was checked, before its card's wait (a run
            # whose sample had to be below 2.5 K ran at 33 K, the sample having warmed while the card waited)
            late = self._preconditions_problem(plan)
            if late:
                return self._refuse(plan.name, late + ", since its card was answered")
        if not items and drives:   # why it asked nobody, kept with it: what it drove, each inside the project envelope,
            # a queue's yes, or toward safe (run_provenance said "a plan that only measures" of one that drove vna.power
            # and rf inside the envelope: Priya, 2026-12-23)
            try:
                unasked = [u for u in self.gate.plan_approval(drives, forecast=forecast, asking=True)[0]
                           if not u.startswith(SETTINGS_SET)]   # what it drove, not what it configured
            except Exception:   # words about it never stop a run
                unasked = []
            if unasked:   # in the caller's meta too: run_plan's reply says it
                meta = meta if meta is not None else {}
                meta["unasked"] = unasked[:12]
        # the time left counts from the dry run's duration, else the card's estimate (timing.py), not points alone
        expected = sim.duration_s if sim is not None and sim.ok else forecast.seconds or None
        self.driving = driven   # for the monitor and a rehearsal's watches; None (not known): such a watch stops it
        try:
            with self.gate.log.holding():   # the record's files stay open while it measures (EventLog.holding)
                report = self._execute(plan, grants, expected, meta, folder, since, told)
        finally:
            self.driving = None
        report.dry_run = sim
        if report.status != "done":   # something went wrong on them: check them again before the next run
            for name in plan.requires:
                self._healthy.pop(name, None)
        return report

    def shape(self, plan: Plan) -> str:
        """Its size in words: "21 points"; a ramp says what it does, its points an estimate, and the loops outside it
        ("at each of smu.V's 5 values (-2 … 2 V), measures every 3 s while magnet.B ramps …": a gate map's title once
        named only its field ramp, Tomás, F072)."""
        ramp = plan.ramp
        if ramp is None:
            return "%d points" % plan.points
        try:
            inst, spec = self.lab.resolve(ramp.key)
            per = inst.spec(spec.rate_param).unit if spec.rate_param else ""
            legs = ", then ".join(spec.show(leg.to) + (" at %g %s" % (leg.rate, per) if leg.rate is not None else "")
                                  for leg in ramp.segments)
        except KeyError:
            legs = ", then ".join(str(leg.to) for leg in ramp.segments)
        outer = []
        for a in plan.axes:
            if a is ramp or len(a.values) < 2:
                continue
            if a.kind == "repeat":
                outer.append("%d times" % len(a.values))
                continue
            try:
                span = Allowed.of(self.lab.resolve(a.key)[1], list(a.values)).show(self.lab.resolve(a.key)[1])
            except (KeyError, ValueError, TypeError):
                span = "%s … %s" % (a.values[0], a.values[-1])
            outer.append("at each of %s's %d values (%s)" % (a.key, len(a.values), span))
        return "%smeasures every %s while %s ramps to %s (%s)" % (
            ", ".join(outer) + ", " if outer else "", _dur(ramp.every), ramp.key, legs,
            "~%d points" % plan.points if ramp.estimate else "as many points as it takes")

    def _refuse(self, name: str, why: str, sim: Optional[RunReport] = None) -> RunReport:
        self.gate.log.write("run_refused", by=self.gate.operator, plan=name, reason=why)
        return RunReport("refused", name, "refused: %s" % why, dry_run=sim)

    def _stabilize(self, st: Stabilize, gen: int, warnings: List[str], target: Any = None,
                   record: Optional[Callable[[], Any]] = None,
                   guard: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, Any]:
        """Wait until st's reading moves by less than st.within over st.duration (or give up at st.timeout, measure
        anyway and say so). With st.near, it must also be that close to its set point: the one its instrument reads
        back, else `target` (a sweep's value in the reading's unit); a steady reading short of it, or a frozen dead
        sensor, has not settled. record: takes a point, every st.every seconds while it waits. guard: the run's guards,
        read at each of its readings, which stands in for theirs (an overshoot past the laser's 20 K guard while
        tc.T_sample settled went unread, the point after it reading only the settled value). Returns when it settled
        (or didn't), for the run's record."""
        clock, lab = self.lab.clock, self.lab
        t0 = clock.now()
        window: deque = deque()
        spec = lab.resolve(st.key)[1]
        goal = target
        if st.near is not None:
            own = self._set_point_of(st)
            goal = lab.read(*own.split(".", 1)) if own else target
        logged = None
        while True:
            now, value = clock.now(), lab.read(st.instr, st.param)
            if guard is not None:
                guard({st.key: value})
            window.append((now, value))
            while window and now - window[0][0] > st.duration:
                window.popleft()
            values = [v for _, v in window]
            numbers = all(_num(v) for v in values)
            swing = max(values) - min(values) if numbers else math.inf
            close = st.near is None or (_num(goal) and _num(value) and abs(value - goal) <= st.near)
            if now - t0 >= st.duration and swing <= st.within and close:
                return {"read": st.key, "settled": True, "after_s": round(now - t0, 3)}
            if now - t0 > st.timeout:
                far = "" if close else "; it reads %s, not within %s of %s" % (
                    spec.show(value) if _num(value) else repr(value), spec.show(st.near),
                    spec.show(goal) if _num(goal) else "its set point")
                warnings.append("%s did not settle within %s in %s (last swing %s%s); measured anyway"
                                % (st.key, spec.show(st.within), _dur(st.timeout),
                                   spec.show(swing) if numbers else "not a number", far))
                return {"read": st.key, "settled": False, "after_s": round(now - t0, 3)}
            if self.gate.stop_generation != gen:
                raise _Abort(self.gate.stop_words())
            pause = max(0.05, min(2.0, st.duration / 10))
            if record is not None and st.every:
                if logged is None or now - logged >= st.every - 1e-9:
                    record()   # a point while it waits, marked stabilizing
                    logged = now
                pause = max(0.0, min(pause, logged + st.every - clock.now()))
            self.gate._pause(pause, gen)   # a stop wakes it at once

    def _execute(self, plan: Plan, grants: Dict[str, Any], expected_s: Optional[float] = None,
                 meta: Optional[Dict[str, Any]] = None, folder: Any = None,
                 since: Optional[Tuple[int, int]] = None, told: Iterable[str] = ()) -> RunReport:
        """expected_s: the dry run's duration (lab time), else the card's estimate, for an honest time-left estimate
        that counts ramps. A real run measures how long its readings, steps and points take (timing.py), for the
        estimates after it; a dry run's twins take what this lab's runs measured (lab.pace), so it counts what the card
        counts. told: what its preflight said it doesn't need (a reading that failed): its record's first warnings."""
        gate, lab, clock = self.gate, self.lab, self.lab.clock
        gen, stops = since if since is not None else (gate.stop_generation, lab.stops.count)
        timing, pace = getattr(lab, "timing", None), getattr(lab, "pace", None)
        took = Took()
        # reports say where a run was taken, even after the lab changes; meta: whose work it is, its queue item
        ai = gate.log.ai_now()   # the AI whose chat started it (its model), kept with the run
        rec = self.store.create(plan.name, self._as_recorded(plan.source), gate.operator, folder, meta=dict(
            {"lab": lab.config.name, "simulated": all(i.simulated for i in lab.instruments.values())},
            **dict({"ai": ai} if ai else {}, **(meta or {}))))
        # the lab as it starts: its own instruments read, every other one only looked at (Lab.snapshot's needed),
        # so an instrument it doesn't use that hangs never holds it up, and a Stop meanwhile ends it at once
        start = lab.snapshot(needed=plan.requires)
        # the watches and interlocks that stop it at its points, as they stand as it begins: the same on its rehearsal.
        # What they send to safe is the lab's watch's or interlock's doing, recorded as the monitor's would be
        stoppers = RunStops(gate, plan.requires, "monitor", start, driven=self.driving)
        # a ramp with no estimate counts one point a leg: its points are unknown ("51 of about 1": Okafor)
        planned = plan.points if plan.ramp is None or plan.ramp.estimate else None
        try:   # its record's first lines: a folder that can't be written (its drive went away, a full disk) starts none
            rec.snapshot("start", start)
            gate.log.write("run_start", by=rec.meta.get("operator") or gate.operator, run=rec.run_id, plan=plan.name,
                           points=planned)   # its operator: who started the queue that runs it, else the gate's
            cols = self.columns(plan)
            rec.set_columns(cols)
            rec.note(units=self.units(start), planned_points=planned)
        except OSError as e:
            rec.abandon()
            raise RunFolderError("Kelvin could not write the run's record in %s (%s), so the run did not start and "
                                 "nothing was set" % (rec.path, e.strerror or e)) from e
        self._emit(event="start", run_id=rec.run_id, plan=plan.name, total=plan.points, **cols)
        t0, wall0 = clock.now(), time.time()
        status, reason, n = "done", None, 0
        tripped: Optional[str] = None   # the drive whose guard's trip ended it
        warnings: List[str] = list(told) + ([rec.moved] if getattr(rec, "moved", None) else [])

        def apply(instr: str, param: str, value: Any) -> None:
            if gate.stop_generation != gen:   # a stop that came between steps (or while the run was starting)
                raise _Abort(gate.stop_words())
            if action_of(lab, instr, param) is not None:   # the card's action, run once; on the run's card if it drives
                if lab.instrument(instr).simulated:
                    return   # a twin has nothing to start
                r = gate.act(instr, param, in_plan=True)
            else:
                inst = lab.instrument(instr)
                before, began = inst._last.get(param), clock.now()
                r = gate._set(instr, param, value, True, "plan:" + plan.name, gen=gen)   # a stop ends its waits too
                if r.ok:
                    stepped(inst, param, before, r.value, clock.now() - began)
            if not r.ok:
                raise _Tripped(r.message, getattr(r, "tripped", None) or r.target) if r.action == "tripped" \
                    else _Abort(r.message)

        def stepped(inst: Any, param: str, before: Any, after: Any, seconds: float) -> None:
            """A drive or setting it stepped: what each step took beyond its dwell; a rehearsal takes as long."""
            spec = inst.spec(param)
            n, dwell = timing_steps(inst, spec, before, after)
            if not n:
                return
            key, away = "%s.%s" % (inst.name, param), away_from_safe(spec, before, after)
            took.step(key, (seconds - dwell) / n, away)
            if pace is not None:
                clock.sleep(n * pace.step_s(key, away))

        def read(key: str, get: Callable[[], Any]) -> Any:
            """One reading, timed; a rehearsal takes as long as this lab's runs measured it (with these settings)."""
            began = clock.now()
            value = get()
            spent = clock.now() - began
            took.read(key, spent)
            if pace is not None:
                inst = lab.instrument(key.split(".", 1)[0])
                s = pace.read_s(key, inst._last.get)
                if s is not None and s > spent:
                    clock.sleep(s - spent)
            return value

        def aim(instr: str, param: str, value: Any) -> Any:
            """A ramp's set point, set without waiting for its reading: the ramp measures while it gets there."""
            if gate.stop_generation != gen:
                raise _Abort(gate.stop_words())
            r = gate._set(instr, param, value, False, "plan:" + plan.name, gen=gen)
            if not r.ok:
                raise _Tripped(r.message, getattr(r, "tripped", None) or r.target) if r.action == "tripped" \
                    else _Abort(r.message)
            return r

        def time_left(done: int) -> float:
            wall, lab_t = time.time() - wall0, clock.now() - t0
            by_points = wall / done * max(0, plan.points - done) if done else 0.0
            if expected_s and lab_t > 0:   # a run past its estimate goes by its points still to take
                left = max(0.0, expected_s - lab_t) * wall / lab_t
                return left if left > 0 or done >= plan.points else by_points
            return by_points

        def lab_left(done: int) -> float:
            """The time left on the lab's own clock (time_left's is the computer's): what a simulated lab whose clock
            passes at once says, where the computer's reads ~0 s at point 26 of 122 (Tomás, 2026-12-23)."""
            lab_t = clock.now() - t0
            by_points = lab_t / done * max(0, plan.points - done) if done else 0.0
            if expected_s and expected_s > lab_t:
                return expected_s - lab_t
            return by_points

        # what the sweep changes again: its axes, and the levels a swept switch parks and puts back; a ramp's rate where
        # its legs set their own (a setup's 0.05 T/min, then a leg's 0.5 T/min, was once taken for a level lost)
        swept = {a.key for a in plan.axes if a.kind in ("instrument", "ramp")} | {k for k, _ in plan.swept_settings()}
        for key in list(swept):
            swept.update("%s.%s" % (key.split(".", 1)[0], d) for d in lab.resolve(key)[1].enables)
        swept.update(self.ramp_rates(plan))
        ramp = plan.ramp
        followed = self.followed(ramp) if ramp is not None else None   # the reading a ramp follows: its column
        logs_waits = any(a.stabilize is not None and a.stabilize.every for a in plan.axes)
        # a time series keeps to its clock: `every` is the period between its points, and its column is when each
        # was read (a 60 s trace "every 0.02" with 0.02 s readings took 120 s, its column said 60 s: Lucas, F004)
        timed = next((a for a in plan.axes if a.kind == "time"), None)
        state: Dict[str, Any] = {"last": {}, "time0": None, "read_at": None, "late": 0, "late_s": 0.0}
        tvalues = {t.key: dict(t.values) for t in plan.techniques}   # each technique's values, as its sweep steps them
        gaps: List[Dict[str, Any]] = []      # points a plan's retry took again, and the time lost
        shortfall: List[str] = []   # after: steps that fell short: what the run touched goes to safe still
        settled: List[Dict[str, Any]] = []   # when each stabilize settled (or didn't)
        legs: List[Dict[str, Any]] = []      # a ramp's legs: when each began, got there and ended
        ended: List[str] = []                # why loops ended before their last value (until: or while:)

        def readings(row: Dict[str, Any]) -> None:
            """One point's reading: a ramp's own reading, the cards' actions, then what the plan measures."""
            if followed:
                row[followed] = read(followed, lambda: lab.read(*followed.split(".", 1)))
            for instr, action in plan.trigger:   # the cards' actions: arm, trigger, fire
                if lab.instrument(instr).simulated:
                    read("%s.%s" % (instr, action), lambda: None)   # a twin has no trigger to fire: it takes as long
                    continue
                done = read("%s.%s" % (instr, action), lambda: gate.act(instr, action, in_plan=True))
                if not done.ok:
                    raise _Abort("%s.%s: %s" % (instr, action, done.message))
            for step in plan.techniques:   # the cards' techniques: their buffers, as traces
                inst, tech = techniques.of(lab, step.instr, step.name)
                try:
                    buffers = techniques.run(gate, inst, tech, tvalues[step.key], stops, "plan:" + plan.name)
                except techniques.Refused as e:
                    raise _Abort(str(e))
                techniques.record(row, step.key, tech, buffers)
            for instr, param in plan.measure:
                key = "%s.%s" % (instr, param)
                if key == followed:
                    continue   # read already, as the ramp's column
                row[key] = read(key, lambda: lab.read(instr, param))
                mspec = lab.instrument(instr).spec(param)
                if mspec.axis:  # record the trace's x-axis as it was when measured
                    row[key + ".axis"] = [lab.read(instr, mspec.axis[0]), lab.read(instr, mspec.axis[1])]
                elif mspec.axis_step and row[key]:   # an oscilloscope's: origin and the step between points
                    x0, dx = lab.read(instr, mspec.axis_step[0]), lab.read(instr, mspec.axis_step[1])
                    row[key + ".axis"] = [x0, x0 + dx * (len(row[key]) - 1)]
                elif mspec.x_values:   # its x values (a spectrometer's wavelengths), as they were then
                    row[key + ".x"] = lab.read(instr, mspec.x_values)
                if mspec.type == "image" and row[key] and rec.path is not None:   # the frame's file
                    row[key] = frames.keep(row[key], rec.path, key, n)

        def measured(row: Dict[str, Any]) -> float:
            """readings(row), tried again on a fault that can pass when the plan says retry:. Returns the time lost
            (0: none). After a fault the instrument may have restarted (a power blip puts its outputs back to their
            power-on state), so the setup's levels are read back before the point counts: never measured dark."""
            tries, first, why = 0, None, ""
            while True:
                began_at = clock.now()
                row["t"] = round(began_at - t0, 6)
                try:
                    readings(row)
                    break
                except Exception as e:
                    if plan.retry is None or tries >= plan.retry.times or not _transient(e):
                        if tries:
                            raise _Abort("%s (tried %d times)" % (str(e).splitlines()[0] if str(e) else
                                                                  type(e).__name__, tries + 1))
                        raise
                    tries += 1
                    first = clock.now() if first is None else first
                    why = why or (str(e).splitlines()[0][:160] if str(e) else type(e).__name__)
                    gate.log.write("retry", by=gate.operator, run=rec.run_id, point=n, attempt=tries,
                                   error=str(e).splitlines()[0][:200] if str(e) else type(e).__name__)
                    if not lab.stops.sleep(clock, plan.retry.wait, stops) or gate.stop_generation != gen:
                        raise _Abort(gate.stop_words())
            if timed is not None and timed.key in row:   # a time series' point: when it was read, as t is, from the
                if state["time0"] is None:              # series' first reading (its loop starts again: from there)
                    state["time0"] = began_at
                row[timed.key] = round(began_at - state["time0"], 6)
                state["read_at"] = began_at
            if first is None:
                return 0.0
            wrong = self.readback_problems(plan.setup, swept)
            if wrong:
                raise _Abort("after %s, %s, so the run would not measure at what was approved (did it restart?)"
                             % (why, "; ".join(wrong)))
            lost = round(clock.now() - first, 3)
            gaps.append({"point": n, "t": row["t"], "lost_s": lost, "tries": tries, "error": why})
            return lost

        def take(at: Dict[str, Any], waiting: bool = False) -> Dict[str, Any]:
            """Measure and record one point at these loop values; waiting: logged while a stabilize waits."""
            nonlocal n
            if n >= MAX_POINTS:
                raise _Abort("the run has %d points, the most one run keeps" % MAX_POINTS)
            row: Dict[str, Any] = {"i": n, "t": 0.0}
            row.update(at)
            lost = measured(row)
            began = clock.now()
            if plan.retry is not None:
                row["gap_s"] = lost   # the time lost to a fault just before this point (0: none)
            if logs_waits:
                row["stabilizing"] = 1 if waiting else 0
            try:
                rec.add(row)
            except OSError as e:   # its folder's drive went away, a full disk: it stops, and people hear of it
                raise _Abort(self._unwritten(rec, e))
            n += 1
            state["last"] = row
            self._emit(event="point", run_id=rec.run_id, done=n, total=max(plan.points, n), row=row,
                       eta_s=time_left(n), lab_eta_s=lab_left(n))
            guard(row)   # read with the point (its own readings as taken), so the estimates after it count it
            if gate.stop_generation == gen:   # a watch or an interlock, as the monitor would, at the point itself
                stoppers.check(row)
            took.point(clock.now() - began)   # recording it, beyond its readings
            if pace is not None:
                clock.sleep(pace.point_s())
            if gate.stop_generation != gen:
                raise _Abort(gate.stop_words())
            state["took_at"] = clock.now()
            return row

        def guard(seen: Optional[Dict[str, Any]] = None) -> None:
            """The guards of the run's drives that are on, whichever drive moves (a laser's on the sample's
            temperature while a set point warms it): one past its limit trips its drive, and the run stops. seen: a
            point's readings, which a guard reading among them uses rather than asking again."""
            tripped = gate.run_guard_trip(moving=ramp.key if ramp is not None else "", seen=seen) if guarding else None
            if tripped is not None:
                raise _Tripped(tripped.message, tripped.target)

        def rest(seconds: float) -> bool:
            """A settle or a time step's wait, ended by a stop (False); the run's guards read meanwhile, every
            GUARD_EVERY_S, inside the wait (it lasts as long as before: the point after it reads them anyway)."""
            if not guarding:
                return lab.stops.sleep(clock, seconds, stops)
            end = clock.now() + seconds
            while True:
                left = end - clock.now()
                if left <= 1e-9:
                    return True
                if not lab.stops.sleep(clock, min(left, GUARD_EVERY_S), stops):
                    return False
                if end - clock.now() > 1e-9:
                    guard()

        def ends(until: Any, while_: Any, row: Dict[str, Any]) -> Optional[str]:
            """Why a loop ends after this point: its until: holds, or its while: no longer does; also when that can't
            be told (a reading that isn't a number): a condition nobody can check ends the loop."""
            def read(instr: str, param: str) -> Any:
                key = "%s.%s" % (instr, param)
                return row[key] if key in row else lab.read(instr, param)
            if until is not None:
                holds = until.check(read)
                if holds is None or holds:
                    return "until %s%s" % (until.text, "" if holds else " could not be told (not a number)")
            if while_ is not None:
                holds = while_.check(read)
                if not holds:
                    return "while %s %s" % (while_.text, "no longer held" if holds is False else
                                            "could not be told (not a number)")
            return None

        def point(at: Dict[str, Any]) -> bool:
            why = ends(plan.until, plan.while_, take(at))
            if why:
                ended.append("%s, at point %d" % (why, n))
            return not why

        # what sets: works out again when a loop takes a value: the settings whose expressions use it
        index = {a.key: j for j, a in enumerate(plan.axes)}
        index.update({w.key: j for j, a in enumerate(plan.axes) for w in a.with_})
        worked: Dict[int, List[Any]] = {}
        for c in plan.sets:
            for j in sorted({index[name] for name in c.names}):
                worked.setdefault(j, []).append(c)
        spans = {key: (min(values), max(values)) for key, values in plan.swept_settings()
                 if values and all(_num(v) for v in values)}

        def together(moves: List[Tuple[str, str, Any]]) -> None:
            """The settings a loop sets at one point (its own, with:, sets:), moved together: drives the gate ramps
            go a ramp step at a time, each in turn, so two gates of a device travel the line between their points
            rather than one and then the other (which could put a field on the device it never sees in the scan).
            Only between values the run was approved for: from where a drive is before the run, it goes on its own
            (the steps on the way are not values of the run). A drive reads back within half a ramp step (or its
            card's tolerance) of its span: the readback's noise (7.28 read for 7.279999999999999) is no move from it,
            and its steps start from where it is, taken into the span. Each step goes through the gate."""
            paired, alone = [], []
            for instr, param, value in moves:
                try:
                    inst, spec = lab.resolve("%s.%s" % (instr, param))
                    target = spec.coerce(value)
                    now = gate._current(inst, spec) if spec.is_drive and spec.numeric and spec.ramp == "gate" else None
                except (KeyError, ValueError):
                    now = None
                span = spans.get("%s.%s" % (instr, param))
                try:
                    step = (spec.ramp_step or inst.rate(spec.name) * 0.2) if now is not None else None
                except Exception:   # no rate to step at: the gate sets it as it would alone
                    step = None
                slack = max(spec.tol or 0.0, step / 2, 1e-9 * max(1.0, abs(span[0]), abs(span[1]))) \
                    if step and step > 0 and span else None
                if slack is not None and _num(now) and _num(target) and span[0] - slack <= now <= span[1] + slack:
                    start = min(max(float(now), span[0]), span[1])
                    paired.append((instr, param, start, target,
                                   max(1, int(math.ceil(abs(target - start) / step - 1e-9)))))
                else:
                    alone.append((instr, param, value))
            for instr, param, value in alone:
                apply(instr, param, value)
            steps = max([p[4] for p in paired] or [1])
            if len(paired) < 2 or steps == 1:
                for instr, param, _, target, _ in paired:
                    apply(instr, param, target)
                return
            for s in range(1, steps + 1):
                for instr, param, start, target, _ in paired:
                    apply(instr, param, target if s == steps else start + (target - start) * s / steps)

        def ramped_by_gate(step: Step) -> bool:
            """A step together() can move with others: a numeric drive the gate ramps, not one of the card's actions."""
            if action_of(lab, step.instr, step.param) is not None:
                return False
            try:
                spec = lab.resolve(step.key)[1]
            except KeyError:
                return False
            return spec.is_drive and spec.numeric and spec.ramp == "gate"

        def set_axis(axis: Axis, j: int, k: int, v: Any, at: Dict[str, Any]) -> Dict[str, Any]:
            """Loop j at its k-th value: its setting, what moves with it and what sets: works out from it, together;
            then its stabilize, its settle (first_settle for its first value) and the readings it takes once per
            value. Returns what each point inside it records of this: with:, sets: and those readings."""
            extra: Dict[str, Any] = {}
            if axis.kind in ("instrument", "variable"):
                moves = [(axis.instr, axis.param, v)] if axis.kind == "instrument" else []
                for w in axis.with_:
                    moves.append((w.instr, w.param, w.values[k]))
                    extra[w.key] = w.values[k]
                if worked.get(j):   # its other values: as the loops outside are, and where the loops inside start
                    known = {**at, axis.key: v, **extra}
                    for inner in plan.axes[j + 1:]:
                        known.setdefault(inner.key, inner.values[0] if inner.values else None)
                        for w in inner.with_:
                            known.setdefault(w.key, w.values[0] if w.values else None)
                    for c in worked[j]:
                        try:
                            value = expr.scalar(c.text, known)
                        except expr.ExprError as e:
                            raise _Abort("sets.%s: %s" % (c.key, e))
                        moves.append((c.instr, c.param, value))
                        extra[c.key] = value
                together(moves)
                st = axis.stabilize
                if st:
                    log = (lambda: take({**at, axis.key: v, **extra}, waiting=True)) if st.every else None
                    info = self._stabilize(st, gen, warnings, v if self._same_unit(axis.key, st.key) else None, log,
                                           guard)
                    settled.append(dict(info, axis=axis.key, value=v, t=round(clock.now() - t0, 3), within=st.within,
                                        hold_s=st.duration))   # the band it was asked to settle in (stepresponse)
                hold = axis.settle_first(k)
                if not rest(hold if hold is not None else plan.settle):
                    raise _Abort(gate.stop_words())   # a stop ends a settle at once
            elif axis.kind == "time" and k == 0:   # its first point starts its clock (time 0 at its reading)
                state["time0"] = state["read_at"] = None
            elif axis.kind == "time":   # the next point `every` after the last one's reading began, not after it ended
                due = (state["read_at"] if state["read_at"] is not None else clock.now()) + axis.every
                wait = due - clock.now()
                if wait > 1e-9:
                    if not rest(wait):
                        raise _Abort(gate.stop_words())
                elif -wait > 0.05 * axis.every:   # its readings take longer than the period: at once, and counted
                    state["late"] += 1
                    state["late_s"] = max(state["late_s"], -wait)
            elif axis.kind == "technique":   # one of a technique's parameters: its next runs use this value
                name, _, param = axis.param.partition(".")
                tvalues["%s.%s" % (axis.instr, name)][param] = v
                hold = axis.settle_first(k)
                if not rest(hold if hold is not None else plan.settle):
                    raise _Abort(gate.stop_words())
            for instr, param in axis.measure:   # once per value, after it settled, kept on every point inside
                key = "%s.%s" % (instr, param)
                extra[key] = read(key, lambda: lab.read(instr, param))
            return extra

        def loop(j: int, at: Dict[str, Any]) -> bool:
            """Loop j and the ones inside it, at the outer loops' values; False once the plan's until: or while:
            has ended the whole sweep."""
            if j == len(plan.axes):
                return point(at)
            axis = plan.axes[j]
            if axis.kind == "ramp":
                return ramped(axis, at)
            extra: Dict[str, Any] = {}
            for k, v in enumerate(axis.values):
                same = k and v == axis.values[k - 1] and all(w.values[k] == w.values[k - 1] for w in axis.with_)
                if not same:   # the same value again right after: nothing to set
                    extra = set_axis(axis, j, k, v, at)
                if not loop(j + 1, {**at, axis.key: v, **extra}):
                    return False
                why = ends(axis.until, axis.while_, state["last"]) if (axis.until or axis.while_) else None
                if why:   # this loop's other values are skipped; the loops outside it go on
                    ended.append("%s: %s, at point %d" % (axis.key, why, n))
                    break
            return True

        def ramped(axis: Axis, at: Dict[str, Any]) -> bool:
            """A ramp: each leg's rate and target set without waiting, then a point every axis.every seconds until
            its reading is within tolerance of the target, and hold: seconds more. A leg whose reading stops getting
            closer for axis.stall stops the run (fail closed: a stuck cryostat isn't waited on for hours). A leg away
            from safe reads its drive's guards at every point and between points, as a set point's wait does: nothing
            else reads them while the instrument ramps by itself (a ramp heated the sample to 50 K past its guard at
            20 K, and ended "done")."""
            inst, spec = lab.resolve(axis.key)
            tol = axis.within if axis.within is not None else spec.tol
            own = "%s.%s" % (axis.instr, spec.readback) if spec.readback else None

            def guarded(seen: Any = None, point: bool = False) -> None:
                """A guard past its limit trips as in a set point's wait (the drive to safe, or held), and the run
                stops. seen: the reading the ramp follows, just taken. Between points, the run's other guarded drives
                too (a laser's guard on the temperature this ramp warms); at a point (point), take read them."""
                trip = gate._guard_trip(inst, spec)
                if trip is None:
                    if not point:
                        guard()
                    return
                try:   # where the drive's own reading is, for the trip's words and its move to safe
                    where = seen if own == followed and seen is not None else inst.read(spec.readback) if own else None
                except Exception:
                    where = None
                raise _Tripped(gate._tripped(inst, spec, where if _num(where) else None, trip).message, axis.key)

            for li, leg in enumerate(axis.segments):
                if leg.rate is not None:
                    apply(axis.instr, spec.rate_param, leg.rate)
                r = aim(axis.instr, axis.param, leg.to)
                watch = r.action == "set" and (r.before is None or not spec.distance(leg.to) < spec.distance(r.before))
                try:
                    eta = gate._eta(inst, spec, r.before, leg.to) if watch else None
                except Exception:
                    eta = None
                poll = max(0.1, min(GUARD_EVERY_S, (eta or 10.0) / 50))
                began = clock.now()
                way = Approach(leg.to, tol, began, rate_per_s(inst, spec, leg.rate), axis.stall or None)
                info: Dict[str, Any] = {"to": leg.to, "rate": leg.rate, "hold": leg.hold,
                                        "began_t": round(began - t0, 3)}
                legs.append(info)
                due, there = began, None
                # the leg before took its last point less than a period ago (setting this leg's rate and target took
                # less): that point is this one's first too, and the next comes a period after it, on the ramp's
                # clock. Taken again at once, the turnaround was recorded twice and the run had more points than
                # planned (Tomás, F228); on an instrument whose commands take time too (review of 0.3.63)
                last = state.get("last") if li > 0 else None
                again = last is not None and clock.now() - (t0 + float(last.get("t") or 0.0)) < axis.every - 1e-9
                if again:
                    due = t0 + float(last.get("t") or 0.0)
                while True:
                    row, again = (state["last"], False) if again else (take(at), False)
                    if watch:
                        guarded(row.get(followed), point=True)
                    now, value = clock.now(), row.get(followed)
                    stuck = way.update(value, now)
                    if there is None and way.there(value):
                        there = now
                        info["arrived_t"] = round(now - t0, 3)
                    why = ends(plan.until, plan.while_, row)
                    if why:
                        ended.append("%s, at point %d" % (why, n))
                        info["ended_t"] = round(now - t0, 3)
                        return False
                    why = ends(axis.until, axis.while_, row)
                    if why:   # this ramp is over; the loops outside it go on
                        ended.append("%s: %s, at point %d" % (axis.key, why, n))
                        info["ended_t"] = round(now - t0, 3)
                        return True
                    if there is not None and now - there >= leg.hold - 1e-9:
                        break
                    if there is None and axis.stall and stuck >= axis.stall:
                        switch = switch_words(inst, spec)   # a heater range too low, not a stuck instrument
                        raise _Abort("%s has not got closer to %s for %s (it reads %s%s)%s" % (
                            followed, spec.show(leg.to), _dur(stuck), spec.show_reading(value) if _num(value) else
                            repr(value),
                            "; " + switch if switch else "", "" if switch else ": the instrument may be stuck"))
                    due = max(due + axis.every, clock.now())
                    while True:   # a leg toward safe reads the run's other guards meanwhile, as a settle does
                        left = max(0.0, due - clock.now())
                        wake = poll if watch else GUARD_EVERY_S if guarding else left
                        if not lab.stops.sleep(clock, min(left, wake), stops):
                            raise _Abort(gate.stop_words())   # a stop ends the wait for the next point at once
                        if clock.now() >= due - 1e-9:
                            break
                        if watch:
                            guarded()
                        else:
                            guard()
                info["ended_t"] = round(clock.now() - t0, 3)
            return True

        guarding = self.guarding(plan)   # guarded drives on its instruments: read at every point and while it settles
        try:
            with gate.preapproved(grants, self.planned(plan), guarding):
                if gate.stop_generation != gen:   # stopped before it began: not even its setup
                    raise _Abort(gate.stop_words())
                for step in self.ordered(plan.setup):
                    began = clock.now()
                    apply(step.instr, step.param, step.value)
                    self._long_wait(plan, step, clock.now() - began, warnings)
                wrong = self.readback_problems(plan.setup, swept)
                if wrong:   # never measure at a level other than the one approved (and shown on the run's card)
                    raise _Abort("before the first point, %s, so the run would not measure at what was approved"
                                 % "; ".join(wrong))
                # the conditions it measured in: the settings at its start with the plan's setup applied
                measuring = {name: dict(values) if isinstance(values, dict) else values for name, values in start.items()}
                for step in plan.setup:
                    if isinstance(measuring.get(step.instr), dict):
                        measuring[step.instr][step.param] = step.value
                try:
                    known = self.measured_with(plan, measuring)
                except Exception:   # what the analysis would like to know never stops a run
                    known = {}
                try:
                    played = self.played(plan, measuring)
                except Exception:   # nor what its reports would like to draw
                    played = {}
                if played:
                    known["played"] = played
                try:
                    points = self.setpoints(plan, measuring)
                except Exception:   # nor what tells a held set point from a free one
                    points = {}
                if points:
                    known["setpoints"] = points
                rec.note(held=self.held(plan, measuring, start),
                         setup={"%s.%s" % (s.instr, s.param): s.value for s in plan.setup}, **known)
                fixed: Dict[str, Any] = {}   # what sets: works out from no loop: set once, kept on every point
                for c in plan.sets:
                    if not c.names:
                        try:
                            fixed[c.key] = expr.scalar(c.text, {})
                        except expr.ExprError as e:
                            raise _Abort("sets.%s: %s" % (c.key, e))
                        apply(c.instr, c.param, fixed[c.key])
                loop(0, fixed)
                late = self.readback_problems(plan.setup, swept)
                if late:   # something reset a level during the sweep: the assessment must not say all was well
                    warnings.append("at the end of the sweep %s: points may not have been measured at the approved "
                                    "level" % "; ".join(late))
                if plan.after:
                    self._emit(event="phase", run_id=rec.run_id, phase="after", eta_s=time_left(n))
                side: List[Tuple[str, str, Any]] = []   # gate-ramped drives written side by side: together

                def ending(do: Any, *args: Any) -> None:
                    """An after: step with every point taken: one whose set point isn't reached is said, the rest
                    still done, and the run is complete (a 9/9 run was "aborted", "rerun the remaining range": W056).
                    A trip or a stop still ends it."""
                    try:
                        do(*args)
                    except _Tripped:
                        raise
                    except _Abort as e:
                        if gate.stop_generation != gen:
                            raise
                        warnings.append("at the end, %s; the data are complete" % e)
                        shortfall.append(str(e))
                for step in plan.after + [None]:
                    if step is not None and ramped_by_gate(step):
                        side.append((step.instr, step.param, step.value))
                        continue
                    if side:
                        ending(together, side)
                        side = []
                    if step is not None:
                        ending(apply, step.instr, step.param, step.value)
        except _Abort as e:
            status, reason = "aborted", str(e)
            tripped = e.key if isinstance(e, _Tripped) else None
        except Stopped:   # a stop that came while an instrument was still taking a reading
            status, reason = "aborted", gate.stop_words()
        except Exception as e:
            status, reason = "aborted", "error: %s" % e
        # a stop (a person's, a watch's, an interlock's) since it began: its on_abort never moves away from safe then
        stopped = gate.stop_generation != gen
        if gaps:   # the data say where: each such point's gap_s
            warnings.append("%d reading%s failed for a moment and %s taken again (%s lost in all, marked on %s as "
                            "gap_s): %s" % (len(gaps), "s" if len(gaps) > 1 else "", "were" if len(gaps) > 1 else "was",
                                            _dur(sum(g["lost_s"] for g in gaps)),
                                            "those points" if len(gaps) > 1 else "that point", gaps[0]["error"]))
        kept_time = self._time_kept(timed, rec.rows, state) if timed is not None else None
        if kept_time and kept_time.get("said"):
            warnings.append(kept_time.pop("said"))
        cleanup: List[str] = []
        saved, told = True, False
        try:   # whatever happens on its way out, its end goes out (a record that couldn't be finished left it running)
            if status == "aborted" or shortfall:
                self._emit(event="phase", run_id=rec.run_id, phase="stopping", eta_s=None)
                cleanup = self._on_abort(plan, reason or shortfall[0], stopped, None if stopped else tripped)
            duration = clock.now() - t0
            try:
                # a run that stopped or failed only looks, its own instruments too: what ended it may hold one
                # with none of its instruments held (LabLock.aside): Bring to safe right after a Stop went to safe
                # only once this look was over, a slow instrument's exchanges one after another
                with self.files_only():
                    end_values = lab.snapshot(needed=plan.requires if status == "done" else ())
                rec.snapshot("end", end_values)
            except Exception:
                pass
            held = rec.meta.get("held") if isinstance(rec.meta.get("held"), dict) else {}
            try:   # a reading that moved while it measured was no condition held: said, never kept as held
                moved = self.drifted(plan, held, start, rec.snapshots.get("end") or {}, status != "done") \
                    if held else {}
            except Exception:
                moved = {}
            for key, how in moved.items():
                warnings.append("%s moved %s while it measured: the run was not taken at a held %s" % (
                    key, how, "field" if lab.resolve(key)[1].unit == "T" else "temperature"))
            try:   # its own readings against the lab's interlocks and watches: never "no problems found" past them
                warnings += self.breaches(rec.rows, start, rec.snapshots.get("end") or {}, reason)
            except Exception:
                pass
            meta = dict(status=status, reason=reason, points=n, planned_points=planned,
                        duration_s=round(duration, 3), cleanup=cleanup, warnings=warnings, labharness=__version__)
            if moved:
                meta.update(held={k: v for k, v in held.items() if k not in moved}, drifted=moved)
            # how it went, where a plan asked for more than a fixed grid: a ramp's legs, each stabilize, the readings
            # taken again, and the loops its until: or while: ended early
            meta.update({k: v for k, v in (("legs", legs), ("stabilized", settled), ("gaps", gaps), ("ended", ended),
                                           ("time_plan", kept_time)) if v})
            analysis = None
            points = [r for r in rec.rows if not r.get("stabilizing")]   # not the ones logged while it waited
            if status == "aborted" and points:   # what of its sweep it covered: a part of it is preliminary
                try:
                    covered = self.coverage(plan, cols, points, start)
                    if covered:
                        meta["coverage"] = covered
                except Exception:   # a convenience: the run is kept whatever happens here
                    pass
            if self.analyze and points:
                try:   # with how it measured (protocol, guards), what it knew kept the sample dark as it started (an
                    # output off, the chain's excitation at 0, a lock-in's own output at 0) and the device's
                    # measurement chain (readings in ohms)
                    # (and what it played and said it is, and the run of the same readings before it: context.py)
                    known = {k: rec.meta[k] for k in ("protocol", "guards", "guarding", "played", "analysis",
                                                      "setpoints") if k in rec.meta}
                    unlit = dark(gate, cols["axes"] + cols.get("set", []), rec.meta.get("setup"), start,
                                 rec.meta.get("chain"), [m["key"] for m in cols["measures"]])
                    if unlit:
                        known["dark"] = unlit
                    # how far the lab lets its sweep go (its next step never takes it past a watch or an interlock),
                    # and hands on the sample, which held every drive at safe
                    edges = lab_edges(gate, cols["axes"] + cols.get("set", []), rec.meta.get("setup"), start)
                    if edges:
                        known["edges"] = edges
                    scales = full_scales(lab, rec.meta.get("setup"), start, cols["measures"])   # lock-in sensitivity
                    if scales:
                        known["full_scale"] = scales
                    known.update(hands_known(lab, rec.meta.get("started")))
                    if rec.path is not None:   # of the same measurement, and work this run's readers may see
                        before = previous_run(Path(rec.path).parent, rec.run_id, cols["axes"], cols["measures"],
                                              rec.meta, plan_text(self._as_recorded(plan.source)))
                        if before:
                            known["previous"] = before
                        from .context import recent_peak   # a peak of the device's this sweep may be part of
                        peak = recent_peak(Path(rec.path).parent, rec.run_id, cols["axes"], rec.meta)
                        if peak:
                            known["recent_peak"] = peak
                        from .context import sample_material   # its sample's material, where recorded
                        material = sample_material(Path(rec.path).parent.parent, rec.meta)
                        if material:
                            known["material"] = material
                    derive = derived_readings(rec.meta.get("chain"), rec.meta.get("setup"), start, cols["measures"])
                    analysis = analyze_run(points, cols["axes"], cols["measures"], dict(meta, **known), derive=derive,
                                           readbacks=card_readbacks(lab, cols["measures"]), moved=cols.get("set"))
                    rec.set_analysis(analysis)
                except Exception as e:  # analysis is a convenience; the data are already safe on disk
                    warnings.append("automatic analysis failed: %s" % e)
            if took.reads or took.steps:   # what its readings, steps and points took: the estimates after it count them
                meta["timing"] = took.summary()
                if timing is not None and n:
                    try:
                        ran_with = self._ran_with(plan, start, {k.split(".")[0] for k in took.reads})
                        with self.files_only():
                            timing.learn(rec.run_id, took, ran_with)
                    except Exception:   # an estimate is a convenience; the run is kept whatever happens here
                        pass
            try:
                with self.files_only():   # its record finished and kept: files only, never an instrument
                    rec.finish(**meta)
            except Exception as e:   # its folder's drive went away, a full disk: said, and people hear of it
                saved = False
                warnings.append(self._unwritten(rec, e, ended=True))
            gate.log.write("run_end", by=rec.meta.get("operator") or gate.operator, run=rec.run_id, status=status,
                           reason=reason, points=n, duration_s=round(duration, 3), uuid=rec.meta.get("uuid"),
                           sha256=rec.sha256)   # by whom its run_start is: who started the queue that ran it
            self._emit(event="end", run_id=rec.run_id, status=status, done=n, total=max(plan.points, n))
            told = True
        finally:
            if not told:
                self._emit(event="end", run_id=rec.run_id, status="aborted", done=n, total=max(plan.points, n))
        if status == "done":
            msg = "run %s done: %d points, %s" % (rec.run_id, n, _dur(duration))
            if ended:
                msg += " (ended early: %s)" % "; ".join(ended[:3])
        else:
            msg = "run %s aborted after %s points: %s" % (rec.run_id, "%d/%d" % (n, planned) if planned else n, reason)
            if cleanup:
                msg += "; then " + "; ".join(cleanup)
        return RunReport(status, plan.name, msg, rec.run_id, n, duration, rec.rows,
                         str(rec.path) if rec.path and saved else None, analysis=analysis, warnings=warnings)

    def breaches(self, rows: List[Dict[str, Any]], start: Dict[str, Any], end: Dict[str, Any],
                 reason: str = "") -> List[str]:
        """breaches, for this engine's lab."""
        return breaches(self.lab, rows, start, end, reason)

    def _unwritten(self, rec: Any, e: BaseException, ended: bool = False) -> str:
        """A run's data that can't be written (its folder's drive or network share went away, a full disk), in words;
        and once a run, an alarm that stays until a person says Got it (gate.alarm: the monitor's). ended: the run had
        ended, and only its record couldn't be finished."""
        why = getattr(e, "strerror", None) or str(e) or type(e).__name__
        text = "its data could not be written to %s (%s)%s" % (rec.path, why, (
            ": what was written before stays there, and Kelvin keeps it as the run's data at its next start"
            if ended else ""))
        if not getattr(rec, "alarmed", False):
            rec.alarmed = True
            self.gate._raise_alarm("record", str(rec.path), "Run %s: %s. Is that drive or network folder there, with "
                                   "room?" % (rec.run_id, text))
        return text

    def _ran_with(self, plan: Plan, start: Dict[str, Any], names: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """These instruments' settings while the plan ran (as at its start, with its setup), kept with its readings'
        times: a reading measured at other settings (another integration time) isn't taken for one now. A setting it
        swept had no one value."""
        out: Dict[str, Dict[str, Any]] = {}
        for name in names:
            inst = self.lab.instruments.get(name)
            if inst is None:
                continue
            values = dict(start.get(name)) if isinstance(start.get(name), dict) else {}
            for step in plan.setup:
                if step.instr == name and step.param in inst.card.params:
                    try:
                        values[step.param] = inst.spec(step.param).coerce(step.value)
                    except ValueError:
                        values.pop(step.param, None)
            for axis in plan.axes:
                if getattr(axis, "instr", None) == name and axis.kind in ("instrument", "ramp"):
                    values[axis.param] = "swept"
            for key, _ in plan.swept_settings():   # what moves with a loop, and what sets: works out
                instr, _, param = key.partition(".")
                if instr == name:
                    values[param] = "swept"
            out[name] = settings_of(inst, values)
        return out

    @staticmethod
    def _time_kept(axis: Any, rows: List[Dict[str, Any]], state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """How a time series kept its clock, for its record: its period asked, the median between its points as read,
        how many came late (their readings took longer than the period) and, then, what to say of it (said)."""
        from .cards import si
        key = axis.key
        times = [r.get(key) for r in rows if not r.get("stabilizing") and isinstance(r.get(key), (int, float))]
        steps = sorted(b - a for a, b in zip(times, times[1:]) if b > a)   # within one series (a loop outside starts
        if not steps:                                                      # it again from 0)
            return None
        median = steps[len(steps) // 2]
        out: Dict[str, Any] = {"every_s": axis.every, "period_s": round(median, 6), "late": int(state.get("late") or 0)}
        if out["late"]:
            out["said"] = ("the time series could not keep its period of every %s: %d of its %d points came late, "
                           "as a point's readings took longer than that (they came every %s, the median), so %s is "
                           "when each point was read" % (si(axis.every, "s"), out["late"], len(times), si(median, "s"),
                                                         key))
        return out

    def _long_wait(self, plan: Plan, step: Step, waited: float, warnings: List[str]) -> None:
        """A set point in setup that the instrument ramps to by itself held a time series until its reading got
        there: say how long, and that nothing was measured on the way, so the agent learns to write a ramp: sweep when
        the points on the way are the measurement ("log while it cools" once recorded only at 2 K). A plan that only
        cools, then measures at the end, wanted the wait."""
        if waited < LONG_WAIT_S or not any(a.kind == "time" for a in plan.axes):
            return
        try:
            inst, spec = self.lab.resolve(step.key)
        except KeyError:
            return
        if spec.ramp != "instrument" or not spec.readback:
            return
        warnings.append("setup: %s waited %s for %s.%s to reach %s before the first point; nothing was measured on "
                        "the way (a ramp: sweep measures while it ramps)" % (
                            step.key, _dur(waited), step.instr, spec.readback, spec.show(spec.coerce(step.value))))

    def _on_abort(self, plan: Plan, reason: str = "", stopped: bool = False,
                  tripped: Optional[str] = None) -> List[str]:
        """After a stop or a failure, first every drive the plan touched goes to safe, in its card's safe order, or
        holds where the lab config's safe_actions says hold. Then the plan's own on_abort steps, which add to that
        and never replace it: a plan's on_abort that only zeroed a voltage once left the output on, and one ramped a
        magnet the lab holds. A set point the instrument ramps to by itself is set and not waited for, so a stop never
        hangs on a cool-down (gate.abort_to_safe). reason: what ended it, which its on_abort's card says first.
        The same on the real run and its rehearsal, so a card's dry run says what the run will do (Sam, round 4):
        - stopped (a person's Stop, a lab watch's, an interlock's): a step away from safe is not done, and said so;
          its rehearsal once showed the laser back on "(approved)" after the watch switched it off (W040);
        - after a failure or a trip, every step away from safe is asked on one card, the whole sequence with the state
          it ends in: declined, none of on_abort runs. One card a step once asked 5 V, then switched the output on,
          parking it at 0 V, and a decline of one left the rest to ask (F144, F149); a rehearsal says the card asks,
          never "(approved)" (W038);
        - tripped (the drive whose guard tripped): what reaches the sample goes to safe; temperature and field, and the
          switches that apply them, hold where they are (gate.holds_on_trip; the lab owner's decision, 2026-12-23): a
          gate's leakage trip switched the heater off at field (Tomás, F152)."""
        by = "abort:" + plan.name
        gate = self.gate
        keys = list(self.drive_values(plan))
        for step in plan.setup + plan.after:   # an action that drives (a waveform started) switched its output on
            action = action_of(self.lab, step.instr, step.param)
            inst = self.lab.instruments.get(step.instr)
            if action is not None and action.drives and inst is not None:
                keys += ["%s.%s" % (inst.name, p.name) for p in inst.card.drives
                         if p.enables and "%s.%s" % (inst.name, p.name) not in keys]
        held = [k for k in keys if gate.holds_on_trip(k, tripped)] if tripped else []
        out = [r.message for r in gate.abort_to_safe([k for k in keys if k not in held], by)]
        if held:
            out += gate.hold_after_trip(held, by)
        why = str(reason or "").split("; ")[0][:200]
        away: List[Step] = []   # its steps that move away from safe from where the clean-up left them
        for step in plan.on_abort or []:
            if action_of(self.lab, step.instr, step.param) is None and \
                    self.lab.config.safe_actions.get(step.key) != "hold" and self._goes_up(step):
                away.append(step)
        grants: Dict[str, Allowed] = {}
        said = ""
        past = []   # a guard past its limit already: its first step would trip, as a single change's is refused
        for s in away if not stopped else []:
            try:
                inst, spec = self.lab.resolve(s.key)
                why_not = gate._guard_past(inst, spec, target=spec.coerce(s.value))
            except Exception:
                why_not = None
            if why_not and why_not not in past:
                past.append(why_not)
        if away and stopped:   # never after a stop: not asked, not done, and said so, naming whose Stop as a card it
            # declines does (gate.declined_by: "the Stop Ada (portal) pressed", where the runtime that made it kept it)
            whose = gate.declined_by() if getattr(gate, "stopped_by", (-1, ""))[0] == gate.stop_generation and \
                not gate.stop_reason else gate.stop_words()
            out.append("its on_abort's %s not done: after a stop (%s) on_abort never moves anything away from safe" % (
                ", ".join("%s %s" % (s.key, self.lab.resolve(s.key)[1].show(s.value)) for s in away), whose))
            stopped = True
        elif past:   # refused, as the same change alone is: nothing of it goes up
            out.append("its on_abort's %s not done: %s" % (
                ", ".join("%s %s" % (s.key, self.lab.resolve(s.key)[1].show(s.value)) for s in away), "; ".join(past)))
            stopped = True   # its steps away from safe are skipped below, the rest run
        elif away:
            # its steps toward safe need no yes: they run whatever the card's answer (a decline once cancelled a
            # laser's switch-off along with the 3 V the card asked for)
            either = [s for s in plan.on_abort or [] if s not in away and action_of(self.lab, s.instr, s.param) is None
                      and self.lab.config.safe_actions.get(s.key) != "hold"]
            asked = self._ask_on_abort(plan, why, away, either, tripped)
            if asked is None:
                out.append("declined: nothing its on_abort card asked for ran (%s); those drives stay at safe" % (
                    ", ".join("%s %s" % (s.key, self.lab.resolve(s.key)[1].show(s.value)) for s in away)))
                stopped = True   # its steps away from safe are skipped below, those toward safe run
            else:
                said = asked
                for s in away:
                    spec = self.lab.resolve(s.key)[1]
                    grants[s.key] = Allowed.of(spec, [v for t in away if t.key == s.key
                                                      for v in [spec.coerce(t.value)]])
        # a card a step still asks for says why first: after a trip they once read as ordinary requests
        with gate.preapproved(grants, said=said) if grants else _nothing(), gate.asking_for(
                "After plan %s stopped, its on_abort asks" % plan.name,
                "After plan %s stopped%s, its on_abort (going to safe is done) asks for:" % (
                    plan.name, " (%s)" % why if why else "")):
            for step in plan.on_abort or []:
                if action_of(self.lab, step.instr, step.param) is not None:   # one that doesn't drive (validate)
                    if getattr(self.lab.instruments.get(step.instr), "simulated", True):
                        continue   # a twin has nothing to stop
                    try:   # the clean-up goes on whatever this instrument answers
                        out.append(gate.act(step.instr, step.param, in_plan=True).message)
                    except Exception as e:
                        out.append("%s: %s" % (step.key, str(e).splitlines()[0][:160] if str(e) else type(e).__name__))
                    continue
                if self.lab.config.safe_actions.get(step.key) == "hold":
                    out.append("%s stays held: the lab config holds it on a stop (on_abort asked for %s)"
                               % (step.key, self.lab.resolve(step.key)[1].show(step.value)))
                    continue
                if stopped and step in away:
                    continue
                try:   # the clean-up goes on whatever this step meets
                    r = gate._set(step.instr, step.param, step.value, False, by, record_undo=False)
                except Exception as e:
                    out.append("%s: %s" % (step.key, str(e).splitlines()[0][:160] if str(e) else type(e).__name__))
                    continue
                if r.action != "no-change":
                    out.append(r.message)
        return out

    def _goes_up(self, step: Step) -> bool:
        """Whether an on_abort step moves its drive away from safe from where it is now (after the clean-up): not
        toward safe, not to where it is; a rate that would keep the drive it paces from getting back counts too."""
        try:
            inst, spec = self.lab.resolve(step.key)
            target = spec.coerce(step.value)
            current = self.gate._current(inst, spec)
        except Exception:
            return True   # unknown: asked, never taken for a move toward safe
        if not spec.is_drive:
            return False
        if self.gate._freezes(inst, spec, target):
            return True
        if current is not None and (_same(spec, current, target) or _toward_safe(spec, current, target)):
            return False
        return spec.distance(target) > 0 or current is None

    def _ask_on_abort(self, plan: Plan, why: str, away: List[Step], either: Iterable[Step] = (),
                      tripped: Optional[str] = None) -> Optional[str]:
        """One card for a stopped plan's whole on_abort: each step away from safe in order, what it moves and sets
        off, and the state it leaves. Auto mode answers it where it covers every step (as a plan's on_abort is judged
        on its card); a rehearsal's says what the real card asks. either: its steps toward safe, which run whatever
        the answer, said so. What approves it, in words for each step's result ("on_abort's card"), or None when
        declined. tripped: the drive whose guard's trip ended it: then a person answers, never auto mode, as after a
        Stop nothing goes up unasked (auto mode switched the lock-in's 200 mV on seconds after a breakdown-like trip
        of the gate on the same device: Sam, F201, Q145)."""
        gate = self.gate
        toward = ", ".join("%s %s" % (s.key, self.lab.resolve(s.key)[1].show(s.value)) for s in either)
        lines = ["After plan %s stopped%s, its on_abort (going to safe is done) asks for this whole sequence on one "
                 "yes; declined, none of it runs and its drives stay at safe%s:" % (
                     plan.name, " (%s)" % why if why else "",
                     " (its steps toward safe, %s, run either way)" % toward if toward else "")]
        alarmed = set()
        end: Dict[str, Any] = {}
        sets_off: List[str] = []   # a step that sets something off or goes back past a trip: a person's, as alone
        # each step as the sequence leaves the one before (an output puts its level back; its level then reaches)
        with gate.preapproved({}), gate.as_left(end):
            for k, s in enumerate(away, 1):
                inst, spec = self.lab.resolve(s.key)
                target = spec.coerce(s.value)
                opened = gate.alarm_open(inst, spec) if inst.name not in alarmed else None
                if opened:
                    alarmed.add(inst.name)
                try:   # its lines as the same change alone's card has them (gate._change_lines): the card once
                    # dropped a guard and a lab watch a set point sets off (review of 0.3.63)
                    current = end.get(s.key, gate._current(inst, spec))
                    off = gate._sets_off(inst, spec, target, on=list(end))
                    unsure = gate.unsure(inst)
                    bits = gate._change_lines(inst, spec, current, target, off, opened, gate._outside_envelope(
                        inst, spec, s.key, unsure or opened, target=target)) + (
                        ["Kelvin isn't sure about %s: %s" % (inst.name, unsure)] if unsure else [])
                    if off[3] or off[4]:
                        sets_off.append(s.key)
                except Exception as e:
                    bits = ["%s → %s (%s)" % (s.key, spec.show(target), str(e).splitlines()[0][:120] if str(e) else e)]
                    bits += [opened] if opened else []
                    sets_off.append(s.key)
                lines.append("%d. %s" % (k, "; ".join(bits)))
                end[s.key] = target
                if spec.is_drive and gate._asked is not None:
                    gate._asked[s.key] = target
        lines.append("It leaves %s, away from safe, until a person brings them back" % ", ".join(
            "%s %s" % (k, self.lab.resolve(k)[1].show(v)) for k, v in end.items()))
        request = ApprovalRequest("After plan %s stopped, its on_abort asks: run its whole sequence?" % plan.name,
                                  lines)
        if isinstance(gate.approver, SimulationApprover):   # a rehearsal: the real run asks a person this card
            gate.approver.requests.append(request)
            return "if a person approves its on_abort card"
        ok, said = False, []
        if gate.auto and not gate.stopped_since_work() and tripped:
            request.items.append("Auto mode does not cover this: it follows %s's guard trip, after which a person "
                                 "looks at the device before anything goes up again" % tripped)
        elif gate.auto and not gate.stopped_since_work() and sets_off:
            request.items.append("Auto mode does not cover this: %s sets off what is listed above, which a person "
                                 "approves" % ", ".join(sets_off))
        elif gate.auto and not gate.stopped_since_work():
            ranges = {}
            for s in away:
                spec = self.lab.resolve(s.key)[1]
                ranges.setdefault(s.key, []).append(spec.coerce(s.value))
            ok, said = gate.auto_drives({k: Allowed.of(self.lab.resolve(k)[1], vs) for k, vs in ranges.items()})
            if not ok:
                request.items.append("Auto mode does not cover this: " + words.reasons(said))
        if ok:
            gate.auto_approve(request, said)
            return "on_abort's card, auto-approved"
        return "on_abort's card, approved" if gate.ask(request) else None
