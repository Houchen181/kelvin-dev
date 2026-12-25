"""A run's result in its field's own terms, from one call: magnetoresistance (MR % and R_xx symmetrised, R_xy
antisymmetrised over a loop's up and down sweeps), a graphene gate sweep as carrier density with its field-effect
mobility, and leakage at a voltage across repeats (mean, spread, each sweep direction, current density).

Each result is a table, a figure and a CSV, kept in the run's derived.h5 (fieldtables/<kind>), so the run's report and
ELN show it (report_parts, the one hook in reports.collect). The numbers come from the pure functions (mr_parts,
density_parts, leakage_parts); the tools only read the run and keep what they give. A device constant a result needs
(the gate's capacitance, the channel's L/W, the device's area) is the one the person gives, else the one the mounted
device declares (its gate's dielectric and thickness, its name's "100x100 um"); without it the result says what it
needs in one line, never a guessed one. resonators.py keeps its power-sweep table here too."""
from __future__ import annotations

import csv
import io
import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

E = 1.602176634e-19
EPS0 = 8.8541878128e-12
# the relative permittivity taken for a gate dielectric the device names without one (hBN varies, 3 to 4)
EPS_R = {"SiO2": 3.9, "hBN": 3.4, "Al2O3": 9.0, "HfO2": 20.0}
GROUP = "fieldtables"
KINDS = ("power_sweep", "mr", "density", "leakage")
MAX_ROWS = 40   # rows a report's table shows; the CSV has them all
LOOSE = 0.5     # a mobility whose error is over this share of it is no number


class FieldError(ValueError):
    """A field result that can't be made, said in one line."""


def _np() -> Any:
    import numpy
    return numpy


def _fmt(v: Optional[float], e: Optional[float] = None, unit: str = "") -> str:
    from .fitting import fmt
    if v is None or not math.isfinite(float(v)):
        return "-"
    return fmt(float(v), float(e) if e is not None and math.isfinite(float(e)) else None, unit)


# ------------------------------------------------------------------ magnetoresistance

def ways(v: Any) -> Any:
    """Each point's sweep direction: +1 up, -1 down, 0 at a turn (it came one way and leaves the other: the top of
    -3 -> 3 -> -3); the first point goes the way it leaves, the last the way it came, a repeated value the way before
    it."""
    np = _np()
    d = np.sign(np.diff(np.asarray(v, dtype=float)))
    if not d.size:
        return np.ones(len(v))
    nz = np.flatnonzero(d)
    if not nz.size:
        return np.ones(len(v))
    d[:nz[0]] = d[nz[0]]
    for k in range(nz[0] + 1, d.size):   # a step of 0 goes the way of the one before it
        if d[k] == 0:
            d[k] = d[k - 1]
    came, leaves = np.r_[d[:1], d], np.r_[d, d[-1:]]
    return np.where(came == leaves, came, 0.0)


def _branches(b: Any) -> Tuple[Any, Any]:
    """The points of a field sweep going up and coming down; a turning point is in both."""
    way = ways(b)
    return way >= 0, way <= 0


def _interp(x: Any, y: Any, at: Any) -> Any:
    np = _np()
    order = np.argsort(x, kind="stable")
    xs, ys = x[order], y[order]
    out = np.interp(at, xs, ys)
    out[(at < xs[0] - 1e-12 * abs(xs[0])) | (at > xs[-1] + 1e-12 * abs(xs[-1]))] = np.nan
    return out


def mr_parts(b: Sequence[float], r: Sequence[float], odd: bool = False) -> Dict[str, Any]:
    """A field loop's symmetric and antisymmetric parts: with up and down sweeps, R_sym(B) = (R_up(B) + R_down(-B))/2
    and R_anti(B) = (R_up(B) - R_down(-B))/2, so a hysteretic loop's mirror pairs; a sweep one way pairs with
    itself. MR % = (R_sym(B) - R_sym(0))/R_sym(0). odd: the reading is a Hall one (R_xy), whose result is R_anti."""
    np = _np()
    b, r = np.asarray(b, dtype=float), np.asarray(r, dtype=float)
    ok = np.isfinite(b) & np.isfinite(r)
    b, r = b[ok], r[ok]
    if b.size < 5 or float(np.ptp(b)) <= 0:
        raise FieldError("a magnetoresistance needs a field sweep of five points or more")
    up, down = _branches(b)
    loop = up.sum() >= 3 and down.sum() >= 3
    ub, ur = (b[up], r[up]) if loop else (b, r)
    db, dr = (b[down], r[down]) if loop else (b, r)
    grid = np.unique(np.round(ub, 12))
    grid = grid[(grid >= -db.max()) & (grid <= -db.min())]
    if grid.size < 3:
        raise FieldError("the sweep doesn't reach both signs of the field: no symmetric part without -B")
    r_up, r_down = _interp(ub, ur, grid), _interp(db, dr, -grid)
    sym, anti = (r_up + r_down) / 2, (r_up - r_down) / 2
    good = np.isfinite(sym)
    grid, sym, anti = grid[good], sym[good], anti[good]
    if not (grid.min() <= 0 <= grid.max()):
        raise FieldError("the sweep doesn't cross zero field: MR needs R(0)")
    r0 = float(np.interp(0.0, grid, sym))
    noise = float(np.std(np.diff(r_up[good]) - np.diff(r_down[good]))) / 2 if grid.size > 3 else float("nan")
    mr = (sym - r0) / r0 * 100 if r0 else np.full_like(sym, np.nan)
    k = int(np.argmax(np.abs(grid)))
    return {"B": grid.tolist(), "sym": sym.tolist(), "anti": anti.tolist(), "mr": mr.tolist(), "R0": r0,
            "loop": bool(loop), "noise": noise, "B_max": float(grid[k]), "mr_max": float(mr[k]),
            "anti_max": float(anti[k]), "odd": bool(odd)}


