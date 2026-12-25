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
import math
import re
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import numbers
from .chart import (CAVEAT, GUARDED, POSITIONS, Chart, Series, Table, _weighed, key_result, not_a_headline, one_result,
                    own_results, questioned, quantities, result_name, result_names, row_of, same_result, table_key,
                    table_kind, table_weight, warned)

AUTO, KEPT_FIT, ACCEPTED_FIT = "auto", "kept", "accepted"
QUESTIONED = 2.0    # what a result its run's issues question loses of its weight where plots are chosen (telling)
NO_HINT = object()  # the analysis gave no "headline" (older runs, or one without a recipe)
RATIO = re.compile(r"(^|[._])(contrast|ratio)$", re.I)
NOT_RESULTS = ("guard or read-back", "settling", "read-back", "clock", "monitor", "guard")
WARNS = " (the fit warns: "
STATISTICAL = "; its ± is statistical only"   # a warned fit's ±: the covariance's, which a poor model understates
# the run's issues that say the automatic analysis' own model doesn't follow the curve (analysis.py's flags): they
# question its numbers, never a fit of another model kept with the run, kept because of them (Ngozi's Fermi-liquid fit
# where no parabola followed her R(T))
MODEL_ONLY = re.compile(r"doesn't follow its shape|deviates from a straight line|fitted on dB values|"
                        r"before trying every model|one excursion to .*the typical spread")
