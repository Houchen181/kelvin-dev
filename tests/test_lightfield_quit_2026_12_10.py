"""Field report 2026-12-10 (the lab PC, Kelvin 0.3.56): quitting Kelvin while LightField was connected left
LightField's host (AddInProcess.exe) stuck in a camera driver, holding PICam's locks, the spectrograph's COM port and
two of Kelvin's own DLLs; the camera failed in every program, and Kelvin's update didn't install, silently and for
good. Now:
- Kelvin closes LightField as it quits (an acquisition stopped, nothing asked, Dispose, its host waited for), the one
  switched off or taken out too, and its exit waits for that (drivers.wait_for_closes).
- LightField's host starts without Kelvin's own DLL folder or PATH (cleanstart), so it maps none of Kelvin's files.
- An install that didn't take says why (the installer's exit code and log) and is tried again when Kelvin closes,
  MAX_TRIES times; the installer moves aside a file of Kelvin's that a stuck program holds (packaging/held.iss), and
  Kelvin deletes those copies once nothing holds them, naming the programs that still do."""
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from labharness import cleanstart, desktop, drivers, frames, lightfield, updater
from labharness.drivers import MODULES, DriverBackend
from labharness.homelab import build_lab
from labharness.updater import Updater

from test_lightfield import LAB, FakeLightField
from test_updater import RELEASES, fetcher, signed

WINDOWS = sys.platform.startswith("win")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    from labharness import princeton
    monkeypatch.setattr(frames, "FOLDER", tmp_path / "frames")
    monkeypatch.setattr(princeton, "holder", lambda: ("", []))
    monkeypatch.setattr(princeton, "picam_holders", lambda: [])
    monkeypatch.setattr(lightfield, "experiments_folder", lambda: None)
    yield
    MODULES.clear()


class Closing(FakeLightField):
    """LightField's automation with what closing it uses (LightField 6.19, as the lab PC's reflection showed):
    IExperiment.Stop, IUserInteractionManager.SuppressUserInteraction, Automation.Dispose."""

    def __init__(self):
        super().__init__()
        self.steps = []
        self.users = SimpleNamespace(SuppressUserInteraction=False)
        experiment = self.experiment

        def stop():
            self.steps.append("stop")
            experiment.IsRunning = False
        experiment.Stop = stop

    def Automation(self, visible, arguments):
        self.started.append(visible)
        lf = self

        class Automation:
            LightFieldApplication = SimpleNamespace(Experiment=lf.experiment, UserInteractionManager=lf.users)

            def Dispose(self):
                lf.steps.append("dispose, nothing asked" if lf.users.SuppressUserInteraction else "dispose")
                lf.disposed = True
        return Automation()


def test_kelvin_quitting_closes_lightfield_its_acquisition_stopped_and_nothing_asked(caplog, not_quitting):
    """0.3.56 skipped LightField as it quit (only drivers marked close_at_quit were closed): Kelvin's exit ended its
    host with the camera open."""
    lf = MODULES["lightfield"] = Closing()
    lab = build_lab(LAB)
    lf.experiment.IsRunning = True                                         # Run, pressed in LightField's window
    drivers.begin_quit()                                                   # Kelvin quits (desktop._begin_quit)
    with caplog.at_level(logging.INFO, logger="kelvin"):
        assert lab.close(within=10.0, quitting=True) == []
    assert lf.steps == ["stop", "dispose, nothing asked"]
    assert "closing LightField" in caplog.text and "LightField was acquiring; stopped" in caplog.text
    assert "automation closed it" in caplog.text                         # each step in kelvin.log


def test_a_lightfield_switched_off_or_taken_out_is_closed_too():
    lf = MODULES["lightfield"] = Closing()
    lab = build_lab(LAB)
    lab.switch("spec", False)                         # set aside: LightField's window stays, for a person to use
    assert not lf.disposed
    lab.close(within=10.0, quitting=True)             # Kelvin quits: closed all the same
    assert lf.disposed
    lf = MODULES["lightfield"] = Closing()
    lab = build_lab(LAB)
    assert lab.take_out("spec") == "closed" and lf.disposed                # out of the lab: closed at once


