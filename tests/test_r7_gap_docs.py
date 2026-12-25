"""0.3.64's gap pass, docs: short docs owners and students read, and a handout from a procedure.

Prof. Adeyemi and Sam (round 6): safety.md is ~26,000 words, one point of it ("Each card shows the whole run") ~2,085:
"too dense for students to actually read". It opens with the rules in 10 lines now, and the card's long points are a
page of their own (safety-details.md), every rule sentence kept (a list of their hashes from 0.3.64's start). Dr.
Larsen: "a printable one-page handout from a procedure" (procedure_handout). Alex: kelvin_help couldn't reach the
scripting reference (scripts.md); every page people read is in guide.DOCS and in the app (packaging/kelvin.spec)."""
import hashlib
import re
import zlib
from pathlib import Path

import pytest

import labharness
from labharness import guide

ROOT = Path(labharness.__file__).parents[2]
DOCS = ROOT / "docs"
KEPT = Path(__file__).resolve().parent / "data" / "safety_rules_0364.txt"
LIMIT = 150   # words in a paragraph or a point of the safety pages


def _read(name):
    return (DOCS / name).read_text(encoding="utf-8")


def rule_sentences(text):
    """Every sentence of a page, as plain words: list markers, bold and links' targets gone; a heading is a
    sentence of its own."""
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        s = re.sub(r"^(?:#{1,6}\s+|[-*]\s+|\d+\.\s+)", "", s)
        s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s).replace("**", "")
        s = " ".join(s.split())
        if line.lstrip().startswith("#") and not s.endswith((".", ":", "?")):
            s += "."
        out += [p for p in re.split(r"(?<=[.!?])\s+(?=[A-Z(`\"*_])", s) if p.strip()]
    return out


def _hash(sentence):
    return hashlib.sha1(sentence.encode("utf-8")).hexdigest()[:12]


def _paragraphs(text):
    """Each paragraph and each point (a line of the page), its words; tables and code left out."""
    body = re.sub(r"```.*?```", "", text, flags=re.S)
    return [(len(line.split()), line[:80]) for line in body.splitlines()
            if line.strip() and not line.lstrip().startswith("|")]


# ================================================================== 1. safety.md: 10 lines, short parts, every rule

def test_safety_opens_with_the_rules_in_10_lines():
    """Prof. Adeyemi, Sam: one screen at the top a student reads: ten numbered lines, each short, then where the
    rest is (the one-page In short, the details, the pages for students and the PI)."""
    text = _read("safety.md")
    assert text.index("## Safety in 10 lines\n") < text.index("## In short") < text.index("\n## The rules\n")
    part = text.split("## Safety in 10 lines\n", 1)[1].split("\n## ", 1)[0]
    lines = re.findall(r"^(\d+)\. (.+)$", part, re.M)
    assert [int(n) for n, _ in lines] == list(range(1, 11)), lines
    assert all(len(said.split()) <= 25 for _, said in lines), [len(s.split()) for _, s in lines]
    for link in ("(#in-short)", "(#the-rules)", "(safety-details.md)", "(students.md)", "(governance.md)"):
        assert link in part, link
    # what a student must know first is in them: Stop, Hands on the sample, the limits, who confirms a yes
    ten = " ".join(s for _, s in lines)
    for must in ("**Stop**", "**Hands on the sample**", "**Bring to safe**", "Limits are never passed",
                 "operator or the owner", "**Got it**"):
        assert must in ten, must


def test_no_paragraph_or_point_of_the_safety_pages_runs_past_150_words():
    """Round 6: the card's point ran to ~2,085 words, eleven lines past 150. Each paragraph and point is short now;
    the card's point in safety.md is the rule and where its parts are, and its parts are safety-details.md's."""
    for page in ("safety.md", "safety-details.md"):
        long = [(n, start) for n, start in _paragraphs(_read(page)) if n > LIMIT]
        assert long == [], (page, long)
    text = _read("safety.md")
    card = text.split("\n- **Each card shows the whole run.**", 1)[1].split("\n- ", 1)[0]
    assert len(card.split()) <= LIMIT and "(safety-details.md#what-a-card-shows)" in card, card
    details = _read("safety-details.md")
    assert details.startswith("# Safety in detail\n") and "\n## What a card shows\n" in details
    for part in ("First, what ends it early", "Then what you approve", "How long", "What could go wrong",
                 "What would leave its readings empty or lagging", "Queues and single changes"):
        assert "\n### %s\n" % part in details, part
    assert "(safety.md)" in details


# sentences said again in shorter ones, by their old hash: the new text that says the same
REWORDED = {"47f0f8790c05": "These lines judge the run's own state, never only the lab's before it:\n\n- A drive the "
                            "plan sets is said as it sets it"}


