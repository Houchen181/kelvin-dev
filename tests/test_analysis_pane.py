"""The Analysis pane after the overnight user test of Kelvin 0.3.32 (2026-10-30): a symmetrized curve counts each point
once, the CSV has every curve, units follow expressions and steps, a fit takes start and held values, i, t and repeat
are columns to choose, the server draws a map a curve per outer value (for the API and Kelvin's tool alike), a kept
fit records what made it, and a chat made elsewhere reaches the sidebar. Since 2026-11-03 the pane itself has no
fields: its analysis subagent decides (test_analysis_subagent.py); the routes stay for the phones."""
import asyncio
import re

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("h5py")
pytest.importorskip("mcp")
pytest.importorskip("starlette")

from starlette.testclient import TestClient  # noqa: E402

from labharness import ScriptedApprover, datatools, fitting, units  # noqa: E402
from labharness._version import __version__  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from labharness.agent.server import build_server  # noqa: E402
from labharness.web.agent import ChatAgent  # noqa: E402
from labharness.web.app import STATIC, create_app  # noqa: E402
from labharness.web.settings import Settings  # noqa: E402
from labharness.web.store import ChatStore  # noqa: E402
from labharness.workbench import AnalysisError, columns, compute, keep, step, table  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402
from test_web import Scripted  # noqa: E402

GATE = ("plan: gate\nsetup: {lockin.amplitude: 0.05, smu.output: on}\nsweep: {smu.V: {from: 0, to: 3, points: 61}}\n"
        "settle: 0.5\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0}")
MAP = ("plan: map\nsetup: {lockin.amplitude: 0.05, smu.output: on, magnet.rate: 0.5}\n"
       "sweep:\n  magnet.B: {values: [0, 0.5, 1]}\n  smu.V: {from: 0, to: 3, step: 0.1}\nsettle: 0.5\n"
       "measure: [lockin.X]\nafter: {smu.V: 0, magnet.B: 0}")
LOOP = ("plan: loop\nsetup: {lockin.amplitude: 0.05, smu.output: on, magnet.rate: 0.5}\n"
        "sweep: {magnet.B: {from: -1, to: 1, step: 0.05, back: true}}\nsettle: 0.5\nmeasure: [lockin.X]\n"
        "after: {magnet.B: 0}")
REPEATED = ("plan: repeated\nsetup: {lockin.amplitude: 0.05, smu.output: on}\n"
            "sweep: {smu.V: {from: 0, to: 3, points: 11}}\nrepeat: 3\nsettle: 0.5\nmeasure: [lockin.X]\nafter: {smu.V: 0}")
VNA = ("plan: vna\nsetup: {vna.rf: on, vna.power: -20, vna.f_start: 3.99e9, vna.f_stop: 4.01e9, vna.points: 401}\n"
       "measure: [vna.S21]")
JS = (STATIC / "app.js").read_text(encoding="utf-8")
PAGE = (STATIC / "index.html").read_text(encoding="utf-8")


@pytest.fixture
def rt(tmp_path):
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 200), tmp_path / "data")


def last(rt):
    return rt.pick_runs(last=1)[-1]


def fit_of(out, curve=0):
    f = out["curves"][curve]["fit"]
    assert not f.get("error"), f.get("error")
    return {p["name"]: p for p in f["params"]}


def portal(rt, tmp_path, store=None):
    settings = Settings(tmp_path / "settings.json")
    client = TestClient(create_app(rt, settings, store or ChatStore(tmp_path / "chats"), hosts=["testserver"]))
    return client, {"X-Kelvin-Token": settings.access_key}


def _js(name):
    """One function of app.js, by its name."""
    start = JS.index("function %s(" % name)
    return JS[start:JS.index("\n  }\n", start)]


# ------------------------------------------------------------------ 1. symmetrize counts each point once

