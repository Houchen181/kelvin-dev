"""Teledyne Princeton Instruments cameras and spectrographs (PyLoN, PIXIS, ProEM... on an IsoPlane, SpectraPro or HRS)
through LightField, Princeton's own program. Kelvin starts LightField, a normal window people can watch and use, and
drives it through LightField's automation interface (.NET, reached with pythonnet, which Kelvin's Windows app brings).

    lightfield://<experiment>             the experiment saved in LightField to load (lightfield:// keeps the one
                                          LightField opens); ?visible=0 starts LightField without its window

LightField then has the camera: one program per camera, so a LightField someone opened by hand is closed first, and
Kelvin's PICam route (princeton.py) is not used for the same camera. Kelvin changes only what a person or a plan sets;
the experiment as saved in LightField stays as it was.

Paths: exposure (s), frames (captured per reading, averaged), grating (as LightField names it, [blaze,grooves][index]
[turret], or its grooves per mm), center_wavelength (nm), temperature and setpoint (C), temperature_status,
experiment, and the readings frame (an image), spectrum (the frame's rows summed for each column) with wavelengths
(nm, from LightField's calibration of the spectrograph), and the frame's mean, max, min and sum."""
from __future__ import annotations

import ctypes
import logging
import os
import re
import sys
import threading
import time
import urllib.parse
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

from . import cleanstart, drivers, envs, makererrors
from .adapters import AdapterError
from .cameras import Camera
from .cards import Card

log = logging.getLogger("kelvin")
STEP_S = 0.2
MOVE_TIMEOUT_S = 120.0                # a grating turn, or a long move of the spectrograph
# a capture is waited for each frame's exposure and FRAME_S more (a PyLoN reads a 2048 x 2048 chip in 42 s at its
# slowest), and CAPTURE_S on top: LightField's Capture has no time limit of its own, and one that never returned
# held the camera, and the lab, for good
FRAME_S = 60.0
CAPTURE_S = 120.0
GRATING = re.compile(r"^\[([^,\]]*),\s*(\d+)\]")   # LightField's "[550nm,900][1][0]": blaze, grooves per mm
# LightField's automation host, and LightField: what Windows' log names when they die (makererrors)
PROGRAMS = ("AddInProcess.exe", "AddInProcess32.exe", "LightField.exe")
STATUS = {"locked": "locked", "unlocked": "unlocked", "faulted": "faulted"}
# LightField runs in a host process of its own that its automation starts from inside Kelvin's process
# (AddInProcess.exe, .NET's): Kelvin tells its own by their being new when it starts LightField
HOSTS = ("addinprocess.exe", "addinprocess32.exe")
CLOSE_S = 90.0      # LightField closing (an acquisition stopped, Dispose, its host gone) is waited for this long at most
STOP_S = 15.0       # an acquisition LightField runs is stopped first, and waited for this long at most
ENDING_S = 10.0     # a host that was ended but hasn't gone after this long is stuck (a thread of it in a driver)
START_WAIT_S = 20.0  # another LightField start of this Kelvin's that hasn't come back is waited for this long
START_S = 330.0     # LightField's start is waited for this long at most (the lab's own wait is drivers.OPEN_S's 300 s)
_STARTING = threading.Lock()   # one LightField start at a time: its host is the one that is new
_CLOSES = threading.Condition()   # and none while one of this Kelvin's LightFields still closes (it has the camera)
_CLOSING = [0]


def _first(e: BaseException) -> str:
    text = str(e).strip()
    return text.splitlines()[0][:200] if text else type(e).__name__


def _hosts() -> Dict[int, float]:
    """LightField's hosts that this Kelvin started and that are there now: {process number: when it started}; {}
    where Kelvin can't tell (not Windows, no psutil)."""
    if sys.platform != "win32":
        return {}
    try:
        import psutil
        found: Dict[int, float] = {}
        for child in psutil.Process(os.getpid()).children():
            try:
                if child.name().lower() in HOSTS:
                    found[child.pid] = child.create_time()
            except psutil.Error:
                continue
        return found
    except Exception:
        return {}


