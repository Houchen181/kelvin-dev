"""Safety I for 0.3.63 (round 4 on 0.3.61): one meaning of "at safe" for lab_status, the Lab panel, Bring to safe,
Hands on the sample and the reports (gate.standing_in); who may lift a lock or widen a limit, named (hands_unlock, the
owner by name); the connection switch asks first; watches with units and a scope; the Terminal for operators.

The class tests are a matrix over views x states that must agree, and the unlock and refusal matrix by role; then the
personas' journeys (Jordan locks and unlocks; Sam's 30 K with the heater off; Alex's script holding the gate), and a
regression test per finding."""
import re
import threading
import time
from pathlib import Path

import pytest

from labharness import ScriptedApprover
from simlab import DATA, build_virtual_lab
from test_script_runs import folder  # noqa: F401 (its fixture: a lab scripts folder, the fake pyvisa beside)
from test_script_runs import run as script_run, write as script_write


def runtime(tmp_path, lab=None, answers=None):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    return LabRuntime(lab or build_virtual_lab(seed=1), ScriptedApprover(list(answers or [True] * 50)),
                      tmp_path / "data", None)


def lab_from(tmp_path, change):
    """The simulated lab with its lab config changed: change(text) -> text."""
    text = (DATA / "virtual_lab.yaml").read_text(encoding="utf-8")
    path = tmp_path / "lab.yaml"
    path.write_text(change(text), encoding="utf-8")
    return build_virtual_lab(seed=1, config=path)


def verdict(status):
    [line] = [x for x in status.splitlines() if x.startswith(("away from safe now: ", "nothing is away from safe now"))]
    return line


def keys_in(text):
    """The drives a list names, each at the head of its item ("magnet.B 0 T (B_actual 480 mT), smu.V 1 V")."""
    return set(re.findall(r"(?:^|, )([a-z]+\.[A-Za-z_]+) ", text))


def with_roles(tmp_path, rt, roles, user):
    from labharness.accounts import Accounts, LabRoles, OwnerPin
    home = tmp_path / "Kelvin"
    acc = Accounts(home)
    for name in {"Prof. Adeyemi", "Wei Zhang", "Jordan Lee", "Mei Chen"} | set(roles):
        acc.create(name, "pass-" + name.split()[0].lower())
    pin = OwnerPin(home)
    pin.set("2468")
    lr = LabRoles(home)
    lr.set(roles, pin, "2468", "Prof. Adeyemi", acc)
    rt.owner, rt.roles, rt.accounts, rt.user = pin, lr, acc, user
    return rt


# ------------------------------------------------------------------ the matrix: views x states, one meaning

def _heater_off_armed(rt):
    """Sam's: a set point at 30 K whose heater went off, the sample cooled since: switched on, it warms it there."""
    assert rt.gate.set("tc", "heater_range", "high").ok and rt.gate.set("tc", "setpoint", 30).ok
    assert rt.gate.set("tc", "heater_range", "off").ok
    rt.lab.clock.sleep(300)


def _at_base(rt):
    """A cryostat at base, its heater off (the simulated lab as it starts): at safe."""


def _field_coming_down(rt):
    assert rt.gate.set("magnet", "B", 0.5).ok
    rt.lab.instruments["magnet"].write("B", 0)   # set to safe, not waited for (as Bring to safe and a stop leave it)


def _rate_only(rt):
    assert rt.gate.set("magnet", "rate", 0.5).ok


def _level_output_off(rt):
    assert rt.gate.set("smu", "V", 1.0).ok   # smu.output off: parked as it goes on


def _output_on(rt):
    assert rt.gate.set("smu", "output", True).ok and rt.gate.set("smu", "V", 0.25).ok


def _dry(rt, **state):
    """The attoDRY's own values, as at its touch screen (its twin keeps a reading still while its control is off)."""
    rt.lab.instruments["dry"].backend.state.update(state)
    rt.lab.clock.sleep(30)   # lab_status's look is of the lab before: one look later (LAB_STATUS_S), it reads again


def _field_up_control_off(rt):
    """A field set to 0 T, still at 1.5 T, its field control off: the field acts on the sample at 1.5 T."""
    _dry(rt, B_set=0.0, field_control=False, B=1.5)


def _warm_control_off(rt):
    """An attoDRY warm (300 K) with its temperature control off and its set point there: away by its reading, never
    'not applied, armed: switched on, it takes the sample there' of a sample there already."""
    _dry(rt, T_set=300.0, temperature_control=False, T=300.0)


STATES = {   # state: (what is away, what is set away but not applied and armed)
    "heater off, set point above the sample": (_heater_off_armed, set(), {"tc.setpoint"}),
    "heater off at base": (_at_base, set(), set()),
    "field coming down": (_field_coming_down, {"magnet.B"}, set()),
    "rate only": (_rate_only, set(), set()),
    "level with its output off": (_level_output_off, set(), set()),
    "output on": (_output_on, {"smu.V", "smu.output"}, set()),
    # a set point that follows its reading, its switch off: the reading is where it acts on the sample (review)
    "field up, its control off": (_field_up_control_off, {"dry.B_set"}, set()),
    "warm, its control off": (_warm_control_off, {"dry.T_set"}, set()),
}


def matrix_runtime(tmp_path):
    """The simulated lab with an attoDRY (no twin of its own: GenericTwin), whose set points follow their readings
    and have switches of their own (field_control enables B_set; T_set applies when temperature_control is on)."""
    return runtime(tmp_path, lab=lab_from(tmp_path, lambda t: t.replace(
        "  counter:\n", "  dry:\n    card: attocube/attodry\n  counter:\n", 1)))


