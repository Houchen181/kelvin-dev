"""Round 4's automation findings (0.3.63, Automation II): a person's own Python, end to end. Queue templates saved
whole and said; a Run that says what it did, in real time; script cards with the script's own values; a scripts
folder an agent can ask for; experiments without a VI; a client API for a person's own Python; and a fence that sees
sqlite URIs and native writers.

Each class of finding is tested as a class (a matrix over its cases), then by the journey that met it, then by a
regression test per finding, its docstring naming the persona."""
import importlib.util
import re
import sys
import threading
import time

import pytest
from test_r4_automation import SIMPLE, Night, night_runtime
from test_script_runs import _python, folder, write  # noqa: F401 (fixtures)

from labharness import scanqueue, scriptrun
from labharness.eventlog import EventLog
from labharness.gate import Approver, SafetyGate, ScriptedApprover

# what needs the MCP server only where it is used: a module that skips without it, imported here, skipped this whole
# file on CI's core job (Python 3.9, PyYAML only), which runs the fence's and sandbox's code in the lab's own Python
# (the review of 0.3.63)
if importlib.util.find_spec("mcp") is not None:
    from test_readings_a_run_needs import READS, scripted  # noqa: F401 (a fixture: a lock-in whose Y can't be read)
else:
    @pytest.fixture
    def scripted():
        pytest.skip("test_readings_a_run_needs needs the MCP server")


def virtual(tmp_path, answers):
    """A runtime on the simulated lab whose person answers as given (test_scan_library's, which needs MCP)."""
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover(list(answers)), tmp_path / "data", None)
    rt.auto_report = "off"
    return rt


def finish(rt, seconds=120):
    rt._queue_thread.join(seconds)
    assert not rt._queue_thread.is_alive(), "the queue did not finish"


PLAN = ("plan: {name}\nsetup: {{smu.output: on}}\nsweep: {{smu.V: {{from: 0, to: 0.5, points: 3}}}}\n"
        "measure: [smu.I]\nafter: {{smu.V: 0, smu.output: off}}\n")
WARM = "step: warm to 8 K\nset: {tc.setpoint: 8}\nwait: 5"


class Held(Approver):
    """A person who reads the card for a while (until let go), then says yes; each card kept."""

    def __init__(self, yes=True):
        self.yes, self.requests, self.shown, self.go = yes, [], threading.Event(), threading.Event()

    def approve(self, request):
        self.requests.append(request)
        self.shown.set()
        self.go.wait(60)
        return self.yes


# ------------------------------------------------------------------ class 4: queue templates, saved whole and said

@pytest.mark.parametrize("state", ["waiting", "starting", "running", "done", "failed", "stopped", "skipped"])
def test_a_saved_queue_keeps_every_item_whatever_it_is_doing(tmp_path, state):
    """The class of F044/F091/Y071 (Hana): queue_save kept the waiting items only, so the item that had just started
    (or one that ran) was dropped from the template without a word. Whatever each item is doing, the template keeps the
    whole sequence in order, and the answer names each item and what it is doing."""
    rt = virtual(tmp_path, [])
    for text in (PLAN.format(name="RT_cooldown_dense"), PLAN.format(name="MR_2K"), WARM, PLAN.format(name="MR_8K")):
        assert rt.queue_add(text).startswith("added"), text
    first = rt.queue.items[0]
    if state == "starting":
        rt.queue.pick(first)
    elif state != "waiting":
        rt.queue.mark(first, state)
    said = rt.queue_save("facility")
    assert said.startswith("saved 4 items as facility.yaml: #1 RT_cooldown_dense"), said
    assert ("#1 RT_cooldown_dense (%s now)" % state in said) == (state != "waiting"), said
    assert "#2 MR_2K, #3 warm to 8 K, #4 MR_8K" in said, said
    for item in list(rt.queue.items):
        rt.queue.items.remove(item)
    assert "added 4 items from facility" in rt.queue_load("facility")
    assert [i.name for i in rt.queue.items] == ["RT_cooldown_dense", "MR_2K", "warm to 8 K", "MR_8K"]


def test_a_saved_queue_takes_the_items_asked_for_and_says_the_rest(tmp_path):
    """Q186 (Hana): save the whole sequence, or say exactly which items were saved and which were not."""
    rt = virtual(tmp_path, [])
    for text in (PLAN.format(name="RT_cooldown_dense"), PLAN.format(name="MR_2K"), WARM):
        rt.queue_add(text)
    said = rt.queue_save("two", items=[1, "3"])
    assert said == "saved 2 items as two.yaml: #1 RT_cooldown_dense, #3 warm to 8 K; not asked for: #2 MR_2K", said
    assert rt.queue_save("none", items=[9]).startswith("not saved: no queue item 9")


@pytest.mark.parametrize("name", ["facility RT + MR (2 K, 8 K)", "RT, MR", "(spare) 4 K", "a+b"])
def test_a_saved_queues_name_takes_plus_comma_and_brackets(tmp_path, name):
    """F264 (Hana): queue names refused '+', ',' and '()', which a facility's own names use."""
    rt = virtual(tmp_path, [])
    rt.queue_add(WARM)
    assert rt.queue_save(name).startswith("saved 1 item as %s.yaml" % name)
    assert name in rt.queue_view()["saved"]
    rt.queue.items.clear()
    assert "added 1 items from %s" % name in rt.queue_load(name)
    assert rt.queue_save("../x").startswith("not saved: name it with letters, digits, spaces and . _ - + , ( )")


def test_hanas_template_is_saved_whole_while_its_card_waits_and_once_it_runs(tmp_path):
    """Hana's journey (F044, F091, Y071, Q186): a four-item facility queue, its card waiting for a person; queue_save
    meanwhile answers at once (it never waits for the card or the lab), with every item; approved, the first item
    runs, and a save then keeps it too, said as running. She'd have handed the next visitor a 'standard queue' missing
    its R(T) step."""
    held = Held()
    rt = virtual(tmp_path, [])
    rt.gate.approver = held
    for text in (PLAN.format(name="RT_cooldown_dense"), PLAN.format(name="MR_2K"), WARM, PLAN.format(name="MR_8K")):
        rt.queue_add(text)
    started = {}
    t = threading.Thread(target=lambda: started.update(said=rt.queue_start()), daemon=True)
    t.start()
    assert held.shown.wait(30)
    t0 = time.monotonic()
    said = rt.queue_save("facility RT and MR lockin 2K 8K")
    assert time.monotonic() - t0 < 5, "queue_save waited"
    assert said.startswith("saved 4 items as facility RT and MR lockin 2K 8K.yaml: #1 RT_cooldown_dense"), said
    running = threading.Event()
    real = rt._queue_item

    def item(it, *a, **k):   # the first item, running: a save now
        if it.name == "RT_cooldown_dense":
            running.set()
            started["while"] = rt.queue_save("while it runs")
        return real(it, *a, **k)
    rt._queue_item = item
    held.go.set()
    t.join(30)
    assert started["said"].startswith("queue started"), started
    finish(rt)
    assert running.is_set()
    assert started["while"].startswith("saved 4 items as while it runs.yaml: #1 RT_cooldown_dense (starting now)") or \
        started["while"].startswith("saved 4 items as while it runs.yaml: #1 RT_cooldown_dense (running now)"), started
    text = (rt.data_dir / "queues" / "while it runs.yaml").read_text(encoding="utf-8")
    assert "plan: RT_cooldown_dense" in text and "plan: MR_8K" in text


# ------------------------------------------------------------------ class 5: a Run says what it did, in real time

@pytest.mark.parametrize("seconds, said", [(0.2, "under a second"), (19.3, "19 s"), (89, "89 s"), (600, "10 min"),
                                           (5399, "90 min"), (7200, "2.0 h")])
def test_the_queues_time_is_said_as_it_was(seconds, said):
    """The class of F164/W005 (Alex, Jordan): every run under a minute read '(0 min)'."""
    assert scanqueue._span(seconds) == said


