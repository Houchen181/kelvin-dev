"""0.3.62, one result per run (reports.result.RunResult): what a run found, its numbers with their units, uncertainty,
source and warnings, and its one headline, decided once and rendered alike by the chat, the record, the digest,
report.pdf and its slides, the scan, device and master reports, the ELN export and the RO-Crate.

Class tests first (the headline's order and what never heads, as a matrix; that every writer gives the same one; the
roles of a ratio's parts; plots in the order the result gives them; repeated runs told apart; trends across plan
names; long labels, page fill, slide kickers, a kept fit's colour), then a regression test per finding of round 3
(each docstring names its persona), then the round-3 journeys with their golden report snapshots (text extracted from
the PDF and the PowerPoint, normalised; KELVIN_GOLDEN=write writes them again) whose every key number traces to the
RunResult."""
import difflib
import itertools
import json
import os
import re
import textwrap
import time
import zlib
import zipfile
from pathlib import Path

import pytest

from labharness.reports import result as R
from labharness.reports.chart import Chart, Series, Table
from labharness.reports.model import RunPart

Q = ["Quantity", "Value"]
GOLDEN = Path(__file__).parent / "golden" / "r4_results"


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


def pptx_slides(path):
    """The text of each slide, a line a paragraph."""
    with zipfile.ZipFile(path) as z:
        names = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                       key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
        return ["\n".join("".join(re.findall(r"<a:t>(.*?)</a:t>", p, re.S))
                          for p in re.findall(r"<a:p>(.*?)</a:p>", z.read(n).decode("utf-8"), re.S)) for n in names]


def table(title, rows, **kw):
    return Table(Q, [list(r) for r in rows], title, **kw)


def kept_fit(name="graphene", y="lockin.X", lead_value=5590.0, warnings=(), failed=""):
    """A fit kept with a run, as fitting.stored gives it."""
    return {"name": name, "model": "graphene", "params": ["R0", "mu"], "values": [1200.0, lead_value],
            "errors": [10.0, 70.0], "units": ["Ω", "cm²/(V·s)"], "held": [], "derived": [], "warnings": list(warnings),
            "spec": {"x": "smu.V", "y": y}, "x_unit": "V", "y_unit": "Ω", "n": 41, "by": "agent",
            "stored": "2026-12-23T10:20:00", "failed": failed, "chi2_red": 1.1}


PEAK = table("lockin.X vs smu.V (peak)", [["center", "1.500 V"], ["FWHM", "1.600 V"]])
PEAK.numbers = [(1.5, None, "V"), (1.6, None, "V")]
LINE = table("smu.I vs smu.V (linear)", [["slope", "1.00 ± 0.01 pA/V"]])


def part(plan, tables, **kw):
    run = RunPart(run_id=kw.pop("run_id", "20261223-1000%02d-%s" % (len(plan), plan)), plan=plan,
                  status=kw.pop("status", "done"), when="Dec 23 2026, 10:00", duration="9 s", points="21 of 21",
                  operator="agent", results=list(tables), used=list(kw.pop("used", ["lockin", "smu"])), **kw)
    run.at = "2026-12-23T10:00:00"
    return run


# ------------------------------------------------------------------ class: the headline's order

def test_the_headline_is_an_accepted_fit_then_a_kept_one_then_the_recipes_then_the_rules_then_none():
    """The matrix of what a run has: an accepted fit, a kept fit, the analysis' (its recipe's) headline, a result the
    0.3.61 rule may head with. The headline is always the first of those it has, in that order (a recipe that names
    none, as an analysis without one: the rule's), and every writer renders it (the key result, the first key
    number)."""
    from labharness.reports.collect import kept_table
    from labharness.reports.pdf import _key_result, key_numbers
    accepted = table("lockin.X vs smu.V (peak), the accepted fit", [["center", "1.4999 ± 0.0001 V"]])
    kept = kept_table(kept_fit())
    width = table("lockin.Y vs smu.V (peak)", [["FWHM", "1.59 ± 0.01 V"]])
    for has_acc, has_kept, hint, has_rule in itertools.product((0, 1), (0, 1), ("none", "absent", "width"), (0, 1)):
        tables = ([accepted] if has_acc else []) + ([kept] if has_kept else []) + ([PEAK] if has_rule else []) + \
            [width]
        given = R.NO_HINT if hint == "absent" else None if hint == "none" else \
            {"name": "FWHM", "reading": "lockin.Y", "value": 1.59, "error": 0.01, "unit": "V"}
        res = R.build(tables, hint=given)
        want = ("accepted" if has_acc else "kept" if has_kept else
                ("auto", "FWHM") if hint == "width" else ("auto", "center") if has_rule else ("auto", "FWHM"))
        got = res.headline and (res.headline.source if want in ("accepted", "kept") else
                                (res.headline.source, res.headline.name))
        assert got == want, (has_acc, has_kept, hint, has_rule, res.headline)
        run = part("gate", tables)
        run.result = res
        if res.headline is not None:
            assert _key_result(run).startswith(res.headline.name) and res.headline.text in _key_result(run)
            assert key_numbers([run])[0][0] == res.headline.text


EXCLUDED = {   # what never heads, and how a run says so
    "no signal": dict(tables=[table("lockin.X vs smu.V (flat)", [["mean", "0 ± 200 pV"]])]),
    "aborted": dict(status="aborted"),
    "flagged bad": dict(flag="bad"),
    "flagged to check": dict(flag="check"),
    "questioned": dict(issues=["lockin.X: the peak reaches the edge of the sweep; widen the range"]),
    "read-back": dict(tables=[table("magnet.B_actual vs magnet.B (tracking)", [["largest difference", "0 T"]])]),
    "guard": dict(tables=[LINE], guards=["smu.I"]),
    "settling": dict(settling=["lockin.X"]),
    "clock": dict(tables=[table("scan.r vs time (quadratic)", [["curvature", "(2.36 ± 0.01)e-7 Ohm/s²"]],
                                excluded="a curvature against the clock")]),
    "uncertainty column": dict(tables=[table("q_loaded_err vs p (linear)", [["slope", "-7.1 ± 1.6"]],
                                             key="q_loaded_err")]),
}


@pytest.mark.parametrize("why", sorted(EXCLUDED))
def test_a_headline_is_never_a_no_signal_aborted_flagged_questioned_read_back_guard_or_clock_number(why):
    """Each reason, alone on a run whose only number it rules out: no headline, and no writer shows the number as the
    run's key result (the report's key numbers, the runs table, the digest, the scan report's tiles)."""
    from labharness.reports.pdf import _key_result, key_numbers
    case = dict(EXCLUDED[why])
    tables = case.pop("tables", [PEAK])
    res = R.build(tables, case.get("guards", ()), case.get("settling", ()), case.get("status", "done"),
                  case.get("flag", ""), case.get("issues", ()), ["lockin", "smu"],
                  assessment="lockin.X shows what it shows. Nothing else.")
    assert res.headline is None, (why, res.headline)
    number = tables[0].rows[0][1]
    run = part("p", tables, status=case.get("status", "done"), flag=case.get("flag", ""),
               issues=list(case.get("issues", ())), guards=list(case.get("guards", ())),
               settling=list(case.get("settling", ())), assessment="lockin.X shows what it shows. Nothing else.")
    assert number not in _key_result(run) or why == "guard", _key_result(run)
    assert all(v != number for v, _ in key_numbers([run])) or why == "guard"
    assert all(v != number for v, _ in R.run_result(run).tiles(6)), why


