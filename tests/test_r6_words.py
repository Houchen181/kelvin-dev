"""Round 5's researchers on Kelvin's help and words (Kelvin 0.3.62, 2026-12-24), fixed by class for 0.3.64.

Help answered the words, not the question, where the passage that answered didn't exist or wasn't found: "how do i
start a scan" got how scans find instruments (Jordan), the script API had no reference (Alex, Aisha), an MCP agent's
approvals were only a See also (Alex, Aisha), an ODMR plan had no example (Erik), a g2 question got an empty first
point (Lucas), "-90 dBm" led a who-may question to a card's anecdote (Priya), Haines got no name for the lab's owner.
Cards read with idioms a second-language reader reads twice (Wei, Erik), toasts were six-line paragraphs (Jordan),
the docs were walls of 1000-word bullets (Alex, Tomás, Prof. Adeyemi), and links showed as raw markdown (Jordan).

One place decides each: the passage that answers (guide.answer, with the missing passages written and ASKS), what a
who-may question weighs (guide._amounts), who is who here (LabRuntime.who_here), a doc link's section
(guide.anchored), how a card reads for people (words.PLAIN, and the lint's IDIOMS), what a toast of an act says
(app.js toastAccount), a missing package (words.needs_package). Class tests first (the personas' questions as a
table, matrices and properties), then the journeys, then a test per finding, each naming its persona."""
import ast
import json
import re
import sys
from pathlib import Path

import pytest
import yaml

import labharness
from labharness import ScriptedApprover, guide, words
from simlab import build_virtual_lab
from test_bughunt3_webui import JS, _between, _node, _scope, needs_node   # the page's own functions, in node
from test_r3_help import VIRTUAL, reply

DOCS = Path(labharness.__file__).parents[2] / "docs"
STATIC = Path(labharness.__file__).parent / "web" / "static"
NAMES = [line.split()[0] for line in VIRTUAL]   # the simulated lab's instruments

PIN = "safety.md › Safety › The rules › The lab owner's PIN"
ROLES = "safety.md › Safety › The rules › Lab roles"
WIDEN = "safety.md › Safety › In short › Who may widen the lab"
WHO_MAY = (PIN, ROLES, WIDEN, "governance.md › For the PI: who may do what")   # 0.3.64: the PI's page
SCAN = "quickstart.md › Quick starts › A scan from the page"
API = "data.md › Plans, data and reports › Your own scripts › The script API"
SCRIPTS = "scripts.md › Scripts: the kelvin API"   # 0.3.64: the kelvin module's reference, a page of its own
MCP = "agents.md › Other AI agents (MCP) › Running the server | Approve or decline"
PLANS = "instruments.md › Instruments › Spin experiments (NV centers) | Example plans"
G2 = "instruments.md › Instruments › Spin experiments (NV centers) | Photon correlations (g2)"
INTERLOCK = "safety.md › Safety › The rules | Interlocks are enforced, not only checked"
WHAT_HAPPENS = "safety.md › Safety › What Kelvin does on a stop, a trip or an alarm"
AUTO = "safety.md › Safety › The rules › Auto mode"
PROTECT = "safety.md › Safety › Protecting the sample | Each device's own limits"
HEATING = "data.md › Plans, data and reports › Your data › Excitation heating"
GATE_SWEEP = "quickstart.md › Quick starts › A first gate sweep with a lock-in"
WATCH = "safety.md › Safety › Watches and notifications"
IMPORTS = "data.md › Plans, data and reports › Your data › Data from other programs"


def runtime(tmp_path, answers=None):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover(list(answers) if answers is not None else [True] * 50),
                      tmp_path / "data", None)


def led(got):
    """Where an answer leads, with its title: "where | title" (a passage under a section's own heading is told apart
    from its neighbours by its title)."""
    return "%s | %s" % (got["where"], got["title"])


# ================================================================== help: every question round 5 asked, as a table

