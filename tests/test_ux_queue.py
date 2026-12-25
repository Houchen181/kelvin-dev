"""Simulated researchers' findings (2026-12-22) on queue items, the lab's scripts run through Kelvin, and whom a run
is credited to: what a reading says while a script drives, a queued script's narrowed ranges, a script's units, the
script's card, a declined drive's record, the queue's replies and its name."""
import importlib.util

import pytest
from test_experiments import approve_everything, wait_until
from test_script_runs import _python, folder, lab, script_runtime, write  # noqa: F401 (fixtures)

from labharness.scanqueue import load_script_item

HOLDS = """
import time
from kelvin import lab, live, record

def main():
    lab.set("smu.output", "on")
    for v in (1.5, 1.6):
        lab.set("smu.V", v)
        record(V=v, I=lab.get("smu.I"))
    while not live("Go", False):
        time.sleep(0.05)
    lab.set("smu.V", 0)

main()
"""


# ------------------------------------------------------------------ QS1: a reading while a script drives

def test_a_reading_while_a_script_runs_says_what_the_script_set(lab, folder, tmp_path):
    """Alex's case: get_value during a script said 'smu.V = 0 V, read 36 s ago' while the script had it at 1.6 V."""
    write(folder, "holds.py", HOLDS)
    rt = script_runtime(lab, folder, tmp_path, timeout=30)
    person = approve_everything(rt)
    try:
        rt.run_script("holds.py", background=True)
        wait_until(lambda: (rt.live or {}).get("done", 0) >= 2 or rt.queue.state != "running", 60)
        said = rt.get("smu", "V")
        assert said.startswith("smu.V = 1.6 V, set by the run") and "not read now" in said, said
        assert rt._kept("smu")["I"][2] == "measured by the run"
        status = rt.lab_status()
        assert "V 1.6 V* (set by the run" in status, status
        assert rt.reading_now("smu.I")[1] is None                 # a check in the background takes it too
        rt.set_live("Go", True)
        wait_until(lambda: rt.queue.state != "running", 60)
    finally:
        person.set()


# ------------------------------------------------------------------ QS2: a queued script item narrows its drives

OPEN = """
from kelvin import lab

VMAX = 2.0   # V: the top of the sweep

def main():
    up = [VMAX * i / 4 for i in range(5)]
    for v in up:
        lab.set("smu.V", v)
    lab.set("smu.V", 0)

main()
"""


def cards(rt, answer=True):
    """A person who answers every card, keeping each (its title and lines), until the test ends (the event)."""
    import threading
    asked, done = [], threading.Event()

    def run():
        while not done.is_set():
            e = rt.approver.wait_for_pending(timeout=0.3)
            if e:
                asked.append(e["title"] + "\n" + "\n".join(e["items"]))
                rt.approver.answer(e["id"], answer)
    threading.Thread(target=run, daemon=True).start()
    return asked, done


def test_a_queued_script_item_takes_drives_as_run_script_does(lab, folder, tmp_path):
    """Alex's case: queue_edit with drives: {smu.V: [0, 3]} was 'unknown keys drives', and the overnight card asked
    for all of -15 … 15 V. Its drives are checked as it is queued, said on the queue's card, asked for on its own card,
    and a value beyond them asks again as the script sets it."""
    write(folder, "open.py", OPEN)
    rt = script_runtime(lab, folder, tmp_path, timeout=30)
    assert rt.queue_add("script: open.py\ndrives: {smu.V: [0, 30]}").startswith(
        "not added: drives: smu.V 30 V is outside the limits [-10, 10]")
    assert rt.queue_add("script: open.py\ndrives: {nope.V: [0, 1]}").startswith("not added: drives:")
    assert rt.queue_add("script: open.py\ndrives: [0, 1]").startswith("not added: drives: a mapping")
    assert rt.queue_add("step: output on\nset: {smu.output: on}").startswith("added")
    assert rt.queue_add("script: open.py\nparams: {VMAX: 4}").startswith("added")
    said = rt.queue_edit(2, "script: open.py\nparams: {VMAX: 4}\ndrives: {smu.V: [0, 3]}")
    assert said.startswith("changed open.py"), said
    asked, done = cards(rt)
    try:
        assert rt.queue_start().startswith("queue started")
        wait_until(lambda: rt.queue.state != "running", 60)
    finally:
        done.set()
    # the queue's card approves the script for this queue run with the drives given (0.3.62: it no longer asks its
    # own card as it starts); a value beyond them asks again as the script sets it
    queue_card, again = asked[0], asked[1:]
    assert "#2 open.py: smu.V: now 0 V, the script uses 0 … 3 V, as asked (drives)" in queue_card, queue_card
    assert "anywhere within its limits" not in queue_card, queue_card
    assert again and "4 V" in again[0], asked                                 # beyond them: asked again, as it came
    assert [i.status for i in rt.queue.items] == ["done", "done"], [(i.name, i.message) for i in rt.queue.items]


