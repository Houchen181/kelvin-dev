"""diagnose: why an instrument or an address doesn't work, layer by layer and only read, with the lab's own cases of
2026-12-08/09 (the troubleshooting plan the person approved): a GPIB bus a Keithley hung, COM11 held by a LightField
add-in host that was ended and can't go, MultiPyVu's server on 27183 while the address said 5000, an experiment saved
as Experiment7 asked for as "experiment 7", PICam held by that same add-in host."""
import socket
import time

import pytest

from labharness import diagnose, lightfield, makererrors, portholders, princeton, probe

from test_kelvins_own_scripts import kelvin
from test_script_runs import folder, lab  # noqa: F401 (fixtures)

STUCK = {"pid": 15660, "name": "AddInProcess.exe", "kelvin": False, "likely": False, "state": "ending",
         "started": 134089123200000000, "starter": "gone"}


def test_a_hung_gpib_bus_and_its_instruments_layers(tmp_path):
    from labharness.adapters import BUSES, set_resource_manager
    from labharness.instrument import InstrumentLost
    from test_field_test_2026_11_06 import runtime
    from test_field_test_2026_11_06_bus import GPIB_LAB, HangingBus
    from test_hardware import Device, Resource

    class Polled(Resource):
        def read_stb(self):
            return 0x14   # MAV and EAV: a reply waits, its error queue isn't empty

    class Bus(HangingBus):
        def open_resource(self, name):
            got = super().open_resource(name)
            return Polled(got.dev) if isinstance(got, Resource) else got
    bus = Bus({"GPIB0::15::INSTR": Device("keithley/2400"), "GPIB0::10::INSTR": Device("srs/sr830"),
               "GPIB0::9::INSTR": Device("srs/sr830")})
    set_resource_manager(bus)
    try:
        rt = runtime(tmp_path, GPIB_LAB)
        rt.lab.read("lockin_upper", "X")
        said = rt.diagnose("lockin_upper")
        assert said.startswith("lockin_upper (GPIB0::10::INSTR):\nKelvin's record:\n  connected\n  last answered at ")
        assert "GPIB0: Kelvin hasn't found it hung" in said
        assert "status byte 20 by a serial poll: a reply waits to be read, its error queue isn't empty" in said
        bus.hang()
        for name, param in [("smu", "V"), ("lockin_upper", "X"), ("lockin_bottom", "X")] * 3:
            with pytest.raises(InstrumentLost):
                rt.lab.read(name, param)
        rt.monitor.tick()   # the monitor's look finds the bus hung
        said = rt.diagnose("smu")
        assert "hasn't answered 3 times in a row, first " in said and "GPIB0: hung: Kelvin stopped sending" in said
        assert "not polled: GPIB0 is hung (clear_bus)" in said
        assert rt.diagnose("").startswith("diagnose what? an instrument of the lab (lockin_bottom, lockin_upper, smu)")
    finally:
        set_resource_manager(None)
        BUSES.hung.clear()


def test_com11_held_by_a_process_that_was_ended_and_cant_go(lab, folder, tmp_path, monkeypatch):
    rt = kelvin(lab, folder, tmp_path)
    monkeypatch.setattr(probe, "serial_device", lambda port: {
        "port": port, "description": "Princeton Instruments Spectrometer", "vid": 0x0647, "pid": 0x0100,
        "maker": "Princeton Instruments", "product": "", "interface": "", "serial": ""})
    monkeypatch.setattr(portholders, "holders", lambda port, timeout=4.0: [STUCK])
    said = rt.diagnose("COM11")
    assert "not an instrument of this lab: looked into as an address" in said
    assert "COM11 is there: Princeton Instruments Spectrometer" in said
    assert "COM11 is open in AddInProcess.exe (process 15660, ended but can't finish ending" in said
    monkeypatch.setattr(probe, "serial_device", lambda port: None)
    assert "COM11 isn't among this computer's serial ports now" in rt.diagnose("COM11")


