"""Plot geometry shared by the PDF and PowerPoint writers: nice ticks, SI-scaled axes, polylines, a legend.

Each writer draws the same Geometry with its own primitives, so a plot looks the same in both formats."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from typing import Callable, List, Optional, Sequence, Tuple, Union

from ..cards import thin
from .numbers import SECONDARY, prefixed

PALETTE = ["2a78d6", "eb6834", "1baf7a", "eda100", "e87ba4", "008300", "6250d6", "e34948"]
FIT = "3c4651"
INK = "1f2328"
MUTED = "5f6b78"
GRID = "e3e7ec"
AXIS = "9aa4ae"
MAX_POINTS = 800
MARKERS_UP_TO = 40   # points per series; more and markers only clutter

Point = Tuple[float, float]


@dataclass
class Series:
    name: str
    xs: List[Optional[float]]
    ys: List[Optional[float]]
    fit: bool = False          # a fitted model curve: drawn dashed, in the series' color (or dark if alone)
    color: str = ""
    guide: bool = False        # no data: a guard's limit (a dashed line) or where it tripped (a point), named


GUIDE = "e34948"   # a guard's limit and its trip, in the palette's red


@dataclass
class Chart:
    title: str                 # the measured quantity, e.g. lockin.X
    x_key: str
    x_unit: str
    y_unit: str
    series: List[Series]
    caption: str = ""          # e.g. "lorentzian fits dashed"
    summary: str = ""          # the plot's own result in words, rounded (a slide shows it beside the plot)
    y_key: str = ""            # the y axis's quantity where the title names something else (a kept fit: R_xx)
    reading: str = ""          # the column it draws (lockin.X under R_xx): what the run's result orders it by
    x_log: bool = False        # x on a log axis (a resonator's Qi against photon number: fieldtables), x > 0 only
    y_log: bool = False        # y on a log axis (log_axes: values over decades), drawn as |y| where y_abs
    y_abs: bool = False        # y drawn as its magnitude: a current through zero, on a log axis (log |I|)


def y_title(chart: Chart, unit: str) -> str:
    """The y axis's words: its quantity in its unit, after the title where that is something else (a kept fit's
    plot read 'Kept fit "graphene_hBN30nm" (kΩ)', not R_xx: Mei)."""
    if chart.y_key and chart.y_key != chart.title:
        return "%s: %s" % (chart.title, axis_label(chart.y_key, unit))
    return axis_label(chart.title, unit)


@dataclass
class Geometry:
    title: str
    box: Tuple[float, float, float, float]                 # plot area x, y, w, h; y grows downward
    x_ticks: List[Tuple[float, str]]
    y_ticks: List[Tuple[float, str]]
    x_label: str
    lines: List[Tuple[str, bool, List[List[Point]]]]      # color, dashed, segments
    markers: List[Tuple[str, List[Point]]]
    legend: List[Tuple[str, str, bool, Point]]             # name, color, dashed, where (left end of the sample line)
    font: float
    caption: str = ""
    note: str = ""              # an axis's quantity in full, where its caption was too long to draw (axis_names)


def _finite(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def nice_step(span: float, n: int) -> float:
    raw = span / max(1, n)
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag * (1 + 1e-9):
            return m * mag
    return 10 * mag


def ticks(lo: float, hi: float, n: int = 5) -> List[float]:
    """Round tick values covering [lo, hi]."""
    if hi < lo:
        lo, hi = hi, lo
    if hi == lo:
        pad = abs(lo) * 0.05 or 1.0
        lo, hi = lo - pad, hi + pad
    step = nice_step(hi - lo, n)
    first = math.floor(lo / step + 1e-9)
    last = math.ceil(hi / step - 1e-9)
    return [(first + i) * step for i in range(int(last - first) + 1)][:40]


def ticks_inside(lo: float, hi: float) -> List[float]:
    """Round values inside [lo, hi], three to five where the range allows: a color scale's ticks."""
    t: List[float] = []
    for n in (4, 6, 8):
        t = [v for v in ticks(lo, hi, n) if lo - 1e-9 * (hi - lo) <= v <= hi + 1e-9 * (hi - lo)]
        if len(t) >= 3:
            break
    return t


_SUPER = str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")


def scale_of(values: Sequence[float], unit: str) -> Tuple[float, str]:
    """One divisor and shown unit for a whole axis (µV for every tick, not a mix of nV and µV). Values that take no
    SI prefix (no unit, counts) and are far from 1: a power of ten, shown with the unit (×10⁻¹²)."""
    big = max((abs(v) for v in values), default=0.0)
    factor, shown = prefixed(big, unit) if big else (1.0, unit)   # A/V too: pA/V, never 0.000000000001
    if factor == 1.0 and shown == unit and big and not 1e-3 <= big < 1e5:   # never 0.0000000000020 nor 2000000
        k = math.floor(math.log10(big) + 1e-9)
        factor, shown = 10.0 ** k, ("×10%s %s" % (str(k).translate(_SUPER), unit)).strip()
    return factor, shown