def test_run_script_in_the_background_keeps_its_drives(lab, folder, tmp_path):
    write(folder, "open.py", OPEN)
    rt = script_runtime(lab, folder, tmp_path, timeout=30)
    asked, done = cards(rt)
    try:
        said = rt.run_script("open.py", drives={"smu.V": [0, 2]}, background=True)
        assert not said.startswith("script not run"), said
        wait_until(lambda: rt.queue.state != "running", 60)
    finally:
        done.set()
    assert load_script_item(rt.queue.items[-1].text).drives == {"smu.V": [0, 2]}
    assert "the script uses 0 … 2 V" in asked[0], asked


HIDDEN = """
from kelvin import lab, action

@action("scan", main=True)
def scan():
    for v in [0.0, 0.5, 1.0]:
        lab.set("smu.V", v)
    setter = getattr(lab, "".join(["s", "e", "t"]))   # a call Kelvin's read of the code can't follow
    setter("smu.V", float(str(int("0x8", 16))))
    lab.set("smu.V", 0)
"""


@pytest.mark.parametrize("given", ["[-10, 10]", "[0, 1]"])
def test_a_queued_approved_experiment_with_drives_runs_within_the_queue_cards_ranges(lab, folder, tmp_path, given):
    """The review's case: an approved experiment queued with drives {smu.V: [-10, 10]} got a queue card that said
    'plan uses 0 … 1 V' (the read of its code), then its run was granted -10 … 10 V 'with the queue', and its 8 V set
    ran with no card. The queue's card asks for the range its run is granted, and says the drives given; a value
    beyond them still asks a person as the script sets it."""
    from labharness import expstore
    from test_lab_experiments import keep_as
    rt = script_runtime(lab, folder, tmp_path, timeout=30)
    rt.experiments = expstore.Store(tmp_path / "experiments")
    keep_as(rt, HIDDEN, "hidden")
    assert rt.queue_add("script: hidden\ndrives: {smu.V: %s}" % given).startswith("added")
    asked, done = cards(rt)
    try:
        assert rt.queue_start().startswith("queue started")
        wait_until(lambda: rt.queue.state != "running", 60)
    finally:
        done.set()
    queue_card, later = asked[0], asked[1:]
    shown = "-10 … 10 V" if given == "[-10, 10]" else "0 … 1 V"
    assert "smu.V: now 0 V, plan uses %s" % shown in queue_card, queue_card
    assert "#1 hidden: the lab's experiment hidden, version 1, approved: this approval covers it, as it covers a " \
           "scan; with the drives given, smu.V %s, which this card's ranges include; more asks again" % shown \
           in queue_card, queue_card
    if given == "[0, 1]":   # 8 V is beyond the range given and approved: asked as it is set
        assert later and "smu.V 1 V → 8 V" in later[0], asked
    else:                   # within what the person approved on the queue's card
        assert not later, asked
    assert [i.status for i in rt.queue.items] == ["done"], [(i.name, i.message) for i in rt.queue.items]


# ------------------------------------------------------------------ QS3: a script's recorded columns keep their units

IV = """
from kelvin import lab, record

def main():
    lab.set("smu.output", "on")
    for v in (0.0, 0.5, 1.0, 1.5):
        lab.set("smu.V", v)
        i_meas = lab.get("smu.I")
        record(V=v, I=i_meas, n=7.0)
    lab.set("smu.V", 0)

main()
"""


