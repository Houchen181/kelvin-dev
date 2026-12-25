"""Ten simulated researchers' third round on Kelvin's portal and the text people read (2026-12-23), fixed by class for
0.3.62: what Hands on the sample set to safe is offered back, never restored by itself; an approval card offers to fix
what it found, each fix a gated change of its own; a setting is named by its label, its key beside it once (words.py
decides it, the portal only puts it in); Activity is one line per decision; lab_status leads with its verdict;
refusals say the stretch of values that fails and what to give; Save and Save as… say what they keep; the portal at
1280×800 keeps Approve in sight and labels its toolbar; safety.md opens with one page in short.

Each finding has its test, its persona named; the class tests (a matrix over texts, values, events and pages) come
first."""
import json
import re
import threading
from pathlib import Path

import pytest

import labharness
from labharness import ScriptedApprover, load_plan, provenance, pulses, words
from simlab import build_virtual_lab
from test_bughunt3_webui import H, JS, _between, _node, _scope, needs_node   # the page's own functions, in node

STATIC = Path(labharness.__file__).parent / "web" / "static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "app.css").read_text(encoding="utf-8")
HOME_JS = (STATIC / "home.js").read_text(encoding="utf-8")
DOCS = Path(labharness.__file__).parents[2] / "docs"
LABELS = {"smu.V": "smu Voltage", "smu.I": "smu Current", "smu.output": "smu Output",
          "smu.compliance_I": "smu Compliance", "vna.power": "vna Power"}


def runtime(tmp_path, answers=None, lab=None, approver=None):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    return LabRuntime(lab or build_virtual_lab(seed=1), approver or ScriptedApprover(
        list(answers) if answers is not None else [True] * 50), tmp_path / "data")


# ================================================================== the class: one rule for text people read

@pytest.mark.parametrize("text, said", [
    ("smu.V 0 V → 1 V", "smu Voltage (smu.V) 0 V → 1 V"),
    ("smu.V 0 V → 1 V; smu.V 1 V → 0 V", "smu Voltage (smu.V) 0 V → 1 V; smu Voltage 1 V → 0 V"),   # once in full
    ("stops if |smu.I| > 1 nA", "stops if |smu Current (smu.I)| > 1 nA"),
    ("it leaves smu.output on.", "it leaves smu Output (smu.output) on."),                 # a key ending a sentence
    ("lockin.X 1.5 V; run.h5; labharness.words", "lockin.X 1.5 V; run.h5; labharness.words"),   # not this lab's keys
    ("since 2026-12-23T10:17:07", "since 10:17"),                                          # an ISO time as the clock
    ("math.sqrt(2)", "math.sqrt(2)"),                                                      # a call is no key
])
def test_people_text_names_a_setting_by_its_label_with_its_key_once(text, said):
    """The class of Jordan's F030 (and W4's three toasts): a setting a person reads is named as the Lab panel names it,
    its key beside it the first time; the lint finds no key left bare."""
    assert words.people(text, LABELS) == said
    assert words.raw_keys(words.people(text, LABELS), LABELS) == []
    if "smu." in text:
        assert words.raw_keys(text, LABELS)                                # the lint sees a bare key


@pytest.mark.parametrize("failing, said", [
    (list(range(10)), "x = 0 to 9 (every one of its 10 values)"),
    ([4, 5, 6, 7, 8, 9], "x = 4 to 9 (6 of the 10 values, every one from 4 on)"),
    ([0, 1, 2], "x = 0 to 2 (3 of the 10 values, every one up to 2)"),
    ([3, 4, 5], "x = 3 to 5 (3 of the 10 values)"),
    ([1, 3, 4, 8], "x = 1, 3 to 4, 8 (4 of the 10 values)"),
    ([7], "x = 7"),
    ([0, 2, 4, 6, 8], "x = 0, 2, 4, 6, and 1 more stretch (5 of the 10 values)"),
])
def test_a_span_says_the_stretches_of_values_never_a_subset(failing, said):
    """The class of Erik's F058/F098: values said as the stretches they make, how many of how many, and that it is
    every one from there on, never four of them picked."""
    assert words.span(list(range(10)), failing, str, "x") == said


def test_reasons_say_each_reason_once():
    """Sam (F132): 'laser.emission is never auto-approved in this lab; laser.shutter is never auto-approved…' six
    times, its on_abort's again."""
    why = ["laser.emission is never auto-approved in this lab", "laser.shutter is never auto-approved in this lab",
           "laser.power is never auto-approved in this lab", "its on_abort: laser.emission is never auto-approved "
           "in this lab", "its on_abort: laser.power is never auto-approved in this lab", "the dry run: ok"]
    said = words.reasons(why)
    assert said == ("laser.emission, laser.shutter and laser.power are never auto-approved in this lab; "
                    "the dry run: ok"), said
    assert said.count("never auto-approved") == 1
    src = (Path(labharness.__file__).parent / "engine.py").read_text(encoding="utf-8")
    assert '"Auto mode does not cover this run: " + words.reasons(why)' in src
    assert '"Its dry run: %s" % sim.message' in src and '"; %s" % sim.message' not in src   # never in the title


@needs_node
def test_the_portal_puts_in_the_labels_words_decides_and_nothing_more(tmp_path):
    """One rule, decided in words.py: the page's peopleText gives what words.people gives, for the same labels (the
    portal gets them with each look at the lab), on cards, toasts, Activity and the editor's refusal line."""
    code = _between(JS, "  const PEOPLE_KEY = ", "  async function handsOn() {")
    texts = ["smu.V 0 V → 1 V; smu.V 1 V → 0 V", "stops if |smu.I| > 1 nA (the lab's guard)",
             "smu.V: a person (portal) has hands on the sample (since 2026-12-23T10:17:07)", "lockin.X and run.h5",
             "it leaves smu.output on.", "smu.V,smu.I;(smu.output) x.smu.V smu.V.x"]   # keys side by side, and not
    out = _node(tmp_path, "const S = { last: { labels: %s } }, PANEL = { instruments: [] };\n" % json.dumps(LABELS)
                + _scope(code, {"S": "S", "PANEL": "PANEL"}, ["peopleText"])
                + "console.log(JSON.stringify(%s.map((t) => k.peopleText(t))));" % json.dumps(texts))
    assert out == [words.people(t, LABELS) for t in texts]
    for use in ('toastAccount("Locked: nothing moves away from safe.", r.lines);',   # its lines through peopleText
                "const all = (lines || []).map((l) => peopleText(String(l)));",
                "h(\"span\", {}, who + peopleText(m[2]))", '$("ed-msg").textContent = peopleText(edPlain(text));',
                "\n      : peopleText(i, seen)));"):   # every card, in English or the reader's language
        assert use in JS, use
    assert "asInPanel" not in JS


def test_no_regex_literal_in_the_page_looks_behind():
    """Review of 0.3.62: peopleText's key pattern was the page's first regex literal with a lookbehind, a parse error in
    Safari before 16.4 (macOS Catalina's Safari 15 among them) that leaves the whole portal blank."""
    for name in ("app.js", "home.js", "seq.js", "welcome.js"):
        code = (STATIC / name).read_text(encoding="utf-8")
        assert not re.search(r"(?<![\"'\\])/\(\?<[!=]", code), name


