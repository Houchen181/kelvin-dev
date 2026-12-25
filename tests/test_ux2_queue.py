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
    # whose, as the Lab panel says it: "script beyond.py", never the record's "script:beyond.py" (0.3.63)
    assert "script beyond.py: raw 'SOUR:VOLT 9' → declined: smu.V stays" in said, said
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


RAW_SWEEP = """
from kelvin import lab

def main():
    lab.set("smu.output", "on")
    try:
        for v in (0.1, 0.2, 0.3, 0.4):
            lab.raw("smu", "SOUR:VOLT %g" % v)
    finally:
        lab.set("smu.V", 0)
        lab.set("smu.output", "off")

main()
"""


def test_a_scripts_ramp_sent_as_raw_commands_keeps_each_command_in_the_activity_view(lab, folder, tmp_path):
    """A review of F018's fix: a script's ramp sent as raw commands was folded into one line that joined the first
    command with the last step's range, "raw 'SOUR:VOLT 0.1' → smu.V 300 mV → 400 mV in 4 steps", for a drive that
    went from 0 V to 400 mV. Each raw command keeps its own line, with what it set."""
    from labharness import provenance
    write(folder, "rawsweep.py", RAW_SWEEP)
    gate, request, report = run(lab, folder, tmp_path, "rawsweep.py", answers=(True,) * 5,
                                drives={"smu.V": [0, 0.5]})
    assert report.status == "done", report.message
    said = provenance.activity(gate.log.events(), since="1h")
    assert "in 4 steps" not in said, said
    for cmd, before, after in (("0.1", "0 V", "100 mV"), ("0.2", "100 mV", "200 mV"), ("0.3", "200 mV", "300 mV"),
                               ("0.4", "300 mV", "400 mV")):
        assert "script rawsweep.py: raw 'SOUR:VOLT %s' → smu.V %s → %s" % (cmd, before, after) in said, said


# ------------------------------------------------------------------ F097: a refusal's lines, numbered as queue_show

def queue_runtime(tmp_path, answers=()):
    pytest.importorskip("mcp")
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover(list(answers)), tmp_path / "data", None)
    rt.auto_report = "off"
    return rt


ZERO_FIELD = """plan: R_zero_field_12K
setup: {smu.V: 0, lockin.amplitude: 0.01}
time: {every: 5, for: 30}
measure: [lockin.X, tc.T_sample]"""


def test_a_queue_refusal_says_each_line_once_and_numbers_items_as_queue_show_does(tmp_path):
    """Tomás's case (F097): with the field held at 583.7 mT, queue_start answered 'interlock: magnet.B needs
    tc.T_sample < 10, but it would be at 583.7 mT while tc.T_sample is at 12 K (#1 stabilize at 12 K sets ...)' twice,
    and called the 12 K step #1, its place among the waiting items, where queue_show called it #11."""
    rt = queue_runtime(tmp_path, [True] * 3)
    rt.queue_add("step: a moment\nwait: 1")
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(60)
    assert "1. [done] step a moment" in rt.queue_show()
    assert rt.set("magnet", "B", 0.5).startswith("magnet.B 0 T → 500 mT")   # held up, as a stopped sweep left it
    rt.queue_add("step: stabilize at 12 K\nset: {tc.heater_range: medium, tc.setpoint: 12}")
    rt.queue_add(ZERO_FIELD)
    said = rt.queue_start()
    line = ("interlock: magnet.B needs tc.T_sample < 10, but it would be at 500 mT while tc.T_sample is at 12 K "
            "(#2 stabilize at 12 K sets tc.setpoint to 12 K)")
    assert said.startswith("the queue did not start") and line in said, said
    assert said.count("interlock: magnet.B needs") == 1, said
    assert "2. [waiting] step stabilize at 12 K" in rt.queue_show()


# ------------------------------------------------------------------ F074, F100, F008: the queue's dry run and its scripts

IV_GATE = """
from kelvin import lab, record

VMAX = 2.0   # top of the sweep, V

def main():
    lab.set("smu.output", "on")
    try:
        for k in range(5):
            v = VMAX * k / 4
            lab.set("smu.V", v)
            record(V=v, I=lab.get("smu.I"))
    finally:
        lab.set("smu.V", 0)
        lab.set("smu.output", "off")

main()
"""

