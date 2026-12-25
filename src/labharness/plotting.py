"""Figures Kelvin draws itself: curves from runs side by side or overlaid (derived quantities in their units, log axes,
error bars, fits), maps as heat maps, and a fit with its residuals; saved as PNG, SVG and PDF.

One layout, drawn three ways: PNG through pictures.Canvas (NumPy and the DejaVu Sans glyphs Kelvin brings, as
look_at draws), SVG as text, and PDF with the standard Helvetica and Symbol (reports/pdf.py's widths). No plotting library is needed, so every Kelvin
draws the same figure. A figure's caption says its numbers in words: they, not the pixels, are the values."""
from __future__ import annotations

import base64
import math
import re
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .cards import _PREFIX_OF, SI_UNITS, thin
from .reports.chart import AXIS, FIT, GRID, GUIDE, INK, MUTED, PALETTE, scale_of, tick_labels, ticks, ticks_inside

W, H = 960, 600          # a figure's size (pixels; points in SVG; 0.6 of it in PDF points)
FONT = 14.0
MAX_DRAWN = 3000         # a curve's points drawn (each stretch's lowest and highest kept)
MAX_LEGEND = 8           # more curves than this are colored along a scale and named by their ends
PDF_SCALE = 0.6
FORMATS = ("png", "svg", "pdf")


MARKERS = {"o": "circle", "s": "square", "^": "triangle", "v": "triangle down", "d": "diamond", "x": "cross",
           "+": "plus"}


@dataclass
class Curve:
    xs: Any
    ys: Any
    label: str = ""
    color: str = ""
    style: str = "line"            # line, points, both, or fit (dashed, no markers)
    yerr: Any = None
    marker: str = ""               # a point's shape (MARKERS; "": a dot), told apart in greyscale print
    hollow: bool = False           # open markers: two curves' points that overlap stay readable (Ngozi's films)
    size: float = 0.0              # a marker's radius in the figure's units (0: the style's)
    width: float = 0.0             # its line's stroke (0: the style's)
    top: bool = False              # drawn over the other curves (a clean reference over noisy ones: Priya, F156)
    every: int = 1                 # a marker on every n-th point (its line through them all: Ngozi, Q159)
    keyed: bool = False            # a fit named as asked (fit_label): its own legend entry, never merged into "fits"


@dataclass
class Heat:
    xs: Sequence[float]            # the inner axis' values (horizontal)
    ys: Sequence[float]            # the outer axis' values (vertical, increasing upward)
    z: Any                         # rows (ys) x columns (xs), NaN where nothing was measured
    label: str = ""
    unit: str = ""
    log: bool = False
    fixed: bool = False            # the unit as asked (µV), not rescaled to another prefix


@dataclass
class Panel:
    curves: List[Curve] = field(default_factory=list)
    x_label: str = ""
    x_unit: str = ""
    y_label: str = ""
    y_unit: str = ""
    x_log: bool = False
    y_log: bool = False
    x_range: Optional[Tuple[Optional[float], Optional[float]]] = None
    y_range: Optional[Tuple[Optional[float], Optional[float]]] = None
    heat: Optional[Heat] = None
    weight: float = 1.0            # its share of the figure's height
    zero_line: bool = False        # a line at y = 0 (residuals)
    x_fixed: bool = False          # the unit as asked (mV), not rescaled to another prefix
    y_fixed: bool = False
    x_given: bool = False          # the label is the person's own: one that names its unit is kept as given, its axis
    y_given: bool = False          # drawn in that unit (axis)
    x_assumed: bool = False        # its values are in its unit only by assume_unit: its title says "assumed"
    y_assumed: bool = False


@dataclass(frozen=True)
class Style:
    """How a figure is drawn: its size, text, grid and strokes. The default is Kelvin's screen figure (960 x 600
    pixels, grey labels on a grid); a print style is laid out in points at its width in inches (single column 3.4 in,
    double 7 in), black text, no grid, strokes that stay crisp as vectors, and its PNG drawn at dpi (Ngozi: a fixed
    960 x 600 canvas with grey text and grid lines was no journal's figure, F119)."""
    name: str = "default"
    font: float = FONT        # the text's size (pixels; points in a print style)
    ink: str = MUTED          # labels, ticks and legend
    title_ink: str = INK
    frame: str = AXIS         # the axes' lines and ticks
    grid: bool = True
    line: float = 2.0         # a curve's stroke
    edge: float = 1.0         # the axes'
    dot: float = 2.6          # a point's radius
    inches: float = 0.0       # its width in inches (0: pixels, as the screen's)
    aspect: float = H / W     # height over width
    dpi: int = 0              # its PNG's pixels per inch (0: one per pixel of the layout)
    ticks_in: bool = False    # ticks inside the axes, as many journals draw them (Priya, Q101)
    y_along: bool = False     # the y axis's title turned to run along it, as print figures have it (Ngozi, F119)
    legend: str = "above"     # above the plot, inside it (its top right corner), or off


STYLES = {"default": Style(),
          "journal": Style("journal", 8.0, "000000", "000000", "000000", False, 1.0, 0.6, 1.5, 3.4, 0.75, 300,
                           y_along=True),
          "slides": Style("slides", 16.0, "000000", "000000", "000000", False, 2.5, 1.2, 3.5, 8.0, 0.5625, 200,
                          y_along=True)}
WIDTHS = {"single": 3.4, "double": 7.0}   # a journal's columns, in inches
LEGENDS = ("above", "inside", "off")


def inches(value: Any, what: str = "width") -> float:
    """A length as people give a figure's: single or double (a journal's column), or a number in in, cm or mm (8.6
    cm, 86 mm, 3.4 in; a bare number is inches). ValueError: none of them."""
    text = str(value).strip().lower()
    if text in WIDTHS:
        return WIDTHS[text]
    for unit, per in (("mm", 25.4), ("cm", 2.54), ("in", 1.0), ('"', 1.0)):
        if text.endswith(unit):
            text, k = text[:-len(unit)].strip(), per
            break
    else:
        k = 1.0
    try:
        return float(text) / k
    except ValueError:
        raise ValueError("%s is single (3.4 in), double (7 in) or a length in in, cm or mm (8.6 cm), not %s" % (
            what, value))


def style_of(name: Any = "", width: Any = "", height: Any = "", font_size: Any = None, grid: Any = None,
             ticks: Any = "", legend: Any = "") -> Style:
    """A style by its name (default, journal, slides), at a width (single, double, or a length: 8.6 cm, 86 mm, 3.4
    in; 1 to 13.33 in) and a height, its text font_size (points), its grid on or off, its ticks in or out, its legend
    above, inside or off: what a figure for a paper needs without restyling it elsewhere (Ngozi, Kenji: Y056, Y060).
    A size asked of the default (screen) figure draws a journal one. ValueError: a value none of these takes."""
    from dataclasses import replace
    key = str(name or "").strip().lower()
    if not key:
        key = "journal" if width not in (None, "") or height not in (None, "") else "default"
    if key not in STYLES:
        raise ValueError("style is %s, not %s" % (", ".join(STYLES), name))
    st = STYLES[key]
    if (width not in (None, "") or height not in (None, "")) and not st.inches:
        raise ValueError("width and height go with style journal or slides (the default is the screen's figure)")
    if width not in (None, ""):
        w = inches(width)
        if not 1.0 <= w <= 13.34:
            raise ValueError("width is 1 to 13.33 inches (2.5 to 33.9 cm), not %s" % width)
        # a double column is wide and low; a single one keeps its own shape
        st = replace(st, inches=w, aspect=0.5 if key == "journal" and w > 5 else st.aspect)
    if height not in (None, ""):
        h = inches(height, "height")
        if not 0.5 <= h <= 10.0:
            raise ValueError("height is 0.5 to 10 inches (1.3 to 25.4 cm), not %s" % height)
        st = replace(st, aspect=h / st.inches)
    if font_size not in (None, ""):
        try:
            size = float(str(font_size).lower().replace("pt", "").replace("px", "").strip())
        except ValueError:
            raise ValueError("font_size is a number (points), not %s" % font_size)
        if not 4.0 <= size <= 40.0:
            raise ValueError("font_size is 4 to 40 points, not %s" % font_size)
        st = replace(st, font=size)
    if grid not in (None, ""):
        st = replace(st, grid=bool(grid) if isinstance(grid, bool) else str(grid).strip().lower() in
                     ("true", "on", "yes", "1"))
    if ticks not in (None, ""):
        if str(ticks).strip().lower() not in ("in", "out"):
            raise ValueError("ticks are in or out, not %s" % ticks)
        st = replace(st, ticks_in=str(ticks).strip().lower() == "in")
    if legend not in (None, ""):
        where = {"none": "off", "false": "off", "no": "off", "hide": "off", "top": "above"}.get(
            str(legend).strip().lower(), str(legend).strip().lower())
        if where not in LEGENDS:
            raise ValueError("legend is above, inside or off, not %s" % legend)
        st = replace(st, legend=where)
    return st


@dataclass
class Figure:
    panels: List[Panel]
    title: str = ""
    width: float = W
    height: float = H
    notes: List[str] = field(default_factory=list)   # what the caption adds (points left out, ...)
    style: Style = Style()

    def __post_init__(self) -> None:
        if self.style.inches:   # laid out in points at its width in inches
            self.width = round(self.style.inches * 72.0, 2)
            self.height = round(self.width * self.style.aspect, 2)

# ------------------------------------------------------------------ units


def spelled(unit: str) -> str:
    """A unit as Kelvin writes it: Ohm, kOhm and uV, as files and people write them, are Ω, kΩ and µV."""
    from .units import _name
    return _name(unit) if unit else unit


