"""Round 7 gap pass, cards: short cards with the risk first (gate.brief_card, the one place every card goes through).

Nearly every persona of round 6 asked for cards "about half as long" with "the most important line first". Every
card kind the gate makes on tests/simlab keeps the contract: its first line states the change and its most serious
risk, it shows at most 6 lines (title and 5), each short, nothing twice and never three levels of brackets; the
rest is in its details, shown collapsed, and nothing it said before is lost (the record keeps it all)."""
import re

import pytest

from labharness import ScriptedApprover, gate as gate_mod, scriptrun
from labharness.gate import CARD_LINES, LINE_CHARS, SAYS_ITSELF, ApprovalRequest, brief_card, clauses, \
    flat_brackets, _risk_rank, _RISK
from simlab import build_virtual_lab, demo_envelope


def runtime(tmp_path):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    lab = build_virtual_lab(seed=1)
    rt = LabRuntime(lab, ScriptedApprover([True] * 60), tmp_path / "data", demo_envelope(lab))
    rt.auto_report = "off"
    rt.informed = []
    rt.approver.inform = lambda request, reasons: rt.informed.append(request)
    return rt


GATE_PUSH = ("plan: gate_push\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 10, to: 13, step: 0.5}}\nsettle: 0.5\n"
             "measure: [smu.I]\n")
LOCKIN_Q = ("plan: lockin_q%d\nsetup: {lockin.amplitude: 0.2}\ntime: {every: 1, points: 2}\nmeasure: [lockin.X]\n"
            "after: {lockin.amplitude: 0}\n")


def _single(rt, tmp_path):
    rt.gate.set("smu", "V", 3.0)


def _single_on(rt, tmp_path):
    rt.gate.set("smu", "output", True)
    rt.gate.set("smu", "V", 3.0)


def _chain(rt, tmp_path):
    rt.gate.raw("smu", "OUTP ON;SOUR:VOLT 3")


def _laser(rt, tmp_path):
    for p, v in (("emission", True), ("shutter", True), ("power", 45)):
        rt.gate.set("laser", p, v)


def _magnet(rt, tmp_path):
    rt.gate.set("tc", "heater_range", "low")
    rt.gate.set("magnet", "B", 1.0)


def _plan(rt, tmp_path):
    rt.run("plan: iv\nsetup: {smu.output: on, smu.compliance_I: 1.0e-8}\nsweep: {smu.V: {from: 0, to: 2, step: 0.1}}\n"
           "measure: [smu.I]\nafter: {smu.V: 0, smu.output: false}\n")


def _on_abort(rt, tmp_path):   # the plan's card, then its stopped on_abort's card for the whole sequence
    rt.gate.auto = True
    rt.run(GATE_PUSH + "on_abort: {lockin.amplitude: 0.2}\n")


def _queue(rt, tmp_path):
    for i in range(9):   # a 9-item queue's card (round 6)
        rt.queue_add(LOCKIN_Q % i)
    rt.queue_start()
    if rt._queue_thread is not None:
        rt._queue_thread.join(120)


def _script(rt, tmp_path):
    folder = tmp_path / "scripts"
    folder.mkdir()
    path = folder / "ramp.py"
    path.write_text("from kelvin import lab\nfor v in (0.5, 1.0, 2.0):\n    lab.set('smu.V', v)\n"
                    "lab.set('lockin.amplitude', 0.05)\n", encoding="utf-8")
    request = scriptrun.approval(rt.gate, scriptrun.prepare(rt.lab, str(path), [folder]))[0]
    rt.gate.ask(request)


def _auto(rt, tmp_path):
    rt.gate.set("tc", "heater_range", "low")
    rt.gate.auto = True
    rt.gate.set("tc", "setpoint", 5.0)
    rt.gate.set("magnet", "B", 0.5)


KINDS = {"single set, output off": _single, "single set, output on": _single_on, "chain": _chain, "laser": _laser,
         "magnet": _magnet, "plan": _plan, "on_abort and its sequence": _on_abort, "queue of 9": _queue,
         "script": _script, "auto mode": _auto}