def test_a_recorded_column_takes_the_unit_of_the_reading_or_setting_it_records(lab, folder, tmp_path):
    """Alex's case: record(V=v, I=i_meas) with i_meas from lab.get('smu.I') gave 'slope (9.82 ± 0.67)e-13 1/1', plots
    without units and 'measured I [-]': the values came from smu.V and smu.I, whose units Kelvin knows."""
    from test_script_runs import run
    write(folder, "iv.py", IV)
    gate, request, report = run(lab, folder, tmp_path, "iv.py")
    assert report.status == "done", report.message
    units = {c["key"]: c["unit"] for c in report.columns["axes"] + report.columns["measures"]}
    assert units == {"V": "V", "I": "A", "n": ""}, report.columns          # n is nothing Kelvin read or set
    if importlib.util.find_spec("numpy"):   # the analysis is NumPy's: the core job has none, and the run isn't analysed
        assert "A at V = " in report.analysis["series"][0]["summary"], report.analysis   # its numbers in their units
    write(folder, "named.py", IV.replace("def main():", "def main():\n    columns(units={'I': 'nA'})").replace(
        "import lab, record", "import columns, lab, record"))
    gate, request, report = run(lab, folder, tmp_path, "named.py")
    assert {c["key"]: c["unit"] for c in report.columns["measures"]}["I"] == "nA"   # its own word stands


INDEXED = """
from kelvin import lab, record

def main():
    lab.set("smu.output", "on")
    for rep in range(2):
        for k, v in enumerate([0.0, 1.0, 2.0, 3.0]):
            lab.set("smu.V", v)
            i = lab.get("smu.I")
            record(n=k, step=float(k), V=v, I=i, I_nA=i * 1e9, rep=rep)
    lab.set("smu.V", 0)

main()
"""


def test_an_index_beside_a_sweep_from_0_is_never_given_the_drives_unit(lab, folder, tmp_path):
    """The review's case: record(n=k, V=v) with k from enumerate and a sweep from 0 V: n = 0 equalled smu.V = 0.0 in the
    first row, so n took 'V' for the whole run and, as the first column, became the axis, a point counter in volts. A
    column takes a unit only when it is the very number lab.get or lab.set gave, never one only equal to it."""
    from test_script_runs import run
    write(folder, "indexed.py", INDEXED)
    gate, request, report = run(lab, folder, tmp_path, "indexed.py")
    assert report.status == "done", report.message
    units = {c["key"]: c["unit"] for c in report.columns["axes"] + report.columns["measures"]}
    assert units == {"n": "", "step": "", "V": "V", "I": "A", "I_nA": "", "rep": ""}, report.columns


# ------------------------------------------------------------------ QS4: a run is credited to whoever started the queue

SWEEP = """plan: my_first_IV
setup: { smu.output: on }
sweep: { smu.V: {from: 0, to: 1, step: 0.5} }
measure: [smu.I]
after: { smu.V: 0 }"""


def test_a_run_a_person_started_from_the_portal_is_theirs_not_the_agents(tmp_path):
    """Jordan's case: Runs > New scan > Run; the report said 'started by agent', the approvals 'asked by queue
    (started by human (portal))', and run_start in the lab record was the agent's."""
    pytest.importorskip("mcp")
    from labharness import ScriptedApprover, rundata
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True]), tmp_path / "data", None)
    rt.auto_report = "off"
    rt.queue_run_now([SWEEP], by="human (portal)")
    wait_until(lambda: rt.queue.state != "running", 60)
    run_id = rt.queue.items[0].run_id
    assert run_id, [(i.name, i.status, i.message) for i in rt.queue.items]
    assert rundata.meta(rt._run_dir(run_id))["operator"] == "human (portal)"   # the report says "started by" it
    started = [e for e in rt.gate.log.events() if e.get("type") == "run_start" and e.get("run") == run_id]
    assert started and started[0]["by"] == "human (portal)", started
    ended = [e for e in rt.gate.log.events() if e.get("type") == "run_end" and e.get("run") == run_id]
    assert ended and ended[0]["by"] == "human (portal)", ended              # ended by whom it started by
    rt.queue_add(SWEEP)
    rt.gate.approver = ScriptedApprover([True])
    assert rt.queue_start().startswith("queue started")                      # the agent's start: the agent's run
    wait_until(lambda: rt.queue.state != "running", 60)
    assert rundata.meta(rt._run_dir(rt.queue.items[-1].run_id))["operator"] == "agent"
    last = rt.queue.items[-1].run_id
    ended = [e for e in rt.gate.log.events() if e.get("type") == "run_end" and e.get("run") == last]
    assert ended and ended[0]["by"] == "agent", ended


