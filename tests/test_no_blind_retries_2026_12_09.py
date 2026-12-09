"""Field report 2026-12-09: the agent set the camera's address to lightfield://experiment 7 four times over 21 minutes,
unchanged, and each try crashed LightField's automation. A call that acts and failed, made again with the same
arguments, is now refused, its failure said again, until something changed: another call that acts went through, or
the person wrote to try again or that they fixed something. Reads, and calls polled on purpose, are never held back."""
import asyncio

import pytest

from test_kelvins_own_scripts import kelvin
from test_script_runs import folder, lab  # noqa: F401 (fixtures)

CALL = {"name": "change_instrument", "input": {"instrument": "camera", "address": "lightfield://experiment 7"}}


def chat_agent(rt, tmp_path, steps):
    pytest.importorskip("starlette")
    from labharness.agent.server import build_server
    from labharness.web.agent import ChatAgent
    from labharness.web.store import ChatStore
    from test_web import Scripted
    store = ChatStore(tmp_path / "chats")
    provider = Scripted(steps)
    return ChatAgent(rt, store, build_server(rt), {"scripted": provider}), store, provider


def test_a_failed_call_made_again_unchanged_is_refused_until_the_person_says_to_try_again(lab, folder, tmp_path):
    rt = kelvin(lab, folder, tmp_path)
    call = lambda i: [{"type": "tool_call", "id": "c%d" % i, **CALL}]   # noqa: E731
    done = [{"type": "text", "text": "Done."}]
    agent, store, provider = chat_agent(rt, tmp_path, [call(0), call(1), done, call(2), done, call(3), done])
    chat = store.create("scripted:m1")

    async def emit(e):
        pass

    async def go():
        await agent.start()
        try:
            for said in ("the lightfield experiment, you can load experiment 7", "please try again",
                         "why is it taking so long?"):
                agent.claim(chat["id"], "scripted:m1")
                await agent.run_turn(chat["id"], said, "scripted:m1", provider, emit)
        finally:
            await agent.close()
    asyncio.run(go())
    results = [r for m in store.load(chat["id"])["messages"] if m["role"] == "tool" for r in m["results"]]
    first, again, asked, unasked = [r["content"] for r in results]
    assert first.startswith("not changed: this lab has no lab config file")   # it failed
    assert again.startswith("not run again: change_instrument failed with these same arguments at ")
    assert "(not changed: this lab has no lab config file" in again and "once they say to try again, it runs" in again
    assert results[1]["is_error"]
    assert asked.startswith("not changed: this lab has no lab config file")   # "try again": it ran
    assert unasked.startswith("not run again: change_instrument")             # a question is no "try again"


def test_another_call_that_acts_going_through_is_a_change_and_reads_are_never_held_back(lab, folder, tmp_path):
    pytest.importorskip("mcp")   # the portal's chat (web/agent.py) needs it: the core job has none
    from labharness.web.agent import STOPPED_CALL
    rt = kelvin(lab, folder, tmp_path)
    agent, _, _ = chat_agent(rt, tmp_path, [])
    chat = {"id": "x"}
    agent._outcome(chat, CALL, "not changed: Kelvin could not connect camera that way: ...", False)
    assert agent._repeated(chat, CALL).startswith("not run again")
    other = {"name": "free_picam_locks", "input": {"process": 15660}}
    agent._outcome(chat, other, "closed 14 of PICam's locks in AddInProcess.exe (process 15660)...", False)
    assert agent._repeated(chat, CALL) == ""                                  # something changed since
    agent._outcome(chat, CALL, "declined: the person did not want camera changed", False)
    assert agent._repeated(chat, CALL).startswith("not run again")            # a person's no counts as a failure
    agent._heard("x", "I closed LightField, go ahead")
    assert agent._repeated(chat, CALL) == ""
    for read in ({"name": "lab_status", "input": {}}, {"name": "get_value", "input": {"instrument": "camera"}},
                 {"name": "instrument_info", "input": {"instrument": "camera"}}):
        agent._outcome(chat, read, "not connected: camera", True)
        assert agent._repeated(chat, read) == ""                              # reads are never held back
    stopped = {"name": "run_plan", "input": {"plan": "x"}}
    agent._outcome(chat, stopped, STOPPED_CALL, True)
    assert agent._repeated(chat, stopped) == ""                               # a Stop is no failure
    agent._outcome(chat, CALL, "not changed: again", False)
    agent._outcome(chat, CALL, "camera is connected now", False)              # it went through
    assert agent._repeated(chat, CALL) == ""


def test_an_instrument_named_loosely_is_the_labs_one_it_can_only_mean_and_said_so(lab, folder, tmp_path):
    """Names checked in code: "SMU" or "Lock-In" for the lab's smu and lockin, taken and said; an address, or a name
    that fits none, left for the tool to say what the lab has."""
    pytest.importorskip("mcp")
    from labharness import names
    from test_lab_memory import call
    rt = kelvin(lab, folder, tmp_path)
    upper, lockin, nobody, address = call(rt, ("describe_instrument", {"instrument": "SMU"}),
                                          ("describe_instrument", {"instrument": "Lock-In"}),
                                          ("describe_instrument", {"instrument": "camera"}),
                                          ("diagnose", {"instrument": "GPIB0::24::INSTR"}))
    assert upper.startswith("(using the lab's smu for 'SMU') ") and "smu" in upper
    assert lockin.startswith("(using the lab's lockin for 'Lock-In') ")
    assert not nobody.startswith("(using") and address.startswith("GPIB0::24::INSTR:")
    assert names.resolve("lock in", ["lockin", "lockin2"]) == ("lockin", [])
    assert names.resolve("Lockin", ["lockin", "LOCKIN"]) == (None, ["lockin", "LOCKIN"])   # two: the person chooses
