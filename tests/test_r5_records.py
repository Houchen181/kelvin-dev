"""Records II (0.3.63): who did what, and why, truly, in every record and view.

Round 4's people read "a person (portal)" for their own acts while signed in, "Kelvin's AI: preflight ok" for a Run of
theirs Kelvin refused, an approval two or three times in the ELN's day record, no reason for a decline anywhere, the
ramp rate a run found instead of the one it ran at, and "Operator: Kelvin's AI" in the ELN. One rule decides each fact
(approval.actor_text, provenance.together and operator_of, engine.ramp_rates, rundata.seal_files and series_label);
these tests check it the way the class showed up: a matrix of who x what x where, then each persona's journey."""
import importlib.util
import json
import re
import sqlite3
import threading
from pathlib import Path

import pytest

PIN = "2468"
GATE = ("plan: gate_sweep\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 1, step: 0.5}}\nmeasure: [smu.I]\n"
        "after: {smu.V: 0, smu.output: off}\n")


def lab_runtime(tmp_path, approver=None, user=None, envelope=False):
    """A Kelvin on the simulated lab with an owner's PIN (auto mode takes it), the person signed in as the app does."""
    from labharness import ScriptedApprover
    from labharness.accounts import OwnerPin
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab, demo_envelope
    lab = build_virtual_lab(seed=1)
    rt = LabRuntime(lab, approver if approver is not None else ScriptedApprover([True] * 200), tmp_path / "data",
                    demo_envelope(lab) if envelope else None)
    rt.owner = OwnerPin(tmp_path / "Kelvin-home")
    rt.owner.set(PIN)
    rt.auto_report = "off"
    if user:
        rt.use_user(user, tmp_path / re.sub(r"\W+", "_", user))
    return rt


def answering(rt, approve, reason="", by="human (portal)", channel="portal"):
    """A person answers the next card as the portal does (rt.answer), with their reason when they give one."""
    done = {}

    def go():
        asked = rt.approver.wait_for_pending(timeout=10)
        done["ok"] = bool(asked) and rt.answer(asked["id"], approve, by, channel, reason=reason)
    t = threading.Thread(target=go, daemon=True)
    t.start()
    return t, done


def run_id(said):
    return re.search(r"run (\d{8}-\d{6}-\S+?)(?::| done| aborted| stopped)", said).group(1)


def day_log(rt):
    """The ELN's day record of today, its lines."""
    from labharness import eln
    text = Path(eln.export(rt, day="today")["path"]).read_text(encoding="utf-8")
    return text.split("## The day's lab record", 1)[1].splitlines()


# ------------------------------------------------------------------ class 1: one actor rule, every act, every view

# a person's act in the portal, the kind of event it writes and the words its line says it by
ACTS = [("hands_on", lambda rt: rt.hands_on("human (portal)"), "Hands on the sample:"),
        ("hands_off", lambda rt: rt.hands_off("human (portal)", pin=PIN), "Hands on the sample unlocked"),
        ("mount", lambda rt: rt.mount(None, {"id": "D7", "name": "D7"}, by="human (portal)"), "mounted"),
        ("approval_mode", lambda rt: rt.set_approval_mode("auto", "human (portal)", pin=PIN), "auto mode on"),
        ("bring_to_safe", lambda rt: rt.bring_to_safe(by="human (portal)"), "Bring to safe"),
        ("stop", lambda rt: rt.stop("human (portal)"), "Stop, with nothing going")]


@pytest.mark.parametrize("who", ["Jordan Patel", None])
def test_every_view_names_the_person_who_acted(tmp_path, who):
    """The class (Jordan F097/F100/F181/Q005/Q014, Prof. Adeyemi F136/F213/F215/F320/Y025/Q065): a person's act is
    named by the signed-in account in every view (the record, Activity, the digest, recent_events, the ELN's day record
    and the Lab panel), "a person (portal)" only where nobody is signed in, and never Kelvin's AI."""
    from labharness.agent.runtime import event_line
    from labharness.eventlog import by_person
    rt = lab_runtime(tmp_path, user=who)
    try:
        for _, act, _ in ACTS:
            act(rt)
        said = "%s (portal)" % who if who else "a person (portal)"
        events = rt.gate.log.events()
        persons = [e for e in events if by_person(e.get("by"))]
        assert persons and all(e.get("account") == who for e in persons), persons   # the record keeps who, always
        views = {"record": [event_line(e) for e in events], "activity": rt.activity(since="1h").splitlines(),
                 "digest": rt.digest("1d").splitlines(), "recent_events": rt.events(200).splitlines(),
                 "eln": day_log(rt), "panel": rt.panel_events(rt.latest_events())}
        for view, lines in views.items():
            for kind, _, words in ACTS:
                mine = [line for line in lines if words in line]
                assert mine, (view, kind, lines)
                assert all(said in line and "Kelvin's AI" not in line for line in mine), (view, kind, mine)
                if who:
                    assert not any("a person" in line for line in mine), (view, kind, mine)
    finally:
        rt.close_instruments(5)


