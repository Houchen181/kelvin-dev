"""The third bug hunt's findings in the page (2026-12-21): the portal's script (app.js) and the approval page
(agent/ui.html). Each function is run as the page has it, in node on a small stand-in for the DOM, so what is checked
is what the page does: a range within rounding of its values drawn, never an endless loop; a Sample whose mount was
refused shows what is mounted; what is typed in a notebook entry outlives a redraw, and a Save is one entry; the
approval page names an old access key and keeps its cards (and their focus) across its polls; the run table says what
it shows and the newest rows of a run measuring; a link's URL is no text for the emphasis."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import labharness

STATIC = Path(labharness.__file__).parent / "web" / "static"
JS = (STATIC / "app.js").read_text(encoding="utf-8")
UI = (Path(labharness.__file__).parent / "agent" / "ui.html").read_text(encoding="utf-8")
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(not NODE, reason="node runs the page's own functions")

# Enough of the DOM for the functions run here: elements made, put in, moved and taken out (and the focus with them),
# their text, values, attributes and listeners; a select's value is one of its options'. document.getElementById
# makes a connected element for an id it hasn't seen.
FAKE_DOM = r"""
class Node {}
class Text extends Node {
  constructor(s) { super(); this.data = String(s); this.parentNode = null; }
  get textContent() { return this.data; }
  remove() { detach(this); }
}
const detach = (n) => {
  const p = n.parentNode;
  if (!p) return;
  p.children.splice(p.children.indexOf(n), 1);
  n.parentNode = null;
  if (document.activeElement && !document.activeElement.isConnected) document.activeElement = document.body;
};
class Element extends Node {
  constructor(tag) {
    super();
    Object.assign(this, { tagName: tag.toUpperCase(), children: [], parentNode: null, attributes: {}, listeners: {},
                          dataset: {}, style: {}, className: "", hidden: false, disabled: false, title: "", _value: "" });
  }
  get classList() {
    const el = this, list = () => el.className.split(" ").filter(Boolean);
    return { contains: (c) => list().includes(c), add: (c) => { if (!list().includes(c)) el.className = [...list(), c].join(" "); },
             remove: (c) => { el.className = list().filter((x) => x !== c).join(" "); },
             toggle: (c, on) => { if (on === undefined) on = !list().includes(c); el.classList[on ? "add" : "remove"](c); } };
  }
  setAttribute(k, v) {
    this.attributes[k] = String(v);
    if (k === "value") this._value = String(v);
    if (k === "hidden" || k === "disabled") this[k] = true;
  }
  getAttribute(k) { return k in this.attributes ? this.attributes[k] : null; }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }
  dispatch(t, more) {
    const ev = Object.assign({ type: t, target: this, currentTarget: this, detail: 1, preventDefault() {} }, more);
    return (this.listeners[t] || []).map((f) => f(ev));
  }
  click() { return this.disabled ? [] : this.dispatch("click"); }   // a disabled button takes no press
  append(...kids) {
    for (let k of kids) {
      if (!(k instanceof Node)) k = new Text(k);
      detach(k);
      k.parentNode = this;
      this.children.push(k);
    }
  }
  appendChild(k) { this.append(k); return k; }
  replaceChildren(...kids) { for (const c of [...this.children]) detach(c); this.append(...kids); }
  remove() { detach(this); }
  get textContent() { return this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { this.replaceChildren(); if (v !== "" && v != null) this.append(String(v)); }
  set innerHTML(v) { this.replaceChildren(); this.append(String(v)); }
  get isConnected() { let n = this; while (n.parentNode) n = n.parentNode; return n === document.body; }
  contains(n) { while (n) { if (n === this) return true; n = n.parentNode; } return false; }
  focus() { if (this.isConnected) document.activeElement = this; }
  all() { return this.children.filter((c) => c instanceof Element).flatMap((c) => [c, ...c.all()]); }
  querySelectorAll(sel) {
    const tags = sel.split(",").map((s) => s.trim().toUpperCase());
    return this.all().filter((c) => tags.includes(c.tagName));
  }
  get options() { return this.all().filter((c) => c.tagName === "OPTION"); }
  get value() {
    if (this.tagName !== "SELECT") return this._value;
    const opts = this.options;
    return (opts.find((o) => o.value === this._value) || opts[0] || { value: "" }).value;
  }
  set value(v) {
    v = String(v);
    if (this.tagName === "SELECT" && !this.options.some((o) => o.value === v)) v = "\u0000none";
    this._value = v;
  }
}
const ids = {};
const document = {
  body: new Element("body"),
  createElement: (t) => new Element(t),
  createTextNode: (s) => new Text(s),
  getElementById: (id) => ids[id] || (ids[id] = document.body.appendChild(new Element("div"))),
};
document.activeElement = document.body;
function Option(text, value) {
  const o = document.createElement("option");
  o.append(text);
  o.value = value === undefined ? text : value;
  return o;
}
const $ = (id) => document.getElementById(id);
const tick = () => new Promise((r) => setTimeout(r, 5));
const byText = (root, tag, text) => root.querySelectorAll(tag).find((b) => b.textContent === text);
"""


def _between(src, start, end):
    """The page's code from one line of it up to (not with) another."""
    i = src.index(start)
    return src[i:src.index(end, i)]


