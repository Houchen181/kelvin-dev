"""0.3.64 gap pass, governance: the record a PI and a safety officer can audit. A person's reason with their answer
reaches whoever asked and every record; each run's report says how it was approved (auto mode, who turned it on, the
project envelope in effect); the digest lists what tripped, its sign-offs and every refusal and decline first, never
behind "… 1 more"; a wrong lab owner's PIN is kept with who and for what, never the PIN; a device is found by its
short name; a theory curve is labelled theory and never measured. Each test names its persona and item (round 6)."""
import re
import threading
import time
from pathlib import Path

import pytest

from test_r5_records import GATE, PIN, answering, lab_runtime, run_id

SLOW = ("plan: gate_slow\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 1, step: 0.01}}\nsettle: 2\n"
        "measure: [smu.I]\nafter: {smu.V: 0, smu.output: off}\n")


def events(rt, kind):
    return [e for e in rt.gate.log.events() if e.get("type") == kind]


# ------------------------------------------------------------------ item 1: a person's reason, said back and kept

def test_a_reason_with_a_yes_or_a_no_reaches_the_model_and_every_record(tmp_path):
    """Prof. Adeyemi a/b, Kenji (F130, F201, F299, F311): the reason typed on a card is kept with the answer in the
    record and said to the model in the call's reply, a decline's and now an approval's too, so it never retries
    blindly; the digest and the run report's approvals say it."""
    from labharness.agent.approval import WebApprover
    rt = lab_runtime(tmp_path, WebApprover(timeout=20), user="Prof. Adeyemi")
    try:
        t, done = answering(rt, False, "not above 2 V on this device")
        said = rt.run(GATE)
        t.join(10)
        assert "declined by Prof. Adeyemi" in said and "“not above 2 V on this device”" in said, said
        [ans] = [e for e in events(rt, "answer") if e.get("answer") == "declined"]
        assert ans["reason"] == "not above 2 V on this device"
        rt.gate.heard()
        t, done = answering(rt, True, "watch the leakage")
        said = rt.run(GATE)
        t.join(10)
        heard = rt.gate.heard()   # the server's call says them after the reply (agent/server.py, cancellable)
        assert len(heard) == 1 and "approved by Prof. Adeyemi" in heard[0] and "“watch the leakage”" in heard[0]
        assert rt.gate.heard() == []   # taken once
        run = run_id(said)
        digest = rt.digest("1d")
        assert "“not above 2 V on this device”" in digest and "“watch the leakage”" in digest, digest
        part = rt._collector().run(run, rt._seen_log())
        assert any("“watch the leakage”" in line for _, line in part.events), part.events
    finally:
        rt.close_instruments(5)


def test_a_yes_without_a_reason_adds_nothing_to_the_reply(tmp_path):
    from labharness.agent.approval import WebApprover
    rt = lab_runtime(tmp_path, WebApprover(timeout=20), user="Prof. Adeyemi")
    try:
        rt.gate.heard()
        t, done = answering(rt, True, "")
        rt.run(GATE)
        t.join(10)
        assert rt.gate.heard() == []
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ item 2: how each run was approved

@pytest.mark.parametrize("auto", [True, False])
def test_each_run_report_says_auto_mode_who_and_the_envelope_in_effect(tmp_path, auto):
    """Prof. Adeyemi b, Sam (F127, F306): a run's record, its provenance, the ELN and its report's approvals say the
    approval mode (auto mode with who turned it on and when) and the project envelope in effect: what it let go ahead
    with no card and who set it."""
    rt = lab_runtime(tmp_path, user="Prof. Adeyemi", envelope=True)
    try:
        if auto:
            rt.set_approval_mode("auto", "human (portal)", pin=PIN)
        env = rt.gate.envelope_said()
        assert env.startswith("project envelope "), env
        run = run_id(rt.run(GATE))
        text = rt.run_provenance(run)
        assert env in text, text
        if auto:
            assert re.search(r"auto mode \(Prof\. Adeyemi \(portal\) turned it on at \d\d:\d\d", text), text
        else:
            assert "ask (a person approves every drive increase; auto mode was off)" in text
        part = rt._collector().run(run, rt._seen_log())
        assert any(env in str(v) for v in [part.mode] + list(getattr(part, "modes", []) or [])) or \
            env in str(part.__dict__), "the report's approvals leave out the envelope"
    finally:
        rt.close_instruments(5)


