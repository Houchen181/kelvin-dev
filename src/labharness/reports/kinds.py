"""The three structured reports: scan (one run), device (one sample) and project (the master report).

Each is built from what Kelvin already keeps, with no model call: run folders (meta.json, analysis.json, plan.yaml,
data), the lab record, the project's notes and reading list. The outlines are fixed (see document.py)."""
from __future__ import annotations

import json
import math
import re
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import yaml

from ..agent.approval import actor_text
from ..cards import num
from . import numbers
from .chart import Chart, Series, Table
from .collect import NOT_KNOWN, planned_of, points_text, reached, reached_units, setup_reached, when_measured
from .document import Document, Section
from .model import RunPart
from .result import Finding, RunResult, build, key_numbers, measurement, of_run, run_result

# what the scan report points to for everything it leaves out, in this order
FILE_NOTES = {"run.h5": "every point, trace and camera frame, every instrument setting at the start and the end, "
                        "the plan and the fits in full (HDF5)",
              "record.bin": "every point so far (it becomes run.h5)"}


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _day(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%b %d %Y").replace(" 0", " ")
    except (TypeError, ValueError):
        return "?"


def _stamp(iso: str) -> str:
    """The day and time data was taken: Nov 15 2026 08:06."""
    try:
        t = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return "?"
    return "%s %d %d %s" % (t.strftime("%b"), t.day, t.year, t.strftime("%H:%M"))


def _clipped(text: str, most: int) -> str:
    """text cut at a word to at most `most` characters, with "…"."""
    text = str(text)
    return text if len(text) <= most else text[:most - 1].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"


def _first_sentence(text: str) -> str:
    text = (text or "").strip()
    return (text.split(". ")[0].rstrip(".") + ".") if text else ""


def safe_name(text: str) -> str:
    """A folder or file name from a project or device name: letters, digits, . _ - only."""
    return re.sub(r"[^\w.-]+", "_", str(text or "").strip()).strip("._")[:60] or "unnamed"


_NUM = re.compile(r"^\(?\s*([-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?)\s*(?:±\s*([\d.]+(?:e[-+]?\d+)?))?\s*\)?(e[-+]?\d+)?\s*(.*)$", re.I)
_PREFIX = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12}


def result_number(r: Dict[str, Any]) -> Tuple[Optional[float], Optional[float], str]:
    """A fit result's value, error and unit; older runs only kept the formatted text, so read it back."""
    if r.get("num") is not None:
        return float(r["num"]), (float(r["err"]) if r.get("err") is not None else None), str(r.get("unit") or "")
    m = _NUM.match(str(r.get("value") or "").strip())
    if not m:
        return None, None, ""
    value, err, exp, unit = float(m.group(1)), float(m.group(2)) if m.group(2) else None, m.group(3), m.group(4).strip()
    if exp:
        scale = 10 ** int(exp[1:])
        value, err = value * scale, (err * scale if err is not None else None)
    if len(unit) > 1 and unit[0] in _PREFIX and unit[1:] in ("V", "A", "Hz", "T", "K", "s", "W", "Ohm", "Ω", "F"):
        f = _PREFIX[unit[0]]
        value, err, unit = value * f, (err * f if err is not None else None), unit[1:]
    return value, err, unit


