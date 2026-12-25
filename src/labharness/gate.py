"""The safety gate: the only way the agent's commands reach instruments.

- Measure / configure: runs immediately and is logged.
- Drive toward safe: runs, ramped at the safe rate.
- Drive away from safe: limit and interlock checks → asks a human unless a
  signed envelope or an approved plan covers it, or auto mode is on and the
  change is low-risk → ramps while watching guard readings, and returns to
  safe if one trips.
- A real instrument Kelvin isn't sure about (its card is a draft, or Kelvin added it to the lab itself and nobody
  has reviewed its limits): every change away from safe asks a person and says why; no envelope or auto mode
  covers it.
- Beyond limits, or blocked commands: refused.
- Raw commands: what the card lists is checked as such (a setting with its limits, an action, a reset); a source
  function, protection, units or calibration command it doesn't list is refused; anything else unlisted on an
  instrument with drives asks a person.
- A mounted device's protection (protection.py) narrows the limits and rates and adds its gates' leakage guards;
  a source's range changes only while its level is at safe; while a person has their hands on the sample
  (lab.hands_on), nothing moves away from safe.
"""
from __future__ import annotations

import math
import re
import threading
import contextlib
import functools
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from . import protection, pulses, words
from .cards import ParamSpec, figures, limits_text, num, real
from .eventlog import EventLog
from .instrument import Busy, Instrument, unstoppable
from .labconfig import Allowed, Envelope, Guard
from .scpi import Template, is_query, split_compound
from .units import beside, outside


@dataclass
class Result:
    ok: bool
    action: str            # read, set, no-change, sent, held, refused, declined, tripped, stopped, timeout, error
    target: str
    value: Any = None
    before: Any = None
    message: str = ""

    def __str__(self) -> str:
        return self.message


@dataclass
class ApprovalRequest:
    title: str
    items: List[str]
    note: str = ""          # set by the approver, e.g. "no answer within 120 s"
    # pictures the card shows beside its lines, each {"svg": an SVG document, "caption": its numbers in words}: a
    # pulse generator's timing (pulses.illustrate). The lines say everything the pictures do
    figures: List[Dict[str, str]] = field(default_factory=list)
    # what the card found that a person can fix from it, each {label, key, value}: "Switch smu Output on" for an output
    # its run doesn't switch on (forecast.Forecast.fixes). A fix declines the card first and is then the person's own
    # set, through the gate like any other (LabRuntime.answer_with_fix); never part of what the card approves
    fixes: List[Dict[str, Any]] = field(default_factory=list)
    # what the card says below its short part, shown collapsed (brief_card): every fact it said, none left out
    details: List[str] = field(default_factory=list)

    def __str__(self) -> str:   # the record keeps the whole card: its short part, then its details
        return "\n".join([self.title] + ["  - " + i for i in self.items + self.details])


# cards whose title says what they ask ("Run plan x: 41 points, ~20.8 min", "Let leak_check.py start python.exe -I
# ...?"): their items are its conditions, or say it again
SAYS_ITSELF = ("Run plan ", "Run script ", "Run the queue", "Let ")
# why a change went ahead unasked inside a project's envelope, in words a newcomer reads
ENVELOPE_SAID = "inside the project envelope: the ranges this project lets go ahead without asking"
TOWARD_SAID = "toward its safe value"   # why a card's line needed nobody: it goes toward safe (provenance reads it)
DRIVE_CHANGE = "Approve drive change"


_NOW_READ = re.compile(r"\(now [^()]*\)")   # a reading quoted as now: two reads a moment apart differ in it


def once_each(items: List[str]) -> List[str]:
    """A card's lines with nothing said twice: a line, or a long clause of one ("; "), that an earlier line said is
    left out (a chain's card said smu's open alarm in full on each of its parts: Sam), compared with the readings
    they quote as now masked (a heater range's card said the field's interlock line twice, "(now 1.602 K)" and
    "(now 1.605 K)": review of 0.3.64). Every card goes through it (SafetyGate.ask)."""
    out: List[str] = []
    seen: set = set()
    for item in items:
        if _NOW_READ.sub("(now)", item) in seen:
            continue
        parts = item.split("; ")
        kept = [p for p in parts if len(p) < 40 or _NOW_READ.sub("(now)", p) not in seen]
        seen.update(_NOW_READ.sub("(now)", p) for p in parts if len(p) >= 40)
        seen.add(_NOW_READ.sub("(now)", item))
        if kept:
            out.append("; ".join(kept))
    return out


CARD_LINES = 5        # a card shows its title and at most this many lines; the rest is in its details
SAFETY_LINES = 2      # and up to this many more, each a fact a hurried approver must see (_SAFETY_FACT, a risk)
LINE_CHARS = 0        # >0: a shown line longer than this keeps its first clauses, the rest going to details (off:
# whole lines are what tests, the record and card_said read; cutting them is left for a later pass)
# what makes a change risky, as cards say it, most serious first: the first found leads the card
RISKS = ((r"^Foreseen to stop early", "foreseen to stop early"),   # its title says it is the first line (F090)
         (r"alarm nobody has said Got it|tripped its guard|Say Got it first", "an alarm is open"),
         (r"hands are on the sample", "hands are on the sample"),
         (r"Auto mode does not cover", "auto mode doesn't cover it"), (r"interlock", "under an interlock"),
         # what a script does where the gate can't see (Alex, F008: its imports built as it runs were the card's
         # point), a value the gate will refuse as it is sent (W062), a trainee's change to a procedure (F076)
         (r"Past the gate|Kelvin can't check", "past the gate, where Kelvin can't check it"),
         (r"beyond its limits", "beyond its limits"),
         # a generator that will refuse the sequence the card shows (pulses.describe: the microwave on too long)
         (r"^\S+ will refuse it: ", "it will be refused"),
         (r"outside the project envelope", "outside the project envelope"),
         (r"Deviations from procedure", "a change to the procedure"),
         (r"won't reach the sample", "won't reach the sample"),
         (r"reach(?:es)? the sample|excites the sample|on the sample", "reaches the sample"),
         (r"away from safe", "left away from safe"), (r"held where it is on a stop", "held on a stop"),
         (r"Not approved by Kelvin", "not approved by Kelvin"), (r"isn't sure", "Kelvin isn't sure of it"),
         (r"guard keeps the current down", "only a guard limits the current"))
_RISK = [re.compile(r) for r, _ in RISKS]
# what only says which file runs, how and how long, never what it does: shown after the lines that say a drive
# (a script's card showed its Python, sha256 and instruments, and its smu.V line went to the details: W062)
_QUIET = re.compile(r"(#\d+ [^:]+: )?(\S+ runs with |(Its file|The text it ran then)'s sha256: |"
                    r"It uses [^;]* through kelvin\.lab$|How long: )")   # a queue's line on its item #N, or a card's
# what a hurried approver must see, shown after the risks and before every other line, up to SAFETY_LINES past
# CARD_LINES: a drive's range or its guard with the guard's reading now ("smu.V: now 0 V, plan uses 0 … 8 V; ...",
# "laser.power: stops if ...", a queued script's own "#2 sweep.py: smu.V: now 0 V, the script uses 0 … 3 V"), what a
# value sets off ("at 25 K, the lab watch on tc.T_sample ... sets laser.emission off") and what a run leaves on (a
# queue's card showed its script's sha256 and time and put the script's smu.V range in the details: review of 0.3.64)
# and what a yes widens past the card's own subject: a keep card's LabVIEW mapping lets every later translation set
# what it names ("your yes also adds to the lab's LabVIEW map ...: sets V, compliance_I, output", CI of 0.3.64)
_SAFETY_FACT = re.compile(r"(#\d+ [^:]+: )?([A-Za-z_]\w*\.[\w.]+: (now |stops if )|at [^,]+, .*\b(guard|watch)\b)|"
                          r"At the end it leaves |your yes also adds to the lab's LabVIEW map")
_CHAIN_PART = re.compile(r"'[^']*': ")   # a part of a raw chain, which goes in its order: listed in it


# a rule of what a yes covers, never a risk now: a queue's card led with "While an instrument has an alarm nobody has
# said Got it to ..." (runtime.ALARM_UNCOVERED) with no alarm open
_NOT_A_RISK = ("While an instrument has an alarm",)


def _risk_rank(text: str) -> int:
    if text.startswith(_NOT_A_RISK):
        return len(_RISK)
    return next((i for i, r in enumerate(_RISK) if r.search(text)), len(_RISK))


def _tier(text: str) -> int:
    """Which lines a card shows first: 0 a risk (RISKS), 1 a fact a hurried approver must see (_SAFETY_FACT), 2 any
    other line, 3 one that only says which file runs, how and how long (_QUIET)."""
    if _risk_rank(text) < len(_RISK):
        return 0
    if _SAFETY_FACT.match(text):
        return 1
    return 3 if _QUIET.match(text) else 2


def flat_brackets(text: str) -> str:
    """At most two levels of brackets: a third level's brackets become commas ("(a (b (c)))" -> "(a (b, c))")."""
    out, depth = [], 0
    for ch in text:
        if ch == "(":
            depth += 1
            out.append(", " if depth > 2 else ch)
        elif ch == ")" and depth > 0:
            depth -= 1
            if depth < 2:
                out.append(ch)
        else:
            out.append(ch)
    return re.sub(r"\s+,", ",", "".join(out))


def clauses(line: str) -> List[str]:
    """A line's clauses: split at "; " outside brackets."""
    out, depth, start = [], 0, 0
    for k, ch in enumerate(line):
        depth += (ch == "(") - (ch == ")")
        if ch == ";" and depth <= 0 and line[k + 1:k + 2] == " ":
            out.append(line[start:k])
            start = k + 2
    return out + [line[start:]]


_SUBJECT = re.compile(r"^('[^']*'|[A-Za-z_][\w]*\.[\w.]+|\d+\.)")   # a part's command, or the drive a line is about


def _cut(line: str) -> Tuple[str, str]:
    """A long line's first clause and those that say a risk, then the rest in order, up to LINE_CHARS; and what is
    left ("" when it fits), named by its subject."""
    if not LINE_CHARS or len(line) <= LINE_CHARS:
        return line, ""
    colon = line.endswith(":")   # a line that asks for what follows keeps saying so
    parts = clauses(line[:-1] if colon else line)
    if len(parts) < 2:
        return line, ""
    keep = {0}
    for k in sorted(range(1, len(parts)), key=lambda k: (_risk_rank(parts[k]), k)):
        if len("; ".join(parts[x] for x in sorted(keep | {k}))) <= LINE_CHARS:
            keep.add(k)
    rest = "; ".join(p for k, p in enumerate(parts) if k not in keep)
    subject = _SUBJECT.match(line)
    said = (subject.group(1) + (" … " if subject.group(1).endswith(".") else ": ")) if subject else "… "
    return "; ".join(parts[k] for k in sorted(keep)) + (":" if colon else ""), (said + rest if rest else "")


def brief_card(request: Any) -> Any:
    """A card short, the risk first (personas, round 6: "half as long", "the most important line first"): nothing
    said twice (once_each), at most two levels of brackets, the line with the most serious risk first (a drive
    change's first line its move, with that risk after it), at most CARD_LINES lines shown (and up to SAFETY_LINES
    more, each a fact a hurried approver must see: _tier) and each short; the rest moves to its details, which the
    portal and the approval page show collapsed and the record keeps (str). Nothing a card says is left out. Every
    card goes through it (SafetyGate.ask, auto_approve, WebApprover)."""
    items = once_each([flat_brackets(i) for i in list(request.items) if i])
    details = list(getattr(request, "details", None) or [])
    request.title = flat_brackets(request.title)
    if not items:
        request.items, request.details = items, once_each(details)
        return request
    ranks = [_risk_rank(i) for i in items]
    worst = min(range(len(items)), key=lambda k: (ranks[k], k))
    if items[0].endswith(":"):   # its first line asks for the steps after it: they stay in order
        pass
    elif request.title.startswith(SAYS_ITSELF):   # the title says the change: the riskiest line comes first
        if ranks[worst] < len(_RISK) and worst:
            items.insert(0, items.pop(worst))
    elif ranks[worst] < len(_RISK) and _risk_rank(clauses(items[0])[0]) > ranks[worst]:   # its first line is its
        # move: the risk follows it there (once: a card shaped again, with the approver's notes, is left as it is)
        parts = clauses(items[0])
        best = min([_risk_rank(p) for p in parts[1:]] or [len(_RISK)])
        if "→" not in parts[0]:   # its first line says where it stands, not a move ("Plan gate_map is running; its
            if worst > 1:         # approval covers ...": Erik, Q084): the riskiest line follows it, the first as it is
                items.insert(1, items.pop(worst))
        elif best <= ranks[worst] and best < len(_RISK):   # said in its own line: that clause moves up
            risk = parts.pop(next(k for k, p in enumerate(parts) if k and _risk_rank(p) == best))
            items[0] = "; ".join([parts[0] + ": " + risk] + parts[1:])
        else:   # said in another line: named on the first, that line next (a chain's parts stay in the order they
            # are sent: its card listed 'SOUR:VOLT 1' before 'OUTP ON', review of 0.3.64)
            items[0] = "; ".join([parts[0] + ": " + RISKS[ranks[worst]][1]] + parts[1:])
            if worst > 1 and not _CHAIN_PART.match(items[worst]):
                items.insert(1, items.pop(worst))
    shown: List[str] = []
    more: List[str] = []
    tiers = [_tier(i) for i in items]
    order = sorted(range(len(items)), key=lambda k: (k > 0, tiers[k], k))
    keep = set(order[:CARD_LINES]) | set([k for k in order[CARD_LINES:] if tiers[k] <= 1][:SAFETY_LINES])
    for k in range(len(items) - 1, 1, -1):   # a line that asks for what follows ("Kelvin wrote this script (...):",
        # then its code) stays beside it: both shown or both in the details, never one without the other (a first
        # line that asks for the steps after it stays first, as above)
        if items[k - 1].endswith(":") and (k - 1 in keep) != (k in keep):
            keep -= {k - 1, k}
    for k, item in enumerate(items):
        if k not in keep:
            more.append(item)
            continue
        line, rest = _cut(item)
        shown.append(line)
        if rest:
            more.append(rest)
    request.items = shown
    request.details = once_each([d for d in more + details if d not in shown])
    return request


def card_said(request: Any) -> Tuple[str, str]:
    """A card as the record keeps it (str(ApprovalRequest)): (its title, the item that says what it asked; "" where
    its title says it). "Send raw command?", "Change a setting on lockin?", "Keep this notebook entry?" and a drive
    change, "Undo: " or not, say it in their first item; a run's card in its title, its first item a condition of it
    (Adeyemi's day record once showed a plan's card by such a condition, and then every other card by its title alone,
    the command or change it asked gone: 2026-12-22)."""
    lines = str(request or "").splitlines()
    title = lines[0] if lines else ""
    if len(lines) < 2 or title.startswith(SAYS_ITSELF):
        return title, ""
    items = [line[4:] if line.startswith("  - ") else line.strip() for line in lines[1:]]
    if len(items) > 1 and items[0].endswith(":"):   # the line saying why it asks (asking_for), then what: a stopped
        # plan's on_abort card read "...asks for:" alone (Sam, 2026-12-22); its one card for the whole sequence says
        # each step (1. ..., 2. ...), each by its move
        steps = [i.split("; ")[0] for i in items[1:] if re.match(r"\d+\. ", i)]
        return title, ", then ".join(steps) if steps else items[1]   # (the record cuts an item at its first "; ")
    return title, items[0]


def answer_said(e: Dict[str, Any]) -> str:
    """A card's answer as the record says it: approved, declined, auto-approved, with its note; a card declined
    without being shown (a Stop as it was asked, a script's run stopping) says so: such declines read as a person's
    (Alex, 2026-12-22)."""
    note = str(e.get("note") or "")
    if e.get("unshown"):
        return "%s, never shown to anyone%s" % (e.get("answer") or "declined", " (%s)" % note if note else "")
    on, missed = auto_kept(e)
    if e.get("answer") == "auto-approved" and on and note.startswith("auto mode: "):   # who turned it on (F105)
        note = "auto mode (%s): %s" % (on, note[len("auto mode: "):])
    said = note if note.startswith(str(e.get("answer"))) else "%s%s" % (e.get("answer") or "asked",
                                                                         " (%s)" % note if note else "")
    return said + auto_clause(e)


AUTO_MISSED = "Auto mode does not cover this"   # how a card says why auto mode left it to a person


def auto_kept(e: Dict[str, Any]) -> Tuple[str, str]:
    """What a card's record says of auto mode as it was decided: (who turned it on, in words: "" where the record
    doesn't say or auto mode was off; why auto mode didn't cover it: the card's own line, "" for none). Older records
    keep no who."""
    on = e.get("auto")
    lines = [line[4:] if line.startswith("  - ") else line.strip() for line in str(e.get("request") or "").splitlines()]
    missed = next((line.split(": ", 1)[1] for line in lines if line.startswith(AUTO_MISSED) and ": " in line), "")
    return (on if isinstance(on, str) and on != "on" else ""), missed


def auto_clause(e: Dict[str, Any]) -> str:
    """For a card a person answered while auto mode was on, what auto mode decided, after the answer: "; auto mode was
    on (Ada (portal) turned it on at 10:01, with the lab owner's PIN) and did not cover it: smu.V ... (asks a person)".
    "" while it was off, and for auto mode's own yes (its note says it). Every view of a card says it so (answer_said,
    the Lab panel's line: provenance.group_line): Prof. Adeyemi's provenance said only "approved" of a run auto mode
    had left to her (round 5, F090)."""
    if e.get("answer") == "auto-approved":
        return ""
    on, missed = auto_kept(e)
    if not (e.get("auto") or missed):
        return ""
    return "; auto mode was on%s%s" % (" (%s)" % on if on else "", " and did not cover it: %s" % missed if missed
                                       else "")


class Approver:
    """Gets a yes/no from a human. The agent never sees or calls this."""

    def approve(self, request: ApprovalRequest) -> bool:
        raise NotImplementedError

    def inform(self, request: ApprovalRequest, reasons: List[str]) -> None:
        """Tell the human that auto mode approved `request` without asking (default: only the event log)."""


class ConsoleApprover(Approver):
    def approve(self, request: ApprovalRequest) -> bool:
        print(request)
        try:
            return input("Approve? [y/N] ").strip().lower() in ("y", "yes")
        except EOFError:
            return False


class DenyAll(Approver):
    def approve(self, request: ApprovalRequest) -> bool:
        return False


class ScriptedApprover(Approver):
    """Answers from a list, for tests and scripted demos. Fails loudly on an unexpected ask."""

    def __init__(self, answers: Any = (), echo: bool = False):
        self.answers = list(answers)
        self.requests: List[ApprovalRequest] = []
        self.echo = echo

    def approve(self, request: ApprovalRequest) -> bool:
        self.requests.append(request)
        if not self.answers:
            raise AssertionError("unexpected approval request:\n%s" % request)
        answer = bool(self.answers.pop(0))
        if self.echo:
            print("  ? %s\n    → %s" % (str(request).replace("\n", "\n    "), "approved" if answer else "declined"))
        return answer


class SimulationApprover(Approver):
    """Approves everything and records what would have been asked. Twins only."""

    def __init__(self) -> None:
        self.requests: List[ApprovalRequest] = []

    def approve(self, request: ApprovalRequest) -> bool:
        self.requests.append(request)
        return True


def _steadily(fn: Callable[..., Any]) -> Callable[..., Any]:
    """A way to safe no Stop cuts short (instrument.unstoppable): a second Stop, Bring to safe's own stop or an
    interlock's trip that came while drives were on their way to safe left one half way and an output on. Counted
    while under way (SafetyGate.going_to_safe): a rescue waits for work going to safe, and goes beside anything else."""
    @functools.wraps(fn)
    def steady(self: Any, *args: Any, **kwargs: Any) -> Any:
        with unstoppable(), self._to_safe_counted():
            return fn(self, *args, **kwargs)
    return steady


# drives of several instruments go to safe side by side, one thread an instrument (its own drives in its safe order):
# one that a hung call holds never keeps a laser's shutter or another source waiting. Each is bounded (its calls'
# limits, HELD_S for its connection, its ramp's length); the whole is waited for this long at most, then said
SAFE_ALL_S = 1800.0


def seconds_text(seconds: float) -> str:
    """A duration under 90 s in words, as every duration Kelvin writes says it (the gate's, the monitor's, a report's,
    a wake-up's): under a second, or a tidy number under ten (a person's 2.5), with its digits ("0.2 s", "2.5 s"); else
    whole seconds, an estimate's noise (8.06 s) never shown. A plan that measured every 0.5 s said "every 0 s" (Tomás,
    F226); a watch unread for 0.4 s, or a report of a run under a second, said "0 s" (0.3.63's review)."""
    if 0 < abs(seconds) < 1 or (0 < abs(seconds) < 10 and figures(seconds) <= 2):
        return "%s s" % num(seconds, 2)
    return "%.0f s" % seconds


def _dur(seconds: float) -> str:
    """A duration in words: "0.2 s", "2.5 s", "40 s", "3.5 min", "2.5 h" (seconds_text under 90 s)."""
    if seconds < 90:
        return seconds_text(seconds)
    if seconds < 5400:
        return "%.1f min" % (seconds / 60)
    return "%.1f h" % (seconds / 3600)


def _toward_safe(spec: ParamSpec, current: Any, target: Any) -> bool:
    """A move nearer the drive's safe value that stays on its side of it. One through safe to the other polarity (+5 V
    to -4.9 V, a magnet from +2 T to -1.9 T) goes away from safe past it: it asks, its guards are read on the way, its
    interlocks and the hands-on lock hold, and a Stop ends it, as any move away does."""
    if spec.distance(target) >= spec.distance(current):
        return False
    safe = spec.safe
    if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (current, target, safe)):
        return (current - safe) * (target - safe) >= 0
    return True


def _same(spec: ParamSpec, a: Any, b: Any) -> bool:
    if a is None or b is None:   # a setting with no read-back, not set since connecting: unknown, never the same
        return False
    if spec.numeric:
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-15)
    return a == b


# Raw commands no card lists that change what the instrument is or means, refused unless its card has them as a
# parameter (checked with limits) or an action: the source function (a 2400 put into current mode drove 10 µA into a
# gate oxide), protection limits and compliance, the units its readings are in (an AMI 430 switched to kG), and
# calibration (*CAL? calibrates).
RESTRICTED = {"function": "the source function (what it applies to the sample)",
              "protection": "a protection limit or compliance",
              "units": "the units its values are in",
              "calibration": "its calibration"}
_RESTRICTED_WHY = ("%r changes %s on %s, which its card doesn't list, so Kelvin can't check it; to use it, add it to "
                   "the card as a parameter (Lab → Cards…)")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")   # control characters but tab and line ends
# queries that only report (identity, status, the error queue), never switch or set anything
_REPORTS = re.compile(r"^\s*(\*(IDN|OPC|ESR|STB|ESE|SRE|OPT|PSC|PRE|PUD|IST|DDT|LRN)\?|:?SYST(EM)?:ERR(OR)?(:NEXT)?\?"
                      r"|:?SYST(EM)?:VERS(ION)?\?)\s*$", re.I)
_HARMLESS = re.compile(r"^\s*\*(CLS|WAI|OPC|ESE|SRE)\b", re.I)
# queries that measure, which on a source switches its output on (a Keithley 2400's :READ? and :MEASure:...?), or a
# self-test, which may set anything
_MEASURES = re.compile(r"^\s*(:?(READ|MEAS|MEASURE)\b[^?]*\?|\*TST\?)", re.I)   # IEEE 488.2 status housekeeping: never an output
_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _restricted(cmd: str) -> Optional[str]:
    """Which kind of RESTRICTED command this is, from the nodes of its SCPI header; None for anything else."""
    text = cmd.strip()
    if re.match(r"^\*CAL\b", text, re.I):
        return "calibration"
    header = re.split(r"[\s?]", text, maxsplit=1)[0]
    if not re.match(r"^:?[A-Za-z][A-Za-z0-9]*(:[A-Za-z][A-Za-z0-9]*)*$", header):
        return None   # not SCPI-shaped (a driver's SET path, a vendor's mnemonic): its card's families decide
    nodes = [re.sub(r"\d+$", "", n).upper() for n in header.lstrip(":").split(":")]
    if nodes[0] in ("CAL", "CALIBRATION"):
        return "calibration"
    if any(n in ("UNIT", "UNITS") for n in nodes):
        return "units"
    if any(n in ("PROT", "PROTECTION", "ILIM", "ILIMIT", "VLIM", "VLIMIT") for n in nodes) or any(
            a in ("VOLT", "VOLTAGE", "CURR", "CURRENT", "POW", "POWER") and b in ("LIM", "LIMIT")
            for a, b in zip(nodes, nodes[1:])):
        return "protection"
    if nodes[0] in ("FUNC", "FUNCTION") or (nodes[0] in ("SOUR", "SOURCE") and len(nodes) > 1
                                             and nodes[1] in ("FUNC", "FUNCTION")):
        return "function"
    return None


# IEEE 488.2 suffix multipliers (case doesn't matter, so M is milli and MA mega)
_MULTIPLIERS = {"EX": 1e18, "PE": 1e15, "T": 1e12, "G": 1e9, "MA": 1e6, "K": 1e3, "M": 1e-3, "U": 1e-6, "N": 1e-9,
                "P": 1e-12, "F": 1e-15, "A": 1e-18}


def _numbers_in(cmd: str, unit: str = "") -> Tuple[List[float], List[str]]:
    """Every number after a command's header, with its suffix multiplier and unit read (0.5kV is 500 V; a list's
    each value), and what can't be read as a number (MAX, an unknown suffix). Only the first, its suffix dropped, was
    checked once: SOUR:VOLT:LIST 1,2,300 carried "1 V", and 0.5kV "0.5 V"."""
    parts = re.split(r"\s+", cmd.strip(), maxsplit=1)
    numbers: List[float] = []
    unread: List[str] = []
    if len(parts) < 2:
        return numbers, unread
    for token in re.split(r"[\s,]+", parts[1]):
        if not token:
            continue
        m = re.fullmatch(r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)([A-Za-z]*)", token)
        if not m:
            unread.append(token)
            continue
        value, suffix = float(m.group(1)), m.group(2).upper()
        own = (unit or "").upper()
        if own and suffix.endswith(own):
            suffix = suffix[:-len(own)]
        if suffix and suffix not in _MULTIPLIERS:
            unread.append(token)
            continue
        numbers.append(value * _MULTIPLIERS.get(suffix, 1.0))
    return numbers, unread


def _number_in(cmd: str) -> Optional[float]:
    """The first number after a command's header (its value, as far as Kelvin can tell), or None."""
    parts = re.split(r"[\s,]+", cmd.strip(), maxsplit=1)
    m = _NUMBER.search(parts[1]) if len(parts) > 1 else None
    try:
        return float(m.group(0)) if m else None
    except ValueError:
        return None


def interlock_problem(lab: Any, lock: Any, read: Optional[Callable[[str, str], Any]] = None) -> Optional[str]:
    """Why an interlock's condition doesn't hold now, in words (" (now 25 K)"), or None when it holds. A condition that
    can't be read, or reads what it can't be (an open sensor), fails: an interlock never passes on a reading Kelvin
    can't vouch for. read: how its reading is had (the monitor's: Busy, raised, when its instrument is busy with other
    work and nothing fresh of it is known; the monitor decides)."""
    try:
        ok, actual = lock.require.check(read or lab.read)
    except Busy:
        raise
    except Exception as e:
        return ", but %s can't be read (%s)" % (lock.require.key, str(e).splitlines()[0][:160] if str(e) else
                                                 type(e).__name__)
    if isinstance(actual, float) and not math.isfinite(actual):
        ok = False
    if ok:
        return None
    try:
        shown = shown_against(lab.resolve(lock.require.key)[1], actual, lock.require.value)
    except Exception:
        shown = str(actual)
    return " (now %s)" % shown


def shown_against(spec: ParamSpec, value: Any, edge: Any) -> str:
    """A reading as a condition's edge is read against it: with the digits that tell them apart (a sample at 10.002 K
    read "10 K" in an interlock's refusal of "T_sample < 10", and 9.993 K "10 K" on the card before it), by the one
    rule every value held against an edge is written by (units.beside)."""
    shown = spec.show(value)
    numbers = all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (value, edge))
    if numbers and value != edge and math.isfinite(value) and math.isfinite(edge) and shown == spec.show(edge):
        shown = beside(value, edge, spec.unit)[0]
    return shown


def held_at(spec: ParamSpec, reading: Any) -> Any:
    """Where a set point is held at its reading (a stop, a wait that gave up, a guard's hold): the reading to the four
    figures a reading is shown with (show_reading), on its side toward safe. The setting then holds the number its
    message names, and get_value and lab_status show that, never the reading's noise as a setting's digits
    (tc.setpoint 1.6003976 K after "set back to 1.6 K": 0.3.63's review). Never further from safe than the reading:
    the reading itself where both four-figure neighbours are (it is within one of safe)."""
    from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
    v = real(reading)
    if spec.type != "float" or v is None or not math.isfinite(v) or v == 0:
        return reading
    d = Decimal(repr(v))
    place = Decimal(1).scaleb(d.adjusted() - 3)   # the fourth figure's
    try:
        near = min((float(d.quantize(place, rounding=r)) for r in (ROUND_FLOOR, ROUND_CEILING)),
                   key=lambda c: (spec.distance(c), abs(c - v)))
        return near if spec.distance(near) <= spec.distance(v) else reading
    except (TypeError, ValueError, ArithmeticError):   # no numeric safe to tell its side by: as read
        return reading


def feeds_of(inst: Any, spec: ParamSpec) -> List[str]:
    """What setting this parameter decides: itself, and the reading a set point drives (its readback: tc.setpoint
    drives tc.T_sample), which is what labs write interlocks, guards and watches on."""
    key = "%s.%s" % (inst.name, spec.name)
    return [key] + (["%s.%s" % (inst.name, spec.readback)] if spec.readback else [])


def applied_by(inst: Any, spec: ParamSpec) -> List[ParamSpec]:
    """The set points a switch applies to the sample as they are set (a heater range: the set point whose applies_when
    names it), which take their readings there once it is on: tc.heater_range on takes tc.T_sample to tc.setpoint. Not
    an output's levels (its enables), which are parked at safe as it goes on."""
    if not spec.is_drive or spec.type not in ("bool", "enum"):
        return []
    return [p for p in inst.card.drives if p.applies_when == spec.name and p.readback and p.name not in spec.enables]


def paces(card: Any, name: str) -> Optional[ParamSpec]:
    """The set point whose ramp rate this parameter is (a magnet's rate paces its field), or None. Going to safe never
    sends a rate to its safe value: a rate of 0 is not safe, it freezes the drive where it is."""
    return next((p for p in card.params.values() if p.rate_param == name and p.name != name), None)


def no_further(lab: Any, lock: Any, target: Any) -> bool:
    """An interlock's condition that fails now, which this value for it takes no further from holding (a cool-down
    to 11 K while the sample is at 12 K, under "T < 10"). False when the condition holds now or can't be read."""
    try:
        ok, now = lock.require.check(lab.read)
    except Exception:
        return False
    numbers = all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (now, target, lock.require.value))
    if ok or not numbers:
        return False
    if lock.require.op in ("<", "<="):
        return target <= now
    if lock.require.op in (">", ">="):
        return target >= now
    return False


def _unreachable(spec: ParamSpec) -> bool:
    """A set point the instrument ramps to by itself whose safe value no instrument reaches: absolute zero. After a
    stop it holds where its reading is; waiting for 0 K hung a stopped run until the wait timed out."""
    return (spec.ramp == "instrument" and bool(spec.readback) and spec.unit in ("K", "mK")
            and isinstance(spec.safe, (int, float)) and spec.safe <= 0)


def reading_away(spec: ParamSpec, reading: Any) -> bool:
    """A set point the instrument ramps to by itself whose reading is still away from safe, wherever it is set (a
    field ramping down after a stop, or held up by a rate of 0): its alarm once cleared, and a stop's account said
    nothing was left on, while the field was 1.5 T. Not one whose safe value no instrument reaches (0 K)."""
    return (follows_reading(spec) and isinstance(reading, (int, float)) and not isinstance(reading, bool)
            and (not math.isfinite(reading) or abs(reading - spec.safe) > max(spec.tol, 1e-12)))   # NaN: not known


def follows_reading(spec: ParamSpec) -> bool:
    """A set point the instrument ramps to by itself, whose reading says where it is (a field, a temperature): its place
    is its reading as much as its set point. Not one whose safe value no instrument reaches (0 K)."""
    return spec.ramp == "instrument" and bool(spec.readback) and spec.numeric and not _unreachable(spec)


@dataclass
class Place:
    """Where a drive is, for every decision of safety: the gate's interlock check, auto mode, a plan's or queue's
    foresight, the cards, a stop's clean-up, lab_status, the monitor and the portal. Its set point and, for a set point
    the instrument ramps to by itself, its reading. At safe only when both are: a field set to 0 T while it read 1.95 T
    was safe to the interlock check and away to lab_status, and a warm-up past "T_sample < 10" was auto-approved there
    (Sam, 2026-12-23). A set point not known, or a reading that can't be had now, is not known to be at safe: away.
    So is one that reads what it can't be (NaN): abs(nan - 0) > tol is False, and a field whose reading was NaN once
    let a warm-up past its interlock through as if it were at 0 T."""
    key: str
    spec: ParamSpec
    set: Any = None
    reading: Any = None
    follows: bool = False   # follows_reading: its reading counts
    unread: str = ""        # why its reading couldn't be had now ("" when it was, or it has none)

    def _set_known(self) -> bool:
        return self.set is not None and (not self.spec.numeric or _number(self.set))

    def _read(self) -> bool:
        return not self.unread and _number(self.reading)

    @property
    def known(self) -> bool:
        return self._set_known() and not (self.follows and not self._read())

    def away(self) -> bool:
        if not self._set_known() or self.spec.distance(self.set) > 0:
            return True
        return self.follows and (not self._read() or reading_away(self.spec, self.reading))

    def lagging(self) -> bool:
        """Set to safe, its reading not there yet (a field ramping down after Bring to safe), or not read now."""
        return self._set_known() and self.spec.distance(self.set) == 0 and self.away()

    def worst(self) -> Any:
        """The one of its set point and its reading further from safe (a number), for a decision that weighs how far."""
        if not self.follows or not _number(self.reading) or not _number(self.set):
            return self.set
        return self.reading if abs(self.reading - self.spec.safe) > abs(self.set - self.spec.safe) else self.set

    def words(self) -> str:
        """"0 T, magnet.B_actual 1.95 T": where it is set, with its reading where that isn't there yet or not known."""
        if self.set is None:
            return "unknown"
        shown = self.spec.show(self.set)
        if not self.follows:
            return shown
        instr = self.key.split(".")[0]
        if not self._read():
            return "%s, %s.%s can't be read now%s" % (shown, instr, self.spec.readback,
                                                      " (%s)" % self.unread if self.unread else "")
        if not _number(self.set) or abs(self.reading - self.set) > max(self.spec.tol, 1e-12):
            return "%s, %s.%s %s" % (shown, instr, self.spec.readback, self.spec.show(self.reading))
        return shown

    def said(self) -> str:
        """"magnet.B 0 T (magnet.B_actual 1.95 T)": its key and place, for a list of drives (a stop's account, a
        report's), where words' comma would run into the next."""
        words = self.words()
        if self.set is None or ", " not in words:
            return "%s %s" % (self.key, words)
        head, rest = words.split(", ", 1)
        return "%s %s (%s)" % (self.key, head, rest)


