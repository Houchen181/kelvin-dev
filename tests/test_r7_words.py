"""Round 6's words (Kelvin 0.3.64, stream words): kelvin_help leads with the one line a person acts on (a tool, a place
in the portal, who may by the roles table), then a few lines, then where the whole passage is; what it says a tool
shows is what that tool returns; short pages for the PI and for students, and a VNA quick start.

First the scenario of each round-6 blocker as the persona asked it, then the truth corpus: the persona questions of
round 6, each with the first line that answers it (a tool, a portal path, or who may)."""
import re
from pathlib import Path

import pytest

import labharness
from labharness import ScriptedApprover, guide
from simlab import build_virtual_lab
from test_bughunt3_webui import JS, _between, _node, _scope, needs_node   # the page's own functions, in node
from test_r3_help import VIRTUAL

DOCS = Path(labharness.__file__).parents[2] / "docs"
NAMES = [line.split()[0] for line in VIRTUAL]
HERE = "In this lab the owner is Prof. Adeyemi; the operators are Mei Chen."
MAX_LINES, MAX_CHARS = 13, 2200   # a reply's lines, at most: one that acts, 5, its pointers, two See also lines


def ask(question):
    return guide.search(question, instruments=NAMES, kit=VIRTUAL, here=HERE)


def lines(said):
    return len([line for line in said.split("\n") if line.strip()])


def first(said):
    return said.split("\n", 1)[0]


def runtime(tmp_path):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data", None)


# ================================================================== the blockers, as the personas asked

def test_w008_help_never_says_sample_history_shows_the_protection_lab_status_does(tmp_path):
    """Mei (W008, F187): "is my sample okay? how do I know my graphene device is protected before I sweep the gate?"
    was told sample_history shows the device's protection; sample_history lists mounts and runs, lab_status shows the
    protection. The reply names lab_status first, and each tool's SHOWS is found in what that tool returns."""
    said = ask("is my sample okay? how do I know my graphene device is protected before I sweep the gate?")
    assert first(said).startswith("lab_status shows") and "protection" in first(said), said[:300]
    assert "sample_history says what the mounted device went through (its protection" not in said
    for line in said.split("\n"):   # no line credits sample_history with the protection
        if "sample_history" in line:
            assert "not its protection" in line, line
    rt = runtime(tmp_path)
    try:
        rt.mount(None, {"id": "mc-g1", "name": "MC-G1"}, by="human")
        rt.protect({"id": "mc-g1", "name": "MC-G1", "protection": {"limits": {"smu.V": [-7.5, 7.5]}}})
        status, history, health = rt.lab_status(), rt.sample_history("", 40), rt.health(["lockin"])
    finally:
        rt.close_instruments(5)
    for tool, out in (("lab_status", status), ("sample_history", history), ("health_check", health)):
        for marker in guide.SHOWS[tool][1]:
            assert marker in str(out), (tool, marker, str(out)[:500])
    assert "protect" not in str(history).lower(), history


def test_mei_no_signal_leads_with_the_checklist_from_lab_status():
    """Mei (F109): "why is there no signal on my lock-in?" got a rule about reports; it leads with lab_status and the
    excitation and output, then a short checklist."""
    said = ask("why is there no signal on my lock-in?")
    assert first(said).startswith("No signal: lab_status first") and "excitation" in first(said), said[:300]
    head = said.split("\n\n", 1)[0]
    assert "measurement_chain" in head and "health_check" in head


def test_tomas_who_can_change_the_interlock_leads_with_the_roles_tables_row():
    """Tomás (F331): "Who can change the interlock and how?" got the whole PIN passage, its one clause in the middle.
    It leads with the roles table's row (the lab config, interlocks included), then this lab's people, short."""
    said = ask("I need R(T) at 1 T up to 15 K. The magnet interlock says T_sample < 10 K. Who can change the "
               "interlock and how?")
    assert "the lab config" in first(said) and "Trainee: no; operator and owner: with the PIN" in first(said), said
    assert HERE in said and lines(said) <= MAX_LINES and len(said) <= MAX_CHARS