@pytest.mark.parametrize("state", sorted(STATES))
def test_every_view_of_the_lab_says_the_same_of_what_is_away_from_safe(tmp_path, state):
    """The class (Jordan W003, W006, F047, F177; Sam W041, F068, F148): lab_status's verdict and its marks, the Lab
    panel's cards and list, a stop's "still on", the card after a restart and a run report's "Also not at safe", its
    stars and "Left changed" each had a meaning of their own. In every state they now name the same drives as away,
    and the same set point as set but not applied."""
    from labharness import protection
    from labharness.reports.collect import Collector
    rt = matrix_runtime(tmp_path)
    start = rt.lab.snapshot()
    setup, away, armed = STATES[state]
    setup(rt)
    status = rt.lab_status()
    line = verdict(status)
    head, _, idle = line.partition("; set away from safe, not applied while its switch is off")
    said_away = keys_in(head.partition("away from safe now: ")[2]) if head.startswith("away") else set()
    assert said_away == away, line
    assert keys_in(idle.partition(": ")[2].split("; ")[0]) == armed, line
    # the marks in the values: a * only on what the verdict counts, never on a rate or a current limit
    starred = {"%s.%s" % (row.split(":")[0], p) for row in status.splitlines() if re.match(r"^[a-z]+: ", row)
               for p in re.findall(r"(\w+) [^,]*?\*", row)}
    drives = {k for k in starred if rt._spec(k) is not None and rt._spec(k).is_drive}
    assert drives <= away and "magnet.rate" not in starred and "smu.compliance_I" not in starred
    # the Lab panel's cards and its list
    panel = {"%s.%s" % (i["name"], d["name"]) for i in rt.instruments() for d in i.get("drives", []) if d["away"]}
    assert panel == away
    rows = rt.ui_state()["status"]
    listed = {"%s.%s" % (n, r["name"]) for n, row in rows.items() for r in row if r["away"]}
    assert {k for k in listed if rt._spec(k).is_drive} == away
    panel_armed = {"%s.%s" % (i["name"], d["name"]) for i in rt.instruments() for d in i.get("drives", [])
                   if d["armed"]}
    assert armed <= panel_armed
    # what a stop's look says is still on: exactly these, never a rate, a current limit or a level whose output is off
    assert keys_in(", ".join(rt.left_on())) == away
    # the card after a restart: its "left on" (what reaches the sample) and "as they were" (the rest), as the verdict
    with rt.lock:
        on = sum(rt._outputs_on().values(), [])
        were = [w for i in rt.lab.instruments.values() if i.enabled and not protection.applies_to_sample(i.card)
                for w in rt._away(i, i.card.drives, said=True)]
    assert keys_in(", ".join(on)) | keys_in(", ".join(were)) == away | armed, (on, were)
    # a report's "Also not at safe", its stars (where lab_status puts them: a lagging field's reading, never its 0 T)
    # and what the run left changed (never a rate, as "nothing away from safe" is its empty form)
    col = Collector(tmp_path / "runs", rt.lab, lambda run_id: None, lambda: [], lambda e: "")
    end = rt.lab.snapshot()
    assert keys_in(", ".join(col._away(end))) == away
    assert {"%s.%s" % (inst, p) for inst, text in col._conditions(end)
            for p in re.findall(r"(\w+) [^,]*?\*", text)} == starred
    assert keys_in(", ".join(col._changes(start, end))) == away


@pytest.mark.parametrize("state", sorted(STATES))
def test_bring_to_safe_says_everything_was_at_safe_only_when_every_view_agrees(tmp_path, state):
    """Jordan W003: Bring to safe said "everything was at safe already" while the panel's list had magnet.rate and
    tc.setpoint away; Sam F225, Hana W053: what it left (a set point its 0 K can't reach) went unsaid."""
    rt = matrix_runtime(tmp_path)
    setup, away, armed = STATES[state]
    setup(rt)
    before = verdict(rt.lab_status())
    said = rt.bring_to_safe("Jordan Lee (portal)")
    text = " ".join(said)
    if "everything was at safe already" in said:
        assert before.startswith("nothing is away from safe now") and "not applied" not in before
    for key in away:   # each drive every view called away is in its account: changed, or still on
        assert key in text, said
    if armed:   # a heater's set point above the sample, its heater off: to its safe 0 K, which warms nothing, said once
        assert re.search(r"tc\.setpoint 30 K → 0 K \(safe state: tc\.heater_range is off, so it heats nothing now nor "
                         r"when that goes on", text) and text.count("tc.setpoint") == 1, said
    after = verdict(rt.lab_status())
    still = next((x for x in said if x.startswith("still on: ")), "")
    assert keys_in(still.partition(": ")[2]) == keys_in(after.partition("away from safe now: ")[2].split("; ")[0]) \
        if after.startswith("away") else not still, (said, after)


def test_a_held_instrument_is_judged_by_its_latest_values_never_said_at_safe(tmp_path):
    """Alex W049, F037, Y064: during a script's run lab_status said "nothing is away from safe now: no output reaches
    the sample" while its own latest values showed smu.output on and V 250 mV set by the run."""
    rt = runtime(tmp_path)
    _output_on(rt)
    rt.lab_status()   # its latest values: on, at 250 mV
    took, done = threading.Event(), threading.Event()

    def hold():
        rt.lock.acquire(timeout=5, names=["smu"])
        took.set()
        done.wait(10)
        rt.lock.release()
    t = threading.Thread(target=hold, daemon=True)
    t.start()
    assert took.wait(5)
    try:
        line = verdict(rt.lab_status())
    finally:
        done.set()
        t.join(5)
    assert line.startswith("away from safe now: smu.V 250 mV, smu.output on (by its latest values: it is in use")
    assert "no output reaches the sample" not in line


