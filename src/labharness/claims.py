"""The claims the automatic assessment makes of a curve's shape, each backed by a check that passed.

Every curve analysis.analyze_curve tells (a run's end, an import, analyze_run, describe_run, the reports' key result)
passes through vet() before anything reads it:
- its noise is the point-to-point noise (successive differences, robust to a trend), never the spread about the mean,
  and "no signal above the noise" stands only where the curve's structure lies within that noise;
- a model heads the curve only where it describes the shape: what it leaves doesn't run (Wald-Wolfowitz runs test,
  z > -3) and its reduced chi² against the point-to-point noise passes. A model that fails is said plainly ("a line
  doesn't describe the shape (residuals run, z = -5.2)"), with no parameters, no extrapolated final value, no headline;
- a law (linear, falls exponentially, A/(1 + x/x0), a power law) is claimed only where it wins its family by AICc
  (more than DELTA) and passes the same check; otherwise the curve is told without a model;
- two lines are resolved only where the data come back between them (a valley over 3σ deep), or where their spacing
  beats their widths by twice its error: no centres are claimed from them otherwise, nor from a flat-bottomed dip one
  Lorentzian misses; readings that share their physics take one verdict (agree);
- a law whose shape the data don't pin (an exponent within 3σ of zero, an amplitude no larger than its error) is never
  claimed.
accepted() clears, after a person accepts a fit, the issues and sentences of the automatic analysis it contradicts about
the curves it accepted.
"""
from __future__ import annotations

import math
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

Z_RUNS = 3.0   # residual runs below -Z_RUNS: the model misses the shape
DELTA = 4.0    # the AICc a law must win its family by
R2_LINE = 0.8  # a line that tells less of the curve than this is scatter about a slope, never "linear"
_CONTRADICTED = re.compile(r"no signal above the noise|no measured column shows a signal|a possible (peak|dip)|"
                           r"\[flat\]|shows no line above the noise|is noise-limited|"
                           r"(?:is|are) no result|no centre of either|doesn't describe the shape")


def _np() -> Any:
    import numpy
    return numpy


def noise(ys: Sequence[float]) -> float:
    """The point-to-point noise: second differences (a trend and a smooth curve leave them alone), robust to a
    glitch; for fewer than five points the rms of successive differences over √2. Never the spread about the mean."""
    from .analysis import noise_estimate
    np = _np()
    y = np.asarray(ys, dtype=float)
    y = y[np.isfinite(y)]
    if y.size >= 5:
        return noise_estimate(y.tolist())
    if y.size >= 2:
        return float(np.sqrt(np.mean(np.diff(y) ** 2) / 2))
    return 0.0


def chi2_limit(n: int, k: int) -> float:
    """The reduced chi² a model that leaves only noise stays under: its own spread (√(2/dof)) and the point-to-point
    noise's (known to about 1.3/√n, chi² to twice that), three times over."""
    dof = max(1, n - k)
    return 1.0 + 3.0 * math.sqrt((2.6 / math.sqrt(max(n, 1))) ** 2 + 2.0 / dof)


def goodness(y: Any, model_y: Any, k: int, sigma: float) -> Dict[str, Any]:
    """Whether a model describes the shape: {z: the residual runs test, chi2: reduced chi² against the point-to-point
    noise (None without one), ok, why: the failure in words ("residuals run, z = -5.4"), "" when it passes}."""
    from .analysis import _runs_z
    np = _np()
    rest = np.asarray(y, dtype=float) - np.asarray(model_y, dtype=float)
    rest = rest[np.isfinite(rest)]
    n = int(rest.size)
    z = float(_runs_z(rest)) if n >= 12 else 0.0
    # (a noise far under the curve's own spread is no noise measured: values computed from a clean law, its scatter in
    # x unseen by the y's differences; only the runs test tells those)
    known = sigma > 1e-6 * float(np.std(np.asarray(y, dtype=float)))
    chi2 = float((rest ** 2).sum() / max(1, n - k) / sigma ** 2) if known and n > k else None
    why = ""
    if n and float(np.sqrt(np.mean(rest ** 2))) <= 1e-6 * float(np.std(np.asarray(y, dtype=float))):
        pass   # it follows the points exactly: what runs is rounding
    elif z < -Z_RUNS:
        why = "residuals run, z = %.1f" % z
    elif chi2 is not None and n >= 8 and chi2 > chi2_limit(n, k):
        why = "it leaves %.1f times the noise" % math.sqrt(chi2)
    return {"z": z, "chi2": chi2, "ok": not why, "why": why}


def withdrawn(check: Dict[str, Any]) -> Dict[str, Any]:
    """A claim the analysis made is withdrawn where its residuals run, or where it leaves over three times the
    point-to-point noise: that noise, from y's differences alone, misses scatter in x and is known only roughly, so a
    chi² a little over its limit takes no claim away (it still keeps a new law from being claimed: choose)."""
    if check["ok"] or check["z"] < -Z_RUNS or (check["chi2"] or 0.0) > 9.0:
        return check
    return dict(check, ok=True, why="")


