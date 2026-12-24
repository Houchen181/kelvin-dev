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
    from labharness.configversions import ConfigVersions
    rt = build_runtime(build_virtual_lab(seed=1), ScriptedApprover([True] * 5), tmp_path / "data", home)
    try:
        assert isinstance(rt.owner, OwnerPin) and isinstance(rt.roles, LabRoles)
        assert rt.lab_memory_dir == home and rt.cards_dir == home / "cards"
        assert rt.labview_map == home / "labview-map.yaml"
        # the lab config the app keeps, as the app has it (review of 0.3.61: home and versions were the app's alone,
        # so the harness said "this Kelvin keeps no lab config" where the app adds the instrument)
        assert rt.home == home and isinstance(rt.versions, ConfigVersions) and rt.versions.home == home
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
    assert "keeps_config=False" in src   # the lab config is the app's to keep
    pytest.importorskip("starlette")
    from labharness.web import app
    src = inspect.getsource(app.create_app)
    assert "wiring.wire(" in src and "wiring.start(" in src and "keeps_config=True" in src
    assert "OwnerPin(" not in src and "LabRoles(" not in src and ".start_watching()" not in src
    assert "runtime.home =" not in src and "ConfigVersions(" not in src   # the lab config's too (wire)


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
    ("Kelvin (agent)", "Kelvin's AI"),   # the config history's, as the owner's notice and the portal say it
    # a portal chat's stop_run names its chat: the title is the person's own words (review of 0.3.61)
    ("agent (in “Ask the agent about human error”)", "Kelvin's AI (in “Ask the agent about human error”)"),
    ('agent (in "agent notes")', "Kelvin's AI (in \"agent notes\")"),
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

WHO_STOPPED = re.compile(r"pressed stop|stopped by a person|a person stopped", re.I)
# the one sentence for who stopped (approval.stop_said, the gate's own word for a stop with no why) and what keeps
# it; the internal Rehearsal.ended key (never shown); the gate's note on a card a stop declined as it was asked
# (gate.py, safety's: a stop with no why is a person's by its contract); a chat's own Stop, always a person's
# (runtime.py's is LabRuntime._press_stop's, with the person's reason when they give one: Q060)
STOP_WORDS_ALLOWED = {("approval.py", '"a person pressed Stop"'), ("runtime.py", '"%s pressed Stop%s"'),
                      ("scriptrun.py", '"stopped by a person"'), ("vicheck.py", '"stopped by a person"'),
                      ("runtime.py", '"stopped by a person"'), ("gate.py", '"a person pressed Stop"'),
                      ("agent.py", '"stopped: the person pressed stop while this was still running. Kelvin ends it '
                                   'as soon as the lab "'), ("agent.py", '"not run: the user pressed stop"')}