@dataclass
class Digest:
    """What device and master reports need from one run, read without its data points."""
    run_id: str
    plan: str
    status: str
    started: str
    finished: str
    points: str
    operator: str
    reason: str
    project: Optional[str]
    project_name: str
    device: Optional[str]
    device_name: str
    assessment: str
    next: str
    issues: List[str] = field(default_factory=list)
    results: List[Dict[str, Any]] = field(default_factory=list)       # y, group, name, value, num, err, unit
    ranges: Dict[str, Tuple[float, float]] = field(default_factory=dict)   # what its sweeps reached (collect.reached)
    planned: Dict[str, Tuple[float, float]] = field(default_factory=dict)  # what a stopped run planned, not reached
    setup: Dict[str, Any] = field(default_factory=dict)
    units: Dict[str, str] = field(default_factory=dict)   # its columns' units, as the run recorded them
    queue: Optional[Dict[str, Any]] = None
    attributed: bool = False         # the run recorded its project (runs before Kelvin 0.3.5 did not)
    lab: str = ""
    simulated: bool = True
    protection: List[str] = field(default_factory=list)   # the device protection in force while it ran, in words
    tables: List[Table] = field(default_factory=list)     # its results as reports show them, kept fits too
    guards: List[str] = field(default_factory=list)       # its guards and read-backs: no results of their own
    settling: List[str] = field(default_factory=list)     # read-backs of what it held, still settling
    flag: str = ""                                        # a person's flag on it (bad, check, key)
    used: List[str] = field(default_factory=list)         # the instruments its plan names
    result: Optional[RunResult] = None                    # its RunResult (reports.result), as every report renders it
    # when its data were measured (collect.when_measured): "" for an import whose file says none; None: its start
    measured: Optional[str] = None
    plan_text: str = ""
    # its settings and readings at the start (RunPart.state): what tells runs of one measurement apart (differing)
    state: Dict[str, Tuple[Any, ...]] = field(default_factory=dict)

    @property
    def at(self) -> str:
        """When it was measured (ISO), as a report's run part has it (RunPart.at): "" where not known."""
        return self.started if self.measured is None else self.measured

    @property
    def day(self) -> str:
        return self.at[:10]

    @property
    def when(self) -> str:
        """The day it was measured, as indexes say it; "not known" for an import whose file says none (never the day
        it was imported: Kenji, round 5)."""
        return _day(self.at) if self.at else NOT_KNOWN

    @property
    def stamp(self) -> str:
        """The day and time it was measured (_stamp), "not known" alike."""
        return _stamp(self.at) if self.at else NOT_KNOWN

    @property
    def ok(self) -> bool:
        return self.status == "done"

    def outcome(self) -> RunResult:
        """Its result (reports.result: the one its record gives every report and the digest)."""
        if self.result is None:
            self.result = build(self.tables, self.guards, self.settling, self.status, self.flag, self.issues,
                                self.used, run_id=self.run_id, plan=self.plan, assessment=self.assessment,
                                step=self.next, ended=self.reason)
        return self.result

    def headlines(self) -> List[Tuple[str, str, str, float]]:
        """Its numbers that may head a device or master report, the headline first (its RunResult's)."""
        return self.outcome().picks()

    def chosen(self) -> List[Finding]:
        """Its numbers its result lets head a report, in its order, never a guard's alone nor a kept fit's (not among
        its results): what the device report follows across scans and the master report compares across devices.
        They took every result once: an error column's slope, a read-back's '0 T' and a run flagged bad (round 3)."""
        return [f for f in self.outcome().heads if f.weight >= 0 and f.source != "kept"]

    def key_result(self) -> str:
        """Its key result in an index, as a report's runs table and the digest give it (RunResult.key_result).
        Priya's index cited a noise row's 'mean -33.04 ± 0.15 dB' and a read-back's 'largest difference from the set
        value 0 T' (round 3)."""
        return self.outcome().key_result()


def digest(run_dir: Path, lab: Any = None) -> Optional[Digest]:
    """What device and master reports need from one run. lab: for its cards, to tell the readings that are no result
    of it (collect.readings_not_results)."""
    from .. import rundata
    try:
        rec = rundata.load(run_dir, with_rows=False)
    except (KeyError, OSError, ValueError):
        return None
    meta = rec.meta
    if not meta or meta.get("status") in (None, "running"):
        return None
    analysis = rec.analysis or {}
    try:
        plan = yaml.safe_load(rec.plan_text) or {}
    except yaml.YAMLError:
        plan = {}
    try:   # what its sweeps took the sample to, never what a stopped run's plan asked (collect.reached)
        card = rundata.card(run_dir)
    except Exception:   # a card that can't be read: its plan's, for a finished run alone
        card = {}
    ranges, short = reached(card, meta, plan)
    setup = setup_reached({str(k): v for k, v in (plan.get("setup") or {}).items()}
                          if isinstance(plan.get("setup"), dict) else {}, meta, ranges)
    units = {k: u for k, u in reached_units(card, meta).items() if k in ranges or k in short or k in setup}
    results = []
    for s in analysis.get("series") or []:
        for r in s.get("results") or []:
            value, err, unit = result_number(r)
            results.append({"y": s.get("y"), "group": s.get("group"), "name": r.get("name"), "value": r.get("value"),
                            "num": value, "err": err, "unit": unit})
    # its result as every report renders it (reports.result): its headline, chosen once, the fits kept with it too
    res = of_run(run_dir, lab, rec)
    axes = (rec.columns or {}).get("axes") or []
    try:   # what tells it from the device's other runs of its measurement (result.differing), as a report's run part
        from .collect import Collector
        state = Collector(run_dir.parent, lab, lambda r: None, lambda: [], lambda e: "")._state(
            (rec.snapshots or {}).get("start") or {}, plan if isinstance(plan, dict) else {})
    except Exception:   # a lab without its cards: its trends go by time alone
        state = {}
    return Digest(run_id=run_dir.name, plan=str(plan.get("plan") or meta.get("plan") or run_dir.name.split("-", 2)[-1]),
                  status=str(meta.get("status") or "unfinished"), started=str(meta.get("started") or ""),
                  finished=str(meta.get("finished") or ""),
                  points=points_text(meta.get("points", "?"), planned_of(meta, plan)),
                  operator=actor_text(meta.get("operator")), reason=str(meta.get("reason") or ""),
                  project=meta.get("project"), project_name=str(meta.get("project_name") or "General"),
                  device=meta.get("device"), device_name=str(meta.get("device_name") or ""),
                  assessment=res.told, next=res.next, issues=list(res.issues), results=results, ranges=ranges,
                  setup=setup, planned=short,
                  units=dict({k: u for k, u in units.items() if u}, **{
                      str(c.get("key")): str(c.get("unit") or "") for c in (rec.columns or {}).get("axes", []) +
                      (rec.columns or {}).get("measures", []) if isinstance(c, dict) and c.get("unit")}),
                  queue=meta.get("queue"),
                  attributed="project" in meta, lab=str(meta.get("lab") or ""),
                  simulated=bool(meta.get("simulated", True)),
                  protection=[str(x) for x in meta.get("protection") or [] if x],
                  tables=res.tables, flag=res.flag, result=res,
                  measured=when_measured(meta, str((axes[-1] or {}).get("key") or "") if axes else ""),
                  plan_text=rec.plan_text or "", state=state,
                  used=sorted(set(re.findall(r"(?<![\w.])([A-Za-z_]\w*)\.\w", rec.plan_text or ""))))


