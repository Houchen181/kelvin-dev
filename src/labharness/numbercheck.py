"""Numbers in text Kelvin's AI wrote, checked by code against the records the text cites (phase 6 of the ELN plan,
2026-11-07): a number that none of the cited records holds is flagged, so no draft passes on a number nobody measured.

A number matches a record's value when it rounds to it as written ("1.5 K" matches 1.4999), in the unit's SI prefix too
("50 mV" matches 0.05 V), and in the same unit when the record says its own ("50 mV" never matches 50 V; a record's
value without a unit matches any, in SI; as written only a number of an expression on named columns: "10 mm" matches a
fit's "(stage_position_mm - 10) * 6.6713", never a count of 10 points). Both ends of a range ("1.5-9.9 kOhm", "2 mm-4
mm", "from 3.998 to 4.002 GHz"), numbers listed with one unit ("0.5, 1 and 1.5 T", "0.5→2 T"), each in it, and an
uncertainty ("4.2 ± 0.1 K") are checked; a span ("over 4 MHz") against the
ends of a sweep the records hold. Units are read as units.py reads them, so Kelvin's own spellings pass ("1.008 TΩ",
"cm^2/(V s)"); compound units are read whole ("59100 cm²/(V·s)" is
5.91 m²/(V·s), never 59100 cm), a fit's "units" beside its "values" and "errors", and femto too ("513 fs"); Kelvin's own
"(3.411 ± 0.048)e11 cm⁻²" is one value at its power of ten, in its unit. A number written without a unit matches only a
record's value without one, and a run's settings and set points are held in their units (with_units): "exponent
2.000" never passes on a 2 T field. A value
matches by its rounding alone, with no floor: 0.004 ps once matched any 0 the records held (Kenji and Mei, 2026-12-22).
A whole number's trailing zeros are its rounding after three figures (59100 is 591 hundreds) and in an uncertainty
(± 900), and a value written with an uncertainty rounds where it does (1500 ± 300 K matches 1523 K), as reports write
them (reports/numbers.py); a result the records hold with its uncertainty holds the value its report prints too (952 ±
82 GΩ holds 950 GΩ). Dates, times, run ids, citations and list numbers are not checked, nor are a record's own
bookkeeping fields (an event's line number matched any invented whole number: audit 0.3.52, D5)."""
from __future__ import annotations

import json
import math
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

# units the number check knows that take no SI prefix here; the rest are read as every unit is (units.split: 1.008
# TΩ, cm^2/(V s), 2.5 mrad, 5.2 mTorr, 12.5 mdeg, 1.5 kbar), so a number Kelvin's own reports print reads the same here
# (Adeyemi, Mei: 0.3.60)
OWN_UNITS = ("dB", "dBm", "%", "°", "°C")
SAME_UNIT = {"Ω": "Ohm", "ohm": "Ohm", "°": "deg"}
_NUM = r"\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"
# a unit, compound too: cm²/(V·s), cm^2/(V s), cm⁻², F/m2, cm2/Vs, m^-3 (a bare power only on a length: 5 V-3 V is no
# V⁻³, nor 1 kOhm-3 kOhm Ohm⁻³; and never a range's next end: 2 mm-4 mm is no mm⁻⁴)
_SYM = r"[a-zA-Zµμ°Ω%]+"
_LENGTH = r"(?:(?<=[^a-zA-Zµμ°Ω%][fpnuµμcmkMG]m)|(?<=[^a-zA-Zµμ°Ω%]m))"   # just after m, cm, mm, µm, nm...
_BARE_POW = r"-?[1-4](?!\d|[.,]\d|\s*[fpnuµμcmkMG]?m(?![a-zA-Zµμ°Ω%]))"
_POW = r"(?:\^[-−]?\d|[⁻]?[¹²³⁴⁰]+|%s%s)" % (_LENGTH, _BARE_POW)
_FACTOR = _SYM + _POW + "?"
# units side by side in brackets are a product, as SI writes them: (V s) is V·s
_UNIT_BODY = r"%s(?:[·⋅*]%s)*(?:/(?:\(%s(?:(?:[·⋅*]|\s+)%s)*\)|%s(?:[·⋅*]%s)*))?" % ((_FACTOR,) * 6)
_UNIT = r"((?:%s)?)" % _UNIT_BODY
_SUP = str.maketrans("⁻¹²³⁴⁰−", "-12340-")
_SUPERS = str.maketrans("⁻¹²³⁴⁵⁶⁷⁸⁹⁰−", "-1234567890-")
# an uncertainty after ±, +/- or the plain-keyboard +- (Lucas's "401300 +- 1700 counts/s" read 1700 as a value of its
# own, not found: 2026-12-23)
NUMBER = re.compile(r"(?<![\w.:/\-\[])([-+−]?" + _NUM + r")(?:\s*[×x]\s*10\^?([-+−]?\d+))?"
                    r"(?:\s*(±|\+/-|\+-)\s*(" + _NUM + r"))?\s*" + _UNIT)   # ASCII "+-" too (Lucas, Mei: round 4)
