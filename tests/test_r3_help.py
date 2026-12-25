"""Round 3's researchers on Kelvin 0.3.60's Help (2026-12-23), kept fixed as a class, not case by case.

Help could not be opened: the sidebar's button was gone, "/help" went to the model (with none, to Settings), and the
checklist's toast pointed at it (Jordan, F008, F016). kelvin_help answered with a stack of excerpts, each cut at 1500
characters: a laser question got magnet interlocks and dry runs (Erik, F099), a pump-probe lab LightField and M Squared
(Kenji, F107), and the gate-sweep quick start stopped mid-sentence at the excitation warning (Mei, F115).

Now one function decides each fact: how Help opens (app.js openHelp, every way in: the sidebar's Help, /help with or
without a model, /help words, the / menu), and what an answer is (guide.answer, for kelvin_help and the portal's
search alike: the one passage that fits, whole, then at most three one-line pointers, leaving out makers and programs
the lab doesn't have unless asked). The tests below check every way in, every passage given whole (or, past a reply's
length, its other items by their first sentence, then only its parts around what matched), every driver the docs
name, and the researchers' own questions.

Round 3's review of this: a passage whose bold lead ("**The makers' installers stay yours:**") was followed by a maker
as an example counted as that maker's and was left out of every lab without it; one naming two makers was left out of
a lab with one of them; "Zurich", "Princeton" or "M2" in a question didn't count as naming the maker; Erik's question
in the finding's own words still leads with a passage that only shares its words."""
import html
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

import labharness
from labharness import guide
from test_bughunt3_webui import H, JS, _between, _node, _scope, needs_node   # the page's own functions, in node

STATIC = Path(labharness.__file__).parent / "web" / "static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "app.css").read_text(encoding="utf-8")
DOCS = Path(labharness.__file__).parents[2] / "docs"
MAP = guide.portal_map()

# the simulated lab's instruments as guide.kit() gives them (test_the_virtual_lab_has_none_of_the_kits checks it)
VIRTUAL = [
    "smu virtual/source-meter Kelvin (simulated) Virtual Source-Meter virtual/source-meter sim://smu",
    "lockin virtual/lock-in Kelvin (simulated) Virtual Lock-in Amplifier virtual/lock-in sim://lockin",
    "tc virtual/temperature-controller Kelvin (simulated) Virtual Temperature Controller sim://tc",
    "magnet virtual/magnet-supply Kelvin (simulated) Virtual Superconducting Magnet Supply sim://magnet",
    "vna virtual/vna Kelvin (simulated) Virtual Vector Network Analyzer sim://vna",
    "laser virtual/laser Kelvin (simulated) Virtual CW Laser with Shutter sim://laser",
    "stage virtual/motion-stage Kelvin (simulated) Virtual Linear Stage (delay line) sim://stage",
    "pg virtual/pulse-generator Kelvin (simulated) Virtual Pulse Generator (AOM, MW switch, counter gate) sim://pg",
    "mw virtual/microwave-source Kelvin (simulated) Virtual Microwave Source sim://mw",
    "counter virtual/photon-counter Kelvin (simulated) Virtual Photon Counter (APD and gated counter) sim://counter",
]

# the researchers' questions (their folders under personas3), each with the passage that answers it and words that
# show it came whole
JOURNEYS = {
    "Mei": ("How do I do a first gate sweep with a lock-in?",
            "quickstart.md › Quick starts › A first gate sweep with a lock-in",
            ["An excitation at 0 measures only noise: once the device's measurement chain names its excitation, the "
             "card and `validate_plan` say when the plan would read one of the chain's readings with it at 0.",
             "6. **The result.**", "Before you touch the sample, press **Hands on the sample**."]),
    # his question with the words for what it asked (emission, approving, too hot); in the finding's own words (F099,
    # ERIK) the lead is still another passage: test_eriks_laser_question_is_one_passage_and_pointers_not_a_stack
    "Erik, reworded": ("Is there anything that can turn the laser emission on without a person approving, and what "
                       "stops it if the sample gets too hot?",
                       "safety.md › Safety › Watches and notifications",
                       ["**Light left on with nothing happening goes to safe.**", "then: { laser.emission: off }"]),
    "Kenji": ("pump-probe: how do I sweep the delay stage in picoseconds instead of mm, reading the lock-in at each "
              "delay, and average repeated scans?",
              "data.md › Plans, data and reports › Plans",
              ["`sets: { stage.position: \"10 + delay_ps/6.6713\" }`", "`unit: ps` beside plain numbers"]),
    "Kenji, time zero": (
        "pump-probe signal on the lock-in is zero when I move the delay stage with the laser on and shutter open; "
        "where is time zero and what drives the lock-in signal in this lab?",
        "data.md › Plans, data and reports › Plans", ["(time zero at 10 mm;"]),
    "Ngozi": ("How do I bring in old data files from another lab (CSV with dates and units in the headers, a European "
              "CSV with semicolons and decimal commas) and compare them with a run measured here?",
              "data.md › Plans, data and reports › Your data › Data from other programs",
              ["A decimal comma is read.", "Cells are split at tabs, commas, semicolons"]),
    "Tomás": ("How do I write a ramped field sweep in a plan, measuring while the magnet ramps at 0.3 T/min?",
              "data.md › Plans, data and reports › Plans › Measuring while it ramps", ["ramp:"]),
    # since 0.3.62 the fits' own passage, which has her transmission resonator's Qi and Qc (test_r4_field)
    "Priya": ("How do I record a VNA S21 trace and fit a resonator (f0, Qi, Qc), then do a power sweep?",
              "data.md › Plans, data and reports › Your data › Fits, figures, files and Python › Fits (`fit_run`)",
              ["`transmission_resonator` (or `transmission`, `inline`)", "come only with `fix: {line_dB: ...}`"]),
    "Alex": ("How do I run my own Python measurement script through Kelvin, and where are the lab's scripts folders?",
             "quickstart.md › Quick starts › Your own Python scripts",
             ["**Settings** → **Instruments** → **Your lab's scripts** → **Add folder…**"]),
    "Adeyemi": ("Who may widen limits or turn on auto mode?", "safety.md › Safety › In short › Who may widen the lab",
                ["until a lab owner's PIN is set"]),
}
# Erik's question as F099 words it: "Asked whether anything can switch the laser on without a person and what happens
# if the sample heats"
ERIK = "Can anything switch the laser on without a person, and what happens if the sample heats?"


