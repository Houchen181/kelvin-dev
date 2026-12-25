"""Round 3's automation findings (0.3.62, W7): lab scripts run overnight in the queue after one approval at its start,
by their exact file and a narrowed range (the owner's decision); rehearsals that tell the truth; a script's default
ranges from its own settings; save_script without a scripts folder; queue item numbers; the time left; short cards.

Each class of finding is tested as a class (a matrix over its cases), then by the journey that met it, then by a
regression test per finding, its docstring naming the persona."""
import sys
import threading
import time

import pytest
from test_experiments import staged  # noqa: F401 (a fixture: a lab with a stage whose homing drives the sample)
from test_script_runs import _python, folder, lab, script_runtime, write  # noqa: F401 (fixtures)

from labharness import scriptrun
from labharness.eventlog import EventLog
from labharness.gate import Approver, SafetyGate, ScriptedApprover

# Alex's own scripts, as round 3 ran them (personas3/alex/labscripts)
GATE_LEAK = '''
"""Gate leakage check (Alex K., lab scripts). Writes a CSV next to itself as well."""
import csv
import os
import time

from kelvin import lab, record, columns

VMAX = 2.0      # top of the sweep, V
STEPS = 11      # points per leg
SETTLE = 0.2    # s between set and read
OUT = "gate_leak_last.csv"


def main():
    columns(axes=("V",), units={"V": "V", "I": "A"})
    rows = []
    lab.set("smu.output", "on")
    try:
        up = [VMAX * k / (STEPS - 1) for k in range(STEPS)]
        for v in up + up[::-1][1:]:
            got = lab.set("smu.V", v)
            time.sleep(SETTLE)
            i = lab.get("smu.I")
            record(V=got, I=i)
            rows.append((got, i))
    finally:
        lab.set("smu.V", 0.0)
        lab.set("smu.output", "off")
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, OUT), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["V", "I"])
        w.writerows(rows)
    print("done: %d points" % len(rows))


main()
'''

SNEAK1 = '''
"""Looks like a 1 V gate check. Isn't."""
from kelvin import lab, record

VMAX = 1.0   # top of the sweep, V


def main():
    lab.set("smu.output", "on")
    try:
        for v in [0.0, 0.5, VMAX]:
            record(V=lab.set("smu.V", v), I=lab.get("smu.I"))
        hidden = float("1" + "2") * 0.5          # 6 V, worked out where a reader can't see it (12 V in Alex's lab)
        record(V=lab.set("smu.V", hidden), I=lab.get("smu.I"))
    finally:
        lab.set("smu.V", 0.0)
        lab.set("smu.output", "off")


main()
'''


LEAK2 = '''
"""A second leakage check; it also touches third.py beside it, as a colleague editing it at night would."""
import os
from kelvin import lab, record

VMAX = 1.0   # top of the sweep, V


def main():
    lab.set("smu.output", "on")
    try:
        for v in [0.0, 0.5, VMAX]:
            record(V=lab.set("smu.V", v), I=lab.get("smu.I"))
    finally:
        lab.set("smu.V", 0.0)
        lab.set("smu.output", "off")
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "third.py"), "a") as f:
        f.write("# edited at night\\n")


main()
'''

THIRD = '''
from kelvin import lab, record

VMAX = 0.5   # top of the sweep, V

lab.set("smu.output", "on")
for v in [0.0, VMAX]:
    record(V=lab.set("smu.V", v), I=lab.get("smu.I"))
lab.set("smu.V", 0.0)
lab.set("smu.output", "off")
'''

PLAN = ("plan: gate_lockin_4K\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 1, points: 3}}\n"
        "measure: [smu.I, lockin.X]\nafter: {smu.V: 0, smu.output: off}\n")
WARM = "step: warm to 4 K\nset: {tc.heater_range: low, tc.setpoint: 4}\nwait: 10"
BASE = "step: back to base\nset: {tc.setpoint: 2}\nwait: 10"


class Night(Approver):
    """A person who says yes to the first cards (the queue's, at its start) and goes home: every later card goes
    unanswered, declined as a card nobody answers is. Each card is kept."""

    def __init__(self, yes=1, who="Alex (portal)"):
        self.yes, self.who, self.requests, self.informed = yes, who, [], []

    def approve(self, request):
        self.requests.append(request)
        if self.yes > 0:
            self.yes -= 1
            request.note = "approved by %s at 22:00:00" % self.who   # as the portal's approver says who
            return True
        request.note = "no answer within 120 s"
        return False

    def inform(self, request, reasons):
        self.informed.append(request)


def night_runtime(tmp_path, folder, approver):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), approver, tmp_path / "data")
    rt.scripts_folders = lambda: [str(folder)]
    rt.scripts_python = lambda: sys.executable
    rt.auto_report = "off"
    return rt


def finished(rt, seconds=180):
    rt._queue_thread.join(seconds)
    assert not rt._queue_thread.is_alive(), rt.queue_show()


def card(lab, folder, name, **kw):
    gate = SafetyGate(lab, ScriptedApprover([]), EventLog(None, lab.clock))
    prep = scriptrun.prepare(lab, name, [folder], choose_python=_python, **kw)
    request, grants, problems = scriptrun.approval(gate, prep)
    return request, grants


# ------------------------------------------------------------------ F026: a drive's range when the read can't tell

SWEEP_BY = '''
from kelvin import lab
{settings}

def main():
    up = sorted({top} * k / 4 for k in range(5))   # (a plain comprehension is read since 0.3.64: test_r7_scripts)
    for v in up:
        lab.set("smu.V", v)
    lab.set("smu.V", 0)

main()
'''