def place_of(key: str, spec: ParamSpec, setting: Any, reading: Any = None, unread: str = "") -> Place:
    """A drive's place from values its caller already has (lab_status's, a look's, the monitor's): the one rule. A
    reading that isn't a number (NaN, an instrument's "ERROR: ...") is one that can't be had, said so."""
    follows = follows_reading(spec)
    if follows and not unread and reading is not None and not _number(reading):
        unread = "it reads %s" % (str(reading).splitlines()[0][:80] if str(reading) else type(reading).__name__)
    return Place(key, spec, setting, reading if follows else None, follows, unread if follows else "")


def place_in(key: str, spec: ParamSpec, values: Dict[str, Any]) -> Place:
    """A drive's place from an instrument's values by name as a look read them (the Lab panel's, lab_status's, a
    run's snapshot): one missing, or read as an error, is not known. The Lab panel once drew a field set to 0 T at
    1.95 T as safe, by its set point alone, while lab_status called it away (Sam, 2026-12-23)."""
    setting = values.get(spec.name)
    if isinstance(setting, str) and spec.numeric or isinstance(setting, str) and setting.startswith("ERROR"):
        setting = None
    there = values.get(spec.readback) if spec.readback else None
    return place_of(key, spec, setting, there, "" if there is not None else "not read")


def drive_place(gate: Any, inst: Any, spec: ParamSpec) -> Place:
    """A drive's place as this gate reads it now: its set point (gate._current: None when unknown) and its reading,
    through the instrument the gate's lab gives (the scan editor's sends nothing). Raises what reading the set point
    raises; a reading that fails is said in the place (unread)."""
    key = "%s.%s" % (inst.name, spec.name)
    setting = gate._current(inst, spec)
    if not follows_reading(spec):
        return place_of(key, spec, setting)
    try:
        reading, unread = inst.read(spec.readback), ""
    except Exception as e:
        reading, unread = None, (str(e).splitlines()[0][:120] if str(e) else type(e).__name__)
    return place_of(key, spec, setting, reading, unread)


# A drive's standing against safe, as every view that says whether the lab is at safe says it (standing_in): lab_status's
# verdict and its marks, the Lab panel, Bring to safe's and Hands on's accounts, a stop's "still on" and a report's "Also
# not at safe". Each once had a meaning of its own: Bring to safe said "everything was at safe already" while the panel's
# list had magnet.rate and tc.setpoint away and the report "Also not at safe" (Jordan, 2026-12-23), and lab_status said
# nothing was away above its own starred 30 K set point (Sam). The gate's own decisions go by Place, as before.
AWAY, NOT_APPLIED, PACE, UNKNOWN, SAFE = "away", "not applied", "pace", "unknown", "safe"


def paces_of(card: Any) -> set:
    """The settings of a card that say how a drive is applied, not where it is: a rate, a source's range and autorange,
    a current limit (a compliance). Never away from safe: a rate of 0 freezes a field where it is."""
    return {n for p in card.drives for n in (p.rate_param, p.range_param, p.autorange_param, p.current_limit) if n}


def switch_of(card: Any, spec: ParamSpec) -> Optional[ParamSpec]:
    """The switch that applies this drive to the sample (its applies_when, or an output whose enables name it)."""
    names = ([spec.applies_when] if spec.applies_when else []) + [p.name for p in card.drives
                                                                  if spec.name in p.enables]
    for name in names:
        s = card.params.get(name)
        if s is not None and s.is_drive and s.type in ("bool", "enum") and s.set_cmd is not None:
            return s
    return None


def rate_stuck(name: str, card: Any, spec: ParamSpec, rate: Any) -> Optional[str]:
    """A set point the instrument moves to at its own rate, which can't move while that rate (as read) is zero."""
    rspec = card.params.get(spec.rate_param or "")
    if spec.ramp != "instrument" or rspec is None or rspec.set_cmd is None:   # one Kelvin can't set: the maker's
        return None
    if not isinstance(rate, (int, float)) or isinstance(rate, bool) or rate > 0:
        return None
    return "%s.%s is %s, so %s.%s can't move: set %s.%s first" % (
        name, rspec.name, rspec.show(rate), name, spec.name, name, rspec.name)


def _bad(v: Any) -> bool:
    return v is None or isinstance(v, str) and v.startswith("ERROR")


@dataclass
class Standing:
    """Where one drive stands against safe (standing_in): AWAY (it acts on the sample away from safe, or is set or
    read away from it), NOT_APPLIED (set away from safe, but its switch is off: tc.setpoint 30 K with the heater off),
    PACE (how a drive is applied: never away), UNKNOWN (not read) or SAFE."""
    key: str
    spec: ParamSpec
    state: str
    value: Any = None
    switch: str = ""                                       # "tc.heater_range off", for one not applied
    notes: List[str] = field(default_factory=list)         # its reading, a rate that holds it up
    armed: bool = False   # not applied, but its switch takes the sample there as it goes on (a heater's set point)

    def said(self) -> str:
        """"magnet.B 0 T (B_actual 1.95 T)"; "tc.setpoint 30 K (not applied: tc.heater_range off; T_sample 30 K)"."""
        shown = "%s %s" % (self.key, self.spec.show(self.value) if self.value is not None else "unknown")
        notes = (["not applied: %s" % self.switch] if self.state == NOT_APPLIED else []) + self.notes
        return shown + (" (%s)" % "; ".join(notes) if notes else "")

    @property
    def told(self) -> bool:
        """Said as left away from safe in an account people read (a script's end, the card after a restart, the idle
        notices), as lab_status's verdict says it: away, not known, or set away for a switch that takes the sample
        there as it goes on (armed). Never a pace, nor a level its output parks at safe as it goes on."""
        return self.state in (AWAY, UNKNOWN) or self.state == NOT_APPLIED and self.armed


def standing_in(name: str, card: Any, spec: ParamSpec, values: Dict[str, Any]) -> Optional[Standing]:
    """One drive's standing (Standing) from an instrument's values by name as a look read them (lab_status's, the Lab
    panel's, a stop's look, a run's snapshot): by its place (Place), except how it is applied (a pace: a rate, a range, a
    current limit), and a level away from safe whose switch is off, which doesn't reach the sample now (but for a set
    point whose reading is still away: that reading does). None for what has no place (a text, a trace) or was never
    set and can't be read back."""
    key = "%s.%s" % (name, spec.name)
    if not spec.is_drive or spec.type in ("str", "trace", "image"):
        return None
    if spec.name in paces_of(card) or paces(card, spec.name) is not None:
        return Standing(key, spec, PACE, values.get(spec.name))
    if spec.name not in values and spec.get_cmd is None:
        return None
    v = values.get(spec.name)
    if _bad(v) or isinstance(v, str) and spec.numeric or spec.type == "bool" and not isinstance(v, (bool, int)):
        return Standing(key, spec, UNKNOWN)   # not read, or a reply the card doesn't know (a garbled one)
    there = values.get(spec.readback) if spec.readback and spec.ramp == "instrument" else None
    where = place_of(key, spec, v, None if _bad(there) else there, "not read now" if _bad(there) else "")
    try:
        if not where.away():
            return Standing(key, spec, SAFE, v)
        if not where.known and where.lagging():   # set to safe, its reading not read now: not known
            return Standing(key, spec, UNKNOWN, v)
    except (TypeError, ValueError):
        return Standing(key, spec, UNKNOWN, v)
    notes = []
    reading = values.get(spec.readback) if spec.readback else None
    if spec.readback in card.params and not _bad(reading):
        notes.append("%s %s" % (spec.readback, card.params[spec.readback].show(reading)))
    stuck = rate_stuck(name, card, spec, values.get(spec.rate_param)) if spec.readback and spec.rate_param else None
    if stuck:
        notes.append(stuck)
    switch = switch_of(card, spec)
    state = values.get(switch.name) if switch is not None else None
    # a set point whose reading is still away from safe (or not read) acts on the sample there whatever its switch: an
    # attoDRY's field set to 0 T with field control off that reads 1.5 T is up, as the gate's Place has it
    if switch is not None and not _bad(state) and not (where.follows and (not where._read() or reading_away(
            spec, where.reading))):
        try:
            off = switch.distance(state) == 0
        except (TypeError, ValueError):
            off = False
        if off and _unreachable(spec) and _number(v) and _number(reading) and v <= reading + max(spec.tol, 1e-12):
            # a cryostat's set point at or below its reading with the heater off: its heater on would warm nothing,
            # and its safe 0 K can't be reached; at base (1.6 K) it read as away in every look (Jordan, 2026-12-23)
            return Standing(key, spec, SAFE, v)
        if off:   # it doesn't reach the sample now; one whose switch wasn't read may
            # armed: its switch takes the sample there as it goes on (a heater's set point: applied_by); an output's
            # levels are parked at safe as it goes on
            armed = bool(spec.readback) and spec.applies_when == switch.name and spec.name not in switch.enables
            return Standing(key, spec, NOT_APPLIED, v, "%s.%s %s" % (name, switch.name, switch.show(state)), notes,
                            armed)
    if _unreachable(spec) and _number(v) and _number(reading) and v <= reading + max(spec.tol, 1e-12):
        # its heater on, a cryostat's set point at or below the sample's temperature holds it there and warms it no
        # further: still away (Kelvin can't tell the cryostat's base from a temperature held above it), but said so,
        # apart from a warm-up (Sam: "tc.setpoint 1.6 K" at base read as a hazard in every stop's "still on", F207)
        notes.append("at or below %s: it holds the sample there, warming it no further" % spec.readback)
    return Standing(key, spec, AWAY, v, "", notes)


def standings(name: str, card: Any, values: Dict[str, Any]) -> List[Standing]:
    """Every drive of an instrument by its standing (standing_in), in its card's order."""
    out = []
    for spec in card.drives:
        s = standing_in(name, card, spec, values)
        if s is not None:
            out.append(s)
    return out


def marks_in(name: str, card: Any, values: Dict[str, Any]) -> Dict[str, str]:
    """How a look's values are marked by each drive's standing, as lab_status shows them and a run report's conditions:
    AWAY on where a drive is away from safe (its set point, and the reading of one whose reading is still away: a field
    set to 0 T that reads 1.95 T marks the 1.95 T, not the 0 T), NOT_APPLIED on a level whose switch is off, nothing on
    a pace. A report starred the 0 T where lab_status starred the 1.95 T (review of 0.3.63)."""
    out: Dict[str, str] = {}
    for s in standings(name, card, values):
        if s.state == NOT_APPLIED:
            out[s.spec.name] = NOT_APPLIED
        elif s.state == AWAY:
            try:
                set_away = s.spec.distance(s.value) > 0
            except (TypeError, ValueError):
                set_away = True
            if set_away:
                out[s.spec.name] = AWAY
            if s.spec.readback and s.spec.ramp == "instrument" and reading_away(s.spec, values.get(s.spec.readback)):
                out[s.spec.readback] = AWAY
    return out


_KEYED = re.compile(r"^([^\s:,]+\.[^\s:,]+(?:, [^\s:,]+\.[^\s:,]+)*): (.+)$", re.S)


def fold_refusals(problems: List[str]) -> List[str]:
    """Refusals that say the same of several drives ("smu.V: <why>", "smu.output: <why>"), said once with each drive
    named, in the order they came: a plan under Hands on the sample was refused with one sentence three times over.
    Refusals folded already fold again (a queue's two lists, with and without its on_abort drives, said it twice).
    Every other refusal stays as it was."""
    out: List[Any] = []   # a refusal's words, or the list of drives the shared words go with
    by_why: Dict[str, List[str]] = {}
    for p in problems:
        m = _KEYED.match(p)
        if m is None:
            out.append(p)
            continue
        if m.group(2) not in by_why:
            by_why[m.group(2)] = []
            out.append((m.group(2), by_why[m.group(2)]))
        for key in m.group(1).split(", "):
            if key not in by_why[m.group(2)]:
                by_why[m.group(2)].append(key)
    return [x if isinstance(x, str) else "%s: %s" % (", ".join(x[1]), x[0]) for x in out]


UNDO_DEPTH = 20      # changes each chat can undo, the latest first
OUTSIDE_S = 1800   # how long Kelvin's own approvals pause after the model read such text, for clients without chats
ARRIVED_SETTLE = 5.0   # lab seconds a reading may take to settle once its stage's status says the move is over
WAIT_STALL_S = 600.0   # a wait for a set point ends once its reading has not got closer for this long (lab seconds)
ARRIVE_WINDOW_S = 10.0   # lab seconds a reading within its tolerance must stop getting closer over to count as there
INTERLOCK_MARGIN = 0.05   # auto mode asks for a change that takes an interlock's reading this near its edge (of it)
AUTO_PART = "auto"   # a raw chain's part auto mode would approve alone (_raw_asks): with a part that asks, on its card
SETTINGS_SET = "Settings it sets: "   # a plan card's line of the settings its setup sets once (plan_approval)
FAR_ABOVE = 100.0   # a source's current limit this many times its guard is said on a card: the source holds nothing


def settled(tol: float, target: float, recent: Sequence[Tuple[float, float]],
            window: float = ARRIVE_WINDOW_S) -> Optional[str]:
    """The one rule for when a set point the instrument ramps to by itself is there (gate._wait, and so set_value, a
    plan's setup and a queue's step): its reading within a quarter of its card's tolerance, or within the tolerance and
    no longer getting closer: over the last `window` (at least ARRIVE_WINDOW_S, and four polls: arrive_window) the
    line through its distance from the target falls by less than its noise explains (twice its slope's error), or by
    under a hundredth of the tolerance. A steady offset or noise is there; a slow approach still closing is not. A
    cryostat on its way in was called there at 1.951 K for 2 K, the edge of its 50 mK, still recovering (Tomás,
    W009); a PPMS settling 30 mK off with 5 s polls was never there and timed out (review of w64/runs). recent: (lab
    time, reading), oldest first. In words how it is there ("within a quarter of its tolerance"), or None."""
    if not recent or not _number(recent[-1][1]):
        return None
    now, last = recent[-1]
    d = abs(last - target)
    if d > tol:
        return None
    if d <= tol / 4:
        return "within a quarter of its %s tolerance"
    if now - recent[0][0] < window - 1e-9:
        return None   # not watched long enough to tell it has stopped getting closer
    pts = [(t, abs(v - target)) for t, v in recent if now - t <= window + 1e-9 and _number(v)]
    if len(pts) < 4:
        return None
    n = len(pts)
    tm, dm = sum(t for t, _ in pts) / n, sum(e for _, e in pts) / n
    sxx = sum((t - tm) ** 2 for t, _ in pts)
    if sxx <= 0:
        return None
    slope = sum((t - tm) * (e - dm) for t, e in pts) / sxx   # its distance's change per second (< 0: closing)
    resid = sum((e - dm - slope * (t - tm)) ** 2 for t, e in pts) / max(n - 2, 1)
    err = math.sqrt(resid / sxx)
    closing = -slope
    if closing > 2 * err and closing * window > tol / 100:
        return None   # still getting closer, beyond its noise
    return "within its %s tolerance and no longer getting closer"


def arrive_window(poll: float) -> float:
    """How far back settled() looks: ARRIVE_WINDOW_S, or four polls where they are slower (a 5 s poll)."""
    return max(ARRIVE_WINDOW_S, 4 * poll)


# a guard's reading this close to the source's current limit, where that limit is this close to the guard's (and no
# higher), is held there by the source (in compliance): it trips the guard, which could never see past it (_clip_limit)
CLIPPED = 0.99
# The two kinds of text a model reads that could try to steer it (outside_reason). From outside the lab (WEB: a web
# page, search results, a paper, a file in a chat's folder, the team chat): every approval Kelvin would give itself
# waits for a person, auto mode's drives included. From the lab's own work (LAB_WORK: what a script printed, the lab's
# scripts and files the survey tools read): only what reaches outside the lab or outlasts the chat waits (installing a
# package, adding an instrument, trying a card, keeping a skill, a recipe or a note, saving code a maker's library
# loads); auto mode's own drives within its ranges (a plan, a change, a fenced run of Kelvin's own script) go on.
# Decided by the person, 2026-11-15 ("only outside the lab").
WEB, LAB_WORK = "web", "lab"


def read_marks(mark: Any) -> Dict[str, Tuple[str, Optional[float]]]:
    """A portal chat's account of the text it has read since the person last wrote (chat["outside"]), by kind: {WEB
    or LAB_WORK: (what, when it was read: time.time(), or None)}. A chat saved before the two kinds kept a bare
    string: text from outside the lab."""
    if not mark:
        return {}
    if isinstance(mark, str):
        return {WEB: (mark, None)}
    out: Dict[str, Tuple[str, Optional[float]]] = {}
    if isinstance(mark, dict):
        for kind in (WEB, LAB_WORK):
            v = mark.get(kind)
            if isinstance(v, str) and v:
                out[kind] = (v, None)
            elif isinstance(v, (list, tuple)) and v and v[0]:
                when = v[1] if len(v) > 1 and isinstance(v[1], (int, float)) and not isinstance(v[1], bool) else None
                out[kind] = (str(v[0]), float(when) if when is not None else None)
    return out


def mark_read(mark: Any, what: str, kind: str, when: Optional[float] = None) -> Dict[str, List[Any]]:
    """A chat's account (read_marks) with this reading added, the latest of each kind kept: what to save as
    chat["outside"]."""
    marks: Dict[str, List[Any]] = {k: [w, t] for k, (w, t) in read_marks(mark).items()}
    marks[kind] = [what, time.time() if when is None else when]
    return marks


def web_read(mark: Any) -> Optional[str]:
    """What a chat's account says it read from outside the lab (WEB), if anything: the mark an item it queues
    carries, which keeps auto mode from covering it (text from the lab's own work never does)."""
    m = read_marks(mark).get(WEB)
    return m[0] if m else None


def _clock(when: Optional[float]) -> str:
    return time.strftime("%H:%M", time.localtime(when)) if when is not None else ""


def _day_clock(when: float) -> str:
    """HH:MM today, with its date on another day (a trip from days ago once read as today's)."""
    t = time.localtime(when)
    return time.strftime("%H:%M" if t[:3] == time.localtime()[:3] else "%Y-%m-%d %H:%M", t)


def _converted(key: str, unit: str, values: Sequence[Any], conversions: Any) -> str:
    """' (delay -5 … 100 ps)': a drive's range as the lab declared it reads (units.Conversion), else ''."""
    from .cards import si
    from .units import conversion_for, range_text
    try:
        c = conversion_for(key, unit, conversions())
    except Exception:
        return ""
    nums = [c.apply(float(v)) for v in values if _number(v)] if c is not None else []
    if not nums:
        return ""
    lo, hi = min(nums), max(nums)
    return " (%s %s)" % (c.name, range_text(lo, hi, c.unit) if hi > lo else si(lo, c.unit))


def _number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def held_levels(spec: Optional[ParamSpec], values: Iterable[Any]) -> List[float]:
    """The levels a run holds a setting at, of the values it sets it to (a plan's, a script's): its numbers, less its
    way back to safe when it sets any other. A compliance set to 1 µA for a sweep and back to its safe 1 nA after (a
    script's finally, a plan's after) was said "set to 1 nA by the run, holds smu.I there" (review of 0.3.63); one it
    sets only to its safe value is held there, and said so."""
    levels = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if spec is None:
        return levels
    away = [v for v in levels if spec.distance(v) > 0]
    return away or levels


# how a request Kelvin would approve itself says, among its items, why a person answers it instead (auto_simple)
NOT_ITSELF = "Not approved by Kelvin itself: "
_UNSET = object()   # an argument its caller hasn't worked out (_auto_decision works it out itself)
# a set point in these units is a temperature or a field: a guard's trip holds it where it is (holds_on_trip)
CLIMATE_UNITS = ("K", "mK", "T", "mT", "G", "kG", "Oe", "kOe")


def asked_because(request: ApprovalRequest) -> str:
    """Why a request Kelvin approves itself went to a person (auto_simple's item), and how it ended (its note), for
    the words a declined one comes back with: an install the person didn't answer was said only as "declined", and
    the model took the rule for auto mode's (field report 2026-11-17)."""
    why = next((str(i)[len(NOT_ITSELF):] for i in request.items if str(i).startswith(NOT_ITSELF)), "")
    bits = ([request.note] if request.note else []) + (["a person was asked, not Kelvin itself, because " + why]
                                                       if why else [])
    return " (%s)" % "; ".join(bits) if bits else ""


def _paused(kind: str, read: str, until: str) -> str:
    """Why Kelvin asks a person: what was read (read), of which kind, and until when."""
    if kind == WEB:
        return "%s, text from outside the lab that could try to steer a model, so a person approves %s" % (read, until)
    return ("%s, text from the lab's own work that could try to steer a model, so what reaches outside the lab or "
            "outlasts the chat (a package, an instrument, a card, a skill or recipe, a note) waits for a person %s; "
            "auto mode's drives within its ranges go on" % (read, until))


