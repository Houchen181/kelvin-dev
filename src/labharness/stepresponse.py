"""A set point's step response, leg by leg: its time constant, when it settles into a band (the band stated), its
overshoot, and the rms and drift once settled. Every surface takes it from here: the automatic analysis of a run that
steps a set point and reads it back (into), the step_response tool (of_run), and card time estimates (measured_tau).

Tom's controller steps needed hand-written run_python for each of these; Kelvin's "arrived" meant only the card's 50 mK
tolerance, the true 10 mK settle coming 27 s later (round 6, F148, F145).

tau is the time from the step to 63.2 % of it (1 - 1/e), read off the data without a model: a first-order response's
time constant exactly, and for any other shape the rise time it is defined by. A leg that stalls short of its set
point (flat, outside the band, at its end) has none: 63 % of a step it never made is no time constant. The band is
+-max(3 x the rms of the leg's last quarter, 0.2 % of the step) unless one is given; settled means inside it from then
to the leg's end. Overshoot is the peak past the set point of the trace smoothed over 7 points (Savitzky-Golay), where
that peak stands more than 4 x the smoothed noise clear of it; else 0 (no overshoot beyond the noise)."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

E63 = 1.0 - math.exp(-1.0)
SG7 = [c / 21.0 for c in (-2, 3, 6, 7, 6, 3, -2)]   # Savitzky-Golay, 7 points, quadratic: a peak kept, noise cut
SG7_NOISE = math.sqrt(sum(c * c for c in SG7))   # what is left of white noise's rms (0.58)


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def leg(ts: Sequence[float], ys: Sequence[float], target: float, start: Optional[float] = None,
        band: Optional[float] = None) -> Dict[str, Any]:
    """One leg's response: ts from the step (s), ys the read-back, target the new set point, start the value before
    the step (else the first reading). Returns {target, start, step, tau, overshoot, overshoot_pct, band, settle,
    rms, drift, offset, stalled, n}: settle None where it never stays in the band; tau None where it never reaches
    63 %, or stalls short of the target (stalled: where it ended, flat outside the band)."""
    pts = [(float(t), float(y)) for t, y in zip(ts, ys) if _num(t) and _num(y)]
    pts.sort()
    out: Dict[str, Any] = {"target": target, "n": len(pts)}
    if len(pts) < 4:
        return dict(out, start=start, step=None, tau=None, overshoot=None, overshoot_pct=None, band=band,
                    settle=None, rms=None, drift=None, offset=None, stalled=None)
    t0 = pts[0][0]
    pts = [(t - t0, y) for t, y in pts]
    y0 = float(start) if _num(start) else pts[0][1]
    step = target - y0
    sign = 1.0 if step >= 0 else -1.0
    tau = None
    level = y0 + E63 * step
    for (ta, ya), (tb, yb) in zip(pts, pts[1:]):
        if step and sign * (yb - level) >= 0 > sign * (ya - level):
            tau = ta + (level - ya) / (yb - ya) * (tb - ta) if yb != ya else tb
            break
    if tau is None and step and sign * (pts[0][1] - level) >= 0:
        tau = 0.0
    tail_pts = [(t, y) for t, y in pts if t >= 0.75 * pts[-1][0]]
    tail = [y for _, y in tail_pts]
    mean_tail = sum(tail) / len(tail)
    rms_tail = math.sqrt(sum((y - mean_tail) ** 2 for y in tail) / len(tail))
    # the noise, point to point (a slow approach's own change between neighbours is far smaller)
    sd = math.sqrt(sum((b - a) ** 2 for a, b in zip(tail, tail[1:])) / (2.0 * max(len(tail) - 1, 1)))
    ys_ = [y for _, y in pts]
    smooth = [sum(c * ys_[i + d - 3] for d, c in enumerate(SG7)) if 3 <= i < len(ys_) - 3 else
              sum(ys_[max(0, i - 3):i + 4]) / len(ys_[max(0, i - 3):i + 4]) for i in range(len(ys_))]
    past = max(sign * (y - target) for y in smooth)
    over = past if past > 4.0 * SG7_NOISE * sd and past > 0 else 0.0
    if band is None:
        band = max(3.0 * rms_tail, 0.002 * abs(step))
    outside = [i for i, (_, y) in enumerate(pts) if abs(y - target) > band]
    settle: Optional[float]
    if not outside:
        settle = 0.0
    elif outside[-1] + 1 < len(pts):
        settle = pts[outside[-1] + 1][0]
    else:
        settle = None
    stalled = None
    if settle is None and len(tail_pts) >= 3:   # flat at its end outside the band: it stalled short, never got there
        n_t = len(tail_pts)
        mt = sum(t for t, _ in tail_pts) / n_t
        stt = sum((t - mt) ** 2 for t, _ in tail_pts)
        slope = sum((t - mt) * (y - mean_tail) for t, y in tail_pts) / stt if stt else 0.0
        moving = sign * slope * (tail_pts[-1][0] - tail_pts[0][0]) > max(3.0 * sd, 0.05 * abs(target - mean_tail))
        if not moving and abs(mean_tail - target) > band:
            stalled, tau = mean_tail, None
    rms = drift = offset = None
    if settle is not None:
        calm = [(t, y) for t, y in pts if t >= settle]
        if len(calm) >= 3:
            n = len(calm)
            mt = sum(t for t, _ in calm) / n
            my = sum(y for _, y in calm) / n
            rms = math.sqrt(sum((y - my) ** 2 for _, y in calm) / n)
            stt = sum((t - mt) ** 2 for t, _ in calm)
            drift = sum((t - mt) * (y - my) for t, y in calm) / stt * 60.0 if stt else 0.0   # per minute
            offset = my - target
    return dict(out, start=y0, step=step, tau=tau, overshoot=over, overshoot_pct=100.0 * over / abs(step)
                if step else None, band=band, settle=settle, rms=rms, drift=drift, offset=offset, stalled=stalled)


def legs_of(rows: Sequence[Dict[str, Any]], meta: Dict[str, Any], read: str,
            band: Optional[float] = None) -> List[Dict[str, Any]]:
    """Each leg of a run that stepped a set point (its meta's legs: began_t, ended_t, to), from the read-back
    column read; [] for any other run."""
    out: List[Dict[str, Any]] = []
    legs = [g for g in meta.get("legs") or [] if isinstance(g, dict) and _num(g.get("to"))
            and _num(g.get("began_t"))]
    if not legs or not any(_num(r.get(read)) for r in rows):
        return []
    before: Optional[float] = None
    for g in legs:
        if g.get("rate"):   # a ramp at a rate is no step
            before = None
            continue
        end = g.get("ended_t") if _num(g.get("ended_t")) else math.inf
        part = [r for r in rows if _num(r.get("t")) and g["began_t"] <= r["t"] <= end and _num(r.get(read))]
        if len(part) >= 4:
            res = leg([r["t"] for r in part], [r[read] for r in part], float(g["to"]), before, band)
            res["began_t"] = g["began_t"]
            out.append(res)
            before = part[-1][read]
    return out


def held_legs(rows: Sequence[Dict[str, Any]], meta: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Each set point of a plan that steps it and stabilizes at each value (meta's stabilized), from its points there:
    {target, read, band (the plan's within), hold_s, settle (s to stable), settled, rms, drift (per min), offset, n,
    span, began_t}. [] for any other run (Tom's tc_stability_10_15_18K: per-value settle, rms and drift by hand)."""
    out: List[Dict[str, Any]] = []
    for st in meta.get("stabilized") or []:
        if not isinstance(st, dict) or not _num(st.get("value")) or not st.get("axis") or not st.get("read"):
            continue
        axis, read, v = st["axis"], st["read"], float(st["value"])
        part = sorted((float(r["t"]), float(r[read])) for r in rows if _num(r.get("t")) and _num(r.get(read))
                      and _num(r.get(axis)) and abs(float(r[axis]) - v) <= 1e-9 * max(1.0, abs(v))
                      and float(r["t"]) >= float(st.get("t") or 0.0) - 1e-6)
        g: Dict[str, Any] = {"target": v, "read": read, "band": st.get("within") if _num(st.get("within")) else None,
                             "hold_s": st.get("hold_s"), "settle": st.get("after_s") if _num(st.get("after_s"))
                             else None, "settled": bool(st.get("settled")), "n": len(part), "rms": None,
                             "drift": None, "offset": None, "span": None, "tau": None, "stalled": None,
                             "overshoot": None, "began_t": part[0][0] if part else st.get("t")}
        if len(part) >= 3:
            n = len(part)
            mt = sum(t for t, _ in part) / n
            my = sum(y for _, y in part) / n
            stt = sum((t - mt) ** 2 for t, _ in part)
            g.update(rms=math.sqrt(sum((y - my) ** 2 for _, y in part) / n), offset=my - v,
                     span=part[-1][0] - part[0][0],
                     drift=sum((t - mt) * (y - my) for t, y in part) / stt * 60.0 if stt else 0.0)
        if g["began_t"] is not None:
            out.append(g)
    return out


def read_back(axes: Sequence[Dict[str, Any]], measures: Sequence[Dict[str, Any]],
              meta: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The column that reads the stepped set point back: a ramp's axis (tc.T_sample), else the first measure."""
    ramp = next((a for a in axes if a.get("kind") == "ramp"), None)
    return ramp or (next(iter(measures), None) if meta.get("legs") else None)


def _si(v: Optional[float], unit: str) -> str:
    from .cards import si
    if unit.endswith("/min") and _num(v):   # the prefix on the reading's unit: 9.3 mK/min, never 0.0093 K/min
        return si(v, unit[:-4]) + "/min"
    return si(v, unit) if _num(v) else "-"


def results(legs: Sequence[Dict[str, Any]], unit: str) -> List[Dict[str, Any]]:
    """The legs' numbers as analysis results, one set per leg ('tau (to 10 K)')."""
    out: List[Dict[str, Any]] = []
    for g in legs:
        to = " (%s %s)" % ("at" if "read" in g else "to", _si(g["target"], unit))

        def res(name: str, v: Optional[float], u: str) -> None:
            if _num(v):
                out.append({"name": name + to, "value": _si(v, u), "num": float(v), "err": None, "unit": u})
        res("tau", g.get("tau"), "s")
        if "read" in g:   # stabilized at a value: the time it took to hold within the plan's band
            res("stable within %s" % _si(g.get("band"), unit) if _num(g.get("band")) else "stable", g.get("settle")
                if g.get("settled") else None, "s")
            res("offset", g.get("offset"), unit)
        else:
            res("settle into ±%s" % _si(g.get("band"), unit), g.get("settle"), "s")
        if g.get("stalled") is None:
            res("overshoot", g.get("overshoot"), unit)
        res("rms settled", g.get("rms"), unit)
        res("drift settled", g.get("drift"), unit + "/min")
    return out


def sentence(legs: Sequence[Dict[str, Any]], key: str, unit: str) -> str:
    """The legs in one line each: 'tc.T_sample to 10 K: tau 15.2 s, settles into ±10 mK after 77 s, overshoot 0 K,
    rms 1.2 mK and drift 0.1 mK/min once settled'."""
    parts = []
    for g in legs:
        if "read" in g:   # stabilized at a value (held_legs)
            band = " within %s" % _si(g["band"], unit) if _num(g.get("band")) else ""
            got = ("stable%s after %s" % (band, _si(g["settle"], "s")) if g.get("settled") and _num(g.get("settle"))
                   else "never stable%s, measured anyway" % band)
            calm = "; then rms %s, drift %s over %s" % (_si(g["rms"], unit), _si(g["drift"], unit + "/min"),
                                                         _si(g["span"], "s")) if g.get("rms") is not None else ""
            parts.append("at %s: %s%s" % (_si(g["target"], unit), got, calm))
            continue
        if _num(g.get("stalled")):   # a step it never made: no tau, no settling
            parts.append("to %s: stalled at %s, never inside ±%s, so no tau" % (
                _si(g["target"], unit), _si(g["stalled"], unit), _si(g.get("band"), unit)))
            continue
        settle = ("settles into ±%s after %s" % (_si(g["band"], unit), _si(g["settle"], "s"))
                  if g.get("settle") is not None else "not inside ±%s by the leg's end" % _si(g.get("band"), unit))
        calm = ", rms %s and drift %s once settled" % (_si(g["rms"], unit), _si(g["drift"], unit + "/min")) \
            if g.get("rms") is not None else ""
        over = ("overshoot %s" % _si(g["overshoot"], unit) if _num(g.get("overshoot")) and g["overshoot"] > 0
                else "no overshoot beyond the noise")
        parts.append("to %s: tau %s, %s, %s%s" % (_si(g["target"], unit), _si(g.get("tau"), "s"), settle, over,
                                                  calm))
    if parts and all("read" in g for g in legs):
        return "%s at each set point: %s." % (key, "; ".join(parts))
    return "Step response of %s: %s." % (key, "; ".join(parts)) if parts else ""


def into(analysis: Dict[str, Any], rows: Sequence[Dict[str, Any]], axes: Sequence[Dict[str, Any]],
         measures: Sequence[Dict[str, Any]], meta: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The automatic analysis's one hook: a run that stepped a set point and read it back gets its step response
    first among its series and its assessment. A plan that measured the read-back was never 'no measure'."""
    meta = meta or {}
    col = read_back(axes, measures, meta)
    legs = legs_of(rows, meta, col["key"]) if col is not None else []
    if not legs:   # a plan that stabilizes at each set point: per value, its settle, rms and drift (Tom)
        legs = held_legs(rows, meta)
        col = next((m for m in measures if legs and m.get("key") == legs[0]["read"]), None)
    if not legs or col is None:
        return analysis
    unit = col.get("unit", "")
    series = {"x": "t", "y": col["key"], "kind": "step response", "results": results(legs, unit), "flags": [],
              "fit": None, "summary": sentence(legs, col["key"], unit), "legs": legs, "unit": unit}
    analysis["series"] = [series] + list(analysis.get("series") or [])
    gone = "nothing was measured: the plan has no measure"
    analysis["issues"] = [i for i in analysis.get("issues") or [] if i != gone]
    said = str(analysis.get("assessment") or "").replace("Nothing was measured: the plan has no measure.", "").strip()
    analysis["assessment"] = (series["summary"] + " " + said).strip()
    if str(analysis.get("next") or "").startswith(("Record at least one measured quantity", "Measure a quantity of")):
        analysis["next"] = "step_response gives the legs in another band (band, in %s)." % (unit or "its unit")
    return analysis


def report_charts(rows: Sequence[Dict[str, Any]], analysis: Dict[str, Any], charts: List[Any]) -> List[Any]:
    """Collector.run's one hook: a run with a step response leads with its read-back against time, each leg's set
    point dashed over it. Any other run's charts come back as they were."""
    s = next((s for s in analysis.get("series") or [] if s.get("kind") == "step response"), None)
    if s is None or not s.get("legs"):
        return charts
    from .reports.chart import Chart, Series, clocked
    key, unit = s["y"], s.get("unit", "")
    pts = sorted((float(r["t"]), float(r[key])) for r in rows if _num(r.get("t")) and _num(r.get(key)))
    if len(pts) < 4:
        return charts
    t0 = pts[0][0]
    sx: List[Optional[float]] = []
    sy: List[Optional[float]] = []
    starts = [float(g["began_t"]) for g in s["legs"]] + [pts[-1][0]]
    for g, end in zip(s["legs"], starts[1:]):
        sx += [float(g["began_t"]) - t0, end - t0, None]
        sy += [float(g["target"]), float(g["target"]), None]
    chart = Chart(key, "t", "s", unit, [Series(key, [t - t0 for t, _ in pts], [y for _, y in pts]),
                                        Series("set point", sx, sy, fit=True, guide=True)],
                  "The set point dashed; tau, settling, overshoot, rms and drift per leg in the table.",
                  s.get("summary", ""), reading=key)
    return [clocked(chart)] + [c for c in charts if not (c.reading == key and c.x_key == "t")]


def of_run(folder: Path, band: Optional[float] = None) -> Tuple[List[Dict[str, Any]], str, str]:
    """The step_response tool: (legs, the read-back's key, its unit) of a kept run."""
    from . import rundata
    rec = rundata.load(Path(folder))
    cols = rec.columns or {}
    col = read_back(cols.get("axes") or [], cols.get("measures") or [], rec.meta or {})
    legs = legs_of(rec.rows, rec.meta or {}, col["key"], band) if col is not None else []
    if not legs:   # stabilized at each set point: its settle, rms and drift per value
        legs = held_legs(rec.rows, rec.meta or {})
        col = next((m for m in cols.get("measures") or [] if legs and m.get("key") == legs[0]["read"]), None)
    if col is None:
        return [], "", ""
    return legs, col["key"], col.get("unit", "")


def measured_tau(runs_dir: Path, setting: str, near: Optional[float] = None) -> Optional[float]:
    """The time constant the newest run measured for a set point (setting: 'tc.setpoint'), for card time estimates
    (the cards stream calls this): its legs' median tau, or the leg nearest near (a target); None where no run has
    one. Reads the analyses kept with the runs, newest first."""
    from . import rundata
    base = Path(runs_dir if isinstance(runs_dir, (str, Path)) else runs_dir.home)   # a RunFolders, or its folder
    if not base.is_dir():
        return None
    for d in sorted((p for p in base.iterdir() if p.is_dir()), reverse=True)[:200]:
        try:
            rec = rundata.load(d, with_rows=False)
        except Exception:
            continue
        plan = rec.plan_text or ""
        if setting not in plan:
            continue
        for s in (rec.analysis or {}).get("series") or []:
            if s.get("kind") != "step response":
                continue
            taus = [(g.get("target"), g["tau"]) for g in s.get("legs") or [] if _num(g.get("tau"))
                    and g.get("stalled") is None and g.get("settle") is not None]   # only steps it made
            if not taus:
                continue
            if near is not None:
                return min(taus, key=lambda p: abs(p[0] - near) if _num(p[0]) else math.inf)[1]
            vals = sorted(t for _, t in taus)
            return vals[len(vals) // 2]
    return None

