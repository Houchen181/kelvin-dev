"""Kelvin's one unit system: the unit of an expression of a run's columns (lockin.X / smu.I is in Ω, lockin.X / 1e-6 in
µV, (x1 + x2 + x3) / 3 in V, deriv(lockin.X, magnet.B) in V/T), of an Analysis pane step's result (d/dx, ∫ dx, scale),
of the parameters of a model written as an expression (R0*(1 + a*x**2): R0 in y's unit, a in 1/x²), and how a value in
one unit is shown in another (factor). fit_run, plot_runs, compute, the Analysis pane and value_of all ask here, so an
expression can't be in V in one tool and in µV in another (Kenji's average of three V columns, 0.3.60).

A unit is a product of named units with exponents, times a power of ten; V/A is written Ω again, A/V S and V·A W. A
number in an expression is a pure number: (x1 + x2 + x3) / 3, x * 0.5 and 2*pi*f keep their unit, and so does the mean
of any number of terms ((s0.x + … + s9.x) / 10). The power of ten its numbers bring all together moves the prefix
where an SI prefix can say it (lockin.X / 1e-6 is in µV, x * 1e3 in mV), said where a tool converts it (a gain of 1000
would leave it in V); 100 times a ratio is in %; where no prefix can (field / 10000, lockin.X / 100) it may be a
conversion by hand or a gain, and the unit can't be told. A number that carries a unit of its own (lockin.X / 100 /
1e-8, volts over a gain and a current) can't be told from one that doesn't: the unit by its columns is said (µV), and a
tool asked for another (Ω) refuses unless told to take the values as they are (assume_unit). None is said only where
the algebra can't tell (V + K, field / 10000), with why; "" only of what has no unit (a ratio, a normalized curve, a
logarithm)."""
from __future__ import annotations

import ast
import math
import re
import threading
from fractions import Fraction
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from . import expr

PREFIX = {"f": -15, "p": -12, "n": -9, "µ": -6, "m": -3, "k": 3, "M": 6, "G": 9, "T": 12}
_PREFIX_OF = {v: k for k, v in PREFIX.items()}
# G (gauss) and Oe (oersted) take prefixes too: kG, kOe (Ngozi's field in Oe, 0.3.60); so do rad, deg, bar and Torr
# (2.5 mrad, 12.5 mdeg of a CD spectrum, 5.2 mTorr, 1.5 kbar, as the notebook's number check read them in 0.3.60) and
# a count rate in cps (25 kcps), and counts themselves (kcounts/s, Mcounts: Lucas's count rate, Y076)
BASES = {"V", "A", "Hz", "W", "s", "Ω", "T", "K", "F", "H", "S", "m", "g", "J", "N", "Pa", "Wb", "eV", "mol", "G",
         "Oe", "rad", "deg", "bar", "Torr", "cps", "counts"}
# what is a number of things, no physical unit: a count rate is a frequency, counts/s shown in kHz as in kcounts/s
_COUNTED = {"counts", "photons"}
# units that take no prefix but are units all the same: a label ending in one names its axis's unit
NAMED = {"%", "ppm", "counts", "count", "dB", "dBm", "dBc", "dBV", "dBW", "°", "degree", "degrees", "min", "h", "d",
         "°C", "cm", "photons"}
# arbitrary units: a label in them says the values' own unit doesn't matter, so any is drawn in them as it is
ARBITRARY = {"a.u.", "a. u.", "arb. u.", "arb.u.", "arb. units", "arb. unit", "arbitrary units"}
NAMED |= ARBITRARY
# one unit written two ways, as instruments and people write it: the SR830's phase in deg is a label's °, a
# counter's counts/s is cps (a label in °, or in kcps, was refused as another unit: 0.3.61's review)
_ALIAS = {"°": "deg", "degree": "deg", "degrees": "deg", "cps": "counts/s", "count": "counts"}
# units that are a number of another (G is 1e-4 T; Oe is the field H whose μ0H is 1e-4 T): (factor, the unit)
_OF = {"min": (60.0, "s"), "h": (3600.0, "s"), "d": (86400.0, "s"), "G": (1e-4, "T"), "Oe": (1e-4, "T"),
       "deg": (math.pi / 180.0, "rad")}
_H = {"Oe"}   # an H field: shown in T or G it is μ0H
LOG = ("dB", "dBm", "dBc", "dBV", "dBW")   # levels in decibels: logarithmic, never converted linearly
_SPELLED = {"ohm": "Ω", "Ohm": "Ω", "ohms": "Ω", "Ohms": "Ω", "Ω": "Ω", "degC": "°C", "℃": "°C", "degF": "°F"}
_SUPER = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")
_SUPER_OF = str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")
# the physical constants an expression may use (expr.CONSTANTS), with their units
CONSTANTS = {"kB": "J/K", "qe": "C", "h": "J·s", "hbar": "J·s", "muB": "J/T", "mu0": "H/m", "eps0": "F/m",
             "c": "m/s", "me": "kg", "G0": "S", "RK": "Ω", "Phi0": "Wb"}
_ELECTRIC = {"Ω": {"V": 1, "A": -1}, "S": {"A": 1, "V": -1}, "W": {"V": 1, "A": 1}}


class Unit:
    """10^ten times a product of named units (prefixed ones, mV, are names of their own), each with its exponent."""

    __slots__ = ("atoms", "ten")

    def __init__(self, atoms: Optional[Dict[str, Any]] = None, ten: Any = 0):
        self.atoms = {k: Fraction(e) for k, e in (atoms or {}).items() if e}
        self.ten = Fraction(ten)

    def __mul__(self, other: "Unit") -> "Unit":
        atoms = dict(self.atoms)
        for k, e in other.atoms.items():
            atoms[k] = atoms.get(k, Fraction(0)) + e
        return Unit(atoms, self.ten + other.ten)

    def __truediv__(self, other: "Unit") -> "Unit":
        return self * other ** -1

    def __pow__(self, n: Any) -> "Unit":
        return Unit({k: e * Fraction(n) for k, e in self.atoms.items()}, self.ten * Fraction(n))

    def __eq__(self, other: Any) -> bool:   # Ω is V/A
        return isinstance(other, Unit) and _expanded(self.atoms) == _expanded(other.atoms) and self.ten == other.ten

    def __hash__(self) -> int:
        return hash((tuple(sorted(_expanded(self.atoms).items())), self.ten))

    @property
    def plain(self) -> bool:
        """No unit at all: a pure number."""
        return not self.atoms and not self.ten

    def text(self) -> Optional[str]:
        """As a physicist writes it (µV, V/T², Ω, %); None when no prefix says its power of ten."""
        atoms = self.atoms
        shorter = _electric(_expanded(atoms))   # V/A is Ω, Ω·A is V: when that leaves fewer units
        if len(shorter) < len(atoms):
            atoms = shorter
        ten = self.ten
        if ten:
            moved = _absorb(atoms, ten)
            if moved is None:
                if atoms:
                    return None
                return "%" if ten == -2 else "ppm" if ten == -6 else ""   # still a ratio, whatever the number
            atoms = moved
        return _written(atoms)


ONE = Unit()


def _expanded(atoms: Dict[str, Fraction]) -> Dict[str, Fraction]:
    """Ω, S and W written as V and A."""
    out: Dict[str, Fraction] = {}
    for k, e in atoms.items():
        for name, f in (_ELECTRIC[k].items() if k in _ELECTRIC else [(k, 1)]):
            out[name] = out.get(name, Fraction(0)) + e * f
    return {k: v for k, v in out.items() if v}


