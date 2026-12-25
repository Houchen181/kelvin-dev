"""0.3.64, fields 2: a set point's step response, 2-D maps as maps, and theory beside data. A scenario test per round-6
item (Tom: F145/F148; Sofia: F023/F143; Elena: F079/F080), each replaying the persona's call, then the truth corpus:
synthetic step legs of known tau, overshoot and settling, maps of known peak, theory on another grid of known chi²."""
import json
import math
import re
from pathlib import Path

import pytest

from labharness import maps, stepresponse, theory


# ------------------------------------------------------------------ helpers

def lab(tmp_path, answers=80):
    pytest.importorskip("numpy")
    pytest.importorskip("h5py")
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    return LabRuntime(build_virtual_lab(seed=7), ScriptedApprover([True] * answers), tmp_path / "data")


def ran(rt, plan):
    out = rt.run(plan)
    m = re.search(r"run (\d{8}-\d{6}-[\w.-]+) (done|stopped)", out)
    assert m, out
    return m.group(1), out


def pdf_text(path):
    from test_r5_reports import pdf_text as text
    return text(path)


SOFIA = """plan: gate_field_map
setup: { lockin.amplitude: 0.01, lockin.tc: 0.1, smu.output: on, magnet.rate: 0.4 }
sweep:
  magnet.B: { from: -1, to: 1, step: 0.2 }
  smu.V: { from: -2, to: 2, step: 0.1 }
settle: 0.5
measure: [lockin.X, lockin.Y, smu.I, magnet.B_actual, tc.T_sample]
after: { smu.V: 0, magnet.B: 0, lockin.amplitude: 0, smu.output: off }
"""

TOM = """plan: tc_steps_medium_10_15K
setup: { tc.heater_range: medium }
sweep:
  tc.setpoint:
    ramp: [{to: 10, hold: 90}, {to: 15, hold: 90}]
    every: 1
measure: [tc.T_sample]
"""


@pytest.fixture(scope="module")
def sofia(tmp_path_factory):
    """Sofia's map (r08) and her fit of the 0.6 T row (r14), with the scan report written again after it."""
    from labharness import datatools
    rt = lab(tmp_path_factory.mktemp("sofia"))
    rid, out = ran(rt, SOFIA)
    datatools.fit_run(rt, rid, "lorentzian", x="smu.V", y="lockin.X", where="magnet.B == 0.6", name="cut_0p6T")
    rt.write_scan_report(rid)
    return rt, rid, out


# ------------------------------------------------------------------ Sofia: F023, F143

def test_f023_map_report_leads_with_heat_map_and_cuts_incl_zero_and_fitted_row(sofia):
    """Sofia (F023): the scan report of her gate x field map had no map, only 8 of 11 rows as lines, dropping B = 0 T
    and the 0.6 T row she fitted. It leads with the heat map (smu.V across, magnet.B up, lockin.X as colour) and cuts
    at 0 T and 0.6 T."""
    rt, rid, _ = sofia
    part = rt._collector().run(rid, [])
    heat, cuts = part.charts[0], part.charts[1]
    assert isinstance(heat, maps.MapChart)
    assert (heat.x_key, heat.x_unit, heat.y_axis, heat.y_axis_unit, heat.title, heat.y_unit) == \
        ("smu.V", "V", "magnet.B", "T", "lockin.X", "V")
    assert len(heat.ys) == 11 and len(heat.xs) == 41
    names = " | ".join(s.name for s in cuts.series)
    assert "magnet.B = 0 T (zero" in names and "0.6 T (fitted: cut_0p6T)" in names
    lockin = [c for c in part.charts if c.reading == "lockin.X" and not c.title.startswith("Kept fit")]
    assert not any("not drawn" in c.caption for c in lockin)
    text = pdf_text(rt._run_dir(rid) / "report.pdf")
    assert "magnet.B (T)" in text   # the map's y axis, drawn


