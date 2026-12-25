"""Records III (0.3.64): who measured, who imported, who approved and how, said truly in every record.

Round 5's people read a declined queue card in the reports of later runs that asked nothing (Jordan), "Operator: import"
or the importer as the operator of another lab's data (Ngozi), nothing of auto mode in an auto-mode run's provenance
(Prof. Adeyemi), and a notebook check that flagged Kelvin's own "(a ± b)eN unit" and passed an exponent on a field's
set point (Mei, Prof. Haines, Wei). One rule decides each fact (provenance.run_cards and operator_of/importer_of,
gate.answer_said with the card's own auto record, numbercheck's units, approval.ai_text); these tests check it the way
the class showed up, a matrix first, then each persona's journey."""
import json
import re
import zipfile
from pathlib import Path

import pytest

from test_r5_records import GATE, PIN, answering, lab_runtime, run_id

# a plan that asks nobody: its sweep is a setting, its reading a thermometer's
FRIDGE = "plan: fridge_check\nsweep: {lockin.frequency: {values: [10, 20]}}\nmeasure: [tc.T_sample]\n"


def started_runs(rt):
    """The runs the record says started, oldest first (a queue's reply names none)."""
    return [e["run"] for e in rt.gate.log.events() if e.get("type") == "run_start"]


def queued(rt, text, by="human (portal)"):
    """A Run of this plan through the queue, as the portal's Run is, waited for; the run it started, or None."""
    before = len(started_runs(rt))
    try:
        rt.queue_run_now([text], by=by)
    except ValueError:
        return None
    if rt._queue_thread is not None:
        rt._queue_thread.join(60)
    now = started_runs(rt)
    return now[-1] if len(now) > before else None


def eln_text(rt, run):
    from labharness import eln
    return Path(eln.export(rt, runs=[run])["path"]).read_text(encoding="utf-8")


# ------------------------------------------------------------------ class 1: who measured, who imported, who submitted

def write_log(path, n=12):
    """Another lab's warm-up log: no operator in it, as the importers never read one."""
    rows = ["timestamp,sample_temp,resistance"] + ["2019-03-04 23:%02d:00,%.3f,%.4f" % (30 + i, 2 + 3 * i,
                                                                                     12.8 + 0.0043 * (2 + 3 * i) ** 2)
                                                   for i in range(n)]
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("who", ["Ngozi Okafor", None])
@pytest.mark.parametrize("how", ["tool", "attached"])
def test_an_import_names_nobody_as_its_operator_and_its_importer_as_importer(tmp_path, who, how):
    """The class (Ngozi W042, F233, Q171): an imported run was measured by someone Kelvin never saw. Every record
    (run_provenance, the reports, the ELN, the crate) says its operator is not recorded and names who imported it, how
    and when; the ELN also gives its file with its SHA-256. Hers read "| Operator | import |", then the importer as
    Operator."""
    pytest.importorskip("numpy")
    from labharness import crate
    from labharness.provenance import IMPORTED_OPERATOR
    rt = lab_runtime(tmp_path, user=who)
    try:
        log = write_log(tmp_path / "usLab_S7_warmup_log.csv")
        if how == "tool":
            out = rt.import_data(str(log), name="S7_warmup_log_US_lab")
        else:
            out = rt.import_attached(log, log.name, {}, by="human")["text"]
        run = re.search(r" as run (\S+): ", out).group(1)
        importer = {("tool", "Ngozi Okafor"): "Kelvin's AI for Ngozi Okafor", ("tool", None): "Kelvin's AI",
                    ("attached", "Ngozi Okafor"): "Ngozi Okafor", ("attached", None): "a person"}[(how, who)]
        text = rt.run_provenance(run)
        assert "operator %s; imported by %s, 20" % (IMPORTED_OPERATOR, importer) in text, text
        part = rt._collector().run(run, rt._seen_log())
        assert part.operator == IMPORTED_OPERATOR and part.submitted == ""
        assert part.importer.startswith(importer + ", 20"), part.importer
        assert part.people() == "measured elsewhere, imported by %s" % importer
        eln = eln_text(rt, run)
        assert "| Operator | %s |" % IMPORTED_OPERATOR in eln and "| Imported by | %s, 20" % importer in eln, eln
        assert "| Operator | import |" not in eln and "| Submitted by |" not in eln
        sha = rt._run_meta(run)["sources"][0]["sha256"]
        assert "from usLab_S7_warmup_log.csv: SHA-256 %s" % sha in eln, eln   # the whole hash, as provenance has it
        with zipfile.ZipFile(crate.build(rt, runs=[run])["path"]) as z:
            graph = json.loads(z.read("ro-crate-metadata.json"))["@graph"]
        action = next(g for g in graph if g.get("@id") == "#run-%s" % run)
        assert "agent" not in action and "imported by %s" % importer in action["description"], action
        from labharness.export import Table   # the Excel export's run sheet: no raw "import" either
        sheet = dict(Table(rt._run_dir(run)).meta_lines())
        assert sheet["operator"] == IMPORTED_OPERATOR and sheet["imported by"].startswith(importer), sheet
        assert "import" not in [str(v) for v in sheet.values()]
    finally:
        rt.close_instruments(5)


