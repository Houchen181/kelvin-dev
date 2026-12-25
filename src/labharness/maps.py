"""A 2-D sweep as a map: its grid, the heat map and cuts its report leads with, its peak as the headline, and a gridded
export (NetCDF, or a CSV grid with a JSON sidecar of its coordinates and settings).

Sofia's gate x field map read 'background (median) 3.13 µV' as its key result, and its report overlaid 8 of its 11
field rows as lines, leaving out B = 0 and the 0.6 T row she had fitted (round 6, F023, F143). Every surface takes the
map from here: Collector.run (report_charts), the PDF and PowerPoint writers (draw), the analysis (peak_results) and
export_run (export_grid)."""
from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .reports.chart import PALETTE, Chart, Series, scale_of, tick_labels, ticks

Grid = Tuple[List[float], List[float], List[List[Optional[float]]]]
MAX_CELLS = (120, 80)   # columns, rows drawn: a finer map is averaged into this many cells
MAX_CUTS = 6
# viridis at nine stops: perceptually even, readable in grey
VIRIDIS = ["440154", "472d7b", "3b528b", "2c728e", "21918c", "28ae80", "5ec962", "addc30", "fde725"]


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def grid(rows: Sequence[Dict[str, Any]], x_key: str, y_key: str, z_key: str) -> Grid:
    """The map's grid: the inner axis's values (xs), the outer's (ys), both sorted, and z by row of y then x (None
    where no point has a number; a point measured twice is averaged)."""
    xs = sorted({float(r[x_key]) for r in rows if _num(r.get(x_key))})
    ys = sorted({float(r[y_key]) for r in rows if _num(r.get(y_key))})
    xi = {x: i for i, x in enumerate(xs)}
    yi = {y: i for i, y in enumerate(ys)}
    acc: Dict[Tuple[int, int], List[float]] = {}
    for r in rows:
        x, y, z = r.get(x_key), r.get(y_key), r.get(z_key)
        if _num(x) and _num(y) and _num(z):
            acc.setdefault((yi[float(y)], xi[float(x)]), []).append(float(z))
    z_grid: List[List[Optional[float]]] = [[None] * len(xs) for _ in ys]
    for (j, i), vals in acc.items():
        z_grid[j][i] = sum(vals) / len(vals)
    return xs, ys, z_grid


def is_grid(xs: Sequence[float], ys: Sequence[float], z: Sequence[Sequence[Optional[float]]]) -> bool:
    """Whether it is a map worth drawing as one: at least 3 x 3, and most cells measured."""
    filled = sum(v is not None for row in z for v in row)
    return len(xs) >= 3 and len(ys) >= 3 and filled >= 0.5 * len(xs) * len(ys)


@dataclass
class MapChart(Chart):
    """A heat map: z (title, in y_unit) over the inner axis (x) and the outer (y_axis, in y_axis_unit), with a colour
    bar. Its series are its cuts, which a writer that draws no maps draws instead (a device report's first plot)."""
    xs: List[float] = field(default_factory=list)
    ys: List[float] = field(default_factory=list)
    z: List[List[Optional[float]]] = field(default_factory=list)
    y_axis: str = ""
    y_axis_unit: str = ""


