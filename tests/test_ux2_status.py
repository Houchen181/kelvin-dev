"""Ten simulated researchers on Kelvin 0.3.59 (2026-12-22), second round, on lab_status, the wording of Hands on the
sample and Bring to safe, kelvin_help's retrieval, docs/safety.md and tool argument names: a field still ramping down
after Bring to safe with no mark, stars read as the lab's state, a stale after-stop card and an old alarm on top of
every lab_status, a host program's note in a microwave lab, a field "that doesn't touch the sample", one refusal
repeated for each drive, a laser question kelvin_help didn't answer, a dense safety.md, and save_sequence's argument."""
import re

import pytest

from labharness import ScriptedApprover
from simlab import build_virtual_lab


def runtime(tmp_path, answers=(), lab=None):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    return LabRuntime(lab or build_virtual_lab(seed=1), ScriptedApprover(list(answers) or [True] * 50),
                      tmp_path / "data", None)


def away_line(status):
    """lab_status's verdict line: what is away from safe now, or that nothing is."""
    [line] = [x for x in status.splitlines() if x.startswith(("away from safe now: ", "nothing is away from safe now"))]
    return line


# ------------------------------------------------------------------- F035, F064, F121: what is away from safe now

def test_a_field_still_ramping_down_after_bring_to_safe_is_said_and_starred(tmp_path):
    """F035, Prof. Adeyemi: two minutes after Bring to safe said "still on: magnet.B 0 T (B_actual 480 mT)", lab_status
    showed "magnet: B 0 T, rate 0.2 T/min*, B_actual 326.3 mT" with no star and no "still on" line, as Bring to safe
    had closed the after-stop card."""
    rt = runtime(tmp_path)
    assert rt.gate.set("magnet", "B", 0.5).ok
    said = rt.bring_to_safe("Folake (portal)")
    assert said[-1].startswith("still on: magnet.B 0 T (B_actual ") and rt.incident is None   # the card is gone
    status = rt.lab_status()
    field = re.search(r"B_actual (\d+(\.\d+)?) mT", status).group(0)
    assert away_line(status).startswith("away from safe now: magnet.B 0 T (%s)" % field)
    [magnet] = [x for x in status.splitlines() if x.startswith("magnet: ")]
    assert field + "*" in magnet and "B 0 T," in magnet                     # the reading is away, its set point at safe


def test_a_field_held_up_by_a_rate_of_0_after_bring_to_safe_says_it_cant_move(tmp_path):
    """Review: Bring to safe said "magnet.rate is 0 T/min, so magnet.B can't move" and closed the card; the next
    lab_status said only "away from safe now: magnet.B 0 T (B_actual 1 T)", as of a field on its way down."""
    rt = runtime(tmp_path)
    assert rt.gate.set("magnet", "B", 1.0).ok and rt.gate.set("magnet", "rate", 0).ok
    said = rt.bring_to_safe("Folake (portal)")
    assert "magnet.rate is 0 T/min, so magnet.B can't move" in said[-1] and rt.incident is None
    assert away_line(rt.lab_status()).startswith(
        "away from safe now: magnet.B 0 T (B_actual 1 T; magnet.rate is 0 T/min, so magnet.B can't move: set "
        "magnet.rate first)")


