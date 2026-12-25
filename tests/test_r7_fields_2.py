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
            assert json.loads(ds.attrs["settings_after_setup"])["smu"]["output"] is True
        except ImportError:
            from scipy.io import netcdf_file
            with netcdf_file(str(nc), "r", mmap=False) as f:
                assert f.variables["lockin.X"].shape == (11, 41)
                assert list(f.variables["magnet.B"][:]) == pytest.approx([-1 + 0.2 * i for i in range(11)], abs=1e-9)
                attrs = f.settings_after_setup
                attrs = attrs.decode() if isinstance(attrs, bytes) else attrs
                assert json.loads(attrs)["smu"]["output"] is True
    datatools.export_run(rt, rid, "grid")
    meta = json.loads((folder / "map.json").read_text(encoding="utf-8"))
    assert meta["dims"] == ["magnet.B", "smu.V"]
    assert len(meta["coords"]["smu.V"]["values"]) == 41 and meta["coords"]["magnet.B"]["unit"] == "T"
    assert meta["settings_after_setup"]["lockin"]["amplitude"] == 0.01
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
    assert "settles into ±" in out and "Record at least one measured quantity" not in out
    text = pdf_text(rt._run_dir(rid) / "report.pdf")
    assert "Step response" in text and "tau" in text
    first = rt._collector().run(rid, []).charts[0]   # the read-back against time, each leg's set point dashed
    assert (first.reading, first.x_key, first.y_unit) == ("tc.T_sample", "t", "K")
    assert [s.name for s in first.series] == ["tc.T_sample", "set point"] and first.series[1].ys[:2] == [10.0, 10.0]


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

def call(rt, *calls):
    """Tool calls over a real MCP client session, as the persona made them: their text results."""
    pytest.importorskip("mcp")
    import anyio
    from mcp import Client
    from labharness.agent.server import build_server

    async def main():
        out = []
        async with Client(build_server(rt)) as client:
            for name, args in calls:
                r = await client.call_tool(name, args)
                out.append("\n".join(c.text for c in r.content if getattr(c, "type", "") == "text"))
        return out
    return anyio.run(main)


def _elena(tmp_path, theory_unit="Ohm", scale=1.0):
    """Elena's gate sweep (data, sigma 5 Ohm) and her theory file on a finer, wider grid, its header as she wrote it
    (make_theory.py); the data differ from the theory by a known 5 cos(7 V)."""
    np = pytest.importorskip("numpy")
    rt = lab(tmp_path)
    data = tmp_path / "sweep.csv"
    v = np.arange(-3.0, 3.0001, 0.1)
    r = 900 + 8800 / np.sqrt(1 + ((v - 1.45) / 0.42) ** 2)
    off = 5.0 * np.cos(7 * v)
    data.write_text("vg (V),R (Ohm)\n" + "\n".join("%.4f,%.6f" % (a, b + c) for a, b, c in zip(v, r, off)),
                    encoding="utf-8")
    rid = re.search(r"as run (\S+):", rt.import_data(str(data), name="gate_sweep_cnp")).group(1)
    th = tmp_path / "theory_cnp.dat"
    vt = np.arange(-6.0, 6.0001, 0.02)
    rt_ = 900 + 8800 / np.sqrt(1 + ((vt - 1.45) / 0.42) ** 2)
    th.write_text("# Puddle-broadened Boltzmann theory, E. Petrova, 2026-12-20\n# V0=1.45 V, Vstar=0.42 V\n"
                  "# Vg[V]\tR[%s]\n" % theory_unit + "\n".join("%.3f\t%.4f" % (a, b * scale) for a, b in zip(vt, rt_)),
                  encoding="utf-8")
    want = float(np.sum((r + off - np.interp(v, vt, np.round(rt_ * scale, 4) / scale)) ** 2 / 25.0))
    return rt, rid, th, want


def test_f079_theory_imported_as_theory_is_never_analysed_as_data(tmp_path):
    """Elena (F079): import_data of her theory file answered 'assessment: r has a peak ... no problems found ...
    signal / noise 183200'. With kind theory it is kept as theory: computed, not measured, no assessment."""
    rt, _, th, _ = _elena(tmp_path)
    said, = call(rt, ("import_data", {"paths": str(th), "name": "theory_cnp_petrova", "kind": "theory"}))
    assert said.startswith("kept theory_cnp.dat as run") and "marked theory: computed, not measured" in said
    assert "assessment" not in said and "signal / noise" not in said and "no problems found" not in said
    assert "not measured: a theory curve, computed (theory_cnp.dat)" in said and "run_python" not in said
    tid = re.search(r"as run (\S+):", said).group(1)
    from labharness import rundata
    rec = rundata.load(rt._run_dir(tid))
    assert rec.meta["kind"] == "theory" and rec.meta["computed"]["by"] == "theory"
    assert rec.meta["source_sha256"] and not (rec.analysis or {}).get("assessment")
    part = rt._collector().run(tid, [])
    assert part.badge == "theory: computed, not measured"   # theory.THEORY, its badge in every table (W070)