VISA = """
import pyvisa
smu = pyvisa.ResourceManager().open_resource("GPIB0::24::INSTR")
smu.write("SOUR:VOLT 0.1")
smu.write("SOUR:VOLT 0")
"""


def test_the_queues_dry_run_rehearses_its_scripts_and_says_each_items_time(lab, folder, tmp_path):
    """Alex's case (F074, F100): queue_start's dry run said 'the 4 waiting items would take ~12.3 min without its 2
    scripts (a script can't be rehearsed)', though run_script's dry_run rehearsed the same iv_gate.py in 19 s of lab
    time; and nothing item by item to plan a night with. It rehearses each script it can, as run_script's dry_run
    does, says each item's time, and why a script it can't rehearse wasn't."""
    from labharness import ScriptedApprover
    write(folder, "iv_gate.py", IV_GATE)
    write(folder, "visa.py", VISA)
    rt = script_runtime(lab, folder, tmp_path)
    rt.queue_add("script: iv_gate.py\ndrives: {smu.V: [0, 2]}")
    rt.queue_add("step: settle\nset: {smu.output: on}\nwait: 30")   # a drive: the queue's own card asks for it
    rt.queue_add("script: visa.py")
    said = rt.queue_start(dry_run=True)
    assert "would take ~" in said and "of lab time, without the script it couldn't rehearse:" in said, said
    lines = said.splitlines()
    assert any(x.startswith("  #1 iv_gate.py: ~") for x in lines), said          # rehearsed, with its time
    assert "  #2 settle: ~30 s" in lines, said
    assert any(x.startswith("  #3 visa.py: not rehearsed: visa.py doesn't use kelvin.lab") for x in lines), said
    assert "can't be rehearsed)" not in said and "would fail" not in said and rt.queue.state == "idle", said
    rt.gate.approver = ScriptedApprover([False])
    assert rt.queue_start().startswith("declined")                                  # its card says why each asks
    card = "\n".join(rt.gate.approver.requests[0].items)
    # each script approved here for this queue run (0.3.62), with the range its drives give: shown, a drive's range
    assert "#1 iv_gate.py: smu.V: now 0 V, the script uses 0 … 2 V, as asked (drives)" in card, card
    assert "can't be rehearsed" not in str(rt.gate.approver.requests[0]), card   # nowhere on the card


WATCH = """
from kelvin import lab, record
import time

def main():
    k = 0
    while True:
        record(k=k, I=lab.get("smu.I"))
        time.sleep(60)
        k += 1

main()
"""


def test_the_queues_dry_run_says_a_script_whose_rehearsal_was_stopped_before_it_ended(lab, folder, tmp_path,
                                                                                    monkeypatch):
    """A review of F074's fix: a logging script that never ends by itself, its rehearsal stopped when its time ran
    out, was given as '#1 watchT.py: ~44.8 h' and the queue as taking ~44.8 h, with no word that it would hold the
    queue all night; run_script's dry_run says 'it ended on Stop'. (Its rehearsal's time cut short for the test.)"""
    from labharness import scriptrun
    real = scriptrun.rehearse
    monkeypatch.setattr(scriptrun, "rehearse", lambda *a, **k: real(*a, **dict(k, seconds=3.0)))
    write(folder, "watchT.py", WATCH)
    rt = script_runtime(lab, folder, tmp_path)
    rt.queue_add("script: watchT.py")
    rt.queue_add("step: settle\nwait: 30")
    said = rt.queue_start(dry_run=True)
    lines = said.splitlines()
    assert lines[1].startswith("the 2 waiting items would take at least ~"), said
    line = next(x for x in lines if x.startswith("  #1 watchT.py: "))
    assert line.startswith("  #1 watchT.py: at least ~") and line.endswith(
        ": it hadn't ended by itself when its rehearsal was stopped"), said
    assert "  #2 settle: ~30 s" in lines and "would fail" not in said, said


