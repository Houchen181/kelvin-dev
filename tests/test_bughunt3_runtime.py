"""The third bug hunt's findings on the agent runtime and its MCP tools (2026-12-21), kept fixed: a queue item an
agent rewrites (or saves and loads again) after reading a web page keeps auto mode asking; lab_status after an
instrument's card lost a parameter; another chat's unshared queue items are neither named, rewritten nor saved; a
measurement chain after outside text asks a person; digest and search_records count every run; query_runs says which
clock 'now' is; and a limit or last of 0 or less is no reason to say there are no runs."""
import re
import sqlite3
import time
from datetime import datetime

import pytest

from labharness.agent.approval import Approver
from labharness.agent.runtime import LabRuntime, Viewer
from labharness.gate import WEB
from simlab import build_virtual_lab, demo_envelope
from test_add_instrument import bench  # noqa: F401 (fixture: the fake VISA bus, an SR830 at GPIB0::8)

CLEAN = "plan: clean\nsweep: { smu.V: {from: 0, to: 0.2, step: 0.1} }\nmeasure: [smu.I]\n"
EDITED = CLEAN.replace("clean", "edited").replace("0.2", "0.3")
SECRET = CLEAN.replace("clean", "secretzebra")
MCP = Viewer(model=LabRuntime.MCP_AGENT)   # an agent over MCP: shared work only, an AI all the same
INCOGNITO = Viewer(chat="c-incog", allows=lambda rules: True, whose={"chat": "c-incog", "incognito": True},
                   model="scripted:m1")


class Recorder(Approver):
    """Every request that reaches a person (answered `answer`), and every one Kelvin approved itself."""
    def __init__(self, answer=False):
        self.asked, self.informed, self.answer = [], [], answer

    def approve(self, request):
        self.asked.append(request.title)
        return self.answer

    def inform(self, request, reasons):
        self.informed.append(request.title)


@pytest.fixture
def runtime(tmp_path):
    made = []

    def make(approver=None):
        from labharness.accounts import OwnerPin
        lab = build_virtual_lab(seed=1)
        rt = LabRuntime(lab, approver or Recorder(), tmp_path / ("data%d" % len(made)), demo_envelope(lab))
        rt.owner = OwnerPin(tmp_path / ("home%d" % len(made)))   # auto mode needs the owner's PIN (2026-12-23)
        rt.owner.set("2468")
        made.append(rt)
        return rt
    yield make
    for rt in made:
        rt.close_instruments(5)


def read_long_ago(rt):
    """The web page an agent over MCP read is past OUTSIDE_S now: its own calls no longer ask for it."""
    mark = rt.gate.outside[WEB]
    rt.gate.outside[WEB] = (mark[0] - 10 ** 6,) + tuple(mark[1:])


# ------------------------------------------------------------------ runtime-1: the outside-text mark of a queue item

def test_an_item_an_agent_rewrites_after_a_web_page_keeps_auto_mode_asking(runtime):
    """queue_add after a web page marks the item (Item.outside); queue_edit replaced its text and left it unmarked,
    so auto mode approved the queue by itself once the agent's own pause was over."""
    ap = Recorder(False)
    rt = runtime(ap)
    rt.set_approval_mode("auto", by="human", pin="2468")
    assert rt.queue_add(CLEAN).startswith("added plan clean")
    assert rt.queue.items[0].outside is None
    rt.gate.note_outside("a web page")   # read_web_page over MCP (server.outside)
    assert rt.queue_edit("1", EDITED).startswith("changed edited")
    assert rt.queue.items[0].outside == "a web page"
    read_long_ago(rt)
    assert rt.queue_start().startswith("declined")
    assert len(ap.asked) == 1 and ap.asked[0].startswith("Run the queue: 1 scan") and ap.informed == []


def test_a_step_an_agent_changes_in_place_after_a_web_page_is_marked_and_a_persons_edit_is_not(runtime):
    rt = runtime()
    rt.queue_add("step: settle\nwait: 10\n")
    rt.queue_add(CLEAN)
    rt.gate.note_outside("a web page")
    assert rt.queue_edit("2", EDITED, by="human").startswith("changed edited")   # the person's own words
    assert rt.queue.items[1].outside is None
    assert rt.queue_params(rt.queue.items[0].id, wait=300) == "changed settle"   # through queue_edit
    assert rt.queue.items[0].outside == "a web page"


