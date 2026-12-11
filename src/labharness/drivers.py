"""Instruments driven through their vendor's software instead of text commands over VISA.

A card for such an instrument still has command templates, in a small neutral language its driver translates:
    "SET <path> {value}"   and   "GET <path>"
so the safety gate (limits, ramps, approvals, raw-command checks), the twins and the run engine treat it exactly
like a SCPI instrument. The address names the driver:
    zhinst://dev3456                      Zurich Instruments (MFLI, MFIA, HF2LI, UHFLI...) through LabOne (zhinst-core)
    zhinst://dev3456?host=10.0.0.5&port=8004&interface=1GbE
    qd://192.168.1.20                     Quantum Design PPMS, DynaCool, VersaLab, MPMS3 through MultiPyVu
    m2://10.0.0.8:9360                    M Squared lasers (SolsTiS...): JSON over TCP (m2.py)
    toptica://10.0.0.9                    TOPTICA DLC pro: its command line (decop.py)
    qick://10.0.0.50:8888/myqick          RFSoC boards running QICK, through its Pyro4 server (rfsoc.py)
    http://10.0.0.7:20022/v1              instruments with a web API, e.g. a PHAROS laser (webapi.py)
    lib://COM4?python=...&path=...        the maker's Python module or DLL, as its example scripts use it (library.py)
    jsonrpc://10.0.0.40:9090              instruments with a JSON-RPC interface, e.g. attocube's eNSPIRE cryostat
                                          controller (jsonrpc.py)
    zmq://192.168.1.78:5555               instruments that speak SCPI over ZeroMQ, e.g. IDQ's Time Controllers: the
                                          card's own text commands, not SET/GET (zeromq.py)
    nidaq://Dev1                          National Instruments DAQ cards through NI-DAQmx (daq.py)
    seabreeze://<serial>                  Ocean Insight spectrometers through python-seabreeze (spectra.py)
    shamrock://0                          Andor Shamrock / Kymera spectrographs through Andor's DLL (spectra.py)
    picam://<serial>                      Princeton Instruments cameras (PyLoN...) through PICam's DLL (princeton.py)
    lightfield://<experiment>             Princeton Instruments cameras and spectrographs through LightField's
                                          automation (lightfield.py)
    pylon://<serial>                      Basler cameras through pypylon (cameras.py)
    andor://0?sdk=3                       Andor cameras through Andor's pyAndorSDK3 / pyAndorSDK2 (cameras.py)
    anc300://COM5, anc350://0             attocube positioners: the ANC300's command line, the ANC350 through pylablib
    modbus://192.168.1.50?unit=1          Modbus TCP or RTU (modbus://COM5?unit=1&baud=9600): registers (modbus.py)
    uvc://0, genicam://<serial>           USB video cameras (OpenCV), GenICam cameras (Harvesters) (cameras.py)

The makers' libraries are not in the app: Kelvin installs the one an instrument needs into its drivers environment
(envs.py) itself, and says so when one is missing. From source, pip install them."""
from __future__ import annotations

import logging
import math
import re
import socket
import threading
import time
import urllib.parse
import weakref
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import envs
from .adapters import AdapterError, Courier, Hung, LinkLost, NoAnswer, ended_program, looking, timed_out
from .cards import Card

log = logging.getLogger("kelvin")
SCHEMES = ("zhinst", "qd", "pulsestreamer", "pulseblaster", "timetagger", "http", "https", "m2", "toptica", "qick", "lib",
           "nidaq", "seabreeze", "shamrock", "picam", "lightfield", "pylon", "andor", "anc300", "anc350", "modbus",
           "uvc", "genicam", "jsonrpc", "zmq")
# addresses whose connection sends the card's own text commands (SCPI over ZeroMQ: zeromq.py), not a maker's SET/GET
# paths: a card is tried on one as on any text instrument, asking only what only reads (cardtry)
TEXT_SCHEMES = ("zmq",)
# how long opening takes at most, for the makers' drivers that take longer than a lab waits for any (lab.OPEN_S, 60 s)
# by themselves: LightField starting its program, PICam's helper starting PICam (60 s) then opening the camera (30 s),
# the lib:// helper starting (30 s) and loading the maker's library (60 s), an Andor spectrograph's library starting,
# QICK's name server and board each answering within its own time (rfsoc.CALL_S)
OPEN_S = {"lightfield": 300.0, "picam": 120.0, "lib": 150.0, "shamrock": 120.0, "qick": 150.0}
# the most one call into a maker's driver is waited for (DriverBackend.call_s): ten minutes, far past any of its
# calls that work (a driver whose long calls are measurements, a counter's integration, bounds its own)
DRIVER_CALL_S = 600.0
LOOK_CALL_S = 10.0      # how long a look (the monitor's) waits for one, the call going on past it: a look reads
#                         plain readings (never an acquisition), and every watch and interlock waits behind it
# a call of a driver that bounds its own long calls (call_s None: a camera's exposure, a counter's integration) is
# still made on the connection's own thread, so a person's Stop ends the wait for it and a look gives up on it; it is
# never taken for a driver that won't return by time alone
UNBOUNDED_CALL_S = 864000.0
_COMMAND = re.compile(r"^\s*(SET|GET)\s+(\S+)(?:\s+(\S+))?\s*$", re.I)


def is_driver_address(address: str) -> bool:
    return address.split("://", 1)[0].lower() in SCHEMES and "://" in address


def sends_text(address: str) -> bool:
    """Whether a driver's address carries the card's own text commands (TEXT_SCHEMES), as VISA does."""
    return address.split("://", 1)[0].lower() in TEXT_SCHEMES and "://" in address


def parse_command(command: str) -> Tuple[str, str, Optional[str]]:
    m = _COMMAND.match(command or "")
    if not m:
        raise AdapterError("not a driver command: %r (expected SET <path> <value> or GET <path>)" % command)
    verb, path, value = m.group(1).upper(), m.group(2), m.group(3)
    if verb == "SET" and value is None:
        raise AdapterError("SET %s needs a value" % path)
    return verb, path, value


def _number(text: str) -> Any:
    low = text.strip().lower()
    if low in ("on", "true"):
        return 1
    if low in ("off", "false"):
        return 0
    try:
        v = float(text)
    except ValueError:   # a word (a protocol) or name=value pairs (wiring): the driver reads it
        return text.strip()
    return int(v) if v.is_integer() and "." not in text and "e" not in low else v


def ran_out(e: BaseException) -> bool:
    """A link's error that says only that the answer didn't come in time (a socket's timeout, which Python 3.9 doesn't
    count as a TimeoutError), not that the link broke."""
    if isinstance(e, (TimeoutError, socket.timeout)) or timed_out(e) or "timed out" in str(e).lower():
        return True
    cause = getattr(e, "reason", None) or e.__cause__   # urllib wraps a timeout in a URLError's reason
    return cause is not None and cause is not e and isinstance(cause, BaseException) and ran_out(cause)


MULTIPYVU_PORT = 27183   # the port MultiPyVu's server listens on, as its documentation gives it (MultiPyVu 3)


def client_port(module: Any) -> int:
    """The port MultiPyVu's Client connects to when given none: its own default (27183 in MultiPyVu 3), else
    MULTIPYVU_PORT. Kelvin used 5000, where MultiPyVu 3's server isn't (field report 2026-12-09)."""
    import inspect
    try:
        default = inspect.signature(module.Client).parameters["port"].default
    except (AttributeError, KeyError, TypeError, ValueError):
        return MULTIPYVU_PORT
    return default if isinstance(default, int) and 0 < default < 65536 else MULTIPYVU_PORT


