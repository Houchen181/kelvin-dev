"""What ten simulated researchers found in Kelvin's records (2026-12-22), kept fixed: the notebook's number check,
report headlines and tables, the page budget, kept fits, the run's held conditions, the ELN export, provenance, the
digest and the activity view."""
import pytest

from labharness import numbercheck


# ------------------------------------------------------------------ NB: the notebook's number check

def test_the_number_check_reads_femtoseconds_and_a_fits_units_and_no_floor_matches_a_made_up_number():
    """Kenji: tau = 12.45 ps and IRF 513 fs, cited from the kept fit, were 'not found', while invented sub-picosecond
    values passed on any 0 the records held (a 1e-12 floor) and the fit's values stayed in ps, never scaled."""
    fit = {"values": [12.449, 1.0125, 0.5127], "errors": [0.2275, 0.0081, 0.0301], "units": ["ps", "ps", "ps"],
           "weighted": 0}
    r = numbercheck.check("tau = 12.45 ps, t0 = 1.0125 ps, irf = 0.51 ps, invented = 0.77 ps, invented2 = 0.004 ps",
                          [fit])
    assert r["found"] == ["12.45 ps", "1.0125 ps", "0.51 ps"] and r["missing"] == ["0.77 ps", "0.004 ps"], r
    r = numbercheck.check("tau = 12.45 ± 0.23 ps, IRF FWHM = 513 ± 30 fs", [fit])
    assert r["missing"] == [], r
    assert numbercheck.check("0 ps", [fit])["missing"] == []   # a zero by a written 0
    assert numbercheck.check("tau = 12.45 ns", [fit])["missing"] == ["12.45 ns"]


def test_the_number_check_reads_compound_units_whole_and_a_whole_numbers_rounding():
    """Mei: 'mobility 59100 cm²/(V·s)' was read as 59100 cm and 'not found', though the fit holds it as 5.91 m²/(V·s)
    and reports wrote it 59100 ± 900."""
    fit = {"params": ["R_c", "mu", "n0"], "values": [403.46, 5.91018, 3.2534e14], "errors": [22.4, 0.09, 6.4e12],
           "units": ["Ω", "m²/(V·s)", "m⁻²"],
           "derived": [{"name": "mobility", "value": 59101.79, "error": 911.1, "unit": "cm²/(V·s)"}]}
    r = numbercheck.check("mobility 59100 cm²/(V·s), 59100 ± 900 cm2/Vs, n0 3.25e10 cm⁻² (3.25e14 m⁻²), "
                          "R_c 403 Ohm", [fit])
    assert r["missing"] == [] and "59100 cm²/(V·s)" in r["found"], r
    r = numbercheck.check("mobility 59100 cm²/s, n0 3.25e10 V", [fit])   # like with like
    assert r["missing"] == ["59100 cm²/s", "3.25e10 V"], r
    assert numbercheck.check("1500 ± 300 K", [{"T": 1523.0, "err": 281.0}])["missing"] == []   # at its ±
    assert numbercheck.check("1500 K", [{"T": 1523.0}])["missing"] == ["1500 K"]   # two figures: as written
    assert numbercheck.numbers_in("from 5 V-3 V")[0][4] == "V"   # a bare power only on a length (cm-2)


# ------------------------------------------------------------------ the runtime the rest of the tests run on

@pytest.fixture
def rt(tmp_path):
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    r = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 200), tmp_path / "data")
    yield r
    r.close_instruments(5)


def meta_of(rt, run):
    from labharness import rundata
    return rundata.meta(rt._run_dir(run))


# ------------------------------------------------------------------ R-held: what a run held

def test_a_swept_set_point_never_holds_the_reading_its_readback_follows(rt):
    """Okafor: tc.setpoint swept 10 to 300 K said 'held: tc.T_sample 1.603 K', its start."""
    said = rt.run("plan: warm\nsweep: {tc.setpoint: {from: 2, to: 4, step: 1}}\nmeasure: [lockin.X]\n")
    held = meta_of(rt, rt.pick_runs(last=1)[-1])["held"]
    assert "tc.T_sample" not in held and "tc.setpoint" not in held, (said, held)
    rt.run("plan: gate at base\nsweep: {smu.V: {from: 0, to: 0.2, step: 0.1}}\nmeasure: [smu.I]\n")
    assert "tc.T_sample" in meta_of(rt, rt.pick_runs(last=1)[-1])["held"]   # held while the gate swept