# ------------------------------------------------------------------ graphene: carrier density and mobility

def capacitance(c_g: Optional[float] = None, t_ox_nm: Optional[float] = None, eps_r: Optional[float] = None,
                dielectric: str = "") -> Tuple[Optional[float], str]:
    """The gate's capacitance per area in F/m² and how it was had: given, or eps0·eps_r/t from a thickness (eps_r
    given, else the dielectric's own: EPS_R); (None, what is missing)."""
    if c_g:
        return float(c_g), "C_g %s F/m² as given" % _fmt(c_g)
    if t_ox_nm:
        eps = eps_r or EPS_R.get(dielectric or "")
        if not eps:
            return None, "the gate dielectric's permittivity (eps_r) is not known for %s" % (dielectric or "it")
        c = EPS0 * float(eps) / (float(t_ox_nm) * 1e-9)
        return c, "C_g = eps0·%g/%g nm = %s F/m²%s" % (eps, t_ox_nm, _fmt(c), "" if eps_r else
                                                       " (eps_r %g taken for %s)" % (eps, dielectric))
    return None, "carrier density needs the gate's capacitance: give C_g (F/m²), or t_ox (nm) and eps_r"


def _vertex(np: Any, x: Any, y: Any) -> Tuple[float, float]:
    """The resistance peak's gate voltage and its error: a parabola through the points within the top fifth of the
    peak (five at least)."""
    k = int(np.argmax(y))
    top = y >= y[k] - 0.2 * (y[k] - np.min(y))
    idx = np.flatnonzero(top)
    if idx.size < 5:
        order = np.argsort(np.abs(np.arange(y.size) - k))
        idx = np.sort(order[:5])
    try:
        p, cov = np.polyfit(x[idx] - x[k], y[idx], 2, cov=True)
    except (ValueError, np.linalg.LinAlgError):
        return float(x[k]), float("nan")
    a, b = float(p[0]), float(p[1])
    if a >= 0:
        return float(x[k]), float("nan")
    v = -b / (2 * a)
    jac = np.array([b / (2 * a * a), -1 / (2 * a), 0.0])
    err = float(math.sqrt(max(float(jac @ cov @ jac), 0.0)))
    return float(x[k] + v), err


def _slope(np: Any, x: Any, y: Any) -> Tuple[float, float]:
    if x.size < 3:
        return float("nan"), float("nan")
    p, cov = np.polyfit(x, y, 1, cov=True)
    return float(p[0]), float(math.sqrt(max(float(cov[0, 0]), 0.0)))


def density_parts(vg: Sequence[float], r: Sequence[float], c_g: float, aspect: Optional[float] = None
                  ) -> Dict[str, Any]:
    """A gate sweep in a 2D material's terms: the charge-neutrality point V_CNP (the resistance peak), the density
    n = C_g (Vg - V_CNP)/e at each point (cm⁻², electrons positive), the doping at Vg = 0, and with the channel's L/W
    (aspect) the field-effect mobility mu = |d(sigma)/dVg|/C_g on each side, sigma = aspect/R, from a line over the
    same |n| window on both sides (half to all of the |n| both reach, mu_window), so a sweep that reaches further on
    one side doesn't make a symmetric device look asymmetric."""
    np = _np()
    vg, r = np.asarray(vg, dtype=float), np.asarray(r, dtype=float)
    ok = np.isfinite(vg) & np.isfinite(r) & (r > 0)
    vg, r = vg[ok], r[ok]
    if vg.size < 7:
        raise FieldError("a gate sweep needs seven points or more")
    v0, v0_err = _vertex(np, vg, r)
    n = c_g * (vg - v0) / E * 1e-4
    out = {"Vg": vg.tolist(), "R": r.tolist(), "n": n.tolist(), "V_CNP": v0, "V_CNP_err": v0_err,
           "n_at_0": -c_g * v0 / E * 1e-4, "n_at_0_err": c_g * v0_err / E * 1e-4 if math.isfinite(v0_err) else None,
           "C_g": c_g, "aspect": aspect, "mu": {}}
    if aspect:
        sigma, dn = aspect / r, np.abs(n)
        sides = [(side, mask) for side, mask in (("electrons", vg > v0), ("holes", vg < v0)) if mask.sum() >= 6]
        if sides:
            reach = min(float(dn[mask].max()) for _, mask in sides)
            out["mu_window"] = (reach / 2, reach)
            for side, mask in sides:
                m = mask & (dn >= reach / 2) & (dn <= reach)
                s, s_err = _slope(np, vg[m], sigma[m])
                if math.isfinite(s):
                    out["mu"][side] = (abs(s) / c_g * 1e4, s_err / c_g * 1e4, int(m.sum()))
    return out


