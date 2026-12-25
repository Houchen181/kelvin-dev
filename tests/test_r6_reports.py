"""0.3.64, Reports III: what heads a report is true and told in context. Class tests first (a kept or accepted result
the run's own analysis contradicts; which of a kept fit's numbers heads, by the run's recipe; runs at different
conditions told against the condition; when an import was measured; next steps for people; the digest's trips
first), then the writer x case matrix and round 5's journeys, then a regression test per finding (each docstring
names its persona)."""
import itertools
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from labharness.reports import result as R
from labharness.reports.chart import Table

Q = ["Quantity", "Value"]


# ------------------------------------------------------------------ helpers

def pdf_text(path):
    from test_r5_reports import pdf_text as text
    return text(path)


def pptx_text(path):
    from test_r5_reports import pptx_slides
    return "\n".join(pptx_slides(path))


def flat(text):
    return " ".join(str(text).split())


def lab(tmp_path, answers=80):
    pytest.importorskip("numpy")
    pytest.importorskip("h5py")
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * answers), tmp_path / "data")


def ran(rt, plan):
    """A plan run, its id from the reply that made it."""
    out = rt.run(plan)
    m = re.search(r"run (\d{8}-\d{6}-[\w.-]+) (done|stopped)", out)
    assert m, out
    return m.group(1)


def report_of(rt, out, kind="pdf"):
    m = re.search(r"report: (\S+\.%s)" % kind, out)
    assert m, out
    return rt.report_path(m.group(1))


def table(title, rows, numbers=None, **kw):
    t = Table(Q, [list(r) for r in rows], title, **kw)
    t.numbers = list(numbers) if numbers is not None else []
    return t


def line_fit(name="dbl", x1=2.8638e9, err=4.3e5, warnings=(), model="double_lorentzian", y="counter.contrast",
             params=None, values=None, errors=None, units=None):
    """A fit kept with a run (fitting.stored's shape): a doublet's lines at x1 and x1 + 14 MHz by default."""
    params = params or ["y0", "A1", "x1", "w1", "A2", "x2", "w2"]
    values = values or [0.994, -0.086, x1, 1.78e7, -0.069, x1 + 1.42e7, 1.45e7]
    errors = errors or [0.0025, 0.0036, err, 1.4e6, 0.004, err, 1.4e6]
    units = units or ["", "", "Hz", "Hz", "", "Hz", "Hz"]
    return {"name": name, "model": model, "params": params, "values": values, "errors": errors, "units": units,
            "held": [], "derived": [], "warnings": list(warnings), "spec": {"x": "mw.frequency", "y": y},
            "x_unit": "Hz", "y_unit": "", "n": 61, "by": "agent", "stored": "2026-12-24T02:48:30", "chi2_red": 1.0}


DIP = {"name": "line centre", "value": 2.86982e9, "error": 3.2e5, "unit": "Hz", "source": "auto",
       "reading": "counter.contrast", "result": "center", "text": "2.86982 ± 0.00032 GHz"}


def dip_table(center=2.86982e9, err=3.2e5):
    return table("counter.contrast vs mw.frequency (dip)", [["center", "%.5f ± %.5f GHz" % (center / 1e9, err / 1e9)],
                                                             ["FWHM", "41 ± 4 MHz"]],
                 [(center, err, "Hz"), (4.1e7, 4e6, "Hz")], key="counter.contrast", x="mw.frequency")


# ------------------------------------------------------------------ class 1: a kept fit the run's analysis contradicts

def test_a_kept_fit_the_runs_own_analysis_contradicts_never_heads_and_every_writer_flags_it():
    """The matrix (the kept fit's line: the analysis' line, 1 combined error off, 20 off; of the analysis' reading or
    another; of the map's row the analysis headed or another; with an error or none): a kept fit heads unless its
    line lies beyond CONTRADICTS combined errors of the analysis' own line centre of the same reading (and row); one
    contradicted never heads, its caveat is carried (RunResult.caveats), and nothing says it as the run's result."""
    from labharness.reports.collect import kept_table
    for off, reading, row, err in itertools.product((0.0, 1.0, 20.0), ("counter.contrast", "counter.signal"),
                                                     ("", "other"), (4.3e5, None)):
        x1 = DIP["value"] + off * 5.4e5   # 5.4e5: the two errors combined
        f = line_fit(x1=x1, err=err if err else 0.0, y=reading,
                     values=[0.994, -0.086, x1, 1.78e7, -0.069, x1 + 9e9, 1.45e7])
        f["errors"] = [e if err else None for e in f["errors"]]
        if row:
            f["name"] = "dbl @ smu.V = 1 V"
        hint = dict(DIP, group="smu.V = 0 V") if row else DIP
        res = R.build([kept_table(f, "cw_odmr"), dip_table()], hint=hint)
        contradicted = off > R.CONTRADICTS and reading == "counter.contrast" and not row
        case = (off, reading, row, err)
        assert (res.headline.source == "auto") == contradicted, (case, res.headline)
        assert bool(res.disputed) == contradicted, (case, res.disputed)
        if contradicted:
            assert all(f.source != "kept" for f in res.heads), case
            assert any("disagrees with the run's own analysis (line centre 2.86982" in c for c in res.caveats), case
            assert "x1" not in res.key_result() and not res.told.startswith("Kept fit"), case
            back = R.RunResult.from_dict(res.to_dict())   # the run's record keeps it (derived.h5: result)
            assert back.caveats == res.caveats


def test_an_accept_that_stands_is_the_runs_words_whatever_heads():
    """The matrix (flag none, check, bad; the accepted result a number or a curve with none; its issues the replaced
    model's or none): where an accept stands, the key result and the Result paragraph are its words, the automatic
    analysis said after as before the accept, never as the run's result; the replaced model's excursion is no caveat."""
    auto = "R_xx does not depend on magnet.B: 3.26 ± 0.19 kΩ (fluctuations 332.4 Ω rms, about the mean)."
    chosen = "R_xx varies non-monotonically: max 3.453 kΩ at magnet.B = 1 T, min 2.877 kΩ at magnet.B = 0 T."
    excursion = "R_xx: one excursion to 2.877 kΩ at magnet.B = 0 T (1148× the typical spread)"
    for flag, numbered, issues in itertools.product(("", "check", "bad"), (True, False), ([], [excursion])):
        rows = [["maximum", "3.45 kΩ"], ["minimum", "2.88 kΩ"]]
        acc = table("R_xx vs magnet.B (%s), the accepted fit" % ("quadratic" if numbered else "structured"), rows,
                    [(3453.0, 2.0, "Ω"), (2877.0, 2.0, "Ω")] if numbered else [None, None], key="lockin.X")
        res = R.build([acc], flag=flag, issues=issues, used=["lockin"], assessment=auto, chosen=chosen)
        case = (flag, numbered, issues)
        assert "does not depend" not in res.key_result(), (case, res.key_result())
        assert res.told.startswith(chosen) and "Before it was accepted, the automatic analysis said: " + auto in \
            res.told, (case, res.told)
        assert excursion not in res.caveats, (case, res.caveats)
        if flag:   # no number heads: the accept's words are its key result
            assert res.key_result().startswith("flagged %s: R_xx varies non-monotonically" % flag), res.key_result()
        else:      # its own number heads
            assert res.headline is not None and res.headline.source == "accepted", (case, res.headline)
    plain = R.build([dip_table()], assessment=auto, chosen=chosen)   # no accept stands: the automatic words
    assert plain.told == auto and plain.said == auto


# ------------------------------------------------------------------ class 4: which number of a kept fit heads

