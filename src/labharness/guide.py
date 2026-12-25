"""Kelvin's own documentation, for the models: where things are in the portal (data/portal.md, which the portal's
models also get in their instructions) and how Kelvin works (the user documentation, docs/*.md, which the app
carries in labharness/data/docs). With it a model sends a person to the right place in the portal instead of
guessing at a menu, and explains Kelvin's rules as they are written. The portal's Help shows people the same pages
(lookup, topics, section).

An answer is decided in one place, answer(): the one passage that fits the question best, whole, and a few one-line
pointers to the next best (kelvin_help with a pointer's line gives that passage whole: whole()). Both kelvin_help
(search) and the portal's Help (lookup) give it. A stack of excerpts, each cut at a fixed length, answered a laser
question with magnet interlocks and cut a quick start at the very sentence a beginner needed (round 3, 2026-12-23).

What a question asks is read in one place too, _weights(), before any passage is scored: people's words for the
documentation's (SAME: a student is a trainee, raising a limit widens it; WHEN: only in a question about that, so
raising a temperature stays a ramp), the lab's instrument names counting for
less (the documentation says how a rule works; describe_instrument has the instrument's own), what kind of question it
is (KINDS: "who may ..." wants roles and the PIN, its numbers and units counting for less: _amounts), and the plain
questions key passages answer (ASKS). Round 4 asked "How do I raise the laser power limit? Who has to approve it?" and
got the NV pulse passage, for the word laser; "who can change that watch" got the light left on; "is my sample okay?"
an auto mode rule (Lucas, Haines, Mei). Round 5's how-to questions met passages that weren't written (a scan from the
page, the script API, example NV plans, g2's hardware): written since, each with its ASKS (tests/test_r6_words.py
asks every question round 5 asked). A link of the documentation opens its section (anchored)."""
from __future__ import annotations

import math
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Sequence, Set, Tuple

HERE = Path(__file__).resolve().parent
MAP = HERE / "data" / "portal.md"
DOCS = ("quickstart.md", "portal.md", "safety.md", "data.md", "instruments.md", "agents.md", "hub.md",
        "governance.md", "students.md", "scripts.md", "safety-details.md")   # people's (packaging/kelvin.spec)
MAX_PASSAGE = 6000   # the passage an answer leads with is given whole up to this (4 of the docs' ~800 are longer)
SECTION_MAX = 4000   # a list with its introduction, or a section, answers as one up to this
SEE_ALSO = 3         # pointers after it, at most
SEE_ALSO_SHARE = 0.5   # a pointer scores at least this share of the lead
ALSO_MAX = 2000      # the other half of a two-part question, given after the lead, up to this
_WORD = re.compile(r"[a-z0-9µ]+")
# words that say nothing of what is asked ("can anything switch the laser on ... what happens if it heats up")
_STOP = set("""a an and are as at be by can could do does for from has have how i if in into is it its me my no not of
on or so that the then there this to was what when where which who why will with would you your kelvin anything am
something everything happen happens happened up get gets got any some just also about their they them these those
than very please tell explain""".split())


def portal_map() -> str:
    """The map of the portal, whole ("" if the app lacks it): kelvin_help searches it, point by point."""
    try:
        return MAP.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


INDEX_LEAD = """# Where things are in Kelvin's portal

You can't see the portal. When the person must do something there, tell them exactly where, with the names in bold \
as the portal shows them; never guess a menu or a button. The portal's map has a point on each of the places below: \
kelvin_help gives a point whole (ask it with the place's or the task's words) before you tell a person where to \
click. If it isn't there either, say you don't know where it is."""
MAX_INDEX_TOPIC = 90


def portal_index() -> str:
    """The map's table of contents, for a model's instructions: each point's place in a line, its steps through
    kelvin_help. The whole map (about 37,000 characters, a quarter of a chat's prompt) went with every step a model
    took, for the few answers that send a person somewhere; a place's point, looked up when it's needed, says the
    same."""
    whole = portal_map()
    if not whole:
        return ""
    places: List[str] = []
    for line in whole.splitlines():
        if not line.startswith("- "):
            continue
        topic = re.split(r":(?:\s|$)", line[2:], maxsplit=1)[0].strip()
        if len(topic) > MAX_INDEX_TOPIC:   # a point that opens with a sentence: its first words
            topic = topic[:MAX_INDEX_TOPIC].rsplit(" ", 1)[0] + " …"
        if topic and topic not in places:
            places.append(topic)
    return INDEX_LEAD + "\n" + "\n".join("- " + p for p in places)


def _folders() -> List[Path]:
    return [HERE / "data" / "docs", HERE.parents[1] / "docs"]   # in the app; in a checkout of the source


class _Part(NamedTuple):
    where: str   # the document, its headings and a point's topic: "safety.md › Safety › The rules › Auto mode"
    text: str
    path: str    # the document and headings it is under: its section
    topic: str   # a point's own topic ("" for none)


def passages() -> List[Tuple[str, str]]:
    """(where, text): the map's points and each document's sections, cut at headings and top-level bullets."""
    return [(p.where, p.text) for p in _parsed()]


_READ: Dict[Any, Any] = {}   # the documentation as last read, by its files and their times (it changes with an update)


def _parsed() -> List[_Part]:
    """passages(), each with the section it is in and its topic."""
    sources = [("the portal's map", MAP)] + [
        (name, next((f / name for f in _folders() if (f / name).is_file()), None)) for name in DOCS]
    key = tuple((str(path), path.stat().st_mtime_ns) for _, path in sources if path is not None and path.is_file())
    if _READ.get("key") != key:
        _READ.clear()
        _READ.update(key=key, parts=_read(sources))
    return list(_READ["parts"])


def _read(sources: List[Tuple[str, Optional[Path]]]) -> List[_Part]:
    out: List[_Part] = []
    for name, path in sources:
        if path is None or not path.is_file():
            continue
        heading: List[str] = []
        buf: List[str] = []
        code = False

        def flush() -> None:
            text = "\n".join(buf).strip()
            # a point's topic: "A draft card:", "The **Runs** pane:", "**Runs pane:**", in its place's words, so a
            # question in them finds that point (the prompt lists the map's places by them: guide.portal_index)
            lead = re.match(r"^- ([^\n]{2,120}?):(?:\*\*)?(?:\s|$)", text)
            topic = lead.group(1).replace("**", "").strip() if lead else ""
            if text:
                section = " › ".join([name] + heading)
                out.append(_Part(section + (" › " + topic if topic else ""), text, section, topic))
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("```"):
                code = not code
            m = None if code else re.match(r"^(#{1,4})\s+(.*)", line)
            if m:
                flush()
                buf = []
                heading = heading[:len(m.group(1)) - 1] + [m.group(2).strip()]
                continue
            if line.startswith("- ") and not code and buf:
                flush()
                buf = []
            elif not code and buf and buf[0].startswith("- ") and not buf[-1].strip() and line[:1] not in (
                    "", " ", "|", "`"):   # a paragraph after a list is its section's, not the last point's
                flush()
                buf = []
            elif not code and buf and buf[-1].strip() == "" and re.match(r"^\*\*[^*\n]{3,100}[.:]\*\*", line):
                flush()   # a paragraph headed in bold ("**Limits for one instrument.** In Set up…") starts its own
                buf = []
            buf.append(line)
        flush()
    return out


@lru_cache(maxsize=None)
def _stem(word: str) -> str:
    """A word without its ending, so "sweeps" and "sweeping" find "sweep", "measured" "measure", "approval"
    "approve" (and "refusal" "refuse": only after v or s, where "portal" and "signal" never lose theirs)."""
    for end in ("ing", "es", "ed", "s"):
        if word.endswith(end) and len(word) - len(end) >= 4 and not word.endswith("ss"):
            word = word[:-len(end)]
            break
    if word.endswith(("val", "sal")) and len(word) >= 6:
        word = word[:-2]
    return word[:-1] if word.endswith("e") and len(word) >= 5 else word


HEADING = 2   # a word in a passage's headings counts as this many in its text
MAP_WEIGHT, MAP_WHERE = 1.3, 1.6   # the map is where things are: more so for a question of where
# the long parts of a rule (safety-details.md, the card's every line) count for less: short, they outscored the
# passage a question was about for one shared word (round 3's "Kenji, time zero" got the card's lock-in note).
# They lead where the question names them (their headings, ASKS)
DETAIL, DETAILS = 0.7, ("safety-details.md",)
# a passage whose own heading or topic the question names counts up to this much more, by the share of its words (by
# idf) the question names: "How do I run my own Python script ..., and where are the scripts folders?" got the map's
# chat folder, MCP's tool list and the Terminal before the quick start "Your own Python scripts" (round 3, Alex)
TITLE = 2.0


@lru_cache(maxsize=8192)
def _words(text: str) -> Counter:
    """A text's words, stemmed, counted: kept, as every answer counts the same passages (its callers only read it)."""
    return Counter(_stem(w) for w in _WORD.findall(text.lower()))


def _asked(question: str) -> List[str]:
    """What the question is about: its own words, stemmed, without the ones that say nothing, and the
    documentation's words for people's (SAME)."""
    return sorted(_weights(question))


# ------------------------------------------------------------------ what a question asks, in people's words

# People's words for what the documentation calls otherwise: a question in its reader's words finds the passage
# written in Kelvin's (each word the documentation's own, test_r5_words checks). "Can a student widen the gate voltage
# limit?" found where the Protect button is, not the roles (Prof. Adeyemi); "raise the laser power limit" never met
# "widen" (Lucas, Kenji); "alarms on my phone overnight" found the queue, not how Kelvin tells you (Tomás).
SAME = {
    "student": "trainee", "students": "trainee", "phd": "trainee", "newcomer": "trainee", "beginner": "trainee",
    "intern": "trainee", "postdoc": "operator", "pi": "owner", "supervisor": "owner", "professor": "owner",
    "raise": "widen", "increase": "widen", "loosen": "widen", "lift": "widen", "relax": "widen",
    "phone": "notification", "phones": "notification", "alert": "notification", "alerts": "notification",
    "push": "notification", "sms": "notification", "email": "notification",
    "warm": "temperature", "warms": "temperature", "warmer": "temperature", "heats": "temperature",
    "mobility": "graphene", "dirac": "graphene",
    "suspend": "change", "edit": "change", "modify": "change", "adjust": "change",
    "unattended": "overnight", "3am": "overnight", "night": "overnight",
    "trips": "trip", "tripped": "trip",
}
NAMED = 0.5   # the weight of one of the lab's instrument names in a question that has other words

# Kinds of question, each with what a passage of that kind is headed by (its where, its head, its ASKS): a question of
# the kind counts such a passage KIND times. "Who can change or suspend that watch?" is about who, and the watch is
# what; its words alone led to the light-left-on watch (Prof. Haines, F140, F218; Erik, F251). "who" is who may: "who
# changed the lab config yesterday?" asks the history, and got the roles (0.3.63's review).
KINDS = {
    "who": (re.compile(r"\bwho(?:'s|\s+else|\s+is|\s+are)?\s+(?:may|can|could|must|should|has to|have to|needs? to|"
                       r"is allowed|are allowed|gets? to|approves?|confirms?|signs?|unlocks?|decides?|sets?|owns?|"
                       r"says? yes)\b|\bwhose\s+(?:pin|approval|yes|permission)\b|\ballowed\b|\bpermission\b|"
                       r"\b(?:may|can|could) (?:a|an|my|our|the) (?:student|trainee|operator|postdoc|phd|newcomer|"
                       r"intern|beginner)s?\b|\bneeds? (?:the |my |our )?(?:owner'?s |lab'?s )?pin\b", re.I),
            re.compile(r"\b(?:roles?|pin|owner'?s?|who|trainees?|operators?|only people|widen)\b", re.I)),
}
KIND = 1.8

