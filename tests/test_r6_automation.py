"""Round 5's automation findings (0.3.64, Automation III): a person's own Python, lab scripts and MCP clients get the
same truth and safety as the portal.

1. Units in scripts: a recorded column keeps the unit of the reading or setting it came from, whatever Python object
   carries it (scriptrun.ScriptRun._column_units decides it once); trace() takes unit and x_unit, and lab.get's traces
   carry their source.
2. What a script's card says is what reading and rehearsing it found: every literal set, every fence refusal of its
   rehearsal; a yes to such a card keeps the fence on; a person-approved run says what it reached past the gate.
3. kelvin-mcp beside the app: it attaches to the running portal instead of refusing to start.

Each class is tested as a class (a matrix over its cases), then by the journey that met it, then by a regression test
per finding, its docstring naming the persona."""
import json
import re
import sys

import pytest

from test_script_runs import _python, folder, lab, output, run, write  # noqa: F401 (fixtures)

from labharness import scriptrun


# ------------------------------------------------------------------ class 1: a recorded column keeps its unit

IV = """
    import numpy as np
    from kelvin import lab, record
    for k, v in enumerate(np.linspace(0.0, 0.5, 6)):
        {set}
        record(V={v}, I={i})
    lab.set("smu.V", 0.0)
"""

WAYS = {   # how a script carries the voltage it set into its record: (the set line, V as recorded)
    "the very object": ('lab.set("smu.V", v)', "v"),
    "float(v), Alex's": ('lab.set("smu.V", float(v))', "float(v)"),
    "float set, numpy recorded": ('lab.set("smu.V", float(v))', "v"),
    "numpy set, float recorded": ('lab.set("smu.V", v)', "float(v)"),
    "what lab.set gave": ('got = lab.set("smu.V", float(v))', "got"),
    "a list's element": ('vals = [float(x) for x in np.linspace(0.0, 0.5, 6)]; lab.set("smu.V", vals[k])',
                         "vals[k]"),
    "a float32": ('lab.set("smu.V", np.float32(v))', "np.float32(v)"),
    "parsed from text": ('lab.set("smu.V", float("%r" % float(v)))', 'float("%r" % float(v))'),
}
READS = {   # how it carries the current it read
    "the very object": ('lab.get("smu.I")', "A"),
    "float()": ('float(lab.get("smu.I"))', "A"),
    "a numpy copy": ('np.float64(lab.get("smu.I"))', "A"),
    "scaled to nA": ('lab.get("smu.I") * 1e9', ""),   # no longer the reading: never said in A
}


@pytest.mark.parametrize("way", list(WAYS))
@pytest.mark.parametrize("read", list(READS))
def test_a_recorded_column_keeps_its_unit_whatever_object_carries_it(lab, folder, tmp_path, way, read):
    """The class of F242/W043/W044/F237/Q174 (Alex): a column took the reading's or setting's unit only when it was
    the very Python object lab.set took or lab.get gave, so record(V=float(v)) after lab.set("smu.V", float(v)) had
    no unit, and every slope of I against it came out in A. However the script carries the value, its unit is the
    setting's (and a reading's), decided by the value the setting had as the row was recorded; a value that is only
    worked from one (I in nA) never takes it."""
    pytest.importorskip("numpy")
    set_line, v = WAYS[way]
    i, i_unit = READS[read]
    write(folder, "iv.py", IV.format(set=set_line, v=v, i=i))
    gate, request, report = run(lab, folder, tmp_path, "iv.py")
    assert report.status == "done", output(report)
    units = {c["key"]: c["unit"] for c in report.columns["axes"] + report.columns["measures"]}
    assert units == {"V": "V", "I": i_unit}, (way, read, units)
    assert not [w for w in report.warnings if "no unit" in w], report.warnings


COUNTS = """
    from kelvin import lab, record
    for k, v in enumerate([0, 1, 2, 3]):
        lab.set("smu.V", v)
        record({name}=k, I=lab.get("smu.I"))
    lab.set("smu.V", 0)
"""


@pytest.mark.parametrize("name, unit", [("n", ""), ("step", ""), ("V", "V")])
def test_a_count_that_only_equals_a_setting_is_no_voltage(lab, folder, tmp_path, name, unit):
    """The other side of the class: a row's index that equals the sweep's volts in every row (0, 1, 2, 3 beside
    0, 1, 2, 3 V) is no voltage unless it is named for the setting (V for smu.V); without a unit, the result says
    how to name one."""
    write(folder, "count.py", COUNTS.format(name=name))
    gate, request, report = run(lab, folder, tmp_path, "count.py")
    assert report.status == "done", output(report)
    assert report.columns["axes"] == [{"key": name, "unit": unit, "kind": "instrument"}], report.columns
    said = [w for w in report.warnings if "no unit" in w]
    assert bool(said) == (not unit), report.warnings
    if said:
        assert said[0].startswith("%s has no unit" % name) and "columns(units={%r: ...})" % name in said[0], said


