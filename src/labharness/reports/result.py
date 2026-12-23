"""A run's result, decided once: what it found, each number with its unit, uncertainty, source (the automatic
analysis, a fit kept with the run, the fit accepted as its result) and warnings, and the one headline.

Every writer renders this: the chat's analysis lines and the run's record (derived.h5: result), the digest, report.pdf
and its slides, the scan, device and master reports, the ELN export and the RO-Crate. None picks its own numbers or
reads them back from text. 0.3.61's rule (chart.headline_picks: never a stopped or flagged run's, a questioned, no-
signal, read-back, guard, clock or uncertainty column's number) decides what may head; this adds the readings' roles
(a ratio's parts never head beside the ratio that shows the signal: Erik's Rabi report led with counter.signal's
maximum counts, round 3) and the headline's order:
  1. the fit accepted as the run's result;
  2. a fit kept with it;
  3. the recipe's headline (the analysis' "headline", where it gives one), else the rule's first (a Rabi's π time
     before its frequency);
  4. else none.
It also orders a run's plots (the headline's figure first, read-backs, guards and clocks last: a two-page report kept
Ngozi's field against its file's clock and cut her MR), says what's next once fits are kept, and tells repeated runs
of one plan apart."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import numbers
from .chart import (GUARDED, Chart, Table, _weighed, key_result, own_results, questioned, quantities, table_key,
                    table_kind, table_weight, warned)

AUTO, KEPT_FIT, ACCEPTED_FIT = "auto", "kept", "accepted"
QUESTIONED = 2.0    # what a result its run's issues question loses of its weight where plots are chosen (telling)
NO_HINT = object()  # the analysis gave no "headline" (older runs, or one without a recipe)
RATIO = re.compile(r"(^|[._])(contrast|ratio)$", re.I)
NOT_RESULTS = ("guard or read-back", "settling", "read-back", "clock", "monitor", "guard")
WARNS = " (the fit warns: "


@dataclass
class Finding:
    """One number a run found."""
    name: str                       # center, π time, mobility
    text: str                       # as reports show it: its digits set by its uncertainty, ± always
    value: Optional[float] = None
    error: Optional[float] = None
    unit: str = ""
    source: str = AUTO              # auto, kept or accepted
    reading: str = ""               # the column it is of (lockin.X), a kept fit's y
    label: str = ""                 # the name it is shown by (R_xx; kept fit “graphene”)
    x: str = ""                     # what it was told against (smu.V)
    kind: str = ""                  # the analysis' kind of curve (peak), a kept fit's model
    role: str = "result"            # result, part (of a ratio), guard or read-back...
    warnings: List[str] = field(default_factory=list)
    weight: float = 0.0             # how telling (chart.table_weight); GUARDED for a guard's alone
    fit: str = ""                   # a kept fit's name
    main: bool = False              # its curve's or fit's first result
    why: str = ""                   # why it may not head a report ("" when it may)

    @property
    def said(self) -> str:
        """Its name with what its fit warns of after it: "mobility (the fit warns: the model misses part of the
        shape)"."""
        warns = "; ".join(dict.fromkeys(warned(w) for w in self.warnings[:2]))
        return self.name + (WARNS + warns + ")" if warns else "")

    @property
    def line(self) -> str:
        """In a sentence: "center 1.500 V" (with what its fit warns of)."""
        name, _, warns = self.said.partition(WARNS)
        return "%s %s%s" % (name, self.text, WARNS + warns if warns else "")


