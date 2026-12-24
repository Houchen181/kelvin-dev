"""Data II (0.3.63): time, imports and computations that are right by construction.

Class tests first (a time plan's clock, dates on import, folder imports, compute's where, units through expressions
into fits, fits of given values, exports), each over the ways in; then journeys from round 4 (Lucas, Ngozi, Haines,
Aisha, Tomás) and a regression test per finding, its docstring naming the persona."""
import math
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("h5py")

from labharness import ScriptedApprover, datatools, expr, imports, rundata, units  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402


@pytest.fixture
def rt(tmp_path):
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")


def ran(rt, plan):
    out = rt.run(plan)
    m = re.search(r"run (\S+) (done|aborted)", out)
    assert m, out
    return m.group(1), out


def rows_of(rt, run):
    return rundata.load(rt._run_dir(run)).rows


def imported(rt, path, **kw):
    out = rt.import_data(str(path), **kw)
    assert out.startswith("imported "), out
    return re.search(r" as run (\S+): ", out).group(1), out


# ------------------------------------------------------------------ class: a time plan keeps to its clock (F004, F024)

@pytest.mark.parametrize("every,integration", [(0.02, 0.02), (0.02, 0.05), (0.1, 0.01), (0.5, 0.3), (0.05, 0.12)])
def test_a_time_plans_points_come_every_period_and_its_column_is_when_each_was_read(rt, every, integration):
    """The owner's decision: `every` is the period between points, never a rest after each reading, and the time
    column records the real elapsed time (Lucas: a 60 s trace every 0.02 s with 0.02 s readings took 120 s while its
    column said 60 s)."""
    length = 40 * every
    run, out = ran(rt, "plan: tt\nsetup: {counter.integration: %g}\ntime: {every: %g, for: %g}\nmeasure: [counter.rate]"
                   % (integration, every, length))
    rows = rows_of(rt, run)
    t = np.array([r["t"] for r in rows])
    time_ = np.array([r["time"] for r in rows])
    assert time_[0] == 0.0
    assert np.allclose(time_, t - t[0], atol=1e-6), "time is when each point was read, as t is"
    period = max(every, integration)
    assert np.median(np.diff(t)) == pytest.approx(period, rel=0.05)
    meta = rundata.load(rt._run_dir(run), with_rows=False).meta
    kept = meta["time_plan"]
    assert kept["every_s"] == every and kept["period_s"] == pytest.approx(period, rel=0.05)
    late = integration > every * 1.05
    assert (kept["late"] > 0) == late, kept
    said = [w for w in meta.get("warnings") or [] if "could not keep its period" in w]
    assert bool(said) == late, meta.get("warnings")
    if not late:   # it lasts what the plan said, never every + a reading's time a point
        assert meta["duration_s"] == pytest.approx(length, rel=0.05, abs=2 * every)


def test_a_time_series_inside_a_sweep_starts_its_clock_again_at_each_value(rt):
    """A loop outside a time series: each series' time runs from its own first reading."""
    run, _ = ran(rt, "plan: tt2\nsweep:\n  smu.V: {values: [0, 0.1]}\nsetup: {smu.output: on}\n"
                     "time: {every: 0.5, points: 4}\nmeasure: [smu.I]\nafter: {smu.V: 0}")
    rows = rows_of(rt, run)
    for v in (0.0, 0.1):
        mine = [r for r in rows if r["smu.V"] == pytest.approx(v)]
        assert [round(r["time"], 6) for r in mine] == pytest.approx([0.0, 0.5, 1.0, 1.5], abs=1e-6)


def test_f004_f005_f024_lucas_time_trace_at_2_psat_keeps_its_clock_and_its_tau_is_the_real_one(rt):
    """Lucas (F004, F005, F024): at 2 Psat a 60 s trace with 0.02 s bins ran 120 s, its time column said 60 s, and the
    automatic τ came out 7.5 s against fit_run's 15.0 s on the real time t. Now the trace lasts its 60 s and the
    automatic τ is the one fitted against t."""
    for k, v in (("emission", "on"), ("shutter", "open"), ("power", 4.03)):
        assert "approved" in rt.set("laser", k, v)
    run, out = ran(rt, "plan: timetrace_2Psat\nsetup: {counter.integration: 0.1}\ntime: {every: 0.1, for: 60}\n"
                       "measure: [counter.rate, laser.P_detected, tc.T_sample]\n")
    assert "601 points, 60 s" in out, out
    auto = float(re.search(r"τ = ([\d.]+) ±", out).group(1))
    _, fitted = datatools.fit_run(rt, run, "exponential", x="t", y="tc.T_sample", keep=False)
    real = float(re.search(r"tau = ([\d.]+) ±", fitted).group(1))
    assert auto == pytest.approx(real, rel=0.02) and real == pytest.approx(15.0, rel=0.05)


def test_a_time_plans_card_counts_each_point_as_the_longer_of_its_period_and_its_readings(rt):
    """The estimate follows the clock: readings inside the period are no extra time; longer ones set the pace."""
    from labharness.forecast import Forecast
    for every, integration in ((0.1, 0.02), (0.02, 0.1)):
        text = "plan: e\nsetup: {counter.integration: %g}\ntime: {every: %g, points: 41}\nmeasure: [counter.rate]" % (
            integration, every)
        estimate = Forecast(rt.engine).plan(rt._plan(text)).seconds
        run, _ = ran(rt, text)
        took = rundata.load(rt._run_dir(run), with_rows=False).meta["duration_s"]
        assert took == pytest.approx(40 * max(every, integration), rel=0.1)
        assert estimate == pytest.approx(took, rel=0.25), (every, integration, estimate, took)
