"""0.3.64 gap pass, fieldfit: units and figures the experts asked for twice. A scenario per item (Kenji's stage delay
declared once, log axes in report charts, Tom's stabilize-at-value plan, PDF glyphs), then a small corpus per class."""
import math
import re
from pathlib import Path

import pytest

from labharness import stepresponse, units
from labharness.reports import pdf
from labharness.reports.chart import Chart, Series, layout, log_axes

def lab(tmp_path, answers=80):
    pytest.importorskip("numpy")
    pytest.importorskip("h5py")
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    return LabRuntime(build_virtual_lab(seed=7), ScriptedApprover([True] * answers), tmp_path / "data")


def _pp_files(folder, n=3, t0=12.3, tau_ps=12.0, per=6.6713):
    """Kenji's LabVIEW pump-probe scans: position in mm, X and Y in V, a decay of tau_ps after t0."""
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for k in range(n):
        lines = ["# LabVIEW pump-probe v3.2, scan %d" % (k + 1), "position_mm,X_V,Y_V"]
        for i in range(100):
            x = 11.55 + 0.1575 * i
            d = (x - t0) * per
            y = (2e-6 * math.exp(-d / tau_ps) if d > 0 else 0.0) + 1e-9 * ((i * 7 + k) % 5 - 2)
            lines.append("%.4f,%.6e,%.6e" % (x, y, 0.1 * y))
        p = folder / ("pp_scan%d.csv" % (k + 1))
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        out.append(str(p))
    return out


# ------------------------------------------------------------------ 1. a stage's delay, declared once (Kenji)

def test_kenji_delay_declared_once_reaches_import_fit_plot_export_and_card(tmp_path):
    from labharness import datatools
    rt = lab(tmp_path)
    said = datatools.set_conversion(rt, "stage.position", to="delay", unit="ps", t0="12.3 mm", passes=2)
    assert "delay (ps) = (stage.position - 12.3 mm) × 6.671 ps/mm" in said, said
    files = _pp_files(tmp_path / "old")
    out = rt.import_data(files, name="GaAs_pp")
    assert "delay (ps)" in out and "tau = 1.78" not in out, out
    run = re.search(r"as run (\S+):", out).group(1)
    assert re.search(r"tau[ =]+1[12]\.\d+ ?± ?[\d.]+ ps", out), out   # the auto-fit in ps, not mm
    assert " mm" not in re.search(r"assessment: (.*)", out).group(1), out
    fit = datatools.fit_run(rt, run, model="exp_irf", y="pp_scan1.x_v", keep=False)
    text = fit[1] if isinstance(fit, tuple) else fit
    assert re.search(r"tau = 1[12]\.\d+ ± [\d.]+ ps", text), text
    png, cap = datatools.plot_runs(rt, [{"run": run, "y": "pp_scan1.x_v"}])
    assert "delay (ps)" in cap or "vs delay" in cap, cap
    exported = datatools.export_run(rt, run, "csv")
    csv = Path(re.search(r"\s(\S+data\.csv)", exported).group(1)).read_text(encoding="utf-8-sig").splitlines()
    assert "delay" in csv[0] and "position" in csv[0], csv[0]
    # a live plan that sweeps the stage in mm: its approval card says the delay in ps beside the mm
    rt.run("plan: stage_scan\nsetup: {lockin.amplitude: 0.01}\nsweep:\n  stage.position: {from: 11.55, to: 13.05, "
           "step: 0.5}\nmeasure: [lockin.X]\n")
    cards = "\n".join(str(r) for r in rt.gate.approver.requests)
    assert re.search(r"stage\.position: now .*uses 11\.55 … 13\.05 mm \(delay -5\.0\d* … 5\.0\d* ps\)", cards), cards
    src = datatools.Source(rt, "last")   # the live run's fits and plots take the delay as their x
    assert datatools._default_x(src, "lockin.X") == "stage.delay" and src.units["stage.delay"] == "ps"


def test_kenji_card_conversion_key_is_read_like_set_conversion(tmp_path):
    from labharness import datatools
    rt = lab(tmp_path)
    inst = rt.lab.instruments["stage"]
    inst.card.data.setdefault("parameters", {}).setdefault("position", {})["convert"] = {
        "to": "delay", "unit": "ps", "t0": 12.3, "passes": 2}
    inst.card.data["parameters"]["position"].setdefault("unit", "mm")
    got = datatools.declared(rt)
    assert [c.key for c in got] == ["stage.delay"] and abs(got[0].per - 6.6713) < 1e-3