def _electric(atoms: Dict[str, Fraction]) -> Dict[str, Fraction]:
    """V and A together again, where V stood: as Ω (or S) when one is over the other, as W when they are a product
    and nothing of either is left."""
    v, a = atoms.get("V", Fraction(0)), atoms.get("A", Fraction(0))
    if not v or not a or (v > 0) == (a > 0) and (v != a or v < 0):
        return dict(atoms)
    if (v > 0) == (a > 0):
        name, k, used_v, used_a = "W", v, v, a
    else:
        n = min(abs(v), abs(a))
        name, k, used_v, used_a = ("Ω", n, n, -n) if v > 0 else ("S", n, -n, n)
    out: Dict[str, Fraction] = {}
    for key, e in atoms.items():
        if key == "V":
            out[name] = k
            if e - used_v:
                out["V"] = e - used_v
        elif key == "A":
            if e - used_a:
                out["A"] = e - used_a
        else:
            out[key] = e
    return out


def split(name: str) -> Optional[Tuple[int, str]]:
    """A unit's name as (its prefix's power of ten, the unit it prefixes): mV -> (-3, V), TΩ -> (12, Ω); None for one
    that takes no prefix (counts, dBm, %)."""
    if name in BASES:
        return 0, name
    if len(name) > 1 and name[0] in PREFIX and name[1:] in BASES:
        return PREFIX[name[0]], name[1:]
    if name == "cm":
        return -2, "m"
    return None


class UnitError(ValueError):
    """A value that can't be shown in the unit asked, in words."""


def _si(u: Unit) -> Tuple[float, Dict[str, Fraction], bool]:
    """u as a factor times SI units (mV/T: 1e-3 V·T⁻¹; kΩ: 1e3 V·A⁻¹; Oe: 1e-4 T, an H field), and whether it holds
    an H field (Oe). A name that is no unit Kelvin knows (counts, dBm, a.u.) stays a unit of its own."""
    scale = 10.0 ** float(u.ten)
    atoms: Dict[str, Fraction] = {}
    h = False
    for name, e in u.atoms.items():
        parts = split(name)
        p, base = parts if parts is not None else (0, name)
        f = 10.0 ** p
        if base in _ALIAS:   # ° is deg, kcps 1e3 counts/s: one unit however it is written
            s2, a2, h2 = _si(parse(_ALIAS[base]))
            scale *= (f * s2) ** float(e)
            for k, v in a2.items():
                atoms[k] = atoms.get(k, Fraction(0)) + e * v
            h = h or h2
            continue
        if base in _OF:
            h = h or base in _H
            f, base = f * _OF[base][0], _OF[base][1]
        elif base == "%" or base == "ppm":
            f, base = (1e-2 if base == "%" else 1e-6), ""
        elif base in _COUNTED:   # a number of things: counts/s is a rate, 1/s
            base = ""
        scale *= f ** float(e)
        # Hz is 1/s: a count rate in counts/s is shown in kHz (Lucas, F051)
        for k, v in (_ELECTRIC[base].items() if base in _ELECTRIC else [("s", -1)] if base == "Hz" else [(base, 1)]):
            if k:
                atoms[k] = atoms.get(k, Fraction(0)) + e * v
    return scale, {k: v for k, v in atoms.items() if v}, h


def factor(unit_from: str, unit_to: str) -> float:
    """The factor taking values in unit_from to unit_to (V -> mV: 1000; mV/T -> V/T: 1e-3; V/A -> kΩ: 1e-3; s -> min:
    1/60; Oe -> T: 1e-4, as μ0H). UnitError when they are not one quantity, and for a level in dB (logarithmic:
    10^(P/10) is its power, never a factor)."""
    a, b = _name(str(unit_from or "").strip()), _name(str(unit_to or "").strip())
    if a == b or not b:
        return 1.0
    if a in LOG or b in LOG:
        raise UnitError("%s can't be shown in %s (a level in dB is logarithmic: write its power as an expression, "
                        "10**(P/10))" % (unit_from or "a number without a unit", unit_to))
    if not a:
        raise UnitError("a number without a unit can't be shown in %s" % unit_to)
    sa, da, _ = _si(parse(a))
    sb, db, _ = _si(parse(b))
    if da != db:
        raise UnitError("%s can't be shown in %s" % (unit_from, unit_to))
    return sa / sb


# temperatures on scales with another zero: (kelvin per degree, kelvin at its zero)
_TEMPERATURE = {"K": (1.0, 0.0), "mK": (1e-3, 0.0), "µK": (1e-6, 0.0), "°C": (1.0, 273.15), "degC": (1.0, 273.15),
                "℃": (1.0, 273.15), "°F": (5.0 / 9.0, 273.15 - 32 * 5.0 / 9.0), "degF": (5.0 / 9.0, 273.15 - 160.0 / 9.0)}


def converter(unit_from: str, unit_to: str) -> Tuple[float, float]:
    """(scale, offset) taking values in unit_from to unit_to (value * scale + offset): factor's, and for temperatures
    on scales with another zero (K, mK, °C, °F) the offset too, which factor can't give (a file in K paired on another's
    temperature in °C was refused as units "which don't convert": 0.3.62's follow-up). UnitError as factor."""
    a, b = _name(str(unit_from or "").strip()), _name(str(unit_to or "").strip())
    if a in _TEMPERATURE and b in _TEMPERATURE and (_TEMPERATURE[a][1] or _TEMPERATURE[b][1]):
        (sa, oa), (sb, ob) = _TEMPERATURE[a], _TEMPERATURE[b]
        return sa / sb, (oa - ob) / sb
    return factor(unit_from, unit_to), 0.0


def temperature(unit: Any) -> bool:
    """Whether a unit is a temperature (K, mK, °C, degF): one never taken in another unit as it is, since 25 °C is
    not 25 K (Ngozi, W054)."""
    name = _name(str(unit or "").strip())
    if name in _TEMPERATURE:
        return True
    try:
        factor(name, "K")
    except (UnitError, ValueError, ZeroDivisionError):
        return False
    return bool(name)


def spelled(unit: Optional[str]) -> str:
    """A unit as Kelvin writes it: Ohm, kOhm and uV, as files and people type them, are Ω, kΩ and µV, in a compound
    unit too (Ohm/K² is Ω/K²: a reply's 'curvature 0.0042 ± 0.0000019 Ohm/K²' beside a table's Ω, Ngozi Q169)."""
    text = str(unit or "")
    if not re.search(r"[/·*⋅ ()]", text):
        return _name(text)
    return re.sub(r"[A-Za-zµμ]+", lambda m: _name(m.group(0)), text)


def via_mu0(unit_from: str, unit_to: str) -> bool:
    """Whether showing unit_from in unit_to takes an H field to a B field or back (Oe in T: μ0H)."""
    try:
        return _si(parse(_name(unit_from)))[2] != _si(parse(_name(unit_to)))[2]
    except (ValueError, ZeroDivisionError):
        return False


def same(a: Optional[str], b: Optional[str]) -> bool:
    """Whether two units as written are one (Ohm and Ω, uV and µV, V/A and Ω)."""
    if a is None or b is None:
        return a is b
    try:
        return factor(a, b) == 1.0 and factor(b, a) == 1.0
    except UnitError:
        return False


def known(text: Any) -> bool:
    """Whether text is a unit Kelvin knows: each part a unit (mV, cm²/(V·s), %, counts, dBm), not words or numbers."""
    text = str(text or "").strip()
    if not text:
        return False
    if _name(text) in NAMED or split(_name(text)) is not None:
        return True
    u = parse(text)
    return bool(u.atoms) and all(_atom_known(k) for k in u.atoms)


def _atom_known(name: str) -> bool:
    return name in NAMED or split(name) is not None


_LABEL_END = re.compile(r"[(\[]\s*([^()\[\]]*?)\s*[)\]]\s*$")
# words after a unit in a label's bracket that say which value of it, not another unit: "Signal (uV rms)"
_QUALIFIERS = {"rms", "RMS", "pk", "peak", "p-p", "pp", "pk-pk", "peak-to-peak", "avg", "mean"}
# a power as a figure's label marks it raised (plotting.markup: m^{2}, s^{-1}, Hz^{0.5}), read as the unit's power
_RAISED = re.compile(r"\^\{\s*([^{}]*?)\s*\}")
_ANY = object()


def arbitrary(unit: Any) -> bool:
    """Whether a unit is arbitrary units (a.u.): what a label says when the values' own unit doesn't matter."""
    return str(unit or "").strip() in ARBITRARY


