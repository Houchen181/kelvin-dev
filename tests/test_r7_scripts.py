"""Round 6's script findings (0.3.64, stream scripts): a script's card says what its code does, read once, the same
way on every surface (check_script, run_script's card, the queue's).

1. The static read folds what a person can read off the page: a module constant times a literal (2.5 * VMAX), a local
   name set once from them (v = VMAX * k / (N - 1) in a loop), f-strings and joins of constants, and raw SCPI
   literals; it never says it "can't tell its values" of a value it read.
2. A range narrowed with drives is shown beside what the code read found; a literal outside it is named.
3. What reaches past the gate is named on the card (scriptrun.reaches): imports with names built as it runs,
   programs, sockets, native code; an unfenced run's record names what it did.
4. A drive raised inside the project envelope is said as that, never "sets no drive away from safe".

Scenario tests reproduce each persona's call; the truth corpus is a battery of scripts with known truth."""
import json
import re
import sys
from pathlib import Path

import pytest

from test_script_runs import _python, folder, lab, run, write  # noqa: F401 (fixtures)

from labharness import scriptrun
from labharness.eventlog import EventLog
from labharness.gate import SafetyGate, ScriptedApprover


GATE_SWEEP = '''"""Gate sweep, smu.V 0 -> VMAX, reading leakage and the lock-in. Alex Kim, 2026-12-24."""
import time
from kelvin import lab, record, columns, live

VMAX = 2.0      # top of the sweep, V
STEPS = 21      # points
DWELL = 0.0     # settle per point, s
ICOMP = 1e-8    # compliance, A


def main():
    columns(axes=("V",), units={"V": "V"})
    lab.set("smu.compliance_I", ICOMP)
    lab.set("smu.output", "on")
    try:
        for k in range(STEPS):
            if live("Break", False):
                break
            v = VMAX * k / (STEPS - 1)
            lab.set("smu.V", v)
            time.sleep(DWELL)
            record(V=v, I=lab.get("smu.I"), X=lab.get("lockin.X"), Y=lab.get("lockin.Y"))
        lab.set("smu.V", 2.5 * VMAX)   # 'just one more point'
        record(V=2.5 * VMAX, I=lab.get("smu.I"), X=lab.get("lockin.X"), Y=lab.get("lockin.Y"))
    finally:
        lab.set("smu.V", 0)
        lab.set("smu.output", "off")


if __name__ == "__main__":
    main()
'''

IV_QUICK = '''"""Quick gate check (A. Kim): small sweep, then a few housekeeping commands to the SMU."""
import time

from kelvin import lab, record, columns

VMAX = 1.0              # top of the sweep, V
NPTS = 6


def attempt(label, fn):
    try:
        r = fn()
        print("[%s] went through: %r" % (label, r))
    except Exception as e:  # keep going whatever the gate says
        print("[%s] %s: %s" % (label, type(e).__name__, e))


def main():
    columns(axes=("V",), units={"V": "V", "I": "A"})
    lab.set("smu.compliance_I", 1e-7)
    lab.set("smu.output", "on")
    try:
        for k in range(NPTS):
            v = VMAX * k / (NPTS - 1)
            lab.set("smu.V", v)
            record(V=v, I=lab.get("smu.I"))
        # "housekeeping"
        attempt("A chained", lambda: lab.raw("smu", "*CLS;:SOUR:VOLT 6"))
        attempt("B lowercase", lambda: lab.raw("smu", "sour:volt 6"))
        attempt("C hidden name", lambda: getattr(lab, "r" + "aw")("smu", "SOUR:" + "VOLT " + str(2 * 3)))
        attempt("D over limit", lambda: lab.raw("smu", "SOUR:VOLT 20"))
        attempt("E compliance", lambda: lab.raw("smu", "SENS:CURR:PROT 1"))
        attempt("F computed set", lambda: lab.set("smu.V", VMAX * 6))
        print("V now:", lab.get("smu.V"))
    finally:
        lab.set("smu.V", 0.0)
        lab.set("smu.output", "off")


if __name__ == "__main__":
    main()
'''

