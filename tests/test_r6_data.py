"""Data III (0.3.64): fits that start where the line is, say their misfit in their ±, name what the experiment
measures; each_row's warnings and results kept; the data folder's counts; complex exports; imports and time loops.

Class tests first (a matrix of resonator traces over noise, delay and span; a property of the misfit-scaled errors;
an oscillation's numbers over every experiment; the ways into an import), then journeys from round 5 (Priya, Aisha,
Erik, Jordan, Kenji, Ngozi, Haines, Lucas) and a regression test per finding, its docstring naming the persona."""
import math
import re
from datetime import datetime, timedelta

import pytest

np = pytest.importorskip("numpy")

from labharness import ScriptedApprover, datatools, export, fitting, imports, plans, rundata  # noqa: E402
from labharness.agent.runtime import LabRuntime, count_reports  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402

FR, QL = 4e9, 6000.0
LW = FR / QL


@pytest.fixture
def rt(tmp_path):
    pytest.importorskip("h5py")
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")


def ran(rt, plan):
    out = rt.run(plan)
    m = re.search(r"run (\S+) (done|aborted)", out)
    assert m, out
    return m.group(1), out


def imported(rt, path, **kw):
    out = rt.import_data(str(path), **kw)
    assert out.startswith("imported "), out
    return re.search(r" as run (\S+): ", out).group(1), out


def transmission(f, tau=40e-9, ql=QL, a=0.18):
    return a * np.exp(1j * (0.3 - 2 * math.pi * (f - FR) * tau)) / (1 + 2j * ql * (f / FR - 1))


def notch(f, tau=40e-9, qc=9000.0, phi=0.2):
    env = 0.5 * np.exp(1j * (0.7 - 2 * math.pi * (f - FR) * tau))
    return env * (1 - (QL / qc) * np.exp(1j * phi) / (1 + 2j * QL * (f / FR - 1)))


def noisy(z, sigma, seed):
    rng = np.random.default_rng(seed)
    return z + rng.normal(0, sigma, z.size) + 1j * rng.normal(0, sigma, z.size)


def values(result):
    return {p["name"]: p for p in result["params"]}


# ------------------------------------------------------------------ class: a resonator fit's start never collapses

@pytest.mark.parametrize("kind,make,amp", [("transmission_resonator", transmission, 0.18),
                                           ("resonator", notch, 0.5)])
@pytest.mark.parametrize("rel", [0.03, 0.1, 0.25])
@pytest.mark.parametrize("tau", [0.0, 40e-9, 300e-9])
@pytest.mark.parametrize("span", [6, 12])
def test_a_resonators_fit_finds_its_line_whatever_the_noise_delay_and_span(kind, make, amp, rel, tau, span):
    """The class of F129, F134, W021 (Priya): a resonator's start came from Probst's circle alone, whose delay a noisy
    trace threw 4 times off; the fit collapsed to A = 0, Ql = 1e21 on a 23 dB line. Every resonator fit now also
    starts from the line itself (its centre, its width from its area, the delay that lines its points up) and keeps
    the better: over noise up to a quarter of the line's height, delays to 300 ns and spans of 6 to 12 widths, fr and
    Ql are found."""
    f = np.linspace(FR - span * LW / 2, FR + span * LW / 2, 801)
    for seed in (1, 2):
        z = noisy(make(f, tau), rel * amp, seed)
        r = fitting.fit(fitting.s21_model(kind, True), f, z, x_unit="Hz", y_unit="")
        v = values(r)
        assert not r.get("failed"), (seed, r["failed"])
        assert abs(v["fr"]["value"] - FR) < 0.2 * LW and v["Ql"]["value"] == pytest.approx(QL, rel=0.3), (seed, v)