def prefixed(unit: str) -> bool:
    """Whether a unit carries an SI prefix (µV, mm, kΩ; uV as people type it), not a bare one (V)."""
    return unit not in SI_UNITS and len(unit) > 1 and unit[1:] in SI_UNITS and (unit[0] in _PREFIX_OF or unit[0] == "u")

# ------------------------------------------------------------------ axes


@dataclass
class Axis:
    lo: float
    hi: float
    log: bool
    ticks: List[float]
    labels: List[str]
    title: str
    said: str = ""                 # the title as the caption says it, beside the values as they are: a log axis says
                                   # so there, not on the picture; an axis drawn ×10⁻¹² is named without it
    scale: Tuple[float, str] = (1.0, "")   # the caption's values: divided by this, in this unit (GHz, as the ticks)

    def at(self, v: Any, start: float, length: float) -> Any:
        np = _np()
        v = np.asarray(v, dtype=float)
        if self.log:
            with np.errstate(divide="ignore", invalid="ignore"):
                f = (np.log10(v) - math.log10(self.lo)) / (math.log10(self.hi) - math.log10(self.lo))
        else:
            f = (v - self.lo) / ((self.hi - self.lo) or 1.0)
        return start + f * length


def _np() -> Any:
    import numpy
    return numpy


def decade(v: float) -> str:
    """A log axis's tick: 10⁵, 10⁻³ (never 100000 or 1e+06)."""
    return "10" + str(int(round(math.log10(v)))).translate(_SUPER)


_SUPER = str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")
MINUS = "\u2212"
# Unicode's subscripts, digits and letters (Qᵢ, Tₙ), drawn lowered as their letters: the figure's font has no glyph
# for ᵢ, which every format drew as "?" under a caption that said Qᵢ (Priya, F143)
_SUBSCRIPT = dict(zip("₀₁₂₃₄₅₆₇₈₉ₐₑₒₓₕₖₗₘₙₚₛₜᵢⱼᵣᵤᵥ", "0123456789aeoxhklmnpstijruv"))
_SUPER_LETTERS = dict(zip("ⁱⁿ", "in"))
# what a label writes lowered or raised: x_{0}, x^{2}, a subscript digit or letter (₀, ᵢ), a superscript letter (ⁿ),
# μ0 as μ₀ (μ0·field, μ0H: Ngozi)
_MARKUP = re.compile(r"_\{([^{}]*)\}|\^\{([^{}]*)\}|(?<=[µμ])(0)(?!\d)|([%s]+)|([%s]+)" % (
    "".join(_SUBSCRIPT), "".join(_SUPER_LETTERS)))
SMALL = 0.7   # a lowered or raised run's size, of the text's
# brackets the figure's fonts lack, drawn as the nearest they have: ⟨n⟩ read "?n?" in the PNG and PDF (Priya, F143)
_NEAREST = {"⟨": "<", "⟩": ">", "〈": "<", "〉": ">", "ʹ": "'", "′": "'", "″": '"'}
_NEAREST_OF = str.maketrans(_NEAREST)
# a label's math as people write it for matplotlib ($Q_\mathrm{i}$, $\langle n \rangle$): its commands as the
# characters they stand for, its sub- and superscripts as markup; drawn literally, "$\langle n \rangle$" stood on a
# paper's axis (Priya, F144)
_TEX = {"langle": "⟨", "rangle": "⟩", "cdot": "·", "times": "×", "pm": "±", "circ": "°", "infty": "∞", "sqrt": "√",
        "approx": "≈", "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠", "propto": "∝", "partial": "∂",
        "nabla": "∇", "sum": "∑", "int": "∫", "mu": "µ", "AA": "Å", "degree": "°", "prime": "'", "%": "%",
        "rightarrow": "→", "to": "→", "leftarrow": "←", "uparrow": "↑", "downarrow": "↓", "hbar": "ħ",
        "odot": "⊙", "otimes": "⊗", "oplus": "⊕", "equiv": "≡", "sim": "∼", "in": "∈"}
_GREEK_NAMES = dict(zip(["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta", "iota", "kappa",
                         "lambda", "nu", "xi", "pi", "rho", "sigma", "tau", "upsilon", "phi", "chi", "psi", "omega",
                         "Gamma", "Delta", "Theta", "Lambda", "Xi", "Pi", "Sigma", "Phi", "Psi", "Omega"],
                        "αβγδεζηθικλνξπρστυφχψωΓΔΘΛΞΠΣΦΨΩ"))
_TEX.update(_GREEK_NAMES)
_TEX_SPACE = re.compile(r"\\[,;:! ]")
_TEX_FONT = re.compile(r"\\(?:mathrm|mathit|mathbf|mathsf|text|textrm|textit|operatorname|rm|it)\s*\{([^{}]*)\}")
_TEX_WORD = re.compile(r"\\([A-Za-z]+|%)")
_TEX_ONE = re.compile(r"([_^])([^{\s\\])")


def _math(text: str) -> str:
    """A label's $...$ as Kelvin draws it: \\mathrm{i} as i, \\langle as ⟨, \\alpha as α, x_i as x_{i}; a command it
    doesn't know is left as written (the caption says it: unshown)."""
    def one(m: Any) -> str:   # math ignores its spaces; \, and text's words keep theirs (\x00 until the end)
        s = _TEX_SPACE.sub("\x00", m.group(1))
        s = _TEX_FONT.sub(lambda g: g.group(1).replace(" ", "\x00"), s)
        s = _TEX_WORD.sub(lambda w: _TEX[w.group(1)] if w.group(1) in _TEX else w.group(0) + "\x00", s)
        s = _TEX_ONE.sub(r"\1{\2}", s.replace(" ", ""))
        s = re.sub(r"(?<![_^])\{([^{}]*)\}", r"\1", s)   # a group's braces, never a sub- or superscript's
        return s.replace("\x00", " ").strip()
    return re.sub(r"\$([^$]*)\$", one, str(text))


def minus(labels: Sequence[str]) -> List[str]:
    """Tick labels with a true minus, never a hyphen (Ngozi): every tick a figure draws, its axes' and its color
    scale's (an S21 map's scale read -35 beside axes of −60: 0.3.63's review)."""
    return [MINUS + x[1:] if x.startswith("-") else x for x in labels]


def markup(text: str) -> str:
    """A label as its person wrote it, with T_c, V_g, m^2 or Hz^0.5 read as T_{c}, V_{g}, m^{2} and Hz^{0.5}: one
    letter, or a number, after _ or ^ at a word's end (a column's name keeps its underscores: x_scan_1 stays, unless it
    is a label given). Its unit reads as before (units: m^{2} is m^2); a power's decimals stay raised with it
    ("Hz^{0}.5" was drawn Hz⁰.5). Math between $ signs is read as its characters and markup (_math)."""
    text = _math(str(text)) if "$" in str(text) else str(text)
    text = re.sub(r"(?<=[^\W\d_])_([A-Za-z0-9])(?![\w{])", r"_{\1}", text)
    return re.sub(r"\^(-?\d+(?:\.\d+)?|[A-Za-z])(?![\w{]|\.\d)", r"^{\1}", text)


def runs(text: str) -> List[Tuple[str, int]]:
    """A label as runs of (text, shift): 0 on the line, -1 lowered (a subscript), +1 raised. A raised run of digits
    and signs is Unicode's superscripts, which every format draws as they are (m⁻²)."""
    out: List[Tuple[str, int]] = []
    at = 0
    for m in _MARKUP.finditer(str(text)):
        if m.start() > at:
            out.append((text[at:m.start()], 0))
        sub, sup, mu, digits, letters = m.groups()
        if sup is not None and sup and all(c in "0123456789-+" for c in sup):
            out.append((sup.translate(_SUPER).replace("+", "⁺"), 0))
        elif sup is not None:
            out.append((sup, 1))
        elif letters is not None:
            out.append(("".join(_SUPER_LETTERS[c] for c in letters), 1))
        else:
            out.append((sub if sub is not None else mu if mu is not None else
                        "".join(_SUBSCRIPT[c] for c in digits), -1))
        at = m.end()
    if at < len(str(text)):
        out.append((text[at:], 0))
    merged: List[Tuple[str, int]] = []
    for t, s in out:
        if merged and merged[-1][1] == s:
            merged[-1] = (merged[-1][0] + t, s)
        elif t:
            merged.append((t, s))
    return merged or [("", 0)]


def plain(text: str) -> str:
    """A label as words say it (a caption, a file's title): its markup as it reads, μ₀ as μ0, x_{0} as x_0."""
    return _plain_runs(runs(text))


def _plain_runs(parts: List[Tuple[str, int]]) -> str:
    out = ""
    for t, s in parts:
        if s == 0:
            out += t
        elif s < 0 and t == "0" and out[-1:] in ("µ", "μ"):
            out += "0"
        else:
            out += ("_" if s < 0 else "^") + (t if len(t) == 1 else "{%s}" % t)
    return out


def _put(ops: List[Tuple[Any, ...]], x: float, y: float, text: str, size: float, color: str, align: str = "left",
         bold: bool = False, up: bool = False) -> None:
    """Text into the layout, its lowered and raised runs each a text of its own (runs); up: turned to read upward
    from (x, y), its baseline along the line x (a y axis's title along it)."""
    parts = [(t.translate(_NEAREST_OF), s) for t, s in runs(text)]
    if len(parts) == 1 and parts[0][1] == 0:
        ops.append(("text", x, y, parts[0][0], size, color, align, bold) + ((True,) if up else ()))
        return
    widths = [_measure(t, size * (SMALL if s else 1.0)) for t, s in parts]
    pen = -sum(widths) * {"center": 0.5, "right": 1.0}.get(align, 0.0)
    for (t, s), w in zip(parts, widths):
        lift = size * 0.22 if s < 0 else -size * 0.38 if s > 0 else 0.0
        if up:   # along the line x, upward: the pen moves up, a lowered run toward the axis (right)
            ops.append(("text", x + lift, y - pen, t, size * (SMALL if s else 1.0), color, "left", bold, True))
        else:
            ops.append(("text", x + pen, y + lift, t, size * (SMALL if s else 1.0), color, "left", bold))
        pen += w


