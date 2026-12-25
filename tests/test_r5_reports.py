"""0.3.63, Reports II: the story the person decided on. Class tests first (what was reached, not planned; names from
the measurement chain; conditions and caveats on every slide and run page; cross-run stories against the condition
that differs; a headline that weighs a kept fit's quality; the digest's safety section whole; pulse timing kept with
the run), then a regression test per round-4 finding (each docstring names its persona), then round 4's journeys."""
import itertools
import json
import re
import zipfile
import zlib
from pathlib import Path

import pytest

from labharness.reports import result as R
from labharness.reports.chart import Table, result_name, result_names

Q = ["Quantity", "Value"]


# ------------------------------------------------------------------ helpers

def pdf_pages(path):
    """The text drawn on each page, each string a line."""
    out = []
    for m in re.finditer(rb"stream\n(.*?)\nendstream", Path(path).read_bytes(), re.S):
        try:
            ops = zlib.decompress(m.group(1))
        except zlib.error:
            continue
        found = [s.decode("cp1252") for s in re.findall(rb"\(((?:\\.|[^\\)])*)\) Tj", ops)]
        out.append("\n".join(s.replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\") for s in found))
    return out


def pdf_text(path):
    return "\n".join(pdf_pages(path))


def pptx_slides(path):
    """The text of each slide, a line a paragraph."""
    with zipfile.ZipFile(path) as z:
        names = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                       key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
        return ["\n".join("".join(re.findall(r"<a:t>(.*?)</a:t>", p, re.S))
                          for p in re.findall(r"<a:p>(.*?)</a:p>", z.read(n).decode("utf-8"), re.S)) for n in names]


def table(title, rows, **kw):
    return Table(Q, [list(r) for r in rows], title, **kw)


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


def device_pdf(rt, name):
    out = rt.make_report(kind="device", device=name)
    m = re.search(r"report: (\S+\.pdf)", out)
    assert m, out
    return rt.reports_dir / m.group(1)


# ------------------------------------------------------------------ class 1: what was reached, not what was planned

TRIPPED = ("plan: dirac_sweep\nsetup: {lockin.amplitude: 0.1, smu.output: on}\nsweep: {smu.V: {from: -15, to: 15, "
           "step: 0.5}}\nsettle: 0.2\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0, smu.output: off}\n")
GOOD = ("plan: dirac_sweep_small\nsetup: {lockin.amplitude: 0.1, smu.output: on}\nsweep: {smu.V: {from: -5, to: 5, "
        "step: 0.5}}\nsettle: 0.2\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0, smu.output: off}\n")


def test_ranges_are_what_the_sample_reached_whatever_the_plan_said():
    """The matrix of a run's state (finished, stopped with points, stopped on its way to the start) x what its plan
    asked: collect.reached gives only values its points or its trip show, and a stopped run's plan as not reached."""
    from labharness.reports.collect import reached
    plan = {"plan": "p", "sweep": {"smu.V": {"from": -15, "to": 15, "step": 5}}, "measure": ["smu.I"]}
    cases = {
        "done": ({"status": "done"}, {"swept": [{"key": "smu.V", "unit": "V", "min": -15, "max": 15}]},
                 {"smu.V": (-15.0, 15.0)}, {}),
        "stopped mid-sweep": ({"status": "aborted", "reason": "smu.V tripped at 12.05 V: |smu.I| = 10 nA > 1 nA"},
                              {"swept": [{"key": "smu.V", "unit": "V", "min": -15, "max": 10}]},
                              {"smu.V": (-15.0, 12.05)}, {"smu.V": (-15.0, 15.0)}),
        "stopped before its first point": (
            {"status": "aborted", "reason": "smu.V tripped at -12.05 V: |smu.I| = 10 nA > 1 nA"},
            {"swept": [{"key": "smu.V", "unit": "V"}]}, {"smu.V": (-12.05, -12.05)}, {"smu.V": (-15.0, 15.0)}),
        "stopped by a person": ({"status": "aborted", "reason": "stopped by Mei"},
                                {"swept": [{"key": "smu.V", "unit": "V", "min": -15, "max": -5}]},
                                {"smu.V": (-15.0, -5.0)}, {"smu.V": (-15.0, 15.0)}),
    }
    for name, (meta, card, want, short) in cases.items():
        got, missing = reached(card, meta, plan)
        assert got.keys() == want.keys() and all(got[k] == pytest.approx(want[k]) for k in want), (name, got)
        assert missing == short, (name, missing)
        for key, (lo, hi) in got.items():   # never past what was reached: never the plan's far end
            assert meta["status"] == "done" or (lo, hi) != (-15.0, 15.0), name


def test_a_trip_on_a_setting_no_column_holds_is_reached_in_its_own_unit_and_a_stop_while_setting_up_reaches_none(
        tmp_path, monkeypatch):
    """Review: a guard that stopped a setup's laser.power at 12 mW (no column of the run) was put in its base unit and
    shown as '12 µW' in the device report's ranges and the scan report's reached line; a stopped time run's t read
    't: 0 to 23.4' with no unit; and a run a person stopped before its first point counted its setup as reached.
    The matrix of how a run ended before its first point (a guard on a setup drive, a person's Stop while setting up,
    a Stop once its setup was all set) and whether its units were kept."""
    from labharness import rundata
    from labharness.reports.collect import Collector, reached, reached_units, setup_reached
    setup = {"laser.emission": True, "laser.power": 12, "mw.power": -10}
    plan = {"plan": "odmr", "setup": setup, "sweep": {"mw.frequency": {"from": 2.86e9, "to": 2.88e9, "step": 1e6}},
            "measure": ["counter.rate"]}
    tripped = {"status": "aborted", "reason": "laser.power tripped at 12 mW: |tc.T_sample| = 21 K > 20 K",
               "units": {"laser.power": "mW", "mw.frequency": "Hz", "mw.power": "dBm"}}
    card = {"swept": [{"key": "mw.frequency", "unit": "Hz"}]}
    got, short = reached(card, tripped, plan)
    assert got.keys() == {"laser.power"} and got["laser.power"] == pytest.approx((12.0, 12.0)), got
    assert short == {"mw.frequency": (2.86e9, 2.88e9)}, short
    assert reached(card, dict(tripped, units={}), plan)[0] == {}   # no unit kept: left out, never 1000 times off
    assert setup_reached(setup, tripped, got) == {"laser.emission": True}   # those set before the drive that tripped
    stopped = {"status": "aborted", "reason": "stopped by Mei"}
    assert setup_reached(setup, stopped, {}) == {}   # how far a person's Stop let it get isn't known
    assert setup_reached(setup, dict(stopped, setup=setup), {}) == setup   # its setup all set before the Stop
    assert setup_reached(setup, {"status": "done", "points": 21}, {}) == setup
    assert reached_units({"swept": [{"key": "t", "unit": "s"}]}, tripped)["t"] == "s"
    monkeypatch.setattr(rundata, "card", lambda folder: {"swept": [{"key": "t", "unit": "s", "min": 0.0,
                                                                    "max": 23.4}]})
    lines = Collector(tmp_path, None, lambda r: None, lambda: [], lambda e: "")._reached_lines(
        tmp_path, stopped, {"time": {"every": 1, "for": 60}, "measure": ["tc.T_sample"]})
    assert lines and lines[0].startswith("t: 0") and lines[0].endswith("23.4 s"), lines
    monkeypatch.setattr(rundata, "card", lambda folder: card)
    lines = Collector(tmp_path, None, lambda r: None, lambda: [], lambda e: "")._reached_lines(tmp_path, tripped, plan)
    assert "laser.power: 12 mW" in lines, lines


def test_f054_w009_y007_q026_the_device_report_ranges_are_what_the_gate_reached(tmp_path):
    """Mei (W009, Y007, F054, Q026): her device report's 'Ranges explored' said smu.V -15 V to 15 V; the gate never
    went past -12.05 V (the first run tripped there on its way to the start, with no point)."""
    rt = lab(tmp_path)
    rt.mount(None, {"id": "MC01", "name": "MC-Gr01", "material": "graphene/hBN"})
    first = rt.run(TRIPPED)
    assert "stopped" in first or "aborted" in first, first
    good = ran(rt, GOOD)
    text = pdf_text(device_pdf(rt, "MC-Gr01"))
    ranges = text.split("Ranges explored", 2)[-1]
    assert "15 V" not in ranges.split("Planned but not reached")[0].split("Problems")[0].replace(
        "-15 V to 15 V", ""), ranges[:800]
    assert "Planned but not reached" in ranges and "planned smu.V -15 to 15 V" in ranges, ranges[:800]
    assert "12.05 V" in ranges, ranges[:800]
    rows = [line for line in ranges.split("\n") if line.startswith("smu.V")]
    assert rows and not any(line.endswith("15 V") for line in rows), rows
    from labharness.reports import kinds
    d = kinds.digest(rt._run_dir(good), rt.lab)
    assert d.ranges["smu.V"] == pytest.approx((-5.0, 5.0)) and not d.planned


def test_a_stopped_runs_report_says_its_plan_as_planned_and_what_it_reached(tmp_path):
    """A stopped run's scan report, runs report and slides say its sweep as planned and what it reached (Mei)."""
    rt = lab(tmp_path)
    out = rt.run(TRIPPED)
    run = re.search(r"run (\d{8}-\d{6}-[\w.-]+)", out).group(1)
    part = rt._collector().run(run, [])
    assert part.reached == ["smu.V: -12.05 V"], part.reached
    assert dict(part.swept())["Swept (planned)"].startswith("smu.V: -15 V to 15 V, step 500 mV; reached smu.V: "
                                                            "-12.05 V"), part.swept()
    scan = flat(pdf_text(rt._run_dir(run) / "report.pdf"))
    assert "Swept (planned) smu.V: -15 V to 15 V" in scan and "reached smu.V: -12.05 V" in scan, scan[-1500:]
    # its provenance alike (review: 'swept: smu.V: -15 V to 15 V, step 500 mV', of a gate that stopped at -12.05 V)
    said = rt.run_provenance(run)
    assert "  swept (planned): smu.V: -15 V to 15 V, step 500 mV; reached smu.V: -12.05 V" in said, said
    assert "\n  swept: " not in said, said
    good = ran(rt, GOOD)
    assert "\n  swept: smu.V: -5 V to 5 V, step 500 mV" in rt.run_provenance(good)   # a finished run's as planned


def test_f073_a_maps_line_plots_say_the_rows_they_leave_out_and_keep_the_last(tmp_path):
    """Tomás (F073): his 9 x 21 gate map's report drew smu.V = -8 V ... 6 V; the 8 V row was missing from every panel,
    and nothing said so."""
    from labharness.reports.collect import drawn_groups
    rows = list(range(9))
    kept = [g for g, _ in drawn_groups([(g, None) for g in rows])]
    assert kept[0] == 0 and kept[-1] == 8 and len(kept) == 8
    for n in range(1, 30):   # a property: the first and the last always, never more than 8, every one up to 8
        got = [g for g, _ in drawn_groups([(g, None) for g in range(n)])]
        assert got[0] == 0 and got[-1] == n - 1 and len(got) == min(n, 8) and got == sorted(set(got))
    rt = lab(tmp_path)
    run = ran(rt, "plan: MR_gate_map\nsetup: {smu.output: on, lockin.amplitude: 0.1, magnet.rate: 0.5}\n"
                  "sweep: {smu.V: {from: -8, to: 8, step: 2}, magnet.B: {from: -0.2, to: 0.2, step: 0.1}}\n"
                  "settle: 0.1\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0, smu.output: off, magnet.B: 0}\n")
    part = rt._collector().run(run, [])
    # 0.3.64 (fields-2): the main reading's 9 rows lead as a heat map, every row in it, cut at both ends
    from labharness.maps import MapChart
    heat = part.charts[0]
    assert isinstance(heat, MapChart) and heat.reading == "lockin.X" and len(heat.ys) == 9
    assert any(n.startswith("smu.V = 8 V") for n in [s.name for s in heat.series]), heat.series
    chart = next(c for c in part.charts if c.reading == "smu.I")   # another reading's rows as lines, as before
    names = [s.name for s in chart.series if not s.fit]
    assert any(n.endswith("= 8 V") for n in names) and any(n.endswith("= -8 V") for n in names), names
    assert "not drawn:" in chart.caption and "of its 9 smu.V values" in chart.caption, chart.caption


def test_f211_a_ramp_sweep_is_said_in_words(tmp_path):
    """Prof. Adeyemi (F211): the ELN and provenance said "Swept: magnet.B: ramp [{'to': 1, 'rate': 0.5}], every 2"."""
    rt = lab(tmp_path)
    lines = rt._collector()._sweep_lines({"sweep": {"magnet.B": {"ramp": [{"to": 1, "rate": 0.5}, {"to": 0}],
                                                                  "every": 2}}})
    # as provenance says it too (one sweep line for every record)
    assert lines == ["magnet.B: ramp to 1 T at 0.5 T/min, then to 0 T, measured every 2 s"], lines
    assert "{" not in lines[0] and "'" not in lines[0]


def test_f165_a_queue_reports_log_never_holds_a_refusal_from_before_its_runs(tmp_path):
    """Alex (F165): the queue report's lab log held '19:41:37 script:leak_check.py: raw SENS:CURR:PROT 0.01 ->
    refused', a script's, a minute before the queue started."""
    from labharness.reports.collect import Collector
    rt = lab(tmp_path)
    run = ran(rt, GOOD)
    from datetime import datetime, timedelta
    from labharness import rundata
    meta = rundata.meta(rt._run_dir(run))
    t0 = datetime.fromisoformat(meta["started"])
    before = {"type": "command", "action": "refused", "method": "raw", "by": "script:leak_check.py",
              "message": "raw 'SENS:CURR:PROT 0.01' -> refused", "wall": (t0 - timedelta(seconds=60)).isoformat()}
    during = dict(before, wall=(t0 + timedelta(seconds=1)).isoformat(), message="raw 'OUTP ON' -> refused")
    mine = dict(before, by="agent", message="set tc.setpoint 15 K -> refused: interlock")   # a person's, just before
    c = Collector(rt.runs, rt.lab, lambda r: None, lambda: [before, during, mine],
                  lambda e: "00:00:00 " + e["message"])
    log = [text for _, text in c.report([run]).log]
    assert not any("SENS:CURR:PROT" in t for t in log) and any("OUTP ON" in t for t in log), log
    assert any("interlock" in t for t in log), log   # Adeyemi's refusal before her run stays (2026-12-22)


# ------------------------------------------------------------------ class 5: the headline weighs a kept fit's quality

def kept_fit(name="graphene", y="lockin.X", lead_value=5590.0, warnings=(), failed="", lead="mu"):
    """A fit kept with a run, as fitting.stored gives it."""
    return {"name": name, "model": "graphene", "params": ["R0", lead], "values": [1200.0, lead_value],
            "errors": [10.0, 70.0], "units": ["Ω", "cm²/(V·s)"], "held": [], "derived": [], "warnings": list(warnings),
            "spec": {"x": "smu.V", "y": y}, "x_unit": "V", "y_unit": "Ω", "n": 41, "by": "agent",
            "stored": "2026-12-23T10:20:00", "failed": failed, "chi2_red": 1.1}


MISSES = "the residuals run in long stretches (runs test z = -6.2): the model misses part of the shape"


def peak(center=1.5, err=0.0001, reading="lockin.X"):
    t = table("%s vs smu.V (peak)" % reading, [["center", "%.4f ± %.4f V" % (center, err)]])
    t.numbers = [(center, err, "V")]
    return t


def test_a_kept_fit_that_warns_never_heads_over_a_clean_result_but_an_accepted_one_does():
    """The matrix (accepted fit, kept fit clean or warned, a clean automatic result, each present or not): the
    headline is the accepted fit's, else a clean kept fit's, else the clean automatic result, else the warned kept
    fit; wherever a warned number heads, its ± is said to be statistical only."""
    from labharness.reports.collect import kept_table
    accepted = table("lockin.X vs smu.V (lorentzian), the accepted fit", [["center", "1.4999 ± 0.0001 V"]],
                     warnings=[MISSES])
    accepted.numbers = [(1.4999, 0.0001, "V")]
    for has_acc, kept, has_auto in itertools.product((0, 1), ("none", "clean", "warned"), (0, 1)):
        tables = ([accepted] if has_acc else []) + \
            ([kept_table(kept_fit(warnings=[MISSES] if kept == "warned" else []))] if kept != "none" else []) + \
            ([peak()] if has_auto else [])
        res = R.build(tables)
        want = "accepted" if has_acc else "kept" if kept == "clean" else "auto" if has_auto else \
            "kept" if kept == "warned" else None
        got = res.headline.source if res.headline is not None else None
        assert got == want, (has_acc, kept, has_auto, res.headline)
        for f in res.heads:
            if f.warnings and f.error:
                assert "its ± is statistical only" in f.said, f
        if res.headline is not None and res.headline.warnings:
            assert "statistical only" in res.key_result(), res.key_result()


def test_the_result_paragraph_leads_with_the_fit_that_heads():
    """told: an accepted fit's own words where its accept kept them, else its number; a kept fit's number said as
    the kept fit's; the automatic analysis after it, said as such; the automatic analysis alone where it heads."""
    from labharness.reports.collect import kept_table
    auto = "lockin.X rises exponentially toward 347000 ± 5000 counts/s. All 17 points recorded."
    kept = R.build([kept_table(kept_fit(name="saturation_poisson")), peak()], assessment=auto)
    assert kept.told.startswith("Kept fit “saturation_poisson”: mu 5590 ± 70 cm²/(V·s).") and \
        "The automatic analysis said: " + auto in kept.told, kept.told
    accepted = table("lockin.X vs smu.V (double_lorentzian), the accepted fit", [["center 1", "2.8682 ± 0.0002 GHz"]])
    accepted.numbers = [(2.8682e9, 2e5, "Hz")]
    res = R.build([accepted, peak()], assessment=auto)
    assert res.told.startswith("Accepted as the run's result: center 1 2.8682 ± 0.0002 GHz, lockin.X "
                               "(double_lorentzian fit).") and "Before it was accepted" in res.told, res.told
    said = R.build([accepted], assessment=auto, chosen="lockin.X has two dips: 2.8682 and 2.8722 GHz.")
    assert said.told.startswith("lockin.X has two dips"), said.told
    assert R.build([peak()], assessment=auto).told == auto
    back = R.RunResult.from_dict(json.loads(json.dumps(said.to_dict())))
    assert back.told == said.told


def test_only_the_latest_accept_stands_and_another_kept_fit_of_it_never_heads():
    """collect.standing: two series accepted at different times, the earlier reads superseded, heads nothing and no
    report calls it accepted; a kept fit beside the accepted result of the same parameter heads nothing."""
    from labharness.reports.collect import kept_table, results_tables, standing
    old = {"y": "scan1", "x": "delay", "kind": "exp_irf", "results": [{"name": "tau", "value": "8.76 ± 0.14 ps",
                                                                      "num": 8.76e-12, "err": 1.4e-13, "unit": "s"}],
           "accepted": {"by": "agent", "at": "2026-12-23T10:00:00"}, "fit": {"name": "exp_irf result"}}
    new = dict(old, y="avg", results=[{"name": "tau", "value": "8.49 ± 0.09 ps", "num": 8.49e-12, "err": 9e-14,
                                       "unit": "s"}], accepted={"by": "agent", "at": "2026-12-23T10:05:00"},
               fit={"name": "avg_exp_irf"})
    analysis = standing({"series": [old, new]})
    assert "accepted" not in analysis["series"][0] and analysis["series"][0]["superseded"]["at"].endswith("10:00:00")
    tables = results_tables(analysis)
    assert [t.title.endswith("the accepted fit") for t in tables] == [False, True]
    assert "superseded" in tables[0].title and tables[0].excluded
    other = kept_table(dict(kept_fit(name="other", lead="tau"), units=["Ω", "ps"], values=[1.0, 8.9]))
    res = R.build(tables + [other])
    taus = [f for f in res.heads if f.name == "tau"]
    assert len(taus) == 1 and taus[0].text.startswith("8.49"), res.heads
    assert standing({"series": [new]}) == {"series": [new]}   # one accept: as it was


def part(plan, tables, **kw):
    from labharness.reports.model import RunPart
    run = RunPart(run_id=kw.pop("run_id", "20261223-1000%02d-%s" % (len(plan), plan)), plan=plan,
                  status=kw.pop("status", "done"), when="Dec 23 2026, 10:00", duration="9 s", points="21 of 21",
                  operator="agent", results=list(tables), used=list(kw.pop("used", ["lockin", "smu", "vna"])), **kw)
    run.at = kw.get("at", "2026-12-23T10:00:00")
    return run


def test_f127_f206_y036_a_noisy_one_row_kept_fit_never_heads_a_multi_run_report():
    """Priya (F127, F206, Y036): her four-run report headed '5200 ± 400 Q (center/FWHM) (the fit warns: the model misses
    part of the shape ...)', one row's kept fit, while the -10 dBm result she quotes is 5300 ± 30."""
    from labharness.reports.collect import kept_table
    from labharness.reports.pdf import key_numbers
    noisy = kept_table(dict(kept_fit(name="row_m60", y="vna.S21", lead="Q", lead_value=5200.0,
                                     warnings=[MISSES, "drawn in dB, the fit has no value there"]),
                            units=["dB", ""], errors=[0.1, 400.0]))
    clean = table("vna.S21 vs vna.frequency (dip)", [["Q (center/FWHM)", "5300 ± 30"]])
    clean.numbers = [(5300.0, 30.0, "")]
    runs = [part("power_m60", [noisy]), part("power_m10", [clean])]
    first = key_numbers(runs)[0]
    assert first[0] == "5300 ± 30", key_numbers(runs)
    said = dict((v, w) for v, w in key_numbers(runs))
    assert all("statistical only" in w for v, w in said.items() if "warns" in w), said


def test_f115_y008_q022_a_warned_fits_headline_says_its_error_is_statistical_only():
    """Mei (F115, Y008, Q022): '66200 ± 1000 cm²/(V·s) mobility (the fit warns: the model misses part of the shape)'
    headed her report; her PI would read ±1.5 % as real. A clean result heads instead; where the warned one heads
    (nothing better), its ± is said to be statistical only."""
    from labharness.reports.collect import kept_table
    warned = kept_table(kept_fit(lead_value=66200.0, warnings=[MISSES]))
    res = R.build([warned, peak()])
    assert res.headline.source == "auto" and res.headline.name == "center", res.headline
    alone = R.build([warned])
    assert alone.headline.source == "kept" and "its ± is statistical only" in alone.key_result(), alone.key_result()


def kenji_run(rt, tmp_path):
    f = tmp_path / "pp_sampleB.csv"
    f.write_text("delay_ps,longname_scan1,longname_scan2,longname_scan3\n" + "\n".join(
        "%g,%g,%g,%g" % (t, 5e-6 * 2.718281828 ** (-t / 20) * (1 + 0.01 * ((k * 7) % 5 - 2)),
                         5e-6 * 2.718281828 ** (-t / 21) * (1 + 0.01 * ((k * 3) % 5 - 2)),
                         5e-6 * 2.718281828 ** (-t / 19) * (1 + 0.01 * ((k * 11) % 5 - 2)))
        for k, t in enumerate(range(0, 150, 2))), encoding="utf-8")
    out = rt.import_data(str(f), name="pp_sampleB")
    return re.search(r"as run (\d{8}-\d{6}-[\w.-]+)", out).group(1)


AVG = "(longname_scan1 + longname_scan2 + longname_scan3) / 3 * 1000000"


def test_f048_f104_f109_q121_one_run_shows_one_accepted_tau_the_later(tmp_path):
    """Kenji (F048, F104, F109, Q121): after accepting the scan-1 fit and then the average's, his report headed '8.76 ±
    0.14 ps tau' and '8.49 ± 0.09 ps tau' for one run, its runs table gave the superseded scan-1 tau, and page 2 called
    both fits accepted."""
    import time
    from labharness import datatools
    rt = lab(tmp_path)
    run = kenji_run(rt, tmp_path)
    datatools.fit_run(rt, run, "exponential", x="delay_ps", y="longname_scan1", name="scan1_exp")
    assert "kept as the run's fit" in rt.analyze(run, model="scan1_exp", accept=True)
    time.sleep(1.1)   # accepts a second apart, as a person makes them
    datatools.fit_run(rt, run, "exponential", x="delay_ps", y=AVG, name="avg_exp", assume_unit=True)
    assert "kept as the run's fit" in rt.analyze(run, model="avg_exp", accept=True)
    res = R.of_run(rt._run_dir(run), rt.lab)
    lead = res.headline
    assert lead.source == "accepted" and lead.reading.startswith("(longname_scan1"), lead
    same = [f for f in res.heads if R._bare_name(f.name) == R._bare_name(lead.name) and f.weight >= 0]
    assert same == [lead], res.heads
    text = pdf_text(report_of(rt, rt.make_report(runs=[run], title="pp", pages=3)))
    assert "superseded by a later accept" in text, text[:3000]
    assert text.count("the accepted fit") == 1 and "the run's accepted result" in text, text[:3000]
    from labharness.reports.pdf import _key_result
    assert lead.text in _key_result(rt._collector().run(run, []))


def test_f105_an_accept_never_refits_one_column_for_a_fit_kept_on_an_expression(tmp_path):
    """Kenji (F105): 'analyze_run accept' with a plain column silently re-fitted that one column, and made scan 1's fit
    the run's result, instead of the fit he had kept on the average."""
    from labharness import datatools
    rt = lab(tmp_path)
    run = kenji_run(rt, tmp_path)
    _, said = datatools.fit_run(rt, run, "stretched_exponential", x="delay_ps", y=AVG, name="avg_str",
                                assume_unit=True)
    assert "kept in" in said, said
    out = rt.analyze(run, column="longname_scan1", model="stretched_exponential", accept=True)
    assert out.startswith("not accepted") and "“avg_str”" in out and "model: its name" in out, out
    assert R.of_run(rt._run_dir(run), rt.lab).headline.source != "accepted"
    assert "kept as the run's fit" in rt.analyze(run, model="avg_str", accept=True)


SAT = """plan: saturation_curve
setup: {laser.emission: on, laser.shutter: open, counter.integration: 0.5}
sweep:
  laser.power: {values: [0, 0.1, 0.2, 0.3, 0.5, 0.7, 1, 1.5, 2, 3, 4, 5, 7, 10, 13, 16, 20], settle: 0.5}
measure: [counter.rate, laser.P_detected]
after: {laser.power: 0.5, laser.emission: off, laser.shutter: closed}
"""


def test_f052_f111_f192_q193_a_kept_expression_fit_is_accepted_by_its_name_and_the_result_says_it(tmp_path):
    """Lucas (F052, F111, F192, Q193): analyze_run model=saturation_poisson accept=true (and with its expression) said
    'unknown model'; his scan report headed the kept fit's 'Isat 401300 ± 1700' over a Result paragraph that said the
    automatic 'rises exponentially ... toward 347000 ± 5000 counts/s'."""
    from labharness import datatools
    rt = lab(tmp_path)
    run = ran(rt, SAT)
    datatools.fit_run(rt, run, "Isat*x/(x+Psat) + k*x", x="laser.power", y="counter.rate", name="saturation_poisson",
                      start={"Isat": 4e5, "Psat": 2, "k": 0})
    rt.write_scan_report(run, "pdf")
    result = pdf_text(rt._run_dir(run) / "report.pdf").split("\nResult\n", 1)[1]
    # by the name the run's recipe gives the parameter it heads with (0.3.64: never a bare 'Isat')
    assert result.startswith("Kept fit “saturation_poisson”: saturation count rate (Isat)") and \
        "The automatic analysis said:" in result, result[:400]
    looked = rt.analyze(run, model="Isat*x/(x + Psat) + k*x")   # by its expression, spaces aside
    assert "“saturation_poisson”" in looked and "accept: true" in looked, looked
    assert "kept as the run's fit" in rt.analyze(run, model="saturation_poisson", accept=True)
    res = R.of_run(rt._run_dir(run), rt.lab)
    # accepted, it heads with the number and the name its kept table led with (0.3.64's review)
    assert res.headline.source == "accepted" and res.headline.name == "saturation count rate (Isat)", res.headline
    assert "“saturation_poisson” is the run's result" in res.next, res.next
    result = pdf_text(rt._run_dir(run) / "report.pdf").split("\nResult\n", 1)[1]
    # then the automatic analysis in its own words (since 0.3.63's analysis a saturation curve is told as one, not
    # "rises exponentially"), however the page wraps them
    auto = " ".join(R.of_run(rt._run_dir(run), rt.lab).assessment.split())
    after = " ".join(result.split("Before it was accepted")[1].split())
    assert " ".join(result.split()).startswith("Accepted as the run's result: saturation count rate (Isat)") and \
        auto[:40] in after, result[:400]


CW = """plan: cw_odmr_fine
setup:
  pg.protocol: cw
  laser.emission: on
  laser.power: 10
  laser.shutter: open
  mw.power: -10
  mw.output: on
  pg.running: on
  counter.integration: 0.2
sweep:
  mw.frequency: {from: 2.860 GHz, to: 2.878 GHz, step: 0.5 MHz}
settle: 0.05
measure: [counter.signal, counter.reference, counter.contrast]
after: {pg.running: off, mw.output: off, laser.shutter: closed, laser.emission: off}
"""


def test_f040_f041_f086_q075_an_accepted_fit_rewrites_the_result_and_whats_next_in_every_report(tmp_path):
    """Erik (F040, F041, F086, Q075): after analyze_run accept, his scan report's Result kept the automatic single dip
    ('a dip at 2.86989 ± 0.00017 GHz ... no problems found') under the accepted doublet's headline, and the runs
    report's What's next still said to set the microwave to the superseded line's centre."""
    rt = lab(tmp_path)
    cw = ran(rt, CW)
    auto = R.of_run(rt._run_dir(cw), rt.lab)
    out = rt.analyze(cw, column="counter.contrast", model="lorentzian", accept=True)   # another model than its own
    step = re.search(r"\nnext: (.*)", out).group(1)
    res = R.of_run(rt._run_dir(cw), rt.lab)
    assert res.headline.source == "accepted" and res.next == step and res.next != auto.next, (res.next, auto.next)
    # the accept's own words, its numbers rounded as every report rounds them (numbers.prose: "2.87005 ± 0.00022 GHz"
    # in analyze_run's reply is 2.8701 ± 0.0002 GHz in the reports)
    from labharness.reports import numbers
    assert res.told.startswith(numbers.prose(re.search(r"assessment: (.*?)\. ", out).group(1))), res.told
    assert "Before it was accepted, the automatic analysis said: " in res.told
    scan = pdf_text(rt._run_dir(cw) / "report.pdf").split("\nResult\n", 1)[1]
    assert scan.startswith(res.told[:40]), scan[:300]
    text = pdf_text(report_of(rt, rt.make_report(runs=[cw], title="NV", pages=2)))
    assert step[:40] in " ".join(text.split()) and auto.next[:40] not in " ".join(text.split()), text[-1500:]


# ------------------------------------------------------------------ class 3: conditions and caveats on every page

MR8 = """plan: MR_AT_8K
setup: {tc.heater_range: medium, tc.setpoint: 8, smu.output: on, smu.V: 1.5, lockin.amplitude: 0.1, magnet.rate: 0.5}
sweep: {magnet.B: {from: 0, to: 0.5, step: 0.05}}
settle: 0.5
measure: [lockin.X, tc.T_sample, magnet.B_actual]
after: {magnet.B: 0, smu.V: 0, smu.output: off, lockin.amplitude: 0}
"""


def flat(text):
    return " ".join(str(text).split())


def test_every_slide_and_run_page_states_the_conditions_held_and_carries_the_caveat(tmp_path):
    """The matrix of writers (the scan report's PDF and slides; a runs report's PDF whole, in two pages and in one;
    its slides whole and brief): each states the conditions the run held (RunResult.held) and carries its caveat
    (RunResult.caveats) wherever it shows the run's numbers."""
    rt = lab(tmp_path)
    run = ran(rt, MR8)
    gate = ran(rt, GOOD)
    res = R.of_run(rt._run_dir(run), rt.lab)
    # held at its read-back's mean where the heater held it there (0.3.64, records IV: never the set point alone)
    assert "smu.V 1.5 V" in res.held and any(re.match(r"tc\.T_sample (held at (7\.9\d*|8(\.0+)?) K$|drifted )", h)
                                             for h in res.held), res.held
    assert res.caveats and "had not settled" in res.caveats[0], res.caveats
    rt.write_scan_report(run, "both")
    outputs = {"scan.pdf": pdf_text(rt._run_dir(run) / "report.pdf"),
               "scan.pptx": "\n".join(pptx_slides(rt._run_dir(run) / "report.pptx"))}
    for pages in (0, 2, 1):
        outputs["pdf, %d pages" % pages] = pdf_text(report_of(rt, rt.make_report(runs=[run, gate], title="GM",
                                                                                   pages=pages)))
    for pages in (0, 3):
        outputs["pptx, %d slides" % pages] = "\n".join(pptx_slides(report_of(rt, rt.make_report(
            runs=[run, gate], title="GM", fmt="pptx", pages=pages), "pptx")))
    for name, text in outputs.items():
        assert "smu.V 1.5 V" in flat(text) and re.search(r"T_sample (held at|drifted)", flat(text)), (name, text[:1500])
        assert re.search(r"[Cc]aveat|Issue", text) and "the read-back" in flat(text), (name, text[:3000])


def test_f134_f210_y021_q058_the_mr_slide_keeps_its_unsettled_temperature_and_states_what_it_held(tmp_path):
    """Prof. Adeyemi (F134, F210, Y021, Q058): slide 4 'MR_AT_8K' showed only the quadratic fit's sentence; the PDF
    and ELN kept 'tc.T_sample ... had not settled', and no slide said T = 8 K or smu.V = 1.5 V."""
    rt = lab(tmp_path)
    run = ran(rt, MR8)
    slides = pptx_slides(report_of(rt, rt.make_report(runs=[run], title="Group meeting", fmt="pptx", pages=3),
                                   "pptx"))
    mine = [s for s in slides if s.startswith("MR_AT_8K")]
    # the temperature by the conditions rule (0.3.64, records IV): held at its mean, or drifted while it settled
    assert mine and re.search(r"T_sample (held at [\d.]+ K|drifted [^,]+), smu\.V 1\.5 V", mine[0]) and \
        "Caveat: tc.T_sample" in mine[0], mine


def test_f326_a_deck_without_a_title_slide_opens_on_its_title(tmp_path):
    """Prof. Adeyemi (F326): slide 1 was headed 'Summary', her title only in its footer."""
    rt = lab(tmp_path)
    run = ran(rt, GOOD)
    slides = pptx_slides(report_of(rt, rt.make_report(runs=[run], title="FA-hBN-07 transport", fmt="pptx",
                                                      pages=1), "pptx"))
    assert slides[0].startswith("FA-hBN-07 transport"), slides[0][:200]


def test_f297_q035_the_scan_report_states_the_sample_temperature_and_field_it_held(tmp_path):
    """Mei (F297, Q035): her scan report's Conditions said only 'Also not at safe tc.setpoint 1.6 K; magnet.rate
    0.2 T/min'; T_sample and B were not stated as conditions."""
    rt = lab(tmp_path)
    run = ran(rt, "plan: R_zeroB\nsetup: {lockin.amplitude: 0.1, smu.output: on, smu.V: 1.5}\ntime: {every: 1, for: 5}"
                  "\nmeasure: [lockin.X, tc.T_sample]\nafter: {smu.V: 0, smu.output: off, lockin.amplitude: 0}\n")
    res = R.of_run(rt._run_dir(run), rt.lab)
    held = " ".join(res.held)
    assert "K" in held and "magnet.B" in held and "smu.V 1.5 V" in held, res.held
    head = flat(pdf_text(rt._run_dir(run) / "report.pdf").split("\nResult\n", 1)[0])   # under its title
    assert re.search(r"T_sample (held at|free at|free \(|drifted) [^,]+, B_actual (held at|free|drifted) [^,]+, "
                     r"smu\.V 1\.5 V", head), head


def test_w065_y008_an_under_resolved_lines_caveat_sits_beside_its_q_in_every_table(tmp_path):
    """Aisha (W065): 'Q loaded 6806 ± 16' stood in report.pdf's fit table with no caveat beside it; the line was 1.2
    points wide, and the under-resolution note was only in the prose. The table, the slide's numbers and the run's
    key result carry it."""
    from labharness.reports.collect import results_tables
    flag = "the peak is under-resolved (FWHM 587.7 kHz ≈ 1.2 steps); use a step ≤ 117.5 kHz"
    analysis = {"series": [{"y": "vna.S21", "x": "frequency", "kind": "peak", "flags": [flag],
                            "results": [{"name": "Q loaded (center/FWHM of the linear power)", "value": "6806 ± 16",
                                         "num": 6806.0, "err": 16.0, "unit": ""}]}]}
    t = results_tables(analysis)[0]
    assert ["caveat", flag] in t.rows and len(t.numbers) == len(t.rows), t.rows
    res = R.build([t], issues=["vna.S21: " + flag], used=["vna"])
    assert res.headline is None and all(f.name != "caveat" for f in res.findings)
    rt = lab(tmp_path)
    run = ran(rt, "plan: vna_wide_find\nsetup: {vna.f_start: 3.5e9, vna.f_stop: 4.5e9, vna.points: 2001, vna.ifbw: "
                  "1000, vna.rf: on}\nmeasure: [vna.S21]\nafter: {vna.rf: off}\n")
    rt.write_scan_report(run, "both")
    pdf = flat(pdf_text(rt._run_dir(run) / "report.pdf"))
    slides = "\n".join(pptx_slides(rt._run_dir(run) / "report.pptx"))
    found = R.of_run(rt._run_dir(run), rt.lab)
    if not any("under-resolved" in i for i in found.issues):
        pytest.skip("the simulated line was resolved this time: %s" % found.issues)
    table_part = pdf.split("Q loaded", 1)[1][:600]
    assert "caveat" in table_part and "under-resolved" in table_part, table_part
    assert "caveat: the peak is under-resolved" in slides or "Caveat: vna.S21: the peak is under-resolved" in slides


RABI_LONG = """plan: rabi_long
setup: {pg.protocol: rabi, pg.t_wait: 1.0e-06, laser.emission: on, laser.power: 10, laser.shutter: open, mw.frequency: 2869940000.0, mw.power: -10, mw.output: true, pg.running: true, counter.integration: 0.2}
sweep: {pg.tau: {from: 0, to: 4.0e-07, step: 1.0e-08}}
measure: [counter.signal, counter.reference, counter.contrast]
after: {pg.running: false, mw.output: false, laser.shutter: closed, laser.emission: off}
"""


def test_f088_a_ratios_raw_parts_issues_are_left_out_wherever_its_caveats_are_carried(tmp_path):
    """Review (F088's siblings): RunResult.caveats left out what the analysis says of a Rabi's raw counter.signal and
    counter.reference, but the ELN's Issues, the device report's Problems and the results tables' caveat rows still
    carried 'its counts fall as the period lengthens'. The matrix of writers: each carries the caveats alone."""
    from labharness import eln
    from labharness.reports import kinds
    rt = lab(tmp_path)
    rt.mount(None, {"id": "NV1", "name": "NV-1", "material": "diamond"})
    run = ran(rt, RABI_LONG)
    res = R.of_run(rt._run_dir(run), rt.lab)
    parts = [k for k, r in res.roles.items() if r == "part"]
    raw = [i for i in res.issues if i.split(":")[0] in parts]
    if not raw:
        pytest.skip("the simulated parts drew no issue this time: %s" % res.issues)
    assert not any(i in res.caveats for i in raw), res.caveats
    md = Path(eln.export(rt, [run])["path"]).read_text(encoding="utf-8")
    issues = md.split("**Issues:**", 1)[1].split("\n\n", 1)[0]
    assert not any(p + ":" in issues for p in parts) and all(c in issues for c in res.caveats), issues
    problems = kinds._problems([kinds.digest(rt._run_dir(run), rt.lab)]).bullets
    assert not any(b.startswith(p) for b in problems for p in parts), problems
    for tables in (res.tables, rt._collector().run(run, []).results):
        for t in tables:
            if t.key in parts:
                assert not any(r and r[0] == "caveat" for r in t.rows) and len(t.numbers) == len(t.rows), t.rows


def test_a_stopped_runs_stop_is_said_once_never_as_a_caveat_beside_it(tmp_path):
    """Review: a stopped run's 'run stopped after N of M points: ...' issue was one of its caveats: its slide said the
    stop twice (the alert and 'Caveat: run stopped after ...') and used one of its two caveat slots on it, and the
    runs table's cell repeated it after its key result. The result's caveats leave it out, as the preliminary line
    says it; a real caveat beside it stays."""
    from labharness.reports.pdf import _key_cell
    stop = "run stopped after 12 of 61 points: smu.V tripped at -12.05 V: |smu.I| = 10 nA > 1 nA"
    other = "tc.T_sample: had not settled at its set point (it moved 30 mK while measuring)"
    res = R.build([peak()], issues=[stop, other], status="aborted", preliminary="stopped after 12 of 61: preliminary")
    assert res.caveats == [other], res.caveats
    assert R.build([peak()], issues=[stop, other]).caveats == [stop, other]   # a finished run's own words stay
    rt = lab(tmp_path)
    run = re.search(r"run (\d{8}-\d{6}-[\w.-]+)", rt.run(TRIPPED)).group(1)
    part = rt._collector().run(run, [])
    assert not any(c.startswith("run stopped after") for c in R.run_result(part).caveats)
    assert "caveat: run stopped after" not in _key_cell(part), _key_cell(part)
    slides = pptx_slides(report_of(rt, rt.make_report(runs=[run], title="t", fmt="pptx"), "pptx"))
    assert not any("Caveat: run stopped after" in s for s in slides), slides
    assert any("Stopped, preliminary" in s for s in slides), slides


# ------------------------------------------------------------------ class 4: the story across runs

MR_T = """plan: MR_%dK
setup: {tc.heater_range: medium, tc.setpoint: %d, smu.output: on, lockin.amplitude: 0.1, magnet.rate: 0.5}
sweep: {magnet.B: {from: -0.5, to: 0.5, step: 0.25}}
settle: 0.5
measure: [lockin.X]
after: {magnet.B: 0, smu.output: off, lockin.amplitude: 0}
"""


def t_series(rt, temps=(2, 4, 6, 8)):
    return [ran(rt, MR_T % (t, t)) for t in temps]


def test_across_runs_is_decided_once_for_every_measurement_whose_runs_differ_by_a_condition():
    """A property over hand-made runs: runs of one measurement (whatever their plans are called) that differ by a
    temperature give one story, its rows the results at least two of them found, by the temperature ascending; a
    flagged or stopped run's number never enters it; runs that differ by nothing, or measure different things, give
    none."""
    from labharness.reports.model import RunPart

    def run(plan, t, curv, err=0.1, status="done", flag="", sweep="magnet.B"):
        tab = table("lockin.X vs %s (quadratic)" % sweep, [["curvature", "%.2f ± %.2f µV/T²" % (curv, err)]])
        tab.numbers = [(curv * 1e-6, err * 1e-6, "V/T²")]
        p = RunPart(run_id="r%s%d" % (plan, t), plan=plan, status=status, when="", duration="", points="5",
                    operator="agent", results=[tab], used=["lockin", "tc", "magnet"], flag=flag,
                    plan_text="plan: %s\nsetup: {tc.setpoint: %d}\nsweep: {%s: {from: -1, to: 1, step: 0.5}}\n"
                              "measure: [lockin.X]\n" % (plan, t, sweep))
        p.state = {"tc.setpoint": (float(t), "%d K" % t, "K", True, 0.0)}
        return p
    parts = [run("MR_%dK" % t, t, c) for t, c in ((8, 12.0), (2, 23.6), (6, 15.0), (4, 19.0))]
    (story,) = R.across(parts)
    assert story.condition == "tc.setpoint" and [x for x, _ in story.at] == [2.0, 4.0, 6.0, 8.0]
    assert [r[0] for r in story.table.rows] == ["2 K", "4 K", "6 K", "8 K"]
    assert story.table.rows[0][2].startswith("23.6")
    assert story.charts[0].series[0].ys == pytest.approx([23.6e-6, 19e-6, 15e-6, 12e-6])
    assert R.tell_apart(parts) == {p.run_id: "setpoint %s" % p.state["tc.setpoint"][1] for p in parts}
    flagged = [run("MR_%dK" % t, t, c, flag="bad" if t == 4 else "") for t, c in ((2, 23.6), (4, 99.0), (8, 12.0))]
    (story,) = R.across(flagged)
    assert "99" not in str(story.table.rows), story.table.rows
    assert not R.across([run("MR_a", 2, 23.6), run("MR_b", 2, 23.7)])   # nothing differs
    assert not R.across([run("MR", 2, 23.6), run("GT", 4, 1.0, sweep="smu.V")])   # two measurements
    keys = R.key_numbers([(p.plan, R.run_result(p)) for p in parts], stories=R.across(parts))
    assert keys[0][0] == "23.60 ± 0.10 → 12.00 ± 0.10 µV/T²" and "over setpoint 2 K to 8 K (4 runs)" in \
        keys[0][1], keys


def test_a_series_that_comes_back_to_a_condition_is_still_told_against_it():
    """Review: differing() needed every run's condition to differ, so Tomás's MR series at 2, 4, 6, 8 K with a repeat
    at 2 K (a drift check) had no 'Across runs' story, no trend key number and no temperature on any panel, only
    'at 22:10'. The repeat is told by its temperature and when it ran; another setting (one no run's setup set) that
    repeats still tells nothing apart."""
    from labharness.reports.model import RunPart

    def run(t, curv, minute, lockin=None):
        tab = table("lockin.X vs magnet.B (quadratic)", [["curvature", "%.2f ± 0.10 µV/T²" % curv]])
        tab.numbers = [(curv * 1e-6, 1e-7, "V/T²")]
        p = RunPart(run_id="r%d_%d" % (t, minute), plan="MR_%dK" % t, status="done", when="", duration="", points="5",
                    operator="agent", results=[tab], used=["lockin", "tc", "magnet"],
                    plan_text="plan: MR_%dK\nsetup: {tc.setpoint: %d}\nsweep: {magnet.B: {from: -1, to: 1, step: 0.5}}"
                              "\nmeasure: [lockin.X]\n" % (t, t))
        p.state = {"tc.setpoint": (float(t), "%d K" % t, "K", True, 0.0)}
        if lockin is not None:
            p.state["lockin.tc"] = (lockin, "%g s" % lockin, "s", True, 0.0)
        p.at = "2026-12-23T22:%02d:00" % minute
        return p
    parts = [run(2, 23.6, 10), run(4, 19.0, 20), run(6, 15.0, 30), run(8, 12.0, 40), run(2, 23.4, 50)]
    (story,) = R.across(parts)
    assert story.condition == "tc.setpoint" and [x for x, _ in story.at] == [2.0, 2.0, 4.0, 6.0, 8.0], story.at
    apart = R.tell_apart(parts)
    assert apart["r2_10"] == "setpoint 2 K, at 22:10" and apart["r2_50"] == "setpoint 2 K, at 22:50", apart
    assert apart["r4_20"] == "setpoint 4 K", apart
    keys = R.key_numbers([(p.plan, R.run_result(p)) for p in parts], stories=R.across(parts))
    assert "over setpoint 2 K to 8 K (5 runs)" in keys[0][1], keys
    same = [run(2, 23.6, 10, lockin=0.1), run(2, 23.5, 20, lockin=0.3), run(2, 23.4, 30, lockin=0.1)]
    assert not R.across(same) and R.tell_apart(same)["r2_10"] == "at 22:10"   # a lock-in's time constant, once moved


def test_l04_key_numbers_keep_a_value_runs_agree_on_and_never_leave_a_report_with_none():
    """0.3.62's follow-up (L04): three gate sweeps whose centres differ by a little gave a report no key numbers at all.
    Values that agree within their errors are said once; values that differ beyond them, where nothing else is left,
    as their span."""
    agree = [(1.5001, 0.0002), (1.4999, 0.0002), (1.5003, 0.0002)]
    runs = [(p, R.build([peak(c, e)])) for p, (c, e) in zip(("gate_a", "gate_b", "gate_c"), agree)]
    keys = R.key_numbers(runs)
    assert len(keys) == 1 and "×3, agreeing within their errors" in keys[0][1], keys
    apart = [(p, R.build([peak(c, 0.0001)])) for p, c in zip(("gate_a", "gate_b", "gate_c"), (1.2, 1.35, 1.5))]
    keys = R.key_numbers(apart)
    assert keys and keys[0][0] == "1.2000 ± 0.0001 V to 1.5000 ± 0.0001 V" and "differing beyond" in keys[0][1], keys


def test_y018_f154_f160_q043_q049_q059_a_t_series_report_tells_its_story_against_temperature(tmp_path):
    """Tomás (Y018, F154, Q043, Q049), Wei (F160) and Prof. Adeyemi (Q059): a T series' report showed each run alone,
    no curvature(T) or R0(T), no panel saying its temperature, no figure comparing the runs; they wrote run_python
    for c(T). The report and its slides now carry the results against T (a table and a plot), the runs' curves
    overlaid by T, every panel labelled by its T, and a key number of how the result moves over T."""
    rt = lab(tmp_path)
    runs = t_series(rt)
    parts = [rt._collector().run(r, []) for r in runs]
    (story,) = R.across(parts)
    assert story.condition == "tc.setpoint" and story.overlaid and len(story.table.rows) == 4, story
    overlay = story.charts[-1]
    assert [s.name for s in overlay.series if not s.fit] == ["setpoint 2 K", "setpoint 4 K", "setpoint 6 K",
                                                               "setpoint 8 K"], [s.name for s in overlay.series]
    for pages in (0, 2):
        text = flat(pdf_text(report_of(rt, rt.make_report(runs=runs, title="MR vs T", pages=pages))))
        assert "Across runs" in text and "at each setpoint" in text, (pages, text[:2500])
        assert "setpoint 2 K" in text and "setpoint 8 K" in text
    slides = pptx_slides(report_of(rt, rt.make_report(runs=runs, title="MR vs T", fmt="pptx"), "pptx"))
    told = [s for s in slides if "Across runs" in s.split("\n")[0]]
    assert told and any("setpoint 2 K" in s for s in told), [s[:200] for s in slides]
    brief = pptx_slides(report_of(rt, rt.make_report(runs=runs, title="MR vs T", fmt="pptx", pages=6), "pptx"))
    assert any(s.startswith("Across runs") for s in brief), [s[:80] for s in brief]
    out = rt.make_report(runs=runs, title="MR vs T", fmt="pptx", pages=6)
    assert "no slide" not in out, out


def test_l05_what_a_shortened_report_left_out_is_named_by_measurement():
    """0.3.62's follow-up (L05): the answer's 'dirac_sweep (1 of its 3 runs)' grouped runs by their plan's name; runs of
    one measurement under other names are counted together."""
    from labharness.reports.chart import Chart, Series
    from labharness.reports.pdf import left_out
    plan = "plan: %s\nsweep: {smu.V: {from: -2, to: 5, step: 0.25}}\nmeasure: [lockin.X]\n"
    runs = []
    for name in ("dirac_sweep", "dirac_sweep_day2", "dirac_sweep_day3"):
        p = part(name, [peak()], plan_text=plan % name)
        p.charts = [Chart("lockin.X", "smu.V", "V", "V", [Series("x", [0, 1], [0, 1])])]
        runs.append(p)
    assert left_out(runs, [0]) == ["dirac_sweep_day2, dirac_sweep_day3 (2 of its 3 runs)"]
    assert left_out(runs, []) == ["dirac_sweep, dirac_sweep_day2, dirac_sweep_day3"]


def test_q131_q113_a_key_flagged_runs_plot_is_kept_first_in_a_shortened_report(tmp_path):
    """Kenji (Q131) and Priya (Q113): a shortened day report kept noise runs' plots before the key run's."""
    rt = lab(tmp_path)
    plan = "plan: %s\nsetup: {lockin.amplitude: 0.1, smu.output: on}\nsweep: {smu.V: {from: -2, to: 5, step: 0.5}}\n" \
           "settle: 0.2\nmeasure: [lockin.X]\nafter: {smu.V: 0, smu.output: off}\n"
    runs = [ran(rt, plan % ("gate_%d" % k)) for k in range(3)]
    rt.annotate(runs[0], flag="key", text="the one to quote")
    from labharness.reports import pdf as P
    report = rt._collector().report(runs)
    wanted = P._wanted(report, 4)
    assert wanted and report.runs[wanted[0][0]].run_id == runs[0], wanted


# ------------------------------------------------------------------ class 6: the digest's safety section whole

def test_the_digests_safety_section_keeps_every_trip_refusal_and_stop_and_cuts_routine_first(tmp_path):
    """The matrix of a day's record (vital events early or late, many routine declines, many approvals): every trip,
    alarm, refusal, stop, hands on and auto-mode switch is listed, the day's first too; routine declines and
    approvals are what is cut, and counted."""
    from labharness.agent.runtime import DIGEST_APPROVALS, DIGEST_VITAL
    rt = lab(tmp_path)
    log = rt.gate.log
    log.write("trip", by="agent", target="smu.V", at=12.05, guard="smu.I", reading=1.001e-8,
              message="smu.V tripped at 12.05 V: |smu.I| = 10.01 nA > 1 nA; back to 0 V; output off")
    log.write("command", by="agent", method="set", target="tc.setpoint", action="refused", value=15.0,
              message="set tc.setpoint 15 K -> refused: interlock: magnet.B needs tc.T_sample < 10")
    log.write("hands_on", by="human", text="Sam took the lab by hand")
    for n in range(30):   # a day of routine: declines and approvals
        log.write("command", by="human", method="set", target="smu.V", action="declined", value=float(n),
                  message="declined: smu.V stays %d V" % n)
        log.write("ask", by="agent", answer="approved", note="approved by Sam (portal) at 19:%02d:00" % n,
                  request="Run plan p%d: 3 points\n  - smu.V: now 0 V, plan uses 0 … 0.5 V" % n)
    log.write("stop", by="human", text="Sam pressed Stop")
    said = rt.digest("1d")
    safety = said.split("- safety and approvals:")[1]
    for vital in ("tripped at 12.05 V", "interlock: magnet.B needs", "stopped the current"):
        assert vital in safety, (vital, said)
    assert safety.count("approved by Sam") == DIGEST_APPROVALS and "routine event" in safety, safety
    # past DIGEST_VITAL vital events: the first and the last, and how many between
    for n in range(DIGEST_VITAL + 10):
        log.write("alarm", by="watch", text="tc.T_sample above 10 K (%d)" % n)
    safety = rt.digest("1d").split("- safety and approvals:")[1]
    assert "tripped at 12.05 V" in safety and "(%d)" % (DIGEST_VITAL + 9) in safety, safety
    assert "safety events between these" in safety


def test_the_digest_lists_a_repeated_alarm_what_a_stop_left_on_and_a_restarts_bring_to_safe(tmp_path):
    """Review: the gate log's other safety events never reached the digest: an alarm again (a second interlock break
    within minutes), what a Stop left on, Bring to safe after a restart and the runs a restart cut short. Each is
    listed among the vital ones, never cut for routine declines; a Stop that left nothing on is no safety event."""
    rt = lab(tmp_path)
    log = rt.gate.log
    log.write("alarm", by="monitor", text="interlock: magnet.B needs tc.T_sample < 10")
    log.write("alarm_again", by="monitor", alarm="a1", count=2, text="interlock: magnet.B needs tc.T_sample < 10")
    log.write("left_on", by="kelvin", stopped_by="human", left=["laser.emission"])
    log.write("left_on", by="kelvin", stopped_by="human", left=None)
    log.write("incident_safe", by="human", steps=["laser.emission → off"])
    log.write("cut_short", by="kelvin", run="20261223-101010-odmr_long")
    for n in range(30):   # a day of routine declines after them
        log.write("command", by="human", method="set", target="smu.V", action="declined", value=float(n),
                  message="declined: smu.V stays %d V" % n)
    safety = rt.digest("1d").split("- safety and approvals:")[1]
    for said in ("ALARM again (2 times)", "after the stop: still on: laser.emission",
                 "Bring the outputs to safe, after the restart: laser.emission → off",
                 "after a restart: cut short 20261223-101010-odmr_long"):
        assert said in safety, (said, safety)
    assert "nothing left on" not in safety, safety


def test_f146_y049_q136_sams_first_trip_stays_in_the_days_digest(tmp_path):
    """Sam (F146, Y049, Q136): digest(since=today) ended '… 23 safety events and 6 approvals before these'; the 19:39
    breakdown trip and the early refusals were among those cut."""
    rt = lab(tmp_path)
    out = rt.run(TRIPPED.replace("from: -15, to: 15", "from: 0, to: 15"))
    assert "tripped" in out, out
    for n in range(20):
        rt.gate.log.write("command", by="human", method="set", target="smu.V", action="declined", value=float(n),
                          message="declined: smu.V stays %d V" % n)
    safety = rt.digest("1d").split("- safety and approvals:")[1]
    assert "tripped at 12.05 V" in safety, safety


def test_q147_the_digest_flags_a_run_whose_readings_crossed_a_watch_or_an_interlock(tmp_path):
    """Sam (Q147): the digest didn't flag runs whose record found a lab watch or an interlock crossed."""
    from labharness import catalog
    rt = lab(tmp_path)
    run = ran(rt, GOOD)
    cat = rt._fresh_catalog()
    real = cat.find

    def find(*a, **kw):   # its card as the catalog keeps it, with the breach its record found
        rows = real(*a, **kw)
        for r in rows:
            if r["run_id"] == run:
                r["card"] = dict(r.get("card") or {}, issues=[
                    "interlock: magnet.B needs tc.T_sample < 10, but the run recorded tc.T_sample 10.4 K at point 3"])
        return rows
    cat.find = find
    rt._fresh_catalog = lambda: cat
    said = rt.digest("1d")
    assert "- crossed a lab watch or an interlock: [run:%s]" % run in said, said


# ------------------------------------------------------------------ class 6: the pulse timing kept with the run

RABI = """plan: rabi_short
setup: {pg.protocol: rabi, pg.t_wait: 1.0e-06, mw.frequency: 2869940000.0, mw.output: true, pg.running: true}
sweep: {pg.tau: {from: 0, to: 2.0e-07, step: 1.0e-07}}
measure: [counter.contrast]
after: {pg.running: false, mw.output: false}
"""


def test_y031_q077_q084_the_played_timing_is_in_the_scan_report_and_the_eln_at_both_ends_of_the_sweep(tmp_path):
    """Erik (Y031, Q077, Q084): the pulse timing played was drawn only on cards and by show_sequence: the scan
    report's Timing was the first thing cut, and the ELN export carried none, nor the sweep's first value's edges."""
    from labharness import eln
    rt = lab(tmp_path)
    run = re.search(r"run (\d{8}-\d{6}-rabi_short)", rt.run(RABI)).group(1)
    part = rt._collector().run(run, [])
    assert [at for at, _ in part.sequences] == [" (at pg.tau = 0 s, the sweep's first)",
                                                " (at pg.tau = 200 ns, the sweep's last)"], part.sequences
    pages = pdf_pages(rt._run_dir(run) / "report.pdf")
    text = "\n".join(pages)
    assert "Timing" in text and "the sweep's first" in text and "gate: signal 220 ns" in text, text[-2000:]
    assert "not to scale" in text or "to scale" in text, "its drawing"
    out = eln.export(rt, [run])
    md = Path(out["path"]).read_text(encoding="utf-8")
    timing = md.split("# Timing", 1)[1].split("\n#", 1)[0]
    assert "the sweep's first" in timing and "the sweep's last" in timing and "gate: signal 220 ns" in timing, timing
    drawn = re.findall(r"\]\((figures/[^)]*timing[^)]*\.png)\)", timing)
    assert len(drawn) == 2 and all((Path(out["folder"]) / f).is_file() for f in drawn), timing


# ------------------------------------------------------------------ class 2: names that follow the measurement chain

CHAIN = {"excitation": {"source": "lockin.amplitude", "form": "rms", "series_resistor": 1e7},
         "readings": {"lockin.X": {"gain": 1, "name": "R_xx"}}}


def test_w016_w052_a_result_the_chain_makes_r_xx_is_named_r_xx_wherever_it_is_said(tmp_path):
    """Tomás (W016) and Hana (W052): describe_run said 'lockin.X: mean 7.352876 ± 0.000098 kΩ' and 'lockin.X: minimum
    287.789 ± 0.020 Ω', a voltage's name with a resistance's unit. The matrix of where a chained result is said (the
    run's card, its scan report's key numbers, a runs report's key numbers and table, the digest): R_xx with its ohms,
    never lockin.X beside an ohm."""
    rt = lab(tmp_path)
    rt.measurement_chain("setup", CHAIN)
    run = ran(rt, "plan: R_zeroB\nsetup: {lockin.amplitude: 0.01, smu.output: on}\ntime: {every: 1, for: 6}\n"
                  "measure: [lockin.X, lockin.Y]\nafter: {lockin.amplitude: 0, smu.output: off}\n")
    gate = ran(rt, "plan: gate\nsetup: {lockin.amplitude: 0.01, smu.output: on}\nsweep: {smu.V: {from: 0, to: 3, "
                   "points: 31}}\nsettle: 0.5\nmeasure: [lockin.X]\nafter: {smu.V: 0, lockin.amplitude: 0}\n")
    said = {"describe_run": rt.describe_run(run) + "\n" + rt.describe_run(gate),
            "scan report": pdf_text(rt._run_dir(gate) / "report.pdf") + pdf_text(rt._run_dir(run) / "report.pdf"),
            "runs report": pdf_text(report_of(rt, rt.make_report(runs=[run, gate], title="R"))),
            "digest": rt.digest("1d")}
    wrong = re.compile(r"lockin\.X[^\n]{0,40}?\d[\d.]* ?(?:± ?[\d.]+ ?)?[kMm]?(?:Ω|Ohm)")
    for where, text in said.items():
        flat_text = flat(text) if where != "describe_run" else text
        assert not wrong.search(flat_text), (where, wrong.search(flat_text).group(0))
        assert "R_xx" in text, (where, text[:1500])
    assert re.search(r"R_xx: (mean|height|center)", said["describe_run"]), said["describe_run"]


# ------------------------------------------------------------------ the notebook's number check

def test_f193_f197_f207_the_number_check_reads_ascii_plus_minus_and_never_glues_a_word_to_a_number():
    """Lucas (F193), Mei (F197), Priya (F207): 'Isat = 401300 +- 1700 counts/s' gave 'not found: 1700 counts/s';
    'mobility 3433 +- 56 cm2/(V s)' 'not found: 3433'; 'Q_L 5376.7 and 5564.9 from' 'not found: 5376.7 and, 5564.9
    from'."""
    from labharness import numbercheck
    fit = {"values": [401300.0, 2.03e-3], "errors": [1700.0, 1e-5], "units": ["counts/s", "W"]}
    r = numbercheck.check("Isat = 401300 +- 1700 counts/s, Psat 2.03 mW", [fit])
    assert r["missing"] == [], r
    mobility = {"series": [{"results": [{"name": "mobility", "num": 0.3433, "err": 0.0056, "unit": "m²/(V·s)"}]}]}
    assert numbercheck.check("mobility 3433 +- 56 cm2/(V s)", [mobility])["missing"] == []
    rows = [{"Q_L": 5376.7, "n": 12.0}, {"Q_L": 5564.9, "n": 1200.0}]
    r = numbercheck.check("Q_L was 5376.7 and 5564.9 from the two powers, not 6000.1 and more", [rows])
    assert r["missing"] == ["6000.1"], r


def test_f207_a_notebook_entry_is_checked_against_a_cited_small_runs_own_rows(tmp_path):
    """Priya (F207): Q_L 5376.7 and 5564.9 were in the cited computed run's table, yet 'not found'."""
    rt = lab(tmp_path)
    run = ran(rt, GOOD)
    from labharness import rundata
    rows = rundata.load(rt._run_dir(run)).rows
    value = next(r["lockin.X"] for r in rows if isinstance(r.get("lockin.X"), float) and r["lockin.X"] > 0)
    shown = "%.6g" % value   # a reading of one row, as a person copies it from the table
    out = rt.write_entry(title="t", body="lockin.X read %s V at one gate value [run:%s]" % (shown, run))
    assert out.split("Numbers:", 1)[1].strip().startswith("every number"), out


def test_f207_a_cited_runs_rows_match_a_number_only_in_their_own_unit(tmp_path):
    """Review: the cited run's rows were checked without their units, and a number without a unit matches any: 'the
    sample was at -3.47 pK' passed on an smu.I reading of -3.47 pA. The matrix of a row's reading written in its own
    unit, in another prefix of it, and in another quantity's unit: only the first two are found."""
    from labharness import numbercheck, rundata
    rt = lab(tmp_path)
    run = ran(rt, GOOD)
    rows = rundata.load(rt._run_dir(run)).rows
    amps = next(r["smu.I"] for r in rows[2:-2]   # a row inside the sweep: its ends are in the analysis' own words
                if isinstance(r.get("smu.I"), float) and abs(r["smu.I"]) > 1e-13)
    records, _ = rt._records_of([run], [], "")
    for text, found in (("%.3g pA" % (amps * 1e12), True), ("%.3g fA" % (amps * 1e15), True),
                        ("%.3g pK" % (amps * 1e12), False), ("%.3g pT" % (amps * 1e12), False)):
        got = numbercheck.check("the reading was %s here" % text, records)
        assert (got["missing"] == []) == found, (text, got)
    out = rt.write_entry(title="t", body="the sample was at %.3g pK [run:%s]" % (amps * 1e12, run))
    assert "not found: %.3g pK" % (amps * 1e12) in out, out


# ------------------------------------------------------------------ the workstream's review

def accepted_series(y, name, at, x="smu.V", fit=None, model=None):
    s = {"y": y, "x": x, "kind": "fit", "results": [{"name": name, "value": "1.50 ± 0.01", "num": 1.5, "err": 0.01,
                                                     "unit": ""}], "accepted": {"by": "agent", "at": at}}
    if fit or model:
        s["fit"] = dict({"name": fit} if fit else {}, **({"model": model} if model else {}))
    return s


def test_a_later_accept_supersedes_only_an_accept_of_the_same_result():
    """collect.standing, the matrix of a second accept (the same result of another reading, another result of another
    reading) x the first accept (automatic, a fit kept with the run): only one of the same result supersedes it, and
    the kept fit it was is then no longer the run's accepted result (review: an accept of smu.I's slope marked the
    accepted Dirac point superseded, its kept fit still 'the run's accepted result')."""
    from labharness.reports.collect import results_tables, standing, superseded_fits
    for fit in (None, "dirac"):
        first = accepted_series("lockin.X", "center", "2026-12-23T10:00:00", fit=fit)
        kept = {"name": "dirac", "model": "lorentzian", "y": "lockin.X"} if fit else None
        for later, gone in ((accepted_series("smu.I", "slope", "2026-12-23T10:05:00"), False),
                            (accepted_series("lockin.Y", "center", "2026-12-23T10:05:00"), True)):
            analysis = {"series": [first, later]}
            if kept:
                analysis["accepted_fit"] = kept
            got = standing(analysis)
            assert ("superseded" in got["series"][0]) == gone and "accepted" in got["series"][1], (fit, later, got)
            titles = [t.title for t in results_tables(got)]
            assert titles[0].endswith("superseded by a later accept" if gone else "the accepted fit"), titles
            if kept:   # one decision: the kept fit is the accepted result exactly when its series stands
                assert ("accepted_fit" in got) != gone and (superseded_fits(got) == ["dirac"]) == gone, got
    assert standing({"series": [first]}) == {"series": [first]}


def test_an_accept_of_one_result_by_the_automatic_analysis_and_by_fit_run_is_one_result():
    """Verifying the review's fix: the automatic analysis and fit_run name one result apart (a decay's '1/e over' or
    'time constant τ (T1)' is fit_run's tau, a peak's centre its x0), so scan 1's automatic accept and a later accept
    of the average's kept fit stood as two accepted results, the earlier heading. The matrix of the first accept's
    name x the later's (the same model, another model of the same quantity, another quantity, another setting)."""
    from labharness.reports.collect import standing
    for first_name, model in (("1/e over", "exponential"), ("time constant τ (T1)", "exponential"),
                              ("center", "lorentzian")):
        for later, gone in ((dict(name="tau" if model == "exponential" else "x0", model=model), True),
                            (dict(name="tau" if model == "exponential" else "x0", model="exp_irf"), True),
                            (dict(name="beta", model="stretched_exponential"), False),
                            (dict(name="tau" if model == "exponential" else "x0", model=model, x="magnet.B"), False)):
            first = accepted_series("scan1", first_name, "2026-12-23T10:00:00", x="delay", model=model)
            second = accepted_series("(scan1 + scan2) / 2", later["name"], "2026-12-23T10:05:00",
                                     x=later.get("x", "delay"), fit="avg", model=later["model"])
            got = standing({"series": [first, second]})["series"]
            assert ("superseded" in got[0]) == gone and "accepted" in got[1], (first_name, later, got)
    # and the report's heads: a fit kept beside the accepted '1/e over' gives no second tau
    old = table("scan1 vs delay (relaxation), the accepted fit", [["1/e over", "20.1 ± 0.1 ps"]], accepted=True)
    old.numbers = [(20.1e-12, 1e-13, "s")]
    other = kept_table_of("tau", 19.9)
    res = R.build([old, other])
    assert [f.name for f in res.heads if result_name(f.name) == "tau"] == ["1/e over"], res.heads


def kept_table_of(lead, value):
    from labharness.reports.collect import kept_table
    return kept_table(dict(kept_fit(name="other", lead=lead, lead_value=value), units=["", "ps"]))


def test_an_automatic_accept_of_scan_1_then_the_averages_kept_fit_leaves_one_accepted_tau(tmp_path):
    """Verifying the review's fix in the runtime: analyze_run column=longname_scan1 model=exponential accept=true (the
    automatic analysis' '1/e over'), then fit_run exponential on the average and its accept by name: the report and
    the catalog gave scan 1's 20.12 as the run's accepted result beside the average's tau."""
    import time
    from labharness import datatools
    rt = lab(tmp_path)
    run = kenji_run(rt, tmp_path)
    assert "kept as the run's fit" in rt.analyze(run, column="longname_scan1", model="exponential", accept=True)
    time.sleep(1.1)   # accepts a second apart, as a person makes them
    datatools.fit_run(rt, run, "exponential", x="delay_ps", y=AVG, name="avg_exp", assume_unit=True)
    assert "kept as the run's fit" in rt.analyze(run, model="avg_exp", accept=True)
    res = R.of_run(rt._run_dir(run), rt.lab)
    assert res.headline.source == "accepted" and res.headline.reading.startswith("(longname_scan1"), res.headline
    # one tau the run's own (scans 2 and 3 keep their automatic 1/e scales); scan 1's heads nothing (a pump-probe
    # run's, as the import reads delay_ps since 0.3.64, named by its recipe: "decay time (tau)")
    assert [f.reading for f in res.heads if "tau" in result_names(f.name) and f.source != "auto"] == \
        [res.headline.reading] and not any(f.reading == "longname_scan1" for f in res.heads), res.heads
    titles = [t.title for t in rt._collector().run(run, []).results]
    assert any(t.startswith("longname_scan1") and t.endswith("superseded by a later accept") for t in titles), titles
    rows = rt.query_runs("SELECT fitted, source FROM results WHERE name IN ('1/e over', 'tau', 'decay time (tau)') "
                         "AND source != 'auto' ORDER BY source").splitlines()[1:]
    assert rows == [AVG + ",accepted", "longname_scan1,superseded"], rows


def test_an_accept_of_another_reading_leaves_the_kept_fit_accepted_in_every_table(tmp_path):
    """Review: fit_run 'dirac' on lockin.X accepted by its name, then smu.I's linear fit accepted: one report called
    lockin.X's fit 'accepted earlier, superseded by a later accept' and the kept fit 'the run's accepted result'."""
    import time
    from labharness import datatools
    rt = lab(tmp_path)
    run = ran(rt, GOOD)
    datatools.fit_run(rt, run, "lorentzian", x="smu.V", y="lockin.X", name="dirac")
    assert "kept as the run's fit" in rt.analyze(run, model="dirac", accept=True)
    time.sleep(1.1)   # accepts a second apart, as a person makes them
    assert "kept as the run's fit" in rt.analyze(run, column="smu.I", model="linear", accept=True)
    for tables in (rt._collector().run(run, []).results, R.of_run(rt._run_dir(run), rt.lab).tables):
        titles = [t.title for t in tables]
        assert not any("superseded" in t for t in titles), titles
        assert any(t.startswith("lockin.X") and t.endswith("the accepted fit") for t in titles), titles
        assert any(t.startswith("Kept fit “dirac”") and t.endswith("the run's accepted result") for t in titles)


def test_f105_the_guard_holds_for_a_model_the_automatic_analysis_fits_too(tmp_path):
    """Review: F105's guard held for fit_run's own models alone. With an exponential kept on the average of three scans,
    analyze_run column=longname_scan1 model=exponential accept=true went to the automatic analysis, refitted scan 1
    and made it the run's result. The matrix of models (fit_run's only, the automatic analysis' too): each is refused,
    naming the fit kept; a look without accept still answers."""
    from labharness import datatools
    rt = lab(tmp_path)
    run = kenji_run(rt, tmp_path)
    for model in ("stretched_exponential", "exponential"):
        datatools.fit_run(rt, run, model, x="delay_ps", y=AVG, name="avg_" + model, assume_unit=True)
        out = rt.analyze(run, column="longname_scan1", model=model, accept=True)
        assert out.startswith("not accepted") and "“avg_%s”" % model in out, (model, out)
        assert R.of_run(rt._run_dir(run), rt.lab).headline.source != "accepted", model
    assert rt.analyze(run, column="longname_scan1", model="exponential").startswith(run)
    # the automatic analysis' fit of a column beside a fit of its model kept on another reading: accepted as asked
    gate = ran(rt, GOOD)
    datatools.fit_run(rt, gate, "linear", x="smu.V", y="lockin.X", name="x_line")
    assert "kept as the run's fit" in rt.analyze(gate, column="smu.I", model="linear", accept=True)


def test_f041_q075_f192_the_portal_and_the_chat_say_the_result_and_next_step_the_reports_say(tmp_path):
    """Review: after an accept (Erik's CW line) or with a fit kept (Lucas's saturation_poisson), the portal's Analysis
    pane and Runs view showed the analysis' own assessment ('has two dips') and its next step (the superseded
    doublet's lower line; 'see how it changes with a second parameter'), and the chat's describe_run its automatic
    assessment beside the kept fit's key result. The matrix of a run's state (an accepted fit, a kept fit, the
    automatic analysis alone) x where it is said (the portal, describe_run): each says RunResult.told and its next."""
    pytest.importorskip("mcp")
    pytest.importorskip("starlette")
    import yaml
    from starlette.testclient import TestClient
    from labharness import datatools, rundata
    from labharness.web.app import create_app
    from labharness.web.settings import Settings
    from labharness.web.store import ChatStore
    rt = lab(tmp_path)
    cw, sat, auto = ran(rt, CW), ran(rt, SAT), ran(rt, GOOD)
    rt.analyze(cw, column="counter.contrast", model="lorentzian", accept=True)
    datatools.fit_run(rt, sat, "Isat*x/(x+Psat) + k*x", x="laser.power", y="counter.rate", name="saturation_poisson",
                      start={"Isat": 4e5, "Psat": 2, "k": 0})
    settings = Settings(tmp_path / "settings.json")
    client = TestClient(create_app(rt, settings, ChatStore(tmp_path / "chats"), hosts=["testserver"]))
    for run, source in ((cw, "accepted"), (sat, "kept"), (auto, None)):
        res = R.of_run(rt._run_dir(run), rt.lab)
        assert (res.headline.source if res.headline else None) == source, (run, res.headline)
        shown = client.get("/api/runs/" + run, headers={"X-Kelvin-Token": settings.access_key}).json()["analysis"]
        assert shown["next"] == res.next, (run, shown["next"], res.next)
        card = yaml.safe_load(rt.describe_run(run).split("\nplan as run:")[0])
        if source:   # a chosen fit heads: the reports' Result, word for word
            assert shown["assessment"] == res.told and card["assessment"] == res.told, (run, shown, card)
        else:
            assert shown["assessment"] == card["assessment"] == rundata.load(
                rt._run_dir(run), with_rows=False).analysis["assessment"], (run, shown, card)


def test_f048_w016_the_catalogs_results_say_which_stands_and_name_a_chained_reading_by_its_chain(tmp_path):
    """Review: query_runs' results table listed both of Kenji's accepted taus as equals (scan 1's, superseded, and the
    average's), and a chained run's rows read reading='lockin.X' with unit kΩ; find_runs said the automatic verdict
    of a run a kept fit heads."""
    import sqlite3
    import time
    from labharness import catalog, datatools
    rt = lab(tmp_path)
    run = kenji_run(rt, tmp_path)
    datatools.fit_run(rt, run, "exponential", x="delay_ps", y="longname_scan1", name="scan1_exp")
    rt.analyze(run, model="scan1_exp", accept=True)
    time.sleep(1.1)
    datatools.fit_run(rt, run, "exponential", x="delay_ps", y=AVG, name="avg_exp", assume_unit=True)
    rt.analyze(run, model="avg_exp", accept=True)
    taus = rt.query_runs("SELECT fitted, source, text FROM results WHERE name IN ('tau', 'decay time (tau)') "
                         "ORDER BY source")   # a kept fit's tau by the pump-probe recipe's name
    # (the other scans' own taus are the automatic analysis', auto: since 0.3.64 delay_ps is in ps, read as a decay)
    rows = [r for r in taus.splitlines()[1:] if ",auto," not in r]
    assert len(rows) == 2 and rows[0].startswith(AVG + ",accepted,"), taus
    assert rows[1].startswith("longname_scan1,superseded,"), taus
    res = R.of_run(rt._run_dir(run), rt.lab)
    assert "assessment: " + res.told[:200] in rt.find_runs(text="pp_sampleB"), rt.find_runs(text="pp_sampleB")
    rt.measurement_chain("setup", CHAIN)
    chained = ran(rt, "plan: R_zeroB\nsetup: {lockin.amplitude: 0.01, smu.output: on}\ntime: {every: 1, for: 6}\n"
                      "measure: [lockin.X]\nafter: {lockin.amplitude: 0, smu.output: off}\n")
    said = rt.query_runs("SELECT reading, unit, fitted FROM results WHERE run_id = '%s'" % chained)
    assert "R_xx," in said and not re.search(r"^lockin\.X,", said, re.M), said
    # a catalog of before: its results get the columns, and every run is read again
    old = tmp_path / "old.sqlite"
    con = sqlite3.connect(str(old))
    con.execute("CREATE TABLE results (run_id TEXT, reading TEXT, grp TEXT, name TEXT, value REAL, error REAL, "
                "unit TEXT, text TEXT)")
    con.commit()
    con.close()
    catalog.Catalog(old).ready()
    con = sqlite3.connect(str(old))
    assert {"source", "fitted"} <= {r[1] for r in con.execute("PRAGMA table_info(results)")}
    con.close()