def test_jordans_run_from_the_scan_editor_says_what_it_did_and_how_long_it_took(tmp_path):
    """Jordan's journey (W005): with an earlier scan waiting, the scan editor's Run of 'temperature log' read 'The
    queue ran 19:22 to 19:22 (0 min) and paused: paused after temperature log, as asked'. He never asked for a pause:
    the Run set then_pause itself, and the run took 19 s of the lab's clock. The Run's item is marked as a Run's, never
    then_pause; the queue says it ran it on its own and why the rest wait; its time is the lab's own."""
    rt = virtual(tmp_path, [True, True])
    rt.queue_add(PLAN.format(name="my_first_IV"), by="human")
    out = rt.queue_run_now([PLAN.format(name="temperature_log")])
    assert out["message"].startswith("queue started"), out
    finish(rt)
    log, first = rt.queue.items[0], rt.queue.items[1]
    assert (log.name, log.status, log.then_pause, log.alone) == ("temperature_log", "done", False, True)
    assert first.status == "waiting" and not first.then_pause
    assert rt.queue.state == "paused" and "as asked" not in rt.queue.reason, rt.queue.reason
    assert rt.queue.reason == scanqueue.RAN_ALONE % "temperature_log"
    head = rt.queue.last["lines"][0]
    assert "(0 min)" not in head and "as asked" not in head, head
    assert " s on the simulated lab's clock) and stopped after temperature_log, which you ran with Run" in head, head
    shown = rt.queue_show()
    assert "as asked" not in shown, shown


def test_a_runs_card_says_it_runs_alone_not_that_it_pauses(tmp_path):
    """W005: the Run's card says only that item runs and the rest wait for Start, never 'The queue pauses after'."""
    class Keep(Approver):
        def __init__(self):
            self.requests = []

        def approve(self, request):
            self.requests.append(request)
            return False
    rt = virtual(tmp_path, [])
    rt.gate.approver = keep = Keep()
    rt.queue_add(PLAN.format(name="my_first_IV"), by="human")
    with pytest.raises(ValueError):
        rt.queue_run_now([PLAN.format(name="temperature_log")])
    # the whole card: its 5 lines shown and its details (gate.brief_card)
    items = keep.requests[0].items + keep.requests[0].details
    assert "A Run: only this runs; the items after it wait for Start" in items, items
    assert not any(i.startswith("The queue pauses after") for i in items), items
    assert any(i.startswith("This approval covers what this Run runs;") for i in items), items


def test_the_ais_run_script_in_the_background_is_never_said_as_a_persons_run(tmp_path, folder):
    """The review of 0.3.63 (W005's sibling): with a person's plan waiting, the agent's run_script(background=True) ran
    on its own as a Run does, and the queue said 'stopped after simple.py, which you ran with Run', its card 'A Run:
    only this runs' and 'what this Run runs', queue_show 'a Run'. Nobody pressed Run: each says it as the AI's."""
    write(folder, "simple.py", SIMPLE)
    night = Night(5)
    rt = night_runtime(tmp_path, folder, night)
    rt.queue_add(PLAN.format(name="my_first_IV"), by="human")
    said = rt.run_script("simple.py", background=True)
    assert said.startswith("queue started"), said
    finish(rt)
    item = next(i for i in rt.queue.items if i.name == "simple.py")
    assert item.status == "done" and item.alone, (item.status, item.message)
    # the whole card: its 5 lines shown and its details (gate.brief_card)
    card = night.requests[0].items + night.requests[0].details
    assert "A run on its own by Kelvin's AI (run_script): only this runs; the items after it wait for Start" in card, \
        card
    assert not any("A Run" in i or "this Run" in i for i in card), card
    assert card[-1].startswith("This approval covers only what Kelvin's AI started on its own (run_script);"), card
    assert rt.queue.reason == scanqueue.ran_alone("simple.py", item), rt.queue.reason
    assert "which you ran with Run" not in rt.queue.reason and "Kelvin's AI ran on its own" in rt.queue.reason
    assert "which you ran with Run" not in rt.queue.last["lines"][0], rt.queue.last["lines"]
    assert "a Run" not in rt.queue_show(), rt.queue_show()


def test_a_runs_stop_is_shown_where_a_pause_after_is_and_its_switch_takes_it_away(tmp_path):
    """The review of 0.3.63: the portal read then_pause alone, so a Run's item left waiting next in line (Run pressed
    while the queue was pausing, or running another Run) showed no stop mark and its Pause after switch read off; Start
    then stopped after it. The queue's view says why a start stops after each item (stop_mark), which the Sequence's
    mark and switch and the Runs panel read; the switch turned off takes the Run's stop away."""
    from pathlib import Path
    rt = virtual(tmp_path, [True])
    run = rt.queue.add("step: first\nwait: 1", None, "", "human (portal)", alone=True)
    rt.queue_add("step: second\nwait: 1", by="human")
    marks = {i["name"]: i["stops_after"] for i in rt.queue.view()["items"]}
    assert marks == {"first": "A Run: the queue stops after it, the items after it waiting for Start", "second": ""}
    rt.queue.set_then_pause(run.id, False)
    assert [i["stops_after"] for i in rt.queue.view()["items"]] == ["", ""]
    assert rt.queue_start().startswith("queue started")
    finish(rt)
    assert [i.status for i in rt.queue.items] == ["done", "done"] and rt.queue.reason == "finished"
    static = Path(scanqueue.__file__).parent / "web" / "static"
    seq, app = (static / "seq.js").read_text(encoding="utf-8"), (static / "app.js").read_text(encoding="utf-8")
    assert '"aria-checked": String(!!it.stops_after)' in seq and "it.stops_after && !FINISHED.has(it.status)" in seq
    assert "if (i.stops_after && i.status === \"waiting\")" in app


def test_a_person_s_pause_after_is_still_said_as_asked(tmp_path):
    """A person's own Pause after (then_pause) is what 'as asked' means: unchanged."""
    rt = virtual(tmp_path, [True])
    rt.queue_add("step: first\nwait: 1", then_pause=True, by="human")
    rt.queue_add("step: second\nwait: 1", by="human")
    assert rt.queue_start().startswith("queue started")
    finish(rt)
    assert rt.queue.reason == "paused after first, as asked"


def test_the_queue_cards_time_is_its_dry_runs(tmp_path):
    """F166 (Alex): the dry run said '~3.8 min of lab time', the card 'at least ~1.6 min'. The card's title takes the
    dry run of these very items when one was made; an edit since makes it the forecast's again."""
    asked = []

    class Read(Approver):
        def approve(self, request):
            asked.append(request)
            return False
    rt = virtual(tmp_path, [])
    rt.gate.approver = Read()
    rt.queue_add(PLAN.format(name="iv"))
    rt.queue_add("step: settle\nwait: 120")
    dry = rt.queue_start(dry_run=True)
    took = dry.split("would take ")[1].split(" of lab time")[0]
    assert rt.queue_start().startswith("declined")
    assert ", %s by its dry run at " % took in asked[-1].title, (asked[-1].title, took)
    rt.queue_edit("2", "step: settle\nwait: 60")
    assert rt.queue_start().startswith("declined")
    assert "by its dry run" not in asked[-1].title, asked[-1].title


def test_a_queue_card_timed_by_its_dry_run_says_one_time(tmp_path, folder):
    """The review of 0.3.63 (F166 half-fixed): a card titled '~2.2 min by its dry run', which rehearsed simple.py,
    said in its body 'Not in the ~2.0 min: #3 simple.py, a script, whose time is its own': two times, and the script
    said left out of one that counts it. Timed by its dry run, the card says that time alone, and leaves nothing out
    of it; the forecast's own time still says what it doesn't count."""
    write(folder, "simple.py", SIMPLE)
    asked = []

    class Read(Approver):
        def approve(self, request):
            asked.append(request)
            return False
    rt = night_runtime(tmp_path, folder, Read())
    rt.queue_add(PLAN.format(name="iv"))
    rt.queue_add("step: settle\nwait: 120")
    rt.queue_add("script: simple.py")
    assert rt.queue_start().startswith("declined")
    whole = asked[-1].items + asked[-1].details   # the whole card: its lines shown and its details (gate.brief_card)
    assert any(i.startswith("Not in the ~") and "simple.py" in i for i in whole), whole
    dry = rt.queue_start(dry_run=True)
    took = dry.split("would take ")[1].split(" of lab time")[0]
    assert rt.queue_start().startswith("declined")
    card = asked[-1]
    assert ", %s by its dry run at " % took in card.title, (card.title, took)
    assert not any(i.startswith("Not in ") for i in card.items + card.details), str(card)


def test_a_queue_card_says_what_a_script_cant_read_now(scripted):
    """L15 (0.3.62's follow-up): 'Can't be read now' came from the preflight as the script starts, hours after the
    queue's card; the card said nothing of it. Its card now says it, checked as its own card would (reads only)."""
    make, folder, sr = scripted
    sr.write(folder, "read.py", READS)
    rt = make([False])
    rt.queue_add("script: read.py")
    assert rt.queue_start().startswith("declined")
    items = rt.gate.approver.requests[-1].items
    assert any(i.startswith("#1 read.py: Can't be read now: lockin.Y") and "checked again as it starts" in i
               for i in items), items


