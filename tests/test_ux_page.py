"""Ten simulated researchers on the portal page, lab_status, kelvin_help and the docs (2026-12-22), kept fixed:
kelvin_help ranks the passage about the question first, not the longest one that names its words, and sends a
question about the lab as it is now to lab_status."""
from labharness import guide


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
    assert stop.startswith("[safety.md › Safety › The rules]") and "stop" in stop.lower()[:300]


def test_a_question_about_the_lab_now_is_sent_to_lab_status():
    found = guide.search("Is auto mode on right now?")
    assert found.startswith("lab_status says how the lab is now")
    assert found.split("\n\n")[1].startswith("[safety.md › Safety › The rules › Auto mode]")   # not Settings → Models
    assert guide.search("are the outputs on?").startswith("lab_status says")
    assert guide.search("what does auto mode allow").startswith("[safety.md › Safety › The rules › Auto mode]")
    assert guide.search("how do I turn auto mode on").startswith("[")                  # how it works: the docs alone