def test_a_script_a_person_ran_from_the_portal_starts_and_ends_as_theirs(lab, folder, tmp_path):
    """The review's case: run_start was the person's, run_end still the agent's, so the lab record by actor showed a
    run that started and never ended, and one that ended with no start."""
    write(folder, "iv.py", IV)
    rt = script_runtime(lab, folder, tmp_path, timeout=30)
    asked, done = cards(rt)
    try:
        rt.queue_run_now(["script: iv.py"], by="human (portal)")
        wait_until(lambda: rt.queue.state != "running", 60)
    finally:
        done.set()
    run_id = rt.queue.items[0].run_id
    assert run_id, [(i.name, i.status, i.message) for i in rt.queue.items]
    by = {e["type"]: e.get("by") for e in rt.gate.log.events()
          if e.get("type") in ("run_start", "run_end") and e.get("run") == run_id}
    assert by == {"run_start": "human (portal)", "run_end": "human (portal)"}, by


# ------------------------------------------------------------------ QS7: the card says what Kelvin's read found

LEAK = """
from kelvin import lab
VSAFE = 0.5   # V

def main():
    lab.set("smu.V", VSAFE)
    lab.set("smu.V", 9)
    lab.set("smu.V", 0)

main()
"""

TOP = """
from kelvin import lab
VMAX = 2.0   # V: the top of the sweep

def main():
    for v in [0, VMAX / 2, VMAX]:
        lab.set("smu.V", v)
    lab.set("smu.V", 0)

main()
"""


def card(lab, folder, name, **kw):
    from labharness import scriptrun
    from labharness.eventlog import EventLog
    from labharness.gate import SafetyGate, ScriptedApprover
    gate = SafetyGate(lab, ScriptedApprover([]), EventLog(None, lab.clock))
    prep = scriptrun.prepare(lab, name, [folder], choose_python=_python, **kw)
    request, grants, problems = scriptrun.approval(gate, prep)
    return "\n".join(request.items), grants


def test_a_range_the_agent_gave_is_shown_beside_what_kelvins_read_found(lab, folder):
    """Alex's case: check_script found 0 … 9 V in leak_check.py; with drives {smu.V: [0, 0.5]} its card said only
    '0 … 500 mV'. Both are said, and that more asks again; the grant is still the range given."""
    write(folder, "leak.py", LEAK)
    text, grants = card(lab, folder, "leak.py", drives={"smu.V": [0, 0.5]})
    # (0.3.64: the literal outside the range named, W062)
    assert "smu.V: now 0 V, the script uses 0 … 500 mV, as asked (drives); its code also sets 9 V, outside it: " \
           "each asks again as it is sent" in text, text
    assert grants["smu.V"].hi == 0.5
    write(folder, "open.py", OPEN)   # its comprehension is read now (0.3.64, W059): within the range asked
    text, _ = card(lab, folder, "open.py", drives={"smu.V": [0, 3]})
    assert "the script uses 0 … 3 V, as asked (drives); ramp" in text, text
    write(folder, "open.py", OPEN.replace("VMAX * i / 4", "VMAX * i / 4 + lab.get('smu.I')"))   # worked out as it runs
    text, _ = card(lab, folder, "open.py", drives={"smu.V": [0, 3]})
    assert "the script uses 0 … 3 V, as asked (drives); what its code works out as it runs asks again beyond it" \
        in text, text
    text, _ = card(lab, folder, "leak.py", drives={"smu.V": [0, 10]})   # what the read found is within it: no more
    assert "the script uses 0 … 10 V, as asked (drives); ramp" in text, text   # (whose range it is: 0.3.64)