def test_paces_never_count_and_a_level_whose_switch_is_off_says_so(tmp_path):
    """The stated treatment of each: a rate, a range or a current limit is how a drive is applied (never away); a level
    whose output is off is "(not applied)" in the values, never starred; a cryostat at base with its heater off is at
    safe."""
    from labharness.gate import NOT_APPLIED, PACE, SAFE, standing_in
    rt = runtime(tmp_path)
    smu, tc, magnet = (rt.lab.instruments[n] for n in ("smu", "tc", "magnet"))
    assert standing_in("magnet", magnet.card, magnet.spec("rate"), {"rate": 0.2, "B": 0, "B_actual": 0}).state == PACE
    assert standing_in("smu", smu.card, smu.spec("compliance_I"), {"compliance_I": 1e-4}).state == PACE
    s = standing_in("smu", smu.card, smu.spec("V"), {"V": 1.0, "output": False})
    assert s.state == NOT_APPLIED and not s.armed and s.said() == "smu.V 1 V (not applied: smu.output off)"
    s = standing_in("tc", tc.card, tc.spec("setpoint"), {"setpoint": 1.6, "heater_range": "off", "T_sample": 1.6})
    assert s.state == SAFE
    s = standing_in("tc", tc.card, tc.spec("setpoint"), {"setpoint": 30, "heater_range": "off", "T_sample": 1.6})
    assert s.state == NOT_APPLIED and s.armed
    _level_output_off(rt)
    assert re.search(r"smu: V 1 V \(not applied\), V_range 20 V, V_autorange on, compliance_I 100 µA,", rt.lab_status())


# ------------------------------------------------------------------ who may unlock or widen: the matrix by role

UNLOCK = [   # (roles, who locks, who unlocks, rule, needs the PIN)
    ({"Prof. Adeyemi": "owner", "Wei Zhang": "operator"}, "Jordan Lee", "Jordan Lee", "locker", False),
    ({"Prof. Adeyemi": "owner", "Wei Zhang": "operator"}, "Jordan Lee", "Wei Zhang", "locker", True),
    ({"Prof. Adeyemi": "owner", "Wei Zhang": "operator"}, "Wei Zhang", "Wei Zhang", "locker", False),
    ({"Prof. Adeyemi": "owner", "Wei Zhang": "operator"}, "Wei Zhang", "Wei Zhang", "owner", True),
    ({"Prof. Adeyemi": "owner", "Wei Zhang": "operator"}, "Mei Chen", "Prof. Adeyemi", "locker", True),
]


@pytest.mark.parametrize("roles,locker,unlocker,rule,needs", UNLOCK)
def test_who_may_unlock_hands_on_the_sample(tmp_path, roles, locker, unlocker, rule, needs):
    """The owner's decision (2026-12-23): the person who locked it unlocks it; anyone else needs the owner's PIN
    (hands_unlock: owner: the PIN always). Each refusal names the owner, and who locked it."""
    rt = with_roles(tmp_path, runtime(tmp_path), roles, locker)
    rt.lab.config.hands_unlock = rule
    rt.hands_on("human (portal)")
    rt.user = unlocker
    if not needs:
        rt.hands_off("human (portal)")
        assert rt.hands is None
        return
    with pytest.raises(PermissionError) as e:
        rt.hands_off("human (portal)")
    assert "this needs the lab owner's PIN: ask Prof. Adeyemi, the lab's owner, to type it here" in str(e.value)
    if rule == "locker":
        assert "%s, who locked it, unlocks it without the PIN" % locker in str(e.value)
    assert rt.hands is not None
    rt.hands_off("human (portal)", pin="2468")
    assert rt.hands is None


def test_every_refusal_that_needs_the_owner_names_them(tmp_path):
    """Jordan W008, F099; Kenji F276, F279; Lucas F282; Mei F295; Q122, Q130, Q176, Q198, Q225: "a person unlocks it
    in the Lab panel", "a person changes them with Limits…" and "this needs the lab owner's PIN" named nobody."""
    rt = with_roles(tmp_path, runtime(tmp_path), {"Prof. Adeyemi": "owner", "Wei Zhang": "operator"}, "Wei Zhang")
    r = rt.gate.set("laser", "power", 80)
    assert not r.ok and "(an operator (Wei Zhang) or Prof. Adeyemi, the lab's owner, changes them with Limits… in " \
        "Lab → Set up…, with the lab owner's PIN (ask Prof. Adeyemi, the lab's owner))" in r.message, r.message
    rt.hands_on("human (portal)")
    r = rt.gate.set("smu", "V", 0.5)
    assert not r.ok and "Wei Zhang, who locked it, unlocks it with Unlock… under the portal's top bar; anyone else " \
        "needs the lab owner's PIN (ask Prof. Adeyemi, the lab's owner)" in r.message   # 0.3.64: where it is (F007)
    assert "every drive stays at safe" not in r.message and "nothing moves away from safe until" in r.message
    with pytest.raises(PermissionError, match="ask Prof. Adeyemi, the lab's owner, to type it here. Without it, a "
                                              "plan or the queue asks once"):
        rt.set_approval_mode("auto", "human (portal)")
    status = rt.lab_status()
    assert "HANDS ON THE SAMPLE: Wei Zhang (portal) has hands on the sample" in status
    assert "until Wei Zhang, who locked it, unlocks it with Unlock… under the portal's top bar" in status


def test_a_trainee_refusal_names_the_operators_and_the_owner(tmp_path):
    rt = with_roles(tmp_path, runtime(tmp_path), {"Prof. Adeyemi": "owner", "Wei Zhang": "operator"}, "Jordan Lee")
    from labharness.accounts import RoleRefused
    with pytest.raises(RoleRefused, match=r"an operator \(Wei Zhang\) or Prof. Adeyemi, the lab's owner, signs in"):
        rt.not_for_trainees("Changing limits")


