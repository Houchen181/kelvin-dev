"""Text people read, decided in one place: a setting by its plain label, who did something and when, and a set of
values as the ranges they make. Kelvin's own records and the model keep instrument.parameter keys (a plan takes
them); what a person reads in the portal says the label, and the key once beside it ("smu Voltage (smu.V)", then
"smu Voltage"). The portal gets labels() with each look at the lab and does no more than put them in (app.js
peopleText), so the rule lives here.

The message layer (0.3.63): the same fact is written for the record and the model (keys, Kelvin's own terms, every
detail) and rendered for people here: people() puts in the labels and PLAIN's people's words for Kelvin's terms
(safe_actions, an instrument's card, an envelope's project), never nests parentheses, and reads times as the clock;
once() keeps a reply from saying the same thing twice; ordinal() and ramp() say counts and ramps in words; lint() is
the style a person's text keeps (tests/test_r5_words.py runs it over every kind of card and refusal). Round 4: "held
where it is on a stop (safe_actions)", "its card gives no rate" on an approval card, "project demo" for a device in
General, "every 21th shown", "[{'to': 2, 'rate': 0.5}]" in a report, a refusal said four times in one reply (Wei,
Mei, Tomás, Prof. Adeyemi, Alex). Round 5 (0.3.64): the idioms a second-language reader read twice ("should it fail",
"an alarm nobody has said Got it to") are said plainly (PLAIN) and linted (IDIOMS), and a missing package is said for
whoever reads it, a person in a browser too (needs_package)."""
import math
import re
from typing import Any, Callable, Dict, List, Optional, Sequence

# an instrument.parameter key as Kelvin writes it: never inside a number (1.5), a file name (run.h5) or a longer
# dotted name (labharness.words). ASCII as JavaScript's \w is, so the portal's peopleText reads the same keys
# ("magnet.B_actual²" is magnet.B_actual, squared)
KEY = re.compile(r"(?<![A-Za-z0-9_.])([A-Za-z_][A-Za-z0-9_-]*)\.([A-Za-z_][A-Za-z0-9_]*)(?![A-Za-z0-9_(]|\.[A-Za-z0-9_])")
ISO = re.compile(r"\b\d{4}-\d{2}-\d{2}T(\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?\b")

# Kelvin's own terms as people read them, applied before the labels: (pattern, replacement), in the syntax Python's re
# and JavaScript's RegExp read alike ($1 for a group: _py turns it into Python's). The portal's peopleText applies the
# same list, sent with labels() (runtime.ui_state "plain"). A card read "held where it is on a stop (safe_actions)"
# and "at its own rate (its card gives no rate Kelvin can read)", the card being the approval card's own word (Wei,
# F156, F354, Q203); "outside the project envelope (..., project demo)" for a device in General (Mei, F294, Y011); a
# stopped script "smu.V held at 1 V, as the lab says (safe_actions: hold)" (0.3.63's review)
PLAIN = [
    [r"(?:, as the lab (?:config )?says)? \(safe_actions(?:: [a-z_]+)?\)", ", as the lab config says"],
    [r"\bits card gives no rate Kelvin can read", "its instrument definition gives no rate Kelvin can read"],
    [r"\bthe project envelope \(([^()]*), project ([^()]+)\)",
     "the ranges the project envelope \u201c$2\u201d lets go ahead without asking ($1)"],
    [r"\bthe project envelope \(([^()]+)\) doesn't cover", "the project envelope \u201c$1\u201d doesn't cover"],
    [r"\bhuman \((portal|phone [^()]*)\)", "a person ($1)"],
    [r" \(rate_param\)", ""],
    # idioms a reader of English as a second language reads twice, in plain words (Wei, F302, Y085, Q210; Erik, F113,
    # F125): "an alarm nobody has said Got it to", "1 K from its edge: should it fail, the monitor brings magnet.B to
    # safe", "Not in the ~1 s", "it applies laser.power (0 mW, its safe value, as laser.emission goes on, then as its
    # own line says)"
    [r"\bnobody has said Got it to\b", "nobody has acknowledged"],
    [r", ([^,;:()]+) from its edge\b", ", $1 short of the interlock's limit"],
    [r"\bshould it fail, the monitor brings\b", "if the interlock fails, the monitor brings"],
    [r"\bNot in (the ~[^:]+|its time): ", "Not counted in $1: "],
    [r"; it applies ", "; switched on, it applies "],
    [r"\(([^()]+), its safe value, as \S+ goes on, then as its own line says\)",
     "(first $1, its safe value, then the values on its own line)"],
    [r"\(as its own line says\)", "(the values on its own line)"],
]


