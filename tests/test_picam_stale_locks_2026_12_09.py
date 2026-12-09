"""Report from a lab's PC (2026-12-09, Kelvin 0.3.56; a PyLoN-IR on GigE through PICam 5.16): add_instrument
picam://X045418024 failed with "PICam couldn't start: ... (PicamError_UnexpectedError, code 4)" and the advice to quit
other Kelvin or LightField instances, but none ran. LightField's add-in host (AddInProcess.exe), left behind when its
LightField closed and then ended, couldn't finish ending: a thread of it was stuck in a driver, so Windows kept it, and
every handle it held, PICam's named mutexes, shared memory and events among them, until a restart. With those alive,
PICam failed to start in every program. Closing just those handles in it (DuplicateHandle with DUPLICATE_CLOSE_SOURCE,
no administrator needed) let PICam start again without a restart; its File handles were never touched, since naming
or closing one can block in the same stuck driver.

Kelvin now names the program that has PICam loaded, tells one that was ended but can't go from one that runs (an
add-in host left behind is ended in Task Manager, a running LightField closed), and for the first closes PICam's
locks, only after a person's yes."""
import os
import subprocess
import sys
import time
import uuid

import pytest

from labharness import builtin_registry, portholders, princeton
from labharness.adapters import AdapterError

from test_more_instruments import FakePicamDLL

WIN = sys.platform == "win32"
PYTHON = getattr(sys, "_base_executable", "") or sys.executable   # a venv's python.exe starts another
PICAM_HOLDERS = princeton.picam_holders   # the fixture keeps it from looking at this computer's programs
HOST = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\AddInProcess.exe"
NAMES = ["PrincetonInstruments::Picam::LibraryInitializer::CrossLock",
         "PrincetonInstruments::Picam::LibraryInitializer::CrossMemory",
         "PrincetonInstruments::Picam::CameraManager::CrossLock",
         "PrincetonInstruments::Picam::CameraManager::CrossMemory",
         "PrincetonInstruments::Picam::CameraManager::CrossMemory::Firmware",
         "PrincetonInstruments::Picam::CameraManager::CrossMemory::Accessory",
         "PrincetonInstruments::Picam::CameraManager::CrossRefresh",
         "PrincetonInstruments::Picam::CameraManager::CrossRefreshDone",
         "PrincetonInstruments::Picam::CameraManager::CrossUpdateDone"] + [
    "PrincetonInstruments::Pidi::%s::CrossLock" % d
    for d in ("FtdiUsb", "CP08_eBUS", "DALSA_CXP", "SerialPortDevice", "PvcamBase")]
LOCKS = [{"handle": 0x400 + 4 * i, "kind": "Section" if "Memory" in n else "Event" if "Done" in n or "Refresh" in n
          else "Mutant", "name": n} for i, n in enumerate(NAMES)]


def holding(state="ending", addin=True, host="gone", locks=LOCKS, pid=15660, name="AddInProcess.exe"):
    return {"pid": pid, "name": name, "path": HOST if addin else r"C:\Tools\%s" % name, "state": state,
            "addin": addin, "host": host, "locks": list(locks)}


class Unstartable(FakePicamDLL):
    """PICam on the lab PC: its start fails with error 4, and it can't name errors before it has started."""

    def __getattr__(self, name):
        if name == "Picam_InitializeLibrary":
            return lambda: self.calls.append(name) or 4
        if name == "Picam_GetEnumerationString":
            return lambda kind, value, out: 1
        return super().__getattr__(name)


class Held(FakePicamDLL):
    """PICam that lists the camera as open in another program."""

    def __init__(self):
        super().__init__()
        self.held = (self.P.CameraID * 1)(self.P.CameraID(1, 3, b"SUI 1024 x 1 InGaAs", b"X045418024"))

    def __getattr__(self, name):
        from test_more_instruments import _out
        if name == "Picam_GetAvailableCameraIDs":
            return lambda ids, n: 0
        if name == "Picam_GetUnavailableCameraIDs":
            def call(ids, n):
                _out(ids).contents, _out(n).value = self.held[0], 1
                return 0
            return call
        return super().__getattr__(name)


@pytest.fixture(autouse=True)
def nobody_else(monkeypatch):
    """Not this computer's own programs: each test says who has PICam."""
    monkeypatch.setattr(princeton, "holder", lambda: ("", []))
    monkeypatch.setattr(princeton, "picam_holders", lambda: [])
    monkeypatch.setattr(princeton, "_users", [0])