def test_a_symmetrized_curve_keeps_one_point_per_x_so_a_fit_s_errors_are_not_shrunk(rt):
    up = np.linspace(-1, 1, 41)
    x = np.concatenate([up, up[::-1][1:] + 0.002])   # a loop: the way back a little off the way up
    y = 2 + 0.2 * x ** 2 + 0.05 * x
    for op, odd in (("symmetrize", False), ("antisymmetrize", True)):
        sx, sy, _, _, _, _ = step(np, x, y, "T", "V", "B", "R", {"op": op})
        assert sx.min() >= 0 and len(set(np.round(np.abs(sx), 9))) == sx.size   # each |x| once, never x and -x
        assert sx.size <= 42 and (sx.min() > 0 if odd else True)
        assert np.allclose(sy, 0.05 * sx if odd else 2 + 0.2 * sx ** 2, atol=1e-3)
    rt.run(LOOP)
    run = last(rt)
    model = {"model": "R0*(1 + a*x**2)", "start": {"R0": 1e-5, "a": 0.1}}
    raw = compute(rt, {"runs": [run], "x": "magnet.B", "y": "lockin.X", "fit": model})
    sym = compute(rt, {"runs": [run], "x": "magnet.B", "y": "lockin.X", "steps": [{"op": "symmetrize"}], "fit": model})
    assert raw["curves"][0]["n"] == 81 and sym["curves"][0]["n"] == 21   # -1 → 1 → -1 T by 0.05 T: 0 … 1 T once
    a_raw, a_sym = fit_of(raw)["a"], fit_of(sym)["a"]
    assert a_sym["value"] == pytest.approx(a_raw["value"], rel=1e-2)
    assert a_sym["error"] > 0.8 * a_raw["error"]   # counting x and -x both made it 0.6 times as large


# ------------------------------------------------------------------ 2. the CSV has every curve

def test_the_csv_has_every_curve_not_only_the_ones_drawn(rt, tmp_path, monkeypatch):
    rt.run(MAP)
    run = last(rt)
    spec = {"runs": [run], "x": "magnet.B", "y": "lockin.X"}   # a curve per gate voltage: 31 of them
    drawn = compute(rt, spec)
    assert len(drawn["curves"]) == 24 and "31 curves; the first 24 are drawn" in drawn["notes"]
    _, text = table(rt, spec)
    head = text.splitlines()[0].split(",")
    assert len(head) == 62 and head[-1].endswith("smu.V = 3 V)")
    client, h = portal(rt, tmp_path)
    r = client.post("/api/analysis/csv", json={"spec": spec}, headers=h)
    assert r.status_code == 200 and len(r.text.splitlines()[0].split(",")) == 62
    monkeypatch.setattr("labharness.workbench.MAX_TABLE", 10)   # more than a CSV takes: said, never cut short
    with pytest.raises(AnalysisError, match="31 curves"):
        table(rt, spec)


# ------------------------------------------------------------------ 3. units

def test_units_follow_expressions_scales_and_derivatives(rt):
    rt.run(GATE)
    run = last(rt)

    def unit(y, steps=(), x="smu.V"):
        out = compute(rt, {"runs": [run], "x": x, "y": y, "steps": list(steps)})
        return out["axes"]["y_unit"], out["notes"]
    assert unit("lockin.X / 1e-6") == ("µV", []) and unit("lockin.X * 1e6") == ("µV", [])
    assert unit("sqrt(lockin.X**2 + lockin.X**2)") == ("V", []) and unit("lockin.X / smu.I") == ("Ω", [])
    assert unit("deriv(lockin.X, smu.V)") == ("", [])   # V/V: a ratio, truly without a unit
    assert unit("lockin.X", [{"op": "deriv"}]) == unit("deriv(lockin.X, smu.V)")   # the step and the expression agree
    assert unit("lockin.X", [{"op": "deriv"}, {"op": "deriv"}], x="smu.V * 1e3")[0] == "V/mV²"
    assert unit("lockin.X", [{"op": "scale", "factor": 1e6}])[0] == "µV"
    assert unit("lockin.X", [{"op": "normalize"}, {"op": "scale", "factor": 100, "offset": -100}])[0] == "%"
    said, notes = unit("lockin.X / 100")   # a gain, or volts to hV by hand: a power of ten no prefix says
    assert said == "" and notes == ["the unit of y (lockin.X / 100) can't be told: a scale step's unit gives it"]
    assert unit("lockin.X / 2e-8") == ("V", [])   # any other number is a pure number, as in fit_run (0.3.61)
    # a unit given with a factor is the person's word on the result's, said where Kelvin reads another (0.3.61)
    assert unit("lockin.X", [{"op": "scale", "factor": 5e7, "unit": "Ω"}]) == (
        "Ω", ["lockin.X × 5e+07 would be in V; taken to be in Ω as the scale step gives it"])
    peak = fit_of(compute(rt, {"runs": [run], "y": "lockin.X / 1e-6", "fit": {"model": "lorentzian"}}))
    assert (peak["A"]["unit"], peak["x0"]["unit"], peak["fwhm"]["unit"]) == ("µV", "V", "V")
    own = fit_of(compute(rt, {"runs": [run], "y": "lockin.X / 1e-6", "fit": {
        "model": "y0 + A/(1 + ((x - x0)/w)**2)", "start": {"y0": 0, "A": 9, "x0": 1.5, "w": 0.8}}}))
    assert {k: p["unit"] for k, p in own.items()} == {"y0": "µV", "A": "µV", "x0": "V", "w": "V"}