def _host_state(pid: int, started: float) -> str:
    """A LightField host's state: "gone"; "ending" (ended, but a thread of it is stuck in a driver: Windows keeps it,
    with what it holds, until it restarts); "running"; "" when Kelvin can't tell."""
    try:
        import psutil
    except ImportError:
        return ""
    try:
        if abs(psutil.Process(pid).create_time() - started) > 1.0:
            return "gone"   # that number is a newer process's
    except psutil.NoSuchProcess:
        return "gone"
    except Exception:
        return ""
    from .portholders import process_state
    return process_state(pid) or "running"


def _wait_gone(hosts: Dict[int, float], until: float) -> Dict[int, str]:
    """Waits until these hosts have gone, `until` (time.monotonic()) at the latest, and less for one that stays
    "ending" (ENDING_S: it is stuck, and waiting doesn't help): {the ones still there: their state}."""
    left = dict(hosts)
    states: Dict[int, str] = {}
    ending: Dict[int, float] = {}
    while left:
        now = time.monotonic()
        for pid in list(left):
            state = _host_state(pid, left[pid])
            if state == "gone":
                left.pop(pid)
                continue
            states[pid] = state
            if state == "ending":
                ending.setdefault(pid, now)
        stuck = all(pid in ending and now - ending[pid] >= ENDING_S for pid in left)
        if not left or now >= until or stuck:
            break
        time.sleep(STEP_S)
    return {pid: states.get(pid, "") for pid in left}


def _numbers(hosts: Dict[int, float]) -> str:
    return ", ".join(str(pid) for pid in sorted(hosts))


def _new_hosts(before: Dict[int, float]) -> Dict[int, float]:
    """The hosts there now that weren't before, by number and start (a number Windows gave anew is a new host)."""
    return {pid: t for pid, t in _hosts().items() if before.get(pid) != t}


def root() -> Optional[str]:
    """LightField's folder: LIGHTFIELD_ROOT (its installer sets it), else where it installs by default."""
    default = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Princeton Instruments", "LightField")
    for folder in (os.environ.get("LIGHTFIELD_ROOT", ""), default):
        if folder and os.path.isdir(folder):
            return folder
    return None


def note() -> str:
    """For the instrument scan: whether Kelvin could drive a camera through LightField here."""
    folder = root() if sys.platform == "win32" else None
    if folder is None:
        return ""
    return ("LightField: installed (%s). Kelvin drives the camera and spectrograph through it, not through its "
            "window: add_instrument with address lightfield://<experiment saved in LightField> and card "
            "princeton/lightfield" % folder)


def documents() -> str:
    """This person's Documents folder as Windows has it (probe.documents)."""
    from .probe import documents as theirs
    return theirs()


def experiments_folder() -> Optional[str]:
    """Where LightField keeps its saved experiments: Experiments in its working folder, Documents\\LightField."""
    folder = os.path.join(documents(), "LightField", "Experiments")
    return folder if os.path.isdir(folder) else None


def _bare(name: str) -> str:
    base = re.split(r"[\\/]", name.strip())[-1]
    return base[:-4] if base.lower().endswith(".lfe") else base


def saved_experiments(experiment: Any) -> Optional[List[str]]:
    """The experiments saved in LightField, by name: its automation's own list (GetSavedExperiments, where this
    LightField has it), else the .lfe files in its Experiments folder; None when Kelvin can't tell."""
    listing = getattr(experiment, "GetSavedExperiments", None)
    if callable(listing):
        try:
            return sorted({_bare(str(n)) for n in listing() if str(n).strip()}, key=str.casefold)
        except Exception:
            pass
    folder = experiments_folder()
    if folder is None:
        return None
    try:
        return sorted((f[:-4] for f in os.listdir(folder) if f.lower().endswith(".lfe")), key=str.casefold)
    except OSError:
        return None


def resolve(wanted: str, saved: List[str]) -> Tuple[Optional[str], List[str]]:
    """The saved experiment a name means (names.resolve): exactly, else whatever the case, else whatever the case,
    spaces and punctuation ("experiment 7" is Experiment7); otherwise (None, the ones it may be), for the person to
    choose. A close name alone is never taken (Experiment1 for Experiment7)."""
    from .names import resolve as matched
    return matched(wanted, saved)