def _named_in(inside: str) -> Optional[str]:
    """The unit a label's bracket holds ("µV"; "uV rms": uV; "mm^{2}", as a label marks its power raised: mm^2), or
    None for words or a number ("lock-in", "2 K"). A label's markup never hides its unit: "Area (mm^2)" marked up
    read as no unit, so m² values were drawn under it unconverted, "Area (mm²) (m^2)" (0.3.63's review)."""
    words = _RAISED.sub(r"^\1", inside).replace(",", " ").split()
    while len(words) > 1 and words[-1] in _QUALIFIERS:
        words.pop()
    text = " ".join(words)
    return text if text and (arbitrary(text) or known(text)) else None


def label_unit(label: Any, unit: Any = _ANY) -> Optional[str]:
    """The unit a label names for its axis, as people write one ("Pump-probe delay (ps)": ps, "ΔX [µV]": µV, "MR (%)":
    %, "Signal (uV rms)": uV, "Voltage (mV) [lock-in]": mV, "Intensity (a.u.)"); None when it names none ("R / R(2 K)",
    whose bracket holds a number; "X (lock-in)"). unit: the values' own; a bracket naming a unit they can't be shown in
    is no word on theirs ("I(V)" on a current names its argument), and their own is added after it: an axis is never
    drawn in a unit its title doesn't say (raw volts under "Signal (uV rms)": 0.3.61's review)."""
    text = str(label or "").rstrip()
    while True:
        m = _LABEL_END.search(text)
        if m is None:
            return None
        named = _named_in(m.group(1))
        if named is not None:
            return named if _takes(unit, named) else None
        text = text[:m.start()].rstrip()
        if not text.endswith((")", "]")):   # only a bracket of words after the unit's: "Voltage (mV) [lock-in]"
            return None


def label_claims(label: Any) -> Optional[str]:
    """The unit a label says its axis is in, whatever the values' own: one in brackets set off from its words, as a
    title writes it ("Pump-probe delay (ps)", "ΔX [µV]", "Signal (uV rms)", "Voltage (mV) [lock-in]"); never a
    function's argument ("I(V)", "R(T)": a quantity's name). A label that claims a unit its values can't be shown in
    is never drawn with theirs after it ("Pump-probe delay (ps) (mm)", its caption in mm: Kenji, W034)."""
    text = str(label or "").rstrip()
    while True:
        m = _LABEL_END.search(text)
        if m is None:
            return None
        named = _named_in(m.group(1))
        if named is not None:
            before = text[:m.start()]
            return named if text[m.start()] == "[" or not before or before[-1].isspace() else None
        text = text[:m.start()].rstrip()
        if not text.endswith((")", "]")):
            return None


def _takes(unit: Any, named: str) -> bool:
    """Whether values in unit can be drawn under a label in named: converted (a temperature in °C under K with its
    zero), or, where they have no unit of their own or none Kelvin can tell, under the label's word (a tool asks
    assume_unit for that: datatools.conversion), or the label's is arbitrary."""
    if unit is _ANY or not unit or arbitrary(named):
        return True
    try:
        converter(str(unit), named)
    except (UnitError, ValueError, ZeroDivisionError):
        return False
    return True


def ends(lo: float, hi: float, unit: str = "", scale: Optional[Tuple[float, str]] = None,
         figures: int = 4) -> Tuple[str, str]:
    """A range's two ends as text, each with its unit, in one prefix (scale: (divisor, shown unit) to use another), and
    with the figures that tell them apart where they differ: 12.497 mW and 12.502 mW, never "12.5 mW to 12.5 mW"
    (Sam's look_at, 0.3.60)."""
    from .cards import si_parts
    if scale is None:
        big = max(abs(lo), abs(hi))
        factor_, shown = (si_parts(big, unit)[1:] if big and math.isfinite(big) else (1.0, unit))
    else:
        factor_, shown = scale
    a, b = lo / factor_, hi / factor_
    n = _apart(a, b, figures)
    tail = " " + shown if shown else ""
    return _figures(a, n, n > figures) + tail, _figures(b, n, n > figures) + tail


def _apart(a: float, b: float, figures: int = 4) -> int:
    """The significant figures that tell a range's two ends apart as written: 2.86994 and 2.86996 GHz, never 2.87 and
    2.87 (every range Kelvin writes: captions, cards, tables, the Analysis pane's words)."""
    n = figures
    while n < 12 and a != b and "%.*g" % (n, a) == "%.*g" % (n, b):
        n += 1
    return n


def _figures(v: float, n: int, every: bool) -> str:
    """v to n significant figures; every: with its trailing zeros, so two ends told apart read alike (2.8699 and
    2.8700, never 2.8699 and 2.87)."""
    if not every:
        return "%.*g" % (n, v)
    text = "%#.*g" % (n, v)
    return text[:-1] if text.endswith(".") else text


def beside(value: float, edge: float, unit: str = "", n: int = 4) -> Tuple[str, str]:
    """A value and the edge it is held against (a limit, a watch's threshold), each with its unit in one prefix: the
    value to at least n figures and to those that tell it from the edge, the edge with every digit it was given
    (cards.TYPED: a limit of 876502081.935 rounded to 8.765021e+08 read as above a value past it). "300 mm is outside
    [0, 300] mm" (300.0007 mm: Kenji, W035) and "20 K is above 20 K" (Tomás, F235) read as false. Values a thousand
    times apart or more each in their own prefix, where nothing reads alike: a short's 2 mA against a 1 µA guard, never
    0.001 mA."""
    from .cards import TYPED, figures, num, si, si_parts
    every = figures(edge, 17, TYPED)
    small = min(abs(value), abs(edge))
    if small and math.isfinite(value) and math.isfinite(edge) and max(abs(value), abs(edge)) >= 1000 * small:
        return si(value, unit, n), si(edge, unit, every)
    big = max(abs(value), abs(edge))
    f, shown = si_parts(big, unit)[1:] if big and math.isfinite(big) else (1.0, unit)
    a, b = value / f, edge / f
    tail = " " + shown if shown else ""
    return num(a, _apart(a, b, n)) + tail, num(b, every) + tail


def outside(value: float, lim: Sequence[float], unit: str = "", n: Optional[int] = None) -> Tuple[str, str]:
    """A value and the limits it is outside, as every limit refusal writes them (the gate's, the queue's, a restore's,
    a raw command's, a technique's, a card's): the value in its prefix to the figures that tell it from the edge it
    passed (beside; at least n, None: every digit it holds), with its number in the limits' unit after it where that
    prefix isn't theirs ("-750 nm (-0.00075 mm)": beside [0, 300] it read as inside); and the limits with every digit
    (cards.limits_text). "300 mm is outside [0, 300] mm", for 300.0007 mm or against 299.995 mm, is false (Kenji,
    W035)."""
    from .cards import figures, limits_text
    n = max(4, figures(value)) if n is None else n
    edge = lim[0] if value < lim[0] else lim[1]
    shown, bare = beside(value, edge, unit, n)[0], beside(value, edge, "", n)[0]
    tail = " " + unit if unit else ""
    if shown != bare + tail:
        shown += " (%s%s)" % (bare, tail)
    return shown, limits_text(lim, unit)


def axis_texts(values: Sequence[Any], unit: str = "", n: int = 4, own: bool = False) -> List[str]:
    """A column's values as labels say them (a row's "vna.power = -50 dBm", a curve's): in the prefix of the largest,
    to at least n figures and to those that tell each from its neighbours (2.8695 and 2.87 GHz, never 2.87 twice);
    own: a swept setting's, each with every digit it was set to besides (cards.figures: 2.86817 GHz alone). A value
    that isn't a number stays as it is."""
    from .cards import figures, num, real, si_parts
    reals = [real(v) for v in values]   # NumPy's scalars too (np.int64 -60 dBm lost its unit: 0.3.63's review)
    nums = [v for v in reals if v is not None and math.isfinite(v)]
    big = max((abs(v) for v in nums), default=0.0)
    f, shown = si_parts(big, unit)[1:] if big else (1.0, unit)
    ordered = sorted(set(nums))
    k = n
    for a, b in zip(ordered, ordered[1:]):
        k = max(k, _apart(a / f, b / f, n))
    tail = " " + shown if shown else ""
    return [num(r / f, max(k, figures(r) if own else 0)) + tail if r is not None and math.isfinite(r) else str(v)
            for v, r in zip(values, reals)]


