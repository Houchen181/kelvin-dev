"""Pictures for models that see: a run's plots, its 2-D maps and camera frames as PNG, so a model can judge a result
by eye (a peak's shape, noise, a jump, hysteresis, where a beam sits), as a physicist glances at a plot.

Kelvin draws them itself with NumPy, so the app needs no image or plotting library. The plots are the reports' own:
reports/chart.py lays them out and this module draws that layout into pixels, at three times the size and then
averaged down (smooth lines), its labels in DejaVu Sans from glyph pictures Kelvin brings (data/plotfont.json). Each picture comes with a caption that says
its numbers in words, for models that read only text and because the numbers, not the pixels, are the values."""
from __future__ import annotations

import math
import struct
import threading
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .reports.chart import AXIS, GRID, INK, MUTED, PALETTE, Chart, layout, scale_of, tick_labels, ticks, ticks_inside

SS = 3                  # drawn at three times the size, then averaged down
MAX_SIDE = 1024         # a frame's longest side in the picture
COLOR_NAMES = ["blue", "orange", "green", "yellow", "pink", "dark green", "purple", "red"]

# ------------------------------------------------------------------ PNG


def png(pixels: Any, dpi: Optional[float] = None) -> bytes:
    """A PNG of 8-bit pixels: rows x columns (gray) or rows x columns x 3 (RGB), a NumPy array. dpi: the pixels per
    inch it says (its pHYs), so a figure drawn for print opens at its size."""
    import numpy as np
    a = np.ascontiguousarray(pixels, dtype=np.uint8)
    h, w = a.shape[:2]
    rgb = a.ndim == 3
    raw = np.concatenate([np.zeros((h, 1), np.uint8), a.reshape(h, -1)], axis=1).tobytes()   # filter 0 per row

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    per_metre = int(round(dpi / 0.0254)) if dpi else 0
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2 if rgb else 0, 0, 0, 0))
            + (chunk(b"pHYs", struct.pack(">IIB", per_metre, per_metre, 1)) if per_metre else b"")
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def png_size(data: bytes) -> Tuple[int, int]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    return struct.unpack(">II", data[16:24])

# ------------------------------------------------------------------ the font: DejaVu Sans, anti-aliased


# the letters as pictures of DejaVu Sans, regular and bold (data/plotfont.json, from tools/make_plotfont.py), each
# drawn at its size by area, so a label is as smooth at 9 px as at 30, and no font library is needed
_SAME = {"μ": "µ", "\u00a0": " ", "\u2009": " ", "\u202f": " "}
_FACES: Dict[bool, Dict[str, Any]] = {}
_SIZED: Dict[Tuple[str, bool, int, int], Any] = {}
_EM = 64.0   # the glyphs' own size in pixels (the file says it)
_LOADING = threading.Lock()   # two chats' first plots at once: both faces are there before either is used


def _face(bold: bool = False) -> Dict[str, Any]:
    """{char: (advance, left, top, coverage 0..1)} at the glyphs' own size; left and top from the pen on the
    baseline."""
    global _EM
    with _LOADING:
        if not _FACES:
            import base64
            import json
            import numpy as np
            d = json.loads((Path(__file__).parent / "data" / "plotfont.json").read_text(encoding="utf-8"))
            faces = {}
            for b in (False, True):
                f = d["bold" if b else "regular"]
                blob = zlib.decompress(base64.b64decode(f["coverage"]))
                faces[b] = {c: (adv, left, top, np.frombuffer(blob, np.uint8, w * h, off).reshape(h, w)
                                / np.float32(255) if w * h else None) for c, adv, left, top, w, h, off in f["glyphs"]}
            _EM = float(d["em"])
            _FACES.update(faces)
    return _FACES[bold]


def _char(c: str, face: Dict[str, Any]) -> str:
    c = _SAME.get(c, c)
    return c if c in face else "?"


def measure(text: str, size: float, bold: bool = False) -> float:
    """The width of text in pixels at this size (size: the font's em, as in the SVG and the PDF)."""
    face = _face(bold)
    return sum(face[_char(c, face)][0] for c in str(text)) * size / _EM