def test_the_people_rule_in_words():
    """operator_of, importer_of: the rule's table, an older import's (no imported_by) read from its record."""
    from labharness.provenance import COMPUTED_OPERATOR, IMPORTED_OPERATOR, importer_of, operator_of
    imported = {"run_id": "r1", "operator": "import", "user": "Ngozi", "imported": ["a.csv"],
                "imported_at": "2026-12-24T02:58:46.000"}
    assert operator_of(imported) == (IMPORTED_OPERATOR, "")
    assert importer_of(imported) == "Ngozi, 2026-12-24 02:58:46"
    assert importer_of(imported, [{"type": "run_imported", "run": "r1", "by": "agent", "account": "Ngozi"}]) == \
        "Kelvin's AI for Ngozi, 2026-12-24 02:58:46"
    assert importer_of(dict(imported, imported_by="agent", user=None)) == "Kelvin's AI, 2026-12-24 02:58:46"
    computed = dict(imported, computed={"by": "fit_run"}, imported_by="human")
    assert operator_of(computed) == (COMPUTED_OPERATOR, "")
    assert importer_of({"operator": "agent", "user": "Ada"}) == ""   # a run Kelvin measured has no importer
    assert operator_of({"operator": "agent", "user": "Ada"}) == ("Ada", "Kelvin's AI")


# ------------------------------------------------------------------ class 3: the approval mode, auto mode's decisions

WIDE = GATE.replace("gate_sweep", "gate_sweep_wide").replace("to: 1, step: 0.5", "to: 8, step: 4")   # past ±5 V


@pytest.mark.parametrize("covered", [True, False])
def test_every_record_of_an_auto_mode_run_says_auto_mode_and_who_turned_it_on(tmp_path, covered):
    """The class (Prof. Adeyemi F090, Q061, F105, Q075): a run approved while auto mode was on says so in every record
    of it (run_provenance, the ELN, its report's approvals, Activity, the digest): auto mode's own yes with who turned
    auto mode on, or the person's yes with why auto mode left it to them; and the run's record keeps the approval mode
    as it began and the dry run before it. Hers listed only 'approved by Prof. Adeyemi (portal) ...; it allowed ...'
    beside a card that had said 'Auto mode does not cover this run: smu.V 33% > 25%'."""
    from labharness.agent.approval import WebApprover
    rt = lab_runtime(tmp_path, WebApprover(timeout=20), user="Prof. Adeyemi")
    plan = GATE if covered else WIDE
    try:
        rt.set_approval_mode("auto", "human (portal)", pin=PIN)
        on = re.escape("Prof. Adeyemi (portal) turned it on at ") + r"\d\d:\d\d, with the lab owner's PIN"
        assert re.fullmatch(on, rt.gate.auto_said), rt.gate.auto_said
        assert rt.run(plan, dry_run=True).startswith("REHEARSAL")
        t, done = answering(rt, True, "watch the leakage") if not covered else (None, {})
        said = rt.run(plan)
        if t is not None:
            t.join(10)
            assert done.get("ok"), done
        run = run_id(said)
        [card] = [e for e in rt.gate.log.events() if e.get("type") == "ask"]
        assert card["auto"] == rt.gate.auto_said, card   # kept with the card as it was decided
        if covered:
            decision = r"auto-approved \(auto mode \(%s\): .*the dry run finished cleanly\)" % on
        else:
            decision = (r"approved by Prof\. Adeyemi \(portal\) at \d\d:\d\d:\d\d; reason: “watch the leakage”; auto "
                        r"mode was on \(%s\) and did not cover it: smu\.V leaves its auto range" % on)
        text = rt.run_provenance(run)
        assert re.search(decision, text), text
        assert re.search(r"approval mode as it began: auto mode \(%s\); a dry run of this plan at 20\S+ \S+ went "
                         r"through" % on, text), text
        eln = eln_text(rt, run)
        assert re.search(r"\| Approval mode \| auto mode \(%s\); a dry run of this plan at .* went through \|" % on,
                         eln), eln
        assert re.search(decision, eln), eln
        part = rt._collector().run(run, rt._seen_log())
        assert any(re.search(decision, line) for _, line in part.events), part.events
        activity = rt.activity(since="1h", kinds="approvals")
        assert re.search(decision, activity), activity
        digest = rt.digest("1d")
        assert re.search(decision.split(r" \(auto mode \(")[0] if covered else r"auto mode was on \(%s\)" % on,
                         digest), digest
    finally:
        rt.close_instruments(5)