def test_every_writer_renders_the_one_runresult():
    """A property over hand-made runs (every combination of a kept fit, a guard, a flag, a stop, an issue): the
    runs table's key result, the report's first key number, the scan report's first tile, the device report's index
    and the digest give the run's RunResult and nothing else."""
    from labharness.reports import kinds
    from labharness.reports.collect import kept_table
    from labharness.reports.pdf import _key_result, key_numbers
    kept = kept_table(kept_fit(warnings=["the residuals run in long stretches: the model misses part of the shape"]))
    for has_kept, guard, flag, status, issue in itertools.product((0, 1), (0, 1), ("", "bad", "key"),
                                                                    ("done", "aborted"), (0, 1)):
        tables = [PEAK, LINE] + ([kept] if has_kept else [])
        run = part("gate", tables, guards=["smu.I"] if guard else [], flag=flag, status=status,
                   issues=["lockin.X: the peak reaches the edge of the sweep"] if issue else [],
                   assessment="lockin.X has a peak at smu.V = 1.500 V. Fine.")
        res = R.run_result(run)
        assert _key_result(run) == res.key_result()
        heads = [f for f in res.heads if f.weight >= 0]
        assert (key_numbers([run])[:1] or [None])[0] == ((heads[0].text, "%s, gate" % heads[0].said) if heads
                                                         else None)
        d = kinds.Digest(run_id=run.run_id, plan="gate", status=status, started="2026-12-23T10:00:00", finished="",
                         points="21", operator="agent", reason="", project=None, project_name="General", device=None,
                         device_name="", assessment=run.assessment, next="", result=res)
        assert d.key_result() == res.key_result() and d.headlines() == res.picks()
        doc = kinds.scan_document(run, d, [], "lab", True)
        assert doc.metrics == res.tiles(6, guards=True)
        if res.headline is not None:
            assert doc.metrics[0][0] == res.headline.text


def test_a_ratios_parts_never_head_while_the_ratio_shows_the_signal():
    """The roles of a ratio's readings (by the analysis' context where it gives them, else by name): a contrast that
    shows the signal heads, its signal and reference counts never; a flat contrast lets its parts head (it shows
    nothing to lead with)."""
    contrast = table("counter.contrast vs pg.tau (oscillation)", [["frequency", "1.58 ± 0.03 MHz"],
                                                                  ["π time (the fit's first turn)", "314 ± 5 ns"]])
    signal = table("counter.signal vs pg.tau (peak)", [["center", "20 ns"]])
    units = {"counter.contrast": "", "counter.signal": "counts", "counter.reference": "counts"}
    res = R.build([signal, contrast], units=units)
    assert res.headline.reading == "counter.contrast" and res.headline.name.startswith("π time"), res.headline
    assert all(f.reading != "counter.signal" for f in res.heads) and res.roles["counter.signal"] == "part"
    given = R.build([signal, contrast], roles={"counter.contrast": "ratio", "counter.signal": "signal"})
    assert given.headline.reading == "counter.contrast" and all(f.reading != "counter.signal" for f in given.heads)
    flat = table("counter.contrast vs pg.tau (flat)", [["mean", "1.00 ± 0.01"]])
    assert R.build([signal, flat], units=units).headline.reading == "counter.signal"


def test_a_runresult_is_kept_whole_through_its_record():
    """Serialisable: what the record keeps (derived.h5: result) reads back as the same result."""
    from labharness.reports.collect import kept_table
    res = R.build([PEAK, LINE, kept_table(kept_fit())], guards=["smu.I"], run_id="r1", plan="gate",
                  assessment="A peak.", step="Next.")
    back = R.RunResult.from_dict(json.loads(json.dumps(res.to_dict())))
    assert back.headline == res.headline and back.findings == res.findings and back.roles == res.roles
    assert back.key_result() == res.key_result() and back.next == "Next."


# ------------------------------------------------------------------ class: contents and layout

def test_plots_go_in_the_order_the_result_gives_them():
    """The headline's figure first, then the other results, a ratio's parts, readings with no signal, and read-backs,
    guards and clocks last: what a page limit cuts first."""
    res = R.build([table("counter.contrast vs mw.frequency (dip)", [["center", "2.87 GHz"]]),
                   table("counter.signal vs mw.frequency (dip)", [["center", "2.87 GHz"]]),
                   table("tc.T_sample vs mw.frequency (tracking)", [["largest difference", "1 mK"]]),
                   table("laser.P vs mw.frequency (flat)", [["mean", "0 W"]])],
                  units={"counter.contrast": "", "counter.signal": "counts"})

    def chart(reading):
        return Chart(reading, "mw.frequency", "Hz", "", [Series(reading, [0, 1], [0, 1])], reading=reading)
    order = [c.reading for c in R.chart_order([chart(k) for k in ("tc.T_sample", "laser.P", "counter.signal",
                                                                    "counter.contrast")], res)]
    assert order == ["counter.contrast", "counter.signal", "laser.P", "tc.T_sample"], order


def test_repeated_runs_of_one_plan_are_told_apart_by_what_differs():
    """The temperature, else the field, else another setting, else the time, else the run's id."""
    def run(rid, at, **state):
        p = part("gate_leak.py", [PEAK], run_id=rid)
        p.at = at
        p.state = {k: v for k, v in state.items()}
        return p
    hot = run("r1", "2026-12-23T10:00:00", **{"tc.T_sample": (1.6, "1.600 K", "K", False),
                                             "magnet.B": (0.0, "0 T", "T", True)})
    cold = run("r2", "2026-12-23T10:30:00", **{"tc.T_sample": (4.0, "4.000 K", "K", False),
                                              "magnet.B": (0.0, "0 T", "T", True)})
    assert R.tell_apart([hot, cold]) == {"r1": "T_sample 1.600 K", "r2": "T_sample 4.000 K"}
    noise = run("r3", "2026-12-23T11:00:00", **{"tc.T_sample": (1.601, "1.601 K", "K", False),
                                               "magnet.B": (1.0, "1 T", "T", True)})
    assert R.tell_apart([hot, noise]) == {"r1": "B 0 T", "r3": "B 1 T"}   # a reading's noise tells nothing
    same = run("r4", "2026-12-23T11:00:00", **hot.state)
    assert R.tell_apart([hot, same]) == {"r1": "at 10:00", "r4": "at 11:00"}
    again = run("r5", "2026-12-23T10:00:00", **hot.state)
    assert R.tell_apart([hot, again]) == {"r1": "run r1", "r5": "run r5"}
    assert R.tell_apart([hot, part("other", [PEAK])]) == {}


def test_a_long_axis_label_is_shortened_on_its_axis_and_said_in_full_in_the_caption():
    """Every plot writer (the PDF's cards, the slides' and the pictures' layout) draws one too long for its axis as
    "y (unit)" and says it in full under the plot."""
    from labharness.reports import chart as C
    from labharness.reports import pdf as P
    from labharness.reports import pptx as X
    long = "(pp_sampleb_2026_12_16.x_scan1 + pp_sampleb_2026_12_16.x_scan2 + pp_sampleb_2026_12_16.x_scan3) / 3"
    ch = Chart(long, "delay", "ps", "V", [Series(long, [0, 1, 2], [1e-6, 2e-6, 1.5e-6])], reading=long)
    c = P.Canvas()
    said = []
    P.plot(c, ch, 0, 0, P.COL, P.PLOT_H, said)
    drawn = b" ".join(c.ops)
    assert b"(y \\(" in drawn and long.encode() not in drawn and said == ["y: %s." % long], said
    card = P.Card(ch, "a plot")
    c = P.Canvas()
    P._card(c, card, 0, 0, P.COL)
    assert b"y: \\(pp_sampleb_2026_12_16.x_scan1" in b" ".join(c.ops)
    geo = C.layout(ch, 520, 300, X.measure, 10)
    assert geo.title.startswith("y (") and geo.note == "y: %s." % long
    short = Chart("lockin.X", "smu.V", "V", "V", [Series("lockin.X", [0, 1], [0, 1])])
    assert C.layout(short, 520, 300, X.measure, 10).note == ""


def test_page_one_fills_before_page_two():
    """A row of plots that would leave a third of a page or more empty goes on that page, smaller, or its first plot
    alone with its numbers beside it."""
    from labharness.reports import pdf as P
    big = Table(Q, [["p%d" % i, "%d.0 ± 0.1 V" % i] for i in range(20)], "lots of numbers")
    ch = Chart("lockin.X", "smu.V", "V", "V", [Series("lockin.X", [0, 1, 2], [0, 1, 0])])
    flow = P.Flow("t")
    flow.y = P.TOP + (P.BOTTOM - P.TOP) * 0.45   # what came before took a little under half the page
    flow.cards([P.Card(ch, "a", table=big), P.Card(ch, "b", table=big)])
    assert any(b"(a) Tj" in op for op in flow.pages[0].ops), "the first plot went to page 2, page 1 half empty"
    assert any(b"(b) Tj" in op for page in flow.pages for op in page.ops)