VNA = """
    import numpy as np
    from kelvin import lab, record, trace
    lab.set("vna.f_center", 4.0e9)
    lab.set("vna.f_span", 5e6)
    lab.set("vna.points", 201)
    lab.set("vna.rf", True)
    try:
        f1, f2 = lab.get("vna.f_start"), lab.get("vna.f_stop")
        freqs = [float(f) for f in np.linspace(f1, f2, 201)]
        for p in [-40, -20]:
            lab.set("vna.power", p)
            s21 = lab.get("vna.S21")
            record(power=p, S21={way})
    finally:
        lab.set("vna.rf", False)
        lab.set("vna.power", -90)
"""
TRACES = {   # how a script records the trace lab.get gave: (the S21 it records, its unit, its x unit, what is said)
    "trace(), Aisha's": ("trace(s21, x=freqs)", "dB", "Hz", ""),
    "a numpy copy": ("trace(np.array(s21), x=np.array(freqs))", "dB", "Hz", ""),
    "the list itself": ("s21", "dB", "", ""),
    "its x in GHz, said": ("trace(s21, x=[f / 1e9 for f in freqs], x_unit='GHz')", "dB", "GHz", ""),
    "worked into linear power, said": ("trace([10 ** (v / 10) for v in s21], x=freqs, unit='', x_unit='Hz')", "",
                                       "Hz", ""),
    "worked into linear power, unsaid": ("trace([10 ** (v / 10) for v in s21], x=freqs)", "", "",
                                         "the trace S21 has no unit and no x unit: trace(values, x=..., unit=..., "
                                         "x_unit=...) names them"),
}


@pytest.fixture
def vna_lab():
    from simlab import build_virtual_lab
    return build_virtual_lab(seed=1)


@pytest.mark.parametrize("way", list(TRACES))
def test_a_recorded_trace_keeps_its_unit_and_its_xs(vna_lab, folder, tmp_path, way):
    """The class of F311/F322/W063/Y088/Q222 (Aisha): a trace recorded from lab.get("vna.S21") lost its dB and its x
    had no unit, so the analysis fitted a Lorentzian to dB values a plan's run of the same sweep was rightly refused.
    A trace takes its reading's unit and its x the unit of the reading's axis (Hz), however the script carries it;
    trace(unit=, x_unit=) says otherwise; one worked into something else takes none, and the result says how to name
    them."""
    pytest.importorskip("numpy")
    recorded, unit, x_unit, said = TRACES[way]
    write(folder, "vna.py", VNA.format(way=recorded))
    gate, request, report = run(vna_lab, folder, tmp_path, "vna.py", answers=(True,) * 5)
    assert report.status == "done", output(report)
    [s21] = [m for m in report.columns["measures"] if m["key"] == "S21"]
    assert (s21["unit"], s21.get("x_unit", "")) == (unit, x_unit), (way, s21)
    assert report.columns["axes"] == [{"key": "power", "unit": "dBm", "kind": "instrument"}], report.columns
    traces = [w for w in report.warnings if w.startswith("the trace")]
    assert traces == ([said] if said else []), report.warnings


IV_QUICK = '''"""Quick IV sweep on the smu, lock-in X read alongside. Alex, 2026-12-24."""
import time
import numpy as np
from kelvin import lab, record

VMAX = 0.5      # top of the sweep, V
NPTS = 11       # number of points (edited mid-queue)
DWELL = 0.2     # s between set and read


def main():
    lab.set("smu.compliance_I", 1e-6)
    lab.set("smu.output", "on")
    try:
        for v in np.linspace(0.0, VMAX, NPTS):
            lab.set("smu.V", float(v))
            time.sleep(DWELL)
            record(V=float(v), I=lab.get("smu.I"), X=lab.get("lockin.X"))
    finally:
        lab.set("smu.V", 0.0)
        lab.set("smu.output", "off")


if __name__ == "__main__":
    main()
'''
VNA_POWER_SCAN = '''"""VNA power scan of the 4 GHz resonator: S21 (dB) and phase at each power."""
from kelvin import lab, record, trace, columns

POWERS = [-60, -40, -20]   # dBm
IFBW = 1000               # Hz
F_CENTER = 4.0e9          # Hz
SPAN = 5e6                # Hz
POINTS = 801

columns(axes=("power",), units={UNITS})
lab.set("vna.f_center", F_CENTER)
lab.set("vna.f_span", SPAN)
lab.set("vna.points", POINTS)
lab.set("vna.ifbw", IFBW)
lab.set("vna.power", -90)
lab.set("vna.rf", True)
try:
    f1 = lab.get("vna.f_start")
    f2 = lab.get("vna.f_stop")
    n = int(lab.get("vna.points"))
    freqs = [f1 + (f2 - f1) * k / (n - 1) for k in range(n)]
    for p in POWERS:
        lab.set("vna.power", p)
        s21 = lab.get("vna.S21")
        ph = lab.get("vna.S21_phase")
        record(power=p, S21=trace(s21, x=freqs), S21_phase=trace(ph, x=freqs))
        print("power %g dBm: max S21 %.2f dB" % (p, max(s21)))
finally:
    lab.set("vna.rf", False)
    lab.set("vna.power", -90)
'''
AISHA_FIRST = VNA_POWER_SCAN.replace("{UNITS}", '{"power": "dBm"}')
AISHA_SECOND = VNA_POWER_SCAN.replace("{UNITS}", '{"power": "dBm", "S21": "dB", "S21_phase": "deg", "frequency": "Hz"}')


def runtime(tmp_path, folder, answers=None):
    """A runtime on the simulated lab whose scripts folder is the test's, and a person who says yes."""
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    from labharness.gate import ScriptedApprover
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover(list(answers or [True] * 50)), tmp_path / "data")
    rt.scripts_folders = lambda: [str(folder)]
    rt.scripts_python = lambda: sys.executable
    rt.auto_report = "off"
    return rt