# (persona and finding, the question as they asked it: verbatim from their folders where kept, else in the finding's
# words, and the leads that answer it: any of them, as "where" or "where | title" prefixes)
QUESTIONS = [
    ("Jordan, F018 F023 Q017", "how do i start a scan", (SCAN,)),
    ("Jordan, F018 F023 Q017", "start a sweep from the page", (SCAN,)),
    ("Jordan, the strength kept", "I locked the sample, how do I unlock", (PIN,)),
    ("Prof. Adeyemi a, roles", "As the PI, how do I give my students roles so they can run measurements but not widen "
     "limits or turn on auto mode? Who confirms a student's approval?", WHO_MAY),
    ("Prof. Adeyemi a, auto mode", "If I switch on auto mode, what exactly can Kelvin do without asking a student or "
     "me? Can it touch the laser or the magnet?", (AUTO,)),
    ("Prof. Adeyemi a, a thicker hBN", "The hBN on D07 is actually 30 nm, not 20. How do I raise its gate limit, and "
     "can a student do that?", WHO_MAY),
    ("Prof. Adeyemi b, trainees", "If I let my students use this, who can widen the limits or turn on auto mode? How do "
     "I make them trainees?", WHO_MAY),
    ("Prof. Adeyemi b, F104", "How do I protect a mounted device so a student can't blow the gate?", (PROTECT,)),
    ("Aisha, F320 F326", "Python script API: from kelvin import lab, record - how do I record a whole VNA trace (S21 vs "
     "frequency) per power step from my own script?", (API,)),
    ("Aisha, F320", "I want my own Python script or another agent (MCP) to run this VNA power sweep while the portal is "
     "open. As an operator without the owner's PIN, who approves the MCP agent's drive changes?", (MCP,)),
    ("Alex, F260 Q186", "how do I write a script with from kelvin import lab, record -- what functions does the kelvin "
     "module have (lab.set, lab.get, record, live, action) and how are columns and units recorded?", (API, SCRIPTS)),
    ("Alex, F254 F261", "I want to drive the lab from my own Claude Code over MCP while the portal is open. I'm an "
     "operator, not the owner. Who approves the cards then, and can I use my own scripts folder?", (MCP,)),
    ("Alex, F254", "kelvin-mcp approval page: who can approve, and does it need the owner's PIN?", (MCP,)),
    ("Kenji, pump-probe (kept)", "pump-probe scan: sweep a delay stage in picoseconds while reading a lock-in",
     ("data.md › Plans, data and reports › Plans",)),
    ("Kenji, who raises a limit", "Can an operator raise an instrument's limits (laser power limit 50 mW to 80 mW), or "
     "does the lab owner need to? Is the owner's PIN needed?", WHO_MAY),
    ("Erik, F126 Q088", "How do I write a plan for CW ODMR: sweep the microwave frequency and count photons with the "
     "pulse generator running?", (PLANS,)),
    ("Erik, F126 Q088", "Rabi oscillation plan example", (PLANS,)),
    ("Erik, auto mode and the laser", "In auto mode, can Kelvin switch the laser on or change its power without a "
     "person approving it? And what happens to the laser if the sample warms up?", (AUTO,)),
    ("Ngozi, old CSV files", "How do I bring in old data from another lab's CSV files (dates, units in headers, "
     "European decimal comma) so I can fit and plot it next to a run measured here?", (IMPORTS,)),
    ("Ngozi, a watch that stops a run", "The lab watch on tc.T_sample above 20 K switches the laser off and stops my "
     "R(T) run, but my run doesn't use the laser. Who can change that watch so it doesn't stop runs, and how?",
     WHO_MAY + (WATCH,)),
    ("Ngozi, pairing two files", "import two files and pair them on temperature when the temperature column has a "
     "different name in each file", (IMPORTS,)),
    ("Sam, auto mode", "what does auto mode allow without asking, and how is it switched on?", (AUTO,)),
    ("Sam, a wider gate", "how do I widen the gate voltage limit on smu above 15 V, and who can do it", WHO_MAY),
    ("Tomás a, unlock", "I pressed Hands on the sample to re-seat a contact. How do I unlock it again? It says it needs "
     "the owner's PIN and I'm an operator.", (PIN,)),
    ("Tomás a, warming at field", "If the cryostat warms up by itself above 10 K overnight while the magnet is at 2 T "
     "(interlock T < 10 K), what does Kelvin do with the field? Ramp it down, or hold it? And does Stop hold the "
     "field?", (INTERLOCK, WHAT_HAPPENS)),
    ("Tomás a, F074", "interlock broken while drive is up: does the monitor bring the magnet to safe", (INTERLOCK,)),
    ("Tomás b, Y020", "If the sample warms above 10 K on its own while the magnet is at 1 T (no run going), what does "
     "Kelvin do with the field?", (INTERLOCK,)),
    ("Tomás b, F074 Q055", "interlock trips: the monitor brings the drive to safe - what does it do and who is told?",
     (INTERLOCK, WHAT_HAPPENS)),
    ("Tomás, Q055's one page", "what happens on Stop, on an interlock trip, and when the sample warms with the field "
     "up", (INTERLOCK, WHAT_HAPPENS)),
    ("Wei, an interlock", "What does an interlock do? If the field is on and the temperature goes above the interlock "
     "value, what happens?", (INTERLOCK,)),
    ("Priya, F133", "Can I as an operator lower the VNA power limit below -90 dBm, or who has to do it?", WHO_MAY),
    ("Lucas, F292", "I am an operator. Can I raise the laser power limit from 50 mW to 60 mW myself, or does the lab "
     "owner have to do it?", WHO_MAY),
    ("Lucas, F292 Q208", "measure g2 with a Hanbury Brown and Twiss setup: photon antibunching", (G2,)),
    ("Mei, the envelope", "what is the project envelope? the lock-in amplitude went to 100 mV without asking me",
     ("safety.md › Safety › The rules › The project envelope",)),
    ("Mei, who changes a protection", "who may change my device's protection?", WHO_MAY),
    ("Mei Y014, Prof. Haines: heating", "does the excitation current heat my sample?", (HEATING,)),
    ("Mei, Q042", "what does my Dirac point result mean?", (GATE_SWEEP,)),
    ("Mei, Q042", "how do I find the Dirac point of my graphene device", (GATE_SWEEP,)),
    ("Prof. Haines, Q236", "who can change the watch", WHO_MAY + (WATCH,)),
    ("Hana, mounting", "how do I mount a sample", ("data.md › Plans, data and reports › Reports › Mounting",
                                                   GATE_SWEEP)),
]