# The words of SAME that are the documentation's only in a question about that, by what the question must be: a
# student is a trainee, and editing is changing, in a question of who may (KINDS); raising is widening in one about a
# limit; a phone is a notification in one about being told. Mapped in every question, they led ordinary ones to the
# owner's PIN and the roles: "how do I raise the temperature to 300 K slowly?", "I'm a PhD student. How do I fit a
# Lorentzian?", "how do I email a report to my PI?" (0.3.63's review). Any other word of SAME is the documentation's
# in any question.
ABOUT = {
    "who": KINDS["who"][0],
    "limit": re.compile(r"\b(?:limits?|ranges?|max(?:imum)?|min(?:imum)?|envelope|compliance|protection|"
                        r"interlocks?|bounds?|ceiling)\b", re.I),
    "told": re.compile(r"\b(?:alarms?|alerts?|notif\w*|tells?|told|warn\w*|wakes?|know when|me when|me if|"
                       r"trip\w*|fail\w*)\b", re.I),
}
WHEN = dict([(w, "who") for w in ("student", "students", "phd", "newcomer", "beginner", "intern", "postdoc", "pi",
                                  "supervisor", "professor", "suspend", "edit", "modify", "adjust")] +
            [(w, "limit") for w in ("raise", "increase", "loosen", "lift", "relax")] +
            [(w, "told") for w in ("phone", "phones", "push", "sms", "email")])


def _same(question: str) -> Dict[str, str]:
    """SAME, as this question means it: each word WHEN holds only in a question about that (ABOUT)."""
    about = {k for k, p in ABOUT.items() if p.search(str(question or ""))}
    return {w: t for w, t in SAME.items() if WHEN.get(w, None) is None or WHEN[w] in about}


def _amounts(question: str) -> Set[str]:
    """In a question of who may (KINDS), the words that say how much, never who: its numbers and the unit right after
    one ("-90 dBm", "from 50 mW to 60 mW"). A rare number or unit in a long passage outweighed what was asked: "Can I as
    an operator lower the VNA power limit below -90 dBm, or who has to do it?" led with a card's anecdote that quotes
    -90 dBm, not who may (Priya, F133). In any other question a number may be what it is about ("raise the
    temperature to 300 K slowly" is a ramp's example), and counts as asked."""
    if "who" not in _kinds(question):
        return set()
    q = str(question or "").lower()
    out = {w for w in _WORD.findall(q) if w.isdigit()}
    out.update(m.group(1) for m in re.finditer(r"\d\s*([a-zµ]{1,4})\b", q))
    return out


def _weights(question: str, names: Iterable[str] = ()) -> Dict[str, float]:
    """What the question is about, each stemmed word with its weight: 1, the documentation's word for one of people's
    (SAME) too, and NAMED for one of the lab's instrument names (names) when the question has other words: kelvin_help
    sends it to describe_instrument for that instrument's own rules first, and the documentation says how a rule works
    whatever the instrument. Its "laser" led every laser question to the NV passage (Lucas, F053; Kenji, F275). A
    number and its unit (_amounts) count NAMED too: they say how much of what is asked."""
    words = [w for w in _WORD.findall(str(question or "").lower()) if len(w) > 1 and w not in _STOP]
    lab = set(_names_in(question, names)) | _amounts(question)
    same = _same(question)
    out: Dict[str, float] = {}
    for w in words:
        out.setdefault(_stem(w), NAMED if w in lab else 1.0)
        if w in same:
            out[_stem(same[w])] = 1.0
    if out and all(v < 1 for v in out.values()):   # a question of instrument names alone is about them
        out = {w: 1.0 for w in out}
    return out


def _names_in(question: str, names: Iterable[str]) -> List[str]:
    """The lab's instrument names a question names, lowercased: a word after a number is its unit, never an
    instrument ("from 50 mW to 60 mW" named the lab's mw, Lucas)."""
    lab = {str(n).lower() for n in names}
    out = []
    for m in re.finditer(r"[\w-]+", str(question or "")):
        word = m.group(0).lower()
        if word in lab and word not in out and not re.search(r"\d\s*$", str(question)[:m.start()]):
            out.append(word)
    return out


def _kinds(question: str) -> Set[str]:
    """The kinds of question this is (KINDS)."""
    return {k for k, (asked, _) in KINDS.items() if asked.search(str(question or ""))}


# The plain questions key passages answer, in their readers' words, by the document and what the passage is headed
# by (its topic, bold lead or heading: _headed). They count as the passage's heading does and as its title: a question
# in these words finds the passage, however long it is. Kept here, not in the documents, so a change to a passage's
# text never loses them; test_r5_words checks each still names a passage, and that each, asked, leads with it.
ASKS: Dict[Tuple[str, str], Tuple[str, ...]] = {
    ("safety.md", "The lab owner's PIN"): (
        "who may raise or widen a limit", "who has to approve raising an instrument's limit",
        "who may change a lab watch, an interlock or the lab config", "does an operator need the owner's PIN",
        "how do I unlock hands on the sample, who can unlock it"),
    ("safety.md", "Who may widen the lab"): ("who may widen the lab", "can a student widen a limit"),
    ("safety.md", "Lab roles"): (
        "what can a trainee do", "what may a student do and what needs an operator or the owner",
        "who confirms a trainee's yes", "make a student a trainee", "who may change a device's protection",
        "can I as an operator do it myself, or who has to do it"),
    ("safety.md", "Interlocks are enforced, not only checked"): (
        "what happens if the sample warms while the magnet is at field", "what happens when an interlock fails",
        "does the field ramp down or hold when the interlock fails",
        "what happens if the temperature goes above the interlock's limit during my sweep",
        "when an interlock trips or breaks, does the monitor bring the drive to safe"),
    ("safety.md", "What Kelvin does on a stop, a trip or an alarm"): (
        "what happens on Stop, on an interlock trip and on a guard trip", "what Kelvin does when an alarm goes off",
        "what happens if nobody answers a card", "one page of what happens on Stop, Bring to safe and Hands on"),
    ("safety.md", "Each device's own limits"): (
        "how do I protect a mounted device so its gate can't be blown", "protect my device's gate"),
    ("safety.md", "How Kelvin tells you"): (
        "how do I get alarms on my phone overnight", "notifications by email or push"),
    ("safety.md", "After an alarm, a person looks first"): (
        "is my sample okay after the gate tripped", "what now after a trip"),
    ("safety.md", "Reading and configuring go at once"): (
        "why did this ask for approval when the earlier one did not", "fewer approval cards for small changes",
        "which changes go without asking"),
    ("safety.md", "The project envelope"): (
        "what is the project envelope", "who sets the envelope", "inside the project envelope"),
    ("data.md", "A script item is approved at the queue's start, for that queue run"): (
        "does my script in the overnight queue wait for someone to approve it", "run a script overnight unattended"),
    ("safety.md", "Its instrument has no alarm nobody has said Got it to"): (
        "can auto mode drive a gate again after it tripped and someone said Got it",
        "keep auto mode off a drive that tripped"),
    # "How do I mark my imported theory curve as computed?": only what run_python wrote is marked computed (Elena)
    ("data.md", "What `run_python` worked out"): (
        "mark an imported curve as theory or computed, not measured", "import a calculated or simulated curve"),
    ("data.md", "Signal / noise"): ("how is signal to noise defined", "what is the noise of a peak fit"),
    ("data.md", "Fits (`fit_run`)"): (
        "fit a graphene gate sweep for the mobility and what the graphene model needs",
        "fit a saturation curve of counts against laser power", "fit a resonator for Qi and Qc"),
    ("data.md", "What it is"): ("write my own script with from kelvin import lab, record",),
    ("data.md", "Data from other programs"): (
        "bring in old data from another lab's CSV files", "import a CSV file with dates, units in its headers and a "
        "decimal comma"),
    ("data.md", "The script API"): (
        "record a whole trace from my own script", "how are a script's columns and units recorded"),
    # the reference of the kelvin module, a page of its own since 0.3.64 (Alex): kelvin_help didn't carry it
    ("scripts.md", "The lab's instruments"): (
        "what functions does the kelvin module have for my own script", "what does lab.set do in a script",
        "kelvin script API: lab.get, lab.set, lab.do, lab.raw, record, trace, columns, live, action"),
    ("scripts.md", "The run's data"): ("how do I record a row of data from my own script with the kelvin API",),
    # the card's parts, a page of their own since 0.3.64 (safety-details.md): one 2,085-word point before
    ("safety-details.md", "What a card shows"): (
        "what does an approval card show, in what order", "what is on a card before I approve"),
    ("safety-details.md", "How long"): (
        "why does a card's time say at least or at most", "why does the card say at least", "how is a card's duration "
        "counted"),
    # the top of safety.md and the students' page: what round 6 found too dense to read (Prof. Adeyemi, Sam)
    ("safety.md", "Safety in 10 lines"): (
        "the safety rules in 10 lines", "a short version of the safety rules", "safety is too dense to read"),
    ("data.md", "Excitation heating"): (
        "does the excitation current heat my sample", "electron heating from the lock-in's excitation"),
    ("agents.md", "Running the server"): ("connect over MCP while the Kelvin app is running",),
    ("agents.md", "Approve or decline"): (
        "who approves an MCP agent's cards and drive changes", "does the MCP approval page need the owner's PIN",
        "who answers the approval cards of an agent over MCP"),
    ("quickstart.md", "Your first week as a trainee"): (
        "first week in the lab as a new student", "I am a trainee: what may I do on my own"),
    ("quickstart.md", "Your own Python scripts"): (
        "run my own Python script through Kelvin", "where are the lab's scripts folders"),
    ("quickstart.md", "A scan from the page"): (
        "how do I start a scan", "start a sweep from the page", "run a scan without the chat",
        "where is the scan editor: new scan"),
    ("quickstart.md", "A first gate sweep with a lock-in"): (
        "find the Dirac point of my graphene device", "what does my gate sweep's peak mean"),
    ("instruments.md", "Example plans"): (
        "an example plan to start from for a spin experiment", "a plan template for each pulse protocol"),
    ("instruments.md", "Photon correlations (g2)"): (
        "measure g2 with a Hanbury Brown and Twiss setup", "photon antibunching of a single emitter"),
}


def _asks_of(part_or_unit: Any) -> Tuple[str, ...]:
    """The plain questions a passage or a unit answers (ASKS): by its document and what it is headed by."""
    doc = str(part_or_unit.where).split(" › ", 1)[0]
    head = getattr(part_or_unit, "head", None)
    head = head if head is not None else _headed(part_or_unit)
    if (doc, head) in ASKS:
        return ASKS[(doc, head)]
    # a point whose topic runs on past its bold lead ("Fits (`fit_run`). Kelvin's models, or ..."): by its start
    return next((v for (d, h), v in ASKS.items() if d == doc and len(h) >= 12 and head.startswith(h)), ())


def _title_words(head: str) -> Set[str]:
    """The words of what a passage is headed by (_headed), stemmed."""
    return {_stem(w) for w in _WORD.findall(head.lower()) if len(w) > 1 and w not in _STOP}


def _subs(where: str, text: str) -> Tuple[str, List[str]]:
    """A point of the map's opening line (its place, in its words) and its sub-bullets; ("", []) for any other
    passage, or a point without sub-bullets."""
    lines = text.split("\n")
    at = [k for k, line in enumerate(lines) if re.match(r"^\s+- ", line)] if where.startswith(
        "the portal's map") else []
    if not at:
        return "", []
    return "\n".join(lines[:at[0]]), ["\n".join(lines[a:b]) for a, b in zip(at, at[1:] + [len(lines)])]


def _views(where: str, text: str) -> List[str]:
    """What a passage is scored by: itself, and a point of the map also by each of its sub-bullets under the point's
    opening line. BM25 counts a long passage's words for less, and a map point is long for listing everything its
    place has, not for saying little about each: the Lab panel's point (requests with Approve and Decline, the
    sample, instruments, watches, memory) lost "where do I approve a request" to a short bullet about MCP's approval
    page. The point is still given whole (up to MAX_PASSAGE, around the sub-bullet that matched: _fit)."""
    head, subs = _subs(where, text)
    return [text] + [head + "\n" + sub for sub in subs]