def test_the_queues_dry_run_holds_the_lab_only_to_copy_it(lab, folder, tmp_path, monkeypatch):
    """A review of F074's fix: the queue's dry run rehearsed its scripts with the lab held, up to a minute of real time
    each, so every chat's and the portal's work on the lab waited (a set asked 1.5 s in answered at 7.1 s, as the dry
    run ended). run_script's dry_run holds the lab only to copy it, and so does the queue's."""
    from labharness import scriptrun
    real, held = scriptrun.rehearse, []

    def rehearse(*a, **k):   # who has the lab while a script is rehearsed: nobody
        held.append(rt.lock.owner()[0])
        return real(*a, **k)
    monkeypatch.setattr(scriptrun, "rehearse", rehearse)
    write(folder, "iv_gate.py", IV_GATE)
    rt = script_runtime(lab, folder, tmp_path)
    assert "it ended by itself" in rt.run_script("iv_gate.py", dry_run=True)
    rt.queue_add("script: iv_gate.py\ndrives: {smu.V: [0, 2]}")
    rt.queue_add("step: settle\nset: {smu.output: on}\nwait: 30")
    said = rt.queue_start(dry_run=True)
    assert "  #1 iv_gate.py: ~" in said and "  #2 settle: ~30 s" in said, said
    assert held == [None, None], held
    assert rt.lock.owner() == (None, None) and rt.queue.state == "idle"


def test_the_queues_card_says_its_time_leaves_out_its_scripts(lab, folder, tmp_path):
    """A review of F074's and F101's fixes: the queue's dry run counts its scripts' rehearsed time ('~10.5 min'), but
    the very next card read 'Run the queue: 1 script and 1 step, ~30 s', nothing said of the script's time, while
    safety.md said the card and the dry run count the same way. The card's time is 'at least', and it names what it
    leaves out."""
    from labharness import ScriptedApprover
    write(folder, "iv_gate.py", IV_GATE)
    rt = script_runtime(lab, folder, tmp_path)
    rt.queue_add("script: iv_gate.py\ndrives: {smu.V: [0, 2]}")
    rt.queue_add("step: settle\nset: {smu.output: on}\nwait: 30")
    rt.gate.approver = ScriptedApprover([False])
    assert rt.queue_start().startswith("declined")
    card = rt.gate.approver.requests[0]
    assert card.title == "Run the queue: 1 script and 1 step, at least ~30 s", card.title
    assert "Not in the ~30 s: #1 iv_gate.py, a script, whose time is its own" in card.items, card.items


def test_the_queues_dry_run_says_a_reading_that_would_not_settle(tmp_path):
    """Tomás's case (F071): a stabilize window of 5 mK on a thermometer with 2 mK of noise waited its whole hour at
    2 K, 'measured anyway', and nothing said so before the night. The dry run, on the simulated lab, says which
    item's reading would not settle and how long it would wait."""
    rt = queue_runtime(tmp_path)
    rt.queue_add("step: stabilize at 2 K\nset: {tc.heater_range: low, tc.setpoint: 2}\n"
                 "stabilize: {read: tc.T_sample, within: 0.0005, for: 60, timeout: 600}")
    said = rt.queue_start(dry_run=True)
    assert "  #1 stabilize at 2 K: ~10" in said and "tc.T_sample did not settle within 500 µK in 10.0 min" in said, \
        said


# ------------------------------------------------------------------ F139, F071: the queue's replies and its account

def test_the_morning_account_says_a_step_that_never_settled(tmp_path):
    """Tomás's case (F071): queue item 1 'did not settle within 5 mK in 60.0 min; measured anyway', an hour gone, and
    the account of the night listed it only as 'Done: #1 stabilize at 2 K'."""
    rt = queue_runtime(tmp_path, [True])
    rt.queue_add("step: stabilize at 2 K\nset: {tc.heater_range: low, tc.setpoint: 2}\n"
                 "stabilize: {read: tc.T_sample, within: 0.0005, for: 60, timeout: 600}")
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(120)
    account = rt.queue_show().split("last run:")[1]
    assert "Done: #1 stabilize at 2 K: tc.T_sample did not settle within 500 µK in 10.0 min" in account, account


TOO_WARM = ("step: stabilize at 12 K\nset: {tc.heater_range: low, tc.setpoint: 12}\n"
            "stabilize: {read: tc.T_sample, within: 0.02, for: 60, timeout: 3600}")