def _period(ds: Sequence[Digest]) -> str:
    days = sorted(d.day for d in ds if d.day)
    if not days:
        return "no scans yet"
    first, last = _day(days[0]), _day(days[-1])
    return first if first == last else "%s to %s" % (first, last)


def _outcomes(ds: Sequence[Digest]) -> str:
    c = Counter("finished" if d.ok else "stopped" if d.status == "aborted" else d.status for d in ds)
    return ", ".join("%d %s" % (n, k) for k, n in c.most_common())


def _named(chart: Chart, prefix: str) -> Chart:
    return Chart("%s: %s" % (prefix, chart.title), chart.x_key, chart.x_unit, chart.y_unit, chart.series, chart.caption,
                 y_key=chart.y_key)


SECONDARY = numbers.SECONDARY


def _trends(ds: Sequence[Digest], limit: int = 4) -> Tuple[List[Chart], List[str]]:
    """A fitted quantity followed across repeated scans of the same measurement, whatever each plan was called
    (result.measurement: its reading, the result, what it was told against, the kind of curve: Mei's dirac_sweep and
    dirac_sweep_day2 measured one Dirac point, round 3); the main results first (centre, width, slope, time
    constants), not backgrounds or noise; only those its RunResult lets head a report (Digest.chosen: finished, not
    flagged, no uncertainty column, read-back or no-signal level). Runs that differ by a condition (result.differing:
    a temperature, a field, a gate) are told against it (result.across), never as repeats drifting over time: Hana's
    2 K and 8 K MR runs read 'a change of -298.0 Ω (2 scans)' plotted against the time between them (round 5); an
    import whose file says no date is in no time trend."""
    from .result import across
    charts, lines = [], []
    told = set()
    done = [d for d in sorted(ds, key=lambda d: d.started) if d.ok]
    for story in across(done, most=4):
        told.update(story.runs)
        for chart in story.charts:   # each result against the condition (a digest has no curve to overlay)
            if len(charts) < limit and not (story.overlaid and chart is story.charts[-1]):
                charts.append(_named(chart, ", ".join(dict.fromkeys(story.plans))))
        short = story.condition.split(".", 1)[-1]
        for name, found in story.rows:
            got = [(at, f) for (_, at), f in zip(story.at, found) if f is not None]
            lines.append("%s, %s %s against %s: %s (%d runs told against their %s, not as repeats over time)." % (
                ", ".join(dict.fromkeys(p for p, f in zip(story.plans, found) if f is not None)), got[0][1].label,
                name, short,
                "; ".join("%s at %s" % (f.text, at) for at, f in got), len(got), short))
    series: "OrderedDict[Tuple[Any, ...], List[Tuple[datetime, float, str, Optional[float]]]]" = OrderedDict()
    plans: Dict[Tuple[Any, ...], List[str]] = {}
    names: Dict[Tuple[Any, ...], Tuple[str, str]] = {}
    for d in done:
        if d.run_id in told or not d.at:
            continue
        try:
            when = datetime.fromisoformat(d.at)
        except ValueError:
            continue
        for f in d.chosen():
            if f.value is None or not math.isfinite(f.value) or f.name in SECONDARY:
                continue
            key = measurement(f)
            series.setdefault(key, []).append((when, f.value, f.unit, f.error))
            plans.setdefault(key, [])
            if d.plan not in plans[key]:
                plans[key].append(d.plan)
            names.setdefault(key, (f.label, key[1]))
    for key, pts in series.items():
        if len(pts) < 2 or len(charts) >= limit:
            continue
        plan, (y, name) = ", ".join(plans[key]), names[key]
        t0 = pts[0][0]
        span = (pts[-1][0] - t0).total_seconds()
        scale, unit_t = (60.0, "min") if span < 2 * 3600 else (3600.0, "h") if span < 3 * 86400 else (86400.0, "d")
        xs = [(t - t0).total_seconds() / scale for t, _, _, _ in pts]
        charts.append(Chart("%s: %s %s" % (plan, y, name), "time since %s" % t0.strftime("%b %d %H:%M").replace(" 0", " "),
                            unit_t, pts[-1][2], [Series(name, xs, [v for _, v, _, _ in pts])], "%d scans" % len(pts)))
        # rounded, the first and last values often read the same: the change says how far it moved
        (_, first, unit, e0), (_, last, _, e1) = pts[0], pts[-1]
        err = math.hypot(e0, e1) if all(isinstance(e, (int, float)) and math.isfinite(e) for e in (e0, e1)) \
            else None
        scale = numbers.prefixed(max(abs(first), abs(last)), unit)   # the two values in one unit; the change in its own
        lines.append("%s, %s %s: %s, then %s; a change of %s (%d scans)." % (
            plan, y, name, numbers.shown(first, e0, unit, scale), numbers.shown(last, e1, unit, scale),
            numbers.shown(last - first, err, unit), len(pts)))
    return charts, lines


