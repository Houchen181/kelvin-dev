"""What a run will do, for its approval card: every drive and setting it changes (from what, to what, and how fast,
as the instrument reports it), how long it takes, and where it leaves the lab when it ends.

Field tests found cards that hid what mattered: no ramp rate or duration, a cryostat cooling left off because it was
"toward safe", an output a queue never switched on, an output switched on into current mode, and nothing about what
stayed on at the end. A forecast walks a plan (or a queue) the way the run engine does it, setup in the engine's order,
the sweep, then the after steps, reading instruments but never sending them anything, so the person sees the whole run
before saying yes. Its duration counts ramps, settling and waits; what it can't count (a rate the instrument doesn't
tell, a stabilize that may wait longer, readings that take their own time, a reading taken again after a fault) the
card says, and so does what may end the run sooner (until: and while:), which makes its time the most it takes.

Its time counts what this lab takes (timing.py), the same as a dry run does: each point's readings, as this lab's
runs measured them at the settings the run uses (else as the instrument's twin takes them: a counter's integration, a
VNA's sweep), and what recording a point takes; each step of a ramp beyond its dwell (the guard readings, the checks),
and a set that isn't ramped. Cards said "81 points, ~8 s" for 3.6 min, and ~29 s for a queue its dry run took ~6.8 min.

A ramp: sweep (plans.py) is walked as the engine runs it: each leg sets its rate (when it gives one) and its target
without waiting, then measures every `every` seconds until the reading gets there, and hold: seconds more. A leg takes
|Δ|/rate + hold, at the leg's rate, else the rate as the run has set it by then, else as the instrument reads now; it
records about duration/every points, and the plan's estimate of its points (Axis.estimate) is the forecast's."""
from __future__ import annotations

import dataclasses
import itertools
import math
import operator
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .gate import _dur, _same, _unreachable
from .timing import away as away_from_safe, modeled_reads_s, steps as timing_steps

STATES_MAX = 4096   # the most distinct setting states a sweep's readings are timed at, each once (point_reads)

# what a plan step that names one of the card's actions says: run it, once (a waveform started, a stage homed)
RUN_WORDS = {"run", "start", "do", "go", "yes", "on", "true", "1"}
# the parts of a plan this walk knows; another (a newer kind of step or condition) is shown with its time unknown
PLAN_KEYS = {"plan", "description", "device", "requires", "preconditions", "setup", "sweep", "repeat", "time", "settle",
             "measure", "after", "on_abort", "trigger", "until", "while", "retry", "sets",
             "analysis"}   # (what the run is, for its analysis: no time of its own)
# words in a setting's name or label that say it decides how an output applies its levels
_MODE_WORDS = ("function", "func", "mode", "wave", "shape", "source", "polarity")


def runs(value: Any) -> bool:
    """A plan step's value that runs an action: run (or yes, on, true)."""
    return value is True or (not isinstance(value, bool) and str(value).strip().lower() in RUN_WORDS)


def action_of(lab: Any, instr: str, name: str) -> Any:
    """The card's action a plan step names (instr.action, not a parameter), or None."""
    inst = getattr(lab, "instruments", {}).get(instr)
    if inst is None or name in inst.card.params:
        return None
    return inst.card.actions.get(name)