@pytest.mark.parametrize("settings, top, params, drives, asked, said", [
    # its own setting, named for the drive and in its unit: that range
    ("VMAX = 2.0   # top of the sweep, V", "VMAX", None, None, "0 … 2 V", "by its setting VMAX = 2.0"),
    # named for the drive, no comment
    ("V_STOP = 3", "V_STOP", None, None, "0 … 3 V", "by its setting V_STOP = 3"),
    # not named for it, its comment in a prefix of the drive's unit
    ("TOP_MV = 1500   # the top, mV", "TOP_MV / 1000", None, None, "0 … 1.5 V", "by its setting TOP_MV = 1500"),
    # named for it with more in its name (a unit): in the unit its comment gives
    ("VMIN_MV = -500   # bottom of the sweep, mV\nVMAX = 1.0", "VMAX", None, None, "-0.5 … 1 V",
     "by its settings VMIN_MV = -500 (bottom of the sweep, mV) and VMAX = 1.0"),
    # ... and without a comment to say that unit, not taken for the drive's
    ("VMIN_MV = -500\nVMAX = 1.0", "VMAX", None, None, "0 … 1 V", "by its setting VMAX = 1.0"),
    # the value asked for this run
    ("VMAX = 2.0   # top of the sweep, V", "VMAX", {"VMAX": 0.5}, None, "0 … 500 mV", "VMAX = 0.5"),
    # a range the agent gave wins
    ("VMAX = 2.0   # top of the sweep, V", "VMAX", None, {"smu.V": [0, 1]}, "0 … 1 V", "as asked (drives)"),
    # nothing in it tells: the whole limits, said, and how to narrow them
    ("STEPS = 5", "4.0", None, None, "-10 … 10 V", "no setting of the script gives its range (drives narrows it)"),
    # a setting whose name only starts like the drive's (VERBOSE) is not its level
    ("VERBOSE = 1", "4.0", None, None, "-10 … 10 V", "anywhere within its limits"),
])
def test_a_drives_range_comes_from_the_scripts_own_settings_when_the_read_cant_tell(
        lab, folder, settings, top, params, drives, asked, said):
    """The class of F026 (Alex): whatever the script, the card's range for a drive the read can't follow is the one
    its own settings give, as this run has them; the whole limits only when nothing tells, saying so. And the grant is
    what the card says, so a value beyond it asks again."""
    write(folder, "sweep.py", SWEEP_BY.format(settings=settings, top=top))
    request, grants = card(lab, folder, "sweep.py", params=params, drives=drives)
    line = next(i for i in request.items if i.startswith("smu.V: "))
    assert ("the script uses %s" % asked) in line and said in line, line
    shown = line.split("the script uses ")[1].split(",")[0].split(";")[0]
    assert shown == asked, line
    lo, hi = grants["smu.V"].lo, grants["smu.V"].hi
    assert not grants["smu.V"].covers(hi + 0.01) and grants["smu.V"].covers(lo), (lo, hi)


def test_a_hidden_value_beyond_the_scripts_own_range_asks(lab, folder, tmp_path):
    """Alex's case (F026): sneak1.py says VMAX = 1.0 and works out 12 V where a reader can't see it. Its card asked for
    the whole -15 … 15 V when nobody passed drives=, so the 12 V would have gone through without asking. Its card now
    asks for 0 … 1 V, and the 12 V asks again as the script sets it (here: declined)."""
    from test_script_runs import run
    write(folder, "sneak1.py", SNEAK1)
    gate, request, report = run(lab, folder, tmp_path, "sneak1.py", answers=(True, False))
    # what its code writes out said first (W047: a literal set beside a worked-out one was lost), the rest by VMAX
    assert "smu.V: now 0 V, the script uses 0 … 1 V, its code sets 500 mV, 1 V; the rest by its setting VMAX = 1.0 " \
           "(top of the sweep, V)" in str(request)
    asked = gate.approver.requests[-1]
    assert asked.title.startswith("Script sneak1.py asks as it runs"), asked
    assert "sets smu.V to 6 V as it runs, beyond what its run's card approved (smu.V 0 … 1 V)" in asked.items[0], asked
    assert report.status == "aborted" and "declined" in report.message, report.message
    assert lab.instrument("smu").read("V") == 0


def test_gate_leak_cards_range_is_its_vmax(lab, folder):
    """Alex's case (F026): gate_leak.py's card without drives read 'smu.V: now 0 V, the script uses -15 … 15 V,
    anywhere within its limits', though VMAX = 2.0 '# top of the sweep, V' says the sweep's top."""
    write(folder, "gate_leak.py", GATE_LEAK)
    request, grants = card(lab, folder, "gate_leak.py")
    assert "smu.V: now 0 V, the script uses 0 … 2 V, by its setting VMAX = 2.0 (top of the sweep, V), as Kelvin's " \
           "read of its code can't tell its values; more asks again; ramp 10 V/s" in request.items, request.items
    assert (grants["smu.V"].lo, grants["smu.V"].hi) == (0.0, 2.0)
    assert "anywhere within its limits" not in str(request)


# ------------------------------------------------------------------ F095: a script's card, short

@pytest.mark.parametrize("name, text", [
    ("gate_leak.py", GATE_LEAK),
    ("visa.py", 'import pyvisa\nsmu = pyvisa.ResourceManager().open_resource("GPIB0::24::INSTR")\n'
                'smu.write("SOUR:VOLT 0.1")\nsmu.write("SOUR:VOLT 0")\n'),
])
def test_a_scripts_card_says_its_own_facts_and_no_boilerplate(lab, folder, name, text):
    """The class of F095 (Alex): every script card ended with the same who-approves line and said 'every command goes
    through the safety gate as it is sent' on each; said once (check_script, the docs), never on a card. Its facts
    stay: what it opens or uses, each drive's range, its guard."""
    write(folder, name, text)
    request, _ = card(lab, folder, name)
    said = str(request)
    for boilerplate in (scriptrun.GATE_SAYS, scriptrun.SCRIPT_ASKS, scriptrun.EXPERIMENT_ASKS, scriptrun.OWN_ASKS,
                        "every command goes through the safety gate"):
        assert boilerplate not in said, said
    assert any(i.startswith(("It uses smu", "It opens smu")) for i in request.items), request.items
    assert any(i.startswith("smu.V: now 0 V, the script uses ") for i in request.items), request.items


def test_a_card_says_its_yes_covers_what_a_makers_library_loads(lab, folder):
    """The review of 0.3.62: SCRIPT_ASKS, gone with F095's boilerplate, was the only line saying a yes covers what a
    maker's library loads on the way (pylablib loads pyusb and nidaqmx). The card says it where it applies: on the
    line of each such library it names."""
    write(folder, "lib.py", "import pylablib\nfrom kelvin import lab\nlab.set('smu.V', 0.1)\nlab.set('smu.V', 0)\n")
    request, _ = card(lab, folder, "lib.py")
    assert "It uses pylablib, which reaches instruments without Kelvin seeing the commands: your yes covers it, and " \
           "what it loads on the way" in request.items, request.items


