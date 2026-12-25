"""0.3.64 gap pass, headlines a person would choose (round 6: Larsen, Prof. Adeyemi, Mei, Elena). Each class decided
in one place: a curve's plainest numbers lead (its levels at the ends, their ratio), a plan may declare its key result,
a flank is judged against the peak a recent run found, a sample's kind names its peak on every surface, a steady
table leads with its mean, and a weighted fit's chi-squared says the sigma behind it."""
import re

import pytest

np = pytest.importorskip("numpy")

from labharness import analysis_recipes  # noqa: E402
from labharness.analysis import analyze_run  # noqa: E402
from labharness.reports import collect  # noqa: E402
from labharness.reports.chart import Table, picks  # noqa: E402
from labharness.reports.result import build  # noqa: E402

DONE = {"status": "done"}
TSET = [{"key": "tc.setpoint", "unit": "K", "kind": "instrument"}]
RT = [{"key": "tc.T_sample", "unit": "K", "kind": "scalar"}, {"key": "R_xx", "unit": "Ohm", "kind": "scalar"}]
GATE = [{"key": "smu.V", "unit": "V", "kind": "instrument"}]
LOCKIN = [{"key": "lockin.X", "unit": "V", "kind": "scalar"}]


def rt_rows(seed, curve):
    rng = np.random.default_rng(seed)
    t = np.linspace(1.6, 18, 45)
    r = curve(t) + rng.normal(0, 0.1, t.size)
    return [{"i": i, "tc.setpoint": float(x), "tc.T_sample": float(x), "R_xx": float(y)}
            for i, (x, y) in enumerate(zip(t, r))]


def lead(a):
    return next(s for s in a["series"] if s.get("lead"))


CURVES = [lambda t: 289.5 - 0.0755 * (t - 1.6) ** 2, lambda t: 220 + 0.0755 * (t - 1.6) ** 2,
          lambda t: 300 - 0.3 * (t - 1.6) ** 1.6]


# ------------------------------------------------------------------ 1. the plainest numbers lead; a plan's key heads

@pytest.mark.parametrize("seed", range(3))
@pytest.mark.parametrize("curve", range(len(CURVES)))
def test_bank_a_curving_r_of_t_leads_with_its_ends_never_a_curvature(seed, curve):
    """Larsen (F237): a teaching R(T) headed '76 ± 4 mΩ/K² curvature', then '-42.4 nV/K mean slope, 740 pV/K²
    curvature'. A student needs R at base, R at the top and their ratio: those lead, the curvature comes last."""
    rows = rt_rows(seed, CURVES[curve])
    a = analyze_run(rows, TSET, RT, DONE, readbacks={"tc.setpoint": "tc.T_sample"})
    s = lead(a)
    if s["kind"] != "quadratic":
        return
    names = [r["name"] for r in s["results"]]
    assert names[0] == "at tc.T_sample = 1.6 K" and names[1] == "at tc.T_sample = 18 K", names
    assert names[2].startswith("ratio of its ends"), names
    assert not any(n.startswith("curvature") for n in names[:-1]), names   # last, where there is one
    assert a["headline"]["name"] == "R at base", a["headline"]
    assert a["headline"]["value"] == pytest.approx(rows[0]["R_xx"]), a["headline"]


@pytest.mark.parametrize("key, want", [("R at the top", "at tc.T_sample = 18 K"), ("ratio", "ratio of its ends"),
                                       ("R at base", "at tc.T_sample = 1.6 K"), ("mean slope", "mean slope"),
                                       ("curvature", "curvature")])
def test_a_plans_declared_key_result_heads(key, want):
    """Larsen: 'Let the procedure declare its key result.' analysis: {key: ...} picks the headline among its results."""
    rows = rt_rows(1, CURVES[0])
    a = analyze_run(rows, TSET, RT, dict(DONE, analysis={"key": key}), readbacks={"tc.setpoint": "tc.T_sample"})
    assert a["headline"]["result"].startswith(want), a["headline"]
    assert a["context"]["key"] == key


def test_a_plans_key_is_part_of_its_analysis_section():
    from labharness.plans import _analysis
    errors = []
    assert _analysis({"type": "rt", "key": "R at base"}, errors) == {"type": "rt", "key": "R at base"} and not errors
    _analysis({"keys": "x"}, errors)
    assert errors and "key" in errors[0]


