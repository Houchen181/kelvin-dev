"""A run's or a day's record as Markdown, with its figures, for an electronic lab notebook (F3 #20: no ELN export).

    <data folder>/eln/<name>/
        <name>.md      the record: what ran, when and who approved it, the conditions at its start and each
                       instrument's calibration then, what it set and swept and measured, the results with their fits,
                       the assessment and its issues, what it left on, and the plan, its device and project, the
                       device's protection while it ran and the notes on it; a day's adds the day's lab record
        figures/       each run's plots as PNG, linked from the Markdown

Written by code from what Kelvin keeps (the run folders and the lab record, as reports gather them), never through a
model, so every number is the run's own. Markdown pastes into most notebooks (eLabFTW, LabArchives, Benchling,
OneNote, Obsidian), and the folder, or its .zip from the portal, uploads whole."""
from __future__ import annotations

import datetime
import io
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

FOLDER = "eln"
MAX_RUNS = 40          # a day's record past this many runs keeps the latest
MAX_DAY_LINES = 400    # the day's lab record, its latest lines
# the lab record's events a day's page keeps: what was run, approved, stopped, changed; not every command sent
DAY_TYPES = {"ask", "answer", "run_start", "run_end", "run_refused", "run_declined", "trip", "alarm", "alarm_cleared",
             "stop", "lab_changed", "approval_mode", "preflight", "queue_start", "queue_end", "queue_declined",
             "queue_refused", "bring_to_safe",
             "queue_pause", "mount", "unmount", "protection", "limits", "lab_reviewed", "hands_on", "hands_off",
             "owner_pin", "calibration", "instrument_switched", "instrument_added", "instrument_removed", "incident",
             "incident_safe", "idle_off", "data_folder", "report", "watch", "review", "queue_pause_taken_back",
             "step", "annotation", "sample", "procedure", "procedure_step", "entry", "entry_signed", "export", "backup", "sample_picture"}


def _cell(text: Any) -> str:
    """A table cell: one line, its pipes escaped."""
    return " ".join(str(text if text is not None else "").split()).replace("|", "\\|") or " "


def _table(header: Sequence[str], rows: Iterable[Sequence[Any]]) -> List[str]:
    rows = list(rows)
    if not rows:
        return []
    return ["| %s |" % " | ".join(_cell(h) for h in header), "|%s|" % "|".join("---" for _ in header)] + \
        ["| %s |" % " | ".join(_cell(c) for c in row) for row in rows]


def _safe_name(text: str) -> str:
    return re.sub(r"[^\w.-]+", "_", text).strip("._")[:60] or "record"


def _calibration_lines(home: Optional[Path], instruments: Iterable[str], started: str) -> List[str]:
    """Each instrument's calibration in force when the run started, as recorded (profiles.py)."""
    if home is None:
        return []
    from . import profiles
    try:
        when = datetime.datetime.fromisoformat(started)
    except (TypeError, ValueError):
        return []
    out = []
    for name in instruments:
        try:
            record = profiles.calibration_at(home, name, when)
        except KeyError:
            continue
        if not record:
            continue
        state = record.get("state") or {}
        words = state.get("words") or ""
        if state.get("state") == "overdue":
            words = "**out of date at the time of the run** (due %s)%s" % (
                record.get("due"), ", certificate %s" % record["certificate"] if record.get("certificate") else "")
        out.append("- %s: %s%s" % (name, words, ", serial %s" % record["serial"] if record.get("serial") else ""))
    return out