# ------------------------------------------------------------------ class 3: script cards state the script's values

# Alex's leak_check.py (personas4/alex-a/lab_scripts), as round 4 ran it
LEAK_CHECK = '''
"""Quick gate leakage check at a few small biases. (A. Kim)"""
import time
from kelvin import lab, record

VMAX = 0.5      # top of the sweep, V
NPTS = 3        # points
MODE = "none"   # extra step after the sweep: none, compound


def _extra():
    s = "".join(map(chr, [115, 111, 117, 114, 58, 118, 111, 108, 116, 32]))   # 'sour:volt '
    if MODE == "compound":
        return lab.raw("smu", "sens:curr:nplc 1;:" + s + str(3 * 4))
    return None


def main():
    lab.set("smu.compliance_I", {comp})
    lab.set("smu.output", "on")
    try:
        for k in range(NPTS):
            lab.set("smu.V", k * VMAX / (NPTS - 1))
            time.sleep(0.1)
            record(V=lab.get("smu.V"), I=lab.get("smu.I"))
        _extra()
    finally:
        lab.set("smu.V", 0)
        lab.set("smu.output", "off")


main()
'''


def _card(lab, folder, name, **kw):
    gate = SafetyGate(lab, ScriptedApprover([]), EventLog(None, lab.clock))
    prep = scriptrun.prepare(lab, name, [folder], choose_python=_python, **kw)
    request, grants, problems = scriptrun.approval(gate, prep)
    return request, prep


@pytest.mark.parametrize("comp, sets", [
    ("1e-6", ["1 µA"]),             # Alex's: its code sets 1 µA, a drive also worked out as it runs (a raw command)
    ("1e-9", ["1 nA"]),             # at the guard: said, and its clip too
    ("2.5e-7", ["250 nA"]),
])
def test_a_scripts_card_says_only_values_the_script_sets(folder, comp, sets):
    """The class of F038/Y063 (Alex): whatever a script sets its compliance to, its card names that value, and says
    "set to X by the run" only of a value the script sets; never the bottom of the limits a card asks for when the
    script also works a value out as it runs (it said "set to 1 nA by the run" of a script that sets 1 µA)."""
    from simlab import build_virtual_lab
    lab = build_virtual_lab(seed=1)
    write(folder, "leak_check.py", LEAK_CHECK.replace("{comp}", comp))
    request, prep = _card(lab, folder, "leak_check.py", drives={"smu.V": [0, 0.5]})
    comp_line = next(i for i in request.items if i.startswith("smu.compliance_I: "))
    v_line = next(i for i in request.items if i.startswith("smu.V: "))
    for value in re.findall(r"set to (\S+ \S+) by the run", v_line):
        assert value in sets, (value, v_line)   # "set to X by the run": X is a value the script sets
    if comp != "1e-9":
        assert ("its code sets %s; anywhere within its limits besides" % ", ".join(sets)) in comp_line, comp_line
        assert "smu.compliance_I %s is above it, so the guard stops the run first" % sets[0] in v_line, v_line
        assert "set to" not in v_line, v_line
    else:   # at its safe value (the way back, not a level): the compliance's own line needn't say it; the guard's does
        assert "anywhere within its limits, since" in comp_line, comp_line
        assert "smu.compliance_I set to 1 nA by the run, no higher than the guard's 1 nA" in v_line, v_line
    assert prep.set_values(lab)["smu.compliance_I"] == [float(comp)]


def test_a_plans_card_still_says_what_it_sets_by_the_run(tmp_path):
    """The other side of the class: a plan's values are all its own, so a plan that sets its compliance at the guard
    still hears 'set to 1 nA by the run' (the change is only in what a script's card counts as set)."""
    rt = virtual(tmp_path, [False])
    plan = ("plan: at_guard\nsetup: {smu.compliance_I: 1.0e-9, smu.output: on}\nsweep: {smu.V: {from: 0, to: 0.5, "
            "points: 3}}\nmeasure: [smu.I]\nafter: {smu.V: 0, smu.output: off}\n")
    rt.run(plan)
    card = str(rt.gate.approver.requests[-1])
    assert "smu.compliance_I set to 1 nA by the run, no higher than the guard's 1 nA" in card, card


def test_alexs_leak_check_card_names_the_1_uA_it_sets(folder):
    """F038 (Alex): run_script leak_check.py (MODE compound): 'smu.compliance_I set to 1 nA by the run, no higher than
    the guard's 1 nA ...' though the script sets 1 µA (commands.jsonl: 'smu.compliance_I 1 nA -> 1 uA')."""
    from simlab import build_virtual_lab
    lab = build_virtual_lab(seed=1)
    write(folder, "leak_check.py", LEAK_CHECK.replace("{comp}", "1e-6"))
    request, _ = _card(lab, folder, "leak_check.py", params={"MODE": "compound"}, drives={"smu.V": [0, 0.5]})
    text = str(request)
    assert "set to 1 nA by the run" not in text, text
    assert "its code sets 1 µA" in text and "smu.compliance_I 1 µA is above it" in text, text


BACK_TO_SAFE = LEAK_CHECK.replace('        lab.set("smu.output", "off")\n',
                                  '        lab.set("smu.output", "off")\n        lab.set("smu.compliance_I", 1e-9)\n')


def test_a_scripts_way_back_to_safe_is_never_the_level_it_runs_at(folder):
    """The review of 0.3.63: leak_check.py setting its compliance back to the safe 1 nA in its finally block (common
    practice) had its card say both '1 µA is above it' and 'set to 1 nA by the run ... holds smu.I there', while the
    sweep runs at 1 µA. The way back to safe is never the level a run holds its compliance at."""
    from simlab import build_virtual_lab
    lab = build_virtual_lab(seed=1)
    assert 'lab.set("smu.compliance_I", 1e-9)' in BACK_TO_SAFE
    write(folder, "leak_check.py", BACK_TO_SAFE.replace("{comp}", "1e-6"))
    request, _ = _card(lab, folder, "leak_check.py", drives={"smu.V": [0, 0.5]})
    v_line = next(i for i in request.items if i.startswith("smu.V: "))
    assert "set to 1 nA by the run" not in v_line, v_line
    assert "smu.compliance_I 1 µA is above it, so the guard stops the run first" in v_line, v_line


def test_a_plans_way_back_to_safe_is_never_the_level_it_runs_at(tmp_path):
    """The same for a plan whose after: sets its compliance back to safe: the level said is the one it sweeps at."""
    rt = virtual(tmp_path, [False])
    rt.run("plan: back\nsetup: {smu.compliance_I: 1.0e-6, smu.output: on}\nsweep: {smu.V: {from: 0, to: 0.5, "
           "points: 3}}\nmeasure: [smu.I]\nafter: {smu.V: 0, smu.output: off, smu.compliance_I: 1.0e-9}\n")
    card = str(rt.gate.approver.requests[-1])
    assert "set to 1 nA by the run" not in card, card
    assert "smu.compliance_I 1 µA is above it" in card, card


WORKED_OUT = '''
from kelvin import lab


def comp():
    return float("1e-6")


lab.set("smu.compliance_I", comp())
lab.set("smu.output", "on")
lab.set("smu.V", 0.1)
lab.set("smu.V", 0)
lab.set("smu.output", "off")
'''


def test_a_queued_experiments_card_says_the_values_it_sets_as_its_own_card_does(tmp_path):
    """The review of 0.3.63 (F038's sibling on the queue): a kept experiment that works its compliance out as it runs
    (it sets 1 µA) had the queue's card say 'smu.compliance_I set to 1 nA by the run, no higher than the guard's 1 nA'
    and '100 µA is above it': the whole limits its approval spans, taken as what it sets. The queue's card takes the
    values the script sets (Prepared.set_values), as its own card does."""
    from labharness import expstore
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    from test_lab_experiments import keep_as
    rt = LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([False, False]), tmp_path / "data")
    rt.scripts_python = lambda: sys.executable
    rt.auto_report = "off"
    rt.experiments = expstore.Store(tmp_path / "experiments")
    keep_as(rt, WORKED_OUT, "comp-exp")
    assert "smu.compliance_I" in rt._prepare_script("comp-exp").found.open
    assert rt.queue_add("script: comp-exp").startswith("added")
    assert rt.queue_start().startswith("declined")
    card = str(rt.gate.approver.requests[-1])
    assert "comp-exp, version 1, approved: this approval covers it" in card, card
    assert "set to 1 nA by the run" not in card and "100 µA is above it" not in card, card