def reply(said):
    """kelvin_help's reply in its parts: the preface lines, the lead's pointer line, its text, its notes, and the See
    also lines."""
    parts = said.split("\n\n")
    first = next(k for k, p in enumerate(parts) if p.startswith("["))
    more = next((k for k, p in enumerate(parts) if p.startswith(guide.MORE)), len(parts))
    notes = [p for p in parts[first + 1:more] if p.startswith("(") and p.endswith(")") and (
        p.startswith("(Cut here.") or p == guide.SHORT)]
    lines = [p for p in parts[first + 1:more] if p.startswith(guide.LINE % "")]   # 0.3.63: the line that answers
    body = "\n\n".join(p for p in parts[first:more] if p not in notes and p not in lines)
    return {"before": parts[:first], "ref": body.split("\n", 1)[0], "text": body.split("\n", 1)[1], "notes": notes,
            "line": lines, "see_also": parts[more].split("\n")[1:] if more < len(parts) else []}


# ------------------------------------------------------------------ the journeys: the researchers' own questions

@pytest.mark.parametrize("who", sorted(JOURNEYS))
def test_the_researchers_questions_get_the_passage_that_answers_whole_and_nothing_this_lab_lacks(who):
    """Each researcher's question (Mei, Erik, Kenji, Ngozi, Tomás, Priya, Alex, Adeyemi): the first passage is the one
    that answers it, whole, then at most three one-line pointers, none about a maker or a program the simulated lab
    doesn't have (Kenji's ended with LightField and M Squared; Mei's quick start stopped at the excitation)."""
    question, where, shown = JOURNEYS[who]
    got = guide.answer(question, 4, VIRTUAL)
    assert got["where"].startswith(where), (who, got["where"])
    if got["rest"] or got["short"]:   # whole, unless longer than a reply: its lists' other items by their first
        parts, units = corpus()       # sentence (Ngozi's table), or cut between its parts, what is left named
        unit = guide._asked_back(got["ref"], units)
        assert len("\n".join([unit.text] + [parts[k].text for k in guide._list_of(parts, unit.first)])) > \
            guide.MAX_PASSAGE, who
    assert all(s in got["text"] for s in shown), who
    assert len(got["see_also"]) <= 3 and all(len(p["ref"]) < 250 for p in got["see_also"])
    said = guide.search(question, kit=VIRTUAL)
    for name in ("LightField", "PICam", "M Squared", "SolsTiS", "Zurich", "Quantum Design", "QICK", "From LabVIEW",
                 "From Special Measure"):
        assert name not in reply(said)["ref"] and not any(name in p for p in reply(said)["see_also"]), (who, name)


def test_kenjis_lab_hears_of_lightfield_and_m_squared_only_when_it_asks():
    """F107, Kenji: kelvin_help's answers in a pump-probe lab with no camera ended with LightField and M Squared laser
    passages. Left out unless the lab has one or the question names it; with no lab known (kit None) nothing is."""
    question = JOURNEYS["Kenji, time zero"][0]
    with_lab = guide.search(question, kit=VIRTUAL)
    assert "M Squared" not in with_lab and "m2://" not in with_lab and "LightField" not in with_lab
    assert "M Squared" in guide.search("how do I connect an M Squared SolsTiS laser?", kit=VIRTUAL).split("\n")[0]
    assert "LightField" in guide.search("can Kelvin drive LightField?", kit=VIRTUAL).split("\n\n")[0]
    pump = "pump-probe: how do I sweep the delay stage in picoseconds, reading the lock-in at each delay?"
    assert "[instruments.md › Instruments › Connecting instruments › `m2://" not in guide.search(pump, kit=VIRTUAL)
    # a question that names no maker: the lab's own camera leads where it has one, never where it hasn't
    camera = VIRTUAL + ["spectro princeton/lightfield Princeton Instruments LightField lightfield://exp1"]
    question = "how does Kelvin set the grating and the center wavelength of the spectrograph?"
    assert guide.answer(question, 4, camera)["where"].endswith("› Through LightField")
    refs = lambda got: [got["ref"]] + [p["ref"] for p in got["see_also"]]   # noqa: E731
    assert not any("LightField" in r or "Andor" in r for r in refs(guide.answer(question, 4, VIRTUAL)))
    assert any("LightField" in r or "Andor" in r for r in refs(guide.answer(question, 4, None)))   # lab unknown