def connect(dll=None):
    with pytest.raises(AdapterError) as failed:
        princeton.PicamCamera("camera", builtin_registry().get("princeton/picam"), "picam://X045418024",
                              module=dll or Unstartable())
    return str(failed.value)


def test_a_program_that_was_ended_but_keeps_picams_locks_is_named_with_how_to_free_them(monkeypatch):
    monkeypatch.setattr(princeton, "picam_holders", lambda: [holding()])
    said = connect()
    assert said == (
        "camera: PICam couldn't start: an unexpected error inside PICam (PicamError_UnexpectedError, code 4). PICam is "
        "held by AddInProcess.exe (process 15660, LightField's add-in host). It was ended but can't finish ending: a "
        "call it made into a driver never returns, so Windows keeps it, and the 14 PICam locks it holds, until it "
        "restarts. Kelvin can close PICam's locks in it with your yes (in a chat: free_picam_locks, process 15660), "
        "then try again")
    assert "Task Manager" not in said   # it was ended already: ending it again does nothing
    assert "Restarting Windows" not in said and "restarting" not in said   # software fixes first: no reboot advice
    monkeypatch.setattr(princeton, "picam_holders", lambda: [holding(locks=[])])   # none Kelvin can see
    assert connect().endswith("PICam's locks, until it restarts. Restarting Windows clears them: Kelvin can't see "
                              "them to close them")


def test_an_add_in_host_left_behind_by_its_lightfield_is_ended_in_task_manager(monkeypatch):
    monkeypatch.setattr(princeton, "picam_holders", lambda: [holding(state="running")])
    said = connect()
    assert said.endswith(
        "(PicamError_UnexpectedError, code 4). PICam is held by AddInProcess.exe (process 15660), the add-in host "
        "LightField runs its cameras in, left running after its LightField closed: end it in Task Manager (Details, "
        "process 15660), then try again")
    assert "free_picam_locks" not in said   # a program that runs is closed by the person, never freed by Kelvin


def test_a_running_lightfield_is_still_closed_by_the_person(monkeypatch):
    monkeypatch.setattr(princeton, "picam_holders", lambda: [holding(state="running", host="running")])
    assert connect().endswith("Another program may be holding PICam: LightField is running; close it, then try again")
    # a host left behind by an earlier LightField comes first, the running one after it
    monkeypatch.setattr(princeton, "picam_holders", lambda: [holding(), holding(state="running", host="running",
                                                                                pid=2222)])
    assert connect().endswith("process 15660), then try again; LightField is running too: close it")
    # LightField itself with PICam loaded: said once, as LightField
    monkeypatch.setattr(princeton, "picam_holders", lambda: [holding(state="running", addin=False, host="",
                                                                      name="LightField.exe", pid=3333)])
    assert connect().endswith("Another program may be holding PICam: LightField is running; close it, then try again")


def test_another_program_with_picam_loaded_is_named(monkeypatch):
    monkeypatch.setattr(princeton, "picam_holders", lambda: [holding(state="running", addin=False, host="",
                                                                      name="SpecTool.exe", pid=77)])
    assert connect().endswith("PICam is loaded in SpecTool.exe (process 77): close it, then try again")


def test_a_camera_held_by_a_program_that_was_ended_says_so_too(monkeypatch):
    monkeypatch.setattr(princeton, "picam_holders", lambda: [holding()])
    assert connect(Held()) == (
        "camera: Princeton Instruments camera X045418024 (SUI 1024 x 1 InGaAs) is open in another program "
        "(AddInProcess.exe, process 15660, LightField's add-in host). It was ended but can't finish ending: a call it "
        "made into a driver never returns, so Windows keeps it, and the 14 PICam locks it holds, until it restarts. "
        "Kelvin can close PICam's locks in it with your yes (in a chat: free_picam_locks, process 15660), then connect "
        "the camera again")
    monkeypatch.setattr(princeton, "picam_holders", lambda: [holding(state="running")])
    assert connect(Held()).endswith(
        "is open in another program (AddInProcess.exe, process 15660, the add-in host LightField runs its cameras in, "
        "left running after its LightField closed): end it in Task Manager (Details, process 15660), then connect the "
        "camera again")