def test_hands_on_and_auto_mode_say_whose_in_refusals_the_banner_and_lab_status(tmp_path):
    """Jordan F217 ("human has hands on the sample") and Prof. Adeyemi F215, Sam Q141: the refusal, the Lab panel's
    banner and lab_status name the person, and auto mode says who turned it on, when, and that it took the PIN."""
    rt = lab_runtime(tmp_path, user="Jordan Patel")
    try:
        rt.hands_on("human (portal)")
        refused = rt.set("smu", "V", 1.0)
        assert "smu.V: Jordan Patel (portal) has hands on the sample (since " in refused, refused
        assert rt.ui_state()["hands_on"]["by_said"] == "Jordan Patel (portal)"
        assert "HANDS ON THE SAMPLE: Jordan Patel (portal) has hands on the sample" in rt.lab_status()
        rt.hands_off("human (portal)", pin=PIN)
        rt.set_approval_mode("auto", "human (portal)", pin=PIN)
        status = rt.lab_status()
        assert re.search(r"auto mode \(Jordan Patel \(portal\) turned it on at \d\d:\d\d, with the lab owner's PIN\)",
                         status), status
        assert "Jordan Patel (portal): approvals: auto mode on (low-risk changes run without asking), with the lab " \
               "owner's PIN" in rt.activity(since="1h")
    finally:
        rt.close_instruments(5)


def test_the_config_history_the_owners_notice_and_a_pause_say_who_by_the_actor_rule(tmp_path):
    """Review of 0.3.63 (class 1): who did it was still decided outside actor_text in three places. An instrument
    Kelvin's AI took out of the lab config read "by Ada" in lab_status (whose session, not who acted); the owner's
    notice of Ada's auto mode read "By Ada (owner), a person (portal)"; Ada's Pause of the queue, "paused by a person
    (portal)"."""
    import time
    rt = lab_runtime(tmp_path, user="Ada")
    try:
        now = time.strftime("%Y-%m-%dT%H:%M:%S")

        class History:   # the lab config's history (configversions), as it keeps who: by, and the account signed in
            def history(self, name, limit=100):
                return [{"at": now, "by": "Kelvin (agent)", "account": "Ada",
                         "changes": [{"text": "qick taken out of the lab"}]},
                        {"at": now, "by": "human (portal)", "account": "Ada",
                         "changes": [{"text": "board taken out of the lab"}]}]
        rt.versions = History()
        lines = rt._taken_out_lines()
        assert any(line.startswith("qick: taken out of the lab config on ") and " by Kelvin's AI;" in line
                   for line in lines), lines
        assert any(line.startswith("board: ") and " by Ada (portal);" in line for line in lines), lines
        told = []
        rt.notifier.tell_owner = lambda title, text: told.append(text)
        rt.roles = type("Roles", (), {"role": lambda self, user: "owner"})()
        rt._tell_owner(["auto mode on"], "human (portal)")
        rt._tell_owner(["added smu2"], "Kelvin (agent)")
        assert told[0].startswith("By Ada (owner, portal) at "), told
        assert told[1].startswith("By Ada (owner), Kelvin's AI at "), told
        rt.roles = None
        with rt.queue.lock:
            rt.queue.state = "running"   # a queue on its item, as a Pause finds it
        assert rt.queue_pause("human (portal)") == "the queue pauses after the item that is running"
        assert rt.queue.view()["reason_said"] == "paused by Ada (portal)", rt.queue.view()
        assert "queue: pausing (paused by Ada (portal))" in rt.queue.text()
        assert rt.queue.reason == "paused by human (portal)"   # as the take-back keys on it
        with rt.queue.lock:
            rt.queue.state, rt.queue.reason = "idle", ""
    finally:
        rt.close_instruments(5)


def test_the_actor_rule_in_words():
    """actor_text: the one rule's table, with the account the record kept."""
    from labharness.agent.approval import actor_text
    cases = [("human (portal)", "Ada", "Ada (portal)"), ("human (portal)", None, "a person (portal)"),
             ("human (phone Pixel 7)", "Ada", "Ada (phone Pixel 7)"), ("human", "Ada", "Ada"),
             ("queue (started by human (portal))", "Ada", "queue (started by Ada (portal))"),
             ("agent", "Ada", "Kelvin's AI"), ("queue (started by agent)", "Ada", "queue (started by Kelvin's AI)"),
             ("plan:human_iv", "Ada", "plan:human_iv"), ("kelvin", None, "Kelvin")]
    assert [actor_text(by, account) for by, account, _ in cases] == [said for _, _, said in cases]


# ------------------------------------------------------------------ approval reasons, kept and said everywhere