def test_a_run_in_ask_mode_says_so_and_a_card_from_before_auto_mode_reads_as_it_did(tmp_path):
    """The other cells: a run while asking says 'ask' as its approval mode, its card no word of auto mode; a card
    recorded before Kelvin kept auto mode's who (no 'auto' field) reads as before; auto mode turned on outside the
    portal (no who) still says it was on."""
    from labharness.gate import answer_said
    from labharness.provenance import mode_lines
    rt = lab_runtime(tmp_path, user="Prof. Adeyemi")
    try:
        run = run_id(rt.run(GATE))
        text = rt.run_provenance(run)
        assert "approval mode as it began: ask (a person approves every drive increase; auto mode was off)" in text
        assert "auto mode was on" not in text and "a dry run" not in text
    finally:
        rt.close_instruments(5)
    old = {"answer": "auto-approved", "note": "auto mode: smu.V stays in its auto range"}
    assert answer_said(old) == "auto-approved (auto mode: smu.V stays in its auto range)"
    asked = {"answer": "approved", "note": "approved by Ada (portal) at 10:00:00",
             "request": "Run plan x: 3 points\n  - Auto mode does not cover this run: smu.V leaves its auto range"}
    assert answer_said(asked) == "approved by Ada (portal) at 10:00:00; auto mode was on and did not cover it: smu.V " \
                                 "leaves its auto range"
    assert answer_said(dict(asked, request="Run plan x: 3 points", auto="on")) == \
        "approved by Ada (portal) at 10:00:00; auto mode was on"
    assert mode_lines({}) == [] and mode_lines({"approval_mode": {"mode": "auto"}}) == ["auto mode"]
    assert mode_lines({"dry_run": {"at": "2026-12-24T10:03:00", "ok": False, "said": "smu.I tripped"}}) == [
        "a dry run of this plan at 2026-12-24 10:03:00 did not go through: smu.I tripped"]


def test_every_report_of_a_run_says_its_approval_mode_and_its_dry_run(tmp_path):
    """Review of 0.3.64 (Q061: the approval mode and the dry run 'in run_provenance and reports'): only
    run_provenance and the ELN said them; the run's scan report, a runs report's PDF and its slides carried its card
    alone. Each lists them first under its approvals (RunPart.approvals), from the one reading (mode_lines)."""
    pytest.importorskip("numpy")
    pytest.importorskip("h5py")
    from test_r5_reports import flat, pdf_text, pptx_slides, report_of
    rt = lab_runtime(tmp_path, user="Prof. Adeyemi")
    try:
        assert rt.run(GATE, dry_run=True).startswith("REHEARSAL")
        run = run_id(rt.run(GATE))
        said = re.escape("ask (a person approves every drive increase; auto mode was off); a dry run of this plan "
                         "at ") + r"20\S+ \S+ went through"
        part = rt._collector().run(run, rt._seen_log())
        assert part.approvals()[0][0] == "Approval mode" and re.fullmatch(said, part.approvals()[0][1]), \
            part.approvals()
        rt.write_scan_report(run, "both")
        outputs = {"scan.pdf": pdf_text(rt._run_dir(run) / "report.pdf"),
                   "scan.pptx": "\n".join(pptx_slides(rt._run_dir(run) / "report.pptx")),
                   "runs.pdf": pdf_text(report_of(rt, rt.make_report(runs=[run], title="Gate"))),
                   "runs.pptx": "\n".join(pptx_slides(report_of(rt, rt.make_report(runs=[run], title="Gate",
                                                                                      fmt="pptx"), "pptx")))}
        for name, text in outputs.items():
            assert re.search("Approval mode ?" + said, flat(text)), (name, flat(text)[-2500:])
    finally:
        rt.close_instruments(5)


def test_a_scripts_and_a_queues_dry_run_are_kept_with_the_runs_they_rehearsed(tmp_path):
    """Review of 0.3.64 (F090, Q061: 'whether a dry run preceded it'): only a plan's own dry run reached its run's
    record. run_script's dry_run was never kept for its run, and a queue's, keyed on all its items at once, was found
    by none of them; both rehearse first. Each run now finds the dry run of its own work: a script's as it runs (its
    text, action and arguments), each queue item's from the queue's rehearsal."""
    import sys
    from test_ux2_queue import IV_GATE
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "iv_gate.py").write_text(IV_GATE.lstrip(), encoding="utf-8")
    rt = lab_runtime(tmp_path, user="Prof. Adeyemi")
    rt.scripts_folders = lambda: [str(scripts)]
    rt.scripts_python = lambda: sys.executable
    try:
        assert "it ended by itself" in rt.run_script("iv_gate.py", dry_run=True)
        rt.run_script("iv_gate.py")
        script_run = started_runs(rt)[-1]
        text = rt.run_provenance(script_run)
        assert re.search(r"approval mode as it began: ask .*; a dry run of this script at 20\S+ \S+ went through",
                         text), text
        rt.queue_add(GATE)
        rt.queue_add(FRIDGE)
        assert "would take" in rt.queue_start(dry_run=True)
        assert rt.queue_start().startswith("queue started")
        rt._queue_thread.join(60)
        items = started_runs(rt)[-2:]
        assert len(items) == 2 and script_run not in items, items
        for run in items:
            assert re.search(r"a dry run of this plan at 20\S+ \S+ went through", rt.run_provenance(run)), run
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ class 4: a person's reason, kept with their Stop

