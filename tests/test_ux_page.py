"""Ten simulated researchers on the portal page, lab_status, kelvin_help and the docs (2026-12-22), kept fixed:
kelvin_help ranks the passage about the question first, not the longest one that names its words, and sends a
question about the lab as it is now to lab_status; the docs say what the code does (hahn_echo's tau, where a kept fit
goes); the plan format the model reads has plan variables and sets:, and what on_abort does; lab_status says when no
owner's PIN guards the lab, and LightField once; quick starts, found where docs are. In the page: the scan editor marks
the box a problem is about, never says None, and drops what is old; toasts name settings as the Lab panel does; the Lab
header counts drives away from safe; the Runs pane says a run waits for a yes in the Lab panel."""
import asyncio
import html
import json
import re
from pathlib import Path

import pytest

import labharness
from labharness import ScriptedApprover, guide, pulses, rundata
from labharness.agent.runtime import LabRuntime
from simlab import build_virtual_lab, demo_envelope
from test_bughunt3_webui import H, JS, _between, _node, _scope, needs_node   # the page's own functions, in node

DOCS = Path(labharness.__file__).parents[2] / "docs"


def doc(name):
    return (DOCS / name).read_text(encoding="utf-8")


@pytest.fixture
def runtime(tmp_path):
    lab = build_virtual_lab(seed=1)
    rt = LabRuntime(lab, ScriptedApprover([]), tmp_path / "data", demo_envelope(lab))
    yield rt
    rt.close_instruments(5)


def descriptions(rt):
    """Each tool's description, as the model reads it."""
    pytest.importorskip("mcp")
    from mcp import Client
    from labharness.agent.server import build_server

    async def listed():
        async with Client(build_server(rt)) as c:
            r = await c.list_tools()
            return {t.name: t.description for t in getattr(r, "tools", r)}
    return asyncio.run(listed())


# ------------------------------------------------------------------ H-help: kelvin_help finds what was asked

def test_a_long_passage_that_names_the_words_once_never_beats_one_about_them():
    found = [("instruments.md › Instruments › Where a limit comes from",
              " ".join(["A limit comes from the card, the lab config or a mounted sample."] * 40)
              + " A lock-in, a gate, a graphene flake, a device: each is measured within its limits."),
             ("data.md › Plans › A first measurement",
              "Measure a graphene device: sweep the gate, read the lock-in (`measure: [lockin.X]`)."),
             ("hub.md › Accounts", "Each person signs in with an account.")]
    assert guide._best("how do I measure a graphene device with a lock-in and a gate", 3, found) == [1, 0]
    found.append(("data.md › Plans › Sweeps", "A sweep's values can be `{from, to, step}`."))
    assert guide._best("sweeping", 4, found)[0] == 3   # "sweeping", "sweeps", "sweep": one word


def test_kelvin_help_answers_the_researchers_questions():
    first = [guide.search(q).split("\n")[0] for q in (
        "what does stop do during a field sweep", "how do I sweep the delay stage in ps",
        "how do I measure a graphene device with a lock-in and a gate")]
    assert not any(f.startswith("[safety.md › Safety › Watches and notifications]") for f in first), first  # garbled
    assert not any("Where a limit comes from" in f or "Writing a card" in f for f in first), first          # replies
    stop = guide.search("what happens when I press Stop: does the magnet hold its field, and what about interlocks")
    assert "\n\n[safety.md › Safety › The rules" in stop and "stop" in stop.lower()[:300]