def _key_numbers(ds: Sequence[Digest], n: int = 6) -> List[Tuple[str, str]]:
    """The key numbers of the latest scan of each measurement that may head one (Digest.outcome's: finished, not
    flagged, its numbers no read-back's, no-signal mean, uncertainty column or clock curvature: Mei's device report
    headed a dead sweep's '300 ± 400 pV mean', Priya's master report a noise row's mean and an error column's slope),
    the most frequent measurement first: each one's main result (a kept fit's first), then their others. A scan's
    measurement is its headline's (result.measurement), whatever its plan was called: gate_sweep_D7 and
    gate_sweep_D7_day2 are one, its latest scan's numbers its key numbers. Tiled by result.key_numbers, as a runs
    report's: each run's value of a result once, named by the fit that gives it, and one result at one point only (a
    device report tiled a kept fit's tau beside the automatic one, and a change at 2 T beside one at ±1 T: review)."""
    latest: Dict[Tuple[Any, ...], Digest] = {}
    count: Counter = Counter()
    for d in sorted(ds, key=lambda d: d.started):
        top = [f for f in d.outcome().heads if f.weight >= 0]   # a guard's alone is no device's key number
        if top:
            latest[measurement(top[0])] = d
            count[measurement(top[0])] += 1
    return key_numbers([(latest[key].plan, latest[key].outcome()) for key, _ in count.most_common()], n)


def _scans(ds: Sequence[Digest]) -> str:
    return "%d scan%s (%s)" % (len(ds), "" if len(ds) == 1 else "s", _outcomes(ds)) if ds else "no scans yet"


def _not_reached(ds: Sequence[Digest], unit_of: Optional[Callable[[str], str]] = None) -> List[str]:
    """The scans that planned more than they reached (a sweep its guard stopped), each with what it planned and where
    it got: said under the ranges, never counted in them (Mei, round 4)."""
    from ..cards import si
    from ..units import range_text
    out = []
    for d in sorted(ds, key=lambda d: d.started):
        for key, (lo, hi) in sorted(d.planned.items()):
            try:
                unit = d.units.get(key) or (unit_of(key) if unit_of is not None else "") or ""
            except (KeyError, ValueError):
                unit = ""
            got = d.ranges.get(key)
            where = ("it reached %s" % (range_text(got[0], got[1], unit, " to ") if got[0] != got[1] else
                                        si(got[0], unit))) if got else "it reached none of it"
            out.append("%s, %s (%s): planned %s %s; %s." % (_day(d.started), d.plan, d.status, key,
                                                           range_text(lo, hi, unit, " to "), where))
    return out[:12]


def _ranges(ds: Sequence[Digest], unit_of: Optional[Callable[[str], str]] = None) -> Table:
    """The lowest and highest value of each setting swept or set, each with its unit (Mei's device report read
    'smu.compliance_I 1e-08 1': no unit on either): the run's own record of it, else this lab's (unit_of); to the
    figures that tell them apart (units.range_ends: never 2.87 GHz beside 2.87 GHz). The values its scans reached
    (Digest.ranges: collect.reached), never a stopped scan's plan (_not_reached says those)."""
    from ..units import range_ends
    seen: Dict[str, List[float]] = {}
    count: Counter = Counter()
    unit: Dict[str, str] = {}
    for d in ds:
        for key, (lo, hi) in d.ranges.items():
            seen.setdefault(key, []).extend([lo, hi])
            count[key] += 1
        for key, v in d.setup.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                seen.setdefault(key, []).append(float(v))
                count[key] += 1
        for key, u in d.units.items():
            unit.setdefault(key, u)
    for key in seen:
        if not unit.get(key) and unit_of is not None:
            try:
                unit[key] = unit_of(key) or ""
            except (KeyError, ValueError):
                pass
    rows = [[k] + list(range_ends(min(v), max(v), unit.get(k) or "")) + [str(count[k])]
            for k, v in sorted(seen.items())]
    return Table(["Quantity", "Lowest", "Highest", "Scans"], rows, "Swept or set")


