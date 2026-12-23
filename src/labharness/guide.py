"""Kelvin's own documentation, for the models: where things are in the portal (data/portal.md, which the portal's
models also get in their instructions) and how Kelvin works (the user documentation, docs/*.md, which the app
carries in labharness/data/docs). With it a model sends a person to the right place in the portal instead of
guessing at a menu, and explains Kelvin's rules as they are written. The portal's Help shows people the same pages
(lookup, topics, section).

An answer is decided in one place, answer(): the one passage that fits the question best, whole, and a few one-line
pointers to the next best (kelvin_help with a pointer's line gives that passage whole: whole()). Both kelvin_help
(search) and the portal's Help (lookup) give it. A stack of excerpts, each cut at a fixed length, answered a laser
question with magnet interlocks and cut a quick start at the very sentence a beginner needed (round 3, 2026-12-23)."""
from __future__ import annotations

import math
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Set, Tuple

HERE = Path(__file__).resolve().parent
MAP = HERE / "data" / "portal.md"
DOCS = ("quickstart.md", "portal.md", "safety.md", "data.md", "instruments.md", "agents.md", "hub.md")   # people's
MAX_PASSAGE = 6000   # the passage an answer leads with is given whole up to this (4 of the docs' ~800 are longer)
SECTION_MAX = 4000   # a list with its introduction, or a section, answers as one up to this
SEE_ALSO = 3         # pointers after it, at most
SEE_ALSO_SHARE = 0.5   # a pointer scores at least this share of the lead
_WORD = re.compile(r"[a-z0-9µ]+")
# words that say nothing of what is asked ("can anything switch the laser on ... what happens if it heats up")
_STOP = set("""a an and are as at be by can could do does for from has have how i if in into is it its me my no not of
on or so that the then there this to was what when where which who why will with would you your kelvin anything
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
# a passage whose own heading or topic the question names counts up to this much more, by the share of its words (by
# idf) the question names: "How do I run my own Python script ..., and where are the scripts folders?" got the map's
# chat folder, MCP's tool list and the Terminal before the quick start "Your own Python scripts" (round 3, Alex)
TITLE = 2.0


@lru_cache(maxsize=8192)
def _words(text: str) -> Counter:
    """A text's words, stemmed, counted: kept, as every answer counts the same passages (its callers only read it)."""
    return Counter(_stem(w) for w in _WORD.findall(text.lower()))


def _asked(question: str) -> List[str]:
    """What the question is about: its own words, stemmed, without the ones that say nothing."""
    return sorted({_stem(w) for w in _WORD.findall(str(question or "").lower()) if len(w) > 1 and w not in _STOP})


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
            headed: Optional[List[str]] = None) -> Tuple[List[Tuple[float, int, int]], Dict[str, float]]:
    """Every passage that bears on the question, best first, as (score, index, view: 0 whole, n its n-th
    sub-bullet), and each word asked with its idf. BM25, a word in a passage's headings counting twice, a point of the
    map by its best sub-bullet if that scores more than the point, a passage whose own heading the question names
    counting more (TITLE). Summing each word's weight wherever it appears put the longest passages first, whatever
    they were about (a field report's lock-in and gate question got the card template). counted: how many of found,
    from the first, are the documentation's own passages; the rest (whole sections made of them) are scored by the
    same counts and add none. headed: what each is headed by (_headed; by default its where's last part)."""
    asked = _asked(question)
    if not asked or not found:
        return [], {}
    k = len(found) if counted is None else max(1, counted)
    bodies = [[_words(v) for v in _views(where, text)] for where, text in found]   # [0]: the passage whole
    heads = [_words(where) for where, _ in found]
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
    idf = {w: math.log(1 + (k - n + 0.5) / (n + 0.5)) for w, n in
           ((w, sum(1 for tf in tfs[:k] if tf[0][w])) for w in asked)}
    named = set().union(*(like[w] for w in asked))
    place = MAP_WHERE if re.search(r"\bwhere\b", str(question or ""), re.I) else MAP_WEIGHT
    scored = []
    for i, (tf_views, size_views, (where, _)) in enumerate(zip(tfs, sizes, found)):
        # a one-line bullet under a heading that matches isn't the answer: no passage counts as under half the mean
        score, view = max((sum(idf[w] * tf[w] * 2.2 / (tf[w] + 1.2 * (0.25 + 0.75 * max(size, mean / 2) / mean))
                               for w in asked if tf[w]), -v) for v, (tf, size) in enumerate(zip(tf_views, size_views)))
        score *= place if where.startswith("the portal's map") else 1.0
        title = _title_words(headed[i] if headed else where.rsplit(" › ", 1)[-1])
        if score > 0 and title & named:   # by how much of the heading the question names, and of the question it is
            both = [w for w in asked if title & set(like[w])]
            score *= 1 + TITLE * (sum(rarity(t) for t in title & named) / sum(rarity(t) for t in title)
                                  * sum(idf[w] for w in both) / sum(idf.values()))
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


