"""Kelvin 0.3.64, stream portal (round 7): the scan editor's step as the plan runs it, the activity's count of what
a sweep set, the lock's Unlock… where it is, the first page's chips with no model, and roles that let people work:
the owner hands auto mode to operators once, pre-approves a saved procedure for trainees, and a trainee asks the
owner to confirm a waiting card from the owner's own portal. Every gate refusal stays.

Scenario tests reproduce the personas' calls (Jordan W003/W004/W005/W007, F096; Dr. Larsen F010/F076; Alex F069;
Tomás F149/F336); the truth corpus is a role matrix through the web API and a battery of scan steps with known
truth."""
import json
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from simlab import build_virtual_lab
from labharness import provenance
from labharness.accounts import Accounts, LabRoles, OwnerPin, may
from labharness.agent.approval import WebApprover
from labharness.agent.runtime import LabRuntime

pytest.importorskip("starlette")
from starlette.testclient import TestClient  # noqa: E402

from labharness.web.app import create_app  # noqa: E402
from labharness.web.settings import Settings  # noqa: E402
from labharness.web.store import ChatStore  # noqa: E402

STATIC = Path(__file__).resolve().parents[1] / "src" / "labharness" / "web" / "static"
JS = (STATIC / "app.js").read_text(encoding="utf-8")
CSS = (STATIC / "app.css").read_text(encoding="utf-8")
PAGE = (STATIC / "index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")

SOP = """procedure: phys401-RvsT
description: The class's R(T) step.
steps:
  - name: sweep
    by: kelvin
    plan: |
      plan: phys401_iv
      sweep: {smu.V: {from: 0, to: 0.3, step: 0.1}}
      measure: [smu.I]
"""


def _between(src, start, end):
    i = src.index(start)
    return src[i:src.index(end, i)]


def _node(tmp_path, script):
    path = tmp_path / "page.js"
    path.write_text("(async () => {\n" + script + "\n})().catch((e) => { console.error(e); process.exit(1); });\n",
                    encoding="utf-8")
    run = subprocess.run([NODE, "--max-old-space-size=64", str(path)], capture_output=True, text=True,
                         encoding="utf-8", timeout=60)
    assert run.returncode == 0, run.stderr[-3000:]
    return json.loads(run.stdout.strip().splitlines()[-1])


# ------------------------------------------------------------------------------------- the scan editor's step

STEP_CODE = _between(JS, "  const edNum = (v) =>", "  function loopCount(loop) {")

# (from, to, points, log, the setting's unit, the step shown): (to - from) / (points - 1) in the setting's unit, as
# plans.py runs it (with_units), or a log sweep's factor from one point to the next
STEPS = [
    (10, "1 kHz", 25, False, "Hz", "41.25 Hz"),             # W004: Jordan's sweep; it read 0.375 kHz
    (10, "1 kHz", 25, False, "", "0.375 kHz"),              # a plan's own variable: its plain 10 is in kHz too
    ("10 Hz", "1 kHz", 25, False, "Hz", "41.25 Hz"),
    (0, "1 V", 11, False, "V", "0.1 V"),
    (0, 2, 21, False, "V", "0.1 V"),
    (0, 2, 21, False, "", 0.1),                             # no unit anywhere: a plain number
    ("0 mV", "1 V", 5, False, "", "250 mV"),                # it read nothing
    ("0 mV", "1 V", 5, False, "V", "0.25 V"),
    (-1, 1, 5, False, "T", "0.5 T"),
    ("-2 ps", "250 fs", 10, False, "", "0.25 ps"),          # a variable of the plan's own, in its first unit
    (1, "10 kHz", 5, True, "Hz", "×10"),                    # 1 Hz to 10 kHz, log: ×10 a point
    (10, "1 kHz", 3, True, "Hz", "×10"),
    (1, 100, 3, True, "", "×10"),
    (0, 100, 3, True, "", None),                            # a log sweep can't start at 0: no factor
    (0, "1 kg", 3, False, "V", None),                       # another kind of unit: nothing, not a wrong number
    (0, 1, 1, False, "V", None),                            # one point has no step
    (-60, -10, 6, False, "dBm", "10 dB"),                   # two levels in dBm are 10 dB apart, not 10 dBm
    ("-20 dBV", 0, 3, False, "dBV", "10 dB"),
]


@needs_node
@pytest.mark.parametrize("a,b,n,log,unit,shown", STEPS)
def test_the_step_shown_is_the_step_the_plan_takes(tmp_path, a, b, n, log, unit, shown):
    out = _node(tmp_path, "const ED = { unitOf: new Map([['x.f', %s]]) };\n%s\nconsole.log(JSON.stringify("
                          "{ s: rangeStep({ key: 'x.f', from: %s, to: %s, points: %d, log: %s }) }));"
                % (json.dumps(unit), STEP_CODE, json.dumps(a), json.dumps(b), n, json.dumps(log)))
    assert out["s"] == shown, (a, b, n, log, unit, out)