def test_lab_status_warns_the_owner_when_no_one_is_an_operator(tmp_path):
    """Prof. Adeyemi F329, Q070: with roles and no operator, every trainee's yes waits for the owner, unsaid."""
    rt = with_roles(tmp_path, runtime(tmp_path), {"Prof. Adeyemi": "owner"}, "Prof. Adeyemi")
    assert "no one is an operator: every trainee's yes waits for Prof. Adeyemi, the lab's owner" in rt.lab_status()
    rt = with_roles(tmp_path / "b", runtime(tmp_path / "b"), {"Prof. Adeyemi": "owner", "Wei Zhang": "operator"},
                    "Prof. Adeyemi")
    assert "no one is an operator" not in rt.lab_status()


def test_without_accounts_the_locker_is_the_same_portal_session(tmp_path):
    """Without accounts: whoever locked it from the portal unlocks it there, in the same browser tab (its page) and
    this Kelvin run; another tab at the same computer, a phone or another run needs the PIN. The owner's decision said
    "the same portal session": any browser on the Kelvin computer once unlocked a portal lock without the PIN (review
    of 0.3.63)."""
    from labharness.accounts import OwnerPin
    rt = runtime(tmp_path)
    rt.owner = OwnerPin(tmp_path / "Kelvin")
    rt.owner.set("2468")
    rt.hands_on("human (portal)", page="tab-a")
    assert rt.may_unlock("human (portal)", "tab-a") and not rt.may_unlock("human (phone Pixel)", "tab-a")
    assert not rt.may_unlock("human (portal)", "tab-b") and not rt.may_unlock("human (portal)")
    assert "session" not in rt.hands_view() and "page" not in rt.hands_view()
    assert "from the browser tab of this computer's portal they locked it in" in rt.unlock_said()
    rt.session = "another run"
    assert not rt.may_unlock("human (portal)", "tab-a")


def test_a_lock_from_before_a_restart_says_only_the_pin_unlocks_it(tmp_path):
    """Review of 0.3.63: without accounts the lock outlives a restart, its session doesn't; lab_status and the refusal
    still told the person who locked it they could unlock it where they locked it, and the PIN prompt met them."""
    from labharness.accounts import OwnerPin
    rt = runtime(tmp_path)
    rt.owner = OwnerPin(tmp_path / "Kelvin")
    rt.owner.set("2468")
    rt.hands_on("human (portal)", page="tab-a")
    rt.session = "after a restart"   # the lock is kept (keep_hands), the session is the new run's
    said = rt.unlock_said()
    assert said.startswith("the lab owner's PIN unlocks it with Unlock… under the portal's top bar (ask the lab "
                           "owner): it was locked before Kelvin restarted") and "whoever locked it" not in said
    assert "it was locked before Kelvin restarted" in rt.lab_status()
    with pytest.raises(PermissionError) as e:
        rt.hands_off("human (portal)", page="tab-a")
    assert "it was locked before Kelvin restarted, so nobody unlocks it without the PIN" in str(e.value)
    assert "whoever locked it unlocks it" not in str(e.value)
    rt.hands_off("human (portal)", pin="2468", page="tab-a")
    assert rt.hands is None


# ------------------------------------------------------------------ the personas' journeys

def portal(tmp_path, rt):
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient
    from labharness.web.app import create_app
    from labharness.web.settings import Settings
    from labharness.web.store import ChatStore
    home = tmp_path / "Kelvin"
    settings = Settings(home / "settings.json")
    client = TestClient(create_app(rt, settings, ChatStore(home / "chats"), hosts=["testserver"], providers={}))
    return client, {"X-Kelvin-Token": settings.access_key}


def test_jordan_locks_and_unlocks_hands_on_the_sample_himself(tmp_path):
    """Jordan F020, F022, Y001, Y004, Q001, Q012; Mei F114, Y009; Wei F034, F075, Y078, Q202: a trainee locked the
    lab in one click, nothing said beforehand who could unlock it, and only the owner's PIN could. The state says who
    may unlock before the lock (the portal's confirm), the locker unlocks it, and the PIN prompt names the owner."""
    from labharness.agent.approval import WebApprover
    from labharness.agent.runtime import LabRuntime
    rt = LabRuntime(build_virtual_lab(seed=1), WebApprover(timeout=5), tmp_path / "data")
    client, h = portal(tmp_path, rt)
    with client:
        assert client.post("/api/owner-pin", json={"pin": "2468"}, headers=h).json() == {"set": True}
        state = client.get("/api/state", headers=h).json()
        assert state["hands_confirm"] and state["hands_rule"].startswith(
            "whoever locks it unlocks it with Unlock… under the portal's top bar; anyone else needs the lab owner's PIN")
        assert client.post("/api/hands", json={"on": True}, headers=h).status_code == 200
        assert "session" not in client.get("/api/state", headers=h).json()["hands_on"]
        r = client.post("/api/hands", json={"on": False}, headers=h)          # the one who locked it: no PIN
        assert r.status_code == 200 and rt.hands is None
        rt.lab.config.hands_unlock = "owner"                                  # the owner's choice: the PIN always
        client.post("/api/hands", json={"on": True}, headers=h)
        r = client.post("/api/hands", json={"on": False}, headers=h)
        assert r.status_code == 403 and r.json()["pin"] and r.json()["owner"] == "the lab owner"
        assert "this needs the lab owner's PIN: ask the lab owner to type it here" in r.json()["error"]
        assert client.post("/api/owner/ask", json={"what": r.json()["error"]}, headers=h).json()["ok"]
        assert client.post("/api/hands", json={"on": False, "pin": "2468"}, headers=h).status_code == 200
    assert "ask_owner" in [e["type"] for e in rt.gate.log.events()]