def _one_prefix(lo: float, hi: float, unit: str) -> Optional[Tuple[float, str]]:
    """(divisor, shown unit) where both ends of a range read in one prefix (-5 … 5 V, 1 … 10 mA); None where one would
    read as a tiny fraction of the other (1 nA … 100 µA), each then in its own."""
    from .cards import si_parts
    big = max(abs(lo), abs(hi))
    _, f, shown = si_parts(big, unit) if big and math.isfinite(big) else (big, 1.0, unit)
    if not lo or not hi or min(abs(lo), abs(hi)) / f >= 0.1 or f == 1.0 and shown == unit:
        return f, shown
    return None


def range_ends(lo: float, hi: float, unit: str = "") -> Tuple[str, str]:
    """A range's two ends as text, each with its unit, as tables and captions write them: in one prefix where both
    read in it, to the figures that tell them apart (12.497 mW, 12.502 mW), each in its own where they are far apart
    (1 nA, 100 µA)."""
    from .cards import si
    one = _one_prefix(lo, hi, unit)
    return ends(lo, hi, unit, scale=one) if one is not None else (si(lo, unit), si(hi, unit))


def range_text(lo: float, hi: float, unit: str = "", sep: str = " … ") -> str:
    """A range as cards and tables write it: one unit at its end when both ends read in one prefix (-5 … 5 V, 1 … 10
    mA), each end in its own where one would read as a tiny fraction of the other's (1 nA … 100 µA): never a bare end in
    another unit than the unit written (Alex's card: '0.001 … 10 mA', 0.001 in A); to the figures that tell its ends
    apart (2.86994 … 2.86996 GHz, never 2.87 … 2.87)."""
    from .cards import si
    one = _one_prefix(lo, hi, unit)
    if one is None:
        return "%s%s%s" % (si(lo, unit), sep, si(hi, unit))
    f, shown = one
    n = _apart(lo / f, hi / f)
    return "%s%s%s%s" % (_figures(lo / f, n, n > 4), sep, _figures(hi / f, n, n > 4), " " + shown if shown else "")


def _absorb(atoms: Dict[str, Fraction], ten: Fraction) -> Optional[Dict[str, Fraction]]:
    """A power of ten taken into the prefix of the first unit that can take it (µV, 1/ms), or None."""
    for key, e in atoms.items():
        if e.denominator != 1 or (ten / e).denominator != 1:   # (x / 1e-6)**2 is in µV²
            continue
        parts = split(key)
        if parts is None:
            continue
        p = parts[0] + ten / e
        if p != int(p) or (p and int(p) not in _PREFIX_OF):
            continue
        name = (_PREFIX_OF[int(p)] if p else "") + parts[1]
        if name in atoms and name != key:
            continue
        return {(name if k == key else k): v for k, v in atoms.items()}
    return None


def _power(e: Fraction) -> str:
    if e == 1:
        return ""
    if e.denominator == 1:
        return str(e.numerator).translate(_SUPER_OF)
    return "^%s" % e


def _one(key: str, e: Fraction) -> str:
    name = key if re.fullmatch(r"[^\s()·*/^]+", key) else "(%s)" % key
    if e == Fraction(1, 2):
        return "√" + name
    return name + _power(e)


def _written(atoms: Dict[str, Fraction]) -> str:
    if len(atoms) == 1 and list(atoms.values())[0] == 1:   # one unit, as it was written
        return next(iter(atoms))
    up = [_one(k, e) for k, e in atoms.items() if e > 0]
    down = [_one(k, -e) for k, e in atoms.items() if e < 0]
    if not down:
        return "·".join(up)
    under = down[0] if len(down) == 1 else "(%s)" % "·".join(down)
    return "%s/%s" % ("·".join(up) or "1", under)


# ------------------------------------------------------------------ reading a unit as people write it

_TOKEN = re.compile(r"\s*(?:(?P<pow>\*\*\s*-?\d+(?:\.\d+)?|\^\s*-?\d+(?:\.\d+)?|[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)|(?P<open>\()|"
                    r"(?P<close>\))|(?P<op>[·*⋅×/])|(?P<root>√)|(?P<atom>[^\s()·*⋅×/^√⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+))")


def _name(atom: str) -> str:
    if atom in _SPELLED:
        return _SPELLED[atom]
    if len(atom) > 1 and atom[0] in "uμ" and atom[1:] in BASES:   # uV, μV (a Greek mu) as people type them
        return "µ" + atom[1:]
    for spelled, sign in _SPELLED.items():
        if len(atom) > len(spelled) and atom.endswith(spelled) and atom[:-len(spelled)] in PREFIX:
            return atom[:-len(spelled)] + sign
    return atom


def parse(text: Any) -> Unit:
    """A unit as a card or a file writes it: V, mA, V/T², cm²/(V·s), counts/s, 1/Hz, %. Anything else is a unit of its
    own, whole (a.u., /16384 turn)."""
    text = str(text or "").strip()
    if not text:
        return ONE
    tokens: List[Tuple[str, str]] = []
    at = 0
    while at < len(text):
        m = _TOKEN.match(text, at)
        if not m or m.end() == at:
            return Unit({text: 1})
        tokens.append((m.lastgroup or "", m.group(m.lastgroup)))
        at = m.end()
    if all(v == "1" or _atom_known(_name(v)) for k, v in tokens if k == "atom"):
        # units side by side are a product, as SI writes them: cm^2/(V s) is cm²/(V·s) (Mei's notebook entry); only
        # where every part is a unit, so "counts per second" stays a unit of its own, whole
        spaced: List[Tuple[str, str]] = []
        for kind, value in tokens:
            if spaced and spaced[-1][0] in ("atom", "close", "pow") and kind in ("atom", "open", "root"):
                spaced.append(("op", "·"))
            spaced.append((kind, value))
        tokens = spaced
    try:
        u, rest = _product(tokens)
    except ValueError:
        return Unit({text: 1})
    return u if not rest else Unit({text: 1})


def _product(tokens: List[Tuple[str, str]]) -> Tuple[Unit, List[Tuple[str, str]]]:
    u, tokens = _factor(tokens)
    while tokens and tokens[0][0] == "op":
        op = tokens[0][1]
        v, tokens = _factor(tokens[1:])
        u = u / v if op == "/" else u * v
    return u, tokens


def _factor(tokens: List[Tuple[str, str]]) -> Tuple[Unit, List[Tuple[str, str]]]:
    if not tokens:
        raise ValueError("a unit ends too soon")
    root = tokens[0][0] == "root"
    if root:
        tokens = tokens[1:]
        if not tokens:
            raise ValueError("√ of nothing")
    kind, value = tokens[0]
    if kind == "open":
        u, tokens = _product(tokens[1:])
        if not tokens or tokens[0][0] != "close":
            raise ValueError("a bracket left open")
        tokens = tokens[1:]
    elif kind == "atom":
        if value[0].isdigit() or value[0] in "+-.":
            if value != "1":
                raise ValueError("a number in a unit")
            u = ONE
        else:
            u = Unit({_name(value): 1})
        tokens = tokens[1:]
    else:
        raise ValueError("unexpected %r" % value)
    if tokens and tokens[0][0] == "pow":
        raw = tokens[0][1].translate(_SUPER).lstrip("*^ ").strip()
        u = u ** Fraction(raw).limit_denominator(12)
        tokens = tokens[1:]
    return (u ** Fraction(1, 2) if root else u), tokens


# ------------------------------------------------------------------ what the steps do to a unit (None: not known)

