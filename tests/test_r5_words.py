"""Round 4's researchers on how Kelvin's words read (Kelvin 0.3.61, 2026-12-23), fixed by class for 0.3.63.

Help answered the words, not the question: "How do I raise the laser power limit? Who has to approve it?" got the NV
pulse passage for the word laser (Lucas, Kenji), "who can change that watch" the light left on (Prof. Haines, Erik),
"is my sample okay?" an auto mode rule (Mei), a two-part question half an answer (Sam, Priya). A trainee's first
screen was the PI's setup list, saying "No instruments yet" beside ten (Jordan), and a PI couldn't see that with no
operator every student's yes waits for them (Prof. Adeyemi). A refusal said to "set the rate in setup:" on an
instrument with no rate (Wei). Cards and replies read long, nested and in Kelvin's own jargon (Wei, Alex, Mei).

One place decides each: what a question asks and the passage that answers it (guide._weights, KINDS, ASKS, SAME,
answer's line, also and gist), who reads the first screen (labops.checklist by the person's role), how a message
reads (words.py: people's glossary, ordinal, ramp, once, and the style lint), and the refusal's fix (engine's ramp
rate). Class tests first (matrices and properties), then the round-4 journeys and a test per finding, each naming its
persona, then the golden snapshots of the main texts (tests/golden/r5_words; KELVIN_GOLDEN=write writes them again)."""
import difflib
import json
import os
import re
from pathlib import Path

import pytest

import labharness
from labharness import ScriptedApprover, guide, words
from simlab import build_virtual_lab
from test_bughunt3_webui import JS, _between, _node, _scope, needs_node   # the page's own functions, in node
from test_r3_help import VIRTUAL, reply

DOCS = Path(labharness.__file__).parents[2] / "docs"
GOLDEN = Path(__file__).parent / "golden" / "r5_words"
NAMES = [line.split()[0] for line in VIRTUAL]   # the simulated lab's instruments: smu, lockin, ... laser, counter
PIN = "safety.md › Safety › The rules › The lab owner's PIN"
ROLES = "safety.md › Safety › The rules › Lab roles"
WIDEN = "safety.md › Safety › In short › Who may widen the lab"
# merged with 0.3.63's runs and lock: what a lab watch stops (stop_run: uses, drives) answers "my run is stopped by the
# watch: who changes it, and how?" with the how, and names who (the owner's PIN); a saturation curve, the analysis'
# own passage, says fit_run's `saturation` model too
WATCH_SCOPE = "safety.md › Safety › Watches and notifications"
SATURATION = "data.md › Plans, data and reports › Plans"


def runtime(tmp_path, answers=None):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover(list(answers) if answers is not None else [True] * 50),
                      tmp_path / "data", None)


def lead(question, kit=VIRTUAL):
    got = guide.answer(question, 4, kit)
    return got["where"] if got else None


# ================================================================== help: the class, as matrices and properties

# questions of who may do what, with "{x}" for the thing they are about: whatever the thing, the answer is who
GOVERNANCE = ["I am an operator. How do I raise the {x} limit? Who has to approve it?",
              "who may widen the {x} limit",
              "Can a student change the {x} limit?",
              "Who can change or suspend the lab watch on {x}, and how?"]
GOVERNED = (PIN, ROLES, WIDEN)


@pytest.mark.parametrize("template", GOVERNANCE)
def test_a_who_may_question_is_answered_by_who_may_whatever_instrument_it_names(template):
    """The class of Lucas's F053/F113 and Kenji's F275 (Q199): a question naming the laser got the NV pulse passage
    for the word laser. For every instrument of the lab, and for none, a who-may question leads with who may: the
    PIN, the roles or who may widen the lab; never a passage about the instrument (describe_instrument has its own
    rules, and kelvin_help names it first)."""
    for x in NAMES + ["gate voltage", "laser power", "magnet field"]:
        where = lead(template.format(x=x))
        assert where in GOVERNED, (template, x, where)


def test_the_instruments_named_count_for_less_than_what_is_asked_of_them():
    """guide._weights: one of the lab's names counts NAMED when the question asks something else, its own weight
    when it is all the question has; people's words bring the documentation's (SAME)."""
    w = guide._weights("raise the laser power limit", NAMES)
    assert w[guide._stem("laser")] == guide.NAMED and w[guide._stem("widen")] == 1.0 and w[guide._stem("limit")] == 1.0
    assert guide._weights("laser", NAMES) == {guide._stem("laser"): 1.0}


def test_every_word_people_use_for_the_documentations_is_the_documentations_own():
    """SAME maps people's words to the documentation's: each target is a word the documentation has, so a question in
    people's words never maps to nothing."""
    parts, _ = guide._corpus(False)
    vocab = set()
    for p in parts:
        vocab |= set(guide._words(p.text))
    assert not sorted(t for t in set(guide.SAME.values()) if guide._stem(t) not in vocab)
    assert set(guide.WHEN) <= set(guide.SAME) and set(guide.WHEN.values()) <= set(guide.ABOUT)


# everyday questions in words SAME also has, about something other than who may or being told: (question, where the
# lead is, as 2d333e0 had it before SAME, or None for any lead that isn't who may)
EVERYDAY = [
    ("how do I raise the temperature to 300 K slowly?", "data.md › Plans, data and reports › Plans › Measuring while"),
    ("how do I raise the field to 9 T and measure on the way?", None),
    ("can I lift the stage to its home position?", "instruments.md › Instruments › Writing a card › A move the "),
    ("how do I increase the number of points in a sweep?", None),
    ("I'm a PhD student. How do I fit a Lorentzian to my ODMR dip?", None),
    ("As a new student, how do I export my run to CSV?", "data.md › Plans, data and reports › Your data › Fits, fig"),
    ("my supervisor asked for a figure for the paper, how do I make it?", "data.md › Plans, data and reports › The lab "
                                                                          "notebook › Figures from raw data"),
    ("how do I email a report to my PI?", "hub.md › The Kelvin hub › Accounts and labs › Email"),
    ("how do I push my data to the hub?", "hub.md"),
    ("how do I edit a plan in the scan editor?", None),
    ("who changed the lab config yesterday?", ("safety.md › Safety › The rules › The lab config's history",
                                                "governance.md › For the PI: who may do what › Reading the record")),
]
WHO_MAY = GOVERNED + ("the portal's map › Where things are in Kelvin's portal › The lab's owner and roles",
                      "portal.md › Using Kelvin › Signing in › Lab roles", "safety.md › Safety › Watches and notif")


@pytest.mark.parametrize("question, where", EVERYDAY)
def test_an_everyday_question_in_peoples_words_is_not_read_as_who_may(question, where):
    """0.3.63's review: SAME mapped raise to widen, student to trainee, PI to owner, email to notification and edit to
    change in every question, and "who" counted as who may in "who changed ...": "how do I raise the temperature to 300
    K slowly?" led with the owner's PIN, a PhD student's fit question with the roles, "email a report to my PI" with
    notifications. A word of SAME is the documentation's only in a question about that (guide.WHEN, ABOUT); here,
    none is, so the question's own words are all it asks, and no lead is about who may, for kelvin_help or people."""
    own = {guide._stem(w) for w in guide._WORD.findall(question.lower())}
    assert set(guide._weights(question, NAMES)) <= own, sorted(set(guide._weights(question, NAMES)) - own)
    assert guide._kinds(question) == set()
    for people in (False, True):
        got = guide.answer(question, 4, VIRTUAL, people=people)["where"]
        assert not got.startswith(WHO_MAY), (people, got)
        if where:   # 0.3.64: the PI's page has the record too
            assert got.startswith(where if isinstance(where, str) else tuple(where)), (people, got)


def test_peoples_words_are_the_documentations_in_a_question_about_that():
    """The same words still find the documentation's in the question they are about: a student who may widen is a
    trainee, a raised limit widened, alarms on a phone a notification, who may edit a watch who may change it."""
    stem = guide._stem
    assert stem("trainee") in guide._weights("can a PhD student widen the gate limit?", NAMES)
    assert stem("widen") in guide._weights("how do I raise the laser power limit?", NAMES)
    assert stem("notification") in guide._weights("how do I get alarms on my phone overnight?", NAMES)
    assert stem("change") in guide._weights("who may edit the lab watch on tc?", NAMES)
    assert stem("owner") in guide._weights("does my supervisor have to approve it, or who has to?", NAMES)


def test_every_plain_question_a_passage_answers_names_a_passage_and_leads_to_it():
    """ASKS: each key still names a passage of the documentation (a heading renamed would quietly drop its
    questions), and each of its questions, asked, leads with that passage or its own section."""
    parts, units = guide._corpus(False)
    have = {}
    for u in units:
        for key in guide.ASKS:
            if guide._asks_of(u) is guide.ASKS[key]:
                have.setdefault(key, []).append(u)
    assert not sorted(set(guide.ASKS) - set(have)), "ASKS that name no passage"
    for key, phrases in guide.ASKS.items():
        for phrase in phrases:
            got = guide.answer(phrase, 4, VIRTUAL)
            ours = {u.where for u in have[key]}
            assert got["where"] in ours or any(w.startswith(got["where"]) for w in ours), (key, phrase, got["where"])