def test_a_value_beyond_a_drives_limits_is_flagged_on_the_card(lab, folder):
    """Alex's case: params VMAX=20 showed 'with VMAX = 20.0 (the script has 2.0)' and no word that 20 V is past the
    drive's limit; the gate refuses it only as the script sets it, mid-run."""
    write(folder, "top.py", TOP)
    text, _ = card(lab, folder, "top.py", params={"VMAX": 20})
    assert "with VMAX = 20.0 (the script has 2.0)" in text
    assert "the script uses 0 … 20 V; 20 V is beyond its limits (-10 … 10 V): the gate refuses it as the script " \
           "sets it, and the script stops there" in text, text
    text, _ = card(lab, folder, "top.py", params={"VMAX": 5})
    assert "beyond its limits" not in text, text


SWEEP_UP = """
import time
from kelvin import lab, record

VMAX = 2.0          # top of the sweep, V
VMIN_MV = -500      # bottom of the sweep, mV
NPTS = 11           # points per leg
RATE = 1.0          # V/s, how fast it moves
DWELL = 0.05        # s to wait at each point


def main():
    lab.set("smu.output", "on")
    try:
        up = [VMAX * i / (NPTS - 1) for i in range(NPTS)]
        for v in up + up[::-1][1:]:
            lab.set("smu.V", v)
            time.sleep(DWELL)
            record(V=v, I=lab.get("smu.I"))
    finally:
        lab.set("smu.V", 0)
        lab.set("smu.output", "off")


if __name__ == "__main__":
    main()
"""


def test_a_setting_in_a_drives_unit_beyond_its_limits_is_flagged_when_the_read_cant_tell_its_values(lab, folder):
    """The review's case: Alex's own iv_sweep.py builds its sweep in a comprehension, which Kelvin's read can't follow,
    so with VMAX = 20 its card said only 'anywhere within its limits', and the run failed at the gate halfway. A
    setting asked for this run whose comment says it is in the drive's unit, beyond the drive's limits, is said."""
    write(folder, "iv_sweep.py", SWEEP_UP)
    text, _ = card(lab, folder, "iv_sweep.py", params={"VMAX": 20})
    assert "with VMAX = 20.0 (the script has 2.0)" in text
    # the read still can't tell its values: its range is its own settings' (0.3.62, F026), which says the 20 V
    assert "as Kelvin's read of its code can't tell its values" in text, text
    assert "the script uses -0.5 … 20 V, by its settings VMAX = 20.0 (top of the sweep, V) and VMIN_MV = -500 " \
           "(bottom of the sweep, mV)" in text, text
    assert "20 V is beyond its limits (-10 … 10 V): the gate refuses it as the script sets it, and the script stops " \
           "there" in text, text
    text, _ = card(lab, folder, "iv_sweep.py", params={"VMIN_MV": -20000})   # in mV: -20 V
    assert "-20 V is beyond its limits (-10 … 10 V)" in text, text
    for quiet in ({"VMAX": 5}, {"VMIN_MV": -5000}, {"NPTS": 51}, {"RATE": 50.0}, {"DWELL": 30.0}):
        text, _ = card(lab, folder, "iv_sweep.py", params=quiet)          # within its limits, or not in volts
        assert "beyond its limits" not in text, (quiet, text)


# ------------------------------------------------------------------ QS6: a declined drive's record and the run's end

DECLINED = """
from kelvin import lab

def main():
    lab.set("smu.output", "on")
    lab.set("smu.V", 0.5)
    try:
        lab.set("smu.V", 8.0)        # beyond what was approved: asked, and declined
    finally:
        lab.set("smu.V", 0)
        lab.set("smu.output", "off")

main()
"""