def test_who_stopped_is_decided_in_one_place():
    """The class (F056 and the review of 0.3.61): nothing Kelvin says claims who stopped it but approval.stop_said, in
    any module: a driver's "stopped by a person while it waited", a wait's "a person pressed stop", a rehearsal's "a
    person stopped it", a survey's "stopped by a person" were each said of stop_run's Stop, an interlock's, a skip
    and a cancelled call too. Every stop the runtime and the portal make goes through LabRuntime.abort, which keeps
    who made it."""
    import io
    import tokenize
    src = Path(__file__).resolve().parents[1] / "src" / "labharness"
    claims = []
    for path in sorted(src.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for t in tokenize.generate_tokens(io.StringIO(text).readline):
            if t.type == tokenize.STRING and not t.string.startswith(('"""', "r\"\"\"")) and WHO_STOPPED.search(
                    t.string) and (path.name, t.string) not in STOP_WORDS_ALLOWED:
                claims.append("%s:%d %s" % (path.relative_to(src), t.start[0], t.string))
    assert not claims, claims
    for rel in ("agent/runtime.py", "web/agent.py"):   # the runtime's and the portal's stops: abort, saying who
        aborts = [n for n, line in enumerate((src / rel).read_text(encoding="utf-8").splitlines(), 1)
                  if "request_abort(" in line and not line.lstrip().startswith("#")]
        assert len(aborts) == 1, (rel, aborts)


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
        assert [line.split(" ", 1)[1] for line in lines] == [   # nothing was going: never "stopped ..." (0.3.63)
            "Kelvin's AI: Stop, with nothing going to stop (asked: stop it, I want to rewire)",
            "a person (portal): Stop, with nothing going to stop"], lines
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
    from labharness.clock import ScaledClock
    from simlab import build_virtual_lab
    # real time sped up 20x, so the first plan (40 points, 2 s settle: 80 s) runs ~4 s and is still going when the
    # stop comes; on the simulated clock it ended at once and a slow runner saw the whole queue finish first
    rt = LabRuntime(build_virtual_lab(clock=ScaledClock(20), seed=1), ScriptedApprover([True] * 20), tmp_path / "data")
    rt.auto_report = "off"
    try:
        slow = "plan: slow_leak\nsweep: {smu.V: {from: 0, to: 0.5, points: 40}}\nsettle: 2\nmeasure: [smu.I]\n"
        assert rt.queue_add(slow).startswith("added")
        assert rt.queue_add(PLAN).startswith("added")
        assert rt.queue_start(by="agent").startswith("queue started")
        end = time.time() + 30
        while not (rt.live and rt.live.get("status") == "running") and time.time() < end:
            time.sleep(0.05)
        assert rt.live and rt.live.get("status") == "running" and rt.queue.state == "running", (rt.live, rt.queue.state)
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
    # the person who approved it is its operator, Kelvin's AI what submitted it (0.3.63: Prof. Adeyemi's W019)
    assert "operator Mei (portal); submitted by Kelvin's AI" in prov and no_agent(prov), prov
    part = rt._collector().run(run, events)
    assert any("approved by Mei (portal)" in text for _, text in part.events), part.events
    assert (part.operator, part.submitted) == ("Mei (portal)", "Kelvin's AI") and \
        all(no_agent(text) for _, text in part.events), part.events
    digest = rt.digest("1d")
    mine = [line for line in digest.splitlines() if "approved by Mei (portal)" in line and "Run plan iv_mei" in line]
    assert mine, digest
    # which drive away from safe the yes allowed, as provenance says it (review of 0.3.61: the title alone)
    assert "; it allowed smu.V: now 0 V, plan uses 0 … 500 mV" in mine[-1], mine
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


# ------------------------------------------------------------------ the review of 0.3.61: one test per finding

LONG = "plan: slow_long\nsweep: {smu.V: {from: 0, to: 0.5, points: 200}}\nsettle: 2\nmeasure: [smu.I]\n"


def plain(tmp_path, answers=20):
    """A runtime on real time sped up 20x: a slow plan (LONG: 400 s) is still running when a test stops, skips or
    pauses it, as a person's would be; on the simulated clock it could end first on a slow runner."""
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from labharness.clock import ScaledClock
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(clock=ScaledClock(20), seed=1), ScriptedApprover([True] * answers),
                    tmp_path / "data")
    rt.auto_report = "off"
    return rt


def running(rt, points=1, seconds=30):
    """Until a run measures (its live view has `points` points), or seconds pass."""
    end = time.time() + seconds
    while time.time() < end:
        live = rt.live or {}
        if live.get("status") == "running" and (live.get("done") or 0) >= points:
            return True
        time.sleep(0.02)
    return False


@pytest.mark.parametrize("reason", ["stop requested", "stopped by Kelvin's AI at a person's request"])
def test_a_stop_a_person_asked_for_is_never_told_to_rerun(reason):
    """Review (high): stop_run's run reads "stopped by Kelvin's AI at a person's request", which the next step took
    for a fault ("Fix the cause of the stop, then rerun the remaining range"); a person's Stop read "Stopped on
    request" (docs/data.md: after a person pressed Stop, it never asks to rerun)."""
    from labharness.analysis import _next_step
    said = _next_step({"y": "smu.I", "kind": "flat", "flags": []}, [],
                      meta={"status": "aborted", "reason": reason, "points": 26})
    assert said.startswith("Stopped on request after 26 points"), said


