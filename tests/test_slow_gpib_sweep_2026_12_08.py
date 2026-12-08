"""Report from a lab's PC (2026-12-08, Kelvin 0.3.55; NI-VISA 23.5, NI GPIB-USB-HS+ as GPIB0): scan_instruments gave up
with "hung in the VISA driver" on a healthy GPIB bus. NI-VISA there takes about 5 s to open an address nobody is at,
whatever the timeout, before the write says VI_ERROR_NLISTENERS at once. The board's sweep (25 empty addresses) took
about 2 minutes with one step said for all of it, and the scan's watchdog (SCAN_STALL_S: 2 minutes without a step)
took it for a hung adapter. From those words the agent concluded that a gate source held the bus and proposed
device-clearing it, while all five instruments answered *IDN? in milliseconds."""
import threading
import time
import types

import pytest

from labharness import builtin_registry
from labharness import discovery
from labharness.adapters import AdapterError
from labharness.discovery import gpib_listeners, scan_survey

SR830 = "Stanford_Research_Systems,SR830,s/n86422,ver1.07"
K2400 = "KEITHLEY INSTRUMENTS,MODEL 2400,04453531,1.6.7c"
THE_LAB = {"GPIB0::9::INSTR": SR830, "GPIB0::10::INSTR": SR830, "GPIB0::15::INSTR": K2400,
           "GPIB0::24::INSTR": K2400, "GPIB0::30::INSTR": K2400}


class NoListener(Exception):
    error_code = -1073807265   # VI_ERROR_NLISTENERS


class Answering:
    def __init__(self, idn):
        self.idn, self.timeout = idn, None

    def query(self, cmd):
        if self.idn is None:
            raise NoListener("VI_ERROR_NLISTENERS: no listeners")
        return self.idn

    def clear(self):
        pass

    def close(self):
        pass


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class SlowBoard:
    """NI-VISA on the lab's PC: GPIB0 lists what MAX found (`listed`); opening an address nobody is at takes
    `empty_s`, on the fake clock (`clock`) or slept, and one address may never come back (`stuck`)."""

    def __init__(self, devices, listed, empty_s=5.0, clock=None, stuck=None):
        self.devices, self.listed, self.empty_s, self.clock, self.stuck = devices, listed, empty_s, clock, stuck
        self.opened = []
        self.release = threading.Event()

    def list_resources(self, query="?*::INSTR"):
        return ("GPIB0::INTFC",) if "INTFC" in query else tuple(self.listed)

    def open_resource(self, name):
        self.opened.append(name)
        if name == self.stuck:
            self.release.wait(10)
        elif name not in self.devices:
            if self.clock is not None:
                self.clock.t += self.empty_s
            else:
                time.sleep(self.empty_s)
        return Answering(self.devices.get(name))


SlowBoard.__module__ = "pyvisa.stand_in"   # read as a real VISA by the scan


def scan(board, registry=None, **options):
    return scan_survey(registry or builtin_registry(), board, network=False, prologix_ports=[], gpib_sweep=True,
                       usb_list=lambda: [], ports=lambda: [], **options)


def swept(board):
    """The addresses the sweep opened: those VISA doesn't list."""
    return [n for n in board.opened if n not in board.listed]


@pytest.fixture
def only_the_board(monkeypatch):
    """No lookups of this computer's own serial ports, USB devices and makers' libraries: under a watchdog of a
    fraction of a second, only the GPIB board's calls take time."""
    import labharness.drivers as drivers
    monkeypatch.setattr(discovery, "_usb_ids", lambda: {})
    monkeypatch.setattr(discovery, "_bluetooth_ports", lambda: set())
    monkeypatch.setattr(drivers, "discover_makers", lambda: [])
    monkeypatch.setattr(drivers, "library_notes", lambda: [])
    return {"usb": False}


def aside(work, stall_s):
    """runtime._aside, the scan's watchdog, on its own."""
    from labharness.agent.runtime import LabRuntime
    me = types.SimpleNamespace(gate=types.SimpleNamespace(stop_generation=0))
    return LabRuntime._aside(me, "the scan", work, stall_s=stall_s)