def test_where_a_person_approves_is_the_lab_panels_point_whole(monkeypatch):
    """BM25 counted the Lab panel's long point (a line on each of the panel's parts) for so little that "where do I
    approve a request" got MCP's approval page, Auto mode and the iPhone app's Chat, and no Lab panel."""
    lab = "[the portal's map › Where things are in Kelvin's portal › The Lab panel]\n- The **Lab** panel:\n"
    for q in ("where do I approve a request", "where are approval requests shown",
              "where does the person approve a request"):
        found = guide.search(q)   # 0.3.64: the place first, in the Lab panel's own words, then its pointer line
        assert found.startswith("In the portal: The Lab panel: requests waiting for a person, with **Approve** and "
                                "**Decline**"), (q, found[:120])
        assert "\n\n" + lab.split("\n")[0] + "\n" in found
    assert guide._stem("approval") == guide._stem("approve") == guide._stem("approvals") == "approv"
    assert guide._stem("refusal") == guide._stem("refused") and guide._stem("portal") == "portal" and \
        guide._stem("signal") == "signal"
    assert guide.search("where do I add a watch").startswith("In the portal: The Lab panel: **Watches**, with **Add…**")
    point = guide.search(lab.split("\n")[0]).split("\n\n")[0]   # its pointer line asked back: the point whole
    assert point.startswith(lab) and "\n  - **Watches**, with **Add…**" in point
    assert point.endswith("(everyone's: the lab's instrument log).")
    # a point longer than kelvin_help gives (MAX_PASSAGE) keeps the line that matched: 0.3.64, its first line
    monkeypatch.setattr(guide, "MAX_PASSAGE", 700)
    assert "**Watches**, with **Add…**" in guide.search("where do I add a watch").split("\n")[0]


def test_a_question_about_the_lab_now_is_sent_to_lab_status():
    found = guide.search("Is auto mode on right now?")
    assert found.startswith("lab_status says how the lab is now")
    assert found.split("\n\n")[1].startswith("[safety.md › Safety › The rules › Auto mode]")   # not Settings → Models
    assert guide.search("are the outputs on?").startswith("lab_status says")
    assert "\n\n[safety.md › Safety › The rules › Auto mode]\n" in guide.search("what does auto mode allow")
    for how in ("how do I turn auto mode on", "Is there a way to set limits?"):   # how it works: the docs alone
        assert "lab_status" not in guide.search(how).split("\n\n")[0], how
    for how_to in ("Is there a way to keep the gate on?", "is it possible to leave the laser on",
                   "is it safe to leave the magnet on?", "Is there any way the queue keeps running?"):
        assert not guide.search(how_to).startswith("lab_status"), how_to           # how it works, not how it is
    assert guide.search("Is the magnet on right now?").startswith("lab_status says")
    assert guide.search("Is the laser on, and how long has it been on?").startswith("lab_status says")


# ------------------------------------------------------------------ H-docs: the docs say what the code does

def test_hahn_echos_tau_is_the_whole_free_evolution_in_the_docs_as_in_the_code():
    row = next(line for line in doc("instruments.md").splitlines() if line.startswith("| `hahn_echo`"))
    assert "`tau/2` on each side" in row and "whole free evolution" in row      # was: `tau` on each side (T2 x 2)
    mw = pulses.build("hahn_echo", {"tau": 1e-6, "t_pi": 100e-9}).channels["mw"]
    assert round((mw[1][0] - mw[0][1]) * 1e9) == round((mw[2][0] - mw[1][1]) * 1e9) == 500


def test_the_docs_keep_a_fit_where_fit_run_keeps_it():
    assert rundata.DERIVED == "derived.h5"
    for name in ("data.md", "agents.md"):
        text, block = doc(name), ""
        for line in text.splitlines():
            block = line if not line.startswith(" ") else block   # a layout block's file, its lines indented
            if "fits/<name>" in line or re.search(r"fit_run.*kept in", line):
                assert "derived.h5" in line or "derived.h5" in block, (name, line[:120])
        assert not re.search(r"kept (in|with) the run in its `run\.h5`|kept in the run's `run\.h5`|kept in run\.h5",
                             text), name


# ------------------------------------------------------------------ H-format: the plan format the model reads

def test_the_plan_format_has_variables_and_sets_and_says_what_on_abort_does(runtime):
    text = " ".join(descriptions(runtime)["validate_plan"].split())
    assert "a sweep key without a dot is a variable" in text and "sets: {instr.param:" in text
    assert "on_abort: {...}" not in text
    assert "on_abort: {instr.param: value} (after a stop or a failure, once every drive the plan touched is back at " \
           "safe; after a person's Stop it moves nothing away from safe) /" in text   # test_ux_safety holds the gate to it
    example = re.search(r"sweep: (\{delay_ps: \{.*?\}\}), sets: (\{.*?\}) /", text)
    plan = "plan: delay\nsweep: %s\nsets: %s\nmeasure: [lockin.X]\n" % example.groups()
    assert runtime.validate(plan).startswith("ok: delay, 105 points")       # the example runs on a stage in mm
    found = guide.search("how do I sweep the delay stage in ps")   # kelvin_help finds it too: its line first
    assert found.startswith("A pump-probe delay swept in picoseconds") and "delay_ps" in found.split("\n")[0]