# an issue that names which of a reading's numbers it questions questions those alone: a line's background extrapolated
# past every point ("so its depth and contrast rest on the shape assumed past the window": analysis) leaves its centre,
# which the run's own analysis still heads with (Erik's saturated dip headed nothing once 0.3.64 said so)
ONLY_THESE = re.compile(r"so its ([\w ,]+?) rest on the shape assumed past the window")
# a peak whose flank runs off the sweep's end (analysis._off_edge) questions what rests on its shape past the end, never
# what a map measured at one of its points (maps.peak_results: its peak inside the sweep, where it is, the change from
# zero field there): Sofia's map headed its summary once both of 0.3.64's streams spoke of it
OFF_EDGE = re.compile(r"the (peak|dip) runs off the sweep's (upper|lower) end")
MEASURED_AT = re.compile(r"(peak|dip)( at \S+)?$|change from zero field at ")
CONTRADICTS = 3.0   # combined errors apart: a kept fit's number the run's own analysis contradicts (_disputed)
CONDITIONS = ("K", "T")   # a temperature, a field: where the sample was, whatever instrument the plan drove
STOPPED = "run stopped after"   # the analysis' issue of a stopped run (analysis.py): the result says it, as preliminary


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
    nth: int = 0                    # which of its table's rows of its name (a curve's 2nd 'at smu.V': its minimum's)

    @property
    def said(self) -> str:
        """Its name with what its fit warns of after it, and that its ± is then the fit's statistics alone, which a
        model that misses the shape makes too small: "mobility (the fit warns: the model misses part of the shape; its
        ± is statistical only)". Mei's PI would read 66200 ± 1000 as 1.5 % (round 4)."""
        warns = "; ".join(dict.fromkeys(warned(w) for w in self.warnings[:2]))
        if warns and self.error:
            warns += STATISTICAL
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
    chosen: str = ""                # what the accept that stands said of the run, where it kept its words
    held: List[str] = field(default_factory=list)      # the conditions it held: "T_sample 1.60 K", "smu.V 1.5 V"
    disputed: List[str] = field(default_factory=list)  # kept or accepted results its own analysis contradicts, said
    accepted_fit: str = ""          # the fit kept with it (fit_run) that an accept made its result: its name
    tables: List[Table] = field(default_factory=list, repr=False, compare=False)   # the reports' tables: not kept

    @property
    def said(self) -> str:
        """What the run's own analysis says of it now: the words of the accept that stands, whether or not a number
        of it heads (a flagged run's, a curve with no number), else the automatic analysis'. Hana's accepted R_xx
        'varies non-monotonically: max 3.453 kΩ, min 2.877 kΩ' kept the automatic 'does not depend on magnet.B' as
        its key result, in the chat, the device report and its index (round 5)."""
        return self.chosen or self.assessment

    @property
    def retold(self) -> bool:
        """Whether its words are others than the automatic analysis' own: a fit a person kept or accepted heads, or an
        accept stands, a number of it heading or not. Every path that keeps a run's words beside its numbers (the
        chat's reply, the catalog's assessment that find_runs and query_runs give) then says told: the catalog kept
        Hana's 'does not depend on magnet.B' after her accept, where no number of it headed (review)."""
        head = self.headline
        return bool(self.chosen) or (head is not None and head.source != AUTO)

    @property
    def told(self) -> str:
        """The Result paragraph every report gives (the scan report's, a runs report's, a slide's, the ELN's): where a
        fit a person kept or accepted heads, that fit's result first, and the automatic analysis after it, said as
        such; where an accept stands, its words, whatever heads; else the automatic analysis. Lucas's scan report
        headed 'Isat 401300 ± 1700, kept fit' over a Result that said the automatic 'rises exponentially toward 347000
        ± 5000'; Erik's kept the single dip his accepted doublet replaced (round 4)."""
        head = self.headline
        before = "Before it was accepted, the automatic analysis said: "
        if head is not None and head.source == KEPT_FIT:
            lead = "%s: %s." % (head.label[:1].upper() + head.label[1:], head.line)
            before = "The automatic analysis said: "
        elif self.chosen:
            if _first(self.chosen) == _first(self.assessment):   # the accept chose what it had found
                return self.chosen
            lead = self.chosen.rstrip() + ("" if self.chosen.rstrip().endswith(".") else ".")
        elif head is not None and head.source == ACCEPTED_FIT:
            lead = "Accepted as the run's result: %s, %s%s." % (
                head.line, head.label, " (%s fit)" % head.kind if head.kind and head.kind != "kept fit" else "")
        else:
            return self.assessment
        return lead + (" " + before + self.assessment if self.assessment else "")

    @property
    def caveats(self) -> List[str]:
        """Its issues as every slide, run page, notebook record and device report carries them beside its numbers,
        never only in the run's own report: all but what the analysis says of a ratio's raw parts while the ratio shows
        the signal, which is about counts that are no result (a Rabi's counter.signal 'deviates from a straight line':
        its oscillation, no defect; 'its counts fall as the period lengthens': Erik, round 4), and a stopped run's
        'run stopped after ...', which every writer says once as the result's own (preliminary: a slide said the stop
        twice, its alert and a caveat, and pushed a real caveat out: review); the run's record keeps them all. Prof.
        Adeyemi's slide showed an unsettled run's fit without its 'had not settled' (round 4)."""
        out = []
        accepted = {n for f in self.findings if f.source == ACCEPTED_FIT for n in (f.reading, f.label)}
        for issue in self.issues:
            about = re.match(r"([\w.]+):", issue)
            if about and self.roles.get(about.group(1)) == "part":
                continue
            if (self.preliminary or self.status != "done") and issue.startswith(STOPPED):
                continue
            if about and about.group(1) in accepted and MODEL_ONLY.search(issue):   # of the model an accept replaced
                continue   # (Hana's 'excursion' from a constant R_xx: round 5); the run's record keeps it
            out.append(issue)
        # a fit kept with it that its own analysis contradicts, beside its numbers wherever they are shown (Erik's
        # double Lorentzian on one saturated dip headed his report as 'x1 2.8633 GHz': round 5)
        return out + [d for d in self.disputed if d not in out]

    def shown(self, tables: Sequence[Table]) -> List[Table]:
        """Its results tables as reports show them: a ratio's raw parts without the caveat rows of what the analysis
        says of them, as caveats leaves those out (Erik's 'caveat: its counts fall as the period lengthens' under
        counter.signal: review); a fit a person kept of one keeps what it warns of."""
        out = []
        for t in tables:
            if not t.kept and self.roles.get(table_key(t)) == "part" and any(r and r[0] == CAVEAT for r in t.rows):
                keep = [i for i, r in enumerate(t.rows) if not (r and r[0] == CAVEAT)]
                t = replace(t, rows=[t.rows[i] for i in keep],
                            numbers=[t.numbers[i] for i in keep if i < len(t.numbers)] if t.numbers else t.numbers)
            out.append(t)
        return out

    @property
    def conditions(self) -> str:
        """The conditions it held in one line, as a slide's or a run page's head says them."""
        return ", ".join(self.held)

    @property
    def conditions_short(self) -> str:
        """conditions, a temperature's or a field's reading by its own name (T_sample 1.6 K, B_actual 0 T), as a
        one-page report's head has room for; a voltage keeps its instrument (smu.V 1.5 V)."""
        return ", ".join(h.split(".", 1)[-1] if re.match(r"[\w]+\.(T_|B_|setpoint)", h) else h for h in self.held)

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
        reading once (a kept fit's π time beside the analysis' own, equal, read twice), and each result once, as
        key_numbers tiles it (_one_each: a kept fit's tau, never the automatic tau beside it); guards: a guard's or a
        read-back's too, where the run has nothing else (a leakage test's own result is its guard's)."""
        out: List[Tuple[str, str]] = []
        seen = set()
        for f in _one_each(self.heads):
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
        return key_result(self.picks(), self.said, self.ended, self.flag)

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
          units: Optional[Dict[str, str]] = None,
          ratios: Optional[Dict[str, Sequence[str]]] = None, chosen: str = "",
          held: Sequence[str] = (), accepted_fit: str = "", before: Any = None) -> RunResult:
    """A run's result from its results tables (collect.results_tables and the fits kept with it: collect.kept_table)
    and what is known of it: guards (its guards and the read-backs of what it set: collect.readings_not_results),
    settling (read-backs of what it held, still settling), its status, a person's flag, its issues and the
    instruments its plan names (used: an issue about one questions its readings). roles: each reading's, as the
    analysis gives them (its context); ratios: each ratio's parts ({ratio: [numerator, denominator]}: the context's;
    {} where none can be told, an import's columns); neither: a ratio's parts are told by their names. hint: the
    analysis' headline ({name, value, error, unit, reading, result}; None where its recipe names none: the rule
    decides, as without one). units: the run's columns' units. chosen: what the accept that stands said of the run
    (RunResult.said); accepted_fit: the kept fit it made the run's result; before: the headline the run's own analysis
    had before an accept replaced it (its headline_before), which the accepted result is set against."""
    tables = list(tables)
    roles = _roles(tables, guards, settling, roles, units, ratios)
    lit = _lit_ratio(tables, roles)
    parts = {k for k, r in roles.items() if r == "part"} if lit else set()
    if not lit:
        roles = {k: ("result" if r == "part" else r) for k, r in roles.items()}
    found: List[Finding] = []
    of: List[Table] = []   # each finding's table
    for value, said, quantity, weight, t in _weighed(tables, guards, settling):
        name = said.partition(WARNS)[0]
        # its own row, by its name and text: a curve's two 'at smu.V' rows are its maximum's and its minimum's
        taken = [f.nth for f, s in zip(found, of) if s is t and f.name == name]
        named = [i for i, r in enumerate(t.rows) if r and r[0] == name]
        free = [k for k in range(len(named)) if k not in taken]
        nth = next((k for k in free if len(t.rows[named[k]]) > 1 and t.rows[named[k]][1] == value),
                   free[0] if free else 0)
        row = named[nth] if nth < len(named) else None
        kept = t.numbers[row] if row is not None and row < len(t.numbers) else None
        v, e, u = kept if kept is not None else _parsed(value)
        src = ACCEPTED_FIT if t.accepted or table_kind(t)[2] else KEPT_FIT if t.kept else AUTO
        key = table_key(t)
        found.append(Finding(name=name, text=value, value=v, error=e, unit=u, source=src, reading=key,
                             label=quantity, x=t.x or _x_of(t), kind=table_kind(t)[1] if not t.kept else "kept fit",
                             role=roles.get(key, "result"), warnings=list(t.warnings), weight=weight, fit=t.kept,
                             main=not any(g.reading == key and g.label == quantity for g in found), nth=nth))
        of.append(t)
    hinted = _named(found, hint)
    disputed = _disputed(found, of, hint)
    for f, t in zip(found, of):
        f.why = _why(f, t, status, flag, issues, used, parts, lit, f is hinted) or disputed.get(t.kept, ("", ""))[0]
    # an accepted result the run's own analysis contradicted before the accept heads, as the person decided, flagged
    # beside it wherever its caveats go (Erik's accepted doublet on one saturated dip headed as 'x1 2.8633 GHz' with
    # no word of the dip: review)
    disputed.update({"accepted %s" % k: v for k, v in _disputed(found, of, before, ACCEPTED_FIT, accepted_fit).items()})
    # the run's accepted result is its value of what it gives: another fit kept beside it gives no second one (Kenji's
    # two taus for one run, round 4), whichever names it (one_result: an accepted 1/e scale, a kept fit's tau, by its
    # recipe's name too: 'decay time (tau)')
    accepted = [f.name for f in found if f.source == ACCEPTED_FIT and not f.why]
    for f in found:
        if f.source == KEPT_FIT and not f.why and any(one_result(f.name, a) for a in accepted):
            f.why = "another fit of what the run's accepted result gives"
    found = _rabi_first(found)
    found = _hinted(found, hint, hinted, roles, guards, settling, status, flag, issues, used)
    heads = [f for f in found if not f.why]
    headline = next((f for f in heads if f.weight >= 0), None)
    # how telling its most telling curve is, a map's rows too (Tomás's gate map), less where its issues question it;
    # a guard's or a read-back's only where it has nothing else: which run's plots a shortened report keeps
    ws = [table_weight(t) - (QUESTIONED if questioned(issues, used, quantities(t)) else 0) for t in tables
          if own_results(t) and table_key(t) not in guards and table_key(t) not in settling
          and table_key(t) not in parts]
    # an accept stands (its series, or the kept fit it made the result): its words are the run's, a number of it
    # heading or not (a flagged run, a curve with no number: Hana's 'varies non-monotonically', round 5); one that
    # kept no words of its own (a kept fit's accept, one made before Kelvin kept them) says its first number
    stands = any(t.accepted or table_kind(t)[2] for t in tables)
    took = next((f for f in found if f.source == ACCEPTED_FIT), None)
    if stands and not chosen and took is not None:
        chosen = "Accepted as the run's result: %s, %s%s." % (
            took.line, took.label, " (%s fit)" % took.kind if took.kind and took.kind != "kept fit" else "")
    return RunResult(run_id=run_id, plan=plan, status=status, flag=flag, ended=ended, preliminary=preliminary,
                     assessment=assessment, issues=list(issues), next=step,
                     findings=heads + [f for f in found if f.why], headline=headline, roles=roles,
                     weight=max(ws, default=GUARDED if found else GUARDED - 1), tables=tables,
                     chosen=chosen if stands else "",
                     held=list(held), disputed=[said for _, said in disputed.values()],
                     accepted_fit=accepted_fit if stands else "")


def _bare_name(name: str) -> str:
    return re.sub(r"\s*\(.*\)$", "", name)


def _first(text: str) -> str:
    """A paragraph's first sentence, its numbers' digits aside (an accept re-rounds them)."""
    return re.sub(r"[\d.]+", "#", (text or "").split(". ")[0]).strip()


def _questions(issue: str, name: str) -> bool:
    """Whether an issue may question a result of this name: one that names the numbers it questions (ONLY_THESE),
    those alone (a width is its FWHM too); a flank off the sweep's end, all but a map's values at its points
    (OFF_EDGE); any other, every one."""
    if OFF_EDGE.search(issue) and MEASURED_AT.match(name):
        return False
    m = ONLY_THESE.search(issue)
    if not m:
        return True
    words = {w for w in re.split(r",\s*|\s+and\s+", m.group(1).strip()) if w}
    if "width" in words:
        words.add("FWHM")
    return any(name == w or name.startswith(w + " ") for w in words)