def test_the_unit_algebra():
    assert units.parse("V/T/T").text() == "V/T²" and units.parse("cm²/(V·s)").text() == "cm²/(V·s)"
    assert units.parse("uV").text() == "µV" and units.parse("kOhm").text() == "kΩ"
    assert units.parse("/16384 turn").text() == "/16384 turn" and units.parse("a.u.").text() == "a.u."
    assert units.per("V", "T") == "V/T" and units.per("A", "V") == "S" and units.per("V", "V") == ""
    assert units.times("V", "s") == "V·s" and units.inverse("ms") == "kHz" and units.inverse("T") == "1/T"
    assert units.scaled("V", 1e-3) == "kV" and units.scaled("", 100) == "%" and units.scaled("V", 2) == "V"
    assert units.scaled("V", 10) is None   # a power of ten no prefix says: a gain or a conversion, not told
    assert units.scaled(None, 1e6) is None and units.per(None, "V") is None
    cols = {"lockin.X": "V", "smu.I": "mA", "tc.T": "K", "R": "Ω"}.__getitem__
    assert units.of("lockin.X / smu.I", cols) == "kΩ" and units.of("smu.I * R", cols) == "mA·Ω"   # V/mA
    assert units.of("lockin.X + tc.T", cols) is None and units.of("log10(abs(lockin.X))", cols) == ""
    assert units.of("lockin.X / 1e-3 / R", cols) == "mA" and units.of("2*pi*tc.T", cols) == "K"
    assert units.model_units("a*exp(-x/tau) + c", ["a", "tau", "c"], "s", "µV") == {"a": "µV", "tau": "s", "c": "µV"}
    assert units.model_units("R0*(1 + a*x**2)", ["R0", "a"], "T", "Ω") == {"R0": "Ω", "a": "1/T²"}
    assert units.model_units("a*x + b", ["a", "b"], "V", None) == {}   # y's unit unknown: nothing guessed


# ------------------------------------------------------------------ 4. start and held values in the pane

def test_a_fit_takes_start_and_held_values_and_says_its_parameters(rt):
    rt.run(GATE)
    run = last(rt)
    gauss = "a*exp(-(x-x0)**2/w) + B"
    bare = compute(rt, {"runs": [run], "y": "lockin.X / 1e-6", "fit": {"model": gauss}})
    assert bare["params"] == ["a", "x0", "w", "B"]
    assert any("started from 1" in w for w in bare["curves"][0]["fit"]["warnings"])
    started = compute(rt, {"runs": [run], "y": "lockin.X / 1e-6", "fit": {
        "model": gauss, "start": {"a": 10, "x0": 1.5, "w": 0.5}, "fix": {"B": 0}}})
    p = fit_of(started)
    assert p["x0"]["value"] == pytest.approx(1.5, abs=0.05) and p["B"]["held"] and p["B"]["value"] == 0
    assert not any("started from 1" in w for w in started["curves"][0]["fit"]["warnings"])
    wrong = compute(rt, {"runs": [run], "fit": {"model": "lorentzian", "start": {"offset": 1}}})
    assert wrong["params"] == ["y0", "A", "x0", "fwhm"] and "no parameter offset" in wrong["curves"][0]["fit"]["error"]
    assert columns(rt, run)["hold"] == {"graphene": ["C_g", "aspect"]}   # the pane offers it, with both held
    held = compute(rt, {"runs": [run], "y": "lockin.X / smu.I", "fit": {
        "model": "graphene", "fix": {"C_g": 1.21e-4, "aspect": 2}}})
    assert "needs" not in str(held["curves"][0]["fit"].get("error"))