def test_sam_30_k_with_the_heater_off(tmp_path):
    """Sam W041, Y054, F148, F225, F343: after the final Bring to safe the verdict said no set point was away while its
    own body starred tc.setpoint 30 K and an alarm was on that reading; a second Bring to safe said nothing of the
    set point it left at 30 K. Review of 0.3.63: one left at 30 K beside the sample was at safe only until the sample
    cooled, then set away for the heater to warm it back, and a second Bring to safe was needed: with its heater off,
    it goes to its safe 0 K, which warms nothing, then or later, and nothing waits for it."""
    rt = runtime(tmp_path)
    assert rt.gate.set("tc", "heater_range", "high").ok and rt.gate.set("tc", "setpoint", 30).ok
    rt.lab.instruments["tc"].backend.state.update(T_sample=30.0)   # Sam's: the sample at 30 K
    said = rt.bring_to_safe("Sam Okoro (portal)")
    assert "tc.heater_range high → off (safe state)" in said
    assert "tc.setpoint 30 K → 0 K (safe state: tc.heater_range is off, so it heats nothing now nor when that goes " \
        "on; nothing waits for it to get there)" in said, said
    assert rt.lab.instruments["tc"].read("setpoint") == 0
    assert verdict(rt.lab_status()).startswith("nothing is away from safe now")   # nothing acts on the sample
    rt.lab.clock.sleep(300)   # the sample cools: nothing is left for the heater to warm it back to
    status = rt.lab_status()
    assert verdict(status) == "nothing is away from safe now: no output reaches the sample, and no set point, field " \
        "or position that acts on it is away from its safe value", verdict(status)
    assert "not applied" not in verdict(status) and not re.search(r"setpoint [\d.]+ K\*", status)
    said = rt.bring_to_safe("Sam Okoro (portal)")   # once is enough
    assert not any("tc.setpoint" in x for x in said), said


def test_alex_script_holds_the_gate_and_lab_status_says_it_is_biased(tmp_path):
    """Alex W049, Y064: see test_a_held_instrument_is_judged_by_its_latest_values_never_said_at_safe; the stars and
    the verdict agree on the held instrument's latest values."""
    test_a_held_instrument_is_judged_by_its_latest_values_never_said_at_safe(tmp_path)


LEFT_SCRIPT = """
from kelvin import lab

lab.set("magnet.rate", 0.5)
lab.set("smu.compliance_I", 1e-6)
lab.set("smu.V", 0.5)
lab.set("smu.output", False)
lab.set("magnet.B", 0.2, wait=False)
"""


def test_a_scripts_account_of_what_it_left_goes_by_the_one_standing(folder, tmp_path):
    """Review of 0.3.63 (Alex's class, on a script's own account): a finished lab script's "left away from safe, as
    the script left them" named a rate, a current limit and a level whose output was off (by Place alone), beside
    lab_status's verdict, which names none of them."""
    lab = build_virtual_lab(seed=1)
    script_write(folder, "left.py", LEFT_SCRIPT)
    gate, request, report = script_run(lab, folder, tmp_path, "left.py")
    assert report.status == "done", report.message
    assert keys_in(", ".join(report.left)) == {"magnet.B"}, report.left


def test_a_stopped_scripts_end_says_a_rate_apart_from_what_is_away(folder, tmp_path):
    """Review of 0.3.63: a stopped script whose drives Kelvin had nothing to bring back said "its drives ended away
    from safe: magnet.rate 500 mT/min"; a rate is how a drive is applied, never away from safe."""
    lab = build_virtual_lab(seed=1)
    script_write(folder, "rate.py", 'import time\nfrom kelvin import lab\n\nlab.set("magnet.rate", 0.5)\n'
                                    'time.sleep(60)\n')
    gate, request, report = script_run(lab, folder, tmp_path, "rate.py", stop_after=3)
    assert report.status != "done", report.message
    assert "; its drives ended away from safe" not in report.message, report.message
    assert report.message.endswith("; none of its drives ended away from safe: magnet.rate 0.5 T/min (how a drive is "
                                   "applied)"), report.message


@pytest.mark.parametrize("sample", [1.6, 5.0, 5.888])
def test_hana_and_lucas_bring_to_safe_never_holds_a_heater_off_set_point_at_an_odd_value(tmp_path, sample):
    """Hana F265, W053; Lucas F285: Bring to safe held tc.setpoint at an odd 5.888 K, and moved a 1.6 K set point
    nobody had touched to 1.679 K, both while switching the heater off. With the heater off it goes to its card's safe
    0 K, said as such, wherever the sample is (0.3.62 held one at 5 K at 4.998 K; the review of 0.3.63 found the first
    fix left a set point at the sample's temperature, set away again as it cooled)."""
    rt = runtime(tmp_path)
    tc = rt.lab.instruments["tc"]
    tc.backend.state.update(T_sample=sample)
    said = " ".join(rt.bring_to_safe("Lucas (portal)"))
    assert tc.read("setpoint") == 0
    assert re.search(r"tc\.setpoint 1\.6 K → 0 K \(safe state: tc\.heater_range is off", said), said
    assert "held at" not in said


# ------------------------------------------------------------------ stale state

def test_lab_status_never_shows_a_reading_older_than_the_lab_clock_says(tmp_path):
    """Tomás F071: after a simulated wait of 2500 s, lab_status showed B_actual 2 T beside its own alarm's "at safe"
    and a get_value of 0 T: the look of a second before stood for the lab 2500 s later."""
    rt = runtime(tmp_path)
    _field_coming_down(rt)
    assert verdict(rt.lab_status()).startswith("away from safe now: magnet.B 0 T (B_actual 49")
    rt.lab.clock.sleep(2500)
    status = rt.lab_status()
    assert "B_actual 0 T" in status and verdict(status).startswith("nothing is away from safe now")