def peak(xs: Sequence[float], ys: Sequence[float], z: Sequence[Sequence[Optional[float]]],
         sign: float = 0.0) -> Optional[Tuple[float, float, float, float]]:
    """The map's extreme (x, y, z, sign): its largest value, or its lowest where that stands further from the median
    (a dip); sign forces one."""
    vals = sorted(v for row in z for v in row if v is not None)
    if not vals:
        return None
    med = vals[len(vals) // 2]
    if not sign:
        sign = 1.0 if vals[-1] - med >= med - vals[0] else -1.0
    best = None
    for j, row in enumerate(z):
        for i, v in enumerate(row):
            if v is not None and (best is None or sign * v > sign * best[2]):
                best = (xs[i], ys[j], v, sign)
    return best


def extreme_word(xs: Sequence[float], x: float, sign: float) -> str:
    """'peak' (a dip: 'dip') where the extreme is inside the inner axis's range; 'largest' ('lowest') at its edge,
    where it is no peak."""
    inside = len(xs) > 2 and xs[0] < x < xs[-1]
    return ("peak" if sign > 0 else "dip") if inside else ("largest" if sign > 0 else "lowest")


def zero_of(ys: Sequence[float]) -> Optional[float]:
    """The outer axis's zero (B = 0), where the map has it."""
    span = (max(ys) - min(ys)) if ys else 0.0
    return next((y for y in ys if abs(y) <= 1e-9 * max(span, 1e-30)), None)


def peak_results(outs: Sequence[float], ins: Sequence[float], z: Any, x_axis: Dict[str, str],
                 y_axis: Dict[str, str], measure: Dict[str, str]) -> List[Dict[str, Any]]:
    """The physics of a map, to head its results (before its median): its peak's place along each axis and its value,
    and, where the outer axis is a field through zero, the change from zero field at the peak's column (MR)."""
    from .analysis import _fmt_pm, _numeric
    xs, ys = [float(v) for v in ins], [float(v) for v in outs]
    rows = [[float(v) if _num(float(v)) else None for v in row] for row in z]
    p = peak(xs, ys, rows)
    if p is None:
        return []
    x, y, value, sign = p
    word = extreme_word(xs, x, sign)
    xu, yu, zu = x_axis.get("unit", ""), y_axis.get("unit", ""), measure.get("unit", "")

    def res(name: str, v: float, unit: str) -> Dict[str, Any]:
        return {"name": name, "value": _fmt_pm(v, None, unit), **_numeric(v, None, unit)}
    out = [res(word, value, zu), res("%s at %s" % (word, x_axis["key"]), x, xu),
           res("%s at %s" % (word, y_axis["key"]), y, yu)]
    zero = zero_of(ys)
    if zero is not None and yu == "T" and word in ("peak", "dip"):   # its MR at the peak's column, to the largest |B|
        col = xs.index(x)
        at0 = rows[ys.index(zero)][col]
        far = max((yy for yy in ys if rows[ys.index(yy)][col] is not None), key=abs, default=None)
        if at0 and far is not None and far != zero:
            out.append(res("change from zero field at %s = %s" % (y_axis["key"], _fmt_pm(far, None, yu)),
                           100.0 * (rows[ys.index(far)][col] / at0 - 1.0), "%"))
    return out


# ------------------------------------------------------------------ the report's charts

def _where_value(where: str, key: str) -> Optional[float]:
    """The value a fit's window pins an axis to ('magnet.B == 0.6' -> 0.6)."""
    m = re.search(r"%s\s*==\s*([-+0-9.eE]+)" % re.escape(key), where or "")
    try:
        return float(m.group(1)) if m else None
    except ValueError:
        return None


def fitted_rows(folder: Optional[Path], key: str) -> Dict[float, str]:
    """The rows of the outer axis someone fitted (fit_run with where 'key == value'): {value: the fit's name}."""
    if folder is None:
        return {}
    try:
        from . import fitting
        kept = fitting.stored(folder)
    except Exception:   # no h5py, or the file is busy: the cuts go on without them
        return {}
    out: Dict[float, str] = {}
    for f in kept:
        v = _where_value(str((f.get("spec") or {}).get("where") or ""), key)
        if v is not None:
            out.setdefault(v, str(f.get("name") or "a fit"))
    return out


def cut_rows(ys: Sequence[float], fitted: Dict[float, str], at_peak: Optional[float]) -> List[Tuple[float, str]]:
    """The rows to cut the map at, each with why: zero, the rows fitted, the peak's, the two ends."""
    span = max(ys) - min(ys) if ys else 0.0

    def nearest(v: float) -> Optional[float]:
        best = min(ys, key=lambda y: abs(y - v)) if ys else None
        return best if best is not None and abs(best - v) <= 1e-6 * max(span, 1e-30) + 1e-12 else None
    picks: Dict[float, List[str]] = {}
    zero = zero_of(ys)
    if zero is not None:
        picks.setdefault(zero, []).append("zero")
    for v, name in fitted.items():
        y = nearest(v)
        if y is not None:
            picks.setdefault(y, []).append("fitted: %s" % name)
    if at_peak is not None:
        picks.setdefault(at_peak, []).append("the peak's")
    for y in (ys[0], ys[-1]):
        picks.setdefault(y, []).append("an end")
    order = sorted(picks, key=lambda y: (0 if "zero" in picks[y] else 1 if any(w.startswith("fitted") for w in
                                                                            picks[y]) else 2, y))
    return [(y, ", ".join(picks[y])) for y in sorted(order[:MAX_CUTS])]


def map_charts(rows: Sequence[Dict[str, Any]], inner: Dict[str, Any], outer: Dict[str, Any], m: Dict[str, Any],
               analysis: Dict[str, Any], folder: Optional[Path] = None) -> List[Chart]:
    """The heat map of reading m over the two swept axes, then its cuts at the rows that matter (cut_rows), each with
    the analysis's fit of that row where it has one. [] where it is no map."""
    from .analysis import axis_label, axis_labels
    from .cards import num
    xs, ys, z = grid(rows, inner["key"], outer["key"], m["key"])
    if not is_grid(xs, ys, z):
        return []
    p = peak(xs, ys, z)
    unit_x, unit_y, unit_z = inner.get("unit", ""), outer.get("unit", ""), m.get("unit", "")
    said = ""
    if p is not None:
        f_x, u_x = scale_of([p[0]], unit_x)
        f_y, u_y = scale_of([p[1]], unit_y)
        f_z, u_z = scale_of([p[2]], unit_z)
        said = "%s %s %s at %s = %s %s, %s = %s %s." % (
            extreme_word(xs, p[0], p[3]).capitalize(), num(p[2] / f_z), u_z, inner["key"], num(p[0] / f_x), u_x,
            outer["key"], num(p[1] / f_y), u_y)
    picks = cut_rows(ys, fitted_rows(folder, outer["key"]), p[1] if p else None)
    labels = axis_labels(list(rows), outer)
    fits = [s for s in analysis.get("series") or [] if s.get("y") == m["key"] and s.get("fit") and
            (s["fit"] or {}).get("x")]
    series: List[Series] = []
    for k, (y, why) in enumerate(picks):
        j = ys.index(y)
        name = axis_label(outer, y, labels)
        color = PALETTE[k % len(PALETTE)]
        series.append(Series("%s (%s)" % (name, why), list(xs), list(z[j]), color=color))
        fit = next((s for s in fits if s.get("group") == name), None)
        if fit:
            series.append(Series("fit", fit["fit"]["x"], fit["fit"]["y"], fit=True, color=color))
    at = ", ".join(axis_label(outer, y, labels).split(" = ")[-1] for y, _ in picks)
    heat = MapChart(m["key"], inner["key"], unit_x, unit_z, series, "Colour: %s. %s" % (m["key"], said), said,
                    reading=m["key"], xs=xs, ys=ys, z=z, y_axis=outer["key"], y_axis_unit=unit_y)
    cuts = Chart("%s cuts" % m["key"], inner["key"], unit_x, unit_z, series,
                 "Cuts of the map at %s = %s." % (outer["key"], at), y_key=m["key"], reading=m["key"])
    return [heat, cuts]


def report_charts(rows: Sequence[Dict[str, Any]], cols: Optional[Dict[str, Any]], analysis: Dict[str, Any],
                  charts: List[Chart], folder: Optional[Path] = None, reading: str = "") -> List[Chart]:
    """A run's report charts, led by its map where it swept two axes, more rows than the report overlays as lines
    (Collector.run's one hook): the heat map of its main reading (reading: its headline's, else the first chart's) and
    its cuts, in place of that reading's rows. Any other run's charts come back as they were: a few rows are drawn
    every one, with its fit."""
    from .reports.collect import MAX_GROUPS
    if not cols or not rows:
        return charts
    axes = [a for a in cols.get("axes") or [] if a.get("kind") != "repeat"]
    scalars = [m for m in cols.get("measures") or [] if m.get("kind") not in ("trace", "image")]
    if len(axes) != 2 or not scalars:
        return charts
    if len({r.get(axes[0]["key"]) for r in rows if _num(r.get(axes[0]["key"]))}) <= MAX_GROUPS:
        return charts
    by_key = {m["key"]: m for m in scalars}
    first = next((c.reading for c in charts if c.reading in by_key), "")
    m = by_key.get(reading) or by_key.get(first)
    if m is None:
        return charts
    try:
        lead = map_charts(rows, axes[1], axes[0], m, analysis, folder)
    except Exception:   # a map that can't be drawn never loses the report
        return charts
    if not lead:
        return charts
    rest = [c for c in charts if not (c.reading == m["key"] and c.x_key == axes[1]["key"] and
                                      not c.title.startswith("Kept fit"))]
    return lead + rest


# ------------------------------------------------------------------ drawing it (PDF and PowerPoint alike)

def colour(t: float) -> str:
    """viridis at t in [0, 1], as hex."""
    t = min(1.0, max(0.0, t)) * (len(VIRIDIS) - 1)
    i = min(int(t), len(VIRIDIS) - 2)
    f = t - i
    a, b = VIRIDIS[i], VIRIDIS[i + 1]
    return "".join("%02x" % round(int(a[k:k + 2], 16) * (1 - f) + int(b[k:k + 2], 16) * f) for k in (0, 2, 4))


def _binned(xs: List[float], ys: List[float], z: List[List[Optional[float]]]) -> Grid:
    """The grid averaged down to MAX_CELLS where finer."""
    def groups(n: int, most: int) -> List[List[int]]:
        k = max(1, math.ceil(n / most))
        return [list(range(i, min(n, i + k))) for i in range(0, n, k)]
    gx, gy = groups(len(xs), MAX_CELLS[0]), groups(len(ys), MAX_CELLS[1])
    if len(gx) == len(xs) and len(gy) == len(ys):
        return xs, ys, z
    out: List[List[Optional[float]]] = []
    for rj in gy:
        row: List[Optional[float]] = []
        for ci in gx:
            vals = [z[j][i] for j in rj for i in ci if z[j][i] is not None]
            row.append(sum(vals) / len(vals) if vals else None)
        out.append(row)
    return ([sum(xs[i] for i in g) / len(g) for g in gx], [sum(ys[j] for j in g) / len(g) for g in gy], out)


def _edges(v: List[float]) -> List[float]:
    if len(v) == 1:
        return [v[0] - 0.5, v[0] + 0.5]
    mids = [(a + b) / 2 for a, b in zip(v, v[1:])]
    return [v[0] - (mids[0] - v[0])] + mids + [v[-1] + (v[-1] - mids[-1])]


def draw(chart: MapChart, x0: float, y0: float, w: float, ph: float,
         rect: Callable[[float, float, float, float, str], None],
         text: Callable[[float, float, str, str, bool], None],
         line: Callable[[float, float, float, float, str], None],
         measure: Callable[[str], float], ink: str = "5f6b78") -> float:
    """The heat map at (x0, y0), w wide, the plot ph high, with tick labels, axis names and a colour bar on the right;
    returns its height. rect(x, y, w, h, fill), text(x, baseline, s, align, up), line(x1, y1, x2, y2, colour)."""
    xs, ys, z = _binned(chart.xs, chart.ys, chart.z)
    vals = [v for row in z for v in row if v is not None]
    lo, hi = (min(vals), max(vals)) if vals else (0.0, 1.0)
    if hi == lo:
        hi = lo + 1.0
    xe, ye = _edges(xs), _edges(ys)
    xt = [v for v in ticks(xe[0], xe[-1]) if xe[0] <= v <= xe[-1]]
    yt = [v for v in ticks(ye[0], ye[-1]) if ye[0] <= v <= ye[-1]]
    zt = [v for v in ticks(lo, hi) if lo <= v <= hi]
    fx, ux = scale_of(xt or [xe[0], xe[-1]], chart.x_unit)
    fy, uy = scale_of(yt or [ye[0], ye[-1]], chart.y_axis_unit)
    fz, uz = scale_of(zt or [lo, hi], chart.y_unit)
    yl, zl, xl = tick_labels(yt, fy), tick_labels(zt, fz), tick_labels(xt, fx)
    left = x0 + 16 + max([measure(t) for t in yl] or [0.0]) + 6
    bar_w = 9.0
    right = x0 + w - 14 - bar_w - max([measure(t) for t in zl] or [0.0]) - 8
    top, base = y0 + 6, y0 + 6 + ph

    def sx(v: float) -> float:
        return left + (v - xe[0]) / (xe[-1] - xe[0]) * (right - left)

    def sy(v: float) -> float:
        return base - (v - ye[0]) / (ye[-1] - ye[0]) * ph
    for j, row in enumerate(z):
        for i, v in enumerate(row):
            if v is not None:
                x1, x2, y1, y2 = sx(xe[i]), sx(xe[i + 1]), sy(ye[j + 1]), sy(ye[j])
                rect(x1, y1, x2 - x1 + 0.3, y2 - y1 + 0.3, colour((v - lo) / (hi - lo)))
    line(left, base, right, base, ink)
    line(left, top, left, base, ink)
    for v, s in zip(xt, xl):
        line(sx(v), base, sx(v), base + 3, ink)
        text(sx(v), base + 11.6, s, "center", False)
    for v, s in zip(yt, yl):
        line(left - 3, sy(v), left, sy(v), ink)
        text(left - 5, sy(v) + 2.9, s, "right", False)
    name = lambda k, u: "%s (%s)" % (k, u) if u else k   # noqa: E731
    text((left + right) / 2, base + 21.7, name(chart.x_key, ux), "center", False)
    text(x0 + 6.4, (top + base) / 2, name(chart.y_axis, uy), "center", True)
    bx = right + 10
    steps = 48
    for k in range(steps):   # the colour bar, low at the bottom
        rect(bx, base - (k + 1) * ph / steps, bar_w, ph / steps + 0.3, colour((k + 0.5) / steps))
    for v, s in zip(zt, zl):
        yy = base - (v - lo) / (hi - lo) * ph
        line(bx + bar_w, yy, bx + bar_w + 3, yy, ink)
        text(bx + bar_w + 5, yy + 2.9, s, "left", False)
    text(bx + bar_w / 2, top - 1.5, name(chart.title, uz) if len(name(chart.title, uz)) < 18 else uz or "",
         "center", False)
    return base + 27 - y0


def draw_pdf(c: Any, chart: MapChart, x0: float, y0: float, w: float, ph: float) -> float:
    """draw on a PDF page (reports.pdf.Canvas)."""
    from .reports import pdf as P
    return draw(chart, x0, y0, w, ph, lambda x, y, ww, hh, fill: c.rect(x, y, ww, hh, fill=fill),
                lambda x, y, s, align, up: c.text(x, y, s, P.TICK, P.SERIF, P.STONE, align, up=up),
                lambda a, b, cc, d, col: c.line(a, b, cc, d, P.STONE, 0.5),
                lambda s: P.measure(s, P.TICK, P.SERIF), P.STONE)


def draw_pptx(s: Any, chart: MapChart, x: float, y: float, w: float, h: float, font: float = 10) -> None:
    """draw on a slide (reports.pptx.Slide)."""
    from .reports.pptx import MUTED, measure
    s.text(x, y, w, font * 1.6, [[(chart.title, {"bold": True})]], font * 1.15, name="Plot title")

    def text(xx: float, yy: float, words: str, align: str, up: bool) -> None:
        width = measure(words, font) + font
        at = xx - width if align == "right" else xx - width / 2 if align == "center" else xx
        if up:
            at = xx - font
        s.text(at, yy - font, width, font * 1.4, [words], font, MUTED, name="Tick",
               align={"right": "r", "center": "ctr"}.get(align, "l"))
    draw(chart, x, y + font * 1.8, w, h - font * 6, lambda a, b, c, d, fill: s.rect(a, b, c, d, fill),
         text, lambda a, b, c, d, col: s.line(a, b, c, d, MUTED, 0.5), lambda t: measure(t, font), MUTED)


# ------------------------------------------------------------------ export

def export_grid(folder: Path, fmt: str = "netcdf") -> Tuple[List[Path], List[str]]:
    """A 2-D sweep's data on its grid, every reading a 2-D array over (outer, inner): fmt netcdf writes map.nc (by
    xarray where installed, else scipy's NetCDF 3 writer); grid, or netcdf with neither, writes map_<reading>.csv
    (rows the outer axis, columns the inner) and map.json (the coordinates, units and the settings after setup: the
    start's snapshot with the plan's setup applied). Returns (the files, notes). ValueError: the run is no map."""
    from . import rundata
    import yaml
    rec = rundata.load(Path(folder))
    cols = rec.columns or {}
    axes = [a for a in cols.get("axes") or [] if a.get("kind") != "repeat"]
    if len(axes) != 2:
        raise ValueError("a gridded file needs a run that swept two axes (this one swept %d)" % len(axes))
    outer, inner = axes[0], axes[1]
    scalars = [m for m in cols.get("measures") or [] if m.get("kind") not in ("trace", "image")]
    grids = {m["key"]: grid(rec.rows, inner["key"], outer["key"], m["key"]) for m in scalars}
    grids = {k: g for k, g in grids.items() if any(v is not None for row in g[2] for v in row)}
    if not grids:
        raise ValueError("the run has no readings with numbers to grid")
    xs = sorted({float(r[inner["key"]]) for r in rec.rows if _num(r.get(inner["key"]))})
    ys = sorted({float(r[outer["key"]]) for r in rec.rows if _num(r.get(outer["key"]))})
    try:
        plan = yaml.safe_load(rec.plan_text or "") or {}
    except yaml.YAMLError:
        plan = {}
    settings = dict(rec.snapshots.get("start") or {})
    settings.update({str(k): v for k, v in (plan.get("setup") or {}).items()})
    units = {m["key"]: m.get("unit", "") for m in scalars}
    meta = {"run": Path(folder).name, "dims": [outer["key"], inner["key"]],
            "coords": {outer["key"]: {"values": ys, "unit": outer.get("unit", "")},
                       inner["key"]: {"values": xs, "unit": inner.get("unit", "")}},
            "variables": {k: {"unit": units.get(k, ""), "file": "map_%s.csv" % _safe(k)} for k in grids},
            "settings_after_setup": _plain(settings),
            "settings_note": "the start's snapshot with the plan's setup applied"}
    notes: List[str] = []
    if (fmt or "").lower() in ("netcdf", "nc", "xarray", "cdf"):
        try:
            return [_netcdf(Path(folder), outer, inner, xs, ys, grids, units, meta)], notes
        except ImportError:
            notes.append("NetCDF needs xarray or scipy, which this Kelvin has neither of: a CSV grid and its JSON "
                         "coordinates instead")
    paths: List[Path] = []
    for k, (_, _, z) in grids.items():
        p = Path(folder) / ("map_%s.csv" % _safe(k))
        with open(p, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["%s \\ %s" % (outer["key"], inner["key"])] + [repr(x) for x in xs])
            for y, row in zip(ys, z):
                w.writerow([repr(y)] + ["" if v is None else repr(v) for v in row])
        paths.append(p)
    side = Path(folder) / "map.json"
    side.write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
    return paths + [side], notes


def _safe(key: str) -> str:
    return re.sub(r"[^\w.-]+", "_", key)


def _plain(d: Dict[str, Any]) -> Dict[str, Any]:
    return {str(k): (v if isinstance(v, (int, float, str, bool)) or v is None else str(v)) for k, v in d.items()}


def _netcdf(folder: Path, outer: Dict[str, Any], inner: Dict[str, Any], xs: List[float], ys: List[float],
            grids: Dict[str, Grid], units: Dict[str, str], meta: Dict[str, Any]) -> Path:
    import numpy as np
    path = folder / "map.nc"
    arrays = {k: np.array([[np.nan if v is None else v for v in row] for row in g[2]], dtype=float)
              for k, g in grids.items()}
    attrs = {"kelvin_run": meta["run"], "settings_after_setup": json.dumps(meta["settings_after_setup"],
                                                                           ensure_ascii=False),
             "settings_note": meta["settings_note"]}
    try:
        import xarray as xr
    except ImportError:
        xr = None
    if xr is not None:
        ds = xr.Dataset({k: ((outer["key"], inner["key"]), a, {"units": units.get(k, "")}) for k, a in arrays.items()},
                        coords={outer["key"]: (outer["key"], ys, {"units": outer.get("unit", "")}),
                                inner["key"]: (inner["key"], xs, {"units": inner.get("unit", "")})}, attrs=attrs)
        ds.to_netcdf(path)
        return path
    from scipy.io import netcdf_file   # NetCDF 3 classic, which xarray and netCDF4 open
    with netcdf_file(str(path), "w") as f:
        for k, attr in attrs.items():
            setattr(f, k, attr)
        for ax, vals in ((outer, ys), (inner, xs)):
            f.createDimension(ax["key"], len(vals))
            v = f.createVariable(ax["key"], "d", (ax["key"],))
            v[:] = np.asarray(vals, dtype=float)
            v.units = ax.get("unit", "")
        for k, a in arrays.items():
            v = f.createVariable(k, "d", (outer["key"], inner["key"]))
            v[:] = a
            v.units = units.get(k, "")
            v._FillValue = np.nan
    return path
