"""Fits: a model fitted to data, with weights, a window and parameters held fixed; its chi-squared, covariance and
residuals kept with the run (run.h5: /fits/<name>).

A model is one of Kelvin's (MODELS: peaks, decays, oscillations, a resonator's S21 as a notch or in transmission
with its cable delay (S21_MODELS) and its loss against photon number (tls), decays convolved with the instrument
response, a signal saturating with power, graphene's R(n), Hall density and mobility, Hc2 after Ginzburg-Landau and
WHH) or the person's own expression in x, e.g. "a*exp(-x/tau) + c": every name in it that isn't x, a column of the
run (instrument.parameter, or col("name")), a function or a named constant (expr.py) is a parameter; a bare name that
is a column too is refused, as it could be either (expression_model). A model's knowns are values the person gives
with fix that are never fitted, only used for what follows (a transmission resonator's line transmission for Qi and
Qc; the power and attenuation for a photon number); without them the fit says what it lacks, never guesses them.

NumPy only (fits need no SciPy, which run_python has): weighted Levenberg-Marquardt with bounds and a numerical
Jacobian. Errors are one standard error from the covariance at the minimum: scaled by the reduced chi-squared when the
points carry no sigma of their own (their scatter sets the errors), taken as they are when they do (then the reduced
chi-squared says whether those sigma were right).

A fit says when it found nothing: its chi-squared is compared with a flat line's (an F test, times the places a peak
or a frequency could have been), and below SIGNIFICANT it is "not significant" (a Rabi "π time" of 29.77 ± 0.36 ns
once came from flat data). A fit that did not converge, whose parameters the data can't tell apart, that leaves
what it is for undetermined ("fr = 4 ± 77642376 GHz"), or a line on a dB trace's power that fits a power below zero
is FAILED, in its text and wherever it is kept."""
from __future__ import annotations

import ast
import json
import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import expr

QE = 1.602176634e-19
PHI0 = 2.067833848e-15
MAX_POINTS = 200_000          # a fit's points (a long trace is fitted whole up to this)
CURVE_POINTS = 400            # the model drawn over the data's range
GRID_DATA = 4000              # the data's own x a fit is drawn at, at most (drawn_grid): a figure draws 3000 a curve
SIGNIFICANT = 1e-3            # a fit that beats a flat line by less than noise does this often is no finding
from .rundata import DERIVED_LOCK as _STORE   # noqa: E402 - one writer of a run's derived.h5 at a time
OHMS = {"Ω": 1.0, "ohm": 1.0, "Ohm": 1.0, "ohms": 1.0, "mΩ": 1e-3, "kΩ": 1e3, "MΩ": 1e6, "GΩ": 1e9,
        "mOhm": 1e-3, "kOhm": 1e3, "MOhm": 1e6}
TESLA = {"T": 1.0, "mT": 1e-3, "µT": 1e-6, "uT": 1e-6, "G": 1e-4, "kG": 0.1, "Oe": 1e-4, "kOe": 0.1}   # Oe: µ0·H
VOLTS = {"V": 1.0, "mV": 1e-3, "µV": 1e-6, "uV": 1e-6, "kV": 1e3}


def _in_si(table: Dict[str, float], unit: str, si: str) -> Optional[float]:
    """The factor taking a unit to an SI one (a resistance to Ω): the table's, else by units.factor, so any way of
    writing it counts (mV/A is mΩ: a Hall voltage over a current gave no density, Ngozi); None: not that quantity."""
    if unit in table:
        return table[unit]
    from .units import UnitError, factor
    try:
        return factor(unit, si) if unit else None
    except (UnitError, ValueError, ZeroDivisionError):
        return None


def _ohms(unit: str) -> Optional[float]:
    return _in_si(OHMS, unit, "Ω")


def _tesla(unit: str) -> Optional[float]:
    return _in_si(TESLA, unit, "T")


LOCATIONS = ("x0", "x1", "x2", "fr", "V_D", "t0")   # parameters that say where along x a feature is
PEAK_MODELS = ("lorentzian", "gaussian", "double_lorentzian")


class FitError(ValueError):
    pass


def _np() -> Any:
    try:
        import numpy as np
    except ImportError:
        raise FitError("fitting needs NumPy, which this Kelvin does not have")
    return np

# ------------------------------------------------------------------ the minimiser


@dataclass
class Solution:
    p: Any                 # every parameter, held ones too
    cov: Any               # (JᵀJ)⁻¹ over the free ones, not yet scaled
    cost: float            # sum of the squared (weighted) residuals
    resid: Any
    iterations: int
    converged: bool
    message: str
    rank: int
    free: Any
    seen: Any = None       # each free parameter touched by a direction the covariance keeps (False: left out)


def least_squares(fun: Callable[[Any], Any], p0: Sequence[float], free: Optional[Sequence[int]] = None,
                  lower: Optional[Sequence[float]] = None, upper: Optional[Sequence[float]] = None,
                  scale: Optional[Sequence[float]] = None, max_iter: int = 200,
                  deadline: Optional[float] = None, places: Sequence[int] = ()) -> Solution:
    """Minimise sum(fun(p)**2) over the free parameters: Levenberg-Marquardt with Marquardt's scaling, every step
    kept inside the bounds. scale: each parameter's size, for the finite-difference steps (a parameter that starts at
    0 has no size of its own). places: parameters that are a place along x, stepped by their scale alone (a line at
    384 THz in Hz: 1.5e-8 of where it is was a step as wide as the line)."""
    np = _np()
    p = np.array(p0, dtype=float)
    k_all = p.size
    free = np.arange(k_all) if free is None else np.asarray(list(free), dtype=int)
    lo = np.full(k_all, -np.inf) if lower is None else np.asarray(lower, dtype=float)
    hi = np.full(k_all, np.inf) if upper is None else np.asarray(upper, dtype=float)
    p = np.clip(p, lo, hi)
    size = np.ones(k_all) if scale is None else np.abs(np.asarray(scale, dtype=float))

    def residual(q: Any) -> Any:
        with np.errstate(all="ignore"):
            return np.asarray(fun(q), dtype=float).ravel()

    def jacobian(q: Any, r: Any) -> Any:
        jac = np.empty((r.size, free.size))
        for col, j in enumerate(free):
            h = 1.5e-8 * (max(size[j], 1e-300) if j in places else max(abs(q[j]), size[j], 1e-300))
            for _ in range(3):   # a step the model can't feel (or one past a bound): another size
                step = h if q[j] + h <= hi[j] else -h
                t = q.copy()
                t[j] += step
                step = t[j] - q[j]   # the step as the value holds it (one at 3.84e14 is kept to 1/16)
                d = (residual(t) - r) / step if step else np.full(r.size, np.nan)
                if np.all(np.isfinite(d)) and np.any(d != 0):
                    break
                h *= 1e3
            jac[:, col] = np.where(np.isfinite(d), d, 0.0)
        return jac

    r = residual(p)
    if not np.all(np.isfinite(r)):
        raise FitError("the model gives no finite value at the starting parameters for %d of %d points"
                       % (int((~np.isfinite(r)).sum()), r.size))
    cost = float(r @ r)
    if free.size == 0:
        return Solution(p, np.zeros((0, 0)), cost, r, 0, True, "", 0, free)
    def scaled(jac: Any) -> Tuple[Any, Any]:
        """The Jacobian with unit columns, and the columns' norms: parameters of any size weigh alike (Marquardt's
        scaling), so neither the steps nor the covariance lose a small one to a large one."""
        norms = np.sqrt((jac * jac).sum(axis=0))
        norms[~(norms > 0)] = 1.0
        return jac / norms, norms

    lam, it, converged, message = 1e-3, 0, False, ""
    jac = jacobian(p, r)
    while it < max_iter:
        it += 1
        js, norms = scaled(jac)
        g = js.T @ r
        # a parameter at a bound that the step would push past it sits the step out, held there, and the others are
        # solved for without it (solved with it and clipped after, they crept on to the step limit: "did not converge")
        move = ~(((p[free] <= lo[free]) & (g > 0)) | ((p[free] >= hi[free]) & (g < 0)))
        if not move.any():   # every free parameter pressed against its bound: the best the bounds allow
            converged = True
            break
        a = (js.T @ js)[np.ix_(move, move)]
        eye = np.eye(a.shape[0])
        accepted = False
        while lam < 1e16:
            step = np.zeros(free.size)
            try:
                step[move] = -np.linalg.solve(a + lam * eye, g[move]) / norms[move]
            except np.linalg.LinAlgError:
                lam *= 10
                continue
            q = p.copy()
            q[free] = np.clip(p[free] + step, lo[free], hi[free])
            rq = residual(q)
            cq = float(rq @ rq) if np.all(np.isfinite(rq)) else math.inf
            if cq < cost:
                accepted = True
                break
            lam *= 10
        if not accepted:   # no step lowers chi-squared: at a minimum
            converged = True
            break
        drop = (cost - cq) / max(cost, 1e-300)
        moved = np.max(np.abs(q - p)[free] / np.maximum(np.abs(p[free]), size[free]))
        p, r, cost = q, rq, cq
        lam = max(lam / 10, 1e-15)
        if drop < 1e-12 or moved < 1e-12 or cost == 0:
            converged = True
            break
        if deadline is not None and time.monotonic() > deadline:
            message = "stopped at the time limit before it converged"
            break
        jac = jacobian(p, r)
    if not converged and not message:
        message = "did not converge in %d steps" % max_iter
    jac = jacobian(p, r)
    js, norms = scaled(jac)
    _, sv, vt = np.linalg.svd(js, full_matrices=False) if js.size else (None, np.zeros(0), np.zeros((0, 0)))
    rank = int((sv > sv[0] * 1e-8).sum()) if sv.size and sv[0] > 0 else 0
    with np.errstate(over="ignore", divide="ignore", invalid="ignore"):   # a parameter the fit can't tell has an
        # infinite variance, which is what it says: the callers check what is finite, and numpy's warning said nothing
        # V·S⁻²·Vᵀ from the Jacobian's own SVD: (JᵀJ)⁻¹ squared its condition and pinv dropped the direction the data
        # fix least, the one with the largest variance (a line at 5 GHz in Hz: its slope ± 6e-15 for 2e-7)
        # (a direction the data don't touch at all, a decay far longer than the window, is left out: the rank says it)
        known = sv > sv[0] * 2.2e-16 * max(js.shape) if sv.size else np.zeros(0, dtype=bool)
        cov = (vt[known].T / sv[known] ** 2) @ vt[known] / np.outer(norms, norms) if js.size else np.zeros((0, 0))
        # a parameter no kept direction touches has no error at all (its zero variance is no precision)
        seen = (vt[known] ** 2).sum(axis=0) > 1e-12 if js.size else np.ones(free.size, dtype=bool)
    return Solution(p, cov, cost, r, it, converged, message, rank, free, seen)

# ------------------------------------------------------------------ special functions NumPy lacks


def erfcx(x: Any) -> Any:
    """exp(x²)·erfc(x) for x >= 0 (Numerical Recipes' erfcc, relative error below 1.2e-7)."""
    np = _np()
    x = np.asarray(x, dtype=float)
    t = 1.0 / (1.0 + 0.5 * x)
    return t * np.exp(-1.26551223 + t * (1.00002368 + t * (0.37409196 + t * (0.09678418 + t * (
        -0.18628806 + t * (0.27886807 + t * (-1.13520398 + t * (1.48851587 + t * (-0.82215223 + t * 0.17087277)))))))))


def erfc(x: Any) -> Any:
    np = _np()
    x = np.asarray(x, dtype=float)
    a = np.abs(x)
    with np.errstate(over="ignore", under="ignore"):
        pos = erfcx(a) * np.exp(-a * a)
    return np.where(x >= 0, pos, 2.0 - pos)


def digamma(x: Any) -> Any:
    """ψ(x) for x > 0: shifted up past 6, then the asymptotic series."""
    np = _np()
    x = np.array(x, dtype=float)
    acc = np.zeros_like(x)
    for _ in range(8):
        small = x < 6
        if not small.any():
            break
        acc = acc - np.where(small, 1.0 / np.where(small, x, 1.0), 0.0)
        x = np.where(small, x + 1, x)
    inv = 1.0 / (x * x)
    return acc + np.log(x) - 0.5 / x - inv * (1 / 12 - inv * (1 / 120 - inv * (1 / 252 - inv * (1 / 240 - inv / 132))))


def _betacf(a: float, b: float, x: float) -> float:
    """The incomplete beta function's continued fraction (Lentz's method, as in Numerical Recipes)."""
    tiny = 1e-300
    c, d = 1.0, 1.0 - (a + b) * x / (a + 1.0)
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 500):
        for aa in (m * (b - m) * x / ((a - 1.0 + 2 * m) * (a + 2 * m)),
                   -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 1.0 + 2 * m))):
            d = 1.0 + aa * d
            d = 1.0 / (d if abs(d) > tiny else tiny)
            c = 1.0 + aa / c
            c = c if abs(c) > tiny else tiny
            h *= d * c
        if abs(d * c - 1.0) < 1e-14:
            break
    return h


def betai(a: float, b: float, x: float) -> float:
    """The regularised incomplete beta function I_x(a, b)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1) / (a + b + 2):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1 - x) / b


def f_sf(f: float, d1: float, d2: float) -> float:
    """How often noise alone gives an F statistic this large, with (d1, d2) degrees of freedom: the chance that a
    model with d1 more parameters improves on a simpler one this much by luck."""
    if not f > 0:
        return 1.0
    if not math.isfinite(f):
        return 0.0
    return betai(d2 / 2.0, d1 / 2.0, d2 / (d2 + d1 * f))

# ------------------------------------------------------------------ models


def chi2_sf(chi2: float, dof: int) -> float:
    """The chance of a chi-squared at least this large for dof degrees of freedom (the regularized upper incomplete
    gamma Q(dof/2, chi2/2): a series below a + 1, a continued fraction above)."""
    a, x = dof / 2.0, max(chi2, 0.0) / 2.0
    if x <= 0:
        return 1.0
    lead = a * math.log(x) - x - math.lgamma(a)
    if x < a + 1:
        term = total = 1.0 / a
        n = a
        for _ in range(1000):
            n += 1
            term *= x / n
            total += term
            if abs(term) < abs(total) * 1e-15:
                break
        return max(0.0, 1.0 - total * math.exp(lead))
    b, c, d = x + 1 - a, 1e300, 1.0 / (x + 1 - a)
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        d = 1e-300 if abs(d) < 1e-300 else d
        c = b + an / c
        c = 1e-300 if abs(c) < 1e-300 else c
        d = 1.0 / d
        h *= d * c
        if abs(d * c - 1) < 1e-15:
            break
    return min(1.0, math.exp(lead) * h)


@dataclass
class Model:
    name: str
    params: Tuple[str, ...]
    f: Callable[[Any, Dict[str, Any]], Any]      # f(x, {parameter: value}) -> y (complex for a complex model)
    formula: str
    guess: Callable[[Any, Any], Dict[str, float]]
    units: Callable[[str, str], Dict[str, str]]
    about: str = ""
    lower: Dict[str, float] = field(default_factory=dict)
    upper: Dict[str, float] = field(default_factory=dict)
    held: Dict[str, float] = field(default_factory=dict)    # held at these values unless start: frees them
    needs: Tuple[str, ...] = ()                              # values the person must give (fix:)
    constants: Tuple[str, ...] = ()                          # never fitted: given with fix (or their held value)
    derived: Optional[Callable[[Dict[str, float], str, str], List[Tuple[str, float, str]]]] = None
    complex: bool = False
    x_ref: bool = False                                      # x is counted from the first x of the window
    columns: Tuple[str, ...] = ()                            # run columns an expression model reads
    sizes: Optional[Callable[[Any, Any], Dict[str, float]]] = None   # how much each parameter matters, for steps
    must: Tuple[str, ...] = ()                               # what the fit is for: not determined, it failed
    # values a person gives with fix that are never parameters, only for what follows from the fit ({name: (unit,
    # what it is)}: a transmission resonator's line transmission, the power and attenuation for a photon number)
    knowns: Dict[str, Tuple[str, str]] = field(default_factory=dict)
    # what the fitted values and the knowns given say beyond the numbers: (warnings, notes), e.g. what Qi needs
    says: Optional[Callable[[Dict[str, float], Dict[str, float], str], Tuple[List[str], List[str]]]] = None
    hints: Dict[str, str] = field(default_factory=dict)      # what a value it needs is, with a typical one
    # other places to start from beside guess, each tried, the best fit kept (fit): one start alone collapsed on a
    # noisy trace (a resonator's circle read its delay 4 times off: "Ql = (1 ± 1e14)e21, A = 0", Priya, F129)
    starts: Optional[Callable[[Any, Any], List[Dict[str, float]]]] = None
    starts_said: str = ""                                    # what those starts are, said when one of them wins
    said: Tuple[str, ...] = ()                               # the model's own notes (a bare name that is a column)


def _median(np: Any, a: Any) -> float:
    return float(np.median(a)) if np.size(a) else 0.0


def _step(np: Any, x: Any) -> float:
    d = np.abs(np.diff(x))
    d = d[d > 0]
    return float(np.median(d)) if d.size else 1.0


CENTER_OF = {"fwhm": "x0", "w1": "x1", "w2": "x2"}   # a line's width, and the parameter that says where it is


def local_step(np: Any, x: Any, center: float, width: float) -> float:
    """The step between points where a line at `center`, `width` wide, lies: the median step among the points within
    a width of its center, and the two each side of it. A segmented sweep, or a values: list denser near the line,
    has its fine step there: a line 90 kHz wide sampled every 25 kHz inside a sweep stepped by 100 kHz elsewhere
    "followed a single point" against the whole sweep's median step."""
    u = np.unique(np.asarray(x, dtype=float))   # sorted
    u = u[np.isfinite(u)]
    if u.size < 2:
        return 1.0
    if not (math.isfinite(center) and math.isfinite(width)):
        return _step(np, u)
    k = int(np.searchsorted(u, center))
    lo = max(0, min(int(np.searchsorted(u, center - abs(width))), k - 2))
    hi = min(u.size, max(int(np.searchsorted(u, center + abs(width), "right")), k + 2))
    d = np.diff(u[lo:hi])
    return float(np.median(d)) if d.size else _step(np, u)