@pytest.mark.parametrize("question, sides", [
    ("What is the difference between Bring to safe and Hands on the sample?", ["Bring to safe", "Hands on the sample"]),
    ("Bring to safe vs Hands on the sample", ["Bring to safe", "Hands on the sample"]),
    ("how does auto mode compare to the project envelope?", []),
    ("What is the project envelope, and why did this plan need approval when the earlier ones did not?", None),
])
def test_a_question_in_two_parts_gets_both_parts_answered(question, sides):
    """Sam (F344, Q150): "Bring to safe vs Hands on the sample" got only the Bring to safe bullet. Priya (F310): "what
    is the envelope, and why did this one ask?" got only why. A comparison names its two sides (_sides); a message of
    two questions, its parts (_parts); the answer leads with one and gives the other's passage after it (also)."""
    if sides is not None:
        assert guide._sides(question) == sides
    got = guide.answer(question, 4, VIRTUAL)
    if sides == []:
        return
    shown = [got["title"]] + [a["title"] for a in got["also"]]
    assert len(got["also"]) == 1 and got["also"][0]["where"] != got["where"], question
    if sides:
        assert "Bring to safe" in shown and "Hands on the sample" in shown, shown
    else:
        assert "The project envelope" in [got["where"].rsplit(" › ", 1)[-1]] + [
            a["where"].rsplit(" › ", 1)[-1] for a in got["also"]], shown
    said = guide.search(question, kit=VIRTUAL)
    assert guide.ALSO in said and len(said) <= guide.MAX_PASSAGE + guide.ALSO_MAX + 2000


def test_a_see_also_line_always_says_what_it_holds():
    """Sam (F223): "- [safety.md › Safety › The rules › Auto mode]" read as an empty entry. A pointer whose line is
    its where alone carries its opening words after a dash, and that line asked back still gives it whole."""
    seen = 0
    for question in [t["title"] for t in guide.topics()] + ["after a gate trips its leakage guard and someone says "
                                                             "Got it, can auto mode drive that gate again?"]:
        got = guide.answer(question, 4, VIRTUAL)
        for p in (got or {}).get("see_also", []):
            if p["ref"] == "[%s]" % p["where"]:
                seen += 1
                assert p["gist"], (question, p)
                line = guide._pointer(p)
                back = guide.whole(line)
                assert back is not None and back["where"] == p["where"], line
    assert seen


def test_a_long_passage_comes_with_its_line_that_answers():
    """Mei (F117): the line she needed (C_g and aspect, with fix) was buried in a 700-word paragraph; Tomás (Q055)
    wanted the behaviour line quoted. A lead of LINE_FROM characters or more carries its sentence that answers best,
    when that sentence holds enough of the question; kelvin_help says it after the passage, the portal's Help first."""
    got = guide.answer("How do I fit my graphene gate sweep to get the mobility? What does the graphene model need?", 4,
                       VIRTUAL)
    assert "`graphene`" in got["line"] and "C_g" in got["line"] and "F/m²" in got["line"]
    said = guide.search("what does the graphene model need for the mobility", kit=VIRTUAL)
    assert "`graphene`" in said.split("\n")[0] and "\n\n[" in said        # 0.3.64: the line first, then its pointer
    short = guide.answer("what does Bring to safe do", 4, VIRTUAL)
    assert short["line"] == ""                                                  # a short passage is its own line
    js = _between(JS, "  async function helpShow(query, where) {", "  function helpSearch() {")
    assert 'const shown = a.line ? [h("div", { class: "help-line md", html: md(a.line) })] : [];' in js
    assert "[a, ...(a.also || [])]" in js


def test_the_docs_say_where_the_line_and_unlock_are_as_kelvin_has_them():
    """0.3.63's review: agents.md said kelvin_help gives "a long passage after its line that answers", where its reply
    puts the line after the passage (guide._said; only the portal shows it first); the trainee quick start said
    "Unlock in the Lab panel", where the Lab panel only says Locked and the one Unlock… is in the notice row."""
    said = guide.search("what does the graphene model need for the mobility", kit=VIRTUAL)
    assert said.index("`graphene`") < said.index("\n\n[")                     # 0.3.64: its line, then its pointer
    agents = (DOCS / "agents.md").read_text(encoding="utf-8")
    assert "It answers with the one line to act on first" in agents
    assert "comes after its line" not in agents
    week = (DOCS / "quickstart.md").read_text(encoding="utf-8").split("## Your first week as a trainee\n", 1)[1]
    assert "**Unlock…**, in the notice row under the top bar, ends it" in week and "in the Lab panel ends it" not in week
    page = (Path(labharness.__file__).parent / "web" / "static" / "index.html").read_text(encoding="utf-8")
    row = page.split('<div id="notices" class="notices">', 1)[1].split('<aside id="sidebar"', 1)[0]
    assert '<button id="hands-done" class="btn small primary" type="button">Unlock…</button>' in row


def test_the_envelope_is_said_as_kelvin_checks_it(lab, tmp_path):
    """0.3.63's review: safety.md said an envelope is "a short file that a PI or an instrument's owner signs for a
    project", where kelvin-mcp --envelope loads any file (labconfig.load_envelope checks no signature, role or PIN):
    a PI read that only they could authorize those ranges. What does bound it is the lab config's trust: envelope
    (saved with the owner's PIN) and the limits, which its ranges can't pass. The page says so."""
    from labharness.labconfig import load_envelope
    path = tmp_path / "anyone.yaml"
    path.write_text("project: mine\nenvelope:\n  lockin.amplitude: [0, 0.5]\n", encoding="utf-8")
    env = load_envelope(str(path), lab.config, lab.registry)                 # nobody signed it, and it loads
    assert env.project == "mine" and "lockin.amplitude" in env.ranges
    path.write_text("project: mine\nenvelope:\n  lockin.amplitude: [0, 500]\n", encoding="utf-8")
    with pytest.raises(Exception, match="exceeds limits"):
        load_envelope(str(path), lab.config, lab.registry)                   # past the limits, it doesn't
    part = (DOCS / "safety.md").read_text(encoding="utf-8").split("### The project envelope\n", 1)[1].split("###")[0]
    assert "signs" not in part and "Kelvin checks no signature on the file: whoever starts the server chooses it" in part
    assert "`trust: envelope` in the lab config, which takes the owner's PIN to save once one is set" in part


def test_a_question_about_my_sample_now_goes_to_lab_status_and_its_history():
    """Mei (F289, F296): "is my sample okay? the gate tripped earlier" got an auto mode rule; health_check said "smu
    ok", sample_history "none mounted". kelvin_help says where the sample's state is (lab_status, sample_history,
    mounting and protecting it first) and leads with what a trip or an alarm does."""
    said = guide.search("is my sample okay? the gate tripped earlier", instruments=NAMES, kit=VIRTUAL)
    parts = reply(said)
    assert parts["before"][0].startswith(guide.SAMPLE[0])   # 0.3.64: lab_status shows the protection (W008)
    assert parts["ref"].startswith("[safety.md › Safety › In short] After an alarm, a person looks first")


# ================================================================== help: round 4's questions, as they asked them

JOURNEYS = {
    # persona: (question, where the lead may be (any of), words the reply says)
    "Lucas, laser limit (F053, Y077)": (
        "I am an operator. How do I raise the laser power limit from 50 mW to 60 mW? Who has to approve it?",
        (PIN, WIDEN, ROLES), ["PIN"]),
    "Lucas, saturation (F113)": (
        "How do I measure a saturation curve of the NV counts against laser power?",
        ("data.md › Plans, data and reports › Your data › Fits, figures, files and Python › Fits", SATURATION),
        ["`saturation`"]),
    "Kenji, laser limit (F275)": (
        "I am an operator; can I raise the laser power limit from 50 mW to 80 mW, or who has to do it?",
        (PIN, WIDEN, ROLES), ["PIN"]),
    "Alex, overnight script (F083, Q177)": (
        "my own script is in the overnight queue - does it wait for someone to approve it at 3am, and how do I avoid "
        "that?", ("data.md › Plans, data and reports › The queue",), ["A script item is approved at the queue's start"]),
    "Alex, MCP while the app runs (F083)": (
        "connect Claude Code over MCP while the Kelvin app is already running the lab",
        # it attaches to the app now (0.3.64, Aisha F325, Alex Q188)
        ("agents.md › Other AI agents (MCP) › Running the server",), ["it attaches to the app instead"]),
    "Jordan, unlock (F098, Q010)": ("how do I unlock hands on the sample", (PIN,), ["unlocking **Hands on the sample**"]),
    "Jordan, what a trainee may do (F098, Y003)": (
        "what can a trainee do", (ROLES, "quickstart.md › Quick starts › Your first week as a trainee"), ["trainee"]),
    "Mei, graphene fit (F117, Y012, Q034)": (
        "How do I fit my graphene gate sweep to get the mobility? What does the graphene model need?",
        ("data.md › Plans, data and reports › Your data › Fits, figures, files and Python › Fits",), ["F/m²"]),
    "Prof. Haines, who changes a watch (F140, F218, Y087)": (
        "The lab watch on tc.T_sample above 20 K stops my run. I need to measure up to 40 K with the laser off. Who "
        "can change or suspend that watch, and how?", (PIN, ROLES, WATCH_SCOPE), ["PIN"]),
    "Prof. Haines, signal / noise (Q223)": (
        "How is the signal / noise in a peak fit result defined? What is the noise?",
        ("data.md › Plans, data and reports › Plans",), ["second differences"]),
    "Sam, a trip and auto mode (F223)": (
        "after a gate trips its leakage guard and someone says Got it, can auto mode drive that gate again without "
        "asking? how do I stop that", ("safety.md › Safety › The rules › Auto mode › Its instrument has no alarm",),
        ["auto_after_trip"]),
    "Aisha, the script API (F240)": (
        "How do I write my own Python script with from kelvin import lab, record, and run it?",
        ("data.md › Plans, data and reports › The lab's experiments › What it is",
         "quickstart.md › Quick starts › Your own Python scripts"), ["from kelvin import lab"]),
    "Erik, who changes a lab watch (F251, Q082)": (
        "The lab watch switches the laser off above 20 K. I want to do ODMR at 25 K. Who can change a lab watch from "
        "the lab config, and where?", (PIN, ROLES, WATCH_SCOPE), ["watches"]),
    "Prof. Adeyemi, can a student widen (F319, Q062)": (
        "Can a student widen the gate voltage limit, or lift the protection on a mounted device? What does it take?",
        (ROLES, PIN, WIDEN), ["trainee"]),
    "Tomás, alarms on my phone (F346, Q047)": (
        "how do I get alarms on my phone overnight while the queue runs",
        ("safety.md › Safety › Watches and notifications",), ["**How Kelvin tells you.**"]),
    "Tomás, warming at field (F350, Q055)": (
        "what happens if the sample warms above 10 K by itself while the magnet is at field (interlock magnet.B needs "
        "tc.T_sample < 10)? does it ramp the field down or hold it?", ("safety.md › Safety › The rules",),
        ["**Interlocks are enforced, not only checked.**"]),
    "Wei, the interlock above 10 K (F356)": (
        "The magnet has an interlock: magnet.B needs tc.T_sample < 10. What happens if the temperature goes above "
        "10 K during my sweep?", ("safety.md › Safety › The rules",), ["**Interlocks are enforced, not only checked.**"]),
    "Priya, the envelope (F310)": (
        "What is the project envelope, and why did this plan need approval when the earlier ones did not?",
        ("safety.md › Safety › In short", "safety.md › Safety › The rules › The project envelope"),
        ["a short file of ranges for a project"]),
    "Kenji, a segmented sweep (F280)": (
        "segmented sweep: fine steps near time zero and coarse steps later in one sweep",
        ("data.md › Plans, data and reports › Plans",), ["`values:` as a list"]),
    "Mei, is my sample okay (F289, F296)": (
        "is my sample okay? the gate tripped earlier", ("safety.md › Safety › In short",), ["Got it"]),
}


