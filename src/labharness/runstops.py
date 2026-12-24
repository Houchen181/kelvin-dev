"""What stops a run at its points besides its own guards: the lab config's watches that stop runs, and the interlocks.

One place, so a run's rehearsal and the run can't disagree: the engine checks these at every point of a real run and of
its dry run on the simulated lab alike (engine._execute), the card's foresight says which watch stops this run
(gate.trips), and the monitor's own stop reaches the same runs (watch_stops). Round 4 (0.3.61) found the rehearsal
stopping a run at its first point for a watch whose alarm was already up, while the real run went on to a gate trip,
and the real run going to 30 K past a watch the card and its dry run said would stop it at 20 K (Sam, F011, F031):
the dry run checked the watches at its points, the real run left them to the monitor, which reads on its own clock.

A watch stops a run as the monitor's alarm goes up: when its reading leaves its range during the run, after being in
range, for its hold (for:). One out of range already as the run begins has its alarm up already, so it doesn't stop the
run again. Its scope is the lab config's stop_run: true (every run), uses (only a run that uses an instrument its then:
acts on: a laser's watch leaves a transport run with the laser off alone; Hana, F019), false (none). An interlock stops
a run as the monitor enforces it: when its condition stops holding while its drive is away from safe. Both are judged
on the readings the run takes at its points (and the lab as its record took it at its start), never by asking an
instrument again: a reading the run doesn't take is the monitor's to watch, between the points as ever."""
from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional

# the words a lab config's stop_run takes, besides true and false
SCOPED = "uses"


def scope(w: Dict[str, Any]) -> str:
    """A lab watch's stop_run as one word: "all" (true), "uses" or "none" (false)."""
    v = w.get("stop_run")
    if isinstance(v, str):
        v = v.strip().lower()
        return SCOPED if v == SCOPED else "all" if v in ("true", "all", "yes") else "none"
    return "all" if v else "none"


def acts_on(w: Dict[str, Any]) -> List[str]:
    """The instruments a watch's then: acts on, in order."""
    return list(dict.fromkeys(instr for instr, _, _ in w.get("then") or []))


def watch_stops(w: Dict[str, Any], used: Optional[Iterable[str]]) -> bool:
    """Whether this watch's alarm stops a run (or other work) that uses these instruments; used None: not known
    (the monitor can't tell what the work uses), which a scoped watch takes as using them."""
    s = scope(w)
    if s == "all":
        return True
    if s != SCOPED:
        return False
    if used is None:
        return True
    used = set(used)
    return any(instr in used for instr in acts_on(w))


def scope_words(w: Dict[str, Any]) -> str:
    """What runs a watch stops, in words for a card and describe_instrument: "the run", "a run that uses laser"."""
    s = scope(w)
    if s == SCOPED:
        names = acts_on(w)
        return "a run that uses %s" % (" or ".join(names) if names else "what it acts on")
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


def watch_text(lab: Any, key: str, value: Any, w: Dict[str, Any]) -> str:
    """A watch's alarm in words, the monitor's and a run's alike: "tc.T_sample = 25 K is above 20 K for 10s"."""
    side = edge(w, value) or ("above" if w.get("above") is not None else "below")
    limit = w["above"] if side == "above" else w["below"]
    try:
        spec = lab.resolve(key)[1]
        shown, unit = spec.show(value), spec.unit
    except Exception:
        shown, unit = str(value), ""
    hold = w.get("for") or 0.0
    return "%s = %s is %s %g%s%s" % (key, shown, side, limit, " " + unit if unit else "",
                                     " for %gs" % hold if hold else "")


class RunStops:
    """The watches and interlocks that stop one run, checked at its points (check). gate: the run's (the real lab's,
    or the rehearsal's twin's); used: the instruments the run uses; by: who its actions are by; start: the lab as the
    run's record took it at its start (Lab.snapshot)."""

    def __init__(self, gate: Any, used: Iterable[str], by: str, start: Optional[Dict[str, Any]] = None):
        self.gate, self.lab, self.by = gate, gate.lab, by
        used = set(used)
        start = start if isinstance(start, dict) else {}
        # judged on what the run reads at its points (its row), never by asking an instrument again: a watch or an
        # interlock on a reading it doesn't take is the monitor's (between the points, it watches them all)
        self.watches = [w for w in self.lab.config.watches if watch_stops(w, used)]
        self.locks = list(self.lab.config.interlocks)
        now = self.lab.clock.now()
        # each watch's reading: when it was last seen in range (None: out of range since the run began, by the lab
        # as the run's record took it at its start)
        self.inside: Dict[int, Optional[float]] = {}
        for i, w in enumerate(self.watches):
            self.inside[i] = None if edge(w, self._at(start, w["read"])) else now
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
        monitor's is, said by what stopped it. Whether one did. Only a failing interlock asks where its drive is."""
        gate, now, row = self.gate, self.lab.clock.now(), row or {}
        for i, w in enumerate(self.watches):
            key = self._key(w["read"])
            if key not in row:
                continue
            value = row[key]
            if edge(w, value) is None:
                self.inside[i] = now
                continue
            last = self.inside[i]
            if last is None or now - last < (w.get("for") or 0.0):
                continue   # its alarm was up as the run began; or not out for its hold yet
            gate.request_abort("a watch (%s)" % watch_text(self.lab, key, value, w))
            for instr, param, _ in w.get("then") or []:
                gate.cut(instr, param, self.by)
            return True
        for i, lock in enumerate(self.locks):
            key = self._key(lock.require.key)
            if key not in row:
                continue
            broken = self._fails(lock, row[key])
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
            gate.abort_to_safe([lock.drive], self.by, hold=False)
            return True
        return False