def _peak(np: Any, x: Any, y: Any) -> Tuple[float, float, float, float, int]:
    """(background, amplitude, center, FWHM, index) of the largest excursion from the edges' level. On a curve whose
    largest excursion is within ten times its point-to-point noise, of the curve smoothed: a noise spike is no start
    (a Lorentzian started at one on a 5 dB trace "fwhm = 16.7 kHz, Q = 2.4e5" beside its 768 kHz line, Priya)."""
    n = y.size
    edge = max(2, n // 7)
    base = _median(np, np.concatenate([y[:edge], y[-edge:]]))
    k = int(np.argmax(np.abs(y - base)))
    amp = float(y[k] - base)
    if n >= 30:
        d2 = y[2:] - 2 * y[1:-1] + y[:-2]
        noise = 1.4826 * float(np.median(np.abs(d2 - np.median(d2)))) / math.sqrt(6)
        if abs(amp) < 10 * noise:
            y = _smooth(np, y, max(3, n // 25))
            k = int(np.argmax(np.abs(y - base)))
            amp = float(y[k] - base)
    inside = (y - (base + amp / 2)) * np.sign(amp or 1.0) > 0
    left = k
    out = np.flatnonzero(~inside[:k])
    left = int(out[-1]) if out.size else 0
    out = np.flatnonzero(~inside[k:])
    right = k + int(out[0]) if out.size else n - 1
    width = max(abs(float(x[right] - x[left])), 2 * _step(np, x))
    return base, amp, float(x[k]), width, k


def _lorentz(x: Any, c: float, w: float) -> Any:
    return 1.0 / (1.0 + ((x - c) / (abs(w) / 2 + 1e-300)) ** 2)


def _smooth(np: Any, y: Any, m: int) -> Any:
    """Each point's mean with its neighbours, about m points in all (fewer near the ends): from cumulative sums, so a
    wide window over a long trace (a fit takes 200,000 points) costs no more than a narrow one."""
    y = np.asarray(y, dtype=float)
    half = int(m) // 2
    if half < 1 or y.size < 3:
        return y
    total = np.concatenate([[0.0], np.cumsum(y)])
    i = np.arange(y.size)
    lo, hi = np.maximum(i - half, 0), np.minimum(i + half + 1, y.size)
    return (total[hi] - total[lo]) / (hi - lo)


def _halfway(np: Any, v: Any, i: int) -> Tuple[int, int]:
    """The nearest points either side of i where v is down to half of v[i] (the ends where it never is)."""
    out = np.flatnonzero(v[:i] <= v[i] / 2)
    lo = int(out[-1]) if out.size else 0
    out = np.flatnonzero(v[i:] <= v[i] / 2)
    return lo, (i + int(out[0]) if out.size else v.size - 1)


def _doublet_starts(np: Any, x: Any, y: Any) -> Tuple[List[Tuple[float, List[float]]], int]:
    """Places to start two Lorentzians, best first, each as the sum of squares it leaves with its best level and
    amplitudes (linear least squares, cheap) and its [y0, A1, x1, w1, A2, x2, w2]; and the largest feature's half
    maximum, in points. Both lines have that feature's sign. They sit at two features of that sign where the curve shows
    two (a valley between them), at the one feature split in two, evenly or lopsided, or at it and where its own line
    leaves most behind (a shoulder); neither line is wider than twice the gap between them."""
    n = y.size
    base, amp, _, _, k = _peak(np, x, y)
    step = _step(np, x)
    # the largest feature is the one standing highest above the noise on the curve averaged over 1, 3, 5, 9, ... points
    # (the noise falling as the root of their number; not at the ends, where fewer are averaged): a noisy point stands
    # out unaveraged, a line averaged over about its width. On the points alone, one noisy point above a broad shallow
    # dip gave the dip's lines the wrong sign
    sign, top, most, size, h = (-1.0 if amp < 0 else 1.0), k, abs(amp), 1, 1
    while 2 * h + 1 <= n // 8:
        d = (_smooth(np, y, 2 * h + 1) - base)[h:n - h]
        i = int(np.argmax(np.abs(d)))
        stands = abs(float(d[i])) * math.sqrt(2 * h + 1)
        if stands > most:
            sign, top, most, size = (-1.0 if d[i] < 0 else 1.0), h + i, stands, 2 * h + 1
        h *= 2
    height = most / math.sqrt(size)
    # a point's noise, from the differences between neighbours (a line wider than a few steps hardly moves them); the
    # features are looked for on a curve averaged over enough points that the noise's largest excursion among them all
    # (about √(2 ln n) times its size) is a third of the largest feature, never over more than a quarter of that one's
    # width: a valley between two lines must survive the averaging
    noise = 1.05 * _median(np, np.abs(np.diff(y))) if n > 2 else 0.0
    want = (3 * noise * math.sqrt(2 * math.log(max(n, 2))) / height) ** 2 if height else 1.0
    lo, hi = _halfway(np, sign * (_smooth(np, y, size) - base), top)
    m, v = 0, sign * (y - base)
    for _ in range(10):   # noise ends a half maximum early: measured again on the averaged curve until it holds
        wider = int(min(want, (hi - lo) / 4))
        if wider <= m:
            break
        m = wider
        v = sign * (_smooth(np, y, m) - base)
        lo, hi = _halfway(np, v, int(np.argmax(v)))
    top = int(np.argmax(v))
    lo, hi = _halfway(np, v, top)
    c0 = float(x[top])
    mid, wide = (float(x[lo]) + float(x[hi])) / 2, max(float(x[hi] - x[lo]), 2 * step)
    narrow = max(2 * min(c0 - float(x[lo]), float(x[hi]) - c0), 2 * step)   # the side with no second line in it

    def outer(i: int, other: int) -> float:
        """A line's width from its half maximum on the side away from the other line."""
        a, b = _halfway(np, v, i)
        return 2 * float(x[i] - x[a] if other > i else x[b] - x[i])

    # two features: the top and each of the others standing highest above the valley between them, or above the level
    # where that valley reaches it (the lowest point between, from running minima outward from the top: one pass over
    # the points however many maxima noise makes)
    valley = np.concatenate([np.minimum.accumulate(v[top::-1])[::-1][:-1], np.minimum.accumulate(v[top:])])
    maxima = np.flatnonzero((v[1:-1] > v[:-2]) & (v[1:-1] >= v[2:]) & (v[1:-1] > 0)) + 1
    maxima = maxima[maxima != top]
    above = v[maxima] - np.maximum(valley[maxima], 0.0)
    starts = [(c0, outer(top, j), float(x[j]), outer(j, top)) for j in maxima[np.argsort(-above, kind="stable")][:4]]
    starts.append((mid - wide / 4, wide / 2, mid + wide / 4, wide / 2))   # one feature split in two
    if abs(mid - c0) >= step:   # a lopsided one: the second line on its broad side
        starts.append((c0, narrow, 2 * mid - c0, wide / 2))
    # the top's own line, and the second where that one leaves most behind of the same sign (a shoulder)
    one = _lorentz(x, c0, narrow)
    cols = np.column_stack([np.ones(n), one])
    rest = _smooth(np, sign * (y - cols @ np.linalg.lstsq(cols, y, rcond=None)[0]), m)
    j = int(np.argmax(rest))
    a, b = _halfway(np, rest, j)
    starts.append((c0, narrow, float(x[j]), float(x[b] - x[a])))
    scored = []
    for c1, w1, c2, w2 in starts:
        cap = max(2 * abs(c2 - c1), 2 * step)   # no line takes in both
        w1, w2 = min(max(w1, 2 * step), cap), min(max(w2, 2 * step), cap)
        cols = np.column_stack([np.ones(n), _lorentz(x, c1, w1), _lorentz(x, c2, w2)])
        coef = np.linalg.lstsq(cols, y - base, rcond=None)[0]
        if not (sign * coef[1] > 0 and sign * coef[2] > 0):   # a line of the other sign: not a start this guess gives
            continue
        r = y - base - cols @ coef
        scored.append((float(r @ r), [base + float(coef[0]), float(coef[1]), c1, w1, float(coef[2]), c2, w2]))
    if not scored:   # no start's best amplitudes both have that sign (a flat curve): the top's line and a small second
        scored.append((0.0, [base, sign * height, c0, narrow, sign * height / 10, starts[-1][2],
                             max(starts[-1][3], 2 * step)]))
    scored.sort(key=lambda s: s[0])
    return scored, hi - lo


def _doublet_guess(np: Any, x: Any, y: Any) -> Dict[str, float]:
    """Where two Lorentzians start: from each of _doublet_starts a short fit, its amplitudes kept to the largest
    feature's sign and its widths to at least the step, and of those the one that leaves least behind.

    The second line once started where one Lorentzian of the largest feature's width left most behind, whatever its
    sign. For a doublet whose half maximum spans both dips, that width took in both: the line overshot beside them and
    the second started as a peak. An ODMR doublet of two 8 % dips 6 MHz apart was fitted as a broad dip with a peak in
    it, R² 0.846, where two dips gave 0.907 (field report 2026-11-17). One start, however placed, can still leave the
    fit in a doublet's wrong minimum; the best of a few short fits seldom does, and costs about what the long fit from
    a poor start did."""
    starts, wide = _doublet_starts(np, x, y)
    sign = -1.0 if starts[0][1][1] < 0 else 1.0
    keep = (0.0, math.inf) if sign > 0 else (-math.inf, 0.0)
    # a long trace is fitted from each start on the means of a few points at a time: 4000 to 8000 of them, each mean
    # over no more than an eighth of the largest feature's half maximum, which they leave as it is
    b = int(max(1, min(x.size // 4000, wide // 8)))
    if b > 1:
        cut = x.size // b * b
        x, y = x[:cut].reshape(-1, b).mean(axis=1), y[:cut].reshape(-1, b).mean(axis=1)
    step = _step(np, x)   # no narrower than the step: a line on one noisy point is no start
    lower = [-math.inf, keep[0], -math.inf, step, keep[0], -math.inf, step]
    upper = [math.inf, keep[1], math.inf, math.inf, keep[1], math.inf, math.inf]
    size = float(np.ptp(y)) or 1.0

    def resid(p: Any) -> Any:
        return p[0] + p[1] * _lorentz(x, p[2], p[3]) + p[4] * _lorentz(x, p[5], p[6]) - y
    best = None
    for _, p in starts:
        try:
            sol = least_squares(resid, p, lower=lower, upper=upper, max_iter=50,
                                scale=[size, size, p[3], p[3], size, p[6], p[6]])
        except FitError:
            continue
        if best is None or sol.cost < best[0]:
            best = (sol.cost, [float(v) for v in sol.p])
    y0, a1, c1, w1, a2, c2, w2 = best[1] if best else starts[0][1]
    if abs(a2) > abs(a1):   # the larger line first, as the largest feature was
        a1, c1, w1, a2, c2, w2 = a2, c2, w2, a1, c1, w1
    return {"y0": y0, "A1": a1, "x1": c1, "w1": w1, "A2": a2, "x2": c2, "w2": w2}


def _gauss(np: Any, x: Any, c: float, w: float) -> Any:
    return np.exp(-4 * math.log(2) * (x - c) ** 2 / (w * w + 1e-300))


def _same(xu: str, yu: str) -> Callable[[str, str], Dict[str, str]]:
    return lambda x_unit, y_unit: {}


def _per(y_unit: str, x_unit: str) -> str:
    """y's unit per x's; y's own where x has none (never "V/1")."""
    if not x_unit:
        return y_unit
    return "%s/%s" % (y_unit or "1", x_unit)


def _q(v: Dict[str, float], x_unit: str, y_unit: str) -> List[Tuple[str, float, str]]:
    return [("Q (center/FWHM)", v["x0"] / v["fwhm"], "")] if x_unit == "Hz" and v["fwhm"] else []


def _lorentzian() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        return p["y0"] + p["A"] * _lorentz(x, p["x0"], p["fwhm"])

    def guess(x: Any, y: Any) -> Dict[str, float]:
        np = _np()
        b, a, c, w, _ = _peak(np, x, y)
        return {"y0": b, "A": a, "x0": c, "fwhm": w}
    return Model("lorentzian", ("y0", "A", "x0", "fwhm"), f, "y0 + A / (1 + ((x - x0) / (fwhm/2))²)", guess,
                 lambda xu, yu: {"y0": yu, "A": yu, "x0": xu, "fwhm": xu}, "a Lorentzian peak or dip",
                 lower={"fwhm": 0.0}, derived=_q, must=("x0", "fwhm"))


def _gaussian() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        return p["y0"] + p["A"] * _gauss(_np(), x, p["x0"], p["fwhm"])

    def guess(x: Any, y: Any) -> Dict[str, float]:
        np = _np()
        b, a, c, w, _ = _peak(np, x, y)
        return {"y0": b, "A": a, "x0": c, "fwhm": w}
    return Model("gaussian", ("y0", "A", "x0", "fwhm"), f, "y0 + A·exp(-4 ln2 (x - x0)²/fwhm²)", guess,
                 lambda xu, yu: {"y0": yu, "A": yu, "x0": xu, "fwhm": xu}, "a Gaussian peak or dip",
                 lower={"fwhm": 0.0}, derived=_q, must=("x0", "fwhm"))


def _double_lorentzian() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        return p["y0"] + p["A1"] * _lorentz(x, p["x1"], p["w1"]) + p["A2"] * _lorentz(x, p["x2"], p["w2"])

    def guess(x: Any, y: Any) -> Dict[str, float]:
        return _doublet_guess(_np(), x, y)
    return Model("double_lorentzian", ("y0", "A1", "x1", "w1", "A2", "x2", "w2"), f,
                 "y0 + A1/(1 + ((x - x1)/(w1/2))²) + A2/(1 + ((x - x2)/(w2/2))²)", guess,
                 lambda xu, yu: {"y0": yu, "A1": yu, "x1": xu, "w1": xu, "A2": yu, "x2": xu, "w2": xu},
                 "two Lorentzian peaks (FWHM w1, w2)", lower={"w1": 0.0, "w2": 0.0},
                 must=("x1", "w1", "x2", "w2"))


def _decay_guess(np: Any, x: Any, y: Any) -> Tuple[float, float, float]:
    """(final value, amplitude at the first x, time constant) of a decay counted from x[0]."""
    edge = max(2, y.size // 7)
    final = _median(np, y[-edge:])
    amp = float(y[:max(1, edge // 2)].mean() - final)
    dist = np.abs(y - final)
    below = np.flatnonzero(dist < abs(amp) / math.e)
    tau = float(x[below[0]] - x[0]) if below.size and below[0] > 0 else float(x[-1] - x[0]) / 3
    return final, amp, max(tau, _step(np, x))


def _exponential() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        np = _np()
        return p["y_inf"] + p["A"] * np.exp(np.maximum(-(x / p["tau"]), -700.0))

    def guess(x: Any, y: Any) -> Dict[str, float]:
        final, amp, tau = _decay_guess(_np(), x, y)
        return {"y_inf": final, "A": amp, "tau": tau}
    return Model("exponential", ("y_inf", "A", "tau"), f, "y_inf + A·exp(-(x - x_start)/tau)", guess,
                 lambda xu, yu: {"y_inf": yu, "A": yu, "tau": xu}, "an exponential decay or rise",
                 x_ref=True, must=("tau",))


def _stretched() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        np = _np()
        return p["y_inf"] + p["A"] * np.exp(-np.abs(x / p["tau"]) ** p["beta"])

    def guess(x: Any, y: Any) -> Dict[str, float]:
        final, amp, tau = _decay_guess(_np(), x, y)
        return {"y_inf": final, "A": amp, "tau": tau, "beta": 1.0}
    return Model("stretched_exponential", ("y_inf", "A", "tau", "beta"), f,
                 "y_inf + A·exp(-((x - x_start)/tau)^beta)", guess,
                 lambda xu, yu: {"y_inf": yu, "A": yu, "tau": xu, "beta": ""}, "a stretched exponential",
                 lower={"tau": 0.0, "beta": 0.05}, upper={"beta": 5.0}, x_ref=True, must=("tau",))


def _biexponential() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        np = _np()
        return p["y_inf"] + p["A1"] * np.exp(np.maximum(-x / p["tau1"], -700)) + \
            p["A2"] * np.exp(np.maximum(-x / p["tau2"], -700))

    def guess(x: Any, y: Any) -> Dict[str, float]:
        final, amp, tau = _decay_guess(_np(), x, y)
        return {"y_inf": final, "A1": 0.6 * amp, "tau1": tau * 1.6, "A2": 0.4 * amp, "tau2": tau / 4}
    return Model("biexponential", ("y_inf", "A1", "tau1", "A2", "tau2"), f,
                 "y_inf + A1·exp(-(x - x_start)/tau1) + A2·exp(-(x - x_start)/tau2)", guess,
                 lambda xu, yu: {"y_inf": yu, "A1": yu, "tau1": xu, "A2": yu, "tau2": xu}, "two exponential decays",
                 lower={"tau1": 0.0, "tau2": 0.0}, x_ref=True, must=("tau1", "tau2"))


def _with_irf(np: Any, t: Any, t0: float, tau: float, fwhm: float) -> Any:
    """exp(-(t - t0)/tau) for t > t0, convolved with a Gaussian of this FWHM (unit area), without overflow."""
    s = max(abs(fwhm), 1e-150) / 2.3548200450309493   # floors whose squares stay above 0: tau at its bound 0 (a
    tau = max(abs(tau), 1e-150)                         # trace with no decay) once divided 0 by 0
    d = t - t0
    u = (s / tau - d / s) / math.sqrt(2)
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        wide = np.exp(-d * d / (2 * s * s)) * erfcx(np.maximum(u, 0))      # u >= 0: the scaled form
        narrow = np.exp(np.minimum(s * s / (2 * tau * tau) - d / tau, 700)) * erfc(np.minimum(u, 0))
    return 0.5 * np.where(u >= 0, wide, narrow)


def _irf_guess(np: Any, x: Any, y: Any, two: bool) -> Dict[str, float]:
    """Where a decay convolved with the instrument response starts: for each sign the transient could have, its
    extreme (on the curve averaged over a few points), the level before it as the baseline, the rise's halfway point
    for t0 and irf and the tail's 1/e for tau; of the two, the start whose curve leaves less behind. The extreme was
    the point farthest from the median of the trace's first tenth: a scan with 4 % of it before time zero had the peak
    and the decay's start in that tenth, and the fit started from a step down at the trace's far end ("tau is not
    determined", Kenji)."""
    smooth = _smooth(np, y, max(1, y.size // 100))
    best: Optional[Tuple[float, Dict[str, float]]] = None
    for sign in (1.0, -1.0):
        k = int(np.argmax(sign * smooth))
        base = _median(np, y[: max(2, k // 2)]) if k > 3 else float(y.min() if sign > 0 else y.max())
        peak = float(y[k] - base)
        rise = np.flatnonzero((y[:k + 1] - base) * np.sign(peak or 1) < abs(peak) / 2)
        t_half = float(x[rise[-1]]) if rise.size else float(x[0])
        fwhm = max(2 * (float(x[k]) - t_half), 2 * _step(np, x))
        tail = slice(k, y.size)
        _, _, tau = _decay_guess(np, x[tail] - x[k], y[tail])
        g = {"y0": base, "t0": t_half + fwhm / 4, "irf": fwhm}
        if two:
            g.update(A1=0.7 * peak, tau1=tau * 1.5, A2=0.3 * peak, tau2=max(tau / 5, fwhm / 4))
            parts = [(g["A1"], g["tau1"]), (g["A2"], g["tau2"])]
        else:
            g.update(A=peak, tau=tau)
            parts = [(peak, tau)]
        curve = base + sum(a * _with_irf(np, x, g["t0"], t, fwhm) for a, t in parts)
        with np.errstate(all="ignore"):
            cost = float(np.sum((curve - y) ** 2))
        if best is None or (math.isfinite(cost) and not cost >= best[0]):
            best = (cost, g)
    return best[1]


def _exp_irf() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        return p["y0"] + p["A"] * _with_irf(_np(), x, p["t0"], p["tau"], p["irf"])
    return Model("exp_irf", ("y0", "A", "tau", "t0", "irf"), f,
                 "y0 + A·[exp(-(x - t0)/tau) for x > t0] ⊗ Gaussian(FWHM irf)",
                 lambda x, y: _irf_guess(_np(), x, y, False),
                 lambda xu, yu: {"y0": yu, "A": yu, "tau": xu, "t0": xu, "irf": xu},
                 "an exponential decay starting at t0, convolved with a Gaussian instrument response",
                 lower={"tau": 0.0, "irf": 0.0}, must=("tau",))


def _biexp_irf() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        np = _np()
        return p["y0"] + p["A1"] * _with_irf(np, x, p["t0"], p["tau1"], p["irf"]) + \
            p["A2"] * _with_irf(np, x, p["t0"], p["tau2"], p["irf"])
    return Model("biexp_irf", ("y0", "A1", "tau1", "A2", "tau2", "t0", "irf"), f,
                 "y0 + [A1·exp(-(x - t0)/tau1) + A2·exp(-(x - t0)/tau2) for x > t0] ⊗ Gaussian(FWHM irf)",
                 lambda x, y: _irf_guess(_np(), x, y, True),
                 lambda xu, yu: {"y0": yu, "A1": yu, "tau1": xu, "A2": yu, "tau2": xu, "t0": xu, "irf": xu},
                 "two exponential decays starting at t0, convolved with a Gaussian instrument response (pump-probe, "
                 "time-resolved photoluminescence)", lower={"tau1": 0.0, "tau2": 0.0, "irf": 0.0},
                 must=("tau1", "tau2"))


def rabi_turn(f: float, phi: float, x_start: float, turns: float,
              first: Optional[Tuple[float, float]] = None) -> float:
    """Where a Rabi oscillation's fitted cosine, cos(2π f (x - x_start) + phi), has turned by `turns` half periods (1:
    the π pulse, 0.5: π/2) since the extreme it starts at, the one nearest no pulse (x = 0): the fitted phase counted
    in, as a pulse's rise shifts it. The half period alone put Erik's π pulse at 91.79 ns, where the fit's first
    minimum lay at 97.6 ns. first: (x, level) of the shortest pulse, its level from the cosine's midline in amplitudes
    ((y - y0)/A, 0 when within the noise). Points there over half an amplitude on the other side of the midline from
    the cosine mean pulses that act late by over a quarter period: it starts at the next extreme of their side the
    cosine reaches (the nearest to x = 0 was the other state, and a 40 ns π pulse read 14.2 ns, bright again)."""
    w = 2 * math.pi * f
    at0 = phi - w * x_start   # the cosine's phase at x = 0
    k = round(at0 / math.pi)
    if first is not None and abs(first[1]) > 0.5:
        at = at0 + w * first[0]   # the cosine's phase at the shortest pulse
        if first[1] * math.cos(at) <= 0:
            k = math.ceil(at / math.pi)
            if (k % 2 == 0) != (first[1] > 0):   # even k: a maximum of the cosine
                k += 1
    return ((k + turns) * math.pi - at0) / w


# the experiments whose oscillation's turn may be a π pulse: a Rabi, or one whose experiment isn't known
UNKNOWN_OR_RABI = ("", "rabi", "written_sequence", "generic")


def _damped_cosine() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        np = _np()
        env = np.exp(-np.abs(x / p["tau"]) ** p["n"])
        return p["y0"] + p["A"] * env * np.cos(2 * math.pi * p["f"] * x + p["phi"])

    def guess(x: Any, y: Any) -> Dict[str, float]:
        np = _np()
        span = float(x[-1] - x[0]) or 1.0
        m = min(4096, max(16, x.size))
        grid = np.linspace(x[0], x[-1], m)
        v = np.interp(grid, x, y) - y.mean()
        spec = np.fft.rfft(v)
        k = 1 + int(np.argmax(np.abs(spec[1:]))) if spec.size > 1 else 1
        freq = k / (span * m / (m - 1))
        c = spec[k] if spec.size > k else 0j
        return {"y0": float(y.mean()), "A": float(2 * abs(c) / m), "f": freq, "phi": float(np.angle(c)),
                "tau": 2 * span, "n": 1.0}

    def derived(v: Dict[str, float], xu: str, yu: str) -> List[Tuple[str, float, str]]:
        out = [("period", 1 / v["f"], xu)] if v["f"] else []
        kind = str(v.get("_kind") or "")
        if xu == "s" and v["f"] and kind == "ramsey":
            # a Ramsey fringe's frequency is the detuning, its envelope T2*: its turn is no π pulse (a "π time for
            # Rabi" of 246 ns from a 2.4 MHz detuning, carried into a report, could go into the next sequence: Erik,
            # W018)
            return out + [("detuning (the fringe frequency)", v["f"], "Hz"),
                          ("T2* (the envelope's 1/e time)", v["tau"], "s")]
        if xu == "s" and v["f"] and kind not in UNKNOWN_OR_RABI:   # an echo, a T1, a time series: no pulse's turn
            return out
        if xu == "s" and v["f"]:
            out.append(("half period", 0.5 / v["f"], "s"))
            lead = v.get("_y_first", v["y0"]) - v["y0"]   # the shortest pulse's level, from the midline
            first = (v["_x_start"], lead / v["A"] if v["A"] and abs(lead) > 2 * v.get("_noise", 0.0) else 0.0)
            # named with the transition it drove where the run says (Erik: a π pulse is the transition's own)
            at = " at %s" % v["_drive"] if v.get("_drive") else ""
            out += [("π time for Rabi%s (the fit's first turn)" % at, rabi_turn(v["f"], v["phi"], v["_x_start"], 1.0,
                                                                                first), "s"),
                    ("π/2 time for Rabi%s" % at, rabi_turn(v["f"], v["phi"], v["_x_start"], 0.5, first), "s")]
        return out
    return Model("damped_cosine", ("y0", "A", "f", "phi", "tau", "n"), f,
                 "y0 + A·exp(-((x - x_start)/tau)^n)·cos(2π f (x - x_start) + phi)", guess,
                 lambda xu, yu: {"y0": yu, "A": yu, "f": "Hz" if xu == "s" else ("1/" + xu if xu else ""),
                                 "phi": "rad", "tau": xu, "n": ""},
                 "a damped oscillation (Rabi, Ramsey); the envelope's power n is held at 1 (exponential) unless "
                 "start or fix gives it (n: 2 is a Gaussian envelope)",
                 lower={"tau": 0.0, "f": 0.0}, held={"n": 1.0}, derived=derived, x_ref=True, must=("f",))


def _linear() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        return p["a"] + p["b"] * x

    def guess(x: Any, y: Any) -> Dict[str, float]:
        np = _np()
        b, a = np.polyfit(x, y, 1) if x.size > 1 and np.ptp(x) > 0 else (0.0, float(y.mean()))
        return {"a": float(a), "b": float(b)}

    def derived(v: Dict[str, float], xu: str, yu: str) -> List[Tuple[str, float, str]]:
        if xu == "V" and yu == "A" and v["b"]:
            return [("resistance (1/slope)", 1 / v["b"], "Ω")]
        if xu == "A" and yu == "V":
            return [("resistance (slope)", v["b"], "Ω")]
        return []
    return Model("linear", ("a", "b"), f, "a + b·x", guess, lambda xu, yu: {"a": yu, "b": _per(yu, xu)},
                 "a straight line", derived=derived)

def _quadratic() -> Model:
    """A parabola (a magnetoresistance against field, a level's curvature): the automatic analysis's quadratic, with
    where it turns, the level there and its curvature."""
    def f(x: Any, p: Dict[str, Any]) -> Any:
        return p["a"] + p["b"] * x + p["c"] * x * x

    def guess(x: Any, y: Any) -> Dict[str, float]:
        np = _np()
        c, b, a = np.polyfit(x, y, 2) if x.size > 2 and np.ptp(x) > 0 else (0.0, 0.0, float(y.mean()))
        return {"a": float(a), "b": float(b), "c": float(c)}

    def derived(v: Dict[str, float], xu: str, yu: str) -> List[Tuple[str, float, str]]:
        if not v["c"]:
            return []
        return [("vertex", -v["b"] / (2 * v["c"]), xu),
                ("level at the vertex", v["a"] - v["b"] ** 2 / (4 * v["c"]), yu),
                ("curvature", v["c"], _per(yu, xu + "²" if xu else ""))]
    return Model("quadratic", ("a", "b", "c"), f, "a + b·x + c·x²", guess,
                 lambda xu, yu: {"a": yu, "b": _per(yu, xu), "c": _per(yu, xu + "²" if xu else "")},
                 "a parabola: its vertex, the level there and its curvature", derived=derived)

# ------------------------------------------------------------------ a resonator's notch, with its cable delay


def _notch(np: Any, f: Any, p: Dict[str, Any]) -> Any:
    """S21 of a notch-type resonator (Probst et al., Rev. Sci. Instrum. 86, 024706 (2015)): the environment's
    amplitude a and phase alpha (at fr: counted from 0 Hz, the phase and the delay can't be told apart), the cable
    delay tau, then the resonance (fr, loaded Ql, |Qc|, impedance mismatch phi)."""
    env = p["a"] * np.exp(1j * (p["alpha"] - 2 * math.pi * (f - p["fr"]) * p["tau"]))
    return env * (1 - (p["Ql"] / p["Qc"]) * np.exp(1j * p["phi"]) / (1 + 2j * p["Ql"] * (f / p["fr"] - 1)))


def _circle(np: Any, z: Any) -> Tuple[complex, float, float]:
    """The circle through complex points (Kasa's algebraic fit): center, radius, rms distance from it."""
    x, y = z.real, z.imag
    a = np.column_stack([x, y, np.ones_like(x)])
    c, *_ = np.linalg.lstsq(a, x * x + y * y, rcond=None)
    xc, yc = c[0] / 2, c[1] / 2
    r = math.sqrt(max(c[2] + xc * xc + yc * yc, 0.0))
    return complex(xc, yc), r, float(np.sqrt(np.mean((np.abs(z - complex(xc, yc)) - r) ** 2)))


def _circle_phase(f: Any, z: Any) -> Tuple[float, complex, float, float, float, float]:
    """Probst's circle fit's first steps, for a notch and a transmission resonator alike: the cable delay that puts
    the data on a circle, the circle (its center and radius, the delay taken out), and the phase around its center
    (its value far below fr, fr, Ql): (tau, center, radius, theta0, fr, Ql)."""
    np = _np()
    n = f.size
    edge = max(3, n // 10)
    ph = np.unwrap(np.angle(z))
    sel = np.r_[0:edge, n - edge:n]
    slope = np.polyfit(f[sel], ph[sel], 1)[0] if np.ptp(f[sel]) > 0 else 0.0
    tau0 = -slope / (2 * math.pi)
    span = float(f[-1] - f[0]) or 1.0

    def spread(tau: float) -> float:
        return _circle(np, z * np.exp(2j * math.pi * f * tau))[2]
    best = min((spread(tau0 + d), tau0 + d) for d in np.linspace(-2.0, 2.0, 41) / span)[1]
    width = 4.0 / span / 40
    for _ in range(40):   # golden-section search for the tightest circle near the best delay
        a_, b_ = best - width, best + width
        g = 0.381966
        c1, c2 = a_ + g * (b_ - a_), b_ - g * (b_ - a_)
        best = c1 if spread(c1) < spread(c2) else c2
        width *= 0.7
    tau = best
    z1 = z * np.exp(2j * math.pi * f * tau)
    zc, r, _ = _circle(np, z1)
    theta = np.unwrap(np.angle(z1 - zc))
    k = int(np.argmax(np.abs(np.gradient(theta, f)))) if n > 4 else n // 2   # the phase turns fastest at fr
    fr = float(f[k])
    fwhm = max(span / 20, _step(np, f))
    p = np.array([float(theta[k]), fr, fr / fwhm])

    def phase(q: Any) -> Any:
        return q[0] + 2 * np.arctan(2 * q[2] * (1 - f / q[1])) - theta
    try:
        p = least_squares(phase, p, scale=[1.0, fwhm, p[2]], max_iter=100).p
    except FitError:
        pass
    return tau, zc, r, float(p[0]), float(p[1]), abs(float(p[2]))


def _notch_guess(f: Any, z: Any) -> Dict[str, float]:
    """Probst's circle fit: the circle and the phase around it (_circle_phase), then the off-resonant point (a,
    alpha) and the circle's size and tilt (|Qc|, phi)."""
    np = _np()
    tau, zc, r, theta0, fr, ql = _circle_phase(f, z)
    off = zc + r * np.exp(1j * (theta0 + math.pi))
    a = abs(off)
    alpha = float(np.angle(off * np.exp(-2j * math.pi * fr * tau)))   # the environment's phase at fr
    zc_n, r_n = zc / off, r / max(a, 1e-300)
    phi = -math.asin(max(-1.0, min(1.0, zc_n.imag / max(r_n, 1e-300))))
    qc = ql / max(2 * r_n, 1e-12)
    return {"fr": fr, "Ql": ql, "Qc": qc, "phi": phi, "a": a, "alpha": alpha, "tau": tau}


def _delay(np: Any, f: Any, h: Any) -> float:
    """The cable delay tau that best lines up h (the points over the resonance's shape) as one phasor: the largest
    |Σ h·exp(2πi f tau)|, by an FFT of h on an even grid of f padded eight times, so any delay is in reach (the
    circle's spread, searched within 2/span of the ends' phase slope, missed it on a noisy trace)."""
    n = f.size
    span = float(f[-1] - f[0])
    if n < 4 or not span > 0:
        return 0.0
    m = int(min(n, 4096))
    grid = np.linspace(float(f[0]), float(f[-1]), m)
    even = np.interp(grid, f, h.real) + 1j * np.interp(grid, f, h.imag)
    k = 8 * m
    power = np.abs(np.fft.ifft(even, k))
    j = int(np.argmax(power))
    step = span / (m - 1)
    return (j if j <= k // 2 else j - k) / (k * step)


def _line_center(np: Any, f: Any, p: Any) -> Tuple[float, float, float]:
    """A resonance's line in |S21|² (p, against f): (its center, its FWHM from its area over its height, its height
    over the edges' level). The area is a sum, which no single noise point cuts short as it did a half-power
    crossing (a 600 kHz line read 7.5 kHz wide, Ql 5e5, on Priya's -40 dBm trace)."""
    base, amp, c, _, _ = _peak(np, f, p)
    step = _step(np, f)
    area = float(np.sum(0.5 * (p[1:] + p[:-1] - 2 * base) * np.diff(f)))
    span = float(f[-1] - f[0]) or 1.0
    fwhm = 2 * area / (math.pi * amp) if amp else span / 10
    return c, min(max(fwhm, 2 * step), span), amp


def _shape_fit(np: Any, f: Any, w: Any, fr: float, fwhm: float, delay: bool) -> Dict[str, float]:
    """The Lorentzian resonance 1/(1 + 2i Ql (f/fr - 1)) that best matches w (complex) with a delay (when asked) and
    one complex amplitude: Ql among a few around fr/fwhm, the delay by _delay, the amplitude by least squares.
    {Ql, tau, amp (complex)}."""
    best: Optional[Tuple[float, float, float, complex]] = None
    for k in (0.5, 0.7, 1.0, 1.4, 2.0):
        ql = abs(fr) / max(fwhm * k, 1e-300)
        shape = 1.0 / (1 + 2j * ql * (f / fr - 1))
        h = w * np.conj(shape)
        tau = _delay(np, f, h) if delay else 0.0
        g = shape * np.exp(-2j * math.pi * (f - fr) * tau)
        norm = float(np.vdot(g, g).real) or 1e-300
        s = complex(np.vdot(g, w)) / norm
        score = abs(s) ** 2 * norm
        if best is None or score > best[0]:
            best = (score, ql, tau, s)
    assert best is not None
    return {"Ql": best[1], "tau": best[2], "amp": best[3]}


def _inline_line_start(f: Any, z: Any) -> List[Dict[str, float]]:
    """A transmission resonator's start from its line itself (_line_center, _shape_fit): fr at the |S21|² peak, Ql
    from its width, the delay and A·exp(i alpha) that best match the points to the resonance's shape."""
    np = _np()
    c, fwhm, _ = _line_center(np, f, np.abs(z) ** 2)
    s = _shape_fit(np, f, z, c, fwhm, True)
    return [{"fr": c, "Ql": s["Ql"], "A": abs(s["amp"]), "alpha": float(np.angle(s["amp"])), "tau": s["tau"]}]


def _notch_line_start(f: Any, z: Any) -> List[Dict[str, float]]:
    """A notch's start from its line: the environment's delay and a·exp(i alpha) from the points as they are (the dip
    a small part of them), then the dip divided out of it, 1 - S21/environment = (Ql/|Qc|)·exp(i phi)/(1 + 2i Ql
    (f/fr - 1)), matched as a transmission line is (_shape_fit) for fr, Ql, |Qc| and phi."""
    np = _np()
    tau = _delay(np, f, z)
    turn = np.exp(-2j * math.pi * (f - float(np.median(f))) * tau)
    env = complex(np.vdot(turn, z)) / (float(np.vdot(turn, turn).real) or 1e-300)
    if not abs(env) > 0:
        return []
    w = 1 - z / (env * turn)
    c, fwhm, _ = _line_center(np, f, np.abs(w) ** 2)
    s = _shape_fit(np, f, w, c, fwhm, False)
    depth = abs(s["amp"])
    alpha = float(np.angle(env * np.exp(-2j * math.pi * (c - float(np.median(f))) * tau)))
    return [{"fr": c, "Ql": s["Ql"], "Qc": s["Ql"] / max(depth, 1e-3), "phi": float(np.angle(s["amp"])),
             "a": abs(env), "alpha": alpha, "tau": tau}]


LINE_STARTS = "the line's own centre, width and delay"   # what the S21 models' starts are, when one wins


HBAR = 1.054571817e-34
KB = 1.380649e-23
H_PLANCK = 6.62607015e-34
# a resonance's x in a frequency's unit, never one guessed: x without a unit gives no photon number (GHz values taken
# as Hz gave 1.3e21 photons, 0.3.62's review)
HERTZ = {"Hz": 1.0, "kHz": 1e3, "MHz": 1e6, "GHz": 1e9}
# the photon number's name, in characters every figure's font and report's PDF show ("photon number ⟨n⟩" read
# "photon number ?n?" in both), and its assumptions, said with every fit that gives one
PHOTONS = "photon number n"
PHOTON_ASSUMES = ("the photon number is n = Ql²·P_in/(π·h·Qc·fr²), the mean number on resonance, with P_in = "
                  "power_dBm - attenuation_dB at the resonator's input (its error leaves out the attenuation's) and "
                  "Qc the coupling Q (a transmission resonator's two ports coupled alike)")
DRIVE_KNOWNS = {"power_dBm": ("dBm", "the source power driving the resonator"),
                "attenuation_dB": ("dB", "the attenuation between the source and the resonator's input")}


def photon_number(power_dbm: float, attenuation_db: float, fr_hz: float, ql: float, qc: float) -> float:
    """The mean number of photons in a resonator driven on resonance (PHOTON_ASSUMES): the power at its input in W
    from the source's dBm less the line's attenuation; Qc is the coupling Q (for a transmission resonator, both ports'
    together, each coupled alike: a drive through one of two equal ports sees half the coupling, as a notch's line
    does), so one formula serves both."""
    p_in = 10 ** ((power_dbm - attenuation_db - 30.0) / 10.0)
    w0 = 2 * math.pi * fr_hz
    return 2 * ql * ql * p_in / (qc * HBAR * w0 * w0)


def _photons(v: Dict[str, float], xu: str, qc: float) -> List[Tuple[str, float, str]]:
    """The photon number as a derived value, when the power and attenuation are known and x is in a frequency's unit."""
    if "power_dBm" not in v or "attenuation_dB" not in v or xu not in HERTZ or not qc > 0:
        return []
    return [(PHOTONS, photon_number(v["power_dBm"], v["attenuation_dB"], v["fr"] * HERTZ[xu], v["Ql"], qc), "")]


def _drive_says(v: Dict[str, float], knowns: Dict[str, float], xu: str, qc_known: bool) -> Tuple[List[str], List[str]]:
    """What a resonator fit says of its photon number: its assumptions when it gives one, what it lacks when the power
    is known but not the rest."""
    if "power_dBm" not in knowns:
        return [], []
    if "attenuation_dB" not in knowns:
        return [], ["no photon number: the attenuation between the source and the resonator is not known (record it "
                    "in the device's measurement chain, excitation {source: <the power setting>, attenuation_dB: ...}, "
                    "or give fix: {attenuation_dB: ...})"]
    if xu not in HERTZ:
        return [], ["no photon number: x is in %s, not a frequency's unit, so fr in Hz can't be told (give x_unit: "
                    "Hz, kHz, MHz or GHz, the unit its values are in)" % ("no unit" if not xu else xu)]
    return [], [PHOTON_ASSUMES] if qc_known else []


def _notch_derived(v: Dict[str, float], xu: str, yu: str) -> List[Tuple[str, float, str]]:
    inv_qi = 1 / v["Ql"] - math.cos(v["phi"]) / v["Qc"]
    qc = v["Qc"] / math.cos(v["phi"]) if math.cos(v["phi"]) else math.inf
    out = [("Qi (internal)", 1 / inv_qi if inv_qi > 0 else math.inf, ""),
           ("Qc (coupling, |Qc|/cos phi)", qc, ""),
           ("linewidth fr/Ql", v["fr"] / v["Ql"], xu)]   # in fr's own unit: none where x has none
    return out + _photons(v, xu, qc if math.isfinite(qc) else 0.0)


def _notch_says(v: Dict[str, float], knowns: Dict[str, float], xu: str) -> Tuple[List[str], List[str]]:
    return _drive_says(v, knowns, xu, True)


def _resonator() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        return _notch(_np(), x, p)
    return Model("resonator", ("fr", "Ql", "Qc", "phi", "a", "alpha", "tau"), f,
                 "a·exp(i(alpha - 2π f tau))·[1 - (Ql/|Qc|)·exp(i phi)/(1 + 2i Ql (f/fr - 1))]",
                 lambda x, y: _notch_guess(x, y),
                 lambda xu, yu: {"fr": xu, "Ql": "", "Qc": "", "phi": "rad", "a": "", "alpha": "rad", "tau": "s"},
                 "a notch-type resonator's complex S21 with the cable delay (circle fit, Probst et al. 2015): give "
                 "the phase with phase (a column or trace in deg or rad); with the magnitude alone, the delay and "
                 "alpha drop out",
                 lower={"Ql": 0.0, "Qc": 0.0, "a": 0.0}, derived=_notch_derived, complex=True, must=("fr", "Ql"),
                 sizes=lambda f, z: {"tau": 0.01 / (2 * math.pi * (float(_np().ptp(f)) or 1.0)), "phi": 0.01,
                                     "alpha": 0.01}, knowns=dict(DRIVE_KNOWNS), says=_notch_says,
                 starts=_notch_line_start, starts_said=LINE_STARTS)


def _resonator_magnitude() -> Model:
    """The notch from |S21| alone (linear, not dB): the dip's depth and width give Ql and |Qc|, its asymmetry phi."""
    def f(x: Any, p: Dict[str, Any]) -> Any:
        return _np().abs(_notch(_np(), x, dict(p, alpha=0.0, tau=0.0)))

    def guess(x: Any, y: Any) -> Dict[str, float]:
        np = _np()
        edge = max(3, y.size // 10)
        a = _median(np, np.concatenate([y[:edge], y[-edge:]]))
        power = (y / (a or 1.0)) ** 2
        b, amp, c, w, k = _peak(np, x, power)
        depth = min(max(float(y[k]) / (a or 1.0), 0.0), 0.99)
        ql = c / max(w, 1e-300)
        return {"fr": c, "Ql": ql, "Qc": ql / max(1 - depth, 1e-3), "phi": 0.0, "a": a}

    def starts(x: Any, y: Any) -> List[Dict[str, float]]:   # the dip's width from its area (_line_center)
        np = _np()
        c, fwhm, amp = _line_center(np, x, y * y)
        edge = max(3, y.size // 10)
        a = math.sqrt(max(_median(np, np.concatenate([y[:edge], y[-edge:]]) ** 2), 1e-300))
        depth = math.sqrt(max(a * a + amp, 0.0)) / a
        ql = c / max(fwhm, 1e-300)
        return [{"fr": c, "Ql": ql, "Qc": ql / max(1 - depth, 1e-3), "phi": 0.0, "a": a}]
    m = _resonator()
    return Model("resonator", ("fr", "Ql", "Qc", "phi", "a"), f, "|S21| = " + m.formula.replace("·exp(i(alpha - 2π f "
                 "tau))", ""), guess, m.units, "a notch-type resonator from its |S21| alone (no phase given)",
                 lower={"Ql": 0.0, "Qc": 0.0, "a": 0.0}, derived=_notch_derived, sizes=lambda f, z: {"phi": 0.01},
                 must=("fr", "Ql"), knowns=dict(DRIVE_KNOWNS), says=_notch_says, starts=starts,
                 starts_said=LINE_STARTS)

# ------------------------------------------------------------------ a transmission (inline) resonator


def _inline(np: Any, f: Any, p: Dict[str, Any]) -> Any:
    """S21 of a transmission resonator between two ports: the peak's height A (the line's own transmission times
    Ql/Qc, which one trace can't tell apart), the environment's phase alpha at fr and the cable delay tau, then the
    resonance (fr, loaded Ql)."""
    env = p["A"] * np.exp(1j * (p["alpha"] - 2 * math.pi * (f - p["fr"]) * p["tau"]))
    return env / (1 + 2j * p["Ql"] * (f / p["fr"] - 1))


LINE_KNOWN = {"line_dB": ("dB", "the line's own |S21| without the resonator (a thru calibration, or the resonator "
                                "tuned away)")}


def _inline_derived(v: Dict[str, float], xu: str, yu: str) -> List[Tuple[str, float, str]]:
    """Qi and Qc from the peak's height on the line's own transmission (Göppl et al., J. Appl. Phys. 104, 113904
    (2008)): |S21(fr)| = Ql/Qc once the line's is taken out, so Qc = Ql/|S21(fr)| and Qi = Ql/(1 - |S21(fr)|); then the
    photon number. Nothing without line_dB: never a guessed calibration."""
    if "line_dB" not in v:
        return []
    t = abs(v["A"]) / 10 ** (v["line_dB"] / 20)   # the transmission at resonance, the line's taken out
    qc = v["Ql"] / t if t > 0 else math.inf
    out = [("Qi (internal)", v["Ql"] / (1 - t) if t < 1 else math.inf, ""), ("Qc (coupling, both ports)", qc, ""),
           ("insertion loss at resonance", -20 * math.log10(t) if t > 0 else math.inf, "dB"),
           ("linewidth fr/Ql", v["fr"] / v["Ql"], xu)]
    return out + _photons(v, xu, qc if math.isfinite(qc) else 0.0)


def _inline_says(v: Dict[str, float], knowns: Dict[str, float], xu: str) -> Tuple[List[str], List[str]]:
    if "line_dB" not in knowns:
        return [], ["Ql only: the peak's height is Ql/Qc times the line's own transmission, which one trace can't "
                    "tell apart, so Qi, Qc and the photon number need the line's |S21| without the resonator: give "
                    "fix: {line_dB: ...} (from a thru calibration, or the resonator tuned away)"]
    return _drive_says(v, knowns, xu, True)


def _inline_guess(f: Any, z: Any) -> Dict[str, float]:
    """The circle through the origin a transmission resonator draws (the delay taken out, _circle_phase): its
    resonance point, opposite the origin, gives A and alpha."""
    np = _np()
    tau, zc, r, _, fr, ql = _circle_phase(f, z)
    alpha = math.remainder(float(np.angle(zc)) - 2 * math.pi * fr * tau, 2 * math.pi)   # within ±π, not -1532 rad
    return {"fr": fr, "Ql": ql, "A": abs(zc) + r, "alpha": alpha, "tau": tau}


def _inline_units(xu: str, yu: str) -> Dict[str, str]:
    return {"fr": xu, "Ql": "", "A": "", "alpha": "rad", "tau": "s"}   # fr in x's own unit, none guessed


def _transmission_resonator() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        return _inline(_np(), x, p)
    return Model("transmission_resonator", ("fr", "Ql", "A", "alpha", "tau"), f,
                 "A·exp(i(alpha - 2π (f - fr) tau)) / (1 + 2i Ql (f/fr - 1))", _inline_guess, _inline_units,
                 "a transmission (inline) resonator's complex S21, a peak, with the cable delay: give the phase with "
                 "phase; Qi and Qc need the line's own transmission (fix line_dB), the photon number the power and "
                 "attenuation too", lower={"Ql": 0.0, "A": 0.0}, derived=_inline_derived, complex=True,
                 must=("Ql", "fr"), sizes=lambda f, z: {"tau": 0.01 / (2 * math.pi * (float(_np().ptp(f)) or 1.0)),
                                                        "alpha": 0.01},
                 knowns=dict(LINE_KNOWN, **DRIVE_KNOWNS), says=_inline_says, starts=_inline_line_start,
                 starts_said=LINE_STARTS)


def _transmission_magnitude() -> Model:
    """The transmission resonator from |S21| alone (linear, not dB): a Lorentzian in power, |S21|² ∝ 1/(1 + (2Ql
    (f/fr - 1))²), so its FWHM in power is fr/Ql."""
    def f(x: Any, p: Dict[str, Any]) -> Any:
        return _np().abs(_inline(_np(), x, dict(p, alpha=0.0, tau=0.0)))

    def guess(x: Any, y: Any) -> Dict[str, float]:
        np = _np()
        _, _, c, w, k = _peak(np, x, y * y)
        return {"fr": c, "Ql": c / max(w, 1e-300), "A": float(abs(y[k]))}

    def starts(x: Any, y: Any) -> List[Dict[str, float]]:   # the peak's width from its area (_line_center)
        np = _np()
        c, fwhm, amp = _line_center(np, x, y * y)
        edge = max(3, y.size // 10)
        base = _median(np, np.concatenate([y[:edge], y[-edge:]]) ** 2)
        return [{"fr": c, "Ql": c / max(fwhm, 1e-300), "A": math.sqrt(max(base + amp, 1e-300))}]
    return Model("transmission_resonator", ("fr", "Ql", "A"), f, "|S21| = A / |1 + 2i Ql (f/fr - 1)|", guess,
                 _inline_units, "a transmission (inline) resonator from its |S21| alone (no phase given)",
                 lower={"Ql": 0.0, "A": 0.0}, derived=_inline_derived, must=("Ql", "fr"),
                 knowns=dict(LINE_KNOWN, **DRIVE_KNOWNS), says=_inline_says, starts=starts, starts_said=LINE_STARTS)


# a resonator's S21: (the model with its phase, the model on |S21| alone), the one place every caller picks it from
S21_MODELS: Dict[str, Tuple[Callable[[], Model], Callable[[], Model]]] = {
    "resonator": (_resonator, _resonator_magnitude),
    "transmission_resonator": (_transmission_resonator, _transmission_magnitude)}


def s21_model(key: str, phase: bool) -> Model:
    """A resonator's model on its complex S21 (phase given) or on |S21| alone."""
    return S21_MODELS[key][0 if phase else 1]()


def peak_or_dip(magnitude: Any, x: Any = None) -> int:
    """Whether a resonance in |S21| (linear) is a peak (1), a dip (-1) or neither beyond the noise (0): its largest
    excursion, in dB (its log), from the line's own level, a straight line in dB through both ends' points (a cable's
    loss tilts it: from the median of both ends, a 1.6 dB notch on a 4 dB tilt read as a peak, 0.3.62's review),
    against five times the point-to-point noise. x: the points' frequencies, in whatever order (else as given)."""
    np = _np()
    y = np.asarray(magnitude, dtype=float).ravel()
    f = np.arange(y.size, dtype=float) if x is None else np.asarray(x, dtype=float).ravel()
    ok = np.isfinite(y) & np.isfinite(f) & (y > 0)
    y, f = y[ok], f[ok]
    if y.size < 5:
        return 0
    order = np.argsort(f, kind="stable")
    y, f = np.log(y[order]), f[order] - float(np.mean(f))   # centred: a line's fit near 4e9 Hz loses no digits
    edge = max(2, y.size // 10)
    ends = np.r_[0:edge, y.size - edge:y.size]
    slope, level = np.polyfit(f[ends], y[ends], 1) if float(np.ptp(f[ends])) > 0 else (0.0, float(np.median(y)))
    r = y - (slope * f + level)
    up, down = float(r.max()), -float(r.min())
    noise = 1.4826 * float(np.median(np.abs(np.diff(r) - np.median(np.diff(r))))) / math.sqrt(2)
    if max(up, down) <= 5 * noise:
        return 0
    return 1 if up > down else -1


def s21_mismatch(key: str, magnitude: Any, x: Any = None) -> Optional[str]:
    """Why a resonator's model can't describe its trace, or None: a notch is a dip in S21 (a resonator beside the
    line), a transmission resonator a peak. The notch fitted a transmission peak's complex S21 with R² 0.9998 (a tiny
    background, phi past π/2) and gave "Qi = 2 ± 4848"; its numbers mean nothing there, whatever its R²."""
    shape = peak_or_dip(magnitude, x)
    if key == "resonator" and shape > 0:
        return "the trace rises at its resonance, a transmission peak, which the notch model (a dip: a resonator " \
               "beside the line) doesn't describe: fit transmission_resonator (Ql; Qi and Qc with fix line_dB)"
    if key == "transmission_resonator" and shape < 0:
        return "the trace dips at its resonance, a resonator beside the line, which the transmission model (a " \
               "peak) doesn't describe: fit resonator (the notch model: Ql, Qi and Qc)"
    return None

# ------------------------------------------------------------------ a resonator's loss against its photon number


def _tls() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        np = _np()
        with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
            loss = p["Fd"] / (1 + np.abs(x) / p["n_c"]) ** p["beta"] + 1 / p["Q_other"]
            return 1 / loss

    def guess(x: Any, y: Any) -> Dict[str, float]:
        np = _np()
        order = np.argsort(x)
        xs, ys = np.abs(x[order]), np.abs(y[order])
        k = max(1, xs.size // 5)
        lo, hi = _median(np, ys[:k]), _median(np, ys[-k:])
        q_other = hi * 1.5 if hi > lo else 2 * max(hi, 1.0)
        fd = max(1 / max(lo, 1e-300) - 1 / q_other, 1e-3 / q_other)
        tls = 1 / np.maximum(ys, 1e-300) - 1 / q_other
        below = np.flatnonzero(tls < fd / 2)
        nc = float(xs[below[0]]) if below.size and xs[below[0]] > 0 else float(np.median(xs[xs > 0])) if \
            np.any(xs > 0) else 1.0
        return {"Fd": fd, "n_c": nc, "beta": 0.5, "Q_other": q_other}

    def derived(v: Dict[str, float], xu: str, yu: str) -> List[Tuple[str, float, str]]:
        out = [("Qi at low power (n → 0)", 1 / (v["Fd"] + 1 / v["Q_other"]), yu)]
        if v.get("fr") and v.get("T"):
            out.append(("F·δ⁰_TLS (tanh(h·fr/2kB·T) taken out)",
                        v["Fd"] / math.tanh(H_PLANCK * v["fr"] / (2 * KB * v["T"])), ""))
        return out

    def says(v: Dict[str, float], knowns: Dict[str, float], xu: str) -> Tuple[List[str], List[str]]:
        lacks = [k for k in ("fr", "T") if not knowns.get(k)]   # fit_run's each_row gives fr from the rows' fits
        if not lacks:
            return [], []
        return [], ["Fd is F·δ⁰_TLS·tanh(h·fr/2kB·T): give fix: {%s} (%s) for F·δ⁰_TLS itself" % (
            ", ".join("%s: ..." % k for k in lacks), ", ".join("Hz" if k == "fr" else "K" for k in lacks))]
    return Model("tls", ("Fd", "n_c", "beta", "Q_other"), f, "1 / (Fd / (1 + x/n_c)^beta + 1/Q_other)", guess,
                 lambda xu, yu: {"Fd": "", "n_c": xu, "beta": "", "Q_other": yu},
                 "a resonator's internal Q against its photon number n (x), two-level systems saturating: Qi⁻¹ = "
                 "Fd/(1 + n/n_c)^beta + 1/Q_other, Fd = F·δ⁰_TLS·tanh(h·fr/2kB·T); beta is held at 0.5 (the "
                 "standard model) unless start or fix gives it",
                 lower={"Fd": 0.0, "n_c": 0.0, "beta": 0.0, "Q_other": 0.0}, upper={"beta": 2.0},
                 held={"beta": 0.5}, derived=derived, must=("Fd", "n_c"),
                 knowns={"fr": ("Hz", "the resonance frequency"), "T": ("K", "the sample's temperature")}, says=says)

# ------------------------------------------------------------------ a signal that saturates with power


def _saturation() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        np = _np()
        with np.errstate(divide="ignore", invalid="ignore"):
            return p["I_sat"] * x / (x + p["P_sat"]) + p["b"] * x + p["c"]

    def guess(x: Any, y: Any) -> Dict[str, float]:
        np = _np()
        order = np.argsort(x)
        xs, ys = x[order], y[order]
        tail = slice(int(xs.size * 0.7), xs.size)
        b = float(np.polyfit(xs[tail], ys[tail], 1)[0]) if xs[tail].size > 1 and np.ptp(xs[tail]) > 0 else 0.0
        r = ys - b * xs
        c = float(r[0])
        top = _median(np, r[tail]) - c
        half = np.flatnonzero((r - c) * np.sign(top or 1.0) >= abs(top) / 2)
        p_sat = max(float(xs[half[0]]) if half.size else float(np.median(xs)), _step(np, xs))
        i_sat = top * (xs[-1] + p_sat) / max(abs(xs[-1]), 1e-300)
        c = float(r[0] - i_sat * xs[0] / (xs[0] + p_sat)) if xs[0] + p_sat else c
        return {"I_sat": float(i_sat), "P_sat": float(p_sat), "b": b, "c": c}
    return Model("saturation", ("I_sat", "P_sat", "b", "c"), f, "I_sat·x/(x + P_sat) + b·x + c", guess,
                 lambda xu, yu: {"I_sat": yu, "P_sat": xu, "b": _per(yu, xu), "c": yu},
                 "a signal that saturates with power (photoluminescence, a fluorescence count rate): I_sat at "
                 "saturation, half of it at P_sat, over a linear background b·x + c",
                 lower={"P_sat": 0.0}, must=("I_sat", "P_sat"))

# ------------------------------------------------------------------ transport and superconductors


def _graphene() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        np = _np()   # x and y in the data's own units: _x_si and _y_si make them V and Ω (_si: a gate in mV, R in kΩ)
        n = p["C_g"] * p.get("_x_si", 1.0) * (x - p["V_D"]) / QE
        return p["R_c"] + p["aspect"] / (p.get("_y_si", 1.0) * QE * abs(p["mu"]) * np.sqrt(p["n0"] ** 2 + n * n))

    def guess(x: Any, y: Any) -> Dict[str, float]:
        np = _np()
        k = int(np.argmax(y))
        vd = float(x[k])
        far = int(np.argmax(np.abs(x - vd)))
        rc = float(y.min()) * 0.3
        return {"R_c": rc, "V_D": vd, "_far": float(abs(x[far] - vd)), "_rfar": float(y[far] - rc),
                "_rmax": float(y[k] - rc)}

    def derived(v: Dict[str, float], xu: str, yu: str) -> List[Tuple[str, float, str]]:
        return [("mobility", abs(v["mu"]) * 1e4, "cm²/(V·s)"), ("residual density n0", v["n0"] * 1e-4, "cm⁻²")]
    return Model("graphene", ("R_c", "mu", "n0", "V_D", "C_g", "aspect"), f,
                 "R_c + aspect / (e·mu·sqrt(n0² + (C_g (x - V_D)/e)²))", guess,
                 lambda xu, yu: {"R_c": yu or "Ω", "mu": "m²/(V·s)", "n0": "m⁻²", "V_D": xu or "V", "C_g": "F/m²",
                                 "aspect": ""},
                 "a graphene device's resistance against gate voltage: contact resistance, mobility, the residual "
                 "(puddle) density and the Dirac point. fix C_g (the gate's capacitance per area, F/m²; 285 nm "
                 "SiO2: 1.21e-4) and aspect (length/width of the channel)",
                 lower={"mu": 0.0, "n0": 0.0, "R_c": 0.0}, needs=("C_g", "aspect"), constants=("C_g", "aspect"),
                 derived=derived, must=("mu", "V_D"),
                 hints={"C_g": "the gate's capacitance per area; 285 nm SiO2: 1.21e-4",
                        "aspect": "the channel's length over its width, e.g. 3 for 6 µm by 2 µm"})


def _hall() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        return p["R0"] + p["R_H"] * x

    def guess(x: Any, y: Any) -> Dict[str, float]:
        np = _np()
        b, a = np.polyfit(x, y, 1) if x.size > 1 and np.ptp(x) > 0 else (0.0, float(y.mean()))
        return {"R0": float(a), "R_H": float(b)}

    def derived(v: Dict[str, float], xu: str, yu: str) -> List[Tuple[str, float, str]]:
        out: List[Tuple[str, float, str]] = []
        ohms, tesla = _ohms(yu or "Ω"), _tesla(xu or "T")
        if v["R_H"] and ohms and tesla:   # R_H in Ω/T whatever the prefixes (y in kΩ, x in mT)
            rh = v["R_H"] * ohms / tesla
            out.append(("carrier density n = 1/(e·|R_H|)", 1e-4 / (QE * abs(rh)), "cm⁻²"))
            out.append(("carriers", -1.0 if rh < 0 else 1.0, "electrons" if rh < 0 else "holes"))
            if v.get("rho_xx"):
                out.append(("Hall mobility |R_H|/rho_xx", abs(rh) / v["rho_xx"] * 1e4, "cm²/(V·s)"))
        return out
    return Model("hall", ("R0", "R_H", "rho_xx"), f, "R0 + R_H·B", guess,
                 lambda xu, yu: {"R0": yu or "Ω", "R_H": _per(yu or "Ω", xu or "T"), "rho_xx": "Ω"},
                 "the Hall resistance against field: the sheet density n = 1/(e|R_H|) (the sign says electrons or "
                 "holes) and, with fix rho_xx (the sheet resistance at zero field, Ω per square), the Hall mobility. "
                 "x must be the field in tesla",
                 held={"rho_xx": 0.0}, constants=("rho_xx",), derived=derived)


def _gl_hc2() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        return p["Bc2_0"] * (1 - (x / p["Tc"]) ** 2)

    def guess(x: Any, y: Any) -> Dict[str, float]:
        np = _np()
        k = int(np.argmax(x))
        tc = float(x[k]) * 1.1 if y[k] > 0 else float(x[k])
        return {"Tc": tc, "Bc2_0": float(y.max()) / max(1 - (float(x[int(np.argmax(y))]) / tc) ** 2, 0.05)}

    def derived(v: Dict[str, float], xu: str, yu: str) -> List[Tuple[str, float, str]]:
        tesla = _tesla(yu or "T")   # Bc2_0 is in y's unit (mT, Oe): the coherence length takes it in tesla
        if tesla is None:              # not a field: no coherence length (_field_unit says why)
            return []
        return [("GL coherence length xi(0)", math.sqrt(PHI0 / (2 * math.pi * abs(v["Bc2_0"] * tesla))) if v["Bc2_0"]
                 else math.inf, "m")]
    return Model("gl_hc2", ("Bc2_0", "Tc"), f, "Bc2_0·(1 - (T/Tc)²)", guess,
                 lambda xu, yu: {"Bc2_0": yu or "T", "Tc": xu or "K"},
                 "the upper critical field against temperature, Ginzburg-Landau's empirical parabola (x: T in K, "
                 "y: Bc2 in T)", lower={"Tc": 0.0}, derived=derived, must=("Bc2_0", "Tc"))


def _whh_h(t: Any) -> Any:
    """WHH's reduced field h(t) = Bc2(T) / (Tc·|dBc2/dT| at Tc), dirty limit without spin effects: the root of
    ln(1/t) = ψ(1/2 + 2h/(π² t)) - ψ(1/2), by bisection (h(0) = 0.693)."""
    np = _np()
    t = np.clip(np.asarray(t, dtype=float), 1e-6, 1.0)
    lo, hi = np.zeros_like(t), np.full_like(t, 1.0)
    target = np.log(1 / t)
    psi_half = float(digamma(np.array([0.5]))[0])
    for _ in range(60):
        mid = (lo + hi) / 2
        g = digamma(0.5 + 2 * mid / (math.pi ** 2 * t)) - psi_half
        lo, hi = np.where(g < target, mid, lo), np.where(g < target, hi, mid)
    return (lo + hi) / 2


def _whh_hc2() -> Model:
    def f(x: Any, p: Dict[str, Any]) -> Any:
        np = _np()
        t = np.asarray(x, dtype=float) / p["Tc"]
        return np.where(t < 1, p["Tc"] * p["S"] * _whh_h(t), 0.0)

    def guess(x: Any, y: Any) -> Dict[str, float]:
        np = _np()
        top = np.argsort(x)[-max(2, x.size // 3):]
        s, b = np.polyfit(x[top], y[top], 1) if np.ptp(x[top]) > 0 else (-1.0, float(y.max()))
        tc = -b / s if s < 0 else float(x.max()) * 1.1
        return {"Tc": float(tc), "S": float(abs(s)) or 1.0}

    def derived(v: Dict[str, float], xu: str, yu: str) -> List[Tuple[str, float, str]]:
        tesla = _tesla(yu or "T")   # Tc·S is in y's unit (mT, Oe): said in tesla
        if tesla is None:              # not a field (_field_unit says why)
            return []
        b0 = 0.693 * v["Tc"] * v["S"] * tesla
        return [("Bc2(0), WHH (0.693·Tc·S)", b0, "T"),
                ("GL coherence length xi(0)", math.sqrt(PHI0 / (2 * math.pi * b0)) if b0 > 0 else math.inf, "m")]
    return Model("whh_hc2", ("Tc", "S"), f, "Tc·S·h_WHH(T/Tc)", guess,
                 lambda xu, yu: {"Tc": xu or "K", "S": _per(yu or "T", xu or "K")},
                 "the upper critical field against temperature after Werthamer-Helfand-Hohenberg (dirty limit, no "
                 "spin effects): S is -dBc2/dT at Tc (x: T in K, y: Bc2 in T)", lower={"Tc": 0.0, "S": 0.0},
                 derived=derived, must=("Tc", "S"))


def _arrhenius() -> Model:
    """An activated process, y = A·exp(-Ea/(kB·T)) with Ea in eV: T is x in kelvin, x in °C (or mK, °F) taken to
    kelvin first (_si), said. Ngozi's own expression gave "Ea = 0.15008 ± 0.00012 °C" (W050)."""
    def f(x: Any, p: Dict[str, Any]) -> Any:
        np = _np()
        t = x * p.get("_T_scale", 1.0) + p.get("_T_offset", 0.0)
        with np.errstate(divide="ignore", invalid="ignore"):
            return p["A"] * np.exp(np.clip(-p["Ea"] / (KB_EV * t), -700.0, 700.0))

    def says(v: Dict[str, float], knowns: Dict[str, float], xu: str) -> Tuple[List[str], List[str]]:
        notes = []
        if xu and xu not in ("K",):
            notes.append("T = x + 273.15 K (x in °C)" if xu in CELSIUS else "T in K is x converted from %s" % xu)
        elif not xu:
            notes.append("x has no unit: taken as T in K")
        if v.get("Ea", 0.0) < 0:
            notes.append("Ea < 0: y rises as T falls (an activated resistance, y = A·exp(|Ea|/(kB·T)), has the "
                         "activation energy |Ea|)")
        return [], notes
    return Model("arrhenius", ("A", "Ea"), f, "A·exp(-Ea/(kB·T)), T in K", lambda x, y: {},
                 lambda xu, yu: {"A": yu, "Ea": "eV"}, "an activated (Arrhenius) process: Ea in eV; x in K or °C",
                 must=("Ea",), says=says)


def _arrhenius_guess(np: Any, t: Any, y: Any) -> Dict[str, float]:
    """A and Ea from a straight line through ln|y| against 1/T."""
    ok = np.isfinite(t) & np.isfinite(y) & (t > 0) & (y != 0)
    if ok.sum() < 2:
        return {"A": float(np.mean(y)) if y.size else 1.0, "Ea": 0.0}
    slope, icept = np.polyfit(1.0 / t[ok], np.log(np.abs(y[ok])), 1)
    sign = 1.0 if float(np.median(y[ok])) >= 0 else -1.0
    return {"A": sign * math.exp(min(float(icept), 700.0)), "Ea": -float(slope) * KB_EV}


MODELS: Dict[str, Callable[[], Model]] = {
    "linear": _linear, "quadratic": _quadratic, "lorentzian": _lorentzian, "gaussian": _gaussian,
    "double_lorentzian": _double_lorentzian, "exponential": _exponential, "stretched_exponential": _stretched,
    "biexponential": _biexponential,
    "exp_irf": _exp_irf, "biexp_irf": _biexp_irf, "damped_cosine": _damped_cosine, "resonator": _resonator,
    "transmission_resonator": _transmission_resonator, "tls": _tls, "saturation": _saturation,
    "graphene": _graphene, "hall": _hall, "gl_hc2": _gl_hc2, "whh_hc2": _whh_hc2, "arrhenius": _arrhenius}
ALIASES = {"oscillation": "damped_cosine", "rabi": "damped_cosine", "ramsey": "damped_cosine", "notch": "resonator",
           "circle": "resonator", "hanger": "resonator", "notch_resonator": "resonator",
           "transmission": "transmission_resonator", "inline": "transmission_resonator",
           "inline_resonator": "transmission_resonator", "tls_loss": "tls", "qi_vs_n": "tls",
           "power_saturation": "saturation", "decay": "exponential", "line": "linear", "parabola": "quadratic",
           "graphene_rn": "graphene",
           "ginzburg_landau": "gl_hc2", "whh": "whh_hc2", "gl": "gl_hc2", "activated": "arrhenius"}


def models_help() -> str:
    """One line per built-in model, for the tool's description."""
    return "; ".join("%s: %s" % (name, make().formula) for name, make in MODELS.items())


# expressions: names that are constants in a model (c and h, single letters, are left to be parameters)
KB_EV = 8.617333262e-5   # Boltzmann's constant in eV/K
MODEL_CONSTANTS = dict({k: v for k, v in expr.CONSTANTS.items() if len(k) > 1}, kB_eV=KB_EV)
# a number written into a model that is one of these constants, with its unit (Ngozi's 8.617333262e-5: eV/K)
CONSTANT_NUMBERS = ((KB_EV, "eV/K"), (1.380649e-23, "J/K"), (1.602176634e-19, "C"), (6.62607015e-34, "J*s"),
                    (1.054571817e-34, "J*s"), (4.135667696e-15, "eV*s"), (6.582119569e-16, "eV*s"),
                    (9.2740100783e-24, "J/T"), (5.7883818060e-5, "eV/T"))
CELSIUS = ("°C", "degC", "℃")


def _unit_form(formula: str, x_unit: Optional[str], x_names: Sequence[str] = ("x",)
               ) -> Tuple[str, Dict[str, str], List[str]]:
    """A model's form as its units read it: a number that is a physical constant (8.617333262e-5, kB in eV/K) named
    with its unit, x + 273.15 on x in °C a temperature in K. (form, those names' units, the numbers whose unit can't
    be told: a large or small factor, 8.6e-5 written short, may carry one, so no parameter gets a unit from it). A
    parameter took the x column's unit by reading the constant as a pure number: "Ea = 0.15008 ± 0.00012 °C" (Ngozi,
    W050)."""
    try:
        tree = ast.parse(str(formula or "").strip(), mode="eval")
    except SyntaxError:
        return formula, {}, []
    units: Dict[str, str] = {}
    unsure: List[str] = []
    celsius = str(x_unit or "") in CELSIUS

    def number(node: Any) -> Optional[float]:
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and \
                not isinstance(node.value, bool):
            return float(node.value)
        return None

    class Named(ast.NodeTransformer):
        def visit_Call(self, node: Any) -> Any:   # unit(8.617333262e-5, "eV/K"): a number named with its unit
            if isinstance(node.func, ast.Name) and node.func.id == "unit" and len(node.args) == 2 and \
                    number(node.args[0]) is not None and isinstance(node.args[1], ast.Constant) and \
                    isinstance(node.args[1].value, str):
                name = "_const%d" % len(units)
                units[name] = node.args[1].value
                return ast.copy_location(ast.Name(id=name, ctx=ast.Load()), node)
            self.generic_visit(node)
            return node

        def visit_BinOp(self, node: Any) -> Any:
            if celsius and isinstance(node.op, ast.Add):   # x + 273.15 (or 273): a temperature in K
                for a, b in ((node.left, node.right), (node.right, node.left)):
                    if isinstance(a, ast.Name) and a.id in x_names and 273 <= (number(b) or 0) <= 273.2:
                        units["_T_kelvin"] = "K"
                        return ast.copy_location(ast.Name(id="_T_kelvin", ctx=ast.Load()), node)
            self.generic_visit(node)
            if isinstance(node.op, (ast.Mult, ast.Div)):
                for side in ("left", "right"):
                    v = number(getattr(node, side))
                    if v is None or v == 0:
                        continue
                    known = next((u for c, u in CONSTANT_NUMBERS if abs(v - c) <= 2e-3 * c), None)
                    if known:
                        name = "_const%d" % len(units)
                        units[name] = known
                        setattr(node, side, ast.copy_location(ast.Name(id=name, ctx=ast.Load()), getattr(node, side)))
                    elif abs(math.log10(abs(v))) >= 3 and v != 1000 and v != 1e-3:
                        unsure.append("%.3g" % v)
            return node
    tree = Named().visit(tree)
    return ast.unparse(tree), units, unsure



def _names(text: str) -> List[str]:
    """The names an expression uses, in order (dotted names whole), without the functions it calls."""
    try:
        tree = ast.parse(str(text or "").strip(), mode="eval")
    except SyntaxError as e:
        raise FitError("the model is not a valid expression: %s" % syntax_said(str(text or "").strip(), e))
    called = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    out: List[str] = []

    def visit(node: Any) -> None:
        if isinstance(node, (ast.Attribute, ast.Name)):
            try:
                name = expr._dotted(node)
            except expr.ExprError:
                name = ""
            if name and name not in out and name not in called:
                out.append(name)
            return
        for child in ast.iter_child_nodes(node):
            visit(child)
    visit(tree)
    return out


def syntax_said(text: str, e: SyntaxError) -> str:
    """Where an expression stops making sense, plainly: "unexpected ')' at position 31" (Python's "invalid syntax"
    named neither the character nor where)."""
    at = int(e.offset or 0)
    msg = str(e.msg or "")
    if msg.startswith("invalid syntax") or not msg:
        msg = "unexpected %r" % text[at - 1] if 0 < at <= len(text) else "it ends too early"
    return "%s at position %d" % (msg, at) if 0 < at <= len(text) else msg


def _quoted(text: str) -> List[str]:
    """The columns a model names as col("name"): columns, never parameters (_names leaves them out)."""
    tree = ast.parse(str(text or "").strip(), mode="eval")   # one that isn't an expression: _names said so
    return list(dict.fromkeys(
        n.args[0].value for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and
        n.func.id == "col" and len(n.args) == 1 and isinstance(n.args[0], ast.Constant) and
        isinstance(n.args[0].value, str)))


def expression_model(text: str, columns: Sequence[str] = (), x_name: str = "x") -> Model:
    """The person's model: an expression in x (and the run's columns: instrument.parameter, or col("name") for any
    other) whose other names are its parameters. A bare name is always a parameter, even one that is a column of the
    run too (t, an import's b), and that is said in one line: read as the column, a parameter t was held at the run's
    times and never fitted, without a word (Elena, F002)."""
    np = _np()
    text = str(text or "").strip()
    names = _names(text)
    quoted = _quoted(text)
    funcs = expr.functions(np)
    if x_name != "x" and "x" in names and x_name in names:   # an import's field named b, beside a parameter b
        raise FitError("the model uses x and %s, which is the x column too: write x for the x values and give the "
                       "parameter %s another name" % (x_name, x_name))
    missing = [q for q in quoted if q not in columns and q != x_name]
    if missing:
        raise FitError("the model's %s: %s" % (", ".join('col("%s")' % q for q in missing), "the run has no such "
                       "column" if columns else "col names a run's column, and this fit has none"))
    # columns: dotted names (tc.T_sample) and col("name") only; a bare name is a parameter
    cols = tuple(n for n in dict.fromkeys(names + quoted) if n in columns and n != x_name and
                 ("." in n or n in quoted))
    params = tuple(n for n in names if n not in (x_name, "x") and n not in cols and n not in MODEL_CONSTANTS
                   and n not in funcs)
    both = [n for n in params if n in columns]
    said = ['%s %s fitted as %s, not read as the run\'s column%s (write %s for %s)' % (
        " and ".join(both), "is" if len(both) == 1 else "are", "a parameter" if len(both) == 1 else "parameters",
        "" if len(both) == 1 else "s", ", ".join('col("%s")' % n for n in both),
        "the column" if len(both) == 1 else "the columns")] if both else []
    if "x" not in names and x_name not in names + quoted and not cols:
        raise FitError("the model must use x (the x values), e.g. a*exp(-x/tau) + c")
    if not params:
        raise FitError("the model has no parameter to fit: every name in it is x, a column or a constant")

    def f(x: Any, p: Dict[str, Any], extra: Optional[Dict[str, Any]] = None) -> Any:
        def column(key: str) -> Any:
            if key in ("x", x_name):
                return x
            if key in p:
                return p[key]
            if extra is not None and key in extra:
                return extra[key]
            if key in MODEL_CONSTANTS:
                return np.float64(MODEL_CONSTANTS[key])
            raise KeyError("no column %r" % key)
        return expr.evaluate(text, column, np)
    return Model("expression", params, f, text, lambda x, y: {}, lambda xu, yu: {}, columns=cols, said=tuple(said))

# ------------------------------------------------------------------ fitting


def _as_float(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def fit(model: Model, x: Any, y: Any, sigma: Any = None, start: Optional[Dict[str, Any]] = None,
        fix: Optional[Dict[str, Any]] = None, bounds: Optional[Dict[str, Any]] = None,
        extra: Optional[Dict[str, Any]] = None, x_unit: Optional[str] = "", y_unit: Optional[str] = "",
        deadline: Optional[float] = None, power: bool = False, kind: str = "",
        extra_units: Optional[Dict[str, str]] = None, seeds: Sequence[Dict[str, Any]] = (),
        _alone: bool = False, cross: Any = None, drive: str = "") -> Dict[str, Any]:
    """Fit model to the points (x, y), y complex for a complex model; sigma: each point's one-sigma error (or one
    number for all). start: starting values; fix: values held; bounds: {name: [low, high]}. power: y is a line's
    linear power (a trace in dB, 10^(dB/10)), which is never below zero. kind: the experiment the points are of (rabi,
    ramsey, hahn_echo, t1: analysis_recipes' types), which names what a model's numbers are (an oscillation's turn is a
    π time only in a Rabi). drive: the drive the points were taken at ("mw.frequency = 2.87225 GHz"), which names a
    Rabi's π time. cross: for a resonator on |S21| alone, its complex S21 from the run's phase (_s21_fit).
    extra_units: the units of the run's columns an expression model reads (the x column by its own name too), for
    its parameters' units (units.model_units). seeds: more starts (another row's fit), each tried beside the model's
    own, the best kept. Returns the result (fit_text writes it out):
    values, errors, covariance, chi-squared, residuals and what to look out for. x_unit or y_unit None: its unit can't
    be told (an expression of hand-converted numbers), so nothing gets a unit from it, never the model's own: the hall
    model's "" is ohms, and a y in 10⁴ mV read R_H 1000 times off in Ω/T (Ngozi, W046)."""
    if not _alone and model.name in S21_MODELS:   # with the other methods' Ql, and |S21| alone where the phase fails
        return _s21_fit(model, x, y, sigma, start, fix, bounds, x_unit, y_unit, deadline, seeds, cross)
    np = _np()
    model_said = list(model.said)
    untold = [a for a, u in (("x", x_unit), ("y", y_unit)) if u is None]
    # what the model's units and derived values are worked out with: a stand-in for a unit that can't be told, which
    # takes no default and gives nothing a unit (_told)
    ux, uy = ("¤x" if x_unit is None else x_unit), ("¤y" if y_unit is None else y_unit)
    x_unit, y_unit = x_unit or "", y_unit or ""
    start, fix, bounds = dict(start or {}), dict(fix or {}), dict(bounds or {})
    loose = [k for k in model.knowns if k in start or k in bounds]
    if loose:   # a known value is given, never fitted
        raise FitError("%s %s given, not fitted: give %s with fix" % (
            " and ".join(loose), "is" if len(loose) == 1 else "are", "it" if len(loose) == 1 else "them"))
    knowns: Dict[str, float] = {}
    for k in [k for k in fix if k in model.knowns]:
        v = _as_float(fix.pop(k))
        if v is None:
            raise FitError("%s must be a number (%s, in %s)" % (k, model.knowns[k][1], model.knowns[k][0] or
                                                                 "no unit"))
        knowns[k] = v
    unknown = [k for k in list(start) + list(fix) + list(bounds) if k not in model.params]
    if unknown:
        raise FitError("%s has no parameter %s (its parameters: %s%s)" % (
            "the model" if model.name == "expression" else model.name, ", ".join(sorted(set(unknown))),
            ", ".join(model.params), "; given with fix, never fitted: %s" % ", ".join(model.knowns)
            if model.knowns else ""))
    missing = [k for k in model.needs if k not in fix]
    if missing:   # each with its unit and a typical value: "give fix: {C_g: ..., aspect: ...}" said neither (Mei, F112)
        units = model.units("", "")
        said = ["%s in %s (%s)" % (k, units[k], model.hints[k]) if units.get(k) and k in model.hints
                else "%s, no unit (%s)" % (k, model.hints[k]) if k in model.hints
                else "%s in %s" % (k, units[k]) if units.get(k) else k for k in missing]
        raise FitError("%s needs %s held at known values: give fix: {%s}, with %s" % (
            model.name, " and ".join(missing), ", ".join("%s: ..." % k for k in missing), "; ".join(said)))
    loose = [k for k in model.constants if k in start or k in bounds]
    if loose:
        raise FitError("%s %s known, not fitted: give %s with fix" % (
            " and ".join(loose), "is" if len(loose) == 1 else "are", "it" if len(loose) == 1 else "them"))
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=complex if model.complex else float)
    if x.shape != y.shape:
        raise FitError("x and y have different numbers of points (%d and %d)" % (x.size, y.size))
    sig = None
    if sigma is not None:
        sig = np.broadcast_to(np.asarray(sigma, dtype=float), x.shape).astype(float)
    ok = np.isfinite(x) & np.isfinite(y.real) & np.isfinite(y.imag)
    if extra:
        for v in extra.values():
            ok &= np.isfinite(np.asarray(v, dtype=float))
    if sig is not None:
        bad = ok & ~(np.isfinite(sig) & (sig > 0))
        if bad.any():
            raise FitError("sigma must be a positive number at every point (%d points have none)" % int(bad.sum()))
    order = np.argsort(x[ok], kind="stable")
    # a model that reads other columns (a global fit over a map's rows) is drawn a line per pass along x, never one
    # line through every row sorted by x: a zig-zag band between the 2 K and 19 K rows (Haines, F333)
    passes = _passes(np, x[ok])[order] if extra else None
    x, y = x[ok][order], y[ok][order]
    sig = sig[ok][order] if sig is not None else None
    extra = {k: np.asarray(v, dtype=float)[ok][order] for k, v in (extra or {}).items()}
    n = x.size
    k_all = len(model.params)
    if n == 0:
        raise FitError("no points to fit (none have finite x and y)")
    if x.size > MAX_POINTS:
        raise FitError("%d points is more than a fit takes (%d): narrow the window" % (x.size, MAX_POINTS))
    x0 = float(x[0]) if model.x_ref else 0.0
    xs = x - x0
    held = {k: v for k, v in model.held.items() if k not in start}
    held.update(fix)
    for k, v in held.items():
        if _as_float(v) is None:
            raise FitError("%s must be held at a number, not %r" % (k, v))
    free_names = [k for k in model.params if k not in held]
    if n < len(free_names) + 1:
        raise FitError("%d points can't fit %d parameters" % (n, len(free_names)))
    si = _si(model, ux, uy)
    guess = model.guess(xs, y) if model.guess else {}
    if model.name == "arrhenius":
        guess = _arrhenius_guess(np, xs * si["_T_scale"] + si["_T_offset"], y)
    if model.name == "graphene":   # mobility and puddle density from the curve's tails and peak, given C_g and aspect
        cg, aspect = float(held["C_g"]) * si["_x_si"], float(held["aspect"]) / si["_y_si"]   # per the data's units
        guess["mu"] = aspect / max(cg * guess["_far"] * max(guess["_rfar"], 1e-30), 1e-300)
        guess["n0"] = aspect / max(QE * guess["mu"] * max(guess["_rmax"], 1e-30), 1e-300)
    p0 = []
    no_start = []
    for k in model.params:
        if k in held:
            p0.append(float(held[k]))
        elif k in start:
            v = _as_float(start[k])
            if v is None:
                raise FitError("start: %s must be a number" % k)
            p0.append(v)
        elif k in guess and _as_float(guess[k]) is not None:
            p0.append(float(guess[k]))
        else:
            p0.append(1.0)
            no_start.append(k)
    lower =[float(bounds[k][0]) if k in bounds and bounds[k][0] is not None else model.lower.get(k, -math.inf)
             for k in model.params]
    upper = [float(bounds[k][1]) if k in bounds and bounds[k][1] is not None else model.upper.get(k, math.inf)
             for k in model.params]
    for k, lo, hi in zip(model.params, lower, upper):
        if lo > hi:
            raise FitError("bounds for %s: the low end is above the high end" % k)
    span_x = float(np.ptp(xs)) or 1.0
    span_y = float(np.ptp(np.abs(y))) or 1.0
    sizes = model.sizes(xs, y) if model.sizes else {}
    named_units = _told(model.units(ux, uy)) if model.name != "expression" else {}
    places = [j for j, k in enumerate(model.params) if k in LOCATIONS] if model.name != "expression" else []

    def scale_of(q: Sequence[float]) -> List[float]:
        out_ = []
        for j, (k, v) in enumerate(zip(model.params, q)):
            u = named_units.get(k)
            out_.append(sizes.get(k) or (span_x if j in places else abs(v)) or (
                span_x if u and u == x_unit else span_y if u and u == y_unit else 1.0))
        return out_
    scale = scale_of(p0)
    # the model's other starts (Model.starts), each in place of the guess where neither start nor fix gives a value
    tries = [p0]
    if model.starts is not None and any(k not in held and k not in start for k in model.params):
        try:
            alts = model.starts(xs, y) or []
        except (FitError, ValueError, ArithmeticError, IndexError, np.linalg.LinAlgError):
            alts = []   # the guess alone, as before
        for alt in alts:
            q = [p0[j] if k in held or k in start or _as_float(alt.get(k)) is None else float(alt[k])
                 for j, k in enumerate(model.params)]
            if q != p0:
                tries.append(q)
    own_tries = len(tries)
    for alt in seeds:   # (another row's fit: each_row seeds its rows from its cleanest)
        q = [p0[j] if k in held or k in start or _as_float(alt.get(k)) is None else float(alt[k])
             for j, k in enumerate(model.params)]
        if q not in tries:
            tries.append(q)
    free = [model.params.index(k) for k in free_names]

    def values(p: Any) -> Dict[str, Any]:
        return dict(zip(model.params, p), **si)

    def evaluate(p: Any, at: Any = None, cols: Optional[Dict[str, Any]] = None) -> Any:
        at = xs if at is None else at
        if model.name == "expression":
            return model.f(at, values(p), extra if cols is None else cols)
        return model.f(at, values(p))

    weights = 1.0 / sig if sig is not None else 1.0

    def resid(p: Any) -> Any:
        r = (evaluate(p) - y) * weights
        if model.complex:
            return np.concatenate([np.real(r), np.imag(r)])
        return np.broadcast_to(r, (n,)) if np.ndim(r) == 0 else r

    sol: Optional[Solution] = None
    won = 0
    for t, q0 in enumerate(tries):
        try:
            got = least_squares(resid, q0, free, lower, upper, scale if t == 0 else scale_of(q0), deadline=deadline,
                                places=places)
        except (ArithmeticError, FitError):   # another start may do: the guess's own error is said below if none does
            continue
        # the best of the starts: one that converged with every parameter told apart before one that didn't, then
        # the lower chi-squared
        rank = (not (got.converged and got.rank >= len(free)), got.cost)
        if sol is None or rank < (not (sol.converged and sol.rank >= len(free)), sol.cost):
            sol, won = got, t
    if sol is None:   # every start failed: the guess's own error, as before
        try:
            sol = least_squares(resid, p0, free, lower, upper, scale, deadline=deadline, places=places)
        except ArithmeticError as e:   # a model's own arithmetic past what a float holds: no fit, said as one
            raise FitError("the model can't be worked out near these parameters (%s)" % e)
    if won:
        scale = scale_of(tries[won])
    p = sol.p
    m = 2 * n if model.complex else n
    dof = max(1, m - len(free))
    chi2 = sol.cost
    red = chi2 / dof
    fitted = np.asarray(evaluate(p))
    fitted = np.broadcast_to(fitted, y.shape) if np.ndim(fitted) == 0 else fitted
    res = y - fitted
    # residuals that follow one another are fewer independent points than they look: the errors count them so
    # (_misfit_scale), never as if the model were right (Ql 6679 ± 45 on a line it visibly missed: Priya, F147)
    misfit = _misfit_scale(np, res)
    stat = sol.cov * (1.0 if sig is not None else red)   # the statistics alone, for what the model itself allows
    # weighted: chi² against the sigma given cuts both ways (Elena): significantly above (p below SIGNIFICANT), the
    # model misses or the sigma are too small, and the errors take √(reduced chi²), as far below warns that the sigma
    # are larger than the scatter (a reduced chi² of 2.46 at p = 8e-247 left its errors 1.6 times too small: review)
    p_chi2 = chi2_sf(chi2, dof) if sig is not None else None
    chi_scale = red if p_chi2 is not None and red > 1 and p_chi2 < SIGNIFICANT else 1.0
    cov = stat * misfit[0] ** 2 * chi_scale
    errs = np.full(k_all, np.nan)
    errs[free] = np.sqrt(np.clip(np.diag(cov), 0, None)) if len(free) else []
    # a parameter in a direction the data don't touch (rank short) has no error, never "± 0.000000000": the covariance
    # leaves that direction out, which read as exactly known (tau1 = 44.520549869 ± 0.000000000 ks: Kenji, F175)
    unfixed = {j for i, j in enumerate(free) if sol.seen is not None and i < len(sol.seen) and not sol.seen[i]}
    for j in unfixed:
        errs[j] = np.nan
    plain = np.abs(res) ** 2 if model.complex else res ** 2
    yy = np.abs(y - y.mean()) ** 2 if model.complex else (y - y.mean()) ** 2
    r2 = 1 - float(plain.sum()) / (float(yy.sum()) or 1e-300)
    if model.name != "expression":
        units = _told(model.units(ux, uy))
    else:   # where the expression's form fixes them (x0 and w in x's unit): Priya's 'x0 4.00000e9' had none
        from .units import model_units
        # a parameter held at a number is that number in its form: a*x**n with n held at 2 gives a in %/T² (with n
        # fitted, a has no one unit: Wei, Q209)
        formula = model.formula
        for k, v in held.items():
            if k in model.params and _as_float(v) is not None:
                formula = re.sub(r"(?<![\w.])%s(?![\w(])" % re.escape(k), "(%r)" % float(v), formula)
        xs_unit, ys_unit = None if "x" in untold else x_unit or None, None if "y" in untold else y_unit or None
        x_names = ["x"] + [k for k, u in (extra_units or {}).items() if u == x_unit]
        form, named, unsure = _unit_form(model.formula, xs_unit, x_names)
        known = dict(extra_units or {}, kB_eV="eV/K", **named)
        try:   # each parameter's unit as the whole form fixes it (a held one's too), then the free ones' with the held
            units = model_units(form, model.params, xs_unit, ys_unit, columns=known)   # put in as their numbers
            if formula != model.formula:
                units.update(model_units(_unit_form(formula, xs_unit, x_names)[0],
                                         [k for k in model.params if k not in held], xs_unit, ys_unit, columns=known))
        except Exception:   # the fit stands without its units
            units = {}
        # °C beside K in one unit: a temperature in °C where the form wants one in K (kB·x on °C data), no unit
        units = {k: ("" if any(c in str(u) for c in CELSIUS) and "K" in str(u) else u) for k, u in units.items()}
        if unsure and any(units.values()):   # a unit read through a number that may carry one: none, said
            units = {}
            near_kb = any(0.5 < abs(float(u)) / c < 2 for u in unsure for c in (KB_EV, 1.380649e-23))
            model_said.append("no units: the number %s may carry one%s" % (", ".join(unsure), " (for Boltzmann's "
                              "constant write kB, or kB_eV in eV/K)" if near_kb else ""))
    out: Dict[str, Any] = {
        "model": model.name, "formula": model.formula, "n": int(n), "dof": int(dof), "chi2": float(chi2),
        "chi2_red": float(red), "r2": float(r2), "weighted": sig is not None, "converged": bool(sol.converged),
        "message": sol.message, "iterations": int(sol.iterations), "x_start": x0 if model.x_ref else None,
        "aic": float(m * math.log(max(chi2, 1e-300) / m) + 2 * len(free)),
        "bic": float(m * math.log(max(chi2, 1e-300) / m) + len(free) * math.log(m)),
        "params": [], "derived": [], "free": [model.params[j] for j in free],
        "covariance": cov.tolist(), "warnings": [], "x_unit": x_unit, "y_unit": y_unit,
        "x": x.tolist(), "y": _plain(np, y), "fit": _plain(np, fitted), "residuals": _plain(np, res),
        "sigma": sig.tolist() if sig is not None else None,
        "passes": passes.tolist() if passes is not None and passes.size and int(passes.max()) > 0 else None}
    for j, k in enumerate(model.params):
        at_bound = bool(j in free and (p[j] <= lower[j] or p[j] >= upper[j]) and math.isfinite(
            lower[j] if p[j] <= lower[j] else upper[j]))
        out["params"].append({"name": k, "value": float(p[j]), "error": None if not math.isfinite(errs[j]) else
                              float(errs[j]), "unit": units.get(k, ""), "held": k in held, "at_bound": at_bound,
                              "undetermined": j in unfixed})
    if model.knowns:   # what the person gave, beside the parameters (never fitted)
        out["given"] = [{"name": k, "value": v, "unit": model.knowns[k][0]} for k, v in knowns.items()]
    if p_chi2 is not None:
        norm = np.abs(res) / sig
        out.update(p_chi2=p_chi2, chi2_scaled=chi_scale > 1, norm_rms=float(np.sqrt(np.mean(norm ** 2))),
                   norm_max=float(norm.max()) if norm.size else 0.0)
    if misfit[0] * math.sqrt(chi_scale) > 1:
        out["error_scale"] = round(misfit[0] * math.sqrt(chi_scale), 3)
    _warnings(np, out, sol, model, free, cov, no_start, res, sig, y, misfit)
    _shape(np, out, model, xs)
    if model.derived:
        out["derived"] = [d for d in _derived(np, model, p, free, cov, ux, uy, dict({
            "_x_start": x0, "_y_first": float(np.real(y[0])), "_noise": math.sqrt(float(plain.mean())),
            "_kind": str(kind or ""), "_drive": str(drive or "")}, **knowns))
            if "¤" not in str(d["unit"])]   # one in a unit that can't be told: none
    if model.says:
        warn, notes = model.says(dict(zip(model.params, (float(v) for v in p))), knowns, x_unit)
        out["warnings"] += warn
        if notes:
            out["notes"] = notes
    if model.name in S21_MODELS:
        _impossible(out)
    if model_said:
        out["notes"] = (out.get("notes") or []) + model_said
    if 0 < won < own_tries and model.starts_said:   # which start the fit came from, where it wasn't the model's own
        out["notes"] = (out.get("notes") or []) + ["started from %s as well as from the model's usual start: this fit "
                                                   "is the better of the two" % model.starts_said]
    _significance(np, out, model, xs, y, sig)
    if model.name == "hall":   # after the significance: the density follows the same test
        _hall_density(out, x_unit, y_unit, untold)
    if model.name in ("gl_hc2", "whh_hc2"):
        _field_unit(out, "" if "y" in untold else y_unit)
    out["failed"] = _failed(out, sol, model, xs)
    if model.name == "transmission_resonator" and (out.get("p_flat") or 0.0) <= SIGNIFICANT:
        _half_power(np, out, xs, y)   # (a line found: noise has no width to tell)
    if power and model.name in PEAK_MODELS and fitted.size and float(fitted.min()) < 0:
        # a line's power below zero is no line, as analyze_run says: fit_run kept one without a word ("y0 = (-5.81 ±
        # 0.37)e-4", Priya); within twice its error, the power there is only unresolved from zero
        k = int(np.argmin(fitted))
        lowest, grad = float(fitted[k]), np.zeros(len(free))
        for col, j in enumerate(free):
            h = 1e-6 * max(abs(p[j]), scale[j], 1e-300)
            q = p.copy()
            q[j] += h
            grad[col] = (float(np.asarray(evaluate(q, xs[k:k + 1])).ravel()[0]) - lowest) / h
        # against the fit's statistics alone: whether the model at its best goes below zero, which a misfit's wider
        # errors (_misfit_scale) would hide while it is the misfit that pushes it there
        err = math.sqrt(max(float(grad @ stat @ grad), 0.0)) if len(free) else 0.0
        said = "its power fits below zero (%s at x = %s)" % (fmt(lowest, err, y_unit), fmt(float(x[k]), None, x_unit))
        if lowest < -2 * err:
            out["failed"] = out["failed"] or "%s: a line's power is never negative, so these points in linear " \
                                             "power are not this shape" % said
        else:
            out["warnings"].append("%s, within twice its error: drawn in dB, the fit has no value there" % said)
    return out


def _significance(np: Any, out: Dict[str, Any], model: Model, x: Any, y: Any, sig: Any) -> None:
    """Whether the model found anything noise wouldn't: its chi-squared against a flat line's (the points' own
    level), by an F test; for a feature that could have sat anywhere along x (a peak's center, an oscillation's
    frequency), times the number of places it could have been (look-elsewhere). p_flat: that chance."""
    k, k0 = len(out["free"]), (2 if model.complex else 1)
    m = 2 * out["n"] if model.complex else out["n"]
    if k <= k0 or m <= k:
        return
    w = 1.0 / sig if sig is not None else np.ones(x.size)
    level = (y * w * w).sum() / (w * w).sum()
    flat = float((np.abs(y - level) ** 2 * w * w).sum())
    chi2 = out["chi2"]
    if not flat > 0:
        return
    f = ((flat - chi2) / (k - k0)) / (chi2 / (m - k)) if chi2 > 0 else math.inf
    values = {p["name"]: p["value"] for p in out["params"]}
    span = float(np.ptp(x)) or 1.0
    trials = 1.0
    if model.name in PEAK_MODELS and any(n in out["free"] for n in ("x0", "x1", "x2")):
        widths = [abs(values[n]) for n in ("fwhm", "w1", "w2") if n in values]
        trials = min(float(out["n"]), max([span / max(w, 1e-300) for w in widths] + [1.0]))
    elif model.name == "damped_cosine" and "f" in out["free"]:
        trials = max(1.0, out["n"] / 2.0)
    out["p_flat"] = p = min(1.0, f_sf(f, k - k0, m - k) * trials)
    if p > SIGNIFICANT:
        rest = np.asarray(out["residuals"], dtype=float)
        if model.complex:   # a complex S21's misfit is in its real or its imaginary part, or in its magnitude (a 23 dB
            # resonance whose fit stopped far from it, or missed a clear line, was "the parameters describe noise":
            # Priya, Q097, W021)
            yc = np.asarray(y)
            rc = rest[..., 0] + 1j * rest[..., 1] if rest.ndim == 2 and rest.shape[-1] == 2 else rest.astype(complex)
            why = next((w for w in (systematic_misfit(np, x, np.real(yc), np.real(rc), None, ""),
                                    systematic_misfit(np, x, np.imag(yc), np.imag(rc), None, ""),
                                    systematic_misfit(np, x, np.abs(yc), np.abs(yc) - np.abs(yc - rc), None, ""))
                        if w), "") if yc.shape == rc.shape else ""
        else:
            why = systematic_misfit(np, x, y, rest, sig, out.get("y_unit") or "")
        if why:   # the test took the model's misfit for noise: the points vary, the model doesn't follow them
            out["misfit"] = why
            out["warnings"].insert(0, "this model doesn't describe these points: %s; a flat line's F test (p = %.2g) "
                                      "takes that misfit for noise, so it can't tell whether there is a signal; where "
                                      "the shape is right, give start values (it may have stopped away from its "
                                      "best)" % (why, p))
        else:
            out["warnings"].insert(0, "not significant: a flat line fits these points about as well (p = %.2g, above "
                                      "Kelvin's 1-in-1000 threshold): the parameters describe noise" % p)


def systematic_misfit(np: Any, x: Any, y: Any, res: Any, sig: Any = None, unit: str = "") -> str:
    """Why points a model can't tell from a flat line by the F test are still no flat line, in words ("" when they
    could be one): the one rule for fit_run's significance and the automatic analysis' forced models. A straight line
    beats a flat one by far more than noise would let it (an F test on the points themselves, weighted by sig where
    given), or the points move one way, every step, by far more than the model leaves (four times its rms), or what the
    model leaves is systematic (its residuals run in long stretches, or follow one another: lag-1 correlation above
    0.5). The F test scales by what the model leaves, so a model that misses a clear trend leaves a large "noise" and
    looks insignificant: five points falling 25 % with 1-2 Ω errors, a power law leaving 221 Ω of curvature, were "not
    significant ... the parameters describe noise" (Prof. Haines)."""
    xs, ys, rs = (np.asarray(a, dtype=float).ravel() for a in (x, y, res))
    if xs.size != ys.size or xs.size != rs.size or xs.size < 4 or not (np.all(np.isfinite(ys)) and
                                                                    np.all(np.isfinite(rs))):
        return ""
    order = np.argsort(xs, kind="stable")
    xs, ys, rs = xs[order], ys[order], rs[order]
    n = xs.size
    w = np.ones(n)
    if sig is not None:
        s = np.asarray(sig, dtype=float).ravel()
        if s.size == n and np.all(s > 0):
            w = 1.0 / s[order] ** 2
    said: List[str] = []
    # a straight line against a flat one, on the points alone
    a = np.column_stack([np.ones(n), xs - xs.mean()])
    coef = np.linalg.lstsq(a * np.sqrt(w)[:, None], ys * np.sqrt(w), rcond=None)[0]
    level = float((ys * w).sum() / w.sum())
    flat = float((w * (ys - level) ** 2).sum())
    line = float((w * (ys - a @ coef) ** 2).sum())
    if line > 0 and flat > line:
        p_line = f_sf((flat - line) / (line / (n - 2)), 1, n - 2)
        if p_line <= SIGNIFICANT:
            said.append("a straight line beats a flat one (p = %.2g)" % p_line)
    steps = np.diff(ys)
    rms = math.sqrt(float(np.mean(rs * rs)))
    change = float(ys[-1] - ys[0])
    if (np.all(steps > 0) or np.all(steps < 0)) and rms > 0 and abs(change) > 4 * rms:
        said.append("the points %s monotonically by %s, %.0f times what the model leaves (rms)" % (
            "rise" if change > 0 else "fall", fmt(abs(change), None, unit), abs(change) / rms))
    if n >= 20:   # a feature the model missed (a 20 dB resonance the fit lost), never noise (Priya, W028)
        d = np.diff(ys)
        pp = 1.4826 * float(np.median(np.abs(d - np.median(d)))) / math.sqrt(2)
        if pp > 0 and float(np.std(ys)) > 5 * pp:
            said.append("the points vary %.0f times more than from one point to the next" % (float(np.std(ys)) / pp))
    z = _runs_z(np, rs)
    r1 = float(np.corrcoef(rs[:-1], rs[1:])[0, 1]) if n >= 6 and float(np.std(rs)) > 0 else 0.0
    if (z is not None and z < -2) or r1 > 0.5:
        said.append("what it leaves is systematic (%s)" % ("runs test z = %.1f" % z if z is not None and z < -2 else
                                                            "neighbouring residuals correlate, r = %.2f" % r1))
    return "; ".join(said)


def _shape(np: Any, out: Dict[str, Any], model: Model, x: Any) -> None:
    """What a model's own numbers say about the points: a line only a step or two wide, an oscillation faster than
    they can follow, a feature placed outside them."""
    if x.size < 2:
        return
    values = {p["name"]: p for p in out["params"]}
    step = _step(np, x)
    lo, hi = float(x.min()), float(x.max())
    for name in ("fwhm", "w1", "w2"):
        prm = values.get(name)
        if model.name not in PEAK_MODELS or not prm or prm["held"]:
            continue
        here = local_step(np, x, values[CENTER_OF[name]]["value"], prm["value"]) if CENTER_OF[name] in values \
            else step
        if not here <= abs(prm["value"]) < 2 * here:
            continue   # (narrower than one step: the fit failed, _failed)
        out["warnings"].append("%s is only %.1f steps between points: under-resolved, use a finer step"
                               % (name, abs(prm["value"]) / here))
    for name in ("tau", "T1", "T2", "t1", "t2"):   # a decay time far past the points: none is measured
        prm = values.get(name)
        # an expression's decay length is the parameter only where x is divided by it bare: x/(tau*1e-6) on 5 µs of
        # points with tau = 1.0 (µs) said "no decay is measured" (review)
        bare = model.name != "expression" or re.search(r"/\s*%s\b(?!\s*[*/(])" % re.escape(name), model.formula)
        if prm and bare and not prm["held"] and hi > lo and abs(prm["value"]) > 100 * (hi - lo):
            out["warnings"].append("%s is over 100 times the points' span: no decay is measured, and its value is "
                                   "not determined by them (a 2 µs Rabi's tau read 2.891e+06 Gs, Erik)" % name)
    f = values.get("f")
    if model.name == "damped_cosine" and f and f["value"] > 0:
        if f["value"] * step > 0.25:
            out["warnings"].append("fewer than 4 points per period: the oscillation may be an alias of the step, not "
                                   "the signal")
        if f["value"] * (hi - lo) < 1:
            out["warnings"].append("less than one period lies inside the points")
        rest = np.asarray(out.get("residuals") or [], dtype=float)
        if out.get("r2", 1.0) < 0.8 and rest.ndim == 1 and rest.size == x.size:
            # one cosine through two lines' oscillation (a detuned neighbour's Rabi): the automatic analysis' own
            # check on what it leaves, so a kept fit never heads unwarned beside it (Erik's R² 0.35: F112, W016)
            from .analysis import _second_frequency
            order = np.argsort(x, kind="stable")
            other = _second_frequency(np, np.asarray(x, dtype=float)[order], rest[order], f["value"])
            if other is not None:
                out["warnings"].append("a second frequency stands out of what the fit leaves, %s (%.0f times the "
                                       "spectrum's mean there), so one cosine doesn't tell it (R² %.2f); its period "
                                       "and π time are no pulse to use" % (
                                           fmt(other[0], None, "Hz" if out.get("x_unit") == "s" else
                                               "1/" + (out.get("x_unit") or "x")), other[1], out["r2"]))
    x0 = out["x_start"] or 0.0   # a model counted from the window's first x: said in the run's own x
    for name in LOCATIONS:
        prm = values.get(name)
        if prm and not prm["held"] and not lo <= prm["value"] <= hi:
            # in x's unit, as its parameter's line gives it: "t0 = 1816.562 lies outside the points (-2 to 100)" stood
            # under "t0 = 1.817 ns" (Kenji, F176)
            from .units import range_ends
            from .cards import si
            unit = out.get("x_unit") or ""
            out["warnings"].append("%s = %s lies outside the points (%s to %s)" % (
                (name, si(prm["value"] + x0, unit, 7)) + range_ends(lo + x0, hi + x0, unit)))


def _failed(out: Dict[str, Any], sol: Solution, model: Model, x: Any) -> Optional[str]:
    """Why a fit is no result, or None: it did not converge, the data can't fix its parameters, it fits worse than
    a flat line, or what it is for (a width, a time, a place: the model's `must`) is not determined by the data: a
    line narrower than the step between points where it lies (local_step) follows a single one (a noise spike's "Q
    of 3e5")."""
    if not sol.converged:
        return "it did not converge"
    if sol.rank < len(out["free"]):
        return "the data can't determine all its parameters"
    free = [p for p in out["params"] if p["name"] in out["free"]]
    if any(p["error"] is None and not p.get("impossible") for p in free):
        return "its errors could not be worked out"
    if out["r2"] < 0:
        return "it fits worse than a flat line"
    np = _np()
    span = float(np.ptp(x)) or 1.0
    values = {p["name"]: p["value"] for p in out["params"]}
    for p in free:
        if p["name"] not in model.must:
            continue
        if (p["error"] > span) if p["name"] in LOCATIONS else (p["error"] > abs(p["value"])):
            return "%s is not determined by the data (%s)" % (p["name"], fmt(p["value"], p["error"], p["unit"]))
        if model.name in PEAK_MODELS and p["name"] in CENTER_OF and x.size > 1 and \
                abs(p["value"]) < local_step(np, x, values.get(CENTER_OF[p["name"]], math.nan), p["value"]):
            return "%s is narrower than the step between points: the fit follows a single point, so the width%s is " \
                   "not measured" % (p["name"], " (and Q)" if out.get("x_unit") == "Hz" else "")
    return None


def _told(units: Dict[str, str]) -> Dict[str, str]:
    """A model's parameters' units, worked out with a stand-in (¤) for a unit that can't be told: those in it, none."""
    return {k: ("" if "¤" in str(u) else u) for k, u in units.items()}


def _hall_density(out: Dict[str, Any], x_unit: str, y_unit: str, unknown: Sequence[str] = ()) -> None:
    """A carrier density and type only from an R_H that is significant by the fit's own test against a flat line
    (one threshold: a density never beside "not significant"), with y a resistance and x a field. unknown: the axes
    whose unit can't be told: no density, and how to give y its unit."""
    rh = next(p for p in out["params"] if p["name"] == "R_H")
    p = out.get("p_flat")
    if p is None and rh["error"]:   # R0 held: R_H alone against a flat line, the same F test (its t squared)
        p = f_sf((rh["value"] / rh["error"]) ** 2, 1, max(1, out["dof"]))
    if unknown:
        out["derived"] = [d for d in out["derived"] if not d["name"].startswith(("carrier", "Hall mobility"))]
        out["warnings"].append("no carrier density: the unit of %s can't be told, so R_H is no number in Ω/T (write a "
                               "number's unit in the expression, e.g. vxy / unit(100, \"uA\"), or say y_unit with "
                               "assume_unit: true)" % " and ".join(unknown))
    elif y_unit and _ohms(y_unit) is None:
        out["warnings"].append("y is in %s, not ohms: R_H gives a carrier density only for a resistance (divide by "
                               "the current, or record the measurement chain)" % y_unit)
    elif x_unit and _tesla(x_unit) is None:
        out["warnings"].append("x is in %s, not tesla: R_H gives a carrier density only against the field" % x_unit)
    elif not rh["error"] or p is None or p > SIGNIFICANT:
        out["derived"] = [d for d in out["derived"] if not d["name"].startswith(("carrier", "Hall mobility"))]
        out["warnings"].append("R_H = %s is not significant (p = %.2g): no carrier density or type follows from it"
                               % (fmt(rh["value"], rh["error"], rh["unit"]), p if p is not None else 1.0))
    elif not y_unit:
        out["warnings"].append("y has no unit: the carrier density takes it to be in ohms")


def _si(model: Model, x_unit: str, y_unit: str) -> Dict[str, float]:
    """What turns the data's own units into the ones a model's formula is written in: graphene's gate in V and
    resistance in Ω (a gate in mV, an R in kΩ once read 1000 times off in mobility). FitError for units it can't take;
    none given are taken to be those."""
    if model.name == "arrhenius":   # T in kelvin from x in K, mK, °C or °F
        if "¤" in x_unit:
            raise FitError("arrhenius's x is a temperature, and its unit can't be told here: give x_unit (K or °C, "
                           "with assume_unit: true where its values are in it as they are)")
        if not x_unit:
            return {"_T_scale": 1.0, "_T_offset": 0.0}
        from .units import UnitError, converter
        try:
            scale, offset = converter(x_unit, "K")
        except UnitError:
            raise FitError("arrhenius's x is a temperature (K or °C), not in %s" % x_unit)
        return {"_T_scale": scale, "_T_offset": offset}
    if model.name != "graphene":
        return {}
    for axis, u, what in (("x", x_unit, "the gate voltage, in V"), ("y", y_unit, "the resistance, in Ω")):
        if "¤" in u:   # a unit that can't be told is no V or Ω taken as one: mobility would be off by its factor
            raise FitError("graphene's %s is %s, and its unit can't be told here: give %s_unit (with assume_unit: "
                           "true where its values are in it as they are)" % (axis, what, axis))
    volts, ohms = _in_si(VOLTS, x_unit or "V", "V"), _ohms(y_unit or "Ω")
    if volts is None:
        raise FitError("graphene's x is the gate voltage, in V (or mV): not in %s" % x_unit)
    if ohms is None:
        raise FitError("graphene's y is the resistance, in Ω (or kΩ): not in %s" % y_unit)
    return {"_x_si": volts, "_y_si": ohms}


def _field_unit(out: Dict[str, Any], y_unit: str) -> None:
    """An Hc2 fit's y must be a field for Bc2(0) and the coherence length (in T, or mT, G, Oe: converted)."""
    if y_unit and _tesla(y_unit) is None:
        out["warnings"].append("y is in %s, not a magnetic field: no Bc2(0) in tesla or coherence length follows "
                               "(give Bc2 in T, mT, G or Oe)" % y_unit)


def _plain(np: Any, a: Any) -> Any:
    """An array as JSON can keep it: complex values as [re, im] pairs."""
    a = np.asarray(a)
    if np.iscomplexobj(a):
        return np.stack([a.real, a.imag], axis=-1).tolist()
    return a.tolist()


MISFIT_Z = -4.0   # residuals' runs test below this: they run in long stretches, the model misses part of the shape
# what a warning says of a fit whose errors are scaled for its misfit (_misfit_scale): reports read it
MISFIT_SCALED = "its errors are scaled"


def _lag1(np: Any, part: Any) -> float:
    """Neighbouring residuals' correlation (0 for too few, or none that vary)."""
    if part.size < 6 or not float(np.std(part)) > 0:
        return 0.0
    r = float(np.corrcoef(part[:-1], part[1:])[0, 1])
    return r if math.isfinite(r) else 0.0


def _misfit_scale(np: Any, res: Any) -> Tuple[float, Optional[float], float]:
    """How much a fit's errors grow for residuals that run in stretches (the runs test below MISFIT_Z, the model
    missing part of the shape): sqrt((1 + r)/(1 - r)), r the neighbouring residuals' correlation (the worse of a complex
    fit's real and imaginary parts, at most 0.99), as n points whose errors follow one another count as n(1 - r)/(1 +
    r) independent ones; 1 when they don't run in stretches. (factor, the runs test's z, r). The covariance takes each
    point as independent, which a model that misses the shape makes untrue: a transmission fit that missed its line
    said Ql 6679 ± 45 where the line's own width gave 5410 (Priya, F147)."""
    parts = (res.real, res.imag) if np.iscomplexobj(res) else (np.asarray(res, dtype=float),)
    zs = [z for z in (_runs_z(np, part) for part in parts) if z is not None]
    z = min(zs) if zs else None
    if z is None or z >= MISFIT_Z:
        return 1.0, z, 0.0
    r = min(max(max(_lag1(np, part) for part in parts), 0.0), 0.99)
    factor = math.sqrt((1 + r) / (1 - r))
    return (factor if factor >= 1.05 else 1.0), z, r   # (under 5 %: the errors as they are, nothing to say)


HALF_POWER = "Ql from the half-power width (no model)"


def _half_power(np: Any, out: Dict[str, Any], x: Any, y: Any) -> None:
    """A transmission resonator's Ql told without the model: fr over the width at half the peak of |S21|² (above the
    edges' level) about the fitted centre, smoothed over a fifth of the fitted line. Said beside Ql, and a warning when
    they differ by over 10 % and three times what the noise lets the width be told to: the model then misses the
    line's shape, and Ql (with Qi and Qc) is uncertain by about that much whatever its ± (Priya measured 739 kHz where
    Kelvin's fit said 599 ± 4: F147, Q109). Nothing where the line isn't resolved within the points, or the noise
    doesn't let its width be told to 5 %."""
    v = {p["name"]: p["value"] for p in out["params"]}
    fr, ql = v.get("fr"), v.get("Ql")
    if out.get("failed") or fr is None or not ql or not ql > 0 or x.size < 20:
        return
    p = np.abs(y) ** 2
    step = _step(np, x)
    width = abs(fr / ql)
    if width < 5 * step:   # fewer than 5 points across the line: its width can't be told by them
        return
    edge = max(3, p.size // 10)
    base = _median(np, np.concatenate([p[:edge], p[-edge:]]))
    m = max(1, int(round(0.2 * width / step)))
    s = _smooth(np, p, m)
    k = int(np.argmin(np.abs(x - fr)))   # at the fitted centre: a noise spike's top is no line's
    top = float(s[k]) - base
    if not top > 0:
        return
    half = base + top / 2
    lo = np.flatnonzero(s[:k] <= half)
    hi = np.flatnonzero(s[k:] <= half)
    if not lo.size or not hi.size:   # the line's wings run past the points
        return
    i, j = int(lo[-1]), k + int(hi[0])
    left = x[i] + (half - s[i]) * (x[i + 1] - x[i]) / ((s[i + 1] - s[i]) or 1e-300)
    right = x[j - 1] + (half - s[j - 1]) * (x[j] - x[j - 1]) / ((s[j] - s[j - 1]) or 1e-300)
    fwhm = float(right - left)
    if not fwhm > 0:
        return
    q = abs(fr) / fwhm
    # the points' own scatter about their smoothed curve, across the line (where a noisy trace scatters most), and
    # what it lets the width be told to: each crossing's spread over the slope there (the line's height over its width).
    # Its standard deviation, not a median's: noise in dB is many times its median in power at its spikes, which the
    # smoothing takes in whole (a -60 dBm row's "Ql 21520 from the half-power width" beside a model's 7835)
    near = np.abs(x - fr) <= 1.5 * width
    noise = float(np.std((p - s)[near])) if near.sum() >= 5 else math.inf
    told = math.sqrt(2) * noise / math.sqrt(m) / top * q
    if not told < 0.05 * q:   # the trace too noisy to tell its width to 5 %: no check at all
        return
    # with what the noise lets it be told to: 5 or 6 figures and no ± looked more precise than it is (0.3.64 review)
    out["derived"].append({"name": HALF_POWER, "value": q, "error": max(told, 1e-300), "unit": ""})


def _s21_fit(model: Model, x: Any, y: Any, sigma: Any, start: Optional[Dict[str, Any]],
             fix: Optional[Dict[str, Any]], bounds: Optional[Dict[str, Any]], x_unit: Optional[str],
             y_unit: Optional[str], deadline: Optional[float], seeds: Sequence[Dict[str, Any]] = (),
             cross: Any = None) -> Dict[str, Any]:
    """A resonator's S21 fitted as asked, and, for a complex fit, on |S21| alone too: where the complex fit fails (a
    phase too noisy to follow), the |S21| fit is the result, said; else the methods' Ql side by side where they
    disagree (_spread). Seven of thirteen rows of a power sweep FAILED on their phase while |S21| alone fitted each
    (Priya, F019). cross: for a fit on |S21| alone, the complex S21 the run's phase makes, fitted to compare: a
    magnitude fit alone headed a report with Qi to 4 % where the complex fit gave 20 % less (review)."""
    np = _np()
    out = fit(model, x, y, sigma, start, fix, bounds, x_unit=x_unit, y_unit=y_unit, deadline=deadline, seeds=seeds,
              _alone=True)
    entries: List[Tuple[str, Optional[Dict[str, Any]]]] = [("|S21| alone", out)]
    if not model.complex and cross is not None:
        try:
            other_c: Optional[Dict[str, Any]] = fit(S21_MODELS[model.name.replace("_magnitude", "")][0](), x, cross,
                                                    None, None, fix, None, x_unit=x_unit, y_unit=y_unit,
                                                    deadline=deadline, _alone=True)
        except (FitError, KeyError):
            other_c = None
        if other_c is not None and not other_c.get("failed") and (other_c.get("p_flat") or 0.0) <= SIGNIFICANT:
            entries.append(("complex (the run's phase)", other_c))
    if model.complex:
        mag = S21_MODELS[model.name][1]()

        def own(d: Optional[Dict[str, Any]]) -> Dict[str, Any]:
            return {k: v for k, v in (d or {}).items() if k in mag.params or k in mag.knowns}
        try:
            other: Optional[Dict[str, Any]] = fit(mag, x, np.abs(np.asarray(y)), sigma, own(start), own(fix),
                                                  own(bounds), x_unit=x_unit, y_unit=y_unit, deadline=deadline,
                                                  seeds=[own(d) for d in seeds], _alone=True)
        except FitError:
            other = None
        floor = _with_floor(np, x, np.abs(np.asarray(y)), x_unit) if other is not None and _too_noisy(np, other) \
            else None
        # a phase it follows leaves √2 times |S21|'s residuals at most (noise in both parts); far more, on a phase
        # that jumps from point to point: it can't follow it. A clean phase that disagrees with |S21| on the line's
        # width keeps the complex fit, the methods side by side (_spread)
        ratio = math.sqrt(out["chi2"] / max(other["chi2"], 1e-300)) if other is not None else 0.0
        noisy = _phase_noise(np, np.asarray(y, dtype=complex)) > NOISY_PHASE
        why = out.get("failed") or ((out.get("p_flat") or 0.0) > SIGNIFICANT and "it found no line") or (
            noisy and ratio > 2.5 and "it leaves %.2g times the residuals of |S21| alone" % ratio)
        if why and other is not None and not other.get("failed") and (other.get("p_flat") or 0.0) <= SIGNIFICANT:
            other["notes"] = (other.get("notes") or []) + ["fitted on |S21| alone: the complex fit failed (%s)%s" % (
                why, ", its phase too noisy to follow" if noisy else "")]
            other["fallback"] = why
            out, entries = other, [("|S21| alone", other), ("|S21|² with its noise floor", floor)]
        else:
            entries = [("complex", out), ("|S21| alone", other)]
    elif _too_noisy(np, out):
        entries.append(("|S21|² with its noise floor", _with_floor(np, x, np.asarray(y, dtype=float), x_unit)))
    _spread(out, entries, alone=not model.complex)
    return out


NOISY_PHASE = 0.25   # rad: a phase scattering more than this from point to point is one a complex fit can't follow


def _phase_noise(np: Any, z: Any) -> float:
    """How far a trace's phase scatters from point to point, in rad: from its wrapped second differences (which a
    line and a cable delay leave near zero), robustly (the median's), as one point's own scatter."""
    ph = np.angle(z[np.isfinite(z) & (np.abs(z) > 0)])
    if ph.size < 8:
        return 0.0
    d2 = np.angle(np.exp(1j * np.diff(ph, 2)))
    return 1.4826 * float(np.median(np.abs(d2 - np.median(d2)))) / math.sqrt(6)


def _with_floor(np: Any, x: Any, mag: Any, x_unit: Optional[str]) -> Optional[Dict[str, Any]]:
    """Ql from |S21|² as a Lorentzian on a level of its own (the noise's power, which noise in both parts adds to
    |S21|² on average): unbiased where |S21| alone's wings are lifted by the noise. As a result's Ql, or None."""
    try:
        r = fit(MODELS["lorentzian"](), x, mag ** 2, x_unit=x_unit or "", y_unit="")
    except FitError:
        return None
    v = values_of(r)
    if r.get("failed") or not v["fwhm"]["error"] or not v["fwhm"]["value"] > 0 or not v["A"]["value"] > 0:
        return None
    q = v["x0"]["value"] / v["fwhm"]["value"]
    return {"params": [{"name": "Ql", "value": q, "error": q * v["fwhm"]["error"] / v["fwhm"]["value"]}]}


def values_of(result: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """A fit's parameters by name."""
    return {p["name"]: p for p in result["params"]}


NOISY_DB = 3.0   # |S21| points scattering more than this about a fit (rms, in dB): noise biases |S21| alone


def _too_noisy(np: Any, r: Dict[str, Any]) -> bool:
    """A fit of |S21| alone whose points scatter over NOISY_DB rms about it gives no Qi, Qc or insertion loss: noise
    lifts |S21| (|signal + noise| averages above |signal|; by exp(σ²/2) for noise in dB), so the peak's height, which
    they come from, reads high while their ± looks fine (4.8 dB rms: Qi 2.43e4 ± 14 % beside the complex fit's 1.32e4,
    Priya, W032). Ql, from the line's width, stands."""
    y, f = np.abs(np.asarray(r["y"], dtype=float)), np.abs(np.asarray(r["fit"], dtype=float))
    ok = (y > 0) & (f > 0)
    if r.get("failed") or ok.sum() < 10:
        return False
    db = float(np.sqrt(np.mean((20 * np.log10(y[ok] / f[ok])) ** 2)))
    if db <= NOISY_DB:
        return False
    if any(d["name"].startswith(RESONATOR_QS) for d in r["derived"]):
        _drop_qs(r)
        r["warnings"].insert(0, "no Qi, Qc or insertion loss: the points scatter %.1f dB rms about the fit, and noise "
                                "this large lifts |S21| (by about %d %% for noise in dB), so the peak's height reads "
                                "high: fit with the phase, or average more" % (
                                    db, round(100 * (math.exp((db * math.log(10) / 20) ** 2 / 2) - 1))))
    return True


def _spread(out: Dict[str, Any], entries: Sequence[Tuple[str, Optional[Dict[str, Any]]]], alone: bool = False
            ) -> None:
    """Where a resonator's methods (the complex fit, |S21| alone, the half-power width) give Ql further apart than
    their statistical ± allow (before a misfit's scaling, which hid a 20 % spread on the cleanest rows), each beside
    the other in one line, and Ql's ± with what follows from it widened to cover that spread, the real uncertainty:
    Qi quoted to 1 % moved 20 % with the method (Priya, W029, F020). fr, the line's phase and delay keep theirs: the
    methods' Ql says nothing of them. alone: |S21| alone was asked, so with no other method to compare it says so."""
    if out.get("failed"):
        return
    rows = []   # (method, Ql, its ±, its statistical ±)
    for label, r in entries:
        q = next((p for p in (r or {}).get("params") or [] if p["name"] == "Ql"), None)
        if r is not None and not r.get("failed") and q and q["error"]:
            rows.append((label, q["value"], q["error"], q["error"] / (r.get("error_scale") or 1.0)))
    half = next((d for d in out["derived"] if d["name"] == HALF_POWER and d.get("error")), None)
    if half:
        rows.append(("half-power", half["value"], half["error"], half["error"]))
    ql = next((p for p in out["params"] if p["name"] == "Ql"), None)
    if not ql or not ql.get("error"):
        return
    if len(rows) < 2:
        if alone and any(d["name"].startswith(RESONATOR_QS) for d in out["derived"]):
            out["warnings"].append("one method only (|S21| alone, no half-power width to compare): its ± leaves out "
                                   "how much the method moves Ql, Qi and Qc; fit with the phase to compare")
        return
    lo, hi = min(rows, key=lambda r: r[1]), max(rows, key=lambda r: r[1])
    if hi[1] - lo[1] <= max(2 * math.hypot(lo[3], hi[3]), 0.02 * (hi[1] + lo[1]) / 2):   # (within 2 %: agreed)
        return
    own = ql["error"]
    k = math.hypot(own, (hi[1] - lo[1]) / 2) / own
    ql["error"] = own * k
    for d in out["derived"]:   # what follows from Ql
        if d.get("error") and d["name"].startswith(RESONATOR_QS + ("linewidth",)):
            d["error"] *= k
    j = out["free"].index("Ql") if "Ql" in out["free"] else None
    if j is not None:   # Ql's row and column of the covariance
        out["covariance"] = [[c * (k if a == j else 1.0) * (k if b == j else 1.0) for b, c in enumerate(row)]
                             for a, row in enumerate(out["covariance"])]
    out["methods"] = [{"method": label, "Ql": v, "error": e} for label, v, e, _ in rows]
    out["warnings"].insert(0, "Ql by method: %s; they disagree beyond their ±, so that spread is the real uncertainty: "
                              "the ± of Ql and of what follows from it are widened %.2g times to cover it" % (
                                  "; ".join("%s %s" % (label, fmt(v, e, "")) for label, v, e, _ in rows), k))


RESONATOR_QS = ("Qi", "Qc", "insertion loss", PHOTONS)   # what follows from Ql and the coupling: all or none


def _drop_qs(out: Dict[str, Any]) -> None:
    """A resonator fit's Qi, Qc, insertion loss and photon number taken out, with the note on how the photon number
    is worked out (it stood under a fit that no longer gave one: review), and the notch's |Qc| parameter kept only as
    the fit's number, without a ±: "Qc = 2998.8 ± 1.2" stood beside a warning that there is no Qc (review)."""
    out["derived"] = [d for d in out["derived"] if not d["name"].startswith(RESONATOR_QS)]
    if out.get("notes"):
        out["notes"] = [n for n in out["notes"] if n != PHOTON_ASSUMES]
    for p in out["params"]:
        if p["name"] == "Qc" and not p["held"]:
            p["error"], p["impossible"] = None, True


def _impossible(out: Dict[str, Any]) -> None:
    """A resonator's Qi, Qc and insertion loss only where a passive resonator can have them (1/Ql = 1/Qi + 1/Qc, so
    both at least Ql; no gain): else none of them, the photon number with them, and one line saying why. Kelvin
    printed "Qc = 376.8 ± 4.4" beside Ql = 7114 and an insertion loss of -25.5 dB, 25 dB of gain (Priya, W027)."""
    ql = next((p["value"] for p in out["params"] if p["name"] == "Ql"), None)
    if ql is None:
        return
    said = []
    for d in out["derived"]:
        v, name = d["value"], d["name"]
        if name.startswith(("Qi", "Qc")) and not (math.isfinite(v) and v >= ql):
            said.append("%s %s" % (name.split(" ")[0] if name.startswith("Qi") else "Qc" if "both" in name else
                                   "|Qc|/cos phi", "would be infinite or negative" if not math.isfinite(v) or v <= 0
                                   else "= %.4g below Ql = %.4g" % (v, ql)))
        elif name.startswith("insertion loss") and not (math.isfinite(v) and v >= 0):
            said.append("an insertion loss of %.3g dB, a gain" % v if math.isfinite(v) else "no finite insertion loss")
    qc = next((p for p in out["params"] if p["name"] == "Qc" and not p["held"]), None)   # the notch's |Qc|
    if qc is not None and not said and not abs(qc["value"]) >= ql:
        said.append("|Qc| = %.4g below Ql = %.4g" % (abs(qc["value"]), ql))
    if not said:
        return
    _drop_qs(out)
    given = next((g for g in out.get("given") or [] if g["name"] == "line_dB"), None)
    out["warnings"].insert(0, "no Qi, Qc or insertion loss: a passive resonator can't give these (%s)%s" % (
        "; ".join(said), ": check line_dB (%.3g dB), the line's own |S21|" % given["value"] if given else ""))


def _warnings(np: Any, out: Dict[str, Any], sol: Solution, model: Model, free: List[int], cov: Any,
              no_start: List[str], res: Any, sig: Any, y: Any,
              misfit: Tuple[float, Optional[float], float] = (1.0, None, 0.0)) -> None:
    w = out["warnings"]
    if not sol.converged:
        w.append("the fit %s: its numbers are where it stopped, not a minimum" % (sol.message or "did not converge"))
    if sol.rank < len(free):
        w.append("the data can't tell some parameters apart (the fit's Jacobian has rank %d for %d free parameters): "
                 "hold one fixed or measure a wider range" % (sol.rank, len(free)))
    if no_start:
        w.append("%s started from 1 (no starting value given): give start values of the right size"
                 % ", ".join(no_start))
    for prm in out["params"]:
        if prm["at_bound"]:
            w.append("%s ended at its bound (%g): the best value may lie beyond it" % (prm["name"], prm["value"]))
    d = np.sqrt(np.clip(np.diag(cov), 1e-300, None)) if cov.size else np.zeros(0)
    names = [model.params[j] for j in free]
    for a in range(len(free)):
        for b in range(a + 1, len(free)):
            rho = cov[a, b] / (d[a] * d[b]) if d[a] and d[b] else 0.0
            if abs(rho) > 0.98:
                w.append("%s and %s are %d%% correlated: the data hardly separate them" % (
                    names[a], names[b], round(100 * abs(rho))))
    if out["weighted"]:
        red, p = out["chi2_red"], out.get("p_chi2", 0.5)
        if out.get("chi2_scaled"):   # (Kenji's sigma half as large; Elena's misfit at reduced chi² 2.57e3)
            w.append("reduced chi-squared %.3g (p = %.2g): the residuals are larger than the sigma given, or the model "
                     "misses something, so the errors above are scaled by √(reduced chi-squared) = %.2g" % (
                         red, p, math.sqrt(red)))
        elif red > 3:
            w.append("reduced chi-squared %.3g (p = %.2g): the residuals are somewhat larger than the sigma given" % (
                red, p))
        elif 1 - p < SIGNIFICANT or red < 0.2:
            w.append("reduced chi-squared %.3g (p = %.4g): the sigma given are larger than the scatter, so the errors "
                     "above are too large" % (red, p))
        s = np.asarray(sig, dtype=float).ravel() if sig is not None else np.zeros(0)
        jitter = float(np.median(np.abs(np.diff(np.log(s))))) if s.size > 10 and np.all(s > 0) else 0.0
        if jitter > 0.3:   # a sigma that follows the values is a relative error, no repeats' scatter: one sigma in dB,
            with np.errstate(all="ignore"):   # which fit_run makes the power's at each point, was told it scattered
                relative = float(np.median(np.abs(np.diff(np.log(s / np.abs(np.asarray(y).ravel()))))))
            if relative <= 0.3:
                jitter = 0.0
        if jitter > 0.3:   # a standard deviation of 3 repeats: neighbours' differ by a factor of about 1.8
            w.append("the sigma given scatter from point to point (neighbours' differ by a factor of %.2g, at the "
                     "median), as the standard deviation of a few repeats does: the points whose sigma came out "
                     "smallest weigh most, and the reduced chi-squared runs high; one sigma for all, or sigma "
                     "smoothed along x, weighs the points fairly" % math.exp(jitter))
    # a complex fit's residuals tested in their real and imaginary parts, the worse counting (skipped, a transmission
    # fit of the simulated VNA's S21 at R² 0.98 with Ql 30% off said nothing: 0.3.62's review)
    factor, z, r = misfit
    if z is not None:
        out["runs_z"] = round(z, 2)
        if z < MISFIT_Z:
            # the covariance's errors hold for residuals independent from point to point: correlated ones understate
            # them by about √((1 + r)/(1 - r)) (Priya's Ql = 6600 ± 49 beside a runs test of -30, the half-power Q
            # 5660: F136), so they are scaled by it (_misfit_scale) and the warning says by how much
            n = res.size
            w.append("the residuals run in long stretches above and below zero (runs test z = %.1f): the model "
                     "misses part of the shape%s" % (z, "; %s by %.2g for it (neighbouring residuals correlate, r = "
                                                        "%.2f, so the %d points count as about %d independent ones)" % (
                                                            MISFIT_SCALED, factor, r, n,
                                                            max(1, round(n / factor ** 2)))
                                                     if factor > 1 else ""))


def _runs_z(np: Any, res: Any) -> Optional[float]:
    """The Wald-Wolfowitz runs test on residuals' signs about their median: z, far below 0 where they run in long
    stretches (None for too few points either side)."""
    signs = res > np.median(res)
    n1, n2 = int(signs.sum()), int((~signs).sum())
    if n1 <= 5 or n2 <= 5:
        return None
    runs = 1 + int(np.count_nonzero(signs[1:] != signs[:-1]))
    mu = 2.0 * n1 * n2 / (n1 + n2) + 1
    var = (mu - 1) * (mu - 2) / (n1 + n2 - 1)
    return (runs - mu) / math.sqrt(var) if var > 0 else 0.0


def _derived(np: Any, model: Model, p: Any, free: List[int], cov: Any, xu: str, yu: str,
             points: Optional[Dict[str, float]] = None) -> List[Dict[str, Any]]:
    """The model's derived quantities, their errors propagated through the covariance (a numerical gradient).
    points: what of the points one needs besides the parameters: where x is counted from, for one said in the run's
    own x (_x_start), the level at the first x (_y_first) and the residuals' rms (_noise), for a Rabi's start."""
    def at(q: Any) -> List[Tuple[str, float, str]]:
        try:
            return model.derived(dict(zip(model.params, q), **(points or {"_x_start": 0.0})), xu, yu) \
                if model.derived else []
        except (ZeroDivisionError, ValueError, OverflowError):
            return []
    base = at(p)
    out = []
    for i, (name, value, unit) in enumerate(base):
        grad = np.zeros(len(free))
        for col, j in enumerate(free):
            h = 1e-6 * max(abs(p[j]), 1e-30)
            q = p.copy()
            q[j] += h
            moved = at(q)
            grad[col] = (moved[i][1] - value) / h if i < len(moved) else 0.0
        var = float(grad @ cov @ grad) if len(free) else 0.0
        err = math.sqrt(var) if math.isfinite(var) and var > 0 and unit not in ("electrons", "holes") else None
        out.append({"name": name, "value": float(value), "error": err, "unit": unit})
    return out


def drawn_grid(lo: float, hi: float, x_data: Any, at: Optional[Callable[[Any], Any]] = None,
               points: int = CURVE_POINTS) -> Any:
    """Where a fitted model is drawn: evenly over [lo, hi], at each of the data's own x in it, and finely around the
    model's furthest excursion (at: the model at an array of x). A line narrower than the even grid's step was stepped
    over: Aisha's 750 kHz resonance on a 1 GHz span peaked at -33 dB on its plot for a fit of -15 dB (F035). Every
    fit Kelvin draws (fit_run's, a kept one, the analysis's) is drawn on it. The data's own x up to GRID_DATA of them;
    beyond, each stretch's lowest and highest of the model: a 100,000-point series' fit was as long as its data, 3 MB
    of JSON in run.h5's analysis, the portal and reports (0.3.63's review)."""
    np = _np()
    x = np.asarray(x_data, dtype=float).ravel()
    every = np.unique(x[np.isfinite(x) & (x >= lo) & (x <= hi)])
    x = every[_extremes(np, every, at)] if every.size > GRID_DATA else every
    grid = np.union1d(np.linspace(lo, hi, max(2, int(points))), x)
    if at is None or grid.size < 5:
        return grid
    try:
        with np.errstate(all="ignore"):
            y = np.broadcast_to(np.asarray(at(grid), dtype=float), grid.shape)
        ok = np.isfinite(y)
        if ok.sum() < 5:
            return grid
        k = int(np.argmax(np.where(ok, np.abs(y - np.median(y[ok])), -1.0)))
        a, b = grid[max(0, k - 2)], grid[min(grid.size - 1, k + 2)]
        if every.size > 4:   # within the data's own neighbours there too, where the grid kept few of them
            j = int(np.searchsorted(every, grid[k]))
            a, b = max(a, every[max(0, j - 2)]), min(b, every[min(every.size - 1, j + 2)])
        return np.union1d(grid, np.linspace(a, b, 41)) if b > a else grid
    except (TypeError, ValueError):   # a complex model, or one whose shape isn't one value per x: the grid as it is
        return grid


def _extremes(np: Any, x: Any, at: Optional[Callable[[Any], Any]]) -> Any:
    """Which of more than GRID_DATA sorted x to draw a model at, GRID_DATA at most: the ends, and in each stretch where
    the model is lowest and highest (cards.thin's rule: a narrow line is never stepped over); evenly where the model
    can't be had."""
    n = x.size
    y = None
    if at is not None:
        try:
            with np.errstate(all="ignore"):
                y = np.broadcast_to(np.asarray(at(x), dtype=float), x.shape)
        except (TypeError, ValueError):
            y = None
    if y is None or not np.isfinite(y).any():
        return np.unique(np.linspace(0, n - 1, GRID_DATA).astype(int))
    keep = [0, n - 1]
    edges = np.linspace(0, n, (GRID_DATA - 2) // 2 + 1).astype(int)
    for a, b in zip(edges[:-1], edges[1:]):
        part = y[a:b]
        if b > a and np.isfinite(part).any():
            keep += [a + int(np.nanargmin(part)), a + int(np.nanargmax(part))]
    return np.unique(keep)


def _passes(np: Any, x: Any) -> Any:
    """Each point's pass along x, in the order measured (0, 1, ...): a new one where x steps back against the sweep's
    way by more than three of its steps (a map's next row), where plotting breaks a line too (plotting._segments)."""
    d = np.diff(np.asarray(x, dtype=float))
    moving = d[np.isfinite(d) & (d != 0)]
    if not moving.size:
        return np.zeros(np.size(x), dtype=int)
    typical, way = float(np.median(np.abs(moving))), float(np.sign(np.median(moving)))
    with np.errstate(invalid="ignore"):
        back = (np.sign(d) == -way) & (np.abs(d) > 3 * typical)
    return np.r_[0, np.cumsum(back)].astype(int)


def by_pass(x: Any, fy: Any, passes: Any) -> Tuple[List[float], List[Any]]:
    """A fit at its points (sorted by x) as one line per pass (fit's passes), a gap (NaN) between them: a model that
    reads other columns has no one curve over x (a global fit over T rows, Haines F333). As they are without passes."""
    np = _np()
    if not passes or len(passes) != len(x):
        return list(x), list(fy)
    p = np.asarray(passes, dtype=int)
    xs, ys = np.asarray(x, dtype=float), np.asarray(fy, dtype=float)
    out_x: List[float] = []
    out_y: List[Any] = []
    for k in dict.fromkeys(p.tolist()):   # in the order the passes were measured
        if out_x:
            out_x.append(float("nan"))
            out_y.append(float("nan"))
        out_x += xs[p == k].tolist()
        out_y += ys[p == k].tolist()
    return out_x, out_y


def curve(model: Model, result: Dict[str, Any], points: int = CURVE_POINTS) -> Tuple[List[float], List[Any]]:
    """The fitted model drawn smoothly over the data's x range, at its own x and around its peak (drawn_grid; only at
    the data's own x for a model that reads other columns of the run too, a line per pass: by_pass)."""
    np = _np()
    x = np.asarray(result["x"], dtype=float)
    if model.columns or x.size < 2:
        if model.columns and not model.complex:
            return by_pass(result["x"], result["fit"], result.get("passes"))
        return list(result["x"]), list(result["fit"])
    p = {q["name"]: q["value"] for q in result["params"]}
    p.update(_si(model, result.get("x_unit") or "", result.get("y_unit") or ""))
    x0 = result.get("x_start") or 0.0

    def at(g: Any) -> Any:
        return model.f(g - x0, p, None) if model.name == "expression" else model.f(g - x0, p)
    grid = drawn_grid(float(np.nanmin(x)), float(np.nanmax(x)), x, None if model.complex else at, points)
    with np.errstate(all="ignore"):
        y = at(grid)
    y = np.broadcast_to(np.asarray(y), grid.shape)
    return grid.tolist(), _plain(np, y)

# ------------------------------------------------------------------ in words


def fmt(value: Optional[float], err: Optional[float], unit: str, fixed: bool = False) -> str:
    """A fitted value with its error in its unit; fixed: in that unit as it is (a unit asked), never another prefix."""
    from .analysis import _fmt_pm
    if value is None:
        return "-"
    if unit in ("cm⁻²", "cm²/(V·s)", "m⁻²", "m²/(V·s)"):   # densities and mobilities read as powers of ten
        if err is None or not math.isfinite(err):
            return "%.4g %s" % (value, unit)
        exp = int(math.floor(math.log10(abs(value)))) if value else 0
        if -3 <= exp <= 3:
            digits = max(0, min(6, 1 - int(math.floor(math.log10(err))))) if err > 0 else 3
            return "%.*f ± %.*f %s" % (digits, value, digits, err, unit)
        m, me = value / 10 ** exp, err / 10 ** exp
        digits = max(0, min(9, 1 - int(math.floor(math.log10(me))))) if me > 0 else 3
        return "(%.*f ± %.*f)e%d %s" % (digits, m, digits, me, exp, unit)
    if unit in ("electrons", "holes"):
        return unit
    if unit in ("", "rad") and value is not None and err is None:
        return "%.6g%s" % (value, " " + unit if unit else "")
    return _fmt_pm(value, err, unit, fixed)


def fit_text(result: Dict[str, Any], what: str = "", asked: Sequence[str] = ()) -> List[str]:
    """A fit in lines: its parameters with errors, what follows from them, how good it is, what to watch. A failed
    fit says so first: its numbers are no result. asked: units a person asked for (fit_run's x_unit, y_unit with a
    prefix: µW), a value in one shown in it: 'P_sat = 1.0001 mW' beside 'b ... counts/s/µW' read as two units (F283)."""
    kept = {a for a in asked if a}

    def said(value: Optional[float], err: Optional[float], unit: str) -> str:
        return fmt(value, err, unit, unit in kept)
    lines =["FAILED: %s; the numbers below are not a result" % result["failed"]] if result.get("failed") else []
    if result["weighted"]:   # chi² against the sigma given: how good the fit is
        how = "chi² %.4g for %d degrees of freedom (reduced %.3g%s), weighted by the sigma given%s" % (
            result["chi2"], result["dof"], result["chi2_red"],
            ", p = %.2g" % result["p_chi2"] if result.get("p_chi2") is not None else "",
            "; normalised residuals rms %.3g, largest %.3g" % (result["norm_rms"], result["norm_max"])
            if result.get("norm_rms") is not None else "")
    else:   # without sigma, chi² is in the data's units squared and judges nothing (a kΩ column's "reduced 2.9e-07")
        how = "residuals %s rms, unweighted (errors from the scatter, which sets the reduced chi² to 1: give sigma " \
              "to test the fit)" % fmt(math.sqrt(result["chi2"] / max(1, result["n"])), None, result.get("y_unit") or "")
    lines.append("%s%s fit (%s) to %d points: %s; R² %.5f" % (
        what + ": " if what else "", result["model"], result["formula"], result["n"], how, result["r2"]))
    if result.get("x_start"):
        lines.append("x is counted from x_start = %.6g (the window's first x)" % result["x_start"])
    for p in result["params"]:
        lines.append("  %s = %s%s" % (p["name"], said(p["value"], p["error"], p["unit"]),
                                      " (held)" if p["held"] else " (at its bound)" if p["at_bound"] else
                                      " (undetermined: the data don't fix it)" if p.get("undetermined") else
                                      " (not a result: see the warning)" if p.get("impossible") else ""))
    for g in result.get("given") or []:
        lines.append("  %s = %s (given)" % (g["name"], fmt(g["value"], None, g["unit"])))
    for d in result["derived"]:
        lines.append("  %s = %s" % (d["name"], said(d["value"], d["error"], d["unit"])))
    for w in result["warnings"]:
        lines.append("warning: " + w)
    for n in result.get("notes") or []:
        lines.append("note: " + n)
    return lines

# ------------------------------------------------------------------ kept with the run (run.h5: /fits/<name>)


def _attr(v: Any) -> Any:
    if isinstance(v, bool):   # as 0 or 1: HDF5 keeps a bool as an enum, which some readers can't convert
        return int(v)
    if isinstance(v, (str, int, float)):
        return v
    return json.dumps(v, ensure_ascii=False)


def fit_name(name: Any) -> str:
    """A fit's name as run.h5 keeps it: letters, digits, spaces and ._-=@ (anything else becomes _), 80 at most. A
    dot alone is no name: HDF5 reads it as the group the fits are in."""
    text = "".join(c if c.isalnum() or c in "._-=@ " else "_" for c in str(name or "").strip())[:80]
    return "" if text == "." else text


def store(folder: Path, name: str, result: Dict[str, Any], spec: Dict[str, Any], by: str = "agent",
          account: Optional[str] = None, ai: Optional[Dict[str, Any]] = None) -> str:
    """Keep a fit in the run's derived.h5 as /fits/<name> (replacing one of that name; run.h5, sealed when the run was
    kept, never changes): the model and how it was asked for as attributes, the values, errors and covariance, and the points with the model and residuals at each. Who
    kept it (by: the agent or a person; account: the person signed in, when people sign in) and when (stored) go with
    it, for the run's reports; so does why it failed (failed), for a failed fit kept on purpose."""
    np = _np()
    from .rundata import changing_derived, derived_head
    name = fit_name(name) or result["model"]
    data = {k: np.asarray(result[k], dtype=float) for k in ("x", "y", "fit", "residuals") if result.get(k) is not None}
    if result.get("passes"):   # a global fit's pass of each point: drawn a line per pass again (kept_curve)
        data["passes"] = np.asarray(result["passes"], dtype=int)
    if result.get("sigma") is not None:
        data["sigma"] = np.asarray(result["sigma"], dtype=float)
    attrs = {"model": result["model"], "formula": result["formula"], "n": result["n"], "dof": result["dof"],
             "chi2": result["chi2"], "chi2_red": result["chi2_red"], "r2": result["r2"], "aic": result["aic"],
             "bic": result["bic"], "weighted": result["weighted"], "converged": result["converged"],
             "message": result["message"] or "", "params": [p["name"] for p in result["params"]],
             "values": [p["value"] for p in result["params"]],
             "errors": [p["error"] for p in result["params"]], "units": [p["unit"] for p in result["params"]],
             "held": [p["name"] for p in result["params"] if p["held"]], "free": result["free"],
             "derived": result["derived"], "warnings": result["warnings"], "x_start": result.get("x_start"),
             "failed": result.get("failed"), "p_flat": result.get("p_flat"),
             "given": result.get("given") or None, "notes": result.get("notes") or None,
             "x_unit": result.get("x_unit", ""), "y_unit": result.get("y_unit", ""),
             "spec": {k: v for k, v in spec.items() if v not in (None, "", [], {})},
             "stored": datetime.now().isoformat(timespec="seconds"), "by": by or "agent", "account": account or None,
             "ai": ai or None, "versions": _versions()}
    last: Optional[Exception] = None
    for _ in range(20):   # another reader may hold the file for a moment
        try:
            with _STORE, changing_derived(Path(folder)) as f:   # never left cut short (audit 0.3.52, D12)
                derived_head(f, Path(folder))
                fits = f.require_group("fits")
                if name in fits:
                    del fits[name]
                g = fits.create_group(name)
                for k, v in attrs.items():
                    if v is not None:
                        g.attrs[k] = _attr(v)
                for k, v in data.items():
                    g.create_dataset(k, data=v)
                g.create_dataset("covariance", data=np.asarray(result["covariance"], dtype=float))
            return name
        except (OSError, BlockingIOError) as e:
            last = e
            time.sleep(0.1)
    raise FitError("could not write derived.h5: %s" % last)


def _versions() -> Dict[str, str]:
    from .derivations import versions
    return versions()


def stored(folder: Path, with_data: bool = False) -> List[Dict[str, Any]]:
    """The fits kept with a run, oldest first (attributes read back as values): in its derived.h5, and those an
    older Kelvin kept in its run.h5 (one of the same name in derived.h5 comes before). Read while no fit is being kept
    in this Kelvin: one thread at a time has the file."""
    from .rundata import DERIVED, RUN_FILE, have_h5
    if not have_h5():
        return []
    found: Dict[str, Dict[str, Any]] = {}
    for file in (RUN_FILE, DERIVED):
        path = Path(folder) / file
        if path.exists():
            try:
                items = _fits_in(path, with_data)
            except OSError:   # a derived.h5 that can't be read: the run's own (D12); run.h5's error is said
                if file != DERIVED:
                    raise
                continue
            for item in items:
                found[item["name"]] = item
    return sorted(found.values(), key=lambda i: str(i.get("stored", "")))


def _fits_in(path: Path, with_data: bool) -> List[Dict[str, Any]]:
    from .rundata import h5_file
    out = []
    with _STORE, h5_file(path, "r") as f:
        for name, g in (f["fits"].items() if "fits" in f else []):
            item: Dict[str, Any] = {"name": name}
            for k, v in g.attrs.items():
                if isinstance(v, bytes):
                    v = v.decode("utf-8")
                if isinstance(v, str) and v[:1] in ("[", "{"):
                    try:
                        v = json.loads(v)
                    except ValueError:
                        pass
                item[k] = v.item() if hasattr(v, "item") else v
            if with_data:
                for k in g:
                    item[k] = g[k][()].tolist()
            out.append(item)
    return out


def kept_curve(kept: Dict[str, Any]) -> Tuple[List[float], List[float]]:
    """A kept fit (stored, with its data) drawn: the model over its points' range when Kelvin can rebuild it, else at
    its points (a complex model's as its magnitude)."""
    np = _np()
    x = np.asarray(kept.get("x") or [], dtype=float)
    fy = np.asarray(kept.get("fit") or [], dtype=float)
    try:
        if kept.get("model") in MODELS:
            m = MODELS[kept["model"]]()
        elif kept.get("model") == "expression":
            m = expression_model(kept["formula"])
        else:
            raise KeyError(kept.get("model"))
        if len(m.params) != len(kept.get("params") or []) or m.complex:
            raise KeyError("shape")
        result = {"x": x.tolist(), "fit": fy.tolist(), "x_start": kept.get("x_start"), "x_unit": kept.get("x_unit"),
                  "y_unit": kept.get("y_unit"),
                  "params": [{"name": k, "value": v} for k, v in zip(kept["params"], kept["values"])]}
        return curve(m, result)
    except (KeyError, ValueError, TypeError, FitError):
        if fy.ndim == 2:
            fy = np.hypot(fy[:, 0], fy[:, 1])
        return by_pass(x.tolist(), fy.tolist(), kept.get("passes"))


def kept_points(kept: Dict[str, Any]) -> Tuple[List[float], List[float]]:
    """A kept fit's points as fitted (its window, sorted by x; a complex one's as its magnitude)."""
    np = _np()
    x = np.asarray(kept.get("x") or [], dtype=float)
    y = np.asarray(kept.get("y") or [], dtype=float)
    if y.ndim == 2:
        y = np.hypot(y[:, 0], y[:, 1])
    return x.tolist(), y.tolist()