def _and(words: List[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def floats(spec: Any, values: List[Any]) -> Optional[List[float]]:
    """A sweep's values as a setting in floats takes them (spec.coerce gives each the same), at once, when every one is
    a plain finite number; None otherwise."""
    try:
        if spec.type == "float" and set(map(type, values)) <= {float, int} and all(map(math.isfinite, values)):
            return list(map(float, values))
    except OverflowError:   # an integer no float holds: coerce says so
        pass
    return None


def coerced(spec: Any, values: List[Any]) -> List[Any]:
    """A sweep's values as the parameter takes them (spec.coerce, each): at once for numbers of a setting in floats."""
    out = floats(spec, values)
    return out if out is not None else [spec.coerce(v) for v in values]


def _read(gate: Any, inst: Any, spec: Any) -> Any:
    """As the gate sees it now; None when it can't be read (unknown)."""
    try:
        return gate._current(inst, spec)
    except Exception:
        return None


def read_now(gate: Any, key: str) -> Any:
    """instr.param as the gate sees it now; None when it can't be read."""
    try:
        return _read(gate, *gate.lab.resolve(key))
    except KeyError:
        return None


def rate_setting(inst: Any, spec: Any) -> Optional[Tuple[Any, float]]:
    """The setting that says how fast the instrument moves this set point by itself, and its time unit in seconds:
    the card's rate_param, else a readable setting in the set point's own unit per second or per minute (a PPMS's
    T_rate in K/min for T_set). None when the card has none, or several that could be it."""
    params = inst.card.params
    if spec.rate_param:
        rspec = params.get(spec.rate_param)
        return (rspec, 60.0 if spec.rate_per == "min" else 1.0) if rspec is not None else None
    if not spec.unit:
        return None
    found = [p for p in params.values() if p is not spec and p.numeric and p.get_cmd is not None
             and p.unit in (spec.unit + "/s", spec.unit + "/min")]
    if len(found) > 1:   # T_rate for T_set, over another setting in K/min: the one that shares its name
        stem = spec.name.split("_")[0].lower()
        found = [p for p in found if p.name.lower().startswith(stem)]
    if len(found) != 1:
        return None
    return found[0], 60.0 if found[0].unit.endswith("/min") else 1.0


def rate_parts(gate: Any, inst: Any, spec: Any, value: Any = None, source: str = "") -> Tuple[Optional[float], str, str]:
    """rate_words in pieces: (units per second, None when Kelvin can't tell; the rate as shown, "20 K/min"; where it
    comes from, or why it can't be told)."""
    found = rate_setting(inst, spec)
    if found is None:
        return None, "", "its card gives no rate Kelvin can read"
    rspec, per = found
    rkey = "%s.%s" % (inst.name, rspec.name)
    if value is None and not source:
        value, source = _read(gate, inst, rspec), "%s, read now" % rkey
    if not _number(value) or value <= 0:
        return None, "", "%s reads %s" % (rkey, rspec.show(value))
    return value / per, rspec.show(value), source


def rate_words(gate: Any, inst: Any, spec: Any, value: Any = None, source: str = "") -> Tuple[Optional[float], str]:
    """How fast the instrument moves a set point by itself, in units per second (None: Kelvin can't tell), and in
    words for a card: "at 20 K/min (ppms.T_rate, read now)". value, source: the rate as a run sets it, and who does."""
    per_s, shown, source = rate_parts(gate, inst, spec, value, source)
    if per_s is None:
        return None, "at its own rate (%s)" % source
    return per_s, "at %s (%s)" % (shown, source)


def mode_settings(inst: Any) -> List[Any]:
    """The settings that decide what an instrument's output applies (its source function, a waveform, a modulation
    source): the readable choices on its card, settings or drives (a source function a card switches is a drive), the
    likeliest first, at most four."""
    choices = [p for p in inst.card.params.values() if p.type == "enum" and p.get_cmd is not None]
    choices.sort(key=lambda p: not any(w in (p.name + " " + p.label).lower() for w in _MODE_WORDS))
    return choices[:4]


def mode_words(inst: Any, value_of: Callable[[str], Any], set_by: Set[str] = frozenset(), who: str = "") -> str:
    """How the instrument is set to apply its output, for a card that switches it on: "gate: source function current"
    (an output once went on into current mode with nothing on its card to say so)."""
    bits = []
    for p in mode_settings(inst):
        key = "%s.%s" % (inst.name, p.name)
        value = value_of(key)
        if value is not None:
            bits.append("%s %s%s" % (p.label.lower() if p.label else p.name, p.show(value),
                                     " (%s sets it)" % who if key in set_by else ""))
    return "%s: %s" % (inst.name, ", ".join(bits)) if bits else ""


def applies(inst: Any, spec: Any, value_of: Callable[[str], Any], set_by: Set[str] = frozenset()) -> str:
    """For a switch going on, what it applies to the sample: the levels it enables, which the gate sets to their safe
    values first unless the run sets them (a plan puts its own back), and the other drives that apply while it is on
    (a compliance), as they are now."""
    bits = []
    for d in [inst.spec(n) for n in spec.enables] + [p for p in inst.card.drives
                                                     if p.applies_when == spec.name and p.name not in spec.enables]:
        key = "%s.%s" % (inst.name, d.name)
        if key in set_by and d.name in spec.enables:   # parked at safe as the switch goes on, whatever it was: a
            # newcomer read "it applies smu.V" beside "smu.V: now 2 V" as 2 V the moment the output went on; "at 0 V
            # first (its safe value, then as its own line says)" read as a riddle (Mei, F111)
            bits.append("%s (%s, its safe value, as %s.%s goes on, then as its own line says)" % (
                key, d.show(d.safe), inst.name, spec.name))
        elif key in set_by:   # its own line says what the run sets it to: said so, never a bare key left dangling at
            bits.append("%s (as its own line says)" % key)   # the end of the line (Mei, F069)
        elif d.name in spec.enables:
            bits.append("%s at %s (its safe value, set first)" % (key, d.show(d.safe)))
        else:
            now = value_of(key)
            bits.append("%s at %s (as it is now)" % (key, d.show(now)) if now is not None else key)
    return "it applies " + _and(bits) if bits else ""


@dataclass
class Change:
    """One drive or setting a run changes."""
    key: str
    start: Any                                         # before the run (None: unknown)
    values: List[Any] = field(default_factory=list)    # every value the run sets it to, in order (Forecast.uses)
    seconds: float = 0.0                               # time spent moving it (a ramp, the instrument's own move)
    untimed: bool = False                              # it moves at a rate Kelvin can't read: not in the duration


class Forecast:
    """A run walked through before it starts, for its approval card. Forecast(engine).plan(plan) for a plan; for a
    queue (who="the queue") plan() and step() in turn, each starting where the one before leaves the lab."""

    def __init__(self, engine: Any, who: str = "the plan"):
        self.engine, self.gate, self.lab, self.who = engine, engine.gate, engine.lab, who
        self.before: Dict[str, Any] = {}        # each key as it is now, read once
        self.now: Dict[str, Any] = {}           # each key as the run leaves it so far
        self.changes: Dict[str, Change] = {}    # what the run changes
        self.uses: Dict[str, List[Any]] = {}    # every value the run sets each key to
        self.order: List[str] = []              # the keys as the run's text names them, in order
        self.set_by: Set[str] = set()           # every key the run sets (a rate it sets is its own, not read now)
        self.seconds = 0.0
        self.waits: List[str] = []              # stabilize waits: counted at their least, may take longer
        self.slow_reads: List[str] = []         # readings that take their own time (traces, frames, acquisitions)
        self.retries: List[str] = []            # readings a plan takes again after a fault (retry:): time unknown
        self.sooner: List[str] = []             # what may end a loop or the run early (until:, while:)
        self.actions: List[Tuple[str, str, str]] = []   # (setup or after, instrument, action), run once
        self.unknown: List[str] = []            # parts of the run the walk doesn't know: shown, their time unknown
        self.asked: List[str] = []              # the card's lines a person approves (gate.plan_approval sets them)
        self._asked: Dict[str, Any] = {}        # the levels the plan being walked has set (a switch puts them back)
        self._untimed: Dict[str, None] = {}     # keys moved at a rate Kelvin can't tell, in order: not in the time
        self._on_stop: Dict[str, List[Any]] = {}   # the settings plans' on_abort make after a stop (a queue covers them)
        # the drives plans' on_abort set away from safe after a failure or a guard trip (never after a Stop), and each
        # plan's in words: a line of their own on the card, never folded into the run's ranges
        self.aborts: Dict[str, List[Any]] = {}
        self._abort_words: List[Tuple[str, List[str], List[str]]] = []   # (plan, away from safe, held by the lab)
        # each drive the walk sets, as the first plan (or step) that sets it does: (that plan's name, what its setup
        # sets it to, the values its one loop takes its points at), None when not such a sweep. Where a lab watch
        # stops the run is counted in those points (gate.trips): an R(T) card counted its setup's and after's values
        # with them ("value 3 of 23" for its 2nd point of 21), and a queue's every item's
        self.points: Dict[str, Optional[Tuple[str, List[Any], List[Any]]]] = {}
        # each drive the walk sets: the instruments of the plans (and steps) that set it, which a lab watch with
        # stop_run: uses goes by (runstops.watch_stops), as the run's own check does (plan.requires). run_plan's card
        # once judged it by those, validate_plan's and the queue's by the keys set, so one plan "stops the run" on
        # one card and "raises an alarm" on the others (review of 0.3.63)
        self.used: Dict[str, Set[str]] = {}
        # the drives whose interlock fails now but a plan's own setup makes hold before they move, each with what does
        # it (engine.setup_fixes): every card judges a plan on its own sequence, not run_plan's alone (Tomás, F151)
        self.fixed: Dict[str, str] = {}
        # each drive's values while the plans measure (their setup and sweeps, not their after:): what a guard's or an
        # interlock's line says of a drive during the run, never where it stands before it (Sam, W034: "fails while
        # laser.power is 30 mW" of a plan whose setup sets 20 mW)
        self.during: Dict[str, List[Any]] = {}
        self.derived: Dict[str, str] = {}       # a setting sets: works out, with its variables' ranges in words
        self.stops: List[str] = []              # what its foresight says ends it early (gate.plan_approval sets them)
        self._rates: Dict[str, List[Tuple[str, str]]] = {}   # each instrument-ramped key's rates: (shown, from where)
        self._name = "the plan"                 # the plan being walked
        # how long readings and steps take in this lab (timing.py): a twin's lab is paced at the real lab's
        self.timing = getattr(self.lab, "timing", None) or getattr(self.lab, "pace", None)
        self._step_times: Dict[Tuple[str, bool], float] = {}   # timing's, read once a walk: a sweep has many steps
        self._point_cache: Dict[Any, Tuple[float, Dict[str, float]]] = {}   # point_reads', by instrument and state
        # (when, lab seconds, whether it ended by itself) of a dry run of this very work, which times it instead (by_dry)
        self.dry: Optional[Tuple[str, float, bool]] = None

    # ------------------------------------------------------------------ the walk

    def value(self, key: str) -> Any:
        if key not in self.now:
            self.before[key] = self.now[key] = read_now(self.gate, key)
        return self.now[key]

    def start(self, key: str) -> Any:
        """The key's value before the run, as this forecast read it."""
        if key not in self.before:
            self.value(key)
        return self.before[key]

    def rate(self, inst: Any, spec: Any) -> Tuple[Optional[float], str]:
        """rate_words, with the rate as the run has set it by now, else as read from the instrument."""
        per_s, shown, source = self._rate_parts(inst, spec)
        return (per_s, "at %s (%s)" % (shown, source)) if per_s is not None else (None, "at its own rate (%s)" % source)

    def _rate_parts(self, inst: Any, spec: Any) -> Tuple[Optional[float], str, str]:
        found = rate_setting(inst, spec)
        if found is None:
            return rate_parts(self.gate, inst, spec)
        rkey = "%s.%s" % (inst.name, found[0].name)
        source = "%s sets %s" % (self.who, rkey) if rkey in self.set_by else "%s, read now" % rkey
        return rate_parts(self.gate, inst, spec, self.value(rkey), source)

    def travel(self, inst: Any, spec: Any, a: Any, b: Any) -> Tuple[float, bool]:
        """Seconds to move a drive or setting from a to b as the gate does (ramped at the lab's rate, or followed while
        the instrument moves it at its own), and whether Kelvin could count them, with what each step takes in this
        lab beyond its dwell (a power ramp took 9 times its |change|/rate, a guard read at each step). 0 for a switch
        or a choice."""
        if not spec.numeric or b is None or (a is not None and _same(spec, a, b)):
            return 0.0, True
        if spec.ramp == "gate":
            n, dwell = timing_steps(inst, spec, a, b)
            return dwell + n * self._step_s(inst, spec, a, b), True
        if spec.ramp == "instrument":
            rate, shown, source = self._rate_parts(inst, spec)
            if rate and a is not None:
                moves = self._rates.setdefault("%s.%s" % (inst.name, spec.name), [])
                if (shown, source) not in moves:   # the rates it moves at, in order, for its line on the card
                    moves.append((shown, source))
                return abs(b - a) / rate, True
            return 0.0, False
        return timing_steps(inst, spec, a, b)[0] * self._step_s(inst, spec, a, b), True

    def _step_s(self, inst: Any, spec: Any, a: Any, b: Any) -> float:
        """What a step from a toward b takes in this lab beyond its dwell (away from safe, its guard readings too)."""
        return self._step_way(inst, spec, away_from_safe(spec, a, b))

    def _step_way(self, inst: Any, spec: Any, away: bool) -> float:
        key = ("%s.%s" % (inst.name, spec.name), away)
        if key not in self._step_times:
            took = self.timing.step_s(*key) if self.timing is not None else 0.0
            if not took and away:   # no run measured it yet: its guard readings at the run's settings (10 PLC on a
                # leakage guard made each ramp step away from safe ~1 s: a card said ~2.4 min for 5.0 min, Ravi W069)
                took = sum(self.read_s(g.key) or 0.0 for g in inst.guards(spec.name))
            self._step_times[key] = took
        return self._step_times[key]

    def _travels(self, inst: Any, spec: Any, values: List[Any]) -> Tuple[float, bool]:
        """travel() of each step of a sweep, from each value to the next, added up, and whether Kelvin could count them
        all: worked out at once (a million-point sweep was walked step by step for 27 s), from the steps' sizes and
        which way they go, as travel() takes each; step by step where a step may be one that changes nothing."""
        if len(values) < 2:
            return 0.0, True
        head, tail = values[:-1], values[1:]
        sizes = list(map(abs, map(operator.sub, tail, head)))
        top = max(map(abs, (min(values), max(values))))
        if min(sizes) <= max(1e-9 * top, 1e-15) * (1 + 1e-9):   # _same: a step that changes nothing takes nothing
            steps = [self.travel(inst, spec, a, b) for a, b in zip(head, tail)]
            return sum(s for s, _ in steps), all(ok for _, ok in steps)
        away = 0   # the steps away from safe (their guards read), through it too, the others toward it (timing.away)
        if spec.is_drive and _number(spec.safe):
            off = list(map(operator.sub, values, itertools.repeat(spec.safe)))
            away = sum(1 for x, y in zip(off[:-1], off[1:]) if abs(y) > abs(x) or x * y < 0)
        each = away * self._step_way(inst, spec, True) + (len(sizes) - away) * self._step_way(inst, spec, False)
        if spec.ramp == "instrument":   # followed while it moves at its own rate: |Δ|/rate, when Kelvin can tell it
            self.travel(inst, spec, values[0], values[1])   # the rate it moves at, for the card's line, as each step
            rate = self._rate_parts(inst, spec)[0]
            return (math.fsum(sizes) / rate, True) if rate else (0.0, False)
        if spec.ramp != "gate":   # one set a step
            return each, True
        rate = inst.rate(spec.name)
        if not rate or rate <= 0:
            return each, True
        step = spec.ramp_step or rate * 0.2
        least, most = (max(1, int(math.ceil(s / step - 1e-9))) for s in (min(sizes), max(sizes)))
        if least != most:   # some steps take a ramp step more than others: each counted
            steps = [self.travel(inst, spec, a, b) for a, b in zip(head, tail)]
            return sum(s for s, _ in steps), all(ok for _, ok in steps)
        return math.fsum(sizes) / rate + least * each, True

    def read_s(self, key: str) -> Optional[float]:
        """Seconds one reading of key (instr.param, or a card's action at each point) takes: as this lab's runs took it
        at the settings the run has by then, else as its instrument's twin takes it with them; None when neither
        tells."""
        return self.point_reads([key])[1].get(key)

    def timed(self, keys: List[str], at: Optional[Dict[str, Dict[str, Any]]] = None) -> Set[str]:
        """Which of a point's readings point_reads counts (measured, or on a twin with the others of its instrument)."""
        out: Set[str] = set()
        self.point_reads(keys, at, out)
        return out

    def _setting(self, inst: Any, param: str, at: Optional[Dict[str, Any]] = None) -> Any:
        """A setting of the instrument as a point of the run has it: the point's own (at: what its loops set there),
        else as the run has set it by then, else as Kelvin last knew it."""
        k = "%s.%s" % (inst.name, param)
        if at is not None and param in at:
            return at[param]
        return self.now[k] if k in self.set_by else inst._last.get(param)

    def point_reads(self, keys: List[str], at: Optional[Dict[str, Dict[str, Any]]] = None,
                    timed: Optional[Set[str]] = None) -> Tuple[float, Dict[str, float]]:
        """What one point's readings cost, the one rule every estimate uses (a card, validate_plan, a queue's card, the
        time left): its readings grouped by instrument, each instrument's timed together at the settings the point has
        (at: {instr: {param: value}} its loops set there, beyond the run's own by then), as this lab's runs took
        every one of them at those settings, else as one twin of the instrument takes them in turn (one acquisition
        serves a counter's signal, reference and contrast: a T1 card said ~40.2 min for 13.6 min, Erik, W017; a VNA's
        swept ifbw was timed at its last value, ~26 s for 1.7 min, Aisha, F315). (the point's seconds, each key's own
        where it is known alone); timed: gets the keys counted."""
        total, each = 0.0, {}
        groups: Dict[str, List[str]] = {}
        for key in keys:
            groups.setdefault(key.partition(".")[0], []).append(key)
        for instr, its in groups.items():
            inst = self.lab.instruments.get(instr)
            if inst is None:
                continue
            own = (at or {}).get(instr)
            state_key = (instr, tuple(its), tuple(sorted((own or {}).items(), key=lambda kv: kv[0])),
                         tuple(sorted(((k, str(self.now[k])) for k in self.set_by if k.split(".", 1)[0] == instr))))
            if state_key not in self._point_cache:   # a sweep's points share few states: each timed once
                self._point_cache[state_key] = self._instrument_reads(inst, its, own)
            seconds, known, counted = self._point_cache[state_key]
            total += seconds
            each.update(known)
            if timed is not None:
                timed.update(counted)
        return total, each

    def _instrument_reads(self, inst: Any, keys: List[str], at: Optional[Dict[str, Any]]
                          ) -> Tuple[float, Dict[str, float], Set[str]]:
        """point_reads for one instrument's keys: (seconds, each key's own where known alone, the keys counted)."""
        measured: Dict[str, Optional[float]] = {}
        if self.timing is not None:
            for key in keys:
                measured[key] = self.timing.read_s(key, lambda p: self._setting(inst, p, at))
        params = [k for k in keys if k.partition(".")[2] in inst.card.params]
        if params and any(measured.get(k) is None for k in params):
            state = dict(getattr(inst.backend, "state", None) or inst._last)
            state.update({k.split(".", 1)[1]: self.now[k] for k in self.set_by if k.split(".", 1)[0] == inst.name})
            state.update(at or {})
            together = modeled_reads_s(inst, [k.partition(".")[2] for k in params], state)
            if together is not None:   # the twin times them all, together: none counted twice
                rest = [k for k in keys if k not in params]
                known = {k: float(measured[k] or 0.0) for k in rest if measured.get(k) is not None}
                if len(params) == 1:
                    known[params[0]] = together
                return together + sum(known.get(k, 0.0) for k in rest), known, set(params) | set(known)
        known = {k: float(s) for k, s in measured.items() if s is not None}
        return sum(known.values()), known, set(known)

    def _note(self, key: str) -> None:
        if key not in self.order:
            self.order.append(key)

    def _record(self, inst: Any, spec: Any, value: Any, seconds: float = 0.0, timed: bool = True) -> None:
        key = "%s.%s" % (inst.name, spec.name)
        start = self.start(key)
        self.set_by.add(key)
        if not timed:   # its time isn't in the duration, even when the set changes nothing Kelvin can see
            self._untimed[key] = None
        used = self.uses.setdefault(key, [])   # every value it is set to, the first one that changes nothing too
        used.append(value)
        change = self.changes.get(key)
        if change is None and start is not None and _same(spec, start, value) and not seconds:
            self.now[key] = value   # set to what it already is: no change
            return
        if change is None:
            change = self.changes[key] = Change(key, start, used)
        change.seconds += seconds
        change.untimed = change.untimed or not timed
        self.now[key] = value

    def _record_all(self, inst: Any, spec: Any, values: List[Any], seconds: float, timed: bool) -> None:
        """_record of each of a sweep's values in turn, the first with the seconds: at once."""
        key = "%s.%s" % (inst.name, spec.name)
        start = self.start(key)
        self.set_by.add(key)
        if not timed:
            self._untimed[key] = None
        used = self.uses.setdefault(key, [])
        used.extend(values)
        change = self.changes.get(key)
        if change is None and not seconds and start is not None:   # set to what it already is: no change, so far
            if all(_same(spec, start, v) for v in values):
                self.now[key] = values[-1]
                return
        if change is None:
            change = self.changes[key] = Change(key, start, used)
        change.seconds += seconds
        change.untimed = change.untimed or not timed
        self.now[key] = values[-1]

    def _moves_from(self, inst: Any, spec: Any, current: Any) -> Any:
        """Where a set point the instrument moves to by itself starts its first move in the run: its reading, when
        that isn't on it yet (a field set to 0 T still at 380 mT after Bring to safe was timed from 0 T: ~2.1 min for
        a 20 mT move, Sam, F200); later moves start where the run left it."""
        key = "%s.%s" % (inst.name, spec.name)
        if key in self.set_by or spec.ramp != "instrument" or not spec.readback or not spec.numeric:
            return current
        rspec = inst.card.params.get(spec.readback)
        if rspec is None or (rspec.unit and spec.unit and rspec.unit != spec.unit):
            return current
        try:
            there = self.gate.lagging_reading(inst, spec, current)
        except Exception:
            there = None
        return there if _number(there) else current

    def _set(self, inst: Any, spec: Any, target: Any) -> float:
        """One change as the gate makes it (SafetyGate._set, _move, _reapply): a switch going on parks its levels at
        safe and puts back the ones the plan set; going off, it brings them down first. The seconds it takes."""
        key = "%s.%s" % (inst.name, spec.name)
        current = self.value(key)
        seconds = 0.0
        if spec.is_drive and spec.enables and not (current is not None and _same(spec, current, target)):
            on = spec.distance(target) > 0
            for name in spec.enables:
                dep = inst.spec(name)
                dkey = "%s.%s" % (inst.name, name)
                now = self.value(dkey)
                level = self._asked.get(dkey)
                if on and level is not None and dep.distance(level) > 0:   # parked, then put back
                    t, timed = self.travel(inst, dep, dep.safe, level)
                    self._record(inst, dep, level, t, timed)
                    seconds += t
                elif on and (now is None or dep.distance(now) > 0):         # parked at safe
                    self._record(inst, dep, dep.safe)
                elif not on and now is not None and dep.distance(now) > 0:  # brought down first
                    t, timed = self.travel(inst, dep, now, dep.safe)
                    self._record(inst, dep, dep.safe, t, timed)
                    seconds += t
        t, timed = self.travel(inst, spec, self._moves_from(inst, spec, current), target)
        self._record(inst, spec, target, t, timed)
        if spec.is_drive:
            self._asked[key] = target
        return seconds + t

    def _step(self, instr: str, param: str, value: Any, where: str) -> None:
        if action_of(self.lab, instr, param) is not None:
            self.actions.append((where, instr, param))
            return
        try:
            inst, spec = self.lab.resolve("%s.%s" % (instr, param))
            target = spec.coerce(value)
        except (KeyError, ValueError):
            return
        self.seconds += self._set(inst, spec, target)

    def plan(self, plan: Any) -> "Forecast":
        """A plan as the engine runs it: its setup (switches before the levels they apply), its sweep, its after
        steps. Readings that take their own time are noted, not counted. A part of the plan this walk doesn't know (a
        newer kind of step or condition) never stops the card: it is shown, and its time is unknown."""
        self._asked = {}
        self._periods: Optional[Tuple[int, float]] = None
        self._name = getattr(plan, "name", "") or "the plan"
        try:
            self._points(plan)
        except Exception:   # a count the card goes without
            pass
        moved = set(self.uses)   # what the plans and steps before it set
        try:   # its own sequence: a drive no earlier part moves, whose interlock its setup makes hold first
            for drive, words in self.engine.setup_fixes(plan, "the plan" if self.who == "the plan"
                                                        else self._name).items():
                if drive not in moved:
                    self.fixed.setdefault(drive, words)
            values = self.engine.drive_values(plan)   # (once: a million-point sweep's values are many)
            ends: Dict[str, int] = {}   # how many of each drive's values its after: adds, last
            for s in getattr(plan, "after", None) or []:
                if action_of(self.lab, s.instr, s.param) is None:
                    ends[s.key] = ends.get(s.key, 0) + 1
            for key, vs in values.items():
                self.used.setdefault(key, set()).update(getattr(plan, "requires", None) or [])
                self.during.setdefault(key, []).extend(vs[:len(vs) - ends[key]] if ends.get(key) else vs)
        except Exception:   # a plan validate refuses: said there
            pass
        try:
            self._walk(plan)
        except Exception as e:   # the card still shows what the gate found; the time is the walk's so far
            self.unknown.append("the rest of %s (%s)" % (self._name,
                                                         str(e).splitlines()[0][:120] if str(e) else type(e).__name__))
        self.unknown += ["%s's %s" % (self._name, key)
                         for key in getattr(plan, "source", None) or {} if key not in PLAN_KEYS]
        self._asked = {}
        return self

    def _points(self, plan: Any) -> None:
        """The points of this plan's one loop, for each drive it sweeps there that no plan or step before it sets
        (self.points)."""
        axes = list(getattr(plan, "axes", None) or [])
        swept = plan.swept_settings() if hasattr(plan, "swept_settings") else []
        for key in self.engine.drive_values(plan):
            if key in self.points:   # an earlier item sets it first: the count would be that item's
                continue
            sweeps = [list(vs) for k, vs in swept if k == key]
            if len(axes) == 1 and len(sweeps) == 1 and plan.points == len(sweeps[0]):   # a plan's card: "its"
                self.points[key] = ("the plan" if self.who == "the plan" else self._name,
                                    [s.value for s in plan.setup if s.key == key], sweeps[0])
            else:
                self.points[key] = None

    def _walk(self, plan: Any) -> None:
        swept = [k for k, _ in plan.swept_settings()] if hasattr(plan, "swept_settings") else \
            [a.key for a in plan.axes if a.kind == "instrument"]
        for key in [s.key for s in plan.setup] + [a.key for a in plan.axes if a.kind == "ramp"] + swept \
                + [s.key for s in plan.after]:
            self._note(key)
        for step in self.engine.ordered(plan.setup):
            self._step(step.instr, step.param, step.value, "setup")
        outer = 1
        for axis in plan.axes:
            n = len(axis.values)
            if axis.kind in ("instrument", "variable"):
                self._axis(plan, axis, outer)
                for w in getattr(axis, "with_", None) or []:   # they travel as it does, in turn a step at a time
                    self._travel_all(w.key, list(w.values), outer)
                self._loop_reads(plan, axis, outer)
            elif axis.kind == "ramp":   # always the innermost loop
                self._ramp(axis, outer)
            elif axis.kind == "time":
                if n > 1:   # a point every `every`, its readings inside that period (_readings takes them out again)
                    self.seconds += outer * (n - 1) * axis.every
                    self._periods = (outer * (n - 1), float(axis.every))
                self._ends(axis, "the time series%s ends" % self._in())
            elif axis.kind != "repeat":
                self._unknown_axis(axis)
            outer *= max(n, 1)
        for c in getattr(plan, "sets", None) or []:   # every value it takes, in the run's order: its whole path
            self._travel_all(c.key, list(c.values), 1)
            self._derived_from(plan, c)
        self._ends(plan, "the sweep%s ends" % self._in())
        retry = getattr(plan, "retry", None)
        if retry is not None:   # only when a reading fails: how often, nobody can tell
            self.retries.append("readings taken again after a fault (%sretry: up to %d time%s, %s apart)" % (
                "" if self.who == "the plan" else self._name + "'s ", retry.times, "" if retry.times == 1 else "s",
                _dur(retry.wait)))
        self._readings(plan)
        for step in plan.after:
            self._step(step.instr, step.param, step.value, "after")
        self._after_a_stop(plan)

    def _readings(self, plan: Any) -> None:
        """Each point's readings and its recording, times its points, into the time: each reading as long as read_s
        says. A ramp: sweep measures while it ramps, in the ramp's time. A reading that takes its own time (a trace,
        a frame, an acquisition) that neither this lab's runs nor a twin times is said instead: not in the time."""
        keys = ["%s.%s" % m for m in plan.measure] + ["%s.%s" % t for t in getattr(plan, "trigger", None) or []]
        followed = self.engine.followed(plan.ramp) if plan.ramp is not None else None
        if followed and followed not in keys:
            keys.insert(0, followed)
        states = self._states(list(plan.axes), {k.partition(".")[0] for k in keys}) if plan.ramp is None else None
        if states is None:   # a ramp's (in the ramp's time, its settings its own), or past STATES_MAX: as it ends
            states = [({}, max(plan.points, 1))]
        counted: Set[str] = set()
        spent = 0.0
        for at, n in states:   # each point at its own settings (a swept ifbw, an integration a loop steps)
            spent += n * self.point_reads(keys, at, counted)[0]
        self._slow(keys, counted)
        if plan.ramp is None:
            points = max(plan.points, 1)
            record = self.timing.point_s() if self.timing is not None else 0.0
            self.seconds += spent + plan.points * record
            gaps, every = getattr(self, "_periods", None) or (0, 0.0)
            if gaps:   # a time series keeps to its clock: a point's readings take part of its period, never added to it
                self.seconds -= gaps * min(every, spent / points + record)
                self._periods = None

    def _derived_from(self, plan: Any, c: Any) -> None:
        """A setting the plan works out from its own variables (sets:), with their ranges in their own units, for its
        card's line: "from delay -1 … 3 ps" beside the stage's mm (Kenji, F168, Q119)."""
        bits = []
        for a in getattr(plan, "axes", None) or []:
            if a.kind != "variable" or a.key not in (c.names or []):
                continue
            nums = [v for v in a.values if _number(v)]
            if not nums:
                continue
            from .cards import num
            lo, hi = min(nums), max(nums)
            span = num(lo) if lo == hi else "%s … %s" % (num(lo), num(hi))
            bits.append("%s %s%s" % (a.key, span, " " + a.unit if a.unit else ""))
        if bits:
            self.derived.setdefault(c.key, "from " + _and(bits))

    def _slow(self, keys: List[str], counted: Set[str]) -> None:
        """A reading that takes its own time (a trace, a frame, an acquisition) that nothing timed: said, not
        counted."""
        for key in keys:
            if key in counted or key in self.slow_reads:
                continue
            try:
                spec = self.lab.resolve(key)[1]
            except KeyError:
                continue   # a card's action: no time of its own known
            if spec.type in ("trace", "image") or spec.acquires or spec.get_before:
                self.slow_reads.append(key)

    def _states(self, axes: List[Any], instrs: Set[str], once: bool = False
                ) -> Optional[List[Tuple[Dict[str, Dict[str, Any]], int]]]:
        """The settings of these instruments that the loops move (a loop's own setting, what moves with it), at each
        point of the loops, and how many points have each: [({instr: {param: value}}, points)]. A loop that moves none
        of them multiplies the count; one that does splits it by its values. once: the last loop counts each value it
        sets (a value the same as the one before is not set again), for the readings it takes once per value. None
        past STATES_MAX states (the walk's own settings then stand for every point, as they did)."""
        combos: List[Tuple[Dict[str, Dict[str, Any]], int]] = [({}, 1)]
        for j, a in enumerate(axes):
            last = once and j == len(axes) - 1
            moved = []
            for instr, param, values in ([(a.instr, a.param, list(a.values))] if a.kind == "instrument" else []) + [
                    (w.instr, w.param, list(w.values)) for w in getattr(a, "with_", None) or []]:
                if instr not in instrs:
                    continue
                try:
                    spec = self.lab.resolve("%s.%s" % (instr, param))[1]
                    values = coerced(spec, values)
                except (KeyError, ValueError):
                    continue
                if not spec.is_drive and spec.set_cmd is not None and len(values) == len(a.values):
                    moved.append((instr, param, values))
            n = len(a.values) if a.kind != "ramp" else max(a.count, 1)
            if not moved:   # counted at once: a million-point sweep is never walked point by point here
                count = len(a.values) - sum(map(operator.eq, a.values[1:], a.values[:-1])) if last else max(n, 1)
                combos = [(at, w * count) for at, w in combos]
                continue
            if last:
                ks = [k for k in range(len(a.values)) if not (k and a.values[k] == a.values[k - 1])]
            else:
                ks = list(range(max(n, 1)))
            by: Dict[Tuple[Any, ...], Tuple[Dict[str, Dict[str, Any]], int]] = {}
            for k in ks:
                sig = tuple((i, p, str(vs[k])) for i, p, vs in moved)
                if sig in by:
                    by[sig] = (by[sig][0], by[sig][1] + 1)
                    continue
                own: Dict[str, Dict[str, Any]] = {}
                for i, p, vs in moved:
                    own.setdefault(i, {})[p] = vs[k]
                by[sig] = (own, 1)
            combos = [({i: dict(at.get(i, {}), **own.get(i, {})) for i in set(at) | set(own)}, w * c)
                      for at, w in combos for own, c in by.values()]
            if len(combos) > STATES_MAX:
                return None
        return combos

    def _after_a_stop(self, plan: Any) -> None:
        """The settings a plan's on_abort makes after a stop (its drives are a queue's whole path already): kept apart
        from the run's own values, for a queue's card (settings(every=True)), so a stop in the night doesn't ask about
        a draft card's setting in its clean-up. Its drives away from safe (not one the lab holds on a stop), for a
        line of their own (_on_abort). Nothing is walked: a stop is not the run's path."""
        away, held = [], []
        for step in getattr(plan, "on_abort", None) or []:
            if action_of(self.lab, step.instr, step.param) is not None:
                continue
            try:
                spec = self.lab.resolve(step.key)[1]
                value = spec.coerce(step.value)
            except (KeyError, ValueError):
                continue
            if not spec.is_drive:
                self.start(step.key)
                self._on_stop.setdefault(step.key, []).append(value)
            elif self.lab.config.safe_actions.get(step.key) == "hold":   # the run's own on_abort skips it: said so
                held.append("%s %s" % (step.key, spec.show(value)))   # (a card once dropped magnet.B 2 T unsaid)
            elif spec.distance(value) > 0:
                self.aborts.setdefault(step.key, []).append(value)
                away.append("%s %s" % (step.key, spec.show(value)))
        if away or held:
            self._abort_words.append((self._name, away, held))

    def _unknown_axis(self, axis: Any) -> None:
        """A kind of sweep this walk doesn't know: the drive it names is shown with its values, its time unknown."""
        key = "%s.%s" % (axis.instr, axis.param) if getattr(axis, "instr", "") else getattr(axis, "key", "") or ""
        try:
            inst, spec = self.lab.resolve(key)
            self._note(key)
            for v in getattr(axis, "values", None) or []:
                self._record(inst, spec, spec.coerce(v), 0.0, timed=False)
        except Exception:
            pass
        self.unknown.append("%s's %s sweep" % (key or "a drive", getattr(axis, "kind", "new")))

    def _in(self) -> str:
        """Which plan a line is about, on a queue's card (a plan's own card names it in its title)."""
        return "" if self.who == "the plan" else " (in %s)" % self._name

    def _ends(self, part: Any, what: str) -> None:
        """A loop's or the plan's until: or while:, which may end it early: the run's time is then the most it
        takes, and the card says what may cut it short."""
        until, while_ = getattr(part, "until", None), getattr(part, "while_", None)
        if until is not None:
            self.sooner.append("%s once %s" % (what, until.text))
        if while_ is not None:
            self.sooner.append("%s once %s no longer holds" % (what, while_.text))

    def _wait_words(self, st: Any, where: str) -> str:
        """A stabilize, for the card's line of what the time doesn't count: counted at its least; with near:, it
        waits out its timeout wherever the reading doesn't come near its set point."""
        if st.near is None:
            return "%s's stabilize (counted at its %s%s, up to %s)" % (st.key, _dur(st.duration), where,
                                                                      _dur(st.timeout))
        try:
            near = self.lab.resolve(st.key)[1].show(st.near)
        except KeyError:
            near = "%g" % st.near
        return "%s's stabilize (counted at its %s%s; up to its %s timeout wherever %s doesn't come within %s of its " \
               "set point)" % (st.key, _dur(st.duration), where, _dur(st.timeout), st.key, near)

    def _axis(self, plan: Any, axis: Any, outer: int) -> None:
        """A sweep axis: set at each of its values once per pass, a pass for every point of the axes outside it, each
        followed by its stabilize and its settle (its own for a step that has one: settle_at; first_settle for its
        first value). It travels its values in order, and back to the first between passes. A value the same as the
        one before is not set again, so it doesn't settle again either. A variable (a plan's own, which sets: works
        settings out from) settles and waits as a loop does; what it sets travels as sets: does."""
        variable = axis.kind == "variable"
        try:
            inst, spec = (None, None) if variable else self.lab.resolve(axis.key)
            values = list(axis.values) if variable else coerced(spec, list(axis.values))
        except (KeyError, ValueError):
            return
        if not values:
            return
        n = len(values)
        moves = n - sum(map(operator.eq, values[1:], values[:-1]))   # as the engine sets them
        if getattr(axis, "settles", None):   # a hold of its own for some of its values
            holds = [axis.settle_at(k) for k, v in enumerate(values) if not (k and v == values[k - 1])]
            self.seconds += outer * sum(h if h is not None else (plan.settle or 0.0) for h in holds)
        else:
            self.seconds += outer * moves * (axis.settle if axis.settle is not None else (plan.settle or 0.0))
        if getattr(axis, "first_settle", None) is not None:   # its first value's own hold, in place of its settle
            usual = axis.settle_at(0)
            self.seconds += outer * (axis.first_settle - (usual if usual is not None else (plan.settle or 0.0)))
        if axis.stabilize is not None:
            st = axis.stabilize
            self.seconds += outer * moves * st.duration
            self.waits.append(self._wait_words(st, " at each point"))
        self._ends(axis, "%s%s skips its other values" % (axis.key, self._in()))
        if variable:
            return
        if not spec.numeric:   # a switch or a choice: set as the gate does, once per value
            for v in values:
                self.seconds += self._set(inst, spec, v)
            return
        first, timed = self.travel(inst, spec, self.value(axis.key), values[0])
        steps, counted = self._travels(inst, spec, values)
        back = self.travel(inst, spec, values[-1], values[0]) if n > 1 else (0.0, True)
        t = first + outer * steps + (outer - 1) * back[0]
        timed = timed and counted and back[1]
        self.seconds += t
        self._record_all(inst, spec, values, t, timed)
        if spec.is_drive:
            self._asked[axis.key] = values[-1]

    def _travel_all(self, key: str, values: List[Any], passes: int) -> None:
        """A setting that moves with a loop (with:) or that sets: works out: its values in order, once per pass,
        and back to the first between passes; no settle of its own (its loop's is counted once)."""
        try:
            inst, spec = self.lab.resolve(key)
            values = coerced(spec, values)
        except (KeyError, ValueError):
            return
        if not values:
            return
        if not spec.numeric:
            for v in values:
                self.seconds += self._set(inst, spec, v)
            return
        first, timed = self.travel(inst, spec, self.value(key), values[0])
        steps, counted = self._travels(inst, spec, values)
        back = self.travel(inst, spec, values[-1], values[0]) if len(values) > 1 else (0.0, True)
        t = first + passes * steps + (passes - 1) * back[0]
        self.seconds += t
        self._record_all(inst, spec, values, t, timed and counted and back[1])
        if spec.is_drive:
            self._asked[key] = values[-1]

    def _loop_reads(self, plan: Any, axis: Any, outer: int) -> None:
        """The readings a loop takes once per value (its measure:): as point_reads times them, at the settings each
        value has (its own loop's and those outside it)."""
        keys = ["%s.%s" % m for m in getattr(axis, "measure", None) or []]
        if not keys:
            return
        axes = list(plan.axes)
        upto = axes[:axes.index(axis) + 1] if axis in axes else [axis]
        states = self._states(upto, {k.partition(".")[0] for k in keys}, once=True)
        if states is None:
            values = list(axis.values)
            states = [({}, outer * (len(values) - sum(map(operator.eq, values[1:], values[:-1]))))]
        counted: Set[str] = set()
        for at, n in states:
            self.seconds += n * self.point_reads(keys, at, counted)[0]

    def _ramp(self, axis: Any, outer: int) -> None:
        """A ramp: sweep, the innermost loop, once per pass of the loops outside it. Each leg sets its rate on the
        card's rate parameter (a drive itself on a magnet supply, so on the card with the run's other changes), then
        its target without waiting, and measures until the reading gets there and hold: seconds more: |Δ|/rate + hold,
        at the leg's rate, else the rate as the run has set it by then, else as the instrument reads now. The first
        pass starts where the reading is (or where the run has left the set point); every other one where the last
        leg ended. It records about duration/every points, one more for each leg: the plan's estimate (Axis.estimate)
        of its points, once the forecast can time every leg."""
        inst, spec = self.lab.resolve(axis.key)
        rspec = inst.card.params.get(spec.rate_param) if spec.rate_param else None
        legs = [(spec.coerce(leg.to), rspec.coerce(leg.rate) if leg.rate is not None and rspec is not None else None,
                 float(leg.hold or 0.0)) for leg in axis.segments]
        if not legs:
            return
        self._ends(axis, "%s's ramp%s ends" % (axis.key, self._in()))
        start = self._ramp_start(axis, inst, spec)
        timed, points = True, 0
        for first, times in ((True, 1), (False, outer - 1)):   # the passes after the first are all alike
            if times <= 0:
                continue
            at, took = (start if first else legs[-1][0]), 0.0
            for to, rate, hold in legs:
                if rate is not None:   # the leg's rate, set before its target
                    self.seconds += times * self._set(inst, rspec, rate)
                t, ok = self.travel(inst, spec, at, to)
                timed = timed and ok
                self._record(inst, spec, to, times * t, ok)
                self.seconds += times * (t + hold)
                took, at = took + t + hold, to
            if axis.every:   # a point every `every` seconds, and one where each leg begins
                points += times * (int(took / axis.every) + len(legs))
        if spec.is_drive:
            self._asked[axis.key] = legs[-1][0]
        if timed and points:
            axis.estimate = max(1, int(round(points / max(outer, 1))))

    def _ramp_start(self, axis: Any, inst: Any, spec: Any) -> Any:
        """Where a ramp's first leg starts: where the run has left its set point (a set point in setup waits for its
        reading; so does a queue step's), else the reading the ramp follows as it is now (a cryostat at 300 K whose
        set point says 2 K), else the set point."""
        if axis.key in self.set_by:
            return self.now.get(axis.key)
        followed = getattr(self.engine, "followed", None)
        reading = followed(axis) if followed is not None else None
        if reading:
            try:
                unit = self.lab.resolve(reading)[1].unit
            except KeyError:
                unit = None
            if unit is not None and (not unit or not spec.unit or unit == spec.unit):
                now = read_now(self.gate, reading)
                if _number(now):
                    return now
        return self.value(axis.key)

    def queue_step(self, step: Any) -> "Forecast":
        """A queue step (scanqueue.Step) between scans. A part of it this walk doesn't know is shown, its time
        unknown."""
        known = {"name", "sets", "stabilize", "wait"}
        for f in dataclasses.fields(step) if dataclasses.is_dataclass(step) else []:
            if f.name not in known and getattr(step, f.name) not in (None, False, 0, "", [], {}, ()):
                self.unknown.append("%s's %s" % (getattr(step, "name", "a step"), f.name))
        try:
            return self.step(step.sets, step.stabilize, step.wait)
        except Exception:
            self.unknown.append("%s" % getattr(step, "name", "a step"))
            return self

    def step(self, sets: List[Tuple[str, str, Any]], stabilize: Any = None, wait: float = 0.0) -> "Forecast":
        """A queue step between scans: its settings in order, its stabilize (counted at its least) and its wait."""
        for instr, param, value in sets:
            try:
                if self.lab.resolve("%s.%s" % (instr, param))[1].is_drive:
                    self.during.setdefault("%s.%s" % (instr, param), []).append(value)
            except KeyError:
                pass
            self._note("%s.%s" % (instr, param))
            self.points.setdefault("%s.%s" % (instr, param), None)   # set before a later scan's points
            self.used.setdefault("%s.%s" % (instr, param), set()).update(i for i, _, _ in sets)
        for instr, param, value in sets:
            self._step(instr, param, value, "setup")
        if stabilize is not None:
            self.seconds += stabilize.duration
            self.waits.append(self._wait_words(stabilize, ""))
        self.seconds += wait or 0.0
        return self

    # ------------------------------------------------------------------ the card

    def _kind(self, drives: bool) -> Dict[str, Change]:
        out = {}
        for key in self.order + [k for k in self.changes if k not in self.order]:
            if key not in self.changes or key in out:
                continue
            try:
                if self.lab.resolve(key)[1].is_drive == drives:
                    out[key] = self.changes[key]
            except KeyError:
                continue
        return out

    def drives(self) -> Dict[str, Change]:
        """The drives the run changes, in the order its text names them."""
        return self._kind(True)

    def users(self, key: str) -> Optional[List[str]]:
        """The instruments of the plans (or steps) that set this drive, for a scoped watch (self.used); None when
        the walk didn't set it."""
        return sorted(self.used[key]) if key in self.used else None

    def stop_title(self) -> str:
        """What a card's title says when its foresight sees the run ended early, its first line saying where: a plan's
        and a queue's alike (a phone's notice shows the title)."""
        return "; foreseen to stop early (its first line)" if self.stops else ""

    def settings(self, every: bool = False) -> Dict[str, Change]:
        """The settings (not drives) the run changes: on a draft card each asks, so the run's card covers them.
        every: also those it only sets to what they are now, and those an on_abort sets after a stop, for a queue's
        card (its whole path): in the night an item may find one changed (at the front panel), and setting it back, or
        a clean-up after a trip, must not ask."""
        out = self._kind(False)
        for key in (list(self.uses) + [k for k in self._on_stop if k not in self.uses]) if every else ():
            try:
                if self.lab.resolve(key)[1].is_drive:
                    continue
            except KeyError:
                continue
            values = self.uses.get(key, []) + self._on_stop.get(key, [])
            if key not in out or len(values) > len(out[key].values):   # every value it may set, after a stop too
                out[key] = Change(key, out[key].start if key in out else self.before.get(key), values)
        return out

    def detail(self, key: str) -> str:
        """What a line on the card adds for this drive or setting: the rate the instrument moves it at, read from the
        instrument (or as the run sets it), and for how long; for a switch going on, what it applies and how the
        instrument is set to apply it. Never more than the line, whatever goes wrong."""
        try:
            return self._detail(key)
        except Exception:
            return ""

    def _detail(self, key: str) -> str:
        change = self.changes.get(key)
        if change is None:
            return ""
        inst, spec = self.lab.resolve(key)
        bits = []
        if spec.ramp == "instrument" and spec.numeric:
            words = self._rate_text(key) or self.rate(inst, spec)[1]
            if change.seconds >= 1 and not change.untimed:
                words += ", ~%s" % _dur(change.seconds)
            bits.append(words)
        if spec.is_drive and spec.enables and any(spec.distance(v) > 0 for v in change.values):
            bits.append(applies(inst, spec, self.start, self.set_by))
            bits.append(mode_words(inst, self.value, self.set_by, self.who))
        elif spec.is_drive and spec.applies_when and spec.type in ("bool", "enum") \
                and any(spec.distance(v) > 0 for v in change.values):
            bits.append(self._passes(inst, spec))
        return "; ".join(b for b in bits if b)

    def _passes(self, inst: Any, spec: Any) -> str:
        """For a shutter the run opens: what passes through it, from the switch it works with that is on already and
        the run leaves be (a card that opened a shutter said nothing of the laser emitting 2 mW behind it):
        "laser.emission is on, so laser.power 2 mW reaches the sample". "" when that switch is off or the run sets it
        (its own line says)."""
        switch = inst.card.params.get(spec.applies_when)
        if switch is None:
            return ""
        skey = "%s.%s" % (inst.name, switch.name)
        state = self.start(skey)
        if skey in self.set_by or state is None or switch.distance(state) == 0:
            return ""
        levels = []
        for d in self.gate._applied_by(inst, switch):
            dkey = "%s.%s" % (inst.name, d.name)
            if d.name == spec.name:
                continue
            if dkey in self.set_by:
                levels.append("%s (as %s sets it)" % (dkey, self.who))
                continue
            level = self.start(dkey)
            if level is not None and d.distance(level) > 0:
                levels.append("%s %s" % (dkey, d.show(level)))
        if not levels:
            return ""
        return "%s is %s, so %s reach%s the sample" % (skey, switch.show(state), _and(levels),
                                                       "es" if len(levels) == 1 else "")

    def _rate_text(self, key: str) -> str:
        """The rates the run moves an instrument-ramped key at, in order, each group with where it comes from: "at
        0.5 T/min, then 0.25 T/min (the plan sets magnet.rate)" for a ramp whose legs set their own. "" when the walk
        timed none of its moves."""
        groups: List[Tuple[List[str], str]] = []
        for shown, source in self._rates.get(key, []):
            if groups and groups[-1][1] == source:
                if shown not in groups[-1][0]:
                    groups[-1][0].append(shown)
            else:
                groups.append(([shown], source))
        return "at " + ", then ".join("%s (%s)" % (", then ".join(shown), source) for shown, source in groups) \
            if groups else ""

    def driving_actions(self) -> List[str]:
        """The actions the run starts once that drive the sample (a waveform started, a stage homed): instr.action."""
        out = []
        for _, instr, name in self.actions:
            action = action_of(self.lab, instr, name)
            if action is not None and action.drives and "%s.%s" % (instr, name) not in out:
                out.append("%s.%s" % (instr, name))
        return out

    def action_lines(self, keys: Optional[List[str]] = None) -> List[str]:
        """A line for each of these driving actions (default: all of them): a person approves it with the run, as
        do_action would ask on its own."""
        keys = self.driving_actions() if keys is None else keys
        out = []
        for where, instr, name in self.actions:
            key = "%s.%s" % (instr, name)
            if key in keys:
                out.append("%s: %s (%s), which drives the sample" % (
                    "At the start" if where == "setup" else "At the end", key, action_of(self.lab, instr, name).label
                    or name))
        return out

    def closing(self) -> List[str]:
        """The card's last lines: drives whose switch stays off (they never reach the sample), what the run leaves on
        and what is back at safe when it ends, what its duration doesn't count, and what may end it sooner. A card is
        never lost to them."""
        lines: List[str] = []
        for part in (self._dark, self._end, self._on_abort, self._uncounted, self._sooner):
            try:
                lines += part()
            except Exception:
                continue
        return lines

    def _dark(self) -> List[str]:
        """Drives the run sets away from safe whose switch is off and stays off: they never reach the sample (a queue
        swept a gate whose output was off, and its card didn't say)."""
        dark, shut = self._unreached()
        out = []
        for skey, keys in dark.items():
            switch = self.lab.resolve(skey)[1]
            out.append("%s is %s, and %s doesn't switch it on: %s won't reach the sample" % (
                skey, switch.show(switch.safe), self.who, _and(keys)))
        for pkey, keys in shut.items():
            shutter = self.lab.resolve(pkey)[1]
            out.append("%s is %s, and %s doesn't open it: %s won't reach the sample" % (
                pkey, shutter.show(shutter.safe), self.who, _and(keys)))
        return out

    def fixes(self) -> List[Dict[str, Any]]:
        """What the card can offer to fix from what it found (the facts _dark says): a switch the run never switches on,
        a shutter it never opens, each {label, key, value} for a person's own set of it. Only an on/off switch (a word
        such as a heater's range has no one value to offer). The card once said "smu.output is off, and the queue
        doesn't switch it on" and offered nothing: the person declined, found the scan and added Output on themselves
        (Jordan, F032)."""
        from .words import label
        out: List[Dict[str, Any]] = []
        try:
            dark, shut = self._unreached()
        except Exception:   # a card is never lost to its fixes
            return out
        for key, verb in [(k, "Switch on") for k in dark] + [(k, "Open") for k in shut]:
            inst, spec = self.lab.resolve(key)
            if spec.type != "bool" or not isinstance(spec.safe, bool):
                continue
            out.append({"label": "%s %s first" % (verb, label(inst, spec)), "key": key, "value": not spec.safe})
        return out

    def _unreached(self) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
        """(switches off that the run doesn't switch on, shutters closed that it doesn't open), each with the drives
        it sets away from safe that therefore never reach the sample."""
        dark: Dict[str, List[str]] = {}
        shut: Dict[str, List[str]] = {}   # a shutter closed in front of a level the run sets, which it doesn't open
        started = {key.split(".")[0] for key in self.driving_actions()}   # an action it runs may switch it on
        for key, change in self.drives().items():
            inst, spec = self.lab.resolve(key)
            switch = self.gate._switch_of(inst, spec)
            if switch is None or inst.name in started or not any(spec.distance(v) > 0 for v in change.values):
                continue
            skey = "%s.%s" % (inst.name, switch.name)
            state = self.start(skey)
            on_later = skey in self.changes and any(switch.distance(v) > 0 for v in self.changes[skey].values)
            if state is not None and switch.distance(state) == 0 and not on_later:
                dark.setdefault(skey, []).append(key)
                continue
            for p in inst.card.drives:   # what its switch applies passes a shutter (gate._closed_shutter, _passed)
                if p.name == spec.name or p.applies_when != switch.name or p.type != "bool" or \
                        self.gate._applied_by(inst, p):
                    continue
                pkey = "%s.%s" % (inst.name, p.name)
                opened = pkey in self.changes and any(p.distance(v) > 0 for v in self.changes[pkey].values)
                pstate = self.start(pkey)
                if pstate is not None and p.distance(pstate) == 0 and not opened:
                    shut.setdefault(pkey, []).append(key)
        return dark, shut

    def _end(self) -> List[str]:
        """What the run leaves away from safe when it ends, and what is back at safe."""
        away, safe = [], []
        for key in self.drives():
            spec = self.lab.resolve(key)[1]
            end = self.now.get(key)
            if end is not None:
                (safe if spec.distance(end) == 0 else away).append("%s %s" % (key, spec.show(end)))
        if away:
            ends = ["it leaves " + _and(away)] + (["back at safe: " + ", ".join(safe)] if safe else [])
        else:
            ends = ["everything it changed is back at safe: " + ", ".join(safe)] if safe else []
        before = self._left_be()
        if before:   # "everything it changed is back at safe" once read as all off, a laser still emitting
            ends.append("as before %s, still on: %s" % (self.who, ", ".join(before)))
        for where, instr, name in self.actions:   # what an action does, Kelvin can't tell: it says which ran last
            if where == "after":
                label = getattr(action_of(self.lab, instr, name), "label", "") or name
                ends.append("%sit runs %s.%s (%s)" % ("then " if ends else "", instr, name, label))
        return ["At the end " + "; ".join(ends)] if ends else []

    def _left_be(self) -> List[str]:
        """The drives on the instruments the run changes that are on before it and that it doesn't change: a laser left
        emitting behind a shutter the run opens and closes (its card said "everything it changed is back at safe", and
        only the report's "as found" showed the emission on). Not how a drive is applied (a rate, a range, a current
        limit), nor a level whose switch is off."""
        out = []
        drives = self.drives()
        # its instruments: those it changes, and those whose drives it sets to what they are already (a setup's
        # output on and excitation, on before it: Mei's card said "everything it changed is back at safe" and nothing
        # of smu.output on and lockin.amplitude 100 mV, which stayed on, F040)
        names = [key.split(".")[0] for key in drives] + [key.split(".")[0] for key in self.set_by]
        for name in dict.fromkeys(names):
            inst = self.lab.instruments.get(name)
            if inst is None:
                continue
            hows = {n for p in inst.card.drives for n in (p.rate_param, p.range_param, p.autorange_param,
                                                          p.current_limit) if n}
            for spec in inst.card.drives:
                key = "%s.%s" % (name, spec.name)
                if key in drives or spec.name in hows or spec.type in ("str", "trace", "image") \
                        or _unreachable(spec):   # a temperature set point is never at its 0 K: not "on"
                    continue
                if spec.get_cmd is None and spec.name not in inst._last and key not in self.set_by:
                    continue   # unknown: Kelvin can't say it is on
                now = self.now.get(key, self.start(key)) if key in self.set_by else self.start(key)
                if now is None or spec.distance(now) == 0:
                    continue
                switch = self.gate._switch_of(inst, spec)
                if switch is not None:
                    skey = "%s.%s" % (name, switch.name)
                    state = self.now.get(skey, self.start(skey))
                    if state is not None and switch.distance(state) == 0:
                        continue   # its switch is off at the end: it doesn't reach the sample
                out.append("%s %s" % (key, spec.show(now)))
        return out

    def _on_abort(self) -> List[str]:
        """What a plan's on_abort sets away from safe once it fails or a guard trips, a line for each plan: a plan's card
        once left it out, and a queue's folded it into the run's ranges ("plan uses 0 … 8 V" for a 0 … 3 V sweep).
        After a Stop it never moves anything away from safe (gate._set). A queue's approval covers it in the night; a
        plan's doesn't, so it is a change of its own then."""
        plan = self.who == "the plan"
        counts: Dict[str, int] = {}   # each once, counted: a queue of one plan three times said it three times
        for name, away, held in self._abort_words:
            keep = "not %s, which the lab config holds where %s on a stop" % (
                _and(held), "it is" if len(held) == 1 else "they are") if held else ""
            who = "it" if plan else name
            if away:
                line = "If %s fails or a guard trips, its on_abort sets %s, away from safe (%s; never after a Stop)%s" \
                    % (who, _and(away), "asked then on one card for its whole sequence, which a decline cancels: "
                       "this approval doesn't cover it" if plan else "this approval covers it",
                       "; " + keep if keep else "")
            else:
                line = "If %s fails or a guard trips, its on_abort sets nothing away from safe: %s" % (who, keep)
            counts[line] = counts.get(line, 0) + 1
        return ["%s (×%d)" % (line, n) if n > 1 else line for line, n in counts.items()]

    def not_counted(self) -> List[str]:
        """What the duration leaves out: a ramp at a rate Kelvin can't read (or from where it can't read), stabilize
        waits beyond their least, readings that take their own time, readings taken again after a fault, and parts of
        the run the walk doesn't know."""
        missing = []
        for key in self._untimed:
            if not any(u.startswith(key + "'s ") for u in self.unknown):
                rate, _, why = self._rate_parts(*self.lab.resolve(key))
                missing.append("%s's ramp (%s)" % (key, why if rate is None else "where it starts can't be read"))
        missing += self.waits
        if self.slow_reads:
            missing.append("the time reading %s takes" % _and(self.slow_reads))
        return missing + self.retries + self.unknown

    def by_dry(self, when: str, seconds: float, whole: bool) -> None:
        """Timed by a dry run of this very work, made just now (the queue's dry_run: its scripts rehearsed, its waits
        and settles passed on the simulated lab): the card says that time (duration), and nothing it leaves out of a
        walk's time is said left out of it (_uncounted). A card titled "~2.2 min by its dry run" said "Not in the ~2.0
        min: #3 simple.py", a script that dry run timed (review of 0.3.63). whole: every part ended by itself in it,
        else its time is "at least"."""
        self.dry = (str(when), float(seconds), bool(whole))

    def _uncounted(self) -> List[str]:
        if self.dry is not None:   # the dry run ran each part, these too: its time leaves none of them out
            return []
        counts: Dict[str, int] = {}   # each once, counted: a queue's card once listed one stabilize six times
        for m in self.not_counted():
            counts[m] = counts.get(m, 0) + 1
        missing = ["%s (×%d)" % (m, n) if n > 1 else m for m, n in counts.items()]
        if not missing:
            return []
        return ["Not in %s: %s" % ("the ~" + _dur(self.seconds) if self.seconds >= 1 else "its time", "; ".join(missing))]

    def _sooner(self) -> List[str]:
        return ["It may end sooner: " + "; ".join(self.sooner)] if self.sooner else []

    def duration(self) -> str:
        """For a card's title: ", ~13 min"; ", at least ~13 min" when something isn't counted (not_counted); ", at
        most ~13 min" when an until: or while: may end it sooner; both: ", ~13 min (it may end sooner or wait
        longer)"; ", time not known" when nothing is counted; "" for a run that takes no time Kelvin knows of; timed by
        a dry run (by_dry): ", ~13 min by its dry run at 21:40"."""
        if self.dry is not None:
            when, seconds, whole = self.dry
            return ", %s~%s by its dry run at %s" % ("" if whole else "at least ", _dur(seconds), when)
        try:
            missing = bool(self.not_counted())
        except Exception:
            missing = True
        if self.seconds >= 1:
            if missing and self.sooner:
                return ", ~%s (it may end sooner or wait longer)" % _dur(self.seconds)
            return (", at least ~%s" if missing else ", at most ~%s" if self.sooner else ", ~%s") % _dur(self.seconds)
        return ", time not known" if missing else ""
