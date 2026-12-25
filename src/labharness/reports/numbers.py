"""Numbers as reports and slides show them (the user, 2026-11-15: no need to display so many digits; saving them is
fine). The run keeps every digit, in run.h5 and its fit results; only what a report or slide shows is rounded:

- an uncertainty to one significant figure, two when it starts with 1 (0.000043 -> 0.00004, 0.014 -> 0.014);
- its value to the same place, however many figures that takes, and the ± always shown (the owner, 2026-12-23: a
  resonance's 3.9999910 ± 0.0000020 GHz, never "4.000 GHz", which hid kHz shifts; 1.49997 ± 0.00003 V, never a bare
  1.500 V beside a less important channel's 1.591 ± 0.005 V: Priya, Adeyemi);
- a value without an uncertainty to BARE significant figures (signal / noise 524.9 -> 525);
- SI prefixes on compound units too: (1.010 ± 0.024)e-12 A/V -> 1.01 ± 0.02 pA/V."""
from __future__ import annotations

import math
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, Iterable, Optional, Tuple

from ..cards import si, si_parts

FIGURES = 12    # most significant figures of a value shown with its uncertainty: about a float's; past it, none
BARE = 3        # significant figures of a value shown without one
KEPT = FIGURES  # a kept fit's parameter: as any value with its uncertainty
# results a report lists but does not lead with (its key numbers are centres, widths, slopes, a steady level): a
# steady table's drift in time never leads its mean
SECONDARY = {"background", "signal / noise", "noise (rms)", "noise (rms, point to point)",   # bare: older runs'
             "noise (rms, about the mean)", "noise (rms, about the median)", "intercept", "drift (slope)", "mean",
             "drift in time"}


def prefixed(x: float, unit: str) -> Tuple[float, str]:
    """(divisor, shown unit) for a value in unit: as cards.si_parts, and for a compound unit such as A/V or V/mm the
    prefix goes on its numerator (1.01e-12 A/V -> pA/V)."""
    top, slash, rest = unit.partition("/")
    _, factor, shown = si_parts(x, top if slash and top else unit)
    if factor == 1e9 and shown.startswith("G") and abs(x) >= 1e12 * 0.99995:   # cards stop at G: 1.00 TΩ, not 1004 GΩ
        factor, shown = 1e12, "T" + shown[1:]
    return factor, shown + (slash + rest if slash and top else "")


def _round(x: float, place: int) -> str:
    """x rounded half up at the decimal place 10**place, as text: never "-0" and never an exponent. Read to 15
    figures first: 9.95e-13 / 1e-15 is 994.9999999999999 in a float, which rounded to the tens gave 990."""
    d = Decimal("%.15g" % float(x)).quantize(Decimal(1).scaleb(place), rounding=ROUND_HALF_UP)
    if d.is_zero():
        d = d.copy_abs()
    return format(d, "f")


def _place(err: float) -> int:
    """The decimal place of an uncertainty's last digit: one significant figure, two when it starts with 1."""
    mantissa, exp = ("%.1e" % err).split("e")
    if mantissa.startswith("1"):
        return int(exp) - 1
    one, exp1 = ("%.0e" % err).split("e")      # 0.0097 rounds up to 0.01: two figures of that, 0.010
    return int(exp1) - (1 if one == "1" else 0)


def at_its_error(value: float, err: float) -> float:
    """A value rounded where shown() rounds it with its uncertainty: 952 ± 82 GΩ is 950 (± 80), the number a report
    prints and a notebook entry may cite."""
    return float(_round(value, _place(err)))


def _lead(x: float, figures: int = 0) -> int:
    """The decimal place of x's first significant digit; with figures, of x rounded to that many (0.99996 -> 0)."""
    if figures:
        x = float("%.*e" % (figures - 1, x))
    return int(math.floor(math.log10(abs(x)))) if x else 0


def _bare(v: float) -> str:
    if not v:
        return "0"
    lead = _lead(v, BARE)
    if lead <= -4 or lead >= 6:
        return "%.*e" % (BARE - 1, v)
    return _round(v, min(0, lead - BARE + 1))   # whole numbers stay whole: 1234.5 -> 1235, not 1230


def shown(value: Optional[float], err: Optional[float] = None, unit: str = "",
          scale: Optional[Tuple[float, str]] = None, figures: int = FIGURES) -> str:
    """A value (and its uncertainty) in unit, as a report shows it; scale (divisor, shown unit, from prefixed()) puts
    several values in one unit, as a line comparing them needs (1.01 then 1.00 pA/V, not 1.01 pA/V then 996 fA/V).
    figures: the most significant figures shown with an uncertainty (a float's 15: the uncertainty sets the digits)."""
    if value is None or not isinstance(value, (int, float)) or not math.isfinite(value):
        return "-"
    has_err = isinstance(err, (int, float)) and math.isfinite(err) and err > 0
    factor, u = scale or prefixed(max(abs(value), err) if has_err else value, unit)   # 0.4 ± 4 mV, not 400 ± 4000 µV
    v, e = value / factor, (err / factor if has_err else None)
    tail = " " + u if u else ""
    if factor == 1.0 and v and (_lead(v) <= -4 or _lead(v) >= 6):   # no prefix for this unit: a power of ten
        exp = _lead(v)
        inner = shown(v / 10 ** exp, e / 10 ** exp if e else None, "", figures=figures)
        return ("(%s)e%d" % (inner, exp) if " ± " in inner else "%se%d" % (inner, exp)) + tail
    if e is None:
        text, top = _bare(v), _bare(v)
    else:
        place = _place(e)
        if v and _lead(v, figures) - place + 1 > figures:   # an uncertainty below what a float holds is no error
            text = top = _bare(v)                           # bar: an exact line's 1e-20 ("1.00000000000000e-5")
        else:
            top = _round(v, place)
            text = "%s ± %s" % (top, _round(e, place))
    if scale is None and "e" not in top and abs(float(top)) >= 1000:   # rounded up into the next prefix: 996 fA/V
        bigger = prefixed(float(top) * factor, unit)                     # to 1000 fA/V reads 1.00 pA/V
        if bigger[0] != factor:
            return shown(value, err, unit, bigger, figures)
    return text + tail


