"""What a report says, independent of the format it is written in."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .chart import Chart, Table

Drawing = Tuple[float, float, List[Any]]   # a drawing as pulses lays one out: width, height, its operations


def swept_said(sweep: List[str], reached: List[str]) -> List[Tuple[str, str]]:
    """What a run swept, as every writer says it (its reports, slides, ELN and provenance): a stopped run's plan said
    as planned, then what it reached (Collector._reached_lines). Mei's device record gave a stopped sweep's ±15 V as
    explored, and its provenance said 'swept: smu.V: -15 V to 15 V' of a gate that stopped at -12.05 V (round 4)."""
    if not sweep:
        return []
    if not reached:
        return [("Swept", "; ".join(sweep))]
    return [("Swept (planned)", "; ".join(sweep) + "; reached " + "; ".join(reached))]


@dataclass
class RunPart:
    run_id: str
    plan: str
    status: str                       # done, aborted, ...
    when: str                         # "Oct 17 2026, 22:17-22:22"
    duration: str
    points: str                       # "63 of 63"
    operator: str                     # the person responsible (provenance.operator_of): never Kelvin's AI
    reason: str = ""
    submitted: str = ""               # what submitted it, when not the operator: "Kelvin's AI"
    importer: str = ""                # an import's: who imported it, and when (provenance.importer_of)
    at: str = ""                      # when its data was taken (ISO): an import's by its file, as when says
    device: str = ""                  # the sample measured, if one was mounted
    project: str = ""                 # its project ("General" outside every project)
    protection: List[str] = field(default_factory=list)   # the device protection in force while it ran, in words
    notes: List[str] = field(default_factory=list)        # the notes on it that stand (runnotes.line)
    badge: str = ""                   # what it is besides a measurement ("computed by run_python, not measured")
    used: List[str] = field(default_factory=list)         # the instruments its plan names or it left changed
    plan_text: str = ""
    sweep: List[str] = field(default_factory=list)       # "smu.V: 0 ... 4 V, step 0.2 V"
    reached: List[str] = field(default_factory=list)     # a stopped run's: "smu.V: -12.05 V (planned -15 V to 15 V)"
    setup: List[str] = field(default_factory=list)       # "lockin.amplitude 50 mV"
    measured: List[str] = field(default_factory=list)
    charts: List[Chart] = field(default_factory=list)
    assessment: str = ""
    next: str = ""
    results: List[Table] = field(default_factory=list)
    issues: List[str] = field(default_factory=list)
    conditions: List[Tuple[str, str]] = field(default_factory=list)   # instrument, its values at the start
    away: List[str] = field(default_factory=list)                     # drives away from safe at the start
    found: List[Tuple[str, str]] = field(default_factory=list)        # the plan's instruments: settings it left alone
    timing: List[str] = field(default_factory=list)                   # the pulse sequence it played, every edge
    drawing: Optional[Drawing] = None                                 # that sequence drawn, as its card drew it
    # the sequences it played, built again from its record (where, sequence): at a swept time's first and last value
    sequences: List[Tuple[str, Any]] = field(default_factory=list, repr=False, compare=False)
    changes: List[str] = field(default_factory=list)                  # drives that ended somewhere else
    unread: List[str] = field(default_factory=list)                   # drives the end couldn't read: where, unknown
    events: List[Tuple[str, str]] = field(default_factory=list)       # time, approvals, trips, alarms
    # how it was approved as it began (provenance.mode_lines): the approval mode, who turned auto mode on, a dry run
    # first. Every writer says it beside its approvals, as run_provenance and the ELN do (F090, Q061)
    mode: List[str] = field(default_factory=list)
    guards: List[str] = field(default_factory=list)   # its guards (a leakage), read-backs of its settings: no results
    settling: List[str] = field(default_factory=list)   # read-backs of what it held, still settling: never its result
    preliminary: str = ""   # a run that ended before its plan did, where and why (analysis.cut_short): heads nothing
    flag: str = ""          # a person's flag on it (bad, check, key): one flagged bad or to check heads nothing
    result: Optional[Any] = None   # its RunResult (reports.result): what every writer renders its numbers from
    # its settings and readings at the start that have a unit: {key: (value, as shown, unit, a setting[, a reading's
    # noise])}, to tell repeated runs of one plan apart (result.tell_apart)
    state: Dict[str, Tuple[Any, ...]] = field(default_factory=dict)
    swept_keys: List[str] = field(default_factory=list)   # the settings it swept: runs that swept others are apart

    def swept(self) -> List[Tuple[str, str]]:
        """What it swept, as every writer says it (swept_said)."""
        return swept_said(self.sweep, self.reached)

    def approvals(self) -> List[Tuple[str, str]]:
        """What every report lists under its approvals and alarms, each (when or what, its line): how it was approved
        as it began first ("Approval mode": mode), then its cards, trips and alarms (events). A run auto mode let go
        ahead inside its ranges, or one after a dry run, said neither in its reports (review of 0.3.64, Q061)."""
        return ([("Approval mode", "; ".join(self.mode))] if self.mode else []) + list(self.events)

    def people(self) -> str:
        """Who a page's header names (provenance.operator_of's operator and submitter), short: "operator Ada (portal)
        via Kelvin's AI"; "submitted by Kelvin's AI" where nobody can be named; an import's "measured elsewhere,
        imported by ..." (its importer is never its operator: Ngozi, W042); "" for neither."""
        if self.importer:   # who, without when: a header's line stays short
            return "%s, %s by %s" % ("computed" if self.operator.startswith("none") else "measured elsewhere",
                                     "kept" if self.operator.startswith("none") else "imported",
                                     self.importer.rsplit(", ", 1)[0])
        if self.operator and not self.operator.startswith("not recorded"):
            return "operator %s%s" % (self.operator, " via %s" % self.submitted if self.submitted else "")
        return "submitted by %s" % self.submitted if self.submitted else ""

    def elsewhere(self) -> List[str]:
        """Drives away from safe at the start on the instruments its record leaves out of its table (used): 'Also
        not at safe', as a scan's one-pager says them. Kenji's pump laser, on at 20 mW, was counted among '8 others
        in run.h5' beside 'No signal: raise the excitation' (review, 2026-12-22)."""
        return [a for a in self.away if self.used and a.split(".")[0] not in self.used]


@dataclass
class Report:
    title: str
    subtitle: str
    created: str
    lab: str
    simulated: bool
    summary: List[str] = field(default_factory=list)       # the user's or Kelvin's own words, paragraphs
    runs: List[RunPart] = field(default_factory=list)
    log: List[Tuple[str, str]] = field(default_factory=list)
    notes: List[Tuple[str, str]] = field(default_factory=list)   # project notes: kind, text
    references: List[str] = field(default_factory=list)          # the project's reading list, formatted
    folder: str = ""
    left_out: List[str] = field(default_factory=list)   # runs the length asked left without a plot or slide (plans)

    @property
    def run_lines(self) -> List[str]:
        """One line per run for the summary: name, outcome, first sentence of the assessment, and its headline where
        that sentence doesn't give it (its RunResult's: a slide deck's summary said '+7%' beside the report's
        '6.74 %')."""
        from .result import run_result
        out = []
        for r in self.runs:
            first = r.assessment.split(". ")[0].rstrip(".") if r.assessment else r.reason or r.status
            head = run_result(r).headline
            key = " Key result: %s." % head.line if head is not None and head.text not in first else ""
            out.append("%s (%s): %s.%s" % (r.plan, r.status if r.status != "done" else r.points + " points", first,
                                           key))
        return out
