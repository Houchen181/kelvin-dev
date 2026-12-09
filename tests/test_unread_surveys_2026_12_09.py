"""Report from a lab's PC (2026-12-09, Kelvin 0.3.56, a portal chat in auto mode): asked to connect a galvo mirror
driven by an NI-DAQ card, the agent called survey_scripts with no path, which said "not read: this lab has no scripts
folders yet ...". The tool marked even that as text from the lab's own work, so the chat's next call, an install of
nidaqmx that auto mode approves itself, waited for a person ("this chat read the lab's scripts at 11:55"). A survey
that read none of the lab's files (no folder yet, one that isn't there, one with nothing in it) is Kelvin's own words:
neither marked nor noted, over MCP and in the portal's chat. One that read the lab's files still is."""
import asyncio

import pytest

from labharness import labview

from test_kelvins_own_scripts import auto_approved, cards, kelvin
from test_kelvins_own_scripts_fence import _installs
from test_script_runs import folder, lab  # noqa: F401 (fixtures)

INSTALL = ("install_for_instrument", {"env": "drivers", "packages": ["qick"]})
SCRIPT = ("import pyvisa\nrm = pyvisa.ResourceManager()\nsmu = rm.open_resource('GPIB0::24::INSTR')\n"
          "smu.write(':SOUR:VOLT 1')\nprint(smu.query(':MEAS:CURR?'))\n")


def auto(lab, tmp_path, monkeypatch, folder, where):
    """A runtime in auto mode whose person declines any card, and the survey's arguments for the case."""
    rt = kelvin(lab, folder, tmp_path, answers=[False])
    _installs(rt, tmp_path, monkeypatch)
    rt.gate.auto = True
    monkeypatch.setattr(labview, "VISACONF", tmp_path / "no-ni-max" / "visaconf.ini")   # no NI MAX on this computer
    if where == "no folders":
        rt.scripts_folders = lambda: []
        return rt, {}
    if where == "missing folder":
        return rt, {"path": str(tmp_path / "nowhere")}
    empty = tmp_path / "empty"
    empty.mkdir(exist_ok=True)
    return rt, {"path": str(empty)}


SAID = {"no folders": "not read: this lab has no scripts folders yet", "missing folder": "not read: ",
        "empty folder": "Surveyed 0 scripts in "}


@pytest.mark.parametrize("where", ["no folders", "missing folder", "empty folder"])
def test_over_mcp_a_survey_that_read_nothing_leaves_auto_modes_install_alone(lab, folder, tmp_path, monkeypatch,
                                                                              where):
    pytest.importorskip("mcp")
    from labharness.gate import LAB_WORK
    from test_lab_memory import call
    rt, args = auto(lab, tmp_path, monkeypatch, folder, where)
    said = call(rt, ("survey_scripts", args), INSTALL)
    assert said[0].startswith(SAID[where]) and "<outside_text" not in said[0], said[0]
    assert LAB_WORK not in rt.gate.outside
    assert not said[1].startswith("declined"), said[1]   # approved by auto mode, as before any reading
    assert cards(rt) == [] and len(auto_approved(rt)) == 1


@pytest.mark.parametrize("tool", ["survey_labview", "survey_specialmeasure"])
@pytest.mark.parametrize("where", ["missing folder", "empty folder"])
def test_the_lab_programs_surveys_that_read_nothing_are_not_marked_either(lab, folder, tmp_path, monkeypatch, tool,
                                                                         where):
    pytest.importorskip("mcp")
    from labharness.gate import LAB_WORK
    from test_lab_memory import call
    rt, args = auto(lab, tmp_path, monkeypatch, folder, where)
    [said] = call(rt, (tool, args))
    assert "<outside_text" not in said and LAB_WORK not in rt.gate.outside, said
    assert said.startswith("not read: " if where == "missing folder" else
                           "Read the LabVIEW in " if tool == "survey_labview" else "Read Special Measure in "), said


def test_a_survey_that_read_the_labs_scripts_still_pauses_what_outlasts_the_chat(lab, folder, tmp_path, monkeypatch):
    pytest.importorskip("mcp")
    from labharness.gate import LAB_WORK
    from test_lab_memory import call
    rt, _ = auto(lab, tmp_path, monkeypatch, folder, "no folders")
    rt.scripts_folders = lambda: [str(folder)]
    (folder / "iv_sweep.py").write_text(SCRIPT, encoding="utf-8")
    said = call(rt, ("survey_scripts", {}), INSTALL)
    assert said[0].startswith("<outside_text from=\"the lab's scripts\">\nSurveyed 1 script in "), said[0]
    assert LAB_WORK in rt.gate.outside
    assert said[1].startswith("declined: nothing installed") and len(cards(rt)) == 1   # the person asked, as before
    assert "Kelvin read the lab's scripts at " in str(cards(rt)[0])


def test_in_a_portal_chat_a_survey_that_read_nothing_marks_nothing(lab, folder, tmp_path, monkeypatch):
    """The report's own steps: survey_scripts with no scripts folders, then an install, in one turn of a chat."""
    pytest.importorskip("starlette")
    from labharness.agent.server import build_server
    from labharness.web.agent import ChatAgent
    from labharness.web.store import ChatStore
    from test_web import Scripted
    rt, _ = auto(lab, tmp_path, monkeypatch, folder, "no folders")
    steps = [("survey_scripts", {}), INSTALL]
    store = ChatStore(tmp_path / "chats")
    provider = Scripted([[{"type": "tool_call", "id": "c%d" % i, "name": name, "input": args}]
                         for i, (name, args) in enumerate(steps)] + [[{"type": "text", "text": "Done."}]])
    agent = ChatAgent(rt, store, build_server(rt), {"scripted": provider})
    chat = store.create("scripted:m1")

    async def emit(e):
        pass

    async def go():
        await agent.start()
        try:
            agent.claim(chat["id"], "scripted:m1")
            await agent.run_turn(chat["id"], "next can you connect to the galvo mirror driven by the NIDAQ card?",
                                 "scripted:m1", provider, emit)
        finally:
            await agent.close()
    asyncio.run(go())
    saved = store.load(chat["id"])
    said = [r["content"] for m in saved["messages"] if m["role"] == "tool" for r in m["results"]]
    assert said[0].startswith("not read: this lab has no scripts folders yet") and "<outside_text" not in said[0]
    assert not (saved.get("outside") or {}).get("lab"), saved.get("outside")
    assert not said[1].startswith("declined"), said[1]
    assert cards(rt) == [] and len(auto_approved(rt)) == 1