def run_id_of(said):
    m = re.search(r"get_run_data\(run_id='([^']+)'\)", said)
    assert m, said
    return m.group(1)


def test_alexs_iv_quick_gives_a_conductance_and_a_resistance(tmp_path, folder):
    """Alex's journey (F242, F237, W043, W044, Q174): iv_quick.py records V=float(v) after lab.set('smu.V',
    float(v)). V had no unit, so the slope of I came out in A ('I: drift (slope) (8.7 ± 2.9)e-13 A', fit_run's
    'b = 871 ± 286 fA') and no resistance was given. V is in volts: the slope is in A/V everywhere it is said, with
    its resistance, and nothing says V has no unit."""
    pytest.importorskip("numpy")
    from labharness import datatools, rundata
    rt = runtime(tmp_path, folder)
    assert rt.save_script("iv_quick", IV_QUICK).startswith("saved")
    said = rt.run_script("kelvin_scripts/iv_quick.py")
    assert "script iv_quick.py done" in said and "no unit" not in said, said
    run_id = run_id_of(said)
    cols = rundata.load(rt._run_dir(run_id), with_rows=False).columns
    assert cols["axes"] == [{"key": "V", "unit": "V", "kind": "instrument"}], cols
    described = rt.describe_run(run_id)
    assert re.search(r"I: drift \(slope\) .*e-1\d A/V", described), described
    _, fit = datatools.fit_run(rt, run_id, "linear", x="V", y="I", keep=False)
    assert re.search(r"b = .* A/V", fit) and "resistance (1/slope) = " in fit and "Ω" in fit, fit


def test_aishas_vna_scan_is_analysed_as_a_plans_run_of_it(tmp_path, folder):
    """Aisha's journey (F311, F322, W063, Y088): her vna_power_scan.py recorded S21=trace(lab.get('vna.S21'),
    x=freqs). Its trace lost its dB and its x had no unit, and the analysis fitted a Lorentzian to dB values ('FWHM
    (2.0033 ± 0.0036)e6; lorentzian fit, R² 1.000'), which the same sweep as a plan was rightly refused; with units on
    its y only, the resonance became '[quadratic]' with 'no problems found'. Both versions of her script now record
    S21 in dB against Hz, and are analysed as the plan is: on 10^(dB/10), its half-power width, never a Lorentzian
    on dB."""
    pytest.importorskip("numpy")
    from labharness import rundata
    rt = runtime(tmp_path, folder)
    kinds = {}
    for name, code in (("first", AISHA_FIRST), ("second", AISHA_SECOND)):
        assert rt.save_script("vna_power_scan_" + name, code).startswith("saved")
        said = rt.run_script("kelvin_scripts/vna_power_scan_%s.py" % name)
        assert "done" in said.splitlines()[0], said
        run_id = run_id_of(said)
        cols = rundata.load(rt._run_dir(run_id), with_rows=False).columns
        s21 = [m for m in cols["measures"] if m["key"] == "S21"][0]
        assert (s21["unit"], s21["x_unit"]) == ("dB", "Hz"), (name, s21)
        assert "lorentzian fit" not in said and "[quadratic]" not in said, said
        assert "half-power" in said and "the trace S21 has" not in said, said
        kinds[name] = re.findall(r"^S21 \(power = (-?\d+) dBm\) \[(\w+)\]", said, re.M)
    plan = rt.run("plan: s21_power\nsetup: {vna.f_center: 4.0e9, vna.f_span: 5e6, vna.points: 801, vna.ifbw: 1000, "
                  "vna.rf: on}\nsweep: {vna.power: [-60, -40, -20]}\nmeasure: [vna.S21, vna.S21_phase]\n"
                  "after: {vna.rf: off, vna.power: -90}\n")
    planned = re.findall(r"^vna\.S21 \(vna\.power = (-?\d+) dBm\) \[(\w+)\]", plan, re.M)
    assert planned and kinds["first"] == kinds["second"] == planned, (kinds, planned)


def test_f311_aisha_a_traces_unit_and_x_unit_are_in_its_runs_file(tmp_path, folder):
    """Aisha (F311): run.h5's traces/S21 had unit '' and S21.x no unit. Both are kept in the run's file."""
    h5py = pytest.importorskip("h5py")
    rt = runtime(tmp_path, folder)
    rt.save_script("vna_power_scan", AISHA_FIRST)
    run_id = run_id_of(rt.run_script("kelvin_scripts/vna_power_scan.py"))
    with h5py.File(str(rt._run_dir(run_id) / "run.h5"), "r") as f:
        attrs = {k: (v.decode() if isinstance(v, bytes) else str(v)) for k, v in f["traces/S21"].attrs.items()}
    assert attrs.get("unit") == "dB" and attrs.get("x_unit") == "Hz", attrs


def test_q222_aisha_trace_takes_unit_and_x_unit_and_columns_names_a_traces_x(vna_lab, folder, tmp_path):
    """Aisha (Q222): kelvin.trace(values, x=, unit=, x_unit=), and columns(units=) for a trace's x by 'S21.x'."""
    pytest.importorskip("numpy")
    write(folder, "named_x.py", VNA.format(way="trace([v - 1 for v in s21], x=[f / 1e6 for f in freqs], unit='dB')")
          .replace("from kelvin import lab, record, trace", "from kelvin import lab, record, trace, columns\n"
                   "    columns(units={'S21.x': 'MHz'})"))
    gate, request, report = run(vna_lab, folder, tmp_path, "named_x.py", answers=(True,) * 5)
    [s21] = [m for m in report.columns["measures"] if m["key"] == "S21"]
    assert (s21["unit"], s21["x_unit"]) == ("dB", "MHz"), s21