@dataclass
class RunResult:
    """A run's result: its findings (those that may head a report first, the headline first among them), its issues,
    its next step, whether it is preliminary, and the readings' roles."""
    run_id: str = ""
    plan: str = ""
    status: str = "done"
    flag: str = ""
    ended: str = ""                 # why it ended, where it did not finish
    preliminary: str = ""
    assessment: str = ""
    issues: List[str] = field(default_factory=list)
    next: str = ""
    findings: List[Finding] = field(default_factory=list)
    headline: Optional[Finding] = None
    roles: Dict[str, str] = field(default_factory=dict)
    weight: float = GUARDED - 1     # its most telling curve's weight (telling)
    tables: List[Table] = field(default_factory=list, repr=False, compare=False)   # the reports' tables: not kept

    @property
    def heads(self) -> List[Finding]:
        """Its numbers that may head a report, the headline first: a report's key numbers and an index's key
        result, a device report's trends and the devices it compares take these, never a run's results unchosen."""
        return [f for f in self.findings if not f.why]

    def picks(self) -> List[Tuple[str, str, str, float]]:
        """heads as (value, name with its warning, quantity, weight), as reports lay them out."""
        return [(f.text, f.said, f.label, f.weight) for f in self.heads]

    def tiles(self, n: int = 6, guards: bool = False) -> List[Tuple[str, str]]:
        """A scan report's key numbers: value, and what it is ("center, lockin.X"); the same number of the same
        reading once (a kept fit's π time beside the analysis' own, equal, read twice); guards: a guard's or a
        read-back's too, where the run has nothing else (a leakage test's own result is its guard's)."""
        out: List[Tuple[str, str]] = []
        seen = set()
        for f in self.heads:
            if (f.weight < 0 and not guards) or (f.reading, f.text) in seen:
                continue
            seen.add((f.reading, f.text))
            out.append((f.text, "%s, %s" % (f.said, f.label)))
        return out[:n]

    def key_result(self) -> str:
        """Its key result in one line, for a report's runs table, the device and master reports' indexes and the
        digest alike: its headline (with what its fit warns of); else its assessment's first sentence after the flag a
        person set on it (a stopped run's says where it stopped), a guard's number only where nothing is said; else
        why it ended."""
        return key_result(self.picks(), self.assessment, self.ended, self.flag)

    def telling(self) -> Tuple[bool, float]:
        """How much it says, to choose the plots a shortened report keeps: finished first, then its most telling
        curve's weight (build)."""
        return self.status == "done", self.weight

    def role(self, reading: str) -> str:
        return self.roles.get(reading, "")

    def to_dict(self) -> Dict[str, Any]:
        out = {f.name: getattr(self, f.name) for f in fields(self) if f.name not in ("tables", "findings", "headline")}
        out["findings"] = [asdict(f) for f in self.findings]
        out["headline"] = next((i for i, f in enumerate(self.findings) if f is self.headline), None)
        return out

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "RunResult":
        names = {f.name for f in fields(Finding)}
        found = [Finding(**{k: v for k, v in x.items() if k in names}) for x in d.get("findings") or []
                 if isinstance(x, dict)]
        at = d.get("headline")
        keep = {f.name for f in fields(cls)} - {"tables", "findings", "headline"}
        res = cls(**{k: v for k, v in d.items() if k in keep})
        res.findings = found
        res.headline = found[at] if isinstance(at, int) and 0 <= at < len(found) else None
        return res


WHY_QUESTIONED = "its run's issues question it"


# ------------------------------------------------------------------ the one rule