def _scored(question: str, found: List[Tuple[str, str]], counted: Optional[int] = None,
            headed: Optional[List[str]] = None, asks: Optional[List[Tuple[str, ...]]] = None,
            names: Iterable[str] = ()) -> Tuple[List[Tuple[float, int, int]], Dict[str, float]]:
    """Every passage that bears on the question, best first, as (score, index, view: 0 whole, n its n-th
    sub-bullet), and each word asked with its idf. BM25, a word in a passage's headings counting twice, a point of the
    map by its best sub-bullet if that scores more than the point, a passage whose own heading the question names
    counting more (TITLE). Summing each word's weight wherever it appears put the longest passages first, whatever
    they were about (a field report's lock-in and gate question got the card template). counted: how many of found,
    from the first, are the documentation's own passages; the rest (whole sections made of them) are scored by the
    same counts and add none. headed: what each is headed by (_headed; by default its where's last part). asks: the
    plain questions each answers (ASKS), counted as its headings and as titles of its own. names: the lab's instrument
    names (_weights). A question of a kind (KINDS) counts the passages of that kind KIND times."""
    weights = _weights(question, names)
    asked = sorted(weights)
    if not asked or not found:
        return [], {}
    k = len(found) if counted is None else max(1, counted)
    asks = asks if asks is not None else [() for _ in found]
    bodies = [[_words(v) for v in _views(where, text)] for where, text in found]   # [0]: the passage whole
    heads = [_words(" ".join((where,) + tuple(a))) for (where, _), a in zip(found, asks)]
    sizes = [[sum(b.values()) + sum(h.values()) for b in bs] for bs, h in zip(bodies, heads)]
    mean = sum(s[0] for s in sizes[:k]) / k
    vocab = set().union(*(bs[0] for bs in bodies), *heads)
    like = {w: [t for t in vocab if t == w or len(w) >= 5 and t.startswith(w)] for w in asked}   # "measure" too
    tfs = [[{w: sum(b[t] for t in like[w]) + HEADING * sum(h[t] for t in like[w]) for w in asked} for b in bs]
           for bs, h in zip(bodies, heads)]
    df: Counter = Counter()
    for bs, h in zip(bodies[:k], heads[:k]):
        df.update(set(bs[0]) | set(h))
    rarity = lambda t: math.log(1 + (k - df[t] + 0.5) / (df[t] + 0.5))   # noqa: E731
    idf = {w: weights[w] * math.log(1 + (k - n + 0.5) / (n + 0.5)) for w, n in
           ((w, sum(1 for tf in tfs[:k] if tf[0][w])) for w in asked)}
    named = set().union(*(like[w] for w in asked))
    place = MAP_WHERE if re.search(r"\bwhere\b", str(question or ""), re.I) else MAP_WEIGHT
    kinds = [KINDS[kind][1] for kind in sorted(_kinds(question))]
    total = sum(idf.values()) or 1.0
    scored = []
    for i, (tf_views, size_views, (where, _)) in enumerate(zip(tfs, sizes, found)):
        # a one-line bullet under a heading that matches isn't the answer: no passage counts as under half the mean
        score, view = max((sum(idf[w] * tf[w] * 2.2 / (tf[w] + 1.2 * (0.25 + 0.75 * max(size, mean / 2) / mean))
                               for w in asked if tf[w]), -v) for v, (tf, size) in enumerate(zip(tf_views, size_views)))
        score *= place if where.startswith("the portal's map") else 1.0
        score *= DETAIL if where.startswith(DETAILS) else 1.0
        head = headed[i] if headed else where.rsplit(" › ", 1)[-1]
        boost = 0.0
        for title in [_title_words(head)] + [_title_words(a) for a in asks[i]]:
            if score > 0 and title & named:   # by how much of the heading the question names, and of the question
                both = [w for w in asked if title & set(like[w])]
                boost = max(boost, TITLE * (sum(rarity(t) for t in title & named) / sum(rarity(t) for t in title)
                                            * sum(idf[w] for w in both) / total))
        score *= 1 + boost
        if score > 0 and any(p.search(" ".join((where, head) + tuple(asks[i]))) for p in kinds):
            score *= KIND
        if score > 0:
            scored.append((score, i, -view))
    return sorted(scored, key=lambda s: (-s[0], s[1])), idf


def _ranked(question: str, limit: int, found: List[Tuple[str, str]]) -> List[Tuple[int, int]]:
    """The passages (by index) that bear on the question, best first, each with the view (_views) it scored by."""
    return [(i, view) for _, i, view in _scored(question, found)[0][:max(1, min(8, int(limit)))]]


def _best(question: str, limit: int, found: List[Tuple[str, str]]) -> List[int]:
    """The passages (by index) that bear on the question, best first (_ranked)."""
    return [i for i, _ in _ranked(question, limit, found)]


# ------------------------------------------------------------------ what a passage is about, and what the lab has

# Makers and programs Kelvin drives through drivers of their own. A passage is about one when its where or its
# opening clause names it; the lab has one when an instrument's name, card, maker, model or address names it; a
# question names one in the words people use too ("our Zurich MFLI", "a Princeton camera", "the M2", "an NI DAQ"),
# which the driver addresses and full company names alone missed (round 3's review). A passage about makers the lab
# lacks, every one of them, is left out of an answer unless the question names one (_left_out): a pump-probe lab's
# answers ended with LightField and M Squared passages (round 3, Kenji). test_r3_help checks every driver address the
# docs name is here.
KITS = (
    r"lightfield", r"picam|\bprinceton\b|\bpixis\b|\bproem\b|isoplane",
    r"zhinst|\bzurich\b|\blabone\b|\bmfli\b",
    r"\bqd://|quantum design|multipyvu|multivu|\bppms\b|\bmpms\b",
    r"pulse ?streamer|swabian|time ?tagger",
    r"pulseblaster|spincore",
    r"\bqick\b|rfsoc|\bpynq\b",
    r"\bm2\b|m squared|solstis|ice-bloc",
    r"\bandor\b|shamrock|kymera",
    r"toptica|dlc pro",
    r"attocube|\banc300\b|\banc350\b|attodry|enspire",
    r"nidaq|\bni[- ]daq|daqmx",
    r"seabreeze|ocean (?:insight|optics)",
    r"basler|\bpylon\b",
    r"genicam",
    r"\buvc://|webcam",
    r"pharos|light conversion",
    r"\bzmq://|zeromq|\bidq\b|id ?quantique|\bid900\b|\bid1000\b",
    r"jsonrpc://|json-rpc",
    r"modbus",
    r"prologix",
    r"spectrapro|\bacton\b",
    r"\bhinds\b|pem-200",
    r"kinesis|\bmdt69|thorlabs",
)
# Programs a lab moves to Kelvin from, named in a section's headings ("From LabVIEW"): never by a point's topic, as
# `with:` is told "as Special Measure's loops set several channels" in every lab
PROGRAMS = (r"labview|\bvis?\b|ni max", r"special ?measure|smscan")


def _kits_in(text: str, table: Iterable[str] = KITS) -> Set[str]:
    return {pattern for pattern in table if re.search(pattern, str(text or ""), re.I)}


def kit(lab: Any) -> List[str]:
    """What the lab's instruments are, in words a passage about their maker would use: each one's name, card, maker,
    model and address (the lab config's too, for one not connected now). A lab with none: []."""
    out = []
    config = getattr(getattr(lab, "config", None), "instruments", None) or {}
    connected = getattr(lab, "instruments", None) or {}
    for name in list(connected) + [n for n in config if n not in connected]:
        inst, ic = connected.get(name), config.get(name)
        card = getattr(inst, "card", None)
        said = [name, getattr(card, "id", ""), getattr(card, "vendor", ""), getattr(card, "model", ""),
                getattr(ic, "card", ""), getattr(ic, "address", "")]
        out.append(" ".join(str(s) for s in said if s))
    return out


def _opening(text: str) -> str:
    """A passage's opening clause: what a point is about ("`zhinst://dev1234` for a Zurich Instruments lock-in"). A
    bold lead that ends in its own stop ("**The makers' installers stay yours:**") is that clause: what follows is the
    rule, and a maker it names is an example. Read on past the bold lead, the clause took in "(NI-DAQmx" and left the
    point out of every lab without a DAQ (round 3's review)."""
    head = re.sub(r"^(- |\d+\. )", "", text.strip())
    return re.split(r"[.:,;]\*\*|,\s|\.\s|:\s|\n", head, maxsplit=1)[0][:160]


# ------------------------------------------------------------------ the units an answer leads with, and their titles

class _Unit(NamedTuple):
    where: str
    text: str
    title: str
    first: int   # the passages it holds, by their place in _parsed()
    last: int
    path: str    # the section it is in (a section: itself)
    head: str    # what it is headed by (_headed)
    section: bool = False   # a small section whole (not a passage, or a list with its introduction)


# a sentence's end: never a title's or a Latin abbreviation's full stop ("Prof. Adeyemi" is one name; help said
# "- Adeyemi, the lab's owner, changes it" as a line of its own: review of 0.3.64)
_END = re.compile(r"(?<!\bProf)(?<!\bDr)(?<!\bMr)(?<!\bMs)(?<!\bMrs)(?<!\bSt)(?<!\bvs)(?<!\bcf)(?<!\be\.g)(?<!\bi\.e)"
                  r"[.!?](?:\*\*|\*|\)|\"|”)?(?=\s+[A-Z`*(\"“\[]|\s*$)")


def _first_sentence(text: str) -> str:
    m = _END.search(text)
    return text[:m.end()] if m else text


def _bold_lead(part: _Part) -> str:
    """A point's or a paragraph's bold lead ("- **Bring to safe** stops what runs ...", "**Limits for one
    instrument.** In Set up…"), or "" (a quick start's first step's is not what the quick start is about)."""
    bold = re.match(r"(?:- )?\*\*([^\n]{3,100}?)\*\*", part.text.strip())
    return bold.group(1).strip(" .:,") if bold else ""


def _title(part: _Part) -> str:
    """What a passage is about, in a line: its topic, its bold lead, or its first sentence (at most about 90
    characters, cut at a word)."""
    if part.topic or _bold_lead(part):
        return part.topic or _bold_lead(part)
    first = re.sub(r"^(- |\d+\. )", "", part.text.strip()).split("\n", 1)[0]
    said = _first_sentence(first).replace("**", "").strip()
    return said if len(said) <= 90 else said[:90].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def _headed(part: _Part) -> str:
    """What a passage is headed by: its topic, its bold lead, else its section's heading. "What does Bring to safe
    do?" is about the point that opens "**Bring to safe**", not every point under "In short"."""
    return part.topic or _bold_lead(part) or part.path.rsplit(" › ", 1)[-1]


def _list_of(parts: List[_Part], i: int) -> List[int]:
    """The points of the list a passage introduces: it ends "...:" ("when all of these hold:"), or it is a paragraph
    headed in bold ("**Limits for one instrument.** ..."), and points of its section follow it. [] for any other."""
    part = parts[i]
    last = part.text.rstrip().rsplit("\n\n", 1)[-1]
    if part.text.startswith("- ") or not (last.endswith(":") or "\n\n" not in part.text.strip() and (
            part.text.startswith("**") and _bold_lead(part))):
        return []
    items = []
    for k in range(i + 1, len(parts)):
        if parts[k].path != part.path or not parts[k].text.startswith("- "):
            break
        items.append(k)
    return items