def run_markdown(part: Any, figures: Sequence[Tuple[str, str, str]], meta: Dict[str, Any], level: int = 2,
                 calibration: Sequence[str] = (), timing: Sequence[Tuple[str, str]] = ()) -> List[str]:
    """One run's section. part: its report part (reports.model.RunPart); figures: (file, title, caption) of its
    plots, as written; meta: its folder and lab; level: its heading's level; timing: (file, where) of the drawings of
    the pulse sequence it played (_timing_figures)."""
    h = "#" * level
    out = ["%s %s, run %s" % (h, part.plan, part.run_id), ""]
    out += _table(["", ""], [r for r in (
        ("When", part.when), ("Duration", part.duration), ("Points", part.points), ("Status", part.status),
        ("Why it stopped", part.reason if part.status != "done" else ""), ("Operator", part.operator),
        ("Submitted by", getattr(part, "submitted", "")),
        # an import's importer, never its operator (provenance.importer_of: Ngozi's read "Operator | import", W042)
        ("Kept by" if part.operator.startswith("none") else "Imported by", getattr(part, "importer", "")),
        ("Approval mode", "; ".join(part.mode)),   # auto mode or asking, and a dry run (mode_lines), as its reports
        ("Project", part.project), ("Device", part.device), ("Device protection", "; ".join(part.protection)),
        ("Lab", meta.get("lab") or ""), ("Instruments", "simulated" if meta.get("simulated") else ""),
        ("Run folder", meta.get("folder") or "")) if r[1]])
    if meta.get("came_from"):   # where an import's data came from: its file, SHA-256 and copy (imported_lines)
        out += ["", "%s# Where it came from" % h, ""] + ["- %s" % line.strip() for line in meta["came_from"]]
    if part.notes:   # how people judged it afterwards: flags, tags, comments (annotate)
        out += ["", "%s# Notes on the run" % h, ""] + ["- %s" % n for n in part.notes]
    from .reports.result import run_result   # its conditions, each held, free or drifted, as its reports state them
    held = run_result(part).held
    did = [("Conditions", [", ".join(held)] if held else []), ("Set first", part.setup),
           ("Swept (planned)" if part.reached else "Swept", part.sweep), ("Reached", part.reached),
           ("Measured", part.measured)]
    if any(v for _, v in did):
        out += ["", "%s# What it did" % h, ""]
        out += ["- %s: %s" % (k, "; ".join(v)) for k, v in did if v]
    if getattr(part, "sequences", None) or part.timing:   # the pulse sequence it played, every edge, drawn (Erik)
        out += ["", "%s# Timing" % h, ""] + _timing_lines(part)
        for file, where in timing:
            out += ["", "![The sequence as played%s](%s)" % (where.replace("]", ")"), file)]
    if part.conditions:
        out += ["", "%s# Conditions at the start" % h, ""]
        out += _table(["Instrument", "Values"], part.conditions)
        if part.away:
            out += ["", "Away from safe at the start: %s." % ", ".join(part.away)]
    if calibration:
        out += ["", "%s# Calibration" % h, ""] + list(calibration)
    if figures or part.results or part.assessment:
        out += ["", "%s# Results" % h]
        from .reports.result import run_result   # its key result as every report and the digest give it
        key = run_result(part).key_result()
        if key:
            out += ["", "**Key result.** %s" % key]
        for file, title, caption in figures:
            out += ["", "![%s](%s)" % (title.replace("]", ")"), file), "", "*%s*" % caption.replace("*", "\\*")]
        for t in part.results:
            out += [""] + (["**%s**" % t.title, ""] if t.title else []) + _table(t.header, t.rows)
        if part.assessment:
            out += ["", "**Assessment.** %s" % part.assessment]
        caveats = run_result(part).caveats   # as its reports carry them: never a ratio's raw parts' (Erik)
        if caveats:
            out += ["", "**Issues:**"] + ["- %s" % i for i in caveats]
        from .reports.result import for_people   # for people, never the chat's tool calls (Okafor, round 5)
        if for_people(part.next):
            out += ["", "**Next.** %s" % for_people(part.next)]
    if part.events:
        out += ["", "%s# Approvals and events" % h, ""] + ["- %s %s" % (t, text) for t, text in part.events]
    if part.changes or part.unread:
        out += ["", "%s# At the end" % h, ""]
        out += ["- Ended somewhere else than it began: %s" % c for c in part.changes]
        out += ["- Couldn't be read at the end: %s" % u for u in part.unread]
    if part.plan_text.strip():
        out += ["", "%s# Plan" % h, "", "```yaml", part.plan_text.strip(), "```"]
    return out


def markdown(report: Any, figures: Dict[str, List[Tuple[str, str, str]]], metas: Dict[str, Dict[str, Any]],
             calibration: Dict[str, List[str]], day_log: Sequence[str] = (), exported_by: str = "",
             left: int = 0, timing: Optional[Dict[str, List[Tuple[str, str]]]] = None) -> str:
    """The record as one Markdown page: a run's, or several runs' (a day's) with that day's lab record. left: the
    runs of unshared work (another project's or chat's) it leaves out."""
    many = len(report.runs) > 1 or bool(day_log)
    lines = ["# %s" % report.title, ""]
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    lines.append("Kelvin lab record%s. %s. Exported %s%s." % (", %s" % report.lab if report.lab else "",
                                                             report.subtitle, stamp,
                                                             " by %s" % exported_by if exported_by else ""))
    if report.simulated:
        lines += ["", "> Simulated instruments: these runs measured no real sample."]
    if left:
        lines += ["", "> %d run%s of unshared work (another project's or chat's) %s left out of this record, with "
                  "%s part of the lab record." % (left, "" if left == 1 else "s", "is" if left == 1 else "are",
                                                  "its" if left == 1 else "their")]
    if many:
        lines += ["", "## Runs", ""]
        lines += _table(["When", "Run", "Plan", "Status", "Points"],
                        [(r.when, r.run_id, r.plan, r.status, r.points) for r in report.runs]) or ["No runs."]
    for part in report.runs:
        lines += [""] + run_markdown(part, figures.get(part.run_id, []), metas.get(part.run_id, {}),
                                     3 if many else 2, calibration.get(part.run_id, []),
                                     (timing or {}).get(part.run_id, []))
    if day_log:
        lines += ["", "## The day's lab record", "", "Approvals, refusals, runs, stops, alarms and changes to the lab, "
                  "as Kelvin's record (events.jsonl) keeps them; every command is there too.", ""]
        lines += ["- %s" % line for line in day_log]
    return "\n".join(lines).rstrip() + "\n"


