"""Report from a lab's PC (2026-12-09, Kelvin 0.3.56, Windows 10): trying the qd/multivu card on the lab's OptiCool
stopped Kelvin's portal ("Lost the connection to the portal"). MultiPyVu imports win32com.client as it loads; pywin32's
pythoncom couldn't load inside the app, and MultiPyVu turned that into exit("Must import the pywin32 module. Use: pip
install pywin32."). The SystemExit went past every catch of Exception (open_within handed it back as any error), up
the tool call into the server's event loop, which ended: Kelvin's window stayed, its portal was gone.

A maker's package that tries to end the program it runs in, as it loads or works, now fails only what Kelvin was doing
with it, said in its own words: wherever Kelvin opens a driver (open_within), calls into one (its courier), lists a
maker's instruments for a scan, scans aside, and, past all of those, wherever a tool call runs. (Why pythoncom
couldn't load is the app's: packaging/kelvin.spec now brings pywin32's COM side.)"""
import sys
import threading

import pytest

from labharness import builtin_registry, drivers
from labharness.adapters import AdapterError, Courier, ended_program
from labharness.lab import open_within

SAID = "Must import the pywin32 module. Use: pip install pywin32."
LOADER = ('"""A stand-in for MultiPyVu: win32com.client as it loads, exit() when that fails, as its exceptions.py does."""\n'
          "raise SystemExit(%r)\n" % SAID)


@pytest.fixture
def exiting(tmp_path, monkeypatch):
    """MultiPyVu, as it was on the lab's PC: importing it ends the program (from a site-packages folder, as the drivers
    environment's)."""
    site = tmp_path / "env" / "Lib" / "site-packages"
    (site / "MultiPyVu").mkdir(parents=True)
    (site / "MultiPyVu" / "__init__.py").write_text(LOADER, encoding="utf-8")
    monkeypatch.syspath_prepend(str(site))
    monkeypatch.delitem(sys.modules, "MultiPyVu", raising=False)
    monkeypatch.setattr(drivers, "MODULES", {})
    return site


def multivu():
    return builtin_registry().get("qd/multivu")


def test_a_maker_package_that_exits_as_it_loads_fails_only_the_open(exiting):
    with pytest.raises(AdapterError) as failed:
        open_within(lambda n, k, a: drivers.open_driver(n, k, a), "opticool", multivu(), "qd://localhost:5000", 30.0)
    assert str(failed.value) == ("opticool: MultiPyVu stopped: %s (it tried to end the program it runs in; Kelvin "
                                 "stopped only this)" % SAID)
    assert not isinstance(failed.value, SystemExit)


def test_a_call_into_a_driver_that_exits_fails_only_that_call():
    courier = Courier("opticool")
    try:
        with pytest.raises(AdapterError) as failed:
            courier.call(5.0, "reading the temperature", lambda: sys.exit(3))
        assert str(failed.value) == ("opticool: a maker's package stopped: its exit code 3 (it tried to end the "
                                     "program it runs in; Kelvin stopped only this)")
        assert courier.call(5.0, "reading it again", lambda: 4.2) == 4.2   # the courier goes on
    finally:
        courier.ended = True


def test_a_makers_listing_that_exits_is_said_and_the_scan_goes_on(monkeypatch):
    monkeypatch.setattr(drivers, "_LISTING", {})
    del drivers._UNLISTED[:]

    def listing():
        raise SystemExit(SAID)
    assert drivers._listed("qd", "MultiVu (Quantum Design)", listing) == []
    assert drivers._UNLISTED == ["MultiVu (Quantum Design): a maker's package stopped: %s (it tried to end the "
                                 "program it runs in; Kelvin stopped only this)" % SAID]
    del drivers._UNLISTED[:]


def test_a_scan_aside_that_exits_fails_only_the_scan():
    import types
    from labharness.agent.runtime import LabRuntime
    me = types.SimpleNamespace(gate=types.SimpleNamespace(stop_generation=0))

    def work(step):
        step("asking MultiPyVu")
        raise SystemExit(SAID)
    with pytest.raises(AdapterError) as failed:
        LabRuntime._aside(me, "the scan", work, stall_s=10.0)
    assert str(failed.value).startswith("the scan: a maker's package stopped: " + SAID)