# Kelvin's own way of writing a value far from 1 with its uncertainty: "(3.411 ± 0.048)e11 cm⁻²", "(1.57 ± 0.24)e5",
# "(9.95 +- 0.38) × 10^-13 A/V": its power of ten and its unit after the bracket, read with both numbers. Mei's n0,
# copied from fit_run's own line, read as 3.411 and ± 0.048 alone, not found (round 5, F034)
_SUPER_POW = "⁻¹²³⁴⁵⁶⁷⁸⁹⁰"
BRACKETED = re.compile(r"(?<![\w.:/\-\[])\(\s*([-+−]?" + _NUM + r")\s*(±|\+/-|\+-)\s*(" + _NUM + r")\s*\)"
                       r"(?:[eE]([-+−]?\d+)|\s*[×x·]\s*10(?:\^\s*([-+−]?\d+)|([" + _SUPER_POW + r"]+)))?\s*" + _UNIT)
# words a sentence goes on with after a number, never its unit: "5376.7 and 5564.9 from" (Priya, round 4)
NOT_UNITS = {"and", "or", "from", "to", "at", "of", "on", "for", "with", "the", "an", "is", "was", "are", "were",
             "by", "vs", "than", "as", "when", "where", "which", "after", "before", "while", "but", "so"}
# a range, its unit after its second end: the number after the hyphen was never looked at, and the first was checked
# without its unit; in words too: "from 3.998 to 4.002 GHz" (Priya's "not found: 3.998 to")
# Kelvin's own cards write theirs "0 … 1 V" (the first end read alone, in no unit, matched any number written so)
RANGE = re.compile(r"(?<![\w.:/\-\[])([-+−]?" + _NUM + r")\s*(?:-|–|—|…|\.\.|\s+to\s+)\s*([-+−]?" + _NUM + r")\s*" +
                   _UNIT)
# numbers listed with one unit after the last, each in it: "0.5, 1 and 1.5 T", "between 0.5 and 2 T", and Kelvin's own
# "0.5→2 T" (find_runs' swept line). Read one by one, the first were in no unit, and matched none of the run's set
# points once a number in no unit matched only a value in none (review of 0.3.64); a comma only with a space after it
# ("1,500 K" is one number)
_LISTED_SEP = r"(?:\s*,\s+(?:(?:and|or)\s+)?|\s+(?:and|or)\s+|\s*→\s*)"
LISTED = re.compile(r"(?<![\w.:/\-\[])([-+−]?" + _NUM + r")((?:" + _LISTED_SEP + r"[-+−]?" + _NUM + r")+)\s*" + _UNIT)
_LISTED_ONE = re.compile(_LISTED_SEP + r"([-+−]?" + _NUM + r")")
# a span: "over 4 MHz", "across 2 V", "a span of 4 MHz": the difference of a sweep's ends, not either end
SPAN_WORDS = re.compile(r"\b(?:over|across|spanning|span of|width of|range of)\s+(" + _NUM + r")\s*" + _UNIT, re.I)
_ENDS = (("from", "to"), ("start", "stop"), ("lo", "hi"), ("min", "max"), ("first", "last"), ("low", "high"))
# a range with its unit at each end: "2 mm-4 mm", "1 kOhm-3 kOhm" (read as mm⁻⁴ and Ohm⁻³, the second end unread)
SPAN = re.compile(r"(?<![\w.:/\-\[])([-+−]?" + _NUM + r")\s*(" + _UNIT_BODY + r")\s*(?:-|–|—|\.\.)\s*(" + _NUM +
                  r")\s*" + _UNIT)