@needs_node
def test_jordans_sweep_counts_the_points_the_plan_makes(tmp_path):
    """W004's other half: a step typed in another prefix counts the points plans.py makes (10 to 1 kHz by 41.25 Hz:
    25), never 10 taken as kHz."""
    out = _node(tmp_path, "const ED = { unitOf: new Map() };\n%s\nconsole.log(JSON.stringify({"
                          "a: rangeCount(10, '1 kHz', '41.25 Hz', 'Hz'), b: rangeCount(10, '1 kHz', 41.25, 'Hz'),"
                          "c: rangeCount(0, '1 V', '1 mV') }));" % STEP_CODE)
    assert out == {"a": 25, "b": 25, "c": 1001}


def test_the_plan_box_keeps_its_height_while_fields_below_are_typed_in():
    """F096: the plan text above the form grew and shrank as Jordan typed, moving his next click onto a label."""
    rule = re.search(r"\.ed-plan pre\[data-region\] \{([^}]*)\}", CSS).group(1)
    assert "height: 10.5em" in rule and "overflow: auto" in rule
    assert '<pre id="ed-plan-text" data-region="plan-text"></pre>' in PAGE
    base = re.search(r"\.ed-plan pre \{([^}]*)\}", CSS.split("/* Plan text: a disclosure")[1]).group(1)
    assert "max-height: none" not in base and "overflow:" not in base


def test_new_scan_and_edit_are_told_apart():
    assert '"Edit scan" : "New scan"' in JS


def test_the_scan_shows_past_runs_beside_the_editor():
    """F098, F095: 'There is no obvious run history in the Runs > Scan view.' The Scan lists the latest runs, each
    opening as a run opens, all of them in Analysis; refreshed as the Scan shows and as a run ends."""
    assert 'id="scan-history"' in PAGE and 'id="scan-history-list"' in PAGE and 'id="scan-history-all"' in PAGE
    i = PAGE.index('id="scan-view"')
    assert i < PAGE.index('id="scan-history"') < PAGE.index('id="seq-view"')
    code = _between(JS, "  async function scanHistory() {", "\n  }\n")
    assert '"/api/runs?limit=6' in code and "openRun(r.run_id, r.plan)" in code and "anRunLabel(r)" in code
    assert "else scanHistory();" in _between(JS, "  function showView(view) {", "\n  }\n")
    assert "if (HIST.live && !live) scanHistory();" in JS
    assert '$("scan-history-all").addEventListener("click", openRunList)' in JS
    rule = re.search(r"\.scan-history \{([^}]*)\}", CSS).group(1)
    assert "max-height" in rule and "overflow: auto" in rule and "flex: none" in rule


def test_a_waiting_card_never_puts_away_the_pane_being_worked_in():
    """F260: 'approval cards take over the Lab panel and close the Runs pane I was working in.' Where the Lab panel
    doesn't fit beside the panes open, a one-line toast opens it instead."""
    code = _between(JS, "      // a request no conversation shows:", '    part("the approval mode"')
    assert 'openPanes().some((id) => id !== "labpanel") && !fitsBeside("labpanel")' in code
    assert 'toast("A card waits for your yes in the Lab panel ›", () => paneShow("labpanel"))' in code
    assert 'else if (fresh) Kelvin.paneShow("labpanel")' in code


# ------------------------------------------------------------------------------------- the activity's count

def test_a_25_point_sweep_is_said_as_the_values_it_set(tmp_path):
    """W007: 'lockin Frequency 17.777 Hz → 10 Hz → 1 kHz in 25 steps' of a 25-point sweep read as a wrong count."""
    values = [10 + (1000 - 10) * i / 24 for i in range(25)]
    group, before = [], 17.777
    for v in values:
        group.append({"action": "set", "target": "lockin.frequency", "before": before, "value": v,
                      "message": "lockin.frequency %s Hz → %s Hz (plan approval)" % (before, v)})
        before = v
    line = provenance._steps_line(group)
    assert "steps" not in line and ", 25 values" in line, line


# ------------------------------------------------------------------------------------- the lock, where it unlocks