def _index(ds: Sequence[Digest], with_device: bool, limit: int = 300) -> Table:
    header = ["Date", "Device", "Measurement", "Status", "Key result", "Run"] if with_device else \
        ["Date", "Measurement", "Status", "Key result", "Run"]
    rows = []
    for d in sorted(ds, key=lambda d: d.started, reverse=True)[:limit]:
        row = [d.when] + ([d.device_name or "-"] if with_device else []) + \
              [d.plan, d.status, d.key_result()[:70], d.run_id]
        rows.append(row)
    return Table(header, rows)


# ------------------------------------------------------------------ the scan report

def scan_document(part: RunPart, d: Digest, files: Iterable[str], lab: str, simulated: bool) -> Document:
    """One page: what was measured and what came out, and the conditions that bear on it. The rest stays in the
    run's folder, named at the end: every point, every instrument setting at the start and the end, the plan, the
    fits in full."""
    done, _, planned = part.points.partition(" of ")
    res = run_result(part)   # what every writer renders: its headline, chosen once
    bits = [d.project_name or "General", part.when + (" (%s)" % part.duration if part.duration else ""),
            "%s points" % (done if done == planned else part.points)]
    if res.conditions:   # the sample's temperature, field and gate, each held, free or drifted (conditions.condition),
        bits.append(res.conditions_short)   # under its title (Mei: its report said only setpoints 'not at safe')
    if part.status != "done":
        bits.append(part.status + (": " + part.reason if part.reason else ""))
    if part.people():   # the person responsible and what submitted it (provenance.operator_of)
        bits.append(part.people())
    if d.queue:
        bits.append("queue item %s" % d.queue.get("position", "?"))
    said = (part.assessment or "").lower()   # an issue its result already says word for word, once (no signal)
    # a run that ended early says so first, where its assessment doesn't (one analysed before Kelvin said it there)
    first = [part.preliminary[:1].upper() + part.preliminary[1:].rstrip(".") + "."] \
        if part.preliminary and not said.startswith("stopped") else []
    result = Section("Result", paras=first + ([part.assessment] if part.assessment else []),
                     bullets=["Issue: " + i for i in res.caveats if i.lower().rstrip(".") not in said],
                     charts=list(part.charts), tables=list(part.results))
    used = {name for name, _ in part.found} | {k.split(".")[0] for k in part.measured}
    facts = part.swept() + [(k, v) for k, v in (("Set", "; ".join(part.setup)),
                                                ("Measured", ", ".join(part.measured))) if v]
    facts += [(name, "as found: " + values) for name, values in part.found]
    elsewhere = [a for a in part.away if a.split(".")[0] not in used]
    if elsewhere:   # what else was on while it ran (a field, a temperature, a laser)
        facts.append(("Also not at safe", "; ".join(elsewhere)))
    if part.changes:
        facts.append(("Left changed", "; ".join(part.changes)))
    if part.unread:   # an instrument lost mid-run: where it was left is not known, and the report says so
        facts.append(("Not read at the end", "; ".join(part.unread)))
    conditions = Section("Conditions", facts=facts)
    # the pulse sequence it played, every edge, drawn as its card drew it: where the page has room for it
    timing = Section("Timing", "the pulse sequence it played", facts=[("", line) for line in part.timing],
                     drawings=[part.drawing] if part.drawing else [], spare=True)
    events = Section("Approvals and alarms", facts=part.approvals())   # its approval mode first
    files = set(files)
    names = [n for n in FILE_NOTES if n in files]
    note = ("In the run's folder: " + "; ".join("%s (%s)" % (n, FILE_NOTES[n]) for n in names) + ".") if names else ""
    source = "  ·  ".join(b for b in ("Run " + part.run_id, d.device_name,
                                     lab + (" (simulated instruments)" if simulated else "")) if b)
    return Document("scan", "%s on %s" % (part.plan, d.device_name) if d.device_name else part.plan,
                    "  ·  ".join(bits), _now(), lab, simulated, [], [result, conditions, timing, events], compact=True,
                    note=note, measured=part.when + (" (%s)" % part.duration if part.duration else ""),
                    source=source, byline="  ·  ".join(bits[:1] + bits[2:]),   # when: in the header's corner
                    metrics=res.tiles(6, guards=True), conditions=res.conditions_short)