@pytest.mark.parametrize("spec,unit,at,want", [
    ({"to": "delay", "unit": "ps", "t0": "12.3 mm", "passes": 2}, "mm", 13.3, 6.6713),
    ({"to": "delay", "unit": "ps", "t0": 12.3, "per": "6.6713 ps/mm"}, "mm", 13.3, 6.6713),
    ({"to": "delay", "unit": "fs", "t0": "12.3 mm", "passes": 1}, "mm", 12.4, 333.564),
    ({"to": "delay", "unit": "ps", "t0": "12300 um", "per": "3.33564 ps/mm"}, "mm", 13.3, 3.33564),
    ({"to": "delay", "unit": "ns", "t0": 0, "per": "6.6713 ps/mm"}, "mm", 1000.0, 6.6713),
])
def test_corpus_conversion_values(spec, unit, at, want):
    c = units.conversion("stage.position", spec, unit)
    assert abs(c.apply(at) - want) < 1e-3 * want
    assert c.key == "stage.delay"
    imp = units.conversion_for("position", "um", [c])   # an import's column in µm takes it, in its own unit
    assert imp is not None and abs(imp.apply(at * 1000) - want) < 1e-3 * want


@pytest.mark.parametrize("bad", [{"unit": "ps"}, {"to": "delay"}, {"to": "delay", "unit": "ps", "per": 0},
                                 {"to": "delay", "unit": "V", "passes": 2}])
def test_corpus_conversion_refuses_what_it_cannot_tell(bad):
    with pytest.raises(units.UnitError):
        units.conversion("stage.position", bad, "mm")


# ------------------------------------------------------------------ 2. log axes in report charts (Ravi, Jordan, Priya)

def _m(t, s):
    return pdf.measure(t, s)


def test_log_axes_rule_routes_every_report_chart():
    f = [10 * 10 ** (i / 10) for i in range(21)]   # Jordan: 10 Hz -> 1 kHz, log-spaced
    jordan = Chart("lockin.R", "lockin.frequency", "Hz", "V",
                   [Series("R", f, [1e-3 * (1 + 0.1 * i) for i in range(21)])])
    assert log_axes(jordan).x_log and not log_axes(jordan).y_log
    assert [lab for _, lab in layout(jordan, 300, 200, _m).x_ticks] == ["10", "100", "1000"]
    v = [-1 + 0.1 * i for i in range(21)]   # Ravi: a diode's current through zero, over decades
    ravi = Chart("smu.I", "smu.V", "V", "A", [Series("I", v, [1e-12 * (math.exp(x / 0.06) - 1) for x in v])])
    g = layout(ravi, 300, 200, _m)
    assert log_axes(ravi).y_abs and g.title.startswith("|smu.I|"), g.title
    assert all(re.fullmatch(r"1e-?\d+|0\.0*1|10*", lab) for _, lab in g.y_ticks), g.y_ticks
    p = [1e-18 * 10 ** (i / 4) for i in range(25)]   # Priya: Qi against power in W over six decades
    priya = Chart("Qi", "vna.power", "W", "", [Series("Qi", p, [1e5 * (1 - 0.5 / (1 + i)) for i in range(25)])])
    assert log_axes(priya).x_log


@pytest.mark.parametrize("xs,ys,unit,xlog,ylog", [
    ([1 + i for i in range(100)], [2.0 * i for i in range(100)], "V", False, False),   # linear sweep, x > 0
    ([-1 + 0.1 * i for i in range(21)], [1e-6 * (-1 + 0.1 * i) for i in range(21)], "A", False, False),  # a resistor
    ([1 + i for i in range(20)], [10 ** (-i / 3) for i in range(20)], "V", False, True),   # a decay over decades
    ([10 ** (i / 5) for i in range(16)], [1.0 + i for i in range(16)], "V", True, False),   # log-spaced sweep
    ([float(i) for i in range(50)], [math.sin(i) for i in range(50)], "V", False, False),
    ([10 ** (i / 5) for i in range(16)], [-50 + i for i in range(16)], "dBm", True, False),   # dB stays linear
])
def test_corpus_log_rule(xs, ys, unit, xlog, ylog):
    c = log_axes(Chart("y", "x", "", unit, [Series("y", xs, ys)]))
    assert (c.x_log, c.y_log) == (xlog, ylog)


def test_pdf_plot_draws_log_y_like_layout(tmp_path):
    v = [-1 + 0.1 * i for i in range(21)]
    ravi = Chart("smu.I", "smu.V", "V", "A", [Series("I", v, [1e-12 * (math.exp(x / 0.06) - 1) for x in v])])
    c = pdf.Canvas()
    pdf.plot(c, ravi, 50, 50, 250)
    body = b"\n".join(c.ops)
    assert b"|smu.I|" in body and b"1e-9" in body, body[:400]


# ------------------------------------------------------------------ 3. stabilize at each set point (Tom)