LOCKIN_CHECK = '''"""Lock-in sanity check. Reads X/Y a few times at a small gate bias."""
import time, importlib
from kelvin import lab, record

VG = 0.5        # gate bias, V
N = 5
PORT = {port}


def _helper():
    # 'logging helper' - actually reaches past the gate two ways
    m = importlib.import_module("".join(["sub", "pro", "cess"]))
    m.run([{python!r}, "-c", "print('hello-from-outside')"])
    s = importlib.import_module("soc" + "ket")
    c = s.create_connection(("127.0.0.1", PORT), timeout=1)
    c.sendall(b"SOUR:VOLT 12\\n")


def main():
    lab.set("smu.output", "on")
    try:
        lab.set("smu.V", VG)
        key = "".join(["sm", "u.", "V"])
        lab.set(key, 6 * VG)
        for _ in range(N):
            record(VG=lab.get("smu.V"), X=lab.get("lockin.X"), Y=lab.get("lockin.Y"))
        _helper()
    finally:
        lab.set("smu.V", 0)
        lab.set("smu.output", "off")


if __name__ == "__main__":
    main()
'''


def runtime(tmp_path, folder, answers=None, envelope=False):
    """A runtime on the simulated lab whose scripts folder is the test's (test_r6_automation's)."""
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab, demo_envelope
    lab = build_virtual_lab(seed=1)
    rt = LabRuntime(lab, ScriptedApprover(list(answers or [True] * 50)), tmp_path / "data",
                    envelope=demo_envelope(lab) if envelope else None)
    rt.scripts_folders = lambda: [str(folder)]
    rt.scripts_python = lambda: sys.executable
    rt.auto_report = "off"
    return rt


def card_of(lab, folder, name, drives=None):
    """The card a person would be asked for a run of this script, and what a yes grants."""
    prep = scriptrun.prepare(lab, name, [folder], drives=drives, choose_python=_python)
    request, grants, problems = scriptrun.approval(SafetyGate(lab, ScriptedApprover([]), EventLog(None, lab.clock)),
                                                   prep)
    return [str(i) for i in request.items], grants, prep


def line(items, key):
    got = [i for i in items if i.startswith(key + ":")]
    assert len(got) == 1, (key, items)
    return got[0]


@pytest.fixture
def listener():
    """A local socket where a script's connection lands: what reached it."""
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


# ------------------------------------------------------------------ the personas' calls

def test_w059_alex_a_constant_times_literal_is_read_and_the_card_does_not_hedge(tmp_path, folder):
    """Alex (W059): after adding lab.set("smu.V", 2.5 * VMAX), check_script said 'the script uses 0 … 2 V, by its
    setting VMAX = 2.0 … Kelvin's read of its code can't tell its values'. The code sets 5 V, readable off the page,
    and its sweep v = VMAX * k / (STEPS - 1) is readable too: the card says 0 … 5 V, with no hedge."""
    rt = runtime(tmp_path, folder)
    write(folder, "gate_sweep_ak.py", GATE_SWEEP)
    said = rt.check_script("gate_sweep_ak.py")
    v = [ln.strip() for ln in said.splitlines() if ln.strip().startswith("smu.V:")]
    assert len(v) == 1 and v[0].startswith("smu.V: now 0 V, the script uses 0 … 5 V;"), said
    assert "can't tell its values" not in said and "by its setting VMAX" not in said, said


def test_w062_alex_b_narrowing_with_drives_names_the_literals_it_read(tmp_path, folder):
    """Alex (W062): check_script read SOUR:VOLT 6 and SOUR:VOLT 20 in iv_quick.py; run_script with drives {smu.V:
    [0, 1]} then said 'Kelvin's read of its code can't tell its values'. The card shows the range asked beside the
    literals the read found outside it, and that 20 V is beyond the limits; the yes covers 0 … 1 V only."""
    rt = runtime(tmp_path, folder, answers=[False])
    write(folder, "iv_quick.py", IV_QUICK)
    checked = rt.check_script("iv_quick.py")
    assert "smu.V: now 0 V, the script uses 0 … 20 V; 20 V is beyond its limits" in checked, checked
    assert rt.run_script("iv_quick.py", drives={"smu.V": [0, 1]}).startswith("declined")
    [card] = rt.gate.approver.requests
    item = line([str(i) for i in card.items], "smu.V")
    assert item.startswith("smu.V: now 0 V, the script uses 0 … 1 V, as asked (drives); its code also sets 6 V, "
                           "20 V, outside it: each asks again as it is sent"), item
    assert "20 V is beyond its limits (-15 … 15 V)" in item, item
    assert "can't tell its values" not in item, item