def test_slides_keep_names_and_units_as_written():
    """The kicker over a run's slides reads its plan and its device as written: FA-hBN-07, 20 nm of hBN."""
    from labharness.reports import pptx as X
    s = X.Slide()
    X._frame(s, "lockin.X vs smu.V", "", 3, "", "gate_sweep_FA07  ·  FA-hBN-07 (graphene/hBN, 20 nm hBN gate)")
    xml = s.xml()
    assert "FA-hBN-07 (graphene/hBN, 20 nm hBN gate)" in xml and "HBN" not in xml and "NM HBN" not in xml


def test_the_next_step_follows_the_fits_kept_with_the_run():
    """'Fit them (fit_run)' once fits are kept says which, and how to make one the run's result; once one is
    accepted, that it is."""
    said = "These data were imported, not measured here: fit them (fit_run) or set them beside this lab's runs."
    assert R.next_step(said, []) == said
    kept = [{"name": "avg_exp_irf"}, {"name": "biexp", "failed": "no convergence"}]
    now = R.next_step(said, kept)
    assert "fit_run" not in now and "“avg_exp_irf”" in now and "biexp" not in now and "accept" in now
    assert "is the run's result" in R.next_step(said, kept, "avg_exp_irf")
    assert R.next_step("Run a Rabi there.", kept) == "Run a Rabi there."


def test_no_writer_keeps_a_chooser_of_its_own():
    """The class, scanned: only reports/result.py calls the rule (chart.run_headlines, headline_picks, weighed,
    picks, _weighed, table_weight, key_result); every report, the digest, the chat and the exports go through the
    RunResult (as 0.3.61's harness test did for who-stopped)."""
    src = Path(__file__).resolve().parents[1] / "src" / "labharness"
    files = list((src / "reports").glob("*.py")) + [src / "agent" / "runtime.py", src / "eln.py", src / "crate.py",
                                                     src / "web" / "app.py"]
    rule = re.compile(r"(?<![\w.])(run_headlines|headline_picks|weighed|_weighed|picks|table_weight|key_result)\(")
    found = []
    for f in files:
        if f.name in ("result.py", "chart.py"):
            continue
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#")[0]
            if rule.search(code) and not re.search(r"def (key_result|picks)\(", code):
                found.append("%s:%d: %s" % (f.name, n, line.strip()))
    assert not found, "\n".join(found)


# ------------------------------------------------------------------ the simulated lab

def lab(tmp_path, answers=50):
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


NV = """  laser.emission: on
  laser.power: 10
  laser.shutter: open
  mw.power: -10
  mw.output: on
  pg.running: on
  counter.integration: 0.2"""
CW = """plan: cw_odmr_fine
setup:
  pg.protocol: cw
%s
sweep:
  mw.frequency: {from: 2.860 GHz, to: 2.878 GHz, step: 0.5 MHz}
settle: 0.05
measure: [counter.signal, counter.reference, counter.contrast]
after: {pg.running: off, mw.output: off, laser.shutter: closed, laser.emission: off}
""" % NV
RABI = """plan: rabi_lower_line
setup:
  pg.protocol: rabi
  mw.frequency: 2.868 GHz
%s
sweep:
  pg.tau: {from: 0 ns, to: 1000 ns, step: 20 ns}
settle: 0.05
measure: [counter.signal, counter.reference, counter.contrast]
after: {pg.running: off, mw.output: off, laser.shutter: closed, laser.emission: off}
""" % NV


def test_f015_f029_a_rabi_report_leads_with_the_contrast_and_its_pi_time(tmp_path):
    """Erik (F015, F029): the Rabi report led with counter.signal's maximum counts, a tile '12397 counts maximum,
    counter.signal' and a two-page report's Rabi panel 'counter.signal varies non-monotonically', no π time; the
    contrast, the measurement, came second or on page 2."""
    rt = lab(tmp_path)
    cw, rabi = ran(rt, CW), ran(rt, RABI)
    res = R.of_run(rt._run_dir(rabi), rt.lab)
    assert res.headline is not None and res.headline.reading == "counter.contrast", res.headline
    assert res.headline.name.startswith("π time"), res.headline
    tiles = pdf_pages(rt._run_dir(rabi) / "report.pdf")[0].split("\nResult\n")[0]
    assert "counter.signal" not in tiles and "time (the fit's first turn), counter.contrast" in tiles, tiles
    text = "\n".join(pdf_pages(report_of(rt, rt.make_report(runs=[cw, rabi], title="NV", pages=2))))
    rabi_part = text.split("rabi_lower_line", 1)[-1]
    first = re.search(r"(counter\.\w+) vs pg\.tau", rabi_part)
    assert first and first.group(1) == "counter.contrast", rabi_part[:600]
    slides = pptx_slides(report_of(rt, rt.make_report(runs=[cw, rabi], title="NV", fmt="pptx"), "pptx"))
    rabi_slides = [s for s in slides if s.startswith("rabi_lower_line")]
    assert rabi_slides and "counter.contrast vs pg.tau" in rabi_slides[0], rabi_slides[:1]


LEAK = """plan: gate_leak
setup: {tc.heater_range: medium, tc.setpoint: %s, smu.output: on}
sweep: {smu.V: {from: 0, to: 1, step: 0.25}}
measure: [smu.I, lockin.X]
after: {smu.V: 0, smu.output: off}
"""


def test_f027_repeated_runs_of_one_plan_are_told_apart_in_the_report(tmp_path):
    """Alex (F027): two identical 'I vs V gate_leak.py' panels, one at 1.6 K and one at 4 K, which the report
    didn't say."""
    rt = lab(tmp_path)
    cold, warm = ran(rt, LEAK % 1.6), ran(rt, LEAK % 4)
    text = "\n".join(pdf_pages(report_of(rt, rt.make_report(runs=[cold, warm], title="Leak", pages=2))))
    assert "setpoint 1.6 K" in text and "setpoint 4 K" in text, text[:1500]
    slides = pptx_slides(report_of(rt, rt.make_report(runs=[cold, warm], title="Leak", fmt="pptx"), "pptx"))
    kickers = {s.split("\n")[0] for s in slides if s.startswith("gate_leak")}
    assert any("1.6 K" in k for k in kickers) and any("4 K" in k for k in kickers), kickers


RT = """plan: r_of_t
setup: {tc.heater_range: medium, lockin.amplitude: 0.1, smu.output: on}
sweep: {tc.setpoint: {from: 2, to: 10, step: 2}}
settle: 1
measure: [tc.T_sample, lockin.X]
after: {tc.setpoint: 1.6, tc.heater_range: off, smu.output: off, lockin.amplitude: 0}
"""


def test_f041_a_shortened_report_keeps_the_results_and_cuts_read_backs_first(tmp_path):
    """Ngozi (F041): shortened to two pages, her runs showed only 'field vs timestamp' and 'tc.T_sample vs
    tc.setpoint', a clock's and a read-back's; R_xx(T), the MR parabola and the Hall slope were cut."""
    rt = lab(tmp_path)
    a, b = ran(rt, RT), ran(rt, RT.replace("plan: r_of_t", "plan: r_of_t_again"))
    for run in (a, b):
        part = rt._collector().run(run, [])
        assert part.charts[0].reading == "lockin.X" and part.charts[-1].reading == "tc.T_sample", \
            [c.title for c in part.charts]
    text = "\n".join(pdf_pages(report_of(rt, rt.make_report(runs=[a, b], title="R(T)", pages=1))))
    # each run's result kept; the page's room left over for a read-back at most once (it is cut first)
    assert text.count("lockin.X vs tc.setpoint") == 2 and text.count("tc.T_sample vs tc.setpoint") <= 1, text[:2000]