def _node(tmp_path, script):
    """Run a script in node on the stand-in DOM; its last line printed is JSON."""
    path = tmp_path / "page.js"
    path.write_text(FAKE_DOM + "\n(async () => {\n" + script
                    + "\n})().catch((e) => { console.error(e); process.exit(1); });\n", encoding="utf-8")
    # a small heap: an endless loop that fills an array ends in a second, not with the computer's memory
    run = subprocess.run([NODE, "--max-old-space-size=64", str(path)], capture_output=True, text=True,
                         encoding="utf-8", timeout=60)
    assert run.returncode == 0, run.stderr[-3000:]
    return json.loads(run.stdout.strip().splitlines()[-1])


def _scope(code, given, returns):
    """JS that runs the page's code with the names it uses given (name: a JS expression) and keeps what it returns
    as k. The stand-in DOM's names are given too: code made by new Function sees no script's own consts."""
    given = dict({"document": "document", "Node": "Node", "Option": "Option"}, **given)
    return "const k = new Function(%s)(%s);\n" % (
        ", ".join([json.dumps(n) for n in given] + [json.dumps(code + "\nreturn { %s };" % ", ".join(returns))]),
        ", ".join(given.values()))


H = _between(JS, "  function h(tag, attrs, ...kids) {", "  const ICONS = {")


# --- ui-1: a plotted range within rounding of its values -------------------------------------------------------------

@needs_node
def test_ui1_a_range_within_rounding_of_its_values_is_drawn_and_never_hangs(tmp_path):
    """0.1 + 0.2 beside 0.3 (a mean of three equal readings beside one of two, a converted column): the tick step
    under half a unit in the last place never moved the sum, and the page looped until it ran out of memory."""
    code = _between(JS, "  function niceTicks(lo, hi, count) {", "  function tickText(")
    out = _node(tmp_path, _scope(code, {}, ["niceTicks"]) + """
const out = [];
for (const [lo, hi] of [[0.3, 0.1 + 0.2], [300, 300.00000000000006], [1.5, 1.5000000000000002], [0.1, 0.30000000000000004 - 0.2],
                        [1700000000, 1700000000.0000002], [0, 1], [5, 5], [0, 0], [-2e-9, 3e-9], [-1e-20, 1e-20], [12.5, 1e4],
                        [429228004229873, 429228004229973]]) {
  const r = k.niceTicks(lo, hi, 4);
  out.push({ lo, hi, n: r.ticks.length, rising: r.ticks.every((t, i) => !i || t > r.ticks[i - 1]),
             holds: r.lo <= lo && r.hi >= hi && r.hi > r.lo, flat: !!r.flat });
}
console.log(JSON.stringify(out));
""")
    for r in out:
        assert 2 <= r["n"] <= 12 and r["holds"], r
        assert r["rising"] or r["lo"] > 1e14, r   # 12 digits can't tell 100 Hz apart at 429 THz: its ticks are one
    # a range a few units in its last place wide is one value; 100 Hz at 429 THz (2e-13 of it) is a range
    assert [r["flat"] for r in out] == [True] * 5 + [False, True, True, False, False, False, False]
    # the x axis of such a curve is the padded one too: its points in the middle, not stretched from edge to edge
    chart = _between(JS, "  function lineChart(opts) {", "    function build(W, H) {")
    assert "if (X.flat) { xRange[0] = X.lo; xRange[1] = X.hi; }" in chart