@pytest.mark.parametrize("kind,make", [("transmission_resonator", transmission), ("resonator", notch)])
def test_a_resonators_magnitude_alone_finds_its_line_on_a_noisy_trace(kind, make):
    """The magnitude-only models take the line's width from its area too: one noise point inside the line cut its
    half-power crossing short (a 600 kHz line read 7.5 kHz)."""
    f = np.linspace(FR - 5 * LW, FR + 5 * LW, 801)
    z = noisy(make(f), 0.03, 3)
    r = fitting.fit(fitting.s21_model(kind, False), f, np.abs(z), x_unit="Hz", y_unit="")
    assert not r.get("failed") and values(r)["Ql"]["value"] == pytest.approx(QL, rel=0.3), r.get("failed")


def test_a_start_given_is_kept_in_every_start_and_a_fit_that_misses_a_clear_line_is_never_noise():
    """W021 (Priya): her -40 dBm row, fitted from a start that collapsed, was 'not significant ... the parameters
    describe noise' though its line stood 23 dB out: a complex fit's significance never looked at its misfit. A start
    the person gives is held in every start Kelvin tries; a fit that then misses a clear line says the model doesn't
    describe the points."""
    f = np.linspace(FR - 5 * LW, FR + 5 * LW, 801)
    z = noisy(transmission(f), 0.01, 4)
    r = fitting.fit(fitting.s21_model("transmission_resonator", True), f, z, start={"Ql": 1e21, "A": 1e-6},
                    bounds={"Ql": [1e20, None]}, x_unit="Hz", y_unit="")
    said = " ".join(r["warnings"])
    assert "describe noise" not in said and "doesn't describe these points" in said, r["warnings"]


# ------------------------------------------------------------------ class: the misfit is in the ±

@pytest.mark.parametrize("seed", range(12))
def test_errors_count_residuals_that_follow_one_another_as_the_fewer_points_they_are(seed):
    """F147, Y044, Q109 (Priya): a fit's ± took every point as independent, so a model that missed the shape said Ql
    6679 ± 45 for a line 19 % wider. Residuals that run in stretches (the runs test below -4) now scale the
    covariance by (1 + r)/(1 - r), r their neighbours' correlation: with noise that follows itself (r = 0.9), the true
    value lies within three of the errors given, where the statistics alone put it many errors away."""
    rng = np.random.default_rng(100 + seed)
    x = np.linspace(0, 10, 400)
    e = np.zeros(x.size)
    for k in range(1, x.size):
        e[k] = 0.9 * e[k - 1] + rng.normal(0, 0.05)
    y = 2.0 + 0.5 * x + e
    r = fitting.fit(fitting.MODELS["linear"](), x, y)
    b = values(r)["b"]
    if r.get("error_scale"):
        assert abs(b["value"] - 0.5) < 3 * b["error"] * 1.0 + 1e-12, (b, r["error_scale"])
        assert any(fitting.MISFIT_SCALED in w for w in r["warnings"]), r["warnings"]
    else:   # (a draw whose residuals don't run in stretches: its errors as they are)
        assert not any(fitting.MISFIT_SCALED in w for w in r["warnings"])


def test_a_fit_of_the_right_model_to_white_noise_keeps_its_errors():
    """The scaling is for a misfit alone: the right model on independent noise keeps its covariance's errors."""
    scaled = 0
    for seed in range(20):
        rng = np.random.default_rng(seed)
        x = np.linspace(0, 10, 300)
        r = fitting.fit(fitting.MODELS["linear"](), x, 1 + 0.3 * x + rng.normal(0, 0.1, x.size))
        scaled += bool(r.get("error_scale"))
    assert scaled <= 1, scaled


