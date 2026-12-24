"""What stops a run at its points besides its own guards: the lab config's watches that stop runs, and the interlocks.

One place, so a run's rehearsal and the run can't disagree: the engine checks these at every point of a real run and of
its dry run on the simulated lab alike (engine._execute), the card's foresight says which watch stops this run
(gate.trips), and the monitor's own stop reaches the same runs (watch_stops). Round 4 (0.3.61) found the rehearsal
stopping a run at its first point for a watch whose alarm was already up, while the real run went on to a gate trip,
and the real run going to 30 K past a watch the card and its dry run said would stop it at 20 K (Sam, F011, F031):
the dry run checked the watches at its points, the real run left them to the monitor, which reads on its own clock.

A watch stops a run as the monitor's alarm goes up: when its reading leaves its range during the run, after being in
range, for its hold (for:). One whose alarm is up already as the run begins doesn't stop the run again (alarm_up). Its
scope is the lab config's stop_run: true (every run), uses (only a run that uses an instrument its then: acts on: a
laser's watch leaves a transport run with the laser off alone; Hana, F019), drives or instruments by name (only a run
that drives one of them, the instruments its then: acts on for drives: a run that only reads the laser goes on; Hana,
Y070), false (none). Its reading is checked at
every point: as the run took it there, else read then (an instrument the run doesn't use only looked at, never waited
for behind other work), as the preflight read it before the run (engine.drive_needs): a run that didn't record the
watched reading went on to 30 K with the laser on, its card and 0.3.62's rehearsal saying the watch stops it at 26 K
(review of 0.3.63). An interlock stops a run as the monitor enforces it: when its condition stops holding while its
drive is away from safe, judged on the readings the run takes at its points (and the lab as its record took it at its
start); between the points the monitor watches them all, as ever. A stop here raises the alarm the monitor's own would
(gate.run_stop_alarm), so a person hears of it and says Got it."""
from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional

# the words a lab config's stop_run takes, besides true and false: uses (a run that uses an instrument its then: acts
# on, reading it or driving it), drives (a run that drives one; the lab config keeps it as those instruments' names,
# and takes instruments by name too)
SCOPED = "uses"
DRIVES = "drives"


def scope(w: Dict[str, Any]) -> str:
    """A lab watch's stop_run as one word: "all" (true), "uses", "drives" (drives, or instruments by name) or "none"
    (false). As the lab config keeps it, and as a lab config's text has it (configversions)."""
    v = w.get("stop_run")
    if isinstance(v, (list, tuple)):
        return DRIVES
    if isinstance(v, str):
        v = v.strip().lower()
        if v in (SCOPED, DRIVES):
            return v
        if v in ("true", "all", "yes"):
            return "all"
        return "none" if v in ("", "false", "no", "none") else DRIVES   # an instrument's name
    return "all" if v else "none"


def acts_on(w: Dict[str, Any]) -> List[str]:
    """The instruments a watch's then: acts on, in order."""
    return list(dict.fromkeys(instr for instr, _, _ in w.get("then") or []))


def drives_scope(w: Dict[str, Any]) -> List[str]:
    """The instruments a watch scoped by what runs drive goes by: those it names, or for drives those its then: acts
    on; [] for another scope."""
    v = w.get("stop_run")
    if scope(w) != DRIVES:
        return []
    if isinstance(v, (list, tuple)):
        return [str(n) for n in v]
    return acts_on(w) if str(v).strip().lower() == DRIVES else [str(v).strip()]


def watch_stops(w: Dict[str, Any], used: Optional[Iterable[str]], driven: Optional[Iterable[str]] = None) -> bool:
    """Whether this watch's alarm stops a run (or other work) that uses these instruments (used) and drives these
    (driven; None: taken as used). None: not known (the monitor can't tell what the work uses), which a scoped watch
    takes as in its scope. The one rule the run's own check, its rehearsal, its card, its preflight and the monitor go
    by."""
    s = scope(w)
    if s == "all":
        return True
    if s == "none":
        return False
    names, have = (acts_on(w), used) if s == SCOPED else (drives_scope(w), driven if driven is not None else used)
    if have is None:
        return True
    have = set(have)
    return any(instr in have for instr in names)