def build(tables: Sequence[Table], guards: Sequence[str] = (), settling: Sequence[str] = (), status: str = "done",
          flag: str = "", issues: Sequence[str] = (), used: Sequence[str] = (), *, run_id: str = "", plan: str = "",
          assessment: str = "", step: str = "", preliminary: str = "", ended: str = "",
          roles: Optional[Dict[str, str]] = None, hint: Any = NO_HINT,
          units: Optional[Dict[str, str]] = None) -> RunResult:
    """A run's result from its results tables (collect.results_tables and the fits kept with it: collect.kept_table)
    and what is known of it: guards (its guards and the read-backs of what it set: collect.readings_not_results),
    settling (read-backs of what it held, still settling), its status, a person's flag, its issues and the
    instruments its plan names (used: an issue about one questions its readings). roles: each reading's, as the
    analysis gives them (its context); else a ratio's parts are told by their names. hint: the analysis' headline
    ({name, value, error, unit, reading}; None where its recipe names none). units: the run's columns' units."""
    tables = list(tables)
    roles = _roles(tables, guards, settling, roles, units)
    lit = _lit_ratio(tables, roles)
    parts = {k for k, r in roles.items() if r == "part"} if lit else set()
    if not lit:
        roles = {k: ("result" if r == "part" else r) for k, r in roles.items()}
    found: List[Finding] = []
    for value, said, quantity, weight, t in _weighed(tables, guards, settling):
        name = said.partition(WARNS)[0]
        row = next((i for i, r in enumerate(t.rows) if r and r[0] == name), None)
        kept = t.numbers[row] if row is not None and row < len(t.numbers) else None
        v, e, u = kept if kept is not None else _parsed(value)
        src = ACCEPTED_FIT if t.accepted or table_kind(t)[2] else KEPT_FIT if t.kept else AUTO
        key = table_key(t)
        f = Finding(name=name, text=value, value=v, error=e, unit=u, source=src, reading=key,
                    label=quantity, x=t.x or _x_of(t), kind=table_kind(t)[1] if not t.kept else "kept fit",
                    role=roles.get(key, "result"), warnings=list(t.warnings), weight=weight, fit=t.kept,
                    main=not any(g.reading == key and g.label == quantity for g in found))
        f.why = _why(f, t, status, flag, issues, used, parts, lit, hint)
        found.append(f)
    found = _rabi_first(found)
    found = _hinted(found, hint, roles, guards, settling, status, flag, issues, used)
    heads = [f for f in found if not f.why]
    headline = next((f for f in heads if f.weight >= 0), None)
    # how telling its most telling curve is, a map's rows too (Tomás's gate map), less where its issues question it;
    # a guard's or a read-back's only where it has nothing else: which run's plots a shortened report keeps
    ws = [table_weight(t) - (QUESTIONED if questioned(issues, used, quantities(t)) else 0) for t in tables
          if own_results(t) and table_key(t) not in guards and table_key(t) not in settling
          and table_key(t) not in parts]
    return RunResult(run_id=run_id, plan=plan, status=status, flag=flag, ended=ended, preliminary=preliminary,
                     assessment=assessment, issues=list(issues), next=step,
                     findings=heads + [f for f in found if f.why], headline=headline, roles=roles,
                     weight=max(ws, default=GUARDED if found else GUARDED - 1), tables=tables)


def _why(f: Finding, t: Table, status: str, flag: str, issues: Sequence[str], used: Sequence[str],
         parts: Iterable[str], lit: str, hint: Any) -> str:
    """Why a number may not head a report: decided here for every writer."""
    if status != "done":
        return "the run did not finish: preliminary"
    if flag in ("bad", "check"):
        return "flagged %s" % flag
    if questioned(issues, used, quantities(t)):
        return WHY_QUESTIONED
    if f.reading in parts and not t.kept:
        return "a part of %s, which shows the signal" % lit
    if f.role in ("monitor", "clock") and not t.kept:
        return "a %s's reading" % f.role
    if hint is None and f.source == AUTO:
        return "the analysis names no headline for this run"
    return ""


def _roles(tables: Sequence[Table], guards: Sequence[str], settling: Sequence[str],
           given: Optional[Dict[str, str]], units: Optional[Dict[str, str]]) -> Dict[str, str]:
    """Each reading's role: as the analysis gives them (ratio, signal, reference, rate, read-back, guard, clock,
    monitor), else by what the run knows (its guards and read-backs, those still settling, a read-back's tracking, no
    signal) and a ratio's parts by name (a unitless counter.contrast beside counter.signal and counter.reference)."""
    out: Dict[str, str] = {}
    for t in tables:
        key = table_key(t)
        kind = table_kind(t)[1]
        if t.kept or not key:
            continue
        out.setdefault(key, "read-back" if kind == "tracking" else "no signal" if kind in ("flat", "none")
                       else "clock" if t.excluded.endswith("against the clock") else "result")
    for g in guards:
        out[str(g)] = "guard or read-back"
    for s in settling:
        out[str(s)] = "settling"
    if given:
        for k, r in given.items():
            r = str(r or "")
            out[str(k)] = "part" if r in ("signal", "reference", "rate") and "ratio" in given.values() else r
        return out
    units = units or {}
    for ratio in [k for k in out if RATIO.search(k) and not units.get(k)]:
        inst = ratio.split(".")[0]
        for k in list(out) + list(units):
            if k != ratio and k.split(".")[0] == inst and "." in k and not RATIO.search(k) and \
                    out.get(k, "result") in ("result", "no signal") and (units.get(k) or not units):
                out[k] = "part"
        out[ratio] = "ratio"
    return out


