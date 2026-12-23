"""Round 3 (0.3.60, 2026-12-23), workstream W0: one way to build Kelvin (wiring.py) for the app, kelvin-mcp, the tests
and the persona harness; records that name who approved or stopped, never the internal operator name "agent"; the
digest's approvals; the ranges an approval allowed, in run_provenance. Class tests first (every event kind, every
asker, every stop path), then the journeys the personas took, then one regression test per finding."""
import inspect
import random
import re
import threading
import time
from pathlib import Path

import pytest

AGENT = re.compile(r"(?<![\w.:/-])agent(?![\w-])")   # the internal name as a word ("agents", "user-agent" aside)
PLAN = "plan: iv_mei\nsweep: {smu.V: {from: 0, to: 0.5, step: 0.25}}\nmeasure: [smu.I]\n"


def run_id(said):
    return re.search(r"run (\d{8}-\d{6}-\S+?)(?::| done| aborted| stopped)", said).group(1)


def no_agent(text):
    """The text without paths (a folder may be named anything), checked for the internal name."""
    return not AGENT.search(re.sub(r"\S*[/\\]\S*", "", str(text)))


@pytest.fixture
def home(tmp_path):
    return tmp_path / "Kelvin"


@pytest.fixture
def built(tmp_path, home):
    """Kelvin as an installation has it, a person (Mei, an operator) signed in, the owner (Prof) with a PIN; cards
    wait for a person's answer (WebApprover)."""
    from labharness.accounts import Accounts, LabRoles, OwnerPin
    from labharness.agent.approval import WebApprover
    from labharness.agent.wiring import build_runtime
    from simlab import build_virtual_lab
    home.mkdir(parents=True)
    accounts = Accounts(home)
    accounts.create("Prof", "owner-pw")
    accounts.create("Mei", "mei-pw")
    OwnerPin(home).set("2468")
    LabRoles(home).set({"Prof": "owner", "Mei": "operator"}, OwnerPin(home), "2468", None, accounts)
    rt = build_runtime(build_virtual_lab(seed=1), WebApprover(timeout=60), tmp_path / "lab", home, accounts=accounts)
    rt.auto_report = "off"
    rt.use_user("Mei", tmp_path / "mei")
    yield rt
    rt.approver.decline_all("test over")
    rt.stop_watching()
    rt.close_instruments(5)


def answered(rt, fn, *args, approve=True):
    """fn(*args) on a thread of its own, as a chat's call; its card answered by the person signed in, after it is
    shown (rt.answer, as the portal's Approve does). Returns (the call's reply, the card as shown)."""
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("said", fn(*args)), daemon=True)
    t.start()
    card = rt.approver.wait_for_pending(30)
    assert card is not None, "no card was shown"
    assert rt.answer(card["id"], approve, "human (portal)", "portal")
    t.join(120)
    return out.get("said"), card


# ------------------------------------------------------------------ the shared builder

def test_the_shared_builder_gives_an_installations_kelvin(tmp_path, home):
    """Tomás, Adeyemi: the harness built a LabRuntime of its own, with no monitor, no owner and no roles, so an
    interlock went unwatched and lab_status never said there was no owner's PIN. build_runtime is what the app and
    kelvin-mcp use: the watches run, the owner's PIN and the roles are there, the lab's memory is in Kelvin's folder."""
    from labharness import ScriptedApprover
    from labharness.accounts import LabRoles, OwnerPin
    from labharness.agent.wiring import build_runtime
    from simlab import build_virtual_lab
    rt = build_runtime(build_virtual_lab(seed=1), ScriptedApprover([True] * 5), tmp_path / "data", home)
    try:
        assert isinstance(rt.owner, OwnerPin) and isinstance(rt.roles, LabRoles)
        assert rt.lab_memory_dir == home and rt.cards_dir == home / "cards"
        assert rt.labview_map == home / "labview-map.yaml"
        assert rt._watching is not None and rt._watching.is_alive()
        end = time.time() + 20
        while not rt.monitor.watching() and time.time() < end:
            time.sleep(0.1)
        assert rt.monitor.watching(), "the monitor never looked at the lab"
        assert "no lab owner's PIN" in rt.lab_status()
    finally:
        rt.stop_watching()
        rt.close_instruments(5)