# --- ui-2: the Sample select after a refused mount --------------------------------------------------------------------

@needs_node
def test_ui2_a_refused_mount_puts_the_sample_select_back_to_what_is_mounted(tmp_path):
    """A protected device A mounted, B picked, the mount refused (the owner's PIN cancelled, a trainee): the select
    said B until the list was loaded again, and Hands on's Unlock, which copies it, then named B while A stayed."""
    code = _between(JS, '  const MOUNT = { choices: [], key: "" };', "  function showHands(hands) {")
    out = _node(tmp_path, """
const choices = [{ project: "p1", name: "Gates", devices: [{ id: "A", name: "A" }, { id: "B", name: "B" }] }];
const A = { project: "p1", device: "A", device_name: "A", project_name: "Gates", protection_lines: ["gate within ±5 V"] };
const sel = document.body.appendChild(document.createElement("select"));
ids["mount-select"] = sel;
const toasts = [], posts = [];
const api = async (path, opts) => {
  if (!(opts && opts.body)) return { choices, mounted: A };
  posts.push(opts.body);
  const e = new Error("Taking out A needs the lab owner's PIN"); e.status = 403; throw e;
};
const h = new Function("document", "Node", %s + "\\nreturn h;")(document, Node);
const icon = () => document.createElement("svg");
""" % json.dumps(H) + _scope(code, {"$": "$", "api": "api", "toast": "(t) => toasts.push(t)", "h": "h", "icon": "icon",
                                         "S": "{}", "askText": "null", "projectName": "null"},
                                   ["MOUNT", "loadMount", "showMounted", "mountChosen"]) + """
await k.loadMount();
const mounted = sel.value;
sel.value = JSON.stringify(["p1", "B"]);   // the person picks B
await k.mountChosen();
const after = sel.value;
k.showMounted(A);   // the next poll: A is still mounted
console.log(JSON.stringify({ mounted, after, poll: sel.value, toasts, posts, tip: sel.title }));
""")
    a = json.dumps(["p1", "A"], separators=(",", ":"))
    assert out["posts"] == [{"project": "p1", "device": "B"}]   # B was asked for
    assert out["toasts"] == ["Taking out A needs the lab owner's PIN"]   # and said no to
    assert out["mounted"] == out["after"] == out["poll"] == a, out   # the select shows A, as the tip does
    assert out["tip"] == "A · Gates"


# --- ui-3 and ui-6: the notebook's editor -----------------------------------------------------------------------------

NB_CODE = _between(JS, '  const NB = { day: ', '  function initTeam() {')
NB_SETUP = """
const h = new Function("document", "Node", %s + "\\nreturn h;")(document, Node);
const X = { id: "e1", title: "Cooldown", aim: "", body: "Base temperature 12 mK.", status: "draft", signs: [], version: 1,
            account: "bo", at: "2026-12-21T09:00:00" };
const day = (entries) => ({ entries, record: [], reports: [], days: [], me: "ann" });
const calls = [], toasts = [], asked = [];
let answer = { yes: true }, reply = () => day([Object.assign({}, X)]);
const api = (path, opts) => { calls.push([path, opts && opts.body]); return Promise.resolve(reply(path, opts)); };
const askYes = async (text) => { asked.push(text); return answer.yes; };
ids["nb-date"] = document.body.appendChild(document.createElement("input"));
""" % json.dumps(H) + _scope(NB_CODE, {"$": "$", "h": "h", "api": "api", "toast": "(t) => toasts.push(t)", "md": "(s) => s",
                                       "reportFiles": "() => null", "readEvents": "null", "token": '"key"', "S": "{}",
                                       "askYes": "askYes", "openAnalysis": "null", "fetchDownload": "null"},
                             ["NB", "loadNotebook", "drawNotebook", "nbStep", "initNotebook"]) + """
k.initNotebook();
const fields = () => $("nb-body").querySelectorAll("input, textarea");
const typed = () => fields().map((f) => f.value);
const type = (values) => fields().forEach((f, i) => { f.value = values[i]; f.dispatch("input"); });
"""