def result(r: Dict[str, Any]) -> str:
    """A fit result (analysis.py's res(): name, value as text, num, err, unit) as a report shows it; a result kept
    only as text (runs before the numbers were kept) is read back from it."""
    if r.get("num") is not None:
        return shown(r.get("num"), r.get("err"), str(r.get("unit") or ""))
    return prose(str(r.get("value") if r.get("value") is not None else ""))


_NUMBER = r"[-+]?\d+(?:\.\d+)?"
_UNIT = r"(?: ([^\s,;:()]+))?"
_PM = re.compile(r"\((%s) ± (%s)\)e([-+]?\d+)%s|(%s) ± (%s)%s" % (_NUMBER, _NUMBER, _UNIT, _NUMBER, _NUMBER, _UNIT))
_BASE = ("V", "A", "Ω", "Hz", "T", "K", "s", "W", "F")   # the units cards.si gives prefixes, as tables show them


def _unprefixed(unit: str) -> Tuple[float, str]:
    """(1e9, "Ω") for "GΩ": the prefix a sentence's number was written with, taken off so the number is shown as a
    table shows it (R = 1000 ± 30 GΩ is 1.00 ± 0.03 TΩ); on a compound unit, its numerator's (pA/V). The prefix is
    read as every unit is (units.split), so a report and the notebook's number check read "TΩ" alike."""
    from ..units import _name, split
    top, slash, rest = unit.partition("/")
    parts = split(_name(top)) if len(top) > 1 else None
    if parts is not None and parts[0] and parts[1] in _BASE:
        return 10.0 ** parts[0], parts[1] + slash + rest
    return 1.0, unit


def prose(text: str, results: Iterable[Dict[str, Any]] = ()) -> str:
    """A sentence with its "value ± uncertainty unit" numbers rounded as reports show them; everything else in it,
    settings and counts included, stays as written. results: the analysis's results the sentence was written from;
    its noise, written to four figures ("fluctuations 3.965 nV rms"), is then shown as the results table shows it
    (3.96 nV, rounded from every digit, never from the four written); so is a number with its uncertainty that is one
    of those results as written (a slope written "(9.95 ± 0.38)e-13 A/V", 9.9501e-13 kept: 1.00 ± 0.04 pA/V as in
    the table, not 990 ± 40 fA/V rounded again from the 9.95)."""
    results = list(results)
    # each in its unit's base, as a written number is read (_unprefixed): a fit kept in µW, written in mW, never
    # matched and was rounded again from its two written digits, "± 0.005 mW" over the table's "± 0.004" (Lucas, F285)
    exact = [(float(r["num"]) * f, float(r["err"]) * f) for r, f in
             ((r, _unprefixed(str(r.get("unit") or ""))[0]) for r in results)
             if isinstance(r.get("num"), (int, float)) and isinstance(r.get("err"), (int, float)) and
             math.isfinite(r["num"]) and math.isfinite(r["err"]) and r["err"] > 0]

    def kept(value: float, err: float, number: str, scale: float) -> Tuple[float, float]:
        """The result a number written to its last digit (number, times scale) was written from, else itself."""
        step = 10.0 ** -len(number.partition(".")[2]) * scale * 0.51
        return next(((v, e) for v, e in exact if abs(v - value) <= step and abs(e - err) <= step), (value, err))

    def one(m: "re.Match[str]") -> str:   # a word after the numbers that is no unit comes back as it was
        written = m.group(4 if m.group(1) is not None else 7) or ""
        stop = "." if written.endswith(".") else ""   # a sentence's end is no part of its unit: "R = 1105 ± 235 GΩ."
        factor, unit = _unprefixed(written[:len(written) - len(stop)])   # was 1100 GΩ beside the table's 1.1 TΩ
        if m.group(1) is not None:
            scale = 10.0 ** int(m.group(3)) * factor
            return shown(*kept(float(m.group(1)) * scale, float(m.group(2)) * scale, m.group(1), scale), unit) + stop
        return shown(*kept(float(m.group(5)) * factor, float(m.group(6)) * factor, m.group(5), factor), unit) + stop
    out = _PM.sub(one, text or "")
    for r in results:
        value, unit = r.get("num"), str(r.get("unit") or "")
        if str(r.get("name") or "").startswith("noise (rms") and isinstance(value, (int, float)) and \
                math.isfinite(value) and value:
            out = out.replace(si(value, unit) + " rms", shown(value, None, unit) + " rms")
    return out