# seconds below 1000 stay seconds; more go to the clock's units, each up to twice its next (a cooldown in hours)
CLOCK = ((2 * 3600.0, "min", 60.0), (2 * 86400.0, "h", 3600.0), (math.inf, "d", 86400.0))


def clocked(chart: Chart) -> Chart:
    """chart, its x axis in minutes, hours or days where it is seconds an SI prefix would show in ks (a 10 h
    cooldown read 'time (ks)', 0 to 36: Ngozi)."""
    big = max((abs(x) for s in chart.series for x in s.xs if _finite(x)), default=0.0)
    if chart.x_unit != "s" or big < 1e3:
        return chart
    unit, f = next((u, f) for top, u, f in CLOCK if big < top)
    return replace(chart, x_unit=unit, series=[replace(s, xs=[x / f if _finite(x) else x for x in s.xs])
                                               for s in chart.series])


def tick_labels(values: List[float], factor: float) -> List[str]:
    if len(values) < 2:
        return ["%g" % (v / factor) for v in values]
    step = abs(values[1] - values[0]) / factor
    decimals = max(0, -int(math.floor(math.log10(step) + 1e-9)))
    if abs(round(step * 10 ** decimals) - step * 10 ** decimals) > 1e-6:   # 2.5, 0.25 ...
        decimals += 1
    out = []
    for v in values:
        s = "%.*f" % (decimals, v / factor)
        out.append("0" if s.strip("-0.") == "" else s)
    return out


def axis_label(key: str, unit: str) -> str:
    return "%s (%s)" % (key, unit) if unit else key


def axis_names(x: Tuple[str, str], y: Tuple[str, str], x_room: float, y_room: float,
               measure: Callable[[str], float]) -> Tuple[str, str, str]:
    """The axes' captions as a plot draws them, each (quantity, shown unit): one too long for its axis is drawn as
    "x (unit)" or "y (unit)", and the third item says it in full, for the plot's caption ("y: (scan1 + scan2 + scan3)
    / 3."). Kenji's expression ran down the page's margin over the plot beside it (round 3)."""
    out, said = [], []
    for name, (key, unit), room in (("x", x, x_room), ("y", y, y_room)):
        full = axis_label(key, unit)
        if measure(full) <= room or not key:
            out.append(full)
        else:
            out.append(axis_label(name, unit))
            said.append("%s: %s" % (name, key))
    return out[0], out[1], ("; ".join(said) + ".") if said else ""