@needs_node
def test_ui3_what_is_typed_in_an_entry_outlives_draft_sign_and_another_day(tmp_path):
    """The editor was built again from the stored entry on every redraw: a Draft's steps, its end, a Sign on another
    entry and the day arrows wiped the title and text being written, and took the focus to the title each time."""
    out = _node(tmp_path, NB_SETUP + """
const seen = {};
await k.loadNotebook("2026-12-21");
$("nb-new").click();   // a new entry
await tick();
type(["Gate sweep on D4", "To see the leak", "Leak stayed under 1 nA up to 8 V."]);
const words = fields()[2];
words.focus();
k.NB.drafting = "Reading the day…"; k.drawNotebook();   // Draft pressed, and each of its steps
seen.draft = typed(); seen.focus = document.activeElement === words;
await k.loadNotebook("2026-12-21");   // its end, or a Sign on another entry
seen.reload = typed(); seen.focusAfter = document.activeElement === words;
reply = () => day([]);
$("nb-prev").click(); await tick();   // another day: the entry being written stays with the page
seen.otherDay = typed();
// an entry being changed: kept across a reload as well, and a Cancel leaves the entry as it was kept
k.NB.edit = null; k.NB.drafting = null; reply = () => day([Object.assign({}, X)]);
await k.loadNotebook("2026-12-21");
byText($("nb-body"), "button", "Edit").click(); await tick();
seen.opened = typed();
type(["Cooldown", "", "Base temperature 9 mK after the fix."]);
await k.loadNotebook("2026-12-21");
seen.changed = typed();
byText($("nb-body"), "button", "Cancel").click();
seen.cancelled = $("nb-body").textContent.includes("Base temperature 12 mK.");
byText($("nb-body"), "button", "Edit").click(); await tick();
seen.again = typed();
console.log(JSON.stringify(seen));
""")
    words = ["Gate sweep on D4", "To see the leak", "Leak stayed under 1 nA up to 8 V."]
    assert out["draft"] == out["reload"] == out["otherDay"] == words, out
    assert out["focus"] and out["focusAfter"]   # the person goes on typing where they were
    assert out["opened"] == ["Cooldown", "", "Base temperature 12 mK."]
    assert out["changed"] == ["Cooldown", "", "Base temperature 9 mK after the fix."]
    assert out["cancelled"] and out["again"] == out["opened"]   # a Cancel's words are gone, and only from the editor


@needs_node
def test_ui3_new_or_another_edit_asks_before_what_is_typed_goes(tmp_path):
    out = _node(tmp_path, NB_SETUP + """
const seen = {};
await k.loadNotebook("2026-12-21");
$("nb-new").click(); await tick();
$("nb-new").click(); await tick();   // nothing typed yet: no question
seen.askedEmpty = asked.length;
type(["Gate sweep", "", "Leak under 1 nA."]);
answer.yes = false;
await Promise.all($("nb-new").click()); await tick();   // New again: kept, as the person said
await Promise.all(byText($("nb-body"), "button", "Edit").click()); await tick();
seen.kept = typed(); seen.asked = asked.length;
answer.yes = true;
await Promise.all($("nb-new").click()); await tick();
seen.fresh = typed();
console.log(JSON.stringify(seen));
""")
    assert out["askedEmpty"] == 0
    assert out["kept"] == ["Gate sweep", "", "Leak under 1 nA."] and out["asked"] == 2
    assert out["fresh"] == ["", "", ""]


@needs_node
def test_ui6_a_double_click_on_save_keeps_one_entry(tmp_path):
    """Notebook entries can't be deleted: a second press while the first Save was on its way kept the entry twice."""
    out = _node(tmp_path, NB_SETUP + """
const seen = {};
await k.loadNotebook("2026-12-21");
$("nb-new").click(); await tick();
type(["Gate sweep", "", "Leak under 1 nA."]);
let release;
reply = (path) => (path === "/api/notebook" ? new Promise((r) => { release = r; }) : day([Object.assign({}, X)]));
const save = byText($("nb-body"), "button", "Save");
save.click(); save.click();
seen.posts = calls.filter(([p]) => p === "/api/notebook").length;
// refused: the button again, to try once more
reply = (path) => { if (path === "/api/notebook") return Promise.reject(new Error("The notebook is busy")); return day([]); };
release({ ok: true }); await tick();
k.NB.edit = {}; k.drawNotebook();
type(["Second", "", "Text."]);
const again = byText($("nb-body"), "button", "Save");
again.click(); await tick();
seen.toasts = toasts; seen.enabled = !again.disabled;
console.log(JSON.stringify(seen));
""")
    assert out["posts"] == 1, out
    assert out["toasts"] == ["The notebook is busy"] and out["enabled"]