def _titled(label: str, unit: str, kept: bool = False) -> str:
    """An axis's title: its label with its unit, unless it is a label given that names its unit already ("Pump-probe
    delay (ps)" was drawn "(ps) (ps)": Kenji, Ngozi, Tomás)."""
    return label if not unit or kept else "%s (%s)" % (label, unit)


def _assumed(title: str) -> str:
    """An axis title whose unit was taken by assume_unit, saying so: "ΔX (µV)" is "ΔX (µV, assumed)"."""
    if title.endswith((")", "]")):
        return title[:-1] + ", assumed" + title[-1]
    return title + " (assumed)" if title else title


def axis(values: Sequence[float], unit: str, label: str, log: bool,
         limits: Optional[Tuple[Optional[float], Optional[float]]] = None, pad: bool = False, n: int = 5,
         fixed: bool = False, given: bool = False, assumed: bool = False) -> Axis:
    """An axis (_axis), its title saying its unit is assumed where assume_unit took the values in it."""
    a = _axis(values, unit, label, log, limits, pad, n, fixed, given)
    if assumed:
        a.title = _assumed(a.title)
        a.said = _assumed(a.said) if a.said else a.said
    return a


def log_spaced(values: Any) -> bool:
    """Whether a sweep's values are log-spaced over two decades or more (10 Hz to 1 MHz in 26 steps): drawn on a log
    axis unless asked otherwise (Jordan)."""
    np = _np()
    v = np.unique(np.asarray(values, dtype=float).ravel())
    v = v[np.isfinite(v)]
    if v.size < 5 or v[0] <= 0 or v[-1] / v[0] < 100:
        return False
    steps = np.diff(np.log10(v))
    return bool(np.std(steps) < 0.25 * np.mean(steps))


def decades(values: Any) -> float:
    """How many decades the size of nonzero values spans (its 2nd to 98th percentile): a current through zero over
    eight of them is drawn as log |I| (Ravi)."""
    np = _np()
    v = np.abs(np.asarray(values, dtype=float).ravel())
    v = v[np.isfinite(v) & (v > 0)]
    if v.size < 5:
        return 0.0
    lo, hi = np.percentile(v, [2, 98])
    return float(np.log10(hi / lo)) if lo > 0 else 0.0


def _axis(values: Sequence[float], unit: str, label: str, log: bool,
          limits: Optional[Tuple[Optional[float], Optional[float]]] = None, pad: bool = False, n: int = 5,
          fixed: bool = False, given: bool = False) -> Axis:
    """An axis over these values: round ticks, one SI prefix for all of them (µV, not a mix), or decades. A label
    given (not a column's name) that names its unit ("Delay (ps)", "Signal (uV rms)", units.label_unit) is kept as
    given, its axis drawn in that unit (the values converted; as they are where they have no unit of their own, or the
    label's is a.u.). Any other gets the values' unit after it, whatever brackets it ends in ("X (lock-in) (µV)"):
    never raw volts under a title that says no unit (0.3.61's review)."""
    from .units import UnitError, arbitrary, factor as unit_factor, label_unit
    np = _np()
    own = label_unit(label, unit or "") if given else None   # the unit the label names for these values
    told = (1.0, "")   # values with no unit of their own, or in a.u.: as they are, under the label's word
    if own and unit and not arbitrary(own):
        try:
            told = (1.0 / unit_factor(unit, own), own)   # values in unit, ticks in the label's: its divisor
        except UnitError:   # a scale with another zero (°C under K) is converted by its tool, never by a divisor
            own = None
    kept = own is not None
    unit = unit or ""
    v = np.asarray([x for x in values if x is not None], dtype=float)
    v = v[np.isfinite(v) & ((v > 0) if log else True)]
    lo = float(v.min()) if v.size else (1.0 if log else 0.0)
    hi = float(v.max()) if v.size else (10.0 if log else 1.0)
    if limits:
        lo = float(limits[0]) if limits[0] is not None else lo
        hi = float(limits[1]) if limits[1] is not None else hi
    if log:
        lo, hi = max(lo, 1e-300), max(hi, 1e-300)
        if hi <= lo:
            lo, hi = lo / 10, hi * 10
        k0, k1 = math.floor(math.log10(lo) + 1e-9), math.ceil(math.log10(hi) - 1e-9)
        if k1 - k0 < 1:
            k0, k1 = k0, k0 + 1
        step = max(1, int(math.ceil((k1 - k0) / 8)))
        decades = [10.0 ** k for k in range(int(k0), int(k1) + 1, step)]
        if not limits:
            lo, hi = 10.0 ** k0, 10.0 ** k1
        shown = [d for d in decades if lo * 0.999 <= d <= hi * 1.001]
        unit = spelled(unit)   # kOhm, as a file writes it, is kΩ on the figure (Ngozi)
        div = told[0] if kept else 1.0   # a label's prefix moves the decades' names: 10⁻⁶ V is 10⁰ µV
        if k1 - k0 <= 2:   # a short log axis says its 2s and 5s too, labelled: two decades read as two ticks (Q045)
            shown = sorted(set(shown) | {m * 10.0 ** k for k in range(int(k0), int(k1) + 1) for m in (2.0, 5.0)
                                         if lo * 0.999 <= m * 10.0 ** k <= hi * 1.001})
            labels = [decade(d / div) if abs(math.log10(d) - round(math.log10(d))) < 1e-9 else
                      "%d×%s" % (round(d / 10.0 ** math.floor(math.log10(d) + 1e-9)),
                                 decade(10.0 ** math.floor(math.log10(d / div) + 1e-9))) for d in shown]
            return Axis(lo, hi, True, shown, labels, _titled(label, unit, kept),
                        "%s (%s, log)" % (label, unit) if unit and not kept else "%s (log)" % label,
                        told if kept else (1.0, unit))
        return Axis(lo, hi, True, shown, [decade(d / div) for d in shown], _titled(label, unit, kept),
                    "%s (%s, log)" % (label, unit) if unit and not kept else "%s (log)" % label,
                    told if kept else (1.0, unit))
    if hi == lo:
        d = abs(lo) * 0.05 or 1.0
        lo, hi = lo - d, hi + d
    if pad:   # room around the points (y), none on x
        d = (hi - lo) * 0.04
        lo, hi = lo - d, hi + d
    t = ticks(lo, hi, n)
    if not limits and not pad:
        t = [x for x in t if lo - 1e-9 * abs(hi - lo) <= x <= hi + 1e-9 * abs(hi - lo)] or t
    elif not limits:   # out to a round tick where that costs little room: data from -0.66 ran to -5 (Kenji)
        span = hi - lo
        lo, hi = (t[0] if lo - t[0] <= 0.1 * span else lo), (t[-1] if t[-1] - hi <= 0.1 * span else hi)
        t = [x for x in t if lo - 1e-9 * span <= x <= hi + 1e-9 * span] or t
    else:
        t = [x for x in t if lo - 1e-9 * abs(hi - lo) <= x <= hi + 1e-9 * abs(hi - lo)] or [lo, hi]
    if len(t) < 2:   # never one tick: a fit's small residuals read "0" alone, in the base unit (Kenji, Mei, F183)
        span = abs(hi - lo)
        for more in (n + 2, n + 4, 2 * n + 6):
            inside = [x for x in ticks(lo, hi, more) if lo - 1e-9 * span <= x <= hi + 1e-9 * span]
            if len(inside) >= 2:
                t = inside
                break
        else:
            t = ticks(lo, hi, n)
            if not limits:
                lo, hi = min(lo, t[0]), max(hi, t[-1])
    factor, shown = told if kept else (1.0, unit) if fixed else scale_of(t or [lo, hi], unit)
    labels = minus(tick_labels(t, factor) if len(t) > 1 else ["%g" % (x / factor) for x in t])
    unit, shown = spelled(unit), spelled(shown)   # kOhm, as a file writes it, is kΩ on the figure (Ngozi)
    said = _titled(label, unit, kept) if shown.startswith("×10") else ""   # its ticks' power of ten
    return Axis(lo, hi, False, t, labels, _titled(label, shown, kept), said,
                (1.0, unit) if shown.startswith("×10") else (factor, shown))

# ------------------------------------------------------------------ the layout: a list of drawing operations


def _measure(text: str, size: float) -> float:
    """Text's width, the wider of DejaVu Sans (PNG) and Helvetica (SVG, PDF), so it fits in all three."""
    from .pictures import measure as dejavu
    from .reports.pdf import measure as helvetica
    return max(dejavu(text, size), helvetica(text, size))


def _hex(rgb: Sequence[int]) -> str:
    return "%02x%02x%02x" % tuple(int(c) for c in rgb[:3])


def colors_for(n: int) -> List[str]:
    """n curves' colors: the palette, or a dark-to-light scale for more than it holds."""
    if n <= len(PALETTE):
        return PALETTE[:n]
    from .pictures import colormap
    np = _np()
    return [_hex(c) for c in colormap(np.linspace(0, 0.92, n))]