def _lit_ratio(tables: Sequence[Table], roles: Dict[str, str]) -> str:
    """The ratio that shows the signal (its curve has one): its parts then never head."""
    for t in tables:
        if roles.get(table_key(t)) == "ratio" and own_results(t) and not t.excluded and \
                table_kind(t)[1] not in ("steady",):
            return table_key(t)
    return ""


def _rabi_first(found: List[Finding]) -> List[Finding]:
    """A Rabi's π time before its frequency: what its next step uses (the π pulse), where the analysis named no
    headline."""
    for i, f in enumerate(found):
        if f.source != AUTO or f.why or f.kind != "oscillation":
            continue
        pi = next((j for j, g in enumerate(found) if g.reading == f.reading and g.kind == "oscillation"
                   and g.name.startswith("π time")), None)
        if pi is not None and pi > i:
            g = found.pop(pi)
            g.main, f.main = True, False
            g.weight = f.weight
            found.insert(i, g)
        break
    return found


def _hinted(found: List[Finding], hint: Any, roles: Dict[str, str], guards: Sequence[str], settling: Sequence[str],
            status: str, flag: str, issues: Sequence[str], used: Sequence[str]) -> List[Finding]:
    """The analysis' headline (its recipe's) first among the automatic results, after an accepted or a kept fit; one
    its results don't list is added, as long as nothing rules it out."""
    if not isinstance(hint, dict) or not hint.get("name"):
        return found
    reading, name = str(hint.get("reading") or ""), str(hint["name"])
    at = next((i for i, f in enumerate(found) if f.source == AUTO and (not reading or f.reading == reading)
               and (f.name == name or f.name.startswith(name + " "))), None)
    first = next((i for i, f in enumerate(found) if f.source == AUTO), len(found))
    if at is not None:
        g = found.pop(at)
        g.main = True
        g.weight = max([g.weight] + [f.weight for f in found if f.source == AUTO])
        found.insert(first, g)
        return found
    value = hint.get("value")
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return found
    err = hint.get("error") if isinstance(hint.get("error"), (int, float)) else None
    unit = str(hint.get("unit") or "")
    g = Finding(name=name, text=numbers.shown(value, err, unit), value=float(value), error=err, unit=unit,
                reading=reading, label=reading, role=roles.get(reading, "result"), main=True,
                weight=max([f.weight for f in found if f.source == AUTO] + [3.0]))
    if status != "done":
        g.why = "the run did not finish: preliminary"
    elif flag in ("bad", "check"):
        g.why = "flagged %s" % flag
    elif reading in guards or reading in settling or g.role in NOT_RESULTS + ("part",):
        g.why = "a %s's reading" % g.role
    elif questioned(issues, used, [reading]):
        g.why = WHY_QUESTIONED
    found.insert(first, g)
    return found


def _x_of(t: Table) -> str:
    return t.title.split(" vs ", 1)[1].rsplit(" (", 1)[0] if " vs " in t.title else ""


def _parsed(text: str) -> Tuple[Optional[float], Optional[float], str]:
    """A number kept only as text (a run analysed before the numbers were kept, a table made by hand)."""
    from .kinds import result_number
    return result_number({"value": text})


# ------------------------------------------------------------------ a run's, from its record