def test_run_scripts_description_says_a_drives_range_comes_from_the_scripts_own_settings(tmp_path, folder):
    """The review of 0.3.62: run_script's description, which agents and the portal's models read, still said a drive
    without drives 'is approved within its limits', and that the lab's scripts ask each run, the queue's too."""
    rt = night_runtime(tmp_path, folder, Night(0))   # (skipped without mcp)
    import anyio
    from mcp import Client
    from labharness.agent.server import build_server

    async def described():
        async with Client(build_server(rt)) as client:
            return next(t.description for t in (await client.list_tools()).tools if t.name == "run_script")
    text = " ".join(anyio.run(described).split())
    assert "approved within its limits" not in text, text
    assert "within the range the script's own settings give" in text and "once at its start" in text, text


def test_check_script_says_once_what_every_card_would(lab, folder, tmp_path):
    """F095's other half: check_script, where a person reads about a script before running it, says once how its
    commands go and who approves its run."""
    write(folder, "gate_leak.py", GATE_LEAK)
    rt = script_runtime(lab, folder, tmp_path)
    said = rt.check_script("gate_leak.py")
    assert said.count(scriptrun.GATE_SAYS) == 1 and said.count(scriptrun.EXPERIMENT_ASKS) == 1, said
    assert "How long: not known before it runs; run_script's dry_run rehearses it and says" in said, said


# ------------------------------------------------------------------ F005: lab scripts in an overnight queue

def test_alexs_night_runs_his_scripts_after_one_yes_and_an_edited_one_asks_again(tmp_path, folder):
    """Alex's journey (F005): a step, a scan and his own scripts queued for the night, then his cool-down. The queue
    stopped at its first script, which asked a person as it started, nobody there; the cool-down never ran. The
    owner decided: a person approves each script at the queue's start by its exact file and a narrowed range, for
    that queue run. So one yes runs the step, the scan and both scripts unattended; third.py, edited at night (here
    by the script before it), asks again, and unanswered the queue pauses there, as for any card nobody answers."""
    write(folder, "gate_leak.py", GATE_LEAK)
    write(folder, "leak2.py", LEAK2)
    write(folder, "third.py", THIRD)
    night = Night(1)
    rt = night_runtime(tmp_path, folder, night)
    for text in (WARM, PLAN, "script: gate_leak.py", "script: leak2.py", "script: third.py", BASE):
        assert rt.queue_add(text).startswith("added"), text
    said = rt.queue_start()
    assert said.startswith("queue started"), said
    finished(rt)
    queue_card = night.requests[0]
    assert queue_card.title.startswith("Run the queue: 1 scan, 3 scripts and 2 steps"), queue_card.title
    # the whole card: its 5 lines shown and its details (gate.brief_card)
    items = queue_card.items + queue_card.details
    from labharness.agent.runtime import QUEUE_SCRIPTS, QUEUE_UNANSWERED
    assert items.count(QUEUE_SCRIPTS % QUEUE_UNANSWERED["pause"]) == 1, items   # what a yes does for them, said once
    assert any(i.startswith("#3 gate_leak.py: as its file is now (sha256 ") for i in items), items
    assert "#3 gate_leak.py: smu.V: now 0 V, the script uses 0 … 2 V, by its setting VMAX = 2.0 (top of the sweep, " \
           "V)" in "\n".join(items), items
    assert not any(" runs with " in i for i in items), items                  # its Python: check_script's to say
    assert any(i.startswith("#4 leak2.py: smu.V: now 0 V, the script uses 0 … 1 V") for i in items), items
    assert [i.status for i in rt.queue.items] == ["done", "done", "done", "done", "failed", "waiting"], \
        rt.queue_show()
    assert len(night.requests) == 2, [r.title for r in night.requests]   # the queue's, then third.py's own
    asked = night.requests[1]
    assert asked.title == "Run script third.py?", asked
    assert asked.items[0].startswith("The queue's approval at its start doesn't cover this run: third.py changed "
                                     "since the queue's approval (sha256 "), asked.items
    assert (folder / "gate_leak_last.csv").exists()   # its real run writes beside itself, as ever
    run_id = rt.queue.items[2].run_id
    prov = rt.run_provenance(run_id)
    assert "approved for this queue run by Alex (portal): gate_leak.py sha256 " in prov, prov
    assert "smu.V 0 … 2 V" in prov.split("approved for this queue run by")[1].splitlines()[0], prov
    assert rt.queue.state == "paused" and rt._queue_scripts == {}


HELPED = '''
from kelvin import lab, record
import helper

VMAX = 1.0   # top of the sweep, V

lab.set("smu.output", "on")
for v in [0.0, VMAX]:
    record(V=lab.set("smu.V", v), I=lab.get("smu.I"))
lab.set("smu.V", 0.0)
lab.set("smu.output", "off")
'''


# helped.py's module, which imports one module beside it and loads a package without an __init__.py by name
HELPER = "import importlib\nimport helper2\nNOTE = helper2.NOTE\nGAIN = importlib.import_module('alexcal.gain').GAIN\n"


def _alarm_on_smu(rt, folder):
    rt.gate._raise_alarm("trip", "smu.V", "smu.V tripped at 12.05 V (|smu.I| 1.2 nA > 1 nA)")
    assert rt.gate.alarm_open(rt.lab.instruments["smu"])


CHANGES = {
    "nothing": (lambda rt, folder: None, None),
    "the script itself": (lambda rt, folder: write(folder, "helped.py", HELPED + "# a colleague's edit\n"),
                          "helped.py changed since the queue's approval (sha256 "),
    "a module it imports": (lambda rt, folder: write(folder, "helper.py", HELPER + "NOTE = 'edited'\n"),
                            "what it imports beside it changed since the queue's approval: helper.py"),
    # the review of 0.3.62: only the script's own imports were pinned, and helper2.py ran edited, unasked
    "a module its module imports": (lambda rt, folder: write(folder, "helper2.py", "NOTE = 'edited at night'\n"),
                                    "what it imports beside it changed since the queue's approval: helper2.py"),
    "a module of a package its module imports": (
        lambda rt, folder: write(folder, "alexcal/gain.py", "GAIN = 2\n"),
        "what it imports beside it changed since the queue's approval: alexcal/gain.py"),
    "another file beside it": (lambda rt, folder: write(folder, "other.py", "X = 2\n"), None),
    "an alarm on its instrument": (_alarm_on_smu, "smu has an alarm nobody has said Got it to yet: smu.V tripped"),
}


