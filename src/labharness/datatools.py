"""Kelvin's analysis tools on kept runs (the MCP server's fit_run, plot_runs, export_run and run_python): finding a
run's columns and units, then putting fitting.py, plotting.py, export.py and sandbox.py to work on them.

None of them touches an instrument or waits for the lab. They read runs and write only their own results: a fit into
its run's run.h5 (/fits/<name>), figures into the data folder's figures/, exports into the run's folder, and
run_python's files into its scratch folder."""
from __future__ import annotations

import math
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import expr, rundata
from .cards import trace_x

FIT_S = 60.0               # a fit's time limit
DB_UNITS = ("dB", "dBm", "dBc", "dBV", "dBW")
DEG = ("deg", "°", "degree", "degrees")


class ToolError(ValueError):
    pass


def _np() -> Any:
    try:
        import numpy
    except ImportError:
        raise ToolError("this needs NumPy, which this Kelvin does not have")
    return numpy


def run_id_of(rt: Any, run_id: str) -> str:
    run_id = str(run_id or "").strip() or "last"
    if run_id == "last":
        ids = rt.pick_runs(last=1)
        if not ids:
            raise ToolError("no runs yet")
        return ids[-1]
    return run_id


def chain_columns(rec: Any, measures: Any, table: Any) -> Dict[str, str]:
    """The readings a run's measurement chain names (R_xx = lockin.X / gain / I), put among its columns (table, a
    rundata.Columns) as its plots and assessment show them, in ohms: {name: unit}. A run that swept the excitation
    itself has each point's own current, as its analysis has (analysis.py). Nothing when it carries no chain."""
    from .chain import derived_readings
    np = _np()
    try:
        derive = derived_readings(rec.meta.get("chain"), rec.meta.get("setup"), (rec.snapshots or {}).get("start"),
                                  measures)
    except (TypeError, ValueError, KeyError):
        return {}
    out: Dict[str, str] = {}
    for key, d in derive.items():
        factor, name, unit = d[0], d[1], d[2]
        if key not in table.numbers or name in table.numbers or name in table.texts or name in table.sizes:
            continue
        v = table.numbers[key] * factor
        own = table.numbers.get(getattr(d, "source", ""))
        if own is not None and d.value and np.unique(own[np.isfinite(own)]).size > 1:   # the excitation swept
            with np.errstate(divide="ignore", invalid="ignore"):
                v = np.where(own != 0, table.numbers[key] * factor * d.value / own, np.nan)
        table.numbers[name] = v
        table.order.append(name)
        out[name] = unit
    return out


class Source:
    """One run's data for these tools: its scalar columns as arrays (an expression of them too), its traces, units;
    with the readings its measurement chain names (R_xx), as columns of their own (chain_columns)."""

    def __init__(self, rt: Any, run_id: str):
        self.run_id = run_id_of(rt, run_id)
        try:
            self.folder = rt._run_dir(self.run_id)
            self.rec = rundata.load(self.folder, with_rows=False)
            self.cols = rt._columns(self.rec)
            self.table = rundata.columns(self.folder)
        except KeyError as e:
            raise ToolError(e.args[0] if e.args else "no run %r" % run_id)
        except (OSError, ValueError) as e:
            raise ToolError("run %s can't be read: %s" % (self.run_id, e))
        self.units = {"t": "s", "i": ""}
        for c in (self.cols.get("axes") or []) + (self.cols.get("measures") or []):
            self.units[c["key"]] = c.get("unit") or ""
        self.units.update(chain_columns(self.rec, self.cols.get("measures"), self.table))
        self.kinds = {m["key"]: m.get("kind", "scalar") for m in self.cols.get("measures") or []}
        self.x_units = {m["key"]: m.get("x_unit", "") for m in self.cols.get("measures") or []}
        self._rows: Optional[List[Dict[str, Any]]] = None

    @property
    def axes(self) -> List[str]:
        return [a["key"] for a in self.cols.get("axes") or [] if a.get("kind") != "repeat"]

    @property
    def scalars(self) -> List[str]:
        return [m["key"] for m in self.cols.get("measures") or [] if m.get("kind", "scalar") == "scalar"]

    @property
    def traces(self) -> List[str]:
        return [k for k, kind in self.table.kinds.items() if kind == "trace"]

    def values(self, text: str) -> Tuple[Any, str]:
        """A column, or an expression of the run's columns (expr.py): its values at every point and its unit (an
        expression's as units.of works it out, as the Analysis pane's: r - 1849.92 is in Ω, lockin.X / 1e-6 in µV;
        '' where that can't be told, lockin.X / 2e-8)."""
        np = _np()
        text = str(text or "").strip()
        if text in self.table.numbers:
            return np.asarray(self.table.numbers[text], dtype=float), self.units.get(text, "")
        try:
            v = expr.evaluate(text, self.table.number, np)
        except ValueError as e:
            raise ToolError("%s: %s" % (text, e))
        v = np.asarray(v, dtype=float)
        if v.ndim == 0:
            v = np.full(self.table.n, float(v))
        if v.shape != (self.table.n,):
            raise ToolError("%s doesn't give one value per point" % text)
        from . import units

        def unit_of(key: str) -> str:
            if key not in self.table.numbers:
                raise KeyError(key)
            return self.units.get(key, "")
        return v, units.of(text, unit_of) or ""

    def mask(self, where: str) -> Any:
        np = _np()
        if not where:
            return np.ones(self.table.n, dtype=bool)
        try:
            m = np.asarray(expr.evaluate(where, self.table.number, np))
        except ValueError as e:
            raise ToolError("where: %s" % e)
        if m.dtype != bool:
            raise ToolError("where needs a condition, e.g. smu.V > 1")
        return np.broadcast_to(m, (self.table.n,)).copy()

    def rows(self) -> List[Dict[str, Any]]:
        if self._rows is None:
            self._rows = rundata.load(self.folder).rows
        return self._rows

    def trace(self, key: str, row: Optional[int]) -> Tuple[Any, Any, str, str, int]:
        """One point's trace: (x, y, x unit, y unit, the point). row None: the last point that has one."""
        np = _np()
        if key not in self.traces:
            raise ToolError("%s is not a trace of %s (traces: %s)" % (key, self.run_id, ", ".join(self.traces) or
                                                                      "none"))
        sizes = self.table.sizes[key]
        if row is None:
            have = [i for i, s in enumerate(sizes) if s]
            if not have:
                raise ToolError("%s has no %s trace yet" % (self.run_id, key))
            row = have[-1]
        if not 0 <= int(row) < len(sizes):
            raise ToolError("row must be 0…%d" % (len(sizes) - 1))
        one = rundata.trace_row(self.folder, key, int(row))
        if one is None:
            one = self.rows()[int(row)]
        ys = one.get(key)
        if not isinstance(ys, list) or not ys:
            raise ToolError("%s has no %s trace at row %d" % (self.run_id, key, row))
        xs = trace_x(one, key, len(ys))
        y = np.array([np.nan if v is None else float(v) for v in ys])
        return np.asarray(xs, dtype=float), y, self.x_units.get(key, ""), self.units.get(key, ""), int(row)

