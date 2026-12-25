"""Safety I for 0.3.64 (round 5 on 0.3.62): who may do what, said truly and workable on every surface by role; MCP
approvals by the signed-in person's own role; readings of safe instruments labelled as what they are.

The class tests: who may do what is one table (accounts.MAY) and one person (runtime.person, runtime.role), and the
words of every refusal that names a rule come from it (runtime.access_said, unlock_said); a role x surface matrix
(portal, the MCP approval page, chat, a script's client key) for lock, unlock, widen and approve. Then the personas'
journeys, and a regression test per finding."""
import json
import re
import threading
import time
import urllib.error
import urllib.request

import pytest

from labharness import ScriptedApprover
from simlab import build_virtual_lab

OWNER, OPERATOR, TRAINEE = "Prof. Adeyemi", "Wei Zhang", "Jordan Lee"
ROLES = {OWNER: "owner", OPERATOR: "operator"}   # anyone else is a trainee
PASSWORD = {OWNER: "pass-prof.", OPERATOR: "pass-wei", TRAINEE: "pass-jordan", "Mei Chen": "pass-mei"}


def runtime(tmp_path, approver=None, answers=None):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    return LabRuntime(build_virtual_lab(seed=1), approver or ScriptedApprover(list(answers or [True] * 50)),
                      tmp_path / "data", None)


def web_runtime(tmp_path):
    from labharness.agent.approval import WebApprover
    return runtime(tmp_path, WebApprover(timeout=20))


def with_roles(tmp_path, rt, roles=None, user=None):
    """The lab's owner's PIN 2468, accounts with passwords, and roles (default: an owner and an operator)."""
    from labharness.accounts import Accounts, LabRoles, OwnerPin
    home = tmp_path / "Kelvin"
    acc = Accounts(home)
    for name, password in PASSWORD.items():
        acc.create(name, password)
    pin = OwnerPin(home)
    pin.set("2468")
    lr = LabRoles(home)
    lr.set(ROLES if roles is None else roles, pin, "2468", OWNER, acc)
    rt.owner, rt.roles, rt.accounts, rt.user = pin, lr, acc, user
    rt.lab_memory_dir = home
    return rt


def with_pin(tmp_path, rt):
    from labharness.accounts import OwnerPin
    rt.owner = OwnerPin(tmp_path / "Kelvin")
    rt.owner.set("2468")
    return rt


def protected(rt):
    """A device mounted with its gate protected to +-1.5 V: 5 nm of hBN (Mei's MC-G1 graphene/hBN)."""
    from labharness import protection
    rt.mount(None, {"id": "mc-g1", "name": "MC-G1 graphene/hBN", "protection": protection.normalize(
        {"gates": [{"drive": "smu.V", "dielectric": "hBN", "thickness_nm": 5, "leak": "smu.I"}]}, rt.lab)},
        by="human (portal)")


# ------------------------------------------------------------------ the one table, said truly by role

ACTS = ["widen", "protect"]
WHO = {   # who is signed in: what the refusal must say of them (None: no roles)
    "trainee": TRAINEE, "operator": OPERATOR, "owner": OWNER}


def refusal(rt, act):
    """The gate's refusal of a change past a limit the act would lift: a lab limit (widen) or a device's (protect)."""
    if act == "protect":
        protected(rt)
        r = rt.gate.set("smu", "V", 3)
    else:
        r = rt.gate.set("laser", "power", 80)
    assert not r.ok and r.action == "refused", r.message
    return r.message


@pytest.mark.parametrize("act", ACTS)
@pytest.mark.parametrize("who", sorted(WHO) + ["no roles, a PIN", "no PIN"])
def test_every_refusal_of_a_limit_says_who_lifts_it_where_and_what_the_reader_may_do(tmp_path, act, who):
    """The class (Jordan W004; Mei F038, F049, F050, W008, Q022, Q034): a refusal at a limit names whose rule it is,
    who lifts it, where and with what, and what the person signed in may do themselves, from one table (accounts.MAY):
    a trainee is never sent to the PIN as if they could give it; a device's limit named nobody; lab_status said its
    protection "can't be changed"."""
    rt = runtime(tmp_path)
    if who in WHO:
        with_roles(tmp_path, rt, user=WHO[who])
    elif who == "no roles, a PIN":
        with_pin(tmp_path, rt)
    said = refusal(rt, act)
    where = {"widen": "with Limits… in Lab → Set up…",
             "protect": "with Change… beside the device's protection, under Sample in the Lab panel"}[act]
    assert where in said, said
    if act == "protect":
        assert "the protection a person set for the mounted device; " in said
    if who == "no PIN":
        assert "PIN" not in said
    else:
        assert "with the lab owner's PIN (ask %s)" % ("Prof. Adeyemi, the lab's owner" if who in WHO
                                                     else "the lab owner") in said, said
    if who in WHO:
        assert "an operator (Wei Zhang) or Prof. Adeyemi, the lab's owner, change" in said
    assert ("Jordan Lee, a trainee here, can't, PIN or not" in said) == (who == "trainee"), said
    if act == "protect":   # lab_status says the same, never "can't be changed"
        status = rt.lab_status()
        assert "can't be changed" not in status and "Kelvin's AI can't change it" in status
        assert where in status