def test_kelvin_waits_for_lightfields_host_to_go_and_says_when_it_is_stuck(monkeypatch, caplog):
    monkeypatch.setattr(lightfield, "STEP_S", 0.01)
    seen = iter([{}])                                                      # none before LightField starts
    monkeypatch.setattr(lightfield, "_hosts", lambda: next(seen, {4242: 1.0}))
    states = iter(["running", "running", "gone"])
    monkeypatch.setattr(lightfield, "_host_state", lambda pid, started: next(states, "gone"))
    MODULES["lightfield"] = Closing()
    lab = build_lab(LAB)
    camera = lab.instruments["spec"].backend
    assert camera.hosts == {4242: 1.0}                                     # its host: the one that is new
    with caplog.at_level(logging.INFO, logger="kelvin"):
        camera.close()
    assert "its host: process 4242" in caplog.text and "LightField's host has gone" in caplog.text

    seen = iter([{}])                                     # one that was ended but can't go: not waited for for good
    monkeypatch.setattr(lightfield, "_hosts", lambda: next(seen, {4343: 2.0}))
    monkeypatch.setattr(lightfield, "_host_state", lambda pid, started: "ending")
    monkeypatch.setattr(lightfield, "ENDING_S", 0.1)
    MODULES["lightfield"] = Closing()
    lab = build_lab(LAB)
    began = time.monotonic()
    with caplog.at_level(logging.INFO, logger="kelvin"):
        lab.instruments["spec"].backend.close()
    assert time.monotonic() - began < 5
    assert "(process 4343) was ended but can't go" in caplog.text and "free_picam_locks" in caplog.text


def test_a_lightfield_starts_only_once_the_one_before_it_has_closed():
    """Changing the camera's entry, or connecting it again, closes its LightField and starts another: the new one
    waits while the old one still closes (it has the camera)."""
    MODULES["lightfield"] = Closing()
    lab = build_lab(LAB)
    old = lab.instruments["spec"].backend
    gate = threading.Event()
    old.auto.Dispose = lambda: gate.wait(10)                               # LightField takes its time to close
    closing = threading.Thread(target=old.close)
    closing.start()
    time.sleep(0.1)
    started = []

    def connect():
        started.append(lightfield.LightFieldCamera("spec", lab.instruments["spec"].card, "lightfield://PL spectra",
                                                   module=Closing()))
    t = threading.Thread(target=connect)
    t.start()
    time.sleep(0.4)
    assert not started                                                    # waiting for the old one
    gate.set()
    t.join(10)
    closing.join(10)
    assert started
    started[0].close()


class Slow(DriverBackend):
    close_s = 5.0

    def __init__(self, name, takes):
        super().__init__(name, None, "slow://")
        self.takes = takes

    def close(self):
        time.sleep(self.takes)


def test_kelvins_exit_waits_for_a_connection_that_closes_slowly_as_long_as_it_may_take():
    slow = Slow("camera", 0.4)
    assert drivers.slowest_close() >= 5.0                 # open: Kelvin quitting may wait that much longer for it
    t = threading.Thread(target=slow.close)
    t.start()
    time.sleep(0.1)
    assert "camera" in drivers.closing_now()
    began = time.monotonic()
    assert drivers.wait_for_closes(10.0) == [] and time.monotonic() - began < 5
    t.join()
    stuck = Slow("stuck", 3.0)
    stuck.close_s = 0.3                                   # past its own time: not waited for any longer
    t = threading.Thread(target=stuck.close, daemon=True)
    t.start()
    time.sleep(0.1)
    began = time.monotonic()
    assert drivers.wait_for_closes(10.0) == ["stuck"] and time.monotonic() - began < 2
    t.join(10)   # its close ends before the next test's (it was still in drivers' list there, on Linux CI)
    assert "stuck" not in drivers.closing_now()