DECAY = "delay_ps,longname_scan1,longname_scan2,longname_scan3\n" + "\n".join(
    "%g,%g,%g,%g" % (t, 5e-6 * 2.718281828 ** (-t / 20) + 1e-8 * (k % 3), 5e-6 * 2.718281828 ** (-t / 20),
                     5e-6 * 2.718281828 ** (-t / 20) - 1e-8 * (k % 2)) for k, t in enumerate(range(0, 150, 2)))


def imported(rt, tmp_path):
    f = tmp_path / "pp_sampleB.csv"
    f.write_text(DECAY, encoding="utf-8")
    out = rt.import_data(str(f), name="pp_sampleB")
    m = re.search(r"as run (\d{8}-\d{6}-[\w.-]+)", out)
    assert m, out
    return m.group(1)


def test_f105_what_is_next_and_the_scan_report_follow_the_fits_kept_and_a_flag(tmp_path):
    """Kenji (F105): after two fits were kept, 'What's next' still said 'fit them (fit_run)', and the fit tables read
    'uV' for µV; a flag set later left the scan report as it was."""
    from labharness import datatools
    from labharness.reports.collect import kept_chart, kept_table
    rt = lab(tmp_path)
    run = imported(rt, tmp_path)
    assert "fit_run" in R.of_run(rt._run_dir(run), rt.lab).next   # an import: fit it
    datatools.fit_run(rt, run, "exponential", x="delay_ps", y="pp_sampleb.longname_scan1", name="decay")
    res = R.of_run(rt._run_dir(run), rt.lab)
    assert "fit_run" not in res.next and "“decay”" in res.next, res.next
    text = "\n".join(pdf_pages(report_of(rt, rt.make_report(runs=[run], title="pp"))))
    assert "fit them (fit_run)" not in text and "Fits kept" in text, text[-1500:]
    head = res.headline.text
    scan = "\n".join(pdf_pages(rt._run_dir(run) / "report.pdf"))
    assert head in scan.split("\nResult\n")[0]
    rt.annotate(run, flag="bad", text="a bad cable")
    scan = "\n".join(pdf_pages(rt._run_dir(run) / "report.pdf"))
    assert head not in scan.split("\nResult\n")[0], scan[:800]   # flagged bad: it heads nothing, written again
    # a fit an earlier Kelvin kept in 'uV' reads µV in its table, its goodness and its plot's axis
    old = dict(kept_fit(), units=["uV", "uV"], y_unit="uV", weighted=False, chi2=4e-12, n=4)
    rows = kept_table(old).rows
    assert [r[1] for r in rows[:2]] == ["1.200 ± 0.010 mV", "5.59 ± 0.07 mV"] and rows[-2] == ["residual rms", "1.00 pV"]
    assert "uV" not in str(rows), rows
    assert kept_chart(dict(old, x=[0, 1], y=[1, 2], fit=[1, 2]), __import__("labharness.fitting").fitting).y_unit \
        == "µV"


def test_f067_a_long_expression_label_never_runs_off_its_plot(tmp_path):
    """Kenji (F067): the rotated label '(pp_sampleb_2026_12_16.x_scan1 + pp_sampleb_2026_12_16.x_scan2 + ...) / 3
    (×10-6)' ran down the page margin over the panels beside it; the legend cut it short."""
    from labharness import datatools
    rt = lab(tmp_path)
    run = imported(rt, tmp_path)
    expr = "(pp_sampleb.longname_scan1 + pp_sampleb.longname_scan2 + pp_sampleb.longname_scan3) / 3 * 1000000"
    datatools.fit_run(rt, run, "exponential", x="delay_ps", y=expr, name="avg_exp", assume_unit=True)
    pages = pdf_pages(rt._run_dir(run) / "report.pdf")
    text = "\n".join(pages)
    assert "\ny (" in text and "y: (pp_sampleb.longname_scan1" in text, text[:3000]
    assert expr not in text.split("\n"), "the expression drawn whole on one axis"


def test_f114_repeated_measurements_with_other_plan_names_make_a_trend(tmp_path):
    """Mei (F114): her device report's trends said 'Trends appear once a measurement has been repeated on this
    device', though dirac_sweep and dirac_sweep_day2 measured the same Dirac point."""
    from labharness.reports import kinds
    rt = lab(tmp_path)
    plan = ("plan: dirac_sweep\nsetup: {lockin.amplitude: 0.1, smu.output: on}\nsweep: {smu.V: {from: -2, to: 5, "
            "step: 0.25}}\nsettle: 0.5\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0, smu.output: off}\n")
    runs = [ran(rt, plan), ran(rt, plan.replace("plan: dirac_sweep", "plan: dirac_sweep_day2"))]
    ds = [kinds.digest(rt._run_dir(r), rt.lab) for r in runs]
    charts, lines = kinds._trends(ds)
    assert lines and "dirac_sweep, dirac_sweep_day2" in lines[0] and "center" in lines[0], lines


def test_f129_a_two_page_report_fills_page_one(tmp_path):
    """Prof. Adeyemi (F129): her group-meeting PDF ended page 1 after the gate sweep's sentence, half empty, all its
    figures on page 2."""
    from labharness.reports import pdf as P
    rt = lab(tmp_path)
    runs = adeyemi_runs(rt)
    path = report_of(rt, rt.make_report(runs=runs, title="FA-hBN-07: gate and field sweeps (group meeting)", pages=2,
                                        summary=ADEYEMI_SUMMARY))
    pages = pdf_pages(path)
    assert len(pages) == 2 and re.search(r"lockin\.X vs smu\.V", "\n".join(pages)), pages
    # where page 1's last line is (its header's span of times decides how much room the plots find): never a third
    # of the page or more left empty while page 2 has plots
    empty = P.BOTTOM - page_end(path, 0)
    assert empty < (P.BOTTOM - P.TOP) / 3, (empty, pages[0][-600:])


def page_end(path, k):
    """How far down page k (from 0) its content goes, in points from the top, its foot left out."""
    from labharness.reports import pdf as P
    streams = [zlib.decompress(m.group(1)) for m in re.finditer(rb"stream\n(.*?)\nendstream", Path(path).read_bytes(),
                                                               re.S)]
    ys = [P.PAGE_H - float(y) for y in re.findall(rb"([-\d.]+) Td", streams[k])]
    return max(y for y in ys if y <= P.BOTTOM)


def test_f081_slide_titles_keep_units_and_material_names_as_written(tmp_path):
    """Prof. Adeyemi (F081): a slide's title read 'GATE_SWEEP_FA07 · FA-HBN-07 (GRAPHENE/HBN, 20 NM HBN GATE)'."""
    rt = lab(tmp_path)
    runs = adeyemi_runs(rt)
    slides = pptx_slides(report_of(rt, rt.make_report(runs=runs, title="Group meeting", fmt="pptx"), "pptx"))
    text = "\n".join(slides)
    assert "FA-hBN-07 (graphene/hBN, 20 nm hBN gate)" in text and "FA-HBN-07" not in text, text[:1200]
    assert "GATE_SWEEP_FA07" not in text and "gate_sweep_FA07" in text


def test_f035_a_kept_fit_is_drawn_in_a_colour_its_curves_have_not(tmp_path):
    """Kenji (F035): in his figure the kept fit was dashed in its curve's orange, lost under the orange points and
    error bars, with a grey 'fit' in the legend."""
    from labharness import datatools, plotting
    from labharness.reports.chart import FIT
    rt = lab(tmp_path)
    run = imported(rt, tmp_path)
    datatools.fit_run(rt, run, "exponential", x="delay_ps", y="pp_sampleb.longname_scan1", name="decay")
    drawn = []
    real = plotting.layout

    def spy(fig):
        drawn.append(fig)
        return real(fig)
    plotting.layout = spy
    try:
        datatools.plot_runs(rt, [{"run": run, "x": "delay_ps", "y": "pp_sampleb.longname_scan1", "label": "scan 1",
                                  "style": "points", "fit": "decay"},
                                 {"run": run, "x": "delay_ps", "y": "pp_sampleb.longname_scan2", "label": "scan 2",
                                  "style": "points"}])
    finally:
        plotting.layout = real
    curves = [c for p in drawn[-1].panels for c in p.curves]
    fits = [c for c in curves if c.style == "fit"]
    assert fits and all(f.color == FIT for f in fits) and all(c.color != FIT for c in curves if c.style != "fit")
    ops = real(drawn[-1])[0]
    assert any(op[0] == "line" and op[2] == FIT and op[4] for op in ops), "the fit's own legend sample, dark"