# an arithmetic expression on named columns, a fit's x or y ("(stage_position_mm - 10) * 6.6713"): its numbers are in
# its columns' units, which it doesn't write, so a number written in a unit may match one of them as written ("10 mm",
# "6.6713 ps"). A record's other bare numbers never do: a count of points matched "201 µeV" (review, 2026-12-22)
_TOKEN = re.compile(r"\s*(?:(?P<num>\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)|(?P<name>[A-Za-z_][\w.]*)|(?P<op>\*\*|[-+*/^])|"
                    r"(?P<open>\()|(?P<close>\))|(?P<comma>,))")
# not numbers: citations, run ids, dates, times, list numbers, and ids of hex digits (a run's uuid, a seal's SHA-256),
# which read as numbers otherwise: a uuid's 2123e834-… as 2123e834, or its 3abcdef0-… as 3
SKIP = re.compile(r"\[[^\]]*\]|\b\d{8}-\d{6}[\w.-]*|\b\d{4}-\d{2}-\d{2}(?:[T ]\d{1,2}:\d{2}(?::\d{2})?)?|"
                  r"\b\d{1,2}:\d{2}(?::\d{2})?\b|^\s*\d+[.)]\s|"
                  r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b|\b(?=\d*[a-fA-F])[0-9a-fA-F]{16,}\b", re.M)
# a record's own bookkeeping, never a measurement: an event's line numbers, times, links and whose it is
BOOKKEEPING = ("seq", "own_seq", "prev", "t", "wall", "user", "whose", "ai", "sha256", "uuid",
               "version", "position",   # an entry's or a procedure's version, a queue item's place (Haines's "2.000")
               "labharness")            # the Kelvin a run was measured with: its 0.3.62 is no 0.3
# a value a record holds as a whole number and in no unit, as values_in gives its unit: a count (a run's points, its
# queue's done, "all 2 points recorded", "2 of 2"), or a value said no finer than that. Only a number written to a
# whole matches it: "exponent 2.000" passed on a run of 2 points (review of 0.3.64, Y086). No unit is spelled so
WHOLE = "(a whole number)"
# a record's field named so holds seconds (duration_s, eta_s, per_point_s): its 2.0 is no bare 2
SECONDS_KEY = "_s"

Found = Tuple[str, float, float, float, Optional[str]]   # as written, value, its SI scale, its rounding, its unit


def _float(text: str) -> float:
    return float(text.replace("−", "-"))


def _simple(unit: str) -> Tuple[bool, float, Optional[str]]:
    """(known, SI scale, the unit without its prefix) of one unit, read as units.py reads it (TΩ is 1e12 Ω)."""
    from .units import _name, split
    if unit in OWN_UNITS:
        return True, 1.0, SAME_UNIT.get(unit, unit)
    parts = split(_name(unit)) if unit else None
    if parts is not None:
        return True, 10.0 ** parts[0], SAME_UNIT.get(parts[1], parts[1])
    return False, 1.0, None


def _factors(text: str, power: int, dims: Dict[str, int]) -> Optional[float]:
    """The SI scale of a product of units ("V·s", "cm²", "Vs"), each power added to dims; None: not all known."""
    scale = 1.0
    for part in re.split(r"[·⋅*]|\s+", text.strip("()").strip()):
        m = re.fullmatch(r"(%s)(%s)?" % (_SYM, _POW.replace(_LENGTH, "")), part)
        if not m:
            return None
        sym, p = m.group(1), int((m.group(2) or "1").translate(_SUP).lstrip("^")) * power
        known, s, base = _simple(sym)
        if not known:   # units side by side: Vs is V·s
            split = next((i for i in range(1, len(sym)) if _simple(sym[:i])[0] and _simple(sym[i:])[0]), 0)
            if not split or p != power:
                return None
            for u in (sym[:split], sym[split:]):
                _, s1, b = _simple(u)
                scale *= s1 ** p
                dims[str(b)] = dims.get(str(b), 0) + p
            continue
        scale *= s ** p
        dims[str(base)] = dims.get(str(base), 0) + p
    return scale


def unit_of(unit: str) -> Tuple[bool, float, Optional[str]]:
    """(known, SI scale, the unit without its prefix) of a unit as written: "mV" is (True, 1e-3, "V"), "cm²/(V·s)"
    (True, 1e-4, "V-1.m2.s-1"). A compound unit not all known is its first unit's, as before it was read whole."""
    simple = _simple(unit)
    if simple[0] or not unit or not re.search(r"[/·⋅*^⁻¹²³⁴⁰\d]", unit):
        return simple
    dims: Dict[str, int] = {}
    top, _, bottom = unit.partition("/")
    scale = _factors(top, 1, dims)
    under = _factors(bottom, -1, dims) if bottom else 1.0
    if scale is None or under is None:
        return _simple(re.match(_SYM, unit).group(0) if re.match(_SYM, unit) else "")
    dims = {k: v for k, v in dims.items() if v}
    if len(dims) == 1 and list(dims.values()) == [1]:
        return True, scale * under, list(dims)[0]
    return True, scale * under, ".".join("%s%d" % kv for kv in sorted(dims.items()))


def _step(raw: str, figures: int = 3) -> float:
    """Half the last digit written: what rounds to it. A whole number's trailing zeros after figures significant
    ones are its rounding (59100 is 591 hundreds; figures 1: an uncertainty's, ± 900)."""
    low = raw.lower()
    if "e" in low:
        mant, power = low.split("e")
        decimals = len(mant.split(".")[1]) if "." in mant else 0
        return 0.5 * 10.0 ** (int(power) - decimals)
    if "." not in raw:
        digits = raw.lstrip("+-−").lstrip("0")
        zeros = len(digits) - len(digits.rstrip("0"))
        return 0.5 * 10.0 ** zeros if zeros and len(digits) - zeros >= figures else 0.5
    return 0.5 * 10.0 ** (-len(raw.split(".")[1]))


def numbers_in(text: str, counts: bool = True, spans: Optional[List[Found]] = None) -> List[Found]:
    """(as written, value, its SI scale, its rounding, its unit without prefix or None) of each number worth checking
    in text (counts: leave out small whole numbers without a unit, which count things): both ends of a range, and an
    uncertainty after ±, each in the unit written after them. spans: given, a span ("over 4 MHz") goes there, to be
    checked against the ends of a sweep, not as a value."""
    out: List[Found] = []
    clean = SKIP.sub(lambda m: " " * len(m.group(0)), str(text or ""))
    if spans is not None:
        mine: List[Found] = []

        def spanned(m: "re.Match[str]") -> str:
            raw, unit = m.group(1), m.group(2) or ""
            known, scale, base = unit_of(unit)
            if not known:   # "over 5 points", "over 3 sweeps", "over 2 hours": a count or words, read as any number
                return m.group(0)
            mine.append(("%s %s" % (raw, unit), _float(raw), scale, _step(raw), base))
            return " " * len(m.group(0))
        clean = SPAN_WORDS.sub(spanned, clean)
        spans.extend(mine)

    def add(written: str, raw: str, exp: Optional[str], unit: str, err: str = "") -> None:
        try:   # an uncertainty rounds at one figure; a value written with one, where it does
            v, step = _float(raw), max(_step(raw, 1 if written.startswith("±") else 3), _step(err, 1) if err else 0)
            if exp:
                v *= 10.0 ** int(exp.replace("−", "-"))
                step *= 10.0 ** int(exp.replace("−", "-"))
        except (ValueError, OverflowError):   # not a number, or one no float holds (1e999)
            return
        if not (math.isfinite(v) and math.isfinite(step)):
            return
        known, scale, base = unit_of(unit)
        is_int = "." not in raw and not exp and "e" not in raw.lower()
        if is_int and not known and abs(v) <= 12 and counts:   # a count, a step's number: not a measurement
            return
        out.append((written, v, scale, step, base))

    def bracketed(m: "re.Match[str]") -> str:   # (a ± b)eN unit: both numbers at that power, in that unit
        raw, err, unit = m.group(1), m.group(3), m.group(7) or ""
        exp = m.group(4) or m.group(5) or (m.group(6) or "").translate(_SUPERS) or None
        written = m.group(0).strip()
        if unit.lower() in NOT_UNITS:   # the sentence's next word: the number as written, in no unit
            written, unit = written[:len(written) - len(unit)].strip(), ""
        add(written, raw, exp, unit, err)
        add(("± %s%s %s" % (err, "e%s" % exp if exp else "", unit)).strip(), err, exp, unit)
        return " " * len(m.group(0))
    clean = BRACKETED.sub(bracketed, clean)

    def ranges(m: "re.Match[str]") -> str:
        a, b, unit = m.group(1), m.group(2), m.group(3) or ""
        add(("%s %s" % (a, unit)).strip(), a, None, unit)
        add(("%s %s" % (b, unit)).strip(), b, None, unit)
        return " " * len(m.group(0))

    def spans(m: "re.Match[str]") -> str:   # each end in its own unit, of one kind: 2 mm-4 mm, 1 kOhm-3 kOhm
        a, first, b, unit = m.group(1), m.group(2), m.group(3), m.group(4) or ""
        one, other = unit_of(first), unit_of(unit)
        if not (one[0] and other[0] and one[2] == other[2]):   # 3e10 cm-2 s-1, 2 mm-3 points: read one by one
            return m.group(0)
        add("%s %s" % (a, first), a, None, first)
        add(("%s %s" % (b, unit)).strip(), b, None, unit)
        return " " * len(m.group(0))

    def listed(m: "re.Match[str]") -> str:   # each in the unit after the last, where that is a unit Kelvin reads
        unit = m.group(3) or ""
        if not unit or unit.lower() in NOT_UNITS or not unit_of(unit)[0]:   # "1, 2 and 3 points": one by one
            return m.group(0)
        for raw in [m.group(1)] + _LISTED_ONE.findall(m.group(2)):
            add("%s %s" % (raw, unit), raw, None, unit)
        return " " * len(m.group(0))
    clean = SPAN.sub(spans, clean)
    clean = LISTED.sub(listed, clean)
    clean = RANGE.sub(ranges, clean)
    for m in NUMBER.finditer(clean):
        raw, exp, pm, err, unit = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5) or ""
        whole = m.group(0).strip()
        if unit.lower() in NOT_UNITS:   # the sentence's next word: the number as written, in no unit
            whole, unit = whole[:len(whole) - len(unit)].strip(), ""
        if pm and err:
            add(("%s %s" % (m.group(0)[:m.start(3) - m.start(0)].strip(), unit)).strip(), raw, exp, unit, err)
            add(("± %s %s" % (err, unit)).strip(), err, exp, unit)
        else:
            add(whole, raw, exp, unit)
    return out