def of_run(folder: Path, lab: Any = None, rec: Any = None, analysis: Optional[Dict[str, Any]] = None) -> RunResult:
    """The run's result from its record: its analysis (its latest, in derived.h5), the fits kept with it, the flag
    a person set, its guards and read-backs (lab: for its cards), its status and how it ended. The one function every
    path (the chat, the record, the digest, every report) gets a run's result through."""
    import yaml
    from .. import rundata
    from .collect import kept_table, points_text, readings_not_results, results_tables, runnotes_flag
    folder = Path(folder)
    rec = rec if rec is not None else rundata.load(folder, with_rows=False)
    meta = rec.meta or {}
    analysis = dict(analysis if analysis is not None else rec.analysis or {})
    try:
        plan = yaml.safe_load(rec.plan_text or "") or {}
    except yaml.YAMLError:
        plan = {}
    columns = rec.columns or {}
    tables = results_tables(analysis, columns, bool(meta.get("imported")))
    kept: List[Dict[str, Any]] = []
    try:
        from .. import fitting
        kept = list(reversed(fitting.stored(folder)))   # the newest first
    except Exception:   # no h5py, or its fits can't be read now: its own results
        kept = []
    accepted = (analysis.get("accepted_fit") or {}).get("name") if isinstance(analysis.get("accepted_fit"), dict) \
        else None
    kept.sort(key=lambda f: f.get("name") != accepted)
    for f in kept:
        t = kept_table(f)
        if accepted and f.get("name") == accepted:   # its numbers head as the run's own result, not twice
            t.excluded = "the run's accepted result, among its results"
            t.title += ", the run's accepted result"
        tables.append(t)
    measures = columns.get("measures") or []
    status = str(meta.get("status") or "unfinished")
    cut = analysis.get("cut") if isinstance(analysis.get("cut"), dict) else {}
    rows = len(rec.rows) if getattr(rec, "rows", None) else "?"
    preliminary = str(cut.get("said") or "") or (
        "stopped after %s: preliminary" % points_text(meta.get("points", rows), meta.get("planned_points"))
        if status == "aborted" else "")
    context = analysis.get("context") if isinstance(analysis.get("context"), dict) else {}
    return build(tables, readings_not_results(lab, meta, plan, measures),
                 list(dict.fromkeys(str(s["y"]) for s in analysis.get("series") or [] if s.get("unsettled"))),
                 status, runnotes_flag(folder), [str(i) for i in analysis.get("issues") or []],
                 sorted(set(re.findall(r"(?<![\w.])([A-Za-z_]\w*)\.\w", rec.plan_text or ""))),
                 run_id=folder.name, plan=str(plan.get("plan") if isinstance(plan, dict) and plan.get("plan")
                                              else meta.get("plan") or folder.name.split("-", 2)[-1]),
                 assessment=numbers.prose(str(analysis.get("assessment") or ""),
                                          [r for s in analysis.get("series") or [] for r in s.get("results") or []]),
                 step=next_step(str(analysis.get("next") or ""), kept, accepted), preliminary=preliminary,
                 ended=str(meta.get("reason") or ""), roles=context_roles(context),
                 hint=analysis["headline"] if "headline" in analysis else NO_HINT,
                 units={str(c.get("key")): str(c.get("unit") or "") for c in measures if isinstance(c, dict)})


