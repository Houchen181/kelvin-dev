"""A theory curve beside measured data: kept as theory (a run marked computed, never measured, and not auto-analysed
as data), drawn over the data, and compared on the data's own x values (the theory interpolated there): residuals,
chi^2 with the data's sigma, in one call (the compare_theory tool).

Elena's theory curve became a 'run' analysed like data ('no problems found, signal/noise 183200') and listed with a
'Measured' time, and comparing it with her gate sweep on another grid needed run_python (round 6, F079, F080)."""
from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

THEORY = "theory: computed, not measured"


def read_curve(path: Path) -> Tuple[List[float], List[float]]:
    """A two-column text file's numbers (x, theory): comments (#, %) and lines without two numbers skipped."""
    xs: List[float] = []
    ys: List[float] = []
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.split("#", 1)[0].split("%", 1)[0].strip()
        parts = [p for p in re.split(r"[\s,;]+", line) if p]
        try:
            x, y = float(parts[0]), float(parts[1])
        except (IndexError, ValueError):
            continue
        if math.isfinite(x) and math.isfinite(y):
            xs.append(x)
            ys.append(y)
    if len(xs) < 2:
        raise ValueError("%s has fewer than two rows of two numbers" % Path(path).name)
    return xs, ys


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


def keep(rt: Any, xs: Sequence[float], ys: Sequence[float], x_name: str, x_unit: str, y_name: str, y_unit: str,
         name: str, source: str, digest: str) -> str:
    """The theory curve as a run of its own marked theory (meta kind theory, computed by theory, never simulated
    nor measured), with no automatic analysis: reports badge it 'computed by theory, not measured'. Returns its id."""
    plan_name = re.sub(r"[^\w.-]+", "_", name.strip())[:48] or "theory"
    rec = rt.engine.store.create(plan_name, {"plan": plan_name, "theory": source}, "import",
                                 rt.attribution.get("folder"))
    by = "agent" if rt._actor_now() else "human"
    rec.meta["imported_by"] = by
    rec.meta.update(lab=THEORY, simulated=False, kind="theory", imported=["theory %s" % source],
                    computed={"by": "theory", "source": source, "sha256": digest, "code": [], "from_runs": []})
    rec.set_columns({"axes": [{"key": x_name, "unit": x_unit, "kind": "imported"}],
                     "measures": [{"key": y_name, "unit": y_unit, "kind": "scalar"}]})
    for i, (x, y) in enumerate(zip(xs, ys)):
        rec.add({"i": i, x_name: x, y_name: y})
    rec.finish(status="done", reason=None, points=len(xs), planned_points=len(xs), duration_s=None,
               warnings=["theory: %s, computed, not measured" % source], imported_at=rec.meta.get("started"),
               imported=["theory %s" % source])
    rt.gate.log.write("run_imported", by=by, run=rec.run_id, files=1, uuid=rec.meta.get("uuid"),
                      sha256=digest, theory=source)
    try:
        rt.catalog.add(rec.path)
    except Exception:
        pass   # the catalog finds it at its next look
    return rec.run_id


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
    path = Path(str(theory))
    if path.suffix and path.is_file():
        tx, ty = read_curve(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        tid = keep(rt, tx, ty, theory_x or x, xq.unit or "", theory_y or "theory", yq.unit or "",
                   name or path.stem, path.name, digest)
        tx_name, ty_name, made = theory_x or x, theory_y or "theory", True
    else:
        tsrc = datatools.Source(rt, str(theory))
        tid = tsrc.run_id
        tx_name, ty_name, made = theory_x or x, theory_y, False
        if not ty_name:
            raise datatools.ToolError("give theory_y: the theory run's column")
        tx = [float(v) for v in tsrc.quantity(tx_name).values]
        ty = [float(v) for v in tsrc.quantity(ty_name).values]
    res = chi2([float(v) for v in xq.values], [float(v) for v in yq.values], tx, ty, sig)
    from .cards import si
    yu = yq.unit or ""
    lines = ["%s against theory %s%s, on the data's %s (the theory interpolated there; no free parameters):" % (
        src.run_id, tid, " (kept as theory: computed, not measured)" if made else "", x)]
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
        png, _ = datatools.plot_runs(rt, curves=[{"run": src.run_id, "x": x, "y": y, "label": "data",
                                                  "style": "points"},
                                                 {"run": tid, "x": tx_name, "y": ty_name, "label": "theory",
                                                  "style": "line"}], title="%s: data and theory" % y)
    except Exception:   # the numbers stand without the figure
        png = None
    return png, "\n".join(lines)