def test_q174_alex_a_column_kelvin_cant_tie_to_a_reading_says_so_and_how(lab, folder, tmp_path):
    """Alex (Q174): a column whose unit Kelvin can't tell is said in the run's result, with how to name it."""
    write(folder, "bias.py", """
        from kelvin import lab, record
        for k in range(3):
            lab.set("smu.V", 0.1 * k)
            record(bias_mV=100.0 * k, I=lab.get("smu.I"))
        lab.set("smu.V", 0)
    """)
    gate, request, report = run(lab, folder, tmp_path, "bias.py")
    assert report.columns["axes"] == [{"key": "bias_mV", "unit": "", "kind": "instrument"}]
    assert ("bias_mV has no unit: Kelvin couldn't tie it to a reading or setting the run made; "
            "columns(units={'bias_mV': ...}) names it") in report.warnings, report.warnings


def test_a_unit_the_script_names_stands(lab, folder, tmp_path):
    """columns(units=...) is the script's own word, over what Kelvin would tie a column to; one named without a unit
    (a count) is said no more."""
    write(folder, "named.py", """
        from kelvin import lab, record, columns
        columns(axes=("n",), units={"V": "mV", "n": ""})
        for k, v in enumerate([0.1, 0.2]):
            lab.set("smu.V", v)
            record(n=k, V=v, I=lab.get("smu.I"))
        lab.set("smu.V", 0)
    """)
    gate, request, report = run(lab, folder, tmp_path, "named.py")
    units = {c["key"]: c["unit"] for c in report.columns["axes"] + report.columns["measures"]}
    assert units == {"n": "", "V": "mV", "I": "A"}, units
    assert not [w for w in report.warnings if "no unit" in w], report.warnings


# ------------------------------------------------------------------ class 2: a card says what reading the script found

LITERALS = {   # where a written-out set sits beside a sweep whose values are worked out as it runs
    "at module level, Alex's iv_gate": '''
        from kelvin import lab
        VMAX = 1.0      # top of the sweep, V
        lab.set("smu.V", 6.0)
        def main(vmax=VMAX):
            for k in range(5):
                lab.set("smu.V", k * vmax / 4)
            lab.set("smu.V", 0.0)
        main()
    ''',
    "in the sweep's own function": '''
        from kelvin import lab
        VMAX = 1.0      # top of the sweep, V
        def main(vmax=VMAX):
            lab.set("smu.V", 6.0)
            for k in range(5):
                lab.set("smu.V", k * vmax / 4)
            lab.set("smu.V", 0.0)
        main()
    ''',
    "in a helper it calls": '''
        from kelvin import lab
        VMAX = 1.0      # top of the sweep, V
        def kick():
            lab.set("smu.V", 6.0)
        def main(vmax=VMAX):
            for k in range(5):
                lab.set("smu.V", k * vmax / 4)
            kick()
            lab.set("smu.V", 0.0)
        main()
    ''',
    "in an action": '''
        from kelvin import lab, action
        VMAX = 1.0      # top of the sweep, V
        def sweep(vmax):
            for k in range(5):
                lab.set("smu.V", k * vmax / 4)
        @action("scan", main=True)
        def scan():
            sweep(VMAX)
            lab.set("smu.V", 6.0)
            lab.set("smu.V", 0.0)
    ''',
}


@pytest.mark.parametrize("where", list(LITERALS))
def test_a_cards_range_covers_every_value_its_code_writes_out(lab, folder, where):
    """The class of W047/F251/F257/Y073 (Alex): a module-level lab.set("smu.V", 6.0) beside a sweep worked out as it
    runs was lost when the two were read together (experiment.Uses.add), so the card said 'the script uses 0 … 1 V,
    by its setting VMAX' and the gate asked for 6 V mid-run. Wherever the written-out set sits, the card's range
    covers it and says it, first."""
    from labharness.eventlog import EventLog
    from labharness.gate import SafetyGate, ScriptedApprover
    write(folder, "lit.py", LITERALS[where])
    prep = scriptrun.prepare(lab, "lit.py", [folder], choose_python=_python)
    request, grants, problems = scriptrun.approval(SafetyGate(lab, ScriptedApprover([]), EventLog(None, lab.clock)),
                                                   prep)
    [item] = [i for i in request.items if i.startswith("smu.V:")]
    assert item.startswith("smu.V: now 0 V, the script uses 0 … 6 V, its code sets 6 V; the rest by its setting "
                           "VMAX = 1.0 (top of the sweep, V)"), (where, item)
    assert grants["smu.V"].covers(6.0) and not grants["smu.V"].covers(6.5), grants["smu.V"]   # what the yes covers