def test_f023_map_headline_is_the_peak_not_a_median(sofia):
    """Sofia: 'The headline should be the physics (peak position, peak R, MR), not a median'. key result was
    'background (median) 3.13 µV'."""
    rt, rid, out = sofia
    key = re.search(r"key result: (.*)", out).group(1)
    assert "median" not in key and key.startswith("peak")
    from labharness import rundata
    a = rundata.load(rt._run_dir(rid)).analysis
    lx = next(s for s in a["series"] if s.get("y") == "lockin.X")
    names = [r["name"] for r in lx["results"]]
    assert names[:3] == ["peak", "peak at smu.V", "peak at magnet.B"]
    at = next(r for r in lx["results"] if r["name"] == "peak at smu.V")
    assert abs(at["num"] - 1.5) <= 0.05
    assert any(n.startswith("change from zero field at magnet.B") for n in names)


def test_f143_export_run_writes_a_gridded_file_with_settings_after_setup(sofia):
    """Sofia (F143): export_run format netcdf answered 'format must be csv, xlsx, npz or touchstone'. It writes the map
    on its grid (NetCDF by xarray or scipy, else CSV + JSON), with the settings after setup (smu.output on)."""
    from labharness import datatools
    rt, rid, _ = sofia
    said = datatools.export_run(rt, rid, "netcdf")
    assert "not exported" not in said and "format must be" not in said
    folder = rt._run_dir(rid)
    nc = folder / "map.nc"
    if nc.exists():
        try:
            import xarray as xr
            ds = xr.open_dataset(nc)
            assert ds["lockin.X"].shape == (11, 41)
            assert json.loads(ds.attrs["settings_after_setup"])["smu.output"] in ("on", True)
        except ImportError:
            from scipy.io import netcdf_file
            with netcdf_file(str(nc), "r", mmap=False) as f:
                assert f.variables["lockin.X"].shape == (11, 41)
                assert list(f.variables["magnet.B"][:]) == pytest.approx([-1 + 0.2 * i for i in range(11)], abs=1e-9)
                attrs = f.settings_after_setup
                attrs = attrs.decode() if isinstance(attrs, bytes) else attrs
                assert json.loads(attrs)["smu.output"] in ("on", True)
    datatools.export_run(rt, rid, "grid")
    meta = json.loads((folder / "map.json").read_text(encoding="utf-8"))
    assert meta["dims"] == ["magnet.B", "smu.V"]
    assert len(meta["coords"]["smu.V"]["values"]) == 41 and meta["coords"]["magnet.B"]["unit"] == "T"
    assert meta["settings_after_setup"]["lockin.amplitude"] == 0.01
    rows = (folder / "map_lockin.X.csv").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 12 and len(rows[0].split(",")) == 42


def test_export_of_a_1d_run_is_refused_in_words(tmp_path):
    from labharness import datatools
    rt = lab(tmp_path)
    rid, _ = ran(rt, "plan: line\nsetup: { smu.output: on }\nsweep:\n  smu.V: { from: 0, to: 1, step: 0.25 }\n"
                     "measure: [smu.I]\n")
    with pytest.raises(datatools.ToolError, match="swept two axes"):
        datatools.export_run(rt, rid, "netcdf")


# ------------------------------------------------------------------ Tom: F148, F145

@pytest.fixture(scope="module")
def tom(tmp_path_factory):
    rt = lab(tmp_path_factory.mktemp("tom"))
    rid, out = ran(rt, TOM)
    return rt, rid, out


def test_f148_step_response_lands_in_the_runs_assessment_and_report(tom):
    """Tom (F148): no step-response or settling analysis; settle time, rms and per-leg tau needed run_python, and the
    run's assessment said 'Nothing was measured: the plan has no measure' of a plan that measured tc.T_sample."""
    rt, rid, out = tom
    assert "Step response of tc.T_sample" in out and "no measure" not in out.lower().split("rows:")[0]
    from labharness import rundata
    a = rundata.load(rt._run_dir(rid)).analysis
    assert not any("no measure" in i for i in a["issues"])
    s = a["series"][0]
    assert s["kind"] == "step response" and len(s["legs"]) == 2
    for g in s["legs"]:
        assert g["tau"] == pytest.approx(15.0, rel=0.1)   # the simulated controller's 15 s, as Tom fitted it
        assert g["settle"] is not None and g["band"] > 0 and g["rms"] is not None
    assert "settles into ±" in out
    text = pdf_text(rt._run_dir(rid) / "report.pdf")
    assert "Step response" in text and "tau" in text