def test_the_stars_are_explained_above_the_values_and_settings_that_act_on_nothing_are_not_the_labs_state(tmp_path):
    """F064, Prof. Adeyemi, and F121, Mei: a PI asking "is anything away from safe?" saw "setpoint 1.6 K*" with the
    heater off, "compliance_I 100 µA*" with the output off and "rate 0.2 T/min*", but no star on a field still at
    326 mT; a beginner had no verdict at all, and the stars were explained only on the last line."""
    rt = runtime(tmp_path)
    status = rt.lab_status()
    lines = status.splitlines()
    line = away_line(status)
    assert line.startswith("nothing is away from safe now: no output reaches the sample")
    assert lines.index(line) == 1                                           # the verdict first (Mei, F110)
    stars = next(x for x in lines if x.startswith("a * below marks what is away from safe, as the first line counts "
                                                   "it"))   # a line of its own, as one is marked
    assert lines.index(stars) < lines.index(next(x for x in lines if x.startswith("smu: ")))   # above the values
    # 0.3.63, one meaning of "at safe": the * marks what the verdict counts; what acts on nothing now (a current limit,
    # a rate, a cryostat at base with its heater off) is never starred, and a level whose switch is off says so
    assert "compliance_I 100 µA," in status and "setpoint 1.6 K," in status and "rate 0.2 T/min," in status
    assert "power -30 dBm (not applied)" in status
    assert not lines[-1].startswith("* = ")                                  # no longer only at the bottom
    assert rt.gate.set("smu", "output", True).ok and rt.gate.set("smu", "V", 0.3).ok
    assert rt.gate.set("tc", "heater_range", "low").ok
    line = away_line(rt.lab_status())
    assert line.startswith("away from safe now: smu.V 300 mV, smu.output on, tc.heater_range low, tc.setpoint 1.6 K")
    for setting in ("compliance_I", "magnet.rate", "vna.power"):              # how a drive is applied, or its RF off
        assert setting not in line.partition(";")[0]


def test_nothing_away_is_never_said_of_an_instrument_kelvin_did_not_read(tmp_path):
    """The verdict never says "nothing is on" for drives it couldn't read: those are named as not known."""
    rt = runtime(tmp_path)
    rt.lab_status()
    with rt._status_lock:
        rt._status["smu"] = dict(rt._status["smu"], output="ERROR: no answer")
    line = away_line("\n".join([rt._away_line()]))
    assert line.startswith("nothing is away from safe now") and "by what Kelvin could read" in line
    assert "not known (not read now): smu.output" in line


def test_the_verdict_never_reads_an_instrument_a_run_holds_by_its_values_from_before(tmp_path):
    """Review: during a run lab_status said "nothing is away from safe now" from smu's kept values (output off, read
    before the run's setup switched it on), while the source was on at 150 mV: an instrument not read now is not
    known, never all clear."""
    import threading
    rt = runtime(tmp_path)
    rt.lab_status()                                                          # kept: smu's output off
    holding, done = threading.Event(), threading.Event()

    def run():                                                               # a run's setup, holding smu
        with rt.lock:
            with rt.lock.only(["smu"]):
                rt.lab.instruments["smu"].write("output", True)
                rt.lab.instruments["smu"].write("V", 0.15)
                holding.set()
                done.wait(10)
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    try:
        assert holding.wait(10)
        status = rt.lab_status()
        assert "smu (not read now: it is in use" in status
        line = away_line(status)
        assert not line.startswith("nothing is away from safe now: no output reaches the sample, and no set point, "
                                   "field or position is away from its safe value;"), line
        assert line.endswith("by what Kelvin could read; not known (not read now): smu")
    finally:
        done.set()
        worker.join(10)


# ------------------------------------------------------------------- F143: the old after-stop card and alarm

def test_an_old_alarm_and_the_after_stop_card_say_when_they_are_from_and_what_they_are(tmp_path):
    """F143, Tomás: hours after a wait gave up at 12 K and a Stop, the queue later finished cleanly, yet every
    lab_status still began with the alarm and "AFTER THE STOP ... still on: tc.heater_range medium, tc.setpoint 2 K",
    with nothing saying how old either was, while lockin.amplitude 10 mV (switched on later) wasn't on the card."""
    rt = runtime(tmp_path)
    rt.monitor.from_gate("stall", "tc.setpoint", "tc.setpoint: T_sample has not got closer to 12 K for 10.0 min")
    assert rt.gate.set("tc", "heater_range", "low").ok
    rt.incident = {"kind": "stop", "at": "2026-12-22T19:57:03", "by": "agent", "outputs": [],
                   "on": ["tc.heater_range low"], "away": [], "runs": [], "queue": [], "alarms": [], "watches": {},
                   "unattended": False, "safe": []}
    assert rt.gate.set("lockin", "amplitude", 0.01).ok                       # switched on after the stop
    status = rt.lab_status()
    [alarm] = [x for x in status.splitlines() if x.startswith("ALARM: ")]
    assert re.search(r"; up since \d\d:\d\d, and it stays until a person says Got it", alarm)
    [card] = [x for x in status.splitlines() if x.startswith("AFTER THE STOP")]
    assert re.match(r"AFTER THE STOP at (2026-12-22 )?19:57 \(the person sees this in the portal until they dismiss "
                    r"it or press Bring to safe\): of what it left on, still on: tc.heater_range low$", card)
    assert "lockin.amplitude 10 mV" in away_line(status)                    # the whole picture is the verdict's