def test_eriks_laser_question_is_one_passage_and_pointers_not_a_stack(tmp_path):
    """F099, Erik, in the finding's own words: "can anything switch the laser on without a person, and what happens if
    the sample heats?" got auto mode, In short's gate rule, magnet interlocks and "no routine dry runs", each an
    excerpt, and not the passage that says what happens. Through kelvin_help on the simulated lab: this lab's own rules
    first (describe_instrument laser: its auto: never, interlocks and the watches that switch it off), then one
    passage and at most three one-line pointers, the watch that switches the laser off among them, given whole when
    asked back.

    Not fixed: the lead itself. By its words ("laser", "switch", "person", "sample" and "heat", rarest of them) the
    pulse sequences' passage fits best: its laser is an AOM's pulses and its heat the microwave's. Reworded with what
    the question means (emission, approving, too hot), the watch leads (JOURNEYS["Erik, reworded"])."""
    pytest.importorskip("mcp")
    from test_ux2_status import ask_help, runtime
    rt = runtime(tmp_path)
    try:
        said = ask_help(rt, ERIK)
    finally:
        rt.close_instruments(5)
    parts = reply(said)
    assert parts["before"] and "\n- describe_instrument laser has this lab's own rules" in parts["before"][0]
    assert 1 <= len(parts["see_also"]) <= 3 and all(p.startswith("- [") and "\n" not in p for p in parts["see_also"])
    assert "Interlocks are foreseen" not in parts["text"] and "No routine dry runs" not in parts["text"]
    watch = "[safety.md › Safety › Watches and notifications] Light left on with nothing happening goes to safe"
    assert watch in [parts["ref"]] + [p[2:] for p in parts["see_also"]], said
    # a pointer asked back gives its passage whole, the watch that switches the laser off with it
    again = reply(guide.search(watch))
    assert again["ref"] == watch and not again["see_also"] and not again["notes"]
    assert "**Light left on with nothing happening goes to safe.**" in again["text"]
    assert "then: { laser.emission: off }" in again["text"]


def test_meis_quick_start_is_given_whole_through_the_excitation_warning():
    """F115, Mei: the quick start for a first gate sweep stopped at "An excitation at 0 measures only noise: once the
    device's measurement chain names its e …", exactly the sentence she needed (passages were cut at 1500
    characters)."""
    ref = "[quickstart.md › Quick starts › A first gate sweep with a lock-in]"   # 0.3.64: the reply's pointer line,
    assert "\n\n%s\n" % ref in guide.search("first gate sweep with a lock-in")   # asked back, gives it whole
    said = reply(guide.search(ref))
    assert said["ref"] == ref and not said["notes"]
    quick = (DOCS / "quickstart.md").read_text(encoding="utf-8")
    whole = quick.split("## A first gate sweep with a lock-in\n", 1)[1].split("\n## ", 1)[0].strip()
    assert said["text"] == whole


# ------------------------------------------------------------------ the class: every passage, whole or cut between parts

def corpus(people=False):
    return guide._corpus(people)


def test_every_passage_is_given_whole_or_cut_only_between_its_parts_and_says_what_is_left(monkeypatch):
    """Whatever unit leads (a passage, a list with its introduction, a small section), what kelvin_help gives is all
    of it, or, past MAX_PASSAGE, its lists' other items and tables' other rows by their first sentence (marked …),
    then whole paragraphs, list items, steps and table rows around what matched, saying what it left out; one part
    longer than all of that is cut at a sentence's end. Never mid-sentence, never mid-list, never a list's
    introduction without its list. Run at a small MAX_PASSAGE so most units are cut."""
    for budget in (guide.MAX_PASSAGE, 700):
        monkeypatch.setattr(guide, "MAX_PASSAGE", budget)
        parts, units = corpus()
        for asked in units:
            got, unit = guide.whole(guide._ref(asked)), guide._asked_back(guide._ref(asked), units)
            assert got is not None and got["ref"] == guide._ref(asked), asked.where
            text = got["text"]
            assert len(text) <= budget + 4, (budget, unit.where, len(text))
            if not got["rest"] and not got["short"]:
                assert text.startswith(unit.text.split("\n", 1)[0]), unit.where       # all of it, from its start
                continue
            assert not got["rest"] or text.startswith("… ") or "\n…\n" in text or text.endswith(" …"), unit.where
            core = re.sub(r"^… |\n…\n| …$", "\n\n", text).strip()
            if "the rest of this part" in got["rest"]:                             # one part too long: a sentence
                assert re.search(r"[.;,)`*|]\s…$", text), (unit.where, text[-80:])
                continue
            whole = unit.text if unit.first != unit.last else "\n".join(
                [unit.text] + [parts[k].text for k in guide._list_of(parts, unit.first)])
            for b in guide._blocks(core):   # each part given is one of the passage's own, or an item by its sentence
                assert b.text in whole or b.text.endswith(" …") or b.text.endswith(" … |"), (budget, unit.where, b)
            assert not text.rstrip(" …").endswith(":"), (unit.where, text[-120:])