def test_f145_card_estimates_can_take_the_measured_tau(tom):
    """Tom (F145): card estimates left out the approach to the set point although Kelvin had measured tau = 15 s.
    measured_tau gives the cards stream the measured one."""
    rt, _, _ = tom
    tau = stepresponse.measured_tau(Path(rt.data_dir) / "runs", "tc.setpoint")
    assert tau == pytest.approx(15.0, rel=0.1)
    assert stepresponse.measured_tau(rt.runs, "tc.setpoint", near=15) == pytest.approx(15.0, rel=0.1)
    assert stepresponse.measured_tau(Path(rt.data_dir) / "runs", "magnet.B") is None


def test_step_response_tool_answers_with_band(tom):
    rt, rid, _ = tom
    legs, key, unit = stepresponse.of_run(rt._run_dir(rid), band=0.05)
    assert key == "tc.T_sample" and unit == "K" and all(g["band"] == 0.05 for g in legs)
    assert "settles into ±50 mK" in stepresponse.sentence(legs, key, unit)


# ------------------------------------------------------------------ Elena: F079, F080

def test_f079_f080_theory_kept_as_theory_and_compared_on_the_datas_grid(tmp_path):
    """Elena (F079, F080): her theory file became a run analysed like data ('no problems found ... signal / noise
    183200', listed as measured), and data minus theory with its chi² needed run_python. compare_theory keeps it as
    theory and gives the residuals and chi² on the data's grid in one call."""
    np = pytest.importorskip("numpy")
    rt = lab(tmp_path)
    data = tmp_path / "sweep.csv"
    v = np.arange(-3.0, 3.0001, 0.1)
    r = 900 + 8800 / np.sqrt(1 + ((v - 1.45) / 0.42) ** 2)
    off = 5.0 * np.cos(7 * v)   # what the data differ from the theory by: known exactly
    data.write_text("vg,R\n" + "\n".join("%.4f,%.6f" % (a, b + c) for a, b, c in zip(v, r, off)), encoding="utf-8")
    out = rt.import_data(str(data), name="gate_sweep_cnp")
    rid = re.search(r"as run (\S+):", out).group(1)
    th = tmp_path / "theory_cnp.dat"
    vt = np.arange(-6.0, 6.0001, 0.005)
    rt_ = 900 + 8800 / np.sqrt(1 + ((vt - 1.45) / 0.42) ** 2)
    th.write_text("# theory\n# Vg[V]\tR[Ohm]\n" + "\n".join("%.3f\t%.6f" % (a, b) for a, b in zip(vt, rt_)),
                  encoding="utf-8")
    _, text = theory.compare(rt, rid, str(th), x="vg", y="r", sigma="5")
    want = float(np.sum((r + off - np.interp(v, vt, rt_)) ** 2 / 25.0))
    got = float(re.search(r"chi² = (\S+)", text).group(1))
    assert got == pytest.approx(want, rel=1e-3)
    assert "61 points compared" in text and "kept as theory" in text
    tid = re.search(r"against theory (\S+)", text).group(1)
    from labharness import rundata
    rec = rundata.load(rt._run_dir(tid))
    assert rec.meta["kind"] == "theory" and rec.meta["computed"]["by"] == "theory"
    assert not (rec.analysis or {}).get("assessment")   # never analysed as data
    part = rt._collector().run(tid, [])
    assert "not measured" in part.badge


# ------------------------------------------------------------------ truth corpus: step legs

def _leg(tau, over, up, dt_frac=0.05, n_tau=12, noise=0.0, seed=0):
    """A step leg of known tau (63 % time), overshoot (a bump after 2 tau) and settling, sampled every tau/20."""
    import random
    rnd = random.Random(seed)
    y0, target = (4.0, 10.0) if up else (10.0, 4.0)
    step = target - y0
    dt = tau * dt_frac
    ts = [i * dt for i in range(int(n_tau / dt_frac) + 1)]

    def f(t):
        bump = math.sin(math.pi * (t - 2 * tau) / (4 * tau)) ** 2 if 2 * tau <= t <= 6 * tau else 0.0
        return y0 + step * (1 - math.exp(-t / tau)) + over * step * bump
    ys = [f(t) + rnd.gauss(0, noise) for t in ts]
    dense = [i * tau / 2000 for i in range(int(n_tau * 2000) + 1)]
    true_over = max(0.0, max((f(t) - target) * (1 if up else -1) for t in dense))
    return ts, ys, target, y0, step, f, dense, true_over