def link_failed(name: str, what: str, e: BaseException) -> AdapterError:
    """A maker's link that failed, as the error a driver raises for it (with e as its cause): NoAnswer when the answer
    only didn't come in time, LinkLost when the link broke (a connection reset, refused or closed, a port that went
    away). Either says the instrument is lost (adapters.lost_kind), so its alarm goes up and its readings stop asking."""
    detail = str(e).splitlines()[0][:200] if str(e).strip() else type(e).__name__
    return (NoAnswer if ran_out(e) else LinkLost)("%s: %s (%s)" % (name, what, detail))


def _fmt(v: Any) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple)):   # a trace: a spectrum, its wavelengths
        return ",".join("%.8g" % float(x) for x in v)
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, int):
        return str(v)
    return "%.12g" % float(v)


# connections whose closing takes long (a maker's program that closes as a person closes it: LightField), which Kelvin
# quitting waits for (close_s): the open ones, and the closings, and openings, under way {key: (name, until when)}
_SLOW: "weakref.WeakSet[Any]" = weakref.WeakSet()
_CLOSING: Dict[Any, Tuple[str, float]] = {}
_CLOSED = threading.Condition()
MOST_QUIT_S = 180.0   # Kelvin's exit waits this long at most for them, together
_QUITTING = threading.Event()   # Kelvin has begun to quit: a slow connection that opens now closes again at once


def begin_quit() -> None:
    """Kelvin quits: from now on a connection that finishes opening closes again, unused (quitting)."""
    _QUITTING.set()


def quitting() -> bool:
    return _QUITTING.is_set()


def slowest_close() -> float:
    """How long, at most, the connections open now, closing now or opening now still take to close (their close_s,
    and the openings' and closings' own time), MOST_QUIT_S at most; 0 for none."""
    with _CLOSED:
        now = time.monotonic()
        waits = [float(getattr(b, "close_s", 0.0) or 0.0) for b in list(_SLOW)]
        waits += [until - now for _, until in _CLOSING.values()]
    return min(MOST_QUIT_S, max([0.0] + waits))


def closing_now() -> List[str]:
    """The connections still closing, or opening, that take long to close (close_s), by instrument name."""
    with _CLOSED:
        return sorted(name for name, _ in _CLOSING.values())


class opening:
    """`with drivers.opening(name, seconds):` around a slow connection's opening (LightField starting): Kelvin's exit
    waits for it as for a closing (wait_for_closes), as an exit in the middle of it ended LightField's host half
    started (a review of 2026-12-11). The opening checks quitting() at its end and closes itself again."""

    def __init__(self, name: str, seconds: float):
        self.key = ("opening", object())
        self.entry = (str(name or "?"), time.monotonic() + max(0.0, float(seconds)))

    def __enter__(self) -> "opening":
        with _CLOSED:
            _CLOSING[self.key] = self.entry
        return self

    def __exit__(self, *exc: Any) -> bool:
        with _CLOSED:
            _CLOSING.pop(self.key, None)
            _CLOSED.notify_all()
        return False


def wait_for_closes(most: float) -> List[str]:
    """Waits while connections that take long to close are still closing: each until its own close_s from its start
    is up, `most` seconds at most. Returns the ones still closing."""
    end = time.monotonic() + max(0.0, most)
    with _CLOSED:
        while True:
            now = time.monotonic()
            due = [until for _, until in _CLOSING.values() if until > now]
            if not due or now >= end:
                return sorted(name for name, _ in _CLOSING.values())
            _CLOSED.wait(min(end, max(due)) - now)


