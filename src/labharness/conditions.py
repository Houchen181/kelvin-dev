"""Conditions like "tc.T_sample < 10", used by interlocks and plan preconditions; and rules made of them
("abs(smu.I) > 1e-6 or tc.T_sample > 300") for a plan's until: and while:."""
from __future__ import annotations

import math
import operator
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

_COND = re.compile(r"^\s*([A-Za-z_][\w-]*)\.([A-Za-z_]\w*)\s*(<=|>=|==|!=|<|>)\s*(.+?)\s*$")
_TERM = re.compile(r"^\s*(abs\(\s*)?([A-Za-z_][\w-]*)\.([A-Za-z_]\w*)\s*(\))?\s*(<=|>=|==|!=|<|>)\s*(.+?)\s*$", re.I)
_OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge,
        "==": operator.eq, "!=": operator.ne}


@dataclass
class Condition:
    instr: str
    param: str
    op: str
    value: Any
    text: str

    @property
    def key(self) -> str:
        return "%s.%s" % (self.instr, self.param)

    def check(self, read: Callable[[str, str], Any]) -> Tuple[bool, Any]:
        actual = read(self.instr, self.param)
        a, b = actual, self.value
        if isinstance(a, str) and isinstance(b, str):
            a, b = a.lower(), b.lower()
        try:
            return bool(_OPS[self.op](a, b)), actual
        except TypeError:
            return False, actual


def _literal(raw: str) -> Any:
    s = raw.strip().strip("'\"")
    low = s.lower()
    if low in ("true", "on"):
        return True
    if low in ("false", "off"):
        return False
    try:
        return float(s)
    except ValueError:
        return s


def parse_condition(text: Any) -> Condition:
    m = _COND.match(str(text))
    if not m:
        raise ValueError("cannot parse condition %r (expected e.g. 'tc.T_sample < 10')" % text)
    instr, param, op, raw = m.groups()
    return Condition(instr, param, op, _literal(raw), str(text).strip())


_SIZE = re.compile(r"^\s*abs\(\s*([A-Za-z_][\w-]*)\.([A-Za-z_]\w*)\s*(?:([-+])\s*([^()]+?))?\s*\)\s*(<=|>=|<|>)\s*(.+?)\s*$",
                   re.I)
_RANGE = re.compile(r"^\s*([^<>=]+?)\s*(<=|<)\s*([A-Za-z_][\w-]*)\.([A-Za-z_]\w*)\s*(<=|<)\s*(.+?)\s*$")


@dataclass
class Precondition(Condition):
    """A plan's precondition, read as until: and while: read a reading, with what they take beside a comparison:
    its size (abs(smu.I) < 1e-9), its distance from a value (abs(tc.T_sample - 4) < 0.1) and a range
    (3.9 < tc.T_sample < 4.1). Tomas (F075/Q053): "abs(tc.T_sample - 4) < 0.1" was refused as a precondition while the
    docs showed until: "abs(smu.I) > 1e-6". check() as a Condition's: (holds, the reading)."""
    absolute: bool = False
    center: Optional[float] = None               # abs(key - center)
    low: Optional[Tuple[str, float]] = None      # a range's lower end: (its op, its value), read "value op key"

    def check(self, read: Callable[[str, str], Any]) -> Tuple[bool, Any]:
        actual = read(self.instr, self.param)
        if not (self.absolute or self.low is not None):
            return Condition.check(self, lambda i, p: actual)
        if isinstance(actual, bool) or not isinstance(actual, (int, float)) or not math.isfinite(actual):
            return False, actual   # a size or a range of what isn't a number never holds: it fails closed
        x = abs(actual - (self.center or 0.0)) if self.absolute else actual
        held = bool(_OPS[self.op](x, self.value))
        if self.low is not None:
            held = held and bool(_OPS[self.low[0]](self.low[1], actual))
        return held, actual


def parse_precondition(text: Any) -> Condition:
    """A plan's precondition: what parse_condition reads, and a reading's size, its distance from a value, or a
    range of it (Precondition). ValueError says how to write one."""
    raw = " ".join(str(text if text is not None else "").split())
    m = _SIZE.match(raw)
    try:
        if m:
            instr, param, sign, by, op, value = m.groups()
            center = None if by is None else float(by) * (-1.0 if sign == "+" else 1.0)
            return Precondition(instr, param, op, float(value), raw, absolute=True, center=center)
        m = _RANGE.match(raw)
        if m:
            low, low_op, instr, param, op, high = m.groups()
            return Precondition(instr, param, op, float(high), raw, low=(low_op, float(low)))
    except ValueError:
        pass   # a value that isn't a number: said below
    if raw.lower().startswith("abs(") or _RANGE.match(raw):
        raise ValueError("cannot parse condition %r (write e.g. 'tc.T_sample < 10', 'abs(smu.I) < 1e-9', "
                         "'abs(tc.T_sample - 4) < 0.1' or '3.9 < tc.T_sample < 4.1', with numbers)" % text)
    try:
        return parse_condition(raw)
    except ValueError:
        raise ValueError("cannot parse condition %r (write e.g. 'tc.T_sample < 10', 'abs(smu.I) < 1e-9', "
                         "'abs(tc.T_sample - 4) < 0.1' or '3.9 < tc.T_sample < 4.1')" % text) from None