def test_a_hosts_port_opens_or_is_refused():
    listening = socket.socket()
    listening.bind(("127.0.0.1", 0))
    listening.listen(1)
    port = listening.getsockname()[1]
    try:
        assert diagnose.reach("127.0.0.1", port) == "127.0.0.1:%d opens (something listens there)" % port
    finally:
        listening.close()
    # (Windows says a closed port's refusal after about 2 s of retries)
    assert "refused: the host is there, but nothing listens" in diagnose.reach("127.0.0.1", port, seconds=6)
    assert diagnose.host_port("TCPIP0::10.0.0.5::5025::SOCKET") == ("10.0.0.5", 5025)
    assert diagnose.host_port("TCPIP0::10.0.0.5::inst0::INSTR") == ("10.0.0.5", 111)
    assert diagnose.host_port("TCPIP0::10.0.0.5::hislip0::INSTR") == ("10.0.0.5", 4880)
    assert diagnose.host_port("GPIB0::15::INSTR") is None


def test_multipyvus_own_port_is_read_where_it_is_installed(lab, folder, tmp_path, monkeypatch):
    rt = kelvin(lab, folder, tmp_path)
    rt.home = tmp_path
    site = tmp_path / "env" / "drivers" / "Lib" / "site-packages" / "MultiPyVu"
    site.mkdir(parents=True)
    (site / "project_vars.py").write_text("HOST = 'localhost'\nPORT = 27183\n", encoding="utf-8")
    monkeypatch.setattr("labharness.envs.site_packages", lambda name, home=None: site.parent)
    assert diagnose.multipyvu_port(rt) == 27183
    assert diagnose.host_port("qd://localhost", rt) == ("localhost", 27183)
    said = rt.diagnose("qd://localhost:5000")
    assert ("the address names port 5000; MultiPyVu's server listens on 27183 unless set otherwise: qd://<computer> "
            "uses its own") in said
    assert "localhost:5000" in said   # its port, tried as the address gives it


def test_lightfields_saved_experiment_and_its_last_crash(lab, folder, tmp_path, monkeypatch):
    rt = kelvin(lab, folder, tmp_path)
    (tmp_path / "Experiment7.lfe").write_text("<experiment/>", encoding="utf-8")
    monkeypatch.setattr(lightfield, "experiments_folder", lambda: str(tmp_path))
    monkeypatch.setattr(makererrors, "recent", lambda programs, since, run=None, limit=30: [
        {"id": 1026, "source": ".NET Runtime", "when": "2026-12-09T18:13:49.12Z", "text":
         "Application: AddInProcess.exe\nException Info: System.IO.FileNotFoundException: Could not find file "
         "'C:\\Users\\user\\Documents\\LightField\\Experiments\\experiment 7.lfe'.", "data": []}])
    said = rt.diagnose("lightfield://experiment 7")
    assert "LightField's experiment 'experiment 7' is saved as 'Experiment7': Kelvin loads that one" in said
    assert ("Windows' log, the last hour: .NET Runtime at 2026-12-09 18:13:49: System.IO.FileNotFoundException: "
            "Could not find file") in said
    said = rt.diagnose("lightfield://Experiment 9")
    assert "LightField has no experiment saved as 'Experiment 9'; did you mean Experiment7? (saved: Experiment7)" in said


def test_picams_holder_that_was_ended_is_named_with_its_fix(lab, folder, tmp_path, monkeypatch):
    rt = kelvin(lab, folder, tmp_path)
    monkeypatch.setattr(princeton, "picam_holders", lambda: [
        {"pid": 15660, "name": "AddInProcess.exe", "path": "", "state": "ending", "addin": True, "host": "gone",
         "locks": [{}] * 14, "ours": False}])
    monkeypatch.setattr(makererrors, "recent", lambda programs, since, run=None, limit=30: [])
    said = rt.diagnose("picam://X045418024")
    assert ("AddInProcess.exe (process 15660) was ended but can't finish ending, and holds 14 of PICam's locks: "
            "free_picam_locks 15660") in said
    assert "Windows' log has no crash of LightField or its add-in host in the last hour" in said


def test_the_agent_has_diagnose_and_is_told_to_dig_first(lab, folder, tmp_path):
    pytest.importorskip("mcp")
    from labharness.agent.server import INSTRUCTIONS
    from labharness.web.agent import POLLED
    from test_lab_memory import call
    rt = kelvin(lab, folder, tmp_path)
    [said] = call(rt, ("diagnose", {"instrument": "nowhere-kelvin-test"}))
    assert said.startswith("nowhere-kelvin-test:\nKelvin's record:\n  not an instrument of this lab")
    flat = " ".join(INSTRUCTIONS.split())
    assert "find the cause before you ask the person or try again: diagnose it" in flat
    assert "diagnose" in POLLED   # read-only: never held back as a repeat
