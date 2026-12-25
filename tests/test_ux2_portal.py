"""Ten simulated researchers on Kelvin 0.3.59's portal page (2026-12-22, second round), kept fixed: a run that started
and ended between two of the page's polls takes its place in the Scan (the Scan kept the run before it); the scan
editor's × gives Runs back the place the editor took; a message with no model opens Settings on Models saying why; an
opened instrument row says its switch is Kelvin's connection, not an output; the unlock's words are a sentence; Hands on
the sample names what was at safe already; a box typed into loses the mark of what it fixed at once, and a value with
its unit is never marked as no number; an edited scan says "edited from" in the Scan's list."""
import json
from pathlib import Path

import pytest

import labharness
from labharness import ScriptedApprover
from simlab import build_virtual_lab
from test_bughunt3_webui import H, JS, _between, _node, _scope, needs_node   # the page's own functions, in node

STATIC = Path(labharness.__file__).parent / "web" / "static"
SEQ_JS = (STATIC / "seq.js").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
DOCS = Path(labharness.__file__).parents[2] / "docs"

# what the stand-in DOM lacks for these: one element by a class or an attribute, an attribute taken off; h() itself
MORE_DOM = r"""
Element.prototype.querySelector = function (sel) {
  const a = sel.match(/^\[([\w-]+)="([^"]*)"\]$/), c = sel.match(/^\.([\w-]+)$/);
  return this.all().find((e) => (a ? e.getAttribute(a[1]) === a[2] : c ? e.classList.contains(c[1]) : false)) || null;
};
Element.prototype.removeAttribute = function (k) { delete this.attributes[k]; };
const h = new Function("document", "Node", %s + "\nreturn h;")(document, Node);
""" % json.dumps(H)


def runtime(tmp_path):
    pytest.importorskip("mcp")
    from labharness.agent.runtime import LabRuntime
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 50), tmp_path / "data")


# ------------------------------------------------------------------ F023, F048: the Scan's run is the one that ran last

@needs_node
def test_a_run_that_ended_between_two_polls_takes_its_place_in_the_scan(tmp_path):
    """Jordan (F023, F048) ran "my first IV" again with smu.output on: the run took a fraction of a second, between
    two of the page's looks at the lab, so it was never seen running, and the Runs pane kept showing the run before it
    (Finished · 21 points · 20261222-195132, "No signal: smu.output was off"). A run the lab state names that the page
    hasn't shown is now the Scan's, ended; on loading, the last run is only noted (no pane opens for an old run)."""
    code = (_between(JS, "  function noticeRun(runId, plan) {", "  // a run the page hears of by itself")
            + "function poll(s) {\n" + _between(JS, '    part("the running run", () => {', '    part("the queue", () => {')
            + "}\n")
    out = _node(tmp_path, """
const RUNS = { tabs: new Map(), dismissed: new Set(), heard: undefined }, did = [];
const runTab = (id, plan) => { const t = { runId: id, plan }; RUNS.tabs.set(id, t); did.push("tab " + id); return t; };
""" + _scope(code, {"RUNS": "RUNS", "runTab": "runTab", "part": "(what, fn) => fn()",
                    "setTabStatus": "(t, st) => did.push(t.runId + ' ' + st)",
                    "loadFinal": "(t) => did.push('final ' + t.runId)",
                    "showNewRun": "(id, plan) => did.push('show ' + id + ' ' + plan)",
                    "pollLive": "() => did.push('poll live')"}, ["poll"]) + """
const out = [];
const look = (live) => { did.length = 0; k.poll({ live }); out.push(did.slice()); };
look({ run_id: "A", plan: "old", status: "done" });             // loading: the last run, as it was
look({ run_id: "A", plan: "old", status: "done" });
look({ run_id: "B", plan: "my first IV", status: "done" });     // started and ended between two polls
look({ run_id: "B", plan: "my first IV", status: "done" });
look({ run_id: "C", plan: "iv", status: "running" });           // seen running: as before
look({ run_id: "C", plan: "iv", status: "done" });
RUNS.dismissed.add("D");
look({ run_id: "D", plan: "put away", status: "done" });        // its x was pressed: never back
look(null);
look({ run_id: "E", plan: "first of a new data folder", status: "aborted" });
console.log(JSON.stringify(out));
""")
    assert out[0] == [] and out[1] == []                                   # no old run pops up on loading
    assert out[2] == ["tab B", "B finishing", "final B", "show B my first IV"]
    assert out[3] == []
    assert out[4] == ["tab C", "C running", "show C iv", "poll live"] and out[5] == []
    assert out[6] == [] and out[7] == []
    assert out[8] == ["tab E", "E finishing", "final E", "show E first of a new data folder"]
    # noticeEnded shows it by the rule a run that starts follows: never a pane put away for it
    ended = _between(JS, "  function noticeEnded(runId, plan) {", "  // a run the page hears of by itself")
    assert "showNewRun(runId, plan);" in ended and "paneShow" not in ended and "toggleRuns" not in ended


