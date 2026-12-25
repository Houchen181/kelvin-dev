"""Kelvin knows its own portal: the models get a map of where things are (data/portal.md) and kelvin_help searches
Kelvin's documentation, so they send people to the right place instead of guessing at a menu."""
import html
import json
import re
from pathlib import Path

import pytest

from labharness import guide

STATIC = Path(guide.__file__).parent / "web" / "static"


def test_every_name_on_the_map_is_in_the_portal():
    # the page and every script of it: app.js, and the parts kept apart (Home, the sequence, the first start)
    ui = html.unescape("".join(p.read_text(encoding="utf-8") for p in [STATIC / "index.html"] +
                               sorted(STATIC.glob("*.js"))))
    names = set(re.findall(r"\*\*(.+?)\*\*", guide.portal_map()))
    assert len(names) > 60 and not sorted(n for n in names if n not in ui)   # renamed in the portal: fix the map
    assert guide.portal_map().startswith("# Where things are in Kelvin's portal")


def test_kelvin_help_finds_where_to_go():
    found = guide.search("how do I review a draft card")   # 0.3.64: the place first, then the passage's pointer line
    assert found.startswith("In the portal: A draft card: **Lab** → **Cards…**")
    assert "\n\n[the portal's map › Where things are in Kelvin's portal › A draft card]\n" in found
    assert "**Lab** → **Cards…**" in found and "**Mark reviewed**" in found
    found = guide.search("change the limits of an instrument Kelvin added")
    assert "**Limits reviewed…**" in found.split("\n\n")[0]
    # where limits change is one line after it, and whole when that line is asked back (r3: one passage, then pointers)
    pointer = "[the portal's map › Where things are in Kelvin's portal › To change an instrument's limits]"
    assert "\n- " + pointer in found and "Save and connect" in guide.search(pointer)
    assert "\n\n[safety.md › Safety › The rules › Auto mode]\n" in guide.search("what does auto mode allow")
    assert guide.search("how").startswith("say what to look up")
    assert guide.search("zzzz qqqq").startswith("nothing in Kelvin's documentation")


def test_long_passages_are_cut_where_a_sentence_ends_and_say_what_is_left(monkeypatch):
    """A passage longer than kelvin_help gives (MAX_PASSAGE) was cut at that many characters, mid-word; now at the end
    of a sentence (else a clause), and the reply says the rest is there."""
    monkeypatch.setattr(guide, "MAX_PASSAGE", 600)   # 0.3.64: a reply gives a few lines; asked back, the whole
    found = guide.search("[the portal's map › Where things are in Kelvin's portal › A draft card]", 1)
    lead, note = found.split("\n\n")[:2]
    text = lead.split("\n", 1)[1]
    assert text.endswith(" …") and len(text) <= 602 and text[-3] in ".;,)", text
    assert note.startswith("(Cut here. Also in this passage:")


def test_the_portal_model_has_the_map_and_kelvin_help(tmp_path):
    pytest.importorskip("mcp")
    import anyio
    from mcp import Client
    from labharness import ScriptedApprover
    from simlab import build_virtual_lab
    from labharness.agent.runtime import LabRuntime
    from labharness.agent.server import INSTRUCTIONS, build_server
    from labharness.web.agent import SYSTEM
    assert SYSTEM.endswith(guide.portal_index()) and "look it up with kelvin_help, never guess" in " ".join(
        INSTRUCTIONS.split())   # the map's table of contents; each place's point through kelvin_help
    rt = LabRuntime(build_virtual_lab(), ScriptedApprover([]), tmp_path / "data")

    async def ask():
        async with Client(build_server(rt)) as client:
            return (await client.call_tool("kelvin_help", {"question": "review a draft card"})).content[0].text
    assert "**Mark reviewed**" in anyio.run(ask)


def test_the_lab_panel_names_instruments_on_draft_cards(tmp_path):
    pytest.importorskip("mcp")
    from labharness import ScriptedApprover
    from simlab import build_virtual_lab
    from labharness.agent.runtime import LabRuntime
    lab = build_virtual_lab()
    rt = LabRuntime(lab, ScriptedApprover([]), tmp_path / "data")
    assert rt.ui_state()["drafts"] == []                                   # simulated instruments never count
    smu = lab.instruments["smu"]
    smu.backend.simulated, smu.card.status = False, "draft"                # a real instrument on a draft card
    assert rt.ui_state()["drafts"] == ["smu"]


def test_a_person_reviews_one_of_kelvins_own_draft_cards(tmp_path):
    pytest.importorskip("starlette")
    pytest.importorskip("mcp")
    from labharness import carddraft
    from simlab import build_virtual_lab
    from labharness.agent.approval import WebApprover
    from labharness.agent.runtime import LabRuntime
    from labharness.homelab import lab_registry
    from labharness.web.settings import Settings
    from labharness.web.store import ChatStore
    from test_web import client_for
    lab = build_virtual_lab(registry=lab_registry(tmp_path))
    rt = LabRuntime(lab, WebApprover(timeout=5), tmp_path / "data")
    tc = lab.instruments["tc"]
    tc.backend.simulated, tc.card.status = False, "draft"           # a real instrument on a card that came as a draft
    assert rt.gate.unsure(tc).startswith("its card is a draft")
    client, headers = client_for((rt, Settings(tmp_path / "settings.json"), ChatStore(tmp_path / "chats")), {})
    with client:
        listed = client.get("/api/cards", headers=headers).json()["kelvins"]
        kelvins = next(c for c in listed if c["id"] == "virtual/temperature-controller")
        assert kelvins["instruments"] == ["tc"] and kelvins["reviewable"]
        assert kelvins["status"] == "draft" and "virtual/temperature-controller" in kelvins["yaml"]
        assert {c["id"] for c in listed} >= {"virtual/source-meter", "virtual/lock-in"}   # any can get a lab version
        r = client.post("/api/cards/status", json={"id": kelvins["id"], "status": "lab-verified"}, headers=headers)
        assert r.json() == {"id": "virtual/temperature-controller", "status": "lab-verified"}
    assert rt.gate.unsure(tc) is None                                  # at once, without reconnecting
    reviews = carddraft.builtin_reviews(tmp_path / "cards")
    assert reviews["virtual/temperature-controller"]["status"] == "lab-verified"
    assert lab_registry(tmp_path).get("virtual/temperature-controller").status == "lab-verified"   # next start
    reviews["virtual/temperature-controller"]["sha"] = "an older card"
    (tmp_path / "cards" / carddraft.REVIEWS).write_text(json.dumps(reviews), encoding="utf-8")
    assert lab_registry(tmp_path).get("virtual/temperature-controller").status == "community"      # changed: asks