def _depth(text):
    d = most = 0
    for ch in text:
        d += (ch == "(") - (ch == ")")
        most = max(most, d)
    return most


@pytest.mark.parametrize("kind", list(KINDS))
def test_every_card_kind_keeps_the_brevity_contract(tmp_path, kind, monkeypatch):
    before = []
    real = gate_mod.brief_card

    def snap(request):
        if not getattr(request, "details", None):   # the card as its builder made it, before it was shaped
            before.append((id(request), request.title, list(request.items)))
        return real(request)
    monkeypatch.setattr(gate_mod, "brief_card", snap)
    rt = runtime(tmp_path)
    KINDS[kind](rt, tmp_path)
    shown = list(rt.approver.requests) + list(rt.informed)
    assert shown, kind
    made = {k: (t, items) for k, t, items in before}
    for card in shown:
        lines = [card.title] + card.items
        assert len(card.items) <= CARD_LINES, str(card)                     # at most 6 lines shown
        for line in card.items:
            assert not LINE_CHARS or len(line) <= LINE_CHARS or len(clauses(line)) == 1, line
        everything = card.items + card.details
        assert len(everything) == len(set(everything)), str(card)          # nothing said twice
        assert all(_depth(x) <= 2 for x in lines + card.details), str(card)  # never three levels of brackets
        title, items = made.get(id(card), (card.title, card.items))
        whole = str(card)
        for item in items:                                                 # nothing lost: it may only move
            for clause in clauses(flat_brackets(item)):
                assert clause.strip(" :") in whole, (clause, whole)
        worst = min([_risk_rank(i) for i in items] or [len(_RISK)])
        if worst < len(_RISK) and not (items and items[0].endswith(":")):
            assert _risk_rank(card.items[0]) <= worst or _risk_rank(card.title) <= worst, str(card)


def test_a_drive_change_says_its_move_then_its_risk_first(tmp_path):
    rt = runtime(tmp_path)
    _single_on(rt, tmp_path)
    assert rt.approver.requests[-1].items[0].startswith("smu.V 0 V → 3 V: reaches the sample, as smu.output is on")
    rt = runtime(tmp_path / "b")
    _single(rt, tmp_path)
    assert rt.approver.requests[-1].items[0].startswith("smu.V 0 V → 3 V: smu.output is off, so smu.V won't reach")


def test_a_chain_card_says_its_moves_and_the_risk_on_its_first_line(tmp_path):
    rt = runtime(tmp_path)
    _chain(rt, tmp_path)
    first = rt.approver.requests[-1].items[0]
    assert "smu.output off → on, then smu.V 0 V → 3 V" in first and "reaches the sample" in first, first


def test_a_run_card_puts_its_riskiest_line_first(tmp_path):
    rt = runtime(tmp_path)
    _on_abort(rt, tmp_path)
    plan = next(c for c in rt.approver.requests if c.title.startswith("Run plan gate_push"))
    assert plan.items[0].startswith("Auto mode does not cover this run"), str(plan)


def test_long_cards_move_the_rest_to_details_and_the_record_keeps_it():
    items = ["x.V 0 V → %d V; ramp 1 V/s (~%d s); stops if |x.I| > 1 nA (the lab's guard (read (now) 1 fA))" % (k, k)
             for k in range(1, 10)] + ["a line that is fine", "This approval covers every item now waiting."]
    r = brief_card(ApprovalRequest("Run the queue: 9 scans, ~1 h", list(items)))
    assert len(r.items) <= CARD_LINES and r.details
    assert "((" not in str(r) and all(_depth(x) <= 2 for x in r.items + r.details)
    for k in range(1, 10):
        assert "x.V 0 V → %d V" % k in str(r)                               # every fact still in the record


@pytest.mark.parametrize("kind", ["chain", "single set, output on", "queue of 9"])
def test_a_card_shaped_twice_is_shaped_once(tmp_path, kind):
    """The approver shapes a card again with its notes (WebApprover): the replayed chain card said "reaches the
    sample: reaches the sample"."""
    import copy
    rt = runtime(tmp_path)
    KINDS[kind](rt, tmp_path)
    for card in rt.approver.requests:
        again = brief_card(copy.deepcopy(card))
        assert (again.items, again.details) == (card.items, card.details), str(again)