@pytest.mark.parametrize("role,what,expected", [
    (None, "widen", "pin"), ("operator", "widen", "pin"), ("trainee", "widen", "no"), ("owner", "roles", "pin"),
    ("operator", "roles", "no"), ("trainee", "approve", "confirm"), ("operator", "approve", "yes"),
    ("trainee", "unlock", "own"), ("trainee", "terminal", "no"), ("trainee", "lock", "yes")])
def test_one_table_says_who_may_do_what(role, what, expected):
    from labharness.accounts import may
    assert may(what, role) == expected


def test_the_unlock_rule_names_the_one_unlock_under_the_top_bar(tmp_path):
    """Jordan F007, W004: "unlocks it in the Lab panel", where the panel only says Locked; the one Unlock… is in the
    notice row under the portal's top bar (index.html hands-done)."""
    rt = with_roles(tmp_path, runtime(tmp_path), user=TRAINEE)
    rt.hands_on("human (portal)")
    r = rt.gate.set("smu", "V", 0.5)
    assert not r.ok and "Jordan Lee, who locked it, unlocks it with Unlock… under the portal's top bar; anyone else " \
        "needs the lab owner's PIN (ask Prof. Adeyemi, the lab's owner)" in r.message, r.message
    assert "in the Lab panel" not in r.message and "in the Lab panel" not in rt.lab_status()
    from pathlib import Path
    from labharness.web import app as webapp
    html = (Path(webapp.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
    banner = html[html.index('id="hands-banner"'):html.index('id="hands-banner"') + 1500]
    assert 'id="hands-done"' in banner and ">Unlock…<" in banner   # where the words send the person


# ------------------------------------------------------------------ the matrix: role x surface, one table

def ask_in_background(rt, title="Approve drive change on smu?"):
    from labharness.gate import ApprovalRequest
    result = {}
    request = ApprovalRequest(title, ["smu.V 0 V → 2 V"])
    t = threading.Thread(target=lambda: result.setdefault("yes", rt.gate.ask(request)), daemon=True)
    t.start()
    entry = rt.approver.wait_for_pending(timeout=5)
    assert entry is not None
    return t, entry, result, request


def portal_with_roles(tmp_path):
    """The portal of a lab with roles (an owner, an operator; anyone else a trainee), people signing in there."""
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient
    from labharness.accounts import Accounts, LabRoles, OwnerPin
    from labharness.web.app import create_app
    from labharness.web.settings import Settings
    from labharness.web.store import ChatStore
    home = tmp_path / "Kelvin"
    acc = Accounts(home)
    for name, password in PASSWORD.items():
        acc.create(name, password)
    pin = OwnerPin(home)
    pin.set("2468")
    LabRoles(home).set(ROLES, pin, "2468", OWNER, acc)
    rt = web_runtime(tmp_path)
    settings = Settings(home / "settings.json")
    client = TestClient(create_app(rt, settings, ChatStore(home / "chats"), hosts=["testserver"], accounts=acc,
                                   providers={}))
    return client, {"X-Kelvin-Token": settings.access_key}, rt, settings


def sign_in(client, h, name):
    r = client.post("/api/session", headers=h, json={"name": name, "password": PASSWORD[name]})
    assert r.status_code == 200, r.text
    return r.json()


GATE10 = {"gates": [{"drive": "smu.V", "dielectric": "hBN", "thickness_nm": 10, "leak": "smu.I"}]}
GATE20 = {"gates": [{"drive": "smu.V", "dielectric": "hBN", "thickness_nm": 20, "leak": "smu.I"}]}


def test_the_portal_does_what_the_table_says_for_each_role(tmp_path):
    """The matrix's portal column: approve, lock, unlock one's own lock and another's, change a device's protection
    and auto mode, for the owner, an operator and a trainee, each exactly as accounts.MAY says, each refusal naming
    who can (Jordan W004, F015, Q005, Q014; Mei W008; Alex F244). Settings → Account says the role and what it lets
    the person do."""
    from labharness.accounts import may
    client, h, rt, settings = portal_with_roles(tmp_path)
    with client:
        for role, name in (("owner", OWNER), ("operator", OPERATOR), ("trainee", TRAINEE)):
            account = sign_in(client, h, name)   # the session as the portal has it (Settings → Account)
            assert account["role"]["role"] == role, account
            said = account["role"]["said"]
            assert ("Your yes on a card needs an operator (Wei Zhang) or Prof. Adeyemi" in said) == (role == "trainee")
            assert ("Not yours to do: change limits" in said) == (role == "trainee"), said
            # approve
            t, entry, result, request = ask_in_background(rt)
            r = client.post("/api/approvals/" + entry["id"], headers=h, json={"approve": True})
            if may("approve", role) == "confirm":
                assert r.status_code == 403 and r.json()["approver"] and r.json()["approvers"] == [OWNER, OPERATOR]
                assert r.json()["owner"] == "Prof. Adeyemi, the lab's owner"   # its Ask, as the PIN prompt's (Q014)
                r = client.post("/api/approvals/" + entry["id"], headers=h, json={
                    "approve": True, "approver": {"name": OPERATOR, "password": PASSWORD[OPERATOR]}})
            assert r.status_code == 200, r.text
            t.join(5)
            assert result["yes"] and request.note.startswith("approved by %s (portal)" % name)
            # lock and unlock one's own
            assert may("lock", role) == "yes" and may("unlock", role) == "own"
            assert client.post("/api/hands", headers=h, json={"on": True, "page": "tab"}).status_code == 200
            assert client.post("/api/hands", headers=h, json={"on": False, "page": "tab"}).status_code == 200
            # a device's protection: anyone protects; changing it is the table's
            p = client.post("/api/projects", headers=h, json={"name": "G " + role}).json()
            d = client.post("/api/projects/%s/devices" % p["id"], headers=h, json={"name": "D " + role}).json()
            url = "/api/projects/%s/devices/%s" % (p["id"], d["devices"][0]["id"])
            assert client.patch(url, headers=h, json={"protection": GATE10}).status_code == 200
            r = client.patch(url, headers=h, json={"protection": GATE20})
            if may("protect", role) == "no":
                assert r.status_code == 403 and r.json()["role"] == "trainee" and not r.json().get("pin")
                assert "an operator (Wei Zhang) or Prof. Adeyemi, the lab's owner, signs in" in r.json()["error"]
            else:
                assert r.status_code == 403 and r.json()["pin"] and r.json()["owner"] == "Prof. Adeyemi, the lab's owner"
                assert client.patch(url, headers=h, json={"protection": GATE20, "pin": "2468"}).status_code == 200
            # auto mode
            r = client.post("/api/mode", headers=h, json={"mode": "auto"})
            if may("auto", role) == "no":
                assert r.status_code == 403 and r.json()["role"] == "trainee"
            else:
                assert r.status_code == 403 and r.json()["pin"]
                assert client.post("/api/mode", headers=h, json={"mode": "auto", "pin": "2468"}).status_code == 200
                assert client.post("/api/mode", headers=h, json={"mode": "ask"}).status_code == 200
        # another's lock: the PIN, the owner named and who locked it
        sign_in(client, h, TRAINEE)
        assert client.post("/api/hands", headers=h, json={"on": True, "page": "tab"}).status_code == 200
        sign_in(client, h, OPERATOR)
        r = client.post("/api/hands", headers=h, json={"on": False, "page": "tab"})
        assert r.status_code == 403 and r.json()["pin"] and "Jordan Lee, who locked it, unlocks it without the PIN" \
            in r.json()["error"]
        assert client.post("/api/hands", headers=h, json={"on": False, "page": "tab", "pin": "2468"}).status_code == 200


class Page:
    """The MCP approval page over HTTP, with its own sign-in per tab (X-Kelvin-Person)."""

    def __init__(self, rt):
        from labharness.agent.approval import ApprovalServer
        self.server = ApprovalServer(rt, port=0).start()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def __call__(self, path, body=None, person=None):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.server.port, path),
                                     data=json.dumps(body).encode() if body is not None else None)
        req.add_header("X-Kelvin-Token", self.server.token)
        req.add_header("Content-Type", "application/json")
        if person:
            req.add_header("X-Kelvin-Person", person)
        try:
            with self.opener.open(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def sign_in(self, name):
        status, body = self(("/api/signin"), {"name": name, "password": PASSWORD[name]})
        assert status == 200, body
        return body["session"]


@pytest.mark.parametrize("who", ["owner", "operator", "trainee", "nobody"])
def test_the_mcp_approval_page_takes_the_signed_in_persons_own_role(tmp_path, who):
    """The matrix's MCP column (Alex F244, F259, Y070, Y075, Q177, Q187; the owner's decision for 0.3.64): in a lab
    with roles a person signs in on the approval page and answers by their own role, as in the portal: an operator's
    yes takes no owner's PIN; a trainee's, and nobody's, takes an operator's or the owner's password (or the PIN);
    auto mode is an operator's or the owner's with the PIN. The page has no Hands on and no limits: its state says
    nothing of them, and their routes are not there."""
    from labharness.accounts import may
    rt = web_runtime(tmp_path)
    with_roles(tmp_path, rt)
    rt.accounts = None   # as kelvin-mcp wires it (nobody signs in at the runtime): the page brings the accounts
    page = Page(rt)
    try:
        name = {"owner": OWNER, "operator": OPERATOR, "trainee": TRAINEE}.get(who)
        key = page.sign_in(name) if name else None
        status, state = page("/api/state", person=key)
        assert status == 200 and state["roles"] is True
        assert (state["person"] or {}).get("name") == name and (state["person"] or {}).get("role") == (
            who if name else None)
        role = who if name else "trainee"
        t, entry, result, request = ask_in_background(rt)
        status, body = page("/api/answer", {"id": entry["id"], "approve": True}, key)
        if may("approve", role) == "confirm":
            assert status == 403 and body["approver"] and body["approvers"] == [OWNER, OPERATOR]
            assert body["signin"] == (name is None) and not body.get("pin")
            assert "a trainee's yes needs an operator (Wei Zhang) or Prof. Adeyemi" in body["error"]
            status, body = page("/api/answer", {"id": entry["id"], "approve": True, "approver": {
                "name": OPERATOR, "password": PASSWORD[OPERATOR]}}, key)
        assert status == 200, body
        t.join(5)
        assert result["yes"]
        answered = [e for e in rt.gate.log.events() if e["type"] == "answer"][-1]
        assert answered.get("account") == name and answered["channel"] == "approval page"
        assert (answered.get("vouched") or {}).get("account") == (OPERATOR if role == "trainee" else None)
        assert request.note.startswith("approved by %s (approval page)" % (name or "a person"))
        status, body = page("/api/mode", {"mode": "auto"}, key)
        if may("auto", role) == "no":
            assert status == 403 and "not for a trainee" in body["error"] and not body.get("pin")
        else:
            assert status == 403 and body["pin"]
            assert page("/api/mode", {"mode": "auto", "pin": "2468"}, key)[0] == 200 and rt.gate.auto
            other = page.sign_in(TRAINEE)   # another person signs in on another tab: back to asking, as in the portal
            assert not rt.gate.auto and page("/api/state", person=other)[1]["person"]["role"] == "trainee"
        assert page("/api/hands", {"on": False}, key)[0] == 404   # no Hands on here: the portal's own
        if key:
            assert page("/api/signout", {}, key)[0] == 200 and page("/api/state", person=key)[1]["person"] is None
    finally:
        page.server.stop()


def test_alex_drives_the_lab_from_his_own_agent_and_approves_as_an_operator(tmp_path):
    """Alex's journey (F244, F259, Y075): an operator's own agent over MCP asks to switch the source's output on; he
    signs in on the approval page and approves it himself, with no owner's PIN; the record says it was his yes."""
    anyio = pytest.importorskip("anyio")
    from mcp import Client
    from labharness.agent.server import build_server
    rt = web_runtime(tmp_path)
    with_roles(tmp_path, rt)
    rt.accounts = None   # kelvin-mcp's wiring
    page = Page(rt)
    said = {}

    def agent():
        async def main():
            async with Client(build_server(rt)) as client:
                got = await client.call_tool("set_value", {"instrument": "smu", "parameter": "output", "value": True})
                return "\n".join(c.text for c in got.content if getattr(c, "type", "") == "text")
        said["text"] = anyio.run(main)
    try:
        key = page.sign_in(OPERATOR)
        t = threading.Thread(target=agent, daemon=True)
        t.start()
        entry = rt.approver.wait_for_pending(timeout=30)
        assert entry is not None
        status, body = page("/api/answer", {"id": entry["id"], "approve": True, "reason": "my gate sweep"}, key)
        assert status == 200, body
        t.join(30)
        assert rt.lab.read("smu", "output") is True and "declined" not in said["text"], said
        answered = [e for e in rt.gate.log.events() if e["type"] == "answer"][-1]
        assert answered["account"] == OPERATOR and not answered.get("vouched") and answered["reason"] == "my gate sweep"
    finally:
        page.server.stop()


def test_the_mcp_page_sign_in_takes_a_password_and_locks_after_wrong_tries(tmp_path):
    """An account without a password proves nothing (anyone could give its name), and wrong passwords lock the page's
    sign-in for a while, saying how many tries are left."""
    from labharness.agent.approval import ApprovalServer
    rt = with_roles(tmp_path, web_runtime(tmp_path))
    rt.accounts.create("No Password")
    page = Page(rt)
    try:
        status, body = page("/api/signin", {"name": "No Password", "password": ""})
        assert status == 403 and "has no password on this computer" in body["error"]
        status, body = page("/api/signin", {"name": OPERATOR, "password": "wrong"})
        assert status == 403 and body["error"] == "that is not Wei Zhang's password (4 more wrong tries lock it for " \
            "5 minutes)"
        for _ in range(ApprovalServer.TRIES - 1):
            page("/api/signin", {"name": OPERATOR, "password": "wrong"})
        status, body = page("/api/signin", {"name": OPERATOR, "password": PASSWORD[OPERATOR]})
        assert status == 403 and body["error"].startswith("too many wrong passwords")
        assert page("/api/state", person="made-up")[1]["person"] is None   # a key the page never gave: nobody
    finally:
        page.server.stop()


def test_chat_has_no_hand_on_the_table_and_its_words_name_who_does(tmp_path):
    """The matrix's chat column: no tool of Kelvin's AI (over MCP and in the portal's chats) approves, locks, unlocks,
    widens a limit, changes a protection, the mode or the roles; what it is told when the gate refuses names who
    may, where, and what the person signed in may do (a trainee: not at all)."""
    anyio = pytest.importorskip("anyio")
    from mcp import Client
    from labharness.agent.server import build_server
    rt = with_roles(tmp_path, runtime(tmp_path), user=TRAINEE)

    async def main():
        async with Client(build_server(rt)) as client:
            names = [t.name for t in (await client.list_tools()).tools]
            got = await client.call_tool("set_value", {"instrument": "laser", "parameter": "power", "value": 80})
            return names, "\n".join(c.text for c in got.content if getattr(c, "type", "") == "text")
    names, said = anyio.run(main)
    hands = [n for n in names if re.search(r"approv|answer|hands|unlock|limit|protect|mode|role|pin", n)]
    assert not hands, hands
    assert "an operator (Wei Zhang) or Prof. Adeyemi, the lab's owner, changes them with Limits… in Lab → Set up…, " \
        "with the lab owner's PIN" in said and "Jordan Lee, a trainee here, can't, PIN or not" in said, said


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/api/approvals/x", {"approve": True}), ("POST", "/api/hands", {"on": True}),
    ("POST", "/api/hands", {"on": False, "pin": "2468"}), ("POST", "/api/mode", {"mode": "auto", "pin": "2468"}),
    ("PATCH", "/api/projects/p/devices/d", {"protection": {}, "pin": "2468"})])