def test_the_subagent_gives_a_fit_its_start_and_held_values_as_the_pane_did():
    """The pane's start and hold fields went with its other fields (2026-11-03): the analysis subagent's show takes
    them, as Kelvin's analyze does, with a scale step's unit; the figure's steps say what was held."""
    from labharness.web import analyst
    from labharness.web.agent import ANALYZE
    show = analyst.show_tool(ANALYZE)["schema"]
    fit = show["properties"]["fit"]["properties"]
    assert {"start", "fix", "lo", "hi"} <= set(fit) and "unit" in show["properties"]["steps"]["items"]["properties"]
    assert "runs" not in show["properties"] and show["required"] == ["title"]   # this dataset alone, always titled
    assert analyst.steps({"fit": {"model": "graphene", "fix": {"C_g": 1.21e-4, "aspect": 2}}}, {})[-1] == \
        "Fitted graphene's resistance model with C_g = 0.000121, aspect = 2 held"
    assert 'id="an-fitparams"' not in PAGE and "function renderFitParams(" not in JS


# ------------------------------------------------------------------ 5. i, t and repeat

def test_i_t_and_repeat_are_columns_to_choose(rt):
    rt.run(REPEATED)
    run = last(rt)
    others = {c["key"]: c["unit"] for c in columns(rt, run)["others"]}
    assert others == {"i": "", "t": "s", "repeat": ""}
    out = compute(rt, {"runs": [run], "x": "smu.V", "y": "lockin.X", "group": "repeat"})
    assert [c["label"].split(" · ")[1] for c in out["curves"]] == ["repeat = 1", "repeat = 2", "repeat = 3"]
    assert compute(rt, {"runs": [run], "x": "smu.V", "y": "lockin.X", "where": "i < 11"})["curves"][0]["n"] == 11


# ------------------------------------------------------------------ 6. a map grouped by the server

def _turn(tmp_path, rt, turns):
    provider = Scripted(turns)
    store = ChatStore(tmp_path / "chats")
    agent = ChatAgent(rt, store, build_server(rt), {"scripted": provider})
    chat = store.create("scripted:m1")
    events = []

    async def emit(e):
        events.append(e)

    async def go():
        await agent.start()
        try:
            agent.claim(chat["id"], "scripted:m1")
            await agent.run_turn(chat["id"], "fit the map", "scripted:m1", provider, emit)
        finally:
            await agent.close()
    asyncio.run(go())
    return events


def test_a_map_is_a_curve_per_outer_value_for_the_api_kelvins_tool_and_keep(rt, tmp_path):
    rt.run(MAP)
    run = last(rt)
    out = compute(rt, {"runs": [run], "y": "lockin.X", "fit": {"model": "lorentzian"}})
    # a swept axis's values in one prefix, the largest's (units.axis_texts), never 500 mT beside 1 T
    assert [c["label"].split(" · ")[1] for c in out["curves"]] == ["magnet.B = 0 T", "magnet.B = 0.5 T",
                                                                    "magnet.B = 1 T"]
    assert out["group"] == "magnet.B" and all(c["n"] == 31 for c in out["curves"])
    assert len(compute(rt, {"runs": [run], "group": ""})["curves"]) == 1   # "" asks for one curve
    across = compute(rt, {"runs": [run], "x": "magnet.B"})   # x the outer axis: a curve per gate voltage
    assert across["group"] == "smu.V" and across["curves"][0]["n"] == 3
    both = compute(rt, {"runs": [run], "group": "magnet.B, smu.V"})
    assert both["curves"][1]["label"].endswith("magnet.B = 0 T, smu.V = 0.1 V") and both["curves"][1]["n"] == 1
    client, h = portal(rt, tmp_path)
    r = client.post("/api/analysis", json={"spec": {"runs": [run], "y": "lockin.X"}}, headers=h)
    assert r.status_code == 200 and len(r.json()["curves"]) == 3 and r.json()["group"] == "magnet.B"
    events = _turn(tmp_path, rt, [
        [{"type": "tool_call", "id": "a1", "name": "analyze",
          "input": {"runs": [run], "y": "lockin.X", "fit": {"model": "lorentzian"}}}],
        [{"type": "text", "text": "A peak at each field."}]])
    (shown,) = [e for e in events if e["type"] == "analysis"]
    assert len(shown["result"]["curves"]) == 3 and "group" not in shown["spec"]
    (end,) = [e for e in events if e["type"] == "tool_end"]
    assert "a curve per magnet.B" in end["content"] and end["content"].count("lorentzian fit") == 3
    said = keep(rt, {"runs": [run], "y": "lockin.X", "fit": {"model": "lorentzian"}}, curve=1)
    assert "/fits/lockin.X lorentzian @ magnet.B = 0.5 T" in said   # the name its curve has (axis_texts)
    (kept,) = fitting.stored(rt._run_dir(run))
    assert kept["spec"]["group"] == "magnet.B"
    # the pane shows Kelvin's analysis with the steps it took, the server's group among them
    assert shown["steps"] == ["Plotted lockin.X (V) against smu.V (V)", "A curve per magnet.B", "Fitted a Lorentzian"]