_END = re.compile(r"[.!?](?:\*\*|\*|\)|\"|”)?(?=\s+[A-Z`*(\"“\[]|\s*$)")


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


def _lead(parts: List[_Part], unit: _Unit, idf: Dict[str, float]) -> Dict[str, Any]:
    """A unit as an answer leads with it ({where, title, ref, text, rest, short}), as _fit gives it: whole up to
    MAX_PASSAGE, or short of it never cut mid-sentence or mid-list, rest saying what was left out. A passage that
    introduces a list ("when all of these hold:") comes with that list (the auto mode rules once ended at their
    colon), its items a list of their own."""
    blocks = _blocks(unit.text)
    items = _list_of(parts, unit.first) if unit.first == unit.last else []
    blocks += [_Block("\n", parts[k].text, len(blocks) + 1) for k in items]
    text, rest, short = _fit(blocks, _focus(blocks, idf), MAX_PASSAGE)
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
    None: nothing bears on the question."""
    parts, units = _corpus(people)
    scored, idf = _scored(question, [(u.where, u.text) for u in units], len(parts), [u.head for u in units])
    named = _named(kit, question)
    kept = [(s, units[i]) for s, i, _ in scored if not _left_out(units[i], named)]
    if not kept:
        return None
    top, lead = kept[0]
    got = _lead(parts, lead, idf)
    given = [got.pop("span")]   # the passages the lead gives: its list's too
    more: List[_Unit] = []
    for s, u in kept[1:]:
        if len(more) >= min(SEE_ALSO, max(0, int(limit) - 1)) or s < SEE_ALSO_SHARE * top:
            break
        if any(u.first <= b and a <= u.last for a, b in given) or u.title in [lead.title] + [o.title for o in more]:
            continue   # inside or around what is given already, or the same again
        more.append(u)
        given.append((u.first, u.last))
    return dict(got, see_also=[{"where": u.where, "title": u.title, "ref": _ref(u)} for u in more])


def _asked_back(ref: str, units: List[_Unit]) -> Optional[_Unit]:
    """The unit a pointer line names (_ref, with or without its "- "), its where alone, or its title alone."""
    said = re.sub(r"^\s*-\s+", "", str(ref or "")).strip().strip("\"'“”").strip()
    if not said:
        return None
    m = re.match(r"^\[(.+?)\](?:\s+(.*))?$", said)
    where, title = (m.group(1).strip(), (m.group(2) or "").strip()) if m else (said, "")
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
    return dict(got, see_also=[])


# what kelvin_help says when a lead's list is each item's first sentence, or it was cut, and before its pointers
SHORT = ("(Items of a list or rows of a table marked … are by their first sentence: kelvin_help with an item's "
         "words gives it whole.)")
CUT = "(Cut here. Also in this passage: %s. kelvin_help with words from one of them gives that part.)"
MORE = "See also (kelvin_help with one of these lines gives it whole):"


def _left(rest: List[str]) -> str:
    """What a cut left out, in a line: its parts' heads, the first eight."""
    return "; ".join(rest[:8]) + ("; …" if len(rest) > 8 else "")