def _units(parts: List[_Part]) -> List[_Unit]:
    """Each passage, each short list with its introduction, then each small section: two or more passages that fit
    SECTION_MAX together, its subsections' headings in bold. A question whose words are spread over a short list ("In
    short", "Limits for one instrument") gets the list whole."""
    out, opened = [], set()
    for i, p in enumerate(parts):   # a section's opening passage goes by its heading; the others by their own words
        title = p.path.rsplit(" › ", 1)[-1] if p.where == p.path and p.path not in opened else _title(p)
        opened.add(p.path)
        out.append(_Unit(p.where, p.text, title, i, i, p.path, _headed(p)))
    for i, p in enumerate(parts):
        items = _list_of(parts, i)
        text = "\n".join([p.text] + [parts[k].text for k in items])
        if items and len(text) <= SECTION_MAX:
            out.append(out[i]._replace(text=text, last=items[-1]))
    seen: List[str] = []
    for p in parts:
        segs = p.path.split(" › ")
        for n in range(2, len(segs) + 1):
            if " › ".join(segs[:n]) not in seen:
                seen.append(" › ".join(segs[:n]))
    for path in seen:
        held = [i for i, p in enumerate(parts) if p.path == path or p.path.startswith(path + " › ")]
        if len(held) < 2 or sum(len(parts[i].text) for i in held) > SECTION_MAX:
            continue
        chunks, under = [], path
        for i in held:
            if parts[i].path != under:
                under = parts[i].path
                chunks.append("**%s**" % under.rsplit(" › ", 1)[-1])
            chunks.append(parts[i].text)
        text = "\n\n".join(chunks)
        if len(text) <= SECTION_MAX and not any((u.first, u.last) == (held[0], held[-1]) for u in out):
            out.append(_Unit(path, text, path.rsplit(" › ", 1)[-1], held[0], held[-1], path,
                             path.rsplit(" › ", 1)[-1], True))
    return out


def _ref(unit: _Unit) -> str:
    """A unit's pointer line, as kelvin_help takes it back (whole): its where, and its title where that is not its
    where's last part."""
    return "[%s]" % unit.where + ("" if unit.where.endswith(unit.title) else " " + unit.title)


@lru_cache(maxsize=4096)
def _about(unit: _Unit) -> FrozenSet[str]:
    """The makers (KITS) a unit is about, those its where or its opening clause names (a section: its heading), and
    the programs (PROGRAMS) its section's headings name."""
    return frozenset(_kits_in(unit.where + " " + ("" if unit.section else _opening(unit.text))) | _kits_in(
        unit.path, PROGRAMS))


def _named(kit: Optional[Iterable[str]], question: str) -> Optional[Set[str]]:
    """The makers and programs the lab has (kit: kit()) or the question names; None where the lab is unknown."""
    if kit is None:
        return None
    return _kits_in(" ".join(kit)) | _kits_in(question) | _kits_in(question, PROGRAMS)


def _left_out(unit: _Unit, named: Optional[Set[str]]) -> bool:
    """Whether an answer leaves a unit out: it is about makers and none of them is named (_named), or about a program
    that isn't. Left out where the lab lacked any one of its makers, a rule on an ANC300's and an MDT69x's high
    voltages was kept from the lab with an ANC300 (round 3's review)."""
    if named is None:
        return False
    about = _about(unit)
    makers, programs = about - set(PROGRAMS), about & set(PROGRAMS)
    return bool(makers and not makers & named or programs and not programs & named)


# ------------------------------------------------------------------ a lead, whole

class _Block(NamedTuple):
    sep: str     # what came before it: "\n\n", "\n" ("" for the first)
    text: str
    group: int   # the list or table it is an item or a row of: one number for each (0: a paragraph, code)


def _blocks(text: str) -> List[_Block]:
    """Where a passage may be cut: its paragraphs, list items (sub-bullets too), steps and table rows (the header with
    the first), each with what came before it and the list or table it is part of. A code block stays whole, with
    the paragraph or step that introduces it ("Kelvin writes a plan:")."""
    raw: List[Tuple[str, str]] = []
    cur: List[str] = []
    sep, pending, code, rows = "", "", False, 0
    for line in text.split("\n"):
        if not code and not line.strip():
            if cur:
                raw.append((sep, "\n".join(cur)))
                cur = []
            pending, rows = "\n\n", 0
            continue
        rows = rows + 1 if not code and line.startswith("|") else 0
        if not code and cur and (re.match(r"^(\s*- |\d+\. )", line) or rows >= 4):
            raw.append((sep, "\n".join(cur)))
            cur = []
            pending = pending or "\n"
        if not cur:
            sep, pending = (pending if raw else ""), ""
        cur.append(line)
        if line.startswith("```"):
            code = not code
    if cur:
        raw.append((sep, "\n".join(cur)))
    out: List[_Block] = []
    kinds: List[str] = []
    for sep, block in raw:
        if out and block.startswith("```") and out[-1].text.rstrip().endswith(":"):
            out[-1] = out[-1]._replace(text=out[-1].text + sep + block)   # the example its introduction promises
            continue
        kind = "item" if re.match(r"^(\s*- |\d+\. )", block) else "row" if block.startswith("|") else ""
        group = 0 if not kind else out[-1].group if kinds and kinds[-1] == kind else len(out) + 1
        out.append(_Block(sep, block, group))
        kinds.append(kind)
    return out


def _joined(blocks: List[_Block]) -> str:
    return "".join((b.sep if k else "") + b.text for k, b in enumerate(blocks))


def _gist(block: str) -> str:
    """A block in a few words, to say what a cut left out: its bold lead, else its first words."""
    line = re.sub(r"^(\s*- |\d+\. |\|\s*)", "", block.strip().split("\n", 1)[0])
    bold = re.match(r"\*\*(.{2,60}?)\*\*", line)
    if bold:
        return bold.group(1).strip(" .:,")
    words = re.sub(r"[`*|#]", "", line).split()
    return " ".join(words[:5]) + ("…" if len(words) > 5 else "")


def _brief(block: str) -> str:
    """A list's item or a table's row by its first sentence, marked "…" where that leaves some of it out (a row's
    cells closed, its header kept)."""
    lines = block.split("\n")
    if block.startswith("|"):
        row = lines[-1].rstrip(" |")
        first = _first_sentence(row)
        return block if first == row else "\n".join(lines[:-1] + [first + " … |"])
    mark = re.match(r"^(\s*- |\d+\. )", lines[0])   # "2. **Limits.**": its sentence starts after the step's number
    mark = mark.group(0) if mark else ""
    first = mark + _first_sentence(lines[0][len(mark):])
    return block if first == block else first + " …"