def test_a_kept_fits_lead_is_the_number_the_runs_recipe_heads_with_where_its_own_says_nothing_or_another_experiments():
    """The matrix of recipe x fit: an expression on a gate sweep heads with its x0 as the peak centre (never its first
    parameter, a background; a Dirac point only on a sample recorded as a Dirac material: analysis._headline); a
    damped cosine on a Ramsey with its frequency as the detuning (never 'π time for Rabi'); on a Rabi with its π time;
    a transmission fit with its Qi (its own derived); an expression where the run says no experiment with its first
    parameter; a saturation expression with its Isat, named as the saturation count rate."""
    from labharness.reports.collect import kept_lead, kept_table
    expr = {"name": "global_T", "model": "expression", "params": ["bg", "A", "x0", "w", "T0"],
            "values": [999.6, 9000.0, 1.4999, 1.6, 50.0], "errors": [0.4, 3.0, 0.0001, 0.001, 0.2],
            "units": ["Ω", "Ω", "V", "V", "K"], "held": [], "derived": [], "spec": {"x": "smu.V", "y": "R_xx"}}
    cosine = {"name": "ramsey_gauss", "model": "damped_cosine", "params": ["y0", "A", "f", "phi", "tau", "n"],
              "values": [0.95, 0.045, 2.49e6, -0.7, 9.5e-7, 2.0], "errors": [0.002, 0.003, 7e4, 0.1, 1e-7, 0.0],
              "units": ["", "", "Hz", "rad", "s", ""], "held": ["n"],
              "derived": [{"name": "period", "value": 4.0e-7, "unit": "s"},
                          {"name": "π time for Rabi (the fit's first turn)", "value": 2.46e-7, "unit": "s"}],
              "spec": {"x": "pg.tau", "y": "counter.contrast"}}
    sat = dict(expr, name="saturation_poisson", params=["Isat", "Psat", "k"], values=[4e5, 2.0, 10.0],
               errors=[1e3, 0.02, 5.0], units=["counts/s", "mW", ""])
    trans = dict(expr, name="t", model="transmission_resonator", params=["fr", "Ql", "A", "alpha", "tau"],
                 values=[4e9, 6600.0, 0.18, 0.3, 3.9e-8], errors=[5e3, 50.0, 0.01, 0.01, 1e-9],
                 derived=[{"name": "Qi (internal)", "value": 22000.0, "error": 2000.0, "unit": ""}])
    cases = [(expr, "gate_sweep", "x0", "peak centre (x0)"), (cosine, "ramsey", "f", "detuning (f)"),
             (cosine, "rabi", "π time for Rabi (the fit's first turn)", None), (trans, "resonator", "Qi (internal)",
                                                                                 None),
             (expr, "generic", "bg", None), (expr, "", "bg", None),
             (sat, "saturation", "Isat", "saturation count rate (Isat)")]
    for f, recipe, lead, shown in cases:
        assert kept_lead(f, recipe) == lead, (recipe, kept_lead(f, recipe))
        t = kept_table(f, recipe)
        assert t.lead == (shown or lead), (recipe, t.lead)
        assert any(r[0] == t.lead for r in t.rows), (recipe, t.rows)
        res = R.build([t])
        assert res.headline is not None and res.headline.name == t.lead, (recipe, res.headline)


# ------------------------------------------------------------------ class 2: runs at different conditions

def runpart(plan, run_id, state, plan_text="", heads=(), at="2026-12-24T03:00:00", nxt=""):
    from labharness.reports.model import RunPart
    p = RunPart(run_id=run_id, plan=plan, status="done", when="Dec 24 2026, 03:00", duration="9 s", points="7",
                operator="agent", plan_text=plan_text, used=["lockin", "magnet", "tc", "smu"])
    p.state, p.at, p.next = dict(state), at, nxt
    p.result = R.build(list(heads), run_id=run_id, plan=plan)
    return p


MR = "plan: MR\nsetup: {tc.setpoint: %g}\nsweep: {magnet.B: {from: 0, to: 2, step: 0.5}}\nmeasure: [lockin.X]\n"


def quad(name, value, unit="%", reading="lockin.X"):
    return table("%s vs magnet.B (quadratic)" % reading, [[name, "%g %s" % (value, unit)]], [(value, None, unit)],
                 key=reading, x="magnet.B")


def test_key_numbers_never_set_one_result_at_different_points_side_by_side_nor_a_runs_value_twice():
    """The matrix of runs' results (one result at one point in each; at 2 T in one and ±1 T in another; a kept fit's
    tau beside the automatic tau of the same run): key numbers tile one result at one point only, each run's value of
    a result once, labelled by the fit a person kept where one gives it."""
    two = runpart("MR_2K", "r1", {}, MR % 2, [quad("change at magnet.B = 2 T", 79.9)])
    one = runpart("MR_4K", "r2", {}, MR % 4, [quad("change at magnet.B = ±1 T", 20.0)])
    neg = runpart("MR_8K", "r3", {}, MR % 8, [quad("change at magnet.B = -2 T", 79.9)])
    tiles = R.key_numbers([(p.plan, p.result) for p in (two, one)])
    assert len([t for t in tiles if "change at" in t[1]]) == 1, tiles
    tiles = R.key_numbers([(p.plan, p.result) for p in (two, neg)])   # ±2 T: one point, both runs
    assert any("MR_2K, MR_8K" in w for _, w in tiles), tiles
    from labharness.reports.collect import kept_table
    kept = kept_table({"name": "avg3_exp_irf", "model": "exp_irf", "params": ["y0", "A", "tau", "t0", "irf"],
                       "values": [0.0, 2e-4, 6.23e-12, 3e-13, 4e-13], "errors": [1e-6, 1e-6, 4e-14, 1e-14, 1e-14],
                       "units": ["V", "V", "s", "s", "s"], "held": [], "derived": [],
                       "spec": {"x": "delay", "y": "(scan1 + scan2 + scan3) / 3"}})
    auto = table("scan1 vs delay (exp_irf)", [["tau", "6.21 ± 0.06 ps"]], [(6.21e-12, 6e-14, "s")], key="scan1",
                 x="delay")
    res = R.build([kept, auto])
    tiles = R.key_numbers([("pp", res)])
    taus = [t for t in tiles if t[1].startswith("tau")]
    assert len(taus) == 1 and "kept fit “avg3_exp_irf”" in taus[0][1], tiles


def test_runs_that_differ_by_a_condition_are_told_against_it_wherever_runs_are_set_beside_each_other(tmp_path):
    """The writers that set runs' results beside each other (the runs report's Across runs, the device report's
    Trends): runs of one measurement at 2 K and 8 K are told against the temperature, never as repeats over time; a
    script's queue params tell its runs apart before a setting an earlier script left (differing)."""
    rt = lab(tmp_path)
    rt.mount(None, {"id": "TF7", "name": "TF7", "material": "film"})
    plan = ("plan: MR_T\nsetup: {tc.heater_range: medium, tc.setpoint: %g, smu.output: on, smu.V: 0, "
            "lockin.amplitude: 0.1, magnet.rate: 0.5}\nsweep: {magnet.B: {from: -1, to: 1, step: 0.5}}\nsettle: 0.6\n"
            "measure: [lockin.X, tc.T_sample]\nafter: {magnet.B: 0, smu.output: off}\n")
    runs = [ran(rt, plan % 2), ran(rt, plan % 8)]
    out = rt.make_report(kind="device", device="TF7")
    text = flat(pdf_text(report_of(rt, out)))
    trends = text.split("Trends", 1)[1].split("Ranges explored", 1)[0]
    assert "against setpoint" in trends and "not as repeats over time" in trends, trends[:1500]
    assert "time since" not in trends and "a change of" not in trends, trends[:1500]
    runs_pdf = flat(pdf_text(report_of(rt, rt.make_report(runs=runs, title="T"))))
    assert "Across runs" in runs_pdf and "setpoint" in runs_pdf.split("Across runs", 1)[1][:400], runs_pdf[:3000]


def test_a_scripts_queue_params_tell_its_runs_apart():
    """Alex (F239): two runs of iv_quick.py with VMAX 1 and 2 (and NPTS 21 and 41, written after it, as queue params)
    and a compliance an earlier script had left at 1 nA and 1 µA: told apart by VMAX, the first param written."""
    script = "plan: iv_quick.py\nscript: iv_quick.py\nparams: {VMAX: %g, NPTS: %d}\n"

    def state(v, n, c, shown):
        return {"smu.compliance_I": (c, shown, "A", True, 0.0), "VMAX": (float(v), "%g" % v, "", True, 0.0),
                "NPTS": (float(n), "%d" % n, "", True, 0.0)}
    a = runpart("iv_quick.py", "r1", state(1, 21, 1e-9, "1 nA"), script % (1, 21))
    b = runpart("iv_quick.py", "r2", state(2, 41, 1e-6, "1 µA"), script % (2, 41))
    a.used = b.used = ["smu"]
    assert R.differing([a, b]) == "VMAX"
    assert R.tell_apart([a, b]) == {"r1": "VMAX 1", "r2": "VMAX 2"}