def _area(n: int, scale: float, shift: float) -> Any:
    """Weights taking n glyph pixels onto the canvas at this scale, the glyph's edge `shift` canvas pixels in: a row
    per canvas pixel, the share of it each glyph pixel covers."""
    import numpy as np
    m = int(math.ceil(shift + n * scale)) + 1
    edges = (np.arange(m + 1) - shift) / scale   # the canvas pixels' edges, in glyph pixels
    src = np.arange(n)
    lo = np.maximum(edges[:-1, None], src[None, :])
    hi = np.minimum(edges[1:, None], src[None, :] + 1)
    return (np.clip(hi - lo, 0, None) * scale).astype(np.float32)


def _sized(c: str, bold: bool, px: float, quarter: int) -> Tuple[int, int, Any]:
    """A glyph's coverage on the canvas at an em of px canvas pixels, the pen a quarter-pixel into its pixel: (left,
    top, coverage) from the pen's pixel on the baseline; None for a blank."""
    key = (c, bold, int(round(px * 8)), quarter)
    got = _SIZED.get(key)   # one look: another thread may clear it between two
    if got is None:
        import numpy as np
        if len(_SIZED) > 20000:
            _SIZED.clear()
        _, left, top, cov = _face(bold)[c]
        s = px / _EM
        x, y = quarter / 4 + left * s, top * s
        ix, iy = math.floor(x), math.floor(y)
        a = None if cov is None else np.clip(_area(cov.shape[0], s, y - iy) @ cov @ _area(cov.shape[1], s, x - ix).T,
                                             0, 1)
        got = _SIZED[key] = (ix, iy, a)
    return got

# ------------------------------------------------------------------ drawing


def _rgb(color: str) -> Tuple[int, int, int]:
    color = color.lstrip("#")
    return int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16)