# ------------------------------------------------------------------ F024, F047: the editor's x gives Runs its place back

@needs_node
def test_the_scan_editors_x_brings_back_the_runs_pane_it_took_the_place_of(tmp_path):
    """Jordan (F024, F047): where Runs and the scan editor don't both fit, the editor (and the Lab panel with an
    approval card) took Runs' place; closing the editor then left Runs closed ("closing the scan editor closed the whole
    Runs pane"), so the run just approved was out of sight. The x now brings Runs back where it fits; Runs the person
    opened or closed meanwhile is left as they left it."""
    code = _between(JS, "  async function closeEditor() {", "  // what a box holds: a number when it is one")
    out = _node(tmp_path, """
const ROOM = { underEd: false }, RUNS = { open: false }, did = [];
let room = true;
""" + _scope(code, {"ROOM": "ROOM", "RUNS": "RUNS", "edDirty": "() => false", "edLeave": "async () => true",
                    "toggleEditor": "(on) => did.push('editor ' + on)",
                    "fitsBeside": "(id) => room",
                    "toggleRuns": "(on) => { RUNS.open = on; did.push('runs ' + on); }"}, ["closeEditor"]) + """
const out = [];
const close = async () => { did.length = 0; await k.closeEditor(); out.push(did.slice()); };
ROOM.underEd = true; await close();                     // put away for the editor: back
RUNS.open = false; await close();                       // nothing put away since: the x closes the editor alone
ROOM.underEd = true; room = false; await close();       // no room beside what is open now: it waits for its button
out.push(ROOM.underEd);
console.log(JSON.stringify(out));
""")
    assert out[0] == ["editor false", "runs true"]
    assert out[1] == ["editor false"] and out[2] == ["editor false"] and out[3] is False
    fit = _between(JS, "  function fitLayout() {", "  // a pane's left edge, dragged")
    assert 'if (away === "runpane" && ED.open) ROOM.underEd = true;' in fit
    assert fit.index("ROOM.underEd = true;") < fit.index("try { TOGGLE[away](false); }")
    assert "if (RUNS.open) ROOM.underEd = false;" in _between(JS, "  function toggleRuns(open) {", "  // a run asked for")
    assert "(its × gives Runs its place back, where it fits)" in (DOCS / "portal.md").read_text(encoding="utf-8")


# ------------------------------------------------------------------ F049: no model: Settings says why

