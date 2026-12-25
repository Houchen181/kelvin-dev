"""Automatic analysis of a run: what the data show, how good they are, and what to try next.

Curves are fitted with Levenberg-Marquardt (fitting.py) on normalised data; uncertainties come from the covariance
matrix scaled by the residual variance (one standard error). Everything is NumPy-vectorised: a long trace is first
looked at decimated (each stretch's lowest and highest point kept, so a narrow resonance stays in) and the model it
shows is then fitted to every point, and the whole analysis of a run stops after TIME_LIMIT seconds (an analysis
that took 11 minutes on a 16 001-point trace once held the lab).

It says only what the data support:
- a reading that is the read-back of the swept set point, or of a setting that moved with it (with:, sets:), or the
  swept axis itself, is checked for following it, never "fitted" as a finding ("magnet.B is linear in
  magnet.B_target"); the read-back of a setting the run held that was still settling is an issue, and never leads;
- a sweep over two axes is a map, looked at as an image: spots against the map's own noise, with the threshold
  raised for the number of places a spot could have been (look-elsewhere), and the brightest one fitted with a 2-D
  Gaussian, instead of row by row ("no signal" across rows that held a 59k counts/s spot); a "spot" wider than the
  map is none, and the map is told along each axis instead (a magnetoresistance was once a "2-D Gaussian spot");
- a peak or dip must stand out from the noise by more than noise reaches somewhere along the sweep, span more than
  one point and fit inside the sweep: a curve that only bends is said to ("rises as B²", never a dip with an FWHM of
  117 T), and two resolved lines are two (an ODMR doublet was once "does not depend on frequency");
- an oscillation needs turning points well inside the sweep (a peak filling the window is no cycle of a cosine), a
  decay a time the data pin down, and on an axis that isn't time neither is told in time's words ("τ in GHz");
- a resonance recorded in dB is fitted on linear power (a Lorentzian on dB values gave a Q 2.4 times too high), and
  says so, and its fit must tell the trace as recorded; a line that stands out but that no shape tried tells is said
  where it is, with no width or Q, never "noise-limited" or "steady";
- the rows of a run (a trace at each field, a sweep at each temperature) are fitted with one model, so a change along
  the outer loop is the sample's, not the fits' (a Lorentzian on one row and a Gaussian on the next made a 14 % "drop"
  in Q), and a line that moves out of the window is said to;
- a model a person asks for that the points don't support (a Lorentzian on one noise spike) gives no numbers, and its
  rows no trend ("noise-limited at -80 dBm: average more");
- what the run measured sets what is looked for and what leads: a pulse protocol (rabi, ramsey...) the shape, a ratio
  of two readings (a contrast) before its parts, a guard reading (a leakage current) only when nothing else shows
  a signal, never told to go further, and a reading the measurement chain turns into the sample's resistance is told
  in ohms;
- a first point far outside all the others (a counter read before it settled) is said, and left out;
- hysteresis needs a way back over the same x (a sweep repeated from its start has none) that differs by more than
  noise reaches somewhere, told against the reading's change over the sweep; a way back that agrees says so;
- a run without numbers, or without any signal, says that, never "no problems found"."""
from __future__ import annotations

import math
import re
import time
import warnings
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .cards import num, si, si_parts, trace_x

FIT_POINTS = 200
SELECT_POINTS = 2000      # a longer curve is decimated to about this many points to choose its model
REFIT_STEPS = 40          # a line found on the decimated copy, fitted again to every point in at most these steps
TIME_LIMIT = 10.0         # seconds for a whole run's analysis (it runs while the lab is held)
MAP_MIN = 8               # values on each of two axes that make a sweep a map
TRACE_ROWS = 12           # a run's traces looked at: spread over its rows, the first and the last among them
TRACE_SPARE = 0.4         # and its other rows while this share of the analysis' time lasts (every row, as time allows)
CURVE_ROWS = 12           # an outer loop's curves looked at: spread over its values, the first and the last among them
RISE = 2 * math.atanh(0.8)   # a tanh step's rise from 10 % to 90 % of its change, in its widths
DB_UNITS = ("dB", "dBm", "dBc", "dBV", "dBW")
# a column that is an uncertainty (q_loaded_err, R_err, std_x): never a sweep, a report's headline nor an assessment's
# lead (spread_column)
SPREAD = re.compile(r"(^|[._ ])(err|errs|error|errors|std|stdev|stderr|unc|uncertainty)($|[._ ])", re.I)
# sigma and noise name a result as often as an uncertainty (a Hall conductivity sigma_xy, a noise thermometer's
# V_noise, an amplifier's noise_temp): an uncertainty only beside the column it is of (sigma_x beside x, X_noise
# beside X)
SPREAD_OF = re.compile(r"^(?:sigma[._ ](?P<a>.+)|(?P<b>.+)[._ ](?:sigma|noise))$", re.I)
PEAKS = ("lorentzian", "gaussian")
LINES = PEAKS + ("double_lorentzian",)
# what a pulse protocol (pulses.PROTOCOLS) shows along the axis it sweeps (told by its unit): its recipe's, kept here
# for callers of before (analysis_recipes.for_protocol decides it)
EXPECT = {"cw": ("lines", "Hz"), "pulsed_odmr": ("lines", "Hz"), "rabi": ("oscillation", "s"),
          "ramsey": ("oscillation", "s"), "hahn_echo": ("decay", "s"), "t1": ("decay", "s")}
# a recipe's protocol name, where its run is a pulse protocol's (the π time is a Rabi's, a T1 a t1's)
_PROTOCOL_OF = {"cw_odmr": "cw", "pulsed_odmr": "pulsed_odmr", "rabi": "rabi", "ramsey": "ramsey", "t1": "t1",
                "hahn_echo": "hahn_echo"}
# a shape in words, for "ambiguous between ..."
_NOUN = {"lorentzian": "a Lorentzian", "gaussian": "a Gaussian", "double_lorentzian": "two Lorentzians",
         "step": "a step", "exponential": "an exponential", "oscillation": "a damped cosine", "linear": "a line",
         "quadratic": "a parabola"}


# an angle's full turn by its unit: a phase in these wraps there (a VNA's S21_phase, a lock-in's theta)
PHASE_UNITS = {"deg": 360.0, "degree": 360.0, "degrees": 360.0, "°": 360.0, "rad": 2 * math.pi}
_PHASE_NAME = re.compile(r"phase|theta|(^|[._])(phi|arg)($|[._])", re.I)


def phase_period(key: Any, unit: Any, x_unit: Any = "") -> float:
    """A phase's full turn (360 for one in degrees, 2π in radians), the one place a reading is taken for a phase: an
    angle that wraps at ±half a turn, named as a phase is (S21_phase, theta), or any angle read along a frequency. 0
    for any other reading (a Kerr rotation against field is an angle, not a phase that wraps). A phase is unwrapped
    and de-delayed before anything is said of it, and never fitted as a peak or dip: Priya's wrapped cable delay was
    "a dip ... Q (center/FWHM) 890.6" and Aisha's a flat line "with 104 deg noise" and its wraps glitches (round 5)."""
    period = PHASE_UNITS.get(str(unit or "").strip())
    if not period:
        return 0.0
    hz = str(x_unit or "").strip()
    along_hz = hz == "Hz" or (len(hz) > 2 and hz.endswith("Hz") and hz[0] in _PREFIX)
    return period if _PHASE_NAME.search(str(key or "").rsplit(".", 1)[-1]) or along_hz else 0.0


def unwrapped(np: Any, ys: Any, period: float) -> Any:
    """A wrapped phase made continuous: each step between neighbours taken as the shortest way round (numpy.unwrap's
    rule, any period), in the order given."""
    y = np.asarray(ys, dtype=float)
    if y.size < 2 or not period:
        return y.copy()
    d = np.diff(y)
    d = d - period * np.round(d / period)
    return np.concatenate([y[:1], y[0] + np.cumsum(d)])


def _unwrapped_robust(np: Any, ys: Any, period: float) -> Any:
    """A noisy wrapped phase made continuous: its turn from point to point taken from the phasor smoothed over a few
    points (each point's own phase kept, the smoothed curve's wraps added to it), so noise of a third of a half turn per
    point slips no wrap (unwrapped point by point, 33° of noise per point made a 50 ns delay "178 ns"). The smoothing
    spans at most an eighth of a turn of the trend, so a clean phase comes back as unwrapped()'s."""
    y = np.asarray(ys, dtype=float)
    n = y.size
    if n < 12:
        return unwrapped(np, y, period)
    turn = 2 * math.pi / period
    d = np.diff(y)
    d = d - period * np.round(d / period)
    drift = abs(float(np.median(d)))   # the trend's turn per point (the noise's median is about zero)
    # smoothed over as few points as bring the noise under a twelfth of a turn (each more averages away a swing's
    # steep part, and slipped there), and never over more than an eighth of a turn of the trend
    noise = noise_estimate(unwrapped(np, y, period).tolist())
    want = (noise / (period / 12)) ** 2 if noise > 0 else 1.0
    most = (period / 8) / drift if drift > 0 else 31.0
    m = int(math.ceil(min(31.0, most, max(1.0, want))))
    m = m if m % 2 else m + 1
    if m <= 1 or m > most:
        return unwrapped(np, y, period)
    from .expr import moving_average
    z = np.exp(1j * turn * y)
    smooth = np.angle(moving_average(np, z.real, m) + 1j * moving_average(np, z.imag, m)) / turn
    trend = unwrapped(np, smooth, period)
    rest = y - smooth
    return trend + rest - period * np.round(rest / period)


def _family(model: str) -> str:
    """What a model is a shape of, so a recipe that expects lines weighs lines against lines: lines, decay,
    oscillation, step, or other (a registry model by its name: exp_irf is a decay, a transmission resonator a line)."""
    if model in LINES or re.search(r"lorentz|gauss|resonator|transmission|notch|voigt|fano", model):
        return "lines"
    if model == "oscillation" or re.search(r"cosine|rabi|ramsey", model):
        return "oscillation"
    if model == "exponential" or re.search(r"exp|irf|decay", model):
        return "decay"
    return "step" if model == "step" else "other"

# ---------------------------------------------------------------------------- numbers


def _fmt_pm(value: float, err: Optional[float], unit: str, fixed: bool = False) -> str:
    """1.5023 ± 0.0041 V -> '1.5023 ± 0.0041 V' (2 significant digits of error). One prefix for both, the larger's: a
    value far inside its error reads in the error's ('0 ± 560 pV', never '319 ± 559882 fV': Kenji, F159; '30 ± 55710
    nT': Tomás, F068). fixed: in unit as it is, a unit asked (fit_run's x_unit µW: P_sat in mW beside b per µW read as
    two units, Lucas F283)."""
    if (err is None or not math.isfinite(err) or err <= 0 or not math.isfinite(value)) and fixed:
        return num(value) + (" " + unit if unit else "")
    if err is None or not math.isfinite(err) or err <= 0 or not math.isfinite(value):
        return si(value, unit)
    shown, factor, shown_unit = (value, 1.0, unit) if fixed else si_parts(value if abs(value) >= err else err, unit)
    shown = value / factor
    e = err / factor
    tail = " " + shown_unit if shown_unit else ""
    big = max(abs(shown), e)   # a power of ten for both too: (3 ± 5000)e-8 is (0.0 ± 5.0)e-5
    exp = int(math.floor(math.log10(big))) if big else 0
    if factor == 1.0 and (exp >= 4 or exp <= -4):  # no SI prefix available: scientific notation
        m, me = shown / 10 ** exp, e / 10 ** exp
        digits = max(0, min(9, 1 - int(math.floor(math.log10(me))))) if me > 0 else 3
        return "(%.*f ± %.*f)e%d%s" % (digits, m, digits, me, exp, tail)
    digits = max(0, min(9, 1 - int(math.floor(math.log10(e)))))
    return "%.*f ± %.*f%s" % (digits, shown, digits, e, tail)


def _per_s(value: float, err: Optional[float], unit: str) -> str:
    """A rate in its reading's prefix: '0.6 ± 1.4 fA/s', never '(0.6 ± 1.4)e-15 A/s'."""
    if not unit.endswith("/s"):
        return _fmt_pm(value, err, unit)
    _, factor, shown = si_parts(err if err and math.isfinite(err) and err > abs(value) else value or 1.0, unit[:-2])
    return _fmt_pm(value / factor, err / factor if err else None, shown + "/s", fixed=True)


def _at(value: float, unit: str, resolution: float) -> str:
    """A value with the digits that tell values `resolution` apart: 3.9999985 GHz, not 4 GHz."""
    if not (math.isfinite(value) and math.isfinite(resolution) and resolution > 0):
        return si(value, unit)
    shown, factor, shown_unit = si_parts(value if value else resolution, unit)
    digits = max(0, min(12, int(math.ceil(-math.log10(resolution / factor)))))
    return "%.*f%s" % (digits, shown if value else 0.0, " " + shown_unit if shown_unit else "")


def _numeric(value: float, err: Optional[float], unit: str) -> Dict[str, Any]:
    """A result's number, error and unit as plain values, for reports that follow it across runs (JSON has no NaN)."""
    ok = lambda v: isinstance(v, (int, float)) and math.isfinite(v)   # noqa: E731
    return {"num": float(value) if ok(value) else None, "err": float(err) if ok(err) else None, "unit": unit}


def _np() -> Any:
    import numpy
    return numpy


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _mad_sigma(values: Sequence[float]) -> float:
    if len(values) < 2:
        return 0.0
    np = _np()
    v = np.asarray(values, dtype=float)
    return float(1.4826 * np.median(np.abs(v - np.median(v))))


def noise_estimate(ys: Sequence[float]) -> float:
    """Point-to-point noise from second differences (insensitive to smooth trends)."""
    if len(ys) < 5:
        return 0.0
    np = _np()
    y = np.asarray(ys, dtype=float)
    return _mad_sigma(y[2:] - 2 * y[1:-1] + y[:-2]) / math.sqrt(6)


def _branch_noise(xs: Sequence[Any], ys: Sequence[Any]) -> Optional[float]:
    """The point-to-point noise of a sweep that went out and came back (back:, a ramp up and down), taken along each way
    as measured (in x's order within it) and pooled; None for a sweep that went one way. Sorted by x, its up and down
    points interleave, and the step between the two ways counted as noise: a gate sweep's "signal / noise 110" was
    about 15000 (Mei)."""
    np = _np()
    pairs = [(float(x), float(y)) for x, y in zip(xs, ys) if _number(x) and _number(y)]
    if len(pairs) < 10:
        return None
    x = np.array([p[0] for p in pairs])
    y = np.array([p[1] for p in pairs])
    sign = np.sign(np.diff(x))
    ways: List[Tuple[int, int]] = []
    start, way = 0, 0.0
    for i, s in enumerate(sign):
        if s == 0:
            continue
        if way and s != way:
            ways.append((start, i + 1))
            start = i
        way = s
    ways.append((start, len(pairs)))
    ways = [(a, b) for a, b in ways if b - a >= 5]
    if len(ways) < 2:
        return None
    total, weight = 0.0, 0
    for a, b in ways:
        order = np.argsort(x[a:b], kind="stable")
        e = noise_estimate(y[a:b][order].tolist())
        total += (b - a) * e * e
        weight += b - a
    return math.sqrt(total / weight) if weight else None


def _per(y_unit: str, x_unit: str, power: str = "") -> str:
    """A unit per a unit (V/T, counts/s, V/T²); none for two numbers without one (a script's I against V: "1/1"),
    and y's own per an x without one (a delay variable's slope in V, never "V/1")."""
    if not x_unit:
        return y_unit
    return "%s/%s%s" % (y_unit or "1", x_unit, power)


def _db(unit: str) -> bool:
    return (unit or "").strip() in DB_UNITS


def _decimate(np: Any, x: Any, y: Any, most: int) -> Tuple[Any, Any]:
    """At most about `most` points: the first, the last, and in each stretch its lowest and highest (vectorised
    cards.thin), so a narrow peak or dip is never stepped over."""
    n = y.size
    if n <= most:
        return x, y
    size = -(-n // max(1, (most - 2) // 2))
    m = -(-n // size)
    pad = m * size - n
    blocks = np.concatenate([y, np.full(pad, np.nan)]).reshape(m, size)
    with np.errstate(invalid="ignore"):
        lo = np.nanargmin(np.where(np.isnan(blocks), np.inf, blocks), axis=1)
        hi = np.nanargmax(np.where(np.isnan(blocks), -np.inf, blocks), axis=1)
    keep = np.unique(np.concatenate([[0, n - 1], np.arange(m) * size + lo, np.arange(m) * size + hi]))
    keep = keep[keep < n]
    return x[keep], y[keep]

# ---------------------------------------------------------------------------- fitting (normalised curves)


def _lorentzian(u: Any, p: Sequence[float]) -> Any:
    b, a, c, w = p
    return b + a / (1 + ((u - c) / (abs(w) / 2 + 1e-12)) ** 2)


def _gaussian(u: Any, p: Sequence[float]) -> Any:
    b, a, c, w = p
    return b + a * _np().exp(-4 * math.log(2) * (u - c) ** 2 / (w * w + 1e-24))


def _double(u: Any, p: Sequence[float]) -> Any:
    """Two Lorentzian lines on one background (an ODMR doublet, a split resonance)."""
    b, a1, c1, w1, a2, c2, w2 = p
    return b + a1 / (1 + ((u - c1) / (abs(w1) / 2 + 1e-12)) ** 2) + a2 / (1 + ((u - c2) / (abs(w2) / 2 + 1e-12)) ** 2)


def _step(u: Any, p: Sequence[float]) -> Any:
    """A step (a superconducting transition, a switch): the level before, the change, the midpoint and the width (a
    tanh's: 10 % to 90 % of the change over 2.2 of it)."""
    b, a, c, w = p
    return b + a * 0.5 * (1 + _np().tanh((u - c) / (abs(w) + 1e-12)))


def _exponential(u: Any, p: Sequence[float]) -> Any:
    b, a, tau = p
    np = _np()
    arg = -(u + 1) / (abs(tau) + 1e-12)  # u runs from -1 at the first point
    return b + a * np.exp(np.maximum(-700.0, arg))


def _oscillation(u: Any, p: Sequence[float]) -> Any:
    """A damped cosine (Rabi, Ramsey): offset, amplitude, frequency (cycles per unit), phase, decay time."""
    b, a, f, ph, tau = p
    np = _np()
    s = u + 1   # runs from 0 at the first point
    return b + a * np.exp(np.maximum(-700.0, -s / (abs(tau) + 1e-12))) * np.cos(2 * math.pi * f * s + ph)


MODELS: Dict[str, Tuple[Callable[[Any, Sequence[float]], Any], Tuple[str, ...]]] = {
    "lorentzian": (_lorentzian, ("background", "amplitude", "center", "FWHM")),
    "gaussian": (_gaussian, ("background", "amplitude", "center", "FWHM")),
    "double_lorentzian": (_double, ("background", "amplitude 1", "center 1", "FWHM 1", "amplitude 2", "center 2",
                                    "FWHM 2")),
    "step": (_step, ("level before", "change", "midpoint", "width")),
    "exponential": (_exponential, ("final value", "amplitude", "time constant")),
    "oscillation": (_oscillation, ("offset", "amplitude", "frequency", "phase", "decay time")),
}


def _scale(x: Any, y: Any) -> Tuple[float, float, float, float]:
    """(x center, x half-range, y level, y scale) the fits work in: data = level + scale * model(normalised x)."""
    np = _np()
    x0, x1 = float(x.min()), float(x.max())
    return (x0 + x1) / 2, (x1 - x0) / 2 or 1.0, float(y.mean()), float(np.ptp(y)) / 2 or 1.0


def fit(model: str, xs: Sequence[float], ys: Sequence[float], p0: Optional[Sequence[float]] = None,
        deadline: Optional[float] = None, db: bool = False, steps: int = 300) -> Optional[Dict[str, Any]]:
    """Fit `model` to (xs, ys). Parameters come back in data units with one-sigma errors. db: ys are the dB values of
    a line that is the model in linear power (a resonance on a VNA): it is fitted to 10^(dB/10), so its width is a
    linewidth; r2_db and rms_db say how it tells the curve as recorded, to weigh it against fits made on the dB
    values and against their noise."""
    np = _np()
    from .fitting import FitError, least_squares
    x = np.asarray(xs, dtype=float)
    y = np.asarray(ys, dtype=float)
    n = x.size
    if n < 6:
        return None
    if model == "linear":
        return _linear(x, y)
    if model == "quadratic":
        return _quadratic(x, y)
    f, names = MODELS[model]
    x0, x1 = float(x.min()), float(x.max())
    data = 10 ** (y / 10) if db else y
    xc, xs_, yc, ys_ = _scale(x, data)
    us = (x - xc) / xs_
    vs = (data - yc) / ys_
    if p0 is not None:
        guess = list(p0)
    elif db:   # started from the curve smoothed in dB: a noise spike, ten times higher in power, misleads less
        from .expr import moving_average
        guess = _guess(model, us, (10 ** (moving_average(np, y, max(1, n // 50)) / 10) - yc) / ys_)
    else:
        guess = _guess(model, us, vs)
    if n <= len(guess):
        return None
    try:
        sol = least_squares(lambda p: f(us, p) - vs, guess, max_iter=steps, deadline=deadline)
    except (FitError, ZeroDivisionError, OverflowError, ValueError, np.linalg.LinAlgError):
        return None
    p, chi = sol.p, sol.cost
    dof = max(1, n - len(p))
    errs = np.sqrt(np.clip(np.diag(sol.cov) * chi / dof, 0, None))
    if not np.all(np.isfinite(p)) or not np.all(np.isfinite(errs)):
        return None
    r2 = 1 - chi / (float((vs * vs).sum()) or 1e-300)
    extra = {}
    if db:   # the same fit, against the dB values it came from where its power is above zero (none for a power below
        # zero by more than twice its error: no such line, as fitting.fit fails it; within that, the power there is
        # only unresolved from zero, and refusing it refused deep dips fit_run kept, 8 seeds in 30)
        level = yc + ys_ * f(us, p)
        k = int(np.argmin(level))
        low, err = float(level[k]), 0.0
        if low <= 0:
            cov, grad = np.asarray(sol.cov) * chi / dof, np.zeros(len(p))
            for j in range(len(p)):
                q = np.array(p, dtype=float)
                q[j] += 1e-6 * max(abs(q[j]), 1e-3)
                grad[j] = (float(f(us[k:k + 1], q)[0]) - float(f(us[k:k + 1], p)[0])) * ys_ / (q[j] - p[j])
            err = math.sqrt(max(float(grad @ cov @ grad), 0.0))
        physical = bool(low > -2 * err)
        up = (level > 0) & physical
        with np.errstate(all="ignore"):
            shown = float(((y[up] - 10 * np.log10(level[up])) ** 2).sum()) if up.any() else math.inf
        kept = y[up] if up.any() else y
        extra = {"r2_db": 1 - shown / (float(((kept - kept.mean()) ** 2).sum()) or 1e-300),
                 "rms_db": math.sqrt(shown / kept.size), "physical": physical}
    # back to data units
    if model == "step":   # the level after it, b + a: its error with the two's correlation (they share points)
        extra["after_error"] = math.sqrt(max(0.0, float(sol.cov[0][0] + sol.cov[1][1] + 2 * sol.cov[0][1]) * chi
                                             / dof)) * ys_
    if model in PEAKS or model == "step":
        b, a, c, w = p
        vals = [yc + b * ys_, a * ys_, xc + c * xs_, abs(w) * xs_]
        errv = [errs[0] * ys_, errs[1] * ys_, errs[2] * xs_, errs[3] * xs_]
    elif model == "double_lorentzian":
        b, a1, c1, w1, a2, c2, w2 = p
        vals = [yc + b * ys_, a1 * ys_, xc + c1 * xs_, abs(w1) * xs_, a2 * ys_, xc + c2 * xs_, abs(w2) * xs_]
        errv = [errs[0] * ys_, errs[1] * ys_, errs[2] * xs_, errs[3] * xs_, errs[4] * ys_, errs[5] * xs_,
                errs[6] * xs_]
    elif model == "oscillation":
        b, a, fr, ph, tau = p
        vals = [yc + b * ys_, abs(a) * ys_, abs(fr) / xs_, ph, abs(tau) * xs_]
        errv = [errs[0] * ys_, errs[1] * ys_, errs[2] / xs_, errs[3], errs[4] * xs_]
    else:
        b, a, tau = p
        vals = [yc + b * ys_, a * ys_, abs(tau) * xs_]
        errv = [errs[0] * ys_, errs[1] * ys_, errs[2] * xs_]
    from .fitting import drawn_grid   # at the data's own x and around the peak: a narrow line is never stepped over
    grid = drawn_grid(x0, x1, x, lambda g: f((g - xc) / xs_, p), FIT_POINTS)
    curve = yc + ys_ * f((grid - xc) / xs_, p)   # in linear power for a line in dB
    rms = math.sqrt(chi / n) * ys_
    return dict({"model": model, "names": list(names), "values": [float(v) for v in vals],
                 "errors": [float(e) for e in errv], "r2": float(r2), "rms": rms, "on_power": db,
                 "curve": {"x": grid.tolist(), "y": curve.tolist()}, "_p": list(p), "_norm": (xc, xs_, yc, ys_),
                 "_cov": (np.asarray(sol.cov) * chi / dof).tolist()}, **extra)


def _peak_guess(us: Any, vs: Any) -> List[float]:
    """(background, amplitude, center, FWHM) of the largest excursion from the edges' level."""
    np = _np()
    n = us.size
    edge = max(2, n // 7)
    base = float(np.median(np.concatenate([vs[:edge], vs[-edge:]])))
    k = int(np.argmax(np.abs(vs - base)))
    amp = float(vs[k] - base)
    inside = (vs - (base + amp / 2)) * (1.0 if amp >= 0 else -1.0) > 0
    out = np.flatnonzero(~inside[:k])
    left = int(out[-1]) if out.size else 0
    out = np.flatnonzero(~inside[k:])
    right = k + int(out[0]) if out.size else n - 1
    width = max(abs(float(us[right] - us[left])), 2 * abs(float(us[1] - us[0])) if n > 1 else 0.1)
    return [base, amp, float(us[k]), width]


def _step_starts(us: Any, vs: Any) -> List[List[float]]:
    """Where to start a step (normalised): the levels of its two ends, the change halfway between them where the
    curve (lightly smoothed) crosses it, and a sharp, a middling and a broad width."""
    np = _np()
    from .expr import moving_average
    edge = max(2, us.size // 7)
    lo, hi = float(np.median(vs[:edge])), float(np.median(vs[-edge:]))
    smooth = moving_average(np, vs, max(1, us.size // 20))
    k = int(np.nanargmin(np.abs(smooth - (lo + hi) / 2)))
    return [[lo, hi - lo, float(us[k]), w] for w in (0.02, 0.1, 0.4)]


def _guess(model: str, us: Any, vs: Any) -> List[float]:
    np = _np()
    n = us.size
    edge = max(2, n // 7)
    if model == "oscillation":   # the frequency whose cosine and sine explain most of the curve (an FFT)
        mean = float(vs.mean())
        m = min(8192, max(64, 4 * n))
        grid = np.linspace(-1, 1, m)
        v = np.interp(grid, us, vs) - mean
        spec = np.fft.rfft(v)
        freqs = np.fft.rfftfreq(m, d=2.0 / (m - 1))   # cycles per unit; the record spans 2 units
        top = freqs <= n / 4
        k = 1 + int(np.argmax(np.abs(spec[1:][top[1:]]))) if spec.size > 1 and top[1:].any() else 1
        c = spec[k]
        f = float(freqs[k]) or 0.5
        return [mean, 2 * abs(c) / m, f, float(np.angle(c)), 4.0]   # the grid starts at s = u + 1 = 0
    if model == "exponential":
        tail = float(np.median(vs[-edge:]))
        return [tail, float(vs[0]) - tail, 0.6]
    if model == "step":
        return _step_starts(us, vs)[0]
    b, a, c, w = _peak_guess(us, vs)
    if model == "double_lorentzian":   # the second line where the first leaves most behind of its own sign (of either,
        rest = vs - _lorentzian(us, [0.0, a, c, w])   # a doublet of dips started as a dip and a peak: 2026-11-17)
        sign = -1.0 if a < 0 else 1.0
        k = int(np.argmax(sign * rest))
        a2 = float(rest[k]) if sign * rest[k] > 0 else 0.3 * a
        return [b, a, c, w, a2, float(us[k]), w]
    return [b, a, c, w]


def _linear(x: Any, y: Any) -> Optional[Dict[str, Any]]:
    np = _np()
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    n = x.size
    if n < 2:
        return None
    mx, my = float(x.mean()), float(y.mean())
    sxx = float(((x - mx) ** 2).sum())
    if sxx == 0:
        return None
    slope = float(((x - mx) * (y - my)).sum()) / sxx
    icpt = my - slope * mx
    resid = y - (icpt + slope * x)
    chi = float((resid * resid).sum())
    s2 = chi / max(1, n - 2)
    ss_tot = float(((y - my) ** 2).sum()) or 1e-300
    x0, x1 = float(x.min()), float(x.max())
    return {"model": "linear", "names": ["intercept", "slope"], "values": [icpt, slope],
            "errors": [math.sqrt(s2 * (1 / n + mx * mx / sxx)), math.sqrt(s2 / sxx)],
            "r2": 1 - chi / ss_tot, "rms": math.sqrt(chi / n), "curve": {"x": [x0, x1], "y": [icpt + slope * x0, icpt + slope * x1]}}


def _quadratic(x: Any, y: Any) -> Optional[Dict[str, Any]]:
    """A parabola, y = y_v + k (x - x_v)², by linear least squares: its vertex (x_v, y_v) and curvature k, each with
    its error from the coefficients' covariance."""
    np = _np()
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    n = x.size
    if n < 5:
        return None
    x0, x1 = float(x.min()), float(x.max())
    xc, xs_ = (x0 + x1) / 2, (x1 - x0) / 2 or 1.0
    u = (x - xc) / xs_
    a = np.column_stack([np.ones(n), u, u * u])
    coef, *_ = np.linalg.lstsq(a, y, rcond=None)
    c0, c1, c2 = (float(c) for c in coef)
    if c2 == 0:
        return None
    resid = y - a @ coef
    chi = float(resid @ resid)
    cov = np.linalg.pinv(a.T @ a) * chi / max(1, n - 3)
    grads = [np.array([0.0, -1 / (2 * c2), c1 / (2 * c2 * c2)]) * xs_,      # the vertex's x
             np.array([1.0, -c1 / (2 * c2), c1 * c1 / (4 * c2 * c2)]),       # the level there
             np.array([0.0, 0.0, 1 / xs_ ** 2])]                             # the curvature
    errs = [math.sqrt(max(float(g @ cov @ g), 0.0)) for g in grads]
    ss_tot = float(((y - y.mean()) ** 2).sum()) or 1e-300
    grid = np.linspace(x0, x1, FIT_POINTS)
    gu = (grid - xc) / xs_
    return {"model": "quadratic", "names": ["vertex", "level at the vertex", "curvature"],
            "values": [xc - c1 / (2 * c2) * xs_, c0 - c1 * c1 / (4 * c2), c2 / xs_ ** 2], "errors": errs,
            "r2": 1 - chi / ss_tot, "rms": math.sqrt(chi / n),
            "curve": {"x": grid.tolist(), "y": (c0 + c1 * gu + c2 * gu * gu).tolist()}}


def _refit(model: str, chosen: Dict[str, Any], x: Any, y: Any, deadline: Optional[float], steps: int = 300
           ) -> Dict[str, Any]:
    """The model a decimated curve showed, fitted to every point (started from where the decimated fit ended)."""
    if model == "linear":
        return _linear(x, y) or chosen
    if model == "quadratic":
        return _quadratic(x, y) or chosen
    db = bool(chosen.get("on_power"))
    nxc, nxs, nyc, nys = _scale(x, 10 ** (y / 10) if db else y)
    vals = chosen["values"]
    if model in PEAKS or model == "step":
        p0 = [(vals[0] - nyc) / nys, vals[1] / nys, (vals[2] - nxc) / nxs, vals[3] / nxs]
    elif model == "double_lorentzian":
        p0 = [(vals[0] - nyc) / nys, vals[1] / nys, (vals[2] - nxc) / nxs, vals[3] / nxs, vals[4] / nys,
              (vals[5] - nxc) / nxs, vals[6] / nxs]
    elif model == "oscillation":
        p0 = [(vals[0] - nyc) / nys, vals[1] / nys, vals[2] * nxs, chosen["_p"][3], vals[4] / nxs]
    else:
        p0 = [(vals[0] - nyc) / nys, vals[1] / nys, vals[2] / nxs]
    return fit(model, x, y, p0, deadline, db, steps) or chosen


def _registry_fit(name: str, xs: Any, ys: Any, x_unit: str, y_unit: str, db: bool,
                  deadline: Optional[float]) -> Optional[Dict[str, Any]]:
    """One of fitting's registry models a recipe names that the analysis has no fitter of its own for (exp_irf, a
    model the registry gains later), fitted as fit_run fits it (on linear power for a line in dB), in the shape the
    analysis' own fits have, to weigh against them (AICc on the values as recorded): its free parameters, what it
    leaves (rms, and rms_db in dB), its curve, and the registry's own result (_result: failed, p_flat, units)."""
    from . import fitting
    np = _np()
    try:
        model = fitting.MODELS[name]()
    except Exception:   # a name the registry no longer has
        return None
    if model.complex or model.needs:   # a complex S21 or a model that needs values held: never from one real curve
        return None
    x, y = np.asarray(xs, dtype=float), np.asarray(ys, dtype=float)
    data = 10 ** (y / 10) if db else y
    try:
        r = fitting.fit(model, x, data, x_unit=x_unit, y_unit="" if db else y_unit, deadline=deadline, power=db)
    except (fitting.FitError, ValueError, ArithmeticError, ZeroDivisionError, np.linalg.LinAlgError):
        return None
    free = [p for p in r["params"] if not p["held"]]
    if not free or any(p["error"] is None or not math.isfinite(p["value"]) for p in free):
        return None
    every = {p["name"]: p["value"] for p in r["params"]}
    si_ = fitting._si(model, x_unit, "" if db else y_unit)
    x0 = r.get("x_start") or 0.0

    def linear(u: Any) -> Any:   # the model as fitted (linear power for a line in dB), as the curve is kept
        return np.asarray(model.f(np.asarray(u, dtype=float) - x0, dict(every, **si_)), dtype=float)

    def at(u: Any) -> Any:   # the model at these x, on the values as recorded (dB for a line on power)
        if not db:
            return linear(u)
        with np.errstate(all="ignore"):
            return 10 * np.log10(linear(u))
    # at the data's own x and around the peak, as every fit Kelvin draws (fitting.drawn_grid): a resonator a recipe
    # names, drawn on 200 points 5 MHz apart, missed its 750 kHz line's top (Aisha, F035; 0.3.63's review)
    grid = fitting.drawn_grid(float(x.min()), float(x.max()), x, linear, FIT_POINTS)
    out: Dict[str, Any] = {"model": name, "registry": True, "names": [p["name"] for p in free],
                           "values": [float(p["value"]) for p in free], "errors": [float(p["error"]) for p in free],
                           "units": [p.get("unit") or "" for p in free], "r2": float(r["r2"]),
                           "rms": math.sqrt(float(np.mean(np.asarray(r["residuals"], dtype=float) ** 2))),
                           "on_power": db, "physical": not (db and r.get("failed")), "_at": at, "_result": r,
                           "curve": {"x": grid.tolist(), "y": linear(grid).tolist()}}
    if db:
        with np.errstate(all="ignore"):
            rest = y - at(x)
        rest = rest[np.isfinite(rest)]
        if rest.size:
            out["rms_db"] = math.sqrt(float(np.mean(rest ** 2)))
            out["r2_db"] = 1 - float((rest ** 2).sum()) / (float(((y - y.mean()) ** 2).sum()) or 1e-300)
    return out


def _p_flat(f: Optional[Dict[str, Any]], n: int, trials: float = 1.0) -> float:
    """How often noise alone would let this fit beat a flat line by as much (an F test on its R²), times the
    places its feature could have been (look-elsewhere)."""
    from .fitting import f_sf
    k = len(f["values"]) if f else 0
    if not f or k < 2 or n <= k or not math.isfinite(f["r2"]) or f["r2"] <= 0:
        return 1.0
    if f["r2"] >= 1:
        return 0.0
    return min(1.0, f_sf((f["r2"] / (k - 1)) / ((1 - f["r2"]) / (n - k)), k - 1, n - k) * max(1.0, trials))


def _p_more(simple: Dict[str, Any], rich: Dict[str, Any], n: int) -> float:
    """How often noise alone would let the richer of two nested fits (two lines for one) improve this much."""
    from .fitting import f_sf
    k1, k2 = len(simple["values"]), len(rich["values"])
    rss1, rss2 = max(1 - simple["r2"], 0.0), max(1 - rich["r2"], 1e-300)
    if n <= k2 or rss1 <= rss2:
        return 1.0
    return f_sf(((rss1 - rss2) / (k2 - k1)) / (rss2 / (n - k2)), k2 - k1, n - k2)


def _fit_at(f: Dict[str, Any], x: Any) -> Any:
    """A fit's model at these x, on the values as recorded (in dB for a line fitted on linear power)."""
    np = _np()
    if f.get("_at") is not None:   # a registry model's (_registry_fit)
        return f["_at"](x)
    if f["model"] == "linear":
        return f["values"][0] + f["values"][1] * x
    if f["model"] == "quadratic":
        return f["values"][1] + f["values"][2] * (x - f["values"][0]) ** 2
    xc, xs_, yc, ys_ = f["_norm"]
    level = yc + ys_ * MODELS[f["model"]][0]((x - xc) / xs_, f["_p"])
    if f.get("on_power"):
        with np.errstate(all="ignore"):
            return 10 * np.log10(level)
    return level


def _runs_z(res: Any) -> float:
    """The runs test on residuals' signs (as fitting's): well below zero, they run in long stretches above and below
    the model, which noise that is independent from point to point does not (slow drift, 1/f noise does). 0 for
    too few points to tell."""
    np = _np()
    signs = res > np.median(res)
    n1, n2 = int(signs.sum()), int((~signs).sum())
    if n1 <= 5 or n2 <= 5:
        return 0.0
    runs = 1 + int(np.count_nonzero(signs[1:] != signs[:-1]))
    mu = 2.0 * n1 * n2 / (n1 + n2) + 1
    var = (mu - 1) * (mu - 2) / (n1 + n2 - 1)
    return (runs - mu) / math.sqrt(var) if var > 0 else 0.0


def _rises_first(np: Any, y: Any, amplitude: float, noise: float) -> Optional[int]:
    """Where a curve fitted as a decay from its first point reaches the level it decays from (its extreme in the
    sense of the decay's amplitude), when that lies inside the sweep after a climb from the first point well above
    the noise and a quarter of the decay: the extreme's index; None for a curve that starts there, as a decay does."""
    from .expr import moving_average
    n = y.size
    if n < 8 or not amplitude:
        return None
    m = max(3, n // 50)
    smooth = np.asarray(moving_average(np, y, m), dtype=float)
    sign = 1.0 if amplitude > 0 else -1.0
    k = int(np.nanargmax(sign * smooth))
    climb = sign * float(smooth[k] - smooth[0])
    if not (2 <= k < n - 2 and climb > max(5 * noise, 0.25 * abs(amplitude))):
        return None
    near = slice(max(0, k - m), min(n, k + m + 1))   # the extreme itself, as recorded
    return near.start + int(np.nanargmax(sign * y[near]))


def _rabi_turn(f: Dict[str, Any], turns: float, first: Optional[Tuple[float, float, float]] = None
               ) -> Tuple[float, Optional[float]]:
    """A Rabi oscillation's π pulse (turns 1) or π/2 pulse (0.5) in x, from its fit: where the fitted cosine has turned
    so far since the extreme it starts at nearest no pulse, its phase counted in (fitting.rabi_turn; the half period
    alone ignored it), with its error from the frequency's and phase's covariance. first: (x, y, noise) at the
    shortest pulse, whose level tells pulses that act late (fitting.rabi_turn)."""
    from .fitting import rabi_turn
    b, a, fr, ph, _ = f["_p"]   # normalised: s = (x - x0) / xs_ runs from 0 at the sweep's first x
    xc, xs_, yc, ys_ = f["_norm"]
    start = None
    if first is not None:   # its level from the midline, in the cosine's amplitudes (a's sign kept: values' is |a|)
        lead = first[1] - (yc + b * ys_)
        start = (first[0], lead / (a * ys_) if a and abs(lead) > 2 * first[2] else 0.0)

    def at(q: Sequence[float]) -> float:   # cos(2π fr s + ph) is cos(2π |fr| s - ph) for fr < 0
        return rabi_turn(abs(q[0]) / xs_, q[1] if q[0] >= 0 else -q[1], xc - xs_, turns, start)
    value = at((fr, ph))
    cov = f.get("_cov")
    if not cov:
        return value, None
    grad = []
    for i, h in ((0, 1e-6 * max(abs(fr), 1e-12)), (1, 1e-6)):
        q = [fr, ph]
        q[i] += h
        grad.append((at(q) - value) / h)
    c = [[cov[2][2], cov[2][3]], [cov[3][2], cov[3][3]]]
    var = sum(grad[i] * c[i][j] * grad[j] for i in range(2) for j in range(2))
    return value, (math.sqrt(var) if math.isfinite(var) and var > 0 else None)


def _turns(f: Dict[str, Any], noise: float) -> int:
    """An oscillation's turning points (maxima and minima) at least a quarter period inside both ends of the sweep,
    where its decayed amplitude still reaches the noise: a peak that fills the window has one."""
    b, a, fr, ph, tau = f["_p"]   # normalised: s runs from 0 to 2 over the sweep
    fr = abs(fr)
    if fr <= 0:
        return 0
    floor = noise / (f["_norm"][3] or 1.0)
    q = 0.25 / fr
    lo = math.ceil((2 * math.pi * fr * q + ph) / math.pi)
    hi = math.floor((2 * math.pi * fr * (2 - q) + ph) / math.pi)
    count = 0
    for k in range(lo, min(hi, lo + 10) + 1):
        s = (k * math.pi - ph) / (2 * math.pi * fr)
        if abs(a) * math.exp(-s / (abs(tau) + 1e-12)) >= floor:
            count += 1
    return count

# ---------------------------------------------------------------------------- one curve


def _clean(xs: Sequence[Any], ys: Sequence[Any]) -> Tuple[Any, Any, int]:
    """The finite (x, y) pairs as float arrays sorted by x, and how many points there were at all."""
    np = _np()

    def numbers(vs: Sequence[Any]) -> Any:
        return np.array([float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else math.nan
                         for v in vs], dtype=float)
    x, y = numbers(xs), numbers(ys)
    k = min(x.size, y.size)
    x, y = x[:k], y[:k]
    ok = np.isfinite(x) & np.isfinite(y)
    order = np.argsort(x[ok], kind="stable")
    return x[ok][order], y[ok][order], k


def analyze_curve(xs: Sequence[float], ys: Sequence[float], x_name: str, y_name: str,
                  x_unit: str = "", y_unit: str = "", force: Optional[str] = None,
                  deadline: Optional[float] = None, protocol: Optional[str] = None,
                  models: Optional[Sequence[str]] = None, tail: bool = False, cut: bool = False,
                  recipe: Optional[Any] = None) -> Dict[str, Any]:
    """One y(x) curve told (_analyze_curve), its claims checked (claims.vet: a model heads it only where it describes
    the shape, "no signal" only where its structure lies within the point-to-point noise)."""
    from .claims import vet
    out = _analyze_curve(xs, ys, x_name, y_name, x_unit, y_unit, force, deadline, protocol, models, tail, cut, recipe)
    return vet(out, xs, ys, x_unit, y_unit, force, protocol)


def _analyze_curve(xs: Sequence[float], ys: Sequence[float], x_name: str, y_name: str,
                   x_unit: str = "", y_unit: str = "", force: Optional[str] = None,
                   deadline: Optional[float] = None, protocol: Optional[str] = None,
                   models: Optional[Sequence[str]] = None, tail: bool = False, cut: bool = False,
                   recipe: Optional[Any] = None) -> Dict[str, Any]:
    """Classify one y(x) curve and quantify it. Returns kind, summary, results, fit, flags. force: fit this model
    whatever the curve shows; models: the only shapes to look for (one model for every row of a run); recipe: what the
    run's experiment looks for (analysis_recipes: the shape it shows first, its candidate models, those it never uses,
    whether two lines are always tried), the run's context's; protocol: the pulse protocol the run played, the recipe's
    where none is given; tail: the curve after its first point (a decay's slow part, below); cut: a sweep the run
    stopped before its end (cut_short), which is never told as a decay unless its protocol is one (half a parabola fits
    an exponential at R² 0.999: Tomás's stopped MR sweep). The candidates that pass their own checks are weighed by
    AICc: a shape wins by more than AMBIGUOUS_AICC, else the curve is ambiguous between them and only what needs no
    model is said (its extremum, range and noise)."""
    from . import analysis_recipes as recipes
    np = _np()
    # a transmission in dB along frequency that nothing more says of (a sweep, an import): a resonator, never a Gaussian
    recipe = recipes.for_curve(recipe, protocol, x_unit, y_unit)
    protocol = _PROTOCOL_OF.get(recipe.name) if recipe.name in _PROTOCOL_OF else protocol
    out: Dict[str, Any] = {"x": x_name, "y": y_name, "kind": "none", "summary": "", "results": [], "flags": [], "fit": None}
    xs_s, ys_s, total = _clean(xs, ys)
    n = xs_s.size
    if n < 3:
        out["summary"] = "%s: too few points to analyse (%d with numbers%s)" % (
            y_name, n, " of %d" % total if total != n else "")
        if total and not n:
            out["flags"].append("%s has no numbers at any of its %d points" % (y_name, total))
        return out
    period = phase_period(y_name, y_unit, x_unit) if force is None else 0.0
    if period:   # a phase: unwrapped and de-delayed, told without a line shape (_phase_said)
        return _phase_said(out, xs_s, ys_s, x_name, y_name, x_unit, y_unit, period)
    span = float(np.ptp(ys_s))
    reach = float(xs_s[-1] - xs_s[0])   # the sweep's own range along x
    sigma = noise_estimate(ys_s)
    ways = _branch_noise(xs, ys)   # a there-and-back sweep's noise along each way, never across the two
    if ways is not None and ways < sigma:
        sigma = ways
    out["scatter"] = sigma   # its point-to-point noise as recorded: a row lost in noise, told apart (_trend)
    out["span"] = span       # and how far it changes: the row that shows most leads a run's assessment
    steps = np.abs(np.diff(xs_s))
    steps = steps[steps > 0]
    step = float(np.median(steps)) if steps.size else 0.0
    db = _db(y_unit)
    timed = x_unit == "s"
    expect = recipe.expect if recipe.expect and recipes.shows_along(recipe, x_unit) else None

    def res(name: str, value: float, err: Optional[float], unit: str) -> None:
        out["results"].append({"name": name, "value": _fmt_pm(value, err, unit), **_numeric(value, err, unit)})

    if force is None and n < 5:   # too few to weigh one shape against another: told point by point (_few)
        return _few(out, res, xs_s, ys_s, x_name, y_name, x_unit, y_unit, recipe)
    def growing(rest: Optional[Any] = None) -> None:
        """Noise that grows along x (a counter's counts falling at a fixed integration over a log sweep: the long-tau
        end's noise 30 times the short end's), said where no feature was found (no dependence, a line): the points
        where it is large are no reason to widen the sweep. rest: what a line left, else the points themselves."""
        grows = _noise_grows(np, xs_s, ys_s, rest) if force is None and "noise_grows" not in out else None
        if grows is None:
            return
        ratio, near, far, at = grows
        out["noise_grows"] = {"ratio": ratio, "at": at, "unit": x_unit}
        out["flags"].append("its noise grows %.0f times along %s (%s per point near %s = %s, %s near %s): the points "
                            "where it is large say little; integrate longer there, never a wider sweep for them" % (
                                ratio, x_name, si(near, y_unit), x_name, si(float(
                                    xs_s[0] if at > float(np.median(xs_s)) else xs_s[-1]), x_unit),
                                si(far, y_unit), si(at, x_unit)))

    # clipping: several points pinned at the same extreme value (not a reading that only takes a few values)
    quantized = np.unique(ys_s).size < 0.5 * n   # a reading that takes few values repeats its extremes too
    for extreme in (float(ys_s.max()), float(ys_s.min())):
        pinned = int((ys_s == extreme).sum())
        if pinned >= 3 and span > 0 and (not quantized or pinned >= max(5, 0.15 * n)):
            out["flags"].append("%s sits at %s for %d points: possibly clipped (check range or sensitivity)"
                                % (y_name, si(extreme, y_unit), pinned))
    lin = _linear(xs_s, ys_s) if force in (None, "linear") else None
    # a resonance (lines along frequency: a protocol's, or a trace in dB) is never a parabola, its top too noisy to tell
    resonance = expect == "lines" or (recipe.resonance and recipes.shows_along(recipe, x_unit)) or \
        (db and x_unit in ("Hz", ""))   # (a dB trace whose x lost its unit is still a line: for_curve)
    quad = _quadratic(xs_s, ys_s) if force == "quadratic" or (force is None and models is None and not resonance) \
        else None

    def adequate(f: Optional[Dict[str, Any]], noise: float = sigma, m: int = n) -> bool:
        """The fit leaves only noise behind (residuals at the point-to-point noise level, which is itself
        only known to ~1/sqrt(n))."""
        return bool(f) and noise > 0 and f["rms"] <= noise * (1.25 + 2.5 / math.sqrt(m))

    def bends(q: Optional[Dict[str, Any]]) -> bool:
        """A parabola the straight line misses, decided by the two fits themselves, never by R² nor by the point-to-point
        noise (which a few unevenly spaced points make of the curve's own bend): it beats the line by more than noise
        lets one (an F test of the nested fits), its curvature stands out, and what it leaves doesn't run in long
        stretches (slow wander beats a line by an F test too). A line at R² 0.9986 whose residuals ran (z -33.8) was
        "linear ... no problems found" beside a parabola at its noise (Tomás), and 9 points with a 50σ curvature
        "linear" at R² 0.9942 (Hana). As for any richer shape (beats_line), it tells most of the curve and takes a
        part of a quarter of the noise or more out of what the line leaves: a long trace's 1/f wander beats a line by
        an F test too, as a "parabola" at R² 0.03."""
        # (seven points at least: on five, a parabola has two degrees of freedom left, and two runs of one plan were
        # told one as a line, one as a parabola)
        if not (lin and q) or n < 7 or not abs(q["values"][2]) > 5 * q["errors"][2] or q["r2"] < 0.5:
            return False
        if sigma > 0 and math.sqrt(max(lin["rms"] ** 2 - q["rms"] ** 2, 0.0)) < 0.25 * sigma:
            return False
        if _p_more(lin, q, n) >= 1e-3:
            return False
        return _runs_z(ys_s - _fit_at(q, xs_s)) > -3

    def straight() -> bool:
        """A line that tells the curve: no parabola beats it (bends) and what it leaves doesn't run."""
        return bool(lin) and not bends(quad) and _runs_z(ys_s - _fit_at(lin, xs_s)) > -3

    def told(f: Optional[Dict[str, Any]]) -> bool:
        """A fit that leaves only noise behind on the values as recorded (dB for a line fitted in linear power)."""
        return bool(f) and adequate({"rms": f.get("rms_db", f["rms"])}, sigma, min(n, SELECT_POINTS))

    def noisiness() -> Tuple[float, str]:
        """The noise and how it was measured: point to point (second differences, which a trend leaves alone, robust
        to a glitch), or for points that have none, their spread about their median."""
        return (sigma, "point to point") if sigma else (_mad_sigma(ys_s), "about the median")

    def constant(noise: float, how: str, maybe: str = "") -> Dict[str, Any]:
        """No systematic dependence on x: a steady value, or no signal at all. how: how its noise was measured, said
        with it (a robust point-to-point estimate labelled bare "noise (rms)" read as the values' standard deviation:
        11.4 fA where theirs was 8.9, Jordan). The mean's ± is its standard error, the standard deviation over √n, the
        number a spreadsheet gives (the robust noise over √n was 35 % smaller than the data support: Jordan, W005); the
        standard deviation and the robust point-to-point noise are both listed. maybe: a line too weak to call one,
        said as such (then never "does not depend"); nor beside a slope of 3σ or more (Sam's "does not depend on
        smu.V" beside 1.03 ± 0.31 mK/V, W038), nor where the noise grows along x."""
        growing()
        mean = float(ys_s.mean())
        sd = float(ys_s.std(ddof=1)) if n > 1 else 0.0
        sem = sd / math.sqrt(n) if sd > 0 else noise / math.sqrt(n)
        z = abs(lin["values"][1]) / lin["errors"][1] if lin and lin["errors"][1] > 0 else 0.0
        depends = "shows no clear dependence on " if maybe or out.get("noise_grows") else "does not depend on "
        if z >= 3 and not maybe:   # small, but no "does not depend" (nor "stable") beside its own slope's 3σ
            depends = "changes only slightly with "
            out["slight"] = round(z, 1)
        if expect == "lines":   # what the run looks for is a line: none above the noise, never "does not depend"
            depends = "shows no line above the noise along "   # (a 4σ ODMR dip was "does not depend: widen it")
            out["no_line"] = True
        spread = "standard deviation %s; %s noise %s" % (si(sd, y_unit), how, si(noise, y_unit)) \
            if how != "about the mean" and sd > 0 else "standard deviation %s" % si(sd or noise, y_unit)
        tilt = ", its slope %s %s (%.1fσ)" % (_fmt_pm(lin["values"][1], lin["errors"][1], ""), _per(y_unit, x_unit),
                                              z) if out.get("slight") else ""
        if abs(mean) > 5 * noise and not db:
            out["kind"] = "steady"
            out["summary"] = "%s %s: %s%s (%s)" % (
                y_name, ("drifts slightly over " if out.get("slight") else "is stable over ") +
                si(float(xs_s[-1] - xs_s[0]), x_unit) if x_name == "time" else depends + x_name,
                _fmt_pm(mean, sem, y_unit), tilt, spread)
        elif db:
            out["kind"] = "steady"
            out["summary"] = "%s %s%s: %s%s (%s)" % (y_name, depends, x_name, _fmt_pm(mean, sem, y_unit), tilt, spread)
        else:
            out["kind"] = "flat"
            out["summary"] = "%s shows no signal above the noise (%s rms, %s)" % (y_name, si(noise, y_unit), how)
        if maybe:
            out["flags"].append(maybe)
        res("mean", mean, sem, y_unit)
        if how != "about the mean":
            res("noise (rms, %s)" % how, noise, None, y_unit)
        if sd > 0 or how == "about the mean":
            res("noise (rms, about the mean)", sd or noise, None, y_unit)
        if lin:
            res("drift (slope)", lin["values"][1], lin["errors"][1], "")
            out["results"][-1]["value"] = (out["results"][-1]["value"] + " " + _per(y_unit, x_unit)).strip()
            out["results"][-1]["unit"] = _per(y_unit, x_unit)
        return out

    def flank() -> bool:
        """A resonance's flank, its centre beyond the window (a field's shift took it there), said so: never
        "noise-limited" (34σ at 2 T in the test lab's field sweep was)."""
        side = _flank(np, xs_s, ys_s, sigma)
        if side is None:
            return False
        k, change, z = side
        edge_x = float(xs_s[-1 if k else 0])
        out["kind"] = "monotonic"
        out["summary"] = "%s %s toward the sweep's %s edge by %s (%.0fσ of the curve smoothed): a line's flank, its " \
                         "centre beyond %s = %s" % (y_name, "rises" if change > 0 else "falls", "upper" if k else "lower",
                                                    si(abs(change), y_unit), z, x_name, si(edge_x, x_unit))
        res("at " + x_name, edge_x, None, x_unit)
        res("change toward it", change, None, y_unit)
        out["flags"].append("the largest change is at the edge of the sweep; the feature may extend beyond %s"
                            % si(edge_x, x_unit))
        return True

    if force is None and resonance and db and sigma >= NOISY_DB:
        # a line in dB too noisy to fit on 10^(dB/10): a point 3σ up is many times the power of its neighbours, and a
        # fit on power follows such spikes (a -45 dBm row's "peak" was one point, its centre 74 kHz off; rows at the
        # same 5 dB noise read "peak", "steady" or "noise-limited" by chance). Found without a model, every such row
        # alike, else noise-limited
        found = _extreme_line(np, xs_s, ys_s, sigma, step)
        if found is not None:
            return _no_shape(out, res, found, (), x_name, y_name, x_unit, y_unit, sigma, expect == "lines", True,
                             hidden=True)
        if flank():
            return out
        constant(*noisiness(), maybe="no line stands out of the noise (%s rms): average longer to find one"
                 % si(sigma, y_unit))
        out["summary"] = "%s is noise-limited (%s rms per point): no line stands out of it, even smoothed" % (
            y_name, si(sigma, y_unit))
        return out
    if force is None and (span == 0 or (sigma > 0 and span < 5 * sigma)):
        return constant(*noisiness())
    # no trend a line can see: only a line (or two), or what the protocol looks for, could still stand out
    level = force is None and adequate(lin) and abs(lin["values"][1]) < 3 * lin["errors"][1] and not bends(quad)

    # a long curve: its model chosen on a decimated copy, then fitted to every point
    xd, yd = _decimate(np, xs_s, ys_s, SELECT_POINTS)
    # a resonance in dB is a Lorentzian in linear power, not in dB: fitted to 10^(dB/10) (fit(db=True))
    # what is tried: the recipe's candidates (an oscillation's minima are no pair of lines; an ODMR line is a
    # Lorentzian, power-broadened, or two; a resonator never a Gaussian), and where no trend shows, only its lines
    if force:
        order = [force]
    elif models is not None:
        order = [m for m in models if m not in recipe.never]
    else:
        order = recipes.models(recipe)
        if expect is None and (level or resonance) and any(m in LINES for m in order):
            order = [m for m in order if m in LINES or _family(m) == "lines"]
    if cut and not force and expect != "decay":
        order = [m for m in order if _family(m) != "decay"]
    candidates: Dict[str, Dict[str, Any]] = {"linear": lin} if lin else {}
    if quad:
        candidates["quadratic"] = quad
    for model in order:
        if model in candidates or model in ("linear", "quadratic"):
            continue
        if deadline is not None and time.monotonic() > deadline:
            out["flags"].append("the analysis ran out of time before trying every model")
            break
        if model not in MODELS:   # a registry model the recipe names (exp_irf, one the registry gained later)
            if not force:
                found = _registry_fit(model, xd, yd, x_unit, y_unit, db and _family(model) == "lines", deadline)
                if found is not None:
                    candidates[model] = found
            continue
        on_power = db and model in LINES
        if model == "double_lorentzian" and not force:   # two lines only where one doesn't tell the curve well, or
            # where the experiment's lines come in pairs (an ODMR doublet: its contrast got one Lorentzian through two
            # lines its parts showed, R² 0.920 against two lines' 0.966, Erik)
            single = max((candidates[m] for m in PEAKS if m in candidates), key=lambda f: f["r2"], default=None)
            if n < 12 or single is None or (single["r2"] >= 0.9 and told(single) and not recipe.doublet):
                continue
            starts = _double_starts(np, single, xd, yd)
        elif model == "step":   # a sharp, a middling and a broad start: a sharp one has no slope to follow
            xc, xs_, yc, ys_ = _scale(xd, yd)
            starts = _step_starts((xd - xc) / xs_, (yd - yc) / ys_)
        elif model in PEAKS and xd.size >= 30 and span < 10 * max(sigma, 1e-300):
            # from the points, and from the curve smoothed, where the curve's whole range is within ten times its noise:
            # a noise spike is then the largest excursion of a wide dip, and a start there fitted the spike (a pulsed
            # ODMR dip wider than its window, Erik)
            data = 10 ** (yd / 10) if on_power else yd
            xc, xs_, yc, ys_ = _scale(xd, data)
            starts = [None, _guess(model, (xd - xc) / xs_,
                                   (_running_median(np, data, max(3, xd.size // 10)) - yc) / ys_)]
        elif model == "oscillation" and not force:   # damped from the start too: from the FFT's weakly damped
            # start alone, a Rabi decaying over the sweep was fitted undamped, 4.83 MHz for 5.00 (Erik, W023)
            xc, xs_, yc, ys_ = _scale(xd, yd)
            g = _guess(model, (xd - xc) / xs_, (yd - yc) / ys_)
            starts = [None] + [g[:4] + [tau] for tau in (1.0, 0.4)]
        else:
            starts = [None]
        best = None
        for i, p0 in enumerate(starts):
            if i and model in PEAKS and best is not None and abs(best["values"][3]) >= 3 * max(step, 1e-300):
                break   # the points' own start found a line wider than a spike: the smoothed one isn't needed
            f = fit(model, xd, yd, p0, deadline, on_power)
            if f and math.isfinite(f["r2"]) and (best is None or f["r2"] > best["r2"]):
                best = f
        if best and model in LINES and xd.size < n:
            # a line is judged against the whole curve's noise, so fitted to every point first: on the decimated
            # copy (each stretch's extremes) it left about twice that noise, and a narrow dip 50σ deep on 16 001
            # points was "no clear dependence". From the decimated fit a line takes a few steps; noise, where none
            # is, would take hundreds (a second a trace)
            best = _refit(model, best, xs_s, ys_s, deadline, REFIT_STEPS)
        if best:
            candidates[model] = best

    def trials(w: float) -> float:
        return max(2.0, reach / max(w, 1e-300))

    def r2_shown(f: Dict[str, Any]) -> float:   # R² on the values as recorded (dB too): comparable across models
        return f.get("r2_db", f["r2"])

    def spacing(c: float, w: float) -> float:
        """The step between points where a line at c, w wide, lies: a segmented sweep's (or a values: list's) fine
        step near the line, not the median of the whole sweep (0 for a curve without steps)."""
        from .fitting import local_step
        return local_step(np, xs_s, c, w) if step else 0.0

    def stands_out(a: float, ea: float, w: float, c: float) -> bool:
        """A peak or dip, not noise: more than one point wide, and its height above what noise reaches somewhere
        along a sweep of this many line widths (look-elsewhere)."""
        if a == 0 or not ea > 0 or (step and w < spacing(c, w)):
            return False
        return abs(a) / ea >= 3 + math.sqrt(2 * math.log(trials(w)))

    def inside(c: float) -> bool:
        """Within the sweep, with a measured point on each side of the one nearest it."""
        return xs_s[0] < c < xs_s[-1] and 1 <= int(np.argmin(np.abs(xs_s - c))) <= n - 2

    def physical(f: Dict[str, Any]) -> bool:
        """A line fitted in linear power has power above zero, or below it by no more than twice its error, as
        fit_run keeps it (a negative background is no line; one unresolved from zero is told in linear values)."""
        return not f.get("on_power") or bool(f.get("physical") and f["values"][0] > -2 * f["errors"][0])

    def near(f: Dict[str, Any]) -> bool:
        """Most of the curve told, and little more than noise left (twice it at most, on the values as recorded):
        a line shape a little off at moderate signal (a resonance in dB, fitted in power)."""
        return f["r2"] >= 0.9 and f.get("rms_db", f["rms"]) <= 2 * sigma

    def peak_ok(f: Optional[Dict[str, Any]]) -> bool:
        """One line inside the sweep that tells the curve: nearly all of it as recorded (a line shape a little off at
        high signal), or with its residuals near the noise. Half a line beside a step, or one across a staircase,
        leaves far more than noise. A line in dB is judged on its dB values too: a Gaussian on 10^(dB/10) held 99 % of
        the power and 83 % of the trace as recorded, its background 5 dB above the wings it missed; a Lorentzian a
        little asymmetric (a Fano q of 20) holds 99 % of the power and 92 % of the dB trace, its Q right to 1 %. Its
        width is weighed after the shape that tells the curve best is chosen (lines(), and wide below)."""
        if not f or not physical(f):
            return False
        b, a, c, w = f["values"]
        good = r2_shown(f) >= 0.98 or (f["r2"] >= 0.98 and r2_shown(f) >= 0.9) or near(f) or \
            (told(f) and r2_shown(f) >= 0.75 and abs(a) > 5 * f["errors"][1])
        # in heavy noise a line that leaves only noise keeps R² low under the right shape: it stands when it beats a
        # flat line by far more than noise would let it (a pulsed ODMR dip 9 % deep on 2 % noise, wider than its window,
        # Δχ² 140 against a flat line, was "noise-limited ... average longer", Erik)
        # (far past what slow wander makes of a bump: 31 points of a correlated temperature log beat flat at p 3e-5)
        beats_flat = told(f) and not f.get("on_power") and _p_flat(f, n, trials(w)) < 1e-8
        if beats_flat and w > reach and f["errors"][2] < 0.1 * reach and inside(c):
            # wider than the window: its depth and width trade off (neither is pinned down), its centre is, and the
            # line is there (told by _wide_line: where, and "widen the sweep")
            return True
        good = good or (beats_flat and abs(a) > 5 * f["errors"][1])
        return good and w > 0 and inside(c) and stands_out(a, f["errors"][1], w, c)

    def double_ok(f: Optional[Dict[str, Any]]) -> bool:
        """Two lines of one kind (two dips or two peaks), each standing out inside the sweep, with a valley between
        them (a tenth of the lower one: else it is one flat-topped line), and better than the best one line by more
        than noise does. In dB, what it leaves near the noise is not enough: a trace's noise of a few dB, ten times
        higher in power at its spikes, made "two peaks 429 kHz apart" of a power sweep's one line."""
        if not f or not physical(f):
            return False
        b, a1, c1, w1, a2, c2, w2 = f["values"]
        e = f["errors"]
        each = all(0 < w <= reach and inside(c) and stands_out(a, ea, w, c)
                   for a, ea, c, w in ((a1, e[1], c1, w1), (a2, e[4], c2, w2)))
        single = max((candidates[m] for m in PEAKS if m in candidates), key=lambda g: g["r2"], default=None)
        better = single is None or _p_more(single, f, n) * trials(min(w1, w2)) < 1e-3   # lines: fitted to every point
        good = r2_shown(f) >= 0.99 or near(f) or (told(f) and not f.get("on_power"))
        return each and (a1 > 0) == (a2 > 0) and _valley(f) >= 0.1 and better and good

    def osc_ok(f: Optional[Dict[str, Any]]) -> bool:
        """At least one cycle, with its turning points well inside the sweep (three, or two where the protocol
        says it oscillates), decaying no faster than a third of a period, and more than noise would make."""
        if not f:
            return False
        b, a, fr, ph, tau = f["values"]
        if not (fr * reach >= 1.0 and a > 4 * f["errors"][1] and tau > 0.3 / max(fr, 1e-300)):
            return False
        quality = f["r2"] >= 0.8 or adequate(f, sigma, len(yd))
        return quality and _p_flat(f, len(yd), len(yd) / 4) < 1e-3 and \
            _turns(f, sigma) >= (2 if expect == "oscillation" else 3)

    def expo_ok(f: Optional[Dict[str, Any]]) -> bool:
        """A decay whose time the points pin down: longer than half a step, and known to better than a third."""
        if not f:
            return False
        b, a, tau = f["values"]
        known = tau > 3 * f["errors"][2] and abs(a) > 5 * f["errors"][1] and (not step or tau >= 0.5 * step)
        good = f["r2"] >= 0.98 or adequate(f, sigma, len(yd)) or (expect == "decay" and f["r2"] >= 0.9)
        return known and good and (not lin or f["r2"] > lin["r2"] + 0.01)

    def step_ok(f: Optional[Dict[str, Any]]) -> bool:
        """A step: its change stands out, its rise (10 % to 90 %) lies inside the sweep with points on both levels and
        takes at most half of it (a broader one is a curve), and the fit leaves only noise behind."""
        if not f:
            return False
        b, a, c, w = f["values"]
        rise = RISE * w
        k = int(np.argmin(np.abs(xs_s - c)))
        return abs(a) > 5 * f["errors"][1] and abs(a) > 5 * sigma and 3 <= k <= n - 4 and rise <= reach / 2 and \
            xs_s[0] + rise / 2 <= c <= xs_s[-1] - rise / 2 and (told(f) or f["r2"] >= 0.995)

    def quad_ok(q: Optional[Dict[str, Any]]) -> bool:
        """A bend a straight line misses: the parabola leaves only noise behind, and its curvature stands out."""
        return bool(q) and abs(q["values"][2]) > 5 * q["errors"][2] and (q["r2"] >= 0.99 or adequate(q)) and \
            not (lin and adequate(lin) and not missed and not bends(q))

    def lines() -> Optional[Dict[str, Any]]:
        """The line shape that tells the curve best (a Gaussian fits a broad Lorentzian narrower, never instead of
        it), or two lines."""
        best = max((candidates[m] for m in PEAKS if m in candidates and physical(candidates[m])),
                   key=lambda f: f["r2"], default=None)
        double = candidates.get("double_lorentzian")
        return double if double_ok(double) else best if peak_ok(best) else None

    def recorded(f: Dict[str, Any]) -> bool:
        """A line fitted on linear power that holds on the values as recorded (an F test on its R² there): its σ
        comes from the power's noise, ten times higher at a dB trace's spikes, and a 5 dB noise's fit was "a possible
        peak (19.8σ, but it holds only 0% of the curve's variation)"."""
        return not f.get("on_power") or _p_flat(dict(f, r2=r2_shown(f)), n, trials(f["values"][3])) <= 1e-3

    def possible() -> str:
        """The strongest line short of standing out (4σ and more): worth a longer look, though not a finding."""
        weak = [(abs(f["values"][1]) / f["errors"][1], f) for f in (candidates.get(m) for m in PEAKS)
                if f and f["errors"][1] > 0 and inside(f["values"][2]) and
                (not step or f["values"][3] >= spacing(f["values"][2], f["values"][3])) and f["values"][3] <= reach
                and recorded(f)]
        z, f = max(weak, key=lambda zf: zf[0], default=(0.0, None))
        osc = candidates.get("oscillation")
        if expect == "oscillation" and osc and osc["errors"][1] > 0 and osc["values"][1] >= 3 * osc["errors"][1] \
                and osc["values"][2] * reach >= 1 and _turns(osc, sigma) >= 2:   # what the protocol looks for
            return "a possible oscillation at %s (%.1fσ): average longer to tell" % (
                _fmt_pm(osc["values"][2], osc["errors"][2], "Hz" if timed else _per("", x_unit)),
                osc["values"][1] / osc["errors"][1])
        if f is None or z < 4:
            return ""
        reach_z = 3 + math.sqrt(2 * math.log(trials(f["values"][3])))
        digits = 1 if "%.1f" % z != "%.1f" % reach_z else 2   # (never "5.1σ, short of the 5.1σ")
        why = "short of the %.*fσ noise alone reaches somewhere along this sweep" % (digits, reach_z) \
            if z < reach_z else "but it holds only %.0f%% of the curve's variation" % max(0.0, 100 * r2_shown(f))
        return "a possible %s at %s = %s (%.*fσ, %s): average longer, or sweep finer around it, to tell" % (
            "peak" if f["values"][1] > 0 else "dip", x_name, _fmt_pm(f["values"][2], f["errors"][2], x_unit), digits,
            z, why)

    def unfollowed() -> Optional[Dict[str, Any]]:
        """The line closest to telling the curve, among those no shape tried tells well enough to fit but that stand
        out (by more than noise reaches along the sweep, and on the values as recorded) and tell most of it: a line,
        whose shape is either none tried (what it leaves is more than twice the noise: the test lab's resonance, a
        Lorentzian in dB; an ODMR dip flattened where its two lines saturate) or hidden by the noise. Never
        "noise-limited" or "steady": a 240σ resonance was, with "average longer", and a 39σ dip "steady". Most of it
        on the values fitted (the power) is enough where the trace reaches far past its noise: a 20 dB Fano line on
        0.05 dB, its closest Lorentzian 37 % of the dB trace, was "noise-limited (0.048 dB rms)"."""
        clear = float(np.ptp(ys_s)) > 20 * sigma
        found = [f for f in (candidates.get(m) for m in PEAKS) if f and physical(f) and f["errors"][1] > 0 and
                 inside(f["values"][2]) and 0 < f["values"][3] <= reach and recorded(f) and
                 stands_out(f["values"][1], f["errors"][1], f["values"][3], f["values"][2]) and
                 (r2_shown(f) >= 0.5 or (clear and f["r2"] >= 0.5))]
        return max(found, key=r2_shown, default=None)

    def beats_line(m: str, f: Optional[Dict[str, Any]]) -> bool:
        """A richer shape that tells most of the curve (R² 0.5 or more, on the values as recorded), takes out of
        the line's residuals a part of a quarter of the noise or more (rms), leaves residuals that don't run in long
        stretches (the F test holds for noise independent from point to point), and beats the line by more than
        noise alone would let it (an F test of the two fits, strict for each place the shape could be and each shape
        tried). A few points make their noise out of the curve's own bend, and a line then passes for noise: six
        points rising to a peak at 1.6 V and falling read as "linear ... no problems found" at R² 0.71. A long
        steady trace's slow wander (1/f noise, a random walk, a drift's) beats a line by an F test too, but it
        tells little of the trace, lies far below its noise or leaves residuals that run: that stays steady or a
        line (the review of the fixes: 1200 points "relaxed exponentially" at R² 0.150)."""
        if not f or m == "linear" or not math.isfinite(r2_shown(f)) or r2_shown(f) < 0.5:
            return False
        if math.sqrt(max(lin["rms"] ** 2 - f.get("rms_db", f["rms"]) ** 2, 0.0)) < 0.25 * sigma:
            return False
        if _runs_z(ys_s - _fit_at(f, xs_s)) < -3:   # what it leaves still runs: noise that isn't independent
            return False
        width = abs(f["values"][3]) if m in LINES + ("step",) else 0.0
        look = n / 4 if m == "oscillation" else trials(width) if width else 1.0
        return _p_more(lin, dict(f, r2=r2_shown(f)), n) * look * len(candidates) < 1e-5

    def unfounded(f: Dict[str, Any]) -> Tuple[str, str]:
        """Why a shape the person chose (force) is no result on these points: (what kind of reason, in words), ("",
        "") when it is one. The kind says what would help: "noise" (more averaging), "beyond" (a longer sweep) or
        "model" (another shape). A line that follows a single point (a noise spike's "Q of 9.5e5" and "under-resolved:
        use a step ≤ 838 Hz"), or whose power goes below zero by more than twice its error; a decay whose 1/e scale
        lies far beyond the sweep; a shape a flat line fits about as well (a noise-limited row's center "shifting" 251
        kHz, a pump-probe trace's "exponential" at R² 0.000, "resolved"), or whose own numbers the points leave
        undetermined (a width, a time, a place: as fitting's FAILED). A low R² alone is no reason: noisy points keep it
        low under the right model (a T1 at R² 0.30 with τ = 20.5 ± 5.4 µs, a Lorentzian's 962 ± 60 mV line at R²
        0.32)."""
        m, v, e = f["model"], f["values"], f["errors"]
        lines = [(v[2], e[2], v[3], e[3])] if m in PEAKS else \
            [(v[2], e[2], v[3], e[3]), (v[5], e[5], v[6], e[6])] if m == "double_lorentzian" else []
        thin = [(c, w) for c, _, w, _ in lines if step and w < spacing(c, w)]
        if thin:   # narrower than the step between the points where it lies (a segmented sweep's fine one there)
            c, w = min(thin, key=lambda cw: cw[1])
            return "noise", "the fit follows a single point (FWHM %s, under the %s step there)" % (
                si(w, x_unit), si(spacing(c, w), x_unit))
        spiky = spiky_power(xs_s, ys_s, x_unit, y_unit, sigma) if f.get("on_power") else ""
        if spiky:   # a forced Lorentzian on a 5 dB row was "Q ≈ 5997 ± 499 ... no problems found" (Priya)
            return "noise", spiky
        if m in LINES and not physical(f):
            return "model", "its power fits below zero by more than twice its error"
        # a rise before the decay first: a fit from the sweep's start can't follow it, whatever scale it ran off to
        # (a pump-probe trace's "1/e scale over 10^21 times the sweep: no decay is measured", Kenji, W036)
        turn = _rises_first(np, ys_s, v[1] or float(ys_s.max() - ys_s[0]), sigma) if m == "exponential" else None
        if m == "exponential" and v[2] > 10 * reach and turn is None:   # a straight line, bent a hair (by 1/e over
            # "9.4e+06 Gs" of ps)
            ratio = v[2] / reach
            times = "%.0f times" % ratio if ratio < 1e3 else "over 10^%d times" % int(math.floor(math.log10(ratio)))
            return "beyond", "its 1/e scale is %s the %s sweep: no decay is measured" % (times, si(reach, x_unit))
        if turn is not None:   # a pump-probe trace's "1/e over 3.47 mm" for 1.27, and "the sweep covers only 2.3 τ"
            return "model", "%s %s to %s at %s = %s before it decays, and an exponential from the sweep's start " \
                            "can't follow that: fit the decay from there on (fit_run exponential with x_range), or " \
                            "with the instrument's response (fit_run exp_irf)" % (
                                y_name, "rises" if v[1] > 0 else "falls", si(float(ys_s[turn]), y_unit), x_name,
                                si(float(xs_s[turn]), x_unit))
        widths = [w for _, _, w, _ in lines]
        look = n / 4 if m == "oscillation" else trials(min(widths)) if widths else \
            trials(v[3]) if m == "step" else 1.0
        p = _p_flat(dict(f, r2=r2_shown(f)), n, look)
        if p > 1e-3:
            from .fitting import systematic_misfit
            with np.errstate(all="ignore"):
                rest = ys_s - np.asarray(_fit_at(f, xs_s), dtype=float)
            misfit = systematic_misfit(np, xs_s, ys_s, rest, None, y_unit)
            if misfit:   # the points vary and the shape misses them: never "noise" (fitting's one rule)
                return "model", "the %s doesn't follow these points: %s" % (_noun(m).split(" ", 1)[-1], misfit)
            return "noise", "a flat line fits these points about as well (p = %.2g, above Kelvin's 1-in-1000 " \
                            "threshold)" % p
        if r2_shown(f) < 0.5:   # little of the curve told: noise, or a shape that misses it (a rise, then a decay)
            with np.errstate(all="ignore"):
                rest = ys_s - _fit_at(f, xs_s)
            if _runs_z(rest[np.isfinite(rest)]) < -3:
                return "model", "what it leaves runs in long stretches, so the shape misses the curve (R² %.3f)" \
                    % r2_shown(f)
        # what the shape is for: (its name, value, error, unit, a place along x)
        must = [("center", c, ec, x_unit, True) for c, ec, _, _ in lines] + \
            [("FWHM", w, ew, x_unit, False) for _, _, w, ew in lines]
        if m == "exponential":
            must.append(("time constant" if timed else "1/e scale", v[2], e[2], x_unit, False))
        elif m == "oscillation":
            must.append(("frequency", v[2], e[2], "Hz" if timed else _per("", x_unit), False))
        elif m == "step":
            must.append(("midpoint", v[2], e[2], x_unit, True))
        for name, value, err, unit, place in must:
            if not (err <= (reach if place else abs(value))):   # (an error of NaN too)
                if m == "exponential" and value > reach / 2:   # a T1 of 3 ms swept to 100 µs: more averaging won't
                    return "beyond", "its %s (%s) is not determined by the points: the decay outlasts the %s " \
                                     "sweep" % (name, _fmt_pm(value, err, unit), si(reach, x_unit))
                return "noise", "its %s is not determined by the points (%s)" % (name, _fmt_pm(value, err, unit))
        return "", ""

    # only on a curve whose shapes were fitted to every point (a longer one's are fitted to a decimated copy)
    missed = bool(lin) and force is None and xd.size == n and lin["r2"] < 0.98 and \
        any(beats_line(m, f) for m, f in candidates.items())

    def admissible(m: str, f: Optional[Dict[str, Any]]) -> bool:
        """A candidate that passes its own checks: what it is for stands out and is pinned down, as above; a registry
        model's fit didn't fail (fitting._failed), beats a flat line by more than noise (its p_flat) and tells the
        curve as recorded."""
        if not f:
            return False
        if f.get("registry"):
            r = f["_result"]
            p = r.get("p_flat")
            return not r.get("failed") and physical(f) and (p is None or p <= 1e-3) and r2_shown(f) >= 0.5 and \
                (told(f) or r2_shown(f) >= 0.98)
        return {"lorentzian": peak_ok, "gaussian": peak_ok, "double_lorentzian": double_ok, "oscillation": osc_ok,
                "exponential": expo_ok, "step": step_ok}.get(m, lambda g: False)(f)

    def aicc(f: Dict[str, Any]) -> float:
        """The corrected Akaike criterion of a fit on every point, on the values as recorded (dB too): lower is
        better, and a model with more parameters pays for them."""
        with np.errstate(all="ignore"):
            rest = ys_s - np.asarray(_fit_at(f, xs_s), dtype=float)
        k, m = len(f["values"]), int(rest.size)
        if not np.all(np.isfinite(rest)) or m <= k + 1:
            return math.inf
        rss = float((rest * rest).sum())
        return m * math.log(max(rss, 1e-300) / m) + 2 * k + 2.0 * k * (k + 1) / (m - k - 1)

    def weigh(chosen: Optional[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], float]:
        """The candidates that pass their own checks, by AICc (the experiment's expected shape against its own kind
        alone: a Rabi's cosine is never weighed against a dip): (the one that wins, a rival within AMBIGUOUS_AICC of
        it, their difference). Of two shapes one of which is the other with more (two lines for one, a decay with
        the instrument's response), the simpler stands unless the richer wins clearly; two of a kind as rich as each
        other (a Lorentzian and a Gaussian) within the margin are ambiguous. A straight line chosen has passed its own
        weighing against a parabola (bends) and is not weighed again; a parabola is weighed like any shape."""
        from .analysis_recipes import AMBIGUOUS_AICC
        if force or models is not None or (chosen is not None and chosen["model"] == "linear"):
            return chosen, None, math.inf
        if chosen is not None and chosen["model"] in PEAKS and chosen["values"][3] > reach:
            return chosen, None, math.inf   # a line wider than the sweep is told by its centre alone (_wide_line)
        pool = [(m, f) for m, f in candidates.items() if m not in ("linear", "quadratic") and admissible(m, f)
                and (not expect or _family(m) == expect)]
        # a parabola that passes its own checks is weighed too: an exponential through 9 points of a curving R(T) was
        # "falls exponentially ... toward 173 Ω" where a parabola tells them as well. A parabola chosen for a broad
        # top (over a line wider than half the sweep) is weighed against no line, only against a decay or a step
        if chosen is not None and chosen["model"] == "quadratic":
            pool = [(m, f) for m, f in pool if _family(m) != "lines"]
        if not expect and quad_ok(quad) and not any(f is quad for _, f in pool):
            pool.append(("quadratic", quad))
        if chosen is not None and not any(f is chosen for _, f in pool):
            pool.append((chosen["model"], chosen))
        scored = sorted(((aicc(f), m, f) for m, f in pool), key=lambda t: t[0])
        scored = [t for t in scored if math.isfinite(t[0])]
        if not scored:
            return chosen, None, math.inf
        best = scored[0]
        for t in scored[1:]:   # the simpler of two nested shapes within the margin
            if t[0] - best[0] > AMBIGUOUS_AICC:
                break
            if _family(t[1]) == _family(best[1]) and len(t[2]["values"]) < len(best[2]["values"]):
                best = t
        close = [t for t in scored if t[2] is not best[2] and abs(t[0] - best[0]) <= AMBIGUOUS_AICC and
                 not (_family(t[1]) == _family(best[1]) and len(t[2]["values"]) != len(best[2]["values"]))]
        if close:
            return best[2], close[0][2], abs(close[0][0] - best[0])
        return best[2], None, math.inf

    osc, expo = candidates.get("oscillation"), candidates.get("exponential")
    chosen = None
    if force:
        chosen = candidates.get(force)
    elif expect == "oscillation" and osc_ok(osc):   # what the protocol looks for comes first
        chosen = osc
    elif expect == "decay" and expo_ok(expo):
        chosen = expo
    elif level and not missed:
        chosen = lines()
        if chosen is None and not any(f.get("registry") and _family(m) == "lines" and admissible(m, f)
                                      for m, f in candidates.items()):
            return constant(*noisiness(), maybe=possible())
    elif straight() and (lin["r2"] >= 0.995 or adequate(lin) and not missed):
        chosen = lin
    if chosen is None and not force:
        line = lines()
        shown = r2_shown(line) if line else 0.0
        stepped = candidates.get("step")
        if step_ok(stepped) and (line is None or r2_shown(stepped) >= shown):
            chosen = stepped   # a step, not half a line beside it (or two)
        elif line is not None and (told(line) or not osc_ok(osc) or osc["r2"] <= shown + 0.03):
            chosen = line   # one extremum fitted well is a peak, not a cycle of a cosine
        elif osc_ok(osc) and osc["r2"] > max(shown, expo["r2"] if expo else 0.0) + 0.03:
            chosen = osc
        if chosen is not None and chosen["model"] in PEAKS and chosen["values"][3] > reach / 2 and quad_ok(quad):
            chosen = quad   # a broad top a parabola tells as well: the simpler shape
        if chosen is None and expo_ok(expo):
            chosen = expo
        if chosen is None and quad_ok(quad):
            chosen = quad
        if chosen is None and lin and lin["r2"] >= 0.9:
            chosen = lin
            if lin["r2"] < 0.98 or not straight():   # (what it leaves runs, or a parabola beats it: no clean line)
                out["flags"].append("%s deviates from a straight line beyond the noise (R² %.3f): look for curvature, "
                                    "steps or settling transients" % (y_name, lin["r2"]))

    # the shapes that pass their own checks, weighed by AICc: the first that passed once won, and a resonator got a
    # Gaussian's Q, a doublet one Lorentzian (Priya, Erik)
    chosen, rival, delta = weigh(chosen)
    if rival is not None:
        return _ambiguous(out, res, chosen, rival, delta, xs_s, ys_s, x_name, y_name, x_unit, y_unit, sigma)

    if expect == "oscillation" and not force and chosen is not None and chosen["model"] in ("quadratic",) + PEAKS:
        # a protocol's oscillation with too few turns to fit: its first turn, never a parabola or a dip (a Rabi to
        # 400 ns "rises quadratically on both sides of a minimum at 204 ns ... see how its curvature changes")
        turn, eturn = (chosen["values"][0], chosen["errors"][0]) if chosen["model"] == "quadratic" else \
            (chosen["values"][2], chosen["errors"][2])
        what = "π time" if protocol == "rabi" else "half period"
        top = float(xs_s[-1])
        out["kind"] = "structured"
        # a turn only well inside the sweep (a step and twice its error from either end), whose 3× reaches past its
        # end: a vertex outside the sweep or at its start (where the cosine starts at its top) is none, and a Rabi
        # swept to 120 ns was asked to "extend" tau to 167 ns from one at -56 ns
        margin = max(step, 2 * eturn) if math.isfinite(eturn) else math.inf
        if xs_s[0] + margin < turn < top - margin and 3 * turn > top:
            out["summary"] = "%s turns at %s = %s, but less than ~1.5 periods of the %s oscillation lie in the " \
                             "sweep: too few to fit" % (y_name, x_name, _fmt_pm(turn, eturn, x_unit), protocol)
            res("turn at " + x_name, turn, eturn, x_unit)
            out["flags"].append("less than ~1.5 periods lie in the sweep: extend %s to at least 3× the apparent %s "
                                "(to ~%s)" % (x_name, what, si(3 * turn, x_unit)))
        else:
            out["summary"] = "%s doesn't turn inside the sweep (%s up to %s): less than ~1.5 periods of the %s " \
                             "oscillation lie in it, too few to fit" % (y_name, x_name, si(top, x_unit), protocol)
            out["flags"].append("less than ~1.5 periods lie in the sweep: extend %s to at least 3× the sweep's end "
                                "(to ~%s): its first turn lies beyond it" % (x_name, si(3 * top, x_unit)))
        return out

    best_peak = max((candidates[m] for m in PEAKS if m in candidates), key=lambda f: f["r2"], default=None)
    if chosen is None and best_peak and step and \
            best_peak["values"][3] < spacing(best_peak["values"][2], best_peak["values"][3]) and \
            inside(best_peak["values"][2]) and _height(best_peak) > 5 * max(sigma, 1e-300):
        # one point apart from the rest: a glitch, or a feature narrower than the step (not a fitted peak). In a
        # resonance's trace, one far above any noise is the line itself, narrower than the step: never a "glitch" beside
        # "noise-limited" (Aisha's 7 GHz survey: the 4 GHz line's one point, 40σ up, W061)
        k = int(np.argmax(np.abs(ys_s - np.median(ys_s))))
        if resonance and force is None and sigma > 0 and abs(float(ys_s[k] - np.median(ys_s))) >= LINE_Z * sigma and \
                0 < k < n - 1:
            return _narrow_line(out, res, xs_s, ys_s, k, x_name, y_name, x_unit, y_unit, sigma, expect == "lines")
        out["flags"].append("one point stands out: %s = %s at %s = %s, narrower than the step %s (a glitch, or a "
                            "feature finer than the sweep: refine around it to tell)"
                            % (y_name, si(float(ys_s[k]), y_unit), x_name, si(float(xs_s[k]), x_unit),
                               si(spacing(best_peak["values"][2], best_peak["values"][3]), x_unit)))

    if chosen is None and force is None and lin and abs(lin["values"][1]) < 3 * lin["errors"][1] and not resonance \
            and max(f["r2"] for m, f in candidates.items() if m not in ("double_lorentzian", "step")) < 0.75:
        # slow fluctuations (correlated noise) around a constant: no model explains them well (a resonance's own
        # line is no such wander: its "noise" was the trace's spread, 8.9 dB rms of a 5 dB noise around a 25 dB line)
        constant(float(ys_s.std(ddof=1)), "about the mean", possible())
        mid, spread = float(np.median(ys_s)), _mad_sigma(ys_s)
        k = int(np.argmax(np.abs(ys_s - mid)))
        if spread > 0 and abs(float(ys_s[k]) - mid) > 5 * spread:
            out["flags"].append("one excursion to %s at %s = %s (%.0f× the typical spread)"
                                % (si(float(ys_s[k]), y_unit), x_name, si(float(xs_s[k]), x_unit),
                                   abs(float(ys_s[k]) - mid) / spread))
        return out

    if chosen is None and force is None and models is None and not tail and not cut and n >= 8:
        # a decay whose fast part is over by the second point (photoluminescence at time zero): that first point
        # is kept and said, and the slow part told from the rest
        rest = ys_s[1:]
        spread, noise = float(np.ptp(rest)), noise_estimate(rest)
        if abs(ys_s[0] - (2 * rest[0] - rest[1])) > 10 * max(noise, 0.02 * spread, 1e-300) and \
                abs(ys_s[0] - float(np.median(rest))) > 3 * max(spread, noise, 1e-300):
            slow = analyze_curve(xs_s[1:], rest, x_name, y_name, x_unit, y_unit, None, deadline, protocol, None, True,
                                 recipe=recipe)
            if slow["kind"] == "relaxation":
                falls = bool(ys_s[0] > rest[0])
                slow["summary"] = "%s %s from %s at %s = %s to %s within one step (%s), then %s" % (
                    y_name, "drops" if falls else "rises", si(float(ys_s[0]), y_unit), x_name,
                    si(float(xs_s[0]), x_unit), si(float(rest[0]), y_unit), si(step, x_unit),
                    slow["summary"][len(y_name) + 1:])
                slow["results"].insert(0, {"name": "first point", "value": si(float(ys_s[0]), y_unit),
                                           **_numeric(float(ys_s[0]), None, y_unit)})
                slow["flags"].append("part of the %s is faster than the %s step: a finer step near %s = %s "
                                     "would show it" % ("decay" if falls else "rise", si(step, x_unit), x_name,
                                                        si(float(xs_s[0]), x_unit)))
                return slow

    if chosen is None and force in MODELS:   # the shape asked for found no fit at all: said, never the curve's extremes
        out["kind"] = "no fit"
        out["limited"] = "model"
        out["why"] = "the fit found no %s in these points (it did not converge)" % force
        out["summary"] = "%s: %s" % (y_name, out["why"])
        res("noise (rms, point to point)", sigma, None, y_unit)
        return out
    if chosen is None:
        diffs = np.diff(ys_s)
        up = float((diffs > 0).sum()) / max(1, diffs.size)
        k_max, k_min = int(np.argmax(ys_s)), int(np.argmin(ys_s))
        if resonance and force is None and 0.15 < up < 0.85:
            # a resonance whose line isn't found in noise this large: noise-limited, its possible line said, never
            # the noise's own extremes (a power sweep's -40 dBm row: "max -11.53 dB at 4 GHz, min -38.07 dB at
            # 4.002 GHz"); a line that stands out but that no shape tried follows is said where it is instead
            rough = unfollowed()
            if rough is not None:
                return _unfollowed(out, res, rough, order, ys_s, x_name, y_name, x_unit, y_unit, sigma,
                                   expect == "lines")
            # one far above its noise that every shape tried fits only with its power below zero (a line that is a
            # Lorentzian in dB): where its extreme is, from the points, never "noise-limited" (25 dB on 0.22 dB
            # was, once its Gaussian was ruled out)
            found = _extreme_line(np, xs_s, ys_s, sigma, step)
            if found is not None:
                return _no_shape(out, res, found, order, x_name, y_name, x_unit, y_unit, sigma, expect == "lines",
                                 bool(db), width=_half_power(np, xs_s, ys_s, sigma, found[0])
                                 if db and x_unit == "Hz" and expect != "lines" else None)
            if flank():
                return out
            constant(*noisiness(), maybe=possible() or "no line stands out of the noise (%s rms): average "
                     "longer to find one" % si(sigma, y_unit))
            out["summary"] = "%s is noise-limited (%s rms): no line clear enough of it to fit" % (y_name,
                                                                                               si(sigma, y_unit))
            return out
        growing()   # (its extremes may be the noisy end's noise: Erik's T1 "max 1.044 at 2.087 ms")
        if up >= 0.85 or up <= 0.15:
            out["kind"] = "monotonic"
            out["summary"] = "%s %s monotonically from %s to %s over %s %s to %s" % (
                y_name, "rises" if up >= 0.85 else "falls", si(float(ys_s[0]), y_unit), si(float(ys_s[-1]), y_unit),
                x_name, si(float(xs_s[0]), x_unit), si(float(xs_s[-1]), x_unit))
        else:
            out["kind"] = "structured"
            out["summary"] = "%s varies non-monotonically: max %s at %s = %s, min %s at %s = %s" % (
                y_name, si(float(ys_s[k_max]), y_unit), x_name, si(float(xs_s[k_max]), x_unit),
                si(float(ys_s[k_min]), y_unit), x_name, si(float(xs_s[k_min]), x_unit))
        res("maximum", float(ys_s[k_max]), None, y_unit)
        res("at " + x_name, float(xs_s[k_max]), None, x_unit)
        res("minimum", float(ys_s[k_min]), None, y_unit)
        res("at " + x_name, float(xs_s[k_min]), None, x_unit)
        k_ext = int(np.argmax(np.abs(ys_s - np.median(ys_s))))
        if k_ext in (0, n - 1) and abs(float(ys_s[k_ext]) - float(np.median(ys_s))) > 5 * max(sigma, 1e-300):
            out["flags"].append("the largest change is at the edge of the sweep; the feature may extend beyond %s"
                                % si(float(xs_s[k_ext]), x_unit))
        return out

    on_power = bool(chosen.get("on_power"))
    if xd.size < n and chosen["model"] not in ("linear", "quadratic") and not chosen.get("registry"):
        chosen = _refit(chosen["model"], chosen, xs_s, ys_s, deadline)   # fitted to every point now
    fit_y = chosen["curve"]["y"]
    if on_power:   # the model drawn in the curve's own dB
        fit_y = [10 * math.log10(v) if v > 0 else None for v in fit_y]
    out["fit"] = {"model": chosen["model"], "r2": chosen["r2"], "x": chosen["curve"]["x"], "y": fit_y}
    cause, why = unfounded(chosen) if force in MODELS else ("", "")
    if why:   # drawn, as asked for, but no result: never a row's numbers, a trend's or the run's
        out["kind"] = "no fit"
        out["limited"] = cause   # what would help: more averaging, a longer sweep, another shape (_trend says)
        out["why"] = why         # said beside the row wherever it is listed: a bare [no fit] said nothing (Priya)
        out["summary"] = "%s: the %s fit doesn't describe these data: %s" % (y_name, force, why)
        res("noise (rms, point to point)", sigma, None, y_unit)
        return out
    v, e = chosen["values"], chosen["errors"]
    if chosen.get("registry"):
        _registry_said(out, res, chosen, x_name, y_name, x_unit, y_unit)
    elif chosen["model"] == "linear":
        out["kind"] = "linear"
        growing(ys_s - _fit_at(chosen, xs_s))   # (Erik's echo: a line at R² 0.16, its counts falling 20-fold)
        if quad and n < 7 and abs(quad["values"][2]) > 5 * quad["errors"][2] and force is None:
            # too few points to weigh a parabola against the line: said, never a clean line
            out["flags"].append("with %d points a line and a parabola can't be told apart (a parabola's curvature "
                                "stands at %.0fσ): take more points to tell" % (
                                    n, abs(quad["values"][2]) / quad["errors"][2]))
        slope_unit = _per(y_unit, x_unit)
        out["summary"] = "%s is linear in %s: slope %s (R² %.4f)" % (
            y_name, x_name, (_fmt_pm(v[1], e[1], "") + " " + slope_unit).strip(), chosen["r2"])
        res("slope", v[1], e[1], "")
        out["results"][-1]["value"] = (out["results"][-1]["value"] + " " + slope_unit).strip()
        out["results"][-1]["unit"] = slope_unit
        res("intercept", v[0], e[0], y_unit)
        out["params"] = {"slope": [v[1], e[1], slope_unit], "intercept": [v[0], e[0], y_unit]}
        if x_unit == "V" and y_unit == "A" and v[1] != 0:
            r, re = 1 / v[1], e[1] / v[1] ** 2
            res("resistance (1/slope)", r, re, "Ω")
            out["summary"] += "; R = %s" % _fmt_pm(r, re, "Ω")
        elif x_unit == "A" and y_unit == "V":
            res("resistance (slope)", v[1], e[1], "Ω")
            out["summary"] += "; R = %s" % _fmt_pm(v[1], e[1], "Ω")
    elif chosen["model"] == "quadratic":
        _bend(out, res, chosen, xs_s, ys_s, x_name, y_name, x_unit, y_unit, sigma)
    elif chosen["model"] == "step":
        _step_said(out, res, chosen, step, x_name, y_name, x_unit, y_unit)
    elif chosen["model"] in PEAKS and chosen["values"][3] > reach:   # its width would come from the shape assumed
        _wide_line(out, res, chosen, ys_s, x_name, y_name, x_unit, y_unit, reach, expect != "lines")
    elif chosen["model"] in PEAKS:
        b, a, c, w = v
        eb, ea, ec, ew = e
        here = spacing(c, w)
        if here and w < 2 * here and ec < here / 2:
            # under two steps across, where it lies depends on the shape assumed: within half a step, never the fit's
            # own error (a Gaussian on 2 V steps put a 1.500 V peak at 1.708 ± 0.051 V, Tomás's coarse map)
            ec = here / 2
        if here and w < 4 * here and ew < here / 2:
            # an under-resolved width is the shape's between the points as much as theirs: its error (and Q's) within
            # half a step, never the fit's alone (a wide sweep's "Q 6806 ± 16" was 25 % above the resolved 5400, Aisha)
            ew = here / 2
        out["kind"] = "peak" if a > 0 else "dip"
        width = "FWHM of the linear power" if on_power else "FWHM"
        out["summary"] = "%s has a %s at %s = %s (%s %s; %s fit%s, R² %.3f)" % (
            y_name, out["kind"], x_name, _fmt_pm(c, ec, x_unit), width, _fmt_pm(w, ew, x_unit), chosen["model"],
            " on 10^(dB/10)" if on_power else "", chosen["r2"])
        res("center", c, ec, x_unit)
        res(width, w, ew, x_unit)
        if on_power and b > 0:
            level_db = 10 * math.log10(b)
            edge = (b + a) / b
            if edge > 0:
                change = 10 * math.log10(edge)
                res("height" if a > 0 else "depth", abs(change), abs(10 / math.log(10) * ea / (b + a)), "dB")
            res("background", level_db, 10 / math.log(10) * eb / b, y_unit)
            out["params"] = {"center": [c, ec, x_unit], width: [w, ew, x_unit], "background": [level_db, None, y_unit]}
        else:   # (a line in dB on a background below zero, forced or unresolved from zero: its values stay linear)
            unit = "" if on_power else y_unit
            res("height" if a > 0 else "depth", abs(a), ea, unit)
            res("background", b, eb, unit)
            out["params"] = {"center": [c, ec, x_unit], "FWHM": [w, ew, x_unit],
                             ("height" if a > 0 else "depth"): [abs(a), ea, unit], "background": [b, eb, unit]}
        # its background beyond every point (above all of a dip's, below all of a peak's) by more than noise: taken
        # from the shape assumed past the window, so its depth and contrast are too (Erik's CW ODMR: 14.5 % on a
        # background of 1.044 where no point passed 0.99, the line wider than half the window; W014, W020)
        # (a Lorentzian that tells its points puts its background past them by its own long wings, as it should: one
        # that misses its points (a saturated, flat-bottomed dip) is extrapolated on a shape it isn't, and so is an
        # ODMR line under ~2 FWHM of window, whose power-broadened, saturated shape no Lorentzian holds past the window)
        outside = (b - float(ys_s.max())) if a < 0 else (float(ys_s.min()) - b)
        rim = max(2, n // 10)
        edges = [float(np.median(ys_s[:rim])), float(np.median(ys_s[-rim:]))]
        level = max(edges) if a < 0 else min(edges)
        misses = not on_power and sigma > 0 and chosen["rms"] > 1.5 * sigma and \
            _runs_z(ys_s - _fit_at(chosen, xs_s)) < -3
        extrapolated = not on_power and outside > 2 * max(sigma, eb) and (misses or (expect == "lines" and
                                                                                    2 * w > reach))
        if extrapolated:
            out["no_contrast"] = True
            out["flags"].append(
                "the fitted background (%s) lies %s every point: %s, so its depth%s rest on the shape assumed past the "
                "window; widen the sweep%s" % (
                    si(b, y_unit), "above" if a < 0 else "below",
                    "the window (%s) is narrower than about 2 FWHM (%s)" % (si(reach, x_unit), si(w, x_unit))
                    if 2 * w > reach else "the line's wings are not reached",
                    " and contrast" if expect == "lines" else " and width",
                    " (or lower the microwave power, which broadens the line)" if expect == "lines" else ""))
        if expect == "lines" and b and not on_power and extrapolated and level:
            # against the window's own edges: a lower bound on the contrast, from the points alone
            low = float(ys_s.min()) if a < 0 else float(ys_s.max())
            share, eshare = abs(level - low) / abs(level), 1.2533 * sigma / math.sqrt(rim) / abs(level) * math.sqrt(2)
            res("contrast (at least, against the window's edges)", 100 * share, 100 * eshare, "%")
            out["summary"] += ", contrast at least %s against the window's edges (the fit's %.1f %% rests on a " \
                              "background extrapolated past every point)" % (
                                  _fmt_pm(100 * share, 100 * eshare, "%"), 100 * abs(a) / abs(b))
            out["params"]["contrast"] = [100 * share, 100 * eshare, "%"]
        elif expect == "lines" and b and not on_power:   # an ODMR line: its width and contrast, not a resonator's Q
            share, eshare = abs(a) / abs(b), abs(a / b) * math.hypot(ea / a if a else 0.0, eb / b)
            res("contrast", 100 * share, 100 * eshare, "%")
            out["summary"] += ", contrast %s" % _fmt_pm(100 * share, 100 * eshare, "%")
            out["params"]["contrast"] = [100 * share, 100 * eshare, "%"]
        elif x_unit == "Hz" and w > 0 and not misses:   # (a shape that misses the line has no Q of its own)
            q = c / w
            qe = q * math.sqrt((ec / c) ** 2 + (ew / w) ** 2) if c else None
            res("Q loaded (center/FWHM of the linear power)" if on_power else "Q (center/FWHM)", q, qe, "")
            out["summary"] += ", Q ≈ %s" % _fmt_pm(q, qe, "")
            out["params"]["Q"] = [q, qe, ""]
        elif db and not on_power:
            out["flags"].append("the width was fitted on dB values: it is the width of the dB curve, not a linewidth")
        if misses:
            # what it leaves runs in long stretches: the shape misses the line (a flat-bottomed dip, two lines, or one
            # saturated by its drive), and never "no problems found" (Erik's cw_odmr_fine, R² 0.944, F121)
            out["flags"].append("a %s doesn't follow its shape closely (what it leaves runs in long stretches, %.1f "
                                "times the noise): %s, so its width and depth are the shape's" % (
                                    _noun(chosen["model"]).split(" ", 1)[-1], chosen["rms"] / sigma,
                                    "flat-bottomed or two lines (or saturated by the microwave power)"
                                    if expect == "lines" else "a line of another shape, or two"))
        # its height over the noise: the point-to-point noise, or what the fit leaves where that is less (a sharp line
        # on coarse steps puts its own curvature into neighbours' differences: Mei's 8.72 kΩ line on 0.58 Ω read
        # "signal / noise 110", its up and down points interleaved, then 2711)
        floor = min([v for v in (sigma, chosen.get("rms_db", chosen["rms"])) if _number(v) and v > 0] or [0.0])
        if floor > 0 and not on_power:
            res("signal / noise", abs(a) / floor, None, "")
        if here and ec < here / 20:   # µV on 50 mV steps: the fit's statistics alone, never the gate's hysteresis or a
            # sweep's drift (Mei's "1.499998 ± 0.000016 V" Dirac point, F041)
            out["summary"] += "; its centre's ± is statistical only, far under the %s step" % si(here, x_unit)
        _width_flags(out, [(c, w)], step, xs_s, x_unit)
    elif chosen["model"] == "double_lorentzian":
        _two_lines(out, res, chosen, on_power, x_name, y_name, x_unit, y_unit)
        _width_flags(out, [(chosen["values"][2], chosen["values"][3]), (chosen["values"][5], chosen["values"][6])],
                     step, xs_s, x_unit)
    elif chosen["model"] == "oscillation":
        b, a, fr, ph, tau = v
        eb, ea, ef, eph, etau = e
        out["kind"] = "oscillation"
        per = "Hz" if timed else _per("", x_unit)
        decays = 2 * etau < tau < 5 * reach   # a decay the points pin down
        out["summary"] = "%s oscillates with %s at %s (period %s)" % (
            y_name, x_name, _fmt_pm(fr, ef, per), si(1 / fr, x_unit))
        if decays:
            out["summary"] += (", decaying with τ = %s" if timed else ", falling by 1/e over %s") % \
                _fmt_pm(tau, etau, x_unit)
        out["summary"] += " (R² %.3f)" % chosen["r2"]
        res("frequency", fr, ef, per)
        res("period", 1 / fr, ef / fr ** 2, x_unit)
        if timed:
            res("half period", 0.5 / fr, 0.5 * ef / fr ** 2, x_unit)
            if protocol == "rabi":   # driven spins: the π pulse where the fitted cosine first turns, phase and all
                first = (float(xs_s[0]), float(ys_s[0]), sigma)   # the shortest pulse: pulses that act late
                tpi, etpi = _rabi_turn(chosen, 1.0, first)
                res("π time (the fit's first turn)", tpi, etpi, x_unit)
                res("π/2 time", *_rabi_turn(chosen, 0.5, first), x_unit)
                out["summary"] += "; π time %s (the fit's first turn)" % _fmt_pm(tpi, etpi, x_unit)
        if decays:
            res("decay time τ" if timed else "decay (1/e) over", tau, etau, x_unit)
        res("amplitude", a, ea, y_unit)
        res("offset", b, eb, y_unit)
        out["params"] = {"frequency": [fr, ef, per], "amplitude": [a, ea, y_unit]}
        if decays:
            out["params"]["τ"] = [tau, etau, x_unit]
        if step and step > 0.25 / fr:
            out["flags"].append("fewer than 4 points per period; use a step ≤ %s" % si(0.125 / fr, x_unit))
        other = _second_frequency(np, xs_s, ys_s - _fit_at(chosen, xs_s), fr) if chosen["r2"] < 0.8 else None
        if other is not None:   # a poor fit said with what it leaves (a detuned neighbour's Rabi, Erik); its π time
            # is no headline, nor a pulse to use (W016)
            out["no_headline"] = True
            out["flags"].append("a second frequency stands out of what the fit leaves: %s (%.0f times the spectrum's "
                                "mean there), so one cosine doesn't tell it (R² %.2f): a second transition, detuned "
                                "(fit_run with two cosines, or a model with both)" % (
                                    si(other[0], per), other[1], chosen["r2"]))
        elif chosen["r2"] < 0.8 and sigma > 0:   # what a low R² means here: the noise's, or more than one cosine
            left = chosen["rms"] / sigma
            out["summary"] += "; its R² is low %s" % (
                "because of the noise: what the fit leaves is at the point-to-point noise" if left <= 1.3 else
                "and what the fit leaves is %.1f times the point-to-point noise: one cosine doesn't tell it all (a "
                "second, detuned transition, or a drift)" % left)
    else:
        b, a, tau = v
        out["kind"] = "relaxation"
        # a T1 or T2 is a ratio's (the contrast, a plain number): a window's counts fall as the period lengthens at a
        # fixed integration time, whatever the spins do (an echo's "τ (T2) 11 µs" in counts, its contrast's 40 µs)
        name = {"t1": " (T1)", "hahn_echo": " (T2)"}.get(protocol or "", "") if timed and not y_unit else ""
        if timed:
            out["summary"] = "%s relaxes exponentially toward %s with τ = %s%s (R² %.3f)" % (
                y_name, _fmt_pm(b, e[0], y_unit), _fmt_pm(tau, e[2], x_unit), name, chosen["r2"])
        else:
            out["summary"] = "%s %s exponentially with %s toward %s, by 1/e over %s (R² %.3f)" % (
                y_name, "falls" if a > 0 else "rises", x_name, _fmt_pm(b, e[0], y_unit), _fmt_pm(tau, e[2], x_unit),
                chosen["r2"])
        res(("time constant τ" + name) if timed else "1/e over", tau, e[2], x_unit)
        res("final value", b, e[0], y_unit)
        res("amplitude", a, e[1], y_unit)
        out["params"] = {"τ": [tau, e[2], x_unit], "final value": [b, e[0], y_unit]}
        if sigma > 0 and chosen["rms"] > 2 * sigma and _runs_z(ys_s - _fit_at(chosen, xs_s)) < -3:
            # an exponential that leaves far more than the noise, in long stretches: no decay's numbers (an R(T)'s
            # "toward 960 ± 6 Ω" at R² 1.000 left 6.5 Ω rms against 0.4 Ω of noise, Ngozi: F215)
            out["no_headline"] = True
            out["flags"].append("an exponential doesn't follow its shape closely (what it leaves runs in long "
                                "stretches, %.0f times the noise): its final value and 1/e scale are no result; fit "
                                "the model its physics gives (fit_run)" % (chosen["rms"] / sigma))
        elif xs_s[-1] - xs_s[0] < 3 * tau:
            out["flags"].append("the %s covers only %.1f τ; measure ≥ 5 τ to pin down the final value"
                                % ("record" if timed else "sweep", (xs_s[-1] - xs_s[0]) / tau))
    out["noise"] = chosen.get("rms_db", chosen["rms"])   # what the fit leaves, on the values as recorded (dB too)
    out["_claim"] = {"model": chosen["model"], "y": np.asarray(_fit_at(chosen, xs_s), dtype=float),
                     "k": len(chosen["values"]), "fit": chosen}   # checked by claims.vet, then dropped
    return out


def _noise_grows(np: Any, xs: Any, ys: Any, rest: Optional[Any] = None
                 ) -> Optional[Tuple[float, float, float, float]]:
    """Noise that grows (or falls) along x by three times or more (four on under 90 points) between the first and the
    last third of the points:
    (the ratio, the quiet end's noise, the noisy end's, the noisy end's x), each third's noise what is left about a
    parabola through each 7 points (Savitzky-Golay: a decay's own curvature is no noise, and a slow monotonic stretch
    leaves no zeros as a running median's did). None for 24 points or fewer, or noise alike along x. A counter's ratio
    on a log sweep of tau at a fixed integration: its counts fall a thousandfold, its noise grows thirty times, and the
    long-tau end decides nothing (Erik's T1 and echo, W019)."""
    n = ys.size
    if n < 24:
        return None
    if rest is None:
        smooth = np.convolve(ys, np.array([-2.0, 3.0, 6.0, 7.0, 6.0, 3.0, -2.0]) / 21.0, mode="valid")
        rest = np.concatenate([np.zeros(3), ys[3:-3] - smooth, np.zeros(3)])
    rest = np.asarray(rest, dtype=float)
    third = n // 3
    a, b = _mad_sigma(rest[3:third]), _mad_sigma(rest[-third:-3])
    # (each third's robust estimate is known to a third or so on 10-odd points: four times, where few, is no chance)
    if not (a > 0 and b > 0) or max(a, b) < (3 if third >= 30 else 4) * min(a, b):
        return None
    if b > a:
        return b / a, a, b, float(np.median(xs[-third:]))
    return a / b, b, a, float(np.median(xs[:third]))


def _few(out: Dict[str, Any], res: Callable[..., None], xs: Any, ys: Any, x_name: str, y_name: str, x_unit: str,
         y_unit: str, recipe: Any) -> Dict[str, Any]:
    """Three or four points: too few to weigh a line against a parabola or a peak, so each is said as measured, and
    a sweep even about zero (a field from -1 T to 1 T) says how the ends differ from the middle, as a
    magnetoresistance: three points of a clean +20 % MR were "does not depend on magnet.B ... one excursion to 2.877 kΩ
    at 0 T" with "check that it reaches the sample" (Hana, F266)."""
    np = _np()
    n = xs.size
    out["kind"] = "points"
    said = ", ".join("%s at %s" % (si(float(y), y_unit), si(float(x), x_unit) if i else axis_label(
        {"key": x_name, "unit": x_unit}, float(x))) for i, (x, y) in enumerate(zip(xs, ys)))
    out["summary"] = "%s at %d points: %s (too few to tell its shape)" % (y_name, n, said)
    lo, hi = float(xs[0]), float(xs[-1])
    zero = int(np.argmin(np.abs(xs)))
    if hi > 0 > lo and abs(lo + hi) <= 0.02 * (hi - lo) and abs(float(xs[zero])) <= 0.02 * (hi - lo):
        mid, ends = float(ys[zero]), (float(ys[0]) + float(ys[-1])) / 2
        odd = (float(ys[-1]) - float(ys[0])) / 2
        if mid > 0 and not _db(y_unit):
            share = 100 * (ends - mid) / mid
            res("change at %s = ±%s" % (x_name, si(hi, x_unit)), share, None, "%")
            out["summary"] += "; even in %s, it %s by %+.1f%% from %s = 0 to ±%s%s" % (
                x_name, "rises" if share > 0 else "falls", share, x_name, si(hi, x_unit),
                " (its odd part %s)" % si(odd, y_unit) if abs(odd) > 0.1 * abs(ends - mid) else "")
    for x, y in zip(xs, ys):
        res("at %s = %s" % (x_name, si(float(x), x_unit)), float(y), None, y_unit)
    out["few"] = n   # for the next step (more points); no issue that would question what the points do say
    return out


def _second_frequency(np: Any, x: Any, rest: Any, fr: float) -> Optional[Tuple[float, float]]:
    """The strongest frequency in what an oscillation's fit leaves, where it stands out of their periodogram by far more
    than noise reaches among its bins (each bin's power about exponentially spread: past ln(bins / 0.001) times the
    mean), and lies apart from the fitted one: (that frequency, its power over the mean). None otherwise."""
    ok = np.isfinite(rest)
    x, rest = x[ok], rest[ok]
    if x.size < 16 or not float(np.ptp(x)) > 0:
        return None
    grid = np.linspace(float(x[0]), float(x[-1]), x.size)
    v = np.interp(grid, x, rest)
    v = v - v.mean()
    bins = x.size // 2   # the independent frequencies; padded four times so a line between two is not split
    power = np.abs(np.fft.rfft(v, 4 * x.size)) ** 2
    freqs = np.fft.rfftfreq(4 * x.size, d=float(grid[1] - grid[0]))
    if bins < 6:
        return None
    power, freqs = power[4:], freqs[4:]   # no constant, nor what the record holds less than a cycle of
    mean = float(power.mean()) or 1e-300
    k = int(np.argmax(power))
    ratio = float(power[k]) / mean
    resolution = 1.0 / float(grid[-1] - grid[0])
    if ratio < math.log(bins / 1e-3) or abs(freqs[k] - fr) < 2 * resolution:
        return None
    return float(freqs[k]), ratio


def _step_said(out: Dict[str, Any], res: Callable[..., None], f: Dict[str, Any], spacing: float, x_name: str,
               y_name: str, x_unit: str, y_unit: str) -> None:
    """A step (a superconducting transition, a switch): from what level to what, where (its midpoint) and over how
    much of x it rises (10 % to 90 %); one sharper than the points can follow is placed within a step of x."""
    b, a, c, w = f["values"]
    eb, ea, ec, ew = f["errors"]
    rise, erise = RISE * w, RISE * ew
    sharp = bool(spacing) and rise < spacing
    if sharp:   # between two points: no fit says better where (its own error is then of any size)
        ec = spacing / 2
    out["kind"] = "step"
    over = "sharper than the %s step between points" % si(spacing, x_unit) if sharp else \
        "10–90%% over %s" % _fmt_pm(rise, erise, x_unit)
    out["summary"] = "%s steps %s from %s to %s at %s = %s (%s; tanh fit, R² %.3f)" % (
        y_name, "up" if a > 0 else "down", si(b, y_unit), si(b + a, y_unit), x_name, _fmt_pm(c, ec, x_unit), over,
        f["r2"])
    res("midpoint", c, ec, x_unit)
    res("from", b, eb, y_unit)
    res("to", b + a, f.get("after_error", math.hypot(eb, ea)), y_unit)
    out["params"] = {"center": [c, ec, x_unit], "change": [a, ea, y_unit]}
    if not sharp:
        res("rise (10–90%)", rise, erise, x_unit)
        out["params"]["rise"] = [rise, erise, x_unit]
    if spacing and rise < 2 * spacing:
        out["flags"].append("the step is under-resolved (its rise is under 2 steps); use a step ≤ %s between %s and %s"
                            % (si(spacing / 4, x_unit), _at(c - 3 * spacing, x_unit, spacing / 4),
                               _at(c + 3 * spacing, x_unit, spacing / 4)))


def _noun(model: str) -> str:
    return _NOUN.get(model, "%s (fit_run's model)" % model)


def _ambiguous(out: Dict[str, Any], res: Callable[..., None], a: Dict[str, Any], b: Dict[str, Any], delta: float,
               xs: Any, ys: Any, x_name: str, y_name: str, x_unit: str, y_unit: str, noise: float) -> Dict[str, Any]:
    """Two shapes that tell the curve about equally well (their AICc within AMBIGUOUS_AICC): which two, and only what
    needs no model (its largest excursion and where, its range, its noise), no width, Q or time a shape would give,
    and no fit drawn as if it were the one."""
    from .analysis_recipes import AMBIGUOUS_AICC
    np = _np()
    out["ambiguous"] = [a["model"], b["model"]]
    why = "%s and %s tell it about equally well (their AICc differ by %.1f, under the %.0f a choice needs)" % (
        _noun(a["model"]), _noun(b["model"]), delta, AMBIGUOUS_AICC)
    if a["model"] in PEAKS and b["model"] in PEAKS and (a["values"][1] > 0) == (b["values"][1] > 0):
        (c1, e1), (c2, e2) = (a["values"][2], a["errors"][2]), (b["values"][2], b["errors"][2])
        if abs(c1 - c2) <= 3 * math.hypot(e1, e2):   # two symmetric lines agree on where it is, whatever its shape
            out["kind"] = "peak" if a["values"][1] > 0 else "dip"
            c, ec = (c1 + c2) / 2, math.hypot(max(e1, e2), (c1 - c2) / 2)
            what = "FWHM or Q" if x_unit == "Hz" else "FWHM"
            out["summary"] = "%s has a %s at %s = %s; %s, so its %s would be the shape's, not the points'" % (
                y_name, out["kind"], x_name, _fmt_pm(c, ec, x_unit), why, what)
            res("center", c, ec, x_unit)
            k = int(np.argmax(ys) if out["kind"] == "peak" else np.argmin(ys))
            res("maximum" if out["kind"] == "peak" else "minimum", float(ys[k]), None, y_unit)
            res("noise (rms, point to point)", noise, None, y_unit)
            out["params"] = {"center": [c, ec, x_unit]}
            return out
    k_max, k_min = int(np.argmax(ys)), int(np.argmin(ys))
    out["kind"] = "ambiguous"
    out["summary"] = "%s is ambiguous: %s. It ranges from %s at %s = %s to %s at %s = %s (noise %s rms)" % (
        y_name, why, si(float(ys[k_min]), y_unit), x_name, si(float(xs[k_min]), x_unit), si(float(ys[k_max]), y_unit),
        x_name, si(float(xs[k_max]), x_unit), si(noise, y_unit))
    res("minimum", float(ys[k_min]), None, y_unit)
    res("at " + x_name, float(xs[k_min]), None, x_unit)
    res("maximum", float(ys[k_max]), None, y_unit)
    res("at " + x_name, float(xs[k_max]), None, x_unit)
    res("noise (rms, point to point)", noise, None, y_unit)
    return out


def _registry_said(out: Dict[str, Any], res: Callable[..., None], f: Dict[str, Any], x_name: str, y_name: str,
                   x_unit: str, y_unit: str) -> None:
    """A registry model that won (exp_irf on a pump-probe transient, a model the registry gained later): what it is,
    its parameters with their units as fit_run gives them, and what it works out from them."""
    r = f["_result"]
    family = _family(f["model"])
    out["kind"] = {"decay": "relaxation", "oscillation": "oscillation", "step": "step"}.get(family, "fit")
    if family == "lines":
        a = next((p["value"] for p in r["params"] if p["name"] in ("A", "A1")), None)
        out["kind"] = "dip" if a is not None and a < 0 else "peak"
    said = []
    for name, v, e, u in zip(f["names"], f["values"], f["errors"], f["units"]):
        res(name, v, e, u)
        said.append("%s = %s" % (name, _fmt_pm(v, e, u)))
    for d in r.get("derived") or []:
        if isinstance(d, dict) and _number(d.get("value")):
            res(str(d.get("name")), float(d["value"]), d.get("error"), d.get("unit") or "")
    out["summary"] = "%s is told best by %s (%s%s): %s (R² %.3f)" % (
        y_name, f["model"], r.get("formula") or "", ", on 10^(dB/10)" if f.get("on_power") else "",
        ", ".join(said[:4]), f.get("r2_db", f["r2"]))
    out["params"] = {n: [v, e, u] for n, v, e, u in zip(f["names"], f["values"], f["errors"], f["units"])}
    for w in r.get("warnings") or []:
        out["flags"].append(str(w))


def _wide_line(out: Dict[str, Any], res: Callable[..., None], f: Dict[str, Any], ys: Any, x_name: str, y_name: str,
               x_unit: str, y_unit: str, reach: float, q: bool = True) -> None:
    """A line wider than the sweep: where it is, but no width or Q. Those would come from the shape assumed, not from
    the points (a Gaussian fits a Lorentzian as wide as the sweep 0.7 times as wide, and a Q 1.4 times too high). q: a
    line whose width makes a Q (a resonator's; an ODMR line's never)."""
    b, a, c, w = f["values"]
    out["kind"] = "peak" if a > 0 else "dip"
    q = q and x_unit == "Hz"
    out["summary"] = "%s has a %s at %s = %s, wider than the sweep: its FWHM%s a wider one (%s fit%s, R² %.3f)" \
        % (y_name, out["kind"], x_name, _fmt_pm(c, f["errors"][2], x_unit),
           " and Q need" if q else " needs", f["model"], " on 10^(dB/10)" if f.get("on_power") else "", f["r2"])
    res("center", c, f["errors"][2], x_unit)
    res("maximum" if a > 0 else "minimum", float(ys.max() if a > 0 else ys.min()), None, y_unit)
    out["params"] = {"center": [c, f["errors"][2], x_unit]}
    out["flags"].append("the %s is wider than the %s sweep: widen the range to measure its width%s" % (
        out["kind"], si(reach, x_unit), " and Q" if q else ""))


def _unfollowed(out: Dict[str, Any], res: Callable[..., None], f: Dict[str, Any], tried: Sequence[str], ys: Any,
                x_name: str, y_name: str, x_unit: str, y_unit: str, noise: float, lines: bool) -> Dict[str, Any]:
    """A line that stands out but that no line tried tells well enough to fit: where it is and how far it reaches, but
    no width or Q, which would come from the shape assumed (a Gaussian and a Lorentzian on one such line gave Q 5084
    and 5932), and what would help: a model of its own shape, where what the closest leaves is more than twice the
    noise, else more averaging to see its shape (never "average longer to tell" whether a 50σ line is real). No fit is
    drawn: it would miss the curve (a Gaussian's background 5 dB above the wings it missed). lines: an ODMR line's,
    never given a Q."""
    b, a, c, w = f["values"]
    out["kind"] = "peak" if a > 0 else "dip"
    nouns = {"lorentzian": "Lorentzian", "gaussian": "Gaussian", "double_lorentzian": "pair of Lorentzians"}
    shapes = [nouns[m] for m in tried if m in nouns] or [nouns[f["model"]]]
    shapes_said = ", ".join(shapes[:-1]) + " or " + shapes[-1] if len(shapes) > 1 else shapes[0]
    on = " on 10^(dB/10)" if f.get("on_power") else ""
    what = "FWHM and Q" if x_unit == "Hz" and not lines else "FWHM"
    left = f.get("rms_db", f["rms"])
    at = "%s has a %s at %s = %s (%.0fσ)" % (y_name, out["kind"], x_name, _fmt_pm(c, f["errors"][2], x_unit),
                                             abs(a) / f["errors"][1])
    # what would help, for the next step (_next_step): the summary says why, so it is no issue of the run's
    if noise > 0 and left <= 2 * noise:   # what the closest leaves is near the noise: the noise hides its shape
        out["summary"] = "%s, but the noise hides its shape (the closest, a %s%s, tells %.0f%% of the curve): its %s " \
                         "would be the shape's, not the points'" % (at, f["model"], on, 100 * f.get("r2_db", f["r2"]),
                                                                    what)
        out["unfollowed"] = "Average longer to see the %s's shape, for its %s." % (out["kind"], what)
    else:
        leaves = "leaves %.1f times its noise" % (left / noise) if noise > 0 else "leaves %s rms" % si(left, y_unit)
        out["summary"] = "%s, but no %s%s follows its shape (the closest, a %s, tells %.0f%% of the curve and %s): its " \
                         "%s would be the shape's, not the points'" % (at, shapes_said, on, f["model"],
                                                                       100 * f.get("r2_db", f["r2"]), leaves, what)
        out["unfollowed"] = "Fit the %s with a model that follows its shape (fit_run) for its %s." % (out["kind"], what)
    res("center", c, f["errors"][2], x_unit)
    res("maximum" if a > 0 else "minimum", float(ys.max() if a > 0 else ys.min()), None, y_unit)
    res("noise (rms)", noise, None, y_unit)
    out["params"] = {"center": [c, f["errors"][2], x_unit]}
    return out


LINE_Z = 10.0   # how far a model-free line stands above its smoothed curve's noise, in that noise (_extreme_line)
NOISY_DB = 2.0  # dB of point-to-point noise from which a line in dB is never fitted on 10^(dB/10) (spiky_power)


def spiky_power(xs: Sequence[Any], ys: Sequence[Any], x_unit: str, y_unit: str,
                noise: Optional[float] = None) -> str:
    """Why a line in dB is no fit on its linear power 10^(dB/10), the one place that is decided (the analysis's own
    look, a model asked of analyze_run, and fit_run, one row or each_row): a trace with NOISY_DB of noise per point or
    more puts a point 3σ up at many times its neighbours' power, and such a fit follows the spikes (fit_run's Lorentzian
    on a 5.2 dB row of Priya's power sweep gave "fwhm = 25.4 ± 3.8 kHz; Q = (1.57 ± 0.24)e5" for a 740 kHz line, and
    each_row an 84 kHz "shift" at 11σ). The reason, with where the line stands without a model (_extreme_line); "" for
    a trace it can be fitted on. noise: its point-to-point noise in dB, where already known."""
    if not _db(y_unit):
        return ""
    np = _np()
    x, y, _ = _clean(xs, ys)
    sigma = noise_estimate(y) if noise is None else noise
    if x.size < 3 or not sigma >= NOISY_DB:
        return ""
    steps = np.abs(np.diff(x))
    steps = steps[steps > 0]
    found = _extreme_line(np, x, y, sigma, float(np.median(steps)) if steps.size else 0.0)
    return "its noise (%s per point) puts spikes many times the power into a fit on 10^(dB/10), which follows them%s" \
        % (si(sigma, y_unit), "; without a model, a %s stands at %s" % ("peak" if found[2] > 0 else "dip",
                                                                       _fmt_pm(found[0], found[1], x_unit))
           if found is not None else "")


def _running_median(np: Any, y: Any, m: int) -> Any:
    """The median of the m points around each (m odd; fewer near the ends): a spike, a single point ten times the
    power of its neighbours, moves it no more than any other point does."""
    m = max(1, int(m) // 2 * 2 + 1)
    if m == 1 or y.size < m:
        return np.asarray(y, dtype=float).copy()
    from numpy.lib.stride_tricks import sliding_window_view
    h = m // 2
    pad = np.concatenate([np.full(h, np.nan), np.asarray(y, dtype=float), np.full(h, np.nan)])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanmedian(sliding_window_view(pad, m), axis=1)


def _smoothings(n: int) -> List[int]:
    """The widths a line is looked for over (odd, 3 to 61 points): a narrow line wants a narrow one, a line in heavy
    noise a wide one."""
    return sorted({max(3, min(61, m // 2 * 2 + 1)) for m in (3, n // 100, n // 50, n // 25, n // 12)})


def _extreme_line(np: Any, xs: Any, ys: Any, noise: float, step: float
                  ) -> Optional[Tuple[float, float, float, float, float, float]]:
    """A line far above its noise found without a model, the one place a line is found so (a resonance no shape
    follows, a line in a trace too noisy to fit, a dip wider than the window): (its centre, that centre's error, its
    height above the level at the sweep's edges, that height in its smoothed curve's noise, the share of its height above
    which it was taken, the height's error). The curve is smoothed by a running median over the width (_smoothings) at
    which its extreme stands out most against that smoothed curve's own noise (1.25 σ/√m): a spike never makes a line,
    and a 25 dB resonance on 5 dB of noise per point stands out at over 20σ (Priya's -80 dBm trace was "steady", its
    -45 dBm row's "peak" a single spike that made a 74 kHz "shift", Aisha). The centre is the centroid of the part of it
    above half its height (the stretch around its extreme where the smoothed curve is past half way), each point weighed
    by how far past it is, its error from the noise on those weights: a symmetric line's centre whatever its shape (its
    highest point alone wandered 50 kHz across a 2 MHz top, and made a field's shift a "peak at 100 mT"). A line a little
    inside the sweep, whose upper half reaches its edge, is placed by its top alone (the part above 70 %, 85 %... of its
    height) where that stands clear of the edges and of the noise, its level from the far edge (the test lab's line 300
    kHz inside the window at 1.5 T was "noise-limited", once its Gaussian was ruled out). None where the extreme is at an
    edge, its top reaches one too, or it reaches less than LINE_Z times its smoothed noise past the edges."""
    n = ys.size
    if n < 12 or not noise > 0:
        return None
    edge = max(2, n // 10)
    best = None
    for m in _smoothings(n):
        smooth = _running_median(np, ys, m)
        base = float(np.median(np.concatenate([ys[:edge], ys[-edge:]])))
        k = int(np.nanargmax(np.abs(smooth - base)))
        if not edge <= k < n - edge:   # its extreme near an edge: its level is the far edge's, the near one holds it
            far = ys[-edge:] if k < edge else ys[:edge]
            base = float(np.median(far))
            k = int(np.nanargmax(np.abs(smooth - base)))
            if k < max(2, m // 2) or k > n - 1 - max(2, m // 2):   # at the edge itself: a flank, the line beyond it
                continue
        quiet = 1.2533 * noise / math.sqrt(m) if m > 1 else noise
        z = abs(float(smooth[k]) - base) / quiet
        if best is None or z > best[0]:
            best = (z, m, smooth, base, k, quiet)
    if best is None:
        return None
    _, m, smooth, base, k, quiet = best
    height = float(smooth[k] - base)
    # far enough above the smoothed curve's noise that where its half height lies is the line's, not the noise's (5 dB
    # of noise on a 25 dB line put the centroid 130 kHz off, at "10σ" of a curve smoothed over 2 points)
    floor = LINE_Z * quiet
    if abs(height) < floor:
        return None
    sign = 1.0 if height > 0 else -1.0

    def centroid(share: float) -> Optional[Tuple[float, float]]:
        past = sign * (smooth - base) > share * abs(height)
        lo = k
        while lo > 0 and past[lo - 1]:
            lo -= 1
        hi = k
        while hi < n - 1 and past[hi + 1]:
            hi += 1
        if lo == 0 or hi == n - 1:   # it reaches an edge: no centre the points pin down
            return None
        x, w = xs[lo:hi + 1], np.clip(sign * (ys[lo:hi + 1] - base) - share * abs(height), 0.0, None)
        total = float(w.sum())
        if not total > 0:
            return None
        c = float((w * x).sum()) / total
        return c, noise * math.sqrt(float(((x - c) ** 2).sum())) / total
    for mid in (0.5, 0.7, 0.85, 0.93, 0.97):   # its upper half first, then less of its top while that reaches an edge
        d = min(0.1, (1 - mid) / 3)
        shares = (mid - d, mid, mid + d)
        if mid > 0.5 and (1 - shares[-1]) * abs(height) < floor:   # a top the noise would shape: no centre from it
            return None
        found = [centroid(share) for share in shares]
        if any(f is None for f in found):
            continue
        c, err = found[1]
        # where it is depends on how much of it is taken (its shape, the noise at its flanks): that spread is error too
        spread = (max(f[0] for f in found) - min(f[0] for f in found)) / 2
        return c, math.hypot(err, spread), height, abs(height) / quiet, mid, quiet
    return None


def _flank(np: Any, xs: Any, ys: Any, noise: float) -> Optional[Tuple[int, float, float]]:
    """A curve that changes toward one edge of the sweep, smoothed, by LINE_Z times its smoothed noise or more, from a
    level it holds over the sweep's other half: a line's flank, its centre beyond that edge. (1 for the upper edge, 0
    for the lower; the change toward it; that change in the smoothed noise.) None for any other curve."""
    n = ys.size
    if n < 24 or not noise > 0:
        return None
    m = max(3, min(61, n // 25 // 2 * 2 + 1))
    smooth = _running_median(np, ys, m)
    quiet = 1.2533 * noise / math.sqrt(m)
    h = m // 2 + 1
    lo_end, hi_end, mid = float(np.median(ys[:h])), float(np.median(ys[-h:])), float(np.median(ys[n // 4:3 * n // 4]))
    for k, end, far in ((1, hi_end, float(np.median(ys[:n // 2]))), (0, lo_end, float(np.median(ys[n // 2:])))):
        change = end - far
        if abs(change) >= LINE_Z * quiet and abs(end - mid) >= 0.5 * abs(change) and \
                int(np.nanargmax((1 if change > 0 else -1) * smooth)) in ((n - 1 - np.arange(h)) if k else np.arange(h)):
            return k, change, abs(change) / quiet
    return None


def _half_power(np: Any, xs: Any, ys: Any, noise: float, c: float) -> Optional[Tuple[float, float]]:
    """A resonance in dB's width between its half-power points, from the points alone (the trace smoothed over 3, each
    crossing interpolated, its error from the noise over the slope there): (width, error), or None where a crossing
    lies outside the sweep or the noise (0.5 dB or more) makes the crossings uncertain. A loaded Q needs no shape: a
    Lorentzian that doesn't follow a line gives none, its −3 dB width does (Priya's Q_L ≈ 5500 by hand)."""
    if not 0 < noise < 0.5 or xs.size < 12:
        return None
    # smoothed over a 40th of the points: on a fine step a curve falls less between neighbours than the noise moves
    # them, and the first point below half its height was noise's (a 1601-point trace's width came out 14 % short)
    m = max(3, min(61, xs.size // 40 // 2 * 2 + 1))
    smooth = _running_median(np, ys, m)
    edge = max(2, xs.size // 10)
    base = float(np.median(np.concatenate([smooth[:edge], smooth[-edge:]])))
    at_c = float(smooth[int(np.argmin(np.abs(xs - c)))])
    if abs(at_c - base) <= 3:   # a line under 3 dB over its wings has no half-power points apart from them
        return None
    k = int(np.argmax(smooth) if at_c > base else np.argmin(smooth))
    # its top from the points around its extreme (their median: the extreme of a noisy curve lies beyond its top)
    peak = float(np.median(ys[max(0, k - 3):k + 4]))
    e_peak = 1.2533 * noise / math.sqrt(min(7, ys.size))
    if abs(peak - base) < 15:
        # the window's edges still on the line: its "baseline" there is the line's own wings, and the half-power level
        # from it too high (a 2 MHz zoom's Q came out 16 % high)
        return None
    half = 10 * math.log10((10 ** (peak / 10) + 10 ** (base / 10)) / 2)
    sign = 1.0 if peak > base else -1.0
    past = sign * (smooth - half) > 0
    lo, hi = k, k
    while lo > 0 and past[lo - 1]:
        lo -= 1
    while hi < xs.size - 1 and past[hi + 1]:
        hi += 1
    if lo == 0 or hi == xs.size - 1:
        return None

    def cross(i: int, j: int) -> Tuple[float, float, float]:   # between point i (past half) and j (not)
        y0, y1 = float(smooth[i]), float(smooth[j])
        x0, x1 = float(xs[i]), float(xs[j])
        slope = (y1 - y0) / (x1 - x0) if x1 != x0 else math.inf
        if not (slope and math.isfinite(slope)):
            return x0, abs(x1 - x0), math.inf
        return x0 + (half - y0) / slope, (1.2533 * noise / math.sqrt(m)) / abs(slope), abs(slope)
    (left, el, sl), (right, er, sr) = cross(lo, lo - 1), cross(hi, hi + 1)
    if right - left > (float(xs[-1]) - float(xs[0])) / 3:   # its wings not reached on both sides: no baseline
        return None

    def refine(at: float, err: float, slope: float) -> Tuple[float, float, float]:
        """Where a straight line through the points within an eighth of the width around it crosses half: the
        smoothed curve bends across its window, and its crossing came out a few % wide."""
        near = np.abs(xs - at) <= (right - left) / 8
        if int(near.sum()) < 5:
            return at, err, slope
        u = xs[near] - at
        a = np.column_stack([np.ones(u.size), u])
        coef, *_ = np.linalg.lstsq(a, ys[near], rcond=None)
        rest = ys[near] - a @ coef
        cov = np.linalg.pinv(a.T @ a) * max(float(rest @ rest) / max(1, u.size - 2), (noise * noise) / 4)
        b0, b1 = float(coef[0]), float(coef[1])
        if not b1 or not abs(b1) > 3 * math.sqrt(max(float(cov[1, 1]), 0.0)):
            return at, err, slope
        x = (half - b0) / b1
        g = np.array([-1.0 / b1, -x / b1])   # d x / d (b0, b1)
        return at + x, math.sqrt(max(float(g @ cov @ g), 0.0)), abs(b1)
    (left, el, sl), (right, er, sr) = refine(left, el, sl), refine(right, er, sr)
    # the top's own error moves both points the same way, by it over each slope; and a straight line through a curve
    # that bends crosses it a little off: 1 % of the width is kept as error for that (the test lab's rows, 2 % apart)
    shift = e_peak / sl + e_peak / sr if math.isfinite(sl) and math.isfinite(sr) else 0.0
    width = right - left
    return width, math.sqrt(el * el + er * er + shift * shift + (0.01 * width) ** 2)


def _no_shape(out: Dict[str, Any], res: Callable[..., None], found: Tuple[float, ...],
              tried: Sequence[str], x_name: str, y_name: str, x_unit: str, y_unit: str, noise: float, lines: bool,
              db: bool, hidden: bool = False, width: Optional[Tuple[float, float]] = None) -> Dict[str, Any]:
    """A line far above its noise that no shape tried follows (every one fits it only with its power below zero), or
    whose noise hides its shape (hidden: a trace in dB too noisy to fit on 10^(dB/10)): where it is and how high, from
    the points, no FWHM or Q a shape would give, and what would help: a model that follows its shape (re-centred first,
    where its upper half reaches the sweep's edge), or less noise. width: a resonance's width between its half-power
    points, from the points (_half_power), and the loaded Q it gives, where they tell it."""
    c, ec, height, z, share = found[:5]
    eh = found[5] if len(found) > 5 else None
    out["kind"] = "peak" if height > 0 else "dip"
    nouns = {"lorentzian": "Lorentzian", "gaussian": "Gaussian", "double_lorentzian": "pair of Lorentzians"}
    # in words, never a registry key: "transmission_resonator" read as a key in a sentence for people (0.3.62's merge)
    shapes = [nouns.get(m, str(m).replace("_", " ")) for m in tried if m in LINES or _family(m) == "lines"]
    said = ", ".join(shapes[:-1]) + " or " + shapes[-1] if len(shapes) > 1 else (shapes or ["shape tried"])[0]
    what = "FWHM and Q" if x_unit == "Hz" and not lines else "FWHM"
    part = "%s half" % ("upper" if height > 0 else "lower") if share <= 0.5 else \
        "%s %.0f%%, its %s half reaching the sweep's edge" % ("top" if height > 0 else "bottom", 100 * (1 - share),
                                                             "upper" if height > 0 else "lower")
    shown_h = _fmt_pm(abs(height), eh, y_unit) if eh else si(abs(height), y_unit)
    if hidden:   # the noise is the trouble, not the shape: no fit on power was tried (its spikes would steer it)
        out["noisy"] = True
        out["summary"] = "%s has a %s at %s = %s (the centroid of its %s; %s %s the sweep's edges, %.0fσ of the curve " \
                         "smoothed), but its noise (%s per point) hides its shape: its %s need less noise" % (
                             y_name, out["kind"], x_name, _fmt_pm(c, ec, x_unit) if ec else si(c, x_unit), part,
                             shown_h, "above" if height > 0 else "below", z, si(noise, y_unit), what)
        out["unfollowed"] = "Average longer (or narrow the bandwidth) to see the %s's shape, for its %s." % (
            out["kind"], what)
    else:
        out["summary"] = "%s has a %s at %s = %s (the centroid of its %s; %s %s the sweep's edges, %.0fσ), but no " \
                         "%s%s follows its shape: %s would be the shape's, not the points'" % (
                             y_name, out["kind"], x_name, _fmt_pm(c, ec, x_unit) if ec else si(c, x_unit), part,
                             shown_h, "above" if height > 0 else "below", z, said, " on 10^(dB/10)" if db else "",
                             "its %s" % what if width is None else "a fitted width")
        out["unfollowed"] = "Fit the %s with a model that follows its shape (fit_run) for its %s." % (out["kind"],
                                                                                                    what) \
            if share <= 0.5 else "Re-centre the sweep on the %s (its %s half reaches the sweep's edge), then fit it " \
                                 "with a model that follows its shape (fit_run) for its %s." % (
                                     out["kind"], "upper" if height > 0 else "lower", what)
    res("center", c, ec or None, x_unit)
    res("height" if height > 0 else "depth", abs(height), eh, y_unit)
    out["params"] = {"center": [c, ec or None, x_unit]}
    if width is not None and width[0] > 0 and c:
        # the half-power points need no shape: the loaded Q from them (Priya's −3 dB Q_L, by hand, round 4)
        w, ew = width
        q, qe = c / w, c / w * math.hypot(ew / w, (ec or 0.0) / c)
        out["summary"] += "; between its half-power points it is %s wide, from the points: Q loaded ≈ %s" % (
            _fmt_pm(w, ew, x_unit), _fmt_pm(q, qe, ""))
        res("FWHM of the linear power (half-power points)", w, ew, x_unit)
        res("Q loaded (center / half-power width)", q, qe, "")
        out["params"].update({"FWHM of the linear power": [w, ew, x_unit], "Q": [q, qe, ""]})
        out["unfollowed"] = "Its loaded Q comes from its half-power points; fit a model that follows its shape " \
                            "(fit_run) for the rest (its coupling and internal Q)."
    res("noise (rms)", noise, None, y_unit)
    return out


def _phase_said(out: Dict[str, Any], xs: Any, ys: Any, x_name: str, y_name: str, x_unit: str, y_unit: str,
                period: float) -> Dict[str, Any]:
    """A phase (phase_period), told without a line shape: unwrapped along x; its slope with one level on each side of
    a swing (the edges' fifths, a common slope: a resonance's swing would tilt a single line), along a frequency an
    electrical delay (s); a swing between the two levels that stands out of the noise, its size and where the phase
    changes fastest (the resonance's place); never a FWHM, a Q, a glitch at a wrap, nor a line to extend. A phase too
    noisy to unwrap says so. Its width and Q come from the magnitude, or a complex fit with the delay in it."""
    np = _np()
    n = xs.size
    out["phase"] = True

    def res(name: str, value: float, err: Optional[float], unit: str) -> None:
        out["results"].append({"name": name, "value": _fmt_pm(value, err, unit), **_numeric(value, err, unit)})
    steps = np.diff(ys)
    wraps = int(np.count_nonzero(np.round(steps / period)))
    u = _unwrapped_robust(np, ys, period)
    sigma = noise_estimate(u.tolist()) if n >= 5 else 0.0
    out["scatter"] = sigma
    out["span"] = float(np.ptp(u))
    factor, base = _base(x_unit)
    hz = base == "Hz"
    if n < 6 or sigma > 0.15 * period:   # noise near a quarter turn per point: no unwrapping tells a delay from it
        out["kind"] = "flat"
        out["summary"] = "%s shows no phase above its noise (%s per point%s): nothing to unwrap or tell a delay from" \
            % (y_name, si(sigma, y_unit), "" if n >= 6 else ", %d points" % n)
        res("noise (rms, point to point)", sigma, None, y_unit)
        return out
    xm = float(xs.mean())
    h = float(np.max(np.abs(xs - xm))) or 1.0
    dx = (xs - xm) / h   # normalised: a slope per Hz beside two levels lost its error to rounding
    line = _linear(dx, u)
    if line is None:
        out["kind"] = "flat"
        out["summary"] = "%s: its points share one x, so no delay is told" % y_name
        return out
    a0, b0 = line["values"]
    slope, eslope = b0 / h, line["errors"][1] / h
    out["kind"] = "phase"
    swung, swing, untold = "", None, False
    if n >= 12:
        # where it changes fastest beside the line (a resonance's swing), then a slope with the swing's own arctan
        # beside it (a transmission resonator's phase), kept where it beats the line by far more than noise would:
        # a line alone takes the swing for a slope (a 50 ns delay read 134 ns) and the edges' slope takes in its tails
        # where the window spans few line widths (Priya's zoom, 58 ns). Only the delay, the swing and its place are
        # said, never its width: that would be a Q from the phase
        m = max(3, min(61, n // 40 // 2 * 2 + 1))
        sm = _running_median(np, u - (a0 + b0 * dx), m)
        w = max(2, n // 50)
        at = np.arange(n)
        jump = sm[np.minimum(at + w, n - 1)] - sm[np.maximum(at - w, 0)]
        k = int(np.argmax(np.abs(jump)))
        s0 = float(jump[k])
        step = _phase_step(np, dx, u, (b0, a0 - s0 / 2, a0 + s0 / 2, float(dx[k])), sigma, line["rms"], period)
        here = float(np.median(np.abs(np.diff(xs))))
        untold = step is UNTOLD
        if step is not None and not untold:
            (b, eb), (change, echange), (cn, ecn), g = step
            slope, eslope = b / h, eb / h
            c, ec = xm + cn * h, ecn * h
            if abs(g) * h < 2 * here:   # sharper than the step: placed between the two points it jumps between,
                # never closer, and half a turn either way is the same points
                lo, hi = max(0, k - 2 * w), min(n - 1, k + 2 * w)
                jumps = np.abs(np.diff((u - b * dx)[lo:hi + 1]))
                j = lo + int(np.argmax(jumps)) if jumps.size else k
                c, ec = (float(xs[j]) + float(xs[min(n - 1, j + 1)])) / 2, here / 2
                swung = "; on it, a swing of about %s within one step, at %s = %s: the resonance's phase, narrower " \
                        "than the step (refine around it to see it turn)" % (si(abs(change), y_unit), x_name,
                                                                            _fmt_pm(c, ec, x_unit))
            else:
                swung = "; on it, a swing of %s, steepest at %s = %s: the resonance's phase (its width and Q come " \
                        "from the magnitude, or a complex fit with the delay in it)" % (
                            _fmt_pm(change, echange, y_unit), x_name, _fmt_pm(c, ec, x_unit))
            out["swing_at"] = [c, ec, x_unit]
            swing = (change, echange, c, ec)
    said = "%s is a wrapped phase (%d wraps): unwrapped, it" % (y_name, wraps) if wraps else "%s" % y_name
    turned = slope * float(xs[-1] - xs[0])
    # (for _phase_untold, where the magnitude beside it says more: analyze_run)
    out["turned"] = [float(u[-1] - u[0]), said, sigma, [float(xs[0]), float(xs[-1])]]
    if untold:   # a swing the slope can't be told from: neither is said as a number (Priya's 2.5 MHz window, 259 ns)
        return _phase_untold(out, "the window (%s) is too narrow to tell them apart (widen it to several line "
                                  "widths)" % si(float(xs[-1] - xs[0]), x_unit), y_unit)
    if hz:   # φ = -turn · f · τ: a delay in seconds from the slope per Hz
        tau, etau = -slope / (period * factor), eslope / (period * factor)
        out["summary"] = "%s turns by %s over the sweep: an electrical delay of %s" % (
            said, si(turned, y_unit), _fmt_pm(tau, etau, "s"))
        res("electrical delay", tau, etau, "s")
    else:
        per = _per(y_unit, x_unit)
        out["summary"] = "%s changes by %s over the sweep (unwrapped: %s %s)" % (
            said, si(turned, y_unit), _fmt_pm(slope, eslope, ""), per)
        res("slope (unwrapped)", slope, eslope, "")
        out["results"][-1]["value"] = (out["results"][-1]["value"] + " " + per).strip()
        out["results"][-1]["unit"] = per
    if swing is not None:
        change, echange, c, ec = swing
        out["summary"] += swung
        res("phase swing", change, echange, y_unit)
        res("swing steepest at " + x_name, c, ec, x_unit)
    else:
        out["summary"] += "; no phase swing stands out of its noise (%s per point)" % si(sigma, y_unit)
    res("noise (rms, point to point)", sigma, None, y_unit)
    if float(np.median(np.abs(steps - period * np.round(steps / period)))) > 0.3 * period:
        out["flags"].append("the phase turns by %s between neighbouring points, near half a turn: a finer step makes "
                            "its unwrapping sure" % si(float(np.median(np.abs(np.diff(u)))), y_unit))
    return out


def _phase_untold(out: Dict[str, Any], why: str, unit: str) -> Dict[str, Any]:
    """A phase whose slope mixes the cables' delay with a resonance's swing it can't be told from (a window a few
    line widths wide): how far it turns, and why no delay is said from it."""
    turned, said, sigma = out["turned"][:3]
    out["summary"] = "%s turns by %s over the sweep, the cables' delay and the resonance's swing together: %s" % (
        said, si(turned, unit), why)
    out["phase_untold"] = True
    out.pop("swing_at", None)
    out["results"] = [{"name": "turn over the sweep", "value": si(turned, unit), **_numeric(turned, None, unit)},
                      {"name": "noise (rms, point to point)", "value": si(sigma, unit), **_numeric(sigma, None, unit)}]
    return out


def _narrow_line(out: Dict[str, Any], res: Callable[..., None], xs: Any, ys: Any, k: int, x_name: str, y_name: str,
                 x_unit: str, y_unit: str, noise: float, lines: bool) -> Dict[str, Any]:
    """A resonance's line narrower than the step between points: one point far above the noise of its neighbours.
    Where it is (within half a step) and how high, no width or Q, and the finer step that would show its shape."""
    np = _np()
    base = float(np.median(ys))
    height = float(ys[k]) - base
    here = min(float(xs[k] - xs[k - 1]), float(xs[k + 1] - xs[k]))
    out["kind"] = "peak" if height > 0 else "dip"
    out["summary"] = "%s has a %s narrower than the %s step at %s = %s (one point, %s %s the median of the trace, " \
                     "%.0fσ of its noise): its shape, width%s need a finer step around it" % (
                         y_name, out["kind"], si(here, x_unit), x_name, _fmt_pm(float(xs[k]), here / 2, x_unit),
                         si(abs(height), y_unit), "above" if height > 0 else "below", abs(height) / noise,
                         " and Q" if x_unit == "Hz" and not lines else "")
    res("center", float(xs[k]), here / 2, x_unit)
    res("height" if height > 0 else "depth", abs(height), noise, y_unit)
    res("noise (rms)", noise, None, y_unit)
    out["params"] = {"center": [float(xs[k]), here / 2, x_unit]}
    out["flags"].append("the %s is under-resolved (narrower than the %s step); use a step ≤ %s between %s and %s" % (
        out["kind"], si(here, x_unit), si(here / 20, x_unit), _at(float(xs[k]) - 2 * here, x_unit, here / 20),
        _at(float(xs[k]) + 2 * here, x_unit, here / 20)))
    return out


def _phase_step(np: Any, t: Any, u: Any, start: Tuple[float, float, float, float], noise: float, line_rms: float,
                period: float = 360.0) -> Any:
    """An unwrapped phase as a slope with an arctan swing on it (a transmission resonator's phase, t normalised to
    -1..1): ((slope, its error), (the swing, its error), (where, its error), the arctan's width), where it leaves only
    about the noise, its swing stands out, and it beats a straight line (line_rms: what that leaves) by far more than
    noise would let it anywhere along the sweep; None otherwise (no swing, a notch's loop). Its width is never told: a
    Q from the phase alone is no result (the magnitude, or a complex fit, gives it)."""
    from .fitting import FitError, f_sf, least_squares
    b, a1, a2, c = start
    n = t.size
    best = None
    # from the swing the points show, and from half a turn either way with the slope that leaves (a slope fitted
    # beside a swing it took for part of itself stopped at a small swing and a delay five times the cables')
    tried = [(b, a2 - a1)] + [(b - (s - (a2 - a1)) / 2, s) for s in (-period / 2, period / 2)]
    for (b_start, s_start), g in ((bs, g) for bs in tried for g in (0.003, 0.02, 0.1)):
        try:
            sol = least_squares(lambda p: p[0] + p[1] * t + p[2] / math.pi * np.arctan((t - p[3]) / (abs(p[4]) + 1e-12))
                                - u, [(a1 + a2) / 2, b_start, s_start, c, g], max_iter=200)
        except (FitError, ZeroDivisionError, OverflowError, ValueError, np.linalg.LinAlgError):
            continue
        if sol.converged and np.all(np.isfinite(sol.p)) and (best is None or sol.cost < best.cost):
            best = sol
    if best is None or n <= 6:
        return None
    rss_line, rss = n * line_rms * line_rms, max(float(best.cost), 1e-300)
    if not rss_line > rss or f_sf(((rss_line - rss) / 3) / (rss / (n - 5)), 3, n - 5) * n > 1e-3:
        return None
    errs = np.sqrt(np.clip(np.diag(np.asarray(best.cov) * best.cost / (n - 5)), 0, None))
    p = best.p
    if not (math.sqrt(best.cost / n) <= 1.5 * noise and -1 < p[3] < 1 and np.all(np.isfinite(errs)) and
            abs(p[2]) > 5 * errs[2] and abs(p[2]) >= period / 4):   # (a resonance swings a quarter turn or more)
        # a swing the line misses by far more than noise, but whose size and the slope beside it the points can't
        # tell apart (a window of a few line widths): no delay is said from the slope (it read 259 ns for 50)
        return UNTOLD
    return (float(p[1]), float(errs[1])), (float(p[2]), float(errs[2])), (float(p[3]), float(errs[3])), float(p[4])


UNTOLD: Any = ()   # _phase_step: a swing is there, but it and the delay can't be told apart


def _valley(f: Dict[str, Any]) -> float:
    """How deep two lines dip between their centers, as a share of the lower one: about 0 where they merge into one
    (a flat-topped line fitted as two)."""
    np = _np()
    b, a1, c1, w1, a2, c2, w2 = f["_p"]
    sign = 1.0 if a1 > 0 else -1.0
    between = sign * (_double(np.linspace(min(c1, c2), max(c1, c2), 101), f["_p"]) - b)
    low = float((sign * (_double(np.array([c1, c2]), f["_p"]) - b)).min())
    return (low - float(between.min())) / low if low > 0 else 0.0


def _height(f: Dict[str, Any]) -> float:
    """A line's height in the curve's own units (dB for a line in dB, fitted in linear power)."""
    b, a = f["values"][0], f["values"][1]
    if not f.get("on_power"):
        return abs(a)
    return abs(10 * math.log10((b + a) / b)) if b > 0 and b + a > 0 else math.inf


def _double_starts(np: Any, single: Dict[str, Any], x: Any, y: Any) -> List[List[float]]:
    """Where to start two lines from the best one (normalised as fit() will): the second where the one leaves most
    behind of its own sign, or the one split in two (a doublet fitted as one broad line). The second started where it
    left most of either sign: one line as wide as a doublet of dips overshoots beside them, and the second started as a
    peak, as in fitting's double_lorentzian (field report 2026-11-17)."""
    xc, xs_, yc, ys_ = single["_norm"]
    b, a, c, w = single["_p"]
    w = abs(w)
    us, vs = (x - xc) / xs_, ((10 ** (y / 10) if single.get("on_power") else y) - yc) / ys_
    rest = vs - b - a / (1 + ((us - c) / (w / 2 + 1e-12)) ** 2)
    sign = -1.0 if a < 0 else 1.0
    k = int(np.argmax(sign * rest))
    a2 = float(rest[k]) if sign * rest[k] > 0 else 0.3 * a   # none of its sign left: a small one beside it
    return [[b, a, c, w, a2, float(us[k]), w],
            [b, 0.8 * a, c - w / 4, w / 2, 0.8 * a, c + w / 4, w / 2]]


def _width_flags(out: Dict[str, Any], lines: Sequence[Tuple[float, float]], step: float, xs: Any,
                 x_unit: str) -> None:
    """A line narrower than a few steps where it lies (with where to refine, in digits that tell the ends apart), or
    one that reaches past the sweep."""
    from .fitting import local_step
    for c, w in lines:
        here = local_step(_np(), xs, c, w) if step else 0.0
        if here and w < 4 * here:
            out["flags"].append("the %s is under-resolved (FWHM %s ≈ %.1f steps); use a step ≤ %s between %s and %s"
                                % (out["kind"], si(w, x_unit), w / here, si(w / 5, x_unit),
                                   _at(c - 2 * w, x_unit, w / 5), _at(c + 2 * w, x_unit, w / 5)))
            break
    if any(c - w / 2 < xs[0] or c + w / 2 > xs[-1] for c, w in lines):
        out["flags"].append("the %s reaches the edge of the sweep; widen the range to see its full shape" % out["kind"])


def _two_lines(out: Dict[str, Any], res: Callable[..., None], f: Dict[str, Any], on_power: bool, x_name: str,
               y_name: str, x_unit: str, y_unit: str) -> None:
    """Two lines: where each is, how far apart, how wide and deep."""
    v, e = f["values"], f["errors"]
    b, eb = v[0], e[0]
    (c1, ec1, w1, ew1, a1, ea1), (c2, ec2, w2, ew2, a2, ea2) = sorted(
        [(v[2], e[2], v[3], e[3], v[1], e[1]), (v[5], e[5], v[6], e[6], v[4], e[4])])
    out["kind"] = "peak" if a1 > 0 else "dip"
    out["lines"] = 2
    mid, emid = (c1 + c2) / 2, 0.5 * math.hypot(ec1, ec2)
    gap, egap = c2 - c1, math.hypot(ec1, ec2)
    width = "FWHM of the linear power" if on_power else "FWHM"
    out["summary"] = "%s has two %ss, at %s = %s and %s (%s apart, centred at %s; %s %s and %s; two Lorentzians%s, " \
                     "R² %.3f)" % (y_name, out["kind"], x_name, _fmt_pm(c1, ec1, x_unit), _fmt_pm(c2, ec2, x_unit),
                                   _fmt_pm(gap, egap, x_unit), _fmt_pm(mid, emid, x_unit), width, si(w1, x_unit),
                                   si(w2, x_unit), " on 10^(dB/10)" if on_power else "", f["r2"])
    depth = "height" if a1 > 0 else "depth"
    linear = "" if on_power else y_unit   # a power below zero (forced, or within its error) stays in linear values
    for k, (c, ec, w, ew, a, ea) in enumerate(((c1, ec1, w1, ew1, a1, ea1), (c2, ec2, w2, ew2, a2, ea2)), 1):
        res("center %d" % k, c, ec, x_unit)
        res("%s %d" % (width, k), w, ew, x_unit)
        if on_power and b > 0 and (b + a) / b > 0:
            res("%s %d" % (depth, k), abs(10 * math.log10((b + a) / b)), abs(10 / math.log(10) * ea / (b + a)), "dB")
        else:
            res("%s %d" % (depth, k), abs(a), ea, linear)
    res("splitting", gap, egap, x_unit)
    if on_power and b > 0:
        res("background", 10 * math.log10(b), 10 / math.log(10) * eb / b, y_unit)
    else:
        res("background", b, eb, linear)
    out["params"] = {"center": [mid, emid, x_unit], "splitting": [gap, egap, x_unit], width + " 1": [w1, ew1, x_unit],
                     width + " 2": [w2, ew2, x_unit]}


def _bend(out: Dict[str, Any], res: Callable[..., None], q: Dict[str, Any], xs: Any, ys: Any, x_name: str,
          y_name: str, x_unit: str, y_unit: str, noise: float) -> None:
    """A parabola: where it turns and from what level, and how much it changes across the sweep (for a
    magnetoresistance: rises as B², +125 % at 2.5 T). "Both sides" only of a turn well inside the sweep (a kinked
    line has its "minimum" near an end: then it rises or falls between the levels measured at the ends), and a share
    only of a level well above zero."""
    (xv, yv, k), (exv, eyv, ek) = q["values"], q["errors"]
    lo, hi = float(xs[0]), float(xs[-1])
    far = lo if abs(lo - xv) > abs(hi - xv) else hi
    at_far = yv + k * (far - xv) ** 2
    out["kind"] = "quadratic"
    turn = "minimum" if k > 0 else "maximum"
    grows = "rises" if k > 0 else "falls"
    # a share of a level in dB means nothing, nor of one near or below zero (+595 % of -0.84)
    relative = yv > 5 * max(noise, 1e-300) and yv > 0.02 * abs(at_far - yv) and not _db(y_unit)
    change = "%+.0f%% at %s = %s" % (100 * (at_far - yv) / yv, x_name, si(far, x_unit)) if relative else \
        "%s at %s = %s" % (si(at_far, y_unit), x_name, si(far, x_unit))
    at_zero = lo <= 0 <= hi and abs(xv) < max(3 * exv, 0.01 * (hi - lo))   # even in x (a magnetoresistance in B)
    curving = not (at_zero or lo + 0.15 * (hi - lo) < xv < hi - 0.15 * (hi - lo))
    # a parabola that misses the curve's shape, by far more than its noise and in long stretches (a peak's flank, at
    # R² 0.9968): its curvature is no result of the sample's, and never a report's headline ("curvature 2.00 µV/V²")
    rough = noise > 0 and q["rms"] > 2 * noise and _runs_z(ys - (yv + k * (xs - xv) ** 2)) < -3
    if not curving:
        if at_zero:
            out["summary"] = "%s %s as %s² from %s at %s = 0: %s (quadratic fit, R² %.4f)" % (
                y_name, grows, x_name, si(yv, y_unit), x_name, change, q["r2"])
        else:
            out["summary"] = "%s %s quadratically on both sides of a %s of %s at %s = %s: %s (quadratic fit, " \
                             "R² %.4f)" % (y_name, grows, turn, si(yv, y_unit), x_name, _fmt_pm(xv, exv, x_unit),
                                           change, q["r2"])
        res(turn, yv, eyv, y_unit)
        res("at " + x_name, xv, exv, x_unit)
    else:   # its turn outside the sweep or near an end: a curving rise or fall
        relative = False
        y_lo, y_hi = float(ys[0]), float(ys[-1])
        out["summary"] = "%s %s with %s from %s to %s, curving (quadratic fit, R² %.4f)" % (
            y_name, "rises" if y_hi > y_lo else "falls", x_name, si(y_lo, y_unit), si(y_hi, y_unit), q["r2"])
        # where it would turn, for the next step (never "its curvature"): past the end a parabola that follows it
        # bends toward; one that doesn't says nothing of where (a flank's parabola turned below 0 V, its peak at 1.5 V).
        # One that turns inside the sweep, near an end, turns there: a minimum at 1 V of 0 to 10 V was "it curves
        # without turning inside the sweep"
        if rough or not lo < xv < hi:
            out["turns_beyond"] = "beyond %s to %s" % (si(lo, x_unit), si(hi, x_unit)) if rough else \
                "past %s" % si(hi, x_unit) if xv > (lo + hi) / 2 else "below %s" % si(lo, x_unit)
    curvature = _per(y_unit, x_unit, "²")
    if rough:
        out["flags"].append("a parabola doesn't follow its shape closely (what it leaves runs in long stretches, %.0f "
                            "times the noise): its curvature is no result" % (q["rms"] / noise))
    if curving and hi > lo:   # a curving rise or fall told first by its ends as measured, then their ratio (an R(T)'s
        # residual resistance ratio) and mean slope; its curvature last (Larsen's teaching R(T) headed "curvature 76
        # mΩ/K²", Hana's "706 mΩ/K²": a student needs R at base, R at the top and their ratio)
        y0, y1 = float(ys[0]), float(ys[-1])
        for end, at, level in (("low", lo, y0), ("high", hi, y1)):
            res("at %s = %s" % (x_name, si(at, x_unit)), level, noise if noise > 0 else None, y_unit)
            out["results"][-1]["end"] = end
        if y0 > 0 and y1 > 0 and not _db(y_unit):
            res("ratio of its ends (at %s / at %s)" % (si(hi, x_unit), si(lo, x_unit)), y1 / y0, None, "")
        res("mean slope (its ends)", (y1 - y0) / (hi - lo), math.sqrt(2) * noise / (hi - lo) if noise > 0 else None,
            "")
        out["results"][-1]["value"] = (out["results"][-1]["value"] + " " + _per(y_unit, x_unit)).strip()
        out["results"][-1]["unit"] = _per(y_unit, x_unit)
    if not rough:
        # the coefficient a of a·(x - x0)², half of d²y/dx², said as such ("curvature 666 mΩ/K²" read as d²R/dT²: Wei)
        res("curvature (half of d²y/dx²)", k, ek, "")
        out["results"][-1]["value"] = (out["results"][-1]["value"] + " " + curvature).strip()
        out["results"][-1]["unit"] = curvature
    if relative:
        res("change at %s = %s" % (x_name, si(far, x_unit)), 100 * (at_far - yv) / yv, None, "%")
    # a turn outside the sweep (or at its end) is the parabola's extrapolation, no place nor level the points measured:
    # a trend of it across rows ("minimum rises by 15.5 µV") followed a vertex at 30 K of a sweep to 9 K
    out["params"] = {} if curving and (rough or not lo < xv < hi) else \
        {"vertex": [xv, exv, x_unit], turn: [yv, eyv, y_unit]}
    if not rough:
        out["params"] = dict({"curvature": [k, ek, curvature]}, **out["params"])


def _updown(xs: Sequence[float], ys: Sequence[float]) -> Optional[Tuple[float, float, float, int]]:
    """A sweep that went out and came back over the same x (back:, a ramp up and down): (the largest difference
    between its up and down readings at one x, where, the least it must reach to be more than noise, how many x
    both share); None for one that didn't. Each way is a stretch of three points or more in one direction (a step
    much smaller than the sweep's own, a read-back's jitter or a hold at the turn, turns none), so a sweep repeated
    from its start (repeat: without back:) has no way down: its jump back to the start is one step, and paired one
    repeat with another made "hysteresis ... 78% of the signal" of a flat lock-in's noise."""
    n = len(xs)
    if n < 6:
        return None
    steps = [b - a for a, b in zip(xs, xs[1:])]
    moving = sorted(abs(s) for s in steps if s)
    if not moving:
        return None
    small = 0.5 * moving[len(moving) // 2]
    ways: Dict[int, List[int]] = {1: [], -1: []}   # the indices of the points on each way
    start, sign, moves = 0, 0, 0
    for i, s in enumerate(steps + [0.0]):
        here = 0 if abs(s) < small else (1 if s > 0 else -1)
        if i < len(steps) and (here == 0 or sign in (0, here)):
            sign = sign or here
            moves += here != 0
            continue
        # three points or more with two real moves: a way, its turns on both. A repeat's jump back to its start and a
        # small first step after it (-5 ps to 0 ps, under half the median step) made a "way down" of 1800, -5, 0 ps,
        # and Kenji's repeated noise "hysteresis ... 72%"
        if sign and i - start >= 2 and moves >= 2:
            ways[sign] += range(start, i + 1)
        start, sign, moves = i, here, int(here != 0)
    if not ways[1] or not ways[-1]:
        return None
    # up and down matched at the same x to a thousandth of the sweep's finest step, whatever x's size (to 12
    # decimals, a delay stepped by 20 fs paired each point with another's); each way's repeats averaged
    q = moving[0] / 1000

    def mean_at(idx: List[int]) -> Dict[int, float]:
        at: Dict[int, List[float]] = {}
        for i in idx:
            at.setdefault(round(xs[i] / q), []).append(ys[i])
        return {k: sum(v) / len(v) for k, v in at.items()}
    up, down = mean_at(ways[1]), mean_at(ways[-1])
    common = [x for x in up if x in down]
    if len(common) < 3:
        return None
    d, at = max((abs(up[x] - down[x]), x * q) for x in common)
    sigma = max(noise_estimate([up[x] for x in sorted(up)]), noise_estimate([down[x] for x in sorted(down)]))
    # each difference is of two noisy readings (√2 their noise), and the largest of many reaches further by chance
    # (look-elsewhere): the sim's 2 mK thermometer read "hysteresis ... 8.5 mK (79% of the signal)"
    floor = (3 + math.sqrt(2 * math.log(len(common)))) * math.sqrt(2) * sigma
    return d, at, floor, len(common)


def hysteresis(xs: Sequence[float], ys: Sequence[float], x_unit: str, y_unit: str) -> Optional[str]:
    """For a there-and-back sweep: the largest up/down difference at the same x, if more than noise makes, told
    against how much the reading changes over the sweep (not its level: 15.79 nV was "7% of the signal" of a 1.2 µV
    reading)."""
    found = _updown(xs, ys)
    if found is None:
        return None
    d, at, floor, _ = found
    span = max(ys) - min(ys) or 1e-300
    if d <= max(floor, 0.02 * span):
        return None
    return "hysteresis: up and down sweeps differ by up to %s at %s (%.0f%% of the %s it changes over the sweep)" % (
        si(d, y_unit), si(at, x_unit), 100 * d / span, si(span, y_unit))


def _agree(xs: Sequence[float], ys: Sequence[float], y_unit: str) -> str:
    """For a there-and-back sweep without hysteresis, that it has none, in words for its summary ("" for a sweep that
    went one way): a sweep with back: was fitted both ways at once and never said whether they agreed."""
    found = _updown(xs, ys)
    if found is None:
        return ""
    d, _, floor, _ = found
    if d <= floor:
        return "its up and down sweeps agree within the noise (largest difference %s)" % si(d, y_unit)
    return "its up and down sweeps agree to within %s (%.1f%% of the %s it changes over the sweep)" % (
        si(d, y_unit), 100 * d / (max(ys) - min(ys) or 1e-300), si(max(ys) - min(ys), y_unit))

# ---------------------------------------------------------------------------- a read-back of the swept set point


def tracks(axis: Dict[str, str], measure: Dict[str, str], xs: Sequence[Any], ys: Sequence[Any],
           readbacks: Optional[Dict[str, str]] = None) -> bool:
    """Whether a reading is the swept axis itself, or the read-back of its set point: the card says so (readbacks),
    or it is the same instrument's reading in the same unit that follows the set value about one to one."""
    if measure["key"] == axis["key"] or (readbacks or {}).get(axis["key"]) == measure["key"]:
        return True
    if axis["key"].split(".")[0] != measure["key"].split(".")[0] or not axis.get("unit") or \
            axis.get("unit") != measure.get("unit"):
        return False
    x, y, _ = _clean(xs, ys)
    lin = _linear(x, y) if x.size >= 3 else None
    return bool(lin) and 0.8 <= lin["values"][1] <= 1.25 and lin["r2"] > 0.9


def _tracking(xs: Sequence[Any], ys: Sequence[Any], axis: Dict[str, str], measure: Dict[str, str]) -> Dict[str, Any]:
    """A read-back against its set point: how closely it followed, not a fit (a fit of a set point's read-back
    against it says only that the instrument did what it was told)."""
    np = _np()
    x, y, total = _clean(xs, ys)
    xn, yn, unit = axis["key"], measure["key"], measure.get("unit", "")
    out: Dict[str, Any] = {"x": xn, "y": yn, "kind": "tracking", "results": [], "flags": [], "fit": None}
    if x.size < 2:
        out["summary"] = "%s: too few points to compare with %s" % (yn, xn)
        return out
    d = y - x
    k = int(np.argmax(np.abs(d)))
    noise = noise_estimate(y)
    same = yn == xn
    scale = max(float(np.ptp(x)), float(np.max(np.abs(x))), 1e-300)
    if abs(float(d[k])) <= 1e-9 * scale:
        # differences a billionth of the values: the numbers' rounding, never a "tracking error of 49.82 fm" (Kenji)
        out["summary"] = "%s %s exactly (their differences are below a billionth of its range: rounding)" % (
            yn, "(as read back) follows %s" % xn if same else "is the read-back of %s and follows it" % xn)
        out["results"] = [{"name": "largest difference from the set value", "value": "none (rounding)",
                           **_numeric(0.0, None, unit)}]
        return out
    out["summary"] = "%s %s %s: largest difference %s at %s = %s, mean %s" % (
        yn, "(as read back) follows" if same else "is the read-back of", xn + (" (as set)" if same else ""),
        si(float(d[k]), unit), xn, si(float(x[k]), axis.get("unit", "")), si(float(d.mean()), unit))
    out["results"] = [{"name": "largest difference from the set value", "value": si(float(d[k]), unit),
                       **_numeric(float(d[k]), None, unit)},
                      {"name": "mean difference", "value": si(float(d.mean()), unit),
                       **_numeric(float(d.mean()), None, unit)}]
    span_x, span_y = float(np.ptp(x)), float(np.ptp(y))
    if span_x > 0 and span_y < 0.1 * span_x:
        out["flags"].append("%s stayed between %s and %s while %s went from %s to %s: the sweep did not reach it" % (
            yn, si(float(y.min()), unit), si(float(y.max()), unit), xn, si(float(x[0]), axis.get("unit", "")),
            si(float(x[-1]), axis.get("unit", ""))))
    elif abs(float(d[k])) > max(0.05 * span_x, 5 * noise):
        out["flags"].append("%s lagged or missed the set value by up to %s (at %s = %s): points may not have been "
                            "measured where the plan says" % (yn, si(abs(float(d[k])), unit), xn,
                                                               si(float(x[k]), axis.get("unit", ""))))
    return out

# ---------------------------------------------------------------------------- a map (two swept axes)


def _box3(np: Any, a: Any) -> Tuple[Any, Any]:
    """3 x 3 sums of the finite values and how many there were."""
    ok = np.isfinite(a)
    v = np.where(ok, a, 0.0)
    pv, pk = np.pad(v, 1), np.pad(ok.astype(float), 1)
    h, w = a.shape
    s = sum(pv[i:i + h, j:j + w] for i in range(3) for j in range(3))
    c = sum(pk[i:i + h, j:j + w] for i in range(3) for j in range(3))
    return s, c


def _profiles(np: Any, outs: Any, ins: Any, z: Any, x_axis: Dict[str, str], y_axis: Dict[str, str],
              measure: Dict[str, str], deadline: Optional[float], flags: Optional[List[str]] = None) -> List[str]:
    """How a map varies along each axis, averaged over the other: the profiles that show more than noise, each in
    the words of its own analysis ("along magnet.B it rises as magnet.B²..."); a profile's peak that runs off the
    map's edge is flagged in `flags` (Sofia's gate map, its right flank past 2 V, was "no problems found")."""
    out = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)   # a row or column with no numbers averages to NaN
        means = ((x_axis, y_axis, ins, np.nanmean(z, axis=0)), (y_axis, x_axis, outs, np.nanmean(z, axis=1)))
    for along, over, values, profile in means:
        s = analyze_curve(list(values), profile.tolist(), along["key"], measure["key"], along.get("unit", ""),
                          measure.get("unit", ""), deadline=deadline)
        if s["kind"] in ("flat", "steady", "none"):
            continue
        _off_edge(s, list(values), along["key"], along.get("unit", ""))
        if flags is not None:
            flags += [f for f in s["flags"] if " runs off the sweep's " in f]
        text = s["summary"]
        text = text[len(measure["key"]) + 1:] if text.startswith(measure["key"] + " ") else text
        out.append("along %s (averaged over %s) it %s" % (along["key"], over["key"], text))
    return out


def analyze_map(outs: Sequence[float], ins: Sequence[float], z: Any, x_axis: Dict[str, str], y_axis: Dict[str, str],
                measure: Dict[str, str], deadline: Optional[float] = None) -> Dict[str, Any]:
    """A measured value over two swept axes, looked at as an image (x: the inner axis, y: the outer). Spots are
    places a 3 x 3 neighbourhood stands out from the map's own noise by more than noise alone would reach anywhere in
    a map of this many points (look-elsewhere); the brightest is fitted with a 2-D Gaussian. A "spot" wider than the
    map is the map's trend, told along each axis instead."""
    np = _np()
    from .fitting import FitError, least_squares
    xk, yk, zk = x_axis["key"], y_axis["key"], measure["key"]
    xu, yu, zu = x_axis.get("unit", ""), y_axis.get("unit", ""), measure.get("unit", "")
    ins_a, outs_a = np.asarray(ins, dtype=float), np.asarray(outs, dtype=float)
    out: Dict[str, Any] = {"x": xk, "y": zk, "kind": "map", "results": [], "flags": [], "fit": None,
                           "map": {"x": xk, "y": yk}}

    def res(name: str, value: float, err: Optional[float], unit: str) -> None:
        out["results"].append({"name": name, "value": _fmt_pm(value, err, unit), **_numeric(value, err, unit)})
    finite = np.isfinite(z)
    count = int(finite.sum())
    if count < 16:
        out["kind"] = "none"
        out["summary"] = "%s: too few points with numbers to look at as a map (%d)" % (zk, count)
        return out
    bg = float(np.median(z[finite]))
    d2 = z[:, 2:] - 2 * z[:, 1:-1] + z[:, :-2]
    sigma = _mad_sigma(d2[np.isfinite(d2)]) / math.sqrt(6) if np.isfinite(d2).any() else 0.0
    if sigma <= 0:   # a map without point-to-point noise (simulated): any real structure counts
        sigma = max(float(np.ptp(z[finite])) * 1e-9, 1e-300)
    s, c = _box3(np, z - bg)
    with np.errstate(invalid="ignore", divide="ignore"):
        sig = np.where(c > 0, s / np.maximum(c, 1) / (sigma / np.sqrt(np.maximum(c, 1))), 0.0)
    sig = np.where(finite, sig, 0.0)
    threshold = math.sqrt(2 * math.log(count)) + 3   # noise alone reaches about sqrt(2 ln N) somewhere
    sign = 1.0 if sig.max() >= -sig.min() else -1.0
    t = sign * sig
    pad = np.pad(t, 1, constant_values=-np.inf)
    h, w = t.shape
    neighbours = np.max([pad[i:i + h, j:j + w] for i in range(3) for j in range(3) if (i, j) != (1, 1)], axis=0)
    peaks = np.argwhere((t >= neighbours) & (t > threshold))
    order = np.argsort(-t[peaks[:, 0], peaks[:, 1]]) if peaks.size else []
    spots = [tuple(peaks[i]) for i in order][:10]
    res("background (median)", bg, None, zu)
    res("noise (rms, point to point)", sigma, None, zu)
    xi = lambda i: float(np.interp(i, np.arange(ins_a.size), ins_a))     # noqa: E731  index -> axis value
    yi = lambda i: float(np.interp(i, np.arange(outs_a.size), outs_a))   # noqa: E731

    def structured() -> Dict[str, Any]:
        """No localised spot: what the map does along each axis, else its largest and lowest place."""
        k = np.unravel_index(int(np.nanargmax(np.abs(np.where(finite, z - bg, np.nan)))), z.shape)
        out["kind"] = "structured map"
        from .maps import peak_results   # its peak heads its results, never its median (Sofia, F023)
        out["results"][:0] = peak_results(outs_a, ins_a, z, x_axis, y_axis, measure)
        along = _profiles(np, outs_a, ins_a, z, x_axis, y_axis, measure, deadline, out["flags"])
        if along:
            out["summary"] = "%s varies across the map without a localised spot: %s" % (zk, "; ".join(along))
        else:
            out["summary"] = ("%s varies across the map without a localised spot: %s at %s = %s, %s = %s; range %s "
                              "to %s" % (zk, "largest" if z[k] >= bg else "lowest", xk, si(xi(k[1]), xu), yk,
                                         si(yi(k[0]), yu), si(float(np.nanmin(z)), zu), si(float(np.nanmax(z)), zu)))
        res("lowest", float(np.nanmin(z)), None, zu)
        res("largest", float(np.nanmax(z)), None, zu)
        return out
    if not spots:
        yy, xx = np.nonzero(finite)
        a = np.column_stack([xx, yy, np.ones_like(xx)]).astype(float)
        coef, *_ = np.linalg.lstsq(a, z[finite], rcond=None)
        rest = z[finite] - a @ coef
        biggest = float(t.max())
        if float(rest.std()) < 2 * sigma and abs(coef[0] * w) + abs(coef[1] * h) < 5 * sigma:
            out["kind"] = "flat"
            out["summary"] = ("%s shows no feature above the noise across the map (largest excursion %.1fσ; noise "
                              "alone reaches about %.1fσ somewhere in %d points)" % (zk, biggest,
                                                                                    threshold - 3, count))
            return out
        return structured()
    i0, j0 = spots[0]
    out["kind"] = "spot" if sign > 0 else "dark spot"
    # a window around the brightest spot, as wide as the part above half its height (at least 9 x 9 points)
    above = (sign * (z - bg) > 0.5 * sign * (z[i0, j0] - bg)) & finite
    half = max(4, int(3 * math.sqrt(max(1, int(above[max(0, i0 - 10):i0 + 11, max(0, j0 - 10):j0 + 11].sum())) / math.pi)))
    r0, r1, c0, c1 = max(0, i0 - half), min(h, i0 + half + 1), max(0, j0 - half), min(w, j0 + half + 1)
    sub = z[r0:r1, c0:c1]
    yy, xx = np.mgrid[r0:r1, c0:c1]
    ok = np.isfinite(sub)
    X, Y, Z = xx[ok].astype(float), yy[ok].astype(float), sub[ok]
    amp0 = float(z[i0, j0] - bg)
    width0 = max(1.5, 2 * math.sqrt(max(1, int(above[r0:r1, c0:c1].sum())) / math.pi))
    p0 = [bg, amp0, float(j0), float(i0), width0, width0]

    def model(p: Any) -> Any:
        return p[0] + p[1] * np.exp(-4 * math.log(2) * (((X - p[2]) / p[4]) ** 2 + ((Y - p[3]) / p[5]) ** 2))
    fitted = None
    if Z.size >= 8:
        try:
            sol = least_squares(lambda p: model(p) - Z, p0, lower=[-np.inf, -np.inf, c0 - 1, r0 - 1, 0.3, 0.3],
                                upper=[np.inf, np.inf, c1, r1, 4.0 * half, 4.0 * half], deadline=deadline)
            dof = max(1, Z.size - 6)
            err = np.sqrt(np.clip(np.diag(sol.cov) * sol.cost / dof, 0, None))
            if np.all(np.isfinite(sol.p)) and np.all(np.isfinite(err)):
                fitted = (sol.p, err)
        except (FitError, ValueError, np.linalg.LinAlgError):
            fitted = None
    dx = float(np.median(np.abs(np.diff(ins_a)))) if ins_a.size > 1 else 1.0
    dy = float(np.median(np.abs(np.diff(outs_a)))) if outs_a.size > 1 else 1.0
    if fitted is not None and (abs(fitted[0][4]) * dx > float(np.ptp(ins_a)) or
                               abs(fitted[0][5]) * dy > float(np.ptp(outs_a))):
        out["results"] = out["results"][:2]   # wider than the map along an axis: its trend, not a spot
        return structured()
    if fitted is not None:
        p = fitted[0]
        # a "spot" whose centre sits on the map's edge along an axis it spans half of is the map rising toward that
        # edge (a magnetoresistance's B², a ridge along the other axis), no spot: told along each axis. Tomás's gate x
        # field map was "a spot at magnet.B = -986 mT ... widen it" where R_xx rose as B² at every gate
        edge_x = not (1 <= p[2] <= w - 2) and abs(p[4]) > 0.5 * (w - 1)
        edge_y = not (1 <= p[3] <= h - 2) and abs(p[5]) > 0.5 * (h - 1)
        if edge_x or edge_y:
            out["results"] = out["results"][:2]
            return structured()
    if fitted is not None:
        p, e = fitted
        cx, cy = xi(p[2]), yi(p[3])
        ecx, ecy = e[2] * dx, e[3] * dy
        # along an axis the map steps over in under 2 points across the spot, no fit places it better than the step: its
        # centre is the measured point's, within half a step (a 2-D Gaussian on 2 V steps put a CNP at 1.708 ± 0.018 V,
        # 11 of its errors from the 1.500 V the fine map found, Tomás)
        coarse = [k for k, wid in ((xk, abs(p[4])), (yk, abs(p[5]))) if wid < 2]
        if xk in coarse:
            cx, ecx = xi(j0), dx / 2
        if yk in coarse:
            cy, ecy = yi(i0), dy / 2
        out["summary"] = ("%s has a %s at %s = %s, %s = %s (FWHM %s × %s; 2-D Gaussian, %.0fσ above the noise, which "
                          "alone reaches about %.1fσ somewhere in %d points%s)" % (
                              zk, out["kind"], xk, _fmt_pm(cx, ecx, xu), yk, _fmt_pm(cy, ecy, yu),
                              si(abs(p[4]) * dx, xu), si(abs(p[5]) * dy, yu), float(t[i0, j0]), threshold - 3, count,
                              "; along %s the map is too coarse to place it closer than the point measured" %
                              " and ".join(coarse) if coarse else ""))
        res("center " + xk, cx, ecx, xu)
        res("center " + yk, cy, ecy, yu)
        res("FWHM along " + xk, abs(p[4]) * dx, e[4] * dx, xu)
        res("FWHM along " + yk, abs(p[5]) * dy, e[5] * dy, yu)
        res("height" if p[1] > 0 else "depth", abs(p[1]), e[1], zu)
        out["params"] = {"center": [cx, e[2] * dx, xu], "height": [abs(p[1]), e[1], zu]}
        if min(abs(p[4]), abs(p[5])) < 2:
            out["flags"].append("the %s is under-resolved (FWHM under 2 points): use a finer step around it" % out["kind"])
        if not (1 <= p[2] <= w - 2 and 1 <= p[3] <= h - 2):
            out["flags"].append("the %s sits at the edge of the map; widen it to see the whole spot" % out["kind"])
    else:
        out["summary"] = "%s has a %s at %s = %s, %s = %s (%.0fσ above the noise, which alone reaches about %.1fσ " \
                         "somewhere in %d points; the 2-D Gaussian did not fit)" % (
                             zk, out["kind"], xk, si(xi(j0), xu), yk, si(yi(i0), yu), float(t[i0, j0]),
                             threshold - 3, count)
        res("at " + xk, xi(j0), None, xu)
        res("at " + yk, yi(i0), None, yu)
    res("significance (σ, 3 x 3 points)", float(t[i0, j0]), None, "")
    if len(spots) > 1:
        out["kind"] = "spots"
        out["summary"] += "; %d more above the threshold, at %s" % (len(spots) - 1, "; ".join(
            "%s = %s, %s = %s" % (xk, si(xi(j), xu), yk, si(yi(i), yu)) for i, j in spots[1:4]))
        res("spots found", float(len(spots)), None, "")
    return out


def map_grid(rows: List[Dict[str, Any]], outer: str, inner: str, key: str) -> Optional[Tuple[List[float], List[float], Any]]:
    """A run's points as a grid for analyze_map, when both axes take at least MAP_MIN values and the points fill at
    least half of it."""
    from .pictures import grid_of
    grid = grid_of(rows, outer, inner, key)
    if grid is None:
        return None
    outs, ins, z = grid
    if len(outs) < MAP_MIN or len(ins) < MAP_MIN or len(rows) < 0.5 * len(outs) * len(ins):
        return None
    return grid

# ---------------------------------------------------------------------------- what the run measured


def _recorded(fit: Dict[str, Any], rows: List[Dict[str, Any]], swept: str, x_key: str, start: float
              ) -> List[Any]:
    """A fit in ohms, in the reading's own units to draw over it: R over start (the chain's factor), or where the run
    swept the excitation itself (swept: its key), R times the excitation's setting over start: the curve's one
    setting, or each x's where the excitation is x (with its sign, as R was worked out). Else nothing is drawn."""
    if not swept:
        return [y / start if _number(y) else y for y in fit["y"]]
    own = {r[swept] for r in rows if _number(r.get(swept))}
    if len(own) == 1:
        return [y * min(own) / start if _number(y) else y for y in fit["y"]]
    if swept == x_key:
        xs, ys = fit["x"], fit["y"]
        if len(xs) == 2 and all(_number(v) for v in xs + ys) and xs[1] != xs[0]:
            # a straight line in R curves in the reading: drawn at many points, not its two ends
            grid = _np().linspace(xs[0], xs[1], FIT_POINTS)
            ys = (ys[0] + (ys[1] - ys[0]) * (grid - xs[0]) / (xs[1] - xs[0])).tolist()
            xs = fit["x"] = grid.tolist()
        return [y * x / start if _number(y) and _number(x) else None for x, y in zip(xs, ys)]
    fit["x"] = []
    return []


def _first_point(rows: List[Dict[str, Any]], measures: List[Dict[str, str]], axes: List[Dict[str, str]]
                 ) -> Tuple[Set[str], List[str]]:
    """Instruments whose first reading along the first sweep is an empty one, 0 where the rest are not (a counter
    read before its first acquisition was in: 0 counts at every pulse-generator run's first point): those
    instruments, and what to say. Their first point is left out of the analysis."""
    np = _np()
    if len(rows) < 7:
        return set(), []
    outer = axes[0]["key"] if len(axes) > 1 else None
    first = [r for r in rows if outer is None or r.get(outer) == rows[0].get(outer)]
    found: Dict[str, List[str]] = {}
    for m in measures:
        if m.get("kind", "scalar") != "scalar" or not _number(first[0].get(m["key"])):
            continue
        v0 = float(first[0][m["key"]])
        rest = np.array([float(r[m["key"]]) for r in first[1:] if _number(r.get(m["key"]))])
        if rest.size < 5:
            continue
        spread, noise = float(np.ptp(rest)), noise_estimate(rest.tolist())
        trend = 2 * rest[0] - rest[1]   # where the next points say the first should be
        # nothing read yet: 0 where the rest are far from it and the next points don't lead there (a sweep of a
        # light's power from 0 W reads 0 there too). A large first point is kept: a decay's fast part starts there
        if v0 == 0 and float(np.abs(rest).min()) > 10 * max(noise, 1e-300) and \
                abs(v0 - trend) > 10 * max(noise, 0.02 * spread, 1e-300):
            found.setdefault(m["key"].split(".")[0], []).append(
                "%s on %s (the rest %s to %s)" % (si(v0, m.get("unit", "")), m["key"], si(float(rest.min()),
                                                                                        m.get("unit", "")),
                                                  si(float(rest.max()), m.get("unit", ""))))
    said = ["the first point reads %s: %s may not have settled there, so that point is left out of its fits"
            % (" and ".join(readings), inst) for inst, readings in found.items()]
    return set(found), said


def held_how(ctx: Any, key: str, ys: Sequence[Any]) -> str:
    """How the run held a read-back's set point, by the condition rule (reports/conditions.py): "held" (applied and
    every reading within its tolerance), "drifted" (applied, a reading past it) or "free" (not applied: a heater
    off holds nothing). "" where the run kept no set point facts (an older record): as before. Sam's cooling sample,
    its heater off, was "the read-back of tc.setpoint, which the run held" (W048)."""
    point = ctx.setpoints.get(key) if isinstance(getattr(ctx, "setpoints", None), dict) else None
    if not point:
        return ""
    if not point.get("applied"):
        return "free"
    value, tol = point.get("value"), point.get("tol") or 0.0
    got = [float(y) for y in ys if _number(y)]
    if not _number(value) or not got:
        return ""
    return "held" if all(abs(y - float(value)) <= max(float(tol), 1e-12) for y in got) else "drifted"


def held_subject(ctx: Any, held: Dict[str, str], key: str, how: str) -> str:
    """The subject of a held read-back's settling sentence: "the read-back of tc.setpoint, which the run held", or,
    past its tolerance, "the read-back of tc.setpoint (set to 4.2 K) drifted: it"."""
    if how != "drifted":
        return "the read-back of %s, which the run held," % held[key]
    point = ctx.setpoints.get(key) or {}
    return "the read-back of %s (set to %s) drifted: it" % (held[key], point.get("shown") or point.get("value"))


def free_words(ctx: Any, key: str, first: str, last: str, x_key: str) -> str:
    """A read-back nothing held (its set point not applied): free, never "which the run held" nor "let it settle"."""
    point = ctx.setpoints.get(key) or {}
    why = point.get("switch") or "its set point was not applied"
    return "nothing held it (%s): it went from %s at the first point to %s at the last in time, not with %s" % (
        why, first, last, x_key)


def _settles(ys: Sequence[Any], xs: Optional[Sequence[Any]] = None,
             far: float = 8.0) -> Optional[Tuple[int, float, float]]:
    """A reading that was still settling as the run started, in the order it was read: it starts far from where it
    holds for the rest of the run (eight times its noise there), approaches that level from one side, and stays there
    from some point in its first half on: (that point's index, its first value, the level). None for one that
    doesn't. A thermometer still coming up to its set point, a laser warming the sample in a run's first repeat: in
    time, as the run went on, never along what was swept (a setup wait's settling was "a possible dip at magnet.B_actual
    = 53.5 mT", Tomás; a warm-up in the first of three repeats "the largest change is at the edge of the sweep (-5 ps):
    go no further toward its limit", Kenji). xs: the swept values at those points, for a sweep (not time): only one
    that comes back over the values its first points were taken at (a way back, a repeat) shows the change was time's
    and not the sweep's; a sweep one way that drives the reading to a limit is no settling."""
    np = _np()
    pairs = [(x, float(y)) for x, y in zip(xs if xs is not None else [None] * len(ys), ys) if _number(y)]
    v = np.array([y for _, y in pairs])
    n = v.size
    if n < 8:
        return None
    tail = v[n // 2:]
    level = float(np.median(tail))
    noise = max(noise_estimate(tail.tolist()), _mad_sigma(tail.tolist()), 1e-300)
    dev = v - level
    if abs(dev[0]) < far * noise:   # far: 6 for a held set point's read-back, which settles toward it in time
        return None
    # it settles after the last point of its first half still off on the side it started (4 noise or more)
    off = np.flatnonzero((np.abs(dev[:n // 2]) > 4 * noise) & (np.sign(dev[:n // 2]) == np.sign(dev[0])))
    k = int(off[-1]) + 1
    if k > n // 2 or float((np.abs(dev[k:]) < 4 * noise).mean()) < 0.95:
        return None
    if float((np.sign(dev[:k]) == np.sign(dev[0])).mean()) < 0.8:
        return None
    if xs is not None:   # the sweep came back where its first points were, and the reading held there then
        x = [float(p[0]) if _number(p[0]) else math.nan for p in pairs]
        later = np.array([c for c in x[k:] if math.isfinite(c)])
        steps = np.abs(np.diff(np.array([c for c in x if math.isfinite(c)])))
        steps = steps[steps > 0]
        tol = float(np.median(steps)) if steps.size else 0.0   # within a step of the sweep, as it was taken
        back = [later.size and float(np.min(np.abs(later - c))) <= tol for c in x[:k] if math.isfinite(c)]
        if not back or sum(back) < 0.8 * len(back):
            return None
    return k, float(v[0]), level


def _ratios(rows: List[Dict[str, Any]], measures: List[Dict[str, str]]) -> Dict[str, Tuple[str, str]]:
    """Readings that are the ratio of two others of the same instrument in one unit (a counter's contrast, signal /
    reference: a plain number): {ratio: (numerator, denominator)}. A ratio leads over its parts, which drift with the
    light where it doesn't."""
    np = _np()
    by: Dict[str, List[str]] = {}
    units = {m["key"]: m.get("unit") or "" for m in measures}
    for m in measures:
        if m.get("kind", "scalar") == "scalar":   # an import's columns, named bare, are one file's: one group
            by.setdefault(m["key"].split(".")[0] if "." in m["key"] else "", []).append(m["key"])
    out: Dict[str, Tuple[str, str]] = {}
    for keys in by.values():
        if len(keys) < 3:
            continue
        col = {k: np.array([float(r[k]) if _number(r.get(k)) else np.nan for r in rows]) for k in keys}
        for c in keys:
            for a in keys:
                for b in keys:
                    if len({a, b, c}) < 3 or units[c] or units[a] != units[b] or \
                            any(k in out or k in pair for pair in out.values() for k in (a, b, c)):
                        continue
                    with np.errstate(all="ignore"):
                        ratio = col[a] / col[b]
                    ok = np.isfinite(ratio) & np.isfinite(col[c])
                    if ok.sum() >= max(3, 0.8 * len(rows)) and np.allclose(col[c][ok], ratio[ok], rtol=2e-3, atol=0):
                        out[c] = (a, b)
    return out


OWN_OUTPUT = "the lock-in's own output drove nothing"
# a lock-in's own output that drives a sample is its sine out, by its amplitude (an SR860's amplitude, an MFLI's
# output amplitude); never its sine out's DC offset nor an AUX output, which sit at 0 V while the sine out drives it
SINE_OUT = re.compile(r"amplitude|\bampl\b|sine|slvl", re.I)
NOT_SINE = re.compile(r"offset|\bdc\b|aux|bias", re.I)


def sine_out(spec: Any) -> bool:
    """Whether a lock-in card's drive is its own sine output's level, by its name and label (dark): an SR860's
    'offset' (Sine out DC offset, 0 V) once said "the lock-in's own output drove nothing" of a sample it drove at
    100 mV."""
    words = "%s %s" % (getattr(spec, "name", ""), getattr(spec, "label", "") or "")
    return getattr(spec, "unit", "") in ("V", "A") and bool(SINE_OUT.search(words)) and not NOT_SINE.search(words)


def unexcited(key: str, shown: str, chain: bool) -> str:
    """An excitation at 0 in words, one way wherever it is said: the chain's named excitation, or a measured lock-in's
    own output, which may not be what excites the sample (a pump-probe's is the pump), so said as what it is."""
    return "the excitation %s was %s" % (key, shown) if chain else "%s was %s, so %s" % (key, shown, OWN_OUTPUT)


PUMPS = ("laser", "microwave")   # card kinds whose output excites a sample besides a lock-in's own (light, microwaves)


def _pumped(gate: Any, plan: Dict[str, Any], start: Dict[str, Any], swept: Set[str]) -> bool:
    """Whether the run had a light or a microwave on the sample (a laser's emission on, a microwave output on, as its
    setup set it or the lab stood at its start, or swept): something besides a lock-in's own output excited it. A level
    whose switch was off reached nothing (the gate's own "laser.emission is off, so laser.power won't reach the
    sample", gate._switch_of): a laser's 5 mW with its emission off once kept a lock-in at 0 V from being named."""
    from .chain import setting_in_run

    def on(key: str, spec: Any) -> bool:
        value = setting_in_run(key, plan, start)
        return key in swept or (value is not None and spec.distance(value) > 0)
    for name, inst in gate.lab.instruments.items():
        try:
            if not any(p in inst.card.kind for p in PUMPS):
                continue
            for d in inst.card.drives:
                switch = gate._switch_of(inst, d)
                if on("%s.%s" % (name, d.name), d) and (switch is None or on("%s.%s" % (name, switch.name), switch)):
                    return True
        except Exception:   # a card that can't say: nothing assumed
            continue
    return False


def dark(gate: Any, axes: Sequence[Dict[str, str]], setup: Any, start: Any, chain: Any,
         measured: Iterable[str] = (), set_during: Optional[Dict[str, Sequence[Any]]] = None) -> List[str]:
    """What kept the sample from being driven, as the run started: a swept level whose switch was off and that the
    plan's setup didn't switch on (its card said "won't reach the sample"), the measurement chain's excitation at 0,
    and the own output of a lock-in whose readings the run measured (measured: instrument.parameter keys) at 0. In
    words, for a run without signal ("No signal: smu.output was off, so smu.V never reached the sample", not "check
    the wiring"; Alex's script read lockin.X with lockin.amplitude at 0 V and no chain on record: "check the wiring").
    gate: for the lab's cards; axes: what the run swept, its axes and the settings that moved with them (its columns'
    set: with:, sets:); setup and start: the run's (chain.setting_in_run); set_during: what a script set while it ran
    ({key: [values]}), an output it turned up meanwhile never said at 0. A switch or an excitation the run swept itself
    is never said to have been off or at 0 (a sweep of the excitation from 0 V to 0.5 V was "the excitation
    lockin.amplitude was 0 V")."""
    from .chain import setting_in_run
    plan = {"setup": setup if isinstance(setup, dict) else {}}
    start = start if isinstance(start, dict) else {}
    swept = {a.get("key") for a in axes if isinstance(a, dict)}
    during = set_during or {}

    def at_zero(key: str) -> Optional[str]:
        """The setting shown at 0 when it was 0 all the run long, else None."""
        if key in swept or any(_number(v) and v != 0 for v in during.get(key) or ()):
            return None
        value = setting_in_run(key, plan, start)
        if not (_number(value) and value == 0):
            return None
        try:
            return gate.lab.resolve(key)[1].show(0)
        except Exception:
            return "0"
    out: List[str] = []
    for a in axes:
        try:
            inst, spec = gate.lab.resolve(a["key"])
            switch = gate._switch_of(inst, spec)
        except Exception:   # a loop that is no instrument's (a variable, time) or a card this lab no longer has
            continue
        if switch is None:
            continue
        key = "%s.%s" % (inst.name, switch.name)
        state = setting_in_run(key, plan, start)
        if state is not None and switch.distance(state) == 0 and key not in swept:
            out.append("%s was %s, so %s never reached the sample" % (key, switch.show(state), a["key"]))
    source = ((chain.get("excitation") or {}).get("source") or "") if isinstance(chain, dict) else ""
    sources = [source] if source else []
    # a lock-in's own output is no cause where the chain names another excitation (a pump's laser.power), nor where the
    # run turned a light or a microwave on: a pump-probe lock-in is referenced to the pump's chopper, and its sine out
    # at 0 V was given as why a pumped run had no signal, after the person had said so (Kenji)
    try:
        chained = bool(source) and gate.lab.instruments[source.split(".")[0]].card.kind != "lock-in"
    except Exception:   # a chain's source this lab no longer has: still another excitation than a lock-in's own
        chained = bool(source)
    pumped = chained or _pumped(gate, plan, start, swept)
    for name in dict.fromkeys(str(k).split(".")[0] for k in measured if "." in str(k)):
        if pumped:
            break
        try:   # a lock-in's own output: its sine out's level, in volts or amperes (sine_out)
            inst = gate.lab.instruments[name]
            if inst.card.kind != "lock-in":
                continue
            sources += ["%s.%s" % (name, d.name) for d in inst.card.drives if sine_out(d)]
        except Exception:   # an instrument this lab no longer has
            continue
    for key in dict.fromkeys(sources):
        shown = at_zero(key)
        if shown is not None:
            out.append(unexcited(key, shown, key == source))
    return out


def card_readbacks(lab: Any, measures: Sequence[Dict[str, str]]) -> Dict[str, str]:
    """{setting: its read-back} for the readings a run measured that a card names as a setting's read-back (a magnet's
    B_actual, a stage's position_actual, a temperature controller's T_sample under its set point), for analyze_run:
    one that follows a setting the run moved is checked against it, and one under a setting it held should hold."""
    out: Dict[str, str] = {}
    for m in measures:
        try:
            inst, spec = lab.resolve(m["key"])
            params = list(inst.card.params.values())
        except Exception:   # a column that is no instrument's (an import's, a variable) or a card this lab lacks
            continue
        for p in params:
            if getattr(p, "readback", None) == spec.name:
                out["%s.%s" % (inst.name, p.name)] = m["key"]
    return out


def guard_columns(gate: Any, driven: Iterable[str], read: Dict[str, Sequence[Any]], rows: List[Dict[str, Any]],
                  measures: Sequence[Dict[str, str]], which: Optional[Dict[str, str]] = None) -> List[str]:
    """A lab script's columns that are readings guarding what it drove (a gate's leakage: lab.set("smu.V", v);
    record(V=v, I=lab.get("smu.I"))): one named after the guard, or one whose numbers are those the script read from
    it. A script names its own columns, so its run never knew its I was the leakage that guards V, and was told to
    "extend the range" (as analyze_run's guards). driven: the drives it set; read: each guard's readings, as read;
    which: filled with each such column's guard reading ({column: smu.I}), to say what it guards (guarding)."""
    keys: Set[str] = set()
    for key in driven:
        try:
            inst, spec = gate.lab.resolve(key)
            keys.update(g.key for g in inst.guards(spec.name))
        except Exception:   # a card this lab no longer has
            continue
    if not keys:
        return []
    out = []
    for m in measures:
        if m.get("kind", "scalar") != "scalar":
            continue
        hit = _column_of(m["key"], rows, {k: read.get(k) or () for k in keys})
        if hit is not None:
            out.append(m["key"])
            if which is not None:
                which[m["key"]] = hit
    return out


def _column_of(column: str, rows: List[Dict[str, Any]], numbers: Dict[str, Sequence[Any]]) -> Optional[str]:
    """Which of a lab script's instrument keys a column of its own records: the one it is named after, or the one
    whose numbers (numbers: each key's, as the script set or read them) are the column's at 80 % of its points or
    more (written to a file and read back: compared to 12 digits). None for any other."""
    if column in numbers:
        return column

    def tag(v: Any) -> float:
        return float("%.12g" % v)
    values = [tag(r[column]) for r in rows if _number(r.get(column))]
    if len(values) < 3:
        return None
    for key in sorted(numbers):
        seen = {tag(v) for v in numbers[key] if _number(v)}
        if seen and sum(v in seen for v in values) >= 0.8 * len(values):
            return key
    return None


def drive_columns(rows: List[Dict[str, Any]], axes: Sequence[Dict[str, Any]],
                  set_values: Optional[Dict[str, Sequence[Any]]]) -> Dict[str, str]:
    """A lab script's axes that record a drive it set, {column: drive}: one named after it, or one whose numbers are
    those it set it to (record(V=lab.set("smu.V", v))), as its guard readings are found (guard_columns). A script names
    its own columns, so how far the lab lets its sweep go (lab_edges, keyed by the drive) never reached its next step:
    "extend the range" of V, at smu.V's 10 V limit (for a lab script's run and its re-analysis alike)."""
    numbers = {k: list(v or ()) for k, v in (set_values or {}).items()}
    out: Dict[str, str] = {}
    for a in axes:
        key = a.get("key") if isinstance(a, dict) else None
        hit = _column_of(str(key), rows, numbers) if key else None
        if hit is not None and hit != key:
            out[str(key)] = hit
    return out

# ---------------------------------------------------------------------------- guards and trips, said one way

_PREFIX = {"f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "k": 1e3, "M": 1e6,
           "G": 1e9}
# what a guard reading is, by its unit (a current guarding a voltage is a leakage: guard_of)
QUANTITY = {"A": "current", "K": "temperature", "°C": "temperature", "W": "power", "V": "voltage", "T": "field",
            "Pa": "pressure", "mbar": "pressure", "Hz": "frequency"}


def _base(unit: str) -> Tuple[float, str]:
    """(factor, unit without its SI prefix): (1e-9, 'A') for nA; (1, unit) for one Kelvin doesn't take apart."""
    unit = (unit or "").strip()
    if unit in QUANTITY or len(unit) < 2:
        return 1.0, unit
    if unit[0] in _PREFIX and unit[1:] in QUANTITY:
        return _PREFIX[unit[0]], unit[1:]
    return 1.0, unit


def _quantity(text: str) -> Optional[Tuple[float, str]]:
    """A number with its unit as the gate writes it ('10.01 nA', '20 K', '5 mW', '1 kV'): (value in the base unit,
    base unit); None for text that isn't one."""
    m = re.match(r"\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*(\S*)", text or "")
    if not m:
        return None
    factor, unit = _base(m.group(2).rstrip(".,;)"))
    return float(m.group(1)) * factor, unit


def guarding(lab: Any, drives: Optional[Iterable[str]] = None) -> Dict[str, Dict[str, Any]]:
    """{guard reading: {drives, drive_unit, unit, limit}} for the guards of these drives (every drive's in the lab,
    for None): what each guard reading guards and where it trips, kept with a run (RunEngine.measured_with) so its
    analysis tells a thermometer as a temperature and a gate's leakage as a leakage, and worked out from the lab for a
    run of before (a re-analysis)."""
    out: Dict[str, Dict[str, Any]] = {}
    try:
        keys = list(drives) if drives is not None else [
            "%s.%s" % (n, d.name) for n, inst in lab.instruments.items() for d in inst.card.drives]
    except Exception:
        return out
    for key in keys:
        try:
            inst, spec = lab.resolve(key)
            found = list(inst.guards(spec.name))
        except Exception:   # a loop that is no instrument's, or a card this lab no longer has
            continue
        for g in found:
            try:
                unit = lab.resolve(g.key)[1].unit or ""
            except Exception:
                unit = ""
            info = out.setdefault(g.key, {"drives": [], "drive_unit": spec.unit or "", "unit": unit,
                                          "limit": float(g.max_abs)})
            if key not in info["drives"]:
                info["drives"].append(key)
    return out


def lab_edges(gate: Any, axes: Sequence[Dict[str, Any]], setup: Any, start: Any,
              named: Optional[Dict[str, str]] = None) -> Dict[str, Dict[str, List[Any]]]:
    """How far the lab lets each swept setting (and the reading it drives) go, as the run stood, decided here for
    every next step that would take a sweep further: {key: {"above": [edge, why], "below": [edge, why]}}, the tightest
    of its limits, a lab watch on the reading it drives, an interlock whose condition reads that while the drive it
    protects was up in the run, and another drive's guard on it while that drive was up. Wei was told to "widen
    tc.setpoint past 19.5 K" under the lab's 20 K watch, and to "extend the range" of a 2 T R(T) into the magnet's
    interlock (T_sample < 10 K); the reports repeated both. axes: what the run swept (and moved with it); setup and
    start: the run's (chain.setting_in_run), for what was up; named: a lab script's columns that record a drive
    ({column: drive}, drive_columns), each given its drive's edges under its own name, as its curves are told."""
    from .chain import setting_in_run
    from .gate import feeds_of
    plan = {"setup": setup if isinstance(setup, dict) else {}}
    start = start if isinstance(start, dict) else {}
    named = named or {}
    swept = {str(a.get("key")) for a in axes if isinstance(a, dict) and a.get("key")} | set(named.values())
    out: Dict[str, Dict[str, List[Any]]] = {}

    def up(dkey: str) -> bool:
        """A drive away from safe in the run: swept, or set so by its setup or as the lab stood."""
        if dkey in swept:
            return True
        try:
            spec = gate.lab.resolve(dkey)[1]
            value = setting_in_run(dkey, plan, start)
            return value is not None and spec.distance(value) > 0
        except Exception:   # a drive Kelvin can't read the state of: taken as up, as the gate does
            return True

    def tighten(keys: Sequence[str], side: str, edge: Any, why: str) -> None:
        if not _number(edge):
            return
        for key in keys:
            have = out.setdefault(key, {}).get(side)
            if have is None or (edge < have[0] if side == "above" else edge > have[0]):
                out[key][side] = [float(edge), why]
    for key in sorted(swept):
        try:
            inst, spec = gate.lab.resolve(key)
        except Exception:   # a variable, time, or a card this lab no longer has
            continue
        if not spec.numeric:
            continue
        feeds = feeds_of(inst, spec)
        lim = inst.limits(spec.name) if spec.name in inst.card.params else None
        if lim:
            tighten([key], "below", lim[0], "%s's lower limit (%s)" % (key, inst.limits_where(spec.name)))
            tighten([key], "above", lim[1], "%s's upper limit (%s)" % (key, inst.limits_where(spec.name)))
        same = [k for k in feeds if _unit_of(gate, k) == (spec.unit or "")]   # an edge on it is one on the sweep
        for w in gate.lab.config.watches:
            if w.get("read") in same:
                for side, word in (("above", "above"), ("below", "below")):
                    if w.get(side) is not None:
                        tighten(same, side, w[side], "the lab's watch on %s (%s %s)" % (
                            w["read"], word, gate.lab.resolve(w["read"])[1].show(w[side])))
        for lock in gate.lab.config.interlocks:
            cond = lock.require
            if cond.key in same and cond.op in ("<", "<=", ">", ">=") and up(lock.drive) and lock.drive not in feeds:
                tighten(same, "above" if cond.op in ("<", "<=") else "below", cond.value,
                        "the interlock on %s, which needs %s while %s is up" % (lock.drive, cond.text, lock.drive))
        for name, other in gate.lab.instruments.items():
            for d in other.card.drives:
                dkey = "%s.%s" % (name, d.name)
                for g in other.guards(d.name):
                    if g.key in same and dkey not in feeds and up(dkey):
                        why = "%s's guard (|%s| ≤ %s) while %s is up" % (dkey, g.key,
                                                                         gate.lab.resolve(g.key)[1].show(g.max_abs),
                                                                         dkey)
                        tighten(same, "above", g.max_abs, why)
                        tighten(same, "below", -g.max_abs, why)
    for column, key in named.items():
        if key in out and column not in out:
            out[column] = dict(out[key])
    return out


def _unit_of(gate: Any, key: str) -> Optional[str]:
    try:
        return gate.lab.resolve(key)[1].unit or ""
    except Exception:
        return None


def hands_known(lab: Any, started: Any) -> Dict[str, Any]:
    """What a run's analysis knows of hands on the sample, worked out here for each of its callers (the engine, a lab
    script's run, a re-analysis): {"hands_on": who and since when, as a refusal says it; "hands_held": True where the
    lock was on as the run started, so it held every drive at safe all the run long}, or {} with no lock on. A lock put
    on while the run ran stopped it, after the run had driven the sample: a run stopped by Hands on, its output on and
    the field at 275 mT, was told "every drive was held at safe and nothing drove the sample". started: the run's
    start, as its record keeps it (ISO). The lock's time is kept to the second: one put on in the second the run
    started is never taken to have held it (the plain "stays at safe until it is unlocked" is said then)."""
    from .words import hands_held
    hands = getattr(lab, "hands_on", None)
    if not isinstance(hands, dict):
        return {}
    out: Dict[str, Any] = {"hands_on": hands_held(hands)}
    try:
        since, began = datetime.fromisoformat(str(hands.get("since"))), datetime.fromisoformat(str(started))
        if since.tzinfo is None and began.tzinfo is None and since < began.replace(microsecond=0):
            out["hands_held"] = True
    except (TypeError, ValueError):   # a start or a lock time that can't be read: never said to have held the run
        pass
    return out


def _within_lab(advice: str, said: Dict[str, Any]) -> str:
    """A next step that would take a sweep further (widen, extend), checked against how far the lab lets it go
    (lab_edges): where the run already reached the lab's edge, said not possible here and why; where little room is
    left, the edge said beside it. The advice as it was for any other."""
    edges = said.get("edges") or {}
    ranges = said.get("range") or {}
    # (advice that already holds a sweep back, a trip's "never a further sweep", or that was checked already: a flag's
    # own, taken up as the next step, is left as it is)
    if not edges or not re.search(r"\b(widen|extend)\b", advice, re.I) or re.search(r"\bnever\b", advice) or \
            re.search(r"not possible here|the lab lets ", advice):
        return advice
    told: List[str] = []
    x = said.get("x")
    drive = (said.get("drive") or {}).get(x)   # the setting that swept a reading told as x (tc.setpoint for its T)
    own = drive if drive in ranges and drive in edges else x   # what "the range" of the curve is
    generic = re.search(r"\b(the range|its range|the sweep|widen it)\b", advice)
    for key, (lo, hi) in ranges.items():
        e = edges.get(key)
        # named, or the curve's own x where the advice says only "the range" or "the sweep" (never an outer loop's);
        # a reading told as x is the setting that swept it, where that is named or said so (its edge said once)
        if not e or key not in advice and not (key == own and generic) or (key == x and own != x):
            continue
        m = re.search(r"%s (past|below) " % re.escape(key), advice)
        sides = ["above"] if m and m.group(1) == "past" else ["below"] if m else ["above", "below"]
        if not m and re.search(r"\bextend\b", advice, re.I) and (lo >= 0 or hi <= 0):
            # extending a range goes away from zero: never a lower limit of 0 for an amplitude going up (Alex, W063)
            sides = ["above"] if lo >= 0 else ["below"]
        span = abs(hi - lo) or 1.0
        unit = _unit_of_said(said, key)
        for side in sides:
            if side not in e:
                continue
            edge, why = e[side]
            room = edge - hi if side == "above" else lo - edge
            if room <= 0.05 * span:
                told.append("not possible here: %s stops %s at %s, %s" % (
                    why, key, si(edge, unit), "where this sweep ends" if room <= 0 else
                    "%s past where this sweep ends" % si(room, unit)))
            elif room < span:
                told.append("the lab lets %s go only to %s here (%s)" % (key, si(edge, unit), why))
    if not told:
        return advice
    return "%s; but %s%s" % (advice.rstrip().rstrip("."), "; and ".join(dict.fromkeys(told)),
                             "." if advice.rstrip().endswith(".") else "")   # (an issue has no full stop of its own)


def _unit_of_said(said: Dict[str, Any], key: str) -> str:
    return str((said.get("units") or {}).get(key) or "")


def guard_of(key: str, guards: Any, unit: str = "") -> Dict[str, Any]:
    """What a guard reading is, decided here for every sentence that tells it: its quantity by its unit (a current
    guarding a voltage, or a drive not on record, is a leakage, and breakdown is said of a leakage alone: a thermometer
    was "a leakage that guards time ... a jump in leakage can be breakdown", Tomás and Sam), the drive it guards (a
    thermometer under laser.power's guard was "which guards magnet.B", the swept axis) and its limit. guards: the run's
    meta guarding (guarding()); unit: the reading's own, where guarding doesn't say."""
    info = guards.get(key) if isinstance(guards, dict) and isinstance(guards.get(key), dict) else {}
    unit = str(info.get("unit") or unit or "")
    base = _base(unit)[1]
    drive_unit = _base(str(info.get("drive_unit") or ""))[1]
    drives = [str(d) for d in info.get("drives") or [] if d]
    leak = base == "A" and drive_unit in ("V", "")
    limit = info.get("limit")
    return {"key": key, "noun": "leakage" if leak else QUANTITY.get(base, "reading"), "leak": leak,
            "drive": " and ".join(drives[:2]), "unit": unit, "limit": float(limit) if _number(limit) else None,
            "within": "|%s| ≤ %s" % (key, si(float(limit), unit)) if _number(limit) else ""}


_TRIP = re.compile(r"(\S+) tripped at ([^:;]+): ([^;]+)")


def trip_of(meta: Dict[str, Any], swept: Iterable[str] = (), readbacks: Optional[Dict[str, str]] = None
            ) -> Optional[Dict[str, Any]]:
    """A run a guard stopped, decided here for every place that tells it (the next step, the assessment's first
    sentence, the report's plots): the drive that tripped and where (at), the reading past its guard, its value and
    the guard's limit (numbers in the reading's base unit), whether it is a leakage (guard_of), whether the guard
    went blind (blind: it couldn't be read, or read no number, which is no reading past its limit and nothing a sweep
    took there: a guard nobody can watch is the fault the gate stops for), the swept setting that took it there (by:
    the drive itself, or a setting whose read-back the guard reads; "" for none) and whether the plan meant it to
    (planned: a swept setting that is the guard's reading or drives it, planned past the guard's limit, as the run's
    card says "at 22 K, laser.power's guard fails": gate.trips). Erik's set-point sweep took tc.T_sample past
    laser.power's 20 K guard, as the run's card said it would, and was told "check the device before going further".
    None for a run no guard stopped. swept: the run's swept columns and the settings that moved with them; readbacks:
    {setting: its read-back} (card_readbacks)."""
    if meta.get("status") != "aborted":
        return None
    m = _TRIP.match(str(meta.get("reason") or ""))
    if not m:
        return None
    drive, at_text, detail = m.group(1), m.group(2).strip(), m.group(3).strip()
    at = _quantity(at_text)
    out: Dict[str, Any] = {"drive": drive, "at": at[0] if at else None, "at_text": at_text, "detail": detail,
                           "reading": "", "value": None, "value_text": "", "limit": None, "limit_text": "",
                           "unit": "", "leak": False, "blind": False, "by": "", "planned": False, "guard": "",
                           "clip": ""}
    # past its limit; or held at it by the source's own limit (a compliance equal to the guard: gate._tripped)
    past = re.match(r"\|(\S+)\| = (.+?) > (.+)$", detail) or \
        re.match(r"\|(\S+)\| = ([^,]+), at (\S+) .*?the guard's (.+?):", detail)
    if past:
        clipped = past.re.pattern.startswith(r"\|(\S+)\| = ([^,]")
        value, limit = _quantity(past.group(2)), _quantity(past.group(4 if clipped else 3))
        out.update(reading=past.group(1), value_text=past.group(2), limit_text=past.group(4 if clipped else 3),
                   value=value[0] if value else None, limit=limit[0] if limit else None,
                   unit=value[1] if value else "", clip=past.group(3) if clipped else "")
    else:   # a guard that couldn't be read, or read no number: what it was is said as the gate said it
        out["reading"] = (re.match(r"(\S+) (?:can't be read|reads )", detail) or re.match(r"(\S*)", "")).group(1)
        out["blind"] = bool(out["reading"])
    info = meta.get("guarding") if isinstance(meta.get("guarding"), dict) else {}
    if out["reading"]:
        drive_unit = at[1] if at else ""
        g = guard_of(out["reading"], {out["reading"]: dict({"drives": [drive], "drive_unit": drive_unit,
                                                            "unit": out["unit"]}, **(info.get(out["reading"]) or {}))})
        out["leak"] = g["leak"]
        out["guard"] = si(out["limit"], out["unit"]) if out["limit"] is not None else out["limit_text"]
    if out["blind"] or not out["reading"]:   # nothing took a reading past its limit: no sweep reached the guard
        return out
    rb = readbacks or {}
    swept = set(swept)
    out["by"] = drive if drive in swept or rb.get(drive) in swept else next(
        (s for s in sorted(swept) if rb.get(s) == out["reading"]), "")
    # the limit in the reading's own unit, as the lab's guard has it (the plan's values are in its settings' units)
    kept = (info.get(out["reading"]) or {}).get("limit") if isinstance(info.get(out["reading"]), dict) else None
    limit = float(kept) if _number(kept) else out["limit"]
    cov = meta.get("coverage") if isinstance(meta.get("coverage"), dict) else {}
    for s in sorted(swept):
        planned = (cov.get(s) or {}).get("planned") if isinstance(cov.get(s), dict) else None
        if (s == out["reading"] or rb.get(s) == out["reading"]) and limit is not None and \
                isinstance(planned, list) and planned and all(_number(v) for v in planned) and \
                max(abs(float(v)) for v in planned) > limit:
            out["planned"] = True
    return out


def _trip_next(t: Dict[str, Any]) -> str:
    """The next step after a guard trip (trip_of): a guard that went blind is a fault to find before anything goes on
    (one nobody can watch is what the gate stops for: never "the sweep reached its guard"); a leakage's is a device's
    (a jump in it can be breakdown); a guard the run's own sweep reached says so, its points standing, and only one
    the plan took there on purpose is no fault to look for (never "check the device" for a thermometer the set-point
    sweep warmed; a coil's voltage on a current ramp, a quench, is a fault); any other asks what took the reading
    there."""
    drive, reading = t["drive"], t["reading"]
    if t.get("blind"):
        return "%s tripped at %s: %s, and a guard nobody can watch stops what it guards: find out why %s gave no " \
               "number (its sensor, cable or instrument) and check the device before going further." % (
                   drive, t["at_text"], t["detail"], reading)
    if t["leak"] or not reading:
        return "%s tripped at %s (%s): check the device before going further%s." % (
            drive, t["at_text"], t["detail"], "; a jump in leakage can be breakdown" if t["leak"] else "")
    past = t["detail"]
    if t["by"] == drive and t.get("planned"):
        return "The sweep of %s reached its guard at %s (%s), as its plan said it would: the points before it stand, " \
               "and %s goes no further than that while the guard holds; this is where the guard stops it, not a " \
               "fault to look for." % (drive, t["at_text"], past, drive)
    if t["by"] == drive:   # nothing in the plan took the reading there: what did is still to be found
        return "The sweep of %s reached its guard at %s (%s): the points before it stand; find out what took %s " \
               "past its guard before going further, never a finer or further sweep through it." % (
                   drive, t["at_text"], past, reading)
    if t["by"]:
        return "The sweep of %s took %s past %s's guard (%s), and %s went to safe: the points before it stand; to " \
               "measure beyond it, take that range with %s at safe, never a finer or further sweep through the " \
               "guard." % (t["by"], reading, drive, past, drive, drive)
    return "%s tripped at %s (%s): find out what took %s past its guard before going further." % (
        drive, t["at_text"], past, reading)


def cut_short(meta: Dict[str, Any], rows: Sequence[Dict[str, Any]], axis: Optional[Dict[str, str]],
              outer: Optional[Dict[str, str]] = None) -> Optional[Dict[str, Any]]:
    """Whether a run ended before its plan did, decided here for the analysis and the reports: how (tripped, stopped,
    declined, failed), its points of those planned, and what it covered of its innermost swept axis against what was
    planned (the engine's coverage), the last value it reached; truncated when the sweep's planned range wasn't covered
    (or isn't known). A truncated sweep shows part of a curve, which a model fits as something it is not: Tomás's MR
    sweep stopped at 47 of 122 points "falls exponentially with magnet.B_actual ... by 1/e over 524 mT; measure ≥ 5 τ".
    outer: the run's outer loop, whose last row alone is the sweep it was cut in (an earlier row that covered the
    whole range left a map's half-measured last row "falls exponentially ... by 1/e over 632 mT"). None for a run
    that finished."""
    if meta.get("status") != "aborted":
        return None
    reason = str(meta.get("reason") or "")
    how = "tripped" if _TRIP.match(reason) else "declined" if "declined" in reason else \
        "failed" if reason.startswith("error") else "stopped"
    out: Dict[str, Any] = {"how": how, "reason": reason, "points": meta.get("points", len(rows)),
                           "planned_points": meta.get("planned_points"), "axis": "", "unit": "", "covered": None,
                           "planned": None, "last": None, "truncated": True}
    if axis is not None:
        key = axis["key"]
        last = list(rows)
        if outer is not None and rows:   # the rows of the outer loop's last value, as the run took them
            k, at = len(rows), rows[-1].get(outer["key"])
            while k > 0 and rows[k - 1].get(outer["key"]) == at:
                k -= 1
            last = list(rows[k:])
        xs = [float(r[key]) for r in last if _number(r.get(key))]
        out.update(axis=key, unit=axis.get("unit", ""))
        if xs:
            out.update(covered=[min(xs), max(xs)], last=xs[-1])
        cov = (meta.get("coverage") or {}).get(key) if isinstance(meta.get("coverage"), dict) else None
        planned = cov.get("planned") if isinstance(cov, dict) else None
        if isinstance(planned, list) and len(planned) == 2 and all(_number(v) for v in planned):
            out["planned"] = [float(planned[0]), float(planned[1])]
            if xs:   # a sweep that reached both ends of its range before it stopped (a repeat's later pass) is whole
                span = abs(out["planned"][1] - out["planned"][0])
                tol = 1e-6 * max(span, abs(out["planned"][0]), abs(out["planned"][1]), 1e-300)
                out["truncated"] = not (min(xs) <= min(out["planned"]) + tol and max(xs) >= max(out["planned"]) - tol)
    return out


def _cut_said(c: Dict[str, Any], t: Optional[Dict[str, Any]]) -> str:
    """The first sentence of a run that ended early (cut_short): where it stopped, of what was planned, and why when a
    guard stopped it ("Stopped at smu.V = 12.05 V: smu.I passed its 1 nA guard (10.01 nA), after 25 of 27 points"),
    before any fit: Sam's breakdown read as a clean "993 GΩ resistance"."""
    n = c.get("points")
    of = " of %s" % c["planned_points"] if _number(c.get("planned_points")) else ""
    points = "%s%s point%s" % (n, of, "" if n == 1 and not of else "s")
    if t is not None and t["reading"] and t["value_text"]:
        where = "at %s = %s" % (t["drive"], t["at_text"]) if t["by"] == t["drive"] else \
            "at %s = %s" % (c["axis"], si(c["last"], c["unit"])) if c.get("axis") and c.get("last") is not None else ""
        owner = "its" if t["by"] == t["drive"] or t["drive"] == "" else t["drive"] + "'s"
        what = "reached %s %s guard where %s holds it (%s)" % (owner, t["guard"], t["clip"], t["value_text"]) \
            if t.get("clip") else "passed %s %s guard (%s)" % (owner, t["guard"], t["value_text"])
        return "Stopped %s: %s %s, after %s" % (where, t["reading"], what, points) if where else \
            "Stopped after %s: %s %s" % (points, t["reading"], what)
    reason = c.get("reason") or ""
    why = " on request" if reason == "stop requested" else " " + reason[len("stopped "):] \
        if reason.startswith("stopped by ") else " (%s)" % reason if reason else ""
    where = ""
    if c.get("axis") and c.get("last") is not None:
        where = " at %s = %s" % (c["axis"], si(c["last"], c["unit"]))
        if c.get("planned"):
            lo, hi = c["planned"]
            where += ", of the planned %s to %s" % (si(lo, c["unit"]), si(hi, c["unit"]))
    return "Stopped%s%s (%s): preliminary" % (why, where, points)


def _spread(n: int, most: int) -> List[int]:
    """Up to `most` indices spread evenly over n, the first and the last among them."""
    if n <= most:
        return list(range(n))
    return sorted({int(round(i * (n - 1) / (most - 1))) for i in range(most)})


def _unify(found: List[Dict[str, Any]], again: Callable[[int, Sequence[str]], Dict[str, Any]]) -> None:
    """One model for every row of a run: where most rows that were fitted show a line, the line's shape most of
    them took (Lorentzian or Gaussian) is fitted to all of them (or two such lines where two are resolved), so the
    rows compare; a row where it isn't found says so instead of taking another shape."""
    fitted = [s["fit"]["model"] for s in found if s.get("fit") and s["kind"] not in ("linear", "tracking")]
    lines = [m for m in fitted if m in LINES]
    if len(found) < 2 or not lines or 2 * len(lines) < len(fitted):
        return
    singles = [m for m in lines if m in PEAKS]
    shape = max(PEAKS, key=lambda m: (singles.count(m), -PEAKS.index(m)))   # most rows' shape; a tie: Lorentzian
    for i, s in enumerate(found):
        if (s.get("fit") or {}).get("model") in (shape, "double_lorentzian") or s.get("noisy") or s.get("phase") or \
                s["kind"] in ("flat", "steady", "none", "tracking", "linear", "value"):
            continue   # (a row too noisy for any shape is told without one, whatever the others take; a phase never)
        found[i] = again(i, (shape, "double_lorentzian"))


def _cap(s: str, keys: Sequence[str] = ()) -> str:
    first = s.split(" ", 1)[0] if s else ""
    # starts with an instrument key such as lockin.X, or a column of the run's named bare (an import's r): as written
    if not s or "." in first or first.rstrip(",:;") in keys:
        return s
    return s[:1].upper() + s[1:]


def _trend(series: List[Dict[str, Any]], key: str) -> Optional[str]:
    """How the fitted feature of `key` changes along an outer loop: from the first row that shows it to the last
    (or the most it changes between them), and the rows where it is missing (a line that left the window), lost in
    noise (a power sweep's low powers, a model asked for that follows a noise spike: never part of the trend), longer
    than the sweep (a decay a forced exponential can't measure) or not the model's shape, each in its own words: what
    would help differs (more averaging, a longer sweep, another model)."""
    rows = [s for s in series if s["y"] == key and s.get("group")]
    within = list(dict.fromkeys(s.get("within") for s in rows))
    if len(within) > 1:   # a nested sweep: a trend along its inner loop at each value of the outer ones (Aisha)
        told = [(w, t) for w, t in ((w, _trend([s for s in rows if s.get("within") == w], key)) for w in within) if t]
        if len(told) > 2 and len({t for _, t in told}) == 1:   # alike at every outer value: said once
            return "at each of %s to %s (%d values), %s" % (told[0][0], told[-1][0].split(" = ")[-1] if
                                                          told[-1][0].count(" = ") == 1 else told[-1][0], len(told),
                                                          told[0][1])
        return "; ".join("at %s, %s" % (w, t) for w, t in told) or None
    shown = [s for s in rows if s.get("params")]
    if len(shown) < 2:
        return None
    look = [(s["kind"], (s.get("fit") or {}).get("model")) for s in shown]
    kind, model = max(look, key=lambda km: (look.count(km), -look.index(km)))
    tracked = [s for s in shown if (s["kind"], (s.get("fit") or {}).get("model")) == (kind, model)]
    # where a line is, the points put it whatever shape told it (a Lorentzian on one row, the centroid of the next): its
    # centre is compared across every row that shows that line, its width and Q only across rows of one shape. A row
    # told another way read as "no peak inside the sweep ... it moves out of the window" (Priya's power sweep)
    lined = [s for s in shown if s["kind"] == kind and "center" in s["params"]] if kind in ("peak", "dip") else tracked
    if len(tracked) < 2 and len(lined) < 2:
        return None
    every = [s for s in rows if any(s is t for t in tracked + lined)]   # the rows that show it, in the run's order
    first, last = every[0], every[-1]
    what = first.get("name") or key
    moves, still = [], []
    # a line's width (the first row's that has one)
    width = next((v for s in lined for k, v in s["params"].items() if k.startswith("FWHM")), None)
    hints: List[str] = []
    names = list(tracked[0]["params"]) if len(tracked) >= 2 else []
    if kind in ("peak", "dip") and len(lined) >= 2 and "center" not in names:
        names.insert(0, "center")
    for name in names:
        grp = lined if name == "center" else tracked
        g0, g1 = grp[0], grp[-1]
        v0, e0, unit = g0["params"][name]
        if name in ("background", "intercept") or e0 is None or \
                any(name not in s["params"] or s["params"][name][1] is None for s in grp):
            continue
        # a center's shift against the line's width, or its errors alone: a share of where it lies depends on where x
        # starts (0.5 % of 4 GHz hid a field's 2.7 MHz shift of a line whose width no shape followed)
        scale = (0.02 * width[0] if width else 0.0) if name == "center" else \
            0.005 * max(abs(s["params"][name][0]) for s in grp)

        def change(s: Dict[str, Any]) -> Tuple[float, float]:
            v, e, _ = s["params"][name]
            return v - v0, math.hypot(e0, e)

        def moved(s: Dict[str, Any]) -> bool:
            d, de = change(s)
            return abs(d) > 4 * de and abs(d) > scale

        def beyond(s: Dict[str, Any], sign: float) -> bool:
            """Past the values at both ends, by more than both errors: a turn inside the loop (a curvature that peaks
            at +2 V and falls by +4 V is no "rise from -4 V to 4 V")."""
            v, e, _ = s["params"][name]
            return all(sign * (v - t["params"][name][0]) > max(4 * math.hypot(e, t["params"][name][1]), scale)
                       for t in (g0, g1))
        inner = grp[1:-1]
        turn = next(((s, sign, word) for s, sign, word in (
            (max(inner, key=lambda s: s["params"][name][0], default=None), 1.0, "peaks"),
            (min(inner, key=lambda s: s["params"][name][0], default=None), -1.0, "dips"))
            if s is not None and beyond(s, sign)), None)
        if turn is not None:
            s, sign, word = turn
            if name in ("minimum", "maximum"):   # never "minimum peaks at"
                word = "is highest" if word == "peaks" else "is lowest"
            v, e, _ = s["params"][name]
            # the rows that agree with it within the errors share the turn: naming one of two values 1σ apart as where
            # it peaks gave a curvature that "peaks at 3 V" and a minimum "highest at 0 V" in one sentence (Tomás)
            tied = [t for t in inner if abs(t["params"][name][0] - v) <= 3 * math.hypot(e, t["params"][name][1])]
            if len(tied) > 1:
                outer_key = _inner(s).split(" = ")[0]
                moves.append("%s %s between %s = %s and %s (%d rows equal within the errors there, %s to %s)" % (
                    name, word, outer_key, _inner(tied[0]).split(" = ")[-1], _inner(tied[-1]).split(" = ")[-1],
                    len(tied), _fmt_pm(min(t["params"][name][0] for t in tied), e, unit),
                    _fmt_pm(max(t["params"][name][0] for t in tied), e, unit)))
            else:
                moves.append("%s %s at %s (%s)" % (name, word, _inner(s), _fmt_pm(v, e, unit)))
            continue
        if moved(g1):
            d, de = change(g1)
            v1, e1, _ = g1["params"][name]
            if name == "center":
                text = "shifts by %s" % _fmt_pm(d, de, unit)
            elif v0 < 0 and v1 < 0:
                # a value below zero (a falling R(T)'s slope): what changes is its size, said as such; "falls by 38.7
                # Ω/K (-79%)" was a slope 79% steeper (Wei)
                text = "goes from %s to %s, %.0f%% %s in size" % (
                    _fmt_pm(v0, e0, unit), _fmt_pm(v1, e1, unit), 100 * abs(abs(v1) - abs(v0)) / abs(v0),
                    "larger" if abs(v1) > abs(v0) else "smaller")
            else:
                text = "%s by %s" % ("rises" if d > 0 else "falls", _fmt_pm(abs(d), de, unit))
                if v0 > 0 and v1 > 0:   # a share only of a value that stays above zero
                    text += " (%+.0f%%)" % (100 * d / v0)
                elif v0 * v1 < 0:
                    text += ", changing sign"
            moves.append("%s %s" % (name, text))
            continue
        far = max(grp[1:-1], key=lambda s: abs(change(s)[0]), default=None)
        if far is not None and moved(far):   # out and back: a change the ends alone would hide (even in B)
            d, de = change(far)
            moves.append("%s changes by up to %s (at %s)" % (name, _fmt_pm(d, de, unit), _inner(far).split(" = ")[-1]))
            continue
        still.append(name)
        # short of a change, but past what noise reaches among the parameters and rows compared (look-elsewhere, 1 % in
        # all): said with its σ, never "within the errors" (a Q that rose by 3.7σ, 4901 ± 520 to 7345 ± 419, "does not
        # change within the errors", Priya)
        big = max(grp[1:], key=lambda s: abs(change(s)[0]) / (change(s)[1] or 1e-300))
        d, de = change(big)
        if de > 0 and abs(d) > _z_beyond(0.01 / max(1, len(names) * (len(grp) - 1))) * de and \
                abs(d) > scale:
            hints.append("%s changes by %s at %s (%.1fσ, short of the 4σ Kelvin calls a change)" % (
                name, _fmt_pm(d, de, unit), _inner(big).split(" = ")[-1], abs(d) / de))
    span = "from %s to %s" % (_inner(first), _inner(last).split(" = ")[-1])
    if not moves and hints:
        text = "%s, the %s %s may change: its %s" % (span, what, kind, " and its ".join(hints[:2]))
    elif not moves:
        text = "%s, the %s %s does not change within the errors" % (span, what, kind)
    else:
        text = "%s, the %s %s %s" % (span, what, kind, " and ".join(moves[:2]))
        if "center" in still:
            text += "; its center stays put"
    np = _np()
    scatter = [s["scatter"] for s in every if _number(s.get("scatter"))]
    floor = 3 * float(np.median(scatter)) if scatter else math.inf

    def lost(s: Dict[str, Any]) -> str:
        """Why a row doesn't show the feature: its no fit's reason, or a row with no line whose noise is far above
        that of the rows that show it ("noise"); "" for a row whose sweep holds none."""
        if any(s is t for t in every):
            return ""
        if s["kind"] == "no fit":
            return s.get("limited") or "noise"
        noisy = kind in ("peak", "dip") and s["kind"] in ("flat", "steady") and _number(s.get("scatter"))
        return "noise" if noisy and s["scatter"] > floor else ""

    def at(cause: str) -> str:
        return ", ".join(_inner(s).split(" = ")[-1] for s in rows if lost(s) == cause)
    end = next(i for i, s in enumerate(rows) if s is last)
    # a row that shows a line of any shape is never one without it (it was told another way: an ambiguous one, two)
    gone = [_inner(s).split(" = ")[-1] for s in rows[end + 1:] if not any(s is t for t in every) and
            s["kind"] not in ("no fit", "peak", "dip", "ambiguous") and not lost(s)]
    if gone and kind in ("peak", "dip"):
        text += "; no %s inside the sweep at %s" % (kind, ", ".join(gone[:4]))
    if at("noise"):
        text += "; noise-limited at %s: average more" % at("noise")
    if at("beyond"):
        text += "; at %s the decay is longer than the sweep: extend %s" % (at("beyond"), first.get("x") or "it")
    if at("model"):
        text += "; at %s the %s model doesn't fit" % (at("model"), model or kind)
    return text


def _inner(s: Dict[str, Any]) -> str:
    """A row's label along the loop a trend follows: its group without the outer loops' part (within)."""
    w = s.get("within")
    g = str(s.get("group") or "")
    return g[len(w) + 2:] if w and g.startswith(w + ", ") else g


def axis_labels(rows: Sequence[Dict[str, Any]], a: Dict[str, Any]) -> Dict[float, str]:
    """Each number a run's axis takes, as a label names it: in one prefix, its largest's, every digit it was set to and
    the figures that tell it from its neighbours (units.axis_texts, own), as the Analysis pane's curves, plot_runs' and
    fit_run's rows and a kept fit's name say them. The analysis' groups and the reports' curves take it here too, so
    one sweep never reads "500 mT" beside "1 T" in its report and "0.5 T" in the pane (0.3.63's figures wrote a sweep's
    values in one prefix; its analysis groups each in its own). The points a run took, not those it logged while it
    waited (stabilizing): the analysis is told the same rows."""
    from .units import axis_texts
    vals = sorted({float(r[a["key"]]) for r in rows if not r.get("stabilizing") and _number(r.get(a["key"]))})
    return dict(zip(vals, axis_texts(vals, a.get("unit", ""), own=True)))


def axis_value(a: Dict[str, Any], value: Any, labels: Optional[Dict[float, str]] = None) -> str:
    """"0.5 T": one of an axis's values as its row's label says it (axis_labels: labels, the run's), alone where the
    run's aren't given."""
    if not _number(value):
        return str(value)
    said = (labels or {}).get(float(value))
    if said is None:
        from .units import axis_texts
        said = axis_texts([float(value)], a.get("unit", ""), own=True)[0]
    return said


def axis_label(a: Dict[str, Any], value: Any, labels: Optional[Dict[float, str]] = None) -> str:
    """"magnet.B = 0.5 T": one of an axis's values as its row is named (axis_value)."""
    return "%s = %s" % (a["key"], axis_value(a, value, labels))


def _groups(r: Dict[str, Any], outs: Sequence[Dict[str, Any]],
            rows: Optional[Sequence[Dict[str, Any]]] = None) -> Tuple[str, str]:
    """(a row's label: every outer loop's value, the outer ones' part of it) for a run whose curves are along its last
    axis: a nested sweep's rows named by one loop alone read "noise-limited at -70 dBm, -50 dBm, -50 dBm" (Aisha's
    IF bandwidth x power sweep). Each value as the run's rows name it (axis_label: rows, the run's)."""
    said = [axis_label(a, r.get(a["key"]), axis_labels(rows, a) if rows is not None else None) for a in outs]
    return ", ".join(said), ", ".join(said[:-1])


def trace_row_label(rows: List[Dict[str, Any]], r: Dict[str, Any], axes: Sequence[Dict[str, Any]]) -> Tuple[str, str]:
    """A trace run's row as the analysis names it, the one place it is worked out (_trace_series, and the reports'
    trace chart that draws that row's fit): (every loop whose value changes over the run, the outer ones' part), else
    the innermost loop's. The chart found its fit by the innermost loop alone, so a nested sweep's had none."""
    outs = [a for a in axes if len({str(t.get(a["key"])) for t in rows}) > 1] or list(axes[-1:])
    return _groups(r, outs, rows)


def _z_beyond(p: float) -> float:
    """The number of standard errors a normal deviation passes (either way) with chance p: 2.58 for 1 %."""
    lo, hi = 0.0, 40.0
    for _ in range(80):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if math.erfc(mid / math.sqrt(2)) > p else (lo, mid)
    return (lo + hi) / 2


def spread_column(key: str, keys: Iterable[str] = ()) -> bool:
    """Whether a column is an uncertainty or a noise of another, decided here for the analysis' sweep and lead and for
    every report's headline (results_tables, chart.not_a_headline): q_loaded_err, R_std; sigma_x or X_noise only
    beside x or X (keys: the run's other columns), as sigma_xy is a Hall conductivity and V_noise a noise
    thermometer's reading, results both (an imported σ_xy against B was left out of its own assessment)."""
    name = str(key).rsplit(".", 1)[-1]
    if SPREAD.search(name):
        return True
    m = SPREAD_OF.match(name)
    if not m:
        return False
    of = (m.group("a") or m.group("b")).lower()
    return any(str(k).rsplit(".", 1)[-1].lower() == of for k in keys if str(k) != str(key))


def _swept_column(rows: List[Dict[str, Any]], measures: Sequence[Dict[str, str]]) -> Optional[Dict[str, str]]:
    """An imported table's column that steps one way in equal steps (to 1 %) from its first row to its last (a field
    from -2000 mT to 2000 mT in 41 steps of 100 mT, beside the date and time the file kept), beside other columns to
    tell against it: the sweep, not the clock (an MR file's R was "curvature (1.79466 ± 0.00067)e-5 kOhm/s²; change at
    datum = 400 s 26%"). A column of readings drifts with its noise, never this evenly; a file's only column stays its
    finding, against the clock. A column that counts the rows (Nr, index) steps evenly too, but is no sweep: the field
    beside it was "linear in mr_log.nr"."""
    from .context import clock
    from .imports import COUNTERS
    np = _np()
    scalars = [m for m in measures if m.get("kind", "scalar") == "scalar"]
    if len(scalars) < 2:
        return None
    for m in scalars:   # (a second clock, in minutes, steps evenly too: no sweep; an exported tau in s is one)
        if (m.get("unit") and clock(m["key"], m.get("unit"))) or \
                re.sub(r"[^a-z_]", "", m["key"].rsplit(".", 1)[-1].lower()) in COUNTERS or \
                spread_column(m["key"], [c["key"] for c in measures]):   # an uncertainty that grows evenly: no sweep
            continue
        values = [r.get(m["key"]) for r in rows]
        if len(values) < 6 or not all(_number(v) for v in values):
            continue
        d = np.diff(np.asarray(values, dtype=float))
        mid = float(np.median(d))
        if mid and np.all(np.sign(d) == math.copysign(1.0, mid)) and float(np.max(np.abs(d - mid))) <= 0.01 * abs(mid):
            return m
    return None


def _swept_said(rows: List[Dict[str, Any]], m: Dict[str, str], clock: Dict[str, str]) -> Dict[str, Any]:
    """An imported table's sweep (_swept_column), as a row of the analysis that is no finding of its own."""
    values = [float(r[m["key"]]) for r in rows]
    unit = m.get("unit", "")
    step = (values[-1] - values[0]) / (len(values) - 1)
    return {"x": clock["key"], "y": m["key"], "kind": "tracking", "fit": None, "flags": [],
            "summary": "%s is the sweep: from %s to %s in %d steps of %s (the other columns are told against it, not "
                       "against %s)" % (m["key"], si(values[0], unit), si(values[-1], unit), len(values) - 1,
                                        si(abs(step), unit), clock["key"]),
            "results": [{"name": "from", "value": si(values[0], unit), **_numeric(values[0], None, unit)},
                        {"name": "to", "value": si(values[-1], unit), **_numeric(values[-1], None, unit)}]}


def step_response(rows: List[Dict[str, Any]], axes: Sequence[Dict[str, Any]], measures: Sequence[Dict[str, Any]],
                  guards: Iterable[str] = ()) -> Optional[Dict[str, Any]]:
    """The reading a ramp followed, where it is all the run measured (tc steps recorded as tc.T_sample): a step
    response, told against time leg by leg (step_legs), never "nothing was measured". None otherwise."""
    if len(axes) != 1 or axes[0].get("kind") != "ramp" or not any(_number(r.get("t")) for r in rows) or \
            any(m["key"] not in set(guards) for m in measures):
        return None
    return {"key": axes[0]["key"], "unit": axes[0].get("unit", ""), "kind": "scalar"}


def step_legs(rows: List[Dict[str, Any]], legs: Any) -> List[Tuple[Any, List[Dict[str, Any]]]]:
    """A ramp's legs as the run kept them ({to, began_t}): (where each went, its rows from when it began); one leg
    where none are kept."""
    began = [(lg.get("to"), float(lg["began_t"])) for lg in legs or [] if isinstance(lg, dict) and
             _number(lg.get("began_t"))]
    if not began:
        return [(None, rows)]
    out = []
    for k, (to, t0) in enumerate(began):
        t1 = began[k + 1][1] if k + 1 < len(began) else math.inf
        part = [r for r in rows if _number(r.get("t")) and t0 - 1e-9 <= float(r["t"]) < t1]
        if len(part) >= 2:
            out.append((to, part))
    return out


def step_chart(rows: List[Dict[str, Any]], axes: Sequence[Dict[str, Any]], measures: Sequence[Dict[str, Any]]
               ) -> List[Any]:
    """A step response's chart for look_at: the ramp's reading against time (Tom's 609 points "had nothing to plot",
    W074). [] for any other run."""
    a = step_response(rows, axes, measures)
    if a is None:
        return []
    from .reports.chart import Chart, Series
    pts = [(float(r["t"]), float(r[a["key"]])) for r in rows if _number(r.get("t")) and _number(r.get(a["key"]))]
    return [Chart(a["key"], "time", "s", a.get("unit", ""), [Series(a["key"], [t for t, _ in pts],
                                                                    [y for _, y in pts])])] if pts else []


def full_scales(lab: Any, setup: Any, start: Any, measures: Sequence[Dict[str, Any]],
                read: Iterable[str] = ()) -> Dict[str, List[Any]]:
    """Each reading's full scale as the run measured it, where its instrument has a sensitivity in the reading's unit
    (a lock-in's X, Y, R): {reading: [full scale, the setting]}, for the sensitivity check (analyze_run). read: the
    keys a lab script read, whose own column named after one (X for lockin.X) is that reading."""
    from .chain import setting_in_run
    out: Dict[str, List[Any]] = {}
    own = {k.partition(".")[2].lower(): k for k in read if "." in k}
    for m in measures:
        key = str(m.get("key", ""))
        name = (key if "." in key else own.get(key.lower(), "")).partition(".")[0]
        inst = getattr(lab, "instruments", {}).get(name)
        spec = inst.card.params.get("sensitivity") if inst is not None else None
        if spec is None or (getattr(spec, "unit", "") or "") != (m.get("unit") or ""):
            continue
        v = setting_in_run(name + ".sensitivity", {"setup": setup if isinstance(setup, dict) else {}},
                           start if isinstance(start, dict) else {})
        if _number(v) and v > 0:
            out[m["key"]] = [float(v), name + ".sensitivity"]
    return out


def scale_issues(rows: List[Dict[str, Any]], series: Sequence[Dict[str, Any]], scales: Any,
                 units: Dict[str, str]) -> List[str]:
    """Each sensitivity against the largest reading it bounded: far below its full scale (under a thousandth:
    resolution- and offset-limited) or at it (overload), one issue per setting, never "no problems found" (Dr.
    Larsen's 3 µV on a 1 V sensitivity, W064). A reading with no signal above its noise says that instead."""
    found: Dict[str, List[Tuple[float, str, float]]] = {}
    for key, scale in (scales.items() if isinstance(scales, dict) else []):
        if not isinstance(scale, (list, tuple)) or len(scale) < 2 or not _number(scale[0]) or scale[0] <= 0 or \
                not any(s["y"] == key and s["kind"] not in ("flat", "none") for s in series):
            continue
        top = max((abs(float(r[key])) for r in rows if _number(r.get(key))), default=None)
        if top is not None:
            found.setdefault(str(scale[1]), []).append((top, key, float(scale[0])))
    out = []
    for setting, tops in found.items():
        top, key, fs = max(tops)
        unit = units.get(key, "")
        named = next((s["name"] for s in series if s["y"] == key and s.get("name") and s["name"] != key), "")
        what = "%s (read as %s)" % (key, named) if named else key
        if top >= 0.999 * fs:
            out.append("%s reaches the %s full scale of %s (overload): raise %s, then repeat" % (what, si(fs, unit),
                                                                                                setting, setting))
        elif top < 1e-3 * fs:
            # the range just above the signal, in the 1-2-5 steps lock-ins have (2.9 µV: 5 µV)
            fit = min(m * 10.0 ** e for e in range(-10, 3) for m in (1, 2, 5) if m * 10.0 ** e >= 1.25 * top)
            out.append("%s is at most %s on a %s sensitivity (%s of full scale): set %s to %s, then repeat"
                       % (what, si(top, unit), si(fs, unit), "%.2g ppm" % (1e6 * top / fs) if top < 1e-4 * fs else
                          "%.2g %%" % (100 * top / fs), setting, si(fit, unit)))
    return out


def clipped_at(rows: List[Dict[str, Any]], scales: Any) -> Dict[str, Tuple[float, str, int]]:
    """Each reading that reached its sensitivity's full scale: {reading: (full scale, the setting, points at it)}.
    Its shape there is the clip's (analyze_run says so, and tells no line, edge or headline of it)."""
    out: Dict[str, Tuple[float, str, int]] = {}
    for key, scale in (scales.items() if isinstance(scales, dict) else []):
        if not isinstance(scale, (list, tuple)) or len(scale) < 2 or not _number(scale[0]) or scale[0] <= 0:
            continue
        n = sum(1 for r in rows if _number(r.get(key)) and abs(float(r[key])) >= 0.999 * float(scale[0]))
        if n:
            out[key] = (float(scale[0]), str(scale[1]), n)
    return out


def _repeats_along(at: Dict[float, List[float]], x_axis: Dict[str, Any], still: Tuple[Dict[str, Any], float],
                   name: str, unit: str, key: str, how: str) -> Dict[str, Any]:
    """Repeats at one inner setting for each of a few outer values: each value's mean and spread, and how far the
    means differ against that spread (said, never a curve along the setting that did not vary)."""
    rows = []
    for x, ys in sorted(at.items()):
        mean = sum(ys) / len(ys)
        sd = _mad_sigma(ys) if len(ys) > 2 else 0.0
        rows.append((x, mean, sd, sd / math.sqrt(len(ys)) if sd else None, len(ys)))
    held = "%s = %s" % (still[0]["key"], axis_value(still[0], still[1]))
    means = [r[1] for r in rows]
    change = max(means) - min(means)
    spread = max(r[2] for r in rows)
    n = min(r[4] for r in rows)
    each = ", ".join("%s at %s" % (_fmt_pm(mean, err, unit), axis_value(x_axis, x) if k else "%s = %s" % (
        x_axis["key"], axis_value(x_axis, x))) for k, (x, mean, _, err, _) in enumerate(rows))
    if spread and change > 3 * spread:
        moved = "changes by %s with %s, %.0f times its spread" % (si(change, unit), x_axis["key"], change / spread)
    else:
        moved = "doesn't change with %s beyond its spread" % x_axis["key"]
    s = {"x": x_axis["key"], "y": key, "kind": "value", "fit": None, "flags": [],
         "summary": "%s at %s (%d repeats at each %s): %s; it %s" % (name, held, n, x_axis["key"], each, moved),
         "results": [dict({"name": "mean at %s = %s" % (x_axis["key"], axis_value(x_axis, x)),
                           "value": _fmt_pm(mean, err, unit)}, **_numeric(mean, err, unit))
                     for x, mean, _, err, _ in rows],
         "repeats": {"n": n, "at": held, "along": x_axis["key"], "moved": moved, "changes": moved.startswith("ch"),
                     "held": still[0]["key"]}}
    if how:
        s.update(name=name, chain=how)
    return s


def pair_hidden(xs: Sequence[Any], ys: Sequence[Any]) -> Optional[List[float]]:
    """Two lines of one sign that tell one line's points better than it does, by far more than noise lets them (F-test
    p < 1e-3), with its centre between them: [c1, err1, c2, err2]; None otherwise. An ODMR line can be a doublet its
    width hides (Erik's 10.6 MHz line, R² 0.948, over two lines 5 MHz apart, was told to drive at its centre, W021)."""
    np = _np()
    pts = sorted((float(x), float(y)) for x, y in zip(xs, ys) if _number(x) and _number(y))
    if len(pts) < 12:
        return None
    x, y = np.array([p[0] for p in pts]), np.array([p[1] for p in pts])
    one = fit("lorentzian", x, y)
    if one is None:
        return None
    two = None
    for p0 in [None] + _double_starts(np, one, x, y):
        f = fit("double_lorentzian", x, y, p0)
        if f is not None and (two is None or f["r2"] > two["r2"]):
            two = f
    if two is None:
        return None
    v, e = two["values"], two["errors"]
    (c1, e1, a1), (c2, e2, a2) = sorted([(v[2], e[2], v[1]), (v[5], e[5], v[4])])
    c, a = one["values"][2], one["values"][1]
    if (a1 > 0) != (a2 > 0) or (a1 > 0) != (a > 0) or not x[0] < c1 < c < c2 < x[-1] or \
            c2 - c1 < 3 * math.hypot(e1, e2) or _p_more(one, two, len(x)) >= 1e-3:
        return None
    return [c1, e1, c2, e2]


def _off_edge(s: Dict[str, Any], xs: Sequence[Any], x_name: str, x_unit: str) -> None:
    """A peak or dip whose half maximum lies past the sweep's end (or that reaches its edge): flagged with the setting
    to widen and which way (Sofia's gate map, its right flank past 2 V, was "no problems found")."""
    p = s.get("params") or {}
    c, w = (p.get("center") or [None])[0], (p.get("FWHM") or p.get("FWHM of the linear power") or [None])[0]
    nums = [float(x) for x in xs if _number(x)]
    if s.get("kind") not in ("peak", "dip") or not _number(c) or len(nums) < 2 or \
            any("wider than the" in f or "runs off" in f for f in s["flags"]):
        return
    lo, hi = min(nums), max(nums)
    edge = next((k for k, f in enumerate(s["flags"]) if "reaches the edge of the sweep" in f), None)
    w = abs(w) if _number(w) else 0.0
    if c + w / 2 > hi:
        side = "past"
    elif c - w / 2 < lo:
        side = "below"
    elif edge is not None:
        side = "past" if hi - c < c - lo else "below"
    else:
        return
    flag = "the %s runs off the sweep's %s end; widen %s %s %s" % (
        s["kind"], "upper" if side == "past" else "lower", x_name, side, si(hi if side == "past" else lo, x_unit))
    if edge is not None:
        s["flags"][edge] = flag
    else:
        s["flags"].append(flag)


def analyze_run(rows: List[Dict[str, Any]], axes: List[Dict[str, str]], measures: List[Dict[str, str]],
                meta: Optional[Dict[str, Any]] = None, force: Optional[str] = None,
                only: Optional[str] = None, readbacks: Optional[Dict[str, str]] = None,
                time_limit: float = TIME_LIMIT,
                derive: Optional[Dict[str, Tuple[float, str, str, str]]] = None,
                moved: Optional[Sequence[Dict[str, str]]] = None) -> Dict[str, Any]:
    """axes/measures: [{key, unit, kind}] in plan order (kind 'scalar' or 'trace' for measures). readbacks: each set
    point's read-back reading, where the cards say (card_readbacks). moved: the settings that moved with the sweep
    (with:, sets:: the engine's columns' set), each {key, unit}: a reading that follows one is its read-back, checked
    against it, never a result ("stage.position_actual is linear in delay_ps"). meta: the run's, with what it measured
    with where it says: the pulse protocol a generator played (protocol), the readings that guarded its drives (guards)
    and what kept the sample from being driven as it started (dark: analysis.dark). derive: the readings its
    measurement chain makes the sample's resistance ({key: (factor, name, unit, how)}, chain.derived_readings). Returns
    {series: [...], quality: [...], issues: [...], assessment, next}."""
    meta = meta or {}
    derive = derive or {}
    readbacks = readbacks or {}
    moved = [c for c in moved or [] if isinstance(c, dict) and c.get("key")]
    # a reading a loop takes once per value (loop:, a gate's leakage once per line) is the same on every point of its
    # line: no curve along the inner sweep to fit, so it is kept, not fitted
    measures = [m for m in measures if not m.get("loop")]
    from .rundata import readings
    measures = readings(measures)   # an import's clock, kept as a column, is no reading to tell against its x
    series: List[Dict[str, Any]] = []
    issues: List[str] = []
    quality: List[str] = []
    trends: List[str] = []
    try:
        _np()
    except ImportError:
        return {"series": [], "quality": [], "issues": ["not analysed: the automatic analysis needs NumPy"],
                "trends": [], "assessment": "Not analysed: the automatic analysis needs NumPy, which this Kelvin does "
                "not have.", "next": "Look at the data with get_run_data.", "context": None, "recipe": None,
                "headline": None}
    deadline = time.monotonic() + time_limit
    # a time plan's curves against the time each point was read, never its nominal clock (decided here for every
    # path, whatever the engine records), and an issue where the points came slower than its every:
    rows, slow = real_time(rows, axes)
    if slow:
        issues.append(slow)
    # what the run was, decided once for every caller (context.build_context): its x (an import's swept column, never
    # its clock), its readings' roles, its experiment type and recipe, whether it ended early
    from . import analysis_recipes
    from .context import build_context
    ctx = build_context(rows, axes, measures, meta, readbacks, moved)
    recipe = ctx.recipe

    def recipe_of(key: str) -> Any:
        """What a reading is looked at for: the run's recipe, but a guard, a read-back, a monitor, an uncertainty or a
        clock only as a sweep (a thermometer in an ODMR run has no line to look for)."""
        return recipe if ctx.roles.get(key) not in ("guard", "read-back", "monitor", "spread", "clock") else \
            analysis_recipes.get("generic")
    real_axes = list(ctx.axes)
    x_axis = real_axes[-1] if real_axes else None
    outer = real_axes[0] if len(real_axes) > 1 else None
    # a setting that did not vary (every row at VG = 3 V) is no x: its readings are repeats, a mean and a spread, never
    # "X varies with VG" (Alex's lock-in check, W058)
    held_at = {float(r[x_axis["key"]]) for r in rows if _number(r.get(x_axis["key"]))} \
        if x_axis is not None and len(real_axes) <= 2 and len(rows) > 1 else set()
    still = (x_axis, held_at.pop()) if len(held_at) == 1 else None
    if still is not None and outer is not None:   # inside an outer loop: told along it, each value's repeats
        # (magnet.B [0, 0.5] x smu.V [3, 3, 3, 3] was "lockin.X at 4 points ... at smu.V = 3 V, 3 V" and its 5 %
        # change with the field unsaid)
        x_axis, real_axes, outer = outer, [outer], None
    elif still is not None:
        x_axis, real_axes = None, []
    imported = ctx.imported
    measures = list(ctx.measures)
    if ctx.swept is not None:   # an imported table's sweep, beside the clock its file kept: the others told against it
        series.append(_swept_said(rows, ctx.swept, {"key": ctx.clock, "unit": "s"}))
    protocol = ctx.protocol
    guards = set(ctx.guards)
    # the read-backs of settings the run held (neither swept nor moved with the sweep): a thermometer under a set point
    # in the setup should hold still while the field sweeps; one that drifted was "no problems found". What it swept
    # is its own axes, whatever its curves are told against (a stated x)
    swept_keys = {a["key"] for a in real_axes + ctx.planned} | {c["key"] for c in moved}
    held = dict(ctx.held)
    # what each guard reading is (guard_of), how far it went, whether a guard stopped the run and whether the run ended
    # before its sweep did: decided once, for every sentence below and the reports after it
    units = {m["key"]: m.get("unit", "") for m in measures}
    decided: Dict[str, Any] = {
        "guards": {k: guard_of(k, meta.get("guarding"), units.get(k, "")) for k in guards},
        "peaks": {k: max(abs(float(r[k])) for r in rows if _number(r.get(k))) for k in guards
                  if any(_number(r.get(k)) for r in rows)},
        "trip": trip_of(meta, swept_keys, readbacks),
        "cut": ctx.cut, "context": ctx}
    cut = decided["cut"]
    # a sweep cut short is no curve to fit a decay to (its protocol's own decay aside, in analyze_curve): an outer
    # loop's last row, the one the run was cut in
    truncated = cut is not None and cut["truncated"]

    status, done, planned = meta.get("status"), meta.get("points", len(rows)), meta.get("planned_points")
    if not rows:
        issues.append("no data: the run recorded no points")
    elif status == "aborted":   # a lab script's run has no planned points
        issues.append("run stopped after %s%s points: %s" % (done, " of %s" % planned if planned else "",
                                                            meta.get("reason")))
    else:
        quality.append("all %s points recorded" % done)
    for w in meta.get("warnings") or []:
        issues.append(w)
    stepped = step_response(rows, real_axes, measures, guards) if rows else None
    if stepped is not None:   # the ramp's own reading is what it measured
        measures = [stepped] + measures
    if rows and not measures:
        issues.append("nothing was measured: the plan has no measure")
    scales = meta.get("full_scale") if isinstance(meta.get("full_scale"), dict) else {}
    unsettled, said = _first_point(rows, measures, real_axes) if x_axis is not None else (set(), [])
    issues += said
    ratios = dict(ctx.ratios)
    parts = {k for pair in ratios.values() for k in pair}
    # a window's counts follow the period's length, not only the spins, where the swept time changes it (a protocol's,
    # or a written sequence's whose waits use it): each row of a ratio's part is told without a model before any
    # trend is made of it (an outer loop's rows kept "relaxes ... τ = 4.52 µs" and their trend, Erik's xy4)
    period_of = {p: c for c, pair in ratios.items() for p in pair} if ctx.period else {}
    skipped: List[str] = []
    partly: List[str] = []   # columns whose outer loop had more curves than are looked at

    spreads: List[str] = []
    for m in measures:
        if only and m["key"] != only:
            continue
        if not rows:
            break
        if ctx.roles.get(m["key"]) == "spread" and not only and m.get("kind", "scalar") == "scalar":
            # an uncertainty beside its reading is no curve of its own to fit: Priya's import gave qi_err "a peak ...
            # FWHM 911 ± 370" and n_err a line (F155)
            spreads.append(m["key"])
            continue
        if time.monotonic() > deadline:
            skipped.append(m["key"])
            continue
        if m.get("kind") == "trace":
            found = _trace_series(rows, m, x_axis, force, deadline, protocol, recipe, partly, real_axes)
            if not found:   # a trace with nothing to look at says so, as a reading with no numbers does
                filled = sum(1 for r in rows if isinstance(r.get(m["key"]), list) and any(
                    v is not None and v == v for v in r[m["key"]]))   # a NaN is kept as None: no data
                issues.append("%s: no data in its trace at any of its %d points" % (m["key"], len(rows)) if not filled
                              else "%s: not analysed, its traces are too short (fewer than 6 samples)" % m["key"])
            series += found
            trend = _trend(series, m["key"])
            if trend:
                trends.append(trend)
            continue
        if m.get("kind") == "image":
            continue   # camera frames: look_at shows them
        derived = derive.get(m["key"])
        factor, name, unit, how = derived or (1.0, m["key"], m["unit"], "")
        mine = rows
        if m["key"].split(".")[0] in unsettled:   # its instrument's first point, left out
            mine = [dict(rows[0], **{m["key"]: None})] + rows[1:]
        swept, start = "", factor   # R = reading * start / the excitation's own setting, where that was swept
        source, used = getattr(derived, "source", ""), getattr(derived, "value", 0.0)
        if derived and used and len({r.get(source) for r in rows if _number(r.get(source))}) > 1:
            # the excitation itself swept (a linearity check): each point over its own current, not the start's, with
            # its sign (a dc I-V from -1 µA to 1 µA is one resistance, not a step from -R to R; the report's chart too)
            swept, start = source, factor * used
            mine = [dict(r, **{m["key"]: r[m["key"]] * start / r[source]
                               if _number(r.get(m["key"])) and _number(r.get(source)) and r[source] else None})
                    for r in mine]
            factor, how = 1.0, how.split(", I = ")[0] + ", I from each point's own " + source
        values = [r.get(m["key"]) for r in mine]
        numbers = [v for v in values if _number(v)]
        if not numbers:
            issues.append("%s: no numbers at any of its %d points" % (m["key"], len(rows)))
            continue
        at: Dict[float, List[float]] = {}
        for r in mine if still is not None and x_axis is not None else []:
            if _number(r.get(x_axis["key"])) and _number(r.get(m["key"])):
                at.setdefault(float(r[x_axis["key"]]), []).append(float(r[m["key"]]) * factor)
        if 2 <= len(at) < 4:   # a few outer values, repeats at each: their means compared, never a curve's shape
            series.append(_repeats_along(at, x_axis, still, name, unit, m["key"], how))
            continue
        if x_axis is None:
            mean = sum(numbers) / len(numbers) * factor
            sd = _mad_sigma(numbers) * factor if len(numbers) > 2 else 0.0
            err = sd / math.sqrt(len(numbers)) if sd else None
            said_it = "%s = %s" % (name, _fmt_pm(mean, err, unit))
            if still is not None and len(numbers) > 1:   # repeats at one setting: their mean and spread
                said_it += ", the mean of %d repeated readings at %s = %s (spread %s)" % (
                    len(numbers), still[0]["key"], axis_value(still[0], still[1]), si(sd, unit))
            s = dict({"x": None, "y": m["key"], "kind": "value", "fit": None, "flags": [], "summary": said_it,
                      "results": [{"name": "mean", "value": _fmt_pm(mean, None, unit), **_numeric(mean, err, unit)}]},
                     **({"name": name, "chain": how} if how else {}))   # in ohms: R_xx, as the curves
            if still is not None:
                s["repeats"] = {"n": len(numbers), "at": "%s = %s" % (still[0]["key"], axis_value(still[0], still[1]))}
            series.append(s)
            continue
        if stepped is not None and m["key"] == stepped["key"]:   # a step response: each leg against time
            legs = step_legs(mine, meta.get("legs"))
            for to, part in [legs[k] for k in _spread(len(legs), CURVE_ROWS)]:
                ts = [float(r["t"]) if _number(r.get("t")) else None for r in part]
                t0 = next(t for t in ts if t is not None)
                s = analyze_curve([None if t is None else t - t0 for t in ts],
                                  [r.get(m["key"]) * factor if _number(r.get(m["key"])) else None for r in part],
                                  "time", name, "s", unit, None, deadline, recipe=analysis_recipes.get("generic"))
                s["y"], s["leg"] = m["key"], True
                if len(legs) > 1 and _number(to):
                    s["group"] = "step to %s" % axis_value(x_axis, to)
                series.append(s)
            continue
        # (the axes it swept, where its curves are told against a stated x: their read-backs are read-backs still)
        swept_too = [a for a in ctx.planned if a["key"] not in {b["key"] for b in real_axes} and a["key"] != m["key"]]
        followed = next((a for a in list(real_axes) + swept_too + moved
                         if tracks(a, m, [r.get(a["key"]) for r in rows], [r.get(m["key"]) for r in rows], readbacks)),
                        None)
        if followed is not None:   # a set point's read-back: checked for following it, never fitted as a finding
            s = _tracking([r.get(followed["key"]) for r in rows], [r.get(m["key"]) for r in rows], followed, m)
            series.append(s)
            continue
        grid = map_grid(mine, outer["key"], x_axis["key"], m["key"]) if outer is not None and len(real_axes) == 2 \
            else None   # (a map is two axes; a third loop's rows are curves, each named by both outer values)
        if grid is not None:   # a map: looked at as an image, not row by row
            outs, ins, z = grid
            s = analyze_map(outs, ins, z * factor, x_axis, outer, {"key": name, "unit": unit}, deadline)
            s["y"] = m["key"]
            if how:
                s["name"], s["chain"] = name, how
            series.append(s)
            continue
        groups: Dict[Any, List[Dict[str, Any]]] = {}
        mids = real_axes[:-1]   # every loop outside the curve's x: a nested sweep's rows are one per pair of values
        for r in mine:
            groups.setdefault(tuple(r.get(a["key"]) for a in mids) if len(mids) > 1 else
                              r.get(outer["key"]) if outer else None, []).append(r)
        every = list(groups.items())   # spread over the whole run: the first ones alone once stood for all of it
        outer_labels = axis_labels(rows, outer) if outer is not None else {}
        items = [every[k] for k in _spread(len(every), CURVE_ROWS)]
        if len(items) < len(every):   # (a nested sweep's rows are pairs of values: every loop named)
            partly.append("%s at %d of its %d %s" % (m["key"], len(items), len(every), "%s values" % outer["key"]
                                                     if len(mids) < 2 else "rows of " + " x ".join(a["key"] for a in
                                                                                             mids)))

        def one(k: int, models: Optional[Sequence[str]] = None) -> Dict[str, Any]:
            gval, grows = items[k]
            xs = [r.get(x_axis["key"]) for r in grows]
            ys = [r.get(m["key"]) * factor if _number(r.get(m["key"])) else None for r in grows]
            # a monitor, a guard or a held read-back still settling as the run started (in the order it was read): its
            # settling is the run's start, in time, never a feature along x; told from where it holds on, and it leads
            # nothing. In time, its settling is the curve (a time series' relaxation), said and never leading either
            timed_x = x_axis.get("unit") == "s" and x_axis.get("kind") == "time"
            # a held read-back settles toward its set point in time, whichever way the sweep went (a field swept
            # one way under a thermometer still coming in: 0.3.64's settle rule left 15 mK to come, said nowhere)
            how_held = held_how(ctx, m["key"], [r.get(m["key"]) for r in rows]) if m["key"] in held else ""
            settled = _settles(ys, None if timed_x or how_held == "held" else xs, 6.0 if how_held == "held" else 8.0) \
                if k == 0 and force is None and ctx.roles.get(m["key"]) in ("monitor", "read-back", "guard") else None
            if settled is not None and not timed_x:
                keep = [i for i, y in enumerate(ys) if _number(y)][settled[0]:]
                xs, ys = [xs[i] for i in keep], [ys[i] for i in keep]
            s = analyze_curve(xs, ys, x_axis["key"], name, x_axis.get("unit", ""), unit, force, deadline, protocol,
                              models,   # an outer loop's last row is the cut; a held read-back's settling is no shape
                              cut=truncated and (outer is None or gval == (
                                  tuple(rows[-1].get(a["key"]) for a in mids) if len(mids) > 1 else
                                  rows[-1].get(outer["key"])))
                              and m["key"] not in held, recipe=recipe_of(m["key"]))
            s["y"] = m["key"]
            if m["key"] in held or ctx.roles.get(m["key"]) == "read-back":
                # a setting's read-back resting at a value is the setting resting there, never a range clipping it:
                # Sam's field at 0 T after Bring to safe was "possibly clipped (check range or sensitivity)" (W035)
                s["flags"] = [f for f in s["flags"] if "possibly clipped" not in f]
            if s["kind"] in ("steady", "flat") and not timed_x:
                # its drift in time beside its slope along x, which a sweep that moves one way can't tell apart:
                # a laser heating the sample was "drift (slope) 0.0096 K/ps" against the delay (Kenji, F169)
                timed = [(float(r["t"]), float(r[m["key"]]) * factor) for r in grows
                         if _number(r.get("t")) and _number(r.get(m["key"]))]
                line = _linear(*zip(*timed)) if len(timed) >= 5 and \
                    max(t for t, _ in timed) > min(t for t, _ in timed) else None
                if line is not None:
                    s["results"].append({"name": "drift in time", "value": "%s %s" % (
                        _fmt_pm(line["values"][1], line["errors"][1], ""), _per(unit, "s")),
                        **_numeric(line["values"][1], line["errors"][1], _per(unit, "s"))})
            if how:   # told in ohms; drawn over the reading as recorded
                s["name"], s["chain"] = name, how
                if s.get("fit"):
                    s["fit"]["y"] = _recorded(s["fit"], grows, swept, x_axis["key"], start)
            if len(mids) > 1:
                s["group"], s["within"] = _groups(grows[0], mids, rows)
            elif outer is not None:
                # a swept value with every digit it was set to (mw.frequency = 2.8695 GHz, not 2.87 twice), in its
                # sweep's one prefix: the report's plots and the Analysis pane name it alike (axis_labels)
                s["group"] = axis_label(outer, gval, outer_labels) if _number(gval) else str(gval)
            if m["key"] in period_of and s["kind"] not in ("flat", "steady", "none", "tracking"):
                _period_part(s, grows, x_axis, period_of[m["key"]], unit, k == 0)
            pairs = [(x, y) for x, y in zip(xs, ys) if _number(x) and _number(y)]   # kept together: one gap shifts none
            px, py = [x for x, _ in pairs], [y for _, y in pairs]
            h = hysteresis(px, py, x_axis.get("unit", ""), unit)
            if h:
                s["flags"].append(h)
            elif s["kind"] not in ("flat", "steady", "none", "no fit"):
                same = _agree(px, py, unit)
                if same:
                    s["summary"] += "; " + same
            # settling is a relaxation, or may be one: an exponential that a parabola tells about as well (ambiguous)
            # still says so, its noise never turning an unsettled thermometer into "no problems found" (MR_AT_8K's
            # 7.961 K → 7.999 K, its exponential 3.4 AICc from a parabola: the merge of 0.3.63's runs and reports); a
            # held read-back the sweep drives (a thermometer a laser's power heats, linear in it) is a finding like any
            # other, and waiting would not settle it
            relaxing = s["kind"] == "relaxation" or s.get("withdrawn") == "exponential" or \
                s["kind"] == "ambiguous" and any(_family(str(shape)) == "decay" for shape in s.get("ambiguous") or [])
            passive = m["key"] in held or ctx.roles.get(m["key"]) in ("monitor", "read-back")
            if passive and py and relaxing and not timed_x:   # (in time, its settling is what a time series shows)
                s["unsettled"] = True
                first, last = next(y for y in ys if _number(y)), [y for y in ys if _number(y)][-1]
                # said as what it is, a drift in time, never as its shape along x: Sam's cooling thermometer was "1/e
                # over 124 mT" (W049), Erik's warming one "1/e over 7.478 MHz" (W025); its numbers are its time's
                timed = [(float(r["t"]), float(r[m["key"]]) * factor) for r in grows
                         if _number(r.get("t")) and _number(r.get(m["key"]))]
                ts = [t for t, _ in timed]
                took = " in %s" % si(ts[-1] - ts[0], "s") if len(ts) > 1 and ts[-1] > ts[0] else ""
                s["summary"] = "%s was still settling: it went from %s to %s%s as %s was swept, a drift in time, not " \
                               "a dependence on %s" % (name, si(first, unit), si(last, unit), took, x_axis["key"],
                                                       x_axis["key"])
                in_time = analyze_curve([t - ts[0] for t in ts], [y for _, y in timed], "time", name, "s", unit, None,
                                        deadline, recipe=analysis_recipes.get("generic")) if len(timed) >= 5 and \
                    ts[-1] > ts[0] else None
                s["results"] = in_time["results"] if in_time is not None else []
                s["params"], s["fit"], s["in_time"] = (in_time or {}).get("params") or {}, None, True
                if how_held == "free":
                    s["flags"].insert(0, free_words(ctx, m["key"], si(first, unit), si(last, unit), x_axis["key"]))
                elif m["key"] in held:
                    s["flags"].insert(0, "%s went from %s at the first point to %s at the last: it had not settled "
                                         "(or the sweep moved it), so the points were not all at one %s; let it "
                                         "settle (stabilize: on it) before the first point" % (
                                             held_subject(ctx, held, m["key"], how_held), si(first, unit),
                                             si(last, unit), m["key"]))
                else:
                    s["flags"].insert(0, "it went from %s at the first point to %s at the last in time, not with %s; "
                                         "let it settle before the first point" % (si(first, unit), si(last, unit),
                                                                                  x_axis["key"]))
            if not s.get("in_time"):
                _off_edge(s, px, x_axis["key"], x_axis.get("unit", ""))
            if settled is not None:
                s["unsettled"] = True
                left = "" if timed_x else ": %s left out of what is said of it" % (
                    "its first point is" if settled[0] == 1 else "its first %d points are" % settled[0])
                where = "as time went on%s" % ("" if timed_x else ", not with %s" % x_axis["key"])
                if how_held == "free":
                    s["flags"].insert(0, free_words(ctx, m["key"], si(settled[1], unit),
                                                    si([y for y in ys if _number(y)][-1], unit), x_axis["key"]))
                elif m["key"] in held:   # the read-back of a setting the run held: said as one
                    s["flags"].insert(0, "%s went from %s at the first point to %s at the last: it had not settled "
                                         "as the run started (it holds from point %d on, %s)%s; let it settle "
                                         "(stabilize: on it) before the first point" % (
                                             held_subject(ctx, held, m["key"], how_held), si(settled[1], unit),
                                             si([y for y in ys if _number(y)][-1], unit), settled[0] + 1, where, left))
                else:
                    s["flags"].insert(0, "still settling as the run started: %s at its first point, holding at %s "
                                         "from point %d on (%s)%s; let it settle before the first point (a longer "
                                         "stabilize: or settle:)" % (si(settled[1], unit), si(settled[2], unit),
                                                                    settled[0] + 1, where, left))
            return s
        found = [one(k) for k in range(len(items))]
        if outer is not None and force is None:
            _unify(found, one)
        series += found
        if outer is not None:
            trend = _trend(series, m["key"])
            if trend:
                trends.append(trend)

    # readings that share their physics tell one story: a doublet in the parts is fitted as one in their ratio, and
    # centres that disagree are an issue (a contrast's one Lorentzian through its parts' two lines, Erik)
    if rows and force is None and x_axis is not None and not only:
        issues += _cross_check(series, ctx, rows, x_axis, recipe, deadline)
    if ctx.sampled and x_axis is not None and rows:   # a ramp's points fall where its clock put them
        spread_out = _spacing([r.get(x_axis["key"]) for r in rows], x_axis)
        if spread_out:   # along the ramp's own axis, for the next step too (never a trace's frequency at each point)
            issues.append(spread_out)
            decided["spacing"] = {"said": spread_out, "axis": x_axis["key"]}
        sparse = _sparse_ramp(rows, x_axis)
        if sparse and not spread_out:
            issues.append(sparse)
    for s in series:   # a ratio whose parts' counts fall along x at a fixed integration: its noise grows where they
        # are few, which a wider sweep makes worse (Erik's T1 and echo, W019): said, for its issues and next step
        part = ratios.get(s["y"], (None,))[0] if x_axis is not None and not s.get("group") else None
        pairs = sorted((float(r[x_axis["key"]]), float(r[part])) for r in rows if part and _number(r.get(part)) and
                       _number(r.get(x_axis["key"]))) if part else []
        if len(pairs) >= 2 and pairs[0][1] > 0 and pairs[-1][1] > 0 and \
                max(pairs[0][1], pairs[-1][1]) >= 4 * min(pairs[0][1], pairs[-1][1]):
            fell = "its counts, %s, go from %s to %s along %s at a fixed integration" % (
                part, si(pairs[0][1], units.get(part, "")), si(pairs[-1][1], units.get(part, "")), x_axis["key"])
            s["counts_fall"] = {"part": part, "said": fell, "at": pairs[0][0] if pairs[0][1] < pairs[-1][1] else
                                pairs[-1][0], "unit": x_axis.get("unit", "")}
            s["flags"] = [f + " (%s)" % fell if f.startswith("its noise grows") else f for f in s["flags"]]
    # a phase whose window holds the resonance its magnitude shows, row by row, with no swing fitted beside its slope:
    # that slope holds the swing as much as the cables' delay (Priya's 2.5 MHz windows read "259 ns" for 50)
    lined = {(s.get("group"), s.get("x")): s for s in series if s["kind"] in ("peak", "dip") and not s.get("phase")}
    for s in series:
        mag = lined.get((s.get("group"), s.get("x"))) if s.get("phase") and s["kind"] == "phase" and \
            not s.get("swing_at") and not s.get("phase_untold") and s.get("turned") else None
        centre = ((mag or {}).get("params") or {}).get("center")
        span = s["turned"][3] if mag is not None else None
        if centre and span and span[0] < centre[0] < span[1]:
            unit = next((r.get("unit") for r in s["results"] if r.get("name", "").startswith("noise")), "")
            _phase_untold(s, "%s's line at %s lies inside this window, and no swing fits beside the slope: widen "
                             "the window to several line widths to tell the delay" % (
                                 mag.get("name") or mag["y"], _fmt_pm(*centre)), unit or "")
    if imported:   # data from elsewhere can't be measured again: no flag asks for more of it (Ngozi's 2019 warm-up
        # was told "measure ≥ 5 τ", F224)
        for s in series:
            s["flags"] = [f for f in s["flags"] if "measure ≥ 5 τ" not in f]
    clips = clipped_at(rows, scales)
    for s in series:   # a reading clipped at its sensitivity's full scale: the clip is no line, edge or headline (a
        # "dip at 2.96 V" that was a peak's falling side under a 5 µV clip, told to widen the sweep for it)
        if s["y"] in clips and s["kind"] not in ("flat", "none"):
            fs, setting, n = clips[s["y"]]
            s.update(kind="clipped", fit=None, results=[], params={}, no_headline=True,
                     summary="%s is clipped at the %s full scale of %s at %d points: its shape can't be told" % (
                         s.get("name") or s["y"], si(fs, units.get(s["y"], "")), setting, n),
                     flags=[f for f in s["flags"] if not re.search(
                         r"possibly clipped|runs off the sweep's|reaches the edge of the sweep|widen", f)])
    for s in series:   # a guard's flags never take the sweep further (a finer step through a gate's breakdown)
        if s["y"] in guards and x_axis is not None:
            s["flags"] = [_guarded(f, decided["guards"][s["y"]], x_axis["key"]) for f in s["flags"]]

    # the most telling curve leads: a resonance, a spot or an oscillation, then a relaxation, then a line, then the
    # rest; a read-back only when there is nothing else. A ratio leads over its parts; a guard reading (the leakage a
    # ramp watches) only over a reading that holds still (a gate-leakage test's 25σ slope lost to "tc.T_sample does
    # not depend on smu.V"), never over one of the measurement's own that shows no signal (Mei's dead R_xx, its
    # excitation at 0 V, lost to "smu.I is linear ... no problems found"); among equals, the first measured
    rank = {"peak": 3, "dip": 3, "oscillation": 3, "step": 3, "spot": 3, "spots": 3, "dark spot": 3, "relaxation": 2,
            "quadratic": 2, "ambiguous": 2, "fit": 2, "linear": 1, "structured map": 1, "points": 1, "phase": 0,
            "tracking": -1, "none": -2, "no fit": -2}
    quiet = ("flat", "steady")
    guarded = any(s["y"] in guards and s["kind"] not in quiet and rank.get(s["kind"], 0) >= 0 for s in series)
    lit_x = {s["y"] for s in series if s["kind"] not in quiet and rank.get(s["kind"], 0) >= 0}
    columns = [m["key"] for m in measures] + [a["key"] for a in real_axes]   # what a sigma_x or an X_noise is of

    def quadrature(y: str) -> bool:
        """A lock-in's Y beside its X that shows a signal (lockin.Y, or an import's scan1.y beside scan1.x): it never
        leads over that X, as in the reports' key numbers (Kenji's weak scan1.y line led over scan1.x's transient)."""
        base, dot, last = y.rpartition(".")   # an import's own y beside its x too, named bare since 0.3.62
        return last in ("Y", "y") and "%s%s%s" % (base, dot, "X" if last == "Y" else "x") in lit_x

    # the run's own readings dark only because the lock-in's own output drove nothing (no chain names them the
    # sample's), outside a gate sweep: what the run shows is its guard's (Alex's script I-V, "key result: X shows no
    # signal" beside its 970 GΩ line, W045); in a gate sweep the dead reading still leads (Mei's R_xx)
    unlit_only = bool(meta.get("dark")) and all(OWN_OUTPUT in str(d) for d in meta.get("dark") or []) and \
        ctx.type != "gate_sweep" and all(s["kind"] in ("flat", "none") for s in series
                                         if s["y"] not in guards and ctx.roles.get(s["y"]) in ("signal", "ratio"))

    def lead(ks: Tuple[int, Dict[str, Any]]) -> Tuple[Any, ...]:
        k, s = ks
        r = rank.get(s["kind"], 0)
        guard, still = s["y"] in guards and not unlit_only, s["kind"] in quiet
        # a signal of the measurement's own; then, beside a guard that shows one, a reading of its own that shows
        # none; the guard's signal; a reading that holds still; a guard that shows nothing, or the read-back of a
        # setting the run held, still settling (a thermometer's "falls exponentially with smu.V" led a gate test)
        level = 0 if s.get("unsettled") else \
            4 if not still and not guard else 3 if guarded and s["kind"] == "flat" and not guard else \
            2 if not still else 1 if not guard else 0
        # an uncertainty or noise column leads nothing it stands beside (Priya's import led with "q_loaded_err is
        # linear in p_vna_dbm", the reports' choosers likewise: chart.not_a_headline)
        spread = spread_column(s["y"], columns)
        # the reading the run says is its signal (analysis: signal:) leads whatever it shows; a phase leads nothing
        # else (a resonator's wrapped phase led its run as "maximum 180 deg", Priya)
        stated_signal = bool(ctx.signal) and ctx.signal in (s["y"], s.get("name"))
        return (not spread, stated_signal, not s.get("phase"), r >= 0, s["y"] not in parts, level,
                not quadrature(s["y"]), r, -k)
    primary = max(enumerate(series), key=lead)[1] if series else None
    if primary is not None and primary.get("group"):
        # of the leading column's rows that show the same, the one that shows it most against its noise: a gate map's
        # first slice, its dullest ("+7% at 2 T" where the 0 V slice rose 80%), once told the whole map. Its noise is
        # what its fit leaves where that is less: on a ramp up and down, unevenly spaced once sorted, the point-to-point
        # estimate of the steepest slice came out six times too high
        def strength(s: Dict[str, Any]) -> float:
            noises = [v for v in (s.get("scatter"), s.get("noise")) if _number(v) and v > 0]
            return (s.get("span") or 0.0) / (min(noises) if noises else 1e-300)
        same = [s for s in series if s["y"] == primary["y"] and s.get("group") and s["kind"] == primary["kind"]]
        primary = max(same, key=strength)
    if primary is not None:
        primary["lead"] = True   # what the assessment tells first (a tool's reply keeps it among the rows it shows)
    if primary is not None and primary["kind"] in ("peak", "dip") and not primary.get("group") and \
            ((primary.get("fit") or {}).get("model") in PEAKS or primary.get("flat_bottomed")) and \
            primary.get("x") in {a["key"] for a in real_axes} and \
            (recipe.name in ("cw_odmr", "pulsed_odmr") or protocol in ("cw", "pulsed_odmr")):
        # one ODMR line that two lines tell better, its centre between them: never a Rabi there (_next_step); one
        # claims.vet withdrew as flat-bottomed too (two overlapping lines beat it: Erik's cw_odmr_fine, W020, W021)
        pair = pair_hidden([r.get(primary["x"]) for r in rows], [r.get(primary["y"]) for r in rows])
        if pair:
            primary["pair"] = pair
            unit_x = next((a.get("unit", "") for a in real_axes if a["key"] == primary["x"]), "")
            primary["pair_unit"] = unit_x   # (a line claims.vet withdrew keeps no centre to give _next_step its unit)
            issues.append("%s: two lines, at %s and %s, fit better than one, whose centre lies between them" % (
                primary.get("name") or primary["y"], si(pair[0], unit_x), si(pair[2], unit_x)))
    # how far each swept axis went, for advice that would take it further (lab_edges: how far the lab lets it), in
    # the issues and the next step alike: a peak at a 2 T limit was "widen the range to see its full shape" in the
    # assessment beside "not possible here: magnet.B's upper limit ... stops magnet.B at 2 T" as the next step
    units_of = {a["key"]: a.get("unit", "") for a in real_axes + ctx.planned + moved}
    decided["units"] = units_of
    decided["x"] = primary.get("x") if primary is not None else None
    decided["edges"] = meta.get("edges") if isinstance(meta.get("edges"), dict) else {}
    decided["range"] = {}
    for key in units_of:
        vals = [float(r[key]) for r in rows if _number(r.get(key))]
        if vals:
            decided["range"][key] = (min(vals), max(vals))
    drive = ctx.planned[-1]["key"] if ctx.planned and ctx.x and ctx.x.get("key") != ctx.planned[-1]["key"] and \
        not ctx.imported and ctx.x.get("kind") == "stated" else None   # (a trace's frequency: no power sweeps it)
    decided["drive"] = {ctx.x["key"]: drive} if drive else {}   # a reading told as x: the setting that swept it

    def said(of: List[Dict[str, Any]]) -> List[str]:   # a reading its chain names by its name, in its unit
        return ["%s%s: %s" % (s.get("name") or s["y"], " (" + s["group"] + ")" if s.get("group") else "",
                              _within_lab(f, dict(decided, x=s.get("x")))) for s in of for f in s["flags"]]
    issues += said([s for s in series if s is primary] + [s for s in series if s is not primary and
                                                           s["y"] not in parts])   # the leading curve's first
    # the sensitivity's issue leads the run's own (a settle issue once pushed it out of the assessment): what its
    # readings are worth comes first; a stop's own issue stays first
    at = 1 if issues and str(issues[0]).startswith("run stopped after") else 0
    issues[at:at] = scale_issues(rows, series, scales, {m["key"]: m.get("unit", "") for m in measures})
    if skipped:
        issues.append("not analysed in the %.0f s the automatic analysis takes: %s (analyze_run with column analyses "
                      "one)" % (time_limit, ", ".join(skipped)))
    if spreads:
        quality.append("%s, the uncertainties of readings beside them, kept and not fitted on their own" % ", ".join(
            spreads))
    if partly:
        issues.append("only some curves analysed: %s, spread from the first to the last (fit_run with where fits any "
                      "of the others)" % "; ".join(partly))
    if force:   # a model asked for that rows don't support: how many, never "no problems found" beside the one it fits
        for key in dict.fromkeys(s["y"] for s in series if s.get("group") or s["kind"] == "no fit"):
            mine_rows = [s for s in series if s["y"] == key and s["kind"] not in ("tracking", "none")]
            failed = [s for s in mine_rows if s["kind"] == "no fit"]
            if failed and len(mine_rows) == 1:
                issues.append("the %s model asked for doesn't describe %s" % (force, key))
            elif failed:
                issues.append("the %s model asked for describes %s of the %d rows of %s; %s says why beside it" % (
                    force, "none" if len(failed) == len(mine_rows) else str(len(mine_rows) - len(failed)),
                    len(mine_rows), key, "each" if len(failed) == len(mine_rows) else "each of the others"))
    findings = [s for s in series if s["kind"] not in ("tracking", "none")]
    # the measurement's own readings, beside its guards and the read-backs of what it held, unless the sweep drove them
    mine = [s for s in findings if s["y"] not in guards and
            (s["y"] not in held or (s["kind"] not in quiet and not s.get("unsettled")))]
    own = mine or findings
    lit = list(dict.fromkeys(s["y"] for s in findings if mine and s["y"] in guards and s["kind"] not in quiet and
                             rank.get(s["kind"], 0) >= 0))
    # no signal of its own is never "no problems found": none at all, or a dead reading that leads beside a guard's
    if rows and measures and series and own and (all(s["kind"] in ("flat",) for s in own) or
                                                  (lit and primary is not None and primary["kind"] == "flat")):
        dead = list(dict.fromkeys(s["y"] for s in own if s["kind"] == "flat"))
        # what each lit guard guards (a thermometer under laser.power's guard never "guards the sweep" of magnet.B)
        drives = list(dict.fromkeys(decided["guards"][k]["drive"] for k in lit if decided["guards"][k]["drive"]))
        what = " and ".join(drives) if len(drives) == 1 or len(drives) == len(lit) and drives else "the sweep"
        unlit = "; ".join(meta.get("dark") or [])   # and why, where Kelvin knew it: an output off, no excitation
        told = ("%s show%s no signal above the noise; only %s, which guard%s %s, show%s one" % (
            ", ".join(dead), "" if len(dead) > 1 else "s", ", ".join(lit), "" if len(lit) > 1 else "s", what,
            "" if len(lit) > 1 else "s") if lit else "no measured column shows a signal above the noise") + \
            ("; " + unlit if unlit else "")
        if meta.get("hands_held") and meta.get("hands_on"):   # the lock held every drive all run: as expected, no
            # problem of the run's (Jordan's stable log under a lock carried a warning for its dark smu.I, F011)
            quality.append("%s, as expected: %s held every drive at safe" % (told, meta["hands_on"]))
        else:
            issues.append(told)
    elif rows and primary is not None and primary.get("no_line") and primary["kind"] in quiet:
        # what the run looks for is a line (an ODMR's) and none stands out of the noise where it leads: it can't be
        # told yet, never "no problems found" (F096's faint doublet, 0.4 % deep on 3e4 counts)
        issues.append("no %s line stands out of the noise yet: none can be told from these points" % recipe.title)
    # a run that ended early says so first, and where (its stop's own issue is then no second sentence), before any
    # fit: a breakdown read as a clean resistance, a sweep stopped half way as a decay (Sam, Tomás)
    first = _cut_said(cut, decided["trip"]) if cut is not None and rows else ""
    stop_issue = issues[0] if first and issues and issues[0].startswith("run stopped after") else None
    shown = [i for i in issues if i is not stop_issue][:1]   # a ratio's parts' own quirks (the counts falling as the
    issues += said([s for s in series if s is not primary and s["y"] in parts])   # sequence lengthens) come last

    head_line = _headline(primary, ctx, series)
    flank = _peak_flank(primary, ctx, rows) if not first else ""
    if flank:   # a flank's slope is no result of its own: the peak it is part of is (Prof. Adeyemi, F131)
        head_line = None
    sentences = [first + "."] if first else []
    if primary:
        head, name = primary["summary"], primary.get("name") or primary["y"]
        if primary.get("group") and head.startswith((name + " ", name + ":")):   # which row, as its issues name it
            head = "%s (%s)%s" % (name, primary["group"], head[len(name):])
        sentences.append(_cap(head, columns) + ("" if head.endswith(".") else "."))
    if flank:
        sentences.append("These points are %s." % flank)
    varies = (head_line or {}).get("varies")
    if varies:   # the map's headline is no one row's: how far its rows differ (Tomás's gate map, W012)
        sentences.append("Across %s, its %s goes from %s (%s) to %s (%s)." % (
            varies["over"], varies["what"], si(varies["from"][0], head_line["unit"]),
            varies["from"][1], si(varies["to"][0], head_line["unit"]), varies["to"][1]))
    if trends:
        lead_trend = next((t for t in trends if primary and primary["y"] in t), trends[0])
        sentences.append(_cap(lead_trend, columns) + ".")
    if shown:
        sentences.append(_cap(shown[0], columns) + ("." if not shown[0].endswith(".") else ""))
    elif not first:
        sentences.append("%s%s." % (_cap(quality[0] if quality else "run complete", columns),
                                    "" if issues else "; no problems found"))
    nxt = _next_step(primary, issues, trends, protocol, meta, imported, decided)
    better = _no_better(primary, ctx, meta) if primary is not None else ""
    if better and re.search(r"\b[Aa]verag(e|ing) (longer|more)\b", nxt):   # it was tried, and didn't help
        nxt = better + "."
    if flank:   # never "linear; extend the range" on part of a peak just measured whole
        peak = ctx.peak
        nxt = "Compare with run %s, whose peak this is; sweep across the whole peak to see whether it moved." % \
            peak["run_id"]
    nxt = _within_lab(nxt, decided)
    if meta.get("hands_on") and primary is not None:
        # with hands on the sample nothing is driven: no step goes ahead before it is unlocked (Jordan's log, "Stable:
        # go ahead with the measurement", under a lock only the owner could lift), and a "no signal" is the lock's
        # where it held the drives all the run long (hands_known), never where it stopped a run that drove the sample
        hands = str(meta["hands_on"])
        nxt = "No signal: %s, so every drive was held at safe and nothing drove the sample; measure again once it is " \
              "unlocked." % hands if primary["kind"] == "flat" and meta.get("hands_held") else \
            "%s, so every drive stays at safe until it is unlocked; then: %s" % (_cap(hands), nxt)
    # the leading column's results first, a ratio's parts last: a report's key result is the first (an echo's
    # headline was a window's counts, "11.2 ± 0.5 µs time constant tau (T2), counter.signal")
    series.sort(key=lambda s: (primary is not None and s["y"] != primary["y"], s["y"] in parts))
    out = {"series": series, "quality": quality, "issues": issues, "trends": trends,
           "assessment": " ".join(sentences), "next": nxt,
           # what the run was and what its recipe makes of it, for the reports (the results workstream's RunResult)
           "context": ctx.as_dict(), "recipe": ctx.type, "headline": head_line}
    if cut is not None:   # kept with the analysis: the reports mark the run preliminary, and its plots the trip
        out["cut"] = dict(cut, said=first)
    if decided["trip"] is not None:
        out["trip"] = decided["trip"]
    from .stepresponse import into   # a stepped set point's response, leg by leg, leads (Tom, F148)
    return into(out, rows, axes, measures, meta)


def real_clock(times: Sequence[Any], ts: Sequence[Any], apart: Optional[Sequence[Any]] = None
               ) -> Tuple[Optional[List[float]], str]:
    """A time plan's time column as the time each point was read, decided here for every reader (the analysis, the
    reports' charts, the portal's, fit_run and plot_runs alike: a report drew a fit on real seconds over its points on
    the plan's): each trace from where its clock starts, plus the engine's t since that trace's first point. A repeat's
    or an outer value's trace starts its clock again (apart: what sets each point's trace apart, its other loops'
    values), so each is told on its own: taken over the whole run, the repeats of a 60 s trace read "the run took 121 s
    for its 60 s" and the second drawn at 62 to 122 s. Also what to say where the points came more than a fifth slower
    than the plan's period: a 60 s trace "every 0.02" s took 120 s, its τ came out 7.5 s for a real 15 s and "stable
    over 60 s" (Lucas). A point that lacks either (one logged while a stabilize: waited) is left as it was. (None, "")
    where t agrees with the plan's clock to 1 %."""
    n = len(times)
    if len(ts) != n:
        return None, ""
    idx = [i for i in range(n) if _number(times[i]) and _number(ts[i])]
    if len(idx) < 3:
        return None, ""
    tag = [str(v) for v in apart] if apart is not None and len(apart) == n else None   # (NaN is never equal to itself)
    starts = [0] + [k for k in range(1, len(idx)) if not float(times[idx[k]]) > float(times[idx[k - 1]]) or
                    (tag is not None and tag[idx[k]] != tag[idx[k - 1]])]
    out: List[Any] = list(times)
    nominal = real = 0.0
    steps = 0
    for a, b in zip(starts, starts[1:] + [len(idx)]):
        n0, t0 = float(times[idx[a]]), float(ts[idx[a]])
        for k in range(a, b):
            out[idx[k]] = n0 + (float(ts[idx[k]]) - t0)
        if b - a > 1:
            nominal += float(times[idx[b - 1]]) - n0
            real += float(ts[idx[b - 1]]) - t0
            steps += b - a - 1
    if not steps or not nominal > 0 or not real > 0 or abs(real - nominal) <= 0.01 * nominal:
        return None, ""
    every, took = nominal / steps, real / steps
    said = ""
    if took > 1.2 * every:
        said = "the points came every %s, not every %s as planned: %s %s for %s %s, so its curves are told against " \
               "the time each point was read" % (si(took, "s"), si(every, "s"), "the run took" if len(starts) == 1
                                                  else "its %d traces took" % len(starts), si(real, "s"),
                                                  "its" if len(starts) == 1 else "their", si(nominal, "s"))
    return out, said


def real_time(rows: List[Dict[str, Any]], axes: Sequence[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], str]:
    """A time plan's rows with its time column as the time each point was read (real_clock), and what to say of it;
    rows as they were for a run without a time axis, or whose t agrees with its clock."""
    key = next((a["key"] for a in axes or () if isinstance(a, dict) and a.get("kind") == "time" and a.get("key")),
               None)
    if key is None or len(rows) < 3:
        return rows, ""
    others = [a["key"] for a in axes if isinstance(a, dict) and a.get("key") and a["key"] != key]
    told, said = real_clock([r.get(key) for r in rows], [r.get("t") for r in rows],
                            [tuple(r.get(k) for k in others) for r in rows] if others else None)
    if told is None:
        return rows, ""
    return [dict(r, **{key: v}) for r, v in zip(rows, told)], said


def _period_part(s: Dict[str, Any], rows: List[Dict[str, Any]], x_axis: Dict[str, str], ratio: str,
                 unit: str, first: bool = True) -> None:
    """A ratio's part in a run whose swept time changes the sequence's period: its counts fall as the period
    lengthens at a fixed integration time, whatever the spins do, so its shape is no result. Told without a model
    (where it starts and ends), with no fit, numbers to follow or headline, each row of an outer loop alike (rows:
    the curve's own); the ratio is the measurement. first: its first row, where the reason is said."""
    key, xk = s["y"], x_axis["key"]
    pairs = sorted((float(r[xk]), float(r[key])) for r in rows if _number(r.get(xk)) and _number(r.get(key)))
    flag = "its counts fall as the period lengthens with %s (fewer repetitions in each integration), whatever the " \
           "spins do: %s, their ratio, is the measurement" % (xk, ratio)
    # (a decay's "measure ≥ 5 τ" is no advice for counts that follow the period, nor a shape's flag of them: a Rabi's
    # oscillating signal "deviates from a straight line beyond the noise ... look for curvature" was an issue, Erik);
    # said once, on its first row
    shape = ("τ to pin down", "straight line", "under-resolved", "edge of the sweep", "periods lie in the sweep",
             "wider than the", "extend beyond", "doesn't follow its shape", "its noise grows", "lies above every point",
             "lies below every point")
    s["flags"] = [f for f in s["flags"] if not any(w in f for w in shape)]
    if first:
        s["flags"].append(flag)
    s["not_a_result"] = "the counts of one window follow the sequence's period"
    if len(pairs) < 2:
        s.pop("params", None)
        s["fit"] = None
        return
    (x0, y0), (x1, y1) = pairs[0], pairs[-1]
    what = s.get("name") or key
    steps = [b[1] - a[1] for a, b in zip(pairs, pairs[1:])]
    along = sum(1 for d in steps if d * (y1 - y0) > 0) / max(1, len(steps))
    s["kind"] = "monotonic" if along >= 0.7 else "structured"
    s["summary"] = "%s %s from %s at %s = %s to %s at %s (the period lengthens with %s: not a %s of the spins; %s, " \
                   "their ratio, is the measurement)" % (
                       what, "falls" if y1 < y0 else "rises", si(y0, unit), xk, si(x0, x_axis.get("unit", "")),
                       si(y1, unit), si(x1, x_axis.get("unit", "")), xk,
                       "relaxation" if s["kind"] == "monotonic" else "shape", ratio)
    s["results"] = [{"name": "at %s = %s" % (xk, si(x0, x_axis.get("unit", ""))), "value": si(y0, unit),
                     **_numeric(y0, None, unit)},
                    {"name": "at %s = %s" % (xk, si(x1, x_axis.get("unit", ""))), "value": si(y1, unit),
                     **_numeric(y1, None, unit)}]
    s.pop("params", None)
    s["fit"] = None


def _lines_of(s: Dict[str, Any]) -> List[Tuple[float, float, Optional[float]]]:
    """(centre, its error, FWHM) of each line a curve's analysis found, lowest first."""
    by = {str(r.get("name")): r for r in s.get("results") or []}
    out = []
    for k in ("", " 1", " 2"):
        c = by.get("center" + k)
        w = next((r for n, r in by.items() if n.startswith("FWHM") and (n.endswith(k) if k else not n[-1].isdigit())),
                 None)
        if c is not None and _number(c.get("num")) and _number(c.get("err")):
            out.append((float(c["num"]), float(c["err"]), float(w["num"]) if w and _number(w.get("num")) else None))
    return sorted(out)


def _cross_check(series: List[Dict[str, Any]], ctx: Any, rows: List[Dict[str, Any]], x_axis: Dict[str, str],
                 recipe: Any, deadline: Optional[float]) -> List[str]:
    """Readings that share their physics (context.families: a ratio, its parts and their rate; a lock-in's X and R)
    tell one story, or the run says they don't. Where a part shows two lines and the lead one, the lead is fitted with
    the family's two (its single Lorentzian lay between them: Erik's CW ODMR, sent to the midpoint for its Rabi);
    centres the readings put at different places, beyond their errors and a quarter of a width, are an issue, so
    never "no problems found". The issues, in words; the lead's series is replaced where two lines tell it."""
    import dataclasses
    issues: List[str] = []
    units = {m["key"]: m.get("unit", "") for m in ctx.measures}
    from .claims import agree   # one verdict on two lines for readings that share their physics (W024)
    agree(series, ctx.families, rows, x_axis, units, ctx.protocol)
    for fam in ctx.families:
        k_lead = next((i for i, s in enumerate(series) if s["y"] == fam[0] and not s.get("group")), None)
        members = [s for s in series if s["y"] in fam[1:] and not s.get("group") and s["kind"] in ("peak", "dip")
                   and not s.get("not_a_result")]
        if k_lead is None or not members:
            continue
        lead = series[k_lead]
        two = [s for s in members if s.get("lines") == 2]
        if two and lead.get("lines") != 2 and lead["kind"] in ("peak", "dip", "steady", "ambiguous"):
            xs = [r.get(x_axis["key"]) for r in rows]
            ys = [r.get(fam[0]) for r in rows]
            again = analyze_curve(xs, ys, x_axis["key"], lead.get("name") or fam[0], x_axis.get("unit", ""),
                                  units.get(fam[0], ""), None, deadline, ctx.protocol,
                                  ("lorentzian", "double_lorentzian"), recipe=dataclasses.replace(recipe, doublet=True))
            if again.get("lines") == 2:
                again["y"] = fam[0]
                for k in ("name", "chain"):
                    if lead.get(k):
                        again[k] = lead[k]
                again["summary"] += " (two lines, as %s shows)" % (two[0].get("name") or two[0]["y"])
                series[k_lead] = lead = again
        mine = _lines_of(lead) if lead["kind"] in ("peak", "dip") else []
        if not mine and lead["kind"] not in ("flat", "steady"):
            # a shape that is no line (a lock-in's X out of phase, dispersive, 180σ; a curve ambiguous between two
            # shapes): it has no centres to compare, and it is no "no line above its noise" either
            continue
        x_unit = x_axis.get("unit", "")
        for s in members:
            theirs = _lines_of(s)
            if not theirs:
                continue
            who, them = lead.get("name") or lead["y"], s.get("name") or s["y"]
            if not mine or len(mine) != len(theirs):
                said = " and ".join(_fmt_pm(c, e, x_unit) for c, e, _ in theirs)
                count = {1: "one line", 2: "two lines"}
                here = "no line above its noise" if not mine else "%s, at %s," % (
                    count.get(len(mine), "%d lines" % len(mine)),
                    " and ".join(_fmt_pm(c, e, x_unit) for c, e, _ in mine))
                issues.append("%s shows %s where %s, which shares its physics, shows %s, at %s: %s" % (
                    who, here, them, count.get(len(theirs), "%d lines" % len(theirs)), said,
                    "its one centre lies between them, where neither line is" if mine and len(mine) < len(theirs)
                    else "the two don't tell one story"))
                lead.setdefault("family_lines", {"from": s["y"], "lines": [[c, e] for c, e, _ in theirs]})
                continue
            for (c1, e1, w1), (c2, e2, w2) in zip(mine, theirs):
                err = math.hypot(e1, e2)
                width = min([w for w in (w1, w2) if w] or [0.0])
                if abs(c1 - c2) > 3 * err and abs(c1 - c2) > 0.25 * width:
                    issues.append("%s and %s, which share their physics, put a line at different places: %s against "
                                  "%s (%.1fσ apart)" % (who, them, _fmt_pm(c1, e1, x_unit), _fmt_pm(c2, e2, x_unit),
                                                       abs(c1 - c2) / (err or 1e-300)))
                    break
    return issues


def _spacing(xs: Sequence[Any], x_axis: Dict[str, str]) -> str:
    """Points a ramp put badly along its x: one gap over a third of the range and many times the typical step (a
    temperature ramp sampled every 10 s: one point between 1.6 K and 9.6 K, seven within 16 K to 18 K, "no problems
    found", Prof. Adeyemi). In words, with where most of them lie and what would help; "" for points spread well."""
    v = sorted(float(x) for x in xs if _number(x))
    if len(v) < 5:
        return ""
    span = v[-1] - v[0]
    gaps = [b - a for a, b in zip(v, v[1:])]
    if span <= 0:
        return ""
    k = max(range(len(gaps)), key=lambda i: gaps[i])
    typical = sorted(gaps)[len(gaps) // 2]
    if gaps[k] <= span / 3 or gaps[k] <= 4 * max(typical, 1e-300):
        return ""
    unit, key = x_axis.get("unit", ""), x_axis["key"]
    window = 0.2 * span   # the densest fifth of the range, and how many of the points lie in it
    best = max(((sum(1 for y in v if x <= y <= x + window), x) for x in v), key=lambda t: t[0])
    dense = " while %d of the %d lie within %s to %s" % (best[0], len(v), si(best[1], unit),
                                                          si(min(best[1] + window, v[-1]), unit)) \
        if best[0] >= len(v) / 2 else ""
    return "the points are spread badly over %s: none between %s and %s (%.0f%% of the range)%s; take its points by " \
           "%s (a step in it) or ramp at a steady rate, so the curve is sampled where it changes" % (
               key, si(v[k], unit), si(v[k + 1], unit), 100 * gaps[k] / span, dense, key)


def _sparse_ramp(rows: List[Dict[str, Any]], x_axis: Dict[str, str]) -> str:
    """A ramp sampled with few points over its range, and how fast it went (its read-back's change per minute, by the
    time each point was read): too few to read a shape from, and at speed the sample may lag what its thermometer reads
    (Wei's warming ramp, 10 points over 17.5 K in 3 minutes, was "no problems found"). "" for 15 points or more."""
    pts = [(float(r[x_axis["key"]]), float(r["t"])) for r in rows if _number(r.get(x_axis["key"])) and
           _number(r.get("t"))]
    if len(pts) < 3 or len(pts) >= 15:
        return ""
    xs = [p[0] for p in pts]
    span = max(xs) - min(xs)
    took = pts[-1][1] - pts[0][1]
    if not span > 0:
        return ""
    unit = x_axis.get("unit", "")
    rate = " (it went %s/min)" % si(span / took * 60, unit) if took > 0 else ""
    return "only %d points over %s %s to %s%s: too few to read a shape from, and a fast ramp may run ahead of the " \
           "sample; ramp slower or measure more often" % (len(pts), x_axis["key"], si(min(xs), unit),
                                                         si(max(xs), unit), rate)


def _headline(primary: Optional[Dict[str, Any]], ctx: Any, series: Optional[Sequence[Dict[str, Any]]] = None
              ) -> Optional[Dict[str, Any]]:
    """The run's headline number by its recipe: {name, value, error, unit, source: "auto", reading} from the leading
    curve's results, or None where there is none to stand on: a run that ended early, a curve that is ambiguous, no
    fit, no signal, a ratio's part, a type whose headline is a ratio's (a T1) on a reading that is no ratio, a read-back
    still settling, or a model the analysis found wrong for the curve (no_headline: a second frequency beside one
    cosine, a line's background extrapolated past every point, residuals that run). series: the run's, so a row of an
    outer loop heads only as what its rows show (varies)."""
    from . import analysis_recipes as recipes
    from .context import transverse
    recipe = ctx.recipe
    steady = primary is not None and primary["kind"] == "steady" and recipe.name == "time_series"   # a monitor's mean
    # (an ambiguous curve whose two shapes agree on its centre keeps the kind of a peak: it is still ambiguous)
    if primary is None or ctx.partial or primary.get("not_a_result") or primary.get("ambiguous") or \
            primary.get("unsettled") or primary.get("no_headline") or (
            primary["kind"] in ("ambiguous", "no fit", "none", "tracking", "flat", "steady", "value", "structured",
                                "monotonic", "structured map") and not steady):
        return None
    if recipe.ratio_only and primary["y"] not in ctx.ratios:
        return None
    key = getattr(ctx, "key", "") or ""
    hit = recipes.declared(key, primary.get("results") or []) if key else None
    if hit is not None:   # the plan's own key result (analysis: {key: R at base}): Larsen's teaching R(T)
        found: Optional[Tuple[str, Dict[str, Any]]] = (str(hit["name"]), hit)
    elif recipe.headline:
        found = recipes.headline_of(recipe, primary.get("results") or [],
                                    transverse(primary["y"]) or transverse(primary.get("name")))
    else:   # no recipe of its own: the leading curve's first result with an error (a centre, a slope, a time)
        r = next((r for r in primary.get("results") or [] if _number(r.get("num")) and _number(r.get("err"))), None)
        found = (r["name"], r) if r is not None else None
    if found is None:
        return None
    name, r = found
    name = recipes.headline_name(recipe, name, getattr(ctx, "material", "") or "")   # a Dirac point on graphene only
    out = {"name": name, "value": r["num"], "error": r.get("err"), "unit": r.get("unit") or "", "source": "auto",
           "reading": primary.get("name") or primary["y"], "result": r["name"], "text": r["value"]}
    if primary.get("group"):
        out["group"] = primary["group"]
        # one row of a map heads it only where the others agree: a gate map's MR is 20 % at 0 and 3 V, 2.7 % at
        # -6 V, and "magnetoresistance 20.0 %" misstated the map (Tomás, W012). Where its rows differ by more than
        # their errors (or a tenth, without errors), the headline is said as its largest with where it is least
        # (each row's result of the recipe's name: a parabola's "change at" is at whichever end is farther from its turn)
        prefix = next((p for p, _ in recipe.transverse + recipe.headline if r["name"].startswith(p)), r["name"])
        rows = []
        for s in series or []:
            if s["y"] == primary["y"] and s.get("group") and s["kind"] == primary["kind"]:
                x = next((x for x in s.get("results") or [] if str(x.get("name", "")).startswith(prefix) and
                          _number(x.get("num"))), None)
                if x is not None:
                    rows.append((s, x))
        if len(rows) >= 2:
            vals = [x["num"] for _, x in rows]
            errs = [x["err"] for _, x in rows if _number(x.get("err"))]
            spread = max(vals) - min(vals)
            if spread > (3 * math.sqrt(2) * max(errs) if len(errs) == len(vals) else 0.1 * max(abs(v) for v in vals)):
                lo = min(rows, key=lambda sx: sx[1]["num"])
                hi = max(rows, key=lambda sx: sx[1]["num"])
                out["name"] = "%s at %s (%s at %s to %s at %s, across its %d rows)" % (
                    name, primary["group"], lo[1]["value"], lo[0]["group"], hi[1]["value"], hi[0]["group"],
                    len(rows))
                out["result"] = ""   # the map's, no one row's
                out["varies"] = {"over": _inner(primary).split(" = ")[0], "rows": len(rows), "what": name,
                                 "from": [lo[1]["num"], lo[0]["group"]], "to": [hi[1]["num"], hi[0]["group"]]}
    return out




def _peak_flank(primary: Optional[Dict[str, Any]], ctx: Any, rows: Sequence[Dict[str, Any]]) -> str:
    """Where this sweep covers one side of a peak a recent run of the device found along the same x (context.
    recent_peak), what it is: "the rising flank of the peak at 1.500 V measured at 13:01 (run ...)"; "" otherwise.
    Prof. Adeyemi's flank, minutes after the full peak, was "linear; extend the range" (F131)."""
    peak = getattr(ctx, "peak", None)
    if not isinstance(peak, dict) or primary is None or primary.get("group") or \
            primary["kind"] not in ("linear", "quadratic", "monotonic", "step", "relaxation"):
        return ""
    if primary.get("x") != peak.get("x") or not ({primary.get("y"), primary.get("name")} & set(peak["readings"])):
        return ""
    xs = [float(r[primary["x"]]) for r in rows if _number(r.get(primary["x"]))]
    if len(xs) < 2:
        return ""
    lo, hi, c, w = min(xs), max(xs), peak["center"], peak["width"]
    if lo < c - 3 * w or hi > c + 3 * w or (lo < c - w / 4 and hi > c + w / 4):   # past its reach, or across it
        return ""
    below = hi <= c + w / 4
    side = ("rising" if below else "falling") if peak["kind"] == "peak" else ("falling" if below else "rising")
    return "the %s flank of the %s at %s measured at %s (run %s)" % (side, peak["kind"], si(c, peak["unit"]),
                                                                     peak["at"], peak["run_id"])


def _no_better(primary: Dict[str, Any], ctx: Any, meta: Dict[str, Any]) -> str:
    """Where the run before this one of the same readings (context.previous) took less time per point and its noise
    was not higher by enough, averaging longer didn't help: said, in place of "average longer" again (Priya's second
    trace averaged ten times longer at 1.52 dB against 1.63 dB, and was told "Average longer" again). "" otherwise."""
    prev = ctx.previous if isinstance(getattr(ctx, "previous", None), dict) else None
    now = primary.get("scatter")
    points, took = meta.get("points"), meta.get("duration_s")
    if not prev or not _number(now) or now <= 0 or not _number(points) or not points or not _number(took):
        return ""
    then = (prev.get("noise") or {}).get(primary["y"])
    longer = float(took) / float(points) / max(float(prev.get("per_point_s") or 0.0), 1e-300)
    if not _number(then) or longer < 2 or then / now >= 1.4:
        return ""
    unit = next((r.get("unit") for r in primary.get("results") or [] if r.get("name", "").startswith("noise")), "")
    return "Averaging longer didn't lower the noise: %s rms here, with %.0f times the time per point of run %s, " \
           "which had %s rms. It isn't noise that averages away: raise the signal (the drive or excitation) or find " \
           "where the noise comes from, rather than averaging longer" % (si(now, unit or ""), longer, prev["run_id"],
                                                                         si(then, unit or ""))


def _trace_series(rows: List[Dict[str, Any]], m: Dict[str, str], x_axis: Optional[Dict[str, str]],
                  force: Optional[str], deadline: Optional[float] = None,
                  protocol: Optional[str] = None, recipe: Optional[Any] = None,
                  partly: Optional[List[str]] = None, axes: Optional[Sequence[Dict[str, Any]]] = None
                  ) -> List[Dict[str, Any]]:
    """A run's traces (one per point), TRACE_ROWS of them spread over the run first, then every other row while two
    fifths of the analysis' time last (a 27-row power x IFBW sweep was told at 12: Aisha, F321), with one model for
    all, in the run's order. recipe: the run's (a resonator's never takes a Gaussian). partly: told which rows were not
    looked at, each named by every loop that changes (trace_row_label), where not all were (a 13-row power sweep listed
    12 rows, its -50 dBm one never said: Priya; a nested sweep's listed "1 kHz, 100 Hz, 1 kHz" without its power)."""
    picked = _spread(len(rows), TRACE_ROWS)
    start = time.monotonic()
    spare = start + TRACE_SPARE * (deadline - start) if deadline is not None else math.inf
    order = picked + [i for i in range(len(rows)) if i not in set(picked)]
    items = [(i, rows[i], rows[i].get(m["key"])) for i in order]
    items = [(i, r, ys) for i, r, ys in items if isinstance(ys, list) and len(ys) >= 6]

    def one(k: int, models: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        _, r, ys = items[k]
        xs = trace_x(r, m["key"], len(ys))
        s = analyze_curve(xs, ys, "frequency" if m.get("x_unit") == "Hz" else "x", m["key"], m.get("x_unit", ""),
                          m["unit"], force, deadline, protocol, models, recipe=recipe)
        _off_edge(s, xs, s["x"], m.get("x_unit", ""))   # its own x to widen, never the setting that stepped the traces
        if x_axis is not None and len(rows) > 1:   # named by every loop that changes, a nested sweep's outer one too
            s["group"], within = trace_row_label(rows, r, axes or [x_axis])
            if within:
                s["within"] = within
        # keep curves light for the browser, each stretch's lowest and highest kept: every other point stepped over a
        # narrow resonance's top (Aisha, F035)
        if s.get("fit"):
            from .cards import thin
            keep = thin(s["fit"]["y"], max(FIT_POINTS, len(s["fit"]["y"]) // 2))
            s["fit"]["x"], s["fit"]["y"] = [s["fit"]["x"][i] for i in keep], [s["fit"]["y"][i] for i in keep]
        return s
    done: List[Tuple[int, Dict[str, Any]]] = []
    for k, (i, _, _) in enumerate(items):
        if (deadline is not None and time.monotonic() > deadline) or (i not in picked and time.monotonic() > spare):
            break
        done.append((k, one(k)))
    done.sort(key=lambda ks: items[ks[0]][0])   # in the run's order
    out = [s for _, s in done]
    if force is None and x_axis is not None:
        ks = [k for k, _ in done]
        _unify(out, lambda j, models=None: one(ks[j], models))
    # (a row without a trace to look at is no row left out: that is said of the column)
    seen = {items[k][0] for k, _ in done} | (set(range(len(rows))) - {i for i, _, _ in items})
    if partly is not None and len(seen) < len(rows) and x_axis is not None:
        left = [trace_row_label(rows, rows[i], axes or [x_axis])[0] for i in range(len(rows)) if i not in seen]
        partly.append("%s at %d of its %d rows (not at %s)" % (m["key"], len(seen), len(rows),
                                                              "; ".join(left[:6]) + (" …" if len(left) > 6 else "")))
    return out


GUARDED = (   # a flag's advice that would take a sweep further, and what a reading that guards it says instead: a
    # leakage's (its jump can be the device breaking down), any other guard's ({drive}: what it guards, {limit}: its
    # limit, said where known)
    (re.compile(r"; use a step ≤ .*$"),
     "; it guards {drive}: check the device before going further, never with a finer sweep through it (a jump in "
     "leakage can be breakdown)",
     "; it guards {drive}{paren}: never a finer or further sweep toward its limit"),
    (re.compile(r": possibly clipped \(check range or sensitivity\)$"),
     ": at a limit (a compliance or a range), so larger still there: check the device before going further (it "
     "guards {drive})",
     ": at a limit (a range), so larger still there: go no further while it reads out of range (it guards "
     "{drive}{comma})"),
    (re.compile(r"; the feature may extend beyond (.*)$"),
     " (\\1): go no further without checking the device (it guards {drive})",
     " (\\1): go no further toward its limit without watching it (it guards {drive}{comma})"),
    (re.compile(r"; widen the range to see its full shape$"), "", ""),
    (re.compile(r"; widen \S+ (past|below) [^;]*$"), "", ""),   # (_off_edge's: never further toward a guard's limit)
    (re.compile(r": widen the range to measure its width( and Q)?$"), "", ""),
    (re.compile(r"; measure ≥ 5 τ to pin down the final value$"), "", ""),
)


def _guarded(flag: str, g: Dict[str, Any], axis: str) -> str:
    """A guard reading's flag without advice that takes the sweep further, worded by what the guard is (guard_of): a
    gate's breakdown was "under-resolved ...: use a step ≤ 62.5 mV between 11.31 V and 12.81 V" (docs: the reading
    that guards a sweep is never told to go further), and a thermometer's edge was "go no further without checking the
    device". axis: what a leakage guards where its drive isn't on record (a gate's leakage guards the gate it sweeps);
    any other guard's is said as the run's drives, never the swept axis (a thermometer "guards magnet.B")."""
    drive = g.get("drive") or (axis if g.get("leak") else "the run's drives")
    within = g.get("within") or ""
    for pattern, leak, other in GUARDED:
        if pattern.search(flag):
            told = (leak if g.get("leak") else other).format(
                drive=drive, paren=" (%s)" % within if within else "", comma=", " + within if within else "")
            return pattern.sub(lambda m: m.expand(told), flag)   # (\1: what the pattern kept)
    return flag


def _guard_next(primary: Dict[str, Any], g: Dict[str, Any], peak: Optional[float]) -> str:
    """The next step where a guard reading that is no leakage leads (a thermometer under a laser's guard): watch it
    against its limit, never a finer or further sweep toward it; no "check the device" nor breakdown, which are a
    leakage's (Tomás's laser warm-up: "tc.T_sample, which guards time, changes beyond a leakage")."""
    within = " (%s)" % g["within"] if g.get("within") else ""
    drive = g.get("drive") or "the run's drives"
    most = " (at most %s here)" % si(peak, g.get("unit") or "") if _number(peak) else ""
    if primary.get("x") in (None, "time"):
        over = g.get("limit") is not None and _number(peak) and abs(peak) > g["limit"]
        return "%s is the %s that guards %s%s: %s%s; watch it while %s is on." % (
            primary["y"], g["noun"], drive, within, "it went past its limit" if over else "it stayed within it",
            most, drive)
    return "%s is the %s that guards %s%s, and it changes with %s%s: watch it against its limit before sweeping %s " \
           "further, never a finer or further sweep toward it." % (primary["y"], g["noun"], drive, within,
                                                                  primary["x"], most, primary["x"])


def _next_step(primary: Optional[Dict[str, Any]], issues: List[str], trends: Sequence[str] = (),
               protocol: Optional[str] = None, meta: Optional[Dict[str, Any]] = None, imported: bool = False,
               said: Optional[Dict[str, Any]] = None) -> str:
    """What to try next. Never "rerun" after a guard tripped (a leakage that jumped may be the gate breaking down) or
    after a person said no or Stop, never "extend the range" for the reading that guards the sweep, no advice from
    the shape of a curve a stopped run left half measured, and no sweep advice for data imported from elsewhere (a
    2009 log's "wait 5 τ before each point"). said: what analyze_run decided of the run (guards: guard_of for each
    guard reading, peaks: their largest |value|, trip: trip_of, cut: cut_short)."""
    meta = meta or {}
    said = said or {}
    if primary is None:
        if any(i.startswith("no data") for i in issues):
            return "Find out why no point was recorded (the run's reason and the event log), then run it again."
        return "Record at least one measured quantity to analyse."
    if imported:
        return "These data were imported, not measured here: fit them (fit_run) or set them beside this lab's runs " \
               "(plot_runs)."
    reason = str(meta.get("reason") or "") if meta.get("status") == "aborted" else ""
    trip = said.get("trip") or trip_of(meta)
    if trip:
        return _trip_next(trip)
    if "declined" in reason:   # (the reason itself is in the assessment: a step of any kind, a process's start too)
        return "A person declined a step the run asked for: look at the points it took before asking for more."
    from .agent.approval import requested_stop   # a person's Stop, or Kelvin's AI's at their request (stop_run)
    if requested_stop(reason):
        return "Stopped on request after %s points: look at what they show before deciding on another run." \
            % meta.get("points", "its")
    over = next((i for i in issues if "(overload): raise " in i), None) or \
        next((i for i in issues if re.search(r" sensitivity \([^)]* of full scale\): set ", i)), None)
    if over:   # its points are clipped, or far under the range: the sensitivity first, as its issue says (Dr. Larsen's
        # 2.9 µV on 1 V was told to "widen tc.T_sample" beside it)
        return _cap(over.split("): ", 1)[1]) + "."
    cut = said.get("cut")
    if cut is not None and cut.get("truncated"):   # what its half-measured curve looks like says nothing yet
        return "The run ended early (%s) after %s points: fix the cause, then measure the rest of the range; what " \
               "these show is preliminary." % (cut["reason"] or "no reason recorded", cut.get("points", "its"))
    if primary.get("unsettled") and primary.get("x") not in (None, "time"):   # its settling, never its scale "resolved"
        return "Let %s settle before the first point (stabilize: on it), then measure again: what it shows here is " \
               "its settling in time, not a dependence on %s." % (primary.get("name") or primary["y"], primary["x"])
    guards = said.get("guards") or {}
    g = guards.get(primary["y"]) or (guard_of(primary["y"], meta.get("guarding"))
                                     if primary["y"] in (meta.get("guards") or []) else None)
    if g is not None and not g["leak"] and primary["kind"] not in ("flat", "none", "tracking", "no fit"):
        return _guard_next(primary, g, (said.get("peaks") or {}).get(primary["y"]))
    if g is not None and primary["kind"] not in ("linear", "flat", "steady", "none", "tracking", "no fit"):
        # a leakage that leads shows more than an ohmic leakage: never a finer or a further sweep through it
        what = "steps %s at %s = %s" % ("up" if primary["params"]["change"][0] > 0 else "down", primary["x"],
                                        _fmt_pm(*primary["params"]["center"])) \
            if primary["kind"] == "step" and "center" in (primary.get("params") or {}) else "changes beyond a leakage"
        clipped = " and sits at a limit" if any("at a limit" in f for f in primary["flags"]) else ""
        return "Check the device before going further: %s, which guards %s, %s%s, and a jump in leakage can be " \
               "breakdown; never sweep through it finer or further." % (primary["y"], g["drive"] or primary["x"],
                                                                        what, clipped)
    # a guard at its limit (_guarded), whatever leads: a straight leakage up to its compliance was told "work within
    # it, and go further only as far as the measurement needs", and a lock-in's line beside it "extend the range"; told
    # by what the guard is (guard_of), never by its issue's words: a thermometer pinned at 20 K whose drive wasn't on
    # record was "a jump in leakage can be breakdown"
    at_limit = next((m for m in (re.match(r"(\S+)(?: \([^)]*\))?: .*: at a limit \(.*\(it guards ([^,)]+)", i)
                                 for i in issues) if m), None)
    if at_limit:
        key, axis = at_limit.groups()
        lg = guards.get(key) or guard_of(key, meta.get("guarding"))
        if lg["leak"]:
            return "Check the device before going further: %s, which guards %s, sits at a limit (a compliance or a " \
                   "range), and a jump in leakage can be breakdown; never sweep further." % (key, lg["drive"] or axis)
        return "%s, the %s that guards %s%s, sits at a limit (a range), so it may be larger still there: go no " \
               "further while it reads out of range, never a finer or further sweep toward its limit." % (
                   key, lg["noun"], lg["drive"] or "the run's drives", " (%s)" % lg["within"] if lg["within"] else "")
    ctx = said.get("context")
    recipe = ctx.recipe if ctx is not None else None
    if said.get("spacing"):   # a ramp's points where its clock put them: no shape advice before they are spread
        x = said["spacing"].get("axis") or "the swept quantity"
        return "Take the points again spread over %s (a step in %s, or a ramp at a steady rate), so the curve is " \
               "sampled where it changes before reading a shape from it." % (x, x)
    if primary["kind"] == "ambiguous" or primary.get("ambiguous"):   # no shape's advice: what would tell them apart
        return "Two shapes tell %s about equally well (%s): take more points across the feature, or average longer, " \
               "to tell them apart, or fit the model its physics gives (fit_run)." % (
                   primary.get("name") or primary["y"], " and ".join(_noun(m) for m in primary.get("ambiguous") or []))
    # a line no shape tried tells (_unfollowed): what would help it, after what a run's rows say (re-centre, average
    # where the noise hides it), which only they can
    own = primary.get("unfollowed")
    if own and not primary.get("group") and not any("stopped after" in i for i in issues):
        return own
    # a model claims.vet withdrew: what would tell it; an ODMR line's two hidden lines (pair) say the same and where
    # they are, the Rabi on one of them, never between (Erik's cw_odmr_fine, W021: the merge of w65's two streams)
    if primary.get("misfit_next") and not primary.get("group") and not primary.get("pair"):
        return primary["misfit_next"]
    for flag in primary["flags"]:
        if " runs off the sweep's " in flag and "; widen " in flag:   # the setting to widen and which way
            return "%s to see the whole %s." % (_cap(flag.split("; ", 1)[1]), flag.split(" runs off ")[0][4:])
        if flag.startswith("less than ~1.5 periods"):
            return _cap(flag.split(": ", 1)[1]) + "."
        if flag.startswith("its noise grows"):   # a wider sweep adds more such points (Erik's echo: "extend pg.tau")
            g = primary.get("noise_grows") or {}
            return "Integrate longer where the noise is large (%s near %s, %.0f times the rest): those points tell " \
                   "little, and widening the range would add more of them." % (
                       primary["x"], si(g.get("at", 0.0), g.get("unit", "")), g.get("ratio", 3.0))
        if flag.startswith("an exponential doesn't follow its shape"):   # never "the exponential scale is resolved"
            return "An exponential doesn't follow its shape: fit the model its physics gives (fit_run) before " \
                   "reading a final value or a scale from it."
        if "a line and a parabola can't be told apart" in flag:
            return "Take more points across the range: %s." % flag.split(" (a parabola", 1)[0]
        if "under-resolved" in flag and "; use a step" in flag:
            return "Refine the sweep: " + flag.split("; ", 1)[-1] + "."
        if "under-resolved" in flag:
            return "Refine the map: use a finer step around the spot."
        if "wider than the" in flag and (protocol in ("cw", "pulsed_odmr") or (
                said.get("context") is not None and said["context"].recipe.name in ("cw_odmr", "pulsed_odmr"))):
            # an ODMR line wider than its window: power broadening widens it, so less microwave power narrows it too
            return "Widen the sweep: the %s is wider than it. Or lower the microwave power (mw.power), which " \
                   "broadens the line, and step finer near its centre." % primary["kind"]
        if "edge of the sweep" in flag or "extend beyond" in flag or "edge of the map" in flag or \
                "wider than the" in flag:
            return "Widen the sweep range to capture the whole feature."
        if "clipped" in flag:
            return "Change the range or sensitivity so the signal is not clipped, then repeat."
        if "did not reach it" in flag:
            return "Find out why the set point was not reached (ramp rate, the instrument's mode or limits) before " \
                   "measuring again."
        if flag.startswith("a possible "):
            return "Average longer (or sweep finer around it) to tell whether the possible %s is real." \
                % flag[len("a possible "):].split(" (")[0]
        if flag.startswith("no line stands out") and recipe is not None and recipe.resonance and \
                recipe.expect != "lines":   # a resonator's window without its line: where it is, before averaging
            return "No line stands out of the noise in this window: move or widen the window to find the " \
                   "resonance, or average longer for one weaker than the noise."
        if flag.startswith("no line stands out"):
            return "Average longer: no line stands out of the noise yet."
    if any("stopped after" in i for i in issues):
        return "Fix the cause of the stop, then rerun the remaining range."
    kind = primary["kind"]
    if primary.get("few"):   # three or four points: told as measured, too few for a shape (Hana's ±1 T, F266)
        return "Take more points across the range: only %d, too few to tell a line, a parabola or a peak apart." % \
            primary["few"]
    fell = primary.get("counts_fall")
    if fell and kind in ("linear", "steady", "flat", "structured", "monotonic"):   # no decay told yet, its long-x
        # points the noisiest: never
        # "extend pg.tau", which lowers its counts further (Erik's echo, F120)
        return "Integrate longer where its counts are few (%s near %s): %s, so the points there are the noisiest, " \
               "and a longer %s lowers them further." % (primary["x"], si(fell["at"], fell["unit"]), fell["said"],
                                                         primary["x"])
    if kind == "phase":   # a phase alone: its swing places the resonance, its slope is the cables' delay
        if primary.get("swing_at"):
            return "The phase swings at %s = %s, the resonance's place: its width and Q come from the magnitude, or " \
                   "a complex fit with the delay in it (fit_run)." % (primary["x"], _fmt_pm(*primary["swing_at"]))
        return "No resonance swings the phase in this window: move or widen the window to find one (the phase's " \
               "slope is the cables' delay)."
    if kind == "no fit":   # what would help, from why it is none
        model, cause = primary["fit"]["model"], primary.get("limited")
        if cause == "beyond":
            return "The decay outlasts the sweep: extend %s to several times its 1/e scale before fitting %s." % (
                primary["x"], model)
        if cause == "model":
            return "The %s model doesn't describe these data: analyze_run without a model chooses the shape they " \
                   "show." % model
        return "The %s model doesn't describe these data: analyze_run without a model chooses the shape they " \
               "show, or average more where the noise hides it." % model
    if kind in ("spot", "spots", "dark spot"):
        return "Center a finer map, or a line scan, on the spot to resolve its shape."
    if kind == "structured map":
        return "Look at the map (look_at) and cut through its structure with a line sweep."
    if kind == "tracking":
        return "Measure a quantity of the sample, not only the read-back of what was set."
    if primary.get("repeats", {}).get("along"):   # repeats inside an outer loop: what they show along it
        r = primary["repeats"]
        return "These are repeats at %s; %s %s: %s." % (
            r["at"], primary.get("name") or primary["y"], r["moved"], "sweep %s over more values to tell how" %
            r["along"] if r["changes"] else "sweep %s to look for a dependence" % r["held"])
    if primary.get("repeats"):   # one setting throughout: no dependence to tell yet
        return "These are %d repeats at %s: sweep it to look for a dependence." % (primary["repeats"]["n"],
                                                                                    primary["repeats"]["at"])
    if primary.get("group") and not primary.get("leg"):
        outer = _inner(primary).split(" = ")[0]
        trend = next((t for t in trends if primary["y"] in t or (primary.get("name") and primary["name"] in t)), None)
        if trend and "inside the sweep at" in trend:
            return "Re-centre the sweep on the %s at each %s value: it moves out of the window." % (kind, outer)
        lost = re.search(r"noise-limited at ([^:;]+): average more", trend or "")
        for clause in re.split(r"; (?=at [^;]+?, from )", trend or ""):
            within = re.match(r"at (.+?), from ", clause)
            hidden = re.search(r"noise-limited at ([^:;]+): average more", clause)
            if within and hidden:   # a nested sweep's rows named by every loop (Aisha's power x IFBW: "Average
                # longer at vna.ifbw = 10 kHz" without its power, W065)
                return "Average longer at %s = %s (%s), where the noise hides the %s, to follow it there." % (
                    outer, hidden.group(1), within.group(1), kind)
        if lost:   # rows whose noise hides the line (a power sweep's low powers): never "widen it"
            return "Average longer at %s = %s, where the noise hides the %s, to follow it there." % (
                outer, lost.group(1), kind)
        lost = re.search(r"at ([^;]+?) the decay is longer than the sweep: extend (\S+)", trend or "")
        if lost:
            return "Extend %s at %s = %s: the decay there is longer than the sweep." % (lost.group(2), outer,
                                                                                      lost.group(1))
        lost = re.search(r"at ([^;]+?) the (\S+) model doesn't fit", trend or "")
        if lost:
            return "The %s model doesn't describe the rows at %s = %s: analyze_run without a model chooses the " \
                   "shape they show." % (lost.group(2), outer, lost.group(1))
        if own:
            return own
        if trend and "short of the 4σ" in trend and "may change" in trend:   # a hint, not yet a change
            return "A change short of 4σ isn't established yet: average longer at each %s value (or take more of " \
                   "them) to tell whether it is real." % outer
        if trend and "does not change" in trend:
            return "Nothing changes with %s over this range: widen it, or try another parameter." % outer
        if trend:
            return "Add more %s values (and a finer step where it changes fastest) to map the dependence." % outer
        if kind in ("peak", "dip", "linear", "relaxation", "quadratic", "oscillation", "step"):
            return "Compare the curves at each %s value (plot_runs with group: outer): no one fit follows them all." \
                % outer
    dark_said = [str(d) for d in meta.get("dark") or []]   # what kept the sample from being driven, known as it started
    unlit = "; ".join(dark_said)
    if dark_said and all(OWN_OUTPUT in d for d in dark_said):   # a lock-in's own output may not be what excites it
        unlit += "; if something else drives the sample (a pump, a current source), average longer or check the wiring"
    if kind in ("flat", "steady") and g is not None and g["leak"] and not unlit:
        # no leakage is what a leakage test hopes for: never "raise the excitation", which on a gate means pushing it
        # toward breakdown (Alex's leak check); with its output off, what kept it dark is said instead
        lo_hi = (said.get("range") or {}).get(primary.get("x") or "")
        noise = next((r.get("value") for r in primary.get("results") or [] if r.get("name", "").startswith("noise")),
                     "")
        upto = " over %s = %s to %s" % (primary["x"], si(lo_hi[0], _unit_of_said(said, primary["x"])),
                                        si(lo_hi[1], _unit_of_said(said, primary["x"]))) if lo_hi else ""
        level = next((r for r in primary.get("results") or [] if r.get("name") == "mean"), None)
        floor = next((r.get("num") for r in primary.get("results") or [] if r.get("name", "").startswith("noise")
                      and _number(r.get("num"))), None)
        if level is not None and _number(level.get("num")) and floor and abs(level["num"]) > 3 * floor:
            # a level above the noise is a leakage, steady or not: never "no leakage" (Ravi's 2.97 pA, W066)
            drift = next((r for r in primary.get("results") or [] if r.get("name", "").startswith("drift")
                          and _number(r.get("num"))), None)
            drive = g["drive"] or primary.get("x") or ""
            held = (meta.get("setup") or {}).get(drive) if isinstance(meta.get("setup"), dict) else None
            unit_d = str(((meta.get("guarding") or {}).get(primary["y"]) or {}).get("drive_unit") or "") \
                if isinstance(meta.get("guarding"), dict) else ""
            return "Leakage %s%s, steady%s." % (
                _fmt_pm(level["num"], level.get("err"), level.get("unit") or ""),
                " at %s = %s" % (drive, si(held, unit_d)) if _number(held) and drive else "",
                " (drift %s)" % _per_s(drift["num"], drift.get("err"), drift.get("unit") or "") if drift else "")
        return "No leakage above the noise: %s, the leakage that guards %s, stays within %s%s, so the gate holds " \
               "there; measure within that range." % (primary["y"], g["drive"] or primary.get("x") or "the gate",
                                                     "its noise (%s rms)" % noise if noise else "its noise", upto)
    if kind in ("steady", "flat") and primary.get("no_line") and recipe is not None and recipe.no_line and not unlit:
        # what the run looks for is a line, and the noise hides it: more signal or averaging, never a wider range (an
        # ODMR dip at 4σ was "does not depend: widen its range", Erik)
        return recipe.no_line
    if kind == "steady" and primary.get("slight"):   # small, but its slope stands out: never "no dependence"
        if primary["x"] == "time":
            return "It drifts slightly (%.1fσ over the record): let it settle, or watch it longer, before the " \
                   "measurement." % primary["slight"]
        return "A slight dependence on %s (%.1fσ): average longer, or widen its range, to tell it." % (
            primary["x"], primary["slight"])
    if kind == "steady":
        if primary["x"] == "time":
            return "Stable: go ahead with the measurement."
        if unlit:
            return "No dependence on %s: %s." % (primary["x"], unlit)
        return "No dependence on %s within the noise: widen its range, or check that it reaches the sample." % primary["x"]
    if kind == "flat":
        if unlit:
            return "No signal: %s." % unlit
        return "No signal: raise the excitation or averaging, or check the wiring, before sweeping again."
    if kind in ("peak", "dip"):
        odmr = recipe.name if recipe is not None and recipe.name in ("cw_odmr", "pulsed_odmr") else \
            {"cw": "cw_odmr", "pulsed_odmr": "pulsed_odmr"}.get(protocol or "")
        if odmr:   # what comes after it: a CW line wants its π pulse, a pulsed one the rest; at a line, named, never
            # between two (a doublet's single Lorentzian sent the Rabi to the midpoint, Erik)
            lines, source = _lines_of(primary), ""
            fam = primary.get("family_lines")
            if fam and len(fam.get("lines") or []) > len(lines):   # its parts' lines: its one centre lies between them
                lines, source = sorted((c, e, None) for c, e in fam["lines"]), ", as %s shows it" % fam["from"]
            unit = next((r.get("unit") or "" for r in primary["results"] if r["name"].startswith("center")), "")
            if len(lines) >= 2:
                lower, upper = _fmt_pm(lines[0][0], lines[0][1], unit), _fmt_pm(lines[-1][0], lines[-1][1], unit)
                if odmr == "pulsed_odmr":
                    return "Use the lower line's centre (%s%s) as the microwave frequency for Ramsey, Hahn echo and " \
                           "T1, with this run's π pulse; the upper line is at %s (never between them)." % (
                               lower, source, upper)
                return "Set the microwave to the lower line's centre (%s%s) and run a Rabi there for its π pulse; the " \
                       "upper line is at %s (never between them)." % (lower, source, upper)
            wider = " For its contrast, widen the sweep past the line's wings (or lower mw.power): its background is " \
                    "extrapolated past every point here." if primary.get("no_contrast") else ""
            pair = primary.get("pair")
            if pair:   # one line with two hidden in it: its centre lies between them (Erik's cw_odmr_fine, W021)
                return "Two lines (%s and %s) fit these points better than one, its centre between them: lower " \
                       "mw.power and step finer to resolve them, then run the Rabi on one line, never between them.%s" \
                       % (_fmt_pm(pair[0], pair[1], unit or primary.get("pair_unit", "")),
                          _fmt_pm(pair[2], pair[3], unit or primary.get("pair_unit", "")), wider)
            leaves = primary.get("noise") if _number(primary.get("noise")) else None
            if leaves and _number(primary.get("scatter")) and primary["scatter"] > 0 and \
                    leaves > 1.5 * primary["scatter"]:   # one line that leaves structure may sit between two
                return "One line doesn't follow these points (its residuals %.1f times the noise): fit two lines " \
                       "(fit_run double_lorentzian) before choosing where to drive; never a Rabi between them." % (
                           leaves / primary["scatter"])
            centers = " or ".join(r["value"] for r in primary["results"] if r["name"].startswith("center"))
            if odmr == "pulsed_odmr":
                return "Use a line's center (%s) as the microwave frequency for Ramsey, Hahn echo and T1, with this " \
                       "run's π pulse.%s" % (centers, wider)
            return "Set the microwave to a line's center (%s) and run a Rabi there for its π pulse.%s" % (centers, wider)
        if primary.get("lines") == 2:
            return "The two %ss are resolved; next, track how they move with a second parameter (field, " \
                   "temperature)." % kind
        return "The %s is well resolved; next, track how it moves with a second parameter (field, temperature)." % kind
    if kind == "linear":
        if g is not None:   # a leakage (any other guard said its own above)
            return "%s, the reading that guards %s, is linear over this range (an ohmic leakage): work within it, " \
                   "and go further only as far as the measurement needs." % (primary["y"], g["drive"] or primary["x"])
        if (recipe.expect if recipe is not None else EXPECT.get(protocol or "", ("",))[0]) == "decay":
            return "The decay isn't resolved yet (a straight line fits as well): average longer, or extend %s until " \
                   "%s levels off." % (primary["x"], primary["y"])
        return "The response is linear; extend the range to look for where it stops being linear."
    if kind == "step":
        return "The step is resolved; next, see how its midpoint moves with a second parameter (field, current, " \
               "temperature)."
    if kind == "quadratic":
        rough = any(f.startswith("a parabola doesn't follow its shape") for f in primary["flags"])
        if primary.get("turns_beyond"):   # a curving rise or fall: its curvature says little (a peak's flank)
            where = "%s %s" % (primary["x"], primary["turns_beyond"])
            drive = (said.get("drive") or {}).get(primary["x"])
            lo_hi = (said.get("range") or {}).get(drive or "")
            side = primary["turns_beyond"].split(" ", 1)[0]
            if lo_hi and side in ("past", "below"):   # a reading told as x is widened by the setting that swept it,
                # never by itself ("widen tc.T_sample past 19.46 K", a thermometer)
                where = "%s %s %s (%s reached %s)" % (drive, side, si(lo_hi[1] if side == "past" else lo_hi[0],
                                                                     _unit_of_said(said, drive)),
                                                    primary["x"], primary["turns_beyond"].split(" ", 1)[1])
            return "It curves without turning inside the sweep: widen %s to see where it turns or levels off%s." % (
                where, ", or fit the model its physics gives (fit_run): no parabola follows its shape" if rough
                else "")
        if rough:
            return "A parabola doesn't follow its shape closely: fit the model its physics gives (fit_run) before " \
                   "reading a curvature from it."
        return "The response is quadratic in %s; next, see how its curvature changes with a second parameter." \
            % primary["x"]
    if kind == "relaxation":
        if protocol in ("t1", "hahn_echo") and any("(T" in r["name"] for r in primary["results"]):
            return "τ is the %s; average longer to narrow its error, or see how it changes with a second parameter." \
                % ("T1" if protocol == "t1" else "echo's T2")
        if protocol in ("t1", "hahn_echo"):   # a window's counts: they fall with the period too
            return "Measure the contrast too (signal / reference): a window's counts fall as the period lengthens, " \
                   "so only their ratio gives the %s." % ("T1" if protocol == "t1" else "T2")
        if any(r["name"].startswith("time constant") for r in primary["results"]):
            return "Use the fitted τ to set the wait time (about 5 τ) before each point of the next sweep."
        return "The exponential scale is resolved; next, see how it changes with a second parameter."
    if kind == "oscillation":
        if any(f.startswith("a second frequency stands out") for f in primary["flags"]):
            # one cosine through two lines' Rabi is no π pulse to use (Erik's 45 ± 3 ns, at R² 0.35: W016)
            return "One cosine doesn't tell it: a second frequency stands out (a second, detuned transition). Drive " \
                   "at one line's centre (a CW ODMR's), or fit two cosines (fit_run), before taking a π pulse from it."
        if protocol == "rabi":
            return ("Use the π time as the π pulse (and the π/2 time for π/2), then run pulsed ODMR or Ramsey with "
                    "it.")
        if protocol == "ramsey":
            return ("Its frequency is the detuning from resonance and its decay gives T2* (fit_run damped_cosine with "
                    "n: 2 for a Gaussian decay).")
        return "The oscillation is resolved; next, see how its frequency changes with a second parameter."
    if kind == "fit" and primary.get("fit"):   # a model of fit_run's told it best (a saturation curve's)
        model = primary["fit"]["model"]
        return "The %s model tells it (its parameters above): keep it as the run's result (analyze_run with model: %s " \
               "and accept: true), or see how its parameters change with a second parameter." % (model, model)
    return "Look at the plot for structure the simple fits miss, then decide on a finer sweep."