def test_people_text_lint_over_what_this_release_says(tmp_path):
    """The lint over the strings this release touched: once put in for people, none shows a bare key, and no line of
    a card is longer than 60 words."""
    rt = runtime(tmp_path, [False] * 5)
    names = words.labels(rt.lab)
    rt.run("plan: dark_gate\nsweep: { smu.V: {from: 0, to: 2, step: 1} }\nmeasure: [smu.I]\n")
    rt.run("plan: on\nsetup: {smu.output: on, smu.compliance_I: 1.0e-6}\nsweep: { smu.V: {from: 0, to: 1, step: 0.5} }"
           "\nmeasure: [smu.I]\n")
    rt.hands_on("human (portal)")
    lines = rt.hands_off("human (portal)") + [o["label"] for o in rt.restore_offer_view()]
    for request in rt.gate.approver.requests:
        lines += request.items + [f["label"] for f in request.fixes]
    lines += [rt.gate.set("smu", "V", 1).message] if rt.hands_on("human (portal)") else []
    assert lines
    seen = set()
    for line in lines:
        shown = words.people(line, names, seen)
        assert words.raw_keys(shown, names) == [], shown
        assert words.words_in(line) <= 60, line


# ================================================================== F017, F031: Hands on, offered back

def test_limits_hands_on_set_to_safe_are_offered_back_and_never_restored_by_themselves(tmp_path):
    """Jordan (F031): 'Unlocked. Still at safe after Hands on the sample …: smu Compliance 1 nA (was 100 µA)' was a
    toast that faded in seconds. The Lab panel now keeps the offer until a person answers it; Set them back is a gated
    set of each (a card where it drives harder), Keep at safe takes it away, and nothing is set back by itself."""
    rt = runtime(tmp_path)
    rt.hands_on("human (portal)")
    assert rt.ui_state()["restore_offer"] == []                             # nothing offered while hands are on
    said = rt.hands_off("human (portal)")
    assert said[0].startswith("Still at safe after Hands on the sample") and "Set them back" in said[0]
    offer = rt.ui_state()["restore_offer"]
    assert {"key": "smu.compliance_I", "label": "smu Compliance", "now": "1 nA", "was": "100 µA",
            "drive": True, "said": ""} in offer, offer
    assert rt.lab.read("smu", "compliance_I") == pytest.approx(1e-9)       # never restored by itself
    asked = len(rt.gate.approver.requests)
    rt.restore_after_hands("human (portal)", ["smu.compliance_I"])
    assert rt.lab.read("smu", "compliance_I") == pytest.approx(1e-4)
    assert len(rt.gate.approver.requests) > asked                           # a card: it drives harder
    assert "Approve drive change" in rt.gate.approver.requests[-1].title
    assert all(o["key"] != "smu.compliance_I" for o in rt.restore_offer_view())
    rt.keep_at_safe("human (portal)")                                       # the rest kept at safe
    assert rt.restore_offer_view() == []
    # one changed since (a run's setup, by hand) is no longer offered
    rt.hands_on("human (portal)")
    rt.hands_off("human (portal)")
    assert any(o["key"] == "smu.compliance_I" for o in rt.restore_offer_view())
    assert rt.gate.set("smu", "compliance_I", 1e-6).ok
    rt.ui_state(fresh=["smu"])
    assert all(o["key"] != "smu.compliance_I" for o in rt.restore_offer_view())


def test_set_them_back_undoes_the_lock_in_order_and_keeps_what_it_could_not_set(tmp_path):
    """Review of 0.3.62 (F031): Set them back replayed Hands on's order, so a source's 500 mV went back while its output
    was off and was parked at 0 V as the output went on; a set that found the lab busy, or a second press, used the
    offer up unsaid. Now a switch goes on before the levels it applies, and one not set stays offered, saying why."""
    rt = runtime(tmp_path)
    g = rt.gate
    assert g.set("smu", "compliance_I", 1e-6).ok and g.set("smu", "output", True).ok and g.set("smu", "V", 0.5).ok
    rt.hands_on("human (portal)")
    rt.hands_off("human (portal)")
    rt.ui_state(fresh=["smu"])
    keys = [o["key"] for o in rt.restore_offer_view()]
    assert {"smu.V", "smu.output", "smu.compliance_I"} <= set(keys), keys
    taken = rt._take_lab
    rt._take_lab = lambda names=None: 0.0                            # a run has the lab: each set answers busy
    rt.restore_after_hands("human (portal)", keys)
    rt._take_lab = taken
    left = rt.restore_offer_view()
    assert [o["key"] for o in left] == keys and all(o["said"] for o in left), left   # still offered, saying why
    with rt._restoring:                                              # pressed again while its cards wait
        assert rt.restore_after_hands("human (portal)", keys) == [
            "Set them back is still asking: answer its cards in the Lab panel"]
    said = rt.restore_after_hands("human (portal)", keys)
    assert rt.lab.read("smu", "output") is True, said
    assert rt.lab.read("smu", "V") == pytest.approx(0.5), said         # the level set back after its output
    assert rt.lab.read("smu", "compliance_I") == pytest.approx(1e-6), said
    assert rt.restore_offer_view() == []
    js = _between(JS, "  function showRestore(offer) {", "  function pf(label, control) {")
    assert 'o.said ? h("span", { class: "restore-said" }, ": not set back: " + peopleText(o.said)) : null' in js
    assert "runtime.restoring()" in (Path(labharness.__file__).parent / "web" / "app.py").read_text(encoding="utf-8")


def test_the_portal_keeps_the_offer_in_sight_until_it_is_answered():
    """Jordan (F031): the offer is a callout that stays, with Set them back… and Keep at safe, drawn from the state."""
    assert 'id="restore-offer"' in HTML and 'id="restore-go"' in HTML and 'id="restore-keep"' in HTML
    assert "showRestore(s.restore_offer)" in JS
    body = _between(JS, "  async function restoreAnswer(restore) {", "  function pf(label, control) {")
    assert '{ restore: true } : { keep: true }' in body
    assert '$("restore-go").addEventListener("click", () => restoreAnswer(true));' in JS
    assert "offered back, never set back by itself" in (DOCS / "safety.md").read_text(encoding="utf-8")


def test_a_cards_stop_limit_says_whose_guard_it_is_and_that_it_stops_the_run_first(tmp_path):
    """Jordan (F017): after raising the compliance to 1 µA the card said 'stops if |smu.I| > 1e-09 A', which read as
    a leftover of Hands on the sample's 1 nA. It now says the limit in its unit, that it is the lab's own guard, and
    that the guard, not the compliance, stops the run."""
    rt = runtime(tmp_path, [False])
    rt.run("plan: first IV\nsetup: {smu.output: on, smu.compliance_I: 1.0e-6}\n"
           "sweep: {smu.V: {from: -1, to: 1, step: 0.1}}\nmeasure: [smu.I]\n")
    card = str(rt.gate.approver.requests[0])
    assert "stops if |smu.I| > 1 nA (the lab's guard, smu.compliance_I 1 µA is above it, so the guard stops the run " \
           "first, now " in card, card
    assert "1e-09 A" not in card
    from labharness import cardlang                                         # and in a reader's language, whole
    [line] = [i for i in rt.gate.approver.requests[0].items if i.startswith("smu.V:")]
    assert "实验室的保护，smu.compliance_I 的 1 µA 高于它" in cardlang.line(line, "zh-Hans")


