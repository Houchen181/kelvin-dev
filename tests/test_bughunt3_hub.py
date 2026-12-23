"""The hub's findings of the third bug hunt, each as its repro showed it: a computer that never shared taking back what
the person's other computers share, a reset that couldn't lift the hold strangers' wrong passwords put on an email,
password checks on the account page without a limit, confirmation mails sent again without one, sign-ins an
accounts-only hub never showed, and web searches through GPT and Gemini that cost nothing. Then the review of those
fixes: a computer the person sent away that still got past the hold, a stranger's wrong sign-ins that held off the
account page's password checks, a computer that took everything back taking back its person's other computers' work,
and the budget mail that greeted an unconfirmed address with the name whoever registered chose."""
import json
import re
import time

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")
pytest.importorskip("mcp")

from starlette.testclient import TestClient  # noqa: E402

from labharness.hub import catalog, llm  # noqa: E402
from labharness.hub.db import Hub  # noqa: E402
from labharness.web import hubsync  # noqa: E402
from labharness.web.store import ChatStore  # noqa: E402
from test_hub_web import csrf, make, register  # noqa: E402
from test_hubsync import chat, portal, sign_in, the_hub, through  # noqa: E402

PC = {"id": "urn:uuid:lab-pc", "name": "Lab PC", "platform": "win32", "version": "0.3.58"}
ADA = {"email": "ada@example.org", "password": "correct horse"}


# ------------------------------------------------------------------ hub-1: a computer that never shared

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


# ------------------------------------------------------------------ hub-2: strangers' wrong passwords, and a reset

