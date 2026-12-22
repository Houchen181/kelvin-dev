"""Data tools, imports, units in values, run lookup and tool arguments: what ten simulated researchers ran into on the
virtual lab (2026-12-22), kept fixed. A legacy log in kOhm drawn in Ω and found as a resistance; a value typed with
its unit; run.data in run_python before anything else; a tool's unknown argument said, not dropped; a chain's named
reading as a column; a chain recorded for a device that isn't mounted; an imported run dated by its file; 'last'
for every run tool; an import's notes once each; 'off' kept as the plan said it; export_run's event; a power in dBm
in a measurement chain."""
import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("h5py")

from labharness import ScriptedApprover, datatools  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402

US_LOG = "Timestamp,Temperature [K],Resistance [kOhm],Status\n" + "".join(
    "03/09/2021 11:%02d:00 PM,%.2f,%.4f,%s\n" % (45 + k, 250 - 5 * k, 2.985 / (1 + (250 - 5 * k) / 50.5),
                                                 "WARN: He level low" if k == 7 else "OK") for k in range(12))
OHM_LOG = "Date,Time,T (K),R (Ohm),Comment\n" + "".join(
    "2009-03-14,23:%02d:00,%.3f,%.2f,%s\n" % (40 + 2 * k, 300 - 20 * k, 2950 / (1 + (300 - 20 * k) / 48),
                                             "start cooldown" if k == 0 else "") for k in range(10))


@pytest.fixture
def rt(tmp_path):
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 200), tmp_path / "data")


def imported(rt, tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    out = rt.import_data(str(path))
    assert out.startswith("imported "), out
    return rt.pick_runs(last=1)[-1]


# ------------------------------------------------------------------ D8: Ohm, kOhm and Ω are one unit

def test_a_legacy_log_in_kohm_is_drawn_in_ohms_and_found_as_a_resistance(rt, tmp_path):
    """The importer keeps a header's unit as written (kOhm, Ohm), and plotting knew only Ω: "kOhm can't be shown in
    Ω", "Ohm can't be shown in kOhm", and the curves "in different units (Ohm, Ω)" when they weren't; find_runs
    quantity resistance missed the kOhm import."""
    us = imported(rt, tmp_path, "US_partner_log_B7.csv", US_LOG)
    old = imported(rt, tmp_path, "collab_2009_film_B7_RT.csv", OHM_LOG)
    r = "us_partner_log_b7.resistance"
    _, text = datatools.plot_runs(rt, [{"run": us, "x": "us_partner_log_b7.temperature", "y": r, "unit": "Ω"}])
    assert "%s (Ω)" % r in text and "y from 501.6 to 614" in text, text   # 0.5016 to 0.6140 kOhm
    _, text = datatools.plot_runs(rt, [{"run": old, "x": "collab_2009_film_b7_rt.t", "y": "collab_2009_film_b7_rt.r",
                                        "unit": "kOhm"}])
    assert "(kOhm)" in text and "y from 0.4" in text, text
    _, text = datatools.plot_runs(rt, [{"run": old, "x": "collab_2009_film_b7_rt.t", "y": "collab_2009_film_b7_rt.r"},
                                       {"run": us, "x": "us_partner_log_b7.temperature", "y": r, "unit": "Ω"}])
    assert "different units" not in text, text
    found = rt.find_runs(quantity="resistance")
    assert us in found and old in found, found
