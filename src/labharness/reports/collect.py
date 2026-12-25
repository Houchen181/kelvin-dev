"""Gather a report from what Kelvin already keeps: run folders (plan, data, snapshots, analysis) and the event log."""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import yaml

from ..agent.approval import actor_text, asked_by, done_by   # who did it, in words: never the internal "agent"
from ..cards import ParamSpec, num, si, trace_x
from ..gate import answer_said, card_said, follows_reading, place_in, seconds_text
from ..provenance import READS as CARD_READS
from ..rundata import planned_of, readings   # a run's planned points as its card and list_runs read them too
from .. import words
from ..units import range_ends, range_text
from . import numbers
from .chart import CAVEAT, FIT, PALETTE, SPREAD_WHY, Chart, Series, Table, clocked, one_result, result_name, warned
from .model import Drawing, Report, RunPart

MAX_CHARTS = 5
MAX_GROUPS = 8
MAX_KEPT = 4    # kept fits a run's report draws, the newest first; the rest are listed (run.h5 has them all)
LOG_TYPES = {"ask", "run_start", "run_end", "run_refused", "run_declined", "trip", "alarm", "alarm_cleared", "stop",
             "lab_changed", "approval_mode", "preflight"}
RUN_EVENT_TYPES = {"ask", "trip", "alarm", "alarm_cleared", "stop"}
# what a run's part (Collector.run) reads of the lab record: its lines, and where its cards end and who imported it
# (provenance.READS: another run's start, a queue's end). Every path that hands it the record keeps these: its own
# scan report and its device's once kept the lines alone, and credited it the card an earlier run started with
RUN_READS = RUN_EVENT_TYPES | CARD_READS


def refused_command(e: Dict[str, Any]) -> bool:
    """A change the gate refused (an interlock, a limit, a blocked command): records keep it as they keep a refused
    plan; the other commands (every step of every sweep, a read of a name mistyped) they leave to events.jsonl. A set
    refused before any check had a value to weigh (a name mistyped, a read-only reading, a value of the wrong kind:
    smu.Vg, nplc 'fast') is no such refusal: the gate logs the value it refused only once it has one."""
    if e.get("type") != "command" or e.get("action") != "refused" or e.get("method") == "get":
        return False
    return e.get("method") != "set" or e.get("value") is not None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def timing_head(gen: str, seq: Any, at: str = "") -> List[str]:
    """A played sequence's times and its period, each a line short enough for a slide: "pg: rabi: t_pi 20 ns, t_laser
    3 µs (at pg.tau = 20 ns, the sweep's first)", "period 5.02 µs, MW duty 0.4%, laser duty 60%"."""
    from .. import pulses
    times = ", ".join("%s %s" % (k, pulses.exact(seq.params[k]))
                      for k in ("t_pi", "tau", "t_laser", "t_gate", "t_wait") if k in seq.params)
    return ["%s: %s: %s%s" % (gen, seq.protocol, times, at),
            "period %s, MW duty %.1f%%, laser duty %.0f%%" % (pulses.exact(seq.period), 100 * seq.mw_duty(),
                                                              100 * seq.duty("laser"))]


def drawn_groups(groups: List[Tuple[Any, Any]], most: int = MAX_GROUPS) -> List[Tuple[Any, Any]]:
    """The rows of a map a plot draws, one colour each: every one up to most; past it, most spread across them, the
    first and the last always (the last gate value of Tomás's 9 was the one dropped, unsaid: round 4)."""
    if len(groups) <= most:
        return groups
    n = len(groups)
    keep = sorted({int(round(i * (n - 1) / (most - 1))) for i in range(most)})
    return [groups[i] for i in keep]


def _when(started: Optional[str], finished: Optional[str]) -> str:
    try:
        a = datetime.fromisoformat(started) if started else None
        b = datetime.fromisoformat(finished) if finished else None
    except ValueError:
        return started or ""
    if a is None:
        return ""
    text = "%s %d %d, %s" % (a.strftime("%b"), a.day, a.year, a.strftime("%H:%M"))
    if b is not None and b.strftime("%Y%m%d%H%M") != a.strftime("%Y%m%d%H%M"):   # a span, unless one minute
        text += "–" + (b.strftime("%H:%M") if b.date() == a.date()
                       else "%s %d, %s" % (b.strftime("%b"), b.day, b.strftime("%H:%M")))
    return text


NOT_KNOWN = "not known"   # when an import's data were measured, where its file says nothing of it


def when_measured(meta: Dict[str, Any], x: str = "") -> str:
    """When a run's data were measured (ISO), decided here for every writer: a run Kelvin measured, its start; an
    import, the date its file gives (rundata.measured_at, x: the key it runs on), else "" (not known): never the time
    it was imported. Kenji's runs table said 'Measured Dec 24 2026, 02:56' of data taken on Dec 17, the time of its
    import, where the import itself had said 'measured: unknown' (round 5)."""
    from ..rundata import measured_at
    if meta.get("imported"):
        return measured_at(meta, x)
    return str(meta.get("started") or "")


def when_said(meta: Dict[str, Any], x: str = "") -> str:
    """when_measured as records say it ("Dec 17 2026, 14:02-14:40"); an import whose file says no date, "not known
    (imported Dec 24 2026, 02:56)"."""
    if meta.get("kind") == "theory":   # a theory curve (theory.py): never measured, so no time in a Measured column;
        return ""                       # its badge says theory (Elena, W070)
    dated = when_measured(meta, x)
    if dated:
        return _when(dated, None if meta.get("imported") else meta.get("finished"))
    if meta.get("imported"):
        return "%s (imported %s)" % (NOT_KNOWN, _when(meta.get("started"), None)) if meta.get("started") \
            else NOT_KNOWN
    return ""


def _duration(seconds: Any) -> str:
    if not isinstance(seconds, (int, float)):
        return ""
    if seconds < 90:   # a run under a second is never "0 s" (gate.seconds_text)
        return seconds_text(seconds)
    if seconds < 5400:
        return "%.1f min" % (seconds / 60)
    return "%.1f h" % (seconds / 3600)


def _fit_value(value: Any, err: Any, unit: str) -> str:
    """A kept fit's value as reports show it (numbers.py), its ± kept (numbers.KEPT); a carrier type (electrons,
    holes) is a word. Its unit as Kelvin spells it: a fit asked in uV is in µV (Kenji's table read 'uV')."""
    from .. import fitting
    return fitting.fmt(value, err, unit) if unit in ("electrons", "holes") else \
        numbers.shown(value, err, _spelled(unit), figures=numbers.KEPT)


def _spelled(unit: str) -> str:
    from ..units import spelled
    return spelled(unit) if unit else ""


def _kept_number(value: Any, err: Any, unit: str, spell: bool = True) -> Optional[Tuple[float, Optional[float], str]]:
    """A number as the run's result keeps it (value, error, unit), from what was kept, never from its text; its unit
    as the table beside it shows it (spell: a kept fit's, as _fit_value spells it)."""
    if not _numbers(value) or unit in ("electrons", "holes"):
        return None
    return float(value), (float(err) if _numbers(err) else None), _spelled(unit) if spell else str(unit or "")