def test_the_lock_points_to_the_real_unlock(tmp_path):
    """W003/W005: 'Jordan Patel, who locked it, unlocks it in the Lab panel', a panel that only says Locked."""
    rt = runtime_with_roles(tmp_path)
    rt.owner.set("2468")
    rt.roles.set({"Ada": "owner", "Cy": "trainee"}, rt.owner, "2468", "Ada", rt.accounts)
    rt.user = "Cy"
    try:
        lines = rt.hands_on("human (portal)")
        said = " ".join(lines) + " " + rt.unlock_said() + " " + (rt.unlock_refusal("human (portal)") or "")
        assert "Lab panel" not in said and "Unlock… under the portal's top bar" in rt.unlock_said(), said
        assert "Cy, who locked it, unlocks it with Unlock…" in rt.unlock_said()
    finally:
        rt.close_instruments(5)
    assert '<button id="hands-done" class="btn small primary" type="button">Unlock…</button>' in PAGE


# ------------------------------------------------------------------------------------- the first page with no model

def test_every_first_page_chip_does_something_visible_with_no_model():
    """Jordan: with no model, Plan an experiment did nothing. Each chip has the portal's own answer while no model is
    set: a pane, Help or a new scan with what the chat needs in one line."""
    table = _between(JS, "  const SUGGESTIONS = [", "  function renderSuggestions(role) {")
    rows = re.findall(r'\["([^"]+)", "[^"]+",?\s*(\(\) =>[^\]]*)?\]', table)
    assert [r[0] for r in rows] == ["Check the lab", "Set up my instruments", "Plan an experiment", "Look at my data",
                                    "What may I do here?"], rows
    assert all(r[1] for r in rows), rows
    plan = next(r[1] for r in rows if r[0] == "Plan an experiment")
    assert "openEditor()" in plan and "toast(" in plan
    said = re.search(r'toast\("([^"]+)"\)', plan).group(1)
    assert "\n" not in said and said.count(". ") == 0
    assert "here && !$(\"model\").value ? here() : sendMessage(text)" in JS


@needs_node
def test_help_renders_its_markdown_links(tmp_path):
    """F038: Help showed '[A first gate sweep with a lock-in](#a-first-gate-sweep-with-a-lock-in)' raw."""
    code = _between(JS, "  const esc = (s) =>", "\n") + "\n"
    inline = _between(JS, "  function inline(", "  const LIST = ")
    out = _node(tmp_path, code + inline + "\nconsole.log(JSON.stringify({ a: inline('Follow [A first gate sweep with a "
                "lock-in](#a-first-gate-sweep-with-a-lock-in) and ([who may unlock](safety.md#the-lab-owners-pin))') "
                "}));")
    assert '<a href="#" class="doc-link" data-help="#a-first-gate-sweep-with-a-lock-in">' in out["a"]
    assert 'data-help="safety.md#the-lab-owners-pin">who may unlock</a>' in out["a"] and "](" not in out["a"]


# ------------------------------------------------------------------------------------- roles: the table

def test_only_an_operator_takes_what_the_owner_handed_on():
    assert may("auto", "operator") == "pin" and may("auto", "operator", {"auto": {}}) == "yes"
    assert may("auto", "trainee", {"auto": {}}) == "no"                 # never a trainee's
    assert may("auto", "owner", {"auto": {}}) == "pin"                  # the owner keeps the PIN
    assert may("widen", "operator", {"auto": {}}) == "pin"              # only what was handed on
    assert may("auto", None, {"auto": {}}) == "pin"                     # no roles: as before


def accounts_with_roles(home):
    acc = Accounts(home)
    for name in ("Ada", "Ben", "Cy"):
        acc.create(name, name.lower() + "-pass")
    return acc, OwnerPin(home), LabRoles(home)


def runtime_with_roles(tmp_path):
    rt = LabRuntime(build_virtual_lab(seed=1), WebApprover(timeout=20), tmp_path / "data")
    acc, pin, roles = accounts_with_roles(tmp_path / "Kelvin")
    rt.owner, rt.roles, rt.accounts = pin, roles, acc
    return rt


def test_handing_on_and_pre_approving_take_the_owner_signed_in_with_the_pin(tmp_path):
    acc, pin, roles = accounts_with_roles(tmp_path)
    pin.set("2468")
    with pytest.raises(ValueError, match="roles first"):
        roles.delegate("auto", True, pin, "2468", "Ada")
    roles.set({"Ada": "owner", "Ben": "operator"}, pin, "2468", "Ada", acc)
    with pytest.raises(PermissionError, match="PIN"):
        roles.delegate("auto", True, pin, None, "Ada")
    with pytest.raises(PermissionError, match="only the lab's owner"):
        roles.delegate("auto", True, pin, "2468", "Ben")                # an operator with the PIN: no
    with pytest.raises(ValueError, match="hand to operators is auto"):
        roles.delegate("widen", True, pin, "2468", "Ada")               # limits are never handed on
    roles.delegate("auto", True, pin, "2468", "Ada")
    assert roles.delegated()["auto"]["by"] == "Ada"
    with pytest.raises(PermissionError, match="only the lab's owner"):
        roles.preapprove("x", 1, "text", pin, "2468", "Cy")
    roles.preapprove("x", 1, "text", pin, "2468", "Ada")
    assert roles.sop_preapproved("x", 1, "text") and not roles.sop_preapproved("x", 1, "text edited")
    assert not roles.sop_preapproved("x", 2, "text")                    # another version: not pre-approved
    roles.set({}, pin, "2468", "Ada", acc)                              # roles off: nothing handed on stands
    assert roles.delegated() == {} and roles.sops() == {}