def typed(c: Any, spec: Any) -> None:
    """A condition's value (c: a Condition, or a rule's Term) as its reading gives it, once the lab is known (spec:
    the reading's ParamSpec): a switch's or a mode's word, compared with == or !=, becomes what the reading reads.
    "off" for a heater range is its name, not False, which a mode never reads ("tc.heater_range != off" always held:
    an interlock that never failed); "closed" for a shutter is False. Numbers stay as written. ValueError: a word the
    reading never gives."""
    if spec is None or c.op not in ("==", "!=") or spec.type not in ("bool", "enum"):
        return
    value = c.value
    if isinstance(value, float) and value.is_integer():
        value = int(value)   # a mode's code, as written: 0, not 0.0
    if spec.type == "bool" and isinstance(value, str) and spec.words:   # the switch's own words: open / closed
        value = {str(w).lower(): flag for w, flag in zip(spec.words, (True, False))}.get(value.strip().lower(), value)
    c.value = spec.coerce(value)


@dataclass
class Term:
    """One comparison of a rule: a reading (or its size, abs(...)) against a value."""
    instr: str
    param: str
    op: str
    value: Any
    absolute: bool = False

    @property
    def key(self) -> str:
        return "%s.%s" % (self.instr, self.param)


@dataclass
class Rule:
    """Comparisons joined by and / or (and binds first), as a plan's until: and while: write them:
    "nvm.V < 1e-6", "abs(smu.I) > 1e-6 or tc.T_sample > 300". check() says whether it holds, or None when a reading
    it needs is not a number (NaN, nothing): the plan then ends that loop, as it can't tell (it fails closed)."""
    any_of: List[List[Term]]
    text: str
    keys: List[str] = field(default_factory=list)

    def check(self, read: Callable[[str, str], Any]) -> Optional[bool]:
        seen: Dict[str, Any] = {}
        unknown = False
        for group in self.any_of:
            verdicts = []
            for t in group:
                if t.key not in seen:
                    seen[t.key] = read(t.instr, t.param)
                verdicts.append(_compare(t, seen[t.key]))
                if verdicts[-1] is False:
                    break   # this alternative fails whatever the rest read
            if all(v is True for v in verdicts):
                return True
            unknown = unknown or False not in verdicts
        return None if unknown else False


def _compare(t: Term, a: Any) -> Optional[bool]:
    """One comparison; None when the reading can't be compared (not a number, NaN, nothing)."""
    b = t.value
    if isinstance(a, str) and isinstance(b, str) and t.op in ("==", "!="):
        return bool(_OPS[t.op](a.lower(), b.lower()))
    if isinstance(a, bool) and isinstance(b, bool) and t.op in ("==", "!="):
        return bool(_OPS[t.op](a, b))
    if isinstance(a, bool) or not isinstance(a, (int, float)) or not math.isfinite(a) or isinstance(b, (bool, str)):
        return None
    return bool(_OPS[t.op](abs(a) if t.absolute else a, b))


def parse_rule(text: Any) -> Rule:
    """A rule from its text; ValueError says what is wrong with it."""
    raw = " ".join(str(text if text is not None else "").split())
    if not raw:
        raise ValueError("a condition is empty (write it like 'tc.T_sample < 10')")
    groups: List[List[Term]] = []
    for alternative in re.split(r"\s+or\s+", raw, flags=re.I):
        terms = []
        for part in re.split(r"\s+and\s+", alternative, flags=re.I):
            m = _TERM.match(part)
            if not m or bool(m.group(1)) != bool(m.group(4)):
                raise ValueError("cannot read %r in %r (write comparisons like 'nvm.V < 1e-6' or 'abs(smu.I) > 1e-6', "
                                 "joined by and / or)" % (part, raw))
            _, instr, param, _, op, value = m.groups()
            terms.append(Term(instr, param, op, _literal(value), bool(m.group(1))))
        groups.append(terms)
    keys = list(dict.fromkeys(t.key for g in groups for t in g))
    return Rule(groups, raw, keys)