def test_a_decline_reason_reaches_the_model_the_record_the_digest_and_the_eln_once(tmp_path):
    """Hana (F093, Y073, Q184), Prof. Adeyemi (F135, Y022, Q057, F212) and Prof. Haines (F219, F336, Q227): a reason
    given with a decline reaches whoever asked, and the record, Activity, the digest and the ELN keep it, each decline
    one line (Hana F173/F262, Prof. Adeyemi F214/F322/F325/Q064, Tomás F236) naming who declined."""
    from labharness.agent.approval import WebApprover
    rt = lab_runtime(tmp_path, WebApprover(timeout=20), user="Robert Haines")
    why = "Why would 20 K stop the run? I need 40 K at 2 pm. Explain first."
    try:
        t, done = answering(rt, False, why)
        said = rt.run(GATE)
        t.join(10)
        assert done["ok"]
        assert said.startswith("declined: plan gate_sweep not run (declined by Robert Haines (portal) at ")
        assert "; reason: “%s”)" % why in said, said                      # what the model reads
        events = rt.gate.log.events()
        [answer] = [e for e in events if e["type"] == "answer"]
        assert answer["reason"] == why and answer["account"] == "Robert Haines"
        [declined] = [e for e in events if e["type"] == "run_declined"]
        assert why in declined["note"]
        digest = [line for line in rt.digest("1d").splitlines() if "gate_sweep" in line]
        assert len(digest) == 1 and "declined by Robert Haines (portal)" in digest[0], digest
        for view, lines in (("eln", day_log(rt)), ("activity", rt.activity(since="1h").splitlines()),
                            ("recent_events", rt.events(50).splitlines())):
            mine = [line for line in lines if "gate_sweep" in line]
            assert len(mine) == 1 and "Robert Haines (portal)" in mine[0] and why in mine[0], (view, lines)
        assert rt.approver.history_list()[0]["reason"] == why
    finally:
        rt.close_instruments(5)


def test_a_reports_lab_log_reads_a_decline_once(tmp_path):
    """Review of 0.3.63 (Hana F173/F262, Prof. Adeyemi F322 in report.pdf and the deck): a plan's card declined with a
    reason, then approved when asked again, read twice in the report's lab log, the card's line and the plan's own
    record of the no, each with who declined and the whole reason. The ELN reads it once."""
    from labharness.agent.approval import WebApprover
    rt = lab_runtime(tmp_path, WebApprover(timeout=20), user="Prof. Adeyemi")
    why = "set the lock-in excitation first"
    try:
        t, _ = answering(rt, False, why)
        assert rt.run(GATE).startswith("declined: plan gate_sweep not run")
        t.join(10)
        t, _ = answering(rt, True)
        said = rt.run(GATE)
        t.join(10)
        log = rt._collector().report([run_id(said)]).log
        declined = [text for _, text in log if why in text]
        assert len(declined) == 1 and "declined by Prof. Adeyemi (portal)" in declined[0], log
        assert any("approved by Prof. Adeyemi (portal)" in text for _, text in log), log
    finally:
        rt.close_instruments(5)


def test_fix_it_keeps_the_reason_typed_on_its_card(tmp_path):
    """Review of 0.3.63: Fix it sent only {fix: i}, so a decline given through Fix it never carried the reason Hana
    typed in that card's Reason box: the answer record, the card's note and the model's reply had none."""
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient
    from labharness.agent.approval import WebApprover
    from labharness.web.app import STATIC, create_app
    from labharness.web.settings import Settings
    from labharness.web.store import ChatStore
    rt = lab_runtime(tmp_path, WebApprover(timeout=30), user="Hana")
    settings = Settings(tmp_path / "settings.json")
    client = TestClient(create_app(rt, settings, ChatStore(tmp_path / "chats"), hosts=["testserver"], providers={}))
    why = "set the lock-in excitation first"
    try:
        got = {}
        worker = threading.Thread(target=lambda: got.setdefault("run", rt.run(
            "plan: dark_gate\nsweep: { smu.V: {from: 0, to: 2, step: 1} }\nmeasure: [smu.I]\n")), daemon=True)
        worker.start()
        card = rt.approver.wait_for_pending(15)
        assert card is not None and rt.approver.fixes_of(card["id"]), card
        r = client.post("/api/approvals/%s" % card["id"], json={"fix": 0, "reason": why},
                        headers={"X-Kelvin-Token": settings.access_key})
        assert r.status_code == 200 and r.json()["ok"], r.text
        worker.join(15)
        assert "to fix it first: Switch on smu Output first, then ask again; reason: “%s”" % why in got["run"], got
        [answer] = [e for e in rt.gate.log.events() if e.get("type") == "answer" and e.get("fix")]
        assert answer["reason"] == why and answer["account"] == "Hana", answer
        fix = rt.approver.wait_for_pending(15)   # the fix's own card
        if fix is not None:
            rt.approver.answer(fix["id"], False)
    finally:
        rt.close_instruments(5)
    fix_it = (STATIC / "app.js").read_text(encoding="utf-8").split("async function fixIt(", 1)[1].split(
        "async function answer(", 1)[0]
    assert "why.value" in fix_it and "reason" in fix_it, fix_it   # the page sends the box's reason with Fix it


def test_an_approval_reason_is_in_the_runs_provenance_and_its_eln_record(tmp_path):
    """Erik (F259: 'Goggles on' never reached the record) and Hana (Q184): a yes's reason is kept with the run."""
    from labharness.agent.approval import WebApprover
    rt = lab_runtime(tmp_path, WebApprover(timeout=20), user="Erik Lindqvist")
    try:
        t, done = answering(rt, True, "Goggles on; keep the gate below 1 V")
        said = rt.run(GATE)
        t.join(10)
        assert done["ok"] and "done" in said, said
        run = run_id(said)
        assert "; reason: “Goggles on; keep the gate below 1 V”" in rt.run_provenance(run)
        from labharness import eln
        text = Path(eln.export(rt, runs=[run])["path"]).read_text(encoding="utf-8")
        assert "Goggles on; keep the gate below 1 V" in text
    finally:
        rt.close_instruments(5)