def test_a_stops_reason_reaches_the_stopped_run_and_every_record(tmp_path):
    """Prof. Adeyemi (Q060): a reason on Decline was kept everywhere, one on Stop nowhere. The Stop's reason (the
    portal's /api/stop and the approval page take one) is kept with it, the stopped run hears it, and Activity, the
    digest, recent_events and the ELN's day record say it."""
    rt = lab_runtime(tmp_path, user="Prof. Adeyemi")
    why = "the fridge is warming, stop before the field"
    try:
        rt.stop("human (portal)", reason=why + "\n")
        # what the work it stopped says of it (approval.stop_said: a run's reply, a queue's mark, a wait)
        assert rt.stop_said() == "Prof. Adeyemi pressed Stop, saying “%s”" % why, rt.stop_said()
        [stop] = [e for e in rt.gate.log.events() if e.get("type") == "stop"]
        assert stop["reason"] == why and stop["account"] == "Prof. Adeyemi"
        for view, lines in (("activity", rt.activity(since="1h").splitlines()),
                            ("digest", rt.digest("1d").splitlines()), ("recent_events", rt.events(50).splitlines()),
                            ("eln", eln_day(rt))):
            mine = [line for line in lines if "Stop, with nothing going to stop" in line]
            assert mine and all("reason: “%s”" % why in line and "Prof. Adeyemi" in line for line in mine), \
                (view, lines)
    finally:
        rt.close_instruments(5)


def eln_day(rt):
    from labharness import eln
    text = Path(eln.export(rt, day="today")["path"]).read_text(encoding="utf-8")
    return text.split("## The day's lab record", 1)[1].splitlines()


def test_the_portals_stop_takes_a_reason(tmp_path):
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient
    from labharness.web.app import create_app
    from labharness.web.settings import Settings
    from labharness.web.store import ChatStore
    rt = lab_runtime(tmp_path, user="Prof. Adeyemi")
    settings = Settings(tmp_path / "settings.json")
    client = TestClient(create_app(rt, settings, ChatStore(tmp_path / "chats"), hosts=["testserver"], providers={}))
    try:
        r = client.post("/api/stop", json={"reason": "wrong sample mounted"}, headers={"X-Kelvin-Token":
                                                                                      settings.access_key})
        assert r.status_code == 200, r.text
        [stop] = [e for e in rt.gate.log.events() if e.get("type") == "stop"]
        assert stop["reason"] == "wrong sample mounted", stop
    finally:
        rt.close_instruments(5)


@pytest.mark.parametrize("queue", [False, True])
def test_the_runs_panes_stop_keeps_a_reason_too(tmp_path, queue):
    """Review of 0.3.64 (Q060): /api/stop kept a Stop's reason, but the Runs pane's and a phone's run Stop
    (/api/runs/stop: LabRuntime.stop_run, or the queue's stop) dropped the same body's reason: the record, Activity
    and the stopped run never heard it. Every Stop a person can send a reason with keeps it, by one path."""
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    import threading
    import time
    from starlette.testclient import TestClient
    from labharness import ScriptedApprover
    from labharness.agent.runtime import LabRuntime
    from labharness.clock import RealClock
    from labharness.web.app import create_app
    from labharness.web.settings import Settings
    from labharness.web.store import ChatStore
    from simlab import build_virtual_lab
    rt = LabRuntime(build_virtual_lab(clock=RealClock(), seed=1), ScriptedApprover([True] * 10), tmp_path / "data")
    rt.auto_report = "off"
    rt.use_user("Prof. Adeyemi", tmp_path / "adeyemi")
    settings = Settings(tmp_path / "settings.json")
    client = TestClient(create_app(rt, settings, ChatStore(tmp_path / "chats"), hosts=["testserver"], providers={}))
    watch = "plan: watch\ntime: { every: 30, points: 3 }\nmeasure: [smu.I]\n"   # a minute between its points
    said = {}
    worker = threading.Thread(target=lambda: said.update(run=rt.run(watch)), daemon=True)
    try:
        worker.start()
        t0 = time.time()
        while (rt.live_view() or {}).get("status") != "running" and time.time() - t0 < 5:
            time.sleep(0.05)
        r = client.post("/api/runs/stop", json={"queue": queue, "reason": "wrong sample"},
                        headers={"X-Kelvin-Token": settings.access_key})
        assert r.status_code == 200 and r.json()["ok"], r.text
        worker.join(10)
        [stop] = [e for e in rt.gate.log.events() if e.get("type") == "stop"]
        assert stop["reason"] == "wrong sample", stop
        assert said["run"].startswith("run ") and "aborted" in said["run"], said
        # what the work it stopped says of it (approval.stop_said: a queue's mark, a wait, a script's reply)
        assert rt.stop_said() == "Prof. Adeyemi pressed Stop, saying “wrong sample”", rt.stop_said()
        assert "reason: “wrong sample”" in rt.activity(since="1h", kinds="stops"), rt.activity(since="1h")
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ the rest: what a record view shows

