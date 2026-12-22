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