def test_a_run_stop_run_ended_is_stopped_on_request(tmp_path):
    """The journey: a slow plan, then stop_work ("stop it, I want to rewire"), as the reviewer ran it."""
    pytest.importorskip("numpy")
    from labharness import rundata
    rt = plain(tmp_path)
    try:
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("said", rt.run(LONG)), daemon=True)
        t.start()
        assert running(rt, 2), rt.live
        rt.stop_work("stop it, I want to rewire")
        t.join(120)
        rec = rundata.load(rt._run_dir(run_id(out["said"])), with_rows=False)
        assert rec.meta["reason"] == "stopped by Kelvin's AI at a person's request", rec.meta
        assert rec.analysis["next"].startswith("Stopped on request after"), rec.analysis
    finally:
        rt.close_instruments(5)


def test_approvals_never_push_a_safety_event_out_of_the_digest(tmp_path):
    """Review: the week's alarm, then a day of approved runs: 'safety and approvals' showed 16 approvals and '… 1
    before these', the alarm only counted. Safety events and approvals each keep their own latest lines."""
    from labharness.agent.runtime import DIGEST_APPROVALS
    rt = plain(tmp_path)
    try:
        rt.gate.log.write("alarm", by="watch", text="tc.T_sample above 10 K under magnet.B (interlock)")
        for n in range(DIGEST_APPROVALS + 8):
            rt.gate.log.write("ask", by="agent", answer="approved", note="approved by Mei (portal) at 10:%02d:00" % n,
                              request="Run plan p%d: 3 points\n  - smu.V: now 0 V, plan uses 0 … 0.5 V" % n)
        digest = rt.digest("1d")
        safety = digest.split("- safety and approvals:")[1]
        assert "ALARM: tc.T_sample above 10 K under magnet.B (interlock)" in safety, digest
        assert safety.count("approved by Mei") == DIGEST_APPROVALS and "Run plan p%d" % (DIGEST_APPROVALS + 7) in safety
        assert "… 8 approvals before these (activity lists them)" in safety, digest
    finally:
        rt.close_instruments(5)


def test_the_digest_cuts_a_runs_cited_result_at_a_word(tmp_path):
    """Review (F082's class): each sample's cited result was found[:120], cut mid-word with no '…'."""
    from labharness import rundata
    rt = plain(tmp_path)
    try:
        rid = run_id(rt.run(PLAN))
        long = ("smu.I vs smu.V stays inside the instrument's noise floor across the whole sweep from zero to half a "
                "volt, leak below detection everywhere. Next")
        rundata.set_analysis(rt._run_dir(rid), {"assessment": long, "series": []})
        rt._catalog = None
        line = next(x for x in rt.digest("1d").splitlines() if rid in x)
        said = line.split(": ", 1)[1]
        assert said.endswith("…") and long.startswith(said[:-1]) and long[len(said) - 1] in " ,", line
    finally:
        rt.close_instruments(5)


def test_a_skip_or_a_cancel_never_names_an_earlier_stop(tmp_path):
    """Review: who stopped was kept only by stop and stop_run, so after a Skip or a client's cancel stop_said named
    whoever had pressed Stop before ("Ada pressed Stop", hours old, with Bob signed in), and the calls waiting for
    the lab and the queue's marks said so. Every stop the runtime makes says what it was."""
    from labharness.agent.runtime import ClientCall
    rt = plain(tmp_path)
    try:
        rt.use_user("Ada", tmp_path / "ada")
        rt.stop(by="human (portal)")
        assert rt.stop_said() == "Ada pressed Stop"
        rt.use_user("Bob", tmp_path / "bob")
        call = ClientCall("wait")
        rt._holder = call   # the call that has the lab, cancelled by its client
        rt.cancel_call(call)
        assert rt.stop_said() == "the MCP client cancelled the call that had the lab"
        call = ClientCall("wait")
        call.chat, rt._holder = "c1", call   # a portal chat's Stop of its own call
        rt.cancel_call(call)
        assert rt.stop_said() == "Bob stopped a chat's call"
        rt._holder = None
        rt.gate.request_abort("the interlock on magnet.B (it needs tc.T_sample < 10 K)")   # the monitor's own
        assert rt.stop_said().startswith("it was stopped by the interlock on magnet.B")
        assert rt.queue_add(LONG).startswith("added") and rt.queue_add(PLAN).startswith("added")
        assert rt.queue_start(by="human").startswith("queue started")
        assert running(rt), rt.live
        assert rt.queue_skip(1, by="human").startswith("skipping slow_long")
        assert rt.stop_said() == "Bob skipped the item that was running"
        rt._queue_thread.join(120)
        assert rt.queue.items[0].message == "skipped by Bob", rt.queue.items[0].message
    finally:
        rt.close_instruments(5)