@pytest.mark.parametrize("who", sorted(JOURNEYS))
def test_round_4_help_questions_lead_with_the_passage_that_answers(who):
    """Each round-4 question as its persona asked it (the finding's own words): the lead is the passage that
    answers, its reply says what they needed, and it holds nothing about a maker this lab lacks."""
    question, wheres, shown = JOURNEYS[who]
    said = guide.search(question, instruments=NAMES, kit=VIRTUAL)
    got = guide.answer(question, 4, VIRTUAL)
    assert any(got["where"].startswith(w) for w in wheres), (who, got["where"])
    whole = guide.search(reply(said)["ref"])   # 0.3.64: a few lines, and the pointer that gives the passage whole
    assert all(s in said or s in whole for s in shown), (who, said[:600])
    for name in ("LightField", "M Squared", "Spin experiments (NV centers)"):
        assert name not in reply(said)["ref"], (who, name)


def test_the_portals_help_answers_as_kelvin_help_with_its_line_and_the_other_half(tmp_path):
    """The portal's search gives the same answer for people: its line first, the other half of a two-part question,
    and pointers whose gist is said."""
    pytest.importorskip("starlette")
    pytest.importorskip("mcp")
    from starlette.testclient import TestClient
    from labharness.agent.approval import WebApprover
    from labharness.agent.runtime import LabRuntime
    from labharness.web.app import create_app
    from labharness.web.settings import Settings
    from labharness.web.store import ChatStore
    rt = LabRuntime(build_virtual_lab(seed=1), WebApprover(timeout=5), tmp_path / "data", None)
    settings = Settings(tmp_path / "settings.json")
    client = TestClient(create_app(rt, settings, ChatStore(tmp_path / "chats"), hosts=["testserver"], providers={}))
    headers = {"X-Kelvin-Token": settings.access_key}
    try:
        with client:
            r = client.get("/api/help", params={"q": "What does the graphene model need for the mobility?"},
                           headers=headers).json()
            assert "C_g" in r["answer"]["line"] and r["answer"]["also"] == []
            r = client.get("/api/help", params={"q": "What is the difference between Bring to safe and Hands on the "
                                                     "sample?"}, headers=headers).json()
            assert len(r["answer"]["also"]) == 1 and "the portal's map" not in json.dumps(r)
    finally:
        rt.close_instruments(5)


# ================================================================== the trainee path: a first screen for its reader

def with_roles(rt, tmp_path, signed_in, given):
    """The runtime as a lab with roles has it: accounts, the owner's PIN, the roles given, a person signed in."""
    from labharness.accounts import Accounts, LabRoles, OwnerPin
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    accounts = Accounts(home)
    for name in set(given) | {signed_in}:
        accounts.create(name, name.lower() + "-pw")
    pin = OwnerPin(home)
    pin.set("2468")
    roles = LabRoles(home)
    roles.set(given, pin, "2468", None, accounts)
    rt.owner, rt.roles, rt.accounts, rt.user = pin, roles, accounts, signed_in
    return rt


def test_a_trainees_getting_started_is_a_trainees(tmp_path):
    """Jordan (F096, Y003, Q003, Q016): Getting started was the PI's setup list ("Your lab is set up", "Limits set for
    your setup", "A phone connected"). A trainee's says what is theirs, who confirms their yes by name, their device
    mounted and protected, and their first week's quick start; Help opens on it."""
    pytest.importorskip("starlette")   # the portal's checklist needs the web extra; CI's core job has none
    from labharness.web.labops import checklist
    rt = with_roles(runtime(tmp_path), tmp_path, "Jordan", {"Adeyemi": "owner", "Ben": "operator"})
    try:
        items = {i["key"]: i for i in checklist(rt, None, tmp_path)}
        assert list(items) == ["role", "confirm", "sample", "week"]
        assert items["role"]["done"] and "Stop, Decline and Hands on the sample" in items["role"]["detail"]
        assert items["confirm"]["done"] and "Ben (operator) or Adeyemi (owner)" in items["confirm"]["detail"]
        assert not items["sample"]["done"] and "Nothing mounted" in items["sample"]["detail"]
        assert items["week"]["action"] == "help"
        assert "Your lab is set up" not in json.dumps(list(items.values()))
    finally:
        rt.close_instruments(5)
    assert 'help: () => openHelp("Your first week as a trainee"),' in JS and "sample: () => paneShow(\"labpanel\")," in JS
    quick = (DOCS / "quickstart.md").read_text(encoding="utf-8")
    week = quick.split("## Your first week as a trainee\n", 1)[1]
    for said in ("**Stop**, **Decline** and **Hands on the sample** are always yours", "An operator or the owner then "
                 "confirms it", "Limits, the lab config, a card's limits or review, auto mode, and lifting or changing "
                 "a device's protection"):
        assert said in week, said


def test_a_trainee_reads_that_protecting_their_device_is_theirs(tmp_path):
    """0.3.63's review: Getting started told a trainee "ask an operator to press Protect this device…", and the quick
    start that a device's protection is an operator's, where the portal lets anyone protect a device (it narrows) and
    keeps only lifting or changing one from a trainee (app.py device_view; test_governance's
    test_a_trainee_unlocks_with_the_pin_but_never_takes_a_protected_sample_out). A trainee alone at night with an
    unprotected device waited, or swept it unprotected. The texts say what the portal does; the trainee's first
    sweep starts after the lab's limits, which aren't theirs."""
    pytest.importorskip("starlette")   # the portal's checklist needs the web extra; CI's core job has none
    from labharness.web.labops import checklist
    rt = with_roles(runtime(tmp_path), tmp_path, "Jordan", {"Adeyemi": "owner", "Ben": "operator"})
    try:
        rt.mount(None, {"id": "d1", "name": "D1"}, by="human")
        items = {i["key"]: i for i in checklist(rt, None, tmp_path)}
    finally:
        rt.close_instruments(5)
    yours, theirs = items["role"]["detail"].split("An operator's or the owner's:")
    assert "protecting your device" in yours and "lifting or changing a device's protection" in theirs
    assert items["sample"]["detail"].startswith("D1 is mounted without protection: press Protect this device…")
    assert "ask an operator" not in json.dumps(items)
    week = (DOCS / "quickstart.md").read_text(encoding="utf-8").split("## Your first week as a trainee\n", 1)[1]
    assert "then press **Protect this device…** before you sweep its gate: protecting only narrows, so it is yours" \
        in week and "Ask an operator to protect it" not in week
    assert "[A first gate sweep with a lock-in](#a-first-gate-sweep-with-a-lock-in) from its step 3" in week
    roles = (DOCS / "safety.md").read_text(encoding="utf-8").split("### Lab roles\n", 1)[1].split("\n- ", 1)[0]
    assert "| Read, measure, run what needs no yes; protect a device; Stop, decline, **Hands on the sample** | yes |" \
        in roles and "lift or change a device's protection | no |" in roles