# ------------------------------------------------------------------ fit_run


def _numbers(v: Any, what: str) -> Any:
    np = _np()
    try:
        return np.asarray([float("nan") if x is None else float(x) for x in v], dtype=float)
    except (TypeError, ValueError):
        raise ToolError("%s must be a list of numbers" % what)


def _in_unit(values: Any, own: str, asked: str, what: str, notes: List[str]) -> Tuple[Any, str]:
    """A run's values in the unit a fit asked for them, and that unit: converted where they have one of their own (mT
    asked as T is divided by 1000; relabelled, an MR in kOhm and mT was kept as "R0 2.76 Ω, c2 per T²"), taken as
    they are where they have none (said). ToolError for a unit they can't be given in."""
    from . import plotting
    if not asked or asked == own:
        return values, own or asked
    if not own:
        notes.append("%s has no unit of its own: its values are taken to be in %s as they are (scale the expression "
                     "to convert them)" % (what, asked))
        return values, asked
    try:
        factor = plotting.convert(own, asked)
    except ValueError as e:
        raise ToolError("%s: %s" % (what, e))
    if factor != 1.0:
        notes.append("%s converted from %s to %s" % (what, own, asked))
    return values * factor, asked


def fit_run(rt: Any, run_id: str = "last", model: str = "", x: str = "", y: str = "", where: str = "",
            sigma: Any = None, start: Optional[Dict[str, Any]] = None, fix: Optional[Dict[str, Any]] = None,
            bounds: Optional[Dict[str, Any]] = None, x_range: Optional[Sequence[Any]] = None,
            row: Optional[int] = None, phase: str = "", name: str = "", keep: Optional[bool] = None,
            x_values: Optional[Sequence[Any]] = None, y_values: Optional[Sequence[Any]] = None,
            x_unit: str = "", y_unit: str = "") -> Tuple[Optional[bytes], str]:
    """The fit_run tool: (a picture of the fit and its residuals, the fit in words). keep: None keeps it unless it
    failed; True keeps even a failed fit (marked failed); False only looks."""
    from . import fitting, plotting
    np = _np()
    if not str(model or "").strip():
        raise ToolError("say which model: %s, or an expression in x such as a*exp(-x/tau) + c" %
                        ", ".join(fitting.MODELS))
    model = str(model).strip()
    key = fitting.ALIASES.get(model.lower(), model.lower())
    notes: List[str] = []
    power = False   # a line in dB, fitted on its linear power
    src: Optional[Source] = None
    columns: Sequence[str] = ()
    if x_values is not None or y_values is not None:   # numbers given, not a run's (Hc2 against T from several runs)
        if x_values is None or y_values is None:
            raise ToolError("give both x_values and y_values")
        xv, yv = _numbers(x_values, "x_values"), _numbers(y_values, "y_values")
        xu, yu, xn, yn = x_unit, y_unit, "x", "y"
        sig = _numbers(sigma, "sigma") if isinstance(sigma, (list, tuple)) else sigma
        ph = None
        keep = False
    else:
        src = Source(rt, run_id)
        # a run that measured only a trace (Priya's S21): that trace, not "measured no scalar column: say y"
        trace_y = (y or "").strip() in src.traces or (not y and src.traces and (row is not None or not src.scalars))
        if trace_y:
            yn = (y or "").strip() or src.traces[0]
            xv, yv, xu, yu0, r = src.trace(yn, row)
            row = r   # kept with the fit: the point whose trace it was
            xn = "frequency" if xu == "Hz" else "x"
            xv, xu = _in_unit(xv, xu, x_unit, xn, notes)
            yv, yu = _in_unit(yv, yu0, y_unit, yn, notes)
            ph = src.trace(phase, r)[1] if phase else None
            pu = src.units.get(phase, "") if phase else ""
            mask = np.ones(xv.size, dtype=bool)
            sig = sigma if sigma is None or isinstance(sigma, (int, float)) else None
            if isinstance(sigma, str) and sigma.strip():
                raise ToolError("a trace's sigma is one number (the same for every sample)")
            notes.append("data: %s, the trace at row %d" % (yn, r))
        else:
            yn = (y or "").strip() or (src.scalars[0] if src.scalars else "")
            if not yn:
                raise ToolError("%s measured no scalar column: say y (a column or an expression)" % src.run_id)
            # an import's y against the column its analysis told it against (its swept field, not the clock its file
            # kept), so the fit agrees with the assessment
            told = next((s.get("x") for s in (src.rec.analysis or {}).get("series") or [] if s.get("y") == yn
                         and not s.get("group")), None) if src.rec.meta.get("imported") else None
            xn = (x or "").strip() or (told if told in src.table.numbers else src.axes[-1] if src.axes else "t")
            xv, xu = _in_unit(*src.values(xn), x_unit, xn, notes)
            yv, yu0 = src.values(yn)
            yv, yu = _in_unit(yv, yu0, y_unit, yn, notes)
            mask = src.mask(where)
            if isinstance(sigma, str) and sigma.strip():
                sig, su = src.values(sigma)
                if su or yu0:   # in y's unit as fitted (a sigma column without a unit is in y's own)
                    sig, _ = _in_unit(sig, su or yu0, yu, "sigma", [])
            else:
                sig = sigma
            if phase:
                ph, pu = src.values(phase)
            else:
                ph, pu = None, ""
            columns = list(src.table.numbers)
        if isinstance(sig, (int, float)) and not isinstance(sig, bool):
            # one number is in y's own unit too, as a column or an expression is (and as all were in 0.3.59): left as
            # it was, a kOhm column's 0.0004 fitted in Ohm read reduced chi-squared 5.06e+05, "0.0004" 0.506
            sig = _in_unit(float(sig), yu0, yu, "sigma", [])[0]
        if x_range:
            lo, hi = (list(x_range) + [None, None])[:2]
            with np.errstate(invalid="ignore"):
                if lo is not None:
                    mask &= xv >= float(lo)
                if hi is not None:
                    mask &= xv <= float(hi)
        if not mask.any():
            raise ToolError("no points of %s are left in the window (where, x_range)" % src.run_id)
        if mask.sum() < mask.size:
            notes.append("window: %d of %d points%s%s" % (int(mask.sum()), mask.size, " where " + where if where else "",
                                                          " with x in %s" % list(x_range) if x_range else ""))
        xv, yv = xv[mask], yv[mask]
        if isinstance(sig, np.ndarray):
            sig = sig[mask]
        if ph is not None:
            ph = np.asarray(ph, dtype=float)[mask]
    if key == "resonator":   # S21: magnitude (dB or linear) and, when given, phase
        mag = 10 ** (yv / 20) if yu in DB_UNITS else yv
        if yu in DB_UNITS and sig is not None:   # a sigma in dB, as the amplitude's: d|S21| = |S21|·ln10/20·d(dB)
            sig = np.asarray(sig, dtype=float) * mag * (math.log(10) / 20)
        if ph is not None:
            rad = np.deg2rad(ph) if pu in DEG else ph
            yv = mag * np.exp(1j * rad)
            m = fitting.MODELS["resonator"]()
        else:
            yv = mag
            m = fitting._resonator_magnitude()
            notes.append("no phase given: fitted on |S21| alone, so the cable delay and alpha are not fitted")
        if yu in DB_UNITS:
            notes.append("%s in %s fitted as the linear amplitude 10^(dB/20)" % (yn, yu))
        yu = ""
    elif key in fitting.MODELS:
        m = fitting.MODELS[key]()
        if yu in DB_UNITS and key in ("lorentzian", "gaussian", "double_lorentzian"):
            power = True
            yv = 10 ** (yv / 10)   # a resonance is a Lorentzian in power, not in dB
            if sig is not None:    # its sigma in dB too, as the power's: dP = P·ln10/10·d(dB)
                sig = np.asarray(sig, dtype=float) * yv * (math.log(10) / 10)
            notes.append("%s in %s fitted as linear power 10^(dB/10): its widths are linewidths (a fit on dB values "
                         "gives a width of the dB curve, not a linewidth)" % (yn, yu))
            yu = ""
    elif re.fullmatch(r"[A-Za-z_]\w*", model) and model not in columns:   # a name, not an expression in x
        raise ToolError("no model %r; models: %s, or an expression in x such as a*exp(-x/tau) + c" % (
            model, ", ".join(fitting.MODELS)))
    else:
        try:
            m = fitting.expression_model(model, [c for c in columns if c not in (xn,)], xn)
        except fitting.FitError as e:
            raise ToolError(str(e))
    extra = {c: src.values(c)[0][mask] for c in m.columns} if src is not None and m.columns else None
    try:
        result = fitting.fit(m, xv, yv, sig, start, fix, bounds, extra, xu, yu, deadline=time.monotonic() + FIT_S,
                             power=power)
    except fitting.FitError as e:
        raise ToolError(str(e))
    if src is not None and src.rec.meta.get("protocol") in ("cw", "pulsed_odmr"):
        # an ODMR line is told by its FWHM and contrast, never a resonator's Q ("Q (center/FWHM) = 262": Erik)
        result["derived"] = [d for d in result.get("derived") or [] if not str(d.get("name")).startswith("Q ")]
    if key == "resonator" and result.get("failed") and _rises(np, np.abs(yv)):
        notes.append("the notch model is for a dip in S21 (a resonator beside the line); this trace rises at its "
                     "resonance, a transmission peak: fit lorentzian, whose FWHM on the linear power gives the "
                     "loaded Q only (Kelvin has no model of a transmission resonator's internal and coupling Q, which "
                     "need its transmission at resonance calibrated, nor of its photon number)")
    what = "%s vs %s" % (yn, xn)
    lines = (["%s:" % src.run_id] if src else []) + fitting.fit_text(result, what) + ["note: " + n for n in notes]
    if keep is None and src is not None and result.get("failed"):
        lines.append("not kept: the fit failed (keep: true keeps it anyway, marked failed)")
    elif (keep or keep is None) and src is not None:
        lines.append(_keep_fit(rt, src, m, result, name, {
            "model": model, "x": xn, "y": yn, "where": where, "sigma": sigma if isinstance(sigma, (int, float, str))
            else None, "start": start, "fix": fix, "bounds": bounds, "x_range": list(x_range) if x_range else None,
            "row": row, "phase": phase, "x_unit": x_unit, "y_unit": y_unit, "notes": notes or None}))
    picture = None
    try:
        fig = plotting.fit_figure(result, fitting.curve(m, result), xn, yn,
                                  "%s%s fit" % ((src.run_id + ": ") if src else "", result["model"]))
        picture = plotting.to_png(fig)
    except Exception as e:   # the numbers stand without the picture
        lines.append("(no picture: %s)" % e)
    return picture, "\n".join(lines)