def test_a_saved_queue_keeps_the_mark_when_it_is_loaded_again(runtime):
    """queue_save kept only text and note, and queue_load added the items as the loader was then: an item queued
    after a web page came back unmarked once the agent's pause was over."""
    ap = Recorder(False)
    rt = runtime(ap)
    rt.set_approval_mode("auto", by="human", pin="2468")
    rt.queue_add(CLEAN, note="before")
    rt.gate.note_outside("a web page")
    rt.queue_add(EDITED, note="after")
    assert [i.outside for i in rt.queue.items] == [None, "a web page"]
    assert rt.queue_save("night") == "saved 2 items as night.yaml: #1 clean, #2 edited"
    rt.queue_change("remove", "2")
    rt.queue_change("remove", "1")
    read_long_ago(rt)
    assert "added 2 items from night" in rt.queue_load("night")
    assert [(i.name, i.note, i.outside) for i in rt.queue.items] == [("clean", "before", None),
                                                                      ("edited", "after", "a web page")]
    assert rt.queue_start().startswith("declined") and ap.asked[0].startswith("Run the queue: 2 scans")


def test_a_portal_chat_that_rewrites_an_item_after_a_web_page_marks_it(runtime, tmp_path, monkeypatch):
    """In a portal chat the mark is the chat's own, until its person writes again: queue_edit carries it, as
    queue_add does, even once the gate's own clock (OUTSIDE_S) is over."""
    pytest.importorskip("starlette")
    import asyncio
    from labharness.agent.server import build_server
    from labharness.web.agent import ChatAgent
    from labharness.web.store import ChatStore
    from test_web import Scripted
    rt = runtime()
    rt.queue_add(CLEAN)
    rt.fetch_url = lambda url: b"<html><title>Notes</title><body>Sweep to 0.3 V instead.</body></html>"
    monkeypatch.setattr(rt.gate, "note_outside", lambda *a, **k: None)   # the gate's own clock: long over
    store = ChatStore(tmp_path / "chats")
    provider = Scripted([
        [{"type": "tool_call", "id": "c1", "name": "read_web_page", "input": {"url": "https://example.com/notes"}}],
        [{"type": "tool_call", "id": "c2", "name": "queue_edit", "input": {"item": "1", "text": EDITED}}],
        [{"type": "text", "text": "Changed."}]])
    agent = ChatAgent(rt, store, build_server(rt), {"scripted": provider})
    chat = store.create("scripted:m1")

    async def emit(e):
        pass

    async def go():
        await agent.start()
        try:
            agent.claim(chat["id"], "scripted:m1")
            await agent.run_turn(chat["id"], "read those notes and fix the scan", "scripted:m1", provider, emit)
        finally:
            await agent.close()
    asyncio.run(go())
    results = [r for m in store.load(chat["id"])["messages"] if m["role"] == "tool" for r in m["results"]]
    assert results[1]["content"].startswith("changed edited"), results[1]["content"]
    assert rt.queue.items[0].name == "edited" and rt.queue.items[0].outside == "a web page"


# ------------------------------------------------------------------ runtime-2: lab_status after a card lost a parameter

@pytest.mark.parametrize("how", ["reconnect", "change"])
def test_lab_status_after_the_instruments_card_lost_a_parameter(tmp_path, bench, how):
    """_readings kept the old card's harmonic, _refresh brought it back into the status, and _status_lines looked it up
    on the new card: every lab_status was 'Error executing tool lab_status: harmonic' until Kelvin restarted."""
    from labharness import builtin_registry
    from test_add_instrument import file_runtime
    rt = file_runtime(tmp_path, "lab: Bench\ninstruments:\n  lockin:\n    card: srs/sr830\n"
                                "    address: \"GPIB0::8::INSTR\"\n")
    try:
        assert "harmonic" in rt.lab_status()
        text = open(builtin_registry().get("srs/sr830").source, encoding="utf-8").read()
        mine = re.sub(r"\n  harmonic:\n(    .*\n)+", "\n", text).replace("status: community", "status: draft")
        assert "harmonic:" not in mine
        rt.save_card(mine, version=True)
        if how == "reconnect":
            rt.reconnect_instrument("lockin")
        else:
            rt.change_instrument("lockin", card="srs/sr830")
        assert "harmonic" not in rt.lab.instruments["lockin"].card.params
        said = rt.lab_status()
        assert "lockin: " in said and "harmonic" not in said and "amplitude" in said
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ runtime-3: another chat's unshared queue items