def _said(got: Dict[str, Any]) -> str:
    out = ["%s\n%s" % (got["ref"], got["text"])]   # headed by its pointer line: asked back, it comes whole
    out += [SHORT] if got["short"] else []
    out += [CUT % _left(got["rest"])] if got["rest"] else []
    if got["see_also"]:
        out.append(MORE + "\n" + "\n".join("- " + p["ref"] for p in got["see_also"]))
    return "\n\n".join(out)


# a question about the lab as it is now: lab_status has the answer, the documentation only how it works
_NOW = re.compile(r"\b(right now|currently|at the moment|at present)\b", re.I)
_IS_ON = re.compile(r"^\s*(is|are)\b[^?]*\b(on|off|running|locked|mounted|set)( now| yet)?\s*(\?|$)", re.I)
# "Is there a way to keep the gate on?", "is it possible to leave the laser on": how it works, not how it is
_HOW_TO = re.compile(r"\b(a way|any way|possible|how (do|does|can|could|would|should|to)|can (i|we|you|kelvin)|"
                     r"could (i|we|you|kelvin)|(ok|okay|safe|allowed) to)\b", re.I)
NOW = ("lab_status says how the lab is now (auto mode, Hands on the sample, alarms, what is on); Kelvin's "
       "documentation, below, says how it works.")


def _about_now(question: str) -> bool:
    """A question about the lab as it is now: "Is auto mode on right now?", "are the outputs on?"."""
    return bool(_NOW.search(question) or _IS_ON.search(question) and not _HOW_TO.search(question))


def _rules_of(question: str, instruments: Iterable[str]) -> List[str]:
    """For a question that names some of the lab's instruments by their names: where this lab's own rules for them
    are. The documentation says how rules work, never how this lab set them: "How is the laser protected? Who approves
    laser changes and what does the lab watch on T_sample do?" got the page on protecting a device."""
    words = set(re.findall(r"[\w-]+", str(question or "").lower()))
    named = [n for n in instruments if str(n).lower() in words]
    if not named:
        return []
    one = len(named) == 1
    # what auto mode may do is a range on most drives, auto: never on some (a laser's): never "auto: never" for all
    return ["describe_instrument %s gives this lab's own rules for %s: its limits, guards and interlocks, the lab "
            "watches that act on %s, and each drive's auto range or auto: never (lab_config has them as written); "
            "Kelvin's documentation, below, says how such rules work." % (
                named[0] if one else "(for each of %s)" % ", ".join(named), named[0] if one else "them",
                "it" if one else "them")]


def search(question: str, limit: int = 4, instruments: Iterable[str] = (),
           kit: Optional[Iterable[str]] = None) -> str:
    """kelvin_help: the passage of Kelvin's documentation that answers the question, whole, then a few pointers to
    more (answer); a pointer's line asked back gives that passage whole. instruments: the lab's names, so a question
    that names one is pointed to its own rules (describe_instrument) first; kit: what they are (kit())."""
    if not any(w not in _STOP and len(w) > 1 for w in _WORD.findall(str(question or "").lower())):
        return "say what to look up, e.g. 'review a draft card' or 'change an instrument's limits'"
    if not _parsed():
        return "Kelvin's documentation is not on this computer"
    back = whole(question)
    if back is not None:
        return _said(back)
    now = ([NOW] if _about_now(str(question)) else []) + _rules_of(str(question), instruments)
    got = answer(question, limit, kit)
    if got is None:
        return "\n\n".join(now + ["nothing in Kelvin's documentation about %r" % question])
    return "\n\n".join(now + [_said(got)])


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
