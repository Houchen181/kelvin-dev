"""run_python's sandbox: a piece of Python, the AI's or the person's, run on runs' data in a process of its own.

What it does:
- a fresh scratch folder for each call (the data folder's python/<date-time>/): the code's working folder and the only
  place it may write; what it saves there stays for the person;
- a process of its own, with Kelvin's Python and packages (NumPy, h5py, SciPy and Matplotlib, which the app brings
  and an installation with the agent or web extras has; lmfit when it is installed) and none of Kelvin's API keys or
  sign-ins in its environment;
- killed at its time limit, at a person's Stop, or when the MCP client cancels the call;
- on Windows, inside a job object: at most MEMORY_MB of memory, and no other process can be started from it;
- inside the process, before the code runs, an audit hook (PEP 578, data/sandbox/kelvin_sandbox.py) that refuses:
  writing, renaming or deleting anything outside the scratch folder; reading files other than the scratch folder's,
  the runs it was given and Python's own; network connections; starting programs; native libraries (ctypes); the
  Windows registry; and instrument packages (pyvisa, serial, usb...). h5py opens nothing outside the scratch folder
  for writing, and reads only those runs.

What it does not stop, said plainly: the hook runs inside Python, in the same process as the code it guards, and
Python's own documentation says audit hooks are not a sandbox. Code written on purpose to get around them (through a
bug in a native extension, say) can, and the process runs as the person, with their files' permissions. It keeps
honest code, and code an AI was talked into by text it read, away from the instruments, the lab's records and
Kelvin's settings; it is not a wall against a determined attacker. Within its time limit it may use the CPU fully
(it runs at low priority), and outside Windows its memory is limited only where the system allows it."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

RUNNER = Path(__file__).parent / "data" / "sandbox" / "kelvin_sandbox.py"
TIME_LIMIT = 60.0          # seconds, unless the call asks for another
MAX_TIME = 600.0
MEMORY_MB = 4096
KEEP_OUTPUT = 400_000      # bytes of what it prints, kept
SHOWN = 20_000             # characters of it in the tool's answer (its beginning and its end)
MAX_IMAGES = 8
MAX_IMAGE_BYTES = 8_000_000
INTERNAL = {"code.py", "job.json", "result.json"}


@dataclass
class Outcome:
    status: str                       # ok, error, timeout, stopped, failed
    seconds: float
    folder: Path
    output: str = ""
    images: List[bytes] = field(default_factory=list)
    files: List[Tuple[str, int]] = field(default_factory=list)
    available: Dict[str, Optional[str]] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)
    # code.py's SHA-256 as Kelvin wrote it, before the code ran (the code may rewrite its own folder, code.py and
    # job.json too): what its record keeps, and what import_data checks the folder's code.py against
    code_sha256: str = ""

    def text(self) -> str:
        head = {"ok": "finished", "error": "stopped with an error (the traceback is in the output)",
                "timeout": "stopped at its time limit", "stopped": "stopped (Stop, or the call was cancelled)",
                "failed": "could not run"}.get(self.status, self.status)
        lines = ["run_python %s after %.2f s; its folder: %s" % (head, self.seconds, self.folder)]
        out = self.output
        if len(out) > SHOWN:
            out = out[:SHOWN * 3 // 4] + "\n… (%d characters left out) …\n" % (len(out) - SHOWN) + out[-SHOWN // 4:]
        lines.append("output:\n" + out.rstrip() if out.strip() else "output: (nothing printed)")
        if self.files:
            lines.append("files it saved: " + ", ".join("%s (%s)" % (n, _size(s)) for n, s in self.files[:30]) +
                         (" and %d more" % (len(self.files) - 30) if len(self.files) > 30 else ""))
        if self.images:
            lines.append("%d picture%s shown" % (len(self.images), "" if len(self.images) == 1 else "s"))
        have = [("%s %s" % (k, v)).strip() for k, v in self.available.items() if v is not None]
        missing = [k for k, v in self.available.items() if v is None]
        if have or missing:
            lines.append("in this Python: %s%s%s%s" % (
                ", ".join(have) or "nothing extra", "; not installed: %s" % ", ".join(missing) if missing else "",
                # Priya's curve_fit was a NameError: Kelvin's own fits need neither
                " (fit_run fits Kelvin's models, or an expression of your own, without them)"
                if {"scipy", "lmfit"} & set(missing) and self.status == "error" else "",
                # a figure without Matplotlib: Kelvin's own plot(), or plot_runs (journal style, markers, sizes)
                "" if "matplotlib" not in missing or self.status != "error" else
                " (plot(...) draws a figure without Matplotlib; plot_runs draws a run's for a paper)"))
        lines += self.notes
        return "\n".join(lines)


def _size(n: int) -> str:
    return "%d bytes" % n if n < 1024 else "%.1f kB" % (n / 1024) if n < 1024 ** 2 else "%.1f MB" % (n / 1024 ** 2)


def command(job: Path) -> List[str]:
    """How to start the runner: with Kelvin's own Python (the app runs scripts with --bridge, as library.py's
    helper)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--bridge", str(RUNNER), str(job)]
    # a venv's python.exe on Windows only starts the real one as a second process, which the job object forbids;
    # the runner gets this Kelvin's import path from the job instead
    python = getattr(sys, "_base_executable", "") or sys.executable
    return [python if Path(python).is_file() else sys.executable, "-E", "-s", "-u", str(RUNNER), str(job)]


