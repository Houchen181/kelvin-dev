"""The hub's findings of the third bug hunt, each as its repro showed it: a computer that never shared taking back what
the person's other computers share."""
import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")
pytest.importorskip("mcp")

from test_hubsync import chat, portal, sign_in, the_hub  # noqa: E402


# ------------------------------------------------------------------ hub-1: taking back, from a computer that never shared

def test_a_computer_that_never_shared_takes_back_nothing_of_the_persons_other_computers(tmp_path, monkeypatch):
    """Ada shares from the lab PC and signs in on her laptop, where sharing stays off (the default): the laptop never
    asks the hub to take back her work, which the lab PC shares and would never send again."""
    hub, browser = the_hub(tmp_path, monkeypatch)
    pc = portal(tmp_path / "lab-pc", monkeypatch, browser)
    sign_in(pc)
    chat(pc.store, "Gate sweep on D1")
    assert pc.link.sync_once()["sent"]["chats"] == 1 and hub.on_hub(1)["chats"] == 1

    laptop = portal(tmp_path / "laptop", monkeypatch, browser)
    sign_in(laptop, sharing=False)
    assert pc.settings.installation_id() != laptop.settings.installation_id()
    st = laptop.client.get("/api/hub", headers=laptop.h).json()
    assert st["sharing"] is False and not st["taking_back"] and st["on_hub"] == {"chats": 0, "runs": 0}
    assert laptop.link.sync_once() is None                              # nothing of its own there: no request
    assert hub.on_hub(1)["chats"] == 1                                  # the lab PC's chat stays

    laptop.client.post("/api/settings", headers=laptop.h, json={"hub_share": "on"})
    chat(laptop.store, "Notes from home")
    assert laptop.link.sync_once()["sent"]["chats"] == 1 and hub.on_hub(1)["chats"] == 2
    laptop.client.post("/api/settings", headers=laptop.h, json={"hub_share": "off"})
    assert laptop.link.sync_once()["ok"] and hub.on_hub(1)["chats"] == 0   # switched off after sharing: as before