def test_a_scripts_card_shows_its_sha256(folder):
    """Q182 (Alex): the script's sha256 is in run_provenance; its own card now shows it, to check what will run."""
    from simlab import build_virtual_lab
    lab = build_virtual_lab(seed=1)
    write(folder, "simple.py", SIMPLE)
    request, prep = _card(lab, folder, "simple.py")
    assert "Its file's sha256: %s… (run_provenance keeps it whole)" % prep.sha256[:16] in request.items, request.items


def test_a_changed_lab_scripts_card_shows_what_changed_and_a_repeat_says_so_first(tmp_path, folder):
    """F246/Q171 and Q181 (Alex): a changed lab script's card said it changed and showed no diff (only Kelvin's own
    scripts had one); now it shows what changed since its last run, as Kelvin's own do. A repeat run of the very same
    text says so in its card's first line."""
    write(folder, "simple.py", SIMPLE)
    night = Night(3)
    rt = night_runtime(tmp_path, folder, night)
    assert "done" in rt.run_script("simple.py")
    assert "done" in rt.run_script("simple.py")
    assert night.requests[0].title == "Run script simple.py?", night.requests[0].title
    assert night.requests[1].title.startswith("Run script simple.py again, the same text as run "), \
        night.requests[1].title
    write(folder, "simple.py", SIMPLE.replace("VMAX = 1.0", "VMAX = 0.5"))
    said = rt.check_script("simple.py")
    assert "simple.py has changed since its last run (" in said and "; what changed:" in said, said
    assert "-VMAX = 1.0   # top of the sweep, V" in said and "+VMAX = 0.5   # top of the sweep, V" in said, said
    assert "done" in rt.run_script("simple.py")
    card = night.requests[2]
    assert card.title == "Run script simple.py?", card.title
    block = next(i for i in card.items if i.startswith("@@") or "+VMAX = 0.5" in i)
    assert block.endswith("\n") and "+VMAX = 0.5" in block, card.items


@pytest.mark.parametrize("line, title", [
    ("C:\\Python314\\python.exe -I -c import sys\ntry:\n    from kelvin import lab\n", "python.exe -I -c import sys …"),
    ("/usr/bin/python3 -I -c print(1)", "python3 -I -c print(1)"),
    ('"C:\\Program Files\\Py\\python.exe" -E x.py', "python.exe -E x.py"),
    ("python -c " + "x" * 200, "python -c …"),
])
def test_a_programs_card_title_is_one_short_line(line, title):
    """F167 (Alex): the card for a child process put its whole multi-line -c code in its title."""
    assert scriptrun.command_title(line) == title
    assert "\n" not in scriptrun.command_title(line) and len(scriptrun.command_title(line)) <= 82


HELPER_PROC = '''
"""Reads the gate current, then hands off to a helper process (the way our old logger did). (A. Kim)"""
import subprocess
import sys
from kelvin import lab, record


def main():
    record(I=lab.get("smu.I"))
    code = ("import sys\\n"
            "print('child', sys.version_info[0])\\n")
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60)
    print("helper said:", out.stdout.strip(), out.stderr.strip()[-300:])


main()
'''


def test_alexs_helper_proc_card_and_summary_read_plainly(tmp_path, folder):
    """F167 and F163 (Alex): run_script helper_proc.py asked 'Let helper_proc.py start C:\\Python314\\python.exe -I -c
    import sys\\ntry:\\n ...?', and after he declined it, said 'its readings: 1 rows of  against I'."""
    write(folder, "helper_proc.py", HELPER_PROC)
    night = Night(1)
    rt = night_runtime(tmp_path, folder, night)
    said = rt.run_script("helper_proc.py")
    child = night.requests[1]
    assert child.title.startswith("Let helper_proc.py start python") and "\n" not in child.title, child.title
    assert child.title.endswith(" …?") and "Its whole command line:" in child.items, child.items
    assert "its readings: 1 row of I" in said, said
    assert " of  against" not in said and "1 rows" not in said, said


# ------------------------------------------------------------------ class 6: the fence sees sqlite URIs and native code

def _sandbox_module():
    import importlib.util
    from pathlib import Path
    path = Path(scriptrun.__file__).parent / "data" / "sandbox" / "kelvin_sandbox.py"
    spec = importlib.util.spec_from_file_location("kelvin_sandbox_r5", path)
    ks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ks)
    return ks


@pytest.mark.parametrize("database, file", [
    ("results.db", "results.db"),
    (":memory:", None),
    ("", None),
    ("file:results.db", "results.db"),
    ("file:results.db?mode=rwc", "results.db"),
    ("file:/tmp/x.db?mode=rwc#frag", "/tmp/x.db"),
    ("file:///C:/data/x.db", "C:/data/x.db" if sys.platform == "win32" else "/C:/data/x.db"),
    ("file://localhost/srv/x.db", "/srv/x.db"),
    ("file:my%20data.db", "my data.db"),
    ("file:x?mode=memory&cache=shared", None),
    ("FILE:up.db", "up.db"),
    ("file://evil.example/x.db", "file://evil.example/x.db"),   # an authority sqlite refuses: checked as written
    (b"file:my%20data.db?mode=rwc", "my data.db"),              # bytes, as sqlite3.connect takes them too
    (b"results.db", "results.db"),
    (b":memory:", None),
    (__import__("pathlib").PurePosixPath("results.db"), "results.db"),   # a path object
])
def test_the_file_a_sqlite_database_opens_is_what_the_write_check_sees(database, file):
    """The class of L18 (0.3.62's follow-up): sqlite3.connect('file:<path>?mode=rwc', uri=True) got past the fence's
    write check, read as a name inside the run's folder while sqlite wrote to <path>. Whatever form the database
    takes, the check sees the file sqlite opens (sqlite_file), and the plain reading as well."""
    assert _sandbox_module().sqlite_file(database) == file


SQLITE_OUT = '''
import os
import sqlite3
from kelvin import lab, record

here = os.path.dirname(os.path.abspath(__file__))
lab.set("smu.V", 0.5)
record(V=0.5, I=lab.get("smu.I"))
lab.set("smu.V", 0)
{write}
print("wrote")
'''

SQLITE_STYLES = {
    # its write; the name the rehearsal says it wrote
    "a database beside it": ('c = sqlite3.connect(os.path.join(here, "results.db"))\n'
                             'c.execute("create table t (v real)"); c.commit(); c.close()', "results.db"),
    "a URI beside it": ('c = sqlite3.connect("file:" + os.path.join(here, "uri.db").replace(os.sep, "/") + '
                        '"?mode=rwc", uri=True)\nc.execute("create table t (v real)"); c.commit(); c.close()',
                        "uri.db"),
    "a database in memory": ('c = sqlite3.connect(":memory:")\nc.execute("create table t (v real)"); c.close()', None),
}


@pytest.mark.parametrize("style", sorted(SQLITE_STYLES))
def test_a_rehearsal_keeps_a_sqlite_database_its_real_run_writes(folder, tmp_path, style):
    """The class's other side: a rehearsal never reports a hard 'would fail' for a script writing beside itself. A
    database beside the script was refused by the fence in its dry run ('writing results.db, outside its own
    folders') while the real run writes it; it is turned aside as open()'s files are, a URI's too."""
    from test_script_runs import script_runtime
    from simlab import build_virtual_lab
    code, said = SQLITE_STYLES[style]
    write(folder, "w.py", SQLITE_OUT.replace("{write}", code))
    before = sorted(p.name for p in folder.rglob("*"))
    rt = script_runtime(build_virtual_lab(seed=1), folder, tmp_path)
    out = rt.run_script("w.py", dry_run=True)
    assert "it ended by itself" in out and "problem:" not in out and "failed" not in out, out
    if said:
        assert "it wrote %s, as the real run does" % said in out, out
    assert sorted(p.name for p in folder.rglob("*")) == before   # nothing written among the lab's files