def _scratch(base: Path) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for n in range(1, 1000):
        folder = base / (stamp if n == 1 else "%s-%d" % (stamp, n))
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            continue
    raise OSError("no free scratch folder in %s" % base)


def _contain(proc: subprocess.Popen, memory_mb: int) -> Tuple[Any, str]:
    """Windows: the process into a job object with a memory limit, no child processes, and killed with the job.
    (handle, '' or why not)."""
    if os.name != "nt":
        return None, ""
    try:
        import ctypes
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class Io(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOperationCount", "WriteOperationCount",
                                                         "OtherOperationCount", "ReadTransferCount",
                                                         "WriteTransferCount", "OtherTransferCount")]

        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None, "no job object (%d)" % ctypes.get_last_error()
        info = Extended()
        # process memory, one process only, killed when Kelvin lets go of the job
        info.BasicLimitInformation.LimitFlags = 0x100 | 0x8 | 0x2000
        info.BasicLimitInformation.ActiveProcessLimit = 1
        info.ProcessMemoryLimit = int(memory_mb) * 1024 * 1024
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)) or \
                not k32.AssignProcessToJobObject(job, int(proc._handle)):   # type: ignore[attr-defined]
            err = ctypes.get_last_error()
            k32.CloseHandle(job)
            return None, "the memory limit could not be set (%d)" % err
        return (k32, job), ""
    except Exception as e:   # no ctypes, an older Windows: the time limit still holds
        return None, "the memory limit could not be set (%s)" % e


def _limits(memory_mb: int) -> Optional[Callable[[], None]]:
    """POSIX: the child's memory and core-dump limits, set before it starts."""
    if os.name == "nt":
        return None

    def apply() -> None:
        try:
            import resource
            limit = int(memory_mb) * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        except (ImportError, ValueError, OSError):
            pass
    return apply


DRIVE_REMOTE = 4              # GetDriveTypeW: a network drive (a mapped one too)
FILE_PERSISTENT_ACLS = 0x8    # GetVolumeInformationW: the volume keeps access lists (NTFS, ReFS; not FAT, exFAT)


def _volume(folder: Any) -> Tuple[Optional[int], Optional[int]]:
    """Windows: the drive type of the volume a folder is on and its file system's flags; (None, None) where Windows
    doesn't say."""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        root = ctypes.create_unicode_buffer(1024)
        if not k32.GetVolumePathNameW(str(folder), root, 1024):
            return None, None
        kind = k32.GetDriveTypeW(root.value)
        flags = wintypes.DWORD()
        if not k32.GetVolumeInformationW(root.value, None, 0, None, None, ctypes.byref(flags), None, 0):
            return kind, None
        return kind, flags.value
    except Exception:
        return None, None


def low_problem(folder: Any) -> Optional[str]:
    """Why Windows' low integrity can't keep a folder writable for a lowered process, in words; None when it can. Over
    SMB Windows refuses every low-integrity write, the labelled folder's too, though the label is set and the process
    lowers itself (a review of 2026-11-15: a run whose scripts folder was on a share failed at its first write, with a
    bare PermissionError): a network share (a UNC path, a mapped drive, a link to one). And a drive that keeps no access
    lists (FAT, exFAT) takes no label at all."""
    if os.name != "nt":
        return "not Windows"
    text = str(folder)
    try:
        real = os.path.realpath(text)   # a link or a junction is where it leads: a folder linked to a share is on it
    except (OSError, ValueError):
        real = text
    for path in dict.fromkeys((text, real)):
        low = path.replace("/", "\\").lower()
        if low.startswith("\\\\?\\") and low[5:6] == ":":   # a long path on a drive: as the drive is
            low = low[4:]
        if low.startswith("\\\\"):                           # \\server\share, \\?\UNC\server\share
            return "%s is on a network share" % text
        kind, flags = _volume(path)
        if kind == DRIVE_REMOTE:
            return "%s is on a network drive" % text
        if flags is not None and not flags & FILE_PERSISTENT_ACLS:
            return "%s is on a drive that keeps no access lists (FAT, exFAT)" % text
    return None