# ------------------------------------------------------------------ the device report

def device_document(device: Dict[str, Any], project_name: str, ds: Sequence[Digest], latest: Dict[str, RunPart],
                    mounts: Sequence[Tuple[str, str]], lab: str, simulated: bool,
                    unit_of: Optional[Callable[[str], str]] = None) -> Document:
    """ds: the device's scans; latest: the latest finished scan of each measurement, in full (for its plot); unit_of:
    a setting's unit in this lab, for one its runs didn't record as a column."""
    types = Counter(d.plan for d in ds)
    facts = [("Project", project_name), ("Material", device.get("material") or "-"),
             ("Scans", "%d (%s)" % (len(ds), _outcomes(ds)) if ds else "none yet"), ("Period", _period(ds)),
             ("Measurements", ", ".join("%s (%d)" % kv for kv in types.most_common()) or "-")]
    about = Section("The device", "material, geometry, contacts and fabrication",
                    paras=[device["description"]] if device.get("description") else [],
                    facts=([("Material", device["material"])] if device.get("material") else [])
                    + _protection(device, ds),
                    empty="No description yet: add it in Project settings, Devices.")
    history = Section("Mount history", "when the sample was put in and taken out of the setup", facts=list(mounts),
                      empty="No mount recorded. Mount the device in the Lab panel so every scan is filed under it.")
    rows, charts = [], []
    for plan, n in types.most_common():
        mine = [d for d in ds if d.plan == plan]
        done = [d for d in mine if d.ok]
        last = max(done or mine, key=lambda d: d.started)
        rows.append([plan, str(n), last.when, last.key_result()[:60]])
        part = latest.get(plan)
        if part and part.charts:
            charts.append(_named(part.charts[0], "%s, %s" % (plan, last.stamp)))
    by_type = Section("Results by measurement", "each measurement's latest finished scan",
                      tables=[Table(["Measurement", "Scans", "Latest", "Key result"], rows)] if rows else [],
                      charts=charts[:6], empty="No scans on this device yet.")
    trend_charts, trend_lines = _trends(ds)
    trends = Section("Trends", "a fitted value across scans: against the condition they differ by, else over time",
                     bullets=trend_lines,
                     charts=trend_charts, empty="Trends appear once a measurement has been repeated on this device.")
    rng = _ranges(ds, unit_of)
    short = _not_reached(ds, unit_of)
    ranges = Section("Ranges explored", "the lowest and highest values its scans reached",
                     paras=["Planned but not reached (a scan stopped before its plan's end):"] if short else [],
                     bullets=short, tables=[rng] if rng.rows else [], empty="No sweeps recorded yet.")
    problems = _problems(ds)
    problems.callout = bool(problems.bullets)
    index = Section("Scan index", "every scan, newest first; each has its own report in its run folder",
                    tables=[_index(ds, with_device=False)] if ds else [], empty="No scans yet.")
    title = device.get("name") or "Device"
    return Document("device", title, "%s  ·  %s" % (project_name, _period(ds)), _now(), lab, simulated, facts,
                    [about, history, by_type, trends, ranges, problems, index],
                    byline="  ·  ".join(b for b in (project_name, device.get("material") or "", _scans(ds)) if b),
                    period=_period(ds), metrics=_key_numbers(ds))


def _protection(device: Dict[str, Any], ds: Sequence[Digest]) -> List[Tuple[str, str]]:
    """What protects the device: as its project's settings keep it, else as its latest scan that had one ran under it
    (Adeyemi's D7 report left out its gate's ±1.5 V for 5 nm of hBN, 2026-12-22)."""
    kept = device.get("protection")
    if isinstance(kept, dict) and kept:
        from ..protection import summary
        try:
            lines = summary(kept)
        except (KeyError, TypeError, ValueError):   # one that can't be read never loses the report
            lines = []
        if lines:
            return [("Protection", "; ".join(lines))]
    last = max((d for d in ds if d.protection), key=lambda d: d.started, default=None)
    if last is None:
        return []
    return [("Protection", "%s (in force during its scan of %s)" % ("; ".join(last.protection),
                                                                     _stamp(last.started)))]


def _problems(ds: Sequence[Digest]) -> Section:
    bullets = ["%s, %s: %s%s" % (d.when, d.plan, d.status, ": " + d.reason if d.reason else "")
               for d in sorted(ds, key=lambda d: d.started, reverse=True) if not d.ok][:12]
    # what its result carries as caveats: never a ratio's raw parts' (a Rabi's counter.signal and counter.reference);
    # each said, never its reading's name alone ('lockin.X (1 scan)' said nothing: Prof. Adeyemi, round 5)
    common = Counter(_clipped(i, 160) for d in ds for i in d.outcome().caveats)
    bullets += ["%s (%d scan%s)" % (k, n, "" if n == 1 else "s") for k, n in common.most_common(6)]
    return Section("Problems", "stopped or failed scans, and issues the analysis flagged", bullets=bullets,
                   empty="No problems recorded.")