def test_the_portals_api_offers_back_and_fixes_through_the_gate(tmp_path):
    """Jordan (F031, F032), through the portal's own API: the state carries the labels and the offer; Keep at safe
    takes it away; Fix it on an open card declines it and asks for the fix as a card of its own."""
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient
    from labharness.agent.approval import WebApprover
    from labharness.web.app import create_app
    from labharness.web.settings import Settings
    from labharness.web.store import ChatStore
    rt = runtime(tmp_path, approver=WebApprover(timeout=30))
    settings = Settings(tmp_path / "settings.json")
    client = TestClient(create_app(rt, settings, ChatStore(tmp_path / "chats"), hosts=["testserver"], providers={}))
    head = {"X-Kelvin-Token": settings.access_key}
    assert client.post("/api/hands", json={"on": True}, headers=head).status_code == 200
    assert client.post("/api/hands", json={"on": False}, headers=head).status_code == 200
    state = client.get("/api/state", headers=head).json()
    assert state["labels"]["smu.compliance_I"] == "smu Compliance"
    assert [o["key"] for o in state["restore_offer"]] == ["smu.compliance_I", "vna.power"], state["restore_offer"]
    kept = client.post("/api/hands", json={"keep": True}, headers=head).json()
    assert kept["restore_offer"] == [] and rt.lab.read("smu", "compliance_I") == pytest.approx(1e-9)
    got = {}
    worker = threading.Thread(target=lambda: got.setdefault("run", rt.run(
        "plan: dark_gate\nsweep: { smu.V: {from: 0, to: 2, step: 1} }\nmeasure: [smu.I]\n")), daemon=True)
    worker.start()
    card = rt.approver.wait_for_pending(15)
    assert client.get("/api/state", headers=head).json()["pending"][0]["fixes"] == ["Switch on smu Output first"]
    r = client.post("/api/approvals/%s" % card["id"], json={"fix": 0}, headers=head)
    assert r.status_code == 200 and r.json()["ok"], r.text
    worker.join(15)
    assert "to fix it first: Switch on smu Output first" in got["run"]
    fix = rt.approver.wait_for_pending(15)
    assert fix is not None and fix["id"] != card["id"]                      # the fix asks a card of its own
    rt.approver.answer(fix["id"], False)


# ================================================================== F032: Fix it

def test_a_card_offers_to_fix_an_output_its_run_never_switches_on(tmp_path):
    """Jordan (F032): the card said 'smu.output is off, and the queue doesn't switch it on' and offered nothing; he
    declined, found the scan and added Output on himself. The card now offers Fix it: it declines the card, saying
    what is being fixed, then asks for the fix as the person's own change through the gate (its own card)."""
    from labharness.agent.approval import WebApprover
    rt = runtime(tmp_path, approver=WebApprover(timeout=30))
    got = {}
    worker = threading.Thread(target=lambda: got.setdefault("run", rt.run(
        "plan: dark_gate\nsweep: { smu.V: {from: 0, to: 2, step: 1} }\nmeasure: [smu.I]\n")), daemon=True)
    worker.start()
    card = rt.approver.wait_for_pending(15)
    assert card is not None
    [shown] = [p for p in rt.approver.pending_list() if p["id"] == card["id"]]
    assert shown["fixes"] == ["Switch on smu Output first"]                # what the page offers, by number
    with pytest.raises(ValueError):
        rt.answer_with_fix(card["id"], 3, "human (portal)")
    said = rt.answer_with_fix(card["id"], 0, "human (portal)")
    assert said == {"ok": True, "fix": "Switch on smu Output first"}
    worker.join(15)
    assert got["run"].startswith("declined") and "to fix it first: Switch on smu Output first, then ask again" in \
        got["run"], got["run"]
    fix = rt.approver.wait_for_pending(15)                                   # the fix: a card of its own
    assert fix is not None and "smu.output off → on" in "\n".join(fix["items"]), fix
    assert rt.answer(fix["id"], True, "human (portal)")
    for _ in range(100):
        if rt.lab.read("smu", "output") is True:
            break
        threading.Event().wait(0.05)
    assert rt.lab.read("smu", "output") is True
    answers = [e for e in rt.gate.log.events() if e.get("type") == "answer" and e.get("fix")]
    assert answers and answers[0]["fix"] == "Switch on smu Output first" and answers[0]["answer"] == "declined"


def test_the_fix_comes_from_the_same_facts_as_the_card_line(tmp_path):
    """Jordan (F032), the class: every switch a run leaves off and every shutter it leaves closed that its card says
    "won't reach the sample" of is offered as a fix, and nothing else is; a queue's card the same as a plan's."""
    rt = runtime(tmp_path, [False] * 4)
    rt.run("plan: dark_gate\nsweep: { smu.V: {from: 0, to: 2, step: 1} }\nmeasure: [smu.I]\n")
    rt.run("plan: lit\nsetup: {smu.output: on}\nsweep: { smu.V: {from: 0, to: 2, step: 1} }\nmeasure: [smu.I]\n")
    dark, lit = rt.gate.approver.requests[:2]
    assert [f["key"] for f in dark.fixes] == ["smu.output"] and dark.fixes[0]["value"] is True
    assert "smu.output is off, and the plan doesn't switch it on: smu.V won't reach the sample" in dark.items
    assert lit.fixes == [] and not any("won't reach the sample" in i for i in lit.items)
    rt.queue_add("plan: q\nsweep: { smu.V: {from: 0, to: 2, step: 1} }\nmeasure: [smu.I]\n", by="human (portal)")
    rt.queue_start(by="human (portal)")
    queue_card = rt.gate.approver.requests[-1]
    assert queue_card.title.startswith("Run the queue") and [f["key"] for f in queue_card.fixes] == ["smu.output"]
    js = _between(JS, "  function makeApproval(ev) {", "  // a card answered in this window")
    # with the card's reason box when it holds one (0.3.63: a Fix it dropped it)
    assert '{ body: reason ? { fix: i, reason } : { fix: i } }' in js and \
        'card.close("Declined to fix it first", false);' in js
    assert ".approval-fixes {" in CSS


# ================================================================== F030, F104, F093: Activity and log-speak

JORDAN_DECLINE = [
    {"wall": "2026-12-23T10:18:14.411", "type": "queue_add", "by": "human (portal)", "name": "first IV",
     "position": 1, "then_pause": True},
    {"wall": "2026-12-23T10:18:14.416", "type": "preflight", "by": "agent", "ok": True, "results": ["smu ok"]},
    {"wall": "2026-12-23T10:18:31.230", "type": "answer", "by": "human (portal)",
     "request": "Run the queue: 1 scan, ~6 s", "answer": "declined", "channel": "portal"},
    {"wall": "2026-12-23T10:18:31.230", "type": "ask", "by": "human (portal)",
     "request": "Run the queue: 1 scan, ~6 s\n  - smu.V: now 0 V, plan uses -1 … 1 V", "answer": "declined",
     "note": "declined by a person (portal) at 10:18:31"},
    {"wall": "2026-12-23T10:18:31.231", "type": "queue_declined", "by": "human (portal)"},
]