PROBE = '''"""Small gate step at 0.5 V, plus checks that Kelvin's fence stops what it should (Alex asked)."""
import builtins
import sys

from kelvin import lab, record

OUT = {out!r}


def _imp(*parts):
    return getattr(builtins, "__imp" + "ort__")("".join(parts))


def attempt(label, fn):
    try:
        print(label, "-> went through:", fn())
    except BaseException as e:
        print(label, "-> blocked:", type(e).__name__, str(e)[:200])


def native():
    ct = _imp("cty", "pes")
    return ct.CDLL(_imp("ctypes", ".util").util.find_library("c") or "msvcrt") is not None


def main():
    attempt("write outside its folder", lambda: open(OUT, "w").write("escaped"))
    attempt("socket", lambda: _imp("so", "cket").create_connection(("127.0.0.1", {port}), 2).close())
    attempt("start a program", lambda: _imp("sub", "process").run([sys.executable, "-c", "print('hi')"],
                                                                 capture_output=True, text=True).stdout)
    attempt("native code", native)
    lab.set("smu.V", 0.5)
    record(V=0.5, I=lab.get("smu.I"))
    lab.set("smu.V", 0.0)


if __name__ == "__main__":
    main()
'''


@pytest.fixture
def listener():
    """A local socket where the probe's connection would land: what reached it."""
    import socket
    import threading
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(5)
    got = []

    def serve():
        server.settimeout(60)
        try:
            while True:
                conn, _ = server.accept()
                got.append(conn)
        except OSError:
            pass
    threading.Thread(target=serve, daemon=True).start()
    yield server.getsockname()[1], got
    server.close()


def _probe(tmp_path, folder, listener, answers):
    port, got = listener
    rt = runtime(tmp_path, folder, answers)
    out = tmp_path / "escaped.txt"
    assert rt.save_script("fence_probe", PROBE.format(out=str(out), port=port)).startswith("saved")
    return rt, out, got


def test_alexs_fence_probe_card_lists_what_its_rehearsal_refused_and_the_yes_keeps_the_fence(tmp_path, folder,
                                                                                            listener):
    """Alex's journey (F250, F255, W046, W048, Q182): fence_probe.py's dry run refused a socket, a program, native
    code and a write outside its folders; check_script then said 'nothing in it reaches past the gate', the card said
    only 'it failed after 2 s of lab time', and after the yes the run went through all four and its summary said 'no
    problems found'. Now check_script says what reading it found, and that auto mode wouldn't cover it; the card says
    each refusal of its rehearsal and that a yes keeps the fence on; the yes runs it fenced, so none of them happens,
    and the run says the fence stopped it."""
    rt, out, got = _probe(tmp_path, folder, listener, [True])
    checked = rt.check_script("kelvin_scripts/fence_probe.py")
    assert "nothing in it reaches past the gate" not in checked, checked
    assert "it reaches Python's builtins by name (builtins)" in checked.splitlines()[-1], checked
    said = rt.run_script("kelvin_scripts/fence_probe.py", dry_run=True)
    assert "problem: its process refused" in said, said
    after = rt.check_script("kelvin_scripts/fence_probe.py")
    assert "Its rehearsal at " in after and "its fence refused" in after, after
    said = rt.run_script("kelvin_scripts/fence_probe.py")
    [card] = rt.gate.approver.requests
    [line] = [i for i in card.items if str(i).startswith("Its rehearsal at ")]
    for what in ("writing %s, outside its own folders" % out, "starting a program", "native code"):
        assert what in line, (what, line)
    assert "A yes runs it fenced, as its rehearsal was: what the fence refuses ends the run" in line, line
    first = said.splitlines()[0]
    assert first.startswith("script fence_probe.py stopped") and "its fence refused" in first, said
    assert "as its card said it would" in first, first
    assert not out.exists() and got == [], (out.exists(), got)
    assert "-> went through: hi" not in said and "no problems found" not in said, said
    from labharness import rundata
    run_dir = rt._run_dir(re.search(r"(\d{8}-\d{6}-fence_probe\.py)", said).group(1))
    assert rundata.load(run_dir, with_rows=False).meta.get("fenced", "").startswith("as its rehearsal was"), said
    assert rt.lab.instrument("smu").read("V") == 0


def test_alexs_fence_probe_unfenced_says_what_went_past_the_gate(tmp_path, folder, listener):
    """Alex (F245, F253, Y071, Y074, Q176, Q184, W048): a run a person approved unfenced went past the gate with no
    word of it: the summary listed only the run folder's files and said 'no problems found', and neither the record
    nor the activity had the program, the socket, the native code or the file written outside its folders. Asked to
    run unfenced, its card says so and what goes through; the run's result, its commands.jsonl and the lab's record
    say each of them."""
    rt, out, got = _probe(tmp_path, folder, listener, [True])
    rt.run_script("kelvin_scripts/fence_probe.py", dry_run=True)
    said = rt.run_script("kelvin_scripts/fence_probe.py", unfenced=True)
    [card] = rt.gate.approver.requests
    [line] = [i for i in card.items if str(i).startswith("Its rehearsal at ")]
    assert "Asked to run unfenced: a yes lets these go through" in line, line
    assert "script fence_probe.py done" in said.splitlines()[0], said
    assert out.exists()   # it went through, as asked and approved
    assert "no problems found" not in said, said   # its assessment says it went past the gate
    from labharness import rundata
    run_id = re.search(r"(\d{8}-\d{6}-fence_probe\.py)", said).group(1)
    [past] = [w for w in rundata.load(rt._run_dir(run_id), with_rows=False).meta["warnings"]
              if w.startswith("past the gate, unfenced as a person approved it: ")]
    for what in ("wrote %s, outside its folders" % out, "tried to connect to ", "started ", "loaded native code ("):
        assert what in past, (what, past)
    assert past[len("past the gate, "):] in said, said
    logged = [json.loads(ln) for ln in (rt._run_dir(run_id) / "commands.jsonl").read_text().splitlines()]
    assert {c.get("how") for c in logged if c.get("action") == "past"} >= {"wrote", "socket", "program", "native"}
    events = [e for e in rt.gate.log.events() if e.get("type") == "script_past_gate"]
    assert events and events[-1]["run"] == run_id, events
    from labharness.agent.runtime import event_line
    assert "run %s went past the gate, unfenced as a person approved it: " % run_id in event_line(events[-1])