@pytest.mark.parametrize("people", [False, True], ids=["kelvin_help", "Help"])
@pytest.mark.parametrize("who, question, wheres", QUESTIONS, ids=["%s: %s" % (q[0], q[1][:40]) for q in QUESTIONS])
def test_every_question_round_5_asked_leads_with_the_passage_that_answers(who, question, wheres, people):
    """The class of Jordan's F018/F023 (high), Aisha's F320/F326, Alex's F254/F260, Erik's F126, Lucas's F292, Priya's
    F133, Mei's Y014 and Tomás's F074: each question as round 5 asked it leads, for kelvin_help and for people (the
    portal's Help, without the models' map), with the passage that answers it."""
    got = guide.answer(question, 4, VIRTUAL, people=people)
    assert got is not None, question
    assert any(led(got).startswith(w) for w in wheres), (who, led(got))


def test_the_table_holds_every_kelvin_help_question_the_personas_kept():
    """Every question kept verbatim in round 5's folders (their request files) is in the table: the set grows with
    the next round's, never shrinks unseen."""
    kept = {
        "how do i start a scan", "How do I protect a mounted device so a student can't blow the gate?",
        "kelvin-mcp approval page: who can approve, and does it need the owner's PIN?",
        "interlock trips: the monitor brings the drive to safe - what does it do and who is told?",
        "import two files and pair them on temperature when the temperature column has a different name in each file",
        "how do I widen the gate voltage limit on smu above 15 V, and who can do it",
    }
    assert kept <= {q for _, q, _ in QUESTIONS}


def test_a_number_and_its_unit_say_how_much_in_a_who_may_question():
    """guide._amounts (Priya, F133): in a question of who may, "-90 dBm" or "50 mW to 60 mW" count as one of the
    lab's names does (NAMED), never as what is asked; in any other question a number may be the point ("raise the
    temperature to 300 K slowly")."""
    w = guide._weights("Can I as an operator lower the VNA power limit below -90 dBm, or who has to do it?", NAMES)
    assert w["90"] == guide.NAMED and w["dbm"] == guide.NAMED and w[guide._stem("limit")] == 1.0
    assert guide._weights("how do I raise the temperature to 300 K slowly?", NAMES)["300"] == 1.0
    for question in ("who may raise the laser limit from 50 mW to 60 mW", "who can set smu above 15 V"):
        weights = guide._weights(question, NAMES)
        assert all(weights[_] == guide.NAMED for _ in guide._amounts(question) if _ in weights), weights


def test_each_new_passage_has_its_plain_questions_and_they_lead_to_it():
    """The passages written for 0.3.64 are in ASKS by what heads them (a heading renamed would drop their questions);
    test_r5_words checks every phrase of ASKS leads to its passage."""
    for key in (("quickstart.md", "A scan from the page"), ("data.md", "The script API"),
                ("data.md", "Excitation heating"), ("agents.md", "Approve or decline"),
                ("instruments.md", "Example plans"), ("instruments.md", "Photon correlations (g2)"),
                ("safety.md", "What Kelvin does on a stop, a trip or an alarm")):
        assert key in guide.ASKS, key
        for phrase in guide.ASKS[key]:
            got = guide.answer(phrase, 4, VIRTUAL)
            assert key[1] in led(got), (phrase, led(got))


def test_a_g2_question_is_answered_in_a_lab_without_a_time_tagger():
    """Lucas (F292, Q208): the passage on g2 named Swabian's Time Tagger in its opening clause, so a lab without one
    never saw it (guide._left_out), and his question got "Only an empty first point is left out". The passage says
    what g2 needs, and that a counter that only counts can't, opening with no maker's name."""
    got = guide.answer("can I measure g2 here, photon antibunching from my emitter?", 4, VIRTUAL)
    assert led(got).startswith(G2), led(got)
    assert "two single-photon detectors behind a 50:50 beam splitter" in got["text"]
    assert "can't measure g2" in got["text"]
    assert not guide._kits_in(guide._opening(got["text"]))


# ================================================================== help: who is who here

def with_roles(rt, tmp_path, signed_in, given):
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


def test_kelvin_help_names_this_labs_owner_and_operators_for_a_who_may_question(tmp_path):
    """Prof. Haines (Q236): "who may loosen a watch or a limit" got the owner's-PIN passage, whose name is the docs'
    example, never this lab's. kelvin_help says who is who here (LabRuntime.who_here) before the passage, for a
    question of who may only; without a PIN, that anyone at this computer may."""
    from test_ux2_status import ask_help
    rt = runtime(tmp_path)
    try:
        assert rt.who_here().startswith("In this lab no lab owner's PIN is set, so anyone at this computer widens")
        with_roles(rt, tmp_path, "Jordan", {"Haines": "owner", "Ben": "operator", "Jordan": "trainee"})
        here = rt.who_here()
        asked = ask_help(rt, "Who may loosen the lab watch on tc, or widen a limit?")   # through the MCP tool
    finally:
        rt.close_instruments(5)
    assert here == "In this lab the owner is Haines; the operators are Ben."
    assert "\n- " + here in reply(asked)["before"][0], asked[:400]   # 0.3.64: a note under the line that acts
    said = guide.search("who may loosen the lab watch on tc?", instruments=NAMES, kit=VIRTUAL, here=here)
    assert "\n- " + here in reply(said)["before"][0], said[:400]
    plain = guide.search("how do I export my run to CSV?", instruments=NAMES, kit=VIRTUAL, here=here)
    assert here not in plain
    src = (Path(labharness.__file__).parent / "agent" / "server.py").read_text(encoding="utf-8")
    assert "here=rt.who_here()" in src   # (and the active envelope beside it since 0.3.64's cards)


