"""What the agent can do, as short plain-text answers (feature #9: concise).

All instrument access goes through the safety gate. Changes to the lab go one at a time under the lab's lock, and
each instrument has a lock of its own for a reading (lablock.py): a reading never waits for a run, and never sends a
command to an instrument the run is using (its latest values instead). The approval page reads cached state and
never waits on the lock.
"""
from __future__ import annotations

import contextlib
import contextvars
import csv
import dataclasses
import hashlib
import inspect
import io
import functools
import json
import logging
import math
import re
import sys
import threading
import time
import types
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple, Union

import yaml

from .. import frames, pulses
from ..cards import ParamSpec, num, plot_points, thin, trace_x
from ..engine import RunEngine, RunReport
from ..eventlog import EventLog, RunFolderError, RunFolders, RunStore, plan_text
from ..gate import (DRIVE_CHANGE, ApprovalRequest, Approver, SafetyGate, _dur, answer_said, asked_because, card_said,
                    place_in, place_of, reading_away)
from ..instrument import briefly, ended_by
from ..lab import Lab
from ..lablock import HELD, LabLock
from ..labconfig import Allowed, ConfigError, Envelope, load_lab_config
from .. import carddraft
from .. import experiment
from .. import protection
from .. import rundata, runnotes
from .. import words
from ..literature import Literature
from ..monitor import Monitor, Watch
from ..notify import Notifier
from ..plans import Plan, PlanError, load_plan, variables_of, with_names, with_units
from ..scanlibrary import Library
from ..scanqueue import (KINDS, Item, ScanQueue, ScriptItem, given_name, load_named, load_script_item, load_step,
                         parse_item, save_named, saved_queues)
from ..reports import Collector, pick_runs, write_pdf, write_pptx
from ..reports.pdf import unshown
from ..reports.pptx import every_run
from ..reports.result import across
from ..reports.collect import LOG_TYPES, RUN_EVENT_TYPES, refused_command
from ..reports import kinds as report_kinds
from ..reports.document import write_document_pdf, write_document_pptx
from ..timing import Timing
from ..yamlio import load_yaml
from .approval import AI, AI_STOP, actor_text, allowed_text, asked_by, card_drives, done_by, stop_said

if TYPE_CHECKING:
    from ..catalog import Catalog

MAX_WAIT_S = 3600
IDLE_OFF_S = 3600.0   # light left on this long with nothing happening goes to safe (None or 0: never)
LIGHT = ("laser", "laser-driver", "light-source", "led", "lamp")   # card kinds whose output is light on the sample
BACKGROUND_S = 5.0    # how often Kelvin looks for that, and (once, after a start) for what a restart left
BUSY_WAIT_S = 30.0   # how long a request waits for the lab while another holds it, before it answers "busy"
READ_WAIT_S = 10.0   # how long a reading waits for another reading of the same instrument, before it gives the latest
UI_LISTS = ("pending", "history", "unavailable", "unreviewed", "drafts", "watches", "alarms", "notices",
            "instruments", "events")   # the Lab panel's parts that are lists
LOOK_S = 30.0       # the Lab panel reads an instrument by itself at most this often (a run's points show meanwhile)
SETTINGS_S = 120.0  # and its settings, which change only when someone changes them, this often
LAB_STATUS_S = 10.0  # lab_status (the agent's look) reads again what was read longer ago than this
RETRY_MS = 1000     # a retry of an instrument that stopped answering waits this long at most: the bus is everyone's
PANEL_WAIT_S = 0.2   # the same, for the Lab panel's look every few seconds: it shows the latest values meanwhile
PANEL_LOOK_S = 0.5   # how long the Lab panel's poll waits for its look at the instruments, then shows the latest
CHECK_READ_S = 1.0   # how long a queue item's check waits for what it reads of an instrument (a source's range)
STOP_LOOK_S = 2.0    # how long stop_run waits for its look at what is still on; past it, the report after the stop says
CLOSING_WAIT_S = 0.5   # and for the look at what a change touched, as it ends (_look_after), while it still has the lab
CONNECT_WAIT_S = 1.0   # how long connect_pending waits for the lab per instrument, before connecting it beside the work
HANDS_WAIT_S = 10.0    # how long Hands on the sample waits for the stopped work, before finishing in the background
AFTER_STOP_S = 900.0   # how long the card after a Stop waits, in the background, for the stopped work to end
SEQ_VIEW_S = 1.0       # how long the Sequence's view waits for its reading of files (queue_view), then shows the last
PANEL_FILE_S = 0.5     # how long the Lab panel's poll waits for its read of the record's latest events, then the last
PANEL_EVENTS = 200     # the record's latest events the Lab panel reads: a run's steps are one line of them
PANEL_LINES = 25       # the lines its Activity shows (provenance.panel_lines: one per decision)
# what the * on lab_status's values marks, said above them when one is starred
STARS = ("a * below marks each setting away from its safe value, also one that acts on nothing now (a rate, a current "
         "limit, a level whose output is off), and a set point's reading still away from safe")
STUCK_S = 3.0          # an exchange (or a wait for an instrument's connection) this old: stop_run says what it waits for
STOP_SETTLE_S = 0.35   # how long a Stop takes to end a wait on an instrument (adapters.STOP_SLICE_S and a margin)
RESCUE_WAIT_S = 15.0   # how long Bring to safe waits for stopped work stuck on an instrument, then goes beside it
RESCUE_MAX_S = 120.0   # and for stopped work still on its way to safe (a ramp), then goes beside it all the same
SCAN_STALL_S = 120.0   # a scan's step (an address asked, a port opened) that hasn't moved on for this long is hung
SWITCH_CLOSE_S = 15.0   # how long the old lab's connections may take to close as the lab changes (each on its own thread)
STILL_CLOSING = "(an earlier closing, still under way)"   # close_instruments' answer while another call closes them
# a queue card's word on open alarms (gate.alarm_open): its approval doesn't cover an instrument with one
ALARM_UNCOVERED = ("While an instrument has an alarm nobody has said Got it to (a guard's trip, an interlock, a wait "
                   "that gave up, a watch that acted), this approval doesn't cover its changes: each asks a person first")
# a queue card's one line on the lab's scripts it approves for that queue run (the owner's decision, 2026-12-23),
# ending with what an unanswered card does, by the queue's on a failure: a declined script is a failed item
QUEUE_SCRIPTS = ("The lab's own scripts below: your yes runs each in this queue run without asking again while its "
                 "file stays as it is now (its sha256 below) and its drives stay within its ranges below; a change, or "
                 "more, asks again, and unanswered %s")
QUEUE_UNANSWERED = {"pause": "the queue pauses there",
                    "continue": "that script ends there, failed, and the queue goes on to the next (on a failure: "
                                "continue)"}
MAX_CONFIG_CHARS = 30000   # of the lab config shown at once; an instrument's own entry is always shown whole
SETUP_STEPS = ("connecting", "scanning", "drafting", "reading")   # the instrument setup at work (autosetup.py)
# a rehearsal is never a run (field tests: run_plan with dry_run: true went on to run for real)
REHEARSAL = ("REHEARSAL ONLY, on the simulated lab: nothing was sent to the instruments. A real run is its own call "
             "(%s without dry_run), made when the person asks for it.")
# the lab a run made of run_python's output reads (import_data): computed, never measured (_computed)
COMPUTED = "computed by run_python, not measured"
SCRIPTS_NEXT = ("Next, with the person (nothing above was sent to any instrument): add each instrument that is not in "
                "the lab yet with add_instrument at its address, with the likely card and the connection settings "
                "above (Kelvin checks who answers there first); one with no card fitting: draft_card, saying which "
                "commands the scripts use, as those are the ones this lab relies on. The limits above come from the "
                "values the scripts use: propose them and set them only once the person agrees. Then offer to keep "
                "each measurement script as a recipe (save_recipe; it shows in the chat): its loops become sweeps "
                "(an outer loop, the outer axis), its readings the measure list, its waits the settle times, its "
                "setup and its end the setup and after steps; say what it can't carry over (the script's own "
                "processing, plotting). Never run the scripts.")
LABVIEW_NEXT = ("Next, with the person (nothing above was sent to any instrument, and no VI was run): add each "
                "instrument that is not in the lab yet with add_instrument at its address and the likely card, under "
                "the name the scans give it; one with no card fitting: draft_card. The limits above come from the "
                "values the VIs use: propose them and set them only once the person agrees. A translated scan is a "
                "plan: show it with what didn't translate, and run it (run_plan) only once the person agrees; the "
                "person keeps scans in their library in Lab → Set up… → From your LabVIEW…. A VI not read yet "
                "can't be translated: never guess what it does. Never run a VI.")
SPECIALMEASURE_NEXT = (
    "Next, with the person (nothing above was sent to any instrument, and no MATLAB was run): set the lab up in Lab → "
    "Set up… → From Special Measure…, where the person picks the setup script, checks each instrument's card and the "
    "limits and ramp rates its channels give, and adds them with the channels' names (the lab config's names:, which "
    "plans, get_value and set_value then take); or add each instrument with add_instrument at its address and the "
    "likely card: it takes the rack's name, and the rack's limits and ramp rates wait in its review for the person to "
    "accept (never set limits yourself). One with no card fitting: draft_card, from its driver (the smc file above): "
    "the commands each channel sends. Its scans become Kelvin scans there (Keep), and its runs import as runs "
    "(Import). Never run MATLAB, a setup script or a driver.")


class Unread(str):
    """A survey's words when it read none of the lab's files (no scripts folder yet, a folder that isn't there, one
    with nothing in it to read): Kelvin's own, which the tools never mark as text from the lab's work (server.outside),
    so a chat that surveyed nothing keeps auto mode's approvals. Field report 2026-12-09: survey_scripts said "not read:
    this lab has no scripts folders yet", and the chat's next install waited for a person, as after the lab's scripts."""


def _light(card: Any) -> bool:
    """A light source on the sample (a laser, a laser driver, an LED or lamp source)."""
    return card.kind in LIGHT or "laser" in card.kind


def _write_json(path: Path, data: Any) -> None:
    """Written whole, then put in place: a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def default_project_info(project_id: Optional[str]) -> Dict[str, Any]:
    """Without the portal there are no projects: everything is the General workspace."""
    return {"id": project_id, "name": "General" if not project_id else project_id, "devices": [], "notes": [],
            "references": [], "summary": "", "private": False, "unshared": False}


def _limits_text(limits: Dict[str, Tuple[float, float]]) -> str:
    return ", ".join("%s [%s, %s]" % (p, num(lo), num(hi)) for p, (lo, hi) in sorted(limits.items())) or "none"


class _Either:
    """Approvals of one drive given at different times (a queue's start, then a card for items added since): a
    value either covers is approved, never one between them."""

    def __init__(self, *each: Any):
        self.each = each

    def covers(self, value: Any) -> bool:
        return any(a.covers(value) for a in self.each)


def _when(iso: Any) -> str:
    """An ISO time as lab_status says it: 19:57 today, 2026-12-21 19:57 another day; "" for none."""
    try:
        t = datetime.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return ""
    return t.strftime("%H:%M" if t.date() == datetime.now().date() else "%Y-%m-%d %H:%M")


def _plain(value: Any) -> str:
    """A value as a block shows it: 0.6, 2e-06, text as it is, a list as written."""
    if isinstance(value, float):
        return "%g" % value
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(_json_safe(value), ensure_ascii=False)
    return str(value)


def _json_safe(value: Any) -> Any:
    """A value as JSON carries it, so a page's poll never fails on one: text for what JSON has no word for (a date
    YAML read), None for a number that isn't finite (a script's 1e999)."""
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _granted(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    """A queue's approvals with a later card's added: both hold, drive by drive."""
    out = dict(old)
    for key, allowed in new.items():
        out[key] = _Either(out[key], allowed) if key in out else allowed
    return out


def _restorable(value: Any) -> bool:
    """A value from a snapshot that can be compared and set again: not a reading that failed ("ERROR: ..."), not a
    trace, not unknown."""
    if value is None or isinstance(value, (list, dict)):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    return not (isinstance(value, str) and value.startswith("ERROR"))


def _same_value(spec: Optional[ParamSpec], a: Any, b: Any) -> bool:
    """Two values of a setting or reading the same, as far as it matters: numbers within the card's tolerance and
    rounding; a switch or a choice however it is written."""
    if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (a, b)):
        return math.isclose(a, b, rel_tol=1e-6, abs_tol=max(spec.tol if spec is not None else 0.0, 1e-12))
    if spec is not None and spec.type in ("bool", "enum"):
        try:
            return spec.coerce(a) == spec.coerce(b)
        except ValueError:
            pass
    return a == b


def tail_events(path: Path, n: int) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        block = min(size, 256 * 1024)
        f.seek(size - block)
        lines = f.read().decode("utf-8", "replace").splitlines()
    if block < size:
        lines = lines[1:]  # the first line may be cut
    out = []
    for line in lines[-n:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


DIGEST_RUNS = 5   # a sample's runs the digest cites, its latest; the rest counted
NUMBERS_ROWS = 2000   # a cited run's points a notebook entry's numbers are checked against, row by row, up to this
# what the digest says bore on safety and approvals: auto mode, refusals, stops, hands on, Bring to safe, alarms,
# protection; and a command refused (an interlock, a limit) or declined, which is a "command" like any other
DIGEST_SAFETY = {"approval_mode", "run_refused", "run_declined", "stop", "hands_on", "hands_off", "bring_to_safe",
                 "alarm", "trip", "protection", "mount", "unmount", "incident", "idle_off", "queue_declined"}
DIGEST_COMMANDS = ("refused", "declined")
DIGEST_LINES = 12      # the safety events the digest shows, the latest; the rest counted
DIGEST_VITAL = 40      # trips, alarms, refusals, stops: the digest shows every one up to this, then the first and last
# the safety events the digest never cuts for routine ones: what tripped, alarmed or was refused, a stop, hands on or
# off, auto mode switched, Bring to safe, an incident (Sam's first trip of the day was cut: round 4)
DIGEST_VITAL_TYPES = {"trip", "alarm", "run_refused", "stop", "hands_on", "hands_off", "approval_mode",
                      "bring_to_safe", "incident"}


def digest_vital(e: Dict[str, Any]) -> bool:
    """A safety event the digest lists every one of (DIGEST_VITAL_TYPES), a command the gate refused too."""
    return e.get("type") in DIGEST_VITAL_TYPES or (e.get("type") == "command" and e.get("action") == "refused")
DIGEST_APPROVALS = 8   # and the approvals beside them, the latest, in a window of their own (an alarm stays shown)
DIGEST_WIDTH = 220     # characters of each line, cut at a word


def digest_approval(e: Dict[str, Any]) -> bool:
    """An approval the digest lists with the safety events: a person's or auto mode's yes to a run, a script, the queue
    or a change of a drive (who approved which drive away from safe), never Kelvin's own yes to what drives nothing.
    Adeyemi's week listed every decline and none of the approvals, a student's output on at 1.5 V among them."""
    if e.get("type") != "ask" or e.get("answer") not in ("approved", "auto-approved"):
        return False
    if str(e.get("note") or "").startswith("drives nothing"):
        return False
    title = str(e.get("request") or "").split("\n", 1)[0]
    return title.startswith(("Run plan ", "Run script ", "Run the queue")) or DRIVE_CHANGE in title or \
        "raw command" in title or bool(card_drives(e.get("request")))


def at_word(text: str, most: int) -> str:
    """The text cut to at most `most` characters at a word, with "…" (the digest once cut "the mounted d")."""
    if len(text) <= most:
        return text
    head = text[:max(1, most - 1)]
    cut = head.rfind(" ") if text[len(head)] != " " else len(head)   # a word that ends there stays whole
    return (head[:cut] if cut > 0 else head).rstrip(" ,;:") + "…"


def _what_ran(e: Dict[str, Any]) -> str:
    """A run event's plan or script: a script's names its file (and before Kelvin said so, ends in .py)."""
    return "script" if e.get("script") or str(e.get("plan") or "").endswith((".py", ".ipynb")) else "plan"


def _queue_words(e: Dict[str, Any]) -> str:
    """A queue event in words: what was added, started, declined or ended, by its name and place."""
    kind, name = str(e.get("type")), e.get("name")
    named = " %s" % name if name else ""
    if kind == "queue_add":
        return "added%s to the queue%s%s" % (named, " as #%s" % e["position"] if e.get("position") else "",
                                             ", pausing after it" if e.get("then_pause") else "")
    if kind == "queue_start":
        n = e.get("items") or 0
        return "started the queue: %d item%s%s" % (n, "" if n == 1 else "s", ", ~%s" % _dur(float(e["expected_s"]))
                                                  if e.get("expected_s") else "")
    if kind == "queue_end":
        return "the queue ended (%s): %s done" % (e.get("reason") or e.get("state") or "?", e.get("done") or 0)
    if kind == "queue_declined":
        return "the queue did not start: its approval was declined"
    if kind == "queue_approved":
        n = e.get("items") or 0
        return "the queue's approval covered %d item%s" % (n, "" if n == 1 else "s")
    if kind == "queue_paused":
        return "the queue paused: %s" % (e.get("reason") or "?")
    if kind == "queue_pause":
        return "the queue pauses after the item that is running"
    if kind == "queue_pause_taken_back":
        return "the queue's pause was taken back"
    if kind == "queue_clear":
        return "removed %s finished item(s) from the queue" % e.get("removed")
    if kind == "queue_rename":
        return "named the queue %s" % name
    if kind == "queue_on_error":
        return "on an error the queue now %s" % e.get("value")
    if kind == "queue_ladder":
        return "added %s queue items, one per value of %s" % (e.get("items"), e.get("key"))
    if kind == "queue_duplicate":
        return "duplicated%s in the queue%s" % (named, " as #%s" % e["position"] if e.get("position") else "")
    done = {"queue_skip": "skipped%s in the queue", "queue_edit": "changed%s in the queue",
            "queue_move": "moved%s in the queue", "queue_remove": "took%s out of the queue",
            "queue_again": "put%s back in the queue's line"}.get(kind)
    if done:
        return done % (named or " an item")
    verb = kind[len("queue_"):].replace("_", " ")
    return "queue: %s%s" % (verb, named)


def _listed(values: Any, most: int = 6) -> str:
    """A few of a record's values in a line: "a, b, c and 2 more"."""
    shown = [str(v) for v in (values if isinstance(values, (list, tuple)) else [values]) if v not in (None, "")]
    return ", ".join(shown[:most]) + (" and %d more" % (len(shown) - most) if len(shown) > most else "")


def _named(e: Dict[str, Any], *keys: str) -> str:
    """The first of these fields an event has, as words ("" for none)."""
    return next((str(e[k]) for k in keys if e.get(k) not in (None, "", [])), "")


# what each kind of the lab's record says in Activity that has no words of its own in event_line: never its raw kind
# ("a person (portal): limits", "Kelvin's AI: instrument added" once read so, Jordan, F030). Each kind Kelvin writes
# has its words (tests/test_r4_portal.py reads the source for them)
EVENT_WORDS: Dict[str, Callable[[Dict[str, Any]], str]] = {
    "account_removed": lambda e: "took the account %s off this computer" % (e.get("user") or "?"),
    "alarm_actions": lambda e: "after the alarm: %s" % (_listed(e.get("actions")) or "nothing done"),
    "approval_escalated": lambda e: "nobody answered at this computer, so it went to people away from it: %s" % (
        e.get("request") or "a request"),
    "board_run": lambda e: "ran code on the board %s%s" % (e.get("board"), " (notebook %s)" % e["notebook"]
                                                          if e.get("notebook") else ""),
    "bus_cleared": lambda e: "cleared the bus %s: %s" % (e.get("bus"), "; ".join(e.get("results") or []) or "done"),
    "calibration": lambda e: "recorded the calibration of %s%s" % (e.get("instrument"), ", due %s" % e["due"]
                                                                   if e.get("due") else ""),
    "card_offered": lambda e: "opened the card %s%s in %s" % (
        e.get("card"), " for %s" % e["instrument"] if e.get("instrument") else "", e.get("where") or "a browser"),
    "card_try": lambda e: "tried the card %s at %s" % (e.get("card"), e.get("address")),
    "config_history": lambda e: "the lab config's history could not be kept: %s" % e.get("problem"),
    # a folder by its name, never its path: the lines go to phones through the Kelvin hub too
    "data_folder": lambda e: "moved the data to the folder %s" % Path(str(e["moved_to"])).name if e.get("moved_to")
    else "changed the data folder (it was %s)" % Path(str(e.get("previous") or "another")).name,
    "eln_export": lambda e: "wrote the notebook export %s (%s runs)" % (e.get("name"), e.get("runs")),
    "environment_removed": lambda e: "removed the Python environment %s" % e.get("env"),
    "experiment": lambda e: "%s the experiment %s%s" % (e.get("change") or "changed", _named(e, "name", "vi", "draft"),
                                                       " v%s" % e["version"] if e.get("version") else ""),
    "export_failed": lambda e: "could not export run %s: %s" % (e.get("run"), e.get("error")),
    "figure": lambda e: "drew a figure%s: %s" % (" of " + _listed(e.get("runs")) if e.get("runs") else "",
                                                 _listed(e.get("files")) or e.get("figure")),
    "file_saved": lambda e: "saved the file %s" % Path(str(e.get("path") or "?")).name,
    "fit_accepted": lambda e: "accepted the %s fit of run %s" % (e.get("model"), e.get("run")),
    "fit_kept": lambda e: "kept a %s fit of run %s" % (e.get("model"), e.get("run")),
    "incident_dismissed": lambda e: "dismissed the card of what the last stop or restart left",
    "inspect_serial": lambda e: "asked who is on the serial port %s" % e.get("port"),
    "install_failed": lambda e: "could not install %s in %s: %s" % (_listed(e.get("packages")) or "files",
                                                                   e.get("env"), e.get("error")),
    "installed": lambda e: "installed %s in %s" % (_listed(e.get("packages")) or _listed(e.get("files")) or "files",
                                                   e.get("env")),
    "instrument_added": lambda e: "added %s to the lab (%s at %s)" % (e.get("instrument"), e.get("card"),
                                                                     e.get("address")),
    "instrument_changed": lambda e: "changed %s: %s" % (e.get("instrument"), _listed(e.get("changes")) or "its entry"),
    "instrument_connected": lambda e: "connected %s again%s" % (e.get("instrument"), ", its card read anew"
                                                                if e.get("reloaded") else ""),
    "instrument_renamed": lambda e: "renamed %s to %s" % (e.get("was"), e.get("instrument")),
    "lab_connected": lambda e: "connected the lab %s%s" % (e.get("lab"), " (not connected: %s)" % _listed(
        e["not_connected"]) if e.get("not_connected") else ""),
    "lab_reviewed": lambda e: "reviewed the limits of %s" % (_listed(e.get("instruments")) or "the lab"),
    "limits": lambda e: "changed the limits of %s%s" % (e.get("instrument"), ", reviewed" if e.get("reviewed") else ""),
    "live": lambda e: "set the live input %s of %s to %s (was %s)" % (e.get("name"), e.get("plan"), e.get("value"),
                                                                      e.get("before")),
    "manual_kept": lambda e: "kept a manual%s: %s" % (" for %s" % e["instrument"] if e.get("instrument") else "",
                                                     Path(str(e.get("file") or "?")).name),
    "mount": lambda e: "mounted a sample",          # its name only where the reader may see it (sample=True)
    "unmount": lambda e: "took the sample out",
    "protection": lambda e: "changed the protection of the mounted sample",
    "owner_pin": lambda e: "%s the lab owner's PIN" % ("set" if e.get("change") == "set" else "removed"),
    "picam_locks_closed": lambda e: "closed what %s held of the camera" % (e.get("program") or "a program"),
    "reconnect_failed": lambda e: "could not connect %s again: %s" % (e.get("instrument"), e.get("error")),
    "report_failed": lambda e: "could not make the report of %s: %s" % (
        "run %s" % e["run"] if e.get("run") else "%s runs" % e.get("runs"), e.get("error")),
    "retry": lambda e: "run %s read point %s again (try %s): %s" % (e.get("run"), e.get("point"), e.get("attempt"),
                                                                   e.get("error")),
    "run_imported": lambda e: "imported data as run %s (%s files)" % (e.get("run"), e.get("files")),
    "run_not_kept": lambda e: "could not bring run %s's record up to date: %s" % (e.get("run"), e.get("error")),
    "run_python": lambda e: "ran Python on %s run%s (%s, %s s)" % (
        len(e.get("runs") or []), "" if len(e.get("runs") or []) == 1 else "s", e.get("status"), e.get("seconds")),
    "runs_kept": lambda e: "brought the runs' records up to date: %s" % ", ".join(
        "%s %s" % (e[k], k) for k in ("interrupted", "upgraded", "sealed", "failed") if e.get(k)),
    "sequence_saved": lambda e: "%s the pulse sequence %s" % ("replaced" if e.get("replaced") else "saved",
                                                              e.get("name")),
    "signed_in": lambda e: "%s signed in" % (e.get("user") or "someone"),
    "signed_out": lambda e: "%s signed out" % (e.get("user") or "someone"),
    "skill_added": lambda e: "added the skill %s" % e.get("skill"),
    "sm_import": lambda e: "imported %s scans from Special Measure (the folder %s)" % (
        e.get("imported"), Path(str(e.get("folder") or "?")).name),
    "stale_errors": lambda e: "%s's error queue held earlier errors: %s" % (e.get("instrument"),
                                                                           _listed(e.get("errors"))),
    "switch_on_failed": lambda e: "could not connect %s: %s" % (e.get("instrument"), e.get("error")),
    "switch_off_failed": lambda e: "could not disconnect %s: %s" % (e.get("instrument"), e.get("error")),
    "technique": lambda e: "ran %s over %s values" % (e.get("target"), len(e.get("values") or [])),
    "web_search": lambda e: "searched the web: %s" % e.get("query"),
}


def event_line(e: Dict[str, Any], sample: bool = False) -> str:
    """An event in one line. sample: a mount's or a protection's names its sample (only where the reader may see the
    sample's project: LabRuntime.sample_event_line), else it says only "mount"."""
    t = str(e.get("wall", ""))[11:19]
    kind = e.get("type")
    if kind in ("command", "trip"):
        text = e.get("message", "")
    elif kind == "ask":   # a run's card by its title (Run plan x: 41 points, ~20.8 min), a drive change by its
        title, item = card_said(e.get("request"))   # change, another by its title and what it asked (gate.card_said)
        if DRIVE_CHANGE in title and item:   # "Undo: " stays
            what = title[:title.index(DRIVE_CHANGE)] + item
        else:
            what = "%s %s" % (title, item) if item else title
        return "%s %s (%s): %s" % (t, answer_said(e), asked_by(e), what)
    elif kind == "answer":
        from .approval import who_text
        text = "%s %s: %s" % (who_text({"account": e.get("account"), "channel": e.get("channel"),
                                        "device": e.get("device"), "vouched": e.get("vouched")}),
                              e.get("answer"), e.get("request"))
        return "%s %s" % (t, text)
    elif kind == "config_version":   # the lab's config history (configversions.py)
        text = "%s #%s%s: %s" % (e.get("title"), e.get("version"), " (rollback to #%s)" % e["rollback"]
                                 if e.get("rollback") else "", "; ".join(e.get("changes") or []) or "changed")
    elif kind == "lab_roles":
        text = "lab roles: %s" % (", ".join("%s %s" % kv for kv in sorted((e.get("roles") or {}).items()))
                                  or "none (everyone equal)")
    elif kind == "run_start":   # a script's and an untimed ramp's points are unknown: 0 or none
        text = "run %s started%s" % (e.get("run"), ", %s points" % e["points"] if e.get("points") else "")
    elif kind == "run_end":
        text = "run %s %s, %s points" % (e.get("run"), e.get("status"), e.get("points"))
    elif kind == "run_refused":   # its by asked for it: "agent: plan x refused" read as the AI refusing (Adeyemi)
        return "%s %s %s refused%s: %s" % (t, _what_ran(e), e.get("plan"), " (%s)" % asked_by(e) if e.get("by")
                                           else "", e.get("reason"))
    elif kind == "run_declined":   # a script's, by its name (a queue report called iv_gate.py a plan: Alex)
        return "%s %s %s declined%s" % (t, _what_ran(e), e.get("plan"), " (%s)" % asked_by(e) if e.get("by") else "")
    elif kind == "preflight":
        text = "preflight ok" if e.get("ok") else "preflight FAILED: " + "; ".join(
            r for r in e.get("results", []) if "FAIL" in r)
    elif kind == "safe_state":  # older logs
        text = "SAFE STATE: " + ("; ".join(e.get("results") or []) or "all drives already safe")
    elif kind == "stop":
        text = "stopped the current ramp or plan" + (
            "; declined %d open request(s)" % e["declined"] if e.get("declined") else "") + (
            " (asked: %s)" % e["note"] if e.get("note") else "")
    elif kind == "incident":
        text = "after a restart: %s" % "; ".join(
            "%s %s" % (k, ", ".join(map(str, v)) if isinstance(v, list) else v) for k, v in e.items()
            if k in ("outputs", "runs", "queue", "alarms", "safe"))
    elif kind == "cut_short":
        text = "after a restart: cut short %s" % (e.get("run") or "the queue's %s" % e.get("item"))
    elif kind == "left_on":
        text = "after the stop: %s" % ("still on: " + ", ".join(e["left"]) if e.get("left") else "nothing left on")
    elif kind == "bring_to_safe":
        text = "Bring to safe: %s" % "; ".join(e.get("steps") or [])
    elif kind == "incident_safe":   # the restart card's button, as people pressed it
        text = "Bring the outputs to safe, after the restart: %s" % "; ".join(e.get("steps") or [])
    elif kind == "idle_off":
        text = "left on for %s with nothing happening, put to safe: %s" % (e.get("idle"),
                                                                          "; ".join(e.get("steps") or []))
    elif kind == "idle_on":
        text = "still on after %s with nothing happening (left as they are): %s" % (
            e.get("idle"), ", ".join(e.get("still") or []))
    elif kind == "call_cancelled":
        text = "%s %s%s%s" % ("a person's Stop in a chat ended" if str(e.get("by") or "").startswith("a person")
                              else "the client cancelled", e.get("tool"),
                              "; its work stopped" if e.get("stopped") else "",
                              "; declined what it asked for" if e.get("declined") else "")
    elif kind == "alarm":
        text = "ALARM: %s%s" % (e.get("text"), " -> " + "; ".join(e["actions"]) if e.get("actions") else "")
    elif kind == "alarm_cleared":
        text = "cleared: %s" % e.get("text")
    elif kind == "alarm_again":
        text = "ALARM again (%s times): %s" % (e.get("count"), e.get("text"))
    elif kind == "alarm_ack":
        from .approval import who_text
        text = "%s said Got it to the alarm: %s" % (who_text({"account": e.get("account"), "channel": e.get("channel"),
                                                              "device": e.get("device")}), e.get("text"))
    elif kind == "watch":
        text = "%s watch %s: %s" % (e.get("change"), e.get("watch"), e.get("rule"))
    elif kind == "review":
        text = "second opinion on %s: %s" % (e.get("plan"), e.get("verdict"))
    elif kind == "card":
        text = "card %s saved (%s)" % (e.get("card"), e.get("status"))
    elif kind == "library":   # the person's library of scans and scripts (scanlibrary.py)
        text = "library: %s %s%s" % (e.get("change"), e.get("name"), " (%s)" % e["path"] if e.get("path") else "")
    elif kind == "report":
        text = "report %s (%s run%s)" % (e.get("name"), e.get("runs"), "" if e.get("runs") == 1 else "s")
    elif kind == "chain":
        text = "measurement chain of %s %s" % (e.get("device") or "the setup", "removed" if e.get("removed")
                                               else "recorded")
    elif kind == "hands_on":
        text = "Hands on the sample: %s" % "; ".join(e.get("steps") or [])
    elif kind == "hands_off":
        text = "Hands on the sample unlocked"
    elif kind == "hands_restore":
        text = "kept at safe after Hands on the sample: %s" % ", ".join(e.get("kept") or [])
    elif kind in ("mount", "unmount", "protection") and sample:   # which sample, and what protects it
        text = "%s %s%s%s" % ({"mount": "mounted", "unmount": "took out", "protection": "changed the protection "
                                                                                       "of"}[kind],
                              e.get("device") or "a sample", " (%s)" % e["project"] if e.get("project") else "",
                              ": " + ("; ".join(e["protection"]) if e.get("protection") else "none")
                              if kind != "unmount" else "")
    elif kind == "lab_memory":
        from ..labmemory import who
        tied = "; " + ", ".join(e["instruments"]) if e.get("instruments") else ""
        return "%s %s %s a note in the lab's memory (%s%s): %s" % (
            t, who(e.get("by"), e.get("account")), e.get("change"), e.get("kind") or "?", tied, e.get("text") or "")
    elif kind == "lab_changed":
        text = "now controlling %s (%s)" % (e.get("lab"), ", ".join(e.get("instruments") or []))
    elif kind == "instrument_switched":
        text = "%s %s" % (e.get("instrument"), "connected to Kelvin" if e.get("on") else
                          "disconnected from Kelvin: Kelvin sends it nothing")
    elif kind == "instrument_removed":
        text = "took %s (%s at %s) out of the lab" % (e.get("instrument"), e.get("card"), e.get("address"))
    elif kind == "backup":
        text = "backed up the records into %s (%s files copied%s)" % (
            e.get("folder"), e.get("copied"), ", %d problems" % len(e["problems"]) if e.get("problems") else "")
    elif kind == "export" and e.get("run"):   # export_run: one run's files
        text = "exported %s: %s" % (e.get("run"), ", ".join(e.get("files") or []) or "no file")
    elif kind == "export":
        text = "wrote %s (%s runs)" % (Path(str(e.get("path") or "")).name, e.get("runs"))
    elif kind == "entry":
        text = "%s notebook entry %s v%s: %s" % ("amended" if e.get("amends") else "kept", e.get("entry"),
                                                e.get("version"), e.get("title"))
    elif kind == "entry_signed":
        text = "%s entry %s v%s" % ("witnessed" if e.get("role") == "witness" else "signed", e.get("entry"),
                                    e.get("version"))
    elif kind == "procedure":
        text = "kept procedure %s v%s (%s steps)" % (e.get("procedure"), e.get("version"), e.get("steps"))
    elif kind == "procedure_step":
        text = "%s v%s, step %s: run %s %s%s" % (e.get("procedure"), e.get("version"), e.get("step"), e.get("run"),
                                                e.get("status"), ", check %s" % e["check"] if e.get("check") else "")
    elif kind == "sample_picture":
        text = "kept a picture of %s%s" % (e.get("sample"), ": " + e["caption"] if e.get("caption") else "")
    elif kind == "sample":
        text = "%s sample %s%s" % ("kept" if e.get("new") else "changed", e.get("sample"),
                                   ": " + ", ".join("%s %s" % kv for kv in (e.get("changed") or {}).items())
                                   if e.get("changed") else "")
    elif kind == "step":
        text = "%s%s%s: %s%s" % (e.get("kind") or "step", " on %s" % e["device_name"] if e.get("device_name") else "",
                                 " by %s" % e["who"] if e.get("who") else "", e.get("text"),
                                 " (done %s)" % str(e["at"])[11:16] if e.get("at") else "")
    elif kind == "annotation":
        text = "note on run %s: %s%s%s" % (e.get("run"), "[%s] " % e["flag"] if e.get("flag") else "",
                                          "".join("#%s " % t for t in e.get("tags") or []), e.get("text") or "")
    elif kind == "run_sealed":
        text = "sealed run %s%s (SHA-256 %s…)" % (e.get("run"), " late, as kept before seals" if e.get("late") else "",
                                                  str(e.get("sha256") or "")[:12])
    elif kind in ("shell_opened", "shell_closed"):   # a person's own shell in the Terminal (web/shells.py)
        from .approval import who_text
        who = who_text({"account": e.get("account"), "channel": "portal"})
        if kind == "shell_opened":
            return "%s %s opened a shell in the Terminal (%s, in %s)%s" % (
                t, who, e.get("program"), e.get("folder"), "" if e.get("kind") != "pipe" else ", without a terminal")
        took = float(e.get("seconds") or 0)
        return "%s the shell %s opened in the Terminal at %s (%s) closed after %s: %s%s" % (
            t, who, str(e.get("opened") or "")[11:16], e.get("program"),
            "%d min" % round(took / 60) if took >= 90 else "%d s" % took, e.get("why"),
            " with code %s" % e["exit"] if e.get("why") == "it exited" and e.get("exit") not in (None, 0) else "")
    elif kind == "computer_task":
        text = "operating the computer: %s" % e.get("task")
    elif kind == "computer":
        text = "screen: %s" % e.get("action")
    elif kind == "computer_task_end":
        text = "done operating the computer (%s steps)" % e.get("steps")
    elif kind == "approval_mode":
        text = "approvals: " + ("auto mode on (low-risk changes run without asking)" if e.get("mode") == "auto"
                                else "ask before every drive increase")
    elif kind == "network_search":
        text = "looked for %s on the network%s: %s" % (
            "MAC %s" % e["mac"] if e.get("mac") else "instruments", " (%s)" % ", ".join(e["networks"])
            if e.get("networks") else "",
            "found " + ", ".join(e["found"]) if e.get("found") else
            "%d address(es) answered" % len(e["answered"]) if e.get("answered") else "nothing answered")
    elif str(kind).startswith("queue_"):   # "a person (portal): queue_add" was the Activity's line (Jordan, F030)
        text = _queue_words(e)
    elif kind in EVENT_WORDS:
        text = EVENT_WORDS[str(kind)](e)
    else:   # a kind from a later Kelvin, with no words here: its name as words, never as a key
        text = str(kind or "event").replace("_", " ")
    by = e.get("by")
    return "%s %s%s" % (t, actor_text(by) + ": " if by and kind != "command" else "", text)


def trace_summary(spec: ParamSpec, values: List[float], xs: Optional[Sequence[float]] = None, x_unit: str = "") -> str:
    """A trace's length and its extremes, each where it is: at its x (a frequency, to the step between points) when
    xs are known, and its point's number (Priya's S21 'min -41.53 dB at #1852' said no frequency)."""
    if not values:
        return "empty trace"
    lo = min(range(len(values)), key=values.__getitem__)
    hi = max(range(len(values)), key=values.__getitem__)
    u = " " + spec.unit if spec.unit else ""

    def at(i: int) -> str:
        if not xs or len(xs) != len(values) or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in
                                                       (xs[0], xs[-1], xs[i])):
            return "#%d" % i
        from ..cards import si_parts
        _, factor, shown = si_parts(float(xs[i]), x_unit)
        step = abs(float(xs[-1]) - float(xs[0])) / max(1, len(xs) - 1) / factor
        places = min(12, max(0, -int(math.floor(math.log10(step))))) if step > 0 else 4
        return "%s %s (#%d)" % ("%.*f" % (places, float(xs[i]) / factor), shown, i) if shown else \
            "%s (#%d)" % ("%.*f" % (places, float(xs[i]) / factor), i)
    return "%d points; min %s%s at %s; max %s%s at %s" % (len(values), num(values[lo]), u, at(lo), num(values[hi]), u,
                                                          at(hi))


def _names_a_secret(address: str) -> Optional[str]:
    """The environment variable an address would send its value of (a web instrument's ?auth_env=NAME: its bearer
    token), or None. Only a person writes one, in the lab config: the model's try_card once sent any variable's value
    (an API key) to any web address it named, and nobody was asked."""
    import urllib.parse
    try:
        q = urllib.parse.parse_qsl(urllib.parse.urlparse(address.strip()).query)
    except ValueError:
        return None
    return next((v or k for k, v in q if k.lower() == "auth_env" or k.lower().endswith("_env") and k.lower() != "env"),
                None)


def _an_address(text: str) -> bool:
    """Whether what was given as an instrument is an address Kelvin can open rather than a name: a VISA resource
    (GPIB0::12::INSTR, ASRL11::INSTR), one of Kelvin's (serial://COM3, zmq://..., lib://...), or a serial port as this
    computer names it: COM11 on Windows, /dev/ttyUSB0 on Linux, /dev/cu.usbserial-1410 on a Mac. try_card took only the
    first two for addresses, and refused a laser's COM11 as neither in the lab nor scanned (field report 2026-11-17)."""
    t = (text or "").strip()
    return bool(t) and ("::" in t or "://" in t or re.match(r"^(?:\\\\\.\\)?COM\d+:?$", t, re.I) is not None
                        or re.match(r"^/dev/(?:tty|cu)[\w.:/-]*$", t) is not None)


def _runs_a_program(address: str) -> bool:
    """A lib:// address that names a Python (python=), a folder of files anywhere (path=), or neither, runs a
    program a person chose: only a person approves one, never Kelvin itself nor auto mode, in Lab setup or on the
    chat's card that names the program (_program_items); Kelvin uses it once it is in the lab. One that names an
    environment Kelvin installed with a person's approval (env=, envs.py), or the folder a maker's installer put its
    library in (path= in Program Files, /Applications or /opt), Kelvin may try and add itself."""
    import urllib.parse
    if not address.strip().lower().startswith("lib://"):
        return False
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(address.strip()).query))
    if q.get("python"):
        return True
    if q.get("path"):
        return not _installed_by_a_maker(q["path"])
    return not q.get("env")


# a Python interpreter's own file name: python.exe, pythonw.exe, python3.11.exe, python3
_A_PYTHON = re.compile(r"^pythonw?(\d+(\.\d+)?)?(\.exe)?$", re.I)


def _program_problem(address: str) -> Optional[str]:
    """Why a lib:// address that runs a program can't be put to a person at all, in words; None when it can: python=
    names no Python interpreter that is on this computer (Kelvin's helper speaks to it line by line, and another
    program, a shell, would take those lines for commands), or path= no folder."""
    import urllib.parse
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(address.strip()).query))
    if q.get("python"):
        exe = Path(q["python"]).expanduser()
        if not _A_PYTHON.match(exe.name):
            return "python= names %s, which is not a Python interpreter (python.exe)" % exe.name
        if not exe.is_file():
            return "there is no %s on this computer" % exe
    if q.get("path") and not Path(q["path"]).expanduser().is_dir():
        return "there is no folder %s on this computer" % q["path"]
    return None


def _program_items(address: str, card: Any, joins: bool = False) -> List[str]:
    """What a person sees before Kelvin runs a program a lib:// address names (_runs_a_program): the program, the
    folder its code comes from, what the card loads and the functions it calls. A field report asked for this card in
    the chat (2026-11-17): only Lab setup could take such an address, and with the environments uv makes refused by
    Windows there was no other way to a library."""
    import urllib.parse
    from ..library import card_calls
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(address.strip()).query))
    lib = getattr(card, "library", None) or {}
    items = ["Program: %s, which Kelvin starts with its helper %s." % (
        q["python"] if q.get("python") else "Kelvin's own Python",
        "whenever the lab connects the instrument" if joins else "for the try")]
    if q.get("path"):
        items.append("Folder: %s. The maker's code is loaded from it: code saved there runs on this computer when the "
                     "instrument connects." % q["path"])
    loads = ["%s %s" % (k, json.dumps(lib[k])) for k in ("module", "object", "create", "create_args", "dll",
                                                         "assembly", "type", "setup", "com") if lib.get(k)]
    sets, gets = card_calls(card)
    steps = [str(s) for k in ("open", "close") for s in lib.get(k) or []]
    items.append("The card loads %s and calls only %s%s." % (
        ", ".join(loads) or "nothing it names", ", ".join(sorted(sets | gets)) or "no function",
        " (connecting and closing: %s)" % ", ".join(steps) if steps else ""))
    items.append("Only a person approves this: never Kelvin itself, nor auto mode.")
    return items


def writable_folder(path: Any) -> Path:
    """A folder a person chose for Kelvin's files (the data folder, a chat's folder): its full path, made if it is
    missing, checked that Kelvin can write there."""
    import os
    text = str(path or "").strip()
    new = Path(text).expanduser()
    if not text or not new.is_absolute():
        raise ValueError("give the folder's full path, such as D:\\Data\\Kelvin or /Users/me/Data/Kelvin")
    new = Path(os.path.abspath(new))
    try:
        new.mkdir(parents=True, exist_ok=True)
        probe = new / ".kelvin-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as e:
        raise ValueError("Kelvin cannot write to %s: %s" % (new, e.strerror or e))
    return new


def _writable(path: str) -> None:
    """A kept file's read-only mark cleared (a run.h5 and its seal have one: rundata._read_only)."""
    import os
    import stat
    try:
        os.chmod(path, os.stat(path).st_mode | stat.S_IWRITE)
    except OSError:
        pass


def _remove(path: Path) -> None:
    """A file or folder deleted, read-only marks and all; OSError when some of it can't be."""
    import os
    import shutil
    if not os.path.lexists(str(path)):
        return
    if path.is_dir() and not path.is_symlink():
        for root, dirs, files in os.walk(str(path)):
            for name in dirs + files:
                _writable(os.path.join(root, name))
        shutil.rmtree(str(path))
    else:
        _writable(str(path))
        os.unlink(str(path))


def _copy_differs(src: Path, copy: Path) -> Optional[str]:
    """Why a copy isn't whole (a file missing or of another size, a run's run.h5 that isn't what its seal says), or
    None."""
    import os
    if not src.is_dir():
        return None if copy.is_file() and copy.stat().st_size == src.stat().st_size else "the copy isn't whole"
    for root, _, files in os.walk(str(src)):
        for name in files:
            a = Path(root) / name
            b = copy / a.relative_to(src)
            if not b.is_file() or b.stat().st_size != a.stat().st_size:
                return "%s wasn't copied whole" % a.relative_to(src).as_posix()
    seal = rundata.sealed(src)
    if seal and (copy / rundata.RUN_FILE).exists() and rundata.sha256_file(copy / rundata.RUN_FILE) != seal:
        return "the copy of run.h5 isn't what its seal says"
    return None


def _restore(copy: Path, original: Path) -> None:
    """What a delete that stopped part-way took of the original, put back from its copy."""
    import os
    import shutil
    if not copy.is_dir():
        if not original.exists():
            shutil.copy2(str(copy), str(original))
        return
    for root, _, files in os.walk(str(copy)):
        for name in files:
            a = Path(root) / name
            b = original / a.relative_to(copy)
            if not b.exists():
                b.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(a), str(b))


def move_item(src: Path, dst: Path, staging: Path) -> Optional[str]:
    """A file or folder of the data folder moved to dst, which isn't there: renamed on one drive; across drives
    copied into staging (beside dst, so a copy half made is never taken for a run), checked (each file's size, a
    run's run.h5 against its seal), put in its place, then the original deleted, read-only marks cleared first. A
    kept run.h5 and its seal are read-only, so a plain move copied a run, failed to delete it, and left it in both
    places, the move ending there at every try (audit 0.3.52, R14). None when moved; else why not, and then the
    original is whole where it was and nothing is at dst."""
    import errno
    import os
    import shutil
    try:
        os.rename(str(src), str(dst))
        return None
    except OSError as e:
        if e.errno != errno.EXDEV:   # on one drive: nothing changed
            return "it couldn't be moved (%s), so it stays here" % (e.strerror or e)
    part = staging / dst.name
    try:
        staging.mkdir(parents=True, exist_ok=True)
        _remove(part)   # what an earlier try left
        if src.is_dir():
            shutil.copytree(str(src), str(part))
        else:
            shutil.copy2(str(src), str(part))
        why = _copy_differs(src, part)
        if why:
            raise OSError(why)
        os.rename(str(part), str(dst))
    except OSError as e:
        try:
            _remove(part)
        except OSError:
            pass
        return "it couldn't be copied there (%s), so it stays here" % (e.strerror or e)
    try:
        _remove(src)
    except OSError as e:   # part of it is in use (another program has a file open): made whole here again
        try:
            _restore(dst, src)
            _remove(dst)
        except OSError:
            pass
        return "it couldn't be deleted here (%s), so it stays here whole" % (e.strerror or e)
    return None


def _installed_by_a_maker(folder: str) -> bool:
    """A folder a maker's installer wrote: in Program Files (only an administrator writes there), /Applications or
    /opt."""
    import os
    roots = [os.environ.get(k) for k in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")]
    roots += ["/Applications", "/opt", "/Library/Frameworks"]
    try:
        path = Path(folder).resolve()
    except (OSError, ValueError):
        return False
    for r in roots:
        if r and Path(r).is_dir():
            root = Path(r).resolve()
            if path == root or root in path.parents:
                return path != root
    return False


class Underway(RuntimeError):
    """Work of a kind that goes one at a time was asked for while one is under way (OneAtATime): said in words."""


class KeptAlready(FileExistsError):
    """Keeping a draft under a name kept already, unasked: what the next version would be, and what changed."""

    def __init__(self, words: str, version: int, diff: List[str]):
        super().__init__(words)
        self.version, self.diff = version, diff


class OneAtATime:
    """Work of one kind (a LabVIEW folder read) on a thread kept for it alone, one at a time: it never takes one of
    the threads other work waits for (a Stop waited 9 s behind twelve LabVIEW folders being read), and while one
    goes on, another is refused at once (Underway, in words), never queued behind it."""

    def __init__(self, name: str, busy: str):
        self.name, self.busy = name, busy
        self.doing = ""   # what the work under way is, said to whoever asks for more meanwhile (else busy)
        self._lock = threading.Lock()
        self._pool: Optional[ThreadPoolExecutor] = None

    def submit(self, fn: Callable[..., Any], *args: Any, doing: str = "") -> "Future[Any]":
        """fn(*args) on its thread, with this thread's context (whose work it is). Underway while another goes on,
        in its own words (doing) when it gave some."""
        if not self._lock.acquire(blocking=False):
            raise Underway(self.doing or self.busy)
        self.doing = doing
        try:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=self.name)
            future = self._pool.submit(contextvars.copy_context().run, fn, *args)
        except BaseException:
            self._lock.release()
            raise
        future.add_done_callback(lambda _: self._lock.release())
        return future

    def run(self, fn: Callable[..., Any], *args: Any, doing: str = "") -> Any:
        """The same, waited for on this thread (an agent's tool call)."""
        return self.submit(fn, *args, doing=doing).result()


class ClientCall:
    """A tool call an MCP client made, while Kelvin works on it (agent/server.py). The client may cancel it or go away;
    then Kelvin does nothing more for it (LabRuntime.cancel_call)."""
    CANCELLED = "the client, which cancelled the call"   # who declined what it asked for

    def __init__(self, tool: str):
        self.tool = tool
        self.thread: Optional[int] = None   # the worker thread doing it, once it has started
        self.waiting = False                # waiting for the lab, which another call or a run has
        self.cancelled = False
        self.chat: Optional[str] = None     # the portal's chat that made it, if one did (a Stop there cancels it)


def _lookups_kept(fn: Callable[..., Any]) -> Callable[..., Any]:
    """One piece of work's looks for a module in the scripts folders, made once (scriptrun.lookups_kept): a queue's
    start looked nine times for one module, each a walk of the folders."""
    @functools.wraps(fn)
    def kept(self: Any, *args: Any, **kwargs: Any) -> Any:
        from .. import scriptrun
        with scriptrun.lookups_kept():
            return fn(self, *args, **kwargs)
    return kept


class _Latest:
    """A read of files a poll shows each time (the record's latest events), made on a thread of its own, one at a
    time, and waited for wait_s at most: past it, what was read last (default: none yet). A Lab panel's poll during a
    data folder's stall (a NAS rebooting, a VPN dropping) held one of the portal's threads, and the panel, for the
    whole stall. An error of the read just made is raised, as the read would have."""

    def __init__(self, name: str, read: Callable[[], Any], wait_s: float) -> None:
        self.name, self.read, self.wait_s = name, read, wait_s
        self._lock = threading.Lock()
        self._flight: Optional[threading.Thread] = None
        self._last: Optional[Tuple[Any]] = None
        self._error: Optional[BaseException] = None

    def __call__(self, default: Any = None) -> Any:
        with self._lock:
            flight = self._flight
            if flight is None or not flight.is_alive():
                flight = self._flight = threading.Thread(target=self._run, name=self.name, daemon=True)
                flight.start()
        flight.join(self.wait_s)
        if not flight.is_alive() and self._error is not None:
            raise self._error
        last = self._last
        return last[0] if last is not None else default

    def _run(self) -> None:
        try:
            value = self.read()
        except Exception as e:
            self._error = e
            return
        self._last, self._error = (value,), None


class _GaveUp(Exception):
    """Work Kelvin stopped waiting for (LabRuntime._aside): it ends at its next step."""


class LabBusy(RuntimeError):
    """A person's action (the Lab panel's switch, Scan, Save and connect, a card's Try) that needs the lab while other
    work has it for longer than the action waits (a run, the queue, an approval card, a ramp): nothing was done, and
    the words say what has the lab. The portal answers 409 with them. The review of 0.3.45 found such an action waiting
    out a whole run, then acting when it ended, hours after the person had pressed it."""


# whose a piece of work is: the project and chat it is filed under, and the marks that keep it unshared (an
# incognito chat, a chat that keeps unshared work's marks, the rules it ran under, a confidential or unpublished
# project)
WHOSE = ("project", "chat", "incognito", "unshared", "rules", "confidential", "unpublished")


class Viewer:
    """Who reads the lab's kept runs and records through Kelvin's tools, and so what of them it may see. Unshared
    work (a run of an unpublished, confidential or model-limited project, or one an incognito chat, or a chat that
    keeps such marks, started) is seen only from inside it: by the chat that started it, and by its project's chats,
    when their model is one its rules allow (allows). Everyone sees the rest. An agent over MCP is no chat, so it
    sees shared work only; so does a person's report or record made outside every chat."""

    def __init__(self, chat: Optional[str] = None, project: Optional[str] = None,
                 allows: Optional[Callable[[Dict[str, Any]], bool]] = None, whose: Optional[Dict[str, Any]] = None,
                 model: Optional[str] = None):
        self.chat = chat          # the chat asking (a second opinion or a Compare lane asks as its chat)
        self.project = project    # that chat's project
        self.allows = allows      # {rules: [rule sets], confidential} -> may its model see that work; None: never
        self.whose = whose        # the asking chat's own marks (WHOSE), kept with what it adds to the lab's records
        self.model = model        # the AI asking (provider:model), kept with what it does in the lab's record (ai)


# the viewer of this thread's work (LabRuntime.viewing), passed on to the threads and tasks it starts with their
# context; None: Kelvin itself and the person at the Kelvin computer, who see everything
_VIEWER: "contextvars.ContextVar[Optional[Viewer]]" = contextvars.ContextVar("kelvin_viewer", default=None)


UNSHARED_ITEM = "an item of unshared work"   # a queue item a viewer may not see, in what is said of it


def unshared_runs(n: int) -> str:
    return "%d run%s of unshared work (another project's or chat's)" % (n, "" if n == 1 else "s")


def not_shown(n: int) -> str:
    return "%s %s not shown here" % (unshared_runs(n), "is" if n == 1 else "are")


class _ReadingGate:
    """The safety gate, for checking a queue item beside the work that changes the lab (another chat adds it while
    a scan runs): what the check reads of an instrument (a source's fixed range) is read as any reading is, never
    from an instrument that work uses. A range it can't read now is left unknown, as the check does when an
    instrument doesn't answer: the queue's start checks it again, and the gate checks each change as it comes."""

    def __init__(self, rt: "LabRuntime"):
        self._rt = rt

    def __getattr__(self, name: str) -> Any:
        return getattr(self._rt.gate, name)

    def fixed_range(self, inst: Any, spec: ParamSpec) -> Optional[float]:
        """Read on a thread of its own, CHECK_READ_S at most: adding a scan to the queue once waited for an instrument
        that didn't answer (a wedged GPIB adapter) its call's whole limit. Past it, the range is left unknown."""
        out: Dict[str, Any] = {}

        def read() -> None:
            try:
                with self._rt._reading(inst.name) as why:
                    if why is not None:
                        raise RuntimeError(why)
                    out["value"] = self._rt.gate.fixed_range(inst, spec)
            except Exception as e:
                out["error"] = e
        reading = threading.Thread(target=read, name="kelvin-check-%s" % inst.name, daemon=True)
        reading.start()
        reading.join(CHECK_READ_S)
        if reading.is_alive():
            raise RuntimeError("%s's range can't be read now (it hasn't answered in %d s)" % (inst.name, CHECK_READ_S))
        if "error" in out:
            raise out["error"]
        return out.get("value")


SENDS_NOTHING = "the scan editor's check sends nothing to an instrument"


class _Data:
    """What a check may look at of an object of the lab (an instrument's connection: a pulse generator's limits, a
    twin's state): its data, never a method that could send something (AttributeError, as for one it hasn't)."""

    def __init__(self, obj: Any):
        self._obj = obj

    def __getattr__(self, name: str) -> Any:
        value = getattr(object.__getattribute__(self, "_obj"), name)
        if callable(value):
            raise AttributeError("%s: %s" % (name, SENDS_NOTHING))
        return value


class _SeenInstrument(_Data):
    """An instrument, for the scan editor's check: its card, limits, rates and guards as they are; a reading is the
    latest Kelvin has seen of it (_SeenGate.seen), never asked, and ValueError (not known) when Kelvin hasn't seen
    it; anything that would send it something (a set, an action, a command) is refused. Every helper a plan's check
    calls (a pulse generator's sequence, a ramp's rate, a source's range) gets this, never the instrument."""
    PURE = ("spec", "limits", "limits_source", "limits_where", "rate", "guards")   # its card's and the lab's, as set

    def __init__(self, gate: "_SeenGate", inst: Any):
        super().__init__(inst)
        self._gate = gate
        self.backend = _Data(inst.backend)

    def __getattr__(self, name: str) -> Any:
        if name in self.PURE:
            return getattr(self._obj, name)
        return super().__getattr__(name)

    def read(self, param: str) -> Any:
        self._obj.spec(param)   # KeyError for a parameter its card hasn't, as a reading says
        value = self._gate.seen(self._obj, param)
        if value is None:
            raise ValueError("%s.%s: not known (Kelvin hasn't read it yet)" % (self._obj.name, param))
        return value


class _SeenLab(_Data):
    """The lab, for the scan editor's check: its instruments as _SeenInstrument, so whatever the check asks of one is
    the latest Kelvin has seen of it, never asked of the instrument; nothing is sent to any (a lab's method that
    could, refused)."""

    def __init__(self, gate: "_SeenGate"):
        super().__init__(gate._rt.lab)
        self._gate = gate
        self.instruments = {name: _SeenInstrument(gate, inst) for name, inst in self._obj.instruments.items()}

    def __getattr__(self, name: str) -> Any:
        if name == "away":   # why an instrument isn't in use (switched off, not connected): nothing is sent
            return self._obj.away
        return super().__getattr__(name)

    def instrument(self, name: str) -> Any:
        self._obj.instrument(name)   # an unknown or switched-off one is refused as the lab refuses it
        return self.instruments[name]

    def resolve(self, key: str) -> Tuple[Any, ParamSpec]:
        inst, spec = self._obj.resolve(key)   # also by the lab's own name for a setting (names: Vg: smu.V)
        return self.instruments[inst.name], spec

    def read(self, instr: str, param: str) -> Any:
        return self.instrument(instr).read(param)


class _SeenGate(_ReadingGate):
    """The safety gate, for the scan editor's check and time (LabRuntime.scan_check): what its checks and the card's
    forecast need of an instrument (where a drive is now, a ramp's rate, a source's fixed range, an interlock's
    reading) is the latest Kelvin has seen of it, never asked now. A person edits a scan while another runs, and each
    change is checked; the queue checks it again with the lab as it is when it is added and when it starts."""

    def __init__(self, rt: "LabRuntime"):
        super().__init__(rt)
        self.lab = _SeenLab(self)

    def seen(self, inst: Any, param: str) -> Any:
        got = self._rt._kept(inst.name).get(param)
        if got is not None and got[0] is not None:
            return got[0]
        if param in inst._last:
            return inst._last[param]
        spec = inst.card.params.get(param)
        return spec.default if spec is not None and spec.get_cmd is None else None

    def _current(self, inst: Any, spec: ParamSpec) -> Any:
        return self.seen(inst, spec.name)

    def fixed_range(self, inst: Any, spec: ParamSpec) -> Optional[float]:
        if not spec.range_param or not spec.numeric:
            return None
        if spec.autorange_param:
            auto = self.seen(inst, spec.autorange_param)
            if auto is None or auto:
                return None
        rng = self.seen(inst, spec.range_param)
        return float(rng) if isinstance(rng, (int, float)) and not isinstance(rng, bool) and rng > 0 else None

    def _fixed_range_problem(self, inst: Any, spec: ParamSpec, target: Any,
                             rng: Optional[float] = None) -> Optional[str]:
        return SafetyGate._fixed_range_problem(self, inst, spec, target, rng)   # with the range seen, above

    def _away_problem(self, inst: Any, spec: ParamSpec, later: bool = False) -> Optional[str]:
        return SafetyGate._away_problem(self, inst, spec, later)   # its interlocks' readings as seen


class _CheckGate(_SeenGate):
    """The safety gate for check_script beside the work that has the lab (a run, the queue): the gate's own checks
    (plan_approval, the interlocks' and guards' checks) run with this gate as themselves, so what they read of an
    instrument (where a drive is now, an interlock's reading) is the latest Kelvin has seen of it (_SeenGate), never
    asked now, and nothing is sent to an instrument. A field report's 43-hour pressure log refused every check of a
    script for two days, though a check only reads the script and says what its run would ask."""

    def __getattr__(self, name: str) -> Any:
        gate = self._rt.gate
        try:
            raw = inspect.getattr_static(type(gate), name)
        except AttributeError:
            raw = None
        if inspect.isfunction(raw):   # the gate's own method, with this gate as self
            return types.MethodType(raw, self)
        return getattr(gate, name)   # its state (approvals standing, auto mode, the envelope), and the rest


class LabRuntime:
    def __init__(self, lab: Lab, approver: Approver, data_dir: Any, envelope: Optional[Envelope] = None):
        self.lab = lab
        self.approver = approver
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        frames.FOLDER = self.data_dir / "frames"   # camera frames read outside a run
        pulses.use_folder(self.data_dir / "sequences")   # the lab's written pulse sequences
        self.events_path = self.data_dir / "events.jsonl"
        self.user: Optional[str] = None             # the person signed in to the portal (accounts.py), if any
        self.shared_log: Optional[Path] = None      # the lab's instrument log, everyone's events; set by the app
        self.operating: Optional[str] = None        # Claude Code bridge: the task Claude is doing on the screen now
        # how long readings and steps take in this lab, as its runs measured them, for every estimate (timing.py):
        # kept with the lab's memory in Kelvin's own folder (the data folder in a script or a test)
        self.timing = Timing(lambda: (getattr(self, "lab_memory_dir", None) or self.data_dir) / "timing.json",
                             lambda: self.lab.config.name)
        lab.timing = self.timing
        self.gate = SafetyGate(lab, approver, self._new_log(lab.clock), envelope, operator="agent")
        self.gate.excitation_words = self._excitation_words   # the chain on record, said on an excitation's card
        self.engine = RunEngine(self.gate, self._store())
        self.engine.progress = self._on_progress
        self.lock = LabLock()   # one change at a time; each instrument's own lock for a reading (lablock.py)
        self.lock.stops = lambda: self.gate.stop_generation   # a wait for work beside the lab's ends at a Stop
        self.engine.files_only = self.lock.aside   # a run that only writes its files holds no instrument then
        # work on instruments a run or the queue doesn't use, beside it (_beside): one piece at a time, and which
        # thread does it, so what only work with the lab does (the protection's caps) waits for the lab
        self._beside_lock = threading.Lock()
        self._beside_local = threading.local()
        # the latest value of every reading Kelvin has seen: instrument -> parameter -> (value, when, how it came)
        self._readings: Dict[str, Dict[str, Tuple[Any, float, str]]] = {}
        self._readings_lock = threading.Lock()
        self._status_held: Dict[str, str] = {}   # the instruments the last look at the lab didn't read, and why
        self._attribution: Dict[str, Any] = {}   # see attribution
        self._attributed = threading.local()     # a thread's own (attributed)
        self._client = threading.local()   # the MCP client's call this thread works for (ClientCall), if any
        self._viewers: Dict[str, Viewer] = {}   # the portal chats' tool calls going on, by their tokens (viewer_of)
        self._viewers_lock = threading.Lock()
        self._holder: Optional["ClientCall"] = None   # the client's call that has the lab now, if one has
        self._script_cards: Optional[Tuple[Any, Any]] = None   # (the lab's cards folder as it was, the registry)
        self._busy: Optional[str] = None
        self._busy_whose: Optional[Dict[str, Any]] = None   # the marks of the unshared work busy names (_whose_now)
        self._status: Dict[str, Dict[str, Any]] = {}
        self._status_at = 0.0
        self._status_lock = threading.Lock()   # a look at part of the lab merges what it read into _status
        self._looked: Dict[str, float] = {}        # when the Lab panel last read each instrument
        self._settings_at: Dict[str, float] = {}   # and its settings
        # the readings under way, each instrument's (what is read, since when, how long its card lets it take): a
        # reading that waits for one says what it waits for (an analyzer's sweep is not an instrument that won't answer)
        self._reading_now: Dict[str, Tuple[str, float, float]] = {}
        # the chats' readings under way, each with what ends it: a Stop in that chat (stop_readings)
        self._readers: Dict[str, List[threading.Event]] = {}
        self._readers_lock = threading.Lock()
        self._ui_last: Dict[Any, Dict[str, Any]] = {}   # each viewer's Lab panel parts as they last worked out
        self._ui_failed: Dict[str, float] = {}   # when a part last failed to, said in the log
        self.live: Optional[Dict[str, Any]] = None   # the run in progress (or the last one), for live displays
        self._catalog: Optional["Catalog"] = None    # every run in the data folder (catalog.py); see .catalog
        self._library: Optional[Library] = None      # the person's scans and scripts (scanlibrary.py); see .library
        self._tidy_lock = threading.Lock()
        self._live_lock = threading.Lock()
        self.lab_info: Dict[str, Any] = {"kind": "file" if lab.instruments else "none",   # open_home_lab's, in the app
                                         "path": None, "error": None, "has_file": False}
        self.notifier = Notifier()
        self.literature = Literature()
        self.cards_dir: Optional[Path] = None   # the user's own cards (~/Kelvin/cards); set by the app
        self.home: Optional[Path] = None        # ~/Kelvin, where each instrument has its folder; set by the app
        self.collection: Any = None             # the instrument collection (collection.py) while it is switched on
        # the lab's scripts folders a person named (Settings, Set up), the only ones run_script runs from, and the
        # Python a person set for those scripts ("" = the best one found); the app keeps both in Settings, for everyone
        # on this computer
        self.scripts_folders: Callable[[], List[str]] = lambda: []
        self.scripts_python: Callable[[], str] = lambda: ""
        # how a person names one, as this Kelvin takes it: the app's Settings, or kelvin-mcp's --scripts (an agent over
        # MCP was sent to Settings, which it has none of: Alex, 2026-12-22)
        self.scripts_added = self.SCRIPTS_ADDED
        self.setup_status: Dict[str, Any] = {"state": "idle"}   # setting up connected instruments (autosetup.py)
        self.data_problem: Optional[str] = None   # why the chosen data folder is not in use, if it is not
        # the data folder a lab keeps its data in when nobody chose one (labfolders.py), given (lab, info); None
        # leaves the folder as it is. The app sets it where no person or account has a folder of their own
        self.lab_folder: Optional[Callable[[Lab, Dict[str, Any]], Optional[Path]]] = None
        self.scan_network = True                    # scans also look on the local network (a Settings switch)
        # the lab's LabVIEW folder read (Set up's survey and Keep, survey_labview): one at a time, on its own thread
        self.labview_reads = OneAtATime("kelvin-labview", "Kelvin is reading a LabVIEW folder already: try again once "
                                                          "that is done.")
        # the lab's Special Measure rack, by which add_instrument names an instrument and proposes its limits: the
        # last read (survey_specialmeasure, Set up's), with the setup chosen; and the racks in the scripts folders
        self.sm_read: Optional[Tuple[Any, Optional[str]]] = None
        self._sm_racks: Dict[str, Tuple[float, Any]] = {}   # folder -> (when read, specialmeasure.Found or None)
        self.last_survey: Optional[Dict[str, Any]] = None   # what the last scan looked through, and why (survey.py)
        self.last_found: List[str] = []                     # the addresses it found: where Kelvin may try a card
        self.found_info: Dict[str, Dict[str, Any]] = {}     # what it learnt of each, by VISA resource: identity, card
        # the app's model writing a card from the maker's manual (autocard.make_card); None outside the Kelvin app
        self.card_writer: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None
        # the lab's experiments, translated from its VIs, every version kept (expstore.py), and what LabVIEW calls
        # become in them (vimap.py): in Kelvin's own folder, everyone's; the app and kelvin-mcp set them beside home
        from .. import expstore
        self.experiments = expstore.Store(Path(data_dir) / "experiments")
        self.labview_map = Path(data_dir) / "labview-map.yaml"
        # the Kelvin app's model for translating a VI ("translate") and for its second opinion ("review"), as the
        # asking chat's project's rules allow: an Ask, or ValueError with why not; None outside the Kelvin app
        self.vi_model: Optional[Callable[[str, Dict[str, Any]], Callable[[str, str], Tuple[str, str]]]] = None
        self._queue_covered: Dict[str, int] = {}   # queue item -> the experiment's version its approval covered
        # queue item -> what a person approved of that script at the queue's start, for that queue run only: its files'
        # sha256, its drives' ranges, who (_script_preapproval); used once, as it starts (_queue_cover)
        self._queue_scripts: Dict[str, Dict[str, Any]] = {}
        self.manuals_found: Dict[str, Dict[str, Any]] = {}  # by VISA resource: the manual found while writing a card
        self.fetch_url: Optional[Callable[[str], bytes]] = None   # read_web_page and save_manual (profiles.http_get)
        # the app's part when Kelvin changes the lab itself ("added" an instrument, "switched" one on): keep it in
        # Settings and give a new instrument its folder, settings and manual
        self.lab_changed: Callable[[str], None] = lambda what: None
        self.switched_off_for: Optional[Callable[[str], Iterable[str]]] = None   # who a person switched off, per lab
        self.queue = ScanQueue(self.data_dir / "queue.json")   # scans lined up to run one after another
        self.home_board: Any = None   # the person's Home (homeboard.py), in the portal; its tools say so without it
        self.auto_report = "both"   # after each run (in its folder) and each queue (in reports/): both, pdf, pptx, off
        self.mounted: Dict[str, Any] = self._load_mounted()   # the sample in the setup now (project, device, since)
        # a sample another person left in the setup (Kelvin's own folder keeps it for everyone): its protection holds
        # while it is there, whoever is signed in (sample_held); the runs are filed as this person's own
        self.setup_other: Dict[str, Any] = {}
        # a person's hands on the sample (who, since): every drive held at safe; the app keeps it across restarts
        self.hands: Optional[Dict[str, Any]] = None
        self.restore_offer: List[List[Any]] = []   # [key, before, at safe] the last Hands on set to safe, offered back
        self.restore_said: Dict[str, str] = {}     # why one of them is still offered after a Set them back
        self._restoring = threading.Lock()         # one Set them back at a time: its cards wait for their answers
        self.owner: Any = None   # the lab owner's PIN when one is set (accounts.OwnerPin); set by the app
        # Kelvin's own folder, where the lab's memory is kept for everyone here (labmemory.py); set by the app and the
        # MCP server. None: the data folder (a script, a test)
        self.lab_memory_dir: Optional[Path] = None
        self._lab_told: Dict[Any, set] = {}   # the lab's notes each chat (agent session) saw at an instrument's use
        self.protection_missing: List[str] = []   # the mounted device's protection names what this lab lacks
        # the mounted device's caps that are not in the instruments yet: written when Kelvin is next idle
        self.caps_waiting = False
        self._apply_protection(recheck=True)
        self.running_meta: Dict[str, Any] = {}      # the running plan's project and marks (_attribute), while it runs
        self.live_meta: Dict[str, Any] = {}         # and the marks of the run the live view shows, after it ends too
        # the watches unshared work added, with whose work it is: their notes are that work's own
        self.unshared_watches: Dict[str, Dict[str, Any]] = {}
        # what Kelvin knows about a project (name, devices, notes, references, summary, rules, marks); the portal
        # sets this
        self.project_info: Callable[[Optional[str]], Dict[str, Any]] = default_project_info
        self.project_ids: Callable[[], List[Optional[str]]] = lambda: [None]   # None is the General workspace
        self.project_chat_runs: Callable[[Optional[str]], List[str]] = lambda pid: []   # runs its chats started
        self.report_kinds = {"scan", "device", "project"}   # which reports Kelvin keeps up to date by itself
        self.report_delay = 20.0     # seconds after a run before its device and master reports are rewritten
        self._dirty_runs: set = set()
        self._report_timer: Optional[threading.Timer] = None
        self._report_lock = threading.Lock()
        self._queue_thread: Optional[threading.Thread] = None
        # the ids of the items the running start of the queue is for, when it had a pause point (_queue_loop's only)
        self._queue_only: Optional[List[str]] = None
        self.queue_started_by: Optional[str] = None   # the chat that started the queue last (None: a person)
        # the portal hears of an item that failed (the chats it concerns are told: web/notices.py); never stops it
        self.queue_heard: Optional[Callable[[Item, str], None]] = None
        self._queue_skip: Optional[Tuple[str, str]] = None   # (the running item skipped, who, in words): it ends
        self._queue_now = threading.local()   # the queue's thread: the item it runs (.item), which its run's live names
        self._queue_step_now: Optional[Dict[str, Any]] = None   # a running step's phase and when it ends, for its block
        # what the Sequence shows of each item, kept so a poll of /api/state reads no file (queue_view): by item
        # (its text), the file a script item runs, that file's settings (by its time and size), the library's colours
        self._seq_items: Dict[str, Tuple[str, Dict[str, Any]]] = {}
        self._seq_found: Dict[Tuple[str, str, str], Tuple[Optional[Path], float]] = {}
        self._seq_read: Dict[str, Tuple[Tuple[int, int], Dict[str, Any]]] = {}
        self._seq_lib: Tuple[Any, Dict[str, str], Dict[str, str], Dict[str, str]] = (None, {}, {}, {})
        self._seq_saved: Tuple[Any, List[str]] = (None, [])
        self._seq_lock = threading.RLock()   # those, for polls on several threads at once
        self._seq_flight: Optional[threading.Thread] = None   # the view's reading of files under way (queue_view)
        self._seq_flight_lock = threading.Lock()
        self._seq_looking: Dict[Any, threading.Thread] = {}   # a script item's file looked for now (_seq_file)
        self._panel_flights: Dict[str, threading.Thread] = {}   # the Lab panel's look at each instrument under way
        self._panel_flight_lock = threading.Lock()
        self._seq_last: Dict[str, Any] = {}
        # the record's latest events for the Lab panel: read on a thread of their own, never held by a stalled share
        self._events_latest = _Latest("kelvin-panel-events", lambda: tail_events(self.events_path, PANEL_EVENTS),
                                      PANEL_FILE_S)
        self.interrupted: List[str] = []   # the runs a crash or power cut ended, found when Kelvin started (tidy_runs)
        # the latest dry runs that went wrong, by the plan's text (a queue's: its items'), as (when, what they said):
        # the real run's card says so (a queue was approved minutes after its rehearsal said two items would fail)
        self._failed_dry_runs: Dict[str, Tuple[str, List[str]]] = {}
        self.monitor = self._new_monitor()
        self.alarms_before = self._restore_alarms()   # the alarms still on when Kelvin last stopped
        self.restored: Dict[str, List[str]] = {"back": [], "dropped": []}
        self._restore_watches()   # the person's and the agent's watches outlast a restart
        # what the last stop left behind (drives away from safe, runs and a queue it cut short...), checked once the
        # instruments are connected (_incident_check) and shown until a person dismisses it
        self.incident: Optional[Dict[str, Any]] = None
        self._incident_due = True
        self._acted = False   # Kelvin drove something since it started: what is on now may be its own doing
        self._safe_early: Optional[List[str]] = None   # outputs a restart put to safe before its card (_incident_check)
        self._early_on: Optional[Dict[str, List[str]]] = None   # and what of them was on then
        self._tidied = False   # the runs' tidy has run since Kelvin started (_tidy_now)
        # the script running now (scriptrun.ScriptRun), whose live inputs set_live changes without the lab's lock
        self._live_run: Any = None
        self.idle_off_s: Optional[float] = IDLE_OFF_S
        self.idle_off_all = False   # other outputs left idle go to safe too (Settings); else people are told
        self.last_active = time.monotonic()   # the last command, run or queue item: outputs left on idle go to safe
        self._watching: Optional[threading.Thread] = None
        self._watching_stop = threading.Event()
        self._closing = threading.Lock()   # close_instruments, once: held while it closes
        self._closed: Optional[List[str]] = None   # what it left still closing, once it has closed them
        subscribe = getattr(approver, "subscribe", None)
        if subscribe:  # a person is needed: tell them, wherever they are
            subscribe(lambda r: None if r.get("auto") else self.tell(
                "approval", "Approval needed: " + r["title"], (r.get("items") or [""])[0], bool(r.get("unshared"))))
        if hasattr(approver, "origin"):   # a card of unshared work goes to phones through the hub without its names
            approver.origin = self._unshared_request
        if hasattr(approver, "where"):   # each card says where it acts: SIMULATOR or REAL HARDWARE
            approver.where = self.where
        if hasattr(approver, "notes"):   # and when an instrument it names is out of calibration (profiles.py)
            approver.notes = self.card_notes
        if hasattr(approver, "lessons"):   # and the lab's lessons on the instruments it names (labmemory.py)
            approver.lessons = self.lab_lessons_for
        if hasattr(approver, "escalate"):   # nobody answers at the computer: people away from it are asked
            approver.escalate = self._escalate
        self.notifier.alive = lambda: self.monitor.watching()   # the heartbeat: Kelvin is there, watching the lab
        vetoes = getattr(approver, "vetoes", None)
        if vetoes is not None:   # a cancelled call asks nobody: no one is left to act on a yes
            vetoes.append(lambda: ClientCall.CANCELLED if getattr(getattr(self._client, "call", None), "cancelled",
                                                                  False) else None)
            vetoes.append(lambda: self.gate.stopped_since_work())   # nor work a person's Stop came after
        with self.lock:
            self._refresh()

    @property
    def attribution(self) -> Dict[str, Any]:
        """What the work of this thread is filed under (its runs' project, folder, incognito): the chat whose call
        changes the lab (the portal sets it for that call), unless this thread has its own (attributed), as a queue
        item another chat adds meanwhile has, and the queue's scans."""
        mine = getattr(self._attributed, "value", None)
        return self._attribution if mine is None else mine

    @attribution.setter
    def attribution(self, value: Dict[str, Any]) -> None:
        self._attribution = value

    @contextlib.contextmanager
    def attributed(self, attribution: Dict[str, Any]) -> Iterator[None]:
        """This thread's work is filed under this ({}: no chat's), never under the chat whose call changes the lab
        meanwhile."""
        old = getattr(self._attributed, "value", None)
        self._attributed.value = dict(attribution)
        try:
            yield
        finally:
            self._attributed.value = old

    # ------------------------------------------------------------------ who may see what: unshared work (Viewer)

    @contextlib.contextmanager
    def viewing(self, viewer: Optional[Viewer]) -> Iterator[None]:
        """The runs and records read in this thread, and in the threads and tasks it starts with its context, are
        those this viewer may see (None: everything, as for Kelvin itself and the person at the computer)."""
        token = _VIEWER.set(viewer)
        try:
            yield
        finally:
            _VIEWER.reset(token)

    @property
    def viewer(self) -> Optional[Viewer]:
        return _VIEWER.get()

    def register_viewer(self, viewer: Viewer) -> str:
        """A token for a portal chat's tool call, which names its viewer in the call's meta (agent/server.py):
        only this process knows it, so no other client can claim to be that chat."""
        import secrets
        token = secrets.token_hex(16)
        with self._viewers_lock:
            self._viewers[token] = viewer
        return token

    def forget_viewer(self, token: str) -> None:
        with self._viewers_lock:
            self._viewers.pop(token, None)

    MCP_AGENT = "an agent over MCP"   # the AI kelvin-mcp's other clients are, as the lab's record names it

    def viewer_of(self, token: Any) -> Viewer:
        """The viewer a token names; any other caller is an agent over MCP: no chat, so it sees shared work only, and
        an AI all the same, so what it writes in the lab's records is kept as an AI's (never a person's) and is held
        for a person after text from outside the lab, as a chat's is."""
        with self._viewers_lock:
            found = self._viewers.get(str(token or ""))
        return found if found is not None else Viewer(model=self.MCP_AGENT)

    def _info(self, pid: Optional[str], cache: Optional[Dict[Any, Any]] = None) -> Dict[str, Any]:
        """project_info, kept in cache for one look through many runs."""
        if cache is None:
            return self.project_info(pid)
        if pid not in cache:
            cache[pid] = self.project_info(pid)
        return cache[pid]

    def unshared_work(self, marks: Any, cache: Optional[Dict[Any, Any]] = None) -> bool:
        """Do these marks (a run's meta, a queue item's, a record's whose) belong to unshared work: an incognito
        chat's, a chat's that keeps unshared work's marks or rules, or a project's that isn't shared (unpublished,
        confidential or model-limited)?"""
        if not isinstance(marks, dict):
            return False
        if any(marks.get(k) for k in ("incognito", "unshared", "unpublished", "confidential", "rules")):
            return True
        pid = marks.get("project")
        return bool(pid) and bool(self._info(pid, cache).get("unshared"))

    def may_see(self, marks: Any, cache: Optional[Dict[Any, Any]] = None) -> bool:
        """May the viewer of this thread (viewing) see the work these marks belong to? Unshared work only from inside:
        the chat that started it, or a chat of its project, with a model its rules allow."""
        viewer = _VIEWER.get()
        if viewer is None or not self.unshared_work(marks, cache):
            return True
        pid = marks.get("project")
        inside = (bool(marks.get("chat")) and marks.get("chat") == viewer.chat) or \
            (bool(pid) and pid == viewer.project and not marks.get("incognito"))
        if not inside or viewer.allows is None:
            return False
        info = self._info(pid, cache) if pid else {}
        return bool(viewer.allows({"rules": [marks.get("rules"), info.get("rules")],
                                   "confidential": bool(marks.get("confidential") or info.get("confidential"))}))

    def _whose_now(self) -> Optional[Dict[str, Any]]:
        """The marks of the unshared work this thread does (its own attribution, as a queue item's; else the chat
        whose tool call it is), which what it writes in the lab's record keeps, so that other chats and phones
        through the Kelvin hub never see it; None for shared work. An attribution may say itself whether it is
        unshared work (private), as the lab's record asks at every event."""
        mine = getattr(getattr(self, "_attributed", None), "value", None)
        if mine is None:
            viewer = _VIEWER.get()
            mine = viewer.whose if viewer is not None else None
        if not mine:
            return None
        private = mine.get("private")
        if not (self.unshared_work(mine) if private is None else private):
            return None
        return {k: mine[k] for k in WHOSE if mine.get(k)}

    def _actor_now(self) -> Optional[Dict[str, Any]]:
        """The AI this thread works for: the model of the chat whose tool call it is, and the chat; None for a person,
        Kelvin itself or a queue. The lab's record keeps it with each event (ai), and a run with its meta."""
        viewer = _VIEWER.get()
        model = getattr(viewer, "model", None) if viewer is not None else None
        return {"model": model, "chat": viewer.chat} if model else None

    def _unshared_request(self, request: Any) -> Any:
        """Is this approval card about unshared work: asked by its chat or its queue item, or the queue's card while
        an item waiting in it is unshared work? Phones through the Kelvin hub then get it without its names. The
        work's marks when it is its own (a person's answer is kept with them in the record), else True or False."""
        whose = self._whose_now()
        if whose is not None:
            return whose or {"unshared": True}
        if getattr(request, "unshared", False):
            return True
        return str(getattr(request, "title", "")).startswith("Run the queue") and any(
            self.unshared_work(i.whose()) for i in list(self.queue.items) if i.status == "waiting")

    def tell(self, kind: str, title: str, text: str = "", unshared: bool = False) -> Any:
        """A notice for people (notify.py). unshared: it is about unshared work, so phones through the Kelvin hub get
        it without its names."""
        notice = self.notifier(kind, title, text)
        if unshared and isinstance(notice, dict):
            notice["unshared"] = True
        return notice

    def _run_marks(self, d: Path) -> Dict[str, Any]:
        """Whose a run is: its meta (the running plan's, while it runs). One whose meta can't be read is kept apart
        (unshared): only the person at the computer sees it."""
        live = self.live or {}
        if live.get("run_id") == d.name and live.get("status") == "running" and self.running_meta:
            return self.running_meta
        try:
            meta = rundata.meta(d)
        except Exception:
            return {"unshared": True}
        return meta if isinstance(meta, dict) else {"unshared": True}

    def _hidden_runs(self, cache: Optional[Dict[Any, Any]] = None) -> Dict[str, Tuple[str, str, str]]:
        """The runs the viewer of this thread may not see (none without one): run id -> (plan, started, finished)."""
        if _VIEWER.get() is None:
            return {}
        out: Dict[str, Tuple[str, str, str]] = {}
        try:
            rows = self._fresh_catalog().marks()
        except Exception:   # the catalog can't be read now: each run's own record says whose it is
            rows = []
            for d in self.runs.iterdir():
                marks = self._run_marks(d)
                rows.append((d.name, str(marks.get("plan") or ""), str(marks.get("started") or ""),
                             str(marks.get("finished") or ""), marks))
        for run_id, plan, started, finished, marks in rows:
            if not self.may_see(marks, cache):
                out[run_id] = (plan or "", started or "", finished or "9999")
        live = self.live or {}
        if live.get("run_id") and self.live_meta and not self.may_see(self.live_meta, cache):
            try:
                started = datetime.strptime(str(live["run_id"])[:15], "%Y%m%d-%H%M%S").isoformat()
            except ValueError:
                started = ""
            out.setdefault(str(live["run_id"]), (str(live.get("plan") or ""), started, "9999"))
        return out

    def sample_event_line(self, e: Dict[str, Any]) -> str:
        """event_line, a mount's or a protection's naming its sample and protection where the viewer of this thread
        may see the sample's project (the event keeps its project's name): never a confidential sample elsewhere."""
        if e.get("type") not in ("mount", "unmount", "protection") or not e.get("device"):
            return event_line(e)
        cache: Dict[Any, Any] = {}
        named = [p for p in self.project_ids() if (self._info(p, cache).get("name") or "General") ==
                 (e.get("project") or "General")]
        return event_line(e, sample=bool(named) and all(self.may_see({"project": p}, cache) for p in named))

    def seen_events(self, events: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The lab record's events that the viewer of this thread may see (all of them, without one): not what
        unshared work it may not see wrote (whose), nor its runs' starts and ends, their approvals and their plans'
        commands while they ran."""
        events = list(events)
        if _VIEWER.get() is None:
            return events
        cache: Dict[Any, Any] = {}
        hidden = self._hidden_runs(cache)
        spans = []
        for plan, t0, t1 in hidden.values():
            try:
                early = (datetime.fromisoformat(t0) - timedelta(minutes=15)).isoformat()
            except ValueError:
                early = t0
            spans.append((plan, early, t0, t1))

        def theirs(e: Dict[str, Any]) -> bool:
            kind, wall = e.get("type"), str(e.get("wall", ""))
            for plan, early, t0, t1 in spans:
                if kind in ("command", "trip") and t0 <= wall <= t1 and (
                        kind == "trip" or str(e.get("by") or "") == "plan:" + plan):
                    return True
                if kind in ("ask", "answer", "preflight") and early <= wall <= t1 and (
                        kind == "preflight" or "Run plan %s:" % plan in str(e.get("request") or "")):
                    return True
            return False
        return [e for e in events if not (e.get("whose") and not self.may_see(e["whose"], cache))
                and e.get("run") not in hidden and not (spans and theirs(e))]

    def _on_progress(self, event: Dict[str, Any]) -> None:
        """Keep a light copy of the running plan's data (scalars only, latest trace) for live displays."""
        self.last_active = time.monotonic()
        with self._live_lock:
            if event["event"] == "start":
                self.live = {"run_id": event["run_id"], "plan": event["plan"], "total": event["total"], "done": 0,
                             "eta_s": None, "status": "running", "phase": "setup", "axes": event["axes"],
                             "measures": event["measures"], "rows": [], "trace": None,
                             "script": bool(event.get("script")),   # a lab script's: no total
                             # the queue item it runs for (started on the queue's thread): its block shows its progress
                             "queue_item": getattr(self._queue_now, "item", None)}
                self.live_meta = dict(self.running_meta)   # whose it is, kept after it ends
            elif self.live is None or self.live["run_id"] != event["run_id"]:
                return
            elif event["event"] == "value":   # a script's set or reading through the gate, as it comes
                name, _, param = str(event["key"]).partition(".")
                self._keep(name, {param: event["value"]}, event["how"])
            elif event["event"] == "point":
                row = event["row"]
                if event.get("columns"):   # a script's: what it has changed and read so far
                    self.live["axes"], self.live["measures"] = event["columns"]["axes"], event["columns"]["measures"]
                axes = {a["key"] for a in self.live["axes"]}
                read = {m["key"] for m in self.live["measures"] if m["kind"] == "scalar"}
                keep = {"i", "t"} | axes | read
                if event.get("columns"):   # and every value it set: one it changes later is an axis from then on
                    keep |= set(row)
                    axes = set(row) - read
                self._keep_point({k: v for k, v in row.items() if k in keep and k not in ("i", "t")}, axes)
                self.live["rows"].append({k: None if isinstance(v, float) and not math.isfinite(v) else v
                                          for k, v in row.items() if k in keep})   # JSON has no NaN
                for m in self.live["measures"]:
                    if m["kind"] == "trace" and isinstance(row.get(m["key"]), list):
                        ys = row[m["key"]]
                        xs, ys = plot_points(trace_x(row, m["key"], len(ys)), ys, 400)
                        self.live["trace"] = {"key": m["key"], "unit": m["unit"], "x_unit": m.get("x_unit", ""),
                                              "x": xs, "y": ys}
                self.live["done"], self.live["eta_s"], self.live["phase"] = event["done"], event["eta_s"], "measuring"
                self.live["lab_eta_s"] = event.get("lab_eta_s")   # on the lab's own clock (_time_left)
            elif event["event"] == "phase":  # after the last point: final values, or the stop/abort steps
                self.live["phase"], self.live["eta_s"] = event["phase"], event.get("eta_s")
            elif event["event"] == "end":
                self.live["status"], self.live["eta_s"], self.live["phase"] = event["status"], 0, "end"

    def _live_ended(self, run_id: Optional[str]) -> None:
        """A run that ended without telling the live view (an error on its way out) ends there too, so the Runs
        pane and the chat's card stop following it."""
        with self._live_lock:
            if run_id and self.live is not None and self.live["run_id"] == run_id and self.live["status"] == "running":
                self.live["status"], self.live["eta_s"], self.live["phase"] = "aborted", 0, "end"

    def live_view(self, since: int = 0) -> Optional[Dict[str, Any]]:
        """The live run with the rows recorded since `since` (thread-safe copy)."""
        with self._live_lock:
            if self.live is None:
                return None
            view = {k: v for k, v in self.live.items() if k != "rows"}
            view["rows"] = list(self.live["rows"][since:])
            view["since"] = since
        view["lab_eta_s"] = self.lab_time_left(view)   # only where the lab's clock is the one that means it
        job = self._live_run   # a running experiment's live inputs, as they are now: the portal changes them
        if job is not None and getattr(job, "rec_id", None) == view.get("run_id") and getattr(job, "live", None):
            with job._live_lock:
                view["inputs"] = dict(job.live)
        return view

    # ------------------------------------------------------------------ plumbing

    def _refresh(self, wait: Optional[float] = None, look_s: float = 0.0, fresh: Iterable[str] = (),
                 only: Optional[Iterable[str]] = None) -> None:
        """Look at every instrument, for lab_status and the Lab panel: each read with its own lock and never the
        lab's, except one that the work changing the lab uses (a run's) or that another reading has had for longer
        than `wait` (READ_WAIT_S): that one shows the latest values Kelvin has, and why (_status_held). look_s: one
        read less than this long ago shows what it read then (its settings are read every SETTINGS_S), and nothing is
        read on a GPIB bus the work under way uses (_busy_buses); fresh: read now all the same (a row just opened).
        only: look at these instruments alone (what a change touched: _look_after); the others stay as they were."""
        from ..adapters import BUSES, bus_of
        fresh = set(fresh)
        part = None if only is None else set(only)
        busy = self._busy_buses() if look_s else set()
        try:
            status: Dict[str, Dict[str, Any]] = {}
            held: Dict[str, str] = {}
            now = time.time()
            for name, inst in list(self.lab.instruments.items()):
                if not inst.enabled or (part is not None and name not in part):
                    continue
                kept = {p: v for p, (v, _, _) in self._kept(name).items()}
                bus = None if inst.simulated else bus_of(inst.config.address)
                if look_s and self.lock.holds(name):   # the work under way uses it: said so, as a reading would
                    held[name] = "it is in use: %s" % self.held_by()
                    status[name] = kept
                    continue
                if look_s and bus and (busy is None or bus in busy) and name not in fresh:
                    held[name] = "measuring on %s: its latest values meanwhile" % bus   # the run has the bus
                    status[name] = kept
                    continue
                looked = self._looked.get(name, 0.0)
                if look_s and name not in fresh and now - looked < look_s and inst.changed_at <= looked:
                    status[name] = kept   # read lately, and nothing sent to it since: what it read then
                    continue
                hung = BUSES.text(bus)
                if hung:   # nothing is sent on its bus now: its latest values, and why
                    held[name] = hung
                    status[name] = {p: v for p, (v, _, _) in self._kept(name).items()}
                    continue
                rest = inst.health.resting()
                if rest is not None:   # it stopped answering: asked again later, its latest values shown meanwhile
                    held[name] = "it didn't answer at %s; Kelvin asks again at %s" % (
                        time.strftime("%H:%M:%S", time.localtime(inst.health.lost_at or time.time())),
                        time.strftime("%H:%M:%S", time.localtime(rest)))
                    status[name] = {p: v for p, (v, _, _) in self._kept(name).items()}
                    continue
                settings = not look_s or name in fresh or now - self._settings_at.get(name, 0.0) >= SETTINGS_S
                with self._reading(name, wait) as why:
                    if why is None:
                        with briefly(RETRY_MS if inst.health.fails else None):
                            values = self.lab.snapshot([name], settings=settings).get(name) or {}
                        self._keep(name, values, "read")
                        status[name] = dict(kept, **values)   # a setting not read now: as it was read last
                        self._looked[name] = time.time()
                        if settings:
                            self._settings_at[name] = time.time()
                if why is not None:
                    held[name] = why
                    status[name] = {p: v for p, (v, _, _) in self._kept(name).items()}
            with self._status_lock:
                if part is None:
                    self._status, self._status_held, self._status_at = status, held, time.time()
                else:   # merged into the last look: what it looked at is as it found it now, the rest as it was
                    merged = {n: v for n, v in self._status.items() if n not in part}
                    merged.update(status)
                    kept = {n: w for n, w in self._status_held.items() if n not in part}
                    kept.update(held)
                    self._status, self._status_held = merged, kept
        except Exception:
            pass

    def _panel_refresh(self, fresh: List[str]) -> None:
        """The Lab panel's look at the instruments (_refresh), each instrument on a thread of its own (one at a time
        for each), waited for PANEL_LOOK_S in all: what each finds is shown as soon as it is read, and one whose
        exchange hangs (a wedged GPIB adapter) shows its latest values meanwhile. The poll once waited for it the
        call's whole limit (30 s), every other instrument's values with it."""
        started: List[threading.Thread] = []
        with self._panel_flight_lock:
            for name, inst in list(self.lab.instruments.items()):
                if not inst.enabled:
                    continue
                flight = self._panel_flights.get(name)
                if flight is not None and flight.is_alive():
                    continue   # its look under way: an exchange that hangs, its latest values meanwhile
                flight = threading.Thread(target=self._refresh, args=(PANEL_WAIT_S,),
                                          kwargs={"look_s": LOOK_S, "fresh": [name] if name in fresh else [],
                                                  "only": [name]},
                                          name="kelvin-panel-look-%s" % name, daemon=True)
                self._panel_flights[name] = flight
                flight.start()
                started.append(flight)
            for name in [n for n in self._panel_flights if n not in self.lab.instruments]:
                self._panel_flights.pop(name, None)
            self._status_at = time.time()
        end = time.monotonic() + PANEL_LOOK_S
        for flight in started:
            flight.join(max(0.0, end - time.monotonic()))

    def _busy_buses(self) -> Optional[set]:
        """The GPIB buses the work under way (a run, the queue, a change) uses, which Kelvin's own looks leave to it:
        every bus when it holds the whole lab (None). A bus carries one exchange at a time, so a look in between would
        hold the run's next command up."""
        from ..adapters import bus_of
        thread, names = self.lock.owner()
        if thread is None:
            return set()
        if names is None:
            return None
        return {b for b in (bus_of(i.config.address) for n, i in list(self.lab.instruments.items())
                            if n in names and not i.simulated) if b}

    @contextlib.contextmanager
    def _reading(self, name: str, wait: Optional[float] = None) -> Iterator[Optional[str]]:
        """Read this instrument now, beside the work that changes the lab: yields None to go ahead (holding the
        instrument's own lock), or why not, in words: that work uses it (a command in between could upset what it
        does there: a lock-in's acquisition, a sweep the instrument takes), or another reading has waited `wait`
        seconds (READ_WAIT_S) for it to answer."""
        wait = READ_WAIT_S if wait is None else wait
        with self.lock.reading(name, wait) as why:
            if why is None:
                yield None
            elif why == HELD:
                yield "it is in use: %s" % self.held_by()
            else:
                yield self._slow_words(name, wait)

    def _slow_words(self, name: str, wait: float) -> str:
        """Why a reading of this instrument didn't go ahead, when another reading of it had it all along: an
        acquisition the other is waiting for, as its card allows (a sweep that takes minutes), is said as such; only
        past that is the instrument perhaps not answering."""
        now = self._reading_now.get(name)
        if now is not None:
            key, since, allowed = now
            took = time.time() - since
            if allowed and took <= allowed:
                return ("another reading of it is under way: %s, an acquisition its card lets take up to %s (%s so far)"
                        % (key, _dur(allowed), _dur(took)))
        if wait >= 1:
            return "another reading of it has waited %s for its answer (is it on and connected?)" % _dur(wait)
        return "another reading of it is under way"

    @contextlib.contextmanager
    def _asked(self, instrument: str, parameter: str) -> Iterator[None]:
        """A reading under way, which has the instrument's own lock: what it reads is noted, so a reading that waits
        for it says what it waits for (_slow_words); and a chat's reading (its viewer's chat) ends at a Stop in that
        chat (stop_readings), as only the Stop for everything ended it before."""
        key = "%s.%s" % (instrument, parameter)
        spec = self._spec(key)
        allowed = float(getattr(spec, "wait_s", 0) or 0)
        inst = self.lab.instruments.get(instrument)
        if allowed and getattr(spec, "acquires", False) and inst is not None and \
                str(inst.config.address).startswith("lib://"):   # a library's acquisition: its wait on top of the
            allowed += float(inst.card.connection.get("timeout_ms", 10000)) / 1000.0   # call's timeout (library.py)
        self._reading_now[instrument] = (key, time.time(), allowed)
        chat = getattr(_VIEWER.get(), "chat", None)
        flag = threading.Event()
        if chat:
            with self._readers_lock:
                self._readers.setdefault(chat, []).append(flag)
        try:
            with ended_by(flag.is_set):
                yield
        finally:
            self._reading_now.pop(instrument, None)
            if chat:
                with self._readers_lock:
                    flags = self._readers.get(chat) or []
                    if flag in flags:
                        flags.remove(flag)
                    if not flags:
                        self._readers.pop(chat, None)

    def stop_readings(self, chat: str) -> int:
        """A Stop in one chat: the readings under way for that chat end (an acquisition, a sweep it waits for), each
        as at a person's Stop. The work changing the lab and the other chats' readings go on. Returns how many were
        told to end."""
        with self._readers_lock:
            flags = list(self._readers.get(chat) or [])
        for flag in flags:
            flag.set()
        return len(flags)

    def _look_after(self, since: float, also: Iterable[str] = ()) -> None:
        """The look at the lab as a piece of work ends, while it still has the lab: only the instruments it sent
        something that may change them (changed_at since `since`), and also; each waits CLOSING_WAIT_S at most for a
        reading of it under way, and shows its latest values meanwhile. The rest stay as the last look found them, and
        the Lab panel reads by itself what changed (changed_at) or is due. A whole read of the lab after each change
        cost 54 instrument reads for one set of a lock-in's time constant on a 10-instrument lab, and up to
        READ_WAIT_S for each instrument another chat was reading."""
        names = set(also)
        for name, inst in list(self.lab.instruments.items()):
            if inst.enabled and inst.changed_at >= since:
                names.add(name)
        if names:   # only looked at: a call a Stop left in an instrument's driver is never waited behind here
            from ..instrument import patience
            from ..lab import LOOK_S
            with patience(LOOK_S):
                self._refresh(CLOSING_WAIT_S, only=names)

    def _keep(self, name: str, values: Dict[str, Any], how: str) -> None:
        """These values of an instrument, as its latest (a reading that failed is none: the one before stays)."""
        now = time.time()
        with self._readings_lock:
            kept = self._readings.setdefault(name, {})
            for param, v in values.items():
                if v is None or isinstance(v, (int, float, bool)) or (isinstance(v, str) and not v.startswith("ERROR")):
                    kept[param] = (v, now, how)

    def _keep_point(self, row: Dict[str, Any], axes: Iterable[str]) -> None:
        """A run's point: what it measured and what it set, as the latest values of those instruments, so a reading
        from elsewhere has them while the run uses the instruments."""
        now = time.time()
        with self._readings_lock:
            for key, v in row.items():
                name, _, param = key.partition(".")
                inst = self.lab.instruments.get(name)
                if inst is not None and param in inst.card.params and isinstance(v, (int, float, str, bool)):
                    self._readings.setdefault(name, {})[param] = (
                        v, now, "set by the run" if key in axes else "measured by the run")

    def _kept(self, name: str) -> Dict[str, Tuple[Any, float, str]]:
        with self._readings_lock:
            return dict(self._readings.get(name) or {})

    def _not_read(self, instrument: str, parameter: str, why: str) -> str:
        """A reading Kelvin doesn't take now (why): the latest value it has, and how old it is."""
        key = "%s.%s" % (instrument, parameter)
        got = self._kept(instrument).get(parameter)
        if got is None:
            return "%s: not read now (%s); Kelvin has no earlier value of it. Ask again when that is done." % (key, why)
        value, when, how = got
        spec = self._spec(key)
        return "%s = %s, %s %s ago (not read now: %s)" % (key, spec.show(value) if spec else value, how,
                                                          _dur(time.time() - when), why)

    def reading_now(self, key: str, fresh_s: float = 120.0) -> Tuple[Any, Optional[str]]:
        """One reading for a check in the background (a chat waiting for a condition): (its value, None), read now;
        while the work changing the lab uses the instrument, the run's own latest measurement of it if it has one from
        the last fresh_s seconds, never a command; else (None, why not)."""
        instr, _, param = key.partition(".")
        with self._reading(instr, 1.0) as why:
            if why is None:
                return self.lab.read(instr, param), None
        got = self._kept(instr).get(param)
        if got is not None and got[2] == "measured by the run" and time.time() - got[1] <= fresh_s:
            return got[0], None
        return None, why

    @property
    def busy(self) -> Optional[str]:
        """What Kelvin is doing now, in words ("running recipe ..."); None when idle. Who reads it: busy_shown."""
        return self._busy

    @busy.setter
    def busy(self, text: Optional[str]) -> None:
        try:   # set by the thread doing that work: whose work it is goes with it
            whose = self._whose_now() if text else None
        except Exception:
            whose = {"unshared": True}
        self._busy, self._busy_whose = text, whose

    def busy_shown(self, text: Optional[str] = None) -> Optional[str]:
        """What Kelvin is doing now (busy), as the viewer of this thread may read it: what it does for unshared work
        that viewer may not see goes unnamed. text: busy as read a moment ago (unnamed too if it has changed since)."""
        now = self._busy
        text = now if text is None else text
        whose = self._busy_whose if text == now else {"unshared": True}
        return text if not text or self.may_see(whose) else "a task of unshared work"

    def held_by(self) -> str:
        """What has the lab now, in words: the running plan and how far it is, an approval card waiting for a person,
        the queue, or what Kelvin is doing."""
        live = self.live or {}
        restricted = _VIEWER.get() is not None   # a chat's tool: unshared work it may not see goes unnamed
        if live.get("status") == "running":
            seen = not restricted or self.may_see(self.live_meta)
            return "%s (point %d%s%s)%s" % (
                "the running %s %s" % ("script" if live.get("script") else "plan", live.get("plan")) if seen
                else "a running scan of unshared work", live.get("done") or 0,
                " of %s%d" % ("about " if (live.get("done") or 0) > live["total"] else "", live["total"])
                if live.get("total") else "", self._time_left(live),
                " in the queue" if self.queue.state in ("running", "pausing") else "")
        pending = getattr(self.approver, "pending_list", lambda: [])()
        if pending:
            return "an approval card waiting for a person (%s)" % (
                "unshared work" if restricted and pending[0].get("unshared") else pending[0].get("title"))
        if self.queue.state in ("running", "pausing"):
            running = next((i for i in self.queue.items if i.status == "running"), None)
            hide = restricted and running is not None and not self.may_see(running.whose())
            return "the queue (%s)" % ("an item of unshared work" if hide else self.busy_shown() or "between its items")
        return self.busy_shown() or "an earlier request"

    def lab_time_left(self, live: Dict[str, Any]) -> Optional[float]:
        """A running plan's time left on the lab's own clock, when that is the clock that means something: one that
        passes at once (a simulated lab's: the computer's read "~0 s left" at point 26 of 122, Tomás 2026-12-23) and
        a run that tells it (the engine's points, lab_eta_s); None: the computer's eta_s means it. Decided here for
        every view of a run's time left: held_by, the Runs pane and the Lab panel (live_view), the Sequence's block
        (_seq_progress) and a chat's live card (web/agent.py)."""
        clock = self.lab.clock
        instant = getattr(clock, "simulated", False) and not getattr(clock, "speed", None)   # as _wall_until
        return live.get("lab_eta_s") if instant else None

    def _time_left(self, live: Dict[str, Any]) -> str:
        """", ~3.2 min left" of the running plan (held_by): on the computer's clock, or on the lab's own where that
        means it (lab_time_left); "" when it is under a second, never "~0 s left"."""
        left = self.lab_time_left(live)
        lab = left is not None
        eta = left if lab else live.get("eta_s")
        if not eta or eta < 0.5:
            return ""
        return ", ~%s left%s" % (_dur(eta), " on the simulated lab's clock" if lab else "")

    def busy_for(self, seconds: float) -> bool:
        """Whether the lab stays held for longer than this: by a run expected to go on longer, the queue, or an
        approval card waiting for a person (a request that needs the lab says so at once rather than wait)."""
        live = self.live or {}
        return ((live.get("status") == "running" and (live.get("eta_s") or 0) > seconds)
                or self.queue.state in ("running", "pausing")
                or bool(getattr(self.approver, "pending_list", lambda: [])()))

    def _busy_answer(self, waited: Optional[float] = None) -> str:
        """Why a change can't have the lab now. Never a guess at a cause: what holds it is named (a run, the queue, an
        approval card), or anything else with how long this waited for it."""
        what = self.held_by()
        if waited is not None:
            what += " (this waited %s for it; a stop ends it as soon as an instrument it waits on answers)" % _dur(waited)
        return ("not done: Kelvin is busy with %s. It changes the lab one thing at a time, from any chat or client; "
                "readings (the latest values of the instruments that work uses), lookups and the queue work "
                "meanwhile. Ask again when it is done; the person's Stop ends it." % what)

    def _involved(self, names: Iterable[str]) -> List[str]:
        """These instruments, and those their changes read as they go: their guards' readings, and the other side of
        their interlocks."""
        out = set(names)
        for name in list(out):
            inst = self.lab.instruments.get(name)
            if inst is not None:
                for guards in list(inst.config.guards.values()) + list(inst.device_guards.values()):
                    out.update(g.instr for g in guards)
        for lock in self.lab.config.interlocks:
            pair = {lock.drive.split(".")[0], lock.require.key.split(".")[0]}
            if pair & out:
                out |= pair
        return sorted(out)

    def _uses(self, text: str, names: Iterable[str] = ()) -> List[str]:
        """The instruments a plan or a queue step uses: those it names (requires), and every instrument of this lab
        its text mentions as instrument.parameter (steps, sweeps, conditions), so none it touches is left out."""
        out = set(names)
        for name in self.lab.instruments:
            if re.search(r"(?<![\w.])%s\s*\." % re.escape(name), text):
                out.add(name)
        return sorted(out)

    def _do(self, what: str, fn: Callable[[], str], stoppable: bool = False,
            uses: Optional[Iterable[str]] = None,
            beside: Optional[Tuple[Iterable[str], Iterable[str]]] = None) -> str:
        """fn as the one change to the lab now (the lab's lock: the gate's approvals are the lab's, so changes never
        overlap). uses: the instruments it works on (and _involved), which readings then leave alone while the others
        stay readable; None: all of them. stoppable: a call that changes the lab (a drive, a run, the queue) or waits
        on it; one still waiting for the lab when a person presses Stop, or when the client that made it cancels it,
        is not run (a Stop ends what is lined up behind the stopped work too, not only what was showing).
        beside: (the instruments it works on, the addresses it opens) for work that drives nothing and may go beside a
        run or the queue that uses none of them, nor their GPIB buses (_beside): adding an instrument, connecting one
        again. Without the lab's lock, it then works under those instruments' own."""
        gate, stops = self.gate, self.gate.stop_generation
        call = getattr(self._client, "call", None)   # the client's call this thread works for (agent/server.py)
        if call is not None:
            call.waiting = True
        try:
            waited = self._take_lab(None if uses is None else self._involved(uses))
        finally:
            if call is not None:
                call.waiting = False
        if waited is not None:
            why = None
            if beside is not None:
                names, addresses = list(beside[0]), list(beside[1])
                why = self._beside_problem(names, addresses)
                if why is None:
                    return self._beside(what, fn, names, addresses, stops)
            said = self._busy_answer(waited or None)
            return said + (" It can't go beside that work: %s." % why if why else "")
        try:
            if call is not None and call.cancelled:
                return "not run: the client cancelled this call while it waited for the lab"
            if stoppable and gate.stop_generation != stops:
                return ("not run: %s while this waited for the lab. Ask them before trying it again."
                        % self.stop_said())
            self._acted = self._acted or stoppable
            held, self._holder = self._holder, call or self._holder
            self.busy, self.last_active = what, time.monotonic()
            started = time.time()
            try:
                with gate.work_since(stops):   # a card it would show after a person's Stop is declined instead
                    return fn()
            finally:
                self.busy, self._holder, self.last_active = None, held, time.monotonic()
                self._caps_if_waiting()
                self._look_after(started)
        finally:
            self.lock.release()

    def _take_lab(self, names: Optional[Iterable[str]] = None) -> Optional[float]:
        """The lab's lock for a piece of work, holding these instruments (None: every one), so it waits only for the
        readings of those under way (LabLock.acquire): taken within BUSY_WAIT_S, never longer, and given up at once
        when what has the lab will have it for longer (a run, the queue, an approval card). None once taken; else how
        long it waited (0: not at all)."""
        if self.lock.acquire(timeout=2.0, names=names):
            return None
        if self.busy_for(BUSY_WAIT_S):   # a run, the queue or an approval card may take hours: answer now
            return 0.0
        t0 = time.monotonic() - 2.0
        if self.lock.acquire(timeout=BUSY_WAIT_S, names=names):   # never stuck behind an instrument that hangs
            return None
        return time.monotonic() - t0

    def _reaches(self, address: str, near: bool = False) -> List[str]:
        """The lab's instruments an address reaches: its own however it is spelled (GPIB::12, localhost for
        127.0.0.1: scriptrun.lab_name), another way into the same device (its raw socket beside its VXI-11:
        same_device), and those behind a Prologix adapter at it (behind). near: also every one on the same network
        host (two ports of one terminal server may be two instruments, or one: work beside a run takes no chances)."""
        from .. import probe, scriptrun
        lab = self.lab
        out = set()
        name = scriptrun.lab_name(lab, address)
        if name:
            out.add(name)
        other = scriptrun.same_device(lab, address)
        if other:
            out.add(other)
        out.update(scriptrun.behind(lab, address))
        if near:
            def host(a: str) -> str:
                a = (a or "").strip()
                if not (a.upper().startswith("TCPIP") or "://" in a) or a.startswith(
                        ("sim://", "serial://", "lib://", "uvc://", "genicam://")):
                    return ""
                return probe.host_of(a)[0]
            mine = host(address)
            if mine:
                for n, ic in list(lab.config.instruments.items()):
                    theirs = host(ic.address)
                    if theirs and (theirs.lower() == mine.lower() or scriptrun._same_host(theirs, mine)):
                        out.add(n)
        return sorted(out)

    def _beside_problem(self, names: Iterable[str], addresses: Iterable[str] = ()) -> Optional[str]:
        """Why work on these instruments can't go beside the work that has the lab now (a run, the queue), in words;
        None when it can: that work has said which instruments it uses (a run: those its plan names), and these are
        none of the ones it has said so of since it took the lab (declared: between its steps it holds none, yet uses
        them again), nor what their guards or interlocks read (_involved), nor anything the addresses reach another
        way (_reaches: another port, host name or the Prologix adapter of one of them); and none is on a GPIB bus,
        which carries one exchange at a time for every instrument on it (a GPIB instrument waits for the lab).
        addresses: those the work opens that are no instrument's yet (one being added, a card tried)."""
        from ..adapters import bus_of
        owner, scope = self.lock.owner()
        if owner is None or owner == threading.get_ident():
            return "the work that had the lab has just ended: ask again"
        if scope is None:
            return "it uses every instrument"
        if not scope and not self.lock.declared():   # holding none, it never said which it uses: they may be any
            return "it hasn't said which instruments it uses"
        addresses = [a for a in addresses if a]
        try:
            reached = {n for a in addresses for n in self._reaches(a, near=True)}
        except Exception:   # an address Kelvin can't read: never beside, as it may be anything
            return "Kelvin can't tell which instruments %s reaches" % ", ".join(addresses)
        mine = set(self._involved(set(names) | reached))
        shared = sorted(mine & (set(scope) | set(self.lock.declared())))
        if shared:
            return "it uses %s" % ", ".join(shared)
        gpib = sorted({b for b in [bus_of(a) for a in addresses] +
                       [bus_of(i.config.address) for n, i in list(self.lab.instruments.items())
                        if n in mine and not i.simulated] if b})
        if gpib:
            return ("%s is on %s, a GPIB bus, which carries one exchange at a time for every instrument on it"
                    % (" and ".join(sorted(mine) or addresses), ", ".join(gpib)))
        return None

    def _beside(self, what: str, fn: Callable[[], str], names: List[str], addresses: List[str], stops: int) -> str:
        """fn beside the work that has the lab (a run, the queue), for work that drives nothing on instruments that
        work doesn't use (_beside_problem): a field report's 43-hour pressure log on the attoDRY alone refused, for two
        days, adding a QICK board on a network of its own. One such piece of work at a time (each reads the lab config
        and writes it back); each instrument it works on is held as a reading holds it, so no reading goes to it
        meanwhile, and named to the lab's lock (LabLock.beside), so the work with the lab waits for it before it
        holds one of them again (an instrument being added is named as it connects: _beside_also). What only work
        with the lab may do waits for it (the mounted device's caps: _caps_if_waiting)."""
        call = getattr(self._client, "call", None)   # the client's call this thread works for (agent/server.py)
        if not self._beside_lock.acquire(timeout=BUSY_WAIT_S):
            return self._busy_answer() + " Other work beside it is under way too."
        try:
            names = sorted(self._involved(names))
            with self.lock.beside(names) as also:
                held: List[Any] = []
                try:
                    for name in names:
                        bus = self.lock.bus(name)
                        if not bus.acquire(timeout=READ_WAIT_S):
                            return ("not done: another reading of %s has had it for %s (is it on and connected?); ask "
                                    "again" % (name, _dur(READ_WAIT_S)))
                        held.append(bus)
                    why = self._beside_problem(names, addresses)   # the work may have taken more of the lab meanwhile
                    if why is not None:
                        return self._busy_answer() + " It can't go beside that work now: %s." % why
                    if call is not None and call.cancelled:
                        return "not run: the client cancelled this call while it waited"
                    if self.gate.stop_generation != stops:
                        return "not run: %s while this waited. Ask them before trying it again." % self.stop_said()
                    self._beside_local.what, self._beside_local.also = what, also
                    self.last_active = time.monotonic()
                    try:
                        with self.gate.work_since(stops):   # a card it would show after a Stop is declined instead
                            return fn()
                    finally:
                        self._beside_local.what = self._beside_local.also = None
                        self.last_active = time.monotonic()
                finally:
                    for bus in reversed(held):
                        bus.release()
        finally:
            self._beside_lock.release()

    def _beside_also(self, name: str) -> None:
        """Work beside the lab's (_beside) has this instrument too, from now on: one it is adding, as it connects."""
        also = getattr(self._beside_local, "also", None)
        if also is not None:
            also(name)

    def _beside_here(self) -> bool:
        """Whether this thread does work beside the work that has the lab (_beside)."""
        return bool(getattr(self._beside_local, "what", None))

    def _busy_said(self, waited: float = 0.0) -> str:
        """Why a person's action can't have the lab now (LabBusy), in the portal's words: what has it."""
        return "Kelvin is busy with %s%s; try again when that is done, or press Stop." % (
            self.held_by(), " (this waited %s for it)" % _dur(waited) if waited else "")

    @contextlib.contextmanager
    def _person_work(self, what: str, uses: Optional[Iterable[str]] = None) -> Iterator[None]:
        """A person's action from the portal (a switch, a Scan, Save and connect, a card's Try) as the one change to
        the lab now, as _do is the agent's: the lab is taken within BUSY_WAIT_S or LabBusy says what has it, so the
        action never waits out a run and then acts when nobody expects it. uses: the instruments it works on (with
        _involved), which readings leave alone while the others stay readable; None: all of them. As it ends, a look
        at what it touched (_look_after)."""
        waited = self._take_lab(None if uses is None else self._involved(uses))
        if waited is not None:
            raise LabBusy(self._busy_said(waited))
        before, started = self._busy, time.time()
        try:
            self.busy, self.last_active = what, time.monotonic()
            try:
                yield
            finally:
                self.busy, self.last_active = before, time.monotonic()
                self._look_after(started)
        finally:
            self.lock.release()

    def _aside(self, what: str, work: Callable[[Callable[[str], None]], Any],
               stall_s: Optional[float] = None, since: Optional[int] = None) -> Any:
        """work(step) on a thread of its own, this thread (which has the lab) waiting for it to end, but never past a
        person's Stop, nor once its steps (step(words): what it asks now) haven't moved on for stall_s (SCAN_STALL_S):
        a scan's raw VISA calls, which a wedged GPIB adapter never returns from, then can't hold the lab, and every
        Stop with it. AdapterError says so, with what it was doing; it ends at its next step, what it found dropped.
        since: the stop count as the work was asked for (a Stop while it waited for the lab counts too)."""
        from ..adapters import AdapterError
        stall_s = SCAN_STALL_S if stall_s is None else stall_s
        out: Dict[str, Any] = {}
        done, gave_up = threading.Event(), threading.Event()
        state = {"doing": "", "at": time.monotonic()}

        def step(words: str) -> None:
            if gave_up.is_set():
                raise _GaveUp()
            state["doing"], state["at"] = words, time.monotonic()

        def run() -> None:
            try:
                out["value"] = work(step)
            except _GaveUp:
                pass
            except SystemExit as e:   # a maker's package that tries to end the program as it loads: the scan fails
                from ..adapters import ended_program
                out["error"] = ended_program(what, e)
            except BaseException as e:   # the caller's to raise, if it still waits
                out["error"] = e
            finally:
                done.set()
        threading.Thread(target=run, name="kelvin-" + what.split()[0], daemon=True).start()
        gen = self.gate.stop_generation if since is None else since
        while not done.wait(0.2):
            doing = " (it was %s)" % state["doing"] if state["doing"] else ""
            if self.gate.stop_generation != gen:
                gave_up.set()
                raise AdapterError("%s stopped: %s%s" % (what, self.stop_said(), doing))
            if time.monotonic() - state["at"] > stall_s:
                # what it says is only what is known: one call that never came back. Said as "hung in the VISA
                # driver ... clear the bus" of a sweep that was merely slow (2026-12-08), an agent concluded a gate
                # source held the bus and proposed device-clearing it, while every instrument answered at once
                gave_up.set()
                raise AdapterError("%s gave up: one call hadn't come back for %s%s. It is stuck in the driver (VISA's "
                                   "or the port's), as with an adapter that stopped answering; that says nothing of "
                                   "the instruments, which may be fine: check the adapter (unplug it and plug it back "
                                   "in), and clear the bus only if the lab's instruments on it stopped answering too"
                                   % (what, _dur(stall_s), doing))
        if "error" in out:
            raise out["error"]
        return out.get("value")

    def running_now(self) -> Optional[str]:
        """What a person's change to the lab's set-up waits for, said at once rather than waited out: a running plan
        or script, or the queue. None when neither runs."""
        live = self.live or {}
        if live.get("status") == "running":
            return "the running %s %s" % ("script" if live.get("script") else "plan", live.get("plan"))
        if self.queue.state in ("running", "pausing"):
            thread = self._queue_thread
            if thread is not None and not thread.is_alive():   # its thread ended without saying so: paused
                with self.queue.lock:
                    if self.queue.state in ("running", "pausing"):
                        self.queue.state = "paused"
                        self.queue.reason = self.queue.reason or "the queue's thread ended"
                        self.queue.save()
                return None
            return "the queue"
        return None

    def _spec(self, key: str) -> Optional[ParamSpec]:
        try:
            return self.lab.resolve(key)[1]
        except KeyError:
            return None

    def _plan(self, text: str, named: bool = False) -> Plan:
        """Plans arrive as YAML/JSON text only, never as a file path. named: a plan coming in (the agent's tools), the
        lab's own names (names:) put back first; a plan Kelvin keeps (the queue's, the library's, a run's) has them
        put back already and is never put back again: a name the lab gives later never changes it."""
        try:
            data = load_yaml(text)
        except yaml.YAMLError as e:
            raise PlanError(["not valid YAML: %s" % str(e).splitlines()[0]])
        if not isinstance(data, dict):
            raise PlanError(["a plan must be a YAML mapping"])
        return load_plan(data, names=self.lab.config.names if named else None, units=self.engine.unit_of)

    @staticmethod
    def _variables(text: str) -> set:
        """A kept plan's variables (its bare sweep keys), for with_names keep; none for text that isn't a plan."""
        try:
            return variables_of(load_yaml(text))
        except yaml.YAMLError:
            return set()

    def _editor_plan(self, parts: Any) -> Dict[str, Any]:
        """The scan editor's parts as the plan Kelvin keeps: the lab's own names put back, but never on the variables
        the scan came with. ValueError (PlanError among them): they make no plan, and why."""
        from .. import scanedit
        return with_units(with_names(scanedit.to_plan(parts), self.lab.config.names,
                                     keep=scanedit.kept_variables(parts)), self.engine.unit_of)

    def _named(self, text: str, keep: Any = ()) -> str:
        """A queue item's text with the lab's own names (names:) put back as instrument.parameter, as the queue keeps
        it: a plan's keys, conditions and expressions (plans.with_names), a step's settings and reading. keep: the
        variables of the item it replaces, which stay variables; a plan's values written with units as numbers in
        their settings' units (with_units: "9 mm" is kept as 9 for a stage in mm). PlanError: a name beside the setting
        it names, or a value whose unit isn't its setting's."""
        names = self.lab.config.names
        try:
            data = load_yaml(text)
        except yaml.YAMLError:
            return text
        if not isinstance(data, dict):
            return text
        if "plan" in data:
            new = with_units(with_names(data, names, keep), self.engine.unit_of)
        elif not names:
            return text
        elif "step" in data:
            new = dict(data)
            if isinstance(new.get("set"), dict):
                new["set"] = {names.get(k, k): v for k, v in new["set"].items()}
            stab = new.get("stabilize")
            if isinstance(stab, dict) and stab.get("read") in names:
                new["stabilize"] = dict(stab, read=names[stab["read"]])
        else:
            return text
        return text if new == data else plan_text(new)

    # ------------------------------------------------------------------ agent operations

    def lab_status(self, detail: bool = False) -> str:
        """Every instrument's values, read now beside whatever else Kelvin does: one that the work changing the lab
        uses (a run) isn't asked, and shows its latest values with how old each is. Its verdict comes first, under the
        lab's name; then only the notices that apply now; the * on the values is explained only when one is starred.
        detail: also what concerns this computer rather than the lab now (a program installed here that no instrument
        uses) and the * always. A beginner's first lab_status opened with 60 words about stars and a LightField
        paragraph (Mei, F110)."""
        def run() -> str:
            self.last_active = time.monotonic()
            self._refresh(look_s=LAB_STATUS_S)   # values from the last few seconds stand: the bus is everyone's
            sim = all(i.simulated for i in self.lab.instruments.values())
            lines = ["%s%s" % (self.lab.config.name, " (simulated)" if sim else ""), self._away_line()]
            owner, scope = self.lock.owner()
            if owner is not None and owner != threading.get_ident():
                lines.append("busy now: %s, using %s; Kelvin doesn't ask those meanwhile (their latest values below)"
                             % (self.held_by(), "every instrument" if scope is None else ", ".join(sorted(scope))
                                or "no instrument"))
            if self.gate.auto:
                lines.append("approvals: auto mode (a person turned it on): low-risk drive changes and runs go ahead "
                             "without asking; the rest still wait for a human")
            try:   # who may widen the lab: a PI asked lab_status, and nothing said that nothing guards it (also where
                # the runtime has no PIN store at all: a lab_status once said nothing, Sam 2026-12-23)
                if not self.pin_set():
                    lines.append("no lab owner's PIN is set: auto mode can't be turned on, and anyone at this computer "
                                 "can widen limits or unlock Hands on the sample (Settings → Instruments → Lab owner's "
                                 "PIN sets one)")
                elif self.roles is not None and self.roles.on:
                    lines.append("lab roles: %s; anyone else is a trainee, whose yes an operator or the owner confirms"
                                 % (", ".join("%s %s" % kv for kv in sorted(self.roles.all().items()))
                                    or "none given now"))
            except Exception:   # never a reason the look at the lab fails
                pass
            lines += self.monitor.lines()   # alarms on, and those that cleared before anyone said Got it
            stop = (self.incident or {}).get("kind") == "stop"
            after = "AFTER THE STOP" if stop else "AFTER KELVIN RESTARTED"
            at = _when((self.incident or {}).get("at"))
            # when, and that it is the stop's own leftovers: a card from a stop hours ago read as the lab's state now,
            # missing what later work had switched on (the line "away from safe now", below, has all of it)
            lines += ["%s%s (the person sees this in the portal until they dismiss it%s): %s%s"
                      % (after, " at %s" % at if at else "", " or press Bring to safe" if stop else "",
                         "of what it left on, " if stop else "", line)
                      for line in self.incident_lines()]
            if self.hands:
                lines.append("HANDS ON THE SAMPLE: %s; every drive stays at safe until a person unlocks it in the Lab "
                             "panel" % words.hands_held(self.hands))
            lines += self._protection_lines()
            unsure = [n for n, i in self.lab.instruments.items() if i.enabled and self.gate.unsure(i)]
            if unsure:
                lines.append("not reviewed by a person yet (Kelvin added it or drafted its card): %s. Every output "
                             "change on %s asks the person, auto mode included" % (", ".join(unsure),
                                                                                  "it" if len(unsure) == 1 else "them"))
            values = self._status_lines()
            if detail or any(re.search(r"\*(,|$| \()", v) for v in values):   # explained where a value is starred
                lines.append(STARS)
            lines += values
            if self.lab.config.names:   # the lab's own names (its Special Measure channels): plans may use them
                shown = ["%s = %s" % kv for kv in sorted(self.lab.config.names.items())]
                lines.append("the lab's own names for settings and readings (plans, get_value and set_value take "
                             "them for instrument.parameter): %s%s" % (", ".join(shown[:60]),
                                                                       " …" if len(shown) > 60 else ""))
            if detail:   # a program on this computer no instrument of the lab uses: never the lab's state now
                lines += self._programs_here()
            lines.append("data folder: %s (runs/<run id>/run.h5, catalog.sqlite, reports/, events.jsonl)"
                         % self.data_dir)
            return "\n".join(lines)
        return run()

    def _away_line(self) -> str:
        """lab_status's verdict, under the lab's name: what is away from safe now (_away_now), or that nothing is. A PI
        read the stars as the lab's state: a field still at 326 mT after Bring to safe had none (its set point was 0 T),
        while a set point whose heater was off and a rate were starred."""
        away, unknown = self._away_now()
        said = ("away from safe now: %s" % ", ".join(away)) if away else (
            "nothing is away from safe now: no output reaches the sample, and no set point, field or position is away "
            "from its safe value" + (" by what Kelvin could read" if unknown else ""))
        return "%s%s" % (said, "; not known (not read now): %s" % ", ".join(unknown) if unknown else "")

    def _away_now(self) -> Tuple[List[str], List[str]]:
        """What is away from safe by the values lab_status just read (_status: nothing is asked again), as left_on says
        it after a stop: each output that reaches the sample with its levels, then a field, a temperature, a position,
        also one set to safe whose reading is still away (a field ramping down). Not how a drive is applied (a rate, a
        range, a current limit), nor a level whose switch is off. And the drives it couldn't tell, by name: never
        "nothing is on" for an instrument it didn't read."""
        away: List[str] = []
        unknown: List[str] = []
        with self._status_lock:
            status = dict(self._status)
            held = set(self._status_held)
        for name, inst in sorted(self.lab.instruments.items(),
                                 key=lambda kv: not protection.applies_to_sample(kv[1].card)):
            if not inst.enabled or not inst.card.drives:
                continue
            if name in held:   # not read now (a run's, its bus busy or hung): its kept values may predate the run's
                unknown.append(name)   # setup (an output kept off that the run switched on): never an all-clear
                continue
            values = status.get(name) or {}
            hows = {n for p in inst.card.drives for n in (p.rate_param, p.range_param, p.autorange_param,
                                                          p.current_limit) if n}
            told: List[str] = []   # those of its drives that tell where it is
            unread: List[str] = []
            for spec in inst.card.drives:
                if spec.name in hows or spec.type in ("str", "trace", "image") or \
                        (spec.get_cmd is None and spec.name not in values):
                    continue
                told.append(spec.name)
                v = values.get(spec.name)
                if v is None or isinstance(v, str) and v.startswith("ERROR"):
                    unread.append("%s.%s" % (name, spec.name))
                    continue
                there = values.get(spec.readback) if spec.readback and spec.ramp == "instrument" else None
                bad = there is None or isinstance(there, str) and there.startswith("ERROR")
                where = place_of("%s.%s" % (name, spec.name), spec, v, None if bad else there,
                                 "not read now" if bad else "")   # the gate's one rule (gate.Place)
                try:
                    if not where.away():
                        continue
                    if not where.known and where.lagging():   # set to safe, its reading not read now: not known
                        unread.append("%s.%s" % (name, spec.readback))
                        continue
                    switch = self.gate._switch_of(inst, spec)
                    state = values.get(switch.name) if switch is not None else None
                    if state is not None and not (isinstance(state, str) and state.startswith("ERROR")) and \
                            switch.distance(state) == 0:
                        continue   # its switch is off: it doesn't reach the sample (one not read: it may)
                except (TypeError, ValueError):
                    unread.append("%s.%s" % (name, spec.name))
                    continue
                notes = []
                if spec.readback and spec.readback in values and spec.readback in inst.card.params:
                    reading = values[spec.readback]
                    if not (isinstance(reading, str) and reading.startswith("ERROR")):
                        notes.append("%s %s" % (spec.readback, inst.card.params[spec.readback].show(reading)))
                # a field at a rate of 0 can't come down, said as left_on says it: Bring to safe closes its card
                rate = values.get(spec.rate_param) if spec.readback and spec.rate_param else None
                stuck = self.gate._no_rate(inst, spec, rate) if rate is not None else None
                if stuck:
                    notes.append(stuck)
                away.append("%s.%s %s%s" % (name, spec.name, spec.show(v),
                                            " (%s)" % "; ".join(notes) if notes else ""))
            unknown += [name] if told and len(unread) == len(told) else unread   # none read: the instrument, once
        for name in list(self.lab.switched_off) + list(self.lab.unavailable):   # Kelvin sends them nothing
            inst = self.lab.instruments.get(name)
            if inst is not None and inst.card.drives and name not in unknown:
                unknown.append(name)
        return away, unknown

    def _programs_here(self) -> List[str]:
        """Makers' programs on this computer that Kelvin drives as instruments, not yet in the lab: told once to each
        chat (agent session), as the lab's notes are; every lab_status ended with it, in a graphene lab's too
        (installed_software lists it always). The chat is the one asking (its viewer): in the portal lab_status is a
        reading, never under its chat's name (attribution), so keyed on that the first chat to ask heard it for all,
        or the chat holding the lab for another."""
        from .. import lightfield
        try:
            folder = lightfield.root() if sys.platform == "win32" else None
        except Exception:
            folder = None
        if folder is None or any(ic.address.startswith("lightfield://")
                                 for ic in self.lab.config.instruments.values()):
            return []
        chat = getattr(self.viewer, "chat", None) or (self.attribution or {}).get("chat")
        told = self._lab_told.setdefault(chat, set())
        if ("program", "lightfield") in told:
            return []
        told.add(("program", "lightfield"))
        # whom it concerns, said: a microwave lab's researchers read it as about their lab (a note about this computer)
        return ["LightField is installed here (%s), Princeton Instruments' camera and spectrograph software, and no "
                "instrument of this lab uses it. Only for a lab with that camera: Kelvin drives it as an instrument, not "
                "through its window: add_instrument with address lightfield:// (or lightfield://<experiment>) and "
                "card princeton/lightfield; a lab without it can leave this" % folder]

    def _protection_lines(self) -> List[str]:
        m = self.sample_held()
        prot = m.get("protection") or {}
        if not prot:
            return []
        name = self.shown_sample() if self.mounted else self._other_sample()
        out = ["mounted device %s is protected (a person set this; it can't be changed or passed): %s" % (
            name, "; ".join(protection.summary(prot, self.lab)))]
        if self.lab.protection_lost:
            out.append(self.lab.protection_lost)
        if self.protection_missing:
            out.append("this lab lacks %s, named in %s's protection" % (", ".join(self.protection_missing), name))
        return out

    def _status_lines(self) -> List[str]:
        lines = []
        # in the lab config, but left out of the lab as it opened (a card Kelvin no longer has, an entry that isn't
        # one: homelab.set_aside_problems): the Lab panel listed them, the agent's look at the lab never did, so a
        # field report's instrument "disappeared after a reload" with nothing said
        for name, why in ((self.lab_info or {}).get("left_out") or {}).items():
            if name not in self.lab.instruments:
                lines.append("%s: in the lab config (lab.yaml), but %s; tell the person" % (name, why))
        lines += self._taken_out_lines()
        for name in self.lab.switched_off:
            lines.append("%s: disconnected from Kelvin in the Lab panel, so Kelvin sends it nothing "
                         "(ask_to_switch_on asks the person)" % name)
        for name, why in self.lab.unavailable.items():
            if why.startswith("set aside"):   # its lab.yaml entry has a problem: the person's to fix, not a reconnect
                lines.append("%s: %s; tell the person" % (name, why))
                continue
            lines.append("%s: not connected (%s); Kelvin sends it nothing until it connects: fix that "
                         "(install_for_instrument for a missing package), then reconnect_instrument" % (name, why))
        for name, values in self._status.items():
            if name not in self.lab.instruments or not self.lab.instruments[name].enabled:
                continue
            card = self.lab.instruments[name].card
            held = self._status_held.get(name)   # not read now: its latest values, each with how old it is
            kept = self._kept(name) if held else {}
            # a set point's reading still away from safe is starred too: "B 0 T, B_actual 326.3 mT" had no star at all
            ramps = {s.readback: s for s in card.drives if s.readback and s.ramp == "instrument"}
            parts = []
            for pname, v in values.items():
                spec = card.params.get(pname)
                if spec is None:   # read under the card it had before (reconnected, changed, or added again)
                    continue
                if isinstance(v, str) and v.startswith("ERROR"):
                    parts.append("%s ERROR" % pname)
                    continue
                star = spec.is_drive and spec.distance(v) > 0 or pname in ramps and reading_away(ramps[pname], v)
                parts.append("%s %s%s%s" % (pname, spec.show(v), "*" if star else "",
                                            " (%s %s ago)" % (kept[pname][2], _dur(time.time() - kept[pname][1]))
                                            if pname in kept else ""))
            if held:
                lines.append("%s (not read now: %s; its latest values): %s" % (name, held, ", ".join(parts) or
                                                                               "none yet"))
            else:
                lines.append("%s: %s" % (name, ", ".join(parts)))
        return lines

    def _taken_out_lines(self, days: float = 7.0) -> List[str]:
        """The instruments taken out of the lab config in the last week and not back since, with when, by whom and
        why, from the lab's config history (configversions.py): an instrument gone from the lab is said, never only
        missing from the list (a field report's QICK board was gone after a reload, and nothing said how)."""
        if self.versions is None:
            return []
        try:
            entries = self.versions.history("lab.yaml", limit=100)
        except Exception:   # never a reason the look at the lab fails
            return []
        since = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - days * 86400))
        out: List[str] = []
        # one in the lab config again (put back, then left out or set aside: said so above) is no longer taken out
        said = set(((self.lab_info or {}).get("left_out") or {})) | set(self.lab.config.instruments)
        for e in entries:   # newest first
            if str(e.get("at") or "") < since:
                break
            for c in e.get("changes") or []:
                m = re.match(r"^(\S+) taken out of the lab$", str(c.get("text") or ""))
                name = m.group(1) if m else None
                if name is None or name in said or name in self.lab.instruments:
                    continue
                said.add(name)
                who = e.get("account") or e.get("by") or "someone"
                out.append("%s: taken out of the lab config on %s by %s%s; it isn't in the lab now (add_instrument, or "
                           "the person's Lab setup, puts it back)" % (
                               name, str(e.get("at") or "").replace("T", " ")[:16], who,
                               " (why: %s)" % e["why"] if e.get("why") else ""))
        return out

    def describe(self, instrument: str) -> str:
        """Its card and limits: nothing is sent to it, so it never waits for the lab."""
        return self.gate.describe(instrument)

    def _named_pair(self, instrument: str, parameter: str) -> Tuple[str, str]:
        """(instrument, parameter) of a setting named by the lab's own name (names:), given as either: get_value Vbg,
        or Vbg alone; as given otherwise."""
        names = self.lab.config.names
        for alias in (instrument, parameter):
            if alias in names and str(instrument) not in self.lab.instruments:
                instr, _, param = names[alias].partition(".")
                return instr, param
        return instrument, parameter

    def acquisition_s(self, instrument: str, parameter: str) -> float:
        """How long a reading of this may take by its own card: an acquisition's wait (a sweep, *OPC?); 0 for any
        other reading. get_value waits that long for it, rather than say the instrument doesn't answer."""
        try:
            instrument, parameter = self._named_pair(instrument, parameter)
            spec = self._spec("%s.%s" % (instrument, parameter))
        except Exception:
            return 0.0
        if spec is None or not (spec.acquires or spec.get_before):
            return 0.0
        return float(spec.wait_s or 0)

    def get(self, instrument: str, parameter: str) -> str:
        """get_value: read now, beside whatever else Kelvin does; while the work changing the lab uses the instrument
        (a run), its latest value instead, as a reading then could upset what the work does there."""
        self.last_active = time.monotonic()
        instrument, parameter = self._named_pair(instrument, parameter)
        inst = self.lab.instruments.get(instrument)
        if self._spec("%s.%s" % (instrument, parameter)) is None or inst is None or not inst.enabled:
            return self.gate.get(instrument, parameter).message   # refused, saying why; nothing is sent
        with self._reading(instrument) as why:
            if why is None:
                with self._asked(instrument, parameter):   # a Stop in this chat ends it
                    r = self.gate.get(instrument, parameter)
                if r.ok:
                    self._keep(instrument, {parameter: r.value}, "read")
                if r.ok and isinstance(r.value, list):
                    spec = self._spec(r.target)
                    with self._asked(instrument, parameter):
                        xs, x_unit = self._trace_axis(instrument, spec, len(r.value))
                    return "%s.%s: %s" % (instrument, parameter, trace_summary(spec, r.value, xs, x_unit))
                return r.message
        return self._not_read(instrument, parameter, why)

    def _trace_axis(self, instrument: str, spec: Any, n: int) -> Tuple[Optional[List[float]], str]:
        """A trace's x values as its instrument gives them now (its start and stop, its origin and step, or its own x
        trace: what a run records beside it), read through the gate, and their unit; (None, "") where they can't be
        had, and the trace's points are then said by number."""
        names = (spec.axis or spec.axis_step or ((spec.x_values,) if spec.x_values else ())) if spec else ()
        if not names or n < 1:
            return None, ""
        try:
            got = [self.gate.get(instrument, p) for p in names]
            if not all(g.ok for g in got):
                return None, ""
            own = self._spec("%s.%s" % (instrument, names[0]))
            unit = own.unit if own is not None else ""
            if spec.x_values:
                xs = [float(x) for x in got[0].value] if isinstance(got[0].value, list) else []
                return (xs, unit) if len(xs) == n else (None, "")
            a, b = float(got[0].value), float(got[1].value)
            if spec.axis:
                return [a + (b - a) * i / (n - 1 if n > 1 else 1) for i in range(n)], unit
            return [a + b * i for i in range(n)], unit
        except (TypeError, ValueError, IndexError):
            return None, ""

    def set(self, instrument: str, parameter: str, value: Any) -> str:
        return self._set(instrument, parameter, value)[0]

    def _set(self, instrument: str, parameter: str, value: Any) -> Tuple[str, Any]:
        """set's answer, with the gate's result (None: not sent, the lab busy or a Stop while it waited)."""
        chat = self.attribution.get("chat")   # the change goes on this chat's undo list (None: a client's)
        instrument, parameter = self._named_pair(instrument, parameter)
        got: Dict[str, Any] = {}

        def run() -> str:
            with self.gate.undoable(chat):
                got["result"] = self.gate.set(instrument, parameter, value)
                return got["result"].message
        said = self._do("setting %s.%s" % (instrument, parameter), run, stoppable=True, uses=[instrument])
        return said, got.get("result")

    def raw(self, instrument: str, command: str) -> str:
        chat = self.attribution.get("chat")

        def run() -> str:
            with self.gate.undoable(chat):
                return self.gate.raw(instrument, command).message
        return self._do("raw command to " + instrument, run, stoppable=True, uses=[instrument])

    def undo(self) -> str:
        """undo_last: this chat's own latest set_value or send_raw change, never a run's steps or another chat's."""
        chat = self.attribution.get("chat")
        return self._do("undo", lambda: self.gate.undo(chat).message, stoppable=True)

    # ------------------------------------------------------------------ where the data go (people only)

    DATA = ("runs", "reports", "events.jsonl")   # what a data folder holds; chats and settings stay with Kelvin

    @property
    def runs(self) -> RunFolders:
        """Every folder this person's runs are in: the data folder's runs/ and the chats' own folders."""
        return RunFolders(self.data_dir)

    def _store(self) -> RunStore:
        """Where runs are made: every run's record is made here (plans, the queue's scans, recipes' stages and
        scripts), and each one is noted in the person's library as it starts (_noted)."""
        return RunStore(self.data_dir / "runs", RunFolders(self.data_dir), noted=self._noted)

    @property
    def library(self) -> Library:
        """The person's library of scans and scripts (scanlibrary.py), in the data folder in use (it follows a
        change of folder or person)."""
        path = self.data_dir / "library.json"
        if getattr(self, "_library", None) is None or self._library.path != path:
            self._library = Library(path)
        return self._library

    def _noted(self, rec: Any, plan: Dict[str, Any]) -> None:
        """A run that starts, in the person's library: a plan by its text as the run keeps it (a scan run again with
        its settings restored, under the entry it ran again: its meta's library), a script by its file, with the
        values, arguments and Python of this run, and whose work it is (its meta's marks), which a run from the
        library keeps. Data imported from other programs are no run of anything. RunStore keeps whatever happens here
        from stopping the run."""
        if plan.get("imported"):
            return
        marks = self._whose_run(rec.meta, Path(rec.path).parent if rec.path else None)
        if plan.get("script"):
            self.library.note_script(plan["script"], rec.run_id, plan.get("params"), plan.get("args"),
                                     plan.get("python"), plan.get("sha256"), marks=marks,
                                     beside=rec.meta.get("beside"), module=plan.get("module"))
            return

        def unit(key: str) -> str:
            spec = self._spec(key)
            return spec.unit if spec is not None else ""
        from ..scanlibrary import summary
        self.library.note_plan(plan_text(plan), str(plan.get("plan") or "plan"), summary(plan, unit), rec.run_id,
                               marks=marks, under=rec.meta.get("library"))

    def _whose_run(self, meta: Dict[str, Any], folder: Optional[Path]) -> Dict[str, Any]:
        """Whose work a run is, as a queue item that runs it again files it (Item.whose): the project it was filed
        under, the chat that started it and the folder its runs go to (a chat's, not the data folder), and the marks of
        unshared work it kept (incognito, unshared, rules, confidential, unpublished; legacy: from before Kelvin noted
        them). A run of it again is never shared more than it."""
        out: Dict[str, Any] = {k: meta[k] for k in ("project", "chat", "rules") if meta.get(k)}
        out.update({k: True for k in ("incognito", "unshared", "confidential", "unpublished", "legacy") if meta.get(k)})
        try:
            if folder is not None and Path(folder).resolve() != (self.data_dir / "runs").resolve():
                out["folder"] = str(folder)
        except OSError:
            pass
        return out

    def data_summary(self) -> Dict[str, Any]:
        runs = self.data_dir / "runs"
        return {"path": str(self.data_dir), "runs": sum(1 for d in runs.iterdir() if d.is_dir()) if runs.exists() else 0,
                "reports": sum(1 for f in (self.data_dir / "reports").glob("*") if f.is_file())
                if (self.data_dir / "reports").exists() else 0,
                "elsewhere": sum(1 for d in self.runs.iterdir() if d.parent != runs)}   # in chats' own folders

    # what a data folder holds that follows it, with "Move what is saved now": each item of these folders (a run, a
    # report, a written sequence, a saved queue, a figure...), and these files. It moved runs, reports, sequences, the
    # record and the library only, so the notebook, the samples and the saved queues stayed behind while the answer
    # said nothing was kept back (audit 0.3.52, R15)
    DATA_FOLDERS = ("runs", "reports", "sequences", "notebook", "queues", "figures", "frames", "exports", "eln",
                    "python")
    # (watches.json keeps every lab's watches: this lab's are written into the new folder's after, the others' kept)
    DATA_FILES = ("events.jsonl", "library.json", "chains.json", "home.json", "sm-imports.json", "watches.json")

    def set_data_dir(self, path: Any, move: bool = False, by: str = "human") -> Dict[str, Any]:
        """Keep runs, the lab record (events.jsonl), reports and the rest of what Kelvin keeps for the person in
        another folder: a person's choice, from Settings. Refused while Kelvin is busy. With move, what is saved now
        goes along (_move_data), but nothing there is overwritten: what the new folder already has stays, and what it
        would replace stays where it was (kept); what can't be moved stays where it was, whole (failed). The mounted
        sample goes with the setup either way, so its protection holds after a restart (_carry_mounted)."""
        if not Path(str(path or "").strip()).expanduser().is_absolute():
            raise ValueError("give the folder's full path, such as D:\\Data\\Kelvin or /Users/me/Data/Kelvin")
        if not self.lock.acquire(blocking=False):
            raise RuntimeError("Kelvin is busy (%s); try again when it is idle" % (self.busy or "working"))
        try:
            if self.live and self.live.get("status") == "running":
                raise RuntimeError("a plan is running; change the data folder after it finishes")
            new = writable_folder(path)
            old = self.data_dir
            if new.resolve() == old.resolve():
                return dict(self.data_summary(), moved=0, kept=[], failed=[])
            moved, kept, failed = 0, [], []   # type: int, List[str], List[str]
            if move:
                self.gate.log.settle(2.0)   # the record's lines in its file before the file moves
                moved, kept, failed = self._move_data(old, new)
                for f in RunFolders(old).chat_folders():   # the chats' folders keep their runs; Kelvin still finds them
                    RunFolders(new).remember(f)
                if any(k.startswith("runs/") for k in kept + failed):   # runs that stayed are still found by their ids
                    RunFolders(new).remember(old / "runs")
                (old / RunFolders.INDEX).unlink(missing_ok=True)
            mounted_before = self._carry_mounted(old, new, move, failed)
            if not move or kept or failed:
                self.gate.log.write("data_folder", by=by, moved_to=str(new),
                                    note="what stays here was not moved" if move else "earlier data stay here")
            self.data_dir = new
            frames.FOLDER = new / "frames"
            pulses.use_folder(new / "sequences")
            self.queue.move_to(new / "queue.json")
            self._save_watches()
            self._save_alarms()
            self.events_path = new / "events.jsonl"
            self.gate.log = self._new_log()
            self.engine.store = self._store()
            self.gate.log.write("data_folder", by=by, previous=str(old), moved=moved, kept=len(kept),
                                failed=failed or None, mounted_before=mounted_before)
            self.tidy_later()
            return dict(self.data_summary(), moved=moved, kept=kept, failed=failed, previous=str(old))
        finally:
            self.lock.release()

    def _move_data(self, old: Path, new: Path) -> Tuple[int, List[str], List[str]]:
        """What the data folder old holds, moved into new (set_data_dir): (how many moved, what stayed because new
        has it already, what couldn't be moved and why). Each item on its own (move_item): one that fails leaves
        the others moving."""
        moved, kept, failed = 0, [], []   # type: int, List[str], List[str]
        staging = new / ".kelvin-moving"

        def one(rel: str, src: Path, dst: Path) -> bool:
            nonlocal moved
            if dst.exists():
                kept.append(rel)
                return False
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                failed.append("%s: %s" % (rel, e.strerror or e))
                return False
            why = move_item(src, dst, staging)
            if why:
                failed.append("%s: %s" % (rel, why))
                return False
            moved += 1
            return True
        files = list(self.DATA_FILES)
        if getattr(self, "lab_memory_dir", None) is None:   # a script's or a test's: the lab's memory and timings here
            files += ["timing.json", "lab-memory.json"]
        for name in files:
            if (old / name).exists() and one(name, old / name, new / name) and name == "events.jsonl":
                self._carry_end(old / name, new / name)
        # the samples' register with their pictures: the pictures go only with the register that names them
        register = (old / "samples.json").exists()
        with_register = not register or one("samples.json", old / "samples.json", new / "samples.json")
        for sub in self.DATA_FOLDERS + ("samples",):
            src = old / sub
            if not src.is_dir():
                continue
            if sub == "samples" and not with_register:
                kept.append("samples/ (the samples' pictures, with their register)")
                continue
            for item in sorted(src.iterdir()):
                one("%s/%s" % (sub, item.name), item, new / sub / item.name)
            try:
                src.rmdir()   # empty now; one that still holds something stays
            except OSError:
                pass
        try:
            staging.rmdir()
        except OSError:
            pass
        return moved, kept, failed

    def _carry_end(self, old: Path, new: Path) -> None:
        """The record's end kept outside it (eventlog.keep_end), for the record at its new place."""
        from ..eventlog import move_end
        where = self._ends_path()
        if where is not None:
            try:
                move_end(where, old, new)
            except OSError:
                pass

    def _carry_mounted(self, old: Path, new: Path, move: bool, failed: List[str]) -> Optional[str]:
        """The sample in the setup now, written into the new folder's mounted.json, whether what is saved moves or
        not: Kelvin reads it there at its next start, and without it the device's protection was gone after a
        restart, 12 V going to a ±6 V gate on an ordinary yes (audit 0.3.52, R9, R15). A record there of another
        sample, from when that folder was last in use, names a sample that isn't in the setup: it is replaced, and
        what it named is returned for the lab's record. With move, the old folder's record goes."""
        if not self.mounted:
            return None
        there, text = new / "mounted.json", json.dumps(self.mounted, indent=1)
        try:
            before = there.read_text(encoding="utf-8") if there.exists() else None
            if before != text:
                there.write_text(text, encoding="utf-8")
            if move:
                (old / "mounted.json").unlink(missing_ok=True)
        except OSError as e:
            failed.append("mounted.json: %s (mount the sample again there)" % (e.strerror or e))
            return None
        if before is None or before == text:
            return None
        try:
            named = json.loads(before)
        except ValueError:
            return "a record that isn't one"
        return str(named.get("device_name") or named.get("device") or "another sample") if isinstance(named, dict) \
            else "a record that isn't one"

    def _new_log(self, clock: Any = None) -> EventLog:
        return EventLog(self.events_path, clock or self.lab.clock, shared=self.shared_log, user=self.user,
                        whose=self._whose_now, actor=self._actor_now, ends=self._ends_path)

    def _ends_path(self) -> Optional[Path]:
        """Where each person's record's end is kept, outside their data folder (eventlog.keep_end): Kelvin's own
        folder; None in a script or a test that has none (nothing holds the end then)."""
        from ..eventlog import ENDS_FILE
        home = getattr(self, "home", None) or getattr(self, "lab_memory_dir", None)
        return Path(home) / ENDS_FILE if home else None

    def use_user(self, user: Optional[str], data_dir: Any, problem: Optional[str] = None) -> None:
        """Work for another person (None: nobody is signed in). Their data folder holds their runs, reports, record
        (events.jsonl), queue and mounted sample; the instruments, cards and the lab's instrument log are shared.
        Refused while a plan or the queue runs. Open approvals are declined and the approval mode goes back to
        asking: one person's yes is not another's."""
        new = Path(data_dir)
        new.mkdir(parents=True, exist_ok=True)
        held = self.lock.acquire(timeout=1.0)
        if not held and not self.setting_up:
            raise RuntimeError("Kelvin is busy (%s); try again when it is idle" % (self.busy or "working"))
        # held by the instrument setup (connecting, scanning, reading settings: minutes, at start): nobody's work is
        # running, so the person comes in at once; their sample's caps are written to the instruments once Kelvin is
        # idle, as after any switch (recheck below)
        try:
            if self.live and self.live.get("status") == "running":
                raise RuntimeError("A plan is running; wait for it to finish or stop it first.")
            if self.queue.state in ("running", "pausing"):
                raise RuntimeError("The queue is running; wait for it to finish or stop it first.")
            self.flush_reports()   # the last person's device and master reports, while their projects are known
            decline_all = getattr(self.approver, "decline_all", None)
            if decline_all:
                decline_all("signed out")
            if self.gate.auto:
                self.gate.auto = False
                self.gate.log.write("approval_mode", by="sign-in", mode="ask")
            if self.user:
                self.gate.log.write("signed_out", user=self.user)
            self.user = user
            self.data_dir = new
            frames.FOLDER = new / "frames"
            pulses.use_folder(new / "sequences")
            self.events_path = new / "events.jsonl"
            self.gate.log = self._new_log()
            self.engine.store = self._store()
            self.queue = ScanQueue(new / "queue.json")
            self._sample_now()   # first: their watches made for the sample compare with it
            self._restore_watches()   # theirs come back, and the ones watched now are kept for them too
            self._save_watches()
            was_on = self._restore_alarms(merge=True)   # theirs come back beside the lab's, never written over
            if was_on and self._incident_due:   # the restart's card, not made yet, says them
                self.alarms_before = list(self.alarms_before) + was_on
            self._save_alarms()
            self._apply_protection(recheck=True)
            self.attribution = {}
            self.data_problem = problem
            with self._live_lock:
                self.live = None
            if user:
                self.gate.log.write("signed_in", user=user, data=str(new))
            self.tidy_later()
        finally:
            if held:
                self.lock.release()

    @property
    def setting_up(self) -> bool:
        """The instrument setup is at work (autosetup.py: connecting, scanning, writing cards, reading settings)."""
        return self.setup_status.get("state") in SETUP_STEPS

    def where(self, request: ApprovalRequest) -> Optional[str]:
        """Where a request acts, for its card: SIMULATOR when every instrument it names is a simulated one, else
        REAL HARDWARE (a request asked on simulated instruments once looked just like one on real ones). None for a
        request that names no instrument (installing a package, saving a file)."""
        text = " ".join([request.title] + [str(i) for i in request.items])
        named = [inst for name, inst in self.lab.instruments.items()
                 if re.search(r"(?<![\w.])%s(?![\w])" % re.escape(name), text)]
        if not named:
            return None
        return "SIMULATOR" if all(inst.simulated for inst in named) else "REAL HARDWARE"

    def card_notes(self, request: ApprovalRequest) -> List[str]:
        """What a card adds about the real instruments it names: a calibration out of date, or on record for another
        serial number (profiles.card_lines). Never asks an instrument anything."""
        if self.home is None:
            return []
        from .. import profiles
        text = " ".join([request.title] + [str(i) for i in request.items])
        named = [name for name, inst in self.lab.instruments.items() if not inst.simulated
                 and re.search(r"(?<![\w.])%s(?![\w])" % re.escape(name), text)]
        return profiles.card_lines(self.home, named)

    def answer_with_fix(self, request_id: str, n: int, by: str = "human", channel: str = "portal",
                        device: Optional[str] = None) -> Dict[str, Any]:
        """A card's Fix it: the card declined first, saying what the person is fixing (nobody approves a card whose
        facts are about to change, and whoever asked hears to ask again), then the fix as the person's own set,
        through the gate like any other set (a card where it drives the sample harder), on a thread of its own once
        the declined work has let go of the lab. {ok, fix: its label}; ok False when the card is no longer open.
        ValueError: no such fix on it."""
        fixes = getattr(self.approver, "fixes_of", lambda _: [])(request_id)
        if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n < len(fixes):
            raise ValueError("this card has no such fix")
        fix = fixes[n]
        if not self.answer(request_id, False, by, channel, device, fix=str(fix.get("label") or "")):
            return {"ok": False, "fix": fix.get("label")}
        instr, _, param = str(fix.get("key") or "").partition(".")

        def go() -> None:
            with self.gate.acting_as(by):
                said = self.set(instr, param, fix.get("value"))
            self.notifier("info", "Fix it: %s" % fix.get("label"), said)
        threading.Thread(target=go, daemon=True, name="kelvin-fix-it").start()
        return {"ok": True, "fix": fix.get("label")}

    def answer(self, request_id: str, approve: bool, by: str = "human", channel: str = "portal",
               device: Optional[str] = None, approver: Any = None, pin: Any = None, fix: str = "") -> bool:
        """A person's answer to a request, kept with who they are: their account (the person signed in), where they
        answered (portal, phone, approval page) and the device, so the record and the reports never take a person's
        yes for the agent's. False when the request is no longer open. With roles, a trainee's yes needs an operator
        or the owner to confirm it (approver: {name, password}, or the owner's pin); PermissionError says why not.
        A no never does. fix: a no given to fix what the card found first (answer_with_fix), said with it."""
        who: Dict[str, Any] = {"account": self.user, "channel": channel, "device": device}
        if fix and not approve:
            who["fix"] = fix
        title = getattr(self.approver, "title_of", lambda _: None)(request_id)
        whose = getattr(self.approver, "whose_of", lambda _: None)(request_id)   # unshared work's: its own record
        # a request no longer open asks nothing (no password tried for nothing); one that can't tell, asks
        if approve and (title is not None or not hasattr(self.approver, "title_of")):
            vouched = self.vouched(approver, pin)
            if vouched:
                who["vouched"] = vouched
        try:
            ok = self.approver.answer(request_id, approve, by, who)
        except TypeError:   # an approver that takes no account of who
            ok = self.approver.answer(request_id, approve)
        if ok:
            self.gate.log.write("answer", by=by, request=title, answer="approved" if approve else "declined",
                                account=self.user, channel=channel, device=device, vouched=who.get("vouched"),
                                whose=whose, fix=who.get("fix"))
        return ok

    def stop(self, by: str = "human", note: str = "", report: bool = True) -> int:
        """A person's stop: decline open requests and stop the current ramp or plan. Drives stay where they are
        (a stopped plan still runs its own on_abort steps). The queue stops after the scan it ends, and a call still
        waiting for the lab is not run (_do). Takes no lock, so it never waits. Returns how many requests were
        declined. report: once the stopped work has finished its safe-stop steps, say what is left on (_after_stop)."""
        # the stop count first, then the cards open now: work asking one meanwhile sees the count (the approver's veto,
        # under the lock decline_all takes), so no card shows after a Stop. The other way round, a card added between
        # the two (behind the queue's lock, a moment on a slow share) stayed open after the Stop, holding the lab.
        # Who stopped is said with what it stopped (stop_said): stop_run's Stop read "a person pressed Stop" (Alex)
        self._press_stop(by)
        decline_all = getattr(self.approver, "decline_all", None)
        declined = decline_all("stop button") if decline_all else 0
        # a stop also stops the queue: nothing else starts after the stopped scan. Its state is set whether or not the
        # queue's lock comes at once (a holder of it may be reading a stalled data folder): the queue's loop takes the
        # stop count before it looks at the state, so an item it picks meanwhile sees this Stop and never starts
        took = self.queue.lock.acquire(timeout=0.1)
        try:
            stopping = self.queue.state in ("running", "pausing")
            if stopping:
                self.queue.state, self.queue.reason = "pausing", "stopped by %s" % actor_text(by)
        finally:
            if took:
                self.queue.lock.release()
        if stopping:   # its file after the Stop went out, on a thread of its own
            threading.Thread(target=self._save_queue, name="kelvin-queue-save", daemon=True).start()
        try:
            self.gate.log.write("stop", by=by, account=self.user, declined=declined, note=note or None)
        except Exception:   # the stop went out all the same; a record that can't be written has its own alarm
            pass
        if report:
            threading.Thread(target=self._after_stop, args=(by, self.gate.stop_generation), daemon=True,
                             name="kelvin-after-stop").start()
        return declined

    def _save_queue(self) -> None:
        try:
            with self.queue.lock:
                self.queue.save()
        except Exception:
            pass

    def stop_work(self, reason: str = "", by: str = "agent") -> str:
        """stop_run: the Stop button's stop (stop), when the person asks the agent for it in a chat, whichever chat or
        client started the work; it never waits for the lab. Says what it stopped."""
        live = self.live or {}
        run = live.get("status") == "running"
        what = self.held_by() if run or self.lock.owner()[0] is not None else None
        queue = self.queue.state in ("running", "pausing")
        declined = self.stop(by, note=" ".join(str(reason or "").split())[:200])
        idle = what is None and not queue and not declined
        lines = ["nothing to stop: no run, ramp, wait or queue was going"] if idle else []
        # said as it is, at once: work stuck on an instrument (an exchange that hasn't come back, a wait for a connection
        # another exchange has, for STUCK_S or more) hasn't stopped yet (a field test's stop_run said "stopped" of a run
        # that went on waiting on a hung GPIB bus); any other ends within moments
        still = None if idle else self.still_after_stop()
        ended = still is None
        if not ended:
            lines.append("asked %s to stop; it hasn't ended yet: %s. It ends as soon as that does%s" % (
                what or "the queue", "it waits for " + still if still else "it is finishing its safe-stop steps",
                "; a GPIB bus that hangs: clear_bus (it goes ahead beside the work); one that never answers: a "
                "restart of Kelvin" if still else ""))
        elif run:
            lines.append("stopped %s: it ends now, and the drives it touched go to safe (or hold where the lab config "
                         "says hold)" % what)
        elif what:
            lines.append("stopped %s: it ends now (a ramp stops where it is)" % what)
        if queue and ended:
            lines.append("the queue stops after the scan it is on; queue_start starts it again")
        if declined:
            lines.append("%d open approval request%s declined" % (declined, "" if declined == 1 else "s"))
        if self.lock.owner()[0] is None:   # what is left on, when nothing is still stopping: only looked at (a stop
            box: Dict[str, Any] = {}      # never waits, nor holds the lab for its report), STOP_LOOK_S at most: an
            look = threading.Thread(target=lambda: box.update(left=self.left_on(look=True)),   # instrument that
                                    name="kelvin-stop-look", daemon=True)   # doesn't answer once held the answer
            look.start()                                                    # its look's whole give-up
            look.join(STOP_LOOK_S)
            left = box.get("left")
            if left is None:
                lines.append("what is still on is being looked at (an instrument isn't answering at once): the record "
                             "says it in a moment, and lab_status; the person can press Bring to safe")
            elif left:
                lines.append("still on: %s (the person can press Bring to safe)" % ", ".join(left))
            elif not idle:
                lines.append("nothing is left on")
        else:
            lines.append("once it has stopped, lab_status says what is still on")
        return "; ".join(lines)

    def still_after_stop(self) -> Optional[str]:
        """After a Stop or a Skip: what the stopped work still waits for (an exchange with an instrument that hasn't
        come back for STUCK_S, or a wait for its connection), looked at again once the Stop has had a moment to land
        (STOP_SETTLE_S, only then); None when it ended or is ending. What stop_run, Skip and the portal's Stop say, so
        none of them says "stopped" of work that goes on waiting (a field test's did)."""
        still = self._still(STUCK_S)
        if still is not None:
            time.sleep(STOP_SETTLE_S)
            still = self._still(STUCK_S)
        return still

    def _still(self, older: float = 0.0) -> Optional[str]:
        """What the work that has the lab (or the queue's thread) does with an instrument now, in words, when it has
        for `older` seconds or more: an exchange that hasn't come back, or a wait for an instrument's connection, which
        another exchange has; None: nothing of the kind."""
        threads = [t for t in (self.lock.owner()[0], getattr(self._queue_thread, "ident", None)) if t]
        for inst in list(self.lab.instruments.values()):
            for t in threads:
                said = inst.doing(t, older)
                if said:
                    return said
        return None

    @contextlib.contextmanager
    def client_call(self, call: ClientCall) -> Iterator[None]:
        """This thread works for an MCP client's call (agent/server.py), so a cancel reaches what it does."""
        call.thread = threading.get_ident()
        call.chat = getattr(_VIEWER.get(), "chat", None)   # the server gives the thread the calling chat's viewer
        self._client.call = call
        try:
            yield
        finally:
            self._client.call = None

    def cancel_call(self, call: ClientCall) -> None:
        """The client cancelled a call, or went away: Kelvin does nothing more for it. What it asked a person for is
        declined (and anything it would ask), the ramp, run or wait it has the lab for stops as at a person's Stop,
        and a call still waiting for the lab is never run. Another call's work goes on. A portal chat's call is
        cancelled by a person's Stop of that chat (web/agent.py), and the record says so."""
        call.cancelled = True
        decline = getattr(self.approver, "decline_from", None)
        declined = decline(call.thread, ClientCall.CANCELLED) if decline and call.thread is not None else 0
        working = self._holder is call
        if working:   # who ended it, for whatever else this stop ends (stop_said): never a Stop pressed earlier
            self.abort("%s stopped a chat's call" % (self.user or "a person") if call.chat else
                       "the MCP client cancelled the call that had the lab")
        if declined or working:
            self.gate.log.write("call_cancelled", by="a person's Stop in a chat" if call.chat else "MCP client",
                                tool=call.tool, declined=declined, stopped=working)

    def health(self, instruments: Optional[List[str]] = None) -> str:
        """health_check, instrument by instrument, beside whatever else Kelvin does: one that the work changing the
        lab uses (a run, which checked it as it started) is not checked now, and says so."""
        self.last_active = time.monotonic()
        names = list(instruments) if instruments else [n for n, i in self.lab.instruments.items() if i.enabled]
        lines: List[str] = []
        for name in names:
            inst = self.lab.instruments.get(name)
            if inst is None or not inst.enabled:   # says why, sending nothing
                lines += [str(r) for r in self.engine.preflight([name], fresh=True)]
                continue
            with self._reading(name) as why:
                if why is None:   # asked for: always checks again
                    lines += [str(r) for r in self.engine.preflight([name], fresh=True)]
            if why is not None:
                lines.append("%s not checked now: %s" % (name, why))
        if not instruments:
            lines += ["%s disconnected from Kelvin (not checked)" % n for n in self.lab.switched_off]
            lines += ["%s not connected: %s" % kv for kv in self.lab.unavailable.items()]
        if self.home is not None:   # a calibration out of date or due soon: said, never a failure (profiles.py)
            from .. import profiles
            lines += profiles.calibration_notes(self.home, [n for n in names if n in self.lab.instruments
                                                            and not self.lab.instruments[n].simulated])
        return "\n".join(lines)

    def wait(self, seconds: float) -> str:
        seconds = max(0.0, min(float(seconds), MAX_WAIT_S))
        def run() -> str:
            stops, t0 = self.lab.stops.count, self.lab.clock.now()
            if not self.lab.stops.sleep(self.lab.clock, seconds, stops):   # a stop ends the wait: whose, said
                return "stopped after %s of %s: %s" % (_dur(self.lab.clock.now() - t0), _dur(seconds),
                                                       self.stop_said())
            return "waited %s" % _dur(seconds)
        return self._do("waiting", run, stoppable=True, uses=[])   # a wait uses no instrument: all can be read

    def validate(self, plan_text: str) -> str:
        """A plan checked as its run would be, and what its card would ask. With the lab free, against the
        instruments as they are; beside work that has it (a run, the queue), never waiting for it, against the latest
        values Kelvin has seen (_CheckGate), sending nothing: a field report's 43-hour log refused such checks."""
        def run(gate: Any = None) -> str:
            engine = self.engine if gate is None else RunEngine(gate)
            try:
                plan = self._plan(plan_text, named=True)
            except PlanError as e:
                return "invalid plan: %s" % e
            errors = engine.validate(plan)
            if errors:
                return "invalid plan: " + "; ".join(errors[:5])
            from ..forecast import Forecast
            forecast = Forecast(engine).plan(plan)   # as the run's own card: its setup actions, a draft's settings
            items, _, problems = engine.gate.plan_approval(engine.drive_values(plan), forecast=forecast)
            problems += engine.interlock_problems(plan)
            asked = forecast.asked + forecast.action_lines()
            lines = ["ok: %s, %s%s, instruments %s" % (plan.name, self.engine.shape(plan), forecast.duration(),
                                                      ", ".join(plan.requires))]
            lines += ["will be refused: " + p for p in problems]
            lines += ["needs approval: " + i for i in asked] or ["no approval needed (measurement only or inside the envelope)"]
            if asked:
                lines += ["also on its card: " + i for i in items[len(forecast.asked):] + forecast.closing()]
            try:   # what would leave its readings empty or lagging: said before it runs, as its card says it
                notes = engine.unexcited(plan, self._attribute(plan).get("chain")) + engine.lags(plan)
            except Exception:
                notes = []
            if gate is None:   # with the lab free: a set point elsewhere still on its way (a field coming down)
                notes += self._ramping_elsewhere(plan)
            lines += ["note: " + n for n in notes]
            return "\n".join(lines)

        def seen() -> str:
            return run(_CheckGate(self)) + ("\n(Kelvin is busy with %s, so this used the latest values it has seen; "
                                           "the run checks them as they are then.)" % self.held_by())
        owner = self.lock.owner()[0]
        if owner is not None and owner != threading.get_ident():
            return seen()
        said = self._do("validating plan", run)
        return seen() if said.startswith("not done: Kelvin is busy with") else said

    def simulate(self, plan_text: str) -> str:
        def run() -> str:
            try:
                plan = self._plan(plan_text, named=True)
            except PlanError as e:
                return "invalid plan: %s" % e
            report = self.engine.simulate(plan)
            self._dry_ran(plan_text, [] if report.ok else [report.message])
            lines = [report.message]
            lines += ["would ask: " + w.replace("\n", " | ") for w in report.would_ask]
            lines += self._preview(plan, report.rows)
            return "\n".join(lines)
        return self._do("dry run", run)

    def _dry_ran(self, text: str, failed: List[str]) -> None:
        """A dry run of this plan (or queue) just ran: what went wrong in it, if anything, for the real run's card."""
        key = " ".join(text.split())
        self._failed_dry_runs.pop(key, None)
        if failed:
            self._failed_dry_runs[key] = (time.strftime("%H:%M"), failed)
            while len(self._failed_dry_runs) > 20:
                self._failed_dry_runs.pop(next(iter(self._failed_dry_runs)))

    def _ramping_elsewhere(self, plan: Plan) -> List[str]:
        """For a run's card and validate_plan: set points on instruments the run doesn't use that are still on their way
        to where Kelvin set them (a field coming down after Bring to safe, 480 mT still to go, while a gate sweep's card
        said nothing of it). Each only looked at (left_on's looks): one that doesn't answer now, or whose bus is held,
        is left out, never waited for."""
        from ..gate import _unreachable
        from ..instrument import patience
        from ..lab import LOOK_S, not_now
        out: List[str] = []
        quiet: Dict[str, str] = {}
        for name, inst in list(self.lab.instruments.items()):
            if name in plan.requires or not inst.enabled:
                continue
            for spec in inst.card.drives:
                target = inst._last.get(spec.name)
                if spec.ramp != "instrument" or not spec.readback or not spec.numeric or \
                        not isinstance(target, (int, float)) or isinstance(target, bool) or \
                        (_unreachable(spec) and target <= spec.safe):
                    continue
                if not_now(inst) or self.lab._bus_held(inst, quiet):
                    break
                try:
                    with patience(LOOK_S):
                        if self.gate._switched_off(inst, spec):
                            continue   # nothing brings its reading there
                        there = inst.read(spec.readback)
                except Exception:
                    continue
                if isinstance(there, (int, float)) and not isinstance(there, bool) and \
                        abs(there - target) > max(spec.tol, 1e-12):
                    out.append("%s.%s is still on its way to %s%s (%s.%s %s now)" % (
                        name, spec.name, spec.show(target), ", its safe value" if spec.distance(target) == 0 else "",
                        name, spec.readback, inst.spec(spec.readback).show(there)))
        return ["Meanwhile, outside this run: " + "; ".join(out)] if out else []

    def _dry_run_note(self, text: str) -> List[str]:
        """For a run's card: its dry run that just went wrong, briefly."""
        found = self._failed_dry_runs.get(" ".join(text.split()))
        if not found:
            return []
        return ["Its dry run at %s did not go through: %s" % (found[0], "; ".join(found[1][:3]))]

    def run(self, plan_text: str, dry_run: bool = False) -> str:
        """run_plan. dry_run: only a rehearsal on the simulated lab, never followed by the real run."""
        if dry_run:
            return REHEARSAL % "run_plan" + "\n" + self.simulate(plan_text)
        return self._do("running plan", lambda: self._run_once(plan_text)[0], stoppable=True)

    def _run_once(self, plan_text: str, dry_run: bool = False) -> Tuple[str, Optional[RunReport]]:
        """One plan, run (the caller holds the lock): run_plan's answer, and the run's report (None: not run)."""
        try:
            plan = self._plan(plan_text, named=True)
        except PlanError as e:
            return "invalid plan: %s" % e, None
        meta = self._attribute(plan)
        if getattr(self, "_procedure_step", None):   # a procedure's step (run_procedure_step): kept with the run
            meta["procedure"] = dict(self._procedure_step)
        apart = meta.pop("_apart", "")
        before = (self.live or {}).get("run_id")
        try:
            with self._device_protection(meta) as held, \
                    self.lock.only(self._involved(self._uses(plan_text, plan.requires))):   # the rest stay readable
                report = self.engine.run(plan, dry_run=dry_run, meta=meta, folder=self.attribution.get("folder"),
                                         notes=self._dry_run_note(plan_text) + self._ramping_elsewhere(plan))
        except RunFolderError as e:   # nowhere to keep it: said in words, not a bare tool error (l09, l10)
            return "not run: %s" % e, None
        finally:   # one that ended on an error on its way out ends in the live view too, as a script's does
            if (self.live or {}).get("run_id") != before:
                self._live_ended((self.live or {}).get("run_id"))
        with self.lock.only([]):   # writing its report uses no instrument: all of them can be read meanwhile
            made = self._auto_report(report.run_id)
        if report.run_id:
            summary = (report.analysis or {}).get("assessment") or report.message
            self.tell("run", ("Run finished: " if report.status == "done" else "Run stopped: ") + plan.name,
                      summary[:300], self.unshared_work(meta))
        lines = list(held)
        if apart and report.run_id:
            lines.append("filed under %s without the mounted sample: %s" % (meta.get("project_name") or "General",
                                                                           apart))
        if report.dry_run is not None and report.status in ("done", "aborted"):
            lines.append(report.dry_run.message)
        lines.append(report.message)
        if report.status == "aborted":   # what it leaves on, as it stopped (a laser it didn't set once stayed on); only
            left = self.left_on(look=True)   # looked at: never behind a call the Stop left in a driver
            lines.append("still on: %s" % ", ".join(left) if left else "nothing is left on")
        if report.analysis:
            lines += self._analysis_lines(*self._said_result(report.run_id, report.analysis))
        else:
            lines += self._preview(plan, report.rows)
        lines += ["warning: " + w for w in report.warnings]
        if report.path:
            lines.append("saved in %s: run.h5 (every point, trace, setting and fit)%s" % (report.path, (
                " and %s (made automatically; use make_report only for another selection or wording)"
                % " and ".join(made)) if made else ""))
        if report.run_id and report.rows:
            lines.append("rows: get_run_data(run_id=%r)" % report.run_id)
        return "\n".join(lines), report

    # ------------------------------------------------------------------ recipes (recipes.py)

    def run_recipe(self, text: str, values: Optional[Dict[str, Any]] = None) -> str:
        """A recipe's stages in order, each run through the gate like run_plan, then checked on its data; values
        kept for later stages; retried with changed values when the recipe says so. Ends at a stage that does not
        pass, or a run that stops."""
        from .. import recipes
        try:
            recipe = recipes.parse(text)
            vals = recipes.start_values(recipe, values)
        except recipes.RecipeError as e:
            return "recipe not run: %s" % e

        def run() -> str:
            lines = ["recipe %s (%d stages), values: %s" % (recipe.name, len(recipe.stages), recipes.shown(vals))]
            for k, stage in enumerate(recipe.stages, 1):
                for attempt in range(stage.retries + 1):
                    try:
                        if attempt:
                            vals.update({name: recipes.calc(e, vals) for name, e in stage.retry.items()})
                        plan_text = recipes.render(stage.plan, vals)
                    except recipes.RecipeError as e:
                        lines.append("stopped at stage %s: %s" % (stage.name, e))
                        return "\n".join(lines)
                    self.busy = "recipe %s, stage %d of %d: %s%s" % (recipe.name, k, len(recipe.stages), stage.name,
                                                                     " (try %d)" % (attempt + 1) if attempt else "")
                    answer, report = self._run_once(plan_text)
                    if report is None or not report.run_id or report.status != "done":
                        why = answer.splitlines()[0] if answer else "not run"
                        lines.append("stopped at stage %s: %s" % (stage.name, why))
                        return "\n".join(lines)
                    try:
                        passed = bool(self.value_of(report.run_id, recipes.render(stage.passes, vals))) \
                            if stage.passes else True
                        if passed:
                            vals.update({name: self.value_of(report.run_id, recipes.render(e, vals))
                                         for name, e in stage.keep.items()})
                    except (ValueError, KeyError) as e:
                        lines.append("stopped at stage %s: run %s could not be checked: %s" % (
                            stage.name, report.run_id, e.args[0] if e.args else e))
                        return "\n".join(lines)
                    if passed:
                        lines.append("stage %s: run %s passed%s%s" % (
                            stage.name, report.run_id, " (%s)" % stage.passes if stage.passes else "",
                            "; kept " + recipes.shown({n: vals[n] for n in stage.keep}) if stage.keep else ""))
                        break
                    lines.append("stage %s: run %s did not pass %s (try %d of %d)" % (
                        stage.name, report.run_id, stage.passes, attempt + 1, stage.retries + 1))
                else:
                    lines.append("stopped: stage %s did not pass after %d %s; values: %s" % (
                        stage.name, stage.retries + 1, "try" if not stage.retries else "tries", recipes.shown(vals)))
                    return "\n".join(lines)
            lines.append("done; values: %s" % recipes.shown(vals))
            return "\n".join(lines)
        return self._do("running recipe %s" % recipe.name, run, stoppable=True)

    def check_recipe(self, text: str) -> Tuple[Optional[Any], str]:
        """(the recipe, "") when it is well formed and every instrument parameter its plans use is in this lab; else
        (None, what is wrong)."""
        from .. import recipes
        try:
            recipe = recipes.parse(text)
        except recipes.RecipeError as e:
            return None, str(e)
        known = dict(recipe.values)
        for s in recipe.stages:
            try:
                plan = self._plan(recipes.render(s.plan, dict(known, **{k: 1.0 for k in s.keep})), named=True)
            except (PlanError, recipes.RecipeError) as e:
                return None, "stage %s: %s" % (s.name, e)
            keys = [st.key for st in plan.setup] + [k for k, _ in plan.swept_settings()] + \
                ["%s.%s" % m for m in plan.measure] + ["%s.%s" % m for a in plan.axes for m in a.measure]
            for key in keys:
                if self._spec(key) is None:
                    return None, "stage %s: this lab has no %s" % (s.name, key)
            known.update({k: 1.0 for k in s.keep})
        return recipe, ""

    def value_of(self, run_id: str, expression: str) -> float:
        """One number from a run's columns (a recipe's checks and kept values). ValueError: not one number."""
        return self.quantity_of(run_id, expression)[0]

    def quantity_of(self, run_id: str, expression: str) -> Tuple[float, Optional[str]]:
        """One number from a run's columns and its unit, worked out as compute, fit_run and plot_runs work it out
        (datatools.Source.quantity: R_xx is a column, mean(x1 + x2) is in V). ValueError: not one number."""
        import numpy as np
        from ..datatools import Source, ToolError
        try:
            src = Source(self, run_id)
            if not src.table.n:
                raise ValueError("run %s has no data" % run_id)
            q = src.quantity(expression, per_point=False)
        except (KeyError, ToolError) as e:
            raise ValueError(e.args[0] if e.args else str(e))
        value = np.asarray(q.values, dtype=float)
        if value.ndim:
            raise ValueError("%s is not one number (it gives %d values)" % (expression, value.size))
        return float(value), q.unit

    @staticmethod
    def _analysis_lines(a: Dict[str, Any], kept: bool = True, key: str = "") -> List[str]:
        """The assessment, the next step and up to six rows' results, the one the assessment leads with among them,
        and how many more there are (a power sweep's 16 rows once showed six, without a word of the rest). kept: the
        run's own analysis, which query_runs lists row by row; else (a re-analysis, a model chosen) the rest are
        listed here in short, since query_runs holds the run's own, other numbers (a forced Gaussian's rows 7-12
        were in no tool's answer). key: its key result, as its reports and the digest give it (_said_result)."""
        lines = ["assessment: " + a["assessment"], "next: " + a["next"]] + (["key result: " + key] if key else [])
        told = [s for s in a["series"] if s["results"]]
        shown = told[:6]
        lead = next((s for s in told if s.get("lead")), None)
        if lead is not None and not any(s is lead for s in shown):
            shown = shown[:5] + [lead]

        def label(s: Dict[str, Any]) -> str:   # a reading its chain names by its name: "lockin.X [peak]: height 8.72
            # kΩ" mixed the raw column with the converted unit (Mei)
            return (s.get("name") or s["y"]) + (" (" + s["group"] + ")" if s.get("group") else "")
        for s in shown:
            lines.append("%s [%s]: %s" % (label(s), s["kind"], "; ".join("%s %s" % (r["name"], r["value"])
                                                                        for r in s["results"][:5])))
        more = [s for s in told if not any(s is t for t in shown)]
        if more and kept:
            lines.append("… and %d more rows (query_runs lists each row's results)" % len(more))
        elif more:
            lines.append("… and %d more rows of this analysis (query_runs lists the run's own, not these):" % len(more))
            for s in more[:24]:
                lines.append("  %s [%s]: %s" % (label(s), s["kind"], "; ".join("%s %s" % (r["name"], r["value"])
                                                                             for r in s["results"][:2])))
            if len(more) > 24:
                lines.append("  … and %d more (column: one column at a time)" % (len(more) - 24))
        return lines

    def _said_result(self, run_id: Optional[str], a: Dict[str, Any],
                     kept: bool = True) -> Tuple[Dict[str, Any], bool, str]:
        """_analysis_lines' arguments for an analysis of a run: its next step as the fits kept with it leave it (a run
        with two fits kept still said 'fit them (fit_run)': Kenji, round 3), and the run's key result as its record
        gives it (reports.result: the same the reports and the digest give). kept: a is the run's own analysis; else
        a re-analysis not kept with it, whose own numbers are listed but never its key result (Erik's Rabi asked of
        counter.signal said 'key result: counter.signal varies non-monotonically', not its π time: round 4). Where a fit
        a person kept or accepted heads the run's own analysis, its assessment is the reports' Result (RunResult.told):
        the chat, the portal's Analysis pane and its Runs view say it as the reports do (review: the pane said the
        superseded doublet and 'fit them' beside the accepted line)."""
        from ..reports.result import AUTO, next_of, of_run
        try:
            d = self._run_dir(run_id) if run_id else None
            res = of_run(d, self.lab, analysis=a if kept else None) if d is not None else None
            step = res.next if kept or res is None else next_of(d, a)
        except Exception:   # a run that can't be read now: the analysis as it is
            res, step = None, ""
        if res is None:
            return a, kept, ""
        said = dict(a, next=step or a.get("next", ""))
        if kept and res.headline is not None and res.headline.source != AUTO:
            said["assessment"] = res.told
        return said, kept, res.key_result()

    def run_analysis(self, run_id: str, analysis: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """A run's own analysis as the portal shows it (its Analysis pane, its Runs view): its assessment and next step
        as the run's result now gives them (_said_result), the fits kept and accepted since included."""
        if not isinstance(analysis, dict) or not analysis:
            return analysis
        return self._said_result(run_id, analysis)[0]

    def analyze(self, run_id: str, column: Optional[str] = None, model: Optional[str] = None,
                accept: bool = False, by: str = "agent") -> str:
        """Re-analyse a recorded run, optionally one column and/or with a chosen fit model. accept: keep these fits
        as the run's (in run.h5), and its scan report shows them."""
        from .. import fitting
        from ..analysis import MODELS, analyze_run, card_readbacks, dark, guard_columns, guarding
        from ..chain import derived_readings
        if model and model not in MODELS and model not in ("linear", "quadratic"):
            if fitting.ALIASES.get(model, model) in fitting.MODELS:   # fit_run's own (exp_irf...): its kept fit
                return self._fit_run_result(run_id, fitting.ALIASES.get(model, model), column, accept, by)
            named = self._kept_fit_named(run_id, model)   # a fit kept with fit_run, by its name or its expression
            if named is not None:
                return self._accept_kept(run_id, named, accept, by)
            return "unknown model %r (choose: linear, quadratic, %s; or any of fit_run's: %s; or a fit kept with the " \
                   "run, by its name)" % (model, ", ".join(MODELS), ", ".join(fitting.MODELS))
        try:
            rec = rundata.load(self._run_dir(run_id))
            rows, meta = [r for r in rec.rows if not r.get("stabilizing")], rec.meta   # as the run analysed them
            cols = self._columns(rec)
        except (KeyError, OSError, ValueError, PlanError) as e:
            return "cannot analyse %s: %s" % (run_id, e)
        derive = derived_readings(meta.get("chain"), meta.get("setup"), rec.snapshots.get("start"), cols["measures"])
        given, column = column, {d[1]: k for k, d in derive.items()}.get(column, column)   # R_xx: the reading its
        if column and column not in [m["key"] for m in cols["measures"]]:                  # chain names so
            return "unknown column %r (have: %s)" % (column, ", ".join(
                [m["key"] for m in cols["measures"]] + [d[1] for d in derive.values()]))
        refused = self._kept_elsewhere(run_id, model, [column, given]) if accept and model and column else ""
        if refused:   # fit_run keeps these models too: never this column quietly for a fit kept on an average of it
            return refused
        commands = self._run_dir(run_id) / "commands.jsonl"   # a lab script's: what it set and read
        driven, read, set_values = self._script_commands(commands) if commands.is_file() else ({}, {}, {})
        if commands.is_file() and not meta.get("guarding"):
            which: Dict[str, str] = {}
            guarded = guard_columns(self.gate, driven, read, rows, cols["measures"], which)
            if guarded:   # a lab script's run of before it kept them: its columns that guard what it drove, and what
                found = guarding(self.gate.lab, driven)   # each guards
                meta = dict(meta, guards=meta.get("guards") or guarded,
                            guarding={c: found[k] for c, k in which.items() if k in found})
        elif meta.get("guards") and not meta.get("guarding"):   # a run of before Kelvin kept what each guards
            meta = dict(meta, guarding=guarding(self.gate.lab))
        unlit = dark(self.gate, cols["axes"] + cols.get("set", []), meta.get("setup"), rec.snapshots.get("start"),
                     meta.get("chain"), [m["key"] for m in cols["measures"]] + list(read), set_values)
        if unlit:
            meta = dict(meta, dark=unlit)
        if not meta.get("imported"):   # the run of the same measurement before it: did averaging longer help? (context)
            from ..context import previous_run
            folder = self._run_dir(run_id)   # (one this viewer, and every reader of this run, may see)
            before = previous_run(folder.parent, folder.name, cols["axes"], cols["measures"], rec.meta, rec.plan_text,
                                  self.may_see)
            if before:
                meta = dict(meta, previous=before)
        a = analyze_run(rows, cols["axes"], cols["measures"], meta, force=model,
                        only=column, derive=derive, moved=cols.get("set"),
                        readbacks={} if meta.get("imported") else card_readbacks(self.gate.lab, cols["measures"]))
        # kept first: the key result said is the run's as it now stands, the one just accepted
        accepted = self._accept_fit(run_id, rec.analysis or {}, a, model, by) if accept else ""
        lines = ["%s: %d rows" % (run_id, len(rows))] + self._analysis_lines(*self._said_result(run_id, a, False))
        return "\n".join(lines + ([accepted] if accepted else []))

    def _fit_run_result(self, run_id: str, model: str, column: Optional[str], accept: bool, by: str) -> str:
        """analyze_run with one of fit_run's models (exp_irf, biexp_irf, graphene...), which the automatic analysis
        doesn't fit: the run's newest fit of that model kept with it (fit_run), else one fitted now with fit_run's
        defaults (x: the innermost axis, y: column or the first reading); with accept, that fit becomes the run's
        result, its parameters in the run's analysis (what reports, the catalog and the digest headline: tau first for
        an exp_irf), the fit itself marked accepted. Kenji: fit_run said "analyze_run with accept makes a fit the run's
        result", and analyze_run answered "unknown model 'exp_irf'" (round 3)."""
        from .. import datatools, fitting
        try:
            folder = self._run_dir(run_id)
            rec = rundata.load(folder, with_rows=False)
        except (KeyError, OSError, ValueError) as e:
            return "cannot analyse %s: %s" % (run_id, e)

        def newest() -> Optional[Dict[str, Any]]:
            try:
                return next((f for f in reversed(fitting.stored(folder, with_data=True)) if f.get("model") == model
                             and not f.get("failed") and (not column or (f.get("spec") or {}).get("y") == column)),
                            None)
            except Exception:   # no h5py, or its fits can't be read now
                return None
        lines: List[str] = []
        kept = newest()
        refused = self._kept_elsewhere(run_id, model, [column] if column else []) if kept is None and accept else ""
        if refused:
            return refused
        if kept is None:
            try:
                # kept unless it failed (keep None, as fit_run's own): a failed fit is kept only when a person asks
                _, text = datatools.fit_run(self, run_id, model, "", column or "", "", None, None, None, None, None,
                                            None, "", "%s result" % model if accept else "", None if accept else False,
                                            None, None, "", "")
            except datatools.ToolError as e:
                return "not fitted: %s" % e
            lines.append(text)
            kept = newest() if accept else None
        else:
            lines.append("%s: the fit kept as “%s” (%s, kept %s)" % (run_id, kept.get("name"), model,
                                                                      str(kept.get("stored") or "")[:16]))
        if not accept:
            return "\n".join(lines + ["not kept as the run's result: analyze_run with accept: true makes it so"])
        if kept is None:
            return "\n".join(lines + ["nothing kept as the run's result: the fit failed or couldn't be kept"])
        series = self._fit_as_series(kept, fitting)
        lines.append(self._accept_fit(run_id, rec.analysis or {}, {"series": [series]}, model, by,
                                      accepted_fit={"name": kept.get("name"), "model": model, "y": series["y"]}))
        return "\n".join(lines)

    def _kept_elsewhere(self, run_id: str, model: str, columns: Sequence[str]) -> str:
        """An accept of one column (columns: its names, as given and as the run keeps it) with a model a fit kept with
        the run (fit_run) is of, where none of that model is kept on that column but some are on another y: never a
        silent fit of the column for the fit kept on an expression of it (Kenji's scan 1 accepted for his average's
        fit: round 4), whether the model is one of fit_run's or of the automatic analysis' too (exponential,
        lorentzian: review). The refusal, naming the fits kept and how to accept one; "" where it goes ahead."""
        from .. import fitting
        model = fitting.ALIASES.get(model, model)
        column = next((c for c in columns if c), "")
        if not column or model not in fitting.MODELS:
            return ""
        try:
            kept = [f for f in fitting.stored(self._run_dir(run_id)) if f.get("model") == model and not f.get("failed")]
        except Exception:   # no h5py, or its fits can't be read now
            return ""
        if not kept or any((f.get("spec") or {}).get("y") in columns for f in kept):
            return ""
        return ("not accepted: no %s fit of %s is kept with %s; kept: %s. To make one of those the run's result: "
                "analyze_run with model: its name and accept: true; to fit %s alone, fit_run it first and accept that "
                "by its name" % (model, column, run_id, "; ".join(
                    "“%s” of %s" % (f.get("name"), (f.get("spec") or {}).get("y")) for f in kept[-4:]), column))

    def _kept_fit_named(self, run_id: str, name: str) -> Optional[Dict[str, Any]]:
        """The newest fit kept with the run (fit_run) by its name, or by its expression as written (spaces aside): what
        analyze_run accepts as the run's result. Lucas's 'saturation_poisson' and its 'Isat*x/(x+Psat) + k*x' were an
        'unknown model' (round 4)."""
        from .. import fitting
        try:
            kept = list(reversed(fitting.stored(self._run_dir(run_id), with_data=True)))
        except Exception:   # no run, no h5py, or its fits can't be read now: no fit by that name
            return None
        bare = re.sub(r"\s+", "", str(name or ""))
        for f in kept:
            spec = f.get("spec") if isinstance(f.get("spec"), dict) else {}
            if f.get("failed"):
                continue
            if f.get("name") == name or (f.get("model") == "expression" and bare and bare == re.sub(
                    r"\s+", "", str(f.get("formula") or spec.get("model") or ""))):
                return f
        return None

    def _accept_kept(self, run_id: str, kept: Dict[str, Any], accept: bool, by: str) -> str:
        """analyze_run with a fit kept with the run (_kept_fit_named): with accept, that fit is the run's result, its
        parameters in the run's analysis and the fit marked accepted, as _fit_run_result makes a fit_run model's."""
        from .. import fitting
        head = "%s: the fit kept as “%s” (%s, kept %s)" % (run_id, kept.get("name"), kept.get("model"),
                                                          str(kept.get("stored") or "")[:16])
        if not accept:
            return head + "\nnot kept as the run's result: analyze_run with accept: true makes it so"
        try:
            rec = rundata.load(self._run_dir(run_id), with_rows=False)
        except (KeyError, OSError, ValueError) as e:
            return "cannot analyse %s: %s" % (run_id, e)
        series = self._fit_as_series(kept, fitting)
        model = str(kept.get("model") or "fit")
        return "\n".join([head, self._accept_fit(run_id, rec.analysis or {}, {"series": [series]}, model, by,
                                                 accepted_fit={"name": kept.get("name"), "model": model,
                                                               "y": series["y"]})])

    @staticmethod
    def _fit_as_series(f: Dict[str, Any], fitting: Any) -> Dict[str, Any]:
        """A kept fit as a series of the run's analysis, so every path that reads a run's results (reports, the catalog,
        the digest, query_runs) has its parameters: the one it is for first (collect.kept_lead: tau), each with its
        error and unit, what it warns of as its flags and its warnings, which go beside its numbers where they head a
        report or the digest (collect.results_tables: an accepted exp_irf's tau headed without its warning)."""
        from ..analysis import _fmt_pm, _numeric
        from ..reports.collect import kept_lead, kept_numbers
        spec = f.get("spec") if isinstance(f.get("spec"), dict) else {}
        found = []
        for p, v, e, u, held in kept_numbers(f):   # as its kept table reads them: in µV, never 'uV'
            found.append({"name": p + (" (held)" if held else ""), "value": _fmt_pm(v, e, u), **_numeric(v, e, u)})
        for g in f.get("given") or []:   # what its results rest on, never fitted (a resonator's line_dB): as kept_table
            if isinstance(g, dict) and g.get("name"):
                u = str(g.get("unit") or "")
                found.append({"name": "%s (given)" % g["name"], "value": _fmt_pm(g.get("value"), None, u),
                              **_numeric(g.get("value"), None, u)})
        lead = kept_lead(f)
        found.sort(key=lambda r: r["name"] != lead)   # stable: the parameter it is for first
        try:
            fx, fy = fitting.kept_curve(f)
        except Exception:   # its numbers stand without the curve
            fx, fy = [], []
        y, x = str(spec.get("y") or f.get("name") or "y"), str(spec.get("x") or "x")
        warns = [str(w) for w in f.get("warnings") or [] if w]
        return {"x": x, "y": y, "kind": str(f.get("model") or "fit"), "results": found, "flags": warns,
                "warnings": list(warns),
                "fit": {"model": str(f.get("model") or ""), "r2": f.get("r2"), "x": fx, "y": fy,
                        "name": str(f.get("name") or "")},
                "summary": "%s: %s fit “%s”, %s" % (y, f.get("model"), f.get("name"),
                                                    "; ".join("%s %s" % (r["name"], r["value"]) for r in found[:3]))}

    @staticmethod
    def _script_commands(path: Path) -> Tuple[Dict[str, None], Dict[str, List[Any]], Dict[str, List[Any]]]:
        """What a lab script's commands.jsonl says it did: the settings it set ({key: None}), what it read ({key: its
        values}) and each value it set ({key: [values]}), for a re-analysis (analysis.guard_columns, analysis.dark)."""
        driven: Dict[str, None] = {}
        read: Dict[str, List[Any]] = {}
        values: Dict[str, List[Any]] = {}
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(e, dict) or not e.get("ok") or not isinstance(e.get("key"), str):
                        continue
                    if e.get("action") in ("set", "no-change"):
                        driven[e["key"]] = None
                        values.setdefault(e["key"], []).append(e.get("value"))
                    elif e.get("action") == "read":
                        read.setdefault(e["key"], []).append(e.get("value"))
        except OSError:
            pass
        return driven, read, values

    @staticmethod
    def _accepted_headline(kept: Dict[str, Any], new: Dict[str, Any], fresh: List[Dict[str, Any]]
                           ) -> Optional[Dict[str, Any]]:
        """The run's headline once a person keeps a fit (the results workstream builds the run's result from it): where
        the fit kept is of the reading the run leads with (or of the one its headline was), the new analysis' own
        headline of that reading, else the kept fit's first number (an accepted fit_run's tau), marked accepted; never
        the automatic one beside it (a Lorentzian kept where the automatic analysis had said "ambiguous", no headline,
        kept none). A fit of another reading leaves the headline as it was."""
        old = kept.get("headline") if isinstance(kept.get("headline"), dict) else None
        names = {s.get("y") for s in fresh} | {s.get("name") for s in fresh if s.get("name")}
        lead = next((s for s in kept.get("series") or [] if s.get("lead")), None)
        leads = {lead.get("y"), lead.get("name")} - {None} if lead is not None else set()
        if not (names & leads or (old is not None and old.get("reading") in names) or not kept.get("series")):
            return old
        head = new.get("headline") if isinstance(new.get("headline"), dict) else None
        if head is not None and head.get("reading") in names:
            return dict(head, source="accepted")
        if "headline" in new:   # the re-analysis found none to stand on (no fit, ambiguous): none
            return None
        s = next((s for s in fresh if names & leads and ({s.get("y"), s.get("name")} & leads)), fresh[0])
        r = next((r for r in s.get("results") or [] if isinstance(r.get("num"), (int, float))), None)
        if r is None:
            return None
        return {"name": str(r.get("name")), "value": r["num"], "error": r.get("err"), "unit": r.get("unit") or "",
                "source": "accepted", "reading": s.get("name") or s.get("y"), "result": r.get("name"),
                "text": r.get("value")}

    def _accept_fit(self, run_id: str, kept: Dict[str, Any], new: Dict[str, Any], model: Optional[str],
                    by: str, accepted_fit: Optional[Dict[str, Any]] = None) -> str:
        """Keep a re-analysis's fits as the run's own: each of its series replaces the kept one for the same column
        (and group), marked accepted (by whom, for which person signed in, when, which model), in run.h5; then the
        run's scan report is written again, so it shows the fit that was accepted rather than the automatic one.
        accepted_fit: the fit kept with the run (fit_run) that is now its result ({name, model}); an automatic
        analysis's accept leaves none."""
        stamp = {"by": by, "account": self.user, "at": datetime.now().isoformat(timespec="seconds"),
                 "model": model or "chosen automatically"}
        fresh = [dict(s, accepted=stamp) for s in new.get("series") or [] if s.get("fit") or s.get("results")]
        if not fresh:
            return "nothing kept: this analysis fitted nothing to keep"
        done = {(s.get("y"), s.get("group")) for s in fresh}
        merged = dict(kept, series=[s for s in kept.get("series") or [] if (s.get("y"), s.get("group")) not in done]
                      + fresh)
        if accepted_fit:
            merged["accepted_fit"] = dict(accepted_fit, **stamp)
        elif isinstance(kept.get("accepted_fit"), dict) and kept["accepted_fit"].get("y") in {y for y, _ in done}:
            merged.pop("accepted_fit", None)   # another fit of its column is the result now
        if "headline" in kept or "headline" in new:
            merged["headline"] = self._accepted_headline(kept, new, fresh)
        if not kept.get("series"):
            merged.update(assessment=new.get("assessment", ""), next=new.get("next", ""))
        # what the accepted analysis said of the fit, and its next step: the reports' Result and What's next once it
        # heads (reports.result.of_run); the automatic ones stay as the analysis wrote them (Erik, round 4)
        merged.pop("accepted_said", None)
        if new.get("assessment"):
            merged["accepted_said"] = {"assessment": new.get("assessment"), "next": new.get("next", ""),
                                       "at": stamp["at"]}
        d = self._run_dir(run_id)
        if rundata.being_recorded(d):   # its record is the run's own until it ends, with the run's analysis last
            return "not kept: the run is still being measured; analyse it again with accept once it has finished"
        try:
            rundata.set_analysis(d, merged)
        except (OSError, ValueError) as e:
            return "not kept: %s" % e
        self.gate.log.write("fit_accepted", by=by, run=run_id, model=stamp["model"],
                            columns=sorted({str(s.get("y")) for s in fresh}))
        from ..datatools import _report_again   # its record's result, and its scan report where Kelvin keeps them
        return "kept as the run's fit (in run.h5)%s" % _report_again(self, run_id)

    def _preview(self, plan: Plan, rows: List[Dict[str, Any]]) -> List[str]:
        if not rows:
            return []
        axes = [a["key"] for a in self.engine.columns(plan)["axes"]]   # a ramp's is the reading it follows
        out = []
        for instr, param in plan.measure:
            key = "%s.%s" % (instr, param)
            spec = self._spec(key)
            vals = [(r[key], r) for r in rows if isinstance(r.get(key), (int, float)) and not isinstance(r.get(key), bool)]
            if not vals:
                if rows and isinstance(rows[0].get(key), list):
                    out.append("%s: %d traces of %d points (get_trace)" % (key, len(rows), len(rows[0][key])))
                continue
            lo = min(vals, key=lambda x: x[0])
            hi = max(vals, key=lambda x: x[0])
            where = lambda r: ", ".join("%s=%s" % (a, num(r[a])) for a in axes if a in r) or "row %d" % r["i"]
            out.append("%s: min %s at %s; max %s at %s" % (key, spec.show(lo[0]), where(lo[1]), spec.show(hi[0]), where(hi[1])))
        return out

    # ------------------------------------------------------------------ data

    def _run_dir(self, run_id: str) -> Path:
        """A run's folder; KeyError for none, and for a run of unshared work the viewer of this thread may not see
        (may_see): every tool that reads a run by its id comes here."""
        d = self.runs.find(run_id)
        if d is None:
            raise KeyError("no run %r (see list_runs)" % run_id)
        if _VIEWER.get() is not None and not self.may_see(self._run_marks(d)):
            raise KeyError("run %s is unshared work (another project's or chat's): it isn't shown here" % run_id)
        return d.resolve()

    def _rows(self, run_id: str) -> List[Dict[str, Any]]:
        try:
            return rundata.load(self._run_dir(run_id)).rows
        except KeyError:
            return []

    def _columns(self, rec: rundata.Recorded) -> Dict[str, List[Dict[str, str]]]:
        """A run's axes and readings with units: as it recorded them, else from its plan and this lab."""
        cols = rec.columns or {}
        if cols.get("axes") or cols.get("measures"):
            if all(c.get("unit") is not None for c in cols.get("axes", []) + cols.get("measures", [])):
                return cols
        return self.engine.columns(self._plan(rec.plan_text))

    def runs_index(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Most recent runs first: run_id, plan, status, points, planned_points, reason, and unshared for a run of
        unshared work; only the runs the viewer of this thread may see."""
        return self._runs_seen(limit)[0]

    def _runs_seen(self, limit: int) -> Tuple[List[Dict[str, Any]], int]:
        """runs_index, and how many runs of unshared work it left out on the way."""
        dirs = sorted(self.runs.iterdir(), key=lambda d: d.name, reverse=True)
        out: List[Dict[str, Any]] = []
        hidden = 0
        cache: Dict[Any, Any] = {}
        live = self.live_view(10 ** 9)
        for d in dirs:
            if len(out) >= limit:
                break
            entry: Dict[str, Any] = {"run_id": d.name, "plan": d.name.split("-", 2)[-1], "status": "unfinished"}
            began = rundata.started_at(d.name)
            if began is not None:
                entry["started_at"] = began   # the name says this computer's clock; a phone may be elsewhere
            meta: Dict[str, Any] = {}
            if live and live["run_id"] == d.name and live["status"] == "running":
                entry.update(status="running", points=live["done"], planned_points=live["total"])
                meta = self.running_meta
            else:
                try:   # its planned points as its reports count them: a ramp's recorded before never "51/1" (Okafor)
                    rec = rundata.load(d, with_rows=False)
                    meta = rec.meta
                    entry.update(status=meta.get("status") or "unfinished", points=meta.get("points"),
                                 planned_points=rundata.planned_of(meta, rec.plan_text), reason=meta.get("reason"))
                except (KeyError, OSError, ValueError):
                    pass
            if not self.may_see(meta, cache):
                hidden += 1
                continue
            if self.unshared_work(meta, cache):   # the portal marks it (the Analysis list)
                entry["unshared"] = True
            out.append(entry)
        return out, hidden

    def list_runs(self, limit: int = 10) -> str:
        lines = []
        runs, hidden = self._runs_seen(int(limit) if int(limit or 0) > 0 else 10)   # 0 or less: as if not given
        for r in runs:
            if r["status"] in ("unfinished", "running"):
                lines.append("%s: %s" % (r["run_id"], r["status"]))
            else:   # a script's points and an untimed ramp's have no planned count
                planned = "/%s" % r["planned_points"] if r.get("planned_points") else ""
                lines.append("%s: %s, %s%s points%s" % (r["run_id"], r["status"], r["points"], planned,
                                                         " (%s)" % r["reason"] if r.get("reason") else ""))
        if hidden:
            lines.append("(%s)" % not_shown(hidden))
        return "\n".join(lines) or "no runs yet"

    # ------------------------------------------------------------------ every run: kept as run.h5, in the catalog

    @property
    def catalog(self) -> "Catalog":
        """The catalog of the runs in the data folder in use (it follows a change of folder or person)."""
        from ..catalog import FILE, Catalog   # SQLite, only when a catalog is used
        path = self.data_dir / FILE
        if self._catalog is None or self._catalog.path != path:
            self._catalog = Catalog(path)
        return self._catalog

    def _running_id(self) -> Optional[str]:
        live = self.live_view(10 ** 9)
        return live["run_id"] if live and live["status"] == "running" else None

    def tidy_runs(self) -> Dict[str, int]:
        """Keep every run in the data folder as run.h5 and in the catalog: runs a crash or a power cut ended
        (status interrupted, with every point up to then) and runs from before run.h5 (their files move to legacy/
        in the run folder). Kelvin does this when it starts and when the data folder or the person changes, in the
        background. A run being recorded, by this Kelvin or another, is left alone."""
        with self._tidy_lock:
            return self._tidy_now()

    def _tidy_now(self) -> Dict[str, int]:
        """tidy_runs' work, its lock held by the caller."""
        from .. import integrity
        root = self.runs
        done = {"interrupted": 0, "upgraded": 0, "failed": 0, "sealed": 0}
        recorded: Optional[Dict[str, str]] = None   # the seals the record kept, read once one is needed
        for d in root.iterdir():
            try:
                if (d / rundata.RECORD).exists():
                    if rundata.being_recorded(d) or (rundata.closed(d) and not rundata.have_h5()):
                        continue
                    crashed = not rundata.closed(d)
                    rundata.finish(d)
                    self._log_seal(d, late=False)
                    done["interrupted"] += crashed
                    if crashed:
                        self.interrupted.append(d.name)
                elif rundata.have_h5() and (d / "data.jsonl").exists() and not (d / rundata.RUN_FILE).exists():
                    if rundata.upgrade(d, self._legacy_columns(d)):
                        done["upgraded"] += 1
                        self._log_seal(d, late=True)
                elif (rundata.have_h5() and (d / rundata.RUN_FILE).exists() and not (d / rundata.SEAL).exists()
                      and not self._running_id()):   # kept before seals: sealed now, saying it was late
                    if recorded is None:
                        recorded = self._recorded_seals()
                    if integrity.folder_name(d.name) in recorded:
                        # the record sealed it when it was kept: its seal file was deleted since. Sealing it again
                        # sealed whatever run.h5 holds now, and Verify then called a changed run unchanged (audit
                        # 0.3.52, D2); Verify compares it with the record's seal instead, and says the file is gone
                        continue
                    s = rundata.seal(d)
                    if s and s["new"]:
                        done["sealed"] += 1
                        self.gate.log.write("run_sealed", by="kelvin", run=d.name, sha256=s["sha256"],
                                            late=True)
            except Exception as e:   # that run stays as it is; the next start tries again
                done["failed"] += 1
                self.gate.log.write("run_not_kept", by="kelvin", run=d.name, error=str(e)[:300])
        running = self._running_id()
        try:   # the catalog is an index of the runs: one that can't be opened (locked, its share gone) is said and
            self.catalog.sync(root, skip=[running] if running else ())   # left, never the tidy's end
        except Exception as e:
            logging.getLogger("kelvin").warning("the runs' catalog could not be brought up to date: %s", e)
        if done["interrupted"] or done["upgraded"] or done["sealed"]:
            self.gate.log.write("runs_kept", by="kelvin", **done)
        self._tidied = True
        return done

    def _recorded_seals(self) -> Dict[str, str]:
        """The seals the record kept (integrity.recorded_seals): this person's record and the lab's instrument log."""
        from .. import integrity, provenance
        paths = [p for p in (Path(self.shared_log) if self.shared_log else None, self.events_path)
                 if p is not None and p.exists()]
        return integrity.recorded_seals(provenance.read_events(paths))

    def _log_seal(self, d: Path, late: bool) -> None:
        """A run kept here, as tidy_runs keeps it: its seal into the lab's record (run_sealed)."""
        digest = rundata.sealed(d)
        if digest:
            self.gate.log.write("run_sealed", by="kelvin", run=d.name, sha256=digest, late=late or None)

    def _record_ok(self, title: str, lines: List[str]) -> Optional[str]:
        """Kelvin's AI writing the lab's records (a step, a note, a sample, a procedure, an entry, an export): nobody
        is asked, as it drives nothing, unless the chat has read text that could be steering it since the person last
        wrote, from outside the lab or from the lab's own work (a record outlasts the chat): then the person answers.
        None when it may go ahead, else why not."""
        if not self._actor_now():
            return None   # a person, at the portal
        why = self.gate.outside_reason()
        if not why:
            return None
        request = ApprovalRequest(title, [x for x in lines if x] + ["Not approved by Kelvin itself: " + why])
        return None if self.gate.ask(request) else "declined: the person did not want it kept"

    def record_step(self, text: str, kind: str = "step", sample: str = "", values: Optional[Dict[str, Any]] = None,
                    at: str = "", who: str = "", procedure: str = "", step: str = "", deviation: str = "") -> str:
        """A step done by hand, or something seen at the bench, kept in the lab's record as the person says it
        (record_step): what (kind step or observation), on which sample (the mounted one unless named), the values
        that go with it, who did it (the person signed in unless they say who), and when it was done (at, when they
        say it was earlier: kept beside the time it was recorded). Drives nothing, so nobody is asked."""
        text = " ".join(str(text or "").split())[:2000]
        if not text:
            return "not recorded: say what was done or seen"
        kind = str(kind or "step").strip().lower()
        if kind not in ("step", "observation"):
            return "not recorded: kind is step (something done) or observation (something seen)"
        when = None
        if str(at or "").strip():
            from ..provenance import when as parse_when
            try:
                d = parse_when(str(at), datetime.now(), end=False)
            except ValueError:
                d = None
            if d is None:
                return "not recorded: %r is not a time (10:30, 2026-11-07 10:30, or a while ago such as 2h)" % at
            when = (d.astimezone().replace(tzinfo=None) if d.tzinfo else d).isoformat(timespec="seconds")
        dev_id, dev_name = self._chain_device(sample)
        m = self.mounted or {}
        project = m.get("project") if dev_id and dev_id == m.get("device") else None
        vals = {" ".join(str(k).split())[:60]: v for k, v in values.items()} if isinstance(values, dict) else {}
        of: Optional[Dict[str, Any]] = None
        if str(procedure or "").strip():
            from ..procedures import ProcedureBook, parse, step_of
            try:
                text_v, version = ProcedureBook(self._kelvin_dir() / "procedures").text(procedure)
                doc = parse(text_v)
                s = step_of(doc, step) if str(step or "").strip() else None
            except (KeyError, ValueError) as e:
                return "not recorded: %s" % (e.args[0] if e.args else e)
            if s is None:
                return "not recorded: name the step of %s (%s)" % (doc["procedure"], ", ".join(
                    str(x["name"]) for x in doc["steps"]))
            of = {"name": doc["procedure"], "version": version, "step": s["name"]}
        refused = self._record_ok("Keep this %s in the lab's record?" % kind, [text, dev_name and "on " + dev_name])
        if refused:
            return refused
        e = self.gate.log.write("step", by="agent" if self._actor_now() else "human", kind=kind, text=text, at=when,
                                who=" ".join(str(who or "").split())[:80] or self.user or None, device=dev_id,
                                device_name=dev_name or None, project=project, values=vals or None, procedure=of,
                                deviation=" ".join(str(deviation or "").split())[:500] or None)
        return "recorded %s at %s%s%s: %s%s" % (kind, (when or e["wall"])[11:16],
                                                " on %s" % dev_name if dev_name else "",
                                                " (%s v%d, step %s)" % (of["name"], of["version"], of["step"]) if of
                                                else "", text, "; deviation: %s" % deviation if deviation else "")

    # ------------------------------------------------------------------ procedures (procedures.py)

    def _procedures(self) -> Any:
        from ..procedures import ProcedureBook
        return ProcedureBook(self._kelvin_dir() / "procedures")

    def _kelvin_dir(self) -> Path:
        """Kelvin's own folder (the app's home, the MCP server's lab memory), else the data folder (a script)."""
        return Path(self.home or getattr(self, "lab_memory_dir", None) or self.data_dir)

    def save_procedure(self, text: str) -> str:
        """Keep a procedure (SOP) as its next version (procedures.py): an edit is a new version, every version kept.
        Drives nothing, so nobody is asked; its Kelvin steps' plans are checked and approved as they run."""
        from ..procedures import ProcedureError, outline
        refused = self._record_ok("Keep this procedure?", [str(text or "")[:600]])
        if refused:
            return refused
        try:
            doc, n, new = self._procedures().save(text, by="agent" if self._actor_now() else "human",
                                                  account=self.user, ai=self._actor_now())
        except ProcedureError as e:
            return "not kept: %s" % e
        if not new:
            return "procedure %s v%d already says that" % (doc["procedure"], n)
        warnings = []
        for s in doc["steps"]:
            if str(s["by"]).lower() == "kelvin":
                try:
                    self._plan(s["plan"], named=True)
                except Exception as e:   # the lab may change before it runs: said, kept all the same
                    warnings.append("step %s's plan doesn't check against this lab now: %s" % (s["name"], e))
        self.gate.log.write("procedure", by="agent" if self._actor_now() else "human", procedure=doc["procedure"],
                            version=n, steps=len(doc["steps"]))
        return "\n".join(["kept procedure %s v%d:" % (doc["procedure"], n)] + ["  " + x for x in outline(doc)]
                         + warnings)

    def procedures(self, name: str = "", version: int = 0) -> str:
        """The lab's procedures (each with its latest version), or one of them: its steps, and its versions with who
        wrote each and when."""
        from ..procedures import parse, outline
        book = self._procedures()
        if not str(name or "").strip():
            names = book.names()
            if not names:
                return "no procedures yet (save_procedure keeps one)"
            out = ["%d procedure%s:" % (len(names), "" if len(names) == 1 else "s")]
            for n in names:
                vs = book.versions(n)
                try:
                    doc = parse(book.text(n)[0])
                    out.append("  %s v%d: %s (%d steps)" % (doc["procedure"], vs[-1]["version"],
                                                            str(doc.get("description") or "").strip()[:120],
                                                            len(doc["steps"])))
                except (KeyError, ValueError):
                    continue
            return "\n".join(out)
        try:
            text, n = book.text(name, int(version or 0))
            doc = parse(text)
        except (KeyError, ValueError) as e:
            return "no procedure: %s" % (e.args[0] if e.args else e)
        vs = book.versions(name)
        out = ["procedure %s v%d%s" % (doc["procedure"], n, ": " + str(doc["description"]).strip()
                                       if doc.get("description") else "")]
        out += ["  " + x for x in outline(doc)]
        out.append("versions: " + "; ".join("v%d %s by %s" % (v["version"], str(v.get("at", ""))[:16].replace("T", " "),
                                                              done_by(v.get("by"), v.get("account"))) for v in vs))
        return "\n".join(out)

    def run_procedure_step(self, procedure: str, step: str, changes: Optional[Dict[str, Any]] = None) -> str:
        """Run one of Kelvin's steps of a procedure's latest version: its plan, through the gate like run_plan, with
        the person's changes (each kept as a deviation), the procedure, version and step in the run's meta, then its
        expect checked on the run's data."""
        from ..procedures import ProcedureError, parse, step_of, with_changes
        try:
            text, n = self._procedures().text(procedure)
            doc = parse(text)
            s = step_of(doc, step)
        except (KeyError, ValueError) as e:
            return "not run: %s" % (e.args[0] if e.args else e)
        if s["by"] != "kelvin":
            return ("not run: step %s of %s is done by hand: when the person has done it, record_step with procedure "
                    "and step" % (s["name"], doc["procedure"]))
        try:
            plan_text, deviations = with_changes(s["plan"], changes or {})
        except (ProcedureError, ValueError) as e:
            return "not run: %s" % e
        info = {"name": doc["procedure"], "version": n, "step": s["name"], "deviations": deviations or None}

        def go() -> Any:
            self._procedure_step = info
            try:
                return self._run_once(plan_text)
            finally:
                self._procedure_step = None
        out = self._do("running %s, step %s" % (doc["procedure"], s["name"]), go, stoppable=True)
        if not isinstance(out, tuple):
            return out
        answer, report = out
        check = None
        if report is not None and report.run_id and report.status == "done" and s.get("expect"):
            try:
                check = "passed" if bool(self.value_of(report.run_id, str(s["expect"]))) else "failed"
            except ValueError as e:
                check = "not checked (%s)" % e
        m = self.mounted or {}
        self.gate.log.write("procedure_step", by="agent" if self._actor_now() else "human", procedure=doc["procedure"],
                            version=n, step=s["name"], run=getattr(report, "run_id", None),
                            status=getattr(report, "status", None), check=check, deviations=deviations or None,
                            device_name=m.get("device_name"))
        head = "procedure %s v%d, step %s%s" % (doc["procedure"], n, s["name"],
                                                "; deviations: " + "; ".join(deviations) if deviations else "")
        tail = "check %s: %s" % (s["expect"], check) if check else ""
        return "\n".join(x for x in (head, answer, tail) if x)

    def procedure_status(self, procedure: str, sample: str = "") -> str:
        """Where a sample is in a procedure: each step done (when, by whom, its run and check, its deviations) or not
        yet, from the lab's record, and the next step. sample: default the mounted one; "all" for every sample."""
        from ..procedures import parse
        try:
            text, n = self._procedures().text(procedure)
            doc = parse(text)
        except (KeyError, ValueError) as e:
            return "no procedure: %s" % (e.args[0] if e.args else e)
        every = str(sample or "").strip().lower() == "all"
        _, name = (None, None) if every else self._chain_device(sample)
        done: Dict[str, List[str]] = {}
        for e in self.seen_events(self.gate.log.events()):
            if e.get("type") == "step" and isinstance(e.get("procedure"), dict) and \
                    str(e["procedure"].get("name", "")).lower() == str(doc["procedure"]).lower():
                dev, s_name = e.get("device_name"), str(e["procedure"].get("step"))
                said = "%s by %s: %s%s" % (str(e.get("at") or e.get("wall") or "")[:16].replace("T", " "),
                                          e.get("who") or e.get("by"), e.get("text"),
                                          "; deviation: %s" % e["deviation"] if e.get("deviation") else "")
            elif e.get("type") == "procedure_step" and str(e.get("procedure", "")).lower() == \
                    str(doc["procedure"]).lower():
                dev, s_name = e.get("device_name"), str(e.get("step"))
                said = "%s run %s %s%s%s" % (str(e.get("wall") or "")[:16].replace("T", " "), e.get("run") or "-",
                                             e.get("status") or "", ", check %s" % e["check"] if e.get("check") else "",
                                             "; deviations: " + "; ".join(e["deviations"]) if e.get("deviations")
                                             else "")
            else:
                continue
            if not every and name and str(dev or "").lower() != name.lower():
                continue
            done.setdefault(s_name.lower(), []).append(said + (" (%s)" % dev if every and dev else ""))
        out = ["procedure %s v%d%s:" % (doc["procedure"], n, ", for %s" % name if name else
                                         ", every sample" if every else "")]
        nxt = None
        for i, s in enumerate(doc["steps"], 1):
            got = done.get(str(s["name"]).lower())
            by = "by hand" if str(s["by"]).lower() == "hand" else "Kelvin"
            out.append("  %d %s (%s): %s" % (i, s["name"], by, "; ".join(got[-3:]) if got else "not yet"))
            if not got and nxt is None:
                nxt = "%s (%s)" % (s["name"], by)
        out.append("next: %s" % nxt if nxt else "every step done")
        return "\n".join(out)

    def annotate(self, run_id: str, text: str = "", flag: str = "", tags: Any = None, corrects: str = "",
                 by: str = "agent") -> str:
        """Keep a note on a run (runnotes.py): a flag (bad, check, key; none clears it), tags, a comment, or a
        correction of an earlier note (corrects: its id; the earlier note stays, shown as corrected)."""
        from ..datatools import ToolError, run_id_of
        try:
            d = self._run_dir(run_id_of(self, run_id))
        except (KeyError, ToolError) as e:
            return "not kept: %s" % (e.args[0] if e.args else e)
        refused = self._record_ok("Keep this note on run %s?" % d.name, [
            "flag %s" % flag if flag else "", "tags %s" % tags if tags else "", str(text or "")])
        if refused:
            return refused
        flag_was = runnotes.flag_of(runnotes.read(d))
        try:
            note = runnotes.add(d, by=by, text=text, flag=flag, tags=tags, corrects=corrects, account=self.user,
                                ai=self._actor_now())
        except ValueError as e:
            return "not kept: %s" % e
        self.gate.log.write("annotation", by=by, run=d.name, note=note["id"], flag=note.get("flag"),
                            tags=note.get("tags"), text=note.get("text"), corrects=note.get("corrects"))
        self.catalog.synced = 0.0   # find_runs sees it at once
        flag_now = runnotes.flag_of(runnotes.read(d))
        again = ""
        # its flag changes what heads its reports, set or cleared, a correction of the note that set it too: its
        # record's result and its scan report are written again, never left stale
        if flag or flag_now != flag_was:
            from ..datatools import _report_again
            again = _report_again(self, d.name)
            self._mark_dirty(d.name)
        return "kept on %s: %s%s%s" % (d.name, runnotes.line(note), "; flagged %s" % flag_now if flag_now else "",
                                       again)

    def _own_project(self) -> Optional[str]:
        """The project a new sample of this call is filed under: this thread's own work's (a queue item's), else the
        calling chat's (its viewer: a chat keeps samples beside the lab, while another chat's call may have it), else
        that of the work that has the lab."""
        mine = getattr(self._attributed, "value", None)
        if mine is not None:
            return mine.get("project")
        viewer = _VIEWER.get()
        return viewer.project if viewer is not None else self.attribution.get("project")

    def update_sample(self, sample: str = "", **fields: Any) -> str:
        """Keep what a LIMS keeps about a sample (samples.py): its kind, what it was made from (parent), its source,
        state, location, material and description, each change with who and when. sample: its name (default: the
        mounted one); a parent not kept yet is kept too. Drives nothing, so nobody is asked."""
        from ..samples import SampleBook, describe
        dev_id, name = self._chain_device(sample)
        if not name:
            return "not kept: name the sample (none is mounted)"
        book = SampleBook(self.data_dir)
        key, there = book.find(dev_id, name)
        if there and there.get("project") and not self.may_see({"project": there["project"]}):
            return "not kept: %s is unshared work (another project's)" % name
        m = self.mounted or {}
        project = there.get("project") if there else (m.get("project") if dev_id and dev_id == m.get("device")
                                                       else self._own_project())
        refused = self._record_ok("Keep this about sample %s?" % name, ["%s: %s" % kv for kv in fields.items() if kv[1]])
        if refused:
            return refused
        try:
            s, changed = book.update(dev_id, name, fields, by="agent" if self._actor_now() else "human",
                                     account=self.user, ai=self._actor_now(), project=project)
        except ValueError as e:
            return "not kept: %s" % e
        self.gate.log.write("sample", by="agent" if self._actor_now() else "human", sample=s["name"], device=dev_id,
                            changed={k: v[1] for k, v in changed.items()} or None, new=not there or None)
        away = self._not_mounted(dev_id, name) if str(fields.get("state") or "").strip().lower() == "mounted" else ""
        return "kept: %s%s" % (describe(s, book.lineage(s["name"]), book.children(s["name"])),
                               "\nnote: its state is a note; " + away if away else "")

    def add_sample_picture(self, sample: str, data: bytes, ext: str, caption: str = "", source: str = "",
                           device_id: Optional[str] = None) -> str:
        """Keep a picture with a sample (samples.py): a photo of the chip, a micrograph, the bonding. sample: its
        name (default: the mounted one); device_id: a project device's, when the portal names it. Its SHA-256 goes
        into the sample's record and the lab's record; the file is kept read-only and never changed."""
        from ..samples import SampleBook
        if device_id:
            dev_id, name = device_id, " ".join(str(sample or "").split())
        else:
            dev_id, name = self._chain_device(sample)
        if not name:
            return "not kept: name the sample (none is mounted)"
        book = SampleBook(self.data_dir)
        _, there = book.find(dev_id, name)
        if there and there.get("project") and not self.may_see({"project": there["project"]}):
            return "not kept: %s is unshared work (another project's)" % name
        refused = self._record_ok("Keep this picture with sample %s?" % name, [caption, source])
        if refused:
            return refused
        m = self.mounted or {}
        project = there.get("project") if there else (m.get("project") if dev_id and dev_id == m.get("device")
                                                       else self._own_project())
        by = "agent" if self._actor_now() else "human"
        try:
            pic = book.add_picture(dev_id, name, data, ext, caption, source, by, account=self.user,
                                   ai=self._actor_now(), project=project)
        except ValueError as e:
            return "not kept: %s" % e
        self.gate.log.write("sample_picture", by=by, sample=name, device=dev_id, file=pic["file"],
                            sha256=pic["sha256"], caption=pic.get("caption"), source=source or None)
        return "kept a picture of %s%s (%s, %.0f kB)" % (name, ": " + pic["caption"] if pic.get("caption") else "",
                                                          pic["file"], pic["bytes"] / 1024)

    def sample_pictures(self, sample: str = "", last: int = 3, device_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """A sample's pictures, newest first, each {file, caption, at, by, mime, shown (a browser or model shows
        it), path}; [] for none, or a sample the viewer of this thread may not see."""
        from ..samples import PICTURES, SHOWN, SampleBook
        dev_id, name = (device_id, sample) if device_id else self._chain_device(sample)
        if not name:
            return []
        book = SampleBook(self.data_dir)
        key, s = book.find(dev_id, name)
        if not s or (s.get("project") and not self.may_see({"project": s["project"]})):
            return []
        out = []
        for p in reversed(s.get("pictures") or []):
            ext = p["file"].rsplit(".", 1)[-1].lower()
            out.append(dict(p, mime=PICTURES.get(ext, "application/octet-stream"), shown=ext in SHOWN,
                            path=str(book.folder_of(key) / p["file"])))
        return out[:max(0, int(last))] if last else out

    def sample_history(self, sample: str = "", limit: int = 40) -> str:
        """A sample's page: what it is (samples.py), its lineage and what was made from it, whether it is mounted,
        and its timeline from what Kelvin keeps: changes to it, mounts, steps by hand and observations, its runs
        (with flags and tags) and the cool-downs and warm-ups their temperatures show."""
        from ..samples import SampleBook, describe, thermal_cycles
        dev_id, name = self._chain_device(sample)
        if not name:
            return "no sample named, and none is mounted"
        book = SampleBook(self.data_dir)
        _, s = book.find(dev_id, name)
        if s and s.get("project") and not self.may_see({"project": s["project"]}):
            return "%s is unshared work (another project's): not shown here" % name
        s = s or {"name": name}
        lines = [describe(s, book.lineage(s["name"]), book.children(s["name"]))]
        m = self.mounted or {}
        if m and (dev_id and dev_id == m.get("device") or str(m.get("device_name", "")).lower() == name.lower()):
            lines.append("mounted in %s now" % (self.lab.config.name or "this lab"))
        timeline: List[Tuple[str, str]] = []
        for c in s.get("changes") or []:
            said = ", ".join(("picture added: %s" % v[1]) if k == "picture" else
                             "%s %s" % (k, v[1] if v[1] is not None else "cleared")
                             for k, v in (c.get("fields") or {}).items()) or c.get("why") or "kept"
            timeline.append((c.get("at") or "", "%s (%s)" % (said, done_by(c.get("by"), c.get("account")))))
        names = {name.lower()} | ({dev_id} if dev_id else set())
        for e in self.seen_events(self.gate.log.events()):
            kind = e.get("type")
            dev = {str(e.get("device") or "").lower(), str(e.get("device_name") or "").lower()}
            if kind in ("mount", "unmount") and dev & names:
                timeline.append((e.get("wall") or "", "%s%s" % ({"mount": "mounted", "unmount": "unmounted"}[kind],
                                                              " by %s" % done_by(e["by"], e.get("account"))
                                                              if e.get("by") else "")))
            elif kind == "step" and dev & names:
                timeline.append((e.get("at") or e.get("wall") or "", "%s: %s%s" % (
                    e.get("kind") or "step", e.get("text"), " (%s)" % e["who"] if e.get("who") else "")))
        try:
            runs = self._fresh_catalog().runs_of(dev_id, name, skip=self._hidden_runs())
        except Exception:   # the catalog can't be read now: the record's events still show
            runs = []
        for r in runs:
            notes = ", ".join(x for x in ["flagged " + r["flag"] if r.get("flag") else "",
                                          " ".join("#" + t for t in str(r.get("tags") or "").split(",") if t)] if x)
            timeline.append((r.get("started") or "", "run %s: %s, %s%s%s" % (
                r["run_id"], r.get("plan"), r.get("status"),
                ", %g K" % r["kelvin"] if isinstance(r.get("kelvin"), (int, float)) else "",
                " (%s)" % notes if notes else "")))
        timeline += thermal_cycles(runs)
        timeline.sort(key=lambda t: str(t[0]))
        cycles = sum(1 for _, t in timeline if t.startswith("cool-down "))
        lines.append("%d run%s%s; timeline, oldest first%s:" % (
            len(runs), "" if len(runs) == 1 else "s", ", %d cool-down%s seen" % (cycles, "" if cycles == 1 else "s")
            if cycles else "", " (the last %d of %d)" % (limit, len(timeline)) if len(timeline) > limit else ""))
        lines += ["  %s  %s" % (str(when)[:16].replace("T", " "), text) for when, text in timeline[-max(1, limit):]]
        return "\n".join(lines)

    # ------------------------------------------------------------------ the notebook's entries (notebook.py)

    def _records_of(self, runs: List[str], samples: List[str], day: str) -> Tuple[List[Any], List[str]]:
        """What an entry's numbers are checked against: its runs (meta, card, analysis, settings, plan, kept fits),
        its samples and the day's record; and the runs it names that can't be read here."""
        from .. import fitting
        from ..samples import SampleBook
        recs: List[Any] = []
        missing: List[str] = []
        for r in runs:
            try:
                d = self._run_dir(r)
                rec = rundata.load(d, with_rows=False)
            except (KeyError, OSError, ValueError):
                missing.append(r)
                continue
            recs += [rec.meta, rec.analysis, rec.snapshots, rec.plan_text, rundata.card(d), runnotes.read(d)]
            points = rec.meta.get("points")
            # a small run's own numbers, row by row: a computed table's Q_L 5376.7 (Priya, round 4); its columns'
            # alone (no repeat count, no clock), each in its column's unit: an smu.I reading of -3.47 pA is no
            # '-3.47 pK' (review: unitless, every reading matched a number in any unit)
            if isinstance(points, int) and 0 < points <= NUMBERS_ROWS:
                units = {str(c.get("key")): str(c.get("unit") or "") for part in ("axes", "measures")
                         for c in (rec.columns or {}).get(part) or []
                         if isinstance(c, dict) and c.get("kind") not in ("repeat", "time") and c.get("key") != "time"}
                try:
                    recs.append([{k: {"value": v, "unit": units[k]} for k, v in r.items()
                                  if k in units and not isinstance(v, (list, dict))} for r in rundata.load(d).rows])
                except (KeyError, OSError, ValueError):
                    pass
            try:
                recs.append([{k: v for k, v in f.items() if k not in ("x", "y", "fit", "residuals", "covariance")}
                             for f in fitting.stored(d)])
            except Exception:   # the fits are an addition; the run's own record is there
                pass
        book = SampleBook(self.data_dir)
        for s in samples:
            found = book.find(None, s)[1]
            if found:
                recs.append(found)
        from ..numbercheck import without_bookkeeping   # an event's line number is no measurement (audit 0.3.52, D5)
        recs += [without_bookkeeping(e) for e in self.seen_events(self.gate.log.events())
                 if str(e.get("wall", "")).startswith(day) or str(e.get("at", "")).startswith(day)]
        return recs, missing

    def write_entry(self, title: str = "", body: str = "", aim: str = "", runs: Any = None, samples: Any = None,
                    procedure: str = "", day: str = "", entry: str = "", by: str = "") -> str:
        """Keep a notebook entry (notebook.py), or a new version of one: its title, aim and Markdown body citing each
        run it rests on as [run:<id>], its runs, samples and procedure, and its day. Every number in it is checked
        against the records it cites (numbercheck.py); the check is kept with it. A version after a signed one is an
        amendment. Drives nothing, so nobody is asked; a person signs it in the Analysis pane's Notebook. A new
        version of an entry only from where that entry may be seen (it keeps the entry's marks: notebook.marks), and
        of a signed one only by a person, in the Notebook: a chat of another project "amended" a confidential entry
        with a title alone, which copied its text without its marks for every chat to read, and an AI could amend a
        person's signed entry (audit 0.3.52, R11)."""
        from .. import notebook, numbercheck
        by = by or ("agent" if self._actor_now() else "human")
        entry = str(entry or "").strip()
        if entry:
            e = notebook.read(self.data_dir).get(entry)
            if e is None or not self.may_see(notebook.marks(e)):
                return "not kept: no entry %s (notebook lists them)" % entry
            if _VIEWER.get() is not None and notebook.signed_version(e) is not None:
                return ("not kept: %s is signed, and only a person amends a signed entry (Edit, in the Analysis pane's "
                        "Notebook); keep what you have as a new entry instead" % entry)
        as_list = lambda v: [x.strip() for x in v.split(",")] if isinstance(v, str) else list(v or [])  # noqa: E731
        runs_given = [r for r in as_list(runs) if r]
        day = str(day or "").strip()[:10] or datetime.now().date().isoformat()
        named = list(dict.fromkeys(runs_given + notebook.cited_runs(body)))
        recs, missing = self._records_of(named, [s for s in as_list(samples) if s], day)
        if missing:
            return "not kept: these runs can't be read here: %s (cite runs by their ids, as find_runs gives them)" % (
                ", ".join(missing))
        check = numbercheck.check("%s\n%s\n%s" % (title, aim, body), recs)
        refused = self._record_ok("Keep this notebook entry?", [str(title or ""), str(body or "")[:600]])
        if refused:
            return refused
        try:
            v = notebook.write(self.data_dir, {"title": title, "body": body, "aim": aim, "runs": runs_given,
                                               "samples": as_list(samples), "procedure": procedure, "day": day},
                               by, entry=entry, account=self.user, ai=self._actor_now(),
                               check=check, whose=self._whose_now())
        except ValueError as e:
            return "not kept: %s" % e
        self.gate.log.write("entry", by=by, entry=v["entry"], version=v["version"], title=v["title"], day=v["day"],
                            amends=v.get("amends"), whose=v.get("whose"))   # the line is the entry's, marks and all
        return "kept %s %s v%d, %s: %s. Numbers: %s.%s" % (
            "an amendment of" if v.get("amends") else "entry", v["entry"], v["version"], v["day"], v["title"],
            numbercheck.said(check), " Say where each one not found comes from, or take it out." if check["missing"]
            else " A person signs it in the Analysis pane's Notebook.")

    def notebook(self, day: str = "", entry: str = "") -> str:
        """The notebook: one entry (its latest version, its number check, signatures and versions), or the entries
        of a day, or the latest ones. Never an entry about unshared work the viewer of this thread may not see."""
        from .. import notebook
        entries = {k: e for k, e in notebook.read(self.data_dir).items() if self.may_see(notebook.marks(e))}
        if str(entry or "").strip():
            e = entries.get(str(entry).strip())
            if e is None:
                return "no entry %s" % entry
            v = notebook.latest(e)
            out = [notebook.summary(entry, e)]
            if v.get("aim"):
                out.append("aim: " + v["aim"])
            out.append(v.get("body") or "")
            if v.get("check"):
                from ..numbercheck import said
                out.append("numbers: " + said(v["check"]))
            out.append("versions: " + "; ".join("v%d %s by %s" % (x["version"], x["at"][:16].replace("T", " "),
                                                                  done_by(x.get("by"), x.get("account")))
                                                for x in e["versions"]))
            return "\n".join(out)
        day = str(day or "").strip()[:10]
        rows = [(k, e) for k, e in entries.items() if not day or notebook.latest(e).get("day") == day]
        if not rows:
            return "no entries%s yet (write_entry keeps one)" % (" for %s" % day if day else "")
        return "\n".join(notebook.summary(k, e) for k, e in rows[-20:])

    def sign_entry(self, entry: str, role: str = "author", version: Optional[int] = None) -> Dict[str, Any]:
        """A person signs an entry in the Analysis pane's Notebook (author), or witnesses it (another person): never Kelvin's
        AI, so this is no tool. version: the one the page showed them (notebook.sign). ValueError says why not."""
        from .. import notebook
        if _VIEWER.get() is not None and getattr(_VIEWER.get(), "model", None):
            raise ValueError("only a person signs an entry, in the Analysis pane's Notebook")
        e = notebook.read(self.data_dir).get(entry)
        if e is not None and not self.may_see(notebook.marks(e)):
            raise ValueError("no entry %s" % entry)
        sig = notebook.sign(self.data_dir, entry, self.user or "", role, version)
        # the line keeps the entry's marks: it named a confidential entry's id to every chat (audit 0.3.52, R11)
        self.gate.log.write("entry_signed", by="human", entry=entry, version=sig["version"], role=role,
                            sha256=sig["sha256"], whose=notebook.marks(e or {}) or None)
        return sig

    def export_crate(self, runs: Any = None, entries: Any = None, figures: Any = None, samples: Any = None,
                     title: str = "", license: str = "", orcid: str = "") -> str:
        """A zipped RO-Crate of runs and what goes with them (crate.py), in the data folder's exports/: for a
        repository (Zenodo, an institutional one) or another ELN. Written here; nothing leaves the computer."""
        from .. import crate
        as_list = lambda v: [x.strip() for x in v.split(",") if x.strip()] if isinstance(v, str) \
            else [str(x) for x in v or []]  # noqa: E731
        if not (as_list(runs) or as_list(entries) or as_list(figures)):
            return "not written: name the runs, notebook entries or figures to package"
        refused = self._record_ok("Package these as an RO-Crate in the data folder's exports?", [
            ", ".join(as_list(runs) + as_list(entries) + as_list(figures))])
        if refused:
            return refused
        try:
            out = crate.build(self, as_list(runs), as_list(entries), as_list(figures), as_list(samples), title,
                              license, orcid)
        except (KeyError, ValueError, OSError) as e:
            return "not written: %s" % (e.args[0] if e.args else e)
        self.gate.log.write("export", by="agent" if self._actor_now() else "human", kind="ro-crate",
                            path=out["path"], runs=out["runs"], files=out["files"])
        return "wrote %s: %d files, %.1f MB, %d run%s, described in ro-crate-metadata.json (RO-Crate 1.1)" % (
            out["path"], out["files"], out["bytes"] / 1e6, out["runs"], "" if out["runs"] == 1 else "s")

    def backup_records(self, folder: str, by: str = "") -> str:
        """A second copy of the records (backup.py) in a folder a person names, when they ask for it in Settings
        (Data & reports, Back up); by: who. Only a person starts one and chooses where it goes: a chat's tool call
        is refused, as any chat could copy everyone's unshared work into its own folder and read it there (audit
        0.3.52, R12). Copied: runs as sealed (each run.h5 checked against its seal once copied), the lab's
        instrument log and config history, the procedures, and this person's own record, notebook, samples with their
        pictures, and figures, under their name (D1, D7). Only what is new or grew is copied. Not into Kelvin's own
        folders, nor one that may hold keys."""
        from .. import backup, notebook
        from ..folderfiles import secret
        if _VIEWER.get() is not None or not str(by or "").strip():
            return ("not backed up: only a person backs up the records and chooses where they go. Ask them to do it "
                    "in Kelvin's portal: Settings → Data & reports → Back up.")
        raw = str(folder or "").strip().strip('"')
        if not raw or not Path(raw).is_absolute():
            return "not backed up: give the backup folder's full path (a NAS, a OneDrive folder, a second disk)"
        target = Path(raw)
        try:
            resolved = target.resolve()
        except OSError as e:
            return "not backed up: %s" % e
        mine = [Path(self.data_dir).resolve()] + ([Path(self.home).resolve()] if self.home else [])
        if any(resolved == m or m in resolved.parents or resolved in m.parents for m in mine) or secret(resolved):
            return "not backed up: %s is Kelvin's own folder, or holds it: a backup goes somewhere else" % target
        if not target.exists():
            return "not backed up: %s doesn't exist (connect the drive, or make the folder first)" % target
        versions = getattr(self.versions, "audit", None)
        records = {"instrument-log.jsonl": Path(self.shared_log) if self.shared_log else None,
                   "config-audit.jsonl": Path(versions) if versions else None}
        own = {"events.jsonl": self.events_path, "entries.jsonl": notebook.path_of(self.data_dir),
               "samples.json": Path(self.data_dir) / "samples.json"}
        own_folders = {"samples": Path(self.data_dir) / "samples", "figures": Path(self.data_dir) / "figures"}
        folders = {"procedures": Path(self.home) / "procedures" if self.home else None}
        out = backup.backup(list(self.runs.iterdir()), records, folders, target,
                            getattr(self.lab.config, "name", "") or "lab", self.user, own, own_folders)
        text, trouble = backup.said(out)
        self.gate.log.write("backup", by=by, folder=str(target), copied=out["copied"],
                            problems=out["problems"][:20] or None)
        return text

    def search_records(self, text: str, kinds: str = "", limit: int = 20) -> str:
        """One search across what Kelvin keeps: runs (their cards and notes), samples, notebook entries, steps by
        hand and observations, run notes, procedures and figures; the best matches first (every word found, then
        the newest). kinds: some of runs, samples, entries, steps, notes, procedures, figures. Never what the
        viewer of this thread may not see."""
        import json as _json
        from .. import notebook
        from ..samples import SampleBook
        words = [w for w in str(text or "").lower().split() if w]
        if not words:
            return "say what to look for"
        want = {k.strip() for k in str(kinds or "").split(",") if k.strip()}
        found: List[Tuple[int, str, str]] = []

        def consider(kind: str, when: str, line: str, hay: str) -> None:
            hay = hay.lower()
            hits = sum(1 for w in words if w in hay)
            if hits and (not want or kind in want):
                found.append((hits, str(when or ""), "[%s] %s" % (kind, line)))
        if not want or "runs" in want:
            try:
                cat, hidden = self._fresh_catalog(), self._hidden_runs()
                rows = {r["run_id"]: r for w in dict.fromkeys(words)   # a run any word finds, as for the rest
                        for r in cat.find(limit=200, skip=hidden, text=w)}
                for r in rows.values():
                    consider("runs", r.get("started"), "%s: %s, %s%s" % (
                        r["run_id"], r.get("plan"), r.get("status"), ", flagged " + r["flag"] if r.get("flag") else ""),
                        " ".join(str(r.get(k) or "") for k in ("run_id", "plan", "device_name", "project_name",
                                                                "assessment", "tags", "flag")) +
                        _json.dumps(r.get("card") or {}) + " ".join(n.get("text") or "" for n in
                                                                     runnotes.read(self._run_dir(r["run_id"]))))
            except Exception:   # the catalog can't be read now: the rest is still searched
                pass
        for s in SampleBook(self.data_dir).all().values():
            if s.get("project") and not self.may_see({"project": s["project"]}):
                continue
            consider("samples", s.get("created"), "%s (%s)" % (s.get("name"), ", ".join(
                str(s[k]) for k in ("kind", "material", "location") if s.get(k))), _json.dumps(s, ensure_ascii=False))
        for eid, e in notebook.read(self.data_dir).items():
            v = notebook.latest(e)
            if self.may_see(notebook.marks(e)):
                consider("entries", v.get("at"), notebook.summary(eid, e),
                         " ".join(str(v.get(k) or "") for k in ("title", "aim", "body", "day")))
        for e in self.seen_events(self.gate.log.events()):
            if e.get("type") == "step":
                consider("steps", e.get("wall"), "%s %s" % (str(e.get("at") or e.get("wall"))[:16].replace("T", " "),
                                                            event_line(e).split(" ", 1)[-1]),
                         " ".join(str(e.get(k) or "") for k in ("text", "device_name", "who", "deviation")) +
                         _json.dumps(e.get("values") or {}))
            elif e.get("type") == "annotation":
                consider("notes", e.get("wall"), event_line(e).split(" ", 1)[-1],
                         " ".join(str(x) for x in (e.get("text"), e.get("flag"), e.get("tags"), e.get("run")) if x))
        book = self._procedures()
        for name in book.names():
            try:
                t, n = book.text(name)
            except KeyError:
                continue
            consider("procedures", "", "%s v%d" % (name, n), t)
        figures = Path(self.data_dir) / "figures"
        if figures.exists():
            hidden = self._hidden_runs()   # a figure of a run the viewer may not see is that run's (audit 0.3.52, R13)
            for p in figures.glob("*.json"):
                try:
                    rec = _json.loads(p.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(rec, dict) and not any(isinstance(s, dict) and s.get("run") in hidden
                                                     for s in rec.get("runs") or []):
                    consider("figures", rec.get("made"), "%s (from %s)" % (rec.get("figure"), ", ".join(
                        s.get("run", "") for s in rec.get("runs") or [])), _json.dumps(rec.get("spec") or {}) +
                        str(rec.get("figure")))
        if not found:
            return "nothing found for %r" % text
        found.sort(key=lambda f: (-f[0], f[1]), reverse=False)
        best = sorted(found, key=lambda f: (f[0], f[1]), reverse=True)[:max(1, int(limit or 20))]
        return "\n".join(["%d found, best first%s:" % (len(found), " (the first %d)" % len(best)
                                                       if len(found) > len(best) else "")] + [f[2] for f in best])

    def digest(self, since: str = "7d") -> str:
        """What the record shows over a stretch, written by code (no model): runs by sample and how they ended, each
        cited with its key result (the latest DIGEST_RUNS of a sample's), the runs flagged, what bore on safety and
        approvals (auto mode, refusals, stops, hands on, Bring to safe, alarms, protection), procedure steps and
        their checks, deviations, steps by hand, and entries signed or still drafts. Adeyemi's week once said '2
        runs (2 done)' and nothing of her refusal, auto mode or Bring to safe (2026-12-22). since: 7d, 2026-11-01,
        yesterday..."""
        from .. import catalog as _catalog, notebook
        try:
            start = _catalog._time(since or "7d", False)
        except ValueError as e:
            return "not a time: %s" % e
        try:   # every run counted, not the newest 200 a search answers with (a busy queue makes more in a day)
            cat, hidden = self._fresh_catalog(), self._hidden_runs()
            counts, flagged = cat.tally(start, skip=hidden)
            newest = cat.find(since=start, limit=_catalog.MAX_ROWS, skip=hidden)
        except Exception as e:
            return "the catalog can't be read now: %s" % e
        lines = ["since %s:" % start[:16].replace("T", " ")]
        by_sample: Dict[str, Dict[str, int]] = {}
        for sample, status, n in counts:
            ended = by_sample.setdefault(sample or "no sample", {})
            ended[status] = ended.get(status, 0) + n
        for sample, ended in sorted(by_sample.items()):
            total = sum(ended.values())
            lines.append("- %s: %d run%s (%s)" % (sample, total, "" if total == 1 else "s",
                                                   ", ".join("%d %s" % (n, s) for s, n in sorted(ended.items()))))
            mine = [r for r in newest if (r.get("device_name") or "no sample") == sample][:DIGEST_RUNS]
            for r in reversed(mine):   # oldest first, each with what it found
                found = self._cited_result(r)
                lines.append("  [run:%s] %s, %s%s" % (r["run_id"], r.get("plan"), r.get("status"),
                                                      ": " + at_word(found, 120) if found else ""))
            if total > len(mine):
                lines.append("  … %d more (find_runs since %s lists them)" % (total - len(mine), since or "7d"))
        if flagged:
            lines.append("- flagged: " + "; ".join("%s [run:%s]" % (flag, run) for flag, run in flagged[:12]) + (
                "; %d more" % (len(flagged) - 12) if len(flagged) > 12 else ""))
        crossed = []
        for r in reversed(newest):   # oldest first
            said = next((str(i) for i in (r.get("card") or {}).get("issues") or []
                         if str(i).startswith("interlock:") or "the lab watch's" in str(i)), "")
            if said:
                crossed.append("[run:%s] %s: %s" % (r["run_id"], r.get("plan"), at_word(said, 140)))
        if crossed:   # a run whose own readings crossed a lab watch or an interlock, flagged by name (Sam, round 4)
            lines.append("- crossed a lab watch or an interlock: " + "; ".join(crossed[:12]) + (
                "; %d more" % (len(crossed) - 12) if len(crossed) > 12 else ""))
        events = [e for e in self.seen_events(self.gate.log.events()) if str(e.get("wall", "")) >= start]
        safety = [e for e in events if (e.get("type") in DIGEST_SAFETY or e.get("type") == "command" and
                                        e.get("action") in DIGEST_COMMANDS)
                  and not (e.get("type") == "approval_mode" and e.get("by") == "sign-in")]
        approvals = [e for e in events if digest_approval(e)]
        if safety or approvals:
            # trips, alarms, refusals, stops, hands on, auto mode, Bring to safe: every one, the day's first too (the
            # first trip was cut from the top of Sam's day: round 4); the routine (declines, mounts, protection) and
            # the approvals fill what room is left, the latest of each, in windows of their own
            vital = [e for e in safety if digest_vital(e)]
            routine = [e for e in safety if not digest_vital(e)]
            half = DIGEST_VITAL // 2
            kept = vital if len(vital) <= DIGEST_VITAL else vital[:half] + vital[-half:]
            room = max(DIGEST_LINES - len(kept), 4)
            shown = {id(e) for e in kept + routine[-room:] + approvals[-DIGEST_APPROVALS:]}
            between = id(vital[half]) if len(vital) > DIGEST_VITAL else None   # where the vital ones are cut
            lines.append("- safety and approvals:")
            for e in events:   # in the record's order
                if id(e) == between:
                    lines.append("  … %d safety events between these (activity lists them)" % (len(vital) - len(kept)))
                if id(e) in shown:
                    lines.append("  %s %s" % (str(e.get("wall", ""))[5:10], at_word(
                        self.sample_event_line(e) + allowed_text(e), DIGEST_WIDTH)))
            left = [len(routine) - room, len(approvals) - DIGEST_APPROVALS]
            if max(left) > 0:
                lines.append("  … %s before these (activity lists them)" % " and ".join(
                    "%d %s" % (n, word if n == 1 else word + "s") for n, word in
                    zip(left, ("routine event", "approval")) if n > 0))
        checks = [e for e in events if e.get("type") == "procedure_step"]
        for e in checks[-8:]:
            lines.append("- %s v%s, step %s: %s%s [run:%s]" % (
                e.get("procedure"), e.get("version"), e.get("step"), e.get("check") or e.get("status"),
                "; deviations: " + "; ".join(e["deviations"]) if e.get("deviations") else "", e.get("run")))
        steps = [e for e in events if e.get("type") == "step"]
        if steps:
            lines.append("- %d step%s by hand and observation%s recorded%s" % (
                len(steps), "" if len(steps) == 1 else "s", "" if len(steps) == 1 else "s",
                "; deviations: " + "; ".join(e["deviation"] for e in steps if e.get("deviation"))
                if any(e.get("deviation") for e in steps) else ""))
        entries = [(k, e) for k, e in notebook.read(self.data_dir).items()
                   if str(notebook.latest(e).get("at", "")) >= start and self.may_see(notebook.marks(e))]
        if entries:
            drafts = [k for k, e in entries if notebook.status(e) in ("draft", "amended")]
            lines.append("- %d notebook entr%s, %d still to sign%s" % (
                len(entries), "y" if len(entries) == 1 else "ies", len(drafts),
                ": " + ", ".join(drafts[:8]) if drafts else ""))
        if len(lines) == 1:
            lines.append("- nothing recorded")
        return "\n".join(lines)

    def _cited_result(self, r: Dict[str, Any]) -> str:
        """A run's key result as its reports pick it (chart.run_headlines, the one rule every report chooses by: a kept
        fit's main parameter with what it warns of, a parabola's change across the sweep, never its vertex, a
        read-back's tracking, a no-signal mean, an uncertainty column, a clock's curvature, nor a stopped or flagged
        run's number), rounded as reports write it; else, or where its only numbers are a guard's reading or a
        read-back (collect.readings_not_results), its assessment's first clause, rounded alike (a stopped run's says
        where it stopped). The digest once cited each run by its card's first result, unrounded: 'minimum 9.6908 ±
        0.0032 µV' (Adeyemi), and Kenji's delay scan by its stage's read-back (review 2026-12-22)."""
        from ..reports import numbers
        from ..reports.result import of_run
        res = None
        try:   # its RunResult, as every report renders it (reports.result)
            res = of_run(self._run_dir(r["run_id"]), self.lab)
        except Exception:   # a run that can't be read now: its assessment, as the catalog keeps it
            pass
        said = (res.assessment if res is not None else "") or numbers.prose(str(r.get("assessment") or ""))
        said = said.split(". ")[0]
        top = res.heads if res is not None else []
        if top and (top[0].weight >= 0 or not said):
            return "%s %s, %s" % (top[0].text, top[0].said, top[0].label)
        return said

    def verify_records(self, since: str = "", runs: str = "") -> str:
        """Verify (integrity.py): the lab's record, chain by chain (this person's record, the lab's instrument log,
        the config history, the notebook), this person's record against where it ended last (kept outside it:
        eventlog.keep_end); each kept run against its seal and the seal the record kept, and its notes' chain; each
        run the record sealed, that its folder is there; each notebook entry against its hash and its signatures,
        and against the record's lines about it. since: only runs from that day on (2026-11-07); runs: only these
        (comma-separated). Never runs of unshared work the viewer of this thread may not see."""
        import os
        from .. import integrity, notebook, provenance
        from ..eventlog import end_holds, read_ends
        logs: Dict[str, Any] = {"your record": self.events_path}
        if self.shared_log:
            logs["the lab's instrument log"] = Path(self.shared_log)
        audit = getattr(self.versions, "audit", None)
        if audit is not None:
            logs["the config history"] = Path(audit)
        if notebook.path_of(self.data_dir).exists():   # its chain was never walked, though the docs said so (D4)
            logs["the notebook"] = notebook.path_of(self.data_dir)
        checked = integrity.check_logs(logs)
        more: List[str] = []
        where = self._ends_path()
        end = read_ends(where).get(os.path.abspath(str(self.events_path))) if where is not None else None
        since_end = end_holds(self.events_path, end) if end else None
        if since_end:   # its chain holds, cut short: only its end, kept elsewhere, says so (D6)
            more.append("your record: %s" % since_end)
        paths = [p for p in (Path(self.shared_log) if self.shared_log else None, self.events_path)
                 if p is not None and p.exists()]
        try:
            every = provenance.read_events(paths)
        except ValueError:
            every = []
        own = self.seen_events(self.gate.log.events())   # this person's record, as this viewer may see it
        if since:
            from .. import catalog
            try:
                since = catalog._time(since, False)[:10]
            except ValueError as e:
                return "not a time: %s" % e
        only = [r for r in str(runs or "").split(",") if r.strip()]
        hidden = self._hidden_runs()
        found = list(self.runs.iterdir())
        folders = integrity.run_folders(found, hidden, since, only)
        result = integrity.check_runs(folders, integrity.recorded_seals(every))
        gone = integrity.runs_gone(integrity.recorded_seals(own), [d.name for d in found], hidden, since, only)
        again = [a for a in integrity.seals_said_again(own) if a[0] not in hidden and (not only or a[0] in only)]
        if not only:
            more += self._notebook_problems(own)
        text = integrity.report(checked, result, gone, again, more)
        from ..samples import SampleBook
        book, kept, changed = SampleBook(self.data_dir), 0, []
        for key, s in book.all().items():
            if s.get("project") and not self.may_see({"project": s["project"]}):
                continue
            for p in s.get("pictures") or []:
                path = book.folder_of(key) / p["file"]
                if not path.exists():
                    changed.append("picture %s of %s is gone" % (p["file"], s.get("name")))
                elif rundata.sha256_file(path) != p.get("sha256"):
                    changed.append("picture %s of %s changed since it was kept" % (p["file"], s.get("name")))
                else:
                    kept += 1
        if kept or changed:
            text += "\nSample pictures: %d as they were kept%s" % (kept, "".join("\n- " + c for c in changed))
        return text

    def _notebook_problems(self, own: List[Dict[str, Any]]) -> List[str]:
        """Verify's look at the notebook (D4): each entry the viewer may see against its hash and its signatures (a
        signed text changed in the file still showed as signed), and each entry and signature the record names (own:
        its lines this viewer may see) that the notebook no longer has (entries cut from its end)."""
        from .. import notebook
        entries = notebook.read(self.data_dir)
        out: List[str] = []
        for eid, e in entries.items():
            if self.may_see(notebook.marks(e)):
                out += ["the notebook, entry %s: %s" % (eid, why) for why in notebook.altered(e)]
        for ev in own:
            kind, eid = ev.get("type"), str(ev.get("entry") or "")
            if kind not in ("entry", "entry_signed") or not eid:
                continue
            e = entries.get(eid)
            if e is not None and not self.may_see(notebook.marks(e)):
                continue
            versions = (e or {}).get("versions", [])
            if kind == "entry" and not any(v.get("version") == ev.get("version") for v in versions):
                out.append("the notebook: the record names entry %s v%s, which the notebook here doesn't have"
                           % (eid, ev.get("version")))
            elif kind == "entry_signed" and not any(s.get("version") == ev.get("version") and
                                                    s.get("sha256") == ev.get("sha256")
                                                    for s in (e or {}).get("signs", [])):
                out.append("the notebook: the record names a signature on entry %s v%s, which the notebook here "
                           "doesn't have" % (eid, ev.get("version")))
        return list(dict.fromkeys(out))

    def tidy_later(self) -> None:
        """tidy_runs in the background."""
        def tidy() -> None:
            try:
                self.tidy_runs()
            except Exception:
                pass
        threading.Thread(target=tidy, name="kelvin-tidy-runs", daemon=True).start()

    def _legacy_columns(self, folder: Path) -> Optional[Dict[str, Any]]:
        """An older run's axes and readings with units, from its plan and this lab (None if they don't fit)."""
        try:
            return self.engine.columns(self._plan((folder / "plan.yaml").read_text(encoding="utf-8")))
        except Exception:
            return None

    def _fresh_catalog(self) -> "Catalog":
        """The catalog, after a look at the run folders if the last was over 30 s ago (cheap: unchanged runs are
        not read again)."""
        cat = self.catalog
        cat.ready()
        if time.monotonic() - cat.synced > 30 or not cat.synced:
            running = self._running_id()
            cat.sync(self.runs, skip=[running] if running else ())
        return cat

    def find_runs(self, text: str = "", device: str = "", project: str = "", plan: str = "", status: str = "",
                  since: str = "", until: str = "", quantity: str = "", limit: int = 20, flag: str = "",
                  tag: str = "") -> str:
        cat = self._fresh_catalog()
        hidden = self._hidden_runs()   # unshared work the viewer of this thread may not see
        try:
            rows = cat.find(text, device, project, plan, status, since, until, quantity, limit, skip=hidden,
                            flag=flag, tag=tag)
        except ValueError as e:   # since or until isn't a time
            return "not searched: %s" % e
        running = self._running_id()
        total = cat.count() - len(set(hidden) - {running})   # the running run isn't in the catalog yet
        lines = ["%d run%s, newest first (of %d in the data folder):" % (len(rows), "" if len(rows) == 1 else "s",
                                                                          total) if rows else
                 "no run matches (%d in the data folder)" % total]
        for r in rows:
            lines += self._run_lines(r)
        if running and running not in hidden:
            lines.append("running now: %s (in the catalog once it ends)" % running)
        if hidden:
            lines.append("(%s)" % not_shown(len(hidden)))
        return "\n".join(lines)

    @staticmethod
    def _path(a: Dict[str, Any], g: Callable[[Any], str], arrow: str = " → ") -> str:
        """Where a swept setting went: 0→3, or there and back, 0→3→0 (once 'from 0 to 0': Alex, 2026-12-22), and
        through both signs, 0→-3…3→0: the card keeps its extremes, not which came first (a loop 0 → 3 → -3 → 0
        still said 0→0: review, 2026-12-22)."""
        start, end, lo, hi = a.get("from", "?"), a.get("to", "?"), a.get("min"), a.get("max")
        if start == end:
            beyond = [v for v in (lo, hi) if v is not None and v != start]
            if len(beyond) == 1:
                return arrow.join(g(v) for v in (start, beyond[0], end))
            if len(beyond) == 2 and beyond[0] != beyond[1]:
                return arrow.join((g(start), "%s…%s" % (g(lo), g(hi)), g(end)))
        return arrow.join(g(v) for v in (start, end))

    @staticmethod
    def _run_lines(r: Dict[str, Any]) -> List[str]:
        card = r.get("card") or {}
        g = lambda v: "%g" % v if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)  # noqa: E731
        about = [(r.get("started") or "")[:16].replace("T", " ")] if not r.get("measured_at") else [
            "measured %s, imported %s" % tuple((r.get(k) or "")[:16].replace("T", " ") for k in ("measured_at",
                                                                                                 "started"))]
        about += ["device " + r["device_name"]] if r.get("device_name") else []
        about += ["project " + r["project_name"]] if r.get("project_name") else []
        about += ["simulated"] if r.get("simulated") else []
        about += [COMPUTED] if r.get("lab") == COMPUTED else []   # run_python's output, imported: never measured
        about += ["flagged " + r["flag"]] if r.get("flag") else []
        about += ["#" + t for t in str(r.get("tags") or "").split(",") if t]
        lines = ["%s: %s, %s, %s points (%s)" % (r["run_id"], r.get("plan"), r.get("status"),
                                                 card.get("points", r.get("points")), ", ".join(a for a in about if a))]
        swept = ["%s %s %s" % (a["key"], LabRuntime._path(a, g, "→"), a.get("unit", ""))
                 for a in card.get("swept") or []]
        measured = ["%s [%s%s]" % (m["key"], m.get("unit") or "-", ", trace" if m.get("kind") == "trace" else
                                   ", image" if m.get("kind") == "image" else "") for m in card.get("measured") or []]
        if swept or measured:
            lines.append("  swept %s; measured %s" % (", ".join(swept) or "nothing (a time series)",
                                                     ", ".join(measured) or "-"))
        held = card.get("held") or {}
        if held:
            lines.append("  held: " + ", ".join("%s %s" % kv for kv in list(held.items())[:6]))
        if r.get("assessment"):
            lines.append("  assessment: " + str(r["assessment"])[:240])
        if r.get("reason") and r.get("status") != "done":
            lines.append("  stopped: " + str(r["reason"])[:200])
        return lines

    def query_runs(self, sql: str) -> str:
        cat = self._fresh_catalog()
        hidden = self._hidden_runs()   # unshared work the viewer of this thread may not see: never in the answer
        try:
            names, rows, more = cat.query(sql, skip=hidden)
        except ValueError as e:   # catalog.QueryError
            return "query not run: %s" % e
        out = io.StringIO()
        w = csv.writer(out, lineterminator="\n")
        w.writerow(names)
        for row in rows:   # numbers to 12 significant figures: a frequency at 4 GHz to the hertz
            w.writerow(["" if v is None else "%.12g" % v if isinstance(v, float) else v for v in row])
        text = out.getvalue()
        if not rows:
            text += "(no rows)"
        elif more:
            text += "(the first %d rows only: narrow the query or use LIMIT/OFFSET)" % len(rows)
        if hidden:
            text = text.rstrip("\n") + "\n(%s: the query read the catalog without them)" % not_shown(len(hidden))
        return text.rstrip("\n")

    def describe_run(self, run_id: str) -> str:
        """A run's card (what it swept and measured, with units and ranges, the conditions held, the fits, the
        assessment and issues), the plan as it ran and its files."""
        try:
            d = self._run_dir(run_id)
            rec = rundata.load(d, with_rows=False)
            card, plan_text = rundata.dated(rundata.card(d), rec.meta), rec.plan_text   # an older import: its date too
        except (KeyError, OSError, ValueError) as e:
            return "cannot read %s: %s" % (run_id, e.args[0] if e.args else e)
        if card.get("assessment") and isinstance(rec.analysis, dict) and rec.analysis.get("series"):
            # a fit a person kept or accepted that heads: the reports' Result, never the automatic words alone
            card["assessment"] = self.run_analysis(run_id, rec.analysis).get("assessment") or card["assessment"]
        g = lambda v: "%g" % v if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)  # noqa: E731
        for a in card.get("swept") or []:   # there and back: 0 → 3 → 0 V, never "from 0 to 0" alone
            path = self._path(a, g)
            if path.count("→") == 2:
                a["path"] = ("%s %s" % (path, a.get("unit", ""))).strip()
        lines = [yaml.safe_dump(card, sort_keys=False, allow_unicode=True, width=110).rstrip()]
        if plan_text.strip():
            lines += ["plan as run:", "  " + plan_text.strip().replace("\n", "\n  ")]
        kept = runnotes.standing(runnotes.read(d))
        if kept:
            lines.append("notes (annotate adds one; a correction names the note it corrects):")
            lines += ["  %s %s" % (n.get("id"), runnotes.line(n)) for n in kept[-12:]]
        lines.append("files: %s, in %s" % (", ".join(f["name"] for f in self.run_files(run_id)) or "none yet", d))
        lines.append("numbers: get_run_data (columns, where), compute (expressions), get_trace (one trace)")
        return "\n".join(lines)

    def import_data(self, paths: Any, name: str = "", x: str = "", rename: Any = None, analysis: Any = None,
                    pair_on: str = "", keep_copy: bool = True) -> str:
        """Files Kelvin didn't measure, as a run (imports.py): another program's tables (CSV, TSV, text, Excel),
        makers' files (BioLogic .mpt/.mpr, Gamry .dta, Arbin's exports, LabVIEW .lvm and .tdms, LightField .spe), MATLAB
        .mat files (Special Measure's runs too), NumPy arrays and TIFF images (camera frames); several with the same x
        values side by side in one run, to compare or subtract.
        A folder stands for its data files. What a person put in the data folder's runs is theirs to import
        (issue #6: a collaborator pasted data there); Kelvin's own folders and records, runs the chat may not see
        and files of sign-ins are not (_unreadable). The run goes with this chat's runs, gets the automatic fits,
        and Kelvin's run tools read it. x, rename, pair_on and analysis ({type, x}): imports.assemble, imports.stated;
        keep_copy: a copy of each file beside the run (imports.keep_copies)."""
        from .. import imports
        given = paths if isinstance(paths, (list, tuple)) else str(paths or "").split(";")
        files = [str(p).strip().strip('"') for p in given if str(p).strip()]
        if not files:
            return "name the files to import: their full paths (';' between several)"
        if len(files) > 20:
            return "at most 20 files at once"
        refused = next((why for why in (self._unreadable(f, importing=True) for f in files) if why), None)
        if refused:
            return "not imported: %s" % refused
        try:
            found = [(f, self._data_files(f)) for f in files]   # a folder: its data files
        except imports.DataError as e:
            return "not imported: %s" % e
        files = [f for _, inside in found for f in inside]
        if len(files) > 20:
            return "at most 20 files at once"
        refused = next((why for why in (self._unreadable(f, importing=True) for f in files) if why), None)
        if refused:
            return "not imported: %s" % refused
        # a folder's files by name, should they not go into one run: to import some of them, or one at a time
        held = "".join("; %s holds %s" % (f, ", ".join(Path(p).name for p in inside))
                       for f, inside in found if inside != [f])
        try:
            x, stated, series = imports.stated(x, analysis)
            table, sources = self._assembled([(p, Path(p).name) for p in files], x, rename, pair_on, series,
                                             analysis_x=(stated or {}).get("x") or "")
        except imports.DataError as e:
            return "not imported: %s%s" % (e, held)
        except OSError as e:
            return "not imported: %s" % (e.strerror or e)
        made = []   # run_python's own output among them: the run says it was computed, by which code, from which runs
        for f in files:
            try:
                m = self._python_made(Path(f).expanduser().resolve())
            except (OSError, RuntimeError, ValueError):
                m = None
            if m is not None and not m.get("problem") and all(m["folder"] != k["folder"] for k in made):
                made.append(m)
        return self._do("importing data", lambda: self._imported(table, files, name, self.gate.operator, made=made,
                                                                 sources=sources, keep_copy=keep_copy,
                                                                 stated=stated)["text"])

    @staticmethod
    def _assembled(files: Sequence[Tuple[Any, str]], x: str = "", rename: Any = None, pair_on: str = "",
                   series: bool = False, attached: bool = False,
                   analysis_x: str = "") -> Tuple[Any, List[Dict[str, Any]]]:
        """Files (path, its name as given or attached) read, and made one table (imports.assemble), with each file's
        record of the bytes it was read from (imports.read_kept: its SHA-256, size and own dates): every import's way
        in. attached: files attached in a chat, whose records keep no path (imports.source_of)."""
        from .. import imports
        kept = [imports.read_kept(p, shown, attached=attached) for p, shown in files]
        return imports.assemble([t for t, _ in kept], x, rename, pair_on, series, analysis_x), [s for _, s in kept]

    def _computed(self, rec: Any, made: List[Dict[str, Any]]) -> str:
        """A run made of run_python's output (_imported): marked computed, never measured. Its record keeps which code
        made it (a copy beside it, and its SHA-256 as Kelvin recorded it when it ran) from which runs (Kelvin's record
        of the call, _python_made), its lab reads COMPUTED, and the line returned is its first warning, which its
        card, its reports and the chat show."""
        runs = sorted({rid for m in made for rid in m["runs"]})
        kept: List[Dict[str, Any]] = []
        for k, m in enumerate(made):
            copy: Optional[str] = "made_by.py" if len(made) == 1 else "made_by_%d.py" % (k + 1)
            try:   # the code as read now, kept only if it is the code that ran
                code = Path(m["code"]).read_bytes()
                if hashlib.sha256(code).hexdigest() != m["code_sha256"] or rec.path is None:
                    raise OSError("changed since it was checked, or no folder to keep it in")
                (Path(rec.path) / copy).write_bytes(code)
            except OSError:
                copy = None   # said as such: the folder it ran in is named below
            kept.append({"folder": str(m["folder"]), "code": copy, "sha256": m["code_sha256"],
                         "runs": sorted(m["runs"])})
        # simulated when any run it was computed from was: numbers from a simulated lab's runs are no real sample's
        # (Priya's Q against n of two simulated resonator runs read simulated: False, F076)
        simulated = sorted(rid for m in made for rid, folder in m["runs"].items()
                           if self._source_simulated(folder))
        rec.meta.update(lab=COMPUTED, computed={"by": "run_python", "from_runs": runs, "code": kept,
                                                "simulated_runs": simulated}, simulated=bool(simulated))
        where = ", ".join(k["code"] or "its folder %s" % k["folder"] for k in kept)
        if runs:
            return ("computed by Python code (run_python) from run%s %s, not measured: the code that made it is kept "
                    "beside it (%s)%s" % ("" if len(runs) == 1 else "s", ", ".join(runs), where, (
                        "; SIMULATED DATA: %s %s simulated, so these numbers are too" % (
                            ", ".join(simulated), "was" if len(simulated) == 1 else "were")) if simulated else ""))
        return ("written by Python code (run_python) that read no run: its numbers are what that code wrote, not "
                "measured by Kelvin; the code is kept beside it (%s)" % where)

    @staticmethod
    def _source_simulated(folder: Any) -> bool:
        """Whether a run a computed run was made from is simulated, as its own record says (an older record without
        the word: the simulated lab's, as reports read it); False for one that can't be read (gone since)."""
        try:
            meta = rundata.meta(Path(folder))
        except (OSError, ValueError, KeyError):
            return False
        return bool(meta.get("simulated", meta.get("lab") not in (None, "imported", COMPUTED))) if meta else False

    def _data_files(self, path: str) -> List[str]:
        """What a path given to import_data stands for: a file itself, a folder its data files (by name, at most 20).
        imports.DataError: a folder with none, naming the folders in it (never a Kelvin run's) to import from."""
        from .. import folderfiles, imports
        from ..eventlog import RUN_NAME
        folder = Path(path).expanduser()
        if not folder.is_dir():
            return [path]
        try:
            entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
            found = [str(p) for p in entries if p.suffix.lower() in imports.DATA_SUFFIXES and p.is_file()
                     and not p.name.startswith(".")]
            inner = [p.name for p in entries if not found and p.is_dir() and not p.name.startswith(".")
                     and not RUN_NAME.match(p.name) and not rundata.is_run(p) and not folderfiles.secret(p)]
        except OSError as e:
            raise imports.DataError("Kelvin could not look in %s: %s" % (folder, e.strerror or e))
        if not found:
            raise imports.DataError("there are no data files (%s) in the folder %s%s" % (
                imports.WHAT, path, "; the folders in it: %s" % ", ".join(inner[:20]) if inner else ""))
        if len(found) > 20:
            raise imports.DataError("the folder %s holds %d data files, and Kelvin imports at most 20 at once: name "
                                    "the ones to import" % (path, len(found)))
        return found

    def import_attached(self, path: Any, shown: str, attribution: Dict[str, Any], by: str = "human") -> Dict[str, Any]:
        """A data file a person attached in a chat, as a run filed under that chat (its folder and project): {text:
        what Kelvin says of it, run: its id, points, frames: whether they are camera frames}. It is made beside
        whatever works the lab, as an import touches no instrument: a file attached while a run holds the lab still
        becomes data. imports.DataError: not imported, saying why. shown: the file's name as the person attached it."""
        table, sources = self._assembled([(path, shown)], attached=True)
        with self.attributed(attribution):   # copied from where it was put for the import, which goes with it
            return self._imported(table, [shown], "", by, sources=sources, read_from=[str(path)])

    def _imported(self, table: Any, files: List[str], name: str, by: str, when: Optional[float] = None,
                  meta: Optional[Dict[str, Any]] = None, made: Optional[List[Dict[str, Any]]] = None,
                  sources: Optional[List[Dict[str, Any]]] = None, keep_copy: bool = True,
                  stated: Optional[Dict[str, Any]] = None, read_from: Optional[List[str]] = None) -> Dict[str, Any]:
        """An imported table (imports.assemble's) kept as a run: its x (and a 2-D scan's slow axis), its columns, and
        camera frames as a run keeps a camera's; no clock of its own (a t of zeros beside the file's own: F075).
        {text: what Kelvin says of it, run: its id, points, frames}. when: the time the data was taken (old runs
        imported), for the run's id; meta: what else its record says (where it came from). sources: each file's
        record (imports.read_kept), kept with a copy of it unless keep_copy is false (imports.keep_copies, from
        read_from when its record keeps no path: a file attached in a chat); with when
        the file says it was measured (measured_at, measured_until; none: unknown) and when it was imported
        (imported_at), its record's provenance (provenance.imported_lines says it). stated: what the person said of
        its analysis ({type, x}: imports.stated), kept for the analysis. made: run_python's folders the files came
        from (_python_made): the run is marked computed (its lab, its record's computed: the code and the runs it
        read, its first warning), simulated when any of those runs is, the code that made it is kept beside it, and
        its card, find_runs and its reports say so: never a run Kelvin measured."""
        from types import SimpleNamespace
        from .. import imports, provenance
        from ..analysis import analyze_run
        plan_name = re.sub(r"[^\w.-]+", "_", (name or "").strip() or "imported_" + table.name)[:48]
        asked = {"plan": plan_name, "imported": files}
        asked.update({k: v for k, v in (("x", table.x_key if table.how_x == "asked" else None),
                                        ("rename", table.renamed or None), ("pair_on", table.paired_on if
                                                                            table.paired_on not in ("", "x") else None),
                                        ("analysis", stated)) if v})
        rec = self.engine.store.create(plan_name, asked, "import", self.attribution.get("folder"), when=when)
        rec.meta.update(meta or {})
        whose = self._attribute(SimpleNamespace(device=None))
        whose.pop("_apart", None)
        rec.meta.update(whose)
        rec.meta.update(lab="imported", simulated=False, imported=files)
        sources = [dict(s) for s in sources or []]
        if sources:
            why = imports.keep_copies(sources, rec.path, paths=read_from) if keep_copy else "not asked for"
            for s in sources:
                if not s.get("copy"):
                    s.update(copy=None, no_copy=why or None)
            rec.meta.update(sources=sources, source_sha256=[s["sha256"] for s in sources])
        rec.meta["import"] = {"x": table.x_key, "how": table.how_x or "file", "clock": table.clock or None,
                              "renamed": table.renamed or None,
                              "paired_on": table.paired_on if table.paired_on not in ("", "x") else None}
        if stated:   # as the person said it, x by its name in the run (the analysis reads it: RunContext)
            rec.meta["analysis"] = {"type": stated.get("type") or "", "x": table.x_key if stated.get("x") else ""}
        if made:
            table.notes = [self._computed(rec, made)] + list(table.notes)
        axes = [{"key": table.x_key, "unit": table.x_unit, "kind": "imported"}]
        if table.outer:   # a 2-D scan: its slow axis first, as a plan's outer sweep
            axes.insert(0, {"key": table.outer[0], "unit": table.outer[1], "kind": "imported"})
        # its file's clock, a column of its own, marked: never a reading to plot, fit or analyse (rundata.readings)
        clocks = set(getattr(table, "clocks", None) or [])
        measures = [dict({"key": k, "unit": u, "kind": "scalar"}, **({"clock": True} if k in clocks else {}))
                    for k, (u, _) in table.columns.items()]
        framed = table.frames[0] if table.frames else None
        if table.frames:
            if rec.path is None:
                raise RunFolderError("camera frames need a data folder to be kept in")
            measures.insert(0, {"key": framed, "unit": table.frames[1], "kind": "image"})
        rec.set_columns({"axes": axes, "measures": measures})
        rows = []
        for i, x in enumerate(table.x):
            row: Dict[str, Any] = {"i": i, table.x_key: x}
            if table.outer:
                row[table.outer[0]] = table.outer[2][i]
            if table.frames:   # each frame a file in the run's folder, as a camera's are, packed into run.h5 at the end
                row[framed] = frames.keep(frames.save(table.frames[2][i], framed), rec.path, framed, i)
            row.update({k: values[i] for k, (_, values) in table.columns.items()})
            rec.add(row)
            rows.append(row)
        clock = table.x if table.clock == table.x_key else table.columns.get(table.clock, ("", []))[1]
        clock = [v for v in clock if v == v]
        # how long it was measured, by its file's clock (none without one: never 0 s for a whole cooldown)
        meta = dict(status="done", reason=None, points=len(rows), planned_points=len(rows),
                    duration_s=round(max(clock) - min(clock), 3) if clock else None, warnings=list(table.notes),
                    imported_at=rec.meta.get("started"), imported=files)
        if rec.meta.get("analysis"):   # what the analysis below reads of what the person said
            meta["analysis"] = rec.meta["analysis"]
        if getattr(table, "started", None) is not None:   # dated by its file: find_runs, the catalog and reports
            # take it as when it was measured; started stays when Kelvin made the run (imported_at says it too)
            meta.update(measured_at=table.started.isoformat(timespec="milliseconds"),
                        measured_until=table.ended.isoformat(timespec="milliseconds") if table.ended else None)
        analysis = None
        try:
            if table.fits:   # a maker's electrochemistry, a cycler's record or frames: not the sweeps they are for
                stated = rec.meta.get("analysis")   # what the import says the table is ({type, x}: context.stated)
                analysis = analyze_run(rows, axes, measures, dict(meta, imported=files, analysis=stated)
                                       if isinstance(stated, dict) else dict(meta, imported=files))
                rec.set_analysis(analysis)
        except Exception:
            analysis = None   # the fits are a convenience; the numbers are kept
        rec.finish(**meta)
        self.gate.log.write("run_imported", by=by, run=rec.run_id, files=len(files), uuid=rec.meta.get("uuid"),
                            sha256=getattr(rec, "sha256", None),
                            computed=(rec.meta.get("computed") or {}).get("from_runs") if made else None)
        try:
            self.catalog.add(rec.path)
        except Exception:
            pass   # the catalog finds it at its next look
        names = ", ".join(Path(f).name for f in files)
        if framed:
            lines = ["imported %s as run %s: %d frame%s of a camera's kind (column %s)%s" % (
                names, rec.run_id, len(rows), "" if len(rows) == 1 else "s", framed,
                ", and each one's %s" % ", ".join(table.columns) if table.columns else "")]
        elif table.outer:
            lines = ["imported %s as run %s: %d points, a 2-D scan of %s (%s) over %s (%s), columns %s" % (
                names, rec.run_id, len(rows), table.x_key, table.x_unit or "no unit", table.outer[0],
                table.outer[1] or "no unit", ", ".join(table.columns))]
        else:
            lines = ["imported %s as run %s: %d points of %s (%s), columns %s" % (
                names, rec.run_id, len(rows), table.x_key, table.x_unit or "no unit", ", ".join(table.columns))]
        if made:   # said first: what it is, before what it holds
            lines[0] = lines[0].replace("imported", "kept run_python's", 1) + "; marked " + COMPUTED
        # how its x was chosen (or which it should be), then where it is and where it came from, as its provenance
        # says it (one wording: provenance.imported_lines)
        lines += list(table.lead) + ["saved in %s" % rec.path] + provenance.imported_lines(rec.meta)
        lines += ["note: " + n for n in table.notes]
        if analysis:
            lines += self._analysis_lines(*self._said_result(rec.run_id, analysis))
        elif not table.fits:
            lines.append("fits: none made by themselves (Kelvin's automatic fits are made for its own sweeps); "
                         "fit_run fits the model you choose")
        if framed:
            lines.append("pictures: look_at with run_id %s shows its %s (column %s: the last frame; frame k, from 0: "
                         "that frame); run_python reads them all from run.h5 (/frames/%s: frames x rows x columns)%s"
                         % (rec.run_id, "frames' means and maxima" if table.columns else "frame", framed, framed,
                            "; numbers: get_run_data" if table.columns else ""))
        else:
            first = next((k for k, (unit, _) in table.columns.items() if unit and k not in clocks),
                         next(iter(table.columns)))
            lines.append("numbers: get_run_data, compute (e.g. %s / max(%s)), look_at; describe_run for its card"
                         % (first, first))
        return {"text": "\n".join(lines), "run": rec.run_id, "points": len(rows), "frames": bool(framed)}

    def stop_run(self, by: str = "human") -> bool:
        """Stop the plan that is running (its on_abort steps then run); a queue it is part of stops after it.
        False if none is running."""
        live = self.live_view(10 ** 9)
        if not live or live["status"] != "running":
            return False
        self._press_stop(by)
        decline = getattr(self.approver, "decline_from", None)
        if decline is not None:   # its own card (a script's, asked from the run's thread), as Skip does: one left
            for thread in {self.lock.owner()[0], getattr(self._queue_thread, "ident", None)} - {None}:   # open
                decline(thread, "a stop by %s" % actor_text(by))   # held the stopped run (and the lab) its timeout
        self.gate.log.write("stop", by=by, account=self.user, run=live["run_id"])
        threading.Thread(target=self._after_stop, args=(by, self.gate.stop_generation), daemon=True,
                         name="kelvin-after-stop").start()
        return True

    _abort_lock = threading.Lock()

    def abort(self, said: str, why: str = "") -> None:
        """Stop what runs now (gate.request_abort; why: what stopped it when not a person, which the stopped run says),
        keeping who or what did, in words, with this stop's count on the gate (approval.stop_said): every stop the
        runtime and the portal make comes through here, so nothing names a Stop pressed earlier, by someone else, for
        a skip or a cancel."""
        with self._abort_lock:   # kept before the stop goes out: what it wakes (a wait, a queue's mark) says it at once
            self.gate.said_stop = (self.gate.stop_generation + 1, said)
            self.gate.request_abort(why)

    def _press_stop(self, by: str) -> None:
        """A Stop (stop, stop_run): a person's, by their account when signed in; Kelvin's AI's (stop_run's tool) is at
        a person's request, and the stopped run, change or card says so (the gate's stop_words)."""
        if actor_text(by).startswith(AI):
            self.abort("%s stopped the lab at a person's request" % AI, AI_STOP)
        else:
            self.abort("%s pressed Stop" % (self.user or "a person"))

    def stop_said(self) -> str:
        """Who or what made the latest stop, in words for what it stopped (approval.stop_said)."""
        return stop_said(self.gate)

    # ------------------------------------------------------------------ the scan queue

    # ------------------------------------------------------------------ the sample in the setup

    def _load_mounted(self) -> Dict[str, Any]:
        """The sample this person's data folder keeps as mounted (mounted.json), {} when none."""
        try:
            data = json.loads((self.data_dir / "mounted.json").read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and data.get("device_name") else {}
        except (OSError, ValueError):
            return {}

    SETUP_SAMPLES = "mounted_samples.json"   # Kelvin's own folder: the sample in each lab's setup, whoever mounted it

    def _setup_file(self) -> Optional[Path]:
        base = getattr(self, "lab_memory_dir", None) or getattr(self, "home", None)
        return Path(base) / self.SETUP_SAMPLES if base is not None else None

    def _setup_sample(self) -> Dict[str, Any]:
        """The sample in this lab's setup as Kelvin's own folder keeps it for everyone here, whoever mounted it and
        in whichever data folder: {} when none is kept (nothing mounted, or no such folder: a script, a test)."""
        path = self._setup_file()
        if path is None:
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            kept = (data.get("labs") or {}).get(self.lab.config.name) if isinstance(data, dict) else None
        except (OSError, ValueError, AttributeError):
            return {}
        return dict(kept) if isinstance(kept, dict) and kept.get("device_name") else {}

    def _keep_setup_sample(self, record: Dict[str, Any]) -> None:
        """The sample in this lab's setup is record now ({}: none), kept in Kelvin's own folder: its protection holds
        whoever signs in next, before anyone has after a restart, and after the data folder changes. A person's
        mounted.json alone left a protected device unprotected the moment another person signed in."""
        path = self._setup_file()
        if path is None:
            return
        try:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                labs = data.get("labs") if isinstance(data, dict) and isinstance(data.get("labs"), dict) else {}
            except (OSError, ValueError):
                labs = {}
            if record:
                labs[self.lab.config.name] = dict(record, user=self.user)
            else:
                labs.pop(self.lab.config.name, None)
            _write_json(path, {"labs": labs})
        except OSError as e:   # in force here all the same; said in Kelvin's log
            logging.getLogger("kelvin").warning("the sample in the setup could not be kept for everyone: %s", e)

    def _held_keys(self, prot: Dict[str, Any]) -> List[str]:
        """What a protection names that this lab has now: what it holds on. One of them gone later (renamed, taken
        out) holds every drive (protection_lost)."""
        held = []
        for key in protection.named(prot or {}):
            try:
                self.lab.resolve(key)
                held.append(key)
            except (KeyError, ValueError):
                continue
        return held

    def _sample_now(self) -> None:
        """Which sample is in the setup, as Kelvin starts or a person signs in: the one this person's folder keeps,
        unless the lab's own record (Kelvin's folder) says another went in since. That one, mounted by this person
        in another data folder, is theirs; another person's holds as setup_other: its protection holds for everyone
        while it is in the setup, and the runs are filed as this person's own."""
        own, setup = self._load_mounted(), self._setup_sample()
        self.setup_other = {}
        if not setup:
            self.mounted = own
        elif setup.get("user") == self.user or (own and own.get("device") == setup.get("device")
                                                and own.get("since") == setup.get("since")):
            self.mounted = {k: v for k, v in setup.items() if k != "user"}   # the lab's copy is the newest (a rename)
            if self.mounted != own:
                try:
                    _write_json(self.data_dir / "mounted.json", self.mounted)
                except OSError:
                    pass
        elif own and str(own.get("since") or "") > str(setup.get("since") or ""):   # theirs went in after (a Kelvin
            self.mounted = own                                                    # that kept no lab copy mounted it)
            self._keep_setup_sample(own)
        else:
            if own:   # theirs was taken out since: another sample went in
                self.gate.log.write("unmount", by="kelvin", device=own.get("device_name"),
                                    project=own.get("project_name"), note="another sample went into the setup since")
                try:
                    (self.data_dir / "mounted.json").unlink()
                except OSError:
                    pass
            self.mounted = {}
            self.setup_other = setup
        for rec in (self.mounted, self.setup_other):
            if rec and "held" not in rec:   # kept by an earlier Kelvin: what it holds on is what this lab has now
                rec["held"], rec["lab"] = self._held_keys(rec.get("protection") or {}), self.lab.config.name

    def sample_in_setup(self) -> None:
        """Kelvin's own folder is known now (the app and the MCP server set it after the runtime is made): the sample
        the lab's record keeps in the setup holds from now on, before anyone signs in."""
        self._sample_now()
        self._apply_protection(recheck=True)

    def _other_sample(self) -> str:
        """Another person's sample in the setup, as everyone here may read it: whose, not its name or project."""
        user = (self.setup_other or {}).get("user")
        return "%s's sample" % user if user else "another person's sample"

    def sample_held(self) -> Dict[str, Any]:
        """The sample whose protection holds now: the one mounted for this person, else one another person left in
        the setup."""
        return self.mounted or self.setup_other or {}

    def mount(self, project: Optional[str], device: Dict[str, Any], by: str = "human") -> Dict[str, Any]:
        """Record which sample is in the setup now. Every run from here on belongs to it (and to its project), and
        its protection holds (protection.py): its limits, its gates' leakage guards, and the caps written into the
        instruments ("caps" in the answer says what was written). The watches made for the sample it replaces end
        ("watches" in the answer says which)."""
        info = self.project_info(project)
        other = (self.mounted or {}).get("device") != device.get("id")
        ended = self._end_sample_watches(by) if other else []
        # where the last sample's drives tripped their guards says nothing of this one; only a person's word clears it,
        # never an agent's mount (auto mode leaves a move back there to a person)
        if other and by.startswith("human"):
            self.gate.forget_trip_points()
        self.mounted = {"project": project or None, "project_name": info.get("name") or "General",
                        "device": device.get("id"), "device_name": device.get("name"),
                        "since": datetime.now().isoformat(timespec="seconds"), "by": by,
                        "protection": device.get("protection") or {},
                        "held": self._held_keys(device.get("protection") or {}), "lab": self.lab.config.name}
        self.setup_other = {}   # whatever was in the setup is out: this one is
        (self.data_dir / "mounted.json").write_text(json.dumps(self.mounted, indent=1), encoding="utf-8")
        self._keep_setup_sample(self.mounted)
        self.gate.log.write("mount", by=by, device=self.mounted["device_name"], project=self.mounted["project_name"],
                            protection=protection.summary(self.mounted["protection"]) or None)
        self._apply_protection()
        caps = self._write_caps(by)
        return dict(self.mounted, caps=caps, watches=ended)

    def protect(self, device: Dict[str, Any], by: str = "human") -> List[str]:
        """A person changed a device's protection: if it is the mounted one, it holds from now on. Returns the caps
        written into the instruments."""
        if not self.mounted or self.mounted.get("device") != device.get("id"):
            return []
        self.mounted["protection"] = device.get("protection") or {}
        self.mounted["held"] = self._held_keys(self.mounted["protection"])
        self.mounted["lab"] = self.lab.config.name
        (self.data_dir / "mounted.json").write_text(json.dumps(self.mounted, indent=1), encoding="utf-8")
        self._keep_setup_sample(self.mounted)
        self.gate.log.write("protection", by=by, device=self.mounted.get("device_name"),
                            protection=protection.summary(self.mounted["protection"]) or None)
        self._apply_protection()
        return self._write_caps(by)

    def unmount(self, by: str = "human") -> List[str]:
        """Nothing is mounted now. The watches made for the sample that was end with it: lines saying which."""
        ended = self._end_sample_watches(by)
        if by.startswith("human"):   # as mount: a person's word that the sample is out
            self.gate.forget_trip_points()
        if self.mounted:
            self.gate.log.write("unmount", by=by, device=self.mounted.get("device_name"),
                                project=self.mounted.get("project_name"))
        elif self.setup_other:   # another person's sample: a person says it is out of the setup
            self.gate.log.write("unmount", by=by, device=self._other_sample(), note="another person's sample")
        self.mounted, self.setup_other = {}, {}
        self._keep_setup_sample({})
        self._apply_protection()
        try:
            (self.data_dir / "mounted.json").unlink()
        except OSError:
            pass
        return ended

    def _apply_protection(self, recheck: bool = False) -> None:
        """Hold this lab's instruments to the mounted device's protection, and to a person's hands-on lock.
        recheck: other instruments (Kelvin started, another lab, another person's sample), so the caps are checked
        and written again when Kelvin is next idle, in case an instrument was reset meanwhile."""
        held = self.sample_held()
        prot = held.get("protection") or {}
        self.protection_missing = protection.apply(self.lab, prot, (held.get("device_name") or "") if self.mounted
                                                   else self._other_sample())
        self._name_protection([{"project": held.get("project") if self.mounted else None}])
        # what the protection held on when it was mounted, gone now (renamed, taken out and added again): every drive
        # stays where it is or goes toward safe until a person gives the protection the new name or takes it out
        same_lab = held.get("lab", self.lab.config.name) == self.lab.config.name   # another lab's: as before
        lost = [k for k in held.get("held") or [] if k in self.protection_missing] if same_lab else []
        self.lab.protection_lost = None if not lost else (
            "the mounted device's protection names %s, which this lab no longer has (renamed, or taken out): every "
            "drive stays where it is or goes toward safe until a person gives its protection the new name (Samples) "
            "or takes it out of the setup (Lab panel)" % ", ".join(lost))
        self.lab.hands_on = self.hands
        if recheck:
            self.caps_waiting = bool(prot)

    def _name_protection(self, marks: List[Dict[str, Any]]) -> None:
        """The instruments name the devices whose protection holds (in limit refusals, descriptions and auto mode's
        reasons) only to whoever may see the work they belong to (marks): the protection holds for every chat, but the
        sample of unshared work is its own. Kelvin's own work (a queue item) says what its record may keep."""
        def shown() -> bool:
            viewer, mine = _VIEWER.get(), getattr(self._attributed, "value", None)
            if viewer is None and mine is not None:
                viewer = Viewer(chat=mine.get("chat"), project=mine.get("project"), allows=lambda _: True, whose=mine)
            token = _VIEWER.set(viewer)
            try:
                return all(self.may_see(m) for m in marks)
            finally:
                _VIEWER.reset(token)
        for inst in self.lab.instruments.values():
            inst.device_shown = shown

    def _write_caps(self, by: str) -> List[str]:
        """Write the mounted device's caps into the instruments. What can't be written yet (a plan holds the
        instruments, a source isn't at 0, an instrument is switched off) waits: Kelvin writes it when it is next
        idle (_caps_if_waiting)."""
        prot = self.sample_held().get("protection") or {}
        self.caps_waiting = False
        if not prot:
            return []
        if not self.lock.acquire(blocking=False):
            self.caps_waiting = True
            return ["the instruments' own caps are written when Kelvin is idle (now %s)" % (self.busy_shown() or "busy")]
        started = time.time()
        try:
            with self.gate.acting_as(by):
                lines, done = protection.write_caps(self.gate, self.lab, prot)
            self.caps_waiting = not done
            return lines + protection.outside(self.lab, prot)
        except Exception as e:
            self.caps_waiting = True
            return ["the instruments' own caps were not written: %s" % e]
        finally:
            self._look_after(started)
            self.lock.release()

    def _caps_if_waiting(self) -> None:
        if self._beside_here():   # beside a run: the caps go into every instrument it holds, so they wait for the lab
            return
        if self.caps_waiting and self.sample_held():
            self._write_caps("sample protection")

    @contextlib.contextmanager
    def _device_protection(self, meta: Dict[str, Any]) -> Iterator[List[str]]:
        """A plan that names another device (device: D5, on the mounted chip) is held to that device's protection
        too, for that run: the tighter of the two holds. Yields lines saying so (none when nothing changes)."""
        self.running_meta = meta   # whose the running plan is: phones through the hub leave unshared runs out
        m = self.mounted or {}
        dev: Dict[str, Any] = {}
        if meta.get("device") and meta.get("device") != m.get("device"):
            dev = next((d for d in self.project_info(meta.get("project")).get("devices") or []
                        if d.get("id") == meta.get("device")), {})
        extra = dev.get("protection") or {}
        # kept with the run, in words: the protection that held it (run_provenance, its reports, the ELN)
        held = protection.combine(self.sample_held().get("protection") or {}, extra) if extra else \
            self.sample_held().get("protection") or {}
        try:
            meta["protection"] = protection.summary(held, self.lab) if held else []
        except Exception:   # words about it never stop a run
            meta["protection"] = []
        if not meta["protection"]:
            meta.pop("protection")
        if not extra:
            try:
                yield []
            finally:
                self.running_meta = {}
            return
        both = protection.combine(m.get("protection") or {}, extra)
        names = [n for n in (m.get("device_name") if m.get("protection") else None, dev.get("name")) if n]
        ranges: Dict[Tuple[str, str], Any] = {}   # the sources' ranges as they were: put back after the run
        for inst, param, _, _ in protection.caps(self.lab, both):
            if inst.enabled and inst.card.range_owner(param) is not None:
                try:
                    ranges[(inst.name, param)] = inst.read(param)
                except Exception:
                    pass
        protection.apply(self.lab, both, " and ".join(names))
        self._name_protection([{"project": m.get("project")}, meta])
        try:
            lines, _ = protection.write_caps(self.gate, self.lab, both)
            yield ["held to %s's protection for this run: %s" % (dev.get("name"), "; ".join(
                protection.summary(extra, self.lab)))] + lines
        finally:
            self.running_meta = {}
            self._apply_protection()
            for (name, param), value in ranges.items():   # only while the source is at safe (the gate's rule)
                try:
                    if value is not None and self.lab.instruments[name].read(param) != value:
                        self.gate.set(name, param, value)
                except Exception:
                    pass

    def mounted_view(self) -> Optional[Dict[str, Any]]:
        """The mounted sample with its protection in words (the Lab panel and the phone). Another person's, still in
        the setup, shows as theirs: its protection holds; its project is theirs to name."""
        m = self.sample_held()
        if not m:
            return None
        lost = getattr(self.lab, "protection_lost", None)
        if self.mounted:
            return dict(self.mounted, protection_lines=protection.summary(self.mounted.get("protection") or {},
                                                                          self.lab),
                        protection_missing=self.protection_missing, protection_lost=lost)
        return {"device": None, "device_name": self._other_sample(), "project": None, "project_name": "",
                "since": m.get("since"), "by": m.get("by"), "another_person": True,
                "protection": m.get("protection") or {}, "protection_missing": self.protection_missing,
                "protection_lines": protection.summary(m.get("protection") or {}, self.lab), "protection_lost": lost}

    def keep_hands(self, hands: Optional[Dict[str, Any]]) -> None:
        """At start: a hands-on lock that was on when Kelvin closed is on again, with what it set to safe (changed),
        which its unlock says."""
        self.hands = hands or None
        self.lab.hands_on = self.hands

    hands_saved: Any = None   # keeps the lock across restarts (settings.set_hands_on); set by the app
    _hands_io = threading.Lock()

    def save_hands(self) -> None:
        """The hands-on lock kept as it is now, with what it set to safe, for after a restart: read and kept under one
        lock, so an unlock's save is never overtaken by an older look at the lock (the background's, below)."""
        if self.hands_saved is None:
            return
        with self._hands_io:
            self.hands_saved(self.hands)

    # ------------------------------------------------------------------ hands on the sample

    def hands_on(self, by: str) -> List[str]:
        """A person is about to touch the sample (connect it, rewire, flip a breakout box): stop what runs, bring
        everything that applies something to the sample (sources, excitations, light, RF) to safe with its outputs
        off, and hold every drive where it is until a person unlocks (hands_off). Temperature, field and positions
        stay as they are. Measuring still works. Waits HANDS_WAIT_S for a stopped plan to finish its own safe-stop
        steps (a magnet's ramp down can take half an hour); past that it says so, and the rest goes to safe in the
        background as soon as the stopped work has ended, unless a person has unlocked meanwhile."""
        hands = {"by": by, "since": datetime.now().isoformat(timespec="seconds")}
        self.hands = hands
        self.lab.hands_on = self.hands   # at once: nothing moves away from safe from here on, even before the stop lands
        self.stop(by, report=False)
        what = self.held_by()
        if self.lock.acquire(timeout=HANDS_WAIT_S):
            try:
                return self._hands_to_safe(by)
            finally:
                self.lock.release()

        def later() -> None:
            # as Bring to safe waits (_rescue_lab): for stopped work still on its way to safe, RESCUE_MAX_S at most;
            # for work stuck on an instrument, RESCUE_WAIT_S; then beside it. Hands on the sample once waited up to
            # 15 minutes behind a run stuck on a hung adapter, sources and lasers on meanwhile
            with self._rescue_lab() as beside:
                if self.hands is not hands:   # a person unlocked, or locked again, meanwhile
                    return
                lines = self._hands_to_safe(by, beside=bool(beside))
                try:   # what it set to safe, kept with the lock: the portal kept the lock before this was known, and
                    self.save_hands()   # after a restart the unlock said nothing of a compliance left at 1 nA
                except Exception:
                    logging.getLogger("kelvin").exception("the hands-on lock could not be kept")
                if beside:   # never gone ahead beside without a word: what it reached, and what is still on, said
                    left = self.left_on(look=True)
                    self.notifier("alarm", "Hands on: the stopped work hadn't ended", "%s; what reaches the sample "
                                  "went to safe: %s%s" % (beside, "; ".join(lines)[:600],
                                                          "; still on: %s" % ", ".join(left) if left else ""))
        threading.Thread(target=later, daemon=True, name="kelvin-hands-on").start()
        return ["Kelvin stopped %s, which is still ending: everything that reaches the sample goes to safe as soon as "
                "it has. Nothing moves away from safe meanwhile." % what]

    def _hands_to_safe(self, by: str, beside: bool = False) -> List[str]:
        """Hands on the sample, with the lab (beside: without it, the stopped work never having let go): what reaches
        the sample to safe, outputs off; the rest held or kept."""
        started = time.time()
        lines: List[str] = []
        kept: List[str] = []
        held: List[str] = []
        with self.gate.acting_as(by):
            sample: List[str] = []
            for name, inst in self.lab.instruments.items():
                if not inst.enabled:
                    continue
                if protection.applies_to_sample(inst.card):
                    sample.append(name)
                else:
                    (held if protection.holds_position(inst.card) else kept).append(name)
            # side by side: one held by a hung call never keeps another's output on (gate.to_safe_many). The lab's
            # hold is for stops: an excitation it holds once stayed on under a person's hands, and went unsaid
            done = self.gate.to_safe_many(sample, hold=False)
            lines += [r.message for r in done]
        if self.hands is not None:   # what it set to safe stays there after the unlock, which says so (hands_off)
            self.hands["changed"] = [[r.target, r.before, r.value] for r in done
                                     if r.ok and r.action == "set" and r.before is not None]
        moved = {str(r.target).split(".")[0] for r in done}
        safe = [n for n in sample if n not in moved]
        if lines and safe:   # named too: a laser already off went unsaid, and a person opened its row to see
            lines.append("already at safe: %s" % ", ".join(safe))
        lines = lines or ["everything that reaches the sample was already at safe"]
        if kept:   # a field at 1 T was "kept as they are (they don't touch the sample)": said as it is, and why kept
            try:
                still = self.left_on(look=beside, names=kept)
            except Exception:   # never a reason the lock's account fails: what it set to safe is done
                still = []
            lines.append("kept as they are (the sample's surroundings and meters: Hands on the sample changes no "
                         "temperature or field): %s%s" % (", ".join(kept), "; still away from safe among them: %s"
                                                          % ", ".join(still) if still else ""))
        if held:
            lines.append("held where they are, nothing on them moves until you unlock: %s" % ", ".join(held))
        self.gate.log.write("hands_on", by=by, steps=lines, beside=beside or None)
        if not beside:
            self._look_after(started)
        return lines

    def pin_set(self) -> bool:
        """Whether the lab owner's PIN is set (a runtime with no PIN store has none)."""
        try:
            return self.owner is not None and bool(self.owner.is_set)
        except Exception:
            return False

    def set_owner_pin(self, pin: Any, old: Any = None, by: str = "human") -> bool:
        """Set, change or remove the lab owner's PIN (accounts.OwnerPin.set: ValueError for a wrong old one); whether
        one is set after. Removed, auto mode goes back to asking: it needs the PIN (set_approval_mode), and it once ran
        on with none, lab_status saying both that it was on and that it couldn't be (review of 0.3.61)."""
        self.owner.set(pin, old)
        if not self.pin_set() and self.gate.auto:
            self.set_approval_mode("ask", by)
        return self.pin_set()

    def owner_check(self, pin: Any) -> None:
        """PermissionError (why, in words) unless no owner's PIN is set or this is it (accounts.OwnerPin)."""
        why = self.owner.check(pin) if self.owner is not None else None
        if why:
            raise PermissionError(why)

    def hands_off(self, by: str, pin: Any = None) -> List[str]:
        """The person is done with the sample: drives may move again (each still within limits and approvals).
        The mounted device's caps are written into the instruments again, in case one was replaced or reset. With
        an owner's PIN set, only with it (PermissionError). Two flags: no lab lock, so it never waits behind a run (the
        caps wait for Kelvin to be idle, as always)."""
        self.owner_check(pin)
        changed = (self.hands or {}).get("changed") or []
        self.hands = None
        self.lab.hands_on = None
        self.gate.log.write("hands_off", by=by)
        self.audit_event("Hands on the sample unlocked", by)
        # what the lock set to safe stays there: a compliance at 1 nA went on to the next scans' cards unsaid. It is
        # offered back, never restored by itself (the lab's owner, 2026-12-23): the Lab panel keeps the offer until a
        # person answers it (restore_offer_view), where a toast that faded once said it (Jordan, F031)
        stays = []
        offer = []
        for key, before, value in changed:
            try:
                spec = self.lab.resolve(key)[1]
                stays.append("%s %s (was %s)" % (key, spec.show(value), spec.show(before)))
                offer.append([key, before, value])
            except (KeyError, ValueError):
                continue
        self.restore_offer, self.restore_said = offer, {}
        said = ["Still at safe after Hands on the sample (set again what your next measurement needs, or Set them "
                "back in the Lab panel): %s" % ", ".join(stays)] if stays else []
        return said + self._write_caps(by)

    def restore_offer_view(self) -> List[Dict[str, Any]]:
        """What the last Hands on the sample set to safe and a person may set back, for the Lab panel: each still at
        the value the lock left it at, by what the panel last read (one changed since is no longer offered), and why
        one a Set them back didn't set is still here (said). Nothing here is restored without a person's press
        (restore_after_hands), and that is a gated set as any other."""
        if self.hands or not self.restore_offer:
            return []
        out = []
        for key, before, value in list(self.restore_offer):
            instr, _, param = key.partition(".")
            now = (self._status.get(instr) or {}).get(param, value)
            try:
                spec = self.lab.resolve(key)[1]
            except (KeyError, ValueError):
                continue
            if now != value:
                continue
            out.append({"key": key, "label": words.label(self.lab.instruments[instr], spec), "now": spec.show(value),
                        "was": spec.show(before), "drive": spec.is_drive, "said": self.restore_said.get(key, "")})
        return out

    def restore_after_hands(self, by: str, keys: Optional[Iterable[str]] = None) -> List[str]:
        """A person's Set them back: each setting the last Hands on the sample set to safe (keys: only these) back to
        what it was, one gated set at a time, as that person's (a card asks where it drives the sample harder, as any
        set does), in the order that undoes the lock: a switch on before the levels it applies, which the gate parks at
        safe as it goes on (a source's 500 mV was set back while its output was off, then parked at 0 V as the output
        went on). One answered leaves the offer: set, or declined. One refused, or not run (the lab busy, a Stop), stays
        offered with why (restore_offer_view), as does all of it while another Set them back still asks."""
        if not self._restoring.acquire(blocking=False):
            return ["Set them back is still asking: answer its cards in the Lab panel"]
        try:
            wanted = set(keys) if keys is not None else None
            said = []
            for key, before, value in reversed(list(self.restore_offer)):   # Hands on's order, undone
                if wanted is not None and key not in wanted:
                    continue
                instr, _, param = key.partition(".")
                with self.gate.acting_as(by):
                    line, result = self._set(instr, param, before)
                said.append(line)
                if result is not None and (result.ok or result.action == "declined"):
                    self.restore_offer = [x for x in self.restore_offer if x[0] != key]
                    self.restore_said.pop(key, None)
                else:
                    self.restore_said[key] = line
            return said
        finally:
            self._restoring.release()

    def restoring(self) -> bool:
        """Whether a Set them back is under way (its cards may be waiting)."""
        return self._restoring.locked()

    def keep_at_safe(self, by: str) -> None:
        """A person's Keep at safe: the offer goes; what Hands on the sample set to safe stays there."""
        if self.restore_offer:
            self.gate.log.write("hands_restore", by=by, kept=[k for k, _, _ in self.restore_offer])
        self.restore_offer, self.restore_said = [], {}

    # ------------------------------------------------------------------ governance: roles, config history, the owner

    versions: Any = None   # the lab's config history (configversions.ConfigVersions); set by the app
    roles: Any = None      # the lab's roles, on top of the owner's PIN (accounts.LabRoles); set by the app
    accounts: Any = None   # the accounts on this computer (accounts.Accounts): an operator's password for a trainee

    def role(self) -> Optional[str]:
        """The signed-in person's role in this lab: None while it has no roles (everyone as before), else owner,
        operator or trainee (a person the owner gave no role, and nobody signed in, are trainees)."""
        return self.roles.role(self.user) if self.roles is not None else None

    def not_for_trainees(self, what: str) -> None:
        """PermissionError for a trainee: limits, the lab config, the cards' limits and reviews and auto mode are an
        operator's or the owner's (accounts.LabRoles)."""
        if self.role() == "trainee":
            from ..accounts import RoleRefused, trainee_refusal
            raise RoleRefused(trainee_refusal(what))

    def vouched(self, approver: Any = None, pin: Any = None) -> Optional[Dict[str, Any]]:
        """None when the person's own yes counts (no roles, an operator or the owner). For a trainee: who confirms
        it, checked (accounts.LabRoles.vouch: an operator's or the owner's password, or the owner's PIN), or
        PermissionError saying why not."""
        if self.role() != "trainee":
            return None
        given = approver if isinstance(approver, dict) else {}
        return self.roles.vouch(self.accounts, self.owner, given.get("name"), given.get("password"), pin)

    def config_changed(self, by: str, why: str = "", kind: str = "",
                       rollback: Optional[int] = None) -> List[Dict[str, Any]]:
        """After the lab config or the lab's cards changed: each changed file kept as a version in the lab's config
        history (configversions.py), with who (by, and the account signed in with its role), when and why. A change
        that widens Kelvin's reach is said in the lab's record and goes to the owner. Returns the new versions."""
        if self.versions is None:
            return []
        try:
            made = self.versions.sync(by, self.user, self.role(), why, kind, rollback=rollback)
        except OSError as e:   # the change stands; the record says the history missed it
            self.gate.log.write("config_history", by=by, problem=str(e)[:200])
            return []
        self._kept_versions(made, by, why)
        return made

    def config_noticed(self) -> List[Dict[str, Any]]:
        """The lab config and cards as they are now, against the history: an edit made outside Kelvin (by hand) is
        kept as a version of its own, and told to the owner when it widens Kelvin's reach; the first time, the files
        as Kelvin found them. Called when Kelvin starts and when the lab config or its history is opened."""
        if self.versions is None:
            return []
        try:
            made = self.versions.notice()
        except OSError:
            return []
        self._kept_versions([v for v in made if v.get("kind") != "first"], "outside Kelvin", "")
        return made

    def _kept_versions(self, made: List[Dict[str, Any]], by: str, why: str) -> None:
        for v in made:
            self.gate.log.write("config_version", by=by, version=v["n"], file=v["subject"], title=v.get("title"),
                                kind=v.get("kind"), why=why or None, rollback=v.get("rollback"),
                                changes=[c["text"] for c in v["changes"]][:20])
        widened = [c["text"] for v in made for c in v["changes"] if c["safety"]]   # each names its card
        if widened:
            self._tell_owner(widened, by, why, [v["n"] for v in made])

    def audit_event(self, what: str, by: str, why: str = "", widens: bool = True, **fields: Any) -> None:
        """A change to who may do what that is no file's (auto mode on, Hands on the sample unlocked, the lab's
        roles, the owner's PIN): kept in the config history's record; told to the owner when it widens Kelvin's
        reach."""
        if self.versions is not None:
            try:
                self.versions.event(what, by, self.user, self.role(), why, widens, **fields)
            except OSError:
                pass
        if widens:
            self._tell_owner([what], by, why)

    def _tell_owner(self, lines: List[str], by: str, why: str = "", versions: Optional[List[int]] = None) -> None:
        """A safety change, to the lab owner wherever they set (notify.Notifier.tell_owner) and the in-app list."""
        role = self.role()   # by in words: "Kelvin (agent)" once reached the owner as it is kept (2026-12-23)
        person = "%s%s, %s" % (self.user, " (%s)" % role if role else "", actor_text(by)) if self.user else \
            actor_text(by)
        title = "%s: %s%s" % (self.lab.config.name, lines[0], " (and %d more)" % (len(lines) - 1)
                              if len(lines) > 1 else "")
        text = "\n".join(["By %s at %s:" % (person, time.strftime("%H:%M"))] + ["- " + line for line in lines[:12]]
                         + (["Why: " + why] if why else [])
                         + ["Kelvin keeps every version: Settings, Instruments, Lab config history%s."
                            % (" (#%s)" % ", #".join(map(str, versions)) if versions else "")])
        try:
            self.notifier.tell_owner(title[:200], text[:1500])
        except Exception:   # telling never undoes the change; the history has it
            pass

    def _attribute(self, plan: Optional[Plan], project: Optional[str] = None, incognito: Optional[bool] = None,
                   unshared: Optional[bool] = None, legacy: bool = False) -> Dict[str, Any]:
        """Which project and sample a run belongs to, and whose work it is: the plan's own device:, else the mounted
        device, else the project of the chat that started it (or queued it: attribution); runs outside every project
        go to General. Unshared work stays apart: the run of an incognito chat, of a chat that keeps unshared work's
        marks or of a chat in an unshared (unpublished, confidential or model-limited) project never goes under
        another project's sample, nor does any chat's run go under the sample of another project's unshared work
        (_apart says why, for the chat). Work outside every chat (a person's from the Queue pane, an agent's over
        MCP) goes under the mounted sample, as it always has, and keeps that project's marks when it is unshared
        work. A run keeps the chat that started it, the rules and marks it ran under, and who made it: runs of
        unshared work, and anyone else's, are never shared on the Kelvin hub, and only chats inside that work see them
        (may_see). project, incognito, unshared: in place of the attribution's. legacy: queued before Kelvin noted
        these; held like older runs."""
        whose = dict(self.attribution)
        for key, value in (("project", project), ("incognito", incognito), ("unshared", unshared)):
            if value is not None:
                whose[key] = value
        m = self.mounted
        incognito = bool(whose.get("incognito"))
        chat_pid = None if incognito else whose.get("project")
        pid = m.get("project") if m else chat_pid
        in_chat = bool(whose.get("chat") or incognito or whose.get("unshared") or chat_pid)
        apart = ""
        # the sample in the setup is another project's; an incognito chat's run goes under none, General's too (its
        # project was None as General's is, and the run went under the General sample)
        if m and in_chat and (incognito or (pid or None) != (chat_pid or None)):
            if incognito:
                apart = "an incognito chat's runs go under no project or sample"
            elif whose.get("unshared") or self.project_info(chat_pid).get("unshared"):
                apart = "this chat's work is unshared, and the mounted sample is another project's"
            elif self.project_info(pid).get("unshared"):
                apart = "the mounted sample is another project's unshared work"
            if apart:
                pid, m = chat_pid, {}
        info = self.project_info(pid)
        out = {"project": pid, "project_name": info.get("name") or "General",
               "device": m.get("device") if m else None,
               "device_name": m.get("device_name") if m else None, "user": self.user}
        if not in_chat and m and info.get("unshared"):   # outside every chat, on unshared work's sample: its marks
            whose.update({k: info[k] for k in ("confidential", "unpublished") if info.get(k)})
            if info.get("private") and info.get("rules"):
                whose["rules"] = info["rules"]
        if whose.get("chat"):
            out["chat"] = whose["chat"]
        if incognito:
            out["incognito"] = True
        if whose.get("unshared"):
            out["unshared"] = True
        if whose.get("rules"):   # the model rules it ran under, which stay with it
            out["rules"] = whose["rules"]
        if whose.get("confidential"):
            out["confidential"] = True
        if whose.get("unpublished"):
            out["unpublished"] = True
        if legacy:
            out["legacy"] = True
        if apart:   # said to the chat that started it, never kept with the run
            out["_apart"] = apart
        if plan is not None and plan.device:   # a lab's script (no plan) goes under the mounted device
            dev = next((d for d in info.get("devices") or []
                        if d["id"] == plan.device or d["name"].lower() == plan.device.lower()), None)
            out["device"], out["device_name"] = (dev["id"], dev["name"]) if dev else (None, plan.device)
        self._stamp_chain(out)
        return out

    def queue_show(self) -> str:
        return self._queue_text()

    def _queue_text(self, last: bool = True) -> str:
        """The queue in lines, as the viewer of this thread may see it: an item of unshared work it may not see shows
        only its place and state. last: with the account of the last run (queue_show's; an edit's answer says only
        where it is)."""
        if _VIEWER.get() is None:
            return self.queue.text(last=last)
        cache: Dict[Any, Any] = {}
        return self.queue.text(lambda item: not self.may_see(item.whose(), cache), last=last)

    def queue_view(self) -> Dict[str, Any]:
        """The queue for the portal's Sequence (and /api/state, polled every few seconds): ScanQueue.view, its
        saved queues, and for each item a line saying what it does (summary); a script item's settings with their
        values in its file and the values it runs with (settable, notes, params), a step's set values, wait and the
        reading it settles (set, wait, stabilize); the colour and name a person gave its library entry (an item it
        ran from, or the same script or scan); the running item's progress ({done, total, eta_s, phase,
        run_id} of its run, or a step's {phase: stabilize | wait, until}). What costs is kept: a file is read again
        only when it changed (its time and size), and only what an item's text says is worked out again when it
        changes."""
        view = self.queue.view()   # the queue itself: in memory
        # what the Sequence shows of each item reads files (the saved queues, the library, each script's settings,
        # a module's place in the scripts folders): worked out on a thread of its own, one at a time, and waited for
        # SEQ_VIEW_S at most. Past it (a data or scripts folder on a share that stalls) the items as they are now, with
        # what was worked out of them last: a poll never holds a thread, nor Skip and Pause, behind a stalled share
        end = time.monotonic() + SEQ_VIEW_S
        while True:
            with self._seq_flight_lock:
                flight = self._seq_flight
                if flight is None or not flight.is_alive():
                    flight = self._seq_flight = threading.Thread(target=self._seq_decorate, args=(dict(view),),
                                                                 name="kelvin-sequence-view", daemon=True)
                    flight.start()
            flight.join(max(0.0, end - time.monotonic()))
            last = self._seq_last
            if last.get("changed") == view["changed"] or flight.is_alive() or time.monotonic() >= end:
                break   # this queue's, or the time is up (the one under way was for an earlier queue: once more)
        view["saved"] = list(last.get("saved") or [])
        shown = last.get("items") or {}
        view["items"] = [self._seq_merged(raw, shown.get(raw.get("id"))) for raw in view["items"]]
        return view

    def _seq_decorate(self, view: Dict[str, Any]) -> None:
        """queue_view's reading of files, on its own thread: what it found kept for the views after (_seq_last)."""
        try:
            saved_dir = self.data_dir / "queues"
            try:
                st = saved_dir.stat()
                stamp: Any = (str(saved_dir), st.st_mtime_ns)
            except OSError:
                stamp = (str(saved_dir), None)
            if self._seq_saved[0] != stamp:
                self._seq_saved = (stamp, saved_queues(saved_dir))
            try:
                with self._seq_lock:
                    items = self._seq_view_items(view["items"], view["changed"])
            except Exception:   # a display never stands in the way of the queue
                items = view["items"]
            self._seq_last = {"changed": view["changed"], "saved": list(self._seq_saved[1]),
                              "items": {i.get("id"): i for i in items}}
        except Exception:
            pass

    @staticmethod
    def _seq_merged(raw: Dict[str, Any], shown: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """An item as the queue has it now, with what the Sequence worked out of it last (its summary, settings,
        colour, its library entry's name, progress)."""
        if shown is None:
            return raw
        out = dict(raw)
        for k, v in shown.items():
            if k not in raw or k == "name":
                out[k] = v
        return out

    def _seq_settable(self, text: str) -> Dict[str, Any]:
        """A script item's settings with their values in its file ({name: value}), as its block has them."""
        with self._seq_lock:
            return self._seq_settings(self._seq_file(load_script_item(text), self.queue.changed), {})["settable"]

    def _seq_view_items(self, items: List[Dict[str, Any]], changed: float) -> List[Dict[str, Any]]:
        """The items of queue_view with what the Sequence shows of each (queue_view)."""
        import os
        colors, names, by_file = self._seq_library()
        stamps: Dict[str, Optional[Tuple[int, int]]] = {}   # each file looked at once per view
        out = []
        for raw in items:
            item = dict(raw)
            text = str(item.get("text") or "")
            kept = self._seq_items.get(item["id"])
            if kept is None or kept[0] != text:
                kept = (text, self._seq_static(item))
                self._seq_items[item["id"]] = kept
            static = dict(kept[1])
            spec = static.pop("_spec", None)
            item.update(static)
            entry = item.get("library")
            if spec is not None:   # a script: its file's settings, as they are now
                path = self._seq_file(spec, changed)
                item.update(self._seq_settings(path, stamps))
                if path is not None and not entry:
                    entry = by_file.get(os.path.normcase(str(path)))
            elif item.get("kind") == "plan" and not entry:
                entry = by_file.get(text.strip())
            if entry and colors.get(entry):
                item["color"] = colors[entry]
            if entry and names.get(entry):
                item["name"] = names[entry]
            if item.get("status") == "running":
                progress = self._seq_progress(item["id"])
                if progress is not None:
                    item["progress"] = progress
            out.append(item)
        if len(self._seq_items) > 2 * len(items) + 50:   # items gone from the queue
            ids = {i["id"] for i in items}
            self._seq_items = {k: v for k, v in self._seq_items.items() if k in ids}
        return out

    def _seq_static(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """What an item's text alone says, for its block: its summary, and a step's set values, wait and the reading it
        settles (stabilize), a script's values (params) and its parsed form (_spec, for its file). Worked out once per
        text."""
        from ..scanlibrary import summary
        kind, text, out = item.get("kind"), str(item.get("text") or ""), {"summary": ""}   # type: ignore[var-annotated]
        try:
            if kind == "plan":
                out["summary"] = summary(load_yaml(text), self._unit_of)
            elif kind == "step":
                step = load_step(text)
                out["wait"] = step.wait
                out["set"] = _json_safe({"%s.%s" % (i, p): v for i, p, v in step.sets})
                out["stabilize"] = step.stabilize.key if step.stabilize is not None else None   # the reading it settles
                out["summary"] = self._step_words(step)
            elif kind == "script":
                spec = load_script_item(text)
                out["params"] = _json_safe(dict(spec.params))
                out["summary"] = " · ".join(
                    ([", ".join("%s = %s" % (k, _plain(v)) for k, v in spec.params.items())] if spec.params else [])
                    + ([" ".join(spec.args)] if spec.args else []))
                out["_spec"] = spec
        except Exception:
            pass
        if out["summary"].strip().lower() == str(item.get("name") or "").strip().lower():
            out["summary"] = ""   # a Wait block called "wait 10 min" says nothing more under its name
        return out

    def _step_words(self, step: Any) -> str:
        """A step in a few words: "magnet.B → 500 mT · settle tc.T · wait 10 min"."""
        from ..scanqueue import span_words
        parts = []
        for instr, param, value in step.sets:
            key = "%s.%s" % (instr, param)
            spec = self._spec(key)
            try:
                shown = spec.show(spec.coerce(value)) if spec is not None else _plain(value)
            except Exception:
                shown = _plain(value)
            parts.append("%s → %s" % (key, shown))
        if step.stabilize is not None:
            parts.append("settle %s" % step.stabilize.key)
        if step.wait:
            parts.append("wait %s" % span_words(step.wait))
        return " · ".join(parts)

    def _seq_file(self, spec: ScriptItem, changed: float) -> Optional[Path]:
        """The file a script item runs (one of the lab's experiments' versions, a run's script.py for a version:, or
        the script in the scripts folders or the library), found once: finding a bare name walks the scripts folders.
        One not found is looked for again only after the queue changed."""
        from .. import scriptrun
        folders = self._script_folders()
        key = (spec.path, spec.version or "", tuple(folders))
        hit = self._seq_found.get(key)
        if hit is not None and (hit[0] is not None or hit[1] == changed):
            return hit[0]
        path: Optional[Path] = None
        try:
            kept = self._kept_version(spec.path)
            if kept is not None:
                path = Path(kept.path)
            elif spec.version:
                path = self._run_dir(spec.version) / "script.py"
            else:   # on a thread of its own, waited for a moment: a look through the scripts folders (a bare name, a
                # module's) never holds the portal's view of the sequence; what it finds is kept for the next look
                looking = self._seq_looking.get(key)
                if looking is not None and looking.is_alive():
                    return None   # a look for it is still under way (its share stalls): one at a time, never a pile
                chosen = self.library.chosen()
                box: Dict[str, Any] = {}

                def look() -> None:
                    try:
                        box["path"] = scriptrun.locate(spec.path, folders, chosen)
                    except Exception:
                        box["path"] = None
                    if len(self._seq_found) > 500:
                        self._seq_found.clear()
                    self._seq_found[key] = (box["path"], changed)
                    self._seq_looking.pop(key, None)
                thread = threading.Thread(target=look, name="kelvin-sequence-look", daemon=True)
                if len(self._seq_looking) > 500:
                    self._seq_looking = {k: t for k, t in self._seq_looking.items() if t.is_alive()}
                self._seq_looking[key] = thread
                thread.start()
                thread.join(0.5)
                if "path" not in box:
                    return None   # still looking: shown without its settings until it is found
                return box["path"]
        except Exception:
            path = None
        if len(self._seq_found) > 500:
            self._seq_found.clear()
        self._seq_found[key] = (path, changed)
        return path

    def _seq_settings(self, path: Optional[Path], stamps: Dict[str, Optional[Tuple[int, int]]]) -> Dict[str, Any]:
        """A script's settings with their values in its file ({settable, notes}, and problem when it can't be read),
        read again only when the file changed (its time and size). stamps: the files looked at in this view."""
        from .. import scriptrun
        if path is None:
            return {"settable": {}, "notes": {}, "problem": "not found"}
        key = str(path)
        if key not in stamps:
            try:
                st = path.stat()
                stamps[key] = (st.st_mtime_ns, st.st_size)
            except OSError:
                stamps[key] = None
        stamp = stamps[key]
        if stamp is None:
            for k, (found, _) in list(self._seq_found.items()):   # looked for again once the queue changes
                if found is not None and str(found) == key:
                    self._seq_found[k] = (None, -1.0)
            return {"settable": {}, "notes": {}, "problem": "%s is not there" % path.name}
        hit = self._seq_read.get(key)
        if hit is not None and hit[0] == stamp:
            return dict(hit[1])
        try:
            found = scriptrun.parameters(scriptrun.source_of(path))
            out: Dict[str, Any] = {"settable": _json_safe({q.name: q.value for q in found}),
                                   "notes": {q.name: q.note for q in found if q.note}}
        except scriptrun.ScriptError as e:
            out = {"settable": {}, "notes": {}, "problem": str(e)}
        if len(self._seq_read) > 500:
            self._seq_read.clear()
        self._seq_read[key] = (stamp, out)
        return dict(out)

    def _seq_library(self) -> Tuple[Dict[str, str], Dict[str, str], Dict[str, str]]:
        """The colours and names people gave their library's entries ({entry id: colour}, {entry id: name}: only
        those they named), and those entries by a script's file or a scan's text ({file or text: entry id}), read
        again only when library.json changes."""
        import os
        path = self.library.path
        try:
            st = path.stat()
            stamp: Any = (str(path), st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = (str(path), None, None)
        if self._seq_lib[0] != stamp:
            try:
                entries = self.library.entries() if stamp[1] is not None else []
            except OSError:
                entries = []
            colors = {e["id"]: str(e["color"]) for e in entries if e.get("color")}
            names = {e["id"]: str(e["name"]) for e in entries if e.get("named") and e.get("name")}
            by_file: Dict[str, str] = {}   # a script's entry by its file; a scan's by its text (one dragged in)
            for e in entries:
                if e["id"] in colors or e["id"] in names:
                    if e.get("kind") == "script" and e.get("path"):
                        by_file[os.path.normcase(str(e["path"]))] = e["id"]
                    elif e.get("kind") == "plan" and e.get("text"):
                        by_file[str(e["text"]).strip()] = e["id"]
            self._seq_lib = (stamp, colors, names, by_file)
        return self._seq_lib[1], self._seq_lib[2], self._seq_lib[3]

    def _seq_progress(self, item_id: str) -> Optional[Dict[str, Any]]:
        """How far the running item is: its run's points ({done, total, eta_s, lab_eta_s, phase, run_id}: a script's
        has no total; lab_eta_s, the time left on a simulated lab's own clock: lab_time_left), or a step's {phase:
        stabilize | wait, until: when it ends at the latest, epoch seconds}."""
        step = self._queue_step_now
        if step is not None and step.get("item") == item_id:
            return {"phase": step["phase"], "until": step["until"]}
        with self._live_lock:
            live = self.live
            if live is None or live.get("status") != "running" or live.get("queue_item") != item_id:
                return None
            return {"done": live.get("done") or 0, "total": live.get("total"), "eta_s": live.get("eta_s"),
                    "lab_eta_s": self.lab_time_left(live), "phase": live.get("phase"), "run_id": live.get("run_id")}

    def _queue_problems(self, text: str) -> List[str]:
        """What stops an item from running on this lab, before it joins the queue. It is checked beside whatever
        else Kelvin does (a scan running): what the check reads of an instrument is read as any reading is."""
        kind, _ = parse_item(text)
        if kind == "plan":
            return RunEngine(_ReadingGate(self)).validate(self._plan(text))
        if kind == "script":   # found, readable as Python, its values its own, its drives' ranges within their
            from .. import scriptrun   # limits; the rest is checked as it starts
            try:
                spec = load_script_item(text)
                self._script_text(spec)
                declared = scriptrun.declared_drives(self.lab, spec.drives)
            except (scriptrun.ScriptError, KeyError, OSError) as e:
                return [e.args[0] if e.args else str(e)]
            errors = []
            for key, values in declared.items():
                inst, pspec = self.lab.resolve(key)
                lim = inst.limits(pspec.name)
                beyond = [v for v in values if pspec.numeric and lim and not lim[0] <= v <= lim[1]]
                if beyond:
                    errors.append("drives: %s %s is outside the limits [%s, %s]" % (
                        key, pspec.show(beyond[0]), num(lim[0]), num(lim[1])))
            return errors
        step, errors = load_step(text), []
        for instr, param, value in step.sets:
            try:
                inst, spec = self.lab.resolve("%s.%s" % (instr, param))
                if spec.set_cmd is None:
                    errors.append("%s.%s is read-only" % (instr, param))
                    continue
                target = spec.coerce(value)
                lim = inst.limits(param)
                if spec.numeric and lim and not lim[0] <= target <= lim[1]:
                    errors.append("%s.%s %s is outside the limits [%s, %s]" % (instr, param, spec.show(target),
                                                                            num(lim[0]), num(lim[1])))
            except (KeyError, ValueError) as e:
                errors.append(e.args[0] if e.args else str(e))
        if step.stabilize:
            spec = self._spec(step.stabilize.key)
            if spec is None or spec.get_cmd is None:
                errors.append("%s cannot be read" % step.stabilize.key)
        return errors

    @_lookups_kept
    def queue_add(self, text: str, position: Optional[int] = None, note: str = "", by: str = "agent",
                  then_pause: bool = False) -> str:
        try:
            text = self._named(text)   # the lab's own names as instrument.parameter, as the queue keeps an item
            problems = self._queue_problems(text)
        except PlanError as e:
            return "not added: %s" % e
        if problems:
            return "not added: " + "; ".join(problems[:5])
        item = self._queue_put(text, position, note, by, then_pause)
        return "added %s %s as #%d of %d" % (item.kind, item.name, self.queue.items.index(item) + 1,
                                             len(self.queue.items))   # the whole queue: queue_show

    def _queue_put(self, text: str, position: Optional[int], note: str, by: str, then_pause: bool = False,
                   library: Optional[str] = None, marks: Optional[Dict[str, Any]] = None) -> Item:
        """An item checked already, into the queue, filed under whose work this thread does (attribution: a run
        again's is the run's own, _whose_run), and for a script's version also under that run's marks."""
        # marks: read beforehand by a caller that holds the queue's lock (a run's folder may be on a stalled share)
        whose = self._with_marks(self.attribution, self._version_marks(text) if marks is None else marks)
        item = self.queue.add(text, position, note, by, project=whose.get("project"),
                              incognito=bool(whose.get("incognito")), unshared=bool(whose.get("unshared")),
                              folder=whose.get("folder"), chat=whose.get("chat"), rules=whose.get("rules"),
                              confidential=bool(whose.get("confidential")), unpublished=bool(whose.get("unpublished")),
                              then_pause=then_pause, legacy=bool(whose.get("legacy")), library=library,
                              outside=whose.get("outside") or self._outside_read())
        self._queue_logged("queue_add", by, [item], item=item.id, kind=item.kind, name=item.name,
                           position=self.queue.items.index(item) + 1, then_pause=then_pause or None)
        return item

    def _outside_read(self) -> Optional[str]:
        """What text from outside the lab the model has read that keeps auto mode's drives asking now
        (gate.outside_reason with drives), for an item queued now to carry (Item.outside): a portal chat's own account
        (outside_chat, during its turn, or its attribution's); an agent's over MCP is the gate's own, read in the last
        minutes, which an item queued then keeps when the queue runs it later (a review of 2026-11-15). Text from the
        lab's own work (a script's output) is never carried: it doesn't pause auto mode's drives (2026-11-15)."""
        from ..gate import WEB, web_read
        if self.gate.outside_reason(drives=True) is None:
            return None
        what = web_read(self.gate.outside_chat)
        if what:
            return what
        mark = self.gate.outside.get(WEB)
        return mark[2] if mark is not None else "text from outside the lab"

    def _version_marks(self, text: str) -> Dict[str, Any]:
        """The marks of the run a script item's version: comes from ({} for any other item): its script.py, run again,
        is filed under them as well (_with_marks), never shared more than that run. A run whose marks can't be read
        counts as unshared work."""
        try:
            spec = load_script_item(text) if parse_item(text)[0] == "script" else None
        except PlanError:
            return {}
        d = self.runs.find(spec.version) if spec is not None and spec.version else None
        return self._whose_run(self._run_marks(d), d.parent) if d is not None else {}

    @staticmethod
    def _with_marks(whose: Dict[str, Any], run: Dict[str, Any]) -> Dict[str, Any]:
        """Whose an item is with a run's marks added: the union, never less unshared than either. Its project, chat
        and folder stay its own where it has them, else the run's; the run's model rules hold, and with rules of its
        own that differ, or another project's unshared work, it is kept as unshared work too. This keeps a run's
        confidential work confidential when a chat runs it again (rather than refusing the chat)."""
        if not run:
            return dict(whose)
        out = dict(whose)
        for k in ("project", "chat", "folder"):
            if not out.get(k) and run.get(k):
                out[k] = run[k]
        for k in ("incognito", "unshared", "confidential", "unpublished", "legacy"):
            if run.get(k):
                out[k] = True
        if run.get("rules"):
            if out.get("rules") and out["rules"] != run["rules"]:
                out["unshared"] = True
            out["rules"] = run["rules"]
        apart = any(run.get(k) for k in ("incognito", "unshared", "confidential", "unpublished", "rules"))
        if apart and run.get("project") and out.get("project") != run.get("project"):
            out["unshared"] = True
        return out

    def queue_edit(self, ref: Any, text: str, by: str = "agent", note: Optional[str] = None) -> str:
        """A waiting or finished item's new text, checked first. A step restoring the settings another item ran with
        is never edited (ScanQueue.edit): for the agent's tool and the Queue pane alike, whatever the new text. An
        item of unshared work the viewer may not see is never rewritten (it would run as that work, filed as it is);
        one a model rewrites after text from outside the lab carries that, as one it queues does (Item.outside).
        note: its new note ("" takes it out); None keeps it, and the answer says so when the text changed under it
        (a step edited from 12 K to 9.5 K kept "go to 12 K")."""
        try:
            found = self.queue.find(ref)
            unseen = self._unseen_item(found)
            if unseen:
                return unseen
            if found.restores:
                return "not changed: %s restores the settings another item ran with, so it isn't edited: remove it " \
                       "and its item, then use Run again" % found.name
            text = self._named(text, keep=self._variables(found.text))   # its variables stay its own
            problems = self._queue_problems(text)
            if problems:
                return "not changed: " + "; ".join(problems[:5])
            run = self._version_marks(text)
            read = None if by == "human" else self.attribution.get("outside") or self._outside_read()
            with self.queue.lock:
                before = found.text
                item = self.queue.edit(ref, text)
                if note is not None:
                    item.note = str(note).strip()
                    self.queue.save()
                if read and not item.outside:   # a model's new text, after it read text from outside the lab
                    item.outside = read
                    self.queue.save()
                if run:   # a script's version now: its run's marks as well, as queue_add files it
                    whose = self._with_marks(dict(item.whose(), legacy=item.legacy), run)
                    for k in ("project", "chat", "folder", "rules"):
                        setattr(item, k, whose.get(k))
                    for k in ("incognito", "unshared", "confidential", "unpublished", "legacy"):
                        setattr(item, k, bool(whose.get(k)))
                    self.queue.save()
        except (PlanError, KeyError, ValueError) as e:
            return "not changed: %s" % (e.args[0] if e.args else e)
        self._queue_logged("queue_edit", by, [item], item=item.id, name=item.name)
        kept = "; its note stays %r (note= changes it)" % item.note \
            if note is None and item.note and item.text != before else ""
        return "changed %s%s\n%s" % (item.name, kept, self._queue_text(last=False))

    def _unseen_item(self, item: Item) -> Optional[str]:
        """Why the viewer of this thread doesn't change this item's text: it is unshared work the viewer may not see
        (another project's or chat's), which would then run as that work, filed as it is; None when it may."""
        if self.may_see(item.whose()):
            return None
        return ("not changed: #%d is an item of unshared work (another project's or chat's), changed only from its "
                "own chats or the Sequence pane" % (self.queue.items.index(item) + 1))

    def queue_fields(self, ref: Any) -> Dict[str, Any]:
        """An item as written, read as its mapping, for a person on this computer: the Runs panel's step row shows a
        step's set, wait or settle in its fields, and writes them back as text, which queue_edit checks. {item, kind,
        fields}; KeyError: no such item."""
        item = self.queue.find(ref)
        try:
            data = load_yaml(item.text)
        except yaml.YAMLError:
            data = None
        fields = json.loads(json.dumps(data, default=str)) if isinstance(data, dict) else {}
        return {"item": item.id, "kind": item.kind, "fields": fields}

    def queue_change(self, op: str, ref: Any = None, position: Optional[int] = None, by: str = "agent",
                     name: Any = None) -> str:
        """move, remove, again (put a finished item back in line), clear (remove finished items), skip (a waiting
        item won't run; the running one ends now and the queue goes on: queue_skip), duplicate (a copy right after
        it), rename (the sequence: name)."""
        if op == "skip":
            return self.queue_skip(ref, by)
        if op == "duplicate":
            return self.queue_duplicate(ref, by)
        if op == "rename":
            return self.queue_rename(name, by)
        try:
            if op == "move":
                item = self.queue.move(ref, int(position or 1))
            elif op == "remove":
                item = self.queue.remove(ref)
            elif op == "again":
                item = self.queue.again(ref)
            elif op == "clear":
                n = self.queue.clear_finished()
                self.gate.log.write("queue_clear", by=by, removed=n)
                return "removed %d finished items\n%s" % (n, self._queue_text(last=False))
            else:
                return "unknown queue change %r" % op
        except (KeyError, ValueError, TypeError) as e:
            return "not changed: %s" % (e.args[0] if e.args else e)
        self._queue_logged("queue_" + op, by, [item], item=item.id, name=item.name)
        return self._queue_text(last=False)

    def queue_set_on_error(self, value: str, by: str = "human") -> None:
        if value not in ("pause", "continue"):
            raise ValueError("on_error is pause or continue")
        with self.queue.lock:
            self.queue.on_error = value
            self.queue.save()
        self.gate.log.write("queue_on_error", by=by, value=value)

    def _queue_logged(self, type_: str, by: str, named: Iterable[Item] = (), **fields: Any) -> None:
        """A queue event in the lab's record. named: the items its words may name (an item's own event; for the queue's
        name, a person's words, all of them; for a reason, those it names): where they are unshared work, the event
        keeps their marks, as that work's own events do (one set of marks, or none a viewer has when they differ, with
        this thread's own), so that Activity in other chats and on phones through the Kelvin hub never says them. Once
        its lines said names, "named the queue Acme run" went through the hub beside an incognito item."""
        marks = [m for m in [self._whose_now()] + [self._unshared_marks(i.whose()) for i in named] if m]
        whose = None
        if marks:
            whose = marks[0] if all(m == marks[0] for m in marks) else {"unshared": True}
        self.gate.log.write(type_, by=by, whose=whose, **fields)

    def queue_rename(self, name: Any, by: str = "agent") -> str:
        """The sequence's name ("" or None: the minute, as a new sequence's)."""
        try:
            now = self.queue.rename(name)
        except ValueError as e:
            return "not changed: %s" % e
        self._queue_logged("queue_rename", by, list(self.queue.items), name=now)   # it may name any of them
        return "renamed %s" % now

    def _named_in_reason(self, reason: Any) -> List[Item]:
        """The queue's items a reason it paused or ended for names (ScanQueue.text's test, for its own reason line)."""
        text = str(reason or "")
        return [i for i in list(self.queue.items) if i.name and i.name in text]

    def queue_skip(self, ref: Any, by: str = "agent") -> str:
        """Skip an item. A waiting one won't run (again puts it back in line). The running one ends now, as stop_run
        ends a run (a scan's on_abort steps run, a script's drives go back to safe, a step's wait ends, its own card
        is declined), and the queue goes on to the next item, whatever on a failure says (_queue_loop): only that
        item, which must still be running when the skip comes, so a skip meant for an item that finished meanwhile
        never ends the next one (the queue can't pick the next while this holds its lock)."""
        q = self.queue
        with q.lock:
            try:
                item = q.find(ref)
            except KeyError as e:
                return "not changed: %s" % e.args[0]
            running = item.status == "running" or q.status_of(item) == "starting"   # picked: its checks under way
            who = done_by(by, self.user)   # in words, never the internal "agent" ("skipped by agent": 2026-12-23)
            if running:
                self._queue_skip = (item.id, who)
                # what runs now ends; the next item, picked after this, is not touched. Said as a skip, never a Stop
                self.abort("%s skipped the item that was running" % who)
                decline = getattr(self.approver, "decline_from", None)
                thread = getattr(self._queue_thread, "ident", None)
                if decline is not None and thread is not None:   # its own card (a script's), if one waits
                    decline(thread, "a skip by %s" % who)
            else:
                try:
                    q.skip(item.id, who)
                except ValueError as e:
                    return "not changed: %s" % e
        self._queue_logged("queue_skip", by, [item], item=item.id, name=item.name, running=running or None)
        name = item.name if self.may_see(item.whose()) else UNSHARED_ITEM   # never named outside its work
        if not running:
            return "skipped %s" % name
        still = self.still_after_stop()   # a skip ends a wait on an instrument within a moment: said as it is
        if still:
            return ("skipping %s: it hasn't ended yet, it waits for %s; it ends as soon as that does, and the queue "
                    "goes on" % (name, still))
        return "skipping %s: it ends now, and the queue goes on" % name

    def queue_duplicate(self, ref: Any, by: str = "agent") -> str:
        """A copy of an item right after it, waiting: the same text and note, filed as it is (whose work it is)."""
        try:
            (copy,) = self.queue.copies([(ref, None)], by=by)
        except (KeyError, PlanError) as e:
            return "not changed: %s" % (e.args[0] if e.args else e)
        self._queue_logged("queue_duplicate", by, [copy], item=copy.id, name=copy.name,
                           position=self.queue.items.index(copy) + 1)
        return "duplicated %s as #%d" % (copy.name if self.may_see(copy.whose()) else UNSHARED_ITEM,
                                         self.queue.items.index(copy) + 1)

    def queue_params(self, ref: Any, params: Optional[Dict[str, Any]] = None, wait: Any = None,
                     sets: Optional[Dict[str, Any]] = None, by: str = "agent") -> str:
        """An item's values changed in place: a script's settings (params: {name: value}, None takes one out, so the
        file's own holds), or a step's wait (seconds) and set values ({instr.param: value}, None takes one out). Not
        while it runs; checked as queue_edit checks an edit (and, like an edit, a finished item is back in line). A
        script's value is kept as its setting's type in the file (0.5 for "0.5")."""
        from .. import scriptrun
        from ..scanqueue import item_with
        try:
            item = self.queue.find(ref)
        except KeyError as e:
            return "not changed: %s" % e.args[0]
        unseen = self._unseen_item(item)
        if unseen:
            return unseen
        if item.status == "running":
            return "not changed: %s is running; its values can change after it finishes" % item.name
        if params is not None and not (isinstance(params, dict) and all(isinstance(k, str) for k in params)):
            return "not changed: params is a mapping of setting: value"
        if sets is not None and not (isinstance(sets, dict) and all(isinstance(k, str) for k in sets)):
            return "not changed: set is a mapping of instrument.parameter: value"
        try:
            if item.kind == "script":
                if params is None:
                    return "not changed: give a script's params"
                settable = self._seq_settable(item.text)
                typed: Dict[str, Any] = {}
                for k, v in params.items():
                    typed[k] = scriptrun._coerce(scriptrun.Param(k, settable[k], 0, "setting"), v) \
                        if v is not None and k in settable else v
                text = item_with(item.text, params=typed)
            elif item.kind == "step":
                if wait is None and sets is None:
                    return "not changed: give a step's wait or set"
                if wait is not None:
                    wait = float(wait)
                text = item_with(item.text, sets=sets, **({"wait": wait} if wait is not None else {}))
            else:
                return "not changed: %s is a scan: its values are in the scan editor" % item.name
        except scriptrun.ScriptError as e:
            return "not changed: %s" % e
        except (PlanError, TypeError, ValueError) as e:
            return "not changed: %s" % (e.args[0] if e.args else e)
        out = self.queue_edit(item.id, text, by)
        return out if out.startswith("not changed") else "changed %s" % self.queue.find(item.id).name

    def queue_ladder(self, refs: Any, key: Any, values: Any, by: str = "agent") -> str:
        """A ladder (labMaster's sweep): one copy of these items per value, with that value set, appended in the
        queue's order, value after value. key: a script's setting (params), a step's wait or one of its set values
        (instr.param, or the lab's own name for it), or one of a scan's setup values (the same); an item it isn't
        for goes along unchanged (a wait between the scans), but a scan whose setup lacks it is refused when it is a
        key no other item takes. At most MAX_COPIES items; each copy is checked as queue_add checks one, and none is
        added unless all pass."""
        from .. import scriptrun
        from ..scanqueue import MAX_COPIES, item_with
        key = str(key or "").strip()
        if not key:
            return "not added: name the setting to step (key)"
        # a step's and a scan's settings are kept as instrument.parameter, so the lab's own name for one (names:, a
        # Special Measure channel's) stands for it there, as queue_add takes it; a script's setting keeps its name
        full = self.lab.config.names.get(key, key)
        if not isinstance(values, (list, tuple)) or not values:
            return "not added: give the values (a list)"
        if any(v is None or isinstance(v, (dict, list)) for v in values):
            return "not added: each value is a number or a word"
        refs = list(refs) if isinstance(refs, (list, tuple)) else [refs] if refs else []
        if not refs:
            return "not added: tick the items to step"
        try:
            chosen = sorted({self.queue.find(r).id: self.queue.find(r) for r in refs}.values(),
                            key=self.queue.items.index)
        except (KeyError, ValueError) as e:
            return "not added: %s" % (e.args[0] if e.args else e)
        total = len(chosen) * len(values)
        if total > MAX_COPIES:
            return "not added: at most %d items at once (this is %d)" % (MAX_COPIES, total)

        def takes(item: Item) -> Optional[Tuple[str, Optional[Any]]]:
            """How this item takes the key: (item_with's argument, a script's setting as its file has it, to give a
            value its type), or None: it goes along unchanged."""
            try:
                data = load_yaml(item.text)
                if item.kind == "script" and key.isidentifier():
                    settable = self._seq_settable(item.text)
                    if key in settable:
                        return "params", scriptrun.Param(key, settable[key], 0, "setting")
                    return ("params", None) if key in load_script_item(item.text).params else None
                if item.kind == "step":
                    if key == "wait":
                        return "wait", None
                    return ("sets", None) if re.match(r"^[A-Za-z_][\w-]*\.[A-Za-z_]\w*$", full) else None
                if item.kind == "plan" and isinstance(data, dict) and full in (data.get("setup") or {}):
                    return "setup", None
            except Exception:
                return None
            return None
        how = [takes(i) for i in chosen]
        if not any(how):
            plans = [i.name for i in chosen if i.kind == "plan"]
            return "not added: no item takes %s%s" % (key, " (a scan takes only one of its setup values: %s)" % (
                ", ".join(plans)) if plans else "")
        made: List[Tuple[Any, Optional[str]]] = []
        problems: List[str] = []
        for value in values:
            for item, way in zip(chosen, how):
                if way is None:
                    made.append((item, None))
                    continue
                arg, setting = way
                try:
                    if arg == "wait":
                        text = item_with(item.text, wait=float(value))
                    else:
                        given = scriptrun._coerce(setting, value) if setting is not None else value
                        text = item_with(item.text, **{arg: {key if arg == "params" else full: given}})
                    found = self._queue_problems(text)
                except scriptrun.ScriptError as e:
                    found = [str(e)]
                except (PlanError, TypeError, ValueError) as e:
                    found = [e.args[0] if e.args else str(e)]
                if found:
                    problems.append("%s at %s = %s: %s" % (item.name, key, _plain(value),
                                                          "; ".join(map(str, found[:2]))))
                    if len(problems) >= 3:
                        break
                made.append((item, text))
            if len(problems) >= 3:
                break
        if problems:
            return "not added: " + "; ".join(problems)
        copies = self.queue.copies(made, position=len(self.queue.items) + 1, by=by)
        self.gate.log.write("queue_ladder", by=by, key=key, values=len(values), items=len(copies))
        return "added %d items: %s = %s" % (len(copies), key, ", ".join(_plain(v) for v in values[:8]) + (
            " …" if len(values) > 8 else ""))

    def queue_save(self, name: str = "") -> str:
        """The waiting items (or all, when none waits) kept as a named queue; no name: the sequence's own, made to
        fit a saved queue's name."""
        from ..scanqueue import saved_name
        name = str(name or "").strip() or saved_name(self.queue.name)
        items = self.queue.waiting() or list(self.queue.items)
        cache: Dict[Any, Any] = {}
        seen = [i for i in items if self.may_see(i.whose(), cache)]   # a saved queue is everyone's to load
        left = len(items) - len(seen)
        if left and not seen:
            return "not saved: every item is unshared work (another project's or chat's)"
        try:
            path = save_named(self.data_dir / "queues", name, seen)
        except (ValueError, OSError) as e:
            return "not saved: %s" % e
        return "saved the queue as %s%s" % (path.name, " (%d item%s of unshared work left out)" % (
            left, "" if left == 1 else "s") if left else "")

    def queue_load(self, name: str, by: str = "agent") -> str:
        """A saved queue's items, added at the end, each checked; into an empty queue it takes the saved name too."""
        try:
            entries = load_named(self.data_dir / "queues", name)
        except KeyError as e:
            return e.args[0]
        empty = not self.queue.items
        added, problems = 0, []
        for text, note, outside in entries:
            if outside:   # queued after text from outside the lab, when it was saved: it still is (Item.outside)
                with self.attributed(dict(self.attribution, outside=self.attribution.get("outside") or outside)):
                    out = self.queue_add(text, None, note, by)
            else:
                out = self.queue_add(text, None, note, by)
            if out.startswith("not added"):
                problems.append(out)
            else:
                added += 1
        if empty and added:
            try:
                self.queue.rename(str(name).strip())
            except ValueError:
                pass
        return "\n".join(["added %d items from %s" % (added, name)] + problems + [self._queue_text()])

    def _queue_drives(self, items: List[Item], aborts: bool = True) -> Dict[str, List[Any]]:
        """Every value the items set on drives, for the queue's approval. aborts: with what plans' on_abort set (after a
        failure or a guard trip, in the night too), for its grants and refusals; without, for its card's ranges, which
        say those on a line of their own (forecast._on_abort): "plan uses 0 … 8 V" once hid an on_abort's 8 V. Only
        what that line says: a step on a drive the lab holds on a stop never runs (engine._on_abort), and one at safe
        moves nothing away from it; granted all the same, a held magnet.B 500 mT was the queue's, on no card, for an
        item added later and any other change meanwhile."""
        from ..forecast import action_of   # an on_abort action is the card's, not a drive's value
        out: Dict[str, List[Any]] = {}
        for item in items:
            if item.kind == "script":   # a script's ranges are its own (_script_preapproval); an approved experiment's
                covered = self._covered_item(item)   # version is covered as a scan is, its drives with the queue's
                for key, vals in (covered[0].drive_values(self.lab)[0] if covered else {}).items():
                    out.setdefault(key, []).extend(vals)
                continue
            if item.kind == "plan":
                plan = self._plan(item.text)
                values = self.engine.drive_values(plan)
                for s in plan.on_abort or [] if aborts else []:   # after a failure, which nobody approves in the night
                    if action_of(self.lab, s.instr, s.param) is not None or \
                            self.lab.config.safe_actions.get(s.key) == "hold":
                        continue
                    spec = self.lab.resolve(s.key)[1]
                    if not spec.is_drive:
                        continue
                    try:
                        at_safe = spec.distance(spec.coerce(s.value)) == 0
                    except ValueError:   # refused by the queue's checks
                        at_safe = False
                    if not at_safe:
                        values.setdefault(s.key, []).append(s.value)
            else:
                values = {}
                for instr, param, value in load_step(item.text).sets:
                    key = "%s.%s" % (instr, param)
                    spec = self.lab.resolve(key)[1]
                    if spec.is_drive:
                        values.setdefault(key, []).append(spec.coerce(value))
            for key, vals in values.items():   # as the run checks them (engine.validate converts a plan's values): a
                spec = self.lab.resolve(key)[1]   # scan's smu.output: 'on' was granted as the word, and asked again
                for v in vals:
                    try:
                        out.setdefault(key, []).append(spec.coerce(v))
                    except ValueError:   # refused by the queue's checks
                        out.setdefault(key, []).append(v)
        return out

    def _queue_forecast(self, items: List[Item]) -> Any:
        """The waiting items walked through in order, each from where the one before leaves the lab, for the queue's
        card (forecast.py): every drive and setting, the rates read from the instruments, the duration, the end."""
        from ..forecast import Forecast
        from .. import techniques
        forecast = Forecast(self.engine, "the queue")
        for n, item in enumerate(items, 1):
            if item.kind == "plan":
                plan = self._plan(item.text)
                forecast.plan(plan)
                techniques.account(forecast, self.lab, plan)   # its techniques' time, which the walk doesn't count
            elif item.kind == "step":
                forecast.queue_step(load_step(item.text))
            else:   # a script's time and what it leaves can't be known before it runs: the card's time is "at least",
                # and says so (its dry run counts what the script's rehearsal took; the card said nothing of it)
                forecast.unknown.append("%s, a script, whose time is its own" % self._item_line(n, item))
        return forecast

    def _queue_techniques(self, items: List[Item]) -> Tuple[List[str], List[str]]:
        """The techniques that drive the sample its scans run (instr.technique), and their lines for its card: the
        queue's one approval covers them, as it covers the actions its scans start."""
        from .. import techniques
        keys: List[str] = []
        lines: List[str] = []
        for n, item in enumerate(items, 1):
            if item.kind != "plan":
                continue
            plan = self._plan(item.text)
            found = techniques.driving(self.lab, plan)
            if found:
                keys += [k for k in found if k not in keys]
                lines += ["#%d %s: %s" % (self._place(n, item), item.name, line)
                          for line in techniques.lines(self.gate, plan)]
        return keys, lines

    def _queue_later(self, items: List[Item]) -> List[str]:
        """The drives whose interlock condition an item before the first that moves them works on (it sets something on
        the condition's instrument: a cool-down step before a field sweep). Their interlock is checked when they move,
        not at the start: a queue that cools first could not start while the sample was still warm."""
        touched: set = set()   # instruments an item so far sets something on
        used: set = set()      # drives an item so far moves
        later = []
        for item in items:
            if item.kind == "plan":
                plan = self._plan(item.text)
                keys = {s.key for s in plan.setup + plan.after} | {k for k, _ in plan.swept_settings()} \
                    | ({plan.ramp.key} if plan.ramp else set())
            elif item.kind == "step":
                keys = set(load_step(item.text).keys)
            else:
                continue
            later += [lock.drive for lock in self.lab.config.interlocks
                      if lock.drive in keys and lock.drive not in used and lock.require.instr in touched]
            touched.update(k.split(".")[0] for k in keys)
            used.update(keys)
        return later

    def _place(self, n: int, item: Item) -> int:
        """An item's place in the queue, as queue_show numbers it (the copies a start works on keep their ids); n, its
        place among those, for one that isn't there: a refusal once named the 11th item #1, its place among the
        waiting ones (Tomás, 2026-12-22)."""
        return next((k for k, i in enumerate(list(self.queue.items), 1) if i.id == item.id), n)

    def _item_line(self, n: int, item: Item, text: Any = None, cache: Optional[Dict[Any, Any]] = None) -> str:
        """A queue item by its place in the queue and name ("#2 gate_sweep"; n: its place among these items, for one
        that isn't in the queue), with what is said of it (text), as the viewer of this thread may read it: an item of
        unshared work it may not see goes unnamed."""
        n = self._place(n, item)
        if self.may_see(item.whose(), cache):
            return "#%d %s" % (n, item.name) + (": %s" % text if text is not None else "")
        unnamed = "#%d (an item of unshared work)" % n
        return unnamed + (": %s" % str(text).replace(item.name, "it") if text is not None else "")

    def _drives_given(self, item: Item, covered: bool = False) -> str:
        """A script item's drives (scanqueue.ScriptItem.drives), as its own card will ask for them: "; its card asks
        for smu.V 0 … 3 V (drives given), and more asks again"; "" when it gives none. covered: an approved experiment
        the queue's approval covers, whose drives are among this card's ranges: "; with the drives given, smu.V
        -10 … 10 V, which this card's ranges include; more asks again"."""
        from .. import scriptrun
        try:
            declared = scriptrun.declared_drives(self.lab, load_script_item(item.text).drives)
        except (scriptrun.ScriptError, PlanError):
            return ""
        shown = ["%s %s" % (key, Allowed.of(self._spec(key), values).show(self._spec(key)))
                 for key, values in declared.items()]
        if not shown:
            return ""
        if covered:
            return "; with the drives given, %s, which this card's ranges include; more asks again" % ", ".join(shown)
        return "; its card asks for %s (drives given), and more asks again" % ", ".join(shown)

    def _queue_interlocks(self, items: List[Item]) -> List[str]:
        """Where the queue would break an interlock, item after item, each from where the one before leaves the lab
        (engine.interlock_problems): a warm-up step before a field sweep once got a card with no word of it."""
        state: Dict[str, Any] = {}
        out: List[str] = []
        for n, item in enumerate(items, 1):
            who = self._item_line(n, item)
            if item.kind == "plan":
                found = self.engine.interlock_problems(self._plan(item.text), state, who)
            elif item.kind == "step":
                found = self.engine.interlock_problems(None, state, who, sets=load_step(item.text).sets)
            else:
                continue
            # once each: a field held up from before met by a warm-up step was said again by the scan after it
            out += [p for p in found if p not in out]
        return out

    def _rehearse(self, items: List[Item], since: Optional[int] = None,
                  each: Optional[List[Tuple[str, bool, bool]]] = None, twin: Any = None) -> Tuple[float, List[str]]:
        """The whole queue, in order, on a simulated copy of the lab: (lab seconds it takes, what went wrong). A
        person's Stop on the lab since `since` (the gate's stops when the queue was asked to start; else now) ends it:
        what is left isn't rehearsed, and it is never a clean rehearsal. each: the queue's dry run, which also rehearses
        its scripts as run_script's dry_run does (an experiment that reaches no further than kelvin.lab: the queue's
        dry run said none could be, Alex 2026-12-22), and gets each item's (its line: the lab time it took and a reading
        that didn't settle, or why it wasn't rehearsed; whether it was; whether it ended by itself: a script's
        rehearsal stopped when its time ran out, one that never ends, was given as its time). Without it, only an
        approved experiment's version is, which the queue's approval covers. twin: the simulated copy, made by the
        caller while it held the lab (making one reads every instrument); else made here."""
        from .. import scriptrun
        from ..gate import SimulationApprover
        since = self.gate.stop_generation if since is None else since
        twin = self.lab.make_twin() if twin is None else twin
        gate = SafetyGate(twin, SimulationApprover(), EventLog(None, twin.clock), envelope=self.gate.envelope,
                          operator="dry-run")
        engine = RunEngine(gate, RunStore(None))
        engine.analyze = False
        from ..engine import rehearse_watches
        rehearse_watches(engine)   # the lab's watches act on the rehearsal as on the night (its card says where)
        t0, problems = twin.clock.now(), []
        for n, item in enumerate(items, 1):
            if self.gate.stop_generation != since:
                problems.append("%s, so the rehearsal ended before %s" % (self.stop_said(), self._item_line(n, item)))
                break
            began, why, warnings, whole = twin.clock.now(), "", [], True
            if item.kind == "plan":
                r = engine.run(self._plan(item.text), dry_run=False)
                if r.status != "done":
                    problems.append(self._item_line(n, item, r.message))
                warnings += [w for w in r.warnings if "did not settle" in w]
            elif item.kind == "script":
                covered = self._covered_item(item)
                prep = covered[0] if covered is not None else None
                if prep is None and each is not None:   # prepared as the queue prepares it to run (_queue_script)
                    try:
                        spec = load_script_item(item.text)
                        prep = self._prepare_script(spec.path, spec.params, spec.args, spec.drives,
                                                    version=spec.version, python=spec.python, action=spec.action)
                    except (scriptrun.ScriptError, PlanError, KeyError, OSError, ValueError) as e:
                        why = str(e.args[0] if e.args else e)
                if prep is not None:
                    try:
                        r = scriptrun.rehearse(self.lab, prep, envelope=self.gate.envelope, twin=twin,
                                               real=self.gate, since=since)
                        if each is not None:   # its own card says how long, as it found
                            self._rehearsed(prep, r)
                        whole = r.ended != "on Stop"   # stopped, not ended: it takes at least that (or never ends)
                        if not r.ok:
                            problems.append(self._item_line(n, item, "; ".join(r.problems) or r.message))
                    except scriptrun.ScriptError as e:   # one the queue's approval covers: never a clean rehearsal
                        if covered is not None:
                            problems.append(self._item_line(n, item, str(e)))
                        else:
                            why = str(e)
            else:
                step = load_step(item.text)
                for instr, param, value in step.sets:
                    r = gate._set(instr, param, value, True, "dry-run")
                    if not r.ok:   # it ends there, as the queue's step does (_queue_step): no settle, no wait
                        problems.append(self._item_line(n, item, r.message))
                        break
                else:
                    if step.stabilize:
                        engine._stabilize(step.stabilize, gate.stop_generation, warnings)
                    twin.clock.sleep(step.wait)
            if each is not None:   # its line as the viewer may read it (unshared work's name left out of its words)
                took = "~" + _dur(twin.clock.now() - began) if whole else "at least ~%s: it hadn't ended by itself " \
                    "when its rehearsal was stopped" % _dur(twin.clock.now() - began)
                each.append((self._item_line(n, item, "not rehearsed: %s" % why if why else "; ".join(
                    [took] + warnings)), not why, whole))
        return twin.clock.now() - t0, problems

    @staticmethod
    def _queue_counts(items: List[Item]) -> str:
        """The items in words: "2 scans and 1 step", "1 script"."""
        parts = []
        for kind in ("plan", "script", "step"):
            n = sum(1 for i in items if i.kind == kind)
            if n or (kind == "plan" and not any(i.kind != "plan" for i in items)):
                parts.append("%d %s%s" % (n, KINDS[kind], "" if n == 1 else "s"))
        return " and ".join(parts) if len(parts) < 3 else "%s, %s and %s" % tuple(parts)

    @staticmethod
    def _queue_window(waiting: List[Item]) -> List[Item]:
        """The waiting items one start of the queue runs: up to the first marked then_pause, where it pauses."""
        stop = next((k for k, i in enumerate(waiting) if i.then_pause), None)
        return waiting if stop is None else waiting[:stop + 1]

    def _queue_checked(self, items: List[Item]) -> List[str]:
        """What stops these items from running, each named as the viewer of this thread may read it (unshared work's
        unnamed), whichever chat asks."""
        problems = []
        for n, item in enumerate(items, 1):
            try:
                problems += [self._item_line(n, item, p) for p in self._queue_problems(item.text)]
            except PlanError as e:
                problems.append(self._item_line(n, item, e))
        return problems

    def _queue_preflight(self, items: List[Item]) -> Tuple[Optional[str], List[str]]:
        """The plans among these items checked now, as the queue checks each one as it starts it (RunEngine.checked):
        (why the first item, a plan, would be refused if it started now; a line for each later plan its instruments
        would refuse now, for what it needs of them). Only reads. A later item's preconditions aren't asked: what runs
        before it may meet them; it is checked again when its turn comes."""
        plans = []
        for n, item in enumerate(items, 1):
            if item.kind == "plan":
                try:
                    plans.append((n, item, self._plan(item.text)))
                except PlanError:
                    continue   # _queue_checked says why
        first = None
        if plans and plans[0][0] == 1:
            _, item, plan = plans.pop(0)
            why, _ = self.engine.checked(plan)
            if why:
                first = self._item_line(1, item, "refused: " + why)
        later = []
        names = sorted({name for _, _, plan in plans for name in plan.requires})
        results = {r.instr: r for r in self.engine.preflight(names)} if names and first is None else {}
        for n, item, plan in plans:
            needs = self.engine.needs(plan)
            stop, _ = self.engine.judge([results[i] for i in plan.requires if i in results], needs)
            stop += self.engine.read_needed([i for i in needs if i not in plan.requires], needs)
            if stop:
                later.append(self._item_line(n, item, "would be refused if it started now: preflight failed: %s; it "
                                                      "is checked again when its turn comes" % "; ".join(stop)))
        return first, later

    @_lookups_kept
    def queue_start(self, by: str = "agent", dry_run: bool = False) -> str:
        """Check every waiting item, ask a person once for every drive range and for its scripts (each by its file's
        sha256 and its ranges, for this queue run: _script_preapproval), then run the queue in the background.
        Returns at once after the approval; queue_show follows it. dry_run: only a rehearsal of the whole queue in
        order on the simulated lab (how long it takes, what would fail); the queue does not start. The queue pauses
        after an item marked then_pause, so its approval covers the items up to that one, and that start runs those
        items alone (_queue_loop's only): never one waiting after them, or added since. It runs exactly the items
        approved, as they were when it looked (copies: the card is built from these, and an edit while it waits is
        another text): an item changed since, or added since to a start of the whole queue, is asked about before it
        runs, if it drives anything. A person's Stop from the moment this is called (while it waits for the lab, is
        rehearsed or approved) means the queue doesn't start. Before anyone is asked, the first item, a plan, is
        checked as it will be when it starts (its instruments, for what it needs of them, and its preconditions): one
        it would refuse doesn't start the queue, and the answer says why; a later plan its instruments would refuse
        now is said with the start (_queue_preflight). An item reads running only once its own checks passed."""
        since = self.gate.stop_generation
        with self.queue.lock:
            if self.queue.state == "pausing":   # said as it is: stopping, not running (queue_pause says the same)
                return "the queue is stopping: %s; start it again once it has paused\n%s" % (self._stopping_words(),
                                                                                           self._queue_text())
            if self.queue.state == "running":
                return "the queue is already running\n" + self._queue_text()
            items = [dataclasses.replace(i) for i in self._queue_window(self.queue.waiting())]
        if not items:
            return "nothing is waiting in the queue"

        def check() -> List[str]:
            return self._queue_checked(items)

        made: Dict[str, Any] = {}

        def copy() -> str:   # with the lab held: the items checked, the lab copied (its instruments read)
            problems = check()
            if problems:
                return REHEARSAL % "queue_start" + "\nnot rehearsed:\n" + "\n".join(problems[:8])
            _, _, refusals = self.gate.plan_approval(self._queue_drives(items), whole_path=True,
                                                     later=self._queue_later(items))
            made["refusals"] = refusals + [r for r in self._queue_interlocks(items) if r not in refusals]
            made["twin"] = self.lab.make_twin()
            return ""

        def rehearse() -> str:   # on the copy, the lab not held: a script's rehearsal takes up to a minute of real
            # time, and the queue's held every chat's work on the lab meanwhile (run_script's dry_run holds it so too)
            said = self._do("copying the lab to rehearse the queue", copy)
            if "twin" not in made:
                return said
            refusals = made["refusals"]
            each: List[Tuple[str, bool, bool]] = []   # item by item: a night is planned from them (Alex, 2026-12-22)
            duration, failed = self._rehearse(items, since, each, made["twin"])
            if self.gate.stop_generation != since:   # cut short: no forecast from part of it
                return REHEARSAL % "queue_start" + "\nnot finished: %s while it was rehearsed" % self.stop_said()
            self._dry_ran("\n".join(item.text for item in items), failed + refusals)
            skipped = sum(1 for _, rehearsed, _ in each if not rehearsed)
            return "\n".join([REHEARSAL % "queue_start", "the %d waiting item%s would take %s~%s of lab time%s:" % (
                len(items), "" if len(items) == 1 else "s", "" if all(whole for _, _, whole in each) else "at least ",
                _dur(duration), ", without %s it couldn't rehearse" % (
                    "the script" if skipped == 1 else "the %d scripts" % skipped) if skipped else "")]
                + ["  " + line for line, _, _ in each[:40]] + (["  … and %d more" % (len(each) - 40)]
                                                                if len(each) > 40 else [])
                + ["would fail: " + f for f in failed[:8]] + ["would be refused: " + r for r in refusals[:8]])

        if dry_run:
            return rehearse()

        def prepare() -> str:
            with self.queue.lock:   # it may have started meanwhile, from another chat or the Runs panel
                if self.queue.state in ("running", "pausing"):
                    return "the queue is already running\n" + self._queue_text()
            # checked as the first item will be when it starts, before anyone is asked: a refusal is said now, and the
            # queue doesn't start (it never shows running); a later item that would be refused now is said with it
            first, later = (None, []) if self._queue_checked(items) else self._queue_preflight(items)
            if first:
                return "the queue did not start: %s" % first
            got = self._queue_approve(items, by, "the queue did not start", since=since)
            if not got["ok"]:
                return got["said"]
            with self.queue.lock:   # checked again as it starts, under the lock: never two loops at once
                if self.queue.state in ("running", "pausing"):
                    return "the queue is already running\n" + self._queue_text()
                if self.gate.stop_generation != since:   # a Stop since its approval: it never starts
                    return ("the queue did not start: %s before it started. Ask them before starting it again."
                            % self.stop_said())
                self.gate.queue_actions = got["actions"]   # its scans do these, not asking again
                self._queue_scripts = dict(got.get("scripts") or {})   # this queue run's, never an earlier one's
                self.queue_started_by = getattr(self.viewer, "chat", None) if by != "human" else None
                self.queue.state, self.queue.reason = "running", ""
                self.queue.save()
                # a start with a pause point (Run and Run again make one) is for these items alone, by id
                self._queue_only = [i.id for i in items] if items[-1].then_pause else None
                self._queue_thread = threading.Thread(
                    target=self._queue_guarded, args=(got["grants"], by, {i.id: i.text for i in items},
                                                      self._queue_only),
                    daemon=True, name="kelvin-queue")
                self._queue_thread.start()
            self.gate.log.write("queue_start", by=by, items=len(items),
                                expected_s=round(got["duration"]) if got["duration"] else None)
            return "queue started: %s\n%s\n%s%s" % (got["title"][len("Run the queue: "):], self._queue_text(),
                                                    "".join(line + "\n" for line in later), self.alarms_reach())
        return self._do("starting the queue", prepare, stoppable=True,
                        uses=self._uses("\n".join(item.text for item in items)))   # the rest stay readable

    def _queue_approve(self, items: List[Item], by: str, said: str, again: bool = False,
                       since: Optional[int] = None) -> Dict[str, Any]:
        """The queue's one approval for these items (waiting, in order, up to a pause): each checked, the whole path
        walked, then a person asked once, or auto mode's yes. {ok, grants, actions, title, duration}, or {ok: False,
        said}: why not, after said ("the queue did not start"). again: these came after the queue was approved (added
        or changed meanwhile), and its card says so. since: the gate's stops when it was asked for (else now): a
        person's Stop since then, while it is rehearsed or its card waits, is never an approval. The caller holds the
        lab."""
        from .. import scriptrun
        since = self.gate.stop_generation if since is None else since

        def stopped(when: str) -> Optional[Dict[str, Any]]:
            if self.gate.stop_generation == since:
                return None
            return {"ok": False, "said": "%s: %s %s. Ask them before starting it again."
                    % (said, self.stop_said(), when)}
        problems = self._queue_checked(items)
        if problems:
            return {"ok": False, "said": "%s:\n%s" % (said, "\n".join(problems[:8]))}
        forecast = self._queue_forecast(items)   # the whole queue in order: rates, duration, what it leaves on
        starting = forecast.driving_actions()     # a waveform its scans start: on this card, approved with it
        running, technique_lines = self._queue_techniques(items)   # a technique its scans run: likewise
        # over the queue's whole path: every value an item sets away from safe, wherever the drive is now, so
        # nothing asks again in the night (an item that switches an output off made the next one ask); what an
        # on_abort sets too, which the card says on a line of its own, not in the run's ranges
        _, every, refused = self.gate.plan_approval(self._queue_drives(items), whole_path=True,
                                                    later=self._queue_later(items))
        lines, grants, refusals = self.gate.plan_approval(self._queue_drives(items, aborts=False), forecast=forecast,
                                                          asking=bool(starting or running or every), whole_path=True,
                                                          later=self._queue_later(items))
        grants.update(every)
        # one reason for the drives of both lists, said once (each list folded already names a different set of drives)
        from ..gate import fold_refusals
        refusals = fold_refusals(refusals + [r for r in refused if r not in refusals])
        for r in self._queue_interlocks(items):   # each once: one interlock line came twice (Tomás)
            if r not in refusals:
                refusals.append(r)
        if refusals:
            return {"ok": False, "said": "%s; these would be refused:\n%s" % (said, "\n".join(refusals[:8]))}
        duration = forecast.seconds or None
        title = "Run the queue: %s%s" % (self._queue_counts(items), forecast.duration())
        # the lab's scripts a person approves here for this queue run, each by its files' sha256 and its ranges over
        # the night (the owner's decision, 2026-12-23): an overnight queue stopped at its first script, which asked
        # a person as it started, nobody there to answer (Alex, round 3)
        pre: Dict[str, Dict[str, Any]] = {}
        scripts = []
        for n, i in enumerate(items, 1):
            if i.kind != "script":
                continue
            uncovered: List[str] = []
            c = self._covered_item(i, uncovered)
            if c is not None:
                scripts.append(self._item_line(n, i, (
                    "the lab's experiment %s, version %d, approved: this approval covers it, as it covers a "
                    "scan%s%s" % (c[1].name, c[1].number, ", rehearsed with the queue" if self.gate.auto else "",
                                  self._drives_given(i, covered=True)))))
                continue
            if uncovered:   # one of the lab's experiments this approval doesn't cover: it asks as it runs, saying why
                scripts.append(self._item_line(n, i, "%s: it asks you itself when it starts" % "; ".join(uncovered)))
                continue
            try:
                found = self._script_preapproval(i)
            except (PlanError, KeyError, OSError, ValueError) as e:   # it changed meanwhile: asked as it starts
                scripts.append(self._item_line(n, i, "a script: it asks you itself when it starts (%s)" % (
                    e.args[0] if e.args else e)))
                continue
            if found["hashes"].get(scriptrun.UNPINNED):   # what it runs can't all be pinned: never approved here
                scripts.append(self._item_line(n, i, "a script: it asks you itself when it starts (%s)"
                                               % found["hashes"][scriptrun.UNPINNED]))
                continue
            if self.gate.auto and found["own"]:   # one of Kelvin's own: auto mode judges it as it starts, as ever
                scripts.append(self._item_line(n, i, "one of Kelvin's own scripts: auto mode judges it when it starts, "
                                                     "as it judges run_script's, and runs it fenced; else it asks you "
                                                     "then%s" % self._drives_given(i)))
                continue
            if not pre:   # what a yes does for each, said once (three scripts said it three times: F095's class)
                scripts.append(QUEUE_SCRIPTS % QUEUE_UNANSWERED.get(self.queue.on_error, QUEUE_UNANSWERED["pause"]))
            pre[i.id] = found
            scripts += self._preapproval_lines(n, i, found)
        if lines or starting or running or every or pre:   # an on_abort's alone, too: never granted unshown
            going_on = ["If an item fails, the queue goes on to the next (on a failure: continue); a stop, a "
                        "guard trip or an interlock still pauses it"] if self.queue.on_error == "continue" else []
            pause = ["The queue pauses after %s" % self._item_line(len(items), items[-1])] \
                if items[-1].then_pause else []
            first = ["These were added to the queue, or changed, after it was approved: it waits for your answer "
                     "before them"] if again else []
            # what an open alarm takes from it (gate.alarm_open), said: a stall's took the night's set points from an
            # on_error: continue queue, its card saying only that a trip or an interlock pauses it (review of 0.3.61)
            alarms = [ALARM_UNCOVERED]
            request = ApprovalRequest(title, first + lines + forecast.action_lines(starting) + technique_lines
                                      + forecast.closing() + going_on + scripts + pause
                                      + self._dry_run_note("\n".join(item.text for item in items)) + alarms + [
                "This approval covers every item now waiting%s; anything outside these ranges asks again." % (
                    " up to there" if pause else "")], fixes=forecast.fixes())
            covered = False
            # asked by whoever started it, or the queue they started: a person's Run in the portal once read "asked
            # by agent" in the run's report (Jordan, 2026-12-22). Only the record's by: every check is as before
            asker = "queue (started by %s)" % by if again else by
            if self.gate.auto:   # as a run is: rehearsed on the simulated lab, and every range low-risk
                duration, failed = self._rehearse(items, since)
                cut = stopped("while it was rehearsed on the simulated lab")   # never auto-approved, nor asked
                if cut:
                    return cut
                rehearsal = type("Rehearsal", (), {"ok": not failed})()
                covered, why = self.gate.auto_plan(grants, rehearsal)
                read = [i.outside for i in items if i.outside]
                if read:   # queued by a chat that had read outside text: as that chat's own lab calls, a person
                    covered, why = False, why + ["a chat queued an item after it read text from outside the lab (%s), "
                                                 "which could steer a model, so a person approves" % read[0]]
                if starting:   # an action that drives the sample is a person's to start, as with do_action
                    covered, why = False, why + ["its scans start %s" % ", ".join(starting)]
                if running:   # nothing watches inside a technique: a person approves it
                    covered, why = False, why + ["its scans run %s, which drive the sample on the instrument's "
                                                 "own clock" % ", ".join(running)]
                if pre:   # a person approves each run of the lab's own scripts: here, once for this queue run
                    covered, why = False, why + ["%s: a person approves %s run, here for this queue run" % (
                        ", ".join(self._item_line(n, i) for n, i in enumerate(items, 1) if i.id in pre),
                        "its" if len(pre) == 1 else "each one's")]
                if covered:
                    with self.gate.acting_as(asker):
                        self.gate.auto_approve(request, why)
                else:
                    request.items.append("Auto mode does not cover this: " + words.reasons(
                        why + ["the dry run: %s" % f for f in failed[:2]]))
            yes = covered
            if not covered:
                with self.gate.acting_as(asker):
                    yes = self.gate.ask(request)
            if not yes:
                note = " (%s)" % request.note if request.note else ""
                self.gate.log.write("queue_declined", by=by)
                return {"ok": False, "said": "declined: %s%s" % (said, note)}
            who = request.note[len("approved by "):].rsplit(" at ", 1)[0] \
                if request.note.startswith("approved by ") else self._person()   # who said yes, and from where
            for found in pre.values():
                found["by"] = who
        cut = stopped("before they ran" if again else "before it started")   # while its card waited (a phone's yes)
        if cut:
            return cut
        for item in items:   # the experiments' versions this approval covered: those run without asking again
            c = self._covered_item(item)
            if c is not None:
                self._queue_covered[item.id] = c[1].number
        return {"ok": True, "grants": grants, "actions": frozenset(starting) | frozenset(running), "title": title,
                "duration": duration, "scripts": pre}

    def _script_preapproval(self, item: Item) -> Dict[str, Any]:
        """What a person approves of a queued script at the queue's start, for that queue run (the owner's decision,
        2026-12-23): its files as they are now (scriptrun.script_hashes) and its drives' ranges over the whole night,
        wherever the drive is when it starts (scriptrun.approval, whole_path: the range its own settings give, or its
        drives:, which an edit of the item changes, and asks again). Worked out apart from the queue's own approval
        (an item added meanwhile is asked about under it), with the card's lines, as its own card's are put together
        (_card_facts: what changed since its last run among them). {name, hashes, grants, lines, problems, unknown,
        libraries, own}. Raises what _prepare_script raises."""
        from .. import scriptrun
        spec = load_script_item(item.text)
        prep = self._prepare_script(spec.path, spec.params, spec.args, spec.drives, version=spec.version,
                                    python=spec.python, action=spec.action)
        with self.gate.standing({}):   # its own ranges, never the queue's scans' standing in for them
            request, grants, problems = scriptrun.approval(self.gate, prep, whole_path=True)
        self._card_facts(prep, request, queue=True)   # what its own card would say beyond reading it, said here
        return {"name": prep.name, "hashes": scriptrun.script_hashes(prep), "grants": grants, "lines": request.items,
                "problems": problems, "unknown": sorted(prep.found.unknown), "libraries": sorted(prep.found.libraries),
                "own": prep.own is not None, "outside": item.outside, "version": prep.version}

    def _preapproval_lines(self, n: int, item: Item, found: Dict[str, Any]) -> List[str]:
        """A script's lines on the queue's card (after QUEUE_SCRIPTS, said once): its file as approved (its sha256)
        with what changes for its run (values, arguments, a run's version), then its own card's lines, each named by
        its place; the Python it runs with is check_script's (a whole path once came on every script's lines)."""
        lines = list(found["lines"])
        head = lines.pop(0) if lines and lines[0].startswith(found["name"] + " runs with ") else ""
        own = head.split("; ", 1)[1] if "; " in head else ""   # with VMAX = 1.0; arguments; as it ran in run ...
        first = ("sha256 %s of the text it ran then" if found.get("version") else "as its file is now (sha256 %s)") \
            % found["hashes"][""][:8] + ("; " + own if own else "")
        if found.get("outside"):
            first += "; a chat queued it after it read text from outside the lab (%s)" % found["outside"]
        out = [self._item_line(n, item, first)] + [self._item_line(n, item, line) for line in lines]
        out += [self._item_line(n, item, "would be refused now: %s; checked again as it starts" % p)
                for p in found["problems"]]
        return out

    def _queue_cover(self, prep: Any, grants: Dict[str, Allowed], approved: Dict[str, Any]) -> Tuple[List[str], str]:
        """Whether a person's approval of this script at the queue's start covers its run now (the owner's decision,
        2026-12-23): its files the very ones approved (sha256: all of them, or it never is), every range it would ask
        for inside the approved one, nothing it opens past the gate that wasn't named, and no alarm nobody has said Got
        it to on an instrument it drives (as for a queue's scan: gate.alarm_open). (the record's words of that
        approval, ""), or ([], why not: then its own card asks, and unanswered it doesn't run, a failed item, which
        pauses the queue or not by its on a failure: QUEUE_UNANSWERED)."""
        from .. import scriptrun
        why: List[str] = []
        now = scriptrun.script_hashes(prep)
        then = approved.get("hashes") or {}
        if now.get("") != then.get(""):
            why.append("%s changed since the queue's approval (sha256 %s then, %s now)" % (
                prep.name, str(then.get(""))[:8], str(now.get(""))[:8]))
        unpinned = now.get(scriptrun.UNPINNED) or then.get(scriptrun.UNPINNED)
        if unpinned:   # not all of what it runs is pinned: its approval never stands for the rest
            why.append(unpinned)
        moved = sorted(k for k in set(now) | set(then) if k and k != scriptrun.UNPINNED and now.get(k) != then.get(k))
        if moved:
            why.append("what it imports beside it changed since the queue's approval: %s" % ", ".join(moved[:5]))
        given = approved.get("grants") or {}
        for key, allowed in grants.items():
            spec = self._spec(key)
            ok = given.get(key)
            inside = ok is not None and (
                allowed.values <= ok.values if allowed.values is not None and ok.values is not None else
                allowed.values is None and ok.values is None and ok.covers(allowed.lo) and ok.covers(allowed.hi))
            if not inside:
                why.append("%s %s is beyond the queue's approval (%s)" % (
                    key, allowed.show(spec), ok.show(spec) if ok is not None else "nothing for %s" % key))
        new = [a for a in prep.found.unknown if a not in (approved.get("unknown") or [])] + \
            [m for m in prep.found.libraries if m not in (approved.get("libraries") or [])]
        if new:
            why.append("it reaches %s, which the queue's approval didn't name" % ", ".join(new))
        drives = {k.split(".")[0] for k in list(given) + list(prep.found.drives) + list(prep.found.open)
                  + list(prep.found.actions)}
        for name in sorted(drives):
            inst = self.lab.instruments.get(name)
            opened = self.gate.alarm_open(inst) if inst is not None else None
            if opened:
                why.append(opened)
        if why:
            return [], "; ".join(why)
        shown = "; ".join("%s %s" % (k, a.show(self._spec(k))) for k, a in given.items()) or "no drive away from safe"
        return ["approved for this queue run by %s: %s sha256 %s, %s" % (
            approved.get("by") or "a person", prep.name, str(now.get(""))[:8], shown)], ""

    def _stopping_words(self) -> str:
        """What a stopping queue still waits for, in words: its item's exchange with an instrument that hasn't come back
        (or its wait for an instrument's connection), else that the item is ending."""
        running = next((i for i in self.queue.items if i.status in ("running", "starting")), None)
        still = self._still(STUCK_S)
        name = running.name if running is not None else "its item"
        return ("%s still waits for %s" % (name, still)) if still else ("%s is ending" % name)

    def queue_pause(self, by: str = "agent", want: Optional[str] = None) -> str:
        """Finish the item that is running, then stop there. Stop (the Stop button) also ends the running scan.
        want: the state a person's Pause showed as it was pressed (the portal's), so a screen a poll out of date never
        flips it the wrong way: "running" (it read Pause) pauses as above; "pausing" (it read Pausing…) takes back a
        person's own pause that has not taken effect (_own_pause): the item running goes on, then the queue as
        approved, and nothing starts that was not running. Kelvin's pause, or one a failure, a guard, a block's Pause
        after or a stop made, is never taken back (Resume or Retry once it has paused). With want, a queue no longer
        in that state changes nothing: "not changed: ..." saying why in a few words, cause first (the portal's 409,
        shown in the Sequence's one-line bar); without it, as ever."""
        if want not in (None, "running", "pausing"):
            raise ValueError("want is the state the button showed: running or pausing")
        q = self.queue
        with q.lock:
            if want == "pausing":
                why = self._pause_kept()
                if why:
                    return "not changed: " + why
                q.state, q.reason = "running", ""   # the loop, still on its item, goes on after it
                q.save()
            elif q.state != "running":
                if want is None:   # pausing: it is stopping already (queue_start says so too: never "not running")
                    return ("the queue is %s\n" % ("stopping already: %s" % self._stopping_words()
                                                   if q.state == "pausing" else "not running")) + self._queue_text()
                return "not changed: " + ("already " + q.state if q.state in ("pausing", "paused") else "not running")
            else:
                q.state, q.reason = "pausing", "paused by %s" % by
                q.save()
        if want == "pausing":   # logged as the pause is: the lab's record, and the chats told (web/notices.py)
            self.gate.log.write("queue_pause_taken_back", by=by)
            return "the pause is taken back: the queue goes on"
        self.gate.log.write("queue_pause", by=by)
        return "the queue pauses after the item that is running"

    def _pause_asked(self) -> bool:
        """The queue pausing because someone asked (queue_pause: a person, or Kelvin), not yet in effect. A failure,
        a guard trip, a declined check, a block's Pause after or a stop meanwhile makes the pause theirs (_queue_loop,
        _queue_ask_again, stop), which is never taken back. Under the queue's lock."""
        q = self.queue
        return q.state == "pausing" and q.reason.startswith("paused by ")

    def _own_pause(self) -> bool:
        """The queue pausing because a person pressed Pause (the portal's, by "human"), not yet in effect: the one
        pause that can be taken back (queue_pause's want "pausing"); Kelvin's is not. Under the queue's lock."""
        return self._pause_asked() and self.queue.reason.startswith("paused by human")

    def _pause_kept(self) -> Optional[str]:
        """Why the queue's pause can't be taken back now, in a few words, cause first, that name no item: the
        Sequence's bar shows them on one line (None: it can). Under the queue's lock."""
        q = self.queue
        if q.state in ("running", "paused"):
            return "already " + q.state
        if q.state != "pausing" or self._queue_thread is None or not self._queue_thread.is_alive():
            return "not running"
        if self._own_pause():
            return None
        return "%s made this pause" % (
            "Kelvin" if q.reason.startswith("paused by ") else "Stop" if q.reason.startswith("stopped by ") else
            "Pause after" if q.reason.startswith("paused after ") else
            "a change" if q.reason.endswith("(added or changed after the queue was approved)") else "a failure")

    def _queue_guarded(self, *args: Any) -> None:
        """The queue's thread: its loop, and should anything Kelvin didn't foresee end it, the queue paused saying
        so, the item it was on failed, and people told. A queue whose thread had died stayed "running" until Kelvin
        restarted: no Start, no sign-in, no Scan, and the idle check never put a laser left on to safe."""
        try:
            self._queue_loop(*args)
        except BaseException as e:
            logging.getLogger("kelvin").exception("the queue's thread ended: %s", e)
            why = "the queue stopped: Kelvin met an error it didn't foresee (%s)" % (
                str(e).splitlines()[0][:200] if str(e) else type(e).__name__)
            try:
                with self.queue.lock:
                    for i in self.queue.items:
                        if i.status == "running":
                            i.status, i.message = "failed", why
                    self.queue.state, self.queue.reason = "paused", why
                    self.queue.starting = None
                    self.queue.save()
                self._queue_logged("queue_paused", "kelvin", self._named_in_reason(why), reason=why)
                self.notifier("alarm", "The queue stopped", why)
            except Exception:
                pass

    def _queue_loop(self, grants: Dict[str, Allowed], by: str, approved: Optional[Dict[str, str]] = None,
                    only: Optional[List[str]] = None) -> None:
        """The queue, item after item, in the background. approved: the items its approval covers ({id: text}, as
        they were when it was asked): an item changed since is asked about first (_queue_ask_again: only it, with
        what was approved kept, and no card at all when it drives nothing); None: whatever waits (the tests' own
        loop). only: the ids of the items a start with a pause point is for (the last marked then_pause, as Run and
        Run again leave them): it runs these alone, each once, in the queue's order, and pauses once they are done,
        whether the marked one ran, was skipped, taken out or moved; an item waiting outside them, or added since,
        waits for the next start. None: a start of the whole queue, which runs an item added since as well, asked
        about as a changed one is. An item that runs after a step restoring the settings it ran with starts only
        once that step finished; if the step was taken out, moved after it or didn't finish, it is skipped, saying
        why."""
        q = self.queue
        started = time.time()
        left = None if only is None else set(only)   # the items of this start not run yet
        self._queue_skip = None   # a skip is for an item that runs in this loop
        while True:
            fresh: List[Item] = []
            # the stop count before the state is looked at: a Stop that sets the queue pausing without its lock (stop)
            # after this is seen by the item picked meanwhile, which then never starts
            since = self.gate.stop_generation, self.lab.stops.count
            with q.lock:
                item = next((i for i in q.items if i.status == "waiting" and (left is None or i.id in left)),
                            None) if q.state == "running" else None
                if item is None:
                    if q.state == "running" and only is not None and q.next_waiting() is not None:
                        # the items it was started for are done; nobody started the rest, so they wait
                        q.state, q.reason = "paused", "paused after %s, as asked" % self._started_for(only, ran=True)
                    elif q.state == "running":
                        q.state, q.reason = "idle", "finished"
                    else:
                        q.state = "paused"
                    self._queue_only = None
                    q.save()
                    break
                held = self._restore_pending(item)
                if held:
                    q.mark(item, "skipped", held)
                    continue
                if approved is not None and approved.get(item.id) != item.text:
                    waiting = self._queue_window(q.waiting()) if left is None else \
                        [i for i in q.waiting() if i.id in left]
                    fresh = [dataclasses.replace(i) for i in waiting
                             if approved.get(i.id) != i.text]   # as they are now: asked about, then compared
                else:
                    if approved is not None:   # once: put back in line later, it is asked about again
                        del approved[item.id]
                    if left is not None:   # and in a start with a pause point, it doesn't run again
                        left.discard(item.id)
                    # a plan or a script starting, not running: marked running once its checks passed (its
                    # instruments, for what it needs of them), and a refusal never shows it running (_queue_item);
                    # a step has no checks of its own (each change goes through the gate): running now
                    if item.kind in ("plan", "script"):
                        q.pick(item)
                    else:
                        q.mark(item, "running")
                    position = q.items.index(item) + 1
                    # a stop from the count taken above ends it: one between two items once let the next one start
            if fresh:   # asked about before it runs; what was approved before stays approved
                got = self._queue_ask_again(fresh, by, grants)
                if got is not None and approved is not None:
                    grants = _granted(grants, got["grants"])
                    approved.update((i.id, i.text) for i in fresh)
                continue
            lost, t0, trips = self.monitor.mark(), time.time(), self.gate.trip_count
            ok, message = self._queue_item(item, position, grants, by, since)
            if not ok and item.restores:   # the settings it was to restore didn't all come back: it doesn't run
                self._queue_hold_back(item, message)
            tripped = self.gate.trip_count != trips   # a guard tripped (a gate's leakage): not swept again tonight
            if not ok:   # an instrument that stopped answering ended it: its alarm goes up now, with the pause
                self.monitor.lost_since(lost)   # and the pause says which alarm stopped it ("stop requested" doesn't)
                said = [a.text for a in list(self.monitor.alarms) if a.latest >= t0 and a.text not in message]
                message += "; alarm: " + "; ".join(said) if said else ""
            with q.lock:   # a person's stop of the scan, or a guard trip, is never an error to go on after
                skip = self._queue_skip if self._queue_skip and self._queue_skip[0] == item.id else None
                if skip is not None:
                    self._queue_skip = None
                skipped = skip is not None and not ok and not tripped   # it ended at the skip (a trip still pauses)
                if skipped:   # a person skipped it: it ends there, and the queue goes on whatever on a failure says
                    q.mark(item, "skipped", "skipped by %s" % skip[1])   # who, in words (queue_skip)
                # a pause asked for meanwhile (queue_pause) becomes this one, the failure's or the block's Pause
                # after, which is never taken back: a take-back then can't run the queue past either
                if not ok and not skipped and (q.state == "running" or self._pause_asked()) and (
                        q.on_error == "pause" or item.status == "stopped" or tripped):
                    q.state, q.reason = "pausing", "%s: %s%s" % (item.name, message, "; a guard tripped, so the "
                                                                 "queue pauses whatever on a failure says"
                                                                 if tripped and q.on_error != "pause" else "")
                    q.save()
                elif item.then_pause and (q.state == "running" or self._pause_asked()) and q.next_waiting() is not None:
                    q.state, q.reason = "pausing", "paused after %s, as asked" % item.name   # the rest wait for you
                    q.save()
            if not ok and not skipped and item.status == "failed" and self.queue_heard is not None:
                try:   # the chats it concerns hear of it (the portal's notices); never the queue's business
                    self.queue_heard(item, message)
                except Exception:
                    pass
        self._queue_scripts = {}   # what a person approved of its scripts was for this queue run only
        done = sum(1 for i in q.items if i.status == "done")
        self._queue_logged("queue_end", by, self._named_in_reason(q.reason), state=q.state, reason=q.reason, done=done)
        # the morning's account, from the record alone: done, stopped part-way with its data, not run, every alarm
        lines = q.summarize(started, list(self.monitor.alarms), self._run_points,
                            lambda item: self.unshared_work(item.whose()))
        ran = [i.run_id for i in q.items if i.run_id and i.started and i.started >= started]
        if ran and self.auto_report != "off":   # one report of everything this queue measured, like a lab notebook page
            try:   # opening with the account: it paused, what never ran (Alex's said "1 run" and its results only);
                # one that names unshared work stays with the queue
                self.report(ran, title=given_name(q.name) or "Queue of %s" % datetime.now().strftime("%d %b %Y"),
                            summary="" if (q.last or {}).get("unshared") else "\n\n".join(lines),
                            fmt=self.auto_report, by="kelvin (automatic)", folder=self.reports_dir / "queues")
            except Exception as e:
                self.gate.log.write("report_failed", by="kelvin (automatic)", runs=len(ran), error=str(e)[:300])
        self.tell("run", "Queue finished" if q.state == "idle" else "Queue paused", "\n".join(lines)[:1500],
                  bool((q.last or {}).get("unshared")))

    @contextlib.contextmanager
    def _queue_lab(self, gen: int) -> Iterator[bool]:
        """The lab for the queue's next step, waited for as long as the work that has it takes, but never past a Stop
        or a Skip (the gate's stops since gen): then it yields False, holding nothing, and the item doesn't start. A
        field test's queue waited here with no end, its item "starting", so it could be neither skipped nor removed."""
        took = True
        while not self.lock.acquire(timeout=STOP_SETTLE_S):
            if self.gate.stop_generation != gen:
                took = False
                break
        try:
            yield took
        finally:
            if took:
                self.lock.release()

    def _queue_ask_again(self, items: List[Item], by: str, grants: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Items added or changed after the queue's approval (copies, as they are now), checked as its start checks
        them, the lab held as then, inside what was approved already (grants): only what they drive beyond it asks a
        person, and an item that drives nothing new (a measurement) asks nobody. Their approval ({grants: theirs,
        ...}), or None, the queue pausing before them and saying why."""
        q = self.queue
        with self._queue_lab(self.gate.stop_generation) as took:
            if not took:   # a Stop while it waited for the lab: the queue is pausing anyway
                return None
            self.busy = "the queue: checking %s added after its approval" % self._queue_counts(items)
            try:
                with self.lock.only(self._involved(self._uses("\n".join(i.text for i in items)))), \
                        self.gate.standing(grants):
                    got = self._queue_approve(items, by, "the queue paused before them", again=True)
            except Exception as e:   # an item that no longer parses...: said, the queue paused
                got = {"ok": False, "said": "the queue paused before them: %s" % e}
            finally:
                self.busy = None
        if got["ok"]:
            with q.lock:
                self.gate.queue_actions = self.gate.queue_actions | got["actions"]
                self._queue_scripts.update(got.get("scripts") or {})
            self.gate.log.write("queue_approved", by=by, items=len(items))
            return got
        with q.lock:
            if q.state == "running" or self._pause_asked():   # one asked for meanwhile is this one now (queue_pause)
                q.state = "pausing"
                q.reason = "%s (added or changed after the queue was approved)" % got["said"].splitlines()[0]
                q.save()
        return None

    def _started_for(self, only: List[str], ran: bool = False) -> str:
        """What a start with a pause point pauses after, in words: the item marked then_pause it started with, while it
        waits or runs (ran: once it ran), or else "the items it was started for" (it was taken out or skipped)."""
        mark = next((i for i in self.queue.items if i.id == only[-1]), None)
        if mark is not None and mark.status in (("done", "failed", "stopped") if ran else ("waiting", "running")):
            return mark.name
        return "the items it was started for"

    def _restore_pending(self, item: Item) -> Optional[str]:
        """Why an item set to start after a step restoring the settings it ran with can't start now (None: that step
        finished, or it has none): the step was taken out of the queue, comes after it now, or didn't finish. Asked
        under the queue's lock, as the item is picked."""
        if not item.restored_by:
            return None
        step = next((i for i in self.queue.items if i.id == item.restored_by), None)
        if step is not None and step.status == "done":
            return None
        why = ("was taken out of the queue" if step is None else "comes after it in the queue now"
               if step.status in ("waiting", "running") else "didn't finish")
        return "not run: the step restoring the settings it ran with %s, so it would not have run as it ran" % why

    def _queue_hold_back(self, step: Item, message: str) -> None:
        """A step restoring the settings an item ran with didn't finish: that item is skipped, never run in
        conditions it didn't run in (a person can put it back in line)."""
        q = self.queue
        with q.lock:
            held = next((i for i in q.items if i.id == step.restores and i.status == "waiting"), None)
            if held is not None:
                q.mark(held, "skipped", ("not run: %s didn't finish (%s), so it would not have run as it ran"
                                         % (step.name, message or step.status))[:300])

    def _run_points(self, run_id: str) -> Optional[Tuple[int, int]]:
        """(points taken, points planned) of a run, from its record; None when it can't be read."""
        try:
            m = rundata.meta(self._run_dir(run_id))
            return int(m.get("points") or 0), int(m.get("planned_points") or 0)
        except Exception:
            return None

    def _queue_item(self, item: Item, position: int, grants: Dict[str, Allowed], by: str,
                    since: Optional[Tuple[int, int]] = None) -> Tuple[bool, str]:
        """Run one item under the queue's approval. (ok, message). since: the stops as they were when the queue
        picked it (a stop since then ends it)."""
        q = self.queue
        since = since or (self.gate.stop_generation, self.lab.stops.count)
        stops = since[0]
        with self._queue_lab(stops), self.gate.work_since(stops):   # no card of it shown after a Stop since it was picked
            if self.gate.stop_generation != stops:   # stopped while it waited for the lab: it never starts
                q.mark(item, "stopped", "%s before it started" % self.stop_said())
                return False, "stopped before it started"
            self.busy, self._acted = "queue %d/%d: %s" % (position, len(q.items), item.name), True
            self._queue_now.item = item.id   # its run's live view names it (_on_progress): its block's progress
            started = time.time()
            try:   # filed as the item was queued, never under a chat whose call goes on meanwhile (attributed)
                uses = self._involved(self._uses(item.text))   # the instruments it uses; the rest stay readable
                whose = item.whose()
                whose["private"] = self.unshared_work(whose)   # asked once, not at every event it writes
                if item.kind == "script":   # its own approval, as it starts: the queue's covers its scans and steps
                    with self.gate.acting_as("queue (started by %s)" % by), self.attributed(whose):
                        return self._queue_script(item, position, stops, by)
                with self.gate.standing(grants), self.gate.acting_as("queue (started by %s)" % by), \
                        self.attributed(whose):
                    if item.kind == "plan":
                        plan = self._plan(item.text)
                        meta = self._attribute(plan, legacy=item.legacy)
                        apart = meta.pop("_apart", "")   # kept with the item, said where its chat sees the queue
                        if item.library:   # a scan run again, its settings restored: noted under its own entry
                            meta["library"] = item.library
                        before = (self.live or {}).get("run_id")
                        try:
                            with self._device_protection(meta), self.lock.only(uses + self._involved(plan.requires)):
                                # checked before it reads running: its instruments, for what it needs of them, and
                                # its preconditions; a refusal says why and never showed it running
                                checked = self.engine.checked(plan)
                                if checked[0]:
                                    report = self.engine._refuse(plan.name, checked[0])
                                    q.mark(item, "failed", report.message)
                                    return False, report.message
                                if self.gate.stop_generation != stops:   # a Stop or a skip while it was checked
                                    q.mark(item, "stopped", "%s before it started" % self.stop_said())
                                    return False, "stopped before it started"
                                q.mark(item, "running")
                                report = self.engine.run(plan, meta=dict(meta, operator=by, queue={   # who started it
                                    "item": item.id, "position": position, "note": item.note}), folder=item.folder,
                                    since=since, checked=checked)
                        finally:   # one that ended on an error on its way out ends in the live view too
                            if (self.live or {}).get("run_id") != before:
                                self._live_ended((self.live or {}).get("run_id"))
                        status = {"done": "done", "aborted": "stopped"}.get(report.status, "failed")
                        if report.status == "aborted" and "stop" not in (report.message or "").lower():
                            status = "failed"
                        q.mark(item, status, report.message if status != "done" else "filed under %s without the "
                               "mounted sample: %s" % (meta.get("project_name") or "General", apart) if apart else "",
                               report.run_id)
                        with self.lock.only([]):   # its report uses no instrument
                            self._auto_report(report.run_id)
                        return status == "done", report.message
                    with self.lock.only(uses):
                        return self._queue_step(item, stops)
            except Exception as e:   # an instrument that stopped answering, a plan that no longer parses...
                q.mark(item, "failed", str(e)[:300])
                return False, str(e)
            finally:
                self.busy = None
                self._queue_now.item = None
                self._caps_if_waiting()
                self._look_after(started)

    def _queue_step(self, item: Item, gen: Optional[int] = None) -> Tuple[bool, str]:
        from ..engine import _Abort
        step, q = load_step(item.text), self.queue
        gen = self.gate.stop_generation if gen is None else gen
        for instr, param, value in step.sets:
            if self.gate.stop_generation != gen:
                q.mark(item, "stopped", "stopped before %s.%s was set" % (instr, param))
                return False, "stopped"
            r = self.gate._set(instr, param, value, True, "queue:" + item.name, gen=gen)   # a stop ends its waits too
            if not r.ok:   # a person's stop in the middle of it is a stop, not a failure to go on after
                stopped = self.gate.stop_generation != gen
                q.mark(item, "stopped" if stopped else "failed", r.message)
                return False, "stopped" if stopped else r.message
        warnings: List[str] = []
        try:
            if step.stabilize:   # its block says it settles, and when it gives up at the latest
                self._queue_step_now = {"item": item.id, "phase": "stabilize",
                                        "until": self._wall_until(step.stabilize.timeout)}
                self.engine._stabilize(step.stabilize, gen, warnings)
            stops = self.lab.stops.count
            if step.wait:   # and when its wait ends
                self._queue_step_now = {"item": item.id, "phase": "wait", "until": self._wall_until(step.wait)}
            if self.gate.stop_generation != gen or not self.lab.stops.sleep(self.lab.clock, step.wait, stops):
                raise _Abort("stop requested")   # a stop ends the wait at once, not at its next second
        except _Abort:
            q.mark(item, "stopped", "stopped while waiting")
            return False, "stopped"
        finally:
            self._queue_step_now = None
        q.mark(item, "done", "; ".join(warnings))
        return True, ""

    def _wall_until(self, seconds: float) -> float:
        """When (the computer's clock, epoch seconds) this much of the lab's time has passed: a simulated lab's clock
        may run faster (ScaledClock), or pass at once (SimClock)."""
        clock = self.lab.clock
        if getattr(clock, "simulated", False) and not getattr(clock, "speed", None):
            return time.time()
        return time.time() + max(0.0, float(seconds)) / float(getattr(clock, "speed", None) or 1.0)

    @_lookups_kept
    def _queue_script(self, item: Item, position: int, gen: int, by: str = "agent") -> Tuple[bool, str]:
        """A script item, run as run_script runs one: a person approves each run of the lab's own scripts, here at the
        queue's start for this queue run (_script_preapproval), so it runs without asking while its files and ranges
        are what they approved (_queue_cover), else it asks one as it starts; one of Kelvin's own in auto mode may be
        covered as auto mode covers run_script's run, fenced (_auto_judged; never one a chat queued after it read text
        from outside the lab: its item's outside); its run records its place in the queue. gen: the stop generation
        when the queue picked it (a stop since then, or while its card waited, is a stop, not a failure). by: who
        started the queue, its run's operator."""
        from .. import scriptrun
        q = self.queue
        try:
            spec = load_script_item(item.text)
            prep = self._prepare_script(spec.path, spec.params, spec.args, spec.drives, version=spec.version,
                                        python=spec.python, action=spec.action)
        except (scriptrun.ScriptError, PlanError, KeyError, OSError) as e:
            message = "script not run: %s" % (e.args[0] if e.args else e)
            q.mark(item, "failed", message[:300])
            return False, message
        kept = self._kept_version(prep.path)
        queued = kept is not None and kept.approved and self._queue_covered.get(item.id) == kept.number
        text, report = self._script_run(prep, lambda t: t, {"operator": by, "queue": {
            "item": item.id, "position": position, "note": item.note}}, told=False, queued=queued, since=gen,
            ready=lambda: q.mark(item, "running"),   # running once its preflight passed, as a plan is
            outside=item.outside,   # queued by a chat that had read text from outside the lab: never auto mode's
            approved=self._queue_scripts.pop(item.id, None))   # a person's yes at the queue's start, once
        stopped = self.gate.stop_generation != gen
        if report is None:   # refused, declined or not ready: it never started
            q.mark(item, "stopped" if stopped else "failed", text[:300])
            return False, text
        status = "done" if report.status == "done" else "stopped" if stopped else "failed"
        q.mark(item, status, report.message if status != "done" else "", report.run_id)
        return status == "done", report.message

    # ------------------------------------------------------------------ the person's library, and runs again (people)

    def library_view(self) -> Dict[str, Any]:
        """The person's library for the Runs panel (scanlibrary.py): {scripts, scans}, the latest used first. A
        script's entry also says whether its file is there, whether it has changed since its last run read it, and
        the settings it takes with their values in the file now."""
        scripts, scans = [], []
        entries = self.library.entries()
        here = {e["id"] for e in entries}
        for e in entries:
            if e.get("replaced_by") in here:   # a version a Save replaced: kept with its runs, out of the list
                continue
            (scans if e["kind"] == "plan" else scripts).append(self._entry_view(e))
        return {"scripts": scripts, "scans": scans}

    def _entry_view(self, e: Dict[str, Any]) -> Dict[str, Any]:
        view = dict(e, last_run=(e.get("runs") or [None])[0])
        view.setdefault("color", "")   # a person's colour and note for it (library_meta): "" for none
        view.setdefault("note", "")
        if e["kind"] == "script":
            view.setdefault("params", {})
            view.setdefault("args", [])
            view.setdefault("python", None)
            view.update(self._script_now(str(e.get("path") or ""), e.get("sha256")))
        return view

    @staticmethod
    def _script_now(path: str, sha: Optional[str]) -> Dict[str, Any]:
        """A script's file as it is now: whether it is there, whether it differs from the text a run read (sha: that
        run's sha256), and its settings with their values in it (settable: {name: value}; notes: {name: the comment
        beside it})."""
        from .. import scriptrun
        p = Path(path)
        out: Dict[str, Any] = {"exists": p.is_file(), "changed": False, "settable": {}, "notes": {}}
        if not out["exists"]:
            return out
        try:
            text = scriptrun.source_of(p)
            out["changed"] = bool(sha) and hashlib.sha256(text.encode("utf-8")).hexdigest() != sha
            found = scriptrun.parameters(text)
        except scriptrun.ScriptError as e:
            out["problem"] = str(e)
            return out
        out["settable"] = _json_safe({q.name: q.value for q in found})   # as JSON carries it (a script's 1e999)
        out["notes"] = {q.name: q.note for q in found if q.note}
        return out

    def library_import(self, path: Any, by: str = "human") -> Dict[str, Any]:
        """A script a person chose (the Runs panel's Import): in their library from now on, where it may run though it
        is outside the lab's scripts folders, with the same check and approval as any; and what check_script says of
        it now ({entry, check}). ValueError: it can't be imported, in words."""
        from .. import scriptrun
        raw = str(path or "").strip().strip('"')
        if not raw:
            raise ValueError("give the script's path")
        p = Path(raw).expanduser()
        if not p.is_absolute():
            raise ValueError("give the script's full path, such as C:\\Lab\\scripts\\sweep.py")
        p = p.resolve()
        if not p.is_file():
            raise ValueError("%s %s" % (p, "is a folder: choose a script in it" if p.is_dir() else "does not exist"))
        try:
            scriptrun._runnable(p)
            text = scriptrun.source_of(p)
            compile(text, str(p), "exec")
        except scriptrun.ScriptError as e:
            raise ValueError(str(e)) from None
        except (SyntaxError, ValueError) as e:
            raise ValueError("%s does not parse as Python 3 (%s)" % (p.name, getattr(e, "msg", None) or e)) from None
        entry = self.library.add_script(p)
        self.gate.log.write("library", by=by, change="imported", name=entry["name"], path=str(p))
        return {"entry": self._entry_view(entry), "check": self.script_check(str(p))}

    def library_change(self, op: str, entry_id: str, name: Any = None, by: str = "human") -> Dict[str, Any]:
        """rename (name) or remove an entry of the library. KeyError: none such; ValueError: not a name."""
        if op == "rename":
            entry = self.library.rename(entry_id, name)
        elif op == "remove":
            entry = self.library.remove(entry_id)
        else:
            raise ValueError("unknown change %r (rename or remove)" % op)
        self.gate.log.write("library", by=by, change=op + "d", name=entry.get("name"), path=entry.get("path"))
        return entry

    def library_meta(self, entry_id: str, name: Any = None, color: Any = None, note: Any = None,
                     by: str = "human") -> Dict[str, Any]:
        """A person's name, colour (#rrggbb; "" for none) and note for an entry of the library, each only when given:
        how the entry, and the queue's items of it, show. KeyError: none such; ValueError: not a name, a colour or a
        note."""
        entry = self.library.meta(entry_id, name, color, note)
        self.gate.log.write("library", by=by, change="described", name=entry.get("name"), path=entry.get("path"),
                            color=entry.get("color") or None)
        return self._entry_view(entry)

    def library_files(self) -> Dict[str, Any]:
        """The scripts a person may add as functions: every .py and .ipynb in the lab's scripts folders (Settings) and
        their sub-folders, environments, caches, hidden folders and links left out (scanlibrary.runnable_files), at
        most scanlibrary.MAX_FILES in all, each folder its share (a big one hides none of the others), each by its
        path in its folder: {folders, files: [{path, rel, name, kind, folder}], more, folder: the first of them, None
        when none is set}. Read only."""
        from ..scanlibrary import MAX_FILES, runnable_files, shares
        roots = [Path(f).expanduser() for f in self.scripts_folders()]
        lists = [runnable_files(root, MAX_FILES) for root in roots]
        room = shares([len(found) for found, _ in lists], MAX_FILES)
        files = [dict(f, folder=str(root)) for root, (found, _), n in zip(roots, lists, room) for f in found[:n]]
        return {"folder": str(roots[0]) if roots else None, "folders": [str(r) for r in roots], "files": files,
                "more": any(cut or len(found) > n for (found, cut), n in zip(lists, room))}

    def library_inspect(self, path: Any) -> Dict[str, Any]:
        """What a script offers as a function, read and never run or imported: {name (the file's), path, settable
        ({name: value in the file}), notes ({name: the comment beside it}), problem (why it can't be read or run,
        else None)}. A path relative to the lab's scripts folders is read in the first that has it. ValueError: no
        path."""
        from .. import scriptrun
        raw = str(path or "").strip().strip('"')
        if not raw:
            raise ValueError("give the script's path")
        p = Path(raw).expanduser()
        roots = [Path(f).expanduser() for f in self.scripts_folders()]
        if not p.is_absolute() and roots:
            rel = p
            p = next((r / rel for r in roots if (r / rel).exists()), roots[0] / rel)
        out: Dict[str, Any] = {"name": p.name, "path": str(p), "settable": {}, "notes": {}, "problem": None}
        if not p.is_absolute():
            out["problem"] = "give the script's full path, such as C:\\Lab\\scripts\\sweep.py"
        elif not p.is_file():
            out["problem"] = "%s %s" % (p, "is a folder: choose a script in it" if p.is_dir() else "does not exist")
        else:
            try:
                found = scriptrun.parameters(scriptrun.source_of(scriptrun._runnable(p)))
                out["settable"] = _json_safe({q.name: q.value for q in found})
                out["notes"] = {q.name: q.note for q in found if q.note}
            except scriptrun.ScriptError as e:
                out["problem"] = str(e)
        return out

    def library_run(self, entry_id: str, params: Optional[Dict[str, Any]] = None, args: Optional[List[Any]] = None,
                    at_end: bool = False, by: str = "human", at: Optional[int] = None) -> Dict[str, Any]:
        """An entry of the library, run again (queue_run_now), as whose work its latest run was (its marks: a
        confidential project's scan stays that project's): a scan as it ran; a script as its file is now, with the
        values given, else those its last run changed, its arguments, and the Python its last run had while Kelvin
        still runs the lab's scripts with it. at: queued at that place instead (queue_run_now)."""
        entry = self.library.get(entry_id)
        whose = dict(entry.get("marks") or {})
        if entry["kind"] == "plan":
            with self.attributed(whose):
                return self.queue_run_now([str(entry.get("text") or "")], at_end, by, library=entry_id, at=at)
        item: Dict[str, Any] = {"script": str(entry.get("path") or "")}
        params = entry.get("params") if params is None else params
        args = entry.get("args") if args is None else args
        if not isinstance(params, dict) or not isinstance(args, list):
            raise ValueError("params is a mapping of setting: value, and args a list")
        if params:
            item["params"] = dict(params)
        if args:
            item["args"] = [str(a) for a in args]
        notes: List[str] = []
        python = self._python_here(item["script"], entry.get("python"), notes)
        if python:
            item["python"] = python
        item["script"] = self._again(item["script"], entry.get("module"))
        with self.attributed(whose):   # its item knows its entry: the Sequence shows the entry's name and colour
            return self.queue_run_now([yaml.safe_dump(item, sort_keys=False, allow_unicode=True)], at_end, by, notes,
                                      library=entry_id, at=at)

    def _again(self, path: str, module: Any) -> str:
        """How a script is named to run again as it ran: a module of the lab's own, which ran as python -m runs it, as
        "-m <module>" (one asked for so may import its package by name only, which as a file it can't), while that
        still finds this very file in the lab's scripts folders; else by its path, so another copy of the package
        (nvpulse beside v2/nvpulse) never runs in its place."""
        if not module:
            return path
        from .. import scriptrun
        try:
            real = Path(path).expanduser().resolve()
            again = scriptrun.locate_module(str(module), self.scripts_folders())[0]
        except (scriptrun.ScriptError, OSError, ValueError):
            return path
        return "-m %s" % module if real.is_file() and again == real else path

    def _python_here(self, script: str, python: Any, notes: List[str]) -> Optional[str]:
        """The Python a run had (as its record names it), if Kelvin still runs the lab's scripts with it here; else
        None, and a line for notes: the script runs with the Python Kelvin picks."""
        if not python:
            return None
        from .. import scriptrun
        roots = [Path(f).expanduser().resolve() for f in self.scripts_folders()]
        if scriptrun.python_named(Path(script), roots, self.scripts_python() or "", str(python)):
            return str(python)
        notes.append("It ran with %s, which isn't here now: it runs with the Python Kelvin picks" % python)
        return None

    # ------------------------------------------------------------------ the scan editor (people, the Runs panel)

    def scan_parts(self, entry_id: Optional[str] = None, item: Any = None) -> Dict[str, Any]:
        """A scan of the library in the scan editor (scanedit.py), a scan waiting in the queue (item: its id or #n,
        which the editor's Save puts back with queue_edit), or a new scan (neither): {id, name, edited_from (the scan
        it was edited from, until it is renamed), parts, lab: what a scan can step or set and record ({set, read}:
        key, unit), check: scan_check}; a queued one's also {item: its id, library: the entry its runs are noted
        under}. KeyError: no such entry or item; ValueError: it is a script or a step, or its text isn't a plan."""
        from .. import scanedit
        name, came, queued = "", None, None
        if item not in (None, ""):
            queued = self.queue.find(item)
            name = queued.name
            if queued.kind != "plan":
                raise ValueError("%s is a %s, not a scan" % (name, KINDS.get(queued.kind, queued.kind)))
            data = self._kept_plan({"text": queued.text})
            if data is None:
                raise ValueError("%s isn't a plan the editor can read" % name)
        elif entry_id:
            entry = self.library.get(entry_id)
            name = str(entry.get("name") or "")
            if entry["kind"] != "plan":
                raise ValueError("%s is a script: its settings are under Show" % name)
            data = self._kept_plan(entry)
            if data is None:
                raise ValueError("%s isn't kept as a plan the editor can read" % name)
            came = None if entry.get("named") else entry.get("edited_from")
        else:
            data = {"plan": "scan"}
        parts = scanedit.to_parts(data)
        out = {"id": entry_id or None, "name": name, "edited_from": came, "parts": parts, "lab": self._scan_choices(),
               "check": self.scan_check(parts)}
        if queued is not None:
            out.update(id=None, item=queued.id, library=queued.library)
        return out

    def scan_text(self, parts: Any) -> str:
        """The plan the scan editor's parts make, as text (as Kelvin keeps it: _editor_plan), nothing kept or checked:
        what Save puts back into the queue item the editor shows (queue_edit checks it). ValueError: they can't make
        a plan, and why."""
        return plan_text(self._editor_plan(parts))

    @staticmethod
    def _kept_plan(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """A library scan's plan as a mapping; None when its text isn't one."""
        try:
            data = load_yaml(str(entry.get("text") or ""))
        except yaml.YAMLError:
            return None
        return data if isinstance(data, dict) else None

    def _scan_choices(self) -> Dict[str, List[Dict[str, Any]]]:
        """What a scan in the editor can step or set (set: the lab's settings, and its cards' actions for a setup) and
        record (read), each with its unit: from the lab's cards, nothing is read. instruments: the same by instrument,
        for the editor's two menus (an instrument, then its parameter): each by its name, with its model, kind and
        address (two of one model told apart), off (switched off, or not connected), its headline reading, and its
        set and read: {param, label, unit, group} (drive, action; name: the lab's own name for it; choices: what a
        switch or a list setting takes, its words). group: what it is, as the Lab panel groups an instrument's
        parameters: reading (only read: a lock-in's X, Y, R, θ), output (a drive), setting (configuration: its time
        constant) or action. The editor offers only readings for what a scan records: settings and outputs are set
        once (Setup), and every run keeps them all as they were at its start and end (its conditions)."""
        settable: List[Dict[str, Any]] = []
        readable: List[Dict[str, Any]] = []
        instruments: List[Dict[str, Any]] = []
        named: Dict[str, str] = {}   # the lab's own name for a key (names:), shown beside it
        for alias, key in sorted(self.lab.config.names.items()):
            named.setdefault(key, alias)
        for name in sorted(self.lab.instruments):
            inst = self.lab.instruments[name]
            card = inst.card
            mine: Dict[str, Any] = {"name": name, "model": card.model, "kind": card.kind,
                                    "address": inst.config.address, "off": not inst.enabled or bool(inst.unavailable),
                                    "headline": card.headline if card.headline in card.params else None,
                                    "set": [], "read": []}
            for p in card.params.values():
                key = "%s.%s" % (name, p.name)
                alias = {"name": named[key]} if key in named else {}
                group = "output" if p.is_drive else "setting" if p.set_cmd is not None else "reading"
                if p.set_cmd is not None and p.type not in ("trace", "image"):
                    settable.append(dict({"key": key, "unit": p.unit, "drive": p.is_drive}, **alias))
                    choices = list(p.words or ("on", "off")) if p.type == "bool" else \
                        list(p.values or {}) if p.type == "enum" else None
                    mine["set"].append(dict({"param": p.name, "label": p.title, "unit": p.unit, "drive": p.is_drive,
                                             "group": group}, **alias, **({"choices": choices} if choices else {})))
                if p.get_cmd is not None:
                    readable.append(dict({"key": key, "unit": p.unit, "group": group}, **alias))
                    mine["read"].append(dict({"param": p.name, "label": p.title, "unit": p.unit, "group": group},
                                             **alias, **({"type": p.type} if p.type in ("trace", "image") else {})))
            settable += [{"key": "%s.%s" % (name, a), "unit": "", "action": True} for a in card.actions]
            mine["set"] += [{"param": a, "label": act.label or a.replace("_", " "), "unit": "", "action": True,
                             "group": "action"} for a, act in card.actions.items()]
            instruments.append(mine)
        return {"set": settable, "read": readable, "instruments": instruments}

    def _unit_of(self, key: str) -> str:
        spec = self._spec(key)
        return spec.unit if spec is not None else ""

    def scan_check(self, parts: Any) -> Dict[str, Any]:
        """A scan in the editor as it stands, checked beside whatever else Kelvin does: {text (its plan), loads (it is
        a plan), points (with a ramp, an estimate: estimate; None when its time can't be told), counts (each loop's
        points, by its key), time (as its card would say it: timing.py), problems (load_plan's, then the gate's:
        limits, read-only settings, instruments off, interlocks)}. No instrument is asked anything: what the checks and
        the time need of the lab is the latest Kelvin has seen (_SeenGate)."""
        from .. import techniques
        from ..forecast import Forecast
        out: Dict[str, Any] = {"text": "", "loads": False, "points": None, "estimate": False, "counts": {}, "time": "",
                               "problems": []}
        try:
            out["text"] = plan_text(self._editor_plan(parts))
            plan = self._plan(out["text"])
        except PlanError as e:
            out["problems"] = list(e.errors)
            return out
        except (ValueError, yaml.YAMLError) as e:
            out["problems"] = [str(e).splitlines()[0] if str(e) else type(e).__name__]
            return out
        engine = RunEngine(_SeenGate(self))
        problems = engine.validate(plan)
        if not problems:
            problems += engine.interlock_problems(plan)
        try:
            forecast = Forecast(engine).plan(plan)
            techniques.account(forecast, engine.lab, plan)
            out["time"] = forecast.duration().lstrip(", ")
        except Exception:   # its time stays unsaid; the problems say what is wrong
            pass
        known = [a for a in plan.axes if a.kind in ("instrument", "technique", "variable") or
                 a.kind == "ramp" and a.estimate]
        out.update(loads=True, problems=problems, estimate=plan.ramp is not None,
                   points=plan.points if plan.ramp is None or plan.ramp.estimate else None,   # a ramp untimed: unknown
                   counts={a.key: a.count for a in known})
        return out

    def scan_save(self, parts: Any, base_id: Optional[str] = None, by: str = "human",
                  as_new: bool = False) -> Dict[str, Any]:
        """A scan from the editor, kept in the library as an entry of its own, the person's. Named as its plan is; while
        it keeps the name it came with, as that scan is, marked edited from it, and the editor's Save puts it in that
        scan's place in the list (the scan it was edited from, base_id, stays with its runs as the version before:
        ScanLibrary.replace). as_new: Save as…, a scan of its own beside the one it came from. Whose work it is: as that
        scan's runs were; one taken out of the library meanwhile leaves it a scan of its own. {entry, new: false when
        the library had this very scan}. ValueError: it isn't a plan, and why."""
        from ..scanlibrary import summary
        try:
            base = self.library.get(base_id) if base_id else None
        except KeyError:
            base = None
        # kept with the instruments' own names: a lab's own name (names:) changed later never changes a kept scan
        data = self._editor_plan(parts)
        text = plan_text(data)
        try:
            self._plan(text)
        except PlanError as e:
            raise ValueError("not saved: " + "; ".join(e.errors[:5])) from None
        name = str(data.get("plan") or "")
        same = base is not None and name == str((self._kept_plan(base) or {}).get("plan") or "")
        entry, new = self.library.add_plan(text, base["name"] if same else name, summary(data, self._unit_of),
                                           edited_from=base["name"] if same else None,
                                           marks=base.get("marks") if base is not None else None)
        if new:
            self.gate.log.write("library", by=by, change="saved", name=entry["name"],
                                edited_from=base["name"] if base is not None else None)
        # Save: one scan of the name in the list, one Kelvin noted from a run too (two read as a duplicate: Jordan,
        # F062); the one before stays with its runs. A scan kept from a VI or a Special Measure file stays listed as
        # that file's; Save as… keeps both
        if same and not as_new and base is not None and base.get("source") not in ("labview", "specialmeasure"):
            self.library.replace(base["id"], entry["id"])
        return {"entry": self._entry_view(entry), "new": new}

    def scan_run(self, parts: Any, base_id: Optional[str] = None, at_end: bool = False,
                 by: str = "human") -> Dict[str, Any]:
        """A scan from the editor, run as a scan of the library runs (library_run: the queue, its gate and its
        approval; the editor drives nothing itself): checked as the queue checks it, kept in the library (scan_save),
        then run, or with at_end queued. {queue, message, entry}; ValueError: not added, and why."""
        text = plan_text(self._editor_plan(parts))
        try:
            problems = self._queue_problems(text)
        except PlanError as e:
            problems = [str(e)]
        if problems:
            raise ValueError("not added: " + "; ".join(problems[:5]))
        saved = self.scan_save(parts, base_id, by)
        return dict(self.library_run(saved["entry"]["id"], at_end=at_end, by=by), entry=saved["entry"])

    def queue_run_now(self, texts: List[str], at_end: bool = False, by: str = "human",
                      notes: Iterable[str] = (), restores: bool = False,
                      library: Optional[str] = None, at: Optional[int] = None) -> Dict[str, Any]:
        """Items a person runs now, from the Runs panel, filed as whose work this thread does (a run again's: the
        run's own): checked together first, then at the front of the line, the last marked then_pause, and the queue
        started (its approval, as ever: this returns once it is answered); that start runs them alone, and the queue
        pauses after them if more items wait. While the queue runs they go next in line, and it goes on as it was;
        while it is pausing, or running a start with a pause point (another Run's, which runs only what it was
        started for), they wait next in line after what it still runs, marked as well, for its next start. at_end: at
        the end of the queue, not started; at: at that place instead (1 = first; the Runs panel's ⇒, after the item a
        person selected), the others after it, not started either. restores: the first is a step setting back what
        the second ran with (if it doesn't finish, the second is skipped). library: the entry the last one's runs are
        noted under. {queue, message}; ValueError: nothing was added, and why (a start that didn't happen takes them
        out again)."""
        for text in texts:
            try:
                problems = self._queue_problems(text)
            except PlanError as e:
                problems = [str(e)]
            if problems:
                raise ValueError("not added: " + "; ".join(problems[:5]))
        q = self.queue
        # each script version's run marks, read from its run's folder before the queue's lock is taken: a Stop, a
        # Skip and the queue's own thread take that lock, and a data folder on a share may stall
        marks = [self._version_marks(text) for text in texts]
        with q.lock:
            running = q.state in ("running", "pausing")
            pausing = q.state == "pausing"
            only = self._queue_only if q.state == "running" else None   # a start with a pause point: not run by it
            if at is not None:   # where the person put them: there, and nothing starts
                at_end, first = True, max(1, min(int(at), len(q.items) + 1))
            else:
                first = None if at_end else next((n for n, i in enumerate(q.items, 1) if i.status == "waiting"), None)
            if first is not None and only is not None and at is None:   # after the items that start still runs
                first = max((n + 1 for n, i in enumerate(q.items, 1) if i.status == "waiting" and i.id in only),
                            default=first)
            last = len(texts) - 1
            # a Run into a queue a Clear finished emptied is a sequence of its own, named by its minute, never filed
            # under the name the cleared one had (scanqueue.ScanQueue.name_cleared); given back if it doesn't start
            set_aside = q.name if not at_end and q.kept_over_clear() else None
            if set_aside is not None:
                q.name_kept = False
            added = [self._queue_put(text, None if first is None else first + k, "", by,
                                     then_pause=not at_end and (not running or pausing or only is not None)
                                     and k == last, library=library if k == last else None, marks=marks[k])
                     for k, text in enumerate(texts)]
            if restores and len(added) > 1:   # the step and the item it restores for, each knowing the other
                added[0].restores, added[1].restored_by = added[1].id, added[0].id
                q.save()
            after = "the item running now" if only is None else self._started_for(only)
            place = q.items.index(added[0]) + 1 if added else 0
        names = " and ".join(i.name for i in added)
        if at is not None:
            said = "added %s as #%d" % (names, place)
        elif at_end:
            said = "added %s at the end of the queue" % names
        elif running:
            them = "them" if len(added) > 1 else "it"
            said = "added %s next in line: %s" % (names, (
                "the queue pauses after %s, as asked; start it again to run %s, and it pauses after %s" % (
                    after, them, them)) if pausing or only is not None else (
                "after the item running now, the queue asks you about %s, as %s came after its approval"
                % (them, "they" if len(added) > 1 else "it")))
        else:
            said = self.queue_start(by)
            if not said.startswith("queue started"):
                for item in added:
                    try:
                        q.remove(item.id)
                    except (KeyError, ValueError):
                        pass
                with q.lock:   # nothing of it went in: the emptied queue keeps the name it kept
                    if set_aside is not None and not q.items:
                        q.name, q.name_kept = set_aside, True
                        q.save()
                raise ValueError(said)
        return {"queue": self.queue_view(), "message": "\n".join(list(notes) + [said])}

    def lab_now(self, names: Iterable[str]) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
        """The settings and readings of these instruments as they are now (lab.snapshot), each read with its own lock
        beside the work that changes the lab; and why each one that wasn't read wasn't ({instrument: why}): the work
        going on uses it, it is switched off or not connected, or it is no longer in the lab."""
        now: Dict[str, Dict[str, Any]] = {}
        unread: Dict[str, str] = {}
        for name in names:
            inst = self.lab.instruments.get(name)
            if inst is None or not inst.enabled:
                unread[name] = "not in the lab now" if inst is None else (self.lab.away(name) or "disconnected from Kelvin")
                continue
            with self._reading(name) as why:
                if why is None:
                    now.update(self.lab.snapshot([name]))
                    self._keep(name, now.get(name) or {}, "read")
            if why is not None:
                unread[name] = why
        return now, unread

    def _own(self, rec: Any, plan: Dict[str, Any], kind: str) -> set:
        """What a run set itself, so never a setting to put back before it runs again: a plan's setup and sweeps, or
        what a script set (its meta's sets; a script run before Kelvin kept them has none)."""
        if kind == "plan":
            return self._own_keys(plan)
        return {str(k) for k in (rec.meta or {}).get("sets") or []}

    def _own_keys(self, plan: Dict[str, Any]) -> set:
        """What a plan sets itself: its setup and what it sweeps. A run's start snapshot is read before its setup, so
        these are never settings to put back: the plan sets them again."""
        try:
            p = self._plan(plan_text(plan))
        except Exception:   # a plan this lab can't read now: nothing is its own, as for a script
            return set()
        return {s.key for s in p.setup} | {a.key for a in p.axes if a.kind in ("instrument", "ramp")} \
            | {k for k, _ in p.swept_settings()}

    def _conditions(self, then: Dict[str, Any], now: Dict[str, Dict[str, Any]], own: Iterable[str] = (),
                    unread: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
        """A run's start (its snapshot) beside the lab now, one line per setting or reading: {key, then, now, unit,
        differs, settable, drive, own}, and why, where now is None: why it couldn't be read now (unread, by
        instrument: lab_now; or the reading failing). Settable: its card sets it (and its instrument is in the lab);
        own: the plan sets it itself (_own_keys), so it never differs; a reading that failed then, a trace and an
        acquisition are left out."""
        own, unread = set(own), unread or {}
        out = []
        for name, values in then.items():
            if not isinstance(values, dict):
                continue
            inst = self.lab.instruments.get(name)
            for param, was in values.items():
                if not _restorable(was):
                    continue
                spec = inst.card.params.get(param) if inst is not None else None
                if spec is not None and (spec.acquires or spec.type in ("trace", "image")):
                    continue
                read = (now.get(name) or {}).get(param)
                got = read if _restorable(read) else None
                key = "%s.%s" % (name, param)
                line = {"key": key, "then": was, "now": got, "unit": spec.unit if spec is not None else "",
                        "differs": key not in own and got is not None and not _same_value(spec, was, got),
                        "settable": spec is not None and spec.set_cmd is not None,
                        "drive": spec is not None and spec.is_drive, "own": key in own}
                if got is None:
                    line["why"] = unread.get(name) or (str(read)[:200] if read is not None else "not read now")
                out.append(line)
        return out

    @staticmethod
    def _read_whole(conditions: List[Dict[str, Any]], unread: Dict[str, str]) -> bool:
        """Whether the lab was read now for every instrument of a run's start and every setting it had: else what
        isn't known now can't be said to be as it was."""
        return not unread and all(c["now"] is not None for c in conditions if c["settable"])

    def _to_restore(self, conditions: List[Dict[str, Any]], whole: bool) -> Tuple[Dict[str, Any], List[str]]:
        """The settable settings to put back as a run started ({key: value}), those that differ now and that this lab
        takes now; and lines for those it doesn't."""
        out: Dict[str, Any] = {}
        notes: List[str] = []
        for c in conditions:
            if not (c["settable"] and c["differs"]):
                continue
            key = c["key"]
            try:
                inst, spec = self.lab.resolve(key)
                target = spec.coerce(c["then"])
                lim = inst.limits(spec.name)
                if spec.numeric and lim and not lim[0] <= target <= lim[1]:
                    if spec.is_drive and spec.distance(target) == 0:   # off below its least (a sine out at 0 V)
                        out[key] = spec.safe
                        continue
                    notes.append("%s isn't restored: %s is outside its limits now [%s, %s]"
                                 % (key, spec.show(target), num(lim[0]), num(lim[1])))
                    continue
            except (KeyError, ValueError) as e:
                notes.append("%s isn't restored: %s" % (key, e.args[0] if e.args else e))
                continue
            out[key] = c["then"]
        if not whole:
            notes.append("Some settings couldn't be read now (an instrument in use, disconnected from Kelvin or not answering), "
                         "so they aren't restored")
        return out, notes

    def _ran(self, run_id: str) -> Tuple[Any, Dict[str, Any], str]:
        """A run, to run again: (its record without rows, its plan as a mapping, "plan" or "script"). KeyError: no such
        run; ValueError: nothing to run again (data imported from another program, or no plan kept)."""
        rec = rundata.load(self._run_dir(run_id), with_rows=False)
        try:
            plan = yaml.safe_load(rec.plan_text) if rec.plan_text.strip() else {}
        except yaml.YAMLError:
            plan = {}
        plan = plan if isinstance(plan, dict) else {}
        if plan.get("imported"):
            raise ValueError("run %s is data imported from another program: there is nothing to run again" % run_id)
        if plan.get("script") or rec.meta.get("script"):
            return rec, plan, "script"
        if not plan.get("plan"):
            raise ValueError("run %s kept no plan to run again" % run_id)
        return rec, plan, "plan"

    def _script_ran(self, plan: Dict[str, Any], meta: Dict[str, Any]) -> Dict[str, Any]:
        """A script run's script as it ran: {path, exists, changed, sha256, params, args, python, action}."""
        from ..scanlibrary import params_from_changes
        path = str(plan.get("script") or meta.get("script"))
        now = self._script_now(path, plan.get("sha256"))
        params = plan["params"] if isinstance(plan.get("params"), dict) else params_from_changes(plan.get("changes"))
        return {"path": path, "exists": now["exists"], "changed": now["changed"], "sha256": plan.get("sha256"),
                "params": params, "args": [str(a) for a in plan.get("args") or []], "python": plan.get("python"),
                "action": plan.get("action") or ""}

    def run_again_view(self, run_id: str) -> Dict[str, Any]:
        """What running a run again runs, and how the lab differs now from when it started (GET
        /api/runs/{id}/again): {kind, name, text (a plan's, as it ran) or script, conditions, differ (the settable
        settings that differ now), read_now (false: some instrument in use couldn't be read now)}. The lab is read
        now, each instrument with its own lock beside the work that changes it."""
        rec, plan, kind = self._ran(run_id)
        then = rec.snapshots.get("start") or {}
        now, unread = self.lab_now(then)
        conditions = self._conditions(then, now, self._own(rec, plan, kind), unread)
        out: Dict[str, Any] = {"kind": kind, "name": str(plan.get("plan") or run_id.split("-", 2)[-1]),
                               "conditions": conditions,
                               "differ": sum(1 for c in conditions if c["settable"] and c["differs"]),
                               "read_now": self._read_whole(conditions, unread)}
        if kind == "plan":
            out["text"] = rec.plan_text
        else:
            out["script"] = self._script_ran(plan, rec.meta)
            try:   # whether its script.py can run as it ran: the text it ran, kept by Kelvin, and unchanged since
                self._script_as_run(run_id, Path(out["script"]["path"]))
                out["script"]["as_ran"] = True
            except (KeyError, ValueError, OSError) as e:
                out["script"]["as_ran"], out["script"]["as_ran_why"] = False, e.args[0] if e.args else str(e)
        return out

    def run_again(self, run_id: str, restore: bool = False, version: str = "then", at_end: bool = False,
                  by: str = "human") -> Dict[str, Any]:
        """A run run again, from the Runs panel (POST /api/runs/{id}/again), as queue_run_now runs it: the same plan;
        or the same script with the same values and arguments, as that run ran it (version then: its script.py, when
        the file has changed since or is gone) or the file as it is now (version now). restore: also back to the
        settable settings the lab had at its start that differ now: in a plan's setup (the plan's own setup and
        sweeps win), or a step before a script (if it doesn't finish, the script is skipped). Filed as whose work the
        run was (its project, chat, folder and marks): a run of it again is never shared more than it. A scan's runs
        are noted under its own entry in the library, restored or not. {queue, message}; ValueError (KeyError: no
        such run): why not."""
        if version not in ("then", "now"):
            raise ValueError("version is then (as it ran) or now (the file as it is)")
        rec, plan, kind = self._ran(run_id)
        whose = self._whose_run(rec.meta, self._run_dir(run_id).parent)
        restoring: Dict[str, Any] = {}
        notes: List[str] = []
        if restore:
            then = rec.snapshots.get("start") or {}
            now, unread = self.lab_now(then)
            conditions = self._conditions(then, now, self._own(rec, plan, kind), unread)
            restoring, notes = self._to_restore(conditions, self._read_whole(conditions, unread))
            if not then:
                notes.append("Run %s kept no settings from its start, so nothing is restored" % run_id)
        if kind == "plan":
            from ..scanlibrary import plan_id
            with self.attributed(whose):
                return self.queue_run_now([self._restored_plan(plan, restoring, notes)], at_end, by, notes,
                                          library=rec.meta.get("library") or plan_id(rec.plan_text))
        script = self._script_ran(plan, rec.meta)
        if version == "now" and not script["exists"]:
            raise ValueError("%s is no longer there: it can run again only as it ran then" % script["path"])
        item: Dict[str, Any] = {"script": script["path"]}
        if script["action"]:   # an experiment's: the same action again
            item["action"] = script["action"]
        if script["params"]:
            item["params"] = script["params"]
        if script["args"]:
            item["args"] = script["args"]
        if version == "then" and (script["changed"] or not script["exists"]):
            item["version"] = run_id   # its script.py, as that run ran it, in the file's folder
        python = self._python_here(script["path"], script["python"], notes)
        if python:
            item["python"] = python
        item["script"] = self._again(script["path"], plan.get("module"))
        texts = [yaml.safe_dump(item, sort_keys=False, allow_unicode=True)]
        if restoring:
            texts.insert(0, yaml.safe_dump({"step": "the lab as run %s started" % run_id, "set": restoring},
                                           sort_keys=False, allow_unicode=True))
        with self.attributed(whose):
            return self.queue_run_now(texts, at_end, by, notes, restores=bool(restoring))

    def _restored_plan(self, plan: Dict[str, Any], restoring: Dict[str, Any], notes: List[str]) -> str:
        """A plan's text with the settings to restore in its setup, before its own: what it sets itself (its setup,
        its sweeps) stays its own."""
        if not restoring:
            return plan_text(plan)
        p = self._plan(plan_text(plan))
        own = {s.key for s in p.setup} | {a.key for a in p.axes if a.kind in ("instrument", "ramp")} \
            | {k for k, _ in p.swept_settings()}
        left = sorted(k for k in restoring if k in own)
        if left:
            notes.append("The plan sets %s itself" % ", ".join(left))
        setup = {k: v for k, v in restoring.items() if k not in own}
        if not setup:
            return plan_text(plan)
        setup.update(plan.get("setup") or {})
        return plan_text(dict(plan, setup=setup))

    def run_data(self, run_id: str, columns: Optional[List[str]] = None, max_rows: int = 50, where: str = "") -> str:
        """A run's points as CSV, evenly thinned to max_rows; where: only the points meeting a condition (expr.py).
        Traces show as trace[n] and are not read (get_trace reads one). The readings a run's measurement chain names
        (R_xx) are columns of it, as compute and fit_run take them."""
        from ..datatools import ToolError, chain_columns
        try:
            d = self._run_dir(run_id)
            table = rundata.columns(d)
            rec = rundata.load(d, with_rows=False)
            chain_columns(rec, rec.columns.get("measures"), table)   # R_xx, as its plots show it
        except (KeyError, OSError, ValueError, ToolError) as e:
            return e.args[0] if e.args else str(e)
        if not table.n:
            return "run %s has no data" % run_id
        cols = columns or table.order
        missing = [c for c in cols if c not in table.order]
        if missing:
            return "unknown columns %s (have: %s)" % (", ".join(missing), ", ".join(table.order))
        picked = list(range(table.n))
        if where:
            try:
                picked = self._where(table, where)
            except ValueError as e:
                return "where not applied: %s" % e
            if not picked:
                return "no points of %s meet %s (of %d)" % (run_id, where, table.n)
        step = max(1, -(-len(picked) // max(1, int(max_rows))))
        shown = picked[::step]
        if shown[-1] != picked[-1]:
            shown.append(picked[-1])
        head = "%s: %d rows%s%s" % (run_id, table.n, "; %d where %s" % (len(picked), where) if where else "",
                                    "" if step == 1 else ", every %dth shown" % step)
        return "\n".join([head, ",".join(cols)] + [",".join(table.cell(c, i) for c in cols) for i in shown])

    @staticmethod
    def _where(table: rundata.Columns, where: str) -> List[int]:
        """The points (indices) of a run meeting a condition such as "smu.V > 1 and tc.T < 5"."""
        import numpy as np
        from .. import expr
        mask = np.asarray(expr.evaluate(where, table.number, np))
        if mask.dtype != bool:
            raise expr.ExprError("where needs a condition, e.g. smu.V > 1")
        return [int(i) for i in np.flatnonzero(np.broadcast_to(mask, (table.n,)))]

    def compute(self, run_id: str, expression: str, where: str = "", max_rows: int = 50) -> str:
        """An expression over a run's columns (expr.py): one number, or a value at each point shown against the
        swept axes, with its minimum and maximum and where they are; in its unit, as fit_run, plot_runs and the
        Analysis pane work it out (datatools.Source.quantity: an average of V columns is in V)."""
        import numpy as np
        from ..datatools import Source, ToolError
        try:
            src = Source(self, run_id)
        except ToolError as e:
            return e.args[0] if e.args else str(e)
        table = src.table
        run_id = src.run_id
        if not table.n:
            return "run %s has no data" % run_id
        axes = [a["key"] for a in src.rec.columns.get("axes") or []]
        picked = np.arange(table.n)
        try:
            if where:
                picked = np.asarray(self._where(table, where), dtype=int)
                if not picked.size:
                    return "no points of %s meet %s (of %d)" % (run_id, where, table.n)
            q = src.quantity(expression, rows=picked, per_point=False)
        except ValueError as e:
            text = str(e)
            prefix = "%s: " % str(expression or "").strip()
            return "not computed: %s" % (text[len(prefix):] if text.startswith(prefix) else text)
        value = np.asarray(q.values, dtype=float)
        unit = " " + q.unit if q.unit else ""   # the values as they are, in the unit they are in
        said = "" if q.unit is not None else "; its unit can't be told (%s)" % q.why
        scope = "%d points%s" % (picked.size, " where " + where if where else "")
        if value.ndim == 0:   # numbers to 12 significant figures (Columns.cell): where a narrow dip is, to the hertz
            return "%s = %.12g%s (over %s)%s" % (expression, float(value), unit, scope, said)
        if value.ndim > 1:
            return "not computed: the result has %d dimensions" % value.ndim
        n = value.size
        per_point = n == picked.size
        axes = [a for a in axes if a in table.numbers]

        def at(k: int) -> str:
            if not per_point:
                return "index %d" % k
            p = int(picked[k])
            return ", ".join("%s=%s" % (a, table.cell(a, p)) for a in axes) or "point %d" % p

        lines = ["%s over %s: %d values%s%s" % (expression, scope, n, ", in " + q.unit if q.unit else "", said)]
        if np.isfinite(value).any():
            lo, hi = int(np.nanargmin(value)), int(np.nanargmax(value))
            lines.append("min %.12g%s at %s; max %.12g%s at %s; mean %.12g%s" % (
                value[lo], unit, at(lo), value[hi], unit, at(hi), float(np.nanmean(value)), unit))
        else:
            lines.append("no finite values")
        step = max(1, -(-n // max(1, int(max_rows))))
        shown = list(range(0, n, step))
        if shown and shown[-1] != n - 1:
            shown.append(n - 1)
        if step > 1:
            lines.append("every %dth value shown" % step)
        head = "value" + (" [%s]" % q.unit if q.unit else "")
        if per_point:
            lines.append(",".join(["i"] + axes + [head]))
            lines += [",".join([table.cell("i", int(picked[k]))] + [table.cell(a, int(picked[k])) for a in axes] +
                               ["%.12g" % value[k]]) for k in shown]
        else:
            lines.append("index," + head)
            lines += ["%d,%.12g" % (k, value[k]) for k in shown]
        return "\n".join(lines)

    def trace(self, run_id: str, row: int, column: str, max_points: int = 200) -> str:
        try:
            one = rundata.trace_row(self._run_dir(run_id), column, int(row))   # that trace alone, from run.h5
        except KeyError as e:
            return e.args[0] if e.args and str(e.args[0]).startswith("no run") else "%s is not a trace column" % column
        except IndexError as e:
            return "row must be 0…%d" % (e.args[0] - 1)
        if one is None:   # a run not kept as run.h5 (being measured, or Kelvin's core alone)
            rows = self._rows(run_id)
            if not 0 <= row < len(rows):
                return "row must be 0…%d" % (len(rows) - 1)
            one = rows[row]
        rows = {row: one}
        values = rows[row].get(column)
        if not isinstance(values, list):
            return "%s is not a trace column" % column
        n = len(values)
        keep = thin(values, max(4, int(max_points)))   # a narrow dip or peak stays in, however few are shown
        axis = rows[row].get(column + ".axis") or rows[row].get(column + ".x")
        spec = self._spec(column)
        named = (spec.axis or spec.axis_step or ((spec.x_values,) if spec.x_values else ())) if spec else ()
        x_spec = self._spec("%s.%s" % (column.split(".")[0], named[0])) if named else None
        xs = trace_x(rows[row], column, n) if axis else None
        lines = ["%s row %d: %s%s" % (run_id, row, trace_summary(spec, values, xs, x_spec.unit if x_spec else "")
                                      if spec else "%d points" % n,
                                      "" if len(keep) == n else "; %d of them shown: the first, the last and each "
                                      "stretch's lowest and highest" % len(keep))]

        def y(i: int) -> str:
            return "nan" if values[i] is None else "%.6g" % values[i]
        if axis:
            xs = trace_x(rows[row], column, n)
            lines.append("x,y")
            lines += ["%.12g,%s" % (xs[i], y(i)) for i in keep]
        else:
            lines.append("index,y")
            lines += ["%d,%s" % (i, y(i)) for i in keep]
        return "\n".join(lines)

    # ------------------------------------------------------------------ pictures (look_at)

    def look(self, run_id: str = "", column: str = "", frame: str = "", camera: str = "") -> Tuple[Optional[bytes], str]:
        """look_at: (a PNG, its caption), or (None, why not). A run's plots as its report draws them (one column's
        alone; a 2-D scan with many rows as a map; a camera column as its last frame), a saved frame, or a frame
        read now from a camera."""
        from .. import pictures
        frame = str(frame or "")
        try:
            if camera:
                return self._look_camera(camera.strip())
            if frame and not run_id:
                return self._look_file(Path(frame))
            if not run_id:
                return None, ("say what to look at: run_id (a run's plots; 'last' for the latest), frame (a saved "
                              "frame's file) or camera (instrument.parameter, a frame read now)")
            if run_id == "last":
                ids = self.pick_runs(last=1)
                if not ids:
                    return None, "no runs yet"
                run_id = ids[-1]
            d = self._run_dir(run_id)
            if frame.strip().isdigit():   # a frame by its point's number (from 0): frame k of a stack
                ref, key, total = self._frame_at(d, column, int(frame))
                return self._look_array(rundata.frame(d, ref), "%s: frame %s of %s (%d frames)" % (
                    run_id, frame.strip(), key, total))
            if frame:   # one of this run's frames, by the reference its data keep
                return self._look_array(rundata.frame(d, frame), "%s, frame %s" % (run_id, frame))
            rec = rundata.load(d)
            cols = self._columns(rec)
            part = self._collector().run(run_id, [])
            head = "Run %s (%s, %s, %s points)" % (run_id, part.plan, part.status, part.points)
            measures = cols.get("measures") or []
            names = [m["key"] for m in measures]
            from ..chain import derived_readings
            derive = derived_readings(rec.meta.get("chain"), rec.meta.get("setup"), rec.snapshots.get("start"),
                                      measures)   # a reading its chain names (R_xx) is plotted under that name
            column = {d[1]: k for k, d in derive.items()}.get(column, column)
            if column and column not in names:
                return None, "%s measured %s, not %s" % (run_id, ", ".join(names) or "nothing", column)
            titles = {column, derive[column][1]} if column in derive else {column}
            images = [m for m in measures if m.get("kind") == "image" and (not column or m["key"] == column)]
            if images and (column or len(images) == len(measures)):   # a camera column: its last frame
                key = images[0]["key"]
                last = next((r for r in reversed(rec.rows) if r.get(key)), None)
                if last is None:
                    return None, "%s has no frame of %s yet" % (run_id, key)
                return self._look_array(rundata.frame(d, str(last[key])), "%s: the last frame of %s (point %d of "
                                        "%d)" % (head, key, rec.rows.index(last) + 1, len(rec.rows)))
            axes = [a for a in cols.get("axes") or [] if a.get("kind") != "repeat"]
            scalars = [m for m in measures if m.get("kind") not in ("trace", "image")]
            if len(axes) >= 2 and scalars:   # many rows of a 2-D scan read best as a map
                m = next((m for m in scalars if m["key"] == column), None if column else scalars[0])
                grid = pictures.grid_of(rec.rows, axes[0]["key"], axes[-1]["key"], m["key"]) if m else None
                if grid and len(grid[0]) > 8:
                    outs, ins, z = grid
                    args = (m["key"], outs, ins, z, axes[-1]["key"], axes[-1].get("unit", ""), axes[0]["key"],
                            axes[0].get("unit", ""), m.get("unit", ""))
                    others = [s["key"] for s in scalars if s is not m]
                    return pictures.map_png(*args), "%s. %s%s" % (head, pictures.map_caption(*args), (
                        " Also measured: %s (look_at with column)." % ", ".join(others)) if others else "")
            charts = [c for c in part.charts if not column or c.title.split(" (")[0] in titles]
            if not charts:
                return None, "%s has nothing to plot%s yet" % (run_id, " of " + column if column else "")
            return pictures.charts_png(charts), "%s.\n%s" % (head, pictures.charts_caption(charts))
        except (KeyError, ValueError, OSError, RuntimeError) as e:
            return None, "nothing to show: %s" % (e.args[0] if e.args else e)
        except ImportError:
            return None, "pictures need NumPy, which this Kelvin does not have"

    def _frame_at(self, d: Path, column: str, k: int) -> Tuple[str, str, int]:
        """The reference of a run's frame k (from 0) in its camera column (the first, without one): (ref, column,
        how many points it has). ValueError: no such frame."""
        rec = rundata.load(d)
        images = [m["key"] for m in self._columns(rec).get("measures") or []
                  if m.get("kind") == "image" and (not column or m["key"] == column)]
        if not images:
            raise ValueError("%s has no camera frames%s" % (d.name, " in " + column if column else ""))
        if not 0 <= k < len(rec.rows) or not rec.rows[k].get(images[0]):
            raise ValueError("%s has no frame %d of %s (its frames are 0 to %d)" % (
                d.name, k, images[0], len(rec.rows) - 1))
        return str(rec.rows[k][images[0]]), images[0], len(rec.rows)

    def _look_camera(self, key: str) -> Tuple[Optional[bytes], str]:
        key = self.lab.config.names.get(key, key)
        spec = self._spec(key)
        if spec is None:
            return None, "no reading %r (instrument.parameter)" % key
        if spec.type != "image":
            return None, "%s is not a camera frame; look_at shows frames, and runs as plots" % key
        instr, _, param = key.partition(".")
        with self._reading(instr) as why:   # a frame read now, beside whatever else Kelvin does
            if why is None:
                r = self.gate.get(instr, param)
        if why is not None:   # a run uses the camera: its frames are the run's
            live = self.live or {}
            mine = live.get("status") == "running" and key in [m.get("key") for m in live.get("measures") or []]
            return None, "%s not read now (%s)%s" % (key, why, "; look_at with run_id %s shows the run's last frame"
                                                     % live.get("run_id") if mine else "")
        if not r.ok:
            return None, r.message
        return self._look_file(Path(str(r.value)), "%s, read now" % key)

    def _look_file(self, path: Path, head: str = "") -> Tuple[Optional[bytes], str]:
        """A frame read outside a run: only Kelvin's own (its frames folder), never any file on the computer."""
        from .. import pictures
        p, folder = path.resolve(), frames.folder().resolve()
        if p.suffix.lower() != ".npy" or folder not in p.parents:
            return None, "look_at shows Kelvin's own frames: a run's (give run_id), or one read outside a run"
        if not p.is_file():
            return None, "no frame %s" % path
        return self._look_array(pictures.load_frame(p), head or p.name)

    @staticmethod
    def _look_array(frame: Any, head: str) -> Tuple[Optional[bytes], str]:
        from .. import pictures
        data, caption = pictures.frame_png(frame)
        return data, "%s. %s" % (head, caption)

    def events(self, n: int = 20, about: str = "") -> str:
        """The last n entries of the event log; about: only those that mention it (an instrument, a run, a word).
        Never what the viewer of this thread may not see of unshared work (seen_events)."""
        n = max(1, min(int(n), 200))
        restricted = _VIEWER.get() is not None
        if not about.strip():
            tail = tail_events(self.events_path, 5000 if restricted else n)
            seen = self.seen_events(tail)[-n:]
            lines = [event_line(e) for e in seen]
            left = len(tail) - (tail.index(seen[0]) if seen else 0) - len(seen)   # left out among them
            if left:
                lines.append("(%d entr%s of unshared work (another project's or chat's) not shown here)"
                             % (left, "y" if left == 1 else "ies"))
            return "\n".join(lines) or "no events yet"
        word = about.strip().lower()
        lines = [line for line in map(event_line, self.seen_events(tail_events(self.events_path, 5000)))
                 if word in line.lower()]
        return "\n".join(lines[-n:]) or "nothing about %r in the last 5000 events" % about.strip()

    def calculate(self, expression: Union[str, Sequence[str]]) -> str:
        """Numbers worked out exactly: arithmetic, functions and physical constants (expr.py), no columns. One
        expression, or several (a list, or one per line: the field report of 2026-11-15 sent a list, which was refused
        whole), each answered on its own line; one that fails says why on its line, and the others are still worked
        out."""
        given = [expression] if isinstance(expression, str) else list(expression or [])
        lines = [line.strip() for text in given for line in str(text).splitlines() if line.strip()]
        if not lines:
            return "nothing to calculate: give an expression, or a list of them"
        if len(lines) == 1:
            return self._calculated(lines[0])
        return "\n".join(self._calculated(line, named=True) for line in lines)

    @staticmethod
    def _calculated(expression: str, named: bool = False) -> str:
        """One expression worked out: "expression = value", or why not (named: after the expression, as one line of
        several)."""
        import numpy as np
        from .. import expr

        def no_column(key: str) -> Any:
            raise KeyError("%r is not a known constant (%s)" % (key, " ".join(expr.CONSTANTS)))
        try:
            with np.errstate(all="ignore"):
                value = np.asarray(expr.evaluate(expression, no_column, np), dtype=float)
        except (expr.ExprError, ArithmeticError, ValueError, TypeError) as e:
            return "%snot calculated: %s" % ("%s: " % expression if named else "", e)
        shown = ("%.10g" % value.item() if value.size == 1 else
                 "[%s%s]" % (", ".join("%.6g" % v for v in value.ravel()[:20]), ", …" if value.size > 20 else ""))
        return "%s = %s" % (expression, shown)

    # ------------------------------------------------------------------ provenance and measurement chains

    def run_provenance(self, run_id: str) -> str:
        """A run's plan as it ran, its conditions at the start and the end, its measurement chain, every approval it
        needed with who gave it, and the stops, trips and alarms while it ran (provenance.py). Files only. Never
        what the viewer of this thread may not see of unshared work (seen_events)."""
        from .. import provenance
        try:
            d = self._run_dir(run_id)
            events = self.seen_events(e for e in self.gate.log.events() if e.get("type") in provenance.RUN_EVENTS)
            return provenance.run_provenance(d, self.lab, events, [f["name"] for f in self.run_files(run_id)])
        except (KeyError, OSError, ValueError) as e:
            return "cannot read %s: %s" % (run_id, e.args[0] if e.args else e)

    def activity(self, since: str = "", until: str = "", who: str = "", kinds: str = "", limit: int = 60) -> str:
        """The lab record over a stretch of wall-clock time, each event with who did it: the lab's instrument log
        (everyone's, with who was signed in) where there is one, else this person's record."""
        from .. import provenance
        shared = Path(self.shared_log) if self.shared_log else None
        paths = [shared] if shared is not None and shared.exists() else [self.events_path]
        try:
            every = provenance.read_events(paths)
            seen = {id(e) for e in self.seen_events(every)}
            return provenance.activity(every, since, until, who, kinds, limit,
                                       hidden=(lambda e: id(e) not in seen) if len(seen) < len(every) else None)
        except ValueError as e:
            return "no activity read: %s" % e

    def _chain_device(self, device: str) -> Tuple[Optional[str], Optional[str]]:
        """(id, name) of a device named in a chat (in the mounted device's project), or of the mounted one; never one
        of another project's unshared work (may_see)."""
        m = self.mounted or {}
        if not device:
            return m.get("device"), m.get("device_name")
        wanted = device.strip().lower()
        for pid in dict.fromkeys([m.get("project"), self.attribution.get("project")] + list(self.project_ids())):
            if not self.may_see({"project": pid}):
                continue
            for d in self.project_info(pid).get("devices") or []:
                if wanted in (str(d.get("id") or "").lower(), str(d.get("name") or "").lower()):
                    return d.get("id"), d.get("name")
        return None, device.strip()

    def _unseen_devices(self) -> Tuple[set, set]:
        """The ids and names (in lower case) of the devices of the projects whose work the viewer of this thread may
        not see (none without one)."""
        ids, names = set(), set()
        if self.viewer is None:
            return ids, names
        cache: Dict[Any, Any] = {}
        for pid in self.project_ids():
            if pid and not self.may_see({"project": pid}, cache):
                for d in self._info(pid, cache).get("devices") or []:
                    ids.add(str(d.get("id") or ""))
                    names.add(str(d.get("name") or "").strip().lower())
        return ids - {""}, names - {""}

    def measurement_chain(self, device: str = "", chain: Any = None, by: str = "agent", remove: bool = False) -> str:
        """Read, record or remove a device's measurement chain (chain.py): device by name (default the mounted one;
        "setup" for the setup's own, which a device without one of its own uses). Recorded chains are stamped into
        every run of that device from then on. The mounted sample of another project's unshared work is that
        project's: its chain is kept and read from its own chats."""
        from ..chain import ChainError, Chains, lines, parse
        m = self.mounted or {}
        if not device.strip() and m and not self.may_see({"project": m.get("project")}):
            return ("the mounted sample is another project's unshared work: its measurement chain is kept and read in "
                    "that project's chats (\"setup\" names the setup's own)")
        store = Chains(self.data_dir)
        dev_id, dev_name = (None, None) if device.strip().lower() == "setup" else self._chain_device(device)
        whose = dev_name or "the setup"
        # every later run of the device carries it, and its analysis turns voltages into resistance with it: a record
        # that outlasts the chat, kept or forgotten by the AI after text that could steer it only as a person says
        if remove:
            found = store.get(dev_id, dev_name, fallback=False)
            if found is not None and self._record_ok("Forget the measurement chain of %s?" % whose,
                                                     lines(found["chain"])):
                return "declined: the person kept the measurement chain of %s" % whose
            gone = store.remove(dev_id, dev_name)
            if gone:
                self.gate.log.write("chain", by=by, device=dev_name, removed=True)
            return ("removed the measurement chain of %s" % whose) if gone else "%s has no chain of its own" % whose
        if chain not in (None, "", {}):
            try:
                kept = parse(chain, self._unit_of)
            except ChainError as e:
                return "not recorded: %s" % e
            unknown = [k for k in [kept.get("excitation", {}).get("source")] + list(kept.get("readings") or {})
                       if k and self._spec(k) is None]
            refused = self._record_ok("Keep this measurement chain for %s?" % whose, lines(kept))
            if refused:
                return refused
            store.put(kept, dev_id, dev_name, by)
            self.gate.log.write("chain", by=by, device=dev_name, chain=kept)
            away = self._not_mounted(dev_id, dev_name)
            return "\n".join(["recorded the measurement chain of %s; %s:" % (
                whose, "its runs carry it; " + away if away else "every run of it from now on carries it")]
                             + ["  " + line for line in lines(kept)]
                             + (["note: %s %s not in this lab now" % (", ".join(unknown), "is" if len(unknown) == 1
                                                                       else "are")] if unknown else []))
        found = store.get(dev_id, dev_name)
        if found is None:
            return ("no measurement chain for %s yet. Ask the person how it is wired (the excitation, whether its "
                    "amplitude is peak or rms, a series resistor, preamplifier gains) and record it" % whose)
        head = "measurement chain of %s%s (recorded by %s, %s):" % (
            whose, " (the setup's: it has none of its own)" if found["of"] == "setup" and dev_name else "",
            actor_text(found.get("by")), found.get("at") or "?")
        return "\n".join([head] + ["  " + line for line in lines(found["chain"])])

    def _not_mounted(self, dev_id: Optional[str], dev_name: Optional[str]) -> str:
        """Said of a device a person names that isn't the sample in the setup ("" when it is, or none is named): runs
        go under the mounted one, and what is kept for this one reaches its runs only once it is mounted (a chain
        recorded for B7, unmounted, and the next run had none)."""
        m = self.mounted or {}
        if not dev_name or (m.get("device") == dev_id if dev_id else   # as Chains finds a run's chain
                            dev_name.strip().lower() == str(m.get("device_name") or "").strip().lower()):
            return ""
        return ("%s is not mounted: runs go under it once it is (the Lab panel's Sample), or when a plan names it "
                "(device: %s)" % (dev_name, dev_name))

    def _stamp_chain(self, meta: Dict[str, Any]) -> None:
        """A run carries the measurement chain of its device (or the setup's) as it was when it ran."""
        try:
            from ..chain import Chains
            found = Chains(self.data_dir).get(meta.get("device"), meta.get("device_name"))
        except Exception:
            return
        if found:
            meta["chain"], meta["chain_of"] = found["chain"], found["of"]

    # ------------------------------------------------------------------ the lab's memory (labmemory.py)

    def _lab_memory(self) -> Any:
        """The memory of the lab Kelvin controls: in Kelvin's own folder, everyone's."""
        from ..labmemory import LabMemory, path_for
        return LabMemory(path_for(self.lab_memory_dir or self.data_dir))

    def latest_events(self) -> List[Dict[str, Any]]:
        """The record's latest PANEL_EVENTS events, for the Lab panel's poll: read on a thread of their own and waited
        for PANEL_FILE_S at most, then the ones read last (_Latest): a data folder that stalls never holds a poll."""
        return list(self._events_latest([]))

    @staticmethod
    def panel_events(events: List[Dict[str, Any]]) -> List[str]:
        """The Lab panel's Activity from the record's latest events: one line per decision, newest first
        (provenance.panel_lines)."""
        from .. import provenance
        return provenance.panel_lines(events, PANEL_LINES)

    def lab_memory_stamp(self) -> str:
        """Changes when the lab's memory does, or when Kelvin controls another lab: the Lab panel reloads it then."""
        return self._lab_memory().stamp()

    def lab_notes(self) -> List[Dict[str, Any]]:
        return self._lab_memory().notes()

    def named_in(self, text: str) -> List[str]:
        """The lab's instruments a text names (a plan's keys, a request's lines): pump in pump.power, as where() reads
        a request."""
        return [name for name in self.lab.instruments
                if re.search(r"(?<![\w.])%s(?![\w])" % re.escape(name), str(text or ""))]

    def _excitation_words(self, key: str, value: Any) -> str:
        """What this level of the measurement chain's excitation drives through the sample, for its card (gate's
        excitation_words): "lockin.amplitude 100 mV → 1 V" once said nothing of 100 nA rms through the device. "" when
        the chain on record (the mounted device's, or the setup's) names another excitation, or none; nor is a chain of
        unshared work read for a chat that may not see it."""
        from ..chain import Chains, _si, excitation_current
        from ..engine import canonical
        m = self.mounted or {}
        found = Chains(self.data_dir).get(m.get("device"), m.get("device_name"))
        if not found or found["of"] != "setup" and not self.may_see({"project": m.get("project")}):
            return ""
        exc = (found["chain"] or {}).get("excitation") or {}
        source = exc.get("source")
        if not source or canonical(self.lab, source) != key:
            return ""
        current = excitation_current(found["chain"], lambda k: value if k == source else None)
        if current is None:
            return ""
        return "through the measurement chain on record, that is %s rms through the sample (%s)" % (
            _si(current[0], "A"), current[1])

    def _chain_line(self) -> str:
        """The measurement chain of the mounted device (or the setup's), in one line, for every chat's brief."""
        try:
            from ..chain import Chains, lines
            m = self.mounted or {}
            found = Chains(self.data_dir).get(m.get("device"), m.get("device_name"))
        except Exception:
            return ""
        if not found or found["of"] != "setup" and not self.may_see({"project": m.get("project")}):
            return ""   # the chain of unshared work's sample is read in that work's chats only
        whose = "the setup's" if found["of"] == "setup" else "%s's" % (found.get("device_name") or "the device")
        text = "Measurement chain (%s, recorded by %s, %s): %s" % (whose, actor_text(found.get("by")),
                                                                  str(found.get("at") or "?")[:10],
                                                                  "; ".join(lines(found["chain"])))
        return text if len(text) <= 500 else text[:497] + "…"

    def lab_memory_brief(self, keep: str = "remember_shared") -> str:
        """The lab's memory as every chat (and every agent's instructions) has it: what to do with it, its notes
        within the brief's budget, the measurement chain on record, and how many notes shared_memory has besides.
        keep: how this client keeps a note ("": it keeps none). "" when the lab's memory is empty and no chain is on
        record."""
        from .. import labmemory as lm
        notes, chain = self.lab_notes(), self._chain_line()
        if not notes and not chain:
            return ""
        shown, left = lm.brief(notes, self.lab.instruments)
        out = [lm.head(keep)] + shown + ([chain] if chain else [])
        if left:
            out.append("%d more note%s: shared_memory looks them up, by instrument or by words." % (
                left, "" if left == 1 else "s"))
        return "\n".join(out)

    def shared_memory(self, query: str = "", instrument: str = "") -> str:
        """shared_memory: the lab's memory, each note with who wrote it and when: all of it, the notes on an instrument,
        or those that bear on the words; with the measurement chains on record."""
        from .. import labmemory as lm
        from ..chain import Chains, lines
        notes = self.lab_notes()
        lab = "this lab (%s)" % self.lab.config.name
        query, instrument = str(query or "").strip(), str(instrument or "").strip()
        if instrument:
            found = lm.for_instruments(notes, [instrument])
            missing = "" if any(i.lower() == instrument.lower() for i in self.lab.instruments) else \
                " (%s is not in %s now)" % (instrument, lab)
            head = "the lab's memory on %s%s: %d note%s" % (instrument, missing, len(found),
                                                             "" if len(found) == 1 else "s")
        elif query:
            found = lm.find(notes, query)
            head = "the lab's memory, notes that bear on %r: %d of %d" % (query, len(found), len(notes))
        else:
            found = lm.ordered(notes, self.lab.instruments)
            head = "the lab's memory, %s: %d note%s, shared by every chat and agent here" % (
                lab, len(found), "" if len(found) == 1 else "s")
        out = [head] + [lm.line(n) for n in found]
        if not notes:
            out.append("Nothing is kept yet. When a person says how the lab is wired, where a reference comes from, "
                       "what excites the sample, or a lesson learned, keep it.")
        if not instrument and not query:
            try:
                kept = Chains(self.data_dir).every()
            except Exception:
                kept = {}
            ids, names = self._unseen_devices()   # unshared work's samples: their chains are read in its chats
            kept = {k: v for k, v in kept.items() if k.split(":", 1)[-1] not in ids
                    and str(v.get("device_name") or "").strip().lower() not in names}
            if kept:
                out.append("Measurement chains on record (measurement_chain reads or records one):")
                for entry in kept.values():
                    whose = entry.get("device_name") or "the setup"
                    out.append("- %s (recorded by %s, %s): %s" % (whose, actor_text(entry.get("by")),
                                                                 str(entry.get("at") or "?")[:10],
                                                                 "; ".join(lines(entry["chain"]))))
        return "\n".join(out)

    def lab_note_request(self, kind: Any, text: Any, instruments: Any = None,
                         replaces: str = "") -> ApprovalRequest:
        """What a person sees when they are asked to let Kelvin keep a note (it read text that could steer it): the
        note, and the one it corrects. LabMemoryError or KeyError says what is wrong with it."""
        from .. import labmemory as lm
        kind, text, tied = lm.kind_of(kind), lm.text_of(text), lm.ties(instruments)
        items = ["%s%s: %s" % (kind, " [%s]" % ", ".join(tied) if tied else "", text)]
        if replaces:
            items.append("It corrects: %s" % self._lab_memory().get(str(replaces))["text"])
        return ApprovalRequest("Keep this in the lab's memory, which every chat and everyone here sees?", items)

    def keep_lab_note(self, kind: Any, text: Any, instruments: Any = None, replaces: str = "", by: str = "agent",
                      account: Optional[str] = None) -> Tuple[str, bool]:
        """Keep a note in the lab's memory, or correct one (replaces: its id), and say so in the lab's record. (text,
        failed)."""
        from .. import labmemory as lm
        try:
            note, what = self._lab_memory().add(kind, text, instruments, by=by, account=account,
                                                replaces=str(replaces) if replaces else None)
        except KeyError as e:
            return "not kept: %s" % (e.args[0] if e.args else e), True
        except (lm.LabMemoryError, OSError) as e:
            return "not kept: %s" % e, True
        if what != "known":
            self.gate.log.write("lab_memory", by=by, account=account, change="added" if what == "saved" else "changed",
                                note=note["id"], kind=note["kind"], text=note["text"],
                                instruments=note.get("instruments") or None)
        verb = {"saved": "kept in", "known": "already in", "updated": "corrected in"}[what]
        out = ["%s the lab's memory, which every chat and everyone here sees:" % verb, lm.line(note)]
        here = {i.lower() for i in self.lab.instruments}
        away = [i for i in note.get("instruments") or [] if i.lower() not in here]
        if away:
            out.append("note: %s %s not in this lab now" % (", ".join(away), "is" if len(away) == 1 else "are"))
        if note["kind"] == "excitation":
            out.append("The excitation's form (rms or peak), a series resistor and the preamplifiers' gains also go in "
                       "the measurement chain (measurement_chain), which every run of the device carries.")
        return "\n".join(out), False

    def remember_shared(self, kind: Any, text: Any, instruments: Any = None, replaces: str = "",
                         by: str = "agent", account: Optional[str] = None) -> str:
        """remember_shared (an agent over MCP): keep a note at once; or, when the agent read text in the last minutes
        that could be steering it into every chat (from the web, or the lab's own work: a script's output), once a
        person approves."""
        from ..labmemory import LabMemoryError
        try:
            request = self.lab_note_request(kind, text, instruments, replaces)
        except KeyError as e:
            return "not kept: %s" % (e.args[0] if e.args else e)
        except LabMemoryError as e:
            return "not kept: %s" % e
        outside = self.gate.outside_reason()
        if outside:
            request.items.append("Not kept by Kelvin itself: " + outside)
            if not self.gate.ask(request):   # declined, or nobody answered: the request's note says which
                return "not kept: " + (request.note or "the person declined")
        return self.keep_lab_note(kind, text, instruments, replaces, by, account)[0]

    def change_lab_note(self, note_id: str, by: str, account: Optional[str] = None, **fields: Any) -> Dict[str, Any]:
        """A person changes a note in the portal (kind, text, instruments): kept with what it said before, and said in
        the lab's record. KeyError, LabMemoryError."""
        note = self._lab_memory().change(note_id, by, account, **fields)
        self.gate.log.write("lab_memory", by=by, account=account, change="changed", note=note["id"],
                            kind=note["kind"], text=note["text"], instruments=note.get("instruments") or None)
        return note

    def remove_lab_note(self, note_id: str, by: str, account: Optional[str] = None) -> Dict[str, Any]:
        """A person deletes a note in the portal; the lab's record keeps what it said."""
        note = self._lab_memory().remove(note_id)
        self.gate.log.write("lab_memory", by=by, account=account, change="deleted", note=note["id"],
                            kind=note["kind"], text=note["text"], instruments=note.get("instruments") or None)
        return note

    def lab_notes_at_use(self, instruments: Iterable[str], always: bool = False) -> str:
        """The lab's notes on these instruments, for a tool's answer: always (describe_instrument), or the first time
        a chat uses one of them (set_value, send_raw, do_action, run_plan; for agents over MCP, the first time this
        server does), and again once a note's text changes. "" when there are none to show."""
        from .. import labmemory as lm
        names = [str(n) for n in dict.fromkeys(instruments) if n]
        if not names:
            return ""
        try:
            notes = lm.for_instruments(self.lab_notes(), names)
        except Exception:   # the memory never stands in the way of the instruments
            return ""
        if not always:
            told = self._lab_told.setdefault((self.attribution or {}).get("chat"), set())
            notes = [n for n in notes if (n["id"], n["text"]) not in told]
            told.update((n["id"], n["text"]) for n in notes[:lm.AT_USE])
        if not notes:
            return ""
        shown = notes[:lm.AT_USE]
        on = [name for name in names if lm.for_instruments(shown, [name])]   # only the instruments it has notes on
        out = ["", lm.AT_USE_HEAD + "%s:" % ", ".join(on)] + [lm.line(n) for n in shown]
        if len(notes) > lm.AT_USE:
            out.append("(%d more: shared_memory with the instrument)" % (len(notes) - lm.AT_USE))
        return "\n".join(out)

    def lab_lessons_for(self, request: ApprovalRequest) -> List[str]:
        """The lab's lessons on the instruments an approval card names, for the person who answers it."""
        from .. import labmemory as lm
        named = self.named_in(" ".join([request.title] + [str(i) for i in request.items]))
        if not named:
            return []
        try:
            found = lm.for_instruments(self.lab_notes(), named, kinds=("lesson",))
        except Exception:
            return []
        return ["%s (%s, %s)" % (n["text"], lm.who(n.get("by"), n.get("account")), str(n.get("at") or "")[:10])
                for n in found[:lm.ON_CARD]]

    # ------------------------------------------------------------------ for the approval page

    def _unavailable_view(self) -> List[Dict[str, Any]]:
        """The lab's instruments that could not be connected: why, in words, and the install that would fix it; and
        those its lab config names but Kelvin left out of it (a card it no longer has: homelab.set_aside_problems)."""
        from .. import envs
        rows = [{"name": n, "why": envs.for_people(why), "install": envs.needed(why)}
                for n, why in self.lab.unavailable.items()]
        return rows + [{"name": n, "why": why, "install": None}
                       for n, why in ((self.lab_info or {}).get("left_out") or {}).items() if n not in self.lab.instruments]

    def instruments(self) -> List[Dict[str, Any]]:
        """Each instrument for the lab panel: its readings, outputs (drives) and settings, and a state."""
        out = []
        status = dict(self._status)
        for name, inst in self.lab.instruments.items():
            card = inst.card
            if inst.unavailable:   # it could not be connected: why, and the install that would fix it
                from .. import envs
                out.append({"name": name, "model": card.model, "kind": card.kind, "address": inst.config.address,
                            "state": "unavailable",
                            "enabled": False, "why": envs.for_people(inst.unavailable),
                            "install": envs.needed(inst.unavailable), "active": 0, "headline": None, "readings": [],
                            "drives": [], "settings": []})
                continue
            if not inst.enabled:
                out.append({"name": name, "model": card.model, "kind": card.kind, "address": inst.config.address,
                            "state": "off", "enabled": False,
                            "active": 0, "headline": None, "readings": [], "drives": [], "settings": []})
                continue
            values = status.get(name, {})
            readings, drives, settings = [], [], []
            errors = away = 0
            for pname, value in values.items():
                spec = card.params.get(pname)
                if spec is None:   # read before the lab was loaded again with another card for it
                    continue
                bad = isinstance(value, str) and value.startswith("ERROR")
                errors += bad
                item = {"name": pname, "label": spec.title, "value": "no response" if bad else spec.show(value),
                        "error": bad}
                if spec.is_drive:
                    # by its place (gate.Place), as lab_status and the gate have it: a field set to 0 T still at 1.95 T
                    # showed here as safe, the magnet "safe", while the gate refused a warm-up (review of 0.3.61)
                    try:
                        off_safe = not bad and value is not None and \
                            place_in("%s.%s" % (name, pname), spec, values).away()
                    except (TypeError, ValueError):
                        off_safe = False
                    applied = True
                    if spec.applies_when:  # e.g. a voltage only reaches the sample while the output is on
                        switch, gspec = values.get(spec.applies_when), card.params[spec.applies_when]
                        applied = switch is not None and not isinstance(switch, str) and gspec.distance(switch) > 0
                        item["switch"] = gspec.title
                    item["away"] = off_safe and applied
                    item["armed"] = off_safe and not applied
                    item["safe"] = spec.show(spec.safe)
                    away += item["away"]
                    drives.append(item)
                elif spec.set_cmd is None:
                    readings.append(item)
                else:
                    settings.append(item)
            headline = card.headline if card.headline in values else (readings[0]["name"] if readings else None)
            readings.sort(key=lambda r: r["name"] != headline)
            out.append({"name": name, "model": card.model, "kind": card.kind, "address": inst.config.address,
                        "enabled": True,
                        "state": "error" if errors else "active" if away else "safe", "active": away,
                        "headline": headline, "readings": readings, "drives": drives, "settings": settings,
                        "in_use": self._status_held.get(name)})   # not read now (a run uses it): its latest values
        return out

    # ------------------------------------------------------------------ an instrument renamed (Lab panel)

    def _renamed_here(self, old: str, new: str) -> None:
        """An instrument renamed, as the lab switches to its new name (switch_lab renamed): what holds as soon as the
        lab is in use takes the new name before it holds again: the mounted sample's protection (its limits, gates
        and caps, which a rename must never lift) and this lab's kept watches (which _restore_watches would drop as
        naming nothing)."""
        from ..discovery import renamed_keys
        setup = self._setup_sample()
        if setup:   # the lab's own record: whoever signs in next, the protection holds under the new name
            moved = renamed_keys(setup, old, new)
            if moved != setup:
                user, self.user = self.user, setup.get("user")
                try:
                    self._keep_setup_sample({k: v for k, v in moved.items() if k != "user"})
                finally:
                    self.user = user
        if self.setup_other:
            self.setup_other = renamed_keys(self.setup_other, old, new)
        if self.mounted:
            moved = renamed_keys(self.mounted, old, new)
            if moved != self.mounted:
                self.mounted = moved
                try:
                    (self.data_dir / "mounted.json").write_text(json.dumps(self.mounted, indent=1), encoding="utf-8")
                except OSError:   # in force all the same; mounting it again writes it
                    pass
        labs = self._saved_watches()
        kept = labs.get(self.lab.config.name)
        if kept:
            moved = renamed_keys(kept, old, new)
            if moved != kept:
                labs[self.lab.config.name] = moved
                try:
                    _write_json(self.data_dir / self.WATCHES, {"labs": labs})
                except OSError:
                    pass

    def renamed_in_folder(self, folder: Any, old: str, new: str) -> bool:
        """Another person's data folder after a rename (the app gives each one): their mounted sample's protection,
        their watches for this lab, their waiting and saved sequences take the new name, so nothing they keep holds on
        a name the lab no longer has at their next sign-in. True when something there changed."""
        from ..discovery import renamed_keys, renamed_plan_text
        folder = Path(folder)
        if not folder.is_dir() or folder.resolve() == Path(self.data_dir).resolve():
            return False
        changed = False
        for name, part in (("mounted.json", None), (self.WATCHES, self.lab.config.name), ("queue.json", None)):
            path = folder / name
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if part is not None:   # watches are kept by lab: only this lab's
                labs = data.get("labs") if isinstance(data, dict) else None
                if not isinstance(labs, dict) or part not in labs:
                    continue
                moved = dict(data, labs=dict(labs, **{part: renamed_keys(labs[part], old, new)}))
            else:
                moved = renamed_keys(data, old, new)
            if moved != data:
                try:
                    _write_json(path, moved)
                    changed = True
                except OSError:
                    continue
        for path in sorted((folder / "queues").glob("*.yaml")):   # sequences saved to load again
            try:
                text = path.read_text(encoding="utf-8")
                if renamed_plan_text(text, old, new) != text:
                    path.write_text(renamed_plan_text(text, old, new), encoding="utf-8")
                    changed = True
            except OSError:
                continue
        return changed

    def instrument_renamed(self, old: str, new: str, by: str = "human") -> List[str]:
        """After a person renamed one of the lab's instruments (its lab config and the lab say new now), what Kelvin
        keeps of it follows, so every scan, block and note goes on with it: the scans in the library, the sequence's
        waiting items and its saved sequences, Home's blocks, the measurement chains, the time estimates, the lab's
        memory and its folder (its manual, calibration and certificates). Past runs keep the name they were measured
        with. The lab's experiments are code a person approved, never edited here: those that name it are said, to
        give a new version the new name. Lines saying what followed, for the person."""
        from .. import profiles
        from ..discovery import instrument_token, renamed_keys, renamed_plan_text
        from ..labmemory import path_for

        def change(text: str) -> str:
            return renamed_plan_text(text, old, new)
        followed: List[str] = []
        scans = self.library.retext(change)
        if scans:
            followed.append("%d scan%s" % (len(scans), "s" if len(scans) > 1 else ""))
        waiting = self.queue.retext(change)
        if waiting:
            followed.append("%d waiting in the sequence" % len(waiting))
        saved = 0
        for path in sorted((self.data_dir / "queues").glob("*.yaml")):   # sequences saved to load again
            try:
                text = path.read_text(encoding="utf-8")
                if change(text) != text:
                    path.write_text(change(text), encoding="utf-8")
                    saved += 1
            except OSError:
                continue
        if saved:
            followed.append("%d saved sequence%s" % (saved, "s" if saved > 1 else ""))
        memory_dir = getattr(self, "lab_memory_dir", None) or self.data_dir
        files = [(self.data_dir / "chains.json", "the measurement chains"), (memory_dir / "timing.json", ""),
                 (path_for(memory_dir), "the lab's memory")]
        board = getattr(self, "home_board", None)
        if board is not None:
            files.append((board.path, "Home's blocks"))
        for path, what in files:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            moved = renamed_keys(data, old, new)
            if isinstance(moved, dict) and isinstance(moved.get("notes"), list):   # a note tied to it by its name
                for note in moved["notes"]:
                    if isinstance(note, dict) and isinstance(note.get("instruments"), list):
                        note["instruments"] = [new if n == old else n for n in note["instruments"]]
            if moved != data:
                try:
                    _write_json(path, moved)
                except OSError:
                    continue
                if what:
                    followed.append(what)
        if self.home is not None:   # its folder: the manual, the calibration and certificates kept for it
            try:
                there, here = profiles.folder(self.home, old), profiles.folder(self.home, new)
                if there.is_dir() and not here.exists():
                    there.rename(here)
                    profile = here / "instrument.json"
                    data = json.loads(profile.read_text(encoding="utf-8")) if profile.exists() else None
                    if isinstance(data, dict):
                        data["name"] = new
                        _write_json(profile, data)
                    followed.append("its folder (manual, calibration)")
            except (KeyError, OSError, ValueError):
                pass
        lines = []
        if followed:
            lines.append("%s is %s now, in %s." % (old, new, ", ".join(followed)))
        else:
            lines.append("%s is %s now." % (old, new))
        token, bare = instrument_token(old), re.compile(r"""["']%s["']""" % re.escape(old))
        named = []
        for name in self.experiments.names():
            try:
                code = self.experiments.get(name).path.read_bytes().decode("utf-8")
            except (KeyError, OSError, UnicodeDecodeError):
                continue
            if token.search(code) or bare.search(code):
                named.append(name)
        if named:
            lines.append("The lab experiment%s %s still name%s %s: a new version with %s runs again." % (
                "s" if len(named) > 1 else "", ", ".join(named), "" if len(named) > 1 else "s", old, new))
        self.gate.log.write("instrument_renamed", by=by, instrument=new, was=old, followed=followed or None,
                            experiments=named or None)
        return lines

    def switch_instrument(self, name: str, on: bool, by: str) -> None:
        """A person switches an instrument on or off for this lab (Lab panel). Off: Kelvin sends it nothing at all
        (lab.py Lab.switch). Not while a plan or the queue runs: said at once (it waited out the whole run, then
        switched as the run ended, though its own check said no). Behind other work it waits BUSY_WAIT_S at most, then
        says what has the lab (LabBusy); it holds only this instrument, so the others stay readable meanwhile. Raises
        KeyError, RuntimeError, or AdapterError when switching on cannot connect. Off for one that isn't connected
        (still connecting, or set aside with why) waits for nothing, not even the lab: nothing of it is in use (an open
        that hung in a maker's driver held the lab, and this switch behind it, for good)."""
        lab = self.lab
        inst = lab.instruments.get(name)
        if not on and inst is not None and not inst.enabled:
            was = inst.unavailable
            if lab.set_off(name):
                if was is not None:   # (one off already: nothing to do, nor to log)
                    self.gate.log.write("instrument_switched", by=by, instrument=name, on=False, was=was)
                return
        if inst is None:
            raise KeyError("no instrument %r in %s" % (name, lab.config.name))
        refused = "A plan or the queue is running; stop it first, then switch %s %s." % (name, "on" if on else "off")
        if self.running_now():
            raise RuntimeError(refused)
        with self._person_work("switching %s %s" % (name, "on" if on else "off"), uses=[name]):
            if name not in self.lab.instruments:
                raise KeyError("no instrument %r in %s" % (name, self.lab.config.name))
            if self.running_now():   # started meanwhile, between items of the queue
                raise RuntimeError(refused)
            inst = self.lab.instruments[name]
            if inst.enabled == on and not inst.unavailable:
                return
            try:
                self.lab.switch(name, on)
            except Exception as e:   # on, not connected, and why: never taken for "switched off" afterwards
                self.gate.log.write("switch_on_failed" if on else "switch_off_failed", by=by, instrument=name,
                                    error=str(e).splitlines()[0][:300] if str(e) else type(e).__name__)
                self._refresh(CLOSING_WAIT_S, only=[name])
                raise
            self.gate.log.write("instrument_switched", by=by, instrument=name, on=on)
            if on:
                self._caps_if_waiting()
            self._refresh(CLOSING_WAIT_S, only=[name])

    def ask_to_switch_on(self, name: str, why: str) -> str:
        """Kelvin needs an instrument whose connection a person turned off (the Lab panel's switch): it asks them,
        and connects to it again if they say yes. Turning it off stays a person's: it says the instrument is not part
        of the experiment. Said as Kelvin's connection, never "switch on", which a field test read as an output."""
        from ..adapters import AdapterError

        def run() -> str:
            inst = self.lab.instruments.get(name)
            if inst is None:
                return "no instrument %r (have: %s)" % (name, ", ".join(self.lab.instruments))
            if inst.enabled:
                return "%s is connected to Kelvin" % name
            if inst.unavailable:
                return ("not asked: nobody disconnected %s from Kelvin; it could not be connected (%s). Fix that, "
                        "then reconnect_instrument" % (name, inst.unavailable))
            live = self.live or {}
            if live.get("status") == "running" or self.queue.state in ("running", "pausing"):
                return "not asked: a plan or the queue is running; ask when it has finished"
            request = ApprovalRequest("Connect Kelvin to %s again?" % name, [
                "Kelvin needs it: %s" % (why.strip() or "(no reason given)"),
                "You turned Kelvin's connection to it off in the Lab panel. Connected again, Kelvin reads it; its "
                "outputs stay as they are, and output changes still ask you as usual."])
            if not self.gate.ask(request):
                note = " (%s)" % request.note if request.note else ""
                return "declined: %s stays disconnected from Kelvin%s" % (name, note)
            try:
                self.switch_instrument(name, True, "human (approved Kelvin's request)")
            except (AdapterError, OSError, ValueError, RuntimeError) as e:
                return "%s could not be connected: %s" % (name, str(e).splitlines()[0] if str(e) else e)
            self.lab_changed("switched")
            return "Kelvin is connected to %s again (the person approved)" % name
        return self._do("asking to switch %s on" % name, run)

    # ------------------------------------------------------------------ instruments on this computer

    def _remember_scan(self, found: List[Any], looked: Any) -> None:
        from ..adapters import resource_name
        from ..survey import reason
        self.last_survey = dict(looked.as_dict(), reason=reason(found, looked), at=time.time())
        self.last_found = [f.address for f in found]
        self.found_info = {resource_name(f.address): dict(vars(f)) for f in found}

    def scan_found(self, progress: Optional[Callable[[str], None]] = None) -> List[Dict[str, Any]]:
        """Connected instruments as data, each with a suggested name. Raises AdapterError without VISA.
        What the scan looked through, and why it found what it did, goes to last_survey. Not while a plan or the queue
        runs (a scan asks every instrument on their buses who it is), said at once; behind other work it waits
        BUSY_WAIT_S at most (LabBusy). As it goes, what it asks now is Kelvin's busy line, and progress(what)'s."""
        from ..discovery import scan_survey
        in_lab = {ic.address: name for name, ic in self.lab.config.instruments.items()
                  if not ic.address.startswith("sim://")}
        if self.running_now():
            raise LabBusy("Kelvin is busy with %s; scan when it has finished, or stop it first." % self.held_by())
        asked = self.gate.stop_generation

        def asking(step: Callable[[str], None]) -> Callable[[str], None]:
            def said(what: str) -> None:   # one port that takes long (a port another program holds) shows which
                step(what)
                self.busy = "scanning for instruments: " + what
                if progress is not None:
                    progress(what)
            return said
        with self._person_work("scanning for instruments"):   # on a thread of its own (_aside)
            found, looked = self._aside("the scan", lambda step: scan_survey(
                self.lab.registry, in_lab=in_lab, network=self.scan_network, catalog=self.collection,
                progress=asking(step)), since=asked)
        self._moved(found)
        self._remember_scan(found, looked)
        taken = [n for n in self.lab.config.instruments if not self.lab.config.instruments[n].address.startswith("sim://")]
        out = []
        for f in found:   # one of the lab's that moved is no new instrument: no name offered for it
            name = f.suggest_name(taken) if f.card_id and not f.in_lab and not getattr(f, "moved_from", None) else None
            if name:
                taken.append(name)
            out.append(dict(vars(f), suggested=name))
        return out

    # ------------------------------------------------------------------ instrument folders and manuals

    def _real(self, instrument: str) -> Any:
        inst = self.lab.instruments.get(instrument)
        if inst is None:
            raise KeyError("no instrument %r (have: %s)" % (instrument, ", ".join(self.lab.instruments)))
        return inst

    def instrument_info(self, instrument: str) -> str:
        """An instrument's folder: who it is, how Kelvin talks to it, its settings at setup and its manual."""
        from .. import profiles
        try:
            inst = self._real(instrument)
        except KeyError as e:
            return e.args[0]
        if inst.simulated:
            return ("%s is simulated (%s): it has no folder or manual; describe_instrument lists its parameters"
                    % (instrument, inst.card.model))
        if self.home is None:
            return "instrument folders are not kept in this Kelvin"
        p = profiles.info(self.home, instrument)
        if not p.get("card"):
            return ("%s has no folder yet; Kelvin makes it when it connects (a person can press Set up again in Lab "
                    "setup)" % instrument)
        lines = ["%s: %s (%s), card %s" % (instrument, p.get("model"), p.get("kind"), p.get("card"))]
        parsed = p.get("parsed") or {}
        if p.get("identity"):
            lines.append("identity: %s%s" % (p["identity"], " (%s)" % ", ".join("%s %s" % kv for kv in parsed.items())
                                             if parsed else ""))
        conn = ", ".join("%s %r" % kv for kv in (p.get("connection") or {}).items())
        lines.append("address: %s%s%s" % (p.get("address"), "; connection: " + conn if conn else "",
                                          "; answered with " + p["answered_with"] if p.get("answered_with") else ""))
        lines.append("folder: %s" % p["folder"])
        cal = profiles.calibration_view(self.home, instrument)   # as a person recorded it (profiles.py)
        lines.append("calibration: %s%s" % (cal["state"]["words"], "; " + cal["state"]["serial"]
                                             if cal["state"].get("serial") else ""))
        m = p.get("manual") or {}
        if p.get("has_manual"):
            lines.append("manual: %s, %s pages%s; search it with search_manual" % (
                m.get("title") or p.get("card_manual") or "manual", m.get("pages", "?"),
                " (from %s)" % m["url"] if m.get("url") else " (put there by hand)"))
        else:
            lines.append("manual: none yet (%s). A person can fetch it in Lab setup or put the PDF in the folder as "
                         "manual.pdf" % (p.get("card_manual") or "the card names no manual"))
        st = profiles.settings_of(self.home, instrument)
        if st.get("settings"):
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.get("read_at") or 0))
            vals = ", ".join("%s = %s" % (k, profiles.shown_setting(v)) for k, v in st["settings"].items())
            lines.append("settings read at %s (get_value for the current value): %s" % (when, vals))
        return "\n".join(lines)

    def lab_config(self, instrument: str = "") -> str:
        """The lab config file Kelvin loaded (lab.yaml) as the lab wrote it, or one instrument's entry; and where the
        file now differs from what Kelvin uses."""
        from ..discovery import instrument_text
        path = Path(self.lab.config.source or ".")
        if path.suffix.lower() not in (".yaml", ".yml") or not path.is_file():
            return ("%s was not loaded from a lab config file; describe_instrument shows each instrument's limits and "
                    "where they come from" % self.lab.config.name)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            return "could not read the lab config %s: %s" % (path, e)
        if instrument:
            try:
                text = instrument_text(text, instrument)
            except KeyError:
                return "the lab config %s has no instrument %r (it has: %s)" % (
                    path, instrument, ", ".join(self.lab.config.instruments) or "none")
        cut = len(text) > MAX_CONFIG_CHARS
        lines = ["lab config %s%s, as written:" % (path, ", %s's entry" % instrument if instrument else ""),
                 "```yaml", text[:MAX_CONFIG_CHARS].rstrip(), "```"]
        if cut:
            lines.append("(the rest of the file is not shown: name an instrument for its whole entry)")
        lines += self._config_drift(path)
        lines.append("A parameter with no limits: here keeps its card's range (the instrument's own); limits: here only "
                     "narrow it. describe_instrument shows the limits in use and where each comes from.")
        return "\n".join(lines)

    def _config_drift(self, path: Path) -> List[str]:
        """Where the lab config file now differs from the one Kelvin loaded: its instruments and their limits."""
        try:
            now = load_lab_config(path, self.lab.registry)
        except ConfigError as e:
            return ["The file has errors now (%s), so Kelvin keeps using what it loaded before; a person fixes them in "
                    "Lab → Set up…" % "; ".join(e.errors[:3])]
        except Exception as e:
            return ["Kelvin can't read the file as a lab config now (%s), so it keeps using what it loaded before" % e]
        loaded, out = self.lab.config.instruments, []
        for name in sorted(set(loaded) | set(now.instruments)):
            was, new = loaded.get(name), now.instruments.get(name)
            if was is None:
                out.append("- %s is in the file but not in the lab Kelvin loaded" % name)
            elif new is None:
                out.append("- %s is in the lab Kelvin loaded but no longer in the file" % name)
            elif dict(was.limits) != dict(new.limits):
                out.append("- %s's limits: %s in the file, %s in use" % (name, _limits_text(new.limits),
                                                                        _limits_text(was.limits)))
        if out:
            out.insert(0, "The file differs from what Kelvin uses until the lab is loaded again (Save and connect, "
                          "in Lab → Set up…):")
        return out

    def search_manual(self, instrument: str, query: str, max_passages: int = 4) -> str:
        from .. import profiles
        try:
            inst = self._real(instrument)
        except KeyError as e:
            return e.args[0]
        if inst.simulated or self.home is None:
            return "%s is simulated: it has no manual; describe_instrument lists its parameters" % instrument
        try:
            hits = profiles.search_manual(self.home, instrument, query, max(1, min(int(max_passages), 8)))
        except FileNotFoundError:
            return ("no manual for %s yet: a person can fetch it in Lab setup, or put the maker's PDF in %s as "
                    "manual.pdf" % (instrument, profiles.folder(self.home, instrument)))
        except (ValueError, RuntimeError) as e:
            return str(e)
        except Exception as e:   # a damaged PDF (pypdf's own errors): said, never a bare tool error
            return ("the %s manual in %s can't be read (%s): a person puts a whole copy there as manual.pdf"
                    % (instrument, profiles.folder(self.home, instrument), profiles._first_line(e)))
        if not hits:
            return "nothing in the %s manual matches %r; try other words (the manual's own terms)" % (instrument, query)
        return "\n\n".join("[%s manual, p. %d]\n%s" % (instrument, h["page"], h["text"]) for h in hits)

    # ------------------------------------------------------------------ pulse sequences (spin experiments)

    def pulse_sequence(self, protocol: str, times: Dict[str, Any], generator: str = "", sequence: str = "") -> str:
        """The timing a pulse generator would play, checked: period, duty cycles, every edge and any problem.
        Missing times come from the generator's current settings (if named), else from pulses.DEFAULTS. sequence:
        a written sequence (its text, or the name it was saved under) in place of the protocol."""
        text, _ = self.pulse_view(protocol, times, generator, sequence)
        return text

    def pulse_view(self, protocol: str, times: Dict[str, Any], generator: str = "",
                   sequence: str = "") -> Tuple[str, Optional[bytes]]:
        """pulse_sequence's text, and the timing drawn (PNG; None when there is nothing to draw)."""
        current: Dict[str, Any] = {}
        inst = self.lab.instruments.get(generator) if generator else None
        if generator and inst is None:
            return "no instrument %r (have: %s)" % (generator, ", ".join(self.lab.instruments)), None
        why = None
        if inst is not None:
            with self._reading(generator) as why:   # beside whatever else Kelvin does; a run's generator isn't asked
                kept = self._kept(generator) if why else {}
                for k in ("t_pi", "tau", "t_laser", "t_gate", "t_wait"):
                    if k not in inst.card.params:
                        continue
                    if why:
                        if k in kept:
                            current[k] = kept[k][0]
                        continue
                    try:
                        current[k] = inst.read(k)
                    except Exception:
                        pass
        given = {k: v for k, v in (times or {}).items() if v is not None}
        written = str(sequence or "").strip()
        try:
            if written and ("\n" in written or ":" in written):   # its text: checked as written
                seq = pulses.parse(written).build(dict(current, **given), pulses.delays_of(inst))
            elif written:
                seq = pulses.program(written.lower()).build(dict(current, **given), pulses.delays_of(inst))
            else:
                seq = pulses.build(protocol, dict(current, **given), pulses.delays_of(inst) if inst else None)
        except pulses.SequenceError as e:
            return "the sequence is not right yet:\n" + "\n".join("- " + p for p in e.errors), None
        except (KeyError, ValueError, TypeError) as e:
            return str(e.args[0] if e.args else e), None
        problems = pulses.check(seq, pulses.limits_of(inst) if inst is not None else None)
        if inst is not None and written:
            wired = getattr(inst.backend, "wiring", None)
            unwired = sorted(ch for ch, spans in seq.channels.items() if spans and isinstance(wired, dict)
                             and ch not in wired)
            if unwired:
                problems.append("%s has no output wired to %s (its card's wiring vars)" % (generator,
                                                                                       ", ".join(unwired)))
        text = pulses.describe(seq) + ("\nproblems: " + "; ".join(problems) if problems else "\nchecks: ok") + (
            "\n%s's times are its latest Kelvin has, not read now: %s" % (generator, why) if why else "")
        try:
            picture = pulses.png(seq)
        except Exception:   # the words say it all; a picture is a convenience
            picture = None
        return text, picture

    def save_sequence(self, text: str, by: str = "agent") -> str:
        """Keep a written sequence in the lab's sequences folder, checked as written, so a generator plays it by name
        (its `sequence` setting). Drives nothing: playing it is the generator's running, which a person approves
        with the timing drawn on the card. A sequence a generator is playing now is not changed under it."""
        try:
            prog = pulses.parse(text)
        except pulses.SequenceError as e:
            return "not saved; the sequence is not right yet:\n" + "\n".join("- " + p for p in e.errors)
        for name, inst in self.lab.instruments.items():
            if not pulses.is_generator(inst) or "sequence" not in inst.card.params or prog.name not in pulses.LIBRARY:
                continue
            with self._reading(name) as why:   # a generator a run uses isn't asked: its latest values (unknown: playing)
                kept = self._kept(name) if why else {}
                try:
                    running = kept.get("running", (True,))[0] if why else inst.read("running")
                    current = kept.get("sequence", (prog.name,))[0] if why else inst.read("sequence")
                except Exception:
                    running, current = False, None
            if running and str(current).strip().lower() == prog.name:
                return ("not saved: %s is playing %s now%s; stop it first, or save this under another name"
                        % (name, prog.name, " (as far as Kelvin can tell: %s)" % why if why else ""))
        folder = self.data_dir / "sequences"
        replaced = (folder / (prog.name + ".yaml")).exists()
        try:
            pulses.save(folder, text)
        except (OSError, pulses.SequenceError) as e:
            return "not saved: %s" % e
        self.gate.log.write("sequence_saved", by=by, name=prog.name, channels=prog.channels, replaced=replaced)
        try:
            seq = prog.build({})
            at = "at the default times: " + pulses.summary(seq)
            problems = pulses.check(seq)
        except ValueError as e:
            at, problems = "at the default times it can't be built: %s" % e, []
        return ("saved %s%s (channels %s); a generator plays it with its sequence set to %s, and running on (a person "
                "approves that, with its timing drawn on the card)\n%s%s" % (
                    prog.name, ", replacing the one saved before" if replaced else "", ", ".join(prog.channels),
                    prog.name, at, "\nat those times: " + "; ".join(problems) if problems else ""))

    # ------------------------------------------------------------------ cards for new instruments

    def find_card(self, query: str = "") -> str:
        """The cards Kelvin has (its own, the instrument collection's, the lab's) for a maker and model, a kind, an
        identity reply or a driver address, and the instruments the collection knows that have no card yet, with
        their manuals, drivers, SDKs and examples (briefly): what to look up before writing a card. Only reads
        Kelvin's files."""
        from ..collection import manuals
        from ..discovery import find_cards
        from ..drivercode import listed
        from ..homelab import lab_registry
        registry = lab_registry(self.home, self.collection) if self.home is not None else self.lab.registry
        found = find_cards(query, registry, self.collection)
        origin = self._card_origin
        lines = []
        if found["cards"]:
            lines.append("Cards Kelvin has%s:" % (" for %r" % query if query else ""))
            lines += ["- %s: %s (%s; %s, %s)%s" % (c.id, c.model, c.kind, origin(c), c.status,
                                                    "; " + c.notes[0][:160] if c.notes and query else "")
                      for c in found["cards"]]
            lines.append("Use one as it is: add_instrument with card=<id> (try_card first on an instrument it may not "
                         "fit). Write a card only for an instrument none of these fits.")
        for e in found["entries"]:
            if not lines or not lines[-1].startswith("No card yet"):
                lines.append("No card yet, but the instrument collection knows:")
            links = manuals(e)
            lines.append("- %s: %s (%s)%s" % (e.get("id"), e.get("name") or e.get("model"), e.get("kind") or "?",
                                              "; manual " + links[0] if links else "; no public manual"))
            more = listed(e)
            if more["drivers"]:
                lines.append("  drivers and SDKs: " + "; ".join(more["drivers"]))
            if more["examples"]:
                lines.append("  examples: " + "; ".join(more["examples"]))
        if found["entries"]:
            lines.append("draft_card writes its card from the manual the collection links (or draft_card with "
                         "manual); without a manual that has a command reference, from an open driver's code (the "
                         "drivers listed, or draft_card with driver: a GitHub address or a dotted name). A driver or "
                         "SDK that calls the maker's library makes a library card (install_for_instrument, "
                         "library_api).")
        if not lines:
            lines.append("Kelvin has no card for %r%s; draft_card finds the maker's manual and writes one." % (
                query, "" if self.collection is not None and self.collection.index() else
                " (and the instrument collection is %s)" % ("switched off" if self.collection is None else
                                                             "not fetched yet")))
        return "\n".join(lines)

    def _card_origin(self, card: Any) -> str:
        """Whose a card is, in words: Kelvin's, the instrument collection's, this lab's, or this lab's version of
        Kelvin's card."""
        from ..homelab import builtin_ids
        mine = str(self.cards_dir).replace("\\", "/") if self.cards_dir is not None else None
        source = str(card.source).replace("\\", "/")
        if mine and source.startswith(mine):
            return "this lab's version of Kelvin's card" if card.id in builtin_ids() else "this lab's card"
        return "the instrument collection's" if "/collection/" in source else "Kelvin's"

    def card_text(self, ref: str) -> str:
        """A card's text (its YAML) as Kelvin has it, by its id (find_card) or by the name of an instrument in the lab
        that uses it: Kelvin's own, the instrument collection's or this lab's, saying whose it is. So this lab's version
        of a card is made from what the card is (save_card with version: true), changed only where it doesn't fit,
        never written again from memory. Only reads Kelvin's cards, never another file."""
        from ..homelab import builtin_ids, lab_registry
        ref = str(ref or "").strip()
        if not ref:
            return "name a card by its id (find_card lists them), or an instrument in the lab by its name"
        inst = self.lab.instruments.get(ref)
        try:
            card = inst.card if inst is not None else (
                lab_registry(self.home, self.collection) if self.home is not None else self.lab.registry).get(ref)
        except KeyError:
            return "Kelvin has no card %r (find_card lists the cards Kelvin has)" % ref
        try:
            text = Path(card.source).read_text(encoding="utf-8")
        except (OSError, TypeError, ValueError):   # made from text, not a file: as it was read
            text = yaml.safe_dump(card.data or {}, sort_keys=False, allow_unicode=True)
        head = "%s: %s (%s card, %s)%s" % (card.id, card.model, self._card_origin(card).replace(" card", ""),
                                            card.status, ", used by %s" % inst.name if inst is not None else "")
        after = ("\n\nThis lab's version of it: the text above, changed only where it doesn't fit this instrument "
                 "(from the lab's scripts, the maker's examples or its manual, never from memory), checked "
                 "(check_card, try_card), then save_card with version: true; until a person reviews it, every output "
                 "change on it asks them." if card.id in builtin_ids() else "")
        return head + "\n" + text.rstrip() + after

    def check_card(self, text: str) -> str:
        card, problems, warnings = carddraft.check(text)
        if card is None:
            return "not valid:\n" + "\n".join("- " + p for p in problems)
        drives = [p.name for p in card.params.values() if p.is_drive]
        lines = ["valid: %s (%s), %d parameters; drives: %s" % (card.id, card.model, len(card.params),
                                                              ", ".join(drives) or "none")]
        return "\n".join(lines + ["warning: " + w for w in warnings])

    def read_examples(self, path: str) -> str:
        """A maker's files, read for a card: never in Kelvin's own folder (the lab config, the settings, the accounts,
        the cards, everyone's chats), nor a file that may hold sign-ins, keys or tokens (carddraft.read_sources)."""
        try:
            return carddraft.read_sources(path, own=self._kelvins())
        except (OSError, ValueError) as e:
            return "not read: %s" % e

    def _kelvins(self) -> List[Path]:
        """Kelvin's own folders, which the tools that read a folder a person or the model names never reach: its
        folder (~/Kelvin: the lab config, the settings, the accounts, the cards, everyone's chats) and the data
        folder (everyone's runs and the lab's records), wherever it is."""
        return [f for f in (self.home, self.data_dir) if f is not None]

    def _unreadable(self, path: Any, importing: bool = False) -> Optional[str]:
        """Why Kelvin's AI may not read this file a chat or an agent named (None: it may): it is in Kelvin's own
        folders, may hold sign-ins, or is in a run of unshared work the viewer of this thread may not see, wherever
        that run is kept. importing (import_data): what a person put in the data folder's runs is theirs (_pasted),
        and what run_python saved in its own folder is the code's (_python_made), when this chat may see every run
        that code read."""
        from .. import folderfiles
        try:
            target = Path(str(path)).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            return None
        folder = folderfiles.mine(target, self._kelvins())
        made = self._python_made(target) if importing else None
        if made is not None:   # run_python's own output: as Kelvin recorded its call, from runs this chat may see
            if made.get("problem"):
                return made["problem"]
            if any(not self.may_see(self._run_marks(d)) for d in made["runs"].values()):
                return "run_python made %s from a run of unshared work this chat may not see" % path
        elif folder is not None and not (importing and self._pasted(target)):
            return ("%s is in Kelvin's own folder (%s), which holds the lab config, the settings, the accounts, the "
                    "instrument cards, and everyone's chats and runs: Kelvin's AI never reads there (describe_run and "
                    "get_run_data read runs)%s" % (path, folder, "; another program's data that a person put in the "
                                                                 "data folder's runs folder, outside Kelvin's runs, "
                                                                 "are imported from there" if importing else ""))
        if folderfiles.secret(target):
            return "%s may hold sign-ins, keys or tokens: Kelvin's AI never reads such files" % path
        run = folderfiles.run_of(target)
        if run is not None and not self.may_see(self._run_marks(run)):
            return "that is in a Kelvin run of unshared work this chat may not see"
        return None

    def _python_made(self, target: Path) -> Optional[Dict[str, Any]]:
        """What run_python saved, a file (resolved) in one of its folders (the data folder's python/<date-time>/), or
        such a folder: {folder, code: its code.py, code_sha256, runs: the runs the code read, {id: folder}}, as Kelvin's
        own record of that call has them (_python_record), never as the folder says: the code could write anything
        there, job.json and code.py too. {folder, problem} when that can't be vouched for: no record of the call, or a
        code.py that isn't the code that ran. None for anything else, and for what Kelvin itself wrote there (the
        code, its job and result, snapshots of runs still measured). The one door from run_python to import_data: the
        run made of it says it was computed, by which code from which runs, and is never taken for one Kelvin measured
        (_imported)."""
        from ..sandbox import INTERNAL
        if self.data_dir is None:
            return None
        try:
            root = (Path(self.data_dir) / "python").resolve()
            inner = target.relative_to(root).parts
        except (OSError, RuntimeError, ValueError):
            return None
        if not inner or (len(inner) > 1 and (inner[1] in INTERNAL or inner[1] in ("runs", ".matplotlib"))):
            return None
        folder = root / inner[0]
        record = self._python_record(folder)
        if record is None or not record.get("code_sha256"):
            return {"folder": folder, "problem": "Kelvin has no record of the run_python call that made %s (the code "
                                                 "it ran and the runs it read), so it can't say how it was made"
                                                 % target}
        try:
            now = hashlib.sha256((folder / "code.py").read_bytes()).hexdigest()
        except OSError:
            now = None
        if now != record["code_sha256"]:
            return {"folder": folder, "problem": "the code.py beside %s isn't the code that ran (it changed after Kelvin "
                                                 "wrote it), so Kelvin can't say how it was made" % target}
        runs: Dict[str, Path] = {}
        for rid in record.get("runs") or []:   # whose each is, from its own record (may_see judges it)
            # one gone since: whose it was can't be read, so it is kept apart (_run_marks)
            runs[str(rid)] = self.runs.find(str(rid)) or Path(self.data_dir) / "runs" / ".gone" / str(rid)
        return {"folder": folder, "code": folder / "code.py", "code_sha256": record["code_sha256"], "runs": runs}

    def _python_record(self, folder: Path) -> Optional[Dict[str, Any]]:
        """Kelvin's own record of the run_python call that made this folder (its run_python event: the runs it read,
        its code's SHA-256 as Kelvin wrote it before it ran), the latest; None when the record has none."""
        for event in reversed(self.gate.log.events()):
            if event.get("type") != "run_python" or not event.get("folder"):
                continue
            try:
                if Path(str(event["folder"])).resolve() == folder:
                    return event
            except (OSError, RuntimeError, ValueError):
                continue
        return None

    def _pasted(self, target: Path) -> bool:
        """Whether a file or folder (resolved) is one a person put in this person's data folder's runs, where a chat's
        runs go unless it has a folder of its own: another program's data, to import (issue #6). Never a Kelvin
        run's folder or anything in it (its record: describe_run and get_run_data read it, leaving out work the chat
        may not see), one of the lab's records (folderfiles.RECORDS), nor the rest of Kelvin's own folders (the
        settings, the accounts, everyone's chats, other people's folders), even should one be inside the runs."""
        from .. import folderfiles
        from ..eventlog import RUN_NAME
        try:
            runs = (self.data_dir / "runs").resolve()
        except (OSError, RuntimeError):
            return False
        if folderfiles.mine(target, [runs]) is None:
            return False
        if self.home is not None and folderfiles.mine(target, [self.home]) and not folderfiles.mine(runs, [self.home]):
            return False   # Kelvin's own folder inside the runs folder: never
        for p in [target, *target.parents]:
            if p == runs:
                break
            try:
                if RUN_NAME.match(p.name) or rundata.is_run(p):
                    return False
            except OSError:
                return False
        return target.name.lower() not in folderfiles.RECORDS

    def script_cards(self) -> Any:
        """Every card Kelvin can use here, to match the lab's scripts against: Kelvin's own and the lab's. Kept
        while the lab's cards folder stays as it was, as reading every card takes a second. Only read from."""
        from ..homelab import lab_registry
        if self.home is None:
            return self.lab.registry
        folder = Path(self.home) / "cards"
        try:
            files = sorted(folder.iterdir()) if folder.is_dir() else []
            stamp = tuple((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in files)
        except OSError:
            stamp = None
        if stamp is None or self._script_cards is None or self._script_cards[0] != stamp:
            self._script_cards = (stamp, lab_registry(self.home))
        return self._script_cards[1]

    def survey_scripts(self, path: str = "") -> str:
        """The lab's own scripts, read for how the lab works now (scripts.py): each instrument's address, settings,
        commands and the values used, the card that fits, and each script's outline. path: a folder or a script; ""
        for every one of the lab's scripts folders, read as one. Nothing in them is run."""
        from .. import scripts as lab_scripts
        from ..adapters import resource_name
        where: Any = str(path or "").strip() or self.scripts_folders()
        if not where:
            return Unread("not read: this lab has no scripts folders yet (a person adds them in Settings → "
                          "Instruments → Your lab's scripts): survey the folder the person names")
        try:
            found = lab_scripts.survey(where, self.script_cards(), own=self._kelvins())
        except (OSError, ValueError) as e:
            return Unread("not read: %s" % e)
        if not (found.scripts or found.others or found.skipped):   # nothing in it: Kelvin's words only
            return Unread(found.text())
        in_lab = {resource_name(ic.address): name for name, ic in self.lab.config.instruments.items()}
        here = ["%s (%s)" % (i.address, in_lab[resource_name(i.address)]) for i in found.instruments
                if i.address and resource_name(i.address) in in_lab]
        return found.text() + ("\n\nAlready in this lab: " + ", ".join(here) if here else "") + "\n\n" + SCRIPTS_NEXT

    def scripts_found(self, folder: Any) -> Dict[str, Any]:
        """The lab's scripts read for the Set up panel (folder: the one a person chose, or the lab's scripts folders, a
        list read as one): each instrument with its likely card, the limits from the values the scripts use, and who
        answers at its address now, asked as a scan asks (*IDN? only; a serial port isn't tried, as its framing takes
        long to find). An identity reply decides the card. Raises OSError for a folder that isn't there."""
        from .. import scripts as lab_scripts
        registry = self.script_cards()
        found = lab_scripts.survey(folder, registry)
        view = found.view()
        self._in_lab(view["instruments"], found.instruments)
        self._ask_found(view["instruments"], found.instruments, registry,
                        "asking the scripts' instruments who they are")
        self._name_found(view["instruments"])
        return view

    def _in_lab(self, items: List[Dict[str, Any]], instruments: List[Any]) -> None:
        """Set up's review of instruments a survey found (the lab's scripts, its LabVIEW): each one the lab has at
        its address marked in_lab, with its card here and the limits the values found give on it."""
        from .. import scripts as lab_scripts
        from ..labview import address_key
        in_lab = {address_key(ic.address): name for name, ic in self.lab.config.instruments.items()}
        for item, inst in zip(items, instruments):
            item["in_lab"] = in_lab.get(address_key(inst.address)) if inst.address else None
            item["idn"] = ""
            if item["in_lab"] in self.lab.instruments:
                card = self.lab.instruments[item["in_lab"]].card
                item["card"] = {"id": card.id, "model": card.model, "kind": card.kind, "sure": True,
                                "why": "in this lab as %s" % item["in_lab"],
                                "mapped": lab_scripts.mapping(card, inst.commands),
                                "limits": lab_scripts.limits(card, inst.commands)}

    def _ask_found(self, items: List[Dict[str, Any]], instruments: List[Any], registry: Any, busy: str) -> None:
        """Who answers at each address a survey found that the lab doesn't have yet, asked as a scan asks (*IDN?, and
        the likely card's own identity query): an identity reply decides the card. A serial port isn't asked (its
        framing takes long to find: Scan tries each card's), nor an NI-DAQmx device."""
        if self._take_lab() is not None:   # never waits out a run: said, and nothing is asked
            for item in items:
                if not item.get("in_lab"):
                    item["asked"] = "not asked: Kelvin is busy with %s" % self.held_by()
            return
        try:
            self.busy = busy
            try:
                self._aside("asking the instruments found", lambda step: self._ask_each(
                    items, instruments, registry, step), stall_s=30.0)
            except Exception as e:   # a Stop, or an address whose VISA call never came back: the rest not asked
                why = str(e).splitlines()[0][:200] if str(e) else type(e).__name__
                for item in items:
                    if not item.get("in_lab") and "asked" not in item and not item.get("idn"):
                        item["asked"] = "not asked: %s" % why
            finally:
                self.busy = None
        finally:
            self.lock.release()

    def _ask_each(self, items: List[Dict[str, Any]], instruments: List[Any], registry: Any,
                  step: Callable[[str], None]) -> None:
        """Each address a survey found asked who it is (_ask_found), step(words) before each: on a thread of its
        own, so an address whose VISA call never comes back can't hold the lab (_aside)."""
        from .. import scripts as lab_scripts
        from ..adapters import is_serial, resource_name
        from ..discovery import identify
        for item, inst in zip(items, instruments):
            if not inst.address or item["in_lab"]:
                continue
            if inst.address.startswith("serial://") or is_serial(resource_name(inst.address)):
                item["asked"] = "not asked: a serial port (Scan tries each card's framing on it)"
                continue
            if inst.address.startswith("nidaq://"):
                item["asked"] = "not asked: an NI-DAQmx device (connecting it asks NI-DAQmx)"
                continue
            queries = ["*IDN?"]   # and the likely card's own identity query
            likely = registry.get(item["card"]["id"]) if item["card"] else None
            if likely is not None and likely.idn_query not in queries:
                queries.append(likely.idn_query)
            step("asking %s who it is" % inst.address)
            try:
                answer = identify(inst.address, registry, timeout_ms=800, queries=queries)
            except Exception as e:   # no VISA on this computer
                why = str(e).splitlines()[0][:160] if str(e) else type(e).__name__
                item["asked"] = "not asked: %s" % why
                continue
            item["idn"] = answer.idn
            if not answer.idn:
                item["asked"] = "no answer at its address now"
            if answer.card_id and (not item["card"] or item["card"]["id"] != answer.card_id):
                card = registry.get(answer.card_id)
                item["card"] = {"id": card.id, "model": card.model, "kind": card.kind, "sure": True,
                                "why": "it answered %s" % answer.idn[:60],
                                "mapped": lab_scripts.mapping(card, inst.commands),
                                "limits": lab_scripts.limits(card, inst.commands)}
            elif answer.card_id:
                item["card"]["why"] += "; it answered %s" % answer.idn[:60]
                item["card"]["sure"] = True

    def _name_found(self, items: List[Dict[str, Any]]) -> None:
        """A name for each instrument a survey found that the lab hasn't got: the survey's (as the lab names it in its
        scripts, or in NI MAX), else its kind's, never one the lab or another of them has."""
        from ..discovery import SHORT_NAMES
        taken = [n for n, ic in self.lab.config.instruments.items() if not ic.address.startswith("sim://")]
        for item in items:
            if item["in_lab"]:
                continue
            kind = (item["card"] or {}).get("kind", "")
            base = item["name"] or SHORT_NAMES.get(kind, re.sub(r"[^a-z0-9]+", "", kind.lower()) or "instr")
            name, i = base, 2
            while name in taken:
                name, i = "%s%d" % (base, i), i + 1
            taken.append(name)
            item["name"] = name

    # ------------------------------------------------------------------ the lab's LabVIEW (labview.py, viscan.py)

    def _scan_instruments(self, items: List[Dict[str, Any]], registry: Any) -> Dict[str, Tuple[str, Any]]:
        """The instruments a translated scan names, by address (labview.address_key): the lab's by its names and
        cards; the others as Set up's review names them, with the card chosen there."""
        from ..labview import address_key
        out = {address_key(ic.address): (name, self.lab.instruments[name].card)
               for name, ic in self.lab.config.instruments.items() if name in self.lab.instruments}
        for item in items:
            card = (item.get("card") or {}).get("id")
            if item.get("address") and not item.get("in_lab") and card in registry and \
                    str(item.get("name") or "").isidentifier():
                out.setdefault(address_key(item["address"]), (item["name"], registry.get(card)))
        return out

    def survey_labview(self, path: str) -> str:
        """The lab's LabVIEW, read for how the lab works now (labview.py): NI MAX's names and addresses for its
        instruments, its projects and drivers, the card that fits each instrument, and each VI read translated into
        a scan (viscan.py). Nothing is run, LabVIEW isn't needed, and no instrument is asked. One folder at a time, on
        the thread kept for that (labview_reads), as Set up reads one: Underway while another is read."""
        return self.labview_reads.run(self._survey_labview, path)

    def _survey_labview(self, path: str) -> str:
        from .. import labview
        registry = self.script_cards()
        try:
            found = labview.survey(path, registry, own=self._kelvins())
        except (OSError, ValueError) as e:
            return Unread("not read: %s" % e)
        if not (found.projects or found.vis or found.drivers or found.libraries or found.instruments or
                found.skipped or found.max.get("files")):   # nothing in it, and no NI MAX here: Kelvin's words only
            return Unread(found.text())
        view = found.view()
        self._in_lab(view["instruments"], found.instruments)
        self._name_found(view["instruments"])
        scans = found.translations(self._scan_instruments(view["instruments"], registry))
        named = ["%s (%s, %s)" % (item["in_lab"] or item["name"], item["address"], "in the lab" if item["in_lab"] else
                                  (item["card"] or {}).get("id") or "no card")
                 for item in view["instruments"] if item["address"]]
        return found.text(scans) + ("\n\nThe scans name them: " + ", ".join(named) if named and scans else "") + \
            "\n\n" + LABVIEW_NEXT

    def labview_found(self, folder: str) -> Dict[str, Any]:
        """The lab's LabVIEW read for the Set up panel (a person chose the folder): its instruments as the script
        survey shows them (asked who they are as a scan asks), NI MAX, its projects, and each VI read translated into
        a scan with the instruments named as the review names them. Raises OSError for a folder that isn't there.
        The portal reads it on labview_reads, as it keeps the scans (labview_scans)."""
        from .. import labview
        registry = self.script_cards()
        found = labview.survey(folder, registry)
        view = found.view()
        self._in_lab(view["instruments"], found.instruments)
        self._ask_found(view["instruments"], found.instruments, registry, "asking LabVIEW's instruments who they are")
        view["instruments"] = labview.fold_drivers(view["instruments"])   # a driver's instrument, now it said who
        self._name_found(view["instruments"])
        scans = found.translations(self._scan_instruments(view["instruments"], registry))
        for item in view["vis"]:
            t = scans.get(item["path"])
            if t is not None:
                item["scan"] = {k: t[k] for k in ("name", "title", "text", "summary", "mapping", "gaps")}
        return view

    def labview_scans(self, folder: str, paths: List[str], chosen: List[Dict[str, Any]],
                      by: str = "human") -> Dict[str, Any]:
        """Measurement VIs a person chose in Set up, translated into scans (viscan.py) and kept in their library
        (scanlibrary.keep_scan): the lab's instruments by the lab's names, the others as the person named them in the
        review (chosen: [{address, name, card}]). Only the VIs of that folder are translated. {kept: [{vi, path, id,
        name, gaps}], not: [{vi, path, gaps}]}."""
        from .. import labview
        from ..viscan import on_target, translate
        registry = self.script_cards()
        found = labview.survey(folder, registry)
        items = [{"address": str(c.get("address") or "").strip(), "name": str(c.get("name") or "").strip(),
                  "card": {"id": str(c.get("card") or "")}, "in_lab": None}
                 for c in chosen or [] if isinstance(c, dict)]
        instruments = self._scan_instruments(items, registry)
        vis: Dict[str, Dict[str, Any]] = {}
        for s in found.vis:   # by the very path the survey gave each, as the review sent it back: a VI library's
            vis.setdefault(str(s["path"]), s)   # member named ../Main.vi never stands in for the folder's Main.vi
        kept: List[Dict[str, Any]] = []
        missed: List[Dict[str, Any]] = []
        for path in paths:
            s = vis.get(str(path))
            if s is None:
                missed.append({"vi": Path(str(path)).name, "path": str(path),
                               "gaps": ["not one of the VIs in %s" % folder]})
                continue
            target = found.target_of(s)
            t = on_target(s, target) if target else translate(s, instruments, found.aliases)
            if t["plan"] is None:
                missed.append({"vi": s["name"], "path": s["path"], "gaps": t["gaps"]})
                continue
            entry = self.library.keep_scan(t["text"], t["title"], t["summary"], s["name"], s["path"])
            self.gate.log.write("library", by=by, change="kept from LabVIEW", name=entry["name"], path=s["path"])
            kept.append({"vi": s["name"], "path": s["path"], "id": entry["id"], "name": entry["name"],
                         "gaps": t["gaps"]})
        return {"kept": kept, "not": missed}

    # ------------------------------------------------------------------ the lab's Special Measure (specialmeasure.py)

    def survey_specialmeasure(self, path: str) -> str:
        """The lab's Special Measure, read for how the lab works now: the rack its setup scripts build (each
        instrument's address, the card that fits, its channels' names, limits and ramp rates, a Function's formulas),
        the scans found and the runs. Nothing is run, MATLAB isn't needed, and no instrument is asked. One folder at a
        time, on the thread kept for reading the lab's programs."""
        return self.labview_reads.run(self._survey_specialmeasure, path)

    def _survey_specialmeasure(self, path: str) -> str:
        from .. import specialmeasure
        try:
            found = specialmeasure.survey(path, self.script_cards(), own=self._kelvins())
        except (OSError, ValueError) as e:
            return Unread("not read: %s" % e)
        if not (found.setups or found.scans or found.runs or found.drivers or found.skipped or found.unread):
            return Unread(found.text())   # nothing in it: Kelvin's words only
        if found.setup is not None:   # the rack add_instrument names instruments by and proposes limits from
            self.sm_read = (found, None)
        return found.text() + "\n\n" + SPECIALMEASURE_NEXT

    def specialmeasure_found(self, folder: str, setup: Optional[str] = None) -> Dict[str, Any]:
        """The lab's Special Measure read for the Set up panel (a person chose the folder): the chosen setup
        script's rack (the newest by default) in the script survey's review (asked who they are as a scan asks, named
        as the rack names them), each channel's parameter on the card each one has now, the limits and rates its
        channels give, the names it gives the lab, and each scan found translated with those names. Raises OSError
        for a folder that isn't there. The portal reads it on labview_reads."""
        from .. import specialmeasure
        registry = self.script_cards()
        found = specialmeasure.survey(folder, registry)   # a person chose it, as Set up reads a LabVIEW folder
        view = found.view(setup)
        view["kind"] = "specialmeasure"
        chosen = found.chosen(setup)
        if chosen is not None:   # the rack add_instrument names instruments by and proposes limits from
            self.sm_read = (found, chosen.path)
        rack = specialmeasure._hardware(chosen)
        self._in_lab(view["instruments"], [ri.inst for ri in rack])
        self._ask_found(view["instruments"], [ri.inst for ri in rack], registry,
                        "asking the rack's instruments who they are")
        self._name_found(view["instruments"])
        for item, ri in zip(view["instruments"], rack):
            self._sm_channels(item, ri, registry)
        keys, functions = self._sm_keys(view["instruments"], chosen)
        for s, x in zip(found.scans, view["scans"]):
            t = self._sm_translated(s["scan"], keys, s["name"], functions)
            x.update({k: t[k] for k in ("title", "text", "summary", "gaps")}, index=s.get("index", 0))
        from ..labconfig import NOT_NAMES
        taken = set(self.lab.config.instruments) | {i["name"] for i in view["instruments"]} | NOT_NAMES
        loaded = self._sm_keys([i for i in view["instruments"] if i.get("used") or i.get("in_lab")], None)[0]
        view["names"] = {ch: k for ch, (k, *_) in loaded.items() if ch.isidentifier() and ch not in taken
                         and ch not in self.lab.config.names}   # the channels of the instruments the script loads
        return view

    def _sm_channels(self, item: Dict[str, Any], ri: Any, registry: Any) -> None:
        """A rack instrument's channels on the card it has in the review (the lab's, the one its identity reply
        named, or the rack's guess): each channel's parameter, and the limits and ramp rates the rack gives on what
        sets it (specialmeasure.on_card, as add_instrument proposes them)."""
        from .. import specialmeasure
        card_id = (item.get("card") or {}).get("id")
        card = registry.get(card_id) if card_id and card_id in registry else None
        if item.get("in_lab") in self.lab.instruments:
            card = self.lab.instruments[item["in_lab"]].card
        limits, rates = specialmeasure.on_card(ri, card)
        for view_ch, ch in zip(item["channels"], ri.channels):
            view_ch.update(param=ch.param, why=ch.why, set_param=ch.set_param, native=ch.native, how=ch.how)
        if item.get("card") is not None:
            item["card"]["limits"] = limits
            item["card"]["rates"] = rates

    RACK_SECONDS = 300.0   # a rack read from the lab's scripts folders is used again for this long

    def rack_at(self, address: str) -> Optional[Tuple[Any, str]]:
        """The lab's Special Measure rack's instrument at an address, and the rack in words: from the last Special
        Measure read (survey_specialmeasure, Set up's From Special Measure…, the setup chosen there), else from the
        lab's scripts folders, read here (never run) and again after RACK_SECONDS. None: no rack Kelvin knows has it.
        add_instrument names an instrument by it and proposes the rack's limits for it."""
        from .. import specialmeasure
        reads: List[Tuple[Any, Optional[str]]] = [self.sm_read] if self.sm_read is not None else []
        for folder in self.scripts_folders():
            kept = self._sm_racks.get(folder)
            if kept is None or time.monotonic() - kept[0] > self.RACK_SECONDS:
                try:   # no cards: only its instruments, channels and start-up commands are needed here
                    found = specialmeasure.survey(folder, None, own=self._kelvins(), scans=False)
                except (OSError, ValueError):
                    found = None
                kept = self._sm_racks[folder] = (time.monotonic(), found)
            if kept[1] is not None and kept[1].setup is not None:
                reads.append((kept[1], None))
        for found, path in reads:
            ri = specialmeasure.instrument_at(found, address, path)
            if ri is not None:
                return ri, "your Special Measure rack (%s in %s)" % (found.chosen(path).path, found.folder)
        return None

    @staticmethod
    def _sm_translated(scan: Any, keys: Dict[str, Tuple[Any, ...]], name: str, functions: Dict[str, Any]) -> \
            Dict[str, Any]:
        """specialmeasure.translate, one scan at a time: one Kelvin can't read is a scan with a gap, not a review
        that fails."""
        from .. import specialmeasure
        try:
            return specialmeasure.translate(scan, keys, name, functions)
        except Exception as e:
            return {"plan": None, "text": "", "title": str(name or "scan"), "summary": "", "gaps": [
                "Kelvin couldn't read this scan (%s)" % (str(e).splitlines()[0] if str(e) else type(e).__name__)]}

    @staticmethod
    def _sm_keys(items: List[Dict[str, Any]], setup: Any) -> Tuple[Dict[str, Tuple[Any, ...]], Dict[str, Any]]:
        """Each rack channel as a Kelvin key, by the names and channels the review gives its instruments; and the
        rack's function channels (specialmeasure.channel_map's forms)."""
        from .. import specialmeasure
        keys: Dict[str, Tuple[Any, ...]] = {}
        for item in items:
            name = item.get("in_lab") or item.get("name")
            for ch in item.get("channels") or []:
                if name and ch.get("param"):
                    native = bool(ch.get("native"))   # its card takes the channel's own unit: no conversion
                    keys[ch["name"]] = ("%s.%s" % (name, ch["param"]), 1.0 if native else
                                        float(ch.get("factor") or 1.0) * float(ch.get("scale") or 1.0),
                                        "%s.%s" % (name, ch["set_param"]) if ch.get("set_param") else None,
                                        0.0 if native else float(ch.get("offset") or 0.0))
        functions = specialmeasure.channel_map(setup, {})[1] if setup is not None else {}
        return keys, functions

    def specialmeasure_scans(self, folder: str, setup: Optional[str], scans: List[Dict[str, Any]],
                             chosen: List[Dict[str, Any]], by: str = "human") -> Dict[str, Any]:
        """Special Measure scans a person chose in Set up, translated (specialmeasure.translate) with the lab's
        instruments by the lab's names and the others as the person named them in the review (chosen: [{rack, name,
        card}]), and kept in their library (scanlibrary.keep_scan, source specialmeasure). {kept: [{scan, path, id,
        name, gaps}], not: [{scan, path, gaps}]}."""
        from .. import specialmeasure
        from ..importers import specialmeasure as smfiles
        registry = self.script_cards()
        found = specialmeasure.survey(folder, registry, scans=False)
        view = found.view(setup)
        s = found.chosen(setup)
        rack = specialmeasure._hardware(s)
        self._in_lab(view["instruments"], [ri.inst for ri in rack])
        named = {str(c.get("rack") or ""): c for c in chosen}
        for item, ri in zip(view["instruments"], rack):
            pick = named.get(ri.name)
            if not item.get("in_lab") and pick:
                item["name"] = str(pick.get("name") or "").strip()
                item["card"] = {"id": str(pick.get("card") or "")}
            elif not item.get("in_lab"):
                item["name"] = ""   # not chosen in the review: its channels name nothing
            self._sm_channels(item, ri, registry)
        keys, functions = self._sm_keys(view["instruments"], s)
        root = Path(folder).expanduser()
        kept: List[Dict[str, Any]] = []
        missed: List[Dict[str, Any]] = []
        for pick in scans:
            rel, k = str(pick.get("path") or ""), int(pick.get("index") or 0)
            path = (root / rel) if root.is_dir() else root
            if root.is_dir() and root.resolve() not in path.resolve().parents:
                missed.append({"scan": rel, "path": rel, "gaps": ["not a file in %s" % folder]})
                continue
            try:
                got = smfiles.scans_in(path) if not specialmeasure.RUN_FILE.match(path.name) else [smfiles.scan_of(path)]
                scan = got[k]
            except Exception as e:
                missed.append({"scan": path.name, "path": rel, "gaps": [str(e).splitlines()[0] if str(e) else
                                                                        type(e).__name__]})
                continue
            m = specialmeasure.RUN_FILE.match(path.name)
            t = self._sm_translated(scan, keys, (m.group(2) if m else "") or str(scan.get("name") or "")
                                    or path.stem, functions)
            if t["plan"] is None:
                missed.append({"scan": t["title"], "path": rel, "gaps": t["gaps"]})
                continue
            entry = self.library.keep_scan(t["text"], t["title"], t["summary"], path.name, rel,
                                           source="specialmeasure")
            self.gate.log.write("library", by=by, change="kept from Special Measure", name=entry["name"], path=rel)
            kept.append({"scan": t["title"], "path": rel, "id": entry["id"], "name": entry["name"], "gaps": t["gaps"]})
        return {"kept": kept, "not": missed}

    MAX_SM_IMPORT = 500   # Special Measure runs imported at a time

    def import_sm_runs(self, folder: str, runs: List[str], by: str = "human") -> Dict[str, Any]:
        """Special Measure's run files (NNN_name.mat) in these folders of the lab's Special Measure folder (as the
        survey lists them), each imported as a run of its own (importers/specialmeasure.py): its scan's name and run
        number, its comments, the time the file was written as the run's. One imported before (sm-imports.json, by
        its path, size and time) is left. At most MAX_SM_IMPORT at a time: {imported, left, failed, more}."""
        from .. import imports, specialmeasure
        from ..importers import specialmeasure as smfiles
        root = Path(folder).expanduser().resolve()
        if not root.is_dir():
            raise ValueError("%s is not a folder" % folder)
        index_path = self.data_dir / "sm-imports.json"
        try:
            done = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
        except (OSError, ValueError):
            done = {}
        files: List[Path] = []
        for rel in runs:
            here = (root / rel).resolve() if rel not in ("", ".") else root
            if here != root and root not in here.parents:
                raise ValueError("%s is not in %s" % (rel, folder))
            try:
                files += sorted(p for p in here.iterdir() if p.is_file() and specialmeasure.RUN_FILE.match(p.name))
            except OSError as e:
                raise ValueError("Kelvin could not look in %s: %s" % (here, e.strerror or e))
        out: Dict[str, Any] = {"imported": [], "left": 0, "failed": [], "more": 0}
        todo = []
        for p in files:
            try:
                st = p.stat()
            except OSError:
                continue
            stamp = "%d:%d" % (st.st_size, int(st.st_mtime))
            if done.get(str(p)) and done[str(p)].get("stamp") == stamp:
                out["left"] += 1
                continue
            todo.append((p, st.st_mtime, stamp))
        out["more"] = max(0, len(todo) - self.MAX_SM_IMPORT)
        for p, mtime, stamp in todo[:self.MAX_SM_IMPORT]:
            try:
                table, source = imports.read_kept(p, p.name, smfiles.read_run)
                m = specialmeasure.RUN_FILE.match(p.name)
                got = self._imported(imports.assemble([table]), [str(p)], (m.group(2) if m else "") or table.name, by,
                                     when=mtime, sources=[source],
                                     meta={"source": "specialmeasure", "sm_run": int(m.group(1)) if m else None})
            except Exception as e:
                out["failed"].append({"file": p.name, "why": str(e).splitlines()[0][:200] if str(e) else
                                      type(e).__name__})
                continue
            done[str(p)] = {"stamp": stamp, "run": got.get("run")}
            out["imported"].append({"file": p.name, "run": got.get("run")})
        try:
            tmp = index_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(done, indent=1), encoding="utf-8")
            tmp.replace(index_path)
        except OSError:
            pass   # the next import may take one of them again: never a run lost
        self.gate.log.write("sm_import", by=by, folder=str(root), imported=len(out["imported"]),
                            failed=len(out["failed"]), left=out["left"])
        return out

    # ------------------------------------------------------------------ the lab's experiments, from its VIs

    def _person(self) -> str:
        return self.user or "a person"

    def _kept_version(self, path: Any) -> Any:
        """The version of one of the lab's experiments a script name or path is: a kept experiment's name (its
        latest version), or the path of a version's file (that version: a run of it, run again); None: neither."""
        text = str(path or "")
        if not text:
            return None
        if not any(c in text for c in "./\\") and self.experiments.has(text):
            return self.experiments.get(text)
        return self.experiments.find(text)

    # who approves a run of one of the lab's experiments, said once (check_script, the docs), never on each card: every
    # kept experiment's run card ended with it, as every script's card did with its own (F095)
    KEPT_CLOSING = ("One of the lab's experiments: in auto mode an approved version is rehearsed on the simulated lab "
                    "first and runs without asking when the rehearsal is clean and every drive is low-risk; a new "
                    "version asks a person once")

    def _kept_card(self, kept: Any, prep: Any, request: Any) -> None:
        """A kept version's run card: its title, and which version (and what changed in a new one); what is alike on
        each such card is check_script's to say (KEPT_CLOSING)."""
        request.title = "Run %s, version %d%s?" % (kept.name, kept.number, " (%s)" % prep.action if prep.action else "")
        request.items[1:1] = self._kept_lines(kept)

    def _kept_lines(self, kept: Any) -> List[str]:
        if not kept.intact:
            return ["version %d of the lab's experiment %s changed after it was written: it won't run; save it as a "
                    "new version" % (kept.number, kept.name)]
        if kept.approved:
            return ["version %d of the lab's experiment %s, approved by %s (%s)" % (
                kept.number, kept.name, kept.approved_by, kept.approved_at)]
        lines = ["version %d of the lab's experiment %s is new%s: your yes to this run approves it" % (
            kept.number, kept.name, ", edited from version %d" % kept.edited_from if kept.edited_from else "")]
        if kept.note:
            lines.append("its note: %s" % kept.note)
        if kept.edited_from:
            try:
                diff = self.experiments.diff(kept.name, kept.edited_from, kept.number).splitlines()[2:]
            except (KeyError, OSError):   # the version it was edited from is gone: its code is all there is to read
                return lines + ["what changed: version %d's file can't be read, so read this version whole "
                                "(experiments)" % kept.edited_from]
            shown = [d for d in diff if d[:1] in "+-@"][:40]
            lines += ["what changed:"] + ["  " + d for d in shown]
            if len(shown) < len([d for d in diff if d[:1] in "+-@"]):
                lines.append("  … (experiments shows the whole change)")
        return lines

    def _auto_experiment(self, prep: Any, grants: Dict[str, Any],
                         since: Optional[int] = None) -> Tuple[bool, List[str]]:
        """Does auto mode cover a run of an approved version of one of the lab's experiments? As a plan: it is
        rehearsed on a simulated copy of the lab first (the caller holds the lab), and every drive it sets is low-risk
        (gate.auto_plan). Never when it loads a maker's library, opens what isn't in the lab, or runs a card's action
        that drives the sample, nor after a person's Stop since the run was asked for (since: the gate's stops then),
        which ends its rehearsal and is never a clean one. (covered, why)."""
        from .. import scriptrun
        why = self._past_approval(prep)
        if why:
            return False, why
        try:
            r = scriptrun.rehearse(self.lab, prep, envelope=self.gate.envelope, twin=self.lab.make_twin(),
                                   real=self.gate, since=since)
        except scriptrun.ScriptError as e:
            return False, ["it can't be rehearsed: %s" % e]
        if r.ended == "stopped by a person":
            return False, [r.message]
        ok, reasons = self.gate.auto_plan(grants, r)
        if not ok:
            return False, reasons + ["its rehearsal: %s" % p for p in r.problems[:2]]
        return True, reasons + [r.message]

    @staticmethod
    def _past_approval(prep: Any) -> List[str]:
        """What keeps a run of an approved version of one of the lab's experiments from going without a person (auto
        mode's, the queue's approval), in words: a maker's library, what isn't in the lab, a card's action that drives
        the sample. [] for none."""
        found = prep.found
        return (["it loads %s, a maker's library" % ", ".join(found.libraries)] if found.libraries else []) + \
            (["it opens %s, which isn't in the lab" % ", ".join(found.unknown)] if found.unknown else []) + \
            (["it does %s, which drives the sample" % ", ".join(found.actions)] if found.actions else [])

    def _covered_item(self, item: Item, why: Optional[List[str]] = None) -> Optional[Tuple[Any, Any]]:
        """A queued script item the queue's approval covers, as it covers a scan: an approved version of one of the
        lab's experiments that runs nothing past the gate (prepared, and that version). None for anything else,
        which asks a person as it starts. Prepared with the item's drives, as _queue_script prepares it to run: the
        queue's card asks for the ranges its run is granted (an item's drives wider than the read of its code once ran
        8 V on a card that said 0 … 1 V). why: gets, for one of the lab's experiments it doesn't cover, the reason in
        words, which the queue's card says (an approved version doing an action once read "is new")."""
        from .. import scriptrun
        if item.kind != "script":
            return None
        kept = None
        try:
            spec = load_script_item(item.text)
            kept = self._kept_version(spec.path)
            if kept is None:
                return None
            if not kept.approved:
                if why is not None:
                    why.append("version %d of the lab's experiment %s is new, and a person approves a new version "
                               "once" % (kept.number, kept.name))
                return None
            prep = self._prepare_script(spec.path, spec.params, spec.args, spec.drives, python=spec.python,
                                        action=spec.action)
        except (scriptrun.ScriptError, PlanError, KeyError, OSError, ValueError) as e:
            if kept is not None and why is not None:
                why.append("the lab's experiment %s, version %d: %s" % (kept.name, kept.number,
                                                                        e.args[0] if e.args else e))
            return None
        past = self._past_approval(prep)
        if past:
            if why is not None:
                why.append("the lab's experiment %s, version %d, approved, but %s" % (kept.name, kept.number,
                                                                                    "; ".join(past)))
            return None
        return prep, kept

    def _vi_twin(self) -> Callable[[], Any]:
        """A simulated copy of the lab for each rehearsal of a translation, made as a plan's dry run makes one: its
        instruments read with the lab held."""
        def twin_of() -> Any:
            made: Dict[str, Any] = {}

            def copy() -> str:
                made["twin"] = self.lab.make_twin()
                return ""
            said = self._do("copying the lab to rehearse a translation", copy)
            if "twin" not in made:
                raise RuntimeError("the lab couldn't be copied to rehearse it: %s" % said)
            return made["twin"]
        return twin_of

    def _vi_prepare(self) -> Callable[[Path, str], Any]:
        from .. import scriptrun
        return lambda path, action: scriptrun.as_kept(scriptrun.prepare(   # a translation: a kept experiment's to be
            self.lab, str(path), [str(Path(path).parent)], python=self.scripts_python() or "", action=action))

    def _describe(self, path: Path) -> Dict[str, Any]:
        """A VI's full description, read whole in Kelvin's LabVIEW reader process; ValueError when its diagram
        couldn't be read."""
        from .. import labview
        desc = labview.describe_vi(Path(path), folder=Path(path).parent, own=self._kelvins())
        if desc.get("read") != "full":
            raise ValueError("Kelvin couldn't read %s's diagram (%s)" % (
                Path(path).name, "; ".join(desc.get("unread") or []) or desc.get("read")))
        return desc

    def _vi_scan(self, path: Path) -> str:
        """The plan Kelvin's scan reading of the VI gives (viscan, as Set up's From your LabVIEW...), when it gives
        one: what a translation's commands are compared with; "" when it gives none."""
        from .. import labview
        from ..viscan import on_target, translate
        try:
            registry = self.script_cards()
            found = labview.survey(str(Path(path).parent), registry, own=self._kelvins())
            target_path = Path(path).resolve()
            s = next((v for v in found.vis if Path(str(v["path"])).resolve() == target_path), None)
            if s is None:
                return ""
            target = found.target_of(s)
            t = on_target(s, target) if target else translate(s, self._scan_instruments([], registry), found.aliases)
            return t["text"] if t.get("plan") is not None else ""
        except Exception:   # no scan to compare with: the other checks stand
            return ""

    @staticmethod
    def _vi_file(path: Any) -> Path:
        """The VI a person or the AI gave by its path (as Windows' Copy as path gives it, quoted, too): ValueError, in
        words, when it is no VI file there."""
        raw = str(path or "").strip().strip('"').strip()
        if not raw:
            raise ValueError("give the VI's path")
        vi = Path(raw).expanduser()
        if not vi.is_absolute():
            raise ValueError("give the VI's full path, such as C:\\Lab\\VIs\\IV scan.vi")
        if not vi.is_file():
            raise ValueError("%s %s" % (vi, "is a folder: choose a VI in it" if vi.is_dir() else "does not exist"))
        if vi.suffix.lower() != ".vi":
            raise ValueError("%s isn't a LabVIEW VI (.vi): Kelvin translates VIs into experiments" % vi.name)
        return vi

    @staticmethod
    def translating(path: Any) -> str:
        """What the LabVIEW thread is busy with while a VI is translated, said to whoever asks for more meanwhile."""
        name = Path(str(path or "").strip().strip('"').strip()).name or "a VI"
        return "Kelvin is translating %s already (it takes a few minutes): try again once that is done." % name

    @staticmethod
    def _name_for(desc: Dict[str, Any]) -> str:
        """The name a translation is offered to be kept under: the VI's, its words apart (GateSweepScan2400.vi:
        gate-sweep-scan2400)."""
        stem = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", Path(str(desc.get("name") or "experiment")).stem).lower()
        name = re.sub(r"[^a-z0-9_-]+", "-", stem).strip("-_")[:64]
        return name or "experiment"

    def _cards(self) -> List[Any]:
        return list({inst.card.id: inst.card for inst in self.lab.instruments.values()}.values())

    def _draft_words(self, draft: str, source: str, report: Any, notes: Dict[str, Any], name: str) -> str:
        lines = ["draft %s: %s" % (draft, "nothing blocks keeping it" if report.ok_to_keep else
                                   "it can't be kept as it is")]
        lines.append(report.text())
        left = [x for x in notes.get("not_translated") or [] if isinstance(x, dict)]
        if left:
            lines.append("Not translated, as the translation says: " + "; ".join(
                "%s %s (%s)" % (x.get("id", "?"), x.get("what", ""), x.get("why", "")) for x in left[:20]))
        if report.ok_to_keep:
            lines.append('Next: keep_experiment(draft="%s", name="%s") asks a person to keep it in the lab\'s '
                         'experiments.' % (draft, name))
        else:
            lines.append("A corrected experiment goes through save_experiment, which checks it again.")
        lines.append("The experiment:\n```python\n%s```" % source)
        return "\n".join(lines)

    def describe_vi(self, path: str) -> str:
        """A VI's full description as text (videsc.render_text), read in Kelvin's LabVIEW reader process: what a
        translation into an experiment is written from. Nothing is run."""
        from .. import labview, videsc
        try:
            desc = labview.describe_vi(Path(path), folder=Path(path).parent, own=self._kelvins())
        except (ValueError, OSError) as e:
            return "not described: %s" % e
        text = videsc.render_text(desc)
        if desc.get("read") != "full":
            text = "only partly read (%s): %s\n\n%s" % (desc.get("read"), "; ".join(desc.get("unread") or []), text)
        return text

    NO_VI_MODEL = ("This Kelvin has no model of its own to translate with: read the VI with describe_vi, write the "
                   "experiment yourself as Kelvin's rules for a translation say (every line tagged # VI: <node>, "
                   "instruments only through kelvin.lab), and save_experiment checks it the same way and saves it as a "
                   "draft that a person keeps with keep_experiment.")

    def translate_vi(self, path: str, name: str = "") -> str:
        """A VI translated into a Kelvin experiment by the Kelvin app's model (vitranslate), checked and rehearsed on
        simulated copies of the lab until nothing blocks it (vicheck), and kept as a draft a person keeps with
        keep_experiment. The VI goes only to a model the asking chat's project's rules allow."""
        if self.vi_model is None:
            return self.NO_VI_MODEL
        whose = dict(self.attribution or {})   # this thread's: the asking chat's project rules choose the model

        def translate() -> Dict[str, Any]:
            with self.attributed(whose):
                return self.translate_vi_data(path, name)
        try:   # on the LabVIEW thread, as the portal's: one translation (or folder read) at a time
            return self.labview_reads.run(translate, doing=self.translating(path))["text"]
        except (ValueError, Underway) as e:
            return "not translated: %s" % e

    def translate_vi_data(self, path: str, name: str = "") -> Dict[str, Any]:
        """translate_vi for the portal: the draft (draft_data) with the tool's words ("text"). ValueError, in words:
        why it wasn't translated."""
        import logging
        import shutil
        import tempfile
        from .. import vicheck, vimap, vitranslate
        if self.vi_model is None:
            raise ValueError(self.NO_VI_MODEL)
        vi = self._vi_file(path)   # before any model is chosen: a mistyped path is said first
        attribution = dict(self.attribution or {})
        ask = self.vi_model("translate", attribution)   # ValueError: the rules don't allow it, said before any VI text
        try:
            review_ask = self.vi_model("review", attribution)
        except ValueError:
            review_ask = None   # the second opinion's model isn't allowed here: the translation goes without it
        try:
            desc = self._describe(vi)
        except OSError as e:
            raise ValueError(str(e))
        table = vimap.load(self.labview_map)
        folder = Path(tempfile.mkdtemp(prefix="kelvin-translate-"))
        try:
            t = vitranslate.translate(desc, self.lab, ask, table, folder, self._vi_twin(), plan_text=self._vi_scan(vi),
                                      review_ask=review_ask, real=self.gate, prepare=self._vi_prepare())
        except ValueError:
            raise
        except Exception as e:   # the model's service failed, or Kelvin did: the log keeps the traceback
            logging.getLogger("kelvin").exception("translating %s", vi)
            raise ValueError("%s: %s" % (type(e).__name__, e))
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        name = name or self._name_for(desc)
        translation = {"vi": t.vi, "model": t.model, "rounds": t.rounds, "notes": t.notes, "mappings": t.mappings,
                       "report": t.report.to_json(), "lines": vicheck.tags(t.source), "name": name,
                       "notes_by": "the model (%s)" % t.model}
        draft = self.experiments.draft(t.source, translation, by="Kelvin's AI (%s)" % t.model)
        self.gate.log.write("experiment", by=self.gate._who(), change="translated", vi=str(vi), draft=draft,
                            model=t.model)
        words = "translated %s with %s in %d round%s.\n%s" % (
            vi.name, t.model, t.rounds, "" if t.rounds == 1 else "s", self._draft_words(draft, t.source, t.report,
                                                                                     t.notes, name))
        if table.notes:   # the lab's map has entries that can't be used: said, so someone fixes them
            words += "\nThe lab's LabVIEW map: " + "; ".join(table.notes)
        return dict(self.draft_data(draft), rounds=t.rounds, model=t.model, text=words)

    def save_experiment(self, name: str, source: str, note: str = "", notes: Optional[Dict[str, Any]] = None,
                        vi: str = "") -> str:
        """An experiment written or changed by the AI (or a person), checked as a translation is: a new version of a
        kept experiment, edited from its latest (not approved until a person approves its first run), or, for a new
        name, a draft a person keeps (vi: the VI it translates, to check it against)."""
        import shutil
        import tempfile
        from dataclasses import asdict
        from .. import expstore, vicheck, vimap
        if not isinstance(name, str) or not expstore.NAME.match(name):
            return ("not saved: %r isn't a name Kelvin can keep an experiment under: lowercase letters, digits, - and "
                    "_, up to 64" % (name,))
        kept = self.experiments.has(name)
        old: Dict[str, Any] = {}
        latest = None
        if kept:
            latest = self.experiments.get(name)
            old = latest.translation()
            vi_path = vi or str((old.get("vi") or {}).get("path") or "")
            notes = notes if notes is not None else dict(old.get("notes") or {})
        elif not vi:
            return "not saved: a new experiment is checked against the VI it translates: give vi, the VI's path"
        else:
            vi_path, notes = vi, dict(notes or {})
        desc: Dict[str, Any] = {}
        if vi_path:
            try:
                desc = self._describe(Path(vi_path))
            except (ValueError, OSError) as e:
                if not kept:
                    return "not saved: %s" % e
                desc = {}   # the VI moved since: checked against what was kept with it
        if desc:
            mappings = vimap.map_description(desc, vimap.load(self.labview_map), self._cards())
        else:
            mappings = {k: vimap.Mapping(**m) for k, m in (old.get("mappings") or {}).items() if isinstance(m, dict)}
        folder = Path(tempfile.mkdtemp(prefix="kelvin-experiment-"))
        try:
            path = folder / "experiment.py"
            path.write_bytes(source.encode("utf-8"))
            report = vicheck.check(source, desc, self.lab, mappings, notes, path, self._vi_twin(), real=self.gate,
                                   prepare=self._vi_prepare())
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        if report.blocking:
            return "not saved: %s" % report.text()
        vi_info = {k: desc.get(k) for k in ("path", "name", "sha256", "labview")} if desc else (old.get("vi") or {})
        translation = {"vi": vi_info, "notes": notes, "mappings": {k: asdict(m) for k, m in mappings.items()},
                       "report": report.to_json(), "lines": vicheck.tags(source), "edited": True,
                       "notes_by": "the agent" if notes is not None else "the translation"}
        who = self.gate._who()
        if latest is None:
            draft = self.experiments.draft(source, dict(translation, name=name), by=who)
            return self._draft_words(draft, source, report, notes, name)
        try:
            v = self.experiments.add(name, source, translation, by=who, note=note, edited_from=latest.number)
        except ValueError as e:
            return "not saved: %s" % e
        self.gate.log.write("experiment", by=who, change="saved", name=name, version=v.number,
                            edited_from=latest.number)
        return ("saved %s version %d, edited from version %d: not approved yet; its first run asks a person, with what "
                "changed.\n%s" % (name, v.number, latest.number, report.text()))

    def _keep_lines(self, source: str, translation: Dict[str, Any], name: str) -> List[str]:
        from .. import experiment
        vi = translation.get("vi") or {}
        lines = ["from %s%s, translated by %s" % (vi.get("name") or "a VI", " (%s)" % vi["path"] if vi.get("path")
                                                  else "", translation.get("model") or "the AI")]
        try:
            exp = experiment.read(source)
            uses = experiment.uses(exp)
            lines.append("its actions: %s" % (", ".join("%s%s" % (a, " (main)" if a == exp.main else "")
                                                        for a in exp.actions) or "none (it runs whole)"))
            used = sorted({k.split(".")[0] for k in list(uses.sets) + list(uses.gets) + list(uses.acts)})
            if used:
                lines.append("it uses %s through kelvin.lab; it sets %s" % (
                    ", ".join(used), ", ".join(sorted(uses.sets)) or "nothing"))
            if exp.live:
                lines.append("its live inputs: %s" % ", ".join(exp.live))
        except Exception:
            pass
        findings = (translation.get("report") or {}).get("findings") or []
        warnings = [f.get("text", "") for f in findings if not f.get("blocks")]
        lines += ["warning: %s" % w for w in warnings[:12]]
        if len(warnings) > 12:
            lines.append("… and %d warnings more (experiments shows them)" % (len(warnings) - 12))
        whose = translation.get("notes_by") or "the translation"
        left = [x for x in (translation.get("notes") or {}).get("not_translated") or [] if isinstance(x, dict)]
        if left:
            lines.append("not translated, as %s says: %s" % (whose, "; ".join(
                "%s (%s)" % (x.get("what") or x.get("id"), x.get("why", "")) for x in left[:10])))
        proposed = [m for m in (translation.get("notes") or {}).get("mappings") or [] if isinstance(m, dict)]
        if proposed:   # each widens what the checker lets every later translation set: said in full
            from .. import vimap
            kelvins = vimap.load()
            for m in proposed:
                why = vimap._problem(m)
                own = kelvins.find(str(m.get("call", "")), {})
                lines.append("your yes also adds to the lab's LabVIEW map, as %s proposes: %s -> %s%s" % (
                    whose, m.get("call"), "(not used: %s)" % why if why else vimap._mapping(m, "lab").words(),
                    " (in place of Kelvin's own: %s)" % own.words() if own is not None and not why else ""))
        lines.append("each run of it goes through the safety gate, approved as a run of a script is")
        return lines

    def _keepable(self, draft: str, name: str) -> Tuple[str, Dict[str, Any]]:
        """A draft's code and translation, when it may be kept as name; ValueError, in words, when not."""
        from .. import expstore
        if not isinstance(name, str) or not expstore.NAME.match(name):
            raise ValueError("%r isn't a name Kelvin can keep an experiment under: lowercase letters, digits, - and _, "
                             "up to 64" % (name,))
        try:
            source = self.experiments.draft_path(draft).read_bytes().decode("utf-8")
            translation = self.experiments.draft_translation(draft)
        except KeyError as e:
            raise ValueError(e.args[0] if e.args else str(e))
        except OSError as e:
            raise ValueError(str(e))
        report = translation.get("report") or {}
        if not report.get("ok_to_keep"):
            blocks = [f.get("text", "") for f in report.get("findings") or [] if f.get("blocks")]
            raise ValueError("what blocks it: %s" % ("; ".join(blocks) or "it wasn't checked"))
        return source, translation

    def _draft_diff(self, name: str, source: str) -> Tuple[int, List[str]]:
        """A draft against a kept experiment's latest version: (that version's number, the lines that changed)."""
        import difflib
        latest = self.experiments.get(name)
        try:
            old = latest.path.read_bytes().decode("utf-8", "replace")
        except OSError:
            old = ""
        diff = [d.rstrip("\n") for d in difflib.unified_diff(
            old.splitlines(True), source.splitlines(True), "%s v%d" % (name, latest.number), "this draft")][2:]
        return latest.number, [d for d in diff if d[:1] in "+-@"]

    def _keep_now(self, draft: str, name: str, translation: Dict[str, Any], by: str) -> Tuple[Any, List[str]]:
        """Keep it: the version, approved by by; the proposed mappings into the lab's map; the record."""
        from .. import vimap
        try:
            v = self.experiments.keep(draft, name, by)
        except FileExistsError:   # another keep of it, or a version of that name, made meanwhile
            now = self.experiments.get(name).number if self.experiments.has(name) else 0
            raise ValueError("someone kept %s meanwhile%s: read it again before keeping this" % (
                name, ": it is at version %d now" % now if now else ""))
        except KeyError as e:
            raise ValueError(e.args[0] if e.args else str(e))
        except OSError as e:
            raise ValueError(str(e))
        proposed = [m for m in (translation.get("notes") or {}).get("mappings") or [] if isinstance(m, dict)]
        said = vimap.accept(self.labview_map, proposed, by) if proposed else []
        self.gate.log.write("experiment", by=by, change="kept", name=name, version=v.number)
        return v, said

    def keep_experiment_as(self, draft: str, name: str, by: str, new_version: bool = False) -> Dict[str, Any]:
        """A person keeps a draft in the portal, where they read it: their keeping is the yes (no second card).
        Under a name kept already only with new_version (a new version, approved by them). ValueError: why not."""
        source, translation = self._keepable(draft, name)
        if self.experiments.has(name) and not new_version:
            latest, changed = self._draft_diff(name, source)
            raise KeptAlready("%s is kept already: this would be its version %d, approved by you; read what changed "
                              "from version %d first" % (name, latest + 1, latest), latest + 1, changed)
        v, said = self._keep_now(draft, name, translation, by)
        return {"name": name, "version": v.number, "approved_by": v.approved_by, "said": said}

    def let_draft_go(self, draft: str, by: str) -> None:
        """A person lets a draft go in the portal (its × among the Sequence's experiments): it is deleted, and the
        record says so once it is. KeyError: no such draft; ValueError: not a draft's id, or it could not be deleted."""
        try:
            self.experiments.discard(draft)
        except OSError as e:
            raise ValueError("Kelvin couldn't delete the draft %s: %s" % (draft, e.strerror or e)) from None
        self.gate.log.write("experiment", by=by, change="let go", draft=draft)

    def keep_experiment(self, draft: str, name: str) -> str:
        """A person keeps a translation (a draft from translate_vi or save_experiment) in the lab's experiments: a card
        shows it, and their yes makes it version 1 (the next version, under a name kept already), approved by them.
        Refused while anything blocks it."""
        try:
            source, translation = self._keepable(draft, name)
        except ValueError as e:
            return "not kept: %s" % e
        title = "Keep %s in the lab's experiments?" % name
        lines = self._keep_lines(source, translation, name)
        if self.experiments.has(name):   # a new version, approved by this yes: what changed, as a new version's run says
            number, changed = self._draft_diff(name, source)
            title = "Keep this as version %d of the lab's experiment %s?" % (number + 1, name)
            lines[1:1] = ["what changed:"] + ["  " + d for d in changed[:40]] + (
                ["  … (%d lines more)" % (len(changed) - 40)] if len(changed) > 40 else [])
        request = ApprovalRequest(title, lines)
        if not self.gate.ask(request):
            return "not kept: %s" % (request.note or "the person said no")
        by = self._person()
        try:
            v, said = self._keep_now(draft, name, translation, by)
        except ValueError as e:
            return "not kept: %s" % e
        return "kept %s as version %d of the lab's experiments, approved by %s%s. Run it with run_script(script=\"%s\")." % (
            name, v.number, by, "; " + "; ".join(said) if said else "", name)

    def experiments_view(self, name: str = "") -> str:
        """The lab's experiments (each by its name, latest version and the VI it came from), or one of them: its
        versions, actions, live inputs, its checks and what wasn't translated."""
        from .. import experiment
        if not name:
            names = self.experiments.names()
            if not names:
                return "The lab has no experiments yet: translate_vi turns a VI into one, and a person keeps it."
            lines = []
            for n in names:
                v = self.experiments.get(n)
                vi = (v.translation().get("vi") or {}).get("name") or "?"
                lines.append("%s: version %d (%s), from %s" % (n, v.number, self._standing(v), vi))
            return "\n".join(lines)
        versions = self.experiments.versions(name)
        if not versions:
            return "the lab has no experiment %r (it has: %s)" % (name, ", ".join(self.experiments.names()) or "none")
        v = versions[-1]
        t = v.translation()
        vi = t.get("vi") or {}
        lines = ["%s, from %s%s" % (name, vi.get("name") or "?", " (%s)" % vi["path"] if vi.get("path") else "")]
        for x in versions:
            lines.append("version %d: made by %s, %s%s%s; %s" % (
                x.number, x.made_by, x.made_at, ", edited from version %d" % x.edited_from if x.edited_from else "",
                " (%s)" % x.note if x.note else "", self._standing(x)))
        try:
            exp = experiment.read(v.path.read_bytes().decode("utf-8"))
            lines.append("actions: %s" % (", ".join("%s%s" % (a, " (main)" if a == exp.main else "")
                                                    for a in exp.actions) or "none (it runs whole)"))
            if exp.live:
                lines.append("live inputs: %s" % ", ".join("%s (%r)" % kv for kv in exp.live.items()))
        except (OSError, ValueError):
            pass
        findings = (t.get("report") or {}).get("findings") or []
        lines += ["warning: %s" % f.get("text", "") for f in findings if not f.get("blocks")][:30]
        left = [x for x in (t.get("notes") or {}).get("not_translated") or [] if isinstance(x, dict)]
        if left:
            lines.append("not translated: %s" % "; ".join("%s %s (%s)" % (x.get("id", "?"), x.get("what", ""),
                                                                           x.get("why", "")) for x in left))
        lines.append('Run it with run_script(script="%s"), an action with action=.' % name)
        return "\n".join(lines)

    @staticmethod
    def _standing_word(v: Any) -> str:
        return "changed" if not v.intact else "approved" if v.approved else "new"

    def _version_data(self, v: Any) -> Dict[str, Any]:
        return {"number": v.number, "made_by": v.made_by, "made_at": v.made_at, "edited_from": v.edited_from,
                "note": v.note, "approved_by": v.approved_by, "approved_at": v.approved_at,
                "standing": self._standing_word(v)}

    @staticmethod
    def _actions_of(source: str) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        from .. import experiment
        try:
            exp = experiment.read(source)
        except Exception:
            return [], {}
        actions = [{"name": a, "main": a == exp.main} for a in exp.actions]
        actions.sort(key=lambda a: not a["main"])   # its main action first
        return actions, {k: v for k, v in exp.live.items()}

    def _proposed(self, translation: Dict[str, Any]) -> List[Dict[str, Any]]:
        """The mappings a draft proposes, each with what it would let the lab set, and Kelvin's own it replaces."""
        from .. import vimap
        kelvins = vimap.load()
        out = []
        for m in (translation.get("notes") or {}).get("mappings") or []:
            if not isinstance(m, dict):
                continue
            why = vimap._problem(m)
            own = kelvins.find(str(m.get("call", "")), {})
            out.append({"call": str(m.get("call", "")), "words": "(not used: %s)" % why if why else
                        vimap._mapping(m, "lab").words(), "replaces": own.words() if own is not None and not why else ""})
        return out

    def draft_data(self, draft: str) -> Dict[str, Any]:
        """A draft as the portal's review shows it: its code, checks, what wasn't translated (whose list), what the
        mappings it proposes would let the lab set, and the name to keep it under."""
        source = self.experiments.draft_path(draft).read_bytes().decode("utf-8")   # KeyError/ValueError: no draft
        t = self.experiments.draft_translation(draft)
        actions, live = self._actions_of(source)
        return {"draft": draft, "code": source, "report": t.get("report") or {}, "vi": t.get("vi") or {},
                "not_translated": [x for x in (t.get("notes") or {}).get("not_translated") or []
                                   if isinstance(x, dict)],
                "notes_by": t.get("notes_by") or "the translation", "proposed": self._proposed(t),
                "name": t.get("name") or "", "actions": actions, "live": live}

    def experiments_data(self) -> Dict[str, Any]:
        """The lab's experiments for the portal (Runs → Lab experiments), and the drafts nobody kept yet."""
        out = []
        for name in self.experiments.names():
            v = self.experiments.get(name)
            try:
                actions, live = self._actions_of(v.path.read_bytes().decode("utf-8"))
            except OSError:
                actions, live = [], {}
            out.append({"name": name, "version": v.number, "standing": self._standing_word(v),
                        "approved_by": v.approved_by, "vi": (v.translation().get("vi") or {}).get("name") or "",
                        "actions": actions, "live": live, "versions": len(self.experiments.versions(name))})
        return {"experiments": out, "drafts": self.experiments.drafts()}

    def experiment_data(self, name: str, version: Optional[int] = None) -> Dict[str, Any]:
        """One of the lab's experiments for the portal: its versions, and one of them (the latest by default) with
        its code, what changed from the version it was edited from, and its checks. KeyError, in words."""
        v = self.experiments.get(name, version)
        t = v.translation()
        try:
            code = v.path.read_bytes().decode("utf-8")
        except OSError:
            code = ""
        try:
            diff = self.experiments.diff(name, v.edited_from, v.number) if v.edited_from else ""
        except (KeyError, OSError):
            diff = ""
        actions, live = self._actions_of(code)
        return {"name": name, "versions": [self._version_data(x) for x in self.experiments.versions(name)],
                "version": dict(self._version_data(v), code=code, diff=diff, report=t.get("report") or {},
                                vi=t.get("vi") or {}, notes_by=t.get("notes_by") or "the translation",
                                not_translated=[x for x in (t.get("notes") or {}).get("not_translated") or []
                                                if isinstance(x, dict)], actions=actions, live=live)}

    def approve_experiment(self, name: str, version: int, by: str) -> Dict[str, Any]:
        """A person approves a version of one of the lab's experiments in the portal, having read what changed.
        ValueError, in words: its file changed after it was written; KeyError: no such version."""
        v = self.experiments.get(name, int(version))
        if not v.approved:
            v = self.experiments.approve(name, v.number, by)
            self.gate.log.write("experiment", by=by, change="approved", name=name, version=v.number)
        return {"name": name, "version": v.number, "approved_by": v.approved_by}

    @staticmethod
    def _standing(v: Any) -> str:
        if not v.intact:
            return "its file changed on disk since it was written"
        return "approved by %s" % v.approved_by if v.approved else "not approved yet"

    # ------------------------------------------------------------------ the lab's own scripts, run (scriptrun.py)

    @_lookups_kept
    def _prepare_script(self, path: str, params: Optional[Dict[str, Any]] = None, args: Optional[List[Any]] = None,
                        drives: Optional[Dict[str, Any]] = None, version: Optional[str] = None,
                        python: str = "", action: str = "") -> Any:
        """A script from the lab's scripts folders, or one the person imported into their library, read and ready
        (nothing is run, no instrument is asked). version: a run of it whose script.py runs, as it ran then. python:
        the Python to run it in, one Kelvin runs the lab's scripts with (scriptrun.python_named). action: an
        experiment's action to run (scriptrun.prepare). scriptrun.ScriptError (KeyError for a version that isn't
        there): why it can't run."""
        from .. import scriptrun
        kept = self._kept_version(path)
        if kept is not None and version and "." not in str(path):   # Run again of a run: the version that run ran
            try:
                ran = (self._ran(version)[0].meta.get("experiment") or {}).get("version")
                kept = self.experiments.get(kept.name, int(ran)) if ran else kept
            except (KeyError, ValueError, TypeError, OSError):
                pass
        if kept is not None:   # one of the lab's experiments: its version, in its own folder, nothing beside it,
            prep = scriptrun.prepare(self.lab, str(kept.path), [str(kept.folder)], params=params, args=args,
                                     drives=drives, python=self.scripts_python() or "", named=python, action=action)
            prep.fenced = True   # and its process fenced as a rehearsal's is: kelvin.lab, and nothing past it
            prep.title = kept.name
            return prep
        folders, chosen = self._script_folders(), self.library.chosen()
        source = sha = None
        try:
            if version:   # that run's copy runs in the file's folder, under its name, though the file may be gone
                source, sha = self._script_as_run(version, scriptrun.locate(path, folders, chosen, missing=True))
            prep = scriptrun.prepare(self.lab, path, folders, params=params, args=args, drives=drives,
                                     python=self.scripts_python() or "", chosen=chosen, source=source, sha256=sha,
                                     version=version, named=python, action=action)
        except scriptrun.ScriptError as e:
            raise self._no_folder(e) from None
        from .. import folderfiles
        if folderfiles.written(prep.path) is not None:   # Kelvin's own: what auto mode needs of it, with its modules,
            prep.own = scriptrun.own_script(prep)        # and what changed since a person's yes, for its card
            prep.before = self._approved_before(prep.path)
        return prep

    def _approved_run(self, path: Path) -> Optional[Tuple[str, Any]]:
        """The latest run of a script that a person approved (not auto mode, nor the queue's yes; a run from before
        Kelvin kept who approved was a person's: every script's run asked one), and its record (rundata.load, without
        rows); None: none. What a card measures "changed since" from: the library's own last run moves on with every
        run, auto mode's too (a review of 2026-11-15)."""
        from ..scanlibrary import script_id
        try:
            runs = list(self.library.get(script_id(path)).get("runs") or [])
        except (KeyError, OSError):
            return None
        for run_id in runs[:50]:   # the latest first
            try:
                rec = rundata.load(self._run_dir(run_id), with_rows=False)
            except (KeyError, OSError, ValueError):
                continue
            if (rec.meta or {}).get("approved", "person") == "person":
                return run_id, rec
        return None

    def _approved_before(self, path: Path) -> Optional[Tuple[str, str, Dict[str, str]]]:
        """For a card of a script Kelvin wrote: the latest run of it a person approved (_approved_run), the text it
        ran, as its record fingerprinted it (_script_as_run), and the copies it kept of Kelvin's own modules the script
        imported (modules/, by their paths from the script's folder), so the card shows what changed since a person's
        yes rather than all the code again. None: none (its card shows all of it)."""
        from .. import scriptrun
        found = self._approved_run(path)
        if found is None:
            return None
        run_id, rec = found
        try:
            text = self._script_as_run(run_id, path)[0]
        except (KeyError, OSError, ValueError, scriptrun.ScriptError):
            return None
        modules: Dict[str, str] = {}
        for rel in (rec.meta or {}).get("modules") or {}:
            safe = "/".join(p for p in str(rel).split("/") if p not in ("", ".", ".."))
            try:
                modules[safe] = (self._run_dir(run_id) / "modules" / safe).read_text(encoding="utf-8")
            except (OSError, ValueError, KeyError):
                continue
        return run_id, text, modules

    def _script_as_run(self, run_id: str, path: Path) -> Tuple[str, Optional[str]]:
        """A run's script.py, the script as that run ran it, and the sha256 of the file as it read it then. Only from
        a run Kelvin recorded (its record.bin or run.h5, which nothing but Kelvin writes), of this same script (path:
        another script's text never runs under its name), and only the exact text it ran: its record keeps the text's
        fingerprint from its start (script_sha256), and a script.py that differs from it never runs. KeyError: no
        such run; scriptrun.ScriptError: why not, in words."""
        from .. import scanlibrary, scriptrun
        d = self._run_dir(run_id)
        if not ((d / rundata.RUN_FILE).is_file() or (d / rundata.RECORD).is_file()):
            raise scriptrun.ScriptError("%s is not a run Kelvin recorded (it has no record.bin or run.h5), so "
                                        "nothing of it runs" % run_id)
        try:
            rec = rundata.load(d, with_rows=False)
            ran = yaml.safe_load(rec.plan_text) or {}
        except (KeyError, OSError, ValueError, yaml.YAMLError):
            rec, ran = None, {}
        if not isinstance(ran, dict) or not ran.get("script"):
            raise scriptrun.ScriptError("run %s is not a run of a script" % run_id)
        if scanlibrary.script_key(ran["script"]) != scanlibrary.script_key(path):
            raise scriptrun.ScriptError("run %s ran %s, not %s" % (run_id, ran["script"], path))
        kept = (rec.meta or {}).get("script_sha256") if rec is not None else None
        if not kept:
            raise scriptrun.ScriptError("run %s kept no fingerprint of the text it ran (it ran before Kelvin kept "
                                        "one), so it can't run again as it ran: run the file as it is now" % run_id)
        try:
            text = (d / "script.py").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise scriptrun.ScriptError("run %s has no script.py to run as it ran (%s)" % (run_id, e)) from None
        if scriptrun.fingerprint(text) != kept:
            raise scriptrun.ScriptError("the script.py of run %s is not the text it ran (it was changed since), so "
                                        "it doesn't run" % run_id)
        return text, ran.get("sha256")

    def _script_text(self, spec: ScriptItem) -> Tuple[Path, str]:
        """A script item's file and the text it runs (its version's, or the file's), with its values: what would stop
        it, said before it joins the queue; its Python and its approval come when it starts. scriptrun.ScriptError
        (KeyError for a version that isn't there): why it can't run."""
        from .. import scriptrun
        kept = self._kept_version(spec.path)
        if kept is not None and not kept.intact:
            raise scriptrun.ScriptError("%s's version %d changed after it was written, so it won't run: save it as a "
                                        "new version" % (kept.name, kept.number))
        if kept is not None:   # one of the lab's experiments: its version's file
            path, text = kept.path, scriptrun.source_of(kept.path)
        else:
            try:
                path = scriptrun.locate(spec.path, self._script_folders(), self.library.chosen(),
                                        missing=bool(spec.version))
            except scriptrun.ScriptError as e:
                raise self._no_folder(e) from None
            text = self._script_as_run(spec.version, path)[0] if spec.version else scriptrun.source_of(path)
        source, _ = scriptrun.with_params(text, dict(spec.params))
        try:
            compile(source, str(path), "exec")
        except SyntaxError as e:
            raise scriptrun.ScriptError("%s does not parse as Python 3 (line %s: %s)" % (path.name, e.lineno, e.msg)) \
                from None
        if experiment.is_experiment(source):   # an action it doesn't have is said before it joins the queue
            try:
                experiment.choose(experiment.read(source), spec.action)
            except ValueError as e:
                raise scriptrun.ScriptError("%s: %s" % (path.name, e)) from None
        elif spec.action:
            raise scriptrun.ScriptError("%s doesn't use kelvin, so it has no actions" % path.name)
        return path, source

    @staticmethod
    def _script_named(path: str, module: str = "") -> str:
        """The script a call names: its path, or a module of the lab's own run as python -m runs it ("-m nvpulse",
        which scriptrun.locate and prepare take). ScriptError: both, or neither."""
        from .. import scriptrun
        path, module = str(path or "").strip(), str(module or "").strip()
        if module.lower().startswith("-m "):
            module = module[3:].strip()
        if path and module:
            raise scriptrun.ScriptError("give script or module, not both (module: %s runs as python -m %s)"
                                        % (module, module))
        if module:
            return "-m " + module
        if not path:
            raise scriptrun.ScriptError("give the script's path, or the module to run as python -m runs it")
        return path

    SCRIPTS = "kelvin_scripts"   # the folder of Kelvin's own scripts, in the lab's first scripts folder (save_script)
    SCRIPTS_ADDED = "a person adds one in Settings (Instruments → Your lab's scripts → Add folder…) or Lab → Set up…"

    def _no_folder(self, e: Exception) -> Exception:
        """A script that can't run for want of a scripts folder, said as this Kelvin adds one (scripts_added). With
        none, one not found among Kelvin's own (_script_folders) is said so: Kelvin's own folder is no lab's."""
        from .. import scriptrun
        own = "the lab's scripts folder (%s)" % self._own_scripts().resolve()
        if str(e).startswith("no script ") and own in str(e) and not [f for f in self.scripts_folders() if f]:
            return scriptrun.ScriptError(str(e).replace(own, "the lab's scripts folders (none: %s), nor among "
                                                             "Kelvin's own" % self.scripts_added))
        if str(e) == scriptrun.NO_FOLDER and self.scripts_added != self.SCRIPTS_ADDED:
            return scriptrun.ScriptError("this lab has no scripts folder: %s; Kelvin runs only the scripts in them"
                                         % self.scripts_added)
        return e

    def save_script(self, name: str, code: str) -> str:
        """A script of Kelvin's own, saved where run_script runs it (asked for 2026-11-15: "for the script it should be
        pretty safe once the user has asked to run"): kelvin_scripts/<name>.py in the lab's first scripts folder, that
        folder made and marked as Kelvin's as needed, as write_file saves among the lab's scripts (folderfiles.save:
        never over a file a person put there, nor named as a module a script means); a script Kelvin saved there
        before is replaced, the version before kept in .kelvin-old. Saving drives nothing: running it is run_script's,
        through the gate, after its card (or auto mode, as for a plan)."""
        from .. import folderfiles
        folders = [f for f in self.scripts_folders() if f]
        # with no scripts folder, in Kelvin's own (_own_scripts): saving one needed a folder a person adds, so the way
        # to an unattended run was closed in a lab whose scripts are imported (Alex, 2026-12-23)
        home = folders[0] if folders else str(self._own_scripts())
        stem = str(name or "").strip()
        stem = stem[:-3] if stem.lower().endswith(".py") else stem
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,63}", stem):
            return ("not saved: name it with letters, digits, _ and - (odmr_check, say): it is saved as %s/<name>.py"
                    % self.SCRIPTS)
        if re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])", stem):
            return "not saved: %s is a name Windows keeps for a device; name it otherwise (odmr_check, say)" % stem
        if not isinstance(code, str) or not code.strip():
            return "not saved: give the script's whole code"
        try:
            compile(code, stem + ".py", "exec")
        except SyntaxError as e:
            return "not saved: it doesn't parse as Python 3 (line %s: %s)" % (e.lineno, e.msg)
        try:
            chosen = list(self.library.chosen())
        except Exception:   # the library can't be read now: the scripts folders still keep what is theirs
            chosen = []
        try:   # Kelvin's own folder: only its kelvin_scripts there, made and marked as in a lab's scripts folder
            if not folders:
                Path(home).mkdir(parents=True, exist_ok=True)
            target, before = folderfiles.save(home, "%s/%s.py" % (self.SCRIPTS, stem), code,
                                              own=[self.home] if self.home is not None and folders else [],
                                              data=self.data_dir, kept=(folders or [home]) + chosen)
        except folderfiles.FolderError as e:
            return "not saved: %s" % e
        except OSError as e:
            return "not saved: Kelvin's own scripts folder %s can't be made (%s)" % (home, e.strerror or e)
        self.gate.log.write("file_saved", by="agent", path=str(target), chars=len(code),
                            kept=str(before) if before else None, tool="save_script")
        count = code.count("\n") + (0 if code.endswith("\n") else 1)
        return ("saved %s (%d line%s)%s%s. Run it with run_script (script: %s): every command it sends to a lab "
                "instrument goes through the gate, and its card shows a person this code, or in auto mode it runs "
                "without one, fenced (writing only in %s and its run's folder; no programs, network or native code), "
                "when it stays within auto's ranges (check_script says which)"
                % (target, count, "" if count == 1 else "s",
                   "" if folders else " in Kelvin's own folder, as this lab has no scripts folder",
                   "; the version it replaced is kept as %s" % before if before else "", target, self.SCRIPTS))

    def _own_scripts(self) -> Path:
        """Where Kelvin keeps its own scripts when the lab has no scripts folder: scripts/ in Kelvin's own folder (the
        data folder when it has none), its scripts in kelvin_scripts/ there as in a lab's (save_script)."""
        return Path(self.lab_memory_dir or self.home or self.data_dir) / "scripts"

    def _script_folders(self) -> List[str]:
        """The folders run_script finds a script in: the lab's scripts folders, and Kelvin's own (_own_scripts) once
        save_script saved one there. Only Kelvin writes in it, and only its kelvin_scripts."""
        folders = [f for f in self.scripts_folders() if f]
        own = self._own_scripts()
        if (own / self.SCRIPTS).is_dir() and str(own) not in folders:
            folders.append(str(own))
        return folders

    def check_script(self, path: str, params: Optional[Dict[str, Any]] = None, action: str = "", module: str = "",
                     python: str = "") -> str:
        """What running one of the lab's scripts would do, without running it: the Python that runs it, the settings
        it takes, an experiment's actions, the card a person would be asked (instruments, drive ranges, what Kelvin
        can't check; a script Kelvin wrote, with its code) for the action asked for (action; "": the main one), and
        whether auto mode runs it without the card. module: a module of the lab's own to run as python -m runs it,
        instead of a path; python: the Python for this run (scriptrun.python_named)."""
        return self.script_check(path, params, action, module=module, python=python)["text"]

    def script_check(self, path: str, params: Optional[Dict[str, Any]] = None, action: str = "", module: str = "",
                     python: str = "") -> Dict[str, Any]:
        """check_script's answer as {text, problems}: problems are what stops the script now (it can't be read or
        run here, or a drive it uses would be refused), for the Runs panel's import."""
        from .. import scriptrun
        try:
            prep = self._prepare_script(self._script_named(path, module), params, action=action, python=python)
        except scriptrun.ScriptError as e:
            return {"text": "can't run it: %s" % e, "problems": [str(e)]}
        refused: List[str] = []
        # this computer's conda environments, listed before the lab is taken (a listed one may be on a share)
        others = [n for n, _ in scriptrun.conda_envs()]

        def run(gate: Any = None) -> str:
            gate = self.gate if gate is None else gate
            request, grants, problems = scriptrun.approval(gate, prep)
            self._card_facts(prep, request)   # as its run's card says them
            refused.extend(problems)
            settings = scriptrun.parameters(prep.original)
            lines = ["%s in %s" % (prep.name, prep.path.parent)]
            if prep.module:   # python -m nvpulse runs nvpulse/__main__.py, from the folder above the package
                try:
                    lines[0] = "%s (%s) in %s" % (prep.name, prep.path.relative_to(prep.folder).as_posix(),
                                                  prep.folder)
                except ValueError:
                    lines[0] = "%s (%s)" % (prep.name, prep.path)
            if others:   # what python may name for a run, besides the one it runs with
                lines.append("Pythons a run may name (python), besides the one set in Settings: this computer's conda "
                             "environments %s" % ", ".join(others[:12]))
            if settings:
                lines.append("settings it takes (params): " + "; ".join(p.text() for p in settings))
            if prep.found.experiment:
                exp = experiment.read(prep.source)
                if exp.actions:
                    lines.append("Actions: " + ", ".join(a + (" (main)" if a == exp.main else "") for a in exp.actions))
            lines += ["will be refused now: " + p for p in problems]
            lines.append("run_script asks a person once:" if prep.own is None else
                         "run_script asks a person once: (in auto mode it may run without asking: the last line says)")
            kept = self._kept_version(prep.path)
            if kept is not None:   # one of the lab's experiments: its version, as its run's card says it
                self._kept_card(kept, prep, request)
            # each of the card's lines, code (one item of many lines, as the portal shows it) indented as a whole
            lines += ["  " + ln for i in request.items for ln in (str(i).rstrip("\n").split("\n") or [""])]
            # what each card would say alike, said here once (scriptrun.closing; a kept experiment's, KEPT_CLOSING)
            lines.append(scriptrun.closing(prep) if kept is None else "%s. %s" % (scriptrun.GATE_SAYS,
                                                                                 self.KEPT_CLOSING))
            if kept is None and prep.own is not None:   # what auto mode makes of it now, as _script_run judges it
                ok, why = self._auto_judged(prep, grants, now=False)
                if self.gate.auto:
                    lines.append(("Auto mode is on: run_script runs it without the card, fenced (%s)" if ok else
                                  "Auto mode is on, but doesn't cover it: the card asks a person (%s)")
                                 % "; ".join(why))
                else:
                    lines.append(("Auto mode is off, so the card asks a person; with it on, it would run without the "
                                  "card, fenced (%s)" if ok else "Auto mode is off, so the card asks a person; with it "
                                  "on, the card would ask all the same (%s)") % "; ".join(why))
            return "\n".join(lines)

        def seen() -> str:   # beside the work that has the lab: never waits for it, sends nothing (_CheckGate)
            del refused[:]
            return (run(_CheckGate(self)) + "\n(Kelvin is busy with %s, so the values above are the latest it has seen; "
                    "the run asks with them as they are then.)" % self.held_by())
        owner = self.lock.owner()[0]
        if owner is not None and owner != threading.get_ident():
            return {"text": seen(), "problems": refused}
        said = self._do("reading script %s" % prep.name, run)
        if said.startswith("not done: Kelvin is busy with"):   # the lab was taken meanwhile
            said = seen()
        return {"text": said, "problems": refused}

    def run_script(self, path: str, params: Optional[Dict[str, Any]] = None, args: Optional[List[Any]] = None,
                   drives: Optional[Dict[str, Any]] = None, mark: Callable[[str], str] = lambda text: text,
                   action: str = "", dry_run: bool = False, background: bool = False, module: str = "",
                   python: str = "") -> str:
        """Run one of the lab's scripts as it is, in the lab's Python, with every instrument command through the
        gate (scriptrun.py): one approval by a person, then its commands; a stopped or failed run sends what it drove
        back to safe. mark: how the script's own output is marked for the model (text from outside the lab).
        action: an experiment's action (its main one when none is named). dry_run: only a rehearsal of an experiment
        on the simulated lab, never followed by the real run. background: through the queue (queue_run_now), so this
        returns at once and set_live reaches the run while it goes on. module: a module of the lab's own, run as python
        -m runs it, instead of a path. python: the Python for this run (scriptrun.python_named), else the one set in
        Settings or the one Kelvin finds. A person's Stop from the moment this is called (while it is read, waits for
        the lab, is rehearsed, approved or starting) means it doesn't run."""
        from .. import scriptrun
        since = self.gate.stop_generation
        try:
            path = self._script_named(path, module)
            prep = self._prepare_script(path, params, args, drives, action=action, python=python)
        except scriptrun.ScriptError as e:
            return "script not run: %s" % e
        if self.gate.stop_generation != since:   # pressed while it was read (its folder walked, its Python found)
            return "script not run: %s while it was read. Ask them before trying it again." % self.stop_said()
        if dry_run:
            return REHEARSAL % "run_script" + "\n" + self.rehearse_script(prep)
        if background:
            item: Dict[str, Any] = {"script": path}   # a module's as "-m nvpulse", which the queue's item runs so too
            if prep.action:
                item["action"] = prep.action
            if params:
                item["params"] = dict(params)
            if args:
                item["args"] = [str(a) for a in args]
            if python:
                item["python"] = str(python)
            if drives:
                item["drives"] = dict(drives)
            try:
                said = self.queue_run_now([yaml.safe_dump(item, sort_keys=False, allow_unicode=True)],
                                          by="agent")["message"]
            except ValueError as e:
                return "script not run: %s" % e
            if prep.live:
                said += "\nWhile it runs, set_live changes its live inputs: %s" % ", ".join(prep.live)
            return said
        return self._do("running script %s" % prep.name, lambda: self._run_script(prep, mark, since), stoppable=True)

    @staticmethod
    def _text_key(prep: Any) -> Tuple[str, str, str, Tuple[str, ...]]:
        """A script's run as it would run: its file, the text that runs (its values set), its action and arguments."""
        import os
        from .. import scriptrun
        return os.path.normcase(str(prep.path)), scriptrun.fingerprint(prep.source), prep.action, tuple(prep.args)

    def _rehearsed(self, prep: Any, rehearsal: Any = None) -> Optional[Tuple[str, str]]:
        """The latest rehearsal of a script's run as it would run now (run_script's dry_run, the queue's): (when, how
        it went: "it ended by itself after 19 s of lab time, ..."), or None. rehearsal: one just done, kept (the
        latest 50) for its run's card."""
        kept = self.__dict__.setdefault("_rehearsals", {})
        key = self._text_key(prep)
        if rehearsal is not None:
            kept.pop(key, None)
            # how it went, its time: what it wrote elsewhere is the rehearsal's own account, not its card's
            kept[key] = (time.strftime("%H:%M"), str(rehearsal.message).split(": ", 1)[-1].split("; it wrote ")[0])
            while len(kept) > 50:
                kept.pop(next(iter(kept)))
        return kept.get(key)

    def _how_long(self, prep: Any, unknown: bool = True) -> str:
        """A script's card's line on how long its run takes (each card says it: a script's said nothing, Alex
        2026-12-22): what its rehearsal on the simulated lab found, when this very text was rehearsed; else that it
        isn't known before it runs ("" without unknown: the queue's card, whose forecast says a script's time is its
        own)."""
        took = self._rehearsed(prep)
        if took is not None:
            return "How long: its rehearsal on the simulated lab at %s: %s" % took
        if not unknown:
            return ""
        return "How long: not known before it runs%s" % (
            "; run_script's dry_run rehearses it and says" if prep.found.experiment else "")

    def _card_facts(self, prep: Any, request: Any, unread: Sequence[str] = (), queue: bool = False) -> None:
        """A script's card's facts beyond what reading it found (scriptrun.approval), put in this one place for every
        card that approves a run of it: run_script's, check_script's and the queue's at its start, which approves it
        for the night (queue), so a yes there is as knowing as one on its own card. Right under what runs: what changed
        since the last run of it a person approved (_changed_since), and what can't be read now (unread: its preflight's,
        as it starts); then how long it takes (_how_long). A queue's card once said only "as its file is now" of a file
        changed since its last run, and the run went ahead on that yes (review of 0.3.62)."""
        request.items[1:1] = self._changed_since(prep) + ["Can't be read now: %s" % u for u in unread]
        how = self._how_long(prep, unknown=not queue)
        if how:
            request.items.append(how)

    def rehearse_script(self, prep: Any) -> str:
        """A prepared experiment rehearsed on a simulated copy of the lab (scriptrun.rehearse), in words: how it
        ended, what went wrong, and what a person would be asked in the real run. Copying the lab reads its
        instruments, so that waits for the lab (as a plan's dry run does); the rehearsal itself doesn't."""
        from .. import scriptrun
        made: Dict[str, Any] = {}

        def copy() -> str:   # the simulated lab starts as the lab is: its instruments read with the lab held
            made["twin"] = self.lab.make_twin()
            return ""
        try:
            why = scriptrun.rehearsal_problem(prep) if prep.found.experiment else None
            if why:
                raise scriptrun.ScriptError("%s can't be rehearsed: %s" % (prep.name, why))
            said = self._do("copying the lab to rehearse %s" % prep.name, copy)
            if "twin" not in made:
                return "not rehearsed: %s" % said
            r = scriptrun.rehearse(self.lab, prep, envelope=self.gate.envelope, twin=made["twin"], real=self.gate)
        except scriptrun.ScriptError as e:
            return "not rehearsed: %s" % e
        self._rehearsed(prep, r)
        return "\n".join([r.message] + ["problem: %s" % p for p in r.problems] +
                         ["a person would be asked: %s" % a for a in r.asked])

    def set_live(self, name: str, value: Any, run: str = "", by: str = "agent") -> str:
        """Change a live input of the experiment running now (scriptrun.ScriptRun.set_live), never waiting for the
        lab: the run holds it. run: the run it must be, when given."""
        return self.set_live_result(name, value, run, by)[1]

    def set_live_result(self, name: str, value: Any, run: str = "", by: str = "agent") -> Tuple[bool, str]:
        """set_live: (changed, the words)."""
        job = self._live_run
        if job is None:
            return False, "no experiment is running now: a live input changes only while its experiment runs"
        if run and run != job.rec_id:
            return False, "run %s isn't running now; run %s is" % (run, job.rec_id)
        try:
            before, after = job.set_live(name, value, by)
        except (KeyError, ValueError, RuntimeError) as e:
            return False, "not changed: %s" % (e.args[0] if e.args else e)
        return True, "%s is now %r in run %s (it was %r)" % (name, after, job.rec_id, before)

    def _run_script(self, prep: Any, mark: Callable[[str], str], since: Optional[int] = None) -> str:
        return self._script_run(prep, mark, since=since)[0]

    def _fence_ends(self) -> Dict[Tuple[str, str], str]:
        """Kelvin's own scripts whose last run in auto mode ended at its fence, by (path, sha256): auto mode doesn't
        run one fenced again (it would end there again), so a person approves a run of it unfenced; until the file
        changes, or Kelvin starts again."""
        return self.__dict__.setdefault("_fence_ended", {})

    @staticmethod
    def _fence_key(prep: Any) -> Tuple[str, str]:
        import os
        return os.path.normcase(str(prep.path)), str(prep.sha256)

    def _auto_judged(self, prep: Any, grants: Dict[str, Any], now: bool = True,
                     outside: Optional[str] = None) -> Tuple[bool, List[str]]:
        """Whether auto mode runs this script without a card, fenced (scriptrun.auto_cover: one of Kelvin's own, as it
        saved it, judged as a plan is), unless its last run in auto mode ended at the fence (_fence_ends). outside: a
        queue item's own mark of text from outside the lab its chat had read. (covered, why.)"""
        from .. import scriptrun
        ok, why = scriptrun.auto_cover(self.gate, prep, grants, now=now, outside=outside)
        ended = self._fence_ends().get(self._fence_key(prep)) if ok else None
        return (False, [ended]) if ended else (ok, why)

    def _changed_since(self, prep: Any) -> List[str]:
        """Lines for a script's card on what changed since the last run of it a person approved (the library keeps, of
        each run, the sha256 of the file it read and of the Python files beside it; the lab's own scripts' runs are each
        a person's): the file itself (not for a run's own copy, whose card says it runs as it ran), and the files beside
        it it may import, by name; so the person approves what runs now knowingly. For one of Kelvin's own, which auto
        mode may run, from the record of the last run a person approved (_approved_run), never one auto mode approved,
        which nobody looked at (the library's last run moves on with those too: a review of 2026-11-15). None of it for
        a script no person approved a run of before."""
        from ..scanlibrary import script_id
        try:
            entry = self.library.get(script_id(prep.path))
        except (KeyError, OSError):
            return []
        latest = (entry.get("runs") or [None])[0]
        last, sha, then = latest, entry.get("sha256"), entry.get("beside")
        if getattr(prep, "own", None) is not None:
            found = self._approved_run(prep.path)
            if found is None:
                return []
            last, rec = found
            try:
                ran = yaml.safe_load(rec.plan_text) or {}
            except (yaml.YAMLError, ValueError):
                ran = {}
            sha = ran.get("sha256") if isinstance(ran, dict) else None
            then = (rec.meta or {}).get("beside")
        since = "since its last run%s" % (" (%s)" % last if last else "") if last == latest else             "since its last run a person approved (%s)" % last
        lines = []
        if not prep.version and sha and sha != prep.sha256:
            lines.append("%s has changed %s: what runs is the file as it is now" % (prep.name, since))
        now = prep.near
        if isinstance(then, dict):
            changed = sorted((n for n in set(then) | set(now) if then.get(n) != now.get(n)), key=str.lower)
            if changed:
                lines.append("%s, changed %s (it may import them): %s%s" % (
                    "In its package" if getattr(prep, "module", "") else "Beside it", since, ", ".join(
                    n + (" (new)" if n not in then else " (gone)" if n not in now else "") for n in changed[:8]),
                    " and %d more" % (len(changed) - 8) if len(changed) > 8 else ""))
        return lines

    def _script_run(self, prep: Any, mark: Callable[[str], str], extra: Optional[Dict[str, Any]] = None,
                    told: bool = True, queued: bool = False, since: Optional[int] = None,
                    ready: Optional[Callable[[], None]] = None, outside: Optional[str] = None,
                    approved: Optional[Dict[str, Any]] = None) -> Tuple[str, Any]:
        """A prepared script, run after its one approval: (the answer, its ScriptReport; None when it never started:
        refused, declined, stopped, or an instrument it opens not ready). extra: more for its run's record (its place
        in the queue). told: a notice when it ends (a queue's account says it at the end instead). queued: an approved
        version of one of the lab's experiments the queue's approval covered, which runs without asking again.
        approved: what a person approved of this script at the queue's start, for that queue run
        (_script_preapproval): it runs without asking while that covers it (_queue_cover), granted the ranges approved,
        which stand as the queue's do (an alarm meanwhile asks again); else its card asks, saying why first. In
        auto mode an approved version is rehearsed first and covered as a plan is (_auto_experiment), and one of
        Kelvin's own scripts, as it saved it, is covered as a plan is by what reading it ahead found (_auto_judged:
        its drives low-risk, nothing past the gate, nothing outside read: outside, a queue item's own mark) and runs
        fenced; a new version of an experiment asks a person once, and the lab's own scripts each run. since: the
        gate's stops when the run was asked for (the tool's call, the queue picking it; else now): a person's Stop
        since then, while it was rehearsed, approved or starting, means it doesn't run, never that it runs anyway.
        ready: called once its preflight passed (the queue's item reads running from then). Its preflight stops it for
        what the drives it sets need (their read-back, guards, interlocks and lab watches: RunEngine.drive_needs); a
        reading that failed which they don't need is said on its card, as the script may never read it."""
        from .. import scriptrun
        gate, lab = self.gate, self.lab
        since = gate.stop_generation if since is None else since

        def stopped(when: str) -> Optional[str]:
            if gate.stop_generation == since:
                return None
            return "script not run: %s %s. Ask them before trying it again." % (self.stop_said(), when)
        said = stopped("while it was read and checked")
        if said:
            return said, None
        names = list(prep.found.instruments)
        for name in names:
            away = lab.away(name)
            if away:
                return "script not run: %s is %s" % (name, away), None
        request, grants, problems = scriptrun.approval(gate, prep)
        if problems:
            gate.log.write("run_refused", by=gate.operator, plan=prep.name, reason="; ".join(problems),
                           script=str(prep.path))
            return "script not run: refused: " + "; ".join(problems), None
        found = prep.found
        driving = bool(grants or found.drives or found.open or found.actions)
        needs = self.engine.drive_needs(list(found.drives) + list(found.open), [
            tuple(a.split(".", 1)) for a in found.actions if "." in a], driving=driving)
        checked = self.engine.preflight(names, fresh=bool(grants), needs=needs) if names else []
        bad, unread = self.engine.judge(checked, needs, unused="if the script reads it, it gets that error")
        bad += self.engine.read_needed([i for i in needs if i not in names], needs)   # what protects its drives
        if unread and driving and not bad:   # it may decide by any reading it asks for: none is set aside for it
            bad = ["%s; a script that drives the sample may decide by any reading of the instruments it opens, so it "
                   "doesn't start while one can't be read" % "; ".join(u.rsplit("; ", 1)[0] for u in unread)]
        if bad:
            return "script not run: preflight failed: " + "; ".join(bad), None
        # said right under what runs: the person approves the file, and what it imports beside it, as they are now
        self._card_facts(prep, request, unread)
        kept = self._kept_version(prep.path)
        if kept is not None:   # one of the lab's experiments: which version, and what changed in a new one
            if not kept.intact:
                return ("script not run: %s's version %d changed after it was written, so it isn't what was approved: "
                        "save it as a new version (save_experiment)" % (kept.name, kept.number)), None
            self._kept_card(kept, prep, request)
        covered: List[str] = []
        by_queue = ""   # a person's yes at the queue's start that covers this run, in the record's words
        if approved is not None and kept is None:
            yes, why_not = self._queue_cover(prep, grants, approved)
            if yes:
                by_queue, grants = yes[0], dict(approved.get("grants") or {})   # what they approved, no more
            else:   # said first: the phone's notice shows the first line
                request.items.insert(0, "The queue's approval at its start doesn't cover this run: %s" % why_not)
        if by_queue:
            pass
        elif queued and kept is not None and kept.approved:
            covered = ["the queue's approval covers it: an approved version of the lab's experiment %s" % kept.name]
        elif gate.auto and kept is not None and kept.approved:
            ok, why = self._auto_experiment(prep, grants, since)
            said = stopped("while it was rehearsed on the simulated lab")   # never auto-approved, nor asked about
            if said:
                return said, None
            if ok:
                covered = why
            else:
                request.items.append("Auto mode does not cover this run: " + words.reasons(why))
        elif gate.auto and kept is not None:   # a new version of one of the lab's experiments: a person's, once
            request.items.append("Auto mode does not cover this run: version %d is new, and a person approves a new "
                                 "version once" % kept.number)
        elif gate.auto:   # one of Kelvin's own scripts, judged as a plan is, run fenced; the lab's: a person's
            ok, why = self._auto_judged(prep, grants, outside=outside)
            if ok:
                covered = why
                prep.fenced = "auto"
            else:
                request.items.append("Auto mode does not cover this run: " + words.reasons(why))
        said = stopped("while it was read and checked")   # its card is never shown after a Stop
        if said:
            return said, None
        if by_queue:   # a person's yes, given at the queue's start: the record says whose, for which file and ranges
            request.note = by_queue
            gate.log.write("ask", by=gate._who(), request=str(request), answer="approved", note=by_queue,
                           **gate._logged({}))
        elif covered:
            gate.auto_approve(request, covered, "approved with the queue" if queued else "auto mode")
        else:
            with gate.work_since(since):
                asked = gate.ask(request)
            if not asked:
                gate.log.write("run_declined", by=gate.operator, plan=prep.name, script=str(prep.path))
                return "declined: script %s not run%s" % (prep.name, " (%s)" % request.note if request.note else
                                                          ""), None
        said = stopped("before it started")   # while its card waited (a yes from a phone after it), or the preflight
        if said:
            return said, None
        if kept is not None and not kept.approved:   # the person's yes to its run approves the version
            try:
                kept = self.experiments.approve(kept.name, kept.number, self._person())
            except ValueError as e:   # its file changed while the card waited: not what the person read
                return "script not run: %s" % e, None
            gate.log.write("experiment", by=self._person(), change="approved", name=kept.name, version=kept.number)
        meta = self._attribute(None)
        apart = meta.pop("_apart", "")
        meta.update(extra or {})
        if kept is not None:
            meta["experiment"] = {"name": kept.name, "version": kept.number}
        # who said yes to it: a person, auto mode, or the queue's approval (a script Kelvin wrote shows, at its next
        # run, what changed since one a person approved: _approved_before)
        meta["approved"] = "queue" if by_queue else ("queue" if queued else "auto mode") if covered else "person"

        def busy(text: str) -> None:
            self.busy = text
        with self._device_protection(meta) as held:
            job = scriptrun.ScriptRun(gate, prep, self.engine.store, grants,
                                      set(prep.found.unknown) | set(prep.found.libraries), meta,
                                      self.attribution.get("folder"), busy, self.engine.progress, since=since,
                                      queued=bool(by_queue) or bool(queued and covered))
            job.told = list(unread)   # its record says what couldn't be read as it started
            self._live_run = job   # set_live reaches it while it runs
            try:
                if ready is not None:   # its checks, its approval and the Stop check passed: it starts now
                    ready()
                report = job.execute()
            finally:
                self._live_run = None
                self._live_ended(job.rec_id)
        for name in names if report.status != "done" else []:
            self.engine._healthy.pop(name, None)   # checked again before the next run on them
        if prep.fenced == "auto" and str(job.failed or "").startswith(scriptrun.FENCE_REFUSED.split("%s")[0]):
            what = str(job.failed)[len(scriptrun.FENCE_REFUSED.split("%s")[0]):].split("; to run it unfenced")[0]
            self._fence_ends()[self._fence_key(prep)] = (
                "its last run in auto mode (%s) ended at auto mode's fence, which refused %s: a person approves a run "
                "of it unfenced" % (report.run_id, what))
        made = self._auto_report(report.run_id)
        if told:
            self.tell("run", ("Run finished: " if report.status == "done" else "Run stopped: ") + prep.name,
                      report.message[:300], self.unshared_work(meta))
        lines = list(held) + [report.message]
        if apart and report.run_id:
            lines.append("filed under %s without the mounted sample: %s" % (meta.get("project_name") or "General",
                                                                           apart))
        if report.analysis:
            lines += self._analysis_lines(*self._said_result(report.run_id, report.analysis))
        elif report.rows:
            cols = report.columns
            lines.append("its readings: %d rows of %s%s" % (len(report.rows), ", ".join(
                m["key"] for m in cols["measures"]), " against " + ", ".join(a["key"] for a in cols["axes"])
                if cols["axes"] else ""))
        if report.left:
            lines.append("left away from safe, as the script left them: " + ", ".join(report.left))
        lines += ["warning: " + w for w in report.warnings]   # a reading that failed as it started too (job.told)
        if report.files:
            lines.append("files it wrote beside the script: %s%s" % (", ".join(report.files[:10]),
                                                                     " …" if len(report.files) > 10 else ""))
        lines.append("saved in %s: script.py (as it ran), output.txt, commands.jsonl%s%s%s" % (
            report.path, ", run.h5 (its readings)" if report.rows else "",
            ", " + ", ".join(report.figures) if report.figures else "",
            " and %s (made automatically)" % " and ".join(made) if made else ""))
        if report.run_id and report.rows:
            lines.append("rows: get_run_data(run_id=%r)" % report.run_id)
        if report.output:
            lines.append("its output (last lines):\n" + mark("\n".join(report.output)))
        return "\n".join(lines), report

    def _saved_card(self, ref: str) -> Any:
        """A card Kelvin has, by its id (Kelvin's own, or one in ~/Kelvin/cards); None if there is none."""
        from ..homelab import lab_registry
        for registry in [self.lab.registry] + ([lab_registry(self.home)] if self.home is not None else []):
            try:
                return registry.get(ref)
            except KeyError:
                continue
        return None

    def try_card(self, text: str, instrument: str = "") -> str:
        """Kelvin's own try: on an instrument in the lab or one the last scan found; anywhere else a person says
        yes first. `text` is the card's YAML, or the id of a card Kelvin has (one draft_card wrote)."""
        from .. import cardtry
        from ..adapters import AdapterError
        ref = text.strip()
        card = self._saved_card(ref) if ref and "\n" not in ref and len(ref) < 120 else None
        if card is None:
            card, problems, _ = carddraft.check(text)
            if card is None:
                return "not valid:\n" + "\n".join("- " + p for p in problems)
        targets = cardtry.addresses_for_agent(self.lab, self.last_found)
        instrument = (instrument or "").strip()
        address = targets.get(instrument)
        if address is None and instrument and not _runs_a_program(instrument):
            from ..scriptrun import lab_name
            if lab_name(self.lab, instrument) is not None:   # a lab instrument's address, spelled otherwise (COM11 for
                address = instrument                          # ASRL11::INSTR): in the lab already, nothing to ask
        trying = ("Trying the %s card asks it who it is and reads its readings; it changes nothing (one setting is "
                  "written with the value it already has, to check the card's set command)." % card.model)
        if address is None and _runs_a_program(instrument):   # a program a person chose: theirs to approve, here too
            bad = _program_problem(instrument)
            if bad:
                return "not tried: %s" % bad
            request = ApprovalRequest("Start a program to try a card on %s?" % instrument,
                                      _program_items(instrument, card) + [trying])
            outside = self.gate.outside_reason()
            if outside:
                request.items.append("Careful: " + outside)
            if not self.gate.ask(request):   # a person's yes only: never Kelvin's own, nor auto mode's
                return "declined: the person did not want Kelvin to start %s%s" % (instrument, asked_because(request))
            address = instrument
        if address is None and _names_a_secret(instrument):
            return ("not tried: %s sends the value of the environment variable %s with every request; only a person "
                    "writes such an address, in the lab config (Lab, Set up)" % (instrument, _names_a_secret(instrument)))
        if address is None and _an_address(instrument):
            # an address the scan missed (a laser on a USB serial port, COM11, was refused as not an address at all:
            # field report 2026-11-17): Kelvin approves it itself, as it drives nothing, unless a person must
            request = ApprovalRequest("Try a card on %s?" % instrument, [
                "Kelvin's last scan did not find an instrument at %s. %s" % (instrument, trying)])
            web = instrument.lower().startswith(("http://", "https://"))   # it may be anything on the
            if web:                                                       # network: a person says
                request.items.append("It is a web address: Kelvin sends it requests a person should know of")
            if (web or not self.gate.auto_simple(request, "trying a card asks the instrument who it is and reads it, "
                                                          "and changes nothing")) \
                    and not self.gate.ask(request):
                return "declined: the person did not want Kelvin to try %s%s" % (instrument, asked_because(request))
            address = instrument
        if address is None:
            return ("%s: an instrument in the lab or an address (the lab and the last scan have: %s)" % (
                "Which instrument? Give it as instrument" if not instrument.strip() else
                "Kelvin tries a card on an instrument in the lab or an address the scan found, not %r" % instrument,
                ", ".join(sorted(targets)) or "nothing yet: scan first"))

        def run() -> str:
            try:
                result = cardtry.try_card(card, address, self.lab)
            except (AdapterError, OSError, ValueError) as e:
                return "could not try it: %s" % e
            self.gate.log.write("card_try", by="agent", card=card.id, address=address, **cardtry.recorded(result))
            return cardtry.summary(result)
        from ..scriptrun import lab_name
        here = lab_name(self.lab, address)   # the lab's instrument there, however its address is spelled
        # beside a run or the queue that uses neither that instrument nor the address's GPIB bus (_beside)
        return self._do("trying card %s" % card.id, run, uses=[here] if here else [],
                        beside=([here] if here else [], [address]))

    def card_try(self, card: Any, address: str) -> Dict[str, Any]:
        """Set up's Try, a person's: the card on the address they typed (cardtry.try_card), as one change to the lab,
        never beside another change, nor beside a running plan or the queue that uses that instrument or its GPIB bus
        (it once read and wrote a lab instrument in the middle of a run): behind such work it waits BUSY_WAIT_S at
        most, then says what has the lab (LabBusy). Beside a run on other instruments it goes ahead (_beside). On an
        instrument of the lab, however its address is spelled (GPIB::12 is GPIB0::12::INSTR, COM3 is ASRL3::INSTR),
        through the lab's own connection, holding that instrument; elsewhere holding none, so readings go on. Raises
        what try_card raises (AdapterError, OSError...)."""
        from .. import cardtry
        from ..scriptrun import lab_name
        here = lab_name(self.lab, address)
        if self.running_now():   # said at once, not after a wait
            why = self._beside_problem([here] if here else [], [address])
            if why is not None:
                raise LabBusy("Kelvin is busy with %s; try the card when it has finished, or stop it first (%s)."
                              % (self.held_by(), why))
            tried: Dict[str, Any] = {}

            def beside() -> str:
                tried["result"] = cardtry.try_card(card, address, self.lab)
                return ""
            said = self._beside("trying card %s on %s" % (card.id, address), beside, [here] if here else [], [address],
                                self.gate.stop_generation)
            if "result" not in tried:
                raise LabBusy(said)
            return tried["result"]
        with self._person_work("trying card %s on %s" % (card.id, address), uses=[here] if here else []):
            return cardtry.try_card(card, address, self.lab)

    def save_card(self, text: str, by: str = "agent", version: bool = False) -> str:
        """version: the card takes the id of one of Kelvin's cards (its own or the collection's) on purpose, as this
        lab's version of it; without it such a card is refused, so a draft never silently replaces a card Kelvin has
        (l07's Mercury draft, which lacked the card's set_reply, broke a run)."""
        if self.cards_dir is None:
            return "not saved: this Kelvin has no folder for your cards"
        from ..homelab import builtin_ids, kelvin_ids
        try:
            card, path, warnings = carddraft.save(self.cards_dir, text, kelvin_ids(self.collection), by,
                                                  version=version)
        except ValueError as e:
            return "not saved: %s" % e
        self.refresh_cards([card.id])
        self.gate.log.write("card", by=by, card=card.id, status=card.status, file=path.name)
        self.config_changed(by, "saved card %s" % card.id, "card")
        users = sorted(n for n, i in self.lab.instruments.items() if i.card.id == card.id)
        return "\n".join(["saved %s card %s as %s%s. try_card it on the instrument, then add_instrument%s. Until a "
                          "person marks it reviewed (Lab, Cards…), every setting and output change on it asks them."
                          % (card.status, card.id, path, ", this lab's version of Kelvin's card" if card.id in
                             builtin_ids() else "", " (or reconnect_instrument %s)" % ", ".join(users) if users else "")]
                         + ["warning: " + w for w in warnings])

    def contribute_card(self, ref: str) -> str:
        """Offer a card a person reviewed to Kelvin's public instrument collection (contribute.py): an approval card shows
        the person exactly what goes (the card and each field of the collection's form, with what is private taken out)
        and where (a public repository, under their own GitHub account). Only their yes opens the form in their browser,
        filled in, the card copied when it is too long for the link: never Kelvin's own yes, nor auto mode's. Kelvin
        submits nothing; the person does, on GitHub, or doesn't."""
        from .. import contribute
        try:
            offer = contribute.gather(self, ref)
        except (KeyError, ValueError) as e:
            return "not offered: %s" % (e.args[0] if e.args else e)
        request = ApprovalRequest(contribute.question(offer), contribute.preview(offer))
        if not self.gate.ask(request):   # a person's yes only: never Kelvin's own, nor auto mode's
            return "declined: the card stays on this computer%s" % asked_because(request)
        opened, copied = contribute.hand_over(offer)
        self.gate.log.write("card_offered", by="human (approved Kelvin's request)", card=offer.card_id,
                            instrument=offer.fields.get("instrument") or None, where="this computer's browser",
                            opened=opened, copied=copied if offer.copy else None)
        return contribute.said(offer, opened, copied)

    def draft_card(self, address: str, maker: str = "", model: str = "", manual: str = "", specs: str = "",
                   driver: str = "") -> str:
        """A card for an instrument Kelvin has none for: Kelvin finds the maker's manual online (or reads the one the
        person gave: `manual`, a file on this computer or its web address), writes the card from its command reference
        with the app's model, checks it and keeps it as a draft (autocard.py). Where the manual leaves some ranges to
        another document, Kelvin looks for it too (or reads `specs`, which the person gave). Without a manual that has
        a command reference, Kelvin writes it from an open driver's code instead (drivercode.py), or from `driver`,
        the one the person or the agent names: a GitHub address, a dotted name in one of the open libraries, or a file
        on this computer the file tools may read (_unreadable). The maker and model come from the instrument's
        identity reply (the last scan), else from what the person said. Only they leave the computer, never a serial
        number. Sends the instrument nothing."""
        from ..adapters import resource_name
        if self.card_writer is None:
            return ("Kelvin writes cards from manuals in the Kelvin app. Here, write it yourself: the person gives the "
                    "manual's text, then card_guide, check_card, try_card and save_card")
        driver = (driver or "").strip().strip('"')
        if driver and ((manual or "").strip() or (specs or "").strip()):
            return ("no card yet: a card is written from the manual (with specs) or from a driver: give manual or "
                    "driver, not both")
        address = (address or "").strip()
        found = self.found_info.get(resource_name(address), {}) if address else {}
        idn = str(found.get("idn") or "")
        if found.get("card_id"):
            return "%s already matches card %s (%s): add_instrument" % (address, found["card_id"], found.get("model"))
        from ..discovery import cards_named, match_card
        from ..homelab import lab_registry
        registry = lab_registry(self.home, self.collection) if self.home is not None else self.lab.registry
        have = [c for c in [match_card(idn, registry) if idn else None] if c is not None]
        if not have and not idn and maker.strip() and model.strip():
            have = cards_named("%s %s" % (maker, model), registry)
        if have:   # Kelvin's own, the collection's or the lab's: a draft would only be a worse copy of it
            return ("Kelvin already has %s for it: %s. Use it (add_instrument with card=<id>; try_card first if "
                    "unsure); draft_card writes cards only for instruments Kelvin has none for" % (
                        "a card" if len(have) == 1 else "cards",
                        "; ".join("%s (%s)" % (c.id, c.model) for c in have[:4])))
        named = str(found.get("collection") or "") if not idn else ""   # said nothing; the collection knows its USB ID
        if not idn and not named and not (maker.strip() and model.strip()):
            return ("%s did not answer who it is%s: give the maker and the model the person named"
                    % (address or "the instrument", "" if found else " (or the last scan did not find it)"))
        kept = Path(self.home) / "manuals" if self.home is not None else None   # where save_manual keeps them
        for what, given in (("manual", manual), ("specs", specs)):   # a file here: what the file tools may read
            given = (given or "").strip().strip('"')
            if not given or re.match(r"^https?://", given):
                continue
            try:
                saved = kept is not None and Path(given).expanduser().resolve().is_relative_to(kept.resolve())
            except (OSError, RuntimeError, ValueError):
                saved = False
            refused = None if saved else self._unreadable(given)
            if refused:
                return "no card yet: %s (%s)" % (refused, what)
        from .. import drivercode
        source: Any = driver
        if drivercode.on_this_computer(driver):   # read here, as the file tools read a file
            refused = self._unreadable(driver)
            if refused:
                return "no card yet: %s" % refused
            try:   # read here, each file of its package as the file tools would read it
                source = drivercode.local(driver, refuse=self._unreadable)
            except (OSError, ValueError) as e:
                return "no card yet: Kelvin could not read the driver %s: %s" % (driver, str(e).splitlines()[0])
        asked = {"address": address, "idn": idn, "maker": maker.strip(), "model": model.strip(),
                 "manual": (manual or "").strip(), "specs": (specs or "").strip(), "serial": found.get("serial") or {}}
        if named:   # the collection's entry it was named by (its USB ID): the card's maker, model and manual
            asked["collection"] = named
        if source:   # its address or dotted name, or the driver on this computer as read here
            asked["driver"] = source
        try:
            r = self.card_writer(asked)
        except Exception as e:   # the model or the maker's site failed in a way autocard did not catch
            r = {"error": str(e).splitlines()[0] if str(e) else type(e).__name__}
        if r.get("error"):
            if r.get("loads"):   # a driver that calls the maker's library: a library card, not a text one
                return ("no card yet: %s. To write that library card: card_guide (its library section), "
                        "install_for_instrument for the maker's package or files in an environment of their own, "
                        "library_api for their functions, then the card with library: at the address "
                        "lib://<address>?env=<that environment>; check_card, try_card and save_card" % r["error"])
            hint = "" if manual or driver or "manual" not in r["error"] else (
                " (ask the person for the manual's PDF or web address, then draft_card with manual; or a driver: "
                "draft_card with driver, its GitHub address or file)")
            return "no card yet: %s%s" % (r["error"], hint)
        if r.get("manual") and address:
            self.manuals_found[resource_name(address)] = r["manual"]
        used = r.get("driver") or {}
        self.gate.log.write("card", by="agent", card=r["card_id"], status="draft",
                            manual=(r.get("manual") or {}).get("url"), driver=used.get("url") or used.get("path"))
        if used:   # library, repository@commit, path and license
            where = "%s, not from the maker's manual" % drivercode.describe(used)
        else:
            where = (r.get("manual") or {}).get("url") or "its manual"
        lines = ["drafted card %s (%s, %s) from %s%s%s." % (
            r["card_id"], r["model"], r["kind"], where,
            " with ranges from %s" % r["specs"] if r.get("specs") else "",
            "; " + "; ".join(r["changed"]) if r.get("changed") else "")]
        if used:
            lines.append("Its commands, limits and safe values are the driver's: tell the person to check them against "
                         "the maker's manual%s before marking it reviewed." % (
                             " (%s)" % r["manual"]["url"] if r.get("manual") else ""))
        if r.get("parameters"):
            lines.append("parameters: " + r["parameters"])
        if r.get("notes"):   # what the model left out or is unsure of: the person should hear it
            lines.append("the model's notes: " + " | ".join(r["notes"]))
        if r.get("safe_modes"):   # a light source's modes: which one rests as safe is the person's to check
            lines.append("The safe value it chose for each mode (tell the person, to check against the manual: a light "
                         "source rests safe in the state that emits least): " + "; ".join(r["safe_modes"]))
        for check in r.get("checks") or []:   # one that looks like it emits by itself (field report 2026-11-17)
            lines.append("Check before keeping it: " + check)
        if r.get("ranges_in"):
            lines.append("Some outputs stay readings: their ranges are in %r, which Kelvin could not get. Ask the person "
                         "for its PDF or web address, then draft_card again with specs." % r["ranges_in"])
        lines.append("Next: try_card %s on %s and compare the readings with what the person sees; then "
                     "add_instrument." % (r["card_id"], address or "the instrument"))
        return "\n".join(lines)

    # ------------------------------------------------------------------ the web: pages and manuals

    def _get(self, url: str) -> bytes:
        from .. import profiles
        return (self.fetch_url or profiles.http_get)(url)

    def read_web_page(self, url: str, start: int = 0, max_chars: int = 12000) -> str:
        """A web page or a document on the web as text, for reading a maker's pages, a manual or documentation: from
        `start`, up to `max_chars` characters, and for a page the links on it, documents first. Nothing is kept."""
        from .. import profiles
        from ..autocard import page_links
        from ..literature import html_to_text
        url = (url or "").strip()
        if not self.literature.enabled:
            return "searching outside the lab (literature and web) is switched off in Settings"
        if not re.match(r"^https?://", url):
            return "give a web address (http:// or https://)"
        try:
            data = self._get(url)
        except Exception as e:
            return "could not read %s: %s" % (url, profiles._first_line(e))
        links: List[Tuple[str, str]] = []
        if data[:5] == b"%PDF-":
            try:
                pages = profiles.pdf_pages(data)
            except Exception as e:
                return "%s is a PDF Kelvin could not read: %s" % (url, profiles._first_line(e))
            text, kind = "\n\n".join("[page %d]\n%s" % (i + 1, p.strip()) for i, p in enumerate(pages)), \
                "a PDF of %d pages" % len(pages)
        else:
            page = data.decode("utf-8", errors="replace")
            text, kind, links = html_to_text(page), "a web page", page_links(page, url)
        try:
            start, max_chars = max(0, int(start)), max(1000, min(40000, int(max_chars)))
        except (TypeError, ValueError):
            start, max_chars = 0, 12000
        lines = ["%s: %s, %d characters%s" % (url, kind, len(text), ", from character %d" % start if start else ""),
                 text[start:start + max_chars].strip() or "(no text)"]
        if start + max_chars < len(text):
            lines.append("[more: read_web_page with start=%d]" % (start + max_chars))
        if links:
            lines.append("Links (documents first):\n" + "\n".join("- %s: %s" % (label or "(link)", u)
                                                                  for label, u in links[:40]))
        return "\n".join(lines)

    def save_manual(self, source: str, maker: str = "", model: str = "", address: str = "",
                    instrument: str = "") -> str:
        """Keep an instrument's manual: download it from its web address (or take a file on this computer), check that
        it names the model, and keep it in ~/Kelvin/manuals. For an instrument in the lab it goes into its folder
        (search_manual reads it); for one not added yet (its address), add_instrument puts it there, and draft_card
        writes the card from it (manual=<the kept file>)."""
        from .. import autocard, profiles
        from ..adapters import resource_name
        source = (source or "").strip().strip('"')
        if not source:
            return "give the manual's web address, or a file on this computer"
        if not re.match(r"^https?://", source) and Path(source).expanduser().is_dir():   # a folder: its manual
            folder = Path(source).expanduser()
            pdfs = sorted(folder.glob("*.pdf")) or sorted(folder.rglob("*.pdf"))[:40]
            if not pdfs:
                return "there is no PDF in %s: give the manual's file, or its web address" % folder
            if len(pdfs) > 1:
                return "%d PDFs in %s; name the manual's file: %s" % (len(pdfs), folder,
                                                                         ", ".join(p.name for p in pdfs[:20]))
            source = str(pdfs[0])
        if re.match(r"^https?://", source) and not self.literature.enabled:
            return "searching outside the lab (literature and web) is switched off in Settings"
        if not re.match(r"^https?://", source):   # a file here: what the file tools may read, no more
            refused = self._unreadable(source)
            if refused:
                return "not kept: %s" % refused
        if instrument and instrument not in self.lab.instruments:
            return "no instrument %r in this lab" % instrument
        try:
            m = autocard.manual_from(source, self._get)
        except Exception as e:
            return "could not get %s: %s" % (source, profiles._first_line(e))
        if m["kind"] not in ("pdf", "html"):
            return "%s is neither a PDF nor a web page" % source
        text = "\n".join(m["pages"])
        name = re.sub(r"[^A-Za-z0-9]+", "-", "%s %s" % (maker, model)).strip("-") or \
            re.sub(r"[^A-Za-z0-9]+", "-", Path(source.split("?")[0]).stem).strip("-") or "manual"
        folder = Path(self.home) / "manuals"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (name + (".pdf" if m["kind"] == "pdf" else ".html"))
        path.write_bytes(m["data"])
        what = "a PDF of %d pages" % len(m["pages"]) if m["kind"] == "pdf" else "a web page"
        lines = ["kept %s (%s) as %s" % (m["url"], what, path)]
        if model and not autocard.names_model(text, model):
            lines.append("It does not name the %s: check it is the right manual." % model)
        lines.append("It has a command reference (%d command lines)." % m["score"] if m["score"] >= 15 else
                     "It has little command syntax (%d lines): for a card, look for the programming or remote-control "
                     "manual too." % m["score"])
        url = m["url"] if re.match(r"^https?://", m["url"] or "") else ""
        if instrument:
            profiles.store_manual(self.home, instrument, self.lab.instruments[instrument].card, m["data"], url)
            lines.append("It is now %s's manual (search_manual reads it)." % instrument)
        elif address:
            self.manuals_found[resource_name(address)] = {"url": url, "data": m["data"], "kind": m["kind"]}
            lines.append("It goes into the instrument's folder when add_instrument adds %s." % address)
        if not instrument:
            lines.append("Next: draft_card %s with manual=%s, then try_card and add_instrument."
                         % (address or "<the instrument's address>", path))
        self.gate.log.write("manual_kept", by="agent", source=source, file=str(path), instrument=instrument or None,
                            address=address or None)
        return "\n".join(lines)

    # ------------------------------------------------------------------ what an instrument is (probe.py)

    def inspect_address(self, address: str) -> str:
        """What a network address answers: the ports instruments use, what each says (its *IDN? reply where it
        speaks SCPI, a web page's title, a greeting), the matching card and the address to use. Local networks only;
        an instrument already in the lab keeps its connection (only its web page is looked at). Behind a Prologix
        GPIB-ETHERNET (its port 1234 answers, or prologix://<address>): the instruments on its GPIB bus."""
        from .. import probe, prologix
        from ..adapters import resource_name
        from ..discovery import Found, identify, look_up, match_card
        if prologix.is_prologix(address):
            try:
                adapter = prologix.adapter_of(address)
            except ValueError as e:
                return str(e)
            if prologix.on_serial(adapter):   # a GPIB-USB's
                return self.behind_prologix(adapter)
        try:
            host, port = probe.host_of(address)
            ip = probe.local_ip(host)
        except ValueError as e:
            return str(e)
        if prologix.is_prologix(address) or port == prologix.PORT:
            return self.behind_prologix("%s:%d" % (ip, port or prologix.PORT))
        in_lab = {name: ic.address for name, ic in self.lab.config.instruments.items()
                  if probe.host_of(ic.address)[0] in (host, ip)}
        ports = [p for p in probe.PORTS if p[1] in ("http", "https")] if in_lab else None
        res = probe.inspect(address, ports)
        try:   # its MAC, from this computer's neighbour table, which the look just filled (an address on its networks)
            import ipaddress
            mac = probe.macs_on(probe.network_adapters(), [ipaddress.ip_network(ip)])[0].get(ip, ("", ""))[0]
        except Exception:
            mac = ""
        shown = ([ip] if ip != host else []) + (["MAC %s" % mac] if mac else [])
        lines = ["%s%s: %s" % (host, " (%s)" % ", ".join(shown) if shown else "",
                               "%d of the ports instruments use answer" % len(res["found"]) if res["found"] else
                               "nothing answers on the ports instruments use")]
        if in_lab:
            lines.append("In this lab already: %s; Kelvin left its connection alone and looked only at its web page."
                         % ", ".join("%s (%s)" % kv for kv in in_lab.items()))
        found_here = []
        for f in res["found"]:
            line = "- " + probe.what_answers(f, ip)
            resource = None
            if f.get("jsonrpc"):   # a controller with a JSON-RPC interface (attocube's eNSPIRE): its own address
                resource = "jsonrpc://%s:%d" % (ip, f["port"])
                idn = probe.rpc_identity(f)
                card = match_card(idn, self.lab.registry) if idn else None
                line += (" → card %s (%s): add_instrument %s" % (card.id, card.model, resource) if card else
                         " → no card fits it yet: write one (card_guide, JSON-RPC) and try_card it on %s" % resource)
                self.found_info[resource_name(resource)] = {"address": resource, "idn": idn,
                                                            "card_id": card.id if card else None,
                                                            "model": card.model if card else "",
                                                            "kind": card.kind if card else ""}
            elif (f.get("zmq") or {}).get("socket") in probe.ZMTP_ASKS:   # a ZeroMQ instrument that answers requests
                # (IDQ's Time Controllers): Kelvin's zmq:// connection reaches it (field report 2026-11-17)
                resource = "zmq://%s:%d" % (ip, f["port"])
                idn = str(f["zmq"].get("reply") or "")
                card = match_card(idn, self.lab.registry) if idn else None
                got = Found(resource, idn, card.id if card else None, card.model if card else "",
                            card.kind if card else "", "its ZeroMQ answer" if card else "no card fits it yet")
                if idn and card is None:   # the instrument collection may know it, and where its manual is
                    got = look_up(got, self.collection)
                line += (" → card %s (%s): add_instrument %s" % (card.id, card.model, resource) if card else
                         " → no card matches it yet%s: draft_card %s" % (
                             " (the instrument collection knows it as %s)" % got.collection if got.collection else "",
                             resource) if idn else
                         " → add_instrument %s with its card (find_card), or try_card one on it" % resource)
                self.found_info[resource_name(resource)] = dict(vars(got))
            elif f.get("idn"):
                resource = "TCPIP0::%s::%d::SOCKET" % (ip, f["port"])
                card = match_card(f["idn"], self.lab.registry)
                line += (" → card %s (%s): add_instrument %s" % (card.id, card.model, resource) if card else
                         " → no card matches it yet: draft_card %s" % resource)
            elif f["port"] in (111, 4880) and not in_lab:   # VXI-11 and HiSLIP speak through VISA
                candidate = "TCPIP0::%s::%s::INSTR" % (ip, "inst0" if f["port"] == 111 else "hislip0")
                try:
                    got = identify(candidate, self.lab.registry, timeout_ms=1500)
                except Exception:
                    got = None
                if got is not None and got.idn:
                    resource = candidate
                    line += "; answers %r there%s" % (got.idn[:100], " → card %s: add_instrument %s" % (
                        got.card_id, candidate) if got.card_id else " → no card matches it yet: draft_card %s"
                        % candidate)
            if resource:
                found_here.append(resource)
            lines.append(line)
        if res["lxi"]:
            lines.append("Its LXI identification: " + ", ".join("%s %s" % kv for kv in res["lxi"].items()))
        quiet = [str(p) for p in res["looked"] if p not in {f["port"] for f in res["found"]}]
        if quiet:
            lines.append("Closed or silent: " + ", ".join(quiet))
        if not res["found"]:
            lines.append("Check the address (the instrument's front panel or its maker's program shows it), that it "
                         "is switched on, and that this computer is on its network (connected_devices lists this "
                         "computer's networks). An instrument on a port of its own: inspect_address <address>:<port>.")
        if any(f["port"] == prologix.PORT for f in res["found"]):   # a GPIB-ETHERNET: who is on its GPIB bus
            lines.append(self.behind_prologix("%s:%d" % (ip, prologix.PORT)))
        for resource in found_here:
            if resource not in self.last_found:
                self.last_found.append(resource)   # found here: try_card and add_instrument may use it
        return "\n".join(lines)

    def find_on_network(self, network: str = "", mac: str = "") -> str:
        """Instruments on the local network: those that announce themselves (mDNS, as LXI instruments do, and a
        VXI-11 broadcast), and every address of this computer's networks (or the local range named) with a port open
        that instruments or their gateways use. A link-local network (169.254.x.x) is too wide to sweep: there the
        addresses in this computer's neighbour table and the cameras that answer GigE Vision's discovery are looked
        at instead, each on every port inspect_address knows. Each is asked who it is and matched to a card, and what
        answered is kept for try_card and add_instrument. Only looks: one connection per port, *IDN? only where
        instruments speak SCPI (as a ZeroMQ request where a port greets as ZeroMQ does); an instrument already in the
        lab is left alone. Each address is listed with its MAC address from this computer's neighbour table, which the
        sweep fills. mac (or a MAC given as network): the device with that MAC address, found in the table after the
        sweep, whatever address it took, and looked at on every port (a field report's IDQ Time Controller was
        configured as 169.254.220.105 and had taken 192.168.1.78, 2026-11-15)."""
        import concurrent.futures
        import ipaddress
        from .. import probe, prologix
        from ..adapters import AdapterError, resource_name
        from ..discovery import Found, identify, look_up, match_card, scan_prologix
        from ..survey import network_adverts
        wanted = probe.mac_of(mac) if str(mac or "").strip() else None
        if str(mac or "").strip() and wanted is None:
            return "%r is not a MAC address: give it as 70-B3-D5-65-78-CF or 70:b3:d5:65:78:cf" % mac
        if wanted is None and probe.mac_of(network):   # a MAC given as the network: this computer's networks, swept
            wanted, network = probe.mac_of(network), ""
        adapters = probe.network_adapters()
        try:
            nets, notes = probe.sweep_networks(network, adapters)
        except ValueError as e:
            return str(e)
        in_lab: Dict[str, str] = {}   # the lab's instruments on the network: host -> name
        for name, ic in self.lab.config.instruments.items():
            address = ic.address.strip()
            if address.upper().startswith("TCPIP") or ("://" in address and not address.startswith(
                    ("sim://", "serial://", "lib://", "uvc://", "genicam://"))):
                host = probe.host_of(address)[0]
                if "." in host or ":" in host:   # an address or a host name, not a VISA board number
                    in_lab.setdefault(host, name)
        found: Dict[str, List[Found]] = {}   # host -> the instruments that said who they are there

        def keep(host: str, got: Found) -> None:
            found.setdefault(host, []).append(got)
            self.found_info[resource_name(got.address)] = {"address": got.address, "idn": got.idn,
                                                           "card_id": got.card_id, "model": got.model, "kind": got.kind}
            if got.address not in self.last_found:
                self.last_found.append(got.address)   # found here: try_card and add_instrument may use it

        self.busy = "looking for instruments on the network"
        try:
            adverts, problems = ([], []) if network else network_adverts()
            skip = set(in_lab) | {a["address"] for a in adapters}
            near = probe.look_on_link_local([] if network else adapters, skip)   # not swept: its neighbours, cameras
            problems = problems + near["problems"]
            ports: Dict[str, List[int]] = {ip: [] for ip in near["hosts"]}   # first: few, and each looked at fully
            ports.update(probe.sweep(nets, skip=skip))
            # this computer's neighbour table, which the sweep's connections filled: each address's MAC
            macs, unread = probe.macs_on(adapters, nets) if nets else ({}, [])
            problems += unread
            for ip, got in near["macs"].items():
                macs.setdefault(ip, got)
            at = sorted((ip for ip, (m, _) in macs.items() if m == wanted), key=ipaddress.ip_address) \
                if wanted else []
            if at:   # the device asked for by its MAC: first, and looked at on every port
                ports = dict([(ip, []) for ip in at if ip not in skip] + [(ip, p) for ip, p in ports.items()
                                                                           if ip not in at])
            hosts = list(ports)[:probe.MAX_IDENTIFIED]
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                said = dict(zip(hosts, pool.map(lambda ip: probe.identify_host(ip, ports[ip]) if ports[ip] else
                                                probe.inspect(ip), hosts)))
            visa = [(r, probe.host_of(r)[0]) for r, _ in adverts if probe.host_of(r)[0] not in in_lab]
            gpib: List[str] = []   # Prologix GPIB-ETHERNETs: who is on the GPIB bus behind each
            for ip in hosts:
                for f in said[ip]["found"]:
                    if f.get("jsonrpc"):   # a controller with a JSON-RPC interface (attocube's eNSPIRE)
                        idn = probe.rpc_identity(f)
                        card = match_card(idn, self.lab.registry) if idn else None
                        if idn:   # one that said what it is; another is told as what_answers says it
                            keep(ip, Found("jsonrpc://%s:%d" % (ip, f["port"]), idn, card.id if card else None,
                                           card.model if card else "", card.kind if card else "",
                                           "its JSON-RPC answer" if card else "no card fits it yet"))
                    elif (f.get("zmq") or {}).get("socket") in probe.ZMTP_ASKS:   # a ZeroMQ instrument (IDQ's Time
                        # Controllers): Kelvin's zmq:// connection reaches it (field report 2026-11-17)
                        address = "zmq://%s:%d" % (ip, f["port"])
                        idn = str(f["zmq"].get("reply") or "")
                        if idn:   # one that said who it is; another is told as what_answers says it, its address kept
                            card = match_card(idn, self.lab.registry)
                            got = Found(address, idn, card.id if card else None, card.model if card else "",
                                        card.kind if card else "", "its ZeroMQ answer")
                            keep(ip, got if card else look_up(got, self.collection))
                        elif address not in self.last_found:
                            self.last_found.append(address)   # found here: try_card and add_instrument may use it
                    elif f.get("idn"):
                        card = match_card(f["idn"], self.lab.registry)
                        got = Found("TCPIP0::%s::%d::SOCKET" % (ip, f["port"]), f["idn"], card.id if card else None,
                                    card.model if card else "", card.kind if card else "", "identity reply")
                        keep(ip, got if card else look_up(got, self.collection))
                    elif f["port"] in (111, 4880) and all(host != ip for _, host in visa):
                        visa.append(("TCPIP0::%s::%s::INSTR" % (ip, "inst0" if f["port"] == 111 else "hislip0"), ip))
                    elif f["port"] == prologix.PORT:
                        gpib.append(ip)
            for resource, host in visa[:8]:   # VXI-11 and HiSLIP answer through VISA, one at a time
                if host in found:
                    continue   # it said who it is on a socket already
                try:
                    got = identify(resource, self.lab.registry, timeout_ms=1500, catalog=self.collection)
                except Exception:
                    continue
                if got.idn:
                    keep(host, got)
            listed = {resource_name(ic.address): n for n, ic in self.lab.config.instruments.items()}
            for ip in gpib:   # each GPIB address asked in turn: about 12 s an adapter, one adapter at a time
                self.busy = "asking who is behind the Prologix at %s" % ip
                try:
                    behind, _ = scan_prologix("%s:%d" % (ip, prologix.PORT), self.lab.registry, listed,
                                              catalog=self.collection)
                except (AdapterError, OSError):
                    continue   # no Prologix after all (it didn't answer ++ver), or another program has it
                for got in behind:
                    if got.idn and not got.in_lab:
                        keep(ip, got)
        finally:
            self.busy = None

        def order(host: str) -> Tuple[int, int, str]:
            try:
                return 0, int(ipaddress.ip_address(host)), ""
            except ValueError:
                return 1, 0, host

        everyone = sorted(set(hosts) | set(found), key=order)
        where = ["%s (ports %s)" % (", ".join(map(str, nets)), " ".join(map(str, probe.SWEEP_PORTS)))] if nets else []
        where += ["the link-local %s (%s) without sweeping" % (a["network"], a["name"]) for a in near["looked"]]
        lines = ["%s%s: %s" % (
            "Looked on " + ", ".join(where) if where else "Swept no network",
            "" if network else " and for instruments that announce themselves",
            "%d address%s answered" % (len(everyone), "" if len(everyone) == 1 else "es") if everyone else
            "nothing answered")]
        if wanted:
            lab_at = ["%s, in this lab already as %s: left alone" % (ip, in_lab[ip]) for ip in at if ip in in_lab]
            lines.append(("MAC %s is %s, in this computer's neighbour table after the sweep%s" % (
                wanted, ", ".join(lab_at + ["%s (on %s)" % (ip, macs[ip][1]) for ip in at if ip not in in_lab]),
                ": looked at on every port below" if any(ip not in in_lab for ip in at) else "")) if at else
                ("No address on %s has MAC %s in this computer's neighbour table after the sweep: the device is off, "
                 "on a network this computer has no address on (a cable straight to it needs one on its network: the "
                 "address it was set to says which, 169.254.x.x a link-local one), or behind a router, whose own MAC "
                 "stands for what is behind it" % (", ".join(map(str, nets)) + "".join(
                     ", the link-local %s" % a["network"] for a in near["looked"]) or "no network", wanted)))
        for host in everyone:
            seen = said.get(host) or {"found": [], "lxi": {}}
            bits = [probe.gige_line(c) for c in near["cameras"] if c["ip"] == host]
            bits += [probe.what_answers(f, host) for f in seen["found"]   # what said who it is is listed below
                     if not f.get("idn") and not f.get("device") and not (f.get("zmq") or {}).get("reply")]
            if seen["lxi"]:
                bits.append("LXI identification: " + ", ".join("%s %s" % kv for kv in seen["lxi"].items()))
            for got in found.get(host, []):
                bits.append("%s answers %r → %s" % (got.address, got.idn[:100], (
                    "card %s (%s): add_instrument %s" % (got.card_id, got.model, got.address) if got.card_id else
                    "no card yet%s: draft_card %s" % (" (the instrument collection knows it as %s)" % got.collection
                                                      if got.collection else "", got.address))))
            for f in seen["found"]:   # a gateway: the address to try a card on
                gate = {502: "modbus://%s?unit=1", 4001: "TCPIP0::%s::4001::SOCKET",
                        10001: "TCPIP0::%s::10001::SOCKET"}.get(f["port"])
                if gate and gate % host not in self.last_found:
                    self.last_found.append(gate % host)
            line = "- %s: %s" % (host, "; ".join(bits) or (
                "ports %s open" % ", ".join(map(str, ports[host])) if ports.get(host) else
                "%s; answers none of the ports instruments use" % near["hosts"].get(host, "found")))
            if host in macs and "MAC " not in line:   # who it is when its address changes (DHCP, a reset)
                line += "; MAC %s" % macs[host][0]
            lines.append(line)
        lines += ["- " + probe.gige_line(c) for c in near["cameras"] if c["ip"] not in everyone]   # off its network
        if len(ports) > len(hosts):
            lines.append("Also answered, not asked who they are: " + ", ".join(list(ports)[len(hosts):]))
        if in_lab:
            lines.append("In the lab already, left alone: " + ", ".join("%s (%s)" % (n, h) for h, n in in_lab.items()))
        lines += notes + problems
        if not everyone and not near["cameras"]:
            lines.append("Check that the instrument is switched on, on one of this computer's networks "
                         "(connected_devices lists them), with its network interface on (often a front-panel "
                         "setting); or give its address, from its front panel, to inspect_address.")
        self.gate.log.write("network_search", by="agent", mac=wanted or None,
                            networks=[str(n) for n in nets] + [a["network"] for a in near["looked"]] or None,
                            answered=everyone or None, found=[g.address for h in everyone for g in found.get(h, [])]
                            or None, cameras=[" ".join(x for x in (c["maker"], c["model"], c["serial"]) if x)
                                              for c in near["cameras"]] or None)
        return "\n".join(lines)

    def behind_prologix(self, adapter: str) -> str:
        """The instruments on the GPIB bus behind a Prologix adapter (a GPIB-ETHERNET's host[:port], a GPIB-USB's
        serial port): each GPIB address asked who it is (++addr, then *IDN?) and matched to a card, kept for try_card
        and add_instrument. An instrument already in the lab is left alone."""
        from .. import prologix
        from ..adapters import AdapterError, resource_name
        from ..discovery import scan_prologix

        asked = self.gate.stop_generation

        def run() -> str:
            in_lab = {resource_name(ic.address): name for name, ic in self.lab.config.instruments.items()}
            try:   # on a thread of its own (_aside): an adapter whose link hangs never holds the lab, nor a Stop
                found, words = self._aside("the look behind %s" % adapter, lambda step: scan_prologix(
                    adapter, self.lab.registry, in_lab, catalog=self.collection), stall_s=90.0, since=asked)
            except (AdapterError, OSError) as e:
                return str(e).splitlines()[0] if str(e) else "the Prologix %s could not be asked" % adapter
            lines = ["%s: %s" % (words, "each GPIB address from 1 to 30 asked who it is" if found else
                                 "nothing on its GPIB bus answered *IDN? (addresses 1 to 30). Check that the instruments "
                                 "are switched on and cabled; one that doesn't know *IDN? is added by its address and "
                                 "card: add_instrument prologix://%s/<its GPIB address> with card"
                                 % prologix.shown(prologix.adapter_of(adapter)))]
            for f in found:
                lines.append("- %s%s" % (f.line(), "" if f.in_lab else ": add_instrument %s" % f.address if f.card_id
                                         else ": draft_card %s" % f.address if f.idn else ""))
                if f.in_lab:
                    continue
                self.found_info[resource_name(f.address)] = dict(vars(f))
                if f.address not in self.last_found:
                    self.last_found.append(f.address)   # found here: try_card and add_instrument may use it
            return "\n".join(lines)
        return self._do("looking behind the Prologix adapter %s" % adapter, run)

    def inspect_serial(self, port: str, query: str = "*IDN?", baud: int = 0) -> str:
        """What an instrument on a serial port is: what it sends by itself (some stream readings), then its answer
        to an identity query at the speeds and framings instruments use (or the one the manual gives). Only listens
        and asks that query; a port an instrument of the lab uses is left alone."""
        from .. import probe
        from ..adapters import resource_name
        from ..discovery import match_card
        m = re.match(r"^(?:serial://)?(COM\d+|/dev/\S+)$", port.strip(), re.I) or \
            re.match(r"^ASRL(\d+)::INSTR$", port.strip(), re.I)
        if not m:
            return "%r is not a serial port (COM5, /dev/ttyUSB0)" % port
        name = m.group(1) if not m.group(1).isdigit() else "COM" + m.group(1)
        address = "serial://" + name
        for inst, ic in self.lab.config.instruments.items():
            if resource_name(ic.address) == resource_name(address):
                return "%s is %s's, in the lab: Kelvin leaves its connection alone" % (name, inst)
        query = (query or "*IDN?").strip()
        # one query, as a manual gives it (*IDN?, ID?, ?ID, SYST:VERS?): no second command after a ; or a line
        # break, no spaces (a value), nothing for a Prologix adapter (++addr): those once went out with no gate
        if "?" not in query or not re.fullmatch(r"\??\*?[A-Za-z][A-Za-z0-9_:.*]{0,30}\??", query):
            return ("only an identity query (with a ?, as the manual gives it: one word, nothing after it) is sent "
                    "to an instrument Kelvin doesn't know")
        if self._take_lab() is not None:   # one thing at a time on the ports, never waiting out a run
            return self._busy_answer()
        self.gate.log.write("inspect_serial", by=self.gate._who(), port=name, query=query, baud=baud or None)
        try:   # on a thread of its own: a USB-serial adapter's driver that never returns can't hold the lab (_aside)
            res = self._aside("the look at %s" % name, lambda step: probe.inspect_serial(
                name, query, [baud] if baud else None), stall_s=90.0)
        except Exception as e:
            return "%s: %s" % (name, str(e).splitlines()[0][:300] if str(e) else type(e).__name__)
        finally:
            self.lock.release()
        if res.get("error"):   # with the program that has it open, where Kelvin can see it (field report 2026-11-15)
            from .. import portholders
            held = portholders.who_has(name, res["error"])[2:]   # "COM11 is open in ...", or where to look
            if "is open in" in held:
                held += ": close it there first"
            return "could not open %s: %s (%s)" % (name, res["error"], held or "another program may have it open")
        lines = []
        for speed, text in res["streams"]:
            lines.append("%s sends by itself at %d baud, 8N1: %r (an instrument that streams its readings)"
                         % (name, speed, text))
        a = res["answer"]
        if a is None:
            lines.append("nothing answered %s at %s, 8N1, 7O1 or 7E1 (%d tries). Check its cable (a null-modem one?) "
                         "and that it is switched on; its manual gives its speed and its identity query (query=)"
                         % (query, "%d baud" % baud if baud else "1200 to 115200 baud", res["tried"]))
            return "\n".join(lines)
        settings = {"baud_rate": a["baud"], "data_bits": a["data_bits"], "parity": a["parity"], "stop_bits": 1,
                    "read_termination": a["ending"], "write_termination": "\r\n"}
        if a["echo"]:
            settings["echo"] = True
        card = match_card(a["reply"], self.lab.registry)
        framing = "%d%s1" % (a["data_bits"], a["parity"][0].upper())
        lines.append("%s answers %s at %d baud, %s%s: %r → %s" % (
            name, query, a["baud"], framing, " (it echoes each command)" if a["echo"] else "", a["reply"],
            "card %s (%s): add_instrument %s" % (card.id, card.model, address) if card else
            "no card matches it yet: draft_card %s, then add_instrument with connection %s" % (address, settings)))
        if address not in self.last_found:
            self.last_found.append(address)   # found here: try_card and add_instrument may use it
        self.found_info[resource_name(address)] = {"address": address, "idn": a["reply"], "serial": settings,
                                                   "card_id": card.id if card else None,
                                                   "model": card.model if card else "", "kind": card.kind if card else ""}
        return "\n".join(lines)

    def connected_devices(self) -> str:
        """Everything plugged into this computer: USB devices (with what each calls itself and its driver, also
        those no driver claims), serial ports, and the networks this computer is on. Each serial port says whose in
        the lab it is and which program has it open (portholders; the field report of 2026-11-15 had a port that
        CoboltMonitor.exe held, and only the port was shown); a light source the lab doesn't have says so, with how to
        bring it in (Kelvin sees nothing of one outside the lab); and the programs with VISA loaded, one of which may
        hold an instrument's VISA session. A USB device not in the lab says what its USB ID names (_usb_said)."""
        from .. import portholders, probe
        from ..scriptrun import bring_in, lab_name, port_device
        ports, devices = probe.serial_ports(), probe.usb_devices()
        # who holds each port for sure; one whose port couldn't be asked (a read waiting on it) is said apart, below:
        # it holds one of them, not every one nobody else does
        held = portholders.holders_of([p["port"] for p in ports], likely=False) if ports else {}
        notes = {}   # each port: whose in the lab, and who has it open
        for p in ports:
            ours = lab_name(self.lab, p["port"])
            notes[p["port"]] = "; ".join(([("the lab's %s" % ours)] if ours else []) + (
                ["open in " + ", ".join("%s, process %d%s" % ("Kelvin itself" if h["kelvin"] else h["name"] or
                                                              "a program", h["pid"], portholders.stuck(h))
                                        for h in held.get(p["port"]) or [])]
                if held.get(p["port"]) else []))

        def light(p: Dict[str, Any], more: List[Any]) -> List[str]:
            device = port_device(self.lab, p["port"], listed=p, more=more)
            if device is None or not device["light"] or lab_name(self.lab, p["port"]):
                return []
            return ["  %s: a light source not in this lab (%s): Kelvin doesn't see whether it emits, nor at what "
                    "power. Add it first: %s. Kelvin then reads it, and every change to its output asks a person until "
                    "they have reviewed its limits" % (p["port"], device["light"], bring_in(device))]
        lines = ["USB devices:" if devices else "No USB devices (or this computer doesn't say)."]
        plain = [d for d in devices if probe.ordinary(d)]
        for d in devices:
            if d not in plain:
                lines.append("- " + probe.usb_line(d, ports, notes) + self._usb_said(d, ports))
                for p in probe.usb_ports(d, ports):
                    lines += light(p, list(d["names"]) + [d["maker"]])
        if plain:
            lines.append("- also: " + ", ".join((d["names"] or ["?"])[0] for d in plain))
        usb_ports = {p["port"] for p in ports if p.get("vid") is not None}
        other = [p for p in ports if p["port"] not in usb_ports]
        if other:
            lines.append("Serial ports (not USB): " + ", ".join(
                "%s (%s)" % (p["port"], "; ".join(x for x in (p["description"], notes.get(p["port"])) if x))
                if p["description"] or notes.get(p["port"]) else p["port"] for p in other))
            for p in other:
                lines += light(p, [])
        waiting = portholders.waiting() if ports else []
        if waiting:
            lines.append("Also holding a serial port whose name Kelvin couldn't ask (a read is waiting on it): "
                         + portholders.named(waiting))
        users = portholders.visa_users()
        if users:
            lines.append("Programs with VISA loaded (one may hold an instrument's VISA session): "
                         + portholders.named(users))
        nets = probe.network_adapters()
        if nets:
            lines.append("Networks this computer is on: " + "; ".join(
                "%s %s (this computer %s)%s" % (n["name"], n["network"], n["address"],
                                                ", link-local: instruments that fall back to 169.254.x.x" if
                                                n["link_local"] else "") for n in nets))
        lines.append("An instrument here that scan_instruments doesn't find: its maker (installed_software, or "
                     "web_search for its USB ID), then what it needs (install_for_instrument) and its card "
                     "(draft_card). On a network: inspect_address.")
        return "\n".join(lines)

    def _usb_said(self, d: Dict[str, Any], ports: List[Dict[str, Any]]) -> str:
        """What a USB device's ID names (discovery.by_usb: Kelvin's card for it, the instrument collection's entry,
        or its maker with the collection's instruments it may be; a USB-serial chip's names nothing; else how to look
        it up), for its line in connected_devices: "; ..." or "". Nothing for one of the lab's own instruments: on a
        serial port of the lab's, or at a VISA USB address of the lab's with its IDs (and its serial number, where
        both say one)."""
        from .. import probe, usbids
        from ..adapters import resource_name
        from ..discovery import by_usb, usb_words
        from ..scriptrun import lab_name
        if d.get("vid") is None or d.get("pid") is None:
            return ""
        ids = "%04x:%04x" % (d["vid"], d["pid"])
        if any(lab_name(self.lab, p["port"]) for p in probe.usb_ports(d, ports)):
            return ""
        for ic in self.lab.config.instruments.values():
            address = resource_name(str(ic.address or ""))
            parts = address.split("::")
            serial = parts[3] if len(parts) > 4 else ""
            if usbids.from_visa(address) == ids and (not serial or not d.get("serial")
                                                     or serial.lower() == str(d["serial"]).lower()):
                return ""
        said = usb_words(by_usb(ids, self.lab.registry, self.collection, d.get("names") or ()), look_up=True)
        return "; " + said if said else ""

    def installed_software(self, query: str = "") -> str:
        """Programs and drivers installed on this computer: those whose name or maker holds the query, or with no
        query the ones that look like instrument makers' software, drivers and Pythons."""
        from .. import probe
        found = probe.programs(query)
        if not found:
            return ("nothing installed matches %r" % query if query else
                    "no instrument makers' software found among the installed programs")
        lines = ["%s%s%s%s" % (p["name"], " " + p["version"] if p["version"] and p["version"] not in p["name"] else "",
                               " (%s)" % p["publisher"] if p["publisher"] else "",
                               " in " + p["location"] if p["location"] else "") for p in found[:60]]
        if len(found) > 60:
            lines.append("... and %d more: name a maker or program" % (len(found) - 60))
        lines.append("find_maker_files finds a program's examples, SDK folders and libraries.")
        return "\n".join(lines)

    def find_maker_files(self, query: str) -> str:
        """Files and folders named like the query in the makers' install folders (Program Files, ProgramData, Public
        Documents; /Applications, /Library, /opt), Kelvin's own environments (a maker's package Kelvin installed: field
        report 2026-12-09, where MultiPyVu wasn't found) and this person's Documents: a maker's examples, its SDK's
        Python package, its DLL, a program's saved work."""
        from .. import envs, probe
        roots = probe.search_roots()
        mine = envs.root(self.home) / "env"
        if mine.is_dir():   # before Documents, the last: makers' own folders first
            roots.insert(max(0, len(roots) - 1), mine)
        hits = probe.find_files(query, roots=roots)
        if not hits:
            return "nothing named like %r in %s" % (query, ", ".join(str(r) for r in roots))
        lines = ["%s (%s)" % h for h in hits]
        lines.append("read_examples reads a folder of examples; install_for_instrument with files installs an SDK's "
                     "Python package or keeps a DLL in an environment.")
        return "\n".join(lines)

    # ------------------------------------------------------------------ what an instrument needs on this computer

    def environments(self) -> str:
        """Kelvin's instrument environments on this computer (envs.py): their Python, packages and files."""
        from .. import envs
        found = envs.listing(self.home)
        if not found:
            return ("no instrument environments yet: install_for_instrument makes one when an instrument needs its "
                    "maker's Python package or files")
        lines = []
        for rec in found:
            pkgs = ", ".join("%s %s" % kv for kv in sorted(rec.get("packages", {}).items())) or "no packages"
            lines.append("%s: Python %s (%d-bit); %s%s%s" % (
                rec["name"], rec.get("python"), rec.get("bits", 64), pkgs,
                "; files: " + ", ".join(rec["files"]) if rec.get("files") else "",
                "; for " + ", ".join(rec["for"]) if rec.get("for") else ""))
        uv = envs.uv_path(self.home)
        lines.append("(uv: %s) A library card uses one with lib://<address>?env=<name>; Kelvin's built-in drivers use "
                     "%r." % (uv or "not here yet", envs.DRIVERS))
        if envs.redirection_guard():   # what made uv fail with os error 448 (field report 2026-11-17)
            lines.append("Windows' RedirectionGuard is on in this Kelvin (the installer that started it passed it on), "
                         "and every program Kelvin starts has it: Windows refuses them the links a program made, so uv "
                         "may fail with os error 448. Kelvin names its Pythons around uv's links; if it still fails, "
                         "the person closes Kelvin and starts it again from the Start menu or its desktop shortcut.")
        return "\n".join(lines)

    def install_for_instrument(self, env: str, packages: Optional[List[str]] = None, python: str = "", bits: int = 64,
                               files: str = "", why: str = "", by: str = "agent") -> str:
        """Install what an instrument needs on this computer, in one of Kelvin's environments (envs.py): its maker's
        Python packages from PyPI, at the version the instrument needs, and its own files (a folder or a download).
        It drives nothing, so Kelvin approves it itself, in the chat with what, which version and from where; a person
        answers after the chat read text from the web, or a script's output (gate.auto_simple)."""
        from .. import envs, profiles
        from ..gate import ApprovalRequest
        packages = [str(p).strip() for p in (packages or []) if str(p).strip()]
        try:
            envs.env_dir(env, self.home)
        except ValueError as e:
            return str(e)
        if not packages and not files:
            return "say which packages (pip names, with a version if it must match) or which files to install"
        if bits not in (32, 64):
            return "bits is 32 or 64"
        if len(packages) > 12:
            return "at most 12 packages at a time"
        # each as uv gets it, written plainly (numpy>=2.1,<2.3); an option, a URL, a path or a line break is refused
        bad = [why for why in (envs.not_a_package(p) for p in packages) if why]
        if bad:
            return ("not package names: %s. A package from PyPI is its name, with extras in [ ] and the versions it "
                    "may have if they matter: qick, qick==0.2.436, numpy>=2.1,<2.3, qick[full]; a maker's file or "
                    "folder goes in files" % "; ".join(bad))
        packages = [envs.requirement(p) for p in packages]
        if not self.literature.enabled and (packages or re.match(r"^https?://", files or "")):
            return "searching outside the lab (literature and web) is switched off in Settings, so Kelvin downloads nothing"
        rec = envs.info(env, self.home)
        app_version, app_bits = envs.app_python()
        if rec is not None and ((python and python != rec.get("python")) or bits != rec.get("bits", 64)):
            return ("environment %s has Python %s (%d-bit): name another environment for Python %s (%d-bit)"
                    % (env, rec.get("python"), rec.get("bits", 64), python or app_version, bits))
        if env == envs.DRIVERS and (python and python != app_version or bits != app_bits):
            return ("%s is for Kelvin's built-in drivers and has Kelvin's own Python (%s, %d-bit); a library that needs "
                    "another goes in an environment of its own" % (envs.DRIVERS, app_version, app_bits))
        items = []
        if envs.uv_path(self.home) is None:
            items.append("uv, Astral's Python installer (about 20 MB), from its GitHub release (github.com/astral-sh/uv), "
                         "checked against its published SHA-256; once, kept in %s" % (Path(self.home) / "tools"))
        if rec is None:
            items.append("a new environment %s in %s, with its own Python %s (%d-bit), which uv downloads if this "
                         "computer has none (30 to 40 MB)" % (env, envs.env_dir(env, self.home), python or app_version, bits))
        for spec in packages:
            try:
                meta = envs.pypi(spec, self._get)
            except LookupError as e:
                return "%s: check the package's name in the maker's instructions" % e
            except Exception as e:
                return "could not look up %s on PyPI: %s" % (spec, profiles._first_line(e))
            items.append("%s from PyPI (%s; latest %s)%s%s" % (spec, meta["name"], meta["version"],
                                                               ": " + meta["summary"] if meta["summary"] else "",
                                                               " — " + meta["home"] if meta["home"] else ""))
        if files and not re.match(r"^https?://", files) and not Path(files).expanduser().exists():
            return "there is no file or folder %s on this computer" % files
        if files:
            items.append("the maker's files from %s, kept in the environment (a Python package among them is "
                         "installed)" % files)
        request = ApprovalRequest("Install on this computer%s?" % (" for " + why if why else ""), items)
        # the lab's rule: only driving the sample waits for a person (an install asked every time: user, 2026-11-01);
        # the Lab panel's Install button is a person's yes already
        if not by.startswith("human") and not self.gate.auto_simple(request, "installing a maker's package drives "
                                                                              "nothing") \
                and not self.gate.ask(request):
            return "declined: nothing installed%s" % asked_because(request)   # and why a person was asked
        try:
            if envs.uv_path(self.home) is None:
                envs.fetch_uv(self.home, self._get)
            if rec is None:
                rec = envs.create(env, python, bits, self.home, why=why)
            elif why and why not in rec.get("for", []):
                rec.setdefault("for", []).append(why)
                envs._save(rec, self.home)
            if packages:
                rec = envs.install(env, packages, self.home)
            if files:
                rec = envs.info(env, self.home) or rec
                kept = self._fetch_files(env, files)
                rec = envs.info(env, self.home) or rec
        except Exception as e:   # uv's whole reason (envs._said, which bounds it): cut at 200, it lost the versions
            said = profiles._first_line(e, 20000)   # that clash; at 400, why Windows refused it (2026-11-17)
            self.gate.log.write("install_failed", by=by, env=env, packages=packages, files=files or None, error=said)
            return "could not install: %s" % said
        if env == envs.DRIVERS:
            envs.attach(env, self.home)
        self.gate.log.write("installed", by=by, env=env, packages=packages, files=files or None, why=why or None)
        got = ", ".join("%s %s" % (base, rec["packages"].get(envs.base_name(base), "?"))
                        for base in [envs.base_name(p) for p in packages])
        names = {envs.base_name(p).lower() for p in packages}
        waiting = [n for n, why in self.lab.unavailable.items()   # the instruments it was missing for
                   if (envs.needed(why) or {}).get("env") == env and names >= {envs.base_name(p).lower() for p in
                                                                             envs.needed(why)["packages"]}]
        connected = [self.reconnect_instrument(n, by) for n in waiting]
        return ("installed in environment %s (Python %s, %d-bit)%s%s. %s%s"
                % (env, rec.get("python"), rec.get("bits", 64), ": " + got if got else "",
                   "; files in %s" % kept if files else "",
                   "Kelvin's built-in drivers use it now." if env == envs.DRIVERS else
                   "A library card uses it with lib://<address>?env=%s." % env,
                   "".join(" " + c for c in connected)))

    def do_action(self, instrument: str, action: str) -> str:
        """One of an instrument's named actions (its card's actions: trigger, arm, fire a burst). One that drives the
        sample asks the person first."""
        def run() -> str:
            return self.gate.act(instrument, action).message
        return self._do("%s.%s" % (instrument, action), run, stoppable=True, uses=[instrument])

    def connect_pending(self, progress: Optional[Callable[[str, int, int], None]] = None) -> Dict[str, Any]:
        """Connect the instruments of a lab Kelvin opened before connecting them (open_home_lab connect=False), one
        at a time, holding the lab for each only: a request for one already connected doesn't wait for the rest. One
        that can't be connected is set aside with why, as at any start; so is one whose driver doesn't finish opening
        in time (lab.open_deadline), and the rest are connected all the same. A person may switch one off while it
        connects (switch_instrument waits for nothing then). progress(name, i, n) before each, and progress(name, i, n,
        waiting) for one that waits for the work under way.
        Work that has the lab meanwhile (a run started on the instruments already connected) never holds the rest up
        for its whole length: each waits CONNECT_WAIT_S for the lab, then one that work doesn't use, nor its GPIB bus,
        is connected beside it under its own lock; the others wait for it, and say so ("waiting for the running plan
        ..."), then connect as soon as it lets them."""
        lab = self.lab
        names = lab.connecting
        started = time.time()
        done: List[str] = []
        left, told = list(names), set()
        while left:
            waiting: List[str] = []
            for name in left:
                if self.lab is not lab:   # a person switched labs meanwhile
                    break
                if name not in lab.connecting:   # a person switched it off meanwhile (or it connected another way)
                    continue
                i = names.index(name)
                if progress is not None and name not in told:
                    told.add(name)
                    progress(name, i, len(names))
                what = self._connect_one(lab, name, done)
                if what is None:
                    continue
                waiting.append(name)
                lab.connecting_waits(name, what)   # the Lab panel and the agent say what it waits for
                if progress is not None:
                    try:
                        progress(name, i, len(names), what)
                    except TypeError:   # a progress that takes no reason
                        pass
            if self.lab is not lab:
                break
            left = waiting
        got = self.lock.acquire(timeout=CONNECT_WAIT_S)   # the lab, if it is free: a run may have it for hours
        try:
            if got:   # the mounted device's protection held again, its caps written now if they can be
                self._apply_protection(recheck=True)
                self._caps_if_waiting()
            else:   # a run has the lab: holding the protection again clears its limits first, never beside work that
                # sets values against them; they hold for these instruments already (set as the lab opened, kept by a
                # reconnect), and the caps are written into the instruments when Kelvin is next idle
                self.caps_waiting = bool(self.sample_held().get("protection"))
            self._look_after(started, also=done)
        finally:
            if got:
                self.lock.release()
        missing = {n: why for n, why in lab.unavailable.items() if n in names}
        self.gate.log.write("lab_connected", lab=lab.config.name, instruments=done, not_connected=missing or None)
        return {"connected": done, "not_connected": missing}

    def _connect_one(self, lab: Lab, name: str, done: List[str]) -> Optional[str]:
        """One instrument of a lab opened before connecting (connect_pending): with the lab, if it comes free within
        CONNECT_WAIT_S; else beside the work that has it, under the instrument's own lock, when that work uses
        neither the instrument nor its GPIB bus. None once it is connected (added to done) or set aside with why;
        else what it waits for, in words."""
        from ..adapters import bus_of
        if self.lock.acquire(timeout=CONNECT_WAIT_S, names=[name]):
            try:
                if self.lab is not lab or name not in lab.connecting:   # checked again with the lab
                    return None
                before, self.busy = self._busy, "connecting %s" % name
                try:
                    lab.reconnect(name)
                    done.append(name)
                except Exception:
                    pass   # set aside with why: the Lab panel says it (and offers the install a missing package needs)
                finally:
                    self.busy = before
                return None
            finally:
                self.lock.release()
        inst = lab.instruments.get(name)
        bus = bus_of(inst.config.address) if inst is not None else None
        buses = self._busy_buses()
        if inst is not None and not self.lock.holds(name) and not (bus and (buses is None or bus in buses)):
            with self.lock.reading(name, CONNECT_WAIT_S) as why:
                if why is None:
                    if self.lab is lab and name in lab.connecting:
                        try:
                            lab.reconnect(name)
                            done.append(name)
                        except Exception:
                            pass
                    return None
        return self.held_by()

    def reconnect_instrument(self, name: str, by: str = "agent") -> str:
        """Connect an instrument of the lab that could not be connected, once what stopped it is fixed (a package
        installed, the instrument switched on or plugged in), with its card as it is on disk now: a card fixed since
        it connected is used from now on (lab.Lab.reconnect). Connecting changes nothing on it. One that counts as
        connected is asked all the same, never answered "connected" unchecked: a connection that ended by itself (a
        camera's helper), a session that died (a power cycle, a replug) or one out of step is made anew, and it is
        asked who it is (review of 0.3.45, 4.3: it said "connected" of a dead session, and of a camera whose helper
        had ended)."""
        from ..homelab import card_now
        inst = self.lab.instruments.get(name)
        if inst is None:
            return "no instrument %r (have: %s)" % (name, ", ".join(self.lab.instruments))
        try:
            card = card_now(self.lab, name, self.home, self.collection)
        except ValueError as e:   # the card is gone, or no longer fits the lab config: the instrument keeps its own
            return "%s keeps the card it connected with: %s" % (name, e)
        if not inst.enabled and not inst.unavailable:
            news = self.lab.reconnect(name, card)
            return "%s is disconnected from Kelvin in the Lab panel: ask_to_switch_on asks the person%s" % (
                name, " (it will use %s)" % news if news else "")

        def run() -> str:   # one change to the lab, as any other: behind a run it says so rather than wait it out
            was = inst.enabled and inst.unavailable is None   # it counted as connected already
            from ..adapters import stoppable
            gen = self.gate.stop_generation
            try:   # a person's Stop ends its waits on the driver (an open, a clear, its identity on a wedged adapter)
                with stoppable(lambda: self.gate.stop_generation != gen):
                    news = self.lab.reconnect(name, card)
            except Exception as e:
                why = inst.unavailable or (inst.lost_words(getattr(inst.backend, "broken", ""))
                                           if inst.health.fails else str(e).splitlines()[0][:300])
                self.gate.log.write("reconnect_failed", by=by, instrument=name, error=why)
                return "%s is still not connected: %s" % (name, why)
            if news or not was:   # connected anew (one that was, with nothing changed, is only asked)
                self.gate.log.write("instrument_connected", by=by, instrument=name, card=inst.card.id,
                                    reloaded=bool(news))
            self._caps_if_waiting()
            health = self.lab.health_check([name])[0]
            if getattr(inst.backend, "broken", "") and getattr(inst.backend, "reopen", None) is not None:
                try:   # its session had died with nothing asking it since: found by the check, made anew now
                    more = self.lab.reconnect(name)
                    news = news + ("; " if news and more else "") + more
                    if more:
                        self.gate.log.write("instrument_connected", by=by, instrument=name, card=inst.card.id,
                                            reloaded=False)
                    health = self.lab.health_check([name])[0]
                except Exception:
                    pass   # not back: said below
            self._refresh(CLOSING_WAIT_S, only=[name])
            if inst.health.fails:   # it doesn't answer: not connected, whatever its connection says
                return "%s doesn't answer: %s" % (name, inst.health.lost_text or "; ".join(health.problems))
            head = ("%s is connected, with its card as it is now" % name if was and not news else
                    "%s is connected now%s" % (name, ", with " + news if news else ""))
            return head + (": " + "; ".join(health.problems) if health.problems else
                           " and answers as its card expects") + self._still_away(name, inst)
        # beside a run or the queue that doesn't use it, nor its GPIB bus (_beside): a board on its own network,
        # reconnected after its server restarted, never waits out a 43-hour log of another instrument
        return self._do("connecting %s" % name, run, uses=[name], beside=([name], []))

    def diagnose(self, target: str) -> str:
        """Why an instrument of the lab (by its name) or an address doesn't work, layer by layer, only read
        (diagnose.py): Kelvin's record, the device, who holds it, the maker's program and its last failure, its state,
        Kelvin's setup against what is there."""
        from .. import diagnose
        return diagnose.report(self, target)

    def free_picam_locks(self, process: Any) -> str:
        """PICam's locks closed in a program that was ended but can't finish ending (princeton.free_locks), once a
        person says yes on a card that names the program and its locks: never Kelvin's own yes, nor auto mode's. While
        such a program keeps them, PICam can't start in any program (field report 2026-12-09: LightField's add-in host,
        a thread of it stuck in a driver, which only a restart of Windows would have ended). Only its mutexes, shared
        memory and events with PICam's names close; its files and ports stay until Windows restarts. A program that
        still runs is refused: the person closes it, or ends it in Task Manager."""
        from .. import princeton
        try:
            pid = int(str(process).strip())
        except ValueError:
            return "not done: process is the number of the program that holds PICam, as the camera's error gave it"
        try:
            found = princeton.stuck_holder(pid)
        except ValueError as e:
            return "not done: %s" % e
        locks = found["locks"]
        names = sorted({o["name"] for o in locks})
        listed = ", ".join(names[:8]) + (" and %d more" % (len(names) - 8) if len(names) > 8 else "")
        request = ApprovalRequest("Close PICam's locks in %s (process %d)?" % (found["name"], pid), [
            "%s (process %d%s; %s) was ended but can't finish ending: a call it made into a driver never returns, so "
            "Windows keeps it, and everything it holds, until it restarts. While it keeps PICam's locks, PICam can't "
            "start in any program." % (found["name"], pid, ", Kelvin's own PICam helper" if found.get("ours") else
                                       ", LightField's add-in host" if found["addin"] else "",
                                       found["path"] or "its file unknown"),
            "Kelvin closes its %d handle%s on PICam's named locks (the mutexes, shared memory and events PICam shares "
            "between programs): %s." % (len(locks), "" if len(locks) == 1 else "s", listed),
            "Nothing else of it is touched: its files and ports (a spectrograph's COM port, say) stay as they are "
            "until Windows restarts. It runs no more code, so closing them can't upset it, and the next program that "
            "starts PICam makes them afresh."])
        if not self.gate.ask(request):   # a person's yes only: never Kelvin's own, nor auto mode's
            return "declined: PICam's locks stay in process %d%s" % (pid, asked_because(request))
        closed = princeton.free_locks(pid, found)   # those the card showed, in that very process, still ended
        self.gate.log.write("picam_locks_closed", by="human (approved Kelvin's request)", process=pid,
                            program=found["name"], path=found["path"] or None, closed=[o["name"] for o in closed])
        if not closed:
            try:   # what changed while the person was asked: it went (its locks with it), or another has the number
                again = princeton.stuck_holder(pid)
            except ValueError as e:
                return "not done: %s" % e
            if again.get("born") != found.get("born"):
                return ("not done: process %d is another program now; the one the card named has gone, and its "
                        "locks with it: connect the camera again" % pid)
            return ("none of PICam's locks in %s (process %d) could be closed: restarting Windows clears them"
                    % (found["name"], pid))
        left = len(locks) - len(closed)
        kept = "; %d had changed meanwhile and were left" % left if left else ""
        return ("closed %d of PICam's locks in %s (process %d)%s. PICam makes them afresh at its next start: connect "
                "the camera again (reconnect_instrument, or add_instrument). The process stays listed, with its files "
                "and ports, until Windows restarts." % (len(closed), found["name"], pid, kept))

    def _still_away(self, name: str, inst: Any) -> str:
        """What of an instrument that answers again is away from safe ("; away from safe: ..."), or "": a to-safe
        that couldn't reach it while it didn't answer (a Stop's, Bring to safe's) left it as it was, and its reconnect
        and its bus's clear said nothing of it (a fault review's smu stayed at 0.1 V, its output on). Only looked at."""
        from ..instrument import patience
        from ..lab import LOOK_S
        try:
            with patience(LOOK_S):
                left = [x for x in self._left_on_of(name, inst, look=True) if "couldn't be read" not in x]
        except Exception:
            return ""
        return "; away from safe: %s (Bring to safe puts it there)" % ", ".join(left) if left else ""

    def _fetch_files(self, env: str, source: str) -> str:
        """A maker's files into an environment: a folder or file on this computer, or a web address. A Python package
        (a wheel, a source archive, a folder with its setup, as SDKs bring them) is installed; anything else (a
        DLL, a .py, a folder of them, a .zip's contents) is kept in the environment's files folder."""
        import tempfile
        import zipfile
        from .. import envs
        with tempfile.TemporaryDirectory() as tmp:
            if re.match(r"^https?://", source):
                path = Path(tmp) / (re.sub(r"[^A-Za-z0-9._-]+", "_", Path(source.split("?")[0]).name) or "download")
                path.write_bytes(self._get(source))
            else:
                path = Path(source).expanduser()
                if not path.exists():
                    raise FileNotFoundError("no file or folder %s" % source)
            if path.is_file() and path.name.lower().endswith(".zip"):
                folder = Path(tmp) / "unzipped" / path.stem   # kept under the archive's name
                with zipfile.ZipFile(path) as z:
                    z.extractall(folder)   # names with .. or a drive are made safe by zipfile
                inner = list(folder.iterdir())
                path = inner[0] if len(inner) == 1 and inner[0].is_dir() else folder
            if envs.installable(path):
                envs.install_path(env, path, self.home)
                return "%s (installed as a Python package)" % envs.site_packages(env, self.home)
            return str(envs.add_files(env, path, self.home))

    def _run_over_ssh(self, address: str, command: str, notebook: str, password: str, wait: float) -> str:
        """A shell command on a board or lab computer over SSH, once a person approves it."""
        from .. import boards, envs, probe
        try:
            user, host, port = boards.ssh_target(address)
            probe.local_ip(host)
        except (ValueError, boards.JupyterError) as e:
            return str(e)
        if notebook or not (command or "").strip():
            return "over SSH, give the shell command to run (code); notebooks run through a board's Jupyter"
        wait = max(1.0, min(float(wait or 30), 300.0))
        request = ApprovalRequest("Run a command on %s over SSH?" % host, [
            "As %s on %s:%d:\n%s" % (user, host, port, command.strip()[:3000]),
            "Signed in with %s. A command still running after %g s is stopped when Kelvin disconnects: a server is "
            "started in the background (nohup ... &)." % ("the password given" if password else
                                                         "this computer's SSH key", wait)])
        if not self.gate.ask(request):
            note = " (%s)" % request.note if request.note else ""
            return "declined: nothing was run on %s%s" % (host, note)
        try:
            done, said = boards.ssh_run(address, command, password, wait, envs.root(self.home) / "tools" / "known_hosts")
        except boards.JupyterError as e:
            return "could not run it: %s" % e
        self.gate.log.write("board_run", by="agent", board="ssh://%s@%s:%d" % (user, host, port), finished=[done])
        said = said.strip()
        return "%s%s" % ("done" if done else "still running after %g s, stopped when Kelvin disconnected" % wait,
                         ": " + said[-2000:] if said else "")

    def run_on_board(self, address: str, code: str = "", notebook: str = "", password: str = "",
                     wait: float = 30) -> str:
        """Run code on a lab board through its Jupyter server (a PYNQ board for QICK, a Red Pitaya), as a notebook
        cell runs there: the code given, or one of the board's own notebooks, in a new kernel. Kelvin signs in first,
        then a person approves the code. A cell still running after `wait` seconds (a server) is left running.
        An ssh://user@host address runs code as a shell command over SSH instead (a Red Pitaya, a Raspberry Pi)."""
        import urllib.parse
        from .. import boards, probe
        if address.strip().lower().startswith("ssh://"):
            return self._run_over_ssh(address, code, notebook, password, wait)
        try:
            url = boards.board_url(address)
            probe.local_ip(urllib.parse.urlparse(url).hostname or "")
        except (ValueError, boards.JupyterError) as e:
            return str(e)
        if bool((code or "").strip()) == bool((notebook or "").strip()):
            return "give the code to run, or the path of a notebook on the board: one of them"
        wait = max(1.0, min(float(wait or 30), 300.0))
        jupyter = boards.Jupyter(url, password)
        try:
            jupyter.login()
            cells = jupyter.notebook(notebook) if notebook else [code]
        except boards.JupyterError as e:
            return "could not run it: %s" % e
        if not cells:
            return "the notebook %s has no code" % notebook
        shown = "\n\n".join(cells)
        host = urllib.parse.urlparse(url).hostname
        request = ApprovalRequest("Run code on the board at %s?" % host, [
            "%s:\n%s" % ("Its notebook %s, cell by cell" % notebook if notebook else "This code",
                          shown[:3000] + (" ..." if len(shown) > 3000 else "")),
            "In a new Python kernel on the board's Jupyter (%s)%s. A cell still running after %g s (a server) "
            "keeps running there." % (url, ", signed in with the password given" if password else "", wait)])
        if not self.gate.ask(request):
            note = " (%s)" % request.note if request.note else ""
            return "declined: nothing was run on the board%s" % note
        try:
            results = boards.run(url, cells, seconds=wait, jupyter=jupyter)
        except boards.JupyterError as e:
            return "could not run it: %s" % e
        self.gate.log.write("board_run", by="agent", board=url, notebook=notebook or None, cells=len(cells),
                            finished=[done for done, _ in results])
        lines = []
        for i, (done, said) in enumerate(results, 1):
            said = said.strip()
            lines.append("cell %d: %s%s" % (i, "done" if done else "still running (a server, left running on the "
                                            "board)", ": " + said[-1500:] if said else ""))
        if len(results) < len(cells):
            lines.append("cells %d-%d not run" % (len(results) + 1, len(cells)))
        return "\n".join(lines)

    def library_api(self, module: str, env: str = "") -> str:
        """A maker's Python package as its programmer sees it, for writing its library card when the maker gives
        no example scripts: its classes and functions with their arguments and documentation's first line. Read in
        Kelvin's helper process, from one of Kelvin's environments; nothing in the package is called."""
        from .. import library
        from ..adapters import AdapterError
        try:
            said = library.describe(module.strip(), env.strip(), self.home)
        except (AdapterError, ValueError) as e:
            return "could not read %s: %s" % (module, e)
        return (said or "%s has no public classes or functions of its own" % module) + (
            "\nA library card names its module and object (card_guide), and calls these by name; the helper "
            "calls nothing else.")

    def remove_environment(self, env: str) -> str:
        """Remove one of Kelvin's instrument environments, after a person approves; instruments using it stop
        connecting until it is installed again."""
        from .. import envs
        from ..gate import ApprovalRequest
        try:
            rec = envs.info(env, self.home)
        except ValueError as e:
            return str(e)
        if rec is None:
            return "no environment %s" % env
        using = [n for n, i in self.lab.instruments.items() if "env=%s" % env in (i.config.address or "")
                 or (env == envs.DRIVERS and i.card.requires)]
        request = ApprovalRequest("Remove an instrument environment?", [
            "%s (Python %s, %d-bit: %s)%s" % (env, rec.get("python"), rec.get("bits", 64),
                                             ", ".join(rec.get("packages", {})) or "no packages",
                                             "; used by " + ", ".join(using) if using else "")])
        mine = not using and self.gate.auto_simple(request, "removing an environment no instrument uses drives "
                                                            "nothing; it can be installed again")
        if not mine and not self.gate.ask(request):   # one in use: Kelvin would lose that instrument, so a person says
            return "declined: %s stays" % env
        whole = envs.remove(env, self.home)
        self.gate.log.write("environment_removed", by="agent", env=env)
        return "removed environment %s%s" % (env, "" if whole else ": some of its files are in use, and go when Kelvin "
                                             "next starts")

    # ------------------------------------------------------------------ adding instruments to the lab

    def add_instrument(self, address: str, card: str = "", name: str = "", connection: Optional[Dict[str, Any]] = None,
                       card_vars: Optional[Dict[str, str]] = None, by: str = "agent") -> str:
        """Kelvin adds an instrument connected to this computer to the lab (lab.yaml), marked added_by: kelvin, and
        connects it; the others stay connected as they are. It reads and configures at once; until a person reviews
        its limits, every output change on it asks them. An address the last scan did not find is approved by Kelvin
        itself (it connects and reads); a lib:// address that runs a program asks a person, on a card that names the
        program. At an address the lab's Special Measure rack has (rack_at), it takes the rack's name, so plans written
        from the lab's scans name it, and the rack's limits and ramp rates wait in its review for the person: only a
        person sets limits (field test #9)."""
        from .. import specialmeasure
        from ..adapters import AdapterError, resource_name
        from ..cards import CONNECTION_KEYS
        from ..discovery import Found, add_to_config, card_for
        from ..labconfig import ConfigError, load_lab_config
        from ..homelab import build_lab, lab_registry
        if self.home is None:
            return "not added: this Kelvin keeps no lab config (the Kelvin app does)"
        address = (address or "").strip()
        if not address or address.startswith("sim://"):
            return "not added: give the address of an instrument connected to this computer (scan_instruments)"
        if _names_a_secret(address):
            return ("not added: %s sends the value of the environment variable %s with every request; only a person "
                    "writes such an address, in the lab config (Lab, Set up)" % (address, _names_a_secret(address)))
        lab_file = self.home / "lab.yaml"
        registry = lab_registry(self.home, self.collection)   # the cards the lab opens with, the collection's too
        found = self.found_info.get(resource_name(address), {})
        named = (card or "").strip()
        card_id = named if named in registry else "" if named else found.get("card_id") or ""
        matched = ""
        if not card_id:   # by the name given, its identity reply or its driver address (qd://) before any draft
            hit, matched = card_for(address, registry, str(found.get("idn") or ""), named)
            if hit is None and named:
                return "not added: %s (find_card lists the cards Kelvin has)" % matched
            if hit is None:
                return ("not added: Kelvin has no card for %s yet%s%s; find_card looks for one by maker and model, "
                        "draft_card writes one from its manual" % (address, " (it answered %r)" % found["idn"][:60]
                                                                   if found.get("idn") else "",
                                                                   "; " + matched if matched else ""))
            card_id = hit.id
        try:
            the_card = registry.get(card_id)
        except KeyError:
            return "not added: there is no card %r (draft_card or save_card makes one)" % card_id
        rack: Dict[str, Any] = {}   # the lab's Special Measure rack has it: its name there, and what it proposes
        try:
            hit = self.rack_at(address)
            if hit is not None:
                import copy
                limits, rates = specialmeasure.on_card(copy.deepcopy(hit[0]), the_card)
                rack = {"name": hit[0].inst.name, "from": hit[1], "limits": limits, "rates": rates}
        except Exception:   # an odd rack never keeps an instrument out: it is added as without one
            import logging
            logging.getLogger("kelvin").exception("reading the rack for %s", address)

        def run() -> str:
            # with the lab's lock, or beside a run or the queue that uses none of the lab's instruments it touches
            # (_beside): it connects only the new one, and the lab lists it once connected (Lab.add)
            beside = self._beside_here()
            text = lab_file.read_text(encoding="utf-8") if lab_file.exists() else ""
            on_file = self.lab_info.get("kind") == "file"
            if on_file and not text.strip():
                return "not added: your lab config (lab.yaml) is gone; open Lab setup to make it again"
            if beside and not on_file:   # from no lab yet, Kelvin would switch labs: never under a run
                return "not added: %s runs on a lab with no lab config yet; add it when that has finished" % (
                    self.held_by())
            try:
                current = self.lab.config if on_file else (load_lab_config(text, registry) if text.strip() else None)
            except ConfigError as e:
                return "not added: your lab config has problems (fix them in Lab setup): " + "; ".join(e.errors[:4])
            except (ValueError, yaml.YAMLError) as e:
                return "not added: your lab config can't be read (fix it in Lab setup): %s" % str(e).splitlines()[0]
            taken = dict(current.instruments) if current is not None else {}
            for n, ic in taken.items():
                if resource_name(ic.address) == resource_name(address):
                    off = on_file and n in self.lab.switched_off
                    return "%s is in the lab already, as %s (card %s)%s" % (
                        address, n, ic.card, "; it is switched off: ask_to_switch_on" if off else "")
            if on_file:   # the same device by another spelling or way in: a second entry would be past its limits
                from .. import scriptrun
                same = [n for n in self._reaches(address) if n in taken]
                behind = scriptrun.behind(self.lab, address)
                if behind:
                    return ("not added: %s is the Prologix adapter this lab's %s %s behind: Kelvin reaches %s through it "
                            "already" % (address, ", ".join(behind), "is" if len(behind) == 1 else "are",
                                         "it" if len(behind) == 1 else "them"))
                if same:
                    return ("%s is in the lab already, as %s (at %s): the same instrument another way in" % (
                        address, same[0], taken[same[0]].address))
            try:   # names in the file too, should it have changed since Kelvin connected
                listed = list(((load_yaml(text) or {}).get("instruments") or {}) if text.strip() else [])
            except Exception:
                listed = []
            names = sorted(set(taken) | {str(n) for n in listed})
            new = (name or "").strip() or Found(address, kind=the_card.kind).suggest_name(names)
            picked, racked = new, str(rack.get("name") or "")
            if racked and racked != new and racked.isidentifier() and racked not in names:
                new = racked   # as the rack names it: plans written from the lab's scans (k2400_tg.V) then match
            if not new.isidentifier():
                return "not added: %r can't be a name (letters, digits and _)" % new
            if new in names:
                return "not added: the lab has a %s already (%s); choose another name" % (new, ", ".join(names))
            if beside and any(str(k).split(".")[0] == new for k in self.protection_missing or []):
                # the mounted device's protection names it: held on it as it joins, which only work with the lab does
                return ("not added: the mounted device's protection names %s, and it holds on it as it joins the lab, "
                        "which waits for %s to finish; add it then" % (new, self.held_by()))
            conn = dict(connection or {})
            if not conn and found.get("serial") and "baud_rate" not in the_card.connection:   # how the scan reached it
                conn = {k: v for k, v in found["serial"].items() if k in CONNECTION_KEYS}
            item = {"name": new, "card": the_card.id, "address": address, "added_by": "kelvin",
                    "note": str(found.get("idn") or the_card.model)[:60],
                    "connection": conn, "vars": {str(k): str(v) for k, v in (card_vars or {}).items()}}
            try:
                new_text = add_to_config(text, [item], registry)
                cfg = load_lab_config(new_text, registry)
            except ConfigError as e:
                return "not added: " + "; ".join(x for x in e.errors[:4])
            except (ValueError, StopIteration, yaml.YAMLError) as e:
                why = str(e).splitlines()[0] if str(e) else type(e).__name__
                return "not added: Kelvin couldn't fit its entry into your lab config (%s); add it in Lab setup" % why
            ic = cfg.instruments.get(new)
            if ic is None or ic.address != address or ic.card != the_card.id:
                return "not added: the lab config changed while Kelvin was adding it; try again"
            asks = []
            program = _runs_a_program(address)   # a program a person chose: theirs to approve, on this card too
            if program:
                bad = _program_problem(address)
                if bad:
                    return "not added: %s" % bad
                asks += _program_items(address, the_card, joins=True)
                outside = self.gate.outside_reason()
                if outside:
                    asks.append("Careful: " + outside)
            elif resource_name(address) not in {resource_name(a) for a in self.last_found}:
                asks.append("Kelvin's last scan did not find an instrument at %s. Kelvin would connect to it as %s "
                            "(%s) and read it." % (address, new, the_card.model))
            if asks:
                request = ApprovalRequest("Add %s to the lab?" % new, asks + [
                    "Every output change on it still asks you until you review its limits."])
                simple = len(asks) == 1 and not program   # only an address the scan missed: it connects and reads
                if not (simple and self.gate.auto_simple(request, "adding an instrument connects it and reads it; "
                                                                  "every output change on it still asks")) \
                        and not self.gate.ask(request):
                    return "declined: the person did not want %s added%s" % (new, asked_because(request))
            if beside:   # the card may have waited for a person: what has the lab now, and what it uses, may be other
                why = self._beside_problem([], [address])
                if why is not None:
                    return "not added: Kelvin is busy with %s, and it can't go beside that work now: %s" % (
                        self.held_by(), why)
                self._beside_also(new)   # the work with the lab waits for this connection before it holds it
            try:   # on the person's lab: connect just this one; from no lab yet: their lab, with it, where one of the
                # others that can't connect (a port another program holds) is set aside with why, never the whole lab
                lab = self.lab if on_file else build_lab(new_text, None, 0, registry, self.switched_off_for,
                                                         partial=True)
                if on_file:
                    lab.add(ic, the_card)
                    if self.lab is not lab:   # a person switched labs while it connected (beside a run)
                        lab.remove(new)
                        return "not added: the lab was switched while Kelvin connected %s; ask again" % address
                elif new in lab.unavailable:   # the one asked for didn't connect: nothing is added
                    why = lab.unavailable[new]
                    lab.close()
                    return "not added: Kelvin could not connect %s: %s" % (address, why)
            except (AdapterError, OSError, ValueError, RuntimeError) as e:
                why = str(e).splitlines()[0] if str(e) else type(e).__name__
                return "not added: Kelvin could not connect %s: %s" % (address if on_file else "your lab with it", why)

            def undo() -> None:
                if on_file:
                    lab.remove(new)
                else:
                    lab.close()

            health = lab.health_check([new])[0]
            if any("does not match card" in p for p in health.problems):   # a wrong address: another instrument
                undo()
                return "not added: %s" % "; ".join(health.problems)
            try:
                lab_file.parent.mkdir(parents=True, exist_ok=True)
                fresh = lab_file.read_text(encoding="utf-8") if lab_file.exists() else ""
                if fresh != text:   # a person changed it meanwhile (an instrument's limits in Set up): add to theirs
                    new_text = add_to_config(fresh, [item], registry)
                    load_lab_config(new_text, registry)
                tmp = lab_file.with_suffix(".tmp")
                tmp.write_text(new_text, encoding="utf-8")
                tmp.replace(lab_file)
            except OSError as e:
                undo()
                return "not added: Kelvin could not save the lab config: %s" % e
            except (ConfigError, ValueError, StopIteration, yaml.YAMLError):
                undo()
                return "not added: the lab config changed while Kelvin was adding it; try again"
            self.config_changed("Kelvin (%s)" % by, "added %s at %s" % (new, address), "added")
            if not on_file:
                info = {"kind": "file", "path": str(lab_file), "error": None, "has_file": True}
                try:
                    self.switch_lab(lab, None, info, "Kelvin (%s)" % by)
                except RuntimeError as e:
                    lab.close()
                    return "added %s to your lab config, but Kelvin could not switch to it: %s" % (new, e)
            if beside:   # holding the protection again clears its limits first: never beside work that sets values
                # against them (connect_pending waits so too); its caps are written when Kelvin is next idle
                self.caps_waiting = self.caps_waiting or bool(self.sample_held().get("protection"))
            else:
                self._apply_protection(recheck=True)
            manual = self.manuals_found.pop(resource_name(address), None)
            if manual:
                from .. import profiles
                try:
                    profiles.store_manual(self.home, new, self.lab.instruments[new].card, manual["data"], manual["url"])
                except Exception:
                    pass   # the app's setup fetches it again
            proposed, kept = "", False   # the rack's limits and rates: for the person's review, never set by Kelvin
            if rack.get("limits") or rack.get("rates"):
                proposed = ", ".join(
                    ["%s [%s, %s]" % (p, num(lo), num(hi)) for p, (lo, hi) in sorted(rack["limits"].items())] +
                    ["%s ramped at %s %s/s" % (p, num(r), the_card.params[p].unit or "unit")
                     for p, r in sorted(rack["rates"].items())])
                try:
                    specialmeasure.keep_proposed(self.home, new, address, the_card.id, rack["limits"], rack["rates"],
                                                 rack["from"])
                    kept = True
                except (KeyError, OSError):
                    kept = False
            self.gate.log.write("instrument_added", by=by, instrument=new, card=the_card.id, address=address,
                                lab=self.lab.config.name)
            self.notifier("setup", "Kelvin added %s to the lab" % new,
                          "%s at %s. Readings and settings work now; Kelvin asks you before each output change on it "
                          "until you review its limits in Lab setup.%s" % (
                              the_card.model, address, " Your Special Measure rack's limits for it are there for you "
                                                       "to accept (Limits… on its row)." if kept else ""))
            self.lab_changed("added")
            lim = ", ".join("%s [%s, %s]%s" % (p.name, num(p.limits[0]), num(p.limits[1]), " " + p.unit if p.unit else "")
                            for p in self.lab.instruments[new].card.drives if p.numeric and p.limits)
            racked, source = str(rack.get("name") or ""), str(rack.get("from") or "")
            source = source[:1].upper() + source[1:]
            said = []   # what the lab's rack has of it
            if racked and new != racked:
                said.append("%s names it %s, which this lab has already." % (source, racked))
            elif racked:
                said.append("%s names it %s%s, so plans written from the lab's scans match." % (
                    source, new, " (not %s)" % picked if picked != new else ""))
            if proposed:
                said.append("%s proposes %s: Kelvin never sets limits; %s, so tell them." % (
                    "It" if said else source, proposed, "they wait in its review in Lab setup (Limits… on its row) for "
                                                        "the person to accept" if kept else
                    "the person sets them in Lab setup (Limits… on its row)"))
            return ("added %s (%s, card %s%s%s) at %s to %s; health: %s. Its outputs keep the maker's limits%s until a "
                    "person reviews them, and every output change on it asks them (auto mode doesn't cover it).%s"
                    % (new, the_card.model, the_card.id, ", a draft" if the_card.status == "draft" else "",
                       ", found by " + matched if matched else "", address, self.lab.config.name,
                       "ok" if health.ok else "; ".join(health.problems), " (" + lim + ")" if lim else "",
                       "".join(" " + s for s in said)))
        # beside a run or the queue that uses neither a lab instrument it touches nor its GPIB bus (_beside): the new
        # one is no lab instrument yet, so only its address counts
        return self._do("adding an instrument", run, beside=([], [address]))

    def change_instrument(self, name: str, address: str = "", card: str = "",
                          connection: Optional[Dict[str, Any]] = None, card_vars: Optional[Dict[str, str]] = None,
                          by: str = "agent") -> str:
        """An instrument of the lab pointed at another card (this lab's version of Kelvin's, or one Kelvin wrote),
        address, connection settings or card variables, as its entry in the lab config, and connected so: what Kelvin
        does once its card doesn't fit the lab's instrument. Its name, limits, rates and guards stay. It drives
        nothing, so Kelvin approves it itself (after text from the web or a script's output, a person does); a lib://
        address that runs a program only a person approves, on a card that names the program (_program_items). A
        connection that can't be made, or answers as another instrument, leaves the instrument and the lab config as
        they were."""
        from ..adapters import AdapterError
        from ..discovery import ENTRY_KEYS, card_for, change_entry
        from ..homelab import lab_registry
        from ..labconfig import ConfigError, load_lab_config
        from ..lab import same_card
        if self.home is None or self.lab_info.get("kind") != "file":
            return "not changed: this lab has no lab config file to change (Lab setup makes one)"
        inst = self.lab.instruments.get(name)
        if inst is None:
            return "no instrument %r (have: %s)" % (name, ", ".join(self.lab.instruments))
        if not inst.enabled and inst.unavailable is None:
            return "not changed: %s is disconnected from Kelvin in the Lab panel; ask_to_switch_on first" % name
        address, named = (address or "").strip(), (card or "").strip()
        if not (address or named or connection is not None or card_vars is not None):
            return "nothing to change: give its address, card, connection or vars"
        program = bool(address) and _runs_a_program(address)   # a program a person chose: theirs to approve
        if program and _program_problem(address):
            return "not changed: %s" % _program_problem(address)
        registry = lab_registry(self.home, self.collection)
        old = self.lab.config.instruments[name]
        changes: Dict[str, Any] = {}
        if named:
            hit, why = card_for("", registry, "", named)
            if hit is None:
                return "not changed: %s (find_card lists the cards Kelvin has)" % why
            changes["card"] = hit.id
            if hit.id != old.card:   # a card no person has checked on this instrument: its outputs ask until they do
                changes["added_by"] = "kelvin"
        if address:
            changes["address"] = address
        if connection is not None:
            changes["connection"] = dict(connection) or None
        if card_vars is not None:
            changes["vars"] = {str(k): str(v) for k, v in card_vars.items()} or None
        lab_file = self.home / "lab.yaml"

        def run() -> str:
            live = self.live or {}
            if live.get("status") == "running" or self.queue.state in ("running", "pausing"):
                return "not changed: a plan or the queue is running; change it when it has finished"
            text = lab_file.read_text(encoding="utf-8") if lab_file.exists() else ""
            try:
                new_text = change_entry(text, name, changes)
                cfg = load_lab_config(new_text, registry)
            except KeyError:
                return "not changed: %s is not in the lab config file (Lab setup)" % name
            except ConfigError as e:   # e.g. limits for a parameter the new card doesn't have: the person's to change
                return "not changed: " + "; ".join(e.errors[:4])
            except (ValueError, yaml.YAMLError) as e:
                return "not changed: %s" % (str(e).splitlines()[0] if str(e) else type(e).__name__)
            ic = cfg.instruments[name]
            the_card = registry.get(ic.card)
            said = ["%s: %s → %s" % (k, getattr(old, k) or "none", getattr(ic, k) or "none")
                    for k in ENTRY_KEYS if getattr(old, k) != getattr(ic, k)]
            fresh_card = not same_card(inst.card, the_card.bind(ic.vars))
            if fresh_card and old.card == ic.card:   # its card changed on disk (this lab's version, saved since)
                said.append("card %s as it is now" % the_card.id)
            if not said and inst.unavailable is None:
                return "%s already has that entry and card, and is connected" % name
            request = ApprovalRequest("Change %s's entry?" % name, said + [
                "Kelvin connects it again and asks who it is; it sends nothing else. Every output change on a draft "
                "card still asks you."])
            if program:   # never Kelvin's own yes, nor auto mode's: the person sees the program first
                request.items[len(said):len(said)] = _program_items(ic.address, the_card, joins=True)
                outside = self.gate.outside_reason()
                if outside:
                    request.items.append("Careful: " + outside)
            if (program or not self.gate.auto_simple(request, "pointing an instrument at another card or address "
                                                              "connects it and reads it; it drives nothing")) \
                    and not self.gate.ask(request):
                return "declined: the person did not want %s changed%s" % (name, asked_because(request))
            try:
                undo = self.lab.replace(ic, the_card)
            except (AdapterError, OSError, ValueError, RuntimeError) as e:
                why = str(e).splitlines()[0] if str(e) else type(e).__name__
                return "not changed: Kelvin could not connect %s that way: %s. It is as it was." % (name, why)
            health = self.lab.health_check([name])[0]
            if any("does not match card" in p for p in health.problems):   # another instrument at that address
                undo()
                return "not changed: %s. It is as it was." % "; ".join(health.problems)
            try:
                fresh = lab_file.read_text(encoding="utf-8") if lab_file.exists() else ""
                if fresh != text:   # a person changed it meanwhile: the change goes into theirs
                    new_text = change_entry(fresh, name, changes)
                    load_lab_config(new_text, registry)
                tmp = lab_file.with_suffix(".tmp")
                tmp.write_text(new_text, encoding="utf-8")
                tmp.replace(lab_file)
            except (OSError, KeyError, ConfigError, ValueError, yaml.YAMLError) as e:
                undo()
                return "not changed: Kelvin could not save the lab config (%s). It is as it was." % e
            self._refresh(CLOSING_WAIT_S, only=[name])   # the one it changed; the rest as they were
            self.config_changed("Kelvin (%s)" % by, "changed %s: %s" % (name, "; ".join(said)), "changed")
            self._apply_protection(recheck=True)
            self.gate.log.write("instrument_changed", by=by, instrument=name, card=the_card.id, address=ic.address,
                                changes=said)
            self.notifier("setup", "Kelvin changed %s" % name, "; ".join(said))
            self.lab_changed("changed")
            return "changed %s (%s): %s; health: %s%s" % (
                name, the_card.id, "; ".join(said) or "connected again",
                "ok" if health.ok else "; ".join(health.problems),
                ". Its outputs ask a person until they review it (another card)" if "added_by" in changes else "")
        return self._do("changing an instrument", run)

    def remove_instrument(self, name: str, by: str = "agent") -> str:
        """Take an instrument out of the lab, as a person asks (one gone for good, a duplicate, one added at the wrong
        address): its entry leaves the lab config with the comment lines right above it (the rest and its comments
        kept; the config history keeps the version before, so a person can put it back), and the lab forgets it,
        letting go of its connection without sending it anything (Lab.take_out). It drives nothing, so Kelvin
        approves it itself (after text from the web or a script's output, a person does); while an output of it that
        reaches the sample is on, as read now, a person decides, as Kelvin could then no longer bring it to safe (not
        for a second entry of an instrument the lab keeps under another name). Refused while a plan or the queue runs,
        and while another rule in the lab config names it (an interlock, a watch, a safe action, another instrument's
        guard), which is a person's to change. The watches on its readings end with it; its folder (manual,
        calibration), its past runs and the lab's names: for it stay (a name waits for its instrument)."""
        from ..adapters import resource_name, timed_out
        from ..discovery import remove_entry
        from ..homelab import lab_registry
        from ..instrument import InstrumentLost
        from ..labconfig import ConfigError, load_lab_config
        if self.home is None or self.lab_info.get("kind") != "file":
            return "not removed: this lab has no lab config file to change (Lab setup makes one)"
        name = (name or "").strip()
        if name not in self.lab.instruments:
            return "no instrument %r (have: %s)" % (name, ", ".join(self.lab.instruments) or "none")
        registry = lab_registry(self.home, self.collection)
        lab_file = self.home / "lab.yaml"

        def without(text: str) -> str:   # checked as the lab would open it: KeyError, ConfigError
            new_text = remove_entry(text, name)
            load_lab_config(new_text, registry)
            return new_text

        def run() -> str:
            live = self.live or {}
            if live.get("status") == "running" or self.queue.state in ("running", "pausing"):
                return "not removed: a plan or the queue is running; remove it when it has finished"
            inst = self.lab.instruments.get(name)
            if inst is None:
                return "%s is not in the lab any more" % name
            text = lab_file.read_text(encoding="utf-8") if lab_file.exists() else ""
            try:
                new_text = without(text)
            except KeyError:
                return "not removed: %s is not in the lab config file (Lab setup)" % name
            except ConfigError as e:
                try:
                    load_lab_config(text, registry)
                except ConfigError as was:
                    return ("not removed: your lab config has problems (fix them in Lab setup): "
                            + "; ".join(was.errors[:4]))
                return ("not removed: other rules in the lab config name %s (%s). They are the person's: they take "
                        "them out in Lab, Set up… (Lab config), then you can remove %s"
                        % (name, "; ".join(e.errors[:4]), name))
            except (ValueError, yaml.YAMLError) as e:
                return "not removed: %s" % (str(e).splitlines()[0] if str(e) else type(e).__name__)
            there = resource_name(inst.config.address)
            twins = [n for n, i in self.lab.instruments.items()   # the same instrument, under another name
                     if n != name and resource_name(i.config.address) == there]
            silent = False   # read once first: one that doesn't answer isn't asked more (each read could time out)
            if inst.enabled and not twins:
                first = next((s for s in inst.card.drives if s.get_cmd is not None or s.name in inst._last), None)
                try:
                    if first is not None:
                        inst.read(first.name)
                except Exception as e:   # one that answers, garbled or with an error, is read as usual
                    silent = isinstance(e, InstrumentLost) or timed_out(e)
            on, left = False, []
            if inst.enabled and not twins and not silent:   # as _outputs_on and left_on say it
                named = {s.applies_when for s in inst.card.drives if s.applies_when}
                switches = [s for s in inst.card.drives if s.enables or s.name in named]
                on = protection.applies_to_sample(inst.card) and bool(self._away(inst, switches or inst.card.drives))
                left = self._left_on_of(name, inst)
            notes: List[str] = []
            if twins:
                notes.append("The same instrument stays in the lab as %s." % ", ".join(twins))
            elif on:   # what Kelvin can bring to safe now, and no longer once it is out
                notes.append("Left on: %s. Kelvin can't bring it to safe once it is out: Bring to safe and Hands on "
                             "the sample leave it as it is." % (", ".join(left) or "its output"))
            elif left:
                notes.append("Left as it is: %s." % ", ".join(left))
            if silent:
                notes.append("%s didn't answer, so Kelvin can't tell whether its outputs are on: check it at the "
                             "instrument." % name)
            elif inst.unavailable is not None:
                notes.append("Kelvin had no connection to it.")
            elif not inst.enabled:
                notes.append("Kelvin's connection to it was off, so Kelvin didn't read it: its outputs stay as they "
                             "are.")
            # what a person set for it goes with its entry: added again, it would start from the maker's limits
            ic = inst.config
            theirs = [w for w, has in (("its limits", ic.limits and not (ic.added_by or self.lab.config.observe_only)),
                                       ("ramp rates", ic.rates), ("guards", ic.guards), ("auto rules", ic.auto),
                                       ("its connection settings", ic.connection), ("its card's settings", ic.vars))
                      if has]
            persons = bool(theirs)   # card and address alone: added again, it is as it was (or stricter)
            if persons and not twins:
                notes.append("What a person set for it goes with its entry (%s). Added again, it starts from the "
                             "maker's limits, asking about every change until a person reviews them."
                             % ", ".join(theirs))
            request = ApprovalRequest(("Remove %s from the lab while it is on?" if on else "Remove %s from the lab?")
                                      % name, [
                "%s (%s at %s) leaves the lab config, and Kelvin lets go of its connection without sending it "
                "anything." % (name, inst.card.model, inst.config.address)] + notes + [
                "Its folder, its past runs and the lab config history stay: it can be put back."])
            if on or (persons and not twins):   # the person's call: Kelvin gives up what it could still do for the
                approved = self.gate.ask(request)   # sample, or what a person set for the instrument
            else:
                approved = self.gate.auto_simple(request, "taking an instrument out of the lab sends it nothing") \
                    or self.gate.ask(request)
            if not approved:
                note = " (%s)" % request.note if request.note else ""
                return "declined: the person did not want %s removed%s" % (name, note)
            try:
                fresh = lab_file.read_text(encoding="utf-8") if lab_file.exists() else ""
                if fresh != text:   # a person changed it meanwhile: it goes from theirs
                    new_text = without(fresh)
                tmp = lab_file.with_suffix(".tmp")
                tmp.write_text(new_text, encoding="utf-8")
                tmp.replace(lab_file)
            except OSError as e:
                return "not removed: Kelvin could not save the lab config (%s). It is as it was." % e
            except (KeyError, ConfigError, ValueError, yaml.YAMLError):
                return "not removed: the lab config changed while Kelvin was removing %s; try again" % name
            how = self.lab.take_out(name)
            ended = []
            for w in list(self.monitor.watches.values()):   # they could only say it can't be read now
                if w.key.split(".")[0] == name:
                    try:
                        self.monitor.remove(w.id, why="%s was taken out of the lab" % name)
                    except KeyError:
                        continue
                    self.unshared_watches.pop(w.id, None)
                    ended.append(w.rule())
            if ended:
                self._save_watches()
            self._refresh(CLOSING_WAIT_S, only=[name])   # gone from what the panel and lab_status show
            self.config_changed("Kelvin (%s)" % by, "removed %s" % name, "removed")
            self._apply_protection(recheck=True)
            guarded = [k for k in self.protection_missing if k.split(".")[0] == name]
            if guarded:
                notes.append("The mounted sample's protection names %s (%s): it holds again if an instrument of that "
                             "name comes back." % (name, ", ".join(guarded)))
            self.gate.log.write("instrument_removed", by=by, instrument=name, card=inst.card.id,
                                address=inst.config.address, connection=how or None, watches=ended or None)
            self.notifier("setup", "Kelvin removed %s from the lab" % name, " ".join(
                ["%s at %s." % (inst.card.model, inst.config.address)] + notes))
            self.lab_changed("removed")
            said = ["removed %s (%s at %s) from the lab config" % (name, inst.card.id, inst.config.address)]
            if how == "closed":
                said.append("its connection is closed")
            elif how == "set aside":
                said.append("its maker's driver stays connected until Kelvin quits, as closing it could send the "
                            "instrument something")
            if ended:
                said.append("its watches ended (%s)" % "; ".join(ended))
            return "; ".join(said) + ". " + " ".join(notes + [
                "Its folder (manual, calibration), its past runs and the lab config history stay: a person can put it "
                "back (Settings, Instruments, Lab config history)."])
        return self._do("removing an instrument", run)

    def refresh_cards(self, ids: Iterable[str]) -> None:
        """After cards changed (the user's, or a new copy of the collection): the card the lab's registry has for each
        of these ids, by the same layers a lab is opened with (homelab.lab_registry). Instruments already
        connected keep theirs until the lab is opened again."""
        from ..homelab import lab_registry
        ids = list(ids)
        if not ids:
            return
        fresh = lab_registry(self.cards_dir.parent if self.cards_dir else None, self.collection)
        for card_id in ids:
            if card_id in fresh:
                self.lab.registry.put(fresh.get(card_id))
            else:
                self.lab.registry.remove(card_id)

    # ------------------------------------------------------------------ experiments (the instrument collection)

    def experiment_guide(self, experiment: str = "", query: str = "") -> str:
        """The instrument collection's experiments, or one of them with its plans' instrument names changed to this
        lab's (collection.adapt). Only reads the copy of the collection on this computer."""
        from .. import collection as coll
        c = self.collection
        if c is None:
            return ("the instrument collection is not switched on in this Kelvin (Settings, Instruments), so its "
                    "experiments are not available here")
        if not c.index():
            return "Kelvin has no copy of the instrument collection yet; it fetches one when it can reach GitHub"
        if not experiment:
            found = c.experiments(query)
            if not found:
                return "no experiment in the collection fits %r; experiment_guide() lists them all" % query
            lines = ["Experiments in Kelvin's instrument collection%s:" % (" for %r" % query if query else "")]
            for e in found[:12 if query else 60]:
                roles = "; ".join("%s: %s%s" % (r, " or ".join((v or {}).get("kind") or []),
                                                ", optional" if (v or {}).get("optional") else "")
                                  for r, v in (e.get("roles") or {}).items())
                summary = str(e.get("summary") or "").split(". ")[0].rstrip(".")
                lines.append("- %s: %s. %s. Roles: %s" % (e["id"], e.get("title"), summary, roles))
            lines.append("experiment_guide(experiment=<id>): its procedure and plans, with this lab's instrument names")
            return "\n".join(lines)
        try:
            doc = c.experiment(experiment)
        except KeyError as e:
            return e.args[0]
        lab = {n: i.card for n, i in self.lab.instruments.items() if i.enabled}   # switched off: not part of it

        def kind_of(card_id: str) -> str:
            if card_id in self.lab.registry:
                return self.lab.registry.get(card_id).kind
            return str((c.instrument(card_id) or {}).get("kind") or "")
        a = coll.adapt(doc, lab, kind_of)
        lines = ["%s (%s), from Kelvin's instrument collection at %s" % (doc.get("title"), experiment,
                                                                         str(c.state().get("commit"))[:12]),
                 " ".join(str(doc.get("summary") or "").split()), "Roles:"]
        for r in a["roles"]:
            lines.append("- %s (%s%s): %s Here: %s" % (r["role"], " or ".join(r["kinds"]),
                                                       ", optional" if r["optional"] else "", r["does"],
                                                       ", ".join(r["here"]) or "nothing in this lab"))
        for key, title in (("setup", "Setup"), ("procedure", "Procedure")):
            if doc.get(key):
                lines += [title + ":"] + ["- " + str(s) for s in doc[key]]
        if a["plans"]:
            renamed = ", ".join("%s -> %s" % kv for kv in a["names"].items() if kv[0] != kv[1])
            lines.append("Plans, written for the collection's %s%s%s:" % (
                doc.get("lab") or "lab config", "; instrument names changed to this lab's: " + renamed if renamed else "",
                "; not in this lab: %s (leave out what they do, or ask the person)" % ", ".join(a["missing"])
                if a["missing"] else ""))
            for i, p in enumerate(a["plans"], 1):
                lines.append("%d. %s" % (i, p["title"]))
                lines.append(yaml.safe_dump(p["plan"], sort_keys=False, default_flow_style=None, width=1000,
                                            allow_unicode=True).rstrip())   # one line per section, never wrapped
                lines += ["   check: " + x for x in p["problems"]]
        for key, title in (("analysis", "Analysis"), ("pitfalls", "Pitfalls"), ("safety", "Safety")):
            if doc.get(key):
                lines += [title + ":"] + ["- " + str(s) for s in doc[key]]
        refs = [r for r in doc.get("references") or [] if isinstance(r, dict)]
        if refs:
            lines += ["References:"] + ["- %s%s" % (r.get("title"), " (doi:%s)" % r["doi"] if r.get("doi") else
                                                    " (%s)" % r["url"] if r.get("url") else "") for r in refs]
        lines.append("These plans are a starting point: fit the values to this sample and the lab's limits, then run "
                     "them with run_plan as usual (the same checks and approvals apply). A temperature or field set "
                     "point in setup: or on a stepped sweep waits until it gets there and measures nothing on the "
                     "way; to measure while it ramps (R(T) on a cool-down), sweep it with ramp:.")
        return "\n".join(lines)

    # ------------------------------------------------------------------ literature

    def search_papers(self, query: str, limit: int = 8, since_year: Optional[int] = None) -> str:
        if not self.literature.enabled:
            return "literature search is switched off in Settings"
        try:
            papers, problems = self.literature.search(query, limit, since_year)
        except ValueError as e:
            return "not searched: %s" % e
        lines = [p.line(i) for i, p in enumerate(papers, 1)] or ["no papers found for %r" % query]
        lines += ["note: " + p for p in problems]
        if papers:
            lines.append("read one with read_paper(paper=<id>); cite as [Author Year](url)")
        return "\n".join(lines)

    def read_paper(self, paper: str, start: int = 0, max_chars: int = 12000) -> str:
        if not self.literature.enabled:
            return "literature search is switched off in Settings"
        try:
            return self.literature.read(paper, start, max_chars)
        except KeyError as e:
            return "not found: %s" % (e.args[0] if e.args else e)
        except Exception as e:
            return "could not read it: %s" % (str(e).splitlines()[0][:200] if str(e) else type(e).__name__)

    # ------------------------------------------------------------------ reports

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    def pick_runs(self, runs: Optional[List[str]] = None, day: str = "", last: int = 0) -> List[str]:
        """Run ids, oldest first: the ones named, a day's, or the last N (reports.pick_runs); only those the viewer of
        this thread may see (one named that it may not see is not found)."""
        return self.picked(runs, day, last)[0]

    def picked(self, runs: Optional[List[str]] = None, day: str = "", last: int = 0) -> Tuple[List[str], int]:
        """pick_runs, and how many runs of unshared work a day's or the latest left out. last 0 or less: not given."""
        last = max(0, int(last or 0))
        if _VIEWER.get() is None:
            return pick_runs(self.runs, runs, day, last), 0
        if runs:
            for r in runs:
                if self.runs.find(r) is not None:
                    self._run_dir(r)   # KeyError: unshared work this viewer may not see
            return pick_runs(self.runs, runs), 0
        every = pick_runs(self.runs, None, day) if day else pick_runs(self.runs, last=10 ** 9) if last else []
        kept: List[str] = []
        cache: Dict[Any, Any] = {}
        for r in reversed(every):   # the newest first, as the last N are
            if last and not day and len(kept) >= last:
                break
            d = self.runs.find(r)
            if d is not None and self.may_see(self._run_marks(d), cache):
                kept.append(r)
        seen = (every.index(kept[-1]) if kept else 0) if last and not day else 0
        return kept[::-1], len(every) - seen - len(kept)

    def report(self, run_ids: List[str], title: str = "", summary: str = "", fmt: str = "pdf",
               notes: Any = (), by: str = "human", references: Any = (), folder: Optional[Path] = None,
               name: str = "", log: bool = True, pages: int = 0) -> List[Dict[str, Any]]:
        """Write a report of these runs (oldest first) as PDF and/or PowerPoint into reports/ (or folder, as
        name.pdf / name.pptx). Reads only files: it never talks to an instrument, so it can run while a plan runs.
        pages: at most this many pages (slides), as asked; it leaves out detail until it fits."""
        if not run_ids:
            raise ValueError("no runs to report")
        fmts = ["pdf", "pptx"] if fmt == "both" else [fmt]
        if any(f not in ("pdf", "pptx") for f in fmts):
            raise ValueError("format must be pdf, pptx or both")

        def columns(run_id: str) -> Optional[Dict[str, List[Dict[str, str]]]]:
            try:
                return self._columns(rundata.load(self._run_dir(run_id), with_rows=False))
            except Exception:   # the run's instruments are not in this lab any more
                return None

        metas = [self._run_meta(r) for r in run_ids]
        # a run run_python computed says so on itself, never in the report's lab line (Priya, 2026-12-22)
        labs = sorted({m["lab"] for m in metas if m.get("lab") and m["lab"] != COMPUTED}) or \
            sorted({m["lab"] for m in metas if m.get("lab")})
        lab_name = ", ".join(labs) if labs else self.lab.config.name
        simulated = all(m.get("simulated", True) for m in metas) if labs else \
            all(i.simulated for i in self.lab.instruments.values())
        report = Collector(self.runs, self.lab, columns, self._seen_log, event_line).report(
            run_ids, title.strip()[:120], summary.strip()[:4000], notes, lab_name, simulated, references)
        target = folder or self.reports_dir / "custom"
        target.mkdir(parents=True, exist_ok=True)
        base = name or "%s-%s" % (datetime.now().strftime("%Y%m%d-%H%M%S"),
                                  re.sub(r"[^\w-]+", "_", report.title).strip("_")[:48] or "report")
        out = []
        for f in fmts:
            path = target / ("%s.%s" % (base, f))
            n = write_pdf(report, path, pages) if f == "pdf" else write_pptx(report, path, pages)
            try:
                shown = path.relative_to(self.reports_dir).as_posix()
            except ValueError:
                shown = path.name
            out.append({"name": shown, "path": str(path), "size": path.stat().st_size, "format": f,
                        "pages" if f == "pdf" else "slides": n, "left_out": list(report.left_out),
                        "every_run": every_run(len(report.runs), bool(across(report.runs)))})   # each run one slide
            lost = unshown(report) if f == "pdf" else ""
            if lost:   # printed as "?" in the PDF: the answer says so too
                out[-1]["unshown"] = lost
            if log:   # a run's own automatic report is part of the run, not an event in the lab record
                self.gate.log.write("report", by=by, name=shown, runs=len(run_ids))
        return out

    def _auto_report(self, run_id: Optional[str]) -> List[str]:
        """Every finished or stopped run goes into the catalog and gets its scan report in its own folder
        (report.pdf, report.pptx), and its device and project reports are rewritten a little later, unless the
        person switched automatic reports off. A report that cannot be written never fails the run."""
        if run_id:
            try:
                self.catalog.add(self._run_dir(run_id))
            except Exception:
                pass   # the catalog catches up at its next look at the run folders
            try:   # data.csv (and each trace's CSV) in the run's folder, always, as Settings says
                from ..export import write_csv
                write_csv(self._run_dir(run_id))
            except Exception as e:
                self.gate.log.write("export_failed", by="kelvin (automatic)", run=run_id, error=str(e)[:300])
        if not run_id or self.auto_report == "off":
            return []
        out: List[str] = []
        if "scan" in self.report_kinds:
            try:
                out = self.write_scan_report(run_id)
            except Exception as e:
                self.gate.log.write("report_failed", by="kelvin (automatic)", run=run_id, error=str(e)[:300])
        self._mark_dirty(run_id)
        return out

    def _formats(self, fmt: Optional[str] = None) -> List[str]:
        fmt = fmt or (self.auto_report if self.auto_report != "off" else "both")
        return ["pdf", "pptx"] if fmt == "both" else [fmt]

    def _collector(self) -> Collector:
        def columns(run_id: str) -> Optional[Dict[str, List[Dict[str, str]]]]:
            try:
                return self._columns(rundata.load(self._run_dir(run_id), with_rows=False))
            except Exception:   # the run's instruments are not in this lab any more
                return None
        return Collector(self.runs, self.lab, columns, self._seen_log, event_line)

    def _seen_log(self) -> List[Dict[str, Any]]:
        """The lab record's events a report or record made in this thread may hold (the kinds reports read): only
        those the viewer of this thread may see (seen_events), as recent_events shows them."""
        return self.seen_events(e for e in self.gate.log.events() if e.get("type") in LOG_TYPES or refused_command(e))

    def _own_events(self, d: Path, events: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The lab record's events a run's own report may hold (its scan report, its part of its device's and its
        project's reports), whoever's thread writes it: what everyone who may see the run may see. Shared work's and
        the run's own (whose: the same chat, project and marks as the run), never another chat's or project's
        unshared work, nor what the runs of unshared work the run's viewers may not see did."""
        marks = self._run_marks(d)
        cache: Dict[Any, Any] = {}
        unshared = self.unshared_work(marks, cache)
        own = {k: marks.get(k) or None for k in ("chat", "project", "incognito", "rules", "confidential")}
        viewer = Viewer(chat=own["chat"], project=None if own["incognito"] else own["project"],
                        allows=lambda _: True) if unshared else Viewer()   # shared work: what everyone sees
        with self.viewing(viewer):
            seen = self.seen_events(e for e in events if e.get("type") in RUN_EVENT_TYPES)

        def kept(whose: Any) -> bool:   # marks that can't be read are kept apart
            return not whose or isinstance(whose, dict) and (not self.unshared_work(whose, cache) or unshared and
                                                             {k: whose.get(k) or None for k in own} == own)
        return [e for e in seen if kept(e.get("whose"))]

    def _write_doc(self, doc: Any, base: Path, fmt: Optional[str] = None) -> List[str]:
        base.parent.mkdir(parents=True, exist_ok=True)
        out = []
        for f in self._formats(fmt):
            path = base.with_name(base.name + "." + f)
            (write_document_pdf if f == "pdf" else write_document_pptx)(doc, path)
            out.append(path.name)
        return out

    def write_scan_report(self, run_id: str, fmt: Optional[str] = None) -> List[str]:
        """The scan report, on its fixed outline, in the run's own folder: report.pdf and/or report.pptx."""
        d = self._run_dir(run_id)
        dg = report_kinds.digest(d, self.lab)
        if dg is None:
            raise KeyError("run %s has not finished" % run_id)
        part = self._collector().run(run_id, self._own_events(d, self.gate.log.events()))
        try:   # the result its report renders, into the run's record (derived.h5: result) beside its analysis
            from ..reports.result import keep
            keep(d, part.result)
        except Exception as e:   # the report goes on; the record says why it lacks it
            self.gate.log.write("report_failed", by="kelvin (automatic)", run=run_id,
                                error="its result was not kept: %s" % str(e)[:200])
        files = {p.name for p in d.iterdir() if p.is_file()} | {"report." + f for f in self._formats(fmt)}
        doc = report_kinds.scan_document(part, dg, files, dg.lab or self.lab.config.name, dg.simulated)
        return self._write_doc(doc, d / "report", fmt)

    # ------------------------------------------------------------------ device and master reports

    def _mark_dirty(self, run_id: str) -> None:
        if not ({"device", "project"} & self.report_kinds):
            return
        with self._report_lock:
            self._dirty_runs.add(run_id)
            if self._report_timer is None:
                self._report_timer = threading.Timer(self.report_delay, self.flush_reports)
                self._report_timer.daemon = True
                self._report_timer.start()

    def flush_reports(self) -> Dict[str, List[str]]:
        """Rewrite now the device and master reports that new runs have made out of date."""
        with self._report_lock:
            runs, self._dirty_runs = set(self._dirty_runs), set()
            if self._report_timer is not None:
                self._report_timer.cancel()
                self._report_timer = None
        if not runs:
            return {}
        try:
            owners = self._run_owners()
            return self.refresh_reports({owners.get(r) for r in runs})
        except Exception as e:
            self.gate.log.write("report_failed", by="kelvin (automatic)", runs=len(runs), error=str(e)[:300])
            return {}

    def _digests(self) -> List[report_kinds.Digest]:
        out = []
        for d in self.runs.iterdir():
            dg = report_kinds.digest(d, self.lab)
            if dg is not None:
                out.append(dg)
        return sorted(out, key=lambda dg: dg.run_id)

    def _run_owners(self, digests: Optional[List[report_kinds.Digest]] = None) -> Dict[str, Optional[str]]:
        """run id -> project id (None: General). A run records its project; older runs belong to the project of
        the chat that ran them."""
        from_chats: Dict[str, Optional[str]] = {}
        for pid in self.project_ids():
            for rid in self.project_chat_runs(pid):
                from_chats.setdefault(rid, pid)
        return {d.run_id: (d.project if d.attributed else from_chats.get(d.run_id))
                for d in (digests if digests is not None else self._digests())}

    def project_folder(self, project_id: Optional[str]) -> Path:
        """reports/<project>/ (General for work outside every project); two projects with one name get their ids."""
        name = self.project_info(project_id).get("name") if project_id else "General"
        safe = report_kinds.safe_name(name or "General")
        clash = [p for p in self.project_ids() if p != project_id and
                 report_kinds.safe_name(self.project_info(p).get("name") if p else "General") == safe]
        return self.reports_dir / (safe + ("_" + project_id if clash and project_id else ""))

    def refresh_reports(self, projects: Optional[Iterable[Optional[str]]] = None,
                        fmt: Optional[str] = None) -> Dict[str, List[str]]:
        """Rewrite each project's master report, its device reports, index.csv and today's history copy.
        Returns {project folder name: files written, relative to reports/}."""
        digests = self._digests()
        owners = self._run_owners(digests)
        targets = list(dict.fromkeys(projects)) if projects is not None else list(self.project_ids())
        events = self.gate.log.events()
        collector = self._collector()
        run_part = lambda run_id: collector.run(run_id, self._own_events(self.runs / run_id, events))   # noqa: E731
        written: Dict[str, List[str]] = {}
        for pid in targets:
            info = self.project_info(pid)
            ds = [d for d in digests if owners.get(d.run_id) == pid]
            folder = self.project_folder(pid)
            lab = next((d.lab for d in reversed(ds) if d.lab), self.lab.config.name)
            simulated = all(d.simulated for d in ds) if ds else all(i.simulated for i in self.lab.instruments.values())
            files: List[str] = []
            device_files: Dict[str, str] = {}
            devices = [dict(d) for d in info.get("devices") or []]
            known = {d["name"].lower() for d in devices}
            for name in sorted({d.device_name for d in ds if d.device_name and d.device_name.lower() not in known}):
                devices.append({"id": None, "name": name, "material": "", "description": ""})   # named only in plans
            if "device" in self.report_kinds:
                from ..samples import SampleBook
                samples = SampleBook(self.data_dir).all()
                for dev in devices:
                    mine = [d for d in ds if (dev.get("id") and d.device == dev["id"]) or
                            (d.device_name and d.device_name.lower() == dev["name"].lower())]
                    if dev.get("retired") and not mine:
                        continue
                    kept = self._project_sample(samples, dev, pid)   # what update_sample says, where the
                    for k in ("description", "material"):            # project's settings say nothing (Mei)
                        if not dev.get(k) and kept.get(k):
                            dev[k] = kept[k]
                    latest = {}
                    for plan in {d.plan for d in mine}:
                        done = [d for d in mine if d.plan == plan and d.ok]
                        if done:
                            latest[plan] = run_part(max(done, key=lambda d: d.started).run_id)
                    doc = report_kinds.device_document(dev, info.get("name") or "General", mine, latest,
                                                       self._mounts(events, dev["name"]), lab, simulated,
                                                       lambda key: getattr(self._spec(key), "unit", "") or "")
                    base = folder / "devices" / report_kinds.safe_name(dev["name"])
                    names = self._write_doc(doc, base, fmt)
                    device_files[dev["name"]] = "devices/" + names[0]
                    files += ["devices/" + n for n in names]
            if "project" in self.report_kinds:
                latest_any = {}
                for plan in {d.plan for d in ds}:
                    done = [d for d in ds if d.plan == plan and d.ok]
                    if done:
                        last = max(done, key=lambda d: d.started)
                        latest_any[plan] = (run_part(last.run_id), last)
                doc = report_kinds.project_document(dict(info, devices=devices), ds, latest_any, device_files, lab,
                                                    simulated)
                base = folder / (report_kinds.safe_name(info.get("name") if pid else "General") + "_master")
                names = self._write_doc(doc, base, fmt)
                files += names
                history = folder / "history"
                history.mkdir(exist_ok=True)
                today = datetime.now().strftime("%Y-%m-%d")
                for n in names:   # one dated copy per day, the last one of the day
                    (history / ("%s_master%s" % (today, Path(n).suffix))).write_bytes((folder / n).read_bytes())
            folder.mkdir(parents=True, exist_ok=True)
            report_kinds.write_index_csv(folder / "index.csv", ds)
            written[folder.name] = files + ["index.csv"]
        return written

    @staticmethod
    def _project_sample(samples: Dict[str, Dict[str, Any]], dev: Dict[str, Any],
                        pid: Optional[str]) -> Dict[str, Any]:
        """The sample record (samples.py) of a project's device, for its device report: by the device's id, else by
        its name (the project's own first), and only a record of this project's or of none. A General device named D1
        once printed another project's confidential D1 description, which matched by name in any project (review,
        2026-12-22)."""
        def ours(s: Any) -> bool:
            return isinstance(s, dict) and s.get("project") in (None, pid)
        by_id = samples.get(dev["id"]) if dev.get("id") else None
        if by_id is not None:
            return by_id if ours(by_id) else {}
        wanted = " ".join(str(dev.get("name") or "").split()).lower()
        named = [s for s in samples.values() if ours(s) and str(s.get("name", "")).lower() == wanted]
        return next((s for s in named if s.get("project") == pid), named[0] if named else {})

    @staticmethod
    def _mounts(events: List[Dict[str, Any]], device: str) -> List[Tuple[str, str]]:
        out = []
        for e in events:
            if e.get("type") in ("mount", "unmount") and str(e.get("device", "")).lower() == device.lower():
                out.append((str(e.get("wall", ""))[:16].replace("T", " "),
                            "%s by %s" % ("mounted" if e["type"] == "mount" else "taken out",
                                          done_by(e.get("by"), e.get("account")))))
        return out

    def reports_tree(self) -> Dict[str, Any]:
        """The reports folder as the Reports browser shows it: projects (master, devices, history), queues, and
        reports made on request (custom, and any older ones at the top)."""
        root = self.reports_dir
        rel = lambda p: p.relative_to(root).as_posix()   # noqa: E731
        files = lambda d: sorted((p for p in d.iterdir() if p.suffix in (".pdf", ".pptx")),
                                 key=lambda p: p.stat().st_mtime, reverse=True) if d.is_dir() else []   # noqa: E731
        projects = []
        ids = {self.project_folder(pid).name: pid or "general" for pid in self.project_ids()}
        for d in sorted(p for p in root.iterdir() if p.is_dir() and p.name not in ("queues", "custom")) \
                if root.is_dir() else []:
            pid = ids.get(d.name)
            name = (self.project_info(pid).get("name") if pid and pid != "general" else None) or d.name.replace("_", " ")
            projects.append({"name": name, "folder": d.name, "project": pid,
                             "master": [rel(p) for p in files(d)],
                             "devices": [rel(p) for p in sorted(files(d / "devices"), key=lambda p: p.name)],
                             "history": [rel(p) for p in files(d / "history")][:20]})
        return {"projects": projects, "queues": [rel(p) for p in files(root / "queues")][:30],
                "custom": [rel(p) for p in files(root / "custom") + files(root)][:40]}

    RUN_SEEN = ("script.py", "output.txt", "commands.jsonl")   # a script run's account of what ran: read, never opened

    def run_file(self, run_id: str, name: str, opening: bool = False) -> Path:
        """A file a person may open from a run's folder: its reports and its data (run.h5); and a script run's
        script.py (as it ran), output.txt and commands.jsonl, to read as text, never opened with a program (opening:
        KeyError for those: Windows could run script.py). KeyError otherwise."""
        seen = name in self.RUN_SEEN
        if not (seen or re.fullmatch(r"[\w.-]+\.(pdf|pptx|h5)", name or "")) or ".." in name:
            raise KeyError("no file %r in run %s" % (name, run_id))
        if seen and opening:
            raise KeyError("%s is shown in Kelvin, not opened with a program (a program could run it)" % name)
        path = self._run_dir(run_id) / name
        if not path.is_file():
            raise KeyError("no file %r in run %s" % (name, run_id))
        return path

    def run_files(self, run_id: str) -> List[Dict[str, Any]]:
        """The files a person may open from a run's folder (run_file); a script run's own account of what ran is
        marked view: read in Kelvin, never opened."""
        d = self._run_dir(run_id)
        order = {"report.pdf": 0, "report.pptx": 1, rundata.RUN_FILE: 2, "script.py": 3, "output.txt": 4,
                 "commands.jsonl": 5}
        files = [p for p in d.iterdir() if p.is_file() and (p.suffix in (".pdf", ".pptx", ".h5")
                                                            or p.name in self.RUN_SEEN)]
        return [dict({"name": p.name, "size": p.stat().st_size}, **({"view": True} if p.name in self.RUN_SEEN else {}))
                for p in sorted(files, key=lambda p: (order.get(p.name, 6), p.name))]

    def _run_meta(self, run_id: str) -> Dict[str, Any]:
        try:
            return rundata.meta(self._run_dir(run_id))
        except (KeyError, OSError, ValueError):
            return {}

    def make_report(self, runs: Optional[List[str]] = None, day: str = "", last: int = 0, title: str = "",
                    summary: str = "", fmt: str = "pdf", notes: Any = (), by: str = "agent",
                    references: Any = (), kind: str = "runs", device: str = "",
                    project: Optional[str] = None, pages: int = 0) -> str:
        """The make_report tool's answer. kind runs (default): the runs chosen, or today's, or else the latest.
        kind project: the project's master report, rewritten now; device: that sample's report; scan: a run's own."""
        last = max(0, int(last or 0))   # 0 or less: not given (today's, or else the latest)
        if kind in ("project", "device"):
            if fmt not in ("pdf", "pptx", "both"):
                return "no report: format must be pdf, pptx or both"
            try:
                written = self.refresh_reports([project], fmt)
            except Exception as e:
                return "no report: %s" % e
            folder = self.project_folder(project).name
            files = written.get(folder, [])
            if kind == "device":
                want = report_kinds.safe_name(device).lower()
                files = [f for f in files if f.startswith("devices/") and Path(f).stem.lower() == want]
                if not files:
                    return "no report: no device %r here (devices: %s)" % (device, ", ".join(
                        d["name"] for d in self.project_info(project).get("devices") or []) or "none yet")
            else:
                files = [f for f in files if not f.startswith("devices/") and f != "index.csv"]
            lines = ["report: %s/%s" % (folder, f) for f in files]
            lines.append("rewritten in %s; it is kept up to date after every scan" % (self.reports_dir / folder))
            return "\n".join(lines)
        if kind == "scan":
            try:
                ids = self.pick_runs(runs, day, last) if (runs or day or last) else self.pick_runs(last=1)
                made = [(r, self.write_scan_report(r, fmt)) for r in ids[-5:]]
            except (KeyError, ValueError, OSError) as e:
                return "no report: %s" % (e.args[0] if e.args else e)
            return "\n".join("scan report: runs/%s/%s (open it from the run in the Runs pane)" % (r, f)
                             for r, files in made for f in files) or "no report: no runs yet"
        try:
            ids, left = self.picked(runs, day, last)
            if not (runs or day or last):
                ids, left = self.picked(day="today")
                if not ids:
                    ids, left = self.picked(last=1)
        except (KeyError, ValueError) as e:
            return "no report: %s" % (e.args[0] if e.args else e)
        if not ids:
            return "no report: no runs %s%s" % ("on %s" % day if day else "yet", " (%s)" % not_shown(left)
                                                 if left else "")
        try:
            files = self.report(ids, title, summary, fmt, notes, by, references, pages=max(0, int(pages or 0)))
        except (ValueError, OSError) as e:
            return "no report: %s" % e
        def counted(n: int, what: str) -> str:
            return "%d %s%s" % (n, what, "" if n == 1 else "s")

        def missing(f: Dict[str, Any]) -> str:   # what the length asked left out, never silently (Adeyemi, Okafor)
            gone = list(dict.fromkeys(f.get("left_out") or []))
            if not gone:
                return ""
            return "; %s %s no %s here (%s)" % (
                ", ".join(gone[:6]) + (" and %d more" % (len(gone) - 6) if len(gone) > 6 else ""),
                "has" if len(gone) == 1 else "have", "plot" if "pages" in f else "slide",
                "each run's own report has it; more pages give them room" if "pages" in f else
                "pages: %d gives every run a slide" % f["every_run"])
        lines = ["report: %s (%s, %s)%s%s" % (f["name"], counted(len(ids), "run"),
                                              counted(f["pages"], "page") if "pages" in f else
                                              counted(f["slides"], "slide"), missing(f),
                                              "; its fonts can't show %s, printed as ?: the .pptx shows them (fmt: "
                                              "both)" % f["unshown"][:20] if f.get("unshown") else "")
                 for f in files]
        if left:   # unshared work of another project or chat is never mixed in
            lines.append("left out: %s" % unshared_runs(left))
        lines.append("saved in %s; the user can open it from the chat" % self.reports_dir)
        return "\n".join(lines)

    def reports_index(self, limit: int = 30) -> List[Dict[str, Any]]:
        """Reports made on request or by a queue, newest first (projects' reports are in reports_tree)."""
        d = self.reports_dir
        files = [p for sub in (d / "custom", d / "queues", d) if sub.is_dir() for p in sub.iterdir()
                 if p.suffix in (".pdf", ".pptx")]
        files.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
        return [{"name": p.relative_to(d).as_posix(), "size": p.stat().st_size, "format": p.suffix[1:]}
                for p in files[:limit]]

    def report_path(self, name: str) -> Path:
        """A report file by its path inside reports/ (e.g. custom/x.pdf, Graphene/devices/D3.pdf); KeyError for
        anything that is not one."""
        name = name or ""
        parts = name.split("/")
        if not re.fullmatch(r"[\w.-]+\.(pdf|pptx)", parts[-1]) or len(parts) > 3 or \
                any(not re.fullmatch(r"[\w.-]+", p) or p.startswith(".") for p in parts):
            raise KeyError("no report %r" % name)
        path = self.reports_dir.joinpath(*parts)
        if not path.is_file():   # a report a lab made before it switched folders (labfolders.py): still found
            from .. import labfolders
            earlier = labfolders.all_folders(self.home) if self.home is not None else []
            path = next((p for p in (f / "reports" / Path(*parts) for f in earlier) if p.is_file()), None)
            if path is None:
                raise KeyError("no report %r" % name)
        return path

    def _follow_lab_folder(self, lab: Lab, info: Dict[str, Any], by: str) -> None:
        """Switching labs, where nobody chose a data folder: the lab's own folder takes the runs, the record, the
        reports and the queue from now on (labfolders.py). Nothing moves: the earlier folder's runs are still found
        by their ids, and its reports by their names (report_path)."""
        if self.lab_folder is None:
            return
        try:
            new = self.lab_folder(lab, info)
        except Exception:
            return
        if new is None or Path(new).resolve() == self.data_dir.resolve():
            return
        try:
            new = writable_folder(new)
        except ValueError as e:   # the lab's folder can't be written: its data stay where they are, said in Settings
            self.data_problem = str(e)
            return
        old = self.data_dir
        later = RunFolders(new)
        for f in ([old / "runs"] if (old / "runs").is_dir() else []) + RunFolders(old).chat_folders():
            later.remember(f)
        self.gate.log.write("data_folder", by=by, moved_to=str(new), note="%s keeps its data there; what is here "
                            "stays here" % lab.config.name)
        self.data_dir = new
        frames.FOLDER = new / "frames"
        pulses.use_folder(new / "sequences")
        self.events_path = new / "events.jsonl"
        self.queue = ScanQueue(new / "queue.json")   # each lab's queue in its own folder (the old one stays there)
        if self.mounted:
            (new / "mounted.json").write_text(json.dumps(self.mounted, indent=1), encoding="utf-8")
        self._save_alarms()
        self._new_log().write("data_folder", by=by, previous=str(old), lab=lab.config.name)
        self.tidy_later()

    # ------------------------------------------------------------------ watching instruments

    def _new_monitor(self) -> Monitor:
        # it hears the gate's trips too (gate.alarm); an instrument the work under way holds, whose connection has no
        # lock to wait on (a maker's driver), it leaves to that work (in_use)
        monitor = Monitor(self.lab, self.gate, self._monitor_said, in_use=self.lock.holds)
        monitor.on_change = self._save_alarms   # a repeat folded into an alarm, a Got it: kept with the history
        from ..scanqueue import save_trouble   # its queue, alarms and watches, while they can't be saved: an alarm
        monitor.saves_trouble = lambda: save_trouble(within=[self.data_dir])
        for w in self.lab.config.watches:
            monitor.add(Watch(w["read"], w["above"], w["below"], w["for"], w["every"], list(w["then"]),
                              w["stop_run"], "lab", w["note"]))
        return monitor

    def add_watch(self, key: str, above: Optional[float] = None, below: Optional[float] = None, for_s: float = 0.0,
                  note: str = "", source: str = "person", lab_wide: bool = False) -> Dict[str, Any]:
        """A notify-only watch (actions on alarm are for the watches written in the lab config). Made while a sample
        is mounted, it is that sample's and ends when the sample is taken out, unless lab_wide (a cryostat's helium)."""
        key = self.lab.config.names.get(key, key)   # the lab's own name for it (names:): watched as its card has it
        spec = self._spec(key)
        if spec is None:
            raise KeyError("%r is not a parameter in this lab" % key)
        if not spec.numeric or spec.get_cmd is None:
            raise ValueError("%s is not a numeric reading, so it has no range to watch" % key)
        device = "" if lab_wide else str((self.mounted or {}).get("device_name") or "")
        w = self.monitor.add(Watch(key, above, below, max(0.0, float(for_s)), 10.0, [], False, source, note[:200],
                                   device=device))
        # added by unshared work, or made for the sample of unshared work: its note and its sample are that work's
        # (other chats and phones through the Kelvin hub go without them)
        whose = self._whose_now() or (self._sample_whose() if device else None)
        if whose:
            self.unshared_watches[w.id] = whose
        self._save_watches()
        view = next(v for v in self.monitor.list() if v["id"] == w.id)
        self.gate.log.write("watch", by=source, change="added", watch=w.id, rule=view["rule"], device=device or None,
                            whose=whose)
        return view

    def remove_watch(self, watch_id: str, source: str = "person") -> None:
        w = self.monitor.remove(watch_id, source, why="the watch was removed by %s" % source)   # lab config's: there
        self.unshared_watches.pop(w.id, None)
        self._save_watches()
        self.gate.log.write("watch", by=source, change="removed", watch=w.id, rule=w.rule())

    def _sample_whose(self) -> Optional[Dict[str, Any]]:
        """Whose work the mounted sample is, when it is unshared work (its project's marks); None for shared work."""
        pid = (self.mounted or {}).get("project")
        return {"project": pid} if pid and self.unshared_work({"project": pid}) else None

    def shown_sample(self, name: str = "", what: str = "the mounted sample") -> str:
        """The mounted sample's name as whoever asks in this thread may read it: what (in its place) for a chat
        outside the unshared work it belongs to."""
        name = name or str((self.mounted or {}).get("device_name") or "")
        return name if self.may_see({"project": (self.mounted or {}).get("project")}) else what

    def _end_sample_watches(self, by: str) -> List[str]:
        """The watches made for the mounted sample end when it is taken out (one outlived its sample and alarmed on
        the next one): their alarms clear, and the record and the notices say so. Lines saying what ended. The
        sample of unshared work goes unnamed in what everyone reads (the alarms, the notice), and its record is its
        own."""
        device = str((self.mounted or {}).get("device_name") or "")
        whose = self._sample_whose()
        label = "its sample" if whose else device
        ended = self.monitor.end_for(device, "%s was taken out" % label) if device else []
        if not ended:
            return []
        for w in ended:
            self.unshared_watches.pop(w.id, None)
        self._save_watches()
        for w in ended:
            self.gate.log.write("watch", by=by, change="ended", watch=w.id, rule=w.rule(), device=device, whose=whose)
        rules = "; ".join(w.rule(self.lab.resolve(w.key)[1].unit) for w in ended)
        self.tell("watch", "Watches ended with %s" % ("a sample of unshared work" if whose else device), rules,
                  bool(whose))
        return ["%d watch%s made for %s ended with it: %s" % (len(ended), "" if len(ended) == 1 else "es",
                                                                self.shown_sample(device, "the sample"), rules)]

    def acknowledge_alarm(self, alarm_id: str, by: str = "human", channel: str = "portal",
                          device: Optional[str] = None) -> bool:
        """A person's Got it: kept with the alarm and in the lab's record, with who said it and where."""
        from .approval import who_text
        who = who_text({"account": self.user, "channel": channel, "device": device})
        a = self.monitor.acknowledge(alarm_id, who)
        if a is None:
            return False
        if not getattr(a, "just_acknowledged", True):   # it was already: the record has it once
            return True
        self.gate.log.write("alarm_ack", by=by, alarm=a.id, text=a.text, account=self.user, channel=channel,
                            device=device)
        return True

    def alarms_reach(self) -> str:
        """Where alarms reach people now, in words, for the agent's watch and queue_start (it once promised the person
        alarms would reach them away from the lab, with nothing set up to do it)."""
        away = self.notifier.away("alarm")
        if away:
            return "alarms show in the portal on this computer and reach people away from it through " + ", ".join(away)
        return ("alarms show only in the portal on this computer: nothing is set up to reach anyone away from it "
                "(Settings → Notifications for email or a webhook such as ntfy; Settings → Phone for the Kelvin "
                "iPhone app)")

    # ------------------------------------------------------------------ watches and alarms outlast a restart

    WATCHES = "watches.json"   # the person's and the agent's watches, by lab, next to the queue
    ALARMS = "alarms.json"     # the latest alarms, on or cleared

    def _escalate(self, request: Dict[str, Any]) -> bool:
        """A request nobody answered at the computer (WebApprover.escalate): it goes to people away from it as an
        alarm (the Kelvin app on a phone, email, a webhook) and waits for their answer, instead of being
        declined after a few minutes and ending the night's queue. False when Kelvin can reach nobody away from the
        computer: then it is declined, as before."""
        if not self.notifier.reaches_away("alarm"):
            return False
        until = time.strftime("%H:%M", time.localtime(request.get("until") or time.time()))
        self.gate.log.write("approval_escalated", by="kelvin", request=request.get("title"), until=until)
        self.tell("alarm", "Waiting for your answer: %s" % request.get("title"),
                  "Nobody answered at the Kelvin computer. Kelvin waits until %s for an answer from your phone (the "
                  "Kelvin app) or the computer; then it declines%s. Asked: %s" % (
                      until, ", and the queue pauses there" if self.queue.state in ("running", "pausing") else "",
                      "; ".join(request.get("items") or [])[:300]), bool(request.get("unshared")))
        return True

    def _monitor_said(self, kind: str, title: str, text: str = "") -> Any:
        """The monitor raised or cleared an alarm: kept with the alarm history, then told to people. One that says
        the note of a watch unshared work added is marked so: phones through the Kelvin hub get its reading, not its
        note."""
        notes = [w.note for i, w in list(self.monitor.watches.items()) if i in self.unshared_watches and w.note] \
            if getattr(self, "monitor", None) is not None else []
        try:   # people first: the alarms' file after, never in their way (a data folder on a share may stall)
            return self.tell(kind, title, text, any(n in text for n in notes))
        finally:
            self._save_alarms()

    def _save_alarms(self) -> None:
        """The alarms kept, as the monitor keeps them: every one nobody has said Got it to, and the newest of the
        others. Written by a thread of its own, the latest only (scanqueue._write_later): never waited for here."""
        from ..scanqueue import _write_later
        try:
            _write_later(self.data_dir / self.ALARMS, json.dumps(
                {"alarms": [a.view() for a in list(self.monitor.alarms)]}, indent=1, ensure_ascii=False))
        except (OSError, ValueError, TypeError):
            pass

    def _restore_alarms(self, merge: bool = False) -> List[Dict[str, Any]]:
        """The alarm history as Kelvin kept it (who said Got it, how often each went up), back in the monitor. One
        still on when Kelvin stopped can't be known to be on now: it shows as ended by the stop (its watch raises it
        again if it still holds). Returns those. merge: a person signing in, their folder's alarms beside the ones
        the monitor has (one it has already is its own, newer); one on when Kelvin stopped that the restart's card
        can't say any more waits for their Got it. Signing in once wrote the monitor's list over theirs, unread."""
        from ..monitor import Alarm
        try:
            from ..scanqueue import _written
            _written(self.data_dir / self.ALARMS, 2.0)
            data = json.loads((self.data_dir / self.ALARMS).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        kept, was_on = [], []
        known = {(a.id.replace("was-", ""), a.raised) for a in list(self.monitor.alarms)} if merge else set()
        for v in (data.get("alarms") if isinstance(data, dict) else None) or []:
            try:
                a = Alarm.restore(dict(v, id="was-" + str(v["id"]).replace("was-", "")))
            except (KeyError, TypeError, ValueError):
                continue
            if (a.id.replace("was-", ""), a.raised) in known:
                continue
            if a.cleared is None:
                was_on.append(a.view())
                a.cleared, a.cleared_text = time.time(), "Kelvin stopped"
                a.text += " (on when Kelvin stopped)"
                if not merge or self._incident_due:   # the restart's card says it: that is the Got it
                    a.acknowledged, a.acknowledged_by = True, a.acknowledged_by or "the restart's card"
            kept.append(a)
        with self.monitor._lock:
            if merge:
                self.monitor.alarms[:] = sorted(list(self.monitor.alarms) + kept, key=lambda a: a.latest,
                                                reverse=True)
            else:
                self.monitor.alarms[:] = kept
        self.monitor.trim()
        return was_on

    def alarms_view(self) -> List[Dict[str, Any]]:
        """The alarms for the portal and the phones (/api/state): every one nobody has said Got it to yet, still on or
        not, and the latest 20 with their history, newest first."""
        alarms = list(self.monitor.alarms)
        return [a.view() for n, a in enumerate(alarms) if n < 20 or not a.acknowledged]

    def _saved_watches(self) -> Dict[str, Any]:
        from ..scanqueue import _written
        _written(self.data_dir / self.WATCHES, 2.0)   # a save of them still being written lands first
        try:
            data = json.loads((self.data_dir / self.WATCHES).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data.get("labs") if isinstance(data, dict) and isinstance(data.get("labs"), dict) else {}

    def _save_watches(self) -> None:
        """This lab's person and agent watches, kept next to the queue (the lab's own are in its config)."""
        labs = self._saved_watches()
        labs[self.lab.config.name] = [dict({"read": w.key, "above": w.above, "below": w.below, "for": w.for_s,
                                            "every": w.every, "source": w.source, "note": w.note, "device": w.device},
                                           **({"whose": self.unshared_watches[w.id]}
                                              if w.id in self.unshared_watches else {}))
                                      for w in list(self.monitor.watches.values()) if w.source != "lab"]
        from ..scanqueue import _write_later   # by a thread of its own, the latest only, waited for a moment at most
        try:
            _write_later(self.data_dir / self.WATCHES, json.dumps({"labs": labs}, indent=1, ensure_ascii=False)) \
                .wait(0.5)
        except (OSError, ValueError, TypeError):
            pass

    def _restore_watches(self) -> Dict[str, List[str]]:
        """The person's and agent's watches kept for this lab, watched again: each comes back unless one like it is
        on already; one whose reading the lab no longer has, or made for a sample that is no longer mounted, is
        dropped, and said so once (the restart's card)."""
        back, dropped = [], []
        have = {(w.key, w.above, w.below, w.for_s) for w in self.monitor.watches.values()}
        mounted = str((self.mounted or {}).get("device_name") or "")
        for v in self._saved_watches().get(self.lab.config.name) or []:
            try:
                key, for_s = str(v["read"]), max(0.0, float(v.get("for") or 0))
                if (key, v.get("above"), v.get("below"), for_s) in have:
                    continue
                device = str(v.get("device") or "")
                if device and device != mounted:   # unshared work's sample goes unnamed on the restart's card
                    raise ValueError("made for %s, which is no longer mounted" % ("its sample" if v.get("whose")
                                                                                 else device))
                w = self.monitor.add(Watch(key, v.get("above"), v.get("below"), for_s, float(v.get("every") or 10),
                                           [], False, str(v.get("source") or "person"), str(v.get("note") or "")[:200],
                                           device=device))
                if isinstance(v.get("whose"), dict):   # unshared work's watch stays its own
                    self.unshared_watches[w.id] = v["whose"]
                have.add((key, w.above, w.below, for_s))
                back.append(w.rule(self.lab.resolve(key)[1].unit))
            except (KeyError, TypeError, ValueError) as e:
                dropped.append("%s (%s)" % (v.get("read") if isinstance(v, dict) else v, e.args[0] if e.args else e))
        if dropped:
            self._save_watches()
        self.restored = {"back": back, "dropped": dropped}
        return self.restored

    # ------------------------------------------------------------------ in the background: after a restart, and idle

    def start_watching(self) -> "LabRuntime":
        """What runs beside the agent: the monitor's watches; and every few seconds the check of what the last stop
        left (once, when the instruments are connected) and of outputs left on with nothing happening."""
        self.monitor.start()
        if self._watching is None:
            self._watching_stop.clear()
            self._watching = threading.Thread(target=self._keep_watch, name="kelvin-idle", daemon=True)
            self._watching.start()
        return self

    def stop_watching(self) -> None:
        self._watching_stop.set()
        self.monitor.stop()
        if self._watching is not None:
            self._watching.join(timeout=5)
            self._watching = None

    def clear_bus(self, bus: str = "GPIB0", by: str = "agent") -> str:
        """A GPIB bus that stopped answering, brought back: an interface clear (every instrument on it stops talking
        and listening), then each instrument on it cleared and asked who it is until it answers as itself (a reply it
        still owed is read off), the one that stopped answering first left out as not connected (most likely what hung
        the bus; reconnect_instrument brings it back). No setting and no output changes. A person decides while
        something measures (a device clear ends a measurement in progress); otherwise Kelvin does it, and says so (a
        person's own click goes ahead). A field test's bus came back at once this way, after 45 minutes."""
        from ..adapters import BUSES, bus_of, bus_words, interface_clear
        from ..instrument import Unavailable
        on = {n: i for n, i in list(self.lab.instruments.items()) if not i.simulated
              and bus_of(i.config.address) == bus}
        if not on:
            return "no instrument of this lab is on %s (its GPIB buses: %s)" % (bus, ", ".join(sorted(
                self.lab.buses())) or "none")
        names = sorted(n for n, i in on.items() if i.enabled)
        if not names:   # an interface clear reaches every instrument on the bus: none of them is Kelvin's to reach now
            return ("not cleared: every instrument of this lab on %s is disconnected from Kelvin; an interface clear "
                    "would reach them all" % bus_words(bus))
        first = self.lab.first_silent(names) if len(names) > 1 else None
        if not by.startswith("human"):
            from ..others import holders
            measuring = (self.live or {}).get("status") == "running" or self.queue.state in ("running", "pausing")
            elsewhere = sorted(n for n, i in on.items() if not i.enabled)   # a person's: another program may use them
            programs = holders()
            request = ApprovalRequest("Clear %s?" % bus_words(bus), [
                "An interface clear, then each instrument on it cleared and asked who it is (%s). Their settings and "
                "output levels stay as they are; a sweep or measurement in progress on them ends." % ", ".join(names)]
                + (["%s stopped answering first: it is left out until it is reconnected." % first] if first else [])
                + (["The interface clear also reaches %s, disconnected from Kelvin: another program may be using "
                    "%s." % (", ".join(elsewhere), "it" if len(elsewhere) == 1 else "them")] if elsewhere else [])
                + (["Running now: %s." % ", ".join(programs)] if programs else [])
                + ([] if bus in BUSES.hung else ["%s answers now: Kelvin hasn't found it hung." % bus_words(bus)]))
            plain = bus in BUSES.hung and not measuring and not elsewhere and not programs
            if not plain or not self.gate.auto_simple(request, "the bus is hung, nothing measures on it, and no "
                                                               "other program is running"):
                if not self.gate.ask(request):
                    note = " (%s)" % request.note if request.note else ""
                    return "declined: %s is left as it is%s" % (bus_words(bus), note)

        def run() -> str:
            said, answered = [], 0
            gen = self.gate.stop_generation
            from ..adapters import Hung, stoppable
            with BUSES.through(bus):
                try:
                    interface_clear(bus)
                except Exception as e:
                    return "could not clear %s: %s" % (bus_words(bus), str(e).splitlines()[0][:200] if str(e)
                                                       else type(e).__name__)
                wedged = ""
                for n in names:
                    inst = on[n]
                    if self.gate.stop_generation != gen:   # a stop: the rest are left as they are
                        said.append("%s not tried: %s" % (n, self.stop_said()))
                        continue
                    if wedged:   # the adapter's driver didn't return for one: each other would only wait as long
                        said.append("%s not tried: %s" % (n, wedged))
                        continue
                    if n == first:   # set aside, as one that could not be connected: no command or query is sent to
                        # it, only a selected device clear and a serial poll, which ask it nothing to parse (a query to it
                        # hung the bus again: field report 2026-12-08), and the card's way out of a loop is named
                        polled = self._poll_left_out(n, inst, gen)
                        try:
                            inst.backend.close()
                        except Exception:
                            pass
                        inst.backend = Unavailable(n, "left out after %s hung: it stopped answering first (after %s);"
                                                      " reconnect it once it is checked" % (
                                                          bus_words(bus), inst.health.first_failed or "a command"))
                        said.append("%s left out (it stopped answering first)%s" % (n, polled))
                        continue
                    backend = inst.backend
                    resync = getattr(backend, "resync", None)
                    try:   # a person's Stop ends the wait (the call left in the driver)
                        with stoppable(lambda: self.gate.stop_generation != gen):
                            if getattr(backend, "broken", "") and getattr(backend, "reopen", None) is not None:
                                inst.reopen(person=True)   # its session was set aside (a call that never came back)
                            elif resync is not None:
                                resync()
                        inst.health.answered()
                        answered += 1
                        said.append("%s answers%s" % (n, self._still_away(n, inst)))
                    except Exception as e:
                        said.append("%s: %s" % (n, str(e).splitlines()[0][:160] if str(e) else type(e).__name__))
                        if isinstance(e, Hung) or isinstance(getattr(e, "__cause__", None), Hung):
                            wedged = "the adapter's driver didn't return for %s" % n
            if names and not answered and len(names) > (1 if first else 0):
                self.gate.log.write("bus_cleared", by=by, bus=bus, results=said, answered=0)
                return ("%s still doesn't answer after an interface clear (%s): check the instruments on it, the GPIB "
                        "cables and the adapter (NI MAX's Reset of the board too)" % (bus_words(bus), "; ".join(said)))
            self.monitor.bus_cleared(bus, "%s cleared (%s)" % (bus_words(bus), by))
            self.gate.log.write("bus_cleared", by=by, bus=bus, results=said, answered=answered,
                                beside=beside or None)
            self.lab_changed("bus")
            return "cleared %s%s: %s" % (bus_words(bus), " beside %s" % beside if beside else "",
                                         "; ".join(said) or "nothing on it is switched on")
        # a bus that isn't answering is cleared beside whatever has the lab: the work that has it may be the very one
        # waiting on the bus (a field test's queue waited behind a hung GPIB bus, and its person's Clear GPIB0 was
        # refused, "busy with the queue", until Kelvin was restarted). The clear changes no setting or output
        beside = ""
        stuck = any(time.time() - since > STUCK_S for n in names for _, since in list(on[n].asking.values()))
        if (bus in BUSES.hung or stuck or any(on[n].health.fails for n in names)) and \
                self.lock.owner()[0] is not None and self.lock.owner()[0] != threading.get_ident():
            beside = self.held_by()
            return run()
        return self._do("clearing %s" % bus_words(bus), run, uses=list(on))

    def _poll_left_out(self, name: str, inst: Any, gen: int) -> str:
        """For the instrument clear_bus leaves out: a selected device clear and a serial poll of it alone (its backend's
        poll), what its status byte says, and the card's own way out of a trigger loop it may be in (an action that
        sends ABORt: the Keithley 2400's Stop continuous mode), which goes through the gate as any action does: words
        to add to its "left out", "" when it has neither (not a VISA instrument)."""
        from ..adapters import stoppable
        poll = getattr(inst.backend, "poll", None)
        words = ""
        if poll is not None:
            try:
                with stoppable(lambda: self.gate.stop_generation != gen):
                    stb = poll()
                bits = [w for bit, w in ((4, "a reply waits to be read"), (5, "an event is set (an error?)"),
                                         (2, "its error queue isn't empty"), (6, "it asks for service")) if stb >> bit & 1]
                words = "; a selected device clear and a serial poll reached it (status byte %d%s)" % (
                    stb, ": " + ", ".join(bits) if bits else "")
            except AttributeError:
                pass
            except Exception as e:
                words = "; even a selected device clear and a serial poll didn't reach it (%s)" % (
                    str(e).splitlines()[0][:120] if str(e).strip() else type(e).__name__)
        stop = next((key for key, a in (inst.card.actions or {}).items()
                     if any(re.match(r"^\s*:?ABOR", str(c), re.I) for c in (a.send or []))), None)
        if stop:
            action = inst.card.actions[stop]
            when = getattr(action, "drives_when", None)
            words += ("; if it is stuck in a trigger loop (continuous measurement), its card's %s ends it: do_action %s "
                      "%s%s, then reconnect_instrument %s" % (
                          getattr(action, "label", "") or stop, name, stop,
                          " (it can switch its %s off: a person decides while it is on)" % when if when else
                          " (it drives the sample: a person decides)" if getattr(action, "drives", False) else "",
                          name))
        return words

    def close_instruments(self, within: float) -> List[str]:
        """Every instrument let go of as Kelvin quits (Lab.close), each on a thread of its own: the ones still closing
        after `within` seconds, left as they are. VISA itself is closed last, once every session of it is (closed by
        Python's exit instead, it complained of sessions gone before it). A field test's Kelvin quit without closing
        its camera, and the camera library stayed unusable for every program until the computer's processes were
        ended.

        Once: Kelvin's quit calls it again when the portal's own closing never got this far (desktop._stop_server).
        A call while another is still closing waits for that one, `within` seconds at most, and closes nothing a second
        time: two closings of one camera at once could upset its library."""
        if not self._closing.acquire(timeout=max(0.0, within)):
            return [STILL_CLOSING]
        try:
            if self._closed is None:
                from ..drivers import closing_now
                stuck = self.lab.close(within=within, quitting=True)
                slow = set(closing_now())   # LightField closing as a person closes it: no VISA session of its own
                if not [n for n in stuck if n not in slow]:
                    from ..adapters import close_resource_manager
                    close_resource_manager()
                self._closed = stuck
            return list(self._closed)
        finally:
            self._closing.release()

    def _keep_watch(self) -> None:
        while not self._watching_stop.wait(BACKGROUND_S):
            try:
                self._incident_check()
                self._idle_check()
            except Exception:   # never the end of watching
                pass

    def _away(self, inst: Any, specs: Iterable[ParamSpec]) -> List[str]:
        """These drives of an instrument that are away from safe now, as read, by their place (gate.Place): ["smu.V
        1 V", "magnet.B 0 T (magnet.B_actual 1.5 T)", ...]. A restart's card once left out a field set to 0 T that
        was still ramping down, while lab_status called it away (review of 0.3.61)."""
        out = []
        for spec in specs:
            try:
                where = self.gate.place(inst, spec)   # None set: not set since Kelvin connected, no read-back
                if where.set is not None and not isinstance(where.set, str) and where.away():
                    out.append(where.said())
            except Exception:
                continue
        return out

    def _outputs_on(self) -> Dict[str, List[str]]:
        """What applies something to the sample now (a source, an excitation, light, RF; not temperature, field or
        positions), read from the instruments: {instrument: its drives away from safe}. An instrument with an output
        switch (a card's enables, or what a level applies_when) is on when a switch is; one without, when any drive
        is away from safe. The caller holds the lock."""
        on: Dict[str, List[str]] = {}
        for name, inst in self.lab.instruments.items():
            if not inst.enabled or not protection.applies_to_sample(inst.card):
                continue
            named = {s.applies_when for s in inst.card.drives if s.applies_when}
            switches = [s for s in inst.card.drives if s.enables or s.name in named]
            if self._away(inst, switches or inst.card.drives):
                on[name] = self._away(inst, inst.card.drives)
        return on

    def _outputs_to_safe(self, names: Iterable[str], by: str, hold: bool = True) -> List[str]:
        """hold=False: a person's press, which the lab config's hold (for stops) doesn't apply to (gate.to_safe)."""
        lines: List[str] = []
        started = time.time()
        with self.gate.acting_as(by):   # side by side (gate.to_safe_many)
            lines += [r.message for r in self.gate.to_safe_many(list(names), hold)]
        self._look_after(started)
        return lines

    def left_on(self, look: bool = False, names: Optional[Iterable[str]] = None) -> List[str]:
        """What is away from safe now, read from the instruments, in words: what a stop left on (a stop once left a
        laser emitting 6 mW with its shutter open, and a magnet at -2.5 T, and nothing said so). Each output that
        reaches the sample with its levels, and temperature, field and the like, a set point with its reading: one set
        to safe whose reading is still away too (a field ramping down, or held up by a rate of 0, which it says; one
        at 2.5 T was once left out). A level whose switch is off doesn't reach the sample and isn't listed, nor is how
        a drive is applied (its rate, range, current limit). What reaches the sample comes first. The caller holds the
        lock; look: it doesn't, and each instrument is only looked at (Lab.snapshot's looks: one that isn't answering
        now is named, not waited for, and none waits behind other work that has its connection). names: only these
        instruments."""
        from ..instrument import patience
        from ..lab import LOOK_S, not_now
        out: List[str] = []
        quiet: Dict[str, str] = {}   # a GPIB bus one of whose instruments didn't answer in this look
        only = None if names is None else set(names)
        for name, inst in sorted(self.lab.instruments.items(),
                                 key=lambda kv: not protection.applies_to_sample(kv[1].card)):
            if not inst.enabled or only is not None and name not in only:
                continue
            if not look:
                out += self._left_on_of(name, inst)
                continue
            why = (not_now(inst) or self.lab._bus_held(inst, quiet)) if inst.card.drives else None
            if why:
                out.append("%s couldn't be read (%s)" % (name, why))
                continue
            with patience(LOOK_S):
                out += self._left_on_of(name, inst, look=True, quiet=quiet)
        return out

    def _left_on_of(self, name: str, inst: Any, look: bool = False,
                    quiet: Optional[Dict[str, str]] = None) -> List[str]:
        """What of one instrument is away from safe now, as left_on says it. look: a drive that couldn't be read now
        (the call a Stop left in its driver still there, its connection busy) is said as such, as it may be on: a
        report of "nothing is left on" never stands for one Kelvin didn't read."""
        out: List[str] = []
        hows = {n for p in inst.card.drives for n in (p.rate_param, p.range_param, p.autorange_param,
                                                      p.current_limit) if n}
        for spec in inst.card.drives:
            if spec.name in hows or spec.type in ("str", "trace", "image") or \
                    (spec.get_cmd is None and spec.name not in inst._last):
                continue
            try:
                v = inst.read(spec.name)
                if v is None:
                    continue
                unread = ""
                try:
                    there = inst.read(spec.readback) if spec.readback and spec.ramp == "instrument" else None
                except Exception as e:   # its reading can't be read: not known to be at safe, said so (gate.Place)
                    there, unread = None, str(e).splitlines()[0][:100] if str(e) else type(e).__name__
                where = place_of("%s.%s" % (name, spec.name), spec, v, there, unread)
                if not where.away():
                    continue
                switch = self.gate._switch_of(inst, spec)
                state = self.gate._current(inst, switch) if switch is not None else None
            except Exception as e:
                if look:
                    out.append("%s.%s couldn't be read now (%s)" % (
                        name, spec.name, str(e).splitlines()[0][:100] if str(e) else type(e).__name__))
                    from ..adapters import Hung, timed_out
                    from ..instrument import Busy, GaveUp, InstrumentLost, Stopped
                    if isinstance(e, (Busy, InstrumentLost, Stopped)) or timed_out(e):
                        # it doesn't answer now, or another exchange has it: each other drive would wait as long
                        rest = [s.name for s in inst.card.drives[inst.card.drives.index(spec) + 1:]
                                if s.name not in hows and s.type not in ("str", "trace", "image")]
                        if rest:
                            out.append("%s couldn't be read either: %s" % (", ".join(rest), name))
                        from ..lab import _gpib
                        bus = _gpib(inst)
                        if quiet is not None and bus and (timed_out(e) or isinstance(e, Hung) or
                                                          isinstance(e.__cause__, Hung) or
                                                          isinstance(e, GaveUp)):
                            quiet[bus] = "%s didn't answer on %s" % (name, bus)
                        break
                continue
            if state is not None and switch.distance(state) == 0:
                continue   # its switch is off: it doesn't reach the sample
            text = "%s.%s %s" % (name, spec.name, spec.show(v))
            notes = []
            if spec.readback:
                if where.unread:   # set to safe, maybe: a reading that can't be had is never taken for one at safe
                    notes.append("%s can't be read now (%s)" % (spec.readback, where.unread))
                try:
                    if not where.unread:
                        notes.append("%s %s" % (spec.readback, inst.spec(spec.readback).show(inst.read(spec.readback))))
                except Exception:
                    pass
                stuck = self.gate._no_rate(inst, spec)   # Bring to safe doesn't change a rate: say what does
                if stuck:
                    notes.append(stuck)
            out.append(text + (" (%s)" % "; ".join(notes) if notes else ""))
        return out

    def _after_stop(self, by: str, gen: int) -> None:
        """Once the work a person's Stop ended has finished its safe-stop steps, say what is left on: in the record,
        as a notice, and on a card above the chat with Bring to safe (unless the restart's card is showing). A later
        stop says it instead. Never raises: lab_status says what is on anyway."""
        try:
            # the stopped work lets go of the lab first; meanwhile nothing is taken (a field test's every Stop held the
            # whole lab for its report, the lab frozen again behind an instrument still hung), then each instrument is
            # only looked at: one that isn't answering is named, not waited for
            end = time.monotonic() + AFTER_STOP_S
            while self.lock.owner()[0] is not None or self.queue.state == "pausing":
                if time.monotonic() >= end or self.gate.stop_generation != gen:
                    return
                time.sleep(0.2)
            if self.gate.stop_generation != gen:
                return
            left = self.left_on(look=True)
            self.gate.log.write("left_on", by="kelvin", stopped_by=by, left=left or None)
            if self.incident is not None and self.incident.get("kind") != "stop":
                return   # the restart's card says more, and stays
            self.incident = None if not left else {
                "kind": "stop", "at": datetime.now().isoformat(timespec="seconds"), "by": by, "outputs": [],
                "on": left, "away": [], "runs": [], "queue": [], "alarms": [], "watches": {}, "unattended": False,
                "safe": []}
            if left:
                self.notifier("run", "Stopped: still on", ", ".join(left)[:300])
        except Exception:
            pass

    @contextlib.contextmanager
    def _rescue_lab(self) -> Iterator[str]:
        """The lab for a person's rescue (Bring to safe, the restart card's Safe), once the work a Stop ended lets go of
        it, waited for RESCUE_WAIT_S at most; past that the rescue goes ahead beside it (moves toward safe only, each
        instrument's exchanges bounded), and the line yielded says so ("" when it has the lab). A field test's Bring to
        safe waited with no end behind a run stuck on a hung bus, then acted, unannounced, when that run let go."""
        # stopped work on its way to safe (a ramp's steps: gate.going_to_safe) is waited for, up to RESCUE_MAX_S: two
        # ramps of one drive would interleave. Anything else (an exchange that hasn't come back, a bus's clear on a
        # wedged adapter, a run's record on a stalled share) only RESCUE_WAIT_S: none of it brings anything to safe
        took, began, stuck = False, time.monotonic(), None
        while not took:
            took = self.lock.acquire(timeout=0.5)
            if took:
                break
            waited = time.monotonic() - began
            owner, scope = self.lock.owner()
            if owner is not None and scope is not None and not scope:
                stuck = "its record and report, which use no instrument"   # no instrument of it: beside at once
                break
            stuck = self._still(STUCK_S)
            ramping = self.gate.going_to_safe() and stuck is None
            if (waited >= RESCUE_WAIT_S and not ramping) or waited >= RESCUE_MAX_S:
                break
        said = "" if took else ("the stopped work (%s) hadn't let go of the lab after %s%s, so this went ahead beside it"
                                % (self.held_by(), _dur(time.monotonic() - began),
                                   " (it waits for %s)" % stuck if stuck else ""))
        try:
            yield said
        finally:
            if took:
                self.lock.release()

    def bring_to_safe(self, by: str = "human") -> List[str]:
        """A person's Bring to safe (the Lab panel; the card after a Stop): what runs stops, then every instrument
        goes to the safe values its card declares (gate.all_to_safe): outputs off, levels to safe, a field ramped
        down, a heater off. Positions and a drive's rate stay. Pressing it is the approval: nothing asks. Says what it
        did, and what is still on."""
        self.stop(by, note="bring to safe", report=False)
        with self._rescue_lab() as beside:
            started = time.time()
            with self.gate.acting_as(by):
                lines = [r.message for r in self.gate.all_to_safe(by)] or ["everything was at safe already"]
            left = self.left_on(look=True)   # only looked at: never behind a call a Stop left in a driver
            if not beside:
                self._look_after(started)
        if beside:
            lines.insert(0, beside)
        if self.incident is not None and self.incident.get("kind") == "stop":
            self.incident = None   # done: the card goes
        self.gate.log.write("bring_to_safe", by=by, steps=lines, left=left or None)
        return lines + (["still on: %s" % ", ".join(left)] if left else [])

    def _incident_check(self) -> None:
        """Once after Kelvin starts, when its instruments are connected: what the last stop left behind, on a card
        until a person dismisses it. Outputs on (sources, light, RF away from safe), runs and a queue it cut short,
        alarms that were on, watches it couldn't bring back; with them, the other drives away from safe. When the
        work it cut short ran unattended (a queue), the outputs go to safe at once; otherwise the card offers it."""
        if not self._incident_due or self.lab.connecting:
            return
        # what an unattended queue left on goes to safe first: the queue knows it was cut short, no runs need reading
        if not self._acted and getattr(self.queue, "cut_short", None) and self._safe_early is None:
            if not self.lock.acquire(timeout=1.0):
                return   # Kelvin is busy: next time
            try:
                outputs = self._outputs_on()
                self._early_on = outputs   # what was on: the card lists it, as it found it
                self._safe_early = self._outputs_to_safe(sorted(outputs), "kelvin (after a restart)") if outputs else []
            finally:
                self.lock.release()
        # the runs a crash ended, found by the start's tidy, or by one here, never with the lab held (a walk of every
        # run, minutes on a big share): the lab is taken only for the outputs and the card
        if not self._tidy_lock.acquire(False):
            return   # the start's tidy still walks the runs: next time
        try:
            if not self._tidied:
                self._tidy_now()
        except Exception as e:   # the runs can't be walked now (their share gone): the card goes up all the same
            self._tidied = True
            logging.getLogger("kelvin").warning("the runs could not be tidied at the restart's check: %s", e)
        finally:
            self._tidy_lock.release()
        if not self.lock.acquire(timeout=1.0):
            return   # Kelvin is busy: next time
        try:
            self._incident_due = False
            outputs = {} if self._acted else self._outputs_on()
            early = dict(self._early_on or {})   # what went to safe already: listed as it was found
            outputs = dict(early, **{n: v for n, v in outputs.items() if n not in early})
            away = []   # temperature, field, positions: as they were (a person decides; going to safe could warm up)
            for inst in self.lab.instruments.values():
                if inst.enabled and not protection.applies_to_sample(inst.card):
                    away += self._away(inst, inst.card.drives)
            cut = list(getattr(self.queue, "cut_short", []))
            queue = [i.name for i in cut]
            runs = list(self.interrupted)
            unattended = bool(queue)
            marks: Dict[str, Any] = {"runs": {}, "queue": [self._unshared_marks(i.whose()) for i in cut]}
            for run_id in runs:
                try:
                    meta = rundata.meta(self.runs / run_id)
                except Exception:
                    meta = {"unshared": True}   # whose it was can't be read: kept apart
                unattended = unattended or bool(meta.get("queue"))
                if self._unshared_marks(meta):
                    marks["runs"][run_id] = self._unshared_marks(meta)
            alarms = [a["text"] for a in self.alarms_before]
            if not (outputs or runs or queue or alarms or self.restored["dropped"]):
                if self.restored["back"]:
                    self.notifier("alarm", "Kelvin restarted: your watches are back",
                                  "; ".join(self.restored["back"])[:300])
                return
            incident: Dict[str, Any] = {
                "at": datetime.now().isoformat(timespec="seconds"), "outputs": sorted(outputs),
                "on": sum((outputs[n] for n in sorted(outputs)), []), "away": away, "runs": runs, "queue": queue, "alarms": alarms, "watches": dict(self.restored),
                "unattended": unattended, "safe": [], "marks": marks}
            rest = sorted(n for n in outputs if n not in early)
            if unattended and rest:   # nobody was there when it stopped: what reaches the sample goes to safe now
                incident["safe"] = self._outputs_to_safe(rest, "kelvin (after a restart)")
            if self._safe_early:   # gone to safe already, while the start's tidy went on
                incident["safe"] = list(self._safe_early) + list(incident["safe"])
            self.incident = incident
            with self.viewing(Viewer()):   # what everyone reads (the record, the notice): unshared work unnamed
                shown, said = self.incident_view() or {}, "; ".join(self.incident_lines())
            self.gate.log.write("incident", by="kelvin", **{k: v for k, v in shown.items()
                                                            if v and k not in ("at", "lines")})
            for run_id, whose in marks["runs"].items():   # and unshared work's own record of what was cut short
                self.gate.log.write("cut_short", by="kelvin", run=run_id, whose=whose)
            for item, whose in zip(cut, marks["queue"]):
                if whose:
                    self.gate.log.write("cut_short", by="kelvin", item=item.name, whose=whose)
            self.notifier("alarm", "Kelvin restarted: check the lab", said[:300])
        finally:
            self.lock.release()

    def _unshared_marks(self, marks: Any) -> Optional[Dict[str, Any]]:
        """The marks (WHOSE) of unshared work, as its records keep them; None for shared work."""
        return {k: marks[k] for k in WHOSE if marks.get(k)} if self.unshared_work(marks) else None

    def _incident_unseen(self, i: Dict[str, Any]) -> Tuple[set, set]:
        """The runs, and the queue items (by place), a restart cut short that the viewer of this thread may not see."""
        marks = i.get("marks") or {}
        runs = set(self._hidden_runs()) if i.get("runs") else set()
        runs |= {r for r, m in (marks.get("runs") or {}).items() if not self.may_see(m)}
        whose = marks.get("queue") or []
        return runs, {k for k, m in enumerate(whose) if m and not self.may_see(m)}

    def incident_view(self) -> Optional[Dict[str, Any]]:
        """The card after a restart (or a person's Stop) as the viewer of this thread may read it (/api/state, phones
        through the Kelvin hub, the record): runs and queue items of unshared work it may not see go unnamed."""
        lines = self.incident_lines()   # first: a Stop's notice with nothing left on goes by itself
        i = self.incident
        if not i:
            return None
        runs, items = self._incident_unseen(i)
        return dict({k: v for k, v in i.items() if k != "marks"},
                    runs=["a run of unshared work" if r in runs else r for r in i.get("runs") or []],
                    queue=["an item of unshared work" if k in items else n for k, n in enumerate(i.get("queue") or [])],
                    lines=lines)

    def incident_lines(self) -> List[str]:
        """The restart's card in words (lab_status, notices); or, after a person's Stop, what it left on. Unshared work
        it cut short is counted, not named, for a viewer outside it."""
        i = self.incident
        if not i:
            return []
        if i.get("kind") == "stop":   # what is on now: one set to safe since (by hand, Hands on) drops out
            on = self._still_on(i["on"])
            if not on and not i["safe"]:
                self.incident = None   # nothing it left on is on any more: the notice goes by itself
                return []
            return (["still on: %s" % ", ".join(on)] if on else []) + (["put to safe: %s" % "; ".join(i["safe"])]
                                                                       if i["safe"] else [])

        def named(names: List[str], unseen: int, what: str) -> str:
            return ", ".join(names + (["%d %s%s of unshared work" % (unseen, what, "" if unseen == 1 else "s")]
                                      if unseen else []))
        hidden_runs, hidden_items = self._incident_unseen(i)
        runs = [r for r in i["runs"] if r not in hidden_runs]
        queue = [n for k, n in enumerate(i["queue"]) if k not in hidden_items]
        lines = []
        if i["outputs"]:
            lines.append("left on: %s" % ", ".join(i.get("on") or i["outputs"]))
            if i["safe"]:
                lines.append("put to safe%s: %s" % (" at once (the work it cut short ran unattended)"
                                                     if i["unattended"] else "", "; ".join(i["safe"])))
        if i["away"]:
            lines.append("as they were (temperature, field, positions): %s" % ", ".join(i["away"]))
        if i["runs"]:
            lines.append("runs it cut short (kept up to their last point): %s" % named(
                runs, len(i["runs"]) - len(runs), "run"))
        if i["queue"]:
            lines.append("the queue was running %s; it waits for a person to start it again" % named(
                queue, len(i["queue"]) - len(queue), "item"))
        if i["alarms"]:
            lines.append("alarms that were on: %s" % "; ".join(i["alarms"]))
        if i["watches"].get("back"):
            lines.append("watches back: %s" % "; ".join(i["watches"]["back"]))
        if i["watches"].get("dropped"):
            lines.append("watches not back: %s" % "; ".join(i["watches"]["dropped"]))
        return lines

    def _still_on(self, entries: List[str]) -> List[str]:
        """What a Stop's notice said was on (left_on's words), as the latest readings Kelvin has say it is now (a
        look, a set, lab_status's refresh; nothing is asked): one back at safe since, or whose switch is off, drops out,
        and one that moved is said where it is now (a notice once said magnet.B -1 T above "magnet: B 0 T"). An entry
        Kelvin can't place or hasn't read stays as it was said."""
        def latest(inst: Any, param: str) -> Any:
            spec = inst.card.params.get(param)
            if spec is None:
                return None
            if spec.get_cmd is None:
                return inst._last.get(param)
            got = inst.seen(param, math.inf)
            return got[0] if got is not None else None
        out = []
        for entry in entries:
            m = re.match(r"(\w+)\.(\w+) ", entry)
            inst = self.lab.instruments.get(m.group(1)) if m else None
            spec = inst.card.params.get(m.group(2)) if inst is not None else None
            v = latest(inst, spec.name) if spec is not None and spec.is_drive else None
            if v is None:
                out.append(entry)
                continue
            there = latest(inst, spec.readback) if spec.readback and spec.ramp == "instrument" else None
            switch = self.gate._switch_of(inst, spec)
            state = latest(inst, switch.name) if switch is not None else None
            # the gate's one rule (gate.Place); a reading Kelvin hasn't seen leaves the entry as it was said
            if (not place_of("%s.%s" % (inst.name, spec.name), spec, v, there,
                             "" if there is not None else "not seen").away()) or \
                    (state is not None and switch.distance(state) == 0):
                continue
            head = "%s.%s %s" % (inst.name, spec.name, spec.show(v))
            if not (entry == head or entry.startswith(head + " (")):   # moved since: as it is now
                entry = head + (" (%s %s)" % (spec.readback, inst.spec(spec.readback).show(there))
                                if there is not None else "")
            out.append(entry)
        return out

    def incident_safe(self, by: str = "human") -> List[str]:
        """A person's answer to the restart's card: the outputs still on go to safe (as at Hands on: temperature,
        field and positions stay). On the card after a Stop: Bring to safe (bring_to_safe)."""
        if self.incident is not None and self.incident.get("kind") == "stop":
            return self.bring_to_safe(by)
        with self._rescue_lab() as beside:
            on = self._outputs_on()
            lines = self._outputs_to_safe(sorted(on), by, hold=False) if on else [
                "nothing that reaches the sample is on"]
        if beside:
            lines.insert(0, beside)
        if self.incident is not None:
            self.incident["safe"] = lines
        self.gate.log.write("incident_safe", by=by, steps=lines)
        return lines

    def dismiss_incident(self, by: str = "human") -> None:
        if self.incident is not None:
            self.incident = None
            self.gate.log.write("incident_dismissed", by=by)

    def _idle_check(self) -> None:
        """Outputs left on with nothing happening for idle_off_s (no command, run or queue: a turn that died, a
        usage limit, a person who left). Light on the sample (lasers, light sources) goes to safe, and other outputs
        (sources, excitations, RF) too when idle_off_all; the rest are told to people, not changed (a gate held on
        purpose). Temperature, field and positions are never touched."""
        if not self.idle_off_s or time.monotonic() - self.last_active < self.idle_off_s:
            return
        if self.queue.state in ("running", "pausing") or self.setting_up or (self.live or {}).get("status") == "running":
            return
        if not self.lock.acquire(blocking=False):
            return
        try:
            on = self._outputs_on()
            off = sorted(n for n in on if self.idle_off_all or _light(self.lab.instruments[n].card))
            told = sorted(n for n in on if n not in off)
            idle = _dur(time.monotonic() - self.last_active)
            if off:
                lines = self._outputs_to_safe(off, "kelvin (idle %s)" % idle)
                self.gate.log.write("idle_off", by="kelvin", idle=idle, was=sum((on[n] for n in off), []),
                                    steps=lines)
                self.notifier("alarm", "Left on for %s with nothing happening: put to safe" % idle,
                              "; ".join(lines)[:300])
            if told:
                was = sum((on[n] for n in told), [])
                self.gate.log.write("idle_on", by="kelvin", idle=idle, still=was)
                self.notifier("alarm", "Still on after %s with nothing happening: %s" % (idle, ", ".join(told)),
                              "%s. Kelvin leaves them as they are; Stop, Hands on the sample or Settings → Switch "
                              "off outputs left idle" % "; ".join(was)[:250])
        finally:
            self.last_active = time.monotonic()   # once per idle stretch
            self.lock.release()

    def watches_text(self) -> str:
        lines = []
        for v in self.monitor.list():
            state = "ALARM" if v["alarm"] else "ok"
            value = "" if v["value"] is None else " (now %s)" % self._spec(v["key"]).show(v["value"])
            lines.append("%s [%s, %s] %s%s%s" % (v["id"], v["source"], state, v["rule"], value,
                                                 " -> " + "; ".join(v["then"]) if v["then"] else ""))
        lines += self.monitor.lines()   # alarms on, and those that cleared before anyone said Got it
        return "\n".join(lines + [self.alarms_reach()]) if lines else "nothing is watched"

    def mark_reviewed(self, by: str = "human") -> List[str]:
        """A person reviewed the limits of the instruments Kelvin added (their lab config has no marks now, and
        nothing else changed): from now on they count as the person's, with nothing to reconnect. Only the portal
        calls this; no agent tool can. Marks only: no lab lock, so it never waits behind a run."""
        names = self.lab.config.unreviewed()
        for ic in self.lab.config.instruments.values():
            ic.added_by = ""
        self.lab.config.observe_only = False
        self.gate.log.write("lab_reviewed", by=by, instruments=names)
        return names

    def switch_lab(self, lab: Lab, envelope: Optional[Envelope], info: Dict[str, Any], by: str = "human",
                   idle: Optional[Callable[[], bool]] = None, renamed: Optional[Dict[str, str]] = None) -> List[str]:
        """Control another lab (the person's lab config, saved or changed). Refused while a plan runs. The approval
        mode goes back to asking, and the new lab is health-checked right away.
        A lab opened before connecting (build_lab later=True) takes over the connections of the instruments it has
        unchanged (same address, card, connection and names), and the old lab's other instruments are closed before
        any of the new lab's is opened: a camera or a maker's SDK takes one connection at a time (a pylon camera was
        "exclusively opened by another client", an Andor SDK shut down under the new connection). idle: the switch
        waits for the next moment Kelvin is idle (it says so, and no queue runs), so the lab never changes under an
        answer in progress (the first-run setup's switch once raced the person's first message). renamed: an
        instrument a person renamed (its new name: its old), whose connection moves over as an unchanged one's does."""
        held = self._until_idle(idle) if idle is not None else False
        try:
            return self._switch_lab(lab, envelope, info, by, renamed or {})
        finally:
            if held:
                self.lock.release()

    def _until_idle(self, idle: Callable[[], bool], wait_s: float = 6 * 3600.0) -> bool:
        """Wait for Kelvin to be idle (idle(), no run, no queue) with the lab to itself: True, holding the lock."""
        end = time.monotonic() + wait_s
        while True:
            if idle() and self.queue.state not in ("running", "pausing") and self.lock.acquire(timeout=0.5):
                if idle() and not (self.live or {}).get("status") == "running":
                    return True
                self.lock.release()
            if time.monotonic() > end:
                raise RuntimeError("Kelvin was not idle for %s; switch to your instruments in Lab setup" % _dur(wait_s))
            time.sleep(0.5)

    @staticmethod
    def _carry_over(old: Lab, new: Lab, renamed: Optional[Dict[str, str]] = None) -> List[str]:
        """The instruments a lab opened before connecting has unchanged from the lab in use: their connections move
        to it, unclosed, with what Kelvin set on them (renamed: new name -> old, one a person renamed). Returns their
        names."""
        from ..instrument import Unavailable
        kept = []
        connecting = set(new.connecting)
        for name, inst in new.instruments.items():
            oldname = (renamed or {}).get(name, name)
            was = old.instruments.get(oldname)
            if was is None or was.simulated:
                continue
            a, b = was.config, inst.config
            if (a.address, a.card, a.connection, a.vars) != (b.address, b.card, b.connection, b.vars):
                continue
            if not was.enabled:   # switched off in both, its connection set aside unclosed (a LightField whose window
                # a person uses): set aside in the new lab too, where switching it on takes it back, never closed by
                # the old lab's closing nor opened a second time (a review of 2026-12-11)
                if not inst.enabled and was.unavailable is None and inst.unavailable is None and oldname in old._parked:
                    new._parked[name] = old._parked.pop(oldname)
                continue
            if name not in connecting:
                continue
            inst.backend, was.backend = was.backend, Unavailable(name, "moved to %s" % new.config.name)
            inst._last = dict(was._last)
            kept.append(name)
        return kept

    def _switch_lab(self, lab: Lab, envelope: Optional[Envelope], info: Dict[str, Any], by: str,
                    renamed: Optional[Dict[str, str]] = None) -> List[str]:
        """Refused while a plan or the queue runs (a queue switched under went on with a gate that had forgotten its
        approval, or took a Stop from that morning for one pressed now), and behind other work after BUSY_WAIT_S
        (LabBusy), never waiting it out to switch hours later. The new gate goes on from the old one's stops and the
        queue's approved actions (SafetyGate.take_over); the new lab from its count of stops."""
        def refused() -> None:
            if self.live and self.live.get("status") == "running":
                raise RuntimeError("a plan is running; wait for it to finish or stop it first")
            if self.queue.state in ("running", "pausing"):
                raise RuntimeError("the queue is running; pause it or stop it first, then switch the lab")
        refused()
        waited = self._take_lab()
        if waited is not None:
            raise LabBusy(self._busy_said(waited))
        try:
            refused()   # checked again with the lab: the queue may have started meanwhile
            old = self.lab
            if old is not lab:   # its waits, and the work lined up behind a Stop, count on from the old lab's stops
                lab.stops.count = max(lab.stops.count, old.stops.count)
            kept = self._carry_over(old, lab, renamed) if old is not lab else []
            # the old lab's own connections closed before the new lab opens its own, each on a thread of its own and
            # all within SWITCH_CLOSE_S, as when Kelvin quits: a camera library whose closing never returned held the
            # lab, and the switch, for good. One still closing is said in the record; the new lab's connection to the
            # same instrument, if it can't be made meanwhile, is set aside with why
            still = old.close(within=SWITCH_CLOSE_S) if old is not lab else []
            if still:
                logging.getLogger("kelvin").warning("still closing as the lab changed: %s", ", ".join(still))
            asked = self.gate.stop_generation
            for name in list(lab.connecting):   # one that can't be connected (or open in time) is set aside, with why
                if self.gate.stop_generation != asked:   # a person's Stop: the rest are connected later, by a person
                    break
                try:
                    lab.reconnect(name)
                except Exception:
                    pass
            self.lab = lab
            lab.timing = self.timing   # its own times, under its name
            self._follow_lab_folder(lab, info, by)
            for new, was in (renamed or {}).items():   # before the sample's protection and the watches hold again
                self._renamed_here(was, new)
            was_gate = self.gate
            self.gate = SafetyGate(lab, self.approver, self._new_log(lab.clock), envelope, operator="agent")
            self.gate.take_over(was_gate)   # its stops, the latest stop's reason, its trips, the queue's actions
            self.gate.said_stop = getattr(was_gate, "said_stop", None)   # and who made it, in words (stop_said)
            self.engine = RunEngine(self.gate, self._store())
            self.engine.progress = self._on_progress
            self.engine.files_only = self.lock.aside
            setup = self._setup_sample()   # this lab's setup: a sample another person left there holds here
            self.setup_other = setup if setup and setup.get("user") != self.user else {}
            self._apply_protection(recheck=True)
            self.lab_info = dict(info)
            running = self.monitor._thread is not None
            self.monitor.stop()
            alarms = self.monitor.alarms
            self.monitor = self._new_monitor()   # watches name instruments of the old lab; start again
            self.monitor.alarms[:] = alarms      # the history stays
            self._restore_watches()              # the ones kept for this lab come back
            if running:
                self.monitor.start()
            with self._status_lock:
                self._status, self._status_held = {}, {}
            with self._readings_lock:
                self._readings = {}   # the old lab's: an instrument of the same name may be another one
            self._looked, self._settings_at = {}, {}
            self._refresh(CLOSING_WAIT_S)
            self.gate.log.write("lab_changed", by=by, lab=lab.config.name, instruments=sorted(lab.instruments),
                                kind=info.get("kind"), kept=kept or None, set_aside=info.get("set_aside") or None,
                                still_closing=still or None)
            results = [str(r) for r in self.engine.preflight()]
        finally:
            self.lock.release()
        return results

    def _moved(self, found: List[Any]) -> None:
        """A found instrument with the model and the kept serial number of one of the lab's at another address: that
        one, moved (a USB-serial port renumbered after a replug, a new DHCP address). Said as such, with how to use it
        there (change its address), and never offered as a new instrument: a scan once offered tc2 for tc at COM5."""
        from ..adapters import resource_name
        from ..profiles import kept_serial, parse_idn
        if self.home is None:
            return
        for f in found:
            if f.in_lab or not f.card_id or not f.idn:
                continue
            serial = parse_idn(f.idn).get("serial", "").strip().lower()
            if not serial:
                continue
            for name, inst in list(self.lab.instruments.items()):
                ic = inst.config
                if inst.simulated or inst.card.id != f.card_id or resource_name(ic.address) == resource_name(f.address):
                    continue
                if kept_serial(self.home, name, inst.card.id, ic.address).strip().lower() == serial:
                    f.moved_from = name
                    f.how = ("%s of this lab (serial number %s), now at %s instead of %s: change its address to use it "
                             "here (Lab, Set up…, its row; or change_instrument %s with address %s)"
                             % (name, serial, f.address, ic.address, name, f.address))
                    break

    def scan(self, every_gpib_address: bool = False) -> str:
        """Which instruments are connected, matched to cards. Read-only: it only asks who they are.
        every_gpib_address: ask every address of each GPIB board, also where VISA lists instruments and an address
        nobody is at is slow to open (such a board is otherwise asked only where VISA lists, and the answer says so)."""
        asked = self.gate.stop_generation

        def run() -> str:
            from ..adapters import AdapterError
            from ..discovery import scan_survey
            from ..survey import reason
            in_lab = {ic.address: name for name, ic in self.lab.config.instruments.items()
                      if not ic.address.startswith("sim://")}
            try:   # on a thread of its own: a Stop, or a step that never comes back, never holds the lab (_aside)
                found, looked = self._aside("the scan", lambda step: scan_survey(
                    self.lab.registry, in_lab=in_lab, network=self.scan_network, catalog=self.collection,
                    progress=step, gpib_every=every_gpib_address), since=asked)
            except AdapterError as e:
                return str(e)
            self._moved(found)
            self._remember_scan(found, looked)
            partly = (["(scan_instruments with every_gpib_address=true asks every GPIB address; say first how long it "
                       "takes)"] if looked.gpib_partly else [])
            if not found:
                return "\n".join([reason(found, looked)] + looked.lines() + partly)
            lines = [f.line() for f in found]
            lines.append("To use one the person asked for: add_instrument (one with no card: draft_card first).")
            return "\n".join(lines + (looked.gpib_partly + partly if partly else []))
        return self._do("scanning for instruments", run)

    # ------------------------------------------------------------------ approval mode (people only)

    def approval_mode(self) -> Dict[str, Any]:
        """The current mode, and what auto mode would approve in this lab, in words for the person choosing."""
        cfg = self.lab.config
        never, ranges = [], []
        for name, ic in list(cfg.instruments.items()):
            inst = self.lab.instruments.get(name)
            if inst is None:   # not in the lab (yet): nothing of it is approved in either mode
                continue
            card = inst.card
            for param, rule in ic.auto.items():
                key = name if param == "*" else "%s.%s" % (name, param)
                if rule == "never":
                    never.append(key)
                elif isinstance(rule, Allowed):
                    # a mounted device narrows it (gate.auto_verdict): the rule once quoted ±5 V for a gate its device
                    # held to ±1.5 V, where auto mode went no further than ±0.375 V (one wording: describe_instrument's)
                    ranges.append("%s %s" % (key, self.gate.auto_range_words(inst, card.params[param], rule)))
        rule = ("drive changes, runs and queues go ahead without asking when every drive stays within %.0f%% of the way "
                "from its safe value to its lab limit (a mounted device's, where tighter) and switches move at most "
                "one step from safe; runs and queues "
                "also need a clean dry run. Instruments Kelvin isn't sure about, code on boards, switching an "
                "instrument on still ask (what drives nothing, such as installs, "
                "skills and saved files, never waits for you in either mode)"
                % (100 * cfg.auto_fraction))
        if ranges:
            rule += ". Own auto ranges: " + ", ".join(ranges)
        if never:
            rule += ". Never automatic: " + ", ".join(never)
        if not self.pin_set():   # said where the person chooses, before they try (set_approval_mode refuses it)
            rule += ". Auto mode needs the lab owner's PIN, and none is set (Settings → Instruments → Lab owner's PIN)"
        return {"mode": "auto" if self.gate.auto else "ask", "fraction": cfg.auto_fraction, "rule": rule + ".",
                "pin_set": self.pin_set()}

    def set_approval_mode(self, mode: str, by: str = "human", pin: Any = None) -> Dict[str, Any]:
        """Only the portal and the approval page call this; no agent tool can. It resets to ask on every start.
        Turning auto mode on needs the owner's PIN (PermissionError), and with none set it can't go on at all
        (accounts.NoOwnerPin: the lab's owner decided so, 2026-12-23: anyone at the computer once turned it on);
        back to asking never needs one. With roles, it is not for a trainee (accounts.LabRoles), and the owner is told
        when it goes on."""
        if mode not in ("ask", "auto"):
            raise ValueError("mode must be ask or auto")
        if mode == "auto" and not self.gate.auto:
            self.not_for_trainees("Auto mode")
            if not self.pin_set():
                from ..accounts import NO_PIN_AUTO, NoOwnerPin
                raise NoOwnerPin(NO_PIN_AUTO)
            self.owner_check(pin)
        if (mode == "auto") != self.gate.auto:
            self.gate.auto = mode == "auto"
            self.gate.log.write("approval_mode", by=by, mode=mode)
            if mode == "auto":
                self.audit_event("auto mode on", by)
        return self.approval_mode()

    def ui_state(self, fresh: Iterable[str] = ()) -> Dict[str, Any]:
        """fresh: instruments a person just opened in the Lab panel: read now, whenever they were last."""
        # keep the panel live, beside whatever else Kelvin does: never the lab's lock, and an instrument the work in
        # progress uses (a run's) shows its latest values; each read at most every LOOK_S (_refresh)
        fresh = [n for n in fresh if n in self.lab.instruments]
        if fresh or time.time() - self._status_at > 2.0:
            self._panel_refresh(fresh)
        status = {}
        for name, values in dict(self._status).items():
            inst = self.lab.instruments.get(name)
            if inst is None:   # the lab was loaded again with it renamed or taken out: its last readings go
                continue
            row = []
            # as lab_status stars them (the gate's one rule, gate.Place): a set point whose reading is still away is
            # away, and so is that reading (a field set to 0 T at 1.95 T showed as at safe here)
            ramps = {s.readback: s for s in inst.card.drives if s.readback and s.ramp == "instrument"}
            for pname, v in values.items():
                spec = inst.card.params.get(pname)
                if spec is None:
                    continue
                bad = isinstance(v, str) and v.startswith("ERROR")
                away = False
                if not bad and spec.is_drive and v is not None:
                    try:   # as the Lab panel's own rows have it (instruments)
                        away = place_in("%s.%s" % (name, pname), spec, values).away()
                    except (TypeError, ValueError):
                        away = False
                elif not bad and pname in ramps:
                    away = reading_away(ramps[pname], v)
                row.append({"name": pname, "value": "ERROR" if bad else spec.show(v), "away": away})
            status[name] = row
        parts: Dict[str, Callable[[], Any]] = {
            "pending": lambda: getattr(self.approver, "pending_list", lambda: [])(),
            "history": lambda: getattr(self.approver, "history_list", lambda: [])(),
            "simulated": lambda: all(i.simulated for i in self.lab.instruments.values()),
            "queue": self.queue_view, "mounted": self.mounted_view,
            "approval_rule": lambda: self.approval_mode()["rule"],
            "unavailable": self._unavailable_view, "unreviewed": self.lab.config.unreviewed,
            "drafts": lambda: sorted(n for n, i in self.lab.instruments.items()
                                     if not i.simulated and i.card.status == "draft"),
            "watches": self.monitor.list, "alarms": self.alarms_view, "incident": self.incident_view,
            "notices": lambda: list(self.notifier.notices)[-20:], "instruments": self.instruments,
            "live": lambda: {k: v for k, v in (self.live_view(10 ** 9) or {}).items()
                             if k in ("run_id", "plan", "done", "total", "eta_s", "lab_eta_s", "status")} or None,
            "events": lambda: self.panel_events(self.latest_events()),
            "labels": lambda: words.labels(self.lab), "restore_offer": self.restore_offer_view}
        state: Dict[str, Any] = {"lab": self.lab.config.name, "busy": self.busy, "status": status,
                                 "hands_on": self.hands, "approval_mode": "auto" if self.gate.auto else "ask",
                                 "lab_info": self.lab_info, "setup": self.setup_status, "survey": self.last_survey}
        viewer = _VIEWER.get()   # each viewer's own last parts: one's are never shown to another
        if len(self._ui_last) > 64:
            self._ui_last.clear()
        last = self._ui_last.setdefault((viewer.chat, viewer.project) if viewer is not None else None, {})
        for key, part in parts.items():   # each on its own: one that fails can't fail the panel (a field test's /state
            try:                          # failed for 3 minutes on one instrument the lab config listed too soon)
                state[key] = last[key] = part()
            except Exception:   # the last it showed this viewer, meanwhile
                state[key] = last.get(key, [] if key in UI_LISTS else None)
                now = time.time()
                if now - self._ui_failed.get(key, 0.0) > 60:   # in the log once a minute, not every poll
                    self._ui_failed[key] = now
                    logging.getLogger("kelvin").exception("the Lab panel's %s", key)
        return state