def test_the_app_and_the_mcp_server_wire_kelvin_through_the_builder():
    """The class: one place decides how a runtime is wired. Neither the app nor kelvin-mcp sets the owner, the roles
    or starts the watches itself any more, so a harness or a test built with wiring.py is the same Kelvin."""
    pytest.importorskip("mcp")
    from labharness.agent import server
    src = inspect.getsource(server.main)
    assert "build_runtime(" in src and "start(runtime)" in src
    assert "OwnerPin(" not in src and "LabRoles(" not in src and ".start_watching()" not in src
    pytest.importorskip("starlette")
    from labharness.web import app
    src = inspect.getsource(app.create_app)
    assert "wiring.wire(" in src and "wiring.start(" in src
    assert "OwnerPin(" not in src and "LabRoles(" not in src and ".start_watching()" not in src


def test_a_watch_goes_off_in_a_built_kelvin(tmp_path, home):
    """Tomás (F087): an interlock's condition broken under a run went unreported because nothing watched. With the
    builder the monitor looks at the lab: a watch whose condition holds raises its alarm without anyone asking."""
    from labharness import ScriptedApprover
    from labharness.agent.wiring import build_runtime
    from simlab import build_virtual_lab
    rt = build_runtime(build_virtual_lab(seed=1), ScriptedApprover([True] * 5), tmp_path / "data", home)
    try:
        rt.add_watch("tc.T_sample", above=-1000.0, note="always over")
        end = time.time() + 30
        while not list(rt.monitor.alarms) and time.time() < end:
            time.sleep(0.2)
        assert list(rt.monitor.alarms), "the watch never went off"
        assert "always over" in rt.lab_status() or "tc.T_sample" in rt.lab_status()
    finally:
        rt.stop_watching()
        rt.close_instruments(5)


# ------------------------------------------------------------------ who: the class, over every asker and event kind

@pytest.mark.parametrize("by, said", [
    ("agent", "Kelvin's AI"),
    ("human", "a person"),
    ("human (portal)", "a person (portal)"),
    ("human (approval page)", "a person (approval page)"),
    ("human (phone Pixel 7)", "a person (phone Pixel 7)"),
    ("queue (started by agent)", "queue (started by Kelvin's AI)"),
    ("queue (started by human (portal))", "queue (started by a person (portal))"),
    ("kelvin", "Kelvin"),
    ("plan: agent_sweep", "plan: agent_sweep"),
    ("script: agent.py", "script: agent.py"),
    ("sign-in", "sign-in"),
    (None, "?"),
])
def test_every_asker_is_said_in_words(by, said):
    from labharness.agent.approval import actor_text
    assert actor_text(by) == said


def _event_kinds():
    from labharness.agent.runtime import DIGEST_SAFETY
    from labharness.reports.collect import LOG_TYPES
    return sorted(DIGEST_SAFETY | LOG_TYPES | {"answer", "left_on", "approval_mode", "config_version",
                                               "call_cancelled", "export", "instrument_removed", "watch"})


@pytest.mark.parametrize("kind", _event_kinds())
def test_no_record_line_says_agent(kind):
    """Every kind of event the record, the digest and a report's log say, asked or done by Kelvin's AI, names it in
    words: the record line (event_line), the report's log line (Collector._line), the provenance line (_ask) and the
    activity line."""
    from labharness import provenance
    from labharness.agent.runtime import event_line
    from labharness.reports.collect import Collector
    e = {"type": kind, "by": "agent", "wall": "2026-12-23T10:17:37.000", "plan": "gate_sweep_FA07", "run": "r1",
         "reason": "plan invalid", "request": "Run plan gate_sweep_FA07: 41 points\n  - smu.V: now 0 V, plan uses "
         "0 … 1.5 V", "answer": "approved", "status": "done", "points": 3, "steps": ["smu.V → 0 V"], "mode": "auto",
         "text": "x", "message": "x"}
    assert no_agent(event_line(e)), event_line(e)
    c = Collector(None, None, lambda r: None, lambda: [], event_line)
    assert no_agent(c._line(e)[1]), c._line(e)
    if kind == "ask":
        assert no_agent(provenance._ask(e)) and "asked by Kelvin's AI" in provenance._ask(e)
    out = provenance.activity([e], since="2026-12-23", until="2026-12-23T23:59",
                              now=__import__("datetime").datetime(2026, 12, 23, 12))
    assert no_agent(out), out


