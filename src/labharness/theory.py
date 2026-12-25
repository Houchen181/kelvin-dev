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
    theory's range): {n, left_out, residuals, rms, chi2, chi2_n, worst_x, worst}. No free parameters: chi2_n is chi^2
    over the points compared. chi2 None without sigma."""
    import numpy as np
    order = np.argsort(np.asarray(tx, dtype=float))
    txa, tya = np.asarray(tx, dtype=float)[order], np.asarray(ty, dtype=float)[order]
    xa, ya = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    sa = np.asarray(sigma, dtype=float) if sigma is not None else None
    ok = np.isfinite(xa) & np.isfinite(ya) & (xa >= txa[0]) & (xa <= txa[-1])
    if sa is not None:
        ok &= np.isfinite(sa) & (sa > 0)
    n = int(ok.sum())
    out: Dict[str, Any] = {"n": n, "left_out": int(xa.size - n), "x": xa[ok].tolist()}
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
    done = rt._do("importing data", lambda: rt._imported(table, files, name or Path(files[0]).stem,
                                                        rt.gate.operator, meta=meta, sources=sources))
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


def compare(rt: Any, run_id: str, theory: str, x: str = "", y: str = "", sigma: Any = None, theory_x: str = "",
            theory_y: str = "", name: str = "") -> Tuple[Optional[bytes], str]:
    """The compare_theory tool: data (run_id's x, y and sigma: a column, an expression or one number) against a
    theory (a file of two columns, kept as a theory run first, or a run already kept), on the data's x. Returns (the
    overlay and residuals as PNG, the words)."""
    from . import datatools
    src = datatools.Source(rt, run_id)
    xq = src.quantity(x) if x else None
    if xq is None:
        raise datatools.ToolError("give x and y: the data's columns (smu.V, R_xx)")
    yq = src.quantity(y)
    sig: Optional[List[float]] = None
    if sigma not in (None, ""):
        try:
            sig = [float(sigma)] * len(list(yq.values))
        except (TypeError, ValueError):
            sig = [float(v) for v in src.quantity(str(sigma)).values]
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
    res = chi2([float(v) for v in xq.values], [float(v) for v in yq.values], tx, ty, sig)
    from .cards import si
    yu = yq.unit or ""
    lines = ([kept] if kept else []) + [
        "%s against theory %s on the data's %s (the theory interpolated there; no free parameters):" % (
            src.run_id, tid, x)]
    if not res["n"]:
        lines.append("no data point lies inside the theory's %s range" % x)
        return None, "\n".join(lines)
    lines.append("  %d points compared%s" % (res["n"], "; %d outside the theory's range left out" % res["left_out"]
                                              if res["left_out"] else ""))
    if res["chi2"] is not None:
        lines.append("  chi² = %.4g over %d points (chi²/N = %.4g)" % (res["chi2"], res["n"], res["chi2_n"]))
    else:
        lines.append("  chi²: give sigma (a column or one number) to weigh the residuals")
    lines.append("  residual rms %s; largest %s at %s = %s" % (si(res["rms"], yu), si(res["worst"], yu), x,
                                                              si(res["worst_x"], xq.unit or "")))
    png = None
    try:
        both = {"unit": yu} if yu else {}
        png, _ = datatools.plot_runs(rt, curves=[dict(both, run=src.run_id, x=x, y=y, label="data", style="points"),
                                                 dict(both, run=tid, x=tx_name, y=ty_name, label="theory",
                                                      style="line")], title="%s: data and theory" % y)
    except Exception:   # the numbers stand without the figure
        png = None
    return png, "\n".join(lines)