def test_adeyemi_can_a_student_is_answered_from_the_roles_table_first():
    """Prof. Adeyemi (F304): "Can a student widen the limits or turn on auto mode without me?" got the PIN rule, which
    reads as if a student with the PIN could; the roles table says no, PIN or not."""
    said = ask("Can a student widen the limits or turn on auto mode without me?")
    head = said.split("\n\n", 1)[0]
    assert first(said).endswith("Trainee: no; operator and owner: with the PIN."), said[:300]
    assert "Change limits" in head and "Turn on auto mode" in head, head


def test_larsen_where_do_i_click_leads_with_the_portal_path():
    """Dr. Larsen (F077): "Where do I narrow the lab's limits ..." got who may widen; it leads with the place."""
    said = ask("Where do I narrow the lab's limits so no student can set the temperature controller setpoint above "
               "25 K or the lock-in amplitude above 0.1 V?")
    assert first(said).startswith("In the portal:") and "**Lab** → **Set up…** → **Limits…**" in first(said), said
    said = ask("How do I protect the class sample so its limits hold for every student, and only I can lift them?")
    assert first(said).startswith("In the portal:") and "Protect this device…" in first(said), said[:300]


def test_ngozi_an_import_question_gets_the_import_section():
    """Ngozi (F113): an import question led with the Runs pane's map point; it gets the import section, its lines on
    dates and decimal commas."""
    said = ask("I have R(T) files from other labs: a UK PPMS export with dd/mm/yyyy dates, a German CSV with "
               "semicolons and decimal commas, and a US log with 12-hour AM/PM times. How do I import them and make "
               "sure the dates are read right?")
    assert first(said).startswith('In a chat say "import these files"'), said[:300]
    assert "\n\n[%s]\n" % guide.IMPORTS in said and "decimal comma" in said.lower(), said


def test_elena_a_help_answer_is_a_few_lines():
    """Elena: kelvin_help should answer the question asked in a few lines; a reply is a line that acts, at most
    REPLY_LINES more and a pointer, and its pointer asked back still gives the passage whole."""
    said = ask("I imported my own theory curve (a calculation, not a measurement) with import_data. How do I mark it "
               "as theory / computed so nobody mistakes it for measured data?")
    assert lines(said) <= MAX_LINES and len(said) <= MAX_CHARS, said
    ref = next(line for line in said.split("\n") if line.startswith("["))
    assert len(guide.search(ref)) > len(said.split("\n\n")[1]), ref


def test_a_reply_ends_with_where_the_whole_is():
    """Each reply says where the whole passage is: its link in the documentation and the line to ask back."""
    said = ask("what does auto mode allow")
    assert "(Docs: safety.md#auto-mode. kelvin_help with the [line] above gives the whole passage.)" in said, said


# ================================================================== the short pages

PAGES = {"governance.md": ("Who may do what", "Envelopes", "Auto mode", "Delegation", "Reading the record"),
         "students.md": ("Before you start", "What you may do", "When something goes wrong"),
         "quickstart.md": ("A first resonator measurement \\(VNA\\)",)}


@pytest.mark.parametrize("page", sorted(PAGES))
def test_the_short_pages_have_their_sections_and_no_wall_of_text(page):
    """Prof. Adeyemi (a short PI governance page, a shorter safety doc for owners), Sam (the safety documentation too
    dense for students): a page for the PI, one for students, a VNA quick start; no paragraph over 120 words."""
    text = (DOCS / page).read_text(encoding="utf-8")
    for heading in PAGES[page]:
        assert re.search(r"^#{2,3} %s" % heading, text, re.M), (page, heading)
    for para in re.split(r"\n\s*\n|\n(?=- |\d+\. |\|)", text):
        assert len(para.split()) <= 120, (page, para[:120])
    if page != "quickstart.md":
        assert len(text.split()) <= 700, (page, len(text.split()))   # one page
        assert page in guide.DOCS


@pytest.mark.parametrize("question, where", [
    ("as the PI, what should I read to govern who may do what in my lab", "governance.md"),
    ("a one page safety guide for my students", "students.md"),
    ("how do I run a first VNA power sweep", "quickstart.md › Quick starts › A first resonator measurement (VNA)"),
])
def test_help_finds_the_short_pages(question, where):
    got = guide.answer(question, 4, VIRTUAL)
    assert got["where"].startswith(where), got["where"]