def test_another_kelvin_is_still_named_first(monkeypatch):
    monkeypatch.setattr(princeton, "holder", lambda: ("kelvin", [4242]))
    monkeypatch.setattr(princeton, "picam_holders", lambda: pytest.fail("another Kelvin is the answer"))
    assert "another Kelvin is running (process 4242)" in connect()


def stand_in(monkeypatch, states, locks=LOCKS, kelvins=()):
    """portholders as it sees the lab's PC: each process's state, the locks it holds, Kelvin's own processes."""
    monkeypatch.setattr(princeton, "_windows", lambda: True)
    monkeypatch.setattr(portholders, "process_state", lambda pid: states.get(pid, "gone"))
    monkeypatch.setattr(portholders, "descendants", lambda pid: {pid, *kelvins})
    monkeypatch.setattr(portholders, "_who", lambda pid: {"pid": pid, "name": "AddInProcess.exe", "path": HOST})
    monkeypatch.setattr(portholders, "named_objects", lambda pid, prefixes, timeout=4.0: list(locks)
                        if prefixes == princeton.PICAM_LOCKS else pytest.fail(prefixes))
    monkeypatch.setattr(portholders, "parent_of", lambda pid: (33540, "gone"))
    monkeypatch.setattr(portholders, "born", lambda pid: 1000 + pid)   # when each started
    closed = []

    def close(pid, objects, born=0, states=("ending",)):
        closed.append(pid)
        assert born == 1000 + pid and tuple(states) == ("ending",)   # that very process, still ended
        return list(objects)
    monkeypatch.setattr(portholders, "close_named", close)
    return closed


def test_kelvin_frees_picams_locks_only_in_a_program_that_was_ended_and_cant_go(monkeypatch):
    closed = stand_in(monkeypatch, {15660: "ending", 15661: "running", 15662: "running", 15663: "", 15664: "ending"},
                      kelvins=(15662, 15664))
    found = princeton.stuck_holder(15660)
    assert found["name"] == "AddInProcess.exe" and found["addin"] and found["host"] == "gone"
    assert [o["name"] for o in found["locks"]] == NAMES and found["born"] == 16660 and not found["ours"]
    assert princeton.free_locks(15660) == LOCKS and closed == [15660]
    for pid, why in ((15661, "AddInProcess.exe (process 15661) is still running: close it, or end it in Task Manager "
                             "(Details, process 15661), then connect the camera again. Kelvin closes PICam's locks "
                             "only in a program that was ended and can't finish ending"),
                     (15662, "process 15662 is Kelvin's own, and still running: switching the camera off and on in "
                             "the Lab panel ends it and starts PICam afresh"),
                     (15663, "Kelvin can't tell whether process 15663 still runs"),
                     (os.getpid(), "process %d is this Kelvin" % os.getpid()),
                     (999, "process 999 has gone, and its locks with it: connect the camera again")):
        with pytest.raises(ValueError) as refused:
            princeton.free_locks(pid)
        assert str(refused.value).startswith(why)
    assert closed == [15660]   # never in another
    # Kelvin's own PICam helper, ended by Kelvin (a start that hung) but unable to go, keeps PICam's locks as well
    assert princeton.stuck_holder(15664)["ours"] and princeton.free_locks(15664) == LOCKS and closed[-1] == 15664
    stand_in(monkeypatch, {15660: "ending"}, locks=[])
    with pytest.raises(ValueError) as none:
        princeton.free_locks(15660)
    assert "holds none of PICam's locks that Kelvin can see" in str(none.value)
    monkeypatch.setattr(princeton, "_windows", lambda: False)
    with pytest.raises(ValueError):
        princeton.free_locks(15660)