def test_a_note_is_read_back_whatever_its_reason_says():
    """The one reader of a card's note: a reason that says " at 12:00" never moves who answered."""
    from labharness.agent.approval import note_parts, note_reason, reason_text
    note = "approved by Ada (portal) at 10:17:07; reason: “back at 12:00 to check it”"
    assert note_parts(note) == ("approved", "Ada (portal)", "10:17:07", "; reason: “back at 12:00 to check it”")
    assert note_reason(note) == "back at 12:00 to check it" and note_parts("auto mode: inside its range") is None
    assert reason_text("  two\nlines  ") == "two lines" and len(reason_text("x" * 900)) == 500


def test_a_stops_decline_names_whose_stop(tmp_path):
    """Sam (F224): a card his Stop declined read 'declined by stop button'."""
    from labharness.agent.approval import WebApprover
    rt = lab_runtime(tmp_path, WebApprover(timeout=20), user="Sam Okoro")
    try:
        out = {}
        t = threading.Thread(target=lambda: out.update(said=rt.set("smu", "V", 2)), daemon=True)
        t.start()
        assert rt.approver.wait_for_pending(timeout=10)
        rt.stop("human (portal)")
        t.join(10)
        assert out["said"].endswith("(declined by the Stop Sam Okoro (portal) pressed)"), out
    finally:
        rt.close_instruments(5)


def test_a_card_prepared_as_the_stop_landed_names_whose_stop(tmp_path):
    """Review of 0.3.63: the gate's own check for a Stop that came while a card was prepared still wrote "a person
    pressed Stop while it was being asked" with Sam signed in."""
    from labharness.agent.approval import WebApprover
    from labharness.gate import ApprovalRequest
    rt = lab_runtime(tmp_path, WebApprover(timeout=5), user="Sam Okoro")
    try:
        with rt.gate.work_since(rt.gate.stop_generation):
            rt.stop("human (portal)")
            request = ApprovalRequest("Run plan gate_to_8V: 3 points", ["smu.V: now 0 V, plan uses 0 … 8 V"])
            assert rt.gate.ask(request) is False
        assert request.note == "declined by the Stop Sam Okoro (portal) pressed while it was being asked", request.note
    finally:
        rt.close_instruments(5)


def test_the_portals_stop_names_whose_stop_and_records_what_a_chat_had_going(tmp_path):
    """Review of 0.3.63 (Sam F224, F222): the portal's Stop for everything declined a chat's card "by stop button"
    (the chats' part of the Stop declined it before the runtime's), and its record read "Stop, with nothing going to
    stop" beside the card that same Stop declined. A chat's own Stop and its veto said "stop button" too."""
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    pytest.importorskip("mcp")
    from starlette.testclient import TestClient
    from labharness.agent.approval import WebApprover
    from labharness.agent.runtime import event_line
    from labharness.web.agent import _TURN, _Turn, _stopped_turn
    from labharness.web.app import create_app
    from labharness.web.settings import Settings
    from labharness.web.store import ChatStore
    rt = lab_runtime(tmp_path, WebApprover(timeout=20), user="Sam Okoro")
    settings = Settings(tmp_path / "settings.json")
    app = create_app(rt, settings, ChatStore(tmp_path / "chats"), hosts=["testserver"], providers={})
    agent, whose = app.app.state.agent, "the Stop Sam Okoro (portal) pressed"

    def card():   # rt.set waiting on its card, from a thread of its own
        out = {}
        t = threading.Thread(target=lambda: out.update(said=rt.set("smu", "V", 2)), daemon=True)
        t.start()
        return t, out, rt.approver.wait_for_pending(timeout=10)
    try:
        with TestClient(app) as client:
            t, out, _ = card()
            agent.turns["c1"] = _Turn({"chat_id": "c1", "model": "x"})   # a chat answering
            client.post("/api/stop", json={}, headers={"X-Kelvin-Token": settings.access_key})
            t.join(10)
            agent.turns.clear()
        assert out["said"].endswith("(declined by %s)" % whose), out
        [ask] = [e for e in rt.gate.log.events() if e["type"] == "ask"]
        assert ask["note"] == "declined by %s" % whose, ask
        [stop] = [e for e in rt.gate.log.events() if e["type"] == "stop"]
        assert not stop.get("idle") and stop.get("declined") == 1, stop
        assert "Sam Okoro (portal): stopped the current ramp or plan; declined 1 open request(s)" in event_line(stop)
        t, out, asked = card()   # a chat's own Stop, and its veto
        turn = agent.turns["c2"] = _Turn({"chat_id": "c2", "model": "x"})
        turn.cards.add(asked["id"])
        assert agent.stop("c2", "human (portal)") is True
        t.join(10)
        assert out["said"].endswith("(declined by %s)" % whose), out
        token = _TURN.set(turn)
        try:
            assert _stopped_turn() == whose
        finally:
            _TURN.reset(token)
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ class 2: refusals recorded as refusals