def _why(f: Finding, t: Table, status: str, flag: str, issues: Sequence[str], used: Sequence[str],
         parts: Iterable[str], lit: str, named: bool = False) -> str:
    """Why a number may not head a report: decided here for every writer. named: the analysis' headline (its
    recipe's) is this number: a monitor's level heads a run that only monitored (a pump-down's pressure)."""
    if status != "done":
        return "the run did not finish: preliminary"
    if flag in ("bad", "check"):
        return "flagged %s" % flag
    # a fit kept or accepted in place of the automatic model answers what that model's own fit got wrong
    if questioned([i for i in issues if not (f.source != AUTO and MODEL_ONLY.search(i)) and _questions(i, f.name)],
                  used, quantities(t), row_of(t)):
        return WHY_QUESTIONED
    if f.reading in parts and not t.kept:
        return "a part of %s, which shows the signal" % lit
    if (f.role == "clock" or (f.role == "monitor" and not named)) and not t.kept:
        return "a %s's reading" % f.role
    return ""


def _disputed(found: Sequence[Finding], of: Sequence[Table], hint: Any, source: str = KEPT_FIT,
              accepted_fit: str = "") -> Dict[str, Tuple[str, str]]:
    """The fits kept with a run (not accepted) that its own analysis contradicts: {fit's name: (why it never heads,
    the caveat every writer carries)}. Contradicted: the analysis' headline (its recipe's: a line centre, a π time, a
    detuning) is of the reading the fit is of, and none of the fit's numbers of that quantity (by its name, chart.
    result_name; a line's position by any of its lines', chart.POSITIONS; in its unit) lies within CONTRADICTS combined
    errors of it. Erik's double Lorentzian on one saturated dip headed his report as 'x1 2.8633 ± 0.0005 GHz' where his
    run's analysis had found one line at 2.8703 ± 0.0003 GHz (round 5). One the analysis can't be set against (another
    reading, another row of a map, no number of that quantity, no error) is not contradicted. source ACCEPTED_FIT: the
    run's accepted result, set against the headline its own analysis had before the accept (hint: the analysis'
    headline_before): it still heads, as the person decided, and carries the caveat (why ""); accepted_fit: the kept
    fit the accept made the run's result, by its name."""
    if not isinstance(hint, dict) or hint.get("source") == ACCEPTED_FIT:
        return {}
    value, err = hint.get("value"), hint.get("error")
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return {}
    from ..units import spelled
    err = abs(float(err)) if isinstance(err, (int, float)) and not isinstance(err, bool) else 0.0
    reading, unit = str(hint.get("reading") or ""), spelled(str(hint.get("unit") or ""))
    want = result_name(str(hint.get("result") or hint.get("name") or ""))
    out: Dict[str, Tuple[str, str]] = {}
    for f, t in zip(found, of):
        tag = t.kept or (accepted_fit if source == ACCEPTED_FIT else "") or table_key(t)
        if f.source != source or (source == KEPT_FIT and not t.kept) or tag in out or \
                (reading and reading not in (t.key, f.reading)):
            continue
        if row_of(t) and hint.get("group") and row_of(t) != str(hint["group"]):
            continue
        same = [(r, n) for r, n in zip(t.rows, t.numbers) if n is not None and r and spelled(n[2] or "") == unit
                and (same_result(r[0], want) or (want in POSITIONS and set(result_names(r[0])) & set(POSITIONS)))]
        apart = [abs(n[0] - value) / math.hypot(n[1] or 0.0, err) if (n[1] or err) else None for _, n in same]
        if not same or any(a is None or a <= CONTRADICTS for a in apart):
            continue
        r, n = min(zip(same, apart), key=lambda x: x[1])[0]
        shown = str(hint.get("text") or numbers.shown(value, err or None, unit))
        if source == KEPT_FIT:
            out[tag] = ("the run's own analysis contradicts it (%s %s)" % (hint.get("name"), shown),
                        "kept fit “%s”: %s %s disagrees with the run's own analysis (%s %s); it is not the run's "
                        "result unless accepted" % (tag, r[0], r[1], hint.get("name"), shown))
        else:
            out[tag] = ("", "accepted %s: %s %s disagrees with what the run's own analysis found before it was "
                            "accepted (%s %s)" % ("fit “%s”" % accepted_fit if accepted_fit else "result", r[0], r[1],
                                                  hint.get("name"), shown))
    return out


def _roles(tables: Sequence[Table], guards: Sequence[str], settling: Sequence[str],
           given: Optional[Dict[str, str]], units: Optional[Dict[str, str]],
           ratios: Optional[Dict[str, Sequence[str]]] = None) -> Dict[str, str]:
    """Each reading's role: as the analysis gives them (ratio, signal, reference, rate, read-back, guard, clock,
    monitor), else by what the run knows (its guards and read-backs, those still settling, a read-back's tracking, no
    signal). A ratio's parts: the readings it is the ratio of (ratios), its denominator and its instrument's rates as
    the analysis names them; without ratios, by name (a unitless counter.contrast beside counter.signal and
    counter.reference). 'signal' alone is any reading's role, never a part's: a lock-in's peak beside an NV contrast
    was one."""
    out: Dict[str, str] = {}
    for t in tables:
        key = table_key(t)
        kind = table_kind(t)[1]
        if t.kept or not key:
            continue
        # a reading steady against what the run swept (an import's excitation column, 1 µA at every temperature)
        # shows nothing either (chart.not_a_headline): its plot goes after the results', cut first (Okafor, F221)
        out.setdefault(key, "read-back" if kind == "tracking" else "no signal" if kind in ("flat", "none") or
                       not_a_headline(t).startswith("no dependence on ") else "clock"
                       if t.excluded.endswith("against the clock") else "result")
    for g in guards:
        out[str(g)] = "guard or read-back"
    for s in settling:
        out[str(s)] = "settling"
    of = {str(p) for pair in (ratios or {}).values() if isinstance(pair, (list, tuple)) for p in pair}
    if given:
        given = {str(k): str(r or "") for k, r in given.items()}
        on = {k.split(".")[0] for k, r in given.items() if r == "ratio"}   # the instruments a ratio is of
        for k, r in given.items():
            part = r in ("reference", "rate") or k in of or (not of and r == "signal" and k.split(".")[0] in on)
            out[k] = "part" if on and part else r
        return out
    if ratios is not None:   # the analysis' ratios without its roles, or none to be told (an import's columns)
        for ratio, pair in ratios.items():
            out[str(ratio)] = "ratio"
            for p in pair if isinstance(pair, (list, tuple)) else ():
                if out.get(str(p), "result") in ("result", "no signal"):
                    out[str(p)] = "part"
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


def _named(found: Sequence[Finding], hint: Any) -> Optional[Finding]:
    """The automatic result the analysis' headline (its recipe's) is: of its reading, by its column or the name its
    chain gives it (R_xx), and by its row's own name (result: 'center', where the recipe says 'Dirac point'), else by
    the recipe's (π time for 'π time (the fit's first turn)'); its value decides between rows of one name. None: a
    number its results don't list. Found by the recipe's name alone, the row was listed twice (round 4's review)."""
    if not isinstance(hint, dict) or not hint.get("name"):
        return None
    reading = str(hint.get("reading") or "")
    mine = [f for f in found if f.source == AUTO and (not reading or reading in (f.reading, f.label))]
    value = hint.get("value")
    for name in (str(hint.get("result") or ""), str(hint["name"])):
        same = [f for f in mine if name and f.name == name] or \
            [f for f in mine if name and f.name.startswith(name + " ")]
        if same:
            return next((f for f in same if isinstance(value, (int, float)) and f.value is not None
                         and math.isclose(f.value, value, rel_tol=1e-6)), same[0])
    return None