def test_free_picam_locks_asks_a_person_first_and_logs_what_it_closed(tmp_path, monkeypatch):
    from labharness.agent.runtime import LabRuntime
    from labharness.gate import ScriptedApprover
    from labharness.homelab import empty_lab, lab_registry
    closed = stand_in(monkeypatch, {15660: "ending", 15661: "running"})
    rt = LabRuntime(empty_lab(lab_registry(tmp_path)), ScriptedApprover([False, True]), tmp_path / "data")
    rt.home = tmp_path
    assert rt.free_picam_locks(15661).startswith("not done: AddInProcess.exe (process 15661) is still running")
    assert rt.gate.approver.requests == []   # refused without asking anyone
    assert rt.free_picam_locks("which?").startswith("not done: process is the number")
    said = rt.free_picam_locks(15660)
    assert said.startswith("declined: PICam's locks stay in process 15660") and closed == []
    [card] = rt.gate.approver.requests
    text = str(card)
    assert "Close PICam's locks in AddInProcess.exe (process 15660)?" in text
    assert HOST in text and "LightField's add-in host" in text and "was ended but can't finish ending" in text
    assert "its 14 handles on PICam's named locks" in text and "and 6 more" in text
    assert "its files and ports (a spectrograph's COM port, say) stay as they are" in text
    said = rt.free_picam_locks(" 15660 ")
    assert said.startswith("closed 14 of PICam's locks in AddInProcess.exe (process 15660). PICam makes them afresh "
                           "at its next start: connect the camera again") and closed == [15660]
    [event] = [e for e in rt.gate.log.events() if e.get("type") == "picam_locks_closed"]
    assert event["by"] == "human (approved Kelvin's request)" and event["process"] == 15660
    assert event["closed"] == NAMES and event["path"] == HOST


def test_what_changed_while_the_person_was_asked_is_said(tmp_path, monkeypatch):
    """The card can wait minutes: the process may go meanwhile, or its number pass to another (close_named then
    closes nothing: it checks the process it holds open is the one shown, still ended)."""
    from labharness.agent.runtime import LabRuntime
    from labharness.gate import ScriptedApprover
    from labharness.homelab import empty_lab, lab_registry
    states = {15660: "ending"}
    stand_in(monkeypatch, states)
    rt = LabRuntime(empty_lab(lab_registry(tmp_path)), ScriptedApprover([True, True]), tmp_path / "data")
    rt.home = tmp_path

    def meanwhile(change):
        def close(pid, objects, born=0, states=("ending",)):
            change()
            return []
        monkeypatch.setattr(portholders, "close_named", close)
    meanwhile(lambda: states.update({15660: "gone"}))
    assert rt.free_picam_locks(15660) == "not done: process 15660 has gone, and its locks with it: connect the " \
                                         "camera again"
    states[15660] = "ending"
    meanwhile(lambda: monkeypatch.setattr(portholders, "born", lambda pid: 5))   # another program has the number
    assert rt.free_picam_locks(15660).startswith("not done: process 15660 is another program now")


def test_kelvins_own_helper_that_cant_go_is_named_and_its_running_helpers_never(monkeypatch):
    """A PICam helper Kelvin ended (its start hung) that can't go keeps PICam's locks as LightField's host did; a
    helper at work (a camera Kelvin has open) is Kelvin's own business, never PICam's holder."""
    stand_in(monkeypatch, {4300: "running", 4301: "ending", 15660: "ending"}, kelvins=(4300, 4301))
    monkeypatch.setattr(portholders, "loading", lambda names, timeout=4.0: {4300, 4301, os.getpid()})
    monkeypatch.setattr(portholders, "holding_mutex", lambda names, timeout=4.0: {15660})
    monkeypatch.setattr(portholders, "_who", lambda pid: {"pid": pid, "path": "", "name": {
        4300: "Kelvin.exe", 4301: "Kelvin.exe", 15660: "AddInProcess.exe"}.get(pid, "python.exe")})
    found = PICAM_HOLDERS()
    assert [(h["pid"], h["ours"]) for h in found] == [(15660, False), (4301, True)]   # the host left behind first
    monkeypatch.setattr(princeton, "picam_holders", lambda: [found[1]])
    assert connect().endswith(
        "PICam is held by Kelvin.exe (process 4301, Kelvin's own PICam helper). It was ended but can't finish "
        "ending: a call it made into a driver never returns, so Windows keeps it, and the 14 PICam locks it holds, "
        "until it restarts. Kelvin can close PICam's locks in it with your yes (in a chat: free_picam_locks, process "
        "4301), then try again")


def test_lightfield_that_was_ended_is_never_also_said_to_be_running(monkeypatch):
    monkeypatch.setattr(princeton, "holder", lambda: ("lightfield", []))   # psutil sees LightField.exe by its name
    stuck = holding(addin=False, host="", name="LightField.exe", pid=500)
    for found in ([stuck], [holding(), stuck]):
        monkeypatch.setattr(princeton, "picam_holders", lambda found=found: found)
        said = connect()
        assert "It was ended but can't finish ending" in said and "running too" not in said, said
    # LightField running without PICam loaded (holder() alone sees it), beside a host left behind: still said
    monkeypatch.setattr(princeton, "picam_holders", lambda: [holding()])
    assert connect().endswith("process 15660), then try again; LightField is running too: close it")