def test_a_refused_run_is_recorded_as_refused_never_as_queued_or_preflight_by_the_ai(tmp_path):
    """Jordan (W002, F046, F176, Q009, Q015, Y005): Run while Hands on the sample was locked read 'queue_add' and
    "Kelvin's AI: preflight ok" in Activity, with no refusal anywhere."""
    rt = lab_runtime(tmp_path, user="Jordan Patel")
    try:
        rt.hands_on("human (portal)")
        with pytest.raises(ValueError) as refused:
            rt.queue_run_now([GATE], by="human (portal)")
        assert "gate_sweep did not start" in str(refused.value)   # a Run's own scan by name (0.3.64, test_r6_words)
        events = rt.gate.log.events()
        assert not [e for e in events if e["type"] == "queue_add"], events
        assert not [e for e in events if e["type"] == "preflight" and e.get("by") == "agent"]
        [kept] = [e for e in events if e["type"] == "queue_refused"]
        assert "has hands on the sample" in kept["reason"] and kept["names"] == ["gate_sweep"]
        activity = rt.activity(since="1h")
        assert "Jordan Patel (portal): the queue did not start with gate_sweep: " in activity, activity
        assert "added gate_sweep to the queue" not in activity and "Kelvin's AI: preflight" not in activity
        rt.hands_off("human (portal)", pin=PIN)
        said = rt.queue_run_now([GATE], by="human (portal)")["message"]   # a Run that starts: added, as it is
        assert said.startswith("queue started"), said
        if rt._queue_thread is not None:
            rt._queue_thread.join(60)
        added = [e for e in rt.gate.log.events() if e["type"] == "queue_add"]
        assert len(added) == 1 and added[0]["account"] == "Jordan Patel"
        preflights = [e for e in rt.gate.log.events() if e["type"] == "preflight"]
        assert all(e["by"] == "kelvin" for e in preflights), preflights
    finally:
        rt.close_instruments(5)


def test_a_runs_items_are_recorded_as_added_before_the_queue_starts_them(tmp_path, monkeypatch):
    """Review of 0.3.63: queue_run_now wrote queue_add only once queue_start had returned, so Jordan's Run read
    'started the queue: 1 item, ~4 s', then 'added gate_sweep to the queue as #1', then the run; and a start that
    raised left its items in the queue with no queue_add at all."""
    rt = lab_runtime(tmp_path, user="Jordan Patel")
    try:
        said = rt.queue_run_now([GATE], by="human (portal)")["message"]
        assert said.startswith("queue started"), said
        if rt._queue_thread is not None:
            rt._queue_thread.join(60)
        order = [e["type"] for e in rt.gate.log.events() if e["type"] in ("queue_add", "queue_start", "run_start")]
        assert order.count("queue_add") == 1 and order.index("queue_add") < order.index("queue_start") \
            and order.index("queue_add") < order.index("run_start"), order

        def broken(by, dry_run=False, added=()):
            raise RuntimeError("the lab went away")
        monkeypatch.setattr(rt, "queue_start", broken)
        with pytest.raises(RuntimeError):
            rt.queue_run_now([GATE], by="human (portal)")
        assert not rt.queue.waiting(), rt.queue.text()   # taken out again, as for a start refused
        assert [e["type"] for e in rt.gate.log.events()].count("queue_add") == 1
    finally:
        rt.close_instruments(5)


def test_a_stop_with_nothing_going_never_says_it_stopped_something(tmp_path):
    """Sam (F222): stop_run with nothing going logged 'stopped the current ramp or plan'."""
    rt = lab_runtime(tmp_path)
    try:
        said = rt.stop_work("Sam: stop, I changed my mind")
        assert said.startswith("nothing to stop")
        line = rt.events(5)
        assert "Kelvin's AI: Stop, with nothing going to stop (asked: Sam: stop, I changed my mind)" in line
        assert "stopped the current ramp or plan" not in line
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ class 3: provenance from what ran

MR = ("plan: D7_MR_at_CNP\nsetup: {lockin.amplitude: 0.1}\nsweep:\n  magnet.B: {ramp: [{to: 0.1, rate: 0.5}], every: 3}\n"
      "measure: [lockin.X, magnet.B_actual]\nafter: {magnet.B: 0, lockin.amplitude: 0}\n")


def test_provenance_holds_the_ramp_rate_the_plan_ran_at(tmp_path):
    """Prof. Adeyemi (W018, Y024, F064): the plan's legs set magnet.rate to 0.5 T/min, and run_provenance said 'held
    while it measured: magnet.rate 0.2 T/min' and listed 0.2 T/min among the settings the plan left as they were."""
    from labharness import rundata
    rt = lab_runtime(tmp_path)
    try:
        assert "approved" in rt.set("magnet", "rate", 0.2) or "0.2" in rt.set("magnet", "rate", 0.2)
        said = rt.run(MR)
        run = run_id(said)
        assert rundata.meta(rt._run_dir(run))["held"]["magnet.rate"] == "0.5 T/min"
        text = rt.run_provenance(run)
        held = next(line for line in text.splitlines() if line.startswith("held while it measured"))
        assert "magnet.rate 0.5 T/min" in held and "0.2 T/min" not in held, held
        left = [line for line in text.splitlines() if "left as they were" in line]
        assert not any("rate" in line for line in left), left
        swept = next(line for line in text.splitlines() if line.strip().startswith("swept:"))
        assert "magnet.B: ramp to 100 mT at 0.5 T/min, measured every 3 s" in swept, swept   # as reports say it
        assert "ramp [{" not in text
    finally:
        rt.close_instruments(5)


