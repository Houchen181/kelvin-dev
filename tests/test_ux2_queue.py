"""Simulated researchers' findings (2026-12-22, second round) on the queue and the lab's scripts: whose a script's
commands are in the lab's record, the card a script raises as it runs, the queue's rehearsal of its scripts and its
replies, and finding a script by its name."""
import pytest
from test_script_runs import _python, folder, lab, run, script_runtime, write  # noqa: F401 (fixtures)

# ------------------------------------------------------------------ F018, F041, F040: a script's commands and cards

BEYOND = """
from kelvin import lab

def main():
    lab.set("smu.output", "on")
    lab.set("smu.V", 0.5)
    lab.set("smu.V", 0.8)                # beyond the range given: asked, and approved
    try:
        lab.raw("smu", "SOUR:VOLT 9")    # beyond it too: asked, and declined
    finally:
        lab.set("smu.V", 0)
        lab.set("smu.output", "off")

main()
"""


def test_a_scripts_commands_are_filed_under_the_script_and_its_run(lab, folder, tmp_path):
    """Alex's case (F018, F041): iv_gate_v2.py's lab.raw('smu', 'SOUR:VOLT 9') was in the lab's record as
    'agent: declined: smu.V stays 0 V', a plain set with no command and no run, while a plan's steps are filed under
    'plan:<name>'. A script's commands and cards are its own, with its run's id, and a raw command keeps its text."""
    from labharness import provenance
    write(folder, "beyond.py", BEYOND)
    gate, request, report = run(lab, folder, tmp_path, "beyond.py", answers=(True, True, False),
                                drives={"smu.V": [0, 0.5]})
    assert report.status == "aborted", report.message
    events = gate.log.events()
    start = next(k for k, e in enumerate(events) if e.get("type") == "run_start")
    during = [e for e in events[start:] if e.get("type") in ("command", "ask")]
    assert during and all(e["by"] in ("script:beyond.py", "abort:beyond.py") for e in during), \
        [(e["type"], e.get("by")) for e in during]
    assert all(e.get("run") == report.run_id for e in during), [e.get("run") for e in during]
    (raw,) = [e for e in during if e.get("command") == "SOUR:VOLT 9"]
    assert raw["action"] == "declined" and raw["message"].startswith("raw 'SOUR:VOLT 9' → declined: smu.V stays"), raw
    said = provenance.activity(events, since="1h")
    assert "script:beyond.py: raw 'SOUR:VOLT 9' → declined: smu.V stays" in said, said
    assert "agent: declined" not in said, said


def test_a_card_a_script_raises_as_it_runs_names_the_script_its_run_and_what_it_sends(lab, folder, tmp_path):
    """Alex's case (F040): the card iv_gate_v2.py raised mid-run for 9 V read 'Approve drive change on smu? smu.V
    0 V → 9 V', nothing of the script, the run, the raw command or the 0 … 3 V its card had approved: it looked like a
    stray drive change."""
    write(folder, "beyond.py", BEYOND)
    gate, request, report = run(lab, folder, tmp_path, "beyond.py", answers=(True, True, False),
                                drives={"smu.V": [0, 0.5]})
    run_card, set_card, raw_card = gate.approver.requests
    assert set_card.title == raw_card.title == "Script beyond.py asks as it runs: change smu?", set_card.title
    assert set_card.items[0] == ("beyond.py (run %s) sets smu.V to 800 mV as it runs, beyond what its run's card "
                                 "approved (smu.V 0 … 500 mV)" % report.run_id), set_card.items
    assert raw_card.items[0].startswith("beyond.py (run %s) sends 'SOUR:VOLT 9' as it runs, beyond what its run's "
                                        "card approved (smu.V " % report.run_id), raw_card.items
    assert "smu.V 800 mV → 9 V" in raw_card.items[1], raw_card.items   # the change itself, as ever