def _segments(np: Any, xs: Any, ys: Any, ax: Axis, ay: Axis, box: Tuple[float, float, float, float],
              line: bool) -> List[List[Tuple[float, float]]]:
    """A curve's points in the box, split where a point is missing, outside the axes, or where x jumps back (the
    next sweep of a repeat, which would otherwise draw a flyback stroke)."""
    left, top, pw, ph = box
    x = np.asarray(xs, dtype=float)
    y = np.asarray(ys, dtype=float)
    ok = np.isfinite(x) & np.isfinite(y)
    if ax.log:
        ok &= x > 0
    if ay.log:
        ok &= y > 0
    xs_, ys_ = (ax.hi - ax.lo) * 1e-9, (ay.hi - ay.lo) * 1e-9
    with np.errstate(invalid="ignore"):
        ok &= (x >= ax.lo - xs_) & (x <= ax.hi + xs_) & (y >= ay.lo - ys_) & (y <= ay.hi + ys_)
    if x.size > MAX_DRAWN:
        keep = np.zeros(x.size, dtype=bool)
        keep[thin([float(v) if o else None for v, o in zip(y, ok)], MAX_DRAWN)] = True
        x, y, ok = x[keep], y[keep], ok[keep]
    px = ax.at(x, left, pw)
    py = ay.at(y, top + ph, -ph)
    breaks = np.zeros(x.size, dtype=bool)
    if line and x.size > 2:
        dx = np.diff(x)
        moving = dx[np.isfinite(dx) & (dx != 0)]
        if moving.size:
            typical, direction = float(np.median(np.abs(moving))), float(np.sign(np.median(moving)))
            with np.errstate(invalid="ignore"):
                breaks[1:] = (np.sign(dx) == -direction) & (np.abs(dx) > 3 * typical)
    out: List[List[Tuple[float, float]]] = []
    cur: List[Tuple[float, float]] = []
    for i in range(x.size):
        if not ok[i] or breaks[i]:
            if len(cur):
                out.append(cur)
            cur = []
            if not ok[i]:
                continue
        cur.append((round(float(px[i]), 2), round(float(py[i]), 2)))
    if cur:
        out.append(cur)
    return out


def layout(fig: Figure) -> Tuple[List[Tuple[Any, ...]], List[str]]:
    """The figure as drawing operations in a width x height frame (y downward; points in a print style), and the
    caption's lines. Every length is the screen figure's, scaled with its style's text."""
    np = _np()
    st = fig.style
    ops: List[Tuple[Any, ...]] = [("rect", 0, 0, fig.width, fig.height, "ffffff")]
    caption: List[str] = []
    f = st.font
    m = f / FONT
    top = 10.0 * m
    if fig.title:   # wrapped at its words to the figure's width, never cut at its edge (Adeyemi, Lucas: F094, F284)
        rows = _title_rows(fig.title, (fig.width - 24 * m) * 0.9, f * 1.15)   # (bold runs a tenth wider)
        for k, row in enumerate(rows):
            _put(ops, 12 * m, top + f * 1.2 + k * f * 1.35, row, f * 1.15, st.title_ink, "left", True)
        top += f * 2.0 + (len(rows) - 1) * f * 1.35
    total = sum(p.weight for p in fig.panels) or 1.0
    avail = fig.height - top - 8 * m
    heights = [avail * p.weight / total for p in fig.panels]
    # panels stacked over one x axis start their plots where the widest y labels of them all end: each by its own
    # labels put a fit's residuals 22 px right of their points (Ngozi)
    gutter = max(max([_measure(t, f) for t in _axes(np, p, h, st)[1].labels] + [f]) for p, h in zip(fig.panels,
                                                                                                    heights))
    if st.y_along:   # the y axis's title turned along it, left of its labels
        gutter += f * 1.6
    y0 = top
    for n, (panel, h) in enumerate(zip(fig.panels, heights)):
        caption += _panel(np, ops, panel, 12.0 * m, y0, fig.width - 24.0 * m, h, n == len(fig.panels) - 1, gutter,
                          st)
        y0 += h
    lost = unshown(ops)
    if lost:   # said, never a "?" left for the eye to find under a caption that names the glyph (Priya, F143)
        caption.append("the figure's font has no %s: drawn as ?" % " ".join(lost))
    commands = sorted(set(re.findall(r"\\[A-Za-z]+", " ".join(str(op[3]) for op in ops if op[0] == "text"))))
    if commands:   # math Kelvin doesn't read (_math) stays as written, and is said (F144)
        caption.append("%s is no math Kelvin draws: written as it is" % ", ".join(commands))
    return ops, caption + fig.notes


def unshown(ops: Sequence[Tuple[Any, ...]]) -> str:
    """The characters of a figure's text its font has no glyph for (drawn as "?" in the PNG)."""
    from .pictures import _char, _face
    face = _face(False)
    return "".join(dict.fromkeys(ch for op in ops if op[0] == "text" for ch in str(op[3])
                                 if ch != "?" and _char(ch, face) == "?"))


def _axes(np: Any, p: Panel, h: float, st: Style = Style()) -> Tuple[Axis, Axis]:
    """A panel's x and y axes over its curves (error bars and a heat map's cells too), for a panel h high."""
    f = st.font
    xs_all = [v for c in p.curves for v in np.asarray(c.xs, dtype=float).ravel().tolist()]
    ys_all = []
    lo_x, hi_x = (list(p.x_range or []) + [None, None])[:2]
    for c in p.curves:
        ys = np.asarray(c.ys, dtype=float).ravel()
        inside = np.ones(ys.size, dtype=bool)
        if (lo_x is not None or hi_x is not None) and not p.y_range:
            # y over the points in the x window asked for: the 300 K data once set a 0.7 to 6 axis under a caption
            # of 0.885 to 1.31 (Ngozi, F058)
            xv = np.asarray(c.xs, dtype=float).ravel()
            if xv.size == ys.size:
                with np.errstate(invalid="ignore"):
                    inside = ((xv >= float(lo_x)) if lo_x is not None else inside) & \
                             ((xv <= float(hi_x)) if hi_x is not None else inside)
        if c.yerr is not None:
            e = np.asarray(c.yerr, dtype=float).ravel()
            if e.size == ys.size:
                # a log axis over the points and their upper ends: one lower end just above zero stretched it to
                # 10⁻⁶ (Kenji, F158); its bars are cut at its bottom
                ys_all += ([] if p.y_log else (ys - e)[inside].tolist()) + (ys + e)[inside].tolist()
        ys_all += ys[inside].tolist()
    heat = p.heat
    if heat is not None:
        hx, hy = np.asarray(heat.xs, dtype=float), np.asarray(heat.ys, dtype=float)
        dx = float(np.median(np.abs(np.diff(hx)))) / 2 if hx.size > 1 else 0.5
        dy = float(np.median(np.abs(np.diff(hy)))) / 2 if hy.size > 1 else 0.5
        xs_all += [float(hx.min()) - dx, float(hx.max()) + dx]
        ys_all += [float(hy.min()) - dy, float(hy.max()) + dy]
    ax = axis(xs_all, p.x_unit, p.x_label, p.x_log, p.x_range, fixed=p.x_fixed, given=p.x_given,
              assumed=p.x_assumed)
    ay = axis(ys_all, p.y_unit, p.y_label, p.y_log, p.y_range, pad=heat is None,
              n=max(2, min(5, int(h / (f * 4.5)))), fixed=p.y_fixed, given=p.y_given, assumed=p.y_assumed)
    return ax, ay