def spray(client, tries=30):
    """Strangers at three addresses guess Ada's password, from a new computer each try."""
    for n in range(tries // 10):
        stranger = TestClient(client.app, client=("198.51.100.%d" % (n + 1), 50000))
        for i in range(10):
            r = stranger.post("/api/signin", json=dict(ADA, password="a guess", installation=dict(
                PC, id="urn:uuid:stranger-%d-%d" % (n, i))))
            assert r.status_code == 401


def test_a_reset_lifts_the_hold_strangers_put_on_an_email_and_her_computers_still_sign_in(tmp_path):
    hub, client = make(tmp_path, sharing=False)
    phone = {"id": "urn:uuid:ada-phone", "name": "iPhone", "platform": "ios", "version": "1.0"}
    laptop = dict(PC, id="urn:uuid:new-laptop", name="Laptop")
    assert client.post("/api/register", json=dict(ADA, name="Ada", consent=True, installation=PC)).status_code == 200
    assert client.post("/api/signin", json=dict(ADA, installation=phone)).status_code == 200
    spray(client)
    r = client.post("/api/signin", json=dict(ADA, installation=laptop))
    assert r.status_code == 429 and "reset your password" in r.json()["error"]
    assert client.post("/api/signin", json=dict(ADA, installation=PC)).status_code == 200

    assert client.post("/api/reset", json={"email": ADA["email"]}).status_code == 200   # as the 429 says
    mail = sorted((tmp_path / "hub" / "outbox").glob("*.txt"))[-1].read_text(encoding="utf-8")
    code = re.search(r"/reset/new\?code=([\w-]+)", mail).group(1)
    assert client.post("/reset/new", data={"code": code, "password": "a new horse"},
                       follow_redirects=False).status_code == 303
    new = dict(ADA, password="a new horse")
    for inst in (PC, phone, laptop):                          # the reset ended their tokens: they sign in again
        r = client.post("/api/signin", json=dict(new, installation=inst))
        assert r.status_code == 200, (inst["id"], r.json())


def test_a_computer_signed_out_lately_still_signs_in_while_strangers_guess(tmp_path):
    hub, client = make(tmp_path, sharing=False)
    token = client.post("/api/register", json=dict(ADA, name="Ada", consent=True, installation=PC)).json()[
        "access_token"]
    assert client.post("/api/signout", headers={"Authorization": "Bearer " + token}).status_code == 204
    spray(client)
    assert client.post("/api/signin", json=dict(ADA, installation=PC)).status_code == 200   # hers, signed in lately
    r = client.post("/api/signin", json=dict(ADA, installation=dict(PC, id="urn:uuid:new-laptop")))
    assert r.status_code == 429                                # a computer it never signed in on waits the hour


# ------------------------------------------------------------------ hub-3: the account page's password checks

def test_the_account_pages_password_checks_count_wrong_ones_as_signing_in_does(tmp_path):
    """Change password and Delete account check the current password: a session (perhaps a stolen cookie) can't guess
    it there faster than at sign-in, nor keep the hub's threads hashing."""
    hub, client = make(tmp_path, sharing=False)
    register(client)
    token = csrf(client.get("/account"))
    for _ in range(10):
        r = client.post("/account/password", data={"csrf": token, "old": "a guess", "new": "a newer horse"})
        assert r.status_code == 400 and "Wrong email or password" in r.text
    r = client.post("/account/password", data={"csrf": token, "old": "correct horse", "new": "a newer horse"})
    assert r.status_code == 400 and "Too many tries" in r.text           # even the right one waits now
    r = client.post("/account/delete", data={"csrf": token, "password": "correct horse", "sure": "yes"})
    assert r.status_code == 400 and "Too many tries" in r.text
    assert hub.authenticate(ADA["email"], "correct horse")["id"] == 1    # unchanged, and not deleted

    hub2, other = make(tmp_path / "other", sharing=False)
    register(other)
    token = csrf(other.get("/account"))
    for _ in range(10):
        r = other.post("/account/delete", data={"csrf": token, "password": "a guess", "sure": "yes"})
        assert r.status_code == 400 and "Wrong email or password" in r.text
    r = other.post("/account/delete", data={"csrf": token, "password": "correct horse", "sure": "yes"})
    assert r.status_code == 400 and "Too many tries" in r.text


# ------------------------------------------------------------------ hub-5: confirmation mails sent again

def test_send_it_again_is_limited_and_mails_to_an_unconfirmed_address_carry_no_text_of_the_senders(tmp_path):
    hub, client = make(tmp_path, sharing=False)
    spam = "Your lab account is suspended, see http://evil.example"
    register(client, email="victim@example.org", name=spam)    # anyone can register with someone else's address
    token = csrf(client.get("/account"))
    answers = [client.post("/account/confirm", data={"csrf": token}, follow_redirects=False) for _ in range(10)]
    assert [r.status_code for r in answers] == [303] * 3 + [400] * 7
    assert "several times this hour" in answers[-1].text
    client.post("/api/reset", json={"email": "victim@example.org"})
    mails = [p.read_text(encoding="utf-8") for p in (tmp_path / "hub" / "outbox").glob("*.txt")]
    assert len(mails) == 5 and all(m.startswith("To: victim@example.org") for m in mails)   # 1 + 3 + the reset
    assert not [m for m in mails if "evil" in m or "suspended" in m]

    mail = next(m for m in mails if "/confirm?code=" in m)                 # once the address is confirmed,
    client.get("/confirm", params={"code": re.search(r"/confirm\?code=([\w-]+)", mail).group(1)})
    client.post("/api/reset", json={"email": "victim@example.org"})        # the reset mail greets its owner
    newest = sorted((tmp_path / "hub" / "outbox").glob("*.txt"))[-1].read_text(encoding="utf-8")
    assert "/reset/new?code=" in newest and "Hello " + spam in newest


# ------------------------------------------------------------------ hub-6: sign-ins on a hub that keeps accounts only

def test_a_hub_for_accounts_only_shows_the_sign_ins_and_disconnects_one(tmp_path):
    """Someone who learned Ada's password signs in as a phone, which reaches her Kelvins through the relay. On a hub
    that keeps Kelvin accounts only, her account page shows that sign-in too, and Disconnect ends it."""
    hub, client = make(tmp_path, sharing=False)
    register(client)
    assert client.post("/api/signin", json=dict(ADA, installation=PC)).status_code == 200
    stranger = TestClient(client.app, client=("198.51.100.7", 4000))
    theirs = stranger.post("/api/signin", json=dict(ADA, installation={
        "id": "urn:uuid:not-adas-phone", "name": "iPhone", "platform": "ios", "version": "1.0"})).json()["access_token"]
    bearer = {"Authorization": "Bearer " + theirs}
    assert stranger.get("/api/relay/kelvins", headers=bearer).status_code == 200

    page = client.get("/account")
    assert "Your Kelvins" in page.text and "Lab PC" in page.text and "iPhone" in page.text
    assert "Shared with the Kelvin team" not in page.text                 # still no shared work here
    token_id = re.search(r"iPhone.*?/connections/(\d+)/revoke", page.text, re.S).group(1)
    r = client.post("/connections/%s/revoke" % token_id, data={"csrf": csrf(page)}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/account?note=revoked"
    assert stranger.get("/api/relay/kelvins", headers=bearer).status_code == 401
    page = client.get("/account")
    assert "iPhone" not in page.text and "Lab PC" in page.text


# ------------------------------------------------------------------ hub-7: web searches through GPT and Gemini

def sse(*events):
    return b"".join(("data: %s\n\n" % json.dumps(e)).encode() for e in events)


def test_web_searches_through_gpt_and_gemini_are_charged_as_claudes_are():
    search = {"type": "web_search_call", "id": "ws_1", "status": "completed",
              "action": {"type": "search", "query": "x"}}
    usage = {"input_tokens": 300, "output_tokens": 50, "input_tokens_details": {"cached_tokens": 0}}
    done = {"type": "response.completed", "response": {"status": "completed", "usage": usage, "output": [
        search, dict(search, id="ws_2"), {"type": "message", "content": [{"type": "output_text", "text": "hits"}]}]}}
    m = llm.Meter("openai", True)
    m.feed(sse({"type": "response.output_item.done", "output_index": 0, "item": search},
               {"type": "response.output_item.done", "output_index": 1, "item": dict(search, id="ws_2")}, done))
    m.close()
    assert m.used["searches"] == 2 and m.used["input"] == 300
    assert llm.cost({"input": 1.25, "output": 10}, m.used) == pytest.approx(
        (300 * 1.25 + 50 * 10) / 1e6 + 2 * llm.SEARCH_USD)

    m = llm.Meter("openai", True)                                         # the client left before the answer ended
    m.feed(sse({"type": "response.output_item.done", "output_index": 0, "item": search}))
    m.close()
    assert m.estimate(4000)["searches"] == 1

    m = llm.Meter("openai", False)                                        # a whole answer
    m.feed(json.dumps({"object": "response", "output": [search], "usage": usage}).encode())
    m.close()
    assert m.used["searches"] == 1

    grounded = {"candidates": [{"content": {"parts": [{"text": "hits"}]},
                                "groundingMetadata": {"webSearchQueries": ["x", "y"]}}],
                "usageMetadata": {"promptTokenCount": 300, "candidatesTokenCount": 50}}
    m = llm.Meter("gemini", True)
    m.feed(sse({"candidates": [{"content": {"parts": [{"text": "h"}]}}]}, grounded, grounded))
    m.close()
    assert m.used["searches"] == 2 and m.used["input"] == 300           # each query once, though told twice
    assert llm.cost({"input": 0.1, "output": 0.4}, m.used) == pytest.approx(
        (300 * 0.1 + 50 * 0.4) / 1e6 + 2 * llm.SEARCH_USD)

    for answer in ({"candidates": "odd"}, {"candidates": [{"groundingMetadata": "odd"}]},
                   {"type": "response.output_item.done", "item": "odd"}, {"output": "odd"}):
        for service in ("gemini", "openai"):
            m = llm.Meter(service, True)
            m.feed(sse(answer))
            m.close()
            assert m.used["searches"] == 0


# ------------------------------------------------------------------ review 1: a computer the person sent away

def test_a_computer_the_person_sent_away_waits_out_the_hold_on_her_email(tmp_path):
    """Someone who learned Ada's password signs in once from two computers of their own. Ada disconnects one; the
    other signs itself out, and she changes her password. Strangers then hold her email: neither computer guesses on
    past the hold (429, as before the hub let computers signed in on lately try). Her own computer, still signed in,
    signs in; once the owner disables and enables her account, it waits out the hold too, or a reset."""
    hub, client = make(tmp_path, sharing=False)
    register(client)
    assert client.post("/api/signin", json=dict(ADA, installation=PC)).status_code == 200
    thief = TestClient(client.app, client=("203.0.113.9", 4000))
    box = {n: dict(PC, id="urn:uuid:thiefs-box-" + n, name="Box " + n) for n in "ab"}
    tokens = {n: thief.post("/api/signin", json=dict(ADA, installation=b)).json()["access_token"]
              for n, b in box.items()}
    page = client.get("/account")
    token_id = next(c["id"] for c in hub.connections(1) if c["name"] == "Box a")
    assert client.post("/connections/%d/revoke" % token_id, data={"csrf": csrf(page)},
                       follow_redirects=False).status_code == 303
    gone = next(a for a in hub.activity_of(1) if a["action"] == "disconnected")
    assert json.loads(gone["detail"]) == {"token": token_id, "installation": box["a"]["id"]}
    assert thief.post("/api/signout", headers={"Authorization": "Bearer " + tokens["b"]}).status_code == 204
    spray(client)
    guess = TestClient(client.app, client=("203.0.113.10", 4000))
    r = guess.post("/api/signin", json=dict(ADA, password="a guess", installation=box["a"]))
    assert r.status_code == 429, r.json()                           # disconnected: never past the hold

    r = client.post("/account/password", data={"csrf": csrf(page), "old": "correct horse", "new": "a new horse"},
                    follow_redirects=False)
    assert r.status_code == 303
    r = guess.post("/api/signin", json=dict(ADA, password="a guess", installation=box["b"]))
    assert r.status_code == 429, r.json()                           # signed out, then the password changed
    new = dict(ADA, password="a new horse")
    assert client.post("/api/signin", json=dict(new, installation=PC)).status_code == 200   # hers, still signed in

    hub.set_disabled(1, True)                                       # the owner's Disable ends every sign-in
    hub.set_disabled(1, False)
    assert client.post("/api/signin", json=dict(new, installation=PC)).status_code == 429


# ------------------------------------------------------------------ review 2: the account page's own limit

def test_strangers_wrong_sign_ins_never_hold_off_the_persons_own_password_checks(tmp_path):
    """A stranger's wrong passwords for Ada's email on the hub's sign-in page hold off that page, never Change password
    and Delete account on her account page, nor her Kelvin's Change password: those count her own sessions' tries."""
    def hold(client):
        stranger = TestClient(client.app, client=("198.51.100.77", 4000))
        for _ in range(10):
            stranger.post("/signin", data={"email": ADA["email"], "password": "a guess"})
        assert "Too many tries" in stranger.post("/signin", data=ADA).text   # the sign-in page waits, as before

    hub, client = make(tmp_path, sharing=False)
    register(client)
    hold(client)
    token = csrf(client.get("/account"))
    r = client.post("/account/password", data={"csrf": token, "old": "correct horse", "new": "a newer horse"},
                    follow_redirects=False)
    assert r.status_code == 303, r.text
    r = client.post("/account/delete", data={"csrf": token, "password": "a newer horse", "sure": "yes"})
    assert r.status_code == 200 and "Your account is deleted" in r.text

    hub, client = make(tmp_path / "kelvin", sharing=False)          # Kelvin's Change password (it signs out browsers)
    bearer = {"Authorization": "Bearer " + client.post("/api/register", json=dict(
        ADA, name="Ada", consent=True, installation=PC)).json()["access_token"]}
    hold(client)
    r = client.post("/api/password", headers=bearer, json={"old": "correct horse", "new": "a newer horse"})
    assert r.status_code == 200, r.json()


# ------------------------------------------------------------------ review 3: a computer that took everything back

def test_a_computer_that_took_everything_back_never_takes_back_its_persons_later_work(tmp_path, monkeypatch):
    """Ada's laptop shared once, was switched off and took it all back. The lab PC shares later. When the laptop's
    hub address or installation id changes, the laptop, still switched off, takes nothing of the lab PC's: it holds
    nothing of its own there. Shared again and switched off again, it takes back everything, as before."""
    hub, browser = the_hub(tmp_path, monkeypatch)

    def token(inst):
        return browser.post("/api/signin", json=dict(ADA, installation=inst)).json()["access_token"]

    where = {"url": "https://hub.test", "id": "urn:uuid:laptop"}
    where["token"] = token(dict(PC, id=where["id"], name="Laptop"))
    store = ChatStore(tmp_path / "laptop" / "chats")
    chat(store, "Notes from home")
    settings = {"hub_share": "on"}
    laptop = hubsync.HubLink(settings, store, lambda: tmp_path / "laptop" / "data",
                             lambda: (where["url"], where["token"], ADA["email"] + "|" + where["id"]),
                             http=through(browser))
    laptop.use(tmp_path / "laptop" / "person")
    assert laptop.sync_once()["sent"]["chats"] == 1
    settings["hub_share"] = "off"
    laptop.refresh()
    assert laptop.sync_once()["ok"] and hub.on_hub(1)["chats"] == 0

    pc = portal(tmp_path / "lab-pc", monkeypatch, browser)
    sign_in(pc)
    chat(pc.store, "Gate sweep on D1")
    assert pc.link.sync_once()["sent"]["chats"] == 1

    where["url"] = "https://hub.new.example"                       # the same hub at a new address
    laptop.refresh()
    assert laptop.status()["taking_back"] is False
    assert laptop.sync_once() is None and hub.on_hub(1)["chats"] == 1
    where["id"] = "urn:uuid:laptop-again"                           # its ~/Kelvin/settings.json made again
    where["token"] = token(dict(PC, id=where["id"], name="Laptop"))
    laptop.refresh()
    assert laptop.status()["taking_back"] is False
    assert laptop.sync_once() is None and hub.on_hub(1)["chats"] == 1

    settings["hub_share"] = "on"
    laptop.refresh()
    assert laptop.sync_once()["sent"]["chats"] == 1 and hub.on_hub(1)["chats"] == 2
    settings["hub_share"] = "off"
    laptop.refresh()
    assert laptop.sync_once()["ok"] and hub.on_hub(1)["chats"] == 0   # switched off after sharing: everything


# ------------------------------------------------------------------ review 4: the budget mail

def test_the_budget_mail_to_an_unconfirmed_address_carries_no_name(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "_read_models_dev", lambda: {})
    hub = Hub(tmp_path / "hub")
    spam = "Your lab account is suspended, see http://evil.example"
    victim = hub.register("victim@example.org", spam, "correct horse", True)   # someone else's address
    ada = hub.register(ADA["email"], "Ada", ADA["password"], True)
    hub.confirm_email(hub.new_code("confirm", ada["id"]))
    g = llm.Gateway(hub, catalog.Catalog(hub.home))
    used = {"input": 1_000_000, "output": 100_000, "cache_read": 0, "cache_write": 0, "cache_write_1h": 0,
            "searches": 0}
    for user in (victim, ada):
        assert g.record(hub.user(user["id"]), None, "openai", "some-model", used, 200) > 0.8 * g.budget_of(
            user["id"])[0]
    for _ in range(100):                                            # the mails go in threads of their own
        mails = {m.split("\n")[0]: m for m in (p.read_text(encoding="utf-8")
                                                for p in (tmp_path / "hub" / "outbox").glob("*.txt"))}
        if len(mails) == 2:
            break
        time.sleep(0.05)
    assert "model budget" in mails["To: victim@example.org"] and "\n\nHello,\n" in mails["To: victim@example.org"]
    assert "evil" not in mails["To: victim@example.org"] and "suspended" not in mails["To: victim@example.org"]
    assert "\n\nHello Ada,\n" in mails["To: " + ADA["email"]]       # a confirmed address: greeted by name