# ------------------------------------------------------------------------------------- roles through the web API

@pytest.fixture
def portal(tmp_path):
    home = tmp_path / "Kelvin"
    acc = Accounts(home)
    for name in ("Ada", "Ben", "Cy"):
        acc.create(name, name.lower() + "-pass")
    runtime = LabRuntime(build_virtual_lab(seed=1), WebApprover(timeout=30), home / "lab")
    settings = Settings(home / "settings.json")
    app = create_app(runtime, settings, ChatStore(home / "lab" / "chats", create=False), hosts=["testserver"],
                     accounts=acc, providers={})
    client = TestClient(app)
    h = {"X-Kelvin-Token": settings.access_key}
    with client:
        sign_in(client, h, "Ada")
        assert client.post("/api/owner-pin", headers=h, json={"pin": "2468"}).status_code == 200
        r = client.post("/api/roles", headers=h, json={"roles": {"Ada": "owner", "Ben": "operator", "Cy": "trainee"},
                                                       "pin": "2468"})
        assert r.status_code == 200, r.text
        runtime._procedures().save(SOP, "human (portal)", "Ada")
        yield client, h, runtime
    runtime.close_instruments(5)


def sign_in(client, h, name):
    r = client.post("/api/session", headers=h, json={"name": name, "password": name.lower() + "-pass"})
    assert r.status_code == 200, r.text


def run_step(runtime, changes=None):
    """run_procedure_step in the background, as the chat's tool runs it; its card, once it waits."""
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", runtime.run_procedure_step(
        "phys401-RvsT", "sweep", changes)), daemon=True)
    t.start()
    entry = runtime.approver.wait_for_pending(timeout=20)
    assert entry is not None and "procedure phys401-RvsT" in entry["title"], (entry, out)
    return t, entry, out


@pytest.mark.parametrize("role", ["trainee", "operator", "owner"])
@pytest.mark.parametrize("delegated", [False, True])
@pytest.mark.parametrize("changed", [False, True])
def test_the_role_matrix(portal, role, delegated, changed):
    """Each role, with and without the owner's hand-over (auto mode to operators, the SOP pre-approved for
    trainees), on a procedure step as written and changed: who may turn auto mode on without the PIN, and whose own
    yes runs the step. What the gate refused before is still refused."""
    client, h, runtime = portal
    if delegated:
        r = client.post("/api/roles/delegate", headers=h, json={"what": "auto", "on": True, "pin": "2468"})
        assert r.status_code == 200 and r.json()["delegated"]["auto"]["by"] == "Ada", r.text
        r = client.post("/api/roles/sop", headers=h, json={"procedure": "phys401-RvsT", "pin": "2468"})
        assert r.status_code == 200 and r.json()["sops"]["phys401-RvsT"]["version"] == 1, r.text
    who = {"trainee": "Cy", "operator": "Ben", "owner": "Ada"}[role]
    sign_in(client, h, who)
    # auto mode without the PIN: an operator the owner handed it to, and nobody else
    r = client.post("/api/mode", headers=h, json={"mode": "auto"})
    assert (r.status_code == 200) == (role == "operator" and delegated), (role, delegated, r.text)
    if role == "trainee":
        assert r.status_code == 403 and r.json().get("role") == "trainee"
    elif r.status_code == 403:
        assert "PIN" in r.json()["error"]
    client.post("/api/mode", headers=h, json={"mode": "ask"})
    assert not runtime.gate.auto
    # the procedure's step: the person's own yes
    t, entry, out = run_step(runtime, {"sweep.smu.V.to": 0.2} if changed else None)
    r = client.post("/api/approvals/" + entry["id"], headers=h, json={"approve": True})
    alone = role != "trainee" or (delegated and not changed)
    assert (r.status_code == 200) == alone, (role, delegated, changed, r.text)
    if not alone:
        body = r.json()
        assert body["approver"] and body["approvers"] == ["Ada", "Ben"]
        if changed:   # first in the operator's confirm, and on the card
            assert body["changed"] == "The trainee changed: sweep.smu.V.to: 0.3 → 0.2", body
            card = next(p for p in client.get("/api/state", headers=h).json()["pending"] if p["id"] == entry["id"])
            assert card["changed"] == body["changed"]
        else:
            assert body["changed"] == ""
        r = client.post("/api/approvals/" + entry["id"], headers=h,
                        json={"approve": True, "approver": {"name": "Ben", "password": "ben-pass"}})
        assert r.status_code == 200, r.text
    t.join(30)
    assert "procedure phys401-RvsT v1" in out["r"] and "declined" not in out["r"], out
    answer = [e for e in runtime.gate.log.events() if e["type"] == "answer"][-1]
    if role == "trainee":
        assert answer["vouched"] == ({"sop": "phys401-RvsT v1", "by": "Ada"} if alone else
                                     {"account": "Ben", "role": "operator"})
    else:
        assert not answer.get("vouched")