def test_recent_events_reads_a_sweep_as_one_line(tmp_path):
    """Mei (F044): with n=25, 13 of recent_events' lines were one sweep's 'smu.V -700 mV -> -725 mV (plan approval)'.
    Now a run's steps are one line, as Activity reads them; asked about an instrument, each command its own line."""
    rt = lab_runtime(tmp_path, user="Mei Chen")
    try:
        rt.run("plan: dirac\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 1, step: 0.05}}\nmeasure: [smu.I]\n"
               "after: {smu.V: 0, smu.output: off}\n")
        lines = rt.events(25).splitlines()
        assert len(lines) <= 25 and sum(1 for line in lines if "smu.V" in line and "→" in line) <= 3, lines
        assert any(re.search(r"plan dirac: .*smu\.V 0 V → 1 V( → 0 V)? in \d+ steps", line) for line in lines), \
            "\n".join(lines)
        assert any("approved" in line and "Run plan dirac" in line for line in lines), lines   # the decisions too
        about = rt.events(200, about="smu.V").splitlines()
        assert sum(1 for line in about if "smu.V" in line and "→" in line) >= 20, about   # each command, asked for
    finally:
        rt.close_instruments(5)


def test_describe_run_shows_the_fits_kept_with_the_run(tmp_path):
    """Priya (F142): describe_run listed only the automatic peak heights, none of her seven kept Qi/Qc fits, though
    its description promises the fitted results with their uncertainties."""
    pytest.importorskip("numpy")
    pytest.importorskip("h5py")
    from labharness import datatools
    rt = lab_runtime(tmp_path, user="Priya Raman")
    try:
        run = run_id(rt.run("plan: dirac\nsetup: {smu.output: on}\nsweep: {smu.V: {from: -1, to: 1, step: 0.1}}\n"
                            "measure: [smu.I]\nafter: {smu.V: 0, smu.output: off}\n"))
        datatools.fit_run(rt, run, "linear", y="smu.I", name="iv line", keep=True)
        card = rt.describe_run(run)
        kept = card.split("kept fits", 1)[1].split("files:", 1)[0]
        assert re.search(r"  iv line: linear fit: a = .*±.*, b = .*±.* A/V; resistance \(1/slope\) = .*; R² \d\.\d{4} "
                         r"\(kept by Kelvin's AI for Priya Raman, 20", kept), kept
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ class 6: one name for the AI

@pytest.mark.parametrize("model,said", [(None, "Kelvin's AI"), ("claude-sonnet-4", "Kelvin's AI (claude-sonnet-4)")])
def test_the_notebook_and_the_crate_name_the_ai_as_every_record_does(tmp_path, model, said):
    """Mei (F035) and Hana (F270): an entry's line read 'by Kelvin (an agent over MCP)' above versions 'by Kelvin's AI
    for Mei Chen', and the crate named its participant '#ai-an agent over MCP' (with spaces) beside provenance's
    "Kelvin's AI". One name now (approval.ai_text): Kelvin's AI, with its model where Kelvin knows it."""
    from labharness import crate
    from labharness.agent.runtime import LabRuntime, Viewer
    rt = lab_runtime(tmp_path, user="Mei Chen")
    try:
        with rt.viewing(Viewer(model=model or LabRuntime.MCP_AGENT)):
            run = run_id(rt.run(FRIDGE))
            kept = rt.write_entry("Fridge", "The fridge [run:%s] held its base." % run)
        entry = re.search(r"entry (e\w+) v1", kept).group(1)
        shown = rt.notebook(entry=entry)
        head, versions = shown.splitlines()[0], next(line for line in shown.splitlines() if line.startswith("versions"))
        assert head.endswith("by %s for Mei Chen" % said) and versions.endswith("by %s for Mei Chen" % said), shown
        assert "an agent over MCP" not in shown
        with zipfile.ZipFile(crate.build(rt, runs=[run], entries=[entry])["path"]) as z:
            graph = json.loads(z.read("ro-crate-metadata.json"))["@graph"]
        [ai] = [g for g in graph if g.get("@type") == "SoftwareApplication" and g["@id"].startswith("#ai-")]
        assert ai["name"] == said and " " not in ai["@id"], ai
        assert said in rt.run_provenance(run) or "Kelvin's AI" in rt.run_provenance(run)
    finally:
        rt.close_instruments(5)