# ------------------------------------------------------------------ 7. what a kept fit records

def test_a_kept_fit_records_linear_power_its_start_values_and_its_row(rt):
    rt.run(VNA)
    run = last(rt)
    spec = {"runs": [run], "y": "vna.S21", "row": 0, "fit": {"model": "lorentzian", "start": {"fwhm": 1e6},
                                                              "fix": {"y0": 0}, "lo": 3.995e9}}
    assert "/fits/vna.S21 lorentzian @ row 0" in keep(rt, spec)
    (kept,) = fitting.stored(rt._run_dir(run))
    s = kept["spec"]
    assert s["row"] == 0 and s["start"] == {"fwhm": 1e6} and s["fix"] == {"y0": 0} and s["kelvin"] == __version__
    assert s["x_range"] == [3.995e9, None] and s["notes"] == ["fitted on linear power, 10^(dB/10): its widths are "
                                                              "linewidths"]
    assert "fitted on linear power, 10^(dB/10): its widths are linewidths" in kept["warnings"]
    # fit_run's own: the row it took too (kept as asked: the virtual VNA's line, a Lorentzian in dB, fits a power below
    # zero in its wings, so the fit fails)
    datatools.fit_run(rt, run, "lorentzian", y="vna.S21", name="by Kelvin", keep=True)
    by_kelvin = {f["name"]: f for f in fitting.stored(rt._run_dir(run))}["by Kelvin"]["spec"]
    assert by_kelvin["row"] == 0 and any("linear power" in n for n in by_kelvin["notes"])


# ------------------------------------------------------------------ 8. hints that look like hints

def test_the_pane_has_no_fields_to_hint_and_a_disabled_button_looks_disabled():
    # the pane's where and per fields went (2026-11-03): its subagent decides which points and curves to draw
    # (the Analysis view: the pane's other view, the Notebook, has its day's calendar and the entry editor)
    pane = PAGE[PAGE.index('<section id="anpane"'):PAGE.index("</section>", PAGE.index('<section id="anpane"'))]
    view = pane[pane.index('<div id="an-view"'):pane.index('<div id="nb-view"')]
    assert not re.search(r"<input\b|placeholder=", view) and '$("an-where")' not in JS
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    assert ".an-body input::placeholder" not in css
    dark = re.search(r"@media \(prefers-color-scheme: dark\) \{[^{}]*\{ opacity: \.35; \}", css)
    assert dark and ".btn:disabled" in dark.group(0)


# ------------------------------------------------------------------ 9. a chat made elsewhere reaches the sidebar

def test_a_chat_made_elsewhere_changes_the_states_stamp_and_the_sidebar_reloads(rt, tmp_path):
    store = ChatStore(tmp_path / "chats")
    client, h = portal(rt, tmp_path, store)
    before = client.get("/api/state", headers=h).json()["chats"]
    assert client.get("/api/state", headers=h).json()["chats"] == before   # nothing changed: the same
    made = store.create("scripted:m1")   # a phone's, another window's, Kelvin continuing a chat by itself
    after = client.get("/api/state", headers=h).json()["chats"]
    assert after != before and made["id"] in [c["id"] for c in client.get("/api/chats", headers=h).json()]
    chat = store.load(made["id"])
    chat["title"] = "Cool to 5 K while measuring"
    store.save(chat)
    assert client.get("/api/state", headers=h).json()["chats"] != after
    assert [c["title"] for c in store.list() if c["id"] == made["id"]] == ["Cool to 5 K while measuring"]
    poll = _js("readState")   # one poll of the state (pollState: one at a time)
    assert "s.chats !== S.chatsStamp" in poll and "refreshChats()" in poll.split("s.chats !== S.chatsStamp")[1][:80]


# ------------------------------------------------------------------ 10. the run list follows runs that end, and the chat

