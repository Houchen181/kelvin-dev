"""Where a run came from, and who did what when: read from what Kelvin keeps, so its AI states them instead of
guessing.

F2 l10: Kelvin said run conditions weren't stored (run.h5 keeps them) and wrote "50 nA rms" for a 6221 set to 50 nA
peak. F3 (P8, 8 personas): it invented gaps and actors in a complete record, and mixed up wall-clock and lab time.

run_provenance: a run's plan as it ran, its conditions at the start and the end, its measurement chain, every
approval it needed with who gave it, and the stops, trips and alarms while it ran. activity: the lab record over a
stretch of wall-clock time, each line with who did it."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import chain as chains
from . import rundata

PLAN_LINES = 60   # a longer plan is cut here: the whole is in run.h5 (/plan)
# what run_provenance lists of the lab record while a run ran: approvals, stops, trips and alarms
RUN_EVENTS = {"ask", "answer", "stop", "trip", "alarm", "alarm_cleared", "call_cancelled", "hands_on"}
# and what it reads besides: where one run's or one queue's cards end (run_cards), who turned auto mode on, who
# imported it
READS = RUN_EVENTS | {"run_start", "queue_end", "approval_mode", "run_imported"}

# what the activity tool's kinds stand for
GROUPS = {"approvals": {"ask", "answer"},
          "stops": {"stop", "call_cancelled", "hands_on", "hands_off", "incident", "idle_off"},
          "runs": {"run_start", "run_end", "run_refused", "run_declined", "preflight", "queue_refused",
                   "script_past_gate"},
          "settings": {"command"},
          "alarms": {"alarm", "alarm_cleared", "trip", "watch"},
          "lab": {"lab_changed", "lab_connected", "instrument_switched", "mount", "unmount", "protection", "card",
                  "data_folder", "approval_mode", "chain", "report", "lab_memory"},
          "people": {"signed_in", "signed_out"},
          "computer": {"computer_task", "computer", "computer_task_end"}}


def _when(iso: Any) -> str:
    if re.fullmatch(r"\d{4}-\d\d-\d\d", str(iso or "")):   # a day alone (an .mpr's): never said as its midnight
        return str(iso)
    try:
        return datetime.fromisoformat(str(iso)).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(iso or "?")


def _size(n: Any) -> str:
    n = int(n or 0)
    return "%d bytes" % n if n < 1024 else "%.1f kB" % (n / 1024) if n < 2 ** 20 else "%.1f MB" % (n / 2 ** 20)


def imported_lines(meta: Dict[str, Any], full: bool = False) -> List[str]:
    """Where an imported run came from, in words: the one wording its import's reply, run_provenance and the reports
    give (Ngozi's provenance gave the import's time as the measurement's, a done run as one that 'did not end', and
    neither a copy nor a hash of the file: F042, F074). When its file says it was measured (or that it doesn't say),
    when it was imported, each file with its SHA-256, size and the copy kept beside the run; for run_python's output,
    the code and the runs it read, and whether they were simulated. full: each hash whole and where each file was
    (run_provenance); else a hash's first 16 characters. [] for a run Kelvin measured."""
    if not meta.get("imported"):
        return []
    out: List[str] = []
    computed = meta.get("computed") if isinstance(meta.get("computed"), dict) else None
    start = rundata.measured_at(meta)
    if computed is not None and computed.get("by") == "fit_run":   # values given to fit_run, kept for their fit
        runs, sim = computed.get("from_runs") or [], computed.get("simulated_runs") or []
        out.append("not measured: the values given to fit_run (x_values, y_values), kept with their fit, from %s%s" % (
            "run%s %s" % ("" if len(runs) == 1 else "s", ", ".join(runs)) if runs else "no run named",
            "; SIMULATED DATA: %s %s simulated" % (", ".join(sim), "was" if len(sim) == 1 else "were") if sim else ""))
    elif computed is not None and computed.get("by") == "theory":   # a theory curve (theory.py), never run_python's
        out.append("not measured: a theory curve, computed (%s)" % (computed.get("source") or "its file"))
    elif computed is not None:
        code = [c for c in computed.get("code") or [] if isinstance(c, dict)]
        runs = computed.get("from_runs") or []
        sim = computed.get("simulated_runs") or []
        out.append("not measured: computed by run_python's code (%s) from %s%s" % (
            ", ".join("%s, SHA-256 %s" % (c.get("code") or "kept in %s" % c.get("folder"),
                                          str(c.get("sha256") or "?") if full else str(c.get("sha256") or "?")[:16] +
                                          "…") for c in code) or "not kept",
            "run%s %s" % ("" if len(runs) == 1 else "s", ", ".join(runs)) if runs else "no run",
            "; SIMULATED DATA: %s %s simulated" % (", ".join(sim), "was" if len(sim) == 1 else "were") if sim else ""))
    sources = [s for s in meta.get("sources") or [] if isinstance(s, dict)]
    span = lambda a, b: "%s%s" % (_when(a), " to %s" % _when(b) if b and b != a else "")  # noqa: E731
    if computed is None and len(sources) > 1 and any(s.get("measured_at") for s in sources):   # each its own times
        out.append("measured (as their files say): %s" % "; ".join(
            "%s %s" % (s.get("file"), span(s["measured_at"], s.get("measured_until")) if s.get("measured_at") else
                       "unknown") for s in sources))
    elif computed is None and start:
        out.append("measured (as its file says): %s" % span(start, meta.get("measured_until")))
    elif computed is None:   # (a computed run was never measured: said above). An .mpr's day alone is no start:
        # 'gives no date or time' sat below its note 'recorded on 2021-07-13' (makers' starts: imports.dated_by_header)
        out.append("measured: unknown (%s)" % ("their files don't say when they started" if len(sources) > 1 else
                                               "its file doesn't say when it started"))
    for fix in meta.get("redated") or []:   # each correction of when it was measured, with who and why (redate)
        if isinstance(fix, dict):
            out.append("when it was measured corrected %s by %s: %s, was %s%s (%s)" % (
                _when(fix.get("at")), fix.get("account") or ("Kelvin's AI" if fix.get("by") == "agent" else
                                                              "a person"),
                _when(fix.get("to")) if fix.get("to") else "unknown", _when(fix.get("from")) if fix.get("from") else
                "unknown", ", its dates read with date_order %s" % fix["date_order"] if fix.get("date_order") else "",
                fix.get("why") or "no reason given"))
    out.append("imported (this computer's clock): %s" % _when(meta.get("imported_at") or meta.get("started")))
    for s in sources:
        sha = str(s.get("sha256") or "?")
        copy = "a copy kept in the run's folder (%s)" % s["copy"] if s.get("copy") else "no copy kept%s" % (
            ": " + str(s["no_copy"]) if s.get("no_copy") else "")
        out.append("from %s: SHA-256 %s, %s; %s" % (s.get("file"), sha if full else sha[:16] + "…",
                                                    _size(s.get("bytes")), copy))
        if full and s.get("path"):
            out.append("  it was at %s" % s["path"])
        elif full and s.get("attached"):   # never the folder it was put in for the import, gone with it
            out.append("  it was attached in a chat")
    if not sources and not (computed or {}).get("by") == "fit_run":   # imported before Kelvin kept files' records
        out.append("from %s (imported before Kelvin kept each file's SHA-256 and a copy)" % ", ".join(
            Path(str(f)).name for f in meta.get("imported") or []))
    return out


def _imported_provenance(run_dir: Path, rec: Any, files: Iterable[str], events: Sequence[Dict[str, Any]] = ()) -> str:
    """An imported run's provenance: where it came from (imported_lines), who measured it (not recorded: operator_of)
    and who imported it (importer_of), how it was read, and what the import noted. No conditions, chain or approvals:
    an import touches no instrument."""
    meta = rec.meta
    computed = isinstance(meta.get("computed"), dict)
    out = ["run %s: %s, %s (%s)" % (run_dir.name, meta.get("plan") or "?", meta.get("status") or "unfinished",
                                    "computed, not measured" if computed else
                                    "imported from another program's files: Kelvin didn't measure it")]
    out += imported_lines(meta, full=True)
    out.append("points: %s" % meta.get("points", "?"))
    who = [("operator", operator_of(meta)[0]), ("kept by" if computed else "imported by", importer_of(meta, events)),
           ("project", meta.get("project_name")), ("device", meta.get("device_name"))]
    if any(v for _, v in who):
        out.append("; ".join("%s %s" % (k, v) for k, v in who if v))
    out.append("lab: %s (%s); Kelvin %s" % (meta.get("lab") or "imported", "SIMULATED DATA" if meta.get("simulated")
                                            else "no instrument of this lab measured it", meta.get("labharness") or "?"))
    how = meta.get("import") if isinstance(meta.get("import"), dict) else {}
    if how.get("x"):
        out.append("x: %s (%s)%s" % (how["x"], {"asked": "as asked", "inferred": "the one column that moved one way "
                                                "through the file", "paired": "the column the files were paired on"}
                                     .get(how.get("how"), "the file's own"),
                                     "; the file's clock is column %s" % how["clock"] if how.get("clock") and
                                     how["clock"] != how["x"] else ""))
    if how.get("renamed"):
        out.append("renamed as asked: " + ", ".join("%s → %s" % kv for kv in how["renamed"].items()))
    if how.get("paired_on"):
        out.append("files paired on %s" % how["paired_on"])
    if isinstance(meta.get("analysis"), dict) and any(meta["analysis"].values()):
        out.append("analysis as stated: %s" % ", ".join("%s %s" % kv for kv in meta["analysis"].items() if kv[1]))
    out.append("")
    out.append("instrument settings, measurement chain and approvals: none (an import touches no instrument)")
    for w in meta.get("warnings") or []:
        out.append("  note: " + str(w))
    out.append("")
    out.append("as asked:")
    out += ["  " + r for r in (rec.plan_text or "").rstrip().splitlines()[:PLAN_LINES]] or ["  (none kept)"]
    out.append("")
    out.append("files: %s, in %s" % (", ".join(sorted(set(files))) or "none yet", run_dir))
    return "\n".join(out)


def run_provenance(run_dir: Path, lab: Any, events: Sequence[Dict[str, Any]],
                   files: Iterable[str] = ()) -> str:
    """The run's provenance as text (see the module's docstring); an imported run's, _imported_provenance."""
    import yaml
    from .agent.runtime import event_line
    from .engine import held_as_ran
    from .reports import Collector
    from .reports.collect import planned_of, points_text
    rec = rundata.load(run_dir, with_rows=False)   # its record without its points: quick for any size of run
    meta = rec.meta
    if meta.get("imported"):
        return _imported_provenance(run_dir, rec, files, events)
    try:
        plan = yaml.safe_load(rec.plan_text) or {}
    except yaml.YAMLError:
        plan = {}
    plan = plan if isinstance(plan, dict) else {}
    run_id = run_dir.name
    c = Collector(run_dir.parent, lab, lambda r: None, lambda: [], event_line)   # the reports' reading of conditions
    start, end = rec.snapshots.get("start") or {}, rec.snapshots.get("end") or {}
    status = meta.get("status") or "unfinished"
    out = ["run %s: %s, %s%s" % (run_id, meta.get("plan") or plan.get("plan") or "?", status,
                                 " (%s)" % meta["reason"] if meta.get("reason") and status != "done" else "")]
    out.append("when (this computer's clock): %s to %s%s" % (
        _when(meta.get("started")), _when(meta.get("finished")) if meta.get("finished") else "still running",
        ", %s s measured" % meta["duration_s"] if meta.get("duration_s") is not None else ""))
    # as reports count them: a ramp's with no estimate, a script's, are no count ("51 of 1": Okafor)
    out.append("points: %s" % points_text(meta.get("points", "?"), planned_of(meta, plan)))
    # its people as the ELN and its reports name them (operator_of): the person responsible, then what submitted it
    operator, submitted = operator_of(meta, *run_cards(meta, str(meta.get("plan") or plan.get("plan") or ""), events))
    who = [("operator", operator), ("submitted by", submitted),
           ("signed-in person", meta.get("user") if str(meta.get("user") or "") not in operator else None),
           ("project", meta.get("project_name")), ("device", meta.get("device_name"))]
    out.append("; ".join("%s %s" % (k, v) for k, v in who if v))
    mode = mode_lines(meta)   # auto mode or asking as it began, who turned auto mode on, a dry run first (F090)
    if mode:
        out.append("approval mode as it began: " + "; ".join(mode))
    q = meta.get("queue")
    if isinstance(q, dict):
        out.append("queue item %s%s" % (q.get("position", "?"), ": " + q["note"] if q.get("note") else ""))
    out.append("lab: %s (%s instruments); Kelvin %s" % (meta.get("lab") or "?", "simulated" if meta.get(
        "simulated", True) else "real", meta.get("labharness") or "?"))
    held = held_as_ran(lab, meta.get("held"), rec.plan_text) if lab is not None else meta.get("held")
    if held and lab is not None:   # each by the one rule (reports.conditions): held only where it stayed there
        from .reports.conditions import held_and_not
        kept, other = held_and_not(run_dir, rec, lab, held)
        if kept:   # its ramps' rates as their legs set them, a run kept before 0.3.63's too (engine.held_as_ran)
            out.append("held while it measured: " + "; ".join(kept))
        if other:   # a temperature nothing held, or one that moved: never "held" at its start's reading (Erik)
            out.append("not held: " + "; ".join(other))
    elif held:   # a lab that can't read its settings now: as kept
        out.append("held while it measured: " + "; ".join("%s %s" % kv for kv in held.items()))
    if meta.get("protection"):
        out.append("device protection while it measured: " + "; ".join(str(x) for x in meta["protection"]))

    kept = meta.get("chain") if isinstance(meta.get("chain"), dict) else None
    out.append("")
    if kept:
        current = chains.excitation_current(kept, lambda k: chains.setting_in_run(k, plan, start))
        out.append("measurement chain (as stamped into the run, the %s's):" % (meta.get("chain_of") or "device"))
        out += ["  " + line for line in chains.lines(kept, current)]
        for m in (rec.columns.get("measures") or []):
            d = chains.derived(kept, m["key"], m.get("unit") or "", current)
            if d:
                out.append("  derived: %s (multiply %s by %s)" % (d[3], m["key"], "%.6g" % d[0]))
    else:
        out.append("measurement chain: none recorded for this run (measurement_chain records one for the device)")

    out.append("")
    out.append("conditions at the start (run.h5 /conditions/start has every setting):")
    for name, values in c._found(start, plan):
        out.append("  %s (settings the plan left as they were): %s" % (name, values))
    setup = plan.get("setup") if isinstance(plan.get("setup"), dict) else {}
    if setup:
        out.append("  set by the plan: " + "; ".join("%s %s" % (k, c._show(k, v, True)) for k, v in setup.items()))
    from .reports.model import swept_said   # a stopped run's sweep as planned, and what it reached, as its reports
    for label, said in swept_said(c._sweep_lines(plan), c._reached_lines(run_dir, meta, plan) if status != "done"
                                  else []):
        out.append("  %s: %s" % (label[:1].lower() + label[1:], said))
    away = c._away(start)
    if away:
        out.append("  drives away from safe at the start: " + "; ".join(away))
    out.append("conditions at the end (run.h5 /conditions/end):")
    if end:
        changes = c._changes(start, end)
        out.append("  left changed: " + ("; ".join(changes) if changes else "nothing away from safe"))
    else:
        out.append("  not kept (the run did not end)")
    unread = c._unread_at_end(end)
    if unread:
        out.append("  not read at the end: " + "; ".join(unread))
    for line in meta.get("cleanup") or []:
        out.append("  after the stop: " + str(line))
    for w in meta.get("warnings") or []:
        out.append("  warning: " + str(w))

    out.append("")
    out.append("approvals, stops and alarms:")
    lines = _run_events(meta, plan, events)
    out += ["  " + line for line in lines] or ["  " + unasked_said(meta, lab)] + \
        ["    " + str(u) for u in meta.get("unasked") or []]

    out.append("")
    text = (rec.plan_text or "").rstrip()
    rows = text.splitlines()
    out.append("plan as it ran%s:" % (" (first %d lines; all of it in run.h5 /plan)" % PLAN_LINES
                                      if len(rows) > PLAN_LINES else ""))
    out += ["  " + r for r in rows[:PLAN_LINES]] or ["  (none kept)"]
    names = sorted(set(files))
    out.append("")
    out.append("files: %s, in %s" % (", ".join(names) or "none yet", run_dir))
    return "\n".join(out)


def unasked_said(meta: Dict[str, Any], lab: Any = None) -> str:
    """Why a run asked nobody, from what its record kept (meta.unasked: the lines its card would have shown, none of
    which needed a person), each reason as its lines give it: inside the project envelope, toward safe, a setting (lab:
    which of them its cards call settings), which on a reviewed card only configures. A line that gives no reason is
    given none: "every change it made went toward safe, or inside a range already approved" was said of a swept
    setting too (review of 0.3.63). "none recorded" for a run from before Kelvin kept them. Priya's run drove
    vna.power and rf inside the envelope, and its provenance said "a plan that only measures" (2026-12-23)."""
    from .gate import ENVELOPE_SAID, TOWARD_SAID
    unasked = [str(u) for u in meta.get("unasked") or []]
    if not unasked:
        return "none recorded (a plan that drives nothing away from safe, or one inside an approved range, asks nobody)"

    def setting(key: str) -> bool:
        try:
            return lab is not None and not lab.resolve(key)[1].is_drive
        except (KeyError, ValueError, AttributeError):
            return False
    why: Dict[str, List[str]] = {"envelope": [], "toward": [], "setting": []}
    for u in unasked:
        key = u.split(":")[0]
        kind = "envelope" if ENVELOPE_SAID in u else "toward" if TOWARD_SAID in u else "setting" if setting(key) \
            else None
        if kind and key not in why[kind]:
            why[kind].append(key)

    def are(keys: List[str], one: str, more: str) -> str:
        return "%s %s" % (", ".join(keys), one if len(keys) == 1 else more)
    said = (["%s inside the project envelope (the ranges this project lets go ahead without asking)" %
             are(why["envelope"], "was", "were")] if why["envelope"] else []) + \
        (["%s went toward safe" % ", ".join(why["toward"])] if why["toward"] else []) + \
        (["%s, which on a reviewed card only configures and never asks" % are(why["setting"], "is a setting",
                                                                            "are settings")]
         if why["setting"] else [])
    return "no card was needed: %s; what it changed:" % "; ".join(said) if said else \
        "no card was asked for; what it changed:"


def let_start(e: Dict[str, Any]) -> bool:
    """Whether a card's answer let what it asked for go ahead (approved, or auto mode's yes): only such a card ever
    covered a run. A declined one stopped it there."""
    return str(e.get("answer") or "").endswith("approved")


def run_cards(meta: Dict[str, Any], name: str, events: Sequence[Dict[str, Any]]
              ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """(the run's own card, its queue's), each None when there is none: the one rule every record credits a run's
    approval by (run_provenance, its reports, the ELN, the crate). A card covered a run only when its answer let it
    start (let_start). Its own: a plan's card or a script's, asked in the 15 minutes before it started and after any
    other run started (an earlier run's card was that run's), and for a queue item only one the queue asked after the
    queue's yes; its queue's: the last before it started, since the last queue that ended before it (a queue that
    ended took its card with it). A queued run's report once credited the card of a direct run of the same plan (Sam,
    review 2026-12-22); Jordan's fridge check and delay scan, queued with no card, each carried the queue card he had
    declined minutes before (round 5, F017). One pass over the record: a digest asks it of every run it cites (each
    scan of the whole record once cost a digest seconds on a long one: review of 0.3.64); card_events gives it only the
    events it reads."""
    t0 = str(meta.get("started") or "")
    if not t0:
        return None, None
    try:
        before = (datetime.fromisoformat(t0) - timedelta(minutes=15)).isoformat()
    except ValueError:
        before = t0
    queued = isinstance(meta.get("queue"), dict)
    ended, asked = "", []   # the last queue that ended before it started; the cards before it that let work start
    for e in events:
        wall, kind = str(e.get("wall", "")), e.get("type")
        if wall > t0:
            continue
        if kind == "ask" and let_start(e):
            asked.append(e)
        elif kind == "run_start" and before < wall < t0 and e.get("run") != meta.get("run_id"):
            before = wall   # an earlier run's card was that run's
        elif kind == "queue_end" and queued and wall > ended:
            ended = wall
    queue = [e for e in asked if ended <= str(e.get("wall", ""))
             and str(e.get("request", "")).startswith("Run the queue")] if queued else []
    titles = ("Run plan %s:" % name,) + (("Run script %s?" % name,) if meta.get("script") else ())
    own = [e for e in asked if before <= str(e.get("wall", ""))
           and str(e.get("request", "")).startswith(titles)   # a queue item's, asked by the queue after its yes
           and (not queued or "queue" in str(e.get("by") or "") and (not queue or e["wall"] >= queue[-1]["wall"]))]
    return (own[-1] if own else None), (queue[-1] if queue else None)


def card_events(events: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The events of a record a run's cards and people are read by (READS), taken once for the many runs a digest,
    a crate or a report reads them for: never every command of every sweep, for each run (review of 0.3.64)."""
    return [e for e in events if e.get("type") in READS]


def operator_of(meta: Dict[str, Any], own: Optional[Dict[str, Any]] = None,
                queue: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    """(the run's operator, who submitted it), in words: the one rule the ELN, every report and run_provenance name a
    run's people by. The operator is the person responsible: whoever approved its card (its own, else its queue's),
    else the person who started it, else the person signed in when it ran; never Kelvin's AI, which is said as what
    submitted it (Prof. Adeyemi's ELN read "Operator: Kelvin's AI" above her own approval, 2026-12-23). "" for a
    submitter that is the operator, and "not recorded (nobody was signed in)" for an operator nobody can name. An
    imported run was measured by someone Kelvin never saw: its operator is not recorded, and whoever imported it is its
    importer (importer_of), never its operator; a computed run has none. Ngozi's partner lab's warm-up log read
    "Operator: import", then "Operator: Ngozi Okafor" (round 5, W042)."""
    from .agent.approval import actor_text, note_parts
    from .eventlog import by_person
    if meta.get("imported"):
        return (COMPUTED_OPERATOR if isinstance(meta.get("computed"), dict) else IMPORTED_OPERATOR), ""
    started, user = meta.get("operator"), meta.get("user")
    person = by_person(started)
    approved = next((p[1] for p in (note_parts(c.get("note")) for c in (own, queue) if c) if p and p[0] == "approved"),
                    None)
    if approved:
        operator = approved
    elif person:
        operator = actor_text(started, user)
    else:
        operator = str(user) if user else "not recorded (nobody was signed in)"
    return operator, "" if not started or person else actor_text(started, user)


def operator_account(meta: Dict[str, Any], own: Optional[Dict[str, Any]] = None,
                     queue: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """The run's operator (operator_of) by their account, for a record that names people as entities (the RO-Crate's
    Person); None when nobody can be named, and never Kelvin's AI. The crate named a Person "agent" for the AI's run,
    and "human (portal)" for a person's (review of 0.3.63); an import's importer as the Person who measured it."""
    from .agent.approval import who_account
    if meta.get("imported"):   # measured by someone Kelvin never saw, or computed
        return None
    operator, user = operator_of(meta, own, queue)[0], str(meta.get("user") or "")
    return user if user and operator == user else who_account(operator)


def people_said(meta: Dict[str, Any], events: Sequence[Dict[str, Any]]) -> str:
    """Who a run's line in a list names, short, by the one rule (operator_of, importer_of): "by Ada (portal)", "by Ada
    via Kelvin's AI", "imported by Kelvin's AI for Ngozi", "" where nobody can be named. The digest's run lines named
    nobody (Prof. Adeyemi, round 5, Q078)."""
    importer = importer_of(meta, events)
    if importer:
        return "%s by %s" % ("kept" if isinstance(meta.get("computed"), dict) else "imported",
                             importer.rsplit(", ", 1)[0])
    operator, submitted = operator_of(meta, *run_cards(meta, str(meta.get("plan") or ""), events))
    if operator.startswith("not recorded"):
        return "submitted by %s" % submitted if submitted else ""
    return "by %s%s" % (operator, " via %s" % submitted if submitted else "")


def mode_lines(meta: Dict[str, Any]) -> List[str]:
    """How a run was approved as it began, as its record keeps it (runtime._mode_meta), in words: the approval mode,
    with who turned auto mode on, and the latest dry run of the same plan or script before it (its own, or its queue's),
    gone right or not. run_provenance, the ELN and its reports say them. [] for a run kept before Kelvin kept them
    (0.3.64), and an import's."""
    out = []
    mode = meta.get("approval_mode") if isinstance(meta.get("approval_mode"), dict) else {}
    if mode.get("mode") == "auto":
        out.append("auto mode%s" % (" (%s)" % mode["on"] if mode.get("on") else ""))
    elif mode.get("mode") == "ask":
        out.append("ask (a person approves every drive increase; auto mode was off)")
    if meta.get("envelope"):   # what went ahead with no card, and who set it (Adeyemi, Sam, round 6)
        out.append(str(meta["envelope"]))
    dry = meta.get("dry_run") if isinstance(meta.get("dry_run"), dict) else {}
    if dry:
        out.append("a dry run of this %s at %s %s" % ("script" if meta.get("script") else "plan", _when(dry.get("at")),
                                                      "went through" if dry.get("ok") else
                                                      "did not go through: %s" % (dry.get("said") or "?")))
    return out


IMPORTED_OPERATOR = "not recorded (measured elsewhere: Kelvin imported its file)"
COMPUTED_OPERATOR = "none (computed, not measured)"


def importer_of(meta: Dict[str, Any], events: Sequence[Dict[str, Any]] = ()) -> str:
    """Who imported an imported run (or kept a computed one), and when, in words: "Kelvin's AI for Ngozi Okafor,
    2026-12-24 02:58:46" (approval.done_by, the one rule for an act done for a person); "" for a run Kelvin measured.
    From the record's imported_by (0.3.64 on), else its run_imported event, else the person signed in then."""
    from .agent.approval import done_by
    if not meta.get("imported"):
        return ""
    by, account = meta.get("imported_by"), meta.get("user")
    if not by:
        said = next((e for e in reversed(list(events)) if e.get("type") == "run_imported"
                     and e.get("run") == meta.get("run_id")), None)
        if said is not None:
            by, account = said.get("by"), account or said.get("account")
    who = done_by(by, account) if by or account else "not recorded"
    return "%s, %s" % (who, _when(meta.get("imported_at") or meta.get("started")))


def _run_events(meta: Dict[str, Any], plan: Dict[str, Any], events: Sequence[Dict[str, Any]]) -> List[str]:
    """The run's own approval (just before it started: a plan's card, or a script's), its queue's (when it was a
    queue item), saying which one covered it (run_cards), and every ask, answer, stop, trip and alarm while it ran,
    each with who. A queued script asks its own card, which covered it: the queue's was once credited (Alex,
    2026-12-22)."""
    from .agent.runtime import event_line
    t0, t1 = str(meta.get("started") or ""), str(meta.get("finished") or "9999")
    if not t0:
        return []
    own, queue = run_cards(meta, str(meta.get("plan") or plan.get("plan") or ""), events)
    out: List[Tuple[str, str]] = []
    if own is not None:
        out.append((own["wall"], "%s: %s" % ("its own card, which covered it" if queue else "its approval",
                                             _ask(own))))
    if queue is not None:
        out.append((queue["wall"], "the queue's approval, which %s: %s" % (
            "started it" if own else "covered it", _ask(queue))))
    for e in events:
        wall = str(e.get("wall", ""))
        if not (t0 <= wall <= t1) or e.get("type") not in RUN_EVENTS or e is own or e is queue:
            continue   # its own card and its queue's once listed again as asked while it ran (Alex, 2026-12-22)
        out.append((wall, _ask(e) if e.get("type") == "ask" else _who(e) + event_line(e)[9:]))
    return ["%s %s" % (_when(w)[11:], text) for w, text in sorted(out, key=lambda x: x[0])]


def _ask(e: Dict[str, Any]) -> str:
    """A card as the record keeps it: its title and what it asked where the title says no more (gate.card_said: a
    drive change's change, without its ramp and guard; a stopped plan's on_abort once read 'asks: change smu?' alone:
    Sam, 2026-12-22), its answer and who asked; and for a yes, the drive ranges its card allowed (a script's once said
    "approved" alone: Alex, 2026-12-23)."""
    from .agent.approval import allowed_text, asked_by
    from .gate import answer_said, card_said
    title, item = card_said(e.get("request")) if e.get("request") else ("?", "")
    item = item.split("; ")[0]   # a raw command's own ;-chain stays whole
    return "%s%s: %s; %s%s" % (title, " " + item if item else "", answer_said(e), asked_by(e), allowed_text(e))


def _who(e: Dict[str, Any]) -> str:
    """Who an event is from, when the record says more than its by: the signed-in person (where its own words don't
    name them already: a person's act says "Ada (portal): ..."; Kelvin's AI's, "[Ada] Kelvin's AI: ..."), and where
    they answered from (an approval's channel and device; a mount's device is the sample, not who)."""
    from .agent.approval import names_account
    where = (e.get("channel"), e.get("device")) if e.get("channel") else ()
    account = None if names_account(e) or e.get("type") in ("signed_in", "signed_out") else \
        e.get("account") or e.get("user")
    bits = [str(x) for x in (account,) + tuple(where) if x]
    return "[%s] " % ", ".join(bits) if bits else ""


# ------------------------------------------------------------------ the lab record over a stretch of time

_REL = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(s|sec|m|min|h|hr|hours?|d|days?)\s*(ago)?\s*$", re.I)


def when(text: str, now: datetime, end: bool = False) -> Optional[datetime]:
    """A time a person or the model gives: 2026-10-28, 2026-10-28T11:00, 11:00 (today), today, yesterday, now, or
    a while ago (2h, 30m, 1d). None for an empty text. end: a day alone means its end."""
    t = str(text or "").strip().lower()
    if not t:
        return None
    if t == "now":
        return now
    if t in ("today", "yesterday"):
        day = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1 if t == "yesterday" else 0)
        return day + timedelta(days=1) - timedelta(microseconds=1) if end else day
    m = _REL.match(t)
    if m:
        n, unit = float(m.group(1)), m.group(2)[0]
        return now - timedelta(seconds=n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit])
    if re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", t):
        h, mi, *s = (int(x) for x in t.split(":"))
        return now.replace(hour=h, minute=mi, second=s[0] if s else 0, microsecond=0)
    try:
        d = datetime.fromisoformat(t.upper().replace(" ", "T"))
    except ValueError:
        raise ValueError("a time is 2026-10-28, 2026-10-28T11:00, 11:00, today, yesterday or a while ago (2h, 30m), "
                         "not %r" % text)
    if end and re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
        return d + timedelta(days=1) - timedelta(microseconds=1)
    return d


def read_events(paths: Sequence[Path]) -> List[Dict[str, Any]]:
    """Every event in these records, oldest first (one record: each line once; the lab's instrument log has
    everyone's, with who was signed in)."""
    out: List[Dict[str, Any]] = []
    for p in paths:
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.strip():
                        try:
                            out.append(json.loads(line))
                        except ValueError:
                            pass
        except OSError:
            continue
    out.sort(key=lambda e: str(e.get("wall", "")))
    return out


def activity(events: Sequence[Dict[str, Any]], since: str = "", until: str = "", who: str = "", kinds: str = "",
             limit: int = 60, now: Optional[datetime] = None,
             hidden: Optional[Callable[[Dict[str, Any]], bool]] = None) -> str:
    """The lab record from since to until (wall-clock time; default the last 24 hours), each line with who: the
    signed-in person, where they answered, or Kelvin's AI, a queue or a plan. who: only events whose actor matches
    (a name, agent, human, phone...); kinds: groups (approvals, stops, runs, settings, alarms, lab, people,
    computer) or event types, comma-separated. hidden(event): unshared work the reader may not see, left out and
    counted. A plan's steps of one ramp or sweep in a row are one line (magnet.B 0 T → 2 T, 20 values), unless
    kinds asks for settings alone: Adeyemi's day was 45 lines of 'magnet.B 1.3 T → 1.4 T, 30 s' (2026-12-22), and
    asking for approvals, stops, lab, people and settings gave her 118 events, most of them one sweep's steps."""
    from .agent.approval import event_actor
    from .agent.runtime import event_line
    now = now or datetime.now()
    t0 = when(since, now) or now - timedelta(hours=24)
    t1 = when(until, now, end=True) or now
    if t1 < t0:
        raise ValueError("until (%s) is before since (%s)" % (t1.isoformat(" ", "seconds"), t0.isoformat(" ", "seconds")))
    wanted: set = set()
    for k in [k.strip().lower() for k in str(kinds or "").split(",") if k.strip()]:
        wanted |= GROUPS.get(k, {k})
    needle = str(who or "").strip().lower()
    a, b = t0.isoformat(timespec="milliseconds"), t1.isoformat(timespec="milliseconds")
    picked = []
    left = 0
    begun = False   # the first event picked is a run's step whose run's steps began before since
    for n, e in enumerate(events):
        wall = str(e.get("wall", ""))
        if not (a <= wall <= b) or (wanted and e.get("type") not in wanted):
            continue
        actor = " ".join([str(e.get(k) or "") for k in ("by", "account", "user", "channel", "device")]
                         + [event_actor(e)]).lower()   # as the lines say it too: "Kelvin's AI", "a person"
        if needle and needle not in actor:
            continue
        if hidden is not None and hidden(e):
            left += 1
            continue
        if not picked and n and _in_steps(e) and _in_steps(events[n - 1]):
            begun = events[n - 1].get("by") == e.get("by") and events[n - 1].get("run") == e.get("run")
        picked.append(e)
    head = "the lab record from %s to %s (this computer's clock, not the simulated lab's time)%s%s: %d event%s" % (
        t0.strftime("%Y-%m-%d %H:%M"), t1.strftime("%Y-%m-%d %H:%M"), ", by %s" % who if needle else "",
        ", %s" % kinds if wanted else "", len(picked), "" if len(picked) == 1 else "s")
    limit = max(1, min(int(limit or 60), 400))
    groups = together(picked) if wanted != {"command"} else [[e] for e in picked]
    shown = groups[-limit:]
    lines = [head]
    if left:
        lines.append("(%d event%s of unshared work (another project's or chat's) not shown here)"
                     % (left, "" if left == 1 else "s"))
    if len(groups) > len(shown):
        lines.append("(the %d before these are left out: narrow since/until, who or kinds to see them)"
                     % sum(len(g) for g in groups[:len(groups) - len(shown)]))
    day = ""
    for group in shown:
        e = group[0]
        wall = str(e.get("wall", ""))
        if wall[:10] != day:
            day = wall[:10]
            lines.append(day + ":")
        text = event_line(e)
        if e.get("type") == "ask":   # what was asked (its title), the answer and who asked
            text = text[:8] + " " + _ask(e)
        elif e.get("type") == "command" and e.get("by"):   # who sent it: Kelvin's AI, a plan, a person's Bring to safe
            partial = begun and group is groups[0]   # a run that began before since: its latest steps, said so
            text = "%s %s: %s" % (text[:8], _run_by(e["by"], e.get("account")), _steps_line(group, partial)
                                  if len(group) > 1 else ("… " if partial else "") + text[9:])
        lines.append("  %s %s%s" % (text[:8], _who(e) if e.get("type") != "answer" else "", text[9:]))
    if not picked:
        lines.append("nothing recorded then%s" % (" that matches" if needle or wanted else ""))
    return "\n".join(lines)


_STEP = re.compile(r"^(\S+) (.+?) → (.+?)(?:, [^,(]*)?( \([^)]*\))?$")
# events that give an account of the safe-state commands just before them (their steps): the restart card's Bring
# the outputs to safe too, which once read as five lines beside Bring to safe's one
SUMMED = {"hands_on", "bring_to_safe", "idle_off", "incident_safe"}
TOGETHER_S = 3.0   # an answer and its card's record, a stop and its Hands on: written within this of each other


def _seconds(e: Dict[str, Any]) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(e.get("wall"))).timestamp()
    except ValueError:
        return None


def _near(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    ta, tb = _seconds(a), _seconds(b)
    return ta is not None and tb is not None and abs(ta - tb) <= TOGETHER_S


def _answers(answer: Dict[str, Any], ask: Dict[str, Any]) -> bool:
    """Whether a person's answer is to this card's record: written within moments of it, its title and its answer."""
    return _near(answer, ask) and answer.get("answer") == ask.get("answer") and \
        str(ask.get("request") or "").split("\n", 1)[0] == str(answer.get("request") or "")


def _run_by(by: Any, account: Any = None) -> str:
    """Whose commands a run's are, in words: "plan first IV", "script gate_leak.py"; a person's by name."""
    from .agent.approval import actor_text
    text = str(by or "")
    for head in ("plan:", "script:", "abort:"):
        if text.startswith(head):
            return "%s %s" % ({"abort:": "after a stop,"}.get(head, head[:-1]), text[len(head):])
    return actor_text(by, account)


def together(events: Sequence[Dict[str, Any]], steps: bool = True,
             taken: Optional[List[Dict[str, Any]]] = None) -> List[List[Dict[str, Any]]]:
    """The record's events as people read them, one line per decision: a plan's or a script's commands in a row (its
    readings between its steps too) are one group; a person's answer and the card's own record of it are one (the
    card's line, which says who asked and what it allowed), with the queue's start declined or approved by it, and a
    plan's or a script's own record that its card was declined; a stop and the safe-state commands that Hands on the
    sample, Bring to safe (the restart card's too) or an idle switch-off gives an account of are that account. One
    Decline read as three lines, and every 100 mV step of a sweep as its own (Jordan, Alex, 2026-12-23). Every view of
    the record reads it so: Activity, the Lab panel, the lab log, the ELN's day record, recent_events (Hana's ELN and
    Tomás's recent_events still listed each approval twice, 2026-12-23). steps: False keeps each command its own line
    (recent_events, read for what an instrument was sent), the decisions still one line each. taken: the stops an
    account took as its own are added to it (the digest lists every other stop: one rule for which stop is whose)."""
    out: List[List[Dict[str, Any]]] = []
    for g in (_steps_together(events) if steps else [[e] for e in events]):
        e = g[0]
        kind = e.get("type")
        last = out[-1][0] if out else None
        if kind == "ask" and last is not None and last.get("type") == "answer" and _answers(last, e):
            out[-1] = [e, last]   # the card's line, the answer kept with it (its account, channel, device)
            continue
        if kind == "answer" and last is not None and last.get("type") == "ask" and len(out[-1]) == 1 and \
                _answers(e, last):   # written the other way round (the asking thread woke first): the same line
            out[-1].append(e)
            continue
        if kind in ("queue_declined", "queue_approved") and last is not None and last.get("type") == "ask" and \
                str(last.get("request") or "").startswith("Run the queue") and _near(last, e):
            continue
        if kind == "run_declined" and last is not None and last.get("type") == "ask" and \
                last.get("answer") == "declined" and _near(last, e) and str(last.get("request") or "").startswith(
                    ("Run plan %s:" % e.get("plan"), "Run script %s?" % e.get("plan"))):
            continue   # the plan's or script's own record of the card's no: its line says it
        if kind in SUMMED and e.get("steps"):
            said = set(str(s) for s in e["steps"])
            while out and all(x.get("type") == "command" and x.get("method") == "safe" and x.get("by") == e.get("by")
                              and str(x.get("message")) in said for x in out[-1]):
                out.pop()
            if out and len(out[-1]) == 1 and out[-1][0].get("type") == "stop" and \
                    out[-1][0].get("by") == e.get("by") and not out[-1][0].get("declined") and _near(out[-1][0], e):
                stop = out.pop()   # the stop it made as it began: its own line says it stopped what ran
                if taken is not None:
                    taken += stop
        out.append(g)
    return out


def panel_lines(events: Sequence[Dict[str, Any]], most: int = 25,
                line: Optional[Callable[[Dict[str, Any]], str]] = None) -> List[str]:
    """The Lab panel's Activity: the record's latest events (oldest first) as people read them, newest first, at most
    `most` lines (together: one line per decision). A preflight that passed is no news; one that failed is.
    line: an event's own line (event_line, or the runtime's for one that names a sample)."""
    out = [text for _, text in window_lines(events, line)]
    return out[::-1][:most]


def window_lines(events: Sequence[Dict[str, Any]], line: Optional[Callable[[Dict[str, Any]], str]] = None
                 ) -> List[Tuple[List[Dict[str, Any]], str]]:
    """The latest events of the record, cut from it (the Lab panel's, the lab's instrument log's), as (group, its
    line), oldest first; a preflight that passed is no news. A window that begins with a run's steps began part-way
    through that run, as a run's start is recorded before its steps: that line says so (partial), never "from where
    it began" for only the steps inside the window (a 300-step sweep once read "667 mV → 2 V in 200 steps")."""
    groups = together([e for e in events if not (e.get("type") == "preflight" and e.get("ok"))])
    return [(g, group_line(g, line, partial=k == 0 and _in_steps(g[0]))) for k, g in enumerate(groups)]


def group_line(group: Sequence[Dict[str, Any]], line: Optional[Callable[[Dict[str, Any]], str]] = None,
               partial: bool = False) -> str:
    """One of together's groups in a line as the Lab panel shows it: a run's commands by its name ("plan first IV:
    ..."), a decided card as who answered, how and what (and who asked, when that was someone else). partial: a run's
    steps whose first ones came before the events read (_steps_line)."""
    from .agent.approval import event_actor, note_parts
    from .agent.runtime import event_line
    line = line or event_line
    e = group[0]
    t = str(e.get("wall", ""))[11:19]
    if e.get("type") == "command" and len(group) > 1:
        return "%s %s: %s" % (t, _run_by(e.get("by"), e.get("account")), _steps_line(group, partial))
    if e.get("type") == "command" and str(e.get("by") or "").startswith(("plan:", "script:", "abort:")):
        return "%s %s: %s%s" % (t, _run_by(e.get("by")), "… " if partial else "", e.get("message", ""))
    if e.get("type") == "ask":
        from .gate import auto_clause, card_said
        title, item = card_said(e.get("request"))
        parts = note_parts(e.get("note"))   # who answered, how, and what they added (a fix first, their reason)
        if parts:
            answer, who, _, rest = parts
            asker = event_actor(e)
            return "%s %s %s: %s%s%s%s%s" % (t, who, answer, title, " " + item if item else "",
                                             " (asked by %s)" % asker if asker != who else "", rest, auto_clause(e))
    return line(e)


def _in_steps(e: Dict[str, Any]) -> bool:
    """A command that is one of a plan's or a script's steps: a set or a reading that went through, by the run. A
    raw command keeps its line, with the command: its words begin with it ("raw 'SOUR:VOLT 0.1' → smu.V 0 V → 100
    mV"); a refused or failed one keeps its line too."""
    return e.get("type") == "command" and not e.get("command") and e.get("ok", True) is not False and \
        e.get("action") in ("set", "read", "no-change") and \
        str(e.get("by") or "").startswith(("plan:", "script:", "abort:"))


def _steps_together(events: Sequence[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """The events, a plan's (or a script's) commands in a row (its steps of each drive and its readings between them,
    by the same run) as one group, each other event alone. A script's sweep that read after each step was 280 lines
    an hour (Alex, 2026-12-23); a sweep that went down to -1 V and back up to 1 V three (Jordan)."""
    out: List[List[Dict[str, Any]]] = []
    for e in events:
        last = out[-1][-1] if out else None
        if last is not None and _in_steps(e) and _in_steps(last) and e.get("by") == last.get("by") and \
                e.get("run") == last.get("run"):
            out[-1].append(e)
        else:
            out.append([e])
    return out


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _steps_line(group: Sequence[Dict[str, Any]], partial: bool = False) -> str:
    """A run's commands in one line: each drive from where it began, by each turn, to where it ended, in how many
    values; its readings counted; the reasons once: "magnet.B 0 T → 2 T, 20 values (plan approval)", "smu.V 0 V → -1
    V → 1 V, 21 values; 42 readings (smu.I, lockin.X) (queue approval, toward safe)", "smu.output off → on → off".
    partial: its first steps came before the events read, so each drive is said from "…" and its counts as its
    latest ("smu.V … 667 mV → 2 V, its latest 200 values")."""
    sets: Dict[str, List[Tuple[Dict[str, Any], Any]]] = {}
    reads: Dict[str, int] = {}
    reasons: List[str] = []
    other: List[str] = []
    same: List[str] = []
    held: Dict[str, Any] = {}   # a drive already at a value the run asked for (its first point, often)
    for e in group:
        if e.get("action") == "read":
            reads[str(e.get("target"))] = reads.get(str(e.get("target")), 0) + 1
            continue
        if e.get("action") == "no-change":
            same.append(str(e.get("message") or ""))
            held.setdefault(str(e.get("target")), e.get("value"))
            continue
        m = _STEP.match(str(e.get("message") or ""))
        if m is None:
            other.append(str(e.get("message") or ""))
            continue
        sets.setdefault(str(e.get("target") or m.group(1)), []).append((e, m))
        why = (m.group(4) or "").strip()[1:-1]
        if why and why not in reasons:
            reasons.append(why)
    parts = []
    for steps in sets.values():
        first = steps[0][1]
        # where it was, then each value it turned at (or, for a switch or a word, changed to), then where it ended
        points = [(steps[0][0].get("before"), first.group(2))] + [(e.get("value"), m.group(3)) for e, m in steps]
        numeric = all(_number(v) for v, _ in points)
        way: List[Tuple[Any, str]] = [points[0]]
        for k in range(1, len(points)):
            v, shown = points[k]
            if numeric and v == way[-1][0]:
                continue
            if numeric and len(way) > 1:
                a, b = way[-2][0], way[-1][0]
                if (b - a) * (v - b) > 0:   # still the same way: the last turn moves on
                    way[-1] = (v, shown)
                    continue
            if not numeric and shown == way[-1][1]:
                continue
            way.append((v, shown))
        text = "%s %s%s" % (first.group(1), "… " if partial else "", " → ".join(s for _, s in way))
        # how many values it took: "in 25 steps" of a 25-point sweep read as 25 steps, which is 26 points (W007); a
        # set to the value just set (a setup's start, then the sweep's first point) is no value of its own, and a
        # first point it was already at is one
        values = [e.get("value") for e, _ in steps]
        key = str(steps[0][0].get("target") or first.group(1))
        if not partial and key in held and held[key] == steps[0][0].get("before"):
            values.insert(0, held[key])
        n = 1 + sum(1 for k in range(1, len(values)) if values[k] != values[k - 1])
        parts.append(text + (", %s%d values" % ("its latest " if partial else "", n) if numeric and n > 1 else ""))
    parts += other
    if not parts and not reads:
        parts += same
    if reads:
        n = sum(reads.values())
        parts.append("%s%d reading%s (%s)" % ("its latest " if partial else "", n, "" if n == 1 else "s",
                                             ", ".join(reads)))
    return "; ".join(parts or ["%d commands" % len(group)]) + (" (%s)" % ", ".join(reasons) if reasons else "")
