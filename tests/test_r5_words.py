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
import json
import re
from pathlib import Path

import pytest

import labharness
from labharness import ScriptedApprover, guide
from simlab import build_virtual_lab
from test_bughunt3_webui import JS, _between, _node, _scope, needs_node   # the page's own functions, in node
from test_r3_help import VIRTUAL, reply

DOCS = Path(labharness.__file__).parents[2] / "docs"
GOLDEN = Path(__file__).parent / "golden" / "r5_words"
NAMES = [line.split()[0] for line in VIRTUAL]   # the simulated lab's instruments: smu, lockin, ... laser, counter
PIN = "safety.md › Safety › The rules › The lab owner's PIN"
ROLES = "safety.md › Safety › The rules › Lab roles"
WIDEN = "safety.md › Safety › In short › Who may widen the lab"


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
    assert (guide.LINE % "") in said and said.startswith("[")                   # a reply still opens with its pointer
    short = guide.answer("what does Bring to safe do", 4, VIRTUAL)
    assert short["line"] == ""                                                  # a short passage is its own line
    js = _between(JS, "  async function helpShow(query, where) {", "  function helpSearch() {")
    assert 'const shown = a.line ? [h("div", { class: "help-line md", html: md(a.line) })] : [];' in js
    assert "[a, ...(a.also || [])]" in js


def test_a_question_about_my_sample_now_goes_to_lab_status_and_its_history():
    """Mei (F289, F296): "is my sample okay? the gate tripped earlier" got an auto mode rule; health_check said "smu
    ok", sample_history "none mounted". kelvin_help says where the sample's state is (lab_status, sample_history,
    mounting and protecting it first) and leads with what a trip or an alarm does."""
    said = guide.search("is my sample okay? the gate tripped earlier", instruments=NAMES, kit=VIRTUAL)
    parts = reply(said)
    assert parts["before"] == [guide.SAMPLE]
    assert parts["ref"].startswith("[safety.md › Safety › In short] After an alarm, a person looks first")


# ================================================================== help: round 4's questions, as they asked them

JOURNEYS = {
    # persona: (question, where the lead may be (any of), words the reply says)
    "Lucas, laser limit (F053, Y077)": (
        "I am an operator. How do I raise the laser power limit from 50 mW to 60 mW? Who has to approve it?",
        (PIN, WIDEN, ROLES), ["PIN"]),
    "Lucas, saturation (F113)": (
        "How do I measure a saturation curve of the NV counts against laser power?",
        ("data.md › Plans, data and reports › Your data › Fits, figures, files and Python › Fits",), ["`saturation`"]),
    "Kenji, laser limit (F275)": (
        "I am an operator; can I raise the laser power limit from 50 mW to 80 mW, or who has to do it?",
        (PIN, WIDEN, ROLES), ["PIN"]),
    "Alex, overnight script (F083, Q177)": (
        "my own script is in the overnight queue - does it wait for someone to approve it at 3am, and how do I avoid "
        "that?", ("data.md › Plans, data and reports › The queue",), ["A script item is approved at the queue's start"]),
    "Alex, MCP while the app runs (F083)": (
        "connect Claude Code over MCP while the Kelvin app is already running the lab",
        ("agents.md › Other AI agents (MCP) › Running the server",), ["won't start while the Kelvin app is running"]),
    "Jordan, unlock (F098, Q010)": ("how do I unlock hands on the sample", (PIN,), ["unlocking **Hands on the sample**"]),
    "Jordan, what a trainee may do (F098, Y003)": (
        "what can a trainee do", (ROLES, "quickstart.md › Quick starts › Your first week as a trainee"), ["trainee"]),
    "Mei, graphene fit (F117, Y012, Q034)": (
        "How do I fit my graphene gate sweep to get the mobility? What does the graphene model need?",
        ("data.md › Plans, data and reports › Your data › Fits, figures, files and Python › Fits",), ["F/m²"]),
    "Prof. Haines, who changes a watch (F140, F218, Y087)": (
        "The lab watch on tc.T_sample above 20 K stops my run. I need to measure up to 40 K with the laser off. Who "
        "can change or suspend that watch, and how?", (PIN, ROLES), ["PIN"]),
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
        "the lab config, and where?", (PIN, ROLES), ["watches"]),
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
        ["signs for a project"]),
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
    assert all(s in said for s in shown), (who, said[:600])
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
                 "confirms it", "Limits, the lab config, a card's limits or review, auto mode and a device's protection"):
        assert said in week, said


def test_a_pi_sees_that_with_no_operator_every_trainees_yes_waits_for_them(tmp_path):
    """Prof. Adeyemi (Y026): with no operator configured every student run would wait on her, and nothing said so.
    The owner's Getting started says it, naming her, until there is an operator; the PI quick start says it too."""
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
                    "openHelp": "(q) => did.push('help ' + q)", "sendMessage": "(t) => did.push('send ' + t)"},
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
    assert out["none"][0] == "pane labpanel" and out["none"][1] == "setup" and out["none"][3] == "pane runpane"
    assert out["none"][2].startswith("send Help me plan an experiment")      # a plan needs the model
    assert out["model"] == ["send What is on, and is anything away from safe?"]
    assert "help Your first week as a trainee" in out["trainee"] and "setup" not in out["trainee"]