def test_a_board_visa_lists_stops_after_two_slow_empty_addresses_and_says_what_it_left(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(discovery, "time", types.SimpleNamespace(monotonic=clock))
    board = SlowBoard(THE_LAB, listed=list(THE_LAB), clock=clock)
    found, looked = scan(board)
    assert swept(board) == ["GPIB0::1::INSTR", "GPIB0::2::INSTR"]   # 10 s, not 2 minutes
    by = {f.address: f.card_id for f in found if f.address.startswith("GPIB")}
    assert by == {"GPIB0::9::INSTR": "srs/sr830", "GPIB0::10::INSTR": "srs/sr830", "GPIB0::15::INSTR": "keithley/2400",
                  "GPIB0::24::INSTR": "keithley/2400", "GPIB0::30::INSTR": "keithley/2400"}
    [said] = looked.gpib_partly
    assert said.startswith("GPIB0: Kelvin asked only the instruments VISA lists there")
    assert "took 5 s to open" in said and "the other 23 would take about 2 minutes" in said
    assert "ask Kelvin to ask every GPIB address" in said and said in looked.lines()
    assert not looked.problems   # nothing to fix: the bus is fine


def test_a_board_visa_lists_nothing_on_is_asked_at_every_address_however_slow(monkeypatch):
    """The case the sweep was written for: NI-VISA lists only what MAX's scan found, and MAX never scanned."""
    clock = Clock()
    monkeypatch.setattr(discovery, "time", types.SimpleNamespace(monotonic=clock))
    board = SlowBoard(THE_LAB, listed=[], clock=clock)
    said = []
    found, looked = scan(board, in_lab={"GPIB0::15::INSTR": "gate"}, progress=said.append)
    assert len(swept(board)) == 29 and "GPIB0::15::INSTR" not in board.opened   # the lab's own is never asked
    steps = [s for s in said if "who is there" in s]
    assert steps[0] == "asking GPIB0::1 who is there, 1 of 29" and steps[-1] == "asking GPIB0::30 who is there, 29 of 29"
    assert len(steps) == 29   # one step per address: the watchdog waits on one address, not the whole sweep
    assert sorted(f.address for f in found if f.card_id) == ["GPIB0::10::INSTR", "GPIB0::24::INSTR",
                                                             "GPIB0::30::INSTR", "GPIB0::9::INSTR"]
    assert not looked.gpib_partly


def test_where_empty_addresses_open_at_once_every_address_is_asked_and_finds_one_visa_doesnt_list(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(discovery, "time", types.SimpleNamespace(monotonic=clock))
    board = SlowBoard(dict(THE_LAB, **{"GPIB0::22::INSTR": K2400}), listed=list(THE_LAB), empty_s=0.004, clock=clock)
    found, looked = scan(board)
    assert len(swept(board)) == 25 and not looked.gpib_partly
    assert {f.address: f.card_id for f in found}["GPIB0::22::INSTR"] == "keithley/2400"   # plugged in after MAX's scan


def test_every_gpib_address_asks_them_all_even_where_they_are_slow(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(discovery, "time", types.SimpleNamespace(monotonic=clock))
    board = SlowBoard(dict(THE_LAB, **{"GPIB0::22::INSTR": K2400}), listed=list(THE_LAB), clock=clock)
    found, looked = scan(board, gpib_every=True)
    assert len(swept(board)) == 25 and not looked.gpib_partly
    assert "GPIB0::22::INSTR" in {f.address for f in found}


def test_one_slow_empty_address_alone_never_ends_the_sweep(monkeypatch):
    """A first open that is slow once (a driver warming up) isn't a board whose empty addresses are all slow."""
    clock = Clock()
    monkeypatch.setattr(discovery, "time", types.SimpleNamespace(monotonic=clock))
    board = SlowBoard(THE_LAB, listed=list(THE_LAB), empty_s=0.004, clock=clock)
    first = board.open_resource

    def slow_once(name):
        if not board.opened:
            clock.t += 5.0
        return first(name)
    board.open_resource = slow_once
    hung, slow = [], []
    out = gpib_listeners(board, "GPIB0", skip=THE_LAB, hung=hung, listed=True, slow=slow)
    assert out == [] and len(board.opened) == 25 and not slow and not hung


def test_the_scans_watchdog_waits_on_one_address_not_the_whole_sweep(only_the_board):
    """2.4 s of empty addresses, 0.08 s each, under a 0.6 s watchdog: it gave up before, as the lab's scan did."""
    board = SlowBoard({"GPIB0::9::INSTR": SR830}, listed=[], empty_s=0.08)
    registry = builtin_registry()   # before the watchdog starts: loading the cards takes a second or more
    found, looked = aside(lambda step: scan(board, registry, progress=step, **only_the_board), stall_s=0.6)
    assert len(swept(board)) == 30 and [f.card_id for f in found] == ["srs/sr830"]


def test_a_call_that_never_comes_back_is_said_as_one_stuck_call_not_as_a_bus_to_clear(only_the_board):
    board = SlowBoard({"GPIB0::9::INSTR": SR830}, listed=[], empty_s=0.0, stuck="GPIB0::3::INSTR")
    registry = builtin_registry()
    try:
        with pytest.raises(AdapterError) as e:
            aside(lambda step: scan(board, registry, progress=step, **only_the_board), stall_s=1.0)
    finally:
        board.release.set()
    said = str(e.value)
    assert said.startswith("the scan gave up: one call hadn't come back for ")
    assert "(it was asking GPIB0::3 who is there, 3 of 30)" in said
    assert "says nothing of the instruments, which may be fine" in said
    assert "clear the bus only if the lab's instruments on it stopped answering too" in said
    assert "hung in the VISA driver" not in said


def test_the_agent_hears_what_the_scan_left_and_how_to_ask_every_address(tmp_path, monkeypatch):
    from labharness.agent.runtime import LabRuntime
    from labharness.gate import ScriptedApprover
    from labharness.homelab import empty_lab, lab_registry
    from labharness.survey import Survey
    rt = LabRuntime(empty_lab(lab_registry(tmp_path)), ScriptedApprover([]), tmp_path / "data")
    rt.home, rt.scan_network = tmp_path, False
    asked = []

    def scanned(registry, **options):
        asked.append(options)
        options["progress"]("asking GPIB0::1 who is there, 1 of 25")
        looked = Survey(gpib_partly=[discovery.partly_swept_text("GPIB0", 5.1, 23)])
        return [discovery.Found("GPIB0::9::INSTR", SR830, "srs/sr830", "SR830", "lock-in", "identity reply")], looked
    monkeypatch.setattr(discovery, "scan_survey", scanned)
    out = rt.scan()
    assert asked[-1]["gpib_every"] is False
    assert "GPIB0: Kelvin asked only the instruments VISA lists there" in out
    assert "scan_instruments with every_gpib_address=true asks every GPIB address" in out
    rt.scan(every_gpib_address=True)
    assert asked[-1]["gpib_every"] is True