class DriverBackend:
    """write(command) / query(command) / close(), like a VISA backend or a twin."""
    simulated = False
    # how long closing this connection may take, beyond the lab's own wait for its instruments to close: a maker's
    # program that closes as a person closes it (LightField). Kelvin quitting waits for it this long at most
    # (wait_for_closes), as its exit would end it half closed
    close_s = 0.0
    # why this connection has ended by itself (a call into the maker's driver that didn't return in time: bounded), or
    # "": once it has, nothing more is sent through it, and connecting the instrument again makes a fresh one
    # (lab.Lab.reconnect, and switching it off and on in the Lab panel)
    gone = ""

    # the most one call into the maker's driver is waited for (its courier's, as a VISA session's: adapters.Courier),
    # past which this connection ends (gone) and connecting the instrument again makes a fresh one; a person's Stop ends
    # the wait at once. None: the driver bounds its own long calls (a camera's exposure, a counter's integration)
    call_s: Optional[float] = DRIVER_CALL_S

    def __init__(self, name: str, card: Card, address: str):
        self.name = name
        self.card = card
        self.address = address
        self.lock = threading.RLock()   # re-entrant, so a wait for it is one a person's Stop ends (Instrument._turn)
        self._courier: Optional[Courier] = None
        if self.close_s:
            with _CLOSED:
                _SLOW.add(self)

    def _driver_call(self, what: str, fn: Callable[..., Any], *args: Any) -> Any:
        """fn(*args), a call into the maker's driver, on this connection's own thread (adapters.Courier): waited for
        at most call_s (a driver with none: UNBOUNDED_CALL_S), or until a person's Stop (the call goes on, unwaited,
        and the next waits behind it). One that doesn't return in time ends this connection (gone), as bounded does."""
        courier = self._courier
        if courier is not None and courier.on_its_thread():   # a call inside a call (a driver's get asking query):
            return fn(*args)                                  # made there and then, never queued behind itself
        if courier is not None and courier.dead:   # its driver is still in a call that didn't return (one shared by
            self.gone = self.gone or courier.dead  # a controller's axes: another axis's): nothing goes in beside it
            self.check_gone()
        if courier is None or courier.ended:   # none yet, or its connection was closed and is used again
            courier = self._courier = Courier(self._courier_name())
        # a driver that bounds its own calls (call_s None) goes there too: a Stop ends the wait for it, and a look (the
        # monitor's, a run's record of the instruments it doesn't use) gives up on it, where the look once went into a
        # camera's library that never returned and a run on another instrument never started (UNBOUNDED_CALL_S)
        limit = self.call_s if self.call_s is not None else UNBOUNDED_CALL_S
        try:
            if looking():   # the monitor's look waits a minute at most, the call keeping its own limit (Courier.look)
                return courier.look(limit, LOOK_CALL_S, what, fn, *args)
            return courier.call(limit, what, fn, *args)
        except Hung:
            self.gone = courier.dead
            self.check_gone()
            raise

    def _courier_name(self) -> str:
        return self.name

    def _locked(self) -> Any:
        """The connection's lock for an exchange; none on its own courier's thread (a call inside a call, whose caller
        holds it for it there): waiting for it there would wait on itself."""
        courier = getattr(self, "_courier", None)
        if courier is not None and courier.on_its_thread():
            import contextlib
            return contextlib.nullcontext()
        return self.lock

    def _end_calls(self) -> None:
        """Its calls' thread let go of once it is closed: each closed or reconnected connection left one behind."""
        courier = self.__dict__.get("_courier")
        if courier is not None:
            courier.end()

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Every maker's close() also lets go of the connection's calls' thread (_end_calls), whatever else it does."""
        super().__init_subclass__(**kwargs)
        own = cls.__dict__.get("close")
        if own is not None and not getattr(own, "_ends_calls", False):
            def close(self: Any, *args: Any, **kw: Any) -> Any:
                slow = float(getattr(self, "close_s", 0.0) or 0.0)   # one that takes long: Kelvin quitting waits
                mine = False
                if slow:
                    with _CLOSED:
                        if id(self) not in _CLOSING:
                            _CLOSING[id(self)] = (str(getattr(self, "name", "") or "?"), time.monotonic() + slow)
                            mine = True
                try:
                    return own(self, *args, **kw)
                finally:
                    if mine:
                        with _CLOSED:
                            _CLOSING.pop(id(self), None)
                            _SLOW.discard(self)
                            _CLOSED.notify_all()
                    self._end_calls()
            close.__doc__, close.__name__, close._ends_calls = own.__doc__, own.__name__, True   # type: ignore
            cls.close = close   # type: ignore

    @property
    def quiet_close(self) -> bool:
        """Closing it sends the instrument nothing: once it has ended (gone), switching it off lets it go (on a
        thread of its own: lab._let_go) and switching it on makes a fresh one. Until then a maker's driver is set
        aside unclosed when switched off, as its closing could send something (a pulse generator stops its outputs)."""
        return bool(self.gone)

    def check_gone(self) -> None:
        """Refuses at once once this connection has ended (gone): its driver may still be stuck in the call that
        didn't return, and a call behind it would only wait as long. LinkLost: the instrument counts as lost (its
        alarm, and connecting it again makes a fresh connection: lab._ended)."""
        if self.gone:
            raise LinkLost("%s: not connected any more: %s; connect it again (Lab panel: its connection off, then "
                           "on). If that hangs too, close its maker's software, turn the instrument off and on, "
                           "and restart Kelvin" % (self.name, self.gone))

    def bounded(self, limit: float, what: str, fn: Callable[..., Any], *args: Any) -> Any:
        """fn(*args), a call into the maker's driver in Kelvin's own process, waited for at most `limit` seconds on a
        thread of its own: one that never returns (a capture a camera's SDK never finishes) can't hold the instrument,
        and the lab with it, for good. Past the limit this connection ends (gone) and AdapterError says so: the call
        is left to return, or not, where it is (Python can't end it), and nothing more goes through this connection."""
        self.check_gone()
        out: Dict[str, Any] = {}
        done = threading.Event()

        def run() -> None:
            try:
                out["value"] = fn(*args)
            except BaseException as e:   # the caller's to raise, if it still waits
                out["error"] = e
            finally:
                done.set()
        threading.Thread(target=run, name="kelvin-%s-call" % self.name, daemon=True).start()
        if not done.wait(limit):
            self.gone = "%s didn't return within %d s" % (what, round(limit))
            log.warning("%s: %s; its connection is not used any more", self.name, self.gone)
            self.check_gone()
        if "error" in out:
            raise out["error"]
        return out["value"]

    def write(self, command: str) -> None:
        verb, path, value = parse_command(command)
        if verb != "SET":
            raise AdapterError("%s: %r reads, it does not set" % (self.name, command))
        self.check_gone()
        with self._locked():
            self.check_gone()   # again: it may have ended while this waited behind the call that didn't return
            # cards write paths in capitals; vendors use lower case
            self._driver_call("setting %s" % path.lower(), self.set, path.lower(), _number(value))

    def query(self, command: str) -> str:
        self.check_gone()
        if command.strip().upper() in ("*IDN?", self.card.idn_query.strip().upper()):
            with self._locked():
                self.check_gone()
                return self._driver_call("its identity", self.identity)
        verb, path, _ = parse_command(command)
        if verb != "GET":
            raise AdapterError("%s: %r sets, it does not read" % (self.name, command))
        with self._locked():
            self.check_gone()
            return _fmt(self._driver_call("reading %s" % path.lower(), self.get, path.lower()))

    def set(self, path: str, value: Any) -> None:
        raise NotImplementedError

    def get(self, path: str) -> Any:
        raise NotImplementedError

    def identity(self) -> str:
        raise NotImplementedError

    def close(self) -> None:
        self._end_calls()


# ------------------------------------------------------------------ Zurich Instruments (LabOne)

class Zhinst(DriverBackend):
    """Paths are LabOne nodes below the device, e.g. /oscs/0/freq. A demodulator sample field is read as
    /demods/0/sample.x (x, y, r, theta in degrees, frequency)."""
    SAMPLE = re.compile(r"^(/demods/\d+/sample)\.(x|y|r|theta|frequency)$")

    def __init__(self, name: str, card: Card, address: str, module: Any = None):
        super().__init__(name, card, address)
        url = urllib.parse.urlparse(address)
        self.device = (url.netloc or url.path).lower()
        if not re.match(r"^dev\d+$", self.device):
            raise AdapterError("%s: a Zurich Instruments address is zhinst://dev1234 (the device id), not %r"
                               % (name, address))
        q = dict(urllib.parse.parse_qsl(url.query))
        if module is None:
            try:
                import zhinst.core as module   # type: ignore
            except ImportError as e:
                raise AdapterError("%s needs the LabOne Python API: %s" % (name, envs.missing("zhinst-core"))) from e
        try:
            self.daq = module.ziDAQServer(q.get("host", "localhost"), int(q.get("port", 8004)), 6)
            if q.get("interface", "1GbE"):
                self.daq.connectDevice(self.device, q.get("interface", "1GbE"))
        except Exception as e:
            raise AdapterError("%s: could not reach %s through the LabOne data server: %s" % (name, self.device, e)) from e

    def _node(self, path: str) -> str:
        if not path.startswith("/") or ".." in path:
            raise AdapterError("%s: %r is not a node path" % (self.name, path))
        return "/%s%s" % (self.device, path.lower())

    def set(self, path: str, value: Any) -> None:
        self.daq.set(self._node(path), value)

    def get(self, path: str) -> Any:
        m = self.SAMPLE.match(path)
        if m:
            node = self._node(m.group(1))
            sample = self.daq.getSample(node)
            first = lambda key: float(list(sample[key])[0])   # noqa: E731 - arrays of one value
            x, y = first("x"), first("y")
            return {"x": x, "y": y, "r": math.hypot(x, y), "theta": math.degrees(math.atan2(y, x)),
                    "frequency": first("frequency")}[m.group(2)]
        node = self._node(path)
        try:
            return self.daq.getDouble(node)
        except Exception:
            return self.daq.getInt(node)

    def identity(self) -> str:
        try:
            kind = self.daq.getString("/%s/features/devtype" % self.device)
        except Exception:
            kind = "?"
        return "Zurich Instruments,%s,%s" % (kind, self.device)


def discover_zhinst(module: Any = None) -> List[Tuple[str, str]]:
    """(address, identity) of every Zurich Instruments device LabOne can see. Only asks; sets nothing."""
    if module is None:
        try:
            import zhinst.core as module   # type: ignore
        except ImportError:
            return []
    found = []
    try:
        disc = module.ziDiscovery()
        for dev in disc.findAll():
            props = disc.get(dev)
            found.append(("zhinst://%s" % str(dev).lower(),
                          "Zurich Instruments,%s,%s" % (props.get("devicetype", "?"), str(dev).lower())))
    except Exception:
        return []
    return found


# ------------------------------------------------------------------ Quantum Design (MultiPyVu)