S21 = ("plan: s21_m30dBm_with_chain\nsetup: {vna.rf: on}\nsweep: {vna.power: {values: [-40, -30]}}\n"
       "measure: [vna.S21]\nafter: {vna.rf: off, vna.power: -90}\n")


def test_a_run_inside_the_project_envelope_says_so_in_its_provenance_and_reply(tmp_path):
    """Priya (W028, Q112) and Aisha (F241, Q219): a plan that drove vna.power and rf inside the project envelope, with
    no card, read 'none recorded (a plan that only measures, or inside an approved range, asks nobody)'."""
    from labharness import ScriptedApprover
    rt = lab_runtime(tmp_path, ScriptedApprover([]), envelope=True)   # it asks nobody: an ask would fail here
    try:
        said = rt.run(S21)
        named = "no card was needed: vna.rf, vna.power were inside the project envelope (the ranges this project lets go"
        assert "approval: " + named in said, said
        text = rt.run_provenance(run_id(said))
        assert named in text and "    vna.power: now -30 dBm, plan uses -90 … -30 dBm, inside the project" in text, text
        assert "a plan that only measures" not in text
    finally:
        rt.close_instruments(5)


def test_a_run_that_asked_nobody_gives_each_reason_its_lines_give(tmp_path):
    """Review of 0.3.63: a plan that set the lock-in's excitation back to 0 and swept its frequency (a setting, which
    never asks on a reviewed card) read "every change it made went toward safe, or inside a range already approved",
    in its reply and its provenance."""
    from labharness import ScriptedApprover
    rt = lab_runtime(tmp_path, ScriptedApprover([True]))   # the set's card; the run asks nobody
    try:
        rt.set("lockin", "amplitude", 0.1)
        said = rt.run("plan: down\nsetup: {lockin.amplitude: 0}\nsweep: {lockin.frequency: {values: [10, 20]}}\n"
                      "measure: [lockin.X]\n")
        reason = "no card was needed: lockin.amplitude went toward safe; lockin.frequency is a setting, which on a " \
                 "reviewed card only configures and never asks"
        assert "approval: " + reason + "\n" in said, said
        text = rt.run_provenance(run_id(said))
        assert "  " + reason + "; what it changed:\n    lockin.amplitude: now 100 mV" in text, text
        assert "inside a range already approved" not in said + text
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ class 4: result labels from the chain

def test_describe_run_labels_a_chained_reading_by_its_chain_name(tmp_path):
    """Mei (W011): describe_run said 'lockin.X: height 8.72070 ± 0.00024 kΩ', a voltage's name beside ohms."""
    from labharness import rundata
    assert rundata.series_label({"y": "lockin.X", "name": "R_xx", "group": "smu.V = 1 V"}) == "R_xx (smu.V = 1 V)"
    assert rundata.series_label({"y": "lockin.X"}) == "lockin.X"
    if importlib.util.find_spec("numpy") is None:
        return
    rt = lab_runtime(tmp_path)
    try:
        rt.measurement_chain("setup", {"excitation": {"source": "lockin.amplitude", "form": "rms",
                                                      "series_resistor": 1e7},
                                       "readings": {"lockin.X": {"gain": 1, "name": "R_xx"}}})
        said = rt.run("plan: dirac_sweep\nsetup: {lockin.amplitude: 0.01, smu.output: on}\nsweep: {smu.V: {from: 0, "
                      "to: 3, points: 31}}\nsettle: 0.5\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0}")
        card = rt.describe_run(run_id(said))
        results = card.split("results:", 1)[1].split("assessment:", 1)[0]
        assert "R_xx: " in results and "lockin.X: height" not in results, results
    finally:
        rt.close_instruments(5)