def _panel(np: Any, ops: List[Tuple[Any, ...]], p: Panel, x0: float, y0: float, w: float, h: float,
           last: bool, gutter: float = 0.0, st: Style = Style()) -> List[str]:
    """One panel drawn in its box; gutter: the room for y labels its plot leaves at least (the figure's widest)."""
    f = st.font
    ink, frame = st.ink, st.frame
    heat = p.heat
    ax, ay = _axes(np, p, h, st)
    # the legend above the plot, then the y axis' title, the plot, the x axis under it
    legend: List[Tuple[str, str, str]] = []
    named = [c for c in p.curves if c.label and c.style != "fit"]
    fits = [c for c in p.curves if c.label and c.style == "fit"]
    # fits over several curves in the fit's dark color, which none of the curves has (a kept fit in its curve's colour
    # vanished into that curve's points: Kenji, round 3): one dashed "fit(s)" says them all, as the reports' legends do
    # (a kept fit's name beside each curve ran the legend to two rows: Ngozi); the caption names each. A fit told apart
    # by its colour (fit_color) or named as asked (fit_label) has its own entry: all merged into one grey "fits", a
    # paper's legend couldn't say which fit was which (Ngozi, F220, Q159)
    merged = [f for f in fits if f.color == FIT and not f.keyed]
    own = len(named) > 1 and bool(merged)
    if len(named) > MAX_LEGEND:
        legend = [(named[0].label, named[0].color, "line", None), ("…", ink, "none", None),
                  (named[-1].label, named[-1].color, "line", None)]
    else:
        legend = [(c.label, c.color, c.style, c) for c in p.curves
                  if c.label and not (own and any(c is f for f in merged))]
    if own:
        legend.append(("fits" if len(merged) > 1 else "fit", FIT, "fit", None))
    m = f / FONT   # the screen figure's lengths, in this style's
    y = y0 + 4 * m

    def key_sample(x: float, yy: float, color: str, style: str, c: Optional[Curve]) -> None:
        """A legend entry's sample, drawn as its curve is: a line, its marker, or both."""
        if style in ("line", "both", "fit"):
            ops.append(("line", [(x, yy), (x + f * 1.8, yy)], color or INK, (c.width if c and c.width else st.line),
                        style == "fit"))
        if style in ("points", "both"):
            _marks(ops, [(x + f * 0.9, yy)], color or INK, c, st.dot, st)
    if legend and st.legend == "above":   # every curve that has a name (one alone, unnamed, is the axis's)
        x = x0
        for name, color, style, c in legend:
            lines_ = _wrapped(name, w - f * 2.4, f * 0.9)   # a long one (a fit's values) on rows of its own
            need = f * 2.4 + max(_measure(plain(t), f * 0.9) for t in lines_) + f * 1.2
            if x + need > x0 + w and x > x0:
                x, y = x0, y + f * 1.4
            key_sample(x, y + f * 0.55, color, style, c)
            for k, t in enumerate(lines_):
                if k:
                    y += f * 1.2
                _put(ops, x + f * 2.3, y + f * 0.95, t, f * 0.9, ink, "left")
            x = x0 if len(lines_) > 1 else x + need
            if len(lines_) > 1:
                y += f * 1.4
        y += f * 1.6 if x > x0 else f * 0.2
    if not st.y_along:
        _put(ops, x0, y + f * 0.95, ay.title, f, ink, "left")
        y += f * 2.0
    else:
        y += f * 0.6
    left = x0 + max([_measure(t, f) for t in ay.labels] + [f, gutter]) + f * 0.8
    right = x0 + w - f * 1.2
    if heat is not None:   # room for the color scale and its labels
        right -= f * 3.2 + max(_measure(t, f * 0.85) for t in [_heat_labels(np, heat)[2]] +
                               [label for _, label in _heat_ticks(np, heat)])
    bottom = y0 + h - (f * 3.6 if last else f * 2.2)
    box = (left, y, right - left, max(10.0 * m, bottom - y))
    bl, bt, bw, bh = box
    tick = f * 0.4
    inward = -1.0 if st.ticks_in else 1.0   # ticks into the plot, as journals draw them (Q101)
    for v, lab in zip(ay.ticks, ay.labels):
        py = float(ay.at(v, bt + bh, -bh))
        if st.grid:
            ops.append(("line", [(bl, py), (bl + bw, py)], GRID, st.edge, False))
        else:   # no grid: a tick on the axis, as print figures have
            ops.append(("line", [(bl - tick * inward, py), (bl, py)], frame, st.edge, False))
            if st.ticks_in:
                ops.append(("line", [(bl + bw, py), (bl + bw - tick, py)], frame, st.edge, False))
        ops.append(("text", bl - f * 0.5 - (0 if st.grid or st.ticks_in else tick), py + f * 0.4, lab, f, ink,
                    "right", False))
    if st.y_along:   # along the axis, centred on it, left of its labels
        _put(ops, x0 + f * 0.95, bt + bh / 2, ay.title, f, ink, "center", up=True)
    for v, lab in zip(ax.ticks, ax.labels):
        px = float(ax.at(v, bl, bw))
        if st.grid:
            ops.append(("line", [(px, bt), (px, bt + bh)], GRID, st.edge, False))
        ops.append(("line", [(px, bt + bh), (px, bt + bh + tick * inward)], frame, st.edge, False))
        if st.ticks_in and not st.grid:
            ops.append(("line", [(px, bt), (px, bt + tick)], frame, st.edge, False))
        ops.append(("text", px, bt + bh + f * 1.6, lab, f, ink, "center", False))
    if last:   # panels above share the x axis' title
        _put(ops, bl + bw / 2, bt + bh + f * 3.0, ax.title, f, ink, "center")
    lines: List[str] = []
    if heat is not None:
        lines.append(_heat(np, ops, heat, ax, ay, box, st))
    if p.zero_line and ay.lo < 0 < ay.hi:
        py = float(ay.at(0.0, bt + bh, -bh))
        ops.append(("line", [(bl, py), (bl + bw, py)], frame, st.edge * 1.2, True))
    ops.append(("line", [(bl, bt + bh), (bl + bw, bt + bh)], frame, st.edge, False))
    ops.append(("line", [(bl, bt), (bl, bt + bh)], frame, st.edge, False))
    if st.ticks_in and not st.grid:   # a closed box, as an inward-ticked figure has
        ops.append(("line", [(bl, bt), (bl + bw, bt)], frame, st.edge, False))
        ops.append(("line", [(bl + bw, bt), (bl + bw, bt + bh)], frame, st.edge, False))
    # the data first, every fit after them, dark and dashed: a fit is never under a later curve's points (Kenji's
    # mean, F108; Ngozi's films, F124, F202), and its dashes' gaps leave the points under it to be seen (Mei, F286)
    # a curve asked on top (on_top) after the other curves' points, before the fits
    for c in [c for c in p.curves if c.style != "fit" and not c.top] + \
            [c for c in p.curves if c.style != "fit" and c.top] + [c for c in p.curves if c.style == "fit"]:
        color = c.color or INK
        line = c.style in ("line", "both", "fit")
        segs = _segments(np, c.xs, c.ys, ax, ay, box, line)
        stroke = c.width or st.line
        if line:
            for seg in segs:
                ops.append(("line", seg, color, stroke, c.style == "fit"))
        pts = [pt for seg in segs for pt in seg]
        if c.style in ("points", "both") or (c.style == "line" and len(pts) <= 40):
            pts = pts[::max(1, int(c.every))]   # every n-th, as asked (marker_every)
            _marks(ops, pts, color, c, st.dot if c.style != "points" or len(pts) < 400 else st.dot * 1.6 / 2.6, st)
        if c.yerr is not None:
            x = np.asarray(c.xs, dtype=float)
            yv = np.asarray(c.ys, dtype=float)
            e = np.asarray(c.yerr, dtype=float)
            ok = np.isfinite(x) & np.isfinite(yv) & np.isfinite(e)
            # a point's bar only where the point is in the axes (its x inside them, on a log axis above zero), cut at
            # their edges, its cap only where its end is inside: bars of points left of x_range stood beside the y
            # axis, and a log axis's lower ends below zero ran off it (Kenji, F158)
            span_x = (ax.hi - ax.lo) * 1e-9
            with np.errstate(invalid="ignore"):
                ok &= (x >= ax.lo - span_x) & (x <= ax.hi + span_x)
                if ax.log:
                    ok &= x > 0
                if ay.log:
                    ok &= yv > 0
            if ok.sum() <= 400:
                cap = 3 * m
                y_top, y_bottom = bt, bt + bh
                for xi, yi, ei in zip(x[ok], yv[ok], e[ok]):
                    px = float(ax.at(xi, bl, bw))
                    low = yi - ei
                    lo = y_bottom if ay.log and low <= 0 else float(ay.at(low, bt + bh, -bh))
                    hi = float(ay.at(yi + ei, bt + bh, -bh))
                    if not (math.isfinite(lo) and math.isfinite(hi)):
                        continue
                    a, b = min(max(lo, y_top), y_bottom), min(max(hi, y_top), y_bottom)
                    if a == b:
                        continue
                    ops.append(("line", [(px, a), (px, b)], color, st.line * 0.6, False))
                    for end, at in ((lo, a), (hi, b)):
                        if end == at and not (ay.log and end == y_bottom and low <= 0):
                            ops.append(("line", [(px - cap, at), (px + cap, at)], color, st.line * 0.6, False))
    if legend and st.legend == "inside":   # in the plot's corner with fewest points, on white, each entry a row
        rows = [(plain(name), color, style, c) for name, color, style, c in legend]
        width = f * 2.6 + max(_measure(name, f * 0.9) for name, _, _, _ in rows) + f * 0.6
        tall = f * 1.3 * len(rows) + f * 0.4
        lx, ly, hidden = _legend_corner(np, p.curves, ax, ay, (bl, bt, bw, bh), width, tall, f * 0.4)
        if hidden:   # said, never left for the eye to miss (Priya)
            lines.append("the legend sits over %d point%s in every corner (legend: above keeps it off them)" % (
                hidden, "" if hidden == 1 else "s"))
        ops.append(("rect", lx, ly, width, tall, "ffffff"))
        for k, ((_, color, style, c), (name, _, _, _)) in enumerate(zip(rows, legend)):
            yy = ly + f * 0.2 + f * 1.3 * k
            key_sample(lx + f * 0.3, yy + f * 0.6, color, style, c)
            _put(ops, lx + f * 2.5, yy + f * 0.95, name, f * 0.9, ink, "left")
    lines.insert(0, _panel_caption(np, p, ax, ay))
    return lines


def _legend_corner(np: Any, curves: Sequence[Curve], ax: Axis, ay: Axis, box: Tuple[float, float, float, float],
                   width: float, tall: float, pad: float) -> Tuple[float, float, int]:
    """Where a legend inside the plot goes: the corner (top right, top left, bottom right, bottom left) over the fewest
    of its curves' points, so it never hides data where a corner is free (a legend at the top right hid Priya's
    points there). (left, top, the points it still covers)."""
    bl, bt, bw, bh = box
    corners = [(bl + bw - width - pad, bt + pad), (bl + pad, bt + pad), (bl + bw - width - pad, bt + bh - tall - pad),
               (bl + pad, bt + bh - tall - pad)]
    pts = []
    for c in curves:
        with np.errstate(invalid="ignore", divide="ignore"):
            px = np.asarray(ax.at(np.asarray(c.xs, dtype=float).ravel(), bl, bw), dtype=float)
            py = np.asarray(ay.at(np.asarray(c.ys, dtype=float).ravel(), bt + bh, -bh), dtype=float)
        if px.shape == py.shape:
            pts.append((px, py))
    best = None
    for lx, ly in corners:
        n = 0
        for px, py in pts:
            with np.errstate(invalid="ignore"):
                n += int(np.sum((px >= lx - pad) & (px <= lx + width + pad) & (py >= ly - pad) &
                                (py <= ly + tall + pad)))
        if best is None or n < best[2]:
            best = (lx, ly, n)
        if n == 0:
            break
    return best if best is not None else (corners[0][0], corners[0][1], 0)