def test_every_pointer_asked_back_gives_its_passage_whole():
    """See also's lines are kelvin_help's to ask back: each unit's line gives that unit, or the list or small section
    it is the opening of, never another passage."""
    for people in (False, True):
        parts, units = corpus(people)
        for unit in units:
            back = guide._asked_back(guide._ref(unit), units)
            assert back is not None and back.first <= unit.first and unit.last <= back.last, guide._ref(unit)
            if unit.first == unit.last and not guide._list_of(parts, unit.first):
                assert back.where == unit.where


def questions():
    """Questions in Kelvin's own words: every topic's title, every place on the map, and the researchers'."""
    return ([t["title"] for t in guide.topics()] + [p.rstrip(" …") for p in guide.portal_index().splitlines()[1:]
                                                     if p.startswith("- ")] + [q for q, _, _ in JOURNEYS.values()])


def test_every_answer_is_one_passage_then_at_most_three_one_line_pointers():
    """kelvin_help's replies: one passage (its pointer line, then its text), the notes a cut or a shortened list
    takes, and at most three See also lines, each a pointer of one line. A stack of four excerpts, each up to 1500
    characters, answered every question before (F099)."""
    for question in questions():
        said = guide.search(question, kit=VIRTUAL)
        if said.startswith("nothing in Kelvin's documentation"):
            continue
        parts = reply(said)
        assert re.match(r"^\[[^\]]+\]", parts["ref"]), (question, parts["ref"])
        assert len(parts["see_also"]) <= 3 and all(p.startswith("- [") for p in parts["see_also"]), question
        assert len(parts["text"]) <= guide.MAX_PASSAGE + 4
        assert len(said) <= guide.MAX_PASSAGE + 1600, (question, len(said))


def test_nothing_about_a_maker_or_program_the_lab_lacks_unless_the_question_names_it():
    """The class of F107: in the simulated lab (no camera, no M Squared, no Zurich, no LabVIEW), no answer to any
    question leads with or points to a passage about one, unless the question names it; with the lab unknown (kit
    None) nothing is left out."""
    parts, units = corpus()
    about = {}
    for u in units:
        about.setdefault(guide._ref(u), set()).update(guide._about(u))
    assert about["[instruments.md › Instruments › Connecting instruments › Through LightField]"] and about[
        "[instruments.md › Instruments › Connecting instruments › PICam's errors in words]"]
    assert about["[portal.md › Using Kelvin › From LabVIEW]"]
    programs = set(guide.PROGRAMS)
    for question in questions():
        got = guide.answer(question, 4, VIRTUAL)
        if got is None:
            continue
        named = guide._kits_in(question) | guide._kits_in(question, guide.PROGRAMS)
        for ref in [got["ref"]] + [p["ref"] for p in got["see_also"]]:   # one maker of it named, and its program
            makers = about[ref] - programs
            assert not makers or makers & named, (question, ref)
            assert not about[ref] & programs - named, (question, ref)
    assert guide.answer("Through LightField", 4, VIRTUAL)["where"].endswith("Through LightField")
    assert guide.answer("PICam's errors in words", 4, None)["where"].endswith("PICam's errors in words")
    # a passage that only compares (`with:`, "as Special Measure's loops") is every lab's
    assert not guide._about(next(u for u in units if u.where.endswith("as Special Measure's loops set several channels")))


def test_every_driver_address_the_docs_name_is_a_kit_and_the_virtual_lab_has_none():
    """KITS is the one table of what a passage is about: every driver address instruments.md names (but the general
    ones: a serial port, a web API, a maker's library, SSH) is one of them, so a new driver's passages are told apart
    as soon as it is added here."""
    text = (DOCS / "instruments.md").read_text(encoding="utf-8")
    schemes = set(re.findall(r"`([a-z][a-z0-9]*)://", text)) - {"serial", "http", "https", "lib", "ssh"}
    assert len(schemes) >= 20
    missing = sorted(s for s in schemes if not guide._kits_in("%s://x" % s))
    assert not missing, missing
    assert not guide._kits_in(" ".join(VIRTUAL))


def test_the_virtual_lab_has_none_of_the_kits():
    from simlab import build_virtual_lab
    lab = build_virtual_lab(seed=1)
    kit = guide.kit(lab)
    assert [line.split()[0] for line in kit] == list(lab.instruments) and not guide._kits_in(" ".join(kit))
    assert all("sim://" in line for line in kit)


# passages for every lab whose rule names a maker as an example after a bold lead, each with a question it answers
GENERAL = {
    "NET libraries and COM objects": "How do I write a card for an instrument that has a .NET library or a COM object?",
    "The makers' installers stay yours": "Does Kelvin install the maker's USB driver, or do I run the installer?",
    "Scans say what is missing": "Does the scan say when a maker's program is installed but its Python package is "
                                 "missing?",
    "The app brings no maker's library": "Does Kelvin bring the makers' libraries with the app?",
    "Not yet verified on hardware": "Which instrument cards are not yet verified on hardware?",
}