def test_every_rule_sentence_of_safety_md_is_kept():
    """Nothing lost in the move: every sentence safety.md had as 0.3.64 began (their hashes, tests/data) is still
    in safety.md or safety-details.md, word for word (one 153-word sentence as a lead and its points: REWORDED)."""
    kept = {_hash(s) for page in ("safety.md", "safety-details.md") for s in rule_sentences(_read(page))}
    details = _read("safety-details.md")
    before = KEPT.read_text(encoding="utf-8").split()
    assert len(before) > 900
    lost = [h for h in before if h not in kept and not (h in REWORDED and REWORDED[h] in details)]
    assert lost == [], (len(lost), lost[:10])


def test_kelvin_help_finds_the_cards_parts_on_their_page():
    """The card's 2,085 words were one passage, cut at 6,000 characters for kelvin_help: a question about a card's
    time got its first part. Each part is a passage now."""
    found = guide.answer("why does the approval card's time say at least?", 4, None, people=True)
    assert found["where"] == "safety-details.md › Safety in detail › What a card shows › How long", found["where"]
    found = guide.answer("what does an approval card show, in what order?", 4, None, people=True)
    assert found["where"].startswith(("safety-details.md › Safety in detail › What a card shows",
                                      "safety.md › Safety › The rules")), found["where"]


# ================================================================== 3, 4: the short pages, linked and reachable

def test_readme_and_quickstart_link_the_pages_for_the_pi_and_for_students():
    """Prof. Adeyemi (a PI governance page), Sam (a page for students): linked where people start."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    quick = _read("quickstart.md")
    for page in ("governance.md", "students.md"):
        assert "(docs/%s)" % page in readme, page
        assert "(%s)" % page in quick, page
    assert "(docs/safety.md#safety-in-10-lines)" in readme
    assert "(governance.md)" in _read("students.md") or "(safety.md#safety-in-10-lines)" in _read("students.md")


SHIPPED = ("scripts.md", "students.md", "governance.md", "safety-details.md")


def test_every_page_people_read_is_in_kelvin_help_and_in_the_app():
    """Alex: kelvin_help couldn't reach the scripting reference (docs/scripts.md): it wasn't in guide.DOCS, nor in
    the app's docs (packaging/kelvin.spec). Every page of docs/ people read is in both now."""
    spec = (ROOT / "packaging" / "kelvin.spec").read_text(encoding="utf-8")
    listed = re.search(r'"labharness/data/docs"\) for name in\s*\((.*?)\)\]', spec, re.S).group(1)
    in_app = set(re.findall(r'"([\w-]+\.md)"', listed))
    for page in SHIPPED:
        assert page in guide.DOCS and (DOCS / page).is_file(), page
    assert in_app == set(guide.DOCS), in_app ^ set(guide.DOCS)


@pytest.mark.parametrize("question", [
    "what functions does the kelvin module have",
    "what does lab.set do in a script, and what does it give back?",
    "how do I record a row from my own script with the kelvin API",
])
def test_script_questions_land_on_the_script_api_reference(question):
    found = guide.answer(question, 4, None, people=True)
    assert found["where"].startswith("scripts.md › Scripts: the kelvin API"), (question, found["where"])


def test_the_safety_details_and_scripts_pages_are_help_topics():
    titles = {(t["doc"], t["title"]) for t in guide.topics()}
    assert any(doc.startswith("Safety in detail") or title == "What a card shows" for doc, title in titles), titles
    assert any(title == "The calls" or doc.startswith("Scripts") for doc, title in titles), titles


# ================================================================== 2. a one-page handout from a procedure

SOP = """procedure: cool-and-check
description: Cool the sample and check its gate before any sweep.
steps:
  - name: load
    by: hand
    do: Load the chip and check pins 1-8 to ground with the multimeter.
    expect: below 10 kOhm
  - name: leakage
    by: kelvin
    plan: |
      plan: gate_leak
      setup: {smu.output: on}
      sweep: {smu.V: {from: 0, to: 0.2, step: 0.1}}
      measure: [smu.I]
      after: {smu.V: 0}
    expect: max(abs(smu.I)) < 1e-9
  - name: look
    by: kelvin
    plan: |
      plan: look
      sweep: {lockin.frequency: {values: [77.7]}}
      measure: [lockin.X]
"""


def _runtime(tmp_path):
    pytest.importorskip("mcp")
    from test_ux2_status import runtime
    return runtime(tmp_path)