def test_a_refused_command_names_its_sender_in_words_in_every_record():
    """The day's ELN record, a report's lab log and activity said 'agent: refused: interlock ...' (Adeyemi)."""
    from labharness import eln, provenance
    from labharness.agent.runtime import event_line
    from labharness.reports.collect import Collector, refused_command
    e = {"type": "command", "action": "refused", "by": "agent", "wall": "2026-12-23T10:19:33.000",
         "target": "tc.setpoint", "value": 15, "message": "refused: interlock: magnet.B (now 500 mT) needs tc.T_sample "
         "< 10"}
    assert refused_command(e)
    day = eln._day_log([e], "2026-12-23", event_line)
    assert day == ["10:19:33 Kelvin's AI: refused: interlock: magnet.B (now 500 mT) needs tc.T_sample < 10"], day
    out = provenance.activity([e], since="2026-12-23", now=__import__("datetime").datetime(2026, 12, 23, 12))
    assert "Kelvin's AI: refused: interlock" in out and no_agent(out), out
    assert no_agent(Collector(None, None, lambda r: None, lambda: [], event_line)._line(e)[1])


def test_who_asked_a_refused_or_declined_run_is_never_read_as_who_declined_it():
    """Adeyemi's digest read '10:17:03 agent: plan gate_sweep_FA07 declined': the AI asked, a person declined."""
    from labharness.agent.runtime import event_line
    line = event_line({"type": "run_declined", "by": "agent", "wall": "2026-12-23T10:17:03", "plan": "gate_sweep_FA07"})
    assert line == "10:17:03 plan gate_sweep_FA07 declined (asked by Kelvin's AI)", line
    line = event_line({"type": "run_refused", "by": "agent", "wall": "2026-12-23T10:17:03", "plan": "p",
                       "reason": "plan invalid: x"})
    assert line == "10:17:03 plan p refused (asked by Kelvin's AI): plan invalid: x", line


# ------------------------------------------------------------------ stops: one sentence for who stopped

def test_who_stopped_is_decided_in_one_place():
    """The class (F056): every reply and queue mark that says a Stop came says who made it through stop_said, never
    a literal 'a person pressed Stop' that is wrong for stop_run's Stop and for an interlock's."""
    import io
    import tokenize
    from labharness.agent import runtime
    said = [t.string for t in tokenize.generate_tokens(io.StringIO(inspect.getsource(runtime)).readline)
            if t.type == tokenize.STRING and not t.string.startswith('"""')]   # what it says, not its comments
    assert not [s for s in said if "pressed Stop" in s and s != '"%s pressed Stop"'], said


def test_stop_said_names_the_ai_the_person_or_the_interlock(tmp_path):
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 5), tmp_path / "data")
    try:
        rt.stop_work("stop it, I want to rewire")
        assert rt.stop_said() == "Kelvin's AI stopped the lab at a person's request"
        assert rt.gate.stop_words() == "stopped by Kelvin's AI at a person's request"
        rt.stop(by="human (portal)")
        assert rt.stop_said() == "a person pressed Stop"
        lines = [rt.sample_event_line(e) for e in rt.gate.log.events() if e.get("type") == "stop"]
        assert [line.split(" ", 1)[1] for line in lines] == [
            "Kelvin's AI: stopped the current ramp or plan (asked: stop it, I want to rewire)",
            "a person (portal): stopped the current ramp or plan"], lines
        rt.use_user("Ada", tmp_path / "ada")
        rt.stop(by="human (portal)")
        assert rt.stop_said() == "Ada pressed Stop"
        rt.gate.request_abort("the interlock on magnet.B (it needs tc.T_sample < 10 K)")
        assert rt.stop_said().startswith("it was stopped by the interlock on magnet.B")
    finally:
        rt.close_instruments(5)