def test_default_headline_is_never_a_curvature_on_a_generic_curve():
    """Without a recipe of its own, the first result with an error leads: a curving rise's level at its low end."""
    rng = np.random.default_rng(3)
    v = np.linspace(0, 5, 40)
    rows = [{"i": i, "smu.V": float(x), "lockin.X": float(1e-6 * (1 + 0.2 * x * x) + rng.normal(0, 2e-9))}
            for i, x in enumerate(v)]
    a = analyze_run(rows, GATE, LOCKIN, dict(DONE, analysis={"type": "generic"}))
    if lead(a)["kind"] == "quadratic" and a["headline"]:
        assert "curvature" not in a["headline"]["name"], a["headline"]


def test_report_key_numbers_of_a_curving_rise_lead_with_its_ends():
    """The report's key numbers read the same results in order (chart.picks): its ends first, never the curvature."""
    t = Table(["Quantity", "Value"], [["at tc.T_sample = 1.6 K", "289.5 ± 0.1 Ω"], ["at tc.T_sample = 18 K",
                                                                                 "269.2 ± 0.1 Ω"],
                                      ["ratio of its ends (at 18 K / at 1.6 K)", "0.9297"],
                                      ["mean slope (its ends)", "-1.241 ± 0.008 Ω/K"],
                                      ["curvature (half of d²y/dx²)", "-0.0754 ± 0.0007 Ω/K²"]],
              "R_xx vs tc.T_sample (quadratic)")
    got = [p[1] for p in picks([t])]
    assert got[0] == "at tc.T_sample = 1.6 K" and got[-1].startswith("curvature"), got


# ------------------------------------------------------------------ 2. a flank against the peak just measured

PEAK = {"run_id": "20261224-130100-peak_full", "at": "13:01", "x": "smu.V", "y": "lockin.X",
        "readings": ["lockin.X", None], "kind": "peak", "center": 1.5, "width": 0.2, "unit": "V"}


def flank_rows(seed, lo=1.1, hi=1.45):
    rng = np.random.default_rng(seed)
    v = np.linspace(lo, hi, 30)
    return [{"i": i, "smu.V": float(x), "lockin.X": float(1e-5 / (1 + ((x - 1.5) / 0.1) ** 2) + rng.normal(0, 2e-8))}
            for i, x in enumerate(v)]


@pytest.mark.parametrize("seed", range(3))
def test_bank_a_flank_is_judged_against_the_recent_peak(seed):
    """Prof. Adeyemi (F131): 'lockin.X is linear in smu.V ... The response is linear; extend the range'. The data were
    the rising half of the peak at 1.5 V measured minutes earlier: said so, no headline, never 'extend the range'."""
    a = analyze_run(flank_rows(seed), GATE, LOCKIN, dict(DONE, recent_peak=PEAK))
    assert "the rising flank of the peak at 1.5 V measured at 13:01" in a["assessment"], a["assessment"]
    assert a["headline"] is None, a["headline"]
    assert "extend the range" not in a["next"] and "20261224-130100-peak_full" in a["next"], a["next"]
    b = analyze_run(flank_rows(seed, 1.55, 1.9), GATE, LOCKIN, dict(DONE, recent_peak=PEAK))
    assert "falling flank" in b["assessment"], b["assessment"]


def test_a_sweep_across_or_far_from_the_peak_is_no_flank():
    for lo, hi in ((1.0, 2.0), (3.0, 4.0)):
        a = analyze_run(flank_rows(1, lo, hi), GATE, LOCKIN, dict(DONE, recent_peak=PEAK))
        assert "flank" not in a["assessment"], a["assessment"]
    a = analyze_run(flank_rows(1), GATE, LOCKIN, DONE)   # no recent peak: as before
    assert "flank" not in a["assessment"]


def test_recent_peak_is_found_from_the_devices_runs(tmp_path):
    """context.recent_peak reads the run folders: the same device and x, a peak found, within hours; the engine
    passes it to the analysis."""
    pytest.importorskip("h5py")
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")
    rt.auto_report = "off"
    full = rt.run("plan: peak_full\nsetup: {smu.output: on, lockin.amplitude: 0.01}\n"
                  "sweep: {smu.V: {from: 0, to: 3, points: 61, settle: 0.5}}\nmeasure: [lockin.X]\n")
    part = rt.run("plan: flank\nsetup: {smu.output: on, lockin.amplitude: 0.01}\n"
                  "sweep: {smu.V: {from: 1.0, to: 1.45, points: 25, settle: 0.5}}\nmeasure: [lockin.X]\n")
    if "peak" not in full.split("assessment:")[1].split("\n")[0]:
        pytest.skip("the virtual lab's lock-in shows no peak along smu.V here")
    assert "flank of the peak" in part and "extend the range" not in part, part