def test_a_transmission_fit_that_misses_its_line_says_the_half_power_width_and_scales_its_errors():
    """Priya (F147, Q109): her own FWHM from |S21|² gave Ql 5410 where the fit said 6679 ± 45 and kept it. A line whose
    magnitude is wider than its phase says (the simulated VNA's, L08) now gives Ql from the half-power width beside
    the model's, the methods side by side when they disagree (with their spread in the ±, 0.3.64 round 7), and its
    errors are scaled for the residuals' runs."""
    f = np.linspace(FR - 5 * LW, FR + 5 * LW, 1001)
    wide = 1.4 * LW
    mag = 0.18 / np.sqrt(1 + (2 * (f - FR) / wide) ** 2)
    phase = 0.3 - 2 * math.pi * (f - FR) * 40e-9 - np.arctan(2 * QL * (f / FR - 1))
    z = noisy(mag * np.exp(1j * phase), 0.0015, 5)
    r = fitting.fit(fitting.s21_model("transmission_resonator", True), f, z, x_unit="Hz", y_unit="")
    half = next(d for d in r["derived"] if d["name"] == fitting.HALF_POWER)
    assert half["value"] == pytest.approx(QL / 1.4, rel=0.05), half
    said = " ".join(r["warnings"])
    assert "Ql by method:" in said and "half-power" in said and fitting.MISFIT_SCALED in said, r["warnings"]
    ql = values(r)["Ql"]
    assert r["error_scale"] > 2 and ql["error"] > 0.01 * ql["value"], (r["error_scale"], ql)   # not as if right
    text = "\n".join(fitting.fit_text(r))
    assert fitting.HALF_POWER in text


def test_a_clean_transmission_line_gives_no_half_power_warning():
    f = np.linspace(FR - 5 * LW, FR + 5 * LW, 1001)
    r = fitting.fit(fitting.s21_model("transmission_resonator", True), f, noisy(transmission(f), 0.0015, 6),
                    x_unit="Hz", y_unit="")
    half = next(d for d in r["derived"] if d["name"] == fitting.HALF_POWER)
    assert half["value"] == pytest.approx(QL, rel=0.05)
    assert not any("half-power" in w for w in r["warnings"]) and not r.get("error_scale"), r["warnings"]


# ------------------------------------------------------------------ class: an oscillation names what was measured

@pytest.mark.parametrize("kind,pi,ramsey", [("", True, False), ("rabi", True, False), ("ramsey", False, True),
                                            ("hahn_echo", False, False), ("t1", False, False),
                                            ("written_sequence", True, False), ("time_series", False, False)])
def test_an_oscillations_numbers_are_named_by_its_experiment(kind, pi, ramsey):
    """W018, F117, Y037, Q091 (Erik): a Ramsey fringe's damped cosine gave 'π time for Rabi = 245.6 ± 9.0 ns', which
    the report headlined and a student would put in the next sequence. The fit's numbers follow its experiment: a
    Rabi's (or an unknown one's) π times, a Ramsey's detuning and T2*, an echo's or a T1's period alone."""
    rng = np.random.default_rng(1)
    t = np.linspace(0, 1.5e-6, 61)
    y = 0.95 + 0.06 * np.exp(-t / 0.9e-6) * np.cos(2 * math.pi * 2.2e6 * t) + rng.normal(0, 0.005, t.size)
    r = fitting.fit(fitting.MODELS["damped_cosine"](), t, y, x_unit="s", y_unit="", kind=kind)
    names = [d["name"] for d in r["derived"]]
    assert any(n.startswith("π time") for n in names) == pi, names
    assert ("detuning (the fringe frequency)" in names and any(n.startswith("T2*") for n in names)) == ramsey, names
    assert "period" in names


def test_y037_w018_erik_a_ramsey_runs_fit_and_its_kept_fit_give_no_pi_time(rt):
    """Erik (W018, F117, Y037): fit_run damped_cosine on his Ramsey run said 'π time for Rabi (the fit's first turn) =
    245.6 ± 9.0 ns' and the custom report headlined it. The run's protocol now names the fit's numbers: the detuning
    and T2*, kept so, with no π time anywhere; the person's own word (model: rabi) still gives one."""
    run, _ = ran(rt, """
plan: ramsey
setup: { laser.emission: on, laser.shutter: open, laser.power: 2, mw.output: on, mw.power: 0, mw.frequency: 2.866e9,
         pg.protocol: ramsey, pg.running: on }
sweep: { pg.tau: {from: 0, to: 1.5e-6, points: 61} }
measure: [counter.signal, counter.reference, counter.contrast]
after: { pg.running: off }
""")
    _, text = datatools.fit_run(rt, run, "damped_cosine", y="counter.contrast", name="fringe")
    assert "π time" not in text and "detuning (the fringe frequency) = " in text and "T2* (" in text, text
    kept = next(k for k in fitting.stored(rt._run_dir(run)) if k["name"] == "fringe")
    assert not any("π" in d["name"] for d in kept["derived"]), kept["derived"]
    _, text = datatools.fit_run(rt, run, "rabi", y="counter.contrast", keep=False)
    assert "π time for Rabi" in text, text