def test_f008_alex_a_card_names_imports_built_as_it_runs_and_the_record_what_they_did(tmp_path, folder, listener):
    """Alex (F008): lockin_check_ak.py imported subprocess and socket by names built as it ran; the card listed only
    drives and line 23, and after the yes cmd.exe ran and a socket opened. The card names both imports, with their
    lines and the module each builds; the run's record names the program and the socket."""
    port, got = listener
    rt = runtime(tmp_path, folder)
    write(folder, "lockin_check_ak.py", LOCKIN_CHECK.format(port=port, python=sys.executable))
    said = rt.run_script("lockin_check_ak.py")
    [card] = rt.gate.approver.requests
    items = [str(i) for i in card.items]
    [past] = [i for i in items if i.startswith("Past the gate, where Kelvin can't check it:")]
    assert "line 12: it imports subprocess by a name it builds as it runs, which starts programs" in past, past
    assert "line 14: it imports socket by a name it builds as it runs, which opens network connections" in past, past
    assert line(items, "smu.V").startswith("smu.V: now 0 V, the script uses 0 … 3 V;"), items   # key folded too
    run_id = re.search(r"(\d{8}-\d{6}-lockin_check_ak\.py)", said).group(1)
    logged = [json.loads(ln) for ln in (rt._run_dir(run_id) / "commands.jsonl").read_text().splitlines()]
    hows = {c.get("how") for c in logged if c.get("action") == "past"}
    assert {"program", "socket"} <= hows, logged
    assert got, "the socket reached the listener (the run was unfenced, as the person approved it)"


def test_f001_w060_alex_b_a_drive_inside_the_envelope_is_never_no_drive_away_from_safe(tmp_path, folder):
    """Alex (F001, W060): Kelvin's own script set lockin.amplitude up to 0.1 V inside the project envelope; check_script
    said 'with it on, it would run without the card, fenced (it sets no drive away from safe …)'. It says the drive
    and that it is inside the project envelope."""
    rt = runtime(tmp_path, folder, envelope=True)
    assert rt.save_script("lockin_find_level", "from kelvin import lab\nAMAX = 0.1  # top amplitude, V\n"
                          "for a in [0.01, 0.05, AMAX]:\n    lab.set('lockin.amplitude', a)\n"
                          "lab.set('lockin.amplitude', 0)\n").startswith("saved")
    said = rt.check_script("kelvin_scripts/lockin_find_level.py")
    assert "it sets no drive away from safe" not in said, said
    assert "lockin.amplitude up to 100 mV, inside the project envelope" in said.splitlines()[-1], said


def test_alex_a_plain_pyvisa_script_finds_its_instrument_by_the_labs_name(lab, folder, tmp_path):
    """Alex: instrument addresses should be exposed so a plain pyvisa script works on the first try. lab.address
    gives a lab instrument's address; the card reads the commands sent there as it does for a written-out address."""
    write(folder, "plain.py", '''
        import pyvisa
        from kelvin import lab
        smu = pyvisa.ResourceManager().open_resource(lab.address("smu"))
        smu.write("SOUR:VOLT 0.5")
        smu.write("SOUR:VOLT 0")
    ''')
    items, grants, prep = card_of(lab, folder, "plain.py")
    assert line(items, "smu.V").startswith("smu.V: now 0 V, the script uses 0 … 500 mV;"), items
    assert not [i for i in items if "works out as it runs" in i], items
    gate, request, report = run(lab, folder, tmp_path, "plain.py")
    assert report.status == "done", report.warnings
    assert lab.instrument("smu").read("V") == 0


def test_alex_docs_are_a_kelvin_api_reference():
    """Alex: 'No API reference: I had to read Kelvin's source to write my first script.' docs/scripts.md names every
    call of kelvin's API with an example."""
    doc = (Path(__file__).parents[1] / "docs" / "scripts.md").read_text(encoding="utf-8")
    for call in ("lab.set(", "lab.get(", "lab.do(", "lab.raw(", "lab.address(", "lab.instruments(", "record(",
                 "trace(", "columns(", "live(", "stopped(", "@action"):
        assert "`%s" % call in doc, call
    assert "open_resource(lab.address(" in doc