# a set point's own fields, in its key's unit: a sweep's ends and step, its values, a ramp's legs' ends ("to"); a
# ramp's rate, a wait's within, every and points keep theirs (none said)
IN_KEYS_UNIT = ("from", "to", "step", "values", "value", "start", "stop", "center", "span", "ramp", "before")


def with_units(record: Any, unit_for: Any) -> Any:
    """A record with its instruments' numbers in their units, as {"value": x, "unit": u}: a snapshot's {instrument:
    {parameter: value}}, a plan's set points under their keys (tc.setpoint: 2, magnet.B: {values: [0, 2]}), a command's
    value and before beside its target, a {key, value} (a run's stabilized set points) without a unit of its own.
    unit_for(key): the unit of instrument.parameter, or None (unknown, or none). A 2 K set point held as a bare 2
    matched any number written without a unit (Prof. Haines, round 5, F344)."""
    def wrap(x: Any, unit: str) -> Any:
        if isinstance(x, (int, float)) and not isinstance(x, bool):
            return {"value": x, "unit": unit}
        if isinstance(x, list):
            return [wrap(i, unit) for i in x]
        if isinstance(x, dict):
            return {k: wrap(v, unit) if str(k) in IN_KEYS_UNIT else walk(v, None) for k, v in x.items()}
        return x

    def unit_of_key(key: str) -> Optional[str]:
        try:
            u = unit_for(key)
        except Exception:   # a key no instrument of this lab has: its numbers as they are
            return None
        return str(u) if u else None

    def walk(v: Any, inst: Optional[str]) -> Any:
        if isinstance(v, dict):
            out: Dict[Any, Any] = {}
            named = v.get("target") if isinstance(v.get("target"), str) else v.get("key") if not v.get("unit") else None
            target = unit_of_key(named) if isinstance(named, str) and "." in named else None
            for k, x in v.items():
                key = str(k)
                unit = target if target and key in ("value", "before") else \
                    unit_of_key(key) if "." in key else unit_of_key("%s.%s" % (inst, key)) if inst else None
                out[k] = wrap(x, unit) if unit else walk(x, key if "." not in key else None)
            return out
        if isinstance(v, list):
            return [walk(x, inst) for x in v]
        return v
    if isinstance(record, str):   # a plan's text: read as the plan it is, else left as text
        import yaml
        try:
            parsed = yaml.safe_load(record)
        except yaml.YAMLError:
            return record
        return walk(parsed, None) if isinstance(parsed, dict) else record
    return walk(record, None)