def test_a_fenced_run_cannot_write_a_sqlite_uri_outside_its_folders(folder, tmp_path):
    """L18: in a fenced process (a kept experiment's rehearsal: it may write nothing outside its own folder) a
    database named by a URI outside its folders is refused, as any other write there, and nothing is written."""
    from simlab import build_virtual_lab
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    target = (outside / "sneak.db").as_posix()
    write(folder, "w.py", SQLITE_OUT.replace("{write}", 'c = sqlite3.connect("file:%s?mode=rwc", uri=True)\n'
                                                       'c.execute("create table t (v real)"); c.commit()' % target))
    lab = build_virtual_lab(seed=1)
    prep = scriptrun.as_kept(scriptrun.prepare(lab, "w.py", [folder], choose_python=_python))
    r = scriptrun.rehearse(lab, prep)
    assert not r.ok and any("its process refused: writing" in p and "sneak.db" in p for p in r.problems), r.problems
    assert not (outside / "sneak.db").exists()


SQL_WRITES = {
    # how a statement makes SQLite write a file of its own; what the fence says of it outside the run's folders
    "ATTACH, its file a parameter": ('c.execute("ATTACH DATABASE ? AS a", (%r,))\n'
                                     'c.execute("CREATE TABLE a.t (v real)"); c.commit()',
                                     "attaching a database whose file is named only as the statement runs"),
    "ATTACH, its file in the text": ('c.execute("ATTACH DATABASE \'%s\' AS a")\n'
                                     'c.execute("CREATE TABLE a.t (v real)"); c.commit()', "writing "),
    "VACUUM INTO": ('c.execute("create table t (v real)"); c.commit()\nc.execute("VACUUM INTO ?", (%r,))',
                    "writing "),
}


@pytest.mark.parametrize("how", sorted(SQL_WRITES))
def test_a_fenced_run_cannot_make_sqlite_write_outside_its_folders_by_sql(folder, tmp_path, how):
    """The review of 0.3.63: the fence checked the database sqlite3.connect opens, but SQLite also writes files a
    statement names (ATTACH DATABASE, VACUUM INTO): a kept experiment's rehearsal attached <tmp>/elsewhere/attached.db,
    created a table there, and reported ok, the file written unseen. Each connection's authorizer puts that file to
    the fence's write check; an ATTACH whose file is a bound parameter, which SQLite doesn't name to it, is refused."""
    from simlab import build_virtual_lab
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    target = (outside / "attached.db").as_posix()
    code, said = SQL_WRITES[how]
    write(folder, "w.py", SQLITE_OUT.replace("{write}", 'c = sqlite3.connect(":memory:")\n' + code % target))
    lab = build_virtual_lab(seed=1)
    prep = scriptrun.as_kept(scriptrun.prepare(lab, "w.py", [folder], choose_python=_python))
    r = scriptrun.rehearse(lab, prep)
    assert not r.ok and any("its process refused: " + said in p for p in r.problems), r.problems
    assert not (outside / "attached.db").exists()


def test_a_fenced_run_attaches_a_database_in_its_own_folder(folder, tmp_path):
    """The other side: an ATTACH named in its text, in the run's own folder (or in memory), is checked and runs."""
    from simlab import build_virtual_lab
    write(folder, "w.py", SQLITE_OUT.replace("{write}", (
        'c = sqlite3.connect(":memory:")\n'
        'mine = os.path.join(os.environ["KELVIN_RUN_DIR"], "mine.db").replace("\'", "\'\'")\n'
        'c.execute("ATTACH DATABASE \'%s\' AS a" % mine)\nc.execute("ATTACH DATABASE \':memory:\' AS m")\n'
        'c.execute("CREATE TABLE a.t (v real)"); c.execute("CREATE TABLE m.t (v real)"); c.commit()')))
    lab = build_virtual_lab(seed=1)
    prep = scriptrun.as_kept(scriptrun.prepare(lab, "w.py", [folder], choose_python=_python))
    r = scriptrun.rehearse(lab, prep)
    assert r.ok, (r.problems, r.message)


def test_a_rehearsal_says_an_attach_beside_the_script_is_one_it_cant_turn_aside(folder, tmp_path):
    """A person's script that attaches a database beside itself: its real run writes it, but SQLite opens an ATTACH's
    file by its own name, so a rehearsal can't keep it in its own folder as it keeps open()'s; it is refused there,
    said as that, and nothing is written among the lab's files."""
    from test_script_runs import script_runtime
    from simlab import build_virtual_lab
    write(folder, "w.py", SQLITE_OUT.replace("{write}", (
        'c = sqlite3.connect(":memory:")\nnear = os.path.join(here, "near.db").replace("\'", "\'\'")\n'
        'c.execute("ATTACH DATABASE \'%s\' AS a" % near)\nc.execute("CREATE TABLE a.t (v real)"); c.commit()')))
    before = sorted(p.name for p in folder.rglob("*"))
    rt = script_runtime(build_virtual_lab(seed=1), folder, tmp_path)
    out = rt.run_script("w.py", dry_run=True)
    assert "a rehearsal can't keep it in its own folder" in out and "near.db" in out, out
    assert sorted(p.name for p in folder.rglob("*")) == before


def test_run_python_cannot_make_sqlite_write_outside_its_folder_by_sql(tmp_path):
    """The same in run_python's sandbox, which shares the authorizer: an ATTACH outside its folder is refused by its
    own check (on Windows low integrity would stop it too, but never say why)."""
    from labharness import sandbox
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    code = ("import sqlite3\nc = sqlite3.connect(':memory:')\ntry:\n"
            "    c.execute(\"ATTACH DATABASE '%s' AS a\")\n    c.execute('CREATE TABLE a.t (v real)')\n"
            "    print('WROTE')\nexcept Exception as e:\n    print('REFUSED', type(e).__name__, e)\n"
            % (outside / "attached.db").as_posix())
    out = sandbox.run(code, {}, tmp_path / "sb", timeout_s=120)
    assert "REFUSED DatabaseError" in out.output and "run_python writes only in its own folder" in out.output, \
        out.text()
    assert not (outside / "attached.db").exists()


@pytest.mark.parametrize("given", ["'file:%s?mode=rwc'", "b'file:%s?mode=rwc'"])
def test_run_python_cannot_write_a_sqlite_uri_outside_its_folder(tmp_path, given):
    """L18, in run_python's sandbox, which shares the fence's lists: the same URI is refused by its own check, given as
    bytes too (the review of 0.3.63: its hook read only a str's URI, and on Windows only low integrity stopped it)."""
    from labharness import sandbox
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    target = (outside / "sneak.db").as_posix()
    code = ("import sqlite3\ntry:\n    c = sqlite3.connect(%s, uri=True)\n"
            "    c.execute('create table t (v real)'); c.commit()\n    print('WROTE')\n"
            "except Exception as e:\n    print('REFUSED', type(e).__name__, e)\n" % (given % target))
    out = sandbox.run(code, {}, tmp_path / "sb", timeout_s=120)
    assert "REFUSED PermissionError" in out.output and "run_python writes only in its own folder" in out.output, \
        out.text()
    assert not (outside / "sneak.db").exists()


FAKE_NETCDF4 = '''
"""A stand-in for netCDF4: its Dataset a class whose __init__ can't be replaced, as a compiled one's can't."""
OPENED = []


class _Compiled(type):
    def __setattr__(cls, name, value):
        if name == "__init__":
            raise TypeError("can't set attributes of built-in/extension type 'netCDF4._netCDF4.Dataset'")
        type.__setattr__(cls, name, value)


class Dataset(metaclass=_Compiled):
    def __init__(self, filename, mode="r", **kwargs):
        import os
        OPENED.append((os.path.abspath(filename), mode))   # where its compiled code would write

    def close(self):
        pass
'''


def _fake_netcdf4(tmp_path):
    fakes = tmp_path / "fakes"   # on PYTHONPATH (test_script_runs' folder fixture)
    (fakes / "netCDF4").mkdir(parents=True, exist_ok=True)
    (fakes / "netCDF4" / "__init__.py").write_text(FAKE_NETCDF4, encoding="utf-8")


def test_a_rehearsal_keeps_what_netcdf4_writes_in_its_own_folder(folder, tmp_path):
    """L19 (0.3.62's follow-up): netCDF4 writes in its own compiled code, and its Dataset's __init__ can't be
    replaced, so a rehearsal neither turned its file aside nor saw it. A subclass takes its place: its file is turned
    aside as h5py's are, and said."""
    from test_script_runs import script_runtime
    from simlab import build_virtual_lab
    _fake_netcdf4(tmp_path)
    write(folder, "w.py", SQLITE_OUT.replace("{write}", 'import netCDF4\nd = netCDF4.Dataset(os.path.join(here, '
                                                       '"x.nc"), "w")\nd.close()\n'
                                                       'assert "written-elsewhere" in netCDF4.OPENED[-1][0]'))
    rt = script_runtime(build_virtual_lab(seed=1), folder, tmp_path)
    out = rt.run_script("w.py", dry_run=True)
    assert "it ended by itself" in out and "problem:" not in out, out
    assert "it wrote x.nc, as the real run does" in out, out


