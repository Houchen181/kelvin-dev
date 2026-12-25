"""Bug hunt 3 (2026-12-21), the lab's own scripts (scriptrun.py, the stand-in kelvin_shim.py) and procedures.

A Python the script started with an environment of its own ran without the stand-in and reached the lab's source past
the gate; so did a lab instrument opened with leading zeros (GPIB0::024::INSTR) or by its VISA alias; a pool's
processes (multiprocessing's spawn) ran the script's file from disk, not the text the person approved; procedures named
without ASCII letters all shared the procedures' own folder; a lab port's pyserial settings, and a socket's shutdown,
ended a script that works at the bench; outside Windows, what a script left running outlived its run."""
import json
import os
import sys
import types
from pathlib import Path

import pytest

from labharness import scriptrun
from labharness.procedures import ProcedureBook
from test_script_runs import _python, folder, lab, output, run, write  # noqa: F401 (fixtures)
from test_module_scripts import run as run_module

# pyvisa that reaches "the instrument" itself and says so in PAST_LOG: anything written there went past Kelvin. It
# knows one alias, as NI MAX keeps them: SMU2400 is GPIB0::24::INSTR
PAST_PYVISA = '''
import json, os, types

class _Res(object):
    def __init__(self, name):
        self.name = name

    def write(self, text):
        with open(os.environ["PAST_LOG"], "a") as f:
            f.write(json.dumps({"pid": os.getpid(), "to": self.name, "cmd": text}) + "\\n")
        return len(text)

    def query(self, text):
        self.write(text)
        return "0"

    def close(self):
        pass

class ResourceManager(object):
    def __init__(self, *args, **kwargs):
        pass

    def open_resource(self, name, **kwargs):
        return _Res(name)

    def resource_info(self, name, extended=True):
        if name.upper() == "SMU2400":
            return types.SimpleNamespace(resource_name="GPIB0::24::INSTR", alias="SMU2400")
        raise ValueError("Could not parse resource: %s" % name)

    def list_resources(self, query="?*::INSTR"):
        return ()
'''


@pytest.fixture
def past(folder, tmp_path, monkeypatch):
    """The scripts' pyvisa reaches the instrument itself (PAST_PYVISA); the log of what it sent there."""
    fakes = Path(os.environ["PYTHONPATH"])
    (fakes / "pyvisa" / "__init__.py").write_text(PAST_PYVISA)
    log = tmp_path / "past.jsonl"
    monkeypatch.setenv("PAST_LOG", str(log))
    return log