# ------------------------------------------------------------------ leakage at a voltage across repeats

DIRECTIONS = ((1, "up"), (-1, "down"), (0, "turn"))   # ways()'s codes and their names


def way_name(w: float) -> str:
    return "up" if w > 0 else "down" if w < 0 else "turn"


def leakage_parts(v: Sequence[float], i: Sequence[float], at: float, repeat: Optional[Sequence[float]] = None,
                  tol: Optional[float] = None, compliance: Optional[float] = None,
                  area_cm2: Optional[float] = None) -> Dict[str, Any]:
    """The current at voltage `at` in each repeat and sweep direction (the points within tol of it, averaged), and
    across them: mean, standard deviation, standard error, min, max, per direction and all together; current density
    with the device's area; the points at the source's compliance (|I| ≥ 98 % of it) flagged, left out of the
    numbers and counted."""
    np = _np()
    v, i = np.asarray(v, dtype=float), np.asarray(i, dtype=float)
    rep = np.asarray(repeat, dtype=float) if repeat is not None else np.ones_like(v)
    ok = np.isfinite(v) & np.isfinite(i)
    v, i, rep = v[ok], i[ok], rep[ok]
    if v.size < 2:
        raise FieldError("a leakage table needs a voltage sweep")
    steps = np.abs(np.diff(v))
    steps = steps[steps > 0]
    tol = float(tol) if tol else (float(np.median(steps)) / 2 if steps.size else 1e-9)
    way = np.zeros_like(v)
    for r in np.unique(rep):
        m = np.flatnonzero(rep == r)
        way[m] = ways(v[m])
    clipped = np.abs(i) >= 0.98 * abs(compliance) if compliance else np.zeros_like(v, dtype=bool)
    near = np.abs(v - at) <= tol
    if not near.any():
        raise FieldError("no point within %s of %s" % (_fmt(tol, None, "V"), _fmt(at, None, "V")))
    sweeps: List[Dict[str, Any]] = []
    for r in np.unique(rep[near]):
        for w, name in DIRECTIONS:
            m = near & (rep == r) & (way == w)
            if not m.any():
                continue
            good = m & ~clipped
            sweeps.append({"repeat": int(r), "direction": name, "I": float(np.mean(i[good])) if good.any() else None,
                           "V": float(np.mean(v[m])), "at_compliance": int((m & clipped).sum())})

    def stats(vals: List[float]) -> Dict[str, Any]:
        a = np.asarray(vals, dtype=float)
        if not a.size:
            return {"n": 0}
        sd = float(np.std(a, ddof=1)) if a.size > 1 else float("nan")
        return {"n": int(a.size), "mean": float(a.mean()), "sd": sd,
                "sem": sd / math.sqrt(a.size) if a.size > 1 else float("nan"), "min": float(a.min()),
                "max": float(a.max())}
    groups = {name: stats([s["I"] for s in sweeps if s["I"] is not None and (name == "all" or s["direction"] == name)])
              for name in ("up", "down", "turn", "all")}
    return {"at": float(at), "tol": tol, "sweeps": sweeps, "stats": groups, "area_cm2": area_cm2,
            "compliance": compliance, "clipped": int(clipped.sum()), "V": v.tolist(), "I": i.tolist(),
            "repeat": rep.tolist(), "way": way.tolist()}


# ------------------------------------------------------------------ device constants the person or the device gives