def test_an_alarm_from_another_day_says_its_day_and_a_repeat_its_first_and_last_time(tmp_path):
    """Review: a wait that gave up at 23:40 two days before, kept across a restart, read "up since 23:40" (last
    night?), and an alarm that went up at 02:13, cleared and came back at 02:31 read "(2 times); up since 02:13"."""
    import time
    rt = runtime(tmp_path)
    rt.monitor.from_gate("stall", "tc.setpoint", "tc.setpoint: T_sample has not got closer to 12 K for 10.0 min")
    [alarm] = rt.monitor.active()
    day = time.localtime(time.time() - 2 * 86400)
    alarm.raised = time.mktime(tuple(day[:3]) + (23, 40, 0, 0, 0, -1))      # restored from alarms.json
    on = time.strftime("%Y-%m-%d", day)
    [line] = [x for x in rt.lab_status().splitlines() if x.startswith("ALARM: ")]
    assert "; up since %s 23:40, and it stays until a person says Got it" % on in line, line
    alarm.count, alarm.last = 2, alarm.raised + 18 * 60
    [line] = [x for x in rt.lab_status().splitlines() if x.startswith("ALARM: ")]
    assert "; went up 2 times, first at %s 23:40, last at %s 23:58, and it stays" % (on, on) in line, line
    assert "up since" not in line


# ------------------------------------------------------------------- F130, F121: the LightField note, whom it concerns

def test_the_lightfield_note_says_it_concerns_only_a_lab_with_that_camera(tmp_path, monkeypatch):
    """F130, Priya, and F121, Mei: lab_status in a microwave lab ended with "LightField is installed here ...: Kelvin
    drives its camera and spectrograph as an instrument", which meant nothing to them (a note about this computer)."""
    rt = runtime(tmp_path)
    monkeypatch.setattr("labharness.lightfield.root", lambda: str(tmp_path / "LightField"))
    monkeypatch.setattr("labharness.agent.runtime.sys.platform", "win32")
    assert "LightField is installed here" not in rt.lab_status()   # not the lab's state: only with detail (F110)
    status = rt.lab_status(detail=True)
    assert "LightField is installed here" in status
    assert "Princeton Instruments' camera and spectrograph software" in status
    assert "no instrument of this lab uses it. Only for a lab with that camera" in status
    assert "a lab without it can leave this" in status


# ------------------------------------------------------------------- F137, F135: Hands on the sample's words

def test_hands_on_says_a_field_stays_as_it_is_not_that_it_doesnt_touch_the_sample(tmp_path):
    """F137, Sam, and F135, Prof. Adeyemi: with 1 T on the magnet, Hands on the sample said "kept as they are (they
    don't touch the sample): tc, magnet, counter", in a report a safety review reads; a field acts on the sample."""
    rt = runtime(tmp_path)
    assert rt.gate.set("magnet", "B", 1.0).ok and rt.gate.set("smu", "output", True).ok
    lines = rt.hands_on("Sam (portal)")
    assert not any("don't touch the sample" in line for line in lines)
    [kept] = [line for line in lines if line.startswith("kept as they are")]
    assert kept == ("kept as they are (the sample's surroundings and meters: Hands on the sample changes no "
                    "temperature or field): tc, magnet, counter; still away from safe among them: magnet.B 1 T "
                    "(B_actual 1 T)")
    assert rt.lab.read("magnet", "B") == 1.0 and rt.lab.read("smu", "output") is False   # as before: only words


