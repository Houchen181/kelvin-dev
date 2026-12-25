"""The human side: a local web page where a person approves or declines.

There is no MCP tool for answering approvals; answers come only from this
page. The page is served on 127.0.0.1 and every API call needs a random
access key that is put in the page URL's #fragment (never sent to the
model through any tool).

Limit: this keeps the model from approving its own requests through its
tools. An agent that also has a shell on the lab PC could still reach the
page; in deployment the lab runtime runs where the agent has no shell.
"""
from __future__ import annotations

import hmac
import json
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Deque, Dict, Iterable, List, Optional, Set, Tuple

from ..gate import ApprovalRequest, Approver, brief_card

UI_HTML = (Path(__file__).parent / "ui.html").read_bytes()
MAX_BODY = 16 * 1024


def _minutes(seconds: float) -> str:
    return "%.0f s" % seconds if seconds < 90 else "%.0f min" % (seconds / 60)


AI = "Kelvin's AI"   # how records name the model working through Kelvin's tools (the gate's operator "agent")
AI_STOP = AI + " at a person's request"   # a Stop through stop_run: the gate's stop_reason, said with what it stopped
REQUESTED_STOPS = ("stop requested", "stopped by " + AI_STOP)   # a run's reason (gate.stop_words) for a stop a person
# asked for: their own Stop, or Kelvin's AI's at their request (stop_run)
_ACTOR = re.compile(r"(?<![\w.:/-])(agent|human|kelvin)(?![\w.:/-])")
_ACTOR_WORDS = {"agent": AI, "human": "a person", "kelvin": "Kelvin"}
_QUOTED = re.compile(r"(“[^”]*”|\"[^\"]*\")")   # a chat's title, as a portal chat's by names it: never reworded
_KELVIN_AI = re.compile(r"\b[Kk]elvin \(agent\)")   # the config history's "Kelvin (agent)": Kelvin's AI
_DRIVE_LINE = re.compile(r"^[A-Za-z_][\w-]*\.[\w.\[\]-]+: now ")


def actor_text(by: Any, account: Any = None) -> str:
    """Who did something, as the record's `by` names them, in words people read: the one rule every record and view
    says who by. The internal operator name "agent" is Kelvin's AI; "human" is the person: by their account when one
    was signed in (the record keeps it beside by: "human (portal)" with account Ada is "Ada (portal)"), else "a person"
    ("a person (portal)"; "queue (started by agent)": "queue (started by Kelvin's AI)"). A plan's or a script's own
    name, and a chat's title in quotes ('agent (in “Ask the agent”)'), are never touched. Records keep `by` as it is:
    only what people read says it so (Adeyemi's records read 'approved; asked by agent', and her auto mode, mount and
    unlock 'a person (portal)' while she was signed in: 2026-12-23)."""
    text = str(by or "").strip()
    if not text:
        return "?"
    if text.startswith(("plan:", "script:", "abort:")):
        return text
    person = " ".join(str(account or "").split())
    said = dict(_ACTOR_WORDS, human=person) if person else _ACTOR_WORDS
    return "".join(part if n % 2 else _ACTOR.sub(lambda m: said[m.group(1)], _KELVIN_AI.sub(AI, part))
                   for n, part in enumerate(_QUOTED.split(text)))


def event_actor(e: Dict[str, Any]) -> str:
    """Who did what an event of the lab's record says, in words (actor_text with the account the record kept)."""
    return actor_text(e.get("by"), e.get("account"))


def names_account(e: Dict[str, Any]) -> bool:
    """Whether an event's own words name the signed-in person already (a person's act, with their account): a view
    adds no "[Ada]" before "Ada (portal): ..." then."""
    from ..eventlog import by_person
    return bool(e.get("account")) and by_person(e.get("by"))


def done_by(by: Any, account: Any = None, ai: Any = None) -> str:
    """Who did something, in words, with the signed-in person it was done for: "Ada" (a person's own), "Kelvin's AI
    for Ada", "Kelvin's AI", "a person (portal)"; ai: the AI the record kept with it (its model: ai_text). A sample's
    page read "mounted by agent", a fit's stamp "kept by agent for ada" (2026-12-23)."""
    said = actor_text(by)
    if said == AI and ai:
        said = ai_text(ai)
    if not account:
        return said
    return str(account) if said == "?" or said.startswith("a person") else "%s for %s" % (said, account)