# ------------------------------------------------------------------ class 3: when an import was measured

def test_when_measured_is_one_rule_for_every_writer():
    """The matrix (measured here; imported with a date in its file; imported with none): when_measured gives the
    start, the file's date, or none; when_said never gives an import's own time as its measurement's."""
    from labharness.reports.collect import when_measured, when_said
    here = {"started": "2026-12-24T02:54:39", "finished": "2026-12-24T02:57:00"}
    dated = {"started": "2026-12-24T02:56:00", "imported": True, "measured_at": "2026-12-17T14:02:00"}
    blind = {"started": "2026-12-24T02:56:00", "imported": True}
    assert when_measured(here) == here["started"] and when_said(here).startswith("Dec 24 2026, 02:54")
    assert when_measured(dated) == dated["measured_at"] and when_said(dated).startswith("Dec 17 2026, 14:02")
    assert when_measured(blind) == "" and when_said(blind) == "not known (imported Dec 24 2026, 02:56)"


def import_blind(rt, tmp_path, name="pp_dec17"):
    """An import whose file says no date (Kenji's pp_dec17_units)."""
    f = tmp_path / ("%s.csv" % name)
    f.write_text("delay_ps,scan1\n" + "\n".join("%g,%g" % (t, 5e-6 * 2.718281828 ** (-t / 20)) for t in range(0, 80, 2)),
                 encoding="utf-8")
    out = rt.import_data(str(f), name=name)
    return re.search(r"as run (\d{8}-\d{6}-[\w.-]+)", out).group(1)


def test_w031_an_imports_unknown_measurement_time_is_said_as_unknown_in_every_writer(tmp_path):
    """Kenji (W031): his runs table said 'pp_dec17_units  Measured Dec 24 2026, 02:56', the import's time, of data
    measured on Dec 17; the import itself had said 'measured: unknown'. The runs report (its table and the run's
    section), its slides, the ELN and the report's header say not known, never the import time as its date."""
    from labharness import eln
    rt = lab(tmp_path)
    run = import_blind(rt, tmp_path)
    part = rt._collector().run(run, [])
    assert part.when.startswith("not known (imported ") and part.at == "", (part.when, part.at)
    text = flat(pdf_text(report_of(rt, rt.make_report(runs=[run], title="old"))))
    assert "not known (imported" in text, text[:2000]
    head = text.split("Key result", 1)[0]
    assert "1 run" in head and not re.search(r"1 run, \w{3} \d+ \d{4}", head), head[:600]
    slides = pptx_text(report_of(rt, rt.make_report(runs=[run], title="old", fmt="pptx"), "pptx"))
    assert "not known" in slides, slides[:2000]
    md = Path(eln.export(rt, [run])["path"]).read_text(encoding="utf-8")
    assert "not known (imported" in md, md[:2000]


# ------------------------------------------------------------------ next steps for people; the digest

def test_whats_next_is_said_for_people_and_is_each_measurements_latest():
    """for_people: no tool call survives; latest_steps: each measurement's latest run's step, none a story answered."""
    steps = ["Fits kept: “a”, “b”. Make the one that describes the data the run's result (analyze_run with its name "
             "as the model and accept: true), or compare them on a figure (plot_runs with fit).",
             "Two fits differ; fit them (fit_run).", "The fit “x” is the run's result (accepted); set it beside other "
             "runs (plot_runs) or cite it in a notebook entry."]
    for s in steps:
        said = R.for_people(s)
        assert not re.search(r"analyze_run|fit_run|plot_runs|accept: true|\(\s*\)", said), said
        assert said.endswith(".") and "  " not in said, said
    plan = "plan: gate_sweep\nsweep: {smu.V: {from: 0, to: %d, step: 0.5}}\nmeasure: [lockin.X]\n"
    quick = SimpleNamespace(plan="gate_sweep_quick", plan_text=plan % 2, next="Widen the sweep range to capture the "
                            "whole feature.", run_id="r1", at="2026-12-24T01:00:00", device="")
    wide = SimpleNamespace(plan="gate_sweep_wide", plan_text=plan % 4, next="Well resolved; step finer.", run_id="r2",
                           at="2026-12-24T02:00:00", device="")
    assert R.latest_steps([quick, wide]) == [("gate_sweep_wide", "Well resolved; step finer.")]


def test_the_digest_lists_trips_alarms_and_hands_on_first_and_never_cuts_them_for_refusals(tmp_path):
    """The matrix of a day's record (the trip early or late, refusals beyond DIGEST_VITAL or not): every trip and alarm
    is listed, before any refusal, whatever the refusals' count."""
    from labharness.agent.runtime import DIGEST_VITAL
    for late, many in itertools.product((False, True), (False, True)):
        rt = lab(tmp_path / ("%d%d" % (late, many)))
        log = rt.gate.log

        def trip():
            log.write("trip", by="agent", target="smu.V", at=12.05, guard="smu.I", reading=1.001e-8,
                      message="smu.V tripped at 12.05 V: |smu.I| = 10.01 nA > 1 nA; back to 0 V; output off")
            log.write("alarm", by="monitor", text="interlock: magnet.B needs tc.T_sample < 10")
        if not late:
            trip()
        for n in range(DIGEST_VITAL + 5 if many else 3):
            log.write("command", by="agent", method="set", target="smu.V", action="refused", value=20.0 + n,
                      message="set smu.V %d V -> refused: above its limit 15 V" % (20 + n))
        if late:
            trip()
        safety = rt.digest("1d").split("- safety and approvals:")[1]
        assert "tripped at 12.05 V" in safety and "interlock: magnet.B" in safety, ((late, many), safety[:1500])
        assert safety.index("tripped at 12.05 V") < safety.index("refused"), ((late, many), safety[:1500])


# ------------------------------------------------------------------ the writer x case matrix: round 5's journeys

HI = ("plan: cw_odmr_hipower\nsetup:\n  laser.shutter: open\n  laser.emission: on\n  laser.power: 1\n  mw.power: 5\n"
      "  mw.output: on\n  pg.protocol: cw\n  pg.running: on\n  counter.integration: 1\nsweep:\n"
      "  mw.frequency: {from: 2.84e9, to: 2.90e9, points: 61}\nsettle: 0.05\n"
      "measure: [counter.signal, counter.reference, counter.contrast]\nafter:\n  mw.output: off\n  pg.running: off\n"
      "  laser.emission: off\n  laser.shutter: closed\n")


def test_w015_f107_f110_y033_q085_a_doublet_kept_on_one_saturated_dip_heads_no_writer(tmp_path):
    """Erik (W015, F107, F110, Y033, Q085): a double Lorentzian kept on his power-broadened single dip headed his
    runs report as '2.8633 ± 0.0005 GHz x1, cw_odmr_hipower', while the same report's section said the run's dip was at
    2.8703 GHz. The writer matrix (the scan report, a runs report whole and in two pages, its slides, the ELN, the
    device report's index, the digest, the chat's key result): the line centre heads, the doublet's x1 never does, and
    each writer that carries a run's caveats says the kept fit disagrees. Since 0.3.64's claims the run's own analysis
    gives the saturated dip no single centre ("two unresolved lines, or one power-broadened"), so there is no centre
    for the doublet to contradict: no number heads, the doublet's x1 still never does, and every writer leads with the
    analysis' words."""
    from labharness import datatools, eln
    rt = lab(tmp_path)
    rt.mount(None, {"id": "NV1", "name": "NV-1", "material": "diamond"})
    run = ran(rt, HI)
    datatools.fit_run(rt, run, "double_lorentzian", x="mw.frequency", y="counter.contrast", name="dbl")
    res = R.of_run(rt._run_dir(run), rt.lab)
    assert res.headline is None and not res.disputed, (res.headline, res.disputed)
    centre, key = "two unresolved lines, or one power-broadened", res.key_result()
    assert centre in key, key
    rt.write_scan_report(run, "both")
    writers = {"scan.pdf": pdf_text(rt._run_dir(run) / "report.pdf"),
               "scan.pptx": pptx_text(rt._run_dir(run) / "report.pptx"),
               "runs.pdf": pdf_text(report_of(rt, rt.make_report(runs=[run], title="NV"))),
               "runs.pdf 2 pages": pdf_text(report_of(rt, rt.make_report(runs=[run], title="NV", pages=2))),
               "runs.pptx": pptx_text(report_of(rt, rt.make_report(runs=[run], title="NV", fmt="pptx"), "pptx")),
               "eln": Path(eln.export(rt, [run])["path"]).read_text(encoding="utf-8")}
    for name, text in writers.items():
        text = flat(text)
        assert centre in text, (name, text[:1500])
        assert not re.search(r"x1,|x1 2\.86\d+ ± [\d.]+ GHz,", text.split("Issue")[0]), (name, text[:1500])
    index = flat(pdf_text(report_of(rt, rt.make_report(kind="device", device="NV-1"))))
    assert key[:60] in index and "x1 2.86" not in index.split("Scan index")[-1], index[-1500:]   # its cell: 70 chars
    assert centre in rt._cited_result({"run_id": run}), rt._cited_result({"run_id": run})
    said = rt.analyze(run)
    assert re.search(r"key result: [^\n]*%s" % centre, said), said