def test_auto_mode_handed_to_an_operator_is_still_bounded_by_the_gate(portal):
    """Tomás, Alex: an operator turns auto mode on without the PIN once the owner allowed it; the limits still refuse,
    and a move past auto mode's ranges still asks a person."""
    client, h, runtime = portal
    client.post("/api/roles/delegate", headers=h, json={"what": "auto", "on": True, "pin": "2468"})
    sign_in(client, h, "Ben")
    assert client.post("/api/mode", headers=h, json={"mode": "auto"}).status_code == 200 and runtime.gate.auto
    assert "as Ada lets operators" in runtime.auto_words()
    said = runtime.set("smu", "V", 100)                                 # past the lab's ±15 V limit
    assert "refused" in said and runtime.lab.read("smu", "V") == 0, said
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", runtime.set("smu", "V", 12)), daemon=True)
    t.start()                                                           # 80 % of the way: past auto's 25 %
    entry = runtime.approver.wait_for_pending(timeout=20)
    assert entry is not None and "smu" in entry["title"] + " ".join(entry["items"])
    assert client.post("/api/approvals/" + entry["id"], headers=h, json={"approve": False}).status_code == 200
    t.join(20)
    assert runtime.lab.read("smu", "V") == 0
    # taken back: auto mode turned on by the hand-over goes off, and the operator needs the PIN again
    sign_in(client, h, "Ada")
    r = client.post("/api/roles/delegate", headers=h, json={"what": "auto", "on": False, "pin": "2468"})
    assert r.status_code == 200 and r.json()["delegated"] == {} and not runtime.gate.auto
    sign_in(client, h, "Ben")
    r = client.post("/api/mode", headers=h, json={"mode": "auto"})
    assert r.status_code == 403 and "PIN" in r.json()["error"] and not runtime.gate.auto


def test_a_trainee_asks_the_owner_to_confirm_a_waiting_card(portal):
    """Jordan: 'A way to call the PI to a waiting card from the page.' The trainee's Ask tells the owner and leaves the
    card open; the owner approves it at the card with their own name and password: no PIN typed by the trainee. It
    told the owner to 'Open Kelvin signed in as yourself', which declines the card, or is refused while Kelvin is busy
    (round 7)."""
    client, h, runtime = portal
    sign_in(client, h, "Cy")
    t, entry, out = run_step(runtime, {"sweep.smu.V.to": 0.2})
    r = client.post("/api/approvals/" + entry["id"], headers=h, json={"approve": True})
    assert r.status_code == 403 and r.json()["request"] == entry["id"]
    r = client.post("/api/approvals/%s/ask" % entry["id"], headers=h, json={})
    assert r.status_code == 200 and "Ada" in r.json()["message"], r.text
    asked = [e for e in runtime.gate.log.events() if e["type"] == "ask_owner"][-1]["what"]
    assert "signed in as yourself" not in asked and asked.endswith("Approve on it, then your name and password"), asked
    assert runtime.approver.wait_for_pending(timeout=1)["id"] == entry["id"]   # still waiting, for the owner
    card = next(p for p in client.get("/api/state", headers=h).json()["pending"] if p["id"] == entry["id"])
    assert card["asked"].startswith("Cy said yes and asked Ada, the lab's owner, to confirm"), card
    assert card["changed"] == "The trainee changed: sweep.smu.V.to: 0.3 → 0.2"
    r = client.post("/api/approvals/" + entry["id"], headers=h, json={"approve": True})
    assert r.status_code == 403                                         # the ask approved nothing
    r = client.post("/api/approvals/" + entry["id"], headers=h,          # the owner, at the card
                    json={"approve": True, "approver": {"name": "Ada", "password": "ada-pass"}})
    assert r.status_code == 200, r.text
    t.join(30)
    assert "declined" not in out["r"]
    answer = [e for e in runtime.gate.log.events() if e["type"] == "answer"][-1]
    assert answer["account"] == "Cy" and answer["vouched"] == {"account": "Ada", "role": "owner"}
    assert runtime.approver.history_list()[-1]["by"] == "Cy (portal) with Ada (owner)"
    assert client.post("/api/approvals/nope/ask", headers=h, json={}).status_code == 409