def test_a_script_has_no_hand_on_the_table(tmp_path, method, path, body):
    """The matrix's script column (a person's own Python, labharness.client): its key answers no card, locks or
    unlocks nothing, turns no mode on and changes no protection, whoever is signed in and whatever PIN it sends."""
    client, h, rt, settings = portal_with_roles(tmp_path)
    with client:
        sign_in(client, h, OWNER)
        r = client.request(method, path, json=body, headers={"X-Kelvin-Client": settings.client_key})
    assert r.status_code == 403 and "not part of the client API" in r.json()["error"], r.text


# ------------------------------------------------------------------ the page's own functions, in node

def node_helpers():
    from test_bughunt3_webui import JS, _between, _node, _scope, needs_node   # noqa: F401
    return JS, _between, _node, _scope


def test_home_says_locked_under_hands_on_the_sample(tmp_path):
    """Jordan F013: Home said "Ready" under the Hands on the sample banner (home.js stateLine never read hands_on)."""
    import shutil
    if not shutil.which("node"):
        pytest.skip("node runs the page's own functions")
    from pathlib import Path
    import labharness   # the page's file, read where it is: the web app (starlette) isn't needed to run its JS
    JS, _between, _node, _scope = node_helpers()
    home = (Path(labharness.__file__).parent / "web" / "static" / "home.js").read_text(encoding="utf-8")
    code = _between(home, "  function stateLine(s) {", "  function renderState(s) {")
    out = _node(tmp_path, _scope(code, {"alarmsOn": "(s) => (s.alarms || []).filter((a) => !a.cleared)",
                                        "sequence": "() => ({ q: { state: 'idle' } })"}, ["stateLine"]) + """
console.log(JSON.stringify([k.stateLine({ hands_on: { by: "human (portal)" } }), k.stateLine({}),
                            k.stateLine({ hands_on: { by: "x" }, pending: [{ id: "r1" }] })]));
""")
    assert out[0] == {"tone": "warn", "words": "Locked: Hands on the sample"}
    assert out[1]["words"] == "Ready" and out[2]["words"] == "Approval waiting"   # a card still comes first