def test_w050_f265_hanas_accept_of_a_curve_the_automatic_analysis_called_flat(tmp_path):
    """Hana (W050, F265): analyze_run R_xx, quadratic, accept on three fields replied 'assessment: R_xx varies
    non-monotonically: max 3.453 kΩ ... key result: R_xx does not depend on magnet.B', and the device report's index
    kept the 'no dependence'. The chat's key result, the scan report's Result and the device report's index say the
    accept's words."""
    rt = lab(tmp_path)
    rt.mount(None, {"id": "TF7", "name": "TF7", "material": "film"})
    run = ran(rt, "plan: MR_2K\nsetup: {smu.output: on, lockin.amplitude: 0.1, magnet.rate: 0.5}\nsweep: {magnet.B: "
                  "{values: [-1, 0, 1]}}\nsettle: 0.3\nmeasure: [lockin.X]\nafter: {magnet.B: 0, smu.output: off}\n")
    out = rt.analyze(run, column="lockin.X", model="quadratic", accept=True)
    assert "kept as the run's fit" in out, out
    said = re.search(r"assessment: (.*)", out).group(1)
    res = R.of_run(rt._run_dir(run), rt.lab)
    first = said.split(". ")[0].rstrip(".")
    key = res.key_result()
    assert res.chosen and (first[:30] in key or res.headline is not None and res.headline.source == "accepted"), \
        (key, said)
    assert "does not depend" not in key, key
    assert "key result: " + key in out, out
    rt.write_scan_report(run, "pdf")
    result = flat(pdf_text(rt._run_dir(run) / "report.pdf").split("\nResult\n", 1)[1])
    assert result.startswith(flat(res.chosen)[:40]), result[:400]


def test_w051_f278_hanas_2k_and_8k_runs_are_no_drift_over_time(tmp_path):
    """Hana (W051, F278): her device report's Trends said 'R_xx minimum: 2.87811 kΩ, then 2.5801 kΩ; a change of
    -298.0 Ω (2 scans)', plotted against the time since 3:08: one run was at 2 K, the other at 8 K."""
    from labharness.reports import kinds
    rt = lab(tmp_path)
    plan = ("plan: TF7_MR\nsetup: {tc.heater_range: medium, tc.setpoint: %g, smu.output: on, lockin.amplitude: 0.1, "
            "magnet.rate: 0.5}\nsweep: {magnet.B: {from: -1, to: 1, step: 0.5}}\nsettle: 0.6\n"
            "measure: [lockin.X, tc.T_sample]\nafter: {magnet.B: 0, smu.output: off}\n")
    runs = [ran(rt, plan % 2), ran(rt, plan % 8)]
    ds = [kinds.digest(rt._run_dir(r), rt.lab) for r in runs]
    charts, lines = kinds._trends(ds)
    assert lines and all("against setpoint" in line and "a change of" not in line for line in lines), lines
    assert charts and all(c.x_key == "tc.setpoint" for c in charts), [c.x_key for c in charts]


def test_f161_f166_y051_q124_kenjis_two_taus_of_one_run_head_once(tmp_path):
    """Kenji (F161, F166, Y051, Q124): his report headed '6.23 ± 0.04 ps tau, GaAs_pp_dec20_units  6.21 ± 0.06 ps tau,
    GaAs_pp_dec20_units', his kept average's tau and the automatic analysis' scan 1, said apart by nothing."""
    from labharness import datatools
    from labharness.reports.pdf import key_numbers
    rt = lab(tmp_path)
    f = tmp_path / "pp3.csv"
    f.write_text("delay_ps,scan1,scan2,scan3\n" + "\n".join(
        "%g,%g,%g,%g" % (t, 5e-6 * 2.718281828 ** (-t / 20) * (1 + 0.01 * ((k * 7) % 5 - 2)),
                         5e-6 * 2.718281828 ** (-t / 21) * (1 + 0.01 * ((k * 3) % 5 - 2)),
                         5e-6 * 2.718281828 ** (-t / 19) * (1 + 0.01 * ((k * 11) % 5 - 2)))
        for k, t in enumerate(range(0, 150, 2))), encoding="utf-8")
    run = re.search(r"as run (\d{8}-\d{6}-[\w.-]+)", rt.import_data(str(f), name="pp3")).group(1)
    datatools.fit_run(rt, run, "exponential", x="delay_ps", y="(scan1 + scan2 + scan3) / 3 * 1000000",
                      name="avg3_exp", assume_unit=True)
    part = rt._collector().run(run, [])
    res = R.run_result(part)
    tiles = key_numbers([part])
    taus = [w for _, w in tiles if re.match(r"(tau|1/e|time constant|decay time)", w)]
    assert taus and len(set(taus)) == len(taus), tiles   # never two said alike
    if res.headline.source == "kept":   # a clean kept fit heads: the run's one tau, said as the kept fit's
        assert len(taus) == 1 and "kept fit “avg3_exp”" in taus[0], tiles
    else:   # it warns: the scans' own, each said by its scan, the kept fit's never beside them
        assert all(re.search(r"\(scan\d\)", w) for w in taus), tiles


def test_f173_q136_a_shortened_report_keeps_the_accepted_fits_plot(tmp_path):
    """Kenji (F173, Q136): in his two-page report the one plot kept for his run was scan 1's automatic fit (tau 8.3
    ps), not the averaged fit he had accepted (8.02 ps)."""
    from labharness import datatools
    rt = lab(tmp_path)
    f = tmp_path / "pp4.csv"
    f.write_text("delay_ps,scan1,scan2\n" + "\n".join(
        "%g,%g,%g" % (t, 5e-6 * 2.718281828 ** (-t / 20), 5e-6 * 2.718281828 ** (-t / 22)) for t in range(0, 150, 2)),
        encoding="utf-8")
    run = re.search(r"as run (\d{8}-\d{6}-[\w.-]+)", rt.import_data(str(f), name="pp4")).group(1)
    datatools.fit_run(rt, run, "exponential", x="delay_ps", y="(scan1 + scan2) / 2 * 1000000", name="avg",
                      assume_unit=True)
    assert "kept as the run's fit" in rt.analyze(run, model="avg", accept=True)
    part = rt._collector().run(run, [])
    assert part.charts[0].title.startswith("Kept fit “avg”"), [c.title for c in part.charts]


# ------------------------------------------------------------------ a regression test per finding

def test_f335_f340_y092_haines_expression_fit_heads_with_its_dirac_point_never_its_background():
    """Prof. Haines (F335, F340, Y092): gate_vs_T's report headed '999.6 ± 0.4 bg, kept fit global_T', the background
    of his expression fit; its x0 is the gate sweep's Dirac point."""
    from labharness.reports.collect import kept_table
    f = {"name": "global_T", "model": "expression", "params": ["bg", "A", "x0", "w", "T0"],
         "values": [999.6, 9000.0, 1.4999, 1.6, 50.0], "errors": [0.4, 3.0, 0.0002, 0.001, 0.2],
         "units": ["Ω", "Ω", "V", "V", "K"], "held": [], "derived": [], "spec": {"x": "smu.V", "y": "R_xx"}}
    hint = {"name": "Dirac point", "value": 1.49965, "error": 0.00015, "unit": "V", "source": "auto",
            "reading": "R_xx", "result": "center", "group": "tc.setpoint = 2 K"}
    res = R.build([kept_table(f, "gate_sweep")], hint=hint)
    # the recipe's name for the peak (a Dirac point only on a sample recorded as a Dirac material: W066)
    assert res.headline.name == "peak centre (x0)" and "bg" not in res.key_result(), res.key_result()