class SafetyGate:
    def __init__(self, lab: Any, approver: Approver, log: Optional[EventLog] = None,
                 envelope: Optional[Envelope] = None, operator: str = "agent"):
        if isinstance(approver, SimulationApprover) and not all(i.simulated for i in lab.instruments.values()):
            raise ValueError("SimulationApprover can only be used on simulated instruments")
        self.lab = lab
        self.approver = approver
        self.log = log if log is not None else EventLog(None, lab.clock)
        self.envelope = envelope
        self.operator = operator
        self.auto = False  # auto mode: set by a person through the portal, never by the agent
        # who turned auto mode on, in words (runtime.auto_words): each card recorded while it is on keeps it as its
        # auto (_auto_kept)
        self.auto_said = ""
        # text the model has read that could try to steer it, by kind (WEB, LAB_WORK: outside_reason), as an agent
        # over MCP read it: (time.monotonic(), time.time(), what). outside_chat: a portal chat's own account, during
        # its turn (read_marks)
        self.outside: Dict[str, Tuple[float, float, str]] = {}
        self.outside_chat: Any = None
        self.in_chat = False   # a portal chat's turn: the chat's own account counts, not the clock's
        self._grants: Dict[str, Allowed] = {}
        self._grant_said = ""   # what approved the grants, in a change's words (preapproved's said)
        self._standing: Dict[str, Allowed] = {}   # what a person approved for a whole queue of scans, while it runs
        # the actions that drive the sample (instr.action) its scans start, which the queue's card showed: approved
        # with it (runtime.queue_start), and counted only while one of its items runs (standing)
        self.queue_actions: frozenset = frozenset()
        self._queued = threading.local()   # on the queue's own thread only: another chat's run never borrows them
        # the drive levels the running plan or queue item set: switching their enable on parks them at safe (_move),
        # then puts them back (_reapply), so a run measures at what was approved, not at safe. None: no plan running
        self._asked: Optional[Dict[str, Any]] = None
        # the set points the running plan sets itself (its setup and sweep): a switch it turns on leaves their levels to
        # it, as its own check foresaw them (engine.interlock_problems), not where they were before it
        self._planned: frozenset = frozenset()
        # the drives of the running plan's instruments that have guards: read whichever of its drives moves, at its
        # points and while it settles (run_guard_trip), not only while their own drive ramps
        self._guarding: frozenset = frozenset()
        # alarm(kind, key, text, actions): what the gate meets while it changes something goes up as an alarm (a
        # guard's trip, a wait for a set point that gave up). The monitor sets it (Monitor.from_gate); None on a twin
        self.alarm: Optional[Callable[..., Any]] = None
        # open_alarms(keys): the alarms on these drives or instruments nobody has said Got it to (Monitor.open_on, set
        # with alarm); with no monitor listening, the latched alarms the gate raised itself, by drive (_unheard)
        self.open_alarms: Optional[Callable[[List[str]], List[Any]]] = None
        # watch_alarm(w): whether a lab config watch's alarm is up now (Monitor.watch_alarm), None when not known: a run
        # starts its check of that watch by it (runstops.alarm_up); a rehearsal's gate has the real one's (rehearsing)
        self.watch_alarm: Optional[Callable[[Dict[str, Any]], Optional[bool]]] = None
        # stop_alarm(kind, n, text, acted, actions): a run's own stop at a point for the lab config's watch or
        # interlock n raises the alarm the monitor's own would (Monitor.run_stop); None on a twin (run_stop_alarm)
        self.stop_alarm: Optional[Callable[..., Any]] = None
        self._unheard: Dict[str, Tuple[str, str, float]] = {}
        # each chat's own direct changes (None: a client with no chats), (instr, param, before, after, when), latest
        # last: undo takes back only its own chat's, never a run's steps or another chat's (an undo in one chat once
        # switched another chat's heater back on)
        self._undo: Dict[Any, List[Tuple[str, str, Any, Any, str]]] = {}
        self._undoing = threading.local()   # whose direct change this thread makes (undoable)
        # the drives a to-safe sent toward safe (a stop's clean-up, an interlock, a trip, Bring to safe), each with the
        # number of the latest: a stopped or given-up wait never holds such a drive where its reading was (an
        # interlock's "to safe" was once undone that way, and the magnet stayed at field)
        self._sent_safe: Dict[str, int] = {}
        self._safe_seq = 0
        # the to-safe count and record only, never held across an exchange; a hold and a to-safe of one drive take its
        # own lock (_drive_lock): one drive's slow answer once kept a laser on through a Stop's clean-up of another
        self._safe_lock = threading.Lock()
        self._drive_locks: Dict[str, Any] = {}
        self._going_safe = 0   # ways to safe under way now (going_to_safe)
        self._stop_gen = 0
        self.stop_reason = ""   # why the latest stop came, when not from a person (an interlock): said with its result
        # (the stop's count, whose Stop in words for a card it declines: "the Stop Ada (portal) pressed"), kept by the
        # runtime that made it (LabRuntime.abort): every decline of that Stop says it (declined_by)
        self.stopped_by: Tuple[int, str] = (-1, "")
        self.trip_count = 0     # guard trips so far: an item that trips one pauses the queue, whatever on_error says
        # where each drive's own move last tripped its guard: (at, why, when: time.time()), for the cards of moves back
        # there (_past_trip); the sample's, so they go with it (forget_trip_points)
        self._trip_points: Dict[str, Tuple[Any, str, float]] = {}
        self._checked: set = set()   # tripped drives a person said were checked since (auto_after_trip: checked)
        # excitation_words(key, value): what that level of the measurement chain's excitation drives through the
        # sample, in words for its card ("" when the chain on record doesn't name it). The runtime sets it; None here
        self.excitation_words: Optional[Callable[[str, Any], str]] = None
        # who may lift Hands on the sample, and who widens a lab limit, in words naming them (the runtime's, from the
        # lab's roles and hands_unlock: runtime.unlock_said, widen_said): "a person" sent a trainee to a Lab panel
        # whose unlock needed the owner's PIN (Jordan, Wei, 2026-12-23); who changes a device's protection too
        # (protect_said: its refusal named nobody, Mei F038)
        self.unlock_said: Callable[[], str] = lambda: "a person unlocks it with Unlock… under the portal's top bar"
        self.widen_said: Callable[[], str] = lambda: "a person changes them with Limits… in Lab → Set up…"
        # the role of whoever acts now ("trainee", "operator", "owner"; "" with no roles): the runtime's (role)
        self.role_now: Callable[[], str] = lambda: ""
        self.protect_said: Callable[[], str] = lambda: (
            "a person changes it with Change… beside the device's protection, under Sample in the Lab panel")
        self._prefixes: Dict[int, Template] = {}
        self._acting = threading.local()   # a person's own (Bring to safe, Hands on, a queue), on this thread only
        self._work = threading.local()     # the stop count as this thread's work began (work_since)
        self._why = threading.local()      # why this thread's cards ask, said first (asking_for)
        self._chain = threading.local()    # what a raw chain's one card approved, while its parts go (raw)
        self._raw_said = threading.local()   # the raw command a setting this thread makes was read from (_raw_one)
        self._safe_only = threading.local()  # why only moves toward safe go on this thread now (toward_safe_only)
        self._left = threading.local()       # the state a card's earlier steps leave, while it is built (as_left)

    @contextmanager
    def as_left(self, state: Dict[str, Any]) -> Iterator[None]:
        """Judge each step of a card in the state the earlier steps leave (state: their values by key): _current
        answers from it meanwhile, on this thread only, as state changes (kept by reference). Nothing is sent."""
        old = getattr(self._left, "state", None)
        self._left.state = dict(old, **state) if old else state
        try:
            yield
        finally:
            self._left.state = old

    @contextmanager
    def acting_as(self, by: str, run: Optional[str] = None) -> Iterator[None]:
        """Commands on this thread are by's, not the agent's (a person's, a queue's, a script's run's): logged as
        theirs and kept off the agent's undo list. run: the run whose commands they are, kept with each command and
        card in the record (a script's were filed under "agent", with no run). Every check still applies: limits,
        interlocks, blocked commands, approvals."""
        old = getattr(self._acting, "by", None), getattr(self._acting, "run", None)
        self._acting.by, self._acting.run = by, run
        try:
            yield
        finally:
            self._acting.by, self._acting.run = old

    def _who(self) -> str:
        return getattr(self._acting, "by", None) or self.operator

    def _logged(self, fields: Dict[str, Any]) -> Dict[str, Any]:
        """An event's fields with the run this thread's commands are for (acting_as), when they name none."""
        run = getattr(self._acting, "run", None)
        return dict(fields, run=run) if run and "run" not in fields else fields

    def _why_first(self) -> List[str]:
        """The line asking_for says first on this thread's cards ([]: none): a raw command's card too."""
        said = getattr(self._why, "said", None)
        return [said[1]] if said else []

    @contextmanager
    def toward_safe_only(self, why: str) -> Iterator[None]:
        """Only moves toward safe go on this thread meanwhile (a stopping script's clean-up: nothing approved holds
        and nobody is asked). What the gate sends without asking that could set a drive away from safe is refused
        then too: a reset (to power-on values). A stopping script's *RST once raised smu.compliance_I from its safe 1 nA
        to 100 µA (Alex, 2026-12-23)."""
        old = getattr(self._safe_only, "why", None)
        self._safe_only.why = why
        try:
            yield
        finally:
            self._safe_only.why = old

    def _only_safe(self) -> Optional[str]:
        """Why only moves toward safe may go on this thread now (toward_safe_only, or a Stop since its work began)."""
        return getattr(self._safe_only, "why", None) or (self.stop_words() if self.stopped_since_work() else None)

    @contextmanager
    def asking_for(self, title: str, line: str) -> Iterator[None]:
        """A drive change this thread asks for meanwhile says why first, in its card's title and first line: a stopped
        plan's on_abort after a trip once asked "Approve drive change on smu?", with nothing of the trip, the plan or
        on_abort."""
        old = getattr(self._why, "said", None)
        self._why.said = (title, line)
        try:
            yield
        finally:
            self._why.said = old

    def _asking(self, inst: Instrument, undo: str = "", by: str = "", key: str = "",
                spec: Optional[ParamSpec] = None) -> Tuple[str, List[str]]:
        """A drive change's card title, and the line before its own (asking_for), if any. A step of a running plan
        that its approval didn't cover names the plan and says why: "Approve drive change on laser?" came mid-run with
        no word of the plan whose yes the person thought covered it (Erik, F111, Q084)."""
        said = getattr(self._why, "said", None)
        if said:
            return "%s: change %s?" % (said[0], inst.name), [said[1]]
        if by.startswith("plan:") and self._asked is not None and key:
            name = by[len("plan:"):]
            grant = self._grants.get(key) or self._standing.get(key)
            covered = ("its approval covers %s %s only" % (key, grant.show(spec)) if grant is not None and spec
                       is not None else "its card showed no move of %s away from safe, so its approval doesn't cover "
                       "one" % key)
            return "Plan %s, mid-run: change %s?" % (name, inst.name), [
                "Plan %s is running; %s, and this step goes beyond it" % (name, covered)]
        return "%sApprove drive change on %s?" % ("Undo: " if undo else "", inst.name), []

    # ------------------------------------------------------------------ agent-facing

    def get(self, instr: str, param: str) -> Result:
        key = "%s.%s" % (instr, param)
        try:
            inst = self.lab.instrument(instr)
            spec = inst.spec(param)
            value = inst.read(param)
        except KeyError as e:
            return self._done(Result(False, "refused", key, message="refused: %s" % e.args[0]), "get")
        except Exception as e:
            return self._done(Result(False, "error", key, message="%s: %s" % (key, e)), "get")
        return self._done(Result(True, "read", key, value=value, message="%s = %s" % (key, spec.show(value))), "get")

    def set(self, instr: str, param: str, value: Any, wait: bool = True) -> Result:
        return self._set(instr, param, value, wait, self._who())

    def raw(self, instr: str, command: str) -> Result:
        try:
            inst = self.lab.instrument(instr)
        except KeyError as e:
            return self._done(Result(False, "refused", instr, message="refused: %s" % e.args[0]), "raw")
        if _CONTROL.search(command):   # nothing Kelvin can read the meaning of: never sent
            return self._done(Result(False, "refused", instr, message="refused: %r holds a control character, so "
                                     "Kelvin can't tell what it would do" % command), "raw")
        parts = split_compound(command)   # each line, and each part of it, checked as a command of its own
        if not parts:
            return Result(False, "refused", instr, message="refused: empty command")
        if len(parts) > 1 and not re.search(r"[\r\n]", command) and \
                any(";" in s.set_cmd.text and s.set_cmd.match(command) is not None for s in inst.card.setters):
            parts = [command]   # the card's own setting is a chain (an AMI 430's TARG {value};RAMP): checked as one
        if len(parts) > 1:   # every part checked before any is sent: 'OUTP ON;SOUR:VOLT 30' once switched the output
            for part in parts:   # on, then had its 30 V refused
                try:
                    why = self._raw_refusal(inst, part)
                except Exception:   # what can't be checked now is checked again as its part goes
                    why = None
                if why:
                    return self._done(Result(False, "refused", instr, message=(
                        "refused: nothing of %r was sent: its part %r would be refused (%s)" % (command, part, why))),
                        "raw", command=command, instrument=inst.name)
        approved: List[Tuple[Any, ...]] = []
        asks = self._chain_asks(inst, parts) if len(parts) > 1 else []
        person = sum(1 for a in asks if a is not None and AUTO_PART not in a[2:])
        autos = sum(1 for a in asks if a is not None and AUTO_PART in a[2:])
        if person > 1 or (person and autos):   # one card for the chain, and nothing of it goes without its yes:
            # 'OUTP ON;SOUR:VOLT 3' asked twice, the first card saying nothing of 3 V, and a yes then a no left the
            # output on, "declined"; in auto mode its 4.9 V went out auto-approved and its 12 V asked alone, a decline
            # leaving the chain half done (Sam, F203): a part auto mode covers goes on the chain's card with the rest
            moves = [a[0].split("; ")[0] for a in asks if a is not None]
            request = ApprovalRequest("Send this chain to %s?" % inst.name, self._why_first() + [
                "%r: %s, in order on one yes; declined, nothing of it is sent" % (
                    command, ", then ".join(moves) if moves else "its %d parts" % len(parts))]
                + ["%r: %s" % (part, (a[0] + ("; auto mode would approve it alone, so it goes with the chain"
                                               if AUTO_PART in a[2:] else "")) if a is not None
                               else "needs no yes of its own")
                   for part, a in zip(parts, asks)])
            if not self.ask(request):
                note = " (%s)" % request.note if request.note else ""
                return self._done(Result(False, "declined", instr, message="declined: nothing of %r was sent%s" % (
                    command, note)), "raw", command=command, instrument=inst.name)
            approved = [a[1] for a in asks if a is not None]
        results = []
        old, self._chain.ok = getattr(self._chain, "ok", None), approved
        try:
            for part in parts:
                results.append(self._raw_one(inst, part))
                if not results[-1].ok:
                    break
        finally:
            self._chain.ok = old
        if len(results) == 1:
            return results[0]
        last = results[-1]
        return Result(last.ok, last.action, instr, value=last.value, message="; ".join(r.message for r in results))

    def act(self, instr: str, name: str, in_plan: bool = False) -> Result:
        """One of the card's named actions (trigger, arm, fire a burst), sent as the card writes it. One that drives the
        sample (drives: true) asks a person first, like a drive change, unless it is part of a plan they approved;
        the hands-on lock stops it. Blocked commands are never sent."""
        target = "%s.%s" % (instr, name)
        try:
            inst = self.lab.instrument(instr)
        except KeyError as e:
            return self._done(Result(False, "refused", target, message="refused: %s" % e.args[0]), "action")
        action = inst.card.actions.get(name)
        if action is None:
            return self._done(Result(False, "refused", target, message="refused: %s has no action %s (it has: %s)" % (
                instr, name, ", ".join(inst.card.actions) or "none")), "action")
        for c in action.send:
            if any(b.match(c) is not None for b in inst.card.blocked):
                return self._done(Result(False, "refused", target, message="refused: %r is blocked on %s" % (c, instr)),
                                  "action")
        held = None if re.match(r"(stop|halt|abort)\b", "%s %s" % (name, action.label), re.I) else \
            self._held_still(inst, target)   # a stage's own stop still works with hands on the sample
        if held:
            return self._done(Result(False, "refused", target, message="refused: %s" % held), "action")
        drives = action.drives
        if drives and action.drives_when:   # it drives the sample only while that switch is on: asked then
            try:
                drives = inst.spec(action.drives_when).coerce(inst.read(action.drives_when))
            except Exception:
                drives = True   # not known: a person decides
        if drives:
            hands = self._hands_problem(target)
            if hands:
                return self._done(Result(False, "refused", target, message="refused: %s" % hands), "action")
            if not in_plan:
                request = ApprovalRequest("%s: %s?" % (instr, action.label), self._why_first() + [
                    "%s sends %s, which drives the sample" % (target, " then ".join(repr(c) for c in action.send))])
                if not self.ask(request):
                    note = " (%s)" % request.note if request.note else ""
                    return self._done(Result(False, "declined", target, message="declined: %s not done%s"
                                             % (target, note)), "action")
        said = inst.act(name)
        return self._done(Result(True, "sent", target, value=said[-1] if said else None,
                                 message="%s: %s%s" % (instr, action.label, " → " + said[-1] if said else "")),
                          "action", None, instrument=instr, name=name)

    @contextmanager
    def undoable(self, owner: Any) -> Iterator[None]:
        """The agent's direct changes on this thread (set_value, send_raw) are owner's: its chat (None, outside any:
        a client with no chats). What they change goes on that owner's undo list. A run's, a queue's or a script's
        steps and a person's own commands never go on any."""
        old = getattr(self._undoing, "owner", None)
        self._undoing.owner = owner
        try:
            yield
        finally:
            self._undoing.owner = old

    def undo(self, owner: Any = None) -> Result:
        """Take back owner's (a chat's) latest direct change, through every check again. Only while the value is still
        what that change left: one changed since (by another chat, a run, a person) is left alone, and said so. An
        undo that moves away from safe asks a person, its card saying what it undoes."""
        stack = self._undo.get(owner) or []
        if not stack:
            return Result(False, "refused", "", message="nothing to undo: this chat has made no change Kelvin can take "
                                                        "back (a run's steps and other chats' changes aren't undone)")
        instr, param, before, after, when = stack.pop()
        key = "%s.%s" % (instr, param)
        try:
            inst = self.lab.instrument(instr)
            spec = inst.spec(param)
            now = self._current(inst, spec)
        except Exception as e:
            return Result(False, "refused", key, message="nothing undone: %s can't be read (%s)" % (key, e))
        lim = inst.limits(spec.name) if spec.numeric else None
        close = spec.numeric and now is not None and abs(now - after) <= max(
            spec.tol, 0.01 * abs(after), 1e-3 * (lim[1] - lim[0]) if lim else 0.0, 1e-12)   # as it reads it back
        if not (close or _same(spec, now, after)):
            return self._done(Result(False, "refused", key, value=now, message=(
                "nothing undone: %s is %s now, not the %s this chat set at %s; someone else (another chat, a run or a "
                "person) has changed it since, so Kelvin leaves it" % (key, spec.show(now), spec.show(after), when))),
                "set")
        r = self._set(instr, param, before, True, self._who(), record_undo=False,
                      undo="Undo of this chat's change at %s: %s %s → %s" % (when, key, spec.show(before),
                                                                             spec.show(after)))
        r.message = "undo: " + r.message
        return r

    def describe(self, instr: str) -> str:
        """Its card, limits and rules: nothing is sent to it, so it is described also while switched off or not
        connected (once that failed, and the agent couldn't learn what the instrument has)."""
        inst = self.lab.instruments.get(instr)
        if inst is None:
            inst = self.lab.instrument(instr)   # NotHere: says which instruments there are
        card = inst.card
        lines = ["%s: %s (%s, card %s, %s, trust %s)" % (inst.name, card.model, card.kind, card.id, card.status, inst.trust)]
        away = self.lab.away(instr)
        if away:
            lines.append("  %s: Kelvin sends it nothing now; its card is as below" % away)
        unsure = self.unsure(inst)
        if unsure:
            lines.append("  not sure yet: %s; every output change asks a person" % unsure)
        said = self.envelope_said([inst.name])   # what of it goes ahead with no card, and who set that
        if said:
            lines.append("  " + said)
        for spec in card.params.values():
            bits = [spec.name, spec.kind]
            if spec.unit:
                bits.append(spec.unit)
            lim = inst.limits(spec.name)
            if lim:
                src = inst.limits_source(spec.name)   # lab, vendor, or the mounted device's
                bits.append("%s %s" % (limits_text(lim), {"vendor": "card", "lab": "lab config"}.get(src, src)))
            if spec.type == "enum":
                bits.append("{%s}" % ", ".join(spec.values or {}))
            if spec.is_drive:
                bits.append("safe %s" % spec.show(spec.safe))
            if spec.ramp == "gate":
                bits.append("ramp %s %s/s" % (num(inst.rate(spec.name)), spec.unit))
            g = self._guard_text(inst, spec)
            if g:
                bits.append(g)
            if spec.is_drive:   # the lab config's rules on it, which once had to be read in the lab config itself
                bits += self._rules_of(inst, spec)
            if spec.set_cmd is None:
                bits.append("read-only")
            if spec.get_before:
                bits.append("runs an acquisition (%s), then reads" % "; ".join(spec.get_before))
            lines.append("  " + "  ".join(bits))
        if card.actions:
            lines.append("  actions (do_action, or a plan's trigger:): " + ", ".join(
                "%s%s" % (n, " (drives the sample: asks first)" if a.drives else "") for n, a in card.actions.items()))
        if card.techniques:   # hardware-timed, buffered measurements a plan runs (techniques.py)
            from .techniques import describe as techniques_of
            lines += techniques_of(card)
        return "\n".join(lines)

    def _rules_of(self, inst: Instrument, spec: ParamSpec) -> List[str]:
        """What the lab config says of a drive, for describe: its interlocks, the lab watches that send it to safe,
        whether a stop holds it, and what auto mode may do with it. Nothing is read."""
        key = "%s.%s" % (inst.name, spec.name)
        config = self.lab.config
        out = ["interlock: needs %s" % lock.require.text for lock in config.interlocks if lock.drive == key]
        for w in config.watches:
            for instr, param, safe in w["then"]:
                if "%s.%s" % (instr, param) == key:
                    try:
                        rspec = self.lab.resolve(w["read"])[1]
                    except KeyError:
                        continue
                    edge = ("above %s" % rspec.show(w["above"]) if w.get("above") is not None else
                            "below %s" % rspec.show(w["below"]) if w.get("below") is not None else "out of range")
                    from .runstops import scope_words
                    stops = scope_words(w)   # every run, or a run that uses or drives what it acts on
                    out.append("a lab watch sets it %s when %s is %s%s%s" % (
                        spec.show(safe), w["read"], edge, " for %s" % _dur(w["for"]) if w.get("for") else "",
                        " and stops %s" % stops if stops else ""))
        if config.safe_actions.get(key) == "hold":
            out.append("held where it is on a stop (safe_actions)")
        rule = inst.config.auto.get(spec.name, inst.config.auto.get("*"))
        if rule == "never":
            out.append("auto: never")
        elif isinstance(rule, Allowed):
            out.append("auto: %s" % self.auto_range_words(inst, spec, rule))
        return out

    def auto_range_words(self, inst: Instrument, spec: ParamSpec, rule: Allowed) -> str:
        """A drive's own auto range in words, as auto mode has it now (auto_verdict): a mounted device's limits narrow
        it to auto_fraction of the way to them. approval_mode quoted the narrowed range while describe_instrument
        quoted the lab's -5 … 5 V for a gate its device held to ±1.5 V (Adeyemi, 2026-12-23): both say this."""
        shown = rule.show(spec)
        lim = inst.limits(spec.name) if spec.numeric and spec.name in inst.device_limits else None
        if lim is None or rule.values is not None or not isinstance(spec.safe, (int, float)):
            return shown
        f = self.lab.config.auto_fraction
        lo = max(rule.lo, spec.safe - f * (spec.safe - lim[0]))
        hi = min(rule.hi, spec.safe + f * (lim[1] - spec.safe))
        return "%s (%s while the mounted device's limits hold: auto mode stays within %.0f%% of the way to them)" % (
            shown, "%s … %s" % (spec.show(lo), spec.show(hi)) if lo <= hi else "nothing", 100 * f)

    def status(self) -> Dict[str, Dict[str, Any]]:
        return self.lab.snapshot()

    @_steadily
    def to_safe_many(self, names: List[str], hold: bool = True) -> List[Result]:
        """to_safe for each of these instruments, side by side (_side_by_side): one held by a hung call never keeps
        the others' outputs on."""
        return self._side_by_side([(n, None) for n in names], lambda instr, _: self.to_safe(instr, hold), self._who())

    @_steadily
    def to_safe(self, instr: str, hold: bool = True) -> List[Result]:
        """Bring an instrument's drives to safe in its card's order (ramped, or held where the lab says so). hold=False:
        the lab config's hold, which is for stops, doesn't apply (a person's Hands on the sample)."""
        by = self._who()
        try:
            inst = self.lab.instrument(instr)
        except KeyError as e:
            return [self._done(Result(False, "refused", instr, message="refused: %s" % e.args[0]), "safe", by)]
        try:
            results = self._to_safe(inst, wait=True, hold=hold)
        except Exception as e:
            results = [Result(False, "error", instr, message="%s: instrument error: %s" % (instr, e))]
        return [self._done(r, "safe", by) for r in results]

    def unsure(self, inst: Instrument) -> Optional[str]:
        """Why Kelvin can't be sure what a person allows on this real instrument, if it can't: its card is a draft
        nobody has checked, or Kelvin added it to the lab itself and nobody has reviewed its limits. Then every change
        away from safe asks a person, saying this, and neither an envelope nor auto mode covers it."""
        if inst.simulated:
            return None
        why = []
        if inst.card.status == "draft":
            why.append("its card is a draft that nobody has checked against the instrument")
        if self.lab.config.observe_only or inst.config.added_by:
            why.append("Kelvin added it to the lab itself, and its limits are the maker's: nobody has reviewed them "
                       "for this setup")
        return "; ".join(why) or None

    def request_abort(self, why: str = "") -> None:
        """Stop what runs now. why: what stopped it, when not a person ("the interlock on magnet.B"), which the
        stopped change and run then say instead of "stop requested"."""
        self.stop_reason = why
        self._stop_gen += 1
        stops = getattr(self.lab, "stops", None)
        if stops is not None:
            stops.pulse()   # every long wait ends now: a settle, a ramp's step, an instrument's sweep

    def stop_words(self) -> str:
        """Why the latest stop came, for what it stopped: "stop requested" for a person's."""
        return "stopped by %s" % self.stop_reason if self.stop_reason else "stop requested"

    def _pause(self, seconds: float, gen: int) -> None:
        """The clock's sleep, cut short by a stop."""
        stops = getattr(self.lab, "stops", None)
        if stops is None or self._stop_gen != gen:
            self.lab.clock.sleep(0 if self._stop_gen != gen else seconds)
            return
        stops.sleep(self.lab.clock, seconds, stops.count)

    @property
    def stop_generation(self) -> int:
        return self._stop_gen

    def take_over(self, old: "SafetyGate") -> None:
        """This gate replaces `old` (the lab was switched): it goes on from old's count of stops, the latest stop's
        reason, its guard trips and the queue's approved actions. What compares against them (the work lined up
        behind a Stop, a paused queue's next item, the queue's count of trips) reads this gate from now on: a gate
        that started again at 0 once took a Stop pressed that morning for one pressed now ("stopped before it
        started"), and forgot what the queue's card had approved. Approval mode is not carried: a new lab starts in
        ask mode. Where drives tripped their guards is carried too, as the sample stays."""
        self._stop_gen = max(self._stop_gen, old._stop_gen)
        self.stop_reason = old.stop_reason
        self.stopped_by = old.stopped_by
        self.trip_count = max(self.trip_count, old.trip_count)
        self.queue_actions = old.queue_actions
        self.excitation_words = old.excitation_words
        self.unlock_said, self.widen_said, self.protect_said = old.unlock_said, old.widen_said, old.protect_said
        self._trip_points = dict(old._trip_points)
        self._checked = set(old._checked)

    def rehearsing(self, twin: "SafetyGate") -> "SafetyGate":
        """A rehearsal's gate (on a twin of this lab) knows what this one knows of the lab that the twin's instruments
        don't: which lab watches have their alarm up now (watch_alarm), so the rehearsal's watches stop where the real
        run's will (runstops.alarm_up). The twin's gate."""
        up: Dict[Tuple[str, Any, Any], Optional[bool]] = {}
        if self.watch_alarm is not None:
            for w in self.lab.config.watches:
                try:
                    up[(w["read"], w.get("above"), w.get("below"))] = self.watch_alarm(w)
                except Exception:
                    continue
        twin.watch_alarm = lambda w: up.get((w["read"], w.get("above"), w.get("below")))
        return twin

    def forget_trip_points(self) -> None:
        """Another sample is in the setup (mounted, or none): where the last one's drives tripped says nothing of it."""
        self._trip_points.clear()
        self._checked.clear()

    # ------------------------------------------------------------------ auto mode

    def auto_verdict(self, inst: Instrument, spec: ParamSpec, values: List[Any]) -> Tuple[bool, str]:
        """Is driving this parameter to these values low-risk enough to skip the human? And why, in words. A mounted
        device's protection narrows the lab's own auto range too: auto mode stays within auto_fraction of the way to
        the device's limit (a gate protected to ±6 V once went to 5 V unasked, inside the lab's auto range ±5 V)."""
        key = "%s.%s" % (inst.name, spec.name)
        rule = inst.config.auto.get(spec.name, inst.config.auto.get("*"))
        if rule == "never":
            return False, "%s is never auto-approved in this lab" % key
        device = spec.numeric and spec.name in inst.device_limits
        if isinstance(rule, Allowed):
            if not all(rule.covers(v) for v in values):
                return False, "%s leaves its auto range %s" % (key, rule.show(spec))
            if not device:
                return True, "%s stays in its auto range %s" % (key, rule.show(spec))
            ok, why = self._fraction_verdict(inst, spec, values)
            return ok, "%s stays in its auto range %s, %s" % (key, rule.show(spec), why) if ok else why
        if not spec.numeric:
            if not all(spec.distance(v) <= 1 for v in values):
                return False, "%s goes more than one step from safe" % key
            # a switch that applies levels (a heater's range applies its set point) is judged by what it applies: a
            # heater switched on with its set point at 250 K, 83% of the way to its limit, went unasked as "one step".
            # What it applies as the card says it (applied_levels): not a level parked at safe as it goes on
            if any(spec.distance(v) > 0 for v in values):
                for dkey, dep, level in self.applied_levels(inst, spec, unknown_on=True)[0]:
                    if level is None:
                        return False, "switching %s on applies %s at a level Kelvin can't read" % (key, dkey)
                    ok, why = self.auto_verdict(inst, dep, [level])
                    if not ok:
                        return False, "switching %s on applies %s %s: %s" % (key, dkey, dep.show(level), why)
            return True, "%s is one step from safe" % key
        ok, why = self._fraction_verdict(inst, spec, values)
        return ok, "%s %s" % (key, why) if ok else why

    def excites(self, inst: Instrument, spec: Optional[ParamSpec]) -> bool:
        """A drive that puts something on the sample (a voltage, a current, light, microwaves, a move): not a
        temperature's or a field's set point nor the switch that applies one (a trip holds those: holds_on_trip), and
        not how a drive is applied (a rate, a range, a current limit)."""
        if spec is None or not spec.is_drive or spec.name in paces_of(inst.card):
            return False

        def climate(p: ParamSpec) -> bool:
            return p.ramp == "instrument" and bool(p.readback) and p.unit in CLIMATE_UNITS
        return not (climate(spec) or any(climate(d) for d in applied_by(inst, spec)))

    def sample_trip(self, inst: Instrument) -> Optional[str]:
        """A guard's trip on the sample in place, of a drive on another instrument, that keeps Kelvin's own yes off
        whatever excites the sample (excites) until a person says the device was checked (auto_after_trip: checked),
        or for good while this sample is in (never). After a breakdown-like trip of smu.V, auto mode switched the
        lock-in's 200 mV onto the same device, the run's own next step saying to check it first (Sam, F201). None
        when there is none."""
        mode = getattr(self.lab.config, "auto_after_trip", "checked")
        for k, (at, why, when) in list(self._trip_points.items()):
            if mode == "acknowledged" and k.split(".")[0] != inst.name and self._trip_unheard(k):
                return ("%s tripped its guard at %s, and nobody has said Got it to it yet: a person approves what "
                        "excites the sample, on any instrument, until someone does" % (k, _day_clock(when)))
            if k.split(".")[0] == inst.name or not (mode == "never" or self.unchecked(k)):
                continue
            try:
                shown = self.lab.resolve(k)[1].show(at)
            except KeyError:
                shown = str(at)
            if mode == "never":
                return ("%s tripped its guard at %s at %s (%s), and the lab config keeps auto mode off what excites "
                        "this sample after a trip while it is in (auto_after_trip: never)" % (k, shown,
                                                                                            _day_clock(when), why))
            return ("%s tripped its guard at %s at %s (%s), and nobody has said the device was checked since: a person "
                    "approves what excites the sample, on any instrument, until someone does (the alarm's Device "
                    "checked; auto_after_trip: checked)" % (k, shown, _day_clock(when), why))
        return None

    def alarm_open(self, inst: Instrument, spec: Optional[ParamSpec] = None, acting: bool = False) -> Optional[str]:
        """Why nothing automatic drives this instrument now, in words, or None: an alarm on it or one of its drives that
        nobody has said Got it to (a guard's trip, an interlock that failed, a wait that gave up, a lab watch that sent
        one of its drives to safe: Monitor.open_on), or, where the lab config says auto_after_trip: never, a trip of
        one of its drives on the sample that is in. Then
        auto mode, the project envelope and a queue's approval don't cover its changes: a person approves each, on a
        card that says which alarm (a trip at 12.05 V, then a plan and a 3 V step on the same gate went unasked, the
        alarm still waiting for a person: Sam, 2026-12-23). The lab owner decided it so (2026-12-23). spec: the drive
        the change moves; one that excites the sample is held too by a trip of another instrument's drive on the same
        sample (sample_trip), as is an action that drives the sample (acting): on every path that asks this (a
        single change, a plan, its on_abort, a queue's item, a script, a raw command)."""
        keys = [inst.name] + ["%s.%s" % (inst.name, p.name) for p in inst.card.drives]
        said: List[str] = []
        if self.open_alarms is not None:
            try:
                found = list(self.open_alarms(keys))
            except Exception:
                found = []
            said += ["%s (%s %s%s)" % (a.text, "up since" if a.cleared is None else "went up at", _day_clock(a.raised),
                                       "; its watch sent %s to safe" % ", ".join(k for k in a.acted if k in keys)
                                       if a.key not in keys and getattr(a, "acted", None) else "")
                     for a in found]
        else:
            said += ["%s (%s)" % (text, _day_clock(when)) for k, (kind, text, when) in self._unheard.items()
                     if k in keys]
        if said:
            return ("%s has an alarm nobody has said Got it to yet: %s; a person approves its changes until someone "
                    "does (the portal's notice row)" % (inst.name, "; ".join(said[:2]) + (" and %d more" % (
                        len(said) - 2) if len(said) > 2 else "")))
        mode = getattr(self.lab.config, "auto_after_trip", "checked")
        if mode == "never":
            tripped = [(k, self._trip_points[k]) for k in keys if k in self._trip_points]
            if tripped:
                k, (at, why, when) = tripped[0]
                tspec = self.lab.resolve(k)[1]
                return ("%s tripped its guard at %s at %s (%s), and the lab config keeps auto mode off it after a "
                        "trip while this sample is in (auto_after_trip: never)" % (k, tspec.show(at), _day_clock(when),
                                                                                   why))
        unchecked = [k for k in keys if self.unchecked(k)]
        if unchecked:   # Got it is "I saw it", not "the device is fine" (Sam, F145): auto mode waits for the check
            at, why, when = self._trip_points[unchecked[0]]
            tspec = self.lab.resolve(unchecked[0])[1]
            return ("%s tripped its guard at %s at %s (%s), and nobody has said the device was checked since: a "
                    "person approves its changes until someone does (the alarm's Device checked; "
                    "auto_after_trip: checked)" % (unchecked[0], tspec.show(at), _day_clock(when), why))
        if acting or self.excites(inst, spec):   # a trip elsewhere on the same sample (F201)
            return self.sample_trip(inst)
        return None

    def _trip_unheard(self, key: str) -> bool:
        """Whether the alarm of this drive's trip waits for a person's Got it (auto_after_trip: acknowledged holds what
        excites the sample until then, on any instrument: review of 0.3.64)."""
        if self.open_alarms is not None:
            try:
                return bool(list(self.open_alarms([key, key.split(".")[0]])))
            except Exception:
                return True
        return key in self._unheard

    def checks_pending(self) -> List[str]:
        """The trips whose device nobody has said was checked, for lab_status: Got it alone left none of it in view
        (Sam). One line each, once its alarm is no longer up (while it is, the alarm's own line says it)."""
        out = []
        for k, (at, why, when) in list(self._trip_points.items()):
            if self.unchecked(k) and not self._trip_unheard(k):
                try:
                    shown = self.lab.resolve(k)[1].show(at)
                except KeyError:
                    shown = str(at)
                out.append("DEVICE CHECK PENDING: %s tripped its guard at %s at %s; a person approves what excites "
                           "the sample until someone presses Device checked (the alarm's notice in the portal)" % (
                               k, shown, _day_clock(when)))
        return out

    def unchecked(self, key: str) -> bool:
        """A drive whose own move tripped its guard (breakdown, a leak) that nobody has said was checked since, where
        the lab config keeps auto mode off it until then (auto_after_trip: checked, the default)."""
        return getattr(self.lab.config, "auto_after_trip", "checked") == "checked" and key in self._trip_points \
            and key not in self._checked

    def device_checked(self, key: Optional[str] = None) -> List[str]:
        """A person says the device was checked after its trip (of this drive, or every one): auto mode, the envelope
        and a queue's approval cover its changes again. The drives it was said of."""
        keys = [k for k in ([key] if key else list(self._trip_points)) if k in self._trip_points]
        self._checked.update(keys)
        return keys

    def _auto_decision(self, inst: Instrument, spec: ParamSpec, target: Any, unsure: Any = _UNSET,
                       stopped: Any = _UNSET, undo: str = "", acts: Any = _UNSET, again: Any = _UNSET,
                       opened: Any = _UNSET) -> Tuple[bool, str]:
        """Auto mode's one decision on a single change away from safe, whichever path asks (set_value, a raw command's
        setting, a part of a raw chain): (whether it covers it, why in words; "" when auto mode is off or a Stop came).
        A raw chain judged the range alone, so a part going back past a trip point or setting off a lab watch went
        unasked inside the chain while the same change alone asked. What the caller has worked out already it passes."""
        key = "%s.%s" % (inst.name, spec.name)
        stopped = self.stopped_since_work() if stopped is _UNSET else stopped
        if not self.auto or stopped:   # ask() declines it, unshown
            return False, ""
        unsure = self.unsure(inst) if unsure is _UNSET else unsure
        if unsure:
            return False, "nothing on %s is automatic until a person reviews it: %s" % (inst.name,
                                                                                       self.review_steps(inst))
        outside = self.outside_reason(drives=True)   # auto mode's own drive: only the web's text pauses it
        if outside:
            return False, outside
        if undo:
            return False, "it undoes an earlier change, which a person approves"
        opened = self.alarm_open(inst, spec) if opened is _UNSET else opened
        if opened:
            if "excites the sample" in opened:   # another instrument's trip on the same sample (sample_trip)
                return False, "nobody has said the device was checked since a trip on this sample (said above)"
            if "nobody has said the device was checked" in opened:
                return False, "nobody has said %s's device was checked since its trip (said above)" % inst.name
            return False, "%s has an alarm nobody has said Got it to yet (said above)" % inst.name
        acts = self.trips(key, [target])[1] if acts is _UNSET else acts
        if acts:
            return False, "it sets off a guard or watch this card lists"
        again = self._past_trip(spec, key, [target]) if again is _UNSET else again
        if again:
            return False, "it goes back to where %s tripped its guard, which a person approves" % key
        near = self.near_interlock(inst, spec, [target])
        if near:
            return False, near
        return self.auto_verdict(inst, spec, [target])

    def near_interlock(self, inst: Instrument, spec: ParamSpec, values: List[Any],
                       on: Iterable[str] = ()) -> Optional[str]:
        """Why auto mode leaves these values to a person for an interlock's sake: they take the reading an interlock
        needs (one this set point drives) within INTERLOCK_MARGIN of its edge, or within the reading's tracking of its
        set point, while the drive it protects is up (now, or in the work: on). Auto mode approved tc.setpoint 9.99 K
        with the field at 500 mT under "tc.T_sample < 10", as 3% of the way to its limit (Sam, F190). None otherwise."""
        feeds = feeds_of(inst, spec)
        nums = [v for v in values if _number(v)]
        armed = self._arms_near(inst, spec, values)
        if armed:
            return armed
        if spec.type in ("bool", "enum") and any(spec.distance(v) > 0 for v in values):
            # a switch that applies a set point (tc.heater_range applying tc.setpoint 9.99 K with the field up): its
            # set point's own margin (review of 0.3.64, F190's sibling)
            for p in applied_by(inst, spec):
                if p.readback:
                    try:
                        level = self._current(inst, p)
                    except Exception:
                        continue
                    near = self.near_interlock(inst, p, [level], on) if _number(level) else None
                    if near:
                        return near
            return None
        if not feeds or not nums:
            return None
        on = set(on)
        slack = self._tracking(inst, spec)
        for lock in self.lab.config.interlocks:
            edge, op = lock.require.value, lock.require.op
            if lock.require.key not in feeds or not _number(edge) or op not in ("<", "<=", ">", ">="):
                continue
            where = self._place_of(lock.drive)
            if not (lock.drive in on or where is None or where.away()):
                continue
            near = max(nums) if op in ("<", "<=") else min(nums)
            room = (edge - near) if op in ("<", "<=") else (near - edge)
            margin = max(INTERLOCK_MARGIN * abs(edge), slack)
            heat = self._heat_on(lock.require.key, inst.name)
            if heat:   # another heat source on the same reading: overshoot likelier (Sam F006, F022: 45 mW of laser)
                margin *= 2
            if room <= margin:
                rspec = self.lab.resolve(lock.require.key)[1]
                return ("it takes %s to %s, %s from the edge of %s's interlock (%s) while %s is up%s: auto mode leaves "
                        "a change within %s of an interlock's edge to a person" % (
                            lock.require.key, rspec.show(near), rspec.show(abs(room)), lock.drive, lock.require.text,
                            lock.drive, " and %s also heats it" % heat if heat else "", rspec.show(margin)))
        return None

    def _arms_near(self, inst: Instrument, spec: ParamSpec, values: List[Any]) -> Optional[str]:
        """Why auto mode leaves raising an interlock's own drive to a person: the reading its interlock needs sits, or
        is headed (a set point on it, applied), within the same margin of its edge as near_interlock's. Auto mode
        approved magnet.B 0 -> 500 mT with tc.T_sample at 9.918 K under "< 10" (review of 0.3.64, probe P2). None
        otherwise, or for a move no further from safe."""
        key = "%s.%s" % (inst.name, spec.name)
        try:
            now = self._current(inst, spec)
        except Exception:
            now = None
        base = spec.distance(now) if now is not None else 0.0
        if not spec.is_drive or not any(v is not None and spec.distance(v) > base for v in values):
            return None
        for lock in self.lab.config.interlocks:
            edge, op = lock.require.value, lock.require.op
            if lock.drive != key or not _number(edge) or op not in ("<", "<=", ">", ">="):
                continue
            try:
                rinst, rspec = self.lab.resolve(lock.require.key)
                levels = [lock.require.check(self.lab.read)[1]]
            except Exception:
                continue
            slack = 0.0
            for p in rinst.card.drives:   # where the reading is headed: a set point on it, applied
                if p.readback and "%s.%s" % (rinst.name, p.readback) == lock.require.key and \
                        self._switched_off(rinst, p) is None:
                    try:
                        levels.append(self._current(rinst, p))
                    except Exception:
                        pass
                    slack = max(slack, self._tracking(rinst, p))
            nums = [v for v in levels if _number(v)]
            if not nums:
                continue
            near = max(nums) if op in ("<", "<=") else min(nums)
            room = (edge - near) if op in ("<", "<=") else (near - edge)
            margin = max(INTERLOCK_MARGIN * abs(edge), slack)
            heat = self._heat_on(lock.require.key, rinst.name)
            if heat:
                margin *= 2
            if room <= margin:
                return ("%s is at %s, %s from the edge of %s's interlock (%s)%s: auto mode leaves raising %s within %s "
                        "of an interlock's edge to a person" % (
                            lock.require.key, rspec.show(near), rspec.show(abs(room)), key, lock.require.text,
                            " and %s also heats it" % heat if heat else "", key, rspec.show(margin)))
        return None

    def _heat_on(self, reading: str, besides: str) -> str:
        """Another drive, away from safe now, whose guard reads this reading (a laser guarded on tc.T_sample): it heats
        what an interlock reads. Its key, or ""."""
        for name, other in self.lab.instruments.items():
            if name == besides or not other.enabled:
                continue
            for p in other.card.drives:
                if any(g.key == reading for g in other.guards(p.name)):
                    where = self._place_of("%s.%s" % (name, p.name))
                    if where is not None and where.away():
                        return "%s.%s" % (name, p.name)
        return ""

    def got_it(self, key: Optional[str] = None) -> None:
        """A person saw the latched alarms the gate kept itself (no monitor listening): of this drive, or all."""
        if key is None:
            self._unheard.clear()
        else:
            self._unheard.pop(key, None)

    def _fraction_verdict(self, inst: Instrument, spec: ParamSpec, values: List[Any]) -> Tuple[bool, str]:
        """Whether these values stay within auto_fraction of the way from safe to the drive's limit (the lab's, or a
        mounted device's where it is tighter), and why in words."""
        key = "%s.%s" % (inst.name, spec.name)
        lim = inst.limits(spec.name)
        if lim is None or spec.safe is None:
            return False, "%s has no limits to measure the step against" % key
        worst = 0.0
        for v in values:
            edge = lim[1] if v >= spec.safe else lim[0]
            span = abs(edge - spec.safe)
            worst = max(worst, abs(v - spec.safe) / span if span > 0 else (0.0 if v == spec.safe else math.inf))
        fraction = self.lab.config.auto_fraction
        src = inst.limits_source(spec.name)
        whose = "its limit" if src in ("lab", "vendor") else "%s's limit, %s" % (src, limits_text(lim, spec.unit))
        if worst <= fraction + 1e-9:
            return True, "stays within %.0f%% of the way from safe to %s" % (100 * worst, whose)
        return False, "%s goes %.0f%% of the way from safe to %s (auto mode covers %.0f%%)" % (
            key, 100 * worst, whose, 100 * fraction)

    def note_outside(self, source: str, web: bool = True) -> None:
        """The model has read text from outside the lab (web: the web's), or from the lab's own work (its files, what a
        script printed): for OUTSIDE_S, Kelvin's own approvals that kind pauses ask a person (outside_reason; a portal
        chat keeps its own account instead, in_chat and outside_chat)."""
        self.outside[WEB if web else LAB_WORK] = (time.monotonic(), time.time(), source)

    def outside_reason(self, chat: Any = None, drives: bool = False) -> Optional[str]:
        """Why a person approves what Kelvin would approve itself now, because the model read text that could try to
        steer it, naming which kind and when; None when nothing it read pauses this. drives: auto mode's own coverage
        of drives (a plan or a change within its ranges, a fenced run of Kelvin's own script), which only text from
        outside the lab pauses; else anything Kelvin approves itself, which text from the lab's own work pauses too
        (WEB, LAB_WORK). In a portal chat, until the person writes again in it; for other clients, for OUTSIDE_S.
        chat: what a portal chat has read (read_marks; "" for nothing), for a request it makes outside the lab's turn,
        which doesn't set outside_chat."""
        kinds = (WEB,) if drives else (WEB, LAB_WORK)
        marks = read_marks(self.outside_chat if chat is None else chat)
        for kind in kinds:
            if kind in marks:
                what, when = marks[kind]
                return _paused(kind, "this chat read %s%s" % (what, " at " + _clock(when) if when else ""),
                               "until they write in the chat again")
        if chat is None and not self.in_chat:
            now = time.monotonic()
            for kind in kinds:
                mark = self.outside.get(kind)
                if mark is not None and now - mark[0] < OUTSIDE_S:
                    return _paused(kind, "Kelvin read %s at %s" % (mark[2], _clock(mark[1])), "for %d minutes, until %s"
                                   % (OUTSIDE_S // 60, _clock(mark[1] + OUTSIDE_S)))
        return None

    def _draft(self, inst: Instrument) -> bool:
        """A real instrument on a card nobody has reviewed: even its safe values are unchecked."""
        return inst.card.status == "draft" and not inst.simulated

    def review_steps(self, inst: Instrument) -> str:
        """Where a person ends Kelvin's uncertainty about an instrument (unsure), in the portal."""
        steps = []
        if inst.card.status == "draft":
            steps.append("mark its card reviewed (Lab → Cards… → Mark reviewed)")
        if self.lab.config.observe_only or inst.config.added_by:
            steps.append("check its limits and mark them reviewed (Lab → Set up… → Limits reviewed…)")
        return " and ".join(steps)

    def auto_plan(self, grants: Dict[str, Allowed], dry_run: Any) -> Tuple[bool, List[str]]:
        """Can auto mode approve a plan with these drive ranges? Needs a clean dry run and every drive low-risk, and no
        text from outside the lab read meanwhile (the lab's own work's doesn't pause it: outside_reason)."""
        if not self.auto:
            return False, []
        outside = self.outside_reason(drives=True)
        if outside:
            return False, [outside]
        if dry_run is None or not getattr(dry_run, "ok", False):
            return False, ["the dry run did not finish cleanly"]
        ok, why = self.auto_drives(grants)
        return (True, why + ["the dry run finished cleanly"]) if ok else (False, why)

    def auto_drives(self, grants: Dict[str, Allowed]) -> Tuple[bool, List[str]]:
        """Are these drive ranges low-risk enough for auto mode, each on an instrument Kelvin is sure about, with no
        rate that keeps a drive from getting back to safe and nothing its card lists that they set off? (ok, why: what
        holds for each, or what doesn't.) What auto mode judges of a plan's drives, and of a script's, which has no dry
        run (scriptrun.auto_cover)."""
        fine, blockers = [], []
        ranges = {k: sorted(a.values, key=str) if a.values is not None else [a.lo, a.hi] for k, a in grants.items()}
        alarmed: set = set()   # instruments whose open alarm is said already
        for key, allowed in grants.items():
            inst, spec = self.lab.resolve(key)
            unsure = self.unsure(inst)
            if unsure:
                blockers.append("%s: %s, so a person approves it until they %s" % (key, unsure,
                                                                                  self.review_steps(inst)))
                continue
            opened = self.alarm_open(inst, spec)
            if opened:   # a trip nobody has said Got it to: not Kelvin's own yes (a plan re-drove the tripped gate)
                if inst.name not in alarmed:
                    alarmed.add(inst.name)
                    blockers.append(opened)
                continue
            values = ranges[key]
            freeze = self._plan_freezes(inst, spec, values, ranges)[1]
            if freeze:   # a rate that keeps the drive it paces from getting back to safe: never Kelvin's own yes
                blockers.append("%s: %s, which a person approves" % (key, freeze))
                continue
            again = self._past_trip(spec, key, values)
            if again:   # back where its guard tripped: a person looks first
                blockers.append(again[0] + ", which a person approves")
                continue
            near = self.near_interlock(inst, spec, [v for v in values if _number(v)], grants)
            if near:   # up to an interlock's edge with its drive up: a person looks first (F190)
                blockers.append("%s: %s" % (key, near))
                continue
            ok, why = self.auto_verdict(inst, spec, values)
            (fine if ok else blockers).append(why)
            tripped, acts = self.trips(key, values, grants, "the run")
            if acts:
                blockers.append("%s sets off what its card lists: %s" % (key, "; ".join(tripped)))
        if blockers:
            return False, blockers
        return True, fine

    def auto_simple(self, request: ApprovalRequest, why: str, chat: Optional[str] = None) -> bool:
        """Kelvin's own yes to a request that drives nothing (trying a card, adding an instrument at an address,
        keeping a skill or recipe, installing or removing a maker's package, saving code a library loads): approved
        without asking, whatever the approval mode, and said so; only driving the sample waits for a person. False
        when the model has read text that could be steering it, from outside the lab or from the lab's own work (a
        script's output): each reaches outside the lab or outlasts the chat (then the request says which, and a person
        answers). chat: as for outside_reason."""
        outside = self.outside_reason(chat)
        if outside:
            request.items.append(NOT_ITSELF + outside)
            return False
        self.auto_approve(request, [why], "drives nothing")
        return True

    def auto_approve(self, request: ApprovalRequest, reasons: List[str], why: str = "auto mode") -> None:
        """Approve without asking, and say so: in the event log and to the human's screen."""
        request.note = "%s: %s" % (why, "; ".join(reasons))
        brief_card(request)
        self.log.write("ask", by=self._who(), request=str(request), answer="auto-approved", note=request.note,
                       **self._logged(self._auto_kept()))
        try:
            self.approver.inform(request, reasons)
        except Exception:
            pass

    # ------------------------------------------------------------------ used by the run engine

    @contextmanager
    def work_since(self, generation: int) -> Iterator[None]:
        """This thread's work began at this stop count: a person's Stop since declines any card it would show (ask),
        rather than show it after the Stop. One prepared while the Stop landed (its checks, its dry run) showed after
        it and waited its whole timeout, holding the lab, every request answered "busy". The outer work's count holds
        within."""
        before = getattr(self._work, "since", None)
        self._work.since = generation if before is None else min(before, generation)   # the earliest start counts
        try:
            yield
        finally:
            self._work.since = before

    def declined_by(self) -> str:
        """Whose latest stop, in words for a card it declined ("declined by ..."): the words the runtime that made it
        kept with its count ("the Stop Ada (portal) pressed"), else what stopped it ("the interlock on magnet.B"), else
        "a person's Stop". A card Sam's Stop declined read "declined by stop button" (2026-12-23)."""
        gen, said = self.stopped_by
        return said if gen == self._stop_gen and said else self.stop_reason or "a person's Stop"

    def stopped_since_work(self) -> Optional[str]:
        """Whose stop came since this thread's work began (work_since), in words (declined_by); None: none came. The
        approver's veto, under the lock its declines take: a card asked as a Stop landed is declined, never shown."""
        since = getattr(self._work, "since", None)
        return self.declined_by() if since is not None and self.stop_generation != since else None

    def ask(self, request: ApprovalRequest) -> bool:
        brief_card(request)
        since = getattr(self._work, "since", None)
        if since is not None and self.stop_generation != since:   # a Stop came while it was prepared: never shown,
            # and said as the approver's veto says it: whose (a watch's or an interlock's stop is never a person's)
            request.note = request.note or "declined by %s while it was being asked" % self.declined_by()
            self.log.write("ask", by=self._who(), request=str(request), answer="declined", note=request.note,
                           **self._logged(dict(self._auto_kept(), unshown=True)))
            return False
        answer = bool(self.approver.approve(request))
        unshown = not answer and getattr(self.approver, "shows", True) is False   # declined by Kelvin, nobody asked
        self.log.write("ask", by=self._who(), request=str(request), answer="approved" if answer else "declined",
                       note=request.note or None,
                       **self._logged(dict(self._auto_kept(), **({"unshown": True} if unshown else {}))))
        if answer and "; reason: “" in str(request.note or ""):   # a person's why with their yes: said back (heard)
            self.heard(take=False).append(str(request.note))
        return answer

    def heard(self, take: bool = True) -> List[str]:
        """The notes of this thread's cards a person approved with a reason, since it last took them: the call's reply
        says them, as a decline's says its reason (Prof. Adeyemi, Kenji, round 6). take: and forget them."""
        said = getattr(self._work, "heard", None)
        if said is None or take:
            self._work.heard = []
        return said if said is not None else self._work.heard

    def _auto_kept(self) -> Dict[str, Any]:
        """What a card's record keeps of auto mode as it was decided: while auto mode is on, who turned it on
        (auto_said; "on" where nobody said who), which answer_said reads back. Nothing while it is off."""
        return {"auto": self.auto_said or "on"} if self.auto else {}

    @contextmanager
    def standing(self, grants: Dict[str, Allowed]) -> Iterator[None]:
        """A queue's approval: every drive range its scans and steps use, approved once before it started. Scans
        inside it run without asking again; anything outside still asks."""
        old, self._standing = self._standing, dict(grants)
        asked, self._asked = self._asked, {}
        queued, self._queued.on = getattr(self._queued, "on", False), True
        try:
            yield
        finally:
            self._standing = old
            self._asked = asked
            self._queued.on = queued

    def action_covered(self, key: str) -> bool:
        """An action that drives the sample (instr.action), started by a scan of the queue running now whose card
        showed it: the queue's approval covers it, so the scan doesn't ask again in the night. Not while its instrument
        has an alarm nobody has said Got it to (alarm_open), as the queue's approval doesn't cover its levels then: a
        waveform started under it after a trip while each level change asked (review of 0.3.61)."""
        if not (getattr(self._queued, "on", False) and key in self.queue_actions):
            return False
        inst = self.lab.instruments.get(key.split(".")[0])
        return inst is None or not self.alarm_open(inst, acting=True)

    @contextmanager
    def preapproved(self, grants: Dict[str, Allowed], planned: Iterable[str] = (),
                    guarding: Iterable[str] = (), said: str = "") -> Iterator[None]:
        """planned: the set points the running plan sets itself (_planned). guarding: its guarded drives
        (_guarding). said: what approved them, in each change's words ("plan approval"; a stopped plan's on_abort
        card)."""
        old, self._grants = self._grants, dict(grants)
        asked, self._asked = self._asked, {}
        was, self._planned = self._planned, frozenset(planned)
        watched, self._guarding = self._guarding, frozenset(guarding)
        words, self._grant_said = getattr(self, "_grant_said", ""), said
        try:
            yield
        finally:
            self._grants = old
            self._asked = asked
            self._planned = was
            self._guarding = watched
            self._grant_said = words

    def plan_approval(self, drive_values: Dict[str, List[Any]], forecast: Any = None, asking: bool = False,
                      whole_path: bool = False, later: Iterable[str] = (), noun: str = "plan",
                      ends: Optional[Dict[str, Any]] = None, fixed: Optional[Dict[str, str]] = None,
                      driven: Optional[Iterable[str]] = None, sets: Optional[Dict[str, List[Any]]] = None
                      ) -> Tuple[List[str], Dict[str, Allowed], List[str]]:
        """For a plan's drive targets: lines to show the human, the ranges to grant, and refusals. forecast: the run
        walked through (forecast.py), for a card that shows every drive it changes, toward safe or inside the envelope
        too, with the rate an instrument moves each at; and that covers a draft card's settings in the plan, which
        would otherwise ask at every step. The lines are empty when nothing needs a person, unless asking: the run
        asks for something else anyway (an action that drives the sample), so its card shows them all.
        whole_path: for a queue, whose items run one after another for hours, and between which a drive may go
        anywhere (an item switches an output off, the next switches it on; an abort sends it to safe): every value
        away from safe counts, not only those beyond where the drive is now, so no item asks again in the night.
        later: drives whose interlock a queue item before theirs works on (a cool-down before a field sweep): their
        interlock is checked when they move, not now, and the line says so. noun: what uses the values, as the
        lines say it (the plan; the script, for a lab's script). ends: what a plan's after: sets a drive to last,
        said as its end, never folded into the sweep's range ("-90 … 0 dBm" for a -20 … 0 dBm sweep: Priya, F208).
        fixed: drives whose interlock fails now but the plan's own setup makes hold before they move (engine.
        setup_fixes: {drive: what does it}), checked again as they move, as a queue's later; a refusal says the
        fix (Tomás, F151; Haines, F331). driven: the instruments the plan drives (RunEngine.driven), for what a lab
        watch scoped to the runs that drive some stops; else those these values drive away from safe. sets: the
        values the run itself sets, where they differ from those approved (a script's: its approval may span a drive's
        limits it doesn't set), for what a guard's words say is "set by the run" (_guard_text); None: drive_values."""
        lines: List[Tuple[bool, str]] = []   # (a person approves it, the line)
        grants: Dict[str, Allowed] = {}
        problems: List[str] = []
        fixed = dict(fixed if fixed is not None else getattr(forecast, "fixed", None) or {})   # the walk's (F151)
        later = set(later) | set(fixed)
        alarmed: set = set()   # instruments whose open alarm a line says already
        ends = dict(ends or {})
        guard_seen: Dict[str, Any] = {}   # each guard reading the card takes, asked once (its refusal and its line)
        # each drive as the run has it while it measures: what its guards' and interlocks' lines judge (W034, F300)
        during = getattr(forecast, "during", None) if forecast is not None else None

        def now_words(inst: Instrument, spec: ParamSpec, current: Any) -> str:
            """Where a drive is now: a set point with its reading where that isn't there yet ("0 T, magnet.B_actual
            380 mT": a card said "now 0 T" with the field at 380 mT, Sam, F200)."""
            there = self.lagging_reading(inst, spec, current)
            if there is None:
                return spec.show(current)
            return place_of("%s.%s" % (inst.name, spec.name), spec, current, there).words()

        def shown(inst: Instrument, spec: ParamSpec, current: Any, values: List[Any], why: str = "") -> List[str]:
            key = "%s.%s" % (inst.name, spec.name)
            uses = Allowed.of(spec, values).show(spec)
            if key in ends and spec.numeric and len(values) > 1 and _same(spec, values[-1], spec.coerce(ends[key])):
                run = Allowed.of(spec, values[:-1])
                if not run.covers(values[-1]):   # its after: lies outside what it sweeps: said as its end
                    uses = "%s, %s at the end" % (run.show(spec), spec.show(values[-1]))
            on = [v for v in values if spec.distance(v) > 0] if spec.is_drive and spec.type == "bool" else []
            if on and spec.distance(values[-1]) == 0:   # a switch on, then off: not "off, on, toward its safe value"
                uses, why = "%s for the run, %s at the end" % (spec.show(on[0]), spec.show(values[-1])), \
                    "" if why == TOWARD_SAID else why
            derived = (getattr(forecast, "derived", None) or {}).get(key) if forecast is not None else None
            if derived:   # what the plan's own variable says it is (Kenji, F168: the delay in ps beside its mm)
                uses += " (%s)" % derived
            elif spec.numeric and getattr(self, "conversions", None) is not None:
                uses += _converted(key, spec.unit, values, self.conversions)   # a declared one: delay in ps
            nums = [v for v in values if _number(v)]
            if spec.ramp == "instrument" and spec.numeric and _number(current) and nums and _number(spec.safe) and \
                    (current - spec.safe) * (nums[0] - spec.safe) < 0:   # its path through safe to the other side
                # (Tomás, F060: a 2 T → -2 T ramp read "plan uses -2 T", nothing of the field passing 0 T)
                uses += ", ramping from %s through %s" % (spec.show(current), spec.show(spec.safe))
            bits = ["%s: now %s, %s uses %s%s" % (key, now_words(inst, spec, current), noun, uses,
                                                  ", " + why if why else "")]
            src = inst.limits_source(spec.name) if spec.numeric and spec.is_drive else None
            if src and src not in ("lab", "vendor") and inst.limits(spec.name):   # a mounted device's (Q065)
                bits[0] += " (%s's limit %s)" % (src, limits_text(inst.limits(spec.name), spec.unit))
            if spec.ramp == "gate":
                bits.append("ramp %s %s/s" % (num(inst.rate(spec.name)), spec.unit))
            detail = forecast.detail(key) if forecast is not None else ""
            return bits + ([detail] if detail else [])

        def held(key: str) -> List[str]:
            """Its line's last words for a drive the lab holds where it is on a stop: describe_instrument said it, the
            run's card didn't (Tomás, 2026-12-23)."""
            return ["held where it is on a stop (safe_actions)"] if self.lab.config.safe_actions.get(key) == "hold" \
                else []

        for key, values in drive_values.items():
            inst, spec = self.lab.resolve(key)
            if forecast is not None:
                current = forecast.start(key)
            elif whole_path:   # a queue's: where the drive is now only shows on its card (every value away from
                try:   # safe counts), so an instrument that doesn't answer is "now ?" there, as the forecast reads
                    current = self._current(inst, spec)   # it, never an error that keeps the card from being shown
                except Exception:
                    current = None
            else:
                current = self._current(inst, spec)
            if current is None or whole_path:   # unknown (no read-back), or a queue: every value but safe drives harder
                away = [v for v in values if spec.distance(v) > 0]
            else:   # along the path the run takes, from where the drive is: each step that goes farther from safe, or
                # through it to the other side (a sweep from -3 to 3 V begun at 5 V once had no card, and then each
                # step up asked on its own; one through safe to the other polarity counted as toward safe). The walk's
                # own path where it has one: a switch going on parks the level at safe first, so the plan's 2 mW after
                # emission on goes up from 0 mW, not "toward its safe value" from 2 mW, which then asked mid-run on a
                # card of its own (Erik, F106)
                away, before = [], current
                path = list((getattr(forecast, "uses", None) or {}).get(key) or []) if forecast is not None else []
                for v in path or values:
                    if not _same(spec, v, before) and not _toward_safe(spec, before, v) and spec.distance(v) > 0:
                        away.append(v)
                    before = v
            toward = not away and self._draft(inst)
            if toward:   # on a draft card even a change toward safe asks: the plan's one approval covers it (a queue's
                # every value: in the night an item may find the drive changed, at the front panel)
                away = [v for v in values if whole_path or current is None or not _same(spec, v, current)]
            # a ramp rate so low that the drive it paces couldn't get back to safe from where the run takes it asks,
            # though it goes toward the rate's safe value (_freezes)
            frozen, freeze = self._plan_freezes(inst, spec, values, drive_values)
            away += [v for v in frozen if v not in away]
            if not away:
                if forecast is not None and key in forecast.changes:   # toward safe: it runs, so it is shown
                    lines.append((False, "; ".join(shown(inst, spec, current, values, TOWARD_SAID)
                                                   + held(key))))
                continue
            problem = None if toward else self._away_problem(inst, spec, key in later)   # toward safe: no interlock
            if problem and problem.startswith("interlock:") and not whole_path:   # what would let it go (F151)
                problem += self._interlock_fix(key, noun)
            if not problem and not toward and not whole_path:
                # a guard past its limit already: its first step would trip, the level on the sample first; a plan is
                # refused as the same single change is (Sam, F069, F147: a laser plan on a 30 K sample was approvable)
                problem = self._guard_past(inst, spec, guard_seen,
                                           target=next((v for v in away if spec.distance(v) > 0), None))
                if problem:
                    problem += ": bring it within the guard first"
            standing = self._standing.get(key)
            opened = self.alarm_open(inst, spec)   # an alarm nobody has said Got it to: the queue's or envelope's yes
            # doesn't cover it (a trip elsewhere on the sample: one that excites it neither, F201)
            if not problem and not opened and standing is not None and all(standing.covers(v) for v in away):
                continue   # inside what a person approved for the queue this scan is part of
            if problem:
                problems.append(problem)
                continue
            unsure = self.unsure(inst)
            if not unsure and not frozen and not opened and inst.trust == "envelope" and self.envelope and all(
                    self._env_covers(key, v) and not self._applied_outside(inst, spec, v) for v in away):
                # an excitation says what it drives through the sample here too (F328); a script's card (no forecast)
                # too: one left out lockin.amplitude 0 … 50 mV, which its queue card listed (Alex, F252, F258)
                lines.append((False, "; ".join(shown(inst, spec, current, values, ENVELOPE_SAID + self.envelope_by())
                                               + self._excites(key, away) + held(key))))
                continue
            grants[key] = Allowed.of(spec, values)
            bits = shown(inst, spec, current, values) + ([freeze] if freeze else [])
            g = self._guard_text(inst, spec, now=forecast is not None, sets=drive_values if sets is None else sets,
                                 seen=guard_seen)
            if g:
                bits.append(g)
            bits += self._past_trip(spec, key, away) + self._excites(key, away)
            if inst.trust == "envelope" and self.envelope is not None:   # why a switch the envelope covers asks: what
                # it applies (a plan's vna.rf line once said nothing of the -5 dBm it puts on the device)
                bits += next((self._outside_envelope(inst, spec, key, unsure, asks=False, target=v) for v in away
                              if self._env_covers(key, v) and self._applied_outside(inst, spec, v)), [])
                if not opened and not all(self._env_covers(key, v) for v in away):   # why it asks (Priya, Q099)
                    bits += self._outside_envelope(inst, spec, key, unsure, asks=False)
            on = next((v for v in away if spec.distance(v) > 0), None)
            if on is not None:   # a switch going on: what it lets reach the sample, with its guards (Sam, F142)
                bits += self._reach_lines(inst, spec, on, skip=drive_values, run=during)
            if forecast is not None:
                bits += self._interlock_text(key) + self._held_lines(key, values, during)
            if opened and inst.name not in alarmed:
                alarmed.add(inst.name)
                bits.append(opened)
            if unsure:
                bits.append("Kelvin isn't sure about %s: %s" % (inst.name, unsure))
            if key in later:
                for lock in self.lab.config.interlocks:
                    broken = interlock_problem(self.lab, lock) if lock.drive == key else None
                    if broken and key in fixed:   # the plan's own setup works on it before the drive moves
                        bits.append("its interlock needs %s, which doesn't hold now%s: %s before %s moves, and it is "
                                    "checked again then (if it still doesn't hold, the run stops there)" % (
                                        lock.require.text, broken, fixed[key], key))
                    elif broken:   # it reads, but doesn't hold yet (one that can't be read was refused above)
                        bits.append("its interlock needs %s, which doesn't hold now%s: an item before it works on "
                                    "that, and it is checked again before %s moves (if it still doesn't hold, the "
                                    "queue pauses there)" % (lock.require.text, broken, key))
            lines.append((True, "; ".join(bits + held(key))))
        set_up: List[str] = []   # the settings it sets once (its setup's), on one line of their own
        for key, change in (forecast.settings(every=whole_path) if forecast is not None else {}).items():
            inst, spec = self.lab.resolve(key)
            frozen, freeze = self._plan_freezes(inst, spec, change.values, drive_values)
            draft = self._draft(inst)
            if not draft and not frozen:   # a setting on a reviewed card only configures: it never asks, unless it
                # freezes a drive. One the run sweeps is what it does all the same: shown (a CW ODMR card left out
                # mw.frequency 2.80 → 2.94 GHz, Erik 2026-12-23); one it sets once is listed, with its value (a Ramsey
                # card left out the detuning's mw.frequency 2.8658 GHz, Erik, F122)
                if len({str(v) for v in change.values}) > 1:
                    lines.append((False, "; ".join(shown(inst, spec, change.start, change.values))))
                elif change.values:
                    set_up.append("%s %s" % (key, spec.show(change.values[-1])))
                continue
            standing = self._standing.get(key)
            if standing is not None and all(standing.covers(v) for v in change.values):
                continue
            # on a draft card each setting asks (nobody has checked which are drives): this one approval covers them
            grants[key] = Allowed.of(spec, change.values)
            lines.append((True, "; ".join(shown(inst, spec, change.start, change.values) + ([freeze] if freeze else [])
                                          + (["Kelvin isn't sure about %s: %s" % (inst.name, self.unsure(inst))]
                                             if draft else []))))
        if set_up:
            lines.append((False, SETTINGS_SET + ", ".join(set_up)))
        for key, change in (forecast.drives() if forecast is not None else {}).items():
            if key not in drive_values:   # a drive in a part of the run these values don't list: shown all the same
                inst, spec = self.lab.resolve(key)
                lines.append((False, "; ".join(shown(inst, spec, change.start, change.values))))
        stops: List[str] = []   # what its foresight says ends it early: said first, before what is approved
        if forecast is not None:   # what its set points set off: another drive's guard, a lab watch
            on = [k for k, vs in drive_values.items() if any(self.lab.resolve(k)[1].distance(v) > 0 for v in vs)]
            points = getattr(forecast, "points", {})   # where a watch stops a sweep, in its points
            users = getattr(forecast, "users", None)
            for key, values in drive_values.items():
                # a scoped watch by the instruments of the plan that sets it (plan.requires) and those it drives, as
                # its run's check goes
                for t in self.trips(key, values, on, "the run", points.get(key), driven=driven,
                                    plan_uses=(users(key) if users is not None else None) or list(drive_values),
                                    run=during)[0]:
                    if " fails while " in t or t.endswith("stops the run") or " stops the run" in t:
                        stops.append("Foreseen to stop early: %s: %s" % (key, t))
                    else:
                        lines.append((False, "%s: %s" % (key, t)))
            forecast.stops = stops
        # what ends it early first (Erik, Q087: a card predicted the laser watch's stop as its 8th of 12 lines), then
        # what the person approves (a phone's notice shows the first line), then what else the run changes
        items = stops + [text for asks, text in lines if asks] + [text for asks, text in lines if not asks]
        if forecast is not None:
            forecast.asked = [text for asks, text in lines if asks]
        return items if asking or any(asks for asks, _ in lines) else [], grants, fold_refusals(problems)

    # ------------------------------------------------------------------ internals

    def _set(self, instr: str, param: str, value: Any, wait: bool, by: str, record_undo: bool = True,
             gen: Optional[int] = None, undo: str = "") -> Result:
        """gen: the stop generation a plan or queue item started at; a stop since then ends this change's waits and
        refuses a move away from safe (by default, only a stop during the change itself counts). record_undo: the
        change goes on its chat's undo list when the agent makes it directly (undoable). undo: this change undoes an
        earlier one, in words: its card says so, and auto mode leaves it to a person."""
        key = "%s.%s" % (instr, param)
        try:
            inst = self.lab.instrument(instr)
            spec = inst.spec(param)
        except KeyError as e:
            return self._done(Result(False, "refused", key, message="refused: %s" % e.args[0]), "set", by)
        if spec.set_cmd is None:
            return self._done(Result(False, "refused", key, message="refused: %s is read-only" % key), "set", by)
        try:
            target = spec.coerce(value)
        except ValueError as e:
            return self._done(Result(False, "refused", key, message="refused: %s" % e), "set", by)
        if isinstance(target, str) and (_CONTROL.search(target) or re.search(r"[\r\n]", target)):
            # a text value with a line break in it: the instrument takes what follows as a command of its own
            return self._done(Result(False, "refused", key, message="refused: %s's value %r holds a line break or a "
                                     "control character, so what follows would go as a command of its own"
                                     % (key, target)), "set", by)
        problem = self._limit_problem(inst, spec, target)
        if problem:
            return self._done(Result(False, "refused", key, value=target, message="refused: " + problem), "set", by)
        try:
            problem = self._breaks_interlock(inst, spec, target)
            if problem:
                return self._done(Result(False, "refused", key, value=target, message="refused: " + problem), "set", by)
            current = self._current(inst, spec)
            if not _same(spec, current, target):
                problem = self._held_still(inst, key)
                if problem:
                    return self._done(Result(False, "refused", key, value=target, message="refused: " + problem),
                                      "set", by)
            owner = inst.card.range_owner(spec.name)
            if owner is not None and not _same(spec, current, target):
                problem = self._range_problem(inst, owner, spec, target)
                if problem:
                    return self._done(Result(False, "refused", key, value=target, message="refused: " + problem),
                                      "set", by)
            stuck = None if _same(spec, current, target) else self._no_rate(inst, spec)
            if stuck and (not spec.is_drive or current is not None and _toward_safe(spec, current, target)):
                return self._done(Result(False, "refused", key, value=target, message="refused: " + stuck), "set", by)
            # a ramp rate so low that the drive it paces couldn't get back to safe: a person approves it, though it
            # goes toward the rate's safe value (a magnet's rate set to 0 unasked kept its field up past an interlock)
            freezing = "" if _same(spec, current, target) else self._freezes(inst, spec, target)
            if freezing:
                res = self._freeze(inst, spec, current, target, freezing, wait, gen, undo)
            elif not spec.is_drive:
                how = None
                if inst.card.status == "draft" and not inst.simulated and not _same(spec, current, target):
                    # nobody has checked this card's measure/drive tags yet: a "setting" might reach the sample. The
                    # plan or queue a person approved covers the settings its card showed (plan_approval)
                    how = self._covered(inst, spec, target, envelope=False)
                    if how is None:
                        request = ApprovalRequest("Change a setting on %s?" % inst.name, [
                            "%s: %s → %s. Its card is a draft no one has reviewed yet, so Kelvin can't be sure this "
                            "only configures the instrument" % (key, spec.show(current), spec.show(target))])
                        if not self.ask(request):
                            note = " (%s)" % request.note if request.note else ""
                            return self._done(Result(False, "declined", key, value=target, message=(
                                "declined: %s stays %s%s" % (key, spec.show(current), note))), "set", by)
                res = self._move(inst, spec, current, target, away=False, wait=wait, how=how, gen=gen)
            elif current is None and spec.distance(target) == 0:   # unknown, to its safe value: always allowed
                res = self._move(inst, spec, current, target, away=False, wait=wait, how="to safe", gen=gen)
            elif current is None and spec.ramp == "gate" and spec.numeric:
                return self._done(Result(False, "refused", key, value=target, message=(
                    "refused: Kelvin can't read %s back and hasn't set it since connecting, so it can't ramp from "
                    "where it is; set it to its safe value (%s) first" % (key, spec.show(spec.safe)))), "set", by)
            elif _same(spec, current, target):
                res = Result(True, "no-change", key, value=target, message="%s already %s" % (key, spec.show(target)))
                if spec.ramp == "instrument" and spec.readback and spec.numeric and self._asked is None:
                    # a direct change: at its target only once its reading is, "magnet.B already 0 T" with
                    # magnet.B_actual at 2.483 T (Sam, W036); a run's step waits for its reading as it goes on
                    where = self.place(inst, spec)
                    shown = where.words()
                    if shown != spec.show(where.set):
                        stuck = self._no_rate(inst, spec)
                        res.message = "%s already set to %s, but not there yet (%s now)%s" % (
                            key, spec.show(target), shown.split(", ", 1)[-1],
                            ": " + stuck if stuck else "; it is on its way there")
            elif current is not None and self._hands_ramp(inst, spec) and (
                    _toward_safe(spec, current, target) or spec.numeric and _number(target) and _number(current) and
                    target > current and self._speeds_to_safe(inst, spec)):
                # under Hands on the sample a field or a temperature moves only on a person's yes, toward safe too: a
                # field ramped down beside hands in the insert induces voltages in the leads, and Hands on's own reply
                # says they stay as they are (Sam, F191, Y056, Q138). No approval of the work, auto mode or the
                # envelope stands in for it
                request = ApprovalRequest("Move %s while hands are on the sample?" % key, self._why_first() + [
                    self._describe_move(inst, spec, current, target), self._hands_ramp(inst, spec)])
                if not self.ask(request):
                    note = " (%s)" % request.note if request.note else ""
                    return self._done(Result(False, "declined", key, value=current, message="declined: %s stays %s%s"
                                             % (key, spec.show(current), note)), "set", by)
                res = self._move(inst, spec, current, target, away=False, wait=wait, gen=gen,
                                 how="toward safe, approved under Hands on the sample")
            elif current is not None and spec.numeric and _number(target) and _number(current) and \
                    target > current and self._speeds_to_safe(inst, spec):
                # a faster rate for a field already set to safe, on its way there, only brings it there sooner: as a
                # move toward safe, no card (Tomás, Q052); its result says what it paces
                res = self._move(inst, spec, current, target, away=False, wait=wait, gen=gen,
                                 how="toward safe: %s" % self._paces_words(inst, spec, current, target))
            elif current is not None and _toward_safe(spec, current, target):
                how = "toward safe"
                if self._draft(inst) and self._covered(inst, spec, target, envelope=False) is None:
                    # nobody has checked this card's safe value against the instrument: "toward safe" is a guess too
                    request = ApprovalRequest("Approve drive change on %s?" % inst.name, [
                        self._describe_move(inst, spec, current, target),
                        "Kelvin isn't sure about %s: %s, so even a change toward its safe value (%s) asks" % (
                            inst.name, self.unsure(inst), spec.show(spec.safe))])
                    if not self.ask(request):
                        note = " (%s)" % request.note if request.note else ""
                        return self._done(Result(False, "declined", key, value=current, message="declined: %s stays %s%s"
                                                 % (key, spec.show(current), note)), "set", by)
                    how = "toward safe, approved"
                res = self._move(inst, spec, current, target, away=False, wait=wait, how=how, gen=gen)
                if res.ok and self._asked is None:   # a direct change: what it sets off (a run's card said it)
                    res.message += "".join("; " + t for t in self.trips(key, [target])[0])
            else:
                if gen is not None and self._stop_gen != gen:   # stopped since the plan began: nothing goes up
                    return self._done(Result(False, "stopped", key, value=current, message="%s stays %s (%s)"
                                             % (key, spec.show(current), self.stop_words())), "set", by)
                direct = self._asked is None   # not a step of a run, whose card showed all this (and a step reads less)
                problem = self._away_problem(inst, spec) or (self._guard_past(inst, spec, target=target) if direct
                                                             else None) or \
                    self._fixed_range_problem(inst, spec, target) or stuck
                if problem:
                    return self._done(Result(False, "refused", key, value=target, message="refused: " + problem), "set", by)
                unsure = self.unsure(inst)
                # after a person's Stop (work_since) neither the envelope, auto mode nor a queue's approval stands in
                # for their yes: a stopped plan's on_abort once switched an output on and set 3 V, auto-approved, right
                # after the Stop, and a queued one ramped a gate to 8 V "(queue approval)"
                stopped = self.stopped_since_work()
                how = None if stopped else self._covered(inst, spec, target, envelope=not unsure)
                if direct or how is None:   # what it does beyond its move: said on its card and with its result
                    dark, applies, tripped, acts, again = self._sets_off(inst, spec, target, wait,
                                                                         "this change" if wait else "")
                else:   # a run's step its card covers: what it applies sets off, said with the result
                    dark, acts, again = "", False, []
                    applies, tripped = self._applies(inst, spec, target)
                again = again if how is None else []
                if how is None:   # the move (and whether it reaches the sample), what it sets off, what it undoes
                    opened = self.alarm_open(inst, spec)
                    ok, why = self._auto_decision(inst, spec, target, unsure=unsure, stopped=stopped, undo=undo,
                                                  acts=acts, again=again, opened=opened)
                    title, first = self._asking(inst, undo, by, key, spec)
                    # its interlock, read now: a card once said nothing of
                    # T_sample < 10 with the sample at 9.99 K, and the change was refused once it was answered. What a
                    # switch lets reach the sample, with its guards; a drive the lab holds on a stop (Sam, F142, F339)
                    request = ApprovalRequest(title, first + self._change_lines(
                        inst, spec, current, target, (dark, applies, tripped, acts, again), opened,
                        self._outside_envelope(inst, spec, key, unsure or stopped or opened, asks=not ok,
                                               target=target)) + ([undo] if undo else []))
                    pulses.illustrate(request, inst, {spec.name: target})   # a generator's timing, if it starts one
                    if unsure:
                        request.items.append("Kelvin isn't sure about %s: %s" % (inst.name, unsure))
                    if ok:
                        self.auto_approve(request, [why])
                        how = "auto-approved"
                    elif self.auto and not stopped:
                        request.items.append("Auto mode does not cover this: " + why)
                if how is None:
                    if not self.ask(request):
                        msg = "declined: %s stays %s" % (key, spec.show(current))
                        if request.note:
                            msg += " (%s)" % request.note
                        return self._done(Result(False, "declined", key, value=current, message=msg), "set", by)
                    how = "approved"
                    late = self._changed_while_asked(inst, spec, key, current, target)
                    if late:
                        return self._done(Result(False, late[0], key, value=target, message=late[1]), "set", by)
                res = self._move(inst, spec, current, target, away=True, wait=wait, how=how, gen=gen)
                if res.ok and spec.enables:
                    res = self._reapply(inst, spec, res, wait, by, gen)
                if res.ok:   # said with the result too, so the model doesn't take a dark level for one applied
                    res.message += "".join("; " + t for t in ([dark] if dark else []) + tripped)
        except Exception as e:
            res = Result(False, "error", key, message="%s: instrument error: %s" % (key, e))
            current = None
        # a direct change only: while a plan, a queue item or a script runs (_asked), its steps are its own, not undone
        undoable = res.ok and record_undo and res.action != "no-change" and current is not None and \
            self._asked is None
        if undoable and getattr(self._acting, "by", None) is None:
            stack = self._undo.setdefault(getattr(self._undoing, "owner", None), [])
            stack.append((instr, param, current, target, time.strftime("%H:%M:%S")))
            del stack[:-UNDO_DEPTH]
        if res.ok and spec.is_drive and self._asked is not None:
            self._asked[key] = target
        return self._done(res, "set", by)

    def applied_levels(self, inst: Instrument, spec: ParamSpec, unknown_on: bool = False
                       ) -> Tuple[List[Tuple[str, ParamSpec, Any]], Optional[ParamSpec], Any]:
        """What a switch going on applies to the sample, as the gate will apply it: the levels it enables (parked at
        safe first, unless the running plan set them: then at its level, put back), those that name it (a heater's
        range applies its set point, where it is now), and for a shutter, what passes through it while its switch is
        on (unknown_on: a switch that can't be read counts as on). ([(key, its spec, its level: None when it can't be
        read)] away from safe, the shutter's switch or None, that switch's state). One answer for the card, auto mode
        and the envelope: a card said "it applies smu.V at 0 V first" and, a line later, that auto mode didn't cover it
        as "switching smu.output on applies smu.V 10 V" (Sam, 2026-12-23)."""
        deps, via, state = self._applied_by(inst, spec), None, None
        switch, now = self._passed(inst, spec)   # a shutter's card once didn't say that 20 mW would reach the sample
        if switch is not None and (switch.distance(now) > 0 if now is not None else unknown_on):
            deps, via, state = [d for d in self._applied_by(inst, switch) if d.name != spec.name], switch, now
        asked = self._asked or {}
        out: List[Tuple[str, ParamSpec, Any]] = []
        for dep in deps:
            key = "%s.%s" % (inst.name, dep.name)
            if dep.name in spec.enables and key not in asked:
                continue   # parked at its safe value first (_move), as the card's own line says (forecast.applies)
            try:
                level = asked[key] if dep.name in spec.enables else self._current(inst, dep)
            except Exception:
                level = None
            if level is not None and dep.distance(level) == 0:
                continue
            out.append((key, dep, level))
        return out, via, state

    def _applies(self, inst: Instrument, spec: ParamSpec, target: Any) -> Tuple[str, List[str]]:
        """What a switch going on applies to the sample (applied_levels), in words, and what those levels set off (a
        watch, a guard); ("", []) when nothing. Its card once said only "off → low"."""
        if spec.distance(target) == 0:
            return "", []
        bits: List[str] = []
        trips: List[str] = []
        levels, via, state = self.applied_levels(inst, spec)
        for key, dep, level in levels:
            if level is None:
                continue
            bits.append("%s %s" % (key, dep.show(level)))
            try:
                trips += self.trips(key, [level])[0]
            except Exception:
                pass
        if via is not None:
            return ("%s.%s is %s, so %s reach%s the sample" % (inst.name, via.name, via.show(state), ", ".join(bits),
                                                              "es" if len(bits) == 1 else "") if bits else ""), trips
        return ("it applies %s" % ", ".join(bits) if bits else ""), trips

    def _passed(self, inst: Instrument, spec: ParamSpec) -> Tuple[Optional[ParamSpec], Any]:
        """A shutter's switch (its applies_when, for a switch that applies nothing itself), whose levels pass through
        the shutter as it opens, and that switch's state now (None: it can't be read). (None, None) otherwise."""
        if spec.type not in ("bool", "enum") or not spec.applies_when or self._applied_by(inst, spec):
            return None, None
        switch = inst.card.params.get(spec.applies_when)
        if switch is None:
            return None, None
        try:
            return switch, self._current(inst, switch)
        except Exception:
            return switch, None

    def _changed_while_asked(self, inst: Instrument, spec: ParamSpec, key: str, current: Any,
                             target: Any) -> Optional[Tuple[str, str]]:
        """After a person's yes, what may have changed while the card waited: the drive itself (a watch or an
        interlock brought it to safe, and a yes then made it jump from there in one write, undoing them while their
        alarm was still up), its limits (a device mounted, protected to less), its interlocks, hands on the sample.
        (action, why) when the change no longer goes; None: it goes as approved."""
        now = self._current(inst, spec)
        # unknown then and unknown now (no read-back, not set since connecting): nothing says it moved; a value
        # Kelvin set meanwhile is known, and compared
        if not (now is None and current is None) and not _same(spec, now, current):
            return "declined", ("declined: %s changed while its card waited (%s then, %s now), so the yes was for "
                                "another move; ask again" % (key, spec.show(current), spec.show(now)))
        problem = (self._limit_problem(inst, spec, target) or self._breaks_interlock(inst, spec, target)
                   or self._held_still(inst, key) or self._away_problem(inst, spec)
                   or self._fixed_range_problem(inst, spec, target))
        return ("refused", "refused (since its card was answered): " + problem) if problem else None

    def _reapply(self, inst: Instrument, spec: ParamSpec, res: Result, wait: bool, by: str,
                 gen: Optional[int] = None) -> Result:
        """An enable has just switched on, its levels parked at safe first (_move). Put back each level the running
        plan or queue item set, through every check again (limits, interlocks, its approval): a plan that sets the
        level before the switch would otherwise measure at safe while its approval shows the level."""
        for dep_name in spec.enables:
            dep = inst.spec(dep_name)
            level = (self._asked or {}).get("%s.%s" % (inst.name, dep_name))
            if level is None or dep.distance(level) == 0:
                continue
            r = self._set(inst.name, dep_name, level, wait, by, record_undo=False, gen=gen)
            if not r.ok:
                return Result(False, r.action, res.target, value=res.value, before=res.before,
                              message="%s; but %s could not be put back: %s" % (res.message, dep_name, r.message))
            res.message += "; %s put back to %s" % (dep_name, dep.show(level))
        return res

    def _done(self, res: Result, method: str, by: Optional[str] = None, **extra: Any) -> Result:
        message = res.message
        raw = getattr(self._raw_said, "said", None)   # a setting read from a raw command: the record keeps that too
        if raw is not None and method == "set" and res.target == raw[0] and "command" not in extra:
            message, extra = "raw %r → %s" % (raw[1], message), dict(extra, command=raw[1])
        self.log.write("command", by=by or self._who(), method=method, target=res.target, action=res.action,
                       ok=res.ok, value=res.value if not isinstance(res.value, list) else "trace(%d)" % len(res.value),
                       before=res.before, message=message, **self._logged(extra))
        return res

    def _current(self, inst: Instrument, spec: ParamSpec) -> Any:
        """The value now; None when unknown: no read-back and not set since Kelvin connected (Kelvin leaves an
        instrument as it finds it, so a drive is never assumed to be at its card's default). While a card for a chain,
        a sequence or an on_abort is built (as_left), the value the earlier steps leave: an output switched on by step
        1 lets step 2's level reach the sample (Sam, W046)."""
        left = getattr(self._left, "state", None)
        if left and "%s.%s" % (inst.name, spec.name) in left:
            return left["%s.%s" % (inst.name, spec.name)]
        if spec.get_cmd is None and spec.name not in inst._last and (spec.is_drive or spec.default is None):
            return None
        return inst.read(spec.name)

    def lagging_reading(self, inst: Instrument, spec: ParamSpec, setting: Any) -> Optional[float]:
        """The reading of a set point the instrument moves to by itself, read now, when it isn't on that set point
        (a field set to 0 T still at 380 mT); None when it is, or can't be told. Read only where the last reading
        Kelvin has differs from the set point by more than its tolerance: a card asks nothing again of an instrument
        at rest."""
        if not follows_reading(spec) or not _number(setting):
            return None
        last = inst._last.get(spec.readback)
        if _number(last) and abs(last - setting) <= max(spec.tol, 1e-12):
            return None
        try:
            there = inst.read(spec.readback)
        except Exception:
            return None
        return there if _number(there) and abs(there - setting) > max(spec.tol, 1e-12) else None

    def place(self, inst: Instrument, spec: ParamSpec) -> Place:
        """Where a drive is now, set point and reading (Place): every decision whether it is at safe goes by it."""
        return drive_place(self, inst, spec)

    def drive_standing(self, inst: Instrument, spec: ParamSpec, where: Optional[Place] = None) -> Optional[Standing]:
        """A drive's standing as read now (standing_in, as every view of the lab says it), for an account people read
        of what is left away from safe (a script's end, a stop's, the card after a restart, the idle notices): its set
        point and its reading (where: its place as just read), then, for one away by them, the switch that applies it
        and its rate. A lab script's end said "left away from safe: magnet.rate 500 mT/min, smu.V 500 mV" while
        lab_status said nothing was (review of 0.3.63). A reading or a switch that can't be read now is not read;
        reading the set point raises."""
        where = where if where is not None else self.place(inst, spec)

        def read(name: str, how: Callable[[], Any]) -> Any:
            try:
                return how()
            except Exception as e:   # not read now: standing_in takes it as not known, never as off or at safe
                return "ERROR: %s" % (str(e).splitlines()[0][:100] if str(e) else type(e).__name__)
        values: Dict[str, Any] = {} if where.set is None else {spec.name: where.set}
        if spec.readback and spec.readback in inst.card.params:
            values[spec.readback] = ("ERROR: " + where.unread if where.unread else where.reading if where.follows
                                     else read(spec.readback, lambda: inst.read(spec.readback)))   # a cryostat's 0 K
        stands = standing_in(inst.name, inst.card, spec, values)
        if stands is None or stands.state != AWAY:   # its switch and rate tell only one away by its place
            return stands
        switch = switch_of(inst.card, spec)
        if switch is not None:
            values[switch.name] = read(switch.name, lambda: self._current(inst, switch))
        if spec.readback and spec.rate_param:
            values[spec.rate_param] = read(spec.rate_param, lambda: inst.read(spec.rate_param))
        return standing_in(inst.name, inst.card, spec, values)

    def stands_away(self, inst: Instrument, spec: ParamSpec, where: Optional[Place] = None) -> bool:
        """Whether a drive is said as left away from safe in an account people read (drive_standing, Standing.told).
        One whose standing can't be had is: an account never drops a drive for want of its switch."""
        try:
            stands = self.drive_standing(inst, spec, where)
        except Exception:
            return True
        return stands is None or stands.told

    def _place_of(self, key: str) -> Optional[Place]:
        """A drive's place by its key; None when it can't be had (not in the lab, switched off, not answering), which
        every caller takes as not known to be at safe."""
        try:
            inst, spec = self.lab.resolve(key)
            return self.place(inst, spec) if inst.enabled else None
        except Exception:
            return None

    def _limit_problem(self, inst: Instrument, spec: ParamSpec, target: Any) -> Optional[str]:
        if not spec.numeric:
            return None
        lim = inst.limits(spec.name)
        if lim is None or lim[0] <= target <= lim[1]:
            return None
        src = inst.limits_source(spec.name)
        where = inst.limits_where(spec.name)
        dev = inst.device_limits.get(spec.name)
        if src.startswith("device") and dev is not None:   # the edge it passed: a device's protection capped
            # smu.compliance_I at 10 nA, and 0.1 nA was refused as the protection's, the 1 nA floor being the lab
            # config's (Ravi, W067)
            low = target < lim[0]
            base = inst.config.limits.get(spec.name) or spec.limits
            if base is not None and (base[0] if low else base[1]) == (lim[0] if low else lim[1]):
                src = "lab" if spec.name in inst.config.limits else "vendor"
                where = {"vendor": "its card's", "lab": "the lab config's"}[src]
                lim = tuple(base)
        if src == "vendor":
            why = "the instrument's own range, from its card %s; the lab config sets none tighter" % inst.card.id
        else:   # who widens them, or changes the device's protection, named: "a person" sent an operator to Limits…,
            # which needs the owner's PIN (Kenji), and a device's limit named nobody (Mei, F038, F049)
            try:
                why = self.widen_said() if src == "lab" else \
                    "the protection a person set for the mounted device; %s" % self.protect_said()
            except Exception:   # a refusal is never lost to its wording
                why = "a person changes them with Limits… in Lab → Set up…" if src == "lab" else \
                    "the protection a person set for the mounted device"
        # to the figures that tell it from the limit it passed, the limits with every digit: "300 mm is outside [0,
        # 300] mm" for 300.0007 mm, or against 299.995 mm, read as false (Kenji, W035); a setting's every digit
        shown, limits = outside(target, lim, spec.unit, None if spec.set_cmd is not None else 4)
        return "%s.%s %s is outside %s limits %s (%s)" % (inst.name, spec.name, shown, where, limits, why)

    def _range_problem(self, inst: Instrument, owner: ParamSpec, spec: ParamSpec, target: Any) -> Optional[str]:
        """A source's range (or its autorange) changes only while the source's level is at safe: a range change
        with a level applied can glitch the output. While a device's protection holds the range, autorange stays off."""
        level = self._current(inst, owner)
        if level is None or owner.distance(level) > 0:
            return ("%s.%s changes only while %s.%s is at %s (now %s): changing a source's range with a level "
                    "applied can glitch the output" % (inst.name, spec.name, inst.name, owner.name,
                                                       owner.show(owner.safe), owner.show(level)))
        if spec.name == owner.autorange_param and target and owner.name in inst.device_limits:
            return ("%s keeps %s's range fixed while it is mounted (sample protection), so autorange stays off"
                    % ("device " + inst.device_name if inst.device_name else "the mounted device", inst.name))
        return None

    def fixed_range(self, inst: Instrument, spec: ParamSpec) -> Optional[float]:
        """A source's present range while it is fixed (its autorange off, or it has none), which its level can't pass;
        None while it ranges itself, or for a drive with no range on its card."""
        if not spec.range_param or not spec.numeric:
            return None
        if spec.autorange_param:
            auto = inst.read(spec.autorange_param)
            if auto is None or auto:
                return None
        rng = inst.read(spec.range_param)
        return float(rng) if isinstance(rng, (int, float)) and not isinstance(rng, bool) and rng > 0 else None

    def _fixed_range_problem(self, inst: Instrument, spec: ParamSpec, target: Any,
                             rng: Optional[float] = None) -> Optional[str]:
        """A level beyond the source's fixed range: the instrument would clip or refuse it partway through a sweep
        (a 2400 held on its 21 V range under a ±60 V limit stopped at -21 V). rng: the range to check against."""
        if not isinstance(target, (int, float)):
            return None
        if rng is None:
            try:
                rng = self.fixed_range(inst, spec)
            except Exception:   # its range can't be read now: the change's own checks say what the instrument does
                return None
        if rng is None or abs(target) <= rng * (1 + 1e-9):
            return None
        bigger = next((r for r in spec.range_steps if r >= abs(target) * (1 - 1e-9)), None)
        return "%s.%s %s is beyond its fixed range (%s)%s" % (
            inst.name, spec.name, spec.show(target), spec.show(rng),
            ": set %s.%s to %s first, while %s.%s is at %s" % (inst.name, spec.range_param, spec.show(bigger),
                                                                inst.name, spec.name, spec.show(spec.safe))
            if bigger is not None else "")

    def _hands_problem(self, what: str) -> Optional[str]:
        """While a person has their hands on the sample, nothing moves away from safe; nor while the mounted device's
        protection names what the lab no longer has (renamed, or taken out and added again: its limits would hold
        on nothing)."""
        lost = getattr(self.lab, "protection_lost", None)
        if lost:
            return "%s: %s" % (what, lost)
        hands = getattr(self.lab, "hands_on", None)
        if not hands:
            return None
        # nothing moves away from safe: what reaches the sample is at safe, temperature and field stay as they are
        # ("every drive stays at safe" beside a 30 K set point: Sam, F343); who unlocks, named (unlock_said)
        return ("%s: %s, so nothing moves away from safe until %s" % (what, words.hands_held(hands), self._unlock()))

    def _unlock(self) -> str:
        try:
            return self.unlock_said()
        except Exception:   # a refusal is never lost to its wording
            return "a person unlocks it with Unlock… under the portal's top bar"

    def _hands_ramp(self, inst: Instrument, spec: ParamSpec) -> Optional[str]:
        """While a person has their hands on the sample, why a move of a field or a temperature (a set point the
        instrument ramps to by itself, or the rate that paces one) asks a person even toward safe; None otherwise.
        Hands on the sample leaves temperature and field as they are; a stop's, a trip's and Bring to safe's own moves
        toward safe go as ever (they are not a set)."""
        hands = getattr(self.lab, "hands_on", None)
        if not hands:
            return None
        paced = paces(inst.card, spec.name)
        drive = paced if paced is not None and paced.is_drive else spec
        if not (drive.ramp == "instrument" and drive.readback and drive.numeric):
            return None
        return ("%s: Hands on the sample leaves temperature and field as they are, so a person approves any move of "
                "%s.%s, toward safe too (a changing field induces voltages in the leads)" % (
                    words.hands_held(hands), inst.name, drive.name))

    def _held_still(self, inst: Instrument, what: str) -> Optional[str]:
        """While a person has their hands on the sample, nothing on an instrument that moves the sample or the optics
        around it (a motion stage, a positioner) moves either way: a stage that carries the sample or an objective
        could pinch or crash (protection.holds_position). Reading it, and its own stop, still work."""
        hands = getattr(self.lab, "hands_on", None)
        if not hands or not protection.holds_position(inst.card):
            return None
        return ("%s: %s, so nothing on %s moves until %s" % (what, words.hands_held(hands), inst.name, self._unlock()))

    def _no_rate(self, inst: Instrument, spec: ParamSpec, rate: Any = None) -> Optional[str]:
        """A set point the instrument moves to at its own rate can't move while that rate is zero: said now, not after
        a wait that gets nowhere (a stop once zeroed a magnet's rate, and the field couldn't come down). rate: its
        value as already read (lab_status's look, which asks nothing again); None: read now."""
        rspec = inst.card.params.get(spec.rate_param or "")
        if spec.ramp != "instrument" or rspec is None or rspec.set_cmd is None:   # one Kelvin can't set: the maker's
            return None
        if rate is None:
            try:
                rate = inst.read(spec.rate_param)
            except Exception:
                return None
        return rate_stuck(inst.name, inst.card, spec, rate)

    def _how_far(self, inst: Instrument, spec: ParamSpec) -> Optional[float]:
        """How far from safe a set point is: where it is set or where its reading is (a field ramping down), whichever
        is further. Neither known: as far as its limits let it go; None without limits either."""
        out = []
        for name in (spec.name, spec.readback):
            try:
                v = (self._current(inst, spec) if name == spec.name else inst.read(name)) if name else None
            except Exception:
                v = None
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out.append(abs(v - spec.safe))
        if out:
            return max(out)
        lim = inst.limits(spec.name)
        return max(abs(lim[0] - spec.safe), abs(lim[1] - spec.safe)) if lim else None

    def _freezes(self, inst: Instrument, spec: ParamSpec, target: Any, far: Optional[float] = None) -> str:
        """A ramp rate set so low that the drive it paces (a magnet's field) couldn't get back to safe: 0, or so slow
        that the way back would take longer than that drive's card allows for a move (its timeout). Such a change is
        never "toward safe", nor only a setting: a magnet's rate set to 0 that way, unasked, kept its field at 1.5 T
        through a failed interlock. far: how far from safe the drive gets (a plan's or queue's furthest value), else
        where it is now (_how_far); a drive at safe stays there, frozen or not. The words for its card, or ""."""
        paced = paces(inst.card, spec.name)
        if paced is None or not paced.is_drive or not paced.numeric or not isinstance(target, (int, float)) \
                or isinstance(target, bool):
            return ""
        if far is None:
            far = self._how_far(inst, paced)
        if far is not None and far <= max(paced.tol, 1e-12):
            return ""
        from .monitor import rate_per_s
        key = "%s.%s" % (inst.name, paced.name)
        per_s = rate_per_s(inst, paced, target)
        if per_s is None:
            return "at %s %s can't move, so a stop, an interlock or Bring to safe couldn't bring it back to safe" % (
                spec.show(target), key)
        if far is None or far / per_s <= paced.timeout:
            return ""
        return ("at %s %s would take %s to get back to safe (its card allows %s for a move), so a stop, an interlock "
                "or Bring to safe couldn't bring it back in time" % (spec.show(target), key, _dur(far / per_s),
                                                                     _dur(paced.timeout)))

    def _speeds_to_safe(self, inst: Instrument, spec: ParamSpec) -> bool:
        """A ramp rate whose drive is set to safe and on its way there (Place.lagging: a field coming down after Bring
        to safe): raising it only brings the drive to safe sooner."""
        paced = paces(inst.card, spec.name)
        if paced is None or not paced.is_drive or paced.ramp != "instrument":
            return False
        try:
            return self.place(inst, paced).lagging()
        except Exception:
            return False

    def _paces_words(self, inst: Instrument, spec: ParamSpec, current: Any, target: Any) -> str:
        """What a ramp rate paces now, for its card and result: "magnet.B is set to 0 T, its safe value, with
        magnet.B_actual at 2.48 T: at 0.5 T/min it gets there in ~5.0 min (at 0.1 T/min, ~25 min)"; or that nothing
        moves now. A rate card once said only "magnet.rate 0.1 T/min → 0.5 T/min" while the field ramped down from
        2.48 T, and "0 T/min → 0.5 T/min" without saying the field would start moving (Sam, F338, F341). "" for a
        setting that paces nothing."""
        from .monitor import rate_per_s
        paced = paces(inst.card, spec.name)
        if paced is None or not paced.readback or not _number(target):
            return ""
        key = "%s.%s" % (inst.name, paced.name)
        try:
            where = self.place(inst, paced)
            reading = inst.read(paced.readback)
        except Exception:
            return ""
        if not _number(reading) or not _number(where.set):
            return ""
        far = abs(where.set - reading)
        safe = ", its safe value," if paced.distance(where.set) == 0 else ""
        if far <= max(paced.tol, 1e-12):
            return "%s is at %s: nothing moves now; its next change moves at %s" % (key, paced.show(where.set),
                                                                                  spec.show(target))
        new, old = rate_per_s(inst, paced, target), rate_per_s(inst, paced, current) if _number(current) else None
        then = "at %s it %s there in ~%s" % (spec.show(target), "starts moving" if not old else "gets",
                                              _dur(far / new)) if new else "at %s it can't move" % spec.show(target)
        was = " (at %s, ~%s)" % (spec.show(current), _dur(far / old)) if old else \
            " (at %s it doesn't move)" % spec.show(current) if _number(current) else ""
        return "%s is set to %s%s with %s.%s at %s: %s%s" % (key, paced.show(where.set), safe, inst.name,
                                                            paced.readback, paced.show(reading), then, was)

    def _plan_freezes(self, inst: Instrument, spec: ParamSpec, values: List[Any],
                      drive_values: Dict[str, List[Any]]) -> Tuple[List[Any], str]:
        """A plan's or queue's values for a ramp rate that freeze the drive it paces where the run takes it (or where
        it is now, if further), and the words for the slowest (_freezes)."""
        paced = paces(inst.card, spec.name)
        if paced is None or not paced.is_drive or not paced.numeric:
            return [], ""
        far = self._how_far(inst, paced)
        for v in drive_values.get("%s.%s" % (inst.name, paced.name), []):
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                far = max(far or 0.0, abs(v - paced.safe))
        frozen = [v for v in values if self._freezes(inst, spec, v, far)]
        return frozen, self._freezes(inst, spec, min(frozen), far) if frozen else ""

    def _freeze(self, inst: Instrument, spec: ParamSpec, current: Any, target: Any, freezing: str, wait: bool,
                gen: Optional[int], undo: str) -> Result:
        """A ramp rate set so low that the drive it paces couldn't get back to safe (_freezes): a person approves it,
        whatever the rate's kind, though it goes toward the rate's safe value, and the result says it. A plan's or
        queue's approval that showed it covers it; auto mode and the project envelope never do."""
        key = "%s.%s" % (inst.name, spec.name)
        if gen is not None and self._stop_gen != gen:   # stopped since the plan began
            return Result(False, "stopped", key, value=current, message="%s stays %s (%s)" % (
                key, spec.show(current), self.stop_words()))
        paced = paces(inst.card, spec.name)
        pkey = "%s.%s" % (inst.name, paced.name) if paced is not None else ""
        for lock in self.lab.config.interlocks if paced is not None else []:
            if lock.drive != pkey:
                continue
            try:
                broken = interlock_problem(self.lab, lock)
                going = self.place(inst, paced).lagging()
            except Exception:
                broken, going = None, False
            if broken is not None and going:   # an interlock sent it to safe: nothing holds it up there (Sam, F193)
                return Result(False, "refused", key, value=target, message=(
                    "refused: %s's interlock needs %s, which fails now%s, and %s is on its way to safe; %s (Bring to "
                    "safe, or a rate that still moves it, goes ahead)" % (pkey, lock.require.text, broken, pkey,
                                                                           freezing)))
        # after a Stop since the work began, no plan's or queue's approval covers it (ask declines it, unshown)
        how = None if self.stopped_since_work() else self._covered(inst, spec, target, envelope=False)
        if how is None:
            title, why = self._asking(inst, undo)
            opened = self.alarm_open(inst)   # an alarm on what it paces (an interlock's), named on its card (Q139)
            request = ApprovalRequest(title, why + [
                "%s; %s" % (self._describe_move(inst, spec, current, target), freezing)] + ([opened] if opened else [])
                + ([undo] if undo else []))
            unsure = self.unsure(inst)
            if unsure:
                request.items.append("Kelvin isn't sure about %s: %s" % (inst.name, unsure))
            if self.auto:
                request.items.append("Auto mode does not cover this: a rate that keeps %s.%s from getting back to "
                                     "safe is a person's to approve" % (inst.name, paces(inst.card, spec.name).name))
            if not self.ask(request):
                note = " (%s)" % request.note if request.note else ""
                return Result(False, "declined", key, value=current, message="declined: %s stays %s%s" % (
                    key, spec.show(current), note))
            how = "approved"
        res = self._move(inst, spec, current, target, away=True, wait=wait, how=how, gen=gen)
        if res.ok:
            res.message += "; " + freezing
        return res

    def _away_problem(self, inst: Instrument, spec: ParamSpec, later: bool = False) -> Optional[str]:
        """Why this drive can't move away from safe now (hands on the sample, a guard or interlock that can't be
        watched or doesn't hold), or None. later: a queue's start, for a drive whose interlock an item before it works
        on: a condition that doesn't hold yet is left for the check when it moves (one whose instrument is off isn't)."""
        key = "%s.%s" % (inst.name, spec.name)
        hands = self._hands_problem(key)
        if hands:
            return hands
        for g in inst.guards(spec.name):   # nothing would watch it: a switched-off instrument is never read
            away = self.lab.away(g.instr)
            if away:
                return "%s: its guard %s is on %s, which is %s" % (key, g.key, g.instr, away)
        for lock in self.lab.config.interlocks:
            if lock.drive != key:
                continue
            away = self.lab.away(lock.require.key.split(".")[0])
            if away:
                return "interlock: %s needs %s, but %s is %s" % (key, lock.require.text,
                                                                  lock.require.key.split(".")[0], away)
            broken = interlock_problem(self.lab, lock)
            if broken and not (later and broken.startswith(" (now")):   # one that can't be read is never left
                return "interlock: %s needs %s%s" % (key, lock.require.text, broken)
        return None

    def _breaks_interlock(self, inst: Instrument, spec: ParamSpec, target: Any) -> Optional[str]:
        """Setting the condition of an interlock is checked against it too: a switch or a set point it names, and a
        set point that drives the reading it names (tc.setpoint drives tc.T_sample; labs write interlocks on the
        reading, and a 70 K set point with the field up once went ahead). Refused when the new value fails it while its
        drive is away from safe, unless the condition fails already and the change takes it no further (cooling while
        the monitor brings the field down). A reading that drifts out of it is the monitor's to catch
        (Monitor._check_interlocks). A switch going on is checked for the set points it applies, at their levels now
        (applied_by): a heater switched on with tc.setpoint left at 15 K heated the sample past "T_sample < 10" with
        the field up, its card silent. Not those the running plan sets itself (_planned): its check foresaw them."""
        key = "%s.%s" % (inst.name, spec.name)
        checks: List[Tuple[str, Any, Optional[ParamSpec]]] = [(k, target, None) for k in feeds_of(inst, spec)]
        deps = [d for d in applied_by(inst, spec) if "%s.%s" % (inst.name, d.name) not in self._planned]
        if deps and spec.distance(target) > 0:
            was = self._current(inst, spec)
            if was is None or spec.distance(was) == 0:   # switching on: each set point takes its reading there
                checks += [("%s.%s" % (inst.name, d.readback), self._current(inst, d), d) for d in deps]
        for lock in self.lab.config.interlocks:
            for reading, value, dep in checks:
                if lock.require.key != reading:
                    continue
                ok, _ = lock.require.check(lambda i, p: value)
                if ok:
                    continue
                # where its drive is, set point and reading (Place): a field set to 0 T still at 1.95 T is up, and a
                # warm-up there was once allowed, auto-approved, by the set point alone
                where = self._place_of(lock.drive)
                if where is not None and not where.away():
                    continue   # its drive is at safe: nothing the interlock protects
                if no_further(self.lab, lock, value):
                    continue
                now = where.words() if where is not None else "unknown"
                lags = where is not None and where.lagging() and where.known
                # a field held up by a rate of 0 is never on its way: waiting for it would be waiting for nothing
                stuck = self._no_rate(self.lab.resolve(lock.drive)[0], where.spec) if lags else None
                first = ("bring %s to safe first, which it can't come to now: %s" % (lock.drive, stuck) if stuck
                         else "wait until %s.%s is at %s (it is on its way there)" % (
                             lock.drive.split(".")[0], where.spec.readback, where.spec.show(where.spec.safe))
                         if lags else "bring %s to safe first" % lock.drive)
                if dep is not None:
                    return ("interlock: %s (now %s) needs %s; switching %s to %s would take %s to %s (%s.%s), which "
                            "breaks it, so %s, or set %s.%s where it holds" % (
                                lock.drive, now, lock.require.text, key, spec.show(target), reading,
                                dep.show(value) if value is not None else "a level Kelvin can't read", inst.name,
                                dep.name, first, inst.name, dep.name))
                via = "" if lock.require.key == key else " (it takes %s there)" % lock.require.key
                return ("interlock: %s (now %s) needs %s; setting %s to %s%s would break it, so %s"
                        % (lock.drive, now, lock.require.text, key, spec.show(target), via, first))
        return None

    def _covered(self, inst: Instrument, spec: ParamSpec, target: Any, envelope: bool = True) -> Optional[str]:
        """What already approves this change: a person's approval of the plan or queue, or (unless Kelvin isn't sure
        about the instrument) the project envelope."""
        key = "%s.%s" % (inst.name, spec.name)
        if self._chain_approved(("set", key, target), spec):
            return "approved on its chain's card"
        grant = self._grants.get(key)
        if grant is not None and grant.covers(target):
            return getattr(self, "_grant_said", "") or "plan approval"
        standing = self._standing.get(key)
        envelope = envelope and inst.trust == "envelope" and self.envelope is not None and \
            self._env_covers(key, target)
        if (standing is not None and standing.covers(target) or envelope) and spec.is_drive and \
                self.alarm_open(inst, spec):
            return None   # a drive nobody looked at for this change: not while its alarm waits for a person (alarm_open)
        if standing is not None and standing.covers(target):
            return "queue approval"
        if envelope and not self._applied_outside(inst, spec, target):
            # a bare "(envelope)" meant nothing to a beginner, nor did "project envelope" alone (Mei, F113)
            return ENVELOPE_SAID + self.envelope_by()
        return None

    def _applied_outside(self, inst: Instrument, spec: ParamSpec, target: Any) -> List[Tuple[str, ParamSpec, Any]]:
        """What a switch going on applies where it is now (not the levels it parks at safe first) that the project
        envelope doesn't cover: vna.rf went on "(envelope)" into vna.power -5 dBm, approved only while the RF was off,
        outside the envelope's -90 … -10 dBm. A shutter's, what passes through it while its switch is on (unknown counts
        as on): it opened "(inside the project envelope)" onto laser.power 20 mW. A level that can't be read counts as
        outside. (key, spec, level) each."""
        if self.envelope is None or spec.type not in ("bool", "enum") or spec.distance(target) == 0:
            return []
        return [(dkey, dep, level) for dkey, dep, level in self.applied_levels(inst, spec, unknown_on=True)[0]
                if level is None or not self._env_covers(dkey, level)]

    def _trainee(self) -> bool:
        try:
            return self.role_now() == "trainee"
        except Exception:   # unsure who acts: the envelope's trainee exclusion holds
            return True

    def _env_covers(self, key: str, value: Any) -> bool:
        """Does the project envelope let this value through without a card: its range, less the drives its owner
        left out for trainees while a trainee acts (not_for_trainees; Dr. Larsen)."""
        env = self.envelope
        return env is not None and env.covers(key, value) and not (key in env.not_for_trainees and self._trainee())

    def envelope_by(self) -> str:
        """Who set the project envelope and when, for every line that says a change went ahead inside it:
        ", set by Prof. Adeyemi on 24 Dec 2026". Alex, Mei and Dr. Larsen met an envelope nobody named."""
        env = self.envelope
        if env is None:
            return ""
        when = env.set_on
        try:
            import datetime
            when = datetime.date.fromisoformat(when[:10]).strftime("%d %b %Y").lstrip("0") if when else ""
        except ValueError:
            pass
        return (", set by %s" % env.set_by if env.set_by else ", who set it isn't recorded") + (
            " on %s" % when if when else "")

    def envelope_said(self, instruments: Optional[Iterable[str]] = None) -> str:
        """The active project envelope in one line, for lab_status, describe_instrument and a card that covers a run:
        what it lets go ahead with no card, who set it, and what it leaves out for trainees. "" with none (or none
        of instruments' drives in it)."""
        env = self.envelope
        if env is None:
            return ""
        names = set(instruments) if instruments is not None else None
        ranges = []
        for k, a in sorted(env.ranges.items()):
            name = k.split(".")[0]
            inst = self.lab.instruments.get(name)
            if inst is None or inst.trust != "envelope" or names is not None and name not in names:
                continue
            try:
                spec = inst.spec(k.split(".", 1)[1])
                ups = sorted(spec.show(v) for v in a.values or () if spec.distance(v) > 0)
                # a switch by where it may go: "vna.rf on", not "vna.rf off, on go ahead" (review of 0.3.64)
                ranges.append("%s %s" % (k, "/".join(ups) if ups and not spec.numeric else a.show(spec)))
            except Exception:
                ranges.append(k)
        if not ranges:
            return ""
        out = "project envelope %s%s: %s; these go ahead with no card" % (env.project, self.envelope_by(),
                                                                         ", ".join(ranges))
        if env.not_for_trainees:
            out += "; not for trainees: %s" % ", ".join(sorted(env.not_for_trainees))
        return out

    def _outside_envelope(self, inst: Instrument, spec: ParamSpec, key: str, not_it: Any,
                          asks: bool = True, target: Any = None) -> List[str]:
        """Why a change on an instrument the project envelope covers asks: it leaves the envelope (-20 dBm went ahead,
        and the card for -5 dBm didn't say why it asked), or a switch it covers would apply a level it doesn't. not_it:
        the envelope doesn't stand in now anyway (Kelvin isn't sure about the instrument, a Stop came), which its card
        says itself. asks: a person is asked; auto mode's yes leaves "so a person approves it" out (an auto-approved
        card once said it, beside its auto mode note)."""
        if not_it or inst.trust != "envelope" or self.envelope is None:
            return []
        then = ", so a person approves it" if asks else ""
        applied = self._applied_outside(inst, spec, target) if target is not None else []
        if applied and self._env_covers(key, target):
            return ["switching %s %s applies %s, outside the project envelope (%s, project %s)%s" % (
                key, spec.show(target), ", ".join("%s %s" % (k, d.show(v) if v is not None else "(can't be read)")
                                                  for k, d, v in applied),
                "; ".join("%s %s" % (k, self.envelope.ranges[k].show(d)) if k in self.envelope.ranges else
                          "%s not in it" % k for k, d, _ in applied), self.envelope.project, then)]
        allowed = self.envelope.ranges.get(key)
        if allowed is not None and key in self.envelope.not_for_trainees and self._trainee():
            return ["the project envelope (%s) leaves %s out for trainees%s" % (self.envelope.project, key, then)]
        if allowed is None:
            return ["the project envelope (%s) doesn't cover %s%s" % (self.envelope.project, key, then)]
        return ["outside the project envelope (%s %s, project %s)%s" % (
            key, allowed.show(spec), self.envelope.project, then)]

    def _interlock_text(self, key: str) -> List[str]:
        """The interlocks on a drive, with their condition as it reads now, for its card (a heating card once didn't
        say the field was up, nor that an interlock tied the two)."""
        out = []
        for lock in self.lab.config.interlocks:
            if lock.drive != key:
                continue
            try:
                actual = lock.require.check(self.lab.read)[1]
                now = shown_against(self.lab.resolve(lock.require.key)[1], actual, lock.require.value)
            except Exception:
                now = "?"
            out.append("interlock: needs %s (now %s)" % (lock.require.text, now))
        return out

    def _held_lines(self, key: str, values: List[Any], run: Optional[Dict[str, List[Any]]] = None) -> List[str]:
        """For a change that moves what another drive's interlock reads (a set point warming the sample, a heater's
        range applying one, a laser whose guard reads that temperature): each such drive away from safe now (its place:
        a field still ramping down counts), or in the run, with the condition as it reads now and how near its edge the
        change takes it. A card for 8 K → 9.5 K said nothing of the field held at -874 mT under "T_sample < 10" (Tomás,
        2026-12-23). The drive's own interlocks are _interlock_text's. run: each drive's values while the run measures
        (Forecast.during), so a plan's card is told against the plan's own state: a switch it leaves as it is moves
        nothing, one it switches on takes its reading to the plan's own set point, and a drive it raises is up (a queue
        card put "8 K from its edge" under a heater range it left at medium, and said nothing of the field it took to
        1 T: Wei, F300; Tomás, F057)."""
        try:
            inst, spec = self.lab.resolve(key)
        except KeyError:
            return []
        moves = {k: values for k in feeds_of(inst, spec)}   # what it takes where, by key
        try:
            now = self._current(inst, spec) if spec.type in ("bool", "enum") and run is not None else None
        except Exception:
            now = None
        stays = now is not None and all(_same(spec, now, v) for v in values)   # on, and left so: it moves nothing
        if spec.type in ("bool", "enum") and any(spec.distance(v) > 0 for v in values) and not stays:
            for dep in applied_by(inst, spec):   # a switch going on takes each reading to its set point
                dkey = "%s.%s" % (inst.name, dep.name)
                if run and dkey in run:
                    continue   # the run sets that set point: its own line says where it takes the reading (F057)
                try:
                    moves["%s.%s" % (inst.name, dep.readback)] = [self._current(inst, dep)]
                except Exception:
                    moves["%s.%s" % (inst.name, dep.readback)] = []
        warms = {g.key for g in inst.guards(spec.name)} if spec.is_drive and any(
            spec.distance(v) > 0 for v in values if v is not None) else set()
        out: List[str] = []
        for lock in self.lab.config.interlocks:
            if lock.drive == key or (lock.require.key not in moves and lock.require.key not in warms):
                continue
            where = self._place_of(lock.drive)
            raised = self._run_away(lock.drive, run)   # the run's own: up in it though at safe now (F300)
            if where is not None and not where.away() and not raised:
                continue   # at safe, and the run leaves it so: the interlock protects nothing
            try:
                rspec = self.lab.resolve(lock.require.key)[1]
                reads = shown_against(rspec, lock.require.check(self.lab.read)[1], lock.require.value)
            except Exception:
                rspec, reads = None, "?"
            later = bool(raised) and (where is None or not where.away())   # at safe now, up in the run
            if later:   # (the run's own values: "in the run" goes without saying after "goes to")
                line = "%s goes to %s, under its interlock %s (now %s)" % (
                    lock.drive, raised[:-len(" in the run")] if raised.endswith(" in the run") else raised,
                    lock.require.text, reads)
            else:
                line = "%s is %s, and its interlock needs %s (now %s)" % (
                    lock.drive, where.words() if where is not None else "where Kelvin can't read it",
                    lock.require.text, reads)
            nums = [v for v in moves.get(lock.require.key) or [] if _number(v)]
            edge = lock.require.value
            if nums and rspec is not None and _number(edge) and lock.require.op in ("<", "<=", ">", ">="):
                near = max(nums) if lock.require.op in ("<", "<=") else min(nums)
                past = near > edge if lock.require.op in ("<", "<=") else near < edge   # beyond it, not short of it
                line += "; this takes %s to %s, %s %s its edge" % (lock.require.key, rspec.show(near),
                                                                   rspec.show(abs(edge - near)),
                                                                   "past" if past else "from")
                slack = self._tracking(inst, spec) if spec.readback else 0.0
                if slack and abs(edge - near) <= slack:   # 9.995 K under a 10 K interlock: its reading may cross
                    line += ", within its reading's tracking of its set point (%s), so it may cross" % (
                        spec.show(slack))   # (Tomás, F351)
            elif lock.require.key in warms:
                line += "; %s can warm it (its guard reads %s)" % (key, lock.require.key)
            # one the run raises is checked as it moves (the run's own check, interlock_problems)
            out.append(line if later else line + ": should it fail, the monitor brings %s to safe" % lock.drive)
        return out

    def _sets_off(self, inst: Instrument, spec: ParamSpec, target: Any, wait: bool = False, stops: str = "",
                  on: Iterable[str] = ()) -> Tuple[str, str, List[str], bool, List[str]]:
        """What a change away from safe does beyond its move, whichever path asks for it (a single change, a raw
        chain's part, a stopped plan's on_abort card): (dark: its level won't reach the sample; applies: what a switch
        going on applies; tripped: what it and what it applies set off, a guard or a lab watch (trips); acts: one of
        those acts on something or stops the work; again: it goes back past where it tripped). on: drives away from
        safe in the work, as trips takes them."""
        key = "%s.%s" % (inst.name, spec.name)
        dark = self._dark(inst, spec, target, wait)
        tripped, acts = self.trips(key, [target], on, stops)
        applies, applied_trips = self._applies(inst, spec, target)
        tripped = tripped + [t for t in applied_trips if t not in tripped]
        return dark, applies, tripped, acts, self._past_trip(spec, key, [target])

    def _change_lines(self, inst: Instrument, spec: ParamSpec, current: Any, target: Any,
                      off: Tuple[str, str, List[str], bool, List[str]], opened: Optional[str] = None,
                      envelope: Iterable[str] = ()) -> List[str]:
        """A change's lines on any card that asks a person for it: its move (and whether it reaches the sample, what a
        switch applies), what a rate paces, a trip point it goes back past, the current an excitation drives, what a
        switch lets reach the sample with its guards, the lab's hold on a stop, its interlocks and those its reading
        feeds, an alarm nobody has said Got it to, why the envelope doesn't cover it, and what it sets off (off:
        _sets_off's). One list for every path: a raw chain's card and a stopped plan's on_abort card each built their
        own and dropped what the same change alone said (the shutter's light on the sample, the field's interlock, a
        guard and a watch a set point sets off: review of 0.3.63)."""
        key = "%s.%s" % (inst.name, spec.name)
        dark, applies, tripped, _, again = off
        dark = dark or self._reaches(inst, spec, current, target)
        move = "; ".join([self._describe_move(inst, spec, current, target)] + ([dark] if dark else [])
                         + ([applies] if applies and not spec.enables else []))   # an output's own line says it
        paced = self._paces_words(inst, spec, current, target)   # a rate: what it paces now (F338)
        return [move] + ([paced] if paced else []) + list(again) + self._excites(key, [target]) \
            + self._reach_lines(inst, spec, target) \
            + (["%s is held where it is on a stop (safe_actions), not ramped back to safe" % key]
               if self.lab.config.safe_actions.get(key) == "hold" else []) \
            + self._interlock_text(key) + self._held_lines(key, [target]) + ([opened] if opened else []) \
            + list(envelope) + list(tripped)

    def _tracking(self, inst: Instrument, spec: ParamSpec) -> float:
        """How far a set point's reading may sit from it once there: its card's tolerance (what its wait counts as
        there). A set point at a guard's or a watch's edge may read past it: a card put a 20 K guard's failure at the
        22 K step, the reading at 20 K being 20.08 K (Sam, W037). Nothing is asked of the instrument for it."""
        return float(spec.tol or 0.0) if spec.ramp == "instrument" and spec.readback else 0.0

    def _interlock_fix(self, key: str, noun: str = "plan") -> str:
        """What would let a drive's interlock hold, for a plan's refusal (it once said only "needs tc.T_sample < 10
        (now 12 K)", and the person cooled by hand: Tomás, F151; Haines, Q224): the set point that drives its
        reading, set in the plan's setup before the drive (checked as it moves), or the reading brought there first.
        "" when no interlock of the drive fails now. noun: "plan", or what has no setup ("the script": judged on the
        lab as it is when it starts, so the fix is the lab's state then; it was told to 'set tc.setpoint in the the
        script's setup', review of 0.3.63)."""
        out = []
        script = noun != "plan"
        for lock in self.lab.config.interlocks:
            if lock.drive != key or interlock_problem(self.lab, lock) is None:
                continue
            drivers = ["%s.%s" % (name, p.name) for name, inst in self.lab.instruments.items()
                       for p in inst.card.drives if "%s.%s" % (name, p.readback) == lock.require.key and p.readback]
            if drivers and script:
                out.append("set %s where %s holds and let %s get there before %s starts (it is judged on the lab as "
                           "it is then), or move %s in a plan whose setup sets %s first" % (
                               drivers[0], lock.require.text, lock.require.key, noun, key, drivers[0]))
            elif drivers:
                out.append("set %s in the plan's setup where %s holds, before %s (the setup waits for %s, and the "
                           "interlock is checked again as %s moves), or bring %s there first" % (
                               drivers[0], lock.require.text, key, lock.require.key, key, lock.require.key))
            elif script:
                out.append("bring %s where %s holds before %s starts" % (lock.require.key, lock.require.text, noun))
            else:
                out.append("bring %s where %s holds first, or give the plan preconditions that wait for it" % (
                    lock.require.key, lock.require.text))
        return (": " + "; ".join(out)) if out else ""

    def _reach_lines(self, inst: Instrument, spec: ParamSpec, target: Any, skip: Iterable[str] = (),
                     run: Optional[Dict[str, List[Any]]] = None) -> List[str]:
        """For a switch going on (an output, an emission, a shutter): the guards of the levels it lets reach the
        sample, those it parks at safe first too (they reach it as they move), and the interlocks a guarded level's
        reading feeds (_held_lines). The shutter's card, where the light reaches the sample, once said only that
        45 mW reaches it, with no guard and nothing of the field up (Sam, F142, Q132). skip: levels the card says
        itself (a plan's own lines)."""
        if not spec.is_drive or spec.type not in ("bool", "enum") or spec.distance(target) == 0:
            return []
        skip = set(skip)
        try:
            levels = self.applied_levels(inst, spec, unknown_on=True)[0]
        except Exception:
            levels = []
        reach: Dict[str, Tuple[ParamSpec, Any]] = {}
        for name in spec.enables:   # parked at safe as it goes on: their guards hold as they move
            if name in inst.card.params:
                reach["%s.%s" % (inst.name, name)] = (inst.spec(name), None)
        for dkey, dep, level in levels:
            reach[dkey] = (dep, level)
        out: List[str] = []
        for dkey, (dep, level) in reach.items():
            if dkey in skip:
                continue
            sets = None   # its current limit as last read or set: one far above the guard is said (Sam, Q139)
            if dep.current_limit and dep.current_limit in inst.card.params:
                got = inst.seen(dep.current_limit, 600.0)   # (nothing asked again: the card's own line read it)
                limit = got[0] if got is not None else inst._last.get(dep.current_limit)
                if _number(limit) and any(limit > g.max_abs for g in inst.guards(dep.name)):
                    sets = {"%s.%s" % (inst.name, dep.current_limit): [limit]}   # (one at it: the clip line, now)
            # its reading now only for a level that reaches the sample as the switch goes on (one parked at safe has
            # nothing on it yet, and its own card reads it as it moves)
            g = self._guard_text(inst, dep, now=level is not None, sets=sets)
            if g:
                out.append("%s: %s" % (dkey, g))
            if level is not None and dep.distance(level) > 0:
                out += [line for line in self._held_lines(dkey, [level], run) if line not in out]
        return out

    def trips(self, key: str, values: List[Any], on: Iterable[str] = (), stops: str = "",
              points: Optional[Tuple[str, List[Any], List[Any]]] = None,
              driven: Optional[Iterable[str]] = None,
              plan_uses: Optional[Iterable[str]] = None,
              run: Optional[Dict[str, List[Any]]] = None) -> Tuple[List[str], bool]:
        """What setting this drive (a set point) to these values sets off, for its card (a card for heating to 25 K
        once didn't say that the laser was on, nor that the laser's guard and the lab's watch sit at 20 K): another
        drive's guard on the reading it drives while that drive is away from safe (now, or in the run: on), and a lab
        watch on that reading whose range it leaves. stops: what such a watch stops, when it stops the running work
        ("the run"; "" when nothing waits on it). points: (the plan, what its setup sets the drive to, the values its
        one loop takes its points at), the first of values (Forecast.points): where a watch stops it, in points. The
        lines, and whether one acts on something that is on or stops the work (auto mode leaves that to a person).
        A set point within its reading's tracking of an edge (_tracking) may set it off already, said so, with the
        first value that surely does. A watch stops the work as runstops decides: in its scope (plan_uses: the keys
        the run uses, None: a change of its own; driven: the instruments the work drives, RunEngine.driven, else on's
        and this drive's), and not while its reading is past its edge already (its alarm is up as the work begins), as
        the run and its rehearsal check it (F011). run: each drive's values while the run measures (Forecast.during):
        a drive the run sets is said as it sets it, never where it stands before (Sam, W034: "fails while laser.power
        is 30 mW" of a plan whose setup set 20 mW)."""
        from .runstops import alarm_up, watch_stops
        try:
            inst, spec = self.lab.resolve(key)
        except KeyError:
            return [], False
        nums = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if not spec.numeric or not nums:
            return [], False
        feeds, on = feeds_of(inst, spec), set(on)
        lines: List[str] = []
        acts = False
        slack = self._tracking(inst, spec) if spec.readback else 0.0
        rname = "%s.%s" % (inst.name, spec.readback) if spec.readback else key

        def first(maybe: Callable[[float], bool], sure: Callable[[float], bool], note: str = "") -> Optional[str]:
            """Where in values it is first set off, in words: "at 20 K (point 9 …), where tc.T_sample reads within
            50 mK of the edge, or else at 22 K (point 10 …)"; None when no value does. note: said in the first
            place's parentheses (the watch's range is the lab config's)."""
            at_maybe = next((v for v in nums if maybe(v)), None)
            if at_maybe is None:
                return None
            at_sure = next((v for v in nums if sure(v)), None)

            def where(fires: Callable[[float], bool], note: str = "") -> str:
                said = self._watch_point(spec, values, points, fires) if len(nums) > 1 else ""
                said = (said + note) if note else said.rstrip("; ")
                return " (%s)" % said if said else ""
            if at_sure is not None and (nums.index(at_sure) <= nums.index(at_maybe) or not slack):
                return "at %s%s" % (spec.show(at_sure), where(sure, note))
            text = "at %s%s, where %s reads within %s of the edge" % (spec.show(at_maybe), where(maybe, note), rname,
                                                                      spec.show(slack))
            return text + (", or else at %s%s" % (spec.show(at_sure), where(sure)) if at_sure is not None else "")

        def up(dkey: str) -> Optional[str]:
            """How a drive is away from safe now (its place: a field set to 0 T still at 1 T is), "in the run" for one
            the run takes there, else None. One whose set point isn't known is not said to be up here: the interlock
            and the gate's checks take it as away."""
            during = self._run_away(dkey, run)
            if during is not None:   # the run sets it: as it sets it ("" : only to safe, so not up meanwhile)
                return during or None
            where = self._place_of(dkey)
            if where is not None and where.set is not None and where.away():
                return where.words()
            return "away from safe in the run" if dkey in on else None

        for name, other in self.lab.instruments.items():
            for dspec in other.card.drives:
                for g in other.guards(dspec.name):
                    if g.key not in feeds:
                        continue
                    # the first of its values that fails it, and where in the sweep: a card said "at 30 K" for a
                    # guard at 20 K that the sweep's 22.5 K, its 8th point, fails first
                    at = first(lambda v, m=g.max_abs: abs(v) > m - slack, lambda v, m=g.max_abs: abs(v) > m + slack)
                    if at is None:
                        continue
                    dkey = "%s.%s" % (name, dspec.name)
                    state = up(dkey)
                    if state is None:
                        continue
                    gspec = self.lab.resolve(g.key)[1]
                    line = "%s, %s's guard (|%s| ≤ %s) fails while %s is %s" % (
                        at, dkey, g.key, gspec.show(g.max_abs), dkey, state)
                    if line not in lines:
                        lines.append(line)
                        acts = True
        used = None if plan_uses is None else {str(k).split(".")[0] for k in plan_uses}
        # one scoped to the runs that drive its own instruments stops only those, by the same instruments the monitor
        # goes by on the run (RunEngine.driving)
        drives = set(driven) if driven is not None else {k.split(".")[0] for k in on} | {inst.name}
        for w in self.lab.config.watches:
            if w["read"] not in feeds:
                continue
            rspec = self.lab.resolve(w["read"])[1]
            # the first value of the run's that sets it off, and how many come before it: an R(T) card from 10 to
            # 300 K said the watch stopped the run "at 300 K", where it would stop after its first point
            note = "the watch's range is the lab config's" if len(nums) > 1 else ""
            if w.get("above") is not None and max(nums) >= w["above"] - slack:
                at = first(lambda v, a=w["above"]: v >= a - slack, lambda v, a=w["above"]: v > a + slack, note)
                edge = "above %s" % rspec.show(w["above"])
            elif w.get("below") is not None and min(nums) <= w["below"] + slack:
                at = first(lambda v, b=w["below"]: v <= b + slack, lambda v, b=w["below"]: v < b - slack, note)
                edge = "below %s" % rspec.show(w["below"])
            else:
                continue
            offs = []
            for instr, param, safe in w["then"]:
                dkey = "%s.%s" % (instr, param)
                if up(dkey) is not None:
                    offs.append("%s %s" % (dkey, self.lab.resolve(dkey)[1].show(safe)))
            try:   # as last read (the monitor's, the Lab panel's, a run's): a card asks no reading again for it, and
                # one not read lately is taken as in range, so the card says the watch stops it
                winst, wspec = self.lab.resolve(w["read"])
                got = winst.seen(wspec.name, 120.0)
                now = got[0] if got is not None else None
            except Exception:
                now = None
            stopping = []
            if stops and watch_stops(w, used, drives):
                if alarm_up(self, w, now):   # its alarm is up already: it stops no run until back in range (runstops)
                    stopping = ["doesn't stop %s: %s is %s now, past it already (its alarm is up), unless it comes "
                                "back in range first" % (stops, w["read"], rspec.show(now))]
                else:
                    stopping = ["stops " + stops]
            does = (["sets " + ", ".join(offs)] if offs else []) + stopping
            lines.append("%s, the lab watch on %s (%s) %s" % (at, w["read"], edge,
                                                              " and ".join(does) if does else "raises an alarm"))
            acts = acts or bool(offs) or any(s.startswith("stops ") for s in stopping)
        return lines, acts

    def _run_away(self, dkey: str, run: Optional[Dict[str, List[Any]]]) -> Optional[str]:
        """Where the run itself has a drive while it measures, in words for a card ("20 mW in the run"): the plan's
        own state, not the lab's before it (W034, F057, F300). "" when the run sets it only to safe; None when the run
        doesn't set it (its place now says)."""
        if not run or dkey not in run:
            return None
        try:
            spec = self.lab.resolve(dkey)[1]
            values = [spec.coerce(v) for v in run[dkey]]
        except (KeyError, ValueError):
            return None
        away = [v for v in values if spec.distance(v) > 0]
        if not away:
            return ""
        return "%s in the run" % Allowed.of(spec, away).show(spec)

    @staticmethod
    def _watch_point(spec: ParamSpec, values: List[Any], points: Optional[Tuple[str, List[Any], List[Any]]],
                     fires: Callable[[float], bool]) -> str:
        """Where in its run a watch stops a sweep ("point 2 of 21, so 1 comes before it; "), counted in the points of
        the plan's one loop (trips' points), never in its setup's or after's values; "as it sets up, …" when its setup
        sets it off first; "" when that can't be told (no such sweep; the values don't begin with that plan's)."""
        if points is None:
            return ""
        name, setup, sweep = points

        def nums(vs: List[Any]) -> List[Optional[float]]:
            out: List[Optional[float]] = []
            for v in vs:
                try:
                    c = spec.coerce(v)
                except (ValueError, TypeError):
                    c = None
                out.append(c if isinstance(c, (int, float)) and not isinstance(c, bool) else None)
            return out
        setup_n, sweep_n = nums(setup), nums(sweep)
        if len(sweep_n) < 2 or nums(values[:len(setup_n) + len(sweep_n)]) != setup_n + sweep_n:
            return ""   # an earlier item's, or a part this count doesn't know, comes first
        whose = "its " if name == "the plan" else "%s's " % name
        if any(v is not None and fires(v) for v in setup_n):
            return "as %s sets up, before %sfirst point; " % ("it" if name == "the plan" else name, whose)
        hit = next((k for k, v in enumerate(sweep_n) if v is not None and fires(v)), None)
        if hit is None:
            return ""   # its after or a ramp: not one of its points
        if hit == 0:
            return "the first of %s%d points; " % (whose, len(sweep_n))
        return "%spoint %d of %d, so %d come%s before it; " % ("" if name == "the plan" else whose, hit + 1,
                                                               len(sweep_n), hit, "s" if hit == 1 else "")

    def _guard_text(self, inst: Instrument, spec: ParamSpec, now: bool = False,
                    sets: Optional[Dict[str, List[Any]]] = None, seen: Optional[Dict[str, Any]] = None) -> str:
        """Its guards, each once (a lab's and a mounted device's alike); now: with each reading as it is now, for a
        card (a laser ramp was approved with the sample already past its guard). A current limit that holds a guard's
        reading at or below it is said too, as a reading at it trips the guard (_clip_limit): a card said "compliance_I
        at 1 nA (as it is now)" beside a 1 nA guard, which then sat blind through breakdown. sets: the values a run
        sets its drives to (a plan's setup may set the compliance)."""
        parts: List[str] = []
        clipped: List[str] = []
        tightest: Dict[str, float] = {}   # a lab's and a mounted device's guard on one reading: only the tighter trips
        for g in inst.guards(spec.name):
            tightest[g.key] = min(tightest.get(g.key, math.inf), g.max_abs)
        lab_own = [id(g) for g in inst.config.guards.get(spec.name, [])]
        for g in inst.guards(spec.name):
            if g.max_abs > tightest[g.key]:
                continue
            gspec = self.lab.instruments[g.instr].spec(g.param)
            # its limit in its unit (1 nA, never 1e-09 A), and whose it is: a stop at 1 nA beside a compliance raised to
            # 1 µA read as a leftover of Hands on the sample's 1 nA (Jordan, F017)
            text = "|%s| > %s" % (g.key, gspec.show(g.max_abs))
            if text in parts or any(p.startswith(text + " (") for p in parts):
                continue
            notes = ["the lab's guard" if id(g) in lab_own else "the mounted device's guard"]
            lkey = "%s.%s" % (inst.name, spec.current_limit) if spec.current_limit else ""
            lspec = inst.card.params.get(spec.current_limit or "")
            holds = lspec is not None and g.instr == inst.name and bool(lspec.unit) and lspec.unit == gspec.unit
            above = [v for v in (sets or {}).get(lkey, []) if isinstance(v, (int, float)) and not isinstance(v, bool)
                     and v > g.max_abs] if holds else []
            if above:   # the run's compliance above the guard: the guard, not the compliance, ends it
                notes.append("%s %s is above it, so the guard stops the run first" % (lkey, lspec.show(max(above))))
            elif holds and now and sets is not None and lkey not in sets:   # a run's card: as it is now, far above
                # the guard (Adeyemi, F100: 100 µA beside a 1 nA guard, unsaid)
                got = inst.seen(spec.current_limit, 600.0)
                limit = got[0] if got is not None else inst._last.get(spec.current_limit)
                if _number(limit) and g.max_abs > 0 and limit >= FAR_ABOVE * g.max_abs:
                    notes.append("%s is %s now, %s times it: only this guard keeps the current down, not the source" % (
                        lkey, lspec.show(limit), num(limit / g.max_abs, 2)))
            if now:
                try:   # (a card's own readings, seen, asked once)
                    val = seen[g.key] if seen is not None and g.key in seen else self.lab.read(g.instr, g.param)
                except Exception:
                    val = None
                if seen is not None:
                    seen[g.key] = val
                if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
                    notes.append("now %s%s" % (gspec.show(val), ", past it" if abs(val) > g.max_abs else ""))
            parts.append("%s (%s)" % (text, ", ".join(notes)))   # never "; ", which parts a card's line
            if now or sets is not None:   # a run's card: {} when it sets nothing Kelvin can read (a script's)
                levels = held_levels(lspec, (sets or {}).get(lkey, []))
                # held at the guard only where every level the run holds it at holds it there (its way back to safe
                # aside: held_levels): the lowest of them once said "set to 1 nA by the run" of a script that sets
                # 1 µA (Alex, W048)
                clip = None if levels and not all(self._clip_limit(inst, spec, g, v) for v in levels) else \
                    self._clip_limit(inst, spec, g, min(levels) if levels else None)
                if clip is not None:
                    clipped.append("%s %s, no higher than the guard's %s, holds %s there: a reading at %s trips the "
                                   "guard too" % (clip[0], "set to %s by the run" % clip[1].show(clip[2]) if levels
                                                  else "at %s" % clip[1].show(clip[2]), gspec.show(g.max_abs),
                                                  g.key, clip[1].show(clip[2])))
        return ("stops if " + " or ".join(parts) + "".join("; " + c for c in clipped)) if parts else ""

    def _guard_past(self, inst: Instrument, spec: ParamSpec, seen: Optional[Dict[str, Any]] = None,
                    target: Any = None) -> Optional[str]:
        """A guard whose reading is past its limit already: a move away from safe would trip at its first step, after
        the light or the level had reached the sample (a laser went up at 25 K under a 20 K guard), so it is refused
        before anything moves. A reading that can't be had is left to the ramp's own check. seen: the readings a card
        took already (and keeps those it takes), asked once for the card. target: a switch going there is judged by
        the levels it lets reach the sample too (applied_levels): a shutter opened onto 20 mW with the sample at 30 K
        under the laser's 20 K guard was approved, alone and in a plan, and the run tripped at its first point."""
        if target is not None and spec.is_drive and spec.type in ("bool", "enum") and spec.distance(target) > 0:
            try:
                levels = self.applied_levels(inst, spec)[0]
            except Exception:
                levels = []
            for dkey, dep, level in levels:
                past = self._guard_past(inst, dep, seen) if level is not None and dep.distance(level) > 0 else None
                if past:
                    return "switching %s.%s %s lets %s %s reach the sample, and %s" % (
                        inst.name, spec.name, spec.show(target), dkey, dep.show(level), past)
        for g in inst.guards(spec.name):
            try:
                val = seen[g.key] if seen is not None and g.key in seen else self.lab.read(g.instr, g.param)
            except Exception:
                continue
            if seen is not None:
                seen[g.key] = val
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) \
                    and abs(val) > g.max_abs:
                gspec = self.lab.instruments[g.instr].spec(g.param)
                return ("%s.%s: its guard needs |%s| ≤ %s, and it reads %s now, so it would trip at once"
                        % (inst.name, spec.name, g.key, gspec.show(g.max_abs), gspec.show(abs(val))))
        return None

    def _reaches(self, inst: Instrument, spec: ParamSpec, current: Any, target: Any) -> str:
        """A level raised with the switch that applies it on: "reaches the sample, as smu.output is on" (a card's first
        line says its risk: personas, round 6). "" for anything else, or a move toward safe."""
        switch = self._switch_of(inst, spec)
        if switch is None or not spec.numeric or self._dark(inst, spec, target):
            return ""
        try:
            state = self._current(inst, switch)
            if state is None or switch.distance(state) == 0 or _toward_safe(spec, current, target):
                return ""
        except Exception:
            return ""
        return "reaches the sample, as %s.%s is %s" % (inst.name, switch.name, switch.show(state))

    def _dark(self, inst: Instrument, spec: ParamSpec, target: Any, wait: bool = False) -> str:
        """A level set away from safe while the switch that applies it is off: it doesn't reach the sample (a gate set
        to 5 V with its output off was then read as if at 5 V). "" otherwise. wait: the change waits for its reading,
        so a set point whose heater is off is set back at once (_wait): its card says so, before the yes (a set point
        approved at 2 K was set back to 1.6 K, the card having said only that it wouldn't reach the sample)."""
        switch = self._switch_of(inst, spec)
        if switch is None or spec.distance(target) == 0:
            return ""
        try:
            state = self._current(inst, switch)
        except Exception:
            return ""
        if state is None or switch.distance(state) > 0:
            closed = self._closed_shutter(inst, spec, switch)
            return "%s, so %s.%s won't reach the sample" % (closed, inst.name, spec.name) if closed else ""
        if wait and spec.ramp == "instrument" and spec.readback and spec.numeric and switch.name == spec.applies_when:
            try:
                there = inst.spec(spec.readback).show(inst.read(spec.readback))
            except Exception:
                there = "?"
            return ("%s.%s is %s, so nothing brings %s (%s) to %s: Kelvin sets %s.%s back to where %s is at once "
                    "(switch %s.%s on first, or set both in one plan's setup)" % (
                        inst.name, switch.name, switch.show(state), spec.readback, there, spec.show(target), inst.name,
                        spec.name, spec.readback, inst.name, switch.name))
        return "%s.%s is %s, so %s.%s won't reach the sample" % (inst.name, switch.name, switch.show(state), inst.name,
                                                                 spec.name)

    def _closed_shutter(self, inst: Instrument, spec: ParamSpec, switch: ParamSpec) -> str:
        """A shutter closed in front of what this level's switch applies (a laser's power with its emission on): what
        passes through it as it opens (_passed) doesn't reach the sample meanwhile. "laser.shutter is closed", or "".
        A power change behind a closed shutter said nothing of it, while an output that was off said so (Sam,
        2026-12-23)."""
        for p in inst.card.drives:
            if p.name == spec.name or p.applies_when != switch.name or p.type != "bool" or self._applied_by(inst, p):
                continue
            try:
                now = self._current(inst, p)
            except Exception:
                continue
            if now is not None and p.distance(now) == 0:
                return "%s.%s is %s" % (inst.name, p.name, p.show(now))
        return ""

    def _eta(self, inst: Instrument, spec: ParamSpec, current: Any, target: Any) -> Optional[float]:
        if not spec.numeric or current is None:
            return None
        if spec.ramp == "gate":
            return abs(target - current) / inst.rate(spec.name)
        if spec.ramp == "instrument" and spec.rate_param:
            rate = inst.read(spec.rate_param)
            if rate and rate > 0:
                return abs(target - current) / (rate / (60.0 if spec.rate_per == "min" else 1.0))
        return None

    def _describe_move(self, inst: Instrument, spec: ParamSpec, current: Any, target: Any) -> str:
        """A change on its card: from and to, how fast (the gate's ramp, or the rate the instrument moves at, read
        from it) and for how long, and for an output going on, what it applies and how the instrument is set. A ramp's
        time counts what its steps take in this lab beyond their dwell (timing.py: a card said ~2 s for 19 s)."""
        from .forecast import applies, mode_words, rate_words, read_now
        from .timing import away, steps
        bits = ["%s.%s %s → %s" % (inst.name, spec.name, spec.show(current), spec.show(target))]
        eta = self._eta(inst, spec, current, target)
        if spec.ramp == "gate":
            timing = getattr(self.lab, "timing", None)
            extra = steps(inst, spec, current, target)[0] * timing.step_s(
                "%s.%s" % (inst.name, spec.name), away(spec, current, target)) if timing is not None else 0.0
            bits.append("ramp %s %s/s (~%s)" % (num(inst.rate(spec.name)), spec.unit, _dur((eta or 0.0) + extra)))
        elif spec.ramp == "instrument" and spec.numeric:
            rate, words = rate_words(self, inst, spec)
            seconds = abs(target - current) / rate if rate and current is not None else None
            bits.append(words + (", ~%s" % _dur(seconds) if seconds and seconds >= 1 else ""))
        elif eta:
            bits.append("~%s" % _dur(eta))
        if spec.enables and spec.distance(target) > 0:   # an output going on: it once went on into current mode
            now = lambda key: read_now(self, key)   # noqa: E731
            bits.append(applies(inst, spec, now, set(self._asked or {})))
            mode = mode_words(inst, now)
            if mode:
                bits.append(mode)
        g = self._guard_text(inst, spec, now=True)
        if g:
            bits.append(g)
        return "; ".join(bits)

    def _move(self, inst: Instrument, spec: ParamSpec, current: Any, target: Any,
              away: bool, wait: bool, how: Optional[str], gen: Optional[int] = None) -> Result:
        key = "%s.%s" % (inst.name, spec.name)
        held = self._held_still(inst, key)
        if held:   # a stage or positioner with hands on the sample: no path moves it, a clean-up's move to safe neither
            return Result(True, "held", key, value=current, before=current, message="%s stays where it is: %s" % (
                key, held.split(": ", 1)[-1]))
        since = self._safe_seq   # a to-safe from here on is never undone by this move's hold (_holding)
        clock = self.lab.clock
        notes: List[str] = []
        gen = self._stop_gen if gen is None else gen
        stale, standing = self._drain(inst)   # older errors are not this change's
        if stale:
            notes.append(("it shows a standing error from before: %s" if standing else
                          "older errors in its queue, cleared first: %s") % "; ".join(sorted(set(stale))[:3]))
        for dep_name in spec.enables:  # a switch that applies other drives to the sample
            dep = inst.spec(dep_name)
            dep_now = self._current(inst, dep)
            if dep_now is not None and dep.distance(dep_now) == 0:
                continue
            if away or dep_now is None:  # switching on: park the drive at safe first so nothing jumps
                inst.write(dep.name, dep.safe)
                notes.append("%s set to %s first" % (dep.name, dep.show(dep.safe)))
            else:     # switching off: bring the drive down gently first
                r = self._move(inst, dep, dep_now, dep.safe, away=False, wait=True, how=None)
                if not r.ok:
                    return r
                notes.append("%s ramped to %s first" % (dep.name, dep.show(dep.safe)))
        t0 = clock.now()
        moving = spec.busy_cmd is not None or spec.arrived_cmd is not None   # it says when it is there
        if spec.ramp == "gate" and spec.numeric and current is not None:   # unknown: only ever straight to safe
            stop = self._ramp(inst, spec, current, target, watch=away, gen=gen)
            if stop is not None:
                return stop
        else:
            inst.write(spec.name, target)
            if wait and (moving or (spec.ramp == "instrument" and spec.readback)):
                err = self._new_error(inst, stale, standing)   # a refused move (a stage not homed) says so now,
                if err:                                          # not after the whole wait for it
                    return Result(False, "error", key, value=target, before=current,
                                  message="%s: instrument reported %s" % (key, err))
            if moving and wait:   # its read-back means something only once it is there
                stop = self._arrive(inst, spec, current, target, gen)
                if stop is not None:
                    return stop
            elif moving:
                notes.append("moving")
            if spec.ramp == "instrument" and spec.readback:
                if wait and not away and _unreachable(spec) and _number(target) and target <= 0:
                    # toward 0 K, which no cryostat reaches: never waited for (a run with all its points hung ten
                    # minutes on its after:'s 0 K, then was called aborted with a stall alarm: Ngozi F018, W056)
                    notes.append("not waited for: no cryostat reaches %s" % spec.show(target))
                elif wait:
                    stop = self._wait(inst, spec, current, target, watch=away, gen=gen, arrived=moving, since=since,
                                      said=notes)
                    if stop is not None:
                        return stop
                else:   # a to-safe at a rate of 0 says the drive doesn't move (it once said "ramping")
                    eta = self._eta(inst, spec, current, target)
                    notes.append((None if eta else self._no_rate(inst, spec)) or
                                 "ramping" + (", ~%s" % _dur(eta) if eta else ""))
            elif away:
                trip = self._guard_trip(inst, spec)
                if trip:
                    return self._tripped(inst, spec, target, trip)
        err = self._new_error(inst, stale, standing) or (self._shown(inst, spec, target) if wait or not moving
                                                          else None)
        if err:
            return Result(False, "error", key, value=target, before=current,
                          message="%s: instrument reported %s" % (key, err))
        elapsed = clock.now() - t0
        msg = "%s %s → %s" % (key, spec.show(current), spec.show(target))
        if elapsed >= 0.5:
            msg += ", %s" % _dur(elapsed)
        if how:
            msg += " (%s)" % how
        if notes:
            msg += "; " + "; ".join(notes)
        return Result(True, "set", key, value=target, before=current, message=msg)

    def _drain(self, inst: Instrument) -> Tuple[List[str], bool]:
        """The errors already in an instrument's queue before a command, read out of the way and logged, so they are
        never blamed on it (field tests: stale errors were reported as a later safe move's, and queues overflowed)."""
        if inst.card.error_query is None:
            return [], False
        try:
            stale, standing = inst.drain_errors()
        except Exception:
            return [], False   # the queue doesn't answer: the command's own check says so
        if stale:
            self.log.write("stale_errors", by=self._who(), instrument=inst.name, errors=stale, standing=standing or None)
        return stale, standing

    def _new_error(self, inst: Instrument, stale: List[str], standing: bool) -> Optional[str]:
        """The command's own error: what the queue holds now, unless it is the standing status it showed before."""
        err = inst.instrument_error()
        return None if err is not None and standing and err == stale[-1] else err

    def _shown(self, inst: Instrument, spec: ParamSpec, target: Any) -> Optional[str]:
        """What a real instrument shows instead of the number Kelvin just set, when it reads back clearly different
        for a while: it refused or clipped the value (a range can depend on its other settings, as a generator's
        amplitude on its load setting), and its card has no error queue that would say so. None when it agrees or
        can't be read back. Not for switches and modes, whose state may take seconds to follow (a laser enabling),
        nor for an instrument that ramps itself (_wait follows it)."""
        if inst.card.status == "draft" and not inst.simulated and spec.get_cmd is not None and not spec.numeric \
                and spec.type in ("bool", "enum") and spec.ramp != "instrument":
            # a draft card's command may be one the instrument doesn't take (a long form it answers -113 to): its
            # switch or mode is read back too, given a moment to follow, before the change counts as made
            now = None
            for attempt in range(4):
                if attempt:
                    self.lab.clock.sleep(0.5)
                try:
                    now = inst.read(spec.name)
                except Exception:
                    return None
                if now is None or now == target:
                    return None
            return "that it is %s, not %s: the draft card's command may not be one it takes" % (spec.show(now),
                                                                                              spec.show(target))
        if inst.simulated or spec.get_cmd is None or spec.ramp == "instrument" or not spec.numeric:
            return None
        lim = inst.limits(spec.name)
        close = max(0.01 * abs(target), 1e-3 * (lim[1] - lim[0]) if lim else 0.0, 1e-12)   # rounded, or measured
        now = None
        for attempt in range(3):
            if attempt:
                self.lab.clock.sleep(0.3)
            try:
                now = inst.read(spec.name)
            except Exception:
                return None
            if now is None or abs(now - target) <= close:
                return None
        return "that it is at %s, not %s: it may have refused or clipped the value" % (spec.show(now), spec.show(target))

    def _ramp(self, inst: Instrument, spec: ParamSpec, current: float, target: float,
              watch: bool, gen: int) -> Optional[Result]:
        rate = inst.rate(spec.name)
        step = spec.ramp_step or rate * 0.2
        delta = target - current
        n = max(1, int(math.ceil(abs(delta) / step - 1e-9)))
        dwell = abs(delta) / n / rate
        v = current
        for k in range(1, n + 1):
            if watch and self._stop_gen != gen:
                return Result(False, "stopped", "%s.%s" % (inst.name, spec.name), value=v, before=current,
                              message="%s.%s stopped at %s (%s)" % (inst.name, spec.name, spec.show(v),
                                                                    self.stop_words()))
            v = target if k == n else current + delta * k / n
            if spec.type == "int":
                v = int(round(v))
            inst.write(spec.name, v)
            if watch:
                self._pause(dwell, gen)   # a stop ends the step's dwell; a ramp to safe never stops
            else:
                self.lab.clock.sleep(dwell)
            if watch:
                trip = self._guard_trip(inst, spec)
                if trip:
                    return self._tripped(inst, spec, v, trip)
        return None

    def _wait(self, inst: Instrument, spec: ParamSpec, current: Any, target: float,
              watch: bool, gen: int, arrived: bool = False, since: Optional[int] = None,
              said: Optional[List[str]] = None) -> Optional[Result]:
        """Follow a set point the instrument ramps to by itself until its reading arrives. A stop ends every such
        wait, toward safe too (a PPMS cooling down held a stopped run for ten minutes): away from safe the set point is
        held where the reading is; toward safe it goes on there by itself, and only the waiting ends. arrived: its
        status already says the move is over, so the reading only settles: a stage that stopped short isn't waited for
        until the move's whole timeout. A reading that stops getting closer for WAIT_STALL_S ends the wait too (a PPMS
        that stalled on its way held a run, its current source on, for hours): monitor.Approach tells. A wait that
        gives up goes up as an alarm (it stays until a person says Got it), and says the switch the set point goes
        through when that may be why (a heater range too low). A move away from safe whose switch is off (a heater
        range at off) isn't waited for at all: nothing brings the reading there (it was waited on for ten minutes,
        then called stuck); nor is one toward safe whose reading would have to go away from safe to get there (a
        sample colder than its set point, the heater off). A reading that fails (a sensor fault, no answer) ends the
        wait as one that gave up: a move away from safe is set back to the reading's last value (or where it was),
        never left to go on unwatched (one bad reading once left a set point going to 50 K, with no alarm). since: the
        to-safe count (_safe_seq) when the move began: a drive a to-safe has sent toward safe since (an interlock that
        failed) is never held, but goes on there (_holding); None: from now. It is there by the one rule, settled():
        within a quarter of its tolerance, or within it and no longer getting closer; said: gets where the reading is
        then, in words, for the change's result (a set point was reported there with no word of 49 mK to go)."""
        from .monitor import Approach, rate_per_s, switch_words
        since = self._safe_seq if since is None else since
        clock = self.lab.clock
        key = "%s.%s" % (inst.name, spec.name)
        eta = self._eta(inst, spec, current, target)
        timeout = ARRIVED_SETTLE if arrived else 1.5 * eta + 60 if eta else spec.timeout
        poll = max(0.1, min(5.0, (eta or 10.0) / 50))
        window = arrive_window(poll)
        t0 = clock.now()
        way = None if arrived else Approach(target, spec.tol, t0, rate_per_s(inst, spec), WAIT_STALL_S)
        last = None   # the reading's latest value
        watchers = self._watchers(inst, spec) if watch else []   # other drives' guards on what it drives

        def unread(e: Exception) -> Result:
            why = str(e).splitlines()[0][:160] if str(e) else type(e).__name__
            if arrived:   # its status says the move is over: a set point put elsewhere would move it again
                return Result(False, "error", key, value=target, message="%s: its status says the move is over, but %s "
                              "can't be read (%s)" % (key, spec.readback, why))
            back = last if last is not None else current if isinstance(current, (int, float)) and not isinstance(
                current, bool) else spec.safe
            return self._gave_up(inst, spec, back, target, watch, "%s: %s can't be read (%s), so Kelvin stopped waiting"
                                 % (key, spec.readback, why), since=since, setting=last is None,
                                 where="%s's last reading" % spec.readback if last is not None else "where it was before")
        off = self._switched_off(inst, spec) if not arrived else None
        if off:
            try:
                val = inst.read(spec.readback)
            except Exception as e:
                return unread(e)
            # toward safe too, when the reading has to go away from safe to get there: a set point lowered to 10 K with
            # the heater off and the sample at 1.6 K was waited on for ten minutes, then a stall alarm (one above it
            # cools there by itself)
            if abs(val - target) > spec.tol and (watch or not _toward_safe(spec, val, target)):
                return self._gave_up(inst, spec, val, target, watch, "%s: %s is %s, so nothing brings %s (%s) to %s, "
                                     "and Kelvin didn't wait for it" % (key, off[0], off[1], spec.readback,
                                                                       spec.show_reading(val), spec.show(target)),
                                     " (switch %s on first, or set both in one plan's setup)" % off[0], alarm=False,
                                     since=since)
        recent: deque = deque()   # (lab time, reading): what settled() looks back over
        while True:
            try:
                val = inst.read(spec.readback)
            except Exception as e:
                return unread(e)
            last = val
            recent.append((clock.now(), val))
            while len(recent) > 2 and recent[-1][0] - recent[1][0] >= window:
                recent.popleft()
            how = (("within its %s tolerance" if abs(val - target) <= spec.tol else None) if arrived
                   else settled(spec.tol, target, list(recent), window))
            if how:   # a stage whose status says it is there only settles within its tolerance (ARRIVED_SETTLE)
                if said is not None and spec.ramp == "instrument" and spec.show_reading(val) != spec.show(target):
                    said.append("%s.%s reads %s, %s" % (inst.name, spec.readback, spec.show_reading(val),
                                                        how % spec.show(spec.tol)))
                return None
            if watch:
                trip = self._guard_trip(inst, spec)
                if trip:
                    return self._tripped(inst, spec, val, trip)
                other = self._others_trip(watchers, key)
                if other is not None:   # that drive went to safe; this set point stops where its reading is
                    at = held_at(spec, val)   # said as the setting shows it from now on
                    held = self._holding(inst, spec, at, since)
                    res = Result(False, "tripped", key, value=val, message=other.message + (
                        "; %s set back to %s, where %s is, not %s" % (key, spec.show(at), spec.readback,
                                                                      spec.show(target)) if held else ""))
                    res.tripped = other.target   # the drive whose guard tripped (a run's clean-up keeps the rest)
                    return res
            if self._stop_gen != gen:
                at = held_at(spec, val)
                if watch and self._holding(inst, spec, at, since):
                    return Result(False, "stopped", key, value=val,
                                  message="%s stopped at %s (%s)" % (key, spec.show(at), self.stop_words()))
                if watch:   # a to-safe sent it toward safe meanwhile (an interlock): it goes on there
                    return Result(False, "stopped", key, value=val, message="%s: stopped at %s (%s); it goes on to "
                                  "safe, where it was sent meanwhile" % (key, spec.show_reading(val),
                                                                         self.stop_words()))
                return Result(False, "stopped", key, value=val, message="%s: stopped waiting at %s (%s); "
                              "it goes on to %s by itself" % (key, spec.show_reading(val), self.stop_words(),
                                                              spec.show(target)))
            if way is not None and way.update(val, clock.now()) >= WAIT_STALL_S:
                switch = switch_words(inst, spec, self._heat_on)
                return self._gave_up(inst, spec, val, target, watch, "%s: %s has not got closer to %s for %s (it reads "
                                     "%s)%s, so Kelvin stopped waiting" % (
                                         key, spec.readback, spec.show(target), _dur(clock.now() - way.since),
                                         spec.show_reading(val) + ("; %s" % switch if switch else ""),
                                         "" if switch else ": the instrument may be stuck"), since=since)
            if clock.now() - t0 > timeout:
                if arrived:
                    return Result(False, "error", key, value=val, message=(
                        "%s: its status says the move is over, but %s is %s, not %s: it stopped short or refused the "
                        "move" % (key, spec.readback, spec.show_reading(val), spec.show(target))))
                return self._gave_up(inst, spec, val, target, watch, "%s: %s is %s after %s (target %s)" % (
                    key, spec.readback, spec.show_reading(val), _dur(timeout), spec.show(target)), since=since)
            self._pause(poll, gen)   # a stop wakes it at once

    def _switched_off(self, inst: Instrument, spec: ParamSpec) -> Optional[Tuple[str, str]]:
        """("tc.heater_range", "off") when the switch a set point reaches the sample through (its applies_when) is at
        safe: nothing drives its reading there. None otherwise, or when it can't be read."""
        switch = inst.card.params.get(spec.applies_when) if spec.applies_when else None
        try:
            now = inst.read(switch.name) if switch is not None else None
        except Exception:
            return None
        if now is None or switch.distance(now) > 0:
            return None
        return "%s.%s" % (inst.name, switch.name), switch.show(now)

    def _gave_up(self, inst: Instrument, spec: ParamSpec, val: Any, target: Any, away: bool, text: str,
                 after: str = "", alarm: bool = True, since: Optional[int] = None, where: str = "",
                 setting: bool = False) -> Result:
        """A wait for a set point that ends before its reading got there. A move away from safe is set back to where
        its reading got to (held_at), as a stop leaves it (its guards are watched only while Kelvin waits, so it must
        not go on by itself unwatched), and the result says so: the set point a person approved was once put back
        silently. Not one a to-safe has sent toward safe since `since` (_holding): that goes on to safe. alarm: it goes
        up as one (gate.alarm), before the set point changes, so the watchdog's alarm for it becomes this one. where:
        what val is, in words, when not where the reading is now (it can't be read); setting: val is the setting's own
        value (where it was before), held as it is."""
        key = "%s.%s" % (inst.name, spec.name)
        since = self._safe_seq if since is None else since
        sent = away and self._sent_safe.get(key, 0) > since
        at = val if setting else held_at(spec, val)   # said as the setting shows it from now on
        if away and not sent:
            text += "; %s set back to %s, %s, not %s" % (key, spec.show(at), where or "where %s is" % spec.readback,
                                                         spec.show(target))
        elif sent:
            text += "; it goes on to safe, where it was sent meanwhile"
        text += after
        if alarm:
            self._raise_alarm("stall", key, text, target=target)
        if away and not sent:
            self._holding(inst, spec, at, since)
        return Result(False, "timeout", key, value=val, message=text)

    @contextmanager
    def _to_safe_counted(self) -> Iterator[None]:
        with self._safe_lock:
            self._going_safe += 1
        try:
            yield
        finally:
            with self._safe_lock:
                self._going_safe -= 1

    def going_to_safe(self) -> bool:
        """Whether drives are on their way to safe now (a stopped run's clean-up, Bring to safe, an interlock's)."""
        return self._going_safe > 0

    def _drive_lock(self, key: str) -> Any:
        """One drive's own lock: a hold of it (its look and its write) and a to-safe of it are one after the other;
        other drives never wait for it."""
        with self._safe_lock:
            lock = self._drive_locks.get(key)
            if lock is None:
                lock = self._drive_locks[key] = threading.RLock()
            return lock

    def _sending_safe(self, key: str) -> None:
        """A to-safe (a stop's clean-up, an interlock, a trip, a watch, Bring to safe) is about to send this drive
        toward safe: from now on no stopped or given-up wait holds it where its reading was (_holding)."""
        with self._drive_lock(key):   # after a hold of this drive under way (its write), never in its middle
            with self._safe_lock:
                self._safe_seq += 1
                self._sent_safe[key] = self._safe_seq

    def _holding(self, inst: Instrument, spec: ParamSpec, val: Any, since: int) -> bool:
        """Set a set point back to val, where its reading is (held_at; a move away from safe that a stop ended, or a
        wait gave up), unless a to-safe has sent it toward safe since `since`: then it goes on to safe, and False. The
        check and the write are one step, so a to-safe that comes at the same moment is never undone (an interlock's
        "to safe" was once overwritten by the stopped wait it woke, and the magnet stayed at field); one step for this
        drive only."""
        key = "%s.%s" % (inst.name, spec.name)
        with self._drive_lock(key):
            with self._safe_lock:
                if self._sent_safe.get(key, 0) > since:
                    return False
            inst.write(spec.name, val)
            return True

    def _raise_alarm(self, kind: str, key: str, text: str, actions: Optional[List[str]] = None, **more: Any) -> None:
        """An alarm for the monitor (gate.alarm), if it is listening. Never in the gate's way. With no monitor to ask
        which alarms are open (open_alarms), the gate keeps a latched one itself (_unheard): nothing automatic drives
        that instrument until got_it."""
        if self.open_alarms is None and kind in ("trip", "stall"):
            self._unheard[key] = (kind, text, time.time())
        if self.alarm is None:
            return
        try:
            self.alarm(kind, key, text, actions, **more)
        except Exception:
            pass

    def run_stop_alarm(self, kind: str, n: int, text: str, acted: List[str], actions: List[str]) -> None:
        """A run's own check stopped it at a point for the lab config's watch (kind "watch") or interlock
        ("interlock") number n (runstops.RunStops): the alarm the monitor raises for it, as if it had seen it itself
        (Monitor.run_stop), so a person hears of it and says Got it, and nothing automatic drives what it acted on
        until then (alarm_open). A run stopped so once left no alarm at all, its reading falling back before the
        monitor's for: had passed, and auto mode switched the laser on again (review of 0.3.63). With no monitor
        listening (a rehearsal's twin, a bare gate), the gate keeps it itself, by drive (_unheard), as a trip's.
        Never in the run's way."""
        if self.stop_alarm is not None:
            try:
                self.stop_alarm(kind, n, text, acted, actions)
                return
            except Exception:
                pass
        now = time.time()
        for key in acted:
            self._unheard[key] = (kind, text, now)

    def _arrive(self, inst: Instrument, spec: ParamSpec, current: Any, target: Any, gen: int) -> Optional[Result]:
        """Follow a move the instrument makes by itself (a stage, a piezo) until its card's status says it is there:
        a delay line read back mid-move looked like a refused value, and every run stopped at its first point. A stop
        ends the wait."""
        clock = self.lab.clock
        key = "%s.%s" % (inst.name, spec.name)
        eta = self._eta(inst, spec, current, target)
        timeout = 1.5 * eta + 60 if eta else spec.timeout
        poll = max(0.05, min(1.0, (eta or 5.0) / 50))
        t0 = clock.now()
        while True:
            if self._arrived(inst, spec):
                return None
            if self._stop_gen != gen:
                return Result(False, "stopped", key, value=target, before=current, message=(
                    "%s: stopped waiting for it to reach %s (%s)" % (key, spec.show(target), self.stop_words())))
            if clock.now() - t0 > timeout:
                return Result(False, "timeout", key, value=target, before=current, message=(
                    "%s: its status says it isn't at %s after %s" % (key, spec.show(target), _dur(timeout))))
            self._pause(poll, gen)

    def _arrived(self, inst: Instrument, spec: ParamSpec) -> bool:
        if spec.busy_cmd is not None and re.search(spec.busy_re, inst.query_raw(spec.busy_cmd.render()).strip()):
            return False
        if spec.arrived_cmd is not None and not re.search(spec.arrived_re,
                                                          inst.query_raw(spec.arrived_cmd.render()).strip()):
            return False
        return True

    def _guard_trip(self, inst: Instrument, spec: ParamSpec,
                    seen: Optional[Dict[str, Any]] = None) -> Optional[Tuple[Guard, Any]]:
        """The first guard reading past its limit. One that can't be read, or isn't a number (NaN), trips too: a ramp
        nobody can watch doesn't go on (a NaN leakage once let a sweep run unguarded). seen: readings just taken (a
        run's point, by instr.param), used rather than asked again."""
        for g in inst.guards(spec.name):
            try:
                val = seen[g.key] if seen is not None and g.key in seen else self.lab.read(g.instr, g.param)
            except Exception as e:
                return g, e
            if val is None:  # not readable now (its switch is off), so nothing flows to trip on
                continue
            if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val) \
                    or abs(val) > g.max_abs:
                return g, val
            clip = self._clip_limit(inst, spec, g, reading=val)
            if clip is not None and abs(val) >= clip[2] * CLIPPED:
                return g, val
        return None

    def _clip_limit(self, inst: Instrument, spec: ParamSpec, g: Guard, level: Any = None,
                    reading: Any = None) -> Optional[Tuple[str, ParamSpec, float]]:
        """The drive's own current limit (a source-meter's compliance), when it holds the guard's reading at the guard's
        own limit (within CLIPPED): the reading can then never pass the guard, which sits blind (a gate swept through
        breakdown to 14 V at 1 nA compliance under a 1 nA leakage guard, its leakage pinned at 1 nA, and ended "done").
        A reading at it trips the guard too (_guard_trip). Not a limit well under the guard: what it holds can't reach
        the guard either (a diode's IV at its 10 mA compliance under a 100 mA guard was stopped for it), so nothing
        past the guard flows. (its key, its spec, its value), or None. level: its value as
        a run will have it, for a card; else as Kelvin last set it, or read now unless the guard's reading (reading)
        is below the least the limit can be set to, where no limit could hold it (a gate's fA leakage at each step)."""
        name = spec.current_limit
        if not name or g.instr != inst.name:
            return None
        lspec, gspec = inst.card.params.get(name), inst.card.params.get(g.param)
        if lspec is None or gspec is None or not lspec.unit or lspec.unit != gspec.unit:
            return None   # it limits another reading than the one the guard reads
        if level is None:
            lim = inst.limits(name)
            if isinstance(reading, (int, float)) and lim is not None and lim[0] > 0 and \
                    abs(reading) < lim[0] * CLIPPED:
                return None
            if isinstance(reading, (int, float)) and abs(reading) < g.max_abs * CLIPPED * CLIPPED:
                return None   # too far under the guard for any limit near it to hold it there: nothing asked
            # as the instrument reads it where it can: what Kelvin last set is stale after a raw *RST, and two lines of
            # one card once said 100 µA and 1 nA for one compliance (Alex, 2026-12-23). A read that fails falls back
            # on what Kelvin last set, never on no limit: that turned the pinned-at-compliance trip off for the step
            try:
                level = inst.read(name)
            except Exception:
                level = None
            if not _number(level):
                level = inst._last.get(name)
        if not isinstance(level, (int, float)) or isinstance(level, bool) or not math.isfinite(level) or level <= 0 \
                or not g.max_abs * CLIPPED <= level <= g.max_abs * (1 + 1e-9):
            return None
        return "%s.%s" % (inst.name, name), lspec, float(level)

    def run_guard_trip(self, moving: str = "", seen: Optional[Dict[str, Any]] = None) -> Optional[Result]:
        """The guards of the running plan's drives (_guarding) that are on now, read whichever of its drives moves, at
        its points and while it settles: a run swept tc.setpoint to 30 K with the laser at 20 mW under its 20 K guard
        on tc.T_sample, and ended "no problems found", the guard read only while laser.power itself ramped. One past
        its limit (or that can't be read) trips its drive as its own ramp would: to safe, its switch off. The trip's
        result, or None. moving: the drive whose own move reads its guards already. seen: the point's own readings
        (a gate sweep's smu.I), not asked again."""
        return self._others_trip(self._guarding, moving, seen)

    def _others_trip(self, keys: Iterable[str], moving: str = "",
                     seen: Optional[Dict[str, Any]] = None) -> Optional[Result]:
        for key in keys:
            if key == moving:
                continue
            try:
                inst, spec = self.lab.resolve(key)
            except KeyError:
                continue
            if not inst.enabled or not inst.guards(spec.name):
                continue
            trip = self._guard_trip(inst, spec, seen)
            if trip is None:
                continue
            try:   # only a drive that reaches the sample now: away from safe by its place (set point and reading), its
                where = self.place(inst, spec)   # switch on (unknown counts as on)
                now = where.set
                switch = self._switch_of(inst, spec)
                state = self._current(inst, switch) if switch is not None else None
            except Exception:
                where, now, switch, state = None, None, None, None
            if (where is not None and where.known and not where.away()) or (
                    switch is not None and state is not None and switch.distance(state) == 0):
                continue
            return self._tripped(inst, spec, now, trip, own=False)
        return None

    def _watchers(self, inst: Instrument, spec: ParamSpec) -> List[str]:
        """The drives whose guards a set point's wait reads besides its own: the running plan's (_guarding), and every
        drive whose guard reads what this set point drives (its card's trips said that guard fails)."""
        feeds = set(feeds_of(inst, spec))
        return sorted(set(self._guarding) | {
            "%s.%s" % (name, d.name) for name, other in self.lab.instruments.items() for d in other.card.drives
            if any(g.key in feeds for g in other.guards(d.name))})

    def _tripped(self, inst: Instrument, spec: ParamSpec, at: Any, trip: Tuple[Guard, Any], own: bool = True) -> Result:
        """own: its own move tripped it, at that level; not another drive's (a set point warming the sample under a
        laser at 2 mW), whose level then says nothing of where the drive itself trips (_trip_points)."""
        g, val = trip
        key = "%s.%s" % (inst.name, spec.name)
        gspec = self.lab.instruments[g.instr].spec(g.param)
        clip = None
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) \
                and abs(val) <= g.max_abs:
            clip = self._clip_limit(inst, spec, g)
        if isinstance(val, Exception):
            detail = "%s can't be read (%s)" % (g.key, str(val).splitlines()[0][:160] if str(val) else type(val).__name__)
        elif not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val):
            detail = "%s reads %r, not a number" % (g.key, val)
        elif clip is not None:
            shown, edge = beside(abs(val), g.max_abs, gspec.unit)   # to the figures that tell them apart
            detail = ("|%s| = %s, at %s (%s), which is no higher than the guard's %s: the source holds %s there, so "
                      "the guard can't see past it" % (g.key, shown, clip[0], clip[1].show(clip[2]), edge, g.key))
        else:   # the reading to the figures that tell it from its guard: "|smu.I| = 1 µA > 1 µA" (0.3.63's review)
            detail = "|%s| = %s > %s" % ((g.key,) + beside(abs(val), g.max_abs, gspec.unit))
        if g.on_trip == "hold":
            if spec.ramp == "instrument" and spec.readback:   # where its reading is, as its setting then shows it
                inst.write(spec.name, held_at(spec, inst.read(spec.readback)))
            end = "holding"
        else:
            end = self._cut(inst, spec, at, shutters=True)[1]
        msg = "%s tripped at %s: %s; %s" % (key, spec.show(at), detail, end)
        self.trip_count += 1
        # where its level tripped its guard: a guard reading that couldn't be read, or wasn't a number, says nothing of
        # the level (one read timeout once left every smu.V ≥ 3 V to a person until Kelvin restarted)
        if own and _number(at) and _number(val):
            self._trip_points[key] = (at, detail, time.time())
            self._checked.discard(key)   # checked before: not since this trip
        self.log.write("trip", by=self._who(), target=key, at=at, guard=g.key,
                       reading=val if not isinstance(val, Exception) else str(val), message=msg)
        # an alarm that stays until a person says Got it: a gate's leakage trip in the night went into the record and
        # nowhere else, and the morning's account said no alarm was raised
        self._raise_alarm("trip", key, msg)
        return Result(False, "tripped", key, value=at, message=msg)

    def _excites(self, key: str, values: List[Any]) -> List[str]:
        """What the largest of these levels of the measurement chain's excitation drives through the sample, for its
        card (excitation_words): "lockin.amplitude 100 mV → 1 V" said nothing of 100 nA rms through the device, which
        the chain on record told. [] when the chain doesn't name it, or nothing is known."""
        try:   # the largest level: in dBm the highest (0 dBm is 1 mW), not the furthest from 0 (-90 dBm is the weakest)
            unit = self.lab.resolve(key)[1].unit
        except KeyError:
            unit = ""
        nums = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool) and (v != 0 or
                                                                                                unit == "dBm")]
        if self.excitation_words is None or not nums:
            return []
        try:
            words = self.excitation_words(key, max(nums) if unit == "dBm" else max(nums, key=abs))
        except Exception:   # a card is never lost to it
            return []
        return [words] if words else []

    def _past_trip(self, spec: ParamSpec, key: str, values: List[Any]) -> List[str]:
        """A move back to or past where this drive last tripped its guard, said on its card: a stopped plan's on_abort
        asked "smu.V 0 V → 13 V" right after the gate tripped at 12.05 V, its card naming the trip but not that 13 V
        goes through it again. [] otherwise."""
        found = self._trip_points.get(key)
        if found is None or not spec.numeric or not isinstance(spec.safe, (int, float)):
            return []
        at, why, when = found
        side = at - spec.safe
        past = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool) and side
                and (v - spec.safe) * side > 0 and abs(v - spec.safe) >= abs(side)]
        if not past:
            return []
        far = max(past, key=lambda v: abs(v - spec.safe))
        return ["%s %s is at or past %s, where it tripped its guard at %s (%s): it would go through there again"
                % (key, spec.show(far), spec.show(at), _day_clock(when), why)]

    def _applied_by(self, inst: Instrument, switch: ParamSpec) -> List[ParamSpec]:
        """The levels this switch applies to the sample: those it enables, and those that name it (applies_when). Not
        how a drive is applied (its rate, range, current limit): those protect, as left_on says too."""
        if switch.type not in ("bool", "enum"):
            return []
        hows = {n for p in inst.card.drives for n in (p.rate_param, p.range_param, p.autorange_param, p.current_limit)
                if n}
        return [p for p in inst.card.drives
                if (p.name in switch.enables or p.applies_when == switch.name) and p.name not in hows]

    def _switch_of(self, inst: Instrument, spec: ParamSpec) -> Optional[ParamSpec]:
        """The switch that applies this drive to the sample (switch_of)."""
        return switch_of(inst.card, spec)

    def _cut(self, inst: Instrument, spec: ParamSpec, at: Any, shutters: bool = False) -> Tuple[List[Result], str]:
        """A drive back to safe, and the switch that applies it to the sample off: a leakage trip that only set V = 0
        did nothing on a source someone had put in current mode. shutters: a guard's trip; the shutters that pass what
        that switch applies close first, as the card's safe order has them: a laser's trip left its shutter open, so
        the next emission on put light on the sample at once (Sam, F206). A lab watch's then: does what it says, no
        more. The moves' results, and what they did in words."""
        results: List[Result] = []
        words: List[str] = []
        switch = self._switch_of(inst, spec) or (spec if spec.type in ("bool", "enum") else None)
        for p in inst.card.drives if switch is not None and shutters else []:   # a shutter, as _closed_shutter tells
            if p.name in (spec.name, switch.name) or p.applies_when != switch.name or p.type != "bool" or \
                    self._applied_by(inst, p):
                continue
            try:
                now = self._current(inst, p)
                if now is None or p.distance(now) > 0:
                    self._sending_safe("%s.%s" % (inst.name, p.name))
                    r = self._move(inst, p, now, p.safe, away=False, wait=False, how=None)
                    results.append(r)
                    words.append(r.message if r.action == "held" else "%s %s" % (p.name, p.show(p.safe)) if r.ok
                                 else "%s could not be %s: %s" % (p.name, p.show(p.safe), r.message))
            except Exception as e:
                words.append("%s could not be %s: %s" % (p.name, p.show(p.safe), e))
        if at is None or spec.distance(at) > 0:
            self._sending_safe("%s.%s" % (inst.name, spec.name))
            r = self._move(inst, spec, at, spec.safe, away=False, wait=False, how=None)
            results.append(r)
            words.append(r.message if r.action == "held" else "back to %s" % spec.show(spec.safe) if r.ok else
                         "could not return to safe: " + r.message)   # held: a stage with hands on the sample
        switch = self._switch_of(inst, spec)
        if switch is not None:
            try:
                now = self._current(inst, switch)
                if now is None or switch.distance(now) > 0:
                    r = self._move(inst, switch, now, switch.safe, away=False, wait=False, how=None)
                    results.append(r)
                    words.append(r.message if r.action == "held" else "%s %s" % (switch.name, switch.show(switch.safe))
                                 if r.ok else "%s could not be switched %s: %s" % (switch.name,
                                                                                   switch.show(switch.safe), r.message))
            except Exception as e:
                words.append("%s could not be switched %s: %s" % (switch.name, switch.show(switch.safe), e))
        return results, "; ".join(words) or "already at %s" % spec.show(spec.safe)

    @_steadily
    def cut(self, instr: str, param: str, by: str) -> List[Result]:
        """A watch's action (monitor.py): the drive to safe and the switch that applies it off, without asking (only
        ever toward safe). A drive the lab config holds on a stop goes too, as an interlock's does: the watch names it
        (a field held at 1 T once stayed there as the sample warmed, and the alarm never said)."""
        key = "%s.%s" % (instr, param)
        try:
            inst = self.lab.instrument(instr)
            spec = inst.spec(param)
        except KeyError as e:
            return [self._done(Result(False, "refused", key, message="refused: %s" % e.args[0]), "safe", by)]
        try:
            results = self._cut(inst, spec, self._current(inst, spec))[0]
        except Exception as e:
            results = [Result(False, "error", key, message="%s: instrument error: %s" % (key, e))]
        return [self._done(r, "safe", by) for r in results]

    def _to_safe(self, inst: Instrument, wait: bool, hold: bool = True) -> List[Result]:
        """hold=False: the lab config's hold doesn't apply (a reset goes out only with every drive at safe)."""
        out = []
        for name in inst.card.safe_sequence:
            r = self._safe_one(inst, inst.spec(name), wait, hold)
            if r is not None:
                out.append(r)
        return out

    def holds_on_trip(self, key: str, tripped: Optional[str] = None) -> bool:
        """A drive a guard's trip leaves where it is (the lab owner's decision, 2026-12-23: a trip holds temperature
        and field like a Stop that holds them; Bring to safe still switches the heater off): a set point the
        instrument ramps to by itself in a temperature's or a field's unit, and the switch that applies one (a heater's
        range); a rate stays anyway (_safe_one). Never on the tripped drive's own instrument, nor one the lab config's
        safe_actions sends to safe (safe_actions: {tc.heater_range: safe})."""
        try:
            inst, spec = self.lab.resolve(key)
        except KeyError:
            return False
        if self.lab.config.safe_actions.get(key) == "safe" or (tripped and tripped.split(".")[0] == inst.name):
            return False

        def climate(p: ParamSpec) -> bool:
            return p.ramp == "instrument" and bool(p.readback) and p.unit in CLIMATE_UNITS
        return climate(spec) or any(climate(d) for d in applied_by(inst, spec))

    def hold_after_trip(self, keys: List[str], by: str) -> List[str]:
        """What a trip's clean-up leaves where it is (holds_on_trip), said: a set point stops where its reading is (as
        the lab config's hold does), a switch stays as it is."""
        out, kept = [], []
        for key in keys:
            try:
                inst, spec = self.lab.resolve(key)
                if spec.ramp == "instrument" and spec.readback:
                    r = self._hold(inst, spec, " (a guard's trip holds temperature and field)")
                    if r is not None:
                        out.append(self._done(r, "safe", by).message)
                        continue
                kept.append("%s %s" % (key, spec.show(self._current(inst, spec))))
            except Exception as e:
                out.append("%s: %s" % (key, str(e).splitlines()[0][:120] if str(e) else type(e).__name__))
        if kept:
            out.append("%s stay%s as %s: a guard's trip holds temperature and field (the lab config's safe_actions "
                       "can send them to safe)" % (", ".join(kept), "s" if len(kept) == 1 else "",
                                                   "it is" if len(kept) == 1 else "they are"))
        return out

    @_steadily
    def abort_to_safe(self, keys: List[str], by: str, hold: bool = True) -> List[Result]:
        """After a stop or a failure: these drives go to safe, each instrument's in its card's safe order, or hold
        where the lab config says hold. Nothing here waits for a set point the instrument ramps to by itself (a stop
        must not hang on a cool-down: it is set and ramps there on its own), and one whose safe value no instrument
        reaches (0 K) holds where its reading is instead. A drive's ramp rate stays as it is (_safe_one). hold=False:
        the lab config's hold doesn't apply (an interlock that failed, a person's Bring to safe). Never raises: each
        result says what happened."""
        wanted: Dict[str, List[str]] = {}
        for key in keys:
            instr, _, param = key.partition(".")
            wanted.setdefault(instr, []).append(param)
        return self._side_by_side(list(wanted.items()), lambda instr, params: self._instrument_to_safe(
            instr, params, by, hold), by)

    def _side_by_side(self, jobs: List[Tuple[str, Any]], one: Callable[[str, Any], List[Result]],
                      by: str) -> List[Result]:
        """one(instr, what) for each instrument, each on a thread of its own (no Stop cuts it short: unstoppable, and
        acting as this thread's person), their results in the jobs' order. One instrument's alone: on this thread."""
        if len(jobs) <= 1:
            return [r for instr, what in jobs for r in one(instr, what)]
        who, whose_run = getattr(self._acting, "by", None), getattr(self._acting, "run", None)
        results: Dict[str, List[Result]] = {}

        def run(instr: str, what: Any) -> None:
            with unstoppable(), (self.acting_as(who, whose_run) if who else contextlib.nullcontext()):
                try:
                    results[instr] = one(instr, what)
                except Exception as e:   # one() never raises; this is for what it didn't foresee
                    results[instr] = [self._done(Result(False, "error", instr, message="%s: could not bring it to "
                                                        "safe: %s" % (instr, e)), "safe", by)]
        threads = [threading.Thread(target=run, args=(instr, what), daemon=True, name="kelvin-to-safe-" + instr)
                   for instr, what in jobs]
        for th in threads:
            th.start()
        end = time.monotonic() + SAFE_ALL_S
        for th in threads:
            th.join(max(0.0, end - time.monotonic()))
        out: List[Result] = []
        for instr, _ in jobs:
            done = results.get(instr)
            if done is None:   # past SAFE_ALL_S: said, and left to go on by itself
                done = [self._done(Result(False, "error", instr, message="%s is still on its way to safe after %s"
                                          % (instr, _dur(SAFE_ALL_S))), "safe", by)]
            out += done
        return out

    def _instrument_to_safe(self, instr: str, params: List[str], by: str, hold: bool) -> List[Result]:
        """One instrument's drives to safe, in its card's safe order (abort_to_safe)."""
        from .adapters import BUSES, bus_of
        from .instrument import InstrumentLost
        out: List[Result] = []
        inst = self.lab.instruments.get(instr)
        if inst is None:
            return out
        if not inst.enabled:
            out.append(self._done(Result(False, "error", instr, message="%s is %s, so Kelvin could not bring %s to "
                                         "safe" % (instr, self.lab.away(instr), ", ".join(params))), "safe", by))
            return out
        # one that can't be reached now (its bus hung, its session dead) is said at once, not tried drive by
        # drive: each try would only wait its time again, and the others' safe steps wait behind it
        why = BUSES.text(bus_of(inst.config.address)) or (getattr(inst.backend, "broken", "") and
                                                         "its connection ended (%s)" % inst.backend.broken)
        if why:
            out.append(self._done(Result(False, "error", instr, message="%s can't be reached now (%s), so Kelvin "
                                         "could not bring %s to safe" % (instr, why, ", ".join(params))),
                                  "safe", by))
            return out
        seq = inst.card.safe_sequence
        order = [p for p in seq if p in params] + [p for p in params if p not in seq]
        # on a GPIB bus another instrument's call has wedged (past the time its driver should have answered), each
        # of this one's calls waits a moment behind and its own call the look's give-up, never its whole limit: the
        # bus answers nothing, and Bring to safe once returned 20 s late for it (the others went side by side)
        wedged = self._bus_wedged(inst)
        steady = contextlib.ExitStack()
        if wedged:
            from .instrument import patience
            steady.enter_context(patience(1.0))
        with steady:
            return self._each_to_safe(inst, instr, order, by, hold, out)

    def _bus_wedged(self, inst: Instrument) -> Optional[str]:
        """Another instrument's call on this one's GPIB bus past the time its driver should have answered (a wedged
        adapter), in words; None otherwise."""
        from .adapters import under_way
        from .lab import _gpib
        bus = _gpib(inst)
        if not bus:
            return None
        for other in list(self.lab.instruments.values()):
            if other is inst or not other.enabled or _gpib(other) != bus:
                continue
            now = under_way(other.backend)
            if now is not None and now[2]:
                return "%s's %s has been in the driver on %s for %d s" % (other.name, now[0], bus, now[1])
        return None

    def _each_to_safe(self, inst: Instrument, instr: str, order: List[str], by: str, hold: bool,
                      out: List[Result]) -> List[Result]:
        from .instrument import InstrumentLost
        for k, param in enumerate(order):
            try:
                r = self._safe_one(inst, inst.spec(param), wait=False, hold=hold)
            except Exception as e:
                r = Result(False, "error", "%s.%s" % (instr, param),
                           message="%s.%s: instrument error: %s" % (instr, param, e))
                if isinstance(e, (InstrumentLost, Busy)) and order[k + 1:]:
                    # it doesn't answer, or is held past HELD_S: its other drives would only wait as long again
                    out.append(self._done(r, "safe", by))
                    out.append(self._done(Result(False, "error", instr, message="%s doesn't answer, so Kelvin "
                                                 "could not bring %s to safe either" % (
                                                     instr, ", ".join(order[k + 1:]))), "safe", by))
                    break
            if r is not None:
                out.append(self._done(r, "safe", by))
        return out

    def all_to_safe(self, by: str) -> List[Result]:
        """A person's Bring to safe: every instrument's drives to their safe values, as each card declares them and in
        its safe order, the person's press being the approval (nothing asks, a draft card's included). The lab
        config's hold is for stops, so it doesn't apply here. As after a stop, a set point the instrument ramps to by
        itself is set and not waited for, one no instrument reaches (0 K) holds where its reading is, and a drive's
        rate stays as it is; what moves the sample (stages, positioners) stays where it is. Never raises."""
        keys = ["%s.%s" % (name, p.name) for name, inst in self.lab.instruments.items()
                if not protection.holds_position(inst.card) for p in inst.card.drives if p.set_cmd is not None]
        return self.abort_to_safe(keys, by, hold=False)

    def _safe_one(self, inst: Instrument, spec: ParamSpec, wait: bool, hold: bool = True) -> Optional[Result]:
        """One drive to safe (None: already there, or a rate). Held instead where the lab config says hold, or where a
        set point's safe value can't be reached, waiting or not (Bring tc to safe waited 13 min for 0 K, then raised a
        "may be stuck" alarm). A drive's ramp rate (a magnet's) is never sent to its safe value: it is how fast the
        drive gets back to safe, and a stop that zeroed it froze a magnet at -2.5 T above its interlock."""
        key = "%s.%s" % (inst.name, spec.name)
        if paces(inst.card, spec.name) is not None:
            return None
        if hold and self.lab.config.safe_actions.get(key) == "hold":
            return self._hold(inst, spec, "")
        if _unreachable(spec):
            return self._switched_off_safe(inst, spec) or self._hold(
                inst, spec, " (its safe %s can't be reached)" % spec.show(spec.safe))
        current = self._current(inst, spec)
        if current is not None and spec.distance(current) == 0:
            return self._on_its_way(inst, spec, wait)
        self._sending_safe(key)
        return self._move(inst, spec, current, spec.safe, away=False, wait=wait, how="safe state")

    def _on_its_way(self, inst: Instrument, spec: ParamSpec, wait: bool) -> Optional[Result]:
        """A drive already set to safe whose reading isn't there yet (Place.lagging: a field still ramping down): waited
        for when its to-safe waits (a reset once went out while the field was at 1.5 T, its set point at 0 T), else said
        (Bring to safe's account once had nothing of it, and lab_status called the field away). None: it is there."""
        key = "%s.%s" % (inst.name, spec.name)
        where = self.place(inst, spec)
        if not where.lagging():
            return None
        there = where.words().split(", ", 1)[-1] + (" now" if where.known else "")
        stuck = self._no_rate(inst, spec)
        if stuck:   # held up by a rate of 0, it never gets there: said, never "on its way", nor waited for (a reset
            # waited for a field that couldn't move, and the interlock's refusal said to wait: review of 0.3.61)
            return Result(not wait, "no-change" if not wait else "refused", key, value=spec.safe, before=spec.safe,
                          message="%s already set to %s, its safe value, but %s (%s)" % (
                              key, spec.show(spec.safe), stuck, there))
        if wait and not where.unread:
            stop = self._wait(inst, spec, where.reading, spec.safe, watch=False, gen=self._stop_gen)
            if stop is not None:
                return stop
            return Result(True, "set", key, value=spec.safe, before=spec.safe, message="%s.%s reached %s (%s was "
                          "already set there)" % (inst.name, spec.readback, spec.show(spec.safe), key))
        return Result(True, "no-change", key, value=spec.safe, before=spec.safe, message=(
            "%s already set to %s, its safe value, and on its way there (%s)" % (key, spec.show(spec.safe), there)))

    def _switched_off_safe(self, inst: Instrument, spec: ParamSpec) -> Optional[Result]:
        """A set point whose safe value no instrument reaches (0 K), whose switch is off (as read: Bring to safe and a
        stop switch a heater off first): set to that safe value, which it then acts on nothing at, and, switched on,
        warms nothing at; nothing waits for it to get there. Left at the sample's temperature, it was at safe only
        until the sample cooled: then set away for the heater to warm it back, a second Bring to safe needed (Sam's
        30 K; review of 0.3.63). None: its switch is on or not known, or the safe value is outside its limits (held)."""
        switch = switch_of(inst.card, spec)
        if switch is None:
            return None
        lim = inst.limits(spec.name)
        if lim is not None and not lim[0] <= spec.safe <= lim[1]:
            return None
        key = "%s.%s" % (inst.name, spec.name)
        with self._drive_lock(key):   # as _hold: one step against a to-safe at the same moment
            state = self._current(inst, switch)
            if state is None or switch.distance(state) != 0:
                return None
            target = inst.read(spec.name)
            if spec.distance(target) == 0:
                return None
            inst.write(spec.name, spec.safe)
        return Result(True, "set", key, value=spec.safe, before=target, message=(
            "%s %s → %s (safe state: %s.%s is %s, so it heats nothing now nor when that goes on; nothing waits for it "
            "to get there)" % (key, spec.show(target), spec.show(spec.safe), inst.name, switch.name,
                               switch.show(state))))

    def _hold(self, inst: Instrument, spec: ParamSpec, why: str) -> Optional[Result]:
        """A set point the instrument ramps to by itself stays where its reading is: the ramp stops there. One already
        sent to safe (an interlock that failed) goes on there: holding it would take it away from safe again. The look
        and the write are one step against a to-safe at the same moment (_holding)."""
        if spec.ramp != "instrument" or not spec.readback:
            return None
        key = "%s.%s" % (inst.name, spec.name)
        actual = inst.read(spec.readback)
        with self._drive_lock(key):   # this drive's own: another drive's way to safe never waits for it
            target = inst.read(spec.name)
            if spec.distance(target) == 0 and not _unreachable(spec):   # sent to safe already: on its way, said
                return self._on_its_way(inst, spec, wait=False)
            if abs(target - actual) <= spec.tol or spec.distance(target) == 0:
                return None
            if _unreachable(spec) and target <= actual + spec.tol:
                # at or below where the sample is, with its switch off (Bring to safe switches a heater off first):
                # it acts on nothing, and switched on it would warm nothing: left as the person set it (a 1.6 K set
                # point nobody touched moved to 1.679 K: Lucas, 2026-12-23). One above is held where the sample is
                switch = switch_of(inst.card, spec)
                state = self._current(inst, switch) if switch is not None else None
                if switch is not None and state is not None and switch.distance(state) == 0:
                    return None
            inst.write(spec.name, actual)
        return Result(True, "held", key, value=actual, message="%s held at %s%s" % (key, spec.show(actual), why))

    def _prefix(self, spec: ParamSpec) -> Template:
        t = self._prefixes.get(id(spec))
        if t is None:
            t = self._prefixes[id(spec)] = spec.family()
        return t

    def _raw_query_problem(self, inst: Instrument, cmd: str) -> Optional[Tuple[str, str]]:
        """A raw query, as the card's own reading of it would be asked: ("refused", why) while that reading may not be
        asked (its read_when switch is off: a Keithley 2400's :READ? switches its output on, so get_value asks it only
        while the output is on; a raw one once put a level approved as dark on the sample, hands on it or not);
        ("ask", what) for a query its card doesn't list that measures (READ?, MEASure...?, *TST?) on an instrument
        with drives: measuring can switch an output on. Any other query only reads a state back (SOUR:FUNC?): free, as
        ever. None: it may go."""
        card = inst.card
        reading = next((s for s in card.params.values() if s.get_cmd is not None and s.get_cmd.match(cmd) is not None),
                       None)
        if reading is not None:
            if reading.read_when is not None:
                switch = "%s.%s" % (inst.name, reading.read_when)
                hands = self._hands_problem(switch)
                if hands:
                    return "refused", "%r not sent; %s" % (cmd, hands)
                if not inst.read(reading.read_when):
                    return "refused", ("%r not sent: %s.%s is read only while %s is on (asking it switches it on), and "
                                       "it is off" % (cmd, inst.name, reading.name, switch))
            return None
        if _REPORTS.match(cmd) or (card.error_query is not None and card.error_query.match(cmd) is not None):
            return None
        if card.drives and _MEASURES.match(cmd):   # simulated too, as an unlisted command: a rehearsal is the lab
            hands = self._hands_problem(inst.name)
            if hands:
                return "refused", "%r not sent; %s" % (cmd, hands)
            return "ask", ("%s: the query %r isn't on its card, and %s has drives: a query can do more than read (a "
                           "source's :READ? or :MEASure? switches its output on)" % (inst.name, cmd, inst.name))
        return None

    def _raw_refusal(self, inst: Instrument, cmd: str) -> Optional[str]:
        """Why one part of a raw chain would be refused, found before anything of the chain goes (blocked, a limit, an
        interlock, hands on the sample, a query that may not be asked now); None when nothing says so yet. What a person
        decides, and what only the instrument's answer shows, are each part's own as it goes (_raw_one)."""
        card = inst.card
        if any(b.match(cmd) is not None for b in card.blocked) or _restricted(cmd) == "calibration":
            return "%r is blocked on %s (firmware/calibration class)" % (cmd, inst.name)
        if is_query(cmd, bool(card.connection.get("enq"))):
            problem = self._raw_query_problem(inst, cmd)
            return problem[1] if problem is not None and problem[0] == "refused" else None
        for spec in card.setters:
            text = spec.set_cmd.match(cmd)
            if text is None:
                continue
            try:
                value = spec.coerce(spec.from_wire(text))
            except ValueError as e:
                return str(e)
            problem = self._limit_problem(inst, spec, value) or self._breaks_interlock(inst, spec, value)
            current = self._current(inst, spec)
            if not problem and spec.is_drive and spec.distance(value) > 0 and not (
                    current is not None and (_same(spec, current, value) or _toward_safe(spec, current, value))):
                problem = self._away_problem(inst, spec)
            return problem
        if any(r.match(cmd) is not None for r in card.reset):
            return self._held_still(inst, inst.name) or self._reset_held(inst, cmd) or self._reset_unsafe(inst, cmd)
        held = None if _HARMLESS.match(cmd) else self._held_still(inst, inst.name)
        if held or any(len(a.send) == 1 and a.send[0].strip().lower() == cmd.strip().lower()
                       for a in card.actions.values()):
            return held   # the card's own action: act's checks, as it goes
        restricted = _restricted(cmd)
        for spec in card.drives:   # a drive's family: what refuses it (_raw_drive_family)
            if spec.set_cmd is not None and self._prefix(spec).match(cmd) is not None:
                hands = self._hands_problem("%s.%s" % (inst.name, spec.name))
                if hands or restricted:
                    return hands or _RESTRICTED_WHY % (cmd, RESTRICTED[restricted], inst.name)
                refused, words = self._raw_family_words(inst, spec, cmd)
                return words if refused else None
        if restricted:
            return _RESTRICTED_WHY % (cmd, RESTRICTED[restricted], inst.name)
        if card.drives and not _HARMLESS.match(cmd) or card.status == "draft" and not inst.simulated:
            return self._hands_problem(inst.name) or (self._unlisted_locks(inst, cmd)[0] if card.drives and not
                                                      _HARMLESS.match(cmd) else None)
        return None

    def _chain_approved(self, grant: Tuple[Any, ...], spec: Optional[ParamSpec] = None) -> bool:
        """Did the card of the raw chain this thread is sending approve this part: ("set", key, value), or ("raw",
        command)?"""
        for g in getattr(self._chain, "ok", None) or []:
            if g[0] != grant[0] or g[1] != grant[1]:
                continue
            if g[0] == "raw" or spec is not None and _same(spec, g[2], grant[2]):
                return True
        return False

    def _chain_asks(self, inst: Instrument, parts: List[str]) -> List[Optional[Tuple[str, Tuple[Any, ...]]]]:
        """For each part of a raw chain, in order: None, or as it would ask a person as it goes, its line on the
        chain's card and what the chain's yes covers of it (("set", key, value), or ("raw", part)). Judged from the
        instrument as it is now and the parts before; a part this misses asks as it goes, as any part did."""
        out: List[Optional[Tuple[str, Tuple[Any, ...]]]] = []
        now: Dict[str, Any] = {}
        for part in parts:
            try:
                out.append(self._raw_asks(inst, part, now))
            except Exception:
                out.append(None)
        return out

    def _raw_asks(self, inst: Instrument, cmd: str, now: Dict[str, Any]) -> Optional[Tuple[str, Tuple[Any, ...]]]:
        """Would this part of a chain ask a person (_raw_one, _set)? Its card's line and what a yes covers, or None.
        now: what the parts before set, by key. Auto mode's own yes, which it may give as the part goes, is left to
        it."""
        card = inst.card
        if any(b.match(cmd) is not None for b in card.blocked) or _restricted(cmd) == "calibration":
            return None
        if is_query(cmd, bool(card.connection.get("enq"))):
            problem = self._raw_query_problem(inst, cmd)
            return (problem[1], ("raw", cmd)) if problem is not None and problem[0] == "ask" else None
        for spec in card.setters:
            text = spec.set_cmd.match(cmd)
            if text is None:
                continue
            key = "%s.%s" % (inst.name, spec.name)
            target = spec.coerce(spec.from_wire(text))
            current = now[key] if key in now else self._current(inst, spec)
            before = dict(now)
            now[key] = target
            with self.as_left(before):
                return self._raw_part_asks(inst, spec, key, current, target)
        return self._raw_other_asks(inst, cmd)

    def _raw_part_asks(self, inst: Instrument, spec: ParamSpec, key: str, current: Any,
                       target: Any) -> Optional[Tuple[str, Tuple[Any, ...]]]:
        """_raw_asks for a part that sets key, judged in the state the parts before leave (as_left)."""
        unsure = self.unsure(inst)
        if _same(spec, current, target) or self._covered(inst, spec, target, envelope=not unsure):
            return None
        freezing = self._freezes(inst, spec, target)
        opened = self.alarm_open(inst, spec) if spec.is_drive else None
        auto = False
        if not freezing:
            if not spec.is_drive or current is not None and _toward_safe(spec, current, target):
                if not self._draft(inst):
                    return None
            elif current is None and spec.distance(target) == 0:
                return None
            elif self._auto_decision(inst, spec, target, unsure=unsure, opened=opened)[0]:
                auto = True   # auto mode's one decision, as the part alone would get it (_set): marked so (raw)
        # the same change alone's lines (_change_lines): what a shutter lets reach the sample, with its guard and
        # the field's interlock, once went unsaid on a chain's card (review of 0.3.63)
        bits = self._change_lines(inst, spec, current, target, self._sets_off(inst, spec, target), opened,
                                  self._outside_envelope(inst, spec, key, unsure or opened, target=target))
        bits[1:1] = [freezing] if freezing else []
        bits += ["Kelvin isn't sure about %s: %s" % (inst.name, unsure)] if unsure else []
        return ("; ".join(bits), ("set", key, target)) + ((AUTO_PART,) if auto else ())

    def _raw_other_asks(self, inst: Instrument, cmd: str) -> Optional[Tuple[str, Tuple[Any, ...]]]:
        """_raw_asks for a part no setter of the card reads."""
        card = inst.card
        if any(len(a.send) == 1 and a.send[0].strip().lower() == cmd.strip().lower() for a in card.actions.values()) \
                or any(r.match(cmd) is not None for r in card.reset):
            return None   # the card's own action asks itself, as it goes; a reset brings the drives to safe first
        restricted = _restricted(cmd)
        for spec in card.drives:
            if spec.set_cmd is not None and self._prefix(spec).match(cmd) is not None:
                if restricted:
                    return None
                refused, words = self._raw_family_words(inst, spec, cmd)
                return None if refused else (words, ("raw", cmd))
        if restricted:
            return None
        if card.status == "draft" and not inst.simulated:
            return "%s: %r is not on the (draft) card, so it can't be classified" % (inst.name, cmd), ("raw", cmd)
        if card.drives and not _HARMLESS.match(cmd):
            return "; ".join(["%s: %r is not on its card, so Kelvin can't tell what it does; %s has drives that reach "
                              "the sample (%s)" % (inst.name, cmd, inst.name, ", ".join(s.name for s in card.drives))]
                             + self._unlisted_locks(inst, cmd)[1]), ("raw", cmd)
        return None

    def _unlisted_locks(self, inst: Instrument, cmd: str) -> Tuple[Optional[str], List[str]]:
        """A raw command its card doesn't list, on an instrument with an interlocked drive: Kelvin can't tell whether it
        moves that drive. (why it is refused: an interlock that fails now, or can't be read; else None, and each
        interlock with its reading now, for its card). 'FIELD:TARGET:PERSISTENT 1.0' was refused as the field's family
        while 'CONF:CURR:TARG 40;RAMP' only asked, its card silent on the interlock failing at 18.9 K (Sam,
        2026-12-23)."""
        lines: List[str] = []
        for lock in self.lab.config.interlocks:
            if lock.drive.split(".")[0] != inst.name:
                continue
            try:
                broken = interlock_problem(self.lab, lock)
            except Exception as e:
                broken = ", but %s can't be read (%s)" % (lock.require.key, e)
            if broken:
                return ("%r isn't on %s's card, so Kelvin can't tell whether it moves %s, and its interlock fails now "
                        "(needs %s%s): it isn't sent" % (cmd, inst.name, lock.drive, lock.require.text, broken)), []
            lines += ["%s's interlock %s; Kelvin can't check this command against it" % (
                lock.drive, t[len("interlock: "):]) for t in self._interlock_text(lock.drive)]
        for lock in self.lab.config.interlocks:   # another drive's interlock that reads this instrument: that drive,
            # where it is and the condition now (an off-card 'MOUT 1,100' to tc asked with the field at 1 T, its card
            # silent on magnet.B's interlock on tc.T_sample: Sam, F143, Q133)
            if lock.drive.split(".")[0] == inst.name or lock.require.key.split(".")[0] != inst.name:
                continue
            where = self._place_of(lock.drive)
            if where is not None and not where.away():
                continue
            try:
                now = shown_against(self.lab.resolve(lock.require.key)[1], lock.require.check(self.lab.read)[1],
                                    lock.require.value)
            except Exception:
                now = "?"
            lines.append("%s is %s, and its interlock needs %s (now %s): Kelvin can't tell whether %r changes %s; "
                         "should it fail, the monitor brings %s to safe" % (
                             lock.drive, where.words() if where is not None else "where Kelvin can't read it",
                             lock.require.text, now, cmd, lock.require.key, lock.drive))
        return None, lines

    def _reset_unsafe(self, inst: Instrument, cmd: str) -> Optional[str]:
        """Why a reset can't go now that only moves toward safe may (toward_safe_only, a Stop since the work began), or
        None: a reset brings the drives to safe, then may set one to its power-on value, away from safe, and nobody is
        asked. An instrument with no drives still resets."""
        why = self._only_safe()
        if not why or not inst.card.drives:
            return None
        return ("%r not sent: only moves toward safe go now (%s), and a reset can set a drive of %s to its power-on "
                "value, away from safe" % (cmd, why, inst.name))

    def _reset_held(self, inst: Instrument, cmd: str) -> Optional[str]:
        """Why a reset can't go under Hands on the sample, or None. Every drive stays where the lock left it: a source's
        at safe (an SMU's *RST once set its compliance from the lock's 1 nA back to its power-on 100 µA), a temperature
        or a field as it is (a *RST took a held field from 500 mT to 0 T), and a reset can't promise either. An
        instrument with no drives (a meter, a counter, a camera) still resets: Kelvin reads and measures under the
        lock."""
        hands = getattr(self.lab, "hands_on", None)
        if not hands or not inst.card.drives:
            return None
        who = words.hands_held(hands)
        if protection.applies_to_sample(inst.card):
            why = "so every drive of %s stays at safe, and a reset could set one away from it (to its power-on value)" \
                % inst.name
        else:
            why = "so %s stays as it is, and a reset would move it" % inst.name
        return "%r not sent: %s, %s; first %s" % (cmd, who, why, self._unlock())

    def _raw_one(self, inst: Instrument, cmd: str) -> Result:
        card = inst.card
        target = "%s: %s" % (inst.name, cmd)

        def done(res: Result, **extra: Any) -> Result:
            return self._done(res, "raw", None, command=cmd, instrument=inst.name, **extra)

        def refused(why: str) -> Result:
            return done(Result(False, "refused", target, message="refused: " + why))

        def asked(item: str) -> Result:
            if self._chain_approved(("raw", cmd)):
                return self._send(inst, cmd, target, done, "approved on its chain's card")
            request = ApprovalRequest("Send raw command?", self._why_first() + [item])
            if not self.ask(request):
                note = " (%s)" % request.note if request.note else ""
                return done(Result(False, "declined", target, message="declined: %r not sent%s" % (cmd, note)))
            return self._send(inst, cmd, target, done, "approved")

        try:
            for b in card.blocked:
                if b.match(cmd) is not None:
                    return refused("%r is blocked on %s (firmware/calibration class)" % (cmd, inst.name))
            if _restricted(cmd) == "calibration":   # *CAL? is a query that calibrates
                return refused("%r is blocked on %s (firmware/calibration class)" % (cmd, inst.name))
            if is_query(cmd, bool(card.connection.get("enq"))):
                problem = self._raw_query_problem(inst, cmd)
                if problem is not None and problem[0] == "refused":
                    return refused(problem[1])
                if problem is not None and not self._chain_approved(("raw", cmd)):   # not on its card: a person
                    # decides, and the reply is theirs
                    request = ApprovalRequest("Send raw query?", self._why_first() + [problem[1]])
                    if not self.ask(request):
                        note = " (%s)" % request.note if request.note else ""
                        return done(Result(False, "declined", target, message="declined: %r not sent%s" % (cmd, note)))
                resp = inst.query_raw(cmd).strip()
                shown = resp if len(resp) <= 80 else resp[:77] + "..."
                return done(Result(True, "read", target, value=resp, message="%s %s → %s" % (inst.name, cmd, shown)))
            for spec in card.setters:
                text = spec.set_cmd.match(cmd)
                if text is None:
                    continue
                try:
                    value = spec.from_wire(text)
                except ValueError as e:
                    return refused(str(e))
                was = getattr(self._raw_said, "said", None)
                self._raw_said.said = ("%s.%s" % (inst.name, spec.name), cmd)   # its record says the command (_done)
                try:
                    res = self._set(inst.name, spec.name, value, True, self._who())
                finally:
                    self._raw_said.said = was
                res.message = "raw %r → %s" % (cmd, res.message)
                return res
            for name, action in card.actions.items():   # the card's own named command: as do_action sends it
                if len(action.send) == 1 and action.send[0].strip().lower() == cmd.strip().lower():
                    return self.act(inst.name, name)
            held = None if _HARMLESS.match(cmd) else self._held_still(inst, inst.name)
            if held:   # a stage or positioner with hands on the sample: no move, reset or unknown command reaches it
                return refused("%r not sent; %s" % (cmd, held))
            for r in card.reset:
                if r.match(cmd) is not None:
                    held = self._reset_held(inst, cmd) or self._reset_unsafe(inst, cmd)
                    if held:
                        return refused(held)
                    # every drive to safe first, the lab config's hold too (that is for stops: a field held at 1 T
                    # went into a reset); only a set point no instrument reaches (0 K) stays where its reading is
                    prep = self._to_safe(inst, wait=True, hold=False)
                    bad = [p for p in prep if not p.ok or (p.action == "held"
                                                           and not _unreachable(inst.spec(p.target.split(".", 1)[1])))]
                    if bad:
                        return done(Result(False, bad[0].action, target, message="not sent: " + bad[0].message))
                    moved = [p.message for p in prep if p.ok and p.action not in ("no-change", "held")]
                    after = self._settings_now(inst)
                    inst.write_raw(cmd)
                    # what it moved and changed, in its record too (a reset once said only "drives brought to safe"
                    # of a field at 500 mT, and its rate went from 0.5 to 0.2 T/min unsaid)
                    now = self._settings_now(inst)
                    changed = ["%s.%s %s → %s" % (inst.name, n, inst.spec(n).show(after[n]), inst.spec(n).show(v))
                               for n, v in now.items() if n in after and not _same(inst.spec(n), after[n], v)]
                    return done(Result(True, "sent", target, message="%s: drives brought to safe%s, then sent %r%s" % (
                        inst.name, " (%s)" % "; ".join(moved) if moved else "", cmd,
                        "; it changed %s" % ", ".join(changed) if changed else "")))
            restricted = _restricted(cmd)
            for spec in card.drives:
                if spec.set_cmd is not None and self._prefix(spec).match(cmd) is not None:
                    key = "%s.%s" % (inst.name, spec.name)
                    hands = self._hands_problem(key)
                    if hands:
                        return refused("%r not sent; %s" % (cmd, hands))
                    if restricted:
                        return refused(_RESTRICTED_WHY % (cmd, RESTRICTED[restricted], inst.name))
                    return self._raw_drive_family(inst, spec, cmd, refused, asked)
            if restricted:
                return refused(_RESTRICTED_WHY % (cmd, RESTRICTED[restricted], inst.name))
            if card.status == "draft" and not inst.simulated:
                hands = self._hands_problem(inst.name)
                if hands:
                    return refused("%r not sent; %s" % (cmd, hands))
                locked, locks = self._unlisted_locks(inst, cmd)
                if locked:
                    return refused(locked)
                return asked("; ".join(["%s: %r is not on the (draft) card, so it can't be classified" % (inst.name, cmd)]
                                       + locks))
            if card.drives and not _HARMLESS.match(cmd):   # it could reach the sample: a person decides
                hands = self._hands_problem(inst.name)
                if hands:
                    return refused("%r not sent; %s" % (cmd, hands))
                locked, locks = self._unlisted_locks(inst, cmd)
                if locked:
                    return refused(locked)
                return asked("; ".join(["%s: %r is not on its card, so Kelvin can't tell what it does; %s has drives "
                                        "that reach the sample (%s)" % (inst.name, cmd, inst.name,
                                                                         ", ".join(s.name for s in card.drives))]
                                       + locks))
            return self._send(inst, cmd, target, done, None, unmatched=True)
        except Exception as e:
            return done(Result(False, "error", target, message="%s: instrument error: %s" % (inst.name, e)))

    def _settings_now(self, inst: Instrument) -> Dict[str, Any]:
        """Its drives and how they are applied (a rate, a range, a current limit), as they are now, for what a reset
        changed; one that can't be read is left out."""
        out: Dict[str, Any] = {}
        hows = {n for p in inst.card.drives for n in (p.rate_param, p.range_param, p.autorange_param, p.current_limit)
                if n}
        for spec in inst.card.params.values():
            if (spec.is_drive or spec.name in hows) and spec.type not in ("str", "trace", "image"):
                try:
                    value = self._current(inst, spec)
                except Exception:
                    continue
                if value is not None:
                    out[spec.name] = value
        return out

    def _raw_drive_family(self, inst: Instrument, spec: ParamSpec, cmd: str, refused: Any, asked: Any) -> Result:
        """A raw command in a drive's family that isn't its plain setting (a sweep's stop value, a mode): Kelvin can't
        be sure what it applies. Refused on a drive with an interlock (the interlock can't be checked against it), or
        when the number it carries is beyond the drive's limits; otherwise a person sees that number against the
        limits, and decides."""
        no, words = self._raw_family_words(inst, spec, cmd)
        return refused(words) if no else asked(words)

    def _raw_family_words(self, inst: Instrument, spec: ParamSpec, cmd: str) -> Tuple[bool, str]:
        """(True, why it is refused), or (False, its card's line), for a raw command in a drive's family
        (_raw_drive_family; a chain's checks before any part goes)."""
        key = "%s.%s" % (inst.name, spec.name)
        locks = [lk.require.text for lk in self.lab.config.interlocks if lk.drive == key]
        if locks:
            return True, ("%r touches drive %s, which an interlock guards (%s): only its plain setting can be checked "
                          "against it, so it isn't sent" % (cmd, key, "; ".join(locks)))
        problem = self._away_problem(inst, spec)
        if problem:
            return True, "%r not sent; %s" % (cmd, problem)
        bits = ["%s: %r touches drive %s but is not a plain %s setting" % (inst.name, cmd, spec.name, spec.name)]
        lim = inst.limits(spec.name) if spec.numeric else None
        numbers, unread = _numbers_in(cmd, spec.unit)   # each of a list's values, 0.5kV as 500 V
        unit = " " + spec.unit if spec.unit else ""
        if lim is not None and numbers:
            beyond = [n for n in numbers if not lim[0] <= n <= lim[1]]
            if beyond:   # as every limit refusal writes it (units.outside), in the limits' unit as the command is
                return True, "%r carries %s%s, beyond %s's limits %s" % (cmd, outside(beyond[0], lim)[0], unit, key,
                                                                         limits_text(lim, spec.unit))
            bits.append("it carries %s%s, within %s's limits %s (now %s)" % (
                ", ".join(num(n, None) for n in numbers), unit, key, limits_text(lim, spec.unit),
                spec.show(self._current(inst, spec))))
        else:
            bits.append("Kelvin finds no value in it to check against %s's limits" % key)
        if unread:
            bits.append("Kelvin can't read %s in it as a value" % ", ".join(repr(u) for u in unread[:3]))
        g = self._guard_text(inst, spec)
        if g:
            bits.append("guards are not watched for it (%s)" % g)
        return False, "; ".join(bits)

    def _send(self, inst: Instrument, cmd: str, target: str, done: Any, how: Optional[str], **extra: Any) -> Result:
        stale, standing = self._drain(inst)
        inst.write_raw(cmd)
        err = self._new_error(inst, stale, standing)
        if err:
            return done(Result(False, "error", target, message="%s: sent %r, instrument reported %s" % (inst.name, cmd, err)), **extra)
        return done(Result(True, "sent", target, message="%s: sent %r%s" % (inst.name, cmd, " (%s)" % how if how else "")), **extra)