def test_a_plans_refusal_under_hands_on_says_its_reason_once_for_every_drive(tmp_path):
    """F135, Prof. Adeyemi: a plan under Hands on the sample was refused with one sentence said three times over,
    for lockin.amplitude, smu.output and smu.V."""
    rt = runtime(tmp_path)
    rt.hands_on("Folake Adeyemi")
    said = rt.run("plan: gate_sweep\nsetup: {smu.output: on, lockin.amplitude: 0.01}\n"
                  "sweep: {smu.V: {from: 0, to: 1, step: 0.5}}\nmeasure: [smu.I]\n")
    assert said.count("has hands on the sample") == 1, said
    assert re.search(r"refused: smu.output, lockin.amplitude, smu.V: Folake Adeyemi has hands on the sample \(since "
                     r"[^)]+\), so nothing moves away from safe until anyone unlocks it with Unlock… under the "
                     r"portal's top bar \(no lab "
                     r"owner's PIN is set\)", said), said   # 0.3.63: who unlocks, said (F034, F343)
    assert rt.lab.read("smu", "output") is False and rt.lab.read("lockin", "amplitude") == 0


def test_refusals_fold_only_where_they_say_the_same():
    """The fold names each drive once and keeps every refusal that says something else as it was."""
    from labharness.gate import fold_refusals
    assert fold_refusals(["a.x: held", "interlock: b.y needs c.z < 1", "a.y: held", "a.z: limits"]) == [
        "a.x, a.y: held", "interlock: b.y needs c.z < 1", "a.z: limits"]
    assert fold_refusals(["smu.V: beyond 5 V"]) == ["smu.V: beyond 5 V"] and fold_refusals([]) == []
    assert fold_refusals(["a.x, a.y: held", "interlock: b.y", "a.x, a.y, b.z: held"]) == [
        "a.x, a.y, b.z: held", "interlock: b.y"]                            # folded already: folded again


def test_a_queues_refusal_under_hands_on_says_its_reason_once_with_its_on_abort_drives(tmp_path):
    """Review: a queue whose plan's on_abort sets a drive the plan doesn't was refused under Hands on the sample with
    the same sentence twice, "smu.output, smu.V: ..." and "smu.output, smu.V, lockin.amplitude: ...": its two
    approvals' lists, each folded, were merged by whole lines."""
    rt = runtime(tmp_path)
    rt.queue_add("plan: q1\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 1, step: 0.5}}\nmeasure: [smu.I]\n"
                 "on_abort: {lockin.amplitude: 0.01}\n")
    rt.hands_on("Folake Adeyemi")
    said = rt.queue_start()
    assert said.count("has hands on the sample") == 1, said
    assert "\nsmu.output, smu.V, lockin.amplitude: Folake Adeyemi has hands on the sample (since " in said, said


# ------------------------------------------------------------------- F104: kelvin_help on one of this lab's instruments

def ask_help(rt, question):
    import anyio
    from mcp import Client
    from labharness.agent.server import build_server

    async def ask():
        async with Client(build_server(rt)) as client:
            return (await client.call_tool("kelvin_help", {"question": question})).content[0].text
    return anyio.run(ask)


def test_kelvin_help_sends_a_question_about_this_labs_laser_to_its_own_rules(tmp_path):
    """F104, Erik: kelvin_help('How is the laser protected? Who approves laser changes and what does the lab watch on
    T_sample do?') gave Protect this device… and the Lab panel, nothing of this lab's auto: never or its watch, which
    describe_instrument laser lists."""
    rt = runtime(tmp_path)
    said = ask_help(rt, "How is the laser protected? Who approves laser changes and what does the lab watch on "
                        "T_sample do?")
    first = said.split("\n\n")[0]   # 0.3.64: a note under the line that acts, in fewer words
    assert "\n- describe_instrument laser has this lab's own rules for laser" in first
    assert "auto range" in first and "lab watches" in first
    assert "describe_instrument" not in ask_help(rt, "review a draft card").split("\n\n")[0]   # no instrument named
    rules = rt.describe("laser")
    assert "auto: never" in rules and "a lab watch sets it off when tc.T_sample is above 20 K" in rules