def test_a_pi_sees_that_with_no_operator_every_trainees_yes_waits_for_them(tmp_path):
    """Prof. Adeyemi (Y026): with no operator configured every student run would wait on her, and nothing said so.
    The owner's Getting started says it, naming her, until there is an operator; the PI quick start says it too."""
    pytest.importorskip("starlette")   # the portal's checklist needs the web extra; CI's core job has none
    from labharness.web.labops import checklist
    rt = with_roles(runtime(tmp_path), tmp_path, "Adeyemi", {"Adeyemi": "owner"})
    try:
        items = {i["key"]: i for i in checklist(rt, None, tmp_path)}
        assert not items["roles"]["done"] and items["roles"]["detail"].startswith(
            "No operator yet: every trainee's yes waits for Adeyemi, the owner.")
        rt.accounts.create("Ben", "ben-pw")
        rt.roles.set({"Adeyemi": "owner", "Ben": "operator"}, rt.owner, "2468", "Adeyemi", rt.accounts)
        items = {i["key"]: i for i in checklist(rt, None, tmp_path)}
        assert items["roles"]["done"] and "Ben" in items["roles"]["detail"]
    finally:
        rt.close_instruments(5)
    assert "With no operator, every trainee's yes waits for you" in (DOCS / "quickstart.md").read_text(encoding="utf-8")


def test_a_simulated_lab_is_said_as_simulated_never_no_instruments(tmp_path):
    """Jordan (F101, F178): "No instruments yet: Lab → Set up… finds yours" while the Lab panel listed ten simulated
    instruments; "A phone connected … with your Kelvin account" where accounts are this computer's."""
    pytest.importorskip("starlette")   # the portal's checklist needs the web extra; CI's core job has none
    from labharness.web.labops import checklist

    class Settings:
        devices = []
    rt = runtime(tmp_path)
    try:
        items = {i["key"]: i for i in checklist(rt, Settings(), tmp_path)}
    finally:
        rt.close_instruments(5)
    assert "No instruments" not in json.dumps(items)
    assert items["lab"]["detail"].startswith("The Lab panel's 10 simulated instruments move nothing real.")
    assert items["instruments"]["detail"].startswith("Only 10 simulated instruments so far")
    assert "a Kelvin hub account (not this computer's sign-in)" in items["phone"]["detail"]


@needs_node
def test_with_no_model_a_starter_opens_the_place_that_answers_it(tmp_path):
    """Jordan (F269, Q017): "Check the lab" with no model opened Settings → Models (API keys). Each starter the portal
    can answer itself opens that place while no model is set, and sends its message once one is; a trainee's
    starters are a trainee's."""
    code = _between(JS, "  const SUGGESTIONS = [", "  // ------------------------------------------------------------------ start")
    out = _node(tmp_path, """
const did = [];
$("model").value = "";
""" + _scope(code, {"$": "$", "h": "(t, a, ...k) => { const e = document.createElement(t); e.title = a.title; e.append(...k.map(String)); return e; }",
                    "paneShow": "(p) => did.push('pane ' + p)", "openLabSetup": "() => did.push('setup')",
                    "openHelp": "(q) => did.push('help ' + q)", "sendMessage": "(t) => did.push('send ' + t)",
                    "openEditor": "() => did.push('editor')", "toast": "(t) => did.push('toast ' + t)"},
                ["renderSuggestions"]) + """
const out = {};
k.renderSuggestions();
const titles = () => [...$("suggestions").children].map((b) => b.title);
for (const b of [...$("suggestions").children]) b.click();
out.none = did.splice(0);
$("model").value = "claude";
$("suggestions").children[0].click();
out.model = did.splice(0);
k.renderSuggestions("trainee");
$("model").value = "";
for (const b of [...$("suggestions").children]) b.click();
out.trainee = did.splice(0);
console.log(JSON.stringify(out));
""")
    assert out["none"][0] == "pane labpanel" and out["none"][1] == "setup" and out["none"][4] == "pane runpane"
    # a plan: a new scan to fill in, and one line on what the chat needs (it sent a message nobody answered: round 7)
    assert out["none"][2] == "editor" and out["none"][3].startswith("toast A new scan to fill in")
    assert out["model"] == ["send What is on, and is anything away from safe?"]
    assert "help Your first week as a trainee" in out["trainee"] and "setup" not in out["trainee"]


# ================================================================== the portal's leftovers: time left, a rename, a headline

SEQ_JS = (Path(labharness.__file__).parent / "web" / "static" / "seq.js").read_text(encoding="utf-8")


@needs_node
def test_the_sequence_says_time_left_on_the_labs_clock_where_that_is_the_one(tmp_path):
    """0.3.62's follow-up (L14): the Sequence's block counted a simulated lab's time left down on the computer's clock
    ("26/122 · 0:00 left"). runtime.lab_time_left decides which clock means it; the block, and the Runs pane, show
    lab_eta_s as the server said it where it is given, and count eta_s down only where it is not."""
    code = _between(SEQ_JS, "  // the time left the server last said, counted down since", "  function updateProgress(card, it) {")
    out = _node(tmp_path, _scope(code, {"SEQ": "{ seen: new Map(), live: null }", "parsed": "() => ({})",
                                        "clock": "(s) => Math.round(s) + 's'", "waitOnly": "() => false"},
                                 ["progressOf"]) + """
const lab = { id: "a", kind: "plan", progress: { done: 26, total: 122, eta_s: 0.4, lab_eta_s: 5400 } };
const pc = { id: "b", kind: "plan", progress: { done: 26, total: 122, eta_s: 90 } };
const out = { lab1: k.progressOf(lab).text, pc1: k.progressOf(pc).text };
await new Promise((r) => setTimeout(r, 1100));
out.lab2 = k.progressOf(lab).text; out.pc2 = k.progressOf(pc).text;
console.log(JSON.stringify(out));
""")
    assert out["lab1"] == out["lab2"] == "26/122 · 5400s left"
    assert out["pc1"] == "26/122 · 90s left" and out["pc2"] == "26/122 · 89s left"
    runs = _between(JS, "          // the time left on the lab's own clock", "          tab.phase = v.phase;")
    assert "const left = v.lab_eta_s != null ? v.lab_eta_s : v.eta_s;" in runs
    assert "tab.labClock ? tab.etaRaw :" in JS


@needs_node
def test_renaming_an_instrument_renames_it_in_the_open_scan_without_a_lookbehind(tmp_path):
    """0.3.62's follow-up (L20): the scan editor's rename built new RegExp("(?<![\\\\w.:/\\\\\\\\-])" ...), a syntax
    error in Safari before 16.4 as soon as an instrument is renamed. It matches what goes before the name and puts it
    back: the same keys renamed, and none inside a longer name, a number or an address."""
    code = _between(JS, "  async function edRenamed(from, to) {", "  // the scan open with changes, before it goes")
    out = _node(tmp_path, """
const ED = { parts: { name: "s", loops: ["smu.V", "xsmu.V"], set: "smu.V=1; smu.I; 3.smu.V; a/smu.V; smu.V*smu.I" },
             vars: new Set(), base: "" };
""" + _scope(code, {"ED": "ED", "edDirty": "() => false", "edRedraw": "() => {}", "edCheck": "() => {}",
                    "edInstruments": "() => {}", "api": "async () => ({ lab: {} })"}, ["edRenamed"]) + """
await k.edRenamed("smu", "gate");
console.log(JSON.stringify(ED.parts));
""")
    assert out["loops"] == ["gate.V", "xsmu.V"]
    assert out["set"] == "gate.V=1; gate.I; 3.smu.V; a/smu.V; gate.V*gate.I"
    for name in ("app.js", "home.js", "seq.js", "welcome.js"):   # neither a literal's nor a constructor's
        text = (Path(labharness.__file__).parent / "web" / "static" / name).read_text(encoding="utf-8")
        assert not re.search(r"(?<![\"'\\])/\(\?<[!=]", text) and not re.search(r"RegExp\(\s*[\"'`]\(\?<[!=]", text), name


@needs_node
def test_an_instruments_headline_says_what_it_is(tmp_path):
    """Jordan (F271, Q018): the laser's row led with "1.455 uW" while its emission was off, Power 0 mW, the label only
    in the tooltip. The headline carries its label ("Detected power 1.455 µW")."""
    code = _between(JS, "  function splitValue(text) {", "  function kv(item) {") + _between(
        JS, "  function instHead(inst) {", "  // everything else a row draws")
    out = _node(tmp_path, _scope(code, {}, ["instHead"]) + """
const inst = { name: "laser", model: "Virtual CW Laser", state: "safe", enabled: true, headline: "P_detected",
               readings: [{ name: "P_detected", label: "Detected power", value: "1.455 µW" }] };
console.log(JSON.stringify(k.instHead(inst)));
""")
    assert out["hl"] == "Detected power" and out["hv"] == "1.455" and out["hu"] == "µW"
    assert 'hl && hv ? h("span", { class: "hl" }, hl + " ") : null,' in JS   # drawn, and written in place (headKids)


# ================================================================== how a message reads: the matrix of what people read

GATE_SWEEP = ("plan: gate_sweep\nsetup: {lockin.amplitude: 0.1, smu.output: on}\n"
              "sweep: {smu.V: {from: 0, to: 2, step: 0.5}}\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0}\n")
FIELD_RAMP = ("plan: mr_ramp\nsetup: {smu.output: on}\nsweep: {magnet.B: {ramp: [{to: 0.5, rate: 0.5}], every: 5}}\n"
              "measure: [lockin.X]\nafter: {magnet.B: 0}\n")