def test_a_wait_ended_by_stop_run_or_an_interlock_says_which(tmp_path):
    """Review: a wait any stop ended said "a person pressed stop" (stop_run's, an interlock's too)."""
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from labharness.clock import RealClock
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(clock=RealClock(), seed=1), ScriptedApprover([]), tmp_path / "data")
    try:
        for stop, said in ((lambda: rt.stop_work("enough"), "Kelvin's AI stopped the lab at a person's request"),
                           (lambda: rt.gate.request_abort("a watch (tc.T_sample above 10 K)"),
                            "it was stopped by a watch (tc.T_sample above 10 K)")):
            threading.Timer(0.5, stop).start()
            got = rt.wait(30)
            assert got.startswith("stopped after") and got.endswith(": " + said), got
    finally:
        rt.close_instruments(5)


def test_stop_said_reads_who_the_runtime_kept_with_the_stop():
    """The one sentence a reply, a queue's mark, a wait, a rehearsal (scriptrun.rehearse, through the lab's gate) and
    a VI's check say: what the runtime kept with the stop it made (LabRuntime.abort), else the gate's own words."""
    from labharness import ScriptedApprover
    from labharness.agent.approval import AI_STOP, stop_said
    from labharness.eventlog import EventLog
    from labharness.gate import SafetyGate
    from simlab import build_virtual_lab
    lab = build_virtual_lab(seed=1)
    gate = SafetyGate(lab, ScriptedApprover([]), EventLog(None, lab.clock))
    gate.request_abort()
    assert stop_said(gate) == "a person pressed Stop"   # the gate's own: a stop with no why is a person's
    gate.said_stop = (gate.stop_generation + 1, "Kelvin's AI stopped the lab at a person's request")   # as abort
    gate.request_abort(AI_STOP)
    assert stop_said(gate) == "Kelvin's AI stopped the lab at a person's request"
    gate.request_abort("the interlock on magnet.B")   # a later stop the runtime didn't make: never the words before
    assert stop_said(gate) == "it was stopped by the interlock on magnet.B"


def test_a_runs_report_names_who_kept_or_accepted_a_fit_in_words():
    """Review: the run's report read "Kept fit ... kept by agent for ada" and "accepted by agent for ada"."""
    from labharness.reports import collect
    said = collect._fit_words({"fit": {"model": "linear"}, "accepted": {"by": "agent", "account": "ada",
                                                                        "at": "2026-12-23T10:20:00"}})
    assert "accepted by Kelvin's AI for ada on Dec 23, 10:20" in said and no_agent(said), said
    assert collect._stamp("human (portal)", "ada", "") == "by ada"   # her own: by her name
    assert collect._stamp("agent", None, "") == "by Kelvin's AI"


@pytest.mark.parametrize("by, account, said", [
    ("agent", "Ada", "Kelvin's AI for Ada"), ("agent", None, "Kelvin's AI"), ("human", "Ada", "Ada"),
    ("human (portal)", None, "a person (portal)"), (None, "Ada", "Ada"),
    ("Kelvin (agent)", "Ada", "Kelvin's AI for Ada"),
])
def test_who_did_it_is_said_with_whom_it_was_for(by, account, said):
    from labharness.agent.approval import done_by
    assert done_by(by, account) == said