def _title_rows(text: str, width: float, size: float) -> List[str]:
    """A figure's title as rows that fit width, broken between its words (a word wider than the row on its own)."""
    if _measure(plain(text), size) <= width:
        return [text]
    rows, row = [], ""
    for word in str(text).split(" "):
        trial = (row + " " + word) if row else word
        if row and _measure(plain(trial), size) > width:
            rows.append(row)
            row = word
        else:
            row = trial
    return rows + [row] if row else rows


def _wrapped(text: str, width: float, size: float) -> List[str]:
    """A legend entry as rows that fit width, broken after its commas and colons (a fit with its values)."""
    if _measure(plain(text), size) <= width:
        return [text]
    rows, row = [], ""
    for piece in re.split(r"(?<=[,:]) ", text):
        trial = (row + " " + piece) if row else piece
        if row and _measure(plain(trial), size) > width:
            rows.append(row)
            row = piece
        else:
            row = trial
    return rows + [row] if row else rows


def _marks(ops: List[Tuple[Any, ...]], pts: List[Tuple[float, float]], color: str, c: Optional[Curve], dot: float,
           st: Style) -> None:
    """A curve's points: dots, or its marker (MARKERS), filled or open, at its size."""
    if not pts:
        return
    shape = (c.marker if c else "") or ""
    r = (c.size if c and c.size else dot)
    if not shape and not (c and c.hollow):
        ops.append(("dots", pts, color, r))
        return
    ops.append(("marks", pts, color, r, shape or "o", bool(c and c.hollow), max(st.edge, r * 0.35)))