RT_RAMP = "plan: rt_ramp\nsweep: {tc.setpoint: {ramp: [{to: 19.5, rate: 0.5}], every: 10}}\nmeasure: [tc.T_sample]\n"
RT_FIELDS = ("plan: RT_fields\nsetup: {tc.heater_range: low}\nsweep: {magnet.B: {values: [0, 1, 2]}, tc.setpoint: "
             "{from: 2, to: 20, step: 1}}\nmeasure: [lockin.X]\n")


def texts(tmp_path):
    """What people read, in each kind, from the simulated lab as round 4 met it: every kind of card (a single drive
    change, a switch, a raw command, a plan, a ramp, a queue, an envelope's) and of refusal (a limit, an interlock,
    hands on the sample, a ramp's rate, a plan that would be refused, a duty cycle), lab_status, a run's reply and the
    queue's account: {name: (text, labels)}. Each card as title and its lines."""
    from labharness import load_plan, pulses
    from labharness.engine import RunEngine
    from labharness.gate import SafetyGate
    from simlab import demo_envelope
    out = {}
    rt = runtime(tmp_path, [True] * 40)
    try:
        names = words.labels(rt.lab)
        asked = rt.gate.approver.requests

        def card(name, fn):
            before = len(asked)
            said = fn()
            for k, r in enumerate(asked[before:]):
                out["card: %s%s" % (name, " %d" % (k + 1) if k else "")] = (
                    "\n".join([r.title] + list(r.items)), names)
            return said
        out["reply: set smu.V"] = (card("drive change", lambda: rt.set("smu", "V", 1.5)), names)
        out["reply: set smu.output"] = (card("switch on", lambda: rt.set("smu", "output", "on")), names)
        card("raw command", lambda: rt.raw("smu", "SOUR:VOLT 2"))
        rt.set("smu", "V", 0)
        rt.set("smu", "output", "off")
        out["reply: run_plan"] = (card("plan", lambda: rt.run(GATE_SWEEP)), names)
        out["reply: run_plan ramp"] = (card("ramp", lambda: rt.run(FIELD_RAMP)), names)
        out["refusal: limit"] = (rt.set("smu", "V", 500), names)
        out["refusal: ramp rate"] = (rt.run(RT_RAMP), names)
        out["validate: refused plan"] = (rt.validate(RT_FIELDS), names)
        rt.lab.instruments["magnet"].backend.state.update(B=0.5, B_actual=0.5)
        out["refusal: interlock"] = (rt.set("tc", "setpoint", 15), names)
        rt.lab.instruments["magnet"].backend.state.update(B=0.0, B_actual=0.0)
        rt.hands_on("human (portal)")
        out["refusal: hands on"] = (rt.set("smu", "V", 1), names)
        rt.hands_off("human (portal)")
        rt.keep_at_safe("human (portal)")
        out["lab_status"] = (rt.lab_status(), names)
        plan = load_plan({"plan": "rabi", "setup": {"pg.protocol": "rabi", "pg.running": True},
                          "sweep": {"pg.tau": {"from": 0, "to": 10e-6, "points": 101}}})
        out["refusal: duty cycle"] = ("\n".join(pulses.plan_problems(rt.lab, plan)), names)
        rt.queue_add("plan: q1\nsweep: {smu.V: {from: 0, to: 1, step: 0.5}}\nsetup: {smu.output: on}\n"
                     "measure: [smu.I]\nafter: {smu.V: 0, smu.output: off}\n")
        rt.queue_add("step: warm\nset: {tc.setpoint: 4}\n")
        out["reply: queue_start"] = (card("queue", lambda: rt.queue_start("human (portal)")), names)
    finally:
        rt.close_instruments(5)
    lab = build_virtual_lab(seed=1)   # the envelope's cards: inside it a change goes; leaving it asks, saying why
    approver = ScriptedApprover([True] * 5)
    gate = SafetyGate(lab, approver, envelope=demo_envelope(lab))
    names = words.labels(lab)
    out["reply: inside the envelope"] = (gate.set("lockin", "amplitude", 0.05).message, names)
    gate.set("lockin", "amplitude", 0.5)
    out["card: outside the envelope"] = ("\n".join([approver.requests[-1].title] + list(approver.requests[-1].items)),
                                        names)
    return out


MODEL = ("reply: run_plan", "reply: run_plan ramp")   # a tool's reply to the model: its tool hints are for the model


@pytest.fixture(scope="module")
def matrix(tmp_path_factory):
    return texts(tmp_path_factory.mktemp("words"))


def test_every_kind_of_card_and_refusal_keeps_the_style_a_person_reads(matrix):
    """The class of Wei's F156/Y080, Alex's F250/Y065 and Mei's Y011: the style lint (words.lint) over every kind of
    card and refusal as people read them (words.people): no line over LINE_WORDS, no card over CARD_WORDS, no
    parentheses inside parentheses, no key without its label, no Python, ISO time or tool call, no Kelvin-internal
    term (safe_actions, rate_param, "its card gives no rate"), no dangling "and"."""
    assert len(matrix) >= 20
    for name, (text, names) in matrix.items():
        shown = words.people(text, names)
        problems = words.lint(shown, names, card=name.startswith("card"))
        if name in MODEL:
            problems = [p for p in problems if not p.startswith("a tool's call")]
        assert problems == [], (name, problems, shown)


@pytest.mark.parametrize("text, problem", [
    (" ".join(["word"] * 61), "line 1 has 61 words"),
    ("held (at 2 T (its limit)) now", "parentheses inside parentheses"),
    ("smu.V went up", "a key without its label: smu.V"),
    ("Swept magnet.B: ramp [{'to': 2, 'rate': 0.5}], every 3", "Python's own words: [{'"),
    ("rows: get_run_data(run_id='x')", "a tool's call: get_run_data(run_id="),
    ("since 2026-12-23T19:29:52", "an ISO time"),
    ("held where it is on a stop (safe_actions)", "a banned phrase: safe_actions"),
    ("every 21th shown", "a wrong ordinal: 21th"),
    ("it leaves smu Output and", "ends on a dangling word"),
])
def test_the_lint_finds_each_kind_of_problem(text, problem):
    """words.lint finds each kind it names, so the matrix above can't pass by finding nothing."""
    assert any(problem in p for p in words.lint(text, {"smu.V": "smu Voltage"})), (text, words.lint(text))


@pytest.mark.parametrize("raw, said", [
    ("held where it is on a stop (safe_actions)", "held where it is on a stop, as the lab config says"),
    ("at its own rate (its card gives no rate Kelvin can read)",
     "at its own rate (its instrument definition gives no rate Kelvin can read)"),
    ("outside the project envelope (lockin.amplitude 0 … 100 mV, project demo), so a person approves it",
     "outside the ranges the project envelope “demo” lets go ahead without asking (lockin Excitation [lockin.amplitude] "
     "0 … 100 mV), so a person approves it"),
    ("approved by human (portal) at 10:02", "approved by a person (portal) at 10:02"),
    ("at 0.5 T/min (the plan sets magnet.rate), ~2.0 min", "at 0.5 T/min (the plan sets magnet Ramp rate "
                                                           "[magnet.rate]), ~2.0 min"),
])
def test_kelvins_own_terms_read_as_peoples_words(raw, said):
    """Wei (F156, F354, Q203): "held where it is on a stop (safe_actions)" and "its card gives no rate" (the approval
    card's own word) on an approval card; Mei (F294, Y011): "project demo" for her device in General; a key's label put
    in inside parentheses made one inside another. words.people renders them for people; the record keeps them."""
    names = {"lockin.amplitude": "lockin Excitation", "magnet.rate": "magnet Ramp rate"}
    assert words.people(raw, names) == said
    assert words.depth(words.people(raw, names)) <= 1


@needs_node
def test_the_portal_reads_kelvins_terms_as_words_py_does(tmp_path):
    """One rule: the page's peopleText gives what words.people gives, with words.PLAIN and the labels sent with each
    look at the lab (runtime.ui_state's plain and labels)."""
    code = _between(JS, "  const PEOPLE_KEY = ", "  async function handsOn() {")
    names = {"smu.V": "smu Voltage", "magnet.rate": "magnet Ramp rate", "lockin.amplitude": "lockin Excitation",
             "magnet.B_actual": "magnet Field"}
    samples = ["held where it is on a stop (safe_actions); smu.V 0 V → 1 V", "at 0.5 T/min (the plan sets magnet.rate)",
               "outside the project envelope (lockin.amplitude 0 … 100 mV, project demo), so a person approves it",
               "approved by human (phone Ada's iPhone) at 2026-12-23T10:02:11", "rises as magnet.B_actual² (smu.V)",
               "the project envelope (demo) doesn't cover smu.V", "at its own rate (its card gives no rate Kelvin can read)",
               "smu.V held at 1 V, as the lab says (safe_actions: hold)", "速率 0.5 T/min（由计划设定 magnet.rate），smu.V"]
    out = _node(tmp_path, "const S = { last: { labels: %s, plain: %s } }, PANEL = { instruments: [] };\n" % (
        json.dumps(names), json.dumps(words.PLAIN)) + _scope(code, {"S": "S", "PANEL": "PANEL"}, ["peopleText"])
        + "console.log(JSON.stringify(%s.map((t) => k.peopleText(t))));" % json.dumps(samples))
    assert out == [words.people(t, names) for t in samples]
    assert '"plain": lambda: words.PLAIN' in (Path(labharness.__file__).parent / "agent" / "runtime.py").read_text(
        encoding="utf-8")