def test_a_stop_that_stopped_nothing_leaves_no_after_the_stop_notice(tmp_path):
    """Tomás F347, Q046: a Stop that stopped nothing left "AFTER THE STOP ... still on: lockin.amplitude 100 mV" in
    every lab_status until dismissed, beside the verdict that says what is on anyway."""
    rt = runtime(tmp_path)
    assert rt.gate.set("lockin", "amplitude", 0.1).ok
    rt.stop("human (portal)")
    time.sleep(1.0)
    status = rt.lab_status()
    assert "AFTER THE STOP" not in status and rt.incident is None
    assert verdict(status).startswith("away from safe now: lockin.amplitude 100 mV")


def test_a_stop_for_everything_that_ended_a_chats_answer_says_what_is_still_on(tmp_path):
    """Review of 0.3.63: the portal's Stop for everything ends every chat's answer first. An AI between two of its
    calls holds no lab, so that Stop counted as one that stopped nothing: no card said smu was still at 250 mV with
    its output on, nor offered Bring to safe."""
    from types import SimpleNamespace
    rt = runtime(tmp_path)
    client, h = portal(tmp_path, rt)
    with client:
        _output_on(rt)   # set by the chat's AI, which goes on thinking
        app = client.app
        while not hasattr(app, "state"):   # inside the portal's guard (its access key and hosts)
            app = app.app
        app.state.agent.turns["chat-1"] = SimpleNamespace(stop=False, stream_task=None, lanes=[], cards=[])
        assert client.post("/api/stop", json={}, headers=h).json()["ok"]
        end = time.time() + 15
        while rt.incident is None and time.time() < end:
            time.sleep(0.1)
    assert rt.incident is not None and rt.incident.get("kind") == "stop"
    assert any(x.startswith("still on: smu.V 250 mV") and "smu.output on" in x for x in rt.incident_lines()), \
        rt.incident_lines()


# ------------------------------------------------------------------ the connection switch, watches, the Terminal

def test_the_connection_switch_asks_first_and_names_the_watch_that_needs_it(tmp_path):
    """Jordan F003, F021, Y002: one unconfirmed click disconnected the laser while the lab's watch would switch it
    off, and the watch still showed as active."""
    from labharness.agent.approval import WebApprover
    from labharness.agent.runtime import LabRuntime
    rt = LabRuntime(build_virtual_lab(seed=1), WebApprover(timeout=5), tmp_path / "data")
    client, h = portal(tmp_path, rt)
    with client:
        r = client.post("/api/instruments/laser/switch", json={"on": False}, headers=h)
        assert r.status_code == 409 and r.json()["confirm"] and rt.lab.instruments["laser"].enabled
        said = r.json()["error"]
        assert "Kelvin's connection, not the instrument's power" in said
        assert "tc.T_sample above 20 K for 10s → laser.emission off" in said and "can't act" in said
        r = client.post("/api/instruments/laser/switch", json={"on": False, "confirm": True}, headers=h)
        assert r.status_code == 200 and not rt.lab.instruments["laser"].enabled
        [w] = [w for w in client.get("/api/watches", headers=h).json()["watches"] if w["key"] == "tc.T_sample"]
        assert w["cannot_act"] == ["laser"] and not w["paused"]
    assert "this lab watch can't act meanwhile: tc.T_sample above 20 K" in rt.lab_status()


def test_the_watch_form_takes_a_unit_and_says_when_a_threshold_can_never_be_crossed(tmp_path):
    """Jordan F266, Q006: "lockin.R above 1" went in as 1 V on a lock-in at 1 V full scale, which can never fire, and
    the toast said only "Watching lockin.R."."""
    rt = runtime(tmp_path)
    rt.lab_status()
    # the simulated lock-in starts at 2 mV full scale, as a real one measuring nV does (0.3.64): 1 mV is in range
    view = rt.add_watch("lockin.R", "1 mV", None, 0, source="person", lab_wide=True)
    # its rule in the threshold's own prefix, as every watch's rule is written since 0.3.63's figures (units.si)
    assert view["above"] == pytest.approx(0.001) and view["rule"] == "lockin.R above 1 mV", view["rule"]
    assert view["said"].startswith("Watching lockin.R above 1 mV (it reads ") and not view["warnings"], view["said"]
    view = rt.add_watch("lockin.R", "1", None, 0, source="person", lab_wide=True)
    assert view["warnings"] == ["lockin.sensitivity is 2 mV, its full scale: a reading there overloads, so this may "
                                "never fire."]
    view = rt.add_watch("tc.T_sample", None, "0.005", 0, source="person", lab_wide=True)
    assert "It can never go below 5 mK: tc.T_sample reads at least 10 mK." in view["warnings"]
    with pytest.raises(ValueError, match="isn't a number in V"):
        rt.add_watch("lockin.R", "10 K", None, 0, source="person")