class MultiVu(DriverBackend):
    """Paths: temperature, temperature/setpoint, temperature/rate (K/min); field, field/setpoint, field/rate (T/s;
    MultiVu works in oersted, 1 T = 10 000 Oe); chamber. Setting a setpoint starts the approach at the rate
    set last (MultiVu itself ramps).

    A link to MultiPyVu's server that broke (MultiVu or its server restarted, the network dropped) is dropped, said as
    a lost instrument (LinkLost, NoAnswer), and made again at the next exchange: it was never remade, and only a
    restart of Kelvin helped."""
    OE_PER_T = 1e4
    quiet_close = True   # closing tells MultiPyVu's server this client leaves: the system stays as it is

    def __init__(self, name: str, card: Card, address: str, module: Any = None):
        super().__init__(name, card, address)
        url = urllib.parse.urlparse(address)
        self.host = url.hostname or "localhost"
        if module is None:
            try:
                import MultiPyVu as module   # type: ignore
            except ImportError as e:
                raise AdapterError("%s needs Quantum Design's MultiPyVu (and its server running next to MultiVu): %s"
                                   % (name, envs.missing("MultiPyVu"))) from e
        self.port = url.port or client_port(module)   # the address's, else MultiPyVu's own (27183 in MultiPyVu 3)
        self.module = module
        self.client: Any = None
        self._connect()
        self.t_rate = 1.0          # K/min
        self.b_rate = 0.001        # T/s
        self.t_set: Optional[float] = None
        self.b_set: Optional[float] = None

    def _connect(self) -> None:
        try:
            client = self.module.Client(host=self.host, port=self.port)
            client.open()
        except Exception as e:
            raise link_failed(self.name, "could not reach the MultiPyVu server at %s:%d: on the MultiVu computer, with "
                                         "MultiVu open, start it (python -m MultiPyVu, then its button to start the "
                                         "server), then connect again" % (self.host, self.port),
                              e) from e
        self.client = client

    def _drop(self) -> None:
        client, self.client = self.client, None
        if client is not None:
            try:
                client.close_client()
            except Exception:
                pass

    @staticmethod
    def _broken(e: BaseException) -> bool:
        """MultiPyVu's error says the link failed (its server closed, refused or timed out), not a refusal of
        MultiVu's."""
        return isinstance(e, OSError) or bool(re.search(r"connect|clos(e|ed|ing)\b|socket|timed? ?out|broken pipe|reset",
                                                         "%s %s" % (type(e).__name__, e), re.I))

    def _through(self, fn: Callable[[Any], Any]) -> Any:
        """fn(client): on the link, made again first if a failure dropped it."""
        if self.client is None:
            self._connect()
        try:
            return fn(self.client)
        except AdapterError:
            raise
        except Exception as e:
            if not self._broken(e):
                raise
            self._drop()   # the next exchange connects again
            raise link_failed(self.name, "the link to the MultiPyVu server at %s:%d failed" % (self.host, self.port),
                              e) from e

    def set(self, path: str, value: Any) -> None:
        self._through(lambda c: self._set(c, path, value))

    def get(self, path: str) -> Any:
        return self._through(lambda c: self._get(c, path))

    def _set(self, c: Any, path: str, value: Any) -> None:
        if path == "temperature/rate":
            self.t_rate = float(value)
        elif path == "field/rate":
            self.b_rate = float(value)
        elif path == "temperature/setpoint":
            c.set_temperature(float(value), self.t_rate, c.temperature.approach_mode.fast_settle)
            self.t_set = float(value)
        elif path == "field/setpoint":
            c.set_field(float(value) * self.OE_PER_T, self.b_rate * self.OE_PER_T, c.field.approach_mode.linear)
            self.b_set = float(value)
        else:
            raise AdapterError("%s: MultiVu has no setting %r" % (self.name, path))

    def _get(self, c: Any, path: str) -> Any:
        if path == "temperature":
            return float(c.get_temperature()[0])
        if path == "field":
            return float(c.get_field()[0]) / self.OE_PER_T
        if path == "temperature/setpoint":
            return self.t_set if self.t_set is not None else float(c.get_temperature()[0])
        if path == "field/setpoint":
            return self.b_set if self.b_set is not None else float(c.get_field()[0]) / self.OE_PER_T
        if path == "temperature/rate":
            return self.t_rate
        if path == "field/rate":
            return self.b_rate
        if path == "chamber":
            return str(c.get_chamber())
        raise AdapterError("%s: MultiVu has no reading %r" % (self.name, path))

    def identity(self) -> str:
        return "Quantum Design,MultiVu,%s:%d" % (self.host, self.port)

    def close(self) -> None:
        self._drop()


# ------------------------------------------------------------------ pulse generators and photon counters (spin experiments)

class PulseGeneratorDriver(DriverBackend):
    """A pulse generator that plays one of pulses.PROTOCOLS, or a written sequence (pulses.LIBRARY, by its name in
    `sequence`), in a loop. Paths: protocol, sequence, tau, t_pi, t_laser, t_gate, t_wait, running (play / stop),
    period and mw_duty (read). The card's on_connect says the wiring:
        SET wiring laser=0,mw=1,gate=2,mw_y=3   which output drives the AOM, the MW switch, the counter gate (and
                                                any other channel a written sequence names; none: not wired)
        SET delays laser=4.5e-7                 how late each channel's device responds (moved earlier)
        SET limits max_mw_duty=0.2              stricter than the default 50 % (resolution comes from the model)
    A sequence that fails pulses.check, or that names a channel no output is wired to, is refused before it reaches
    the hardware. Subclasses only play and stop."""
    RESOLUTION = 1e-9
    MAX_SEGMENTS: Optional[int] = None   # how many segments (instructions) a period may have, where the model says
    TIMES = ("tau", "t_pi", "t_laser", "t_gate", "t_wait")

    def __init__(self, name: str, card: Card, address: str):
        super().__init__(name, card, address)
        from . import pulses
        self.state: Dict[str, Any] = dict(pulses.DEFAULTS, protocol="pulsed_odmr", sequence=pulses.NONE, running=0)
        self.wiring: Dict[str, int] = {"laser": 0, "mw": 1, "gate": 2}
        self.delays: Dict[str, float] = {}
        self.limits: Dict[str, float] = {"resolution": self.RESOLUTION}
        if self.MAX_SEGMENTS:
            self.limits["max_segments"] = self.MAX_SEGMENTS

    @staticmethod
    def _pairs(text: str) -> Dict[str, str]:
        out = {}
        for part in str(text).split(","):
            k, sep, v = part.partition("=")
            if not sep or not k.strip():
                raise AdapterError("expected name=value pairs, got %r" % text)
            out[k.strip().lower()] = v.strip()
        return out

    def sequence(self) -> Any:
        from . import pulses
        return pulses.make(str(self.state["protocol"]), self.state.get("sequence"),
                           {k: float(self.state[k]) for k in self.TIMES}, self.delays)

    def set(self, path: str, value: Any) -> None:
        from . import pulses
        if path in ("wiring", "delays", "limits"):
            pairs = self._pairs(value)
            if path == "wiring":
                bad = sorted(k for k in pairs if not pulses.CHANNEL.match(k) or k in pulses.RESERVED)
                if bad:
                    raise AdapterError("%s: %s is not a channel name (lower-case letters, digits and _)"
                                       % (self.name, ", ".join(bad)))
                for k, v in pairs.items():
                    if v.lower() in (pulses.NONE, "-", ""):   # not wired (a card's spare channel)
                        self.wiring.pop(k, None)
                    else:
                        self.wiring[k] = int(v)
            elif path == "delays":
                self.delays.update({k: float(v) for k, v in pairs.items()})
            else:
                self.limits.update({k: float(v) for k, v in pairs.items()})
            return
        if path == "protocol":
            value = str(value).lower()
            if value not in pulses.PROTOCOLS:
                raise AdapterError("%s: no protocol %r (have: %s)" % (self.name, value, ", ".join(pulses.PROTOCOLS)))
        elif path == "sequence":
            value = str(value).strip().lower() or pulses.NONE
            if value != pulses.NONE and value not in pulses.LIBRARY:
                raise AdapterError("%s: no sequence %r (saved: %s; none plays the protocol)"
                                   % (self.name, value, ", ".join(sorted(pulses.LIBRARY)) or "none yet"))
        elif path in self.TIMES:
            value = float(value)
        elif path != "running":
            raise AdapterError("%s: no setting %r" % (self.name, path))
        old = dict(self.state)
        self.state[path] = value
        playing = bool(int(self.state["running"]))
        if not playing:
            # a stop asked for is sent every time (one that failed once, a network blip, left the generator
            # streaming while the next stop found nothing to do); one that fails leaves running as it was, so the
            # Lab panel and what is still on say it may still play
            if old.get("running") or path == "running":
                try:
                    self.stop()
                except Exception:
                    self.state = dict(old, running=old.get("running") or 1)
                    raise
            return
        try:
            seq = self.sequence()
            problems = pulses.check(seq, self.limits)
        except (KeyError, ValueError) as e:   # a written sequence these times can't build (a negative wait)
            seq, problems = None, [str(e.args[0] if e.args else e)]
        unwired = sorted(ch for ch, spans in (seq.channels.items() if seq is not None else []) if spans
                         and ch not in self.wiring)
        if unwired:   # it would play without them: fail closed
            problems.append("the sequence uses %s, which no output is wired to (wiring: %s)" % (
                ", ".join(unwired), ", ".join("%s=%d" % kv for kv in sorted(self.wiring.items()))))
        if problems:
            self.state = old
            raise AdapterError("%s: refused: %s" % (self.name, problems[0]))
        try:
            self.play(seq)
        except Exception:   # what plays now is not known: running stays on (a stop is sent), the rest as it was
            self.state = dict(old, running=1)
            raise

    def get(self, path: str) -> Any:
        if path == "period":
            return self.sequence().period
        if path == "mw_duty":
            return self.sequence().mw_duty()
        if path in self.state:
            return self.state[path]
        raise AdapterError("%s: no reading %r" % (self.name, path))

    def channels(self, seq: Any) -> Dict[int, List[Tuple[int, int]]]:
        """Output number -> (duration ns, level) pattern for each wired channel."""
        return {self.wiring[ch]: seq.pattern(ch) for ch in seq.channels if ch in self.wiring}

    def play(self, seq: Any) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        try:
            self.stop()
        except Exception:
            pass