def _py(repl: str) -> str:
    return re.sub(r"\$(\d)", r"\\\1", repl)


_PLAIN = [(re.compile(p), _py(r)) for p, r in PLAIN]


def label(inst: Any, spec: Any) -> str:
    """A setting's plain label as the Lab panel's rows say it: its instrument's name and its card's title
    ("smu Compliance")."""
    return "%s %s" % (inst.name, spec.title)


def labels(lab: Any) -> Dict[str, str]:
    """Every setting's key in this lab, with its label: what the portal puts in place of a key."""
    out: Dict[str, str] = {}
    for name, inst in list(getattr(lab, "instruments", {}).items()):
        for pname, spec in getattr(inst.card, "params", {}).items():
            out["%s.%s" % (name, pname)] = label(inst, spec)
    return out


def people(text: Any, names: Dict[str, str], seen: Optional[set] = None) -> str:
    """Text as a person reads it: Kelvin's own terms in people's words (PLAIN), each key by its label, its first
    mention "smu Voltage (smu.V)" ("smu Voltage [smu.V]" inside parentheses, never one inside another: "at 0.5 T/min
    (the plan sets magnet Ramp rate (magnet.rate))" had to be read twice, Wei F156), later ones "smu Voltage"; a key
    the lab doesn't have stays as written. ISO times read as the clock ("since 10:17"). seen: keys already said in full
    (a card's earlier lines), updated."""
    said = set() if seen is None else seen
    text = str(text if text is not None else "")
    for pattern, repl in _PLAIN:
        text = pattern.sub(repl, text)

    def one(m: "re.Match[str]") -> str:
        key = m.group(0)
        name = names.get(key)
        if not name:
            return key
        if key in said:
            return name
        said.add(key)
        before = m.string[:m.start()]
        inside = depth(before, end=True) > 0
        return ("%s [%s]" if inside else "%s (%s)") % (name, key)
    return ISO.sub(lambda m: m.group(1), KEY.sub(one, text))


def card(title: Any, items: Sequence[Any], names: Dict[str, str]) -> Dict[str, Any]:
    """A card as a person reads it, {title, items}: each through people, a key in full once per card (its title
    first: "while magnet.B ramps"), in whatever language it came (a card in the reader's language, cardlang, keeps
    keys and English where it has no translation). A line of several lines (code to run or save) stays as it is
    written. app.js's makeApproval and approvalItems show the portal's cards so."""
    seen: set = set()
    return {"title": people(title, names, seen),
            "items": [str(i) if "\n" in str(i) else people(i, names, seen) for i in items]}


def raw_keys(text: str, names: Dict[str, str]) -> List[str]:
    """The keys a person's text shows without their label beside them (the lint: people text never has a bare
    smu.V): each key of this lab not in "(key)" right after its label."""
    out = []
    for m in KEY.finditer(text):
        key = m.group(0)
        if key not in names:
            continue
        before, after = text[:m.start()], text[m.end():m.end() + 1]
        if not (before.endswith(names[key] + " (") and after == ")" or before.endswith(names[key] + " [") and
                after == "]"):
            out.append(key)
    return out


def clock(iso: Any) -> str:
    """An ISO time as people read it on the day: "10:17"."""
    m = ISO.search(str(iso or ""))
    return m.group(1) if m else str(iso or "")


def who(by: Any, account: Any = None) -> str:
    """Who did something, as the record's by names them, in words (agent/approval.actor_text: "human (portal)" is the
    signed-in person's "Ada (portal)", "a person (portal)" with nobody signed in; "agent" Kelvin's AI)."""
    from .agent.approval import actor_text
    return actor_text(by, account)