def test_a_run_without_an_envelope_says_none(tmp_path):
    rt = lab_runtime(tmp_path, user="Prof. Adeyemi")
    try:
        run = run_id(rt.run(GATE))
        assert "project envelope" not in rt.run_provenance(run)
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ item 3: the digest a safety officer reads

def stopped_run(rt):
    """A run a person stops partway (aborted), as the portal's Stop does."""
    said = {}
    worker = threading.Thread(target=lambda: said.update(text=rt.run(SLOW)), daemon=True)
    worker.start()
    for _ in range(400):
        if events(rt, "run_start"):
            break
        time.sleep(0.02)
    rt.stop("human (portal)", reason="leak rising")
    worker.join(30)
    return run_id(said["text"])


def test_the_digest_lists_a_stopped_run_and_its_sign_offs_never_behind_more(tmp_path):
    """Sam a/b, Alex b (F141, F215, F139): the run that tripped was the one behind '… 1 more', and the Got it and
    Device checked a safety officer audits were missing. Every run that tripped or stopped is cited; each Got it and
    Device checked is listed first with who and when."""
    rt = lab_runtime(tmp_path, user="Sam Okoro")
    try:
        bad = stopped_run(rt)
        for _ in range(6):
            rt.run(GATE)
        rt.gate.log.write("alarm_ack", by="human (portal)", alarm="a1", text="smu.V tripped at 12.05 V",
                          account="Sam Okoro", channel="portal")
        rt.gate.log.write("device_checked", by="human (portal)", alarm="a1", drives=["smu.V"], account="Sam Okoro",
                          channel="portal")
        digest = rt.digest("1d")
        assert "[run:%s]" % bad in digest, digest
        assert "… 2 more" in digest, digest   # the routine ones are still counted
        first = digest.split("first, what tripped", 1)[1].split("then, in the record's order", 1)[0]
        assert "Sam Okoro (portal) said Got it to the alarm: smu.V tripped at 12.05 V" in first, digest
        assert "Sam Okoro (portal) said the device was checked after the trip of smu.V" in first, digest
    finally:
        rt.close_instruments(5)


def test_a_declined_run_or_queue_and_a_wrong_pin_are_vital_in_the_digest():
    """Sam a (F213, F312): a run's or the queue's card declined, and a wrong PIN, are never cut for routine events; a
    single drive change declined stays routine (a day of them filled the digest: round 5)."""
    from labharness.agent.runtime import digest_vital
    assert not digest_vital({"type": "command", "action": "declined"})
    assert digest_vital({"type": "command", "action": "refused"})
    assert digest_vital({"type": "run_declined"}) and digest_vital({"type": "queue_declined"})
    assert digest_vital({"type": "pin_wrong"})
    assert not digest_vital({"type": "command", "action": "approved"})


# ------------------------------------------------------------------ item 4: a wrong PIN, kept, never the PIN

def test_a_wrong_pin_is_kept_with_who_and_what_and_never_the_pin(tmp_path):
    """Sam b (F315): a wrong PIN at auto mode left no trace. Each wrong try is in the record with who, from where and
    for what, and in the digest; the PIN never is. What was refused stays refused, and the right PIN still works."""
    rt = lab_runtime(tmp_path, user="Sam Okoro")
    try:
        with pytest.raises(PermissionError):
            rt.set_approval_mode("auto", "human (portal)", pin="2486")
        assert not rt.gate.auto
        with pytest.raises(PermissionError):
            rt.set_approval_mode("auto", "human (portal)")   # no PIN: the prompt asking, not a try
        [e] = events(rt, "pin_wrong")
        assert e["what"] == "auto mode on" and e["account"] == "Sam Okoro" and e["left"] == 4, e
        from labharness.agent.runtime import event_line
        line = event_line(e)
        assert "wrong lab owner's PIN, for auto mode on (4 tries left)" in line and "Sam Okoro" in line, line
        assert "2486" not in Path(rt.events_path).read_text(encoding="utf-8")
        assert "wrong lab owner's PIN, for auto mode on" in rt.digest("1d")
        rt.set_approval_mode("auto", "human (portal)", pin=PIN)
        assert rt.gate.auto and len(events(rt, "pin_wrong")) == 1
    finally:
        rt.close_instruments(5)


