"""Field paths 1 (0.3.64): a resonator power sweep, magnetoresistance, a graphene gate sweep and gate leakage, each to
the result its field wants in one call, in the report and the ELN (resonators.py, fieldtables.py).

The persona scenarios first (Priya F021/F054/F125, Tomás, Mei, Ravi F135/F136), then the truth corpus: synthetic
cases with known truth (a TLS law with two noisy rows, MR loops with known symmetric and antisymmetric parts, gate
sweeps with known C and mobility, leakage repeats with known spread) checked against the contract's invariants."""
import math
import re
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

from labharness import ScriptedApprover  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402

from labharness import fieldtables, resonators  # noqa: E402

E = 1.602176634e-19


@pytest.fixture
def rt(tmp_path):
    pytest.importorskip("h5py")
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")


def ran(rt, plan):
    out = rt.run(plan)
    m = re.search(r"run (\S+) (done|aborted)", out)
    assert m, out
    return m.group(1)


# ------------------------------------------------------------------ persona scenarios

POWER_SWEEP = ("plan: power_sweep_4GHz\nsetup: {vna.f_center: 4.0e9, vna.f_span: 6e6, vna.points: 401, "
               "vna.ifbw: 1000, vna.averages: 20, vna.rf: on}\nsweep:\n  vna.power: {values: [-80, -50, -45, -40, "
               "-35, -30, -25, -20]}\nmeasure: [vna.S21, vna.S21_phase]\n")


def test_f021_priya_power_sweep_to_table_figure_report_and_eln_in_one_call(rt):
    """Priya (F021, F054, F122, F123, F125): a per-power Qi, Qc, n, fr table with errors and a journal Qi(n) figure
    took run_python, import_data and plot_runs; the report drew Qi on a linear n axis; the noisy -70 dBm row went
    into the trend. One call now gives the table, the log-n figure and a CSV, flags the noisy row and keeps it out,
    and the run's report and ELN show the table and the figure on a log axis."""
    rt.measurement_chain(chain={"excitation": {"source": "vna.power", "form": "power", "attenuation_dB": 76}})
    run = ran(rt, POWER_SWEEP)
    png, text = resonators.power_sweep(rt, run, fix={"line_dB": -8, "T": 0.02})
    assert png and png[:4] == b"\x89PNG"
    assert "8 powers" in text and "power | n | fr | Ql | Qi | Qc | flags" in text, text
    # the -80 dBm row is the noisy one (the simulated VNA's noise grows as the power falls): flagged, out of the trend
    row80 = next(line for line in text.splitlines() if line.strip().startswith("-80 |"))
    assert "noisy" in row80, row80
    saved = re.search(r"saved \(journal style, log n axis, error bars\): (.+)", text).group(1).split("; ")
    assert any(s.endswith(".csv") for s in saved) and any(s.endswith(".pdf") for s in saved)
    csv = Path(next(s for s in saved if s.endswith(".csv"))).read_text(encoding="utf-8").splitlines()
    assert csv[0].startswith("run,power (dBm),n,n_err,fr,fr_err,Ql,Ql_err,Qi,Qi_err,Qc,Qc_err,in trend"), csv[0]
    assert any(",no," in line and "noisy" in line for line in csv[1:]), csv
    # the report and the ELN: the table and the chart on a log n axis
    part = rt._collector().run(run, [])
    table = next(t for t in part.results if t.title.startswith("Power sweep"))
    assert table.header[:6] == ["vna.power (dBm)", "n", "fr", "Ql", "Qi", "Qc"], table.header
    assert any("noisy" in r[-1] for r in table.rows)
    chart = next(c for c in part.charts if c.x_key == "photon number n")
    assert chart.x_log and all(x > 0 for x in chart.series[0].xs)
    from labharness.reports.chart import layout
    geo = layout(chart, 400, 300, lambda t, f: len(t) * f * 0.5)
    labels = [lab for _, lab in geo.x_ticks]
    assert all(re.fullmatch(r"(1e[+-]?\d+|0\.0*1|10*)", lab) for lab in labels), labels   # decades