def per(y: Optional[str], x: Optional[str]) -> Optional[str]:
    """dy/dx's unit."""
    return None if y is None or x is None else (parse(y) / parse(x)).text()


def times(y: Optional[str], x: Optional[str]) -> Optional[str]:
    """∫ y dx's unit."""
    return None if y is None or x is None else (parse(y) * parse(x)).text()


def inverse(x: Optional[str]) -> Optional[str]:
    """The unit of 1/x: a time's is a frequency (ms: kHz), a frequency's a time."""
    if x is None:
        return None
    parts = split(x)
    if parts and parts[1] in ("s", "Hz") and (not parts[0] or -parts[0] in _PREFIX_OF):
        return (_PREFIX_OF[-parts[0]] if parts[0] else "") + ("Hz" if parts[1] == "s" else "s")
    return (ONE / parse(x)).text()


def scaled(y: Optional[str], factor: float) -> Optional[str]:
    """The unit of y times a number: a power of ten moves the prefix (V × 1e6: µV), 100 times a ratio is in %; any
    other number is a pure number, and y keeps its unit (V × 2: V)."""
    if y is None:
        return None
    return _times_number(parse(y), factor).text()


def _ten(c: float) -> Optional[int]:
    """c's power of ten, when it is one (1e-6 -> -6)."""
    if not c or not math.isfinite(c):
        return None
    k = round(math.log10(abs(c)))
    return k if abs(abs(c) / 10.0 ** k - 1) < 1e-9 else None


def _times_number(u: Unit, c: float) -> Unit:
    """u times a number: a power of ten is kept with the unit (it moves the prefix: Unit.text); any other number is a
    pure number, which leaves the unit as it was ((x1 + x2 + x3) / 3 is in V: Kenji's average, 0.3.60)."""
    k = _ten(c)
    return Unit(u.atoms, u.ten - k) if k is not None else u


def _ten_words(u: Unit) -> str:
    """Why a unit with a power of ten no prefix says can't be told: field / 10000 may be Oe converted to T by hand,
    lockin.X / 100 volts over a gain."""
    return ("a factor of 10%s that no SI prefix says on %s: a conversion by hand or a gain, which Kelvin can't tell "
            "apart" % (str(int(-u.ten)).translate(_SUPER_OF) if u.ten.denominator == 1 else "^%s" % -u.ten,
                       Unit(u.atoms).text() or "its unit"))


# ------------------------------------------------------------------ an expression's unit

class _Unknown(Exception):
    pass


class _Number:
    """A number written in the expression."""

    __slots__ = ("value",)

    def __init__(self, value: float):
        self.value = float(value)


_SAME = {"abs", "floor", "ceil", "round", "diff", "cumsum", "mean", "std", "min", "max", "sum", "median"}
_PLAIN = {"sign", "exp", "log", "log10", "sin", "cos", "tan", "arcsin", "arccos", "arctan", "arctan2", "sinh",
          "cosh", "tanh", "count"}


def of(text: str, unit_of: Callable[[str], str]) -> Optional[str]:
    """The unit of an expression of a run's columns (expr.py's language); unit_of(name) gives a column's (KeyError for
    a name that is no column). None when it can't be told."""
    return unit_and_why(text, unit_of)[0]


def unit_and_why(text: str, unit_of: Callable[[str], str]) -> Tuple[Optional[str], str]:
    """(the unit of an expression of a run's columns, "") or (None, why it can't be told: "a sum of V and K"). A unit
    whose prefix a power of ten in the expression moved comes with how it was read (x / 1000 in kV: "10⁻³ read as a
    change of prefix…"), which a tool converting it says: a gain or a count of 1000 would leave it in V, and Kelvin
    can't tell them apart (0.3.61's review)."""
    try:
        tree = ast.parse(str(text or "").strip(), mode="eval")
    except SyntaxError:
        return None, "it isn't an expression"
    try:
        u = _walk(tree.body, unit_of)
    except _Unknown as e:
        return None, str(e.args[0]) if e.args else "its parts' units don't make one"
    except (RecursionError, ValueError, ZeroDivisionError, OverflowError) as e:
        return None, str(e) or type(e).__name__
    if isinstance(u, _Number):
        return "", ""
    unit = u.text()
    if unit is None:
        return None, _ten_words(u)
    return _plainest(u, unit), _read_words(u, unit)


# named units as the SI's base ones (V, A and s stand for kg·m²/(A·s³) and the rest: enough to tell a ratio of units
# that cancel, J·s/(Ω·C²), or that make a resistance, mV/µA): (factor, atoms)
_BASE: Dict[str, Tuple[float, Dict[str, int]]] = {
    "J": (1.0, {"V": 1, "A": 1, "s": 1}), "C": (1.0, {"A": 1, "s": 1}), "Wb": (1.0, {"V": 1, "s": 1}),
    "T": (1.0, {"V": 1, "s": 1, "m": -2}), "H": (1.0, {"V": 1, "s": 1, "A": -1}), "F": (1.0, {"A": 1, "s": 1, "V": -1}),
    "Hz": (1.0, {"s": -1}), "N": (1.0, {"V": 1, "A": 1, "s": 1, "m": -1}), "Pa": (1.0, {"V": 1, "A": 1, "s": 1, "m": -3}),
    "eV": (1.602176634e-19, {"V": 1, "A": 1, "s": 1})}


def _base(u: Unit) -> Tuple[float, Dict[str, Fraction]]:
    """u as a factor times V, A, s, m and the units with no SI form here (counts, K, rad...)."""
    scale, atoms, _ = _si(u)
    out: Dict[str, Fraction] = {}
    for name, e in atoms.items():
        f, parts = _BASE.get(name, (1.0, {name: 1}))
        scale *= f ** float(e)
        for k, v in parts.items():
            out[k] = out.get(k, Fraction(0)) + e * v
    return scale, {k: v for k, v in out.items() if v}


def _plainest(u: Unit, unit: str) -> str:
    """A unit of several named ones that the SI says more simply, where it says it exactly: J·s/(Ω·C²) has none (it
    was shown so for a filling factor: Mei, F195), mV/µA is kΩ and mV/A mΩ (a Hall voltage over a current with its
    unit: Ngozi). Anything else as it was written."""
    if len(u.atoms) < 2:
        return unit
    try:
        scale, atoms = _base(u)
    except (ValueError, ZeroDivisionError, OverflowError):
        return unit
    if not atoms:
        return "" if abs(scale - 1.0) < 1e-12 else unit
    for name in ("Ω", "S"):
        s, a = _base(Unit({name: 1}))
        k = _ten(scale / s) if a == atoms else None
        if k == 0:
            return name
        if k is not None and k in _PREFIX_OF:
            return _PREFIX_OF[k] + name
    return unit


def _read_words(u: Unit, unit: str) -> str:
    """How a unit was read from a power of ten in its expression, "" where none moved its prefix."""
    plain = Unit(u.atoms).text()
    if not u.ten or not u.atoms or plain is None or same(plain, unit):
        return ""
    k = -u.ten
    number = ("10%s" % str(int(k)).translate(_SUPER_OF)) if k.denominator == 1 else "10^%s" % k
    return ("its %s read as a change of prefix, %s for %s: were it a gain or a count, it would be in %s"
            % (number, unit, plain, plain))


class Quantity(NamedTuple):
    """An expression's values and their unit: a unit as Kelvin writes it, "" for none (a ratio), or None where it
    can't be told (why says why; beside a unit, why says how a power of ten in it was read: unit_and_why)."""
    values: Any
    unit: Optional[str]
    why: str = ""


def evaluate(text: str, column: Callable[[str], Any], unit_of: Callable[[str], str], np: Any) -> Quantity:
    """An expression of a run's columns worked out with its unit, the one way every tool does it: column(key) its
    values (KeyError: no such column), unit_of(key) its unit (KeyError likewise). expr.ExprError: not worked out."""
    values = expr.evaluate(text, column, np)
    unit, why = unit_and_why(text, unit_of)
    return Quantity(values, unit, why)