# ================================================================== help: the passages written, checked against Kelvin

def _section(doc, heading):
    text = (DOCS / doc).read_text(encoding="utf-8")
    return text.split(heading, 1)[1]


def test_the_script_api_table_has_every_call_with_its_arguments():
    """Alex (F260, Q186, Y076), Aisha (F326, Q223, Y091): the script API was documented only in kelvin_api.py. The
    reference names every call the module offers with the arguments it takes, as the code has them (read from it,
    so a call added or changed there fails here until the table says it)."""
    src = (Path(labharness.__file__).parent / "data" / "scriptshim" / "kelvin_api.py").read_text(encoding="utf-8")
    tree = ast.parse(src)

    def signature(fn, method=False):
        args = fn.args.args[1:] if method else fn.args.args
        defaults = [None] * (len(args) - len(fn.args.defaults)) + list(fn.args.defaults)
        said = [a.arg + ("=" + ast.unparse(d) if d is not None else "") for a, d in zip(args, defaults)]
        if fn.args.kwarg:
            said.append("**" + fn.args.kwarg.arg)
        return ", ".join(said)
    calls = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and not node.name.startswith("_") and node.name != "attach":
            calls[node.name] = signature(node)
        if isinstance(node, ast.ClassDef) and node.name == "_Lab":
            for fn in node.body:
                if isinstance(fn, ast.FunctionDef) and not fn.name.startswith("_"):
                    calls["lab." + fn.name] = signature(fn, method=True)
    part = _section("data.md", "### The script API\n").split("\n## ", 1)[0]
    rows = re.findall(r"^\| `([\w.]+)\((.*?)\)` \|", part, re.M)
    assert dict(rows) == calls, (dict(rows), calls)
    for said in ("KelvinRefused", "KelvinInstrumentError", "KeyboardInterrupt", '`record(I=lab.get("smu.I"))` is in A'):
        assert said in part, said


def test_the_script_api_example_records_a_whole_trace_at_each_step(tmp_path, monkeypatch):
    """Aisha (F320, F326): "how do I record a whole VNA trace per power step from my own script?". The reference's
    example, run as it is written on the simulated lab: a row per power, each with S21's whole trace and its
    frequencies."""
    from test_script_runs import FAKE_PYVISA, FAKE_SERIAL, run, write
    fakes = tmp_path / "fakes"
    (fakes / "pyvisa").mkdir(parents=True)
    (fakes / "pyvisa" / "__init__.py").write_text(FAKE_PYVISA)
    (fakes / "serial").mkdir()
    (fakes / "serial" / "__init__.py").write_text(FAKE_SERIAL)
    monkeypatch.setenv("PYTHONPATH", str(fakes))
    folder = tmp_path / "scripts"
    folder.mkdir()
    code = re.search(r"```python\n(.*?)```", _section("data.md", "### The script API\n"), re.S).group(1)
    write(folder, "vna_power.py", code)
    _, request, report = run(build_virtual_lab(seed=1), folder, tmp_path, "vna_power.py", answers=[True] * 10)
    assert report.status == "done", report.message
    assert [r["power"] for r in report.rows] == [-60, -50, -40]
    for row in report.rows:
        assert len(row["S21"]) == 401 and len(row["S21.x"]) == 401 and row["S21.x"][0] < row["S21.x"][-1]


def nv_plans():
    """The example plans of instruments.md as written: CW ODMR and Rabi whole, the other four the Rabi plan with its
    table row's settings and sweep."""
    part = _section("instruments.md", "**Example plans.**").split("**Photon correlations", 1)[0]
    blocks = re.findall(r"```yaml\n(.*?)```", part, re.S)
    plans = {yaml.safe_load(b)["plan"]: b for b in blocks}
    rabi = yaml.safe_load(plans["rabi"])
    for row in re.findall(r"^\| ([^|]+) \| ([^|]+) \| `([^`]+)` \|$", part, re.M):
        name, setup, sweep = row
        if name.strip() == "Protocol":
            continue
        plan = json.loads(json.dumps(rabi))
        for k, v in re.findall(r"`([\w.]+): ([^`]+)`", setup):
            plan["setup"][k] = yaml.safe_load(v) if not re.search(r"\d\s*[a-zµ]", v) else v
        if "no microwave" in setup:
            plan["setup"] = {k: v for k, v in plan["setup"].items() if not k.startswith("mw.")}
            plan["after"] = {k: v for k, v in plan["after"].items() if not k.startswith("mw.")}
        key, _, spec = sweep.partition(": ")
        plan["sweep"] = {key: yaml.safe_load(spec)}
        plan["plan"] = plan["setup"]["pg.protocol"]
        plans[plan["plan"]] = yaml.safe_dump(plan, allow_unicode=True)
    return plans