# --- ui-4 and ui-5: the approval page (MCP mode) ----------------------------------------------------------------------

UI_SCRIPT = _between(UI, '"use strict";', "// a change of the mode:")
UI_SETUP = """
const window = {}, location = { hash: "#key" };
let fetched = [], reply = null;
const fetch = (path, opts) => { fetched.push([path, opts.body]); return reply(path, opts); };
const respond = (status, data) => Promise.resolve({ ok: status < 300, status, json: async () => data });
""" + _scope(UI_SCRIPT, {n: n for n in ("document", "window", "location", "fetch", "Node")},
             ["api", "answer", "renderPending", "render", "refresh"])


@needs_node
def test_ui4_an_old_access_key_is_named_not_an_unreachable_server(tmp_path):
    """The approval server makes a new key each time it starts; a tab left open from before said the server was
    not reachable, although it answered on the same port: the 401's message was the server's, never "401"."""
    out = _node(tmp_path, UI_SETUP + """
reply = () => respond(401, { error: "missing or wrong access key" });
await k.refresh();
const old = $("conntext").textContent;
reply = () => Promise.reject(new TypeError("Failed to fetch"));
await k.refresh();
console.log(JSON.stringify({ old, gone: $("conntext").textContent }));
""")
    assert "access key" in out["old"] and "link" in out["old"] and "not reachable" not in out["old"], out
    assert out["gone"] == "server not reachable"


@needs_node
def test_ui5_the_approval_cards_stay_across_polls_and_a_failed_answer_is_said(tmp_path):
    """renderPending built every card again each second for its countdown: a focused Approve lost its focus, a press
    across a poll landed on a removed button, an answer on its way had its buttons back; and a failed answer said
    nothing. The Activity list, redrawn each second too, lost a selection in it."""
    out = _node(tmp_path, UI_SETUP + """
const seen = {};
const r1 = { id: "r1", title: "REAL HARDWARE: gate to 2 V", items: ["gate 0 → 2 V"], seconds_left: 60 };
const state = (left) => ({ lab: "Lab", simulated: false, busy: "", pending: [Object.assign({}, r1, { seconds_left: left })],
                           history: [], status: {}, events: ["09:00 run started"], approval_mode: "ask" });
let left = 60;
reply = (path) => (path === "/api/state" ? respond(200, state(left)) : respond(200, { ok: true }));
await k.refresh();
const ok = byText($("pending"), "button", "Approve"), line = $("events").children[0];
ok.focus();
left = 59; await k.refresh();
seen.same = byText($("pending"), "button", "Approve") === ok && ok.isConnected;
seen.focus = document.activeElement === ok;
seen.countdown = $("pending").textContent.includes("declines itself in 59 s");
seen.activity = $("events").children[0] === line;
// an answer on its way: its buttons stay off through the polls
let release;
reply = (path) => (path === "/api/state" ? respond(200, state(left)) : new Promise((r) => { release = r; }));
ok.click();
left = 58; await k.refresh();
seen.offWhileOnItsWay = ok.disabled;
// it didn't reach Kelvin: said, and the buttons back to try again
release({ ok: false, status: 500, json: async () => ({ error: "internal error" }) }); await tick();
seen.said = $("said").textContent; seen.back = !ok.disabled;
// already answered or declined by itself (409): nothing to say
reply = (path) => (path === "/api/state" ? respond(200, state(left)) : respond(409, { ok: false }));
await Promise.all(ok.click()); await tick();
seen.said409 = $("said").textContent;
// answered: its card goes
reply = (path) => (path === "/api/state" ? respond(200, Object.assign(state(left), { pending: [] })) : respond(200, { ok: true }));
await k.refresh();
seen.gone = !ok.isConnected && $("pending").textContent === "Nothing to approve.";
console.log(JSON.stringify(seen));
""")
    assert out["same"] and out["focus"] and out["countdown"] and out["activity"], out
    assert out["offWhileOnItsWay"], out
    assert "didn't reach Kelvin" in out["said"] and "internal error" in out["said"] and out["back"], out
    assert out["said409"] == "" and out["gone"], out