def scope_words(w: Dict[str, Any]) -> str:
    """What runs a watch stops, in words for a card and describe_instrument: "the run", "a run that uses laser", "a run
    that drives laser"; "" for none."""
    s = scope(w)
    if s == SCOPED:
        names = acts_on(w)
        return "a run that uses %s" % (" or ".join(names) if names else "what it acts on")
    if s == DRIVES:
        names = drives_scope(w)
        return "a run that drives %s" % (" or ".join(names) if names else "what it acts on")
    return "the run" if s == "all" else ""


def _number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def edge(w: Dict[str, Any], value: Any) -> Optional[str]:
    """Which of the watch's edges this reading is past ("above", "below"), or None while it is in range (or not a
    number: the monitor alarms on a sensor that fails, not a run on a value it can't compare)."""
    if not _number(value):
        return None
    if w.get("above") is not None and value > w["above"]:
        return "above"
    if w.get("below") is not None and value < w["below"]:
        return "below"
    return None


def alarm_up(gate: Any, w: Dict[str, Any], value: Any) -> bool:
    """Whether a lab watch counts as alarmed already as work begins, its reading at value: out of range, and its alarm
    up by the monitor's word (gate.watch_alarm; a rehearsal's gate has the real one's, as the run began). Without a
    monitor's word, one out of range has its alarm up. One out of range whose alarm isn't up yet (its for: not passed,
    or it went unread) stops the run once its hold has passed from the run's start: the monitor's alarm would. The run,
    its rehearsal and its card's foresight all ask this."""
    if edge(w, value) is None:
        return False
    ask = getattr(gate, "watch_alarm", None)
    if ask is None:
        return True
    try:
        return ask(w) is not False
    except Exception:
        return True


def watch_text(lab: Any, key: str, value: Any, w: Dict[str, Any]) -> str:
    """A watch's alarm in words, the monitor's and a run's alike, the reading to the figures that tell it from the
    threshold (units.beside): "tc.T_sample = 20.08 K is above 20 K for 10s", never "20 K is above 20 K" (Tomás,
    F235)."""
    from .units import beside
    side = edge(w, value) or ("above" if w.get("above") is not None else "below")
    limit = w["above"] if side == "above" else w["below"]
    try:
        spec: Any = lab.resolve(key)[1]
        unit = spec.unit
    except Exception:
        spec, unit = None, ""
    try:
        shown, limit_text = beside(float(value), float(limit), unit)
    except (TypeError, ValueError):   # a reading that is no number (a sensor's fault): as its card shows it
        shown = spec.show(value) if spec is not None else str(value)
        limit_text = "%g%s" % (limit, " " + unit if unit else "")
    hold = w.get("for") or 0.0
    return "%s = %s is %s %s%s" % (key, shown, side, limit_text, " for %gs" % hold if hold else "")