def _hinted(found: List[Finding], hint: Any, named: Optional[Finding], roles: Dict[str, str],
            guards: Sequence[str], settling: Sequence[str], status: str, flag: str, issues: Sequence[str],
            used: Sequence[str]) -> List[Finding]:
    """The analysis' headline (its recipe's: named, among the results) first among the automatic results, after an
    accepted or a kept fit; one its results don't list is added, as long as nothing rules it out."""
    if not isinstance(hint, dict) or not hint.get("name"):
        return found

    def first(weight: float) -> int:   # after an accepted fit and a kept fit that weighs more, before any other
        return next((i for i, f in enumerate(found) if f.source == AUTO or (f.source == KEPT_FIT and f.weight < weight)),
                    len(found))
    if named is not None:
        found.remove(named)
        named.main = True
        named.weight = max([named.weight] + [f.weight for f in found if f.source == AUTO])
        found.insert(first(named.weight), named)
        return found
    value = hint.get("value")
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return found
    reading, name = str(hint.get("reading") or ""), str(hint["name"])
    # an accept's headline is that fit's own number, among its results already, or one a later accept superseded:
    # never a copy of it (Kenji's accepted tau and an automatic copy of his superseded one, round 4)
    if hint.get("source") == ACCEPTED_FIT or any(
            f.source != AUTO and reading in (f.reading, f.label) and one_result(f.name, name) for f in found):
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
    elif reading in guards or reading in settling or (g.role in NOT_RESULTS + ("part",) and g.role != "monitor"):
        g.why = "a %s's reading" % g.role   # a monitor's level the recipe names heads (a pump-down's pressure)
    elif questioned([i for i in issues if _questions(i, str(hint.get("result") or "")) or _questions(i, name)], used,
                    [reading], str(hint.get("group") or "")):
        g.why = WHY_QUESTIONED
    # by its weight: a fit the fit itself warns of never heads over it (Priya's warned Qi over her line's centre)
    found.insert(first(g.weight), g)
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
    from .collect import (SUPERSEDED, kept_order, kept_table, material_of, points_text, readings_not_results,
                          recipe_of, results_tables, runnotes_flag, standing, superseded_fits)
    folder = Path(folder)
    rec = rec if rec is not None else rundata.load(folder, with_rows=False)
    meta = rec.meta or {}
    analysis = standing(dict(analysis if analysis is not None else rec.analysis or {}))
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
    recipe, material = recipe_of(analysis), material_of(analysis)
    kept = kept_order(kept, accepted, recipe)   # as its report shows them: the accepted, the clean, the precise
    gone = set(superseded_fits(analysis))
    for f in kept:
        t = kept_table(f, recipe, material)
        if accepted and f.get("name") == accepted:   # its numbers head as the run's own result, not twice
            t.excluded = "the run's accepted result, among its results"
            t.title += ", the run's accepted result"
        elif f.get("name") in gone:   # accepted once, replaced since (collect.standing)
            t.excluded = SUPERSEDED
            t.title += ", accepted earlier, superseded by a later accept"
        tables.append(t)
    measures = columns.get("measures") or []
    status = str(meta.get("status") or "unfinished")
    cut = analysis.get("cut") if isinstance(analysis.get("cut"), dict) else {}
    rows = len(rec.rows) if getattr(rec, "rows", None) else "?"
    preliminary = str(cut.get("said") or "") or (
        "stopped after %s: preliminary" % points_text(meta.get("points", rows), meta.get("planned_points"))
        if status == "aborted" else "")
    context = analysis.get("context") if isinstance(analysis.get("context"), dict) else {}
    # a ratio's parts as the analysis found them; an import's columns share its file's name, not an instrument's, so
    # none is told by its name (a file's unitless R_ratio made every other column a part)
    ratios = context.get("ratios") if isinstance(context.get("ratios"), dict) else \
        {} if meta.get("imported") else None
    # what its accept said of the fit it made the run's result, and what to do next from there (_accept_fit keeps them)
    said = analysis.get("accepted_said") if isinstance(analysis.get("accepted_said"), dict) else {}
    step = next_of(folder, analysis, kept)
    chosen = numbers.prose(str(said.get("assessment") or ""))
    if not chosen:   # an accept made before Kelvin kept its words: what its analysis said of what it accepted
        took = [s for s in analysis.get("series") or [] if isinstance(s, dict) and isinstance(s.get("accepted"), dict)
                and s.get("summary") and not (accepted and isinstance(s.get("fit"), dict)
                                              and s["fit"].get("name") == accepted)]   # a kept fit's: build says it
        chosen = numbers.prose(" ".join(str(s["summary"]).strip().rstrip(".") + "." for s in took),
                               [r for s in took for r in s.get("results") or []])
    res = build(tables, readings_not_results(lab, meta, plan, measures),
                 list(dict.fromkeys(str(s["y"]) for s in analysis.get("series") or [] if s.get("unsettled"))),
                 status, runnotes_flag(folder), [str(i) for i in analysis.get("issues") or []],
                 sorted(set(re.findall(r"(?<![\w.])([A-Za-z_]\w*)\.\w", rec.plan_text or ""))),
                 run_id=folder.name, plan=str(plan.get("plan") if isinstance(plan, dict) and plan.get("plan")
                                              else meta.get("plan") or folder.name.split("-", 2)[-1]),
                 assessment=numbers.prose(str(analysis.get("assessment") or ""),
                                          [r for s in analysis.get("series") or [] for r in s.get("results") or []]),
                 step=step, preliminary=preliminary,
                 ended=str(meta.get("reason") or ""), roles=context_roles(context),
                 hint=analysis["headline"] if "headline" in analysis else NO_HINT,
                 units={str(c.get("key")): str(c.get("unit") or "") for c in measures if isinstance(c, dict)},
                 ratios=ratios, chosen=chosen,
                 held=run_conditions(rec, lab, plan, folder),
                 accepted_fit=str(accepted or ""), before=analysis.get("headline_before"))
    res.tables = res.shown(res.tables)
    head = res.headline
    if head is not None and head.source == ACCEPTED_FIT and said.get("next"):
        res.next = str(said["next"])   # the accepted fit's own next step, never the one it superseded (Erik)
    elif head is not None and head.source != AUTO and kept:   # a fit kept or accepted heads: the automatic model's
        res.next = next_step("fit_run", kept, accepted)       # step is about a model it replaced (Lucas, round 4)
    return res


def run_conditions(rec: Any, lab: Any, plan: Any = None, folder: Optional[Path] = None) -> List[str]:
    """The conditions a run's pages state under its title (its temperature, field, gate, excitation), each by the one
    rule (conditions.condition): held at a value only where it was held there; free, drifted or swept said so. Without
    the lab to read its settings by: what its record kept, never called held (conditions_held)."""
    from .conditions import of_record, sample_conditions
    measured = [str(m) for m in (plan.get("measure") or []) if isinstance(m, str)] if isinstance(plan, dict) else []
    if lab is None:
        return conditions_held((getattr(rec, "meta", None) or {}).get("held"), measured)
    return [c.text for c in sample_conditions(of_record(with_rows(rec, folder), lab), measured)]


def with_rows(rec: Any, folder: Optional[Path] = None) -> Any:
    """A record with its rows of numbers, read from its folder where it was loaded without them (what it measured
    of a read-back is its condition, never its start's one reading)."""
    if getattr(rec, "rows", None) or folder is None:
        return rec
    from types import SimpleNamespace
    from .. import rundata
    try:
        cols = rundata.columns(Path(folder))
        rows = [{k: float(a[i]) for k, a in cols.numbers.items()} for i in range(cols.n)]
    except Exception:   # no columns to read: its snapshots alone
        return rec
    return SimpleNamespace(meta=rec.meta, plan_text=rec.plan_text, snapshots=rec.snapshots, rows=rows)