# ================================================================== the truth corpus: round 6's questions

LAB_STATUS, ROLES_NO = r"^(?:lab_status|No signal: lab_status)", r"Trainee: no; operator and owner: with the PIN\.$"
YES_ROW = r"^Say yes to a request.*Trainee: with an operator or the owner, at the card"
PORTAL = r"^In the portal: "
# (persona and finding, the question as they asked it, what its first line must say: a regular expression)
CORPUS = [
    ("Mei b, W008", "is my sample okay? how do I know my graphene device is protected before I sweep the gate?",
     r"^lab_status shows .*protection"),
    ("Mei b, F109", "why is there no signal on my lock-in?", LAB_STATUS),
    ("Mei a, F271", "Can I raise my device's gate limit above 9 V?", ROLES_NO),
    ("Prof. Adeyemi b, F304", "Can a student widen the limits or turn on auto mode without me?", ROLES_NO),
    ("Prof. Adeyemi a, F202", "The approval cards say the lock-in amplitude is inside the project envelope... how do "
     "I see or remove it?", r"envelope"),
    ("Dr. Larsen, F077", "Where do I narrow the lab's limits so no student can set the temperature controller setpoint "
     "above 25 K or the lock-in amplitude above 0.1 V?", PORTAL + r".*Limits…"),
    ("Dr. Larsen, F077", "How do I protect the class sample so its limits hold for every student, and only I can lift "
     "them?", PORTAL + r".*Protect this device…"),
    ("Dr. Larsen, F010", "Can a trainee (a student) run a saved measurement on their own, without me confirming each "
     "yes? I will not be in the room for every run.", r"Trainee"),
    ("Dr. Larsen, s04", "The lock-in is marked trust envelope. Does that mean a student can turn its excitation "
     "amplitude up without any card asking?", r"envelope|^Say yes to a request"),
    ("Dr. Larsen, s18", "What does a trainee see when they approve a run card, and who confirms it? I want to write it "
     "in the student handout.", YES_ROW),
    ("Dr. Larsen, s19", "Can I as the owner confirm a student's yes from my phone when I am not in the lab, or must I "
     "be at the computer?", YES_ROW),
    ("Dr. Larsen, F030", "What project envelope is active right now, what ranges does it allow, and who set it? The "
     "lock-in amplitude went to 40 mV without any card.", r"^lab_status"),
    ("Erik b, F169 F249", "can a watch close the laser shutter by itself when the photon count rate gets too high, and "
     "who can set that up?", ROLES_NO),
    ("Erik b, 28", "how do I add a lab watch that acts (sets a drive to safe) instead of only alerting?",
     r"watch|stop_run"),
    ("Sofia a, F321", "The magnet interlock (magnet.B needs tc.T_sample < 10 K) refused my map at 12 K. Who can change "
     "or override an interlock, and where?", r"(?:Limits…|Lab config|" + ROLES_NO + ")"),
    ("Ngozi a, F113", "How do I bring in data files from another lab (CSV with dates, European decimal commas, US "
     "dates) so I can fit and plot them next to my own runs?", r'^In a chat say "import these files"'),
    ("Ngozi b, q01", "I have R(T) files from other labs: a UK PPMS export with dd/mm/yyyy dates, a German CSV with "
     "semicolons and decimal commas, and a US log with 12-hour AM/PM times. How do I import them and make sure the "
     "dates are read right?", r'^In a chat say "import these files"'),
    ("Ngozi b, F289", "The lab watch on tc.T_sample above 20 K stops my R(T) run. My sample is a film, no laser is on. "
     "Can I, as an operator, switch that watch off or raise it to 60 K for one run, and who has to approve it?",
     ROLES_NO),
    ("Priya a, F294", "Why did my VNA power sweep up to -20 dBm run without an approval card? What is the project "
     "envelope and who set it?", r"envelope"),
    ("Tomás a, F331", "I need R(T) at 1 T up to 15 K. The magnet interlock says T_sample < 10 K. Who can change the "
     "interlock and how?", ROLES_NO),
    ("Tomás a, r33", "If the sample warms above 10 K by itself (helium runs low) while the magnet sits at 1 T "
     "overnight, what does Kelvin do with the field? Hold it or ramp it down?", r"field|safe|alarm"),
    ("Alex b, F071", "I want Claude Code to drive the lab over MCP while I keep the portal open. Can kelvin-mcp run "
     "beside the app, and as an operator can I approve its cards without the owner's PIN?", YES_ROW),
    ("Ravi a, F134", "How do I raise the device's limit, and who has to approve it?", PORTAL + r".*(?:PIN|Protect)"),
    ("Kenji a, F265", "who can change the watch", ROLES_NO),
    ("Prof. Haines, Q236", "who may loosen the lab watch on tc, or widen a limit?", ROLES_NO),
    ("Sam a", "what does auto mode allow without asking, and how is it switched on?", r"(?i)auto"),
    ("Jordan, F018", "how do i start a scan", PORTAL + r".*Scan"),
    ("Hana", "where do I add a watch", PORTAL + r".*Watches"),
    ("Mei, F187", "is my device still okay after the gate tripped?", r"^lab_status shows"),
    ("Mei", "the lock-in reads only noise, nothing above the noise", LAB_STATUS),
    ("Prof. Adeyemi a", "Can a trainee open the Terminal?", r"^Open the Terminal — Trainee: no"),
    ("Prof. Adeyemi a", "Who may change the roles?", r"^Change the roles.*owner: with the PIN"),
    # "it" is the limit: who may raise it, never who says yes to a card (said so in this release's own review)
    ("Lucas, F053", "How do I raise the laser power limit? Who has to approve it?", r"^Change limits.*" + ROLES_NO[:-1]),
    # "I need to measure up to 40 K" is what they want, not a question of who may measure
    ("Lucas, Y077", "The lab watch on tc.T_sample above 20 K stops my run. I need to measure up to 40 K with the laser "
     "off. Who can change or suspend that watch, and how?", r"^Change limits.*" + ROLES_NO[:-1]),
]