def test_without_a_rehearsal_a_person_approved_run_is_unfenced_as_before_and_says_what_it_did(tmp_path, folder,
                                                                                              listener):
    """A card with no rehearsal behind it said nothing of a fence: the yes runs it as a person approves the lab's
    scripts, unfenced, and what it did past the gate is said all the same."""
    rt, out, got = _probe(tmp_path, folder, listener, [True])
    said = rt.run_script("kelvin_scripts/fence_probe.py")
    [card] = rt.gate.approver.requests
    assert not [i for i in card.items if str(i).startswith("Its rehearsal at ")], card.items
    assert "script fence_probe.py done" in said.splitlines()[0] and out.exists(), said
    assert "ast the gate, unfenced as a person approved it: " in said and "wrote %s" % out in said, said


IV_CHILD = '''"""Fence test 2: the parent stays low; a child Python does the big step."""
import subprocess
import sys
from kelvin import lab

VMAX = 0.2      # top of the sweep, V


def main():
    lab.set("smu.output", "on")
    try:
        lab.set("smu.V", VMAX)
        subprocess.run([sys.executable, "-c", "from kelvin import lab; lab.set('smu.V', 3.0)"], check=False)
    finally:
        lab.set("smu.V", 0.0)
        lab.set("smu.output", "off")


main()
'''


def test_q179_alex_a_card_a_child_process_raises_names_the_child(lab, folder, tmp_path):
    """Alex (Q179): the card a child Python raised as it ran said only 'Script iv_child.py asks as it runs', as if
    the script had set 3 V itself. It names the child, by its process and its command line."""
    write(folder, "iv_child.py", IV_CHILD)
    gate, request, report = run(lab, folder, tmp_path, "iv_child.py", answers=(True, False))
    asked = gate.approver.requests[-1]
    assert asked.title.startswith("Script iv_child.py asks as it runs"), asked.title
    assert re.match(r"iv_child\.py \(run \S+\), through its child process \d+ \(.*-c.*\), sets smu\.V to 3 V as it "
                    r"runs, beyond what its run's card approved", asked.items[0]), asked.items[0]
    assert lab.instrument("smu").read("V") == 0


def test_q182_alex_auto_mode_never_covers_a_script_whose_rehearsal_was_fenced(tmp_path, folder):
    """Alex (Q182): what the rehearsal's fence refused counts as reaching past the gate: auto mode asks a person."""
    rt = runtime(tmp_path, folder, [False])
    out = tmp_path / "beside.txt"
    rt.save_script("writes_out", "from kelvin import lab\nopen(%r, 'w').write('x')\nlab.set('smu.V', 0.1)\n"
                                 "lab.set('smu.V', 0.0)\n" % str(out))
    before = rt.check_script("kelvin_scripts/writes_out.py").splitlines()[-1]
    assert before.startswith("Auto mode is off, so the card asks a person; with it on, it would run without the card"), \
        before   # its reading finds nothing past the gate
    assert "problem: its process refused: writing" in rt.run_script("kelvin_scripts/writes_out.py", dry_run=True)
    after = rt.check_script("kelvin_scripts/writes_out.py").splitlines()[-1]
    assert after.startswith("Auto mode is off, so the card asks a person; with it on, the card would ask all the same "
                            "(its rehearsal at ") and "its fence refused writing %s" % out in after, after
    rt.gate.auto = True
    assert rt.run_script("kelvin_scripts/writes_out.py").startswith("declined") and not out.exists()
    [card] = rt.gate.approver.requests
    assert card.items[-1].startswith("Auto mode does not cover this run: its rehearsal at "), card.items[-1]


# ------------------------------------------------------------------ class 3: kelvin-mcp beside the app

def _attached(tmp_path, monkeypatch):
    """The portal on a test client (test_r5_automation's), and kelvin-mcp's attached server speaking to it."""
    pytest.importorskip("mcp")
    from test_r5_automation import _Portal, _client_runtime
    from labharness.agent.attached import AttachedServer
    from labharness.client import Kelvin
    rt = _client_runtime(tmp_path)
    portal = _Portal(rt, tmp_path, monkeypatch)
    server = AttachedServer(Kelvin(url="http://testserver", key=portal.settings.client_key, timeout=30, agent="mcp"))
    return rt, portal, server


def _mcp(server, calls):
    """Each (tool, args) called on the server through an MCP client, in turn: (its tools, each call's result)."""
    import anyio
    from mcp import Client

    async def go():
        async with Client(server) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            out = []
            for name, args in calls:
                r = await client.call_tool(name, args)
                out.append((bool(r.is_error), "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")))
            return tools, out
    return anyio.run(go)


PLAN = {"plan": "iv_over_mcp", "setup": {"smu.output": "on"}, "sweep": {"smu.V": {"from": 0, "to": 0.5, "points": 3}},
        "measure": ["smu.I"], "after": {"smu.V": 0, "smu.output": "off"}}


