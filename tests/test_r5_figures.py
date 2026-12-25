"""Figures and numbers, as round 4's researchers met them on Kelvin 0.3.61 (0.3.63's figures workstream): one
formatter at the precision a number has (a setting's every digit, a reading's four, a value beside the edge it is held
against to the figures that tell them apart, an axis's values to those that tell neighbours apart); labels and units
after conversion (a title's unit never followed by the source's, count rates in kcounts/s and kHz, assume_unit per
field); figure controls a journal needs (size in cm, fonts, colours, markers, legend, inward ticks, a true minus,
subscripts, y autoscaled within x_range, fits drawn over the points); a trace mapped against the parameter it was
swept with; fit pictures that say what failed and keep the residuals' scale.

Each class has a matrix or property test; the journeys replay the round's calls on the simulated lab; each finding has
a regression test whose docstring names its persona."""
import json
import math
import random
import re
import shutil
import struct
from pathlib import Path

import pytest

from labharness import units
from labharness.cards import figures, num, si

ROOT = Path(__file__).resolve().parents[1]


def single(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def run_id(said):
    """The run a reply names (never the newest id: runs made in the same second sort by name)."""
    return re.search(r"run (\d{8}-\d{6}-\S+?)(?::| done| aborted| stopped)", said).group(1)

# ------------------------------------------------------------------ class 1: one formatter, at the data's precision


@pytest.mark.parametrize("value, unit, n, expected", [
    (3.99925e9, "Hz", None, "3.99925 GHz"),            # Priya's window edge: every digit set (W026)
    (3.9985e9, "Hz", None, "3.9985 GHz"),
    (2.86817e9, "Hz", None, "2.86817 GHz"),            # Erik's MW frequency (F253)
    (4.0000195e9, "Hz", None, "4.0000195 GHz"),        # eight figures where it has eight
    (single(1.6), "K", None, "1.6 K"),                 # a float32 register's noise never shows
    (0.1 + 0.2, "V", None, "300 mV"),                  # nor binary arithmetic's
    (300.000712345, "mm", None, "300.0007 mm"),
    (3.99925e9, "Hz", 4, "3.999 GHz"),                 # a reading keeps four
    (13020.0, "mOhm", 4, "13.02 Ω"),                   # a unit as files spell it takes its prefix (Ngozi, F303)
    (13020.0, "counts", 4, "13020 counts"),            # never 1.302e+04
    (-8.83e-9, "V", 4, "-8.83 nV"),
])
def test_one_formatter_matrix(value, unit, n, expected):
    """The one formatter every card, table, caption and reply uses (cards.si, cards.num): n figures, or None for as
    many as the number holds."""
    assert si(value, unit, n) == expected


def test_figures_never_show_noise_and_never_drop_a_digit_set():
    """Property: a number typed with up to 7 significant figures is shown with all of them and no more, its float32
    and its arithmetic noise adding none; one with 8 or 9 to within a single-precision register's resolution (a few
    parts in 10^8: 2.868170125 GHz is 2.86817 GHz, 125 Hz below what any register holds)."""
    rng = random.Random(63)
    for _ in range(400):
        digits = rng.randint(1, 9)
        mantissa = rng.randint(10 ** (digits - 1), 10 ** digits - 1)
        while digits > 1 and mantissa % 10 == 0:
            mantissa //= 10
            digits -= 1
        value = mantissa * 10.0 ** rng.randint(-12, 12)
        shown = num(value, None)
        if digits <= 7:
            assert float(shown) == pytest.approx(value, rel=1e-12), (value, shown)
            assert figures(value) == digits, (value, figures(value), digits)
        else:
            assert abs(float(shown) - value) <= 2.0 ** -24 * abs(value), (value, shown)
        if digits <= 6:   # a float32 register holds about seven: its read-back shows the digits set
            assert figures(single(value)) == digits, (value, single(value))
        assert figures(value + value * 1e-15) == figures(value)   # arithmetic's noise adds none


def test_a_setting_holds_its_digits_a_reading_its_four():
    """A setting (a parameter Kelvin can set) is shown with every digit it holds, read back or not; a reading keeps
    four figures, its last digits its noise. Every path that shows a parameter's value goes through ParamSpec.show."""
    from simlab import build_virtual_lab
    lab = build_virtual_lab(seed=1)
    f_start = lab.resolve("vna.f_start")[1]
    t_sample = lab.resolve("tc.T_sample")[1]
    assert f_start.set_cmd is not None and t_sample.set_cmd is None
    assert f_start.show(3999250000.0) == "3.99925 GHz"
    assert t_sample.show(1.60234567) == "1.602 K"
    assert f_start.show_reading(3999250000.0) == "3.999 GHz"   # a set point's read-back where it got to


@pytest.mark.parametrize("value, edge, unit, n", [
    (300.0007, 300.0, "mm", 4), (20.0004, 20.0, "K", 4), (1.00001e-9, 1e-9, "A", 4), (-0.00075, 0.0, "mm", 4),
    (2.8700001e9, 2.87e9, "Hz", 4), (12.5001, 12.5, "V", 7),
])
def test_beside_tells_a_value_from_its_edge(value, edge, unit, n):
    """A value held against an edge (a limit, a watch's threshold) is written so the two read as different, and as
    the comparison says: never "300 mm is outside [0, 300] mm" (Kenji, W035) or "20 K is above 20 K" (Tomás, F235)."""
    shown, edge_text = units.beside(value, edge, unit, n)
    assert shown != edge_text, (shown, edge_text)
    assert shown.split()[-1] == edge_text.split()[-1]   # one prefix for both


def test_axis_texts_tell_every_neighbour_apart():
    """Property: a swept axis's values, however finely stepped, are labelled so no two read alike (2.8695 and 2.87
    GHz, never 2.87 twice), in one prefix."""
    rng = random.Random(5)
    for _ in range(200):
        start = rng.uniform(-5, 5) * 10 ** rng.randint(-9, 9)
        step = abs(start) * 10 ** -rng.randint(1, 7) or 1e-3
        values = [start + k * step for k in range(rng.randint(2, 12))]
        texts = units.axis_texts(values, rng.choice(["Hz", "V", "T", "dBm", ""]))
        assert len(set(texts)) == len(texts), (values, texts)
        assert len({t.split()[-1] for t in texts if " " in t}) <= 1, texts


def test_numpy_scalars_are_numbers_to_the_formatter():
    """0.3.63's review: a NumPy scalar that isn't a float subclass (np.float32, np.int64, as a loaded run's values may
    be) held one figure to cards.figures: np.int64(401) read 4e+02, np.float32(2.86817e9) 3 GHz, and an axis of
    np.int64 dBm lost its unit."""
    np = pytest.importorskip("numpy")
    assert si(np.int64(401), "", None) == "401" and num(np.int32(-50), None) == "-50"
    assert si(np.float32(2.86817e9), "Hz", None) == "2.86817 GHz" and si(np.float32(1.6), "K", None) == "1.6 K"
    assert units.axis_texts([np.int64(-60), np.int64(-50)], "dBm", own=True) == ["-60 dBm", "-50 dBm"]
    assert units.axis_texts([np.float32(2.8695e9), np.float32(2.87e9)], "Hz", own=True) == ["2.8695 GHz", "2.87 GHz"]
    assert figures(np.bool_(True)) == figures(True) == 1 and num(np.int64(13020)) == "13020"


def test_durations_under_a_second_keep_their_digits():
    """Tomás: 'measures every 0 s while magnet.B ramps' for every: 0.2 and 0.5 (F226, F233)."""
    from labharness.gate import _dur
    assert [_dur(s) for s in (0.2, 0.5, 2.5, 8.0638, 45, 120)] == ["0.2 s", "0.5 s", "2.5 s", "8 s", "45 s",
                                                                    "2.0 min"]


def test_every_duration_under_a_second_keeps_its_digits():
    """0.3.63's review: the monitor's, a report's and a wake-up's durations kept their own '%.0f s', so a watch unread
    for 0.4 s, or a report of a run under a second, said '0 s'. One rule for them all (gate.seconds_text)."""
    from labharness import monitor
    from labharness.reports import collect
    from labharness.web import wakeups
    for dur in (monitor._dur, collect._duration, wakeups._dur):
        assert [dur(s) for s in (0.4, 2.5, 8.0638, 45)] == ["0.4 s", "2.5 s", "8 s", "45 s"], dur


@pytest.fixture
def rt(tmp_path):
    pytest.importorskip("numpy")
    pytest.importorskip("h5py")
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")


def test_w026_priya_vna_window_edges_read_as_set(rt):
    """Priya (W026, F060, F125, Y034, Q096): set_value vna.f_start 3999250000 said 'vna.f_start 3.998 GHz → 3.999
    GHz' (really 3.9985 → 3.99925 GHz) and get_value and lab_status said 3.999 GHz: 500 kHz off beside a 750 kHz
    line."""
    rt.set("vna", "f_start", 3998500000)
    said = rt.set("vna", "f_start", 3999250000)
    assert "vna.f_start 3.9985 GHz → 3.99925 GHz" in said, said
    assert rt.get("vna", "f_start") == "vna.f_start = 3.99925 GHz"
    assert "f_start 3.99925 GHz" in rt.lab_status(), rt.lab_status()


def test_f253_erik_mw_frequency_on_cards_and_in_conditions(rt):
    """Erik (F253, F255, Q079, Q089): 'mw.frequency: now 2.868 GHz' on a card when it was set to 2.86817 GHz, and
    the ELN's conditions said the same."""
    assert "2.87 GHz → 2.86817 GHz" in rt.set("mw", "frequency", 2.86817e9)
    assert "frequency 2.86817 GHz" in rt.lab_status(True)
    assert rt._collector()._show("mw.frequency", 2.86817e9) == "2.86817 GHz"   # the records' and ELN's conditions


def test_run_again_conditions_read_as_kelvin_shows_them(rt, tmp_path):
    """0.3.63's review (F253's sibling): the portal's Run again table wrote each setting's then and now at four
    figures itself: a run set to 2.86817 GHz, now at 2.87 GHz, read 'then 2.868 GHz, now 2.87 GHz'. The server sends
    them as ParamSpec.show writes them, two that read alike told apart; the page puts them in."""
    rt.set("mw", "frequency", 2.86817e9)
    said = rt.run("plan: f\nsweep: {lockin.frequency: {values: [10, 11]}}\nmeasure: [lockin.X]\n")
    rt.set("mw", "frequency", 2.87e9)
    c = {c["key"]: c for c in rt.run_again_view(run_id(said))["conditions"]}["mw.frequency"]
    assert c["differs"] and c.get("shown") == ["2.86817 GHz", "2.87 GHz"], c
    from labharness.agent.runtime import _then_now
    assert _then_now(rt.lab.resolve("tc.T_sample")[1], 1.60012, 1.60014) == ["1.60012 K", "1.60014 K"]
    if shutil.which("node"):
        from test_bughunt3_webui import JS, _between, _node, _scope
        code = _between(JS, "  function condValues(c) {", "  function paramText(")
        out = _node(tmp_path, _scope(code, {}, ["condValues"]) + "console.log(JSON.stringify([k.condValues(%s), "
                    "k.condValues({ then: 1, now: null, shown: ['1 V', null] })]));" % json.dumps(c))
        assert out == [["2.86817 GHz", "2.87 GHz"], ["1 V", "—"]], out


def test_the_portal_names_a_sweeps_curves_as_axis_texts_does(tmp_path):
    """0.3.63's review: the live and final run charts named each outer-axis curve with the page's four figures, so an
    outer sweep of mw.frequency over 2.86951 and 2.86953 GHz drew two curves both 'mw.frequency = 2.87 GHz'. The
    page's axisTexts gives what units.axis_texts (own) gives."""
    if not shutil.which("node"):
        pytest.skip("node runs the page's own functions")
    from test_bughunt3_webui import JS, _between, _node, _scope
    code = _between(JS, "  const SI = [", "  function niceTicks(lo, hi, count) {")
    cases = [([2.86951e9, 2.86953e9], "Hz"), ([2.86817e9, 2.87e9], "Hz"), ([-60, -50, -40], "dBm"), ([0, 0.5, 1], "V"),
             ([0.001, 0.0015, 0.002], "T"), ([1, 2, 3], ""), ([single(1.6), single(1.7)], "K"), ([3, "x"], "V")]
    out = _node(tmp_path, _scope(code, {}, ["axisTexts"]) + "console.log(JSON.stringify(%s.map(([v, u]) => "
                "k.axisTexts(v, u))));" % json.dumps(cases))
    assert out == [units.axis_texts(v, u, own=True) for v, u in cases], out
    assert out[0] == ["2.86951 GHz", "2.86953 GHz"]
    assert "named = axisTexts([...groups.keys()], outer.unit)" in JS and 'fmt(k, outer.unit)' not in JS


def test_look_at_maps_largest_at_tells_its_swept_value_from_the_next():
    """0.3.63's review: look_at's map caption put 'largest at' at four figures, mw.frequency = 2.87 GHz where the map
    swept 2.86951 and 2.86953 GHz."""
    np = pytest.importorskip("numpy")
    from labharness import pictures
    text = pictures.map_caption("lockin.X", [0.0, 1.0], [2.86951e9, 2.86953e9], np.array([[1.0, 2.0], [0.5, 0.7]]),
                                "mw.frequency", "Hz", "magnet.B", "T", "V")
    assert "largest at mw.frequency = 2.86953 GHz, magnet.B = 0 T" in text, text


def test_w035_kenji_limit_refusal_names_the_value_and_how_far_it_goes(rt):
    """Kenji (W035, F188, Y045): 'sets: stage.position 300 mm is outside its card's limits [0, 300] mm' for 300.0007
    mm, the plan reaching 312.3 mm unsaid: as printed, false."""
    said = rt.run("plan: w035\nsweep: {d: {values: [299, 300, 312.3]}}\nsets: {stage.position: \"d + 0.0007\"}\n"
                  "measure: [lockin.X]\n")
    assert "stage.position 300.0007 mm is outside its card's limits [0, 300] mm" in said, said
    assert "the furthest 312.3007 mm" in said and "stage.position 300 mm is" not in said, said


def test_a_sweeps_note_counts_only_values_outside_the_limits(rt):
    """0.3.63's review: a sweep inside smu.V's limits [-15, 15] V but past the 2 V range it runs on was refused with
    '; 8 of its values are outside them, the furthest 9 V': 9 V is inside them. And a sweep past both counted the
    range's refusals as values outside the limits."""
    plan = ("plan: fixed\nsetup: {smu.V_autorange: off, smu.V_range: 2, smu.output: on}\n"
            "sweep: {smu.V: {from: %s, to: %s, points: 11}}\nmeasure: [smu.I]\nafter: {smu.V: 0}\n")
    said = rt.run(plan % (0, 9))
    assert "smu.V 2.7 V is beyond its fixed range (2 V)" in said and "outside them" not in said, said
    said = rt.run(plan % (20, 0))
    assert "smu.V 20 V is outside the lab config's limits [-15, 15] V" in said, said
    assert "; 3 of its values are outside them, the furthest 20 V" in said, said


def test_a_value_outside_its_limits_reads_outside_them():
    """Property (0.3.63's review of W035): every limit refusal writes the value and the limits so that, read back as
    written, the value is outside them: limits with every digit (never [0, 300] for 299.995), the value to the figures
    that tell it from the edge it passed."""
    rng = random.Random(35)
    for _ in range(600):
        lo = round(rng.uniform(-1000, 1000), rng.randint(0, 6)) * 10 ** rng.randint(-6, 9)
        hi = lo + round(rng.uniform(1e-3, 1000), rng.randint(0, 6)) * 10 ** rng.randint(-6, 9)
        edge = rng.choice([lo, hi])
        value = edge + (1 if edge == hi else -1) * (abs(edge) or 1.0) * 10 ** -rng.randint(1, 9)
        if lo <= value <= hi:
            continue
        shown, limits = units.outside(value, (lo, hi))
        a, b = (float(t) for t in limits.strip("[]").split(", "))
        assert float(shown) < a or float(shown) > b, (value, lo, hi, shown, limits)
        assert a == pytest.approx(lo, rel=1e-12, abs=0) and b == pytest.approx(hi, rel=1e-12, abs=0), (lo, hi, limits)


@pytest.mark.parametrize("instr, param, lim, target, said", [
    ("stage", "position", (0.0, 299.995), 300.0, "stage.position 300 mm is outside the lab config's limits [0, "
                                                 "299.995] mm"),
    ("stage", "position", (0.0, 300.0), 300.00001, "stage.position 300.00001 mm is outside the lab config's limits "
                                                   "[0, 300] mm"),
    ("mw", "frequency", (2.86e9, 2.8805e9), 2.8806e9, "mw.frequency 2.8806 GHz (2.8806e+09 Hz) is outside the lab "
                                                     "config's limits [2.86e+09, 2.8805e+09] Hz"),
])
def test_gate_and_queue_limit_refusals_name_every_digit_of_the_limits(rt, instr, param, lim, target, said):
    """0.3.63's review: the gate's refusal printed the limits at four figures ('stage.position 300 mm is outside [0,
    300] mm' against 299.995 mm; '[2.86e+09, 2.88e+09] Hz' for 2.8805 GHz), and the queue's refusals never used the
    gate's rule at all (no unit after the limits; -750 nm beside [0, 300] read as inside)."""
    inst = rt.lab.instruments[instr]
    inst.config.limits[param] = lim
    assert said in rt.set(instr, param, target)
    queued = rt.queue_add("step: move\nset: {%s.%s: %r}\n" % (instr, param, target))
    assert queued.startswith("not added: " + said.replace("the lab config's", "the")), queued


def test_queue_refusal_in_another_prefix_names_the_limits_unit(rt):
    """0.3.63's review: queue_add stage.position -0.00075 said '-750 nm is outside the limits [0, 300]': inside, as
    it reads."""
    said = rt.queue_add("step: move\nset: {stage.position: -0.00075}\n")
    assert said.startswith("not added: stage.position -750 nm (-0.00075 mm) is outside the limits [0, 300] mm"), said


def test_a_guard_trip_tells_its_reading_from_the_guard(lab, make_gate):
    """0.3.63's review (F235's class on the trip and alarm path): 'smu.V tripped at 2.5 V: |smu.I| = 1 µA > 1 µA'
    for 1.00004 µA; a reading far past its guard stays in its own prefix."""
    from labharness.gate import shown_against
    from labharness.labconfig import Guard
    gate, _ = make_gate([])
    smu = lab.instruments["smu"]
    r = gate._tripped(smu, smu.spec("V"), 2.5, (Guard("smu", "I", 1e-6), 1.00004e-6))
    assert "|smu.I| = 1.00004 µA > 1 µA" in r.message, r.message
    r = gate._tripped(smu, smu.spec("V"), 2.5, (Guard("smu", "I", 1e-6), 2e-3))
    assert "|smu.I| = 2 mA > 1 µA" in r.message, r.message
    t = lab.resolve("tc.T_sample")[1]
    assert shown_against(t, 9.99996, 10) == "9.99996 K" and shown_against(t, 9.5, 10) == "9.5 K"


def test_f235_tomas_watch_alarm_tells_the_reading_from_its_threshold(lab, make_gate):
    """Tomás (F235): 'tc.T_sample = 20 K is above 20 K' when the reading was a hair above."""
    from labharness.monitor import Monitor, Watch
    gate, _ = make_gate([])
    monitor = Monitor(lab, gate, lambda *a: None)
    w = monitor.add(Watch("tc.T_sample", above=20, every=1))
    lab.read("tc", "T_sample")
    lab.instruments["tc"].backend.state["T_sample"] = 20.0004
    monitor.tick()
    (alarm,) = monitor.alarms
    assert re.search(r"tc\.T_sample = 20\.0\d+ K is above 20 K", alarm.text), alarm.text   # never "20 K is above 20 K"
    assert w.rule("K") == "tc.T_sample above 20 K"


def test_f179_jordan_watch_rule_in_its_prefix(lab, make_gate):
    """Jordan (F179): POST /api/watches {key: lockin.R, above: 1e-6} said 'lockin.R above 1e-06 V for 5s' beside
    '15.25 nV' elsewhere on the page."""
    from labharness.monitor import Monitor, Watch
    gate, _ = make_gate([])
    monitor = Monitor(lab, gate, lambda *a: None)
    monitor.add(Watch("smu.I", above=1e-6, for_s=5))
    assert monitor.list()[0]["rule"] == "smu.I above 1 µA for 5s"


def test_a_set_point_held_at_its_reading_holds_what_its_message_says(rt):
    """0.3.63's review: set_value tc.setpoint 4.2 with the heater off said 'set back to 1.6 K', then get_value said
    'tc.setpoint = 1.6003976 K' and lab_status 'setpoint 1.6003976 K*': the reading's noise written into a setting,
    which shows every digit it holds. Held at the reading's four figures, on its side toward safe (held_at)."""
    said = rt.set("tc", "setpoint", 4.2)
    shown = re.search(r"tc\.setpoint set back to ([\d.]+ K), where T_sample is", said).group(1)
    # lab_status shows the same digits, unmarked: a set point at or below the sample with its heater off is at safe
    # (0.3.63's one meaning of at safe, gate.standing)
    status = rt.lab_status()
    assert rt.get("tc", "setpoint") == "tc.setpoint = " + shown and "setpoint %s," % shown in status, shown
    assert "setpoint %s*" % shown not in status, status
    assert figures(float(shown.split()[0])) <= 4, shown
    from labharness.gate import held_at
    spec, b = rt.lab.resolve("tc.setpoint")[1], rt.lab.resolve("magnet.B")[1]   # both safe at 0
    assert held_at(spec, 1.6003976) == 1.6 and held_at(spec, 4.2019) == 4.201 and held_at(spec, 12.3456) == 12.34
    assert held_at(b, -0.1234567) == -0.1234 and held_at(b, 0.1234567) == 0.1234
    rng = random.Random(13)
    for _ in range(300):   # never further from safe than the reading, never more than four figures
        v = rng.uniform(-3, 3) * 10 ** -rng.randint(0, 6)
        h = held_at(b, v)
        assert b.distance(h) <= b.distance(v) and figures(h) <= 4 and abs(h - v) <= 1e-3 * abs(v), (v, h)


def test_f226_tomas_ramp_card_says_its_sub_second_interval(rt):
    """Tomás (F226, F233): a ramp measuring every 0.2 s said 'measures every 0 s while magnet.B ramps'."""
    from labharness.engine import RunEngine
    from labharness.plans import load_plan
    plan = load_plan("plan: down\nsweep: {magnet.B: {ramp: [{to: 0.1, rate: 0.05}], every: 0.2}}\n"
                     "measure: [lockin.X]\n")
    shape = RunEngine(rt.gate).shape(plan)
    assert "measures every 0.2 s while magnet.B" in shape, shape


def test_f303_ngozi_numbers_never_in_exponents_where_digits_read(tmp_path):
    """Ngozi (F303): 'from 1.302e+04 mOhm to 1.687e+04 mOhm' where 13.02 Ω to 16.87 Ω reads; and the exported CSV's
    '4991.568707519999'."""
    from labharness.export import _text
    assert si(13020.0, "mOhm") == "13.02 Ω" and si(16870.0, "mOhm") == "16.87 Ω"
    assert num(13020.0) == "13020" and num(123456.0) == "123500"
    assert _text(4991.568707519999) == "4991.56870752" and _text(2.0) == "2" and _text(1e-20) == "1e-20"

# ------------------------------------------------------------------ class 2: labels and units after conversion


@pytest.mark.parametrize("own, asked, k", [
    ("counts/s", "kcounts/s", 1e-3), ("counts/s", "kHz", 1e-3), ("counts/s", "Mcps", 1e-6), ("kcps", "counts/s", 1e3),
    ("Hz", "1/s", 1.0), ("counts", "kcounts", 1e-3), ("photons/s", "kHz", 1e-3),
])
def test_count_rates_take_display_units(own, asked, k):
    """Lucas (F051, F112, Y076, Q195): counts/s couldn't be shown in kcounts/s or kHz (only kcps was understood)."""
    assert units.factor(own, asked) == pytest.approx(k)


@pytest.mark.parametrize("label, claims", [
    ("Pump-probe delay (ps)", "ps"), ("ΔX [µV]", "µV"), ("Signal (uV rms)", "uV"), ("Voltage (mV) [lock-in]", "mV"),
    ("I(V)", None), ("R(T)", None), ("R / R(18 K)", None), ("Count rate (kcps)", "kcps"), ("T_{c} (K)", "K"),
])
def test_a_title_claims_its_unit_a_function_names_its_argument(label, claims):
    assert units.label_claims(label) == claims


def test_model_units_with_a_fitted_exponent():
    """Wei (F358): fit_run a*x**n with x_unit T and y_unit % gave 'a = 19.9758 ± 0.0083' with no unit."""
    assert units.model_units("a*x**n", ["a", "n"], "T", "%") == {"a": "%/(T^n)", "n": ""}
    assert units.model_units("a*x**2 + c", ["a", "c"], "T", "%") == {"a": "%/T²", "c": "%"}


def imported(rt, tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    out = rt.import_data(str(path))
    assert out.startswith("imported "), out
    return re.search(r" as run (\S+): ", out).group(1)


PP = "stage_position (mm),x_scan_1 (V),x_scan_2 (V)\n" + "".join(
    "%.4f,%.6e,%.6e\n" % (12.0 + 0.05 * k, 3e-6 * math.exp(-max(0.0, (12.0 + 0.05 * k - 12.59) * 6.6713) / 20.0),
                          2.9e-6 * math.exp(-max(0.0, (12.0 + 0.05 * k - 12.59) * 6.6713) / 20.0))
    for k in range(200))


@pytest.mark.parametrize("tool", ["plot_runs", "rebuild_figure"])
@pytest.mark.parametrize("label, x_unit, assume, expect", [
    ("Pump-probe delay (ps)", "", True, ("Pump-probe delay (ps, assumed)", "ps")),     # taken in its unit, said
    ("Pump-probe delay (ps)", "", ["x"], ("Pump-probe delay (ps, assumed)", "ps")),    # assume_unit for x alone
    ("Pump-probe delay (ps)", "", False, None),                               # refused, never drawn in mm
    ("Stage (mm)", "", False, ("Stage (mm)", "mm")),                          # the values' own unit
    ("Stage (µm)", "", False, ("Stage (µm)", "µm")),                          # converted
    ("Stage", "", False, ("Stage (mm)", "mm")),                               # no unit named: theirs after it
    ("Stage (ps)", "mm", False, None),                                        # x_unit and the title disagree
])
def test_label_and_range_units_after_conversion(rt, tmp_path, tool, label, x_unit, assume, expect):
    """Kenji (W034, F049, Y044): x '(stage_position - 12.59) * 6.6713' with x_label 'Pump-probe delay (ps)' and
    assume_unit drew 'Pump-probe delay (ps) (mm)', its caption 'x from -5.27033 mm to 62.7769 mm'. Property over
    (tool x label form): the axis's title never carries a second unit, and the caption's range is in the title's."""
    from labharness import datatools
    run = imported(rt, tmp_path, "pp.csv", PP)
    curve = {"run": run, "x": "(stage_position - 12.59) * 6.6713", "y": "x_scan_1", "assume_unit": assume}
    if expect is None:
        with pytest.raises(datatools.ToolError):
            datatools.plot_runs(rt, [curve], x_label=label, x_unit=x_unit)
        return
    _, text = datatools.plot_runs(rt, [curve], x_label=label, x_unit=x_unit, name="pp")
    if tool == "rebuild_figure":
        record = re.search(r"its record: (\S+)\.json", text).group(1)
        _, text = datatools.rebuild_figure(rt, record)
    title, unit = expect
    caption = text.splitlines()[[i for i, line in enumerate(text.splitlines()) if line.startswith("Plot:")][0]]
    assert "vs %s;" % title in caption, caption
    assert re.search(r"x from -?[\d.]+ %s to -?[\d.]+ %s" % (re.escape(unit), re.escape(unit)), caption), caption
    assert "(%s) (" % unit not in caption


def test_y076_lucas_kcounts_axis_converted_with_assume_unit_for_errors(rt, tmp_path):
    """Lucas (F050, Y076, Q197): {y: counter.rate, unit: kcounts/s, errors: 'sqrt(counter.rate/0.5)', assume_unit:
    true} drew 'Count rate (kcps) (kcounts/s)', y from 0 to 364194 kcounts/s: assume_unit, there for the errors,
    switched off y's conversion."""
    from labharness import datatools
    run = imported(rt, tmp_path, "rate.csv", "tau (ns),rate (counts/s)\n" + "".join(
        "%d,%.1f\n" % (k * 10, 364194.0 * (1 - math.exp(-k / 5.0))) for k in range(1, 30)))
    for assume in (True, ["errors"]):
        _, text = datatools.plot_runs(rt, [{"run": run, "x": "tau", "y": "rate", "unit": "kcounts/s",
                                            "errors": "sqrt(rate / 0.5)", "assume_unit": assume}],
                                      y_label="Count rate (kcps)")
        assert "Count rate (kcps) vs" in text and "(kcps) (kcounts/s)" not in text, text
        assert re.search(r"y from [\d.]+ kcps to 36[0-9.]+ kcps", text), text
    with pytest.raises(datatools.ToolError, match="assume_unit is true, false or the fields"):
        datatools.plot_runs(rt, [{"run": run, "x": "tau", "y": "rate", "assume_unit": ["z"]}])


@pytest.mark.parametrize("label, unit, named", [
    ("Area (mm^2)", "m^2", "mm^2"), ("PSD (V^2/Hz)", "V^2/Hz", "V^2/Hz"), ("Noise (V/Hz^0.5)", "V/Hz^0.5", "V/Hz^0.5"),
    ("Area (mm^{2})", "m^2", "mm^2"), ("Rate (s^-1)", "s^-1", "s^-1"),
])
def test_a_labels_unit_with_a_power_reads_through_its_markup(label, unit, named):
    """0.3.63's review: plot_runs marked a label up (m^2 as m^{2}) before reading its unit, which then named none:
    "Area (mm^2)" over m² values drew them unconverted under "Area (mm²) (m^2)"; Hz^0.5 was drawn Hz⁰.5."""
    from labharness import plotting
    marked = plotting.markup(label)
    assert units.label_unit(marked, unit) == named and units.label_claims(marked) == named, marked
    assert plotting.markup("Noise (V/Hz^0.5)") == "Noise (V/Hz^{0.5})" and plotting.markup("x^2.5y") == "x^2.5y"


def test_plot_runs_label_with_a_power_converts_and_names_its_unit_once(rt, tmp_path):
    """0.3.63's review: y_label "PSD (V^2/Hz)" drew 'PSD (V²/Hz) (V^2/Hz)', and "Area (mm^2)" over m² values left
    them in m² under a title in mm² (0.3.62 drew both right)."""
    from labharness import datatools
    run = imported(rt, tmp_path, "psd.csv", "f (Hz),psd (V^2/Hz),area (m^2)\n" + "".join(
        "%d,%.6e,%.6e\n" % (k, 1e-12 / k, 1e-6 * k) for k in range(1, 40)))

    def caption(y, label):
        _, text = datatools.plot_runs(rt, [{"run": run, "x": "f", "y": y}], y_label=label, formats=["png"])
        return next(line for line in text.splitlines() if line.startswith("Plot:"))
    said = caption("psd", "PSD (V^2/Hz)")
    assert said.startswith("Plot: PSD (V²/Hz) vs f (Hz);"), said
    said = caption("area", "Area (mm^2)")
    assert said.startswith("Plot: Area (mm²) vs f (Hz);") and re.search(r"y from 1 mm\^2 to 39 mm\^2", said), said


def test_f311_priya_plan_variable_takes_the_unit_of_what_it_sets(rt):
    """Priya (F311, F314): a power sweep through a plan variable (sweep: {P: ...}, sets: {vna.power: P}) labelled
    its legends, tables and listings 'P = -70', never 'P = -70 dBm'."""
    said = rt.run("plan: pv\nsetup: {vna.f_start: 3.995e9, vna.f_stop: 4.005e9, vna.points: 41, vna.rf: on}\n"
                  "sweep: {P: {values: [-60, -40]}}\nsets: {vna.power: \"P\"}\nmeasure: [vna.S21]\n"
                  "after: {vna.rf: off}\n")
    rid = run_id(said)
    from labharness import rundata
    cols = rt._columns(rundata.load(rt._run_dir(rid), with_rows=False))
    assert [(a["key"], a["unit"]) for a in cols["axes"]] == [("P", "dBm")]
    assert "P = -60 dBm" in said, said

# ------------------------------------------------------------------ class 3: figure controls (render checks)


def _figure(**look):
    np = pytest.importorskip("numpy")
    from labharness import plotting
    x = np.linspace(-2, 2, 300)
    y = np.exp(-x * x)
    curves = [plotting.Curve(x, y, "film A", "2a78d6", "points", marker="s", hollow=True, size=2.0),
              plotting.Curve(x, 0.8 * y, "film B", "eb6834", "points", marker="^"),
              plotting.Curve(x, y, "fit", plotting.FIT, "fit")]
    panel = plotting.Panel(curves, "μ0H (T)", "T", "R_{xx} (Ω)", "Ω", x_given=True, y_given=True)
    return plotting.Figure([panel], "T_{c}", style=plotting.style_of(**look))


@pytest.mark.parametrize("look, check", [
    ({"name": "journal", "width": "8.6 cm"}, lambda fig, ops, svg: abs(fig.width - 8.6 / 2.54 * 72) < 0.05),
    ({"name": "journal", "width": "86 mm", "height": "60 mm"},
     lambda fig, ops, svg: abs(fig.height - 60 / 25.4 * 72) < 0.05),
    ({"width": "3.4 in"}, lambda fig, ops, svg: fig.style.name == "journal"),      # a size alone is for print
    ({"name": "journal", "font_size": 10}, lambda fig, ops, svg: max(op[4] for op in ops if op[0] == "text") >= 10),
    ({"name": "journal", "ticks": "in"}, lambda fig, ops, svg: fig.style.ticks_in),
    ({"name": "journal", "legend": "inside"}, lambda fig, ops, svg: any(op[0] == "rect" and op[5] == "ffffff"
                                                                        and op[1] > 20 for op in ops)),
    ({"name": "journal", "legend": "off"}, lambda fig, ops, svg: not any(op[0] == "text" and op[3] == "film A"
                                                                         for op in ops)),
    ({"name": "default", "grid": False}, lambda fig, ops, svg: not fig.style.grid),
    ({"name": "journal"}, lambda fig, ops, svg: any(op[0] == "text" and len(op) > 8 and op[8] for op in ops)),
    ({"name": "journal"}, lambda fig, ops, svg: "\u2212" in "".join(op[3] for op in ops if op[0] == "text")),
    ({"name": "journal"}, lambda fig, ops, svg: any(op[0] == "marks" and op[4] == "s" and op[5] for op in ops)),
    ({"name": "journal"}, lambda fig, ops, svg: 'rotate(-90' in svg and "<polygon" in svg),
])
def test_figure_controls_render(look, check):
    """Ngozi, Kenji, Priya (Y056, Y060, F119, F124, Q101, Q120, Q127, Q153, Q164): no size in cm, font size, inward
    ticks, legend place, true minus, subscripts, y title along its axis, or marker shapes; each control drawn in the
    layout, the PNG, the SVG and the PDF."""
    from labharness import plotting
    fig = _figure(**look)
    ops, _ = plotting.layout(fig)
    svg = plotting.to_svg(fig).decode("utf-8")
    assert check(fig, ops, svg)
    png = plotting.to_png(fig)
    pdf = plotting.to_pdf(fig)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and pdf.startswith(b"%PDF") and b"%%EOF" in pdf


def test_subscripts_and_mu0_are_lowered_in_every_format():
    """Ngozi (Q153): no subscript in 'μ0H'; T_c, m^2 as people write them."""
    from labharness import plotting
    assert plotting.runs("μ0H (T)") == [("μ", 0), ("0", -1), ("H (T)", 0)]
    assert plotting.runs(plotting.markup("T_c (K)")) == [("T", 0), ("c", -1), (" (K)", 0)]
    assert plotting.runs(plotting.markup("B^2 (T^2)")) == [("B² (T²)", 0)]
    assert plotting.markup("x_scan_1") == "x_scan_{1}" and plotting.plain("μ0·field") == "μ0·field"
    fig = _figure(name="journal")
    pdf = plotting.to_pdf(fig)
    assert b"/F6" in pdf   # the minus from Symbol


def test_a_heat_maps_color_scale_ticks_take_a_true_minus():
    """0.3.63's review: an S21 map in dB against vna.power had axes ticked '−60', '−50' and a color scale ticked
    '-35', '-30' with hyphens, which the PDF draws as hyphens."""
    np = pytest.importorskip("numpy")
    from labharness import plotting
    xs = np.linspace(3.995e9, 4.005e9, 50)
    ys = np.array([-60.0, -50.0, -40.0, -30.0])
    z = -20 - 20 * np.exp(-((xs[None, :] - 4e9) / 1e6) ** 2) + 0 * ys[:, None]
    heat = plotting.Heat(xs, ys, z, "vna.S21", "dB", False, False)
    panel = plotting.Panel([], "frequency", "Hz", "vna.power", "dBm", heat=heat)
    ops, _ = plotting.layout(plotting.Figure([panel], "map", style=plotting.style_of("journal")))
    texts = [op[3] for op in ops if op[0] == "text"]
    assert "\u221260" in texts and "\u221235" in texts and not [t for t in texts if re.match(r"-\d", t)], texts


def test_y_autoscales_within_x_range():
    """Ngozi (F058, F123): x_range [0, 22] drew y over the 300 K data too (0.7 to 6) under a caption of 0.885 to
    1.31."""
    np = pytest.importorskip("numpy")
    from labharness import plotting
    t = np.linspace(2, 300, 300)
    r = 1 + (t / 50.0) ** 2
    panel = plotting.Panel([plotting.Curve(t, r, "R")], "T", "K", "R", "Ω", x_range=(0, 22))
    ax, ay = plotting._axes(np, panel, 400)
    assert ay.hi < 1.3 and ay.lo > 0.9, (ay.lo, ay.hi)


def test_fits_are_drawn_over_every_curve_and_visible_over_dense_points():
    """Kenji, Ngozi (F108, F124, F202): a kept fit vanished under the next curve's points, or under dense markers in
    the PNG. Every fit is drawn after every curve's points, dark and dashed."""
    np = pytest.importorskip("numpy")
    from labharness import plotting
    x = np.linspace(0, 1, 500)
    fit = plotting.Curve(x, x, "fit", plotting.FIT, "fit")
    panel = plotting.Panel([plotting.Curve(x, x, "A", plotting.PALETTE[0], "points"), fit,
                            plotting.Curve(x, x * 1.0001, "B", plotting.PALETTE[1], "points")], "x", "", "y", "")
    ops, _ = plotting.layout(plotting.Figure([panel]))
    last_points = max(i for i, op in enumerate(ops) if op[0] in ("dots", "marks"))
    fit_lines = [i for i, op in enumerate(ops) if op[0] == "line" and op[2] == plotting.FIT and op[4] and
                 len(op[1]) > 2]   # the fit itself, not its legend's sample
    assert fit_lines and min(fit_lines) > last_points, (fit_lines, last_points)
    # nothing white over the points: the dashes' gaps leave the data seen (Mei's misfit, F286)
    assert not [op for op in ops if op[0] == "line" and op[2] == "ffffff"]


def test_residual_axis_keeps_its_scale():
    """Kenji, Mei, Ngozi (F183, F203, F277, F287, F307, Q023): the residual panel read 'residuals (V)' with one '0'
    tick under mV data, or 'residuals (Ω)' under mΩ residuals."""
    pytest.importorskip("numpy")   # plotting.axis works on arrays; CI's core job has none
    from labharness import plotting
    for lo, hi, unit, shown in ((-1.3e-6, 1.4e-6, "V", "µV"), (-4e-3, 4.2e-3, "Ω", "mΩ"), (-0.8, 0.9, "V", "V")):
        ax = plotting.axis([lo, hi], unit, "residuals", False, pad=True, n=2)
        assert len(ax.ticks) >= 2 and ax.title == "residuals (%s)" % shown, (ax.ticks, ax.title)


def test_failed_fit_picture_says_failed_and_data_are_markers():
    """Kenji, Erik, Haines (F185, F260, Q091, F334, Q228): a failed fit's picture was titled 'biexp_irf fit' with a
    good-looking dashed curve; sparse data were joined by lines; an expression's title read 'expression fit'."""
    np = pytest.importorskip("numpy")
    from labharness import plotting
    x = np.linspace(0, 1, 12)
    result = {"x": x, "y": x, "fit": x, "residuals": 0 * x, "model": "expression", "formula": "a*x**n",
              "failed": "no convergence", "x_unit": "T", "y_unit": "%"}
    fig = plotting.fit_figure(result, (x, x), "B", "MR")
    assert fig.title.startswith("FAILED: ") and "a*x**n" in fig.title
    data, model = fig.panels[0].curves
    assert data.style == "points" and "FAILED" in model.label and model.color != plotting.FIT
    ok = dict(result, failed=None, model="lorentzian", formula="...")
    assert plotting.fit_figure(ok, (x, x), "B", "MR").title == "MR vs B: lorentzian fit"


def test_log_axis_labels_its_twos_and_fives_and_overlap_is_said():
    """Tomás (Q045): a log axis over two decades read as two ticks; curves drawn exactly over each other went
    unsaid."""
    np = pytest.importorskip("numpy")
    from labharness import plotting
    ax = plotting.axis([1e-9, 5e-8], "A", "I", True)
    assert len(ax.ticks) > 3 and any("×" in lab for lab in ax.labels), ax.labels
    x = np.linspace(0, 1, 20)
    panel = plotting.Panel([plotting.Curve(x, x, "up"), plotting.Curve(x, x, "down")], "V", "V", "I", "A")
    assert "down lies exactly over up" in plotting.caption(plotting.Figure([panel]))

# ------------------------------------------------------------------ class 4: a trace mapped against its sweep


def _power_sweep(rt, points=101):
    said = rt.run("plan: pmap\nsetup: {vna.f_start: 3.995e9, vna.f_stop: 4.005e9, vna.points: %d, vna.rf: on}\n"
                  "sweep: {P: {values: [-60, -50, -40, -30]}}\nsets: {vna.power: \"P\"}\nmeasure: [vna.S21]\n"
                  "after: {vna.rf: off}\n" % points)
    return run_id(said)


def test_y039_priya_power_map_of_a_trace(rt):
    """Priya, Aisha (Y039, F130, F161, F209, Q104, Q215): heat_map {x: frequency, y: vna.power, z: vna.S21} said 'run
    has no column frequency', and 'swept one axis: a heat map needs two' pointed nowhere."""
    from labharness import datatools
    rid = _power_sweep(rt)
    png, text = datatools.plot_runs(rt, heat_map={"run": rid, "x": "frequency", "z": "vna.S21"})
    assert png and "Heat map: vna.S21 (dB) as color" in text and "101 x 4 points" in text, text
    assert "Plot: P (dBm) vs frequency (GHz)" in text, text
    png, text = datatools.plot_runs(rt, heat_map={"run": rid, "y": "P"})   # z: its one trace
    assert "101 x 4 points" in text, text
    with pytest.raises(datatools.ToolError, match="its map's x is its own frequency"):
        datatools.plot_runs(rt, heat_map={"run": rid, "x": "P", "z": "vna.S21"})


def test_a_heat_maps_z_takes_assume_unit_as_a_curves_y_does(rt):
    """0.3.63's review: plot_runs(assume_unit=['errors'], heat_map={z: lockin.X * smu.V, in V², unit: µV}) drew z
    as µV with the assume_unit note: a map of two swept columns took any field's assume_unit for z, a trace's map only
    y's. z is the map's y on both."""
    from labharness import datatools
    said = rt.run("plan: small_map\nsetup: {lockin.amplitude: 0.01, smu.output: on}\n"
                  "sweep: {magnet.B: {from: 0, to: 0.02, points: 3}, smu.V: {from: 0, to: 0.2, points: 3}}\n"
                  "measure: [lockin.X]\nafter: {smu.V: 0}")
    heat = {"run": run_id(said), "x": "smu.V", "y": "magnet.B", "z": "lockin.X * smu.V", "unit": "µV"}
    for asked in ({"assume_unit": ["errors"]}, {"heat_map": dict(heat, assume_unit=["errors"])}):
        with pytest.raises(datatools.ToolError, match="assume_unit"):
            datatools.plot_runs(rt, **dict({"heat_map": heat}, **asked))
    for asked in ({"assume_unit": ["y"]}, {"heat_map": dict(heat, assume_unit=True)}):
        _, text = datatools.plot_runs(rt, **dict({"heat_map": heat}, **asked))
        assert "taken to be in µV as they are (assume_unit)" in text, text


def test_f312_priya_look_at_and_report_overlay_a_sweeps_traces(rt):
    """Priya, Aisha (F312, F313, F079, Q102, Q216): look_at and the scan report showed 'vna.S21 (last of 13)', the
    axis titled so, never how the line moved with power."""
    rid = _power_sweep(rt, 41)
    _, caption = rt.look(rid)
    assert "last of" not in caption and "4 curves: P = -60 dBm" in caption, caption

# ------------------------------------------------------------------ class 5: fits drawn as fitted


def test_f035_aisha_fit_curve_keeps_a_narrow_peak():
    """Aisha (F035, Q218): a 750 kHz resonance on a 1 GHz span, 2001 points: the fit reported 25 dB above a -40 dB
    background, its dashed curve peaked near -33 dB (a 200-point grid stepped over it)."""
    np = pytest.importorskip("numpy")
    from labharness import fitting
    x = np.linspace(3.5e9, 4.5e9, 2001)
    f0, w = 4.000019e9, 7.5e5

    def at(g):
        return -40 + 25 / (1 + ((g - f0) / (w / 2)) ** 2)
    grid = fitting.drawn_grid(float(x.min()), float(x.max()), x, at, 200)
    assert float(np.max(at(grid))) > -15.1   # its top drawn
    assert set(np.round(x, 3)) <= set(np.round(grid, 3))   # at every point's own x


def test_a_long_series_fit_stays_light_and_keeps_its_line():
    """0.3.63's review: drawn_grid took every data x, so a 100,000-point series' fit was as long as its data (3.1 MB
    of JSON per fitted series in run.h5's analysis, the portal and reports, where 0.3.62 kept 200 points). The data's
    own x up to GRID_DATA; beyond, a narrow line on a long trace is still drawn at its top."""
    np = pytest.importorskip("numpy")
    from labharness import analysis, fitting
    xs = [i * 0.1 for i in range(20000)]
    ys = [5.0 + 3.0 * math.exp(-x / 400.0) + 0.001 * math.sin(i * 1.7) for i, x in enumerate(xs)]
    s = analysis.analyze_curve(xs, ys, "t", "tc.T_sample", "s", "K", None, None, None, None)
    assert s.get("fit") and len(s["fit"]["x"]) <= 4500, len((s.get("fit") or {}).get("x") or [])   # GRID_DATA, more
    x = np.linspace(3.5e9, 4.5e9, 40001)
    f0, w = 4.0000193e9, 1.5e5

    def at(g):
        return -40 + 25 / (1 + ((g - f0) / (w / 2)) ** 2)
    grid = fitting.drawn_grid(float(x.min()), float(x.max()), x, at, 200)
    assert grid.size <= 4500 and float(np.max(at(grid))) > -15.1, (grid.size, np.max(at(grid)))


def test_f035_a_registry_model_the_analysis_weighs_is_drawn_at_its_peak():
    """0.3.63's review: the analysis drew a registry model a recipe names (the resonator's, the pump-probe's exp_irf)
    on 200 even points, so a line narrower than their step lost its top again (Aisha, F035)."""
    np = pytest.importorskip("numpy")
    from labharness import analysis
    x = np.linspace(3.5e9, 4.5e9, 2001)
    f0, w = 4.0000193e9, 1.5e6
    y = 1e-3 + 1e-2 / (1 + ((x - f0) / (w / 2)) ** 2) + 1e-5 * np.random.default_rng(1).standard_normal(x.size)
    r = analysis._registry_fit("lorentzian", x, y, "Hz", "W", False, None)
    b, a = r["values"][:2]
    assert float(np.max(r["curve"]["y"])) > b + 0.98 * a, (np.max(r["curve"]["y"]), b, a)


def test_f286_mei_report_points_marked_over_their_fit():
    """Mei, Adeyemi (F286, F327, Q068, Q023): in report PDFs the measured R_xx was hidden under the dashed fit."""
    from labharness.reports.chart import Chart, Series, layout
    xs = [i * 0.1 for i in range(400)]
    chart = Chart("R_xx", "smu.V", "V", "Ω", [Series("R_xx", xs, [1 + x for x in xs]),
                                               Series("fit", xs, [1 + x for x in xs], fit=True)])
    geo = layout(chart, 300, 200, lambda t, s: len(t) * s * 0.5)
    assert geo.markers and len(geo.markers[0][1]) >= 100


def test_f221_sam_trip_label_reads(rt):
    """Sam (F221): a report plot's trip label read 'tripped at after the last point (20.08 K)'."""
    c = rt._collector()
    marks = c._trip_marks({"drive": "laser.power", "reading": "tc.T_sample", "limit": 20, "value": 20.08,
                           "unit": "K", "at_text": "12 mW", "value_text": "20.08 K", "guard": "20 K",
                           "detail": "tc.T_sample 20.08 K"},
                          {"key": "tc.T_sample", "unit": "K"}, {"key": "t", "unit": "s"},
                          [__import__("labharness.reports.chart", fromlist=["Series"]).Series("T", [0, 1], [2, 20])],
                          [{"t": 0, "tc.T_sample": 2}, {"t": 1, "tc.T_sample": 20}])
    names = [m.name for m in marks]
    assert any(n.startswith("tripped after the last point") for n in names) and \
        not any("at after" in n for n in names), names


def test_f247_alex_script_sweep_up_and_down_drawn_apart(rt):
    """Alex (F247, Q173): a script's I-V there and back (iv_gate.py) was one 'I' series in its report, where a plan's
    is up blue, down orange; its recorded order says which way each point went."""
    from labharness.reports.collect import _one_turn
    up = [0.1 * k for k in range(11)]
    rows = [{"smu.V": v, "smu.I": v * 1e-9} for v in up + up[::-1][1:]]
    cols = {"axes": [{"key": "smu.V", "unit": "V"}], "measures": [{"key": "smu.I", "unit": "A", "kind": "scalar"}]}
    charts = rt._collector()._charts(rows, cols, {}, {})
    assert [s.name for s in charts[0].series] == ["up", "down"], [s.name for s in charts[0].series]
    assert not _one_turn([0, 1, 0, 1, 0, 1]) and not _one_turn([1, 2, 3, 4, 5]) and _one_turn([0, 1, 2, 3, 2, 1, 0])


def test_f200_ngozi_fit_axis_of_an_oe_field_in_t_is_mu0(rt, tmp_path):
    """Ngozi (F200): fit_run with x_unit T on a field in Oe labelled its axis 'field (T)', not μ0·field as data.md
    and plot_runs say."""
    from labharness import datatools, plotting
    run = imported(rt, tmp_path, "mr.csv", "field (Oe),R (Ohm)\n" + "".join(
        "%d,%.6f\n" % (b, 100 + 1e-7 * b * b) for b in range(-20000, 20001, 1000)))
    seen = {}
    real = plotting.fit_figure

    def spy(result, curve, x_label, y_label, title="", **given):
        seen["x"] = x_label
        return real(result, curve, x_label, y_label, title, **given)
    plotting.fit_figure = spy
    try:
        datatools.fit_run(rt, run, "quadratic", x="field", y="r", x_unit="T", keep=False)
    finally:
        plotting.fit_figure = real
    assert seen["x"] == "μ0·field", seen


def test_fit_run_labels_name_their_unit_once_and_convert(rt, monkeypatch):
    """0.3.63's review: fit_run's x_label and y_label (Haines, Q228) 'Field (T)' and 'R_xx (Ω)' were drawn 'Field (T)
    (T)' and 'R_xx (Ω) (Ω)'; 'Field (mT)' read 'Field (mT) (T)' with its ticks in T; a label in a unit of another
    kind was drawn with the values' unit after it."""
    from labharness import datatools, plotting
    xs = [0.5 * k for k in range(1, 21)]
    ys = [2.0 * x + 1.0 + 0.01 * ((k * 7) % 5) for k, x in enumerate(xs)]
    seen = []
    real = plotting.fit_figure
    monkeypatch.setattr(plotting, "fit_figure", lambda *a, **k: seen.append(real(*a, **k)) or seen[-1])

    def caption(**labels):
        datatools.fit_run(rt, model="linear", x_values=xs, y_values=ys, x_unit="T", y_unit="Ω", **labels)
        return plotting.caption(seen[-1]).splitlines()
    top, bottom = caption(x_label="Field (T)", y_label="R_xx (Ω)")
    assert top.startswith("Plot: R_xx (Ω) vs Field (T); x from 0.5 T to 10 T") and "(Ω) (Ω)" not in top, top
    assert bottom.startswith("Plot: residuals (mΩ) vs Field (T);"), bottom
    top, _ = caption(x_label="Field (mT)", y_label="R_xx (Ω)")
    assert "vs Field (mT); x from 500 mT to 10000 mT" in top, top
    with pytest.raises(datatools.ToolError, match="x_label says ps, but x is in T"):
        caption(x_label="Delay (ps)")
    top, _ = caption(x_label="Delay (ps)", assume_unit=True)
    assert "vs Delay (ps); x from 0.5 ps to 10 ps" in top, top


def test_f232_tomas_look_at_r_xx_map_in_ohms(rt):
    """Tomás (F232): look_at column R_xx on a gate map drew the raw lockin.X in µV (0.3.63's first fix never ran: it
    waited for a chain without an excitation)."""
    np = pytest.importorskip("numpy")
    rt.measurement_chain("setup", {"excitation": {"source": "lockin.amplitude", "form": "rms", "series_resistor": 1e7},
                                   "readings": {"lockin.X": {"gain": 1, "name": "R_xx"}}})
    said = rt.run("plan: map\nsetup: {lockin.amplitude: 0.01, smu.output: on}\n"
                  "sweep: {magnet.B: {from: 0, to: 0.18, points: 10}, smu.V: {from: 0, to: 1, points: 10}}\n"
                  "measure: [lockin.X]\nafter: {smu.V: 0}")
    _, caption = rt.look(run_id(said), column="R_xx")
    assert re.search(r"Map: R_xx as color .*dark purple [\d.]+ kΩ to yellow [\d.]+ kΩ", caption), caption
    from labharness.chain import Derived, resistance   # a map that swept its excitation: each point over its own
    d = Derived((2.0, "R", "Ω", ""), "lockin.amplitude", 1e-6)
    assert resistance(np.array([1.0, 1.0]), d, np.array([1e-6, 2e-6])).tolist() == [2.0, 1.0]
    assert resistance(np.array([1.0, 3.0]), d, np.array([np.nan, np.nan])).tolist() == [2.0, 6.0]


def test_q063_adeyemi_normalised_overlay_in_percent(rt, tmp_path):
    """Adeyemi (F323, Q063): a normalised MR-in-% overlay was refused on its factor of 100 and needed assume_unit."""
    from labharness import datatools
    run = imported(rt, tmp_path, "mr2.csv", "B (T),R (Ohm)\n" + "".join(
        "%.2f,%.9e\n" % (b / 10, 96.899e-6 * (1 + 0.05 * (b / 10) ** 2)) for b in range(0, 21)))
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "b", "y": "r", "normalize": "first", "change": True,
                                        "unit": "%"}])
    assert re.search(r"y from 0 % to 20(\.0+)? %", text), text