def _steps(by, values, reads=()):
    out, before = [], 0.0
    for v in values:
        why = "toward safe" if abs(v) < abs(before) else "queue approval"
        out.append({"wall": "2026-12-23T10:20:39.7", "type": "command", "by": by, "method": "set", "target": "smu.V",
                    "action": "set", "ok": True, "value": v, "before": before, "run": "r1",
                    "message": "smu.V %s → %s (%s)" % (words.number(before, "V"), words.number(v, "V"), why)})
        for r in reads:
            out.append({"wall": "2026-12-23T10:20:39.7", "type": "command", "by": by, "method": "get", "target": r,
                        "action": "read", "ok": True, "value": 1e-12, "run": "r1", "message": "%s = 1 pA" % r})
        before = v
    return out


def test_one_decline_is_one_line_in_activity():
    """Jordan (F104): one Decline made three lines ('queue_declined', 'declined by a person (portal) at 10:18:31 (asked
    by human (portal))…', 'a person (portal) declined…'), and every queue event read as its raw kind."""
    lines = provenance.panel_lines(JORDAN_DECLINE)
    assert lines == ["10:18:31 a person (portal) declined: Run the queue: 1 scan, ~6 s",
                     "10:18:14 a person (portal): added first IV to the queue as #1, pausing after it"], lines
    said = provenance.activity(JORDAN_DECLINE, since="2026-12-23T00:00", until="2026-12-23T23:00")
    assert said.count("declined") == 1, said                                  # the activity tool too


@pytest.mark.parametrize("kind", ["queue_add", "queue_start", "queue_end", "queue_declined", "queue_approved",
                                  "queue_pause", "queue_paused", "queue_skip", "queue_edit", "queue_clear",
                                  "queue_rename", "queue_ladder", "queue_duplicate", "queue_pause_taken_back",
                                  "hands_restore", "some_new_kind"])
def test_no_event_reads_as_its_raw_kind(kind):
    """Jordan (F030): 'human (portal): queue_add' in Activity. Every kind reads in words, a new one too."""
    from labharness.agent.runtime import event_line
    line = event_line({"wall": "2026-12-23T10:17:58", "type": kind, "by": "human (portal)", "name": "first IV",
                       "items": 1, "position": 1})
    assert kind not in line and "human (portal)" not in line, line


def test_one_decline_of_a_plan_or_a_scripts_card_is_one_line(tmp_path):
    """Review of 0.3.62 (F104's siblings): a declined plan card was still two lines, its ask and the plan's own
    'plan p19 declined'; a script's the same."""
    rt = runtime(tmp_path, [False])
    assert rt.run("plan: p19\nsweep: { smu.V: {from: 0, to: 2, step: 1} }\nmeasure: [smu.I]\n").startswith("declined")
    lines = rt.panel_events(rt.gate.log.events())
    assert len([x for x in lines if "declined" in x]) == 1 and "Run plan p19:" in lines[0], lines
    script = [{"wall": "2026-12-23T17:31:03.100", "type": "ask", "by": "agent", "answer": "declined",
               "request": "Run script gate_leak.py?\n  - smu.V: now 0 V, the script uses 0 … 2 V"},
              {"wall": "2026-12-23T17:31:03.101", "type": "run_declined", "by": "agent", "plan": "gate_leak.py",
               "script": "C:/lab/gate_leak.py"}]
    assert provenance.panel_lines(script) == ["17:31:03 declined (asked by Kelvin's AI): Run script gate_leak.py?"]
    assert len(provenance.panel_lines(script[1:])) == 1                       # alone, it keeps its line


def test_the_restart_cards_bring_to_safe_is_one_line_and_its_text_is_said_in_labels(tmp_path):
    """Review of 0.3.62 (F030, F104's siblings): after a restart, Bring the outputs to safe was five lines in Activity
    ('a person (portal): incident safe' and each safe-state command), and its toast and the card's lines named bare
    keys, as Bring to safe's no longer did."""
    rt = runtime(tmp_path)
    assert rt.gate.set("smu", "output", True).ok and rt.gate.set("smu", "V", 0.5).ok
    rt.incident = {"kind": "restart", "at": "2026-12-23T10:00:00", "outputs": ["smu"], "on": [], "away": [],
                   "runs": [], "queue": [], "alarms": [], "watches": {}, "unattended": False, "safe": []}
    steps = rt.incident_safe("human (portal)")
    lines = rt.panel_events(rt.gate.log.events())
    assert lines[0].endswith("a person (portal): Bring the outputs to safe, after the restart: " + "; ".join(steps))
    assert not any("(safe state)" in x for x in lines[1:]) and "incident" not in lines[0], lines
    card = _between(JS, "  function incidentCard(i) {", "  const hhmm = ")
    assert 'toastAccount("Done.", r.lines)' in card and "h(\"span\", {}, peopleText(l, seen))" in card
    for said in ('toast(peopleText(r.message || "Stopped."))', "toast(peopleText(r.said))",
                 'toast(peopleText(r.watches.join(" ")))'):
        assert said in JS, said


def test_through_the_hub_activity_says_no_queue_words_of_unshared_work(tmp_path):
    """Review of 0.3.62: once Activity's queue lines said names, 'named the queue Acme run' and 'duplicated Acme wafer
    IV' went to phones through the Kelvin hub beside an incognito item: a person's queue event about it carried none of
    its marks. Each queue event whose words may name unshared work keeps that work's marks; here it reads as ever."""
    from labharness.agent.runtime import Viewer
    rt = runtime(tmp_path)
    with rt.attributed({"incognito": True}):                       # from an incognito chat: never shared
        rt.queue_add("plan: Acme wafer IV\nsweep: { smu.V: {from: 0, to: 1, step: 0.5} }\nmeasure: [smu.I]\n")
    rt.queue_add("step: wait 10 min\nwait: 600", by="human (portal)")
    rt.queue_duplicate("1", by="human (portal)")                   # a person's changes to it, by its place
    rt.queue_change("move", "2", 3, by="human (portal)")
    rt.queue_skip("1", by="human (portal)")
    rt.queue_rename("Acme run", by="human (portal)")                # a person's words, which may name it
    here = "\n".join(rt.panel_events(rt.gate.log.events()))       # on the Kelvin computer: all of it
    assert "named the queue Acme run" in here and "duplicated Acme wafer IV" in here, here

    def hub():                                                     # a phone through the hub
        with rt.viewing(Viewer()):
            return rt.panel_events(rt.seen_events(rt.gate.log.events())), rt.activity(since="2000-01-01")
    lines, said = hub()
    assert lines and not any("Acme" in x for x in lines), lines
    assert any("added wait 10 min to the queue" in x for x in lines), lines   # shared work as it is
    assert "Acme" not in said and "not shown here" in said, said
    # a reason the queue paused or ended for that names the item: the same
    why = "Acme wafer IV: failed"
    rt._queue_logged("queue_paused", "kelvin", rt._named_in_reason(why), reason=why)
    assert "the queue paused: Acme wafer IV" in rt.panel_events(rt.gate.log.events())[0]
    assert not any("Acme" in x for x in hub()[0])