def _heat_range(np: Any, heat: Heat) -> Tuple[Any, float, float]:
    """The values as colored (log10 of them on a log scale) and their range."""
    z = np.asarray(heat.z, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        shown = np.where(z > 0, np.log10(np.where(z > 0, z, 1.0)), np.nan) if heat.log else z
    finite = shown[np.isfinite(shown)]
    lo, hi = (float(finite.min()), float(finite.max())) if finite.size else (0.0, 1.0)
    return shown, lo, hi


def _heat_labels(np: Any, heat: Heat) -> Tuple[str, str, str]:
    """The color scale's top and bottom labels, and its unit."""
    _, lo, hi = _heat_range(np, heat)
    if heat.log:
        return "%.3g" % 10 ** hi, "%.3g" % 10 ** lo, spelled(heat.unit)
    factor, unit = (1.0, heat.unit) if heat.fixed else scale_of([lo, hi], heat.unit)
    return "%.4g" % (hi / factor), "%.4g" % (lo / factor), spelled(unit)


def _heat_ticks(np: Any, heat: Heat) -> List[Tuple[float, str]]:
    """The color scale's ticks, three to five: (where, from 0 at its bottom to 1 at its top; label, in _heat_labels'
    unit; decades on a log scale), each with a true minus (minus)."""
    marks = _heat_marks(np, heat)
    return list(zip([at for at, _ in marks], minus([label for _, label in marks])))


def _heat_marks(np: Any, heat: Heat) -> List[Tuple[float, str]]:
    _, lo, hi = _heat_range(np, heat)
    span = hi - lo
    if span <= 0:
        return [(0.5, _heat_labels(np, heat)[0])]
    if heat.log:   # its decades, or its ends when it spans less than two
        marks = list(range(math.ceil(lo - 1e-9), math.floor(hi + 1e-9) + 1))
        if len(marks) < 2:
            return [(0.0, "%.3g" % 10 ** lo), (1.0, "%.3g" % 10 ** hi)]
        return [((k - lo) / span, decade(10.0 ** k)) for k in marks[::max(1, math.ceil(len(marks) / 5))]]
    factor = 1.0 if heat.fixed else scale_of([lo, hi], heat.unit)[0]
    t = ticks_inside(lo, hi)
    if len(t) < 2:
        return [(0.0, "%.4g" % (lo / factor)), (1.0, "%.4g" % (hi / factor))]
    return list(zip([(v - lo) / span for v in t], tick_labels(t, factor)))


def _heat(np: Any, ops: List[Tuple[Any, ...]], heat: Heat, ax: Axis, ay: Axis, box: Tuple[float, ...],
          st: Style = Style()) -> str:
    from .pictures import colormap
    bl, bt, bw, bh = box
    z = np.asarray(heat.z, dtype=float)
    shown, lo, hi = _heat_range(np, heat)
    rgb = colormap((shown - lo) / ((hi - lo) or 1.0))[::-1]   # the outer axis grows upward
    hx, hy = np.asarray(heat.xs, dtype=float), np.asarray(heat.ys, dtype=float)
    dx = float(np.median(np.abs(np.diff(hx)))) / 2 if hx.size > 1 else 0.5
    dy = float(np.median(np.abs(np.diff(hy)))) / 2 if hy.size > 1 else 0.5
    x0, x1 = float(ax.at(float(hx.min()) - dx, bl, bw)), float(ax.at(float(hx.max()) + dx, bl, bw))
    y0, y1 = float(ay.at(float(hy.max()) + dy, bt + bh, -bh)), float(ay.at(float(hy.min()) - dy, bt + bh, -bh))
    ops.append(("image", x0, y0, x1 - x0, y1 - y0, rgb))
    f = st.font
    cx = bl + bw + f * 1.2
    ops.append(("image", cx, bt, f * 1.3, bh, colormap(np.linspace(1, 0, 256))[:, None, :].repeat(4, axis=1)))
    top_label, bottom_label, unit = _heat_labels(np, heat)
    if unit:
        ops.append(("text", cx, bt - f * 0.4, unit + (" (log)" if heat.log else ""), f * 0.85, st.ink, "left", False))
    for at, label in _heat_ticks(np, heat):   # ticks along the scale, not only its ends
        py = bt + bh * (1 - at)
        ops.append(("line", [(cx + f * 1.3, py), (cx + f * 1.6, py)], st.frame, st.edge, False))
        ops.append(("text", cx + f * 1.8, py + f * 0.3, label, f * 0.85, st.ink, "left", False))
    missing = int(z.size - np.isfinite(z).sum())
    at = np.unravel_index(int(np.nanargmax(z)), z.shape) if np.isfinite(z).any() else None
    text = "Heat map: %s%s as color%s (dark purple %s to yellow %s), %d x %d points" % (   # in its labels' unit
        heat.label, " (%s)" % unit if unit else "", ", log scale" if heat.log else "",
        bottom_label, top_label, hx.size, hy.size)
    if at is not None:
        text += "; largest at %s = %.6g, %s = %.6g" % (ax.said or ax.title, hx[at[1]] / ax.scale[0],
                                                       ay.said or ay.title, hy[at[0]] / ay.scale[0])   # as its ticks
    if missing:
        text += "; %d points not measured (gray)" % missing
    return text + "."


def _panel_caption(np: Any, p: Panel, ax: Axis, ay: Axis) -> str:
    real = [c for c in p.curves if c.style != "fit"]
    parts = ["%s vs %s" % (plain(ay.said or ay.title), plain(ax.said or ax.title))]
    if real:
        xs = np.concatenate([np.asarray(c.xs, dtype=float).ravel() for c in real])
        ys = np.concatenate([np.asarray(c.ys, dtype=float).ravel() for c in real])
        ok = np.isfinite(xs) & np.isfinite(ys)
        with np.errstate(invalid="ignore"):   # a log axis's range of what it draws: "y from -0.0186 µV" on one (F158)
            ok &= (xs > 0 if p.x_log else True) & (ys > 0 if p.y_log else True)
        sides = [(k, v, [None if e is None else float(e) for e in (list(r or []) + [None, None])[:2]])
                 for k, v, r in (("x", xs, p.x_range), ("y", ys, p.y_range))]
        with np.errstate(invalid="ignore"):   # the points in the window asked for, where one was
            for _, v, (lo, hi) in sides:
                tol = 1e-9 * (abs(hi - lo) if lo is not None and hi is not None else abs(lo or hi or 0.0))
                if lo is not None:
                    ok &= v >= lo - tol
                if hi is not None:
                    ok &= v <= hi + tol

        def ends(v: Any, lo: Optional[float], hi: Optional[float], a: Axis) -> str:
            """An axis's range in its ticks' unit (GHz, never Hz under a GHz axis: Priya), to the figures that tell its
            ends apart: the ends asked for, each said to be, and the data's own where one wasn't."""
            from .units import ends as written
            a_lo = float(v[ok].min()) if lo is None else lo
            a_hi = float(v[ok].max()) if hi is None else hi
            first, last = written(a_lo, a_hi, a.scale[1], scale=a.scale, figures=6)
            if lo is not None and hi is not None:
                return "%s to %s (as asked)" % (first, last)
            own = "the data's " if lo is not None or hi is not None else ""   # beside an end asked for
            return "%s to %s" % (first + " (as asked)" if lo is not None else own + first,
                                 last + " (as asked)" if hi is not None else own + last)
        if ok.any():
            parts.append(", ".join("%s from %s" % (k, ends(v, lo, hi, a)) for (k, v, (lo, hi)), a
                                   in zip(sides, (ax, ay))))
        elif p.x_range or p.y_range:
            parts.append("no points in the range asked for")
        if len(real) > 1:
            names = [c.label or "curve %d" % (i + 1) for i, c in enumerate(real)]
            if len(real) <= MAX_LEGEND:
                from .pictures import COLOR_NAMES
                names = ["%s %s" % (n, COLOR_NAMES[PALETTE.index(c.color)] if c.color in PALETTE else "")
                         for n, c in zip(names, real)]
                parts.append("%d curves: %s" % (len(real), ", ".join(x.strip() for x in names)))
            else:
                parts.append("%d curves colored from dark purple (%s) to yellow (%s)" % (len(real), names[0],
                                                                                        names[-1]))
            # a curve drawn exactly over another is hidden by it: said, never left for the eye to miss (Tomás, Q045)
            hidden = []
            for i, a in enumerate(real):
                for b in real[i + 1:]:
                    ax_, ay_ = np.asarray(a.xs, dtype=float).ravel(), np.asarray(a.ys, dtype=float).ravel()
                    bx_, by_ = np.asarray(b.xs, dtype=float).ravel(), np.asarray(b.ys, dtype=float).ravel()
                    if ax_.shape == bx_.shape and ax_.size and np.array_equal(ax_, bx_, equal_nan=True) and \
                            np.allclose(ay_, by_, rtol=1e-9, atol=0, equal_nan=True):
                        hidden.append("%s lies exactly over %s" % (plain(b.label or "a curve"),
                                                                   plain(a.label or "another")))
            if hidden:
                parts.append("; ".join(hidden[:3]))
    fits = [c for c in p.curves if c.style == "fit"]
    if fits:
        parts.append("dashed: %s" % ", ".join(plain(c.label) or "fit" for c in fits))
    return "Plot: " + "; ".join(parts) + "."

# ------------------------------------------------------------------ PNG, SVG, PDF


def _scaled(op: Tuple[Any, ...], k: float) -> Tuple[Any, ...]:
    """A drawing operation k times its size (a print style's points as its PNG's pixels)."""
    kind = op[0]
    if kind in ("rect", "image"):
        return (kind,) + tuple(v * k for v in op[1:5]) + tuple(op[5:])
    if kind == "line":
        return (kind, [(x * k, y * k) for x, y in op[1]], op[2], op[3] * k, op[4])
    if kind == "dots":
        return (kind, [(x * k, y * k) for x, y in op[1]], op[2], op[3] * k)
    if kind == "marks":
        return (kind, [(x * k, y * k) for x, y in op[1]], op[2], op[3] * k, op[4], op[5], op[6] * k)
    if kind == "text":
        return (kind, op[1] * k, op[2] * k, op[3], op[4] * k) + tuple(op[5:])
    return op


def outline(shape: str, x: float, y: float, r: float) -> List[Tuple[float, float]]:
    """A marker's corners around (x, y), r its radius (y downward): a square, a triangle up or down, a diamond."""
    if shape == "s":
        a = r * 0.86
        return [(x - a, y - a), (x + a, y - a), (x + a, y + a), (x - a, y + a)]
    if shape in ("^", "v"):
        k = -1.0 if shape == "^" else 1.0
        return [(x, y + k * r * 1.1), (x + r * 1.0, y - k * r * 0.65), (x - r * 1.0, y - k * r * 0.65)]
    if shape == "d":
        return [(x, y - r * 1.2), (x + r * 0.9, y), (x, y + r * 1.2), (x - r * 0.9, y)]
    return []


def strokes(shape: str, x: float, y: float, r: float) -> List[List[Tuple[float, float]]]:
    """A cross or a plus as its two strokes."""
    a = r * (0.8 if shape == "x" else 1.1)
    if shape == "x":
        return [[(x - a, y - a), (x + a, y + a)], [(x - a, y + a), (x + a, y - a)]]
    return [[(x - a, y), (x + a, y)], [(x, y - a), (x, y + a)]]


def to_png(fig: Figure) -> bytes:
    """The figure as PNG: a print style's at its dpi (its points as dpi/72 pixels each), which the PNG says."""
    from .pictures import Canvas
    ops, _ = layout(fig)
    k = fig.style.dpi / 72.0 if fig.style.inches and fig.style.dpi else 1.0
    if k != 1.0:
        ops = [_scaled(op, k) for op in ops]
    c = Canvas(int(round(fig.width * k)), int(round(fig.height * k)))
    for op in ops:
        kind = op[0]
        if kind == "rect":
            c.rect(op[1], op[2], op[3], op[4], op[5])
        elif kind == "line":
            c.line(op[1], op[2], op[3], op[4])
        elif kind == "dots":
            c.dots(op[1], op[2], op[3])
        elif kind == "marks":
            c.marks(op[1], op[2], op[3], op[4], op[5], op[6])
        elif kind == "image":
            c.image(op[1], op[2], op[3], op[4], op[5])
        elif kind == "text" and len(op) > 8 and op[8]:
            c.text_up(op[1], op[2], op[3], op[4], op[5], op[7])
        elif kind == "text":
            c.text(op[1], op[2], op[3], op[4], op[5], op[6], op[7])
    return c.png(fig.style.dpi if fig.style.inches else None)


def _esc(s: str) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def to_svg(fig: Figure) -> bytes:
    from .pictures import png
    ops, caption = layout(fig)
    # a print style's size in inches, its drawing in points; the screen's in pixels
    size = ('width="%gin" height="%gin" viewBox="0 0 %g %g"' % (fig.style.inches, round(fig.height / 72.0, 3),
                                                                fig.width, fig.height) if fig.style.inches else
            'width="%d" height="%d" viewBox="0 0 %d %d"' % (fig.width, fig.height, fig.width, fig.height))
    out = ['<svg xmlns="http://www.w3.org/2000/svg" %s font-family="Helvetica, Arial, sans-serif">' % size,
           "<title>%s</title><desc>%s</desc>" % (_esc(fig.title or "Kelvin figure"), _esc(" ".join(caption)))]
    for op in ops:
        kind = op[0]
        if kind == "rect":
            out.append('<rect x="%.2f" y="%.2f" width="%.2f" height="%.2f" fill="#%s"/>' % op[1:6])
        elif kind == "line":
            pts, color, width, dashed = op[1:5]
            if len(pts) >= 2:
                out.append('<polyline fill="none" stroke="#%s" stroke-width="%.1f" stroke-linejoin="round" '
                           'stroke-linecap="round"%s points="%s"/>' % (
                               color, width, ' stroke-dasharray="6 4"' if dashed else "",
                               " ".join("%.2f,%.2f" % p for p in pts)))
        elif kind == "dots":
            pts, color, r = op[1:4]
            out.append('<g fill="#%s">%s</g>' % (color, "".join('<circle cx="%.2f" cy="%.2f" r="%.1f"/>' % (x, y, r)
                                                               for x, y in pts)))
        elif kind == "marks":
            pts, color, r, shape, hollow, edge = op[1:7]
            paint = ('fill="none" stroke="#%s" stroke-width="%.2f"' % (color, edge) if hollow or shape in ("x", "+")
                     else 'fill="#%s"' % color)
            if shape == "o":
                one = ['<circle cx="%.2f" cy="%.2f" r="%.2f"/>' % (x, y, r) for x, y in pts]
            elif shape in ("x", "+"):
                one = ['<path d="%s"/>' % " ".join("M%.2f,%.2f L%.2f,%.2f" % (a + b)
                                                   for a, b in strokes(shape, x, y, r)) for x, y in pts]
            else:
                one = ['<polygon points="%s"/>' % " ".join("%.2f,%.2f" % q for q in outline(shape, x, y, r))
                       for x, y in pts]
            out.append('<g %s>%s</g>' % (paint, "".join(one)))
        elif kind == "image":
            x, y, w, h, rgb = op[1:6]
            data = base64.b64encode(png(rgb)).decode("ascii")
            out.append('<image x="%.2f" y="%.2f" width="%.2f" height="%.2f" preserveAspectRatio="none" '
                       'style="image-rendering:pixelated" href="data:image/png;base64,%s"/>' % (x, y, w, h, data))
        elif kind == "text":
            x, y, s, size, color, align, bold = op[1:8]
            anchor = {"left": "start", "center": "middle", "right": "end"}[align]
            turned = ' transform="rotate(-90 %.2f %.2f)"' % (x, y) if len(op) > 8 and op[8] else ""
            out.append('<text x="%.2f" y="%.2f" font-size="%.1f" fill="#%s" text-anchor="%s"%s%s>%s</text>' % (
                x, y, size, color, anchor, ' font-weight="bold"' if bold else "", turned, _esc(s)))
    out.append("</svg>")
    return "\n".join(out).encode("utf-8")


# the math a label writes that Helvetica's WinAnsi lacks, as the Symbol font's codes: a true minus, exp ⊗ IRF (Kenji)
PDF_MATH = {MINUS: b"-", "⊗": b"\\304", "⊕": b"\\305", "∝": b"\\265", "≡": b"\\272", "∼": b"~", "∈": b"\\316",
            "∆": b"D", "∂": b"\\266", "∇": b"\\321", "⁄": b"\\244"}
# glyphs neither Helvetica's WinAnsi nor Symbol has, in plain letters: '?' otherwise
PDF_PLAIN = {ord("∥"): "||", ord("ℓ"): "l", ord("∓"): "-/+"}


def to_pdf(fig: Figure) -> bytes:
    """One page the figure's size (scaled to PDF_SCALE): vector lines and Helvetica text (Greek letters Symbol's); a
    heat map as an image."""
    from .reports.pdf import (DRAWN_FONT, SYMBOL, _esc as pdf_esc, _parts, _show, drawn_font, encode,
                              measure as helvetica)
    ops, caption = layout(fig)
    s = 1.0 if fig.style.inches else PDF_SCALE   # a print style is laid out in points already
    pw, ph = fig.width * s, fig.height * s

    def rgb(color: str) -> str:
        return "%.3f %.3f %.3f" % tuple(int(color[i:i + 2], 16) / 255 for i in (0, 2, 4))

    def n(v: float) -> str:
        t = "%.2f" % v
        return t.rstrip("0").rstrip(".") if "." in t else t
    body: List[bytes] = [b"q %s 0 0 %s 0 %s cm" % (n(s).encode(), n(-s).encode(), n(ph).encode())]   # y downward
    images: List[Any] = []
    for op in ops:
        kind = op[0]
        if kind == "rect":
            body.append(("%s rg %s %s %s %s re f" % (rgb(op[5]), n(op[1]), n(op[2]), n(op[3]), n(op[4]))).encode())
        elif kind == "line":
            pts, color, width, dashed = op[1:5]
            if len(pts) >= 2:
                path = " ".join("%s %s %s" % (n(x), n(y), "m" if i == 0 else "l") for i, (x, y) in enumerate(pts))
                body.append(("q %s RG %s w 1 J 1 j %s %s S Q" % (rgb(color), n(width), "[6 4] 0 d" if dashed else "",
                                                                  path)).encode())
        elif kind == "dots":
            pts, color, r = op[1:4]
            k = 0.5523 * r
            parts = []
            for x, y in pts:
                parts.append("%s %s m %s %s %s %s %s %s c %s %s %s %s %s %s c %s %s %s %s %s %s c %s %s %s %s %s %s c"
                             % (n(x + r), n(y), n(x + r), n(y + k), n(x + k), n(y + r), n(x), n(y + r),
                                n(x - k), n(y + r), n(x - r), n(y + k), n(x - r), n(y),
                                n(x - r), n(y - k), n(x - k), n(y - r), n(x), n(y - r),
                                n(x + k), n(y - r), n(x + r), n(y - k), n(x + r), n(y)))
            if parts:
                body.append(("q %s rg %s f Q" % (rgb(color), " ".join(parts))).encode())
        elif kind == "marks":
            pts, color, r, shape, hollow, edge = op[1:7]
            k = 0.5523 * r
            paths = []
            for x, y in pts:
                if shape == "o":
                    paths.append("%s %s m %s %s %s %s %s %s c %s %s %s %s %s %s c %s %s %s %s %s %s c "
                                 "%s %s %s %s %s %s c h" % (
                                     n(x + r), n(y), n(x + r), n(y + k), n(x + k), n(y + r), n(x), n(y + r),
                                     n(x - k), n(y + r), n(x - r), n(y + k), n(x - r), n(y),
                                     n(x - r), n(y - k), n(x - k), n(y - r), n(x), n(y - r),
                                     n(x + k), n(y - r), n(x + r), n(y - k), n(x + r), n(y)))
                elif shape in ("x", "+"):
                    paths += ["%s %s m %s %s l" % (n(a[0]), n(a[1]), n(b[0]), n(b[1]))
                              for a, b in strokes(shape, x, y, r)]
                else:
                    corners = outline(shape, x, y, r)
                    paths.append(" ".join("%s %s %s" % (n(cx), n(cy), "m" if i == 0 else "l")
                                          for i, (cx, cy) in enumerate(corners)) + " h")
            if paths:
                stroke = hollow or shape in ("x", "+")
                body.append(("q %s %s %s w %s %s Q" % (rgb(color), "RG" if stroke else "rg", n(edge), " ".join(paths),
                                                       "S" if stroke else "f")).encode())
        elif kind == "image":
            x, y, w, h, pix = op[1:6]
            images.append(pix)
            # the image's unit square, flipped back (the page's y runs downward here)
            body.append(("q %s 0 0 %s %s %s cm /Im%d Do Q" % (n(w), n(-h), n(x), n(y + h), len(images))).encode())
        elif kind == "text":
            x, y, text, size, color, align, bold = op[1:8]
            text = str(text).translate(PDF_PLAIN)
            up = len(op) > 8 and bool(op[8])
            face = "bold" if bold else "regular"
            width = helvetica(text, size, face)
            shift = width if align == "right" else width / 2 if align == "center" else 0
            if up:   # along the line x, upward
                y += shift
            else:
                x -= shift
            # text upright again inside the flipped frame (turned to read upward: 0 -1 -1 0); a true minus is the
            # Symbol font's, which Helvetica's WinAnsi lacks (a hyphen read as one: Ngozi)
            pieces = re.split("([%s])" % "".join(PDF_MATH), text)
            runs_ = b" ".join(b"/%s %s Tf (%s) Tj" % (SYMBOL.encode(), n(size).encode(), PDF_MATH[piece])
                              if piece in PDF_MATH else
                              b" ".join(_show(code, data, raised, size) for code, data, raised in _parts(piece, face))
                              for piece in pieces if piece)
            body.append(b"BT " + rgb(color).encode() + (b" rg 0 -1 -1 0 " if up else b" rg 1 0 0 -1 ") +
                        n(x).encode() + b" " + n(y).encode() + b" Tm " + runs_ + b" ET")
    body.append(b"Q")
    objects: List[bytes] = []

    def add(obj: bytes) -> int:
        objects.append(obj)
        return len(objects)
    catalog, pages = add(b""), add(b"")
    f1 = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    f2 = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    greek = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Symbol >>")   # its own encoding: D is Delta
    drawn = add(b"") if any(b"/%s " % DRAWN_FONT.encode() in op for op in body) else 0   # ħ, ⊙ drawn: pdf.py
    xobjects = []
    for i, pix in enumerate(images, 1):
        a = _np().ascontiguousarray(pix, dtype=_np().uint8)
        data = zlib.compress(a.tobytes(), 6)
        num = add(b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceRGB "
                  b"/BitsPerComponent 8 /Filter /FlateDecode /Length %d >>\nstream\n" % (a.shape[1], a.shape[0],
                                                                                        len(data))
                  + data + b"\nendstream")
        xobjects.append(b"/Im%d %d 0 R" % (i, num))
    content = zlib.compress(b"\n".join(body))
    stream = add(b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(content) + content + b"\nendstream")
    page = add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %s %s] /Resources << /Font << /F1 %d 0 R /F2 %d 0 R "
               b"/%s %d 0 R%s >> /XObject << %s >> >> /Contents %d 0 R >>" % (
                   pages, n(pw).encode(), n(ph).encode(), f1, f2, SYMBOL.encode(), greek,
                   b" /%s %d 0 R" % (DRAWN_FONT.encode(), drawn) if drawn else b"", b" ".join(xobjects), stream))
    if drawn:
        objects[drawn - 1] = drawn_font(add)
    objects[catalog - 1] = b"<< /Type /Catalog /Pages %d 0 R >>" % pages
    objects[pages - 1] = b"<< /Type /Pages /Kids [%d 0 R] /Count 1 >>" % page
    info = add(b"<< /Title (" + pdf_esc(encode(fig.title or "Kelvin figure")) + b") /Creator (Kelvin) /CreationDate (D:"
               + datetime.now().strftime("%Y%m%d%H%M%S").encode() + b") >>")
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, catalog, info, xref)
    return bytes(out)