def hands_held(hands: Dict[str, Any]) -> str:
    """Who has their hands on the sample, and since when, as a refusal says it: "Ada (portal) has hands on the
    sample (since 10:17)". A refusal read "human (portal) has hands on the sample (since 2026-12-23T10:17:07)" (Jordan,
    F030), then "a person (portal)" while Jordan was signed in."""
    by = hands.get("by")
    return "%s has hands on the sample (since %s)" % (who(by, hands.get("account")) if by else "someone",
                                                      clock(hands.get("since")) if hands.get("since") else "now")


def span(values: Sequence[Any], failing: Sequence[int], show: Callable[[Any], str], name: str = "") -> str:
    """Which of a sweep's values (by index, the run's order) do something, as the ranges they make, never a subset:
    "tau = 4.1 µs to 10 µs (59 of the 101 values, every one from 4.1 µs on)". A run of one value is that value;
    several runs are listed ("1 V, 3 V to 4 V"), at most four, then how many more."""
    picked = sorted(set(i for i in failing if 0 <= i < len(values)))
    if not picked:
        return ""
    runs: List[List[int]] = []
    for i in picked:
        if runs and i == runs[-1][-1] + 1:
            runs[-1].append(i)
        else:
            runs.append([i])
    parts = [show(values[r[0]]) if len(r) == 1 else "%s to %s" % (show(values[r[0]]), show(values[r[-1]]))
             for r in runs[:4]]
    if len(runs) > 4:
        parts.append("and %d more stretch%s" % (len(runs) - 4, "" if len(runs) == 5 else "es"))
    head = "%s%s" % (name + " = " if name else "", ", ".join(parts))
    n, total = len(picked), len(values)
    if n == total:
        return "%s (every one of its %d value%s)" % (head, total, "" if total == 1 else "s")
    if n == 1:
        return head
    tail = ""
    if len(runs) == 1 and runs[0][-1] == total - 1:
        tail = ", every one from %s on" % show(values[runs[0][0]])
    elif len(runs) == 1 and runs[0][0] == 0:
        tail = ", every one up to %s" % show(values[runs[0][-1]])
    return "%s (%d of the %d values%s)" % (head, n, total, tail)


_SAYS_OF = re.compile(r"^(?P<key>[A-Za-z_][\w-]*\.[A-Za-z_]\w*) is (?P<tail>.+)$")


def reasons(why: Sequence[Any]) -> str:
    """Reasons in one go, each said once: one that says the same of several settings names them together ("laser.
    emission, laser.shutter and laser.power are never auto-approved in this lab"), and its on_abort's same reason isn't
    said again. A card said "… is never auto-approved in this lab" six times (Sam, F132)."""
    order: List[str] = []
    keys: Dict[str, List[str]] = {}
    said = set()
    for w in why:
        text = str(w)
        inner = text[len("its on_abort: "):] if text.startswith("its on_abort: ") else text
        if inner in said or text in said:
            continue
        said.update((text, inner))
        m = _SAYS_OF.match(inner)
        if m and inner == text:
            tail = m.group("tail")
            if tail not in keys:
                keys[tail] = []
                order.append("\0" + tail)
            if m.group("key") not in keys[tail]:
                keys[tail].append(m.group("key"))
            continue
        order.append(text)
    out = []
    for item in order:
        if not item.startswith("\0"):
            out.append(item)
            continue
        tail, named = item[1:], keys[item[1:]]
        out.append("%s %s %s" % (named[0] if len(named) == 1 else ", ".join(named[:-1]) + " and " + named[-1],
                                 "is" if len(named) == 1 else "are", tail))
    return "; ".join(out)


def number(x: Any, unit: str = "") -> str:
    """A number with its unit as cards show it (cards.si: 1e-9 A is 1 nA)."""
    from .cards import si
    try:
        v = float(x)
    except (TypeError, ValueError):
        return str(x)
    if not math.isfinite(v):
        return str(x)
    return si(v, unit) if unit else "%.4g" % v


def needs_package(what: str, package: str, pip: str) -> str:
    """A package this Kelvin was installed without, said for whoever reads it: a person in the portal, who can't run
    pip from a browser, is told who adds it; the pip line is for whoever runs Kelvin from source. "talking to real
    instruments needs PyVISA: pip install ..." after Scan in the portal (Jordan, F014, Q011)."""
    return ("%s needs %s, which this Kelvin was installed without: whoever installed Kelvin on this computer adds it "
            "(the Kelvin app has it; from source: pip install %s)" % (what, package, pip))