# ------------------------------------------------------------------ the project's master report

def summary_paragraphs(project_name: str, devices: Sequence[Dict[str, Any]], ds: Sequence[Digest]) -> List[str]:
    """The master report's summary when nobody has written one: what was measured, on what, and the latest result."""
    if not ds:
        return ["No scans in %s yet. Mount a device in the Lab panel and run a measurement; this report fills itself "
                "in as you go." % project_name]
    on = sorted({d.device_name for d in ds if d.device_name})
    types = Counter(d.plan for d in ds)
    out = ["%d scan%s%s, %s: %s." % (len(ds), "" if len(ds) == 1 else "s",
                                    " on %d device%s (%s)" % (len(on), "" if len(on) == 1 else "s", ", ".join(on[:8]))
                                    if on else "", _period(ds), _outcomes(ds)),
           "Measurements: %s." % ", ".join("%s (%d)" % kv for kv in types.most_common(8))]
    last = max(ds, key=lambda d: d.started)
    if last.assessment:
        out.append("Latest (%s, %s%s): %s" % (last.when, last.plan,
                                            " on " + last.device_name if last.device_name else "",
                                            _first_sentence(last.assessment)))
    return out


def project_document(project: Dict[str, Any], ds: Sequence[Digest], latest: Dict[str, Tuple[RunPart, Digest]],
                     device_files: Dict[str, str], lab: str, simulated: bool) -> Document:
    """project: id, name, devices, notes [(kind, text)], references [str], summary.
    latest: the latest finished scan of each measurement across the project, in full (for its plot)."""
    name = project.get("name") or "General"
    devices = [d for d in project.get("devices") or []]
    types = Counter(d.plan for d in ds)
    facts = [("Period", _period(ds)), ("Devices", ", ".join(d["name"] for d in devices) or "none yet"),
             ("Scans", "%d (%s)" % (len(ds), _outcomes(ds)) if ds else "none yet"),
             ("Measurements", ", ".join("%s (%d)" % kv for kv in types.most_common(6)) or "-")]
    written = [p.strip() for p in str(project.get("summary") or "").split("\n\n") if p.strip()]
    summary = Section("Summary", "written by you or Kelvin" if written else "from the data so far; write your own in "
                      "Project settings, Master report", paras=written + summary_paragraphs(name, devices, ds)[:3])
    notes = [(k, t) for k, t in project.get("notes") or []]
    goals = Section("Goals and decisions", "the project's notes: decisions, procedures, quirks and results",
                    bullets=["%s: %s" % (k.capitalize(), t) for k, t in notes],
                    empty="No project notes yet. Tell Kelvin to remember decisions and results, and they appear here.")
    compared = _devices_compared(devices, ds)
    figures = []
    rows = []
    for plan, n in types.most_common():
        mine = [d for d in ds if d.plan == plan]
        on = sorted({d.device_name for d in mine if d.device_name})
        last = max([d for d in mine if d.ok] or mine, key=lambda d: d.started)
        rows.append([plan, str(n), ", ".join(on[:4]) or "-", last.key_result()[:60]])
        if plan in latest and latest[plan][0].charts:
            part, dg = latest[plan]
            figures.append(_named(part.charts[0], "%s%s, %s" % (plan, " on " + dg.device_name if dg.device_name else "",
                                                               dg.stamp)))
    main = Section("Main results and figures", "each measurement's latest finished scan, and what it found",
                   tables=[Table(["Measurement", "Scans", "Devices", "Latest result"], rows)] if rows else [],
                   charts=figures[:6], empty="No finished scans yet.")
    timeline = Section("Timeline", "what was measured each day, newest first", tables=[_timeline(ds)] if ds else [],
                       empty="No scans yet.")
    open_items = _problems(ds)
    open_items.title, open_items.lead = "Open questions and issues", "stopped scans, flagged issues and suggested next steps"
    # each measurement's latest step (result.latest_steps), never one a later run did (Prof. Adeyemi's 'widen the
    # sweep range' after the wide sweep, round 5), the newest first, said for people; of every run, as the runs
    # report's: a run that tripped says to check the device (review: only finished runs' steps hid it)
    from .result import across, latest_steps
    done = [d for d in sorted(ds, key=lambda d: d.started) if d.ok]
    open_items.bullets += ["Next (%s): %s" % (p, n) for p, n in list(reversed(latest_steps(ds, across(done))))[:4]]
    open_items.callout = bool(open_items.bullets)
    refs = Section("References", "the project's reading list", bullets=list(project.get("references") or []),
                   empty="No papers on the reading list yet.")
    index_tables = []
    if device_files:
        index_tables.append(Table(["Device", "Device report"], [[k, v] for k, v in sorted(device_files.items())],
                                  "Device reports"))
    if ds:
        index_tables.append(_index(ds, with_device=True))
    index = Section("Index", "device reports in this folder; each scan's report is in its run folder",
                    tables=index_tables, empty="No reports yet.")
    on = "%d device%s" % (len(devices), "" if len(devices) == 1 else "s") if devices else ""
    return Document("project", name, "Master report  ·  %s" % _period(ds), _now(), lab, simulated, facts,
                    [summary, goals, compared, main, timeline, open_items, refs, index],
                    byline="  ·  ".join(b for b in (on, _scans(ds)) if b), period=_period(ds),
                    metrics=_key_numbers(ds))