def context_roles(context: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """The readings' roles as the analysis' context gives them ({key: role}, or [{key, role}]); None without."""
    got = context.get("roles") if isinstance(context, dict) else None
    if isinstance(got, dict):
        return {str(k): str(v) for k, v in got.items()}
    readings = context.get("readings") if isinstance(context, dict) else None
    if isinstance(readings, dict):
        return {str(k): str(v.get("role") if isinstance(v, dict) else v) for k, v in readings.items()}
    if isinstance(readings, list):
        return {str(r.get("key")): str(r.get("role")) for r in readings if isinstance(r, dict) and r.get("key")}
    return None


def next_step(said: str, kept: Sequence[Dict[str, Any]], accepted: Optional[str] = None) -> str:
    """What to do next, as the run stands now: the analysis' own step, unless fits were kept with the run since and it
    still says to fit them (Kenji's scan report said 'fit them (fit_run)' after two fits were kept, round 3)."""
    good = [str(f.get("name")) for f in kept if not f.get("failed")]
    if not good or not re.search(r"\bfit_run\b|\bfit (them|it)\b", said):
        return said
    if accepted and accepted in good:
        return "The fit “%s” is the run's result (accepted); set it beside other runs (plot_runs) or cite it in a " \
               "notebook entry." % accepted
    return "Fits kept: %s. Make the one that describes the data the run's result (analyze_run with its model and " \
           "accept: true), or compare them on a figure (plot_runs with fit)." % ", ".join("“%s”" % g for g in good[:4])


def run_result(part: Any) -> RunResult:
    """A report part's result (reports.model.RunPart): the one its collector found in its record, else one built from
    its tables (a part made by hand)."""
    got = getattr(part, "result", None)
    if isinstance(got, RunResult):
        return got
    res = build(part.results, part.guards, part.settling, part.status, part.flag, part.issues, part.used,
                run_id=part.run_id, plan=part.plan, assessment=part.assessment, step=part.next,
                preliminary=part.preliminary, ended=part.reason)
    try:
        part.result = res
    except AttributeError:
        pass
    return res


# ------------------------------------------------------------------ the record

RECORD = "result"   # its dataset in the run's derived.h5, beside the analysis


def keep(folder: Path, res: RunResult) -> bool:
    """The result into the run's record (derived.h5: result), beside its later analysis and the fits kept with it, for
    whatever reads the run later (the RO-Crate packs derived.h5). A run as it was measured has no derived.h5, and
    none is made for this: its result is its run.h5's analysis, which of_run reads the same way every time. False
    where it isn't kept (no derived.h5, no h5py, still being measured)."""
    from .. import rundata
    folder = Path(folder)
    if not (folder / rundata.DERIVED).exists() or not rundata.have_h5() or rundata.being_recorded(folder):
        return False
    text = json.dumps(rundata._jsonable(res.to_dict()), ensure_ascii=False)
    if rundata.derived_text(folder, RECORD) == text:
        return True
    rundata.write_derived(folder, {RECORD: text})
    return True


def kept_result(folder: Path) -> Optional[RunResult]:
    """The result the run's record keeps (keep); None without one."""
    from .. import rundata
    text = rundata.derived_text(Path(folder), RECORD)
    if not text:
        return None
    try:
        return RunResult.from_dict(json.loads(text))
    except (ValueError, TypeError):
        return None


# ------------------------------------------------------------------ several runs

def key_numbers(results: Sequence[Tuple[str, RunResult]], n: int = 6) -> List[Tuple[str, str]]:
    """A report's key numbers over several runs (plan, result): each run's headline first, then its others; the most
    telling first; a guard's or a read-back's only where no run has another; a value its measurement's runs share,
    once ("center, gate_sweep ×3"); values that differ between runs of one measurement are left to the tables."""
    values: Dict[Tuple[str, str, str], List[str]] = {}
    for plan, res in results:
        mine: Dict[Tuple[str, str, str], str] = {}
        for f in res.heads:   # each run's first of a name: its headline (an accepted fit's centre, not the automatic)
            mine.setdefault((plan, f.label, f.said), f.text)
        for key, text in mine.items():
            values.setdefault(key, []).append(text)
    others = any(f.weight >= 0 for _, res in results for f in res.heads)
    ranked: List[Tuple[Tuple[int, bool, float, int, int], Finding, str]] = []
    for i, (plan, res) in enumerate(results):
        for j, f in enumerate(res.heads):
            if f.weight <= GUARDED and others:   # Mei's dead sweep's leakage
                continue
            ranked.append(((min(j, 1), res.status != "done", -f.weight, i, j), f, plan))
    out: List[Tuple[str, str]] = []
    seen = set()
    for _, f, plan in sorted(ranked, key=lambda e: e[0]):
        key = (plan, f.label, f.said)
        if key in seen or len(set(values[key])) > 1 or f.text not in values[key]:
            continue
        seen.add(key)
        k = len(values[key])
        out.append((f.text, "%s, %s%s" % (f.said, plan, " ×%d" % k if k > 1 else "")))
    return out[:n]


def measurement(f: Finding) -> Tuple[str, str, str, str]:
    """The kind of measurement a number is of, whatever its plan was called: its reading, its name, what it was told
    against and the analysis' kind of curve (Mei's dirac_sweep and dirac_sweep_day2 measured one Dirac point, and her
    device report found no trend: round 3)."""
    return f.reading, re.sub(r"\s*\(.*\)$", "", f.name), f.x, f.kind


# ------------------------------------------------------------------ plots

def chart_rank(chart: Chart, res: RunResult) -> int:
    """Where a run's plot goes among its plots: its headline's figure first, then its other results, a ratio's
    parts, readings that show nothing, and read-backs, guards and clocks last (what a page limit cuts first)."""
    reading = chart.reading or chart.title.split(" (")[0]
    head = res.headline
    if chart.title.startswith("Kept fit"):
        name = chart.title.split("“", 1)[-1].split("”", 1)[0]
        if head is not None and head.fit == name:
            return 0
        return 2 if any(f.fit == name for f in res.heads) else 3
    role = res.roles.get(reading, "")
    if head is not None and head.source != KEPT_FIT and reading in (head.reading, head.label):
        return 0
    if role in NOT_RESULTS:
        return 6
    if any(f.reading == reading and not f.fit for f in res.heads):
        return 1
    if role == "part":
        return 4
    if role == "no signal":
        return 5
    if role in ("result", "ratio") or any(f.reading == reading for f in res.findings):
        return 2
    return 3   # a reading the analysis said nothing of (none ran): in the order measured


def chart_order(charts: Sequence[Chart], res: RunResult) -> List[Chart]:
    """A run's plots in the order its result gives them (chart_rank), stable among equals."""
    return sorted(charts, key=lambda c: chart_rank(c, res))


# ------------------------------------------------------------------ repeated runs

def tell_apart(parts: Sequence[Any]) -> Dict[str, str]:
    """For runs of one plan in one report, what tells each apart, by what differs between them: the temperature, the
    field, another setting at the start, else when it ran, else its id ({run_id: "T_sample 1.60 K"}). Alex's report
    showed two identical 'I vs V gate_leak.py' panels, one at 1.6 K and one at 4 K (round 3)."""
    out: Dict[str, str] = {}
    by: Dict[str, List[Any]] = {}
    for p in parts:
        by.setdefault(p.plan, []).append(p)
    for group in by.values():
        if len(group) < 2:
            continue
        states = [getattr(p, "state", None) or {} for p in group]
        keys = [k for k in states[0] if all(k in s for s in states[1:])]

        def differs(k: str) -> bool:   # a setting by its value as set; a reading only beyond its noise (5 %)
            values = [s[k][0] for s in states]
            if len({s[k][1] for s in states}) < len(group):
                return False
            if len(states[0][k]) > 3 and states[0][k][3]:
                return True
            ordered = sorted(values)
            return all(b - a > 0.05 * max(abs(a), abs(b)) for a, b in zip(ordered, ordered[1:]))
        differ = [k for k in keys if differs(k)]
        # a temperature, then a field, then the rest; a reading of it before its set point (where it was, not asked)
        differ.sort(key=lambda k: (0 if states[0][k][2] == "K" else 1 if states[0][k][2] == "T" else 2,
                                   len(states[0][k]) > 3 and bool(states[0][k][3]), k))
        if differ:
            k = differ[0]
            for p, s in zip(group, states):
                out[p.run_id] = "%s %s" % (k.split(".", 1)[-1], s[k][1])
            continue
        times = [str(getattr(p, "at", "") or "")[11:16] for p in group]
        days = [str(getattr(p, "at", "") or "")[:10] for p in group]
        if all(times) and len(set(zip(days, times))) == len(group):
            for p, t, d in zip(group, times, days):
                out[p.run_id] = ("%s %s" % (d, t)) if len(set(days)) > 1 else "at %s" % t
            continue
        for p in group:
            out[p.run_id] = "run %s" % p.run_id
    return out