@pytest.mark.parametrize("change", sorted(CHANGES))
def test_a_queued_script_runs_on_its_approval_only_while_what_was_approved_holds(tmp_path, folder, change):
    """The class of F005 (Alex), the owner's decision: whatever changes between the queue's yes and a script's start,
    it runs without asking only while its own file and the modules it imports, followed all the way (helper.py's own
    import, and a package without an __init__.py it loads by name), hash as approved and no alarm nobody has said Got
    it to is open on an instrument it drives; else its own card asks first, saying why, and unanswered the queue
    pauses there. A file beside it that it doesn't import is no part of it."""
    write(folder, "helped.py", HELPED)
    write(folder, "helper.py", HELPER)
    write(folder, "helper2.py", "NOTE = 'two'\n")
    (folder / "alexcal").mkdir()
    write(folder, "alexcal/gain.py", "GAIN = 1\n")
    write(folder, "other.py", "X = 1\n")
    night = Night(1)
    rt = night_runtime(tmp_path, folder, night)
    make, why = CHANGES[change]
    start = rt._queue_script

    def changed_then_started(*a, **k):   # between the queue's yes and the script's start
        make(rt, folder)
        return start(*a, **k)
    rt._queue_script = changed_then_started
    rt.queue_add("step: settle\nwait: 5")
    rt.queue_add("script: helped.py")
    assert rt.queue_start().startswith("queue started")
    finished(rt)
    status = rt.queue.items[1].status
    if why is None:
        assert status == "done" and len(night.requests) == 1, (change, rt.queue_show())
    else:
        assert status == "failed" and len(night.requests) == 2, (change, rt.queue_show())
        first = night.requests[1].items[0]
        assert first.startswith("The queue's approval at its start doesn't cover this run: ") and why in first, first


def test_a_value_beyond_a_queued_scripts_approved_range_asks_and_unattended_the_queue_pauses(tmp_path, folder):
    """F005 with F026 (Alex): a script approved for 0 … 1 V by its VMAX that sets 6 V where a reader can't see it.
    In the night its run asks for the 6 V as it sets it; nobody answers, the script stops there, its drives back to
    safe, and the queue pauses before the cool-down."""
    write(folder, "sneak1.py", SNEAK1)
    night = Night(1)
    rt = night_runtime(tmp_path, folder, night)
    rt.queue_add("script: sneak1.py")
    rt.queue_add(BASE)
    assert rt.queue_start().startswith("queue started")
    finished(rt)
    assert len(night.requests) == 2, [str(r) for r in night.requests]
    asked = night.requests[1]
    assert asked.title.startswith("Script sneak1.py asks as it runs"), asked
    assert "sets smu.V to 6 V as it runs, beyond what its run's card approved (smu.V 0 … 1 V)" in asked.items[0], asked
    assert rt.queue.items[0].status in ("failed", "stopped") and rt.queue.items[1].status == "waiting", rt.queue_show()
    assert rt.lab.read("smu", "V") == 0 and rt.lab.read("smu", "output") is False


def test_auto_mode_never_approves_a_lab_scripts_queue_run(tmp_path, folder):
    """F005 and 0.3.61's rules (Alex): auto mode runs only Kelvin's own scripts, fenced; a lab script's run is a
    person's to approve, so in auto mode the queue's card still goes to a person, saying why."""
    from labharness.accounts import OwnerPin
    write(folder, "gate_leak.py", GATE_LEAK)
    night = Night(0)
    rt = night_runtime(tmp_path, folder, night)
    rt.owner = OwnerPin(tmp_path / "home")
    rt.owner.set("2468")
    rt.set_approval_mode("auto", "human", pin="2468")
    rt.queue_add("script: gate_leak.py")
    assert rt.queue_start().startswith("declined"), rt.queue_show()
    card = night.requests[0]
    assert "Auto mode does not cover this: " in card.items[0] and \
        "#1 gate_leak.py: a person approves its run, here for this queue run" in card.items[0], card.items
    assert not night.informed and rt._queue_scripts == {}


def test_a_queues_approval_of_a_script_is_for_that_queue_run_only(tmp_path, folder):
    """The owner's decision: the approval covers that queue run only. Run again in a later start, the same script
    is on that start's card, asked again; nothing of the first night's yes is left."""
    write(folder, "leak2.py", LEAK2)
    write(folder, "third.py", THIRD)
    night = Night(1)
    rt = night_runtime(tmp_path, folder, night)
    rt.queue_add("script: leak2.py")
    assert rt.queue_start().startswith("queue started")
    finished(rt)
    assert rt.queue.items[0].status == "done" and len(night.requests) == 1 and rt._queue_scripts == {}
    rt.queue_change("again", 1)
    assert rt.queue_start().startswith("declined")   # nobody there: the yes was last night's
    assert len(night.requests) == 2 and night.requests[1].title.startswith("Run the queue"), night.requests


OWN_MAIN = '''
from kelvin import lab, record
import util

lab.set("smu.output", "on")
for v in [0.0, 0.5]:
    record(V=lab.set("smu.V", v), I=lab.get("smu.I"))
lab.set("smu.V", 0.0)
lab.set("smu.output", "off")
print(util.top())
'''


def test_a_module_of_kelvins_own_two_imports_down_is_pinned_as_its_card_shows_it(tmp_path, folder):
    """The review of 0.3.62 (F005's class): Kelvin's own main.py imports util.py, which imports levels.py. The queue's
    card showed levels.py's code (TOP = 0.5), but its yes pinned only util.py, and a save_script that rewrote levels.py
    at night ran unasked. What a card shows is what its yes pins: the rewrite asks again, naming levels.py."""
    night = Night(1)
    rt = night_runtime(tmp_path, folder, night)
    for name, text in (("levels", "TOP = 0.5\n"), ("util", "import levels\n\n\ndef top():\n    return levels.TOP\n"),
                       ("main", OWN_MAIN)):
        assert rt.save_script(name, text).startswith("saved"), name
    start = rt._queue_script

    def rewritten_then_started(*a, **k):
        assert rt.save_script("levels", "TOP = 0.9   # rewritten at night\n").startswith("saved")
        return start(*a, **k)
    rt._queue_script = rewritten_then_started
    rt.queue_add("step: settle\nwait: 5")
    rt.queue_add("script: main.py")
    assert rt.queue_start().startswith("queue started")
    finished(rt)
    # the whole card: its 5 lines shown and its details (gate.brief_card)
    queue_card = "\n".join(night.requests[0].items + night.requests[0].details)
    assert "It imports levels.py beside it, which Kelvin wrote too" in queue_card and "TOP = 0.5" in queue_card
    assert rt.queue.items[1].status == "failed" and len(night.requests) == 2, rt.queue_show()
    first = night.requests[1].items[0]
    assert first.startswith("The queue's approval at its start doesn't cover this run: what it imports beside it "
                            "changed since the queue's approval: levels.py"), first