def test_a_run_kept_before_reads_the_ramp_rate_and_result_names_it_ran_with(tmp_path, monkeypatch):
    """Review of 0.3.63: classes 3 and 4 held only for runs made after them. The personas' own runs, kept before (Prof.
    Adeyemi's D7_MR_at_CNP, Mei's dirac_sweep), still read 'held while it measured: magnet.rate 0.2 T/min' for a 0.5
    T/min ramp and 'lockin.X: height ... kΩ' in run_provenance and describe_run. Runs kept as 0.3.62 kept them (held
    at the rate the run found, results named by the reading) read as they ran."""
    from labharness import engine, rundata
    numpy = importlib.util.find_spec("numpy") is not None   # the fits, and run.h5 with its card
    rt = lab_runtime(tmp_path)
    try:
        rt.set("magnet", "rate", 0.2)
        rt.measurement_chain("setup", {"excitation": {"source": "lockin.amplitude", "form": "rms",
                                                      "series_resistor": 1e7},
                                       "readings": {"lockin.X": {"gain": 1, "name": "R_xx"}}})
        with monkeypatch.context() as old:   # what 0.3.62 kept
            old.setattr(engine, "legs_rates", lambda lab, plan: ({}, set()))
            old.setattr(rundata, "series_label", lambda s: str(s.get("y") or "") + (
                " (%s)" % s["group"] if s.get("group") else ""))
            mr = run_id(rt.run(MR))
            dirac = run_id(rt.run("plan: dirac_sweep\nsetup: {lockin.amplitude: 0.01, smu.output: on}\nsweep: {smu.V: "
                                  "{from: 0, to: 3, points: 31}}\nsettle: 0.5\nmeasure: [lockin.X, smu.I]\n"
                                  "after: {smu.V: 0}")) if numpy else None
        assert rundata.meta(rt._run_dir(mr))["held"]["magnet.rate"] == "0.2 T/min"   # as it was kept
        held = next(line for line in rt.run_provenance(mr).splitlines() if line.startswith("held while it measured"))
        assert "magnet.rate 0.5 T/min" in held and "0.2 T/min" not in held, held
        card = rt.describe_run(mr).split("plan as run:", 1)[0]
        assert "magnet.rate: 0.5 T/min" in card and "0.2 T/min" not in card, card
        con = sqlite3.connect(str(rt.catalog.path))   # the catalog 0.3.62 kept, with their cards as it read them
        con.execute("PRAGMA user_version = 0")
        con.commit()
        con.close()
        kept = rt.query_runs("SELECT json_extract(card, '$.held') FROM runs WHERE plan = 'D7_MR_at_CNP'")
        assert "0.5 T/min" in kept and "0.2 T/min" not in kept, kept
        if dirac:
            results = rt.describe_run(dirac).split("results:", 1)[1].split("assessment:", 1)[0]
            assert "R_xx: height" in results and "lockin.X: height" not in results, results
            kept = rt.query_runs("SELECT json_extract(card, '$.results') FROM runs WHERE plan = 'dirac_sweep'")
            assert "R_xx: height" in kept and "lockin.X: height" not in kept, kept
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ class 5: a run's commands.jsonl sealed

def test_verify_finds_a_scripts_command_log_rewritten_after_its_run(tmp_path, monkeypatch):
    """Alex (F168, F249, Y068, Q180): a person-approved script rewrote an earlier run's commands.jsonl (6 -> 5 lines)
    and Verify said only 'N runs sealed and unchanged'."""
    from labharness import integrity
    from labharness.clock import SimClock
    from labharness.homelab import builtin_registry
    from labharness.lab import Lab
    from labharness.labconfig import load_lab_config
    from labharness.sim.twin import World, sim_backend_factory
    from test_script_runs import FAKE_PYVISA, FAKE_SERIAL, LAB, SWEEP, run, write
    registry, clock = builtin_registry(), SimClock()   # the script lab, as test_script_runs builds it
    world = World(clock, 0)
    lab = Lab(load_lab_config(LAB, registry), registry, sim_backend_factory(world), clock, world)
    fakes = tmp_path / "fakes"   # pyvisa and pyserial that reach nothing: every command is the stand-in's
    for name, text in (("pyvisa", FAKE_PYVISA), ("serial", FAKE_SERIAL)):
        (fakes / name).mkdir(parents=True)
        (fakes / name / "__init__.py").write_text(text)
    monkeypatch.setenv("PYTHONPATH", str(fakes))
    folder = tmp_path / "scripts"
    folder.mkdir()
    write(folder, "sweep.py", SWEEP)
    gate, _, report = run(lab, folder, tmp_path, "sweep.py")
    assert report.status == "done", report.message
    events = gate.log.events()
    [end] = [e for e in events if e["type"] == "run_end"]
    assert set(end["files"]) == {"script.py", "output.txt", "commands.jsonl"}, end
    d = Path(report.path)
    check = integrity.check_runs([d], integrity.recorded_seals(events), files=integrity.recorded_files(events))
    assert check["side"] == []
    commands = d / "commands.jsonl"
    lines = commands.read_text(encoding="utf-8").splitlines()
    commands.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")   # one line taken out, as Alex's script did
    check = integrity.check_runs([d], integrity.recorded_seals(events), files=integrity.recorded_files(events))
    assert check["side"] == [(d.name, "commands.jsonl", "changed")]
    said = integrity.report({}, check)
    assert "run %s: its commands.jsonl changed since the run ended" % d.name in said, said
    assert "1 run sealed and unchanged" not in said


# ------------------------------------------------------------------ the person as Operator in the ELN and reports

def test_the_eln_and_reports_name_the_person_as_operator_and_the_ai_as_what_submitted_it(tmp_path):
    """Prof. Adeyemi (W019, F137, F318, Q060, Q066), Erik (F259) and Hana (Q191): the ELN read '| Operator | Kelvin's
    AI |' above her own approval."""
    from labharness.agent.approval import WebApprover
    from labharness.provenance import operator_of
    rt = lab_runtime(tmp_path, WebApprover(timeout=20), user="Prof. Adeyemi")
    try:
        t, done = answering(rt, True)
        said = rt.run(GATE)
        t.join(10)
        run = run_id(said)
        from labharness import eln
        text = Path(eln.export(rt, runs=[run])["path"]).read_text(encoding="utf-8")
        assert "| Operator | Prof. Adeyemi (portal) |" in text and "| Submitted by | Kelvin's AI |" in text, text
        assert "| Operator | Kelvin's AI |" not in text
        part = rt._collector().run(run, rt.gate.log.events())
        assert (part.operator, part.submitted) == ("Prof. Adeyemi (portal)", "Kelvin's AI")
        from test_reports import check_pdf, pdf_strings   # the scan's one page says so, and stays one page
        rt.write_scan_report(run, "pdf")
        page = rt._run_dir(run) / "report.pdf"
        assert check_pdf(page) == 1 and "operator Prof. Adeyemi (portal) via Kelvin's AI" in " ".join(
            pdf_strings(page))
    finally:
        rt.close_instruments(5)
    # the rule's table: who approved, else who started it, else who was signed in; the AI only as the submitter
    assert operator_of({"operator": "human (portal)", "user": "Ada"}) == ("Ada (portal)", "")
    assert operator_of({"operator": "agent", "user": "Ada"}) == ("Ada", "Kelvin's AI")
    assert operator_of({"operator": "agent"}) == ("not recorded (nobody was signed in)", "Kelvin's AI")
    assert operator_of({"operator": "agent", "user": "Ada"}, {"note": "approved by Ben (phone, P7) at 10:00:00"}) \
        == ("Ben (phone, P7)", "Kelvin's AI")