def words_in(text: str) -> int:
    """How many words a line has: the lint keeps a card's lines short."""
    return len(str(text).split())


_LABEL = re.compile(r"^([a-z][a-z ]{1,24}): ")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z(\"'])")
_KEY_IN = re.compile(r"\b[A-Za-z_][\w-]*\.[A-Za-z_]\w*")   # an instrument.parameter in a text


def lines_of(head: str, text: str, most: Optional[int] = None) -> List[str]:
    """A text a person reads as lines of at most most words (LINE_WORDS: lint): head and as many of its sentences
    as fit, then the rest a line at a time, indented, as many to a line as fit; a sentence longer than that on a line
    of its own. A run's reply once held its assessment and every issue its analysis told on one line of 66 words (a
    ramp's too few points after its fit: the merge of 0.3.63's analysis and words)."""
    most = LINE_WORDS if most is None else most
    # as people read it (people): a key there is its label beside it, a couple of words more each
    said = lambda s: words_in(s) + 2 * len(_KEY_IN.findall(s))   # noqa: E731
    out: List[str] = []
    line = head
    for sentence in _SENTENCE.split(str(text or "").strip()):
        if line.strip() and said(line) + said(sentence) > most and line != head:
            out.append(line)
            line = "  "
        line = (line + " " if line.strip() and not line.endswith(" ") else line) + sentence
    out.append(line)
    return out
_PAREN = re.compile(r" \(((?:[^()]|\([^()]*\))+)\)")
ONCE_WORDS = 6   # a sentence this long or longer said word for word before is left out (once)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text)).strip().rstrip(".;:").lower()


def once(lines: Sequence[Any]) -> List[str]:
    """A reply's lines with what an earlier line said left out: a sentence of ONCE_WORDS or more said word for word
    before goes (a line with nothing else goes with it), and a parenthesis of eight words or more an earlier line holds
    reads "(said above)". Text from outside Kelvin (a script's output, from "<outside_text" on) stays as it was. A
    script's stop reason came in its summary, its assessment, its next step and its output (Alex, F082, Y065, Q172); a
    run's settle warning in its assessment and again as a warning."""
    out: List[str] = []
    said = ""
    outside = False
    for line in lines:
        text = str(line)
        outside = outside or "<outside_text" in text
        if outside:
            out.append(text)
            continue
        m = _LABEL.match(text)
        label = m.group(0) if m else ""
        body = text[len(label):]
        seen = _norm(said)
        body = _PAREN.sub(lambda p: " (said above)" if words_in(p.group(1)) >= 8 and _norm(p.group(1)) in seen
                          else p.group(0), body)
        kept = [s for s in _SENTENCE.split(body) if words_in(s) < ONCE_WORDS or _norm(s) not in seen]
        if kept and " ".join(kept).strip():
            out.append(label + " ".join(kept))
        said += "\n" + text
    return out


def ramp(spec: Dict[str, Any], show: Callable[[Any], str] = str, rate: Callable[[Any], str] = str) -> str:
    """A ramp sweep in words, as a plan writes it ({ramp: [{to, rate, hold}...], every}): "ramp to 2 T at 0.5 T/min,
    holding 60 s, then to 0 T, measured every 3 s". A report said "ramp [{'to': 2, 'rate': 0.5}], every 3" (Prof.
    Adeyemi, F330). show: a set point's value with its unit; rate: a rate's. Each leg as the run takes it
    (plans._ramp_axis: a leg without its own rate has the ramp's, rate: beside ramp:, which this once left out); a
    ramp plans can't read is said as written."""
    from .plans import _ramp_axis
    axis = _ramp_axis("", "", spec, "", []) if isinstance(spec, dict) and spec.get("ramp") is not None else None
    if axis is not None:
        legs: List[Any] = [{"to": s.to, "rate": s.rate, "hold": s.hold} for s in axis.segments or []]
    else:
        legs = spec.get("ramp") if isinstance(spec.get("ramp"), list) else [spec.get("ramp")]
    said = []
    for leg in legs:
        leg = leg if isinstance(leg, dict) else {"to": leg}
        one = "to %s" % show(leg.get("to"))
        if leg.get("rate") is not None:
            one += " at %s" % rate(leg["rate"])
        if leg.get("hold"):
            one += ", holding %s s" % number(leg["hold"])
        said.append(one)
    every = spec.get("every")
    return "ramp " + ", then ".join(said) + (", measured every %s s" % number(every) if every is not None else "")