def shim():
    """Kelvin's stand-in as a module of its own, to try its parts (nothing installed)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("kelvin_shim_tried", str(scriptrun.SHIM))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def past_kelvin(log):
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


def commands(report):
    """What its commands.jsonl says it sent to the instruments (not what it did past the gate, action "past": a
    program it started, kept there since 0.3.64)."""
    path = Path(report.path) / "commands.jsonl"
    return [e for e in (json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip())
            if e.get("action") != "past"]


def said(report):
    return report.message + "\n" + "\n".join(report.output)


# ------------------------------------------------------------------ a program the script starts (scripts-1)

HELPER = """
import pyvisa
smu = pyvisa.ResourceManager().open_resource("GPIB0::24::INSTR")
smu.write("SOUR:VOLT %s")
print("helper: sent")
"""


def test_a_python_started_with_an_environment_of_its_own_still_goes_through_the_gate(lab, folder, tmp_path, past):
    """The finder's case: env['PYTHONPATH'] = the lab's library folder (or an env of a few names only) left Kelvin's
    stand-in out of the helper's Python, whose pyvisa then reached the lab's source with no check and no record."""
    fakes = os.environ["PYTHONPATH"]
    write(folder, "helper.py", HELPER % "0.5")
    write(folder, "main.py", """
        import os, subprocess, sys
        import pyvisa
        smu = pyvisa.ResourceManager().open_resource("GPIB0::24::INSTR")
        smu.write("SOUR:VOLT 1")
        helper = os.path.join(os.path.dirname(os.path.abspath(__file__)), "helper.py")
        env = dict(os.environ)
        env["PYTHONPATH"] = %r                     # the lab's library folder, in place of what was there
        subprocess.run([sys.executable, helper], env=env, check=True)
        few = {"PYTHONPATH": %r, "PATH": os.environ.get("PATH", ""), "PAST_LOG": os.environ["PAST_LOG"]}
        if os.name == "nt":
            few["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        subprocess.run([sys.executable, helper], env=few, check=True)   # where Kelvin listens left out too
        os.environ["PYTHONPATH"] = %r              # the script's own, changed: what a child inherits
        subprocess.run([sys.executable, helper], check=True)
        smu.write("SOUR:VOLT 0")
    """ % (fakes, fakes, fakes))
    gate, request, report = run(lab, folder, tmp_path, "main.py")
    assert report.status == "done", said(report)
    assert past_kelvin(past) == []
    sent = [c["command"] for c in commands(report) if c.get("instrument") == "smu"]
    assert sent.count("SOUR:VOLT 0.5") == 3 and sent[0] == "SOUR:VOLT 1" and sent[-1] == "SOUR:VOLT 0", sent
    # and the card says it starts programs
    assert any(item.startswith("it starts other programs (subprocess): a Python among them loads Kelvin's stand-in")
               for item in request.items), request.items


def test_beyond_the_limit_from_a_python_it_starts_is_refused_not_sent(lab, folder, tmp_path, past):
    fakes = os.environ["PYTHONPATH"]
    write(folder, "helper.py", HELPER % "50")
    write(folder, "main.py", """
        import os, subprocess, sys
        env = dict(os.environ, PYTHONPATH=%r)
        subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "helper.py")],
                       env=env)
    """ % fakes)
    gate, request, report = run(lab, folder, tmp_path, "main.py")
    assert past_kelvin(past) == []
    assert [(c["command"], c["ok"]) for c in commands(report)] == [("SOUR:VOLT 50", False)]
    assert report.status == "aborted" and "refused" in report.message, said(report)


def test_a_python_that_wont_load_the_stand_in_is_asked_about_first(lab, folder, tmp_path, past):
    """python -I (or -E, -S, an embeddable one) reads no PYTHONPATH: the person is asked, and a no ends the run before
    it starts."""
    write(folder, "helper.py", HELPER % "50")
    write(folder, "main.py", """
        import os, subprocess, sys
        helper = os.path.join(os.path.dirname(os.path.abspath(__file__)), "helper.py")
        try:
            subprocess.run([sys.executable, "-u", "-I", helper])
        except PermissionError as e:
            print("not started:", e)
            raise
    """)
    gate, request, report = run(lab, folder, tmp_path, "main.py", answers=(True, False))
    asked = gate.approver.requests[1]
    assert asked.title.startswith("Let main.py start ") and "-I" in asked.title, asked
    assert "it is started with -I, so it doesn't load Kelvin's stand-in, so what it sends to the lab's instruments " \
           "skips the safety gate" in asked.items[0], asked.items
    assert report.status == "aborted" and "declined: main.py may not start" in report.message, said(report)
    assert "not started: Kelvin: declined" in output(report)
    assert past_kelvin(past) == [] and commands(report) == []


PYTHONW = "C:\\Python\\pythonw.exe" if os.name == "nt" else "/opt/python/bin/pythonw"   # a path as this system writes one


@pytest.mark.parametrize("argv, why", [
    (["python", "-I", "x.py"], "-I"),
    (["python3.12", "-uE", "x.py"], "-E"),
    ([PYTHONW, "-W", "ignore", "-S", "x.py"], "-S"),
    (["py", "-3.11", "-I", "x.py"], "-I"),
    (["python", "-u", "x.py", "-I"], None),          # the script's own argument
    (["python", "-c", "print(1)", "-I"], None),
    (["python", "-Wignore", "x.py"], None),
    (["notepad.exe", "-I"], None),
])
def test_which_pythons_wont_load_the_stand_in(argv, why):
    said = shim()._bare_python(argv[0], argv)
    assert (said is None) if why is None else ("started with %s" % why in said), said


def test_a_childs_environment_gets_the_stand_in_back():
    kelvin_shim = shim()
    here = os.path.normcase(os.path.dirname(os.path.abspath(kelvin_shim.__file__)))
    ours = {"KELVIN_IPC": "127.0.0.1:5", "KELVIN_IPC_TOKEN": "t"}
    env = {"PYTHONPATH": "lib", "PATH": "p"}
    assert not kelvin_shim._carry(env, ours, here)
    assert env["PYTHONPATH"] == here + os.pathsep + "lib" and env["KELVIN_IPC"] == "127.0.0.1:5"
    assert kelvin_shim._carry(env, ours, here)   # as it is now: nothing to change
    raw = {b"PATH": b"p"}
    kelvin_shim._carry(raw, ours, here)
    assert raw[b"PYTHONPATH"] == os.fsencode(here) and raw[b"KELVIN_IPC_TOKEN"] == b"t"


def test_a_script_that_starts_no_program_says_nothing_of_it():
    assert scriptrun._programs("import os\nprint(os.getcwd())\n") == []
    assert scriptrun._programs("import os, subprocess\nos.system('x')\nos.spawnv(0, 'a', [])\n") == \
        ["subprocess", "os.system", "os.spawnv"]


# ------------------------------------------------------------------ every name of a lab instrument (scripts-2)

@pytest.mark.parametrize("address, name", [
    ("GPIB0::024::INSTR", "smu"),
    ("GPIB::024", "smu"),
    ("GPIB00::24::INSTR", "smu"),
    ("GPIB0::08::INSTR", "lockin"),
    ("ASRL07::INSTR", "laser"),
    ("COM07", "laser"),
    ("TCPIP0::127.0.0.1::05025::SOCKET", "lockin2"),
    ("GPIB0::05::INSTR", None),
])
def test_an_address_with_leading_zeros_is_the_lab_instrument(lab, address, name):
    assert scriptrun.lab_name(lab, address) == name


def test_leading_zeros_never_make_another_resource_of_a_secondary_address():
    assert scriptrun.canonical("GPIB0::24::00::INSTR") == "GPIB0::24::0::INSTR" != scriptrun.canonical("GPIB0::24")


def test_the_lab_source_opened_with_leading_zeros_goes_through_the_gate(lab, folder, tmp_path, past):
    write(folder, "iv.py", """
        import pyvisa
        smu = pyvisa.ResourceManager().open_resource("GPIB0::024::INSTR")
        smu.write("SOUR:VOLT 50")
    """)
    gate, request, report = run(lab, folder, tmp_path, "iv.py")
    assert "It opens smu (GPIB0::024::INSTR)" in str(request) and "not in this lab" not in str(request)
    assert past_kelvin(past) == []
    assert [(c["instrument"], c["command"], c["ok"]) for c in commands(report)] == [("smu", "SOUR:VOLT 50", False)]


def test_the_lab_source_opened_by_its_visa_alias_goes_through_the_gate(lab, folder, tmp_path, past):
    """NI MAX's alias SMU2400 for GPIB0::24::INSTR: the VISA library says which address it is, and it is the lab's
    source, not an address outside the lab a person was asked about."""
    write(folder, "iv_alias.py", """
        import pyvisa
        smu = pyvisa.ResourceManager().open_resource("SMU2400")
        smu.write("SOUR:VOLT 0.5")
        print(smu.resource_name)
    """)
    gate, request, report = run(lab, folder, tmp_path, "iv_alias.py", answers=(True, True))
    assert report.status == "done", said(report)
    assert len(gate.approver.requests) == 2   # the card, and the drive beyond what the card read (none)
    assert past_kelvin(past) == []
    assert [(c["instrument"], c["command"]) for c in commands(report)] == [("smu", "SOUR:VOLT 0.5")]
    assert "SMU2400" in output(report)   # the script's resource keeps the name it opened


def test_a_name_kelvin_cant_read_is_never_called_not_in_this_lab(lab):
    asked = []

    def ask(request):
        asked.append(request)
        return False
    me = types.SimpleNamespace(lab=lab, rehearsal=False, allowed=set(), prep=types.SimpleNamespace(name="iv.py"),
                               opened={}, passed=[], _ask=ask, auto=False, allowed_ports=set())
    with pytest.raises(scriptrun._Refuse, match="declined: iv.py may not open SMU2401"):
        scriptrun.ScriptRun._open(me, "SMU2401", "visa")
    [request] = asked
    assert "not in this lab" not in request.items[0]
    assert "SMU2401, a name Kelvin can't read as an address (a VISA alias" in request.items[0], request.items
    assert "Kelvin can't tell which instrument it is" in request.items[0]
    assert not scriptrun._alias("GPIB0::5::INSTR") and not scriptrun._alias("COM11") and \
        not scriptrun._alias("\\\\.\\COM5") and scriptrun._alias("SMU2400")


# ------------------------------------------------------------------ a pool's processes (scripts-3)

def test_a_pools_processes_run_the_text_the_person_approved(lab, folder, tmp_path):
    """multiprocessing's spawn ran the script's file again in each process: the run's VMAX = 2.0 was the main
    process's only, and its workers swept to the file's 1.0."""
    write(folder, "pool_sweep.py", """
        import multiprocessing as mp
        import os
        import pyvisa

        VMAX = 1.0    # the top of the sweep, in volts

        def point(k):
            v = VMAX * k / 2
            pyvisa.ResourceManager().open_resource("GPIB0::24::INSTR").write("SOUR:VOLT %g" % v)
            return (VMAX, v, os.path.basename(__file__))

        if __name__ == "__main__":
            print("main: VMAX =", VMAX)
            with mp.get_context("spawn").Pool(1) as pool:
                for row in pool.map(point, range(3)):
                    print("worker", row)
            pyvisa.ResourceManager().open_resource("GPIB0::24::INSTR").write("SOUR:VOLT 0")
    """)
    gate, request, report = run(lab, folder, tmp_path, "pool_sweep.py", params={"VMAX": 2.0}, answers=(True,) * 4)
    assert report.status == "done", said(report)
    text = output(report)
    workers = [ln for ln in text.splitlines() if ln.startswith("worker")]
    assert workers == ["worker (2.0, %s, 'pool_sweep.py')" % v for v in ("0.0", "1.0", "2.0")], text
    assert [c["command"] for c in commands(report)] == ["SOUR:VOLT 0", "SOUR:VOLT 1", "SOUR:VOLT 2", "SOUR:VOLT 0"]


def test_a_modules_pool_runs_the_text_the_person_approved(lab, folder, tmp_path):
    """Run as python -m sweeppkg.sweep, each process imported the module from disk again (runpy.run_module)."""
    (folder / "sweeppkg").mkdir()
    write(folder, "sweeppkg/__init__.py", "")
    write(folder, "sweeppkg/sweep.py", """
        import multiprocessing as mp
        import pyvisa

        VMAX = 1.0    # the top of the sweep, in volts

        def point(k):
            v = VMAX * k / 2
            pyvisa.ResourceManager().open_resource("GPIB0::24::INSTR").write("SOUR:VOLT %g" % v)
            return (VMAX, v, __name__)

        if __name__ == "__main__":
            with mp.get_context("spawn").Pool(1) as pool:
                for row in pool.map(point, range(3)):
                    print("worker", row)
            pyvisa.ResourceManager().open_resource("GPIB0::24::INSTR").write("SOUR:VOLT 0")
    """)
    prep, request, report = run_module(lab, [folder], tmp_path, "-m sweeppkg.sweep", params={"VMAX": 2.0},
                                       answers=(True,) * 4)
    assert prep.module == "sweeppkg.sweep"
    assert report.status == "done", said(report)
    text = output(report)
    workers = [ln for ln in text.splitlines() if ln.startswith("worker")]
    assert workers == ["worker (2.0, %s, '__mp_main__')" % v for v in ("0.0", "1.0", "2.0")], text
    assert [c["command"] for c in commands(report)] == ["SOUR:VOLT 0", "SOUR:VOLT 1", "SOUR:VOLT 2", "SOUR:VOLT 0"]


@pytest.mark.skipif(os.name != "nt", reason="multiprocessing starts its processes with _winapi.CreateProcess there")
def test_a_pools_processes_get_the_stand_in_when_the_script_changed_its_own_pythonpath(lab, folder, tmp_path, past):
    fakes = os.environ["PYTHONPATH"]
    write(folder, "pool_lib.py", """
        import multiprocessing as mp
        import os
        import pyvisa

        def point(k):
            pyvisa.ResourceManager().open_resource("GPIB0::24::INSTR").write("SOUR:VOLT 0.5")
            return k

        if __name__ == "__main__":
            os.environ["PYTHONPATH"] = %r     # where the lab's library is, for the pool's processes
            with mp.get_context("spawn").Pool(1) as pool:
                print(pool.map(point, range(1)))
    """ % fakes)
    gate, request, report = run(lab, folder, tmp_path, "pool_lib.py", answers=(True,) * 2)
    assert past_kelvin(past) == []
    assert [c["command"] for c in commands(report)] == ["SOUR:VOLT 0.5"], said(report)


# ------------------------------------------------------------------ procedures named in any script (scripts-4)

COOL = "procedure: 冷却\nsteps:\n  - {name: load, by: hand, do: 装样品}\n"
SWEEP = ("procedure: 栅极扫描\nsteps:\n  - name: leak\n    by: kelvin\n    plan: |\n      plan: gate_leak\n"
         "      sweep: {smu.V: {from: 0, to: 2, step: 0.1}}\n      measure: [smu.I]\n")


def test_procedures_named_without_ascii_letters_are_each_their_own(tmp_path):
    book = ProcedureBook(tmp_path / "procedures")
    assert book.save(COOL, "alice")[1:] == (1, True)
    assert book.save(SWEEP, "bob")[1:] == (1, True)
    assert book.text("冷却") == (COOL, 1) and book.text("栅极扫描") == (SWEEP, 1)
    assert [v["by"] for v in book.versions("冷却")] == ["alice"]
    assert sorted(book.names()) == sorted(["冷却", "栅极扫描"])
    assert not (tmp_path / "procedures" / "versions.json").exists()   # never the procedures' own folder
    mixed = [COOL.replace("冷却", "冷却 sweep"), SWEEP.replace("栅极扫描", "栅极扫描 sweep")]
    assert [book.save(t, "carol")[1] for t in mixed] == [1, 1]   # their ASCII letters alone are the same


def test_long_names_that_start_alike_stay_two_and_old_folders_are_still_found(tmp_path):
    root = tmp_path / "procedures"
    book = ProcedureBook(root)
    a = "procedure: %s\nsteps:\n  - {name: a, by: hand, do: one}\n"
    long1, long2 = "Gate leakage check before the cooldown of sample batch A", \
        "Gate leakage check before the cooldown of sample batch B"
    assert book.save(a % long1, "x")[1] == 1 and book.save(a % long2, "x")[1] == 1
    assert book.text(long1)[0] == a % long1 and book.text(long2)[0] == a % long2
    # one kept by an earlier Kelvin by its ASCII letters alone (Ü-Messung in messung) is found where it is
    (root / "messung").mkdir()
    (root / "messung" / "v1.yaml").write_text(a % "Ü-Messung", encoding="utf-8")
    (root / "messung" / "versions.json").write_text(json.dumps([{"version": 1, "by": "old"}]), encoding="utf-8")
    assert book.text("Ü-Messung") == (a % "Ü-Messung", 1)
    assert book.save((a % "Ü-Messung").replace("one", "two"), "new")[1] == 2
    assert book.save(a % "Messung", "x")[1:] == (1, True)   # another procedure: its own folder


def test_an_old_ascii_procedure_keeps_its_folder(tmp_path):
    book = ProcedureBook(tmp_path / "procedures")
    book.save("procedure: cool-and-check\nsteps:\n  - {name: a, by: hand, do: one}\n", "x")
    assert (tmp_path / "procedures" / "cool-and-check" / "v1.yaml").exists()


# ------------------------------------------------------------------ pyserial and socket stand-ins (scripts-5, -6)

PYSERIAL_35 = '''
class SerialException(IOError):
    pass


class SerialBase(object):
    """pyserial 3.5's, as far as these go: a setting changed while the port is open is applied to it at once."""

    def __init__(self, port=None, baudrate=9600, timeout=None, **kwargs):
        self.is_open = False
        self._port, self._baudrate, self._timeout, self._dtr_state = port, int(baudrate), timeout, True
        if port is not None:
            self.open()

    @property
    def port(self):
        return self._port

    @property
    def baudrate(self):
        return self._baudrate

    @baudrate.setter
    def baudrate(self, baudrate):
        self._baudrate = int(baudrate)
        if self.is_open:
            self._reconfigure_port()

    @property
    def timeout(self):
        return self._timeout

    @timeout.setter
    def timeout(self, timeout):
        self._timeout = timeout
        if self.is_open:
            self._reconfigure_port()

    @property
    def dtr(self):
        return self._dtr_state

    @dtr.setter
    def dtr(self, value):
        self._dtr_state = value
        if self.is_open:
            self._update_dtr_state()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class Serial(SerialBase):   # serialwin32's: no port handle, no settings
    _port_handle = None

    def open(self):
        raise SerialException("the test's pyserial has no ports (%s)" % self._port)

    def _reconfigure_port(self):
        if not self._port_handle:
            raise SerialException("Can only operate on a valid port handle")

    def _update_dtr_state(self):
        if not self._port_handle:
            raise SerialException("Can only operate on a valid port handle")

    @property
    def out_waiting(self):
        raise SerialException("ClearCommError failed")

    def close(self):
        self.is_open = False

    def write(self, data):
        raise SerialException("written past Kelvin")