# ------------------------------------------------------------------ 3. one name for a sample's peak

def kept_fit(name="petrova_lorentz"):
    return {"name": name, "model": "lorentzian", "params": ["x0", "gamma", "A", "c"],
            "values": [1.5, 0.1, 1e-5, 0.0], "errors": [0.001, 0.002, 1e-7, 1e-8], "units": ["V", "V", "V", "V"],
            "spec": {"x": "smu.V", "y": "lockin.X"}, "x_unit": "V", "y_unit": "V", "n": 61, "chi2_red": 1.1,
            "weighted": True}


def test_a_kept_fit_names_its_centre_as_the_sample_kind_does():
    """Mei (w64 merge): on graphene the automatic analysis says 'Dirac point' while a kept fit said 'peak centre
    (x0)'. One rule (analysis_recipes.headline_name) for both."""
    assert analysis_recipes.headline_name("gate_sweep", "peak centre", "graphene on hBN") == "Dirac point"
    assert analysis_recipes.headline_name("gate_sweep", "peak centre", "NbN film") == "peak centre"
    f = kept_fit()
    lead, _ = collect.kept_named(f, "gate_sweep", "graphene")
    assert lead == "Dirac point (x0)", lead
    lead, _ = collect.kept_named(f, "gate_sweep", "")
    assert lead == "peak centre (x0)", lead
    t = collect.kept_table(f, "gate_sweep", "monolayer graphene")
    assert t.rows[0][0] == "Dirac point (x0)", t.rows
    assert collect.material_of({"context": {"material": "graphene"}}) == "graphene"


def test_the_analysis_records_the_material_its_names_follow():
    rng = np.random.default_rng(5)
    v = np.linspace(-3, 3, 61)
    rows = [{"i": i, "smu.V": float(x), "lockin.X": float(1e-4 / (1 + ((x - 0.4) / 0.8) ** 2) + 2e-5 +
                                                         rng.normal(0, 3e-7))} for i, x in enumerate(v)]
    rows = [dict(r, **{"smu.I": 1e-12}) for r in rows]
    a = analyze_run(rows, GATE, LOCKIN + [{"key": "smu.I", "unit": "A", "kind": "scalar"}],
                    dict(DONE, material="graphene", guards=["smu.I"]))
    assert a["headline"]["name"] == "Dirac point" and a["context"]["material"] == "graphene"
    assert collect.material_of(a) == "graphene"


# ------------------------------------------------------------------ 4. a steady table leads with its mean

def test_drift_in_time_never_leads_a_steady_table():
    """A map's rows held steady list their mean first, never 'drift in time' (w64 merge: not in SECONDARY)."""
    def row(g, mean):
        return {"y": "lockin.X", "x": "delay.t", "kind": "steady", "group": g, "summary": "steady",
                "results": [{"name": "mean", "value": "%g V" % mean, "num": mean, "err": 1e-3, "unit": "V"},
                            {"name": "noise (rms)", "value": "3 mV", "num": 3e-3, "err": None, "unit": "V"},
                            {"name": "drift in time", "value": "2 µV/s", "num": 2e-6, "err": 3e-6, "unit": "V/s"}]}
    tables = collect.results_tables({"series": [row("smu.V = 0 V", 1.0), row("smu.V = 1 V", 1.1)]})
    header = next(t.header for t in tables if len(t.header) > 2)
    assert header[1].startswith("mean") and "drift in time" in collect.numbers.SECONDARY, header


# ------------------------------------------------------------------ 5. the sigma behind each chi-squared

@pytest.mark.parametrize("spec, f_sigma, want", [({"sigma": 4}, None, "(σ 4 Ω per point)"),
                                                 ({"sigma": "R_err"}, None, "(σ from R_err)"),
                                                 ({}, [2.0, 2.0], "(σ 2 Ω per point)"),
                                                 ({}, [0.5, 2.0], "(σ 500 mΩ to 2 Ω per point)")])
def test_a_weighted_fits_chi_squared_says_its_sigma(spec, f_sigma, want):
    """Elena (F082): 'reduced chi-squared 0.6795' with no sigma behind it."""
    f = {"chi2_red": 0.6795, "weighted": True, "y_unit": "Ohm", "spec": spec, "sigma": f_sigma}
    name, value = collect._goodness(f)
    assert name == "reduced chi-squared" and value.startswith("0.6795") and value.endswith(want), value
    assert collect._goodness({"chi2_red": 1.2, "weighted": True})[1] == "1.2"