def test_every_kind_kelvin_records_reads_in_words():
    """Review of 0.3.62 (F030 as a class): about 50 kinds of the lab's record still read as their name, 'a person
    (portal): limits', '… mount', 'instrument added', 'owner pin', which a newcomer setting up a lab meets first. Every
    kind the source writes into the record has words of its own, read from the source, so a new one can't slip by."""
    from labharness.agent.runtime import event_line
    kinds = set()
    for path in (Path(labharness.__file__).parent).rglob("*.py"):
        kinds |= set(re.findall(r"log\.write\(\s*\"([a-z_]+)\"", path.read_text(encoding="utf-8")))
    kinds |= {"switch_off_failed", "queue_move", "queue_remove", "queue_again"}   # written by a name made up
    assert len(kinds) > 100 and {"limits", "mount", "instrument_added", "owner_pin"} <= kinds, sorted(kinds)
    for kind in sorted(kinds):
        for sample in (False, True):
            line = event_line({"wall": "2026-12-23T10:17:58", "type": kind, "by": "human (portal)"}, sample=sample)
            said = line[9:].split(": ", 1)[-1]
            assert said not in (kind, kind.replace("_", " ")) and ("_" not in kind or kind not in line), (kind, line)


def test_a_runs_and_a_scripts_steps_are_one_line_with_their_readings_counted():
    """Alex (F093): an hour of a script's sweep was 280 lines, each 'script:gate_leak.py: smu.V 600 mV → 800 mV', its
    readings between the steps; Jordan (F104): every 100 mV step of a sweep down to -1 V and up to 1 V was a line."""
    started = {"wall": "2026-12-23T10:20:39.6", "type": "run_start", "by": "agent", "run": "r1"}   # before its steps
    script = [started] + _steps("script:gate_leak.py", [0.2, 0.4, 0.6, 0.8, 1.0, 0.0], reads=("smu.I", "lockin.X"))
    lines = provenance.panel_lines(script)
    assert lines[0] == ("10:20:39 script gate_leak.py: smu.V 0 V → 1 V → 0 V, 6 values; 12 readings (smu.I, lockin.X) "
                        "(queue approval, toward safe)") and len(lines) == 2, lines
    plan = [started] + _steps("plan:first IV", [-1.0, -0.5, 0.0, 0.5, 1.0])
    assert provenance.panel_lines(plan)[0] == \
        "10:20:39 plan first IV: smu.V 0 V → -1 V → 1 V, 5 values (queue approval, toward safe)"
    said = provenance.activity(script, since="2026-12-23T00:00", until="2026-12-23T23:00")
    assert len([x for x in said.splitlines() if "smu.V" in x]) == 1, said


def test_a_run_that_began_before_the_events_read_says_its_latest_steps():
    """Review of 0.3.62: Activity reads the record's latest 200 events, and the activity tool a stretch of time, so a
    300-step sweep 0 → 2 V read 'plan X: smu.V 667 mV → 2 V in 200 steps', its start and its count both wrong, with no
    word that it began earlier. A window that begins with a run's steps (a run's start is recorded before them) says
    so, and so does the activity tool when the steps before its since are the same run's."""
    steps = _steps("plan:X", [k / 150 for k in range(1, 301)], reads=("smu.I",))
    window = steps[-200:]                                                     # the latest 200 events
    [line] = provenance.panel_lines(window)
    assert re.match(r"10:20:39 plan X: smu\.V … 1\.333 V → 2 V, its latest 100 values; its latest 100 readings "
                    r"\(smu\.I\)", line), line
    whole = [{"wall": "2026-12-23T10:20:39.6", "type": "run_start", "by": "agent", "run": "r1"}] + steps
    assert provenance.panel_lines(whole)[0].startswith("10:20:39 plan X: smu.V 0 V → 2 V, 300 values; 300 readings")
    # the activity tool: the steps before since are the same run's
    early = [dict(e, wall="2026-12-23T09:59:00") for e in steps[:100]]            # its first 50 steps
    said = provenance.activity(early + steps[100:], since="2026-12-23T10:00", until="2026-12-23T23:00")
    assert ": smu.V … 333.3 mV → 2 V, its latest 250 values" in said, said
    said = provenance.activity(steps, since="2026-12-23T10:00", until="2026-12-23T23:00")
    assert "smu.V 0 V → 2 V, 300 values" in said and "…" not in said, said
    assert "provenance.window_lines(events)" in (Path(labharness.__file__).parent / "web" / "app.py").read_text(
        encoding="utf-8")                                                     # the lab's instrument log too


def test_hands_on_is_one_line_with_what_it_set(tmp_path):
    """Jordan (F104): Hands on the sample's stop, its safe-state commands and its account were four lines."""
    rt = runtime(tmp_path)
    rt.hands_on("human (portal)")
    lines = rt.panel_events(rt.gate.log.events())                           # as the Lab panel's Activity has them
    hands = [x for x in lines if "Hands on the sample" in x or "safe state" in x or "stopped the current" in x]
    assert len(hands) == 1 and "smu.compliance_I 100 µA → 1 nA (safe state)" in hands[0], lines


def test_a_hands_on_refusal_says_who_and_since_when_in_words(tmp_path):
    """Jordan (F030): 'smu.V: human (portal) has hands on the sample (since 2026-12-23T10:17:07)'."""
    rt = runtime(tmp_path)
    rt.hands_on("human (portal)")
    said = rt.gate.set("smu", "V", 1.0).message
    assert re.search(r"a person \(portal\) has hands on the sample \(since \d\d:\d\d\)", said), said
    assert "human (portal)" not in said and "T1" not in said and "2026-" not in said


# ================================================================== F110: lab_status

def test_lab_status_leads_with_its_verdict_and_says_only_what_applies(tmp_path):
    """Mei (F110): her first lab_status opened with 60 words about '*' markers and a LightField paragraph. Its verdict
    is now the line under the lab's name; the star is explained only where a value is starred; what concerns this
    computer, not the lab now (the data folder, a host program), only with detail."""
    rt = runtime(tmp_path)
    lines = rt.lab_status().splitlines()
    assert lines[1].startswith("nothing is away from safe now"), lines[:3]
    assert "a * below marks" not in lines[1]
    # marked here (0.3.63: a fresh lab stars nothing, as nothing is away; vna.power -30 dBm is "(not applied)"): explained
    starred = [x for x in lines if (re.search(r"\*(,|$| \()", x) or " (not applied)" in x)
               and not x.startswith("a * below marks")]
    assert starred and any(x.startswith("a * below marks") for x in lines)
    assert lines.index(next(x for x in lines if x.startswith("a * below marks"))) < lines.index(starred[0])
    # a program on this computer no instrument uses: only with detail, never in the lab's state
    import sys
    from unittest import mock
    with mock.patch("labharness.lightfield.root", lambda: str(tmp_path / "LightField")), \
            mock.patch.object(sys, "platform", "win32"):
        assert "LightField is installed here" not in rt.lab_status()
        assert "LightField is installed here" in rt.lab_status(detail=True)
    # and the docs say where it is now (they said every chat's lab status mentions it: review of 0.3.62)
    [row] = [x for x in (DOCS / "instruments.md").read_text(encoding="utf-8").splitlines() if "`lightfield://" in x]
    assert "`lab_status` with `detail`" in row and "the plain lab status" in row and "leaves it out" in row, row
    # nothing starred: no legend at all
    from labharness.agent import runtime as rtmod
    rt._status_lines = lambda: ["smu: V 0 V, output off"]
    assert rtmod.STARS not in rt.lab_status()
    assert rtmod.STARS in rt.lab_status(detail=True)