def _devices_compared(devices: Sequence[Dict[str, Any]], ds: Sequence[Digest]) -> Section:
    # the fitted values most devices share: each measurement's result (result.measurement, whatever each device's plan
    # was called: gate_sweep_D7 and gate_sweep_FA07 measured one centre) seen on the most devices
    by_result, said = _by_result(ds)
    shared: Counter = Counter({k: len(devs) for k, devs in by_result.items()})
    columns = [k for k, n in shared.most_common(3) if n >= 1]
    rows = []
    names = [d["name"] for d in devices] + sorted({d.device_name for d in ds if d.device_name} - {d["name"] for d in devices})
    material = {d["name"]: d.get("material") or "" for d in devices}
    for dev in names:
        mine = [d for d in ds if d.device_name == dev]
        row = [dev, material.get(dev, "") or "-", str(len(mine)), max(mine, key=lambda d: d.at).when if mine else "-"]
        row += [by_result.get(c, {}).get(dev, "-") for c in columns]
        rows.append(row)
    header = ["Device", "Material", "Scans", "Last measured"] + [said[c] for c in columns]
    return Section("Devices compared", "each device's latest finished value of the results the devices share",
                   tables=[Table(header, rows)] if rows else [],
                   empty="No devices yet. Add them in Project settings and mount one in the Lab panel before measuring.")


def _by_result(ds: Sequence[Digest]) -> Tuple[Dict[Tuple[Any, ...], Dict[str, str]], Dict[Tuple[Any, ...], str]]:
    """Each device's latest value of each result its RunResult lets head a report (Digest.chosen), with what its fit
    warns of, by its measurement (result.measurement, whatever the plan was called), and each measurement's column
    title ("lockin.X center": what was measured, never a plan named after one device): Priya's master report compared
    a read-back's '0 T' and an error column's slope across devices."""
    out: Dict[Tuple[Any, ...], Dict[str, str]] = {}
    said: Dict[Tuple[Any, ...], str] = {}
    for d in sorted(ds, key=lambda d: d.started):
        if not d.ok or not d.device_name:
            continue
        for f in d.chosen():
            warns = f.said.partition(" (the fit warns: ")[2]
            key = measurement(f)
            out.setdefault(key, {})[d.device_name] = f.text + (" (the fit warns: " + warns if warns else "")
            said[key] = "%s %s" % (f.label, key[1])
    return out, said


def _timeline(ds: Sequence[Digest]) -> Table:
    days: "OrderedDict[str, List[Digest]]" = OrderedDict()
    for d in sorted(ds, key=lambda d: d.started, reverse=True):
        days.setdefault(d.day, []).append(d)
    rows = []
    for day, items in list(days.items())[:90]:
        rows.append([items[0].when, str(len(items)),
                     ", ".join(sorted({d.device_name for d in items if d.device_name})) or "-",
                     ", ".join("%s (%d)" % kv for kv in Counter(d.plan for d in items).most_common(4)), _outcomes(items)])
    return Table(["Day", "Scans", "Devices", "Measurements", "Outcome"], rows)


def write_index_csv(path: Path, ds: Sequence[Digest]) -> None:
    import csv
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        # started: when Kelvin made the run (an import's, its import); measured: when its data were (Digest.at), "not
        # known" for an import whose file says none, never its import's time (review)
        w.writerow(["started", "device", "measurement", "status", "points", "key result", "run_id", "folder",
                    "measured"])
        for d in sorted(ds, key=lambda d: d.started):
            w.writerow([d.started, d.device_name, d.plan, d.status, d.points, d.key_result(), d.run_id,
                        "runs/%s" % d.run_id, d.at or NOT_KNOWN])


def _now() -> str:
    return datetime.now().strftime("%b %d %Y, %H:%M").replace(" 0", " ")