def test_a_locked_pin_is_kept_too_and_stays_locked(tmp_path):
    """Sam b: tries past the lock are kept as such; even the right PIN waits, as before (the gate never weakens)."""
    rt = lab_runtime(tmp_path, user="Sam Okoro")
    try:
        with rt.pin_for("changing smu limits", "human (portal)"):
            for _ in range(6):
                assert rt.owner.check("0000")
        kept = events(rt, "pin_wrong")
        assert len(kept) == 6 and [bool(e.get("locked")) for e in kept] == [False] * 5 + [True], kept
        assert all(e["what"] == "changing smu limits" for e in kept)
        assert rt.owner.check(PIN) is not None   # locked: even the right PIN waits
        with pytest.raises(PermissionError):
            rt.set_approval_mode("auto", "human (portal)", pin=PIN)
        assert not rt.gate.auto
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ item 5: a device by its short name

def test_a_device_report_finds_a_device_by_its_short_name_and_lists_several(tmp_path):
    """Prof. Adeyemi b (W019, F203): make_report kind device 'D1' read 'no device here (devices: none yet)' beside
    'graphene/hBN D1: 2 runs'. A short name or a part finds the one device; several, or none, are named."""
    rt = lab_runtime(tmp_path, user="Prof. Adeyemi")
    try:
        rt.mount(None, {"id": "D1", "name": "graphene/hBN D1"}, by="human (portal)")
        rt.run(GATE)
        out = rt.make_report(kind="device", device="D1", fmt="pdf")
        assert out.startswith("report: ") and "graphene_hBN_D1" in out.replace("/", "_") or "D1" in out, out
        assert "no device" not in out, out
        assert rt._device_named("GRAPHENE/hbn  d1") == ("graphene/hBN D1", None)
        rt.mount(None, {"id": "D1b", "name": "MoS2 D1"}, by="human (portal)")
        rt.run(GATE)
        out = rt.make_report(kind="device", device="D1", fmt="pdf")
        assert out == "no report: 'D1' fits 2 devices: MoS2 D1, graphene/hBN D1; give its full name", out
        out = rt.make_report(kind="device", device="D7", fmt="pdf")
        assert out == "no report: no device 'D7' (devices: MoS2 D1, graphene/hBN D1)", out
    finally:
        rt.close_instruments(5)


# ------------------------------------------------------------------ item 6: a theory curve is theory

def test_a_theory_curve_is_labelled_theory_and_never_measured(tmp_path):
    """Elena a (W070, F079): her theory curve was listed with a 'Measured' time and 'measured r'. find_runs, the
    catalog's card and the runs report's table and heading say theory, never a time it was measured; it is in no
    trend across runs."""
    from labharness import theory as th
    from labharness.reports.result import across
    rt = lab_runtime(tmp_path, user="Elena Petrova")
    try:
        r1 = run_id(rt.run(GATE))
        f = tmp_path / "theory_cnp.dat"
        f.write_text("vg r\n" + "\n".join("%.2f %.3f" % (i / 10, 900 + 50 * (i / 10)) for i in range(11)) + "\n")
        tr = th.import_file(rt, str(f), "theory_cnp_petrova", "")["run"]
        found = rt.find_runs(since="1d")
        line = next(ln for ln in found.splitlines() if ln.startswith(tr))
        assert "theory: computed, not measured" in line and "imported" not in line, found
        assert "computed r" in found and "measured r" not in found, found
        part = rt._collector().run(tr, rt._seen_log())
        assert part.badge == th.THEORY and part.when == "", (part.badge, part.when)
        other = rt._collector().run(r1, rt._seen_log())
        assert other.badge == "" and other.when
        assert all(tr not in s.runs for s in across([other, part]))
        rep = rt.make_report(runs=[r1, tr], fmt="pdf")
        assert rep.startswith("report: "), rep
    finally:
        rt.close_instruments(5)