def test_a_card_that_fits_is_left_as_it_was():
    r = brief_card(ApprovalRequest("Send raw command?", ["'*CLS' to lockin: clears its status bytes"]))
    assert r.items == ["'*CLS' to lockin: clears its status bytes"] and r.details == []


def test_the_on_abort_sequence_card_still_asks_for_its_steps_in_the_record():
    from labharness.gate import card_said
    r = brief_card(ApprovalRequest("After plan p stopped, its on_abort asks: run its whole sequence?", [
        "After plan p stopped (smu.V tripped at 12.05 V: |smu.I| = 10.01 nA > 1 nA), its on_abort (going to safe is "
        "done) asks for this whole sequence on one yes; declined, none of it runs and its drives stay at safe:",
        "1. lockin.amplitude 0 V → 200 mV; ramp 1 V/s (~0.2 s)", "Auto mode does not cover this: it follows a trip"]))
    assert r.items[0].endswith(":") and card_said(r)[1] == "1. lockin.amplitude 0 V → 200 mV", str(r)


def test_the_portal_and_the_approval_page_show_details_collapsed(tmp_path):
    from pathlib import Path
    import labharness
    root = Path(labharness.__file__).parent
    app = (root / "web" / "static" / "app.js").read_text(encoding="utf-8")
    ui = (root / "agent" / "ui.html").read_text(encoding="utf-8")
    assert re.search(r'h\("details", \{ class: "approval-details" \}', app) and "approvalDetails(ev.details" in app
    assert 'el("details"' in ui and "r.details" in ui


def test_web_approver_entries_carry_the_details(tmp_path):
    from labharness.agent.approval import WebApprover
    w = WebApprover(timeout=0.2)
    seen = []
    w.subscribe(seen.append)
    long = ["x.V 0 V → %d V; ramp 1 V/s; stops if |x.I| > 1 nA" % k for k in range(9)]
    assert w.approve(ApprovalRequest("Run the queue: 9 scans", list(long))) is False   # nobody answered
    assert seen[0]["details"] and len(seen[0]["items"]) <= CARD_LINES
    assert w.history_list()[0]["details"] == seen[0]["details"]


def test_a_refused_change_stays_refused_and_auto_mode_still_asks_near_an_edge(tmp_path):
    """Never weakened: the card's new shape changes no answer (a lab limit refuses, the interlock margin asks)."""
    rt = runtime(tmp_path)
    r = rt.gate.set("laser", "power", 80)
    assert not r.ok and r.action == "refused"
    g = rt.gate
    assert g.set("tc", "heater_range", "low").ok and g.set("magnet", "B", 1.0).ok
    n = len(rt.approver.requests)
    g.auto = True
    r = g.set("tc", "setpoint", 9.95)
    assert len(rt.approver.requests) == n + 1 and "auto-approved" not in r.message
    assert SAYS_ITSELF   # titles of run cards are unchanged


@pytest.mark.parametrize("question", ["what envelope is active?", "why did the excitation change without a card?",
                                      "who set the project envelope"])
def test_f011_kelvin_help_answers_from_the_active_envelope(tmp_path, question):
    """Dr. Larsen F011: kelvin_help answered an envelope question from the documentation alone."""
    from labharness import guide
    rt = runtime(tmp_path)
    said = guide.search(question, instruments=list(rt.lab.instruments), kit=guide.kit(rt.lab),
                        envelope=rt.gate.envelope_said())
    first = said.splitlines()[0]
    assert first.startswith("Active now: project envelope demo, set by Prof. Adeyemi"), said
    assert "lockin.amplitude 0 … 100 mV" in first and "the owner changes it" in first.lower(), first
    none = guide.search(question, envelope="")
    assert none.startswith("No project envelope is active"), none
    other = guide.search("how do I queue runs", envelope=rt.gate.envelope_said())
    assert "Active now" not in other