def test_the_owner_signed_in_on_the_approval_page_confirms_on_their_own_yes(portal):
    """The approval page's own sign-in (kelvin-mcp's): the owner's yes there is their own, no PIN, no password."""
    client, h, runtime = portal
    sign_in(client, h, "Cy")
    t, entry, out = run_step(runtime, {"sweep.smu.V.to": 0.2})
    with runtime.signed_in_as("Ada"):
        assert runtime.answer(entry["id"], True, "human", "approval page")
    t.join(30)
    answer = [e for e in runtime.gate.log.events() if e["type"] == "answer"][-1]
    assert answer["account"] == "Ada" and not answer.get("vouched")


def test_after_ask_the_trainee_reads_what_the_ask_did_not_the_refusal():
    """Jordan: after Ask Prof. Adeyemi to confirm, the toast was the 403 refusal ('a trainee's yes needs an operator
    or Prof. Adeyemi…'), not the ask's result. askApprover resolves with what the ask did, and api() says that."""
    approver = _between(JS, "  function askApprover(why, names, pinSet, owner, changed, request) {", "\n  }\n")
    assert 'done({ asked: sentence(r.message) + "." })' in approver and "toast(sentence(r.message)" not in approver
    branch = _between(JS, "if (res.status === 403 && data && data.approver && opts.body) {", "        const err")
    assert "if (given && given.asked) msg = given.asked;" in branch
    assert "else if (given) return api(" in branch


def test_a_pre_approved_steps_record_names_whose_pre_approval_it_ran_on(portal):
    """Dr. Larsen: the record of a trainee's pre-approved step read 'approved by Sam Student (portal) with None
    (operator)'. The card's history, the answer's Activity line and the run's approval say whose pre-approval."""
    from labharness.agent.approval import who_text
    assert who_text({"account": "Cy", "channel": "portal", "vouched": {"sop": "p v1", "by": "Ada"}}) == \
        "Cy (portal), pre-approved by Ada (procedure p v1)"
    assert who_text({"account": "Cy", "channel": "portal", "vouched": {"account": "Ben", "role": "operator"}}) == \
        "Cy (portal) with Ben (operator)"                               # an operator's confirm: as before
    client, h, runtime = portal
    client.post("/api/roles/sop", headers=h, json={"procedure": "phys401-RvsT", "pin": "2468"})
    sign_in(client, h, "Cy")
    t, entry, out = run_step(runtime)
    assert client.post("/api/approvals/" + entry["id"], headers=h, json={"approve": True}).status_code == 200
    t.join(30)
    said = "Cy (portal), pre-approved by Ada (procedure phys401-RvsT v1)"
    assert runtime.approver.history_list()[-1]["by"] == said
    lines = provenance.activity(runtime.gate.log.events())
    assert "4 points: approved by %s at " % said in lines, lines
    assert "None" not in lines, lines
    assert "smu.V 0 V → 300 mV, 4 values" in lines, lines             # its first point, 0 V, it was already at


def test_a_changed_step_says_the_change_first_on_the_card_and_to_the_trainee(portal):
    """F076: the card's deviation line was its last item, and the trainee's refusal said nothing of the change. The
    change is the card's first line (the phone, the approval page and the history read the same items) and the
    trainee is told their change is why the pre-approval doesn't cover it."""
    client, h, runtime = portal
    client.post("/api/roles/sop", headers=h, json={"procedure": "phys401-RvsT", "pin": "2468"})
    sign_in(client, h, "Cy")
    t, entry, out = run_step(runtime, {"sweep.smu.V.to": 0.2})
    assert entry["items"][0] == "Deviations from procedure phys401-RvsT v1's step sweep: sweep.smu.V.to: 0.3 → 0.2", \
        entry["items"]
    r = client.post("/api/approvals/" + entry["id"], headers=h, json={"approve": True})
    assert r.status_code == 403, r.text
    assert r.json()["error"].startswith("this step changes phys401-RvsT v1, pre-approved as written (sweep.smu.V.to: "
                                        "0.3 → 0.2), so a trainee's yes needs an operator (Ben) or Ada"), r.json()
    r = client.post("/api/approvals/" + entry["id"], headers=h,
                    json={"approve": True, "approver": {"name": "Ben", "password": "wrong"}})
    assert r.status_code == 403 and "this step changes" not in r.json()["error"]   # a wrong password, as it is
    r = client.post("/api/approvals/" + entry["id"], headers=h,
                    json={"approve": True, "approver": {"name": "Ben", "password": "ben-pass"}})
    assert r.status_code == 200, r.text
    t.join(30)