@needs_node
def test_a_message_with_no_model_opens_settings_on_models_saying_why(tmp_path):
    """Jordan (F049): every starter (Check the lab, Set up my instruments, ...) and "/help" opened Settings on the page
    left last (Models, with API keys and ChatGPT's sign-in), with no word that the chat needs a model and the Lab and
    Runs panes work without one."""
    code = _between(JS, "  function needModel() {", "  function openSettings() {")
    out = _node(tmp_path, """
const did = [];
$("models-why").hidden = true;
""" + _scope(code, {"$": "$", "openSettings": "() => did.push('settings')",
                    "settingsPage": "(p) => did.push('page ' + p)"}, ["needModel"]) + """
k.needModel();
console.log(JSON.stringify({ did, shown: !$("models-why").hidden }));
""")
    assert out == {"did": ["settings", "page models"], "shown": True}
    send = _between(JS, "  async function sendMessage(text) {", "    const extra = compareOn()")
    assert "if (!model) { needModel(); return; }" in send and "openSettings()" not in send
    opening = _between(JS, "  function openSettings() {", "    settingsPage(store(")
    assert '$("models-why").hidden = true;' in opening      # Settings opened any other way says nothing of it
    why = HTML[HTML.index('<p id="models-why"'):]
    why = why[:why.index("</p>")]
    assert "hidden" in why and "needs a model" in why and "The Lab panel, Runs and Home work without one." in why
    # on Models, under its card of what acts at once (that stays first under the title: test_settings_pending)
    assert HTML.index('id="models-why"') > HTML.index('<div id="compare-field" class="field set-now">') > \
        HTML.index('<section class="set-page" data-page="models" hidden>')


# ------------------------------------------------------------------ F050: the row's switch is Kelvin's connection

@needs_node
def test_an_opened_instrument_row_says_its_switch_is_kelvins_connection_not_an_output(tmp_path):
    """Jordan (F050): the smu row's switch was on (blue) while the opened row said "Output off"; its only words were
    the screen reader's label, so it read as the instrument's power switch."""
    code = (_between(JS, "  function splitValue(text) {", "  function kv(item) {")
            + _between(JS, "  function instHead(inst) {", "  // everything else a row draws")
            + _between(JS, "  function instrumentRow(inst) {", "  // an opened instrument's address"))
    out = _node(tmp_path, MORE_DOM + _scope(code, {
        "h": "h", "icon": "() => h('i')", "ICONS": "{}", "instId": "(n) => 'inst-' + n", "OPEN": "new Set(['smu'])",
        "PANEL": "{ switching: new Map(), refused: new Map() }", "FRESH": "new Set()", "pollState": "() => {}",
        "renderInstruments": "() => {}", "switchInstrument": "() => {}", "installOffer": "() => []",
        "SHOW_SETTINGS": "new Set()", "instTools": "() => h('div')",
        "kv": "(d) => h('div', {}, d.label + ' ' + d.value)"}, ["instrumentRow"]) + """
const smu = (enabled) => ({ name: "smu", model: "Virtual Source-Meter", kind: "smu", state: "safe", enabled, active: 0,
  readings: [{ name: "I", label: "Current", value: "1.2 pA" }], headline: "I", settings: [], address: "sim://smu",
  drives: [{ name: "output", label: "Output", value: "off" }] });
const on = k.instrumentRow(smu(true)), off = k.instrumentRow(smu(false));
const sw = (card) => card.all().find((e) => e.getAttribute("role") === "switch");
console.log(JSON.stringify({ on: on.textContent, off: off.textContent, label: sw(on).getAttribute("aria-label"),
                             checked: sw(on).getAttribute("aria-checked") }));
""")
    said = "The switch is Kelvin's connection to smu, not an output."
    assert said in out["on"] and "Output off" in out["on"]
    assert out["on"].index(said) < out["on"].index("Output off")   # above the outputs it could be taken for
    assert said not in out["off"] and "Off: no commands, readings or alarms." in out["off"]
    assert out["label"] == "Kelvin's connection to smu" and out["checked"] == "true"


# ------------------------------------------------------------------ F081: the unlock's words