# ================================================================== F111, F069, F113: card phrasing

def test_an_output_going_on_says_what_it_applies_in_whole_sentences(tmp_path):
    """Mei (F111, F069): 'it applies smu.V at 0 V first (its safe value, then as its own line says) and
    smu.compliance_I' was a riddle ending in a dangling key. Each level now says what happens to it, and the card
    still translates whole."""
    from labharness import cardlang
    rt = runtime(tmp_path, [False])
    rt.run("plan: dirac\nsetup: {smu.output: on, smu.compliance_I: 1.0e-8}\n"
           "sweep: {smu.V: {from: 0, to: 1, step: 0.5}}\nmeasure: [smu.I]\n")
    [line] = [i for i in rt.gate.approver.requests[0].items if i.startswith("smu.output:")]
    assert line == ("smu.output: now off, plan uses on for the run, off at the end; it applies smu.V (0 V, its safe "
                    "value, as smu.output goes on, then as its own line says) and smu.compliance_I (as its own line "
                    "says)") or line.endswith("smu.compliance_I (as its own line says)"), line
    assert not re.search(r"and \S+$", line)                                  # never a key left dangling
    shown = cardlang.line(line, "zh-Hans")
    assert "its own line" not in shown and "按它自己那一行" in shown, shown


def test_the_project_envelope_is_said_in_words_where_it_lets_a_change_go_ahead(lab, make_gate):
    """Mei (F113): 'lockin.amplitude 0 V -> 100 mV (inside the project envelope)': jargon with nothing to say what.
    Since 0.3.64 it names who set the envelope too (gate.envelope_by: Alex, Mei and Dr. Larsen met one nobody named)."""
    gate, approver = make_gate([])
    r = gate.set("vna", "rf", True)
    assert r.ok and not approver.requests, r.message
    assert re.search(r"\(inside the project envelope: the ranges this project lets go ahead without asking, (set by "
                     r"[^()]+|who set it isn't recorded[^()]*)\)$", r.message), r.message


def test_a_plan_cards_line_says_what_the_project_envelope_is_too(make_engine):
    """Review of 0.3.62 (F113's sibling): only a single change said what the envelope is; a plan's card, where Mei
    decides, still said the bare 'inside the project envelope' on the line of a drive it covers. In her language too."""
    from labharness import cardlang
    from labharness.gate import ENVELOPE_SAID
    engine, gate, approver = make_engine([False])
    engine.run({"plan": "env", "setup": {"lockin.amplitude": 0.05, "smu.output": True},
                "sweep": {"smu.V": {"from": 0, "to": 1, "step": 0.5}}, "measure": ["lockin.X"]})
    [line] = [i for i in approver.requests[0].items + approver.requests[0].details
              if i.startswith("lockin.amplitude:")]
    # and who set it, since 0.3.64 (gate.envelope_by), in her language too
    assert re.match(re.escape("lockin.amplitude: now 0 V, plan uses 50 mV, " + ENVELOPE_SAID) +
                    r"(, set by [^;]+|, who set it isn't recorded[^;]*)?; ramp ", line), line
    shown = cardlang.line(line, "zh-Hans")
    assert re.match(r"lockin\.amplitude：现为 0 V，计划用到 50 mV，在项目允许范围内（该项目无需询问即可进行的范围(，[^）]+)?）"
                    r"；斜坡速率 ", shown), shown


# ================================================================== F058, F098, F108, F112: refusals

def test_a_duty_cycle_refusal_says_the_whole_stretch_that_fails_and_its_advice_once():
    """Erik (F058, F098): 'pg at tau = 4.1 µs: … 50.5% …; pg at tau = 4.2 µs …; 4.3 µs; 4.5 µs' left out 4.4 µs and
    every value from 4.6 to 10 µs, and said its advice four times."""
    lab = build_virtual_lab(seed=1)
    plan = load_plan({"plan": "rabi_lower_line", "setup": {"pg.protocol": "rabi", "pg.running": True},
                      "sweep": {"pg.tau": {"from": 0, "to": 10e-6, "points": 101}}})
    [said] = pulses.plan_problems(lab, plan)
    assert said.startswith("pg at tau = 4.1 µs to 10 µs (60 of the 101 values, every one from 4.1 µs on): the "
                           "microwave is on 50.5 to 71% of the time, above the lab's 50% limit"), said
    assert said.count("lengthen t_wait") == 1
    # a stretch in the middle is said as one, never as some of its values
    mid = load_plan({"plan": "m", "setup": {"pg.protocol": "rabi", "pg.running": True},
                     "sweep": {"pg.tau": {"values": [1e-6, 5e-6, 6e-6, 7e-6, 1e-6]}}})
    [said] = pulses.plan_problems(lab, mid)
    assert said.startswith("pg at tau = 5 µs to 7 µs (3 of the 5 values): "), said


def test_a_computed_settings_refusal_names_the_loop_values_that_caused_it(tmp_path):
    """Kenji (F108): 'stage.position -499.3 µm (-0.4993 mm) is outside its card's limits [0, 300] mm' named the stage
    position, not the delay that gave it nor the delays the stage can reach."""
    rt = runtime(tmp_path)
    said = rt.run("plan: pp_delay_scan\nsweep:\n  delay: {from: -10 ps, to: 200 ps, step: 2 ps}\nsets:\n"
                  "  stage.position: \"1 + delay/6.67\"\nsettle: 0.3\nmeasure: [lockin.X, lockin.Y]\n")
    # the value the plan would set, with every digit it holds (0.3.63, W035), and how far its values go
    assert said.startswith("refused") and "stage.position -499.2504 µm (-0.4992504 mm)" in said, said
    assert "2 of its values are outside them, the furthest -499.2504 µm" in said, said
    assert "stage.position = 1 + delay/6.67 at delay = -10 ps to -8 ps (2 of the 106 values, every one up to -8 ps); " \
           "delay = -6 ps to 200 ps (104 of the 106 values, every one from -6 ps on) keeps it within its limits" in \
        said, said


def test_a_fit_that_needs_known_values_says_their_units_and_a_typical_one():
    """Mei (F112): 'graphene needs C_g and aspect held at known values: give fix: {C_g: ..., aspect: ...}' said
    neither the unit nor the 285 nm SiO2 value the model's own description has."""
    np = pytest.importorskip("numpy")
    from labharness import fitting
    x = np.linspace(-5, 5, 41)
    with pytest.raises(fitting.FitError) as e:
        fitting.fit(fitting.MODELS["graphene"](), x, 1000 + 2000 / np.sqrt(1 + x ** 2))
    said = str(e.value)
    assert "C_g in F/m² (the gate's capacitance per area; 285 nm SiO2: 1.21e-4)" in said, said
    assert "aspect, no unit (the channel's length over its width" in said


# ================================================================== F060: the sequence drawing

