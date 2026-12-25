"""Ten simulated researchers on the safety gate, Stop and the approval cards (2026-12-22): a queued plan's on_abort that
went up again after a person's Stop under the queue's approval, cards silent about on_abort, a stale "still on" after a
Stop, a scan the queue's card covered asking again, an on_abort card after a trip with no context, a raw chain sent part
by part, a reset under Hands on the sample, an interlock shown only after a yes, and the cards' wording."""
import threading
import time

import pytest

from labharness import ScriptedApprover
from simlab import build_virtual_lab


def runtime(tmp_path, answers=(), lab=None):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    return LabRuntime(lab or build_virtual_lab(seed=1), ScriptedApprover(list(answers)), tmp_path / "data", None)


def stop_at_point(engine, gate, k, stop=None):
    """A Stop as the run's k-th point is taken (stop: how, else the gate's own)."""
    def progress(event):
        if event.get("event") == "point" and event.get("done") == k:
            (stop or gate.request_abort)()
    engine.progress = progress


def wait_until(check, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return check()


PUSH = """plan: push
setup: { smu.output: on }
sweep: { smu.V: {from: 0, to: 3, step: 0.5} }
settle: 0.1
measure: [smu.I]
on_abort: { smu.output: on, smu.V: 8 }"""


# ------------------------------------------------------------------- S1. nothing goes up after a Stop, in a queue too

def test_a_queued_plans_on_abort_moves_nothing_away_from_safe_after_a_persons_stop(tmp_path):
    """Sam's queue: a person's Stop mid-sweep, then the plan's on_abort switched the output on and ramped the gate to
    8 V "(queue approval)". The queue's standing approval stands in for no yes after a Stop: both are declined."""
    rt = runtime(tmp_path, [True])                                   # the queue's card; any other card fails the test
    rt.queue_add(PUSH)
    stop_at_point(rt.engine, rt.gate, 2, lambda: rt.stop("human (portal)", report=False))
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(60)
    [item] = rt.queue.items
    assert item.status == "stopped", item.message
    assert rt.lab.read("smu", "V") == 0 and rt.lab.read("smu", "output") is False
    assert "(queue approval)" not in item.message
    # not done, and never asked, so no card for the Stop to decline (0.3.63: engine._on_abort, on the run as on its
    # rehearsal); whose Stop, as every decline of one says (gate.declined_by); nobody is signed in here
    assert "its on_abort's smu.output on, smu.V 8 V not done: after a stop (the Stop a person (portal) pressed)" \
        in item.message, item.message
    assert len(rt.gate.approver.requests) == 1


def test_a_plans_own_on_abort_moves_nothing_away_from_safe_after_a_persons_stop(tmp_path):
    """The same plan run by itself, on its own card's yes: validate_plan's format says a Stop leaves on_abort nothing
    to raise, so neither may the plan's own approval."""
    rt = runtime(tmp_path, [True])                                   # the plan's card; any other card fails the test
    stop_at_point(rt.engine, rt.gate, 2, lambda: rt.stop("human (portal)", report=False))
    said = rt.run(PUSH)
    assert "stop" in said, said
    assert rt.lab.read("smu", "V") == 0 and rt.lab.read("smu", "output") is False, said
    assert len(rt.gate.approver.requests) == 1


# ------------------------------------------------------------------- S2. the cards say what on_abort sets, apart

def test_a_plans_card_says_what_its_on_abort_sets_on_a_line_of_its_own(lab, make_engine):
    """Sam's run_plan card said "smu.V: now 0 V, plan uses 0 … 3 V" and nothing of on_abort {smu.output: on, smu.V: 8}."""
    engine, gate, approver = make_engine([False])
    report = engine.run(PUSH)
    assert report.status == "declined"
    [card] = approver.requests
    line = [i for i in card.items if "on_abort" in i]
    assert line == ["If it fails or a guard trips, its on_abort sets smu.output on and smu.V 8 V, away from safe (asked "
                    "then on one card for its whole sequence, which a decline cancels: this approval doesn't cover it; "
                    "never after a Stop)"], card.items
    assert any("plan uses 0 … 3 V" in i for i in card.items)


def test_validate_plan_shows_the_on_abort_line_too(tmp_path):
    rt = runtime(tmp_path)
    out = rt.validate(PUSH)
    assert "also on its card: If it fails or a guard trips, its on_abort sets smu.output on and smu.V 8 V" in out, out


def test_the_queues_card_keeps_on_abort_out_of_the_runs_ranges_and_still_covers_it(tmp_path):
    """The queue's card said "plan uses 0 … 8 V" for a 0 … 3 V sweep, with no word of on_abort: its 8 V was folded in."""
    rt = runtime(tmp_path, [False])
    rt.queue_add(PUSH)
    out = rt.queue_start()
    assert out.startswith("declined"), out
    [card] = rt.gate.approver.requests
    text = str(card)
    assert "plan uses 0 … 3 V" in text and "0 … 8 V" not in text, text
    assert "If push fails or a guard trips, its on_abort sets smu.output on and smu.V 8 V, away from safe (this " \
           "approval covers it; never after a Stop)" in text
    forecast = rt._queue_forecast(rt.queue.waiting())
    _, grants, _ = rt.gate.plan_approval(rt._queue_drives(rt.queue.waiting()), forecast=forecast, whole_path=True)
    assert grants["smu.V"].covers(8)                                  # after a failure in the night, still covered


def test_an_on_abort_alone_away_from_safe_still_shows_the_queues_card(tmp_path):
    """A measurement whose on_abort alone goes away from safe: its grant is never given without a card."""
    rt = runtime(tmp_path, [False])
    rt.queue_add("plan: look\ntime: { every: 0.1, points: 3 }\nmeasure: [smu.I]\non_abort: { smu.V: 2 }")
    out = rt.queue_start()
    assert out.startswith("declined"), out
    assert "its on_abort sets smu.V 2 V" in str(rt.gate.approver.requests[0])


HELD = """plan: iv_held
setup: { smu.output: on }
sweep: { smu.V: {from: 0, to: 1, step: 0.5} }
measure: [smu.I]
on_abort: { magnet.B: 0.5, smu.V: 0 }"""


def test_the_queue_grants_nothing_its_card_does_not_show(tmp_path):
    """on_abort {magnet.B: 0.5}, which the lab holds on a stop (engine._on_abort never runs it): the card grants it
    nothing (it says only that the lab holds it: Sam's F094, 2026-12-22, second round), yet the queue granted magnet.B
    500 mT, so an item added later, or any change meanwhile, went ahead "(queue approval)" with no card."""
    rt = runtime(tmp_path / "both", [True])
    for text in (PUSH, HELD):
        rt.queue_add(text)
    got = rt._queue_approve(rt.queue.waiting(), "human", "the queue did not start")
    assert got["ok"], got
    card = str(rt.gate.approver.requests[0])
    assert "magnet.B:" not in card and "magnet.B" not in got["grants"], card
    assert "its on_abort sets nothing away from safe: not magnet.B 500 mT, which the lab config holds where it is " \
           "on a stop" in card, card
    assert all(key + ":" in card for key in got["grants"]), (sorted(got["grants"]), card)
    assert got["grants"]["smu.V"].covers(8)                           # PUSH's on_abort, which its card says
    rt = runtime(tmp_path / "held", [True, False, False])
    rt.queue_add(HELD)
    alone = rt._queue_approve(rt.queue.waiting(), "human", "the queue did not start")
    assert sorted(alone["grants"]) == ["smu.V", "smu.output"], alone["grants"]
    rt.queue_add("plan: field\nsetup: { magnet.B: 0.5 }\ntime: { every: 0.1, points: 2 }\nmeasure: [smu.I]")
    with rt.gate.standing(alone["grants"]):
        later = rt._queue_approve([i for i in rt.queue.waiting() if i.name == "field"], "human",
                                  "the queue paused before them", again=True)
        assert later["ok"] is False and "declined" in later["said"]   # its own card, declined
        assert rt.gate.set("magnet", "B", 0.5).action == "declined"     # a change meanwhile asks, as ever
    assert rt.lab.read("magnet", "B") == 0 and len(rt.gate.approver.requests) == 3


IV = """plan: iv
setup: { smu.output: on }
sweep: { smu.V: {from: 0, to: 1, step: 0.5} }
measure: [smu.I]"""

MW = """plan: mw
setup: { mw.output: on }
sweep: { mw.power: {from: -40, to: -30, step: 5} }
measure: [counter.signal]"""


def test_the_queues_card_shows_when_a_later_items_instrument_does_not_answer(tmp_path):
    """queue_start raised InstrumentLost ("mw … doesn't answer") from the second look at its whole path, where the
    card once said "mw.power: now ?", as a later scan its instruments would refuse now is said with the start."""
    rt = runtime(tmp_path, [False])
    rt.queue_add(IV)
    rt.queue_add(MW)

    def broken(*a, **k):
        raise TimeoutError("mw does not answer")
    rt.lab.instruments["mw"].backend.query = broken
    out = rt.queue_start()
    assert out.startswith("declined: the queue did not start"), out
    [card] = rt.gate.approver.requests
    assert "mw.output: now ?, plan uses on" in str(card) and "mw.power: now ?, plan uses -40 … -30 dBm" in str(card)


def test_copies_of_one_plan_in_the_queue_say_its_on_abort_once(tmp_path):
    rt = runtime(tmp_path, [False])
    for _ in range(3):
        rt.queue_add(PUSH)
    rt.queue_start()
    lines = [i for i in rt.gate.approver.requests[0].items if "on_abort" in i]
    assert lines == ["If push fails or a guard trips, its on_abort sets smu.output on and smu.V 8 V, away from safe "
                     "(this approval covers it; never after a Stop) (×3)"], lines


def test_auto_mode_counts_what_a_plans_on_abort_sets(lab, make_engine):
    """Auto mode approved a 0 … 3 V sweep whose on_abort set 10 V and 2 T ("smu.V stays in its auto range"), while the
    queue's card for the same plan said auto mode doesn't cover it. Now both judge the on_abort's values."""
    engine, gate, approver = make_engine([False])
    gate.auto = True
    plan = dict(plan="gate sweep quick", setup={"smu.output": "on"}, sweep={"smu.V": {"values": [0, 1, 2, 3]}},
                measure=["smu.I"], on_abort={"smu.V": 10, "magnet.B": 2})
    report = engine.run(plan)
    assert report.status == "declined", report.message
    [card] = approver.requests
    said = [i for i in card.items if i.startswith("Auto mode does not cover this run")]
    assert said and "its on_abort: smu.V leaves its auto range" in said[0], card.items
    assert "If it fails or a guard trips, its on_abort sets smu.V 10 V" in str(card)   # magnet.B: held on a stop


def test_auto_mode_still_approves_a_plan_whose_on_abort_stays_in_its_auto_range(lab, make_engine):
    engine, gate, approver = make_engine([])
    gate.auto = True
    plan = dict(plan="gate sweep quick", setup={"smu.output": "on"}, sweep={"smu.V": {"values": [0, 1, 2]}},
                measure=["smu.I"], on_abort={"smu.V": 1})
    report = engine.run(plan)
    assert report.status == "done", report.message
    assert not approver.requests


# ------------------------------------------------------------------- S7. the notice after a Stop says what is on now

def stop_notice(rt):
    """A person's Stop of work that has the lab, and its notice of what it left on (_after_stop, waited for). A Stop
    that stopped nothing leaves no notice (0.3.63, Tomás F347): the work here is the lab held as a run holds it."""
    assert rt.lock.acquire(timeout=5)
    try:
        rt.stop("human (portal)")
    finally:
        rt.lock.release()
    assert wait_until(lambda: (rt.incident or {}).get("kind") == "stop", 10)


def test_the_notice_after_a_stop_drops_what_was_set_to_safe_since(tmp_path, monkeypatch):
    """Tomás set magnet.B to 0 after a Stop, and lab_status still said "AFTER THE STOP …: still on: … magnet.B -1 T"
    above "magnet: B 0 T". The notice says what is on now, by the latest readings, and goes once nothing is."""
    from labharness.agent import runtime as module
    monkeypatch.setattr(module, "LAB_STATUS_S", 0.0)                 # each look reads again: the field moves unasked
    rt = runtime(tmp_path, [True, True, True])
    assert rt.gate.set("smu", "output", True).ok and rt.gate.set("smu", "V", 1.0).ok
    rt.lab.instruments["magnet"].backend.state.update(B=-1.0, B_actual=-1.0)
    stop_notice(rt)
    assert "smu.V 1 V" in rt.incident_lines()[0] and "magnet.B -1 T" in rt.incident_lines()[0]
    assert rt.gate.set("smu", "V", 0).ok
    status = rt.lab_status()
    assert "smu.V 1 V" not in status and "AFTER THE STOP" in status and "smu.output on" in status
    rt.lab.instruments["magnet"].backend.state.update(B=0.5, B_actual=0.5)      # moved, still on: said as it is now
    status = rt.lab_status()
    assert "magnet.B 500 mT" in status and "-1 T" not in status, status
    assert rt.gate.set("smu", "output", False).ok
    rt.lab.instruments["magnet"].backend.state.update(B=0.0, B_actual=0.0)
    status = rt.lab_status()
    assert "AFTER THE STOP" not in status and rt.incident is None, status


def test_hands_on_after_a_stop_leaves_only_what_it_kept_in_the_notice(tmp_path):
    """Sam's notice said "still on: smu.V 8 V, smu.output on … magnet.B 500 mT" after Hands on had sent the smu to safe."""
    rt = runtime(tmp_path, [True, True])
    assert rt.gate.set("smu", "output", True).ok and rt.gate.set("smu", "V", 1.0).ok
    rt.lab.instruments["magnet"].backend.state.update(B=0.5, B_actual=0.5)
    stop_notice(rt)
    rt.hands_on("Sam")
    status = rt.lab_status()
    line = next(l for l in status.splitlines() if l.startswith("AFTER THE STOP"))
    assert "magnet.B 500 mT" in line and "smu." not in line, line
    rt.hands_off("Sam")


# ------------------------------------------------------------------- Q1. one scan, one card

def test_a_scan_that_writes_a_switch_as_a_word_asks_once_in_the_queue(tmp_path):
    """Jordan's scan from the editor (smu.output: 'on', a quoted word) asked twice: the queue's card, then the plan's for
    the same change. The queue granted the word "on"; the run, its values converted (engine.validate), checked True."""
    rt = runtime(tmp_path, [True])                                   # one answer: a second card fails the item
    rt.queue_add("plan: my first IV\nsetup:\n  smu.output: 'on'\nsweep:\n  smu.V:\n    from: 0\n    to: 1\n"
                 "    points: 11\nmeasure:\n- smu.I\n")
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(60)
    [item] = rt.queue.items
    assert item.status == "done", item.message
    [card] = rt.gate.approver.requests
    assert card.title.startswith("Run the queue") and rt.lab.read("smu", "output") is True


# ------------------------------------------------------------------- S3. an on_abort's card says why it asks

def test_an_on_abort_card_after_a_trip_names_the_plan_the_trip_and_on_abort(lab, make_engine):
    """Sam's sweep tripped on leakage, and the next cards read "Approve drive change on smu? smu.output off → on", with
    nothing of the trip, the plan or its on_abort."""
    engine, gate, approver = make_engine([True, False, False])   # the plan's card, its on_abort's one (0.3.63), a set
    plan = dict(plan="push_the_gate", setup={"smu.output": "on"}, sweep={"smu.V": {"values": [1, 13]}},
                measure=["smu.I"], on_abort={"smu.output": "on", "smu.V": 2})
    report = engine.run(plan)
    assert report.status == "aborted" and "tripped" in report.message, report.message
    run_card, abort_card = approver.requests[:2]
    assert abort_card.title == "After plan push_the_gate stopped, its on_abort asks: run its whole sequence?", \
        abort_card.title
    assert abort_card.items[0].startswith("After plan push_the_gate stopped (smu.V tripped at"), abort_card.items
    assert "its on_abort (going to safe is done) asks for this whole sequence on one yes" in abort_card.items[0]
    assert abort_card.items[1].startswith("1. smu.output off → on") and \
        abort_card.items[2].startswith("2. smu.V 0 V → 2 V"), abort_card.items
    assert lab.read("smu", "output") is False
    assert gate.set("smu", "V", 0.5).action == "declined"            # later cards are plain again
    assert approver.requests[-1].title == "Approve drive change on smu?"


# ------------------------------------------------------------------- S4. a raw chain is checked whole before it goes

def test_a_raw_chain_with_a_part_beyond_the_limits_sends_nothing(lab, make_gate):
    """Sam's 'OUTP ON;SOUR:VOLT 30': the output went on (approved), then 30 V was refused: half a chain was sent."""
    gate, approver = make_gate([])                                   # no card: the chain is refused before any
    r = gate.raw("smu", "OUTP ON;SOUR:VOLT 30")
    assert r.action == "refused" and not r.ok, r.message
    assert "nothing of 'OUTP ON;SOUR:VOLT 30' was sent" in r.message and "'SOUR:VOLT 30'" in r.message
    assert "outside" in r.message and lab.read("smu", "output") is False and not approver.requests


def test_a_raw_chain_whose_parts_each_ask_is_one_card_and_goes_whole_on_its_yes(lab, make_gate):
    """'OUTP ON;SOUR:VOLT 3' showed one card per part, the first saying nothing of 3 V; a yes then a no left the
    output on, and the reply ended "declined"."""
    gate, approver = make_gate([True])
    r = gate.raw("smu", "OUTP ON;:SOUR:VOLT 1")
    assert r.ok, r.message
    assert lab.read("smu", "V") == 1 and lab.read("smu", "output") is True
    [card] = approver.requests
    assert card.title == "Send this chain to smu?", card.title
    assert card.items[0] == "'OUTP ON;:SOUR:VOLT 1': smu.output off → on, then smu.V 0 V → 1 V, in order on one " \
                            "yes: reaches the sample; declined, nothing of it is sent", card.items[0]
    assert card.items[1].startswith("'OUTP ON': smu.output off → on") and \
        card.items[2].startswith("'SOUR:VOLT 1': smu.V 0 V → 1 V"), card.items
    assert "(approved on its chain's card)" in r.message


def test_a_raw_chain_declined_on_its_card_sends_nothing(lab, make_gate):
    gate, approver = make_gate([False])
    r = gate.raw("smu", "OUTP ON;SOUR:VOLT 3")
    assert r.action == "declined" and r.message == "declined: nothing of 'OUTP ON;SOUR:VOLT 3' was sent", r.message
    assert lab.read("smu", "output") is False and lab.read("smu", "V") == 0 and len(approver.requests) == 1


def test_a_raw_chain_with_one_part_that_asks_still_asks_for_that_part(lab, make_gate):
    gate, approver = make_gate([True])
    r = gate.raw("smu", "*CLS;OUTP ON")
    assert r.ok and lab.read("smu", "output") is True, r.message
    assert [c.title for c in approver.requests] == ["Approve drive change on smu?"]


# ------------------------------------------------------------------- S5. a reset under Hands on the sample

def test_a_reset_under_hands_on_the_sample_never_moves_a_held_field(tmp_path):
    """Sam's raw *RST under Hands on took the magnet from 500 mT to 0 T, and its rate from 0.5 to 0.2 T/min, while
    SYST:PRES was refused: temperature and field stay as they are under the lock."""
    rt = runtime(tmp_path)
    magnet = rt.lab.instruments["magnet"].backend
    magnet.state.update(B=0.5, B_actual=0.5, rate=0.5)
    rt.hands_on("Sam")
    r = rt.gate.raw("magnet", "*RST")
    assert r.action == "refused" and "Sam has hands on the sample" in r.message, r.message
    assert rt.lab.read("magnet", "B") == 0.5 and rt.lab.read("magnet", "rate") == 0.5
    rt.hands_off("Sam")


def test_a_reset_under_hands_on_the_sample_never_takes_a_source_away_from_safe(tmp_path):
    """Under the lock smu.compliance_I is at its safe 1 nA; a raw *RST was sent, and set it back to 100 µA."""
    rt = runtime(tmp_path)
    rt.hands_on("Sam")
    assert rt.lab.read("smu", "compliance_I") == 1e-9
    r = rt.gate.raw("smu", "*RST")
    assert r.action == "refused" and "so every drive of smu stays at safe, and a reset could set one away" in r.message
    assert rt.lab.read("smu", "compliance_I") == 1e-9
    r = rt.gate.raw("smu", "*CLS;*RST")                                 # in a chain too: nothing of it goes
    assert r.action == "refused" and "nothing of '*CLS;*RST' was sent" in r.message, r.message
    assert rt.gate.raw("lockin", "*RST").action == "refused"
    rt.hands_off("Sam")
    assert rt.gate.raw("smu", "*RST").ok                                # unlocked: as before


def test_an_instrument_with_no_drives_still_resets_under_hands_on_the_sample(tmp_path):
    """The photon counter's *RST was refused "so counter stays as it is, and a reset would move it": it has no drives,
    and Kelvin reads and measures under the lock."""
    rt = runtime(tmp_path)
    rt.hands_on("Sam")
    assert not rt.lab.instruments["counter"].card.drives
    r = rt.gate.raw("counter", "*RST")
    assert r.ok and r.action == "sent", r.message
    rt.hands_off("Sam")


def test_a_reset_says_what_it_moved_and_changed(lab, make_gate):
    gate, approver = make_gate([])
    lab.instruments["magnet"].backend.state.update(B=0.5, B_actual=0.5, rate=0.5)
    r = gate.raw("magnet", "*RST")
    assert r.ok and "magnet.B 500 mT → 0 T" in r.message, r.message
    assert "then sent '*RST'; it changed magnet.rate 0.5 T/min → 0.2 T/min" in r.message
    [event] = [e for e in gate.log.events() if e.get("method") == "raw"]
    assert "magnet.rate 0.5 T/min → 0.2 T/min" in event["message"]


# ------------------------------------------------------------------- S6. an interlock on a single change's card

def test_a_single_change_card_shows_the_drives_interlock_as_it_reads_now(lab, make_gate):
    """Sam's magnet.B card said only "0 T → 200 mT"; once approved the change was refused: "interlock: magnet.B needs
    tc.T_sample < 10 (now 10 K)". The card says the interlock, its reading with the digits that matter."""
    gate, approver = make_gate([False])
    lab.instruments["tc"].backend.state.update(T_sample=9.99)
    assert gate.set("magnet", "B", 0.2).action == "declined"
    [card] = approver.requests
    assert any(i.startswith("interlock: needs tc.T_sample < 10 (now 9.99") for i in card.items), card.items


def test_a_reading_beside_its_conditions_edge_shows_the_digits_that_tell_them_apart(lab):
    from labharness.gate import shown_against
    spec = lab.instruments["tc"].spec("T_sample")
    assert shown_against(spec, 10.0021763695, 10.0) == "10.002 K"   # units.beside: the figures that tell them apart
    assert shown_against(spec, 9.9996, 10.0) == "9.9996 K"
    assert shown_against(spec, 9.5, 10.0) == "9.5 K" and shown_against(spec, 10.0, 10.0) == "10 K"


# ------------------------------------------------------------------- S12. a card says it leaves the envelope

def test_a_card_says_it_asks_because_the_change_leaves_the_project_envelope(lab, make_gate):
    """Priya's -20 dBm went ahead inside the envelope; the card for -5 dBm didn't say why it asked."""
    gate, approver = make_gate([False])
    assert gate.set("vna", "power", -20).ok and not approver.requests
    assert gate.set("vna", "power", -5).action == "declined"
    [card] = approver.requests
    assert "outside the project envelope (vna.power -90 … -10 dBm, project demo), so a person approves it" in card.items


def test_an_auto_approved_change_outside_the_envelope_never_says_a_person_approves_it(lab, make_gate):
    """Auto mode approved lockin.amplitude 200 mV (outside the envelope's 0 … 100 mV, inside auto mode's 20%), and its
    record read "outside the project envelope (…), so a person approves it"."""
    gate, approver = make_gate([])
    gate.auto = True
    r = gate.set("lockin", "amplitude", 0.2)
    assert r.ok and "(auto-approved)" in r.message, r.message
    [event] = [e for e in gate.log.events() if e.get("answer") == "auto-approved"]
    assert "outside the project envelope (lockin.amplitude 0 … 100 mV, project demo)" in event["request"]
    assert "so a person approves it" not in event["request"], event["request"]


# ------------------------------------------------------------------- S9. the unlock says what stays at safe

def test_the_unlock_says_what_hands_on_the_sample_set_to_safe_and_left_there(tmp_path):
    """Jordan's lock took smu.compliance_I from 100 µA to 1 nA and vna.power to -90 dBm; after the unlock both stayed
    (as intended: nothing is restored) and the next cards said "stops if |smu.I| > 1e-09 A" with nothing to say why."""
    rt = runtime(tmp_path, [True, True])
    assert rt.gate.set("smu", "output", True).ok and rt.gate.set("smu", "V", 1.0).ok
    rt.hands_on("Jordan")
    [said, *_] = rt.hands_off("Jordan") + [""]
    assert said.startswith("Still at safe after Hands on the sample"), said   # test_ux2_portal: a sentence
    assert "smu.compliance_I 1 nA (was 100 µA)" in said and "vna.power -90 dBm (was -30 dBm)" in said
    assert "smu.output off (was on)" in said and rt.lab.read("smu", "compliance_I") == 1e-9


def test_the_unlock_after_a_restart_still_says_what_hands_on_the_sample_set_to_safe(tmp_path):
    """The lock outlasts a restart; what it set to safe didn't (settings kept only who and since), and the unlock
    then said nothing of smu.compliance_I left at 1 nA."""
    pytest.importorskip("starlette")
    from labharness.web.settings import Settings
    rt = runtime(tmp_path, [True, True])
    rt.hands_saved = Settings(tmp_path / "settings.json").set_hands_on
    assert rt.gate.set("smu", "output", True).ok and rt.gate.set("smu", "V", 1.0).ok
    rt.hands_on("Jordan")
    rt.save_hands()                                                   # as the portal does with the lock's answer
    again = runtime(tmp_path / "restarted")                            # Kelvin started again, the lock with it
    again.keep_hands(Settings(tmp_path / "settings.json").hands_on())
    assert again.lab.hands_on and again.hands["by"] == "Jordan"
    [said, *_] = again.hands_off("Jordan") + [""]
    assert "smu.compliance_I 1 nA (was 100 µA)" in said and "smu.output off (was on)" in said, said


def test_hands_on_finished_in_the_background_keeps_what_it_set_to_safe_with_the_lock(tmp_path, monkeypatch):
    """When the stopped work takes long, what reaches the sample goes to safe later, in the background: the portal
    had kept the lock before that, so what it set to safe was never kept for an unlock after a restart."""
    import json
    from labharness.agent import runtime as rtmod
    monkeypatch.setattr(rtmod, "HANDS_WAIT_S", 0.2)
    rt = runtime(tmp_path, [True, True])
    assert rt.gate.set("smu", "output", True).ok and rt.gate.set("smu", "V", 1.0).ok
    kept = []
    rt.hands_saved = lambda hands: kept.append(json.loads(json.dumps(hands)) if hands else None)
    held, release = threading.Event(), threading.Event()

    def work():   # work that has the lab a while yet
        with rt.lock:
            held.set()
            release.wait(10)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    assert held.wait(5)
    assert rt.hands_on("Jordan")[0].startswith("Kelvin stopped")
    rt.save_hands()                                                   # the portal's, with the lock's answer
    assert kept and not kept[-1].get("changed")
    release.set()
    t.join(5)
    assert wait_until(lambda: kept and (kept[-1] or {}).get("changed"), 15), kept
    assert any(c[0] == "smu.compliance_I" and c[2] == 1e-9 for c in kept[-1]["changed"]), kept[-1]


# ------------------------------------------------------------------- S13. a set point's card with its heater off

def test_a_set_points_card_says_it_is_set_back_while_its_heater_is_off(lab, make_gate):
    """Tomás approved tc.setpoint 2 K with the heater off; it was set back to 1.6 K, and the card had said only that
    it wouldn't reach the sample. The card says it is set back at once, and what to do instead."""
    gate, approver = make_gate([True])
    r = gate.set("tc", "setpoint", 2.0)
    assert not r.ok and "set back to" in r.message
    [card] = approver.requests
    assert "tc.heater_range is off, so nothing brings T_sample (1.6" in card.items[0], card.items
    assert "Kelvin sets tc.setpoint back to where T_sample is at once (switch tc.heater_range on first" in card.items[0]


def test_a_levels_card_with_its_output_off_still_says_it_wont_reach_the_sample(lab, make_gate):
    gate, approver = make_gate([True])
    assert gate.set("smu", "V", 1.0).ok
    assert "smu.output is off, so smu.V won't reach the sample" in approver.requests[0].items[0]


# ------------------------------------------------------------------- S18. where a lab watch stops a sweep

def test_a_card_says_which_value_sets_a_lab_watch_off_and_how_many_come_before_it(lab, make_engine):
    """Okafor's R(T) card from 10 to 300 K said "at 300 K, the lab watch on tc.T_sample (above 20 K) stops the run":
    it would stop after its first point, and the card gave no hint where the watch is set."""
    engine, gate, approver = make_engine([False])
    plan = dict(plan="R_of_T", setup={"tc.heater_range": "low"},
                sweep={"tc.setpoint": {"values": [10 + 14.5 * k for k in range(21)]}}, measure=["lockin.X"])
    assert engine.run(plan).status == "declined"
    [card] = approver.requests
    line = next(i for i in card.items if "the lab watch on tc.T_sample" in i)
    assert line == "Foreseen to stop early: tc.setpoint: at 24.5 K (point 2 of 21, so 1 comes before it; the watch's " \
                   "range is the lab config's), the lab watch on tc.T_sample (above 20 K) stops the run", line
    assert card.items[0] == line   # what ends it early heads the card (Erik, Q087; 0.3.63)


def test_where_a_watch_stops_a_sweep_is_counted_in_its_points_not_its_setup_or_after(lab, make_engine):
    """The card said "value 3 of 23, so 2 come before it" for a sweep whose watch stops it at its 2nd point of 21: its
    setup's 10 K and its after's 2 K were counted with the points."""
    engine, gate, approver = make_engine([False, False])
    plan = dict(plan="R_of_T", setup={"tc.heater_range": "low", "tc.setpoint": 10},
                sweep={"tc.setpoint": {"values": [10 + 14.5 * k for k in range(21)]}}, measure=["lockin.X"],
                after={"tc.setpoint": 2})
    assert engine.run(plan).status == "declined"
    line = next(i for i in approver.requests[0].items if "the lab watch on tc.T_sample" in i)
    assert line.startswith("Foreseen to stop early: tc.setpoint: at 24.5 K (point 2 of 21, so 1 comes before it; the "
                           "watch's range"), line
    plan["setup"]["tc.setpoint"] = 25                                  # its setup sets it off before any point
    assert engine.run(plan).status == "declined"
    line = next(i for i in approver.requests[1].items if "the lab watch on tc.T_sample" in i)
    assert line.startswith("Foreseen to stop early: tc.setpoint: at 25 K (as it sets up, before its first point; the "
                           "watch's range"), line


def test_a_queues_card_counts_a_watch_in_the_points_of_the_scan_it_stops(tmp_path):
    rt = runtime(tmp_path, [False])
    rt.queue_add("plan: R_of_T\nsetup: { tc.heater_range: low, tc.setpoint: 10 }\n"
                 "sweep: { tc.setpoint: {from: 10, to: 300, step: 14.5} }\nmeasure: [lockin.X]\n"
                 "after: { tc.setpoint: 2 }")
    rt.queue_start()
    text = str(rt.gate.approver.requests[0])
    assert "at 24.5 K (R_of_T's point 2 of 21, so 1 comes before it;" in text, text


# ------------------------------------------------------------------- S19. the cards' wording

def test_a_switch_the_run_turns_on_then_off_is_said_so(lab, make_engine):
    """Mei's card: "smu.output: now on, plan uses off, on, toward its safe value"."""
    engine, gate, approver = make_engine([False])
    plan = dict(plan="iv", setup={"smu.output": "on"}, sweep={"smu.V": {"values": [0, 1]}}, measure=["smu.I"],
                after={"smu.V": 0, "smu.output": "off"})
    assert engine.run(plan).status == "declined"
    text = str(approver.requests[0])
    assert "smu.output: now off, plan uses on for the run, off at the end" in text, text


def test_only_the_tighter_of_two_guards_on_one_reading_is_shown(lab, make_gate):
    """Mei's card: "stops if |smu.I| > 1e-09 A … or |smu.I| > 2e-09 A" (the lab's guard and the device's)."""
    from labharness.labconfig import Guard
    gate, approver = make_gate([False])
    lab.instruments["smu"].device_guards = {"V": [Guard("smu", "I", 2e-9)]}
    text = gate._guard_text(lab.instruments["smu"], lab.instruments["smu"].spec("V"))
    assert text == "stops if |smu.I| > 1 nA (the lab's guard)", text   # in its unit, and whose (Jordan, F017)


def test_a_line_the_duration_leaves_out_is_said_once_with_how_often(lab, make_engine):
    """Tomás's queue card listed "tc.T_sample's stabilize (counted at its 2.0 min, up to 60.0 min)" six times."""
    from labharness.forecast import Forecast
    engine, gate, approver = make_engine([])
    forecast = Forecast(engine, "the queue")
    forecast.waits += ["tc.T_sample's stabilize (counted at its 2.0 min, up to 60.0 min)"] * 6
    assert forecast._uncounted() == ["Not in its time: tc.T_sample's stabilize (counted at its 2.0 min, up to 60.0 "
                                     "min) (×6)"]


def test_a_limit_refusal_gives_the_value_in_the_limits_unit_too(lab, make_gate):
    """Kenji: "-750 µm is outside [0, 300] mm" read as a value inside them."""
    gate, approver = make_gate([])
    r = gate.set("lockin", "amplitude", 1.5)
    assert "lockin.amplitude 1.5 V is outside" in r.message                  # one unit: as before
    lab.config.instruments["smu"].limits["compliance_I"] = (1e-9, 1e-4)
    r = gate.set("smu", "compliance_I", 1e-3)
    assert "smu.compliance_I 1 mA (0.001 A) is outside the lab config's limits [1e-09, 0.0001] A" in r.message, r.message


# ------------------------------------------------------------------- S11. one "it applies", and what a shutter lets through

def test_an_emission_cards_says_what_it_applies_once(lab, make_gate):
    """Lindqvist's card: "it applies laser.power at 0 mW (its safe value, set first) and laser.shutter at open (as it is
    now); it applies laser.power 2 mW, laser.shutter open", and then the power was 0 mW."""
    gate, approver = make_gate([True, True, True])
    assert gate.set("laser", "power", 2).ok and gate.set("laser", "shutter", True).ok
    assert gate.set("laser", "emission", True).ok and lab.read("laser", "power") == 0
    line, guard = approver.requests[-1].items   # and the guard of what it applies (Sam, F142; 0.3.63)
    assert guard.startswith("laser.power: stops if |tc.T_sample| > 20 K"), guard
    assert line.count("it applies") == 1 and "laser.power 2 mW" not in line, line
    assert "it applies laser.power at 0 mW (its safe value, set first)" in line


def test_a_shutters_card_says_what_reaches_the_sample_through_it(lab, make_gate):
    """Kenji: the shutter-open card didn't say 20 mW would reach the sample."""
    gate, approver = make_gate([False])
    lab.instruments["laser"].backend.state.update(emission=True, power=20.0, shutter=False)
    assert gate.set("laser", "shutter", True).action == "declined"
    assert approver.requests[-1].items[0] == \
        "laser.shutter closed → open: laser.emission is on, so laser.power 20 mW reaches the sample"


# ------------------------------------------------------------------- S16. describe_instrument says the lab's rules

def test_describe_instrument_says_the_lab_configs_rules_on_each_drive(lab, make_gate):
    """Sam and Tomás read lab_config to learn of the magnet's interlock, its hold on a stop and the laser's watch."""
    gate, _ = make_gate([])
    magnet = gate.describe("magnet")
    line = next(l for l in magnet.splitlines() if l.strip().startswith("B "))
    assert "interlock: needs tc.T_sample < 10" in line and "held where it is on a stop (safe_actions)" in line, line
    laser = gate.describe("laser")
    line = next(l for l in laser.splitlines() if l.strip().startswith("emission "))
    assert "a lab watch sets it off when tc.T_sample is above 20 K for 10 s" in line and "auto: never" in line, line
    smu = next(l for l in gate.describe("smu").splitlines() if l.strip().startswith("V "))
    assert "auto: -5 … 5 V" in smu, smu


# ------------------------------------------------------------------- S8. a watch's alarm says what it stopped

def test_a_watchs_alarm_says_it_stopped_a_plan_only_when_one_ran(tmp_path):
    """Sam's alarm said "stopped the running plan" with nothing running."""
    rt = runtime(tmp_path)
    lab = rt.lab
    lab.instruments["laser"].backend.state.update(emission=True, power=10.0)
    for dt in (0, 10):                                              # above 20 K for 10 s (the cryostat would relax it)
        lab.clock.sleep(dt)
        lab.read("tc", "T_sample")
        lab.instruments["tc"].backend.state["T_sample"] = 25.0
        rt.monitor.tick()
    [alarm] = rt.monitor.active()
    assert alarm.actions[0] == "nothing was running to stop", alarm.actions
    rt.monitor.in_use = lambda name: True                         # work has the lab: a queue between items, a ramp
    # with no plan's approval in force it names no plan (Sam, W036: a raw change's ramp was "the running plan")
    assert rt.monitor._stopped_words() == "stopped the work under way (no plan was running)"
    rt.gate._asked = {}                                           # a run, a queue item or a script under its approval
    assert rt.monitor._stopped_words() == "stopped the running plan"
    rt.gate._asked = None