def _label_low(folder: Path) -> Optional[str]:
    """The folder labelled Windows' low integrity level, its files and folders after it too: the one place a child at
    that level may write. None when done; else why not (not Windows, or the call failed), in words."""
    if os.name != "nt":
        return "not Windows"
    try:
        import ctypes
        from ctypes import wintypes
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
        advapi32.GetSecurityDescriptorSacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL),
                                                        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL)]
        advapi32.SetNamedSecurityInfoW.argtypes = [wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p,
                                                   ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        sd = ctypes.c_void_p()
        # a mandatory label: low, no write up, inherited by what is made inside
        if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW("S:(ML;OICI;NW;;;LW)", 1,
                                                                             ctypes.byref(sd), None):
            return "its label could not be made (%d)" % ctypes.get_last_error()
        try:
            sacl, present, defaulted = ctypes.c_void_p(), wintypes.BOOL(), wintypes.BOOL()
            if not advapi32.GetSecurityDescriptorSacl(sd, ctypes.byref(present), ctypes.byref(sacl),
                                                      ctypes.byref(defaulted)):
                return "its label could not be read (%d)" % ctypes.get_last_error()
            rc = advapi32.SetNamedSecurityInfoW(str(folder), 1, 0x10, None, None, None, sacl)   # a file, LABEL_
            return None if rc == 0 else "it could not be labelled (%d)" % rc                   # SECURITY_INFORMATION
        finally:
            kernel32.LocalFree(sd)
    except Exception as e:
        return "%s: %s" % (type(e).__name__, e)


def _as_read(run_dir: Path) -> Tuple[Dict[str, Dict[str, Any]], Optional[Dict[str, Any]]]:
    """What every other tool reads of a run beside its run.h5, for the code's run: the readings its measurement chain
    names (R_xx = lockin.X / gain / I, as datatools.chain_columns has them: {name: {from, factor, unit, source,
    value}}; run_python had none, and the division was redone by hand: Ngozi, F300), and its meta as rundata reads it,
    with what derived.h5 corrected since (redate's measured_at: run.meta kept the date the correction replaced). None:
    run.h5's own meta, read there."""
    from . import rundata
    from .chain import derived_readings
    try:
        rec = rundata.load(run_dir, with_rows=False)
    except Exception:   # a convenience: the run's own columns and meta are there without them
        return {}, None
    meta = rec.meta if isinstance(rec.meta, dict) else None   # (read from run.h5's JSON: JSON as it is)
    try:
        derive = derived_readings(rec.meta.get("chain"), rec.meta.get("setup"), (rec.snapshots or {}).get("start"),
                                  rec.columns.get("measures"))
    except Exception:
        return {}, meta
    return {d[1]: {"from": key, "factor": float(d[0]), "unit": d[2], "source": getattr(d, "source", "") or "",
                   "value": float(getattr(d, "value", 0.0) or 0.0)} for key, d in derive.items()}, meta


def run(code: str, runs: Dict[str, Path], base: Path, timeout_s: float = TIME_LIMIT,
        stopped: Optional[Callable[[], bool]] = None, memory_mb: int = MEMORY_MB) -> Outcome:
    """Run code with runs' data readable (run id -> its folder); its files go to a new folder in base."""
    from . import rundata
    from .envs import clean_environ
    t0 = time.monotonic()
    timeout = max(1.0, min(float(timeout_s or TIME_LIMIT), MAX_TIME))
    folder = _scratch(Path(base))
    out = Outcome("failed", 0.0, folder)
    if not str(code or "").strip():
        out.output = "no code given"
        return out
    (folder / "code.py").write_text(code, encoding="utf-8")
    out.code_sha256 = hashlib.sha256((folder / "code.py").read_bytes()).hexdigest()   # before anything runs
    given: Dict[str, Dict[str, Any]] = {}
    for run_id, run_dir in runs.items():
        run_dir = Path(run_dir)
        h5 = run_dir / rundata.RUN_FILE
        item: Dict[str, Any] = {"folder": str(run_dir)}
        if h5.exists() and rundata.have_h5() and not rundata.being_recorded(run_dir):
            item["h5"] = str(h5)
            if (run_dir / rundata.DERIVED).exists():   # the fits kept since (run.h5 never changes once kept)
                item["derived"] = str(run_dir / rundata.DERIVED)
            item["chain"], meta = _as_read(run_dir)   # (a snapshot's .npz has them already: export.Table)
            if meta is not None:
                item["meta"] = meta
        else:   # still being measured (or no h5py): a snapshot of its points, in the scratch folder
            from .export import write_npz
            (folder / "runs").mkdir(exist_ok=True)
            item["npz"] = str(write_npz(run_dir, path=folder / "runs" / (run_id + ".npz")))
            out.notes.append("%s is still being measured: the code read a snapshot of its points so far" % run_id)
        given[run_id] = item
    # the operating system's own restriction (Windows): the folder labelled low integrity, and the child lowered to
    # it, so nothing it runs, natively either, writes or deletes anywhere else; never on a share or a FAT drive, where
    # Windows refuses a low-integrity process every write, its own folder's too (low_problem)
    low = low_problem(folder) if os.name == "nt" else None
    low = low or _label_low(folder)
    job = {"code": str(folder / "code.py"), "scratch": str(folder), "runs": given, "path": list(sys.path),
           "result": str(folder / "result.json"), "low_integrity": low is None}
    if low is not None and os.name == "nt":
        out.notes.append("note: Windows' restriction couldn't be set on its folder (%s): the audit hook alone "
                         "guards what it writes" % low)
    (folder / "job.json").write_text(json.dumps(job), encoding="utf-8")
    env = clean_environ()
    for k in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONINSPECT"):
        env.pop(k, None)
    env.update({"MPLBACKEND": "Agg", "MPLCONFIGDIR": str(folder / ".matplotlib"), "PYTHONIOENCODING": "utf-8",
                "PYTHONDONTWRITEBYTECODE": "1", "TEMP": str(folder), "TMP": str(folder)})   # its own folder only
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    try:
        proc = subprocess.Popen(command(folder / "job.json"), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, cwd=str(folder), env=env, creationflags=flags,
                                preexec_fn=_limits(memory_mb))
    except OSError as e:
        out.output = "could not start Python: %s" % e
        return out
    job_handle, why = _contain(proc, memory_mb)
    if why:
        out.notes.append("note: %s; the time limit still holds" % why)
    kept = bytearray()
    tail = bytearray()

    def read() -> None:
        assert proc.stdout is not None
        for chunk in iter(lambda: proc.stdout.read1(65536) if hasattr(proc.stdout, "read1") else  # type: ignore
                          proc.stdout.read(65536), b""):
            if len(kept) < KEEP_OUTPUT:
                kept.extend(chunk[:KEEP_OUTPUT - len(kept)])
            tail.extend(chunk)
            del tail[:-SHOWN * 4]
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        assert proc.stdin is not None
        proc.stdin.write(b"go\n")   # the code runs only now, inside the job object
        proc.stdin.close()
    except OSError:
        pass
    status = None
    while proc.poll() is None:
        if time.monotonic() - t0 > timeout:
            status = "timeout"
        elif stopped is not None and stopped():
            status = "stopped"
        if status:
            proc.kill()
            break
        time.sleep(0.05)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    reader.join(timeout=5)
    if job_handle is not None:
        k32, job = job_handle
        k32.CloseHandle(job)
    out.seconds = time.monotonic() - t0
    text = bytes(kept).decode("utf-8", "replace")
    if len(tail) > 0 and len(kept) >= KEEP_OUTPUT:
        text += "\n… (more output, %s kept) …\n" % _size(KEEP_OUTPUT) + bytes(tail).decode("utf-8", "replace")
    out.output = text
    try:
        result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result = {}
    out.available = result.get("available") or {}
    restricted = result.get("restricted")
    if restricted and restricted not in ("not asked", "not Windows: the audit hook alone"):
        out.notes.append("note: Windows' restriction couldn't be applied to it (%s): the audit hook alone guarded "
                         "what it wrote" % restricted)
    if status:
        out.status = status
        out.output += "\n(stopped after %.1f s%s)" % (out.seconds, ": the time limit is %g s" % timeout
                                                     if status == "timeout" else "")
    elif result.get("status") in ("ok", "error"):
        out.status = result["status"]
    else:
        out.status = "error"
        if proc.returncode not in (0, None):
            out.output += "\n(Python ended with code %s%s)" % (proc.returncode, ": out of memory?" if os.name == "nt"
                                                               and proc.returncode in (-1073741801, 3221225495)
                                                               else "")
    _collect(folder, out, t0)
    return out


def _collect(folder: Path, out: Outcome, since: float) -> None:
    """The files the code left in its folder, and its pictures (PNG) to show."""
    files: List[Tuple[Path, int]] = []
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if not p.is_file() or rel.parts[0] in (".matplotlib", "runs") or str(rel) in INTERNAL:
            continue
        files.append((p, p.stat().st_size))
    out.files = [(str(p.relative_to(folder)).replace("\\", "/"), s) for p, s in files]
    total = 0
    for p, s in sorted(files, key=lambda f: f[0].stat().st_mtime):
        if p.suffix.lower() != ".png" or len(out.images) >= MAX_IMAGES or total + s > MAX_IMAGE_BYTES:
            continue
        data = p.read_bytes()
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            out.images.append(data)
            total += s