def without_bookkeeping(record: Any) -> Any:
    """A record (an event, a run's meta) without its own bookkeeping fields (BOOKKEEPING), its queue's too (a run's
    place in its queue)."""
    if not isinstance(record, dict):
        return record
    return {k: without_bookkeeping(v) if k == "queue" else v for k, v in record.items() if k not in BOOKKEEPING}


def values_in(record: Any) -> List[Tuple[float, Optional[str]]]:
    """Every number a record holds, with its unit when the record says it (a dict's "unit" for the numbers beside
    it, a fit's "units" for its "values" and "errors", a unit written after a number in text; None: not said): in its
    fields, and written in its text (a plan's, a step's). A number in a prefixed unit is held in SI ({"value": 50,
    "unit": "mV"} holds 0.05 V; a fit's tau 12.449 in "ps" holds 1.2449e-11 s). One held as a whole number in no unit
    (an int, or written so in its text: "all 2 points recorded") is held as WHOLE; a field named *_s, in seconds."""
    out: List[Tuple[float, Optional[str]]] = []
    seconds = unit_of("s")

    def walk(v: Any, unit: Tuple[bool, float, Optional[str]] = (False, 1.0, None)) -> None:
        if isinstance(v, bool):
            return
        if isinstance(v, (int, float)):
            if math.isfinite(float(v)):
                out.append((float(v) * unit[1], unit[2] if unit[0] or isinstance(v, float) else WHOLE))
        elif isinstance(v, str):
            for _, x, scale, step, base in numbers_in(v, counts=False):
                out.append((x * scale, base if base is not None else WHOLE if step >= 0.5 else None))
        elif isinstance(v, dict):
            said = v.get("unit")
            here = unit_of(said) if isinstance(said, str) and said else (False, 1.0, None)
            units = v.get("units")
            paired = [k for k in ("values", "errors") if isinstance(units, list) and isinstance(v.get(k), list)
                      and len(v[k]) == len(units)]
            for k in paired:
                for x, u in zip(v[k], units):
                    walk(x, unit_of(u) if isinstance(u, str) and u else (False, 1.0, None))
            if len(paired) == 2:   # a kept fit's values as its report shows them, at their errors
                for x, e, u in zip(v["values"], v["errors"], units):
                    shown(x, e, unit_of(u) if isinstance(u, str) and u else (False, 1.0, None))
            shown(v.get("num"), v.get("err"), here)   # a result as reports show it: 952 ± 82 GΩ as 950
            for k, x in v.items():
                if k not in paired:
                    walk(x, here if here[0] else seconds if str(k).endswith(SECONDS_KEY) else (False, 1.0, None))
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)

    def shown(x: Any, err: Any, unit: Tuple[bool, float, Optional[str]]) -> None:
        """A value held with its uncertainty also holds the value a report prints for it (Adeyemi, 2026-12-22: 'R
        about 950 GΩ' was not found beside the report's 950 ± 80 GΩ, the record's 952 ± 82)."""
        from .reports.numbers import at_its_error
        if all(isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n) for n in (x, err)) \
                and err > 0:
            out.append((at_its_error(x, err) * unit[1], unit[2]))
    walk(record)
    return out