def _rises(np: Any, y: Any) -> bool:
    """Whether a trace's largest excursion from its ends' level is upward (a transmission peak, not a notch)."""
    y = y[np.isfinite(y)]
    if y.size < 5:
        return False
    edge = max(2, y.size // 10)
    base = float(np.median(np.concatenate([y[:edge], y[-edge:]])))
    return float(y.max()) - base > base - float(y.min())


def _keep_fit(rt: Any, src: Source, model: Any, result: Dict[str, Any], name: str, spec: Dict[str, Any]) -> str:
    """The fit into the run's run.h5, where a run that has finished keeps it, with who kept it (the agent, for the
    person signed in) and when; then the run's scan report is written again, so it shows the fit (kept fits are the
    run's other fits: the accepted one, analyze_run's, is its result)."""
    from . import fitting
    folder = src.folder
    if not (folder / rundata.RUN_FILE).exists() or not rundata.have_h5():
        return "not kept: this run has no run.h5 yet (it is still being measured, or this Kelvin has no h5py)"
    if rundata.being_recorded(folder):
        return "not kept: the run is still being measured; fit it again once it has finished to keep the fit"
    default = "%s %s" % (spec.get("y") or "", result["model"] if result["model"] != "expression" else "model")
    account = getattr(rt, "user", None)
    try:
        actor = getattr(rt, "_actor_now", None)
        kept = fitting.store(folder, name or default.strip(), result, spec, by="agent", account=account,
                             ai=actor() if actor else None)
    except Exception as e:
        return "not kept: %s" % e
    rt.gate.log.write("fit_kept", by="agent", account=account, run=src.run_id, fit=kept, model=result["model"])
    return "kept in %s as /fits/%s (with its covariance and residuals; run.h5 itself never changes); fit_run again " \
           "with the same name replaces it%s" % (folder / rundata.DERIVED, kept, _report_again(rt, src.run_id))


_REPORTS = threading.Lock()   # a run's scan report, written again by one fit at a time (two may be kept at once)


def _report_again(rt: Any, run_id: str) -> str:
    """The run's scan report written again with its kept fits, where Kelvin keeps scan reports up to date. Never
    fails the fit: it is kept whatever happens to the report."""
    if "scan" not in getattr(rt, "report_kinds", ()) or getattr(rt, "auto_report", "off") == "off":
        return ""
    try:
        with _REPORTS:
            made = rt.write_scan_report(run_id)
    except Exception as e:
        return "; its scan report was not written again: %s" % (str(e).splitlines()[0][:160] if str(e) else e)
    return "; its scan report shows it now (%s)" % ", ".join(made) if made else ""

# ------------------------------------------------------------------ plot_runs


def _slug(text: str) -> str:
    return re.sub(r"[^\w.-]+", "_", text).strip("_")[:40] or "figure"


def _grouped(src: Source, key: str, mask: Any) -> List[Tuple[str, Any]]:
    """One curve per value of a column (an outer axis): (label, mask)."""
    g, unit = src.values(key)
    values = [v for v in dict.fromkeys(g[mask].tolist()) if v == v]
    from .cards import si
    return [("%s = %s" % (key, si(v, unit)), mask & (g == v)) for v in values]


MAX_TRACES = 50   # a trace column's rows drawn a curve each


def _traces(src: Source, key: str, group: str, mask: Any) -> Tuple[List[Tuple[str, Any, Any, Any]], str, str,
                                                                   List[str]]:
    """A trace column a curve per row that has one (where mask holds), each named by the run's axes there ('outer'),
    and its repeat where the sweep was repeated, or by the column given: (the curves as (label, x, y, None), x unit,
    y unit, notes). Rows still named alike (a column given that repeats) are told apart by their row."""
    from .cards import num, si
    named = [(k,) + src.values(k) for k in (src.axes if group == "outer" else [group])]
    have = [i for i, size in enumerate(src.table.sizes[key]) if size and mask[i]]
    if not have:
        raise ToolError("%s has no %s trace where asked" % (src.run_id, key))
    repeats = [src.values(a["key"])[0] for a in src.cols.get("axes") or [] if a.get("kind") == "repeat"
               and group == "outer" and a["key"] in src.table.numbers]
    repeats = [r for r in repeats if len({float(r[i]) for i in have[:MAX_TRACES]}) > 1]   # drawn more than once
    labels = [", ".join(["%s = %s" % (k, si(float(v[i]), u)) for k, v, u in named] +
                        ["repeat %s" % num(float(r[i])) for r in repeats]) or "row %d" % i for i in have[:MAX_TRACES]]
    alike = {lab for lab in labels if labels.count(lab) > 1}
    out, xu, yu = [], "", ""
    for i, label in zip(have, labels):
        xv, yv, xu, yu, _ = src.trace(key, i)
        out.append((label + (" (row %d)" % i if label in alike else ""), xv, yv, None))
    more = ["%s: the first %d of its %d traces (where picks others)" % (key, MAX_TRACES, len(have))] \
        if len(have) > MAX_TRACES else []
    return out, xu, yu, more


def _onto(src: Source, fitted: str, shown: str, axis: str, name: str) -> Tuple[float, float]:
    """How a kept fit's x or y (fitted) maps onto a curve's (shown): (k, c) with shown = k * fitted + c at every point
    of the run (resistance * 1000 is 1000 times resistance). ToolError when the curve isn't one of those."""
    if not fitted or fitted == shown:
        return 1.0, 0.0
    np = _np()
    try:
        a, b = src.values(shown)[0], src.values(fitted)[0]
    except ToolError:
        a = b = None
    if a is not None:
        ok = np.isfinite(a) & np.isfinite(b)
        if ok.sum() >= 2 and float(np.ptp(b[ok])) > 0:
            k, c = np.polyfit(b[ok], a[ok], 1)
            if float(np.max(np.abs(a[ok] - (k * b[ok] + c)))) <= 1e-6 * float(np.max(np.abs(a[ok]))):
                return float(k), float(c)
    raise ToolError("%s was fitted on %s = %s, not %s: draw it on a curve of %s (or a multiple of it)" % (
        name, axis, fitted, shown, fitted))


def _own_units(src: Source, kept: Dict[str, Any], fx: Any, fy: Any, x: Tuple[str, str], y: Tuple[str, str]
               ) -> Tuple[Any, Any]:
    """A kept fit's curve in its columns' own units, where fit_run converted them to units asked for (T for a field
    in mT): x and y are (the curve's column, its unit). A fit kept before fit_run converted (its spec names no unit)
    was fitted on the values as they are."""
    from . import plotting
    np = _np()
    spec = kept.get("spec") if isinstance(kept.get("spec"), dict) else {}
    out = []
    for axis, values, (shown, unit) in (("x", fx, x), ("y", fy, y)):
        values = np.asarray(values, dtype=float)
        asked, key = str(spec.get(axis + "_unit") or ""), str(spec.get(axis) or "")
        own = unit if key in ("", shown) else src.units.get(key, "")
        if asked and own and asked != own:
            try:
                values = values * plotting.convert(asked, own)
            except ValueError:
                pass
        out.append(values)
    return out[0], out[1]


def _before_steps(steps: Sequence[Any]) -> Optional[Tuple[float, float]]:
    """What the Analysis pane's steps did to the values a fit was kept on, where they only cropped, binned, smoothed or
    scaled them: (k, c), the fitted values being k * the column's + c (a scale to µV: 1e6, 0). None after any other
    step (a derivative, a background taken off, normalized): the fitted values are no map of the column's."""
    k, c = 1.0, 0.0
    for s in steps:
        op = str(s.get("op") or "").strip().lower() if isinstance(s, dict) else ""
        if op in ("crop", "bin", "smooth"):
            continue
        if op != "scale":
            return None
        try:
            factor = 1.0 if s.get("factor") in (None, "") else float(s["factor"])
            offset = float(s.get("offset") or 0.0)
        except (TypeError, ValueError):
            return None
        k, c = k * factor, c * factor + offset
    return (k, c) if k and math.isfinite(k) and math.isfinite(c) else None


def plot_runs(rt: Any, curves: Optional[List[Dict[str, Any]]] = None, title: str = "", x_label: str = "",
              y_label: str = "", x_unit: str = "", y_unit: str = "", x_log: bool = False, y_log: bool = False,
              x_range: Optional[Sequence[Any]] = None, y_range: Optional[Sequence[Any]] = None,
              heat_map: Optional[Dict[str, Any]] = None, formats: Optional[Sequence[str]] = None,
              name: str = "") -> Tuple[Optional[bytes], str]:
    """The plot_runs tool: (the figure as PNG, its caption and the files it was saved as)."""
    from . import plotting
    from .fitting import kept_curve, stored
    from .reports.chart import FIT
    np = _np()
    curves = list(curves or [])
    if not curves and not heat_map:
        curves = [{"run": "last"}]
    drawn: List[plotting.Curve] = []
    owners: List[Tuple[Any, Any]] = []   # each kept fit's curve, and the one curve it was fitted to (None: several)
    notes: List[str] = []
    xs_seen: List[str] = []
    ys_seen: List[str] = []
    units_y: List[str] = []
    units_x: List[str] = []
    fixed = {"x": False, "y": False}   # a column shown in the unit asked for (µV), not rescaled to another prefix
    several = len({str(c.get("run") or "last") for c in curves if isinstance(c, dict)}) > 1
    for n, spec in enumerate(curves):
        if not isinstance(spec, dict):
            raise ToolError("each curve is an object such as {run: 'last', x: 'smu.V', y: 'lockin.X / smu.I'}")
        src = Source(rt, str(spec.get("run") or "last"))
        y = str(spec.get("y") or "").strip()
        row = spec.get("row")
        unit_given = str(spec.get("unit") or y_unit or "")
        group = str(spec.get("group") or "").strip()
        if (y and y in src.traces) or (not y and src.traces and (row is not None or not src.scalars)):
            key = y or src.traces[0]
            named = str(spec.get("label") or ("%s %s" % (src.run_id, key) if several else key))
            if group:   # a curve per row
                pieces, xu, yu, more = _traces(src, key, group, src.mask(str(spec.get("where") or "")))
                notes += more
            else:
                xv, yv, xu, yu, r = src.trace(key, None if row is None else int(row))
                pieces = [(str(spec.get("label") or ("%s (row %d)" % (named, r) if len(src.table.sizes[key]) > 1
                                                     else named)), xv, yv, None)]
                notes.append("%s of %s: the trace at row %d" % (key, src.run_id, r))
            xn, yn = ("frequency" if xu == "Hz" else "x"), key
        else:
            xn = str(spec.get("x") or "").strip() or (src.axes[-1] if src.axes else "t")
            yn = y or (src.scalars[0] if src.scalars else "")
            if not yn:
                raise ToolError("%s measured no scalar column: say y" % src.run_id)
            xv, xu = src.values(xn)
            yv, yu = src.values(yn)
            ev = src.values(str(spec["errors"]))[0] if spec.get("errors") else None
            mask = src.mask(str(spec.get("where") or ""))
            if group == "outer":
                group = src.axes[0] if len(src.axes) > 1 else ""
            named = str(spec.get("label") or ("%s %s" % (src.run_id, yn) if several else yn))
            pieces = [(label, xv[m], yv[m], ev[m] if ev is not None else None)
                      for label, m in (_grouped(src, group, mask) if group else [(named, mask)])]
        factor = 1.0
        # a column's unit asked for is the axis's; values with none, in a unit given with its prefix (µV), stay in it,
        # and in a bare one (V) take the axis's prefix as a column's would
        fixed["y"] = fixed["y"] or bool(unit_given and (yu or plotting.prefixed(unit_given)))
        fixed["x"] = fixed["x"] or bool(x_unit and (xu or plotting.prefixed(x_unit)))
        for what, own, given in ((xn, xu, x_unit), (yn, yu, unit_given)):
            if given and not own:   # values that have no unit are in the one given as they are: never converted
                notes.append("%s has no unit of its own: its values are taken to be in %s as they are (scale the "
                             "expression to convert them)" % (what, given))
        if yu and unit_given and unit_given != yu:
            try:
                factor = plotting.convert(yu, unit_given)
            except ValueError as e:
                raise ToolError("%s: %s" % (yn, e))
        shown_unit = unit_given or yu
        xfactor = 1.0
        if xu and x_unit and x_unit != xu:
            try:
                xfactor = plotting.convert(xu, x_unit)
            except ValueError as e:
                raise ToolError("%s: %s" % (xn, e))
        style = str(spec.get("style") or "line")
        if style not in ("line", "points", "both"):
            raise ToolError("style is line, points or both")
        for label, xs, ys, es in pieces:
            drawn.append(plotting.Curve(xs * xfactor, ys * factor, label, "", style,
                                        es * factor if es is not None else None))
        mine = drawn[-1] if len(pieces) == 1 else None
        if spec.get("fit"):
            fits = {f["name"]: f for f in stored(src.folder, with_data=True)}
            f = fits.get(str(spec["fit"]))
            if f is None:
                raise ToolError("%s keeps no fit %r (it keeps: %s)" % (src.run_id, spec["fit"], ", ".join(fits) or
                                                                       "none"))
            fx, fy = kept_curve(f)
            fx, fy = _own_units(src, f, fx, fy, (xn, xu), (yn, yu))
            if yu in DB_UNITS and f.get("y_unit") not in DB_UNITS:
                # fitted on the column's linear values (fit_run and the Analysis pane fit a line in dB on its power,
                # a resonator on its |S21|): drawn in dB again, over the curve, not in linear power along its bottom
                fy = np.asarray(fy, dtype=float)
                if np.any(fy <= 0):   # in dB it plunges toward the crossing, then has no value (Priya's "cliff")
                    notes.append("%s fits a power at or below zero over part of its range: in dB it falls away there, "
                                 "and is drawn only where its power is above zero" % f["name"])
                with np.errstate(divide="ignore", invalid="ignore"):
                    fy = (20 if f.get("model") == "resonator" else 10) * np.log10(fy)
            fitted = f.get("spec") if isinstance(f.get("spec"), dict) else {}   # drawn as the curve scales its x and y
            fx, fy = np.asarray(fx, dtype=float), np.asarray(fy, dtype=float)
            steps = fitted.get("steps") if isinstance(fitted.get("steps"), list) else []
            undo = _before_steps(steps)   # fitted in the Analysis pane after its steps: their scale undone first
            if undo is None:
                notes.append("%s was fitted after the Analysis pane's steps (%s): drawn as fitted, on the values they "
                             "made, not mapped onto %s" % (f["name"], ", ".join(
                                 str(st.get("op")) for st in steps if isinstance(st, dict)), yn))
            else:
                fy = (fy - undo[1]) / undo[0]
                kx, cx = _onto(src, str(fitted.get("x") or ""), xn, "x", f["name"])
                ky, cy = _onto(src, str(fitted.get("y") or ""), yn, "y", f["name"])
                fx, fy = fx * kx + cx, fy * ky + cy
            model = "" if f.get("model") in (None, "", "expression") else " %s" % f["model"]   # its curve's, by name
            drawn.append(plotting.Curve(np.asarray(fx) * xfactor, np.asarray(fy) * factor, "%s%s fit (%s%s)" % (
                named, model, f["name"], ", failed" if f.get("failed") else ""), FIT, "fit"))
            owners.append((drawn[-1], mine))
            if f.get("failed"):
                notes.append("the kept fit %s failed (%s): it is no result" % (f["name"], f["failed"]))
        xs_seen.append(xn)
        ys_seen.append(yn)
        units_y.append(shown_unit)
        units_x.append(x_unit or xu)
    real = [c for c in drawn if c.style != "fit"]
    for c, color in zip(real, plotting.colors_for(len(real))):
        c.color = color
    for fit, owner in owners:   # each fit in its curve's color; a curve alone has its fit dark, over it
        if owner is not None and len(real) > 1:
            fit.color = owner.color
    if len(drawn) == len(real) == 1 and not any(isinstance(c, dict) and c.get("label") for c in curves):
        real[0].label = ""   # one curve, no label given: the axis names it, and no legend
    if len(set(plotting.spelled(u) for u in units_y if u)) > 1:   # Ohm and Ω are one unit
        notes.append("the curves are in different units (%s) on one axis" % ", ".join(sorted(set(u for u in units_y
                                                                                                if u))))
    heat = None
    if heat_map:
        heat, hx, hy, hux, huy, more = _heat(rt, heat_map)
        notes += more
        xs_seen.append(hx)
        ys_seen.append(hy)
        units_x.append(hux)
        units_y.append(huy)
    lim = lambda r: tuple((list(r) + [None, None])[:2]) if r else None   # noqa: E731
    # several curves' names side by side, never " / ": "(a + b + c) / 3 / scan1.x" read as a division (Kenji)
    panel = plotting.Panel(drawn, x_label or "; ".join(dict.fromkeys(xs_seen)), x_unit or (units_x[0] if units_x
                                                                                            else ""),
                           y_label or "; ".join(dict.fromkeys(ys_seen)), units_y[0] if units_y else "",
                           bool(x_log), bool(y_log), lim(x_range), lim(y_range), heat, x_fixed=fixed["x"],
                           y_fixed=fixed["y"])
    for c in drawn:
        if (x_log and np.any(np.asarray(c.xs) <= 0)) or (y_log and np.any(np.asarray(c.ys) <= 0)):
            notes.append("values at or below 0 are left out on a log axis")
            break
    fig = plotting.Figure([panel], title or (heat_map and "map") or "", notes=list(dict.fromkeys(notes)))
    formats = [f.lower().lstrip(".") for f in (formats or ["png"])]
    bad = [f for f in formats if f not in plotting.FORMATS]
    if bad:
        raise ToolError("formats are png, svg and pdf, not %s" % ", ".join(bad))
    folder = Path(rt.data_dir) / "figures"
    folder.mkdir(parents=True, exist_ok=True)
    stem = "%s-%s" % (datetime.now().strftime("%Y%m%d-%H%M%S"),
                      _slug(name or title or (ys_seen[0] if ys_seen else "figure")))
    base, n = stem, 1
    while any((folder / ("%s.%s" % (base, f))).exists() for f in ("json",) + tuple(plotting.FORMATS)):
        n += 1   # never over a figure made in the same second under the same name: its files and record were replaced
        base = "%s-%d" % (stem, n)
    saved = []
    from . import derivations
    sources: List[Dict[str, Any]] = []
    asked = [dict(c) for c in curves or [] if isinstance(c, dict)]
    for c in asked:   # each run by its id (not "last"), so the record draws the same figure again
        try:
            c["run"] = run_id_of(rt, str(c.get("run") or "last"))
            if c["run"] not in [s["run"] for s in sources]:
                sources.append(derivations.source(rt, c["run"]))
        except (KeyError, ToolError):
            pass
    heat = dict(heat_map) if isinstance(heat_map, dict) else None
    if heat:
        try:
            heat["run"] = run_id_of(rt, str(heat.get("run") or "last"))
            sources.append(derivations.source(rt, heat["run"]))
        except (KeyError, ToolError):
            pass
    fid = str(__import__("uuid").uuid4())
    png = derivations.tag_png(plotting.to_png(fig), "%s %s" % (fid, base))
    for f in formats:
        path = folder / ("%s.%s" % (base, f))
        path.write_bytes(png if f == "png" else plotting.RENDER[f](fig))
        saved.append(str(path))
    actor = getattr(rt, "_actor_now", None)
    spec = {"curves": asked or None, "title": title, "x_label": x_label, "y_label": y_label, "x_unit": x_unit,
            "y_unit": y_unit, "x_log": x_log, "y_log": y_log, "x_range": list(x_range) if x_range else None,
            "y_range": list(y_range) if y_range else None, "heat_map": heat, "formats": formats, "name": name}
    derivations.keep_figure(folder, base, spec, sources, [Path(s).name for s in saved], "agent",
                            getattr(rt, "user", None), actor() if actor else None, fid)
    rt.gate.log.write("figure", by="agent", files=[Path(s).name for s in saved], figure=fid,
                      runs=[s["run"] for s in sources] or None)
    return png, plotting.caption(fig) + "\nsaved: " + "; ".join(saved) + "\nits record: %s.json (its runs and how it " \
        "was drawn: rebuild_figure draws it again)" % base


def rebuild_figure(rt: Any, figure: str) -> Tuple[Optional[bytes], str]:
    """A saved figure drawn again from the raw data its record names, once each run is checked to be as it was
    sealed (derivations.py)."""
    from . import derivations
    try:
        _, record = derivations.find_figure(Path(rt.data_dir) / "figures", figure)
    except KeyError as e:
        raise ToolError(e.args[0])
    problems = derivations.check_sources(rt, record.get("runs") or [])
    if problems:
        raise ToolError("not rebuilt: " + "; ".join(problems))
    spec = dict(record.get("spec") or {})
    spec["name"] = "%s rebuilt" % (spec.get("name") or record.get("figure") or "figure")
    png, text = plot_runs(rt, **spec)
    return png, "rebuilt %s from %d run%s, each as it was sealed\n%s" % (
        record.get("figure"), len(record.get("runs") or []), "" if len(record.get("runs") or []) == 1 else "s", text)


def _heat(rt: Any, spec: Dict[str, Any]) -> Tuple[Any, str, str, str, str, List[str]]:
    """A heat map's color, its axes' names and units, and what the caption adds."""
    from . import plotting
    from .pictures import grid_binned
    src = Source(rt, str(spec.get("run") or "last"))
    if len(src.axes) < 2 and not (spec.get("x") and spec.get("y")):
        raise ToolError("%s swept one axis: a heat map needs two (give x and y)" % src.run_id)
    xn = str(spec.get("x") or src.axes[-1])
    yn = str(spec.get("y") or src.axes[0])
    zn = str(spec.get("z") or (src.scalars[0] if src.scalars else ""))
    if not zn:
        raise ToolError("say z, the value to color")
    xv, xu = src.values(xn)
    yv, yu = src.values(yn)
    zv, own = src.values(zn)
    notes: List[str] = []
    zu = str(spec.get("unit") or "") or own
    if own and zu != own:   # converted, as a curve's y is: the unit's name alone once put V's values on a µV scale
        try:
            zv = zv * plotting.convert(own, zu)
        except ValueError as e:
            raise ToolError("%s: %s" % (zn, e))
    elif zu and not own:
        notes.append("%s has no unit of its own: its values are taken to be in %s as they are (scale the expression "
                     "to convert them)" % (zn, zu))
    fixed = bool(spec.get("unit")) and bool(own or plotting.prefixed(zu))   # shown in the unit asked for
    mask = src.mask(str(spec.get("where") or ""))
    rows = [{"x": a, "y": b, "z": c} for a, b, c, m in zip(xv.tolist(), yv.tolist(), zv.tolist(), mask) if m]
    grid = grid_binned(rows, "y", "x", "z")
    if grid is None:
        raise ToolError("the points of %s don't form a grid over %s and %s" % (src.run_id, xn, yn))
    outs, ins, z, step = grid
    if step is not None:
        from .cards import si
        notes.append("%s binned in steps of %s (read as it moved, it never takes the same values at two %s); a "
                     "cell measured more than once shows its latest point" % (xn, si(step, xu), yn))
    return plotting.Heat(ins, outs, z, zn, zu, bool(spec.get("log")), fixed), xn, yn, xu, yu, notes

# ------------------------------------------------------------------ export_run


def export_run(rt: Any, run_id: str = "last", format: str = "csv") -> str:   # noqa: A002 - the tool's own word
    from . import export
    rid = run_id_of(rt, run_id)
    try:
        folder = rt._run_dir(rid)
    except KeyError as e:
        raise ToolError(e.args[0] if e.args else "no run %r" % run_id)
    try:
        paths, notes = export.export(folder, format)
    except export.ExportError as e:
        raise ToolError(str(e))
    except ImportError:
        raise ToolError("%s needs NumPy, which this Kelvin does not have (csv and xlsx don't)" % format)
    rt.gate.log.write("export", by="agent", run=rid, files=[p.name for p in paths])
    live = " (a snapshot: the run is still being measured)" if rundata.being_recorded(folder) else ""
    return "\n".join(["%s exported%s:" % (rid, live)] + ["  %s (%s)" % (p, _size(p.stat().st_size)) for p in paths] +
                     ["left out: " + n for n in notes] +
                     ["The person can also download it from the run's tab in the Runs pane (CSV, Excel, NumPy)."])


def _size(n: int) -> str:
    for unit in ("bytes", "kB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%d %s" % (n, unit) if unit == "bytes" else "%.1f %s" % (n, unit)
        n /= 1024.0
    return "%d" % n


# ------------------------------------------------------------------ run_python


def run_python(rt: Any, code: str, runs: Optional[Sequence[str]] = None, timeout_s: float = 60.0
               ) -> Tuple[List[bytes], str]:
    """The run_python tool: (the pictures it made, what it printed and saved)."""
    from . import sandbox
    names = [str(r) for r in (runs if runs is not None else ["last"]) if str(r).strip()]
    folders: Dict[str, Path] = {}
    for name in names:
        rid = run_id_of(rt, name)
        try:
            folders[rid] = rt._run_dir(rid)
        except KeyError as e:
            raise ToolError(e.args[0] if e.args else "no run %r" % name)
    gen = rt.gate.stop_generation
    call = getattr(getattr(rt, "_client", None), "call", None)

    def stopped() -> bool:   # a person's Stop, or the MCP client cancelling the call
        return rt.gate.stop_generation != gen or bool(call is not None and call.cancelled)
    out = sandbox.run(code, folders, Path(rt.data_dir) / "python", timeout_s=timeout_s, stopped=stopped)
    # Kelvin's own record of what ran: the runs it read and its code's SHA-256 as written before it ran, which
    # import_data trusts over anything in its folder (the code may rewrite that)
    rt.gate.log.write("run_python", by="agent", runs=list(folders), seconds=round(out.seconds, 2),
                      status=out.status, folder=str(out.folder), code_chars=len(code or ""),
                      code_sha256=out.code_sha256 or None)
    return out.images, out.text()