def test_the_notebook_pane_names_the_ai_as_the_notebook_tool_does(tmp_path):
    """Review of 0.3.64 (F035, F270): the Analysis pane's Notebook, where people read entries, still showed 'Kelvin'
    with the tooltip 'Drafted by Kelvin with an agent over MCP' beside the notebook tool's "Kelvin's AI for Mei Chen".
    The page shows who wrote it as the server says it (notebook.written_by), the one rule."""
    pytest.importorskip("starlette")
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient
    from labharness.agent.runtime import LabRuntime, Viewer
    from labharness.web.app import create_app
    from labharness.web.settings import Settings
    from labharness.web.store import ChatStore
    rt = lab_runtime(tmp_path, user="Mei Chen")
    settings = Settings(tmp_path / "settings.json")
    client = TestClient(create_app(rt, settings, ChatStore(tmp_path / "chats"), hosts=["testserver"], providers={}))
    try:
        with rt.viewing(Viewer(model=LabRuntime.MCP_AGENT)):
            kept = rt.write_entry("Fridge", "Base held overnight.")
        entry = re.search(r"entry (e\w+) v1", kept).group(1)
        assert rt.notebook(entry=entry).splitlines()[0].endswith("by Kelvin's AI for Mei Chen")
        day = client.get("/api/notebook", headers={"X-Kelvin-Token": settings.access_key}).json()
        [shown] = [e for e in day["entries"] if e["id"] == entry]
        assert shown["written_by"] == "Kelvin's AI for Mei Chen", shown
    finally:
        rt.close_instruments(5)
    js = (Path(__file__).resolve().parents[1] / "src" / "labharness" / "web" / "static" / "app.js").read_text(
        encoding="utf-8")
    entry_el = js.split("function nbEntryEl(e)", 1)[1].split("\n  }\n", 1)[0]
    assert "e.written_by" in entry_el and "Drafted by Kelvin" not in entry_el and '"Kelvin"' not in entry_el, entry_el


# ------------------------------------------------------------------ class 5: the notebook's number check

@pytest.mark.parametrize("value,err,unit,si,si_unit", [
    (3.411e11, 0.048e11, "cm⁻²", 3.411e15, "m^-2"), (9.4e11, 0.2e11, "cm⁻²", 9.4e15, "m^-2"),
    (3433.0, 56.0, "cm²/(V·s)", 0.3433, "m^2/(V s)"), (2.1e-3, 0.4e-3, "cm⁻²", 21.0, "m^-2"),
    (157000.0, 24000.0, "", 157000.0, ""), (0.675, 0.011, "Ω/K²", 0.675, "Ohm/K^2")])
def test_the_check_finds_every_value_as_kelvins_own_fits_print_it(value, err, unit, si, si_unit):
    """The class (Mei F034, Y011, Q029): whatever Kelvin's fits print, the check reads as the value it is, in its unit
    and at its power of ten. fit_run printed 'n0 = (3.411 ± 0.048)e11 cm⁻²', and the entry copying it read '3.411'
    and '± 0.048', not found."""
    from labharness import fitting, numbercheck
    printed = fitting.fmt(value, err, unit)
    fit = [{"values": [si], "errors": [err * si / value], "units": [si_unit]}]
    result = numbercheck.check("n0 = %s" % printed, fit)
    assert result["missing"] == [] and result["checked"] == 2, (printed, result)
    other = [{"values": [si * 10], "errors": [err * si / value * 10], "units": [si_unit]}]   # a value ten times as big
    assert numbercheck.check("n0 = %s" % printed, other)["missing"], printed


def test_kelvins_bracketed_forms_each_read_whole():
    from labharness import numbercheck
    q = [{"name": "Q", "value": 157000.0, "error": 24000.0}]
    for text in ("Q = (1.57 ± 0.24)e5", "Q = (1.57 +- 0.24)e5", "Q = (1.57 ± 0.24) × 10^5", "Q = (1.57 ± 0.24)×10⁵"):
        assert numbercheck.check(text, q) == {"checked": 2, "found": [text[4:], "± 0.24e5"], "missing": []}, text
    slope = [{"value": 9.95e-13, "unit": "A/V"}]
    assert numbercheck.check("slope (9.95 +- 0.38) × 10^-13 A/V", slope)["missing"] == ["± 0.38e-13 A/V"]
    assert numbercheck.check("slope (9.95 +- 0.38)e-13 mA/V", slope)["missing"]   # another unit is another number


@pytest.mark.parametrize("written,held,found", [
    ("2.000", (2.0, None), True), ("2.000", (2.0, "T"), False), ("2.000 T", (2.0, None), True),
    ("2.000 T", (2.0, "T"), True), ("2000 mT", (2.0, "T"), True), ("2.000 K", (2.0, "T"), False),
    ("20 %", (20.0, None), False), ("20 %", (20.0, "%"), True)])
def test_a_number_matches_a_record_only_in_a_unit_it_could_be(written, held, found):
    """The class (Prof. Haines F344, Wei Y086, Q217): 'exponent 2.000' passed on a 2 T field; a number written without
    a unit matches only a record's value without one; one written in a unit, a value in that unit or in none."""
    from labharness import numbercheck
    value, unit = held
    record = {"value": value, "unit": unit} if unit else {"value": value}
    assert (numbercheck.check("x %s" % written, [record])["missing"] == []) is found