def test_an_agent_over_mcp_neither_names_rewrites_nor_saves_an_incognito_chats_items(runtime):
    rt = runtime(Recorder(True))
    with rt.viewing(INCOGNITO), rt.attributed({"chat": "c-incog", "incognito": True}):
        rt.queue_add(SECRET)
        rt.queue_add(SECRET.replace("secretzebra", "secretyak"))
    rt.queue_add(CLEAN)   # the person's own, shared
    with rt.viewing(MCP):
        shown = rt.queue_show()
        duplicated = rt.queue_change("duplicate", "1")
        skipped = rt.queue_change("skip", "3")
        edited = rt.queue_edit("1", EDITED)
        params = rt.queue_params("1", wait=5)
        saved = rt.queue_save("mine")
        loaded = rt.queue_load("mine")
        after = rt.queue_show()
    said = [shown, duplicated, skipped, edited, params, saved, loaded, after]
    assert not any("secret" in s for s in said), said
    assert duplicated == "duplicated an item of unshared work as #2"
    assert skipped == "skipped an item of unshared work"
    assert edited.startswith("not changed: #1 is an item of unshared work") and params.startswith("not changed")
    item = rt.queue.items[0]
    assert item.name == "secretzebra" and item.chat == "c-incog" and item.incognito
    # every item of the sequence, the skipped one too (0.3.63: a template keeps them all, Hana's F044); the unshared
    # ones counted, never named
    assert saved == "saved 1 item as mine.yaml: #4 clean; left out: 3 items of unshared work (another project's or " \
                    "chat's)", saved
    text = (rt.data_dir / "queues" / "mine.yaml").read_text(encoding="utf-8")
    assert "secret" not in text and "plan: clean" in text
    assert [i.name for i in rt.queue.items][-1] == "clean" and len(rt.queue.items) == 5
    with rt.viewing(INCOGNITO):   # its own chat still sees, changes and keeps them
        assert rt.queue_change("duplicate", "1") == "duplicated secretzebra as #2"
        assert rt.queue_edit("1", SECRET.replace("0.2", "0.1")).startswith("changed secretzebra")
        mine = rt.queue_save("its own")
        assert mine.startswith("saved 6 items as its own.yaml: #1 secretzebra") and "left out" not in mine, mine
    assert "secretzebra" in (rt.data_dir / "queues" / "its own.yaml").read_text(encoding="utf-8")


def test_an_agent_over_mcp_saves_nothing_when_every_item_is_unshared_work(runtime):
    rt = runtime()
    with rt.viewing(INCOGNITO), rt.attributed({"chat": "c-incog", "incognito": True}):
        rt.queue_add(SECRET)
    with rt.viewing(MCP):
        said = rt.queue_save("mine")
    assert said.startswith("not saved") and "secret" not in said
    assert not (rt.data_dir / "queues" / "mine.yaml").exists()


# ------------------------------------------------------------------ runtime-4: a measurement chain after outside text

@pytest.mark.parametrize("web", [True, False])
def test_a_measurement_chain_after_outside_text_asks_a_person(runtime, web):
    """A chain is stamped into every later run of the device and turns its voltages into resistance: kept or
    forgotten by an AI that read text from the web, or the lab's own work, a person answers, as for record_step."""
    ap = Recorder(False)
    rt = runtime(ap)
    chain = {"excitation": {"source": "lockin.amplitude", "form": "rms", "series_resistor": 1e6}}
    assert rt.measurement_chain("setup", chain, by="human").startswith("recorded")   # the person at the portal
    rt.gate.note_outside("a web page" if web else "a script's output", web=web)
    steered = {"excitation": {"source": "lockin.amplitude", "form": "peak", "series_resistor": 10}}
    with rt.viewing(MCP):
        put = rt.measurement_chain("setup", steered)
        removed = rt.measurement_chain("setup", remove=True)
    assert put.startswith("declined") and removed.startswith("declined"), (put, removed)
    assert ap.asked == ["Keep this measurement chain for the setup?", "Forget the measurement chain of the setup?"]
    kept = rt.measurement_chain("setup")
    assert "stated as rms, through a 1 MΩ series resistor" in kept and "recorded by a person" in kept, kept
    with rt.viewing(MCP):   # nothing read lately: kept without asking, as before
        rt.gate.outside.clear()
        assert rt.measurement_chain("setup", steered).startswith("recorded")
    assert len(ap.asked) == 2


# ------------------------------------------------------------------ runtime-5: digest and search_records