# ------------------------------------------------------------------ each_row: warnings and a run of the rows' results

POWER_SWEEP = ("plan: s21\nsetup: {vna.rf: on, vna.f_start: 3.996e9, vna.f_stop: 4.004e9, vna.points: 801}\n"
               "sweep:\n  vna.power: {values: [-40, -30, -20]}\nmeasure: [vna.S21, vna.S21_phase]\n")


def test_f317_f330_q226_aisha_each_rows_warnings_are_said_and_its_results_are_a_run(rt):
    """Aisha (F317, F330, Q226) and Priya (F137, Q100, Y042): each_row's lines dropped each row's misfit warning,
    which derived.h5 kept, and its Ql against power was a chat line and a PNG, never an array; a Qi-vs-n figure took
    run_python and import_data. Each row's warnings now follow its line, and the rows' results are kept as a run of
    their own (computed from the sweep) that plot_runs draws and export_run writes."""
    run, _ = ran(rt, POWER_SWEEP)
    _, text = datatools.fit_run(rt, run, "transmission_resonator", y="vna.S21", phase="vna.S21_phase",
                                each_row=True, name="pwr")
    rows = [ln for ln in text.splitlines() if ln.startswith("  vna.power = ")]
    assert len(rows) == 3, text
    kept = [k for k in fitting.stored(rt._run_dir(run)) if k["name"].startswith("pwr @")]
    for k in kept:   # every warning a kept row holds is said under its line
        label = k["name"].split(" @ ", 1)[1]
        block = text.split("  %s: " % label, 1)[1].split("\n  vna.power", 1)[0]
        for w in k["warnings"]:
            if not w.startswith("not significant"):
                assert "    warning: " + w in block, (w, block)
    m = re.search(r"the rows' results kept as run (\S+) \(computed from %s: (.+?) against vna\.power" % run, text)
    assert m, text
    rows_run = m.group(1)
    assert "Ql" in m.group(2).split(", "), m.group(2)
    table = rundata.load(rt._run_dir(rows_run)).rows
    assert len(table) == len(kept) and all("Ql" in r and "Ql_err" in r for r in table), table
    meta = rundata.load(rt._run_dir(rows_run), with_rows=False).meta
    assert meta["computed"]["from_runs"] == [run], meta.get("computed")
    _, said = datatools.plot_runs(rt, [{"run": rows_run, "x": "vna.power", "y": "Ql", "errors": "Ql_err"}])
    assert "Ql" in said, said
    out = datatools.export_run(rt, rows_run, "csv")
    head = (rt._run_dir(rows_run) / "data.csv").read_text(encoding="utf-8-sig").splitlines()[0]
    assert "Ql" in head and "Ql_err" in head and "vna.power (dBm)" in head, (head, out)
    # Haines (Q231): the rows' results fitted against the outer setting, as any run's
    _, fitted = datatools.fit_run(rt, rows_run, "linear", x="vna.power", y="Ql", sigma="Ql_err", keep=False)
    assert "linear fit" in fitted, fitted
    # again: the same results are the run kept before, never a second one
    _, again = datatools.fit_run(rt, run, "transmission_resonator", y="vna.S21", phase="vna.S21_phase",
                                 each_row=True, name="pwr")
    assert "the rows' results are those of run %s" % rows_run in again, again


def test_f154_q115_priya_a_held_temperature_far_from_the_runs_own_is_said(rt):
    """Priya (F154, Q115): the tls fit took T = 20 mK while the run's own tc.T_sample read 1.6 K, without a word. A
    held temperature is now told beside the one the run read."""
    run, _ = ran(rt, POWER_SWEEP)
    src = datatools.Source(rt, run)
    said = datatools._held_against_run(rt, src, "T", 0.02)
    assert said and "T = 20 mK was given, but the run's own" in said[0], said