@pytest.mark.parametrize("who, question, want", CORPUS, ids=["%s: %s" % (c[0], c[1][:40]) for c in CORPUS])
def test_each_round_6_question_leads_with_the_line_that_answers_it_and_is_short(who, question, want):
    """Round 6's questions (Mei, Tomás, Elena, Prof. Adeyemi, Dr. Larsen, Ngozi, Sam): the first line answers what was
    asked (a tool, a place in the portal, or who may by the roles table), one line of at most LINE_CHARS, and the
    reply is short."""
    said = ask(question)
    line = first(said)
    assert re.search(want, line), (who, line)
    assert len(line) <= guide.LINE_CHARS + 20 and not line.startswith("["), (who, line)
    assert lines(said) <= MAX_LINES and len(said) <= MAX_CHARS, (who, len(said), said)


def test_the_corpus_is_round_6s_questions():
    assert len(CORPUS) >= 30 and len({q for _, q, _ in CORPUS}) == len(CORPUS)


# ================================================================== w64's toasts, reviewed

@needs_node
def test_a_toasts_warning_keeps_its_key_and_one_full_stop(tmp_path):
    """w64's toastAccount capitalised each warning it kept in the one line, so a key read "Magnet.B" (a name no lab
    has), and a line that ended in "." got a second. A key stays as written, and each sentence ends once."""
    code = _between(JS, "  let toastTimer = null;", "  // where a toast stands:")
    out = _node(tmp_path, """
const kept = {};
const doc = { createElement: (t) => document.createElement(t), querySelector: () => kept.toast || null,
              body: { append: (e) => { kept.toast = e; } } };
""" + _scope(code, {"document": "doc", "$": "$",
                    "h": "(t, a) => { const e = document.createElement(t); e.className = (a && a.class) || '';"
                         " return e; }",
                    "watchToast": "() => {}", "placeToast": "() => {}", "setTimeout": "() => 0",
                    "clearTimeout": "() => {}", "peopleText": "(t) => t"}, ["toast", "toastAccount"]) + """
k.toastAccount("Brought to safe.", ["magnet.B still at 1 T: it ramps down at 0.1 T/min.",
                                   "the heater couldn't be set"]);
console.log(JSON.stringify([kept.toast.textContent]));
""")
    assert out[0] == ("Brought to safe. magnet.B still at 1 T: it ramps down at 0.1 T/min. "
                      "The heater couldn't be set."), out