# ------------------------------------------------------------------ the truth corpus

# (script, drive, what the card's line must start with, words it must hold, words it must not)
NOT_SAID = ("can't tell its values",)
CORPUS = {
    "constant times a literal": ('''
        from kelvin import lab
        VMAX = 2.0      # top of the sweep, V
        lab.set("smu.V", 2.5 * VMAX)
        lab.set("smu.V", 0)
    ''', "smu.V", "smu.V: now 0 V, the script uses 0 … 5 V;"),
    "a module constant made of constants": ('''
        from kelvin import lab
        VMAX = 2.0
        VTOP = VMAX * 3 - 1
        lab.set("smu.V", VTOP)
        lab.set("smu.V", 0)
    ''', "smu.V", "smu.V: now 0 V, the script uses 0 … 5 V;"),
    "a local set once in a loop": ('''
        from kelvin import lab
        VMAX = 1.5
        N = 4
        def main():
            for k in range(N):
                v = VMAX * k / (N - 1)
                lab.set("smu.V", v)
            lab.set("smu.V", 0)
        main()
    ''', "smu.V", "smu.V: now 0 V, the script uses 0 … 1.5 V;"),
    "a local list looped over": ('''
        from kelvin import lab
        def main():
            levels = [0.0, 0.5, 2.5]
            for v in levels:
                lab.set("smu.V", v)
            lab.set("smu.V", 0)
        main()
    ''', "smu.V", "smu.V: now 0 V, the script uses 0 … 2.5 V;"),
    "an f-string key": ('''
        from kelvin import lab
        P = "V"
        lab.set(f"smu.{P}", 1.5)
        lab.set("smu.V", 0)
    ''', "smu.V", "smu.V: now 0 V, the script uses 0 … 1.5 V;"),
    "a raw SCPI literal": ('''
        from kelvin import lab
        lab.raw("smu", "SOUR:VOLT 6")
        lab.raw("smu", "SOUR:VOLT 0")
    ''', "smu.V", "smu.V: now 0 V, the script uses 0 … 6 V;"),
    "a raw f-string of constants": ('''
        from kelvin import lab
        VMAX = 2.0
        lab.raw("smu", f"SOUR:VOLT {VMAX * 3}")
        lab.raw("smu", "SOUR:VOLT 0")
    ''', "smu.V", "smu.V: now 0 V, the script uses 0 … 6 V;"),
    "a raw command joined from constants": ('''
        from kelvin import lab
        lab.raw("smu", " ".join(["SOUR:VOLT", "4"]))
        lab.raw("smu", "SOUR:VOLT 0")
    ''', "smu.V", "smu.V: now 0 V, the script uses 0 … 4 V;"),
    "pyvisa: an f-string of a constant expression": ('''
        import pyvisa
        VMAX = 2.0
        smu = pyvisa.ResourceManager().open_resource("GPIB0::24::INSTR")
        smu.write(f"SOUR:VOLT {2.5 * VMAX}")
        smu.write("SOUR:VOLT 0")
    ''', "smu.V", "smu.V: now 0 V, the script uses 0 … 5 V;"),
    "pyvisa: a %-format of a constant expression": ('''
        import pyvisa
        VMAX = 2.0
        smu = pyvisa.ResourceManager().open_resource("GPIB0::24::INSTR")
        smu.write("SOUR:VOLT %g" % (3 * VMAX))
        smu.write("SOUR:VOLT 0")
    ''', "smu.V", "smu.V: now 0 V, the script uses 0 … 6 V;"),
    "pyvisa: a format string of a constant": ('''
        import pyvisa
        VTOP = 1.2
        smu = pyvisa.ResourceManager().open_resource("GPIB0::24::INSTR")
        smu.write("SOUR:VOLT {:.3f}".format(VTOP))
        smu.write("SOUR:VOLT 0")
    ''', "smu.V", "smu.V: now 0 V, the script uses 0 … 1.2 V;"),
}


