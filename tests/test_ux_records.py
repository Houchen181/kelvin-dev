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
    rt.run("plan: gate at base\nsweep: {smu.V: {from: 0, to: 0.2, step: 0.1}}\nmeasure: [smu.I]\n")
    assert "tc.T_sample" in meta_of(rt, rt.pick_runs(last=1)[-1])["held"]   # held while the gate swept
    said = rt.run("plan: warm\nsweep: {tc.setpoint: {from: 2, to: 4, step: 1}}\nmeasure: [lockin.X]\n")
    held = meta_of(rt, rt.pick_runs(last=1)[-1])["held"]
    assert "tc.T_sample" not in held and "tc.setpoint" not in held, (said, held)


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


# ------------------------------------------------------------------ PROV, R12, R5: which approval covered a run

QUEUE_ASK = {"type": "ask", "wall": "2026-12-22T09:17:30.397", "by": "agent", "answer": "approved",
             "request": "Run the queue: 1 scan, 2 scripts and 1 step, at least ~11.4 min\n  - tc.heater_range: now off"}
SCRIPT_ASK = {"type": "ask", "wall": "2026-12-22T09:17:30.582", "by": "queue (started by agent)", "answer": "approved",
              "request": "Run script iv_sweep.py?\n  - iv_sweep.py runs with this computer's Python; with VMAX = 1.0"}


def test_a_queued_scripts_own_card_is_named_as_what_covered_it():
    """Alex: run_provenance credited 'the queue's approval, which covered it' for a queued script that had its own
    'Run script iv_sweep.py?' card, and left that card out."""
    from labharness import provenance
    meta = {"plan": "iv_sweep.py", "script": "C:/lab/iv_sweep.py", "started": "2026-12-22T09:17:30.585",
            "finished": "2026-12-22T09:17:32.639", "queue": {"item": "9b958709", "position": 1}}
    later = dict(SCRIPT_ASK, wall="2026-12-22T09:17:32.957", request=SCRIPT_ASK["request"].replace("1.0", "3.0"))
    lines = provenance._run_events(meta, {}, [QUEUE_ASK, SCRIPT_ASK, later])
    assert lines == ["09:17:30 the queue's approval, which started it: Run the queue: 1 scan, 2 scripts and 1 step, "
                     "at least ~11.4 min: approved; asked by agent",
                     "09:17:30 its own card, which covered it: Run script iv_sweep.py?: approved; asked by queue "
                     "(started by agent)"], lines
    lines = provenance._run_events(dict(meta, plan="gate", script=None), {}, [QUEUE_ASK, SCRIPT_ASK])
    assert lines == ["09:17:30 the queue's approval, which covered it: Run the queue: 1 scan, 2 scripts and 1 step, "
                     "at least ~11.4 min: approved; asked by agent"], lines


def test_approvals_say_the_cards_title_or_its_change_and_a_mount_its_device_and_protection(rt):
    """Adeyemi's day record: '09:05:33 approved (asked by agent): smu.output: now off, plan uses off, on; …' for the
    field sweep's card, and '09:04:59 Folake (portal): mount'. Sam's report listed declined cards as 'Approve drive
    change on smu?' alone. Jordan's run report left out the queue's card that covered his queued run."""
    from labharness.agent.runtime import event_line
    from labharness.reports.collect import Collector
    plan_ask = {"type": "ask", "wall": "2026-12-22T09:05:33", "by": "agent", "answer": "approved",
                "request": "Run plan field_sweep_D7_at_peak: 41 points, ~20.8 min\n  - smu.output: now off, plan uses"
                           " off, on; it applies smu.V"}
    assert event_line(plan_ask).endswith("approved (asked by agent): Run plan field_sweep_D7_at_peak: 41 points, "
                                         "~20.8 min")
    drive = {"type": "ask", "wall": "2026-12-22T09:11:08", "by": "agent", "answer": "declined",
             "request": "Approve drive change on smu?\n  - smu.output off → on; it applies smu.V at 0 V (its safe "
                        "value, set first)"}
    assert event_line(drive).endswith("declined (asked by agent): smu.output off → on; it applies smu.V at 0 V (its "
                                      "safe value, set first)")
    line = Collector(rt.data_dir, rt.lab, lambda r: None, lambda: [], event_line)._line(drive)[1]
    assert line == "Approve drive change on smu? smu.output off → on: declined (asked by agent)", line
    mount = {"type": "mount", "wall": "2026-12-22T09:04:59", "by": "Folake (portal)", "device": "BLG-D7",
             "project": "General", "protection": ["Gate smu.V within ±6 V (20 nm hBN), stops above 1 nA on smu.I"]}
    assert rt.sample_event_line(mount) == ("09:04:59 Folake (portal): mounted BLG-D7 (General): Gate smu.V within "
                                           "±6 V (20 nm hBN), stops above 1 nA on smu.I")
    assert event_line(mount) == "09:04:59 Folake (portal): mount"   # where the reader may not see its project
    assert rt.queue_add(IV).startswith("added")
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(120)
    run = rt.pick_runs(last=1)[-1]
    part = rt._collector().run(run, rt.gate.log.events())
    assert any(text.startswith("Run the queue: 1 scan") for _, text in part.events), part.events


# ------------------------------------------------------------------ R4, R6: the digest and the activity view

def test_the_digest_cites_each_run_with_what_it_found_and_says_what_bore_on_safety(rt):
    """Adeyemi: digest {since: 7d} said 'BLG-D7: 2 runs (2 done)', citing none though its description promises each
    run as [run:<id>], and said nothing of auto mode switched on, a refusal or a Bring to safe."""
    from labharness import protection
    rt.mount(None, {"id": "d7", "name": "BLG-D7", "protection": protection.normalize(GATE, rt.lab)})
    for _ in range(2):
        assert "done" in rt.run(IV)
    runs = rt.pick_runs(last=2)
    rt.set_approval_mode("auto", by="Emeka")
    refused = rt.run("plan: too far\nsweep: {smu.V: {from: 0, to: 9, step: 3}}\nmeasure: [smu.I]\n")
    rt.bring_to_safe(by="Folake")
    said = rt.digest("7d")
    lines = said.splitlines()
    assert "- BLG-D7: 2 runs (2 done)" in lines, said
    for r in runs:
        assert any(line.startswith("  [run:%s] iv, done" % r) for line in lines), said
    safety = said.split("- safety and approvals:")[1]
    assert "Emeka: approvals: auto mode on" in safety and "Folake: Bring to safe" in safety, said
    assert "mounted BLG-D7" in safety and ("refused" in safety or "not run" in refused), (refused, said)


def test_the_activity_view_gives_a_ramps_steps_one_line(rt):
    """Adeyemi: 'activity since today' was 132 events, about 45 of them 'magnet.B 1.3 T → 1.4 T, 30 s (plan
    approval)', with 'Emeka turned auto mode on' near the end."""
    assert "done" in rt.run("plan: field\nsweep: {magnet.B: {from: 0, to: 0.5, step: 0.1}}\nmeasure: [lockin.X]\n")
    said = rt.activity(since="today")
    steps = [line for line in said.splitlines() if "magnet.B" in line and "→" in line]
    assert len(steps) == 1 and "magnet.B 0 T → 500 mT in 5 steps" in steps[0], said
    every = rt.activity(since="today", kinds="settings")
    assert len([line for line in every.splitlines() if "magnet.B" in line and "→" in line]) == 5, every