def aicc(rss: float, n: int, k: int) -> float:
    if n <= k + 1:
        return math.inf
    return n * math.log(max(rss, 1e-300) / n) + 2 * k + 2.0 * k * (k + 1) / (n - k - 1)

# ---------------------------------------------------------------------------- a monotonic curve's family of laws


def _solve(np: Any, cols: Sequence[Any], y: Any) -> Tuple[Any, float]:
    a = np.column_stack(cols)
    coef, *_ = np.linalg.lstsq(a, y, rcond=None)
    rest = y - a @ coef
    return coef, float(rest @ rest)


def _scan(np: Any, x: Any, y: Any, basis: Callable[[float], Any], lo: float, hi: float, log: bool = True
          ) -> Optional[Tuple[float, Any, float]]:
    """The one nonlinear parameter s of y = c + A·basis(s) on a grid, then refined by golden section: (s, (c, A),
    rss); linear in c and A for each s (variable projection)."""
    def rss(s: float) -> float:
        b = basis(s)
        if not np.all(np.isfinite(b)) or float(np.ptp(b)) == 0:
            return math.inf
        return _solve(np, [np.ones_like(x), b], y)[1]
    grid = np.logspace(math.log10(lo), math.log10(hi), 60) if log else np.linspace(lo, hi, 60)
    vals = [rss(float(s)) for s in grid]
    k = int(np.argmin(vals))
    if not math.isfinite(vals[k]):
        return None
    a, b = float(grid[max(k - 1, 0)]), float(grid[min(k + 1, grid.size - 1)])
    g = (math.sqrt(5) - 1) / 2
    c, d = b - g * (b - a), a + g * (b - a)
    fc, fd = rss(c), rss(d)
    for _ in range(40):
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - g * (b - a)
            fc = rss(c)
        else:
            a, c, fc = c, d, fd
            d = a + g * (b - a)
            fd = rss(d)
    s = c if fc < fd else d
    coef, r = _solve(np, [np.ones_like(x), basis(s)], y)
    return s, coef, r


def _errors(np: Any, f: Callable[[Sequence[float]], Any], p: Sequence[float], y: Any) -> List[Optional[float]]:
    """One-sigma errors of a model's parameters from its Jacobian at the fit and what it leaves."""
    p = [float(v) for v in p]
    base = f(p)
    cols = []
    for j, v in enumerate(p):
        h = 1e-6 * max(abs(v), 1e-12)
        q = list(p)
        q[j] = v + h
        cols.append((f(q) - base) / h)
    jac = np.column_stack(cols)
    rest = y - base
    dof = max(1, y.size - len(p))
    try:
        cov = np.linalg.inv(jac.T @ jac) * float(rest @ rest) / dof
    except np.linalg.LinAlgError:
        return [None] * len(p)
    return [math.sqrt(c) if math.isfinite(c) and c >= 0 else None for c in np.diag(cov)]


def laws(x: Any, y: Any) -> List[Dict[str, Any]]:
    """A monotonic curve's family, each fitted: a line, an exponential to an offset, A/(1 + x/x0) + c (a saturating
    fall, an R(T) of a film), and a power law c + A·x^p (x above zero). Each {law, k, rss, y (at x), params: [(name,
    value, error)], r2}."""
    np = _np()
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    n = x.size
    out: List[Dict[str, Any]] = []
    if n < 6:
        return out
    tot = float(((y - y.mean()) ** 2).sum()) or 1e-300
    reach = float(x.max() - x.min()) or 1.0

    def add(law: str, k: int, f: Callable[[Sequence[float]], Any], p: Sequence[float], names: Sequence[str]) -> None:
        my = f(p)
        rss = float(((y - my) ** 2).sum())
        if not math.isfinite(rss):
            return
        params = list(zip(names, [float(v) for v in p], _errors(np, f, p, y)))
        out.append({"law": law, "k": k, "rss": rss, "y": my, "r2": 1 - rss / tot, "params": params,
                    "degenerate": _degenerate(law, params, reach, float(np.abs(x).max()))})
    coef, _ = _solve(np, [np.ones_like(x), x], y)
    add("line", 2, lambda p: p[0] + p[1] * x, [coef[0], coef[1]], ("intercept", "slope"))
    x0 = float(x.min())
    found = _scan(np, x, y, lambda t: np.exp(-(x - x0) / t), reach / 50, reach * 20)
    if found:
        t, (c, a), _ = found
        add("exponential", 3, lambda p: p[0] + p[1] * np.exp(-(x - x0) / p[2]), [c, a, t],
            ("final value", "amplitude", "1/e scale"))
    if x.min() >= 0:
        top = max(float(np.abs(x).max()), 1e-300)
        found = _scan(np, x, y, lambda s: 1.0 / (1.0 + x / s), top / 1e3, top * 1e3)
        if found:
            s, (c, a), _ = found
            add("saturating", 3, lambda p: p[0] + p[1] / (1.0 + x / p[2]), [c, a, s], ("c", "A", "x0"))
    if x.min() > 0:
        found = _scan(np, x, y, lambda q: x ** q, -4.0, 4.0, log=False)
        if found:
            q, (c, a), _ = found
            add("power law", 3, lambda p: p[0] + p[1] * x ** p[2], [c, a, q], ("c", "A", "p"))
    return out