def test_the_agent_has_the_tool_and_is_told_when_to_use_it():
    pytest.importorskip("mcp")
    from labharness.agent.server import INSTRUCTIONS
    from labharness.web.agent import DEFERRED_NAMES
    assert "free_picam_locks" in DEFERRED_NAMES
    flat = " ".join(INSTRUCTIONS.split())
    assert "free_picam_locks closes them after the person's yes, without a restart" in flat
    assert "not when the camera last connected unless the record says so" in flat   # it once said "yesterday"


# ------------------------------------------------------------------ on Windows itself: a stand-in holder process

HOLDER = r'''
import ctypes, sys
from ctypes import wintypes
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateMutexW.restype = k32.CreateEventW.restype = k32.CreateFileMappingW.restype = wintypes.HANDLE
k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
k32.CreateFileMappingW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                   wintypes.LPCWSTR]
prefix, other, path = sys.argv[1:4]
held = [k32.CreateMutexW(None, True, prefix + "LibraryInitializer::CrossLock"),   # owned, as a start in PICam holds it
        k32.CreateFileMappingW(wintypes.HANDLE(-1), None, 4, 0, 4096, prefix + "LibraryInitializer::CrossMemory"),
        k32.CreateEventW(None, True, False, prefix + "CameraManager::CrossRefresh"),
        k32.CreateMutexW(None, False, other)]
assert all(held), ctypes.get_last_error()
f = open(path, "w")
print("ready", flush=True)
for line in sys.stdin:
    f.write(line)
    f.flush()
    print("wrote", flush=True)
'''

windows = pytest.mark.skipif(not WIN, reason="Windows' named objects and handles")


def _kernel32():
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    for fn in ("OpenMutexW", "OpenEventW", "OpenFileMappingW"):
        getattr(k32, fn).argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        getattr(k32, fn).restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return ctypes, k32


def exists(kind, name):
    """Whether a named object is there now (opened here, and closed at once)."""
    ctypes, k32 = _kernel32()
    opener, access = {"Mutant": (k32.OpenMutexW, 0x100000), "Event": (k32.OpenEventW, 0x100000),
                      "Section": (k32.OpenFileMappingW, 0x4)}[kind]   # SYNCHRONIZE; FILE_MAP_READ
    h = opener(access, False, name)
    if h:
        k32.CloseHandle(h)
        return True
    assert ctypes.get_last_error() == 2   # ERROR_FILE_NOT_FOUND: no such name
    return False