def test_f127_q093_eriks_ramsey_heads_with_its_detuning_and_his_cw_doublet_not_at_all():
    """Erik (F127, Q093): his custom report headed '2.8660 ± 0.0004 GHz x1, cw_odmr_fine' (the CW doublet the run's
    analysis contradicts) and '246 ± 9 ns π time for Rabi' of his Ramsey."""
    from labharness.reports.collect import kept_table
    cosine = {"name": "ramsey_gauss", "model": "damped_cosine", "params": ["y0", "A", "f", "phi", "tau", "n"],
              "values": [0.95, 0.045, 2.49e6, -0.7, 9.5e-7, 2.0], "errors": [0.002, 0.003, 7e4, 0.1, 1e-7, 0.0],
              "units": ["", "", "Hz", "rad", "s", ""], "held": ["n"],
              "derived": [{"name": "π time for Rabi (the fit's first turn)", "value": 2.46e-7, "error": 9e-9,
                           "unit": "s"}], "spec": {"x": "pg.tau", "y": "counter.contrast"}}
    ramsey = R.build([kept_table(cosine, "ramsey")])
    assert ramsey.headline.name == "detuning (f)" and "π time" not in ramsey.key_result(), ramsey.key_result()
    cw = R.build([kept_table(line_fit(x1=2.86604e9), "cw_odmr"), dip_table()], hint=DIP)
    assert cw.headline.name == "center" and cw.disputed, (cw.headline, cw.disputed)


def test_f138_f132_y043_q102_f146_a_phase_rows_edge_never_questions_a_power_sweeps_line():
    """Priya (F138, F132, Y043, Q102, F146): her power sweep, flagged key, headed nothing: 'vna.S21_phase (vna.power =
    -40 dBm): the peak reaches the edge' questioned every vna.S21 number, and a row's 'possible peak' at -80 dBm her
    -40 dBm fit."""
    from labharness.reports.chart import questioned
    edge = "vna.S21_phase (vna.power = -40 dBm): the peak reaches the edge of the sweep; widen the range"
    row = "vna.S21 (P = -80): a possible peak at frequency = 4.000025 GHz: average longer"
    assert not questioned([edge], ["vna"], ["vna.S21"])
    assert not questioned([row], ["vna"], ["vna.S21"], "P = -40") and questioned([row], ["vna"], ["vna.S21"], "P = -80")
    assert questioned([row], ["vna"], ["vna.S21"])   # a result of no row: questioned as before
    hint = {"name": "center", "value": 4.0000007e9, "error": 1e3, "unit": "Hz", "source": "auto", "reading": "vna.S21",
            "result": "center", "group": "vna.power = -20 dBm"}
    res = R.build([], issues=[edge], used=["vna"], hint=hint, flag="key")
    assert res.headline is not None and res.headline.name == "center", res.findings


def test_f138_a_scan_reports_kept_fits_are_shown_clean_and_precise_first():
    """Priya (F138): her scan report gave the noisy -80 to -50 dBm rows' fits full tables and named the -40 to -20 dBm
    ones only."""
    from labharness.reports.collect import kept_order
    fits = [{"name": "pwr @ %d dBm" % p, "model": "transmission_resonator", "params": ["fr", "Ql"],
             "values": [4e9, 6600.0], "errors": [1e4, 50.0 * abs(p) / 10], "units": ["Hz", ""], "held": [],
             "derived": [], "warnings": []} for p in (-80, -70, -60, -50, -40, -30, -20)]
    # the newest (given first: -80 dBm) heads, as the rule says; the rest the most precise first
    assert [f["name"] for f in kept_order(fits)][:4] == ["pwr @ -80 dBm", "pwr @ -20 dBm", "pwr @ -30 dBm",
                                                         "pwr @ -40 dBm"]
    assert kept_order(fits, accepted="pwr @ -70 dBm")[:2] == [fits[1], fits[0]]


def test_f071_a_maps_table_keeps_each_rows_own_result():
    """Tomás (F071): his gate map's lockin.Y table read 'smu.V = 0 V — — — —' under the first rows' mean, noise and
    drift: those rows were parabolas."""
    from labharness.reports.collect import results_tables
    steady = [{"name": "mean", "value": "1 nV", "num": 1e-9}, {"name": "noise (rms, point to point)", "value": "1 nV"},
              {"name": "drift (slope)", "value": "1 pV/T"}]
    parabola = [{"name": "minimum", "value": "1 nV"}, {"name": "curvature", "value": "2 nV/T²"},
                {"name": "change at magnet.B = 2 T", "value": "+81 %", "num": 81.0}]
    line = [{"name": "slope", "value": "1 nV/T"}, {"name": "intercept", "value": "1 nV"}]
    series = [{"y": "lockin.Y", "x": "magnet.B", "kind": k, "group": "smu.V = %d V" % v, "results": r}
              for v, k, r in ((-3, "steady", steady), (-2, "linear", line), (0, "quadratic", parabola),
                              (3, "quadratic", parabola))]
    t = results_tables({"series": series})[0]
    for row in t.rows:
        assert any(c not in ("—", "") for c in row[1:]), (t.header, t.rows)
    assert "mean" in t.header and any(h.startswith("change at") for h in t.header), t.header


def test_f097_q026_the_master_reports_problems_say_what_is_wrong(tmp_path):
    """Prof. Adeyemi (F097): her master report listed 'lockin.X (1 scan) / lockin.Y (1 scan)' with no word of what was
    wrong, and 'Next (gate_sweep_quick): Widen the sweep range' after the wide sweep that did it."""
    from labharness.reports import kinds
    d = SimpleNamespace(started="2026-12-24T03:00:00", plan="g", status="done", reason="", ok=True, when="Dec 24 2026",
                        outcome=lambda: SimpleNamespace(caveats=["lockin.X: the peak reaches the edge of the sweep"]))
    bullets = kinds._problems([d]).bullets
    assert bullets == ["lockin.X: the peak reaches the edge of the sweep (1 scan)"], bullets


def test_f231_y068_q168_reports_and_the_eln_say_next_steps_without_tool_calls(tmp_path):
    """Dr. Okafor (F231, Y068, Q168): her report's What's next and her ELN's Next read 'Make the one that describes the
    data the run's result (analyze_run with its model and accept: true), or compare them on a figure (plot_runs with
    fit)'."""
    from labharness import datatools, eln
    rt = lab(tmp_path)
    run = ran(rt, "plan: gate\nsetup: {lockin.amplitude: 0.1, smu.output: on}\nsweep: {smu.V: {from: -3, to: 3, "
                  "step: 0.5}}\nsettle: 0.6\nmeasure: [lockin.X]\nafter: {smu.V: 0, smu.output: off}\n")
    datatools.fit_run(rt, run, "lorentzian", x="smu.V", y="lockin.X", name="lor")
    datatools.fit_run(rt, run, "gaussian", x="smu.V", y="lockin.X", name="gau")
    step = R.of_run(rt._run_dir(run), rt.lab).next   # the chat's keeps the tools; people's words say it all the same
    texts = {"pdf": pdf_text(report_of(rt, rt.make_report(runs=[run], title="RT"))),
             "pptx": pptx_text(report_of(rt, rt.make_report(runs=[run], title="RT", fmt="pptx"), "pptx")),
             "eln": Path(eln.export(rt, [run])["path"]).read_text(encoding="utf-8")}
    for name, text in texts.items():
        assert not re.search(r"analyze_run|plot_runs|fit_run|accept: true", text), (name, text[-2000:])
        said = re.split(r"[^\x20-\x7e]", flat(R.for_people(step)))[0][:30]   # as far as the PDF's fonts show it
        assert said and said in flat(text), (name, step, text[-2000:])