# ------------------------------------------------------------------ H-gov: lab_status says who may widen the lab

def test_lab_status_says_when_no_owners_pin_guards_the_lab_and_names_the_roles(runtime, tmp_path):
    from labharness.accounts import Accounts, LabRoles, OwnerPin
    said = ("no lab owner's PIN is set: auto mode can't be turned on, and anyone at this computer can widen limits or "
            "unlock Hands on the sample (Settings → Instruments → Lab owner's PIN sets one)")
    assert said in runtime.lab_status()   # the app gave it no PIN store: none is set, said plainly (Sam, 2026-12-23)
    home = tmp_path / "Kelvin"
    runtime.owner, runtime.roles = OwnerPin(home), LabRoles(home)
    status = runtime.lab_status()
    assert said in status
    runtime.owner.set("2468")
    assert "owner's PIN" not in runtime.lab_status() and "lab roles" not in runtime.lab_status()
    accounts = Accounts(home)
    accounts.create("Ada", "ada-pass")
    accounts.create("Ben", "ben-pass")
    runtime.roles.set({"Ada": "owner", "Ben": "operator"}, runtime.owner, "2468", "Ada", accounts)
    assert "lab roles: Ada owner, Ben operator; anyone else is a trainee" in runtime.lab_status()
    assert guide.search("is an owner PIN set?").startswith("lab_status says")


# ------------------------------------------------------------------ H-lightfield: said once, not in every lab_status

def test_lightfield_on_this_computer_is_said_once_to_each_chat(runtime, tmp_path, monkeypatch):
    monkeypatch.setattr("labharness.lightfield.root", lambda: str(tmp_path / "LightField"))
    monkeypatch.setattr("labharness.agent.runtime.sys.platform", "win32")
    assert "LightField is installed here" not in runtime.lab_status()   # the lab now, not this computer (F110)
    assert "LightField is installed here" in runtime.lab_status(detail=True)
    assert "LightField is installed here" not in runtime.lab_status(detail=True)   # the same session: said already
    with runtime.attributed({"chat": "c-graphene"}):
        assert "LightField is installed here" in runtime.lab_status(detail=True)   # another chat hears it once
        assert "LightField is installed here" not in runtime.lab_status(detail=True)


def test_lightfield_is_said_to_each_portal_chat_that_asks_not_the_one_holding_the_lab(runtime, tmp_path, monkeypatch):
    """In the portal lab_status is a reading: it runs as its chat's viewer, never under its name (attribution). Keyed
    on the attribution, the first chat to ask heard it for every chat, or the chat holding the lab for another."""
    from labharness.agent.runtime import Viewer
    monkeypatch.setattr("labharness.lightfield.root", lambda: str(tmp_path / "LightField"))
    monkeypatch.setattr("labharness.agent.runtime.sys.platform", "win32")
    said = lambda: "LightField is installed here" in runtime.lab_status(detail=True)   # noqa: E731
    with runtime.viewing(Viewer(chat="chat-graphene")):
        assert said() and not said()
    with runtime.viewing(Viewer(chat="chat-spectra")):
        assert said() and not said()                                           # was: never, the None key had it
    with runtime.attributed({"chat": "chat-holding"}), runtime.viewing(Viewer(chat="chat-raman")):
        assert said()                                                          # the chat asking hears it
    with runtime.attributed({"chat": "chat-holding"}):
        assert said()                                                          # not charged to the holder


# ------------------------------------------------------------------ H-quick: short quick starts, found where docs are