def test_the_unlock_says_what_stays_at_safe_in_a_sentence(tmp_path):
    """Jordan (F081): the unlock's toast read "Unlocked. still at the safe values Hands on the sample set (set again
    what the next measurement needs): smu Compliance 1 nA (was 100 µA), ..." (whether to restore them is the lab
    owner's to decide: only the words changed)."""
    rt = runtime(tmp_path)
    try:
        rt.hands_on("Jordan")
        said = rt.hands_off("Jordan")[0]
    finally:
        rt.close_instruments(5)
    assert said == ("Still at safe after Hands on the sample (set again what your next measurement needs, or Set "
                    "them back in the Lab panel): smu.compliance_I 1 nA (was 100 µA), vna.power -90 dBm (was -30 "
                    "dBm)"), said   # offered back there since 0.3.62 (Jordan, F031: the lab owner decided it)
    # the toast puts it after "Unlocked.", each setting as the Lab panel names it (peopleText); since 0.3.64 one line
    # with its account a click away, a line that says "still" kept in it (toastAccount, test_r6_words)
    assert 'toastAccount("Unlocked.", r.lines);' in JS and "const WARNS = /\\bstill\\b|" in JS


# ------------------------------------------------------------------ F109: Hands on names what was at safe already

def test_hands_on_the_sample_names_what_was_at_safe_already(tmp_path):
    """Jordan (F109): the lock's toast named smu and vna (set to safe), tc, magnet, counter (kept) and stage (held), but
    not the laser, lock-in, pulse generator or microwave source: they were at safe already, and Jordan opened the laser's
    row to see that its emission was off."""
    rt = runtime(tmp_path)
    try:
        lines = rt.hands_on("Jordan")
        again = rt.hands_on("Jordan")                                    # nothing left to move: said once, as before
    finally:
        rt.close_instruments(5)
    already = [x for x in lines if x.startswith("already at safe: ")]
    assert len(already) == 1, lines
    assert set(already[0][len("already at safe: "):].split(", ")) == {"lockin", "laser", "pg", "mw"}, lines
    assert lines.index(already[0]) == 2 and lines[0].startswith("smu.compliance_I") and lines[1].startswith("vna.power")
    assert "kept as they are (the sample's surroundings and meters: Hands on the sample changes no temperature or " \
        "field): tc, magnet, counter" in lines
    assert again[0] == "everything that reaches the sample was already at safe"
    assert not any(x.startswith("already at safe: ") for x in again)


# ------------------------------------------------------------------ F082, F110: the editor's marks follow the typing

