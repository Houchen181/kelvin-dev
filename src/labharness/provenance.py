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
# what run_provenance reads of the lab record: approvals, stops, trips and alarms
RUN_EVENTS = {"ask", "answer", "stop", "trip", "alarm", "alarm_cleared", "call_cancelled", "hands_on"}

# what the activity tool's kinds stand for
GROUPS = {"approvals": {"ask", "answer"},
          "stops": {"stop", "call_cancelled", "hands_on", "hands_off", "incident", "idle_off"},
          "runs": {"run_start", "run_end", "run_refused", "run_declined", "preflight"},
          "settings": {"command"},
          "alarms": {"alarm", "alarm_cleared", "trip", "watch"},
          "lab": {"lab_changed", "lab_connected", "instrument_switched", "mount", "unmount", "protection", "card",
                  "data_folder", "approval_mode", "chain", "report", "lab_memory"},
          "people": {"signed_in", "signed_out"},
          "computer": {"computer_task", "computer", "computer_task_end"}}


def _when(iso: Any) -> str:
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
    if computed is not None:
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
    if not sources:   # imported before Kelvin kept its files' records
        out.append("from %s (imported before Kelvin kept each file's SHA-256 and a copy)" % ", ".join(
            Path(str(f)).name for f in meta.get("imported") or []))
    return out


def _imported_provenance(run_dir: Path, rec: Any, files: Iterable[str]) -> str:
    """An imported run's provenance: where it came from (imported_lines), who imported it, how it was read, and what
    the import noted. No conditions, chain or approvals: an import touches no instrument."""
    from .agent.approval import actor_text
    meta = rec.meta
    computed = isinstance(meta.get("computed"), dict)
    out = ["run %s: %s, %s (%s)" % (run_dir.name, meta.get("plan") or "?", meta.get("status") or "unfinished",
                                    "computed, not measured" if computed else
                                    "imported from another program's files: Kelvin didn't measure it")]
    out += imported_lines(meta, full=True)
    out.append("points: %s" % meta.get("points", "?"))
    who = [("imported by", actor_text(meta["operator"]) if meta.get("operator") not in (None, "import") else None),
           ("signed-in person", meta.get("user")), ("project", meta.get("project_name")),
           ("device", meta.get("device_name"))]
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
    from .reports import Collector
    from .reports.collect import planned_of, points_text
    rec = rundata.load(run_dir, with_rows=False)   # its record without its points: quick for any size of run
    meta = rec.meta
    if meta.get("imported"):
        return _imported_provenance(run_dir, rec, files)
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
    from .agent.approval import actor_text
    who = [("started by", actor_text(meta["operator"]) if meta.get("operator") else None),
           ("signed-in person", meta.get("user")),
           ("project", meta.get("project_name")), ("device", meta.get("device_name"))]
    out.append("; ".join("%s %s" % (k, v) for k, v in who if v))
    q = meta.get("queue")
    if isinstance(q, dict):
        out.append("queue item %s%s" % (q.get("position", "?"), ": " + q["note"] if q.get("note") else ""))
    out.append("lab: %s (%s instruments); Kelvin %s" % (meta.get("lab") or "?", "simulated" if meta.get(
        "simulated", True) else "real", meta.get("labharness") or "?"))
    if meta.get("held"):
        out.append("held while it measured: " + "; ".join("%s %s" % kv for kv in meta["held"].items()))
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
    sweep = c._sweep_lines(plan)
    if sweep:
        out.append("  swept: " + "; ".join(sweep))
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
    out += ["  " + line for line in lines] or ["  none recorded (a plan that only measures, or inside an approved "
                                              "range, asks nobody)"]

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