RENDER: Dict[str, Callable[[Figure], bytes]] = {"png": to_png, "svg": to_svg, "pdf": to_pdf}


def caption(fig: Figure) -> str:
    return "\n".join(layout(fig)[1])


def fit_figure(result: Dict[str, Any], curve: Tuple[Sequence[float], Sequence[Any]], x_label: str, y_label: str,
               title: str = "", x_given: bool = False, y_given: bool = False) -> Figure:
    """A fit drawn over its points, with the residuals under it (for a complex fit: its magnitude, and the
    residuals' magnitude). x_given, y_given: the label is the person's own (fit_run's x_label, y_label), one that
    names its unit drawn as plot_runs draws it (axis): "R_xx (Ω)" was drawn "R_xx (Ω) (Ω)" (0.3.63's review)."""
    np = _np()
    x = np.asarray(result["x"], dtype=float)
    y = np.asarray(result["y"], dtype=float)
    fy = np.asarray(result["fit"], dtype=float)
    res = np.asarray(result["residuals"], dtype=float)
    cx, cy = np.asarray(curve[0], dtype=float), np.asarray(curve[1], dtype=float)
    if y.ndim == 2:   # complex [re, im]: magnitudes
        y, fy, res = np.hypot(y[:, 0], y[:, 1]), np.hypot(fy[:, 0], fy[:, 1]), np.hypot(res[:, 0], res[:, 1])
        cy = np.hypot(cy[:, 0], cy[:, 1]) if cy.ndim == 2 else cy
        y_label = "|%s|" % y_label
    sig = result.get("sigma")
    # the data as markers, never joined: a line between sparse points seemed to leave the fit (Haines, F334)
    data = Curve(x, y, "data", PALETTE[0], "points", yerr=np.asarray(sig, dtype=float) if sig is not None else None)
    failed = result.get("failed")
    named = fit_name(result)
    # a failed fit is marked on the picture itself, never drawn as a result (Kenji, Erik: F185, Q091)
    model = Curve(cx, cy, "%s (FAILED: not a result)" % named if failed else named, GUIDE if failed else FIT, "fit")
    xu, yu = result.get("x_unit", ""), result.get("y_unit", "")
    top = Panel([data, model], x_label, xu, y_label, yu, weight=2.6, x_given=x_given, y_given=y_given)
    # the residuals in their own prefix, with ticks that say their size (one "0" tick in Ω under mΩ residuals: F183)
    bottom = Panel([Curve(x, res, "", PALETTE[1], "points")], x_label, xu, "residuals", yu, weight=1.0,
                   zero_line=True, x_given=x_given)
    title = title or "%s vs %s: %s" % (y_label, x_label, named)
    return Figure([top, bottom], ("FAILED: " + title) if failed else title)


def fit_name(result: Dict[str, Any]) -> str:
    """A fit as its picture names it: its model, or an expression's formula (never "expression fit": Haines)."""
    if result.get("model") == "expression" and result.get("formula"):
        return "fit of %s" % result["formula"]
    return "%s fit" % result.get("model", "")