def _column(name: str, unit_of: Callable[[str], str]) -> Any:
    try:
        return parse(unit_of(name))
    except KeyError:
        pass
    if name in CONSTANTS:
        return parse(CONSTANTS[name])
    if name in expr.CONSTANTS:
        return _Number(expr.CONSTANTS[name])
    raise _Unknown("no column %s" % name)


def _either(a: Any, b: Any) -> Any:
    """What a sum (or a choice between two) is in: the same unit on both sides, a bare number taking the other's."""
    if isinstance(a, _Number) and isinstance(b, _Number):
        return _Number(a.value)
    if isinstance(a, _Number):
        return b
    if isinstance(b, _Number) or a == b:
        return a
    raise _Unknown("a sum of %s and %s" % (a.text() or "?", b.text() or "?"))


def _rezeroed(a: Any, b: Any, minus: bool) -> Any:
    """A temperature moved to another scale's zero by hand: °C + 273.15 is in K, K - 273.15 in °C (temperature +
    273.15 on a °C column, read as °C, was converted to K again: ZnO drawn at 746 K, Ngozi c15). °F + 459.67 (in °R,
    which Kelvin doesn't have) is no unit it can tell. None for any other sum."""
    if isinstance(a, _Number) == isinstance(b, _Number):
        return None
    number, unit = (a, b) if isinstance(a, _Number) else (b, a)
    shift = -number.value if minus and unit is a else number.value
    if minus and unit is b:   # 273.15 - T is no temperature on any scale
        return None
    name = unit.text() or ""
    if name in ("°C", "degC") and abs(shift - 273.15) < 0.2:
        return parse("K")
    if name == "K" and abs(shift + 273.15) < 0.2:
        return parse("°C")
    if name in ("°F", "degF") and abs(shift - 459.67) < 0.2:
        raise _Unknown("°F + 459.67, in °R (write the column alone: Kelvin converts °F to K)")
    return None


def _product_of(a: Any, b: Any, divide: bool) -> Any:
    if isinstance(a, _Number) and isinstance(b, _Number):
        return _Number(a.value / b.value if divide else a.value * b.value)
    if isinstance(b, _Number):   # x * 1e6, x / 1e-6, x / 3
        if divide and not b.value:
            raise _Unknown("a division by zero")
        return _times_number(a, 1.0 / b.value if divide else b.value)
    if isinstance(a, _Number):   # 1e6 * x, 1e-3 / x
        return _times_number(b ** -1 if divide else b, a.value)
    return a / b if divide else a * b


def _terms(node: Any) -> int:
    """How many terms a sum has (a + b - c: 3); 1 for anything else."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
        return _terms(node.left) + _terms(node.right)
    return 1


def _mean(node: Any, a: Any, b: Any, divide: bool) -> bool:
    """Whether a product or quotient is the mean of a sum's terms, (a1 + … + an) / n or (a1 + … + an) * (1/n): its
    number is a count whatever it is, so the mean is in the terms' unit (an average of ten V columns over 10 was left
    without one, and a hundred over 100 too: 0.3.61's review)."""
    if divide:
        if not isinstance(b, _Number) or isinstance(a, _Number):
            return False
        n, summed = b.value, node.left
    elif isinstance(b, _Number) and not isinstance(a, _Number):
        n, summed = (1.0 / b.value if b.value else 0.0), node.left
    elif isinstance(a, _Number) and not isinstance(b, _Number):
        n, summed = (1.0 / a.value if a.value else 0.0), node.right
    else:
        return False
    count = _terms(summed)
    return count > 1 and abs(n - count) < 1e-9 * count


def _exponent(n: Any) -> Fraction:
    if not isinstance(n, _Number):
        raise _Unknown("an exponent with a unit")
    f = Fraction(n.value).limit_denominator(12)
    if abs(float(f) - n.value) > 1e-9:
        raise _Unknown("an odd power")
    return f


def _walk(node: Any, unit_of: Callable[[str], str]) -> Any:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (bool, int, float)):
            return _Number(float(node.value))
        raise _Unknown("a value that isn't a number")
    if isinstance(node, (ast.Name, ast.Attribute)):
        try:
            name = expr._dotted(node)
        except expr.ExprError:
            raise _Unknown("a name")
        return _column(name, unit_of)
    if isinstance(node, ast.BinOp):
        a, b = _walk(node.left, unit_of), _walk(node.right, unit_of)
        if isinstance(node.op, (ast.Add, ast.Sub)):
            if isinstance(a, _Number) and isinstance(b, _Number):
                return _Number(a.value + b.value if isinstance(node.op, ast.Add) else a.value - b.value)
            return _rezeroed(a, b, isinstance(node.op, ast.Sub)) or _either(a, b)
        if isinstance(node.op, (ast.Mult, ast.Div)):
            divide = isinstance(node.op, ast.Div)
            if _mean(node, a, b, divide):   # (s0.x + … + s9.x) / 10 is a mean, in V, however many it averages
                return a if isinstance(b, _Number) else b
            return _product_of(a, b, divide)
        if isinstance(node.op, ast.Pow):
            if isinstance(a, _Number):
                if isinstance(b, _Number):   # a number however large is still a number: 9 ** 9 ** 9 has no unit
                    try:
                        return _Number(a.value ** b.value)
                    except (OverflowError, ZeroDivisionError):
                        return _Number(math.inf)
                if b.plain:
                    return ONE
                raise _Unknown("a power with a unit")
            if not isinstance(b, _Number) and a.plain and b.plain:
                return ONE
            return a ** _exponent(b)
        if isinstance(node.op, ast.Mod):
            return a if isinstance(b, _Number) else _either(a, b)
        raise _Unknown("an operator")
    if isinstance(node, ast.UnaryOp):
        v = _walk(node.operand, unit_of)
        if isinstance(node.op, ast.Not):
            return ONE
        return _Number(-v.value) if isinstance(v, _Number) and isinstance(node.op, ast.USub) else v
    if isinstance(node, (ast.BoolOp, ast.Compare)):
        return ONE
    if isinstance(node, ast.IfExp):
        return _either(_walk(node.body, unit_of), _walk(node.orelse, unit_of))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        return _call(node.func.id, node.args, unit_of)
    raise _Unknown("%s, which the unit algebra doesn't follow" % type(node).__name__)


def _call(name: str, nodes: Sequence[Any], unit_of: Callable[[str], str]) -> Any:
    if name == "col":
        if len(nodes) != 1 or not isinstance(nodes[0], ast.Constant) or not isinstance(nodes[0].value, str):
            raise _Unknown("col")
        return _column(nodes[0].value, unit_of)
    if name == "unit":   # unit(100, "uA"): a number that carries a unit, which the algebra then follows
        if len(nodes) != 2 or not isinstance(nodes[1], ast.Constant) or not isinstance(nodes[1].value, str):
            raise _Unknown("unit")
        value = _walk(nodes[0], unit_of)
        own = parse(_name(nodes[1].value.strip()))
        return own if isinstance(value, _Number) else value * own
    args = [_walk(n, unit_of) for n in nodes]
    if not args:
        raise _Unknown("%s() of nothing" % name)
    first = args[0]
    if name in _SAME or name in ("smooth", "clip", "unwrap"):
        return first
    if name in _PLAIN:
        return ONE
    if name == "sqrt":
        return _Number(math.sqrt(first.value)) if isinstance(first, _Number) else first ** Fraction(1, 2)
    if name in ("hypot", "where") and len(args) >= 2:
        return _either(args[-2], args[-1]) if name == "where" else _either(args[0], args[1])
    if name == "deriv" and len(args) == 2 and not isinstance(args[1], _Number):
        return _product_of(args[0], args[1], True)
    if name == "interp" and len(args) == 3:
        return args[2]
    if name in ("at_min", "at_max") and len(args) == 2:
        return args[1]
    if name == "deg2rad":
        return Unit({"rad": 1})
    if name == "rad2deg":
        return Unit({"deg": 1})
    raise _Unknown("%s(), whose unit it doesn't know" % name)