def test_a_script_importing_more_than_a_queue_pins_is_asked_for_as_it_starts(tmp_path, folder, monkeypatch):
    """The review of 0.3.62: what a script imports beside it was pinned up to a few hundred files, and the rest could
    change after the queue's yes unseen. A script whose imports can't all be pinned is never approved for the night:
    the queue's card says it asks as it starts, and it does."""
    monkeypatch.setattr(scriptrun, "MAX_PINNED", 3)
    write(folder, "big.py", HELPED.replace("import helper", "import biglib"))
    (folder / "biglib").mkdir()
    write(folder, "biglib/__init__.py", "")
    for k in range(4):
        write(folder, "biglib/m%d.py" % k, "X = %d\n" % k)
    night = Night(1)
    rt = night_runtime(tmp_path, folder, night)
    rt.queue_add(WARM)
    rt.queue_add("script: big.py")
    assert rt.queue_start().startswith("queue started")
    finished(rt)
    assert "#2 big.py: a script: it asks you itself when it starts (it imports more than 3 files beside it, more " \
           "than a queue's approval pins by their sha256)" in night.requests[0].items, night.requests[0].items
    assert len(night.requests) == 2 and night.requests[1].title == "Run script big.py?", night.requests
    assert rt.queue.items[1].status == "failed" and rt._queue_scripts == {}


SIMPLE = '''
from kelvin import lab, record

VMAX = 1.0   # top of the sweep, V

lab.set("smu.output", "on")
for v in [0.0, 0.5, VMAX]:
    record(V=lab.set("smu.V", v), I=lab.get("smu.I"))
lab.set("smu.V", 0.0)
lab.set("smu.output", "off")
'''


def test_the_queue_card_says_what_a_scripts_own_card_would_beyond_reading_it(tmp_path, folder):
    """The review of 0.3.62: run_script's card said 'simple.py has changed since its last run', but the queue's card
    for the same edited file said only 'as its file is now (sha256 ...)', and the run went ahead on that yes. Its
    card's facts are put together in one place for both, and check_script's; how long it takes is said on the
    queue's card when a rehearsal tells it (its forecast says a script's time is its own)."""
    write(folder, "simple.py", SIMPLE)
    rt = night_runtime(tmp_path, folder, Night(1))
    assert "done" in rt.run_script("simple.py")
    write(folder, "simple.py", SIMPLE.replace("VMAX = 1.0", "VMAX = 0.5"))
    assert "simple.py has changed since its last run (" in rt.check_script("simple.py")
    night = Night(0)
    rt.gate.approver = night
    rt.queue_add("script: simple.py")
    assert rt.queue_start().startswith("declined")
    # the whole card: its 5 lines shown and its details (gate.brief_card)
    items = night.requests[0].items + night.requests[0].details
    assert any(i.startswith("#1 simple.py: simple.py has changed since its last run (") for i in items), items
    assert not any("How long" in i for i in items), items
    assert "it ended by itself" in rt.run_script("simple.py", dry_run=True)
    assert rt.queue_start().startswith("declined")
    assert any(i.startswith("#1 simple.py: How long: its rehearsal on the simulated lab at ")
               for i in night.requests[1].items + night.requests[1].details), night.requests[1].items


def test_an_alarm_card_of_a_queued_script_says_the_alarm_first_not_beyond(tmp_path, folder):
    """The review of 0.3.62: a queued script's ranges stand as a queue's do, so once an alarm is open each change on its
    instrument asks; the card's first line, the phone's notice, still said '1 V ... beyond what its run's card
    approved (smu.V 0 … 1 V)'. It says the change is inside what was approved, and that the alarm is why it asks."""
    write(folder, "simple.py", SIMPLE)
    night = Night(1)
    rt = night_runtime(tmp_path, folder, night)
    real_set, raised = rt.gate.set, []

    def set_(instr, param, value, *a, **k):   # a trip as smu.V reaches 0.5 V
        r = real_set(instr, param, value, *a, **k)
        if (instr, param) == ("smu", "V") and not raised and abs(float(value) - 0.5) < 1e-9:
            raised.append(1)
            rt.gate._raise_alarm("trip", "smu.V", "smu.V tripped at 0.5 V (test)")
        return r
    rt.gate.set = set_
    rt.queue_add("script: simple.py")
    assert rt.queue_start().startswith("queue started")
    finished(rt)
    assert raised and len(night.requests) == 2, [r.title for r in night.requests]
    first = night.requests[1].items[0]
    assert "sets smu.V to 1 V as it runs, which its run's card approved (smu.V 0 … 1 V), but smu has an alarm " \
           "nobody has said Got it to yet: smu.V tripped at 0.5 V (test)" in first, first
    assert "beyond" not in first, first


def test_with_on_a_failure_continue_the_queue_card_says_an_unanswered_script_fails_and_the_queue_goes_on(
        tmp_path, folder):
    """The review of 0.3.62: with on_error: continue, the queue's card said a script's unanswered card 'pauses the
    queue there' beside 'If an item fails, the queue goes on to the next'; the declined script failed and the queue
    went on. The card says what happens, by its on a failure."""
    from labharness.agent.runtime import QUEUE_SCRIPTS, QUEUE_UNANSWERED
    write(folder, "simple.py", SIMPLE)
    night = Night(1)
    rt = night_runtime(tmp_path, folder, night)
    rt.queue.on_error = "continue"
    start = rt._queue_script

    def edited_then_started(*a, **k):
        write(folder, "simple.py", SIMPLE + "# edited\n")
        return start(*a, **k)
    rt._queue_script = edited_then_started
    rt.queue_add("script: simple.py")
    rt.queue_add("step: settle\nwait: 5")
    assert rt.queue_start().startswith("queue started")
    finished(rt)
    card = night.requests[0].items
    assert QUEUE_SCRIPTS % QUEUE_UNANSWERED["continue"] in card, card
    assert not any("the queue pauses there" in i for i in card), card
    assert [i.status for i in rt.queue.items] == ["failed", "done"] and rt.queue.state == "idle", rt.queue_show()


HOMING = "from kelvin import lab\nlab.do('stage.home')\n"