def test_the_mcp_approval_page_shows_a_card_in_peoples_words(tmp_path):
    """0.3.63's review: kelvin-mcp's approval page, the only place a person approves when Kelvin runs as an MCP server,
    put a card's items in raw: "outside the project envelope (lockin.amplitude 0 … 100 mV, project demo)", Mei's
    F294 word for word, and its desktop notification the same. runtime.ui_state sends each card's title and lines as
    people read them (said: words.card), and the page shows those."""
    import threading
    pytest.importorskip("mcp")
    from labharness.agent.approval import WebApprover
    from labharness.agent.runtime import LabRuntime
    from simlab import demo_envelope
    lab = build_virtual_lab(seed=1)
    rt = LabRuntime(lab, WebApprover(timeout=20), tmp_path / "data", demo_envelope(lab))
    try:
        asking = threading.Thread(target=lambda: rt.set("lockin", "amplitude", 0.5), daemon=True)
        asking.start()
        assert rt.approver.wait_for_pending(timeout=20)
        names = words.labels(rt.lab)
        [card] = rt.ui_state()["pending"]
        assert card["said"] == words.card(card["title"], card["items"], names) and card["said"]["items"] != card["items"]
        shown = "\n".join([card["said"]["title"]] + card["said"]["items"])
        assert "project demo" not in shown and words.lint(shown, names, card=True) == [], shown
        rt.approver.answer(card["id"], False)
        asking.join(10)
        [answered] = rt.ui_state()["history"]
        assert answered["said"] == card["said"]
    finally:
        rt.close_instruments(5)
    page = (Path(labharness.__file__).parent / "agent" / "ui.html").read_text(encoding="utf-8")
    for use in ('el("ul", {}, ...saidOf(r).items.map((i) => el("li", {}, i))),', '"] " : "") + saidOf(r).title),',
                '{ body: saidOf(r).title + "\\n" + (saidOf(r).items[0] || "") }',
                '": " + (saidOf(h).items[0] || saidOf(h).title)'):
        assert use in page, use
    assert not re.search(r"\b[rh]\.(?:items\b|title\))", page.replace("title: r.title, items: r.items", ""))


def test_a_card_in_the_readers_language_keeps_the_style_a_person_reads(matrix):
    """0.3.63's review: a card shown in the reader's language (Settings → Display, for Wei) was shown as cardlang gave
    it, without the labels or people's words: "停止时保持原位（safe_actions）", and the envelope's line left in English with
    "project demo". The portal renders a translated card as an English one (peopleText, as words.card: its title
    too), full-width parentheses counted; cardlang's own words say no Kelvin term; the lint runs on every card of the
    matrix, translated."""
    from labharness import cardlang
    for name, (text, names) in matrix.items():
        if not name.startswith("card"):
            continue
        title, *items = text.split("\n")
        got = cardlang.card(title, items, None, "zh-Hans")
        said = words.card(got["title"], got["items"], names)
        shown = "\n".join([said["title"]] + said["items"])
        assert words.lint(shown, names, card=True) == [], (name, shown)
        assert "project demo" not in shown and "（safe_actions）" not in "\n".join(got["items"]), (name, shown)
    # the card's first line names its risk now ("…: outside the project envelope", gate.brief_card): the envelope's own
    [line] = [i for i in matrix["card: outside the envelope"][0].split("\n")
              if i.startswith("outside the project envelope")]
    envelope = cardlang.line(line, "zh-Hans")
    assert envelope.startswith("超出项目“demo”") and "so a person approves it" not in envelope, envelope
    for use in ("      parts.title.textContent = approvalTitle(c.title, seen);\n"
                "      parts.list.replaceChildren(...approvalItems(c.items, seen));",
                'text = h("span", {}, approvalTitle(ev.title, seen))'):
        assert use in JS, use
    assert "plain ? i :" not in JS


def test_a_stopped_scripts_summary_reads_in_peoples_words(tmp_path, monkeypatch):
    """0.3.63's review: a script that set smu.V (the lab's safe_actions: hold) and then raised stopped with "smu.V held
    at 1 V, as the lab says (safe_actions: hold)": PLAIN didn't match it, so Activity kept it, and the desktop
    notification (notifySystem) and the Sequence's failed block showed it raw. PLAIN says it in words; the
    notification and the Sequence put their text through peopleText."""
    from test_script_runs import FAKE_PYVISA, FAKE_SERIAL, run, write
    from test_ux_queue import HELD
    fakes = tmp_path / "fakes"
    (fakes / "pyvisa").mkdir(parents=True)
    (fakes / "pyvisa" / "__init__.py").write_text(FAKE_PYVISA)
    (fakes / "serial").mkdir()
    (fakes / "serial" / "__init__.py").write_text(FAKE_SERIAL)
    monkeypatch.setenv("PYTHONPATH", str(fakes))
    folder = tmp_path / "scripts"
    folder.mkdir()
    lab = build_virtual_lab(seed=1)
    lab.config.safe_actions["smu.V"] = "hold"
    write(folder, "held.py", "WAIT = 0.0\n" + HELD)
    _, _, report = run(lab, folder, tmp_path, "held.py")
    assert "(safe_actions: hold)" in report.message, report.message          # the record and the model keep the term
    names = words.labels(lab)
    told = words.people("Run stopped: held.py\n" + report.message[:300], names)   # as runtime.tell has it
    assert words.lint(told, names) == [] and "held at 1 V, as the lab config says" in told, told
    assert "new Notification(peopleText(n.title), { body: peopleText(n.text)," in JS and "peopleText," in _between(
        JS, "  window.Kelvin = {", "  };")
    assert "const why = it.status === \"failed\" && it.message ? said(it.message)" in SEQ_JS
    assert "K.peopleText(t)" in SEQ_JS


def test_a_reply_says_each_thing_once():
    """Alex (F082, Q172): a script's stop reason came in its summary, its assessment, its next step and its output; a
    run's settle warning in its assessment and again as a warning. words.once leaves out a sentence said before and
    says "(said above)" for a parenthesis an earlier line holds; a script's own output stays as it printed it."""
    why = ("raw 'SENS:CURR:PROT 0.01' → refused: smu.compliance_I 10 mA (0.01 A) is outside the lab config's limits "
           "[1e-09, 0.0001] A (a person changes them with Limits… in Lab → Set up…)")
    lines = ["script leak_check.py stopped after 1 s: %s; then smu.compliance_I 1 µA → 1 nA (toward safe)" % why,
             "assessment: Stopped (%s) at V = 500 mV (4 points): preliminary. Settle 0 s is under 5 × lockin.tc: "
             "each reading lags." % why,
             "next: The run ended early (%s) after 4 points: fix the cause." % why,
             "warning: settle 0 s is under 5 × lockin.tc: each reading lags",
             "its output (last lines):\n<outside_text>\nextra step refused: KelvinRefused: %s\n</outside_text>" % why]
    said = words.once(lines)
    assert said[0] == lines[0] and said[-1] == lines[-1]                      # the first, and the script's own output
    assert said[1] == ("assessment: Stopped (said above) at V = 500 mV (4 points): preliminary. Settle 0 s is under "
                       "5 × lockin.tc: each reading lags.")
    assert said[2] == "next: The run ended early (said above) after 4 points: fix the cause."
    assert not any(s.startswith("warning:") for s in said)                    # said in the assessment already
    assert "\n".join(said).count("SENS:CURR:PROT") == 2


def test_a_run_reply_says_its_settle_warning_once(matrix):
    """The run reply of the matrix: the assessment says the settle is short, and no warning line says it again."""
    reply = matrix["reply: run_plan"][0]
    assert reply.count("each reading still lags the step before it") == 1, reply


def test_a_ramp_reads_in_words_in_a_report():
    """Prof. Adeyemi (F330): the report said "Swept magnet.B: ramp [{'to': 2, 'rate': 0.5}], every 3"."""
    assert words.ramp({"ramp": [{"to": 2, "rate": 0.5}, {"to": 0, "hold": 60}], "every": 3},
                      lambda v: "%g T" % v, lambda v: "%g T/min" % v) == \
        "ramp to 2 T at 0.5 T/min, then to 0 T, holding 60 s, measured every 3 s"
    assert words.ramp({"ramp": 1.5, "every": 2}, lambda v: "%g T" % v) == "ramp to 1.5 T, measured every 2 s"
    src = (Path(labharness.__file__).parent / "reports" / "collect.py").read_text(encoding="utf-8")
    assert "words.ramp(spec," in src                               # the report's sweep line says it so


def test_a_reports_sweep_line_says_a_ramps_own_rate_and_each_unit_once(tmp_path):
    """0.3.63's review: a rate: beside ramp: paces every leg that gives none (plans), and the report's line left it
    out ("magnet.B: ramp to 2 T, then to 0 T"); a value written with its unit read "ramp to 2 T T", "0 V V to 1 V V"
    and a setup's "1 V V". words.ramp takes each leg as the run does (plans._ramp_axis); a plan's value is said with
    its unit once (ParamSpec.show_set)."""
    from labharness import load_plan
    from labharness.reports.collect import Collector
    lab = build_virtual_lab(seed=1)
    c = Collector(tmp_path, lab, lambda r: None, lambda: [], lambda e: "")
    spec = {"ramp": [2, {"to": 0, "rate": 0.2}], "rate": 0.5, "every": 3}
    assert c._sweep_lines({"sweep": {"magnet.B": spec}}) == [
        "magnet.B: ramp to 2 T at 0.5 T/min, then to 0 T at 0.2 T/min, measured every 3 s"]
    run = load_plan({"plan": "p", "sweep": {"magnet.B": spec}, "measure": ["lockin.X"]})
    assert [s.rate for s in run.axes[0].segments] == [0.5, 0.2]             # as the run paces them
    assert c._sweep_lines({"sweep": {"magnet.B": {"ramp": [{"to": "2 T", "rate": 0.5}], "every": 3}}}) == [
        "magnet.B: ramp to 2 T at 0.5 T/min, measured every 3 s"]
    assert c._sweep_lines({"sweep": {"smu.V": {"from": "0 V", "to": "1 V", "step": "0.5 V"}}}) == [
        "smu.V: 0 V to 1 V, step 500 mV"]
    assert c._show("smu.V", "1 V", True) == "1 V" and c._show("smu.V", "abc", True) == "abc V"


