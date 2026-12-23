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
    assert HTML.index('id="models-why"') > HTML.index('<section class="set-page" data-page="models" hidden>')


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
    assert said == ("Still at safe after Hands on the sample (set again what your next measurement needs): "
                    "smu.compliance_I 1 nA (was 100 µA), vna.power -90 dBm (was -30 dBm)"), said
    # the toast puts it after "Unlocked.", as the Lab panel names the settings
    assert 'toast("Unlocked." + (r.lines.length ? " " + asInPanel(r.lines.join("; ")) : ""));' in JS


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
    assert "kept as they are (they don't touch the sample): tc, magnet, counter" in lines
    assert again[0] == "everything that reaches the sample was already at safe"
    assert not any(x.startswith("already at safe: ") for x in again)