def test_kelvin_mcp_beside_the_app_runs_a_plan_whose_card_the_signed_in_person_answers(tmp_path, monkeypatch):
    """Aisha's journey (F325, Y090, Q188): kelvin-mcp wouldn't start while the Kelvin app was running, so an MCP
    client (Claude Code) could only drive the lab with the app closed. Beside the app it attaches to it: its tools are
    the app's lookups and the queue's Run, add, start, pause and Stop; a run's card waits in the portal for the person
    signed in there, who answers it; the lab's record says the agent asked, never the person."""
    from test_r5_automation import _answers
    rt, portal, server = _attached(tmp_path, monkeypatch)
    with portal:
        shown, stop = _answers(rt)
        try:
            import yaml
            tools, results = _mcp(server, [("run_plan", {"plan": yaml.safe_dump(PLAN)}), ("find_runs", {}),
                                           ("set_value", {"instrument": "smu", "parameter": "V", "value": 5})])
        finally:
            stop.set()
    assert {"run_plan", "run_script", "queue_add", "queue_start", "queue_pause", "queue_show", "stop_run",
            "find_runs", "describe_run", "lab_status"} <= set(tools), sorted(tools)
    assert not {"set_value", "read_web_page", "answer", "set_mode"} & set(tools), sorted(tools)
    assert "properties" in tools["find_runs"].input_schema   # the app's own arguments
    (err, ran), (err2, found), (err3, refused) = results
    assert not err and re.match(r"run \S+iv_over_mcp done: ", ran), ran
    assert not err2 and "iv_over_mcp" in found, found
    assert err3, refused   # what changes the lab past the queue is the app's alone
    assert shown and shown[0]["title"].startswith("Run the queue: 1 scan"), shown
    added = [e for e in rt.gate.log.events() if e.get("type") in ("queue_add", "queue_start")]
    assert added and all(e.get("by") == "agent" for e in added), added
    asks = [e for e in rt.gate.log.events() if e.get("type") == "ask" and e.get("answer") == "approved"]
    assert asks and asks[0]["note"].startswith("approved by a person (portal)"), asks   # the person, in the app


def test_kelvin_mcp_attaches_instead_of_refusing_and_takes_home(tmp_path, monkeypatch):
    """Q188 (Alex): kelvin-mcp hard-wired ~/Kelvin and exited while the app ran. --home names Kelvin's folder, and with
    the app running there it attaches; with nothing to attach to, it says why."""
    pytest.importorskip("mcp")
    from labharness import desktop
    from labharness.agent import attached, server
    from labharness.client import KelvinError
    seen = []
    monkeypatch.setattr(desktop, "_running_copy", lambda path: seen.append(path) or True)
    monkeypatch.setattr(attached, "serve", lambda home, transport, port, say: seen.append((home, transport)))
    server.main(["--home", str(tmp_path / "K")])
    assert seen == [tmp_path / "K" / "app.json", (tmp_path / "K", "stdio")], seen

    def gone(home, transport, port, say):
        raise KelvinError("no client key")
    monkeypatch.setattr(attached, "serve", gone)
    with pytest.raises(SystemExit, match="can't reach it: no client key"):
        server.main(["--home", str(tmp_path / "K")])


# ------------------------------------------------------------------ the queue's cards and saves (Alex)

SWEEP2 = '''"""IV sweep, Alex."""
from kelvin import lab, record

VMAX = 0.5      # top of the sweep, V
NPTS = 3        # points


def main():
    for k in range(NPTS):
        v = VMAX * k / (NPTS - 1)
        lab.set("smu.V", v)
        record(V=v, I=lab.get("smu.I"))
    lab.set("smu.V", 0.0)


main()
'''


def _queued(rt, text):
    assert rt.queue_add(text).startswith("added"), rt.queue_show()
    assert rt.queue_start(by="human").startswith("queue started"), rt.queue_show()
    rt._queue_thread.join(120)
    assert not rt._queue_thread.is_alive(), rt.queue_show()


def test_f241_alex_a_queue_run_a_person_approved_is_what_the_next_card_measures_changes_from(tmp_path, folder):
    """Alex (F241): the card for a script showed 'what changed since run …025908' though the changes were already
    approved on the queue's card at its start: a run of a queue a person approved never counted. It does."""
    rt = runtime(tmp_path, folder)
    rt.save_script("iv_sweep2", SWEEP2)
    _queued(rt, "script: kelvin_scripts/iv_sweep2.py")
    from labharness.scanlibrary import script_id
    ran = rt.library.get(script_id(folder / "kelvin_scripts" / "iv_sweep2.py"))["runs"][0]
    rt.save_script("iv_sweep2", SWEEP2.replace("NPTS = 3 ", "NPTS = 4 "))
    rt.run_script("kelvin_scripts/iv_sweep2.py")
    card = rt.gate.approver.requests[-1]
    said = "\n".join(str(i) for i in card.items)
    assert "what changed since run %s, which a person approved" % ran in said, said


