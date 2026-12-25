"""A resonator power sweep to the result a paper shows, from one call: a per-power table (power, photon number n, fr,
Ql, Qi, Qc, each with its error and its row's warnings), the rows that are noisy or failed flagged and kept out of the
trend, a journal figure of Qi against n (log x, error bars, the TLS fit of the clean rows, several runs overlaid) and
a CSV; the table and figure kept for the run's report and ELN (fieldtables.keep).

Each row is fitted by fit_run's each_row (datatools.fit_run, kept as "<name> @ <row>"); this module only reads those
fits back and judges each row once (row_flags): a row with NOISY_DB of noise per point or more, a failed fit, one no
better than a flat line, or a Qi with an error over half its value stays out of the trend and says why."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .fieldtables import FieldError, _g, keep, save_files

TREND_MIN = 4      # clean rows from which the TLS fit of Qi against n is made
LOOSE = 0.5        # a Qi whose error is over this share of its value says nothing of the trend


def _np() -> Any:
    import numpy
    return numpy


def _value(fit: Dict[str, Any], name: str) -> Tuple[Optional[float], Optional[float]]:
    """A kept fit's parameter or derived value by its name's first word (Qi for "Qi (internal)")."""
    for p_name, v, e in zip(fit.get("params") or [], fit.get("values") or [], fit.get("errors") or []):
        if p_name == name:
            return _num(v), _num(e)
    for d in fit.get("derived") or []:
        if str(d.get("name", "")).split(" (")[0] == name:
            return _num(d.get("value")), _num(d.get("error"))
    return None, None


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def row_flags(noise_db: Optional[float], failed: str, p_flat: Optional[float], qi: Optional[float],
              qi_err: Optional[float], n: Optional[float]) -> List[str]:
    """Why a row stays out of the Qi(n) trend ([] for a row that goes in), the one place that is decided."""
    from .analysis import NOISY_DB
    from .fitting import SIGNIFICANT
    why = []
    if noise_db is not None and noise_db >= NOISY_DB:
        why.append("noisy (%.2g dB per point)" % noise_db)
    if failed:
        why.append("fit failed (%s)" % failed)
    elif p_flat is not None and p_flat > SIGNIFICANT:
        why.append("no better than a flat line")
    if qi is None:
        why.append("no Qi")
    elif qi_err is None or qi_err > LOOSE * abs(qi):
        why.append("Qi undetermined")
    if n is None or n <= 0:
        why.append("no photon number")
    return why


def tls_fit(n: Sequence[float], qi: Sequence[float], qi_err: Sequence[float], fr_hz: Optional[float] = None,
            t_k: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """The TLS law fitted to clean rows' Qi against n (fitting's tls model, beta held at 0.5), None under TREND_MIN."""
    from . import fitting
    np = _np()
    x, y, s = (np.asarray(a, dtype=float) for a in (n, qi, qi_err))
    if x.size < TREND_MIN:
        return None
    fix = {k: v for k, v in (("fr", fr_hz), ("T", t_k)) if v}
    try:
        return fitting.fit(fitting.MODELS["tls"](), x, y, s, None, fix or None, None, None, "", "")
    except fitting.FitError:
        return None


def sweep_rows(fits: List[Dict[str, Any]], powers: List[Optional[float]], noise: List[Optional[float]]
               ) -> List[Dict[str, Any]]:
    """Each row of the sweep as the table shows it: its power, n, fr, Ql, Qi, Qc with errors, warnings and flags."""
    rows = []
    for fit, power, nz in zip(fits, powers, noise):
        vals = {k: _value(fit, k) for k in ("photon number n", "fr", "Ql", "Qi", "Qc")}
        n, qi = vals["photon number n"], vals["Qi"]
        flags = row_flags(nz, str(fit.get("failed") or ""), _num(fit.get("p_flat")), qi[0], qi[1], n[0])
        warns = [str(w) for w in fit.get("warnings") or [] if not str(w).startswith("not significant")]
        rows.append({"power": power, "n": n, "fr": vals["fr"], "Ql": vals["Ql"], "Qi": qi, "Qc": vals["Qc"],
                     "noise_db": nz, "flags": flags, "warnings": warns, "x_unit": fit.get("x_unit") or ""})
    return rows


def _noise_db(np: Any, y: Any, unit: str) -> Optional[float]:
    from .analysis import noise_estimate
    y = np.asarray(y, dtype=float)
    if unit not in ("dB", "dBm"):
        y = 20 * np.log10(np.abs(y[np.abs(y) > 0]))
    y = y[np.isfinite(y)]
    return float(noise_estimate(y)) if y.size >= 5 else None


def power_sweep(rt: Any, run_id: Any = "last", model: str = "", y: str = "", phase: str = "",
                fix: Optional[Dict[str, Any]] = None, name: str = "", tls: bool = True) -> Tuple[Optional[bytes], str]:
    """The resonator_power_sweep tool: every run named ("a, b" overlays them) fitted row by row with fit_run's
    each_row, its table and Qi(n) figure made, kept for its report and ELN, with a CSV."""
    from . import datatools, fitting, plotting
    np = _np()
    ids = [r for r in datatools._run_names(run_id)] if not isinstance(run_id, list) else list(run_id)
    fix = dict(fix or {})
    t_k = fix.pop("T", None)
    out_lines: List[str] = []
    curves: List[Any] = []
    csv_rows: List[List[Any]] = []
    colors = plotting.colors_for(max(1, len(ids)))
    every: List[Tuple[str, List[Dict[str, Any]], Optional[Dict[str, Any]]]] = []
    for k, rid in enumerate(ids):
        try:
            picked = datatools.pick(rt, rid, "", y, "", None, "outer", "", one=False, tool="resonator_power_sweep")
        except datatools.ToolError as e:
            raise FieldError(str(e))
        src = picked.src
        if len(picked.pieces) < 2:
            raise FieldError("%s has %d trace: a power sweep has one per power" % (src.run_id, len(picked.pieces)))
        ph = phase or next((m["key"] for m in src.cols.get("measures") or []
                            if m["key"] == picked.yn + "_phase"), "")
        mdl = model
        if not mdl:
            mid = picked.pieces[len(picked.pieces) // 2]
            mag = np.asarray(mid.y, dtype=float)
            mag = 10 ** (mag / 20) if picked.yu in ("dB", "dBm") else np.abs(mag)
            mdl = "transmission_resonator" if fitting.peak_or_dip(mag, mid.x) > 0 else "resonator"
        base = fitting.fit_name(name or "power sweep")
        try:
            _, text = datatools.fit_run(rt, src.run_id, mdl, "", picked.yn, "", None, None, fix or None, None, None,
                                        None, ph, base, True, each_row=True)
        except datatools.ToolError as e:
            raise FieldError("%s: %s" % (src.run_id, e))
        stored = {f.get("spec", {}).get("row"): f for f in fitting.stored(src.folder)
                  if str(f.get("name", "")).startswith(base + " @ ")}
        axis = next((a for a in src.axes if a != picked.xn), "")
        fits, powers, noise = [], [], []
        for piece in picked.pieces:
            fit = stored.get(piece.row)
            if fit is None:
                continue
            fits.append(fit)
            col = src.table.number(axis) if axis in src.table.numbers else None
            powers.append(float(col[piece.row]) if col is not None and piece.row is not None else None)
            noise.append(_noise_db(np, piece.y, picked.yu or ""))
        rows = sweep_rows(fits, powers, noise)
        if not rows:
            raise FieldError("%s: no row could be fitted:\n%s" % (src.run_id, text[:600]))
        clean = [r for r in rows if not r["flags"]]
        frs = [r["fr"][0] * fitting.HERTZ.get(r["x_unit"], 1.0) for r in clean if r["fr"][0]]
        law = tls_fit([r["n"][0] for r in clean], [r["Qi"][0] for r in clean], [r["Qi"][1] for r in clean],
                      float(np.median(frs)) if frs else None, t_k) if tls else None
        every.append((src.run_id, rows, law))
        label = src.run_id if len(ids) > 1 else "Qi"
        xs = [r["n"][0] for r in clean]
        curves.append(plotting.Curve(xs, [r["Qi"][0] for r in clean], label, colors[k], "points",
                                     [r["Qi"][1] for r in clean]))
        out = [r for r in rows if r["flags"] and r["n"][0] and r["Qi"][0] and r["n"][0] > 0]
        if out:
            curves.append(plotting.Curve([r["n"][0] for r in out], [r["Qi"][0] for r in out],
                                         "left out" if len(ids) == 1 else "%s, left out" % src.run_id, colors[k],
                                         "points", None, hollow=True))
        if law is not None and not law.get("failed"):
            gx = list(np.geomspace(min(xs), max(xs), 120))
            gy = fitting.MODELS["tls"]().f(np.asarray(gx), {p["name"]: p["value"] for p in law["params"]})
            curves.append(plotting.Curve(gx, list(gy), "TLS fit", colors[k], "fit"))
        csv_rows += [[src.run_id, _g(r["power"]), _g(r["n"][0]), _g(r["n"][1]), _g(r["fr"][0]), _g(r["fr"][1]),
                      _g(r["Ql"][0]), _g(r["Ql"][1]), _g(r["Qi"][0]), _g(r["Qi"][1]), _g(r["Qc"][0]), _g(r["Qc"][1]),
                      "no" if r["flags"] else "yes", "; ".join(r["flags"] + r["warnings"])] for r in rows]
        out_lines += _said(src.run_id, rows, law, axis)
        _keep_run(rt, src, rows, law, axis)
    fig = plotting.Figure([plotting.Panel(curves, fitting.PHOTONS, "", "Q_{i}", "", x_log=True)],
                          "Qi against photon number" + ("" if len(ids) > 1 else ": %s" % ids[0]),
                          style=plotting.style_of("journal"))
    header = ["run", "power (dBm)", "n", "n_err", "fr", "fr_err", "Ql", "Ql_err", "Qi", "Qi_err", "Qc", "Qc_err",
              "in trend", "flags and warnings"]
    saved = save_files(rt, "%s-Qi_vs_n" % ("_".join(i.split("-", 2)[-1] for i in ids[:3])), fig, csv_rows, header)
    out_lines += ["saved (journal style, log n axis, error bars): " + "; ".join(saved),
                  "kept for each run's report and ELN"]
    return plotting.to_png(fig), "\n".join(out_lines)


def _row_cells(r: Dict[str, Any]) -> List[str]:
    from .fitting import fmt

    def f(pair: Tuple[Optional[float], Optional[float]], unit: str = "") -> str:
        return fmt(pair[0], pair[1], unit) if pair[0] is not None else "-"
    return [_g(r["power"]), f(r["n"]), f(r["fr"], r["x_unit"]), f(r["Ql"]), f(r["Qi"]), f(r["Qc"]),
            "; ".join(r["flags"] + r["warnings"]) or "in trend"]


def _said(run_id: str, rows: List[Dict[str, Any]], law: Optional[Dict[str, Any]], axis: str) -> List[str]:
    from . import fitting
    lines = ["%s: %d powers, %d in the Qi(n) trend" % (run_id, len(rows), sum(not r["flags"] for r in rows)),
             "  power | n | fr | Ql | Qi | Qc | flags"]
    lines += ["  " + " | ".join(_row_cells(r)) for r in rows]
    if law is None:
        lines.append("no TLS fit: it needs %d clean rows or more" % TREND_MIN)
    else:
        lines += fitting.fit_text(law, "Qi vs n (clean rows)")
    return lines


def _keep_run(rt: Any, src: Any, rows: List[Dict[str, Any]], law: Optional[Dict[str, Any]], axis: str) -> None:
    from . import fitting
    header = ["%s (dBm)" % (axis or "power"), "n", "fr", "Ql", "Qi", "Qc", "flags"]
    clean = [r for r in rows if not r["flags"]]
    series = [{"name": "Qi", "xs": [r["n"][0] for r in clean], "ys": [r["Qi"][0] for r in clean]}]
    summary = "Qi from %s to %s over n = %s to %s (%d clean rows of %d)" % (
        fitting.fmt(min(r["Qi"][0] for r in clean), None, ""), fitting.fmt(max(r["Qi"][0] for r in clean), None, ""),
        fitting.fmt(min(r["n"][0] for r in clean), None, ""), fitting.fmt(max(r["n"][0] for r in clean), None, ""),
        len(clean), len(rows)) if clean else "no clean row"
    if law is not None and not law.get("failed"):
        np = _np()
        xs = series[0]["xs"]
        gx = list(np.geomspace(min(xs), max(xs), 60))
        gy = fitting.MODELS["tls"]().f(np.asarray(gx), {p["name"]: p["value"] for p in law["params"]})
        series.append({"name": "TLS fit", "xs": gx, "ys": [float(v) for v in gy], "fit": True})
        low = next((d for d in law["derived"] if d["name"].startswith("Qi at low power")), None)
        if low:
            summary += "; TLS fit: Qi at low power %s" % fitting.fmt(low["value"], low["error"], "")
    table = {"title": "Power sweep: Qi, Qc and n at each power (flagged rows kept out of the trend)",
             "header": header, "rows": [_row_cells(r) for r in rows],
             "warnings": sorted({w for r in rows for w in r["warnings"]})[:3]}
    chart = {"title": "Qi", "x": fitting.PHOTONS, "x_unit": "", "y_unit": "", "x_log": True, "series": series,
             "summary": summary, "caption": "log n axis; flagged rows left out"}
    keep(src.folder, "power_sweep", {"table": table, "chart": chart, "lead": summary})
    from .fieldtables import _report_again
    _report_again(rt, src.run_id)