def test_a_declined_drive_records_what_was_asked_and_the_end_says_where_the_drives_are(lab, folder, tmp_path):
    """Alex's case: commands.jsonl kept only 'value': 0.5 for the declined 8 V, and the summary 'stopped after 1 s:
    declined: smu.V stays 500 mV' read as if smu.V were still there, though the script's finally set it to 0 V."""
    import json
    from pathlib import Path
    from test_script_runs import run
    write(folder, "declined.py", DECLINED)
    gate, request, report = run(lab, folder, tmp_path, "declined.py", answers=(True, False),
                                drives={"smu.V": [0, 0.5]})
    assert report.status == "aborted", report.message
    log = [json.loads(x) for x in (Path(report.path) / "commands.jsonl").read_text(encoding="utf-8").splitlines()]
    declined = [e for e in log if e.get("action") == "declined"]
    assert declined and declined[0]["value"] == 0.5 and declined[0]["requested"] == 8.0, declined
    assert "declined: smu.V stays 500 mV" in report.message
    assert report.message.endswith("its drives ended at safe: smu.output off, smu.V 0 V"), report.message


HELD = """
import time
from kelvin import lab

def main():
    lab.set("smu.V", 1.0)
    time.sleep(WAIT)
    raise RuntimeError("the script failed")

main()
"""


def test_a_stopped_run_calls_its_drives_safe_only_when_each_was_read_at_safe(lab, folder, tmp_path):
    """The review's case: smu.V held by the lab's safe_actions, set to 1 V by a script that then failed, its source no
    longer answering: the summary said 'its drives ended at safe: ' with nothing after it, safety claimed of a drive
    held at 1 V whose state Kelvin couldn't read. A held drive is named where it holds, one that couldn't be read is
    named so, and 'at safe' is said only of drives read at safe."""
    from test_script_runs import run
    lab.config.safe_actions["smu.V"] = "hold"
    write(folder, "held.py", "WAIT = 0.0\n" + HELD)
    gate, request, report = run(lab, folder, tmp_path, "held.py")
    assert report.status != "done", report.message
    assert report.message.endswith("RuntimeError: the script failed; smu.V held at 1 V, as the lab says "
                                   "(safe_actions: hold)"), report.message
    inst = lab.instruments["smu"]
    real, gone = inst.read, {"on": False}

    def read(param, *a, **k):
        if gone["on"] and param == "V":
            raise TimeoutError("smu stopped answering")
        return real(param, *a, **k)

    def unplug(job):
        gone["on"] = True
    inst.read = read
    write(folder, "unplugged.py", "WAIT = 1.0\n" + HELD)
    gate, request, report = run(lab, folder, tmp_path, "unplugged.py", during=(0.4, unplug))
    assert report.status != "done", report.message
    assert "at safe" not in report.message, report.message
    assert report.message.endswith("RuntimeError: the script failed; smu.V (held, as the lab says) couldn't be read, "
                                   "so Kelvin can't say where it ended"), report.message


# ------------------------------------------------------------------ QS8: queue_add's reply, queue_edit's note

def queue_runtime(tmp_path, answers=()):
    pytest.importorskip("mcp")
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover(list(answers)), tmp_path / "data", None)


def step(field):
    return "step: B = %s T\nset: { magnet.B: %s }" % (field, field)


def test_queue_add_says_where_the_item_went_not_the_whole_queue(tmp_path):
    """Tomás's case: every queue_add answered with the whole queue, twelve items of it by the end."""
    rt = queue_runtime(tmp_path)
    assert rt.queue_add(step(0.5)) == "added step B = 0.5 T as #1 of 1"
    assert rt.queue_add(step(1)) == "added step B = 1 T as #2 of 2"
    assert rt.queue_add(step(0.2), position=1) == "added step B = 0.2 T as #1 of 3"
    assert "2. [waiting] step B = 0.5 T" in rt.queue_show()                 # the whole queue: queue_show