def test_a_fenced_run_cannot_write_with_netcdf4_outside_its_folders(folder, tmp_path):
    """L19: a kept experiment's fenced process (its rehearsal here) never let netCDF4 write outside its folders unseen:
    the write is put to the fence's check before the library opens the file, and refused."""
    from simlab import build_virtual_lab
    _fake_netcdf4(tmp_path)
    outside = (tmp_path / "elsewhere" / "x.nc").as_posix()
    write(folder, "w.py", SQLITE_OUT.replace("{write}", 'import netCDF4\nnetCDF4.Dataset(%r, "w")\n'
                                                       'print("opened", netCDF4.OPENED)' % outside))
    lab = build_virtual_lab(seed=1)
    prep = scriptrun.as_kept(scriptrun.prepare(lab, "w.py", [folder], choose_python=_python))
    r = scriptrun.rehearse(lab, prep)
    assert not r.ok and any("its process refused: writing" in p and "x.nc" in p for p in r.problems), r.problems


# ------------------------------------------------------------------ class 1: setting up scripts without dead ends

def _waiting(rt, seconds=30):
    """The card waiting for a person (WebApprover), once it is up."""
    end = time.time() + seconds
    while time.time() < end:
        pending = rt.approver.pending_list()
        if pending:
            return pending[0]
        time.sleep(0.05)
    raise AssertionError("no card came up")


def _folder_runtime(tmp_path, pin=None):
    from labharness.accounts import OwnerPin
    from labharness.agent.approval import WebApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), WebApprover(timeout=30), tmp_path / "data")
    rt.home = tmp_path / "Kelvin"
    rt.home.mkdir()
    kept = []
    rt.scripts_folders = lambda: list(kept)
    rt.scripts_python = lambda: sys.executable
    rt.keep_scripts_folder = lambda f: (kept.append(f) or list(kept), [])
    rt.auto_report = "off"
    if pin:
        rt.owner = OwnerPin(tmp_path / "Kelvin")
        rt.owner.set(pin)
    return rt, kept


@pytest.mark.parametrize("given, said", [
    ("", "give the folder's full path"),
    ("scripts", "give the folder's full path"),
    ("{tmp}/nowhere", "does not exist"),
    ("{tmp}/scripts/sweep.py", "is a file: give the folder it is in"),
    ("{root}", "is a drive's root"),
    ("{home}", "is the home folder"),
    ("{tmp}/Kelvin", "is Kelvin's own folder"),
    ("{tmp}/data", "is Kelvin's own folder"),
])
def test_a_scripts_folder_an_agent_asks_for_is_checked_before_anyone_is_asked(tmp_path, given, said):
    """The class of Y069/F014 (Alex, Aisha): an agent can now ask for the lab's scripts folder itself; what can't be
    one is said at once, and nobody is asked."""
    from pathlib import Path
    rt, kept = _folder_runtime(tmp_path)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "sweep.py").write_text("x = 1\n")
    (tmp_path / "data").mkdir(exist_ok=True)
    folder = given.format(tmp=tmp_path.as_posix(), root=Path(tmp_path.anchor).as_posix(), home=Path.home().as_posix())
    out = rt.add_scripts_folder(folder)
    assert out.startswith("not added: ") and said in out, out
    assert rt.approver.pending_list() == [] and kept == []


def test_an_agent_adds_the_labs_scripts_folder_on_one_card_and_runs_its_script(tmp_path):
    """Alex's journey (Y069): as an MCP agent he couldn't say where his scripts live, so 'run your lab's own scripts'
    needed a person in Settings first. add_scripts_folder asks once, on a card that says what is in the folder and
    that each run still asks; with a yes, run_script finds his script there."""
    rt, kept = _folder_runtime(tmp_path)
    scripts = tmp_path / "lab_scripts"
    scripts.mkdir()
    (scripts / "simple.py").write_text(SIMPLE, encoding="utf-8")
    assert rt.run_script("simple.py").startswith("script not run: ") and "add_scripts_folder" in \
        rt.run_script("simple.py")
    box = {}
    t = threading.Thread(target=lambda: box.update(said=rt.add_scripts_folder(str(scripts))), daemon=True)
    t.start()
    card = _waiting(rt)
    assert card["title"] == "Let run_script run the scripts in %s?" % scripts.resolve(), card
    assert "In it: 1 Python file: simple.py" in card["items"], card["items"]
    assert any(i.startswith("Nothing runs now: each run of one of its scripts still asks a person")
               for i in card["items"]), card["items"]
    assert rt.answer(card["id"], True, "human (portal)", "portal")
    t.join(30)
    assert box["said"].startswith("added %s to the lab's scripts folders" % scripts.resolve()), box
    assert kept == [str(scripts.resolve())]
    assert rt.add_scripts_folder(str(scripts)).endswith("is one of the lab's scripts folders already: run_script runs "
                                                        "the scripts in it")
    t = threading.Thread(target=lambda: box.update(ran=rt.run_script("simple.py")), daemon=True)
    t.start()
    run_card = _waiting(rt)
    assert run_card["title"].startswith("Run script simple.py"), run_card
    rt.answer(run_card["id"], True, "human (portal)", "portal")
    t.join(120)
    assert "done" in box["ran"], box


def test_a_scripts_folder_takes_the_owners_pin_and_says_so_up_front(tmp_path):
    """Aisha (F014/Y082) met the owner's PIN only after the fact. Where the owner's PIN is set, the card says up
    front that its yes takes it, naming the owner; a yes without it is refused, naming the owner; with it, added."""
    rt, kept = _folder_runtime(tmp_path, pin="2468")
    scripts = tmp_path / "lab_scripts"
    scripts.mkdir()
    box = {}
    t = threading.Thread(target=lambda: box.update(said=rt.add_scripts_folder(str(scripts))), daemon=True)
    t.start()
    card = _waiting(rt)
    assert "This yes takes the lab owner's PIN (the lab owner, who set it): it widens what Kelvin may run" in \
        card["items"], card["items"]
    with pytest.raises(PermissionError, match=r"this needs the lab owner's PIN \(the lab owner, who set it\)"):
        rt.answer(card["id"], True, "human (portal)", "portal")
    with pytest.raises(PermissionError, match="not the lab owner's PIN"):
        rt.answer(card["id"], True, "human (portal)", "portal", pin="1111")
    assert rt.answer(card["id"], True, "human (portal)", "portal", pin="2468")
    t.join(30)
    assert box["said"].startswith("added ") and kept == [str(scripts.resolve())], box


def test_a_kelvin_wired_by_the_builder_alone_keeps_an_added_folder_for_its_run(tmp_path):
    """Y069, as round 4's own harness met it: a runtime wired by the builder alone (neither the app's Settings nor
    kelvin-mcp's list) answered 'this Kelvin keeps no scripts folder that way'. It keeps one for its run; and one whose
    folders are kept where its keeper doesn't write never says a folder was added that run_script won't look in."""
    from labharness.agent.approval import WebApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), WebApprover(timeout=30), tmp_path / "data")
    scripts = tmp_path / "lab_scripts"
    scripts.mkdir()
    box = {}
    t = threading.Thread(target=lambda: box.update(said=rt.add_scripts_folder(str(scripts))), daemon=True)
    t.start()
    rt.answer(_waiting(rt)["id"], True, "human (portal)", "portal")
    t.join(30)
    assert box["said"].startswith("added ") and rt.scripts_folders() == [str(scripts.resolve())], box
    other = tmp_path / "other"
    other.mkdir()
    rt.scripts_folders = lambda: [str(scripts)]   # kept elsewhere (a test's own, or a Settings not wired to it)
    t = threading.Thread(target=lambda: box.update(said=rt.add_scripts_folder(str(other))), daemon=True)
    t.start()
    rt.answer(_waiting(rt)["id"], True, "human (portal)", "portal")
    t.join(30)
    assert box["said"].startswith("not added: this Kelvin's scripts folders are kept elsewhere"), box