# ------------------------------------------------------------------ the journeys, and their golden snapshots

ADEYEMI_SUMMARY = ("First transport check of FA-hBN-07 at 1.6 K: gate sweep and low-field magnetoresistance at the "
                   "charge-neutrality point.")


def adeyemi_runs(rt):
    rt.mount(None, {"id": "FA07", "name": "FA-hBN-07 (graphene/hBN, 20 nm hBN gate)", "material": "graphene/hBN"})
    gate = ran(rt, "plan: gate_sweep_FA07\nsetup: {smu.output: on, lockin.amplitude: 0.1, lockin.frequency: 17.77, "
                   "lockin.tc: 0.1}\nsweep: {smu.V: {from: -5, to: 5, step: 0.2}}\nsettle: 0.5\n"
                   "measure: [lockin.X, lockin.Y, smu.I]\nafter: {smu.V: 0, smu.output: off, lockin.amplitude: 0}\n")
    time.sleep(1.1)   # a later second: runs started in one are ordered by their names (MR_... before gate_...)
    mr = ran(rt, "plan: MR_at_Dirac_FA07\nsetup: {smu.output: on, smu.V: 1.5, lockin.amplitude: 0.1, magnet.rate: 0.5}\n"
                 "sweep: {magnet.B: {from: 0, to: 0.5, step: 0.05}}\nsettle: 1\n"
                 "measure: [lockin.X, lockin.Y, smu.I, magnet.B_actual, tc.T_sample]\n"
                 "after: {magnet.B: 0, smu.V: 0, smu.output: off, lockin.amplitude: 0}\n")
    return [gate, mr]


def journey_mei(rt, tmp_path):
    """Mei's gate sweep with a fit kept: its scan report."""
    from labharness import datatools
    run = ran(rt, "plan: dirac_sweep\nsetup: {lockin.amplitude: 0.1, smu.output: on}\nsweep: {smu.V: {from: -3, to: 5, "
                  "step: 0.2}}\nsettle: 0.5\nmeasure: [lockin.X, lockin.Y, smu.I]\n"
                  "after: {smu.V: 0, smu.output: off, lockin.amplitude: 0}\n")
    datatools.fit_run(rt, run, "lorentzian", y="lockin.X", name="dirac_peak")
    rt.write_scan_report(run, "both")
    d = rt._run_dir(run)
    return [run], {"scan.pdf": d / "report.pdf", "scan.pptx": d / "report.pptx"}


def journey_erik(rt, tmp_path):
    """Erik's ODMR and Rabi, two pages and slides."""
    runs = [ran(rt, CW), ran(rt, RABI)]
    out = rt.make_report(runs=runs, title="NV characterisation", pages=2, fmt="both")
    return runs, {"report.pdf": report_of(rt, out), "report.pptx": report_of(rt, out, "pptx")}


def journey_priya(rt, tmp_path):
    """Priya's resonator power sweep: its scan report."""
    run = ran(rt, "plan: res4G_power_sweep\nsetup: {vna.f_start: 3.995e9, vna.f_stop: 4.005e9, vna.points: 401, "
                  "vna.ifbw: 1000, vna.averages: 1, vna.rf: on}\nsweep: {vna.power: {from: -80, to: -20, step: 20}}\n"
                  "settle: 1\nmeasure: [vna.S21]\nafter: {vna.rf: off, vna.power: -60}\n")
    rt.write_scan_report(run, "both")
    d = rt._run_dir(run)
    return [run], {"scan.pdf": d / "report.pdf", "scan.pptx": d / "report.pptx"}


def journey_tomas(rt, tmp_path):
    """Tomás's MR map over the gate and the field: its scan report."""
    run = ran(rt, "plan: MR_gate_map_2K\nsetup: {smu.output: on, lockin.amplitude: 0.1, magnet.rate: 0.5}\n"
                  "sweep: {smu.V: {values: [-1.5, 0, 1.5]}, magnet.B: {from: -1, to: 1, step: 0.25}}\nsettle: 0.5\n"
                  "measure: [lockin.X, smu.I, magnet.B_actual]\n"
                  "after: {smu.V: 0, smu.output: off, magnet.B: 0, lockin.amplitude: 0}\n")
    rt.write_scan_report(run, "both")
    d = rt._run_dir(run)
    return [run], {"scan.pdf": d / "report.pdf", "scan.pptx": d / "report.pptx"}


def journey_adeyemi(rt, tmp_path):
    """Prof. Adeyemi's group-meeting report: two pages and slides."""
    runs = adeyemi_runs(rt)
    out = rt.make_report(runs=runs, title="FA-hBN-07: gate and field sweeps (group meeting)", pages=2, fmt="both",
                         summary=ADEYEMI_SUMMARY)
    return runs, {"report.pdf": report_of(rt, out), "report.pptx": report_of(rt, out, "pptx")}


JOURNEYS = {"mei": journey_mei, "erik": journey_erik, "priya": journey_priya, "tomas": journey_tomas,
            "adeyemi": journey_adeyemi}
MONTHS = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"


def normal(text):
    """A report's text as its snapshot keeps it: runs, days and times as words, and every number as # (a simulated
    reading's last digit may fall otherwise on another computer; the numbers are checked against the RunResult
    instead): what a report holds, in what order, under which words and units."""
    text = re.sub(r"\d{8}-\d{6}", "<run>", text)
    text = re.sub(r"(%s) \d{1,2}(,? \d{4})?" % MONTHS, "<day>", text)
    text = re.sub(r"\b\d{1,2}:\d\d(:\d\d)?\b", "<time>", text)
    # a span of minutes or days, one minute or day where the runs fell in one
    text = re.sub(r"<time>(?:–<time>)+", "<time>", re.sub(r"<day>(?: to <day>)+", "<day>", text))
    text = re.sub(r"made with Kelvin[^\n]*", "made with Kelvin", text)
    text = re.sub(r"\d+(?:\.\d+)?", "#", text)
    # where a line breaks follows its numbers' widths, and how many ticks an axis has its data's range: the words in
    # order, an axis's ticks as one #…, wrapped here alike every time
    text = re.sub(r"#(?:\s+#)+", "#…", " ".join(text.split()))
    return textwrap.fill(text, 110) + "\n"


def snapshot(texts):
    """A PDF's pages as one text, each page's foot left out (where a page breaks follows how long each line of
    simulated numbers came out); a deck slide by slide."""
    out = []
    for name, pages in texts.items():
        if name.endswith("pdf"):
            body = "\n".join("\n".join(line for line in page.split("\n")
                                       if "made with Kelvin" not in line and not re.match(r"page \d+ of \d+$", line))
                             for page in pages)
            out.append("=== %s\n%s" % (name, normal(body)))
        else:
            out += ["=== %s, slide %d\n%s" % (name, k, normal(t)) for k, t in enumerate(pages, 1)]
    return "".join(out)


BRAND_RGB = b"0.106 0.212 0.365 rg"   # the key numbers' colour (pdf.BRAND), at 22 pt


def pdf_tiles(path):
    """The key numbers a PDF draws under its title: large, in the accent."""
    out = []
    for m in re.finditer(rb"stream\n(.*?)\nendstream", Path(path).read_bytes(), re.S):
        try:
            ops = zlib.decompress(m.group(1))
        except zlib.error:
            continue
        for block in re.findall(rb"BT (.*?) ET", ops, re.S):
            if block.startswith(BRAND_RGB) and b" 22 Tf" in block:
                out.append("".join(s.decode("cp1252") for s in re.findall(rb"\(((?:\\.|[^\\)])*)\) Tj", block)))
    return out