def test_an_instrument_at_safe_says_so_on_its_row_and_its_detector_reading_as_noise(tmp_path):
    """Jordan W006, F030, Q021: the laser's row showed a detected power of 268 nW, then -650 nW, as its headline with
    no off or safe marker (its state only in the tooltip), and a negative optical power without comment. The row says
    what holds it at safe (runtime._at_safe_said) and the reading what it is; and the label stays at every poll (the
    in-place write dropped it)."""
    import shutil
    rt = runtime(tmp_path)
    rt.lab_status()   # the panel's values, as a look reads them
    rows = {i["name"]: i for i in rt.instruments()}
    laser, smu = rows["laser"], rows["smu"]
    assert laser["state"] == "safe" and laser["at_safe"] == "Emission off, Shutter closed", laser["at_safe"]
    assert smu["at_safe"] == "Output off" and rows["tc"]["at_safe"] == ""   # a cryostat's sensors apply nothing
    head = laser["readings"][0]
    assert head["name"] == "P_detected" and ("not an output" in head["note"] or head["note"].startswith(
        "below 0: a power can't be negative")), head
    assert rt._reading_note(rt.lab.instruments["laser"].card.params["P_detected"], -6.5e-4, "Emission off") \
        .startswith("below 0: a power can't be negative, so this is the detector's offset or noise")
    assert rt.gate.set("laser", "emission", True).ok   # on: nothing says at safe, nor noise
    rt.lab_status()
    rows = {i["name"]: i for i in rt.instruments()}
    assert rows["laser"]["at_safe"] == "" and not rows["laser"]["readings"][0].get("note")
    if not shutil.which("node"):
        return
    JS, _between, _node, _scope = node_helpers()
    from test_ux2_portal import MORE_DOM
    code = _between(JS, "  function splitValue(text) {", "  function kv(item) {") + _between(
        JS, "  function instHead(inst) {", "  // everything else a row draws")
    out = _node(tmp_path, MORE_DOM + _scope(code, {"h": "h"}, ["instHead", "headKids", "kidsText"]) + """
const inst = { name: "laser", model: "Virtual CW Laser", state: "safe", enabled: true, headline: "P_detected",
  at_safe: "Emission off, Shutter closed", readings: [{ name: "P_detected", label: "Detected power",
  value: "-650.1 nW", note: "below 0: a power can't be negative, so this is the detector's offset or noise" }] };
const kids = k.headKids(inst);
console.log(JSON.stringify({ text: k.kidsText(kids), tip: k.instHead(inst).tip,
  classes: kids.filter((x) => typeof x !== "string").map((x) => x.className) }));
""")
    assert out["text"] == "Emission off, Shutter closedDetected power -650.1nW", out
    assert "tag-safe" in " ".join(out["classes"]) and "noise" in out["classes"]
    assert "at safe: Emission off, Shutter closed" in out["tip"] and "offset or noise" in out["tip"]
    # the poll's in-place write puts the same parts back, never the value alone
    draw = _between(JS, "  function renderInstruments(", "  // a press on the instrument list holds")
    assert "line.replaceChildren(...kids)" in draw and "headKids(inst)" in draw


