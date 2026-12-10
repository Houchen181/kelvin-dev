"""What a program started from inside Kelvin's own process inherits from it, and how a maker's program is started
without Kelvin's own files.

The packaged Kelvin (PyInstaller) has its own DLL folder, <app>\\_internal: the bootloader sets it as the process's DLL
directory (SetDllDirectoryW), and Windows hands that to every process Kelvin starts, where it comes before Windows' own
System32. PATH also gets <app>\\_internal\\pywin32_system32. A maker's program started from inside Kelvin's process (a
maker's library that starts its own program: LightField's automation starts LightField's host, AddInProcess.exe) then
loaded Kelvin's own VCRUNTIME140.dll and VCRUNTIME140_1.dll instead of Windows' own. Field report 2026-12-10: such a
host, ended but stuck in a camera driver, kept those two files of Kelvin's mapped, Windows' Restart Manager could not
close it, and Kelvin's update never installed (Kelvin 0.3.56 to 0.3.57).

started_clean: while a maker's library starts its program, that program inherits neither; Kelvin's own loads keep
finding Kelvin's folder meanwhile (os.add_dll_directory). From source Kelvin has neither, and nothing changes."""
from __future__ import annotations

import contextlib
import logging
import os
import sys
import threading
import time
from typing import Any, Callable, Iterator, List, Optional

log = logging.getLogger("kelvin")
START_S = 30.0   # how long a start may take before Kelvin's own settings come back anyway
STEP_S = 0.05    # how often the start is looked at
_LOCK = threading.Lock()   # one clean start at a time: each puts back what it found
_KEPT: List[Any] = []      # os.add_dll_directory's handle for Kelvin's own folder, kept for Kelvin's life


def app_folder() -> Optional[str]:
    """The packaged Kelvin's own folder (Kelvin.exe's, with _internal in it); None when Kelvin runs from source."""
    if not getattr(sys, "frozen", False):
        return None
    return os.path.dirname(os.path.abspath(sys.executable))


def _inside(path: str, folder: str) -> bool:
    try:
        path = os.path.normcase(os.path.abspath(path.strip().strip('"')))
        folder = os.path.normcase(os.path.abspath(folder))
    except (TypeError, ValueError):
        return False
    return path == folder or path.startswith(folder.rstrip("\\/") + os.sep)


def without(path: str, folder: str) -> str:
    """A PATH without the entries in Kelvin's own folder (or in it)."""
    return os.pathsep.join(p for p in path.split(os.pathsep) if p and not _inside(p, folder))


def _kernel32() -> Any:
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetDllDirectoryW.argtypes = [wintypes.DWORD, wintypes.LPWSTR]
    k32.GetDllDirectoryW.restype = wintypes.DWORD
    k32.SetDllDirectoryW.argtypes = [wintypes.LPCWSTR]
    k32.SetDllDirectoryW.restype = wintypes.BOOL
    return k32


def dll_directory() -> str:
    """This process's DLL directory (SetDllDirectoryW's), "" for none or off Windows."""
    if not sys.platform.startswith("win"):
        return ""
    import ctypes
    k32 = _kernel32()
    buf = ctypes.create_unicode_buffer(32768)
    return buf.value if k32.GetDllDirectoryW(32768, buf) else ""


@contextlib.contextmanager
def started_clean(started: Callable[[], bool], what: str = "a program", limit: float = START_S,
                  folder: Optional[str] = None) -> Iterator[None]:
    """While the block starts a program from inside Kelvin's process, that program inherits neither Kelvin's DLL
    directory nor Kelvin's folders on PATH: both are as a program started from the Start menu has them, from the
    block's start until started() says the program is there, `limit` seconds pass, or the block ends; then Kelvin's
    again. Kelvin's own loads (Python's, ctypes') still find Kelvin's folder meanwhile (os.add_dll_directory, kept).
    folder: Kelvin's own folder (app_folder(); none from source, and nothing changes)."""
    folder = folder or app_folder()
    if not sys.platform.startswith("win") or not folder:
        yield
        return
    with _LOCK:
        k32 = _kernel32()
        was_dir = dll_directory()
        was_path = os.environ.get("PATH")
        if was_dir and not _KEPT:
            try:
                _KEPT.append(os.add_dll_directory(was_dir))
            except (OSError, AttributeError):
                pass
        clean_path = without(was_path or "", folder)
        done = threading.Event()
        lock = threading.Lock()

        def back(why: str) -> None:
            with lock:
                if done.is_set():
                    return
                if was_dir:
                    k32.SetDllDirectoryW(was_dir)
                if was_path is not None and os.environ.get("PATH") == clean_path:   # not one set meanwhile
                    os.environ["PATH"] = was_path
                done.set()
            log.info("%s started without Kelvin's own DLL folder or PATH (%s); Kelvin's are back", what, why)

        k32.SetDllDirectoryW(None)
        if was_path is not None:
            os.environ["PATH"] = clean_path

        def watch() -> None:
            end = time.monotonic() + limit
            while not done.is_set():
                try:
                    if started():
                        back("it is there")
                        return
                except Exception:
                    pass
                if time.monotonic() >= end:
                    back("not there after %d s" % round(limit))
                    return
                done.wait(STEP_S)

        threading.Thread(target=watch, name="kelvin-clean-start", daemon=True).start()
        try:
            yield
        finally:
            back("its start returned")