def test_the_crate_names_the_runs_operator_as_the_eln_does(tmp_path):
    """Review of 0.3.63: the RO-Crate decided a run's agent on its own (the signed-in person, else the record's raw
    operator): with nobody signed in, Kelvin's AI's approved run was a schema.org Person named "agent", beside the
    ELN's Operator; a person's, a Person named "human (portal)"."""
    import zipfile
    from labharness import crate
    from labharness.agent.approval import WebApprover
    for user in (None, "Prof. Adeyemi"):
        home = tmp_path / ("signed-in" if user else "nobody")
        home.mkdir()
        rt = lab_runtime(home, WebApprover(timeout=20), user=user)
        try:
            t, _ = answering(rt, True)
            run = run_id(rt.run(GATE))
            t.join(10)
            with zipfile.ZipFile(crate.build(rt, runs=[run])["path"]) as z:
                meta = next(n for n in z.namelist() if n.endswith("ro-crate-metadata.json"))
                graph = json.loads(z.read(meta))["@graph"]
            action = next(g for g in graph if g.get("@id") == "#run-%s" % run)
            people = [g.get("name") for g in graph if g.get("@type") == "Person"]
            assert "agent" not in people and "human (portal)" not in people, people
            if user:   # who approved its card, by their account, as the ELN's Operator
                assert action.get("agent") == {"@id": "#person-Prof. Adeyemi"} and user in people, (action, people)
            else:   # a person approved it, whom nobody signed in names: no Person is made up
                assert "agent" not in action, action
        finally:
            rt.close_instruments(5)
    from labharness.provenance import operator_account   # the rule's table: the ELN's operator, by account
    assert operator_account({"operator": "human (portal)"}) is None
    assert operator_account({"operator": "agent"}) is None
    assert operator_account({"operator": "agent", "user": "Ada"}) == "Ada"
    assert operator_account({"operator": "agent"}, {"note": "approved by Ben (phone, P7) at 10:00:00"}) == "Ben"
    assert operator_account({"operator": "queue (started by human (portal))", "user": "Ada"}) == "Ada"


# ------------------------------------------------------------------ the notebook's number check

def test_the_number_check_reads_a_plain_keyboard_plus_minus_as_an_uncertainty():
    """Lucas (F284): '401300 +- 1700 counts/s' read 1700 as a value of its own, not found; with ± it passed."""
    from labharness import numbercheck
    records = [{"value": 401312.0, "error": 1712.0}]
    for text in ("Isat = 401300 +- 1700 counts/s", "Isat = 401300 ± 1700 counts/s", "Isat = 401300 +/- 1700 counts/s"):
        assert numbercheck.check(text, records)["missing"] == [], text
    # Mei (F293): the mobility Kelvin printed, written with +- in cm2/(V s), read "3433" alone, not found
    fit = [{"values": [0.343312], "errors": [0.005591], "units": ["m^2/(V s)"]}]
    assert numbercheck.check("mobility 3433 +- 56 cm2/(V s)", fit)["missing"] == []
    assert numbercheck.check("mobility 3433 ± 56 cm²/(V·s)", fit)["missing"] == []


def test_a_percentage_is_found_only_where_a_record_says_it_in_percent():
    """Wei (F074): 'about 5 %, 20 % and 80 %' (run_python's, kept nowhere) passed on 5 and 20, a step and a count of
    points the cited records held: 37 of 38 numbers found."""
    from labharness import numbercheck
    records = [{"plan": "mr", "points": 20, "step": 5}, {"name": "MR at 1 T", "value": 12.3, "unit": "%"},
               {"assessment": "rises by +41% at magnet.B = 2 T"}]
    result = numbercheck.check("MR of about 5 %, 20 % and 80 %; 12.3 % at 1 T and 41 % at 2 T", records)
    assert result["missing"] == ["5 %", "20 %", "80 %"], result
    # written as a span ("over 20 %") too: the same rule, never a count or a step (review of 0.3.63)
    assert numbercheck.check("MR rose over 20 % at 1 T", records)["missing"] == ["20 %"]
    assert numbercheck.check("a change across 5 % of the range", records)["missing"] == ["5 %"]
    assert numbercheck.check("MR rose over 12.3 % at 1 T", records)["missing"] == []