def test_the_run_list_follows_the_runs_that_end_and_the_chat_that_opens():
    """Bug hunt: the run picker and the compare menu loaded only as the pane opened, so a run that ended meanwhile
    wasn't in them, nor were the runs another chat's model may see once it opened."""
    refresh = _js("refreshAnalysisRuns")
    assert "if (!ANA.open) return;" in refresh and "loadAnalysisRuns()" in refresh
    assert "renderAnalysisForm" not in refresh   # only the list: what the person is writing in the form stays
    final = _js("loadFinal")
    assert 'const ended = tab.status === "finishing"' in final and "if (ended) refreshAnalysisRuns();" in final
    for name in ("openChat", "newChat"):
        assert "refreshAnalysisRuns();" in _js(name), name


# ------------------------------------------------------------------ 11. round, diff, a trace's lost x, a fit named "."

def test_round_and_diff_take_their_n_and_a_huge_number_or_a_dot_for_a_name_is_said_not_raised(rt):
    """round(x, n) and diff(x, n) always failed (every number written is a float, which numpy refused for n); a
    number of 400 digits raised an OverflowError and a fit kept as "." a KeyError, neither caught by the pane."""
    rt.run(GATE)
    run = last(rt)
    assert rt.compute(run, "round(max(smu.V) / 7, 3)") == "round(max(smu.V) / 7, 3) = 0.429 V (over 61 points)"
    assert rt.compute(run, "count(diff(smu.V, 2))") == "count(diff(smu.V, 2)) = 59 (over 61 points)"
    out = compute(rt, {"runs": [run], "x": "smu.V", "y": "round(lockin.X * 1e6, 1)"})
    assert all(y == round(y, 1) for y in out["curves"][0]["y"])
    assert "needs a whole number for n, not 0.5" in rt.compute(run, "round(smu.V, 0.5)")
    assert "needs 0 <= n <= 1000" in rt.compute(run, "diff(smu.V, 1e9)")   # numpy would step through each
    with pytest.raises(AnalysisError, match="too large for a 64-bit float"):
        compute(rt, {"runs": [run], "x": "smu.V", "y": "lockin.X * " + "9" * 400})
    assert "too large for a 64-bit float" in rt.compute(run, "smu.V * " + "9" * 400)
    spec = {"runs": [run], "x": "smu.V", "y": "smu.I", "fit": {"model": "linear"}}
    assert "as /fits/smu.I linear;" in keep(rt, spec, name=".")   # a dot is no name: the fit's own


def test_a_trace_with_a_lost_x_value_is_analysed_exported_reported_and_drawn(rt, tmp_path):
    """A NaN among a trace's x values (a spectrometer's wavelengths), read back as None, broke the automatic
    analysis, the CSV export, the run's report, the pane and the Runs pane (bug hunt of 2026-10-31)."""
    from labharness import export, rundata
    from labharness.analysis import analyze_run
    from labharness.eventlog import RunRecord
    run = "20261031-120000-spectrum"
    rec = RunRecord(run, rt.runs.home / run, {"plan": "spectrum"}, "op")
    cols = {"axes": [{"key": "smu.V", "unit": "V", "kind": "instrument"}],
            "measures": [{"key": "spec.y", "unit": "counts", "kind": "trace", "x_unit": "nm"}]}
    rec.set_columns(cols)
    xs = [400.0 + k for k in range(50)]
    xs[7] = float("nan")
    for i in range(3):
        rec.add({"i": i, "t": float(i), "smu.V": float(i), "spec.y": [float(k % 5) for k in range(50)],
                 "spec.y.x": xs})
    rec.finish(status="done", points=3)
    folder = rt._run_dir(run)
    rows = rundata.load(folder).rows
    assert rows[0]["spec.y.x"][7] is None
    assert analyze_run(rows, cols["axes"], cols["measures"], {"status": "done", "points": 3})["series"]
    export.export(folder, "csv")
    assert (folder / "spec.y.csv").read_text(encoding="utf-8").splitlines()[8] == "0,0,,2"   # no x: an empty cell
    assert compute(rt, {"runs": [run], "y": "spec.y"})["curves"][0]["n"] == 49
    assert rt.write_scan_report(run) == ["report.pdf", "report.pptx"]
    client, h = portal(rt, tmp_path)
    r = client.get("/api/runs/" + run, headers=h)
    assert r.status_code == 200 and r.json()["traces"][0]["x"][7] is None