MCP_AGENT = "an agent over MCP"   # the AI kelvin-mcp's other clients are, as the record keeps it (its model unknown)


def ai_text(ai: Any) -> str:
    """The AI a record kept (its {model, chat}), in words: "Kelvin's AI", with its model where Kelvin knows it
    ("Kelvin's AI (claude-sonnet-4)"); an agent over MCP is Kelvin's AI too, whose model Kelvin doesn't know. The one
    name every record gives it: the notebook said "by Kelvin (an agent over MCP)" above versions "by Kelvin's AI for Mei
    Chen", and the crate named it "#ai-an agent over MCP" beside provenance's "Kelvin's AI" (round 5, F035, F270)."""
    model = str(ai.get("model") or "") if isinstance(ai, dict) else ""
    return AI if not model or model == MCP_AGENT else "%s (%s)" % (AI, model)


def stop_said(gate: Any) -> str:
    """Who or what made the gate's latest stop, in words for what it stopped ("<it> before it started"): the words the
    runtime that made it kept with its count (LabRuntime.abort, as gate.said_stop: "Ada pressed Stop", "Kelvin's AI
    stopped the lab at a person's request", "Kelvin's AI skipped the item that was running"), else the gate's own: "it
    was stopped by the interlock on magnet.B" (a watch, an interlock: monitor.py), or a person's Stop (no why). The one
    place a reply, a queue's mark, a wait, a rehearsal or a VI's check says who stopped: stop_run's Stop once marked a
    queue's script "a person pressed Stop", and a skip named whoever had pressed Stop hours before (2026-12-23)."""
    gen, said = getattr(gate, "said_stop", None) or (None, "")
    if gen == gate.stop_generation and said:
        return said
    why = getattr(gate, "stop_reason", "")
    return "it was stopped by %s" % why if why else "a person pressed Stop"


def requested_stop(reason: Any) -> bool:
    """A run stopped because a person asked: their Stop, or Kelvin's AI's stop_run at their request. Its next step is
    never "fix the cause and rerun" (a stop through stop_run once was: 2026-12-23)."""
    return str(reason or "") in REQUESTED_STOPS


def asked_by(e: Dict[str, Any]) -> str:
    """Who asked a card, from its "ask" event: "asked by Kelvin's AI", "asked by Ada (portal)"."""
    return "asked by %s" % event_actor(e)


REASON_MAX = 500   # characters of a person's reason kept with their answer
# a person's answer as a card's note keeps it (WebApprover.approve): "approved by Ada (portal) at 10:17:07", then what
# they fix first ("; to fix it first: …, then ask again") and their reason ('; reason: “…”'), each only when given
_NOTE = re.compile(r"^(approved|declined) by (.+?) at (\d\d:\d\d(?::\d\d)?)(.*)$", re.S)
_REASON = re.compile(r"; reason: “(.*)”$", re.S)


def reason_text(reason: Any) -> str:
    """A person's reason for their answer, as the record keeps it: one line, at most REASON_MAX characters ("" for
    none). Hana's and Prof. Adeyemi's reasons for a decline were kept nowhere (2026-12-23)."""
    text = " ".join(str(reason or "").split()).replace("“", "\"").replace("”", "\"")
    return text if len(text) <= REASON_MAX else text[:REASON_MAX - 1].rstrip() + "…"


def note_parts(note: Any) -> Optional[Tuple[str, str, str, str]]:
    """A person's answer read back from a card's note: (approved or declined, who, at, the rest: what they fix first
    and their reason), or None for a note that isn't one (auto mode's, a timeout's, a Stop's). The one reader of a
    note: a reason may say " at " too."""
    m = _NOTE.match(str(note or ""))
    return (m.group(1), m.group(2), m.group(3), m.group(4)) if m else None


def note_reason(note: Any) -> str:
    """The reason a person gave with their answer, as its note keeps it ("" for none)."""
    m = _REASON.search(str(note or ""))
    return m.group(1) if m else ""


def card_drives(request: Any) -> List[str]:
    """What a card's yes allowed, as it said it: each drive line of the card (a run's, a script's, the queue's:
    "smu.V: now 0 V, the script uses 0 … 2 V, as asked (drives)"), up to its ramp, guard and the rest. A script's
    provenance once said "approved" with none of the range it covered (Alex, 2026-12-23)."""
    lines = str(request or "").splitlines()[1:]
    out = []
    for line in lines:
        item = line[4:] if line.startswith("  - ") else line.strip()
        if _DRIVE_LINE.match(item):
            out.append(item.split("; ")[0])
    return out