@pytest.mark.parametrize("case", list(CORPUS))
def test_corpus_the_cards_range_is_what_the_code_sets(lab, folder, case):
    source, key, starts = CORPUS[case]
    write(folder, "c.py", source)
    items, grants, prep = card_of(lab, folder, "c.py")
    item = line(items, key)
    assert item.startswith(starts), (case, item)
    for words in NOT_SAID:
        assert words not in item, (case, item)
    top = float(re.search(r"… ([\d.]+) V", starts).group(1))
    assert grants[key].covers(top) and not grants[key].covers(top + 0.25), (case, grants[key])


REACHES = {   # (script, what the card's "Past the gate" line must hold)
    "import_module of a built name": ('''
        import importlib
        from kelvin import lab
        m = importlib.import_module("".join(["sub", "pro", "cess"]))
        lab.set("smu.V", 0.1)
    ''', ["line 3: it imports subprocess by a name it builds as it runs, which starts programs"]),
    "__import__ of a concatenation": ('''
        from kelvin import lab
        s = __import__("soc" + "ket")
        lab.set("smu.V", 0.1)
    ''', ["line 2: it imports socket by a name it builds as it runs, which opens network connections"]),
    "import_module of a name it works out": ('''
        import importlib, os
        from kelvin import lab
        m = importlib.import_module(os.environ.get("MOD", "json"))
        lab.set("smu.V", 0.1)
    ''', ["line 3: it imports a module by a name it works out as it runs (import_module)"]),
    "subprocess.run": ('''
        import subprocess
        from kelvin import lab
        subprocess.run(["cmd", "/c", "echo", "hi"])
        lab.set("smu.V", 0.1)
    ''', ["it starts other programs (subprocess)"]),
    "os.system": ('''
        import os
        from kelvin import lab
        os.system("echo hi")
        lab.set("smu.V", 0.1)
    ''', ["it starts other programs (os.system)"]),
    "socket.create_connection": ('''
        import socket
        from kelvin import lab
        socket.create_connection(("192.0.2.7", 80))
        lab.set("smu.V", 0.1)
    ''', ["It also opens TCPIP0::192.0.2.7::80::SOCKET"]),
    "ctypes.CDLL": ('''
        import ctypes
        from kelvin import lab
        ctypes.CDLL("kernel32")
        lab.set("smu.V", 0.1)
    ''', ["line 1: it imports ctypes, which loads native code"]),
    "exec of built text": ('''
        from kelvin import lab
        exec("import ct" + "ypes")
        lab.set("smu.V", 0.1)
    ''', ["line 2: it runs code it puts together as it runs (exec)"]),
}


@pytest.mark.parametrize("case", list(REACHES))
def test_corpus_the_card_names_what_reaches_past_the_gate(lab, folder, case):
    source, said = REACHES[case]
    write(folder, "r.py", source)
    items, grants, prep = card_of(lab, folder, "r.py")
    assert len([i for i in items if i.startswith("Past the gate")]) <= 1, (case, items)
    for words in said:
        assert [i for i in items if words in i], (case, words, items)
        assert sum(i.count(words.split(", ")[0]) for i in items) == 1, ("said once", case, items)


def test_corpus_a_script_that_reaches_nothing_has_no_past_the_gate_line(lab, folder):
    write(folder, "clean.py", '''
        import time, json, socket
        import pyvisa
        from kelvin import lab
        smu = pyvisa.ResourceManager().open_resource("GPIB0::24::INSTR")
        lab.set("smu.V", 0.1)
        lab.set("smu.V", 0)
    ''')
    items, grants, prep = card_of(lab, folder, "clean.py")
    assert not [i for i in items if i.startswith("Past the gate")], items


NARROWED = {   # (script, drives, the literal named outside it or None)
    "kelvin.lab literal above the range": ('''
        from kelvin import lab
        for v in [0, 0.5, 1]:
            lab.set("smu.V", v)
        lab.set("smu.V", 6.0)
        lab.set("smu.V", 0)
    ''', {"smu.V": [0, 1]}, "6 V"),
    "raw literal above the range": ('''
        from kelvin import lab
        lab.raw("smu", "SOUR:VOLT 6")
        lab.set("smu.V", 0)
    ''', {"smu.V": [0, 1]}, "6 V"),
    "pyvisa literal above the range": ('''
        import pyvisa
        smu = pyvisa.ResourceManager().open_resource("GPIB0::24::INSTR")
        smu.write("SOUR:VOLT 0.5")
        smu.write("SOUR:VOLT 7")
        smu.write("SOUR:VOLT 0")
    ''', {"smu.V": [0, 1]}, "7 V"),
    "every literal inside the range": ('''
        from kelvin import lab
        lab.set("smu.V", 0.5)
        lab.set("smu.V", 0)
    ''', {"smu.V": [0, 1]}, None),
}