def number(text):
    """A shown number's digits: '1.50002 ± 0.00003 V' -> '1.50002 ± 0.00003'; a power of ten kept."""
    m = re.match(r"\(?[-−]?\d[\d.]*(?: ± [\d.]+)?(?:\)e-?\d+)?", str(text).strip())
    return m.group(0) if m else str(text)


@pytest.mark.parametrize("who", sorted(JOURNEYS))
def test_round_3_journeys_match_their_golden_reports_and_every_number_traces_to_the_runresult(who, tmp_path):
    """Mei's gate sweep with a kept fit, Erik's ODMR and Rabi, Priya's resonator power sweep, Tomás's MR map and Prof.
    Adeyemi's group-meeting report, as round 3 made them: the PDF's and the slides' text, normalised (normal: what
    they hold, in order, its numbers as #), against the snapshot kept in tests/golden/r4_results (KELVIN_GOLDEN=write
    writes it again); and every run's headline, and every key number a report shows, is one of the run's RunResult's
    findings, digit for digit."""
    rt = lab(tmp_path)
    runs, files = JOURNEYS[who](rt, tmp_path)
    texts = {name: pdf_pages(f) if name.endswith("pdf") else pptx_slides(f) for name, f in files.items()}
    results = [R.of_run(rt._run_dir(r), rt.lab) for r in runs]
    said = {number(f.text) for res in results for f in res.findings}
    for res in results:
        if res.headline is not None:
            for name, pages in texts.items():
                assert res.headline.text in "\n".join(pages), (who, name, res.headline)
    tiles = [t for name, f in files.items() if name.endswith("pdf") for t in pdf_tiles(f)]
    assert tiles or not any(res.headline for res in results), who
    for tile in tiles:   # every key number under a report's title is one of its runs' results
        assert number(tile) in said, (who, tile, sorted(said))
    path = GOLDEN / ("%s.txt" % who)
    got = snapshot(texts)
    if os.environ.get("KELVIN_GOLDEN") == "write":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(got, encoding="utf-8", newline="\n")
    assert path.is_file(), "no snapshot for %s: KELVIN_GOLDEN=write makes it" % who
    want = path.read_text(encoding="utf-8")
    assert got == want, "%s's reports changed from their snapshot (KELVIN_GOLDEN=write keeps the new one):\n%s" % (
        who, "\n".join(difflib.unified_diff(want.splitlines(), got.splitlines(), "snapshot", "now", lineterm="")))


# ------------------------------------------------------------------ the review of 0.3.62's W3

DIRAC = ("plan: dirac_sweep\nsetup: {lockin.amplitude: 0.1, smu.output: on}\nsweep: {smu.V: {from: -3, to: 5, "
         "step: 0.2}}\nsettle: 0.5\nmeasure: [lockin.X, lockin.Y, smu.I]\n"
         "after: {smu.V: 0, smu.output: off, lockin.amplitude: 0}\n")
GATE_PLAN = "plan: %s\nsweep: {smu.V: {from: -2, to: 5, step: 0.25}}\nmeasure: [lockin.X, smu.I]\n"


def peak_at(center, reading="lockin.X", title=""):
    t = table(title or "%s vs smu.V (peak)" % reading, [["center", "%.5f V" % center], ["FWHM", "1.600 V"]])
    t.numbers = [(center, None, "V"), (1.6, None, "V")]
    return t


def digest(run_id, plan, device, tables, started, **kw):
    from labharness.reports import kinds
    return kinds.Digest(run_id, plan, "done", started, "", "29", "agent", "", "p1", "P", "d1", device, "A peak.", "",
                        tables=list(tables), **kw)


def test_review_repeated_runs_are_never_told_apart_by_a_readings_noise():
    """Review: three identical dirac_sweep runs were told apart by counter.rate, the noise of an NV counter this
    transport plan never read ('1. dirac_sweep, rate 2.816e-05 counts/s'), in the PDF's section titles, its cards, the
    runs table and the slide kickers. A reading (a count rate, a current, a lock-in's Y) is what a run found, or noise,
    never what it was at: only a temperature or a field is, beyond its noise (its drive's tolerance); a setting tells
    runs apart where its instrument is the plan's, or it is a temperature's or a field's."""
    def run(rid, at, **noise):
        p = part("dirac_sweep", [PEAK], run_id=rid)   # the plan uses lockin and smu
        p.at = at
        p.state = dict({"smu.V": (0.0, "0 V", "V", True), "tc.setpoint": (1.6, "1.6 K", "K", True),
                        "magnet.B": (0.0, "0 T", "T", True)}, **noise)
        return p
    noise = [(2.816e-5, "2.816e-05 counts/s", 1.233e-14, "12.33 fA", 1.38e-9, "1.38 nV", 1e-5, "10 µT", -30.0),
             (8.563e-5, "8.563e-05 counts/s", -8.98e-15, "-8.981 fA", 1.432e-8, "14.32 nV", -2e-5, "-20 µT", -60.0),
             (0.0, "0 counts/s", 1.612e-14, "16.12 fA", 3.44e-9, "3.442 nV", 3e-5, "30 µT", -10.0)]
    runs = [run("r%d" % k, "2026-12-23T1%d:00:00" % k,
                **{"counter.rate": (rate, rate_s, "counts/s", False), "smu.I": (i, i_s, "A", False),
                   "lockin.Y": (y, y_s, "V", False), "magnet.B_actual": (b, b_s, "T", False, 0.001),
                   "vna.power": (p, "%g dBm" % p, "dBm", True)})
            for k, (rate, rate_s, i, i_s, y, y_s, b, b_s, p) in enumerate(noise)]
    assert R.tell_apart(runs) == {"r0": "at 10:00", "r1": "at 11:00", "r2": "at 12:00"}
    # what the plan's own instrument was set to, and where the field was beyond its noise, still tell them apart
    for k, r in enumerate(runs):
        r.state["lockin.amplitude"] = (0.1 * (k + 1), "%d mV" % (100 * (k + 1)), "V", True)
    assert R.tell_apart(runs) == {"r0": "amplitude 100 mV", "r1": "amplitude 200 mV", "r2": "amplitude 300 mV"}
    runs[2].state["magnet.B_actual"] = (0.5, "500 mT", "T", False, 0.001)
    assert set(R.tell_apart(runs[1:]).values()) == {"B_actual -20 µT", "B_actual 500 mT"}


def test_review_identical_runs_on_the_simulated_lab_are_told_apart_by_when_they_ran(tmp_path):
    """Review, as found: three identical runs of one transport plan, told apart by the idle NV counter's rate."""
    rt = lab(tmp_path)
    plan = DIRAC.replace("step: 0.2", "step: 0.5")
    runs = [ran(rt, plan) for _ in range(3)]
    parts = [rt._collector().run(r, []) for r in runs]
    apart = R.tell_apart(parts)
    assert set(apart) == set(runs) and all(v.startswith(("at ", "run ")) for v in apart.values()), apart


ODMR = table("counter.contrast vs mw.frequency (dip)", [["center 1", "2.86500 GHz"], ["center 2", "2.87500 GHz"]])
ODMR.numbers = [(2.865e9, None, "Hz"), (2.875e9, None, "Hz")]