def test_a_queue_stopped_through_stop_run_says_the_ai_stopped_it(tmp_path):
    """Alex (F056): stop_run while his queue ran: 'queue: paused (stopped by agent)', and the script it was starting
    marked 'a person pressed Stop'."""
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 20), tmp_path / "data")
    rt.auto_report = "off"
    try:
        slow = "plan: slow_leak\nsweep: {smu.V: {from: 0, to: 0.5, points: 40}}\nsettle: 2\nmeasure: [smu.I]\n"
        assert rt.queue_add(slow).startswith("added")
        assert rt.queue_add(PLAN).startswith("added")
        assert rt.queue_start(by="agent").startswith("queue started")
        end = time.time() + 30
        while not (rt.live and rt.live.get("status") == "running") and time.time() < end:
            time.sleep(0.05)
        said = rt.stop_work("stop it, I want to rewire")
        rt._queue_thread.join(60)
        assert rt.queue.reason == "stopped by Kelvin's AI", rt.queue.reason
        assert no_agent(said) and no_agent(rt._queue_text()), (said, rt._queue_text())
        assert "a person pressed Stop" not in rt._queue_text()
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ approved ranges, the digest's approvals, cuts

def test_card_drives_reads_what_a_yes_allowed():
    from labharness.agent.approval import card_drives
    card = ("Run script gate_leak.py?\n  - gate_leak.py runs with this computer's Python\n  - smu.V: now 0 V, the "
            "script uses 0 … 2 V, as asked (drives); ramp 0.5 V/s\n  - smu.output: now off, the script uses on\n  - It "
            "does nothing else")
    assert card_drives(card) == ["smu.V: now 0 V, the script uses 0 … 2 V, as asked (drives)",
                                 "smu.output: now off, the script uses on"]
    assert card_drives("Approve drive change on smu?\n  - smu.V 0 V → 1 V") == []


def test_provenance_says_the_ranges_a_scripts_approval_allowed():
    """Alex (F092): 'its approval: Run script gate_leak.py?: approved; asked by agent', the card's 'smu.V ... 0 … 2 V,
    as asked (drives)' nowhere in it."""
    from labharness import provenance
    own = {"type": "ask", "wall": "2026-12-23T10:00:00.100", "by": "agent", "answer": "approved",
           "note": "approved by Alex (portal) at 10:00:00",
           "request": "Run script gate_leak.py?\n  - gate_leak.py runs with this computer's Python\n  - smu.V: now 0 "
                      "V, the script uses 0 … 2 V, as asked (drives); ramp 0.5 V/s (~4 s)"}
    meta = {"plan": "gate_leak.py", "script": "C:/lab/gate_leak.py", "started": "2026-12-23T10:00:00.200",
            "finished": "2026-12-23T10:00:09.000"}
    lines = provenance._run_events(meta, {}, [own])
    assert lines == ["10:00:00 its approval: Run script gate_leak.py?: approved by Alex (portal) at 10:00:00; asked by "
                     "Kelvin's AI; it allowed smu.V: now 0 V, the script uses 0 … 2 V, as asked (drives)"], lines


@pytest.mark.parametrize("seed", range(6))
def test_at_word_never_cuts_a_word(seed):
    from labharness.agent.runtime import at_word
    rng = random.Random(seed)
    words = ["smu.V", "-8", "V", "is", "outside", "device", "FA-hBN-07", "(graphene/hBN,", "20", "nm", "limits",
             "[-6,", "6]", "the", "protection", "a", "person", "set", "for", "mounted"]
    for _ in range(200):
        text = " ".join(rng.choice(words) for _ in range(rng.randint(1, 60)))
        most = rng.randint(20, 240)
        cut = at_word(text, most)
        assert len(cut) <= most
        if cut == text:
            continue
        assert cut.endswith("…")
        head = cut[:-1]
        assert text.startswith(head) and (text[len(head)] in " ,;:" or " " not in text[:most - 1]), (text, most, cut)