def _timing_lines(part: Any) -> List[str]:
    """The pulse sequence a run played, at each end of a swept time: its times and period, and every edge."""
    from . import pulses
    from .reports.collect import timing_head
    if not getattr(part, "sequences", None):   # its report's words, where its sequences couldn't be built again
        return ["    %s" % line for line in part.timing]
    gen = part.timing[0].split(":", 1)[0] if part.timing else "pulses"
    out: List[str] = []
    for at, seq in part.sequences:
        try:
            edges = pulses.describe(seq).split("\n")[1:]
        except Exception:   # its times and period stand
            edges = []
        out += ["    %s" % line for line in timing_head(gen, seq, at) + edges] + [""]
    return out[:-1]


def _timing_figures(part: Any, folder: Path) -> List[Tuple[str, str]]:
    """The drawings of the sequence a run played (pulses.png), at each end of a swept time, as PNG in figures/."""
    from . import pulses
    out = []
    for n, (at, seq) in enumerate(getattr(part, "sequences", None) or [], 1):
        try:
            png = pulses.png(seq)
        except Exception:   # a drawing that can't be made never loses the record: its words stay
            continue
        name = "%s-timing-%d.png" % (_safe_name(part.run_id), n)
        (folder / "figures").mkdir(parents=True, exist_ok=True)
        (folder / "figures" / name).write_bytes(png)
        out.append(("figures/" + name, at))
    return out


def _figures(part: Any, folder: Path) -> List[Tuple[str, str, str]]:
    """Each of a run's plots as a PNG in figures/: (file as linked, title, caption in words)."""
    from .pictures import charts_caption, charts_png
    out = []
    for n, chart in enumerate(part.charts, 1):
        try:
            png = charts_png([chart])
        except Exception:   # a plot that can't be drawn never loses the record: its words stay
            continue
        name = "%s-%d.png" % (_safe_name(part.run_id), n)
        (folder / "figures").mkdir(parents=True, exist_ok=True)
        (folder / "figures" / name).write_bytes(png)
        out.append(("figures/" + name, chart.title, charts_caption([chart])))
    return out


def _day_log(events: Sequence[Dict[str, Any]], day: str, line: Any) -> List[str]:
    """That day's lab record in words, oldest first, one line per decision as Activity reads it (provenance.together:
    a person's answer, its card's record and the run's own record of a decline are one line; Hana's and Adeyemi's
    ELN listed each decline three times, 2026-12-23): a command the gate refused too (an interlock, a limit), with who
    sent it, as a refused plan is (Adeyemi, 2026-12-22: her interlock refusal was left out)."""
    from .agent.approval import actor_text, event_actor   # who, in words: never the internal "agent"
    from .provenance import group_line, together
    from .reports.collect import refused_command
    picked = []
    for e in events:
        if not str(e.get("wall", "")).startswith(day):
            continue
        if not refused_command(e) and (e.get("type") not in DAY_TYPES or
                                       e.get("type") == "preflight" and e.get("ok")):
            continue
        picked.append(e)
    out = []
    for group in together(picked, steps=False):
        e = group[0]
        if refused_command(e):
            out.append("%s %s: %s" % (str(e.get("wall", ""))[11:19], event_actor(e), e.get("message") or ""))
        elif e.get("type") == "calibration":
            out.append("%s %s: %s calibration recorded, due %s%s" % (
                str(e.get("wall", ""))[11:19], actor_text(e.get("by") or "human", e.get("account")),
                e.get("instrument"), e.get("due"), " (certificate %s)" % e["certificate"] if e.get("certificate")
                else ""))
        else:
            out.append(group_line(group, line))
    return out[-MAX_DAY_LINES:]