def conditions_held(held: Any, measured: Sequence[str] = ()) -> List[str]:
    """The conditions a run held, as every slide and run page states them: its temperature, its field and the
    voltages it held (a gate), from what its record says it held (RunEngine.held); a reading where its set point is
    there too (tc.T_sample, not tc.setpoint); last, the excitation of an instrument it measured with (a lock-in's
    amplitude: measured, the instruments it read). A drive's other settings (a compliance, a rate, a range) are no
    condition of the sample. Prof. Adeyemi's slides never said T = 8 K or smu.V = 1.5 V (round 4), nor the 100 mV
    excitation she measured with (round 5)."""
    if not isinstance(held, dict):
        return []
    kinds: Dict[str, List[Tuple[str, str]]] = {"K": [], "T": [], "V": [], "excitation": []}
    for key, shown in held.items():
        unit = str(shown).rsplit(" ", 1)[-1] if " " in str(shown) else ""
        base = unit[1:] if len(unit) > 1 and unit[0] in "mµnk" else unit
        param = str(key).split(".", 1)[-1].lower()
        if base in ("V", "A") and re.search(r"amplitude|excitation", param) and \
                str(key).split(".", 1)[0] in {str(m).split(".", 1)[0] for m in measured}:
            kinds["excitation"].append((str(key), str(shown)))
            continue
        if base not in kinds or (base == "V" and re.search(r"amplitude|compliance|limit|range|excitation", param)):
            continue
        kinds[base].append((str(key), str(shown)))
    out = []
    for base in ("K", "T", "V", "excitation"):
        found = kinds[base]
        for inst in sorted({k.split(".")[0] for k, _ in found}):   # where it is, where its set point is there too
            mine = [kv for kv in found if kv[0].split(".")[0] == inst]
            readings = [kv for kv in mine if re.search(r"actual|sample|^t_", kv[0].split(".", 1)[-1], re.I)]
            if readings and len(mine) > len(readings):
                found = [kv for kv in found if kv[0].split(".")[0] != inst or kv in readings]
        out += ["%s %s" % kv for kv in found]
    return out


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


def next_of(folder: Path, analysis: Dict[str, Any], kept: Optional[Sequence[Dict[str, Any]]] = None) -> str:
    """The run's next step as it stands now (next_step): its analysis' own, the fits kept with it (kept: as
    fitting.stored gives them; read from the run where not given) and the one it accepted. What of_run gives every
    report and the chat, and the portal's Analysis pane and Runs view show (they read the analysis' own: Kenji's two
    fits kept, 'fit them (fit_run)' there still)."""
    if kept is None:
        try:
            from .. import fitting
            kept = fitting.stored(Path(folder))
        except Exception:   # no h5py, or its fits can't be read now: the analysis' own
            kept = []
    given = analysis.get("accepted_fit") if isinstance(analysis, dict) else None
    return next_step(str((analysis or {}).get("next") or ""), kept,
                     given.get("name") if isinstance(given, dict) else None)


def next_step(said: str, kept: Sequence[Dict[str, Any]], accepted: Optional[str] = None) -> str:
    """What to do next, as the run stands now: the analysis' own step, unless fits were kept with the run since and it
    still says to fit them (Kenji's scan report said 'fit them (fit_run)' after two fits were kept, round 3)."""
    good = [str(f.get("name")) for f in kept if not f.get("failed")]
    if not good or not re.search(r"\bfit_run\b|\bfit (them|it)\b", said):
        return said
    if accepted and accepted in good:
        return "The fit “%s” is the run's result (accepted); set it beside other runs (plot_runs) or cite it in a " \
               "notebook entry." % accepted
    return "Fits kept: %s. Make the one that describes the data the run's result (analyze_run with its name as the " \
           "model and accept: true), or compare them on a figure (plot_runs with fit)." % ", ".join(
               "“%s”" % g for g in good[:4])


TOOL_SAID = re.compile(r"\s*\((?:[^()]*?\b(?:analyze_run|fit_run|plot_runs|run_python|make_report|find_runs|query_runs|"
                       r"get_trace|look_at|redate_import|import_data|accept: true)\b[^()]*)\)")
# a tool named outside brackets is what does something, as the analysis' steps name it ("analyze_run without a model
# chooses the shape they show"): a noun in its place keeps the sentence one ("analyse it again" broke it: review)
TOOL_WORDS = {"analyze_run": "an analysis", "fit_run": "a fit", "plot_runs": "a plot of the runs together"}


def for_people(step: str) -> str:
    """A next step as a report, a slide or a notebook export says it to people: without the tool calls the chat's
    model is told to make ("(analyze_run with its name as the model and accept: true)", "(plot_runs with fit)"). Okafor's
    PDF and ELN read 'the run's result (analyze_run with its model and accept: true)' (round 5); the chat keeps them."""
    out = TOOL_SAID.sub("", str(step or ""))
    out = re.sub(r"(^|[.!?]\s+)?\b(%s)\b" % "|".join(TOOL_WORDS),   # a sentence's first word with a capital
                 lambda m: (m.group(1) or "") + (TOOL_WORDS[m.group(2)].capitalize() if m.group(1) is not None
                                                 else TOOL_WORDS[m.group(2)]), out)
    return re.sub(r"\s+([,.;:])", r"\1", re.sub(r"  +", " ", out)).strip()


def latest_steps(parts: Sequence[Any], stories: Sequence["Story"] = ()) -> List[Tuple[str, str]]:
    """What's next over runs, decided here for the runs report, its slides and the master report: each measurement's
    latest run's step (run_measurement, whatever its plan was called), by its plan's name, said for people (for_people);
    a measurement whose runs already tell their result against a condition (stories) has done what 'see how it changes
    with a second parameter' asks. Mei's good sweep answered her dead one's "No signal: raise the excitation"; Prof.
    Adeyemi's master report still said 'widen the sweep range' after the wide sweep that did it, and Tomás's T series
    'see how its curvature changes with a second parameter' (round 5)."""
    latest: Dict[Tuple[str, ...], Tuple[str, str, str]] = {}
    told = {r for s in stories for r in s.runs}
    for p in sorted(parts, key=lambda p: str(getattr(p, "at", "") or getattr(p, "started", "") or "")):
        key = run_measurement(p)
        latest.pop(key, None)
        latest[key] = (p.plan, str(getattr(p, "next", "") or ""), p.run_id)
    out: List[Tuple[str, str]] = []
    for plan, step, run in latest.values():
        if run in told and re.search(r"with a second parameter", step):
            continue
        said = for_people(step)
        if said and said not in [s for _, s in out]:
            out.append((plan, said))
    return out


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

