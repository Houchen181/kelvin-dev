"""A lab's own scripts, run as they are, with every instrument command through Kelvin's safety gate.

Many labs run their instruments from their own Python scripts and notebooks. Kelvin runs one from the lab's scripts
folders (those a person named in Settings, Set up or the first start) in the lab's own Python, with its stand-in for
the lab's instruments loaded first (data/scriptshim/kelvin_shim.py): pyvisa, pyserial or a socket to a lab
instrument reaches Kelvin instead of the instrument, and Kelvin passes each command through the safety gate on its
own connection, as if the agent had sent it. So a script gets what a plan gets:

    before   the script is read, never run (scripts.py): the lab instruments it opens and the drive values it uses
             become one approval by a person, like a plan's; what Kelvin can't check is said there (an instrument not
             in the lab, the Prologix adapter lab instruments are behind, a maker's library that reaches instruments
             past the gate). In auto mode it runs without asking as a plan does, what reading it ahead found standing
             in for the dry run a script can't have: every drive it sets low-risk, and nothing in it that reaches past
             the gate (auto_cover). A script Kelvin wrote says so on its card, with its code (kelvin_wrote).
    while    measurements and settings run; drives are checked against the limits, ramped and watched; a change
             beyond what was approved asks the person, and one beyond the limits is refused. A refusal or a person's
             stop ends the script (its own finally: still runs, through the gate); one that does not end is ended.
    after    a stopped or failed run sends every drive the script touched back to safe (or holds it, where the lab
             says so). The readings the script took are the run's rows (run.h5), so they plot, analyse and report like
             a plan's, kept with the script as it ran, its output, every command and the files it wrote.

Kelvin's own process: only the gate talks to the instruments; the script's process never opens a lab instrument.
"""
from __future__ import annotations

import ast
import base64
import difflib
import hashlib
import hmac
import json
import keyword
import math
import os
import re
import secrets
import selectors
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import contextlib
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

from . import experiment, prologix
from . import scripts as lab_scripts
from .adapters import long_calls, resource_name, stoppable, timed_out
from .units import range_text
from .eventlog import RunStore
from .gate import PACE, SAFE, ApprovalRequest, Approver, SafetyGate, _dur
from .labconfig import Allowed
from .scpi import is_query, split_compound

SHIM_DIR = Path(__file__).parent / "data" / "scriptshim"
SHIM = SHIM_DIR / "kelvin_shim.py"
# what Kelvin's stand-in has loaded before a script runs, besides the standard library: no package of the lab's may
# be called so, to run as python -m runs it
SHIM_LOADS = ("pyvisa", "serial", "kelvin", "kelvin_shim", "kelvin_api", "sitecustomize")
RUNNABLE = (".py", ".ipynb")
# makers' libraries that reach instruments through their own protocols or DLLs, past the gate: named in the run's
# approval, or, loaded on the way, let through with the run and said in the chat (Kelvin's built-in drivers use some of
# these too, on its own connections)
OPAQUE = ("zhinst", "nidaqmx", "PyDAQmx", "MultiPyVu", "pylablib", "seabreeze", "pypylon", "clr", "pythonnet",
          "thorlabs_apt", "pyximc", "instrumental", "qick", "picosdk", "pyAndorSDK2", "pyAndorSDK3", "andor3",
          "pymmcore", "spcm", "pyspcm", "TimeTagger", "pulsestreamer", "spinapi", "harvesters", "pyueye", "pyvcam",
          "pyftdi", "ftd2xx", "usb", "hid", "pymodbus", "minimalmodbus", "pylibftdi",
          "zmq")   # pyzmq: a ZeroMQ instrument (zmq://, an IDQ Time Controller) from C, which the fence never sees
STOPS = ("refused", "declined", "tripped", "stopped", "timeout")   # gate results that end a script's run
GRACE_S = 10.0       # after a stop, how long the script may go without a change (or, its main script ended, take to
                     # end its process) before Kelvin ends it
MAX_GRACE_S = 120.0  # and how long its own clean-up may take at most
END_WAIT_S = 30.0    # how long its process may take to go once Kelvin ended it, before Kelvin cleans up without it
# a query the instrument answers in a character once it has finished (*OPC?): a script that waits longer for it than
# Kelvin's connection would is answered through adapters' query_waiting, a second at a time, so a person's Stop ends
# the wait at once. Only this one: a longer reply, read a second at a time, could be cut where a second ends
LONG_WAIT = re.compile(r"^\s*\*OPC\?\s*$", re.I)
PROBE_S = 30.0
PROBE_KEEP_S = 600.0
OUTPUT_TAIL = 12     # lines of the script's output in the answer
REHEARSE_S = 60.0    # real seconds a rehearsal may take before Kelvin presses Stop on it
# what reaches past the simulated lab, so a rehearsal (which nobody approves) never runs code that uses it: native
# libraries, programs, COM and .NET, the registry, USB. The script's process refuses them too, as it rehearses
# (kelvin_shim._fence); this says so in words before anything runs. webbrowser starts a program too (antigravity
# imports it): where no browser can start (a headless Linux) its call did nothing, so only reading it says so everywhere
PAST_THE_LAB = ("ctypes", "_ctypes", "cffi", "_cffi_backend", "subprocess", "multiprocessing", "_winapi",
                "_posixsubprocess", "pty", "winreg", "win32com", "win32api", "win32process", "win32file", "win32event",
                "win32service", "pythoncom", "pywintypes", "comtypes", "clr", "pythonnet", "usb", "libusb_package",
                "libusb1", "hid", "ftd2xx", "pyftdi", "pylibftdi", "webbrowser", "antigravity")
PROGRAMS = ("system", "popen", "startfile", "posix_spawn", "posix_spawnp", "fork", "forkpty", "kill", "killpg")
# what else a script reaches past the gate, which reading it for the lab's addresses misses, for auto mode, which runs a
# script nobody looked at (auto_cover: _unread_reach): the network's clients (an instrument's web page or REST interface,
# a server that drives one), device files a script opens itself (a serial port, a USB instrument's usbtmc, a GPIO pin),
# and code a script puts together as it runs, which nobody can read ahead
NETWORK = ("requests", "urllib3", "httpx", "aiohttp", "websocket", "websockets", "paramiko", "telnetlib", "ftplib",
           "smtplib", "socketserver", "asyncssh", "paho", "zmq", "grpc", "pycurl", "httplib2", "vxi11",
           "urllib.request", "http.client", "http.server", "xmlrpc.client", "xmlrpc.server")
_DEVICE = re.compile(r"^(?:/dev/(?!(?:null|zero|u?random|full|stdin|stdout|stderr|tty)$|(?:fd|shm|pts)/)\S+|/sys/\S+|"
                     r"(?:\\\\|//)[.?][\\/](?![A-Za-z]:[\\/]|UNC[\\/])\S+|(?:COM[1-9][0-9]*|LPT[1-9]):?)$", re.I)
BUILT = ("exec", "eval", "compile", "__import__", "import_module")
# Python's builtins by name: getattr(builtins, "__imp" + "ort__") imported what reading the script never saw (Alex,
# F256), so it counts as code put together as it runs
BUILTINS_REACH = ("it reaches Python's builtins by name (builtins), through which it can import or run what Kelvin "
                  "can't read ahead")
_PLACE = re.compile(r"\{([^{}]*)\}")
# a script named as python -m names a module: "-m nvpulse", "python -m nvpulse.cli" (its arguments go in args)
_DASH_M = re.compile(r"^\s*(?:(?:python[\w.]*|py)(?:\.exe)?\s+(?:-[\d.]+\s+)?)?-m\s+(\S+)\s*$", re.I)
MAX_PACKAGE = 300   # a package's .py files read ahead, at most
MAX_PINNED = 2000   # the files of what a script imports beside it that a queue's approval pins by sha256, at most
UNPINNED = "\0unpinned"   # script_hashes' key when there were more (no file is called so): then nothing covers its run


@contextlib.contextmanager
def _held(inst: Any, lock: Any) -> Iterator[None]:
    """An instrument's connection, taken for one of the script's own exchanges with it: waited for as long as the
    exchange that has it takes (each call into its driver is bounded: adapters.Courier), but never past a person's
    Stop (Instrument._wait_for). The script's requests are served on one thread: a wait with no end there kept its Stop
    from being seen at all."""
    wait = getattr(inst, "_wait_for", None)
    if wait is None or not hasattr(lock, "_is_owned"):
        with lock:
            yield
        return
    wait(lock)
    try:
        yield
    finally:
        lock.release()


class ScriptError(ValueError):
    """Why a script can't run (said before anything runs)."""


# ------------------------------------------------------------------ which script, and as what text

def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


# how a person adds one of the lab's scripts folders, in the app's words: a runtime says it as its Kelvin adds one in
# their place (LabRuntime._no_folder: kelvin-mcp has no Settings)
SCRIPTS_ADDED = ("a person adds one in Settings (Instruments → Your lab's scripts → Add folder…) or Set up, or "
                 "add_scripts_folder asks a person for one on a card")
NO_FOLDER = ("this lab has no scripts folder: %s; Kelvin runs only the scripts in them, or those they import in the "
             "Runs panel" % SCRIPTS_ADDED)


def _identifier(name: str) -> bool:
    return name.isidentifier() and not keyword.iskeyword(name)


def _dotted(name: str) -> bool:
    """A module's name as python -m takes one: nvpulse, nvpulse.cli."""
    return bool(name) and all(_identifier(part) for part in name.split("."))


def module_name(text: Any) -> Optional[str]:
    """The module a script's name asks for as python -m names one ("-m nvpulse", "python -m nvpulse.cli"), or None."""
    m = _DASH_M.match(str(text or ""))
    return m.group(1) if m and _dotted(m.group(1)) else None


def shown(module: str) -> str:
    """A module as python -m names it: a package's __main__ by the package (nvpulse.__main__ is nvpulse)."""
    return module[:-len(".__main__")] if module.endswith(".__main__") else module


def locate(path: str, folders: Sequence[Any], chosen: Sequence[Any] = (), missing: bool = False) -> Path:
    """The script to run: inside one of the lab's scripts folders (a person named them), or one of the files a person
    imported into their library (chosen: each one a person picked, in the Runs panel), never elsewhere. A path in the
    folders names one script (the same path in two of them: say which); a bare file name may be in a sub-folder, if it
    is there once, or name an imported file. A package's folder names its __main__.py, which python -m runs; so does
    "-m nvpulse", and a name that is no file's (nvpulse, nvpulse.cli) is looked for as python -m looks for a module
    (locate_module). missing: its path in full may name a file that is gone, in a folder that is still there (an
    earlier run's copy of it runs there, as it ran then)."""
    asked = module_name(path)
    if asked is not None:
        return locate_module(asked, folders)[0]
    if re.match(r"^\s*(?:(?:python[\w.]*|py)(?:\.exe)?\s+(?:-[\d.]+\s+)?)?-m\s", str(path or ""), re.I):
        raise ScriptError("%s: name the module alone (-m nvpulse, or module: nvpulse) and give its arguments in "
                          "args" % path)
    roots = [Path(f).expanduser().resolve() for f in folders if f]
    picked: Dict[str, Path] = {}
    for c in chosen:
        if c:
            p = Path(str(c)).expanduser().resolve()
            picked[os.path.normcase(str(p))] = p
    if not roots and not picked:
        raise ScriptError(NO_FOLDER)
    where = ", ".join(str(r) for r in roots) or "none named"
    noun = "scripts folder" if len(roots) == 1 else "scripts folders"
    p = Path(str(path).strip().strip('"')).expanduser()
    tries = [p] if p.is_absolute() else [r / p for r in roots]
    found: List[Path] = []
    for t in tries:
        t = t.resolve()
        if t.is_dir() and (t / "__main__.py").is_file():   # a package: python -m runs its __main__.py
            t = (t / "__main__.py").resolve()
        here = t.is_file() or (missing and p.is_absolute() and not t.exists() and t.parent.is_dir())
        if here and (any(_inside(t, r) for r in roots) or os.path.normcase(str(t)) in picked) and t not in found:
            found.append(t)
    if len(found) == 1:
        return _runnable(found[0])
    if found:
        raise ScriptError("there are several %s in the %s: %s; say which" % (p, noun, ", ".join(map(str, found))))
    folder = next((t.resolve() for t in tries if t.is_dir() and any(_inside(t.resolve(), r) for r in roots)), None)
    if folder is not None:
        raise ScriptError("%s is a folder: name a script in it, or a package with a __main__.py (python -m runs that)"
                          % folder)
    if p.is_absolute():
        if p.exists():
            raise ScriptError("%s is outside the lab's %s (%s): Kelvin runs only the scripts a person put there, or "
                              "imported in the Runs panel" % (p, noun, where))
        raise ScriptError("%s does not exist" % p)
    if len(p.parts) == 1:
        # by its name: each file once, and only one inside the folders with its links followed (a link or a junction
        # out of them leads nowhere, as a path through one does)
        hits: List[Tuple[Optional[Path], Path]] = []
        seen: Set[str] = set()
        look = _Look("a script called %s" % p.name)
        for r in roots:
            for h in _named(r, p.name, look=look):
                real = h.resolve()
                if os.path.normcase(str(real)) not in seen and any(_inside(real, x) for x in roots):
                    seen.add(os.path.normcase(str(real)))
                    hits.append((r, h))
        hits += [(None, c) for k, c in picked.items() if c.name.lower() == p.name.lower() and c.is_file()
                 and k not in seen]
        if len(hits) == 1:
            return _runnable(hits[0][1].resolve())
        if hits:   # each by its path in its folder, or in full when there are several folders
            raise ScriptError("there are several %s in the %s%s: %s; say which" % (
                p.name, noun, " and the scripts imported" if any(r is None for r, _ in hits) else "",
                ", ".join(str(h.relative_to(r)) if r is not None and len(roots) == 1 else str(h) for r, h in hits)))
    name = str(path).strip().strip('"')
    if roots and _dotted(name) and p.suffix.lower() not in RUNNABLE:   # no file's name: a module's, as python -m has it
        modules = _find_modules(name.split("."), roots)
        if modules:
            return locate_module(name, roots)[0]
    # an imported script by its name without .py (iv_gate for iv_gate.py), once nothing in the folders is it; else the
    # answer names what was imported: "no script iv_gate ... (none named)" said nothing of the iv_gate.py imported
    # (Alex, 2026-12-22)
    same = [c for c in picked.values() if len(p.parts) == 1 and p.suffix.lower() not in RUNNABLE
            and c.stem.lower() == p.name.lower() and c.is_file()]
    if len(same) == 1:
        return _runnable(same[0])
    if same:
        raise ScriptError("there are several %s among the scripts imported: %s; say which"
                          % (p.name, ", ".join(str(c) for c in same)))
    imported = sorted(c.name for c in picked.values())
    told = "; imported in the Runs pane: %s%s (give the name with .py, or the full path)" % (
        ", ".join(imported[:8]), " and %d more" % (len(imported) - 8) if len(imported) > 8 else "") if imported else ""
    if roots and _dotted(name) and p.suffix.lower() not in RUNNABLE:
        raise ScriptError("no script %s in the lab's %s (%s), nor a package or module of that name%s"
                          % (path, noun, where, told))
    raise ScriptError("no script %s in the lab's %s (%s)%s" % (path, noun, where, told))


# a look through the lab's scripts folders for a script or a module by its name: this long, and this many folders, at
# most. On a network share each folder is a round trip: a look with no end once held the lab (a queue's start looked
# nine times) and the portal's view of the sequence, and a Stop didn't end it
WALK_S = 15.0
WALK_DIRS = 20000
FILES_LOOK_S = 5.0   # a run's look at the files in its folder (what it wrote), before and after: this long at most
_SKIP_LOWER = {d.lower() for d in lab_scripts.SKIP_DIRS}


class _Look:
    """One look's budget (WALK_S, WALK_DIRS), shared by the folders it goes through."""

    def __init__(self, what: str):
        self.what, self.end, self.dirs = what, time.monotonic() + WALK_S, 0


def _walk(root: Path, look: _Look) -> Iterator[Tuple[Path, List[str], List[str]]]:
    """os.walk of root for a look by name: Python environments (a conda env's conda-meta, a venv's pyvenv.cfg), caches,
    hidden folders and links left out, whatever the case of their letters; ScriptError past the look's budget rather
    than a walk of minutes with the lab held."""
    isjunction = getattr(os.path, "isjunction", None)
    for dirpath, dirnames, filenames in os.walk(root):
        look.dirs += 1
        if look.dirs > WALK_DIRS or time.monotonic() > look.end:
            raise ScriptError("looking for %s went through %d folders of the lab's scripts folders in %d s without "
                              "finishing: give its path in the scripts folder (folder/name.py), or keep fewer folders "
                              "there" % (look.what, look.dirs - 1, round(WALK_S)))
        here = Path(dirpath)
        dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_LOWER and not d.startswith(".")
                       and not (here / d / "pyvenv.cfg").is_file() and not (here / d / "conda-meta").is_dir()
                       and not (isjunction is not None and isjunction(str(here / d)))]
        yield here, dirnames, filenames


def _named(root: Path, name: str, most: int = 6, look: Optional[_Look] = None) -> List[Path]:
    """Files called `name` under root (environments, caches and hidden folders left out)."""
    look = look or _Look("a script called %s" % name)
    out: List[Path] = []
    for here, dirnames, filenames in _walk(root, look):
        if name in filenames:
            out.append(here / name)
            if len(out) >= most:
                break
    return out


def _runnable(path: Path) -> Path:
    if path.suffix.lower() == ".m":
        raise ScriptError("%s is a MATLAB script: Kelvin runs Python scripts and notebooks. survey_scripts reads it, "
                          "and its measurement can become a recipe" % path.name)
    if path.suffix.lower() == ".vi":
        raise ScriptError("%s is a LabVIEW VI: Kelvin doesn't run it, it translates it into one of the lab's "
                          "experiments (Import a script or VI… in Runs → Schedule, or translate_vi in a chat)" % path.name)
    if path.suffix.lower() not in RUNNABLE:
        raise ScriptError("%s is not a Python script or notebook (.py, .ipynb)" % path.name)
    return path


# ------------------------------------------------------------------ a package's modules, as python -m runs them

def _module_in(home: Path, parts: List[str]) -> Optional[Path]:
    """The file python -m runs for a module's name (its parts) from home, as Python finds it: a package's __main__.py
    (a package with an __init__.py before a module of its name, a module before a folder without one), else the
    module's own .py; None: not there, or a package with no __main__.py (python -m can't run that either)."""
    folder = home.joinpath(*parts[:-1])
    if not folder.is_dir():
        return None
    package, module = folder / parts[-1], folder / (parts[-1] + ".py")
    if (package / "__init__.py").is_file():
        return package / "__main__.py" if (package / "__main__.py").is_file() else None
    if module.is_file():
        return module
    if (package / "__main__.py").is_file():
        return package / "__main__.py"
    return None


def _holding(root: Path, parts: List[str], look: Optional[_Look] = None) -> Iterator[Path]:
    """The sub-folders of root from which python -m finds this module (environments, caches and hidden folders left
    out), each as the walk comes to it (_walk: bounded)."""
    look = look or _Look("the module %s" % ".".join(parts))
    for here, dirnames, filenames in _walk(root, look):
        if here != root and (parts[0] in dirnames or parts[0] + ".py" in filenames) and \
                _module_in(here, parts) is not None:
            yield here


_KEPT = threading.local()   # a module's places, as one piece of work found them (lookups_kept)


@contextlib.contextmanager
def lookups_kept() -> Iterator[None]:
    """Within this (one piece of work on this thread: a queue's start, an item's add, a script's reading), a module's
    places are looked for once: a queue's start looked through the scripts folders nine times for one module. Each new
    piece of work looks afresh, so a second copy put there since is never missed."""
    outer = getattr(_KEPT, "found", None)
    if outer is None:
        _KEPT.found = {}
    try:
        yield
    finally:
        if outer is None:
            _KEPT.found = None


def _find_modules(parts: List[str], roots: Sequence[Path], most: int = 6) -> List[Tuple[Path, Path]]:
    """Where python -m finds a module, in the lab's scripts folders: (its file, the folder it runs from), from the top
    of a folder, else from the sub-folders of theirs that hold it (all of them looked at, so a second copy is never
    missed; at most `most` named); each file once, and only one inside the folders with its links followed. Once per
    piece of work (lookups_kept); the look is bounded (_walk)."""
    found = getattr(_KEPT, "found", None)
    key = (tuple(parts), tuple(os.path.normcase(str(r)) for r in roots), most)
    if found is not None and key in found:
        return list(found[key])
    hits = _find_modules_now(parts, roots, most)
    if found is not None:
        found[key] = list(hits)
    return hits


def _find_modules_now(parts: List[str], roots: Sequence[Path], most: int) -> List[Tuple[Path, Path]]:
    hits: List[Tuple[Path, Path]] = []
    seen: Set[str] = set()
    look = _Look("the module %s" % ".".join(parts))
    for homes in (lambda: iter(roots), lambda: (h for r in roots for h in _holding(r, parts, look))):
        for home in homes():   # the sub-folders are walked only when no folder has it at its top
            found = _module_in(home, parts)
            real = found.resolve() if found is not None else None
            if real is not None and os.path.normcase(str(real)) not in seen and any(_inside(real, r) for r in roots):
                seen.add(os.path.normcase(str(real)))
                hits.append((real, home.resolve()))
                if len(hits) >= most:
                    return hits
        if hits:
            break
    return hits


def locate_module(name: str, folders: Sequence[Any]) -> Tuple[Path, str, Path]:
    """What python -m <name> runs, in the lab's scripts folders, found as python -m finds it from the folder that holds
    its top package (a scripts folder, else the one sub-folder of theirs that has it): (its file, the module that file
    runs as, that folder). nvpulse is nvpulse/__main__.py (a package's) or nvpulse.py; nvpulse.cli is
    nvpulse/cli/__main__.py or nvpulse/cli.py. Never a module installed in a Python: only the lab's own code runs, and
    it runs in the folders (one that is the package itself is said: python -m runs from above it)."""
    if not _dotted(name):
        raise ScriptError("%s is not a module's name as python -m takes one (such as nvpulse, or nvpulse.cli)" % name)
    roots = [Path(f).expanduser().resolve() for f in folders if f]
    if not roots:
        raise ScriptError(NO_FOLDER)
    noun = "scripts folder" if len(roots) == 1 else "scripts folders"
    parts = name.split(".")
    hits = _find_modules(parts, roots)
    if len(hits) > 1:
        raise ScriptError("there are several modules %s in the lab's %s: %s; give the path of the one to run" % (
            name, noun, ", ".join(str(f) for f, _ in hits)))
    if not hits:
        itself = next((r for r in roots if r.name == parts[0] and _module_in(r.parent, parts) is not None), None)
        if itself is not None:
            raise ScriptError(_ABOVE % (name, itself, itself.parent))
        raise ScriptError("no module %s in the lab's %s (%s), as python -m would find it from one of them: a package "
                          "%s with a __main__.py, or %s.py. Kelvin runs only the lab's own code there, not a module "
                          "installed in a Python" % (name, noun, ", ".join(map(str, roots)), name.replace(".", "/"),
                                                     name.replace(".", "/")))
    file, home = hits[0]
    module = name + ".__main__" if file.name == "__main__.py" and not name.endswith("__main__") else name
    return _runnable(file), module, home


# python -m runs a package from the folder above it, which must be one of the lab's scripts folders too
_ABOVE = ("%s's package is the scripts folder %s itself: python -m runs it from the folder above, %s, which is not one "
          "of the lab's scripts folders, and Kelvin runs nothing from outside them. As one of them, that folder runs "
          "it: " + SCRIPTS_ADDED.replace("%", "%%"))


def package_asked(path: Any, folders: Sequence[Any]) -> Optional[Tuple[Path, str, Path]]:
    """A script named by its package, as python -m names one: a package's folder (by its path in a scripts folder, or
    in full: python -m <its name> from the folder above it), or a module's name that no file has (nvpulse,
    nvpulse.cli: locate_module). (its file, the module it runs as, the folder it runs from); None: a script's path, or
    nothing there (locate says what). It runs as python -m runs it whatever it imports: that is how it was named."""
    text = str(path or "").strip().strip('"')
    roots = [Path(f).expanduser().resolve() for f in folders if f]
    if not text or not roots or module_name(text) is not None:
        return None
    p = Path(text).expanduser()
    if p.suffix.lower() in RUNNABLE:
        return None
    tries = [p] if p.is_absolute() else [r / p for r in roots]
    found = list(dict.fromkeys(t.resolve() for t in tries if t.is_dir() and (t / "__main__.py").is_file()))
    if len(found) > 1:
        return None   # in two folders: locate says which
    if found:
        folder = found[0]
        main = (folder / "__main__.py").resolve()
        if not _identifier(folder.name) or not any(_inside(main, r) for r in roots):
            return None   # no name python -m takes, or outside the folders: locate says what
        if not any(_inside(folder.parent, r) for r in roots):
            raise ScriptError(_ABOVE % (folder.name, folder, folder.parent))
        return _runnable(main), folder.name + ".__main__", folder.parent
    if _dotted(text) and _find_modules(text.split("."), roots):
        return locate_module(text, roots)
    return None


def package_name(path: Path) -> str:
    """The module a file in a package is, as python -m names it from the folder above its top package (its folders
    with an __init__.py; a __main__.py's own folder needs none), or "": in no package."""
    parts, folder = [path.stem], path.parent
    while _identifier(folder.name) and ((folder / "__init__.py").is_file() or
                                        (path.name == "__main__.py" and folder == path.parent)):
        parts.insert(0, folder.name)
        folder = folder.parent
    return shown(".".join(parts)) if len(parts) > 1 and (_identifier(path.stem) or path.name == "__main__.py") else ""


def _code_imports(tree: ast.AST, functions: bool = True) -> Iterator[Tuple[Any, bool]]:
    """Each import statement in a module, with whether it is inside a function (which may never run; a class's body
    runs as the module loads). functions=False: those inside functions left out."""
    todo: List[Tuple[ast.AST, bool]] = [(tree, False)]
    while todo:
        node, inside = todo.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.Import, ast.ImportFrom)):
                yield child, inside
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                if functions:
                    todo.append((child, True))
            else:
                todo.append((child, inside))


_HOW_IT_RUNS = {"__name__", "__package__", "__spec__"}


def _both_ways(tree: ast.AST) -> Set[int]:
    """The relative imports (their ids) that a script written to run as a file too has a way around: in one branch of
    an if on how it runs (__name__, __package__, __spec__), or in one part of a try (its body, or a handler, whatever it
    catches), where another branch or part imports by name instead (if __package__: from . import helpers / else:
    import helpers; try: from . import helpers / except Exception: import helpers; and the other way round)."""
    out: Set[int] = set()
    tries = tuple(t for t in (getattr(ast, "Try", None), getattr(ast, "TryStar", None)) if t is not None)
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and {n.id for n in ast.walk(node.test) if isinstance(n, ast.Name)} & _HOW_IT_RUNS:
            parts = [node.body, node.orelse]
        elif isinstance(node, tries):
            parts = [node.body + node.orelse] + [h.body for h in node.handlers]
        else:
            continue
        found = [[n for stmt in part for n in ast.walk(stmt) if isinstance(n, (ast.Import, ast.ImportFrom))]
                 for part in parts]
        for k, here in enumerate(found):
            if any(not getattr(n, "level", 0) for j, there in enumerate(found) if j != k for n in there):
                out.update(id(n) for n in here if getattr(n, "level", 0))
    return out


def _relative_depth(tree: ast.AST, functions: bool) -> int:
    """How far up its package a module's relative imports reach as it runs (from . import x: 1, from .. import y: 2;
    0: it has none): those it goes on without (a try whose except names a failed import, if TYPE_CHECKING:, a branch on
    how it runs whose other branch imports by name: _both_ways) left out, and those inside functions too unless
    functions."""
    skip = _optional(tree) | _both_ways(tree)
    return max([n.level for n, _ in _code_imports(tree, functions)
                if isinstance(n, ast.ImportFrom) and n.level and id(n) not in skip] or [0])


def module_of(path: Path, source: str, roots: Sequence[Any] = ()) -> Tuple[str, Path]:
    """How a script runs: ("", its own folder) as a file, as python script.py runs it, which is how every script ran
    before; or (the module it is, the folder above its top package) as python -m runs it, only when it can't run as a
    file: a package's module whose relative imports run as it loads (from .cli.main import main), or a package's
    __main__.py with one anywhere. Its package is the folders above it with an __init__.py (a __main__.py's own folder
    needs none), within the lab's scripts folder it is in, never the folder itself: python -m runs from inside the
    folders. ScriptError: it needs its package, and its package is the scripts folder itself (_ABOVE)."""
    main = path.name == "__main__.py"
    if path.suffix.lower() != ".py" or not (main or _identifier(path.stem)):
        return "", path.parent
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return "", path.parent
    need = _relative_depth(tree, functions=main)
    if not need:   # nothing of its package as it runs: a file, as before (a fallback import guarded by a try too)
        return "", path.parent
    resolved = [Path(r).expanduser().resolve() for r in roots if r]
    root = min((r for r in resolved if _inside(path, r)), key=lambda r: len(r.parts), default=None)   # the outermost

    def level(folder: Path) -> bool:   # a package python -m can import
        return _identifier(folder.name) and ((folder / "__init__.py").is_file() or (main and folder == path.parent))
    parts, folder = [path.stem], path.parent
    while folder != root and level(folder):
        parts.insert(0, folder.name)
        folder = folder.parent
    if len(parts) - 1 < need and root is not None and folder == root and level(root):
        raise ScriptError(_ABOVE % (".".join([root.name] + parts) if len(parts) > 1 else path.name, root,
                                    root.parent))
    if len(parts) == 1:   # in no package: as a file (its relative import fails as it would anywhere)
        return "", path.parent
    return ".".join(parts), folder


# what a package's own folders may hold that is no part of it
_NOT_PACKAGE = {"__pycache__", "site-packages", "dist-packages", "node_modules"}


def package_files(top: Path, most: int = MAX_PACKAGE) -> Tuple[List[Path], bool]:
    """A package's .py files, its sub-packages' too, whatever their folders are called (a sub-package lib is code
    too): caches, hidden folders and Python environments left out. (at most `most` of them, whether there were more)."""
    out: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(top):
        here = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in _NOT_PACKAGE and not d.startswith(".")
                             and not (here / d / "pyvenv.cfg").is_file() and not (here / d / "conda-meta").is_dir())
        for f in sorted(filenames):
            if f.lower().endswith(".py"):
                if len(out) >= most:
                    return out, True
                out.append(here / f)
    return out, False


def _short_hash(path: Path) -> str:
    """A file's short sha256 (its size and time, over 4 MB). OSError: it can't be read."""
    st = path.stat()
    if st.st_size > 4 * 2 ** 20:
        return "%d bytes, %d" % (st.st_size, st.st_mtime_ns)
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def beside(script: Path, most: int = 200, package: Optional[Path] = None) -> Dict[str, str]:
    """The Python files beside a script, which it may import (its folder comes first on sys.path): each of its
    folder's own .py, .pyw, .pyc and .pyd files, with a short sha256 of its bytes (its size and time, over 4 MB), so
    a card can say which of them changed since the script's last run. package: the top package of a module that runs as
    python -m runs it: its other .py files instead, by their paths from the folder above it (nvpulse/cli/main.py)."""
    out: Dict[str, str] = {}
    if package is not None:
        for f in package_files(package)[0]:
            if len(out) >= most:
                break
            if os.path.normcase(str(f)) == os.path.normcase(str(script)):
                continue
            try:
                out[f.relative_to(package.parent).as_posix()] = _short_hash(f)
            except (OSError, ValueError):
                continue
        return out
    try:
        found = sorted(os.scandir(script.parent), key=lambda e: e.name.lower())
    except OSError:
        return out
    for e in found:
        if len(out) >= most:
            break
        if e.name.lower() == script.name.lower() or Path(e.name).suffix.lower() not in (".py", ".pyw", ".pyc", ".pyd"):
            continue
        try:
            if not e.is_file():
                continue
            out[e.name] = _short_hash(Path(e.path))
        except OSError:
            continue
    return out