def test_f080_data_against_theory_on_another_grid_in_one_call(tmp_path):
    """Elena (F080): data minus theory and its chi² on another grid needed run_python. compare_theory gives the
    residuals and chi² on the data's grid, with the data's sigma, in one call, the theory kept as theory."""
    rt, rid, th, want = _elena(tmp_path)
    said, = call(rt, ("compare_theory", {"run_id": rid, "theory": str(th), "x": "vg", "y": "r", "sigma": "5"}))
    assert "marked theory: computed, not measured" in said and "61 points compared" in said
    assert float(re.search(r"chi² = (\S+)", said).group(1)) == pytest.approx(want, rel=1e-3)
    tid = re.search(r"against theory (\S+)", said).group(1)
    again, = call(rt, ("compare_theory", {"run_id": rid, "theory": tid, "x": "vg", "y": "r", "sigma": "5"}))
    assert float(re.search(r"chi² = (\S+)", again).group(1)) == pytest.approx(want, rel=1e-3)


def test_theory_in_another_unit_is_converted_to_the_datas(tmp_path):
    rt, rid, th, want = _elena(tmp_path, "kOhm", 1e-3)
    _, text = theory.compare(rt, rid, str(th), x="vg", y="r", sigma="5")
    assert float(re.search(r"chi² = (\S+)", text).group(1)) == pytest.approx(want, rel=1e-3)