def declared(meta: Dict[str, Any], gate: str = "") -> Dict[str, Any]:
    """What the run's device declares: its gate's dielectric and thickness (the protection the person set: "Gate
    smu.V within ±7.5 V (25 nm hBN)"), its area and L/W where its name or protection says them ("100x100 um",
    "L/W 2"). {} where it declares nothing."""
    out: Dict[str, Any] = {}
    words = [str(w) for w in meta.get("protection") or [] if w]
    for w in words:
        m = re.search(r"Gate (\S+) within .*?\(([\d.]+) nm (\w+)\)", w)
        if m and (not gate or m.group(1) == gate or "t_ox_nm" not in out):
            out.update(t_ox_nm=float(m.group(2)), dielectric=m.group(3), gate=m.group(1))
    name = str(meta.get("device_name") or "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*nm\s+(SiO2|hBN|Al2O3|HfO2)", name)
    if m and "t_ox_nm" not in out:
        out.update(t_ox_nm=float(m.group(1)), dielectric=m.group(2))
    m = re.search(r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*(um|µm|μm|mm|nm)\b", name)
    if m:
        k = {"um": 1e-4, "µm": 1e-4, "μm": 1e-4, "mm": 0.1, "nm": 1e-7}[m.group(3)]
        out["area_cm2"] = float(m.group(1)) * k * float(m.group(2)) * k
        out["area_said"] = m.group(0)
    m = re.search(r"\b(?:L/W|aspect)\s*=?\s*(\d+(?:\.\d+)?)", name)
    if m:
        out["aspect"] = float(m.group(1))
    return out


# ------------------------------------------------------------------ keeping a result, and the report's part

def keep(folder: Path, kind: str, payload: Dict[str, Any]) -> None:
    """A field result kept in the run's derived.h5 as fieldtables/<kind> (one of each kind; a new one replaces it)."""
    from .rundata import DERIVED_LOCK, changing_derived, derived_head
    payload = dict(payload, kind=kind, kept=datetime.now().isoformat(timespec="seconds"))
    with DERIVED_LOCK, changing_derived(Path(folder)) as f:
        derived_head(f, Path(folder))
        g = f.require_group(GROUP)
        if kind in g.attrs:
            del g.attrs[kind]
        g.attrs[kind] = json.dumps(payload, default=float)


def kept(folder: Path) -> Dict[str, Dict[str, Any]]:
    """The field results kept with a run, by kind ({} for none, or no h5py)."""
    from .rundata import DERIVED, DERIVED_LOCK, h5_file, have_h5
    path = Path(folder) / DERIVED
    if not have_h5() or not path.exists():
        return {}
    try:
        with DERIVED_LOCK, h5_file(path, "r") as f:
            if GROUP not in f:
                return {}
            out = {}
            for k, v in f[GROUP].attrs.items():
                try:
                    out[k] = json.loads(v.decode("utf-8") if isinstance(v, bytes) else str(v))
                except ValueError:
                    continue
            return out
    except OSError:
        return {}


def report_parts(folder: Path) -> Tuple[List[Any], List[Any]]:
    """The run's field results as its reports and ELN show them: a chart and a table each (reports.collect's hook)."""
    from .reports.chart import Chart, Series, Table
    charts: List[Any] = []
    tables: List[Any] = []
    for kind in KINDS:
        p = kept(folder).get(kind)
        if not p:
            continue
        try:
            t = p["table"]
            tables.append(Table(list(t["header"]), [list(map(str, r)) for r in t["rows"][:MAX_ROWS]], str(t["title"]),
                                warnings=list(t.get("warnings") or [])))
            c = p.get("chart")
            if c:
                chart = Chart(str(c["title"]), str(c["x"]), str(c.get("x_unit") or ""), str(c.get("y_unit") or ""),
                              [Series(str(s["name"]), list(s["xs"]), list(s["ys"]), fit=bool(s.get("fit")))
                               for s in c["series"]], caption=str(c.get("caption") or ""),
                              summary=str(c.get("summary") or ""))
                if c.get("x_log"):
                    chart.x_log = True
                charts.append(chart)
        except (KeyError, TypeError, ValueError):   # a result an older Kelvin kept differently: the report goes on
            continue
    return charts, tables


def save_files(rt: Any, stem: str, fig: Any, rows: List[List[Any]], header: List[str]) -> List[str]:
    """The figure (PNG, PDF) and the table (CSV) saved in the lab's figures and exports folders: their paths."""
    from . import plotting
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip("_")[:60] or "result"
    when = "" if re.match(r"\d{8}-\d{6}-", slug) else datetime.now().strftime("%Y%m%d-%H%M%S-")   # a run's own
    saved = []
    figs = Path(rt.data_dir) / "figures"
    figs.mkdir(parents=True, exist_ok=True)
    for ext, render in (("png", plotting.to_png), ("pdf", plotting.to_pdf)):
        path = figs / ("%s%s.%s" % (when, slug, ext))
        path.write_bytes(render(fig))
        saved.append(str(path))
    out = Path(rt.data_dir) / "exports"
    out.mkdir(parents=True, exist_ok=True)
    path = out / ("%s%s.csv" % (when, slug))
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8")
    saved.append(str(path))
    return saved


def _report_again(rt: Any, run_id: str) -> None:
    try:
        from .datatools import _report_again as again
        again(rt, run_id)
    except Exception:   # the result is kept whatever happens to the report
        pass


# ------------------------------------------------------------------ the tools

def _source(rt: Any, run_id: str) -> Any:
    from .datatools import Source, ToolError
    try:
        return Source(rt, run_id or "last")
    except ToolError as e:
        raise FieldError(str(e))


def _column(src: Any, name: str, what: str) -> Tuple[Any, str, str]:
    """A run's column by its name (or the reading its measurement chain names, R_xx), as an array, its unit."""
    np = _np()
    try:   # a column, a reading the run's measurement chain names (R_xx), or an expression of its columns
        values, unit = src.values(name)
        return np.asarray(values, dtype=float), name, unit or ""
    except Exception:
        have = [k for k in list(src.table.numbers) + list(src.units) if k not in ("i", "t", "repeat")]
        raise FieldError("%s: run %s has no column %r (it has %s)" % (what, src.run_id, name,
                                                                     ", ".join(dict.fromkeys(have))))


def _converts(unit: str, to: str) -> bool:
    from . import units
    try:
        units.factor(unit or "", to)
    except Exception:
        return False
    return bool(unit)


def _reading(src: Any, y: str, x: str, want: str = "") -> str:
    """The reading a tool takes without a y: the first in `want`'s unit (Ω, A), the measurement chain's own (R_xx)
    before the raw ones (lockin.X), else the first raw reading."""
    if y:
        return y
    raw = [m["key"] for m in src.cols.get("measures") or []
           if m.get("kind", "scalar") == "scalar" and m["key"] != x and m["key"] in src.table.numbers]
    named = [k for k in src.units if k in src.table.numbers and k not in raw and k not in src.axes
             and k not in ("t", "i", "repeat", x)]
    hit = next((k for k in named + raw if want and _converts(src.units.get(k, ""), want)), None)
    if hit or raw:
        return hit or raw[0]
    raise FieldError("say which reading (y)")


def _groups(src: Any, x: str) -> List[Tuple[str, Any]]:
    """The run's points split by its other swept axes (a field swept at each of two gates: two groups), each with
    its label ("smu.V = 1.5 V"); one group, unlabelled, where nothing else was swept. x not swept itself (a field's
    read-back) stands for the innermost axis."""
    np = _np()
    every = np.ones(src.table.n, dtype=bool)
    axes = [a for a in src.axes if a in src.table.numbers]
    others = [a for a in axes if a != x] if x in axes else axes[:-1]
    if not others:
        return [("", every)]
    keys = np.column_stack([np.round(np.asarray(src.table.number(a), dtype=float), 9) for a in others])
    seen: List[Tuple[float, ...]] = []
    for k in map(tuple, keys.tolist()):
        if k not in seen:
            seen.append(k)
    if len(seen) == 1:
        return [("", every)]
    return [(", ".join("%s = %s" % (a, _fmt(v, None, src.units.get(a, ""))) for a, v in zip(others, k)),
             np.all(keys == np.asarray(k), axis=1)) for k in seen]


def _in_ohm(values: Any, unit: str, name: str) -> Any:
    from . import units
    try:
        return values * units.factor(unit or "", "Ω")
    except Exception:
        raise FieldError("%s is in %r, not a resistance: give y as a resistance column (R_xx, or V/I as the "
                         "measurement chain names it)" % (name, unit or "no unit"))


def magnetoresistance(rt: Any, run_id: str = "last", x: str = "", y: str = "", hall: bool = False
                      ) -> Tuple[Optional[bytes], str]:
    """The magnetoresistance tool: MR % and R_sym against B (R_anti for a Hall reading), one per row of the run's
    other swept axes (a gate), a figure, a CSV, kept for the run's report."""
    from . import plotting
    from .fitting import fmt
    src = _source(rt, run_id)
    x = x or next((a for a in src.axes if "B" in a.split(".")[-1] or "field" in a.lower()), src.axes[0] if src.axes
                  else "")
    b, xn, xu = _column(src, x, "x")
    yn = _reading(src, y, xn, "Ω")
    r, yn, yu = _column(src, yn, "y")
    hall = hall or "xy" in yn.lower()
    ohm = _converts(yu, "Ω")
    sym, anti, at0 = ("R_sym", "R_anti", "R(0)") if ohm else ("%s sym" % yn, "%s anti" % yn, "%s(0)" % yn)
    groups = _groups(src, xn)
    leads, rows, series, curves, ways_said = [], [], [], [], []
    colors = plotting.colors_for(len(groups))
    for k, (label, m) in enumerate(groups):
        name = "%s at %s" % (yn, label) if label else yn
        try:
            p = mr_parts(b[m], r[m], hall)
        except FieldError as e:
            if len(groups) == 1:
                raise FieldError("%s: %s" % (src.run_id, e))
            leads.append("%s: %s" % (name, e))
            continue
        way = "its up and down sweeps paired at B and -B" if p["loop"] else "one sweep, paired at B and -B"
        ways_said.append(way)
        if hall:
            leads.append("%s antisymmetrised (%s): %s at %s" % (name, way, fmt(p["anti_max"], None, yu),
                                                                 fmt(p["B_max"], None, xu)))
        else:
            leads.append("%s: MR %s at %s, %s = %s (symmetrised, %s)" % (
                name, fmt(p["mr_max"], None, "%"), fmt(p["B_max"], None, xu), at0, fmt(p["R0"], None, yu), way))
        ys = p["anti"] if hall else p["mr"]
        rows += [([label] if len(groups) > 1 else []) + [_g(bv), _g(sv), _g(av), _g(mv)]
                 for bv, sv, av, mv in zip(p["B"], p["sym"], p["anti"], p["mr"])]
        series.append({"name": label or ("%s antisymmetric" % yn if hall else "MR"), "xs": p["B"], "ys": ys})
        curves.append(plotting.Curve(p["B"], ys, label or series[-1]["name"], colors[k], "both"))
    if not series:
        raise FieldError("%s: %s" % (src.run_id, "; ".join(leads)))
    yname = "%s antisymmetric" % yn if hall else "MR"
    header = (["row"] if len(groups) > 1 else []) + ["B (%s)" % xu, "%s (%s)" % (sym, yu), "%s (%s)" % (anti, yu),
                                                     "MR (%)"]
    fig = plotting.Figure([plotting.Panel(curves, xn, xu, yname, yu if hall else "%")], "%s: %s" % (src.run_id, yname))
    saved = save_files(rt, "%s-%s" % (src.run_id, "Rxy_anti" if hall else "MR"), fig, rows, header)
    lead = "; ".join(leads)
    way = ways_said[0] if len(set(ways_said)) == 1 else "each row's sweeps paired at B and -B"
    table = {"title": "Magnetoresistance of %s: %s" % (yn, way), "header": header, "rows": _sampled(rows)}
    chart = {"title": yname, "x": xn, "x_unit": xu, "y_unit": yu if hall else "%", "series": series, "summary": lead}
    keep(src.folder, "mr", {"table": table, "chart": chart, "lead": lead, "files": saved})
    _report_again(rt, src.run_id)
    lines = leads + ["MR % = (R_sym(B) - R_sym(0))/R_sym(0); R_sym(B) = (R_up(B) + R_down(-B))/2, R_anti(B) = "
                     "(R_up(B) - R_down(-B))/2", "saved: " + "; ".join(saved), "kept for the run's report and ELN"]
    return plotting.to_png(fig), "\n".join(lines)


def _g(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return "%.6g" % f if math.isfinite(f) else ""


def _sampled(rows: List[List[str]]) -> List[List[str]]:
    """At most MAX_ROWS of a long table, evenly, ends kept (the CSV has every row)."""
    if len(rows) <= MAX_ROWS:
        return rows
    step = (len(rows) - 1) / (MAX_ROWS - 1)
    return [rows[int(round(k * step))] for k in range(MAX_ROWS)]


def carrier_density(rt: Any, run_id: str = "last", x: str = "", y: str = "", c_g: Optional[float] = None,
                    t_ox_nm: Optional[float] = None, eps_r: Optional[float] = None, aspect: Optional[float] = None
                    ) -> Tuple[Optional[bytes], str]:
    """The carrier-density tool: R against n = C_g (Vg - V_CNP)/e, the doping at zero gate, the field-effect
    mobility on each side with L/W, one per row of the run's other swept axes; C_g as given, else from the device's
    gate dielectric and thickness."""
    from . import plotting, units
    src = _source(rt, run_id)
    x = x or (src.axes[-1] if src.axes else "")
    vg, xn, xu = _column(src, x, "x")
    yn = _reading(src, y, xn, "Ω")
    r, yn, yu = _column(src, yn, "y")
    try:
        vg = vg * units.factor(xu or "V", "V")
    except Exception:
        raise FieldError("%s is in %r, not a voltage" % (xn, xu))
    dev = declared(src.rec.meta or {}, xn)
    c, how = capacitance(c_g, t_ox_nm or dev.get("t_ox_nm"), eps_r, dev.get("dielectric", ""))
    if c is None:
        raise FieldError(how)
    r = _in_ohm(r, yu, yn)
    aspect = aspect or dev.get("aspect")
    groups = _groups(src, xn)
    leads, rows, data, series, curves = [], [], [], [], []
    colors = plotting.colors_for(len(groups))
    for k, (label, m) in enumerate(groups):
        name = "%s at %s" % (yn, label) if label else yn
        try:
            p = density_parts(vg[m], r[m], c, aspect)
        except FieldError as e:
            if len(groups) == 1:
                raise
            leads.append("%s: %s" % (name, e))
            continue
        side = "holes" if p["n_at_0"] < 0 else "electrons"
        doping = "%s (%s)" % (_fmt(abs(p["n_at_0"]), p["n_at_0_err"], "cm⁻²"), side)
        lead = "%s: charge neutrality at Vg = %s; at Vg = 0 the doping is %s" % (
            name, _fmt(p["V_CNP"], p["V_CNP_err"], "V"), doping)
        mu = [(kind, _fmt(v[0], v[1], "cm²/(V·s)") if v[1] <= LOOSE * v[0] else "undetermined (no straight slope)")
              for kind, v in p["mu"].items()]
        if mu:
            lo, hi = p["mu_window"]
            lead += "; field-effect mobility %s (slope of sigma over |n| = %s to %s)" % (
                ", ".join("%s %s" % km for km in mu), _fmt(lo, None, "cm⁻²"), _fmt(hi, None, "cm⁻²"))
        leads.append(lead)
        pre = [label] if len(groups) > 1 else []
        rows += [pre + ["V_CNP", _fmt(p["V_CNP"], p["V_CNP_err"], "V")], pre + ["doping at Vg = 0", doping]]
        rows += [pre + ["field-effect mobility, %s" % kind, v] for kind, v in mu]
        data += [pre + [_g(a), _g(b), _g(cc)] for a, b, cc in zip(p["Vg"], p["n"], p["R"])]
        series.append({"name": label or yn, "xs": p["n"], "ys": p["R"]})
        curves.append(plotting.Curve(p["n"], p["R"], label or yn, colors[k], "both"))
    if not series:
        raise FieldError("%s: %s" % (src.run_id, "; ".join(leads)))
    pre = ["row"] if len(groups) > 1 else []
    rows.append(([""] if pre else []) + ["C_g", _fmt(c, None, "F/m²")])
    said = [how]
    if aspect:
        said.append("mobility mu = |d(sigma)/dVg|/C_g, sigma = %g/R, a line over the same |n| on both sides" % aspect)
    else:
        said.append("mobility needs the channel's L/W: give aspect")
    fig = plotting.Figure([plotting.Panel(curves, "carrier density n", "cm⁻²", yn, "Ω")],
                          "%s: %s against n" % (src.run_id, yn))
    saved = save_files(rt, "%s-density" % src.run_id, fig, data, pre + ["Vg (V)", "n (cm^-2)", "R (Ohm)"])
    lead = "; ".join(leads)
    table = {"title": "Carrier density of %s: n = C_g (Vg - V_CNP)/e (%s)" % (yn, how),
             "header": pre + ["Quantity", "Value"], "rows": rows}
    chart = {"title": yn, "x": "carrier density n", "x_unit": "cm⁻²", "y_unit": "Ω", "series": series,
             "summary": lead}
    keep(src.folder, "density", {"table": table, "chart": chart, "lead": lead, "files": saved})
    _report_again(rt, src.run_id)
    return plotting.to_png(fig), "\n".join(leads + said + ["saved: " + "; ".join(saved),
                                                            "kept for the run's report and ELN"])


def leakage_table(rt: Any, run_id: str = "last", at: Optional[float] = None, x: str = "", y: str = "",
                  tol: Optional[float] = None, area_cm2: Optional[float] = None) -> Tuple[Optional[bytes], str]:
    """The leakage tool: the current at a voltage in each repeat and direction, its mean and spread, current density
    with the device's area, points at compliance flagged, one per row of the run's other swept axes; a log |I| figure
    and a CSV with a direction column."""
    from . import plotting, units
    np = _np()
    src = _source(rt, run_id)
    x = x or (src.axes[-1] if src.axes else "")
    v, xn, xu = _column(src, x, "x")
    yn = _reading(src, y, xn, "A")
    i, yn, yu = _column(src, yn, "y")
    try:
        i = i * units.factor(yu or "A", "A")
        v = v * units.factor(xu or "V", "V")
    except Exception:
        raise FieldError("leakage needs a voltage x and a current y (%s in %r, %s in %r)" % (xn, xu, yn, yu))
    if at is None:
        at = float(np.nanmax(np.abs(v))) * (1 if np.nanmax(v) >= -np.nanmin(v) else -1)
    rep = src.table.number("repeat") if "repeat" in src.table.numbers else np.ones_like(v)
    setup = ((src.rec.meta or {}).get("setup") or {}) if isinstance((src.rec.meta or {}).get("setup"), dict) else {}
    comp = None
    for k, val in setup.items():
        if k.split(".")[0] == xn.split(".")[0] and "compliance" in k and isinstance(val, (int, float)):
            comp = float(val)
    if comp is None:
        comp = _plan_compliance(src, xn)
    dev = declared(src.rec.meta or {}, xn)
    area = area_cm2 or dev.get("area_cm2")
    groups = _groups(src, xn)
    many = len(groups) > 1
    leads, rows, warn, csv_rows, series, parts = [], [], [], [], [], []
    for label, m in groups:
        try:
            p = leakage_parts(v[m], i[m], float(at), rep[m], tol, comp, area)
        except FieldError as e:
            if not many:
                raise
            leads.append("%s: %s" % (label, e))
            continue
        st = p["stats"]["all"]
        where = " (%s)" % label if label else ""
        if not st.get("n"):
            leads.append("every point at %s%s is at the source's compliance: no leakage to give" % (
                _fmt(at, None, "V"), where))
            continue
        lead = "leakage at %s%s: %s mean, spread (sd) %s over %d sweep%s" % (
            _fmt(at, None, "V"), where, _fmt(st["mean"], None, "A"), _fmt(st["sd"], None, "A"), st["n"],
            "" if st["n"] == 1 else "s")
        if area:
            lead += "; %s" % _fmt(st["mean"] / area, None, "A/cm²")
        leads.append(lead)
        for name in ("all", "up", "down", "turn"):
            s_ = p["stats"][name]
            if not s_.get("n"):
                continue
            row = ["%s: %s" % (label, name) if many else name, str(s_["n"])] + [
                _fmt(s_[k], None, "A") for k in ("mean", "sd", "sem", "min", "max")]
            if area:
                row.append(_fmt(s_["mean"] / area, None, "A/cm²"))
            rows.append(row)
        if p["clipped"]:
            warn.append("%d point%s%s at the source's compliance (%s), left out" % (
                p["clipped"], "" if p["clipped"] == 1 else "s", where, _fmt(comp, None, "A")))
        csv_rows += [([label] if many else []) + [_g(a), _g(b), way_name(w), str(int(r)),
                                                  "yes" if comp and abs(b) >= 0.98 * abs(comp) else ""]
                     for a, b, w, r in zip(p["V"], p["I"], p["way"], p["repeat"])]
        parts.append((label, p))
    if not parts:
        raise FieldError("; ".join(leads))
    header = ["Sweeps", "n", "mean I", "sd", "sem", "min", "max"] + (["mean J"] if area else [])
    said = ["area: %s" % (dev.get("area_said") or _fmt(area, None, "cm²")) if area else
            "current density needs the device's area: give area_cm2"]
    fig = _log_figure(plotting, parts, xn, src.run_id)
    saved = save_files(rt, "%s-leakage" % src.run_id, fig, csv_rows,
                       (["row"] if many else []) + ["V (V)", "I (A)", "direction", "repeat", "at compliance"])
    lead = "; ".join(leads)
    table = {"title": "Leakage at %s (points within %s), each repeat and direction" % (
        _fmt(at, None, "V"), _fmt(parts[0][1]["tol"], None, "V")), "header": header, "rows": rows, "warnings": warn}
    for label, p in parts:
        many_reps = len(set(p["repeat"])) > 1
        for (r, d), (xs, ys) in _by_sweep(p).items():
            name = " ".join(w for w in (label, ("repeat %d" % r) if many_reps else "", d) if w)
            series.append({"name": name, "xs": xs, "ys": ys})
    chart = {"title": "log |I|", "x": xn, "x_unit": "V", "y_unit": "", "caption": "log10 of |I| in A",
             "series": series, "summary": lead}
    keep(src.folder, "leakage", {"table": table, "chart": chart, "lead": lead, "files": saved})
    _report_again(rt, src.run_id)
    per_way = [r[0] + ": " + ", ".join(r[2:4]) for r in rows if not r[0].endswith("all")]
    return plotting.to_png(fig), "\n".join(leads + per_way + warn + said + [
        "saved: " + "; ".join(saved), "kept for the run's report and ELN"])


def _plan_compliance(src: Any, xn: str) -> Optional[float]:
    import yaml
    try:
        plan = yaml.safe_load(src.rec.plan_text or "") or {}
    except Exception:
        return None
    for k, val in (plan.get("setup") or {}).items() if isinstance(plan, dict) else []:
        if str(k).split(".")[0] == xn.split(".")[0] and "compliance" in str(k) and isinstance(val, (int, float)):
            return float(val)
    return None


def _by_sweep(p: Dict[str, Any], log: bool = True) -> Dict[Tuple[int, str], Tuple[List[float], List[float]]]:
    """log10 |I| (log: else |I|) against V for each repeat and direction (a zero current left out; a turning point
    ends the way up and starts the way down)."""
    out: Dict[Tuple[int, str], Tuple[List[float], List[float]]] = {}
    for v, i, r, w in zip(p["V"], p["I"], p["repeat"], p["way"]):
        if i == 0:
            continue
        for name in ([way_name(w)] if w else ["up", "down"]):
            xs, ys = out.setdefault((int(r), name), ([], []))
            xs.append(v)
            ys.append(math.log10(abs(i)) if log else abs(i))
    return out


def _log_figure(plotting: Any, parts: List[Tuple[str, Dict[str, Any]]], xn: str, run_id: str) -> Any:
    groups = [(label, key, xy) for label, p in parts for key, xy in sorted(_by_sweep(p, log=False).items())]
    colors = plotting.colors_for(max(1, len(groups)))
    reps = len({(label, key[0]) for label, key, _ in groups}) > len(parts)
    curves = [plotting.Curve(xs, ys, " ".join(w for w in (label, ("repeat %d" % r) if reps else "", d) if w),
                             colors[k], "both") for k, (label, (r, d), (xs, ys)) in enumerate(groups)]
    return plotting.Figure([plotting.Panel(curves, xn, "V", "|I|", "A", y_log=True)], "%s: log |I|" % run_id)
