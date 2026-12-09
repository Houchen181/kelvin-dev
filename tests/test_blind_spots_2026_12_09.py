"""What Kelvin couldn't see on a lab's PC (2026-12-08/09, from its Claude session's transcripts), so its agent couldn't
find the cause of a failure:
- COM11, the Princeton Instruments (Acton) spectrograph controller, wasn't among the serial ports: its USB-serial device
  is in Princeton's own device class, and pyserial lists only the Ports class. Windows' own list (SERIALCOMM) has it.
- the program holding it (and PICam's locks) was named, AddInProcess.exe, but not as one that was ended and can't go,
  nor that the LightField that started it had gone;
- its USB ID, 0647:0100, named nothing ("nothing Kelvin has names the product");
- installed_software found nothing for "NI-DAQmx", "DAQ" or "NI-": NI Package Manager installs it without an entry in
  Windows' list of programs;
- find_maker_files never looked in Kelvin's own environments (MultiPyVu) nor the person's Documents (LightField's
  saved experiments), and the docs still gave MultiPyVu's port as 5000;
- clear_bus left the Keithley that hung the bus out without sending it anything; what brought it back was a selected
  device clear to its address alone, then :ABORt (its card's Stop continuous mode)."""
import os
import sys
import types
from pathlib import Path

import pytest

from labharness import builtin_registry, discovery, portholders, probe

ROOT = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------------ COM11, from Windows' own list of serial ports

def test_a_port_in_a_makers_own_device_class_is_listed_and_named(monkeypatch):
    listed = [types.SimpleNamespace(device="COM3", description="Communications Port (COM3)", vid=None, pid=None,
                                    serial_number=None, manufacturer="(Standard port types)", product=None,
                                    interface=None)]
    monkeypatch.setitem(sys.modules, "serial.tools.list_ports", types.SimpleNamespace(comports=lambda: listed))
    monkeypatch.setitem(sys.modules, "serial.tools", types.SimpleNamespace(list_ports=sys.modules[
        "serial.tools.list_ports"]))
    monkeypatch.setattr(probe, "WIN", True)
    monkeypatch.setattr(probe, "_serialcomm", lambda: {"COM3": r"\Device\Serial0", "COM11": r"\Device\VCP1"})
    asked = []

    def enum(ports, seconds=3.0):
        asked.append(set(ports))
        return {"COM11": {"description": "Princeton Instruments Spectrometer", "maker": "Princeton Instruments",
                          "vid": 0x0647, "pid": 0x0100, "pnp": r"FTDIBUS\VID_0647+PID_0100+A12B3C4DA\0000"}}
    monkeypatch.setattr(probe, "_enum_ports", enum)
    ports = probe.serial_ports()
    assert [p["port"] for p in ports] == ["COM3", "COM11"]                  # in the order people count them
    com11 = ports[1]
    assert (com11["vid"], com11["pid"], com11["description"]) == (0x0647, 0x0100, "Princeton Instruments Spectrometer")
    assert com11["device"] == r"\Device\VCP1" and asked == [{"COM11"}]      # only the ones pyserial missed are looked up
    assert probe._port_order("COM2") < probe._port_order("COM11")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' registry")
def test_windows_own_lists_are_read_quickly_and_quietly():
    assert isinstance(probe._serialcomm(), dict)              # {} on a computer without serial ports: no key at all
    assert probe._enum_ports({"COM99"}, seconds=3.0) == {}
    assert isinstance(probe.serial_ports(), list)


# ------------------------------------------------------------------ who holds it: one that was ended and can't go

def test_a_holder_that_was_ended_and_cant_go_is_said_so():
    stuck = {"pid": 15660, "name": "AddInProcess.exe", "kelvin": False, "state": "ending",
             "started": 134090335200000000, "starter": "gone"}
    said = portholders.one(stuck)
    assert said.startswith("AddInProcess.exe (process 15660, ended but can't finish ending: a call it made into a "
                           "driver never returns, so it keeps what it holds; started ")
    assert said.endswith(", by a program that has gone)") and portholders.started_at(134090335200000000) in said
    assert portholders.one({"pid": 4242, "name": "CoboltMonitor.exe"}) == "CoboltMonitor.exe (process 4242)"
    assert portholders.say("COM11", [stuck]).startswith("COM11 is open in AddInProcess.exe (process 15660, ended")
    assert portholders.stuck({"pid": 1, "name": "x"}) == ""


# ------------------------------------------------------------------ 0647:0100, the SpectraPro's USB ID

def test_the_spectrographs_usb_id_names_kelvins_card_and_its_maker():
    named = discovery.by_usb("0647:0100", builtin_registry())
    assert named.card is not None and named.card.id == "princeton/spectrapro"
    assert named.maker == "Acton Research (Princeton Instruments)"
    assert discovery.by_usb("0647:0101", builtin_registry()).maker == "Acton Research (Princeton Instruments)"


# ------------------------------------------------------------------ NI-DAQmx, installed without an entry