# ------------------------------------------------------------------ a model's parameters

# A part of a model: its unit as fixed atoms plus multiples of the parameters' units, (atoms, {parameter: multiple}),
# or None for a bare number.
_Form = Optional[Tuple[Dict[str, Fraction], Dict[str, Fraction]]]
_DIMENSIONLESS_ARG = {"exp", "log", "log10", "sin", "cos", "tan", "arcsin", "arccos", "arctan", "sinh", "cosh", "tanh"}


def model_units(formula: str, params: Sequence[str], x_unit: Optional[str], y_unit: Optional[str],
                x_name: str = "x", columns: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The units of a model's parameters where its form fixes them (a*exp(-x/tau) + c: a and c in y's unit, tau in
    x's; R0*(1 + a*x**2): a in 1/x²). The rest are left out, never guessed. columns: the units of the run's columns
    the model reads (tc.T_sample in K, or col("name")): a model that read one gave no parameter a unit, bg = 999.97 ±
    0.39 beside 'bg = 968.47 ± 0.72 Ω' without it (Prof. Haines, F341); one not given leaves the form unknown."""
    try:
        tree = ast.parse(str(formula or "").strip(), mode="eval")
    except SyntaxError:
        return {}
    names = list(params) + ([x_name] if x_unit is None else []) + [_bare(n) for n in ast.walk(tree) if _bare(n)]
    hard: List[Tuple[Dict[str, Fraction], Dict[str, Fraction]]] = []   # (multiples, atoms): sum = atoms
    soft: List[Tuple[Dict[str, Fraction], Dict[str, Fraction]]] = []   # 1 + a*x**2: a*x**2 has no unit, if it can be
    _COLUMNS.units = dict(columns or {})   # (read by _shape, this thread's alone)
    try:
        root = _shape(tree.body, set(names), x_name, x_unit, hard, soft)
    except (_Unknown, RecursionError, ValueError, ZeroDivisionError):
        return {}
    finally:
        _COLUMNS.units = {}
    if root is not None and y_unit is not None:
        level = _equal(root, (parse(y_unit).atoms, {}))
        # a level in decibels as 10*log10(...) is a ratio's logarithm, which no multiple of the parameters' units
        # equals: without y's unit there; a form linear in dB keeps it (c -40.02 dB, a slope in dB/Hz)
        if _solve(hard + [level], names) is not None or not str(y_unit).strip().startswith("dB"):
            hard.append(level)
    if _solve(hard, names) is None:   # the model's own form contradicts itself: say nothing
        return {}
    kept = list(hard)
    for c in soft:
        if _solve(kept + [c], names) is not None:
            kept.append(c)
    found = _solve(kept, names) or {}
    return {p: Unit(found[p]).text() or "" for p in params if p in found and _scale_kept(found[p])}


def _scale_kept(atoms: Dict[str, Fraction]) -> bool:
    """Whether a parameter's unit keeps a temperature scale with its own zero (°C, °F) whole: Ω/°C or a peak at 25 °C,
    never J·°C/K or °C² (an additive scale in a product means nothing)."""
    scaled = [k for k in atoms if _name(k) in _TEMPERATURE and _TEMPERATURE[_name(k)][1]]
    if not scaled:
        return True
    others = [k for k in atoms if k not in scaled and temperature(k)]
    return len(scaled) == 1 and not others and abs(atoms[scaled[0]]) == 1


_COLUMNS = threading.local()   # model_units' columns' units, while _shape walks its form


def _column_form(name: str) -> Optional[Tuple[Dict[str, Fraction], Dict[str, Fraction]]]:
    """A run's column in a model's form, by the unit model_units was given for it; None for one it wasn't."""
    known = getattr(_COLUMNS, "units", None) or {}
    if name not in known:
        return None
    return dict(parse(known[name]).atoms), {}


def _equal(a: Tuple[Dict[str, Fraction], Dict[str, Fraction]],
           b: Tuple[Dict[str, Fraction], Dict[str, Fraction]]) -> Tuple[Dict[str, Fraction], Dict[str, Fraction]]:
    """a = b as (multiples of the parameters' units, the atoms they must make)."""
    multiples = dict(a[1])
    for k, v in b[1].items():
        multiples[k] = multiples.get(k, Fraction(0)) - v
    atoms = dict(b[0])
    for k, v in a[0].items():
        atoms[k] = atoms.get(k, Fraction(0)) - v
    return {k: v for k, v in multiples.items() if v}, {k: v for k, v in atoms.items() if v}


def _scaled(f: _Form, n: Fraction) -> _Form:
    return None if f is None else ({k: v * n for k, v in f[0].items()}, {k: v * n for k, v in f[1].items()})


def _added(a: _Form, b: _Form) -> _Form:
    if a is None or b is None:
        return a if b is None else b
    atoms, multiples = dict(a[0]), dict(a[1])
    for k, v in b[0].items():
        atoms[k] = atoms.get(k, Fraction(0)) + v
    for k, v in b[1].items():
        multiples[k] = multiples.get(k, Fraction(0)) + v
    return {k: v for k, v in atoms.items() if v}, {k: v for k, v in multiples.items() if v}


_NOTHING: Tuple[Dict[str, Fraction], Dict[str, Fraction]] = ({}, {})


def _shape(node: Any, names: set, x_name: str, x_unit: Optional[str], hard: List[Any], soft: List[Any]) -> _Form:
    def walk(n: Any) -> _Form:
        return _shape(n, names, x_name, x_unit, hard, soft)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return None
    if isinstance(node, (ast.Name, ast.Attribute)):
        name = expr._dotted(node)
        if name in names:
            return {}, {name: Fraction(1)}
        if name in (x_name, "x"):
            return dict(parse(x_unit).atoms), {}
        column = _column_form(name)
        if column is not None:
            return column
        if name in CONSTANTS and len(name) > 1:
            return dict(parse(CONSTANTS[name]).atoms), {}
        if name in expr.CONSTANTS and len(name) > 1:   # pi
            return None
        raise _Unknown(name)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        return walk(node.operand)
    if isinstance(node, ast.BinOp):
        a, b = walk(node.left), walk(node.right)
        if isinstance(node.op, (ast.Add, ast.Sub)):
            if a is None or b is None:
                other = a if b is None else b
                if other is not None and other[1]:   # 1 + a*x: the term with parameters is a ratio, unless that
                    soft.append(_equal(other, _NOTHING))   # contradicts the rest
                return other
            hard.append(_equal(a, b))
            return a
        if isinstance(node.op, (ast.Mult, ast.Div)):   # 8.617e-5*x over a temperature: a constant whose unit
            a = _hidden(node.left, a, b)                  # isn't written (eV/K), so Ea/(8.617e-5*x) fixes no unit
            b = _hidden(node.right, b, a)                 # of Ea's: it read 150 mK (Ngozi, c07)
        if isinstance(node.op, ast.Mult):
            return _added(a, b) if a is not None or b is not None else None
        if isinstance(node.op, ast.Div):
            return _added(a, _scaled(b, Fraction(-1))) if a is not None or b is not None else None
        if isinstance(node.op, ast.Pow):
            if b is None and isinstance(node.right, (ast.Constant, ast.UnaryOp)):
                return _scaled(a, Fraction(_number(node.right)).limit_denominator(12))
            if a is not None and not a[1] and b is not None and not b[0] and len(b[1]) == 1 and \
                    isinstance(node.right, ast.Name):   # x**n, n fitted: x's unit to that power, as written (T^n)
                hard.append(_equal(b, _NOTHING))      # a in a*x**n is in y's unit over it: %/(T^n) (Wei, F358)
                base = Unit(a[0]).text()
                return ({"%s^%s" % (base, node.right.id): Fraction(1)}, {}) if base else _NOTHING
            for part in (a, b):
                if part is not None:
                    hard.append(_equal(part, _NOTHING))
            return _NOTHING
        raise _Unknown("an operator")
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "col" and \
            len(node.args) == 1 and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
        column = _column_form(node.args[0].value)   # col("name"): the run's column, by its unit
        if column is None:
            raise _Unknown(node.args[0].value)
        return column
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and len(node.args) == 1 and not node.keywords:
        arg = walk(node.args[0])
        if node.func.id in _DIMENSIONLESS_ARG:
            if arg is not None:
                hard.append(_equal(arg, _NOTHING))
            return _NOTHING
        if node.func.id == "sqrt":
            return _scaled(arg, Fraction(1, 2))
        if node.func.id in ("abs", "floor", "ceil", "round"):
            return arg
    raise _Unknown(type(node).__name__)


def _bare(node: Any) -> str:
    """A number in a model that may be a constant written without its unit (8.617333262e-5, not 2 or 0.5): its name
    among model_units' unknowns, "" for any other node."""
    if not isinstance(node, ast.Constant) or isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
        return ""
    v = abs(float(node.value))
    simple = Fraction(v).limit_denominator(12)
    if v == 0 or (abs(float(simple) - v) < 1e-9 * v and 1e-3 <= v <= 1e3) or v in (1e3, 1e6, 1e9, 1e-3, 1e-6, 1e-9):
        return ""
    return "·%d_%d" % (getattr(node, "lineno", 0), getattr(node, "col_offset", 0))


def _hidden(node: Any, form: _Form, other: _Form) -> _Form:
    """A bare constant's form beside a temperature's: an unknown unit of its own (eV/K), never none."""
    name = _bare(node)
    if not name or form is not None or other is None:
        return form
    if not any(temperature(k) for k in other[0]):
        return form
    return {}, {name: Fraction(1)}


def _number(node: Any) -> float:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_number(node.operand)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    raise _Unknown("a power that isn't a number")


def _solve(rows: List[Tuple[Dict[str, Fraction], Dict[str, Fraction]]], names: Sequence[str]
           ) -> Optional[Dict[str, Dict[str, Fraction]]]:
    """Each row says: the sum of multiples of the names' units makes these atoms. The units the rows fix, by name;
    None when the rows contradict each other. Gaussian elimination, exactly (fractions)."""
    m = [([Fraction(c.get(n, 0)) for n in names], dict(rhs)) for c, rhs in rows]
    pivots: List[int] = []
    r = 0
    for col in range(len(names)):
        at = next((i for i in range(r, len(m)) if m[i][0][col]), None)
        if at is None:
            continue
        m[r], m[at] = m[at], m[r]
        f = m[r][0][col]
        m[r] = ([v / f for v in m[r][0]], {k: v / f for k, v in m[r][1].items()})
        for i in range(len(m)):
            g = m[i][0][col]
            if i == r or not g:
                continue
            rhs = dict(m[i][1])
            for k, v in m[r][1].items():
                rhs[k] = rhs.get(k, Fraction(0)) - g * v
            m[i] = ([a - g * b for a, b in zip(m[i][0], m[r][0])], {k: v for k, v in rhs.items() if v})
        pivots.append(col)
        r += 1
    if any(any(rhs.values()) for _, rhs in m[r:]):
        return None
    return {names[col]: m[i][1] for i, col in enumerate(pivots)
            if all(not m[i][0][j] for j in range(len(names)) if j != col)}


# ------------------------------------------------------------------ a column's conversion, declared once

LIGHT_PS_PER_MM = 1e9 / 299792458.0   # light's time over 1 mm of path: 3.33564 ps
_AMOUNT = re.compile(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*(.*?)\s*$")


class Conversion(NamedTuple):
    """A column's values as another quantity, declared once (an instrument card's convert:, or set_conversion):
    to = (source - t0) * per. A delay stage's position in mm as a delay in ps: t0 the position at zero delay, per the
    ps per mm (light's 3.336 ps/mm a pass, twice that double pass: Kenji's 6.671)."""
    source: str           # the column it converts: stage.position
    name: str             # the quantity it gives: delay
    unit: str             # in: ps
    source_unit: str      # the column's unit: mm
    t0: float             # the column's value at zero, in source_unit
    per: float            # unit per source_unit, every pass counted

    @property
    def key(self) -> str:
        """The converted column's key: stage.delay beside stage.position, delay beside an import's position."""
        head = self.source.rsplit(".", 1)
        return "%s.%s" % (head[0], self.name) if len(head) == 2 else self.name

    def apply(self, value: Any) -> Any:
        if isinstance(value, (list, tuple)):
            return [self.apply(v) for v in value]
        if value is None or isinstance(value, bool):
            return value
        try:
            return (value - self.t0) * self.per
        except TypeError:
            return value

    def words(self) -> str:
        """'delay (ps) = (stage.position - 12.3 mm) × 6.671 ps/mm'."""
        return "%s (%s) = (%s - %g %s) × %.4g %s/%s" % (self.name, self.unit, self.source, self.t0, self.source_unit,
                                                        self.per, self.unit, self.source_unit)

    def spec(self) -> Dict[str, Any]:
        return {"to": self.name, "unit": self.unit, "from_unit": self.source_unit, "t0": self.t0, "per": self.per}


def _amount(v: Any, unit: str, what: str) -> float:
    """A number, or a number and its unit ('12.3 mm', '6.6713 ps/mm'), in unit."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    m = _AMOUNT.match(str(v or ""))
    if not m:
        raise UnitError("%s: %r is not a number" % (what, v))
    said = m.group(2)
    return float(m.group(1)) * (factor(said, unit) if said and unit and not same(said, unit) else 1.0)


def conversion(source: str, spec: Any, source_unit: str = "") -> Conversion:
    """A Conversion from what a card or set_conversion says: {to: delay, unit: ps, t0: 12.3 mm, per: 6.6713 ps/mm}
    or {..., passes: 2} (per then light's 3.336 ps/mm a pass, for a length to a time)."""
    if not isinstance(spec, dict):
        raise UnitError("a conversion is {to, unit, t0, per or passes}")
    name = str(spec.get("to") or "").strip()
    unit = spelled(str(spec.get("unit") or "").strip())
    src_unit = spelled(str(spec.get("from_unit") or source_unit or "").strip())
    if not name or not re.fullmatch(r"[A-Za-z_]\w*", name):
        raise UnitError("a conversion needs its quantity's name in to: (delay)")
    if not unit or not known(unit):
        raise UnitError("a conversion needs a unit it gives (unit: ps)")
    t0 = _amount(spec.get("t0", 0.0), src_unit, "t0")
    if spec.get("per") not in (None, ""):
        per_text = spec["per"]
        per = _amount(per_text, "", "per")
        said = _AMOUNT.match(str(per_text)).group(2) if isinstance(per_text, str) else ""
        if said:   # ps/mm: in the unit asked per the column's
            per *= factor(said, "%s/%s" % (unit, src_unit)) if src_unit else 1.0
    else:
        passes = float(spec.get("passes") or 1)
        try:
            per = LIGHT_PS_PER_MM * factor("ps/mm", "%s/%s" % (unit, src_unit)) * passes
        except (UnitError, ValueError):
            raise UnitError("say per: (ps/mm); passes alone works for a length to a time")
    if not per or not math.isfinite(per):
        raise UnitError("per must be a number other than 0")
    return Conversion(source, name, unit, src_unit, t0, per)


def conversion_for(key: str, unit: str, declared: Sequence[Conversion]) -> Optional[Conversion]:
    """The declared conversion of a column: its own key's (stage.position), else the one whose last part names it
    (an import's position, in a length), its t0 taken into the column's unit."""
    if not key:
        return None
    tail = key.rsplit(".", 1)[-1]
    for c in list(declared):
        if c.source == key or (c.source.rsplit(".", 1)[-1] == tail and "." not in key):
            if unit and c.source_unit and not same(unit, c.source_unit):
                try:
                    k = factor(unit, c.source_unit)
                except (UnitError, ValueError):
                    continue
                return Conversion(key, c.name, c.unit, unit, c.t0 / k, c.per * k)
            return Conversion(key, c.name, c.unit, unit or c.source_unit, c.t0, c.per) if c.source != key else c
    return None