def test_the_queues_replies_say_a_failure_once(tmp_path):
    """Tomás's case (F139): each queue_edit and queue_change 'again' answered with the whole queue and a 'last run'
    block that said the same 12 K alarm sentence three or four times (the queue's state, the account's first line, the
    item's line, its alarm). queue_show says it on the item's line and in the account, where its alarm keeps its own
    words (an alarm is never only a reference); an edit's answer says it once."""
    rt = queue_runtime(tmp_path, [True] * 3)
    rt.queue_add(TOO_WARM, note="T point 12 K")
    rt.queue_add("step: back to base temperature\nset: {tc.setpoint: 2}")
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(120)
    words = "T_sample has not got closer to 12 K"
    shown = rt.queue_show()
    assert rt.queue.items[0].status == "failed" and words in rt.queue.items[0].message, shown
    assert shown.splitlines()[0] == "queue: paused (at #1 stabilize at 12 K: its line says why)", shown
    assert shown.count(words) == 3, shown                       # its line, the account's, and its alarm's
    assert "and paused at #1 stabilize at 12 K, below" in shown, shown
    assert "Alarms while it ran: " in shown and shown.split("Alarms while it ran: ")[1].count(words) == 1, shown
    edited = rt.queue_edit(2, "step: back to base temperature\nset: {tc.setpoint: 2}\nwait: 5")
    assert edited.count(words) == 1 and edited.endswith("last run: queue_show has its account"), edited
    again = rt.queue_change("again", 1)
    assert again.count(words) == 1 and "1. [waiting] step stabilize at 12 K" in again, again


def test_the_queue_names_the_copy_of_a_step_that_paused_it(tmp_path):
    """A review of F139's fix: 'stabilize at 12 K' failed (#1) and paused the queue; a copy of it (#3), queued after a
    step back to base temperature, failed in the same words, and queue_show's first line said 'paused (at #1 ...)',
    an old failure, while its account below said 'paused at #3'. It names the one that paused it."""
    rt = queue_runtime(tmp_path, [True] * 6)
    rt.queue_add(TOO_WARM)
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(120)
    rt.queue_add("step: back to base temperature\nset: {tc.setpoint: 2}\n"
                 "stabilize: {read: tc.T_sample, within: 0.5, for: 10, timeout: 3600}")
    rt.queue_add(TOO_WARM)
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(240)
    shown = rt.queue_show()
    first, copy = rt.queue.items[0], rt.queue.items[2]
    said = "tc.setpoint: T_sample has not got closer to 12 K"   # the same failure (its reading may differ a little)
    assert first.status == copy.status == "failed" and first.message.startswith(said) \
        and copy.message.startswith(said), shown
    assert shown.splitlines()[0] == "queue: paused (at #3 stabilize at 12 K: its line says why)", shown
    assert "and paused at #3 stabilize at 12 K, below" in shown, shown


# ------------------------------------------------------------------ F099: a script imported, by its name; MCP's folders

def test_a_script_imported_in_the_runs_pane_is_found_by_its_name_without_py(lab, folder, tmp_path):
    """Alex's case (F099): run_script 'iv_gate' answered 'no script iv_gate in the lab's scripts folders (none named)',
    with no word of the iv_gate.py a person had imported in the Runs pane."""
    mine = tmp_path / "mine"
    mine.mkdir()
    write(mine, "iv_gate.py", IV_GATE)
    write(mine, "iv_gate_v3.py", IV_GATE)
    rt = script_runtime(lab, folder, tmp_path)
    rt.scripts_folders = lambda: []                                   # no scripts folder, as in Alex's lab
    rt.library_import(str(mine / "iv_gate.py"))
    rt.library_import(str(mine / "iv_gate_v3.py"))
    said = rt.check_script("iv_gate")
    assert said.startswith("iv_gate.py in %s" % mine.resolve()), said
    nope = rt.check_script("iv_gat")
    assert nope.startswith("can't run it: no script iv_gat in the lab's scripts folders (none named); imported in "
                           "the Runs pane: iv_gate.py, iv_gate_v3.py"), nope
    assert rt.queue_add("script: iv_gate_v3").startswith("added script iv_gate_v3")   # as a queued item takes it