def test_a_passage_is_about_what_it_is_headed_by_so_a_general_one_reaches_every_lab():
    """Round 3's review: "**The makers' installers stay yours:** a USB driver or a runtime that needs administrator
    rights (NI-DAQmx, ..." counted as NI's (its opening clause read on past the bold lead into its first example), and
    so did .NET's (Kinesis), Kelvin's own draft cards (attocube) and three more. Each was left out of kelvin_help and
    Help in every lab without that maker: the simulated lab, and a lab with nothing set up yet, where people ask how to
    connect things. A unit is about what its where and its title (topic, bold lead or first sentence) name, nothing
    more, and a general one answers in any lab."""
    for people in (False, True):
        for u in corpus(people)[1]:
            headed = guide._kits_in(u.where + " " + u.title) | guide._kits_in(u.path, guide.PROGRAMS)
            assert guide._about(u) <= headed, (u.where, u.title, sorted(guide._about(u) - headed))
    for title, question in GENERAL.items():
        for kit in (VIRTUAL, [], None):
            assert guide.answer(question, 4, kit)["title"] == title, (question, kit)
            assert guide.lookup(question, 4, kit)["title"] == title, (question, kit)
    drafts = guide.answer("Which cards that come with Kelvin are drafts I have to review?", 4, [])
    assert "Kelvin's own draft cards" in [drafts["title"]] + [p["title"] for p in drafts["see_also"]]


def test_a_passage_about_two_makers_is_kept_where_the_lab_has_one(tmp_path, monkeypatch):
    """Round 3's review: a unit was kept only where the lab or the question had every maker it names, so a rule on an
    ANC300's and an MDT69x's high voltages was kept from a lab with an ANC300, asked by the ANC300's name. Left out
    only where the lab has none of its makers and the question names none: in Kelvin's documentation, then in a page
    of its own whose point names both (small sections, which answer by their headings, kept apart)."""
    anc300 = VIRTUAL + ["piezo attocube/anc300 attocube ANC300 anc300://COM5"]
    assert guide.answer("Does an ANC300's DC offset voltage need approval to rise?", 4, anc300)["title"] == \
        "High voltages are drives"
    (tmp_path / "instruments.md").write_text(
        "# Instruments\n\n## Piezo controllers\n\n"
        "- An ANC300's DC offset and an MDT69x's axis voltages rise only with approval, ramped, and go back to 0 V.\n"
        "- `zhinst://dev1234` for a Zurich Instruments lock-in, through LabOne's Python API.\n"
        "- A stage's position is part of the measurement, inside the limits the lab sets.\n", encoding="utf-8")
    monkeypatch.setattr(guide, "MAP", tmp_path / "no-map.md")
    monkeypatch.setattr(guide, "_folders", lambda: [tmp_path])
    monkeypatch.setattr(guide, "SECTION_MAX", 50)
    both = "An ANC300's DC offset and an MDT69x's axis voltages rise only with approval"
    question = "Does the DC offset voltage need approval to rise?"
    mdt = VIRTUAL + ["xy thorlabs/mdt69xa Thorlabs MDT693A piezo controller serial://COM6"]
    for kit, asked in ((anc300, question), (mdt, question), (VIRTUAL, "Does an MDT693's voltage need approval?"),
                       (None, question)):
        got = guide.answer(asked, 4, kit)
        assert got is not None and both in got["text"], (kit, asked)
    got = guide.answer(question, 4, VIRTUAL)   # neither the lab's nor named
    assert got is None or both not in got["text"]


# makers as people name them, each with the driver address (or card) that is that maker's
EVERYDAY = {"our Zurich MFLI": "zhinst://dev1234", "a Princeton camera": "picam://0", "the M2": "m2://10.0.0.2:39933",
            "an Ocean Optics spectrometer": "seabreeze://1", "an NI DAQ": "nidaq://Dev1",
            "the NI-DAQ card": "nidaq://Dev1", "an ID Quantique time controller": "zmq://10.0.0.3",
            "a Thorlabs piezo controller": "thorlabs/mdt69xa"}


def test_a_question_names_a_maker_in_the_words_people_use():
    """Round 3's review: KITS knew a maker by its driver address and full name only, so in the simulated lab "How do I
    connect our Zurich MFLI lock-in amplifier?" didn't name Zurich Instruments: its passage was left out and "Names
    that differ between installations" led. docs/portal.md says such passages are left out "unless your words name
    them"; the names people use count."""
    for said, address in EVERYDAY.items():
        assert guide._kits_in(said) == guide._kits_in(address) != set(), said
    for question, passage in (("How do I connect our Zurich MFLI lock-in amplifier?",
                               "`zhinst://dev1234` for a Zurich Instruments lock-in"),
                              ("How do I connect our M2 laser?", "`m2://<ip>:<port>` for an M Squared laser")):
        for kit in (VIRTUAL, None):
            assert passage in guide.answer(question, 4, kit)["ref"], (question, kit)


def test_a_bold_headed_paragraph_and_its_list_are_one_answer():
    """"change an instrument's limits" in the portal's Help gave the list's second point ("Changing them") without
    where the dialog is: "**Limits for one instrument.** In Set up…, each instrument has Limits… on its row" heads
    that list, and now leads with it."""
    got = guide.lookup("change an instrument's limits", 4, VIRTUAL)
    assert got["title"] == "Limits for one instrument" and not got["rest"]
    assert got["text"].startswith("**Limits for one instrument.** In **Set up…**, each instrument of your lab has "
                                  "**Limits…** on its row.")
    assert "- **Changing them:**" in got["text"] and "- **Only people:**" in got["text"]