def _goodness(f: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """How well a fit fits, as reports say it: a weighted fit's reduced chi-squared; an unweighted one's residual
    rms in y's unit, as its chi-squared is only the data's scale (5.7e-13 in V: Kenji, 2026-12-22)."""
    chi2 = f.get("chi2_red", f.get("chi2r"))
    if f.get("weighted") is not None and not f.get("weighted"):
        total, n = f.get("chi2"), f.get("n")
        if _numbers(total) and _numbers(n) and n > 0 and total >= 0:
            return "residual rms", numbers.shown((total / n) ** 0.5, None, _spelled(str(f.get("y_unit") or "")))
        return None
    if not _numbers(chi2):
        return None
    sigma = _sigma(f)
    return "reduced chi-squared", num(chi2) + (" (σ %s)" % sigma if sigma else "")


def _sigma(f: Dict[str, Any]) -> str:
    """The σ a weighted fit's chi-squared was taken with, in words: "4 Ω per point", "from the column R_err", "0.5 to
    2 Ω per point"; "" where none is known. Elena's report gave 'reduced chi-squared 0.6795' with no σ behind it."""
    unit = _spelled(str(f.get("y_unit") or ""))
    given = (f.get("spec") if isinstance(f.get("spec"), dict) else {}).get("sigma")
    if _numbers(given) and not isinstance(given, bool):
        return si(float(given), unit) + " per point"
    if isinstance(given, str) and given.strip():
        return "from " + given.strip()
    values = [float(v) for v in f.get("sigma") or [] if _numbers(v)]
    if not values:
        return ""
    lo, hi = min(values), max(values)
    if math.isclose(lo, hi, rel_tol=1e-9):
        return si(lo, unit) + " per point"
    return "%s to %s per point" % (si(lo, unit), si(hi, unit))


def _param_units(f: Dict[str, Any]) -> List[str]:
    """A kept fit's parameters' units; an expression's, where its form fixes them (units.model_units: R0/(1+x/T0)
    has R0 in y's unit and T0 in x's), as the fit kept none."""
    given = [str(u or "") for u in f.get("units") or []]
    params = [str(p) for p in f.get("params") or []]
    given += [""] * (len(params) - len(given))
    if all(given) or f.get("model") != "expression":
        return given
    from .. import units
    spec = f.get("spec") if isinstance(f.get("spec"), dict) else {}
    found = units.model_units(str(f.get("formula") or spec.get("model") or ""), params, f.get("x_unit") or None,
                              f.get("y_unit") or None)
    return [u or found.get(p, "") for p, u in zip(params, given)]


def _numbers(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _quantity_of(text: Any) -> Optional[Tuple[float, str]]:
    """'12.05 V' as (12.05, 'V'), '5 mW' as (0.005, 'W'): a number the gate wrote, in its base unit."""
    from ..analysis import _quantity
    return _quantity(str(text or ""))


def points_text(done: Any, planned: Any) -> str:
    """A run's points as records say them: 63 of 63; 361 of about 360, a ramp past its estimate; 16, a total never
    known (a script's): '361 of 360' and '16 of 0' read as errors (Tomás, Alex, 2026-12-22)."""
    if not _numbers(planned) or planned <= 0:
        return str(done)
    return "%s of %s%s" % (done, "about " if _numbers(done) and done > planned else "", planned)


def _stamp(by: Any, account: Any, when: Any) -> str:
    """Who kept or accepted a run's fit and when: "by Kelvin's AI for ada on Oct 29, 03:12" (account: the person
    signed in, when people sign in; done_by: never the internal "agent", which a run's report once printed)."""
    when = str(when or "")
    try:
        at = datetime.fromisoformat(when)
        when = at.strftime("%b %d").replace(" 0", " ") + at.strftime(", %H:%M")
    except ValueError:
        pass
    return "by %s%s" % (done_by(by, account), " on " + when if when else "")


def _fit_words(s: Dict[str, Any], x_unit: str = "") -> str:
    """A fit's model, and what makes it reproducible where the run kept it: who accepted it and when, its window (in
    x's unit, as the axis: never 3.998e+09 under a GHz axis) and its reduced chi-squared (a fit chosen after the run is
    the one its report shows: F3 P5 P7 P8 P12)."""
    fit = s.get("fit") or {}
    bits = [str(fit.get("model") or "model")]
    acc = s.get("accepted")
    if isinstance(acc, dict):
        bits.append("accepted " + _stamp(acc.get("by"), acc.get("account"), acc.get("at")))
    elif isinstance(s.get("superseded"), dict):   # never "accepted" beside the run's later accepted result (Kenji)
        gone = s["superseded"]
        bits.append("accepted %s, superseded by a later accept" % _stamp(gone.get("by"), gone.get("account"),
                                                                         gone.get("at")))
    window = fit.get("window")
    if isinstance(window, (list, tuple)) and len(window) == 2:
        bits.append("window %s" % range_text(float(window[0]), float(window[1]), x_unit, " to ")
                    if all(map(_numbers, window)) else "window %s" % (window,))
    good = _goodness(fit)
    if good:
        bits.append("%s %s" % good)
    return ", ".join(bits[:1]) + (" (%s)" % "; ".join(bits[1:]) if len(bits) > 1 else "")


def _legs(rows: List[Dict[str, Any]], key: str, name: str) -> List[Tuple[str, List[Optional[Dict[str, Any]]]]]:
    """A there-and-back sweep's points as its way up and its way down (along key), a curve each: the turn's point
    ends one leg and starts the next, and the legs one way (each repeat's) are kept apart by a gap (None)."""
    legs: List[List[Any]] = []   # [way, rows]
    for prev, r in zip(rows, rows[1:]):
        a, b = prev.get(key), r.get(key)
        way = ("up" if b > a else "down" if b < a else "") if _numbers(a) and _numbers(b) else ""
        if legs and way in ("", legs[-1][0]):
            legs[-1][1].append(r)
        elif legs and not legs[-1][0]:   # the first steps went nowhere: they belong to the first way
            legs[-1][0] = way
            legs[-1][1].append(r)
        else:
            legs.append([way, [prev, r]])
    ways: Dict[str, List[Optional[Dict[str, Any]]]] = {}
    for way, leg in legs:
        got = ways.setdefault(way or name, [])
        got += ([None] if got else []) + leg
    return list(ways.items()) or [(name, list(rows))]


def _turns(legs: Any, start: Any) -> bool:
    """Whether a ramp's legs (from where it started) go one way and then the other: its readings are then a way up
    and a way down, drawn apart as a back: true sweep's are (Tomás's field to 2 T and back was one curve)."""
    targets = [leg.get("to") if isinstance(leg, dict) else leg for leg in (legs if isinstance(legs, list) else [legs])]
    seq = [v for v in [start] + targets if _numbers(v)]
    return len({b > a for a, b in zip(seq, seq[1:]) if b != a}) > 1


def _one_turn(values: List[Any]) -> bool:
    """Whether recorded x values go one way and then back, once, each way three points or more: a script's sweep up
    and down, which its order says (Alex's iv_gate.py was one curve where a plan's is two: F247)."""
    seq = [v for v in values if _numbers(v)]
    ways = [b > a for a, b in zip(seq, seq[1:]) if b != a]
    flips = [k for k in range(1, len(ways)) if ways[k] != ways[k - 1]]
    return len(flips) == 1 and min(flips[0], len(ways) - flips[0]) >= 3


def _unread(v: Any) -> bool:
    """A setting the snapshot couldn't read: an instrument that stopped answering leaves "ERROR: ..." in its place."""
    return v is None or isinstance(v, list) or (isinstance(v, str) and v.startswith("ERROR"))


def _away_from_safe(spec: Optional[ParamSpec], v: Any, values: Optional[Dict[str, Any]] = None) -> Optional[bool]:
    """Whether a drive's recorded value is away from its safe value; None when that can't be told: not a drive, not
    read (an error), or a reply the card doesn't know (a garbled one). A run cut short by a lost instrument has all
    of these in its end snapshot, and its report must still be written (l08, l09: every aborted run's failed).
    values: its instrument's snapshot, whose reading of a set point the instrument ramps to says where it is too
    (gate.Place): a field set to 0 T but still at 1.9 T is away (a report once left it out of "Left changed")."""
    if spec is None or not spec.is_drive or _unread(v) or (spec.type == "bool" and not isinstance(v, (bool, int))):
        return None
    try:
        if values is not None and follows_reading(spec) and spec.readback in values:
            return place_in(spec.name, spec, values).away()
        return spec.distance(v) > 0
    except (TypeError, ValueError):
        return None


class Collector:
    """Turns run ids into report parts. `lab` resolves units and safe values; `columns` gives a run's axes and
    measured columns (None when the run's instruments are not in this lab any more); `event_line` formats events."""

    def __init__(self, runs_dir: Path, lab: Any, columns: Callable[[str], Optional[Dict[str, List[Dict[str, str]]]]],
                 events: Callable[[], List[Dict[str, Any]]], event_line: Callable[[Dict[str, Any]], str]):
        self.runs_dir = runs_dir
        self.lab = lab
        self.columns = columns
        self.events = events
        self.event_line = event_line

    # ------------------------------------------------------------------ helpers

    def _spec(self, key: str) -> Optional[ParamSpec]:
        try:
            return self.lab.resolve(key)[1]
        except (KeyError, ValueError, AttributeError):
            return None

    def _show(self, key: str, value: Any, as_set: bool = False) -> str:
        """A value as records say it. as_set: a number the plan wrote (its setup, its sweep), to ten figures as it was
        set (mw.frequency 2.86994 GHz read 2.87 GHz: Erik, 2026-12-22); what an instrument read back keeps four, never
        a float32 register's noise (1.600000024 K)."""
        spec = self._spec(key)
        if spec is not None:
            try:
                return spec.show_set(value) if as_set else spec.show(value)
            except Exception:
                pass
        if isinstance(value, bool):
            return "on" if value else "off"
        return num(value) if _numbers(value) else str(value)

    def _line(self, e: Dict[str, Any]) -> Tuple[str, str]:
        if e.get("type") == "ask":   # its title, and what it asked where the title says no more (a drive change's
            title, item = card_said(e.get("request"))   # change, a raw command): its note, who answered and when
            first = title + (" " + item.split("; ")[0] if item else "")   # a raw command's ;-chain stays whole
            return str(e.get("wall", ""))[11:19], "%s: %s (%s)" % (first, answer_said(e), asked_by(e))
        text = self.event_line(e)
        return text[:8], text[9:]

    # ------------------------------------------------------------------ one run

    def run(self, run_id: str, events: Sequence[Dict[str, Any]]) -> RunPart:
        from .. import rundata
        d = self.runs_dir / run_id
        if not d.is_dir():
            raise KeyError("no run %r" % run_id)
        rec = rundata.load(d)
        meta, analysis, plan_text, rows = rec.meta, standing(rec.analysis or {}), rec.plan_text, rec.rows
        if "trip" not in analysis:   # a run analysed before Kelvin kept where its guard stopped it
            from ..analysis import trip_of
            tripped = trip_of(meta)
            if tripped:
                analysis = dict(analysis, trip=tripped)
        try:
            plan = yaml.safe_load(plan_text) or {}
        except yaml.YAMLError:
            plan = {}
        status = meta.get("status") or "unfinished"
        axes = (rec.columns or {}).get("axes") or []
        x = (axes[-1].get("key") or "") if axes else ""   # an import's date, by its file's column it runs on
        part = RunPart(run_id=run_id, plan=str(plan.get("plan") or meta.get("plan") or run_id.split("-", 2)[-1]),
                       status=status, when=when_said(meta, x),
                       duration=_duration(meta.get("duration_s")),
                       points=points_text(meta.get("points", len(rows)), planned_of(meta, plan)
                                          if "planned_points" in meta else len(rows)),
                       operator=actor_text(meta.get("operator")), reason=str(meta.get("reason") or ""),
                       plan_text=plan_text)
        part.assessment = numbers.prose(str(analysis.get("assessment") or ""), [   # rounded as reports show
            r for s in analysis.get("series") or [] for r in s.get("results") or []])
        part.at = when_measured(meta, x)   # "" where an import's file says no date: never its import's time
        part.next = str(analysis.get("next") or "")
        part.device = str(meta.get("device_name") or "")
        part.project = str(meta.get("project_name") or "")
        part.protection = [str(x) for x in meta.get("protection") or [] if x]
        from .. import runnotes
        part.notes = [runnotes.line(n) for n in runnotes.standing(runnotes.read(d))]
        part.issues = [str(i) for i in analysis.get("issues") or []]
        part.setup = ["%s %s" % (k, self._show(k, v, True)) for k, v in (plan.get("setup") or {}).items()]
        part.sweep = self._sweep_lines(plan)
        if status != "done":   # what a stopped run took the sample to, beside what its plan asked (reached)
            part.reached = self._reached_lines(d, meta, plan)
        part.measured = [str(m) for m in plan.get("measure") or []]
        cols = self.columns(run_id)
        start = rec.snapshots.get("start") or {}
        # its result, decided once (reports.result): its headline, its next step, whether it is preliminary, and the
        # order of its plots (the headline's figure first; read-backs, guards and clocks last, what a page limit cuts)
        from .result import chart_order, of_run
        res = part.result = of_run(d, self.lab, rec, analysis)
        part.next = res.next
        part.assessment = res.told   # a fit a person kept or accepted first, where it heads; then the automatic
        own_charts = chart_order(self._charts(rows, cols, plan, analysis, self._derived(meta, plan, start,
                                                                                         rec.columns)), res)
        part.results = results_tables(analysis, rec.columns or {}, bool(meta.get("imported")))
        kept_charts, kept_tables = self._kept(d, analysis)   # after the run's own result: the fits someone kept besides
        from ..fieldtables import report_parts   # its field result (power sweep, MR, density, leakage), when made
        field_charts, field_tables = report_parts(d)
        kept_charts, kept_tables = field_charts + kept_charts, field_tables + kept_tables
        # hours of a cooldown in h, never ks
        part.charts = [clocked(c) for c in chart_order(own_charts[:MAX_CHARTS] + kept_charts, res)]
        from ..maps import report_charts   # a 2-D sweep leads with its heat map and cuts (Sofia, F023)
        part.charts = report_charts(rows, cols, analysis, part.charts, d, getattr(res.headline, "reading", ""))
        from ..stepresponse import report_charts as step_charts   # a stepped set point against time (Tom, F148)
        part.charts = step_charts(rows, analysis, part.charts)
        part.results = res.shown(part.results + kept_tables)   # a ratio's raw parts without their caveats, as res's
        part.preliminary = res.preliminary
        part.flag = res.flag
        from .conditions import fixed_state, of_record, predates_setup, stepped
        # only what it held fixed tells it apart from other runs and is compared across them (conditions.condition)
        stale = predates_setup(start, rec.snapshots.get("end") or {}, meta.get("setup") or plan.get("setup") or {})
        part.state = fixed_state(self._state(start, plan), of_record(rec, self.lab), plan, self.lab, stale) \
            if self.lab is not None and not meta.get("imported") else self._state(start, plan)
        part.swept_keys = sorted(set(stepped(plan)))
        end = rec.snapshots.get("end") or {}
        part.conditions = self._conditions(start)
        part.away = self._away(start)
        part.found = self._found(start, plan)
        # as played, at a swept time's first and last value: its words, its drawing, the sequences (the ELN draws them)
        part.timing, part.drawing, part.sequences = self._timing(plan, start, meta.get("played"))
        part.changes = self._changes(start, end)
        part.unread = self._unread_at_end(end)
        # never its key numbers (picks): what it guarded on, and the read-backs of what it set (stage.position_actual,
        # sets: driving stage.position, led Kenji's pump-probe report as a 150 µm slope) or of any setting (a held
        # field's '-874 mT mean' led Tomás's laser test)
        part.guards = self.not_results(meta, plan, (rec.columns or {}).get("measures") or [])
        # nor the read-back of a setting it held that was still settling (the analysis' unsettled): a gate test's key
        # result was its cooling thermometer's "1/e over 1.44 V"
        part.settling = list(dict.fromkeys(str(s["y"]) for s in analysis.get("series") or [] if s.get("unsettled")))
        if meta.get("kind") == "theory":   # every table and heading names it theory (Elena, W070)
            from ..theory import THEORY
            part.badge = THEORY
        elif isinstance(meta.get("computed"), dict):   # on the run, never the whole report (Priya)
            part.badge = "computed by %s, not measured" % (meta["computed"].get("by") or "code")
        if plan_text.strip():   # a report shows these instruments' states; run.h5 keeps every one's (Tomás)
            part.used = [name for name, _ in part.conditions if re.search(r"(?<![\w.])%s\." % re.escape(name),
                                                                         plan_text)
                         or any(c.startswith(name + ".") for c in part.changes)]
        t0, t1 = meta.get("started"), meta.get("finished")
        from ..provenance import importer_of, mode_lines, operator_of, run_cards   # as its provenance says them
        own, queue = run_cards(meta, part.plan, events)
        if t0:
            part.events = [self._line(e) for e in events if e.get("type") in RUN_EVENT_TYPES
                           and t0 <= str(e.get("wall", "")) <= (t1 or "9999")]
            if own is not None and self._line(own) not in part.events:   # just before (or as) it starts
                part.events.insert(0, self._line(own))
            if queue is not None and self._line(queue) not in part.events:   # a queue item's
                part.events.insert(0, self._line(queue))
        # the person responsible, and what submitted it (Kelvin's AI): as the ELN and run_provenance name them
        part.operator, part.submitted = operator_of(meta, own, queue)
        part.importer = importer_of(meta, events)   # an import's: who brought it in, never its operator
        part.mode = mode_lines(meta)   # auto mode or asking as it began, and a dry run first: a run that asked no card
        return part                    # said neither in any report (review of 0.3.64)

    def _sweep_lines(self, plan: Dict[str, Any]) -> List[str]:
        """What the plan stepped: each loop's own values, then the settings that moved with it (with:) and those
        sets: worked out at each point. A VNA's ifbw and averages, set per power with with:, were once left out here
        and listed as found, at their values before the run (Priya, 2026-12-22)."""
        out = []
        for key, spec in (plan.get("sweep") or {}).items():
            if not isinstance(spec, dict):
                out.append("%s: %s" % (key, spec))
                continue
            if "values" in spec and isinstance(spec["values"], list):
                out.append("%s: %s" % (key, self._values(key, spec["values"])))
            elif "ramp" in spec:   # in words, each leg with the rate the run takes it at (words.ramp), never Python's
                # list ([{'to': 2, 'rate': 0.5}]: Prof. Adeyemi's ELN and provenance, F330)
                spec_of = self._spec(str(key))
                rate = "%s.%s" % (str(key).split(".", 1)[0], spec_of.rate_param) if spec_of is not None and \
                    getattr(spec_of, "rate_param", None) else ""
                out.append("%s: %s" % (key, words.ramp(spec, lambda v, k=str(key): self._show(k, v, True),
                                                       (lambda v: self._show(rate, v, True)) if rate else str)))
            elif "from" in spec and "to" in spec:
                step = spec.get("step") or spec.get("points")
                out.append("%s: %s to %s%s" % (key, self._show(key, spec["from"], True),
                                                self._show(key, spec["to"], True),
                                                (", step %s" % self._show(key, spec["step"], True)) if spec.get("step")
                                                else (", %s points" % step if step else "")))
            else:
                out.append("%s: %s" % (key, ", ".join("%s %s" % kv for kv in spec.items() if kv[0] != "with")))
            for moved, own in (spec["with"].items() if isinstance(spec.get("with"), dict) else ()):
                values = own.get("values") if isinstance(own, dict) else own
                if isinstance(values, list):
                    out.append("%s with %s: %s" % (moved, key, self._values(str(moved), values)))
                elif isinstance(own, dict) and "from" in own and "to" in own:
                    out.append("%s with %s: %s to %s" % (moved, key, self._show(str(moved), own["from"], True),
                                                         self._show(str(moved), own["to"], True)))
                else:
                    out.append("%s with %s: %s" % (moved, key, own))
        for key, text in (plan["sets"].items() if isinstance(plan.get("sets"), dict) else ()):
            out.append("%s worked out at each point: %s" % (key, text))
        if plan.get("repeat"):
            out.append("repeated %s times" % plan["repeat"])
        return out

    def _reached_lines(self, folder: Path, meta: Dict[str, Any], plan: Dict[str, Any]) -> List[str]:
        """A stopped run's sweeps as far as they got (reached), beside its plan's lines: "smu.V: -12.05 V"."""
        from .. import rundata
        try:
            card = rundata.card(folder)
            got, short = reached(card, meta, plan)
        except Exception:   # a card that can't be read: its plan's lines stand, said as planned
            return []
        units = reached_units(card, meta)   # in the unit reached gave it: a stopped time run's t in s
        out = []
        for key in dict.fromkeys(list(short) + list(got)):
            unit = units[key] if key in units else str(getattr(self._spec(key), "unit", "") or "")
            span = got.get(key)
            out.append("%s: %s" % (key, "none of it" if span is None else si(span[0], unit) if span[0] == span[1]
                                   else range_text(span[0], span[1], unit, " to ")))
        return out

    def _ramp_rates(self, plan: Dict[str, Any]) -> List[str]:
        """The rate settings a plan's ramps set (engine.ramp_rates): never "settings the plan left as they were"."""
        try:
            from ..engine import ramp_rates
            from ..plans import load_plan
            return list(ramp_rates(self.lab, load_plan(plan)))
        except Exception:   # a plan this lab can't read now: none named
            return []

    def _values(self, key: str, vals: List[Any]) -> str:
        shown = ", ".join(self._show(key, v, True) for v in vals[:6]) + (", …" if len(vals) > 6 else "")
        return "%s (%d values)" % (shown, len(vals))

    @staticmethod
    def _stepped(plan: Dict[str, Any]) -> List[str]:
        """Every setting the plan sets at each point: its loops' own, what moves with them (with:), what sets: works
        out."""
        sweep = plan.get("sweep") if isinstance(plan.get("sweep"), dict) else {}
        out = [str(k) for k in sweep]
        for spec in sweep.values():
            if isinstance(spec, dict) and isinstance(spec.get("with"), dict):
                out += [str(k) for k in spec["with"]]
        if isinstance(plan.get("sets"), dict):
            out += [str(k) for k in plan["sets"]]
        return out

    def _readbacks(self, plan: Dict[str, Any]) -> List[str]:
        """The readings that read back a setting the plan makes (its card's readback): what it set, swept, moved with
        a sweep (with:) or worked out at each point (sets:)."""
        keys: List[str] = []
        for part in ("setup", "sweep", "sets"):
            if isinstance(plan.get(part), dict):
                keys += [str(k) for k in plan[part]]
        sweep = plan.get("sweep") if isinstance(plan.get("sweep"), dict) else {}
        for spec in sweep.values():
            if isinstance(spec, dict) and isinstance(spec.get("with"), dict):
                keys += [str(k) for k in spec["with"]]
        out = []
        for key in dict.fromkeys(keys):
            readback = getattr(self._spec(key), "readback", None)
            if readback and "." in key:
                out.append("%s.%s" % (key.split(".")[0], readback))
        return out

    def not_results(self, meta: Dict[str, Any], plan: Dict[str, Any], measures: Sequence[Dict[str, Any]]) -> List[str]:
        """The readings of a run that are no result of it (readings_not_results)."""
        return readings_not_results(self.lab, meta, plan, measures)

    @staticmethod
    def _derived(meta: Dict[str, Any], plan: Dict[str, Any], start: Dict[str, Any],
                 columns: Dict[str, Any]) -> Dict[str, Tuple[float, str, str, str]]:
        """The readings the run's measurement chain turns into the sample's resistance: {key: (factor, name, unit,
        how)}, from the chain stamped into the run and the excitation it measured with."""
        from ..chain import derived_readings
        return derived_readings(meta.get("chain"), plan.get("setup"), start, columns.get("measures"))

    def _charts(self, rows: List[Dict[str, Any]], cols: Optional[Dict[str, List[Dict[str, str]]]],
                plan: Dict[str, Any], analysis: Dict[str, Any],
                derive: Optional[Dict[str, Tuple[float, str, str, str]]] = None) -> List[Chart]:
        """Each measured column against the innermost axis (one line per outer value, with its fit; without one, a
        line per repeat, or a there-and-back sweep's way up and way down), and each trace.
        derive: readings to plot as the sample's resistance, from the measurement chain (in ohms, not volts)."""
        derive = derive or {}
        if not rows:
            return []
        if cols is not None:   # a time plan's points at the time each was read, as its analysis and fit take them
            from ..analysis import real_time
            rows = real_time(rows, cols.get("axes") or [])[0]
        if cols is None:   # the run's instruments are not in this lab any more: plot without units
            axes = [{"key": k, "unit": ""} for k in (plan.get("sweep") or {})]
            measures = [{"key": str(m), "unit": "", "kind": "trace" if isinstance(rows[-1].get(str(m)), list)
                         else "scalar"} for m in plan.get("measure") or []]
            repeat = "repeat" if plan.get("repeat") else None
        else:
            axes = [a for a in cols["axes"] if a.get("kind") != "repeat"]
            measures = cols["measures"]
            repeat = next((a["key"] for a in cols["axes"] if a.get("kind") == "repeat"), None)
        fits = [s for s in analysis.get("series") or [] if s.get("fit") and s["fit"].get("x")]
        charts: List[Chart] = []
        if axes and len(rows) > 1:
            xa = axes[-1]
            outer = axes[0] if len(axes) > 1 else None
            swept = (plan.get("sweep") or {}).get(xa["key"])
            back = not outer and isinstance(swept, dict) and bool(swept.get("back"))   # its way up and way down
            if not outer and not back and xa.get("kind") == "ramp":   # a ramp's legs there and back (to 2 T, then 0)
                ramp = next((s for s in (plan.get("sweep") or {}).values() if isinstance(s, dict) and "ramp" in s),
                            None)
                back = ramp is not None and _turns(ramp["ramp"], rows[0].get(xa["key"]))
            if not outer and not back and swept is None and not plan.get("sweep"):   # a script's, by its order
                back = _one_turn([r.get(xa["key"]) for r in rows])
            passes = list(dict.fromkeys(r.get(repeat) for r in rows)) if repeat and not (outer or back) else []
            each = 1 < len(passes) <= MAX_GROUPS   # a line per repeat (more: one line, broken at each new start)
            # frames are files; an import's clock, a column of its own, is charted no more than a run's own t
            for m in [m for m in readings(measures) if m.get("kind") not in ("trace", "image")
                      and any(_numbers(r.get(m["key"])) for r in rows)]:
                groups: Dict[Any, List[Dict[str, Any]]] = {}
                for r in rows:
                    groups.setdefault(r.get(outer["key"]) if outer else r.get(repeat) if each else None, []).append(r)
                series: List[Series] = []
                model = ""
                factor, title, y_unit, how = derive.get(m["key"]) or (1.0, m["key"], m.get("unit", ""), "")
                source = getattr(derive.get(m["key"]), "source", "")   # the excitation's setting, when derived
                at_start = getattr(derive.get(m["key"]), "value", None)
                # a column the analysis told against another of the run's columns (an import's swept field beside the
                # clock its file kept) is drawn against that one, as its fit and summary are: a fit in mT once lay
                # across a plot against datum in s
                told = next((s.get("x") for s in analysis.get("series") or [] if s.get("y") == m["key"]
                             and not s.get("group")), None)
                xm = next((c for c in measures if c["key"] == told), xa) if not outer and told != xa["key"] else xa

                def scaled(ys: List[Any], own: List[Any]) -> List[Any]:
                    """In ohms: by the run's current, or, where the run sweeps the excitation, by each point's own
                    (own: the setting at each point, None where it isn't swept)."""
                    if factor == 1.0:
                        return ys
                    return [y * factor * (at_start / o if source and _numbers(at_start) and _numbers(o) and o else 1)
                            if _numbers(y) else y for y, o in zip(ys, own)]
                shown = drawn_groups(list(groups.items()))
                from ..analysis import axis_label, axis_labels, axis_value
                labels = axis_labels(rows, outer) if outer else {}
                for k, (gval, grows) in enumerate(shown):
                    if outer:   # the same label the analysis gives this group (analysis.axis_label)
                        name = axis_label(outer, gval, labels)
                    elif each:
                        name = "repeat %s" % (num(gval) if _numbers(gval) else gval)
                    else:
                        name = title
                    color = PALETTE[k % len(PALETTE)] if outer or each else ""
                    for leg, lrows in (_legs(grows, xm["key"], name) if back else [(name, grows)]):
                        series.append(Series(leg, [r.get(xm["key"]) if r else None for r in lrows],
                                             scaled([r.get(m["key"]) if r else None for r in lrows],
                                                    [r.get(source) if r else None for r in lrows]), color=color))
                    if not outer and k < len(shown) - 1:
                        continue   # the run's one fit, after all its lines
                    fit = next((f for f in fits if f["y"] == m["key"]
                                and (f.get("group") == name if outer else not f.get("group"))), None)
                    if fit:
                        model = _fit_words(fit, xm.get("unit", "") or "")
                        xs = fit["fit"]["x"]
                        own = (xs if source == xm["key"] else
                               [gval] * len(xs) if outer and source == outer["key"] else [None] * len(xs))
                        series.append(Series("fit", xs, scaled(fit["fit"]["y"], own), fit=True,
                                             color=color if outer else FIT if each or back else ""))
                # the fit to the quantity plotted (R_xx in Ω), never the raw column under it (lockin.X: Mei)
                caption = ("Dashed: %s fit%s to %s." % (model, "s" if outer and len(groups) > 1 else "", title)
                           if model else "")
                if how:   # a derived quantity says how it was worked out
                    caption = ("%s From the measurement chain: %s." % (caption, how)).strip()
                if len(shown) < len(groups) and outer:   # said, never cut silently (Tomás's 8 V row, round 4)
                    drawn = {s for s, _ in shown}
                    left = [g for g in groups if g not in drawn]
                    caption = ("%s Drawn: %d of its %d %s values; not drawn: %s (run.h5 has every one)." % (
                        caption, len(shown), len(groups), outer["key"], ", ".join(
                            axis_value(outer, g, labels) for g in left[:6]) +
                        (" …" if len(left) > 6 else ""))).strip()
                marks = self._trip_marks(analysis.get("trip"), m, xm, series, rows) if not how and not outer \
                    else []
                if marks:   # a breakdown drawn as a clean line once (Sam): the guard's limit, where it tripped
                    series += marks
                    caption = ("%s Red: %s." % (caption, "; ".join(s.name for s in marks))).strip()
                own = [s for s in analysis.get("series") or [] if s.get("y") == m["key"] and not s.get("group")]
                summary = (numbers.prose(str(own[0].get("summary") or ""), own[0].get("results") or [])
                           if len(own) == 1 and not how else "")
                charts.append(Chart(title, xm["key"], xm.get("unit", ""), y_unit, series, caption, summary,
                                    reading=m["key"]))
        for m in [m for m in measures if m.get("kind") == "trace"]:
            have = [r for r in rows if isinstance(r.get(m["key"]), list)]
            last = have[-1] if have else None
            if not last:
                continue
            # a sweep's traces overlaid, up to MAX_GROUPS spread over it, each named as the analysis names its row
            # (analysis.trace_row_label, the one place: every loop that changes, vna.ifbw = 100 Hz, vna.power = -50
            # dBm), as the fit's caption is: its last alone hid how the line moved ("vna.S21 (last of 13)": Priya,
            # Aisha, F312, Q216); plot_runs' heat_map with z the trace draws all of them as a map
            from ..analysis import trace_row_label
            k = min(len(have), MAX_GROUPS)
            picks = sorted({round(i * (len(have) - 1) / max(1, k - 1)) for i in range(k)}) if axes else [len(have) - 1]
            series = []
            for n, at in enumerate(picks):
                r = have[at]
                named = trace_row_label(rows, r, axes)[0] if axes else ""
                series.append(Series(named if len(picks) > 1 and named else m["key"], trace_x(r, m["key"],
                                     len(r[m["key"]])), r[m["key"]], color=PALETTE[n % len(PALETTE)]
                                     if len(picks) > 1 else ""))
            # the drawn row's own fit, never the first row's (its line may have moved since): the analysis's last
            # series of this trace, where it is that row's, by the same label the analysis gives it (a nested sweep's
            # by both its loops)
            label = trace_row_label(rows, last, axes)[0] if axes and len(rows) > 1 else None
            own = [s for s in analysis.get("series") or [] if s.get("y") == m["key"]]
            fit = own[-1] if own and own[-1].get("group") == label and own[-1] in fits else None
            if fit:
                series.append(Series("fit", fit["fit"]["x"], fit["fit"]["y"], fit=True))
            x_unit = m.get("x_unit", "")
            said = "Dashed: %s fit to %s%s." % (_fit_words(fit, x_unit), m["key"], " (%s)" % label if label and
                                                len(picks) > 1 else "") if fit else ""
            if len(picks) < len(have):
                said = ("%s %d of its %d traces, spread over the run." % (said, len(picks), len(have))).strip()
            charts.append(Chart(m["key"], {"Hz": "frequency", "nm": "wavelength", "s": "delay"}.get(x_unit, "x"),
                                x_unit, m.get("unit", ""), series, said, reading=m["key"]))
        return charts   # every one: the run's result orders them before a report keeps MAX_CHARTS (Collector.run)

    def _trip_marks(self, trip: Any, m: Dict[str, Any], xm: Dict[str, Any], series: List[Series],
                    rows: List[Dict[str, Any]]) -> List[Series]:
        """Where a guard stopped the run (analysis.trip_of), drawn on its plots: on the guard reading's own, its limit
        (a dashed red line) and the reading that tripped it (a red point); on every other, a red line where it
        tripped. Sam's gate breakdown read as a clean straight line to 12 V, the 10 nA trip and its 1 nA guard drawn
        nowhere. The trip's numbers are in their base unit (A, V, K, W): each is put in the plot's own (mW, nA)."""
        from ..analysis import _base
        if not isinstance(trip, dict) or not trip.get("drive"):
            return []
        xs = [x for s in series if not s.fit for x in s.xs if _numbers(x)]
        ys = [y for s in series if not s.fit for y in s.ys if _numbers(y)]
        if not xs or not ys:
            return []

        def own(value: Any, base_unit: str, unit: str) -> Optional[float]:   # a trip's number in a column's unit
            factor, base = _base(unit)
            return value / factor if _numbers(value) and base == base_unit else None
        drive = str(trip["drive"])
        spec = self._spec(drive)
        follows = xm["key"] == drive or (spec is not None and spec.readback and
                                         xm["key"] == "%s.%s" % (drive.split(".")[0], spec.readback))
        at = _quantity_of(trip.get("at_text"))
        x = own(at[0], at[1], xm.get("unit", "")) if follows and at else None
        if x is None:   # another drive tripped, or one not drawn: after the last point the run took
            x = next((r.get(xm["key"]) for r in reversed(rows) if _numbers(r.get(xm["key"]))), None)
        if x is None:
            return []
        # "tripped at smu.V = 12.05 V", or "tripped after the last point" where the drive isn't this plot's x (it read
        # "tripped at after the last point": Sam, F221)
        where = "at %s = %s" % (drive, trip.get("at_text")) if follows else "after the last point"
        out: List[Series] = []
        if m["key"] == trip.get("reading") and trip.get("limit") is not None:
            sign = -1.0 if ys[-1] < 0 else 1.0
            limit = own(trip["limit"], str(trip.get("unit") or ""), m.get("unit", ""))
            value = own(trip.get("value"), str(trip.get("unit") or ""), m.get("unit", ""))
            if limit is not None:
                out.append(Series("guard |%s| ≤ %s" % (m["key"], trip.get("guard") or trip.get("limit_text")),
                                  [min(xs + [x]), max(xs + [x])], [sign * limit, sign * limit], guide=True))
            if value is not None:
                out.append(Series("tripped %s (%s)" % (where, trip.get("value_text")), [x], [sign * value],
                                  guide=True))
        if not out:   # another reading's plot: where it tripped
            out.append(Series("tripped %s: %s" % (where, trip.get("detail")), [x, x], [min(ys), max(ys)],
                              guide=True))
        return out

    def _results(self, analysis: Dict[str, Any], columns: Optional[Dict[str, Any]] = None,
                 imported: bool = False) -> List[Table]:
        return results_tables(analysis, columns or {}, imported)

    def _kept(self, folder: Path, analysis: Optional[Dict[str, Any]] = None) -> Tuple[List[Chart], List[Table]]:
        """The fits kept with the run (fit_run: run.h5 /fits/<name>), the newest first: each one's points as fitted,
        with the model dashed, and its values with their errors and what the fit warns of, saying who kept it and
        when. The accepted fit (analyze_run with accept) is the run's own result, in its plots and results above, or
        a kept fit marked so (a fit_run model accepted: analysis accepted_fit); these are the fits someone kept
        besides it. More than MAX_KEPT: the others are listed."""
        try:
            from .. import fitting
            kept = list(reversed(fitting.stored(folder, with_data=True)))
        except Exception:   # no h5py, or run.h5 can't be read just now: the report goes on without them
            return [], []
        accepted = ((analysis or {}).get("accepted_fit") or {}).get("name") \
            if isinstance((analysis or {}).get("accepted_fit"), dict) else None
        recipe, material = recipe_of(analysis or {}), material_of(analysis or {})
        kept = kept_order(kept, accepted, recipe)   # the run's result first, then the clean and the precise
        gone = set(superseded_fits(analysis or {}))
        charts: List[Chart] = []
        tables: List[Table] = []
        for f in kept[:MAX_KEPT]:
            try:
                chart, table = kept_chart(f, fitting), kept_table(f, recipe, material)
            except Exception:   # a fit that can't be drawn never loses the report
                continue
            if accepted and f.get("name") == accepted:   # its numbers head as the run's own result, not twice
                table.excluded = "the run's accepted result, among its results"
                table.title += ", the run's accepted result"
            elif f.get("name") in gone:   # accepted once, replaced since: never the run's result again (Kenji)
                table.excluded = SUPERSEDED
                table.title += ", accepted earlier, superseded by a later accept"
            charts.append(chart)
            tables.append(table)
        if len(kept) > MAX_KEPT:
            tables.append(Table(["Fit", "Model", "Kept"], [
                [str(f.get("name")), str(f.get("model") or "") + (" (failed)" if f.get("failed") else ""),
                 _stamp(f.get("by"), f.get("account"), f.get("stored"))]
                for f in kept[MAX_KEPT:]], "Other fits kept with the run (in derived.h5)"))
        return charts, tables

    @staticmethod
    def _kept_fit(f: Dict[str, Any], fitting: Any) -> Tuple[Chart, Table]:
        """One kept fit: a plot of its points with the model dashed, and a table of its values, each titled by its
        name (the slides pair them by it). A failed fit, kept on purpose, says so first; what the fit warns of goes
        under its numbers and in its caption, wherever they are shown (Mei's graphene fit: 'the model misses part of
        the shape' stayed in the chat, the report showing a clean mobility)."""
        chart = kept_chart(f, fitting)
        return chart, kept_table(f)

    def _state(self, snapshot: Dict[str, Any], plan: Dict[str, Any]) -> Dict[str, Tuple[Any, ...]]:
        """Its settings and readings at the start that have a unit, each as shown ({key: (value, shown, unit,
        whether it is a setting, the noise of a reading: its drive's tolerance where it reads one back)}), the plan's
        setup as it set them: what tells repeated runs of one plan apart (result.tell_apart)."""
        out: Dict[str, Tuple[Any, ...]] = {}
        for inst, values in snapshot.items():
            for name, v in (values.items() if isinstance(values, dict) else ()):
                key = "%s.%s" % (inst, name)
                spec = self._spec(key)
                if _numbers(v) and spec is not None and getattr(spec, "unit", ""):
                    out[key] = (float(v), self._show(key, v), str(spec.unit), spec.set_cmd is not None,
                                self._tolerance(key))
        for key, v in (plan.get("setup") or {}).items() if isinstance(plan.get("setup"), dict) else ():
            spec = self._spec(str(key))
            if _numbers(v) and spec is not None and getattr(spec, "unit", ""):
                out[str(key)] = (float(v), self._show(str(key), v, True), str(spec.unit), True, 0.0)
            elif isinstance(v, str) and spec is not None and not re.search(
                    r"range|output|shutter|enable|running|auto|^rf$|trigger", str(key).split(".")[-1]):
                out[str(key)] = (v, v, "", True, 0.0)   # a protocol it set (cw, pulsed_odmr): runs differ by it (Erik)
        # a script's own settings as its queue item gave them (VMAX 2): what a person set it to differ by (Alex's
        # queue told two iv_quick.py runs apart by the compliance an earlier script had left: round 5)
        for key, v in (plan.get("params") or {}).items() if isinstance(plan.get("params"), dict) else ():
            if _numbers(v):
                out[str(key)] = (float(v), num(v), "", True, 0.0)
        return out

    def _tolerance(self, key: str) -> float:
        """How near its set value a drive counts as there, for a reading that reads it back (a magnet's B_actual: 1
        mT): what a field read at zero wanders by is no difference between runs. 0 for any other."""
        try:
            inst, spec = self.lab.resolve(key)
            return max([float(getattr(p, "tol", 0.0) or 0.0) for p in inst.card.params.values()
                        if getattr(p, "readback", None) == spec.name] + [0.0])
        except Exception:   # a reading of no card this lab has
            return 0.0

    def _conditions(self, snapshot: Dict[str, Any]) -> List[Tuple[str, str]]:
        from ..gate import AWAY, marks_in
        out = []
        for inst, values in snapshot.items():
            if not isinstance(values, dict):
                continue
            try:   # starred as lab_status stars them (gate.marks_in): a lagging field's reading, never its 0 T
                card = self.lab.instruments[inst].card
                marks: Optional[Dict[str, str]] = marks_in(inst, card, values)
            except Exception:   # an instrument this lab no longer has: by its value alone
                marks = None
            parts = []
            for name, v in values.items():
                if _unread(v):
                    continue
                key = "%s.%s" % (inst, name)
                away = _away_from_safe(self._spec(key), v) if marks is None else marks.get(name) == AWAY
                parts.append("%s %s%s" % (name, self._show(key, v), "*" if away else ""))
            out.append((inst, ", ".join(parts)))
        return out

    def _found(self, snapshot: Dict[str, Any], plan: Dict[str, Any]) -> List[Tuple[str, str]]:
        """The plan's instruments: each setting the plan neither set nor stepped (its loops, with: and sets:), as
        Kelvin found it (no readings)."""
        stepped = self._stepped(plan)
        named: List[str] = list(stepped)
        for part in ("setup", "after"):
            if isinstance(plan.get(part), dict):
                named += [str(k) for k in plan[part]]
        named += [str(m) for m in plan.get("measure") or [] if isinstance(m, str)]
        setup = plan.get("setup") if isinstance(plan.get("setup"), dict) else {}
        touched = set(stepped) | {str(k) for k in setup} | set(self._ramp_rates(plan))   # a ramp's legs set its rate
        out = []
        for inst in dict.fromkeys(k.split(".")[0] for k in named):
            values = snapshot.get(inst)
            if not isinstance(values, dict):
                continue
            parts = []
            for name, v in values.items():
                key = "%s.%s" % (inst, name)
                spec = self._spec(key)
                if (spec is None or spec.set_cmd is None or key in touched or isinstance(v, list) or v is None
                        or (isinstance(v, str) and v.startswith("ERROR"))):
                    continue
                # as read, a reading's figures: a float32's every digit is noise (tc 100.00000149 ms: review)
                parts.append("%s %s" % (name, self._show(key, v)))
            if parts:
                out.append((inst, ", ".join(parts)))
        return out

    def _reading_note(self, inst: str, spec: Optional[ParamSpec], v: Any, values: Dict[str, Any]) -> str:
        """" (B_actual 1.9 T)": a set point's reading where it isn't there yet, as the snapshot has it."""
        if spec is None or not follows_reading(spec) or spec.readback not in values:
            return ""
        there = values[spec.readback]
        try:
            if not _unread(there) and abs(there - v) <= max(spec.tol, 1e-12):
                return ""
        except TypeError:
            pass
        return " (%s %s)" % (spec.readback, "not read" if _unread(there) else
                             self._show("%s.%s" % (inst, spec.readback), there))

    def _away(self, snapshot: Dict[str, Any]) -> List[str]:
        """The drives away from safe at the start, by each one's standing as lab_status, the Lab panel and Bring to safe
        have it (gate.standing_in): never a rate, nor a set point whose switch is off. "Also not at safe: tc.setpoint
        1.6 K; magnet.rate 0.2 T/min" stood beside Bring to safe's "everything was at safe already" (Jordan,
        2026-12-23). A run's instrument this lab no longer has is judged by its value alone."""
        out = []
        for inst, values in snapshot.items():
            for name, v in (values.items() if isinstance(values, dict) else []):
                key = "%s.%s" % (inst, name)
                if self._stands_away(inst, name, values):
                    out.append("%s %s%s" % (key, self._show(key, v), self._reading_note(inst, self._spec(key), v,
                                                                                         values)))
        return out

    def _stands_away(self, inst: str, name: str, values: Dict[str, Any]) -> Optional[bool]:
        """Whether a drive stands away from safe in a snapshot (its instrument's values by name), as lab_status, the
        Lab panel and Bring to safe have it (gate.standing_in): never a rate, a range or a current limit, nor a level
        whose switch is off. A run's instrument this lab no longer has is judged by its value alone (and its reading).
        "Left changed: magnet.rate 200 mT/min → 500 mT/min" stood where its empty form says "nothing away from safe"
        (review of 0.3.63)."""
        from ..gate import AWAY, standing_in
        key = "%s.%s" % (inst, name)
        spec = self._spec(key)
        v = values.get(name)
        try:
            card = self.lab.instruments[inst].card
        except (AttributeError, KeyError, TypeError):
            card = None
        if card is not None and spec is not None and spec.is_drive and name in card.params:
            if _unread(v):
                return None
            stands = standing_in(inst, card, spec, values)
            return stands is not None and stands.state == AWAY
        return _away_from_safe(spec, v, values)

    def _changes(self, start: Dict[str, Any], end: Dict[str, Any]) -> List[str]:
        """What the run left away from safe that it found otherwise (its standing, _stands_away): changed, or a set
        point it found at safe and left set there whose reading isn't there yet (a field still ramping down)."""
        out = []
        for inst, values in end.items():
            if not isinstance(values, dict):
                continue
            found = start.get(inst) if isinstance(start.get(inst), dict) else {}
            for name, v in values.items():
                key = "%s.%s" % (inst, name)
                before = found.get(name)
                spec = self._spec(key)
                if not self._stands_away(inst, name, values):
                    continue
                if before != v:
                    out.append("%s %s → %s%s" % (key, self._show(key, before), self._show(key, v),
                                                 self._reading_note(inst, spec, v, values)))
                elif not _away_from_safe(spec, v) and not self._stands_away(inst, name, found):
                    out.append("%s %s%s" % (key, self._show(key, v), self._reading_note(inst, spec, v, values)))
        return out

    def _unread_at_end(self, end: Dict[str, Any]) -> List[str]:
        """The instruments whose drives the end snapshot couldn't read, with why: where the run left them is not
        known (an instrument unplugged or switched off mid-run)."""
        out = []
        for inst, values in end.items():
            if not isinstance(values, dict):
                continue
            lost = [(name, v) for name, v in values.items()
                    if isinstance(v, str) and v.startswith("ERROR")
                    and getattr(self._spec("%s.%s" % (inst, name)), "is_drive", False)]
            if lost:
                why = lost[0][1][len("ERROR"):].lstrip(": ")
                out.append("%s %s (%s)" % (inst, ", ".join(n for n, _ in lost), why[:120]))
        return out

    def _timing(self, plan: Dict[str, Any], start: Dict[str, Any],
                played: Any = None) -> Tuple[List[str], Optional[Drawing], List[Tuple[str, Any]]]:
        """The pulse sequence a generator the run played (running) played, from its settings at the start and the
        plan's: its times, period and duty cycles, every edge, at the first and the last value of a time the plan
        sweeps, its drawing at the last, and the sequences built (where, sequence) for the ELN to draw (Erik's Rabi
        report had t_pi and t_laser 'as found', t_wait under Set and no timing: 2026-12-22; its ELN no timing, and its
        edges only at the sweep's end: round 4).
        played: what the run's record keeps of it (meta, RunEngine.measured_with): its written sequence and its
        delays as they were, never the lab's now (one edited after the run was drawn as the run never played it:
        review). Nothing for a run that played none, one recorded before Kelvin kept that, or one whose sequence
        can't be built again; only a generator the plan names (a magnet sweep timed the sequence an earlier plan
        left playing: review)."""
        from .. import pulses
        setup = plan.get("setup") if isinstance(plan.get("setup"), dict) else {}
        sweep = plan.get("sweep") if isinstance(plan.get("sweep"), dict) else {}
        named = {str(k).split(".")[0] for part in ("setup", "sweep", "after") if isinstance(plan.get(part), dict)
                 for k in plan[part]} | {str(m).split(".")[0] for m in plan.get("measure") or []}
        for gen, found in start.items():
            kept = played.get(gen) if isinstance(played, dict) else None
            if not isinstance(found, dict) or "protocol" not in found or gen not in named or not isinstance(kept, dict):
                continue
            inst = getattr(self.lab, "instruments", {}).get(gen)
            if inst is not None and not pulses.is_generator(inst):
                continue
            mine = dict(found, **{str(k)[len(gen) + 1:]: v for k, v in setup.items() if str(k).startswith(gen + ".")})
            if not mine.get("running") or mine.get("running") in ("off", "false", "0"):
                continue
            ends: List[Tuple[str, Dict[str, Any]]] = []   # a swept time: the sequence at its first and its last value
            for key, spec in sweep.items():
                name = str(key)[len(gen) + 1:] if str(key).startswith(gen + ".") else ""
                first = last = None
                if isinstance(spec, dict):
                    values = spec.get("values") if isinstance(spec.get("values"), list) and spec["values"] else None
                    first, last = (values[0], values[-1]) if values else (spec.get("from"), spec.get("to"))
                if name in pulses.TIMES and _numbers(last):
                    ends = [(" (at %s = %s, the sweep's %s)" % (key, self._show(str(key), v, True), which),
                             dict(mine, **{name: v})) for which, v in (("first", first), ("last", last))
                            if _numbers(v)]
            delays = {str(k): float(v) for k, v in (kept.get("delays") or {}).items()}
            built = []
            for at, values in ends or [("", mine)]:
                try:
                    times = {k: float(values[k]) for k in pulses.TIMES if _numbers(values.get(k))}
                    built.append((at, pulses.parse(kept["sequence"]).build(times, delays) if kept.get("sequence")
                                  else pulses.make(str(values.get("protocol") or ""), None, times, delays)))
                except Exception:   # the words above say what was set; a timing is a convenience
                    continue
            if not built:
                return [], None, []
            lines: List[str] = []
            for k, (at, seq) in enumerate(built):
                # its times, then its period, each a line short enough for a slide, in the edges' units (describe's
                # first line, a model's, says "3 us" and ran past a slide's 140 characters: review); every edge at
                # the sweep's last value (the ELN has the first's too)
                lines += timing_head(gen, seq, at)
                if k == len(built) - 1:
                    try:
                        lines += pulses.describe(seq).split("\n")[1:]   # every edge, and what to look at twice
                    except Exception:   # its times and period stand
                        pass
            try:
                w, h, ops, _ = pulses._layout(built[-1][1])   # the diagram show_sequence and the run's card draw
            except Exception:
                return lines, None, built
            return lines, (float(w), float(h), ops), built
        return [], None, []

    # ------------------------------------------------------------------ the whole report

    def report(self, run_ids: Sequence[str], title: str = "", summary: str = "", notes: Iterable[Tuple[str, str]] = (),
               lab_name: str = "", simulated: bool = False, references: Iterable[str] = ()) -> Report:
        events = self.events()
        runs = [self.run(r, events) for r in run_ids]
        days = sorted({r[:8] for r in run_ids if re.match(r"\d{8}-", r)})   # the lab record's (its log's)
        # the data's: an import's by its file (Okafor's 2017 to 2026 read "Dec 22 2026", the day of the import); one
        # whose file says no date adds none (when_measured: never the day it was imported)
        taken = sorted({p.at[:10].replace("-", "") for p in runs if re.match(r"\d{4}-\d\d-\d\d", p.at)}) or \
            ([] if any(not p.at for p in runs) else days)

        def day(s: str) -> str:
            return datetime.strptime(s, "%Y%m%d").strftime("%b %d %Y").replace(" 0", " ")
        period = (day(taken[0]) if len(taken) == 1 else "%s to %s" % (day(taken[0]), day(taken[-1]))) if taken \
            else ""
        subtitle = "%d run%s%s" % (len(runs), "" if len(runs) == 1 else "s", ", " + period if period else "")
        log: List[Tuple[str, str]] = []
        chosen = set(run_ids)
        windows = []   # each run's own stretch of the log: its approval just before, through its end
        uncounted = set()   # runs that recorded a ramp's one point a leg as planned: their start says no count
        from .. import rundata
        for r, part in zip(run_ids, runs):
            try:
                meta = rundata.meta(self.runs_dir / r)
            except (KeyError, OSError, ValueError):
                meta = {}
            if meta.get("planned_points") and planned_of(meta, part.plan_text) is None:
                uncounted.add(r)
            try:
                t0 = datetime.fromisoformat(meta["started"])
                t1 = datetime.fromisoformat(meta["finished"]) if meta.get("finished") else datetime.max
            except (KeyError, ValueError):
                continue
            windows.append(((t0 - timedelta(minutes=2)).isoformat(), meta["started"],
                            (t1 + timedelta(minutes=1)).isoformat() if t1 != datetime.max else "9999", part.plan))
        kept: List[Dict[str, Any]] = []
        for e in events:
            kind, wall = e.get("type"), str(e.get("wall", ""))
            refused = refused_command(e)   # an interlock's refusal, as a refused plan (Adeyemi, 2026-12-22)
            if (kind not in LOG_TYPES and not refused) or (kind == "preflight" and e.get("ok")):
                continue
            if kind in ("run_start", "run_end"):
                keep = e.get("run") in chosen   # never another project's runs
            elif kind == "ask":
                keep = any((t0 <= wall <= end and "Run plan %s:" % plan in str(e.get("request", "")))
                           or (started <= wall <= end) for t0, started, end, plan in windows)
            elif kind in ("run_refused", "run_declined"):   # just before a run, only its own plan's: a script an
                # earlier, separate queue start declined came into a queue's report (Alex, 2026-12-22)
                keep = any((t0 <= wall <= end and e.get("plan") == plan) or (started <= wall <= end)
                           for t0, started, end, plan in windows)
            elif refused:   # a command refused while a run ran, or a person's just before it (Adeyemi's interlock
                # refusal), never another run's: a leak-check script's came into the queue that started a minute
                # later (Alex, round 4)
                other = str(e.get("by") or "").startswith("script") or (e.get("run") and e.get("run") not in chosen)
                keep = any((started <= wall <= end) or (t0 <= wall <= end and not other)
                           for t0, started, end, _ in windows)
            else:
                keep = any(t0 <= wall <= end for t0, _, end, _ in windows)
            if keep:
                if kind == "run_start" and e.get("run") in uncounted:   # never "started, 1 points" (Okafor)
                    e = dict(e, points=None)
                kept.append(e)
        # one line per decision, as every view of the record reads it (provenance.together): a declined card and its
        # plan's own record of that no are one line, which says who declined and why (the report's log said both)
        from ..provenance import together
        for group in together(kept, steps=False):
            e = group[0]
            t, text = self._line(e)
            if refused_command(e):
                text = "%s: %s" % (actor_text(e.get("by"), e.get("account")), text)
            log.append((str(e.get("wall", ""))[5:10] + " " + t[:5] if len(days) > 1 else t, text))
        return Report(title=title or "Experiment report", subtitle=subtitle,
                      created=datetime.now().strftime("%b %d %Y, %H:%M").replace(" 0", " "),
                      lab=lab_name, simulated=simulated, summary=[p.strip() for p in summary.split("\n\n") if p.strip()],
                      runs=runs, log=log[-200:], notes=list(notes), references=list(references))

# ------------------------------------------------------------------ results, as every report and the digest read them


GENERAL = ("", "generic", "imported")   # recipes that say nothing of their own (analysis_recipes)


def material_of(analysis: Dict[str, Any]) -> str:
    """The material of the run's sample as its analysis recorded it ("" where none): a graphene gate sweep's kept fit
    names its x0 the Dirac point, as its automatic headline does (analysis_recipes.headline_name)."""
    ctx = analysis.get("context") if isinstance(analysis, dict) else None
    return str((ctx or {}).get("material") or "") if isinstance(ctx, dict) else ""


def recipe_of(analysis: Dict[str, Any]) -> str:
    """The run's experiment as its analysis told it (its recipe's name: cw_odmr, ramsey); "" where it says none."""
    got = analysis.get("recipe") if isinstance(analysis, dict) else None
    if not got and isinstance(analysis, dict) and isinstance(analysis.get("context"), dict):
        got = analysis["context"].get("type")
    return str(got or "")


def kept_lead(f: Dict[str, Any], recipe: str = "", material: str = "") -> str:
    """The parameter a kept fit is for, which heads a report: its first derived value (a graphene fit's mobility, a
    resonator's Q), else what its model is for (an exp_irf's tau: fitting.Model.must), else its first fitted one.
    recipe: the run's experiment (the analysis' recipe), whose headline decides where the fit says nothing of its own
    (an expression's numbers: Prof. Haines's '999.6 ± 0.4 bg' headed a gate sweep whose Dirac point is its x0), and
    where what it derives is another experiment's (a damped cosine's 'π time for Rabi' headed Erik's Ramsey, whose
    result is its frequency: round 5)."""
    return _lead(f, recipe, material)[0]


def _lead(f: Dict[str, Any], recipe: str = "", material: str = "") -> Tuple[str, str]:
    """kept_lead, and the name the run's recipe gives it where the recipe chose it ("detuning" for a Ramsey's f): a
    report heads with words, never a bare parameter's name (Erik: 'x1', round 5)."""
    from .. import fitting
    held = set(f.get("held") or [])
    params = [str(p) for p in f.get("params") or [] if p not in held]
    derived = [d for d in f.get("derived") or [] if isinstance(d, dict) and d.get("name")]
    title = ""
    from ..analysis_recipes import RECIPES
    if str(recipe or "") not in GENERAL and recipe in RECIPES:
        title = RECIPES[recipe].title.split()[0]
    foreign = [d for d in derived if title and re.search(r" for (?!%s\b)[A-Z]" % re.escape(title), str(d["name"]))]
    derived = [d for d in derived if d not in foreign]
    # a Rabi's π time, the pulse its next step uses, before its period (Erik's kept fit headed '632 ns period')
    derived.sort(key=lambda d: not str(d["name"]).startswith("π time"))
    maker = fitting.MODELS.get(str(f.get("model") or ""))
    must = list(maker().must) if maker is not None else []
    from ..analysis_recipes import headline_name
    heads = tuple((p, headline_name(recipe, n, material)) for p, n in RECIPES[recipe].headline) if title else ()

    def named(hit: str) -> Tuple[str, str]:   # a parameter's symbol by the name the recipe gives it (x0: Dirac point)
        for prefix, said in heads if re.fullmatch(r"\w+", hit) else ():
            want = result_name(prefix)
            if result_name(hit) == want or result_name(hit).startswith(want + " "):
                return hit, ("" if result_name(hit) == result_name(said) or hit == said else said)
        return hit, ""
    # what the fit derives as the experiment's own headline (a Ramsey's detuning, which fit(kind=...) gives beside its
    # period) leads as the run's recipe names it, as one another experiment's does (a Ramsey's kept fit headed with
    # its "period" once fitting gave its detuning)
    told = [d for d in derived if any(result_name(str(d["name"])) == result_name(said) for _, said in heads)]
    if title and (foreign or told or not (derived or must)):   # the fit's own lead is another experiment's, or none
        names = [str(d["name"]) for d in derived] + params
        for prefix, _ in heads:
            want = result_name(prefix)
            hit = next((n for n in names if result_name(n) == want or result_name(n).startswith(want + " ")), None)
            if hit:
                return named(hit)
    if derived:
        return named(str(derived[0]["name"]))
    return named(next((p for p in must if p in params), params[0] if params else ""))


def kept_order(fits: Sequence[Dict[str, Any]], accepted: Optional[str] = None,
               recipe: str = "") -> List[Dict[str, Any]]:
    """Fits kept with a run (newest first, as given) in the order reports show them, which the run's result reads its
    headline from: the accepted one first, then the newest the fit itself doesn't warn of (what heads where none is
    accepted: a person's newer model, never an older one that is tighter: review), then the others it doesn't warn of,
    then the rest, the most precise first (its lead's relative error), the newest among equals. Priya's power sweep
    gave its noisy -80 to -50 dBm rows' fits full tables and named the -40 to -20 dBm ones only (round 5)."""
    def precision(f: Dict[str, Any]) -> float:
        lead = kept_lead(f, recipe)
        for p, v, e, _, _ in kept_numbers(f):
            if p == lead and _numbers(v) and _numbers(e) and v:
                return abs(e / v)
        return float("inf")

    def warns(f: Dict[str, Any]) -> bool:
        return bool(f.get("failed")) or bool([w for w in f.get("warnings") or [] if w])
    newest = next((f for f in fits if f.get("name") != accepted and not warns(f)), None)
    return sorted(fits, key=lambda f: (f.get("name") != accepted, f is not newest, bool(f.get("failed")), warns(f),
                                       precision(f)))


def kept_chart(f: Dict[str, Any], fitting: Any) -> Chart:
    spec = f.get("spec") if isinstance(f.get("spec"), dict) else {}
    name, model = str(f.get("name") or "fit"), str(f.get("model") or "model")
    x_key, y_key = str(spec.get("x") or "x"), str(spec.get("y") or name)
    who = "kept " + _stamp(f.get("by"), f.get("account"), f.get("stored"))
    good = _goodness(f)
    failed = str(f.get("failed") or "")
    title = "Kept fit “%s”%s" % (name, " (failed)" if failed else "")
    xs, ys = fitting.kept_points(f)
    fx, fy = fitting.kept_curve(f)
    warns = [str(w) for w in f.get("warnings") or [] if w]
    return Chart(title, x_key, _spelled(str(f.get("x_unit") or "")), _spelled(str(f.get("y_unit") or "")),
                 [Series(y_key, xs, ys), Series("fit", fx, fy, fit=True)],
                 "%sDashed: the %s fit “%s”, %s%s.%s" % (
                     "Failed (%s): its numbers are no result. " % failed if failed else "", model, name, who,
                     "; %s %s" % good if good else "",
                     " The fit warns: %s." % "; ".join(dict.fromkeys(warned(w) for w in warns)) if warns else ""),
                 y_key=y_key,
                 reading=y_key)


def kept_numbers(f: Dict[str, Any]) -> List[Tuple[str, Any, Any, str, bool]]:
    """A kept fit's numbers as (name, value, error, unit, held): its parameters, then what it derived, each unit as
    Kelvin spells it (a fit asked in uV is in µV). Its table and, once it is accepted as the run's result, the run's
    analysis (runtime._fit_as_series) read them here alike: an accepted fit's table read 'A 5.59 ± 0.07 uV' beside
    its kept table's µV (round 4's review)."""
    held = set(f.get("held") or [])
    out = [(str(p), v, e, _spelled(u or ""), p in held)
           for p, v, e, u in zip(f.get("params") or [], f.get("values") or [], f.get("errors") or [], _param_units(f))]
    out += [(str(d["name"]), d.get("value"), d.get("error"), _spelled(str(d.get("unit") or "")), False)
            for d in f.get("derived") or [] if isinstance(d, dict) and d.get("name")]
    return out


def kept_named(f: Dict[str, Any], recipe: str = "", material: str = ""
               ) -> Tuple[str, List[Tuple[str, Any, Any, str, bool]]]:
    """A kept fit's numbers (kept_numbers) as every reader names them, and the name of its lead (kept_lead): that one by
    the name the run's recipe gives it beside its symbol ("detuning (f)", "Dirac point (x0)"). Its table (kept_table)
    and, once a person accepts it, the run's analysis (runtime._fit_as_series), which the accepted headline takes its
    number from, read them here alike: an accepted Ramsey fit headed 'π time for Rabi', its kept table 'detuning (f)'
    (review)."""
    lead, said = _lead(f, recipe, material)
    named = "%s (%s)" % (said, lead) if said else lead
    return named, [(named if p == lead else p, v, e, u, held) for p, v, e, u, held in kept_numbers(f)]


def given_rows(f: Dict[str, Any]) -> List[List[str]]:
    """The values a kept fit was given, never fitted (fitting.Model.knowns: a transmission resonator's line_dB, the
    power and attenuation of its photon number), each marked given: [name, value]. Reports, accepted results and the
    catalog showed Qi and n without what they rest on (0.3.62's review)."""
    return [[str(g.get("name")), _fit_value(g.get("value"), None, str(g.get("unit") or "")) + " (given)"]
            for g in f.get("given") or [] if isinstance(g, dict) and g.get("name")]


def kept_table(f: Dict[str, Any], recipe: str = "", material: str = "") -> Table:
    """A kept fit's values with their errors, what it warns of right under them, how good it is and its points (the
    headline's choosers read its lead and warnings: chart.weighed). recipe: the run's experiment (kept_lead)."""
    spec = f.get("spec") if isinstance(f.get("spec"), dict) else {}
    name, model = str(f.get("name") or "fit"), str(f.get("model") or "model")
    x_key = str(spec.get("x") or "x")
    who = "kept " + _stamp(f.get("by"), f.get("account"), f.get("stored"))
    good = _goodness(f)
    failed = str(f.get("failed") or "")
    title = "Kept fit “%s”%s" % (name, " (failed)" if failed else "")
    rows = [["failed", failed]] if failed else []
    kept: List[Optional[Tuple[float, Optional[float], str]]] = [None] * len(rows)
    lead, named = kept_named(f, recipe, material)   # by the recipe's name: "detuning (f)", "Dirac point (x0)"
    for p, v, e, u, held in named:   # its parameters, then what it derived
        rows.append([p, _fit_value(v, e, u) + (" (held)" if held else "")])
        kept.append(_kept_number(v, e, u))
    rows += given_rows(f)   # what its results rest on (a calibration, an attenuation), as fit_text shows it
    warns = [str(w) for w in f.get("warnings") or [] if w]
    rows += [["warning", w] for w in warns]   # beside the numbers it questions, never only in the chat
    rows += [["note", str(n)] for n in f.get("notes") or [] if n]   # what a photon number assumes
    if good:
        rows.append(list(good))
    window = ["where %s" % spec["where"]] if spec.get("where") else []
    if isinstance(spec.get("x_range"), list):   # [low, high], either end open
        lo, hi = (list(spec["x_range"]) + [None, None])[:2]
        xu = str(f.get("x_unit") or "")   # in x's unit, both ends: as its axis reads
        ends = range_ends(float(lo), float(hi), xu) if _numbers(lo) and _numbers(hi) else (
            si(lo, xu) if _numbers(lo) else "its start", si(hi, xu) if _numbers(hi) else "its end")
        window.append("%s from %s to %s" % ((x_key,) + tuple(ends)))
    rows.append(["points", "%s%s" % (f.get("n", 0), " (%s)" % "; ".join(window) if window else "")])
    kept += [None] * (len(rows) - len(kept))
    # key: the reading it fitted, which the run's issues may question (its points lag: chart.questioned)
    return Table(["Quantity", "Value"], rows, "%s vs %s: %s fit, %s" % (title, x_key, model, who), kept=name,
                 lead=lead, warnings=warns, key=str(spec.get("y") or ""), numbers=kept, x=x_key)


def readings_not_results(lab: Any, meta: Dict[str, Any], plan: Any, measures: Sequence[Dict[str, Any]]) -> List[str]:
    """The readings of a run that are no result of it (chart.weighed's guards, which lead only where it has nothing
    else), decided here for every report and the digest: its guards, the read-backs of what it set, swept or moved
    with a sweep, and any reading a card names as a setting's read-back (a magnet's B_actual under a field the run
    held: '-874 mT mean' led Tomás's laser test, round 3). lab: for the cards (None: its recorded guards alone)."""
    from ..analysis import card_readbacks
    out = [str(g) for g in meta.get("guards") or [] if g]
    if lab is None:
        return out
    plan = plan if isinstance(plan, dict) else {}
    keys: List[str] = []
    for part in ("setup", "sweep", "sets"):
        if isinstance(plan.get(part), dict):
            keys += [str(k) for k in plan[part]]
    for spec in (plan.get("sweep") or {}).values() if isinstance(plan.get("sweep"), dict) else ():
        if isinstance(spec, dict) and isinstance(spec.get("with"), dict):
            keys += [str(k) for k in spec["with"]]
    for key in dict.fromkeys(keys):
        try:
            readback = getattr(lab.resolve(key)[1], "readback", None)
        except Exception:   # a name that is no setting of this lab
            continue
        if readback and "." in key:
            out.append("%s.%s" % (key.split(".")[0], readback))
    try:
        out += list(card_readbacks(lab, [m for m in measures if isinstance(m, dict) and m.get("key")]).values())
    except Exception:   # a lab without the run's cards: its own guards and read-backs
        pass
    return list(dict.fromkeys(out))


SUPERSEDED = "an accepted fit a later accepted one replaced"


def _gives(s: Dict[str, Any]) -> Optional[Tuple[str, str, str]]:
    """What an accepted series gives as the run's result: its first result's name (a kept fit's lead, tau, or its
    recipe's name for it: 'decay time (tau)'), the model fitted and what it was told against; None where it gives no
    number."""
    results = s.get("results") if isinstance(s.get("results"), list) else []
    first = results[0] if results and isinstance(results[0], dict) else None
    if first is None or not first.get("name"):
        return None
    fit = s.get("fit") if isinstance(s.get("fit"), dict) else {}
    return str(first["name"]), str(fit.get("model") or ""), str(s.get("x") or "")


def _same(a: Optional[Tuple[str, str, str]], b: Optional[Tuple[str, str, str]]) -> bool:
    """Two accepts give one result: told against the same setting, by one name (chart.one_result) or of one model (the
    automatic analysis' exponential of scan 1 and fit_run's exponential of the average: their leads are one tau)."""
    return a is not None and b is not None and a[2] == b[2] and (one_result(a[0], b[0]) or bool(a[1]) and a[1] == b[1])


def standing(analysis: Dict[str, Any]) -> Dict[str, Any]:
    """A run's analysis with only the latest accept of each result standing as the run's accepted result: a series
    accepted earlier is superseded by a later accept that gives the same result (_same: its tau against the same delay,
    another column's or an expression's, by the automatic analysis or fit_run), its stamp kept, and never reads as the
    run's result again; an accept of
    another quantity (a gate's leakage slope after the Dirac point) leaves it standing. Kenji's report gave two
    'accepted' taus for one run, the scan-1 fit he had replaced by the average's (round 4); an accept of smu.I's slope
    once marked the accepted Dirac point superseded (review). The fit kept with the run that a superseded series is
    (accepted_fit) is no longer the run's accepted result either. Every reader of a run's results comes here: the run's
    result, its report's tables and plots, the device and master reports, the catalog."""
    series = analysis.get("series") if isinstance(analysis, dict) else None
    accepted = [s for s in series or [] if isinstance(s, dict) and isinstance(s.get("accepted"), dict)]
    if len({str(s["accepted"].get("at") or "") for s in accepted}) < 2:
        return analysis

    def at(s: Dict[str, Any]) -> str:
        return str(s["accepted"].get("at") or "")
    out = []
    for s in series:
        gives = _gives(s) if any(s is a for a in accepted) else None
        if gives is not None and any(at(t) > at(s) and _same(_gives(t), gives) for t in accepted):
            acc = s["accepted"]
            s = {k: v for k, v in s.items() if k != "accepted"}
            s["superseded"] = acc
        out.append(s)
    got = dict(analysis, series=out)
    fit = got.get("accepted_fit") if isinstance(got.get("accepted_fit"), dict) else None
    if fit is not None and fit.get("name") in superseded_fits(got):   # its series replaced: never accepted beside it
        got.pop("accepted_fit")
    return got


def superseded_fits(analysis: Dict[str, Any]) -> List[str]:
    """The fits kept with the run (fit_run) that an accept made its result and a later accept replaced (standing)."""
    return [str((s.get("fit") or {}).get("name")) for s in analysis.get("series") or []
            if isinstance(s, dict) and isinstance(s.get("superseded"), dict) and isinstance(s.get("fit"), dict)
            and (s.get("fit") or {}).get("name")]


Span = Tuple[float, float]


def reached(card: Dict[str, Any], meta: Dict[str, Any], plan: Any) -> Tuple[Dict[str, Span], Dict[str, Span]]:
    """What a run's sweeps took the sample to, decided here for the device report's ranges, a run's report and its
    slides: ({setting: (lowest, highest) reached}, {setting: (lowest, highest) planned but not reached}). Reached:
    its own points (the card's swept columns), the place a guard stopped it (analysis.trip_of: a gate that tripped
    at -12.05 V on its way to -15 V reached -12.05 V), and for a finished run every value its plan stepped; never a
    stopped run's plan. Mei's device report said smu.V -15 V to 15 V for a run that stopped at -12.05 V with no
    point (round 4)."""
    from ..analysis import _base, trip_of
    planned: Dict[str, Span] = {}
    try:
        from ..plans import load_plan
        for key, values in load_plan(plan if isinstance(plan, dict) else {}).swept_settings():
            vals = [float(v) for v in values if _numbers(v)]
            if vals:
                planned[str(key)] = (min(vals), max(vals))
    except Exception:   # a plan that can't be read again: its points alone
        pass
    got: Dict[str, List[float]] = {}
    units = reached_units(card, meta)
    for a in card.get("swept") or [] if isinstance(card, dict) else []:
        if isinstance(a, dict) and _numbers(a.get("min")) and _numbers(a.get("max")):
            got.setdefault(str(a.get("key")), []).extend([float(a["min"]), float(a["max"])])
    done = meta.get("status") == "done"
    if done:   # every value it stepped was set, a with: or sets: setting's too
        for key, (lo, hi) in planned.items():
            got.setdefault(key, [lo, hi])
    trip = trip_of(meta) if not done else None
    if trip and trip.get("drive") and _numbers(trip.get("at")) and str(trip["drive"]) in units:
        # the trip's place is in its base unit (W), a setting's in its own (a setup's laser.power in mW, no column):
        # a drive whose unit the run never kept is left out, never said 1000 times off
        drive = str(trip["drive"])
        factor, _ = _base(units[drive])
        got.setdefault(drive, []).append(float(trip["at"]) / factor)
    out = {k: (min(v), max(v)) for k, v in got.items() if v}
    short: Dict[str, Span] = {}
    if not done:
        for key, (lo, hi) in planned.items():
            seen = out.get(key)
            tol = 1e-9 * max(abs(lo), abs(hi), 1e-30)
            if seen is None or lo < seen[0] - tol or hi > seen[1] + tol:
                short[key] = (lo, hi)
    return out, short


def setup_reached(setup: Dict[str, Any], meta: Dict[str, Any], ranges: Dict[str, Span]) -> Dict[str, Any]:
    """The plan's setup values a run reached, for the device report's ranges: every one once its setup was all set
    (the run notes its setup then: RunEngine), so any run with a point; a run stopped while setting up, those set
    before the drive a guard stopped it on, none where a person stopped it (how far it got isn't known: a person's
    Stop once counted a gate the run never set). A setting whose place reached gives (where a guard stopped it) is
    said there alone."""
    setup = dict(setup)
    if meta.get("status") == "done" or meta.get("points"):
        return setup
    if not meta.get("setup"):
        from ..analysis import trip_of
        trip = trip_of(meta)
        drive = str(trip.get("drive") or "") if trip else ""
        keys = list(setup)
        setup = {k: setup[k] for k in keys[:keys.index(drive)]} if drive in setup else {}
    for key in ranges.keys() & setup.keys():
        setup.pop(key)
    return setup


def reached_units(card: Dict[str, Any], meta: Dict[str, Any]) -> Dict[str, str]:
    """The unit each setting reached gives is in, for every writer that says it: a swept column's own (t in s, which
    no instrument has), else the drive's as the run recorded it (meta units: a setup's laser.power in mW)."""
    kept = meta.get("units") if isinstance(meta, dict) and isinstance(meta.get("units"), dict) else {}
    units = {str(k): u for k, u in kept.items() if isinstance(u, str)}
    for a in card.get("swept") or [] if isinstance(card, dict) else []:
        if isinstance(a, dict) and a.get("key"):
            units[str(a["key"])] = str(a.get("unit") or "")
    return units


def runnotes_flag(folder: Path) -> str:
    """The flag a person set on a run (bad, check, key; "" for none): a run flagged bad or to check heads nothing."""
    try:
        from .. import runnotes
        return runnotes.flag_of(runnotes.standing(runnotes.read(folder)))
    except Exception:   # notes that can't be read: no flag
        return ""


def results_tables(analysis: Dict[str, Any], columns: Optional[Dict[str, Any]] = None,
                   imported: bool = False) -> List[Table]:
    """A run's analysis as results tables, as every report shows them and the headline's choosers read them
    (chart.weighed). columns: the run's, to tell a file's clock from a sweep: a slope or a curvature against an
    imported clock is no result of the sample (Okafor's '(2.362 ± 0.002)e-7 Ohm/s² curvature' against a partner lab's
    timestamps headed her report)."""
    from ..analysis import spread_column
    columns = columns or {}
    clocks = {str(a.get("key")) for a in columns.get("axes") or [] if isinstance(a, dict) and a.get("unit") == "s"
              and (a.get("kind") == "imported" or imported)}
    # the run's columns, to tell an uncertainty beside the column it is of (sigma_x beside x) from a result (sigma_xy)
    keys = [str(c.get("key")) for part in ("axes", "measures") for c in columns.get(part) or []
            if isinstance(c, dict) and c.get("key")] + [str(s.get(k)) for s in analysis.get("series") or []
                                                         for k in ("x", "y") if s.get(k)]
    tables: List[Table] = []
    by_y: Dict[str, List[Dict[str, Any]]] = {}
    for s in analysis.get("series") or []:
        if s.get("results"):   # a reading its chain names by its name, as its plot (R_xx in kΩ, not lockin.X)
            by_y.setdefault(s.get("name") or s["y"], []).append(s)
    for y, series in by_y.items():
        if len(series) == 1 and not series[0].get("group"):
            s = series[0]
            r2 = (s.get("fit") or {}).get("r2") if isinstance(s.get("fit"), dict) else None
            why = "a %s against the clock" % ("curvature" if s.get("kind") == "quadratic" else "slope") \
                if s.get("kind") in ("linear", "quadratic") and s.get("x") in clocks else \
                SPREAD_WHY if spread_column(s["y"], keys) else ""
            gone = isinstance(s.get("superseded"), dict)   # accepted once, replaced by a later accept (standing)
            # what the analysis says of this curve goes beside its numbers, in every table that shows them: an
            # under-resolved line's 'Q loaded 6806 ± 16' stood alone in its table, the caveat only in the prose (Aisha)
            said = list(dict.fromkeys(str(w) for w in list(s.get("flags") or []) + list(s.get("warnings") or [])
                                      if w))
            # a fit kept with the run that is its result (analyze_run with accept) warns where its numbers head; a
            # model asked for that doesn't describe it says why first (such a table heads nothing: not_a_headline)
            why_not = [["no fit", str(s["why"])]] if s.get("why") else []
            tables.append(Table(["Quantity", "Value"],
                                why_not + [[r["name"], numbers.result(r)] for r in s["results"]] +
                                [[CAVEAT, w] for w in said],
                                ("%s vs %s (%s)" % (y, s.get("x") or "", s.get("kind", "")) if s.get("x") else y)
                                + (", the accepted fit" if s.get("accepted") else
                                   ", accepted earlier, superseded by a later accept" if gone else ""),
                                r2=float(r2) if _numbers(r2) else None, key=s["y"],
                                excluded=SUPERSEDED if gone else why,
                                warnings=[str(w) for w in s.get("warnings") or [] if w],
                                numbers=[None] * len(why_not) + [
                                    _kept_number(r.get("num"), r.get("err"), str(r.get("unit") or ""), False)
                                    if r.get("num") is not None else None for r in s["results"]] +
                                [None] * len(said),
                                x=str(s.get("x") or "")))
            continue
        # a result at the other sign of the same point is one column: Tomás's "change at magnet.B = 2 T" was
        # blank for the rows whose fit gave it at -2 T (2026-12-22)
        def column(name: str) -> str:
            return re.sub(r"= -(?=\d)", "= ", name)
        # each row's own main result first (a parabola's change across the sweep, another model's first), then the
        # results most rows give: a gate map whose rows had two models showed 'smu.V = 0 V — — — —' under the first
        # rows' mean, noise and drift (Tomás, round 5)
        def main(s: Dict[str, Any]) -> str:
            got = [str(r["name"]) for r in s["results"]]
            return next((n for n in got if s.get("kind") == "quadratic" and n.startswith("change at ")),
                        next((n for n in got if n not in numbers.SECONDARY), got[0]))
        names: List[str] = []
        for s in series:
            if column(main(s)) not in [column(n) for n in names]:
                names.append(main(s))
        count: Dict[str, int] = {}
        first: Dict[str, str] = {}
        for s in series:
            for r in s["results"]:
                count[column(r["name"])] = count.get(column(r["name"]), 0) + 1
                first.setdefault(column(r["name"]), r["name"])
        names += sorted((first[c] for c in count if c not in [column(n) for n in names]),
                        key=lambda n: -count[column(n)])   # stable: in the order the rows give them
        names = names[:max(4, min(6, len({column(main(s)) for s in series})))]
        rows = []
        kept = [s for _, s in drawn_groups(list(enumerate(series)))]   # spread, the first and last row always
        for s in kept:
            values = {column(r["name"]): (numbers.result(r) + ("" if r["name"] in names else " (%s)" % (
                r["name"].split(" ", 2)[-1] if r["name"].startswith("change at ") else r["name"])))
                for r in s["results"]}
            label = str(s.get("group") or "")
            if s.get("why"):   # a row a model asked for doesn't describe says why beside it (a bare "—" said nothing)
                label = "%s (no fit: %s)" % (label, s["why"]) if label else "no fit: %s" % s["why"]
            rows.append([label] + [values.get(column(n), "—") for n in names])
        if len(series) > len(kept):   # said, never cut silently (Priya), with the rows it leaves out (Tomás)
            left = [str(s.get("group") or "") for s in series if all(s is not k for k in kept)]
            rows.append(["… %d more: %s (run.h5 has them)" % (len(left), ", ".join(left[:4]) + (
                " …" if len(left) > 4 else ""))] + [""] * len(names))
        first = series[0]
        tables.append(Table([""] + names, rows, "%s vs %s (%s)" % (y, first.get("x") or "", first.get("kind", "")),
                            key=first["y"], excluded=SPREAD_WHY if spread_column(first["y"], keys) else ""))
    return tables


def pick_runs(runs_dir: Path, runs: Optional[Sequence[str]] = None, day: str = "", last: int = 0) -> List[str]:
    """Run ids, oldest first: the ones named, the ones from a day (YYYY-MM-DD, today, yesterday), or the last N."""
    every = sorted(d.name for d in runs_dir.iterdir() if d.is_dir()) if runs_dir.exists() else []
    if runs:
        missing = [r for r in runs if r not in every]
        if missing:
            raise KeyError("no run %s" % ", ".join(repr(m) for m in missing))
        return sorted(dict.fromkeys(runs))
    if day:
        word = day.strip().lower()
        if word in ("today", "yesterday"):
            d = date.today() - timedelta(days=1 if word == "yesterday" else 0)
        else:
            try:
                d = date.fromisoformat(word)
            except ValueError:
                raise ValueError("day must be YYYY-MM-DD, today or yesterday")
        return [r for r in every if r.startswith(d.strftime("%Y%m%d"))]
    if last:
        return every[-int(last):]
    return []