def test_the_queue_says_who_paused_or_skipped_it_in_words(tmp_path):
    """Review: the AI's queue_skip and queue_pause read "queue: paused (paused by agent)", "[skipped] ... skipped by
    agent", and the queue's account "paused: paused by agent". The pause is kept as it was (the portal's Pausing
    and the take-back key on it) and said in words; a skip is said in words as it is made."""
    rt = plain(tmp_path)
    try:
        for text in (LONG, PLAN, PLAN.replace("iv_mei", "iv_other")):
            rt.queue_add(text)
        assert rt.queue_start(by="agent").startswith("queue started")
        assert running(rt), rt.live
        rt.queue_skip(1, by="agent")
        rt.queue_pause(by="agent")
        rt._queue_thread.join(120)
        text = rt._queue_text()
        assert "queue: paused (paused by Kelvin's AI)" in text and "skipped by Kelvin's AI" in text, text
        assert "paused: paused by Kelvin's AI" in text and no_agent(text), text
        assert rt.queue.reason == "paused by agent"   # as kept: what _pause_asked and the portal key on
        assert rt.queue.view()["reason_said"] == "paused by Kelvin's AI"
    finally:
        rt.close_instruments(5)
    js = (Path(__file__).resolve().parents[1] / "src" / "labharness" / "web" / "static" / "seq.js").read_text(
        encoding="utf-8")
    assert "const why = q.reason_said || q.reason" in js   # the Sequence's bar shows it in words


def test_a_samples_page_chains_procedures_and_the_owner_say_the_ai_in_words(tmp_path):
    """Review: "mounted by agent" (a sample's page, the device report), "recorded by agent" (measurement chains),
    procedure versions "by agent", the owner's safety notice "By Mei (operator), Kelvin (agent)", and the lab's
    memory's third name "an AI agent over MCP"."""
    from labharness import labmemory
    rt = plain(tmp_path)
    try:
        rt.mount(None, {"id": None, "name": "FA-07"}, by="agent")
        history = rt.sample_history("FA-07")
        assert "mounted by Kelvin's AI" in history and no_agent(history), history
        assert rt._mounts(rt.gate.log.events(), "FA-07")[-1][1] == "mounted by Kelvin's AI"
        rt.measurement_chain("setup", chain={"notes": "1 MOhm series resistor"}, by="agent")
        chain = rt.measurement_chain("setup")
        assert "(recorded by Kelvin's AI, " in chain and no_agent(chain), chain
        told = []
        rt.notifier.tell_owner = lambda title, text: told.append(text)
        rt.user = "Mei"
        rt._tell_owner(["added smu2"], "Kelvin (agent)")
        assert told and told[0].startswith("By Mei, Kelvin's AI at "), told
    finally:
        rt.close_instruments(5)
    assert labmemory.who("agent") == "Kelvin's AI over MCP" and labmemory.who("Kelvin", "ada") == \
        "Kelvin's AI, in ada's chat"


def test_a_tool_call_over_mcp_is_kept_as_the_ais(tmp_path):
    """Review (not so): 'over MCP, update_sample is recorded as a person's'. kelvin-mcp's and the harness's calls name
    their viewer by viewer_of, an AI over MCP (Viewer(model=...)), so the record keeps the AI: only a bare Viewer()
    (the server's start-up read of the lab's memory) is no AI. Pinned here so it stays so."""
    pytest.importorskip("mcp")
    import anyio
    from mcp import Client
    from labharness.agent.runtime import event_line
    from labharness.agent.server import build_server
    rt = plain(tmp_path)

    async def go():
        async with Client(build_server(rt)) as client:
            return await client.call_tool("update_sample", {"sample": "FA-07", "material": "graphene"})
    try:
        rt.mount(None, {"id": None, "name": "FA-07"}, by="human")
        anyio.run(go)
        e = [e for e in rt.gate.log.events() if e.get("type") == "sample"][-1]
        assert e["by"] == "agent" and event_line(e).split(" ", 1)[1].startswith("Kelvin's AI: kept sample FA-07"), e
    finally:
        rt.close_instruments(5)