def test_a_runs_counts_match_only_whole_numbers_and_its_bookkeeping_nothing(tmp_path):
    """Review of 0.3.64 (Y086, F344, Q217): set points were held in their units, but a queued run's place (2), its 2
    points, its '2 of 2', the day's run_start and queue_end counts were still bare 2s, and 'exponent 2.000' was 'in the
    records it cites'. A count is a whole number in no unit: only a number written to a whole matches it; a *_s field
    holds seconds; a queue place and Kelvin's version are bookkeeping."""
    from labharness import numbercheck
    rt = lab_runtime(tmp_path, user="Robert Haines")
    try:
        queued(rt, FRIDGE)
        second = queued(rt, FRIDGE.replace("fridge_check", "field_series"))   # queue place 2, 2 points
        said = rt.write_entry("Series", "Field series [run:%s]: exponent 2.000." % second)
        assert "not found: 2.000" in said, said
        day, _ = rt._records_of([], [], "")   # the day's record alone holds none either
        assert numbercheck.check("exponent 2.000", day)["missing"] == ["2.000"]
    finally:
        rt.close_instruments(5)
    meta = {"points": 33, "planned_points": 33, "duration_s": 2.0, "queue": {"item": "ab", "position": 13},
            "labharness": "0.3.62"}
    held = [numbercheck.without_bookkeeping(meta), {"type": "queue_end", "done": 14}, "All 33 points recorded"]

    def found(text):
        return numbercheck.check(text, held)["missing"] == []
    assert found("33 points") and found("all 33 recorded") and found("14 done")   # counts, as whole numbers
    assert not found("33.0") and not found("14.00")   # never one written finer than a whole
    assert found("2 s") and found("2.0 s") and not found("2.000")   # its duration is in seconds
    assert not found("13 items") and not found("0.3")   # its queue place and Kelvin's version: none


@pytest.mark.parametrize("written", ["fields of 0.5, 1 and 1.5 T", "B = 0.5, 1, 1.5 and 2 T", "0.5, 1, and 1.5 T",
                                     "between 0.5 and 2 T", "swept magnet.B 0.5→2 T", "magnet.B 0.5 → 2 T"])
def test_numbers_listed_with_their_unit_once_are_each_in_it(written):
    """Review of 0.3.64: once a number written without a unit matched only a value held without one, the first numbers
    of a list sharing its last one's unit, and find_runs' own 'swept magnet.B 0.5→2 T', were read in no unit: 'not
    found: 0.5' of the run's own set points. Each is in that unit; a list in no unit Kelvin reads stays as it was."""
    from labharness import numbercheck
    held = [{"magnet.B": {"values": [{"value": v, "unit": "T"} for v in (0, 0.5, 1, 1.5, 2)]}}]
    result = numbercheck.check(written, held)
    assert result["missing"] == [] and all(f.endswith(" T") for f in result["found"]), result
    assert numbercheck.check(written.replace(" T", " K"), held)["missing"]   # in another unit: not these
    assert numbercheck.numbers_in("1, 2 and 3 points") == []   # counts, as before
    assert [f[4] for f in numbercheck.numbers_in("5376.7 and 5564.9 from")] == [None, None]   # the next word


def test_haines_exponent_is_no_field_and_his_set_points_keep_their_units(tmp_path):
    """Prof. Haines (F344), as he wrote it: an entry citing his field series with 'exponent 2.000' from a fit he did
    not keep passed on the run's 2 T set point. Now the run's set points, settings and its card's '0 … 2 T' are held in
    their units: 2.000 is not found, and 2 T and 1.5 T are."""
    rt = lab_runtime(tmp_path, user="Robert Haines")
    try:
        run = run_id(rt.run("plan: gate_vs_B\nsetup: {tc.setpoint: 2}\nsweep: {magnet.B: {values: [0, 0.5, 1, 1.5, 2]}}"
                            "\nmeasure: [lockin.X]\nafter: {magnet.B: 0}\n"))
        body = ("Field series [run:%s] at 2 K: the excess resistance goes as B squared (fit of the five values, not "
                "kept: exponent 2.000), at 2 T and 1.5 T." % run)
        said = rt.write_entry("Peak vs B", body)
        assert "not found: 2.000" in said and "not found: 2.000, 2 T" not in said, said
        recs, _ = rt._records_of([run], [], "")
        from labharness import numbercheck
        assert numbercheck.check("at 2 K, 2 T and 1.5 T, from 0 to 2 T", recs)["missing"] == []
        assert numbercheck.check("2.000", recs)["missing"] == ["2.000"]
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ class 2: a card covers only the run it let start