def _expression(text: str) -> List[float]:
    """The numbers of an arithmetic expression on named columns (_TOKEN), [] for text that is none: prose ("all 201
    points recorded", two words side by side), a plan's YAML, a lone number, a unit ("cm-2", "1/s": no column)."""
    text = text.strip()
    if not text or len(text) > 2000:
        return []
    nums: List[float] = []
    names = ops = pos = 0
    last = ""   # what came before: num, name, op, open, close, comma
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if m is None or m.end() == pos:
            return []
        pos, kind = m.end(), m.lastgroup or ""
        if kind in ("num", "name") and last in ("num", "name", "close") or \
                kind == "open" and last in ("num", "close"):   # side by side: words, not an expression
            return []
        if kind == "num":
            nums.append(float(m.group("num")))
        names += kind == "name" and not unit_of(m.group("name"))[0]   # a column, not a unit
        ops += kind == "op"
        last = kind
    return nums if names and ops else []


def expression_numbers(record: Any) -> List[float]:
    """The numbers of every arithmetic expression a record holds in its text: a fit's x and y, a computed column's
    formula. Only these match a number written in a unit as written ("10 mm" a fit's "(stage_position_mm - 10)")."""
    out: List[float] = []

    def walk(v: Any) -> None:
        if isinstance(v, str):
            out.extend(_expression(v))
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
    walk(record)
    return out