def test_the_pin_and_approver_prompts_open_with_a_capital_and_ask_the_owner(tmp_path):
    """Jordan Q003, Q014, Q002: the PIN prompt showed the server's "this needs the lab owner's PIN" raw; the
    trainee-approval prompt was a bare name and password with no way to ask; a Run the lock refused had no Ask."""
    JS, _between, _node, _scope = node_helpers()
    pin = _between(JS, "  function askPin(why, label, owner) {", "  // With the lab's roles")
    approver = _between(JS, "  function askApprover(why, names, pinSet, owner, changed, request) {",
                        "  async function ownerPinState()")
    assert 'h("p", {}, sentence(why))' in pin and "askOwnerButton(owner, why)" in pin
    assert 'h("p", {}, sentence(why))' in approver and "askOwnerButton(owner, why)" in approver
    assert "data.owner" in _between(JS, "  async function api(path, opts = {}) {", "  async function answerLater(")
    assert "refusedAsk($(\"ed-msg\"), bad && text)" in JS and "refusedAsk($(\"scans-msg\"), bad && text)" in JS


def test_the_mcp_page_script_parses_and_offers_a_sign_in():
    """The approval page's own script, with its sign-in, parses (a syntax error there leaves every card unanswerable)."""
    import shutil
    import subprocess
    from pathlib import Path
    import labharness
    ui = (Path(labharness.__file__).parent / "agent" / "ui.html").read_text(encoding="utf-8")
    assert 'id="signin"' in ui and "X-Kelvin-Person" in ui and "data.approver" in ui
    node = shutil.which("node")
    if not node:
        return
    script = ui[ui.index("<script>") + len("<script>"):ui.index("</script>")]
    run = subprocess.run([node, "--check", "-"], input=script, capture_output=True, text=True, encoding="utf-8",
                         timeout=60)
    assert run.returncode == 0, run.stderr