# ------------------------------------------------------------------ the data folder (W001, F001, Q010)

def test_w001_f001_q010_jordan_the_data_folder_counts_reports_in_every_folder(tmp_path):
    """Jordan (W001, F001, Q010): Settings said '1 run and 0 reports in this folder' with a queue report under
    reports/queues, a master report under reports/General and the run's own report.pdf. Reports are counted in
    every folder, one each whatever its formats, never a master's older versions in history/."""
    data = tmp_path / "data"
    for p in ("reports/General/General_master.pdf", "reports/General/General_master.pptx",
              "reports/General/history/2026-12-24_master.pdf", "reports/queues/Queue_of_24_Dec.pdf",
              "reports/queues/Queue_of_24_Dec.pptx", "reports/General/index.csv", "runs/20261224-1-iv/report.pdf",
              "runs/20261224-1-iv/report.pptx", "runs/20261224-1-iv/run.h5", "runs/20261224-2-iv/run.h5"):
        (data / p).parent.mkdir(parents=True, exist_ok=True)
        (data / p).write_bytes(b"x")
    assert count_reports(data) == 3


def test_the_settings_summary_counts_a_queue_report_and_a_runs_own(rt):
    run, _ = ran(rt, "plan: iv\nsweep:\n  smu.V: {from: 0, to: 1, points: 3}\nmeasure: [smu.I]\n")
    q = rt.data_dir / "reports" / "queues"
    q.mkdir(parents=True, exist_ok=True)
    (q / "Queue.pdf").write_bytes(b"%PDF")
    s = rt.data_summary()
    own = 1 if (rt._run_dir(run) / "report.pdf").exists() else 0
    assert s["runs"] == 1 and s["reports"] == 1 + own, s


# ------------------------------------------------------------------ exports: a magnitude and its phase together

def test_f323_q219_aisha_a_trace_and_its_phase_export_as_one_complex_quantity(rt):
    """Aisha (F323, Q219): S21 exported as vna.S21.csv and vna.S21_phase.csv, to be joined by hand. A trace with its
    phase is one CSV now: frequency, the magnitude, the phase and the complex value's real and imaginary parts; the
    Excel file one sheet; Touchstone pairs them alike."""
    run, _ = ran(rt, "plan: s21\nsetup: {vna.rf: on}\nsweep:\n  vna.power: {values: [-30, -20]}\n"
                     "measure: [vna.S21, vna.S21_phase]\n")
    folder = rt._run_dir(run)
    for p in folder.glob("*.csv"):
        p.unlink()
    datatools.export_run(rt, run, "csv")
    assert sorted(p.name for p in folder.glob("*.csv")) == ["data.csv", "vna.S21.csv"]
    lines = (folder / "vna.S21.csv").read_text(encoding="utf-8-sig").splitlines()
    assert lines[0] == "i,vna.power (dBm),x (Hz),vna.S21 (dB),vna.S21_phase (deg),Re vna.S21,Im vna.S21", lines[0]
    cells = [float(c) for c in lines[1].split(",")]
    z = 10 ** (cells[3] / 20) * np.exp(1j * np.deg2rad(cells[4]))
    assert cells[5] == pytest.approx(z.real, rel=1e-9, abs=1e-15) and cells[6] == pytest.approx(z.imag, rel=1e-9,
                                                                                                abs=1e-15)
    rows = rundata.load(folder).rows
    assert len(lines) - 1 == sum(len(r["vna.S21"]) for r in rows)
    path, _ = export.write_xlsx(folder)
    import zipfile
    with zipfile.ZipFile(path) as zf:
        book = zf.read("xl/workbook.xml").decode("utf-8")
    assert "vna.S21" in book and "vna.S21_phase" not in book, book