# --- ui-7: the run table ----------------------------------------------------------------------------------------------

@needs_node
def test_ui7_the_run_table_says_what_it_shows_and_a_running_run_its_newest_rows(tmp_path):
    code = _between(JS, "  function runTable(data", "\n  // the files Kelvin keeps in a run's folder")
    out = _node(tmp_path, """
const h = new Function("document", "Node", %s + "\\nreturn h;")(document, Node);
""" % json.dumps(H) + _scope(code, {"h": "h"}, ["runTable"]) + """
const rows = Array.from({ length: 2000 }, (_, i) => ({ V: i, I: i * 1e-9 }));
rows[0].I = null;   // NaN, as run_data sends it
delete rows[1].I;   // not read in that row
const data = { axes: [{ key: "V", unit: "V" }], scalars: [{ key: "I", unit: "A" }], rows };
const cells = (t) => t.querySelectorAll("tr").slice(1).map((r) => r.children.map((c) => c.textContent));
const kept = k.runTable(data), live = k.runTable(data, true);
const small = k.runTable({ axes: data.axes, scalars: data.scalars, rows: rows.slice(2, 5) });
console.log(JSON.stringify({ kept: cells(kept), keptSays: kept.querySelectorAll("caption").map((c) => c.textContent),
  live: cells(live), liveSays: live.querySelectorAll("caption").map((c) => c.textContent),
  smallSays: small.querySelectorAll("caption").length }));
""")
    assert len(out["kept"]) == len(out["live"]) == 500
    assert out["kept"][0] == ["0", "—"] and out["kept"][1] == ["1", "—"], out["kept"][:2]   # never "null", "undefined"
    assert out["keptSays"] == ["The first 500 of 2000 rows"]
    assert out["live"][-1][0] == "1999" and out["live"][0][0] == "1500"   # while it measures: the newest, last
    assert out["liveSays"] == ["The last 500 of 2000 rows"]
    assert out["smallSays"] == 0   # all of it: nothing to say
    # the run's view asks for the newest rows while it measures
    assert "runTable(runViewData(tab), !tab.final)" in JS and "runTable(runViewData(tab), true)" in JS


# --- ui-8: links in the markdown --------------------------------------------------------------------------------------

@needs_node
def test_ui8_a_links_url_and_target_are_no_text_for_the_emphasis(tmp_path):
    code = (_between(JS, "  const esc = (s) =>", "  function store(")
            + _between(JS, "  function inline(s) {", "  // --------------------------------------------------------------"
                                                            "---- numbers and units"))
    out = _node(tmp_path, _scope(code, {}, ["md"]) + """
console.log(JSON.stringify([
  k.md("[data](https://host/runs/_raw_/v.csv)"),
  k.md("Set it as in [the docs](https://example.com) and leave foo_ alone."),
  k.md("**bold**, *it* and _it_: [**b**](https://x.y/a*b*c) or *see [there](https://x.y)*"),
  k.md("`a_b_c` and [x](https://h/_y_?a=1&b=2)"),
]));
""")
    assert out[0] == '<p><a href="https://host/runs/_raw_/v.csv" target="_blank" rel="noopener noreferrer">data</a></p>'
    assert out[1] == ('<p>Set it as in <a href="https://example.com" target="_blank" rel="noopener noreferrer">the docs</a>'
                      ' and leave foo_ alone.</p>')
    assert out[2] == ('<p><strong>bold</strong>, <em>it</em> and <em>it</em>: <a href="https://x.y/a*b*c" target="_blank"'
                      ' rel="noopener noreferrer"><strong>b</strong></a> or <em>see <a href="https://x.y" target="_blank"'
                      ' rel="noopener noreferrer">there</a></em></p>')
    assert out[3] == ('<p><code>a_b_c</code> and <a href="https://h/_y_?a=1&amp;b=2" target="_blank"'
                      ' rel="noopener noreferrer">x</a></p>')