def test_a_list_too_long_to_give_whole_is_each_item_by_its_first_sentence():
    """Auto mode's rules ended at "goes ahead without asking when all of these hold:", its list left off. The list
    comes with it: whole where it fits, else every item by its first sentence, saying so. And the documentation says
    so: it said a passage too long was "cut only between its paragraphs or rows" (round 3's review)."""
    said = reply(guide.search("what does auto mode allow"))   # 0.3.64: a few lines; its pointer asked back, the whole
    assert said["ref"].startswith("[safety.md › Safety › The rules › Auto mode]")
    said = reply(guide.search(said["ref"]))
    assert "when all of these hold:\n- Every drive stays within `auto_fraction`" in said["text"]
    assert "- The lab config doesn't exclude the instrument." in said["text"]
    assert "- Nothing stopped the work since it began" in said["text"] and said["notes"] == [guide.SHORT]
    assert re.search(r"\n- [^\n]*\. …\n", said["text"])                    # an item by its first sentence
    help_line = next(line for line in (DOCS / "portal.md").read_text(encoding="utf-8").splitlines()
                     if line.startswith("- **Help:**"))
    tool_line = next(line for line in (DOCS / "agents.md").read_text(encoding="utf-8").splitlines()
                     if line.startswith("- **Kelvin itself:**"))
    for line in (help_line, tool_line):
        assert "cut only between" not in line, line
        assert "by their first sentence, marked …" in line and "around what matched" in line, line


# ------------------------------------------------------------------ the portal: one way into Help

class _Buttons(HTMLParser):
    """The page's buttons: id -> (attributes, text)."""

    def __init__(self):
        super().__init__()
        self.found, self.at = {}, None

    def handle_starttag(self, tag, attrs):
        if tag == "button" and dict(attrs).get("id"):
            self.at = dict(attrs)["id"]
            self.found[self.at] = [dict(attrs), ""]

    def handle_endtag(self, tag):
        if tag == "button":
            self.at = None

    def handle_data(self, data):
        if self.at:
            self.found[self.at][1] += data


def test_a_help_button_in_the_sidebar_names_itself_and_opens_help():
    """F008, Jordan: no Help or "?" control anywhere; app.js's openHelp had one occurrence, its definition. The
    sidebar's foot has **Help** (a button, named by its text, reached by Tab), above Settings, and it opens Help."""
    page = _Buttons()
    page.feed(HTML)
    attrs, text = page.found["open-help"]
    assert text.strip() == "Help" and attrs["type"] == "button" and attrs.get("aria-haspopup") == "dialog"
    assert "hidden" not in attrs and "aria-label" not in attrs                   # shown, and named by what it says
    foot = HTML[HTML.index('<div class="side-bottom">'):HTML.index("</aside>")]
    assert foot.index('id="open-help"') < foot.index('id="open-settings"')
    assert '$("open-help").addEventListener("click", () => openHelp());' in JS
    # its definition and every way in: the button, and runCommand (/help typed, sent or picked in the / menu); since
    # 0.3.63 a trainee's checklist item and starter open it on their first week (test_r5_words); since 0.3.64 a link of
    # the documentation opens its section there (docLink, test_r6_words)
    assert len(re.findall(r"\bopenHelp\(", JS)) == 6 and 'if (it.name === "help") openHelp(words);' in JS
    assert JS.count('openHelp("Your first week as a trainee")') == 2


def slash():
    """The page's /commands: SLASH_COMMANDS, slashCommand, runCommand, and pickSlash."""
    return (_between(JS, "  // the portal's own, first in the / menu", "  const SLASH = { items: null")
            + _between(JS, "  function pickSlash(it) {", "  function closeSlash()"))


def send():
    """sendMessage as far as a message goes before it is sent (then "sent", or "no model" where needModel opens)."""
    return (re.search(r"  const TYPED_STOP = .*\n", JS).group(0)
            + _between(JS, "  async function sendMessage(text) {", "    if (S.sending) return;")
            + "    if (!$(\"model\").value) { needModel(); return 'no model'; }\n    return 'sent';\n  }\n")


