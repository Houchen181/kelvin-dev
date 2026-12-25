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
    assert part.badge == "computed by theory, not measured"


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