def test_the_digest_cuts_no_safety_line_mid_word(tmp_path):
    """Adeyemi (F082): '... (the protection a person set for the mounted d'."""
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 5), tmp_path / "data")
    try:
        reason = ("plan invalid: sweep: smu.V -8 V is outside device FA-hBN-07 (graphene/hBN, 20 nm hBN gate) limits "
                  "[-6, 6] V (the protection a person set for the mounted device; change it in the device's record if "
                  "the sample can take more, or sweep within it)")
        rt.gate.log.write("run_refused", by="agent", plan="gate_sweep_FA07", reason=reason)
        digest = rt.digest("1d")
        line = next(x for x in digest.splitlines() if "gate_sweep_FA07" in x)
        assert line.endswith("…") and " d…" not in line, line
        full = rt.sample_event_line([e for e in rt.gate.log.events() if e.get("type") == "run_refused"][-1])
        head = line.strip()[6:-1]
        assert full.startswith(head) and full[len(head)] == " ", (line, full)
        assert no_agent(digest), digest
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ the journey: a named person's yes, everywhere

def test_a_named_persons_yes_is_in_the_record_provenance_report_and_digest(built):
    """Adeyemi (F047) and the brief: an approval answered by a signed-in person is kept with their name in the event
    log, run_provenance, the run's report and the digest; the internal name never shows; the digest lists the
    approval (F046) and provenance the range it allowed (F092)."""
    rt = built
    said, card = answered(rt, rt.run, PLAN)
    run = run_id(said)
    events = rt.gate.log.events()
    answer = [e for e in events if e.get("type") == "answer"]
    assert answer and answer[-1]["account"] == "Mei" and answer[-1]["answer"] == "approved", answer
    ask = [e for e in events if e.get("type") == "ask" and e["request"].startswith("Run plan iv_mei")][-1]
    assert ask["note"].startswith("approved by Mei (portal) at "), ask
    prov = rt.run_provenance(run)
    assert "approved by Mei (portal)" in prov and "asked by Kelvin's AI" in prov, prov
    assert "it allowed smu.V: now" in prov, prov
    assert "started by Kelvin's AI" in prov and no_agent(prov), prov
    part = rt._collector().run(run, events)
    assert any("approved by Mei (portal)" in text for _, text in part.events), part.events
    assert part.operator == "Kelvin's AI" and all(no_agent(text) for _, text in part.events), part.events
    digest = rt.digest("1d")
    assert any("approved by Mei (portal)" in line and "Run plan iv_mei" in line for line in digest.splitlines()), \
        digest
    assert no_agent(digest), digest


def test_a_drive_change_a_person_approved_by_hand_is_in_the_digest(built):
    """Adeyemi (F046): a student's own change away from safe (output on, V 0 -> 1.5 V, approved) wasn't in the
    week's 'safety and approvals' at all."""
    rt = built
    said, card = answered(rt, rt.set, "smu", "V", 1.5)
    assert "1.5" in said, said
    digest = rt.digest("1d")
    mine = [line for line in digest.splitlines() if "smu.V 0 V → 1.5 V" in line]
    assert mine and "approved by Mei (portal)" in mine[-1], digest


def test_kelvins_own_yes_to_what_drives_nothing_stays_out_of_the_digest():
    from labharness.agent.runtime import digest_approval
    own = {"type": "ask", "answer": "auto-approved", "note": "drives nothing: trying a card",
           "request": "Try card x on GPIB0::5?\n  - reads only"}
    assert not digest_approval(own)
    assert digest_approval({"type": "ask", "answer": "approved", "request": "Run plan p: 3 points"})
    assert not digest_approval({"type": "ask", "answer": "declined", "request": "Run plan p: 3 points"})


def test_an_annotation_names_the_person_and_that_the_ai_wrote_it():
    """Adeyemi (F047): her own annotation read '... (Kelvin, 2026-12-23 10:20)'."""
    from labharness import runnotes
    note = {"at": "2026-12-23T10:20:00", "by": "agent", "account": "Adeyemi", "text": "show this at group meeting"}
    assert runnotes.line(note) == "show this at group meeting (Adeyemi, through Kelvin's AI, 2026-12-23 10:20)"
    assert runnotes.line(dict(note, account=None)).endswith("(Kelvin's AI, 2026-12-23 10:20)")
    assert runnotes.line(dict(note, by="human")).endswith("(Adeyemi, 2026-12-23 10:20)")


def test_docs_say_records_name_kelvins_ai():
    text = (Path(__file__).resolve().parents[1] / "docs" / "safety.md").read_text(encoding="utf-8")
    assert "asked by agent" not in text and "asked by Kelvin's AI" in text