def run_cards(meta: Dict[str, Any], name: str, events: Sequence[Dict[str, Any]]
              ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """(the run's own card, its queue's), each None when there is none: its own a plan's card or a script's, asked in
    the 15 minutes before it started, and for a queue item only one the queue asked after the queue's yes; its
    queue's, the last before it started. Its provenance and its reports credit these alike: a queued run's report
    once credited the card of a direct run of the same plan, before the queue (Sam, review 2026-12-22)."""
    t0 = str(meta.get("started") or "")
    if not t0:
        return None, None
    try:
        before = (datetime.fromisoformat(t0) - timedelta(minutes=15)).isoformat()
    except ValueError:
        before = t0
    queued = isinstance(meta.get("queue"), dict)
    queue = [e for e in events if e.get("type") == "ask" and str(e.get("wall", "")) <= t0
             and str(e.get("request", "")).startswith("Run the queue")] if queued else []
    titles = ("Run plan %s:" % name,) + (("Run script %s?" % name,) if meta.get("script") else ())
    own = [e for e in events if e.get("type") == "ask" and before <= str(e.get("wall", "")) <= t0
           and str(e.get("request", "")).startswith(titles)   # a queue item's, asked by the queue after its yes
           and (not queued or "queue" in str(e.get("by") or "") and (not queue or e["wall"] >= queue[-1]["wall"]))]
    return (own[-1] if own else None), (queue[-1] if queue else None)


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
    """Who an event is from, when the record says more than its by: the signed-in person, and where they answered
    from (an approval's channel and device; a mount's device is the sample, not who)."""
    where = (e.get("channel"), e.get("device")) if e.get("channel") else ()
    bits = [str(x) for x in (e.get("account") or e.get("user"),) + tuple(where) if x]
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
    counted. A plan's steps of one ramp or sweep in a row are one line (magnet.B 0 T → 2 T in 20 steps), unless
    kinds asks for settings alone: Adeyemi's day was 45 lines of 'magnet.B 1.3 T → 1.4 T, 30 s' (2026-12-22), and
    asking for approvals, stops, lab, people and settings gave her 118 events, most of them one sweep's steps."""
    from .agent.approval import actor_text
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
    for e in events:
        wall = str(e.get("wall", ""))
        if not (a <= wall <= b) or (wanted and e.get("type") not in wanted):
            continue
        actor = " ".join([str(e.get(k) or "") for k in ("by", "account", "user", "channel", "device")]
                         + [actor_text(e.get("by"))]).lower()   # as the lines say it too: "Kelvin's AI", "a person"
        if needle and needle not in actor:
            continue
        if hidden is not None and hidden(e):
            left += 1
            continue
        picked.append(e)
    head = "the lab record from %s to %s (this computer's clock, not the simulated lab's time)%s%s: %d event%s" % (
        t0.strftime("%Y-%m-%d %H:%M"), t1.strftime("%Y-%m-%d %H:%M"), ", by %s" % who if needle else "",
        ", %s" % kinds if wanted else "", len(picked), "" if len(picked) == 1 else "s")
    limit = max(1, min(int(limit or 60), 400))
    groups = _steps_together(picked) if wanted != {"command"} else [[e] for e in picked]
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
            text = "%s %s: %s" % (text[:8], actor_text(e["by"]), _steps_line(group) if len(group) > 1 else text[9:])
        lines.append("  %s %s%s" % (text[:8], _who(e) if e.get("type") != "answer" else "", text[9:]))
    if not picked:
        lines.append("nothing recorded then%s" % (" that matches" if needle or wanted else ""))
    return "\n".join(lines)


_STEP = re.compile(r"^(\S+) (.+?) → (.+?)(?:, [^,(]*)?( \([^)]*\))?$")


def _steps_together(events: Sequence[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """The events, a plan's (or a script's) steps of one drive in a row (a ramp's, a sweep's: set by the same plan,
    each from where the one before ended, the same way and for the same reason) as one group, each other event
    alone. A setting read from a raw command keeps its line, with the command: its words begin with it ("raw 'SOUR:VOLT
    0.1' → smu.V 0 V → 100 mV"), and a script's ramp so sent read "raw 'SOUR:VOLT 0.1' → smu.V 300 mV → 400 mV in 4
    steps" for 0 V → 400 mV."""
    def way(e: Dict[str, Any]) -> Any:
        a, b = e.get("before"), e.get("value")
        return (b > a) - (b < a) if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (a, b)) \
            else None
    out: List[List[Dict[str, Any]]] = []
    for e in events:
        last = out[-1][-1] if out else None
        step, before = _STEP.match(str(e.get("message") or "")), _STEP.match(str((last or {}).get("message") or ""))
        if last is not None and step and before and not e.get("command") and not last.get("command") and \
                e.get("type") == last.get("type") == "command" and \
                e.get("action") == last.get("action") == "set" and e.get("target") == last.get("target") and \
                e.get("by") == last.get("by") and str(e.get("by") or "").startswith(("plan:", "script:")) and \
                e.get("before") == last.get("value") and way(e) == way(last) is not None and \
                step.group(4) == before.group(4):
            out[-1].append(e)
        else:
            out.append([e])
    return out


def _steps_line(group: Sequence[Dict[str, Any]]) -> str:
    """A run of steps in one line: magnet.B 0 T → 2 T in 20 steps (plan approval)."""
    first, last = _STEP.match(str(group[0].get("message"))), _STEP.match(str(group[-1].get("message")))
    return "%s %s → %s in %d steps%s" % (first.group(1), first.group(2), last.group(3), len(group),
                                         last.group(4) or "")