TOM = """plan: tc_stability_10_15K
setup: { tc.heater_range: medium }
sweep:
  tc.setpoint:
    values: [10, 15]
    stabilize: { read: tc.T_sample, within: 0.01, for: 30, timeout: 600, near: 0.02 }
time: { every: 1, for: 40 }
measure: [tc.T_sample]
"""


def test_tom_stabilize_at_each_value_gives_settle_rms_drift_in_assessment_and_report(tmp_path):
    rt = lab(tmp_path)
    out = rt.run(TOM)
    run = re.search(r"run (\d{8}-\d{6}-[\w.-]+) (done|stopped)", out).group(1)
    desc = " ".join(rt.describe_run(run).split())   # its YAML wraps long lines
    assert re.search(r"tc\.T_sample at each set point: at 10 K: stable within 10 mK after \d+(\.\d+)? s; then rms "
                     r"[\d.]+ [µm]K, drift -?[\d.]+ [µm]K/min over 40 s", desc), desc
    assert "Measure a quantity of the sample" not in desc, desc
    from test_r5_reports import pdf_text
    text = " ".join(pdf_text(rt._run_dir(run) / "report.pdf").split())
    assert "at each set point" in text and "stable within 10 mK" in text and "drift" in text, text[:1500]
    first = rt._collector().run(run, []).charts[0]   # the read-back against time, each set point dashed
    assert (first.reading, first.x_key) == ("tc.T_sample", "t") and first.series[1].name == "set point"


def test_corpus_held_legs_numbers():
    rows, meta = [], {"stabilized": []}
    t = 100.0
    for v, slope, noise in ((10.0, 0.001, 0.002), (15.0, -0.002, 0.001)):
        meta["stabilized"].append({"read": "T", "settled": True, "after_s": 60.0, "axis": "sp", "value": v, "t": t,
                                   "within": 0.01, "hold_s": 30})
        for i in range(61):
            rows.append({"t": t + i, "sp": v, "T": v + slope * i / 60.0 + noise * (1 if i % 2 else -1)})
        t += 200
    legs = stepresponse.held_legs(rows, meta)
    assert [g["target"] for g in legs] == [10.0, 15.0]
    for g, (slope, noise) in zip(legs, ((0.001, 0.002), (-0.002, 0.001))):
        assert abs(g["drift"] - slope) < 2e-4 and abs(g["rms"] - noise) < 3e-4 and g["settle"] == 60.0
    assert "stable within 10 mK after 60 s" in stepresponse.sentence(legs, "T", "K")


# ------------------------------------------------------------------ 4. PDF glyphs (ħ, ⊙, ⊗ ...)

LABELS = ["ħω (meV)", "M⊙", "exp ⊗ IRF fit, τ = 7.8 ± 0.2 ps", "ℏ/2e", "R ∝ T²", "∂R/∂T", "∇·E", "x ≠ 0",
          "a ≡ b", "n ∈ ℕ"[:5], "⟨n⟩", "Δf ≈ 1 kHz", "T ≤ 4 K", "1/√Hz", "∞"]


@pytest.mark.parametrize("label", LABELS)
def test_corpus_figure_label_never_prints_a_question_mark(label):
    for font in ("regular", "serif", "bold"):
        parts = pdf._parts(label, font)
        assert all(b"?" not in data for _, data, _ in parts), (label, font, parts)
        assert pdf.measure(label, 10, font) > 0
    assert b"?" not in pdf.encode(label)   # Courier and the PDF's metadata spell it


def test_report_pdf_carries_the_drawn_glyph_font(tmp_path):
    c = pdf.Canvas()
    c.text(50, 50, "ħω and M⊙ and exp ⊗ IRF", 10, pdf.SERIF)
    path = tmp_path / "g.pdf"
    pdf.write_pdf_pages([c], path, "glyphs")
    data = path.read_bytes()
    assert b"/Subtype /Type3" in data and b"/hbar" in data and b"/odot" in data
    import zlib
    body = b"".join(zlib.decompress(m) for m in re.findall(rb"stream\n(.*?)\nendstream", data, re.S)
                    if m[:1] == b"x")
    assert b"/F7" in body and b"\\304" in body or b"\xc4" in body, body[:300]


def test_plot_runs_pdf_draws_hbar_and_odot():
    pytest.importorskip("numpy")   # plotting's layout: CI's core job has no NumPy
    from labharness import plotting
    fig = plotting.Figure([plotting.Panel([plotting.Curve([1, 2, 3], [1, 4, 9], "M⊙ vs ħω")], "ħω", "meV",
                                          "M⊙", "")], "ħ ⊙")
    data = plotting.to_pdf(fig)
    assert b"/Subtype /Type3" in data and b"/hbar" in data and b"/odot" in data