CASES = [(tau, over, up) for tau in (2.0, 15.0, 60.0) for over in (0.0, 0.1, 0.3) for up in (True, False)]


@pytest.mark.parametrize("tau,over,up", CASES)
def test_corpus_step_leg(tau, over, up):
    ts, ys, target, y0, step, f, dense, true_over = _leg(tau, over, up)
    band = 0.002 * abs(step)
    g = stepresponse.leg(ts, ys, target, y0, band)
    assert g["tau"] == pytest.approx(tau, rel=0.01)
    assert g["overshoot"] == pytest.approx(true_over, abs=1e-3 * abs(step))
    assert g["overshoot_pct"] == pytest.approx(100 * true_over / abs(step), abs=0.1)
    outside = [t for t in dense if abs(f(t) - target) > band]
    true_settle = outside[-1] if outside else 0.0
    assert true_settle - 1e-9 <= g["settle"] <= true_settle + tau * 0.05 + 1e-9
    assert g["band"] == band and g["rms"] < band and abs(g["drift"]) * (ts[-1] - g["settle"]) / 60 < 2 * band
    said = stepresponse.sentence([g], "tc.T_sample", "K")
    assert "settles into ±" in said and "tau" in said


@pytest.mark.parametrize("noise", [0.001, 0.005])
def test_corpus_step_leg_states_its_band_from_the_noise(noise):
    ts, ys, target, y0, step, *_ = _leg(10.0, 0.0, True, n_tau=40, noise=noise, seed=3)
    g = stepresponse.leg(ts, ys, target, y0)
    assert g["band"] >= 0.002 * abs(step) and g["band"] == pytest.approx(max(3 * noise, 0.012), rel=0.35)
    assert 0.7 * noise <= g["rms"] <= max(1.35 * noise, g["band"] / 3)   # the noise, and what is left of the approach
    assert g["tau"] == pytest.approx(10.0, rel=0.05)


def test_corpus_leg_that_never_settles_says_so():
    ts = [float(i) for i in range(50)]
    ys = [4 + 6 * (1 - math.exp(-t / 100)) for t in ts]
    g = stepresponse.leg(ts, ys, 10.0, 4.0, 0.01)
    assert g["settle"] is None and g["tau"] is None
    assert "not inside ±" in stepresponse.sentence([g], "tc.T_sample", "K")


# ------------------------------------------------------------------ truth corpus: maps

MAP_CASES = [  # inner axis, outer axis, peak centre
    ((-2.0, 2.0, 0.1), (-1.0, 1.0, 0.2), 1.5),
    ((-1.0, 3.5, 0.05), (-1.0, 1.0, 0.1), 1.5),
    ((0.0, 4.0, 0.2), (0.0, 2.5, 0.25), 2.2),
    ((-5.0, 5.0, 0.5), (0.5, 2.5, 0.5), -1.0),   # no zero field in the map
    ((-2.0, 2.0, 0.1), (-1.0, 1.0, 0.2), -0.7),
    ((0.0, 4.0, 0.2), (-2.0, 2.0, 0.5), 0.0),   # the peak on the inner axis's edge: 'largest', no peak
]


def _axis(a, b, s):
    return [round(a + i * s, 10) for i in range(int(round((b - a) / s)) + 1)]