def fingerprint(text: str) -> str:
    """The sha256 of a script's text however its lines end (script.py is written with this computer's line ends): a
    run keeps it of the text it ran, and that text runs again only while it still matches."""
    return hashlib.sha256(text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")).hexdigest()


def script_hashes(prep: "Prepared") -> Dict[str, str]:
    """The SHA-256 of what a run of this script runs, each file by name: "" its own text as it was read for this run
    (fingerprint: the file's, a notebook's code, a version's run's text; what a card showed is what is hashed), and
    each of the lab's modules it imports beside it, followed all the way (local_imports; a package's module: every
    file of its package; one of Kelvin's own: each module its card shows), by its path from the script's folder, its
    bytes. A queue's approval names them, and a run under it goes ahead only while each is the same (the owner's
    decision, 2026-12-23: a script approved for the night by its exact file). A file that can't be read is
    "unreadable"; more files than MAX_PINNED: UNPINNED says so, and no approval covers its run."""
    out: Dict[str, str] = {"": fingerprint(prep.original)}
    modules, more = local_imports(prep.path, prep.source, prep.home, _package_of(prep.module, prep.home),
                                  most=MAX_PINNED)
    files: List[Path] = []
    for m in modules:
        found, over = package_files(m, MAX_PINNED) if m.is_dir() else ([m], False)
        more = more or over
        files += [f for f in found if not _same_path(f, prep.path)]
    # what its card shows of Kelvin's own (own_script's walk, all the way) is pinned whatever this walk found
    files += [f for f, _, _ in (prep.own.modules if prep.own is not None else [])]
    files = list({os.path.normcase(str(f)): f for f in files}.values())
    if more or len(files) > MAX_PINNED:   # not all of it pinned: never taken for all of it (_queue_cover)
        out[UNPINNED] = ("it imports more than %d files beside it, more than a queue's approval pins by their sha256"
                         % MAX_PINNED)
    for f in files[:MAX_PINNED]:
        try:
            name = f.relative_to(prep.folder).as_posix()
        except ValueError:
            name = f.name
        try:
            out[name] = hashlib.sha256(f.read_bytes()).hexdigest()
        except OSError:
            out[name] = "unreadable"
    return out


def source_of(path: Path) -> str:
    """The script's text as Python (a notebook's code cells in order, its % and ! lines left out). A .py file is
    read as Python reads it: in the encoding its coding line names (# -*- coding: gbk -*-), else UTF-8."""
    import tokenize
    try:
        if path.suffix.lower() == ".py":
            with tokenize.open(str(path)) as f:
                text = f.read()
        else:
            text = path.read_text(encoding="utf-8-sig")
    except (UnicodeDecodeError, SyntaxError) as e:
        raise ScriptError("%s can't be read as Python reads it (%s): save it as UTF-8, or name its encoding in "
                          "a coding line" % (path.name, e)) from None
    except OSError as e:
        raise ScriptError("%s can't be read: %s" % (path.name, e.strerror or e)) from None
    try:
        return lab_scripts._python_source(path, text)
    except ValueError as e:
        raise ScriptError("%s is not a notebook Kelvin can read (%s)" % (path.name, e)) from None


# ------------------------------------------------------------------ the values a person or the agent may change

_NO = object()


@dataclass
class Param:
    name: str
    value: Any
    line: int
    where: str          # "setting": a module constant; "main": a default of main()
    note: str = ""      # the comment after it, if any
    node: Any = None

    def text(self) -> str:
        return "%s = %r%s%s" % (self.name, self.value, " (main)" if self.where == "main" else "",
                                "   # " + self.note if self.note else "")


def _literal(node: ast.AST) -> Any:
    try:
        value = ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return _NO
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return _NO
    return value


def _comment(lines: List[str], node: ast.AST) -> str:
    end = getattr(node, "end_lineno", node.lineno)
    if not 0 < end <= len(lines):
        return ""
    line = lines[end - 1]
    tail = line.encode("utf-8")[getattr(node, "end_col_offset", len(line)):].decode("utf-8", "replace")
    m = re.match(r"^[\s,)\]]*#\s?(.*)$", tail)
    return m.group(1).strip() if m else ""


def parameters(source: str) -> List[Param]:
    """What can be changed for a run without editing the file: the script's module constants with a plain value
    (VMAX = 5, a comment after it says what it is), and the defaults of its main() function."""
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        raise ScriptError("it does not parse as Python 3 (line %s: %s)" % (e.lineno, e.msg)) from None
    lines = source.splitlines()
    out: List[Param] = []
    seen: Set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if len(targets) != 1 or not isinstance(targets[0], ast.Name) or node.value is None:
                continue
            name = targets[0].id
            value = _literal(node.value)
            if value is _NO or name.startswith("__") or name in seen or value is None or value in ([], {}, ()):
                continue   # not a value to set: rows = [] and data = None are where the script keeps its own
            seen.add(name)
            out.append(Param(name, value, node.lineno, "setting", _comment(lines, node.value), node.value))
        elif isinstance(node, ast.FunctionDef) and node.name == "main":
            a = node.args
            positional = list(getattr(a, "posonlyargs", [])) + list(a.args)
            pairs = list(zip(positional[len(positional) - len(a.defaults):], a.defaults)) + \
                [(arg, d) for arg, d in zip(a.kwonlyargs, a.kw_defaults) if d is not None]
            for arg, default in pairs:
                value = _literal(default)
                if value is not _NO and arg.arg not in seen:
                    seen.add(arg.arg)
                    out.append(Param(arg.arg, value, default.lineno, "main", "", default))
    return out


def _coerce(param: Param, value: Any) -> Any:
    old = param.value
    if isinstance(old, bool):
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("true", "false", "on", "off", "yes", "no", "1", "0"):
            return value.strip().lower() in ("true", "on", "yes", "1")
        raise ScriptError("%s is a yes/no setting (now %r), not %r" % (param.name, old, value))
    if isinstance(old, (int, float)):
        if isinstance(value, str):
            try:
                value = float(value) if re.search(r"[.eE]", value) else int(value)
            except ValueError:
                raise ScriptError("%s is a number (now %r), not %r" % (param.name, old, value)) from None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ScriptError("%s is a number (now %r), not %r" % (param.name, old, value))
        return float(value) if isinstance(old, float) and isinstance(value, int) else value
    if isinstance(old, str) and not isinstance(value, str):
        raise ScriptError("%s is text (now %r), not %r" % (param.name, old, value))
    if isinstance(old, (list, tuple)) and not isinstance(value, (list, tuple)):
        raise ScriptError("%s is a list (now %r), not %r" % (param.name, old, value))
    return type(old)(value) if isinstance(old, tuple) else value


def changed_params(source: str, values: Dict[str, Any]) -> Dict[str, Any]:
    """The values that change the script: those equal to its own (VMAX = 1 for a file that has 1) go, so a run keeps,
    and runs again with, only what a person changed, and an edit of the file counts from then on. A value it can't
    take stays, for with_params to say why."""
    try:
        found = {p.name: p for p in parameters(source)}
    except ScriptError:
        return dict(values)
    out: Dict[str, Any] = {}
    for name, value in values.items():
        p = found.get(name)
        try:
            same = p is not None and _coerce(p, value) == p.value and type(_coerce(p, value)) is type(p.value)
        except ScriptError:
            same = False
        if not same:
            out[name] = value
    return out


def with_params(source: str, values: Dict[str, Any]) -> Tuple[str, List[str]]:
    """The script's text with these settings changed, each in place (its lines keep their numbers, so a traceback
    points at the script's own lines), and a line per change."""
    if not values:
        return source, []
    found = {p.name: p for p in parameters(source)}
    unknown = [k for k in values if k not in found]
    if unknown:
        raise ScriptError("%s has no setting %s (it has: %s)" % (
            "the script", ", ".join(unknown), ", ".join(found) or "none Kelvin can change; give args instead"))
    lines = source.splitlines(keepends=True)
    edits = []
    changes = []
    for name, value in values.items():
        p = found[name]
        new = _coerce(p, value)
        node = p.node
        edits.append((node.lineno, node.col_offset, node.end_lineno, node.end_col_offset, repr(new)))
        changes.append("%s = %r (the script has %r)" % (name, new, p.value))
    for l0, c0, l1, c1, text in sorted(edits, reverse=True):
        first = lines[l0 - 1].encode("utf-8")
        last = lines[l1 - 1].encode("utf-8")
        merged = (first[:c0].decode("utf-8") + text + "\n" * (l1 - l0) + last[c1:].decode("utf-8"))
        lines[l0 - 1:l1] = [merged]
    return "".join(lines), changes


# ------------------------------------------------------------------ the Python that runs it

# what an except names to go on without a module: a broader one (Exception, a bare except) may be a whole script's
# clean-up, which would swallow the missing module and end the run as done, having done nothing
_FAILED_IMPORT = ("ImportError", "ModuleNotFoundError")


def _catches_import(handler_type: Optional[ast.AST]) -> bool:
    if handler_type is None:
        return False
    if isinstance(handler_type, ast.Tuple):
        return any(_catches_import(t) for t in handler_type.elts)
    name = handler_type.id if isinstance(handler_type, ast.Name) else getattr(handler_type, "attr", "")
    return name in _FAILED_IMPORT


def _optional(tree: ast.AST) -> Set[int]:
    """The import statements a script goes on without (their ids): those in a try whose except names a failed import
    (try: import cupy / except ImportError: ...), and those under if TYPE_CHECKING:, which never run."""
    out: Set[int] = set()
    tries = tuple(t for t in (getattr(ast, "Try", None), getattr(ast, "TryStar", None)) if t is not None)
    for node in ast.walk(tree):
        body: List[ast.AST] = []
        if isinstance(node, tries) and any(_catches_import(h.type) for h in node.handlers):
            body = node.body
        elif isinstance(node, ast.If) and (getattr(node.test, "id", None) == "TYPE_CHECKING" or
                                           getattr(node.test, "attr", None) == "TYPE_CHECKING"):
            body = node.body
        for stmt in body:
            out.update(id(n) for n in ast.walk(stmt) if isinstance(n, (ast.Import, ast.ImportFrom)))
    return out


def imports(source: str, tried: bool = True) -> List[str]:
    """The top-level modules the script imports, anywhere in it (standard library left out where Python knows it).
    tried=False: only those it can't go on without (_optional: not one it tries in a try that catches a failed
    import)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    skip = set() if tried else _optional(tree)
    names: List[str] = []
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names += _top_names(node)
    return _not_std(names)


def _not_std(names: Sequence[str]) -> List[str]:
    """Each module once, the standard library's left out where Python knows them (and __main__, always there)."""
    std = getattr(sys, "stdlib_module_names", frozenset())
    return [n for n in dict.fromkeys(names) if n not in std and n not in ("__future__", "__main__")]


@dataclass
class Python:
    command: List[str]     # starts it; the helper's path and the script's arguments follow
    text: str              # what it is, for people: "C:/lab/venv/Scripts/python.exe (Python 3.11)"
    version: Tuple[int, int] = (0, 0)


_PROBED: Dict[Tuple[Any, ...], Tuple[float, Dict[str, Any]]] = {}


def own_python() -> List[str]:
    """Kelvin's own Python: the app runs a script with --bridge (packaging/kelvin_app.py)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--bridge"]
    return [sys.executable, "-u"]


def _candidates(script: Path, roots: Sequence[Path]) -> List[Tuple[List[str], str]]:
    out: List[Tuple[List[str], str]] = []
    seen: Set[str] = set()

    def add(command: List[str], text: str) -> None:
        key = os.path.normcase(" ".join(command))
        if key not in seen:
            seen.add(key)
            out.append((command, text))

    bin_dir, exe = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    for d in [script.parent] + list(script.parents):
        for name in (".venv", "venv", "env"):
            p = d / name / bin_dir / exe
            if p.is_file():
                add([str(p), "-u"], "%s (the environment beside the scripts)" % p)
        if any(d == r for r in roots) or len(d.parts) <= 1:
            break
    if os.name == "nt" and shutil.which("py"):
        add(["py", "-3", "-u"], "this computer's Python (py -3)")
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found and "WindowsApps" not in found and not (getattr(sys, "frozen", False) and
                                                          os.path.samefile(found, sys.executable)):
            add([found, "-u"], "%s (this computer's Python)" % found)
    add(own_python(), "Kelvin's own Python")
    return out


# ------------------------------------------------------------------ this computer's conda environments

CONDA_INSTALLS = ("anaconda3", "miniconda3", "miniforge3", "mambaforge", "micromamba")
MAX_CONDA = 40


def _env_python(prefix: Path) -> Path:
    return prefix / "python.exe" if os.name == "nt" else prefix / "bin" / "python"


def conda_prefix(executable: Any) -> Optional[Path]:
    """The conda environment a Python is the Python of (the folder with its conda-meta), or None."""
    try:
        p = Path(str(executable)).expanduser()
        prefix = p.parent if os.name == "nt" else p.parent.parent
        return prefix if p.is_file() and (prefix / "conda-meta").is_dir() else None
    except (OSError, TypeError, ValueError):
        return None


def _env_name(prefix: Path) -> str:
    """A conda environment's name as conda says it: base for an install's own, its folder's name in an envs folder,
    else its path."""
    if (prefix / "condabin").is_dir():
        return "base"
    return prefix.name if prefix.parent.name.lower() == "envs" else str(prefix)


CONDA_KEEP_S = 30.0   # this computer's conda environments, found once, kept this long
CONDA_LOOK_S = 5.0    # and looked for this long at most: one listed on a network share that stalled never holds the lab
_CONDA: Dict[str, Any] = {}
_CONDA_LOCK = threading.Lock()


def conda_envs() -> List[Tuple[str, Path]]:
    """conda_envs_now, kept CONDA_KEEP_S, and waited for CONDA_LOOK_S at most: past it, what was found last (the look
    goes on by itself and keeps what it finds)."""
    # kept for this person's home and conda (another one, or the same after a change of them, is looked at afresh)
    where = (str(Path.home()), os.environ.get("LOCALAPPDATA"), os.environ.get("CONDA_EXE"))
    kept = _CONDA.get("found")
    if kept is not None and kept[2] == where and time.monotonic() - kept[0] < CONDA_KEEP_S:
        return list(kept[1])
    with _CONDA_LOCK:
        looking = _CONDA.get("looking")
        if looking is None or not looking.is_alive() or _CONDA.get("looking_for") != where:
            def look() -> None:
                try:
                    _CONDA["found"] = (time.monotonic(), conda_envs_now(), where)
                except Exception:
                    pass
            looking = _CONDA["looking"] = threading.Thread(target=look, name="kelvin-conda-envs", daemon=True)
            _CONDA["looking_for"] = where
            looking.start()
    looking.join(CONDA_LOOK_S)
    kept = _CONDA.get("found")
    return list(kept[1]) if kept is not None and kept[2] == where else []


def conda_envs_now() -> List[Tuple[str, Path]]:
    """The conda environments this person's own conda knows: those it lists for them (~/.conda/environments.txt, which
    only they write), the installs in their own folders (Anaconda, Miniconda, Miniforge: base and envs/*) and the base
    of the one their CONDA_EXE names: (its name, its folder), each once, only those with a Python, at most MAX_CONDA.
    Never a folder another person on the computer could have made (an envs folder of a shared install in ProgramData,
    a folder in C:\\) that their own conda doesn't list. Two of one name are each named by their folder. A run may name
    one (python_named)."""
    home = Path.home()
    listed: List[Path] = []
    try:
        text = (home / ".conda" / "environments.txt").read_text(encoding="utf-8", errors="replace")
        listed += [Path(line.strip()) for line in text.splitlines() if line.strip()]
    except OSError:
        pass
    places = [home]
    if os.environ.get("LOCALAPPDATA"):
        places += [Path(os.environ["LOCALAPPDATA"]), Path(os.environ["LOCALAPPDATA"]) / "Continuum"]
    names = CONDA_INSTALLS + tuple(n.capitalize() for n in CONDA_INSTALLS)
    bases = [(place / name, True) for place in places for name in names]   # (an install, whether its envs are theirs)
    if os.environ.get("CONDA_EXE"):   # <base>/Scripts/conda.exe, <base>/bin/conda
        base = Path(os.environ["CONDA_EXE"]).parent.parent
        bases.insert(0, (base, any(base == p or p in base.parents for p in places)))
    for base, own in bases:
        try:
            if (base / "conda-meta").is_dir():
                listed.append(base)
                if own and (base / "envs").is_dir():
                    listed += sorted((d for d in (base / "envs").iterdir() if d.is_dir()),
                                     key=lambda d: d.name.lower())
        except OSError:
            continue
    found: List[Tuple[str, Path]] = []
    seen: Set[str] = set()
    for prefix in listed:
        try:
            key = os.path.normcase(str(prefix.resolve()))
            if key in seen or not (prefix / "conda-meta").is_dir() or not _env_python(prefix).is_file():
                continue
        except OSError:
            continue
        seen.add(key)
        found.append((_env_name(prefix), prefix))
        if len(found) >= MAX_CONDA:
            break
    names_seen = [name for name, _ in found]
    return [(name if names_seen.count(name) == 1 else str(prefix), prefix) for name, prefix in found]


def _conda_text(name: str, prefix: Path) -> str:
    return "%s (the conda environment %s)" % (_env_python(prefix), name)


def activated(command: Sequence[str], env: Dict[str, str]) -> Dict[str, str]:
    """env as conda activate leaves it for a conda environment's Python: its folders first on PATH (on Windows some
    packages' libraries load only so), CONDA_PREFIX its folder. Any other Python's: env as it is."""
    prefix = conda_prefix(command[0]) if command else None
    if prefix is None:
        return env
    if os.name == "nt":
        library = prefix / "Library"
        dirs = [prefix, library / "mingw-w64" / "bin", library / "usr" / "bin", library / "bin", prefix / "Scripts",
                prefix / "bin"]
    else:
        dirs = [prefix / "bin"]
    out = dict(env)
    key = next((k for k in out if k.upper() == "PATH"), "PATH")
    out[key] = os.pathsep.join([str(d) for d in dirs] + ([out[key]] if out.get(key) else []))
    out.update(CONDA_PREFIX=str(prefix), CONDA_DEFAULT_ENV=_env_name(prefix))
    return out


PROBE_FAILED_KEEP_S = 30.0   # a probe that failed (a cold start that timed out) is tried again this soon


def _probe(command: List[str], folder: Path, wanted: List[str]) -> Dict[str, Any]:
    key = (tuple(command), str(folder), tuple(sorted(wanted)))
    hit = _PROBED.get(key)
    if hit and time.monotonic() - hit[0] < (PROBE_FAILED_KEEP_S if "error" in hit[1] else PROBE_KEEP_S):
        return hit[1]
    from .envs import clean_environ, run_bounded
    try:   # bounded whatever starts it (a .bat around Python, a folder on a share): envs.run_bounded
        code, out, _ = run_bounded(command + [str(SHIM), "--probe"] + wanted, PROBE_S, cwd=str(folder),
                                   env=activated(command, clean_environ()))
        found = json.loads(out.decode("utf-8", "replace").strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as e:
        found = {"error": str(e) or type(e).__name__}
    _PROBED[key] = (time.monotonic(), found)
    return found


def _configured(configured: str) -> Tuple[List[str], str]:
    p = Path(configured).expanduser()
    return [str(p), "-u"], "%s (set for the lab's scripts)" % p


def _same_path(a: Any, b: Any) -> bool:
    return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))


def python_named(script: Path, roots: Sequence[Path], configured: str, named: str) -> Optional[Tuple[List[str], str]]:
    """The Python named (a path, or as a run's record names it: "C:/lab/.venv/Scripts/python.exe (the environment
    beside the scripts), Python 3.11"), if it is one Kelvin runs the lab's scripts with here: the one set for them,
    one it finds (an environment beside the script, this computer's, its own), or one of the conda environments this
    person's conda knows (conda_envs: by its name, its folder or its Python). Never any other program: Kelvin starts it
    to see what it has before anyone is asked."""
    named = str(named or "").strip().strip('"')
    if not named:
        return None
    bare = re.sub(r", Python \d+\.\d+$", "", named)
    found = ([_configured(configured)] if configured else []) + _candidates(script, roots)
    for command, text in found:
        if bare == text or _same_path(bare, command[0]):
            return command, text
    for name, prefix in conda_envs():
        text = _conda_text(name, prefix)
        if bare in (text, name) or _same_path(bare, prefix) or _same_path(bare, _env_python(prefix)):
            return [str(_env_python(prefix)), "-u"], text
    return None


def _others() -> str:
    """The conda environments a run may name with python, for a message: "; ..." or ""."""
    envs = conda_envs()
    if not envs:
        return ""
    return ("; a run may name another with python, such as one of this computer's conda environments: %s"
            % ", ".join(name for name, _ in envs[:10]))


def _top_names(node: Any) -> List[str]:
    """The top-level modules an import statement imports by name (none for a relative one)."""
    if isinstance(node, ast.Import):
        return [a.name.partition(".")[0] for a in node.names]
    return [node.module.partition(".")[0]] if node.module and not node.level else []


def _own_targets(node: Any, name: str, package: bool, top: str) -> List[str]:
    """The modules of its own package (top) that an import statement in the module `name` imports, by their full
    names, the packages on their way too (package: `name` is a package's __init__): in nvpulse.__main__, from
    .cli.main import main imports nvpulse, nvpulse.cli and nvpulse.cli.main; what it takes from a module may be a
    module too (from . import soc)."""
    if isinstance(node, ast.Import):
        out: List[str] = []
        for a in node.names:
            bits = a.name.split(".")
            if bits[0] == top:
                out += [".".join(bits[:i]) for i in range(1, len(bits) + 1)]
        return out
    if node.level:
        base = name.split(".") if package else name.split(".")[:-1]
        if node.level - 1 >= len(base):   # past its top package: Python refuses it
            return []
        base = base[:len(base) - (node.level - 1)]
    elif node.module and node.module.split(".")[0] == top:
        base = []
    else:
        return []
    target = base + (node.module.split(".") if node.module else [])
    out = [".".join(target[:i]) for i in range(1, len(target) + 1)]
    return out + [".".join(target + [a.name]) for a in node.names if a.name != "*"]


def _run_imports(script: Path, source: str, module: str, home: Path) -> Tuple[List[str], List[str]]:
    """What a package's module needs of its Python as it runs, and what it may also use: (needed, tried). Its
    package's modules are followed from it as python -m runs it (its packages' __init__ first). One it imports for sure
    (as it loads, not in a try that catches a failed import) needs what it imports by name anywhere, as a script does;
    one it may import (from a function, or in such a try) is only tried, and so is what it imports. Modules of the
    package it never imports (its tests, a GUI) need nothing."""
    top = module.split(".")[0]
    files: Dict[str, Path] = {}
    for f in package_files(home / top)[0]:
        try:
            bits = list(f.relative_to(home).parts)
        except ValueError:
            continue
        bits[-1] = bits[-1][:-3]
        if bits[-1] == "__init__":
            bits.pop()
        files[".".join(bits)] = f
    needed: List[str] = []
    tried: List[str] = []
    sure: Dict[str, bool] = {}
    parts = module.split(".")
    todo = [(".".join(parts[:i]), True) for i in range(1, len(parts) + 1)]   # its packages first, then itself
    while todo:
        name, certain = todo.pop(0)
        if sure.get(name) or (name in sure and not certain):
            continue
        sure[name] = certain
        f = files.get(name)
        try:
            text = source if name == module else f.read_text(encoding="utf-8", errors="replace") if f else None
            tree = ast.parse(text) if text is not None else None
        except (OSError, SyntaxError, ValueError):
            tree = None
        if tree is None:
            continue
        optional = _optional(tree)
        package = f is not None and f.name == "__init__.py"
        for node, inside in _code_imports(tree):
            loads = certain and id(node) not in optional
            for target in _own_targets(node, name, package, top):
                if target in files or target == module:
                    todo.append((target, loads and not inside))
            (needed if loads else tried).extend(n for n in _top_names(node) if n != top)
    return needed, tried


def python_for(script: Path, source: str, roots: Sequence[Path], configured: str = "", named: str = "",
               module: str = "", home: Optional[Path] = None) -> Python:
    """The Python that runs the script: the one named (python_named), when given; else the one a person set for the
    lab's scripts; else the first, best first (an environment beside the scripts, this computer's, Kelvin's own),
    that has every module the script needs (kelvin, Kelvin's experiment API, comes with Kelvin's stand-in). What it
    needs: what it imports by name, but for an import it only tries (in a try that catches a failed import, or under
    if TYPE_CHECKING:); a package's module (module, run from home as python -m runs it) also what the modules of its
    package that it imports for sure import (_run_imports). Of those that have it, the first that also has what it
    only tries."""
    top = module.split(".")[0] if module else ""
    if module and home is not None:
        needs, tries = _run_imports(script, source, module, home)
    else:
        needs, tries = imports(source, tried=False), imports(source)

    def keep(names: List[str]) -> List[str]:
        return [m for m in _not_std(names) if m not in (experiment.API, top)]
    needed, wanted = keep(needs), keep(needs + tries)
    if named:
        pick = python_named(script, roots, configured, named)
        if pick is None:
            envs_here = conda_envs()   # listed once (it may look at folders on a share)
            raise ScriptError("%s is not a Python Kelvin runs the lab's scripts with here (the one set in Settings, an "
                              "environment beside the script, this computer's, one of the conda environments its "
                              "conda knows%s, or Kelvin's own): leave python out to use the one Kelvin picks"
                              % (named, " (%s)" % ", ".join(n for n, _ in envs_here[:10]) if envs_here else ""))
        candidates = [pick]
    elif configured:
        candidates = [_configured(configured)]
    else:
        candidates = _candidates(script, roots)
    lacking = []
    enough: Optional[Python] = None   # the first that has what it needs, though not every module it tries
    for command, text in candidates:
        found = _probe(command, home or script.parent, wanted)
        if "error" in found:
            lacking.append("%s: it did not start (%s)" % (text, found["error"]))
            continue
        version = tuple(found.get("version") or (0, 0))[:2]
        if version < (3, 6):
            lacking.append("%s: Python %s.%s is too old (3.6 or later)" % ((text,) + version))
            continue
        missing = found.get("missing") or []
        python = Python(command, "%s, Python %d.%d" % ((text,) + version), version)
        if not missing:
            return python
        short = [m for m in missing if m in needed]
        if short:
            lacking.append("%s lacks %s" % (text, ", ".join(short)))
        elif enough is None:
            enough = python
    if enough is not None:
        return enough
    raise ScriptError("no Python here has everything %s imports: %s. A person sets the Python for the lab's scripts "
                      "in Settings (or installs what is missing)%s"
                      % (shown(module) if module else script.name, "; ".join(lacking), _others()))


# ------------------------------------------------------------------ what the script will do, read before it runs

def canonical(address: str) -> str:
    """An address as a VISA resource, so the script's spelling and the lab's compare (GPIB::24 = GPIB0::24::INSTR,
    COM3 = ASRL3::INSTR, USB ids in hex or decimal, a USB instrument's default interface 0 written or not, TCPIP::
    for TCPIP0:: whatever follows). Two spellings of one lab instrument once read as "not in this lab", and a person's
    yes then let the script open its own session to it, past the safety gate. A ZeroMQ instrument (zmq://host:port) is
    the TCP port it listens on, as a script's raw socket there names it: it is that lab instrument (field report
    2026-11-17)."""
    a = (address or "").strip()
    if a.lower().startswith("sim://"):
        return a.lower()
    if a.lower().startswith("zmq://"):
        from .zeromq import as_socket
        try:
            return as_socket(a).upper()
        except ValueError:   # not an address Kelvin connects to: as written
            return a.upper()
    # a serial port as Windows names it (\\.\COM7, COM7:) or as some write it in VISA (ASRLCOM7::INSTR)
    m = re.match(r"^(?:\\\\\.\\)?(?:ASRL)?COM(\d+):?(?:::INSTR)?$", a, re.I)
    if m:
        return "ASRL%d::INSTR" % int(m.group(1))
    a = resource_name(lab_scripts.normalize(a)).upper()
    # a number VISA reads as a number, its leading zeros too (GPIB0::024::INSTR is primary address 24, ASRL07 is COM7):
    # once "not in this lab", and a person's yes let the script's own session reach the lab's source past the gate
    a = re.sub(r"^(GPIB|ASRL|TCPIP|USB)0+(?=\d)", r"\1", a)
    a = re.sub(r"::0+(?=\d)(\d+)::SOCKET$", r"::\1::SOCKET", a)
    m = re.match(r"^GPIB(\d+)::(\d+)(?:::(\d+))?::INSTR$", a)
    if m:
        a = "GPIB%s::%d%s::INSTR" % (m.group(1), int(m.group(2)), "::%d" % int(m.group(3)) if m.group(3) else "")
    if re.match(r"^TCPIP\d*::[^:]+::(INST|HISLIP)\d+$", a):   # a LAN instrument's way in, ::INSTR left out
        a += "::INSTR"
    m = re.match(r"^USB(\d*)::(\w+)::(\w+)::([^:]+)(?:::(\d+))?(?:::(INSTR|RAW))?$", a)
    if m:
        try:
            # ::RAW reaches the same device as ::INSTR: one instrument, whichever way the script opens it
            return "USB%s::0X%04X::0X%04X::%s%s::INSTR" % (m.group(1) or "0", int(m.group(2), 0), int(m.group(3), 0),
                                                         m.group(4), "::%d" % int(m.group(5)) if m.group(5) and
                                                         int(m.group(5)) else "")
        except ValueError:
            return a
    m = re.match(r"^TCPIP::(.+)$", a)   # VISA's board 0, left out
    if m:
        return "TCPIP0::" + m.group(1)
    return a


def _way(address: str) -> Optional[Tuple[str, str, str]]:
    """Where an address goes: (kind, the device, the way into it). A LAN instrument by its host, the way the instrument
    itself (VXI-11's instN, HiSLIP: "itself ..."), a port, or a device behind a gateway (gpib0,5); a GPIB instrument
    by its board and primary address, the way its secondary address; a USB instrument by its ids and serial number,
    the way its interface; a serial port. None where Kelvin can't tell (sim://, a Prologix adapter's address)."""
    a = canonical(address)
    m = re.match(r"^TCPIP\d+::(\[[^\]]*\]|[^:\[\]]+)(?:::(.+?))?::(INSTR|SOCKET)$", a)
    if m:
        host, middle, end = m.groups()
        if end == "SOCKET":
            return ("LAN", host, "port " + (middle or ""))
        if middle is None or re.match(r"^(INST|HISLIP)\d+$", middle):
            return ("LAN", host, "itself " + (middle or "INST0"))
        return ("LAN", host, "device " + middle)
    m = re.match(r"^GPIB(\d+)::(\d+)(?:::(\d+))?", a)
    if m:
        return ("GPIB", "%s::%s" % m.group(1, 2), m.group(3) or "")
    m = re.match(r"^USB\d+::(0X[0-9A-F]+)::(0X[0-9A-F]+)::([^:]+)(?:::(\d+))?", a)
    if m:
        return ("USB", "::".join(m.group(1, 2, 3)), m.group(4) or "")
    m = re.match(r"^ASRL([^:]+)::", a)
    if m:
        return ("serial", m.group(1), "")
    return None


def same_device(lab: Any, address: str) -> Optional[str]:
    """The lab instrument an address reaches another way than the lab's own address, if any: a LAN instrument's raw
    port beside its VXI-11 or HiSLIP (or the other way round), a GPIB secondary address, another USB interface.
    Commands sent there skip the safety gate as surely as at the lab's own address: a script's raw socket to a LAN
    instrument's port 5025 once went through without asking anyone. Two ports of one terminal server, or two devices
    behind one gateway, are two instruments, not one."""
    want = _way(address)
    if want is None:
        return None
    for name, ic in lab.config.instruments.items():
        have = _way(ic.address)
        if have is None or have[0] != want[0] or have[2] == want[2] and have[1] == want[1]:   # the lab's own way in
            continue
        if have[1] != want[1] and not (want[0] == "LAN" and _same_host(have[1], want[1])):   # another device
            continue
        if want[0] == "LAN" and not (have[2].startswith("itself") or want[2].startswith("itself")):
            continue   # two ports of a terminal server, or two devices behind a gateway: two instruments
        return name
    return None


def lab_name(lab: Any, address: str) -> Optional[str]:
    """The lab instrument at this address, if any: also by another name of its host (localhost for 127.0.0.1, a DNS
    name for its IP address), which was once taken for an address outside the lab, the script's own socket then
    going past the gate."""
    want = canonical(address)
    for name, ic in lab.config.instruments.items():
        if canonical(ic.address) == want or (want.startswith("sim://") and want == "sim://" + name.lower()):
            return name
    w = _lan(want)
    if w is not None:
        for name, ic in lab.config.instruments.items():
            h = _lan(canonical(ic.address))
            if h is not None and h[1] == w[1] and _same_host(h[0], w[0]):
                return name
    real = _real_port(address)   # a serial port by a link to it (Linux: /dev/serial/by-id/...), as this computer has it
    if real is not None:
        for name, ic in lab.config.instruments.items():
            if _real_port(str(ic.address or "")) == real:
                return name
    return None


def _real_port(address: str) -> Optional[str]:
    """A serial port's device file as this computer resolves it, through any link (/dev/serial/by-id/...,
    /dev/serial/by-path/...:1.0-port0, a link of the lab's own, /proc/self/root/dev/...): for an address that names one
    by its path (/dev/ttyUSB0, serial:///dev/ttyUSB0, ASRL/dev/ttyUSB0::INSTR) outside Windows; None for any other, and
    for a path that leads anywhere but /dev (a final review of 2026-11-15: a lab instrument opened by its by-id link was
    taken for a port outside the lab, then refused as its own device)."""
    if os.name == "nt":
        return None
    m = re.match(r"^(?:serial://|ASRL)?(/.*?)(?:::INSTR)?$", str(address or "").strip(), re.I)
    if m is None:
        return None
    try:
        real = os.path.realpath(m.group(1))
    except (OSError, ValueError):
        return None
    return real if real.startswith("/dev/") else None


def _alias(address: str) -> bool:
    """Whether a name a script opens with pyvisa is no address at all (SMU2400: an alias the VISA library looks up),
    rather than one outside the lab."""
    a = (address or "").strip()
    return bool(a) and "::" not in a and "://" not in a and \
        not re.match(r"^(?:\\\\[.?]\\|/|(?:COM|ASRL|LPT)\d+:?$)", a, re.I)


def _lan(address: str) -> Optional[Tuple[str, str]]:
    """A LAN address's (host, the rest), or None; an IPv6 host is in brackets ([fe80::1])."""
    m = re.match(r"^TCPIP\d+::(\[[^\]]*\]|[^:\[\]]+)::(.+)$", address)
    return (m.group(1), m.group(2)) if m else None


def _plain_host(address: str) -> bool:
    """Whether a socket's address is one Kelvin reads (a host, an IPv6 one in brackets, and a port), so that it can say
    it reaches no lab instrument: one it can't read never goes as one that doesn't (a review of 2026-11-15: a socket's
    ::ffff:127.0.0.1, read as no lab instrument's, reached the lab's lock-in; the stand-in now writes it 127.0.0.1)."""
    lan = _lan(canonical(address))
    return lan is not None and bool(re.match(r"^\d+::SOCKET$", lan[1]))


def _lab_device(lab: Any, path: str) -> Optional[str]:
    """The lab instrument whose serial port a device file is: COM7 however Windows spells it (canonical); elsewhere
    through any link to it as this computer resolves both (/dev/serial/by-id/..., /proc/self/root/dev/...: lab_name)."""
    return lab_name(lab, path)


_HOSTS: Dict[str, frozenset] = {}
HOST_LOOK_S = 2.0   # how long a host's name is looked up for (a slow DNS): past it, only its spelling compares


def _addresses(host: str) -> frozenset:
    """The IP addresses a host's name stands for (itself for an address), looked up once."""
    key = host.lower()
    if key in _HOSTS:
        return _HOSTS[key]
    box: Dict[str, Any] = {}
    name = host[1:-1] if host.startswith("[") and host.endswith("]") else host   # an IPv6 address, in brackets

    def look() -> None:
        try:
            box["found"] = frozenset(str(i[4][0]).lower() for i in socket.getaddrinfo(name, None))
        except (OSError, UnicodeError):
            box["found"] = frozenset()
    t = threading.Thread(target=look, name="kelvin-host-look", daemon=True)
    t.start()
    t.join(HOST_LOOK_S)
    found = box.get("found", frozenset()) | {key, name.lower()}
    if len(_HOSTS) > 200:
        _HOSTS.clear()
    _HOSTS[key] = found
    return found


def _same_host(a: str, b: str) -> bool:
    return a.lower() == b.lower() or bool(_addresses(a) & _addresses(b))


def behind(lab: Any, address: str) -> List[str]:
    """The lab instruments behind the Prologix adapter at this address (its serial port, or its TCP port): a script that
    opens the adapter itself and speaks its ++ commands reaches them there, past the gate."""
    want = canonical(address)
    names = []
    for name, ic in lab.config.instruments.items():
        if prologix.is_prologix(ic.address):
            try:
                adapter = prologix.where(ic.address).adapter
            except ValueError:
                continue
            if canonical(prologix.visa_name(adapter)) == want:
                names.append(name)
    return names


def outside(lab: Any, address: str) -> str:
    """An address the script opens that is no lab instrument's, and why Kelvin can't check what goes there; a serial
    port, with the device behind it, and when that is a light source, that Kelvin won't see it emit while the script
    runs and how to bring it into the lab first (field report 2026-11-15: cobolt_probe.py opened the laser's COM11,
    which the card called only "not in this lab", and it emitted about 40 mW while Kelvin saw none of it)."""
    under = behind(lab, address)
    if under:
        return ("%s, the Prologix adapter this lab's %s %s behind: commands sent through it skip the safety gate, "
                "so Kelvin refuses it as the script opens it, and the run ends there"
                % (address, ", ".join(under), "is" if len(under) == 1 else "are"))
    other = same_device(lab, address)
    if other:
        return ("%s, which reaches this lab's %s another way than its address in the lab (%s): commands sent there skip "
                "the safety gate, so Kelvin refuses it as the script opens it, and the run ends there"
                % (address, other, lab.config.instruments[other].address))
    said = "%s, which is not in this lab: Kelvin can't check what it sends there" % address
    device = port_device(lab, address)
    if device is None:
        return said
    said += ". %s is %s" % (device["port"], device["words"])
    if device["light"]:
        return said + (", a light source (%s): Kelvin won't see whether it emits, nor at what power, while the script "
                       "runs. Add it to the lab first: %s. Kelvin then reads it, and every change to its output asks a "
                       "person until they have reviewed its limits" % (device["light"], bring_in(device)))
    if device["card"] is not None:
        return said + "; Kelvin has a card for it, %s: %s puts it in the lab, behind the gate" % (
            device["card"].id, bring_in(device))
    return said


LIGHT_KINDS = ("laser", "laser-driver")   # the kinds of card whose instrument is a light source


def port_device(lab: Any, address: str, listed: Optional[Dict[str, Any]] = None,
                more: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
    """The device behind a serial port, as this computer lists it (probe.serial_device: pyserial's description, maker,
    product, the name it reports, USB ids; listed: that entry, when the caller has it), and what Kelvin makes of it:
    {port, words: what it is, in words; card: the lab's card for its USB ID (identify: usb; never for a generic
    USB-serial chip's ID, usbids), or None; light: why it is a light source (that card is a laser's, or what it calls
    itself, with more: other names it has, says so), or ""}. None for an address that is no serial port, or a port
    this computer doesn't list."""
    from . import portholders, probe
    from .usbids import is_generic
    port = portholders.port_name(address)
    if not port:
        return None
    d = listed if listed is not None else probe.serial_device(port)
    if d is None:
        return None
    ids = "%04x:%04x" % (d["vid"], d.get("pid") or 0) if d.get("vid") is not None else ""
    if is_generic(ids):   # a USB-serial chip's own ID (an FTDI's): no card's, whatever a card lists
        ids = ""
    cards = [c for c in (getattr(lab, "registry", None) or ()) if ids and ids in c.usb_ids]
    card = next((c for c in cards if c.kind in LIGHT_KINDS), cards[0] if cards else None)
    if card is not None and card.kind in LIGHT_KINDS:
        light = "Kelvin's card for its USB ID is %s, a %s" % (card.id, card.kind.replace("-", " "))
    else:
        word = probe.light_word([d.get(k) for k in ("description", "product", "interface", "maker")] + list(more))
        light = "its name says %s" % word if word else ""
    return {"port": port, "words": probe.serial_words(d), "card": card, "light": light}


def bring_in(device: Dict[str, Any]) -> str:
    """How the device behind a port comes into the lab (port_device), as the agent does it."""
    if device["card"] is not None:
        return "add_instrument %s with card %s" % (device["port"], device["card"].id)
    return "add_instrument %s with its card (find_card, or draft_card from its manual)" % device["port"]


def held_ports(text: str, opens: Sequence[str] = ()) -> str:
    """Who has the serial ports a failed script couldn't open, in words for its failure: the ports named in the lines
    of its error and output that say a port was held (could not open port 'COM11': PermissionError(13, 'Access is
    denied.'), Errno 16, busy: portholders.busy), never in a line about a file (Permission denied: 'odmr.csv', a
    workbook Excel holds: portholders.about_a_file). Where those name no port, the ports outside the lab it opens
    (opens), only for what is a port's or an instrument's alone (VISA's busy resource, pyserial's could not open port:
    portholders.OPENING): a review of the 2026-11-15 fixes had a locked CSV blamed on COM11. "" when no line says so. A
    port Kelvin itself holds is a lab instrument's, which a script reaches through Kelvin, never on its own."""
    from . import portholders
    lines = [line for line in (text or "").splitlines()
             if portholders.busy(line) and not portholders.about_a_file(line)]
    if not lines:
        return ""
    ports = list(dict.fromkeys(p for line in lines for p in portholders.ports_in(line)))
    if not ports and any(portholders.OPENING.search(line) for line in lines):
        ports = [p for p in dict.fromkeys(portholders.port_name(a) for a in opens) if p]
    said = []
    for port in ports[:4]:
        found = portholders.holders(port)
        if any(h.get("kelvin") and not h.get("likely") for h in found):
            said.append("%s is open in Kelvin itself, for the lab's instrument there: a script reaches it through "
                        "Kelvin (pyvisa or pyserial with its address), never with a port of its own" % port)
        elif found:
            said.append(portholders.say(port, found) + ": close it there, then run the script again")
        else:
            said.append(portholders.nobody(port))
    return "; ".join(said)


@dataclass
class Found:
    instruments: Dict[str, str] = field(default_factory=dict)   # lab name -> the address the script opens it at
    drives: Dict[str, List[Any]] = field(default_factory=dict)  # instrument.param -> the values the script sets
    open: Dict[str, str] = field(default_factory=dict)          # instrument.param -> why its values aren't known yet
    unknown: List[str] = field(default_factory=list)            # addresses it opens that aren't in the lab
    libraries: List[str] = field(default_factory=list)          # makers' libraries that reach instruments past the gate
    notes: List[str] = field(default_factory=list)
    experiment: bool = False   # it uses Kelvin's experiment API (from kelvin import lab: experiment.py)
    named: List[str] = field(default_factory=list)     # lab instruments it uses by name, through kelvin.lab
    actions: List[str] = field(default_factory=list)   # instr.action it does that drives the sample, read ahead


def _setter(card: Any, command: str) -> Tuple[Optional[Any], Optional[str]]:
    """The parameter a command sets, as the gate reads it (the card's setters, most specific first)."""
    for spec in card.setters:
        try:
            text = spec.set_cmd.match(command)
        except Exception:
            continue
        if text is not None:
            return spec, text
    return None, None


def _part_values(spec: Any, part: str, values: Dict[str, List[float]]) -> Optional[List[Any]]:
    """The parameter values one part of a command sets: from its literal text, or each number a fill-in takes; None
    when a fill-in's numbers aren't known before the run."""
    places = _PLACE.findall(part)
    if not places:
        text = spec.set_cmd.match(part)
        try:
            return [spec.from_wire(text)] if text is not None else None
        except ValueError:
            return None
    if any(not values.get(p) for p in places):
        return None
    first = {p: values[p][0] for p in places}
    out: List[Any] = []
    for p in places:
        for x in values[p]:
            pick = dict(first, **{p: x})
            text = spec.set_cmd.match(_PLACE.sub(lambda m: lab_scripts._num(pick[m.group(1)]), part))
            if text is None:
                return None
            try:
                out.append(spec.from_wire(text))
            except ValueError:
                return None
    return out


def _all_values(spec: Any, inst: Any) -> Optional[List[Any]]:
    """Every value a drive may take within its limits: the range for a number, each value for a switch or a choice."""
    if spec.numeric:
        lim = inst.limits(spec.name)
        return [lim[0], lim[1]] if lim else None
    if spec.type == "bool":
        return [True, False]
    if spec.type == "enum":
        return list(spec.values or {})
    return None


_IMPORTED = (".py", ".pyc", ".pyo", ".pyd", ".so")   # a module file an import loads (_COMPILED's, but .pyw)


def local_imports(path: Path, source: str, folder: Optional[Path] = None, package: Optional[Path] = None,
                  most: int = MAX_PINNED) -> Tuple[List[Path], bool]:
    """The lab's own modules a script imports from the folder it runs from (its own; folder: the one above the package
    of a module run as python -m runs it), followed all the way: what one of them imports from there runs with the
    script too (helper.py's import helper2: a review of 2026-12-23 edited helper2.py after a queue's yes, and the
    script ran on it unasked), as do import_module("x") and a package without an __init__.py. Each once, in the order
    found: a module's file (a compiled one too, which nothing reads ahead), or a package's folder, all of it (package:
    the one a module run as python -m is in, first). The one place this is decided: what a queue's approval pins
    (script_hashes), what is read ahead (read_ahead) and what a rehearsal's check reads (_texts). (them, whether there
    were more than `most` files to follow: then not all were.)"""
    base = folder or path.parent
    out: List[Path] = []
    seen: Set[str] = set()
    todo: List[Tuple[Path, str]] = [(path, source)]
    count = [0]
    try:   # the names there, so an import of anything else (numpy, os) is never looked for on disk
        here = {e.split(".")[0] for e in os.listdir(base)}
    except OSError:
        here = set()
    looked: Set[str] = set()   # the dotted names looked for already

    def add(m: Path) -> bool:   # False once there are more than `most` files
        key = os.path.normcase(str(m))
        if key in seen or _same_path(m, path):
            return True
        seen.add(key)
        out.append(m)
        files, over = package_files(m, most) if m.is_dir() else ([m], False)
        for f in files:
            count[0] += 1
            if f.suffix.lower() == ".py" and not _same_path(f, path):
                try:
                    todo.append((f, f.read_text(encoding="utf-8", errors="replace")))
                except OSError:
                    pass
        return not over and count[0] <= most
    if package is not None and not add(package):
        return out, True
    while todo:
        importer, text = todo.pop(0)
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):   # (ValueError: a null byte, before Python 3.12)
            continue
        for dotted, level in _imported(tree):
            # a relative import is a package's own (all of it, added already): a script or a module beside it has none
            first = dotted.split(".")[0]
            if level or first not in here or dotted in looked:
                continue
            looked.add(dotted)
            for f in _local_files(base, importer, dotted, 0) or []:
                try:
                    top = f.relative_to(base).parts
                except ValueError:
                    continue
                if len(top) == 1 and f.suffix.lower() not in _IMPORTED:
                    continue
                if not add(base / top[0]):
                    return out, True
    return out, False


def _local_modules(path: Path, source: str, folder: Optional[Path] = None,
                   package: Optional[Path] = None) -> List[Path]:
    """The lab's own modules a script imports beside it, followed all the way (local_imports)."""
    return local_imports(path, source, folder, package)[0]


def _package_of(module: str, home: Optional[Path]) -> Optional[Path]:
    """The top package's folder of a module that runs as python -m runs it, from home; None for a script."""
    return home / module.split(".")[0] if module and home is not None else None


def _readable(parts: Sequence[str]) -> List[str]:
    """A package file's path, as the reading ahead copies it: a folder the survey of a scripts folder leaves out
    (lib, build, env: a sub-package may be called so) is renamed, so its modules are read too."""
    return [("_" + p if p.lower() in lab_scripts.SKIP_DIRS or p.startswith(".") else p) for p in parts[:-1]] + \
        [parts[-1]]


def read_ahead(lab: Any, path: Path, source: str, action: str = "", module: str = "",
               home: Optional[Path] = None) -> Found:
    """What a script will do, read from its text and the lab's own modules it imports (scripts.py; nothing is run):
    the lab instruments it opens, the drive values it sets, and what Kelvin can't check. An experiment's use of
    kelvin.lab too (experiment.py), for the action that runs (action; "": all of it). A package's module (module, run
    from home): its whole package is read, with this module's text as it runs."""
    found = Found()
    found.libraries = [m for m in imports(source) if m in OPAQUE]
    package = _package_of(module, home)
    local = _local_modules(path, source, home if package is not None else None, package)
    with tempfile.TemporaryDirectory(prefix="kelvin-read-") as tmp:
        here = rest = Path(tmp)
        read = [here]
        if package is not None and home is not None:
            # the module that runs is read on its own, so however big its package is, it is never left out of the
            # most a survey reads; the rest of the package, and the lab's modules beside it, beside that
            here, rest = Path(tmp) / "runs", Path(tmp) / "package"
            rest.mkdir()
            read = [here, rest]
            files, more = package_files(package)
            for f in files:
                if _same_path(f, path):
                    continue
                try:
                    text = f.read_text(encoding="utf-8", errors="replace")
                    to = rest.joinpath(*_readable(f.relative_to(home).parts))
                    to.parent.mkdir(parents=True, exist_ok=True)
                    to.write_text(text, encoding="utf-8")
                except (OSError, ValueError):
                    continue
                found.libraries += [x for x in imports(text) if x in OPAQUE]
            try:
                own = here.joinpath(*_readable(path.relative_to(home).parts))
            except ValueError:   # reached through a link
                own = here / path.name
            own.parent.mkdir(parents=True, exist_ok=True)
            own.write_text(source, encoding="utf-8")   # as it runs, with its settings
            found.notes.append("Read ahead: its whole package %s (%d files%s), so the drive ranges are those any of "
                               "its commands use" % (package.name, len(files), ", the first %d: the gate checks the "
                               "rest's commands as they are sent" % len(files) if more else ""))
        else:
            (here / "script.py").write_text(source, encoding="utf-8")
        for m in local:   # all the way down (local_imports), each module's maker's libraries too
            if package is not None and _same_path(m, package) or not m.is_dir() and m.suffix.lower() != ".py":
                continue   # (a compiled module: nothing in it to read)
            try:
                texts = package_files(m)[0] if m.is_dir() else [m]
                if m.is_dir():   # its Python only: a package without an __init__.py may be a folder of data too
                    shutil.copytree(m, rest / m.name, ignore=lambda d, names: [
                        n for n in names if n == "__pycache__" or not n.lower().endswith(".py") and
                        os.path.isfile(os.path.join(d, n))])
                else:
                    shutil.copy2(m, rest / m.name)
                for f in texts:
                    found.libraries += [x for x in imports(f.read_text(encoding="utf-8", errors="replace"))
                                        if x in OPAQUE]
            except (OSError, ValueError, shutil.Error):
                pass
        try:
            survey = lab_scripts.survey(read if len(read) > 1 else read[0])
        except Exception as e:   # reading is a help: the gate checks every command as it is sent anyway
            found.notes.append("Kelvin could not read the script ahead (%s); it checks each command as it is sent"
                               % e)
            return found
    found.libraries = list(dict.fromkeys(found.libraries))
    starts = _programs(source)
    if starts:   # the card said nothing of them, while what a program sends reaches past the gate
        found.notes.append("it starts other programs (%s): a Python among them loads Kelvin's stand-in too, so its "
                           "instruments go through the gate (one that can't asks first); what any other program sends "
                           "to an instrument goes past the gate, where Kelvin can't check it" % ", ".join(starts))
    for si in survey.instruments:
        asked = re.match(r"""^(?:\w+\.)?(?:lab\.)?address\((['"])([\w-]+)\1\)$""", si.expression or "")
        ic = lab.config.instruments.get(asked.group(2)) if asked else None
        if ic is not None and ic.address and not si.address:   # open_resource(lab.address("smu")): the lab's own
            si.address = ic.address
        if not si.address:
            found.notes.append("it opens an instrument at an address it works out as it runs (%s): Kelvin matches it "
                               "to the lab when it opens" % (si.expression or ", ".join(si.names) or "?"))
            continue
        name = lab_name(lab, si.address)
        if name is None:
            if si.address not in found.unknown:
                found.unknown.append(si.address)
            continue
        found.instruments.setdefault(name, si.address)
        inst = lab.instruments[name]
        if si.library.startswith("driver") or (si.calls and not si.commands):
            # a driver's own API (QCoDeS, PyMeasure: smu.source_voltage = v) sends commands the text doesn't show
            driver = si.library[len("driver"):].strip() or si.library
            for spec in inst.card.drives:
                if spec.set_cmd is not None:
                    found.open.setdefault("%s.%s" % (name, spec.name), "set through its driver, %s" % driver)
        for c in si.commands:
            if not c.query:
                _note_command(found, name, inst, c.text, c.values)
    if experiment.is_experiment(source):
        _read_experiment(lab, found, source, action)
    return found


def _programs(source: str) -> List[str]:
    """How a script starts other programs, read from its text: subprocess, os.system and the like ([]: none)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    found: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += ["subprocess" for a in node.names if a.name.partition(".")[0] == "subprocess"]
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess" and not node.level:
            found.append("subprocess")
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "os" and \
                (node.attr in ("system", "popen", "startfile", "posix_spawn", "posix_spawnp") or
                 node.attr.startswith(("spawn", "exec"))):
            found.append("os." + node.attr)
    return list(dict.fromkeys(found))


def _note_command(found: Found, name: str, inst: Any, text: str, values: Dict[str, List[float]]) -> None:
    """The drive values one command the script sends sets, into found (its fill-ins' numbers: values)."""
    for part in split_compound(text) or [text]:
        spec, _ = _setter(inst.card, _PLACE.sub(lambda m: lab_scripts._num(
            (values.get(m.group(1)) or [1])[0]), part))
        if spec is None or not spec.is_drive:
            continue
        key = "%s.%s" % (name, spec.name)
        got = _part_values(spec, part, values)
        if got is None:
            found.open.setdefault(key, "set from values the script works out as it runs")
        else:
            found.drives.setdefault(key, [])
            found.drives[key] += [v for v in got if v not in found.drives[key]]


def _read_experiment(lab: Any, found: Found, source: str, action: str) -> None:
    """What an experiment does through kelvin.lab, read ahead (experiment.py), into found: the instruments it uses by
    name, the drive values it sets, the actions it does that drive the sample, and what can't be read ahead."""
    found.experiment = True
    try:
        used = experiment.uses(experiment.read(source), action)
    except SyntaxError:
        return

    def by_name(name: str) -> Optional[Any]:
        ic = lab.config.instruments.get(name)
        if ic is None or name not in lab.instruments:
            return None
        found.instruments.setdefault(name, ic.address)
        if name not in found.named:
            found.named.append(name)
        return lab.instruments[name]

    def resolve(key: str) -> Optional[Tuple[Any, Any]]:
        try:
            inst, spec = lab.resolve(key)
        except KeyError as e:
            found.notes.append("%s names no instrument parameter in this lab (%s): the safety gate refuses it"
                               % (key, e.args[0] if e.args else e))
            return None
        by_name(inst.name)
        return inst, spec

    for key, values in used.sets.items():
        got = resolve(key)
        if got is None or not got[1].is_drive:
            continue
        spec = got[1]
        if values is None:
            # "the script", never "the experiment": that is a kept VI translation (Alex, F245)
            found.open.setdefault(key, "set from values the script works out as it runs")
            values = used.known(key)   # and what its code sets written out, beside them (W047: a literal 6 V)
            if not values:
                continue
        found.drives.setdefault(key, [])
        for v in values:
            try:
                v = spec.coerce(v)
            except ValueError as e:
                found.notes.append("%s: %s" % (key, e))
                continue
            if v not in found.drives[key]:
                found.drives[key].append(v)
    for key in used.gets:
        resolve(key)
    for key in used.acts:
        name, _, act = key.partition(".")
        inst = by_name(name)
        if inst is None:
            found.notes.append("%s names no instrument in this lab: the safety gate refuses it" % key)
            continue
        card_action = inst.card.actions.get(act)
        if card_action is None:
            found.notes.append("%s: %s has no action %s, so the safety gate refuses it" % (key, name, act))
        elif card_action.drives and key not in found.actions:
            found.actions.append(key)
    for name, commands in used.raw.items():
        inst = by_name(name)
        if inst is None:
            found.notes.append("lab.raw(%r, ...) names no instrument in this lab: the safety gate refuses it" % name)
            continue
        for text in commands:
            if text is not None:
                _note_command(found, name, inst, text, {})
                continue
            for spec in inst.card.drives:
                if spec.set_cmd is not None:
                    found.open.setdefault("%s.%s" % (name, spec.name),
                                          "sent as commands the script works out as it runs")
    found.notes += used.unread


# ------------------------------------------------------------------ getting it ready

@dataclass
class Prepared:
    path: Path
    original: str
    source: str               # as it runs: with the settings asked for
    changes: List[str]        # one line per changed setting
    args: List[str]
    python: Python
    found: Found
    sha256: str               # of the file as this run reads it (a version's: of the file as that run read it)
    declared: Dict[str, List[Any]] = field(default_factory=dict)   # drive ranges the agent gave for this run
    params: Dict[str, Any] = field(default_factory=dict)           # the values asked for (changes says them)
    version: Optional[str] = None   # the run whose script.py this runs, as it ran then (None: the file as it is)
    near: Dict[str, str] = field(default_factory=dict)   # the Python files beside it as it starts, hashed (beside)
    action: str = ""          # an experiment's action this run runs ("": it has none; experiment.choose)
    live: Dict[str, Any] = field(default_factory=dict)   # an experiment's live inputs and their defaults
    # one of the lab's kept experiments (expstore): its process is fenced in its real run too (kelvin_shim._fence);
    # "auto": a run auto mode approved of one of Kelvin's own scripts, fenced too (own: the folder it may write in);
    # "yes": a person's yes to a card that said its rehearsal's fence refused something: fenced as that rehearsal was
    # (writing where its real run may), what the fence refuses ending the run (runtime._script_run)
    fenced: Any = False
    unfenced: bool = False   # asked to run unfenced (run_script's unfenced): its card says what goes through
    title: str = ""   # what its run is called instead of its file's name (one of the lab's experiments: its name)
    # a package's module, run as python -m runs it (module_of: nvpulse.__main__ for python -m nvpulse), from home, the
    # folder above its top package; "" and None: a script, run as a file from its own folder
    module: str = ""
    home: Optional[Path] = None
    # of a script Kelvin wrote: the latest run of it a person approved, the text that run ran (its script.py) and of
    # Kelvin's own modules it imported ({path from the script's folder: text}), which its card shows what changed
    # since (the runtime finds it: LabRuntime._approved_before); None: none
    before: Optional[Tuple[str, str, Dict[str, str]]] = None
    # of a script Kelvin wrote (folderfiles.written): what reading it and its own modules found (own_script); None for
    # any other script, which auto mode never runs
    own: Optional["Own"] = None

    @property
    def name(self) -> str:
        return (self.title or (shown(self.module) if self.module else self.path.name)) + (
            " (%s)" % self.action if self.action else "")

    @property
    def folder(self) -> Path:
        """The folder it runs in, as at the bench: its own, or for python -m the one above its top package."""
        return self.home if self.module and self.home is not None else self.path.parent

    def drive_values(self, lab: Any) -> Tuple[Dict[str, List[Any]], Dict[str, str], List[str]]:
        """Every drive value the run may use, for the approval; for each drive whose values aren't known before the
        run (the script works them out, or a driver sets them), why its whole range within the limits is asked
        for; and a line for such a drive with no limits to approve."""
        values = {k: list(v) for k, v in self.found.drives.items()}
        whole: Dict[str, str] = {}
        lines = []
        for key, vals in self.declared.items():
            values[key] = list(vals)
        for key, why in self.found.open.items():
            if key in self.declared:
                continue
            inst, spec = lab.resolve(key)
            # the range its own settings give (VMAX = 2.0  # top of the sweep, V): the whole limits only when none
            # does. A read that can't tell once asked for -15 … 15 V of a 0 … 2 V sweep, and a hidden 12 V went
            # unasked under it (Alex, 2026-12-23)
            # the values its code does set, written out, said first: a card said only "1 nA … 100 µA, anywhere within
            # its limits" of a compliance the script sets to 1 µA (Alex, F038), and "0 … 1 V, by its setting VMAX"
            # of a script whose own line set 6 V (Alex, W047)
            known = [v for v in self.found.drives.get(key, []) if spec.numeric and _number(v)
                     and spec.distance(v) > 0]   # a level, not the way back to safe
            sets = "its code sets %s; " % ", ".join(spec.show(v) for v in sorted(set(known))[:4]) if known else ""
            told = suggested_range(lab, self, key) if spec.numeric else None
            if told is not None:   # (its range covers what its code sets: suggested_range takes found.drives)
                values[key] = told[0]
                whole[key] = "%sby its %s, as Kelvin's read of its code can't tell its values; more asks again" % (
                    sets + "the rest " if sets else "", told[1])
                continue
            every = _all_values(spec, inst)
            if every is None:
                lines.append("%s is %s and has no limits to approve, so each change away from safe asks a person"
                             % (key, why))
                continue
            values[key] = every
            whole[key] = (sets + ("anywhere within its limits besides" if sets else "anywhere within its limits") +
                          ", since it is %s and no setting of the script gives its range (drives narrows it)"
                          if spec.numeric else "since it is %s") % why
        return values, whole, lines

    def set_values(self, lab: Any) -> Dict[str, List[Any]]:
        """The values this run's own code and settings set on each drive, as far as they can be read: those its code
        names, those the agent's drives give, and those its own settings give (suggested_range) where the read can't
        tell; never the whole limits a card asks for when nothing tells, nor a drive's safe value. What a card states
        as set "by the run" comes from these: a compliance the script sets to 1 µA was said "set to 1 nA by the run",
        the bottom of its limits (Alex, F038/Y063)."""
        out: Dict[str, List[Any]] = {k: [v for v in vals if v is not None] for k, vals in self.found.drives.items()}
        for key, vals in self.declared.items():
            out[key] = list(vals)
        for key in self.found.open:
            if key in self.declared:
                continue
            spec = lab.resolve(key)[1]
            told = suggested_range(lab, self, key, safe=False) if spec.numeric else None
            if told is not None:
                out[key] = told[0]
        return {k: v for k, v in out.items() if v}


def as_kept(prep: Prepared) -> Prepared:
    """A script prepared as one of the lab's kept experiments runs (a VI's translation, checked before it is kept):
    fenced, its real run and its rehearsal writing only in their own folders (ScriptRun._real_writes), so what the
    fence would refuse in its real run fails its rehearsal too."""
    prep.fenced = True
    return prep


def declared_drives(lab: Any, drives: Optional[Dict[str, Any]]) -> Dict[str, List[Any]]:
    """The agent's own ranges for drives the script sets: {"smu.V": [0, 5]} (a range), {"smu.output": [true]}."""
    out: Dict[str, List[Any]] = {}
    for key, given in (drives or {}).items():
        try:
            inst, spec = lab.resolve(key)
        except KeyError as e:
            raise ScriptError("drives: %s" % e.args[0]) from None
        if not spec.is_drive:
            raise ScriptError("drives: %s is a setting, not a drive; it needs no approval" % key)
        vals = given if isinstance(given, (list, tuple)) else [given]
        try:
            out[key] = [spec.coerce(v) for v in vals]
        except ValueError as e:
            raise ScriptError("drives: %s" % e) from None
        if spec.numeric and len(out[key]) == 2:
            out[key] = sorted(out[key])
    return out


def prepare(lab: Any, path: str, folders: Sequence[Any], params: Optional[Dict[str, Any]] = None,
            args: Optional[Sequence[Any]] = None, drives: Optional[Dict[str, Any]] = None,
            python: str = "", choose_python: Callable[..., Python] = python_for, chosen: Sequence[Any] = (),
            source: Optional[str] = None, sha256: Optional[str] = None, version: Optional[str] = None,
            named: str = "", action: str = "") -> Prepared:
    """A script read and ready to run. chosen: the scripts a person imported (locate). source: the text to run in
    place of the file's own (version: the run whose script.py it is, as it ran then; sha256: of the file as that run
    read it), in the file's own folder and under its own name, which may be gone by now. named: the Python to run it
    in (python_named). params: only those that change the file's own values count (changed_params); a version's
    text has its run's values in it already. action: the experiment's action to run (experiment.choose: the one marked
    main when none is named). A package's module runs as python -m runs it: one asked for so ("-m nvpulse":
    locate_module), or named by its package (nvpulse, its folder: package_asked), or one that can't run as a file
    (module_of)."""
    asked = module_name(path)
    module, home = "", None
    if asked is not None:
        script, module, home = locate_module(asked, folders)
    else:
        named_so = package_asked(path, folders)
        if named_so is not None:
            (script, module, home), asked = named_so, named_so[1]
        else:
            script = locate(path, folders, chosen, missing=source is not None)
    original = source if source is not None else source_of(script)
    params = dict(params or {}) if source is not None else changed_params(original, dict(params or {}))
    text, changes = with_params(original, params)
    try:
        compile(text, str(script), "exec")
    except SyntaxError as e:
        raise ScriptError("%s does not parse as Python 3 (line %s: %s)" % (script.name, e.lineno, e.msg)) from None
    live: Dict[str, Any] = {}
    if experiment.is_experiment(text):
        try:
            exp = experiment.read(text)
            action = experiment.choose(exp, action)
        except ValueError as e:
            raise ScriptError("%s: %s" % (script.name, e)) from None
        live = dict(exp.live)
    elif action:
        raise ScriptError("%s doesn't use kelvin, so it has no actions" % script.name)
    roots = [Path(f).expanduser().resolve() for f in folders if f]
    if asked is None:
        module, found_home = module_of(script, text, roots)
        home = found_home if module else None
    if module and "." not in module:   # a module with no package (python -m sweep): as python sweep.py runs it
        module, home = "", None
    top = module.split(".")[0]
    if module and (top in SHIM_LOADS or top in getattr(sys, "stdlib_module_names", ())):
        whose = "a module Kelvin's stand-in loads first" if top in SHIM_LOADS else "a module of Python's own"
        raise ScriptError("%s's package is called %s, as %s is: Python takes that %s, not the lab's, so it can't run as "
                          "python -m %s here (renamed, it can)" % (shown(module), top, whose, top, shown(module)))
    package = {"module": module, "home": home} if module else {}   # (a test's own choose_python takes neither)
    py = choose_python(script, text, roots, python, named, **package) if named or package else \
        choose_python(script, text, roots, python)
    return Prepared(script, original, text, changes, [str(a) for a in (args or [])], py,
                    read_ahead(lab, script, text, action, module, home),
                    sha256 or hashlib.sha256(original.encode("utf-8")).hexdigest(),
                    declared_drives(lab, drives), params, version,
                    beside(script, package=_package_of(module, home)), action, live, module=module, home=home)


CARD_CODE_CHARS = 200_000   # of code a card shows whole (Kelvin saves no file over a million characters)
# who approves a run, said once (closing: check_script), never on each card. The lab's own scripts: a person, each
# run, in auto mode too (a queue's: at its start, for that queue run); Kelvin's own: auto mode may cover one, fenced
GATE_SAYS = "Every command it sends goes through the safety gate as it is sent"
SCRIPT_ASKS = ("A script can't be rehearsed on the simulated lab, so a person approves each run (in the queue, once at "
               "its start, for that queue run); a maker's library it loads on the way comes with it, and anything else "
               "beyond this asks again, or is refused")
EXPERIMENT_ASKS = ("A person approves each run of a script, one written with Kelvin's API too, in auto mode as well (in "
                   "the queue, once at its start, for that queue run); run_script with dry_run rehearses it on the "
                   "simulated lab first")
# (not "a script can't be rehearsed": Kelvin's own are mostly kelvin.lab experiments, which run_script's dry_run
# rehearses, and their card's How long line says so just above)
OWN_ASKS = ("A person approves each run of a script, unless auto mode is on and covers it: one of Kelvin's own as it "
            "saved it, every drive it sets low-risk, run fenced (nothing past the gate); anything else beyond this "
            "asks again, or is refused")
# why auto mode doesn't cover a run of one of the lab's own scripts (asked for 2026-11-15, after a review: the lab's
# scripts write beside themselves, which a fence would break mid-measurement, so a person approves each run, as ever)
LAB_SCRIPT = "a script can't be dry-run first, and auto mode runs only Kelvin's own scripts, fenced"
LAB_EXPERIMENT = ("a person approves each run of a script, experiments too; auto mode runs only Kelvin's own scripts, "
                  "fenced")
# a run auto mode approved, which the fence (or Kelvin, for its stand-ins) stopped: the run ends there
FENCE_REFUSED = ("auto mode's fence refused %s; to run it unfenced, a person approves it (turn auto mode off for this "
                 "run, or ask)")
# a run whose card kept the fence on (its rehearsal's fence refused something), which the fence stopped
YES_FENCE_REFUSED = ("its fence refused %s, as its card said it would (its rehearsal's fence refused it); to run it "
                     "unfenced, run_script with unfenced: true asks a person on a card that says what goes through")
# how a script's own process went past the stand-ins (kelvin_shim._guard), for the run's refusal
PAST_HOW = {"socket.connect": "connects a socket of its own to %s", "socket.sendto": "sends a datagram to %s",
            "socket.sendmsg": "sends a datagram to %s", "device": "opens %s as a file",
            "visa": "opens a bare VISA session to %s"}
# what a run a person approved unfenced did past the gate, as its record says it (ScriptRun._noted)
PAST_NOTED = {"program": "started %s", "native": "loaded native code (%s)", "wrote": "wrote %s, outside its folders",
              "socket": "tried to connect to %s, outside the lab",   # (as it connects: its outcome is unknown)
              "opened": "tried to open %s, outside the lab"}


@dataclass
class Own:
    """What reading one of Kelvin's own scripts, and the modules it imports beside it, found (own_script)."""
    why_not: List[str] = field(default_factory=list)   # why auto mode may not run it ([]: it may, as Kelvin saved it)
    folder: Optional[Path] = None   # its kelvin_ folder among the lab's scripts: a fenced run of it may write there
    # Kelvin's own modules it imports beside it, followed all the way: (path, text, sha256 of its bytes now), which its
    # card shows and its run pins (each still those bytes as it starts)
    modules: List[Tuple[Path, str, str]] = field(default_factory=list)
    others: List[Path] = field(default_factory=list)   # modules beside it that Kelvin didn't write
    preload: List[str] = field(default_factory=list)   # what it imports from its Python's own packages


OWN_ENCODINGS = ("utf-8", "utf-8-sig")
# what a script imports that isn't loaded ahead of a fence: the stand-in's own, and what does something as it loads (a
# browser, a window)
NOT_PRELOADED = ("kelvin", "kelvin_api", "kelvin_shim", "antigravity", "this", "webbrowser", "turtle", "turtledemo",
                 "tkinter", "idlelib", "pydoc", "__main__", "__future__")
# the modules Kelvin's stand-in loads and patches itself, before anything else, wherever its Python has them: what
# reaches a lab instrument through them goes through Kelvin, so where they come from is never asked
STAND_INS = ("pyvisa", "serial", "kelvin", "kelvin_api", "kelvin_shim")
_SYS_PATHS = ("path", "meta_path", "path_hooks", "path_importer_cache")   # where Python finds modules
_LOADERS = ("spec_from_file_location", "module_from_spec", "SourceFileLoader", "SourcelessFileLoader",
            "ExtensionFileLoader", "load_dynamic", "load_source", "load_compiled", "load_module", "addsitedir",
            "run_path", "run_module")
_COMPILED = (".pyc", ".pyo", ".pyd", ".so", ".pyw")


def python_text(raw: bytes, name: str, own: bool = True) -> Tuple[Optional[str], Optional[str]]:
    """A Python file's text as Python reads its bytes (its coding line, PEP 263): (text, None), or (None, why Kelvin
    can't read it ahead). own: one of Kelvin's own, which it reads only as UTF-8 (a review of 2026-11-15 hid import
    ctypes in a module whose coding line said utf-7, which the reading took as UTF-8)."""
    import io
    import tokenize
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
    except SyntaxError as e:
        return None, "Kelvin can't read %s ahead (%s)" % (name, e)
    if own and encoding.lower() not in OWN_ENCODINGS:
        return None, "%s names an encoding of its own (%s), which Kelvin doesn't read ahead" % (name, encoding)
    try:
        return raw.decode(encoding), None
    except (UnicodeDecodeError, LookupError) as e:
        return None, "Kelvin can't read %s ahead (%s)" % (name, e)


def _imported(tree: ast.AST) -> List[Tuple[str, int]]:
    """What a module imports, as (the dotted name, its level: 0, or the dots of a relative import), each name it
    imports from a module as a submodule it may be."""
    out: List[Tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(a.name, 0) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if base:
                out.append((base, node.level))
            out += [("%s.%s" % (base, a.name) if base else a.name, node.level) for a in node.names if a.name != "*"]
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) and \
                isinstance(node.args[0].value, str):   # __import__("x"), import_module("x"): read as imports too
            f = node.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
            if name in ("__import__", "import_module"):
                out.append((node.args[0].value, 0))
    return out


def _moves_imports(tree: ast.AST) -> Optional[str]:
    """What in a module changes where Python finds modules, or loads one from a file of its choosing, in words; None
    when nothing does."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if node.attr in _SYS_PATHS and isinstance(node.value, ast.Name) and node.value.id == "sys":
                return "uses sys.%s, where Python finds modules" % node.attr
            if node.attr in _LOADERS:
                return "loads code from a file of its choosing (%s)" % node.attr
        elif isinstance(node, ast.Name) and node.id in _LOADERS:
            return "loads code from a file of its choosing (%s)" % node.id
        elif isinstance(node, ast.ImportFrom) and node.module == "sys" and \
                any(a.name in _SYS_PATHS for a in node.names):
            return "imports sys's %s, where Python finds modules" % next(a.name for a in node.names
                                                                        if a.name in _SYS_PATHS)
    return None


def _local_files(base: Path, importer: Path, dotted: str, level: int) -> Optional[List[Path]]:
    """The files beside a script that an import loads (base: the script's folder, first on sys.path; importer: the
    file that imports, for a relative import), along its dotted name: a module, a package's __init__.py, a compiled
    module; None when nothing there is it (it comes from its Python's own packages)."""
    if level:
        here = importer.parent
        for _ in range(level - 1):
            here = here.parent
    else:
        here = base
    parts = [p for p in dotted.split(".") if p]
    if not parts:
        init = here / "__init__.py"
        return [init] if init.is_file() else []
    out: List[Path] = []
    for i, part in enumerate(parts):
        module, package = here / (part + ".py"), here / part
        compiled = []
        try:
            compiled = [here / e.name for e in os.scandir(here)
                        if e.name.split(".")[0] == part and e.name != part + ".py" and
                        Path(e.name).suffix.lower() in _COMPILED]
        except OSError:
            pass
        found = False
        if package.is_dir():
            init = package / "__init__.py"
            if init.is_file():
                out.append(init)
            found = True
        if module.is_file():
            out.append(module)
            found = True
        if compiled:
            out += compiled
            found = True
        if not found:
            return out if (i or level) else None
        if not package.is_dir():
            break
        here = package
    return out


def _own_folder(path: Path) -> Optional[Path]:
    """The kelvin_ folder among the lab's scripts that a script of Kelvin's is in: the topmost folder named so of
    those Kelvin made around it (kelvin_scripts, for kelvin_scripts/odmr/x.py); None when it is in none."""
    from . import folderfiles
    best, here = None, path.parent
    while here.parent != here and folderfiles.made(here) is not None:
        if folderfiles.own_name(here.name):
            best = here
        here = here.parent
    return best


def own_script(prep: Prepared) -> Own:
    """What auto mode needs of one of Kelvin's own scripts (asked for 2026-11-15, after a review): Kelvin's own as it
    saved it (its folder's mark lists it, and its bytes are those Kelvin saved), and every module it imports beside it
    too, followed all the way, each read as Python reads it; nothing in them that changes where Python finds modules or
    loads one from a file of its choosing. It fails closed: a file Kelvin can't read, or one Kelvin didn't write, is a
    reason to ask, never a sign it is safe. With it: its kelvin_ folder (where a fenced run may write), Kelvin's own
    modules it imports (pinned with the run, shown on its card), and what it imports from its Python's own packages
    (loaded before the fence)."""
    from . import folderfiles
    own = Own()
    info = folderfiles.written(prep.path)
    if info is None:
        own.why_not.append(LAB_EXPERIMENT if prep.found.experiment else LAB_SCRIPT)
        return own
    own.folder = _own_folder(prep.path)
    if own.folder is None:
        own.why_not.append("%s isn't in a folder of Kelvin's own" % prep.path.name)
    if prep.version:
        own.why_not.append("it runs run %s's copy, not the file Kelvin saved" % prep.version)
    if prep.module:
        own.why_not.append("it runs as python -m runs a package")
    try:
        raw = prep.path.read_bytes()
    except OSError as e:
        raw = None
        own.why_not.append("Kelvin can't read %s: %s" % (prep.path.name, e.strerror or e))
    if raw is not None:
        if not info["sha256"] or hashlib.sha256(raw).hexdigest() != info["sha256"]:
            own.why_not.append("%s changed after Kelvin saved it" % prep.path.name)
        why = python_text(raw, prep.path.name)[1]
        if why:
            own.why_not.append(why)
    base = prep.path.parent
    seen = {os.path.normcase(str(prep.path))}
    preload: Dict[str, None] = {}
    past = set(PAST_THE_LAB) | set(OPAQUE) | {m.split(".")[0] for m in NETWORK} | set(NOT_PRELOADED)
    todo: List[Tuple[Path, str]] = [(prep.path, prep.source)]
    while todo:
        path, text = todo.pop(0)
        try:
            tree = ast.parse(text)
        except SyntaxError as e:
            own.why_not.append("Kelvin can't read %s ahead (line %s: %s)" % (path.name, e.lineno, e.msg))
            continue
        moved = _moves_imports(tree)
        if moved:
            own.why_not.append("%s %s, so Kelvin can't tell what it imports" % (path.name, moved))
        for dotted, level in _imported(tree):
            files = _local_files(base, path, dotted, level)
            if files is None:   # from its Python's own packages: loaded before the fence goes up
                if dotted.split(".")[0] not in past:
                    preload[dotted] = None
                continue
            for f in files:
                key = os.path.normcase(str(f))
                if key in seen:
                    continue
                seen.add(key)
                rel = _rel(f, base)
                if f.suffix.lower() != ".py":
                    own.others.append(f)
                    own.why_not.append("it imports %s beside it, which isn't Python Kelvin can read ahead" % rel)
                    continue
                w = folderfiles.written(f)
                if w is None:
                    own.others.append(f)
                    own.why_not.append("it imports %s beside it, which Kelvin didn't write" % rel)
                    continue
                try:
                    fraw = f.read_bytes()
                except OSError as e:
                    own.why_not.append("Kelvin can't read %s: %s" % (rel, e.strerror or e))
                    continue
                sha = hashlib.sha256(fraw).hexdigest()
                if not w["sha256"] or sha != w["sha256"]:
                    own.why_not.append("%s beside it changed after Kelvin saved it" % rel)
                ftext, why = python_text(fraw, rel)
                if why:
                    own.why_not.append(why)
                    continue
                own.modules.append((f, ftext, sha))
                todo.append((f, ftext))
    # what it imports from elsewhere must be its Python's own packages (its installation, its site-packages): one on
    # PYTHONPATH, an editable install's or a .pth's folder, a kelvin_ folder on its path, is code Kelvin doesn't read
    # ahead (a review of 2026-11-15: a lab library on PYTHONPATH ran a program and a raw socket in an auto run). Its
    # Python says where each comes from (_probe: looked for, not imported); one it can't ask is a reason to ask too
    std = set(getattr(sys, "stdlib_module_names", ()))
    tops = sorted({d.split(".")[0] for d in preload} - std - set(STAND_INS))
    if tops and getattr(prep, "python", None) is not None:
        found = _probe(list(prep.python.command), prep.path.parent, tops)
        if "error" in found:
            own.why_not.append("Kelvin couldn't ask its Python where what it imports comes from (%s)" % found["error"])
        foreign = found.get("foreign") or {}
        for name in sorted(foreign):
            own.why_not.append("it imports %s from %s, which isn't one of its Python's own packages (PYTHONPATH, an "
                               "editable install, a .pth's folder): Kelvin doesn't read it ahead" % (name, foreign[name]))
        preload = {d: None for d in preload if d.split(".")[0] not in foreign}
    own.preload = list(preload)[:60]
    return own


COMMAND_TITLE = 80   # the most of a program's command line a card's title shows


def command_title(line: str) -> str:
    """A program's command line as a card's title shows it: its program by name and its first line, at most
    COMMAND_TITLE characters, "…" for the rest (the card's items show it whole). A child's -c code once filled a
    title, every newline in it (Alex, F167)."""
    text = str(line or "").strip()
    first, _, rest = text.partition("\n")
    if first.startswith('"') and '"' in first[1:]:   # a quoted program, spaces in its path
        prog, _, after = first[1:].partition('"')
        sep, args = (" ", after.strip()) if after.strip() else ("", "")
    else:
        prog, sep, args = first.partition(" ")
    name = re.split(r"[\\/]", prog)[-1] or prog
    short = (name + sep + args).rstrip()
    if len(short) > COMMAND_TITLE:
        short = short[:COMMAND_TITLE].rsplit(" ", 1)[0].rstrip(" ,;:") + " …"
    elif rest:
        short += " …"
    return short


def _block(text: str, path: Path) -> str:
    """Code as one item of a card, which the portal shows as it is written (a <pre>, its indentation kept): whole, up
    to CARD_CODE_CHARS."""
    body = text.rstrip("\n")
    if len(body) > CARD_CODE_CHARS:
        body = body[:CARD_CODE_CHARS].rsplit("\n", 1)[0] + "\n… (the rest: the whole file at %s)" % path
    return body + "\n"


def _diff(then: str, now: str, name: str, run_id: str) -> str:
    """What changed in a file since a run, as a unified diff (its own lines only), "" for none."""
    change = list(difflib.unified_diff(then.splitlines(), now.splitlines(), "%s (run %s)" % (name, run_id),
                                       "%s (now)" % name, n=2, lineterm=""))
    return "\n".join(change[2:])


def _rel(path: Path, base: Path) -> str:
    """A module's path from the script's folder, as a run keeps its copy (modules/) and its card names it: never above
    that folder."""
    try:
        rel = path.relative_to(base).as_posix()
    except ValueError:
        rel = path.name
    return "/".join(p for p in rel.split("/") if p not in ("", ".", "..")) or path.name


def kelvin_wrote(prep: Prepared) -> List[str]:
    """A card's lines for a script Kelvin wrote (folderfiles.written: its folder's mark lists it; one a person put in
    a folder of Kelvin's is theirs, and gets none): that Kelvin wrote it, plainly, and the code that runs, as one item
    the portal shows as written (_block), whole; or, when a person approved a run of it before (prep.before), what
    changed since that run, as a unified diff. The same for each module of Kelvin's it imports beside it (prep.own),
    and the name of any it imports that Kelvin didn't write. [] for any other script. Asked for 2026-11-15: Kelvin may
    write a script and run it with run_script, its card the person's say over all the code it approves."""
    from . import folderfiles
    info = folderfiles.written(prep.path)
    if info is None:
        return []
    where = "%s/%s" % (prep.path.parent.name, prep.path.name)
    edited = False
    if info["sha256"] and not prep.version:   # the file's bytes as Kelvin saved them? (a version: its run's text)
        try:
            edited = hashlib.sha256(prep.path.read_bytes()).hexdigest() != info["sha256"]
        except OSError:
            edited = False
    head = "Kelvin wrote this script (%s%s)%s" % (where, ", saved %s" % info["at"] if info["at"] else "",
                                                  ", changed since outside Kelvin" if edited else "")
    run_id, then, then_modules = prep.before if prep.before is not None else (None, None, {})
    lines: List[str] = []
    if run_id is not None and then is not None:
        change = _diff(then, prep.source, prep.path.name, run_id)
        if not change:
            lines.append(head + "; the same code as run %s, which a person approved" % run_id)
        else:
            lines += [head + "; what changed since run %s, which a person approved:" % run_id, _block(change,
                                                                                                    prep.path)]
    else:
        lines += [head + ":", _block(prep.source, prep.path)]
    own = prep.own
    base = prep.path.parent
    for path, text, sha in (own.modules if own is not None else []):
        rel = _rel(path, base)
        w = folderfiles.written(path) or {"at": "", "sha256": ""}
        mhead = "It imports %s beside it, which Kelvin wrote too%s%s" % (
            rel, " (saved %s)" % w["at"] if w["at"] else "",
            ", changed since outside Kelvin" if w["sha256"] and sha != w["sha256"] else "")
        if run_id is not None and rel in then_modules:
            change = _diff(then_modules[rel], text, rel, run_id)
            if not change:
                lines.append(mhead + "; the same as in run %s" % run_id)
            else:
                lines += [mhead + "; what changed since run %s:" % run_id, _block(change, path)]
        else:
            lines += [mhead + ":", _block(text, path)]
    for path in (own.others if own is not None else []):
        rel = _rel(path, base)
        lines.append("It imports %s beside it, which Kelvin didn't write: the whole file at %s" % (rel, path))
    return lines


def _given_words(lab: Any, prep: Prepared, key: str) -> str:
    """For a drive whose range the agent gave (drives): that, and each value Kelvin's own read of the code found
    outside it, named (each asks again as it is sent). Never "can't tell its values" of a value it read: a card said
    so of SOUR:VOLT 6 and 20, read one call earlier (Alex, W062)."""
    _, spec = lab.resolve(key)
    given = Allowed.of(spec, prep.declared[key])
    out = [v for v in prep.found.drives.get(key, []) if not given.covers(v)]
    if out:   # each named; a sweep's many, by their span
        nums = sorted({v for v in out if _number(v)})
        said = Allowed.of(spec, nums).show(spec) if len(nums) > 4 else ", ".join(spec.show(v) for v in nums or out)
        return "as asked (drives); its code also sets %s%s, outside it: each asks again as it is sent" % (
            said, ", and values it works out as it runs" if key in prep.found.open else "")
    if key in prep.found.open:
        return "as asked (drives); what its code works out as it runs asks again beyond it"
    return "as asked (drives)"


def _beyond_limits(lab: Any, key: str, values: Sequence[Any]) -> str:
    """A drive value the script would set beyond the drive's limits (its values for this run: VMAX = 20 against a
    10 V limit), in words; the gate refuses it as the script sets it. "" when there is none."""
    inst, spec = lab.resolve(key)
    lim = inst.limits(spec.name) if spec.numeric else None
    out = [v for v in values if lim and _number(v) and not lim[0] <= v <= lim[1]]
    if not out:
        return ""
    worst = max(out, key=lambda v: max(lim[0] - v, v - lim[1]))
    return ("%s is beyond its limits (%s): the gate refuses it as the script sets it, and the script stops "
            "there" % (spec.show(worst), range_text(lim[0], lim[1], spec.unit)))   # a unit on each end (Alex)


def _scale_in(note: str, unit: str) -> Optional[float]:
    """What a setting's value is in a drive's unit, by the comment after it: "top of the sweep, V" 1, "mV" 1e-3,
    "stop frequency, GHz" 1e9 (every SI prefix, read as units.split reads it: a table of its own had no G, M or f, and
    a setting in GHz went unchecked against a 6 GHz limit: 0.3.61's review); None when the comment names the unit
    with no prefix of it ("V/s", "points per leg": none)."""
    from .units import _name, split
    own = split(_name(unit)) if unit else None
    if own is None or not note:
        return None
    for m in re.finditer(r"(?<![\w/^*·])[^\s,;:()\[\]{}=/^*·]+(?![\w/^*·])", note):
        parts = split(_name(m.group(0).rstrip(".")))
        if parts is not None and parts[1] == own[1]:
            return 10.0 ** (parts[0] - own[0])
    return None


# words that make a setting's name a drive's level, beside the drive's own name: VMAX, V_STOP, MAX_V, B_TARGET
_BOUND = ("MAX", "MIN", "START", "STOP", "END", "TOP", "BOTTOM", "HIGH", "LOW", "HI", "LO", "LIMIT", "LIM", "PEAK",
          "TARGET", "SET", "FROM", "TO")


def _named_for(name: str, param: str) -> Optional[bool]:
    """Whether a setting's name says it is a level of the drive param (VMAX, V_MAX, MAX_V, VMIN_MV for smu.V; VERBOSE
    isn't): True when its name is only that, None when it says more (VMIN_MV: a unit its comment must give), False."""
    p = param.upper()
    parts = [x for x in name.upper().split("_") if x]
    level = [x for x in parts if x in (p,) + _BOUND or any(x in (p + b, b + p) for b in _BOUND)]
    if not (p in parts and len(level) > 1 or any(x in (p + b, b + p) for x in parts for b in _BOUND)):
        return False
    return True if len(level) == len(parts) else None


def suggested_range(lab: Any, prep: Prepared, key: str, safe: bool = True) -> Optional[Tuple[List[Any], str]]:
    """For a drive whose values the read of a script can't tell: the values its own settings give, as this run has
    them (its params set), with what the read did find and the drive's safe value (safe: False, without it: what the
    script itself sets, Prepared.set_values), and those settings in words ("setting VMAX = 2.0 (top of the sweep,
    V)"); None when none does. A setting counts when its name is the drive's level (VMAX for smu.V) or, failing any
    such, when its comment gives the drive's unit (VMIN_MV = -500  # mV). The range is only what the card asks for:
    anything beyond asks again as the script sets it, so a narrow guess costs a question, never a value nobody saw."""
    _, spec = lab.resolve(key)
    try:
        found = parameters(prep.source)
    except ScriptError:
        return None

    def numbers(value: Any) -> List[float]:
        vals = value if isinstance(value, (list, tuple)) else [value]
        return [float(v) for v in vals if _number(v)]
    param = key.split(".", 1)[1]
    named = []   # its own levels: in the unit its comment gives, else the drive's when its name says no more
    for p in found:
        if numbers(p.value):
            is_named, scale = _named_for(p.name, param), _scale_in(p.note, spec.unit)
            if is_named is not False and (scale is not None or is_named):
                named.append((p, scale if scale is not None else 1.0))
    if not named:
        named = [(p, s) for p, s in ((p, _scale_in(p.note, spec.unit)) for p in found if numbers(p.value))
                 if s is not None]
    if not named:
        return None
    values: List[Any] = []
    for p, scale in named:
        values += [v * scale for v in numbers(p.value)]
    values += [v for v in prep.found.drives.get(key, []) if _number(v)]
    if safe and spec.safe is not None and _number(spec.safe):
        values.append(spec.safe)
    said = " and ".join("%s = %r%s" % (p.name, p.value, " (%s)" % p.note if p.note else "") for p, _ in named[:3])
    return values, "setting%s %s" % ("s" if len(named) > 1 else "", said)


def _params_beyond(lab: Any, prep: Prepared, key: str) -> str:
    """For a drive whose values the script works out as it runs: a setting changed for this run whose comment says it
    is in the drive's unit and whose value is beyond the drive's limits (iv_sweep.py's VMAX = 20, "# top of the sweep,
    V", against a 10 V limit), in words. Kelvin's read can't tie it to the drive, so it may be; "" when there is
    none."""
    inst, spec = lab.resolve(key)
    lim = inst.limits(spec.name) if spec.numeric else None
    if not lim or not prep.params:
        return ""
    try:
        found = {p.name: p for p in parameters(prep.source)}   # as it runs: the values asked for, their comments
    except ScriptError:
        return ""
    out = []
    for name in prep.params:
        p = found.get(name)
        scale = _scale_in(p.note, spec.unit) if p is not None and _number(p.value) else None
        if scale is not None and not lim[0] <= p.value * scale <= lim[1]:
            out.append("%s = %r (%s)" % (name, p.value, p.note))
    if not out:
        return ""
    return ("%s, asked for this run, may take it beyond its limits (%s): the gate refuses such a value as the "
            "script sets it, and the script stops there" % (" and ".join(out), range_text(lim[0], lim[1], spec.unit)))


def approval(gate: SafetyGate, prep: Prepared, whole_path: bool = False
             ) -> Tuple[ApprovalRequest, Dict[str, Allowed], List[str]]:
    """The one request a person answers before the script runs, the drive ranges it grants, and refusals (a drive
    nothing may move now: hands on the sample, an interlock). A script Kelvin wrote says so, with its code and its
    own modules' code, or what changed since a run a person approved (kelvin_wrote); in auto mode its run may go
    without the card, fenced (auto_cover). The lab's own scripts: a person approves each run, in auto mode too. What
    every card would say alike (each command through the gate, who approves a run) is said once, by check_script
    (CLOSING) and the docs, never on each card: four such lines closed every run's card (Alex, 2026-12-23).
    whole_path: for a queue's approval of it, given hours before it runs: every value away from safe counts, wherever
    the drive is now (gate.plan_approval)."""
    lab = gate.lab
    values, whole, open_lines = prep.drive_values(lab)
    # what the run sets "by the run", for its guard's words: only what its code and settings set (set_values)
    # asking: a script's card is shown whatever it asks, so a drive the project envelope covers keeps its line (Alex,
    # F001/F009: lockin.amplitude up to 100 mV had none)
    items, grants, problems = gate.plan_approval(values, noun="the script", whole_path=whole_path,
                                                 sets=prep.set_values(lab), asking=True)
    found = prep.found
    for k, item in enumerate(items):   # "smu.V: now 0 V, the script uses -5 … 5 V, anywhere within its limits, …"
        key = item.partition(":")[0]
        why = whole.get(key)
        if key in prep.declared:   # a range the agent gave: and what Kelvin's own read of the code found
            why = _given_words(lab, prep, key)
        beyond = _beyond_limits(lab, key, list(values[key]) + (found.drives.get(key, []) if key in prep.declared
                                                               else [])) if key in values else ""   # a drive's line
        if not beyond and key in found.open:   # its values worked out as it runs: a setting asked for may say it
            beyond = _params_beyond(lab, prep, key)
        if why or beyond:
            head, sep, rest = item.partition("; ")
            items[k] = "%s%s%s%s%s" % (head, ", " + why if why else "", "; " + beyond if beyond else "", sep, rest)
    head = "%s runs with %s" % (prep.name, prep.python.text)
    if prep.module:
        head += "; as python -m %s in %s, the folder above its package" % (shown(prep.module), prep.folder)
    if prep.version:
        head += "; as it ran in run %s (its script.py), not the file as it is now" % prep.version
        if prep.module:
            head += " (the rest of its package as it is now)"
    if prep.changes:
        head += "; with " + "; ".join(prep.changes)
    if prep.args:
        head += "; arguments: " + " ".join(prep.args)
    lines = [head] + kelvin_wrote(prep)
    if not whole_path and prep.sha256:   # what runs, to check against run_provenance (the queue's card says its own)
        lines.insert(1, "%s's sha256: %s… (run_provenance keeps it whole)" % (
            "The text it ran then" if prep.version else "Its file", prep.sha256[:16]))
    opened = {n: a for n, a in found.instruments.items() if n not in found.named}
    if opened:
        lines.append("It opens %s" % ", ".join("%s (%s)" % (n, a) for n, a in opened.items()))
    if found.named:
        lines.append("It uses %s through kelvin.lab" % ", ".join(n for n in found.instruments if n in found.named))
        lines += [x for x in [gate.envelope_said(found.named)] if x]   # what it may raise with no card (Alex, F009)
    for key in found.actions:
        name, _, act = key.partition(".")
        lines.append("It does %s (%s), which drives the sample: this approval covers it"
                     % (key, lab.instruments[name].card.actions[act].label))
    lines += items + open_lines
    lines += ["It also opens " + outside(lab, a) for a in found.unknown]
    # what a yes covers of it, said where it applies: SCRIPT_ASKS said it on every card, and went with F095's boilerplate
    lines += ["It uses %s, which reaches instruments without Kelvin seeing the commands: your yes covers it, and what "
              "it loads on the way" % m for m in found.libraries]
    lines += found.notes
    past = _past_line(prep)
    if past:
        lines.append(past)
    if prep.live:
        lines.append("While it runs, these may change (set_live): %s; a change that moves a drive still passes the "
                     "safety gate" % ", ".join(k if v is None else "%s (now %s)" % (k, v) for k, v in prep.live.items()))
    return ApprovalRequest("Run script %s?" % prep.name, lines), grants, problems


def closing(prep: Prepared) -> str:
    """Who approves a run of this script and how its commands go, in words: said once, by check_script and the docs,
    not on each card (approval)."""
    return "%s. %s" % (GATE_SAYS, OWN_ASKS if prep.own is not None else EXPERIMENT_ASKS if prep.found.experiment
                       else SCRIPT_ASKS)


# ------------------------------------------------------------------ the run

class _Declines(Approver):
    """While a script's run stops: its own clean-up may bring drives toward safe, never away (nobody is asked)."""
    shows = False   # its declines are Kelvin's, never shown: the record says so (gate.ask)

    def __init__(self, why: str):
        self.why = why

    def approve(self, request: ApprovalRequest) -> bool:
        request.note = self.why
        return False


@dataclass
class ScriptReport:
    status: str                  # done | aborted | refused | declined
    message: str
    run_id: Optional[str] = None
    path: Optional[str] = None
    rows: List[Dict[str, Any]] = field(default_factory=list)
    columns: Dict[str, Any] = field(default_factory=dict)
    commands: int = 0
    output: List[str] = field(default_factory=list)
    files: List[str] = field(default_factory=list)
    figures: List[str] = field(default_factory=list)
    left: List[str] = field(default_factory=list)       # drives it left away from safe
    cleanup: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    duration_s: float = 0.0
    analysis: Optional[Dict[str, Any]] = None


class _Job:
    """The script's process and every process it starts: ended together (Windows: a job object, which also ends
    them if Kelvin itself ends; elsewhere: the process group)."""

    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self.handle = None
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
            k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
            k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
            k32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
            k32.CloseHandle.argtypes = (wintypes.HANDLE,)

            class _Basic(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]

            class _Io(ctypes.Structure):
                _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount",
                                                           "OtherOperationCount", "ReadTransferCount",
                                                           "WriteTransferCount", "OtherTransferCount")]

            class _Extended(ctypes.Structure):
                _fields_ = [("BasicLimitInformation", _Basic), ("IoInfo", _Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                            ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                            ("PeakJobMemoryUsed", ctypes.c_size_t)]

            job = k32.CreateJobObjectW(None, None)
            if not job:
                return
            info = _Extended()
            info.BasicLimitInformation.LimitFlags = 0x2000   # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
            if ok and k32.AssignProcessToJobObject(job, int(proc._handle)):   # Popen's own handle (all access)
                self.handle, self._k32 = job, k32
            else:
                k32.CloseHandle(job)
        except Exception:
            self.handle = None

    def end(self) -> None:
        """End the script's process and every one it started."""
        if self.handle is not None:
            self._k32.TerminateJobObject(self.handle, 1)
        elif os.name == "nt":
            if self.proc.poll() is None:
                try:
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)], capture_output=True,
                                   timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except (subprocess.TimeoutExpired, OSError):
                    pass   # taskkill itself hung or is missing: the run says the process may still be there
        else:
            import signal
            try:
                os.killpg(self.proc.pid, getattr(signal, "SIGKILL", 9))
            except OSError:   # none of it left
                pass

    def close(self) -> None:
        if self.handle is not None:
            self._k32.TerminateJobObject(self.handle, 1)   # nothing the script started outlives its run
            self._k32.CloseHandle(self.handle)
            self.handle = None
        elif os.name != "nt":   # nor elsewhere: its process group (a program it left running held on to its port)
            self.end()


RECV_BYTES = 1 << 20   # what the script's stand-in sends is read a megabyte at a time
LISTEN_BACKLOG = 128   # connections of the stand-in waiting to be taken (a pool of processes connects at once)
MAX_OUTPUT = 20 * 2 ** 20   # of what a script prints, kept in output.txt; the rest is read, left out, and said


class _Output:
    """What a script prints, into output.txt: MAX_OUTPUT at most (a script printing in a loop all night had no end to
    it), then how much more there was. Read from the script's pipe on a thread of its own, all of it, so the script
    never waits on a full pipe; a process it started that keeps the pipe open is not waited for at the end."""

    def __init__(self, path: Path, cap: Optional[int] = None):
        self.file = open(path, "wb")
        self.cap = MAX_OUTPUT if cap is None else cap
        self.kept = self.left = 0
        self.failed: Optional[str] = None   # why output.txt couldn't be written (its drive went away, a full disk)
        self.lock = threading.Lock()
        self.thread: Optional[threading.Thread] = None

    def read(self, stream: Any) -> None:
        self.thread = threading.Thread(target=self._copy, args=(stream,), daemon=True, name="kelvin-script-output")
        self.thread.start()

    def _copy(self, stream: Any) -> None:
        """What the script prints, into output.txt as it comes. The pipe is read to its end whatever the file says: a
        file that can't be written any more (a full disk, its drive gone) left the pipe unread, and the script froze in
        its next print(), the run with it, for good. What can't be kept is counted (close says how much)."""
        try:
            for chunk in iter(lambda: stream.read1(65536), b""):
                with self.lock:
                    room = self.cap - self.kept if not self.file.closed and self.failed is None else 0
                    part = chunk[:max(0, room)]
                    if part:
                        try:
                            self.file.write(part)
                            self.file.flush()   # the tail is read as the run ends; a person may look meanwhile
                        except (OSError, ValueError) as e:
                            self.failed = str(getattr(e, "strerror", None) or e or type(e).__name__)
                            part = b""
                    self.kept += len(part)
                    self.left += len(chunk) - len(part)
        except (OSError, ValueError):
            pass   # the pipe itself ended: the process did

    def close(self, wait: float = 5.0) -> None:
        if self.thread is not None:
            self.thread.join(wait)
        with self.lock:
            try:
                if self.left and self.failed is None:
                    self.file.write(("\n[Kelvin kept the first %s of what the script printed, and left out %s more]\n"
                                     % (_size(self.cap), _size(self.left))).encode("utf-8"))
            except (OSError, ValueError) as e:
                self.failed = str(getattr(e, "strerror", None) or e or type(e).__name__)
            try:
                self.file.close()
            except (OSError, ValueError) as e:   # its last bytes couldn't go: said with the rest (failed)
                self.failed = self.failed or str(getattr(e, "strerror", None) or e or type(e).__name__)

    def lost(self) -> Optional[str]:
        """What of the script's output couldn't be kept because output.txt couldn't be written, in words; None."""
        if self.failed is None:
            return None
        return "what the script printed could not all be kept: output.txt could not be written (%s), and %s of it " \
               "was left out" % (self.failed, _size(self.left))


def _size(n: int) -> str:
    return "%.1f MB" % (n / 2 ** 20) if n >= 2 ** 20 else "%d kB" % max(1, n // 1024)


class _Conn:
    """A connection of the script's stand-in, read a line at a time. A line can be a camera's whole frame (record() of
    an image): adding each piece to bytes, and looking for its end from the start each time, took 19 s for one
    72 MB point. The bytes grow in place, and the look goes on from where it stopped."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.buf = bytearray()
        self.looked = 0   # no line ends in buf before this
        self.ok = False
        self.child = ""   # a process the script started, in words ("its child process 4242 (python iv_child.py)")

    def lines(self, data: bytes) -> Iterator[bytes]:
        """The lines these bytes complete, each as it ends; what follows waits for the rest of its line."""
        self.buf += data
        while True:
            end = self.buf.find(b"\n", self.looked)
            if end < 0:
                self.looked = len(self.buf)
                return
            line = bytes(self.buf[:end])
            del self.buf[:end + 1]
            self.looked = 0
            yield line


class ScriptRun:
    """One run of a prepared script: its process, Kelvin's end of the connection to its stand-ins, and the record."""

    def __init__(self, gate: SafetyGate, prep: Prepared, store: RunStore, grants: Dict[str, Allowed],
                 allowed: Set[str], meta: Optional[Dict[str, Any]] = None, folder: Any = None,
                 busy: Optional[Callable[[str], None]] = None,
                 progress: Optional[Callable[[Dict[str, Any]], None]] = None, rehearsal: bool = False,
                 since: Optional[int] = None, queued: bool = False):
        self.gate, self.lab, self.prep = gate, gate.lab, prep
        # a rehearsal on the simulated lab (rehearse): nothing outside it, in a folder of its own, its waits skipped
        self.rehearsal = rehearsal
        # its grants are a queue's approval, given at the queue's start for the night, with nobody watching: they stand
        # as the queue's do (gate.standing), so a drive whose instrument has an alarm nobody has said Got it to asks a
        # person meanwhile, as a queue's scan does (gate.alarm_open), and so does an action read ahead
        self.queued = queued
        # the gate's stops as they were when the run was asked for (the tool's call, the queue picking it): a Stop
        # since then, while it was approved or while it was starting, stops it, or it never starts. None: as execute()
        # begins
        self.since = since
        self.gen: Optional[int] = None   # the stops this run began with (execute)
        self.killed = False   # it did not end after its stop, so Kelvin ended it
        self.kill_why = ""    # why, in words, with the real time it took
        self.outlived = False  # and its process was still there END_WAIT_S later (a call stuck in a maker's driver)
        self.pid: Optional[int] = None
        self.bye_at = 0.0     # when its main script said it ended (bye): its process should end soon after
        self.store, self.grants, self.meta, self.folder = store, grants, dict(meta or {}), folder
        # auto mode approved it, no person (its record's approved: auto_cover): what the gate can't check that its
        # reading missed asks a person as it comes, as nobody's yes covers it (an address outside the lab it works out
        # as it runs, a socket too; a maker's library another loads)
        self.auto = self.meta.get("approved") == "auto mode"
        self.told: List[str] = []   # what its preflight couldn't read (a script that drives nothing): its record's warnings
        self.low = False   # its folders labelled for Windows' low integrity, where it lowers itself (_label)
        # unknown addresses a person allowed, as VISA resources however they are spelled (the approval's serial://COM5
        # is the script's COM5 or ASRL5::INSTR), and makers' libraries, by name
        self.allowed = {a if a in OPAQUE else canonical(a) for a in allowed}
        # and the serial ports among them as this computer resolves them (a link and its port are one port)
        self.allowed_ports = {r for r in (_real_port(a) for a in allowed) if r}
        self.busy = busy or (lambda text: None)
        self.progress = progress   # told of the run as it goes, as RunEngine.progress is: the live views follow it
        self.token = secrets.token_hex(16)
        self.stopping: Optional[str] = None  # why the run is stopping
        self.failed: Optional[str] = None    # the gate's refusal (or a person's no) that stopped it
        self.touched: Dict[str, None] = {}   # drives it set, in order
        self.tripped: Optional[str] = None   # the drive whose guard tripped (its clean-up holds temperature and field)
        self.unparsed: Dict[str, None] = {}  # instruments a drive command went to that the gate couldn't read
        self.opened: Dict[str, str] = {}     # lab instrument -> the address the script opened it at
        self.passed: List[str] = []          # what it opened past the gate (a person allowed it)
        self.reached: List[str] = []         # what it did past the gate that nobody was asked about (_noted)
        self._hellos = 0                     # its processes that said hello: after the first, a child's (Q179)
        self._from: Optional[_Conn] = None   # the connection whose request is being answered
        self.through: List[str] = []         # makers' libraries it loaded on the way, let through with the run
        self.bye: Dict[str, Any] = {}
        self.n_commands = 0
        self.state: Dict[str, Any] = {}      # what the script set, as it is now
        self.set_values: Dict[str, List[Any]] = {}   # every value it set each setting to
        self.got: Dict[str, None] = {}               # what it read through kelvin's lab.get
        self.reading: Dict[str, Any] = {}    # readings since its last change
        self.read_keys: Dict[str, None] = {}
        # each guard reading's values as the script read them (a gate's leakage), to tell its column among the script's
        # own names (analysis.guard_columns); None: the lab's guard readings, not looked up yet
        self.guard_reads: Dict[str, List[float]] = {}
        self._guard_keys: Optional[Set[str]] = None
        self.first: Dict[str, str] = {}      # each setting's value in the first row it is in
        self.changed: Dict[str, None] = {}   # the settings a later row has another value of: the run's axes
        self.units: Dict[str, str] = {}      # each column's unit: its card's, or the one an experiment names
        self.rows: List[Dict[str, Any]] = []
        # an experiment's rows are its own (kelvin's record), never Kelvin's from its settings and readings
        self.explicit = prep.found.experiment
        self.kinds: Dict[str, str] = {}             # its recorded columns, each scalar, trace, image or text
        # what each reading and setting was last, as the script read or set it (lab.get; lab.set: the value asked
        # for and the value set), and each recorded column's readings or settings it equalled in every row
        # (_follow): its unit and its source are decided from them in one place (_column_units)
        self.latest: Dict[str, List[Any]] = {}
        self.follows: Dict[str, _Follow] = {}
        self.trace_units: Dict[str, Dict[str, str]] = {}   # trace(unit=, x_unit=) as the script gave them
        self.has_x: Set[str] = set()   # the traces it recorded with their x (trace(x=...))
        self.axes: Optional[List[str]] = None       # its axes, as it named them (kelvin's columns)
        # an experiment's live inputs, as they are now: a person or the chat changes them while it runs (set_live)
        self.live: Dict[str, Any] = dict(prep.live)
        # read ahead, but not read by the experiment yet: its own default (the value its code gives) takes over at its
        # first read, unless a person changed it before then
        self._unread_live: Set[str] = set(prep.live)
        self.live_changes: List[Dict[str, Any]] = []
        self._live_lock = threading.Lock()
        self._log_lock = threading.Lock()   # commands.jsonl: the script's requests, and set_live from elsewhere
        self.ended = False
        self.held: Dict[str, List[str]] = {}   # errors the gate read from an instrument, for the script's own query
        self.reported = 0                      # commands an instrument reported an error for
        self.rec: Any = None
        self.rec_id: Optional[str] = None
        self.commands_file: Any = None
        # why its record couldn't be written (its data, its command log): the run stops, as a plan's does (_unwritten)
        self.record_trouble: Optional[str] = None
        self.lingered = False   # its main script ended, but its process kept running: Kelvin ended it (execute)
        self.t0 = self.last_activity = time.monotonic()
        self.stop_at = 0.0
        self._shown = 0.0
        self._last = ""

    # ---------------------------------------------------------------- recording

    def _flush(self) -> None:
        """The readings since the script's last change, as one row of its record. One its record can't take (its
        folder's drive went away, a full disk) stops the run (_unwritten), never the script's command that came with
        it: a row that raised gave the script an error for a command that had reached the instrument, and every row
        after it raised as well."""
        if not self.reading or self.explicit:
            return
        reading, self.reading = self.reading, {}
        row = {"i": len(self.rows), "t": reading.pop("_t", round(time.monotonic() - self.t0, 6))}
        row.update((k, v) for k, v in self.state.items() if _number(v))
        row.update(reading)
        if self.rec is not None:
            if self.record_trouble is not None:
                return   # the run stops: what it reads meanwhile isn't kept
            try:
                self.rec.add(row)
            except OSError as e:
                self._unwritten(e)
                return
        self.rows.append(row)
        for k in self.state:
            if k in row and self.first.setdefault(k, repr(row[k])) != repr(row[k]):
                self.changed[k] = None
        if self.rec is not None:
            self._emit(event="point", run_id=self.rec_id, done=len(self.rows), total=None, row=row, eta_s=None,
                       columns=self._columns())   # its axes and readings so far: they grow as it runs

    def _label(self, run_dir: Path) -> None:
        """Windows, a run auto mode approved: its two folders (its run's, its kelvin_ folder) labelled Windows' low
        integrity, as run_python's scratch folder is, so the process, which lowers itself there before its fence goes
        up, may write in them and Windows itself refuses its writes anywhere else, h5py's or SQLite's own C code's too
        (a review of 2026-11-15). The kelvin_ folder keeps its label. Not done (another system, or the call failed): said
        in the run's record, and the fence alone guards what it writes. Nor on a network share or a drive with no
        access lists (sandbox.low_problem): over SMB Windows refuses every low-integrity write, the labelled folder's
        too, and FAT takes no label, so the run would fail at its first write (a final review of 2026-11-15)."""
        self.low = False
        if self.prep.fenced != "auto" or self.rehearsal or os.name != "nt":
            return
        from .sandbox import _label_low, low_problem
        own = self.prep.own
        folders = [run_dir] + ([own.folder] if own is not None and own.folder else [])
        where = [w for w in (low_problem(f) for f in folders) if w]
        if where:
            self.told.append("low integrity can't be used here (%s: on a network share, or a FAT drive, Windows "
                             "refuses a low-integrity process's writes there): the fence alone guards what it writes"
                             % "; ".join(where))
            return
        whys = [w for w in (_label_low(run_dir), _label_low(own.folder) if own is not None and own.folder else
                            "no folder of Kelvin's") if w]
        if whys:
            self.told.append("Windows' low integrity couldn't be set on its folders (%s): the fence alone guards what "
                             "it writes" % "; ".join(whys))
        else:
            self.low = True

    def _pin(self, run_dir: Path) -> Optional[str]:
        """Kelvin's own modules the script imports (prep.own), as its card showed them or auto mode read them: a copy
        of each kept with the run (modules/, which the card of a later run shows what changed since), and each file
        still those bytes as the run starts; why not, else None (a review of 2026-11-15: only script.py was pinned, so
        a module changed after its card ran as it was then)."""
        own = self.prep.own
        if own is None or not own.modules or self.rehearsal:
            return None
        for path, text, sha in own.modules:
            rel = _rel(path, self.prep.path.parent)
            try:
                target = run_dir / "modules" / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            except OSError as e:
                self._unwritten(e, "a copy of %s" % rel)
            try:
                now = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError as e:
                return "script not run: %s, which it imports, can't be read now (%s)" % (rel, e.strerror or e)
            if now != sha:
                return ("script not run: %s, which it imports, changed after Kelvin read it, so it isn't what was "
                        "approved: run it again for a card of it as it is now" % rel)
        return None

    def _unwritten(self, e: BaseException, what: str = "its data") -> None:
        """The run's record couldn't be written (its folder's drive or network share went away, a full disk): the run
        stops, as a plan's does (the serving loop begins it), said once, with an alarm a person says Got it to. The
        script's own clean-up and Kelvin's way back to safe still go (execute): a run-folder error that raised there
        skipped them, and a stopped script's source stayed on."""
        if self.record_trouble is not None:
            return
        where = self.rec.path if self.rec is not None and getattr(self.rec, "path", None) else "its folder"
        why = getattr(e, "strerror", None) or str(e) or type(e).__name__
        self.record_trouble = "%s could not be written to %s (%s)" % (what, where, why)
        try:
            if self.rec is not None and not getattr(self.rec, "alarmed", False):
                self.rec.alarmed = True
                self.gate._raise_alarm("record", str(where), "Run %s: %s. Is that drive or network folder there, "
                                       "with room?" % (self.rec_id, self.record_trouble))
        except Exception:   # the alarm is a help: the run stops all the same
            pass

    def _emit(self, **event: Any) -> None:
        if self.progress is not None:
            try:
                self.progress(event)
            except Exception:
                pass   # a broken display must never stop an experiment

    def _seen(self, key: str, value: Any, how: str) -> None:
        """A value the script set or read through the gate, as Kelvin's latest of it: a reading from elsewhere while
        the run has the instrument says that (get_value, lab_status), not the value from before the run."""
        if self.rec is not None and isinstance(value, (int, float, str, bool)):
            self._emit(event="value", run_id=self.rec_id, key=key, value=value, how=how)

    def _note_set(self, key: str, value: Any) -> None:
        self._seen(key, value, "set by the run")
        self.set_values.setdefault(key, []).append(value)   # an output it turned up is never "at 0" (analysis.dark)
        if key in self.state and self.state[key] == value:
            return
        self._flush()
        self.state[key] = value

    def _note_read(self, inst: Any, command: str, reply: str) -> None:
        if self.explicit:
            return
        for spec in inst.card.getters:
            try:
                hit = spec.get_cmd.match(command)
            except Exception:
                continue
            if hit is None:
                continue
            if not spec.numeric or spec.set_cmd is not None:   # a setting read back is not a measurement
                return
            try:
                value = spec.from_wire(reply)
            except (ValueError, TypeError):
                return
            if not _number(value):
                return
            key = "%s.%s" % (inst.name, spec.name)
            self._seen(key, value, "measured by the run")
            if key in self.reading:
                self._flush()
            if not self.reading:
                self.reading["_t"] = round(time.monotonic() - self.t0, 6)
            self.reading[key] = value
            self.read_keys[key] = None
            return

    def _columns(self) -> Dict[str, Any]:
        if self.explicit:   # an experiment's: the axes it named, else the first column it recorded
            scalars = [k for k, kind in self.kinds.items() if kind == "scalar"]
            axes = [k for k in (self.axes if self.axes is not None else scalars[:1]) if k in self.kinds]
            decided = self._column_units()

            def measure(k: str, kind: str) -> Dict[str, Any]:
                m = {"key": k, "unit": decided.get(k, ("", "", ""))[1], "kind": kind}
                if kind == "trace" and decided.get(k, ("", "", ""))[2]:
                    m["x_unit"] = decided[k][2]
                return m
            return {"axes": [{"key": k, "unit": decided.get(k, ("", "", ""))[1], "kind": "instrument"} for k in axes],
                    "measures": [measure(k, kind) for k, kind in self.kinds.items() if kind != "text" and k not in axes]}

        def unit(key: str) -> str:
            if key not in self.units:
                try:
                    self.units[key] = self.lab.resolve(key)[1].unit
                except KeyError:
                    self.units[key] = ""
            return self.units[key]
        return {"axes": [{"key": k, "unit": unit(k), "kind": "instrument"} for k in self.state if k in self.changed],
                "measures": [{"key": k, "unit": unit(k), "kind": "scalar"} for k in self.read_keys]}

    def _log(self, **entry: Any) -> None:
        self.n_commands += 1
        self._write(entry)
        now = time.monotonic()
        if now - self._shown > 0.5:
            self._shown = now
            self.busy("script %s: %s%d commands%s" % (self.prep.name, "stopping, " if self.stopping else "",
                                                     self.n_commands, ", " + self._last if self._last else ""))

    def _write(self, entry: Dict[str, Any]) -> None:
        """One line of commands.jsonl. One it can't take stops the run (_unwritten), never the command it is about,
        which has reached the instrument."""
        with self._log_lock:
            if self.commands_file is not None and not self.commands_file.closed and self.record_trouble is None:
                entry["t"] = round(time.monotonic() - self.t0, 4)
                try:
                    self.commands_file.write(json.dumps(entry, default=str) + "\n")
                except (OSError, ValueError) as e:
                    self._unwritten(e, "its command log")

    # ---------------------------------------------------------------- live inputs

    def set_live(self, name: str, value: Any, by: str = "agent") -> Tuple[Any, Any]:
        """Change one of the experiment's live inputs while it runs (the experiment reads it with kelvin's live): (what
        it was, what it is now). Never touches the gate or the lab: a value that moves a drive passes the gate when the
        experiment applies it. KeyError: no such input; ValueError: a value it can't take; RuntimeError: the run is
        over."""
        if self.ended:
            raise RuntimeError("run %s has ended" % (self.rec_id or self.prep.name))
        with self._live_lock:
            if name not in self.live:
                raise KeyError("%s has no live input %s (it has: %s)" % (
                    self.prep.name, name, ", ".join(self.live) or "none"))
            before = self.live[name]
            after = _live_value(name, before, value)
            self.live[name] = after
            self._unread_live.discard(name)   # the experiment reads this, not its own default
            change = {"name": name, "value": after, "before": before, "by": by,
                      "t": round(time.monotonic() - self.t0, 4)}
            self.live_changes.append(change)
        self._write({"action": "live", "live": name, "value": after, "before": before, "by": by, "ok": True})
        self.gate.log.write("live", by=by, run=self.rec_id, plan=self.prep.name, name=name, value=after,
                            before=before)
        return before, after

    def _live(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        name = str(msg.get("name") or "")
        with self._live_lock:
            if name not in self.live or name in self._unread_live:   # its first read: the experiment's own default
                self.live[name] = msg.get("default")
                self._unread_live.discard(name)
            return {"value": self.live[name]}

    # ---------------------------------------------------------------- what the stand-ins ask

    @contextmanager
    def _quiet(self) -> Iterator[None]:
        """While stopping: nothing approved holds and nobody is asked, so only moves toward safe go through."""
        if not self.stopping:
            yield
            return
        approver = self.gate.approver
        self.gate.approver = _Declines("the script's run is stopping (%s)" % self.stopping)
        try:   # and what the gate sends unasked that could move a drive away from safe (a reset) is refused
            with self.gate.preapproved({}), self.gate.toward_safe_only("the script's run is stopping (%s)"
                                                                       % self.stopping):
                yield
        finally:
            self.gate.approver = approver

    @contextmanager
    def _keeping_errors(self, inst: Any, caught: List[str]) -> Iterator[None]:
        """The gate reads an instrument's error queue after a command; what it reads is kept for the script's own
        error query, which would otherwise find the queue empty."""
        own = inst.instrument_error

        def kept() -> Optional[str]:
            err = own()
            if err:
                caught.append(err)
                self.held.setdefault(inst.name, []).append(err)
            return err
        inst.instrument_error = kept
        try:
            yield
        finally:
            del inst.instrument_error

    def _stop_pressed(self) -> bool:
        """Whether a wait the script is in ends now: a Stop since the run began. Once it is stopping, its own
        clean-up's waits go on, until MAX_GRACE_S after the stop (when Kelvin ends it anyway)."""
        if self.stopping:
            return time.monotonic() - self.stop_at > MAX_GRACE_S
        return self.gen is not None and self.gate.stop_generation != self.gen

    @contextmanager
    def _patience(self, inst: Any, timeout_ms: Optional[float], command: Optional[str] = None) -> Iterator[None]:
        """A reading the script waits longer for than Kelvin's connection would (its own timeout). command: the query
        it sent through the gate; *OPC? (LONG_WAIT), then awaited a moment at a time (the connection's
        query_waiting), so a person's Stop ends the wait within a second instead of when the script's timeout would
        have (a VNA's sweep: ten minutes), the instrument cleared so its late answer is never taken for another's."""
        backend = inst.backend
        res = getattr(backend, "res", None)
        lock = getattr(backend, "lock", None)
        if not timeout_ms or res is None or lock is None:
            yield
            return
        with _held(inst, lock):
            # the session as it is now that the connection is this run's: one made anew meanwhile (a reconnect) has
            # its own, and the script's longer timeout goes to it, never to the one set aside
            if inst.backend is not backend:
                yield
                return
            res = getattr(backend, "res", None)
            if res is None:
                yield
                return
            before = getattr(res, "timeout", None)
            longer = False
            try:
                if before is not None and float(timeout_ms) > before:
                    res.timeout = float(timeout_ms)
                    longer = True
            except (TypeError, ValueError):
                before = None
            waiting = getattr(backend, "query_waiting", None)
            sliced = longer and waiting is not None and command is not None and \
                LONG_WAIT.match(command) is not None and hasattr(backend, "__dict__")
            own = backend.__dict__.get("query") if sliced else None   # one put there already stays (a test's)
            if sliced:
                plain, me, seconds, inside = backend.query, threading.get_ident(), float(timeout_ms) / 1000.0, []

                def query(cmd: str, *args: Any, **kwargs: Any) -> Any:
                    # this query, on this thread; anything else (query_waiting's own plain query) as ever
                    if inside or threading.get_ident() != me or str(cmd).strip() != str(command).strip():
                        return plain(cmd, *args, **kwargs)
                    inside.append(cmd)
                    try:
                        return waiting(cmd, seconds, self._stop_pressed)
                    finally:
                        inside.pop()
                backend.query = query
            try:
                yield
            finally:
                if sliced:
                    if own is None:
                        backend.__dict__.pop("query", None)
                    else:
                        backend.query = own
                if before is not None:
                    try:
                        res.timeout = before
                    except Exception:
                        pass

    @staticmethod
    def _bus_free(inst: Any) -> None:
        """A direct exchange with an instrument whose bus is hung (adapters.BUSES) fails at once, as Kelvin's own
        exchanges on it do, instead of waiting it out."""
        check = getattr(inst.backend, "_bus_ok", None)
        if check is not None:
            try:
                check()
            except Exception as e:
                raise _Refuse(str(e), stop=False) from None

    @contextmanager
    def _direct(self, res: Any, bulk: bool = False) -> Iterator[None]:
        """The script's own exchange with a session (a read, a binary block, a clear): a person's Stop ends the wait
        for it at once, the call going on in the driver (its late reply dropped before the next command: _missed); and
        a transfer its timeout doesn't bound (a block, a raw read) may take as long as one does (adapters.long_calls)."""
        with stoppable(self._stop_pressed), (long_calls(res) if bulk else contextlib.nullcontext()):
            yield

    @staticmethod
    def _missed(backend: Any, e: BaseException) -> None:
        """After a direct exchange that ran out of time, or whose wait a Stop ended: the reply the instrument may still
        send is dropped before the next command (the connection's _timed_out), never taken for a later command's."""
        from .instrument import Stopped
        if isinstance(e, Stopped) and hasattr(backend, "owed"):
            backend.owed = True
            return
        mark = getattr(backend, "_timed_out", None)
        if mark is not None and timed_out(e):
            try:
                mark()
            except Exception:
                pass

    @staticmethod
    def _in_step(inst: Any) -> None:
        """Before a direct exchange that sends a command (a binary block's query or write), with the connection's lock
        held: what the instrument still owes from an exchange that ran out of time is dropped first (the connection's
        _settle), as before Kelvin's own commands; raises while it isn't back in step."""
        settle = getattr(inst.backend, "_settle", None)
        if settle is not None:
            settle()

    def _as_script(self, by: str = "script:") -> Any:
        """Its commands and cards in the lab's record: the script's, by its name and its run, as a plan's steps are
        its plan's (they were filed under "agent", with no run); by "abort:", its way back to safe after a stop."""
        return self.gate.acting_as(by + self.prep.name, run=self.rec_id)

    def _asking(self, instr: str, sends: str, key: str = "", value: Any = _NO, approved_action: bool = False) -> Any:
        """A card its command raises as it runs says first which script and run asks, what it sends, what its card
        approved for that setting (key; "": on that instrument), and why it asks: beyond that, or, for a value inside
        it (value, as the script sends it) or an action read ahead (approved_action) in a queued run, an alarm on the
        instrument nobody has said Got it to, as a queue's ranges don't stand then (gate.standing, gate.alarm_open).
        "Approve drive change on smu?" read as a stray change, with nothing of the script (Alex, 2026-12-22); and an
        alarm's card said "beyond" of 1 V inside 0 … 1 V (review of 0.3.62): its first line is the phone's notice."""
        approved = []
        for k, allowed in self.grants.items():
            if k == key or not key and k.split(".", 1)[0] == instr:
                try:
                    approved.append("%s %s" % (k, allowed.show(self.lab.resolve(k)[1])))
                except (KeyError, ValueError, TypeError):
                    approved.append(k)
        inside = approved_action
        if key in self.grants and value is not _NO:
            try:
                inside = self.grants[key].covers(self.lab.resolve(key)[1].coerce(value))
            except Exception:   # a value the gate refuses: never inside
                inside = False
        inst = self.lab.instruments.get(instr)
        spec = inst.card.params.get(key.partition(".")[2]) if key and inst is not None else None
        alarm = self.gate.alarm_open(inst, spec, acting=approved_action) if inside and self.queued and \
            inst is not None else None
        run = "" if self.rehearsal or not self.rec_id else " (run %s)" % self.rec_id
        said = ", ".join(approved) or "nothing for %s" % (key or instr)
        why = "which its run's card approved (%s), but %s" % (said, alarm) if alarm else \
            "beyond what its run's card approved (%s)" % said
        child = getattr(self._from, "child", "") if self._from is not None else ""
        return self.gate.asking_for("Script %s asks as it runs" % self.prep.name, "%s%s%s %s as it runs, %s" % (
            self.prep.name, run, ", through %s," % child if child else "", sends, why))

    def _value_words(self, name: str, param: str, value: Any) -> str:
        """A value the script sets, in its setting's unit where the lab knows it (9 V), else as it came."""
        try:
            spec = self.lab.instrument(name).spec(param)
            return spec.show(spec.coerce(value))
        except Exception:   # refused by the gate as it is set: said as it came
            return repr(value)

    def _instrument(self, msg: Dict[str, Any]) -> Any:
        name = str(msg.get("instrument") or "")
        if name not in self.opened:
            raise _Refuse("%s is not open: the script opens it first" % name, stop=False)
        return self.lab.instrument(name)

    def _command(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        return self._command_to(self._instrument(msg), msg)

    def _command_to(self, inst: Any, msg: Dict[str, Any]) -> Dict[str, Any]:
        text = str(msg.get("command") or "").strip()
        if not text:
            return {"reply": None}
        replies: List[str] = []
        enq = bool(inst.card.connection.get("enq"))
        parts = split_compound(text) or [text]
        if len(parts) > 1 and not re.search(r"[\r\n]", text) and any(
                ";" in s.set_cmd.text and s.set_cmd.match(text) is not None for s in inst.card.setters):
            parts = [text]   # the card's own setting is a chain: split, its first part asked as unlisted, its second
            # rewritten to a command the script never sent
        for part in parts:
            held = self.held.get(inst.name)
            if held and inst.card.error_query is not None and inst.card.error_query.match(part) is not None:
                replies.append(held.pop(0))   # an error Kelvin read after the script's command: the script's to read
                self._log(instrument=inst.name, command=part, action="read", ok=True, reply=replies[-1],
                          message="an error the instrument reported earlier, kept for the script")
                continue
            caught: List[str] = []
            asks = is_query(part, enq)
            setting, wire = _setter(inst.card, part)   # the setting it sets, when its card says (its card's approval)
            value: Any = _NO
            if setting is not None:
                try:
                    value = setting.from_wire(wire)
                except Exception:   # one the gate can't read either: it asks as beyond
                    value = _NO
            with self._quiet(), self._patience(inst, msg.get("timeout") if asks else None, part if asks else None), \
                    self._keeping_errors(inst, caught), self._asking(inst.name, "sends %r" % part, "%s.%s" % (
                        inst.name, setting.name) if setting is not None else "", value):
                r = self.gate.raw(inst.name, part)
            self._log(instrument=inst.name, command=part, action=r.action, ok=r.ok, message=r.message,
                      reply=r.value if r.action == "read" and isinstance(r.value, str) and len(r.value) < 200
                      else None)
            if r.ok and r.action in ("set", "no-change") and "." in r.target:
                key = r.target
                _, spec = self.lab.resolve(key)
                if spec.is_drive:
                    self.touched[key] = None
                self._note_set(key, r.value)
                self._latest(key, _plain(r.value))
                self._last = r.message
            elif r.ok and r.action == "read":
                replies.append(str(r.value))
                self._note_read(inst, part, str(r.value))
            elif r.ok and r.action == "sent" and r.message.endswith("(approved)"):
                self.unparsed[inst.name] = None   # a drive's command the gate could not read: a person let it go
            if not r.ok:
                self._saw_trip(r)
                spec, _ = _setter(inst.card, part)
                if r.action in STOPS or (spec is not None and spec.is_drive):
                    raise _Refuse(r.message, stop=True)   # a drive Kelvin can't vouch for: the run ends
                if caught or "may have refused or clipped" in r.message:
                    self.reported += 1   # the instrument refused a setting, as it would have without Kelvin: the
                    continue             # script goes on, and its own error query reads the error
                raise _Refuse(r.message, stop=False)   # the connection failed: the script gets the error, as from pyvisa
        if replies:
            return {"reply": ";".join(replies)}
        if msg.get("query"):   # a query the gate did not read as one (no ?): the instrument's answer, read
            return {"reply": self._read_back(inst, msg)}
        return {"reply": None}

    def _read_back(self, inst: Any, msg: Dict[str, Any], raw: bool = False, count: int = 0) -> Any:
        backend = inst.backend
        res = getattr(backend, "res", None)
        if res is None:
            if raw:
                raise _Refuse("%s has no reply waiting" % inst.name, stop=False)
            return ""
        self._bus_free(inst)
        with self._patience(inst, msg.get("timeout")), _held(inst, backend.lock):
            res = backend.res
            try:
                with self._direct(res, bulk=True):   # a reply read to its end may be long (an ASCII trace): each chunk within its timeout
                    if count:
                        data = res.read_bytes(count, break_on_termchar=bool(msg.get("break_on_termchar")))
                    elif raw:
                        data = res.read_raw()
                    else:
                        data = res.read()
            except Exception as e:
                self._missed(backend, e)
                raise _Refuse("%s: %s" % (inst.name, e), stop=False) from None
        self._log(instrument=inst.name, command="(read)", action="read", ok=True, message="")
        if raw or count:
            return base64.b64encode(bytes(data)).decode("ascii")
        return str(data).strip()

    def _classify(self, inst: Any, command: str) -> Optional[str]:
        """For a command whose value Kelvin can't read (a binary block): why it can't go, or None. Only one command:
        a block's command chained to others (SOUR:VOLT:RANG?;:SOUR:VOLT 150;:OUTP ON, or after a line break) was
        judged by its first and sent whole, the source ending at 150 V on a lab limited to 10 V."""
        card = inst.card
        if len(split_compound(command)) > 1 or re.search(r"[\x00-\x1f\x7f]", command.strip()):
            return ("%r holds more than one command: a binary block's goes alone (send the others as plain writes, "
                    "each checked)" % command)
        for b in card.blocked:
            if b.match(command) is not None:
                return "%r is blocked on %s" % (command, inst.name)
        spec, _ = _setter(card, command)
        if spec is None:
            for s in card.drives:
                if s.set_cmd is not None and self.gate._prefix(s).match(command) is not None:
                    spec = s
                    break
        if spec is not None and spec.is_drive:
            return ("%r sends a block of values to drive %s.%s, which Kelvin can't check against its limits"
                    % (command, inst.name, spec.name))
        return None

    # ---------------------------------------------------------------- kelvin's record: an experiment's own rows

    def _record(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        given = msg.get("row")
        if not isinstance(given, dict):
            raise _Refuse("record takes columns: record(V=v, I=i)", stop=False)
        n = len(self.rows)
        row: Dict[str, Any] = {"i": n, "t": round(time.monotonic() - self.t0, 6)}
        sources = msg.get("sources") if isinstance(msg.get("sources"), dict) else {}
        for key, value in given.items():
            key = str(key)
            if key in ("i", "t"):
                raise _Refuse("i and t are Kelvin's own columns", stop=False)
            if isinstance(value, dict) and value.get("kelvin") == "trace":
                row[key], kind = list(value.get("values") or []), "trace"
                if value.get("x") is not None:
                    row[key + ".x"] = value["x"]
                    self.has_x.add(key)   # an x unit means something only for a trace recorded with its x
                said = {u: str(value[u]) for u in ("unit", "x_unit") if value.get(u) is not None}
                if said:   # trace(unit=, x_unit=): the script's own word, as columns(units=) is
                    self.trace_units.setdefault(key, {}).update(said)
                self._follow(key, row[key], sources.get(key) or value.get("source"))
            elif isinstance(value, list) and value and all(isinstance(r, list) for r in value):
                try:
                    row[key], kind = self._image(value, key, n), "image"
                except OSError as e:   # its frame couldn't be kept: as its record, the run stops
                    self._unwritten(e)
                    raise _Refuse("not recorded: %s" % self.record_trouble, stop=True)
            elif isinstance(value, list):
                row[key], kind = value, "trace"
                self._follow(key, value, sources.get(key))
            else:
                row[key], kind = value, "text" if isinstance(value, str) else "scalar"
                if _number(value):
                    self._follow(key, value, sources.get(key))
            self.kinds.setdefault(key, kind)
        if self.rec is not None:
            if self.record_trouble is not None:
                raise _Refuse("not recorded: %s" % self.record_trouble, stop=True)
            try:
                self.rec.add(row)
            except OSError as e:   # its folder's drive went away, a full disk: the run stops, as a plan's does
                self._unwritten(e)
                raise _Refuse("not recorded: %s" % self.record_trouble, stop=True)
        self.rows.append(row)
        if self.rec is not None:
            self._emit(event="point", run_id=self.rec_id, done=len(self.rows), total=None, row=row, eta_s=None,
                       columns=self._columns())
        return {}

    def _image(self, value: List[List[Any]], key: str, n: int) -> Any:
        """An image the experiment recorded, kept in the run's frames/ as a camera's frame is (frames.keep); as it came
        when the run has no folder, or there is no numpy to keep it with."""
        if self.rec is None or not self.rec.path:
            return value
        try:
            import numpy as np
        except ImportError:
            return value
        from . import frames
        folder = Path(self.rec.path)
        made = folder / ("recorded-%d.npy" % n)
        np.save(made, np.asarray(value, dtype=float))
        return frames.keep(made, folder, key, n)

    def _latest(self, key: str, *values: Any) -> None:
        """What a reading or setting is now, as the script read or set it: what a recorded column is matched against
        by value (_follow). A trace as a tuple."""
        kept = [tuple(_plain(v)) if isinstance(v, (list, tuple)) else v for v in values
                if _number(v) or (isinstance(v, (list, tuple)) and v)]
        if kept:
            self.latest[key] = kept

    def _follow(self, column: str, value: Any, source: Any) -> None:
        """One row of a recorded column, against the readings and settings it may record: the one kelvin.record named
        by the object (lab.get's, lab.set's very value), else every one whose value it equals now (the setting asked
        for or set, the reading read: float(v) after lab.set("smu.V", float(v)) is that voltage, Alex F242; a trace
        lab.get gave, copied into a numpy array, is that trace). Kept across rows as those it equalled in every row:
        an index that equals a sweep's 0 V in one row equals none in the next."""
        f = self.follows.setdefault(column, _Follow())
        if isinstance(source, str) and source:
            keys = {source}
            f.by_object = True
        else:
            v = tuple(_plain(value)) if isinstance(value, (list, tuple)) else value
            keys = {k for k, vals in self.latest.items() if any(_same_value(v, w) for w in vals)}
        f.keys = keys if f.keys is None else f.keys & keys
        # a count is whole numbers (an index, a repeat's number): only equal to a sweep of whole volts, never them
        f.whole = f.whole and _number(value) and float(value).is_integer()

    def _column_units(self) -> Dict[str, Tuple[Optional[str], str, str]]:
        """Each recorded column's reading or setting, its unit and (a trace's) x unit: (key or None, unit, x unit),
        decided here once for the run's columns, its live view, its analysis and its checks against the lab's
        interlocks (_keyed). The script's own word stands first (columns(units=...), "S21.x" for a trace's x;
        trace(unit=, x_unit=)); else the reading or setting it followed in every row (_follow), with that card's unit
        and, for a trace, its axis's unit (vna.S21: dB against Hz, as a plan's). A column that followed one only by
        an equal value, every value a whole number, takes it only when it is named for it (V for smu.V): a count
        (n = 0, 1, 2, 3 beside a sweep of 0, 1, 2, 3 V, repeated) is no voltage; one that followed several takes the
        one it is named for, or their unit when they share one."""
        out: Dict[str, Tuple[Optional[str], str, str]] = {}
        for column in self.kinds:
            f = self.follows.get(column)
            key, unit = self._followed(column, f) if f is not None else (None, "")
            given = self.trace_units.get(column, {})
            unit = self.units.get(column, given.get("unit", unit))
            x_unit = self.units.get(column + ".x", given.get("x_unit", self._axis_unit(key) if key else ""))
            out[column] = (key, unit, x_unit if self.kinds.get(column) == "trace" and column in self.has_x else "")
        return out

    @staticmethod
    def _named_for(column: str, key: str) -> bool:
        param = key.split(".", 1)[-1]
        return column.lower() in (key.lower(), param.lower(), key.replace(".", "_").lower())

    def _followed(self, column: str, f: "_Follow") -> Tuple[Optional[str], str]:
        """The one reading or setting a column records and its unit (_column_units): (None, "") when it is none."""
        if not f.keys:
            return None, ""
        named = [k for k in sorted(f.keys) if self._named_for(column, k)]
        if not f.by_object and not named and f.whole:
            return None, ""   # a count or a label that only equals a setting (n = 0, 1, 2 beside 0, 1, 2 V)
        if len(f.keys) == 1:
            key = next(iter(f.keys))
            return key, self._unit(key)
        if len(named) == 1:
            return named[0], self._unit(named[0])
        shared = {self._unit(k) for k in f.keys}   # several, alike in every row: theirs, when they share one
        return None, shared.pop() if len(shared) == 1 else ""

    def _axis_unit(self, key: str) -> str:
        """The unit of a trace reading's x: its card's axis (start, step or x values), as a plan's column has it."""
        spec = self._spec_of(key)
        if spec is None:
            return ""
        name = (spec.axis or spec.axis_step or (spec.x_values,))[0] if (spec.axis or spec.axis_step or
                                                                       spec.x_values) else None
        return self._unit("%s.%s" % (key.split(".", 1)[0], name)) if name else ""

    def _no_units(self) -> List[str]:
        """What the run's result says of its axes and traces whose unit Kelvin couldn't tell (a slope against a
        unitless V came out in A, not A/V: Alex, W043/W044), and how the script names one."""
        if not self.explicit:
            return []
        cols = self._columns()
        out = []
        bare = [a["key"] for a in cols.get("axes") or [] if not a.get("unit") and self.kinds.get(a["key"]) == "scalar"
                and a["key"] not in self.units]   # one it named without a unit (columns(units={"n": ""})) has none
        if bare:
            out.append("%s %s no unit: Kelvin couldn't tie %s to a reading or setting the run made; columns(units={%s}) "
                       "names %s" % (" and ".join(bare), "has" if len(bare) == 1 else "have",
                                     "it" if len(bare) == 1 else "them", ", ".join("%r: ..." % b for b in bare),
                                     "it" if len(bare) == 1 else "them"))
        for m in cols.get("measures") or []:
            if m.get("kind") != "trace":
                continue
            k = m["key"]
            given = self.trace_units.get(k, {})   # what the script said, even "" (linear power), stands unsaid
            missing = (["no unit"] if not m.get("unit") and k not in self.units and "unit" not in given else []) + (
                ["no x unit"] if not m.get("x_unit") and k + ".x" not in self.units and "x_unit" not in given and
                k in self.has_x else [])
            if missing:
                out.append("the trace %s has %s: trace(values, x=..., unit=..., x_unit=...) names %s" % (
                    k, " and ".join(missing), "it" if len(missing) == 1 else "them"))
        return out

    def _columns_named(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        axes, units = msg.get("axes"), msg.get("units")
        stated = msg.get("analysis")
        if isinstance(stated, dict):   # what the run is, for its analysis (context.stated): {type, x, signal}
            self.stated_analysis = {k: str(stated[k]) for k in ("type", "x", "signal") if stated.get(k)}
        if axes is not None:
            self.axes = [str(a) for a in axes]
        if isinstance(units, dict):   # its own word stands over a unit taken from a reading (_column_units)
            self.units.update((str(k), str(v)) for k, v in units.items())
        return {}

    # ---------------------------------------------------------------- kelvin.lab: instruments by name

    def _named(self, name: str) -> Any:
        """A lab instrument the experiment uses by name (kelvin.lab), as _open checks one the script opens."""
        if name not in self.lab.instruments:
            raise _Refuse("refused: the lab has no instrument %s" % name)
        away = self.lab.away(name)
        if away:
            raise _Refuse("refused: %s is %s" % (name, away))
        self.opened.setdefault(name, "kelvin.lab")
        return self.lab.instrument(name)

    @staticmethod
    def _key(msg: Dict[str, Any]) -> Tuple[str, str]:
        key = str(msg.get("key") or "")
        name, dot, rest = key.partition(".")
        if not dot or not name or not rest:
            raise _Refuse("refused: %r is not instrument.parameter" % key)
        return name, rest

    def _unit(self, key: str) -> str:
        spec = self._spec_of(key)
        return str(spec.unit or "") if spec is not None else ""

    def _spec_of(self, key: str) -> Any:
        try:
            return self.lab.resolve(key)[1]
        except KeyError:
            return None

    def _get(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        name, param = self._key(msg)
        self._named(name)
        r = self.gate.get(name, param)
        self._log(instrument=name, key=r.target, action=r.action, value=_plain(r.value) if r.ok else None, ok=r.ok,
                  message=r.message)
        if not r.ok:
            raise _Refuse(r.message, stop=r.action in STOPS)
        self.got[r.target] = None
        self._latest(r.target, _plain(r.value))
        if _number(r.value) and r.target in self._guarding():
            got = self.guard_reads.setdefault(r.target, [])
            if len(got) < 100000:
                got.append(float(r.value))
        spec = self._spec_of(r.target)
        self._seen(r.target, r.value, "read by the run" if spec is not None and spec.set_cmd is not None
                   else "measured by the run")
        return {"value": _plain(r.value)}

    def _guarding(self) -> Set[str]:
        """The readings that guard a drive in this lab (a gate's leakage current)."""
        if self._guard_keys is None:
            keys: Set[str] = set()
            for inst in self.lab.instruments.values():
                for param in inst.card.params:
                    try:
                        keys.update(g.key for g in inst.guards(param))
                    except Exception:   # an instrument without the lab's guards
                        continue
            self._guard_keys = keys
        return self._guard_keys

    def _set(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        name, param = self._key(msg)
        self._named(name)
        with self._quiet(), self._asking(name, "sets %s.%s to %s" % (name, param, self._value_words(
                name, param, msg.get("value"))), "%s.%s" % (name, param), msg.get("value")):
            r = self.gate.set(name, param, msg.get("value"), bool(msg.get("wait", True)))
        self._log(instrument=name, key=r.target, action=r.action, value=_plain(r.value), ok=r.ok, message=r.message,
                  **({} if r.ok else {"requested": _plain(msg.get("value"))}))   # value: where it stays
        spec = self._spec_of(r.target)
        if r.ok:
            if r.action in ("set", "no-change") and spec is not None:
                if spec.is_drive:
                    self.touched[r.target] = None
                self._note_set(r.target, r.value)
                self._latest(r.target, msg.get("value"), _plain(r.value))   # as asked for, and as set
                self._last = r.message
            return {"value": _plain(r.value)}
        self._saw_trip(r)
        raise _Refuse(r.message, stop=r.action in STOPS or (spec is not None and spec.is_drive))

    def _saw_trip(self, r: Any) -> None:
        """A guard's trip in a gate's result: the drive whose guard tripped, kept for the clean-up (_back_to_safe)."""
        if r.action == "tripped" and self.tripped is None:
            self.tripped = getattr(r, "tripped", None) or r.target

    def _act(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        name, act = self._key(msg)
        inst = self._named(name)
        key = "%s.%s" % (name, act)
        # an action read ahead is approved with the run, but never while it stops, nor under a queue's approval while
        # its instrument has an alarm nobody has said Got it to (gate.alarm_open)
        read = key in self.prep.found.actions and not self.stopping
        covered = read and not (self.queued and self.gate.alarm_open(
            inst, acting=bool(getattr(inst.card.actions.get(act), "drives", False))))
        with self._quiet(), self._asking(name, "does %s" % key, approved_action=read):
            r = self.gate.act(name, act, in_plan=covered)
        self._log(instrument=name, key=key, action=r.action, value=_plain(r.value), ok=r.ok, message=r.message)
        if not r.ok:
            raise _Refuse(r.message, stop=r.action in STOPS)
        card_action = inst.card.actions.get(act)
        if card_action is not None and card_action.drives:
            self.unparsed[name] = None   # a stopped or failed run sends it to its safe state
        return {"reply": _plain(r.value)}

    def handle(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        op = msg.get("op")
        if op == "get":
            return self._get(msg)
        if op == "set":
            return self._set(msg)
        if op == "act":
            return self._act(msg)
        if op == "raw":
            return self._command_to(self._named(str(msg.get("instrument") or "")), msg)
        if op == "live":
            return self._live(msg)
        if op == "sleep":   # a rehearsal's wait: the simulated lab's clock moves on, at once
            if not self.rehearsal:
                raise _Refuse("Kelvin's stand-in waits on the lab's clock only in a rehearsal", stop=False)
            self.lab.clock.sleep(max(0.0, float(msg.get("seconds") or 0)))
            return {}
        if op == "record":
            return self._record(msg)
        if op == "columns":
            return self._columns_named(msg)
        if op == "open":
            return self._open(str(msg.get("address") or ""), str(msg.get("kind") or "visa"))
        if op == "lookup":   # is this address a lab instrument? (pyvisa's resource_info); nothing opens
            return {"instrument": lab_name(self.lab, str(msg.get("address") or ""))}
        if op == "past":     # a way past the stand-ins its own process took (a raw socket, a device file, a program)
            return self._past(str(msg.get("address") or ""), str(msg.get("how") or ""), str(msg.get("why") or ""))
        if op == "noted":    # what a run a person approved unfenced did past the gate: kept in its record
            self._noted(str(msg.get("how") or ""), str(msg.get("what") or ""))
            return {}
        if op == "command":
            return self._command(msg)
        if op in ("read", "read_raw", "read_bytes"):
            inst = self._instrument(msg)
            if op == "read":
                return {"reply": self._read_back(inst, msg)}
            return {"raw": self._read_back(inst, msg, raw=True, count=int(msg.get("count") or 0))}
        if op == "query_binary":
            inst = self._instrument(msg)
            command = str(msg.get("command") or "")
            why = self._classify(inst, command)
            if why:
                raise _Refuse("refused: " + why)
            res = getattr(inst.backend, "res", None)
            if res is None:
                raise _Refuse("%s is simulated: it has no binary readings" % inst.name, stop=False)
            self._bus_free(inst)
            with self._patience(inst, msg.get("timeout")), _held(inst, inst.backend.lock):
                try:
                    with stoppable(self._stop_pressed):   # a Stop ends this wait too (its device clear, its identity)
                        self._in_step(inst)
                    with self._direct(inst.backend.res, bulk=True):
                        values = inst.backend.res.query_binary_values(
                            command, datatype=msg.get("datatype") or "f", is_big_endian=bool(msg.get("is_big_endian")),
                            header_fmt=msg.get("header_fmt") or "ieee",
                            expect_termination=msg.get("expect_termination", True),
                            data_points=int(msg.get("data_points") or 0), container=list)
                except Exception as e:
                    self._missed(inst.backend, e)
                    raise _Refuse("%s: %s" % (inst.name, e), stop=False) from None
            self._log(instrument=inst.name, command=command, action="read", ok=True, message="%d values" % len(values))
            return {"values": [float(v) for v in values]}
        if op == "write_binary":
            inst = self._instrument(msg)
            command = str(msg.get("command") or "")
            why = self._classify(inst, command)
            if why:
                raise _Refuse("refused: " + why)
            res = getattr(inst.backend, "res", None)
            if res is not None:
                self._bus_free(inst)
                with _held(inst, inst.backend.lock):
                    try:
                        with stoppable(self._stop_pressed):
                            self._in_step(inst)
                        with self._direct(inst.backend.res, bulk=True):
                            inst.backend.res.write_binary_values(command, list(msg.get("values") or []),
                                                                 datatype=msg.get("datatype") or "f",
                                                                 is_big_endian=bool(msg.get("is_big_endian")))
                    except Exception as e:
                        self._missed(inst.backend, e)
                        raise _Refuse("%s: %s" % (inst.name, e), stop=False) from None
            self._log(instrument=inst.name, command=command, action="sent", ok=True,
                      message="a block of %d values" % len(msg.get("values") or []))
            return {}
        if op == "clear":
            inst = self._instrument(msg)
            res = getattr(inst.backend, "res", None)
            if res is not None:
                with _held(inst, inst.backend.lock):
                    try:
                        with self._direct(res):
                            res.clear()
                    except Exception as e:
                        raise _Refuse("%s: %s" % (inst.name, e), stop=False) from None
            return {}
        if op == "stb":
            inst = self._instrument(msg)
            res = getattr(inst.backend, "res", None)
            if res is not None:
                with _held(inst, inst.backend.lock), self._direct(res):
                    return {"value": int(res.read_stb())}
            r = self.gate.raw(inst.name, "*STB?")
            return {"value": int(float(r.value)) if r.ok and r.value else 0}
        if op == "library":
            return self._library(str(msg.get("module") or ""))
        if op == "bye":   # its main script ended: its process ends next, unless a thread of its own keeps it going
            self.bye, self.bye_at = msg, time.monotonic()
            return {}
        raise _Refuse("Kelvin's stand-in asked for %r, which Kelvin does not know" % op, stop=False)

    def _ask(self, request: ApprovalRequest) -> bool:
        if self.stopping:
            return False
        return self.gate.ask(request)

    def _open(self, address: str, kind: str) -> Dict[str, Any]:
        """An address the script opens (kind: visa, serial, socket; device: a device file it opens as a file): a lab
        instrument's goes through its stand-in; any other once a person allows it (a socket that reaches no lab
        instrument needs nobody, in a run a person approved). In a run auto mode approved (self.auto) nobody's yes
        covers one outside the lab: the run ends there, as at its fence."""
        name = lab_name(self.lab, address) if address else None
        if name is not None and kind != "device":
            away = self.lab.away(name)
            if away:
                raise _Refuse("refused: %s is %s" % (name, away))
            self.opened.setdefault(name, address)
            return {"instrument": name}
        if self.rehearsal:
            raise _Refuse("refused: a rehearsal reaches only the simulated lab, not %s" % address)
        if same_device(self.lab, address) or behind(self.lab, address):   # another way into a lab instrument:
            raise _Refuse("refused: %s opens %s" % (self.prep.name, outside(self.lab, address)))   # never asked
        real = _real_port(address)
        if canonical(address) in self.allowed or (real is not None and real in self.allowed_ports):
            # a person allowed it (a port by its link, the link by its port: one port, asked once): said in its
            # record all the same, as one nobody was asked about is (a socket its card named went unrecorded)
            self._noted("socket" if kind == "socket" else "opened", address)
            return {}
        if self.auto:
            raise _Refuse(FENCE_REFUSED % ("opening %s, outside the lab" % address))
        if kind == "socket" and _plain_host(address):
            self._noted("socket", address)   # said in its record, never asked
            return {}   # a socket that reaches no lab instrument, in a run a person approved
        said = outside(self.lab, address)
        if kind == "visa" and _alias(address):   # never "not in this lab": it may be a lab instrument's other name
            said = ("%s, a name Kelvin can't read as an address (a VISA alias, as NI MAX keeps them, may name a lab "
                    "instrument): Kelvin can't tell which instrument it is, nor check what it sends there" % address)
        request = ApprovalRequest("Let %s open %s?" % (self.prep.name, address), [
            "%s opens %s, so it runs as the script wrote it" % (self.prep.name, said)])
        if not self._ask(request):
            raise _Refuse("declined: %s may not open %s%s" % (self.prep.name, address,
                                                               " (%s)" % request.note if request.note else ""))
        self.allowed.add(canonical(address))
        if real is not None:
            self.allowed_ports.add(real)
        self.passed.append(address)
        return {}

    def _past(self, address: str, how: str, why: str = "") -> Dict[str, Any]:
        """A way to an address past the stand-ins that the script's own process took (kelvin_shim._guard, in a run a
        person approved; how: socket.connect, socket.sendto, socket.sendmsg, device, visa): to a lab instrument, or
        another way into one (same_device, the Prologix adapter one is behind), it is refused and the run ends, as the
        gate never sees what goes there (a review of 2026-11-15: a raw _socket sent SLVL 4.5 to the lab's lock-in,
        and commands.jsonl had no record of it); any other goes as the stand-in's own way would (_open: a socket that
        reaches no lab instrument, a device or address outside the lab once a person allows it). how program: a program
        it starts that won't load the stand-in (address: its command line; why: why not), which a person allows."""
        if self.rehearsal:
            raise _Refuse("refused: a rehearsal reaches only the simulated lab, not %s" % address)
        if how == "program":
            return self._program(address, why)
        way = (_lab_device(self.lab, address) if how == "device" else lab_name(self.lab, address)) or \
            same_device(self.lab, address) or ", ".join(behind(self.lab, address))
        if way:
            raise _Refuse("refused: %s %s, which is the lab's %s, past Kelvin's stand-in, so the safety gate would "
                          "never see what goes there: a script reaches a lab instrument through pyvisa's "
                          "open_resource, pyserial, or a plain socket's connect" % (self.prep.name, PAST_HOW.get(
                              how, "reaches %s") % address, way))
        if how.startswith("socket."):
            return self._open(address, "socket")
        return self._open(address, "device" if how == "device" else "visa")

    def _noted(self, how: str, what: str) -> None:
        """What a run a person approved unfenced did past the gate, which nobody was asked about (kelvin_shim._guard:
        a program, native code, a file outside its folders; a socket to a host outside the lab): in commands.jsonl as
        it comes, and said in its result, its record's warnings and the lab's event log as it ends (Alex F245/F253/
        W048: cmd.exe, a socket, kernel32 and an outside file went unrecorded, and its summary said "no problems")."""
        said = PAST_NOTED.get(how, "%s") % str(what)[:300]
        if said in self.reached or len(self.reached) >= 50:
            return
        self.reached.append(said)
        self._write({"action": "past", "how": how, "what": str(what)[:300], "ok": True, "message": said})

    def _program(self, line: str, why: str) -> Dict[str, Any]:
        """A program the script starts that won't load Kelvin's stand-in (kelvin_shim._guard: a Python started with -I,
        -E or -S, an embeddable one, one whose environment was read before the stand-in could be put in it): what it
        sends to an instrument skips the gate, so a person is asked, once for each command line. In a run auto mode
        approved nobody's yes covers it (its fence refuses programs anyway)."""
        if line in self.allowed:
            return {}
        if self.auto:
            raise _Refuse(FENCE_REFUSED % ("starting %s" % line))
        short = command_title(line)
        request = ApprovalRequest("Let %s start %s?" % (self.prep.name, short), [
            "%s starts %s: %s, so what it sends to the lab's instruments skips the safety gate, and Kelvin can't check "
            "it" % (self.prep.name, short, why or "it doesn't load Kelvin's stand-in")] + (
            ["Its whole command line:", _block(line, self.prep.path)] if short != line else []))
        if not self._ask(request):
            raise _Refuse("declined: %s may not start %s%s" % (self.prep.name, short,
                                                               " (%s)" % request.note if request.note else ""))
        self.allowed.add(line)
        self.passed.append(line)
        return {}

    def _library(self, module: str) -> Dict[str, Any]:
        """A maker's library the reading missed (one another loads, as pylablib loads pyusb and nidaqmx, or an import
        the script builds): it drives nothing itself, and the run a person approved is what uses it, so Kelvin lets it
        through with the run, in the chat and the record, never waiting for anyone. Not while the run stops, and never
        in a rehearsal (nobody approved one); in a run auto mode approved (self.auto), whose fence refuses it too, no
        person's yes covers it, so the run ends there."""
        if self.rehearsal:
            raise _Refuse("refused: a rehearsal reaches only the simulated lab, so it may not use %s" % module)
        if module in self.allowed:
            return {}
        if self.stopping:
            raise _Refuse("declined: %s may not use %s as it stops" % (self.prep.name, module))
        if self.auto:
            raise _Refuse(FENCE_REFUSED % ("%s, a maker's library that reaches instruments past the gate" % module))
        request = ApprovalRequest("Let %s use %s?" % (self.prep.name, module), [
            "%s imports %s, which reaches instruments without Kelvin seeing the commands: the safety gate can't "
            "check what it does through it" % (self.prep.name, module)])
        self.gate.auto_approve(request, ["a maker's library the script loads on the way drives nothing itself; the "
                                         "person's yes to the run covers what the script does with it"],
                               "approved with the script's run")
        self.allowed.add(module)
        self.through.append(module)
        return {}

    # ---------------------------------------------------------------- the loop

    def _begin_stop(self, why: str, conns: Dict[socket.socket, _Conn]) -> None:
        """The run stops: the script is told (its main thread gets KeyboardInterrupt, once, so its own finally: runs),
        the live views and the lab's busy line say it is stopping, and from now on only its changes count as its
        clean-up (_serve)."""
        if self.stopping:
            return
        self.stopping = why
        self.stop_at = time.monotonic()
        self.busy("script %s: stopping (%s)" % (self.prep.name, why if len(why) <= 100 else why[:97] + "..."))
        if self.rec_id is not None:
            self._emit(event="phase", run_id=self.rec_id, phase="stopping", eta_s=None)
        for c in conns.values():
            if c.ok:
                self._send(c, {"op": "stop", "why": why})

    def _stop_if_unwritten(self, conns: Dict[socket.socket, _Conn]) -> None:
        """A record that can't be written (_unwritten) stops the run, as a plan's does."""
        if self.record_trouble is not None and not self.stopping:
            self.failed = self.failed or self.record_trouble
            self._begin_stop(self.record_trouble, conns)

    @staticmethod
    def _changes(msg: Dict[str, Any]) -> bool:
        """A request that changes something on an instrument: a setting, an action, a command that isn't a query, a
        binary block or a device clear. After a stop only these are the script's clean-up: a thread of its own that
        goes on reading (a live plot) never keeps its run from ending."""
        op = msg.get("op")
        if op in ("set", "act", "write_binary", "clear"):
            return True
        if op in ("command", "raw"):
            text = str(msg.get("command") or "").strip()
            return bool(text) and not all(is_query(p, False) for p in split_compound(text) or [text])
        return False

    def _overdue(self, now: float) -> Optional[str]:
        """Why Kelvin ends the script now that it is stopping, in words with the real time since the stop; None while
        it may still end by itself."""
        after = _dur(now - self.stop_at)
        if self.bye_at and now - max(self.bye_at, self.stop_at) > GRACE_S:
            return ("its main script ended, but its process was still running %s after the stop (a thread it started "
                    "kept it going), so Kelvin ended it" % after)
        if now - max(self.last_activity, self.stop_at) > GRACE_S:
            return "it did not end within %s of the stop, so Kelvin ended it" % after
        if now - self.stop_at > MAX_GRACE_S:
            return "its clean-up was still going %s after the stop, so Kelvin ended it" % after
        return None

    @staticmethod
    def _send(conn: _Conn, msg: Dict[str, Any]) -> None:
        try:
            conn.sock.sendall((json.dumps(msg, default=str) + "\n").encode("utf-8"))
        except OSError:
            pass

    def _serve(self, conn: _Conn, line: bytes, conns: Dict[socket.socket, _Conn]) -> bool:
        """Answer one request; False: the connection is not the script's (no or a wrong token), drop it."""
        try:
            msg = json.loads(line.decode("utf-8"))
        except ValueError:
            return conn.ok
        rid = msg.get("id")
        if not conn.ok:
            if msg.get("op") != "hello" or not hmac.compare_digest(str(msg.get("token") or ""), self.token):
                return False
            conn.ok = True
            # the first to say hello is the script's own process; any later one, a process it started (or forked):
            # a card it raises names it (Q179)
            if self._hellos:
                argv = [str(a) for a in msg.get("argv") or []] if isinstance(msg.get("argv"), list) else []
                conn.child = "its child process %s%s" % (msg.get("pid") or "?", " (%s)" % command_title(
                    " ".join(argv)) if argv else "")
            self._hellos += 1
            self._send(conn, {"id": rid, "ok": True, "opaque": list(OPAQUE), "run": self.rec_id})
            if self.stopping:
                self._send(conn, {"op": "stop", "why": self.stopping})
            return True
        self._from = conn
        if msg.get("op") == "fenced":   # auto mode's fence refused something in its process: the run ends there, its
            # drives back to safe as on any abort (the script hears the stop next); so does the fence a person's yes
            # kept on, its card having said what its rehearsal's refused
            if self.auto or self.prep.fenced == "yes":
                what = str(msg.get("what") or "something")[:300]
                why = FENCE_REFUSED % what if self.auto else YES_FENCE_REFUSED % fence_words(what)
                if not self.failed:
                    self.failed = why
                self._send(conn, {"id": rid, "ok": True})
                self._begin_stop(why, conns)
            else:
                self._send(conn, {"id": rid, "ok": True})
            return True
        try:   # every wait on an instrument in it ends at the script's own Stop (from the moment it lands, and the
            # clean-up's past MAX_GRACE_S), not only at the lab's taken as each exchange begins
            from .instrument import ended_by
            with ended_by(self._stop_pressed), self._as_script():
                answer = dict(self.handle(msg), id=rid, ok=True)
        except _Refuse as e:
            answer = {"id": rid, "ok": False, "error": str(e), "stop": e.stop}
            if e.stop:
                if not self.failed and not self.stopping:
                    self.failed = str(e)
                self._send(conn, answer)
                self._begin_stop(str(e), conns)
                return True
        except Exception as e:   # a command that failed on the way: the script gets the error, the run goes on
            answer = {"id": rid, "ok": False, "error": "%s: %s" % (type(e).__name__, e), "stop": False}
        self._stop_if_unwritten(conns)
        if not self.stopping and self._stop_pressed():   # a Stop while this was answered (a wait it cut short): said
            self._begin_stop("stop requested", conns)      # first, so the script's request ends in its stop
        self._send(conn, answer)
        # after a stop, only its changes are clean-up: waiting, reading an input or an instrument (a thread of its
        # own polling for a live plot) is not, so a script that only does that is ended once GRACE_S passes
        if msg.get("op") not in ("sleep", "live", "bye") and (not self.stopping or self._changes(msg)):
            self.last_activity = time.monotonic()
        return True

    def _command_line(self, run_dir: Path, source_file: Optional[Path]) -> List[str]:
        line = list(self.prep.python.command) + [str(SHIM)]
        if source_file is not None:
            line += ["--source", str(source_file)]
        if self.prep.module and self.prep.home is not None:   # a package's module, run as python -m runs it: by
            line += ["--module", self.prep.module]          # its path from the folder it runs in, as Python finds it
            return line + [str(self.prep.home.joinpath(*self.prep.module.split("."))) + ".py"] + self.prep.args
        return line + [str(self.prep.path)] + self.prep.args

    def _environ(self, port: int, run_dir: Path) -> Dict[str, str]:
        from .envs import clean_environ
        env = activated(self.prep.python.command, clean_environ())   # a conda environment's, as conda activate has it
        # KELVIN_SOURCE: the text that runs (script.py), which a process of a pool (multiprocessing's spawn) runs too,
        # never the file read again (kelvin_shim._patch_spawn); KELVIN_MODULE: the module it runs as, python -m's way
        env.update(KELVIN_IPC="127.0.0.1:%d" % port, KELVIN_IPC_TOKEN=self.token, KELVIN_RUN_DIR=str(run_dir),
                   KELVIN_SCRIPT=str(self.prep.path), KELVIN_ACTION=self.prep.action, MPLBACKEND="Agg",
                   KELVIN_SOURCE=str(run_dir / "script.py"), KELVIN_MODULE=self.prep.module or "",
                   PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8",
                   # the lab's instruments' addresses, for lab.address("smu") in a plain pyvisa script (Alex)
                   KELVIN_ADDRESSES=json.dumps({n: ic.address for n, ic in self.lab.config.instruments.items()
                                                if ic.address}))
        from .sandbox import RUNNER   # run_python's sandbox, whose refusals a fenced run shares (KELVIN_SANDBOX)
        if self.rehearsal:   # its own folder for what Matplotlib keeps, and no bytecode written beside the lab's code
            env.update(KELVIN_REHEARSAL="1", PYTHONDONTWRITEBYTECODE="1", MPLCONFIGDIR=str(run_dir / ".matplotlib"),
                       KELVIN_SANDBOX=str(RUNNER), KELVIN_REHEARSE_WRITES=self._real_writes(),
                       KELVIN_BESIDE=str(self.prep.folder))
        elif self.prep.fenced == "auto":   # a run auto mode approved of one of Kelvin's own scripts: fenced, writing in
            own = self.prep.own              # its kelvin_ folder and the run's; its Python's packages loaded first
            env.update(KELVIN_FENCE="auto", PYTHONDONTWRITEBYTECODE="1", MPLCONFIGDIR=str(run_dir / ".matplotlib"),
                       KELVIN_FENCE_WRITES=str(own.folder) if own is not None and own.folder is not None else "",
                       KELVIN_PRELOAD=",".join(own.preload) if own is not None else "", KELVIN_SANDBOX=str(RUNNER),
                       # the modules of Kelvin's it may import, each with the sha256 Kelvin read: no other one beside it
                       KELVIN_OWN_MODULES=json.dumps({str(f): sha for f, _, sha in (own.modules if own else [])}),
                       TEMP=str(run_dir), TMP=str(run_dir))   # a temporary file: in its run's folder, as run_python's
            if self.low:   # its two folders labelled: the process lowers itself to Windows' low integrity
                env["KELVIN_LOW_INTEGRITY"] = "1"
        elif self.prep.fenced == "yes":   # a person's yes to a card that said its rehearsal's fence refused something:
            writes = self._real_writes()   # fenced as that rehearsal was, writing where its real run may
            env.update(KELVIN_FENCE="yes", PYTHONDONTWRITEBYTECODE="1", MPLCONFIGDIR=str(run_dir / ".matplotlib"),
                       KELVIN_SANDBOX=str(RUNNER), KELVIN_FENCE_WRITES=writes)
            if writes != "*":   # a temporary file: in its run's folder, as run_python's
                env.update(TEMP=str(run_dir), TMP=str(run_dir))
        elif self.prep.fenced:   # one of the lab's kept experiments: kelvin.lab and nothing past it, in the real run too
            env.update(KELVIN_FENCE="1", PYTHONDONTWRITEBYTECODE="1", MPLCONFIGDIR=str(run_dir / ".matplotlib"),
                       KELVIN_SANDBOX=str(RUNNER))
        env["PYTHONPATH"] = os.pathsep.join([str(SHIM_DIR)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
        return env

    def _real_writes(self) -> str:
        """Where the real run of this script may write that a rehearsal's own folder isn't, for the rehearsal to keep
        such writes in its own folder (kelvin_shim._keep_writes): "*" for one of the lab's scripts, which a person
        approves unfenced; a kept experiment's fenced run writes only in its run's folder (""); one of Kelvin's own
        only in its kelvin_ folder, as auto mode's fence lets it. A person's yes that kept the fence on ("yes"): as the
        rehearsal it follows."""
        if self.prep.fenced and self.prep.fenced != "yes":
            return ""
        if self.prep.own is not None:
            return str(self.prep.own.folder) if self.prep.own.folder is not None else ""
        return "*"

    def _files_now(self) -> Dict[str, float]:
        """The files in the folder the script runs in (to see what it wrote: its own, or the one above its package),
        up to a few thousand, run folders left out. A rehearsal's too, which works in a folder of its own: what it
        wrote there for real, past what it turns aside (a library's own compiled code), it says (rehearse)."""
        out: Dict[str, float] = {}
        root = self.prep.folder
        own = os.path.normcase(str(self.rec.path)) if self.rec is not None and self.rec.path else None
        end, folders = time.monotonic() + FILES_LOOK_S, 0   # a look of seconds at most, never minutes on a share
        for dirpath, dirnames, filenames in os.walk(root):
            folders += 1
            if folders > 2000 or time.monotonic() > end:
                return out
            dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_LOWER and not d.startswith(".")
                           and os.path.normcase(os.path.join(dirpath, d)) != own]
            for f in filenames:
                p = os.path.join(dirpath, f)
                try:
                    out[os.path.relpath(p, root)] = os.path.getmtime(p)
                except OSError:
                    pass
                if len(out) > 5000:
                    return out
        return out

    def execute(self) -> ScriptReport:
        gate, lab, prep = self.gate, self.lab, self.prep
        # the stops as they were when the run was asked for (else now, before anything): a person's Stop while it was
        # approved or while it is starting (the snapshot reads every instrument, the folder walk can take seconds) is
        # never lost
        self.gen = gate.stop_generation if self.since is None else self.since
        plan = {"plan": prep.name, "script": str(prep.path), "sha256": prep.sha256, "python": prep.python.text,
                "module": shown(prep.module) or None, "changes": prep.changes or None, "params": prep.params or None,
                "args": prep.args or None, "version": prep.version, "action": prep.action or None}
        # script_sha256: the text that runs (script.py), kept in the record from its start, so a run again "as it
        # ran" runs exactly that text, or nothing; beside: the Python files beside it then, for the next card
        meta = dict({"lab": lab.config.name, "simulated": all(i.simulated for i in lab.instruments.values())},
                    **self.meta)
        meta.update(script=str(prep.path), script_sha256=fingerprint(prep.source), beside=prep.near)
        if prep.own is not None and prep.own.modules:   # Kelvin's own modules it imports, as read: kept with it (_pin)
            meta["modules"] = {_rel(f, prep.path.parent): sha for f, _, sha in prep.own.modules}
        self.rec = self.store.create(prep.name, {k: v for k, v in plan.items() if v is not None}, gate.operator,
                                     self.folder, meta=meta)
        self.rec_id = self.rec.run_id
        run_dir = Path(self.rec.path) if self.rec.path else Path(tempfile.mkdtemp(prefix="kelvin-script-"))
        (run_dir / "script.py").write_text(prep.source, encoding="utf-8")
        # the text in script.py runs, always: the one the person approved (its values set, a notebook's, an earlier
        # run's version), never the file read again (one saved between the card and the start ran in its new form,
        # while the run kept the approved text "as it ran", with its fingerprint)
        source_file = run_dir / "script.py"
        start = lab.snapshot(needed=list(prep.found.instruments))   # the others only looked at
        self.rec.snapshot("start", start)
        gate.log.write("run_start", by=self.rec.meta.get("operator") or gate.operator, run=self.rec.run_id,
                       plan=prep.name, points=0, script=str(prep.path))   # who started the queue that runs it
        self._emit(event="start", run_id=self.rec.run_id, plan=prep.name, total=None, axes=[], measures=[],
                   script=True)   # how many points it takes is the script's own business
        self.commands_file = open(run_dir / "commands.jsonl", "w", encoding="utf-8")
        output_path = run_dir / "output.txt"
        files_before = self._files_now()
        self.t0 = time.monotonic()
        self.last_activity = self.t0
        self.stop_at = 0.0
        killed = False
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(LISTEN_BACKLOG)   # 8 once refused some of a pool's processes as they connected at once
        server.setblocking(False)
        sel = selectors.DefaultSelector()
        sel.register(server, selectors.EVENT_READ)
        conns: Dict[socket.socket, _Conn] = {}
        out = _Output(output_path)
        job: Optional[_Job] = None
        # what the person approved holds for the whole run; a queue's approval as the queue's does
        approved = gate.standing(self.grants) if self.queued else gate.preapproved(self.grants)
        approved.__enter__()
        try:
            proc = None
            changed = self._pin(run_dir)
            self._label(run_dir)
            if self._stop_pressed():   # stopped while it was approved or starting: its Python never starts
                self._begin_stop("stop requested", conns)
            elif changed:   # a module of Kelvin's it imports isn't what was approved, or read for auto mode: not run
                self.failed = changed
                self._begin_stop(changed, conns)
            else:
                try:
                    proc = subprocess.Popen(self._command_line(run_dir, source_file),
                                            cwd=str(run_dir if self.rehearsal else prep.folder),
                                            env=self._environ(server.getsockname()[1], run_dir),
                                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                            start_new_session=os.name != "nt")
                    out.read(proc.stdout)
                except OSError as e:
                    self.failed = "the script's Python did not start (%s)" % (e.strerror or e)
            if proc is not None:
                job = _Job(proc)
                self.pid = proc.pid
                self.busy("script %s: starting" % prep.name)
            while proc is not None:
                for key, _ in sel.select(timeout=0.2):
                    if key.fileobj is server:
                        while True:   # every connection waiting now: a pool's processes connect at once
                            try:
                                sock, _ = server.accept()
                            except OSError:
                                break
                            sock.setblocking(True)
                            sock.settimeout(60)
                            conns[sock] = _Conn(sock)
                            sel.register(sock, selectors.EVENT_READ)
                        continue
                    conn = conns[key.fileobj]
                    try:
                        data = conn.sock.recv(RECV_BYTES)
                    except OSError:
                        data = b""
                    keep = bool(data)
                    if keep:
                        for line in conn.lines(data):
                            keep = self._serve(conn, line, conns)
                            if not keep:
                                break
                    if not keep:   # it hung up, or it was not the script's
                        sel.unregister(conn.sock)
                        conns.pop(conn.sock, None)
                        conn.sock.close()
                self._stop_if_unwritten(conns)   # its record found unwritable elsewhere (set_live's line)
                if not self.stopping and self._stop_pressed():
                    self._begin_stop("stop requested", conns)
                if proc.poll() is not None:
                    break
                if not self.stopping and self.bye_at and time.monotonic() - self.bye_at > GRACE_S:
                    # its main script ended, but its process goes on (a thread it started that isn't a daemon): ended,
                    # as one that stops is; a run that waited on such a thread for ever never ended, nor its queue
                    self.lingered = True
                    self._begin_stop("its main script ended %s ago, but its process kept running (a thread it "
                                     "started)" % _dur(time.monotonic() - self.bye_at), conns)
                if self.stopping:
                    why = self._overdue(time.monotonic())
                    if why:
                        killed, self.kill_why = True, why
                        job.end()
                        try:
                            proc.wait(timeout=END_WAIT_S)
                        except subprocess.TimeoutExpired:   # a call stuck in a maker's driver can keep it there:
                            self.outlived = True             # the clean-up goes on without it, and says so
                        break
        finally:
            # each step on its own: one that raises (its run folder's drive gone, a full disk) never keeps the others,
            # nor the way back to safe after them, from their turn (a stopped script's source stayed on)
            def close_conns() -> None:
                for c in list(conns.values()):
                    c.sock.close()
            for step in (lambda: approved.__exit__(None, None, None), lambda: job.close() if job is not None else None,
                         close_conns, sel.close, server.close,
                         # one that outlived its end: its pipe stays open, and is not waited for
                         lambda: out.close(0.5 if proc is not None and proc.poll() is None else 5.0), self._flush):
                try:
                    step()
                except Exception:
                    pass
            self.ended = True
            with self._log_lock:
                try:
                    self.commands_file.close()
                except (OSError, ValueError) as e:
                    self._unwritten(e, "its command log")
        duration = time.monotonic() - self.t0
        code = proc.returncode if proc is not None else None
        stopped_by_person = self.stopping == "stop requested" and not self.failed
        if self.failed:
            status, reason = "aborted", self.failed
        elif stopped_by_person:
            status, reason = "aborted", "stop requested" if proc is not None else "stop requested before it started"
        elif code not in (0, None):
            status = "aborted"
            reason = self.bye.get("error") or "it ended with exit code %s" % code
        else:
            status, reason = "done", None
        lingered = self.lingered and not self.failed and not self.bye.get("error")
        if lingered:   # its own work ended well: only a thread it left kept its process going
            status, reason = "done", None
        self.killed = killed
        if killed and not lingered:
            reason = "%s; %s" % (reason, self.kill_why)
        cleanup: List[str] = []
        if status != "done":
            if not self.stopping:   # one that stopped said so as it began to (_begin_stop)
                self._emit(event="phase", run_id=self.rec.run_id, phase="stopping", eta_s=None)
            try:
                cleanup = self._back_to_safe()
            except Exception as e:   # each drive is tried on its own (_back_to_safe); this is for what it didn't foresee
                cleanup = ["could not bring every drive back to safe: %s" % e]
        # a package's module run as a file: said, once its drives are back at safe (the folder's look may be slow on a
        # share, and the way back to safe never waits for it); only when its error reads so
        if status == "aborted" and reason and not prep.module and code not in (0, None) and \
                ("attempted relative import" in reason or "No module named" in reason):
            try:
                name = package_name(prep.path)
            except Exception:
                name = ""
            if name and ("attempted relative import" in reason or "No module named '%s'" % name.split(".")[0]
                         in reason):
                reason += " (it is the module %s of a package: run_script with module: %s runs it as python -m does)" \
                          % (name, name)
        output = self._tail(output_path)
        # a serial port another program has open, by its error or its last lines: who has it (the field report of
        # 2026-11-15: nvpulse's could not open port 'COM11': PermissionError(13, ...), which CoboltMonitor.exe held)
        if status == "aborted" and reason and not stopped_by_person:
            held = held_ports("\n".join([reason] + output), list(prep.found.unknown) + list(self.passed))
            if held:
                reason += " (%s)" % held
        left = self._left_on() if status == "done" else []
        try:
            self.rec.snapshot("end", lab.snapshot(needed=list(prep.found.instruments) if status == "done" else ()))
        except Exception:
            pass
        after = self._files_now()
        files = sorted(f for f, m in after.items() if files_before.get(f) != m)[:40]
        report = ScriptReport(status, "", self.rec.run_id, str(self.rec.path) if self.rec.path else str(run_dir),
                              self.rows, self._columns(), self.n_commands, output, files,
                              list(self.bye.get("figures") or []), left, cleanup, duration_s=duration)
        report.warnings.extend(self.told)   # readings its preflight couldn't read, said first
        if self.rows and not self.rehearsal:   # an axis or a trace whose unit Kelvin couldn't tell, and how to name it
            report.warnings.extend(self._no_units())
        if self.passed:
            report.warnings.append("past the gate, as a person allowed: " + ", ".join(self.passed))
        if self.through:
            report.warnings.append("past the gate, let through with the run: " + ", ".join(self.through))
        if self.reached:   # a run a person approved unfenced: what it did that no gate saw (commands.jsonl has each)
            report.warnings.append("past the gate, unfenced as a person approved it: " + "; ".join(self.reached))
            gate.log.write("script_past_gate", by="script:" + prep.name, run=self.rec_id, what=list(self.reached))
        if self.bye.get("refused") and not self.rehearsal:   # a kept experiment's fence: what it refused
            report.warnings.append("its process refused: " + "; ".join(str(r) for r in self.bye["refused"]))
        if self.bye.get("restricted") and not self.rehearsal:   # Windows' low integrity, which it couldn't take
            report.warnings.append("it couldn't lower itself to Windows' low integrity (%s): the fence alone guarded "
                                   "what it wrote" % "; ".join(str(r) for r in self.bye["restricted"]))
        if self.reported:
            report.warnings.append("the instruments refused %d of its commands, as they would have without Kelvin "
                                   "(commands.jsonl says which and why)" % self.reported)
        if lingered:
            report.warnings.append(self.kill_why or "its main script ended, but a thread it started kept its process "
                                   "running after it, so Kelvin stopped it")
        if self.record_trouble and self.record_trouble not in (reason or ""):
            report.warnings.append(self.record_trouble)
        if out.lost():
            report.warnings.append(out.lost())
        try:   # its own readings against the lab's interlocks and watches, as a plan's (engine.breaches): a held field
            # past "T_sample < 10" once said nothing here, while the same sweep as a plan warned (review of 0.3.61)
            from .engine import breaches
            snaps = getattr(self.rec, "snapshots", None) or {}
            report.warnings.extend(breaches(lab, self._keyed(), snaps.get("start") or {}, snaps.get("end") or {},
                                            reason or ""))
        except Exception:
            pass
        if self.outlived:
            report.warnings.append(
                "its process (pid %s) was still there %s after Kelvin ended it: a call stuck in a maker's driver can "
                "keep it, and it may still hold an instrument. If it stays, end it in the Task Manager"
                % (self.pid, _dur(END_WAIT_S)))
        try:
            self.rec.set_columns(report.columns)
        except OSError as e:
            self._unwritten(e)
        meta = dict(status=status, reason=reason, points=len(self.rows), duration_s=round(duration, 3),
                    cleanup=cleanup, warnings=report.warnings, exit_code=code, commands=self.n_commands,
                    files=files, figures=report.figures, sets=sorted(self.state))   # sets: what the script set
        if self.live_changes:
            meta["live"] = self.live_changes   # each change of a live input while it ran, and whose
        if getattr(self, "stated_analysis", None):   # its own word on what it is (columns(analysis=...))
            meta["analysis"] = dict(self.stated_analysis)
        if self.rows and report.columns["axes"] and report.columns["measures"]:
            try:
                from .analysis import analyze_run, dark, drive_columns, guard_columns, guarding, hands_known, lab_edges
                # its columns that guard what it drove (its own name for the gate's leakage), kept with the run, with
                # what each guards (a thermometer is no leakage)
                which: Dict[str, str] = {}
                guarded = guard_columns(self.gate, self.touched, self.guard_reads, self.rows,
                                        report.columns["measures"], which)
                if guarded:
                    meta["guards"] = guarded
                    found = guarding(self.gate.lab, self.touched)
                    meta["guarding"] = {c: found[k] for c, k in which.items() if k in found}
                # a lock-in it read whose own output stayed at 0 (Alex's gate_leak.py: "check the wiring")
                unlit = dark(self.gate, [], {}, getattr(self.rec, "snapshots", {}).get("start"), None,
                             list(self.read_keys) + list(self.got), self.set_values)
                known: Dict[str, Any] = {"dark": unlit} if unlit else {}
                # how far the lab lets what it drove go (its next step never past a watch or an interlock), and hands
                # on the sample (every drive held at safe)
                edges = lab_edges(self.gate, [{"key": k} for k in sorted(self.touched)], {},
                                  getattr(self.rec, "snapshots", {}).get("start"),
                                  drive_columns(self.rows, report.columns["axes"], self.set_values))
                if edges:
                    known["edges"] = edges
                from .analysis import full_scales   # the lock-in's sensitivity as it measured (assess-context)
                scales = full_scales(self.gate.lab, self.state, getattr(self.rec, "snapshots", {}).get("start"),
                                     report.columns["measures"], list(self.got) + list(self.read_keys))
                if scales:
                    known["full_scale"] = scales
                known.update(hands_known(self.gate.lab, (getattr(self.rec, "meta", None) or {}).get("started")))
                report.analysis = analyze_run(self.rows, report.columns["axes"], report.columns["measures"],
                                              dict(meta, **known))
                self.rec.set_analysis(report.analysis)
            except Exception as e:
                report.warnings.append("automatic analysis failed: %s" % e)
        if self.rec.path is not None:   # its own records beside run.h5, written for good: sealed with it (Verify)
            from . import rundata
            meta["sealed_files"] = rundata.seal_files(self.rec.path) or None
        try:
            self.rec.finish(**meta)
        except OSError as e:   # what was written stays, and Kelvin keeps it as the run's data at its next start
            self._unwritten(e)
            report.warnings.append("%s: what was written before stays there, and Kelvin keeps it as the run's data at "
                                   "its next start" % self.record_trouble)
        gate.log.write("run_end", by=self.rec.meta.get("operator") or gate.operator, run=self.rec.run_id,
                       status=status, reason=reason,
                       points=len(self.rows), duration_s=round(duration, 3), script=str(prep.path),
                       uuid=self.rec.meta.get("uuid"), sha256=getattr(self.rec, "sha256", None),
                       files=meta.get("sealed_files"))
        self._emit(event="end", run_id=self.rec.run_id, status=status, done=len(self.rows), total=None)
        if status == "done":
            report.message = "script %s done: %s, %d instrument commands through the gate" % (
                prep.name, _dur(duration), self.n_commands)
        else:
            report.message = "script %s stopped after %s: %s" % (prep.name, _dur(duration), reason)
            if cleanup:
                report.message += "; then " + "; ".join(cleanup)
            elif self.touched:   # its own clean-up (its finally) brought them back already: where they ended
                ended = self._ended()
                report.message += "; " + ended if ended else ""
        return report

    def _back_to_safe(self) -> List[str]:
        """Every drive the script touched goes back to safe (or holds, where the lab says so), as a stopped plan's
        do; an instrument it sent a drive command the gate couldn't read goes to its safe state. After a guard's trip
        (no Stop since it began), temperature and field hold where they are, as a plan's clean-up holds them
        (gate.holds_on_trip, the owner's decision): a script's trip switched the heater off and waited 10 min for
        tc.setpoint 0 K, while the same sweep as a plan kept the heater on (review of 0.3.63)."""
        out = []
        from .gate import paces
        from .instrument import unstoppable
        tripped = self.tripped if self.gen is not None and self.gate.stop_generation == self.gen else None
        held = [k for k in self.touched if tripped and self.gate.holds_on_trip(k, tripped)]
        # a second Stop never cuts it short (instrument.unstoppable); the record files it under the run, as its stop's
        with unstoppable(), self._as_script("abort:"):
            for key in self.touched:
                if self.lab.config.safe_actions.get(key) == "hold" or key in held:
                    continue
                instr, _, param = key.partition(".")
                try:
                    if paces(self.lab.instrument(instr).card, param) is not None:
                        continue   # a ramp rate stays: at its safe 0 the drive it paces couldn't come back to safe
                    spec = self.lab.instrument(instr).spec(param)
                    r = self.gate._set(instr, param, spec.safe, True, "abort:" + self.prep.name, record_undo=False)
                except Exception as e:   # one drive that fails never keeps the others from their turn
                    out.append("could not bring %s to safe: %s" % (key, e))
                    continue
                if r.action != "no-change":
                    out.append(r.message)
            if held:   # said, as a plan's clean-up says it
                out += self.gate.hold_after_trip(held, "abort:" + self.prep.name)
            for instr in self.unparsed:
                try:
                    out += [r.message for r in self.gate.to_safe(instr)]
                except Exception as e:
                    out.append("could not bring %s to safe: %s" % (instr, e))
        return out

    def _ended(self) -> str:
        """Where the drives it touched ended, in words, for a stopped run Kelvin had nothing to bring back to safe:
        "its drives ended at safe: smu.output off, smu.V 0 V" only when each was read and is at safe; else those away
        from safe, those the lab holds where they are (safe_actions: hold), and those that couldn't be read, each
        named. A drive Kelvin couldn't read is never called safe ("ended at safe: " once said so of a held smu.V at
        1 V whose instrument had stopped answering). Where each is goes by its place (gate.Place): a field the
        script's own finally set to 0 T, still at 1.95 T, ended away, never "at safe" (review of 0.3.61). One away by
        its place that no view of the lab calls away (gate.drive_standing: a rate, a current limit, a level whose
        output is off) is said apart, never under "away from safe" (review of 0.3.63)."""
        safe: List[str] = []
        away: List[str] = []
        held: List[str] = []
        unread: List[str] = []
        apart: List[str] = []   # set away from safe, but not away as the lab's views say it: how, or not applied
        for key in self.touched:
            try:
                inst, spec = self.lab.resolve(key)
                where = self.gate.place(inst, spec)
            except Exception:
                where = None
            if where is None or where.set is None:
                unread.append(key + (" (held, as the lab says)" if self.lab.config.safe_actions.get(key) == "hold"
                                     else ""))
                continue
            try:
                stands = self.gate.drive_standing(inst, spec, where) if where.away() else None
            except Exception:
                stands = None
            if not where.away():
                safe.append(where.said())
            elif where.lagging() and not where.known:   # set to safe, its reading can't be had: not known
                unread.append("%s.%s" % (key.split(".")[0], where.spec.readback))
            elif self.lab.config.safe_actions.get(key) == "hold" and not where.lagging():   # (one on its way to safe
                # isn't held: the script's own clean-up sent it there)
                held.append("%s held at %s" % (key, where.said()[len(key) + 1:]))
            elif stands is not None and not stands.told:
                (safe if stands.state == SAFE else apart).append(stands.said() + (
                    " (how a drive is applied)" if stands.state == PACE else ""))
            else:
                away.append(where.said())
        if not (away or held or unread):
            parts = ["its drives ended at safe: " + ", ".join(safe)] if safe else []
            if apart:
                parts.append(("not away from safe either: " if parts else "none of its drives ended away from safe: ")
                             + ", ".join(apart))
            return "; ".join(parts)
        parts = ["its drives ended away from safe: " + ", ".join(away)] if away else []
        if held:
            parts.append(", ".join(held) + ", as the lab says (safe_actions: hold)")
        if unread:
            parts.append("%s couldn't be read, so Kelvin can't say where %s ended" % (
                " and ".join(unread), "it" if len(unread) == 1 else "they"))
        if safe:
            parts.append("at safe: " + ", ".join(safe))
        if apart:
            parts.append("not away from safe: " + ", ".join(apart))
        return "; ".join(parts)

    def _keyed(self) -> List[Dict[str, Any]]:
        """Its rows with each recorded column also under the reading or setting it records (sourced): an experiment's
        T=lab.get("tc.T_sample") is tc.T_sample to the lab's interlocks and watches. Kelvin's own rows are keyed so."""
        named = {col: src for col, (src, _, _) in self._column_units().items()
                 if src and self.kinds.get(col) == "scalar"} if self.explicit else {}
        if not named:
            return self.rows
        return [dict(row, **{src: row[col] for col, src in named.items() if col in row and src not in row})
                for row in self.rows]

    def _left_on(self) -> List[str]:
        """The drives it touched that are away from safe as it ends, by their place (gate.Place): a field its last
        line set to 0 T, still ramping down, is left on too. Said as every view of the lab says it (gate.stands_away):
        never a rate or a current limit, nor a level whose output is off; "left away from safe: magnet.rate 500
        mT/min, smu.V 500 mV" stood beside lab_status's "nothing is away from safe now" (review of 0.3.63)."""
        out = []
        for key in self.touched:
            try:
                inst, spec = self.lab.resolve(key)
                where = self.gate.place(inst, spec)
                if where.set is not None and where.away() and self.gate.stands_away(inst, spec, where):
                    out.append(where.said())
            except Exception:
                continue
        return out

    @staticmethod
    def _tail(path: Path) -> List[str]:
        try:
            with open(path, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 16384))
                text = f.read().decode("utf-8", "replace")
        except OSError:
            return []
        return [ln[:300] for ln in text.splitlines()[-OUTPUT_TAIL:]]


@dataclass
class Rehearsal:
    ok: bool                 # it ended (by itself, or on Kelvin's own Stop) and nothing was refused
    # "by itself" | "on Stop" (Kelvin's, when its time ran out) | "failed" | "not on Stop" | "stopped by a person"
    # (never a clean rehearsal: what it would have done next is not known, and the person wanted it stopped)
    ended: str
    message: str
    lab_seconds: float       # the simulated lab's time it took
    problems: List[str] = field(default_factory=list)
    asked: List[str] = field(default_factory=list)            # what a person would be asked in the real run
    commands: List[Dict[str, Any]] = field(default_factory=list)   # its commands.jsonl entries, in order
    rows: List[Dict[str, Any]] = field(default_factory=list)
    columns: Dict[str, Any] = field(default_factory=dict)
    stop_said: str = ""      # who or what stopped the lab, when its stop ended it (approval.stop_said)
    # what its fence refused (its process: a program, native code, a write outside its folders, an import; Kelvin: an
    # address outside the simulated lab), in words (fence_words): every card of a run of this text says each one, and
    # a yes to it runs fenced (runtime._fence_found; Alex F250/F255: the card said only "it failed after 2 s")
    fenced: List[str] = field(default_factory=list)


ENDED = {"by itself": "it ended by itself", "on Stop": "it ended on Stop", "failed": "it failed",
         "not on Stop": "it did not end on Stop"}   # "stopped by a person": who did, said (Rehearsal.stop_said)


def _reaches_past(source: str, where: str = "the simulated lab", skip: Sequence[str] = ()) -> Optional[str]:
    """What in this Python reaches past the simulated lab (where: or past the gate, for auto mode), in words, or None:
    a module of PAST_THE_LAB it imports (the standard library's too) but those in skip (said already), or a program it
    starts through os."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    aliases = {"os"}
    found: List[Tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.partition(".")[0]
                if top in PAST_THE_LAB and top not in skip:
                    found.append((node.lineno, "it imports %s, which reaches past %s" % (top, where)))
                elif a.name == "os":
                    aliases.add(a.asname or "os")
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            top = node.module.partition(".")[0]
            if top in PAST_THE_LAB and top not in skip:
                found.append((node.lineno, "it imports %s, which reaches past %s" % (top, where)))
            elif node.module == "os":
                for a in node.names:
                    if a.name in PROGRAMS or a.name.startswith(("spawn", "exec")):
                        found.append((node.lineno, "it calls os.%s, which starts a program" % a.name))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and \
                isinstance(node.func.value, ast.Name) and node.func.value.id in aliases and \
                (node.func.attr in PROGRAMS or node.func.attr.startswith(("spawn", "exec"))):
            found.append((node.lineno, "it calls os.%s, which starts a program" % node.func.attr))
    return min(found)[1] if found else None


def _unread_reach(source: str, placed: Sequence[str] = ()) -> Optional[str]:
    """What else in this Python may reach past the gate, which reading it for the lab's addresses misses, in words, or
    None; for auto mode, which runs a script nobody looked at (auto_cover): code it puts together as it runs (exec,
    eval, __import__, import_module: BUILT), which nobody can read ahead; a network client (NETWORK); a device file it
    names (_DEVICE: /dev/usbtmc0, \\\\.\\COM11, a GPIO pin under /sys), but an address reading it found it opens
    (placed, as canonical has them: a lab instrument's, through the gate, or one outside the lab, said already)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    said = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}   # a docstring, or a string on its own
    found: List[Tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) and \
                isinstance(f.value, ast.Name) and f.value.id == "importlib" else None
            if name in BUILT:
                found.append((node.lineno, "it runs code it puts together as it goes (%s), which Kelvin can't read "
                                           "ahead" % name))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            else:
                names = [node.module] + ["%s.%s" % (node.module, a.name) for a in node.names] \
                    if node.module and not node.level else []
            hit = next((m for n in names for m in NETWORK if n == m or n.startswith(m + ".")), None)
            if hit:
                found.append((node.lineno, "it uses %s, which reaches the network past the gate" % hit))
            if any(n == "builtins" or str(n).startswith("builtins.") for n in names):
                found.append((node.lineno, BUILTINS_REACH))
        elif isinstance(node, ast.Name) and node.id == "__builtins__":
            found.append((node.lineno, BUILTINS_REACH))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in said:
            text = node.value.strip()
            if len(text) < 200 and _DEVICE.match(text):
                try:
                    lab_address = canonical(text) in placed
                except Exception:
                    lab_address = False
                if not lab_address:
                    found.append((getattr(node, "lineno", 0), "it names the device %s, which a script can open "
                                                              "past the gate" % text))
    return min(found)[1] if found else None


# what a module past the gate does, in a card's words (reaches); any other of PAST_THE_LAB "reaches past the gate"
_DOES = dict([(m, "starts programs") for m in ("subprocess", "multiprocessing", "_winapi", "_posixsubprocess", "pty",
                                               "webbrowser", "antigravity", "win32process")] +
             [(m, "loads native code") for m in ("ctypes", "_ctypes", "cffi", "_cffi_backend", "clr", "pythonnet")] +
             [(m, "opens network connections") for m in ("socket", "_socket") + NETWORK] +
             [(m, "reaches USB devices") for m in ("usb", "libusb_package", "libusb1", "hid", "ftd2xx", "pyftdi",
                                                   "pylibftdi")] +
             [(m, "reaches other programs through COM") for m in ("win32com", "pythoncom", "comtypes")])


def _module_does(name: str) -> Optional[str]:
    """What importing this module lets a script do past the gate, in words; None for a module that reaches nothing."""
    top = name.partition(".")[0]
    for m in (name, top):
        if m in _DOES:
            return _DOES[m]
    return "reaches past the gate" if top in PAST_THE_LAB else None


def reaches(source: str, placed: Sequence[str] = ()) -> List[str]:
    """Everything in this Python that reaches past the gate, one item each with its line, in words: what a card says
    of the code a person approves (approval), so a yes is never to an import it builds as it runs that the card left
    out (Alex, F008: import_module("".join(["sub", "pro", "cess"])) started cmd.exe, and the card listed only its
    drives). A module's name built from constants ("soc" + "ket") is read; one worked out as it runs is said so.
    placed: addresses reading it found it opens (canonical), never said again as a device it names. What the run
    did past the gate its record says (ScriptRun._noted)."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    values = experiment._known(tree)
    count: Dict[str, int] = {}
    once: Dict[str, ast.AST] = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            count[n.id] = count.get(n.id, 0) + 1
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            once[n.targets[0].id] = n.value
    once = {k: v for k, v in once.items() if count.get(k) == 1 and k not in values.known}

    def name_of(node: Optional[ast.AST]) -> Tuple[Optional[str], bool]:   # (the module's name, built as it runs)
        if node is None:
            return None, True
        if isinstance(node, ast.Name) and node.id in once:
            node = once[node.id]
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value, False
        text, ok = values.text(node)
        return (text if ok and re.match(r"^[A-Za-z_][\w.]*$", text) else None), True

    said = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}   # a docstring, or a string on its own
    os_names = {"os"} | {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
                         if a.name == "os"}
    # import_module and __import__ by any name (from importlib import import_module as im), and the modules that
    # hold them (import importlib as il): getattr(importlib, "import_" + "module") reached it unseen
    importers = {"import_module": "import_module", "__import__": "__import__"}
    holders: Set[str] = set()
    sockets = False   # socket written out: a connect whose address it works out as it runs is said (_socket_to)
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and not n.level and n.module in ("importlib", "builtins"):
            importers.update((a.asname or a.name, a.name) for a in n.names if a.name in ("import_module", "__import__"))
        elif isinstance(n, ast.Import):
            for a in n.names:
                top = a.name.partition(".")[0]
                if top in ("importlib", "builtins"):
                    holders.add(a.asname if a.asname and a.name == top else top)
                sockets = sockets or top in ("socket", "_socket")
        if isinstance(n, ast.ImportFrom) and not n.level and n.module in ("socket", "_socket"):
            sockets = True
    called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    found: List[Tuple[int, str]] = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            else:
                names = [node.module] + ["%s.%s" % (node.module, a.name) for a in node.names] \
                    if node.module and not node.level else []
            for n in names[:1] if isinstance(node, ast.ImportFrom) else names:
                does = _module_does(n) if n.partition(".")[0] not in ("socket", "_socket") else None
                if does:   # (socket, written out: a lab instrument's socket goes through the gate; others are read)
                    found.append((line, "it imports %s, which %s" % (n.partition(".")[0] if n.partition(".")[0] in
                                                                     PAST_THE_LAB else n, does)))
            if isinstance(node, ast.ImportFrom) and node.module == "os":
                found += [(line, "it calls os.%s, which starts a program" % a.name) for a in node.names
                          if a.name in PROGRAMS or a.name.startswith(("spawn", "exec"))]
            if any(n == "builtins" or str(n).startswith("builtins.") for n in names):
                found.append((line, BUILTINS_REACH))
        elif isinstance(node, ast.Call):
            f = node.func
            fn = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in os_names and \
                    (fn in PROGRAMS or fn.startswith(("spawn", "exec"))):
                found.append((line, "it calls os.%s, which starts a program" % fn))
            elif isinstance(f, ast.Name) and f.id in importers or isinstance(f, ast.Attribute) and \
                    fn in ("import_module", "__import__"):
                fn = importers.get(fn, fn)
                kw = {k.arg: k.value for k in node.keywords if k.arg}
                name, built = name_of(node.args[0] if node.args else kw.get("name"))
                does = _module_does(name) if name else None
                if name is None:
                    found.append((line, "it imports a module by a name it works out as it runs (%s): it may reach "
                                        "anything past the gate" % fn))
                elif does:
                    found.append((line, "it imports %s%s, which %s" % (
                        name.partition(".")[0], " by a name it builds as it runs" if built else "", does)))
            elif fn in ("exec", "eval", "compile") and isinstance(f, ast.Name):
                found.append((line, "it runs code it puts together as it runs (%s)" % fn))
            elif fn == "getattr" and isinstance(f, ast.Name) and node.args and \
                    isinstance(node.args[0], ast.Name) and node.args[0].id in holders:
                found.append((line, "it reaches %s by getattr, so it may import anything past the gate" % (
                    node.args[0].id)))
            if sockets and fn in ("connect", "connect_ex", "create_connection", "sendto"):
                at = node.args[1] if fn == "sendto" and len(node.args) > 1 else node.args[0] if node.args else None
                if at is not None and not _socket_to(at, values, once):
                    found.append((line, "it opens a socket to an address it works out as it runs"))
        elif isinstance(node, (ast.Name, ast.Attribute)) and id(node) not in called and isinstance(node.ctx, ast.Load) \
                and (node.id in importers if isinstance(node, ast.Name) else
                     node.attr in ("import_module", "__import__")):   # f = importlib.import_module; f(name)
            found.append((line, "it uses %s in a way Kelvin can't follow, so it may import anything past the gate"
                          % importers.get(node.id if isinstance(node, ast.Name) else node.attr, "import_module")))
        elif isinstance(node, ast.Name) and node.id == "__builtins__":
            found.append((line, BUILTINS_REACH))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in said:
            text = node.value.strip()
            if len(text) < 200 and _DEVICE.match(text):
                try:
                    lab_address = canonical(text) in placed
                except Exception:
                    lab_address = False
                if not lab_address:
                    found.append((line, "it names the device %s, which a script can open past the gate" % text))
    out: List[str] = []
    for line, words in sorted(found):
        item = "line %d: %s" % (line, words)
        if item not in out:
            out.append(item)
    return out


def _socket_to(node: ast.AST, values: Any, once: Dict[str, ast.AST]) -> bool:
    """Can a socket's address be read off the page ((HOST, 5025) of constants), as the survey reads it?"""
    if isinstance(node, ast.Name) and node.id in once:
        node = once[node.id]
    if not isinstance(node, ast.Tuple) or len(node.elts) < 2:
        return False
    host, port = node.elts[0], node.elts[1]
    host = once.get(host.id, host) if isinstance(host, ast.Name) else host
    port = once.get(port.id, port) if isinstance(port, ast.Name) else port
    return values.text(host)[1] and values.number(port) is not None


def _past_line(prep: Prepared) -> Optional[str]:
    """The card's one line of what the code it approves reaches past the gate (reaches), its own and the lab's
    modules it imports beside it; None when nothing does. Programs it starts written out are said by found.notes
    (read_ahead), so not twice."""
    found = prep.found
    placed = set()
    for a in list(found.instruments.values()) + list(found.unknown):
        try:
            placed.add(canonical(a))
        except Exception:
            continue
    texts, _ = _texts(prep)
    noted = ["it %s %s," % (verb, p) for p in _programs(prep.source) for verb in ("imports", "calls")]
    items: List[str] = []
    for k, text in enumerate(texts):
        for item in reaches(text, placed):
            if k == 0 and any(n in item for n in noted):   # (subprocess, os.system: said by found.notes already)
                continue
            items.append(item if k == 0 else "a module it imports beside it, " + item)
    if not items:
        return None
    return "Past the gate, where Kelvin can't check it: " + "; ".join(items[:8]) + (
        "; and %d more" % (len(items) - 8) if len(items) > 8 else "")


def rehearsal_problem(prep: Prepared) -> Optional[str]:
    """Why Kelvin won't rehearse this experiment, in words; None when it may. A rehearsal is approved by nobody, so
    it runs only an experiment whose code, and the lab's own modules it imports, reach no further than kelvin.lab and
    the lab's instruments through Kelvin, in a Python that can fence it (3.8 or later: audit hooks); a module Kelvin
    can't read as Python reads it is never taken for one that reaches nothing."""
    if tuple(prep.python.version[:2]) < (3, 8):
        return ("its Python is %d.%d, and a rehearsal needs Python 3.8 or later to keep it to the simulated lab"
                % tuple(prep.python.version[:2]))
    if prep.found.libraries:
        return "it uses %s, which reaches instruments past the gate" % ", ".join(prep.found.libraries)
    texts, unread = _texts(prep)
    if unread:
        return unread[0]
    for text in texts:
        why = _reaches_past(text)
        if why:
            return why
    return None


def _texts(prep: Prepared) -> Tuple[List[str], List[str]]:
    """The Python a run of this script runs, read as Python reads it (each file's coding line, PEP 263): its own text
    as it runs, and the lab's own modules it imports beside it, followed all the way (local_imports; a package's
    module: every module of its package), as package_files reads them (Python environments left out, a few hundred
    files at most; a compiled module is one Kelvin couldn't read); one of Kelvin's own: its
    own modules, followed all the way (own_script). And what Kelvin couldn't read so, in words."""
    if prep.own is not None:
        return [prep.source] + [t for _, t, _ in prep.own.modules], []
    texts, unread = [prep.source], []
    modules = _local_modules(prep.path, prep.source, prep.home, _package_of(prep.module, prep.home))
    for m in modules:
        for f in (package_files(m)[0] if m.is_dir() else [m]):
            if _same_path(f, prep.path):
                continue
            if f.suffix.lower() != ".py":   # a compiled module beside it: never taken for one that reaches nothing
                unread.append("it imports %s beside it, compiled, which Kelvin can't read ahead" % f.name)
                continue
            try:
                text, why = python_text(f.read_bytes(), f.name, own=False)
            except OSError as e:
                text, why = None, "Kelvin can't read %s: %s" % (f.name, e.strerror or e)
            if text is None:
                unread.append(why)
            else:
                texts.append(text)
    return texts, unread


def _no_grant_words(gate: Any, prep: Prepared, grants: Dict[str, Allowed]) -> List[str]:
    """What a script sets that its card grants nothing for, in words: a drive inside the project envelope said as
    that (gate.ENVELOPE_SAID), never "it sets no drive away from safe" of one it raises (Alex, W060)."""
    from .gate import ENVELOPE_SAID
    lab, envelope = gate.lab, getattr(gate, "envelope", None)
    inside, nearer = [], []
    for key, vals in prep.set_values(lab).items():
        if key in grants:
            continue
        inst, spec = lab.resolve(key)
        away = [v for v in vals if spec.is_drive and spec.distance(v) > 0]
        if not away:
            continue
        top = max(away, key=spec.distance)
        said = ("%s up to %s" if _number(top) else "%s %s") % (key, spec.show(top))   # (vna.rf on, not "up to on")
        if envelope is not None and inst.trust == "envelope" and all(envelope.covers(key, v) for v in away):
            inside.append(said)
        else:
            nearer.append(said)
    out = ["it sets %s, %s" % (", ".join(inside), ENVELOPE_SAID)] if inside else []
    out += ["it sets %s, no farther from safe than it is now" % ", ".join(nearer)] if nearer else []
    return out or [NO_DRIVE_AWAY]


NO_DRIVE_AWAY = "it sets no drive away from safe"


def auto_cover(gate: Any, prep: Prepared, grants: Dict[str, Allowed], now: bool = True,
               outside: Optional[str] = None) -> Tuple[bool, List[str]]:
    """Whether auto mode runs this script without asking a person, fenced, as it runs a plan (gate.auto_plan) with
    what reading it ahead found standing in for the dry run a script can't have. Only one of Kelvin's own, as it saved
    it, with every module it imports (own_script): the lab's own scripts write beside themselves, which a fence would
    break mid-measurement, so a person approves each run of one, in auto mode too. Then: the model hasn't read text
    from outside the lab (gate.outside_reason with drives: the lab's own work's, a script's output, doesn't keep auto
    mode from its own drives; outside: a queue item's own mark, queued by a chat that had), every drive
    it sets is low-risk on an instrument Kelvin is sure of (gate.auto_drives: a plan's own judgement), it does no card
    action that drives the sample, and nothing in it is read as reaching past the gate (an address outside the lab, a
    maker's library, ctypes, COM, a program, the network, a device file, code it puts together as it runs). The
    reading is only a reason to ask: the run itself is fenced (kelvin_shim._fence, KELVIN_FENCE=auto), and what the
    fence refuses ends it. Asked for 2026-11-15. (covered, why: its reasons for the record, or what keeps auto mode
    from covering it.) now: only while auto mode is on; check_script asks as if it were."""
    if now and not gate.auto:
        return False, []
    own = prep.own
    if own is None:   # the lab's own script: a person approves each run, as ever
        return False, [LAB_EXPERIMENT if prep.found.experiment else LAB_SCRIPT]
    if own.why_not:
        return False, list(own.why_not)
    read = gate.outside_reason(drives=True)
    if read:
        return False, [read]
    if outside:
        return False, ["a chat queued it after it read text from outside the lab (%s), which could steer a model, so "
                       "a person approves" % outside]
    from .portholders import port_name
    found, blockers = prep.found, []
    blockers += ["it opens %s, outside the lab: auto mode covers only what the gate checks" % (port_name(a) or a)
                 for a in found.unknown]
    blockers += ["it uses %s, which reaches instruments past the gate" % m for m in found.libraries]
    texts, unread = _texts(prep)
    blockers += unread
    past = next((w for w in (_reaches_past(t, "the gate", found.libraries) for t in texts) if w), None)
    if past:
        blockers.append(past + ": auto mode covers only what the gate checks")
    placed = set()   # the addresses it opens that reading it found: the lab's, through the gate; the others, said
    for a in list(found.instruments.values()) + list(found.unknown):
        try:
            placed.add(canonical(a))
        except Exception:
            continue
    # what the card says reaches past the gate, in its words (reaches): an import whose name it builds was said
    # "can't read ahead" here beside a card that read it (a review of 0.3.64), and an alias of import_module not at all
    reach = None if past else next((r[0].partition(": ")[2] for r in (reaches(t, placed) for t in texts) if r), None)
    unread_reach = reach or next((w for w in (_unread_reach(t, placed) for t in texts) if w), None)
    if unread_reach:
        blockers.append(unread_reach + ": auto mode covers only what the gate checks")
    blockers += ["it does %s, which drives the sample: a person starts that" % a for a in found.actions]
    if any(n.startswith("Kelvin could not read the script ahead") for n in found.notes):
        blockers.append("Kelvin could not read it ahead, so it can't say what it drives")
    ok, why = gate.auto_drives(grants)
    if not ok:
        blockers += why
    if blockers:
        return False, blockers
    # what reading it found, said as that: code put together to hide an import reads as nothing, and its fence then
    # refuses what it reaches (check_script said "nothing in it reaches past the gate" of a script whose rehearsal's
    # fence refused four things: Alex, W046)
    from .gate import ENVELOPE_SAID
    sets = _no_grant_words(gate, prep, grants)   # (a drive inside the envelope is said beside the granted ones)
    # and the envelope it goes ahead in by name, with who set it (envelope_said), as a plan's card says it (Alex W061)
    env = gate.envelope_said(found.named) if any(ENVELOPE_SAID in w for w in sets) else ""
    return True, (why + [w for w in sets if w != NO_DRIVE_AWAY] if why else sets) + ([env] if env else []) + [
        "it is Kelvin's own, as it saved it, and runs fenced: Kelvin's read of it found nothing that reaches past the "
        "gate, and its fence ends the run at anything that does"]


def rehearse(lab: Any, prep: Prepared, seconds: float = REHEARSE_S, envelope: Any = None,
             twin: Any = None, real: Any = None, wire: Optional[List[Any]] = None,
             since: Optional[int] = None) -> Rehearsal:
    """An experiment run on a simulated copy of the lab (lab.make_twin), as it would run on the lab: every command
    through the twin's gate, which says yes to whatever a person would be asked (and lists it), its waits skipped on the
    simulated clock, nothing outside the simulated lab, and what its real run writes beside the script kept in its own
    folder (kelvin_shim._keep_writes); a file in the script's folder written for real all the same (a library's own
    compiled code, past what that turns aside) is a problem it says, never a clean rehearsal. Kelvin presses Stop on
    it after `seconds`: an experiment that then ends counts as one that ends. ScriptError: it can't be rehearsed (a
    script that doesn't use kelvin.lab may reach what the simulated lab can't stand in for; rehearsal_problem). twin:
    the simulated copy, made by the caller while it holds the lab (making one reads every instrument); else made here.
    Nothing it runs reaches past the simulated lab: its process refuses programs, native libraries, COM, the network
    and writing outside its own folder (kelvin_shim._fence). (No job object stops it starting a process, as run_python's
    has: a venv's python.exe on Windows starts the real Python as a second process.) real: the lab's own gate, whose
    Stop (a person's, or the agent's stop_run) stops the rehearsal too; then it is never a clean one (ended "stopped
    by a person", not ok), so nothing that waits on it (auto mode, the queue's approval) goes on to the real run.
    since: the lab gate's stops when the run was asked for (else as this begins): a Stop since then counts. wire: a
    list that gets each (instrument, command) the simulated instruments are sent, in order (vicheck compares it with a
    plan's)."""
    if not prep.found.experiment:
        raise ScriptError("%s doesn't use kelvin.lab, so Kelvin can't rehearse it: it may reach what the simulated lab "
                          "can't stand in for" % prep.name)
    why = rehearsal_problem(prep)
    if why:
        raise ScriptError("%s can't be rehearsed: %s" % (prep.name, why))
    from .agent.approval import stop_said
    from .eventlog import EventLog
    from .gate import SimulationApprover
    stops = None if real is None else real.stop_generation if since is None else since

    def person_stopped() -> bool:
        return stops is not None and real.stop_generation != stops

    def stopped_said(message: str) -> Rehearsal:   # who stopped the lab, said (any stop: a Stop, stop_run, an interlock)
        said = stop_said(real)
        return Rehearsal(False, "stopped by a person", message % said, 0.0, stop_said=said)
    twin = twin if twin is not None else lab.make_twin()
    if wire is not None:
        for name, inst in twin.instruments.items():
            def recorded(command: str, _write: Any = inst.backend.write, _name: str = name) -> Any:
                wire.append((_name, command))
                return _write(command)
            inst.backend.write = recorded
    gate = SafetyGate(twin, SimulationApprover(), EventLog(None, twin.clock), envelope=envelope, operator="dry-run")
    _, grants, problems = approval(gate, prep)
    if problems:
        return Rehearsal(False, "failed", "rehearsal on the simulated lab: %s before it started" % ENDED["failed"],
                         0.0, problems)
    if person_stopped():   # a Stop while the lab was copied: nothing runs, not even on the simulated lab
        return stopped_said("rehearsal on the simulated lab: %s before it started")
    # its own stops from here on: Kelvin's when its time runs out, a person's on the lab
    job = ScriptRun(gate, prep, RunStore(None), grants, set(), rehearsal=True, since=gate.stop_generation)
    t0 = twin.clock.now()
    timer = threading.Timer(seconds, gate.request_abort, args=("the rehearsal's time ran out",))
    timer.daemon = True
    timer.start()
    watching = threading.Event()
    if real is not None:   # a person's Stop on the lab stops its rehearsal too

        def watch() -> None:
            while not watching.wait(0.1):
                if person_stopped():   # whose, said once it ended (stop_said): any stop on the lab's own gate
                    gate.request_abort("a stop on the lab")
                    return
        threading.Thread(target=watch, name="kelvin-rehearsal-stop", daemon=True).start()
    try:
        report = job.execute()
    finally:
        timer.cancel()
        watching.set()
    lab_seconds = twin.clock.now() - t0
    commands: List[Dict[str, Any]] = []
    try:
        with open(Path(report.path) / "commands.jsonl", encoding="utf-8") as f:
            commands = [json.loads(line) for line in f if line.strip()]
    except (OSError, ValueError):
        pass
    finally:
        shutil.rmtree(report.path, ignore_errors=True)   # its own folder, made for it (RunStore(None))
    problems = []
    if report.status == "done":
        ended = "by itself"
    elif job.failed:
        ended, problems = "failed", [job.failed]
    elif job.killed:
        ended, problems = "not on Stop", [job.kill_why or "it did not end on Stop"]
    elif job.stopping == "stop requested":
        ended = "on Stop"
    else:
        ended, problems = "failed", [job.bye.get("error") or report.message]
    said = ""
    if person_stopped():   # whatever else it did: what it would have done next is not known, and the person wanted it
        ended = "stopped by a person"   # stopped, so it never counts as a clean rehearsal (auto mode, the queue)
        said = stop_said(real)   # who or what it was, never "a person" for stop_run's or an interlock's
    refused = [str(r) for r in job.bye.get("refused") or []]
    if refused:   # the error a refusal raised in it says the same: the refusal, said once (Alex, 2026-12-23)
        problems = [p for p in problems if not any(r in p for r in refused)]
    for r in refused:   # what its process refused, also when the experiment carried on, and why: once
        line = "its process refused: %s (a rehearsal reaches only the simulated lab)" % r
        if line not in problems:
            problems.append(line)
    if report.files:   # written among the lab's files for real, past what it turns aside: never a clean rehearsal
        problems.append("it wrote %s in %s's folder for real, in a library's own compiled code, which a rehearsal "
                        "can't keep in its own folder: %s the simulated lab's data now" % (
                            ", ".join(report.files[:5]) + (" and %d more" % (len(report.files) - 5)
                                                           if len(report.files) > 5 else ""),
                            prep.name, "it holds" if len(report.files) == 1 else "they hold"))
    problems = [_short_paths(p, prep) for p in problems]   # the script's name, not its folder's whole path, twice
    message = "rehearsal on the simulated lab: %s after %s of lab time, %d commands, %d rows" % (
        said or ENDED[ended], _dur(lab_seconds), len(commands), len(report.rows))
    kept = [str(f) for f in job.bye.get("elsewhere") or []]
    if kept:   # the real run writes them; the rehearsal kept them in its own folder (kelvin_shim._keep_writes)
        message += "; it wrote %s%s, as the real run does (the rehearsal kept %s in its own folder)" % (
            ", ".join(_short_paths(f, prep) for f in kept[:5]), " and %d more" % (len(kept) - 5) if len(kept) > 5
            else "", "it" if len(kept) == 1 else "them")
    # what its fence refused, in words: Kelvin's own refusal of an address outside the simulated lab first (it ended
    # the rehearsal), then each its process refused; never an import it refused as a module that isn't there (a
    # library's optional one, Pillow's cffi: the script goes on without it, and reading it ahead judges its imports)
    outside = [m.split(OUTSIDE_SIM, 1)[1].strip() for m in [str(job.failed or "")] if OUTSIDE_SIM in m]
    fenced = [_short_paths(w, prep) for w in ["reaching %s, outside the lab" % o for o in outside] +
              [fence_words(r) for r in refused if not r.startswith("import ")]]
    return Rehearsal(ended in ("by itself", "on Stop") and not problems, ended, message, lab_seconds, problems,
                     [str(r) for r in gate.approver.requests], commands, report.rows, report.columns, said,
                     list(dict.fromkeys(fenced)))


OUTSIDE_SIM = "a rehearsal reaches only the simulated lab, not "
# what a fence's audit event refuses, in the words a card says it: (its prefix, what it is)
_FENCE_KINDS = (("_winapi.Create", "starting a program"), ("subprocess", "starting a program"),
                ("os.system", "starting a program"), ("os.spawn", "starting a program"), ("os.exec", "starting a program"),
                ("os.posix_spawn", "starting a program"), ("os.startfile", "starting a program"),
                ("ctypes", "native code"), ("_ctypes", "native code"), ("socket", "the network"),
                ("winreg", "the registry"), ("import ", ""), ("writing ", ""), ("the device", ""))


def fence_words(what: str) -> str:
    """One refusal of a fence (an audit event: _winapi.CreatePipe, ctypes.dlsym) as a card says it: what it is, then
    the event ("starting a program (_winapi.CreatePipe)"); a write, an import or a device as it was said."""
    what = str(what).strip()
    for prefix, kind in _FENCE_KINDS:
        if what.startswith(prefix):
            return "%s (%s)" % (kind, what) if kind else what
    return what


def _short_paths(text: str, prep: Prepared) -> str:
    """A rehearsal's words with the script's own folder left out of each path in it (gate_leak_last.csv, beside the
    script): a queue's card pasted a whole Windows path, twice (Alex, 2026-12-23)."""
    out = str(text)
    for folder in {str(prep.folder), str(Path(prep.folder).resolve())}:
        for sep in ("\\", "/"):
            out = out.replace(folder.rstrip("\\/") + sep, "")
    return out


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _same_value(a: Any, b: Any) -> bool:
    """A recorded value and a reading's or setting's, the same number (to the last digits a float keeps through a
    copy: float32, JSON) or the same trace, point for point."""
    if isinstance(a, tuple) or isinstance(b, tuple):
        return isinstance(a, tuple) and isinstance(b, tuple) and len(a) == len(b) and a == b
    if not (_number(a) and _number(b)):
        return False
    if a == b:
        return True
    a, b = float(a), float(b)
    return math.isfinite(a) and math.isfinite(b) and abs(a - b) <= 1e-12 * max(abs(a), abs(b))


@dataclass
class _Follow:
    """A recorded column, row by row, against the readings and settings it may record (ScriptRun._follow)."""
    keys: Optional[Set[str]] = None   # those it equalled in every row so far (None: no row yet)
    by_object: bool = False           # kelvin.record named one by the very object (lab.get's, lab.set's value)
    whole: bool = True                # every value a whole number (a trace's never is)


TRUE = ("true", "on", "yes", "1")
FALSE = ("false", "off", "no", "0")


def _live_value(name: str, now: Any, value: Any) -> Any:
    """A live input's new value, as the type of its value now. ValueError: one it can't take, in words."""
    if isinstance(now, bool):
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in TRUE or text in FALSE:
            return text in TRUE
        raise ValueError("%s takes true or false, not %r" % (name, value))
    if isinstance(now, int):
        try:
            x = float(value)
        except (TypeError, ValueError):
            x = None
        if x is None or isinstance(value, bool) or not math.isfinite(x) or x != int(x):
            raise ValueError("%s takes a whole number, not %r" % (name, value))
        return int(x)
    if isinstance(now, float):
        try:
            if isinstance(value, bool) or not math.isfinite(float(value)):
                raise ValueError   # nan and inf are no set points
            return float(value)
        except (TypeError, ValueError):
            raise ValueError("%s takes a number, not %r" % (name, value)) from None
    if isinstance(now, str):
        return str(value)
    return value


def _plain(value: Any) -> Any:
    """A value as it goes to the script: numpy's numbers and arrays as Python's own, tuples as lists."""
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    tolist = getattr(value, "tolist", None)
    if callable(tolist) and not isinstance(value, (str, bytes)):
        return _plain(tolist())
    return value


class _Refuse(Exception):
    """A request the script's stand-in gets an error for; stop: the run stops (a refusal, a person's no)."""

    def __init__(self, message: str, stop: bool = True):
        super().__init__(message)
        self.stop = stop