def test_f267_a_device_report_with_pages_and_a_summary_makes_its_runs_report_beside_it(tmp_path):
    """Hana (F267): make_report kind device with pages 2 and a summary for the visiting group wrote the 4-page device
    report; the summary appeared nowhere."""
    rt = lab(tmp_path)
    rt.mount(None, {"id": "TF7", "name": "TF7 (visitor film)", "material": "film"})
    ran(rt, "plan: R\nsetup: {smu.output: on, lockin.amplitude: 0.1}\ntime: {every: 0.5, for: 2}\n"
            "measure: [lockin.X]\nafter: {smu.output: off}\n")
    out = rt.make_report(kind="device", device="TF7 (visitor film)", pages=2, summary="Two pages for the visitors.")
    assert "with the summary and length asked" in out, out
    custom = [m for m in re.findall(r"report: (\S+\.pdf)", out) if m.startswith("custom/")]
    text = flat(pdf_text(rt.report_path(custom[0])))
    assert "Two pages for the visitors." in text and "page 3 of" not in text, text[:400]


def test_f235_a_selection_with_imports_is_never_called_imported_as_a_whole(tmp_path):
    """Dr. Okafor (F235): a report of three imports and one run measured here was headed 'Virtual Lab, imported'."""
    rt = lab(tmp_path)
    here = ran(rt, "plan: R\nsetup: {smu.output: on}\ntime: {every: 0.5, for: 1}\nmeasure: [smu.I]\n"
                   "after: {smu.output: off}\n")
    old = import_blind(rt, tmp_path, "old_RT")
    text = flat(pdf_text(report_of(rt, rt.make_report(runs=[here, old], title="RT"))))
    assert "1 imported run" in text and "Lab, imported" not in text, text[:600]


def test_f101_q073_the_conditions_strip_says_the_excitation_measured_with():
    """Prof. Adeyemi (F101, Q073): her slides said 'held tc.T_sample 1.6 K, smu.V 1.5 V' but never the 100 mV lock-in
    excitation; a compliance or a rate is still no condition."""
    held = {"tc.T_sample": "1.6 K", "smu.V": "1.5 V", "lockin.amplitude": "100 mV", "smu.compliance_I": "1 µA",
            "magnet.rate": "0.2 T/min"}
    assert R.conditions_held(held, ["lockin.X", "tc.T_sample"]) == ["tc.T_sample 1.6 K", "smu.V 1.5 V",
                                                                    "lockin.amplitude 100 mV"]
    assert R.conditions_held(held, ["smu.I"]) == ["tc.T_sample 1.6 K", "smu.V 1.5 V"]


def test_f066_q046_a_t_series_whats_next_never_asks_for_the_second_parameter_it_swept():
    """Tomás (F066, Q046): his queue report's What's next said 'see how its curvature changes with a second parameter'
    of a series that stepped the temperature."""
    step = "The response is quadratic in magnet.B; next, see how its curvature changes with a second parameter."
    runs = [SimpleNamespace(plan="MR_%dK" % t, plan_text=MR % t, next=step, run_id="r%d" % t,
                            at="2026-12-24T0%d:00:00" % t, device="") for t in (2, 4)]
    story = SimpleNamespace(runs=["r2", "r4"])
    assert R.latest_steps(runs, [story]) == [] and R.latest_steps(runs) == [("MR_4K", step)]


# ------------------------------------------------------------------ the review of Reports III

RAMSEY = ("plan: ramsey\nsetup: {laser.emission: on, laser.shutter: open, laser.power: 2, mw.output: on, mw.power: 0, "
          "mw.frequency: 2.866e9, pg.protocol: ramsey, pg.running: on}\nsweep: {pg.tau: {from: 0, to: 1.5e-6, "
          "points: 61}}\nmeasure: [counter.signal, counter.reference, counter.contrast]\nafter: {pg.running: off}\n")


def test_review_an_accepted_kept_fit_heads_with_the_number_and_name_its_kept_table_gave(tmp_path):
    """Review: the accept path chose a kept fit's lead without the run's recipe. Erik's Ramsey headed 'detuning (f)
    2.49 ± 0.07 MHz' until he accepted the damped cosine, then 'π time for Rabi (the fit's first turn) 246 ± 9 ns';
    Prof. Haines's accepted expression fit would head with its background 'bg', a cw doublet with a bare 'x1'. Accepted,
    a kept fit heads with the number and the words its kept table led with (collect.kept_named)."""
    rt = lab(tmp_path)   # NumPy and h5py first: CI's core job has neither
    from labharness import datatools, fitting
    from labharness.agent.runtime import LabRuntime
    expr = {"name": "global_T", "model": "expression", "params": ["bg", "A", "x0", "w", "T0"],
            "values": [999.6, 9000.0, 1.4999, 1.6, 50.0], "errors": [0.4, 3.0, 0.0001, 0.001, 0.2],
            "units": ["Ω", "Ω", "V", "V", "K"], "held": [], "derived": [], "warnings": [],
            "spec": {"x": "smu.V", "y": "R_xx"}}
    assert LabRuntime._fit_as_series(expr, fitting, "gate_sweep")["results"][0]["name"] == "peak centre (x0)"
    dbl = LabRuntime._fit_as_series(line_fit(), fitting, "cw_odmr")
    assert dbl["results"][0]["name"] == "lower line centre (x1)", dbl["results"][0]
    run = ran(rt, RAMSEY)
    datatools.fit_run(rt, run, "damped_cosine", x="pg.tau", y="counter.contrast", name="rg")
    kept = R.of_run(rt._run_dir(run), rt.lab).headline
    assert (kept.name, kept.source) == ("detuning (f)", "kept"), kept
    assert "kept as the run's fit" in rt.analyze(run, model="rg", accept=True)
    res = R.of_run(rt._run_dir(run), rt.lab)
    assert (res.headline.name, res.headline.source, res.headline.text) == ("detuning (f)", "accepted", kept.text), \
        res.headline
    assert res.key_result().startswith("detuning (f) ") and "π time" not in res.told.split("Before it was")[0], \
        res.told


def test_review_one_tau_a_run_whatever_the_recipe_calls_the_kept_fits():
    """Review: a kept fit's lead named by its run's recipe ('decay time (tau)') was no longer the tau the run's accepted
    1/e scale gives, so Kenji's two taus of one run headed again; an accept of the kept fit after the 1/e scale no
    longer superseded it (chart.one_result: one rule for both)."""
    from labharness.reports.collect import kept_table, standing
    acc = table("scan1 vs delay_ps (exponential), the accepted fit", [["1/e over", "20.1 ± 0.1 ps"]],
                [(20.1e-12, 1e-13, "s")], key="scan1", x="delay_ps")
    fit = {"name": "avg3_exp_irf", "model": "exp_irf", "params": ["y0", "A", "tau", "t0", "irf"],
           "values": [0.0, 2e-4, 6.23e-12, 3e-13, 4e-13], "errors": [1e-6, 1e-6, 4e-14, 1e-14, 1e-14],
           "units": ["V", "V", "s", "s", "s"], "held": [], "derived": [], "warnings": [],
           "spec": {"x": "delay_ps", "y": "(scan1 + scan2 + scan3) / 3"}}
    kept = kept_table(fit, "pump_probe")
    assert kept.lead == "decay time (tau)", kept.lead
    res = R.build([acc, kept])
    assert [f.name for f in res.heads] == ["1/e over"], res.heads
    assert any(f.fit == "avg3_exp_irf" and f.why.startswith("another fit of") for f in res.findings), res.findings
    first = {"y": "scan1", "x": "delay_ps", "results": [{"name": "1/e over", "num": 2.01e-11}],
             "fit": {"model": "exponential"}, "accepted": {"at": "2026-12-24T01:00:00"}}
    later = {"y": "(scan1 + scan2 + scan3) / 3", "x": "delay_ps", "results": [{"name": "decay time (tau)"}],
             "fit": {"model": "exp_irf", "name": "avg3_exp_irf"}, "accepted": {"at": "2026-12-24T02:00:00"}}
    got = standing({"series": [first, later]})["series"]
    assert "superseded" in got[0] and "accepted" in got[1], got


def digest_of(run_id, plan, started, tables=(), status="done", nxt="", plan_text="", state=None, reason=""):
    from labharness.reports import kinds
    res = R.build(list(tables), status=status, run_id=run_id, plan=plan, step=nxt, ended=reason)
    return kinds.Digest(run_id, plan, status, started, "", "9", "agent", reason, "p1", "P", "D7", "D7", "", nxt,
                        tables=list(tables), result=res, plan_text=plan_text, state=dict(state or {}),
                        used=["lockin", "smu"])