def test_a_lab_watch_scoped_to_its_instrument_stops_only_the_runs_that_drive_it(tmp_path):
    """Hana Y070: the lab watch on tc.T_sample that switches the laser off stopped every run, so a visitor's 20-50 K
    R(T) that never touched the laser could not be done. stop_run: drives scopes it."""
    from labharness.labconfig import watch_stops
    lab = lab_from(tmp_path, lambda t: t.replace("then: { laser.emission: off }",
                                                 "then: { laser.emission: off }\n    stop_run: drives"))
    [w] = lab.config.watches
    assert w["stop_run"] == ["laser"]
    assert watch_stops(w, {"tc", "lockin"}) is False and watch_stops(w, {"laser"}) is True
    rt = runtime(tmp_path, lab=lab)
    plan = ("plan: RT_18to25K\nsetup: {tc.heater_range: medium}\nsweep: {tc.setpoint: {from: 18, to: 25, step: 1}}\n"
            "settle: 60\nmeasure: [tc.T_sample]\n")
    report = rt.engine.simulate(plan)
    assert report.status == "done" and "a watch" not in report.message, report.message
    assert "stops the run" not in "; ".join(rt.engine.needs(rt._plan(plan)).get("tc", {}).values())
    (tmp_path / "u").mkdir()
    assert runtime(tmp_path / "u").engine.simulate(plan).status != "done"   # as before: every run, unless scoped
    from labharness.configversions import lab_changes
    old = (DATA / "virtual_lab.yaml").read_text(encoding="utf-8")
    [change] = [c for c in lab_changes(old, (tmp_path / "lab.yaml").read_text(encoding="utf-8")) if "watch" in c["text"]]
    assert "stopping only a run that drives what it switches off" in change["text"] and change["safety"]


def scoped_lab(tmp_path):
    return lab_from(tmp_path, lambda t: t.replace("then: { laser.emission: off }",
                                                  "then: { laser.emission: off }\n    stop_run: drives"))


RT_WITH_LASER = ("plan: RT_18to25K\nsetup: {tc.heater_range: medium}\nsweep: {tc.setpoint: {from: 18, to: 25, step: 1}}"
                 "\nsettle: 60\nmeasure: [tc.T_sample, laser.power]\n")   # it reads the laser, drives only tc


def test_a_queues_rehearsal_scopes_a_lab_watch_as_the_plans_dry_run_does(tmp_path):
    """Review of 0.3.63 (Hana Y070): the queue's rehearsal took a scoped lab watch as stopping every item, and said the
    watch stopped the R(T) 'as the lab's watch would on the real run', which it wouldn't. Overnight work goes through
    the queue."""
    rt = runtime(tmp_path, lab=scoped_lab(tmp_path))
    plan = RT_WITH_LASER.replace(", laser.power", "")
    assert rt.engine.simulate(plan).status == "done"
    rt.queue_add(plan, by="human (portal)")
    _, problems = rt._rehearse(list(rt.queue.items))
    assert problems == [], problems
    (tmp_path / "u").mkdir()   # unscoped, as before: it stops every run, in the queue's rehearsal too
    other = runtime(tmp_path / "u")
    other.queue_add(plan, by="human (portal)")
    _, problems = other._rehearse(list(other.queue.items))
    assert problems and "stopped by a watch (tc.T_sample = " in problems[0], problems


def test_a_scoped_lab_watch_goes_by_what_the_run_drives_on_the_card_the_dry_run_and_the_monitor(tmp_path):
    """Review of 0.3.63: the monitor stopped a run that only read the laser (it held the laser), which its card, its
    dry run and its preflight said the laser's watch wouldn't stop: one set of instruments now, what the plan drives
    (RunEngine.driven), the monitor's while it runs (RunEngine.driving)."""
    rt = runtime(tmp_path, lab=scoped_lab(tmp_path))
    plan = rt._plan(RT_WITH_LASER)
    assert rt.engine.driven(plan) == {"tc"}
    assert rt.engine.simulate(RT_WITH_LASER).status == "done"
    assert "stops the run" not in "; ".join(rt.engine.needs(plan).get("tc", {}).values())
    [watch] = [w for w in rt.monitor.watches.values() if w.stop_run]
    seen = []
    rt.engine.progress = lambda e: seen.append(set(rt.engine.driving or ())) if e.get("event") == "point" else None
    report = rt.engine.run(RT_WITH_LASER)
    assert seen and all(s == {"tc"} for s in seen), (report.message, seen)
    assert rt.engine.driving is None   # between runs: not known, so other work goes by the instruments it holds
    took, done = threading.Event(), threading.Event()

    def hold():   # the run holds the laser, as it reads it
        rt.lock.acquire(timeout=5, names=["tc", "laser"])
        took.set()
        done.wait(10)
        rt.lock.release()
    t = threading.Thread(target=hold, daemon=True)
    t.start()
    assert took.wait(5)
    try:
        rt.engine.driving = {"tc"}
        assert not rt.monitor._stops_now(watch)   # it reads the laser, drives only tc: as its card said
        rt.engine.driving = {"tc", "laser"}
        assert rt.monitor._stops_now(watch)
        rt.engine.driving = None                  # not a plan's run (a script, a ramp): the instruments it holds
        assert rt.monitor._stops_now(watch)
    finally:
        rt.engine.driving = None
        done.set()
        t.join(5)


def test_the_terminal_is_for_operators_and_the_owner(tmp_path):
    """Prof. Adeyemi Y020, Q061: the Terminal gave every signed-in trainee a shell past the gate and the roles."""
    rt = with_roles(tmp_path, runtime(tmp_path), {"Prof. Adeyemi": "owner", "Wei Zhang": "operator"}, "Jordan Lee")
    assert rt.terminal_refusal().startswith("The Terminal is for operators and the lab owner here")
    rt.lab.config.terminal = "everyone"
    assert rt.terminal_refusal() is None
    rt.lab.config.terminal = "operators"
    rt.user = "Wei Zhang"
    assert rt.terminal_refusal() is None


def test_lab_config_takes_hands_unlock_and_terminal(tmp_path):
    from labharness.labconfig import ConfigError
    lab = lab_from(tmp_path, lambda t: t + "\nhands_unlock: owner\nterminal: everyone\n")
    assert lab.config.hands_unlock == "owner" and lab.config.terminal == "everyone"
    assert build_virtual_lab(seed=1).config.hands_unlock == "locker"
    (tmp_path / "x").mkdir()
    with pytest.raises(ConfigError, match="hands_unlock: must be locker or owner"):
        lab_from(tmp_path / "x", lambda t: t + "\nhands_unlock: anyone\n")