# ------------------------------------------------------------------ one finding, one test

def test_jordan_wrong_pin_says_the_tries_left(tmp_path):
    """Prof. Adeyemi Q066: a wrong PIN said nothing of the tries left before the five-minute lock."""
    rt = with_roles(tmp_path, runtime(tmp_path), user=OPERATOR)
    rt.hands_on("human (portal)")
    rt.user = TRAINEE
    with pytest.raises(PermissionError) as e:
        rt.hands_off("human (portal)", pin="1111")
    assert "that is not the lab owner's PIN (Prof. Adeyemi, the lab's owner, has it; 4 more wrong tries lock it " \
        "for 5 minutes)" in str(e.value)


def test_jordan_account_says_my_role_and_what_it_means(tmp_path):
    """Jordan F015, Q005: Settings → Account showed only "Jordan Patel · password set"."""
    rt = with_roles(tmp_path, runtime(tmp_path), user=TRAINEE)
    view = rt.role_view()
    assert view["role"] == "trainee"
    assert "You say yes to a card" not in view["said"] and "You lock Hands on the sample" in view["said"]
    assert "Your yes on a card needs an operator (Wei Zhang) or Prof. Adeyemi, the lab's owner, to confirm it" \
        in view["said"]
    assert "Not yours to do: change limits, change a device's protection, change the lab config, turn on auto mode, " \
        "open the Terminal, change the roles (an operator (Wei Zhang) or Prof. Adeyemi, the lab's owner, does it)" \
        in view["said"], view["said"]
    rt.user = OPERATOR
    said = rt.role_view()["said"]
    assert "You say yes to a card" in said and "With the lab owner's PIN (ask Prof. Adeyemi, the lab's owner): " \
        "change limits" in said and "Not yours to do: change the roles (the lab owner's)" in said
    rt.roles = None
    assert rt.role_view() is None
    from pathlib import Path
    from labharness.web import app as webapp
    js = (Path(webapp.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
    assert '"Your role in this lab: " + a.role.role' in js


def test_jordan_scan_editor_says_before_run_who_must_say_yes(tmp_path):
    """Jordan Q013: the scan editor's check said nothing of whether Run would ask a card, nor who confirms a trainee's
    yes; the trainee met it only at Run."""
    from test_scan_editor import SWEEP
    rt = with_roles(tmp_path, runtime(tmp_path), user=OPERATOR)
    assert "done" in rt.run(SWEEP)
    (entry,) = rt.library_view()["scans"]
    parts = rt.scan_parts(entry["id"])["parts"]
    rt.lab.instruments["smu"].write("output", False)
    rt.lab.instruments["smu"].write("V", 0.0)
    asks = rt.scan_check(parts)["asks"]
    assert asks.startswith("Run asks a person's yes on a card first: it drives ") and "smu.V" in asks
    assert "trainee" not in asks
    rt.user = TRAINEE
    asks = rt.scan_check(parts)["asks"]
    assert asks.endswith("; Jordan Lee is a trainee here, so an operator (Wei Zhang) or Prof. Adeyemi, the lab's "
                         "owner, confirms that yes at the card"), asks
    assert rt.run_asks_said({}) == ""


def test_mei_device_limit_refusal_names_who_changes_the_protection(tmp_path):
    """Mei F038, F049, Q022, Q034: "refused: smu.V 9 V is outside device MC-G1 graphene/hBN limits [-7.5, 7.5] V
    (the protection a person set for the mounted device)" said nothing of who could change it, or how."""
    rt = with_roles(tmp_path, runtime(tmp_path), user="Mei Chen")
    protected(rt)
    r = rt.gate.set("smu", "V", 3)
    assert "(the protection a person set for the mounted device; an operator (Wei Zhang) or Prof. Adeyemi, the " \
        "lab's owner, changes it with Change… beside the device's protection, under Sample in the Lab panel, with " \
        "the lab owner's PIN (ask Prof. Adeyemi, the lab's owner); Mei Chen, a trainee here, can't, PIN or not)" \
        in r.message, r.message


def test_mei_lab_status_never_says_a_protection_cant_be_changed(tmp_path):
    """Mei W008, F050: lab_status said the protection "can't be changed or passed"; safety.md says an operator or the
    owner changes it with the PIN. True only of Kelvin's AI: said so."""
    rt = with_roles(tmp_path, runtime(tmp_path), user=OPERATOR)
    protected(rt)
    line = next(x for x in rt.lab_status().splitlines() if x.startswith("mounted device"))
    assert "can't be changed" not in line and "nothing passes it, and Kelvin's AI can't change it; an operator " \
        "(Wei Zhang) or Prof. Adeyemi, the lab's owner, changes it with Change…" in line, line
    text = (__import__("pathlib").Path(__file__).resolve().parents[1] / "docs" / "safety.md").read_text(encoding="utf-8")
    assert "lifting or changing a device's protection" in text


def test_sam_hands_on_holds_the_field_a_ramp_down_asks(tmp_path):
    """Sam F191, Y056, Q138: under Hands on the sample the AI ramped the magnet 2.2 T → 1 T, unasked, "toward safe",
    though Hands on's own reply said field is kept as it is; dB/dt induces voltages in the leads under the hands. A
    field's or a temperature's move asks a person, toward safe too; no plan, auto mode or envelope stands in; a Stop's,
    a trip's and Bring to safe's own moves to safe still go."""
    rt = runtime(tmp_path, answers=[True, True, True, True, False, True])
    assert rt.gate.set("magnet", "B", 0.5).ok
    assert rt.gate.set("tc", "heater_range", "low").ok and rt.gate.set("tc", "setpoint", 5).ok
    rt.hands_on("human (portal)")
    asked = len(rt.approver.requests)
    r = rt.gate.set("magnet", "B", 0.2)   # toward safe: asks, and the yes moves it
    assert r.ok and "approved under Hands on the sample" in r.message, r.message
    r = rt.gate.set("tc", "setpoint", 2)  # toward safe: declined, it stays
    assert not r.ok and r.action == "declined" and "tc.setpoint stays" in r.message, r.message
    titles = [q.title for q in rt.approver.requests][asked:]
    assert titles == ["Move magnet.B while hands are on the sample?", "Move tc.setpoint while hands are on the "
                                                                      "sample?"], titles
    assert "a changing field induces voltages in the leads" in " ".join(rt.approver.requests[asked].items)
    assert not rt.gate.set("smu", "V", 0.5).ok   # away from safe: refused as ever
    rt.gate.auto = True
    r = rt.gate.set("magnet", "B", 0.1)   # auto mode doesn't give this yes: a person's (the next scripted answer)
    assert r.ok and "approved under Hands on the sample" in r.message
    rt.gate.auto = False
    lines = rt.bring_to_safe("human (portal)")   # a person's Bring to safe: its own press is the approval
    assert rt.lab.read("magnet", "B") == 0 or any("magnet.B" in x for x in lines)


def test_sam_base_temperature_under_the_heater_reads_as_held_not_as_a_warm_up(tmp_path):
    """Sam F207: "AFTER THE STOP … still on: tc.heater_range high, tc.setpoint 1.6 K (T_sample 1.6 K)" read as a
    hazard. With its heater on, a set point at or below the sample's temperature is still away (Kelvin can't tell base
    from a temperature held above it), but says it holds the sample there, warming it no further."""
    rt = runtime(tmp_path)
    assert rt.gate.set("tc", "heater_range", "high").ok
    t = rt.lab.read("tc", "T_sample")
    assert rt.gate.set("tc", "setpoint", round(t, 3)).ok
    status = rt.lab_status()
    first = status.splitlines()[1]
    assert "tc.setpoint" in first and "it holds the sample there, warming it no further" in first, first
    assert "tc.heater_range" in first   # the heater, on, still said as on
    # a warm-up, read while it warms (waited for, it has arrived and is held there): never said as held
    assert rt.gate.set("tc", "setpoint", 3, wait=False).ok
    assert "warming it no further" not in rt.lab_status().splitlines()[1]


def test_tomas_a_stops_notice_leaves_what_a_later_run_takes_over(tmp_path):
    """Tomás F069: after the queue had finished at 2 K, lab_status still said "AFTER THE STOP at 02:44 … still on:
    tc.heater_range low, tc.setpoint 2 K", the queue's own state, hours after the Stop."""
    rt = runtime(tmp_path)
    assert rt.gate.set("tc", "heater_range", "low").ok and rt.gate.set("tc", "setpoint", 2).ok
    assert rt.gate.set("smu", "output", True).ok and rt.gate.set("smu", "V", 0.25).ok
    rt.incident = {"kind": "stop", "at": "2026-12-24T02:44:00", "by": "human (portal)", "outputs": [],
                   "on": ["smu.output on", "smu.V 250 mV", "tc.heater_range low", "tc.setpoint 2 K"], "away": [],
                   "runs": [], "queue": [], "alarms": [], "watches": {}, "unattended": False, "safe": []}
    rt._stop_notice_after({"tc"})   # a run on the cryostat: its heater and set point are that run's now
    assert rt.incident["on"] == ["smu.output on", "smu.V 250 mV"]
    rt._stop_notice_after({"smu"})
    assert rt.incident is None and "AFTER THE STOP" not in rt.lab_status()
    text = (__import__("pathlib").Path(__file__).resolve().parents[1] / "docs" / "safety.md").read_text(encoding="utf-8")
    assert "A run that starts after the Stop takes over what the card listed" in text


def test_a_run_after_a_stop_takes_over_its_instruments_from_the_notice(tmp_path):
    """Tomás F069, through a real run: the run's start (engine progress, holding its instruments) ends the notice's
    entries on what it uses, and only those."""
    rt = runtime(tmp_path)
    rt.incident = {"kind": "stop", "at": "2026-12-24T02:44:00", "by": "human (portal)", "outputs": [],
                   "on": ["laser.emission on", "tc.setpoint 2 K"], "away": [], "runs": [], "queue": [], "alarms": [],
                   "watches": {}, "unattended": False, "safe": []}
    said = rt.run("plan: cool\nsetup: {tc.heater_range: low}\nsweep: {tc.setpoint: [2]}\nmeasure: [tc.T_sample]\n")
    assert "done" in said, said
    assert rt.incident is not None and rt.incident["on"] == ["laser.emission on"], rt.incident


def test_ngozi_watches_say_the_runs_a_lab_watch_stops_and_who_changes_it(tmp_path):
    """Ngozi F222, Q161: "w1 [lab, ok] tc.T_sample above 20 K for 10s -> laser.emission off" said nothing of the runs
    it stops (its stop_run), nor who may change it."""
    rt = with_roles(tmp_path, runtime(tmp_path), user=OPERATOR)
    rt.start_watching()
    try:
        text = rt.watches_text()
    finally:
        rt.stop_watching()
    lab = [x for x in text.splitlines() if "[lab, " in x]
    assert lab and all("; stops " in x for x in lab), text
    assert "lab watches are the lab config's (its stop_run says which runs each stops): an operator (Wei Zhang) or " \
        "Prof. Adeyemi, the lab's owner, changes them in Lab → Set up… (the lab config), with the lab owner's PIN" in text


def test_jordan_data_folder_counts_the_reports_in_their_folders(tmp_path):
    """Jordan Y004: the data folder said "0 reports" beside reports in custom/ and each project's folder."""
    rt = runtime(tmp_path)
    for name in ("custom/today.pdf", "Graphene/devices/D3.pdf", "queues/night.pptx", "week.pdf", "notes.txt"):
        path = rt.data_dir / "reports" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"%PDF-")
    assert rt.data_summary()["reports"] == 4