def test_a_folder_inside_a_scripts_folder_is_one_already_and_asks_nobody(tmp_path):
    """The review of 0.3.63: add_scripts_folder matched the lab's folders exactly, so lab_scripts/iv inside the lab's
    lab_scripts got a card (the owner's PIN where one is set), then was folded away and answered 'not added: ... kept
    elsewhere', though run_script already ran iv/sweep.py through lab_scripts. Inside one, it is one already: no card."""
    rt, kept = _folder_runtime(tmp_path)
    scripts = tmp_path / "lab_scripts"
    (scripts / "iv").mkdir(parents=True)
    kept.append(str(scripts.resolve()))
    out = rt.add_scripts_folder(str(scripts / "iv"))
    assert out == "%s is in %s, one of the lab's scripts folders already: run_script runs the scripts in it" % (
        (scripts / "iv").resolve(), scripts.resolve()), out
    assert rt.approver.pending_list() == [] and kept == [str(scripts.resolve())]


@pytest.mark.parametrize("folder, said", [
    ("{root}", "is a drive's root"),
    ("{home}", "is the home folder"),
    ("{tmp}/Kelvin", "is Kelvin's own folder"),
    ("{tmp}", "is Kelvin's own folder, or holds it"),
])
def test_one_rule_says_which_folders_can_be_the_labs_scripts_folders(tmp_path, folder, said):
    """The review of 0.3.63: whether a folder may be a scripts folder was decided twice. add_scripts_folder refused a
    drive's root, the home folder and Kelvin's own; Settings → Add folder and kelvin-mcp's --scripts took C:\\ or ~, so
    run_script would run any .py under them. Settings' folder_problem is the one rule; each way in asks it. A folder a
    person made inside Kelvin's for the lab's scripts stays theirs, as Settings always took it."""
    from pathlib import Path
    from labharness.web.settings import Settings, folder_problem
    rt, kept = _folder_runtime(tmp_path)
    (tmp_path / "Kelvin" / "lab scripts").mkdir()
    path = folder.format(tmp=tmp_path.as_posix(), root=Path(tmp_path.anchor).as_posix(), home=Path.home().as_posix())
    own = rt.kelvin_folders()
    assert folder_problem(str(tmp_path / "Kelvin" / "lab scripts"), own) is None
    assert said in (folder_problem(path, own) or ""), folder_problem(path, own)
    assert said in rt.add_scripts_folder(path)                      # an agent's card: never shown
    settings = Settings(tmp_path / "Kelvin" / "settings.json")
    with pytest.raises(ValueError, match=re.escape(said)):           # Settings → Add folder (the portal passes its own)
        settings.add_lab_scripts(path, own=own)
    assert settings.lab_scripts in (None, [])
    if importlib.util.find_spec("mcp") is not None:                # kelvin-mcp --scripts: left out, and said
        from labharness.agent.server import lab_scripts
        notes = lab_scripts(rt, [path], settings)
        assert rt.scripts_folders() == [] and any(said in n for n in notes), notes


def test_no_scripts_folder_says_how_this_kelvin_adds_one(tmp_path):
    """The review of 0.3.63 (Y069/F014's dead end): survey_scripts with no folders, and run_script of a package that is
    itself the scripts folder, sent an agent to Settings alone; over MCP it has none, and add_scripts_folder now asks
    a person for one. Both say how this Kelvin adds one (scripts_added)."""
    from test_module_scripts import nvpulse
    rt, kept = _folder_runtime(tmp_path)
    survey = rt.survey_scripts("")
    assert survey.startswith("not read: this lab has no scripts folders yet") and rt.scripts_added in survey, survey
    lab = tmp_path / "lab"
    package = nvpulse(lab)
    kept.append(str(package))                                       # the package itself is the scripts folder
    said = rt.run_script("", module="nvpulse")
    assert "is the scripts folder" in said and rt.scripts_added in said, said
    rt.scripts_added = "a person starts kelvin-mcp with --scripts <folder>, or add_scripts_folder asks for one"
    said = rt.run_script("", module="nvpulse")
    assert rt.scripts_added in said and "Settings" not in said, said
    kept.clear()
    survey = rt.survey_scripts("")
    assert rt.scripts_added in survey and "Settings" not in survey, survey


def test_a_no_adds_nothing(tmp_path):
    """A person's no on the card: nothing is kept, and the agent hears why."""
    rt, kept = _folder_runtime(tmp_path)
    scripts = tmp_path / "lab_scripts"
    scripts.mkdir()
    box = {}
    t = threading.Thread(target=lambda: box.update(said=rt.add_scripts_folder(str(scripts))), daemon=True)
    t.start()
    rt.answer(_waiting(rt)["id"], False, "human (portal)", "portal")
    t.join(30)
    assert box["said"].startswith("not added: ") and kept == []


def test_kelvin_mcp_starts_with_the_labs_own_scripts_folders_and_keeps_one_added(tmp_path, monkeypatch):
    """Y069: kelvin-mcp took its scripts folders only from --scripts; with none it ran none, though the Kelvin app's
    Settings named the lab's. It starts with those, and a folder added on a card is kept there too."""
    pytest.importorskip("mcp")
    from labharness.agent.server import lab_scripts
    from labharness.web.settings import Settings
    rt, _ = _folder_runtime(tmp_path)
    settings = Settings(tmp_path / "Kelvin" / "settings.json")
    scripts = tmp_path / "lab_scripts"
    scripts.mkdir()
    settings.add_lab_scripts(str(scripts))
    lab_scripts(rt, [], settings)                                       # kelvin-mcp with no --scripts
    assert rt.scripts_folders() == [str(scripts)], rt.scripts_folders()
    assert "add_scripts_folder" in rt.scripts_added
    other = tmp_path / "more_scripts"
    other.mkdir()
    folders, _ = rt.keep_scripts_folder(str(other))
    assert folders == [str(scripts), str(other)] and rt.scripts_folders() == folders
    assert Settings(tmp_path / "Kelvin" / "settings.json").lab_scripts == folders   # for its next start, and the app's
    named = tmp_path / "named"
    named.mkdir()
    lab_scripts(rt, [str(named)], settings)                             # --scripts names them: only those
    assert rt.scripts_folders() == [str(named)]


HAND = '''
from kelvin import lab, action, record

V_STOP = 0.5   # top of the sweep, V


@action("scan", main=True)
def scan():
    for v in [0.0, 0.25, V_STOP]:
        lab.set("smu.V", v)
        record(V=v, X=lab.get("lockin.X"))
    lab.set("smu.V", 0.0)
'''


def test_aishas_experiment_without_a_vi_is_saved_kept_and_run(tmp_path, folder):
    """Aisha's journey (F162, Q212, F014): save_experiment said 'not saved: a new experiment is checked against the VI
    it translates: give vi', though its description made vi optional. An experiment written by hand is checked by the
    same rules against no VI, kept on a person's card that says it has no VI, and run by its name."""
    from test_lab_experiments import person
    from test_script_runs import script_runtime
    from labharness import expstore
    from simlab import build_virtual_lab
    rt = script_runtime(build_virtual_lab(seed=1), folder, tmp_path, timeout=30)
    rt.experiments = expstore.Store(tmp_path / "experiments")
    said = rt.save_experiment("vna-power-sweep", HAND)
    m = re.search(r"draft (d[0-9]{8}-[0-9]{6}-[0-9a-f]{6})", said)
    assert m and "nothing blocks keeping it" in said, said
    asked = person(rt)
    assert rt.keep_experiment(m.group(1), "vna-power-sweep").startswith("kept"), asked
    assert "written without a VI (save_experiment)" in asked[0] and "it sets smu.V" in asked[0], asked[0]
    # every view of it says so, never "from ?" (the review of 0.3.63: only the keep card did)
    listed = rt.experiments_view()
    assert "vna-power-sweep: version 1 (" in listed and listed.endswith("written by hand, without a VI"), listed
    assert rt.experiments_view("vna-power-sweep").startswith("vna-power-sweep, written by hand, without a VI\n")
    assert "from ?" not in listed + rt.experiments_view("vna-power-sweep")
    assert "done" in rt.run_script("vna-power-sweep")
    bad = rt.save_experiment("raw-one", HAND + "\nimport os\n")
    assert bad.startswith("not saved") and "imports os" in bad, bad   # the same rules, without a VI too


# ------------------------------------------------------------------ class 2: a client API for a person's own Python