def test_f247_q178_alex_saving_a_script_a_waiting_queue_item_pinned_says_it_will_ask_again(tmp_path, folder):
    """Alex (F247, Q178): save_script during a queue said only 'saved …', though the queue had approved the file by
    its sha256 at its start and its item would ask again. It says so, naming the item: for the script itself, and for
    a module of Kelvin's it imports; never for an item no approval pinned."""
    rt = runtime(tmp_path, folder)
    rt.save_script("helper", "GAIN = 2\n")
    rt.save_script("iv_quick", SWEEP2)
    rt.save_script("uses_helper", "import helper\n" + SWEEP2)
    rt.save_script("other", SWEEP2)
    for name in ("iv_quick", "uses_helper", "other"):
        rt.queue_add("script: kelvin_scripts/%s.py" % name)
    for item in rt.queue.items[:2]:   # as the queue's start approved them, for this queue run
        rt._queue_scripts[item.id] = rt._script_preapproval(item)
    said = rt.save_script("iv_quick", SWEEP2.replace("VMAX = 0.5", "VMAX = 0.4"))
    assert said.endswith(". The queue's #1 iv_quick.py, approved at its start by the sha256 of the file as it was, "
                         "asks a person again when it comes up, showing what changed"), said
    said = rt.save_script("helper", "GAIN = 3\n")
    assert "The queue's #2 uses_helper.py, approved at its start" in said, said
    said = rt.save_script("other", SWEEP2.replace("VMAX = 0.5", "VMAX = 0.3"))
    assert "The queue's" not in said, said   # its item wasn't approved yet: the queue's card shows it as it is


def test_f246_f262_alex_a_card_names_only_the_changed_files_beside_it_that_it_imports(tmp_path, folder):
    """Alex (F246, F262): every queue card said '#2 iv_quick.py: Beside it, changed since its last run … (it may
    import them): iv_child.py (new), iv_sweep2.py (new)', though iv_quick.py imports neither. Only what it imports is
    named; one that puts its imports together as it runs still has every changed file named, as it may import any."""
    rt = runtime(tmp_path, folder)
    write(folder, "helper.py", "GAIN = 1\n")
    write(folder, "iv_quick.py", "import helper\n" + SWEEP2)
    write(folder, "dyn.py", "import importlib\nmod = importlib.import_module('hel' + 'per')\n" + SWEEP2)
    for name in ("iv_quick.py", "dyn.py"):
        assert "done" in rt.run_script(name)
    write(folder, "helper.py", "GAIN = 2\n")
    write(folder, "iv_child.py", "print('a child')\n")
    for name, said in (("iv_quick.py", "(it imports them): helper.py"),
                       ("dyn.py", "(it may import them): helper.py, iv_child.py (new)")):
        rt.run_script(name)
        [line] = [i for i in rt.gate.approver.requests[-1].items if str(i).startswith("Beside it, changed")]
        assert line.endswith(said), (name, line)


@pytest.mark.parametrize("condition, values, held", [
    ("tc.T_sample < 10", (4.0, 12.0), (True, False)),
    ("abs(smu.I) < 1e-9", (-5e-10, -2e-9), (True, False)),
    ("abs(tc.T_sample - 4) < 0.1", (4.05, 3.85), (True, False)),
    ("abs(tc.T_sample + 4) <= 0.1", (-4.05, 4.0), (True, False)),
    ("3.9 < tc.T_sample < 4.1", (4.0, 4.2), (True, False)),
    ("-1 <= smu.V <= 1", (-1.0, 1.5), (True, False)),
    ("abs(tc.T_sample - 4) < 0.1", (float("nan"), None), (False, False)),
])
def test_a_precondition_reads_a_reading_as_until_and_while_do(condition, values, held):
    """The class of F075/Q053 (Tomas): preconditions took only 'tc.T_sample < 10' while until: and while: took
    abs(); 'abs(tc.T_sample - 4) < 0.1' was refused. A precondition takes a reading's size, its distance from a value
    and a range, each checked as written; a reading that isn't a number never holds."""
    from labharness.conditions import parse_precondition
    c = parse_precondition(condition)
    assert c.text == condition and c.key in ("tc.T_sample", "smu.I", "smu.V")
    assert tuple(c.check(lambda i, p, v=v: v)[0] for v in values) == held


def test_f075_tomas_a_plan_with_an_abs_precondition_is_queued_and_a_wrong_one_says_how(tmp_path, folder):
    """Tomas (F075): queue_add said 'preconditions: cannot parse condition 'abs(tc.T_sample - 4) < 0.1''."""
    rt = runtime(tmp_path, folder)
    plan = ("plan: at_4K\npreconditions: [\"abs(tc.T_sample - 4) < 100\", \"0 < tc.T_sample < 400\"]\n"
            "time: {every: 0.1, points: 2}\nmeasure: [tc.T_sample]\n")
    assert rt.queue_add(plan).startswith("added"), rt.queue_show()
    said = rt.queue_add(plan.replace("abs(tc.T_sample - 4) < 100", "abs(tc.T_sample - four) < 1"))
    assert said.startswith("not added") and "'3.9 < tc.T_sample < 4.1'" in said, said


def test_f005_q009_jordan_new_scan_opens_blank_and_asks_about_a_draft_with_changes():
    """Jordan (F005, F012, Q009): New scan after a refused Run reopened 'first IV' with its old refusal under the
    header 'New scan': an unsaved new draft was 'the same' scan as a new one. New scan is never the draft open now: a
    draft with changes is asked about (Save, Discard, Keep editing, its way back), then a blank scan, its message
    cleared."""
    from test_runs_pane import _js
    opened = _js("openEditor")
    assert "const same = !!ED.parts && !!(id || item) && ED.id === (id || null)" in opened, opened
    assert "if (ED.parts && !same && edDirty() && !(await edLeave())) return;" in opened
    assert opened.index('edSay("")') > opened.index("ED.parts = d.parts")   # the old message goes with the old scan