def key_numbers(results: Sequence[Tuple[str, RunResult]], n: int = 6,
                stories: Sequence[Story] = ()) -> List[Tuple[str, str]]:
    """A report's key numbers over several runs (plan, result): each run's headline first, then its others; the most
    telling first, a run a person flagged key before the rest; a guard's or a read-back's only where no run has
    another; a value its measurement's runs share, or agree on within their errors, once ("center, gate_sweep ×3");
    one that moves with the condition the runs differ by (stories: across), its first and last value over it; values
    that differ beyond their errors otherwise are left to the tables, unless the report would have no key number at
    all: then the span they cover (a report of three gate sweeps had none: 0.3.62's review)."""
    found: Dict[Tuple[str, str, str, str, int], List[Finding]] = {}
    plans: Dict[Tuple[str, str, str, str, int], List[str]] = {}
    for plan, res in results:
        mine: Dict[Tuple[str, str, str, str, int], Finding] = {}
        for f in _one_each(res.heads):   # each run's first of a name: its headline (an accepted fit's centre, not the
            mine.setdefault(measurement(f), f)   # automatic)
        for key, f in mine.items():
            found.setdefault(key, []).append(f)
            plans.setdefault(key, [])
            if plan not in plans[key]:
                plans[key].append(plan)
    others = any(f.weight >= 0 for _, res in results for f in res.heads)
    ranked: List[Tuple[Tuple[int, bool, bool, float, int, int], Finding, str]] = []
    for i, (plan, res) in enumerate(results):
        for j, f in enumerate(_one_each(res.heads)):
            if f.weight <= GUARDED and others:   # Mei's dead sweep's leakage
                continue
            ranked.append(((min(j, 1), res.flag != "key", res.status != "done", -f.weight, i, j), f, plan))
    # a run's result that several of its readings give (three scans' 1/e delay) is said with its reading
    several = {id(f) for _, res in results for f in _one_each(res.heads)
               if sum(1 for g in _one_each(res.heads) if same_result(f.name, g.name) and g.x == f.x) > 1}
    out: List[Tuple[str, str]] = []
    seen = set()
    points: Dict[Tuple[str, ...], Tuple[str, str, str, str, int]] = {}   # one result at one point, the first tiled
    spread: List[Tuple[str, str]] = []
    for _, f, plan in sorted(ranked, key=lambda e: e[0]):
        key = measurement(f)
        fs = found[key]
        if key in seen or not any(g is f for g in fs):
            continue
        # one result at different points (a change at 2 T, another run's at ±1 T) is never set side by side: the
        # tables give each at its own (Tomás's tiles read 79.9 % beside 20.0 %, round 5)
        if points.setdefault(_at_point(key), key) != key:
            continue
        k = len(fs)
        if len({g.text for g in fs}) > 1:
            tile = next((t for t in (s.tile(key) for s in stories) if t is not None), None)
            if tile is not None:   # it moves with what the runs differ by: its story, first and last
                seen.add(key)
                out.append(tile)
                continue
            if not _agree(fs):
                if not spread:
                    spread = [_span(fs, ", ".join(plans[key]))]
                continue
            seen.add(key)
            out.append((f.text, "%s, %s ×%d, agreeing within their errors" % (_tiled(f, id(f) in several),
                                                                               ", ".join(plans[key]), k)))
            continue
        seen.add(key)
        out.append((f.text, "%s, %s%s" % (_tiled(f, id(f) in several), ", ".join(plans[key]),
                                          " ×%d" % k if k > 1 else "")))
    return (out or spread)[:n]


def _one_each(heads: Sequence[Finding]) -> List[Finding]:
    """A run's numbers that may head a report, its value of each result once: a fit kept beside the automatic
    analysis gives no second of what the run's first already gives (one name, chart.result_name, against one setting).
    Kenji's report headed '6.23 ± 0.04 ps tau, GaAs_pp_dec20_units  6.21 ± 0.06 ps tau, GaAs_pp_dec20_units', his kept
    average's tau and the automatic analysis' scan 1 (round 5)."""
    out: List[Finding] = []
    for f in heads:
        if any(g.source != f.source and g.x == f.x and same_result(g.name, f.name) for g in out):
            continue
        out.append(f)
    return out


def _tiled(f: Finding, reading: bool = False) -> str:
    """A key number's words: its name, the fit that gives it where a person kept one ("tau (kept fit “avg3”)") or the
    reading it is of where the run's other readings give it too (reading: "1/e over (scan2)"), and what its fit warns
    of."""
    name, _, warns = f.said.partition(WARNS)
    of = f.label if f.source == KEPT_FIT or reading else ""
    return name + (" (%s)" % of if of else "") + (WARNS + warns if warns else "")


def _at_point(key: Tuple[str, str, str, str, int]) -> Tuple[str, ...]:
    """A measurement's result without the point it is at ('change at magnet.B = 2 T': 'change at magnet.B')."""
    return (key[0], re.sub(r"\s*=\s*\S.*$", "", key[1])) + tuple(str(k) for k in key[2:])


def _agree(fs: Sequence[Finding]) -> bool:
    """Whether runs' values of one result agree within their errors (each pair within twice their errors combined):
    one value, said once."""
    if any(f.value is None or not f.error for f in fs):
        return False
    return all(abs(a.value - b.value) <= 2 * math.hypot(a.error, b.error) for a in fs for b in fs)


def _span(fs: Sequence[Finding], plans: str) -> Tuple[str, str]:
    """Runs' values of one result that differ beyond their errors, as the span they cover."""
    got = sorted((f for f in fs if f.value is not None), key=lambda f: f.value)
    if len(got) < 2:
        return fs[0].text, "%s, %s" % (fs[0].said, plans)
    lo, hi = got[0], got[-1]
    return ("%s to %s" % (lo.text, hi.text), "%s, %s ×%d, differing beyond their errors" % (lo.said, plans, len(fs)))


def measurement(f: Finding) -> Tuple[str, str, str, str, int]:
    """The kind of measurement a number is of, whatever its plan was called: its reading, its name, what it was told
    against, the analysis' kind of curve and which of its curve's rows of that name it is (Mei's dirac_sweep and
    dirac_sweep_day2 measured one Dirac point, and her device report found no trend: round 3). Every path that sets
    runs' numbers beside each other goes by it: trends, Devices compared, the reports' key numbers. A result at the
    other sign of a point is of the same one, as the results tables' column has it (a change at magnet.B = -2 T is
    one at 2 T: Hana's 2 K and 8 K runs, round 5)."""
    return f.reading, re.sub(r"= [-±](?=\d)", "= ", re.sub(r"\s*\(.*\)$", "", f.name)), f.x, f.kind, f.nth


def run_measurement(part: Any) -> Tuple[str, ...]:
    """The measurement a run (a report's part) is of, whatever its plan was called: the sample, what it swept and
    what it read; a script's, which says neither, by its name. What a report's What's next (the latest of each
    measurement's) and a brief's plots (one of each, its most telling run's) go by: Mei's dead dirac_sweep and her
    good dirac_sweep_day2 are one measurement, D7's and FA07's gate sweeps two."""
    import yaml
    try:
        plan = yaml.safe_load(getattr(part, "plan_text", "") or "")
    except yaml.YAMLError:
        plan = None
    plan = plan if isinstance(plan, dict) else {}
    swept = sorted(str(k) for k in plan.get("sweep") or {}) if isinstance(plan.get("sweep"), dict) else []
    read = sorted(str(m) for m in plan.get("measure") or [] if isinstance(m, str)) \
        if isinstance(plan.get("measure"), list) else []
    device = str(getattr(part, "device", "") or "")
    return (device, ",".join(swept), ",".join(read)) if swept or read else (device, str(part.plan))


# ------------------------------------------------------------------ plots

def chart_rank(chart: Chart, res: RunResult) -> int:
    """Where a run's plot goes among its plots: its headline's figure first, then its other results, a ratio's
    parts, readings that show nothing, and read-backs, guards and clocks last (what a page limit cuts first)."""
    reading = chart.reading or chart.title.split(" (")[0]
    head = res.headline
    if chart.title.startswith("Kept fit"):
        name = chart.title.split("“", 1)[-1].split("”", 1)[0]
        # the fit an accept made the run's result is its figure: a two-page report kept Kenji's automatic scan-1 plot
        # (tau 8.3 ps) beside his accepted average's 8.02 ps (round 5)
        if (head is not None and head.fit == name) or (res.accepted_fit and name == res.accepted_fit):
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

def measurements(parts: Sequence[Any]) -> List[List[Any]]:
    """Runs of a report by the measurement they are (run_measurement, whatever their plans are called), in the order
    of each one's first run: Tomás's MR_2K_Vg0 ... MR_8K_Vg0 are one measurement at four temperatures (round 4)."""
    by: Dict[Tuple[str, ...], List[Any]] = {}
    for p in parts:
        by.setdefault(run_measurement(p), []).append(p)
    return list(by.values())