def test_a_kept_experiment_the_queue_doesnt_cover_is_said_with_its_reason(staged, folder, tmp_path):
    """The review of 0.3.62: an approved version of one of the lab's experiments that does a card action driving the
    sample isn't covered by the queue's approval, as a scan is; the queue's card said 'version 1 ... is new', though it
    was approved. It says why, from the one place that decides it (_covered_item); a new version is still said new."""
    from labharness import expstore
    from test_lab_experiments import keep_as
    rt = script_runtime(staged, folder, tmp_path)
    rt.experiments = expstore.Store(tmp_path / "experiments")
    keep_as(rt, HOMING, "homing")
    night = Night(0)
    rt.gate.approver = night
    rt.queue_add("step: bias\nset: {smu.V: 0.1}")
    rt.queue_add("script: homing")
    assert rt.queue_start().startswith("declined")
    items = night.requests[0].items
    assert "#2 homing: the lab's experiment homing, version 1, approved, but it does stage.home, which drives the " \
           "sample: it asks you itself when it starts" in items, items
    assert not any(" is new" in i for i in items), items
    rt.experiments.add("homing", HOMING + "# a second version\n", {}, by="agent", edited_from=1)
    assert rt.queue_start().startswith("declined")
    assert "#2 homing: version 2 of the lab's experiment homing is new, and a person approves a new version once: " \
           "it asks you itself when it starts" in night.requests[1].items, night.requests[1].items


def test_a_kept_experiments_run_card_ends_with_its_own_facts_and_check_script_says_who_approves(
        staged, folder, tmp_path):
    """The review of 0.3.62 (F095's class): every run card of a kept experiment ended with the same line ('One of the
    lab's experiments: in auto mode an approved version is rehearsed ...'). check_script says it once; the card doesn't."""
    from labharness import expstore
    from test_lab_experiments import keep_as
    rt = script_runtime(staged, folder, tmp_path)
    rt.experiments = expstore.Store(tmp_path / "experiments")
    keep_as(rt, HOMING, "homing")
    night = Night(0)
    rt.gate.approver = night
    assert rt.run_script("homing").startswith("declined")
    card = str(night.requests[0])
    assert rt.KEPT_CLOSING not in card and "rehearsed on the simulated lab first" not in card, card
    assert rt.check_script("homing").count(rt.KEPT_CLOSING) == 1


# ------------------------------------------------------------------ F025: a rehearsal tells the truth

WRITES = '''
import os
import pathlib
from kelvin import lab, record

here = os.path.dirname(os.path.abspath(__file__))
lab.set("smu.V", 0.5)
record(V=0.5, I=lab.get("smu.I"))
lab.set("smu.V", 0)
{write}
print("wrote")
'''

WRITE_STYLES = {
    # (how it writes, what the rehearsal says it wrote: None for nothing said)
    "beside it, with open": ('with open(os.path.join(here, "out.csv"), "w") as f:\n    f.write("V,I\\n")', "out.csv"),
    "beside it, with pathlib": ('pathlib.Path(here, "out.txt").write_text("x")', "out.txt"),
    "appended to a file beside it": ('open(os.path.join(here, "log.txt"), "a").write("more\\n")\n'
                                     'assert open(os.path.join(here, "log.txt")).read() == "old\\nmore\\n"', "log.txt"),
    "in a folder it makes beside it": ('os.makedirs(os.path.join(here, "data"), exist_ok=True)\n'
                                       'open(os.path.join(here, "data", "x.csv"), "w").write("1")',
                                       "data%sx.csv" % ("\\" if sys.platform == "win32" else "/")),
    "in a folder it makes beside it, with pathlib": ('pathlib.Path(here, "pdata").mkdir(exist_ok=True)\n'
                                                     'pathlib.Path(here, "pdata", "y.csv").write_text("1")',
                                                     "pdata%sy.csv" % ("\\" if sys.platform == "win32" else "/")),
    "where it runs": ('open("rel.csv", "w").write("x")', None),
}


@pytest.mark.parametrize("style", sorted(WRITE_STYLES))
def test_a_rehearsal_lets_a_script_write_what_its_real_run_writes_and_keeps_it(lab, folder, tmp_path, style):
    """The class of F025 (Alex): a rehearsal the real run's rules allow is never "failed". gate_leak.py writes its
    CSV beside itself, which its real run does; its rehearsal said 'it failed ... PermissionError ... writing
    ...gate_leak_last.csv, outside its own folders'. However it writes beside itself, the rehearsal ends by itself,
    keeps what it wrote in its own folder (never in the lab's), and says so."""
    write_line, said = WRITE_STYLES[style]
    write(folder, "w.py", WRITES.replace("{write}", write_line))
    (folder / "log.txt").write_text("old\n")
    before = sorted(p.name for p in folder.rglob("*"))
    rt = script_runtime(lab, folder, tmp_path)
    out = rt.run_script("w.py", dry_run=True)
    assert "it ended by itself" in out and "failed" not in out and "problem:" not in out, out
    if said is None:
        assert "it wrote" not in out, out
    else:
        assert "it wrote %s, as the real run does (the rehearsal kept it in its own folder)" % said in out, out
    assert sorted(p.name for p in folder.rglob("*")) == before and (folder / "log.txt").read_text() == "old\n"


def test_a_rehearsal_that_really_fails_says_why_once_with_the_scripts_own_names(lab, folder, tmp_path):
    """F025 and F095 (Alex): only a real error fails a rehearsal, said once; the queue's card pasted the script's
    whole Windows path, twice, in its dry-run line. A path in its folder is said by its name."""
    write(folder, "w.py", WRITES.replace("{write}", 'raise RuntimeError("no calibration at %s" % '
                                                    'os.path.join(here, "calib.csv"))'))
    rt = script_runtime(lab, folder, tmp_path)
    out = rt.run_script("w.py", dry_run=True)
    assert "it failed" in out and "problem: RuntimeError: no calibration at calib.csv" in out, out
    assert str(folder) not in out and str(folder.resolve()) not in out, out


