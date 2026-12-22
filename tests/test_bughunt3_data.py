"""Run data, analysis, fits and reports: the third bug hunt's findings (2026-12-21), each checked against an answer
worked out apart from the code under test (the same points counted from their first x, an analytic covariance, the
true elapsed time)."""
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

from labharness import analysis, fitting, imports  # noqa: E402


def slope_error(x, y):
    """A straight line's slope error by hand, x counted from its mean."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    sxx = ((x - x.mean()) ** 2).sum()
    b = ((x - x.mean()) * (y - y.mean())).sum() / sxx
    r = y - y.mean() - b * (x - x.mean())
    return math.sqrt((r @ r) / (x.size - 2) / sxx)


# ------------------------------------------------------------------ fits: x far from 0 for its span

@pytest.mark.parametrize("offset,span", [(5e9, 1e3), (1.7e9, 600.0), (1.7e9, 150.0)])
def test_a_lines_errors_do_not_depend_on_where_x_starts(offset, span):
    """A 1 kHz scan at 5 GHz in Hz, minutes of Unix time: the covariance as pinv(JᵀJ) dropped the direction the data
    fix least, so the slope read "± 0.000000000" (6e-15 for 2e-7), and nothing said the fit was no result."""
    rng = np.random.default_rng(7)
    x = offset + np.linspace(0, span, 200)
    y = 2.0 + 1e-4 * (x - offset) + rng.normal(0, 1e-3, x.size)
    r = fitting.fit(fitting.MODELS["linear"](), x, y)
    assert r["failed"] is None, r["failed"]
    assert r["params"][1]["error"] == pytest.approx(slope_error(x, y), rel=0.05)


def test_a_fit_too_close_to_tell_never_reports_a_small_error():
    """A minute of Unix time is past what a numerical Jacobian resolves: failed, as it was, with an error no smaller
    than the truth (it was ± 2e-14 for 4e-6 where it wasn't failed)."""
    rng = np.random.default_rng(7)
    x = 1.7e9 + np.linspace(0, 60.0, 200)
    y = 2.0 + 1e-4 * (x - 1.7e9) + rng.normal(0, 1e-3, x.size)
    r = fitting.fit(fitting.MODELS["linear"](), x, y)
    err = r["params"][1]["error"]
    assert r["failed"] or err == pytest.approx(slope_error(x, y), rel=0.1)
    assert err is None or err > 0.5 * slope_error(x, y)


def test_lorentzian_errors_at_an_optical_frequency_in_hz():
    """x0 at 384 THz in Hz: its finite-difference step, 1.5e-8 of 3.84e14, was 5.8 MHz, as wide as the 6 MHz line,
    so the errors came out up to twice the covariance's worked out by hand."""
    rng = np.random.default_rng(2)
    x0, w = 3.84e14, 6e6
    u = np.linspace(-30e6, 30e6, 201)
    y = 1 - 0.5 / (1 + (u / (w / 2)) ** 2) + rng.normal(0, 0.01, u.size)
    r = fitting.fit(fitting.MODELS["lorentzian"](), x0 + u, y, x_unit="Hz")
    p = {q["name"]: q["value"] for q in r["params"]}
    c, width, a = p["x0"] - x0, p["fwhm"], p["A"]
    d = (u - c) / (width / 2)
    lor = 1 / (1 + d * d)
    jac = np.column_stack([np.ones_like(u), lor, a * lor * lor * 2 * d / (width / 2), a * lor * lor * 2 * d * d / width])
    res = y - (p["y0"] + a * lor)
    want = np.sqrt(np.diag(np.linalg.inv(jac.T @ jac) * (res @ res) / (u.size - 4)))
    assert r["failed"] is None
    assert [q["error"] for q in r["params"]] == pytest.approx(list(want), rel=0.02)


# ------------------------------------------------------------------ fits: an IRF fit of a trace without signal

@pytest.mark.parametrize("model", ["exp_irf", "biexp_irf"])
def test_an_irf_fit_of_dark_counts_is_no_result_not_a_crash(model):
    """Dark counts only (the laser blocked): tau went to its bound 0, _with_irf floored it at 1e-300, squared it to 0
    and divided: a bare ZeroDivisionError out of fit (8 seeds in 20 for exp_irf, 18 for biexp_irf), which fit_run
    didn't catch and the Analysis pane showed as "division by zero"."""
    t = np.linspace(-200e-12, 1800e-12, 400)
    for seed in range(20):
        y = np.random.default_rng(seed).poisson(20, t.size).astype(float)
        r = fitting.fit(fitting.MODELS[model](), t, y, x_unit="s", y_unit="counts")
        assert r["failed"] or r["p_flat"] > fitting.SIGNIFICANT, (seed, r["failed"], r.get("p_flat"))


def test_a_models_arithmetic_error_is_a_fit_error(monkeypatch):
    """What a model's own Python arithmetic raises past float's range is a FitError, which fit_run and the Analysis
    pane say in words, never a bare exception."""
    model = fitting.MODELS["exponential"]()
    monkeypatch.setattr(model, "f", lambda x, p: 1.0 / (float(p["tau"]) * 0.0))
    with pytest.raises(fitting.FitError, match="can't be worked out"):
        fitting.fit(model, np.arange(10.0), np.ones(10))