@needs_node
def test_a_box_typed_into_loses_the_mark_of_what_it_fixed_and_a_unit_is_no_mistake(tmp_path):
    """Jordan (F082, F110): typing 0, 2V and 21 into from, to and points left all three red, saying "from: a number in
    V; to: a number in V; points: a number": the check of the empty boxes stood until the next one came, and 2V (which
    Kelvin reads as 2 V) was marked "not a number" while points was still empty. Changing only to cleared all three."""
    code = (_between(JS, "  const edNum = ", "  // a range's points as plans.py counts them")
            + _between(JS, "  function edPlain(text) {", "  function edButtons() {"))
    generic = "sweep.smu.V: needs from, to and a nonzero step or points (log sweeps: points ≥ 2 and positive ends)"
    out = _node(tmp_path, MORE_DOM + """
const loop = { key: "smu.V", mode: "range", from: null, to: null, step: null, points: null, by: "points" };
const ED = { unitOf: new Map([["smu.V", "V"]]), parts: { loops: [loop] } };
const li = h("li", { class: "ed-loop", "data-i": "0" }, ...["from", "to", "step", "pts"].map((x) => h("input", { "data-f": "l0-" + x })),
             h("span", { class: "ed-count" }), h("ul", { class: "ed-problems ed-loop-problems" }));
li.dataset.i = "0";
$("ed-loops").append(li);
""" + _scope(code, {"$": "$", "h": "h", "ED": "ED", "loopCount": "() => ''", "edButtons": "() => {}"},
             ["renderEdCheck", "edBoxes"]) + """
const marked = () => li.all().filter((e) => e.getAttribute("aria-invalid") === "true").map((e) => e.getAttribute("data-f"));
const said = () => li.querySelector(".ed-loop-problems").textContent;
const out = [];
const look = () => { k.renderEdCheck(); out.push([marked(), said()]); };
ED.check = { loads: false, problems: [%s], seen: [k.edBoxes(loop)] };   // the check of the empty boxes
look();
loop.from = 0; look();             // typed (edChanged draws the check again at once)
loop.to = "2V"; look();
loop.points = 21; look();          // all typed: the old check's line goes; the next check says what it finds
// a box Kelvin can't read is said by itself, until it is typed in again
Object.assign(loop, { to: "2kg" });
ED.check = { loads: false, problems: ["sweep.smu.V.to: '2kg' isn't a number in V"], seen: [k.edBoxes(loop)] };
look();
loop.to = 2; look();
// nothing typed since: what the check said stands (a log sweep from 0: every box filled)
Object.assign(loop, { from: 0, to: 1, points: 11, log: true });
ED.check = { loads: false, problems: [%s], seen: [k.edBoxes(loop)] };
look();
console.log(JSON.stringify(out));
""" % (json.dumps(generic), json.dumps(generic)))
    assert out[0] == [["l0-from", "l0-to", "l0-pts"], "from: a number in V; to: a number in V; points: a number"]
    assert out[1] == [["l0-to", "l0-pts"], "to: a number in V; points: a number"]
    assert out[2] == [["l0-pts"], "points: a number"]                      # 2V is 2 V: never "not a number"
    assert out[3] == [[], ""]
    assert out[4] == [["l0-to"], "sweep.smu.V.to: '2kg' isn't a number in V"]
    assert out[5] == [[], ""]
    assert out[6][0] == [] and "needs from, to and a nonzero step or points" in out[6][1]
    changed = _between(JS, "  function edChanged(redraw) {", "  function edRedraw() {")
    assert "else if (ED.check) renderEdCheck();" in changed
    check = _between(JS, "  async function edCheck() {", "  // a value not given yet is Python's None")
    assert check.index("const seen = ") < check.index('await api("/api/library"') and "Object.assign(c, { seen, rows, sent })" in check


@needs_node
def test_text_kelvin_reads_in_no_unit_and_a_step_of_0_with_its_unit_are_marked(tmp_path):
    """The F082 fix marked, for "needs from, to and a nonzero step or points", only the boxes still empty, a value Kelvin
    can't read having a line of its own. One in another unit has (sweep.smu.V.step: 'abc' isn't a number in V); but
    text in points (a count: 21pts), a step of 0 with its unit (0V) and text in a variable's from (no unit to read it
    in) come back as only that line, and no box was marked, where before each was. A variable's text that is no number
    has a line of its own now that a variable takes the unit its values are written in (2V is 2 V)."""
    rt = runtime(tmp_path)
    base = {"key": "smu.V", "mode": "range", "from": 0, "to": 2, "step": None, "points": None, "by": "points",
            "measure": ["smu.I"]}
    cases = [dict(base, points="21pts"), dict(base, by="step", step="0V"), dict(base, by="step", step="0 mV"),
             dict(base, key="n", by="step", step=0.1, **{"from": "abc"}), dict(base, to="2V")]
    checks = [rt.scan_check({"name": "t", "loops": [loop]})["problems"] for loop in cases]
    assert all(len(p) == 1 and "needs from, to and a nonzero step or points" in p[0] for p in checks[:3] + checks[4:]), \
        checks
    assert checks[3] == ["sweep.n.from: 'abc' isn't a number"], checks
    code = (_between(JS, "  const edNum = ", "  // a range's points as plans.py counts them")
            + _between(JS, "  function edPlain(text) {", "  function edButtons() {"))
    out = _node(tmp_path, MORE_DOM + """
const loop = {};
const ED = { unitOf: new Map([["smu.V", "V"], ["smu.I", "A"]]), parts: { loops: [loop] } };
const li = h("li", { class: "ed-loop", "data-i": "0" }, ...["from", "to", "step", "pts"].map((x) => h("input", { "data-f": "l0-" + x })),
             h("span", { class: "ed-count" }), h("ul", { class: "ed-problems ed-loop-problems" }));
li.dataset.i = "0";
$("ed-loops").append(li);
""" + _scope(code, {"$": "$", "h": "h", "ED": "ED", "loopCount": "() => ''", "edButtons": "() => {}"},
             ["renderEdCheck", "edBoxes"]) + """
const marked = () => li.all().filter((e) => e.getAttribute("aria-invalid") === "true").map((e) => e.getAttribute("data-f"));
const said = () => li.querySelector(".ed-loop-problems").textContent;
const out = [];
const look = () => { k.renderEdCheck(); out.push([marked(), said()]); };
const cases = %s, checks = %s;
cases.forEach((c, i) => {
  for (const x of Object.keys(loop)) delete loop[x];
  Object.assign(loop, c);
  ED.check = { loads: false, problems: checks[i], seen: [k.edBoxes(loop)] };
  look();
});
Object.assign(loop, cases[0], { points: 21 });   // 21pts typed again as 21: its line goes at once
ED.check = { loads: false, problems: checks[0], seen: [k.edBoxes(cases[0])] };
look();
console.log(JSON.stringify(out));
""" % (json.dumps(cases), json.dumps(checks)))
    assert out[0] == [["l0-pts"], "points: a number (not “21pts”)"]
    assert out[1] == [["l0-step"], "step: not 0"]                           # 0V is 0 V, not "a number in V"
    assert out[2] == [["l0-step"], "step: not 0"]
    assert out[3] == [["l0-from"], "sweep.n.from: 'abc' isn't a number"]   # a variable's text: its own line
    assert out[4] == [["l0-pts"], "points: a number"]                       # 2V is 2 V (F110): still unmarked
    assert out[5] == [[], ""]