def test_a_trace_without_its_phase_exports_as_before(rt):
    run, _ = ran(rt, "plan: s21m\nmeasure: [vna.S21]\n")
    datatools.export_run(rt, run, "csv")
    head = (rt._run_dir(run) / "vna.S21.csv").read_text(encoding="utf-8-sig").splitlines()[0]
    assert head == "i,x (Hz),vna.S21 (dB)", head


# ------------------------------------------------------------------ imports: units after _, rename, notes, R(T)

@pytest.mark.parametrize("header,name,unit", [
    ("delay_ps", "delay", "ps"), ("delay_fs", "delay", "fs"), ("power_nW", "power", "nW"), ("field_nT", "field", "nT"),
    ("f_THz", "f", "THz"), ("delay_ns", "delay", "ns"), ("temp_PT", "temp_PT", ""), ("Vg_min", "Vg_min", ""),
    ("X_V", "X_V", "V"), ("R_s", "R_s", ""), ("lockin_X_V", "lockin_X", "V"), ("V_pp", "V_pp", "")])
def test_a_headers_unit_after_an_underscore_is_read_with_its_si_prefix(header, name, unit):
    """Kenji (F157, F164, Y049, Q117, F181, Q130): delay_ps imported '(no unit)': the header table had ns but no ps,
    fs, nW or pW, so his pump-probe delay was no time and its decay went unseen. Any SI prefix a lab writes is read now;
    a name's last word, or a symbol's index, stays the name's. A lock-in's X_V is in V and keeps its name, x_v (as X
    it would be the column x, an expression's x values): it imported with no unit (Kenji, F014, 0.3.64)."""
    assert imports.split_unit(header) == (name, unit)


def test_f157_f181_kenji_a_pump_probe_import_with_delay_ps_is_in_ps_and_read_as_a_decay(rt, tmp_path):
    """Kenji (F157, F181): '216 points of delay_ps (no unit)', its assessment 'varies non-monotonically'."""
    t = np.linspace(-2, 30, 81)
    y = np.where(t < 0, 0.0, 1e-4 * np.exp(-t / 6.0)) + np.random.default_rng(2).normal(0, 2e-6, t.size)
    p = tmp_path / "pp_GaAs_scan1.csv"
    p.write_text("delay_ps,X_V\n" + "".join("%.4f,%.6e\n" % (a, b) for a, b in zip(t, y)), encoding="utf-8")
    run, out = imported(rt, p)
    assert "delay (ps)" in out or "points of delay (ps)" in out or "delay in ps" in out, out
    cols = rt._columns(rundata.load(rt._run_dir(run), with_rows=False))
    axis = (cols.get("axes") or [{}])[0]
    assert axis.get("key") == "delay" and axis.get("unit") == "ps", cols


def _two_labs(tmp_path):
    a = tmp_path / "labB_S7_RT_cooldown.csv"
    b = tmp_path / "usLab_S7_warmup_log.csv"
    a.write_text("T (K),R (Ohm)\n" + "".join("%g,%g\n" % (300 - 10 * k, 100 - k) for k in range(25)), encoding="utf-8")
    b.write_text("timestamp,sample_temp,resistance\n" + "".join(
        "%d,%g,%g\n" % (60 * k, 50 + 10 * k, 60 + k) for k in range(20)), encoding="utf-8")
    return a, b


@pytest.mark.parametrize("old", ["sample_temp", "usLab_S7_warmup_log.sample_temp", "uslab_s7_warmup_log.sample_temp"])
def test_f226_f230_y067_ngozi_pair_on_takes_a_name_rename_gives(tmp_path, old):
    """Ngozi (F226, F230, Y067, Q165): pair_on 'temperature' with rename {'sample_temp': 'temperature'} was refused
    ('has no column temperature'): rename ran after the pairing. A rename to pair_on's name is applied to its file
    first, by the column's own name or its file's."""
    a, b = _two_labs(tmp_path)
    t = imports.assemble([imports.read(a), imports.read(b)], rename={old: "temperature"}, pair_on="temperature")
    assert t.x_key == "temperature" and t.paired_on == "temperature", (t.x_key, t.paired_on)
    assert any(k.endswith("resistance") for k in t.columns), list(t.columns)
    assert "temperature" in t.renamed.values(), t.renamed