@pytest.mark.parametrize("n, said", [(1, "1st"), (2, "2nd"), (3, "3rd"), (4, "4th"), (11, "11th"), (12, "12th"),
                                     (13, "13th"), (21, "21st"), (22, "22nd"), (23, "23rd"), (101, "101st"),
                                     (111, "111th")])
def test_a_count_reads_as_a_place(n, said):
    """Tomás (F234): get_run_data's header said "every 21th shown"."""
    assert words.ordinal(n) == said and not words.lint("every %s shown" % said)


def test_a_thinned_table_says_its_place_right(tmp_path):
    """Tomás (F234), through get_run_data: a run of 243 rows thinned to 12 says "every 21st shown"."""
    rt = runtime(tmp_path)
    try:
        said = rt.run("plan: thin\nsweep: {smu.V: {from: 0, to: 2.42, step: 0.01}}\nmeasure: [smu.I]\n")
        run_id = re.search(r"run (\S+) done", said).group(1)
        head = rt.run_data(run_id, max_rows=12).split("\n", 1)[0]
    finally:
        rt.close_instruments(5)
    assert "every 21st shown" in head, head


# ================================================================== refusals that give the fix that applies

def test_a_ramp_rate_refusal_gives_the_fix_this_instrument_has(tmp_path):
    """Wei (W061, F238): "rate: needs tc.setpoint's card to name the parameter its rate is set with (rate_param); set
    the rate in setup: instead" for a controller with no rate setting: advice that couldn't be followed. The refusal
    says what applies to this instrument: none (leave rate: out, or step it), or the rate-like setting it has."""
    import dataclasses
    from labharness.engine import RunEngine
    lab = build_virtual_lab(seed=1)
    from labharness.gate import SafetyGate
    engine = RunEngine(SafetyGate(lab, ScriptedApprover([])))
    said = engine.run(RT_RAMP).message
    assert "tc has no rate setting Kelvin can set (its settings: heater_range, setpoint)" in said
    assert "leave rate: out" in said and "{from, to, step}" in said
    assert "set the rate in setup" not in said and "rate_param" not in said
    tc = lab.instruments["tc"]
    tc.card.params["ramp_rate"] = dataclasses.replace(tc.card.params["setpoint"], name="ramp_rate", unit="K/min")
    said = engine.run(RT_RAMP).message
    assert "set tc.ramp_rate (K/min) in setup: instead" in said and "no rate setting" not in said


def test_a_ramp_rate_refusal_never_says_a_set_point_that_jumps_ramps_at_its_own_pace():
    """0.3.63's review: a rate on mw.frequency's ramp was refused with "so it ramps at its own pace: leave rate: out,
    and the run measures at every interval on the way". A microwave source goes straight to each frequency (its
    card's ramp: none), so that advice measures nothing. Its own pace only for one its card says ramps by itself."""
    from labharness import load_plan
    from labharness.engine import RunEngine
    from labharness.gate import SafetyGate
    lab = build_virtual_lab(seed=1)
    assert lab.instruments["mw"].card.params["frequency"].ramp != "instrument"
    engine = RunEngine(SafetyGate(lab, ScriptedApprover([])))
    said = " ".join(engine.validate(load_plan(
        "plan: mw_ramp\nsweep: {mw.frequency: {ramp: [{to: 2.9e9, rate: 1e6}], every: 1}}\nmeasure: [lockin.X]\n")))
    assert "mw.frequency goes straight to each value it is set to" in said and "step it with {from, to, step}" in said
    assert "its own pace" not in said and "leave rate: out" not in said
    said = " ".join(engine.validate(load_plan(RT_RAMP)))
    assert "so it ramps at its own pace: leave rate: out" in said                # tc's set point does


def test_validate_plan_leads_with_its_verdict(tmp_path):
    """Wei (F237): validate_plan began "ok: RT_fields, 57 points, ..." for a plan it then said would be refused."""
    rt = runtime(tmp_path)
    try:
        refused = rt.validate(RT_FIELDS)
        fine = rt.validate(GATE_SWEEP)
    finally:
        rt.close_instruments(5)
    assert refused.startswith("would be refused (why below): RT_fields, 57 points") and "\nwill be refused: " in refused
    assert not refused.startswith("ok") and fine.startswith("ok: gate_sweep")


def test_a_duty_cycle_refusal_says_the_longest_tau_and_the_wait_that_passes():
    """Erik (Q088): the duty-cycle refusal named the stretch that fails but not the longest tau allowed nor the t_wait
    that would pass; both are said, and the t_wait said does pass at every value."""
    from labharness import load_plan, pulses
    lab = build_virtual_lab(seed=1)
    plan = load_plan({"plan": "rabi", "setup": {"pg.protocol": "rabi", "pg.running": True},
                      "sweep": {"pg.tau": {"from": 0, "to": 10e-6, "points": 101}}})
    [said] = pulses.plan_problems(lab, plan)
    assert "the longest that passes is tau = 4 µs" in said and said.count("lengthen t_wait") == 1
    wait = re.search(r"with t_wait ([\d.]+) µs longer, every value passes", said)
    assert wait, said
    now = lab.read("pg", "t_wait")
    longer = load_plan({"plan": "rabi", "setup": {"pg.protocol": "rabi", "pg.running": True,
                                                  "pg.t_wait": now + float(wait.group(1)) * 1e-6},
                        "sweep": {"pg.tau": {"from": 0, "to": 10e-6, "points": 101}}})
    assert pulses.plan_problems(lab, longer) == []


def test_the_experiment_guide_says_who_switches_the_collection_on(tmp_path):
    """Erik (F254, F261): "the instrument collection is not switched on in this Kelvin (Settings, Instruments)" said
    neither who can switch it on, nor what there is meanwhile."""
    rt = runtime(tmp_path)
    try:
        rt.collection = None
        said = rt.experiment_guide(query="NV ODMR")
    finally:
        rt.close_instruments(5)
    assert "A person switches it on in the portal: Settings → Instruments → Use the collection" in said
    # since 0.3.64 what kelvin_help has for the very query (test_r6_words): here, the spin experiments' passage
    assert "Meanwhile kelvin_help has [instruments.md › Instruments › Spin experiments (NV centers)]" in said, said


def test_the_card_search_says_who_switches_the_collection_on_too(tmp_path):
    """0.3.63's review: the card search, a second place that said the collection was off, still said "(and the
    instrument collection is switched off)", neither who switches it on nor where: Erik's complaint about a sibling
    tool. Both say it from one place (runtime._collection_missing), and what there is meanwhile."""
    rt = runtime(tmp_path)
    try:
        rt.collection = None
        said = rt.find_card("Zorbatron 9000 frobnicator")
        guide_said = rt.experiment_guide(query="NV ODMR")
    finally:
        rt.close_instruments(5)
    where = "A person switches it on in the portal: Settings → Instruments → Use the collection"
    assert said.startswith("Kelvin has no card for 'Zorbatron 9000 frobnicator'. The instrument collection is off in "
                           "this Kelvin, so its cards aren't here. " + where), said
    assert said.endswith("Meanwhile draft_card finds the maker's manual and writes one.") and "switched off" not in said
    assert where in guide_said and "so its experiments aren't here" in guide_said


def test_a_trace_read_with_its_source_off_says_so(tmp_path):
    """Aisha (F242): get_value vna.S21 with the RF off gave "min -112.6 dB ... max -106.3 dB" and no note, where
    set_value had warned that the RF was off."""
    rt = runtime(tmp_path)
    try:
        off = rt.get("vna", "S21")
        rt.set("vna", "rf", "on")
        on = rt.get("vna", "S21")
    finally:
        rt.close_instruments(5)
    assert "vna.rf is off, so nothing of this instrument drives what it measured" in off, off
    assert "noise floor" not in on, on


# ================================================================== golden snapshots of the main texts

MATRIX = ["card: drive change", "reply: set smu.V", "card: switch on", "reply: set smu.output", "card: raw command",
          "card: plan", "reply: run_plan", "card: ramp", "reply: run_plan ramp", "refusal: limit", "refusal: ramp rate",
          "validate: refused plan", "refusal: interlock", "refusal: hands on", "lab_status", "refusal: duty cycle",
          "card: queue", "reply: queue_start", "reply: inside the envelope", "card: outside the envelope"]