def test_review_the_recipes_headline_is_the_row_it_names_never_a_second_finding():
    """Review (on the merge with the analysis workstream): its headline names the recipe's quantity ('Dirac point',
    'lower line centre', 'slope with temperature'), the row it is (result: 'center') and the reading by its chain's
    name (R_xx); found by name alone, it was added beside its own row, so reports listed '1.50000 V Dirac point' and
    '1.50000 V center', a device's trends drew one quantity twice and Devices compared had two equal columns."""
    from labharness.reports import kinds
    hint = {"name": "Dirac point", "value": 1.5, "error": None, "unit": "V", "source": "auto", "reading": "lockin.X",
            "result": "center", "text": "1.50000 V"}
    res = R.build([peak_at(1.5)], hint=hint)
    assert [f.name for f in res.findings] == ["center", "FWHM"], res.findings
    assert (res.headline.name, res.headline.x, res.headline.kind) == ("center", "smu.V", "peak"), res.headline
    chained = peak_at(1.5, title="R_xx vs smu.V (peak)")
    chained.key = "lockin.X"
    res = R.build([chained], hint=dict(hint, reading="R_xx"))
    assert len(res.findings) == 2 and res.headline.label == "R_xx" and res.headline.name == "center", res.findings
    res = R.build([ODMR], hint={"name": "lower line centre", "value": 2.865e9, "unit": "Hz",
                                "reading": "counter.contrast", "result": "center 1"})
    assert [f.name for f in res.findings] == ["center 1", "center 2"] and res.headline.name == "center 1"
    # two runs of one measurement: one trend, not one for the recipe's name and one for the row's
    ds = [digest("r%d" % k, "dirac_sweep", "D7", [peak_at(1.5 + k * 1e-3)], "2026-12-2%dT10:00:00" % (k + 1),
                 result=R.build([peak_at(1.5 + k * 1e-3)], hint=dict(hint, value=1.5 + k * 1e-3)))
          for k in range(2)]
    charts, _ = kinds._trends(ds)
    assert [c.title for c in charts] == ["dirac_sweep: lockin.X center", "dirac_sweep: lockin.X FWHM"], \
        [c.title for c in charts]


def test_review_runs_of_one_measurement_are_one_whatever_their_plans_are_called():
    """Review (F114's class, in the paths beside the trends): Devices compared, the device and master reports' key
    numbers, a report's key numbers, its What's next and the plots a brief keeps still went by plan name, so Prof.
    Adeyemi's gate_sweep_D7 and gate_sweep_FA07 were never compared and D7's column showed its older run's centre."""
    from labharness.reports import kinds, pdf
    from labharness.reports.model import Report
    d7 = digest("a", "gate_sweep_D7", "D7", [peak_at(1.5)], "2026-12-21T10:00:00")
    d7b = digest("b", "gate_sweep_D7_day2", "D7", [peak_at(1.50001)], "2026-12-22T10:00:00")
    fa = digest("c", "gate_sweep_FA07", "FA07", [peak_at(1.62)], "2026-12-22T11:00:00")
    table_ = kinds._devices_compared([{"name": "D7"}, {"name": "FA07"}], [d7, d7b, fa]).tables[0]
    centre = [i for i, h in enumerate(table_.header) if h.endswith(" center")]
    assert len(centre) == 1, table_.header
    assert {r[0]: r[centre[0]] for r in table_.rows} == {"D7": "1.50001 V", "FA07": "1.62000 V"}, table_.rows
    assert [label for _, label in kinds._key_numbers([d7, d7b])][:1] == ["center, gate_sweep_D7_day2"]
    runs = [part(p, [peak_at(c)], run_id=r, plan_text=GATE_PLAN % p, device=dev)
            for r, p, c, dev in (("a", "gate_sweep_D7", 1.5, "D7"), ("b", "gate_sweep_D7_day2", 1.50001, "D7"),
                                 ("c", "gate_sweep_FA07", 1.62, "FA07"))]
    assert all(not label.startswith("center,") for _, label in pdf.key_numbers(runs)), pdf.key_numbers(runs)
    # D7's dead first sweep and its good one: what's next is the good one's; the brief plots the good one first, then
    # the fit kept with it, before the dead one's
    dead = part("gate_sweep_D7", [table("lockin.X vs smu.V (flat)", [["mean", "0 ± 200 pV"]])], run_id="d",
                plan_text=GATE_PLAN % "gate_sweep_D7", device="D7", next="No signal: raise the excitation.")
    good = part("gate_sweep_D7_day2", [peak_at(1.5)], run_id="g", plan_text=GATE_PLAN % "gate_sweep_D7_day2",
                device="D7", next="The peak is well resolved.")
    assert pdf._next_steps([dead, good]) == [("gate_sweep_D7_day2", "The peak is well resolved.")]
    for r in (dead, good):
        r.charts = [Chart("lockin.X", "smu.V", "V", "V", [Series("lockin.X", [0, 1], [0, 1])], reading="lockin.X")]
    good.charts.append(Chart("Kept fit “dirac”", "smu.V", "V", "V", [Series("lockin.X", [0, 1], [0, 1])]))
    report = Report("D7", "", "", "lab", True, runs=[dead, good])
    assert pdf._wanted(report, 4)[:3] == [(1, 0), (1, 1), (0, 0)], pdf._wanted(report, 4)


def test_review_the_chats_key_result_is_the_runs_whatever_a_reanalysis_shows(tmp_path):
    """Review: analyze_run's 'key result:' line was the re-analysis's own (Erik's Rabi asked of counter.signal:
    'counter.signal varies non-monotonically', not its π time), and with accept it named the old headline in the reply
    that kept a new one."""
    from labharness import datatools
    rt = lab(tmp_path)
    rabi = ran(rt, RABI)

    def key(out):
        return [line[len("key result: "):] for line in out.splitlines() if line.startswith("key result: ")]
    out = rt.analyze(rabi, column="counter.signal")
    assert key(out) == [R.of_run(rt._run_dir(rabi), rt.lab).key_result()], out
    assert key(out)[0].startswith("π time"), out
    gate = ran(rt, DIRAC)
    datatools.fit_run(rt, gate, "lorentzian", y="lockin.X", name="dirac_peak")
    out = rt.analyze(gate, column="lockin.X", model="gaussian", accept=True)
    after = R.of_run(rt._run_dir(gate), rt.lab)
    assert after.headline.source == R.ACCEPTED_FIT and key(out) == [after.key_result()], out


def test_review_a_monitoring_runs_level_heads_where_its_recipe_names_it():
    """Review (on the merge): the analysis gives a time series' pressure or temperature the role 'monitor' and its
    steady level as the headline; every monitor's number was barred, so a pump-down log had no key number anywhere. A
    monitor beside a sweep, which no recipe names, still never heads."""
    level = table("gauge.P1 vs time (steady)", [["mean", "2.000 ± 0.010 mPa"], ["drift (slope)", "1.0 ± 0.5 µPa/s"]])
    level.numbers = [(2e-3, 1e-5, "Pa"), (1e-6, 5e-7, "Pa/s")]
    hint = {"name": "mean", "value": 2e-3, "error": 1e-5, "unit": "Pa", "reading": "gauge.P1", "result": "mean"}
    res = R.build([level], roles={"gauge.P1": "monitor"}, hint=hint)
    assert res.headline is not None and res.headline.text == "2.000 ± 0.010 mPa", res.findings
    assert res.tiles() and res.key_result().startswith("mean 2.000 ± 0.010 mPa")
    drift = table("tc.T_sample vs mw.frequency (linear)", [["slope", "1.0 ± 0.1 mK/GHz"]])
    for given in (None, R.NO_HINT):
        assert R.build([drift], roles={"tc.T_sample": "monitor"}, hint=given).headline is None


def test_review_an_accepted_fits_numbers_read_in_the_unit_kelvin_spells():
    """Review (F105's µV, in the path its 'What's next' points to): a fit_run fit accepted as the run's result went
    into its analysis in 'uV', so every report's results table read 'A 5.59 ± 0.07 uV' and 'c 0.010 ± 0.002 uV'."""
    pytest.importorskip("numpy")
    from labharness import fitting
    from labharness.agent.runtime import LabRuntime
    from labharness.reports.collect import kept_table, results_tables
    f = {"name": "decay", "model": "exponential", "params": ["A", "tau", "c"], "values": [5.59, 20.0, 0.010],
         "errors": [0.07, 0.5, 0.002], "units": ["uV", "ps", "uV"], "held": [], "derived": [], "warnings": [],
         "spec": {"x": "delay_ps", "y": "pp.x"}, "x_unit": "ps", "y_unit": "uV", "n": 75, "by": "agent",
         "stored": "2026-12-23T10:20:00"}
    series = LabRuntime._fit_as_series(f, fitting)
    rows = dict(results_tables({"series": [series]})[0].rows)
    assert rows["A"] == "5.59 ± 0.07 µV" and rows["c"] == "10 ± 2 nV", rows
    assert dict(kept_table(f).rows)["A"] == rows["A"]
    res = R.build(results_tables({"series": [series]}))
    assert {f.unit for f in res.findings} <= {"µV", "ps"}, res.findings