def test_review_the_master_reports_next_keeps_a_tripped_runs_step():
    """Review: the master report's Next took finished runs' steps only, so a measurement whose latest run tripped said
    its earlier run's 'work within it' and never 'check the device' (the runs report, its slides and the master report
    say What's next alike: every run's)."""
    from labharness.reports import kinds
    plan = "plan: %s\nsweep: {smu.V: {from: %d, to: %d, step: 0.5}}\nmeasure: [smu.I]\n"
    quick = digest_of("r1", "gate_quick", "2026-12-24T01:00:00", plan_text=plan % ("gate_quick", 0, 2),
                      nxt="smu.I is linear over this range: work within it.")
    push = digest_of("r2", "gate_push", "2026-12-24T02:00:00", status="aborted", plan_text=plan % ("gate_push", 10, 14),
                     nxt="smu.V tripped at 12.05 V: check the device before going further.", reason="tripped")
    doc = kinds.project_document({"name": "P"}, [quick, push], {}, {}, "lab", True)
    (open_items,) = [s for s in doc.sections if s.title == "Open questions and issues"]
    nexts = [b for b in open_items.bullets if b.startswith("Next (")]
    assert nexts == ["Next (gate_push): smu.V tripped at 12.05 V: check the device before going further."], nexts


def test_review_the_digest_lists_every_stop_but_the_one_bring_to_safe_made(tmp_path, monkeypatch):
    """Review: the digest dropped any Stop of the same person within 3 s of their Bring to safe, one pressed a second
    before it and one written in the same millisecond after it; Activity (provenance.together) takes only the Stop
    Bring to safe made as it began, and the digest now asks it which."""
    from labharness import eventlog
    rt = lab(tmp_path)
    rt.auto_report = "off"
    monkeypatch.setattr(eventlog, "_now", lambda: "2026-12-24T10:00:00.000")
    rt.stop("human (portal)")
    monkeypatch.setattr(eventlog, "_now", lambda: "2026-12-24T10:00:01.000")
    rt.bring_to_safe(by="human (portal)")
    monkeypatch.setattr(eventlog, "_now", lambda: "2026-12-24T10:05:00.000")
    rt.bring_to_safe(by="human (portal)")
    rt.stop("human (portal)")
    monkeypatch.undo()
    stops = [e for e in rt.gate.log.events() if e.get("type") == "stop"]
    assert len(stops) == 4, stops   # the person's two, and each Bring to safe's own
    said = rt.digest("30d")
    then = said.split("then, in the record's order:", 1)[-1]
    assert re.search(r"12-24 10:00:00 .*Stop", then) and re.search(r"12-24 10:05:00 .*Stop", then), said
    assert len(re.findall(r"Stop", then)) == 2, said
    rt.close_instruments(5)


def peak(center, err=3e-5):
    return table("lockin.X vs smu.V (peak)", [["center", "%.5f ± %.5f V" % (center, err)]], [(center, err, "V")],
                 key="lockin.X", x="smu.V")


def test_review_repeats_a_setting_left_by_another_run_tells_apart_are_followed_over_time():
    """Review: two repeats of dirac_sweep, a noise check's lock-in sensitivity left between them, were told 'against
    sensitivity' in the device report's Trends, their drift over time never shown. Runs are told against what they
    differ by only where it is a temperature, a field or what each run's own plan set (result.told_against); the
    setting still tells them apart in their titles."""
    from labharness.reports import kinds
    gate = "plan: dirac_sweep\nsetup: {lockin.amplitude: 0.1%s}\nsweep: {smu.V: {from: -3, to: 3, step: 0.25}}\n" \
           "measure: [lockin.X]\n"
    for own in (False, True):
        ds = [digest_of("r%d" % k, "dirac_sweep", "2026-12-24T0%d:00:00" % (k + 1), [peak(c)],
                        plan_text=gate % (", lockin.sensitivity: %g" % s if own else ""),
                        state={"lockin.sensitivity": (s, "%g V" % s, "V", True, 0.0)})
              for k, (c, s) in enumerate(((1.50006, 1.0), (1.49999, 0.1)))]
        assert R.tell_apart(ds) == {"r0": "sensitivity 1 V", "r1": "sensitivity 0.1 V"}, own
        _, lines = kinds._trends(ds)
        if own:   # the person's plans set it: a series against it
            assert R.told_against(ds) == "lockin.sensitivity" and lines and "against sensitivity" in lines[0], lines
        else:     # left by another run: repeats, over time
            assert R.told_against(ds) is None and not R.across(ds), own
            assert lines and "a change of" in lines[0] and "against" not in lines[0], lines


def test_review_find_runs_and_the_catalog_say_an_accepts_words_where_no_number_of_it_heads(tmp_path):
    """Review (Hana's W050): after her accept of a curve the automatic analysis called flat, the reply and the reports
    said 'varies non-monotonically', find_runs and query_runs still 'does not depend on magnet.B' (catalog._told went
    by a heading number alone: RunResult.retold now decides it for the chat and the catalog)."""
    rt = lab(tmp_path)
    rt.mount(None, {"id": "TF7", "name": "TF7", "material": "film"})
    run = ran(rt, "plan: MR_2K\nsetup: {smu.output: on, lockin.amplitude: 0.1, magnet.rate: 0.5}\nsweep: {magnet.B: "
                  "{values: [-1, 0, 1]}}\nsettle: 0.3\nmeasure: [lockin.X]\nafter: {magnet.B: 0, smu.output: off}\n")
    rt.analyze(run, column="lockin.X", model="quadratic", accept=True)
    res = R.of_run(rt._run_dir(run), rt.lab)
    assert res.retold and res.chosen, res
    first = flat(res.chosen)[:40]
    listed = flat(rt.find_runs(limit=5)).split("assessment: ", 1)[1]
    assert listed.startswith(first), listed[:300]
    queried = rt.query_runs("SELECT assessment FROM runs")
    assert flat(queried.split("\n", 1)[1]).strip('"').startswith(first), queried[:300]


def test_review_device_and_scan_key_numbers_tile_as_a_runs_reports():
    """Review: the device and master reports' key numbers (kinds._key_numbers) and the scan report's (RunResult.tiles)
    tiled a run's kept tau beside its automatic tau, and one result at 2 T beside another run's at ±1 T, which the runs
    report's (result.key_numbers) never did: they tile by it now."""
    from labharness.reports import kinds
    from labharness.reports.collect import kept_table
    two = R.build([quad("change at magnet.B = 2 T", 79.9)], plan="MR_2K")
    one = R.build([quad("change at magnet.B = ±1 T", 20.0)], plan="MR_4K")
    ds = [SimpleNamespace(plan="MR_2K", started="2026-12-24T01", outcome=lambda: two),
          SimpleNamespace(plan="MR_4K", started="2026-12-24T02", outcome=lambda: one)]
    tiles = kinds._key_numbers(ds)
    assert len([t for t in tiles if "change at" in t[1]]) == 1, tiles
    kept = kept_table({"name": "avg3_exp_irf", "model": "exp_irf", "params": ["y0", "A", "tau", "t0", "irf"],
                       "values": [0.0, 2e-4, 6.23e-12, 3e-13, 4e-13], "errors": [1e-6, 1e-6, 4e-14, 1e-14, 1e-14],
                       "units": ["V", "V", "s", "s", "s"], "held": [], "derived": [],
                       "spec": {"x": "delay", "y": "(scan1 + scan2 + scan3) / 3"}})
    auto = table("scan1 vs delay (exp_irf)", [["tau", "6.21 ± 0.06 ps"]], [(6.21e-12, 6e-14, "s")], key="scan1",
                 x="delay")
    res = R.build([kept, auto])
    for tiles in (kinds._key_numbers([SimpleNamespace(plan="pp", started="2026-12-24T01", outcome=lambda: res)]),
                  res.tiles()):
        taus = [t for t in tiles if t[1].startswith("tau")]
        assert len(taus) == 1 and "avg3_exp_irf" in taus[0][1], tiles