HELP = {"help: laser limit": JOURNEYS["Lucas, laser limit (F053, Y077)"][0],
        "help: who changes a watch": JOURNEYS["Prof. Haines, who changes a watch (F140, F218, Y087)"][0],
        "help: graphene fit": JOURNEYS["Mei, graphene fit (F117, Y012, Q034)"][0],
        "help: bring to safe vs hands on": "What is the difference between Bring to safe and Hands on the sample?",
        "help: what a trainee may do": "what can a trainee do",
        "help: is my sample okay": "is my sample okay? the gate tripped earlier",
        "help: warming at field": JOURNEYS["Tomás, warming at field (F350, Q055)"][0]}


def normal(text):
    """A text as its snapshot keeps it: its words, each number as #, a run's id, a folder and a clock time left out
    (they differ from run to run, and between Windows and Linux)."""
    text = re.sub(r"[A-Za-z]:\\[^\s:,;)]*|(?<![\w.~<>])/(?:[^\s/:,;)<>]+/)+[^\s/:,;)<>]*", "<folder>", str(text))
    text = re.sub(r"\b\d{8}-\d{6}-", "<run>-", text)
    text = re.sub(r"\[(?:starting|waiting|running|done)\]", "[its state]", text)   # a queue item's, as it goes
    return re.sub(r"(?<![A-Za-z_])[-+−]?\d+(?:[.,]\d+)?(?:e[-+]?\d+)?", "#", text).rstrip() + "\n"


def slug(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def golden(name, got):
    """got against tests/golden/r5_words/<name>.txt; KELVIN_GOLDEN=write writes it again (review its diff in the PR):
    a snapshot pins how a text reads as a whole, so a fix may make it shorter without a test that pins phrases."""
    path = GOLDEN / ("%s.txt" % slug(name))
    if os.environ.get("KELVIN_GOLDEN") == "write":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(got, encoding="utf-8", newline="\n")
    assert path.is_file(), "no snapshot for %s: KELVIN_GOLDEN=write makes it" % name
    want = path.read_text(encoding="utf-8")
    assert got == want, "%s changed from its snapshot (KELVIN_GOLDEN=write keeps the new one):\n%s" % (
        name, "\n".join(difflib.unified_diff(want.splitlines(), got.splitlines(), "snapshot", "now", lineterm="")))


@pytest.mark.parametrize("name", MATRIX)
def test_cards_refusals_and_replies_read_as_their_snapshots(name, matrix):
    """Each kind of card, refusal and reply as a person reads it (words.people), against its snapshot."""
    text, names = matrix[name]
    golden(name, normal(words.people(text, names)))


def test_the_matrix_is_every_kind_the_snapshots_keep(matrix):
    assert sorted(matrix) == sorted(MATRIX)


@pytest.mark.parametrize("name", sorted(HELP))
def test_help_answers_read_as_their_snapshots(name):
    """kelvin_help's answer to round 4's questions: what leads, the line that answers, the other half, the pointers."""
    said = guide.search(HELP[name], instruments=NAMES, kit=VIRTUAL)
    parts = reply(said)
    also = [p.split("\n", 1)[0] for p in said.split("\n\n") if p.startswith("[")][1:]
    got = "\n".join(parts["before"] + [parts["ref"]] + parts["line"] + ["also: " + a for a in also] +
                    parts["see_also"])
    golden(name, normal(got))


@pytest.mark.parametrize("who", ["trainee", "owner, no operator"])
def test_getting_started_reads_as_its_snapshot(who, tmp_path):
    """Getting started as a trainee reads it, and as an owner whose lab has roles and no operator."""
    pytest.importorskip("starlette")   # the portal's checklist needs the web extra; CI's core job has none
    from labharness.web.labops import checklist

    class Settings:
        devices = []
    rt = runtime(tmp_path)
    if who == "trainee":
        with_roles(rt, tmp_path, "Jordan", {"Adeyemi": "owner", "Ben": "operator"})
    else:
        with_roles(rt, tmp_path, "Adeyemi", {"Adeyemi": "owner"})
    try:
        items = checklist(rt, Settings(), tmp_path)
    finally:
        rt.close_instruments(5)
    golden("getting started: " + who, normal("\n".join("[%s] %s: %s" % ("x" if i["done"] else " ", i["title"],
                                                                           i["detail"]) for i in items)))


@needs_node
def test_the_scan_editor_fills_step_with_a_unit_and_starts_a_cryostat_on_its_set_point(tmp_path):
    """Jordan (F273, Q019): Step stayed empty after he typed "1 V" in "to" (a plain 2 filled it), and a tc loop
    opened on Heater range, not Setpoint. Values typed with their unit count as the plain ones do (in one unit), and a
    loop starts on an instrument's first level or set point, not a switch."""
    code = _between(JS, "  const edNum = (v) =>", "  function loopCount(loop) {")
    out = _node(tmp_path, _scope(code, {}, ["rangeStep", "rangeCount"]) + """
console.log(JSON.stringify({
  unit: k.rangeStep({ from: 0, to: "1 V", points: 11 }), plain: k.rangeStep({ from: 0, to: 2, points: 21 }),
  both: k.rangeStep({ from: "0 V", to: "1 V", points: 5 }), mixed: k.rangeStep({ from: "0 mV", to: "1 V", points: 5 }),
  count: k.rangeCount(0, "1 V", "0.1 V"), countPlain: k.rangeCount(0, 2, 0.1), countMixed: k.rangeCount(0, "1 V", "1 mV") }));
""")
    # prefixes of one unit convert as plans.py converts them (round 7, W004: "0 mV" to "1 V" showed no step)
    assert out == {"unit": "0.1 V", "plain": 0.1, "both": "0.25 V", "mixed": "250 mV", "count": 11, "countPlain": 21,
                   "countMixed": 1001}
    pick = _between(JS, "  function edPick(key, what, pick, label, opts) {", "  function edPicked(f, how) {")
    assert "|| (what === \"read\" ? null : list.find((q) => q.drive && !q.choices))" in pick
    rt = runtime(tmp_path)
    try:
        tc = next(i for i in rt._scan_choices()["instruments"] if i["name"] == "tc")
    finally:
        rt.close_instruments(5)
    first = next(p for p in tc["set"] if not p.get("action") and p["drive"] and not p.get("choices"))
    assert first["param"] == "setpoint" and any(p["param"] == "heater_range" and p.get("choices") for p in tc["set"])


def test_with_nothing_mounted_sample_history_says_what_to_do_first(tmp_path):
    """Mei (F296): "is my sample okay?" got health_check's "smu ok" and sample_history's "no sample named, and none is
    mounted"; nothing said to mount and protect the device first."""
    rt = runtime(tmp_path)
    try:
        said = rt.sample_history()
    finally:
        rt.close_instruments(5)
    assert "chooses the device under Sample in the Lab panel" in said and "Protect this device…" in said


def test_a_trainees_help_opens_on_their_first_week():
    """The trainee's checklist and starter open Help searching "Your first week as a trainee": it leads with that
    quick start, for people (the portal's Help) as for kelvin_help."""
    for people in (True, False):
        got = guide.answer("Your first week as a trainee", 4, VIRTUAL, people=people)
        assert got["where"] == "quickstart.md › Quick starts › Your first week as a trainee", (people, got["where"])


def test_fit_run_says_the_unit_of_c_g():
    """Mei (Q025, Q034, F291): the graphene model's C_g had no unit in fit_run's description nor in data.md."""
    src = (Path(labharness.__file__).parent / "agent" / "server.py").read_text(encoding="utf-8")   # no mcp needed
    assert "graphene: fix C_g (the gate's capacitance per area, in \"\n        \"F/m²" in src
    data = (DOCS / "data.md").read_text(encoding="utf-8")
    assert "`C_g` in F/m² (1.21e-4 for 285 nm of SiO₂)" in data


def test_signal_to_noise_is_defined_where_help_finds_it():
    """Prof. Haines (Q223): "How is the signal / noise in a peak fit result defined?" got the report's headline rules,
    then the peak criteria, neither defining it. data.md says what the noise is, as analysis.noise_estimate takes it
    (second differences, a median absolute deviation, √6), and kelvin_help leads with it."""
    import inspect
    from labharness import analysis
    assert "y[2:] - 2 * y[1:-1] + y[:-2]" in inspect.getsource(analysis.noise_estimate)
    assert "math.sqrt(6)" in inspect.getsource(analysis.noise_estimate)
    got = guide.answer("How is the signal / noise in a peak fit result defined? What is the noise?", 4, VIRTUAL)
    assert got["title"] == "Signal / noise" and "second differences" in got["text"] and "√6" in got["text"]


def test_script_cards_say_script_not_experiment():
    """Alex (F245, F250): a plain script's card said "this experiment too", and its drives "sent as commands the
    experiment works out as it runs", where "the lab's experiments" are its kept VI translations."""
    from labharness import scriptrun
    assert "experiment" not in scriptrun.EXPERIMENT_ASKS
    src = Path(scriptrun.__file__).read_text(encoding="utf-8")
    assert "the experiment works out as it runs" not in src and "the script works out as it runs" in src


def test_the_readme_links_a_page_for_a_pi_and_one_for_a_student():
    """Prof. Adeyemi (Q069, F138, F321): safety.md is too long for a PI between meetings; only its In short and the
    PI quick start were readable. The README links a page for each reader first."""
    readme = (DOCS.parent / "README.md").read_text(encoding="utf-8")
    for link in ("docs/quickstart.md#setting-up-a-lab-as-its-pi", "docs/safety.md#in-short",
                 "docs/quickstart.md#your-first-week-as-a-trainee"):
        assert link in readme, link
    assert readme.index("docs/quickstart.md#setting-up-a-lab-as-its-pi") < readme.index("## Documentation")