def test_ravi_leakage_at_voltage_across_repeats_with_direction_and_log_figure(rt):
    """Ravi (F135, F136): leakage at a voltage with its spread across repeats needed hand-written code, reports
    drew only a linear axis, exports had no direction column or compliance flag."""
    rt.mount(None, {"id": "mosc-d7", "name": "MOSCAP D7 (10 nm SiO2, 100x100 um)", "protection": {
        "limits": {}, "gates": [{"drive": "smu.V", "dielectric": "SiO2", "thickness_nm": 10, "limit": 3.0,
                                 "leak": "smu.I", "leak_max": 1e-09}]}})
    run = ran(rt, "plan: gate_leakage_iv_D7\nsetup: {smu.compliance_I: 1.0e-9, smu.output: true}\nsweep:\n"
                  "  smu.V: {from: -3, to: 3, step: 0.5, back: true}\nrepeat: 3\nmeasure: [smu.I]\n"
                  "after: {smu.V: 0, smu.output: false}\n")
    png, text = fieldtables.leakage_table(rt, run, at=2.0)
    assert png and text.startswith("leakage at 2 V: "), text
    assert "over 6 sweeps" in text and "A/cm²" in text and "area: 100x100 um" in text, text
    saved = re.search(r"saved: (.+)", text).group(1).split("; ")
    csv = Path(next(s for s in saved if s.endswith(".csv"))).read_text(encoding="utf-8").splitlines()
    assert csv[0] == "V (V),I (A),direction,repeat,at compliance"
    assert any(",up," in line for line in csv) and any(",down," in line for line in csv)
    part = rt._collector().run(run, [])
    table = next(t for t in part.results if t.title.startswith("Leakage at 2 V"))
    assert [r[0] for r in table.rows] == ["all", "up", "down"] and table.header[-1] == "mean J"
    assert any(c.title == "log |I|" for c in part.charts)


def test_tomas_magnetoresistance_symmetrised_in_one_call(rt):
    """Tomás: MR %, symmetrise and antisymmetrise loops, first class."""
    run = ran(rt, "plan: MR_loop\nsetup: {lockin.amplitude: 0.1}\nsweep:\n  magnet.B: {from: -1, to: 1, step: 0.1, "
                  "back: true}\nmeasure: [lockin.X]\n")
    png, text = fieldtables.magnetoresistance(rt, run, y="lockin.X")
    mr = float(re.search(r"MR ([\d.]+) % at ", text).group(1))
    assert png and abs(mr - 20) < 0.5, text   # the simulated lockin.X rises 20 % at 1 T
    assert "up and down sweeps paired at B and -B" in text, text
    part = rt._collector().run(run, [])
    t = next(t for t in part.results if t.title.startswith("Magnetoresistance"))
    assert t.header == ["B (T)", "R_sym (V)", "R_anti (V)", "MR (%)"]


def test_mei_density_from_the_devices_gate_and_what_is_needed_without_it(rt):
    """Mei: the Dirac point as a doping density, n on the x axis, field-effect mobility from the slope; without a
    declared capacitance, one line saying what is needed."""
    run = ran(rt, "plan: dirac\nsweep:\n  smu.V: {from: -4, to: 4, step: 0.1}\nmeasure: [lockin.X]\n")
    with pytest.raises(fieldtables.FieldError) as e:
        fieldtables.carrier_density(rt, run, y="lockin.X")
    assert str(e.value) == "carrier density needs the gate's capacitance: give C_g (F/m²), or t_ox (nm) and eps_r"
    rt.mount(None, {"id": "dev-mc-g1", "name": "MC-G1 (graphene/hBN, graphite back gate)", "protection": {
        "limits": {}, "gates": [{"drive": "smu.V", "dielectric": "hBN", "thickness_nm": 25.0, "limit": 7.5,
                                 "leak": "smu.I", "leak_max": 1e-09}]}})
    run = ran(rt, "plan: dirac\nsweep:\n  smu.V: {from: -4, to: 4, step: 0.1}\nmeasure: [lockin.X]\n")
    png, text = fieldtables.carrier_density(rt, run, y="lockin.X / unit(10, 'nA')", aspect=2.5)
    v0, err = map(float, re.search(r"charge neutrality at Vg = ([\d.]+) ± ([\d.]+) V", text).groups())
    assert png and abs(v0 - 1.5) < 3 * err and "doping is" in text and "(holes)" in text, text
    # the simulated peak is no graphene: its slopes give no mobility, said so rather than "(6 ± 1148)e5"
    assert "eps0·3.4/25 nm" in text and "field-effect mobility electrons undetermined" in text, text
    part = rt._collector().run(run, [])
    assert any(c.x_key == "carrier density n" for c in part.charts)