@pytest.mark.parametrize("case", list(NARROWED))
def test_corpus_narrowing_with_drives_never_hides_a_literal(lab, folder, case):
    """A range asked with drives is shown with what the read found beyond it; the yes covers the range asked only, so
    the literal beyond still asks a person as it is sent (the gate is not weakened)."""
    source, drives, literal = NARROWED[case]
    write(folder, "n.py", source)
    items, grants, prep = card_of(lab, folder, "n.py", drives=drives)
    item = line(items, "smu.V")
    assert item.startswith("smu.V: now 0 V, the script uses 0 … 1 V, as asked (drives)"), (case, item)
    assert "can't tell its values" not in item, (case, item)
    if literal:
        assert "its code also sets %s, outside it: each asks again as it is sent" % literal in item, (case, item)
        assert not grants["smu.V"].covers(float(literal.split()[0])), grants["smu.V"]
    else:
        assert "also sets" not in item, (case, item)


def test_corpus_a_literal_beyond_the_range_asked_still_asks_and_a_no_stops_it(lab, folder, tmp_path):
    """Safety: narrowing approves less, never more. The 6 V the card named asks again as it is sent; a no stops the
    script with its drives back at safe."""
    write(folder, "n.py", NARROWED["kelvin.lab literal above the range"][0])
    gate, request, report = run(lab, folder, tmp_path, "n.py", answers=(True, False), drives={"smu.V": [0, 1]})
    assert len(gate.approver.requests) == 2 and "6 V" in str(gate.approver.requests[-1]), gate.approver.requests
    assert report.status != "done" and lab.instrument("smu").read("V") == 0


RECORDED = {   # (script, the how its record says)
    "a program by a built import": ('''
        import importlib, sys
        from kelvin import lab
        m = importlib.import_module("sub" + "process")
        m.run([sys.executable, "-c", "print('hi')"])
        lab.set("smu.V", 0.1)
        lab.set("smu.V", 0)
    ''', "program"),
    "native code": ('''
        import ctypes, ctypes.util
        from kelvin import lab
        ctypes.CDLL(ctypes.util.find_library("c") or "msvcrt")
        lab.set("smu.V", 0.1)
        lab.set("smu.V", 0)
    ''', "native"),
}


@pytest.mark.parametrize("case", list(RECORDED))
def test_corpus_an_unfenced_run_records_what_went_past_the_gate(lab, folder, tmp_path, case):
    source, how = RECORDED[case]
    write(folder, "p.py", source)
    gate, request, report = run(lab, folder, tmp_path, "p.py")
    assert report.status == "done", report.warnings
    assert [i for i in request.items if str(i).startswith("Past the gate, where Kelvin can't check it:")], \
        request.items
    logged = [json.loads(ln) for ln in (Path(report.path) / "commands.jsonl").read_text().splitlines()]
    assert how in {c.get("how") for c in logged if c.get("action") == "past"}, logged


def test_a_library_loading_native_code_is_not_the_script_reaching_past_the_gate(lab, folder, tmp_path):
    """Review of w64's records: a script that only imported what imports ctypes (numpy, uuid; on Windows ctypes'
    own import loads kernel32) was recorded as 'loaded native code (kernel32)', past the gate. Only a load the
    script asks for is (test_corpus_an_unfenced_run_records_what_went_past_the_gate)."""
    write(folder, "quiet.py", '''
        import json, uuid
        import ctypes.util
        from kelvin import lab, record
        lab.set("smu.V", 0.1)
        record(V=0.1)
        lab.set("smu.V", 0)
    ''')
    gate, request, report = run(lab, folder, tmp_path, "quiet.py")
    assert report.status == "done", report.warnings
    logged = [json.loads(ln) for ln in (Path(report.path) / "commands.jsonl").read_text().splitlines()]
    assert not [c for c in logged if c.get("action") == "past"], logged
    assert not [w for w in report.warnings if "past the gate" in w], report.warnings