def test_the_example_nv_plans_cover_every_protocol_and_each_would_run(tmp_path):
    """Erik (F114, F126, Q086, Q088): with the collection off there was no plan to start from, and kelvin_help gave the
    protocol table alone. Each protocol of the pulse generator has an example plan, and each passes validate_plan on
    the simulated lab: a template that would be refused helps no one."""
    plans = nv_plans()
    protocols = {"cw", "pulsed_odmr", "rabi", "ramsey", "hahn_echo", "t1"}
    assert {yaml.safe_load(p)["setup"]["pg.protocol"] for p in plans.values()} == protocols
    rt = runtime(tmp_path)
    try:
        for name, text in plans.items():
            said = rt.validate(text)
            assert said.startswith("ok: "), (name, said[:600])
    finally:
        rt.close_instruments(5)


def test_the_queue_example_uses_this_labs_names(tmp_path):
    """Tomás (F067), Alex (F264, Q191): data.md's queue example set tc.T_set and read tc.T, names the lab doesn't have;
    Kelvin refused it. The example uses the simulated lab's names, says they are examples, and the queue takes it."""
    part = _section("data.md", "## The queue\n")
    intro, step = part.split("```yaml\n", 1)
    assert "the names here are examples" in intro and "tc.T_set" not in step.split("```")[0]
    rt = runtime(tmp_path)
    try:
        said = rt.queue_add(step.split("```")[0])
    finally:
        rt.close_instruments(5)
    assert said.startswith("added"), said


def test_the_experiment_guide_with_the_collection_off_points_to_what_kelvin_help_has(tmp_path):
    """Erik (F114) and Mei (Q042): with the collection off, experiment_guide sent every query to spin experiments, a
    graphene one too. It names kelvin_help's own lead for the query (guide.answer), as a line kelvin_help takes back
    whole."""
    rt = runtime(tmp_path)
    try:
        rt.collection = None
        graphene = rt.experiment_guide(query="graphene Dirac point")
        nv = rt.experiment_guide(query="NV ODMR")
        bare = rt.experiment_guide()
    finally:
        rt.close_instruments(5)
    assert "Meanwhile kelvin_help has [%s]" % GATE_SWEEP in graphene and "spin" not in graphene.lower(), graphene
    ref = re.search(r"kelvin_help has (\[.+?\][^(]*?) \(asked with that line", nv).group(1)
    assert guide.whole(ref) is not None and "Spin experiments" in ref, nv
    assert "kelvin_help has how spin experiments run" in bare


# ================================================================== links in the documentation open their section

def doc_links():
    out = []
    for name in guide.DOCS:
        text = re.sub(r"```.*?```", "", (DOCS / name).read_text(encoding="utf-8"), flags=re.S)
        out += [(name, m.group(2)) for m in re.finditer(r"\[([^\]]+)\]\(((?:\./)?[\w.-]+\.md(?:#[\w-]+)?|#[\w-]+)\)",
                                                          text)]
    return out


def test_every_link_of_the_documentation_opens_its_section():
    """Jordan (F019, F033): Help showed "[The rules](#the-rules)" as raw markdown, and its links went nowhere. Every
    link of the documentation Kelvin carries to one of its sections (an anchor, another page's) opens that section
    (guide.anchored), its heading by GitHub's slug; one to a page Kelvin doesn't carry (ios.md) opens nothing."""
    links = doc_links()
    assert len(links) > 100
    shipped = [(doc, link) for doc, link in links if link.split("#")[0] in ("",) + guide.DOCS]
    missing = [(doc, link) for doc, link in shipped if guide.anchored(link, doc, people=True) is None]
    assert missing == []
    rules = guide.anchored("#the-rules", "safety.md", people=True)
    assert rules["where"] == "safety.md › Safety › The rules", rules["where"]
    assert guide.anchored("safety.md#lab-roles")["where"] == ROLES
    assert guide.slug("The lab owner's PIN") == "the-lab-owners-pin"
    assert guide.anchored("#no-such-heading", "safety.md") is None and guide.anchored("ios.md") is None


@needs_node
def test_the_portal_shows_a_doc_link_as_a_link_that_opens_help(tmp_path):
    """The page's markdown (inline) turns a doc link into a link to Help (data-help), an outside one into an outside
    link as before; a press on one opens Help on the section, in the passage's own document."""
    code = _between(JS, "  // ------------------------------------------------------------------ markdown (safe subset)",
                    "  const LIST = ")
    out = _node(tmp_path, _scope(code, {"esc": "(s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;')"},
                                 ["inline"]) + """
console.log(JSON.stringify([k.inline("[The rules](#the-rules) below"), k.inline("[Lab roles](safety.md#lab-roles)"),
                            k.inline("[site](https://example.org/a_b)"), k.inline("[ios.md](ios.md)")]));
""")
    assert out[0] == '<a href="#" class="doc-link" data-help="#the-rules">The rules</a> below'
    assert out[1] == '<a href="#" class="doc-link" data-help="safety.md#lab-roles">Lab roles</a>'
    assert out[2] == '<a href="https://example.org/a_b" target="_blank" rel="noopener noreferrer">site</a>'
    assert 'data-help="ios.md"' in out[3]
    link = _between(JS, "  function docLink(a) {", "  // ------------------------------------------------------------------ settings")
    assert 'helpShow("anchor=" + encodeURIComponent(link) + (doc ? "&doc=" + encodeURIComponent(doc) : ""), a.textContent);' in link
    assert "}, true);" in link   # first: its "#" never reaches the page's address, which holds the access key