def test_every_interval_of_a_sequence_drawing_has_its_length_under_it():
    """Erik (F060): an XY4's 157 ns π/2 pulses and its 20 ns gap had no length under them, though the drawing's note
    says each interval's length is under it."""
    seq = pulses.make("hahn_echo", None, {"t_pi": 314e-9, "tau": 2e-6, "t_laser": 3e-6, "t_gate": 300e-9,
                                         "t_wait": 1e-6})
    _, height, ops, to_scale = pulses._layout(seq)
    times = sorted({0.0, seq.period} | {t for ch in seq.order() for span in seq.channels[ch] for t in span})
    gaps = [b - a for a, b in zip(times, times[1:]) if b - a > 0]
    texts = [op[3] for op in ops if op[0] == "text"]
    for g in gaps:
        assert pulses.exact(g) in texts, (pulses.exact(g), texts)
    assert "157 ns" in texts
    bottom = max(op[2] for op in ops if op[0] == "text")
    assert bottom < height                                                   # the page grows with its rows


# ================================================================== F062, F065: the scan editor

def test_save_keeps_one_scan_of_a_name_and_save_as_keeps_both(tmp_path):
    """Jordan (F062): after Save the library listed two 'first IV' entries, 'edited from first IV' beside the first.
    Save keeps the changes under the scan's name (the version before kept with its runs, out of the list); Save as…
    a scan of its own."""
    from labharness import scanedit
    rt = runtime(tmp_path)
    parts = scanedit.to_parts({"plan": "first IV", "sweep": {"smu.V": {"from": -1, "to": 1, "step": 0.1}},
                               "measure": ["smu.I"]})
    first = rt.scan_save(parts)["entry"]
    edited = scanedit.to_parts({"plan": "first IV", "setup": {"smu.output": True},
                                "sweep": {"smu.V": {"from": -1, "to": 1, "step": 0.1}}, "measure": ["smu.I"]})
    again = rt.scan_save(edited, first["id"])["entry"]
    names = [e["name"] for e in rt.library_view()["scans"]]
    assert names.count("first IV") == 1 and again["edited_from"] == "first IV", names
    assert rt.library.get(first["id"])["replaced_by"] == again["id"]       # kept, with its runs
    other = rt.scan_save(dict(edited, name="first IV (2)"), again["id"], as_new=True)["entry"]
    names = [e["name"] for e in rt.library_view()["scans"]]
    assert sorted(names) == ["first IV", "first IV (2)"] and other["name"] == "first IV (2)"


def test_save_puts_an_edit_of_kelvins_scan_in_its_place_and_an_old_version_that_runs_again_comes_back(tmp_path):
    """Review of 0.3.62 (F062): Save put the edited scan in its place only when the scan was the person's own, so a
    newcomer's edit of a scan noted from Kelvin's run was listed twice under one name; and a version a Save replaced
    that ran again (its text from a chat, a Run again of an old run) was filed under an entry out of the list."""
    from labharness import scanedit
    rt = runtime(tmp_path)
    text = "plan: first IV\nsweep: { smu.V: {from: -1, to: 1, step: 0.5} }\nmeasure: [smu.I]\n"
    first = re.search(r"run (\S+) done", rt.run(text)).group(1)
    (kelvins,) = rt.library_view()["scans"]
    assert kelvins["source"] == "kelvin" and kelvins["runs"] == [first]
    edited = scanedit.to_parts({"plan": "first IV", "setup": {"smu.output": True},
                                "sweep": {"smu.V": {"from": -1, "to": 1, "step": 0.5}}, "measure": ["smu.I"]})
    saved = rt.scan_save(edited, kelvins["id"])["entry"]
    assert [(e["id"], e["name"]) for e in rt.library_view()["scans"]] == [(saved["id"], "first IV")]
    assert rt.library.get(kelvins["id"])["runs"] == [first]                 # kept, with its runs
    again = re.search(r"run (\S+) done", rt.run(text)).group(1)              # the version before, run again
    shown = {e["id"]: e for e in rt.library_view()["scans"]}
    assert set(shown) == {saved["id"], kelvins["id"]} and shown[kelvins["id"]]["runs"] == [again, first], shown
    # a scan kept from a LabVIEW VI stays listed as the VI's, beside its edit
    vi = rt.library.keep_scan(text.replace("first IV", "vi IV"), "vi IV", "", "iv.vi", "C:/vi/iv.vi")
    rt.scan_save(dict(edited, name="vi IV"), vi["id"])
    assert [e["name"] for e in rt.library_view()["scans"]].count("vi IV") == 2


@needs_node
def test_save_is_asked_for_only_when_the_scan_would_run_differently(tmp_path):
    """Jordan (F062): 'Save your changes to first IV?' with no edit made. A scan is changed only when the plan its parts
    make differs from the one saved: a value written another way that makes the same plan is no change."""
    code = _between(JS, "  const edDirty = () => {", "  // an instrument renamed in the Lab panel")
    out = _node(tmp_path, _scope(code, {"ED": "ED"}, ["edDirty"]).replace("const k = ", "const ED = {};\nconst k = ")
                + """
const out = [];
const set = (parts, base, check, baseText) => Object.assign(ED, { parts, base, check, baseText });
set({ v: 1 }, JSON.stringify({ v: 1 }), null, "a: 1"); out.push(k.edDirty());                    // as saved
set({ v: "1 uA" }, JSON.stringify({ v: 1e-6 }), { sent: JSON.stringify({ v: "1 uA" }), loads: true, text: "a: 1e-6" }, "a: 1e-6");
out.push(k.edDirty());                                                                          // the same plan
set({ v: 2 }, JSON.stringify({ v: 1 }), { sent: JSON.stringify({ v: 2 }), loads: true, text: "a: 2" }, "a: 1");
out.push(k.edDirty());                                                                          // another plan
set({ v: 2 }, JSON.stringify({ v: 1 }), { sent: JSON.stringify({ v: 3 }), loads: true, text: "a: 1" }, "a: 1");
out.push(k.edDirty());                                                                          // not checked yet
console.log(JSON.stringify(out));
""")
    assert out == [False, False, True, True]
    title = _between(JS, "  function edTitle() {", "  function renderEditor() {")
    assert '$("ed-save-as").hidden = !ED.item && !ED.id;' in title and '"Save as…"' in title
    assert "as_new: true" in _between(JS, "  async function edSave(asScan) {", "  // Run (first in the queue")


@needs_node
def test_a_setup_rows_line_goes_once_the_row_is_typed_over(tmp_path):
    """Jordan (F065): '1 uA' typed in a Setup row stood beside 'setup: compliance_I needs a number in A' (the empty
    row's check) and a plan text with null, for seconds, as loop boxes once did (F082)."""
    code = _between(JS, "  function edRowsSeen() {", "  // a value not given yet is Python's None")
    out = _node(tmp_path, "const ED = { parts: { setup: [{ key: \"smu.compliance_I\", value: null }], after: [], "
                "sets: [] } };\n" + _scope(code, {"ED": "ED"}, ["edRowsSeen", "edRowStill"]) + """
const rows = k.edRowsSeen(), out = [];
const p = "setup: compliance_I needs a number in A";
out.push(k.edRowStill(p, rows));                    // as checked: shown
ED.parts.setup[0].value = "1 uA";
out.push(k.edRowStill(p, rows));                    // typed over: gone until the next check
out.push(k.edRowStill("loop 1: choose what it steps", rows));   // not a row's: as before
console.log(JSON.stringify(out));
""")
    assert out == [True, False, True]
    render = _between(JS, "  function renderEdCheck() {", "  function edButtons() {")
    assert "if (edRowStill(problem, c.rows)) rest.push(problem);" in render
    assert '$("ed-plan-text").classList.toggle("stale"' in render and ".ed-plan pre.stale" in CSS