def allowed_text(e: Dict[str, Any]) -> str:
    """What an approved card allowed, after its record line: "; it allowed smu.V: now 0 V, plan uses 0 … 500 mV | ..."
    ("" for a decline, or a card whose title or change says it all: a drive change). Provenance and the digest say
    it alike: the digest once listed a run's approval by its title alone (2026-12-23)."""
    from ..gate import card_said
    if not str(e.get("answer") or "").endswith("approved") or not e.get("request"):
        return ""
    _, item = card_said(e.get("request"))
    drives = [] if item else card_drives(e.get("request"))
    return "; it allowed " + " | ".join(drives) if drives else ""


def who_text(who: Dict[str, Any]) -> str:
    """A person who answered, in words: their account (when people sign in) and where they answered from, e.g.
    "Ada (phone Pixel 7)" or "a person (portal)"; with roles, who confirmed a trainee's yes: "Ada (portal) with
    Ben (operator)" or "... with the lab owner's PIN", or a procedure the owner pre-approved: "Cy (portal), pre-approved
    by Ada (procedure p v1)" (it read "with None (operator)": round 7)."""
    where = ", ".join(str(x) for x in (who.get("channel"), who.get("device")) if x)
    text = "%s%s" % (who.get("account") or "a person", " (%s)" % where if where else "")
    vouched = who.get("vouched")
    if isinstance(vouched, dict) and vouched.get("sop"):
        text += ", pre-approved by %s (procedure %s)" % (vouched.get("by") or "the lab owner", vouched["sop"])
    elif isinstance(vouched, dict):
        text += " with %s" % ("the lab owner's PIN" if vouched.get("pin") else "%s (%s)" % (
            vouched.get("account"), vouched.get("role") or "operator"))
    return text


def who_account(words: Any) -> Optional[str]:
    """The account that words for a person name (who_text's, actor_text's: "Ada (phone Pixel 7) with Ben (operator)"
    and "queue (started by Ada (portal))" are Ada), for a record that names people as entities (the RO-Crate's
    Person); None for words that name nobody: "a person (portal)", Kelvin's AI, Kelvin, "not recorded (...)"."""
    text = " ".join(str(words or "").split())
    if text.startswith("queue (started by ") and text.endswith(")"):
        return who_account(text[len("queue (started by "):-1])
    name = text.split(" (", 1)[0]
    if not name or name in ("?", "Kelvin") or name.startswith(("a person", AI, "not recorded")):
        return None
    return name


def _fix_labels(entry: Dict[str, Any]) -> List[str]:
    """A card's fixes as the page offers them: their labels, by number (the page sends the number back; what each sets
    stays with Kelvin). None for unshared work's card, whose names stay with it."""
    return [] if entry.get("unshared") else [str(f.get("label")) for f in entry.get("fixes") or []]