class CounterDriver(DriverBackend):
    """A photon counter that reads the gate's alternating signal and reference windows. Paths: integration (s);
    signal, reference, contrast (one acquisition serves one reading of each); rate (counts/s, light on, no gating).
    Subclasses acquire(seconds) -> (signal, reference) and count_rate(seconds)."""
    # an integration takes as long as asked: it is waited for that long and a margin (waitUntilFinished)
    call_s = None

    def __init__(self, name: str, card: Card, address: str):
        super().__init__(name, card, address)
        self.integration = 0.5
        self._last: Optional[Dict[str, float]] = None
        self._read: set = set()

    def set(self, path: str, value: Any) -> None:
        if path != "integration":
            raise AdapterError("%s: no setting %r" % (self.name, path))
        if not 1e-3 <= float(value) <= 3600:
            raise AdapterError("%s: integration must be 1 ms to 1 h" % self.name)
        self.integration = float(value)

    def get(self, path: str) -> Any:
        if path == "integration":
            return self.integration
        if path == "rate":
            return self.count_rate(self.integration)
        if path not in ("signal", "reference", "contrast"):
            raise AdapterError("%s: no reading %r" % (self.name, path))
        if self._last is None or path in self._read:
            sig, ref = self.acquire(self.integration)
            self._last, self._read = {"signal": sig, "reference": ref, "contrast": sig / ref if ref else 0.0}, set()
        self._read.add(path)
        return self._last[path]

    def acquire(self, seconds: float) -> Tuple[float, float]:
        raise NotImplementedError

    def count_rate(self, seconds: float) -> float:
        raise NotImplementedError


PLAYING: Dict[str, Any] = {}   # the sequence each pulse generator plays: the counter needs its windows' order


class PulseStreamer(PulseGeneratorDriver):
    """Swabian Instruments Pulse Streamer 8/2 through its `pulsestreamer` client. Address pulsestreamer://<ip or
    hostname>. Outputs 0-7; 1 ns steps, 2 ns shortest pulse. The client checks inputs with Python asserts (gone under
    python -O), so this driver checks everything itself first."""
    RESOLUTION = 2e-9
    OUTPUTS = range(8)

    def __init__(self, name: str, card: Card, address: str, module: Any = None):
        super().__init__(name, card, address)
        host = address.split("://", 1)[1].split("?")[0].strip("/")
        if not host:
            raise AdapterError("%s: a Pulse Streamer address is pulsestreamer://<ip or hostname>" % name)
        if module is None:
            try:
                import pulsestreamer as module   # type: ignore
            except ImportError as e:
                raise AdapterError("%s: %s" % (name, envs.missing("pulsestreamer"))) from e
        self.mod = module
        try:
            self.ps = module.PulseStreamer(host)
        except (AssertionError, OSError, Exception) as e:   # a failed connection is an AssertionError in the client
            raise AdapterError("%s: no Pulse Streamer at %s (%s)" % (name, host, e)) from e

    def play(self, seq: Any) -> None:
        chans = self.channels(seq)
        bad = [ch for ch in chans if ch not in self.OUTPUTS]
        if bad:
            raise AdapterError("%s: outputs are 0-7, not %s" % (self.name, bad))
        s = self.ps.createSequence()
        for ch, pattern in chans.items():
            if any(n < 0 or level not in (0, 1) for n, level in pattern):
                raise AdapterError("%s: bad pattern on output %d" % (self.name, ch))
            s.setDigital(ch, [(int(n), int(level)) for n, level in pattern])
        self.ps.stream(s, self.mod.PulseStreamer.REPEAT_INFINITELY, self.mod.OutputState.ZERO())
        PLAYING[self.name] = seq

    def stop(self) -> None:
        PLAYING.pop(self.name, None)
        self.ps.constant(self.mod.OutputState.ZERO())   # the vendor's way to stop: every output low

    def identity(self) -> str:
        try:
            return "Swabian Instruments,Pulse Streamer 8/2,%s,%s" % (self.ps.getSerial(), self.ps.getFirmwareVersion())
        except Exception:
            return "Swabian Instruments,Pulse Streamer 8/2,?,?"