def _degenerate(law: str, params: Sequence[Tuple[str, float, Optional[float]]], reach: float, top: float) -> bool:
    """A law whose shape the data don't pin: its shape parameter within 3σ of zero (a power law's exponent at -0.003 ±
    0.003 is a constant plus a logarithm), its amplitude no larger than twice its error (A 967 ± 891 against c -867 ±
    891: the two trade off), or its scale over ten times the sweep (a line, bent a hair)."""
    shape, amp = {"exponential": ("1/e scale", "amplitude"), "saturating": ("x0", "A"),
                  "power law": ("p", "A")}.get(law, (None, None))
    if shape is None:
        return False
    p = {name: (v, e) for name, v, e in params}
    (v, e), (a, ea) = p[shape], p[amp]
    if e is None or ea is None or not abs(v) > 3 * e or not abs(a) > 2 * ea:
        return True
    return law == "exponential" and v > 10 * reach or law == "saturating" and v > 10 * top


def choose(found: Sequence[Dict[str, Any]], y: Any, sigma: float) -> Tuple[Optional[Dict[str, Any]], str]:
    """The law that wins its family by more than DELTA in AICc and passes the goodness check: (it, ""), or (None,
    why none can be told: the closest two, or the best's misfit). A law whose shape the data don't pin (_degenerate)
    is never one of them."""
    tried = ", ".join(f["law"] for f in found)
    found = [f for f in found if not f.get("degenerate")]
    n = len(y)
    scored = sorted(((aicc(f["rss"], n, f["k"]), f) for f in found), key=lambda t: t[0])
    if not scored:
        return None, ""
    best = scored[0]
    check = goodness(y, best[1]["y"], best[1]["k"], sigma)
    if not check["ok"]:
        return None, "no simple law tried (%s) describes it: the best, %s, %s" % (
            tried, _law_noun(best[1]["law"]), check["why"])
    if len(scored) > 1 and scored[1][0] - best[0] <= DELTA:
        if best[1]["k"] < scored[1][1]["k"]:   # the simpler of the two stands
            return best[1], ""
        return None, "%s and %s describe it about equally well (AICc within %.0f)" % (
            _law_noun(best[1]["law"]), _law_noun(scored[1][1]["law"]), DELTA)
    return best[1], ""


def _law_noun(law: str) -> str:
    return {"line": "a line", "exponential": "an exponential", "saturating": "A/(1 + x/x0)",
            "power law": "a power law"}.get(law, law)


def _law_said(f: Dict[str, Any], x_name: str, y_name: str, x_unit: str, y_unit: str) -> Tuple[str, List[Tuple]]:
    """A law that won, in one plain line, and its results (name, value, error, unit)."""
    from .analysis import _fmt_pm, _per
    p = {name: (v, e) for name, v, e in f["params"]}
    if f["law"] == "line":
        unit = _per(y_unit, x_unit)
        return "%s is linear in %s: slope %s (R² %.4f)" % (
            y_name, x_name, (_fmt_pm(*p["slope"], "") + " " + unit).strip(), f["r2"]), \
            [("slope", p["slope"][0], p["slope"][1], unit), ("intercept", p["intercept"][0], p["intercept"][1], y_unit)]
    if f["law"] == "exponential":
        falls = p["amplitude"][0] > 0
        return "%s %s exponentially with %s toward %s, by 1/e over %s (R² %.3f)" % (
            y_name, "falls" if falls else "rises", x_name, _fmt_pm(*p["final value"], y_unit),
            _fmt_pm(*p["1/e scale"], x_unit), f["r2"]), \
            [("1/e over", p["1/e scale"][0], p["1/e scale"][1], x_unit),
             ("final value", p["final value"][0], p["final value"][1], y_unit),
             ("amplitude", p["amplitude"][0], p["amplitude"][1], y_unit)]
    if f["law"] == "saturating":
        c, a, s = p["c"], p["A"], p["x0"]
        tail = "" if c[1] is not None and abs(c[0]) <= 3 * c[1] else " + c, c = %s" % _fmt_pm(*c, y_unit)
        return "%s %s as A/(1 + %s/x0)%s: A = %s, x0 = %s (R² %.4f)" % (
            y_name, "falls" if a[0] > 0 else "rises", x_name, tail, _fmt_pm(*a, y_unit), _fmt_pm(*s, x_unit),
            f["r2"]), [("A", a[0], a[1], y_unit), ("x0", s[0], s[1], x_unit), ("c", c[0], c[1], y_unit)]
    c, a, q = p["c"], p["A"], p["p"]
    return "%s goes as a power of %s: exponent %s (R² %.4f)" % (y_name, x_name, _fmt_pm(*q, ""), f["r2"]), \
        [("exponent", q[0], q[1], ""), ("A", a[0], a[1], ""), ("c", c[0], c[1], y_unit)]