def test_the_tools_are_listed_and_deferred_in_the_portal():
    from labharness.web import agent
    for name in ("resonator_power_sweep", "magnetoresistance", "carrier_density", "leakage_table"):
        assert name in agent.DEFERRED_NAMES and name in agent.ANALYSIS


# ------------------------------------------------------------------ truth corpus

def tls_qi(n, fd=6e-5, nc=10.0, q_other=3e4):
    return 1 / (fd / np.sqrt(1 + n / nc) + 1 / q_other)


def fake_fit(n, qi, qi_err, failed="", p_flat=1e-9, warnings=()):
    return {"params": ["Ql", "fr"], "values": [5000.0, 4.0], "errors": [50.0, 1e-6], "x_unit": "GHz",
            "derived": [{"name": "Qi (internal)", "value": qi, "error": qi_err},
                        {"name": "Qc (coupling, both ports)", "value": 1.2e4, "error": 100.0},
                        {"name": "photon number n", "value": n, "error": 0.05 * n}],
            "warnings": list(warnings), "failed": failed, "p_flat": p_flat}


@pytest.mark.parametrize("seed", range(6))
def test_corpus_power_sweep_tls_truth_noisy_rows_out(seed):
    rng = np.random.default_rng(seed)
    n = np.geomspace(0.05, 2e4, 12)
    truth = tls_qi(n)
    err = 0.01 * truth
    qi = truth + rng.normal(0, 1, n.size) * err
    noise = [0.3] * n.size
    bad = [0, 2]                      # two noisy rows: their Qi far off
    for k in bad:
        noise[k] = 3.5
        qi[k] *= 1.8
    fits = [fake_fit(float(a), float(b), float(c)) for a, b, c in zip(n, qi, err)]
    rows = resonators.sweep_rows(fits, list(np.linspace(-90, -20, n.size)), noise)
    assert [k for k, r in enumerate(rows) if r["flags"]] == bad
    assert all("noisy" in rows[k]["flags"][0] for k in bad)
    clean = [r for r in rows if not r["flags"]]
    law = resonators.tls_fit([r["n"][0] for r in clean], [r["Qi"][0] for r in clean], [r["Qi"][1] for r in clean])
    assert law is not None and not law.get("failed")
    p = {q["name"]: (q["value"], q["error"]) for q in law["params"]}
    for name, true in (("Fd", 6e-5), ("Q_other", 3e4)):
        assert abs(p[name][0] - true) <= 4 * p[name][1] + 0.02 * true, (name, p[name])


@pytest.mark.parametrize("case", ["failed", "flat", "loose", "no_n"])
def test_corpus_row_flags_each_reason(case):
    kw = {"failed": dict(failed="it did not converge"), "flat": dict(p_flat=0.5)}.get(case, {})
    qi_err = 9000.0 if case == "loose" else 100.0
    n = -1.0 if case == "no_n" else 10.0
    rows = resonators.sweep_rows([fake_fit(n, 1.5e4, qi_err, **kw)], [-40.0], [0.2])
    assert rows[0]["flags"], rows


@pytest.mark.parametrize("loop,hall", [(True, False), (False, False), (True, True), (False, True)])
def test_corpus_mr_symmetric_and_antisymmetric_parts(loop, hall):
    rng = np.random.default_rng(3)
    b_up = np.linspace(-2, 2, 81)
    b = np.r_[b_up, b_up[::-1]] if loop else b_up
    s0, a1 = 1000.0, 50.0
    sym = s0 * (1 + 0.1 * b ** 2)
    anti = a1 * b
    r = sym + anti + rng.normal(0, 0.05, b.size)
    p = fieldtables.mr_parts(b, r, hall)
    g = np.asarray(p["B"])
    assert np.allclose(p["sym"], s0 * (1 + 0.1 * g ** 2), atol=0.3)
    assert np.allclose(p["anti"], a1 * g, atol=0.3)
    assert abs(p["R0"] - s0) < 0.3 and abs(p["mr_max"] - 40.0) < 0.05
    assert p["loop"] is loop


@pytest.mark.parametrize("c_g,mu_cm2,v0,aspect", [(1.21e-4, 3000, 1.5, 2.0), (1.2e-3, 8000, -0.6, 3.0),
                                                  (3.45e-4, 15000, 0.0, 1.0)])