def flybacks(points: List[Optional[Point]]) -> List[Optional[Point]]:
    """The points with a gap (None) where x jumps back against the sweep's way by more than three of its steps: the
    next sweep of a repeat starts there, and a line back to it would be a flyback stroke, not data (as plot_runs)."""
    xs = [p[0] for p in points if p]
    steps = sorted(b - a for a, b in zip(xs, xs[1:]) if b != a)
    if len(steps) < 2:
        return points
    way = 1.0 if steps[len(steps) // 2] > 0 else -1.0
    typical = sorted(abs(s) for s in steps)[len(steps) // 2]
    out: List[Optional[Point]] = []
    last: Optional[Point] = None
    for p in points:
        if p is not None and last is not None and (p[0] - last[0]) * way < -3 * typical:
            out.append(None)
        out.append(p)
        last = p or last
    return out


def _thin(points: List[Optional[Point]]) -> List[Optional[Point]]:
    """At most about MAX_POINTS of them, keeping each stretch's lowest and highest (a narrow resonance stays in);
    a gap (None) stays a gap."""
    if len(points) <= MAX_POINTS:
        return points
    keep = set(thin([None if p is None else p[1] for p in points], MAX_POINTS))
    out: List[Optional[Point]] = []
    for i, p in enumerate(points):
        if p is None:
            if out and out[-1] is not None:
                out.append(None)
        elif i in keep:
            out.append(p)
    return out


def clipped(text: str, width: float, measure: Callable[[str], float]) -> str:
    """text cut to width with an ellipsis: a legend's long name ran into the table beside its plot (Kenji)."""
    if measure(text) <= width:
        return text
    lo, hi = 0, len(text)
    while lo < hi:   # the longest start that fits with its ellipsis
        mid = (lo + hi + 1) // 2
        lo, hi = (mid, hi) if measure(text[:mid] + "…") <= width else (lo, mid - 1)
    return text[:lo].rstrip() + "…"


Drawn = List[Tuple[Series, List[Optional[Point]]]]


def _cv(v: Sequence[float]) -> float:
    m = sum(v) / len(v)
    return math.sqrt(sum((a - m) ** 2 for a in v) / len(v)) / abs(m) if m else math.inf


def _log_spaced(xs: Sequence[float]) -> bool:
    """Swept in equal ratios over two decades or more (10 Hz to 1 kHz in 21 steps), not in equal steps."""
    u = sorted(set(xs))
    if len(u) < 4 or u[0] <= 0 or u[-1] / u[0] < 100:
        return False
    lin = [b - a for a, b in zip(u, u[1:])]
    lg = [math.log10(b / a) for a, b in zip(u, u[1:])]
    return _cv(lg) < 0.5 * _cv(lin)


def _spans_decades(ys: Sequence[float], n: float = 3.0) -> bool:
    """Its bulk (10th to 90th percentile of |y|) spans n decades or more: a point at a zero crossing is no reason."""
    a = sorted(abs(y) for y in ys if y)
    if len(a) < 4 or len(a) < 0.8 * len(ys):
        return False
    lo, hi = a[len(a) // 10], a[min(len(a) - 1, (9 * len(a)) // 10)]
    return lo > 0 and math.log10(hi / lo) >= n


def _current(unit: str) -> bool:
    return bool(re.fullmatch(r"[fpnµμmk]?A", (unit or "").strip()))


def log_axes(chart: Chart) -> Chart:
    """The one rule every report chart is drawn by (PDF, PowerPoint, ELN): x on a log axis where it was swept in equal
    ratios over two decades or more (a 10 Hz to 1 kHz sweep, Jordan), y where its values span three decades or more,
    all of one sign, or a current through zero as |I| (Ravi). A chart that says so already (x_log) stays so; a heat
    map, a chart in dB or a guide's line keeps its axes."""
    if getattr(chart, "z", None):
        return chart
    pts = [(x, y, s.fit) for s in chart.series if not s.guide for x, y in zip(s.xs, s.ys) if _finite(x) and _finite(y)]
    xs = [x for x, _, _ in pts]
    ys = [y for _, y, fit in pts if not fit]
    x_log = chart.x_log or (bool(xs) and not chart.x_unit.startswith("dB") and _log_spaced(xs))
    y_log, y_abs = chart.y_log, chart.y_abs
    if not y_log and ys and not chart.y_unit.startswith("dB") and _spans_decades(ys):
        if all(y > 0 for y in ys):
            y_log = True
        elif _current(chart.y_unit) or all(y < 0 for y in ys):
            y_log = y_abs = True
    if (x_log, y_log, y_abs) == (chart.x_log, chart.y_log, chart.y_abs):
        return chart
    return replace(chart, x_log=x_log, y_log=y_log, y_abs=y_abs)


def y_quantity(chart: Chart, name: str) -> str:
    """The y axis's quantity as drawn: |I| where its magnitude is."""
    return "|%s|" % name if chart.y_abs and name else name


def log_x(chart: Chart, data: Drawn) -> Drawn:
    """A log chart's points at log10 x and log10 y (|y| where y_abs; x or y <= 0 left out), as every writer draws them
    (layout, the PDF's plot)."""
    if not chart.x_log and not chart.y_log:
        return data

    def one(p: Optional[Point]) -> Optional[Point]:
        if not p:
            return None
        x, y = p
        if chart.x_log:
            if x <= 0:
                return None
            x = math.log10(x)
        if chart.y_log:
            y = abs(y) if chart.y_abs else y
            if y <= 0:
                return None
            y = math.log10(y)
        return x, y
    return [(s, [one(p) for p in pts]) for s, pts in data]


def _decade(k: float) -> str:
    return "%g" % 10 ** k if -4 <= k <= 5 else "1e%d" % k


def decades(x_lo: float, x_hi: float) -> Tuple[List[float], float, float, List[str]]:
    """A log axis's ticks at the decades (in log10 x), its range widened to them, and their labels (1e-9 past 10⁵
    or under 10⁻⁴); every other decade where there are more than eight."""
    xt = [float(k) for k in range(math.floor(x_lo), math.ceil(x_hi) + 1)]
    if len(xt) > 9:
        xt = [k for k in xt if (k - xt[0]) % 2 == 0] + ([xt[-1] + 1] if (xt[-1] - xt[0]) % 2 else [])
    return xt, min(x_lo, xt[0]), max(x_hi, xt[-1]), [_decade(k) for k in xt]


def layout(chart: Chart, w: float, h: float, measure: Callable[[str, float], float], font: float = 8.0) -> Geometry:
    """Place everything inside a w x h frame whose top-left corner is (0, 0)."""
    chart = log_axes(chart)
    data = log_x(chart, [(s, [(x, y) if _finite(x) and _finite(y) else None for x, y in zip(s.xs, s.ys)])
                          for s in chart.series])
    xs = [p[0] for _, pts in data for p in pts if p]
    ys = [p[1] for _, pts in data for p in pts if p]
    if not xs:
        xs, ys = [0.0, 1.0], [0.0, 1.0]
    x_lo, x_hi = min(xs), max(xs)
    if x_lo == x_hi:
        x_lo, x_hi = x_lo - 1, x_hi + 1
    yt = ticks(min(ys), max(ys))
    xt = [v for v in ticks(x_lo, x_hi) if x_lo - 1e-12 * abs(x_hi - x_lo) <= v <= x_hi + 1e-12 * abs(x_hi - x_lo)]
    y_factor, y_shown = scale_of(yt, chart.y_unit)
    x_factor, x_shown = scale_of(xt or [x_lo, x_hi], chart.x_unit)
    y_labels = tick_labels(yt, y_factor)
    x_labels = tick_labels(xt, x_factor) if len(xt) > 1 else ["%g" % (v / x_factor) for v in xt]
    if chart.x_log:
        xt, x_lo, x_hi, x_labels = decades(x_lo, x_hi)
    if chart.y_log:
        yt, _, _, y_labels = decades(min(ys), max(ys))
        y_shown = chart.y_unit

    multi = len([s for s in chart.series if not s.fit and not s.guide]) > 1
    colors = []
    k = 0
    for s in chart.series:
        if s.color:
            colors.append(s.color)
        elif s.guide:
            colors.append(GUIDE)
        elif s.fit:
            colors.append(colors[-1] if multi and colors else FIT)
        else:
            colors.append(PALETTE[k % len(PALETTE)])
            k += 1

    # the y axis's words at the top, the x axis's under it: one too long for the plot reads "y (unit)", in full under it
    quantity = y_quantity(chart, "%s: %s" % (chart.title, chart.y_key) if chart.y_key and chart.y_key != chart.title
                          else chart.title)
    x_caption, title, note = axis_names((chart.x_key, x_shown), (quantity, y_shown), w * 0.9, w,
                                        lambda t: measure(t, font * 1.15))
    top = font * 1.8
    legend: List[Tuple[str, str, bool, Point]] = []
    show_legend = multi or any(s.fit or s.guide for s in chart.series)
    if show_legend:
        x, y = 0.0, top + font * 0.2
        sample = font * 2.2
        for s, color in zip(chart.series, colors):
            if s.fit and multi and not s.guide:
                continue   # one "fit" entry is enough when every curve has its own
            name = clipped(s.name if not s.fit or s.guide else "fit", w - sample - font * 1.9,
                           lambda t: measure(t, font * 0.95))
            need = sample + font * 0.5 + measure(name, font * 0.95) + font * 1.4
            if x + need > w and x > 0:
                x, y = 0.0, y + font * 1.4
            legend.append((name, color if not (s.fit and multi) or s.guide else FIT, s.fit or s.guide,
                           (x, y + font * 0.55)))
            x += need
        if multi and any(s.fit and not s.guide for s in chart.series):
            name = "fits" if sum(s.fit and not s.guide for s in chart.series) > 1 else "fit"   # one: the run's
            need = font * 2.2 + font * 0.5 + measure(name, font * 0.95)
            if x + need > w and x > 0:
                x, y = 0.0, y + font * 1.4
            legend.append((name, MUTED, True, (x, y + font * 0.55)))
        top = y + font * 2.3   # the top tick's label clear of the legend's last row (Adeyemi's slide: on it)
    left = max(measure(t, font) for t in y_labels) + font * 0.8
    right = font * 0.8 + measure(x_labels[-1], font) / 2 if x_labels else font
    bottom = font * (4.8 if note else 3.4)
    pw, ph = max(10.0, w - left - right), max(10.0, h - top - bottom)

    def sx(v: float) -> float:
        return left + (v - x_lo) / (x_hi - x_lo) * pw

    def sy(v: float) -> float:
        return top + ph - (v - yt[0]) / (yt[-1] - yt[0]) * ph

    lines, markers = [], []
    # a fit over the data: the data's points marked above it, so a misfit shows (Mei's R_xx under a dashed fit that
    # missed by 190 Ω rms, Adeyemi's line under its fit: F286, F327); a dense curve's every few
    fitted = any(s.fit and not s.guide for s in chart.series)
    for (s, pts), color in zip(data, colors):
        segments: List[List[Point]] = []
        current: List[Point] = []
        for p in _thin(flybacks(pts)):
            if p is None:
                if current:
                    segments.append(current)
                current = []
            else:
                current.append((round(sx(p[0]), 2), round(sy(p[1]), 2)))
        if current:
            segments.append(current)
        if not segments:
            continue
        n = sum(len(seg) for seg in segments)
        if not (s.guide and n == 1):   # a guide's one point is a mark, no line
            lines.append((color, s.fit or s.guide, segments))
        if (not s.fit and not s.guide and n <= MARKERS_UP_TO) or (s.guide and n == 1):
            markers.append((color, [p for seg in segments for p in seg]))
        elif fitted and not s.fit and not s.guide:
            every = max(1, -(-n // 150))
            markers.append((color, [p for seg in segments for p in seg][::every]))
    return Geometry(title=title, box=(left, top, pw, ph),
                    x_ticks=[(round(sx(v), 2), lab) for v, lab in zip(xt, x_labels)],
                    y_ticks=[(round(sy(v), 2), lab) for v, lab in zip(yt, y_labels)],
                    x_label=x_caption, lines=lines, markers=markers, legend=legend,
                    font=font, caption=chart.caption, note=note)


@dataclass
class Table:
    """A small results table: a header row and text rows."""
    header: List[str]
    rows: List[List[str]] = field(default_factory=list)
    title: str = ""
    r2: Optional[float] = None   # the fit's R² where a fit gave its values: a poor one leads nothing (picks)
    key: str = ""              # the reading where the title names it otherwise (a chain's R_xx is lockin.X)
    kept: str = ""             # a fit someone kept with the run (fit_run): its name
    accepted: bool = False     # the run's accepted result (analyze_run with accept)
    lead: str = ""             # the row that heads it (a kept fit's main parameter: tau, the mobility)
    warnings: List[str] = field(default_factory=list)   # what the fit itself warns of: said beside its numbers
    excluded: str = ""         # why its numbers head nothing, decided where the run is known (a clock's curvature)
    # each row's number as kept (value, error, unit), None for a row of words: the run's result reads these, never
    # the text shown (reports.result)
    numbers: List[Optional[Tuple[float, Optional[float], str]]] = field(default_factory=list)
    x: str = ""                # the axis its numbers are told against (a trend joins plans of one measurement by it)


def plot_title(chart: Chart) -> str:
    """A short title for a plot: what was measured against what (its result goes beside it or under it)."""
    return chart.title if chart.x_key in ("", "x") else "%s vs %s" % (chart.title, chart.x_key)


def matching(chart: Chart, tables: List[Table]) -> Optional[Table]:
    """The fit table of this plot's quantity ("lockin.X vs smu.V (peak)" for lockin.X), taken out of tables."""
    subject = chart.title.split(" (")[0]
    t = next((t for t in tables if t.title.split(" vs ")[0] == subject), None)
    if t is not None:
        tables.remove(t)
    return t


# how telling a curve is, as the analysis ranks it to lead its assessment (analysis.py); a read-back's tracking and
# a curve of no shape lead nothing
LEADS = {"peak": 3, "dip": 3, "oscillation": 3, "step": 3, "spot": 3, "spots": 3, "dark spot": 3, "relaxation": 2,
         "quadratic": 2, "linear": 1, "structured map": 1}
ACCEPTED = 4    # an accepted fit's weight: above every kind's (LEADS)
KEPT = 3.5      # a fit someone kept with the run: above every automatic result (the brief of 0.3.61)
# one the fit itself warns of (the model misses the shape, start values of the wrong size): below a line's centre or a
# time constant the automatic analysis found cleanly, above a slope (a person chose it; a clean result is quoted first)
KEPT_WARNED = 1.5
POOR = 0.5      # a fit's R² below which its values lead nothing, as a steady level doesn't: a line through noise
GUARDED = -1.0  # the weight of a guard's or a read-back's result, where the run has nothing else (weighed)
_TITLE = re.compile(r"^(?P<y>.+?) vs .*\((?P<kind>[\w ]+)\)(?P<accepted>, the accepted fit)?$")
KEPT_ROWS = ("failed", "points", "warning", "residual rms", "reduced chi-squared")   # a kept fit's rows of no value
CAVEAT = "caveat"   # a results table's row of what the analysis says of its curve (under-resolved), beside its numbers
SPREAD_WHY = "an uncertainty or noise column"
# the automatic analysis' names of a result fit_run names otherwise: a decay's 1/e scale is its tau, a peak's centre
# its x0 (an automatic accept of scan 1's "1/e over" and a later accept of the average's tau were two results)
SAME_RESULT = {"1/e over": "tau", "time constant τ": "tau", "time constant": "tau", "τ": "tau", "x0": "center",
               "centre": "center", "x1": "center 1", "x2": "center 2", "fr": "center", "f": "frequency",
               "Isat": "I_sat", "Psat": "P_sat", "Ql": "Q loaded"}
# a line's position, whichever fit names it: what a kept fit's line is set against the analysis' line centre by
POSITIONS = ("center", "center 1", "center 2")


def result_name(name: str) -> str:
    """What a result is, decided here for every reader that asks whether two results are one (an accept that replaces
    another, a kept fit beside the accepted one): its name without what follows in brackets ('time constant τ (T1)'),
    by the name fit_run gives it (SAME_RESULT)."""
    bare = re.sub(r"\s*\(.*\)$", "", str(name)).strip()
    return SAME_RESULT.get(bare, bare)


def result_names(name: str) -> List[str]:
    """What a result is (result_name), and where a recipe's name stands before a fit's parameter ("detuning (f)",
    collect.kept_lead), what that parameter is too."""
    inner = re.search(r"\((\w+)\)$", str(name).strip())
    return list(dict.fromkeys([result_name(name)] + ([result_name(inner.group(1))] if inner else [])))


def one_result(a: str, b: str) -> bool:
    """Whether two results' names say one result, decided here for every reader that asks whether one result is
    another's (an accept that replaces another: collect.standing; a fit kept beside the accepted result: result.build):
    by any of their result_names, so a kept fit's lead named by its run's recipe ("decay time (tau)") is the tau an
    accepted 1/e scale gives (Kenji's two taus came back once kept fits were so named: review)."""
    return bool(set(result_names(a)) & set(result_names(b)))


def same_result(a: str, b: str) -> bool:
    """Whether two results' names say one result: by result_names, or one the other's more particular form ('π time
    for Rabi' is a π time; 'Qi' no Q)."""
    return one_result(a, b) or any(x.startswith(y + " ") or y.startswith(x + " ")
                                   for x in result_names(a) for y in result_names(b))


def warned(text: str) -> str:
    """A fit's warning in a few words, beside its numbers: what it means, after its last colon ('the residuals run in
    long stretches ... (runs test z = -6.2): the model misses part of the shape' -> 'the model misses part of the
    shape')."""
    short = str(text).rsplit(": ", 1)[-1].split("; ", 1)[0].strip().rstrip(".")   # its first clause
    return short if len(short) <= 90 else short[:87].rstrip() + "…"


def not_a_headline(t: Table) -> str:
    """Why a results table's numbers may never head a report or a digest ('' when they may), decided here for every
    chooser (weighed): no signal (flat, or steady against a swept axis: a dead sweep's mean, a laser's power held
    while the stage moved), a read-back's tracking, an uncertainty or noise column, a fit that failed, and what the
    run's collector found (excluded: a slope or curvature against an imported file's clock)."""
    if t.excluded:
        return t.excluded
    if t.kept:
        return "a fit that failed" if any(r and r[0] == "failed" for r in t.rows) else ""
    y, kind, _ = table_kind(t)
    x = t.title.split(" vs ", 1)[1].rsplit(" (", 1)[0] if " vs " in t.title else ""
    if kind in ("flat", "tracking", "none", "no fit"):
        return "no signal"
    if kind == "weak":   # scatter about a slope (claims.vet): no law, so no headline (Dr. Larsen, W065)
        return "scatter about a slope"
    if kind == "steady" and x not in ("", "time"):   # a time series by intent may hold steady; a sweep may not
        return "no dependence on %s" % x
    from ..analysis import spread_column   # (Priya's q_loaded_err's "slope -7.1 ± 1.6"); a sigma_x or an X_noise,
    if spread_column(table_key(t)):        # which only the run's columns tell, results_tables marks excluded
        return SPREAD_WHY
    return ""


def quantities(t: Table) -> List[str]:
    """The names a results table's numbers go by in its run's issues: the reading it is of (table_key: lockin.X, a
    kept fit's y) and the name it is shown by (R_xx, the reading its measurement chain names)."""
    shown = t.title.split(" vs ")[0].split(" (")[0].strip() if not t.kept else ""
    return list(dict.fromkeys(q for q in (table_key(t), shown) if q))


ABOUT = re.compile(r"([\w.]+)(?: \(([^()]*)\))?:")   # an issue's reading, and the row of a map it is of


def row_of(t: Table) -> str:
    """The row of a map a kept fit is of, by the name fit_run gives a row's fit ("pwr @ vna.power = -20 dBm"); ""
    for a fit of the whole run."""
    return t.kept.split(" @ ", 1)[1] if t.kept and " @ " in t.kept else ""


def questioned(issues: Sequence[str], used: Sequence[str], quantity: Union[str, Sequence[str]],
               row: str = "") -> bool:
    """Whether a run's own issues question a result of this quantity (or any of these names of it: quantities): one
    about it ("lockin.X: the peak reaches the edge of the sweep", "R_xx: ..."), or one about no reading in particular
    that names its instrument's settings ("settle 0 s is under 5 × lockin.tc": every reading lags). An issue about
    another reading ("counter.rate: a possible dip", "vna.S21_phase (vna.power = -40 dBm): ...") or an imported file
    ("scan1.csv: ...") questions nothing else; one about a row of a map ("vna.S21 (P = -80): ...") nothing of another
    row (row: the result's; a phase row's edge barred Priya's whole power sweep, round 5). used: the instruments the
    run's plan names."""
    names = [quantity] if isinstance(quantity, str) else list(quantity)
    insts = {n.split(".")[0] for n in names if "." in n and n.split(".")[0] in used}
    mine = re.compile(r"(?<![\w.])(%s)\.\w" % "|".join(re.escape(i) for i in sorted(insts))) if insts else None
    for issue in issues:
        about = ABOUT.match(issue)
        if about and about.group(1) in names:
            if row and about.group(2) and about.group(2) != row:
                continue
            return True
        if about and "." in about.group(1):
            continue
        if mine is not None and mine.search(issue):
            return True
    return False


def run_headlines(tables: Sequence[Table], guards: Sequence[str] = (), settling: Sequence[str] = (),
                  status: str = "done", flag: str = "", issues: Sequence[str] = (),
                  used: Sequence[str] = ()) -> List[Tuple[str, str, str, float]]:
    """The numbers of a run that may head a report, a device or master report, a scan report's key numbers or the
    digest, the main ones first (weighed), decided here for all of them: none of a run that didn't finish (stopped,
    tripped, declined, failed: preliminary) or that a person flagged bad or to check, and none its own issues question
    (questioned, by the reading a table is of and the name it is shown by: R_xx, a chain's lockin.X, and a kept fit of
    a reading whose points lag headed while the automatic centre of the same points was left out). Mei's device report
    headed a dead sweep's '300 ± 400 pV mean', Tomás's a held field's '-874 mT mean', Okafor's a curvature against a
    file's clock, Priya's master report an error column's slope (round 3)."""
    return [p[:4] for p in headline_picks(tables, guards, settling, status, flag, issues, used)]


def headline_picks(tables: Sequence[Table], guards: Sequence[str] = (), settling: Sequence[str] = (),
                   status: str = "done", flag: str = "", issues: Sequence[str] = (),
                   used: Sequence[str] = ()) -> List[Tuple[str, str, str, float, Table]]:
    """run_headlines, each with the table it is from: what a device report follows across scans (its trends) and
    compares across devices takes these, never a run's results unchosen (an error column's slope and a read-back's
    '0 T' filled the master report's Devices compared)."""
    if status != "done" or flag in ("bad", "check"):
        return []
    return [p for p in _weighed(tables, guards, settling)
            if not questioned(issues, used, quantities(p[4]), row_of(p[4]))]


def key_result(heads: Sequence[Tuple[str, str, str, float]], assessment: str, ended: str = "", flag: str = "") -> str:
    """A run's key result in one line, for a report's runs table and the device and master reports' indexes alike:
    its headline number (run_headlines), with what its fit warns of after it ("mobility 5590 ± 70 cm²/(V·s) (the fit
    warns: ...)"); else, or where its only number is a guard's or a read-back's, its assessment's first sentence (a
    stopped run's says where it stopped), after the flag a person set on it ("flagged bad: ..."); else why it ended.
    The runs table once gave a flagged run's centre as its key result, which its device's index left out."""
    said = assessment.split(". ")[0].rstrip(".") if assessment else ""
    if heads and (heads[0][3] >= 0 or not said):
        name, _, warns = heads[0][1].partition(" (the fit warns: ")
        return "%s %s%s" % (name, heads[0][0], " (the fit warns: " + warns if warns else "")
    flagged = "flagged %s: " % flag if flag in ("bad", "check") else ""
    return flagged + (said or ended) if said or ended else flagged.rstrip(": ")


def picks(tables: Sequence[Table], guards: Sequence[str] = (),
          settling: Sequence[str] = ()) -> List[Tuple[str, str, str]]:
    """A run's key numbers as (value, name, quantity), the main ones first: each fitted quantity's first result (a
    centre, a slope), then their others; a steady signal gives its mean, one with no signal above its noise nothing.
    Only the run's own fits, one curve each: an accepted fit's first, then the most telling curve's (as the
    assessment leads); never a read-back's tracking of its set value, nor a lock-in's Y beside its X (Tomás's '-0.222
    fT largest difference from the set value' and Mei's lockin.Y centre led reports: 2026-12-22). A parabola's
    change across the sweep leads its vertex (+108 % at 2 T, not the 9.691 µV minimum: Adeyemi). guards: the readings
    the run guarded on (meta "guards": a gate's leakage) or that read back what it set, left out unless nothing else
    has results (Mei's smu.I slope came second, after the Dirac peak's centre: review, 2026-12-22). settling: the
    read-backs of settings it held that were still settling (the analysis' unsettled), left out always (a gate test's
    key result was its cooling thermometer's '1/e over 1.44 V' beside the leakage's step). A fit whose R² is below
    POOR leads after the others, a steady level's too (Kenji's quadrature slope at R² 0.12)."""
    return [p[:3] for p in weighed(tables, guards, settling)]


def table_kind(t: Table) -> Tuple[str, str, bool]:
    """A results table's quantity, the analysis' kind of curve and whether it is the accepted fit, by its title
    ("lockin.X vs smu.V (peak), the accepted fit")."""
    m = _TITLE.match(t.title)
    return (m.group("y"), m.group("kind"), bool(m.group("accepted"))) if m else (t.title.split(" (")[0], "", False)


def table_weight(t: Table) -> float:
    """How telling a results table's values are: ACCEPTED for an accepted fit's, KEPT for a fit someone kept with the
    run (KEPT_WARNED where the fit itself warns), its kind's LEADS (3 a line's centre, 2 a time constant, 1 a slope), 0
    for a steady level, -0.5 for a poor fit's (R² below POOR)."""
    if t.accepted or table_kind(t)[2]:
        return ACCEPTED
    if t.kept:   # one its own fit warns of weighs below a clean automatic result (Priya's noisy one-row fit, Mei's
        return KEPT_WARNED if t.warnings else KEPT   # graphene fit that misses the shape headed: round 4)
    return -0.5 if t.r2 is not None and t.r2 < POOR else LEADS.get(table_kind(t)[1], 0)


def table_key(t: Table) -> str:
    """The reading a results table is of: by the reading, never its chain's name (titled R_xx, a lock-in's X let its Y
    lead again: review)."""
    return t.key or table_kind(t)[0]


def own_results(t: Table) -> bool:
    """A table of the run's own analysis that found something: not a kept fit's, nor a curve of no signal or a
    read-back's tracking."""
    return not t.kept and not t.title.startswith(("Kept fit", "Other fits")) and \
        table_kind(t)[1] not in ("flat", "tracking", "none")


def weighed(tables: Sequence[Table], guards: Sequence[str] = (),
            settling: Sequence[str] = ()) -> List[Tuple[str, str, str, float]]:
    """picks, each with how telling it is (table_weight), GUARDED for a guard's or a read-back's (only where nothing
    else has results), and never a settling read-back's nor a table not_a_headline rules out. A fit someone kept with
    the run gives its main parameter (lead) and leads the automatic results, its warning beside its name (Mei's
    graphene fit's 'the model misses part of the shape', and an accepted fit_run fit's alike). A report of several
    runs leads with the heaviest (pdf.key_numbers)."""
    return [p[:4] for p in _weighed(tables, guards, settling)]


def _weighed(tables: Sequence[Table], guards: Sequence[str] = (),
             settling: Sequence[str] = ()) -> List[Tuple[str, str, str, float, Table]]:
    """weighed, each with the table it is from (run_headlines asks of it whether the run's issues question it)."""
    own = [t for t in tables if [h.lower() for h in t.header[:2]] == ["quantity", "value"]
           and (own_results(t) or t.kept) and not not_a_headline(t) and table_key(t) not in settling]
    ys = {table_key(t) for t in own if not t.kept}
    own = [t for t in own if t.kept or not (table_key(t).endswith(".Y") and table_key(t)[:-1] + "X" in ys)]
    unguarded = [t for t in own if t.kept or table_key(t) not in guards]
    fallback = not unguarded   # a leakage test's own result is its guard's
    own = unguarded or own
    own.sort(key=lambda t: -table_weight(t))   # stable: the analysis' order otherwise
    firsts: List[Tuple[str, str, str, float, Table]] = []
    rest: List[Tuple[str, str, str, float, Table]] = []
    for t in own:
        w = GUARDED if fallback else table_weight(t)
        rows = [r for r in t.rows if len(r) > 1 and r[1] not in ("", "-")]
        said = "; ".join(dict.fromkeys(warned(x) for x in t.warnings[:2]))   # what its fit warns of, beside it
        warns = " (the fit warns: %s)" % said if said else ""
        if t.kept:   # its main parameter alone, with what the fit warns of
            row = next((r for r in rows if r[0] == t.lead), None) or \
                next((r for r in rows if r[0] not in KEPT_ROWS and not r[1].endswith("(held)")), None)
            if row is not None:
                firsts.append((row[1], row[0] + warns, "kept fit “%s”" % t.kept, w, t))
            continue
        quantity = t.title.split(" vs ")[0].split(" (")[0].strip()
        if table_kind(t)[1] == "quadratic":
            rows.sort(key=lambda r: not str(r[0]).startswith("change at "))
        main = [r for r in rows if r[0] not in SECONDARY and r[0] not in ("warning", CAVEAT)] or \
            [r for r in rows if r[0] == "mean"]
        if main:
            firsts.append((main[0][1], main[0][0] + warns, quantity, w, t))
            rest += [(r[1], r[0], quantity, w, t) for r in main[1:]]
    return firsts + rest
