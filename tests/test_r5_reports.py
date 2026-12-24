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
from labharness.reports.chart import Table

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
    assert part.reached and part.reached[0].startswith("smu.V: -12.05 V (planned -15 to 15 V)"), part.reached
    assert dict(part.swept())["Swept (planned)"].startswith("smu.V: -15 V to 15 V")
    scan = pdf_text(rt._run_dir(run) / "report.pdf")
    assert "Swept (planned)" in scan and "Reached" in scan and "-12.05 V" in scan, scan[-1500:]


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
    chart = next(c for c in part.charts if c.reading == "lockin.X")
    names = [s.name for s in chart.series if not s.fit]
    assert any(n.endswith("= 8 V") for n in names) and any(n.endswith("= -8 V") for n in names), names
    assert "not drawn:" in chart.caption and "of its 9 smu.V values" in chart.caption, chart.caption


def test_f211_a_ramp_sweep_is_said_in_words(tmp_path):
    """Prof. Adeyemi (F211): the ELN and provenance said "Swept: magnet.B: ramp [{'to': 1, 'rate': 0.5}], every 2"."""
    rt = lab(tmp_path)
    lines = rt._collector()._sweep_lines({"sweep": {"magnet.B": {"ramp": [{"to": 1, "rate": 0.5}, {"to": 0}],
                                                                  "every": 2}}})
    assert lines == ["magnet.B: ramp to 1 T at 0.5 T/min, then to 0 T; a point every 2 s"], lines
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
    c = Collector(rt.runs, rt.lab, lambda r: None, lambda: [before, during], lambda e: "00:00:00 " + e["message"])
    log = [text for _, text in c.report([run]).log]
    assert not any("SENS:CURR:PROT" in t for t in log) and any("OUTP ON" in t for t in log), log