class PulseBlaster(PulseGeneratorDriver):
    """SpinCore PulseBlaster through `spinapi` (a ctypes wrapper of SpinCore's SpinAPI; SpinAPI itself must be
    installed). Address pulseblaster://<board, 0-based>?clock=<core clock MHz>[&pro=1]. pro=1 is for the
    PulseBlasterESR-PRO, whose bits 21-23 must be 111 for ordinary pulses (on other models they are outputs). The
    shortest instruction is 5 clock cycles. Stopping loads an all-off program, since pb_stop may leave outputs high.
    A period has at most 4096 instructions (the ESR-PRO's memory; SET limits max_segments=... for a larger board)."""
    ON = 0xE00000
    MIN_CYCLES = 5
    MAX_SEGMENTS = 4096

    def __init__(self, name: str, card: Card, address: str, module: Any = None):
        super().__init__(name, card, address)
        url = urllib.parse.urlparse(address)
        q = dict(urllib.parse.parse_qsl(url.query))
        try:
            self.board = int((url.netloc or url.path or "0").strip("/") or 0)
            self.clock = float(q.get("clock", ""))
        except ValueError:
            raise AdapterError("%s: a PulseBlaster address is pulseblaster://0?clock=500 (board, core clock in MHz)"
                               % name)
        self.pro = q.get("pro") in ("1", "true", "yes")
        self.limits["resolution"] = self.MIN_CYCLES / (self.clock * 1e6)
        if module is None:
            try:
                import spinapi as module   # type: ignore
            except ImportError as e:
                raise AdapterError("%s: %s; it also needs SpinCore's SpinAPI (SpinCore's installer)"
                                   % (name, envs.missing("spinapi"))) from e
        self.sp = module
        try:
            if self.sp.pb_count_boards() <= self.board:
                raise AdapterError("%s: no PulseBlaster board %d" % (name, self.board))
            self.sp.pb_select_board(self.board)
            self.sp.pb_init()
            self.sp.pb_core_clock(self.clock)
        except AdapterError:
            raise
        except Exception as e:
            raise AdapterError("%s: could not open PulseBlaster board %d: %s" % (name, self.board, e)) from e

    def _program(self, steps: List[Tuple[int, float]], loop: bool) -> None:
        sp = self.sp
        sp.pb_start_programming(sp.PULSE_PROGRAM)
        start = None
        for i, (flags, ns) in enumerate(steps):
            last = i == len(steps) - 1
            op, data = (sp.BRANCH, start if start is not None else 0) if (last and loop) else (sp.CONTINUE, 0)
            addr = sp.pb_inst_pbonly(flags | (self.ON if self.pro else 0), op, data, ns)
            if start is None:
                start = addr
        if not loop:
            sp.pb_inst_pbonly(self.ON if self.pro else 0, sp.STOP, 0, 1000.0)   # STOP keeps the (all-off) flags
        sp.pb_stop_programming()
        sp.pb_reset()
        sp.pb_start()

    def play(self, seq: Any) -> None:
        shortest = self.MIN_CYCLES * 1e3 / self.clock   # ns
        steps = []
        for duration, on in seq.segments():
            ns = duration * 1e9
            if ns < shortest - 1e-6:
                raise AdapterError("%s: two edges are %.1f ns apart, closer than the PulseBlaster's %.0f ns shortest "
                                   "instruction" % (self.name, ns, shortest))
            steps.append((sum(1 << self.wiring[ch] for ch in on if ch in self.wiring), ns))
        self._program(steps, loop=True)
        PLAYING[self.name] = seq

    def stop(self) -> None:
        PLAYING.pop(self.name, None)
        self._program([(0, 1000.0)], loop=False)

    def identity(self) -> str:
        try:
            version = self.sp.pb_get_version()
            version = version.decode() if isinstance(version, bytes) else str(version)
        except Exception:
            version = "?"
        return "SpinCore,PulseBlaster,board %d,%s" % (self.board, version)

    def close(self) -> None:
        super().close()
        try:
            self.sp.pb_close()
        except Exception:
            pass