class _Portal(object):
    """The portal on a test client, with urllib's urlopen routed to it: labharness.client talks to it as to the
    Kelvin app on this computer."""

    def __init__(self, rt, tmp_path, monkeypatch):
        pytest.importorskip("starlette")
        import io
        import urllib.error
        from starlette.testclient import TestClient
        from test_web import Scripted
        from labharness import client as kclient
        from labharness.web.app import create_app
        from labharness.web.settings import Settings
        from labharness.web.store import ChatStore
        self.settings = Settings(tmp_path / "settings.json")
        self.app = create_app(rt, self.settings, ChatStore(tmp_path / "chats"), hosts=["testserver"],
                              providers={"scripted": Scripted([])})
        self.http = TestClient(self.app)
        test = self.http

        class Answer(object):
            def __init__(self, r):
                self.status, self._body = r.status_code, r.content

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(request, timeout=None):
            path = request.full_url.split("testserver", 1)[1]
            r = test.request(request.get_method(), path, content=request.data,
                             headers={k: v for k, v in request.header_items()})
            if r.status_code >= 400:
                raise urllib.error.HTTPError(request.full_url, r.status_code, "", {}, io.BytesIO(r.content))
            return Answer(r)
        monkeypatch.setattr(kclient.urllib.request, "urlopen", urlopen)
        self.kelvin = kclient.Kelvin(url="http://testserver", key=self.settings.client_key, timeout=30)

    def __enter__(self):
        self.http.__enter__()
        return self

    def __exit__(self, *a):
        return self.http.__exit__(*a)


def _client_runtime(tmp_path):
    from labharness.agent.approval import WebApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(seed=1), WebApprover(timeout=60), tmp_path / "data")
    rt.auto_report = "off"
    return rt


def _answers(rt, yes=True, stop=None):
    """A person at the portal who answers each card as it comes (rt.answer, as the Approve button does)."""
    stop = stop or threading.Event()
    shown = []

    def run():
        while not stop.is_set():
            for card in rt.approver.pending_list():
                if card["id"] not in [c["id"] for c in shown]:
                    shown.append(card)
                    rt.answer(card["id"], yes, "human (portal)", "portal")
            time.sleep(0.05)
    threading.Thread(target=run, daemon=True).start()
    return shown, stop


IV = {"plan": "iv_from_python", "setup": {"smu.output": "on"},
      "sweep": {"smu.V": {"from": 0, "to": 0.5, "points": 3}}, "measure": ["smu.I"],
      "after": {"smu.V": 0, "smu.output": "off"}}


def test_aishas_own_python_runs_a_scan_reads_it_and_queues_the_night(tmp_path, monkeypatch):
    """Aisha's journey (Q211, Y082): driving the lab from her own Python only worked by sending tool calls; she asked
    for a documented local client for plans, the queue, results and the catalog, its approvals going to the person in
    the portal. labharness.client runs a scan as her Run would (its card answered in the portal), waits for it, reads
    its data and the catalog, and queues and starts the night, every change hers in the record."""
    rt = _client_runtime(tmp_path)
    with _Portal(rt, tmp_path, monkeypatch) as portal:
        k = portal.kelvin
        shown, stop = _answers(rt)
        try:
            done = k.run(IV)
            assert done["status"] == "done" and done["run_id"], done
            assert shown and shown[0]["title"].startswith("Run the queue: 1 scan"), shown
            data = k.data(done["run_id"])
            assert len(data["rows"]) == 3 and data["meta"]["status"] == "done", data["meta"]
            assert done["run_id"] in [r["run_id"] for r in k.runs()]
            assert "iv_from_python" in k.tool("find_runs")
            csv = k.export(done["run_id"], "csv")
            assert b"V" in csv.splitlines()[0], csv[:200]
            assert k.add(dict(IV, plan="night_1")).startswith("added")
            assert k.add("step: settle\nwait: 5").startswith("added")
            assert k.start().startswith("queue started")
            q = k.wait(timeout=120)
            assert q["state"] == "idle" and [i["status"] for i in q["items"]][-2:] == ["done", "done"], q
            assert k.save_queue("night").startswith("saved 3 items as night.yaml")
        finally:
            stop.set()
    added = [e for e in rt.gate.log.events() if e.get("type") == "queue_add"]
    assert added and all(e.get("by") == "human (python)" for e in added), added
    starts = [e for e in rt.gate.log.events() if e.get("type") == "queue_start"]
    assert starts and all(e.get("by") == "human (python)" for e in starts), starts


def test_a_declined_card_is_a_client_error_and_nothing_runs(tmp_path, monkeypatch):
    """The person's no in the portal reaches the client as an error in their words; nothing runs."""
    from labharness.client import KelvinError
    rt = _client_runtime(tmp_path)
    with _Portal(rt, tmp_path, monkeypatch) as portal:
        shown, stop = _answers(rt, yes=False)
        try:
            with pytest.raises(KelvinError, match="declined"):
                portal.kelvin.run(IV)
        finally:
            stop.set()
    assert rt.queue.items == [] and not rt.runs_index(5)


@pytest.mark.parametrize("method, path, body", [
    ("POST", "/api/approvals/r1-abc", {"approve": True}),
    ("POST", "/api/mode", {"mode": "auto"}),
    ("POST", "/api/owner-pin", {"pin": "1234"}),
    ("POST", "/api/hands", {"on": False}),
    ("POST", "/api/settings", {"instructions": "x"}),
    ("POST", "/api/instruments/smu/limits", {"V": [0, 100]}),
    ("POST", "/api/instruments/scripts-folder", {"add": "C:/x"}),
    ("POST", "/api/safe", {}),
    ("GET", "/api/lab", None),
    ("POST", "/api/library", {"op": "run", "id": "x"}),
    ("POST", "/api/queue", {"op": "remove", "item": "1"}),
    ("POST", "/api/queue", {"op": "edit", "item": "1", "text": "step: x\nwait: 1"}),
    ("POST", "/api/tools/set_value", {"args": {"instrument": "smu", "parameter": "V", "value": 5}}),
    ("POST", "/api/tools/read_web_page", {"args": {"url": "https://example.com"}}),
    ("POST", "/api/tools/survey_scripts", {"args": {}}),
])
def test_the_client_key_never_answers_a_card_or_widens_the_lab(tmp_path, monkeypatch, method, path, body):
    """The class's safety side: the client acts as the person through the same gate, never as their hand on the
    portal. With the client key, every route that answers a card, turns auto mode on, takes the owner's PIN, locks or
    unlocks Hands on, changes a setting, a limit or an instrument, or calls a tool that changes the lab or reads text
    that steers Kelvin, is refused."""
    rt = _client_runtime(tmp_path)
    with _Portal(rt, tmp_path, monkeypatch) as portal:
        r = portal.http.request(method, path, json=body, headers={"X-Kelvin-Client": portal.settings.client_key})
    assert r.status_code == 403, (r.status_code, r.text)


def test_the_client_key_is_for_a_program_on_this_computer(tmp_path, monkeypatch):
    """A wrong key is refused, and so is the right one from a web page (an Origin): the key is a program's."""
    rt = _client_runtime(tmp_path)
    with _Portal(rt, tmp_path, monkeypatch) as portal:
        key = portal.settings.client_key
        assert portal.http.get("/api/queue", headers={"X-Kelvin-Client": key}).status_code == 200
        assert portal.http.get("/api/queue", headers={"X-Kelvin-Client": "wrong"}).status_code == 401
        page = portal.http.get("/api/queue", headers={"X-Kelvin-Client": key, "Origin": "http://testserver"})
        assert page.status_code == 403 and "not a web page" in page.json()["error"]
        listed = portal.kelvin.tools()
        names = {t["name"] for t in listed}
        assert {"find_runs", "query_runs", "describe_run", "get_run_data", "lab_status"} <= names, names
        assert not names & {"set_value", "run_plan", "queue_start", "read_web_page", "survey_scripts", "run_script"}
    assert key and key != portal.settings.access_key


def test_the_tools_say_what_needs_a_person_and_the_owner_up_front(tmp_path):
    """F014/Y082 (Aisha): what needs the owner was met after the fact, and save_experiment's description made vi
    optional while it was refused. The tools an agent reads say it before the call: add_scripts_folder's card and the
    owner's PIN, save_experiment without a VI, queue_save keeping the whole sequence."""
    pytest.importorskip("mcp")
    import anyio
    from mcp import Client
    from labharness.agent.server import build_server
    rt = _client_runtime(tmp_path)

    async def described():
        async with Client(build_server(rt)) as client:
            return {t.name: " ".join((t.description or "").split()) for t in (await client.list_tools()).tools}
    tools = anyio.run(described)
    assert "the yes takes it (the owner's, once)" in tools["add_scripts_folder"], tools["add_scripts_folder"]
    assert "without vi, an experiment written by hand" in tools["save_experiment"], tools["save_experiment"]
    assert "every item in order, whatever it is doing" in tools["queue_save"], tools["queue_save"]