def slug(heading):
    """A heading's anchor, as GitHub makes it."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def test_the_quick_starts_are_where_people_and_kelvin_help_look(runtime):
    quick = doc("quickstart.md")
    assert "quickstart.md" in guide.DOCS and "(docs/quickstart.md)" in (DOCS.parent / "README.md").read_text(
        encoding="utf-8")
    spec = (DOCS.parent / "packaging" / "kelvin.spec").read_text(encoding="utf-8")
    assert all('"%s"' % name in spec for name in guide.DOCS)                   # the app carries what Help reads
    assert [t["title"] for t in guide.topics() if t["where"].startswith("quickstart.md")] == [
        "A first gate sweep with a lock-in", "A first resonator measurement (VNA)", "A scan from the page",
        "Your own Python scripts",
        "Setting up a lab as its PI", "Your first week as a trainee"]   # 0.3.63: a trainee's (Jordan, Q003); 0.3.64:
    #                                                                     a scan without the chat (Jordan, F023)
    assert len(quick.splitlines()) < 95   # short: the other pages have the rest (0.3.64: a VNA quick start too)
    plan = re.search(r"```yaml\n(.*?)```", quick, re.S).group(1)
    assert runtime.validate(plan).startswith("ok: gate_sweep, 201 points")      # the example is a plan that loads
    # 0.3.64: the passage's pointer, after the line
    led = lambda q: re.split(r"\n\n(?=\[)", guide.search(q))[1]  # noqa: E731
    assert led("how do I measure a graphene device with a lock-in and a gate").startswith(
        "[quickstart.md › Quick starts › A first gate sweep with a lock-in]")
    # 0.3.63: the passage on a script queued overnight leads, the quick start among its pointers (Alex, F083)
    overnight = led("how do I make my script queue-safe overnight")
    assert overnight.startswith("[data.md › Plans, data and reports › The queue] A script item is approved")
    assert "[quickstart.md › Quick starts › Your own Python scripts]" in guide.search(
        "how do I run my own Python scripts, and queue one overnight")
    assert "[quickstart.md › Quick starts › Setting up a lab as its PI]" in guide.search("what should a PI set up first")


def test_the_quick_starts_name_what_the_portal_shows_and_link_what_is_there():
    static = Path(labharness.__file__).parent / "web" / "static"
    ui = html.unescape("".join(p.read_text(encoding="utf-8") for p in [static / "index.html"]
                               + sorted(static.glob("*.js"))))
    safety = doc("safety.md")
    box = safety[safety.index("**For the lab's PI:**"):safety.index("## The rules")]
    for name, text in (("quickstart.md", doc("quickstart.md")), ("safety.md", box)):
        names = {n for n in re.findall(r"\*\*(.+?)\*\*", text) if not n.endswith((".", ",", ":")) and
                 not n.startswith("Roles, ")}                                      # a step's own title isn't a button
        assert len(names) > 8 and not sorted(n for n in names if n not in ui), name
        for target, anchor in re.findall(r"\]\(([\w.]*)#([^)]+)\)", text):
            headings = re.findall(r"^#+ (.+)$", doc(target or name), re.M)
            assert anchor in {slug(h) for h in headings}, (name, target, anchor)


# ------------------------------------------------------------------ the page (app.js, run in node as test_bughunt3_webui)

# what the stand-in DOM lacks for these: one element by a class or an attribute, an attribute taken off
MORE_DOM = r"""
Element.prototype.querySelector = function (sel) {
  const a = sel.match(/^\[([\w-]+)="([^"]*)"\]$/), c = sel.match(/^\.([\w-]+)$/);
  return this.all().find((e) => (a ? e.getAttribute(a[1]) === a[2] : c ? e.classList.contains(c[1]) : false)) || null;
};
Element.prototype.removeAttribute = function (k) { delete this.attributes[k]; };
const h = new Function("document", "Node", %s + "\nreturn h;")(document, Node);
""" % json.dumps(H)


@needs_node
def test_w5_the_scan_editor_marks_the_box_a_problem_is_about_and_never_says_none(tmp_path):
    """Jordan typed 1V in to: the loop said it "needs from, to and a nonzero step or points" and no box was marked; an
    empty Setup value read "setup: V needs a number, got None"."""
    code = (_between(JS, "  const edNum = ", "  // a range's points as plans.py counts them")
            + _between(JS, "  function edPlain(text) {", "  function edButtons() {"))
    out = _node(tmp_path, MORE_DOM + """
const ED = { unitOf: new Map([["smu.V", "V"]]), parts: { loops: [{ key: "smu.V", mode: "range", from: 0, to: "1V", by: "points",
             points: null, step: null }] } };