@pytest.mark.parametrize("inner,outer,x0", MAP_CASES)
def test_corpus_map_peak_cuts_and_chart(inner, outer, x0):
    xs, ys = _axis(*inner), _axis(*outer)
    rows = [{"V": x, "B": y, "X": 1.0 + 9.0 / (1 + ((x - x0) / 0.8) ** 2) * (1 + 0.2 * y * y)} for y in ys for x in xs]
    res = maps.peak_results(ys, xs, [[r["X"] for r in rows if r["B"] == y] for y in ys], {"key": "V", "unit": "V"},
                            {"key": "B", "unit": "T"}, {"key": "X", "unit": "V"})
    word = "peak" if xs[0] < x0 < xs[-1] else "largest"
    assert res[0]["name"] == word
    at = next(r for r in res if r["name"] == "%s at V" % word)
    assert at["num"] == pytest.approx(min(xs, key=lambda x: abs(x - x0)), abs=1e-9)
    has_zero = any(abs(y) < 1e-12 for y in ys)
    assert any(r["name"].startswith("change from zero field") for r in res) == (has_zero and word == "peak")
    charts = maps.map_charts(rows, {"key": "V", "unit": "V"}, {"key": "B", "unit": "T"}, {"key": "X", "unit": "V"},
                             {})
    heat, cuts = charts
    assert heat.xs == xs and heat.ys == ys and heat.y_axis == "B" and heat.y_axis_unit == "T"
    cut_at = [s.name for s in cuts.series]
    assert any("(zero" in n for n in cut_at) == has_zero
    assert len(cuts.series) <= maps.MAX_CUTS


def test_corpus_map_draws_in_pdf_and_pptx(tmp_path):
    """A heat map goes through both writers: cells filled, its colour bar, no error."""
    from labharness.reports import pdf as P
    xs, ys = _axis(0, 1, 0.1), _axis(-1, 1, 0.5)
    rows = [{"V": x, "B": y, "X": x + y} for y in ys for x in xs]
    heat = maps.map_charts(rows, {"key": "V", "unit": "V"}, {"key": "B", "unit": "T"}, {"key": "X", "unit": "V"},
                           {})[0]
    c = P.Canvas()
    h = P.plot(c, heat, 40, 40, 400, 160)
    assert h > 160 and sum(b" re f" in op for op in c.ops) >= len(xs) * len(ys)
    from labharness.reports.pptx import Slide
    s = Slide()
    s.chart(heat, 40, 40, 500, 300)
    assert len(s.shapes) > len(xs) * len(ys)


# ------------------------------------------------------------------ truth corpus: theory

THEORY_CASES = [  # data grid, theory grid, sigma
    ((-1.0, 1.0, 0.1), (-2.0, 2.0, 0.013), 0.5),
    ((0.0, 5.0, 0.25), (0.0, 5.0, 0.7), 2.0),
    ((-3.0, 3.0, 0.2), (-1.0, 1.0, 0.01), 1.0),   # the data reach beyond the theory: left out, said
    ((10.0, 20.0, 1.0), (9.5, 20.5, 0.333), 0.1),
]


@pytest.mark.parametrize("dgrid,tgrid,sigma", THEORY_CASES)
def test_corpus_theory_chi2_on_another_grid(dgrid, tgrid, sigma):
    x, tx = _axis(*dgrid), _axis(*tgrid)
    line = lambda v: 3.0 * v - 2.0   # noqa: E731  linear: interpolation is exact
    d = [0.3 * math.sin(3 * v) for v in x]
    y = [line(v) + e for v, e in zip(x, d)]
    res = theory.chi2(x, y, tx, [line(v) for v in tx], [sigma] * len(x))
    inside = [(v, e) for v, e in zip(x, d) if tx[0] <= v <= tx[-1]]
    assert res["n"] == len(inside) and res["left_out"] == len(x) - len(inside)
    assert res["chi2"] == pytest.approx(sum((e / sigma) ** 2 for _, e in inside), rel=1e-9, abs=1e-12)
    assert res["chi2_n"] == pytest.approx(res["chi2"] / res["n"])
    assert res["rms"] == pytest.approx(math.sqrt(sum(e * e for _, e in inside) / len(inside)), rel=1e-9)
    assert theory.chi2(x, y, tx, [line(v) for v in tx])["chi2"] is None   # no sigma: no chi²


def test_corpus_theory_file_reads_comments_and_tabs(tmp_path):
    p = tmp_path / "t.dat"
    p.write_text("# a theory\n# Vg[V]\tR[Ohm]\n0.0\t1.0\n0.5\t2.0\n1.0\t3.5\n", encoding="utf-8")
    assert theory.read_curve(p) == ([0.0, 0.5, 1.0], [1.0, 2.0, 3.5])
