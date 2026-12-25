"""A theory curve beside measured data: kept as theory (a run marked computed, never measured, and not auto-analysed
as data), drawn over the data, and compared on the data's own x values (the theory interpolated there): residuals,
chi^2 with the data's sigma, in one call (the compare_theory tool).

Elena's theory curve became a 'run' analysed like data ('no problems found, signal/noise 183200') and listed with a
'Measured' time, and comparing it with her gate sweep on another grid needed run_python (round 6, F079, F080)."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

THEORY = "theory: computed, not measured"


def chi2(x: Sequence[float], y: Sequence[float], tx: Sequence[float], ty: Sequence[float],
         sigma: Optional[Sequence[float]] = None) -> Dict[str, Any]:
    """The data (x, y, sigma) against the theory (tx, ty) interpolated onto the data's x (linear; only inside the
    theory's range): {n, outside, unread, no_sigma, left_out, residuals, rms, chi2, chi2_n, worst_x, worst}; the points
    left out counted by why (outside the theory's x range, no number, a sigma not above 0). No free parameters: chi2_n
    is chi^2 over the points compared. chi2 None without sigma."""
    import numpy as np
    order = np.argsort(np.asarray(tx, dtype=float))
    txa, tya = np.asarray(tx, dtype=float)[order], np.asarray(ty, dtype=float)[order]
    xa, ya = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    sa = np.asarray(sigma, dtype=float) if sigma is not None else None
    read = np.isfinite(xa) & np.isfinite(ya)
    inside = read & (xa >= txa[0]) & (xa <= txa[-1])
    ok = inside & (np.isfinite(sa) & (sa > 0) if sa is not None else True)
    n = int(ok.sum())
    out: Dict[str, Any] = {"n": n, "left_out": int(xa.size - n), "x": xa[ok].tolist(), "unread": int((~read).sum()),
                           "outside": int((read & ~inside).sum()), "no_sigma": int((inside & ~ok).sum())}
    if n == 0:
        return dict(out, residuals=[], rms=None, chi2=None, chi2_n=None, worst_x=None, worst=None)
    r = ya[ok] - np.interp(xa[ok], txa, tya)
    k = int(np.argmax(np.abs(r)))
    out.update(residuals=r.tolist(), rms=float(np.sqrt(np.mean(r ** 2))), worst_x=float(xa[ok][k]), worst=float(r[k]))
    if sa is not None:
        c = float(np.sum((r / sa[ok]) ** 2))
        out.update(chi2=c, chi2_n=c / n)
    else:
        out.update(chi2=None, chi2_n=None)
    return out


def import_file(rt: Any, paths: Any, name: str = "", x: str = "") -> Dict[str, Any]:
    """A curve file kept as theory (import_data with kind theory, and compare_theory given a file): read and recorded
    as any import is (its SHA-256, a copy beside it, the chat's marks: runtime._imported), marked computed by theory,
    never measured, and not analysed as data. Returns {text, run, x, y} (x, y: its columns). ValueError: not kept."""
    from .imports import DataError
    files = [str(p).strip().strip('"') for p in (paths if isinstance(paths, (list, tuple)) else
                                                 str(paths or "").split(";")) if str(p).strip()]
    if len(files) != 1:
        raise ValueError("a theory is one file of two columns: give its full path")
    refused = rt._unreadable(files[0], importing=True)   # Kelvin's own folders and files of sign-ins, as import_data
    if refused:
        raise ValueError(refused)
    try:
        table, sources = rt._assembled([(files[0], Path(files[0]).name)], x)
    except (DataError, OSError) as e:
        raise ValueError(str(getattr(e, "strerror", None) or e))
    if not table.columns or table.outer or table.frames:
        raise ValueError("%s is no curve: a theory is x and one value per x" % Path(files[0]).name)
    table.fits = False   # computed: never fitted nor assessed as if measured
    source = Path(files[0]).name
    meta = {"kind": "theory", "computed": {"by": "theory", "source": source, "code": [], "from_runs": []}}
    made = rt._made_by_python(files)   # run_python's own table: its code, its runs, simulated where they were
    done = rt._do("importing data", lambda: rt._imported(table, files, name or Path(files[0]).stem,
                                                        rt.gate.operator, meta=meta, sources=sources, made=made))
    if isinstance(done, str):   # the lab's lock or an error, in words
        raise ValueError(done)
    lines = [ln for ln in done["text"].splitlines() if not ln.startswith("fits: none made by themselves")]
    lines[0] = lines[0].replace("imported", "kept", 1) + "; marked " + THEORY
    return {"text": "\n".join(lines), "run": done["run"], "x": table.x_key, "y": next(iter(table.columns))}


def _in(q: Any, unit: str) -> List[float]:
    """A theory column's values in the data's unit (Ω from kOhm, V from mV); as they are where either has none."""
    from . import units
    scale, offset = 1.0, 0.0
    if unit and q.unit and not units.same(q.unit, unit):
        try:
            scale, offset = units.converter(q.unit, unit)
        except units.UnitError:
            raise ValueError("the theory is in %s and the data in %s, which don't convert" % (q.unit, unit))
    return [float(v) * scale + offset for v in q.values]


def is_theory(meta: Any) -> bool:
    """Whether a run's record is a theory curve's (import_file's)."""
    return isinstance(meta, dict) and meta.get("kind") == "theory"


def on_card(card: Dict[str, Any], meta: Any) -> Dict[str, Any]:
    """A run's card (describe_run, the catalog) as a theory's says it: 'theory: computed, not measured' after its
    status, and its values under computed:, never measured:. Any other run's card as it was."""
    if not is_theory(meta) or not isinstance(card, dict):
        return card
    out: Dict[str, Any] = {}
    for k, v in card.items():
        out["computed" if k == "measured" else k] = v
        if k == "status":
            out["theory"] = "computed, not measured"
    out.setdefault("theory", "computed, not measured")
    return out


def named_theory(paths: Any) -> bool:
    """Whether a file given to import_data says it is theory by its name (theory_cnp.dat, cnp-theoretical.csv): one
    file, the word theory or theoretical in its name."""
    import re
    files = [p for p in (paths if isinstance(paths, (list, tuple)) else str(paths or "").split(";")) if str(p).strip()]
    return len(files) == 1 and bool(re.search(r"(?<![a-z])theor(y|etical)(?![a-z])",
                                              Path(str(files[0]).strip().strip('"')).stem.lower()))


def _sigma(src: Any, sigma: Any, yq: Any) -> Optional[List[float]]:
    """The data's sigma in the data's y unit: one number above 0, or a column (or expression) whose unit converts to
    y's. ValueError otherwise."""
    from . import units
    if sigma in (None, ""):
        return None
    n = len(list(yq.values))
    try:
        one = float(sigma)
    except (TypeError, ValueError):
        one = None
    if one is not None:
        if not one > 0:
            raise ValueError("sigma must be above 0 (it was %s)" % sigma)
        return [one] * n
    sq = src.quantity(str(sigma))
    if sq is None:
        raise ValueError("sigma %r is no column or expression of the run" % sigma)
    scale = 1.0
    if sq.unit and yq.unit and not units.same(sq.unit, yq.unit):
        try:
            scale, offset = units.converter(sq.unit, yq.unit)
        except units.UnitError:
            raise ValueError("sigma %s is in %s and the data's %s in %s: a sigma is in the data's unit" % (
                sigma, sq.unit, "y", yq.unit))
        if offset:
            raise ValueError("sigma in %s can't be put in %s by a factor" % (sq.unit, yq.unit))
    return [float(v) * scale for v in sq.values]


def figure(x: Sequence[float], y: Sequence[float], sigma: Optional[Sequence[float]], tx: Sequence[float],
           ty: Sequence[float], res: Dict[str, Any], x_label: str, x_unit: str, y_label: str, y_unit: str,
           title: str) -> bytes:
    """The data over the theory, both in the data's units, with the residuals (data - theory) under them, as PNG."""
    from . import plotting
    from .reports.chart import FIT, PALETTE
    import numpy as np
    xa, ya = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    keep = np.isfinite(xa) & np.isfinite(ya)
    err = np.asarray(sigma, dtype=float)[keep] if sigma is not None else None
    data = plotting.Curve(xa[keep], ya[keep], "data", PALETTE[0], "points", yerr=err)
    order = np.argsort(np.asarray(tx, dtype=float))
    model = plotting.Curve(np.asarray(tx, dtype=float)[order], np.asarray(ty, dtype=float)[order], "theory", FIT,
                           "line")
    top = plotting.Panel([data, model], x_label, x_unit, y_label, y_unit, weight=2.6,
                         x_range=(float(np.nanmin(xa[keep])), float(np.nanmax(xa[keep]))) if keep.any() else None)
    bottom = plotting.Panel([plotting.Curve(np.asarray(res["x"]), np.asarray(res["residuals"]), "", PALETTE[1],
                                            "points")], x_label, x_unit, "data - theory", y_unit, weight=1.0,
                            zero_line=True, x_range=top.x_range)
    return plotting.to_png(plotting.Figure([top, bottom], title))


def compare(rt: Any, run_id: str, theory: str, x: str = "", y: str = "", sigma: Any = None, theory_x: str = "",
            theory_y: str = "", name: str = "") -> Tuple[Optional[bytes], str]:
    """The compare_theory tool: data (run_id's x, y and sigma: a column or expression in y's unit, or one number)
    against a theory (a file of two columns, kept as a theory run first, or a run already kept), on the data's x.
    Returns (the overlay with the residuals under it as PNG, saved with the figures; the words)."""
    from . import datatools
    src = datatools.Source(rt, run_id)
    xq = src.quantity(x) if x else None
    if xq is None:
        raise datatools.ToolError("give x and y: the data's columns (smu.V, R_xx)")
    yq = src.quantity(y)
    try:
        sig = _sigma(src, sigma, yq)
    except ValueError as e:
        raise datatools.ToolError(str(e))
    path = Path(str(theory).strip().strip('"'))
    kept = ""
    if path.suffix and (path.is_file() or path.is_absolute()):   # a file: kept as theory first (import_file)
        try:
            made = import_file(rt, str(path), name)
        except ValueError as e:
            raise datatools.ToolError(str(e))
        tid, kept = made["run"], made["text"].splitlines()[0]
        tx_name, ty_name = theory_x or made["x"], theory_y or made["y"]
    else:   # a run already kept: its own x and first value unless named
        cols = datatools.Source(rt, str(theory)).cols
        tid = datatools.run_id_of(rt, str(theory))
        tx_name = theory_x or next((a["key"] for a in cols.get("axes") or []), x)
        ty_name = theory_y or next((m["key"] for m in cols.get("measures") or [] if not m.get("clock")), "")
    tsrc = datatools.Source(rt, tid)
    txq, tyq = tsrc.quantity(tx_name), tsrc.quantity(ty_name)
    tx, ty = _in(txq, xq.unit or ""), _in(tyq, yq.unit or "")
    xs, ys = [float(v) for v in xq.values], [float(v) for v in yq.values]
    res = chi2(xs, ys, tx, ty, sig)
    from .cards import si
    yu, xu = yq.unit or "", xq.unit or ""
    lines = ([kept] if kept else []) + [
        "%s against theory %s on the data's %s (the theory interpolated there; no free parameters):" % (
            src.run_id, tid, x)]
    left = [w for w in ("%d outside the theory's %s range (%s to %s)" % (res["outside"], x, si(min(tx), xu),
                                                                         si(max(tx), xu)) if res["outside"] else "",
                        "%d with no number" % res["unread"] if res["unread"] else "",
                        "%d whose sigma is not above 0" % res["no_sigma"] if res["no_sigma"] else "") if w]
    if not res["n"]:
        lines.append("no point compared: %s" % "; ".join(left or ["the run has no points"]))
        return None, "\n".join(lines)
    lines.append("  %d points compared%s" % (res["n"], "; left out: %s" % "; ".join(left) if left else ""))
    if res["chi2"] is not None:
        lines.append("  chi² = %.4g over %d points (chi²/N = %.4g)" % (res["chi2"], res["n"], res["chi2_n"]))
    else:
        lines.append("  chi²: give sigma (a column or one number) to weigh the residuals")
    lines.append("  residual rms %s; largest %s at %s = %s" % (si(res["rms"], yu), si(res["worst"], yu), x,
                                                              si(res["worst_x"], xu)))
    png = None
    try:
        png = figure(xs, ys, sig, tx, ty, res, x, xu, y, yu, "%s: data and theory %s" % (y, tid))
        folder = Path(rt.data_dir) / "figures"
        folder.mkdir(parents=True, exist_ok=True)
        from datetime import datetime
        saved = folder / ("%s-compare_theory-%s.png" % (datetime.now().strftime("%Y%m%d-%H%M%S"), tid))
        saved.write_bytes(png)
        lines.append("  the figure (data over theory, residuals under): %s" % saved)
    except Exception:   # the numbers stand without the figure
        pass
    return png, "\n".join(lines)