# a key's head only from where a key can begin: unanchored, the lazy head was tried from every character of a long
# token (a run's base64 note of 42668 characters took 69 s on every write_entry: 0.3.61's review)
_TEXT_END = re.compile(r"(?<![\w.])([\w.]*?)(from|start|lo|min|first|low)\s*:\s*([-+]?" + _NUM + r")(?:[ \t]*" +
                       _UNIT + ")?")


def span_values(record: Any) -> List[Tuple[float, Optional[str]]]:
    """The spans a record holds, in SI with their unit (None: not said): the difference of a sweep's two ends ({from,
    to}, start and stop, vna.f_start and vna.f_stop, lo and hi, min and max), in its fields or written in a plan's
    text. Only a span written as one ("over 4 MHz") is checked against these."""
    out: List[Tuple[float, Optional[str]]] = []
    ends = dict(_ENDS)

    def number(x: Any) -> bool:
        return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))

    def walk(v: Any, unit: Tuple[bool, float, Optional[str]]) -> None:
        if isinstance(v, dict):
            said = v.get("unit")
            here = unit_of(said) if isinstance(said, str) and said else unit
            for k, x in v.items():
                for a, b in ends.items():
                    other = str(k)[:-len(a)] + b if str(k).endswith(a) else None
                    if other is not None and number(x) and number(v.get(other)):
                        out.append((abs(float(v[other]) - float(x)) * here[1], here[2]))
                walk(x, here)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x, unit)
        elif isinstance(v, str) and len(v) < 200000:
            for m in _TEXT_END.finditer(v):
                head, a = m.group(1), m.group(2)
                far = re.search(r"(?<![\w.])%s%s\s*:\s*([-+]?%s)(?:[ \t]*%s)?" % (
                    re.escape(head), ends[a], _NUM, _UNIT), v)
                if far is None:
                    continue
                one, other = unit_of(m.group(4) or ""), unit_of(far.group(2) or "")
                try:
                    out.append((abs(_float(far.group(1)) * other[1] - _float(m.group(3)) * one[1]),
                                one[2] if one[0] else other[2] if other[0] else None))
                except (ValueError, OverflowError):
                    pass
    walk(record, (False, 1.0, None))
    return out