def test_matplotlib_is_bundled_for_run_python():
    """Ngozi (Y056, F119): run_python said 'not installed: scipy, lmfit, matplotlib', so a figure couldn't be restyled
    there. The owner: matplotlib is bundled, as SciPy (the app and the agent and web extras)."""
    spec = (ROOT / "packaging" / "kelvin.spec").read_text(encoding="utf-8")
    assert '("matplotlib", "matplotlib",' in spec
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for extra in ("agent", "web"):
        block = pyproject.split("\n%s = [" % extra)[1].split("]\n")[0]
        assert '"matplotlib>=' in block, (extra, block)
    sandbox = (ROOT / "src" / "labharness" / "data" / "sandbox" / "kelvin_sandbox.py").read_text(encoding="utf-8")
    assert "matplotlib.use(\"Agg\")" in sandbox


def test_figure_record_keeps_its_look_and_rebuild_takes_it(rt, tmp_path):
    """Journey: Ngozi's Fig. 1 at 8.6 cm, 9 pt, inward ticks, open squares and triangles, the kept fits over them;
    drawn again from its record as it was, then larger for a talk."""
    from labharness import datatools
    run = imported(rt, tmp_path, "rt.csv", "T (K),R (Ohm)\n" + "".join(
        "%.1f,%.6f\n" % (t, 10 + 0.02 * t) for t in [2 + 1.5 * k for k in range(200)]))
    datatools.fit_run(rt, run, "linear", x="temperature", y="r", name="RT_linear")
    _, text = datatools.plot_runs(rt, [{"run": run, "x": "temperature", "y": "r", "marker": "s", "open": True,
                                        "color": "black", "fit": "RT_linear", "label": "Film A",
                                        "fit_label": "linear fit"}],
                                  x_label="T (K)", y_label="R_{xx} (Ω)", width="8.6 cm", font_size=9, ticks="in",
                                  name="Fig1")
    assert "3.39 in wide" in text and "8.6 x" in text and "9 pt text" in text and "ticks in" in text, text
    assert "dashed linear fit: the fit RT_linear kept with" in text, text
    record = re.search(r"its record: (\S+)\.json", text).group(1)
    saved = json.loads((Path(rt.data_dir) / "figures" / (record + ".json")).read_text(encoding="utf-8"))
    spec = saved.get("spec") or saved
    assert spec["font_size"] == 9 and spec["ticks"] == "in" and spec["curves"][0]["marker"] == "s"
    _, again = datatools.rebuild_figure(rt, record)
    assert "9 pt text" in again and "ticks in" in again, again
    _, talk = datatools.rebuild_figure(rt, record, style="slides")
    assert "slides" in talk, talk


def test_q164_ngozi_a_kept_fit_in_its_curves_colour(rt, tmp_path, monkeypatch):
    """Ngozi (Q164): 'fit lines drawn on top in the curve's colour' as an option; dark stays the default."""
    from labharness import datatools, plotting
    run = imported(rt, tmp_path, "rt2.csv", "T (K),R (Ohm)\n" + "".join(
        "%.1f,%.6f\n" % (t, 10 + 0.02 * t) for t in [2 + 1.5 * k for k in range(60)]))
    datatools.fit_run(rt, run, "linear", x="temperature", y="r", name="lin")
    seen = []
    monkeypatch.setattr(plotting, "to_png", lambda fig: seen.append(fig) or b"\x89PNG\r\n\x1a\n")
    for asked, want in (("curve", "000000"), ("", plotting.FIT), ("red", "e34948")):
        datatools.plot_runs(rt, [{"run": run, "x": "temperature", "y": "r", "color": "black", "fit": "lin",
                                  "fit_color": asked}], formats=["png"])
        data, fit = seen[-1].panels[0].curves
        assert data.color == "000000" and fit.color == want and fit.style == "fit", (asked, fit.color)