def test_ni_daqmx_is_found_by_its_dll_and_by_its_name_with_its_trade_mark(tmp_path, monkeypatch):
    (tmp_path / "System32").mkdir()
    (tmp_path / "System32" / "nicaiu.dll").write_bytes(b"MZ")
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(probe, "WIN", True)
    monkeypatch.setattr(probe, "windows_programs", lambda: [{"name": "Python 3.13", "publisher": "PSF",
                                                             "version": "3.13", "location": ""}])
    for query in ("NI-DAQmx", "DAQ", "NI-", "ni-daqmx"):
        found = probe.programs(query)
        assert [p["name"] for p in found] == ["NI-DAQmx"], query
    assert found[0]["publisher"] == "National Instruments" and found[0]["location"].endswith("nicaiu.dll")
    # NI Package Manager's own entry, trade mark and all, is found by the name a person types, and not twice
    monkeypatch.setattr(probe, "windows_programs", lambda: [{"name": "NI-DAQ™mx Runtime", "publisher":
                                                             "NI", "version": "23.3", "location": ""}])
    assert [p["name"] for p in probe.programs("NI-DAQmx")] == ["NI-DAQ™mx Runtime"]


# ------------------------------------------------------------------ a maker's files: Kelvin's environments, Documents

def test_maker_files_are_looked_for_in_kelvins_environments_and_documents(tmp_path, monkeypatch):
    from labharness.agent.runtime import LabRuntime
    from labharness.gate import ScriptedApprover
    from labharness.homelab import empty_lab, lab_registry
    package = tmp_path / "env" / "drivers" / "Lib" / "site-packages" / "MultiPyVu"
    package.mkdir(parents=True)
    (package / "project_vars.py").write_text("PORT = 27183\n", encoding="utf-8")
    docs = tmp_path / "Documents" / "LightField" / "Experiments"
    docs.mkdir(parents=True)
    (docs / "Experiment7.lfe").write_text("<experiment/>", encoding="utf-8")
    monkeypatch.setattr(probe, "search_roots", lambda: [tmp_path / "Documents"])   # (not this computer's own)
    rt = LabRuntime(empty_lab(lab_registry(tmp_path)), ScriptedApprover([]), tmp_path / "data")
    rt.home = tmp_path
    assert str(package) in rt.find_maker_files("MultiPyVu")
    assert "Experiment7.lfe" in rt.find_maker_files(".lfe")
    assert probe.documents()                                          # Windows' own, or ~/Documents
    text = (ROOT / "docs" / "instruments.md").read_text(encoding="utf-8")
    assert "qd://<computer>:5000" not in text and "27183" in text


# ------------------------------------------------------------------ clear_bus: the one it leaves out

def test_clear_bus_reaches_the_one_it_leaves_out_without_a_query_and_names_its_way_out(tmp_path):
    """The lab's GPIB0: the Keithley 2400 at 15 stopped answering first (stuck in its trigger loop) and hung the bus.
    clear_bus still leaves it out, but now clears it alone and polls it (nothing it must parse or answer), and names
    its card's Stop continuous mode (:ABORt), which the gate asks a person for while its output is on."""
    from labharness.adapters import BUSES, set_resource_manager
    from labharness.instrument import InstrumentLost
    from test_field_test_2026_11_06 import runtime
    from test_field_test_2026_11_06_bus import GPIB_LAB, HangingBus
    from test_hardware import Device, Resource

    polled = []

    class Pollable(Resource):
        def clear(self):
            polled.append(("clear", self.address))

        def read_stb(self):
            polled.append(("stb", self.address))
            return 0x10   # MAV: a reply it never gave

    class Bus(HangingBus):
        def open_resource(self, name):
            got = super().open_resource(name)
            if not isinstance(got, Resource):
                return got
            res = Pollable(got.dev)
            res.address = name
            return res
    bus = Bus({"GPIB0::15::INSTR": Device("keithley/2400"), "GPIB0::10::INSTR": Device("srs/sr830"),
               "GPIB0::9::INSTR": Device("srs/sr830")})
    set_resource_manager(bus)
    try:
        rt = runtime(tmp_path, GPIB_LAB)
        lab = rt.lab
        bus.hang()
        for name, param in [("smu", "V"), ("lockin_upper", "X"), ("lockin_bottom", "X")] * 3:   # smu first: it hung
            with pytest.raises(InstrumentLost):
                lab.read(name, param)
        sent = len(bus.devices["GPIB0::15::INSTR"].sent)
        said = rt.clear_bus("GPIB0", by="human (portal)")
        assert ("smu left out (it stopped answering first); a selected device clear and a serial poll reached it "
                "(status byte 16: a reply waits to be read); if it is stuck in a trigger loop (continuous "
                "measurement), its card's Stop continuous mode ends it: do_action smu stop_continuous (it can switch "
                "its output off: a person decides while it is on), then reconnect_instrument smu") in said, said
        assert ("stb", "GPIB0::15::INSTR") in polled                     # polled alone: the others aren't
        assert not [a for k, a in polled if k == "stb" and a != "GPIB0::15::INSTR"]
        assert len(bus.devices["GPIB0::15::INSTR"].sent) == sent        # no command, no query: nothing to parse
        assert "lockin_upper answers" in said and lab.instruments["smu"].unavailable.startswith("left out after")
    finally:
        set_resource_manager(None)
        BUSES.hung.clear()