def _fits(base: Optional[str], held: Set[Optional[str]], whole: bool = False) -> bool:
    """Whether a number written in `base` (None: no unit) matches a record's value said in these units (None: no unit
    said): one in no unit, or in this one; a percentage only one the record says in %, on every path a number is
    checked by (Wei's "5 %, 20 % and 80 %" passed on a step of 5 and 20 points; "over 20 %" still did as a span). A
    number written without a unit only one the record holds without one: Prof. Haines's "exponent 2.000" passed on
    his 2 T field (round 5, F344), so "every number is in the records" was said of one that was in none (Wei, Y086).
    whole: the number is written to a whole (its rounding a unit or more), as a count is: only such a number matches a
    value held as a whole number in no unit (WHOLE), never one written finer: "exponent 2.000" passed on a run's 2
    points, its queue place and its "2 of 2" (review of 0.3.64)."""
    if base == "%":
        return base in held
    bare = None in held or whole and WHOLE in held
    return bare if base is None else bare or base in held


def check(text: str, records: Iterable[Any]) -> Dict[str, Any]:
    """{"checked": how many numbers, "found": [as written], "missing": [as written: no cited record holds it]}."""
    records = list(records)
    units: Dict[float, Set[Optional[str]]] = {}
    for x, base in values_in(records):
        units.setdefault(x, set()).add(base)
    values = sorted(units)
    written_as = sorted(set(expression_numbers(records)))
    found: List[str] = []
    missing: List[str] = []
    spans: List[Found] = []
    numbers = numbers_in(text, spans=spans)
    widths = span_values(records)
    for written, v, scale, step, base in spans:   # "over 4 MHz": a sweep's span, or a value the records hold
        target, tol = v * scale, abs(step * scale) * (1 + 1e-9)
        whole = abs(step * scale) >= 0.5   # written to a whole, as a count is
        ok = any(abs(w - target) <= tol and _fits(base, {u}, whole) for w, u in widths) or any(
            abs(abs(x) - target) <= tol and _fits(base, units[x], whole)
            for x in _near(values, target, tol) + _near(values, -target, tol))
        (found if ok else missing).append(written)
    for written, v, scale, step, base in numbers:
        target = v * scale
        tol = abs(step * scale) * (1 + 1e-9)   # its rounding alone: a floor let 0.004 ps match any 0
        whole = abs(step * scale) >= 0.5

        def near(xs: List[float], at: float, within: float) -> bool:   # a sign in words too
            return any(abs(abs(x) - abs(at)) <= within and _fits(base, units[x], whole)
                       for x in _near(xs, at, within) + _near(xs, -at, within))
        within = abs(step) * (1 + 1e-9)   # as written: an expression's number, in its columns' unsaid units
        ok = near(values, target, tol) or (scale != 1.0 and any(
            abs(abs(x) - abs(v)) <= within for x in _near(written_as, v, within) + _near(written_as, -v, within)))
        (found if ok else missing).append(written)
    return {"checked": len(found) + len(missing), "found": found, "missing": missing}


def _near(values: List[float], target: float, tol: float) -> List[float]:
    import bisect
    lo = bisect.bisect_left(values, target - tol)
    hi = bisect.bisect_right(values, target + tol)
    return values[lo:hi]


def said(result: Dict[str, Any]) -> str:
    if not result["checked"]:
        return "no numbers to check"
    if not result["missing"]:
        return "every number (%d) is in the records it cites" % result["checked"]
    return "%d of %d numbers are in the records it cites; not found: %s" % (
        len(result["found"]), result["checked"], ", ".join(result["missing"][:12]))


def as_json(result: Dict[str, Any]) -> str:
    return json.dumps(result, ensure_ascii=False)