@pytest.fixture
def stand_in_holder(tmp_path):
    prefix = "KelvinTest-%s::Picam::" % uuid.uuid4().hex   # never a real PICam's names
    other = "KelvinTest-%s::NotPicam" % uuid.uuid4().hex
    script, path = tmp_path / "holder.py", tmp_path / "its-file.txt"
    script.write_text(HOLDER, encoding="utf-8")
    proc = subprocess.Popen([PYTHON, "-I", str(script), prefix, other, str(path)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "ready"
        yield proc, prefix, other, path
    finally:
        proc.kill()
        proc.wait(10)


@windows
def test_a_programs_named_objects_are_found_and_only_those_closed(stand_in_holder):
    proc, prefix, other, path = stand_in_holder
    found = portholders.named_objects(proc.pid, (prefix,))
    assert sorted((o["kind"], o["name"]) for o in found) == [
        ("Event", prefix + "CameraManager::CrossRefresh"), ("Mutant", prefix + "LibraryInitializer::CrossLock"),
        ("Section", prefix + "LibraryInitializer::CrossMemory")]
    assert portholders.named_objects(proc.pid, ("KelvinTest-nobody::",)) == []
    assert portholders.named_objects(os.getpid(), (prefix,)) == []   # never Kelvin's own
    assert all(exists(o["kind"], o["name"]) for o in found) and exists("Mutant", other)
    assert portholders.process_state(proc.pid) == "running"
    started = prefix + "LibraryInitializer::CrossLock"
    assert proc.pid in portholders.holding_mutex([started])   # found by the lock, whatever its modules
    assert portholders.holding_mutex([prefix + "nobody"]) == set()

    stale = [dict(found[0], name=found[0]["name"] + "-renamed")] + [dict(o, kind="Event") for o in found
                                                                    if o["kind"] == "Section"]
    born = portholders.born(proc.pid)
    assert born and portholders.born(os.getpid()) < born
    assert portholders.close_named(proc.pid, found) == []   # it runs: by default only in a process that was ended
    assert portholders.close_named(proc.pid, found, born=born + 1, states=("running",)) == []   # not the one shown
    assert portholders.close_named(proc.pid, stale, born=born, states=("running",)) == []   # changed name or kind
    assert all(exists(o["kind"], o["name"]) for o in found)
    # (a test's own child runs: only here are its handles closed while it runs, which it doesn't touch meanwhile)
    assert portholders.close_named(proc.pid, found, born=born, states=("running",)) == found
    assert not any(exists(o["kind"], o["name"]) for o in found)   # the names have left the namespace
    assert exists("Mutant", other)   # its other objects stay
    assert portholders.named_objects(proc.pid, (prefix,)) == []
    assert proc.pid not in portholders.holding_mutex([started])
    proc.stdin.write("its file is still open\n")   # and its File handles: it writes through its own
    proc.stdin.flush()
    assert proc.stdout.readline().strip() == "wrote" and proc.poll() is None
    assert path.read_text(encoding="utf-8") == "its file is still open\n"
    proc.kill()
    proc.wait(10)
    deadline = time.monotonic() + 5
    while portholders.process_state(proc.pid) != "gone" and time.monotonic() < deadline:
        time.sleep(0.05)
    assert portholders.process_state(proc.pid) == "gone"


@windows
def test_who_started_a_process_and_whether_it_still_runs(tmp_path):
    starter = tmp_path / "starter.py"
    starter.write_text("import subprocess, sys, time\n"
                       "p = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(60)'])\n"
                       "print(p.pid, flush=True)\n"
                       "sys.stdin.readline()\n", encoding="utf-8")
    first = subprocess.Popen([PYTHON, "-I", str(starter)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             text=True)
    child = int(first.stdout.readline())
    try:
        assert portholders.parent_of(child) == (first.pid, "running")
        assert {first.pid, child} <= portholders.descendants(os.getpid())   # Kelvin's own helpers, theirs too
        first.stdin.write("\n")   # the starter ends, its child runs on: left behind, as the add-in host was
        first.stdin.flush()
        first.wait(10)
        assert portholders.parent_of(child) == (first.pid, "gone")
        assert portholders.process_state(child) == "running"
    finally:
        subprocess.run(["taskkill", "/F", "/PID", str(child)], capture_output=True)


@windows
def test_the_program_holding_picam_is_found_by_the_lock_its_start_took(stand_in_holder, monkeypatch):
    proc, prefix, other, path = stand_in_holder
    monkeypatch.undo()   # the real lookup, on this computer
    monkeypatch.setattr(princeton, "PICAM_MODULES", ("kelvin-test-nothing-loads-this.dll",))
    monkeypatch.setattr(princeton, "PICAM_STARTED", prefix + "LibraryInitializer::CrossLock")
    monkeypatch.setattr(princeton, "PICAM_LOCKS", (prefix,))
    assert proc.pid in portholders.descendants(os.getpid())   # the test's own child: Kelvin's own, never named...
    assert all(h["pid"] != proc.pid for h in princeton.picam_holders())
    monkeypatch.setattr(portholders, "descendants", lambda pid: {pid})   # ...so here it is another program
    [found] = [h for h in princeton.picam_holders() if h["pid"] == proc.pid]
    assert found["state"] == "running" and not found["addin"] and found["locks"] == []   # a running one: not looked up
    assert found["name"].lower().startswith("python")
    monkeypatch.setattr(princeton, "holder", lambda: ("", []))
    assert princeton.advice("picam") == ". PICam is loaded in %s (process %d): close it, then try again" % (
        found["name"], proc.pid)
    with pytest.raises(ValueError) as refused:   # it runs: never freed by Kelvin
        princeton.free_locks(proc.pid)
    assert "is still running: close it, or end it in Task Manager" in str(refused.value)
    assert all(exists(k, prefix + n) for k, n in (("Mutant", "LibraryInitializer::CrossLock"),
                                                   ("Event", "CameraManager::CrossRefresh")))