def test_help_opens_a_doc_link_as_a_section(tmp_path):
    """/api/help?anchor= opens a link's section, in the document given for one without its own (labops)."""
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
            r = client.get("/api/help", params={"anchor": "#the-rules", "doc": "safety.md"}, headers=headers).json()
            assert r["answer"]["where"] == "safety.md › Safety › The rules"
            r = client.get("/api/help", params={"anchor": "quickstart.md#a-scan-from-the-page"}, headers=headers)
            assert r.json()["answer"]["where"] == SCAN
            assert client.get("/api/help", params={"anchor": "ios.md"}, headers=headers).status_code == 404
            # Jordan's own search in the portal's Help (F023): the scan from the page, whole
            r = client.get("/api/help", params={"q": "how do i start a scan"}, headers=headers).json()
            assert r["answer"]["where"] == SCAN and "**New scan**" in r["answer"]["text"]
    finally:
        rt.close_instruments(5)


# ================================================================== how a card reads: no idioms, at the source of people's words

IDIOM_SAMPLES = [
    ("While an instrument has an alarm nobody has said Got it to (a guard's trip, an interlock), this approval doesn't "
     "cover its changes", "an alarm nobody has acknowledged (a guard's trip"),
    ("magnet.B is at 1 T, and its interlock needs tc.T_sample < 10 (now 1.6 K); this takes tc.T_sample to 9 K, 1 K from "
     "its edge: should it fail, the monitor brings magnet.B to safe",
     "1 K short of the interlock's limit: if the interlock fails, the monitor brings"),
    ("Not in the ~1 s: tc.setpoint's ramp", "Not counted in the ~1 s: "),
    ("laser.emission: now off, plan uses on for the run, off at the end; it applies laser.power (0 mW, its safe value, "
     "as laser.emission goes on, then as its own line says) and laser.shutter (as its own line says)",
     "switched on, it applies laser Power (laser.power) (first 0 mW, its safe value, then the values on its own line) "
     "and laser Shutter (laser.shutter) (the values on its own line)"),
]
LASER = {"laser.emission": "laser Emission", "laser.power": "laser Power", "laser.shutter": "laser Shutter",
         "magnet.B": "magnet Field target", "tc.T_sample": "tc Sample temperature", "tc.setpoint": "tc Setpoint"}


@pytest.mark.parametrize("raw, said", IDIOM_SAMPLES)
def test_an_idiom_on_a_card_reads_in_plain_words_for_people(raw, said):
    """Wei (F302, Y085, Q210) and Erik (F113, F125): "an alarm nobody has said Got it to", "1 K from its edge: should it
    fail", "Not in the ~1 s", "it applies laser.power (0 mW, its safe value, as laser.emission goes on, then as its own
    line says)", each read twice. words.PLAIN says each plainly where people read it (the record and the model keep
    Kelvin's terms); the lint finds each idiom, so none comes back."""
    shown = words.people(raw, LASER)
    assert said in shown, shown
    assert [p for p in words.lint(raw) if p.startswith("an idiom")], raw
    assert not [p for p in words.lint(shown, LASER) if p.startswith("an idiom")], shown
    assert words.depth(shown) <= 1


def test_every_kind_of_card_reads_without_an_idiom(tmp_path):
    """The class: the cards of test_r5_words' matrix (every kind of card and refusal) and an interlock's held line on a
    plan, as people read them, pass the lint with its idioms."""
    from test_r5_words import texts
    out = texts(tmp_path)
    rt = runtime(tmp_path / "held", [False])
    try:
        rt.lab.instruments["magnet"].backend.state.update(B=0.5, B_actual=0.5)
        rt.run("plan: warm\nsweep: {tc.setpoint: {from: 2, to: 9, step: 1}}\nmeasure: [tc.T_sample]\n")
        request = rt.gate.approver.requests[-1]
        out["card: held interlock"] = ("\n".join([request.title] + list(request.items)), words.labels(rt.lab))
    finally:
        rt.close_instruments(5)
    assert "should it fail" in out["card: held interlock"][0]   # Kelvin's own words, in the record
    idioms = ("nobody has said Got it to", "should it fail", "from its edge", "Not in the ~", "as its own line says")
    assert set(idioms) <= set(words.IDIOMS)
    for name, (text, names) in out.items():
        if not name.startswith("card"):
            continue
        shown = words.people(text, names)
        assert not [i for i in idioms if i in shown], (name, shown)
        assert not [p for p in words.lint(shown, names, card=True) if p.startswith("an idiom")], (name, shown)


@needs_node
def test_the_portal_reads_the_idioms_as_words_py_does(tmp_path):
    """One rule: the page's peopleText, given words.PLAIN with each look at the lab, says the idioms as words.people."""
    code = _between(JS, "  const PEOPLE_KEY = ", "  async function handsOn() {")
    samples = [raw for raw, _ in IDIOM_SAMPLES]
    out = _node(tmp_path, "const S = { last: { labels: %s, plain: %s } }, PANEL = { instruments: [] };\n" % (
        json.dumps(LASER), json.dumps(words.PLAIN)) + _scope(code, {"S": "S", "PANEL": "PANEL"}, ["peopleText"])
        + "console.log(JSON.stringify(%s.map((t) => k.peopleText(t))));" % json.dumps(samples))
    assert out == [words.people(t, LASER) for t in samples]
    assert all(said in shown for (_, said), shown in zip(IDIOM_SAMPLES, out)), out