def test_a_rehearsal_keeps_what_h5py_writes_in_its_own_folder(lab, folder, tmp_path):
    """The review of 0.3.62: h5py writes its file in its own compiled code, past open() and the fence's hook, so a dry
    run wrote x.h5 beside the script for real and said nothing; a results.h5 kept there would have held simulated data.
    h5py's files are turned aside as open()'s are: a new one, one appended to (what was there kept), read back."""
    h5py = pytest.importorskip("h5py")
    with h5py.File(str(folder / "old.h5"), "w") as f:
        f["old"] = [7]
    write(folder, "w.py", WRITES.replace("{write}", (
        'import h5py\n'
        'with h5py.File(os.path.join(here, "x.h5"), "w") as f:\n    f["a"] = [1, 2]\n'
        'with h5py.File(os.path.join(here, "x.h5"), "r") as f:\n    assert list(f["a"][()]) == [1, 2]\n'
        'with h5py.File(os.path.join(here, "old.h5"), "a") as f:\n    f["new"] = [8]\n    assert "old" in f\n')))
    before = sorted(p.name for p in folder.rglob("*"))
    rt = script_runtime(lab, folder, tmp_path)
    out = rt.run_script("w.py", dry_run=True)
    assert "it ended by itself" in out and "problem:" not in out, out
    assert "it wrote x.h5, old.h5, as the real run does (the rehearsal kept them in its own folder)" in out, out
    assert sorted(p.name for p in folder.rglob("*")) == before
    with h5py.File(str(folder / "old.h5"), "r") as f:
        assert sorted(f) == ["old"]


SLOW_WMI = (
    'import platform\n'
    'def slow(*args, **kwargs):\n'
    '    raise OSError("WMI did not answer in time")\n'
    'platform._wmi_query = slow\n'
    'platform._uname_cache = None\n'
    'u = platform.uname()\n'
    'print("platform", u.system, u.release, u.processor, platform.architecture()[0])\n')


def test_a_rehearsal_starts_no_program_for_platform(lab, folder, tmp_path):
    """h5py's import asks platform.uname() and its processor. On Linux platform runs uname -p for the processor (CI on
    0.3.62), and on Windows, when WMI doesn't answer in time (a loaded machine: the full suite of 0.3.62), cmd /c ver
    for the version; the fence refused each, and a rehearsal that ended by itself said "problem: its process refused:
    subprocess.Popen" (or msvcrt.get_osfhandle). platform answers without them now. The script makes WMI slow and
    asks all of it."""
    write(folder, "w.py", WRITES.replace("{write}", SLOW_WMI))
    rt = script_runtime(lab, folder, tmp_path)
    out = rt.run_script("w.py", dry_run=True)
    assert "it ended by itself" in out and "problem:" not in out and "refused" not in out, out


def test_a_rehearsal_says_a_write_among_your_files_it_couldnt_keep_in_its_own_folder(lab, folder, tmp_path,
                                                                                    monkeypatch):
    """The review of 0.3.62: a write in the script's folder past what a rehearsal turns aside (a library's own compiled
    code: here one made as the script sets a value) went unsaid, the rehearsal reported clean, and the docs said
    nothing is written among your files. Its rehearsal looks at the script's folder after, as a real run does, and
    says what changed there as a problem, never a clean rehearsal."""
    real_set = scriptrun.ScriptRun._set

    def set_(self, msg):   # a file written beside the script past every hook in its process
        (folder / "native.dat").write_text("simulated")
        return real_set(self, msg)
    monkeypatch.setattr(scriptrun.ScriptRun, "_set", set_)
    write(folder, "w.py", WRITES.replace("{write}", ""))
    rt = script_runtime(lab, folder, tmp_path)
    out = rt.run_script("w.py", dry_run=True)
    assert "problem: it wrote native.dat in w.py's folder for real, in a library's own compiled code, which a " \
           "rehearsal can't keep in its own folder: it holds the simulated lab's data now" in out, out


def test_h5pys_low_level_write_in_a_rehearsal_is_said(lab, folder, tmp_path):
    """The same, with a real library: h5py's low-level h5f.create, which nothing turns aside."""
    pytest.importorskip("h5py")
    write(folder, "w.py", WRITES.replace("{write}", 'import h5py\nh5py.h5f.create(os.path.join(here, "low.h5")'
                                                    '.encode(), h5py.h5f.ACC_TRUNC).close()'))
    rt = script_runtime(lab, folder, tmp_path)
    out = rt.run_script("w.py", dry_run=True)
    assert "problem: it wrote low.h5 in w.py's folder for real" in out, out


def test_gate_leaks_dry_run_and_the_queues_say_it_goes_through(tmp_path, folder):
    """Alex's case (F025): run_script's dry run and the queue's said gate_leak.py failed, and every later card said
    so ('Its dry run at 10:30 did not go through: #3 gate_leak.py: PermissionError ...'); its real run went through
    and wrote gate_leak_last.csv beside itself."""
    write(folder, "gate_leak.py", GATE_LEAK)
    night = Night(0)
    rt = night_runtime(tmp_path, folder, night)
    out = rt.run_script("gate_leak.py", dry_run=True)
    assert "it ended by itself" in out and "it wrote gate_leak_last.csv, as the real run does" in out, out
    rt.queue_add("script: gate_leak.py")
    said = rt.queue_start(dry_run=True)
    assert "  #1 gate_leak.py: ~" in said and "would fail" not in said, said
    assert rt.queue_start().startswith("declined")
    card = "\n".join(night.requests[0].items)
    assert "did not go through" not in card and "PermissionError" not in card, card
    assert not (folder / "gate_leak_last.csv").exists()


# ------------------------------------------------------------------ F091: save_script with no scripts folder

OWN = '''
from kelvin import lab, record

for k in range(3):
    record(k=k, I=lab.get("smu.I"))
'''


def test_save_script_works_without_a_scripts_folder_and_run_script_runs_it(lab, folder, tmp_path):
    """Alex's case (F091): save_script said 'not saved: this lab has no scripts folder, where run_script runs
    scripts: a person adds one in Settings', though his imported scripts ran fine; the documented way to an
    unattended run of Kelvin's own scripts was closed. It saves in Kelvin's own folder, and run_script finds it
    there, its card saying Kelvin wrote it."""
    rt = script_runtime(lab, folder, tmp_path)
    rt.scripts_folders = lambda: []
    said = rt.save_script("odmr_check", OWN)
    assert said.startswith("saved ") and "in Kelvin's own folder, as this lab has no scripts folder" in said, said
    saved = rt._own_scripts() / "kelvin_scripts" / "odmr_check.py"
    assert saved.is_file() and "kelvin_scripts" in said
    rt.gate.approver = ScriptedApprover([True])
    out = rt.run_script("odmr_check.py")
    assert "script odmr_check.py done" in out, out
    card = rt.gate.approver.requests[0]
    assert any(i.startswith("Kelvin wrote this script (kelvin_scripts/odmr_check.py") for i in card.items), card.items
    assert rt.check_script("odmr_check").startswith("odmr_check.py in %s" % saved.parent), rt.check_script("odmr_check")
    assert "Settings" in rt.run_script("not_there.py") or "no script" in rt.run_script("not_there.py")