def test_queue_edit_takes_a_note_and_says_when_the_item_kept_its_own(tmp_path):
    """Tomás's case: queue_edit of items 9 and 10 to 9.5 K left '9. [waiting] step T = 9.5 K (go to 12 K)'."""
    rt = queue_runtime(tmp_path)
    rt.queue_add(step(1), note="go to 1 T")
    said = rt.queue_edit(1, step(0.5))
    assert said.startswith("changed B = 0.5 T; its note stays 'go to 1 T' (note= changes it)"), said
    said = rt.queue_edit(1, step(0.5), note="go to 0.5 T")
    assert said.startswith("changed B = 0.5 T\n") and "1. [waiting] step B = 0.5 T (go to 0.5 T)" in said, said
    assert rt.queue_edit(1, step(0.5), note="").startswith("changed B = 0.5 T\n") and rt.queue.items[0].note == ""


# ------------------------------------------------------------------ QS9: the queue's name, in its report and after clear

def test_the_queue_report_is_named_for_the_queue_and_clear_keeps_a_persons_name(tmp_path):
    """Tomás's case: a queue renamed 'overnight MR vs T' was reported as …-Queue_of_22_Dec_2026.pdf, and after
    queue_change clear the next items were '2026-12-22 09:09'."""
    rt = queue_runtime(tmp_path, [True])
    titles = []
    rt.report = lambda runs, title="", **kw: titles.append(title) or "report"
    rt.queue_add(SWEEP)
    assert rt.queue_change("rename", name="overnight MR vs T") == "renamed overnight MR vs T"
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(60)                                               # its report comes as it ends
    assert titles == ["overnight MR vs T"], titles
    rt.queue_change("clear")
    rt.queue_add(step(0.5))
    assert rt.queue.name == "overnight MR vs T" and "name: overnight MR vs T" in rt.queue_show()
    rt.queue_change("rename", name="")                                       # the minute's name: a new sequence's
    rt.queue_change("remove", 1)
    rt.queue_add(SWEEP)
    rt.gate.approver = type(rt.gate.approver)([True])
    titles.clear()
    assert rt.queue_start().startswith("queue started")
    rt._queue_thread.join(60)                                               # its report comes as it ends
    assert titles and titles[0].startswith("Queue of "), titles


def test_a_name_kept_over_a_clear_is_kept_once_and_never_for_a_run_pressed_later(tmp_path):
    """The review's case: after Clear finished kept 'overnight MR vs T', a Run pressed days later on an unrelated scan
    went into the emptied queue under that name, and its report was titled so; every later clear kept it again, so
    every later report and quick run was filed under it. The name is kept over one clear, for the items added next;
    a Run into the emptied queue is a sequence of its own (and gives the name back when it doesn't start)."""
    rt = queue_runtime(tmp_path, [True])
    titles = []
    rt.report = lambda runs, title="", **kw: titles.append(title) or "report"

    def ran(start):
        rt.gate.approver = type(rt.gate.approver)([True])
        said = start()
        rt._queue_thread.join(60)                                           # its report comes as it ends
        return said

    rt.queue_add(SWEEP)
    rt.queue_change("rename", name="overnight MR vs T")
    ran(rt.queue_start)
    rt.queue_change("clear")
    rt.gate.approver = type(rt.gate.approver)([False])                      # a Run declined: nothing went in
    with pytest.raises(ValueError):
        rt.queue_run_now([SWEEP], by="human (portal)")
    assert rt.queue.items == [] and rt.queue.kept_over_clear() and rt.queue.name == "overnight MR vs T"
    ran(lambda: rt.queue_run_now([SWEEP], by="human (portal)"))              # days later: Run on a scan
    assert rt.queue.name != "overnight MR vs T" and titles[-1].startswith("Queue of "), (rt.queue.name, titles)
    rt.queue_change("clear")                                                 # the minute's name: never kept
    rt.queue_add(SWEEP)
    assert rt.queue.name != "overnight MR vs T"
    rt.queue_change("rename", name="overnight MR vs T")                       # a person names it again
    ran(rt.queue_start)
    rt.queue_change("clear")
    rt.queue_add(SWEEP)                                                      # kept over this clear, for these items
    assert rt.queue.name == "overnight MR vs T"
    ran(rt.queue_start)
    assert titles[-1] == "overnight MR vs T", titles
    rt.queue_change("clear")                                                 # and given up at the next
    rt.queue_add(SWEEP)
    assert rt.queue.name != "overnight MR vs T" and not rt.queue.name_kept, rt.queue.name