def test_help_on_unlocking_says_who_may_and_the_pin(tmp_path):
    """Jordan W001: Help gave "To unlock, choose the sample ... and confirm" as the whole procedure, while the server
    refused the unlock without the owner's PIN."""
    from labharness import guide
    said = guide.search("how do I unlock hands on the sample")
    assert "the person who locked it unlocks it without the PIN" in said and "owner's PIN" in said, said
    text = (Path(guide.__file__).resolve().parents[2] / "docs" / "safety.md").read_text(encoding="utf-8")
    assert "hands_unlock: owner" in text and "terminal: everyone" in text and "stop_run: drives" in text


def test_add_to_sequence_says_what_the_lock_would_refuse(tmp_path):
    """Jordan F045, Q007: Add to sequence took a scan Hands on the sample would refuse, while Run refused it."""
    rt = runtime(tmp_path)
    rt.hands_on("human (portal)")
    plan = "plan: my first IV\nsetup: {smu.output: on}\nsweep: {smu.V: [0, 0.5, 1]}\nmeasure: [smu.I]\n"
    said = rt.queue_run_now([plan], at_end=True, by="human (portal)")["message"]
    assert "it would be refused now: smu.output, smu.V: a person (portal) has hands on the sample" in said
    assert "checked again as it starts" in said
    said = rt.queue_add(plan)
    assert "it would be refused now" in said


# ------------------------------------------------------------------ the review of 0.3.63: the siblings of each fix

def test_asking_the_owner_says_whether_anything_reaches_them(tmp_path):
    """Review of 0.3.63: the PIN prompt's Ask toasted "Asked Prof. Adeyemi, the lab's owner." with no owner's email or
    webhook set: the notice sat only in this computer's list."""
    rt = with_roles(tmp_path, runtime(tmp_path), {"Prof. Adeyemi": "owner", "Wei Zhang": "operator"}, "Jordan Lee")
    said = rt.ask_owner("unlock Hands on the sample", "human (portal)")
    assert not said.startswith("asked")
    assert said.startswith("nothing is set up to reach Prof. Adeyemi, the lab's owner, away from this computer"), said
    sent = []
    rt.notifier._post = lambda url, data, headers: sent.append(url)
    rt.notifier.configure_owner("https://ntfy.example.org/owner-topic", None)
    assert rt.ask_owner("unlock Hands on the sample", "human (portal)") == \
        "asked Prof. Adeyemi, the lab's owner (by the webhook (ntfy.example.org))"
    end = time.time() + 5
    while not sent and time.time() < end:
        time.sleep(0.05)
    assert sent == ["https://ntfy.example.org/owner-topic"]


def test_every_pin_refusal_names_the_owner_on_every_route(tmp_path):
    """Review of 0.3.63: the approval page's 403 for a trainee's yes, the owner's notices' wrong PIN and the portal's
    unlock by someone other than the locker each passed on a refusal that named nobody, or left out who locked it."""
    rt = with_roles(tmp_path, runtime(tmp_path), {"Prof. Adeyemi": "owner", "Wei Zhang": "operator"}, "Jordan Lee")
    with pytest.raises(PermissionError, match=r"a trainee's yes needs an operator \(Wei Zhang\) or Prof\. Adeyemi, "
                                              r"the lab's owner: their name and password"):
        rt.vouched(None, None)
    with pytest.raises(PermissionError, match=r"that is not the lab owner's PIN \(Prof\. Adeyemi, the lab's owner, "
                                              r"has it; 4 more wrong tries lock it for 5 minutes\)"):   # Q066
        rt.vouched(None, "1111")
    with pytest.raises(PermissionError, match=r"this needs the lab owner's PIN: ask Prof\. Adeyemi, the lab's owner, "
                                              r"to type it here"):
        rt.roles.set_notify(None, rt.owner, None, "Prof. Adeyemi")
    from labharness.accounts import pin_refusal
    once = pin_refusal("that is not the lab owner's PIN", rt.roles)
    assert pin_refusal(once, rt.roles) == once   # passed on again, said once


def test_the_portals_unlock_from_another_tab_needs_the_pin_and_says_who_locked_it(tmp_path):
    """Review of 0.3.63: without accounts, any browser on the Kelvin computer unlocked a portal lock without the PIN
    ("the same portal session" read as the portal in this Kelvin run); and the portal's own early PIN check answered
    403 without the line that whoever locked it unlocks it without the PIN."""
    from labharness.agent.approval import WebApprover
    from labharness.agent.runtime import LabRuntime
    rt = LabRuntime(build_virtual_lab(seed=1), WebApprover(timeout=5), tmp_path / "data")
    client, h = portal(tmp_path, rt)
    with client:
        assert client.post("/api/owner-pin", json={"pin": "2468"}, headers=h).json() == {"set": True}
        r = client.post("/api/hands", json={"on": True, "page": "tab-a"}, headers=h)
        assert r.status_code == 200 and "page" not in r.json()["hands_on"]
        assert "page" not in client.get("/api/state", headers=h).json()["hands_on"]
        r = client.post("/api/hands", json={"on": False, "page": "tab-b"}, headers=h)   # another tab, same computer
        assert r.status_code == 403 and r.json()["pin"] and rt.hands is not None
        assert "this needs the lab owner's PIN: ask the lab owner to type it here; whoever locked it unlocks it " \
            "without the PIN from where they locked it (the same browser tab of the portal)" in r.json()["error"]
        r = client.post("/api/hands", json={"on": False, "page": "tab-a"}, headers=h)   # the tab that locked it
        assert r.status_code == 200 and rt.hands is None
