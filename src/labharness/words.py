"""Text people read, decided in one place: a setting by its plain label, who did something and when, and a set of
values as the ranges they make. Kelvin's own records and the model keep instrument.parameter keys (a plan takes
them); what a person reads in the portal says the label, and the key once beside it ("smu Voltage (smu.V)", then
"smu Voltage"). The portal gets labels() with each look at the lab and does no more than put them in (app.js
peopleText), so the rule lives here. The full message layer comes in 0.3.63."""
import math
import re
from typing import Any, Callable, Dict, List, Optional, Sequence

# an instrument.parameter key as Kelvin writes it: never inside a number (1.5), a file name (run.h5) or a longer
# dotted name (labharness.words)
KEY = re.compile(r"(?<![\w.])([A-Za-z_][\w-]*)\.([A-Za-z_]\w*)(?![\w(]|\.\w)")
ISO = re.compile(r"\b\d{4}-\d{2}-\d{2}T(\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?\b")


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
    """Text with each key a person reads by its label: its first mention "smu Voltage (smu.V)", later ones "smu
    Voltage"; a key the lab doesn't have stays as written. ISO times read as the clock ("since 10:17"). seen: keys
    already said in full (a card's earlier lines), updated."""
    said = set() if seen is None else seen

    def one(m: "re.Match[str]") -> str:
        key = m.group(0)
        name = names.get(key)
        if not name:
            return key
        if key in said:
            return name
        said.add(key)
        return "%s (%s)" % (name, key)
    return ISO.sub(lambda m: m.group(1), KEY.sub(one, str(text if text is not None else "")))


def raw_keys(text: str, names: Dict[str, str]) -> List[str]:
    """The keys a person's text shows without their label beside them (the lint: people text never has a bare
    smu.V): each key of this lab not in "(key)" right after its label."""
    out = []
    for m in KEY.finditer(text):
        key = m.group(0)
        if key not in names:
            continue
        before = text[:m.start()]
        if not (before.endswith(names[key] + " (") and text[m.end():m.end() + 1] == ")"):
            out.append(key)
    return out


def clock(iso: Any) -> str:
    """An ISO time as people read it on the day: "10:17"."""
    m = ISO.search(str(iso or ""))
    return m.group(1) if m else str(iso or "")


def who(by: Any) -> str:
    """Who did something, as the record's by names them, in words (agent/approval.actor_text: "human (portal)" is "a
    person (portal)", "agent" Kelvin's AI)."""
    from .agent.approval import actor_text
    return actor_text(by)


def hands_held(hands: Dict[str, Any]) -> str:
    """Who has their hands on the sample, and since when, as a refusal says it: "a person (portal) has hands on the
    sample (since 10:17)". A refusal read "human (portal) has hands on the sample (since 2026-12-23T10:17:07)" (Jordan,
    F030)."""
    by = hands.get("by")
    said = who(by) if by else "someone"
    if hands.get("account"):   # signed in: by name, as who may unlock it is (runtime.unlock_said)
        said = "%s%s" % (hands["account"], said[len("a person"):] if said.startswith("a person") else "")
    return "%s has hands on the sample (since %s)" % (said, clock(hands.get("since")) if hands.get("since") else "now")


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


def words_in(text: str) -> int:
    """How many words a line has: the lint keeps a card's lines short."""
    return len(str(text).split())