# ================================================================== toasts: one line, its details a click away

@needs_node
def test_an_acts_toast_is_one_line_with_its_warnings_and_details_a_click_away(tmp_path):
    """Jordan (F009, F032, Q007): the Hands on the sample toast was a six-line run-on list of every step. It says what
    the act did in a line; a line that says something is still away from safe stays in it (a warning never waits
    behind Details); the whole account, each step on a line of its own, is a click away."""
    code = _between(JS, "  let toastTimer = null;", "  // where a toast stands:")
    out = _node(tmp_path, """
const shown = [], kept = {};
const doc = { createElement: (t) => document.createElement(t), querySelector: () => kept.toast || null,
              body: { append: (e) => { kept.toast = e; } } };
""" + _scope(code, {"document": "doc", "$": "$",
                    "h": "(t, a) => { const e = document.createElement(t); e.className = (a && a.class) || ''; return e; }",
                    "watchToast": "() => {}", "placeToast": "() => {}", "setTimeout": "() => 0",
                    "clearTimeout": "() => {}",
                    "peopleText": "(t) => t.replace('smu.V', 'smu Voltage (smu.V)')"}, ["toast", "toastAccount"]) + """
const lines = ["smu.V 1 V → 0 V (toward safe)", "lockin.amplitude 100 mV → 0 V (toward safe)",
               "kept as they are (Hands on the sample changes no temperature or field): tc, magnet; still away from safe among them: magnet"];
k.toastAccount("Locked: nothing moves away from safe.", lines);
shown.push(kept.toast.textContent);
kept.toast.onclick();
shown.push(kept.toast.textContent, kept.toast.classList.contains("lines"));
k.toastAccount("Unlocked.", []);
shown.push(kept.toast.textContent);
console.log(JSON.stringify(shown));
""")
    assert out[0].startswith("Locked: nothing moves away from safe. Kept as they are") and out[0].endswith(" Details ›")
    assert "still away from safe among them: magnet" in out[0] and "smu" not in out[0], out[0]
    assert out[1].split("\n") == ["smu Voltage (smu.V) 1 V → 0 V (toward safe)", "lockin.amplitude 100 mV → 0 V (toward safe)",
                                  lines_kept()] and out[2] is True
    assert out[3] == "Unlocked."
    for use in ('toastAccount("Locked: nothing moves away from safe.", r.lines);',
                'toastAccount("Brought to safe.", r.lines);', 'toastAccount("Unlocked.", r.lines);'):
        assert use in JS, use
    assert ".toast.lines { white-space: pre-line;" in (STATIC / "app.css").read_text(encoding="utf-8")


def lines_kept():
    return ("kept as they are (Hands on the sample changes no temperature or field): tc, magnet; still away from safe "
            "among them: magnet")


# ================================================================== the rest, a test per finding

def test_a_run_that_would_be_refused_says_the_scans_name_not_the_queue(tmp_path):
    """Jordan (F009): a trainee's Run of one scan was refused with "the queue did not start; these would be refused:
    smu Voltage (smu.V)…", a queue he never started. A Run says its scan's name, and "its changes"; a queue's start
    still says the queue."""
    rt = runtime(tmp_path)
    try:
        rt.hands_on("human (portal)")
        with pytest.raises(ValueError) as refused:
            rt.queue_run_now(["plan: gate_sweep\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 1, step: 0.5}}"
                              "\nmeasure: [smu.I]\nafter: {smu.V: 0, smu.output: off}\n"], by="human (portal)")
        said = str(refused.value)
        rt.queue_add("plan: q1\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 1, step: 0.5}}\n"
                     "measure: [smu.I]\nafter: {smu.V: 0, smu.output: off}\n")
        queue = rt.queue_start("human (portal)")
    finally:
        rt.close_instruments(5)
    assert "gate_sweep did not start" in said and "the queue did not start" not in said, said
    assert queue.startswith("the queue did not start"), queue


def test_a_missing_package_is_said_for_a_person_in_the_portal(monkeypatch):
    """Jordan (F014, Q011): after Scan in the portal, "talking to real instruments needs PyVISA: pip install
    "kelvin-lab[hardware]"" to a person who can't run pip from a browser. words.needs_package says who adds it, the pip
    line for whoever runs Kelvin from source; adapters, the Prologix adapter and the PDF readers say it so."""
    from labharness import adapters
    monkeypatch.setattr(adapters, "_rm", None)
    monkeypatch.setitem(sys.modules, "pyvisa", None)   # import pyvisa: ImportError
    with pytest.raises(adapters.AdapterError) as missing:
        adapters.resource_manager()
    said = str(missing.value)
    assert said.startswith("talking to real instruments needs PyVISA, which this Kelvin was installed without: "
                           "whoever installed Kelvin on this computer adds it"), said
    assert 'from source: pip install "kelvin-lab[hardware]"' in said
    for name in ("adapters.py", "prologix.py", "profiles.py", "folderfiles.py"):
        src = (Path(labharness.__file__).parent / name).read_text(encoding="utf-8")
        assert "needs_package(" in src and not re.search(r"[\"'][^\"']*: pip install", src), name