class TimeTagger(CounterDriver):
    """Swabian Instruments Time Tagger (20, Ultra, X) through `Swabian-TimeTagger`. Address
    timetagger://<serial, or empty for the first>?click=1&gate=2[&level=0.5]: the detector input and the gate input
    (1-based; the gate's falling edge closes each window). Per period the gate opens a signal window, then a
    reference window. Which window comes first in the record is found from the generator's own timing.

    g2 (Hanbury Brown–Twiss): &click2=<the second detector's input>. g2 correlates click and click2 for the
    integration time (Swabian's Correlation, normalised to uncorrelated light), g2_delay is its delays (s), and
    g2_zero, g2_zero_err and g2_tau are the fit of that correlation (correlation.py): g2(0) with its error, and the
    antibunching time. Settings g2_binwidth (s) and g2_bins."""
    BINS = 2_000_000

    def __init__(self, name: str, card: Card, address: str, module: Any = None):
        super().__init__(name, card, address)
        url = urllib.parse.urlparse(address)
        q = dict(urllib.parse.parse_qsl(url.query))
        self.serial = (url.netloc or url.path).strip("/")
        try:
            self.click, self.gate = int(q.get("click", 1)), int(q.get("gate", 2))
            self.click2 = int(q["click2"]) if q.get("click2") else None
        except ValueError:
            raise AdapterError("%s: click, click2 and gate are input numbers (1-based)" % name)
        self.binwidth, self.bins = 1e-10, 1000   # 100 ps bins, ±50 ns: an emitter's antibunching is ns wide
        self._g2: Optional[Dict[str, Any]] = None
        if module is None:
            try:
                from Swabian import TimeTagger as module   # type: ignore
            except ImportError:
                try:
                    import TimeTagger as module   # type: ignore  (the Windows installer's module)
                except ImportError as e:
                    raise AdapterError("%s: %s" % (name, envs.missing("Swabian-TimeTagger"))) from e
        self.tt = module
        try:
            self.tagger = module.createTimeTagger(self.serial)
            if q.get("level"):
                for ch in (self.click, self.gate):
                    self.tagger.setTriggerLevel(ch, float(q["level"]))
        except Exception as e:
            raise AdapterError("%s: could not open the Time Tagger %s: %s" % (name, self.serial or "", e)) from e

    def _gated(self) -> Any:
        if hasattr(self.tt, "GatedCounter"):
            return self.tt.GatedCounter(self.tagger, [self.click], self.gate, -self.gate, self.BINS)
        return self.tt.CountBetweenMarkers(self.tagger, self.click, self.gate, -self.gate, self.BINS)

    def acquire(self, seconds: float) -> Tuple[float, float]:
        m = self._gated()
        self.tagger.sync()
        m.startFor(int(seconds * 1e12), True)                 # picoseconds
        if not m.waitUntilFinished(int(seconds * 1000) + 10_000):   # milliseconds
            raise AdapterError("%s: the acquisition did not finish" % self.name)
        data = m.getData()   # GatedCounter: one row per click channel; CountBetweenMarkers: one row
        rows = data.tolist() if hasattr(data, "tolist") else list(data)
        counts = list(rows[0]) if rows and isinstance(rows[0], (list, tuple)) else rows
        widths = list(m.getBinWidths())
        index = list(m.getIndex()) if hasattr(m, "getIndex") else []
        filled = [i for i, w in enumerate(widths) if w > 0]
        if len(filled) < 2:
            raise AdapterError("%s: no gate windows arrived on input %d: is the pulse generator playing, and its gate "
                               "output wired there?" % (self.name, self.gate))
        start = self._first_signal(index, filled)
        sel = filled[start:]
        sel = sel[: len(sel) // 2 * 2]
        return float(sum(counts[i] for i in sel[0::2])), float(sum(counts[i] for i in sel[1::2]))

    @staticmethod
    def _first_signal(index: List[int], filled: List[int]) -> int:
        """0 if the record starts with a signal window, 1 if with a reference window: within one laser pulse the
        signal window opens (t_laser - t_gate) before the reference window, which the generator's timing gives."""
        seq = next(iter(PLAYING.values()), None)
        if seq is None or len(index) < 3:
            return 0
        (_, s0, _), (_, r0, _) = seq.windows
        expected = (r0 - s0) * 1e12                           # ps
        gap01 = index[filled[1]] - index[filled[0]]
        gap12 = index[filled[2]] - index[filled[1]]
        return 0 if abs(gap01 - expected) <= abs(gap12 - expected) else 1

    def count_rate(self, seconds: float) -> float:
        m = self.tt.Countrate(self.tagger, [self.click])
        m.startFor(int(seconds * 1e12), True)
        m.waitUntilFinished(int(seconds * 1000) + 10_000)
        return float(list(m.getData())[0])

    # ------------------------------------------------------------------ g2: correlations between two detectors

    G2 = ("g2", "g2_delay", "g2_zero", "g2_zero_err", "g2_tau")

    def set(self, path: str, value: Any) -> None:
        if path == "g2_binwidth":
            if not 1e-12 <= float(value) <= 1e-6:
                raise AdapterError("%s: g2_binwidth is 1 ps to 1 us" % self.name)
            self.binwidth, self._g2 = float(value), None
        elif path == "g2_bins":
            if not 10 <= int(value) <= 100_000:
                raise AdapterError("%s: g2_bins is 10 to 100000" % self.name)
            self.bins, self._g2 = int(value), None
        else:
            super().set(path, value)

    def get(self, path: str) -> Any:
        if path == "g2_binwidth":
            return self.binwidth
        if path == "g2_bins":
            return self.bins
        if path not in self.G2:
            return super().get(path)
        last = self._g2
        if path == "g2_delay":   # the delays depend on the bins alone: the latest correlation's, or the ones it will have
            return last["delay"] if last is not None else self._delays(None)
        # one correlation serves one reading of each (as the gated counts do): the trace and the fit of it read in one
        # plan step are of the same correlation, and the next step's (after a move) of a new one, however soon
        if path == "g2" or last is None or path in last["read"]:
            last = self._correlate(self.integration)
        last["read"].add(path)
        if path == "g2":
            return last["g2"]
        fit = last.get("fit")
        if fit is None:
            from .correlation import fit_g2
            try:
                fit = last["fit"] = fit_g2(last["delay"], last["g2"], last["counts"])
            except ValueError as e:
                raise AdapterError("%s: g2 not fitted: %s" % (self.name, e)) from e
        return {"g2_zero": fit["g2_zero"], "g2_zero_err": fit["g2_zero_err"], "g2_tau": fit["tau"]}[path]

    def _correlate(self, seconds: float) -> Dict[str, Any]:
        """One correlation of click and click2 for `seconds`: its normalised g2, delays (s) and raw coincidences."""
        if self.click2 is None:
            raise AdapterError("%s: g2 needs the second detector's input: add it to the address "
                               "(timetagger://%s?click=%d&click2=2)" % (self.name, self.serial, self.click))
        bw = max(1, int(round(self.binwidth * 1e12)))   # picoseconds
        m = self.tt.Correlation(self.tagger, self.click, self.click2, bw, self.bins)
        self.tagger.sync()
        m.startFor(int(seconds * 1e12), True)
        if not m.waitUntilFinished(int(seconds * 1000) + 10_000):
            raise AdapterError("%s: the correlation did not finish" % self.name)
        data = m.getData()
        counts = [float(c) for c in (data.tolist() if hasattr(data, "tolist") else data)]
        if hasattr(m, "getDataNormalized"):   # normalised to uncorrelated light: N1·N2·binwidth/T
            g2 = [float(v) for v in m.getDataNormalized()]
        else:
            edge = counts[: self.bins // 10] + counts[-(self.bins // 10):]
            mean = sum(edge) / len(edge) if edge else 0.0
            g2 = [c / mean if mean else 0.0 for c in counts]
        delay = self._delays(m)
        if not any(counts):
            raise AdapterError("%s: no coincidences between inputs %d and %d in %s s: are both detectors seeing light?"
                               % (self.name, self.click, self.click2, "%g" % seconds))
        self._g2 = {"g2": g2, "delay": delay, "counts": counts, "read": set()}
        return self._g2

    def _delays(self, m: Any) -> List[float]:
        """Each bin's delay (s): the measurement's own index, else centred on zero as Swabian's Correlation bins are."""
        if m is not None and hasattr(m, "getIndex"):
            return [float(t) * 1e-12 for t in m.getIndex()]
        bw = max(1, int(round(self.binwidth * 1e12)))
        return [(i - self.bins // 2) * bw * 1e-12 for i in range(self.bins)]

    def identity(self) -> str:
        try:
            return "Swabian Instruments,Time Tagger %s,%s" % (self.tagger.getModel(), self.tagger.getSerial())
        except Exception:
            return "Swabian Instruments,Time Tagger,%s" % self.serial

    def close(self) -> None:
        try:
            self.tt.freeTimeTagger(self.tagger)
        except Exception:
            pass


def discover_swabian(modules: Optional[Dict[str, Any]] = None) -> List[Tuple[str, str]]:
    """(address, identity) of the Pulse Streamers and Time Taggers this computer can see, through their libraries."""
    modules = modules if modules is not None else MODULES
    found: List[Tuple[str, str]] = []
    ps = modules.get("pulsestreamer")
    if ps is None:
        try:
            import pulsestreamer as ps   # type: ignore
        except ImportError:
            ps = None
    if ps is not None:
        try:
            for dev in ps.findPulseStreamers():
                found.append(("pulsestreamer://%s" % dev.ip, "Swabian Instruments,Pulse Streamer 8/2,%s" % dev.serial))
        except Exception:
            pass
    tt = modules.get("timetagger")
    if tt is None:
        try:
            from Swabian import TimeTagger as tt   # type: ignore
        except ImportError:
            try:   # the module Swabian's Windows installer puts on the path, as the driver opens it (l05)
                import TimeTagger as tt   # type: ignore
            except ImportError:
                tt = None
    if tt is not None:
        try:
            for serial in tt.scanTimeTagger():
                found.append(("timetagger://%s" % serial, "Swabian Instruments,Time Tagger,%s" % serial))
        except Exception:
            pass
    return found


from .webapi import HttpInstrument   # noqa: E402  (instruments with a web API: http:// and https:// addresses)

DRIVERS = {"zhinst": Zhinst, "qd": MultiVu, "pulsestreamer": PulseStreamer, "pulseblaster": PulseBlaster,
           "timetagger": TimeTagger, "http": HttpInstrument, "https": HttpInstrument}
MODULES: Dict[str, Any] = {}   # tests put fake vendor libraries here
LATER = {"m2": ("m2", "M2Laser"), "toptica": ("decop", "DeCoP"), "qick": ("rfsoc", "Qick"),
         "lib": ("library", "LibraryInstrument"), "nidaq": ("daq", "NIDAQ"),
         "seabreeze": ("spectra", "OceanSpectrometer"), "shamrock": ("spectra", "AndorSpectrograph"),
         "picam": ("princeton", "PicamCamera"), "lightfield": ("lightfield", "LightFieldCamera"),
         "pylon": ("cameras", "BaslerCamera"), "andor": ("cameras", "AndorCamera"),
         "anc300": ("positioners", "ANC300"), "anc350": ("positioners", "ANC350"),
         "modbus": ("modbus", "ModbusInstrument"), "uvc": ("cameras", "UsbCamera"),
         "genicam": ("cameras", "GenicamCamera"),
         "jsonrpc": ("jsonrpc", "JsonRpcInstrument"), "zmq": ("zeromq", "ZmqInstrument")}   # they import this module


def library_notes() -> List[str]:
    """What the last scan saw through the makers' programs that say so, in words for its report: PICam (cameras
    free, or open in another program) and LightField. Nothing on a computer without Teledyne Princeton software. And
    the makers' libraries whose listing didn't return in time (_listed)."""
    from .lightfield import note as lightfield_note
    from .princeton import LAST
    lightfield = lightfield_note()
    picam = LAST.get("picam") or ""
    if picam.endswith("not installed here") and not lightfield:
        picam = ""
    return [n for n in (picam, lightfield) if n] + list(_UNLISTED) + package_notes()


# ------------------------------------------------------------------ the scan's look through the makers' libraries

LIST_S = 30.0   # one maker's library listing what it sees, for a scan: one that hasn't within this is left out of it
LIST_OWN_S = {"picam": 75.0}   # PICam's listing waits for PICam to start (princeton.START_S) by itself
_LISTING: Dict[str, threading.Thread] = {}   # each library's listing in progress: one that never returned isn't redone
_UNLISTED: List[str] = []   # the last scan's listings that didn't return in time, in words (library_notes)


def _listed(key: str, words: str, fn: Callable[..., List[Tuple[str, str]]], *args: Any) -> List[Tuple[str, str]]:
    """fn(*args), a maker's library listing the instruments it sees, waited for at most its time on a thread of its
    own: one that never returns (a camera SDK stuck on a camera left in a bad state) can't hold the scan, and the lab
    with it, for good. It is left out of the scan, as its report says; one still running from an earlier scan isn't
    started again (it would only wait behind it)."""
    running = _LISTING.get(key)
    if running is not None and running.is_alive():
        _UNLISTED.append("%s: its listing from an earlier scan still hasn't returned, so it was left out; if its "
                         "instruments are missing, close its maker's software and restart Kelvin" % words)
        return []
    out: Dict[str, Any] = {}
    done = threading.Event()

    def run() -> None:
        try:
            out["found"] = list(fn(*args) or [])
        except SystemExit as e:   # one that tries to end the program as it loads (MultiPyVu): said, the scan goes on
            out["found"] = []
            _UNLISTED.append(str(ended_program(words, e)))
        except Exception:   # a library that can't list is a library with nothing to list, as for the scan's others
            out["found"] = []
        finally:
            done.set()
    thread = threading.Thread(target=run, name="kelvin-list-" + key, daemon=True)
    _LISTING[key] = thread
    thread.start()
    limit = LIST_OWN_S.get(key, LIST_S)
    if not done.wait(limit):
        log.warning("%s didn't finish listing its instruments within %g s; left out of the scan", words, limit)
        _UNLISTED.append("%s didn't finish listing its instruments within %d s, so they were left out of this scan: "
                         "is its maker's software stuck? Close it, turn the instrument off and on, and scan again"
                         % (words, round(limit)))
        return []
    return out.get("found") or []


def discover_makers() -> List[Tuple[str, str]]:
    """(address, identity) of every instrument behind its maker's software, for a scan: Zurich Instruments (LabOne),
    Swabian Pulse Streamers and Time Taggers, and the vendor libraries (discover_libraries), each listing bounded."""
    del _UNLISTED[:]
    return (_listed("zhinst", "LabOne (Zurich Instruments)", discover_zhinst, MODULES.get("zhinst"))
            + _listed("swabian", "Swabian's software (Pulse Streamers, Time Taggers)", discover_swabian)
            + _libraries())


# a maker's program or driver (words in its name and maker), the package Kelvin reaches its instruments through, and
# what they are: with the program here and the package not, the scan says how Kelvin installs it
PACKAGE_HINTS = ((("ni-daqmx",), "nidaqmx", "NI DAQ cards", "NI-DAQmx"),
                 (("labone",), "zhinst-core", "Zurich Instruments' instruments", "LabOne"),
                 (("oceanview",), "seabreeze", "Ocean spectrometers", "OceanView"),
                 (("basler", "pylon"), "pypylon", "Basler cameras", "Basler's pylon"),
                 (("time tagger",), "Swabian-TimeTagger", "Swabian Time Taggers", "Swabian's Time Tagger software"),
                 (("multivu",), "MultiPyVu", "Quantum Design systems", "MultiVu"),
                 (("spinapi",), "spinapi", "SpinCore PulseBlasters", "SpinAPI"),
                 (("spinnaker",), "harvesters", "GenICam cameras (Teledyne FLIR)", "Spinnaker"),
                 (("vimba",), "harvesters", "GenICam cameras (Allied Vision)", "Vimba"),
                 (("ids", "peak"), "harvesters", "GenICam cameras (IDS)", "IDS peak"),
                 (("kinesis",), "pythonnet", "Thorlabs motion controllers, through Kinesis' .NET library",
                  "Thorlabs Kinesis"))


def package_notes(programs: Optional[List[Dict[str, str]]] = None) -> List[str]:
    """Makers' programs installed here whose instruments Kelvin reaches through a package it doesn't have yet."""
    from . import probe
    try:
        found = probe.programs() if programs is None else programs
    except Exception:
        return []
    text = [("%s %s" % (p.get("name", ""), p.get("publisher", ""))).lower() for p in found]
    out = []
    for words, package, what, program in PACKAGE_HINTS:
        if any(all(w in t for w in words) for t in text) and envs.have(package) is None:
            out.append("%s is installed on this computer; for %s, %s" % (program, what, envs.missing(package)))
    return out


def discover_libraries() -> List[Tuple[str, str]]:
    """(address, identity) of the instruments behind the vendor libraries installed here: NI DAQ cards, Princeton
    Instruments cameras, Andor spectrographs and sCMOS cameras, Ocean spectrometers, Basler cameras, attocube ANC350s.
    Each library only lists what it sees; nothing is opened or set. Each listing is bounded (_listed)."""
    del _UNLISTED[:]
    return _libraries()


def _libraries() -> List[Tuple[str, str]]:
    from .cameras import discover_andor, discover_pylon
    from .daq import discover_nidaq
    from .positioners import discover_attocube
    from .princeton import discover_picam
    from .spectra import discover_seabreeze, discover_shamrock
    return (_listed("nidaq", "NI-DAQmx", discover_nidaq, MODULES.get("nidaq"))
            + _listed("picam", "PICam (Princeton Instruments cameras)", discover_picam, MODULES.get("picam"))
            + _listed("shamrock", "Andor's spectrograph library", discover_shamrock, MODULES.get("shamrock"))
            + _listed("andor", "Andor's camera SDK", discover_andor, MODULES)
            + _listed("seabreeze", "seabreeze (Ocean spectrometers)", discover_seabreeze, MODULES.get("seabreeze"))
            + _listed("pylon", "Basler's pylon", discover_pylon, MODULES.get("pylon"))
            + _listed("anc350", "attocube's ANC350 library", discover_attocube, MODULES.get("anc350")))


def open_driver(name: str, card: Card, address: str) -> DriverBackend:
    scheme = address.split("://", 1)[0].lower()
    if scheme in LATER and scheme not in DRIVERS:
        import importlib
        module, cls = LATER[scheme]
        DRIVERS[scheme] = getattr(importlib.import_module("." + module, __package__), cls)
    backend = DRIVERS[scheme](name, card, address, MODULES.get(scheme))
    try:
        for command in card.on_connect:   # configuration only (wiring, delays, limits); parse_card refuses drives here
            backend.write(command)
    except BaseException:   # not connected after all: let go of it, or it would hold the instrument (a camera opens once)
        try:
            backend.close()
        except Exception:
            pass
        raise
    return backend