class WebApprover(Approver):
    """Blocks the gate until a human answers on the page, or declines after `timeout` seconds. A request nobody
    answered by then goes to people away from the computer instead (escalate: the phone, email, a webhook) and waits
    escalate_s more before it is declined: in the night a card declined after 5 minutes ended a whole queue."""

    def __init__(self, timeout: float = 120.0, escalate_s: float = 0.0):
        self.timeout = timeout
        # escalate(request): tells people away from the computer about a request nobody answered in `timeout`; True
        # when anyone could be reached (then it waits escalate_s more), False when nobody can (declined as before)
        self.escalate: Optional[Callable[[Dict[str, Any]], bool]] = None
        self.escalate_s = escalate_s
        self._cv = threading.Condition()
        self._pending: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._history: Deque[Dict[str, Any]] = deque(maxlen=20)
        self._seq = 0
        # each process's own requests: ids r1, r2… began again with each start, so a card a page kept across a
        # restart (a phone's, another window's) could answer another request that had its number
        self._run = secrets.token_hex(3)
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []
        # who declines a request before anyone sees it (asked from the requesting thread): the client that cancelled
        # the call asking it (LabRuntime.cancel_call). None: it is shown as usual
        self.vetoes: List[Callable[[], Optional[str]]] = []
        # where a request acts, shown on its card: SIMULATOR or REAL HARDWARE (LabRuntime.where); None: no label
        self.where: Optional[Callable[[ApprovalRequest], Optional[str]]] = None
        # lines a card adds about the instruments it names, kept with it in the record: a calibration out of date
        # (LabRuntime.card_notes)
        self.notes: Optional[Callable[[ApprovalRequest], List[str]]] = None
        # the lab's lessons on the instruments a request names, shown on its card (LabRuntime.lab_lessons_for)
        self.lessons: Optional[Callable[[ApprovalRequest], List[str]]] = None
        # whether a request is about unshared work, asked from the requesting thread (LabRuntime._unshared_request):
        # its card is marked so, and phones through the Kelvin hub get it without its names. That work's marks (a
        # dict), when it says them: a person's answer is kept with them in the lab's record (whose_of)
        self.origin: Optional[Callable[[ApprovalRequest], Any]] = None

    def _unshared(self, request: ApprovalRequest) -> Any:
        try:
            return self.origin(request) if self.origin else False
        except Exception:   # unsure: the card goes as unshared work's, without its names through the hub
            return True

    def subscribe(self, listener: Callable[[Dict[str, Any]], None]) -> Callable[[], None]:
        """Call `listener(request)` for every new request (from the requesting thread). Returns unsubscribe."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    def _annotate(self, request: ApprovalRequest) -> None:
        try:
            notes = self.notes(request) if self.notes else []
        except Exception:
            notes = []   # a note never stands in the way of the card
        request.items.extend(n for n in notes if n not in request.items)
        brief_card(request)   # still short with its notes: what doesn't fit moves to its details

    def approve(self, request: ApprovalRequest) -> bool:
        self._annotate(request)
        try:
            where = self.where(request) if self.where else None
        except Exception:
            where = "REAL HARDWARE"   # unsure: say the instruments may be real
        try:
            lessons = list(self.lessons(request)) if self.lessons else []
        except Exception:   # the lab's memory never holds up an approval
            lessons = []
        marks = self._unshared(request)
        unshared = bool(marks)
        with self._cv:
            # under the lock a decline takes: a Stop that came as this was prepared either finds it open and declines
            # it, or is seen here (its count, a cancelled call), and it is never shown
            why = next((w for w in (veto() for veto in list(self.vetoes)) if w), None)
            self._seq += 1
            now = time.time()
            entry = {"id": "r%d-%s" % (self._seq, self._run), "title": request.title, "items": list(request.items),
                     "details": list(getattr(request, "details", None) or []), "created": now,
                     "expires": now + self.timeout, "answer": None, "by": None,
                     "thread": threading.get_ident(), "where": where, "lessons": lessons,
                     "figures": list(getattr(request, "figures", None) or []),   # a generator's timing, drawn
                     "fixes": list(getattr(request, "fixes", None) or []),   # what a person can fix from it
                     "unshared": unshared, "whose": marks if isinstance(marks, dict) else None}
            if why:   # never shown: nobody is left to act on a yes
                entry.update(answer=False, by=why, decided=now)
                self._history.appendleft(entry)
                request.note = "declined by %s" % why
                return False
            self._pending[entry["id"]] = entry
            self._cv.notify_all()
        public = {"id": entry["id"], "title": entry["title"], "items": entry["items"], "details": entry["details"],
                  "seconds_left": int(self.timeout),
                  "where": where, "lessons": lessons, "figures": entry["figures"], "fixes": _fix_labels(entry)}
        if unshared:
            public["unshared"] = True
        for listener in list(self._listeners):
            try:
                listener(public)
            except Exception:
                pass
        with self._cv:
            while entry["answer"] is None:
                left = entry["expires"] - time.time()
                if left > 0:
                    self._cv.wait(left)
                elif not entry.get("away") and self._escalate(entry, public):
                    continue   # it waits for someone away from the computer now
                elif entry["answer"] is None:
                    entry["answer"], entry["by"] = False, "timeout"
            del self._pending[entry["id"]]
            entry["decided"] = time.time()
            self._history.appendleft(entry)
        if entry["by"] == "timeout" and entry.get("escalated"):
            request.note = "no answer within %.0f s at the computer, nor in %s after it went to the phone" % (
                self.timeout, _minutes(entry["decided"] - entry["escalated"]))
        elif entry["by"] == "timeout":
            request.note = "no answer within %.0f s" % self.timeout
        elif entry.get("who"):   # the record says who answered, from where, and when (reports print it)
            request.note = "%s by %s at %s" % ("approved" if entry["answer"] else "declined", who_text(entry["who"]),
                                               time.strftime("%H:%M:%S", time.localtime(entry["decided"])))
            if entry["who"].get("fix"):   # declined to fix what it found first: whoever asked hears what, and asks again
                request.note += "; to fix it first: %s, then ask again" % entry["who"]["fix"]
            if entry["who"].get("reason"):   # the person's own why: whoever asked hears it, and the record keeps it
                request.note += "; reason: “%s”" % entry["who"]["reason"]
        elif entry["by"] != "human":
            request.note = "declined by %s" % entry["by"]
        return bool(entry["answer"])

    def _escalate(self, entry: Dict[str, Any], public: Dict[str, Any]) -> bool:
        """Called with the lock held, once, when nobody answered in `timeout`: tell people away from the computer
        (outside the lock: sending may take a moment, and an answer may come meanwhile). True: it waits escalate_s more."""
        entry["away"] = True   # asked once, reached or not
        if self.escalate is None or self.escalate_s <= 0:
            return False
        now = time.time()
        until = now + self.escalate_s
        self._cv.release()
        try:
            reached = bool(self.escalate(dict(public, seconds_left=int(self.escalate_s), escalated=True,
                                              until=until)))
        except Exception:
            reached = False
        finally:
            self._cv.acquire()
        if reached and entry["answer"] is None:
            entry["escalated"], entry["expires"] = now, until
            self._cv.notify_all()
        return reached

    def inform(self, request: ApprovalRequest, reasons: List[str]) -> None:
        """Auto mode approved this without asking: show it with the reasons, like an answered request."""
        self._annotate(request)
        unshared = bool(self._unshared(request))
        with self._cv:
            self._seq += 1
            now = time.time()
            entry = {"id": "a%d-%s" % (self._seq, self._run), "title": request.title, "items": list(request.items),
                     "details": list(getattr(request, "details", None) or []), "created": now, "decided": now,
                     "answer": True, "by": "auto mode", "reasons": list(reasons),
                     "unshared": unshared}
            self._history.appendleft(entry)
        public = {"id": entry["id"], "title": entry["title"], "items": entry["items"], "details": entry["details"],
                  "auto": True,
                  "reasons": entry["reasons"], "figures": list(getattr(request, "figures", None) or [])}
        if unshared:
            public["unshared"] = True
        for listener in list(self._listeners):
            try:
                listener(public)
            except Exception:
                pass

    def answer(self, request_id: str, approve: bool, by: str = "human", who: Optional[Dict[str, Any]] = None) -> bool:
        """A person's answer. who: their account, the channel (portal, phone, approval page) and device."""
        with self._cv:
            entry = self._pending.get(request_id)
            if entry is None or entry["answer"] is not None:
                return False
            entry["answer"], entry["by"], entry["who"] = bool(approve), by, who
            self._cv.notify_all()
            return True

    def fixes_of(self, request_id: str) -> List[Dict[str, Any]]:
        """What an open request found that a person can fix from it ({label, key, value}); [] when none, or closed."""
        with self._cv:
            entry = self._pending.get(request_id)
            return list(entry.get("fixes") or []) if entry and entry["answer"] is None else []

    def title_of(self, request_id: str) -> Optional[str]:
        with self._cv:
            entry = self._pending.get(request_id)
            return entry["title"] if entry else None

    def whose_of(self, request_id: str) -> Optional[Dict[str, Any]]:
        """The marks of the unshared work an open request asks for (None: shared work's, or none said), which a
        person's answer to it keeps in the lab's record."""
        with self._cv:
            entry = self._pending.get(request_id)
            return entry.get("whose") if entry else None

    def decline_all(self, by: str = "stop button") -> int:
        return self.decline_from(None, by)

    def decline_ids(self, ids: Iterable[str], by: str) -> int:
        """Decline these open requests (a chat's own cards, at that chat's Stop: nobody is left to act on a yes). How
        many were declined."""
        wanted = set(ids)
        with self._cv:
            n = 0
            for entry in self._pending.values():
                if entry["answer"] is None and entry["id"] in wanted:
                    entry["answer"], entry["by"] = False, by
                    n += 1
            self._cv.notify_all()
            return n

    def open_ids(self) -> Set[str]:
        """The requests that still wait for an answer, by id."""
        with self._cv:
            return {e["id"] for e in self._pending.values() if e["answer"] is None}

    def outcome(self, request_id: str) -> Optional[str]:
        """How a request ended: "approved" or "declined" (a person, the Stop, no answer in time); None while it is
        open, or when it is no longer remembered."""
        with self._cv:
            entry = self._pending.get(request_id)
            if entry is None:
                entry = next((e for e in self._history if e["id"] == request_id), None)
            if entry is None or entry["answer"] is None:
                return None
            return "approved" if entry["answer"] else "declined"

    def decline_from(self, thread: Optional[int], by: str) -> int:
        """Decline the open requests asked from that thread (None: every open request). How many were declined."""
        with self._cv:
            n = 0
            for entry in self._pending.values():
                if entry["answer"] is None and thread in (None, entry.get("thread")):
                    entry["answer"], entry["by"] = False, by
                    n += 1
            self._cv.notify_all()
            return n

    def wait_for_pending(self, timeout: float = 5.0) -> Optional[Dict[str, Any]]:
        """For tests and scripted humans: the oldest open request, waiting up to `timeout`."""
        deadline = time.time() + timeout
        with self._cv:
            while True:
                for entry in self._pending.values():
                    if entry["answer"] is None:
                        return dict(entry)
                left = deadline - time.time()
                if left <= 0:
                    return None
                self._cv.wait(left)

    def pending_list(self) -> List[Dict[str, Any]]:
        with self._cv:
            now = time.time()
            return [dict({"id": e["id"], "title": e["title"], "items": e["items"], "details": e.get("details") or [],
                          "seconds_left": max(0, int(e["expires"] - now)), "where": e.get("where"),
                          "escalated": bool(e.get("escalated")), "lessons": e.get("lessons") or [],
                          "figures": e.get("figures") or [], "fixes": _fix_labels(e)},
                         **({"unshared": True} if e.get("unshared") else {}))
                    for e in self._pending.values() if e["answer"] is None]

    def history_list(self) -> List[Dict[str, Any]]:
        """The latest answered requests, newest first: by id, so a page closes the card it still shows of one answered
        elsewhere (a phone, another window) with its answer."""
        with self._cv:
            return [dict({"id": e["id"], "title": e["title"], "items": e["items"], "details": e.get("details") or [],
                          "answer": "approved" if e["answer"] else "declined",
                          "by": who_text(e["who"]) if e.get("who") else e["by"], "where": e.get("where"),
                          "at": time.strftime("%H:%M:%S", time.localtime(e["decided"]))},
                         **({"unshared": True} if e.get("unshared") else {}),
                         **({"reason": e["who"]["reason"]} if (e.get("who") or {}).get("reason") else {}))
                    for e in self._history]