# the style a person's text keeps (lint): what reads as Kelvin's insides, never as words
LINE_WORDS = 60     # words in a line of a card, a refusal or a status line, at most
CARD_WORDS = 400    # words in a whole card, at most
BANNED = ("safe_actions", "rate_param", "human (portal)", "human (phone", "agent approved", "set the rate in setup:",
          "its card gives no rate", "No instruments yet")
# idioms that read as riddles to a reader of English as a second language (PLAIN says each plainly): the lint finds
# them in what people read (Wei, F302, Q210)
IDIOMS = ("nobody has said Got it to", "should it fail", "from its edge", "Not in the ~", "Not in its time",
          "as its own line says", "its safe value, as")
_REPR = re.compile(r"\[\{'|\{'[A-Za-z_]+':|\bNone\b|\bTrue\b|\bFalse\b|\bnan\b|\binf\b")
_WRONG_ORDINAL = re.compile(r"\b(?:\d*[02-9])?[123]th\b")
_CALL = re.compile(r"\b[a-z]+_[a-z_]+\([a-z_]+=")
_DANGLING = re.compile(r"(?:\b(?:and|or)|,)\s*[.;:]?\s*$")


def depth(text: str, end: bool = False) -> int:
    """How deep a text's parentheses go: 2 is one inside another; a translated card's full-width （ ） count too.
    end: how deep its end is (still open)."""
    most = now = 0
    for ch in str(text):
        now += 1 if ch in "(（" else -1 if ch in ")）" else 0
        most = max(most, now)
    return now if end else most


def lint(text: str, names: Optional[Dict[str, str]] = None, card: bool = False) -> List[str]:
    """What keeps a text a person reads from reading as words, each in a line ([] for none): a line longer than
    LINE_WORDS (a card: CARD_WORDS in all), parentheses inside parentheses, a key without its label (names: the lab's
    labels()), Python's own words ([{'to': 2}], None), a tool's call syntax (get_run_data(run_id=...)), an ISO time,
    a banned phrase (Kelvin's internal terms, or wrong English), an idiom (IDIOMS), a line that ends on "and". Run on
    rendered examples of every kind of card and refusal (tests/test_r5_words.py, tests/test_r6_words.py)."""
    out = []
    lines = [line for line in str(text).split("\n") if line.strip()]
    for k, line in enumerate(lines, 1):
        n = words_in(line)
        if n > LINE_WORDS:
            out.append("line %d has %d words (at most %d): %s…" % (k, n, LINE_WORDS, line[:60]))
        if depth(line) > 1:
            out.append("line %d has parentheses inside parentheses: %s" % (k, line[:80]))
        if _DANGLING.search(line):
            out.append("line %d ends on a dangling word: …%s" % (k, line[-40:]))
    if card and words_in(text) > CARD_WORDS:
        out.append("%d words in all (a card: at most %d)" % (words_in(text), CARD_WORDS))
    if names:
        out += ["a key without its label: %s" % key for key in raw_keys(str(text), names)]
    for what, pattern in (("Python's own words", _REPR), ("a tool's call", _CALL), ("an ISO time", ISO),
                          ("a wrong ordinal", _WRONG_ORDINAL)):
        m = pattern.search(str(text))
        if m:
            out.append("%s: %s" % (what, m.group(0)))
    out += ["a banned phrase: %s" % b for b in BANNED if b in str(text)]
    out += ["an idiom: %s" % i for i in IDIOMS if i in str(text)]
    return out


def ordinal(n: int) -> str:
    """A count's place in words: 1st, 2nd, 3rd, 4th, 11th to 13th, 21st, 22nd, 23rd, 101st. A thinned table said
    "every 21th shown" (Tomás, F234)."""
    n = int(n)
    end = "th" if 10 <= abs(n) % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(abs(n) % 10, "th")
    return "%d%s" % (n, end)