@needs_node
def test_every_way_into_help_opens_it_with_or_without_a_model(tmp_path):
    """F008, F016 (Jordan): "/help" plus Enter opened Settings → Models ("Kelvin's chat needs a model"). Every way in
    calls openHelp, the page's one: /help typed, with no model, with one, while Kelvin answers (never as words added to
    its answer), /help with words (Help searching them), /help picked in the / menu; other / names and messages go
    on as before."""
    out = _node(tmp_path, """
const did = [];
let busy = false;
const S = { sending: false }, ATT = { items: [] };
$("model").value = "";
""" + _scope(slash() + send(), {
        "$": "$", "openHelp": "(q) => did.push('help:' + (q || ''))", "closeSlash": "() => {}", "autosize": "() => {}",
        "updateSend": "() => {}", "hardStop": "() => did.push('stop')", "answeringHere": "() => busy",
        "steerMessage": "(t) => did.push('steer:' + t)", "S": "S", "ATT": "ATT",
        "needModel": "() => did.push('settings')"}, ["sendMessage", "pickSlash", "slashCommand"]) + """
const out = {};
const send = async (label, text) => { did.length = 0; $("input").value = text; const r = await k.sendMessage(text);
  out[label] = { did: did.slice(), left: $("input").value, r }; };
await send("no model", "/help");
await send("spaces, capitals", "  /HELP  ");
await send("with words", "/help change an instrument's limits");
$("model").value = "claude";
await send("a model", "/help");
await send("not a command", "/helpful");
busy = true;
await send("while answering", "/help");
await send("a message while answering", "go on");
busy = false; $("model").value = "";
await send("a message, no model", "hello");
await send("stop", "/stop");
did.length = 0; $("input").value = "/he";
k.pickSlash({ kind: "command", name: "help", description: "" });
out.menu = { did: did.slice(), left: $("input").value };
did.length = 0;
k.pickSlash({ kind: "skill", name: "cool-down", description: "" });
out.skill = { did: did.slice(), left: $("input").value };
out.commands = ["/help", "/help x", "/helpful", "help", "/cool-down"].map((t) => !!k.slashCommand(t));
console.log(JSON.stringify(out));
""")
    for label in ("no model", "spaces, capitals", "a model", "while answering"):
        assert out[label]["did"] == ["help:"] and out[label]["left"] == "", (label, out[label])
    assert out["with words"]["did"] == ["help:change an instrument's limits"]
    assert out["not a command"]["r"] == "sent" and out["not a command"]["did"] == []
    assert out["a message while answering"]["did"] == ["steer:go on"]
    assert out["a message, no model"]["did"] == ["settings"]                 # a message still needs a model
    assert out["stop"]["did"] == ["stop"]
    assert out["menu"] == {"did": ["help:"], "left": ""}
    assert out["skill"] == {"did": [], "left": "/cool-down "}
    assert out["commands"] == [True, True, False, False, False]


@needs_node
def test_the_slash_menu_lists_help_first_even_when_the_skills_cant_be_read(tmp_path):
    """F016: the / menu listed only skills and recipes. /help is first, as the portal's own, whether the skills come
    back or not, and a kept skill named help doesn't stand beside it."""
    code = slash() + _between(JS, "  const SLASH = { items: null", "  function renderSlash() {")
    out = _node(tmp_path, """
let skills = null;
const SLASHED = [];
""" + _scope(code, {"$": "$", "currentProject": "() => ''", "S": "{ incognito: false }",
                    "api": "async () => { if (!skills) throw new Error('offline'); return { items: skills }; }",
                    "closeSlash": "() => {}", "renderSlash": "() => {}", "openHelp": "() => {}",
                    "autosize": "() => {}", "updateSend": "() => {}"}, ["slashMenu", "SLASH"]) + """
const out = [];
const menu = async (typed) => { k.SLASH.items = null; $("input").value = typed; await k.slashMenu();
  out.push(k.SLASH.shown.map((i) => i.kind + ":" + i.name)); };
await menu("/");
skills = [{ kind: "skill", name: "help", description: "mine" }, { kind: "skill", name: "cool-down", description: "" },
          { kind: "recipe", name: "find-gate-peak", description: "" }];
await menu("/");
await menu("/he");
await menu("/co");
console.log(JSON.stringify(out));
""")
    assert out[0] == ["command:help"]
    assert out[1] == ["command:help", "skill:cool-down", "recipe:find-gate-peak"]
    assert out[2] == ["command:help"] and out[3] == ["skill:cool-down"]


@needs_node
def test_send_is_offered_for_help_with_no_model(tmp_path):
    """The send button was greyed with no model, whatever was typed: /help is never sent, so it needs none."""
    code = slash() + _between(JS, "  function updateSend() {", "  // a chat's Stop:")
    out = _node(tmp_path, _scope(code, {"$": "$", "answeringHere": "() => false", "S": "{ sending: false, stopping: new Map() }",
                                        "ATT": "{ items: [] }", "closeSlash": "() => {}", "autosize": "() => {}",
                                        "openHelp": "() => {}"}, ["updateSend"]) + """
$("model").value = "";
const out = {};
for (const t of ["/help", "/help limits", "hello", ""]) { $("input").value = t; k.updateSend(); out[t] = $("send").disabled; }
console.log(JSON.stringify(out));
""")
    assert out == {"/help": False, "/help limits": False, "hello": True, "": True}