@pytest.mark.parametrize("how", ["queue", "direct"])
@pytest.mark.parametrize("earlier", ["declined", "approved"])
def test_a_card_covers_only_the_run_it_let_start(tmp_path, how, earlier):
    """The class (Jordan F017, Y005): a card is credited to a run only if its answer let that run start, and never a
    card another run started with. A queue card Jordan declined at 03:12:47 headed 'Approvals and alarms' in the
    reports of the fridge check and the delay scan he queued later, which asked nobody; an approved card of an earlier
    run, queued or not, was credited alike."""
    from labharness.agent.approval import WebApprover
    from labharness.provenance import run_cards
    from labharness import rundata
    rt = lab_runtime(tmp_path, WebApprover(timeout=20), user="Jordan Patel")
    gate = GATE.replace("gate_sweep", "fridge_check")   # the same plan's name, so a direct run's title matches too
    try:
        t, done = answering(rt, earlier == "approved")
        first = queued(rt, gate) if how == "queue" else run_id(rt.run(gate)) if earlier == "approved" else \
            (rt.run(gate), None)[1]
        t.join(10)
        assert done.get("ok"), done
        assert (first is not None) == (earlier == "approved"), first
        later = queued(rt, FRIDGE) if how == "queue" else run_id(rt.run(FRIDGE))
        assert later is not None
        events = rt.gate.log.events()
        meta = rundata.meta(rt._run_dir(later))
        assert run_cards(meta, "fridge_check", events) == (None, None)
        text = rt.run_provenance(later)
        assert "declined by Jordan Patel" not in text and "approved by Jordan Patel" not in text, text
        assert "no card was" in text or "none recorded" in text, text
        part = rt._collector().run(later, events)
        assert not [line for _, line in part.events if "Run the queue" in line or "Run plan" in line], part.events
        assert "Run the queue" not in eln_text(rt, later)
        # its own scan report and its device's and project's read the record through _own_events: the same rule
        # (review of 0.3.64: theirs kept the lines alone, and credited the earlier run's approved card with no bound)
        own = rt._collector().run(later, rt._own_events(rt._run_dir(later), events))
        assert not [line for _, line in own.events if "Run the queue" in line or "Run plan" in line], own.events
        assert own.operator == part.operator, (own.operator, part.operator)
    finally:
        rt.close_instruments(5)


def test_a_digests_and_a_crates_runs_read_the_record_once(tmp_path, monkeypatch):
    """Review of 0.3.64: each run line of a digest scanned the whole lab record 2 to 4 times (people_said, run_cards),
    every command of every sweep included: 500,000 events and 25 cited runs added 5 s to a digest. run_cards reads the
    record in one pass, and the digest and the crate hand it only what it reads (card_events), taken once."""
    from labharness import crate, provenance

    class Counted(list):
        passes = 0

        def __iter__(self):
            Counted.passes += 1
            return super().__iter__()
    record = Counted([{"type": "run_start", "wall": "2026-12-24T10:00:00.000", "run": "r0"},
                      {"type": "command", "wall": "2026-12-24T10:00:01.000", "by": "plan:x"},
                      {"type": "queue_end", "wall": "2026-12-24T10:00:30.000"},
                      {"type": "ask", "wall": "2026-12-24T10:00:40.000", "request": "Run the queue: 1 scan",
                       "answer": "approved", "note": "approved by Ada (portal) at 10:00:40"}])
    meta = {"run_id": "r1", "plan": "x", "started": "2026-12-24T10:01:00.000", "queue": {"position": 1}}
    own, queue = provenance.run_cards(meta, "x", record)
    assert own is None and queue is record[3] and Counted.passes == 1, Counted.passes
    seen = []
    real = provenance.run_cards
    monkeypatch.setattr(provenance, "run_cards", lambda m, name, events: (
        seen.extend(e.get("type") for e in events), real(m, name, events))[1])
    rt = lab_runtime(tmp_path, user="Mei Chen")
    try:
        run = run_id(rt.run(GATE))
        assert "[run:%s]" % run in rt.digest("1d") and seen and "command" not in seen, sorted(set(seen))
        del seen[:]
        crate.build(rt, runs=[run])
        assert seen and "command" not in seen, sorted(set(seen))
    finally:
        rt.close_instruments(5)


def test_jordans_declined_queue_card_stays_with_the_queue_it_stopped(tmp_path):
    """Jordan (F017, Y005), as he ran it: the IV sweep's queue card declined with 'Switch on smu Output first', then
    the fridge check and the delay scan queued. Their reports, the queue's and the ELN carry no approval; the decline is
    in the day's record, once."""
    from labharness.agent.approval import WebApprover
    rt = lab_runtime(tmp_path, WebApprover(timeout=20), user="Jordan Patel")
    try:
        t, _ = answering(rt, False, "Switch on smu Output first")
        assert queued(rt, GATE) is None
        t.join(10)
        runs = [queued(rt, FRIDGE), queued(rt, FRIDGE.replace("fridge_check", "delay_line_scan"))]
        events = rt.gate.log.events()
        report = rt._collector().report(runs)
        for part in report.runs:
            assert not any("declined" in line for _, line in part.events), (part.run_id, part.events)
        day = Path(__import__("labharness.eln", fromlist=["x"]).export(rt, day="today")["path"]).read_text(
            encoding="utf-8").split("## The day's lab record", 1)[1]
        assert day.count("Switch on smu Output first") == 1, day
        assert [e for e in events if e.get("type") == "queue_declined"]
    finally:
        rt.close_instruments(5)