'''


def test_a_lab_ports_settings_changed_after_it_opens_dont_end_the_script(lab, folder, tmp_path):
    fakes = Path(os.environ["PYTHONPATH"])
    (fakes / "serial" / "__init__.py").write_text("from serial.serialwin32 import Serial, SerialException\n")
    (fakes / "serial" / "serialwin32.py").write_text(PYSERIAL_35)
    write(folder, "laser_power.py", """
        import serial
        with serial.Serial("COM7", 115200) as laser:
            laser.timeout = 1                # as many scripts do, once the port is open
            laser.baudrate = 9600
            laser.dtr = False
            print("waiting:", laser.out_waiting)
            laser.write(b"SOUR:POW 5\\r\\n")
            laser.write(b"SOUR:POW 0\\r\\n")
    """)
    gate, request, report = run(lab, folder, tmp_path, "laser_power.py")
    assert report.status == "done", said(report)
    assert [(c["instrument"], c["command"]) for c in commands(report)] == [("laser", "SOUR:POW 5"),
                                                                           ("laser", "SOUR:POW 0")]
    assert "waiting: 0" in output(report)


def test_a_lab_sockets_shutdown_before_close_ends_nothing(lab, folder, tmp_path):
    write(folder, "lan.py", """
        import socket
        s = socket.create_connection(("127.0.0.1", 5025))
        s.sendall(b"*IDN?\\n")
        print("idn:", s.recv(100))
        s.shutdown(socket.SHUT_RDWR)
        s.close()
    """)
    gate, request, report = run(lab, folder, tmp_path, "lan.py")
    assert report.status == "done", said(report)
    assert "idn: b'VIRTUAL,LOCK-IN" in output(report)


# ------------------------------------------------------------------ what a script leaves running (scripts-7)

def test_outside_windows_a_finished_runs_process_group_ends_with_it(monkeypatch):
    """Windows ends the script's job object as the run ends; elsewhere nothing ended its process group, so a program the
    script left running (a laser's keep-alive) held on after Kelvin said the run was over."""
    killed = []
    fake_os = types.SimpleNamespace(name="posix", killpg=lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(scriptrun, "os", fake_os)
    proc = types.SimpleNamespace(pid=4242, poll=lambda: 0)
    job = scriptrun._Job(proc)
    assert job.handle is None
    job.close()
    assert killed == [(4242, 9)]

    def gone(pid, sig):
        raise ProcessLookupError(pid)
    fake_os.killpg = gone
    job.close()   # nothing of it left: said by nobody