def not_saved(name: str, wanted: str, near: List[str], saved: List[str]) -> str:
    """A name LightField has no experiment for, in words, with what it has: Kelvin never asks LightField to load it."""
    listed = ", ".join(saved[:20]) + (" and %d more" % (len(saved) - 20) if len(saved) > 20 else "")
    return ("%s: LightField has no saved experiment %r%s%s. Kelvin didn't ask LightField to load it (LightField 6 stops "
            "its automation on a name it doesn't have): use lightfield://<the name as saved>, or save the experiment "
            "in LightField first" % (name, wanted, "; did you mean %s?" % " or ".join(near) if near else "",
                                     " (saved: %s)" % listed if saved else " (none is saved yet)"))


def died(name: str, doing: str, e: BaseException, since: float) -> str:
    """A call into LightField that failed, in words: LightField's own last words from Windows' log when its
    automation died meanwhile (the link ended), as they say what went wrong (makererrors)."""
    text = "%s: LightField couldn't %s (%s)" % (name, doing, _first(e))
    if makererrors.link_ended(e):
        last = makererrors.said(PROGRAMS, since)
        text += ("; LightField's automation stopped%s" % (": " + last if last else " (Windows' log names no error)"))
    return text


def load_lightfield() -> Any:
    """LightField's automation classes, from LightField's own folder (LightField 5 or later)."""
    if sys.platform != "win32":
        raise AdapterError("LightField runs on Windows")
    folder = root()
    if folder is None:
        raise AdapterError("LightField isn't installed here (no LIGHTFIELD_ROOT, nor Princeton Instruments\\LightField "
                           "in Program Files)")
    try:
        import clr   # pythonnet
    except Exception as e:
        raise AdapterError("Kelvin can't reach .NET here, which LightField's automation needs (%s): %s"
                           % (_first(e), envs.missing("pythonnet")))
    for path in (folder, os.path.join(folder, "AddInViews")):
        if os.path.isdir(path) and path not in sys.path:
            sys.path.append(path)
    for version in ("V5", "V4"):
        try:
            clr.AddReference("PrincetonInstruments.LightFieldView" + version)
            clr.AddReference("PrincetonInstruments.LightField.Automation" + version)
            break
        except Exception:
            continue
    else:
        raise AdapterError("LightField's automation libraries aren't in %s "
                           "(PrincetonInstruments.LightField.AutomationV5 or V4)" % folder)
    try:
        clr.AddReference("PrincetonInstruments.LightFieldAddInSupportServices")
        from PrincetonInstruments.LightField.Automation import Automation   # type: ignore
        from PrincetonInstruments.LightField.AddIns import (CameraSettings, ExperimentSettings,   # type: ignore
                                                            SpectrometerSettings)
        from System import Int32, String   # type: ignore
        from System.Collections.Generic import List as NetList   # type: ignore
    except Exception as e:
        raise AdapterError("LightField's automation didn't load (%s)" % _first(e))
    return SimpleNamespace(Automation=Automation, CameraSettings=CameraSettings, ExperimentSettings=ExperimentSettings,
                           SpectrometerSettings=SpectrometerSettings, no_arguments=lambda: NetList[String](),
                           Int32=Int32)


def _to_numpy(data: Any, np: Any) -> Any:
    """A .NET array as numpy: its memory copied at once (pinned), else element by element."""
    try:
        from System.Runtime.InteropServices import GCHandle, GCHandleType   # type: ignore
        kind = {"UInt16": "<u2", "UInt32": "<u4", "Int32": "<i4", "Single": "<f4",
                "Double": "<f8"}[data.GetType().GetElementType().Name]
        count = int(data.Length)
        handle = GCHandle.Alloc(data, GCHandleType.Pinned)
        try:
            raw = ctypes.string_at(handle.AddrOfPinnedObject().ToInt64(), count * np.dtype(kind).itemsize)
        finally:
            handle.Free()
        return np.frombuffer(raw, dtype=kind).copy()
    except Exception:
        return np.asarray(list(data))