# ---------------------------------------------------------------------------- the gate every curve passes


def _model_free(out: Dict[str, Any], x: Any, y: Any, sigma: float, y_unit: str) -> None:
    """A curve's results without a model: where it is largest and smallest, and its noise."""
    from .analysis import _numeric, si
    np = _np()
    k_max, k_min = int(np.argmax(y)), int(np.argmin(y))
    x_unit = out.get("_x_unit", "")
    out["results"] = []
    for name, v, unit in (("maximum", float(y[k_max]), y_unit), ("at " + out["x"], float(x[k_max]), x_unit),
                          ("minimum", float(y[k_min]), y_unit), ("at " + out["x"], float(x[k_min]), x_unit),
                          ("noise (rms, point to point)", sigma, y_unit)):
        out["results"].append({"name": name, "value": si(v, unit), **_numeric(v, None, unit)})
    out.pop("params", None)
    out["fit"] = None


def _shape_words(x: Any, y: Any) -> str:
    np = _np()
    d = np.diff(y)
    up = float((d > 0).sum()) / max(1, d.size)
    k_max, k_min = int(np.argmax(y)), int(np.argmin(y))
    n = y.size
    edge = max(1, n // 10)
    if edge <= k_max < n - edge and float(y[k_max] - max(y[0], y[-1])) > 0.25 * float(np.ptp(y)):
        return "rises to a maximum, then falls"
    if edge <= k_min < n - edge and float(min(y[0], y[-1]) - y[k_min]) > 0.25 * float(np.ptp(y)):
        return "falls to a minimum, then rises"
    if up >= 0.7:
        return "rises"
    if up <= 0.3:
        return "falls"
    return "varies"


def _say(out: Dict[str, Any], summary: str, flag: str, kind: str, nxt: str = "") -> None:
    """A claim withdrawn: the curve told as it is, the model's failure as its first flag (so never "no problems
    found"), no headline, and the next step that would tell it (misfit_next, which _next_step says first)."""
    out["summary"] = summary
    out["kind"] = kind
    out["no_headline"] = True
    out["flags"] = [f for f in out.get("flags") or [] if not f.startswith(_WITHDRAWN)]
    if flag:
        out["flags"].insert(0, flag)
        out["misfit_next"] = nxt or "Fit the model its physics gives (fit_run) before taking numbers from this curve."


_WITHDRAWN = ("a possible", "an exponential doesn't", "a lorentzian doesn't", "a gaussian doesn't",
              "a parabola doesn't", "a Lorentzian doesn't", "a Gaussian doesn't")


def vet(out: Dict[str, Any], xs: Sequence[Any], ys: Sequence[Any], x_unit: str = "", y_unit: str = "",
        force: Optional[str] = None, protocol: Optional[str] = None) -> Dict[str, Any]:
    """The claims of one curve's analysis, checked: what fails its check is said as such, never as a result. out:
    analyze_curve's, with its chosen fit in out["_claim"] ({model, y: at the points, k, fit}) where it has one;
    protocol: the run's (a microwave line's advice names its π pulse only in a pulsed protocol)."""
    from .analysis import _clean
    claim = out.pop("_claim", None)
    if force or out.get("phase") or (claim is not None and claim["fit"].get("on_power")):
        return out
    x, y, _ = _clean(xs, ys)
    if int(y.size) < 8:
        return out
    sigma = noise(y)
    kind = out.get("kind")
    x_name, y_name = out.get("x") or "x", out.get("y") or "y"
    model = claim["model"] if claim is not None else None
    out["_x_unit"] = x_unit
    try:
        if kind == "flat":
            _flat(out, x, y, sigma, x_name, y_name, x_unit, y_unit)
        elif any("possibly clipped" in str(f) or "at a limit" in str(f) for f in out.get("flags") or []):
            pass   # a curve pinned at a limit misses any law there; its flag says why
        elif model == "linear" and x_name == "time":
            pass   # a record's drift in time: its slow wander (1/f noise) runs about any line, and is no law's misfit
        elif model in ("linear", "exponential", "quadratic") or (claim is None and kind == "monotonic"):
            _monotonic(out, claim, x, y, sigma, x_name, y_name, x_unit, y_unit)
        elif model in ("lorentzian", "gaussian", "double_lorentzian") and kind in ("peak", "dip"):
            _line(out, claim, x, y, sigma, x_name, y_name, x_unit, y_unit, protocol)
    finally:
        out.pop("_x_unit", None)
    return out


def _flat(out: Dict[str, Any], x: Any, y: Any, sigma: float, x_name: str, y_name: str, x_unit: str,
          y_unit: str) -> None:
    """"No signal above the noise" only where the curve's structure lies within its point-to-point noise: a 4 µV
    decay on 0.15 µV was "no signal (1.513 µV rms, about the mean)" (Kenji, W038)."""
    from .analysis import si
    np = _np()
    if not sigma > 0:
        return
    spread = float(np.var(y, ddof=1)) / sigma ** 2
    span = float(np.ptp(y))
    if spread <= chi2_limit(y.size, 1) or span <= 5 * sigma:
        return
    if _rise_decay(out, x, y, sigma, x_unit, y_unit):
        return
    _say(out, "%s %s well beyond its point-to-point noise: %s across the sweep, %.0f times the %s noise" % (
        y_name, _shape_words(x, y), si(span, y_unit), span / sigma, si(sigma, y_unit)),
        "", "structured")
    _model_free(out, x, y, sigma, y_unit)
    out["scatter"] = sigma


def _rise_decay(out: Dict[str, Any], x: Any, y: Any, sigma: float, x_unit: str, y_unit: str) -> bool:
    """A rise at the instrument's response, then an exponential decay (a pump-probe trace, exp_irf), where it
    describes the shape and beats one symmetric line by more than DELTA in AICc: told as fit_run tells it. False
    where it doesn't."""
    from .analysis import _registry_fit, _registry_said, _fit_at, fit as fit_curve, _numeric, _fmt_pm
    f = _registry_fit("exp_irf", x, y, x_unit, y_unit, False, None)
    if f is None or f["_result"].get("failed"):
        return False
    n = y.size
    mine = aicc(float(((y - _fit_at(f, x)) ** 2).sum()), n, len(f["values"]))
    lines = [g for g in (fit_curve(m, x, y) for m in ("lorentzian", "gaussian")) if g]
    if any(aicc(float(((y - _fit_at(g, x)) ** 2).sum()), n, 4) <= mine + DELTA for g in lines):
        return False
    if not goodness(y, _fit_at(f, x), len(f["values"]), sigma)["ok"]:
        return False
    out["results"], out["flags"] = [], [g for g in out.get("flags") or [] if not g.startswith("a possible")]

    def res(name: str, value: float, err: Optional[float], unit: str) -> None:
        out["results"].append({"name": name, "value": _fmt_pm(value, err, unit), **_numeric(value, err, unit)})
    _registry_said(out, res, f, out.get("x") or "x", out.get("y") or "y", x_unit, y_unit)
    # its decay time first, its offset last: the first result with an error is what heads the run (a key result of
    # "y0 (0 ± 40)e-9" for a 1.14 mm decay, Kenji)
    first = ("tau", "A", "t0", "irf")
    out["results"].sort(key=lambda r: first.index(r["name"]) if r["name"] in first else len(first))
    out["summary"] = out["summary"].replace(" is told best by exp_irf", " rises, then decays (exp_irf")
    out["summary"] = out["summary"].replace(" rises, then decays (exp_irf (", " rises, then decays (exp_irf: ", 1)
    out["fit"] = {"model": "exp_irf", "r2": f["r2"], "x": f["curve"]["x"], "y": f["curve"]["y"]}
    out["scatter"] = sigma
    out.pop("no_headline", None)
    return True


def _monotonic(out: Dict[str, Any], claim: Optional[Dict[str, Any]], x: Any, y: Any, sigma: float, x_name: str,
               y_name: str, x_unit: str, y_unit: str) -> None:
    """A line, an exponential or a parabola claimed, or a monotonic curve told without one: a law stands only where it
    describes the shape and wins its family (a line, an exponential, A/(1 + x/x0), a power law, a parabola) by AICc;
    else the law that does, or none (an R(T)'s "falls exponentially toward 459 Ω ... no problems found", Ngozi W051;
    a peak's flank "linear: extend the range", Prof. Adeyemi W017)."""
    from .analysis import _numeric, _fmt_pm, si
    np = _np()
    n = int(y.size)
    model = claim["model"] if claim is not None else None
    # a parabola its own checks already withdrew (_bend) stays a curving rise or fall, unless a law describes it
    rough = model == "quadratic" and (out.get("no_headline") or any(
        str(f).startswith("a parabola doesn't follow") for f in out.get("flags") or []))
    check = withdrawn(goodness(y, claim["y"], claim["k"], sigma)) if claim is not None else {"ok": True, "why": ""}
    r2 = out["fit"].get("r2") if isinstance(out.get("fit"), dict) else None
    if model == "linear" and check["ok"]:
        slope = (out.get("params") or {}).get("slope")
        if r2 is not None and r2 < R2_LINE and slope and slope[1]:
            # scatter about a slope (a quadrature channel at R² 0.51, Dr. Larsen W065): no law, no headline, no line
            # drawn as a "linear fit"
            share = "most" if r2 < 0.5 else "%.0f %%" % (100 * (1 - r2))
            _say(out, "%s scatters about a slope in %s of %s (%.1fσ); the scatter is %s of it (R² %.2f)" % (
                y_name, x_name, (_fmt_pm(slope[0], slope[1], "") + " " + slope[2]).strip(),
                abs(slope[0]) / slope[1], share, r2), "", "weak")
            out["fit"] = None
        return
    found = laws(x, y)
    if claim is not None and model == "quadratic":
        found.append({"law": "quadratic", "k": 3, "rss": float(((y - claim["y"]) ** 2).sum()), "y": claim["y"],
                      "r2": r2, "params": []})
    own = {"linear": "line", "exponential": "exponential", "quadratic": "quadratic"}.get(model or "")
    best, none_why = choose(found, y, sigma)
    if rough and (best is None or best["law"] in ("quadratic", "line")):
        return
    if claim is not None and check["ok"] or claim is None and (best is None or best["law"] == "line"):
        return   # the claim stands, or a monotonic curve no law describes clearly stays model-free
    if best is not None and best["law"] != "quadratic":
        summary, results = _law_said(best, x_name, y_name, x_unit, y_unit)
        out["summary"] = summary
        out["kind"] = "linear" if best["law"] == "line" else "fit"
        out["law"] = best["law"]
        out["results"] = [{"name": nm, "value": _fmt_pm(v, e, u), **_numeric(v, e, u)} for nm, v, e, u in results]
        out["params"] = {nm: [v, e, u] for nm, v, e, u in results}
        out["fit"] = {"model": best["law"], "r2": best["r2"], "x": x.tolist(), "y": np.asarray(best["y"]).tolist()}
        out.pop("no_headline", None)
        out["flags"] = [f for f in out.get("flags") or [] if not f.startswith(_WITHDRAWN + (
            "the sweep covers only", "the record covers only")) and "deviates from a straight line" not in f]
        return
    if claim is None:
        return
    noun = {"linear": "line", "exponential": "exponential", "quadratic": "parabola"}[model]
    misfit = "a%s %s doesn't describe the shape (%s)" % ("n" if noun[0] in "aeiou" else "", noun, check["why"] or
                                                          "another law does better")
    out["withdrawn"] = model   # (a held read-back's settling is told from it: analyze_run)
    if none_why.startswith("no simple law") and ": the best, %s, " % _law_noun(own or "") in none_why:
        none_why = ""   # (its best is the model just withdrawn: the same reason twice)
    _say(out, "%s %s with %s, from %s to %s" % (y_name, _shape_words(x, y), x_name, si(float(y[0]), y_unit),
                                              si(float(y[-1]), y_unit)),
         misfit + ("; " + none_why if none_why else ""), "monotonic")
    _model_free(out, x, y, sigma, y_unit)


def _microwave(x_name: str, x_unit: str, protocol: Optional[str]) -> str:
    """"pulsed" or "cw" where the x axis is a microwave frequency (an ODMR line), else ""."""
    proto = str(protocol or "").lower()
    if not x_unit.endswith("Hz") or not ("odmr" in proto or proto == "cw" or re.match(r"mw\b|micro", x_name.lower())):
        return ""
    return "pulsed" if "pulsed" in proto else "cw"


def _resolve_next(kind: str, x_name: str, x_unit: str, protocol: Optional[str]) -> str:
    """What would resolve two overlapping lines: for a microwave line its power (and a pulsed one's π pulse), else a
    finer step, a lower drive or a two-line fit (never a π pulse for a gate voltage's peak)."""
    mw = _microwave(x_name, x_unit, protocol)
    if mw:
        return "Lower the microwave power%s to resolve the lines before taking a centre from this %s." % (
            " (or lengthen the π pulse)" if mw == "pulsed" else "", kind)
    return "Resolve the lines (a finer step or a lower drive) or fit two lines (fit_run double_lorentzian) before " \
        "taking a centre from this %s." % kind


def separation(f: Dict[str, Any]) -> Tuple[float, float, float]:
    """(spacing, mean FWHM, the error of their difference) of a two-line fit's lines, by its covariance."""
    v, e = f["values"], f["errors"]
    gap, width = abs(v[5] - v[2]), 0.5 * (abs(v[3]) + abs(v[6]))
    err = math.sqrt(e[2] ** 2 + e[5] ** 2 + 0.25 * (e[3] ** 2 + e[6] ** 2))
    cov, norm, q = f.get("_cov"), f.get("_norm"), f.get("_p")
    if cov is not None and norm is not None and q is not None and len(q) == 7:
        s = 1.0 if q[5] >= q[2] else -1.0
        g = [0.0, 0.0, -s, -0.5 if q[3] >= 0 else 0.5, 0.0, s, -0.5 if q[6] >= 0 else 0.5]
        var = sum(g[i] * g[j] * cov[i][j] for i in range(7) for j in range(7))
        if var >= 0:
            err = math.sqrt(var) * norm[1]
    return gap, width, err


def valley(f: Dict[str, Any], x: Any, y: Any, sigma: float) -> float:
    """How far, in σ of the point-to-point noise, the data come back between a two-line fit's centres: the mean of the
    points about the midpoint against those about the nearer-to-the-edge centre (0 where too few points tell)."""
    np = _np()
    v = f["values"]
    lo, hi = sorted((v[2], v[5]))
    h = (hi - lo) / 4
    if not h > 0 or not sigma > 0:
        return 0.0
    u = np.asarray(y, dtype=float) * (1.0 if v[1] + v[4] < 0 else -1.0)   # the lines as minima
    x = np.asarray(x, dtype=float)
    mid, one, two = (u[np.abs(x - at) <= h] for at in (0.5 * (lo + hi), lo, hi))
    if not (mid.size and one.size and two.size):
        return 0.0
    depth = float(mid.mean()) - max(float(one.mean()), float(two.mean()))
    return depth / (sigma * math.sqrt(1.0 / mid.size + 1.0 / min(one.size, two.size)))


def resolved(f: Dict[str, Any], x: Any, y: Any, sigma: float) -> bool:
    """Two fitted lines are resolved where the data come back between them: by more than 3σ, by 1.5σ where they lie
    a FWHM apart or more, or at all where their spacing beats their mean FWHM by twice its error. Never on the fit's
    widths alone (seed 11's pulsed ODMR, 6.29 ± 0.27 MHz apart against 6.25 MHz of width, kept two centres where its
    data come back by -0.2σ: W024; a CW doublet at -10 dBm, 37 points, comes back by 1.8σ)."""
    gap, width, err = separation(f)
    back = valley(f, x, y, sigma)
    return back > 3.0 or (gap >= width and back > 1.5) or (gap - width > 2 * err and back > 0)


def _unresolved(out: Dict[str, Any], x: Any, y: Any, sigma: float, centre: float, flag: str, nxt: str,
                y_unit: str, back: float) -> None:
    from .analysis import si
    _say(out, "%s has a %s near %s = %s: two unresolved lines" % (
        out.get("y") or "y", out["kind"], out.get("x") or "x", si(centre, out.get("_x_unit", ""))),
         flag, out["kind"], nxt)
    out.pop("lines", None)
    out["unresolved"] = back   # how far its data came back between the lines, in σ (agree)
    _model_free(out, x, y, sigma, y_unit)


def agree(series: List[Dict[str, Any]], families: Sequence[Sequence[str]], rows: Sequence[Dict[str, Any]],
          x_axis: Dict[str, str], units: Dict[str, str], protocol: Optional[str] = None) -> None:
    """Readings that share their physics (a signal and its contrast) take one verdict on two lines: where one's two
    fitted lines are unresolved, no other's centres stand (seed 11's contrast kept "two dips" its signal called
    unresolved, W024)."""
    from .analysis import _clean
    for fam in families:
        group = [s for s in series if s.get("y") in fam and not s.get("group") and s.get("kind") in ("peak", "dip")]
        told = next((s for s in group if s.get("unresolved") is not None), None)
        if told is None:
            continue
        for s in group:
            if s.get("lines") != 2 or s.get("unresolved"):
                continue
            x, y, _ = _clean([r.get(x_axis["key"]) for r in rows], [r.get(s["y"]) for r in rows])
            if int(y.size) < 8:
                continue
            centres = [r["num"] for r in s.get("results") or [] if str(r.get("name")).startswith("center ")
                       and isinstance(r.get("num"), (int, float))]
            s["_x_unit"] = x_axis.get("unit", "")
            try:
                _unresolved(s, x, y, noise(y), 0.5 * (min(centres) + max(centres)) if centres else float(x.mean()),
                            "%s, which shares its physics, shows these two lines unresolved: no centre of either is "
                            "a result" % (told.get("name") or told["y"]),
                            _resolve_next(s["kind"], s.get("x") or "", x_axis.get("unit", ""), protocol),
                            units.get(s["y"], ""), told["unresolved"])
            finally:
                s.pop("_x_unit", None)


def _line(out: Dict[str, Any], claim: Dict[str, Any], x: Any, y: Any, sigma: float, x_name: str, y_name: str,
          x_unit: str, y_unit: str, protocol: Optional[str] = None) -> None:
    """One line claimed (a Lorentzian or a Gaussian): it stands only where it describes the shape and two overlapping
    lines don't beat it clearly; a flat-bottomed dip (two unresolved lines, or one power-broadened) has no centre,
    width or contrast of one line's (Erik's cw_odmr_fine, W020). Two lines the data don't resolve (resolved) have no
    centres either (a pulsed ODMR dip's "lower line at 2.86702 GHz", W024)."""
    from .analysis import fit as fit_curve, _double_starts, _fit_at, si
    np = _np()
    f = claim["fit"]
    nxt = _resolve_next(out["kind"], x_name, x_unit, protocol)
    if claim["model"] == "double_lorentzian":
        if resolved(f, x, y, sigma):
            return
        v = f["values"]
        gap, width, _ = separation(f)
        _unresolved(out, x, y, sigma, 0.5 * (v[2] + v[5]),
                    "two lines %s apart, not resolved from their %s widths: no centre of either is a result" % (
                        si(gap, x_unit), si(width, x_unit)), nxt, y_unit, valley(f, x, y, sigma))
        return
    k, n = claim["k"], int(y.size)
    one = aicc(float(((y - claim["y"]) ** 2).sum()), n, k)
    two, pair = math.inf, None
    if n >= 12:
        for p0 in [None] + _double_starts(np, f, x, y):
            g = fit_curve("double_lorentzian", x, y, p0)
            if g is None:
                continue
            b, a1, c1, w1, a2, c2, w2 = g["values"]
            # two lines that overlap into one flat-bottomed feature, each a real part of it (not a noise wiggle beside
            # a line: a second line anywhere beats one by AICc on a pure Lorentzian too)
            flat = abs(c2 - c1) < 0.5 * (w1 + w2) and (a1 > 0) == (a2 > 0) and \
                min(abs(a1), abs(a2)) >= 0.2 * max(abs(a1), abs(a2))
            score = aicc(float(((y - _fit_at(g, x)) ** 2).sum()), n, 7)
            if flat and score < two:
                two, pair = score, g
    if pair is not None and one - two > 2.5 * DELTA:
        _say(out, "%s has a flat-%s %s near %s = %s: two unresolved lines, or one %s" % (
            y_name, "topped" if out["kind"] == "peak" else "bottomed", out["kind"], x_name,
            si(float(f["values"][2]), x_unit), "power-broadened" if _microwave(x_name, x_unit, protocol)
            else "broadened"),
             "a %s doesn't describe the shape (two lines beat it by ΔAICc = %.0f): its centre, width and depth are "
             "no result" % (claim["model"].capitalize(), one - two), out["kind"], nxt)
        out["flat_bottomed"] = claim["model"]   # (an ODMR line's two hidden lines are told from it: analyze_run)
        _model_free(out, x, y, sigma, y_unit)
        return
    check = goodness(y, claim["y"], k, sigma)
    if check["z"] < -Z_RUNS:
        _say(out, "%s has a %s near %s = %s" % (y_name, out["kind"], x_name, si(float(f["values"][2]), x_unit)),
             "a %s doesn't describe the shape (%s): its width and depth are no result" % (
                claim["model"].capitalize(), check["why"]), out["kind"])
        _model_free(out, x, y, sigma, y_unit)


def accepted(analysis: Dict[str, Any]) -> Dict[str, Any]:
    """A run's analysis after a person accepted a fit: the issues, quality notes and sentences of the automatic
    assessment that the accepted fit contradicts ("no signal above the noise", "a possible peak", "flat") are cleared,
    so describe_run and the reports never say both (Kenji, W040)."""
    series = analysis.get("series") or []
    taken = set()
    for s in series:
        if isinstance(s, dict) and s.get("accepted") and s.get("kind") not in ("flat", "none", "no fit"):
            taken.update(str(n) for n in (s.get("y"), s.get("name")) if n)
    if not taken:
        return analysis
    names = "|".join(re.escape(n) for n in sorted(taken, key=len, reverse=True))
    mine = re.compile(r"\s*(?:%s)(?:[\s:\[(]|$)" % names)

    def contradicted(text: str) -> bool:
        """An issue or a sentence the accepted fit contradicts: about a curve it accepted (by its leading name), or
        the run-wide 'no measured column shows a signal'; never one about another curve."""
        return bool(_CONTRADICTED.search(text)) and (bool(mine.match(text)) or "no measured column" in text.lower())
    for key in ("issues", "quality"):
        if isinstance(analysis.get(key), list):
            analysis[key] = [i for i in analysis[key] if not contradicted(str(i))]
    said = analysis.get("assessment")
    if isinstance(said, str) and _CONTRADICTED.search(said):
        kept = [s for s in re.split(r"(?<=\.)\s+", said) if not contradicted(s)]
        told = (analysis.get("accepted_said") or {}).get("assessment") or ""
        analysis["assessment"] = " ".join(([told] if told else []) + kept).strip()
    return analysis
