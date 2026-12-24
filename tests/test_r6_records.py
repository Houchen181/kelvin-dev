"""Records III (0.3.64): who measured, who imported, who approved and how, said truly in every record.

Round 5's people read a declined queue card in the reports of later runs that asked nothing (Jordan), "Operator: import"
or the importer as the operator of another lab's data (Ngozi), nothing of auto mode in an auto-mode run's provenance
(Prof. Adeyemi), and a notebook check that flagged Kelvin's own "(a ± b)eN unit" and passed an exponent on a field's
set point (Mei, Prof. Haines, Wei). One rule decides each fact (provenance.run_cards and operator_of/importer_of,
gate.answer_said with the card's own auto record, numbercheck's units, approval.ai_text); these tests check it the way
the class showed up, a matrix first, then each persona's journey."""
import importlib.util
import json
import re
import threading
import zipfile
from pathlib import Path

import pytest

from test_r5_records import GATE, PIN, answering, lab_runtime, run_id

# a plan that asks nobody: its sweep is a setting, its reading a thermometer's
FRIDGE = "plan: fridge_check\nsweep: {lockin.frequency: {values: [10, 20]}}\nmeasure: [tc.T_sample]\n"


def started_runs(rt):
    """The runs the record says started, oldest first (a queue's reply names none)."""
    return [e["run"] for e in rt.gate.log.events() if e.get("type") == "run_start"]


def queued(rt, text, by="human (portal)"):
    """A Run of this plan through the queue, as the portal's Run is, waited for; the run it started, or None."""
    before = len(started_runs(rt))
    try:
        rt.queue_run_now([text], by=by)
    except ValueError:
        return None
    if rt._queue_thread is not None:
        rt._queue_thread.join(60)
    now = started_runs(rt)
    return now[-1] if len(now) > before else None


def eln_text(rt, run):
    from labharness import eln
    return Path(eln.export(rt, runs=[run])["path"]).read_text(encoding="utf-8")


# ------------------------------------------------------------------ class 2: a card covers only the run it let start

@pytest.mark.parametrize("how", ["queue", "direct"])
@pytest.mark.parametrize("earlier", ["declined", "approved"])
def test_a_card_covers_only_the_run_it_let_start(tmp_path, how, earlier):
    """The class (Jordan F017, Y005): a card is credited to a run only if its answer let that run start, and never a
    card another run started with. A queue card Jordan declined at 03:12:47 headed 'Approvals and alarms' in the
    reports of the fridge check and the delay scan he queued later, which asked nobody; an approved card of an earlier
    run, queued or not, was credited alike."""
    from labharness.agent.approval import WebApprover
    from labharness.provenance import run_cards
    from labharness import rundata
    rt = lab_runtime(tmp_path, WebApprover(timeout=20), user="Jordan Patel")
    gate = GATE.replace("gate_sweep", "fridge_check")   # the same plan's name, so a direct run's title matches too
    try:
        t, done = answering(rt, earlier == "approved")
        first = queued(rt, gate) if how == "queue" else run_id(rt.run(gate)) if earlier == "approved" else \
            (rt.run(gate), None)[1]
        t.join(10)
        assert done.get("ok"), done
        assert (first is not None) == (earlier == "approved"), first
        later = queued(rt, FRIDGE) if how == "queue" else run_id(rt.run(FRIDGE))
        assert later is not None
        events = rt.gate.log.events()
        meta = rundata.meta(rt._run_dir(later))
        assert run_cards(meta, "fridge_check", events) == (None, None)
        text = rt.run_provenance(later)
        assert "declined by Jordan Patel" not in text and "approved by Jordan Patel" not in text, text
        assert "no card was" in text or "none recorded" in text, text
        part = rt._collector().run(later, events)
        assert not [line for _, line in part.events if "Run the queue" in line or "Run plan" in line], part.events
        assert "Run the queue" not in eln_text(rt, later)
    finally:
        rt.close_instruments(5)


def test_jordans_declined_queue_card_stays_with_the_queue_it_stopped(tmp_path):
    """Jordan (F017, Y005), as he ran it: the IV sweep's queue card declined with 'Switch on smu Output first', then
    the fridge check and the delay scan queued. Their reports, the queue's and the ELN carry no approval; the decline is
    in the day's record, once."""
    from labharness.agent.approval import WebApprover
    rt = lab_runtime(tmp_path, WebApprover(timeout=20), user="Jordan Patel")
    try:
        t, _ = answering(rt, False, "Switch on smu Output first")
        assert queued(rt, GATE) is None
        t.join(10)
        runs = [queued(rt, FRIDGE), queued(rt, FRIDGE.replace("fridge_check", "delay_line_scan"))]
        events = rt.gate.log.events()
        report = rt._collector().report(runs)
        for part in report.runs:
            assert not any("declined" in line for _, line in part.events), (part.run_id, part.events)
        day = Path(__import__("labharness.eln", fromlist=["x"]).export(rt, day="today")["path"]).read_text(
            encoding="utf-8").split("## The day's lab record", 1)[1]
        assert day.count("Switch on smu Output first") == 1, day
        assert [e for e in events if e.get("type") == "queue_declined"]
    finally:
        rt.close_instruments(5)