def test_kelvin_helps_pointer_never_says_auto_never_of_an_instrument_auto_mode_may_drive(tmp_path):
    """Review: kelvin_help("Can auto mode change the smu gate voltage?") began "describe_instrument smu gives this
    lab's own rules for smu: ... and auto: never", while smu.V has an auto range of -5 to 5 V."""
    rt = runtime(tmp_path)
    first = ask_help(rt, "Can auto mode change the smu gate voltage?").split("\n\n")[0]
    assert "\n- describe_instrument smu has this lab's own rules for smu" in first   # 0.3.64: a note, shorter
    assert "auto: never" not in first and "its auto range" in first
    assert "auto: -5 … 5 V" in rt.describe("smu")


# ------------------------------------------------------------------- F136: safety.md in short

def test_safety_md_opens_with_the_rules_in_short_and_says_guards_are_read_while_a_drive_moves():
    """F136, Sam: safety.md is accurate but dense, its rules' bullets 300 words and more; learning that a guard is read
    only while its drive moves (and that a lab watch is what watches all the time) took long paragraphs."""
    from pathlib import Path
    from labharness import guide
    text = (Path(__file__).resolve().parents[1] / "docs" / "safety.md").read_text(encoding="utf-8")
    short = text.split("## In short", 1)[1].split("\n## ", 1)[0]
    assert text.index("## In short") < text.index("## The rules")
    bullets = [b for b in short.split("\n- ")[1:] if b.strip()]
    assert len(bullets) >= 5 and all(len(b.split()) <= 90 for b in bullets)
    # since the safety round a run reads its guards at every point, whichever drive moves (F007)
    assert "A guard is read while the sample is driven, not only while its own drive ramps" in short
    assert "Between runs and changes no guard is read: a lab watch or an interlock watches continuously" in short
    found = guide.search("Is a guard checked continuously, or only while its own drive ramps?")
    assert found.startswith("Between runs and changes no guard is read"), found[:200]
    assert "\n\n[safety.md › Safety › In short" in found


def test_safety_mds_short_rules_are_whole_where_kelvin_help_gives_them_in_place_of_the_detailed_ones():
    """Review: kelvin_help("What does Bring to safe do?") gave the short "sets every instrument to its card's safe
    values" in place of the detailed rule (a rate stays, stages stay where they are), and "Who may widen limits?" a
    bullet that ended "(the table above)", a table the passage doesn't have."""
    from labharness import guide
    found = guide.search("What does Bring to safe do?")
    assert "sets every instrument to its card's safe values" not in found
    assert "stages and positioners stay where they are" in found and "rate stays" in found
    found = guide.search("Who may widen limits?")
    assert "(the table above)" not in found
    assert "until a lab owner's PIN is set (Settings → **Instruments**), anyone at this computer can widen" in found


# ------------------------------------------------------------------- F105: show_sequence and save_sequence agree

def test_save_sequence_takes_sequence_as_show_sequence_does(tmp_path):
    """F105, Erik: show_sequence takes 'sequence', save_sequence took 'text', so the natural call after a clean
    show_sequence failed: "unknown arguments 'generator', 'sequence' (save_sequence takes: text)"."""
    rt = runtime(tmp_path)
    import anyio
    from mcp import Client
    from labharness import pulses
    from labharness.agent.server import build_server
    echo = ("sequence: echo_ux2\nlet: { half: tau / 2 }\nsteps:\n  - mw: t_pi / 2\n  - wait: half\n  - mw: t_pi\n"
            "  - wait: half\n  - mw: t_pi / 2\n  - wait: 20 ns\n  - laser: t_laser\n    gate: [{for: t_gate}]\n"
            "  - wait: t_wait\n")
    before = dict(pulses.LIBRARY)

    async def call(args):
        async with Client(build_server(rt)) as client:
            r = await client.call_tool("save_sequence", args)
            return r.content[0].text
    try:
        assert anyio.run(call, {"sequence": echo}).startswith("saved echo_ux2")
        assert (tmp_path / "data" / "sequences" / "echo_ux2.yaml").exists()
        refused = anyio.run(call, {"sequence": echo, "generator": "pg"})
        assert "unknown argument 'generator' (save_sequence takes: sequence)" in refused
    finally:
        pulses.LIBRARY.clear()
        pulses.LIBRARY.update(before)