def test_theory_file_in_kelvins_own_folder_is_refused(tmp_path):
    """Safety: compare_theory and import_data kind theory read a file as import_data does, never one in Kelvin's own
    folders (the config, the accounts, the chats) nor one that may hold sign-ins."""
    rt, rid, _, _ = _elena(tmp_path)
    own = Path(rt.data_dir) / "theory_inside.dat"
    own.write_text("0 1\n1 2\n2 3\n", encoding="utf-8")
    assert rt._unreadable(str(own), importing=True)   # what import_data refuses
    said = call(rt, ("compare_theory", {"run_id": rid, "theory": str(own), "x": "vg", "y": "r"}),
                ("import_data", {"paths": str(own), "kind": "theory"}))
    assert said[0].startswith("not compared: ") and "Kelvin's own folder" in said[0]
    assert said[1].startswith("not imported: ") and "Kelvin's own folder" in said[1]
    secret = tmp_path / "credentials.json"
    secret.write_text("0 1\n1 2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="sign-ins"):
        theory.import_file(rt, str(secret))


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


@pytest.mark.parametrize("n_rows,leads", [(3, False), (8, False), (9, True), (11, True)])
def test_corpus_report_leads_with_the_map_where_lines_cant_show_every_row(n_rows, leads):
    """More rows than the report overlays as lines (8): the heat map leads; fewer: every row drawn, with its fit."""
    from labharness.reports.chart import Chart, Series
    xs, ys = _axis(-2, 2, 0.1), [round(-1 + 2 * k / (n_rows - 1), 10) for k in range(n_rows)]
    rows = [{"B": y, "V": x, "X": 1 + x * x + y} for y in ys for x in xs]
    cols = {"axes": [{"key": "B", "unit": "T"}, {"key": "V", "unit": "V"}],
            "measures": [{"key": "X", "unit": "V", "kind": "scalar"}]}
    lines = [Chart("X", "V", "V", "V", [Series("B = %g T" % y, xs, xs) for y in ys], reading="X")]
    out = maps.report_charts(rows, cols, {}, lines, None, "X")
    assert isinstance(out[0], maps.MapChart) == leads
    assert (out == lines) == (not leads)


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
    pytest.importorskip("numpy")   # theory.chi2 interpolates with NumPy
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


# ------------------------------------------------------------------ 0.3.64 follow-up: what the verifier still saw

def test_f143_settings_after_setup_are_the_setups_by_instrument_without_readings(sofia):
    """Verifier (F143): settings_after_setup held the start's nested snapshot from BEFORE setup as Python repr strings
    (smu output False, lockin amplitude 0, magnet rate 0.2) beside the setup's flat keys: the file stated both. Now
    one nested JSON value per setting, after setup, without readings or what the grid holds."""
    from labharness import datatools
    rt, rid, _ = sofia
    said = datatools.export_run(rt, rid, "grid")
    assert "(CSV, Excel, NumPy)" not in said   # a map's grid is not what the Runs pane offers
    got = json.loads((rt._run_dir(rid) / "map.json").read_text(encoding="utf-8"))["settings_after_setup"]
    assert all(isinstance(v, dict) for v in got.values()) and not any("." in k for k in got)
    assert got["smu"]["output"] is True and got["lockin"]["amplitude"] == 0.01 and got["magnet"]["rate"] == 0.4
    assert got["lockin"]["tc"] == 0.1 and got["smu"]["compliance_I"] == pytest.approx(1e-4)
    for inst, gone in (("lockin", "X"), ("lockin", "R"), ("smu", "I"), ("smu", "V"), ("magnet", "B"),
                       ("magnet", "B_actual"), ("tc", "T_sample")):
        assert gone not in got.get(inst, {}), (inst, gone)   # readings, and what the grid holds
    nc = rt._run_dir(rid) / "map.nc"
    datatools.export_run(rt, rid, "netcdf")
    if nc.exists():
        from scipy.io import netcdf_file
        with netcdf_file(str(nc), "r", mmap=False) as f:
            attrs = f.settings_after_setup
        attrs = attrs.decode() if isinstance(attrs, bytes) else attrs
        assert json.loads(attrs) == got


def test_export_format_words_name_netcdf_and_grid(tmp_path):
    from labharness import export
    with pytest.raises(export.ExportError) as e:
        export.export(tmp_path, "hdf9")
    assert "netcdf/grid" in str(e.value) and len(str(e.value)) < 90


def test_there_and_back_map_export_says_its_cells_are_averaged(tmp_path):
    """Verifier (low): a there-and-back map's up and down legs were averaged in each cell, silently."""
    from labharness import datatools
    rt = lab(tmp_path)
    rid, _ = ran(rt, "plan: map_back\nsetup: { smu.output: on, lockin.amplitude: 0.01 }\nsweep:\n"
                     "  magnet.B: { from: 0, to: 0.1, step: 0.05 }\n  smu.V: { from: 0, to: 1, step: 0.25, back: true }"
                     "\nmeasure: [lockin.X]\n")
    said = datatools.export_run(rt, rid, "grid")
    assert "share a cell" in said and "mean" in said
    meta = json.loads((rt._run_dir(rid) / "map.json").read_text(encoding="utf-8"))
    assert "share a cell" in meta["averaged"]


def _first_order(tau=15.0, y0=4.0, target=9.0, reach=None, n=200, dt=1.0, noise=0.0, seed=0, over=0.0):
    import random
    rnd = random.Random(seed)
    end = target if reach is None else reach
    ts = [i * dt for i in range(n)]
    ys = []
    for t in ts:
        bump = over * (end - y0) * math.sin(math.pi * (t - 2 * tau) / (4 * tau)) ** 2 if 2 * tau <= t <= 6 * tau \
            else 0.0
        ys.append(y0 + (end - y0) * (1 - math.exp(-t / tau)) + bump + rnd.gauss(0, noise))
    return ts, ys


def test_leg_that_stalls_short_of_its_set_point_has_no_tau():
    """Verifier: a leg whose read-back stalled at 10 K of a 12 K set point (the heater's ceiling) was given 'tau
    27.77 s', 63 % of a step it never made, and measured_tau fed it to card estimates. It says it stalled, no tau."""
    ts, ys = _first_order(15.0, 4.0, 12.0, reach=10.0, n=150, noise=0.002, seed=1)
    g = stepresponse.leg(ts, ys, 12.0, 4.0)
    assert g["tau"] is None and g["stalled"] == pytest.approx(10.0, abs=0.01) and g["settle"] is None
    said = stepresponse.sentence([g], "tc.T_sample", "K")
    assert re.search(r"stalled at (9\.99\d|10) K", said) and "no tau" in said and "overshoot" not in said
    assert not any(r["name"].startswith(("tau", "overshoot")) for r in stepresponse.results([g], "K"))
    short = stepresponse.leg(*_first_order(15.0, 4.0, 12.0, n=30), 12.0, 4.0, 0.01)   # still on its way: tau kept
    assert short["stalled"] is None and short["tau"] == pytest.approx(15.0, rel=0.05)


@pytest.mark.parametrize("seed", range(12))
def test_corpus_noisy_first_order_leg_has_no_overshoot(seed):
    """Verifier: a pure first-order response (the sim's) was given an overshoot on every leg: its largest noise spike
    past the set point, inside the band the same sentence stated."""
    ts, ys = _first_order(15.0, 4.0, 9.0, n=180, noise=0.002, seed=seed)
    g = stepresponse.leg(ts, ys, 9.0, 4.0)
    assert g["overshoot"] == 0.0 and g["tau"] == pytest.approx(15.0, rel=0.08)
    assert "no overshoot beyond the noise" in stepresponse.sentence([g], "tc.T_sample", "K")


@pytest.mark.parametrize("seed", range(4))
def test_corpus_noisy_leg_with_overshoot_keeps_it(seed):
    ts, ys = _first_order(15.0, 4.0, 9.0, n=200, noise=0.002, seed=seed, over=0.05)
    g = stepresponse.leg(ts, ys, 9.0, 4.0)
    true = max(y0 - 9.0 for y0 in _first_order(15.0, 4.0, 9.0, n=200, over=0.05)[1])
    assert g["overshoot"] == pytest.approx(true, abs=0.004)


def test_step_chart_names_its_set_point_line_never_fit(tom):
    rt, rid, _ = tom
    first = rt._collector().run(rid, []).charts[0]
    assert first.series[1].name == "set point" and first.series[1].guide


def _capture_figures(monkeypatch):
    from labharness import plotting
    seen = []
    real = plotting.to_png

    def keep(fig):
        seen.append(fig)
        return real(fig)
    monkeypatch.setattr(plotting, "to_png", keep)
    return seen


def test_theory_in_mv_is_drawn_in_the_datas_volts_with_residuals_under(tmp_path, monkeypatch):
    """Verifier: a theory file in mV and kOhm was converted in the numbers but drawn unconverted ('smu.V; vg (kV)',
    the data squashed onto 0), and there was no residual panel. The figure is the data over the theory in the data's
    units, the residuals under it."""
    np = pytest.importorskip("numpy")
    rt, rid, th, want = _elena(tmp_path)
    mv = tmp_path / "theory_mV_kOhm.csv"
    vt = np.arange(-6.0, 6.0001, 0.02)
    rr = 900 + 8800 / np.sqrt(1 + ((vt - 1.45) / 0.42) ** 2)
    mv.write_text("Vg (mV),R (kOhm)\n" + "\n".join("%.3f,%.7f" % (a * 1e3, b / 1e3) for a, b in zip(vt, rr)),
                  encoding="utf-8")
    seen = _capture_figures(monkeypatch)
    png, text = theory.compare(rt, rid, str(mv), x="vg", y="r", sigma="5")
    assert png and float(re.search(r"chi² = (\S+)", text).group(1)) == pytest.approx(want, rel=2e-3)
    fig = seen[-1]
    top, bottom = fig.panels
    assert top.x_unit == "V" and top.y_unit in ("Ohm", "Ω") and [c.label for c in top.curves] == ["data", "theory"]
    tx = np.asarray(top.curves[1].xs)
    assert tx.min() == pytest.approx(-6.0) and tx.max() == pytest.approx(6.0)   # in V, never mV drawn as V
    assert np.asarray(top.curves[1].ys).max() == pytest.approx(9700, rel=1e-3)   # in Ohm
    assert bottom.zero_line and len(bottom.curves[0].ys) == 61


def test_sigma_not_above_zero_or_in_another_unit_is_refused_and_exclusions_said_by_why(tmp_path):
    """Verifier: sigma 0 was reported as 'no data point lies inside the theory's range'; a sigma column in A against
    Ohm gave chi² = 2e32 with its negative half 'outside the theory's range'."""
    from labharness import datatools
    rt, rid, th, _ = _elena(tmp_path)
    with pytest.raises(datatools.ToolError, match="sigma must be above 0"):
        theory.compare(rt, rid, str(th), x="vg", y="r", sigma="0")
    with pytest.raises(datatools.ToolError, match="sigma vg is in V"):
        theory.compare(rt, rid, str(th), x="vg", y="r", sigma="vg")
    _, text = theory.compare(rt, rid, str(th), x="vg", y="r", sigma="r - 2000")
    assert "whose sigma is not above 0" in text and "outside the theory" not in text
    narrow = tmp_path / "theory_narrow.csv"
    narrow.write_text("vg (V),r (Ohm)\n" + "\n".join("%.2f,%.3f" % (v / 10, 2000.0) for v in range(-10, 11)),
                      encoding="utf-8")
    _, text = theory.compare(rt, rid, str(narrow), x="vg", y="r", sigma="5")
    assert "40 outside the theory's vg range (-1 V to 1 V)" in text and "sigma is not" not in text


def test_theory_run_reads_computed_on_its_card_and_in_the_runs_table(tmp_path):
    """Verifier: describe_run listed the theory under 'measured:' with no word of theory; the report's runs table put
    it under 'Measured' as 'not known (imported ...)'."""
    rt, _, th, _ = _elena(tmp_path)
    tid = theory.import_file(rt, str(th), "theory_cnp_petrova")["run"]
    card = rt.describe_run(tid)
    assert "theory: computed, not measured" in card and "\ncomputed:" in card and "\nmeasured:" not in card
    from labharness import rundata
    from labharness.reports.collect import when_said
    # nothing in a Measured column: its badge says theory (W070)
    assert when_said(rundata.load(rt._run_dir(tid), with_rows=False).meta) == ""


def test_import_of_a_file_named_theory_keeps_it_as_theory_unless_kind_data(tmp_path):
    """Verifier (F079): Elena's own call, import_data of theory_cnp.dat without kind, still analysed it as data
    ('signal / noise 183200')."""
    rt, _, th, _ = _elena(tmp_path)
    said, = call(rt, ("import_data", {"paths": str(th), "name": "theory_cnp_petrova"}))
    assert "marked theory: computed, not measured" in said and "signal / noise" not in said
    assert "kind: data imports it as measured" in said
    as_data, = call(rt, ("import_data", {"paths": str(th), "name": "as_data", "kind": "data"}))
    assert "marked theory" not in as_data
    assert not theory.named_theory(str(tmp_path / "sweep.csv")) and theory.named_theory("C:/x/cnp-theoretical.csv")
    assert not theory.named_theory("C:/x/theorybook_scan.csv")


def test_map_of_noise_heads_no_dip_and_a_lone_spike_is_no_peak():
    """Verifier (low): smu.I's noise around zero was headlined 'dip -2.38 pA ... change from zero field -4 %'."""
    import random
    rnd = random.Random(5)
    xs, ys = _axis(-2, 2, 0.1), _axis(-1, 1, 0.2)
    z = [[rnd.gauss(0, 1e-13) for _ in xs] for _ in ys]
    z[3][7] = -2.4e-12   # one transient
    ax = ({"key": "smu.V", "unit": "V"}, {"key": "magnet.B", "unit": "T"}, {"key": "smu.I", "unit": "A"})
    assert maps.peak_results(ys, xs, z, *ax) == []
    assert maps.clear_peak(xs, ys, z) is None


def test_map_peak_says_its_grid_and_field_change_is_taken_in_the_peaks_row():
    """Verifier (low): 'peak at smu.V 1.4 V' beside a fitted 1.499999 V, and the change from zero field taken at the
    first largest-|B| row (-1 T, -10 %) where the peak sat at +1 T (+30 %)."""
    xs, ys = _axis(-2, 2, 0.2), _axis(-1, 1, 0.2)
    z = [[1 + 9 / (1 + ((x - 1.5) / 0.4) ** 2) * (1 + 0.2 * y + 0.1 * y * y) for x in xs] for y in ys]
    res = {r["name"]: r for r in maps.peak_results(ys, xs, z, {"key": "smu.V", "unit": "V"},
                                                    {"key": "magnet.B", "unit": "T"}, {"key": "X", "unit": "V"})}
    assert res["peak at smu.V"]["value"].endswith("(on the 200 mV grid)") or \
        res["peak at smu.V"]["value"].endswith("(on the 0.2 V grid)")
    mr = next(r for n, r in res.items() if n.startswith("change from zero field"))
    assert "= 1 T" in next(n for n in res if n.startswith("change from zero field"))
    col = xs.index(min(xs, key=lambda x: abs(x - 1.6)))   # the peak's column: 1.6 V, nearest 1.5 on the grid
    assert mr["num"] == pytest.approx(100 * (z[-1][col] / z[5][col] - 1), rel=1e-9) and mr["num"] > 20