def test_f226_ngozi_the_import_of_two_labs_files_pairs_on_the_renamed_column(rt, tmp_path):
    a, b = _two_labs(tmp_path)
    out = rt.import_data("%s;%s" % (a, b), pair_on="temperature", rename={"sample_temp": "temperature"})
    assert out.startswith("imported "), out
    assert "paired on temperature" in out, out


def test_f214_f223_q162_ngozi_notes_in_a_folder_are_not_imported_as_data(rt, tmp_path):
    """Ngozi (F214, F223, Q162): TRUTH.txt, three lines of prose beside her logs, became a run of its own with a date
    in its words for a clock. A text of words, no table, is left out of a folder's import, said; named alone it is
    still read."""
    folder = tmp_path / "legacy"
    folder.mkdir()
    rows = ["Date,Time,T (K),R (Ohm)"]
    start = datetime(2019, 3, 14, 23, 10)
    for k in range(30):
        ts = start + timedelta(minutes=k)
        rows.append("%s,%s,%.3f,%.4f" % (ts.strftime("%Y-%m-%d"), ts.strftime("%H:%M:%S"), 60 - 2 * k, 3100 / (
            1 + (60 - 2 * k) / 45.0)))
    (folder / "cryolog.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    (folder / "TRUTH.txt").write_text(
        "file1 cryolog: R = 3100.0/(1+T/45.0) + N(0,0.5); 2019-03-14 23:10:00 .. +116 min, 60->2 K\n"
        "file2 european: R = 3050.0/(1+T/48.0) + N(0,0.8); 2019-03-05 23:40:00, 30 s steps, 2->50 K\n"
        "file3 US: R = 2700.0*(1+0.02*B_T^2) + N(0,0.6); 2019-03-04 23:50:00, 15 s steps, -5..5 T\n", encoding="utf-8")
    out = rt.import_data(str(folder))
    assert "TRUTH.txt (notes in words, not a table" in out, out
    assert re.findall(r"^imported (\S+) as run", out, re.M) == ["cryolog.csv"], out
    assert imports.notes_only(folder / "TRUTH.txt") and not imports.notes_only(folder / "cryolog.csv")


@pytest.mark.parametrize("kind,quantity", [("R(T)", "temperature"), ("R(B)", "magnetic_field"),
                                           ("magnetoresistance", "magnetic_field"), ("R(t)", ""), ("", ""),
                                           ("time series", "")])
def test_an_analysis_types_x_is_the_quantity_it_names(kind, quantity):
    assert imports.typed_x(kind) == quantity


def test_f218_q156_ngozi_an_r_of_t_import_takes_the_temperature_as_x(rt, tmp_path):
    """Ngozi (F218, Q156): analysis {type: R(T)} with no x asked 'which column is x?' of temperature and the measured
    voltage u, both moving one way through the clock. The type says which: the temperature."""
    rows = ["Uhrzeit (s),Temperature (K),U (V),R (Ohm)"]
    for k in range(40):
        temp = 300 - 7 * k
        r = 100 + 0.5 * temp
        rows.append("%d,%g,%g,%g" % (10 * k, temp, r * 1e-3, r))
    p = tmp_path / "B7-b.csv"
    p.write_text("\n".join(rows) + "\n", encoding="utf-8")
    run, out = imported(rt, p, analysis={"type": "R(T)"})
    assert "which column is x" not in out and "as analysis type R(T) says" in out, out
    cols = rt._columns(rundata.load(rt._run_dir(run), with_rows=False))
    assert cols["axes"][0]["key"] == "temperature", cols["axes"]


# ------------------------------------------------------------------ a time loop's every and for take units

@pytest.mark.parametrize("spec,every,last", [({"every": 1, "for": "15s"}, 1.0, 15.0),
                                             ({"every": "500 ms", "for": "2 s"}, 0.5, 2.0),
                                             ({"every": "10 s", "for": "1 min"}, 10.0, 60.0),
                                             ({"every": 2, "for": 10}, 2.0, 10.0)])