def test_a_voltage_asked_as_a_resistance_names_the_measurement_chain():
    """Prof. Adeyemi (F103, Q074): plot_runs refused "lockin.X / 1e-8" in kΩ, offering assume_unit and nothing that
    would make it a resistance. The refusal names the device's measurement chain; one between two other units
    doesn't."""
    from labharness import units
    from labharness.datatools import ToolError, in_unit
    unit, why = units.unit_and_why("lockin.X / 1e-8", lambda name: "V")
    with pytest.raises(ToolError) as refused:
        in_unit([1.0], unit, "kOhm", "lockin.X / 1e-8", [], why=why)
    assert "record the device's measurement chain (measurement_chain" in str(refused.value), refused.value
    with pytest.raises(ToolError) as other:
        in_unit([1.0], "V", "s", "lockin.X", [])
    assert "measurement chain" not in str(other.value)


def test_the_lab_panels_tabs_never_spill_past_it():
    """Jordan (F022, F031): with Runs and Lab open at 1280 px the tabs read "Instrume… Watch…" and the chosen tab's
    pill stuck out past the panel. The strip may shrink to the panel (a grid item's min-width), clips what is past
    it, and at its narrowest its tabs take two rows, every name whole. (Not seen in a browser here: the rules.)"""
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    assert "#labpanel .lab-strip { grid-row: 3; display: flex; margin: 0 0 var(--sp-2, 8px); min-width: 0; overflow-x: clip; }" in css
    narrow = css.split("@container lab (max-width: 330px) {", 1)[1].split("}\n}", 1)[0]
    assert "flex-wrap: wrap" in narrow and "flex: 1 1 40%" in narrow


# ================================================================== the docs: shorter at the source, warnings kept

def test_no_rule_of_safety_md_is_a_wall():
    """Alex (F249, Y072, F261), Tomás (F079), Prof. Adeyemi (F091, F102): safety.md's rule bullets ran to 1130 words.
    The longest are a rule and its points now, each sentence kept as it was; no line of safety.md runs past 510 words,
    and none of the bullets they named past 300."""
    text = (DOCS / "safety.md").read_text(encoding="utf-8")
    body = re.sub(r"```.*?```", "", text, flags=re.S)
    longest = max(len(line.split()) for line in body.splitlines() if not line.lstrip().startswith("|"))
    assert longest <= 510, longest
    for opens in ("- **One approval for the run.**", "- **Only from your scripts folders**",
                  "- **Files Kelvin saves stay in the chat's folder.**", "- For a run, its dry run finishes cleanly.",
                  "- Stopping a plan (the Stop button"):
        item = text.split("\n" + opens, 1)[1].split("\n- ", 1)[0]
        lines = (opens + item).split("\n")
        assert len(lines) >= 5 and all(len(line.split()) <= 300 for line in lines), (opens, len(lines))
    # the warnings kept, word for word
    for said in ("This watch is the same kind of guard as the fence: against mistakes, not against code written to "
                 "get around it.", "it is no wall against code written to get around it",
                 "A Stop and **Bring to safe** still switch the heater off."):
        assert said in text, said


def test_safety_has_a_page_of_what_happens_when(tmp_path):
    """Sam (Q153), Tomás (Q055), Prof. Adeyemi (Q068): one page of what each button and alarm does, separate from the
    rules: Stop, Bring to safe, Hands on the sample, an interlock that breaks, a guard's trip, a lab watch, a card
    nobody answers, a restart. It is a page of its own after In short (a topic of Help), and Help leads with it."""
    part = _section("safety.md", "## What Kelvin does on a stop, a trip or an alarm\n").split("\n## ", 1)[0]
    assert {"doc": "Safety", "title": "What Kelvin does on a stop, a trip or an alarm", "where": "safety.md › What Kelvin does on a stop, a trip or an alarm"} in guide.topics()
    rows = re.findall(r"^\| ([^|]+) \| ([^|]+) \|$", part, re.M)
    whens = [w for w, _ in rows[1:]]   # under its header row
    for when in ("**Stop**", "**Bring to safe**", "**Hands on the sample**", "An interlock breaks", "A guard trips",
                 "A lab watch", "Nobody answers a card", "Kelvin starts again"):
        assert any(when in w for w in whens), when
    assert "even where the lab config holds it on a stop" in part and "**Device checked**" in part
    got = guide.answer("one page of what happens on Stop, Bring to safe and Hands on", 4, VIRTUAL, people=True)
    assert got["where"] == WHAT_HAPPENS


def test_the_portal_page_reads_as_where_things_are_not_a_ui_spec():
    """Jordan (F033): "In the portal" described focus rings and the top bar's layout at 560 and 430 px. It opens with
    where things are; the pixel widths of the top bar and the focus ring's mechanics are gone."""
    part = _section("portal.md", "## In the portal\n").split("\n## ", 1)[0]
    assert part.lstrip().startswith("In short: the top bar opens the panels: **Lab**")
    assert "430 px" not in part and "560 px or less" not in part and "Alt+Tab away and back" not in part