def differing(group: Sequence[Any]) -> Optional[str]:
    """What tells runs of one measurement apart, by what differs between them: a temperature, a field, another
    setting at the start (None: nothing does). A reading is what a run found, or noise, never what it was at: only a
    temperature's or a field's tells runs apart, beyond its noise (5 %, and its drive's tolerance); a setting, where its
    instrument is the plan's (an idle NV counter's rate told three identical transport runs apart: round 4's review).
    A setting every run's own setup made comes before a reading of where the lab was before it (the start's
    thermometer, read before the setup took it elsewhere)."""
    states = [getattr(p, "state", None) or {} for p in group]
    keys = [k for k in states[0] if all(k in s for s in states[1:])]
    used = {i for p in group for i in getattr(p, "used", None) or []}
    own, written = _set_by_plan(group)

    def differs(k: str) -> bool:   # a setting by its value as set; a reading only beyond its noise
        got = [s[k] for s in states]
        values = len({g[1] for g in got})
        unit, setting = got[0][2], len(got[0]) > 3 and bool(got[0][3])
        # a series may come back to a value it was set at (a T series' repeat at 2 K, a drift check: review); any
        # other setting, and a reading, tells runs apart only where every run's differs
        again = setting and (unit in CONDITIONS or k in own)
        if values < 2 or (values < len(group) and not again):
            return False
        if setting:
            return unit in CONDITIONS or k.split(".")[0] in used or ("." not in k and k in own)
        if unit not in CONDITIONS:
            return False
        noise = max([float(g[4]) for g in got if len(g) > 4 and isinstance(g[4], (int, float))] + [0.0])
        ordered = sorted(g[0] for g in got)
        return all(b - a > max(0.05 * max(abs(a), abs(b)), noise) for a, b in zip(ordered, ordered[1:]))
    differ = [k for k in keys if differs(k)]
    # a temperature, then a field, then the rest; what each run's setup set, then a reading of it before its set point
    # (where it was, not asked), then the other settings
    differ.sort(key=lambda k: (0 if states[0][k][2] == "K" else 1 if states[0][k][2] == "T" else 2,
                               0 if k in own else 1 if not (len(states[0][k]) > 3 and states[0][k][3]) else 2,
                               written.get(k, len(written)), k))
    return differ[0] if differ else None


def _set_by_plan(group: Sequence[Any]) -> Tuple[set, Dict[str, int]]:
    """What every run's own plan set (its setup; a script's params, as its queue item gave them), and a script's params
    in the order written (VMAX before NPTS)."""
    import yaml
    setups: List[set] = []
    written: Dict[str, int] = {}
    for p in group:
        try:
            plan = yaml.safe_load(getattr(p, "plan_text", "") or "")
        except yaml.YAMLError:
            plan = None
        setup = plan.get("setup") if isinstance(plan, dict) and isinstance(plan.get("setup"), dict) else {}
        params = plan.get("params") if isinstance(plan, dict) and isinstance(plan.get("params"), dict) else {}
        setups.append({str(k) for k in setup} | {str(k) for k in params})
        for k in params:
            written.setdefault(str(k), len(written))
    return (set.intersection(*setups) if setups else set()), written


def told_against(group: Sequence[Any]) -> Optional[str]:
    """The condition runs of one measurement were measured at by design, which their results are told against
    (across: a table, a plot of each result against it, the device report's Trends): what tells them apart (differing)
    where it is a temperature or a field, wherever it came from, or a setting every run's own plan set (a gate, a
    script's VMAX); None for one another run left behind, which still tells them apart in their titles but makes no
    series of them: two repeats of a gate sweep, a noise check's lock-in sensitivity left between them, were told
    'against sensitivity' and their drift over time never shown (review)."""
    k = differing(group)
    if not k:
        return None
    state = getattr(group[0], "state", None) or {}
    return k if state[k][2] in CONDITIONS or k in _set_by_plan(group)[0] else None


def tell_apart(parts: Sequence[Any]) -> Dict[str, str]:
    """For runs of one measurement in one report (measurements, whatever their plans are called), what tells each
    apart: the condition that differs (differing), else, for runs of one plan, when it ran, else its id ({run_id:
    "T_sample 1.60 K"}). Alex's report showed two identical 'I vs V gate_leak.py' panels, one at 1.6 K and one at 4 K
    (round 3); Tomás's MR_2K_Vg0 ... MR_8K_Vg0 panels said no temperature (round 4)."""
    out: Dict[str, str] = {}
    for group in measurements(parts):
        if len(group) < 2:
            continue
        k = differing(group)
        if k:
            # a gate beside a T series: each run says both (Tomás's 9 K run at 2 V)
            out.update(_labels(group, k, apart_by(group, k)))
            continue
        by: Dict[str, List[Any]] = {}
        for p in group:   # nothing differs: runs of one plan by when they ran (other plans' names tell them apart)
            by.setdefault(p.plan, []).append(p)
        for same in by.values():
            if len(same) < 2:
                continue
            times = [str(getattr(p, "at", "") or "")[11:16] for p in same]
            days = [str(getattr(p, "at", "") or "")[:10] for p in same]
            if all(times) and len(set(zip(days, times))) == len(same):
                for p, t, d in zip(same, times, days):
                    out[p.run_id] = ("%s %s" % (d, t)) if len(set(days)) > 1 else "at %s" % t
                continue
            for p in same:
                out[p.run_id] = "run %s" % p.run_id
    return out


def apart_by(group: Sequence[Any], k: str) -> List[str]:
    """The settings besides k that every run's own plan set and that differ between them (a gate voltage beside a
    T series, a protocol beside an MW power): runs apart by one are labelled by it and never one trend (across)."""
    states = [getattr(p, "state", None) or {} for p in group]
    own, _ = _set_by_plan(group)
    inst, unit = k.split(".", 1)[0], states[0][k][2] if k in states[0] else ""
    out = []
    for key in sorted(x for x in own if "." in x):   # an instrument's setting; a script's own knobs tell runs apart
        got = [s.get(key) for s in states]            # by the first that differs (differing)
        if key == k or any(g is None or not (len(g) > 3 and g[3]) for g in got):
            continue
        if key.split(".", 1)[0] == inst and got[0][2] == unit:   # k's own set point (tc.setpoint beside T_sample)
            continue
        if len({str(g[1]) for g in got}) > 1:
            out.append(key)
    return out


def _said(p: Any, key: str) -> str:
    """A setting as a label says it: "protocol cw", "smu.V 2 V" (never "V 2 V")."""
    short = key.split(".", 1)[-1]
    return "%s %s" % (key if short == p.state[key][2] else short, p.state[key][1])


def _labels(group: Sequence[Any], k: str, also: Sequence[str] = ()) -> Dict[str, str]:
    """Each run of a group by the condition that tells them apart ("setpoint 2 K") and the other settings they differ
    in (also: apart_by, "smu.V 2 V"); a run at values another of them was at too (a T series' repeat at 2 K) by when it
    ran besides ("setpoint 2 K, at 22:40"), else by its id."""
    short = k.split(".", 1)[-1]
    out: Dict[str, str] = {}
    for p in group:
        shown = str(p.state[k][1])
        same = [q for q in group if all(str(q.state[a][1]) == str(p.state[a][1]) for a in [k] + list(also))]
        label = ", ".join(["%s %s" % (short, shown)] + [_said(p, a) for a in also])
        if len(same) > 1:
            at = str(getattr(p, "at", "") or "")
            days = {str(getattr(q, "at", "") or "")[:10] for q in same}
            label += ", " + (("%s %s" % (at[:10], at[11:16]) if len(days) > 1 else "at " + at[11:16])
                             if at[11:16] else "run " + p.run_id)
        out[p.run_id] = label
    return out


# ------------------------------------------------------------------ the story across runs