class Canvas:
    """Pixels at SS times the size of the picture; coordinates are in the picture's pixels."""

    def __init__(self, w: int, h: int, background: str = "ffffff"):
        import numpy as np
        self.np = np
        self.w, self.h = int(w), int(h)
        self.px = np.empty((self.h * SS, self.w * SS, 3), np.uint8)
        self.px[:] = _rgb(background)

    def _stamp(self, xs: Any, ys: Any, radius: float, color: str) -> None:
        """Discs of this radius (picture pixels) at these points (canvas pixels)."""
        np = self.np
        r = max(0.5, radius * SS)
        k = int(math.ceil(r))
        dy, dx = np.mgrid[-k:k + 1, -k:k + 1]
        inside = dx * dx + dy * dy <= r * r + 0.25
        dx, dy = dx[inside], dy[inside]
        xs, ys = np.rint(xs).astype(np.int64), np.rint(ys).astype(np.int64)
        step = max(1, 2_000_000 // dx.size)   # a few million pixels at a time: a long noisy trace's index arrays stay
        for i in range(0, len(xs), step):     # tens of MB, never GB
            xi = xs[i:i + step, None] + dx[None, :]
            yi = ys[i:i + step, None] + dy[None, :]
            ok = (xi >= 0) & (xi < self.px.shape[1]) & (yi >= 0) & (yi < self.px.shape[0])
            self.px[yi[ok], xi[ok]] = _rgb(color)

    def line(self, points: Sequence[Tuple[float, float]], color: str, width: float = 1.0,
             dashed: bool = False) -> None:
        np = self.np
        p = np.asarray(points, dtype=float) * SS
        if len(p) == 0:
            return
        if len(p) == 1:
            self._stamp(p[:, 0], p[:, 1], width / 2, color)
            return
        seg = np.diff(p, axis=0)
        lengths = np.hypot(seg[:, 0], seg[:, 1])
        n = np.maximum(1, np.ceil(lengths / 0.7).astype(np.int64))      # a sample every 0.7 canvas pixels
        if n.sum() > 4_000_000:   # a huge noisy trace: coarser samples rather than a stall
            n = np.maximum(1, (n * 4_000_000 // n.sum()))
        idx = np.repeat(np.arange(len(seg)), n)
        frac = (np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)) / np.repeat(n, n)
        xs = p[idx, 0] + seg[idx, 0] * frac
        ys = p[idx, 1] + seg[idx, 1] * frac
        xs, ys = np.append(xs, p[-1, 0]), np.append(ys, p[-1, 1])
        if dashed:
            along = np.append(np.cumsum(np.repeat(lengths / n, n)) - np.repeat(lengths / n, n), lengths.sum())
            keep = (along % (9.0 * SS)) < 5.5 * SS
            xs, ys = xs[keep], ys[keep]
        self._stamp(xs, ys, width / 2, color)

    def dots(self, points: Sequence[Tuple[float, float]], color: str, radius: float = 2.6) -> None:
        if points:
            p = self.np.asarray(points, dtype=float) * SS
            self._stamp(p[:, 0], p[:, 1], radius, color)

    def marks(self, points: Sequence[Tuple[float, float]], color: str, radius: float, shape: str = "o",
              hollow: bool = False, edge: float = 1.0) -> None:
        """Markers of a shape (o circle, s square, ^ v triangles, d diamond, x cross, + plus), filled or open (an
        outline edge wide), radius in picture pixels."""
        np = self.np
        if not points:
            return
        r = max(0.8, radius * SS)
        k = int(math.ceil(r * 1.3)) + 1
        dy, dx = np.mgrid[-k:k + 1, -k:k + 1].astype(float)

        def inside(rr: float) -> Any:
            if shape == "s":
                return (np.abs(dx) <= rr * 0.86) & (np.abs(dy) <= rr * 0.86)
            if shape in ("^", "v"):
                sy = dy if shape == "^" else -dy
                return (sy >= -rr * 1.1) & (sy <= rr * 0.65) & (np.abs(dx) <= (sy + rr * 1.1) * (1.0 / 1.75))
            if shape == "d":
                return np.abs(dx) / 0.9 + np.abs(dy) / 1.2 <= rr
            return dx * dx + dy * dy <= rr * rr + 0.25
        w = max(0.6, edge * SS / 2)
        if shape in ("x", "+"):
            a = r * (0.8 if shape == "x" else 1.1)
            if shape == "x":
                mask = ((np.abs(dx - dy) <= w * 1.4) | (np.abs(dx + dy) <= w * 1.4)) & (np.abs(dx) <= a) & \
                       (np.abs(dy) <= a)
            else:
                mask = ((np.abs(dx) <= w) & (np.abs(dy) <= a)) | ((np.abs(dy) <= w) & (np.abs(dx) <= a))
        else:
            mask = inside(r) & ~inside(r - 2 * w) if hollow else inside(r)
        p = np.asarray(points, dtype=float) * SS
        xs, ys = np.rint(p[:, 0]).astype(np.int64), np.rint(p[:, 1]).astype(np.int64)
        ox, oy = dx[mask].astype(np.int64), dy[mask].astype(np.int64)
        xi, yi = xs[:, None] + ox[None, :], ys[:, None] + oy[None, :]
        ok = (xi >= 0) & (xi < self.px.shape[1]) & (yi >= 0) & (yi < self.px.shape[0])
        self.px[yi[ok], xi[ok]] = _rgb(color)

    def text_up(self, x: float, y: float, text: str, size: float, color: str = INK, bold: bool = False) -> None:
        """Text turned to read upward, its baseline along the line x from y up (a y axis's title along it)."""
        np = self.np
        width = measure(text, size, bold)
        tw, th = int(math.ceil(width)) + 4, int(math.ceil(size * 1.4)) + 2
        tmp = Canvas(tw, th)
        tmp.text(2, size * 1.05, text, size, "000000", "left", bold)
        cover = 1.0 - tmp.px[..., 0].astype(np.float32) / 255.0   # how much of each pixel the text covers
        turned = np.rot90(cover)                                      # reads upward: its baseline on the right
        x0 = int(round((x - size * 1.05) * SS))                       # the baseline at x
        y0 = int(round((y - tw + 2) * SS))                            # its start at y
        H, W = self.px.shape[:2]
        cx0, cy0 = max(0, x0), max(0, y0)
        cx1, cy1 = min(W, x0 + turned.shape[1]), min(H, y0 + turned.shape[0])
        if cx1 > cx0 and cy1 > cy0:
            cov = turned[cy0 - y0:cy1 - y0, cx0 - x0:cx1 - x0, None]
            under = self.px[cy0:cy1, cx0:cx1].astype(np.float32)
            rgb = np.array(_rgb(color), np.float32)
            self.px[cy0:cy1, cx0:cx1] = np.rint(under + (rgb - under) * cov).astype(np.uint8)

    def rect(self, x: float, y: float, w: float, h: float, color: str) -> None:
        x0, y0 = int(round(x * SS)), int(round(y * SS))
        x1, y1 = int(round((x + w) * SS)), int(round((y + h) * SS))
        self.px[max(0, y0):max(0, y1), max(0, x0):max(0, x1)] = _rgb(color)

    def image(self, x: float, y: float, w: float, h: float, rgb: Any) -> None:
        """Place an RGB array into this box, scaled to fill it (nearest pixel: every cell stays a cell)."""
        np = self.np
        x0, y0 = int(round(x * SS)), int(round(y * SS))
        x1, y1 = int(round((x + w) * SS)), int(round((y + h) * SS))
        if x1 <= x0 or y1 <= y0:
            return
        rows = (np.arange(y1 - y0) * rgb.shape[0] // (y1 - y0)).clip(0, rgb.shape[0] - 1)
        cols = (np.arange(x1 - x0) * rgb.shape[1] // (x1 - x0)).clip(0, rgb.shape[1] - 1)
        self.px[y0:y1, x0:x1] = rgb[rows][:, cols]

    def text(self, x: float, y: float, text: str, size: float, color: str = INK, align: str = "left",
             bold: bool = False) -> None:
        """Text with its baseline at y; align left, center or right of x."""
        np = self.np
        text = str(text)
        face = _face(bold)
        px = size * SS   # the em in canvas pixels
        pen = x * SS - measure(text, size, bold) * SS * {"center": 0.5, "right": 1.0}.get(align, 0.0)
        base = int(round(y * SS))
        rgb = np.array(_rgb(color), np.float32)
        H, W = self.px.shape[:2]
        for c in text:
            c = _char(c, face)
            whole = math.floor(pen)
            ix, iy, a = _sized(c, bold, px, int((pen - whole) * 4))
            if a is not None:
                x0, y0 = whole + ix, base + iy
                cx0, cy0 = max(0, x0), max(0, y0)
                cx1, cy1 = min(W, x0 + a.shape[1]), min(H, y0 + a.shape[0])
                if cx1 > cx0 and cy1 > cy0:   # blended over what is there (a heat map, a grid line)
                    cov = a[cy0 - y0:cy1 - y0, cx0 - x0:cx1 - x0, None]
                    under = self.px[cy0:cy1, cx0:cx1].astype(np.float32)
                    self.px[cy0:cy1, cx0:cx1] = np.rint(under + (rgb - under) * cov).astype(np.uint8)
            pen += face[c][0] * px / _EM

    def png(self, dpi: Optional[float] = None) -> bytes:
        a = self.px.reshape(self.h, SS, self.w, SS, 3).mean(axis=(1, 3))
        return png(self.np.rint(a), dpi)

# ------------------------------------------------------------------ plots (the reports' layout, in pixels)


FONT = 14.0


def draw_chart(c: Canvas, chart: Chart, x0: float, y0: float, w: float, h: float) -> None:
    f = FONT
    c.text(x0, y0 + f * 1.15, layout(chart, w, h, measure, f).title, f * 1.1, INK, bold=True)
    y0, h = y0 + f * 0.8, h - f * 0.8   # this font's capitals are taller than the reports': room under the title
    geo = layout(chart, w, h, measure, f)
    left, top, pw, ph = geo.box
    for name, color, dashed, (lx, ly) in geo.legend:
        c.line([(x0 + lx, y0 + ly), (x0 + lx + f * 2.2, y0 + ly)], color, 2.0, dashed)
        c.text(x0 + lx + f * 2.7, y0 + ly + f * 0.4, name, f * 0.95, MUTED)
    for y, label in geo.y_ticks:
        c.line([(x0 + left, y0 + y), (x0 + left + pw, y0 + y)], GRID, 1.0)
        c.text(x0 + left - f * 0.5, y0 + y + f * 0.4, label, f, MUTED, align="right")
    c.line([(x0 + left, y0 + top + ph), (x0 + left + pw, y0 + top + ph)], AXIS, 1.0)
    for x, label in geo.x_ticks:
        c.line([(x0 + x, y0 + top + ph), (x0 + x, y0 + top + ph + f * 0.4)], AXIS, 1.0)
        c.text(x0 + x, y0 + top + ph + f * 1.6, label, f, MUTED, align="center")
    c.text(x0 + left + pw / 2, y0 + top + ph + f * 3.1, geo.x_label, f, MUTED, align="center")
    if geo.note:   # an axis's quantity too long to draw on it, in full (reports.chart.axis_names)
        c.text(x0, y0 + top + ph + f * 4.4, geo.note, f * 0.85, MUTED)
    for color, dashed, segments in geo.lines:
        for seg in segments:
            c.line([(x0 + x, y0 + y) for x, y in seg], color, 1.6 if dashed else 2.0, dashed)
    for color, pts in geo.markers:
        c.dots([(x0 + x, y0 + y) for x, y in pts], color)


def charts_png(charts: Sequence[Chart]) -> bytes:
    """One plot, two stacked, or a grid of two columns: each as the reports draw it."""
    charts = list(charts)[:6]
    if not charts:
        raise ValueError("nothing to plot")
    if len(charts) == 1:
        cols, cw, ch = 1, 960, 560
    elif len(charts) == 2:
        cols, cw, ch = 1, 960, 430
    else:
        cols, cw, ch = 2, 800, 470
    rows = -(-len(charts) // cols)
    pad = 24
    c = Canvas(cols * cw, rows * ch)
    for i, chart in enumerate(charts):
        r, k = divmod(i, cols)
        draw_chart(c, chart, k * cw + pad, r * ch + pad * 0.6, cw - 2 * pad, ch - pad * 1.4)
    return c.png()


def _range(values: Sequence[Any]) -> Tuple[Optional[float], Optional[float]]:
    v = [float(x) for x in values if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)]
    return (min(v), max(v)) if v else (None, None)


def _num(v: float, unit: str = "") -> str:
    from .cards import si
    try:
        return si(v, unit) if unit else "%.4g" % v
    except Exception:
        return "%.4g%s" % (v, " " + unit if unit else "")


def charts_caption(charts: Sequence[Chart]) -> str:
    """The plots in words: axes, ranges, series and their colors, as the picture shows them."""
    lines = []
    many = len(charts) > 1
    for n, ch in enumerate(charts, 1):
        where = ("Plot %d%s: " % (n, " (%s)" % _place(n, len(charts)) if many else "")) if many else "Plot: "
        data = [s for s in ch.series if not s.fit and not s.guide]   # a guard's limit or trip is no data (in red)
        xs = [x for s in data for x in s.xs]
        ys = [y for s in data for y in s.ys]
        (x0, x1), (y0, y1) = _range(xs), _range(ys)
        points = max((sum(1 for x in s.xs if x is not None) for s in data), default=0)   # not gaps
        text = "%s%s%s vs %s%s" % (where, ch.title, " (%s)" % ch.y_unit if ch.y_unit else "", ch.x_key,
                                   " (%s)" % ch.x_unit if ch.x_unit else "")
        if x0 is not None and y0 is not None:   # each range in one prefix, to the figures that tell its ends apart
            from .units import ends   # (Sam: "y from 12.5 mW to 12.5 mW")
            text += "; x from %s to %s, y from %s to %s" % (ends(x0, x1, ch.x_unit) + ends(y0, y1, ch.y_unit))
        real = data
        if len(real) > 1:
            colors = []
            k = 0
            for s in ch.series:
                if s.fit or s.guide:
                    continue
                name = COLOR_NAMES[PALETTE.index(s.color)] if s.color in PALETTE else COLOR_NAMES[k % len(PALETTE)]
                colors.append("%s %s" % (s.name, name))
                k += 1
            text += "; %d curves: %s" % (len(real), ", ".join(colors))
        text += "; %d points%s" % (points, " per curve" if len(real) > 1 else "")
        if ch.caption:
            text += ". " + ch.caption.rstrip(".")
        lines.append(text + ".")
    return "\n".join(lines)


def _place(n: int, total: int) -> str:
    if total == 2:
        return "top" if n == 1 else "bottom"
    r, k = divmod(n - 1, 2)
    return "row %d, %s" % (r + 1, "left" if k == 0 else "right")

# ------------------------------------------------------------------ maps (a measured value over two swept axes)


# a perceptually even dark-to-light scale (viridis' anchors): the color says the value, colorblind-safe
_MAP = ["440154", "482475", "414487", "355f8d", "2a788e", "21918c", "22a884", "44bf70", "7ad151", "bddf26", "fde725"]


def colormap(t: Any) -> Any:
    """Values 0..1 (NaN: gray) to RGB."""
    import numpy as np
    anchors = np.array([_rgb(c) for c in _MAP], dtype=float)
    t = np.asarray(t, dtype=float)
    bad = ~np.isfinite(t)
    pos = np.clip(np.nan_to_num(t), 0, 1) * (len(_MAP) - 1)
    i = np.minimum(pos.astype(int), len(_MAP) - 2)
    f = (pos - i)[..., None]
    out = anchors[i] * (1 - f) + anchors[i + 1] * f
    out[bad] = (200, 200, 200)
    return np.rint(out).astype(np.uint8)


def grid_of(rows: Sequence[Dict[str, Any]], outer: str, inner: str, key: str) -> Optional[Tuple[List[float], List[float], Any]]:
    """A run's points as a grid: outer values (rows), inner values (columns), the key's value at each (NaN if
    missing). None when the points do not form a grid of numbers. Values one float's rounding apart are one column;
    a ramp's readings stay as measured: binned, its way up and way down were one map to analyze_map and look_at, and
    a slow leg's points hid in the fast leg's cells, unsaid (review, 2026-12-22)."""
    found = grid_binned(rows, outer, inner, key, ramp=False)
    return found[:3] if found else None


def grid_binned(rows: Sequence[Dict[str, Any]], outer: str, inner: str, key: str, ramp: bool = True
                ) -> Optional[Tuple[List[float], List[float], Any, Optional[float]]]:
    """grid_of, and the step its inner values were put on (None: as measured). Values one float's rounding apart
    are one; and where the rows don't share their inner values once that is done (a ramp's field, read as it moved,
    never lands twice on the same number), they go onto one step, the median between one point and the next: a heat
    map of a field ramp at five gates was striped gray where nothing was missing (Tomás, 2026-12-22). ramp False:
    never onto a step (the caller has no caption to say it)."""
    import numpy as np
    def number(v: Any) -> Optional[float]:
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None
    cells = []
    for r in rows:
        o, i, z = number(r.get(outer)), number(r.get(inner)), number(r.get(key))
        if o is None or i is None:
            return None
        cells.append((o, i, z))
    same_o, same_i = _rounded([c[0] for c in cells]), _rounded([c[1] for c in cells])
    cells = [(same_o[o], same_i[i], z) for o, i, z in cells]
    outs, ins = sorted(set(same_o.values())), sorted(set(same_i.values()))
    if len(outs) < 2 or len(ins) < 2:
        return None
    step = _ramp_step(cells) if ramp else None
    if step is not None:   # bins of one step from the lowest, the empty ones kept: the columns stay evenly spaced
        lo = ins[0]
        k = {i: int(round((i - lo) / step)) for i in ins}
        ins = [lo + n * step for n in range(max(k.values()) + 1)]
        cells = [(o, ins[k[i]], z) for o, i, z in cells]
    oi, ii = {v: n for n, v in enumerate(outs)}, {v: n for n, v in enumerate(ins)}
    z = np.full((len(outs), len(ins)), np.nan)
    for o, i, v in cells:   # a repeated point keeps its latest value
        if v is not None:
            z[oi[o], ii[i]] = v
    return outs, ins, z, step


def _rounded(values: Sequence[float]) -> Dict[float, float]:
    """Each value, as the first of those a float's rounding apart from it (0.0333333333333 and 0.0333333333334): apart
    by its own size, not a billionth of the axis' span, which made 1, 1.26, 1.58 and 2 mHz one column of a sweep to
    1 MHz. Near 0, by a far smaller part of the span: a ramp back to 0 T read 0, 1.3e-14 and 1.9e-14 T."""
    ordered = sorted(set(values))
    floor = 1e-12 * ((ordered[-1] - ordered[0]) if ordered else 0.0)
    out: Dict[float, float] = {}
    first = None
    for v in ordered:
        if first is None or v - first > max(1e-9 * max(abs(v), abs(first)), floor):
            first = v
        out[v] = first
    return out


MAX_BINS = 2000   # a step this fine against the span is no sweep's: the points stay as they are


def _ramp_step(cells: Sequence[Tuple[float, float, Any]]) -> Optional[float]:
    """The step to put a grid's inner values on, where its rows don't share them; None where every row's values are
    among the fullest row's (a stepped sweep, a run cut short), as measured."""
    by_row: Dict[float, List[float]] = {}
    for o, i, _ in cells:
        by_row.setdefault(o, []).append(i)
    every = {i for _, i, _ in cells}
    if len(every) <= max(len(set(v)) for v in by_row.values()):
        return None
    steps = sorted(abs(b - a) for v in by_row.values() for a, b in zip(v, v[1:]) if b != a)
    if not steps:
        return None
    step = steps[len(steps) // 2]
    return step if step > 0 and (max(every) - min(every)) / step <= MAX_BINS else None


def map_png(title: str, outs: Sequence[float], ins: Sequence[float], z: Any, x_key: str, x_unit: str, y_key: str,
            y_unit: str, z_unit: str) -> bytes:
    """The value as color over the inner axis (horizontal) and the outer axis (vertical, increasing upward)."""
    import numpy as np
    W, H = 960, 640
    f = FONT
    c = Canvas(W, H)
    finite = z[np.isfinite(z)]
    lo, hi = (float(finite.min()), float(finite.max())) if finite.size else (0.0, 1.0)
    span = hi - lo or 1.0
    xt = [v for v in ticks(min(ins), max(ins)) if min(ins) <= v <= max(ins)]
    yt = [v for v in ticks(min(outs), max(outs)) if min(outs) <= v <= max(outs)]
    xf, xs_unit = scale_of(xt or list(ins), x_unit)
    yf, ys_unit = scale_of(yt or list(outs), y_unit)
    zf, zs_unit = scale_of([lo, hi], z_unit)
    ylabels = tick_labels(yt, yf) if len(yt) > 1 else ["%g" % (v / yf) for v in yt]
    xlabels = tick_labels(xt, xf) if len(xt) > 1 else ["%g" % (v / xf) for v in xt]
    left = max([measure(t, f) for t in ylabels] + [0]) + f * 1.2 + 24
    top, bottom, right = f * 4.4, f * 4.0, 150
    pw, ph = W - left - right, H - top - bottom
    c.text(8, f * 1.5, "%s%s" % (title, " (%s)" % zs_unit if zs_unit else ""), f * 1.1, INK, bold=True)
    rgb = colormap((z - lo) / span)[::-1]   # the outer axis grows upward
    c.image(left, top, pw, ph, rgb)
    x_lo, x_hi = min(ins), max(ins)
    y_lo, y_hi = min(outs), max(outs)
    for v, lab in zip(xt, xlabels):
        x = left + (v - x_lo) / ((x_hi - x_lo) or 1) * pw
        c.line([(x, top + ph), (x, top + ph + f * 0.4)], AXIS, 1.0)
        c.text(x, top + ph + f * 1.6, lab, f, MUTED, align="center")
    for v, lab in zip(yt, ylabels):
        y = top + ph - (v - y_lo) / ((y_hi - y_lo) or 1) * ph
        c.line([(left - f * 0.4, y), (left, y)], AXIS, 1.0)
        c.text(left - f * 0.6, y + f * 0.4, lab, f, MUTED, align="right")
    c.text(left + pw / 2, top + ph + f * 3.2, "%s%s" % (x_key, " (%s)" % xs_unit if xs_unit else ""), f, MUTED,
           align="center")
    c.text(8, top - f * 0.6, "%s%s" % (y_key, " (%s)" % ys_unit if ys_unit else ""), f, MUTED)
    bx = left + pw + 28   # the color scale, with ticks along it (its ends where it has no two)
    c.image(bx, top, 22, ph, colormap(np.linspace(1, 0, 256))[:, None, :].repeat(4, axis=1))
    zt = ticks_inside(lo, hi) if hi > lo else []
    marks = list(zip(zt, tick_labels(zt, zf))) if len(zt) > 1 else \
        [(hi, "%.4g" % _snap(hi / zf, lo / zf)), (lo, "%.4g" % _snap(lo / zf, hi / zf))][:2 if hi > lo else 1]
    for v, label in marks:
        y = top + ph - (v - lo) / span * ph
        c.line([(bx + 22, y), (bx + 27, y)], AXIS, 1.0)
        c.text(bx + 30, y + f * 0.4, label, f, MUTED)
    return c.png()


def _snap(v: float, other: float) -> float:
    """0 for a value that is only rounding noise next to the other end of a range."""
    return 0.0 if abs(v) < 1e-9 * abs(other) else v


def _ends(lo: float, hi: float, unit: str) -> Tuple[str, str]:
    """A range's two ends to the figures that tell them apart, each with its unit (units.range_ends: 'dark purple
    12.5 mW to yellow 12.5 mW' said nothing: 0.3.61's review)."""
    from .units import range_ends
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return _num(lo, unit), _num(hi, unit)
    return range_ends(lo, hi, unit)


def map_caption(title: str, outs: Sequence[float], ins: Sequence[float], z: Any, x_key: str, x_unit: str,
                y_key: str, y_unit: str, z_unit: str) -> str:
    import numpy as np
    finite = z[np.isfinite(z)]
    missing = int(z.size - finite.size)
    lo, hi = (float(finite.min()), float(finite.max())) if finite.size else (float("nan"),) * 2
    at = np.unravel_index(int(np.nanargmax(z)), z.shape) if finite.size else None
    text = ("Map: %s as color over %s (horizontal, %s to %s) and %s (vertical, increasing upward, %s to %s): "
            "%d x %d points; dark purple %s to yellow %s" % ((title, x_key) + _ends(min(ins), max(ins), x_unit) +
                                                              (y_key,) + _ends(min(outs), max(outs), y_unit) +
                                                              (len(ins), len(outs)) +
                                                              _ends(_snap(lo, hi), _snap(hi, lo), z_unit)))
    if at is not None:   # each swept value with its every digit, told from its neighbours (units.axis_texts)
        from .units import axis_texts
        text += "; largest at %s = %s, %s = %s" % (x_key, axis_texts(list(ins), x_unit, own=True)[at[1]], y_key,
                                                   axis_texts(list(outs), y_unit, own=True)[at[0]])
    if missing:
        text += "; %d points not measured (gray)" % missing
    return text + "."

# ------------------------------------------------------------------ camera frames


def load_frame(path: Any) -> Any:
    import numpy as np
    p = Path(str(path))
    if p.suffix.lower() != ".npy":
        raise ValueError("a frame is a .npy file (Kelvin saves each one so)")
    return np.load(str(p), allow_pickle=False)


def frame_png(frame: Any) -> Tuple[bytes, str]:
    """A camera frame as a picture (gray, or its own colors) with the contrast stretched between its 0.5th and
    99.95th percentiles, at most MAX_SIDE pixels on its longest side; and its numbers in words."""
    import numpy as np
    a = np.asarray(frame)
    if a.ndim == 3 and a.shape[2] in (3, 4):
        color = True
        a = a[:, :, :3]
    elif a.ndim == 3 and a.shape[0] in (3, 4):   # channels first
        color = True
        a = np.moveaxis(a[:3], 0, 2)
    elif a.ndim == 2:
        color = False
    else:
        raise ValueError("a frame is a 2-D image (or one with 3 color channels); this one is %s" % (a.shape,))
    h, w = a.shape[:2]
    values = a.astype(float)
    finite = values[np.isfinite(values)]
    if not finite.size:
        raise ValueError("the frame holds no numbers")
    lo, hi = np.percentile(finite, [0.5, 99.95])
    if hi <= lo:
        lo, hi = float(finite.min()), float(finite.max()) or 1.0
    shown = np.clip((np.nan_to_num(values, nan=lo) - lo) / ((hi - lo) or 1.0), 0, 1) * 255
    step = max(1, int(math.ceil(max(h, w) / MAX_SIDE)))
    if step > 1:   # average step x step blocks: no detail is lost to aliasing
        hh, ww = h // step * step, w // step * step
        shown = shown[:hh, :ww].reshape(hh // step, step, ww // step, step, *shown.shape[2:]).mean(axis=(1, 3))
    data = png(np.rint(shown))
    gray = values if not color else values.mean(axis=2)
    gray = np.nan_to_num(gray, nan=float(np.nanmin(gray)) if np.isfinite(gray).any() else 0.0)
    y, x = np.unravel_index(int(np.argmax(gray)), gray.shape)
    floor = float(np.percentile(gray, 50))
    weights = np.where(gray >= floor + (float(gray.max()) - floor) / 2, gray - floor, 0.0)   # the brightest part
    total = float(weights.sum())
    text = "Frame: %d x %d pixels (width x height)%s, %s; min %.4g, mean %.4g, max %.4g; brightest pixel at x=%d, " \
           "y=%d (from the top left)" % (w, h, ", color" if color else "", a.dtype, float(finite.min()),
                                          float(finite.mean()), float(finite.max()), x, y)
    if total > 0:
        yy, xx = np.mgrid[0:gray.shape[0], 0:gray.shape[1]]
        text += "; the part above half the maximum is centered at x=%.1f, y=%.1f" % (
            float((xx * weights).sum() / total), float((yy * weights).sum() / total))
    text += "; contrast stretched from %.4g (black) to %.4g (white)" % (lo, hi)
    if step > 1:
        text += "; shown at 1/%d size" % step
    return data, text + "."