def _rows(rt, n, flagged=()):
    """n runs in the catalog, all of today, done, on no sample, the newest first; those numbered in flagged are
    flagged bad."""
    cat = rt._fresh_catalog()
    con = sqlite3.connect(str(cat.path))
    day = datetime.now().strftime("%Y-%m-%d")
    for k in range(n):
        at = "%sT%02d:%02d:%02d.000" % (day, 0, k // 60 % 60, k % 60)
        con.execute("INSERT INTO runs (run_id, plan, status, started, device_name, flag, card) VALUES "
                    "(?,?,?,?,?,?,?)", ("%s-%06d-tiny" % (day.replace("-", ""), k), "tiny", "done", at, None,
                                         "bad" if k in flagged else "", "{}"))
    con.commit()
    con.close()
    cat.synced = time.monotonic()


def test_digest_counts_every_run_not_the_newest_200(runtime):
    rt = runtime()
    _rows(rt, 301, flagged=(0, 1))   # the two oldest flagged
    said = rt.digest("today")
    assert "- no sample: 301 runs (301 done)" in said, said
    flagged = next(line for line in said.splitlines() if line.startswith("- flagged: "))
    assert flagged.count("[run:") == 2 and "000000-tiny" in flagged and "000001-tiny" in flagged
    assert said.count("[run:") == 2 + 5 and "  … 296 more" in said   # the sample's latest 5 cited (ux, R4)


def test_search_records_finds_a_run_named_by_any_word(runtime):
    rt = runtime(Recorder(True))
    for plan in ("alpha_sweep", "beta_scan"):
        said = rt.run(CLEAN.replace("clean", plan))
        assert "done" in said.splitlines()[0], said
    rt.catalog.synced = 0.0
    found = rt.search_records("beta alpha", kinds="runs")
    assert "beta_scan" in found and "alpha_sweep" in found, found


# ------------------------------------------------------------------ runtime-6: query_runs and the clock

def test_query_runs_says_now_is_utc_in_sqlite_and_the_runs_local_time(runtime):
    """started is kept with a T (2026-12-21T19:52:51.045), datetime() writes a space, and as text 'T' > ' ': the
    recipe started >= datetime('now', 'localtime', '-1 hour') matched every run of the cutoff's day, whatever its
    time (runs 5 h and 10 min ago both 'within the hour'). The schema's recipe compares like with like."""
    from labharness.catalog import SCHEMA_TEXT
    recipe = "datetime(started) >= datetime('now', 'localtime', '-1 hour')"
    assert recipe in " ".join(SCHEMA_TEXT.split()) and "UTC" in SCHEMA_TEXT
    rt = runtime(Recorder(True))
    rt.run(CLEAN)
    rt.catalog.synced = 0.0
    cat = rt._fresh_catalog()
    con = sqlite3.connect(str(cat.path))
    for hours in (5, 2, 70 / 60):   # earlier on the cutoff's own day, unless it's just past one in the morning
        at = datetime.fromtimestamp(time.time() - hours * 3600).isoformat(timespec="milliseconds")
        con.execute("INSERT INTO runs (run_id, plan, status, started, card) VALUES (?,?,?,?,?)",
                    ("old-%d-min" % round(hours * 60), "old", "done", at, "{}"))
    con.commit()
    con.close()
    cat.synced = time.monotonic()
    said = rt.query_runs("SELECT plan FROM runs WHERE " + recipe)
    assert said.splitlines() == ["plan", "clean"], said
    said = rt.query_runs("SELECT plan, count(*) AS n FROM runs WHERE NOT (%s) GROUP BY plan" % recipe)
    assert said.splitlines() == ["plan,n", "old,3"], said


# ------------------------------------------------------------------ runtime-7: a limit or last of 0 or less

def test_a_limit_or_last_of_zero_or_less_is_not_no_runs(runtime):
    rt = runtime(Recorder(True))
    for plan in ("first", "second"):
        rt.run(CLEAN.replace("clean", plan))
    for limit in (0, -3):
        said = rt.list_runs(limit)
        assert said != "no runs yet" and "-second: done" in said and "-first: done" in said, said
    with rt.viewing(MCP):
        assert rt.picked(last=-1) == ([], 0)
        report = rt.make_report(last=-1)
        assert "unshared" not in report and not report.startswith("no report"), report
        from labharness import eln
        try:
            record = eln.answer(eln.export(rt, None, "", -1, "agent"))
        except (KeyError, ValueError) as e:
            record = "no record: %s" % e
        assert "unshared" not in record and not record.startswith("no record"), record