class LightFieldCamera(Camera):
    # Kelvin quitting closes LightField, as a person would, and waits for it (close_s): left open, LightField's host was
    # ended with Kelvin's process, the camera open, and stayed stuck in a driver holding PICam's locks, the
    # spectrograph's COM port and two of Kelvin's own files (field reports 2026-11-29 and 2026-12-09)
    close_at_quit = True
    close_s = CLOSE_S

    def __init__(self, name: str, card: Card, address: str, module: Any = None):
        super().__init__(name, card, address)
        self.auto: Any = None
        self.hosts: Dict[int, float] = {}   # the LightField host this connection started: {process number: its start}
        self._closing = threading.Lock()
        url = urllib.parse.urlparse(address)
        self.wanted = urllib.parse.unquote((url.netloc or url.path).strip("/"))
        query = dict(urllib.parse.parse_qsl(url.query))
        visible = query.get("visible", "1").lower() not in ("0", "false", "no", "off")
        self.api = module if module is not None else load_lightfield()
        self.region: Optional[Tuple[int, int, int]] = None   # the last frame's columns: x, width, binning
        self._warned = False
        log.info("%s: starting LightField%s", name, " (%s)" % self.wanted if self.wanted else "")
        # Kelvin's exit waits for this opening as for a closing (drivers.opening): an exit in the middle of it ended
        # LightField's host half started; one that ends after Kelvin began to quit closes LightField again at once
        with drivers.opening(name, START_S):
            self._open(visible)
            if drivers.quitting():
                self.close()
                raise AdapterError("%s: Kelvin is quitting: LightField, which had just started, was closed again" % name)

    def _open(self, visible: bool) -> None:
        name = self.name
        self._start(visible)
        try:
            self.experiment = self.auto.LightFieldApplication.Experiment
        except Exception as e:
            self.close()
            raise AdapterError("%s: LightField didn't start (%s)" % (name, _first(e)))
        if self.wanted:   # checked against what is saved first: LightField 6 stops its automation on a name it
            # doesn't have (field report 2026-12-09: "experiment 7" for Experiment7.lfe, four times)
            chosen, saved = self.wanted, saved_experiments(self.experiment)
            if saved is not None:
                found, near = resolve(self.wanted, saved)
                if found is None:
                    self.close()
                    raise AdapterError(not_saved(name, self.wanted, near, saved))
                if found != self.wanted:
                    log.info("%s: LightField's experiment %r for %r", name, found, self.wanted)
                chosen = found
            began = time.time()
            try:
                loaded = self.experiment.Load(chosen)
            except Exception as e:
                self.close()
                raise AdapterError(died(name, "load the experiment %r" % chosen, e, began))
            if not loaded:
                self.close()
                raise AdapterError(not_saved(name, chosen, [], saved or []) if saved is not None else
                                   "%s: LightField has no saved experiment %r: save it in LightField first, or check "
                                   "its name" % (name, chosen))

    def _start(self, visible: bool) -> None:
        """LightField started through its automation, its host (the process LightField runs in) noted, and started
        without Kelvin's own DLL folder or PATH (cleanstart): with them, it ran on Kelvin's copy of Windows' C runtime,
        and a host stuck in a driver kept Kelvin's files mapped, so Kelvin's update couldn't install (2026-12-10)."""
        with _CLOSES:   # a LightField of this Kelvin's still closing (changed, connected again) has the camera
            if not _CLOSES.wait_for(lambda: _CLOSING[0] == 0, timeout=CLOSE_S):
                log.warning("%s: another LightField of Kelvin's is still closing; starting this one anyway",
                            self.name)
        if not _STARTING.acquire(timeout=START_WAIT_S):
            raise AdapterError("%s: LightField is still starting for an earlier try to connect it, which hasn't come "
                               "back after %d s: is a LightField window waiting for an answer (\"LightField has "
                               "stopped working\")? Answer it in LightField, then connect again" % (
                                   self.name, round(START_WAIT_S)))
        try:
            before = _hosts()
            try:
                with cleanstart.started_clean(lambda: bool(_new_hosts(before)), "LightField's host"):
                    self.auto = self.api.Automation(visible, self.api.no_arguments())
            except Exception as e:
                raise AdapterError("%s: LightField didn't start (%s)" % (self.name, _first(e)))
            finally:
                self.hosts = _new_hosts(before)
        finally:
            _STARTING.release()
        log.info("%s: LightField started (%s)", self.name, "its host: process %s" % _numbers(self.hosts)
                 if self.hosts else "its host process isn't known")

    # ------------------------------------------------------------------ LightField's settings

    def _exists(self, setting: Any) -> bool:
        try:
            return bool(self.experiment.Exists(setting))
        except Exception:
            return False

    def _frames_setting(self) -> Any:
        """The frames to store: AcquisitionFramesToStore in LightField 6 (as its Python samples set it),
        FrameSettingsFramesToStore in older LightFields."""
        es = self.api.ExperimentSettings
        for name in ("AcquisitionFramesToStore", "FrameSettingsFramesToStore"):
            setting = getattr(es, name, None)
            if setting is not None:
                return setting
        raise AdapterError("%s: this LightField has no setting for the frames to store" % self.name)

    def _get(self, setting: Any, what: str) -> Any:
        if not self._exists(setting):
            raise AdapterError("%s: the experiment has no %s (is the camera or spectrograph in it?)" % (self.name, what))
        try:
            return self.experiment.GetValue(setting)
        except Exception as e:
            raise AdapterError("%s: LightField didn't give the %s (%s)" % (self.name, what, _first(e)))

    def _set(self, setting: Any, value: Any, what: str) -> None:
        if not self._exists(setting):
            raise AdapterError("%s: the experiment has no %s (is the camera or spectrograph in it?)" % (self.name, what))
        if self._running():
            raise AdapterError("%s: LightField is acquiring (Run or Acquire in its window): stop it first" % self.name)
        try:
            valid = getattr(self.experiment, "IsValid", None)
            if valid is not None and not valid(setting, value):
                raise AdapterError("%s: LightField doesn't take %s %s for this camera or spectrograph" % (
                    self.name, what, value))
            self.experiment.SetValue(setting, value)
        except AdapterError:
            raise
        except Exception as e:
            raise AdapterError("%s: LightField didn't take the %s (%s)" % (self.name, what, _first(e)))

    def _options(self, setting: Any) -> List[str]:
        try:
            return [str(o) for o in self.experiment.GetCurrentCapabilities(setting)]
        except Exception:
            return []

    def _running(self) -> bool:
        try:
            return bool(self.experiment.IsRunning)
        except Exception:
            return False

    def _settle(self) -> None:
        """Wait while LightField moves the spectrograph (a grating or center wavelength just set)."""
        deadline = time.monotonic() + MOVE_TIMEOUT_S
        while True:
            try:
                moving = bool(self.experiment.IsUpdating)
            except Exception:
                return
            if not moving:
                return
            if time.monotonic() > deadline:
                raise AdapterError("%s: the spectrograph is still moving after %d s" % (self.name, MOVE_TIMEOUT_S))
            time.sleep(STEP_S)

    def _grating(self, value: Any) -> str:
        """A grating as LightField names it, from that name or from its grooves per mm."""
        text = str(value).strip()
        options = self._options(self.api.SpectrometerSettings.Grating)
        if not options or text in options:
            return text
        try:
            grooves = int(float(text))
        except ValueError:
            raise AdapterError("%s: grating is one of %s, or its grooves per mm" % (self.name, ", ".join(options)))
        hits = [o for o in options if GRATING.match(o) and int(GRATING.match(o).group(2)) == grooves]
        if len(hits) != 1:
            raise AdapterError("%s: %s grooves/mm %s: the spectrograph has %s" % (
                self.name, grooves, "fits more than one grating" if hits else "fits no grating", ", ".join(options)))
        return hits[0]

    def _frames(self) -> int:
        try:
            return max(1, min(10000, int(self._get(self._frames_setting(), "frames"))))
        except AdapterError:
            return 1

    # ------------------------------------------------------------------ Kelvin's paths

    def get_setting(self, path: str) -> Any:
        cs, ss = self.api.CameraSettings, self.api.SpectrometerSettings
        if path == "exposure":
            return float(self._get(cs.ShutterTimingExposureTime, "exposure time")) / 1000.0
        if path == "frames":
            return self._frames()
        if path == "center_wavelength":
            return float(self._get(ss.GratingCenterWavelength, "center wavelength"))
        if path == "grating":
            return str(self._get(ss.Grating, "grating"))
        if path == "temperature":
            return float(self._get(cs.SensorTemperatureReading, "sensor temperature"))
        if path == "setpoint":
            return float(self._get(cs.SensorTemperatureSetPoint, "temperature setpoint"))
        if path == "temperature_status":
            return STATUS.get(str(self._get(cs.SensorTemperatureStatus, "temperature status")).lower(), "?")
        if path == "experiment":
            return str(getattr(self.experiment, "Name", "") or self.wanted)
        if path == "spectrum":
            frame = self._frame(fresh=True)
            return [float(x) for x in frame.sum(axis=0)]
        if path == "wavelengths":
            return self.wavelengths()
        return super().get_setting(path)

    def set(self, path: str, value: Any) -> None:
        cs, es, ss = self.api.CameraSettings, self.api.ExperimentSettings, self.api.SpectrometerSettings
        if path == "exposure":
            self._set(cs.ShutterTimingExposureTime, float(value) * 1000.0, "exposure time")
        elif path == "frames":
            self._set(self._frames_setting(), getattr(self.api, "Int32", int)(int(value)), "frames")   # .NET's Int32
        elif path == "center_wavelength":
            self._set(ss.GratingCenterWavelength, float(value), "center wavelength")
            self._settle()
        elif path == "grating":
            self._set(ss.Grating, self._grating(value), "grating")
            self._settle()
        elif path == "setpoint":
            self._set(cs.SensorTemperatureSetPoint, float(value), "temperature setpoint")
        else:
            raise AdapterError("%s: %r can't be set" % (self.name, path))
        self._last = None

    def snap(self) -> Any:
        """Capture the experiment's frames (no file saved) and average them; the frame of its first region."""
        if self._running():
            raise AdapterError("%s: LightField is acquiring (Run or Acquire in its window): stop it first" % self.name)
        try:
            ready = bool(self.experiment.IsReadyToRun)
        except Exception:
            ready = True
        if not ready:
            raise AdapterError("%s: LightField isn't ready to acquire: is the camera connected, and in the experiment?"
                               % self.name)
        import numpy as np   # in the app
        count = self._frames()
        try:
            exposure = max(0.0, float(self.get_setting("exposure")))
        except Exception:
            exposure = 0.0
        try:   # past its time the connection ends (DriverBackend.bounded): connecting again starts LightField afresh
            data = self.bounded(CAPTURE_S + count * (exposure + FRAME_S), "LightField's capture",
                                self.experiment.Capture, count)
        except AdapterError:
            raise
        except Exception as e:
            raise AdapterError("%s: LightField's capture failed (%s)" % (self.name, _first(e)))
        if data is None:
            raise AdapterError("%s: LightField's capture returned no data" % self.name)
        try:
            first = data.Regions[0]
            self.region = (int(first.X), int(first.Width), max(1, int(first.XBinning)))
        except Exception:
            self.region = None
        stack = []
        for k in range(count):
            try:
                image = data.GetFrame(0, k)
                stack.append(_to_numpy(image.GetData(), np).reshape(int(image.Height), int(image.Width)))
            except Exception as e:
                raise AdapterError("%s: LightField's frame %d couldn't be read (%s)" % (self.name, k + 1, _first(e)))
        return np.mean(stack, axis=0) if len(stack) > 1 else stack[0]

    def wavelengths(self) -> List[float]:
        """The wavelength of each column of the latest frame (its region and binning), from LightField's calibration
        of the spectrograph; column numbers when the experiment has no calibrated spectrograph."""
        try:
            calibration = [float(x) for x in (self.experiment.SystemColumnCalibration or [])]
        except Exception:
            calibration = []
        x, width, binning = self.region or self._sensor_columns(len(calibration))
        columns = width // binning
        if not calibration:
            if not self._warned:
                log.warning("%s: LightField has no wavelength calibration: wavelengths are column numbers", self.name)
                self._warned = True
            return [float(k) for k in range(columns)]
        out = []
        for k in range(columns):
            part = calibration[x + k * binning:x + (k + 1) * binning]
            out.append(sum(part) / len(part) if part else float("nan"))
        return out

    def _sensor_columns(self, known: int) -> Tuple[int, int, int]:
        try:
            full = self.experiment.FullSensorRegion
            return int(full.X), int(full.Width), max(1, int(full.XBinning))
        except Exception:
            return 0, known, 1

    def identity(self) -> str:
        return "Teledyne Princeton Instruments,LightField,%s" % (self.get_setting("experiment") or "experiment")

    def close(self) -> None:
        """LightField closed as a person closes it, each step logged, CLOSE_S at most: an acquisition it runs stopped,
        no question asked (a question nobody answers would keep it open), Dispose (LightField closes, and lets go of
        the camera and the spectrograph), then its host waited for until it has gone. Kelvin quitting waits for this
        (close_s): left to Kelvin's exit, the host was ended with the camera open and got stuck in a driver."""
        lock = getattr(self, "_closing", None) or threading.Lock()
        with lock:
            auto, self.auto = getattr(self, "auto", None), None
        if auto is None:
            return
        with _CLOSES:
            _CLOSING[0] += 1
        try:
            self._close(auto)
        finally:
            with _CLOSES:
                _CLOSING[0] -= 1
                _CLOSES.notify_all()

    def _close(self, auto: Any) -> None:
        began = time.monotonic()
        hosts = dict(getattr(self, "hosts", None) or {})
        log.info("%s: closing LightField%s", self.name, " (its host: process %s)" % _numbers(hosts) if hosts else "")
        self._stop()
        if drivers.quitting():   # as Kelvin quits, a question nobody answers would keep LightField open until Kelvin's
            # exit ends its host half closed; otherwise a question LightField asks (save the experiment?) is the
            # person's, in its window, and Kelvin waits for their answer
            try:
                auto.LightFieldApplication.UserInteractionManager.SuppressUserInteraction = True
                log.info("%s: LightField asks nothing as Kelvin quits", self.name)
            except Exception as e:
                log.info("%s: LightField's questions couldn't be switched off (%s)", self.name, _first(e))
        try:
            auto.Dispose()   # closes the LightField that Kelvin started, and with it the camera
            log.info("%s: LightField's automation closed it (%.1f s)", self.name, time.monotonic() - began)
        except Exception as e:
            log.warning("%s: LightField's automation couldn't close it (%s)", self.name, _first(e))
        if not hosts:
            return
        left = _wait_gone(hosts, began + CLOSE_S)
        if not left:
            log.info("%s: LightField's host has gone (%.1f s)", self.name, time.monotonic() - began)
        for pid, state in left.items():
            if state == "ending":
                log.warning("%s: LightField's host (process %d) was ended but can't go: a thread of it is stuck in a "
                            "driver, and it may still hold PICam's locks and the spectrograph's port "
                            "(free_picam_locks frees PICam's)", self.name, pid)
            else:
                log.warning("%s: LightField's host (process %d) is still there after %d s", self.name, pid,
                            round(time.monotonic() - began))

    def _stop(self) -> None:
        """An acquisition LightField runs (Run or Acquire in its window, or a capture Kelvin let go of) stopped before
        LightField closes, STOP_S at most."""
        if not self._running():
            return
        try:
            self.experiment.Stop()
        except Exception as e:
            log.warning("%s: LightField was acquiring and didn't stop (%s)", self.name, _first(e))
            return
        end = time.monotonic() + STOP_S
        while self._running() and time.monotonic() < end:
            time.sleep(STEP_S)
        log.info("%s: LightField was acquiring; %s", self.name,
                 "still is after %d s" % round(STOP_S) if self._running() else "stopped")