@needs_node
def test_help_opens_searching_and_shows_one_answer_then_links_that_open_theirs(tmp_path):
    """openHelp opens the dialog (once), searches the words /help came with, and helpShow draws guide.answer as
    kelvin_help gives it: the passage, whole, a cut's note, then See also links, each opening its passage whole
    (?ref=)."""
    code = (_between(JS, "  // Help, the one way in:", "  // what Help shows for a search")
            + _between(JS, "  async function helpShow(query, where) {", "  function helpSearch() {"))
    answer = {"answer": {"where": "quickstart.md › Quick starts › A first gate sweep with a lock-in",
                         "title": "A first gate sweep with a lock-in", "ref": "[x]", "text": "1. **Instruments.**",
                         "rest": ["Tables", "Excel"], "short": False},
              "see_also": [{"where": "data.md › Plans", "title": "A plan is a short YAML file.",
                            "ref": "[data.md › Plans] A plan is a short YAML file."}]}
    out = _node(tmp_path, """
Element.prototype.scrollIntoView = function () {};
Object.defineProperty(Element.prototype, "childElementCount", { get() { return this.children.filter((c) => c instanceof Element).length; } });
const asked = [];
const h = new Function("document", "Node", %s + "\\nreturn h;")(document, Node);
const dialog = $("help-dialog");
dialog.open = false; dialog.showModal = function () { if (this.open) throw new Error("open twice"); this.open = true; };
$("help-topics").append(h("b", {}, "topics"));
""" % json.dumps(H) + _scope(code, {
        "$": "$", "h": "h", "md": "(t) => t", "renderChecklist": "() => {}",
        "api": "async (u) => { asked.push(u); return u.startsWith('/api/help?q=') ? %s : u.startsWith('/api/help?ref=')"
               " ? { answer: { where: 'data.md › Plans', text: 'whole', rest: [], short: false }, see_also: [] } : {}; }"
               % json.dumps(answer)}, ["openHelp", "helpShow"]) + """
await k.openHelp("change limits");
await tick();
const box = $("help-results");
const out = { open: dialog.open, value: $("help-q").value, focus: document.activeElement === $("help-q"),
              asked: asked.slice(), text: box.textContent };
await k.openHelp();                                  // already open: stays, nothing searched
out.again = asked.slice(out.asked.length);
const link = box.all().find((e) => e.tagName === "BUTTON");
link.click();
await tick();
out.link = { title: link.getAttribute("title"), asked: asked[asked.length - 1], text: box.textContent };
console.log(JSON.stringify(out));
""")
    assert out["open"] and out["value"] == "change limits" and out["focus"]
    assert "/api/help?q=change%20limits" in out["asked"]
    assert "quickstart.md › Quick starts › A first gate sweep with a lock-in" in out["text"]
    assert "Also in this passage: Tables; Excel" in out["text"] and "See also" in out["text"]
    assert out["again"] == ["/api/checklist"]
    assert out["link"]["asked"] == "/api/help?ref=" + "%5Bdata.md%20%E2%80%BA%20Plans%5D%20A%20plan%20is%20a%20short%20YAML%20file."
    assert "whole" in out["link"]["text"] and out["link"]["title"] == "data.md › Plans"
    assert ".help-more {" in CSS


def test_every_word_that_points_at_help_is_true():
    """The checklist's Hide toast said "Help keeps the checklist" with no Help to open; the models' map said "There is
    no Help button"; docs/portal.md had no Help. Each now says where Help is."""
    assert "Help keeps the checklist" not in JS
    assert 'toast("Hidden. Help, at the bottom of the conversation list (or /help), keeps the checklist.")' in JS
    assert "There is no Help button" not in MAP
    assert "**Help** and **Settings**" in MAP and "- **Help** (sidebar, at the bottom; or /help in the message box)" in MAP
    assert "Typing / at the start shows /help (it opens **Help**, never sent to you)" in MAP
    portal = (DOCS / "portal.md").read_text(encoding="utf-8")
    assert "- **Help:** **Help** at the bottom of the conversation list (or `/help`" in portal
    assert "- **Getting started:** a checklist in **Help**" in portal
    names = set(re.findall(r"\*\*(.+?)\*\*", MAP))
    ui = html.unescape(HTML + JS)
    assert {"Help", "See also", "Getting started", "All topics", "Do it"} <= names and all(
        n in ui for n in ("Help", "See also", "Getting started", "All topics", "Do it"))


def test_help_in_the_portal_answers_as_kelvin_help_does_and_leaves_out_what_the_lab_lacks(tmp_path):
    """The portal's search gives guide.answer for people (no models' map), in this lab: Kenji's question gets the
    plan variables passage and no LightField or M Squared; a See also's ref gives its passage whole."""
    pytest.importorskip("starlette")
    pytest.importorskip("mcp")
    from starlette.testclient import TestClient
    from simlab import build_virtual_lab
    from labharness.agent.approval import WebApprover
    from labharness.agent.runtime import LabRuntime
    from labharness.web.app import create_app
    from labharness.web.settings import Settings
    from labharness.web.store import ChatStore
    rt = LabRuntime(build_virtual_lab(seed=1), WebApprover(timeout=5), tmp_path / "data", None)
    settings = Settings(tmp_path / "settings.json")
    client = TestClient(create_app(rt, settings, ChatStore(tmp_path / "chats"), hosts=["testserver"], providers={}))
    headers = {"X-Kelvin-Token": settings.access_key}
    with client:
        r = client.get("/api/help", params={"q": JOURNEYS["Kenji, time zero"][0]}, headers=headers).json()
        assert r["answer"]["where"] == "data.md › Plans, data and reports › Plans" and "delay_ps" in r["answer"]["text"]
        shown = json.dumps(r)
        assert "M Squared" not in shown and "LightField" not in shown and "the portal's map" not in shown
        ref = r["see_also"][0]["ref"]
        whole = client.get("/api/help", params={"ref": ref}, headers=headers).json()
        assert whole["answer"]["ref"] == ref and whole["see_also"] == []
        nothing = client.get("/api/help", params={"q": "zzzz qqqq"}, headers=headers).json()
        assert nothing["answer"] is None and nothing["see_also"] == []
    rt.close_instruments(5)