@dataclass
class Story:
    """Runs of one measurement that differ by a condition, told against it: each shared result's value at each
    condition (a table, a plot of the value against the condition) and the runs' curves overlaid, each labelled by
    its condition. Tomás's T series of MR runs had no curvature(T) or R0(T) anywhere in its report (round 4)."""
    condition: str                       # tc.T_sample
    unit: str                            # K
    runs: List[str]                      # run ids, by the condition
    plans: List[str]
    at: List[Tuple[float, str]]          # each run's condition: value, as shown
    rows: List[Tuple[str, List[Optional[Finding]]]]   # each shared result: its said name, each run's finding
    table: Optional[Table] = None
    charts: List[Chart] = field(default_factory=list)   # the values against the condition, then the overlay
    overlaid: bool = False               # its last chart draws every run's curve
    within: str = ""                     # what else its runs were all set at, where other runs were not ("smu.V 0 V")

    @property
    def title(self) -> str:
        return "%s against %s%s" % (", ".join(name for name, _ in self.rows[:2]) or "the runs",
                                    self.condition.split(".", 1)[-1], ", " + self.within if self.within else "")

    @property
    def span(self) -> str:
        """The condition's range as said: "T_sample 2.00 K to 8.00 K", and what else its runs were all set at."""
        return "%s %s to %s%s" % (self.condition.split(".", 1)[-1], self.at[0][1], self.at[-1][1],
                                  ", " + self.within if self.within else "")

    def tile(self, key: Tuple[str, str, str, str, int]) -> Optional[Tuple[str, str]]:
        """A key number for a result that moves with the condition: its first and last value, and what it is."""
        for name, found in self.rows:
            got = [f for f in found if f is not None]
            if len({(f.source, f.fit) for f in got}) > 1:   # a pair of two different fits is no change of one
                continue                                     # (Elena's two kept fits, told 'over tc': W071)
            if len(got) >= 2 and measurement(got[0]) == key:
                first, last = got[0], got[-1]
                unit = last.text.rsplit(" ", 1)[-1] if " " in last.text else ""
                unit = unit if re.search(r"[^\d.()e+\-±]", unit) else ""   # a unit, never an uncertainty's digits
                head = first.text[:-len(unit)].rstrip() if unit and first.text.endswith(" " + unit) else first.text
                return ("%s → %s" % (head, last.text),   # one unit, at its end, as a key number has room for
                        "%s, %s, over %s (%d runs)" % (first.said, first.label, self.span, len(got)))
        return None


def across(parts: Sequence[Any], most: int = 4) -> List[Story]:
    """The stories of a report's runs (Story): each measurement of two runs or more whose runs differ by a condition
    (differing), its results that at least two of them found (their RunResults' heads: never a stopped, flagged or
    questioned run's number), the condition ascending. Decided here for the runs report's 'Across runs', its slides and
    its key numbers."""
    out: List[Story] = []
    # a theory curve is never a point of a trend across measured runs (Elena, W070)
    parts = [p for p in parts if not str(getattr(p, "badge", "") or "").startswith("theory")]
    for group in measurements(parts):
        if len(group) < 2:
            continue
        k = told_against(group)
        if not k or not all(isinstance(p.state[k][0], (int, float)) for p in group):
            continue
        # runs apart by another setting each one's plan set (a gate) are a trend only among those set alike, each
        # labelled by it; never one trend of rows at different gates (Tomás's 2 V run in a 0 V T series)
        also = apart_by(group, k)
        alike: Dict[Tuple[str, ...], List[Any]] = {}
        for p in group:
            alike.setdefault(tuple(str(p.state[a][1]) for a in also), []).append(p)
        for same in alike.values():
            if len(same) > 1 and len({str(p.state[k][1]) for p in same}) > 1:
                story = _story(same, k, most, ", ".join(_said(same[0], a) for a in also))
                if story is not None:
                    out.append(story)
    return out


def _story(group: Sequence[Any], k: str, most: int, within: str) -> Optional[Story]:
    """One story of runs of one measurement against k (across)."""
    from .chart import PALETTE
    group = sorted(group, key=lambda p: float(p.state[k][0]))
    results = [run_result(p) for p in group]
    keys: List[Tuple[str, str, str, str, int]] = []
    names: Dict[Tuple[str, str, str, str, int], str] = {}
    for res in results:
        for f in res.heads:
            if f.weight < 0 or f.name in numbers.SECONDARY or f.value is None:
                continue
            key = measurement(f)
            if key not in keys:
                keys.append(key)
                names[key] = f.name
    rows = []
    for key in keys:
        found = [next((f for f in res.heads if measurement(f) == key and f.weight >= 0), None) for res in results]
        if sum(f is not None for f in found) >= 2:
            rows.append((names[key], found))
    # a feature's position no run found away from 0 (the field of R_xx's minimum, ±20 µT each) is noise, never
    # a trend against the condition (Tomás, W009)
    rows = [(name, found) for name, found in rows if not (name.startswith("at ") and all(
        f is None or (f.value is not None and f.error is not None and abs(f.value) <= 2 * f.error)
        for f in found))]
    if not rows:
        return None
    rows = rows[:most]
    unit = str(group[0].state[k][2])
    story = Story(condition=k, unit=unit, runs=[p.run_id for p in group], plans=[p.plan for p in group],
                  at=[(float(p.state[k][0]), str(p.state[k][1])) for p in group], rows=rows, within=within)
    short = k.split(".", 1)[-1]
    table_rows = [[shown, p.plan] + [found[i].text if found[i] is not None else "—" for _, found in rows]
                  for i, ((_, shown), p) in enumerate(zip(story.at, group))]
    story.table = Table([short, "run"] + [name for name, _ in rows], table_rows,
                        "%s at each %s" % (", ".join(name for name, _ in rows), short))
    for n, (name, found) in enumerate(rows[:2]):   # each value against the condition
        pts = [(x, f) for (x, _), f in zip(story.at, found) if f is not None and f.value is not None]
        first = pts[0][1]
        # the plotted quantity by its name: a feature's position is no reading's value ('R_xx at magnet.B_actual
        # (µT)' plotted the field of R_xx's minimum: Tomás, W009)
        title = "%s %s" % (first.label, name) if not name.startswith("at ") else "%s at the %s %s" % (
            name[3:], first.label, rows[n - 1][0] if n else "feature")
        story.charts.append(Chart(title, k, unit, first.unit,
                                  [Series(name, [x for x, _ in pts], [f.value for _, f in pts])],
                                  "%s of each run against its %s (%d runs%s)." % (
                                      name, short, len(pts), ", " + within if within else ""),
                                  reading=first.reading))
    overlay = _overlay(group, story, PALETTE, _labels(group, k))
    if overlay is not None:
        story.charts.append(overlay)
        story.overlaid = True
    return story


def _overlay(group: Sequence[Any], story: Story, palette: Sequence[str], labels: Dict[str, str]) -> Optional[Chart]:
    """The runs' first plots on one, each run's curve in its colour and named by its condition (labels: _labels),
    where they share their axes (the same reading against the same setting, in one unit): what a T series is to be
    read from."""
    firsts = [p.charts[0] for p in group if getattr(p, "charts", None)]
    if len(firsts) != len(group) or len({(c.title, c.x_key, c.x_unit, c.y_unit) for c in firsts}) != 1:
        return None
    if any(sum(1 for s in c.series if not s.guide and not s.fit) > 2 for c in firsts):
        return None   # a map's rows: one of them is no run's curve (Tomás's 2 K map drawn by its Vg = -4 V row: W013)
    short = story.condition.split(".", 1)[-1]
    series: List[Series] = []
    for k, (chart, p) in enumerate(zip(firsts, group)):
        color = palette[k % len(palette)]
        data = [s for s in chart.series if not s.guide]
        if sum(1 for s in data if not s.fit) != 1:   # a map's rows, or a there-and-back's legs: one curve a run only
            data = [s for s in data if not s.fit][:1]
        for s in data:
            series.append(Series("fit" if s.fit else labels[p.run_id], s.xs, s.ys, fit=s.fit, color=color))
    first = firsts[0]
    return Chart(first.title, first.x_key, first.x_unit, first.y_unit, series,
                 "Each run's %s, by its %s (%s)." % (first.title, short, ", ".join(s for _, s in story.at)),
                 y_key=first.y_key, reading=first.reading)