def test_review_an_accept_kept_before_its_words_says_what_its_analysis_said_of_it(tmp_path):
    """Review (Hana's own 0.3.62 record): an accept made before Kelvin kept its words (accepted_said) read 'Accepted as
    the run's result: maximum 3.45 kΩ, R_xx (structured fit)', one extremum of a curve as the result she accepted. It
    says what the accepted series' analysis said of it (its summary)."""
    from labharness import rundata
    rt = lab(tmp_path)
    run = ran(rt, "plan: MR_2K\nsetup: {smu.output: on, lockin.amplitude: 0.1, magnet.rate: 0.5}\nsweep: {magnet.B: "
                  "{values: [-1, 0, 1]}}\nsettle: 0.3\nmeasure: [lockin.X]\nafter: {magnet.B: 0, smu.output: off}\n")
    rt.analyze(run, column="lockin.X", model="quadratic", accept=True)
    folder = rt._run_dir(run)
    a = dict(rundata.load(folder, with_rows=False).analysis)
    a.pop("accepted_said")   # as 0.3.62 kept it
    rundata.set_analysis(folder, a)
    (took,) = [s for s in a["series"] if isinstance(s.get("accepted"), dict)]
    res = R.of_run(folder, rt.lab)
    assert res.chosen.startswith(str(took["summary"]).split(":")[0]) and "Accepted as the run's result" not in \
        res.told, (res.chosen, took["summary"])
    assert "does not depend" not in res.key_result(), res.key_result()


def test_review_an_accepted_result_the_runs_analysis_contradicted_is_flagged_beside_it(tmp_path):
    """Review (class 1, accepted): Erik's double Lorentzian, accepted on his one saturated dip, headed as 'x1 2.8633 ±
    0.0005 GHz' with no caveat; nothing was left to set it against once the accept replaced the analysis' headline.
    The accept keeps the headline it replaced (headline_before); the accepted result still heads, named by its recipe,
    and every writer that carries caveats says the analysis had found otherwise."""
    from labharness import datatools
    hint = dict(DIP, source="accepted", name="lower line centre (x1)", value=2.8638e9, error=4.3e5)
    acc = table("counter.contrast vs mw.frequency (double_lorentzian), the accepted fit",
                [["lower line centre (x1)", "2.8638 ± 0.0004 GHz"]], [(2.8638e9, 4.3e5, "Hz")], key="counter.contrast",
                x="mw.frequency")
    for before, flagged in ((DIP, True), (dict(DIP, value=2.86385e9), False), (None, False)):
        res = R.build([acc], hint=hint, before=before, accepted_fit="dbl")
        assert res.headline.source == "accepted", res.headline
        said = [c for c in res.caveats if "found before it was accepted" in c]
        assert bool(said) == flagged, (before, res.caveats)
    # the run itself: since 0.3.64's claims its analysis gives the saturated dip no single centre (two lines fit
    # better than one), so nothing it found contradicts the accepted doublet and nothing is claimed found before it;
    # the accept is the run's result, said with its recipe's name, the analysis' two lines beside it, no centre heads
    rt = lab(tmp_path)
    run = ran(rt, HI)
    datatools.fit_run(rt, run, "double_lorentzian", x="mw.frequency", y="counter.contrast", name="dbl")
    assert "kept as the run's fit" in rt.analyze(run, model="dbl", accept=True)
    res = R.of_run(rt._run_dir(run), rt.lab)
    assert res.headline is None or res.headline.source == "accepted", res.headline
    assert res.key_result().startswith("Accepted as the run's result: lower line centre (x1) "), res.key_result()
    assert not any("before it was accepted" in c for c in res.caveats), res.caveats
    assert any("two lines" in c and "fit better than one" in c for c in res.caveats), res.caveats


def test_review_the_newest_clean_kept_fit_heads_never_an_older_tighter_one():
    """Review: kept_order sorted clean kept fits by precision, so sat_plain (kept first, 400700 ± 500) headed over the
    person's newer sat_poisson (400300 ± 800); the rule says the newest fit kept that doesn't warn."""
    from labharness.reports.collect import kept_order, kept_table
    older = {"name": "sat_plain", "model": "expression", "params": ["Isat", "Psat"], "values": [400700.0, 2.0],
             "errors": [500.0, 0.02], "units": ["counts/s", "mW"], "held": [], "derived": [], "warnings": [],
             "spec": {"x": "laser.power", "y": "counter.rate"}, "stored": "2026-12-24T01:00:00"}
    newer = dict(older, name="sat_poisson", values=[400300.0, 2.1], errors=[800.0, 0.03], stored="2026-12-24T02:00:00")
    warned = dict(older, name="sat_warned", errors=[100.0, 0.01], warnings=["the model misses part of the shape"],
                  stored="2026-12-24T03:00:00")
    order = kept_order([warned, newer, older], None, "saturation")   # newest first, as of_run gives them
    assert [f["name"] for f in order] == ["sat_poisson", "sat_plain", "sat_warned"], [f["name"] for f in order]
    assert R.build([kept_table(f, "saturation") for f in order]).headline.fit == "sat_poisson"


def test_review_find_runs_and_the_device_index_say_an_imports_unknown_date_as_unknown(tmp_path):
    """Review: find_runs listed an import whose file gave no date at its import's time, as if measured then, with no
    word of the import, and index.csv gave only its import's time: both go by collect.when_measured now."""
    from labharness.reports import kinds
    rt = lab(tmp_path)
    run = import_blind(rt, tmp_path)
    line = rt.find_runs(limit=3).split("\n")[1]
    assert line.startswith(run) and "measured not known, imported 20" in line, line
    path = tmp_path / "index.csv"
    kinds.write_index_csv(path, [kinds.digest(rt._run_dir(run), rt.lab)])
    rows = path.read_text(encoding="utf-8").splitlines()
    assert rows[0].endswith(",measured") and rows[1].endswith(",not known"), rows


def test_review_next_steps_for_people_stay_sentences():
    """Review: for_people put 'analyse it again' where the analysis' step named a tool as what does something, so
    PDFs, slides and the ELN read 'these data: analyse it again without a model chooses the shape they show'."""
    said = R.for_people("The lorentzian model doesn't describe these data: analyze_run without a model chooses the "
                        "shape they show.")
    assert said == "The lorentzian model doesn't describe these data: an analysis without a model chooses the shape " \
                   "they show.", said
    assert R.for_people("analyze_run without a model chooses it.") == "An analysis without a model chooses it."


def test_review_f221_a_reading_steady_against_the_sweep_is_plotted_after_the_results():
    """Dr. Okafor (F221): her report spent a full panel on 'cryolog_b7a_cooldown.i does not depend on temperature: 1
    µA', the import's constant excitation, ahead of results. A reading steady against what the run swept shows
    nothing (chart.not_a_headline: no dependence): its plot ranks with those of no signal, after every result's."""
    from labharness.reports.chart import Chart, Series
    steady = table("cryolog.i vs temperature (steady)", [["mean", "1.000 ± 0.001 µA"]], [(1e-6, 1e-9, "A")],
                   key="cryolog.i", x="temperature")
    line = table("cryolog.R vs temperature (linear)", [["slope", "2.0 ± 0.1 Ω/K"]], [(2.0, 0.1, "Ω/K")],
                 key="cryolog.R", x="temperature")
    lag = table("cryolog.V vs temperature (linear)", [["slope", "1.0 ± 0.1 µV/K"]], [(1e-6, 1e-7, "V/K")],
                key="cryolog.V", x="temperature")
    res = R.build([steady, line, lag], issues=["cryolog.V: each reading lags the step before it"])
    assert res.roles["cryolog.i"] == "no signal" and res.headline.reading == "cryolog.R", (res.roles, res.headline)

    def chart(reading):
        return Chart(reading, "temperature", "K", "", [Series(reading, [0, 1], [0, 1])], reading=reading)
    order = [c.reading for c in R.chart_order([chart(k) for k in ("cryolog.i", "cryolog.V", "cryolog.R")], res)]
    assert order == ["cryolog.R", "cryolog.V", "cryolog.i"], order
    time = R.build([table("cryolog.i vs time (steady)", [["mean", "1 µA"]], [(1e-6, None, "A")], key="cryolog.i",
                          x="time")])
    assert time.roles["cryolog.i"] == "result"   # a time series may hold steady