const li = h("li", { class: "ed-loop", "data-i": "0" }, ...["from", "to", "step", "pts"].map((k) => h("input", { "data-f": "l0-" + k })),
             h("span", { class: "ed-count" }), h("ul", { class: "ed-problems ed-loop-problems" }));
li.dataset.i = "0";
$("ed-loops").append(li);
""" + _scope(code, {"$": "$", "h": "h", "ED": "ED", "loopCount": "() => '11 points'", "edButtons": "() => {}",
                    "edRowStill": "() => true"}, ["renderEdCheck"]) + """
const marked = () => li.all().filter((e) => e.getAttribute("aria-invalid") === "true").map((e) => e.getAttribute("data-f"));
const said = () => li.querySelector(".ed-loop-problems").textContent;
const out = {};
ED.check = { loads: false, problems: ["sweep.smu.V: needs from, to and a nonzero step or points (log sweeps: points ≥ 2 and positive ends)",
                                      "setup: V needs a number, got None"] };
k.renderEdCheck();
Object.assign(out, { generic: marked(), genericSaid: said(), rest: $("ed-problems").textContent });
ED.check = { loads: false, problems: ["sweep.smu.V.to: '9 mm' isn't a number in V"] };   // a problem that names its box
k.renderEdCheck();
Object.assign(out, { named: marked(), namedSaid: said() });
Object.assign(ED.parts.loops[0], { to: 1, points: 11 });
ED.check = { loads: true, points: 11, problems: [] };
k.renderEdCheck();
out.fixed = marked();
// points emptied: a count, with no unit; points 0; a step of 0, which is a number, not 0
ED.check = { loads: false, problems: ["sweep.smu.V: needs from, to and a nonzero step or points (log sweeps: points ≥ 2 and positive ends)"] };
ED.parts.loops[0].points = null;
k.renderEdCheck();
out.noPoints = [marked(), said()];
ED.parts.loops[0].points = 0;
k.renderEdCheck();
out.zeroPoints = [marked(), said()];
Object.assign(ED.parts.loops[0], { points: 1, log: true });
k.renderEdCheck();
out.logPoints = [marked(), said()];
Object.assign(ED.parts.loops[0], { by: "step", step: 0, log: false });
k.renderEdCheck();
out.zeroStep = [marked(), said()];
ED.parts.loops[0].step = "";
k.renderEdCheck();
out.noStep = [marked(), said()];
console.log(JSON.stringify(out));
""")
    # 1V is Kelvin's to read (1 V), so its box is not marked: the box the loop still lacks is (test_ux2_portal)
    assert out["generic"] == ["l0-pts"] and out["genericSaid"] == "points: a number"
    assert out["rest"] == "setup: V needs a number"                       # never Python's None
    assert out["named"] == ["l0-to"] and out["namedSaid"] == "sweep.smu.V.to: '9 mm' isn't a number in V"
    assert out["fixed"] == []
    assert out["noPoints"] == [["l0-pts"], "points: a number"]           # was "points: a number in V"
    assert out["zeroPoints"] == [["l0-pts"], "points: 1 or more"]        # was no box marked, the generic line
    assert out["logPoints"] == [["l0-pts"], "points: 2 or more for a log sweep"]
    assert out["zeroStep"] == [["l0-step"], "step: not 0"]               # was "step: a number in V (not “0”)"
    assert out["noStep"] == [["l0-step"], "step: a number in V"]
    changed = _between(JS, "  function edChanged(redraw) {", "  function edRedraw() {")
    assert changed.index("ED.check = Object.assign({}, ED.check, { problems: [] });") < changed.index("edRedraw();")


@needs_node
def test_w5_what_run_or_add_to_sequence_was_refused_for_never_says_none(tmp_path):
    """An empty Setup value loads (the check's line only), so Run and Add stay on; pressed, scan_run's refusal came
    back in red as it was: "not added: setup: output needs on/off, got None"."""
    code = (_between(JS, "  function edPlain(text) {", "  // which loop a problem is about")
            + _between(JS, "  function edSay(text, bad) {", "  // the scan the editor now edits")
            + _between(JS, "  function edRun(queue) {", "  function edRevert() {"))
    out = _node(tmp_path, MORE_DOM + """
const ED = { parts: { setup: [{ key: "smu.output", value: null }], loops: [] }, id: null };
const api = async () => { throw new Error("not added: setup: output needs on/off, got None"); };
""" + _scope(code, {"$": "$", "ED": "ED", "api": "api", "busyWhile": "(keys, work) => work()", "edDirty": "() => true",
                    "peopleText": "(t) => t", "refusedAsk": "() => {}",   # Ask <owner> beside a lock's refusal
                    "edSaved": "() => {}", "queueFromState": "() => {}", "renderQueue": "() => {}",
                    "showScan": "() => {}", "pollState": "() => {}"}, ["edRun", "edSay"]) + """
const out = {};
await k.edRun(true);    // Add to sequence
out.added = [$("ed-msg").textContent, $("ed-msg").classList.contains("bad")];
await k.edRun(false);   // Run
out.run = $("ed-msg").textContent;
k.edSay("sweep.smu.V.to: needs a number, got None; setup: V needs a number, got None", true);
out.both = $("ed-msg").textContent;
console.log(JSON.stringify(out));
""")
    assert out["added"] == ["not added: setup: output needs on/off", True] and out["run"] == out["added"][0]
    assert out["both"] == "sweep.smu.V.to: needs a number; setup: V needs a number"


@needs_node
def test_w5_what_a_run_was_refused_for_the_lock_goes_once_the_lock_changes(tmp_path):
    code = _between(JS, "  function showHands(hands) {", "  // Kelvin's lines with each instrument.parameter")
    out = _node(tmp_path, MORE_DOM + """
const PROT = { hands: { by: "human (portal)", since: "2026-12-22T09:00:00" } };
$("ed-msg").textContent = "the queue did not start; these would be refused: smu.V: human (portal) has hands on the sample";
$("ed-msg").classList.add("bad");
$("queue-msg").textContent = "Added my first IV.";
""" + _scope(code, {"$": "$", "PROT": "PROT"}, ["showHands"]) + """
k.showHands(PROT.hands);   // still locked: nothing changes
const before = $("ed-msg").textContent;
k.showHands(null);         // unlocked
console.log(JSON.stringify({ before, after: $("ed-msg").textContent, bad: $("ed-msg").classList.contains("bad"),
                             queue: $("queue-msg").textContent }));
""")
    assert out["before"].startswith("the queue did not start") and out["after"] == "" and not out["bad"]
    assert out["queue"] == "Added my first IV."                           # another message stays


@needs_node
def test_w4_the_hands_on_toast_names_settings_as_the_lab_panel_does(tmp_path):
    """The toast read "Locked. Smu.compliance_I 100 µA → 1 nA (safe state); …": a raw key, capitalised."""
    # 0.3.64: the toast is one line, its account a click away (toastAccount, test_r6_words): the account still says
    # each setting by its label
    code = _between(JS, "  const WARNS = ", "  // where a toast stands:") + _between(
        JS, "  // Kelvin's lines with each instrument.parameter", "  function openUnlock() {")
    out = _node(tmp_path, MORE_DOM + """
const toasts = [];
const PANEL = { instruments: [{ name: "smu", drives: [{ name: "V", label: "Voltage" }, { name: "compliance_I", label: "Compliance" }],
                                settings: [], readings: [] }, { name: "vna", drives: [{ name: "power", label: "Power" }], settings: [], readings: [] }] };
const lines = ["smu.compliance_I 100 µA → 1 nA (safe state)", "vna.power -10 dBm → -90 dBm (safe state)",
               "held where they are, nothing on them moves until you unlock: stage"];
const api = async () => ({ hands_on: { by: "human (portal)" }, lines });
""" + _scope(code, {"$": "$", "api": "api", "toast": "(t, f) => { toasts.push(t); if (f) f(); }",
                    "showHands": "() => {}", "pollState": "() => {}", "PANEL": "PANEL", "S": "{}", "PROT": "{}"},
             ["handsOn", "peopleText"]) + """
await k.handsOn();
console.log(JSON.stringify({ toast: toasts[0], details: toasts[1],
                             other: k.peopleText("lockin.X and smu.V 1 V → 0 V, 2 s; e.g. 1.5 V") }));
""")
    # each setting by its label, its key beside it once (words.py's rule, 0.3.62: Jordan, F030); 0.3.63: never "until
    # you unlock", as who unlocks is the server's to say (runtime.unlock_said)
    assert out["toast"] == "Locked: nothing moves away from safe. Details ›"
    assert out["details"] == ("smu Compliance (smu.compliance_I) 100 µA → 1 nA (safe state)\nvna Power (vna.power) -10 "
                              "dBm → -90 dBm (safe state)\nheld where they are, nothing on them moves until you unlock: "
                              "stage")
    assert out["other"] == "lockin.X and smu Voltage (smu.V) 1 V → 0 V, 2 s; e.g. 1.5 V"   # one the panel doesn't show stays
    # Bring to safe's and Unlock's too (toastAccount), and every other toast of Kelvin's lines (Set them back's)
    assert JS.count("peopleText(r.lines.join") == JS.count("r.lines.join") >= 1
    assert "const all = (lines || []).map((l) => peopleText(String(l)));" in JS and JS.count("toastAccount(") >= 5


def test_w7_the_lab_header_counts_drives_away_from_safe_not_active():
    """'10 · 0 active' beside Home's '10 / 10 instruments' read as none connected."""
    render = _between(JS, "  function renderInstruments() {", "    // a pointer down on the list")
    assert '" away from safe"' in render and '" active"' not in render
    assert '$("inst-summary").title = $("inst-summary").textContent;' in render
    assert 'inst.active + " away from safe"' in _between(JS, "  function instHead(inst) {", "  function rowSig(inst) {")
    page = (Path(labharness.__file__).parent / "web" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="seg-active" title="Instruments with a drive away from safe, or not responding">Active</button>' in page


@needs_node
def test_w9_the_runs_pane_says_a_run_waits_for_a_yes_in_the_lab_panel(tmp_path):
    """While the scan's card waited in the Lab panel, the Runs pane said only "queue started"."""
    code = _between(JS, "  function scanWaits(pending) {", "  function toggleSeq(open, message) {")
    out = _node(tmp_path, MORE_DOM + """
$("scan-wait").hidden = true;
""" + _scope(code, {"$": "$"}, ["scanWaits"]) + """
const out = [];
k.scanWaits([{ id: "a1", title: "Run plan my first IV: 11 points, ~3 s" }]);
out.push([$("scan-wait").hidden, $("scan-wait-text").textContent]);
k.scanWaits([{ id: "a2", title: "Add instrument dmm at GPIB0::22?" }]);   // not a run's: nothing to say in the Scan
out.push([$("scan-wait").hidden, $("scan-wait-text").textContent]);
k.scanWaits([]);
out.push([$("scan-wait").hidden, $("scan-wait-text").textContent]);
// the queue's card (Run in the editor, the Scan list's play, the Sequence's Start), a script's, a kept experiment's
for (const title of ["Run the queue: 1 scan, ~3 s", "Run script iv_sweep?", "Run iv-scan, version 2?",
                     "Run a command on pi@lab-rpi over SSH?", "Run code on the board at 192.168.1.9?"]) {
  k.scanWaits([{ id: "a3", title }]);
  out.push([$("scan-wait").hidden, $("scan-wait-text").textContent]);
}
console.log(JSON.stringify(out));
""")
    wait = "Waiting for your approval in the Lab panel: "
    assert out == [[False, wait + "Run plan my first IV: 11 points, ~3 s"], [True, ""], [True, ""],
                   [False, wait + "Run the queue: 1 scan, ~3 s"], [False, wait + "Run script iv_sweep?"],
                   [False, wait + "Run iv-scan, version 2?"], [True, ""], [True, ""]]   # SSH's and a board's: no scan
    made = (Path(labharness.__file__).parent / "agent" / "runtime.py").read_text(encoding="utf-8")
    # the queue's title, a foreseen stop at its end (0.3.63's runs: forecast.stop_title), starts as the page reads it
    assert 'title = "Run the queue: %s%s%s"' in made and 'request.title = "Run %s, version %d%s?"' in made   # as made
    assert "scanWaits(s.pending.filter((p) => PANEL.loose.has(p.id)));" in JS     # the Lab panel's own, each poll
    assert '$("scan-wait-lab").addEventListener("click", () => paneShow("labpanel"));' in JS