# ------------------------------------------------------------------ R17, R16b: kept fits in reports and the ELN

OKAFOR = {"name": "R0_over_1pT", "model": "expression", "formula": "R0/(1+x/T0)", "params": ["R0", "T0"],
          "values": [2993.2719987664927, 50.00274468423218], "errors": [0.3037257089815947, 0.00983817518556984],
          "units": ["", ""], "x_unit": "K", "y_unit": "Ω", "chi2": 0.9241347794395911, "chi2_red": 0.0486386726,
          "n": 21, "dof": 19, "weighted": 0, "held": [], "derived": [], "by": "agent",
          "stored": "2026-12-22T09:15:39", "spec": {"model": "R0/(1+x/T0)", "x": "tc.T_sample", "y": "lockin.X / 1e-8"},
          "x": [10.0, 100.0, 300.0], "y": [2500.0, 1000.0, 430.0], "fit": [2495.0, 997.0, 428.0]}


def test_a_kept_fits_parameters_keep_their_errors_and_units_and_an_unweighted_one_says_its_residual_rms():
    """Okafor: export_eln after fit_run gave '| R0 | 2993 |', '| T0 | 50.00 |' and '| reduced chi-squared | 0.04864 |'
    for R0 = 2993.27 ± 0.30 Ω, T0 = 50.0027 ± 0.0098 K, an unweighted fit; Kenji's report said 'reduced chi-squared
    5.706e-13' for one in volts."""
    from labharness import fitting
    from labharness.reports.collect import Collector
    chart, table = Collector._kept_fit(dict(OKAFOR), fitting)
    rows = dict((r[0], r[1]) for r in table.rows)
    assert rows["R0"] == "2.9933 ± 0.0003 kΩ" and rows["T0"] == "50.003 ± 0.010 K", rows
    assert "reduced chi-squared" not in rows and rows["residual rms"] == "210 mΩ", rows
    assert "residual rms 210 mΩ" in chart.caption and "chi-squared" not in chart.caption
    weighted = dict(OKAFOR, weighted=1, chi2_red=1.07, units=["Ω", "K"])
    rows = dict((r[0], r[1]) for r in Collector._kept_fit(weighted, fitting)[1].rows)
    assert rows["reduced chi-squared"] == "1.07" and "residual rms" not in rows


# ------------------------------------------------------------------ R2, R1, R7: a run's device, its protection, notes

GATE = {"gates": [{"drive": "smu.V", "dielectric": "hBN", "thickness_nm": 20, "leak": "smu.I"}]}
IV = "plan: iv\nsweep: {smu.V: {from: 0, to: 1, step: 0.25}}\nmeasure: [smu.I]\n"


def test_a_run_keeps_its_devices_protection_and_the_eln_names_its_device_project_and_notes(rt):
    """Adeyemi: run_provenance and run.h5 kept 'device BLG-D7' and the guard smu.I with no limit, never 'smu.V within
    ±6 V (20 nm hBN), stops above 1 nA'; the ELN's run section never named the device. Kenji and Mei: the ELN left
    out the run's notes ('[key] Use fit avg_exp_irf…')."""
    from pathlib import Path
    from labharness import eln, protection
    rt.mount(None, {"id": "d7", "name": "BLG-D7", "protection": protection.normalize(GATE, rt.lab)})
    assert "done" in rt.run(IV)
    run = rt.pick_runs(last=1)[-1]
    kept = meta_of(rt, run)["protection"]
    assert any(line.startswith("Gate smu.V within ±6 V (20 nm hBN)") and "stops above" in line for line in kept), kept
    said = rt.run_provenance(run)
    assert "device protection while it measured: Gate smu.V within ±6 V (20 nm hBN)" in said, said
    rt.annotate(run, "use this one for Fig. 2", flag="key")
    text = Path(eln.export(rt, [run], by="Ada")["path"]).read_text(encoding="utf-8")
    assert "| Device | BLG-D7 |" in text and "| Project | General |" in text, text
    assert "| Device protection | Gate smu.V within ±6 V (20 nm hBN)" in text
    assert "## Notes on the run" in text and "- [key] use this one for Fig. 2 (" in text