# ------------------------------------------------------------------ F083: an edited scan says so in the Scan's list

@needs_node
def test_a_scan_edited_and_kept_beside_its_original_says_edited_from_in_the_list(tmp_path):
    """Jordan (F083): "my first IV", edited (Setup smu.output on) and Run, was kept as a new scan beside the original,
    as the editor does; the Scan's list then showed "my first IV  smu.V 0 → 2 V, 21 points · smu.I" twice, with nothing
    to tell which had the new setup."""
    code = _between(SEQ_JS, "  function fnGroups() {", "  function renderFns() {")
    summary = "smu.V 0 → 2 V, 21 points · smu.I"
    scans = [{"id": "plan-a", "name": "my first IV", "summary": summary},
             {"id": "plan-b", "name": "my first IV", "summary": summary, "edited_from": "my first IV"},
             {"id": "plan-c", "name": "IV with output on", "summary": summary, "edited_from": "my first IV", "named": True}]
    out = _node(tmp_path, "const SEQ = { exps: [], vis: new Map(), drafts: [], filter: '', lib: { scans: %s } };\n"
                % json.dumps(scans) + _scope(code, {"SEQ": "SEQ", "base": "(p) => p"}, ["fnGroups"]) + """
const subs = () => k.fnGroups().flatMap(([, fns]) => fns.map((f) => f.sub));
const all = subs();
SEQ.filter = "edited";
console.log(JSON.stringify({ all, found: subs() }));
""")
    assert out["all"] == [summary, "edited from my first IV · " + summary, summary]
    assert out["found"] == ["edited from my first IV · " + summary]   # the search finds it by it too


# ------------------------------------------------------------------ F084 (not changed): the value menu has its name

def test_the_setup_value_menu_is_named_for_screen_readers():
    """Jordan (F084) read the Setup row's value menu as combobox "…": the browser tool named every menu by its option
    shown (the loop's own menus too: "Voltage (V)"). The menu has its name, "Setup 1: its value", as each of the
    editor's menus has one; nothing changed."""
    rows = _between(JS, "  function edRows(which) {", "  // a change: the buttons now")
    assert '"aria-label": label + ": its value", "data-f": f + "-val"' in rows
    assert '"aria-label": label + (expr ? ": its expression" : ": its value")' in rows