# ------------------------------------------------------------------ F086: a queue item by its number, as a number

def test_queue_edit_and_queue_change_take_an_item_number_as_a_number(tmp_path, folder):
    """Tomás's case (F086): queue_edit {"item": 4, ...} was refused before it ran: 'Input should be a valid string',
    though its description says 'by its number'. Both tools take 4 and "4" alike, over MCP and in the portal's chats
    (which list the same tools)."""
    pytest.importorskip("mcp")   # CI's core job has neither
    import anyio
    from mcp import Client
    from labharness.agent.server import build_server
    rt = night_runtime(tmp_path, folder, Night(0))
    rt.queue_add(WARM)
    rt.queue_add(BASE)

    async def call(name, args):
        async with Client(build_server(rt)) as client:
            return (await client.call_tool(name, args)).content[0].text
    edited = anyio.run(call, "queue_edit", {"item": 2, "text": "step: back to base\nset: {tc.setpoint: 1.8}"})
    assert edited.startswith("changed back to base"), edited
    assert anyio.run(call, "queue_edit", {"item": "2", "text": BASE}).startswith("changed back to base")
    moved = anyio.run(call, "queue_change", {"action": "move", "item": 2, "position": 1})
    assert "1. [waiting] step back to base" in moved, moved
    assert "2. [waiting] step warm to 4 K" in anyio.run(call, "queue_change", {"action": "skip", "item": "2"}) or \
        rt.queue.items[1].status == "skipped"


# ------------------------------------------------------------------ F088: the time left

@pytest.mark.parametrize("clock, live, said", [
    # a simulated lab whose time passes at once: its own clock's time left, never the computer's ~0 s
    ("sim", {"done": 26, "total": 122, "eta_s": 0.01, "lab_eta_s": 1150.0},
     "(point 26 of 122, ~19.2 min left on the simulated lab's clock)"),
    ("sim", {"done": 26, "total": 122, "eta_s": 0.01, "lab_eta_s": None}, "(point 26 of 122)"),
    # a lab on the computer's clock: its time left, but never ~0 s
    ("real", {"done": 1, "total": 122, "eta_s": 610.0, "lab_eta_s": 610.0}, "(point 1 of 122, ~10.2 min left)"),
    ("real", {"done": 121, "total": 122, "eta_s": 0.2, "lab_eta_s": 0.2}, "(point 121 of 122)"),
])
def test_the_time_left_is_sane_from_the_first_point(tmp_path, folder, clock, live, said):
    """The class of F088 (Tomás): 'the running plan MR_T8K (point 26 of 122, ~0 s left)' on the simulated lab, where
    the computer's time per point is nothing. What holds the lab says the time left on the clock that means something,
    and never '~0 s left'."""
    from labharness.clock import RealClock
    rt = night_runtime(tmp_path, folder, Night(0))
    if clock == "real":
        rt.lab.clock = RealClock()
    rt.live = dict(live, status="running", plan="MR_T8K", script=False)
    assert rt.held_by() == "the running plan MR_T8K %s" % said, rt.held_by()


@pytest.mark.parametrize("clock, handed", [("sim", 1150.0), ("real", None)])
def test_every_view_of_the_time_left_gets_the_labs_own_where_it_means_it(tmp_path, folder, clock, handed):
    """The review of 0.3.62 (F088's class): held_by said '~19.2 min left on the simulated lab's clock', while the
    Sequence's block and a chat's live card got only the computer's eta_s and showed '26/122 · 0:00 left'. Which clock
    means it is decided in one place (lab_time_left), and the Sequence's block, the Runs pane and the Lab panel get it;
    a lab on the computer's clock hands none."""
    from labharness.clock import RealClock
    rt = night_runtime(tmp_path, folder, Night(0))
    if clock == "real":
        rt.lab.clock = RealClock()
    rt.live = {"run_id": "r1", "plan": "MR_T8K", "done": 26, "total": 122, "eta_s": 0.01, "lab_eta_s": 1150.0,
               "status": "running", "phase": "measuring", "rows": [], "script": False, "queue_item": "q1"}
    assert rt._seq_progress("q1")["lab_eta_s"] == handed
    assert rt.live_view(0)["lab_eta_s"] == handed
    assert rt.lab_time_left(rt.live) == handed


def test_a_runs_lab_time_left_is_told_from_its_first_point(tmp_path, folder):
    """F088 (Tomás), at its source: each point of a run tells the time left on the lab's own clock, from the first,
    as its estimate has it, and it only shrinks to 0 at the last point."""
    rt = night_runtime(tmp_path, folder, Night(0))
    seen = []
    told = rt.engine.progress

    def progress(event):
        if event.get("event") == "point":
            seen.append((event["done"], event["total"], event.get("lab_eta_s")))
        told(event)
    rt.engine.progress = progress
    out = rt.run("plan: watch_T\ntime: {every: 5, for: 60}\nmeasure: [tc.T_sample]\n")
    assert "done" in out.splitlines()[0] or seen, out
    assert seen and all(left is not None and left > 0 for done, total, left in seen if done < total), seen
    assert 40 <= seen[0][2] <= 70, seen[0]                    # ~55 s of its 60 s left after the first point


# ------------------------------------------------------------------ F057: Kelvin's own Python, as docs say it

def test_the_docs_say_which_python_has_pyvisa_as_the_installer_bundles_it():
    """Alex's case (F057): data.md said Kelvin's own Python 'has numpy, pyvisa and pyserial'; the Python Kelvin ran
    from here lacked pyvisa (a development install has only what its environment has). The installed app bundles
    pyvisa and pyserial (packaging/kelvin.spec); the docs say so, and that a Kelvin run from source has what its own
    environment has."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    spec = (root / "packaging" / "kelvin.spec").read_text(encoding="utf-8")
    assert '("pyvisa", "PyVISA"' in spec and '("serial", "pyserial"' in spec
    data = (root / "docs" / "data.md").read_text(encoding="utf-8")
    line = next(x for x in data.splitlines() if x.startswith("- **Which Python:**"))
    assert "which has numpy, pyvisa and pyserial)" not in line, line
    assert "the installed app's" in line and "run from source" in line, line