def test_kelvins_folders_leave_the_path_of_a_program_started_clean(tmp_path):
    app = tmp_path / "Kelvin"
    path = os.pathsep.join([str(app / "_internal" / "pywin32_system32"), str(tmp_path / "bin"),
                            str(tmp_path / "KelvinData"), str(app)])
    assert cleanstart.without(path, str(app)).split(os.pathsep) == [str(tmp_path / "bin"),
                                                                    str(tmp_path / "KelvinData")]


# a Windows PowerShell loads VCRUNTIME140_1.dll by its name and says where from, then its PATH
LOADS = (
    "Add-Type -Namespace K -Name N -MemberDefinition '[DllImport(\"kernel32.dll\", CharSet=CharSet.Unicode)] public "
    "static extern IntPtr LoadLibraryW(string n); [DllImport(\"kernel32.dll\", CharSet=CharSet.Unicode)] public static "
    "extern int GetModuleFileNameW(IntPtr h, System.Text.StringBuilder sb, int n);'; "
    "$h = [K.N]::LoadLibraryW('VCRUNTIME140_1.dll'); $sb = New-Object System.Text.StringBuilder 1024; "
    "[void][K.N]::GetModuleFileNameW($h, $sb, 1024); $sb.ToString(); $env:PATH")


def _same(a, b):
    return os.path.normcase(os.path.realpath(str(a))) == os.path.normcase(os.path.realpath(str(b)))


@pytest.mark.skipif(not WINDOWS, reason="Windows' DLL search")
def test_a_program_started_clean_loads_windows_own_runtime_not_kelvins(tmp_path):
    """The packaged Kelvin's bootloader sets <app>\\_internal as the DLL directory, and every program Kelvin starts
    inherits it, before System32: LightField's host loaded Kelvin's VCRUNTIME140*.dll (field report 2026-12-10)."""
    system = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "vcruntime140_1.dll"
    if not system.exists():
        pytest.skip("no VC++ runtime in System32 here")
    app = tmp_path / "Kelvin"
    own = app / "_internal"
    own.mkdir(parents=True)
    shutil.copy(system, own / "VCRUNTIME140_1.dll")
    k32 = cleanstart._kernel32()
    was, path_was = cleanstart.dll_directory(), os.environ.get("PATH", "")

    def child():
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", LOADS], capture_output=True,
                           text=True, timeout=180)
        lines = [line for line in p.stdout.strip().splitlines() if line.strip()]
        assert lines, p.stderr
        return lines[0].strip(), lines[-1]
    try:
        k32.SetDllDirectoryW(str(own))                                     # as the packaged Kelvin has it
        os.environ["PATH"] = str(own / "pywin32_system32") + os.pathsep + path_was
        loaded, path = child()
        assert _same(Path(loaded).parent, own) and str(own / "pywin32_system32") in path    # inherited
        with cleanstart.started_clean(lambda: False, "a test program", folder=str(app)):
            loaded, path = child()
            assert cleanstart.dll_directory() == ""
        assert _same(Path(loaded).parent, system.parent) and str(own) not in path          # Windows' own
        assert _same(cleanstart.dll_directory(), own)                                      # Kelvin's again
        assert os.environ["PATH"].startswith(str(own / "pywin32_system32"))
    finally:
        k32.SetDllDirectoryW(was or None)
        os.environ["PATH"] = path_was


def test_kelvin_starts_lightfield_clean_and_puts_its_own_back_once_the_host_is_there(monkeypatch):
    began = []
    hosts = iter([{}])
    monkeypatch.setattr(lightfield, "_hosts", lambda: next(hosts, {77: 3.0}))

    class Watched:
        def __init__(self, started, what):
            began.append((started(), what))      # the new host is what ends it

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False
    monkeypatch.setattr(cleanstart, "started_clean", lambda started, what: Watched(started, what))
    MODULES["lightfield"] = Closing()
    lab = build_lab(LAB)
    assert began == [(True, "LightField's host")] and lab.instruments["spec"].backend.hosts == {77: 3.0}


# ------------------------------------------------------------------ the update that didn't take