def _cut_sentence(block: str, budget: int) -> str:
    """A block longer than budget, up to its last sentence's end within it (else a clause's, else a word's)."""
    head = block[:max(1, budget - 2)]
    ends = [m.end() for m in _END.finditer(head)]
    if ends and ends[-1] > budget // 3:
        return head[:ends[-1]] + " …"
    at = max(head.rfind("; "), head.rfind(", "))
    return (head[:at + 1] if at > budget // 3 else head.rsplit(" ", 1)[0]) + " …"


def _window(sizes: Any, n: int, at: int, start: int, room: int) -> Optional[Tuple[int, int]]:
    """The parts (lo, hi) around part at that fit room, from start while at is within reach of it, then on; None
    when at alone doesn't fit. sizes(a, b): the length of parts a to b."""
    lo = start
    while lo < at and sizes(lo, at) > room:
        lo += 1
    if sizes(lo, at) > room:
        return None
    hi = at
    while hi + 1 < n and sizes(lo, hi + 1) <= room:
        hi += 1
    return lo, hi


def _fit(blocks: List[_Block], focus: int, budget: int) -> Tuple[str, List[str], bool]:
    """A passage within budget, never cut mid-sentence or mid-list: whole; else each list's or table's other items
    by their first sentence (the one that matched whole); else the paragraphs, lists and tables around what matched,
    each list or table with its introduction all of it or none, from the passage's start while that is within reach,
    a short opening line kept (a map point's place, "- The **Lab** panel:"). Only a list or a paragraph longer than
    budget alone is cut inside it: between its items, or at a sentence's end. (text, what it left out in a few words
    each, whether some of the items given are by their first sentence)."""
    if len(_joined(blocks)) <= budget:
        return _joined(blocks), [], False
    whole = blocks
    blocks = [b._replace(text=_brief(b.text)) if b.group and k != focus else b for k, b in enumerate(blocks)]
    if len(_joined(blocks)) <= budget:
        return _joined(blocks), [], blocks != whole
    keep = focus > 0 and len(blocks[0].text) <= budget // 4
    start, room = (1, budget - len(blocks[0].text) - 3) if keep else (0, budget)
    spans: List[Tuple[int, int]] = []   # a list or a table, with the paragraph that introduces it: one; else a block
    for k in range(start, len(blocks)):
        b, last = blocks[k], blocks[spans[-1][1]] if spans else None
        if last is not None and b.group and (last.group == b.group or not last.group and spans[-1][0] == spans[-1][1]
                                             and last.text.rstrip().endswith(":")):
            spans[-1] = (spans[-1][0], k)
        else:
            spans.append((k, k))
    at = next(s for s, (a, z) in enumerate(spans) if a <= focus <= z)
    got = _window(lambda a, z: len(_joined(blocks[spans[a][0]:spans[z][1] + 1])), len(spans), at, 0, room)
    if got is not None:
        first, last_span = got
        while last_span > at and blocks[spans[last_span][1]].text.rstrip().endswith(":"):
            last_span -= 1   # an introduction whose list, table or example didn't fit goes with it
        lo, hi = spans[first][0], spans[last_span][1]
    else:   # what answers is longer alone: its items around the one that matched, else its sentences
        a, z = spans[at]
        inner = _window(lambda x, y: len(_joined(blocks[x:y + 1])), z + 1, focus, max(a, start), room)
        if inner is None or a == z:
            left = [_gist(b.text) for b in blocks[start:focus]] + ["the rest of this part"] + [
                _gist(b.text) for b in blocks[focus + 1:]]
            return (blocks[0].text + "\n…\n" if keep else "… " if focus else "") + _cut_sentence(
                blocks[focus].text, room), left, False
        lo, hi = inner
    left = [_gist(b.text) for b in blocks[start:lo] + blocks[hi + 1:]]
    before = (blocks[0].text + ("\n…\n" if lo > start else blocks[lo].sep)) if keep else "… " if lo else ""
    return (before + _joined(blocks[lo:hi + 1]) + (" …" if hi < len(blocks) - 1 else ""), left,
            blocks[lo:hi + 1] != whole[lo:hi + 1])


def _focus(blocks: List[_Block], idf: Dict[str, float]) -> int:
    """The block that bears most on the question (its words, by idf): what a cut keeps."""
    best, at = 0.0, 0
    for k, b in enumerate(blocks):
        words = _words(b.text)
        got = sum(weight for w, weight in idf.items()
                  if any(t == w or len(w) >= 5 and t.startswith(w) for t in words))
        if got > best:
            best, at = got, k
    while at + 1 < len(blocks) and blocks[at].text.rstrip().endswith(":"):
        at += 1   # an introduction's matter is what it introduces
    return at


def _lead(parts: List[_Part], unit: _Unit, idf: Dict[str, float], budget: Optional[int] = None) -> Dict[str, Any]:
    """A unit as an answer leads with it ({where, title, ref, text, rest, short}), as _fit gives it: whole up to
    MAX_PASSAGE, or short of it never cut mid-sentence or mid-list, rest saying what was left out. A passage that
    introduces a list ("when all of these hold:") comes with that list (the auto mode rules once ended at their
    colon), its items a list of their own."""
    blocks = _blocks(unit.text)
    items = _list_of(parts, unit.first) if unit.first == unit.last else []
    blocks += [_Block("\n", parts[k].text, len(blocks) + 1) for k in items]
    text, rest, short = _fit(blocks, _focus(blocks, idf), budget or MAX_PASSAGE)
    return {"where": unit.where, "title": unit.title, "ref": _ref(unit), "text": text, "rest": rest,
            "short": short, "span": (unit.first, unit.last + len(items))}


# ------------------------------------------------------------------ the answer, decided once

def _corpus(people: bool) -> Tuple[List[_Part], List[_Unit]]:
    """The passages and the units made of them; people: the documentation people read, the models' map of the portal
    left out (it is written for them)."""
    parts = _parsed()
    parts = [p for p in parts if not p.where.startswith("the portal's map")] if people else parts
    key = ("units", people, SECTION_MAX)
    if key not in _READ:
        _READ[key] = _units(parts)
    return parts, _READ[key]


def answer(question: str, limit: int = 4, kit: Optional[Iterable[str]] = None,
           people: bool = False) -> Optional[Dict[str, Any]]:
    """What Kelvin's documentation answers to a question, the one way kelvin_help and the portal's Help give it: the
    unit that fits it best, whole (_lead: {where, title, ref, text, rest, short}), and see_also: at most limit - 1 (and
    SEE_ALSO) pointers to the next best ({where, title, ref}), each scoring at least SEE_ALSO_SHARE of it, none inside
    or around it. kit: what the lab's instruments are (kit()): a passage about makers or a program it lacks is left out
    unless the question names one (_left_out; None: nothing known, nothing left out). people: without the models' map.
    None: nothing bears on the question.

    Also: line, the lead's sentence that answers best, when the lead is long ("" otherwise: _line); also, for a
    question that compares two things ("the difference between Bring to safe and Hands on the sample"), the other's
    passage as a lead of its own (_sides), which Sam's got half of (F344). A pointer whose line is its where alone
    has gist, its opening words: one read as an empty entry (Sam, F223)."""
    parts, units = _corpus(people)
    kit = list(kit) if kit is not None else None   # read more than once below
    found = _found(question, kit, people)
    if not found:
        return None
    top, lead, idf = found[0]
    if _imports(question):   # an import question: the import section, whatever else its words find
        lead = next((u for u in units if u.where == IMPORTS and not u.section), lead)   # (Ngozi, F113)
    got = _lead(parts, lead, idf)
    got["line"] = _line(got["text"], idf)
    given = [got.pop("span")]   # the passages the lead gives: its list's too
    also: List[Dict[str, Any]] = []
    sides = _sides(question)
    asked = sides or _parts(question)
    leads = [f[0][1] for f in (_found(side, kit, people) for side in asked) if f] if len(asked) > 1 else []
    if sides and len(leads) == 2 and leads[0] is not leads[1] and lead is not leads[0] and lead is not leads[1]:
        lead = leads[0]   # a comparison: each side's own passage, the first leading
        got = _lead(parts, lead, idf)
        got["line"] = ""
        given = [got.pop("span")]
    for other in leads:   # the other side, or another part of the question that the lead doesn't answer
        if other is not lead and not any(other.first <= b and a <= other.last for a, b in given):
            second = _lead(parts, other, idf, ALSO_MAX)
            given.append(second.pop("span"))
            also.append(dict(second, line=""))
            break
    more: List[_Unit] = []
    for s, u, _ in found[1:]:
        if len(more) >= min(SEE_ALSO, max(0, int(limit) - 1)) or s < SEE_ALSO_SHARE * top:
            break
        if any(u.first <= b and a <= u.last for a, b in given) or u.title in [lead.title] + [
                o.title for o in more] + [a["title"] for a in also]:
            continue   # inside or around what is given already, or the same again
        more.append(u)
        given.append((u.first, u.last))
    return dict(got, also=also, see_also=[{"where": u.where, "title": u.title, "ref": _ref(u), "gist": _gist_of(u)}
                                          for u in more])


def _found(question: str, kit: Optional[Iterable[str]], people: bool) -> List[Tuple[float, _Unit, Dict[str, float]]]:
    """The units that bear on the question, best first, each with its score and the question's words' idf, leaving
    out what the lab lacks (_left_out)."""
    parts, units = _corpus(people)
    names = [str(line).split()[0] for line in kit or () if str(line).split()]   # kit(): each line opens with its name
    scored, idf = _scored(question, [(u.where, u.text) for u in units], len(parts), [u.head for u in units],
                          [_asks_of(u) for u in units], names)
    named = _named(kit, question)
    return [(s, units[i], idf) for s, i, _ in scored if not _left_out(units[i], named)]


# a question that sets two things side by side: the difference between them, one against the other
_COMPARE = re.compile(r"\b(?:difference|differences|differ|differs|compare|compared|comparison|versus|vs)\b", re.I)


def _sides(question: str) -> List[str]:
    """The two things a question compares ("What is the difference between Bring to safe and Hands on the sample?",
    "Bring to safe vs Hands on"), each in its own words; [] for any other question."""
    q = str(question or "")
    if not _COMPARE.search(q):
        return []
    m = re.search(r"\bbetween\s+(.+?)\s+and\s+(.+?)\s*(?:[?.!;]|$)", q, re.I)
    if not m:
        m = re.search(r"([^,:;?.!]+?)\s+(?:vs\.?|versus|compared (?:to|with))\s+([^,:;?.!]+)", q, re.I)
    if not m:
        return []
    sides = [re.sub(r"^(?:the|a|an|what is|what's|how is)\s+", "", s.strip(), flags=re.I) for s in m.groups()]
    return sides if all(_weights(s) for s in sides) else []


# where one question ends and another begins in the same message: at a question mark, or at ", and why ..."
_NEXT = re.compile(r"\?\s*|[,;]\s+(?:and\s+)?(?=(?:why|how|what|who|whose|where|when|which|does|do|did|can|could|is|are|"
                   r"will|would|should)\b)", re.I)


def _parts(question: str) -> List[str]:
    """The questions one message asks, each with two or more words of its own ("What is the project envelope, and
    why did this plan need approval when the earlier ones didn't?"): [] for a single one. Answered by one passage, the
    other half went unanswered (Priya, F310; Sam, F344)."""
    out = [p.strip() for p in _NEXT.split(str(question or "")) if len(_weights(p)) >= 2]
    return out[:3] if len(out) > 1 else []


LINE_FROM = 900   # a lead at least this long comes with its sentence that answers best (_line): the portal's Help
#                   shows it first, kelvin_help after the passage, so its reply still opens on its pointer line (_said)
LINE_SHARE = 0.4  # ... when that sentence has at least this share of the question's words (by idf)


def _line(text: str, idf: Dict[str, float]) -> str:
    """The sentence of a long passage that answers the question best (the most of its words, by idf), "" for a short
    one or where that is its opening sentence anyway: what a beginner reads before the detail. A graphene fit's one
    line (C_g and aspect, with fix) was buried in a 700-word paragraph (Mei, F117); "what happens if the sample warms
    at field" wanted the line that says the plan stops and the field goes to safe (Tomás, Q055)."""
    if len(text) < LINE_FROM or not idf:
        return ""
    prose = re.sub(r"```.*?```", " ", text, flags=re.S)
    best, said, first = 0.0, "", True
    for block in re.split(r"\n\s*\n|\n(?=\s*(?:- |\d+\. |\|))", prose):
        body = re.sub(r"^\s*(?:- |\d+\. )", "", block.strip()).replace("\n", " ")
        if not body or body.startswith("|"):
            continue
        start = 0
        for m in list(_END.finditer(body)) + [None]:
            end = m.end() if m else len(body)
            sentence = body[start:end].strip()
            start = end
            if len(sentence) < 20:
                continue
            words = _words(sentence)
            got = sum(weight for w, weight in idf.items()
                      if any(t == w or len(w) >= 5 and t.startswith(w) for t in words))
            if got > best + 1e-9:
                best, said = got, ("" if first else sentence)
            first = False
            if m is None:
                break
    # one that says little of what was asked is no answer: "In a chat: compare the two PL spectra" for a date's order
    return said if len(said) <= 600 and best >= LINE_SHARE * sum(idf.values()) else ""


def _gist_of(unit: _Unit) -> str:
    """A pointer's opening words, for one whose line is its where alone (_ref): "" for any other."""
    if not _ref(unit) == "[%s]" % unit.where:
        return ""
    first = re.sub(r"^(?:- |\d+\. )", "", re.sub(r"```.*?```", "", unit.text, flags=re.S).strip()).split("\n", 1)[0]
    said = _first_sentence(first).replace("**", "").strip()
    if said.lower().startswith(unit.title.lower()):   # "Who may widen the lab: until ...": what follows its title
        said = said[len(unit.title):].lstrip(" .:,;—-")
    return said if len(said) <= 90 else said[:90].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def _asked_back(ref: str, units: List[_Unit]) -> Optional[_Unit]:
    """The unit a pointer line names (_ref, with or without its "- "), its where alone, or its title alone."""
    said = re.sub(r"^\s*-\s+", "", str(ref or "")).strip().strip("\"'“”").strip()
    if not said:
        return None
    m = re.match(r"^\[(.+?)\](?:\s+(.*))?$", said)
    where, title = (m.group(1).strip(), (m.group(2) or "").strip()) if m else (said, "")
    if title.startswith("— "):   # a pointer's gist (_gist_of): the line names its where alone
        title, said = "", "[%s]" % where
    exact = [u for u in units if _ref(u) == said]
    if exact:   # a heading names its section whole where that is small, else its list, else its opening passage
        return max(exact, key=lambda u: u.last - u.first)
    there = [u for u in units if u.where == where]
    if title:
        return next((u for u in there if u.title.rstrip("…") and title.rstrip("…").startswith(u.title.rstrip("…"))),
                    None)
    if there:   # a where alone: its small section whole, else its list, else its first passage
        return max(there, key=lambda u: u.last - u.first)
    return next((u for u in units if u.title == said), None) if not m else None


def whole(ref: str, people: bool = False) -> Optional[Dict[str, Any]]:
    """A unit by its pointer line (answer's ref), as an answer's lead is (_lead), or None when the line names none."""
    parts, units = _corpus(people)
    unit = _asked_back(ref, units)
    if unit is None:
        return None
    got = _lead(parts, unit, {})
    got.pop("span")
    return dict(got, line="", also=[], see_also=[])


def slug(heading: str) -> str:
    """A heading's anchor as GitHub writes it, and the documentation's links name it: "The lab owner's PIN" is
    the-lab-owners-pin."""
    words = re.sub(r"[^\w\- ]", "", str(heading or "").strip().lower().replace("`", ""))
    return words.replace(" ", "-")


_LINK = re.compile(r"^(?:\./)?([\w.-]+\.md)?(?:#([\w-]+))?$")


def anchored(link: str, doc: str = "", people: bool = False) -> Optional[Dict[str, Any]]:
    """A link of the documentation to one of its sections ("#the-rules", "safety.md#lab-roles", "quickstart.md"), as
    Help opens it: that section's unit whole, as a pointer line asked back gives it (whole); doc: the document a
    link without one is in ("" for any). None for a link that names no heading. Help showed "[The rules](#the-rules)"
    as raw text, and its links went nowhere (Jordan, F019, F033)."""
    m = _LINK.match(str(link or "").strip())
    if not m or not (m.group(1) or m.group(2)):
        return None
    name, anchor = m.group(1) or doc, m.group(2) or ""
    paths: List[str] = []
    for p in _corpus(people)[0]:
        if name and not p.path.startswith(name + " › ") or p.path in paths:
            continue
        paths.append(p.path)
    for path in paths:
        segs = path.split(" › ")
        for n in range(2, len(segs) + 1):
            if not anchor or slug(segs[n - 1]) == anchor:
                return whole("[%s]" % " › ".join(segs[:n]), people)
    return None


# what kelvin_help says when a lead's list is each item's first sentence, or it was cut, and before its pointers
SHORT = ("(Items of a list or rows of a table marked … are by their first sentence: kelvin_help with an item's "
         "words gives it whole.)")
CUT = "(Cut here. Also in this passage: %s. kelvin_help with words from one of them gives that part.)"
MORE = "See also (kelvin_help with one of these lines gives it whole):"
LINE = "The line that answers it: %s"
ALSO = "And the other side of the question:"


def _left(rest: List[str]) -> str:
    """What a cut left out, in a line: its parts' heads, the first eight."""
    return "; ".join(rest[:8]) + ("; …" if len(rest) > 8 else "")


def _pointer(p: Dict[str, Any]) -> str:
    """A See also line: its ref, and for one that is its where alone, its opening words after a dash."""
    return p["ref"] + (" — " + p["gist"] if p.get("gist") else "")


def _said(got: Dict[str, Any]) -> str:
    """kelvin_help's reply: the passage under its pointer line (asked back, it comes whole), its notes, the line of it
    that answers (the portal's Help shows that line first: a person reads it before the detail; the model reads the
    reply whole, and a reply still opens with its pointer line), the other half of a two-part question, the pointers."""
    out: List[str] = []
    for k, one in enumerate([got] + list(got.get("also") or [])):
        out += [ALSO] if k else []
        out.append("%s\n%s" % (one["ref"], one["text"]))
        out += [SHORT] if one["short"] else []
        out += [CUT % _left(one["rest"])] if one["rest"] else []
        out += [LINE % one["line"]] if one.get("line") else []
    if got["see_also"]:
        out.append(MORE + "\n" + "\n".join("- " + _pointer(p) for p in got["see_also"]))
    return "\n\n".join(out)


# ------------------------------------------------------------------ the reply: the one line a person acts on, first

# kelvin_help opens with the one sentence a person acts on: which tool, where to click, or who may (the roles table),
# then at most REPLY_LINES lines of the passage, then where the whole of it is. Round 6 read a 600-word PIN passage for
# "who can change the interlock" with its one clause in the middle, a rule about reports for "why is there no signal?",
# the PIN rule for "can a student widen the limits?" while the roles table says no, PIN or not, and a "where do I
# narrow the limits" answered with who may (Tomás, Mei, Elena, Prof. Adeyemi, Dr. Larsen, Ngozi).
REPLY_LINES = 5     # lines after the first, at most
LINE_CHARS = 260    # a line, at most: cut at a sentence's end, else a clause's

# What a tool shows, said one way wherever help names it, with words its reply has (tests/test_r7_words.py finds them
# in what the tool returns in the simulated lab): help said sample_history shows a device's protection, which only
# lab_status does (Mei, W008).
SHOWS = {
    "lab_status": ("what is away from safe now, the alarms on, and the mounted device with its protection (its gate "
                   "limits and leakage stop)", ("away from safe", "mounted device", "is protected")),
    "sample_history": ("the device's mounts and runs, oldest first; not its protection", ("mounted", "runs")),
    "health_check": ("each instrument's identity, errors and sanity readings: ok, or what is wrong", ("ok",)),
}


def shows(tool: str) -> str:
    """"<tool> shows <what it shows>" (SHOWS), the one way help says it."""
    return "%s shows %s" % (tool, SHOWS[tool][0])


# "is my sample okay?", "how do I know my graphene device is protected?": the sample as it is now, which no passage
# knows (Mei, F289, F296, W008)
_SAMPLE_NOW = re.compile(r"\b(?:is|are)\s+(?:my|the|our|this)\s+(?:[\w-]+\s+)?(?:sample|device|chip|flake|gate)s?\s+"
                         r"(?:still\s+)?(?:ok|okay|fine|alright|all right|safe|damaged|broken|dead|alive|protected)\b",
                         re.I)
SAMPLE = [shows("lab_status") + ".",
          "Not protected yet: in the Lab panel, under **Sample**, press **Protect this device…** before you sweep "
          "its gate.",
          shows("sample_history") + ".",
          "After a guard's trip nothing drives that gate until someone says **Device checked**."]
# "why is there no signal on my lock-in?": a checklist that starts where the answer is, lab_status (Mei, F109)
_SIGNAL = re.compile(r"\b(?:no|zero|flat|weak|lost|missing|tiny)\s+(?:signal|data|response|counts?|peak|readings?)\b|"
                     r"\b(?:signal|reading|lock-?in)\b[^.?!]{0,40}\b(?:is|stays|reads?|shows?)\s+(?:zero|0|nothing|"
                     r"only noise|noise|flat)\b|\bonly (?:measures? |reads? )?noise\b|\bnothing above the noise\b",
                     re.I)
# what any instrument's no signal asks first: its drive (the excitation) and the output switch, in lab_status; a VNA's
# -30 dBm is a drive below 0 (review of 0.3.64: "above 0" was a lock-in's word for every instrument)
SIGNAL = ["No signal: lab_status first. Is the drive (the excitation) set and its output on (output, rf, emission)? "
          "A level marked (not applied) never reaches the sample.",
          "measurement_chain says how the sample is wired: which reading is its signal and what excites it; a card "
          "warns when a plan reads it with the excitation at 0.",
          "health_check <instrument> says whether the instrument answers as it should (" + SHOWS["health_check"][0]
          + ")."]
LOCKIN = ("The lock-in's sensitivity and time constant are in lab_status too: a range far above the signal reads only "
          "noise.")
# a question about the lab as it is now: lab_status has the answer, the documentation only how it works
_NOW = re.compile(r"\b(right now|currently|at the moment|at present)\b", re.I)
_IS_ON = re.compile(r"^\s*(is|are)\b[^?]*\b(on|off|running|locked|mounted|set)( now| yet)?\s*(\?|$)", re.I)
# "Is there a way to keep the gate on?", "is it possible to leave the laser on": how it works, not how it is
_HOW_TO = re.compile(r"\b(a way|any way|possible|how (do|does|can|could|would|should|to)|can (i|we|you|kelvin)|"
                     r"could (i|we|you|kelvin)|(ok|okay|safe|allowed) to)\b", re.I)
NOW = "lab_status says how the lab is now: auto mode, Hands on the sample, alarms, what is on."
# "Can a trainee change the lock-in amplitude without a card if it is inside the project envelope?": what goes ahead
# without asking, the envelope's or auto mode's line, never the roles table's row of a card (review of 0.3.64: help said
# "Trainee: no" for a change the gate let through with no card)
_UNASKED = re.compile(r"(?=.*\b(?:envelope|trust|auto[ -]mode|auto)\b).*(?:\bwithout (?:a |an |any |me |my |the )?"
                      r"(?:card|asking|approval|approving|confirm\w*|yes)|\bneeds? (?:a |an |any )?(?:card|approval)\b|"
                      r"\bno card\b)", re.I | re.S)
_GOES = re.compile(r"\bwithout asking\b|\bgoes ahead\b|\bback to asking\b", re.I)
# a sentence a reply never opens with: one whose "it" or "this" is in the sentence before ("Once it is set, ...")
_PRONOUN = re.compile(r"^\W*(?:it|its|it's|this|that|these|those|they|them|their|then|there|here|so|once it|both)\b",
                      re.I)
# "How do I bring in data files from another lab (CSV with dates, European decimal commas)?": the import section
# (Ngozi, F113)
_IMPORT = re.compile(r"\b(?:import(?:ed|ing|s)?|bring in|bring over|read in|load)\b[^.?!]{0,80}\b(?:files?|data|csv|"
                     r"tsv|xlsx|excel|exports?|logs?)\b|\bdata from (?:another|other)\b|"
                     r"\bfiles? from (?:another|other)\b", re.I)
# ... but only of data from outside Kelvin: "load my run's data into my own Python with h5py" is a run of its own
# (review of 0.3.64: both were told to import them)
_OUTSIDE = re.compile(r"\b(?:another|other|different|third-party)\b|\bexport(?:s|ed)?\b|\b(?:csv|tsv|xlsx|excel|txt|"
                      r"dat|origin|igor|labview|ppms|spreadsheet)\b|\bfiles?\b|\bimport(?:ed|ing|s)?\b", re.I)
_OWN_RUN = re.compile(r"\brun'?s data\b|\bdata of (?:a|an|my|our|the|this|that) (?:kelvin )?run\b|"
                      r"\bkelvin(?:'s)? runs?\b|\brun\.h5\b|\bh5py\b|\b(?:my|our|this|that) runs? (?:into|in|with)\b",
                      re.I)


def _imports(question: str) -> bool:
    """A question of bringing data from outside Kelvin in (the import section), never of reading Kelvin's own runs."""
    q = str(question or "")
    return bool(_IMPORT.search(q) and _OUTSIDE.search(q) and not _OWN_RUN.search(q))



IMPORTS = "data.md › Plans, data and reports › Your data › Data from other programs"
IMPORT = ('In a chat say "import these files" (or attach them with the paperclip): import_data makes each a run you '
          'fit and plot like your own.')
# "Where do I narrow the lab's limits?", "which button ...": the place, in the portal's words (Dr. Larsen, F077)
_WHERE = re.compile(r"\bwhere\b|\bwhich (?:button|menu|tab|pane|panel|page|setting)\b|\bclick\b", re.I)
_HOW = re.compile(r"\bhow (?:do|can|could|should|would) (?:i|we|you)\b|\bhow to\b", re.I)
# a sentence that says where in the portal: a path (Settings → Instruments) or a place's bold name with where it is
# (an arrow between names: "[-5, 5] → [-150, 150]" is a limit widened, no place: review of 0.3.64)
_PATH = re.compile(r"(?-i:(?:\*\*|\b[A-Z][\w…']*)\s*→\s*(?:\*\*|[A-Z]))|"
                   r"\b(?:in|under|beside|on|from|at the (?:top|bottom|foot) of) the \*\*|\(in the \w+|"
                   r"\bin the portal \(|\b(?:under the message box|next to the model picker|under the top bar|"
                   r"in the notice row)\b", re.I)
ROLES = "safety.md › Safety › The rules › Lab roles"
# a question's words for a row of the roles table: an interlock or a watch is the lab config's, a yes is a request's
ROW_WORDS = {"interlock": "config", "interlocks": "config", "watch": "config", "watches": "config", "guard": "config",
             "envelope": "config", "rate": "config", "approve": "request", "approval": "request",
             "confirm": "request", "confirming": "request", "card": "request", "cards": "request", "widen": "limits",
             "raise": "limits",
             "narrow": "limits", "protect": "protection", "lift": "protection", "auto": "auto", "unlock": "unlock",
             "terminal": "terminal", "role": "roles", "roles": "roles", "notification": "hears", "pin": "",
             "script": "request", "scripts": "request", "plan": "request", "plans": "request", "queue": "request"}
# a question of who may: a modal beside who, a role or I ("Can I raise my device's gate limit above 9 V?"); "who set
# it?" asks who did, which the record has, and "I need to measure up to 40 K" is what they want, not who may
_MAY = re.compile(r"\b(?:who|students?|trainees?|operators?|owners?|postdocs?|phd)\b[^.?!]{0,30}?\b"
                  r"(?:can|may|could|must|has to|have to|needs? to|is allowed|are allowed)\b|"
                  r"\b(?:i|we)\b[^.?!]{0,30}?\b(?:can|may|could|am allowed|are allowed)\b|"
                  r"\b(?:can|may|could)\s+(?:a |an |my |our |the )?(?:i|we|students?|trainees?|operators?|owners?|"
                  r"postdocs?)\b|\bwho (?:approves|confirms|unlocks|decides)\b", re.I)


def _role_rows() -> List[Tuple[str, Tuple[str, str, str]]]:
    """The roles table of safety.md (Lab roles): each row's what, and who may: (trainee, operator, owner)."""
    if "roles" not in _READ:
        rows = []
        for p in _parsed():
            if p.path != ROLES:
                continue
            for line in p.text.splitlines():
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                if len(cells) == 4 and cells[0] and not set(cells[0]) <= set("-: "):
                    rows.append((cells[0].replace("**", ""), (cells[1], cells[2], cells[3])))
        _READ["roles"] = rows
    return list(_READ["roles"])


_ROW_STOP = {"trainee", "operator", "owner", "student", "pin", "lab", "person", "kelvin", "need", "say", "want", "way",
             "own", "one", "without", "sure", "sample"}


def _row_words(text: str, asked: bool = True) -> Set[str]:
    """A text's words as a row of the roles table is matched by: an instrument's key (tc.T_sample) left out; asked: a
    question's, with the table's word for each of ROW_WORDS."""
    text = re.sub(r"\b\w+[._]\w+\b|\bno yes\b", " ", str(text).lower())
    words = {w for w in _WORD.findall(text) if len(w) > 1 and w not in _STOP}
    rows = {ROW_WORDS[w] for w in words if ROW_WORDS.get(w)} if asked else set()
    # "who has to approve it" of a limit raised asks who may raise it, not who says yes to a card
    words |= rows - {"request"} if rows - {"request"} else rows
    words -= {w for w in ("approve", "approval", "confirm") if rows - {"request"}}
    return {_stem(w) for w in words} - {_stem(w) for w in _ROW_STOP}


# a row's words that alone pick no row: "change the lock-in amplitude without a card" is no question of the limits' row
# or a request's (review of 0.3.64)
_ROW_WEAK = {"change", "card", "run", "set", "turn", "make"}


def _cells_said(what: str, names: Sequence[str], cells: Sequence[str]) -> str:
    """A table's row in one line, each cell with its column's name, equal cells together: "Turn on auto mode —
    Trainee: no; operator and owner: with the PIN." (a row without names: "What — a; b")."""
    groups: List[Tuple[List[str], str]] = []
    for name, cell in zip(list(names) + [""] * len(cells), cells):
        if groups and groups[-1][1] == cell and name:
            groups[-1][0].append(name.lower())
        else:
            groups.append(([name.lower()] if name else [], cell))
    said = "; ".join(("%s: %s" % (", ".join(g[:-1]) + " and " + g[-1] if len(g) > 1 else g[0], cell)) if g else cell
                     for g, cell in groups if cell)
    said = said[:1].upper() + said[1:]
    return "%s — %s" % (what[:1].upper() + what[1:], said) if said else what


def _lab_state(here: str) -> str:
    """The lab's state of who may (LabRuntime.who_here's words): "nopin", "noroles", or "roles" (the table as written,
    also where nothing says otherwise)."""
    if re.search(r"\bno lab owner's PIN is set\b", str(here or "")):
        return "nopin"
    return "noroles" if re.search(r"\bthere are no roles\b", str(here or "")) else "roles"


def _roles_said(question: str, here: str = "") -> List[str]:
    """For a question of who may, or of what a trainee may: the roles table's rows it asks about, a line each, as the
    table says them ("Turn on auto mode — Trainee: no; operator and owner: with the PIN."). The table is the one
    Kelvin goes by (accounts.MAY); a trainee who learnt the PIN still can't widen the lab, which the PIN rule alone
    never said (Prof. Adeyemi, F304). here (LabRuntime.who_here, _lab_state): without roles whoever has the PIN is
    the owner, so a row says the owner's cell alone; with no PIN set a row the PIN guards holds for no one, and here,
    the lab as it is, is said instead ("anyone at this computer widens limits"; review of 0.3.64)."""
    q, state = str(question or ""), _lab_state(here)
    if not _MAY.search(q):
        return []
    rows = _role_rows()
    picked: List[int] = []
    said = [s for s in re.split(r"[?;!]\s*|\.\s+", q) if s.strip()]
    # what isn't asked is context, but for what "it" stands for: "How do I raise the laser power limit? Who has to
    # approve it?" asks who may raise it (the limits' row), never who says yes to a card
    asking = [(said[k - 1] + " " + s if k and re.search(r"\b(?:it|that|this|them)\W*$", s, re.I) else s)
              for k, s in enumerate(said) if _MAY.search(s)]
    parts = [p for s in asking for p in re.split(r",?\s+(?:or|and)\s+", s)]   # each thing asked, its row:
    weak = {_stem(w) for w in _ROW_WEAK}
    for part in sorted(parts, key=lambda p: not _MAY.search(p)):   # what is asked of whom first
        asked = _row_words(part)
        scored = sorted(((len((asked & _row_words(what, False)) - weak), len(asked & _row_words(what, False)), -k)
                         for k, (what, _) in enumerate(rows)), reverse=True)
        if scored and scored[0][0] and -scored[0][2] not in picked:
            picked.append(-scored[0][2])
    chosen = [rows[k] for k in picked[:2]]
    if state == "nopin" and any("PIN" in cells[2] for _, cells in chosen):
        return [here]
    if state != "roles":   # no roles: everyone is as the owner is, with the PIN for what it guards
        return ["%s." % _cells_said(what, (), cells[2:]) for what, cells in chosen]
    return ["%s." % _cells_said(what, ("Trainee", "operator", "owner"), cells) for what, cells in chosen]


# a task's place, as refusals say it (accounts.WHERE), by the words of the task: what a button there is called
_WHERE_OF = (("unlock", r"\bunlock"), ("roles", r"\b(?:roles?|operators?|trainees?)\b"),
             ("auto", r"\bauto[ -]?mode\b"), ("protect", r"\bprotect|\bprotection\b|\bdevice'?s?\b"),
             ("config", r"\b(?:interlocks?|watch(?:es)?|guards?|lab config|rates?)\b"),
             ("widen", r"\blimits?\b"))
_WHERE_MARK = {"widen": "Limits…", "protect": "Protect this device…|Change…", "config": "Set up…",
               "auto": "approval mode|Auto for low risk", "unlock": "Unlock…", "roles": "Lab roles"}


def _where_key(text: str) -> str:
    """The accounts.WHERE key of a task in words ("raise the laser power limit": widen), "" for none."""
    return next((k for k, pat in _WHERE_OF if re.search(pat, str(text or ""), re.I)), "")


def _where_said(key: str) -> str:
    """accounts.WHERE[key] as a reply's line: "In the portal: Limits… in Lab → Set up…."."""
    from .accounts import WHERE
    said = re.sub(r"^(?:with|in) ", "", WHERE[key]) if key in WHERE else ""
    return ("In the portal: %s" % said) + ("" if said.endswith(("…", ".")) else ".") if said else ""


def _row_where(row: str, question: str) -> str:
    """The WHERE key of what a row of the roles table is done, by the question's words for the "Change limits" row:
    "Who can change the interlock and how?" said who may and never where (Tomás, F331). "" for a row with no place."""
    return ("auto" if row.startswith("Turn on auto mode") else "unlock" if row.startswith("Unlock") else
            "roles" if row.startswith("Change the roles") else "" if not row.startswith("Change limits") else
            (_where_key(re.sub(r"\b(?:roles?|operators?|trainees?|unlock\w*|auto[ -]?mode)\b", "", question))
             or "config"))


# an italic example inside a sentence ("*approved by Cy (portal) with Ben (operator) at 14:02:11*"): a sentence never
# ends inside one, so no line of a reply is half an example naming the docs' people as this lab's
_ITALIC = re.compile(r"(?<![*\w])\*(?!\*)[^*\n]+?(?<!\*)\*(?![*\w])")


def _table_said(rows: List[str]) -> List[str]:
    """A markdown table's rows, a line each with its columns' names (_cells_said); its header row and a row said
    before left out."""
    # a row's cells: split at each | outside `code` ("Cells are split at tabs, commas, `|` or spaces")
    cells = [[c.strip() for c in re.split(r"(?<!\\)\|(?=(?:[^`]*`[^`]*`)*[^`]*$)", r.strip().strip("|"))] for r in rows]
    cells = [c for c in cells if c and any(x.strip() for x in c)]
    names: Sequence[str] = ()
    if len(cells) >= 2 and all(set(x) <= set("-: ") for x in cells[1]):   # a header, then its rule
        names, cells = [n.replace("**", "") for n in cells[0][1:]], cells[2:]
    out: List[str] = []
    for c in cells:
        if all(set(x) <= set("-: ") for x in c) or not c[0]:
            continue
        # a cell of several sentences, a line each ("Tables: CSV — decimal commas ..."); a table of two columns needs
        # no column's name
        line = _cells_said(c[0], names if len(c) > 2 else (), c[1:]) if len(c) > 1 else c[0]
        what, _, rest = line.partition(" — ")
        for said in ([what + " — " + x for x in _sentences(rest)] or [line]) if len(c) == 2 else [line]:
            if said not in out:
                out.append(said)
    return out


def _sentences(text: str) -> List[str]:
    """A passage's statements, in order: each list item's and paragraph's sentences, each table row as one line with
    its columns' names ("What — Trainee: no; operator and owner: with the PIN"), code left out."""
    prose = re.sub(r"```.*?```", " ", str(text), flags=re.S)
    out: List[str] = []
    for block in re.split(r"\n\s*\n|\n(?=\s*(?:- |\d+\. ))", prose):
        runs: List[Tuple[bool, List[str]]] = []
        for line in block.strip().splitlines():   # a table, and the prose around it, each on its own
            table = line.strip().startswith("|")
            if runs and runs[-1][0] == table:
                runs[-1][1].append(line)
            else:
                runs.append((table, [line]))
        for table, got in runs:
            if table:
                out += [s for s in _table_said(got) if s not in out]
                continue
            body = re.sub(r"^\s*(?:- |\d+\. )", "", "\n".join(got).strip()).replace("\n", " ")
            inside = [m.span() for m in _ITALIC.finditer(body)]
            start = 0
            for m in [m for m in _END.finditer(body) if not any(a < m.start() < b - 1 for a, b in inside)] + [None]:
                end = m.end() if m else len(body)
                said = body[start:end].strip()
                start = end
                if len(said) >= 3:
                    out.append(said)
                if m is None:
                    break
    return out


def _short(line: str) -> str:
    """A line within LINE_CHARS, cut at a sentence's or a clause's end."""
    line = re.sub(r"\s+", " ", str(line)).strip()
    return line if len(line) <= LINE_CHARS else _cut_sentence(line, LINE_CHARS)


def _bearing(sentence: str, idf: Dict[str, float]) -> float:
    words = _words(sentence)
    return sum(weight for w, weight in idf.items() if any(t == w or len(w) >= 5 and t.startswith(w) for t in words))


# a sentence of who may, never a place, though it names one in passing ("**Who may widen the lab:** until a lab
# owner's PIN is set (Settings → **Instruments**), anyone ..." was "where do I unlock Hands on the sample": review of
# 0.3.64)
_WHO_LEAD = re.compile(r"^\W*(?:who\b|whoever\b|until a\b|anyone\b|only an?\b|what a trainee\b)", re.I)


def _is_place(sentence: str) -> bool:
    return bool(_PATH.search(sentence)) and not _WHO_LEAD.search(sentence)


def _paths() -> List[Tuple[str, str]]:
    """Every sentence of the documentation and the map that says where in the portal (_is_place), with its where."""
    if "paths" not in _READ:
        _READ["paths"] = [(s, p.where) for p in _parsed() for s in _sentences(p.text) if _is_place(s)]
    return list(_READ["paths"])


# what a question of where or how asks to do: "where do I narrow the lab's limits so no student can ...", its task alone
# (its details, a setpoint above 25 K, are what the place is for, not where it is)
_TASK = re.compile(r"\b(?:where|how) (?:do|can|could|should|would) (?:i|we|you) (.+?)"
                   r"(?:\s+(?:so|so that|to make|for|because|when|if|while|without)\b|[,?;:]|$)", re.I)


def _task(question: str) -> str:
    """What a question of where or how asks to do (_TASK), "" for none."""
    m = _TASK.search(str(question or ""))
    return m.group(1) if m else ""


def _place(question: str, idf: Dict[str, float], text: str = "", share: float = 0.2, title: str = "") -> str:
    """The sentence that says where in the portal what the question asks is: in text (the passage that answers), else
    anywhere (a question of where), scored by the question's task (_TASK). title: text is the portal map's point of
    that place, so a line naming a button there counts, said with the place ("The Lab panel: ... **Approve**"); "where
    do I approve a request" got the phone's line from elsewhere (test_ux_page). "" where none says it."""
    m = _TASK.search(str(question or ""))
    vague = m is None or re.search(r"\b(?:it|them|that|this|one|those)(?:\s+(?:up|in|out|on|off|back))?$",
                                   m.group(1).strip(), re.I)
    if vague and not text and not re.search(r"\bwhere\b", str(question or ""), re.I):
        return ""   # "how do I set it up": no task to find a place for anywhere
    task = set() if vague else set(_weights(m.group(1)))
    idf = {w: v for w, v in idf.items() if w in task} or idf
    pool = [(s, "") for s in _sentences(text) if _is_place(s) or title and "**" in s and not _WHO_LEAD.search(s)] \
        if text else _paths()
    best, said = 0.0, ""
    for s, where in pool:   # a long sentence names more words for being long: counted for less
        got = (_bearing(s, idf) + 0.5 * _bearing(where, idf)) / (1 + len(s) / 600)
        if got > best + 1e-9 or abs(got - best) <= 1e-9 and said and len(s) < len(said):
            best, said = got, s
    total = sum(idf.values()) or 1.0
    if best < share * total:
        return ""
    return said if not title or _PATH.search(said) or title.lower() in said.lower() else "%s: %s" % (title, said)


def _anchor(where: str) -> str:
    """A passage's section as a link of the documentation ("safety.md#lab-roles"); "" for the models' map."""
    segs = str(where).split(" › ")
    if not segs[0].endswith(".md"):
        return ""
    heads = segs[1:]
    return segs[0] + ("#" + slug(heads[-1]) if len(heads) > 1 else "")


def _rules_of(question: str, instruments: Iterable[str]) -> List[str]:
    """For a question that names some of the lab's instruments by their names: where this lab's own rules for them
    are. The documentation says how rules work, never how this lab set them: "How is the laser protected? Who approves
    laser changes and what does the lab watch on T_sample do?" got the page on protecting a device."""
    said = _names_in(question, instruments)   # never a unit after a number ("60 mW" isn't the lab's mw)
    named = [n for n in instruments if str(n).lower() in said]
    if not named:
        return []
    # what auto mode may do is a range on most drives, auto: never on some (a laser's): never "auto: never" for all
    return ["describe_instrument %s has this lab's own rules for %s: limits, guards, interlocks, the lab watches on "
            "%s and its auto range." % (named[0] if len(named) == 1 else "(each of %s)" % ", ".join(named),
                                        named[0] if len(named) == 1 else "them",
                                        "it" if len(named) == 1 else "them")]


def _unasked(text: str, idf: Dict[str, float]) -> str:
    """The line that says what goes ahead without asking (the envelope's, auto mode's), in text if it has one, else in
    the documentation, by its bearing on the question."""
    def goes(said: List[str]) -> List[str]:   # a line whose "them" is the sentence before's, with it
        return [(said[k - 1] + " " + s if k and re.search(r"\binside (?:them|it)\b", s) else s)
                for k, s in enumerate(said) if _GOES.search(s)]
    pool = goes(_sentences(text))
    if not pool:
        if "goes" not in _READ:
            _READ["goes"] = [s for p in _parsed() for s in goes(_sentences(p.text))]
        pool = list(_READ["goes"])
    return max(pool, key=lambda s: (_bearing(s, idf) / (1 + len(s) / 300), -len(s)), default="")


def reply(question: str, limit: int = 4, instruments: Iterable[str] = (), kit: Optional[Iterable[str]] = None,
          here: str = "") -> Dict[str, Any]:
    """kelvin_help's answer in its parts, decided in one place: first, the one line a person acts on (a tool, a place in
    the portal, who may: the roles table); notes, a line each (a checklist, this lab's people, an instrument's own
    rules); the passage that answers (answer()) cut to at most REPLY_LINES lines all told (lines); its link in the
    documentation (anchor); see_also. {} where nothing in the documentation bears on it."""
    q = str(question or "")
    lab = list(kit) if kit is not None else None
    got = answer(q, limit, lab)
    if got is None:
        return {}
    found = _found(q, lab, False)
    idf = found[0][2] if found else {w: 1.0 for w in _weights(q)}
    forced = got["where"] == IMPORTS and _imports(q)
    notes: List[str] = []
    unasked = bool(_UNASKED.search(q))
    roles = [] if unasked else _roles_said(q, here)
    where = bool(_WHERE.search(q)) and not _about_now(q)
    how = bool(_HOW.search(q))
    # where in the portal: anywhere for a question of where, else in the passage that answers or, said plainly, anywhere
    mapped = got["title"] if got["where"].startswith("the portal's map") else ""   # a place's own point first
    place = (_place(q, idf, got["text"], 0.45, mapped) or _place(q, idf)) if where else (
        _place(q, idf, got["text"]) or _place(q, idf, share=0.45)) if how else ""
    if forced:   # an import question, whatever its words of where, of no data or of who
        first = IMPORT
    elif (where or how) and roles and (lambda k: k and not (place and re.search(_WHERE_MARK[k], place)))(
            next((k for k in (_row_where(r, q) for r in roles) if k), "")):
        # how to do what a row says, and who may: the row's own place (as refusals say it) first, the rows after it;
        # "How do I raise the device's limit, and who has to approve it?" got the history's line (Ravi, F134)
        first = _where_said(next(k for k in (_row_where(r, q) for r in roles) if k))
        notes = roles[:2]
    elif place and (where or how):   # the place first, who may after it
        first, notes = "In the portal: " + re.sub(r"^\s*(?:- |\d+\. )", "", place), roles[:2]
    elif _SAMPLE_NOW.search(q) or re.search(r"\bhow do i know\b[^?]*\b(?:protected|safe|okay|ok)\b", q, re.I):
        first, notes = SAMPLE[0], SAMPLE[1:]
    elif _SIGNAL.search(q):   # the lock-in's own line only for a lock-in
        first, notes = SIGNAL[0], ([LOCKIN] if re.search(r"\block-?in\b", q, re.I) else []) + SIGNAL[1:]
    elif unasked and not _about_now(q):
        first = _unasked(got["text"], idf)
    elif roles:   # who may, then where it is done (a question of how or where), then this lab's people
        first, notes = roles[0], roles[1:]
        if re.search(r"\b(?:how|where)\b", q, re.I):
            notes += [_where_said(k) for k in dict.fromkeys(_row_where(r, q) for r in roles if r != here) if k][:1]
    elif _about_now(q):
        first = NOW
    elif (where or how) and _where_key(_task(q)) not in ("", "config") and \
            not re.match(r"(?:know|tell|check|see|find out)\b", _task(q)):   # (a watch has Lab → Watches too)
        first = _where_said(_where_key(_task(q)))   # no passage says where to do it: the task's place (accounts.WHERE)
    else:   # the passage's line that bears most on the question: never an example quoted for the chat, nor a line
        # whose "it" is in the line before; of "how do I mark it as computed", the line that says its task (Elena)
        said = [s for s in _sentences(got["text"]) if not s.startswith(('"', "“", "*")) and not _PRONOUN.match(s)]
        task = {w: v for w, v in idf.items() if w in set(_weights(_task(q)))}
        best = max(said, key=lambda s: (_bearing(s, task), _bearing(s, idf)), default="")
        first = best if best and _bearing(best, idf) > 0 else (_sentences(got["text"]) or [got["title"]])[0]
    who = roles or "who" in _kinds(q)   # this lab's people beside who may, once
    notes += ([here] if here and who and here != first and here not in notes else []) + _rules_of(q, instruments)
    # the other half of a two-part question, by its line that bears most on it (none beside a checklist)
    also = [a for a in got.get("also") or [] if a["ref"] != got["ref"]][:0 if first in (SAMPLE[0], SIGNAL[0]) else 1]
    room = max(1, REPLY_LINES - len(notes) - len(also))
    said = [s for s in _sentences(got["text"]) if s.strip() != first.strip() and s not in first]
    if len(said) > room:   # the lines that bear most on the question, in the passage's order
        keep = sorted(sorted(range(len(said)), key=lambda k: (-_bearing(said[k], idf), k))[:room])
        said = [said[k] for k in keep]
    lines_of = lambda a: [s for s in _sentences(a["text"]) if s.strip("*. :") != a["title"]]   # noqa: E731
    return {"first": _short(first), "notes": [_short(n) for n in notes], "ref": got["ref"],
            "lines": [_short(s) for s in said], "anchor": _anchor(got["where"]),
            "also": [{"ref": a["ref"], "line": _short(max(lines_of(a), key=lambda s: _bearing(s, idf)))}
                     for a in also if lines_of(a)],
            "see_also": list(got.get("see_also") or [])[:2]}


WHOLE = "(%skelvin_help with the [line] above gives the whole passage.)"


def said_reply(got: Dict[str, Any]) -> str:
    """reply() as kelvin_help says it: the line that acts, its notes, the passage's pointer line and its lines, where
    the whole is, and at most two pointers."""
    head = "\n".join([got["first"]] + ["- " + n for n in got["notes"]])
    out = [head, "\n".join([got["ref"]] + ["- " + s for s in got["lines"]])]
    out += ["%s\n%s" % (ALSO, "\n".join("%s %s" % (a["ref"], a["line"]) for a in got["also"]))] if got["also"] else []
    out.append(WHOLE % ("Docs: %s. " % got["anchor"] if got["anchor"] else ""))
    if got["see_also"]:
        out.append(MORE + "\n" + "\n".join("- " + _pointer(p) for p in got["see_also"]))
    return "\n\n".join(out)


def _about_now(question: str) -> bool:
    """A question about the lab as it is now: "Is auto mode on right now?", "are the outputs on?"."""
    return bool(_NOW.search(question) or _IS_ON.search(question) and not _HOW_TO.search(question))


# a question of the envelope in force, or of a change that went ahead with no card (Dr. Larsen, F011)
_ENVELOPE_Q = re.compile(r"\benvelope\b|without (?:a |any )?(?:card|asking|approval)|\bno card\b", re.I)
ENVELOPE_CHANGE = ("the owner changes it: an instrument leaves it with trust: ask in Lab → Set up… (the owner's PIN); "
                   "its ranges and not_for_trainees are in the envelope file the server was started with")


def envelope_line(envelope: str) -> str:
    """The envelope in force, for a question of it: what it lets through and who set it, and how the owner changes
    it; or that none is active."""
    if not envelope:
        return "No project envelope is active: every drive change away from safe asks a person (or auto mode)."
    return "Active now: %s. %s%s." % (envelope, ENVELOPE_CHANGE[0].upper(), ENVELOPE_CHANGE[1:])


def search(question: str, limit: int = 4, instruments: Iterable[str] = (),
           kit: Optional[Iterable[str]] = None, here: str = "", envelope: Optional[str] = None) -> str:
    """kelvin_help: the one line a person acts on, a few lines of the passage that answers, and where the whole is
    (reply); a pointer's line asked back gives that passage whole. instruments: the lab's names, so a question that
    names one is pointed to its own rules (describe_instrument); kit: what they are (kit()). here: who is who in this
    lab, by name (LabRuntime.who_here), said to a question of who may (KINDS): the documentation's names are examples,
    never this lab's people (Prof. Haines, Q236)."""
    if not any(w not in _STOP and len(w) > 1 for w in _WORD.findall(str(question or "").lower())):
        return "say what to look up, e.g. 'review a draft card' or 'change an instrument's limits'"
    if not _parsed():
        return "Kelvin's documentation is not on this computer"
    back = whole(question)
    if back is not None:
        return _said(back)
    if envelope is not None and _ENVELOPE_Q.search(str(question)):   # the one in force first (envelope: the gate's)
        rest = search(question, limit, instruments, kit, here)
        return envelope_line(envelope) + "\n\n" + rest
    got = reply(question, limit, instruments, kit, here)
    if not got:
        now = [NOW] if _about_now(str(question)) else []
        return "\n\n".join(now + ["nothing in Kelvin's documentation about %r" % question])
    return said_reply(got)


# ------------------------------------------------------------------ Help in the portal: the same pages, for people

def lookup(question: str, limit: int = 4, kit: Optional[Iterable[str]] = None) -> Optional[Dict[str, Any]]:
    """For the portal's Help: answer(), from the documentation people read (the models' map of the portal is left
    out: it is written for them). None: nothing in it."""
    return answer(question, limit, kit, people=True)


def topics() -> List[Dict[str, str]]:
    """For the portal's Help: each document's sections, to open one by one ({doc, title, where})."""
    out = []
    for name in DOCS:
        path = next((f / name for f in _folders() if (f / name).is_file()), None)
        if path is None:
            continue
        title = ""
        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^(#{1,2})\s+(.*)", line)
            if m and m.group(1) == "#":
                title = m.group(2).strip()
            elif m:
                out.append({"doc": title or name, "title": m.group(2).strip(), "where": "%s › %s" % (
                    name, m.group(2).strip())})
    return out


def section(where: str) -> str:
    """A section of the documentation, whole (its subsections too), by "doc.md › Heading" as topics() gives it."""
    name, _, heading = str(where or "").partition(" › ")
    if name not in DOCS:
        return ""
    path = next((f / name for f in _folders() if (f / name).is_file()), None)
    if path is None:
        return ""
    out: List[str] = []
    inside = False
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^(#{1,2})\s+(.*)", line)
        if m:
            if inside:
                break
            inside = len(m.group(1)) == 2 and m.group(2).strip() == heading.strip()
            continue
        if inside:
            out.append(line)
    return "\n".join(out).strip()