def test_corpus_graphene_density_and_mobility(c_g, mu_cm2, v0, aspect):
    vg = np.linspace(-20, 20, 401) if c_g < 1e-3 else np.linspace(-5, 5, 401)
    n = c_g * (vg - v0) / E
    n0 = 2e14
    mu = mu_cm2 * 1e-4
    r = aspect / (E * mu * np.sqrt(n0 ** 2 + n ** 2))
    p = fieldtables.density_parts(vg, r, c_g, aspect)
    assert abs(p["V_CNP"] - v0) < 0.02
    assert abs(p["n_at_0"] - (-c_g * v0 / E * 1e-4)) < 1e10 + 0.02 * abs(c_g * v0 / E * 1e-4)
    for side in ("electrons", "holes"):
        got = p["mu"][side][0]
        assert abs(got - mu_cm2) / mu_cm2 < 0.05, (side, got)
    assert np.allclose(p["n"], c_g * (vg - p["V_CNP"]) / E * 1e-4)
    none = fieldtables.density_parts(vg, r, c_g, None)
    assert none["mu"] == {}


def test_corpus_capacitance_from_the_dielectric():
    c, how = fieldtables.capacitance(t_ox_nm=285, dielectric="SiO2")
    assert abs(c - 1.21e-4) < 0.01e-4 and "eps_r 3.9 taken for SiO2" in how
    assert fieldtables.capacitance()[0] is None


@pytest.mark.parametrize("repeats,sd", [(3, 2e-13), (5, 5e-13), (8, 1e-12)])
def test_corpus_leakage_spread_and_directions(repeats, sd):
    rng = np.random.default_rng(repeats)
    sweep = np.r_[np.linspace(-3, 3, 13), np.linspace(3, -3, 13)]
    v = np.tile(sweep, repeats)
    rep = np.repeat(np.arange(1, repeats + 1), sweep.size)
    offsets = rng.normal(0, sd, (repeats, 2))
    i = np.empty_like(v)
    for k in range(repeats):
        for half in (0, 1):
            sl = slice(k * 26 + half * 13, k * 26 + half * 13 + 13)
            i[sl] = 1e-12 * v[sl] + offsets[k, half] + (2e-13 if half else 0.0)
    p = fieldtables.leakage_parts(v, i, 2.0, rep, area_cm2=1e-4)
    st = p["stats"]
    assert st["up"]["n"] == repeats and st["down"]["n"] == repeats and st["all"]["n"] == 2 * repeats
    assert abs(st["up"]["mean"] - (2e-12 + offsets[:, 0].mean())) < 1e-18
    assert abs(st["down"]["mean"] - (2.2e-12 + offsets[:, 1].mean())) < 1e-18
    assert abs(st["up"]["sd"] - np.std(offsets[:, 0], ddof=1)) < 1e-18


def test_corpus_leakage_compliance_points_flagged_and_left_out():
    v = np.linspace(0, 6, 61)
    i = np.minimum(1e-10 * np.exp(v), 1e-9)
    p = fieldtables.leakage_parts(v, i, 5.0, compliance=1e-9)
    assert p["clipped"] > 0 and p["sweeps"][0]["at_compliance"] == 1 and p["sweeps"][0]["I"] is None


def test_corpus_declared_device_constants():
    d = fieldtables.declared({"device_name": "MOSCAP D7 (10 nm SiO2, 100x100 um)",
                              "protection": ["Gate smu.V within ±3 V (10 nm SiO2), stops above 1 nA on smu.I"]})
    assert d["t_ox_nm"] == 10 and d["dielectric"] == "SiO2" and abs(d["area_cm2"] - 1e-4) < 1e-12
    assert fieldtables.declared({}) == {}


def test_report_chart_log_axis_keeps_linear_charts_as_they_were():
    from labharness.reports.chart import Chart, Series, layout
    lin = Chart("y", "x", "", "", [Series("y", [1, 2, 3], [1, 2, 3])])
    log = Chart("y", "x", "", "", [Series("y", [0.1, 10, 1000], [1, 2, 3])], x_log=True)
    m = lambda t, f: len(t) * f * 0.5  # noqa: E731
    assert [lab for _, lab in layout(lin, 300, 200, m).x_ticks][:2] == ["1.0", "1.5"]
    assert [lab for _, lab in layout(log, 300, 200, m).x_ticks] == ["0.1", "1", "10", "100", "1000"]