def test_a_step_as_written_keeps_its_procedure_line_last(portal):
    client, h, runtime = portal
    t, entry, out = run_step(runtime)
    assert entry["items"][-1] == "As written in procedure phys401-RvsT v1's step sweep", entry["items"]
    client.post("/api/approvals/" + entry["id"], headers=h, json={"approve": False})
    t.join(30)


LARSEN = ("Can a trainee (a student) run a saved measurement on their own, without me confirming each yes? I will not "
          "be in the room for every run.")


def test_kelvin_help_on_a_trainee_alone_says_the_pre_approval():
    """F010: Dr. Larsen's question returned the roles table, a trainee's yes 'with an operator or the owner, at the
    card', and auto mode 'with the PIN' for operators, though she could pre-approve a procedure and hand auto mode
    on."""
    from labharness import guide
    said = guide.search(LARSEN).split("See also")[0]
    assert "alone for a procedure the owner pre-approved, as written" in said, said
    # the table's row as one line with its columns (w65/words)
    assert "Turn on auto mode — Trainee: no; operator: with the PIN, or without once the owner allows it; owner: " \
           "with the PIN" in said, said


def test_new_scan_after_discard_asks_nothing_again():
    """F039/F092: closed with Discard, the editor's draft still counted as changed, and New scan asked 'Save your
    changes to scan?' again for it."""
    leave = _between(JS, "  async function edLeave() {", "\n  }\n")
    discard = leave[leave.index('if (said === "alt"'):leave.index("if (said !== true) return false;")]
    assert "ED.parts = JSON.parse(ED.base);" in discard and "return true;" in discard


def test_roles_off_and_on_again_bring_back_nothing_handed_on(tmp_path):
    acc, pin, roles = accounts_with_roles(tmp_path)
    pin.set("2468")
    roles.set({"Ada": "owner", "Ben": "operator"}, pin, "2468", "Ada", acc)
    roles.delegate("auto", True, pin, "2468", "Ada")
    roles.preapprove("x", 1, "text", pin, "2468", "Ada")
    roles.set({}, pin, "2468", "Ada", acc)
    roles.set({"Ada": "owner", "Ben": "operator"}, pin, "2468", "Ada", acc)
    assert roles.delegated() == {} and roles.sops() == {} and not roles.sop_preapproved("x", 1, "text")
    assert may("auto", "operator", roles.delegated()) == "pin"


def test_the_hand_over_reads_in_plain_words():
    from labharness.agent.runtime import EVENT_WORDS
    assert EVENT_WORDS["lab_delegate"]({"on": True}) == "let operators turn on auto mode without the PIN"
    assert EVENT_WORDS["lab_delegate"]({"on": False}) == "no longer let operators turn on auto mode without the PIN"


def test_a_sweep_whose_setup_sets_its_start_counts_its_points():
    """A 25-point sweep whose setup first sets the start value read '26 values'."""
    values = [10 + (1000 - 10) * i / 24 for i in range(25)]
    group, before = [], 1000.0
    for v in [10.0] + values:
        group.append({"action": "set", "target": "lockin.frequency", "before": before, "value": v,
                      "message": "lockin.frequency %s Hz → %s Hz (plan approval)" % (before, v)})
        before = v
    line = provenance._steps_line(group)
    assert ", 25 values" in line, line


def test_whose_yes_a_trainees_waits_for_is_said_from_one_place(portal):
    """F010: 'no one is an operator: every trainee's yes waits for Ingrid Larsen', said while a pre-approved
    procedure needed nobody. lab_status, kelvin_help's who-here, Lab roles and the getting-started list say it alike."""
    client, h, runtime = portal
    client.post("/api/roles", headers=h, json={"roles": {"Ada": "owner", "Cy": "trainee"}, "pin": "2468"})
    assert runtime.trainee_wait_said() == "no one is an operator: every trainee's yes waits for Ada, the lab's owner"
    client.post("/api/roles/sop", headers=h, json={"procedure": "phys401-RvsT", "pin": "2468"})
    said = runtime.trainee_wait_said()
    assert said == ("no one is an operator: a trainee's yes waits for Ada, the lab's owner; trainees run "
                    "phys401-RvsT v1 alone, as written"), said
    assert said in runtime.who_here()
    assert client.get("/api/roles", headers=h).json()["note"] == said[0].upper() + said[1:] + "."
    assert said in runtime.lab_status(), runtime.lab_status()
    assert "every trainee's yes" not in runtime.lab_status() + runtime.who_here()
    roles = next(i for i in client.get("/api/checklist", headers=h).json()["items"] if i["key"] == "roles")
    assert roles["detail"].startswith("No operator yet: a trainee's yes waits for Ada, the owner. Trainees run "
                                      "phys401-RvsT v1 alone, as written."), roles
    client.post("/api/roles", headers=h, json={"roles": {"Ada": "owner", "Ben": "operator", "Cy": "trainee"},
                                               "pin": "2468"})
    assert runtime.trainee_wait_said() == "trainees run phys401-RvsT v1 alone, as written"
    assert client.get("/api/roles", headers=h).json()["note"] == "Trainees run phys401-RvsT v1 alone, as written."