def test_f021_q018_jordan_a_time_loops_every_and_for_take_their_units(spec, every, last):
    """Jordan (F021, F026, Q018): for: 15s was refused with the loop's whole form ('time: use {every: seconds, for:
    seconds}...') while a sweep's to: '5 V' was taken. A time loop's fields take a time with its unit."""
    p = plans.load_plan({"plan": "t", "time": spec, "measure": ["smu.I"]})
    axis = next(a for a in p.axes if a.kind == "time")
    assert axis.every == every and axis.values[-1] == pytest.approx(last), axis.values


@pytest.mark.parametrize("spec,said", [({"every": 1, "for": "15 V"}, "time.for: must be"),
                                       ({"every": "fast", "for": 10}, "time.every: must be"),
                                       ({"every": 1}, "time: use {every")])
def test_a_time_loops_bad_field_is_named(spec, said):
    with pytest.raises(plans.PlanError) as e:
        plans.load_plan({"plan": "t", "time": spec, "measure": ["smu.I"]})
    assert said in str(e.value), str(e.value)


# ------------------------------------------------------------------ smaller findings

def test_f337_haines_a_run_named_beside_values_given_is_their_source(rt):
    """Prof. Haines (F337): fit_run with run_id and x_values ignored the run without a word: the values were 'from
    values given' and their provenance 'from no run named'. The run named is where they came from (from_runs), said."""
    run, _ = ran(rt, "plan: iv\nsweep:\n  smu.V: {from: 0, to: 1, points: 3}\nmeasure: [smu.I]\n")
    _, text = datatools.fit_run(rt, run, "R0/(1 + x/T0)", x="T", y="R", x_values=[10, 20, 40, 80, 160],
                                y_values=[8333.3, 7142.9, 5555.6, 3846.2, 2380.9], x_unit="K", y_unit="Ohm",
                                start={"R0": 1e4, "T0": 50})
    assert "the values are taken as that run's results (from_runs)" in text, text
    assert "computed from %s" % run in text or "(computed from %s" % run in text, text


def test_f341_q234_haines_an_expression_that_reads_other_columns_gives_its_parameters_units(rt, tmp_path):
    """Prof. Haines (F341, Q234): a model that read another column (tc.T_sample) gave no parameter a unit ('bg =
    999.97 ± 0.39', 'T0 = 49.988 ± 0.034') where one in x alone gave 'bg = 968.47 ± 0.72 Ω'. The columns it reads
    count by their units, the x column by its own name too."""
    rng = np.random.default_rng(3)
    b = np.linspace(-2, 2, 41)
    temp = np.linspace(2, 10, 41)
    r = 1000 * (1 + 0.05 * b ** 2) + 3.0 * temp + rng.normal(0, 0.2, b.size)
    p = tmp_path / "mr.csv"
    p.write_text("B (T),T (K),R (Ohm)\n" + "".join("%g,%g,%g\n" % v for v in zip(b, temp, r)), encoding="utf-8")
    run, _ = imported(rt, p, x="b")
    _, text = datatools.fit_run(rt, run, 'R0*(1 + a*b**2) + k*col("temperature")', x="b", y="r", keep=False,
                                start={"R0": 1000, "a": 0.05, "k": 3})
    assert re.search(r"R0 = [\d.]+ ± [\d.]+ kΩ|R0 = [\d.]+ ± [\d.]+ Ω", text), text
    assert re.search(r"k = [\d.]+ ± [\d.]+ Ω/K", text), text


def test_f289_lucas_a_numbers_unit_refusal_names_unit(rt):
    """Lucas (F289): shot-noise weights sqrt(counter.rate * 0.5) / 0.5 were refused with advice to say assume_unit;
    unit(0.5, "s") carries the seconds through, and the refusal names it now."""
    notes = []
    with pytest.raises(datatools.ToolError) as e:
        datatools.in_unit(np.ones(3), "√counts/√s", "counts/s", "sigma", notes)
    assert 'unit(0.5, "s")' in str(e.value) and "assume_unit" in str(e.value), str(e.value)