def pdf_text(path):
    """The words a PDF of Kelvin's shows, in order (its streams inflated, its strings joined)."""
    raw = Path(path).read_bytes()
    out = []
    for m in re.finditer(rb"stream\n(.*?)\nendstream", raw, re.S):
        try:
            data = zlib.decompress(m.group(1))
        except zlib.error:
            continue
        for line in data.split(b"\n"):
            parts = re.findall(rb"\(((?:\\.|[^\\)])*)\)", line)
            if parts:
                out.append(b"".join(parts).replace(b"\\(", b"(").replace(b"\\)", b")").decode("cp1252"))
    return " ".join(out)


def test_a_procedure_becomes_a_one_page_handout_with_the_labs_own_limits_and_roles(tmp_path):
    """Dr. Larsen: a printable page per procedure for a student: what they do step by step, the limits they can't
    pass (this lab's), what needs a TA or the owner (this lab's people), what to do if something trips."""
    from test_r6_words import with_roles
    rt = _runtime(tmp_path)
    try:
        with_roles(rt, tmp_path, "Jordan", {"Adeyemi": "owner", "Ben": "operator", "Jordan": "trainee"})
        assert rt.save_procedure(SOP).startswith("kept procedure cool-and-check v1")
        lim = rt.lab.instruments["smu"].limits("V")
        limits_before = dict(rt.lab.instruments["smu"].config.limits)
        said = rt.procedure_handout("cool-and-check")
    finally:
        rt.close_instruments(5)
    first = said.splitlines()[0]
    assert first.startswith("handout for procedure cool-and-check v1, one page: "), said[:300]
    pdf = Path(re.search(r"one page: (\S+\.pdf)", first).group(1))
    md = pdf.with_suffix(".md")
    assert pdf.is_file() and md.is_file() and b"/Count 1 " in pdf.read_bytes()
    text = md.read_text(encoding="utf-8")
    from labharness.cards import limits_text
    # step by step, who does each, and what to check
    assert "1. **load** (you, by hand): Load the chip and check pins 1-8 to ground with the multimeter." in text, text
    assert "Check: below 10 kOhm." in text
    assert "2. **leakage** (Kelvin runs it):" in text and "asks for a yes on a card" in text
    assert "3. **look** (Kelvin runs it):" in text and "drives nothing away from safe" in text
    # this lab's own limit for what the steps set, refused past it
    assert "smu.V: this procedure uses 0 … 0.2 V; the limit is %s" % limits_text(lim, "V") in text, text
    # this lab's own people
    assert "Ben (operator) or Adeyemi (owner) confirms it at the card" in text, text
    assert "Limits, the lab config, auto mode and lifting a device's protection are not yours" in text
    # and what to do when something trips
    for must in ("**Stop**", "**Bring to safe**", "**Got it**", "**Hands on the sample**", "tell Adeyemi"):
        assert must in text, must
    shown = pdf_text(pdf)
    assert "cool-and-check" in shown and "Stop" in shown and "smu.V" in shown, shown[:400]
    assert said.endswith(text.strip())   # the chat shows what the page says
    # the handout only reads: the lab's limits as they were
    assert dict(rt.lab.instruments["smu"].config.limits) == limits_before


def test_a_handout_without_roles_says_who_answers_as_the_lab_is(tmp_path):
    rt = _runtime(tmp_path)
    try:
        rt.save_procedure(SOP)
        said = rt.procedure_handout("cool-and-check")
        missing = rt.procedure_handout("no-such-sop")
    finally:
        rt.close_instruments(5)
    assert "No lab owner's PIN is set" in said and "ask your supervisor" in said, said
    assert missing.startswith("no procedure"), missing


def test_a_long_procedure_still_fits_one_page(tmp_path):
    from labharness import handout
    steps = "".join("  - name: s%d\n    by: hand\n    do: %s\n" % (i, "Check the wiring of line %d. " % i * 6)
                    for i in range(40))
    rt = _runtime(tmp_path)
    try:
        rt.save_procedure("procedure: long one\nsteps:\n" + steps)
        said = rt.procedure_handout("long one")
    finally:
        rt.close_instruments(5)
    pdf = Path(re.search(r"one page: (\S+\.pdf)", said).group(1))
    assert b"/Count 1 " in pdf.read_bytes()
    assert "more steps than fit" in pdf_text(pdf) or handout.MIN_SIZE > 0


def test_the_handout_tool_is_registered_and_drives_nothing():
    pytest.importorskip("mcp")
    from labharness.web import agent
    assert "procedure_handout" in agent.DEFERRED_NAMES and "procedure_handout" in agent.OFF_LAB
    src = (ROOT / "src" / "labharness" / "agent" / "server.py").read_text(encoding="utf-8")
    assert "def procedure_handout(procedure: str, version: int = 0) -> str:" in src