def test_with_no_scripts_folder_an_agent_over_mcp_is_told_how_one_is_added(lab, folder, tmp_path):
    """Alex's case (F099): save_script over MCP said 'a person adds one in Settings (...)'; kelvin-mcp has no
    Settings: a person names its scripts folders with --scripts."""
    rt = script_runtime(lab, folder, tmp_path)
    rt.scripts_folders = lambda: []
    assert "in Settings" in rt.run_script("sweep.py")      # the app's way
    rt.scripts_added = "a person starts kelvin-mcp with --scripts <folder> (again for each other one)"
    # save_script saves Kelvin's own in its own folder then (F091, 0.3.62); run_script still says how to add one
    assert "in Kelvin's own folder, as this lab has no scripts folder" in rt.save_script("mine", "print(1)\n")
    assert "Settings" not in rt.run_script("sweep.py"), rt.run_script("sweep.py")
    assert "--scripts" in rt.run_script("sweep.py")


# ------------------------------------------------------------------ F101: a script's card says how long

def test_a_scripts_card_says_how_long_its_run_takes(lab, folder, tmp_path):
    """Alex's case (F101): the 'Run script iv_gate.py?' card gave no time, which safety.md says every card gives; its
    rehearsal had just said 19 s of lab time. (Its SIMULATOR tag is the card's own, shown beside its text.)"""
    import re
    from labharness import ScriptedApprover, scriptrun
    write(folder, "iv_gate.py", IV_GATE)
    rt = script_runtime(lab, folder, tmp_path)
    rt.gate.approver = ScriptedApprover([False] * 3)
    assert rt.run_script("iv_gate.py").startswith("declined")
    first = rt.gate.approver.requests[0]
    whole = first.items + first.details   # the whole card: its lines shown and its details (gate.brief_card)
    assert "How long: not known before it runs; run_script's dry_run rehearses it and says" in whole, whole
    assert rt.where(first) == "SIMULATOR"
    assert "it ended by itself after" in rt.run_script("iv_gate.py", dry_run=True)
    assert rt.run_script("iv_gate.py").startswith("declined")
    second = rt.gate.approver.requests[1]
    whole = second.items + second.details
    line = next(i for i in whole if i.startswith("How long: "))
    assert re.match(r"How long: its rehearsal on the simulated lab at \d\d:\d\d: it ended by itself after .+ of lab "
                    r"time", line), line
    assert whole[-1] == line and scriptrun.EXPERIMENT_ASKS not in whole, whole   # said once:
    assert scriptrun.EXPERIMENT_ASKS in rt.check_script("iv_gate.py")       # by check_script, not each card (F095)
    assert rt.run_script("iv_gate.py", params={"VMAX": 1.0}).startswith("declined")   # another text: not rehearsed
    third = rt.gate.approver.requests[2]
    assert any(i.startswith("How long: not known") for i in third.items + third.details)
    assert "How long: its rehearsal on the simulated lab at " in rt.check_script("iv_gate.py")


OWN = """
from kelvin import lab, record


def main():
    for k in range(3):
        record(k=k, I=lab.get("smu.I"))


main()
"""


def test_the_card_of_kelvins_own_script_says_nothing_against_its_rehearsal(lab, folder, tmp_path):
    """A review of F101's fix: the card of one of Kelvin's own scripts, just rehearsed, read 'How long: its rehearsal
    on the simulated lab at 23:13: it ended by itself after 0 s ...' and then, its last line, 'A script can't be
    rehearsed on the simulated lab, so a person approves each run', the claim F074 and F008 took off the queue's
    card."""
    from labharness import ScriptedApprover, scriptrun
    rt = script_runtime(lab, folder, tmp_path)
    assert rt.save_script("mine", OWN).startswith("saved")
    assert "it ended by itself" in rt.run_script("mine.py", dry_run=True)
    rt.gate.approver = ScriptedApprover([False])
    assert rt.run_script("mine.py").startswith("declined")
    card = rt.gate.approver.requests[0]
    whole = card.items + card.details   # the whole card: its lines shown and its details (gate.brief_card)
    assert any(i.startswith("How long: its rehearsal on the simulated lab at ") for i in whole), whole
    assert scriptrun.OWN_ASKS not in whole, whole                             # who approves it: check_script's (F095)
    assert "can't be rehearsed" not in str(card), card.items