class RunStops:
    """The watches and interlocks that stop one run, checked at its points (check). gate: the run's (the real lab's,
    or the rehearsal's twin's); used: the instruments the run uses; by: who its actions are by; start: the lab as the
    run's record took it at its start (Lab.snapshot); driven: the instruments it drives (RunEngine.driving), for a
    watch scoped to the runs that drive its own (None: taken as used)."""

    def __init__(self, gate: Any, used: Iterable[str], by: str, start: Optional[Dict[str, Any]] = None,
                 driven: Optional[Iterable[str]] = None):
        self.gate, self.lab, self.by = gate, gate.lab, by
        self.used = set(used)
        self.driven = set(driven) if driven is not None else None
        start = start if isinstance(start, dict) else {}
        # the watches that stop it, each checked at every point (_value); the interlocks on what its points read
        self.watches = [(n, w) for n, w in enumerate(self.lab.config.watches)
                        if watch_stops(w, self.used, self.driven)]
        self.locks = list(self.lab.config.interlocks)
        now = self.lab.clock.now()
        # each watch's reading: when it was last seen in range (None: its alarm up as the run began, by the lab as the
        # run's record took it at its start, until it is back in range)
        self.inside: Dict[int, Optional[float]] = {}
        for i, (_, w) in enumerate(self.watches):
            self.inside[i] = None if alarm_up(gate, w, self._at(start, w["read"])) else now
        # each interlock: whether it held (or its drive was at safe) as the run began
        self.held: Dict[int, bool] = {}
        for i, lock in enumerate(self.locks):
            self.held[i] = self._fails(lock, self._at(start, lock.require.key)) is None or \
                not self._away_at(start, lock.drive)

    def _key(self, key: str) -> str:
        try:
            inst, spec = self.lab.resolve(key)
            return "%s.%s" % (inst.name, spec.name)
        except KeyError:
            return key

    def _at(self, snapshot: Dict[str, Any], key: str) -> Any:
        """A value as a snapshot of the lab ({instr: {param: value}}) has it; None when it hasn't."""
        instr, _, param = self._key(key).partition(".")
        values = snapshot.get(instr)
        return values.get(param) if isinstance(values, dict) else None

    def _away_at(self, snapshot: Dict[str, Any], drive: str) -> bool:
        """Whether a drive is away from safe by a snapshot (its set point and reading: gate.place_in); not known
        counts as away."""
        from .gate import place_in
        try:
            inst, spec = self.lab.resolve(drive)
        except KeyError:
            return True
        values = snapshot.get(inst.name)
        return not isinstance(values, dict) or place_in(drive, spec, values).away()

    def _value(self, key: str, row: Dict[str, Any]) -> Any:
        """A watch's reading at a point: the run's own, else read now, as the preflight read it (engine.drive_needs):
        on an instrument the run uses, asked; on another, only looked at (patience): never waited for behind other work
        that has it, whose own fresh reading stands in. None when it can't be had: the monitor's, between the points."""
        if key in row:
            return row[key]
        from .instrument import Busy, patience
        from .lab import LOOK_S
        from .monitor import FRESH_S
        instr, _, param = key.partition(".")
        inst = self.lab.instruments.get(instr)
        if inst is None or not inst.enabled:
            return None
        try:
            if instr in self.used:
                return inst.read(param)
            with patience(LOOK_S):
                return inst.read(param)
        except Busy:
            got = inst.seen(param, FRESH_S)
            return got[0] if got is not None else None
        except Exception:
            return None

    def _fails(self, lock: Any, value: Any) -> Optional[str]:
        """Why an interlock's condition fails at this value of its reading (gate.interlock_problem's words), or None
        while it holds or the value isn't known."""
        from .gate import interlock_problem
        if value is None:
            return None
        return interlock_problem(self.lab, lock, read=lambda _i, _p: value)

    def check(self, row: Optional[Dict[str, Any]] = None) -> bool:
        """At a point (row: its readings): the first watch whose reading left its range since the run began, for its
        hold, sends what its then: names to safe and stops the run; else the first interlock that stopped holding while
        its drive is away sends that drive to safe and stops it. Either is a stop (gate.request_abort), as the
        monitor's is, said by what stopped it, and raises the alarm the monitor's would (gate.run_stop_alarm). Whether
        one did. Only a failing interlock asks where its drive is."""
        gate, now, row = self.gate, self.lab.clock.now(), dict(row or {})
        stopped = "stopped the running plan"   # its alarm's first action, as the monitor's says it
        for i, (n, w) in enumerate(self.watches):
            key = self._key(w["read"])
            value = row[key] = self._value(key, row)   # (once a point, whichever watches read it)
            if not _number(value):
                continue   # not known now: neither in range nor out (the monitor alarms on a sensor that fails)
            if edge(w, value) is None:
                self.inside[i] = now
                continue
            last = self.inside[i]
            if last is None or now - last < (w.get("for") or 0.0):
                continue   # its alarm was up as the run began; or not out for its hold yet
            text = watch_text(self.lab, key, value, w)
            gate.request_abort("a watch (%s)" % text)
            then = [(instr, param) for instr, param, _ in w.get("then") or []]
            done = [r.message for instr, param in then for r in gate.cut(instr, param, self.by)]
            gate.run_stop_alarm("watch", n, text, ["%s.%s" % t for t in then], [stopped] + done)
            return True
        for i, lock in enumerate(self.locks):
            key = self._key(lock.require.key)
            if key not in row:
                continue
            broken, where = self._fails(lock, row[key]), None
            if broken is not None:
                where = gate._place_of(lock.drive)   # (not known: away, as every check takes it)
                if where is not None and not where.away():
                    broken = None
            if broken is None:
                self.held[i] = True
                continue
            if not self.held[i]:
                continue   # failing as the run began: the monitor's alarm is up, and the gate refused moving it
            gate.request_abort("the interlock on %s (it needs %s%s)" % (lock.drive, lock.require.text, broken))
            done = [r.message for r in gate.abort_to_safe([lock.drive], self.by, hold=False)]
            gate.run_stop_alarm("interlock", i, "Interlock: %s is %s, which needs %s%s" % (
                lock.drive, where.words() if where is not None else "where Kelvin can't read it", lock.require.text,
                broken), [lock.drive], [stopped] + done)
            return True
        return False