@pytest.mark.parametrize("who", ["Ben", "Cy"])
def test_only_the_owner_hands_on_or_pre_approves_through_the_portal(portal, who):
    """An operator or a trainee, PIN or not, neither hands auto mode on nor pre-approves a procedure."""
    client, h, runtime = portal
    sign_in(client, h, who)
    for path, body in (("/api/roles/delegate", {"what": "auto", "on": True}),
                       ("/api/roles/sop", {"procedure": "phys401-RvsT"})):
        r = client.post(path, headers=h, json=dict(body, pin="2468"))
        assert r.status_code == 403 and "owner" in r.json()["error"], (path, r.text)
    assert runtime.delegated() == {} and runtime.roles.sops() == {}
    sign_in(client, h, "Ada")
    r = client.post("/api/roles/delegate", headers=h, json={"what": "auto", "on": True})
    assert r.status_code == 403 and r.json().get("pin"), r.text                   # the owner too needs the PIN
    r = client.post("/api/roles/delegate", headers=h, json={"what": "widen", "on": True, "pin": "2468"})
    assert r.status_code == 400 and runtime.delegated() == {}                    # limits are never handed on


def test_a_pre_approved_procedure_still_meets_the_lab_limits(portal):
    """The owner's pre-approval stands in for an operator's confirm, never for the gate: a step past the lab's limits
    is refused before any card, for a trainee as for anyone."""
    client, h, runtime = portal
    runtime._procedures().save(SOP.replace("to: 0.3", "to: 100"), "human (portal)", "Ada")
    r = client.post("/api/roles/sop", headers=h, json={"procedure": "phys401-RvsT", "pin": "2468"})
    assert r.json()["sops"]["phys401-RvsT"]["version"] == 2
    sign_in(client, h, "Cy")
    said = runtime.run_procedure_step("phys401-RvsT", "sweep")
    assert "refused" in said and runtime.lab.read("smu", "V") == 0, said
    assert runtime.approver.wait_for_pending(timeout=0.5) is None


def test_a_card_of_another_plan_is_never_taken_for_the_procedures(portal):
    """Only the card the step itself raises, as the engine titles it, counts on the trainee's yes."""
    client, h, runtime = portal
    client.post("/api/roles/sop", headers=h, json={"procedure": "phys401-RvsT", "pin": "2468"})
    runtime._sop_open["Run plan phys401_iv (step sweep of procedure phys401-RvsT v1):"] = {
        "name": "phys401-RvsT", "version": 1, "step": "sweep", "pre": {"by": "Ada"}, "changed": []}
    try:
        assert runtime.sop_card("Run plan phys401_iv (step sweep of procedure phys401-RvsT v1): 4 points")
        assert runtime.sop_card("Run plan phys401_iv: 4 points") is None
        assert runtime.sop_card("Run plan phys401_iv (step sweep of procedure phys401-RvsT v1) x: 4") is None
    finally:
        runtime._sop_open.clear()
    assert runtime.sop_card("Run plan phys401_iv (step sweep of procedure phys401-RvsT v1): 4 points") is None


def test_the_portal_offers_the_hand_over_and_the_ask():
    for text in ('<button id="roles-auto" class="btn small" type="button">', 'id="roles-auto-state"',
                 '<ul id="roles-sops"'):
        assert text in PAGE, text
    hand = _between(JS, "  function rolesHand(r) {", "\n  }\n")
    assert 'v ? "Take back" : "Pre-approve"' in hand and "{ procedure: n, on: !v }" in hand
    assert '"/api/roles/delegate"' in JS and '"/api/roles/sop"' in JS
    assert '"/api/approvals/" + encodeURIComponent(request) + "/ask"' in JS
    assert "data.changed, data.request" in JS and "ev.changed, ev.asked" in JS