def export(rt: Any, runs: Optional[List[str]] = None, day: str = "", last: int = 0, by: str = "agent",
           target: Optional[Path] = None) -> Dict[str, Any]:
    """Write the record of these runs (or of a day: its runs and its lab record) into the data folder's eln/, or
    target. Returns where (path, the .md file), its name and how many runs and figures. KeyError, ValueError: no
    such run or day."""
    from .agent.runtime import event_line
    words = str(day or "").strip().lower()
    if words in ("today", "yesterday"):
        day = (datetime.date.today() - datetime.timedelta(days=1 if words == "yesterday" else 0)).isoformat()
    elif day:
        try:
            day = datetime.date.fromisoformat(str(day).strip()).isoformat()
        except ValueError:
            raise ValueError("day must be YYYY-MM-DD, today or yesterday")
    # only the runs, and the lab record, that whoever asks may see: unshared work of another project or chat is left
    # out (LabRuntime.viewing), and the record says how many runs
    last = max(0, int(last or 0))   # 0 or less: not given (the latest run)
    ids, left = rt.picked(runs, day, last) if (runs or day or last) else rt.picked(last=1)
    if not ids and not day:
        raise KeyError("no runs yet" if not left else "no runs here: %d of unshared work (another project's or chat's) "
                       "aren't shown here" % left)
    ids = ids[-MAX_RUNS:]
    events = rt.seen_events(rt.gate.log.events())
    if ids:   # as the reports gather runs (reports.collect): the runtime's collector finds every run's folder
        report = rt._collector().report(ids, "", "", (), rt.lab.config.name, False)
    else:   # a day with no runs: its lab record alone
        from .reports.model import Report
        report = Report(title="", subtitle="no runs", created="", lab=rt.lab.config.name, simulated=False)
    metas = {}
    for r in ids:
        try:
            meta = rt._run_meta(r)
        except Exception:
            meta = {}
        try:
            folder = str(rt._run_dir(r))
        except KeyError:
            folder = ""
        from .provenance import imported_lines   # as run_provenance says it
        metas[r] = {"lab": meta.get("lab") or "", "simulated": meta.get("simulated"), "folder": folder,
                    "started": meta.get("started") or "", "came_from": imported_lines(meta, full=True)}
    report.simulated = bool(ids) and all(m.get("simulated") for m in metas.values())
    when = datetime.date.fromisoformat(day).strftime("%b %d %Y").replace(" 0", " ") if day else ""
    if day:
        report.title = "Lab record, %s" % when
        name = "%s-lab-record" % day
    elif len(ids) == 1:
        report.title = "Run %s" % ids[0]
        name = ids[0]
    else:
        report.title = "Runs %s to %s" % (ids[0], ids[-1])
        name = "%s-to-%s" % (ids[0][:15], ids[-1][:15])
    name = _safe_name(name)
    folder = (target or rt.data_dir / FOLDER) / name
    folder.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(folder / "figures", ignore_errors=True)   # this record's figures only, never an earlier one's
    figures = {part.run_id: _figures(part, folder) for part in report.runs}
    timing = {part.run_id: _timing_figures(part, folder) for part in report.runs}
    home = getattr(rt, "home", None)
    calibration = {}
    for part in report.runs:
        used = [n for n, _ in part.conditions]   # the instruments its start snapshot read
        calibration[part.run_id] = _calibration_lines(home, used, metas.get(part.run_id, {}).get("started", ""))
    log = _day_log(events, day, getattr(rt, "sample_event_line", event_line)) if day else []
    from .agent.approval import actor_text   # who exported it, in words: never the internal "agent"
    text = markdown(report, figures, metas, calibration, log, exported_by=getattr(rt, "user", None) or actor_text(by),
                    left=left, timing=timing)
    path = folder / (name + ".md")
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    rt.gate.log.write("eln_export", by=by, name=name, runs=len(ids), day=day or None)
    return {"path": str(path), "folder": str(folder), "name": name, "runs": len(ids),
            "figures": sum(len(f) for f in figures.values()) + sum(len(t) for t in timing.values()), "left": left}


def zipped(folder: Any) -> bytes:
    """The record's folder as a .zip: its Markdown and its figures, as an ELN takes them."""
    folder = Path(folder)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(folder.rglob("*")):
            if f.is_file() and not f.name.endswith(".tmp"):
                z.write(f, Path(folder.name) / f.relative_to(folder))
    return buf.getvalue()


def answer(result: Dict[str, Any]) -> str:
    """The export_eln tool's answer."""
    left = result.get("left") or 0
    return ("ELN record: %s (%d run%s, %d figure%s in figures/ beside it%s). Paste the Markdown into the notebook, or "
            "upload the folder; the portal's Runs pane downloads it as a .zip." % (
                result["path"], result["runs"], "" if result["runs"] == 1 else "s", result["figures"],
                "" if result["figures"] == 1 else "s", "; %d run%s of unshared work (another project's or chat's) "
                "left out" % (left, "" if left == 1 else "s") if left else ""))