LOG = """2026-12-10 21:21:20.100   Setup version: Inno Setup version 6.7.4
2026-12-10 21:21:20.200   RestartManager found an application using one of our files: AddInProcess
2026-12-10 21:21:20.300   Shutting down applications using our files.
2026-12-10 21:21:50.400   Some applications could not be shut down.
2026-12-10 21:21:50.400   Defaulting to Abort for suppressed message box (Abort/Retry/Ignore):
                          Setup was unable to automatically close all applications. It is recommended that you close all applications using files that need to be updated by Setup before continuing.
2026-12-10 21:21:50.500   Rolling back changes.
2026-12-10 21:21:50.600   Log closed.
"""


def ready_update(tmp_path, current="0.3.5"):
    setup = tmp_path / "updates" / "Kelvin-Setup-0.3.6.exe"
    setup.parent.mkdir(parents=True, exist_ok=True)
    setup.write_bytes(b"MZ pretend installer")
    import hashlib
    if not (setup.parent / "pending.json").exists():
        (setup.parent / "pending.json").write_text(json.dumps({
            "version": "0.3.6", "path": str(setup), "tag": "v0.3.6",
            "sha256": hashlib.sha256(setup.read_bytes()).hexdigest()}), encoding="utf-8")
    files = {updater.api("stable"): json.dumps(RELEASES).encode()}
    return Updater(tmp_path, current=current, chan="stable", plat="win32", gh=[], fetch=fetcher(files), verify=signed)