def test_try_card_on_the_opticool_says_why_and_kelvin_goes_on(exiting, tmp_path):
    """The report's own step, a Try of the qd/multivu card, in Kelvin's runtime: the try fails in words."""
    from labharness.agent.runtime import LabRuntime
    from labharness.gate import ScriptedApprover
    from labharness.homelab import empty_lab, lab_registry
    rt = LabRuntime(empty_lab(lab_registry(tmp_path)), ScriptedApprover([True]), tmp_path / "data")
    rt.home = tmp_path
    said = rt.try_card("qd/multivu", "qd://localhost:5000")
    assert said == ("could not try it: try: MultiPyVu stopped: %s (it tried to end the program it runs in; Kelvin "
                    "stopped only this)" % SAID), said
    assert rt.lab_status() is not None   # the runtime answers as before


def test_over_mcp_a_tool_whose_maker_package_exits_fails_alone(tmp_path, monkeypatch):
    """Past every other catch, the server's own: a SystemExit out of a tool's work is that call's error, and the
    server answers the next call (it stopped Kelvin's portal before)."""
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    from labharness.gate import ScriptedApprover
    from labharness.homelab import empty_lab, lab_registry
    from test_lab_memory import call
    rt = LabRuntime(empty_lab(lab_registry(tmp_path)), ScriptedApprover([]), tmp_path / "data")
    rt.home = tmp_path
    monkeypatch.setattr("labharness.lightfield.root", lambda: None)   # nor this computer's own LightField, told once
    status = rt.lab_status
    calls = []

    def exits(detail=False):   # the tool passes detail (0.3.62: lab_status short by default)
        calls.append(threading.current_thread().name)
        if len(calls) == 1:
            raise SystemExit(SAID)
        return status(detail=detail)
    monkeypatch.setattr(rt, "lab_status", exits)
    first, second = call(rt, ("lab_status", {}), ("lab_status", {}))
    assert "Error executing tool lab_status: lab_status: a maker's package stopped: " + SAID in first, first
    assert second == status() and len(calls) == 2


def test_the_package_named_is_the_innermost_in_site_packages(tmp_path):
    site = tmp_path / "Lib" / "site-packages"
    (site / "Outer").mkdir(parents=True)
    (site / "Outer" / "__init__.py").write_text("import Inner\n", encoding="utf-8")
    (site / "Inner.py").write_text("raise SystemExit('bye')\n", encoding="utf-8")
    sys.path.insert(0, str(site))
    try:
        with pytest.raises(SystemExit) as e:
            import Outer  # noqa: F401
    finally:
        sys.path.remove(str(site))
        for m in ("Outer", "Inner"):
            sys.modules.pop(m, None)
    assert str(ended_program("x", e.value)).startswith("x: Inner stopped: bye")
    assert str(ended_program("x", SystemExit())).startswith("x: a maker's package stopped: no reason given")


def test_multivu_is_reached_on_multipyvus_own_port_and_says_how_to_start_its_server(monkeypatch):
    """Kelvin knocked on port 5000; MultiPyVu 3's server listens on 27183 (its documentation). An address without a
    port takes MultiPyVu's own default, from its Client where it says one; a server that isn't there says how to start
    it next to MultiVu."""
    import types
    tried = []

    class Client:
        def __init__(self, host="localhost", port=27183):
            tried.append((host, port))

        def open(self):
            raise ConnectionRefusedError("[WinError 10061] No connection could be made")
    module = types.SimpleNamespace(Client=Client)
    assert drivers.client_port(module) == 27183
    assert drivers.client_port(types.SimpleNamespace(Client=lambda host, port: None)) == drivers.MULTIPYVU_PORT
    assert drivers.client_port(types.SimpleNamespace(Client=lambda host="x", port=5000: None)) == 5000   # its own
    with pytest.raises(AdapterError) as failed:
        drivers.MultiVu("opticool", multivu(), "qd://localhost", module)
    assert tried == [("localhost", 27183)]
    assert ("opticool: could not reach the MultiPyVu server at localhost:27183: on the MultiVu computer, with MultiVu "
            "open, start it (python -m MultiPyVu, then its button to start the server), then connect again") \
        in str(failed.value)
    with pytest.raises(AdapterError):
        drivers.MultiVu("opticool", multivu(), "qd://10.0.0.7:5000", module)   # a port given is the one used
    assert tried[-1] == ("10.0.0.7", 5000)
    from labharness import probe
    assert (27183, "open", "Quantum Design's MultiPyVu server, next to MultiVu (qd://{host})") in probe.PORTS