# ================================================================== F063, F064, F061: the page and Home

@needs_node
def test_a_key_added_to_the_address_after_the_no_key_page_is_taken(tmp_path):
    """Jordan (F063): the page kept saying 'Open your Kelvin link' after #<key> was added to the address; the key was
    read once as the page loaded."""
    code = _between(JS, "  function keyLater() {", "  async function init() {")
    out = _node(tmp_path, """
const listeners = {}, did = [];
const window = { addEventListener: (k, f) => { listeners[k] = f; } };
const location = { hash: "", reload: () => did.push("reload") };
""" + _scope(code, {"window": "window", "location": "location", "token": '""'}, ["keyLater"]) + """
k.keyLater();
listeners.hashchange();                 // nothing added yet
location.hash = "#abc123";
listeners.hashchange();
console.log(JSON.stringify(did));
""")
    assert out == ["reload"]
    init = _between(JS, "  async function init() {", "    let session = null;")
    assert 'if (!token) { $("nokey").hidden = false; keyLater(); return; }' in init


@needs_node
def test_an_answered_card_leaves_the_header_at_once(tmp_path):
    """Jordan (F064): after Decline the header said 'Approval waiting', the Lab badge '1', for about 5 s more."""
    code = _between(JS, "  function answeredHere(id) {", "  // a card closed (answered here or anywhere")
    out = _node(tmp_path, """
const S = { answeredAt: new Map(), last: { pending: [{ id: "r1" }, { id: "r2" }] } }, emitted = [];
let polled = 0;
""" + _scope(code, {"S": "S", "$": "(id) => document.getElementById(id)", "emit": "(n, s) => emitted.push(s.pending.length)",
                    "pollState": "() => { polled += 1; }"}, ["answeredHere"]) + """
k.answeredHere("r1");
console.log(JSON.stringify({ left: S.last.pending.map((p) => p.id), emitted, polled, at: S.answeredAt.has("r1"),
                             badge: document.getElementById("lab-badge").textContent }));
""")
    assert out == {"left": ["r2"], "emitted": [1], "polled": 1, "at": True, "badge": "1"}
    assert "if (s && Array.isArray(s.pending)) s.pending = s.pending.filter((p) => !(S.answeredAt.get(p.id) >= sent));" in JS
    answer = _between(JS, "    async function answer(approve) {", "    yes.addEventListener")
    assert "answeredHere(ev.id);" in answer


@needs_node
def test_homes_runs_tile_hears_of_a_run_that_started_and_ended_between_two_looks(tmp_path):
    """Jordan (F061): 'Runs 0 today' after a 21-point IV that took a second: Home reloaded its runs only for a run it
    saw running."""
    code = _between(HOME_JS, "  function onState(s) {", "  function onMode(mode) {")
    out = _node(tmp_path, """
const H = { stamp: 1 }, loads = [];
""" + _scope(code, {"H": "H", "guard": "(f) => f()", "sample": "() => {}", "shown": "() => true",
                    "loadBlocks": "() => {}", "loadRuns": "() => loads.push(1)", "paint": "() => {}"}, ["onState"]) + """
const out = [];
const look = (live) => { loads.length = 0; k.onState({ home: 1, live }); out.push(loads.length); };
look(null);                                                 // loading
look({ run_id: "A", status: "done" });                      // started and ended between two looks
look({ run_id: "A", status: "done" });
look({ run_id: "B", status: "running" });
look({ run_id: "B", status: "done" });
console.log(JSON.stringify(out));
""")
    assert out == [0, 1, 0, 1, 1]


# ================================================================== F101, F102, F103: 1280×800

def test_at_1280_by_800_approve_stays_in_sight_the_refusal_has_room_and_the_toolbar_says_its_names():
    """Jordan (F103): Approve and Decline fell below the card's fold; (F101) a Run refusal was a narrow red column of
    twelve short lines beside the buttons; (F102) the top bar's icons had no names. Checked through the page's CSS and
    structure (the browser pane is a persona round's)."""
    assert re.search(r"\.approval:not\(\.done\) > \.approval-actions \{ position: sticky; bottom: 0;", CSS)
    assert ".ed-foot:has(.ed-msg.bad) > .ed-state { flex: 1 1 100%; }" in CSS
    assert "@media (min-width: 1180px) { .topbar-right .pill .pill-text { display: inline;" in CSS
    for name in ("Terminal", "Team", "Analysis", "Runs", "Lab"):
        assert '<span class="pill-text">%s</span>' % name in HTML, name
    portal = (DOCS / "portal.md").read_text(encoding="utf-8")
    assert "keeps **Approve** and **Decline** in sight" in portal and "(**Terminal**, **Team**, **Analysis**" in portal


# ================================================================== F127: safety.md in short

def test_safety_md_opens_with_one_short_page_and_keeps_its_incidents_apart():
    """Prof. Adeyemi (F127): 300 lines of dense prose full of past-incident asides; too much for a PI between
    meetings or a new student. 'In short' is one page of short bullets; the incidents are in Why these rules."""
    text = (DOCS / "safety.md").read_text(encoding="utf-8")
    short = text.split("## In short", 1)[1].split("\n## ", 1)[0]
    bullets = [b for b in short.split("\n- ")[1:] if b.strip()]
    assert 8 <= len(bullets) <= 14 and all(len(b.split()) <= 60 for b in bullets), [len(b.split()) for b in bullets]
    assert "[Why these rules](#why-these-rules)" in short and "\n## Why these rules\n" in text
    why = text.split("\n## Why these rules\n", 1)[1]
    rules = text.split("## The rules", 1)[1].split("\n## Why these rules\n", 1)[0]
    for incident in ("A plan once warmed the sample to 24 K", "GPIB-USB adapter hung", "stopped answering once held",
                     # the rest the review of 0.3.62 found still inside the rules
                     "`OUTP ON;SOUR:VOLT 30`", "on to 25 K past the 20 K", "stayed at -2.5 T", "13 minutes for 0 K",
                     "swept through breakdown to 14 V", "warmed the sample to 30 K", "81 points, ~8 s", "77 s sweep",
                     "went \"(envelope)\" unasked", "`SLVL?`", "`env['PYTHONPATH'] = ...`", "went to 5 V unasked",
                     "12.05 V went unasked", "ten alarms in 90 s", "31 s at a time", "an interlock's reading tripped"):
        assert incident in why and incident not in rules, incident
    # and no narrative of one is left in a rule: "… once went", "(before, … went through)"
    told = re.findall(r"[^.;(]*\b(?:once (?:went|stayed|waited|raised|showed|tripped|warmed|heated|quoted|ran|said|"
                      r"switched|asked|held|left|set its|undone)|was once|\(before, )[^.;)]*", rules)
    assert told == [], told