def test_review_each_of_a_curves_rows_of_one_name_keeps_its_own_number():
    """Review: a curve's rows 'maximum', 'at smu.V', 'minimum', 'at smu.V' gave the second 'at smu.V' the first one's
    number (its text said -5.00 V, its value 0.5 V), and a device's trend over such runs plotted both as one series,
    two points a run."""
    from labharness.reports import kinds

    def curve(lo):
        t = table("lockin.X vs smu.V (structured)", [["maximum", "43.7 µV"], ["at smu.V", "500 mV"],
                                                       ["minimum", "11.0 µV"], ["at smu.V", "%.2f V" % lo]])
        t.numbers = [(43.7e-6, None, "V"), (0.5, None, "V"), (11.0e-6, None, "V"), (lo, None, "V")]
        return t
    res = R.build([curve(-5.0)])
    at = [f for f in res.findings if f.name == "at smu.V"]
    assert [(f.text, f.value) for f in at] == [("500 mV", 0.5), ("-5.00 V", -5.0)], at
    assert R.measurement(at[0]) != R.measurement(at[1])
    ds = [digest("r%d" % k, "iv", "D7", [curve(-5.0 + k)], "2026-12-2%dT10:00:00" % (k + 1)) for k in range(2)]
    charts, _ = kinds._trends(ds)
    assert charts and all(len(c.series[0].xs) == 2 for c in charts), [(c.title, c.series[0].ys) for c in charts]


def test_review_a_corrected_flag_and_a_kept_fit_refresh_the_runs_record_and_its_scan_report(tmp_path):
    """Review: a correction of the note that flagged a run bad cleared the flag but left its scan report without tiles
    and its record's result (derived.h5) saying 'flagged bad'; with automatic scan reports off, a fit kept left the
    record's result as it was."""
    from labharness import datatools, runnotes
    rt = lab(tmp_path)
    run = ran(rt, DIRAC)
    d = rt._run_dir(run)
    datatools.fit_run(rt, run, "lorentzian", y="lockin.X", name="dirac_peak")
    head = R.of_run(d, rt.lab).headline.text
    rt.annotate(run, flag="bad", text="a bad cable")
    assert R.kept_result(d).flag == "bad"
    note = runnotes.read(d)[-1]["id"]
    rt.annotate(run, text="the cable was fine", corrects=note)
    assert R.of_run(d, rt.lab).flag == "" and R.kept_result(d).flag == "", R.kept_result(d).flag
    assert R.kept_result(d).headline.text == head
    scan = "\n".join(pdf_pages(d / "report.pdf"))
    assert head in scan.split("\nResult\n")[0], scan[:800]
    rt.auto_report = "off"
    datatools.fit_run(rt, run, "gaussian", y="lockin.X", name="dirac_gauss")
    assert any(f.fit == "dirac_gauss" for f in R.kept_result(d).findings), R.kept_result(d).findings


def test_review_the_portal_says_whats_next_as_the_run_stands(tmp_path):
    """Review (F105's stale next step, in the portal): with two fits kept on Kenji's import, the Analysis pane and the
    Runs view still read 'Next: These data were imported, not measured here: fit them (fit_run) …'."""
    pytest.importorskip("mcp")
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient
    from labharness import datatools
    from labharness.web.app import create_app
    from labharness.web.settings import Settings
    from labharness.web.store import ChatStore
    rt = lab(tmp_path)
    run = imported(rt, tmp_path)
    datatools.fit_run(rt, run, "exponential", x="delay_ps", y="pp_sampleb.longname_scan1", name="decay")
    settings = Settings(tmp_path / "settings.json")
    client = TestClient(create_app(rt, settings, ChatStore(tmp_path / "chats"), hosts=["testserver"]))
    said = client.get("/api/runs/" + run, headers={"X-Kelvin-Token": settings.access_key}).json()["analysis"]["next"]
    assert said == R.of_run(rt._run_dir(run), rt.lab).next and "“decay”" in said and "fit_run)" not in said, said


def test_review_a_run_whose_recipe_names_no_headline_heads_by_the_rule():
    """Review: the analysis names no headline where its recipe has none to stand on (an ambiguous model, a structured
    curve); that barred every automatic number, so tiles, key numbers, trends and Devices compared lost a peak's
    centre. 0.3.61's rule decides then, as with no recipe at all."""
    res = R.build([PEAK], hint=None)
    assert res.headline is not None and res.headline.name == "center", res.findings
    assert res.tiles() == R.build([PEAK]).tiles() and R.key_numbers([("gate", res)])


def test_review_a_ratios_parts_are_the_readings_it_is_the_ratio_of():
    """Review: with the analysis' roles, every reading it calls 'signal' (its default) became a ratio's part once a
    ratio was found, so a lock-in's peak beside an NV contrast never headed; without them, an import's unitless
    '<file>.R_ratio' made every other column of the file a part."""
    import types
    contrast = table("counter.contrast vs mw.frequency (dip)", [["center", "2.87000 GHz"]])
    peak = table("lockin.X vs mw.frequency (peak)", [["center", "2.86000 GHz"]])
    roles = {"counter.contrast": "ratio", "counter.signal": "signal", "counter.reference": "reference",
             "lockin.X": "signal"}
    for ratios in (None, {"counter.contrast": ["counter.signal", "counter.reference"]}):
        res = R.build([contrast, peak], roles=roles, ratios=ratios)
        assert res.roles["lockin.X"] != "part" and any(f.reading == "lockin.X" for f in res.heads), (ratios, res.roles)
        assert res.roles["counter.signal"] == "part"
    analysis = {"series": [
        {"x": "delay_ps", "y": "pp.R_ratio", "kind": "linear",
         "results": [{"name": "slope", "value": "", "num": 0.01, "err": 0.001, "unit": "1/ps"}]},
        {"x": "delay_ps", "y": "pp.x_scan1", "kind": "relaxation",
         "results": [{"name": "time constant τ", "value": "", "num": 20.0, "err": 1.0, "unit": "ps"}]}]}
    rec = types.SimpleNamespace(meta={"imported": True, "status": "done"}, analysis=analysis, plan_text="",
                                columns={"axes": [{"key": "delay_ps", "unit": "ps", "kind": "imported"}],
                                         "measures": [{"key": "pp.R_ratio", "unit": ""},
                                                      {"key": "pp.x_scan1", "unit": "V"}]}, rows=[])
    res = R.of_run(Path("no-such-run"), None, rec)
    assert res.roles.get("pp.x_scan1") != "part" and res.headline.reading == "pp.x_scan1", (res.roles, res.headline)


def test_review_a_fit_kept_because_the_parabola_failed_is_never_questioned_by_its_failing():
    """Review: an issue about the automatic model's own shape ('a parabola doesn't follow its shape closely') barred
    the fit Ngozi kept of another model on the same reading, the very fit kept because the parabola failed. An issue
    about the points themselves (the edge of the sweep, a lag) still questions every fit of them."""
    from labharness import analysis
    from labharness.reports.collect import kept_table
    quad = table("lockin.X vs tc.T_sample (quadratic)", [["curvature", "1.0 ± 0.1 µV/K²"]])
    kept = kept_table(kept_fit(name="fermi_liquid"))
    rough = ("lockin.X: a parabola doesn't follow its shape closely (what it leaves runs in long stretches, 6 times "
             "the noise): its curvature is no result")
    res = R.build([quad, kept], issues=[rough], used=["lockin", "tc"])
    assert res.headline is not None and res.headline.fit == "fermi_liquid", res.findings
    assert all(f.why == R.WHY_QUESTIONED for f in res.findings if f.source == R.AUTO)
    edge = "lockin.X: the peak reaches the edge of the sweep; widen the range to see its full shape"
    assert R.build([quad, kept], issues=[edge], used=["lockin", "tc"]).headline is None
    source = Path(analysis.__file__).read_text(encoding="utf-8")   # the words are the analysis' own
    assert all(re.search(p, source) for p in R.MODEL_ONLY.pattern.split("|")), R.MODEL_ONLY.pattern