def test_an_update_that_didnt_take_says_why_and_is_tried_again_when_kelvin_closes(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    u = ready_update(tmp_path)
    u.mark_tried(u.pending())                                              # Kelvin closed, the installer ran ...
    (tmp_path / "updates" / "install-0.3.6.json").write_bytes(           # ... and ended so (PowerShell's UTF-8 BOM)
        b"\xef\xbb\xbf" + json.dumps({"version": "0.3.6", "code": 5, "error": ""}).encode())
    (tmp_path / "updates" / "install-0.3.6.log").write_text(LOG, encoding="utf-8")
    again = ready_update(tmp_path)                                         # Kelvin starts, still 0.3.5
    assert desktop._update_at_start(again, "auto") is False               # not installed at once again
    said = again.state["failed"]
    assert again.state["state"] == "ready" and said.startswith("Kelvin 0.3.6 didn't install when Kelvin closed")
    assert "a file it had to replace was in use" in said and "AddInProcess" in said and "Rolling back" in said
    assert "Kelvin tries again when it closes" in said
    assert again.check()["failed"] == said                                 # kept through the next check
    tried = []
    again.install = lambda pid, relaunch: tried.append(relaunch)
    desktop._update_at_quit(again, "auto")
    assert tried == [False]                                                # tried again as Kelvin closes
    for _ in range(2):
        again.mark_tried(again.pending())
    last = ready_update(tmp_path)
    desktop._update_at_start(last, "auto")
    assert "(3 tries)" in last.state["failed"] and "Restart to update tries again" in last.state["failed"]
    last.install = lambda pid, relaunch: tried.append(relaunch)
    desktop._update_at_quit(last, "auto")
    assert tried == [False]                                                # not by itself any more
    assert ready_update(tmp_path).may_try(last.pending()) is False


def test_an_old_pending_update_counts_as_tried_once():
    assert updater.tries({"tried": 1.0}) == 1 and updater.tries({}) == 0 and updater.tries({"tries": 2}) == 2


def test_the_installers_log_says_who_held_kelvins_files_first(tmp_path):
    log = tmp_path / "install.log"
    log.write_text(LOG, encoding="utf-8")
    lines = updater.log_lines(log)
    assert lines[0] == "RestartManager found an application using one of our files: AddInProcess"
    assert lines[-1] == "Rolling back changes." and len(lines) == 5 and not any("Log closed" in x for x in lines)


@pytest.mark.skipif(not WINDOWS, reason="the installer helper is PowerShell on Windows")
def test_the_install_helper_keeps_the_installers_log_and_how_it_ended(tmp_path):
    setup = tmp_path / "updates" / "Kelvin-Setup-0.3.6.cmd"
    setup.parent.mkdir()
    setup.write_text('@>"%~dp0started.txt" echo %*\r\n@exit /b 5\r\n', encoding="ascii")   # it fails: code 5
    import hashlib
    (setup.parent / "pending.json").write_text(json.dumps({
        "version": "0.3.6", "path": str(setup), "tag": "v0.3.6",
        "sha256": hashlib.sha256(setup.read_bytes()).hexdigest()}), encoding="utf-8")
    u = Updater(tmp_path, current="0.3.5", chan="stable", plat="win32", gh=[], fetch=fetcher({}), verify=signed)
    cmd = u.install(os.getpid() + 999999, relaunch=True, app=None)       # no Kelvin.exe to start again here
    assert "explorer.exe" not in cmd[-1]
    result = tmp_path / "updates" / "install-0.3.6.json"
    for _ in range(120):
        if result.exists() and result.stat().st_size:
            break
        time.sleep(0.25)
    done = json.loads(result.read_text(encoding="utf-8-sig"))
    assert done["code"] == 5 and done["version"] == "0.3.6"
    started = (setup.parent / "started.txt").read_text(encoding="utf-8", errors="replace").strip()
    assert started == '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG="%s" /RELAUNCH=1' % (
        tmp_path / "updates" / "install-0.3.6.log")
    assert "a file it had to replace was in use" in u.why_not("0.3.6")


def test_the_install_helper_starts_kelvin_again_when_the_installer_failed(tmp_path):
    u = ready_update(tmp_path)
    script = u.install(1, relaunch=True, spawn=lambda c: None, app=r"C:\Kelvin\Kelvin.exe")[-1]
    assert "if ($code -ne 0) { Start-Process -FilePath (Join-Path $env:WINDIR 'explorer.exe')" in script
    assert r"""'"C:\Kelvin\Kelvin.exe"'""" in script                     # its path, quoted for explorer
    assert "explorer" not in ready_update(tmp_path / "x").install(1, relaunch=False, spawn=lambda c: None,
                                                                   app=r"C:\Kelvin\Kelvin.exe")[-1]


def _holder(path, how="open"):
    """A program that keeps a file open (as Python opens one: deleting it is refused) or mapped (a DLL loaded)."""
    code = ("import ctypes, sys, time; h = ctypes.WinDLL(sys.argv[1])" if how == "map" else
            "import sys, time; f = open(sys.argv[1], 'rb')") + "; print('held', flush=True); time.sleep(120)"
    python = getattr(sys, "_base_executable", "") or sys.executable   # not a venv's launcher: its own process
    p = subprocess.Popen([python, "-c", code, str(path)], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "held"
    return p


@pytest.mark.skipif(not WINDOWS, reason="Windows keeps a file that a program holds")
def test_files_moved_aside_go_once_nothing_holds_them_and_who_holds_one_is_named(tmp_path):
    app = tmp_path / "Kelvin"
    (app / "_internal").mkdir(parents=True)
    free = app / "_internal" / "a.dll.held-20261210213456"
    free.write_bytes(b"x")
    held = app / "_internal" / "VCRUNTIME140.dll.held-by-stuck-LightField"   # as the lab session moved them by hand
    held.write_bytes(b"y")
    (app / "held-files.txt").write_text("_internal\\a.dll.held-20261210213456\r\n", encoding="utf-8")
    keeper = _holder(held)
    try:
        assert keeper.pid in updater.users_of(held)                       # what Restart Manager asks
        deleted, still = updater.free_held(app)
        assert deleted == [str(free)] and not free.exists()
        assert len(still) == 1 and "VCRUNTIME140.dll.held-by-stuck-LightField" in still[0]
        assert "(process %d" % keeper.pid in still[0] and "python" in still[0].lower()
        assert held.exists() and str(held) in (app / "held-files.txt").read_text(encoding="utf-8")
    finally:
        keeper.kill()
        keeper.wait()
    deleted, still = updater.free_held(app)
    assert deleted == [str(held)] and still == [] and not (app / "held-files.txt").exists()


def _iscc():
    for found in (Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
                  Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
                  Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 6" / "ISCC.exe"):
        if found.is_file():
            return found
    return shutil.which("iscc")


@pytest.mark.skipif(not WINDOWS or not _iscc(), reason="Inno Setup builds the installer (Windows)")
def test_the_installer_moves_aside_a_file_a_program_still_holds_and_installs(tmp_path):
    """Without held.iss this install fails as the lab PC's did (tried 2026-12-10): Restart Manager can't close the
    program, "Defaulting to Abort", "Rolling back changes", exit code 5 after 30 s."""
    payload, target, out = tmp_path / "payload", tmp_path / "Kelvin", tmp_path / "out"
    for d in (payload / "_internal", target / "_internal", out):
        d.mkdir(parents=True)
    dll = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "vcruntime140_1.dll"
    for where in (payload, target):
        shutil.copy(dll, where / "_internal" / "VCRUNTIME140_1.dll")
        (where / "Kelvin.txt").write_text("new" if where == payload else "old", encoding="utf-8")
    iss = tmp_path / "test.iss"
    iss.write_text("\n".join([
        "[Setup]", "AppId=KelvinHeldTest", "AppName=KelvinHeldTest", "AppVersion=1.0",
        "DefaultDirName={localappdata}\\KelvinHeldTestNeverUsed", "PrivilegesRequired=lowest", "Uninstallable=no",
        "CreateUninstallRegKey=no", "DisableDirPage=yes", "DisableProgramGroupPage=yes", "CloseApplications=yes",
        "OutputDir=" + str(out), "OutputBaseFilename=held-test",
        "#if VER >= EncodeVer(6,7,0)", "RedirectionGuard=no", "#endif",   # as kelvin.iss has it
        "[Files]",
        'Source: "%s\\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs' % payload,
        '#include "%s"' % (ROOT / "packaging" / "held.iss"), ""]), encoding="utf-8")
    built = subprocess.run([str(_iscc()), "/Q", str(iss)], capture_output=True, text=True, timeout=300)
    assert built.returncode == 0, built.stdout + built.stderr
    keeper = _holder(target / "_internal" / "VCRUNTIME140_1.dll", how="map")   # a program still has it mapped
    outside = tmp_path / "outside"                         # a junction in Kelvin's folder to a folder outside it,
    outside.mkdir()                                        # where a program holds a file: never followed (held.iss
    # skips reparse points; the Inno Setup 6.7 here doesn't follow this one either, so this guards, not proves, it)
    shutil.copy(dll, outside / "theirs.dll")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(target / "_internal" / "link"), str(outside)],
                   capture_output=True, check=True)
    theirs = _holder(outside / "theirs.dll", how="map")
    try:
        log = tmp_path / "setup.log"
        r = subprocess.run([str(out / "held-test.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                            "/DIR=%s" % target, "/LOG=%s" % log], timeout=300)
        text = log.read_text(encoding="utf-8", errors="replace")
        assert r.returncode == 0, text
        assert (target / "Kelvin.txt").read_text(encoding="utf-8") == "new"                  # installed
        assert "Kelvin: moved aside" in text and "RestartManager found no applications" in text
        [listed] = (target / "held-files.txt").read_text(encoding="utf-8-sig").split()   # UTF-8, whatever the code page
        assert listed.startswith("_internal\\VCRUNTIME140_1.dll.held-") and (target / listed).exists()
        deleted, still = updater.free_held(target)                         # Kelvin starts: still held, named
        assert deleted == [] and "(process %d" % keeper.pid in still[0]
        assert sorted(f.name for f in outside.iterdir()) == ["theirs.dll"]   # outside Kelvin's folder: untouched
    finally:
        for p in (keeper, theirs):
            p.kill()
            p.wait()
    deleted, still = updater.free_held(target)                             # it has gone: the copy goes
    assert len(deleted) == 1 and still == [] and not (target / "held-files.txt").exists()


# ------------------------------------------------------------------ the review of 2026-12-11

@pytest.fixture
def not_quitting(monkeypatch):
    """Kelvin's quitting flag of the test's own (drivers.begin_quit sets it once, for good)."""
    flag = threading.Event()
    monkeypatch.setattr(drivers, "_QUITTING", flag)
    return flag


def test_a_kelvin_that_is_closing_is_waited_for_as_long_as_it_says(tmp_path):
    lock = tmp_path / "app.json"
    lock.write_text(json.dumps({"port": 1, "pid": os.getpid(), "closing": True, "until": time.time() + 100}))
    assert 95 < desktop._closing_left(lock) <= 100                       # its own word, while it runs
    lock.write_text(json.dumps({"port": 1, "pid": os.getpid(), "closing": True, "until": time.time() + 1e6}))
    assert desktop._closing_left(lock) == desktop.CLOSING_MOST_S         # never for ever
    lock.write_text(json.dumps({"port": 1, "pid": os.getpid(), "closing": False, "until": time.time() + 100}))
    assert desktop._closing_left(lock) == 0
    lock.write_text("not json")
    assert desktop._closing_left(lock) == 0


class Starting(Closing):
    """LightField's automation that takes its time to start."""

    def __init__(self):
        super().__init__()
        self.go = threading.Event()

    def Automation(self, visible, arguments):
        self.go.wait(20)
        return super().Automation(visible, arguments)


def test_kelvin_quitting_waits_for_a_lightfield_still_starting_and_closes_it_again(not_quitting):
    """A review of 2026-12-11: during a start the lab holds only a placeholder, so its closing closed nothing, and
    Kelvin's exit ended LightField's host half started."""
    from labharness.adapters import AdapterError
    from labharness import builtin_registry
    lf = Starting()
    card = builtin_registry().get("princeton/lightfield")
    failed = []

    def connect():
        try:
            lightfield.LightFieldCamera("spec", card, "lightfield://PL spectra", module=lf)
        except AdapterError as e:
            failed.append(str(e))
    t = threading.Thread(target=connect)
    t.start()
    time.sleep(0.2)
    assert "spec" in drivers.closing_now()                               # its opening counts
    drivers.begin_quit()
    threading.Timer(0.3, lf.go.set).start()                              # it starts after Kelvin began to quit
    assert "spec" not in drivers.wait_for_closes(10.0)                   # waited for, opening and closing again
    t.join(5)
    assert failed and "Kelvin is quitting" in failed[0] and lf.steps == ["dispose, nothing asked"]


def test_lightfield_asks_its_questions_except_as_kelvin_quits(not_quitting):
    lf = MODULES["lightfield"] = Closing()
    lab = build_lab(LAB)
    lab.instruments["spec"].backend.close()                              # switched off, removed, changed: a person's
    assert lf.steps == ["dispose"]                                       # question is theirs to answer
    lf = MODULES["lightfield"] = Closing()
    lab = build_lab(LAB)
    drivers.begin_quit()
    lab.close(within=10.0, quitting=True)
    assert lf.steps == ["dispose, nothing asked"]                        # as Kelvin quits: none waits


def test_a_switched_off_lightfield_moves_to_the_new_lab_or_is_closed_with_the_old_one(not_quitting):
    from labharness.agent.runtime import LabRuntime
    lf = MODULES["lightfield"] = Closing()
    old = build_lab(LAB)
    old.switch("spec", False)                                            # its window stays, for a person
    new = build_lab(LAB, switched_off=lambda lab: {"spec"})              # the lab config saved: the lab changes
    LabRuntime._carry_over(old, new)
    assert "spec" in new._parked and "spec" not in old._parked           # set aside in the new lab, unclosed
    old.close(within=5.0)
    assert not lf.disposed
    new.switch("spec", True)
    assert lf.started == [True] and not lf.disposed                      # taken back: no second LightField
    lf = MODULES["lightfield"] = Closing()
    gone = build_lab(LAB)
    gone.switch("spec", False)
    gone.close(within=5.0)                                               # a lab let go of: closed with it
    assert lf.disposed


def test_visa_is_closed_as_kelvin_quits_while_lightfield_still_closes(tmp_path, monkeypatch, not_quitting):
    from labharness import adapters
    from labharness.agent.runtime import LabRuntime
    from labharness.gate import ScriptedApprover
    lf = MODULES["lightfield"] = Closing()
    rt = LabRuntime(build_lab(LAB), ScriptedApprover([]), tmp_path / "data")
    gate = threading.Event()
    rt.lab.instruments["spec"].backend.auto.Dispose = lambda: gate.wait(10)   # LightField takes its time
    closed = []
    monkeypatch.setattr(adapters, "close_resource_manager", lambda: closed.append(True))
    assert rt.close_instruments(0.5) == ["spec"] and closed == [True]   # not left to Python's exit
    gate.set()


def test_an_update_downloaded_after_one_that_failed_carries_none_of_its_failure(tmp_path):
    u = ready_update(tmp_path)
    u.mark_tried(u.pending())
    u.failed(u.pending())
    assert u.state["failed"]
    files = {updater.api("stable"): json.dumps([{"tag_name": "v0.3.7", "prerelease": False, "draft": False,
                                                 "html_url": "https://x/v0.3.7", "body": "",
                                                 "assets": [{"name": "Kelvin-Setup-0.3.7.exe",
                                                             "digest": "sha256:" + __import__("hashlib").sha256(
                                                                 b"MZ seven").hexdigest(),
                                                             "browser_download_url": "https://dl/7"}]}]).encode(),
             "https://dl/7": b"MZ seven"}
    u._fetch = fetcher(files)
    u.check()
    state = u.download()
    assert state["state"] == "ready" and state["latest"] == "0.3.7" and "failed" not in state


def test_a_check_that_fails_keeps_a_downloaded_update_in_view(tmp_path):
    u = ready_update(tmp_path)
    u.mark_tried(u.pending())
    u.failed(u.pending(), "auto")
    u._fetch = lambda url: (_ for _ in ()).throw(OSError("no network"))
    state = u.check()
    assert state["state"] == "ready" and state["failed"].startswith("Kelvin 0.3.6 didn't install")
    assert "no network" in state["check_error"]


def test_a_failed_update_says_what_comes_next_as_the_update_setting_says(tmp_path):
    u = ready_update(tmp_path)
    u.mark_tried(u.pending())
    assert u.failed(u.pending(), "auto").endswith("Kelvin tries again when it closes")
    assert "Restart to update tries again" in u.failed(u.pending(), "ask")          # it doesn't by itself there


def test_every_quote_powershell_ends_a_string_at_is_doubled():
    assert updater._ps("D’Angelo's ‘x‚‛") == \
        "'D’’Angelo''s ‘‘x‚‚‛‛'"


@pytest.mark.skipif(not WINDOWS, reason="PowerShell's own parser")
def test_a_path_with_a_typographic_apostrophe_reaches_powershell_whole(tmp_path):
    odd = tmp_path / "D’Angelo"
    odd.mkdir()
    (odd / "x.txt").write_text("found", encoding="utf-8")
    p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        "Get-Content -LiteralPath %s" % updater._ps(odd / "x.txt")], capture_output=True, text=True,
                       timeout=120)
    assert p.stdout.strip() == "found", p.stderr


def test_only_a_copy_moved_aside_is_deleted_whatever_the_list_says(tmp_path):
    app = tmp_path / "Kelvin"
    (app / "_internal").mkdir(parents=True)
    module = app / "_internal" / "x.pyd"
    module.write_bytes(b"a module of Kelvin's")
    (app / "held-files.txt").write_text("_internal\\x.pyd\n_internal/x.pyd\n", encoding="utf-8")   # a torn line
    deleted, held = updater.free_held(app)
    assert deleted == [] and module.exists()


def test_the_update_helper_waits_for_kelvins_own_helpers_first(tmp_path):
    u = ready_update(tmp_path)
    script = u.install(1, relaunch=False, spawn=lambda c: None, app=str(tmp_path / "Kelvin" / "Kelvin.exe"))[-1]
    assert "Get-Process" in script and str(tmp_path / "Kelvin") in script and "AddSeconds(%d)" % updater.HELPERS_S \
        in script
    assert script.index("Get-Process") < script.index("Start-Process -FilePath")