class ApprovalServer:
    """Serves the approval page and its small JSON API on 127.0.0.1.

    In a lab with roles a person signs in on the page (an account of this computer, with its password), each browser
    tab on its own: their answers and their change of the approval mode are theirs, by their own role, as in the
    portal (runtime.signed_in_as). An operator's yes needs no owner's PIN; a trainee's needs an operator or the owner
    at the card; nobody signed in is a trainee. Every yes took the owner's PIN here, nobody signing in (Alex, F244,
    F259; the owner's decision for 0.3.64, reversible)."""
    TRIES = 5            # wrong passwords before the page's sign-in locks for a while
    LOCKED_S = 300.0

    def __init__(self, runtime: Any, port: int = 8765):
        self.runtime = runtime
        self.token = secrets.token_urlsafe(24)
        self.people: Dict[str, str] = {}   # each tab's sign-in key: the account signed in there
        self._wrong: List[float] = []
        self._people_lock = threading.Lock()
        if getattr(runtime, "accounts", None) is None and getattr(runtime, "lab_memory_dir", None):
            # kelvin-mcp's runtime is wired with no accounts (wiring.wire: nobody signed in): the page's sign-in, and
            # an operator's password confirming a trainee's yes, need this computer's (Kelvin's own folder's)
            from ..accounts import Accounts
            runtime.accounts = Accounts(runtime.lab_memory_dir)
        handler = self._handler()
        try:
            self.httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
        except OSError:  # port busy: take any free one
            self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = "http://127.0.0.1:%d/#%s" % (self.port, self.token)
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="approval-ui", daemon=True)

    def start(self) -> "ApprovalServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    # ------------------------------------------------------------------ who answers here: a person's own sign-in

    def roles_on(self) -> bool:
        roles = getattr(self.runtime, "roles", None)
        try:
            return roles is not None and bool(roles.on)
        except Exception:
            return False

    def person(self, key: Any) -> Optional[str]:
        """The account signed in on the tab with this sign-in key, if any (one taken off the computer since: none)."""
        with self._people_lock:
            name = self.people.get(str(key or "")) if key else None
        book = getattr(self.runtime, "accounts", None)
        if name and book is not None:
            try:
                return book.find(name)["name"]
            except KeyError:
                return None
        return name

    def signin(self, name: Any, password: Any) -> Dict[str, Any]:
        """A person signs in on this tab: an account of this computer, by its password; an account without one can't
        (anyone could give its name). Wrong tries lock it for a while, as the portal's confirm does. The approval mode
        goes back to asking, as at the portal's sign-in: one person's auto mode is not another's. {session, name,
        role}; PermissionError says why not."""
        from ..accounts import tries_left
        book = getattr(self.runtime, "accounts", None)
        name = " ".join(str(name or "").split())
        with self._people_lock:
            now = time.monotonic()
            self._wrong = [t for t in self._wrong if now - t < self.LOCKED_S]
            if len(self._wrong) >= self.TRIES:
                raise PermissionError("too many wrong passwords: try again in %d minutes" % max(
                    1, round((self.LOCKED_S - (now - self._wrong[0])) / 60)))
        try:
            account = book.find(name) if book is not None and name else None
        except KeyError:
            account = None
        if account is None:
            raise PermissionError("there is no account %r on this computer (people make theirs in the Kelvin app)"
                                  % name if name else "give your name and password")
        if not account.get("hash"):
            raise PermissionError("%s has no password on this computer, so Kelvin can't tell it is them: set one in "
                                  "the Kelvin app's Settings → Account first" % account["name"])
        if not book.matches(account["name"], str(password or "")):
            with self._people_lock:
                self._wrong.append(time.monotonic())
                left = self.TRIES - len(self._wrong)
            raise PermissionError("that is not %s's password (%s)" % (account["name"], tries_left(left, self.LOCKED_S)))
        key = secrets.token_urlsafe(18)
        with self._people_lock:
            self._wrong.clear()
            self.people[key] = account["name"]
        self._back_to_asking("sign-in (approval page)")
        self.runtime.gate.log.write("signed_in", user=account["name"], channel="approval page")
        roles = getattr(self.runtime, "roles", None)
        return {"session": key, "name": account["name"], "role": roles.role(account["name"]) if roles else None}

    def signout(self, key: Any) -> None:
        with self._people_lock:
            name = self.people.pop(str(key or ""), None)
        if name:
            self._back_to_asking("sign-out (approval page)")
            self.runtime.gate.log.write("signed_out", user=name, channel="approval page")

    def _back_to_asking(self, by: str) -> None:
        gate = self.runtime.gate
        if gate.auto:
            gate.auto = False
            gate.log.write("approval_mode", by=by, mode="ask")

    def who(self, key: Any) -> Dict[str, Any]:
        """For the page: whether the lab has roles, and who is signed in on this tab with their role."""
        name = self.person(key)
        roles = getattr(self.runtime, "roles", None)
        return {"roles": self.roles_on(), "person": {"name": name, "role": roles.role(name) if roles else None}
                if name else None}

    def _handler(self):
        server = self
        hosts = {"127.0.0.1:%d", "localhost:%d"}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:  # keep stderr quiet
                pass

            def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, code: int, data: Any) -> None:
                self._send(code, json.dumps(data).encode("utf-8"))

            def _host_ok(self) -> bool:  # blocks DNS-rebinding pages
                return self.headers.get("Host", "") in {h % server.port for h in hosts}

            def _authorized(self) -> bool:
                return hmac.compare_digest(self.headers.get("X-Kelvin-Token", ""), server.token)

            def do_GET(self) -> None:
                if not self._host_ok():
                    return self._json(403, {"error": "bad host"})
                path = self.path.split("?", 1)[0]
                if path in ("/", "/index.html"):
                    return self._send(200, UI_HTML, "text/html; charset=utf-8")
                if path == "/api/state":
                    if not self._authorized():
                        return self._json(401, {"error": "missing or wrong access key"})
                    return self._json(200, dict(server.runtime.ui_state(),
                                                **server.who(self.headers.get("X-Kelvin-Person"))))
                self._json(404, {"error": "not found"})

            def _signed_in(self) -> Any:
                """This tab's person (signin), for runtime.signed_in_as: their own role decides."""
                return server.runtime.signed_in_as(server.person(self.headers.get("X-Kelvin-Person")))

            def _refused(self, e: Exception) -> None:
                """403 for an answer refused: a trainee's yes asks who confirms it (an operator's or the owner's name
                and password, or the owner's PIN: approver), anything else the owner's PIN (pin)."""
                rt = server.runtime
                body: Dict[str, Any] = {"error": str(e), "owner": rt.owner_said() if hasattr(rt, "owner_said") else ""}
                try:
                    trainee = rt.role() == "trainee"
                except Exception:
                    trainee = False
                if trainee and type(e).__name__ != "NoOwnerPin":
                    body.update(approver=True, approvers=rt.roles.approvers(),
                                pin_set=bool(rt.owner is not None and rt.owner.is_set),
                                signin=server.roles_on() and not server.person(self.headers.get("X-Kelvin-Person")))
                else:
                    body["pin"] = True
                self._json(403, body)

            def do_POST(self) -> None:
                try:  # read the body first: answering before it is read can abort the connection
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    length = -1
                if not 0 <= length <= MAX_BODY:
                    self.close_connection = True
                    return self._json(413, {"error": "body too large"})
                raw = self.rfile.read(length)
                origin = self.headers.get("Origin")
                if not self._host_ok() or (origin and origin not in {"http://" + h % server.port for h in hosts}):
                    return self._json(403, {"error": "bad host or origin"})
                if not self._authorized():
                    return self._json(401, {"error": "missing or wrong access key"})
                try:
                    body = json.loads(raw or b"{}")
                    if not isinstance(body, dict):
                        raise ValueError
                except ValueError:
                    return self._json(400, {"error": "bad request"})
                if self.path == "/api/signin":   # a person's own sign-in on this tab (ApprovalServer.signin)
                    try:
                        return self._json(200, server.signin(body.get("name"), body.get("password")))
                    except PermissionError as e:
                        return self._json(403, {"error": str(e)})
                if self.path == "/api/signout":
                    server.signout(self.headers.get("X-Kelvin-Person"))
                    return self._json(200, {"ok": True})
                if self.path == "/api/answer":
                    answer = getattr(server.runtime, "answer", None)
                    # as the person signed in on this tab, by their own role (nobody: a trainee, whose yes an
                    # operator or the owner confirms, accounts.LabRoles); a trainee's confirm comes as approver
                    approver = body.get("approver") if isinstance(body.get("approver"), dict) else None
                    with self._signed_in():
                        try:
                            ok = answer(str(body.get("id")), bool(body.get("approve")), "human (approval page)",
                                        "approval page", approver=approver, pin=body.get("pin"),
                                        reason=str(body.get("reason") or "")) if answer else \
                                server.runtime.approver.answer(str(body.get("id")), bool(body.get("approve")))
                        except PermissionError as e:
                            return self._refused(e)
                    return self._json(200 if ok else 409, {"ok": ok})
                if self.path == "/api/mode":
                    with self._signed_in():
                        try:
                            return self._json(200, server.runtime.set_approval_mode(str(body.get("mode")),
                                                                                   "human (approval page)",
                                                                                   pin=body.get("pin")))
                        except PermissionError as e:   # the lab owner's PIN (accounts.OwnerPin), or the lab's roles;
                            # or none set (accounts.NoOwnerPin): said, no PIN asked for
                            said = type(e).__name__ in ("RoleRefused", "NoOwnerPin")
                            return self._json(403, {"error": str(e)} if said else {"error": str(e), "pin": True})
                        except ValueError as e:
                            return self._json(400, {"error": str(e)})
                if self.path == "/api/stop":   # anyone's, signed in or not; the record names the one who is
                    with self._signed_in():   # with the person's reason, when the page sends one (Q060)
                        declined = server.runtime.stop(by="human (approval page)",
                                                       reason=str(body.get("reason") or ""))
                    return self._json(200, {"ok": True, "declined": declined})
                self._json(404, {"error": "not found"})

        return Handler
