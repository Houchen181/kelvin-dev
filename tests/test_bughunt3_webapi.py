"""Bug hunt 3, the portal's web API and chat loop: a second opinion stays with the answer it reviewed, a chat's rename
or folder never saves a stale copy over a turn, a phone never names a folder on the Kelvin computer, a refused
Settings save changes nothing, settings saved from two threads at once both land, and a few requests a person can
send by the page's own ways get a 4xx, never a 500."""
import json
import threading
import time

import pytest

pytest.importorskip("starlette")
pytest.importorskip("mcp")

from starlette.testclient import TestClient  # noqa: E402

from simlab import build_virtual_lab, demo_envelope  # noqa: E402
from labharness.agent.approval import WebApprover  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from labharness.web import app as appmod  # noqa: E402
from labharness.web.app import create_app  # noqa: E402
from labharness.web.settings import Settings  # noqa: E402
from labharness.web.store import ChatStore  # noqa: E402
from test_compare import bot, say  # noqa: E402
from test_web import Scripted, client_for, stream_turn  # noqa: E402


@pytest.fixture
def parts(tmp_path):
    """As on a lab computer: Kelvin's own folder (settings, chats) apart from the folders people choose for chats."""
    lab = build_virtual_lab(seed=1)
    home = tmp_path / "Kelvin"
    return (LabRuntime(lab, WebApprover(timeout=5), tmp_path / "data", demo_envelope(lab)),
            Settings(home / "settings.json"), ChatStore(home / "chats"))


def verdict(v, problem):
    return say(json.dumps({"verdict": v, "findings": [{"problem": problem, "severity": "high", "confidence": 0.9,
                                                      "evidence": "get_run_data"}]}))


def answers(store, chat_id):
    """Each answer's words, with its second opinion's first finding (None: it has none)."""
    out = []
    for m in store.load(chat_id)["messages"]:
        if m.get("role") == "assistant":
            r = m.get("review")
            out.append((m["blocks"][0]["text"], r["findings"][0]["problem"] if r else None))
    return out


def in_thread(fn):
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", fn()))
    t.start()
    return t, out


# ------------------------------------------------------------------ chat-1: a second opinion and the answer it reviewed

def test_a_second_opinion_stays_with_the_answer_it_reviewed_when_the_chat_moved_on(parts):
    """The reviewer takes its time; the person asks something else meanwhile, and Kelvin answers. The opinion is on
    the first answer, so it is kept there, never under the newer one (nor handed to the model as that one's)."""
    runtime, settings, store = parts
    main = bot("main", [say("ANSWER A: the peak is at 3 mm."), say("ANSWER B: the sample is graphene."), say("ok")])
    rev = bot("rev", [verdict("disagree", "the peak is at 1 mm, not 3 mm")])
    rev.delay = 1.0
    client, headers = client_for(parts, {"main": main, "rev": rev})
    with client:
        cid = client.post("/api/chats", json={"model": "main:m1"}, headers=headers).json()["id"]
        stream_turn(client, headers, cid, "where is the peak?", "main:m1")
        t, out = in_thread(lambda: client.post("/api/chats/%s/review" % cid, json={"model": "rev:m1"},
                                               headers=headers))
        time.sleep(0.3)   # the reviewer is reading answer A
        stream_turn(client, headers, cid, "what is the sample?", "main:m1")
        t.join()
        assert out["r"].status_code == 200
        assert answers(store, cid) == [("ANSWER A: the peak is at 3 mm.", "the peak is at 1 mm, not 3 mm"),
                                       ("ANSWER B: the sample is graphene.", None)]
        stream_turn(client, headers, cid, "thanks", "main:m1")
        assert not main.prompts[-1][-1].startswith("<second_opinion")   # never given as answer B's


def test_a_second_opinion_that_comes_while_the_chat_answers_is_kept(parts):
    """The reviewer finishes while a turn answers in the chat: kept once that turn has saved its own copy of the chat,
    never written before it, where the turn's save would wipe it out."""
    runtime, settings, store = parts
    main = bot("main", [say("ANSWER A: the peak is at 3 mm."), say("ANSWER B: the sample is graphene.")])
    rev = bot("rev", [verdict("disagree", "the peak is at 1 mm, not 3 mm")])
    rev.delay = 0.8
    client, headers = client_for(parts, {"main": main, "rev": rev})
    with client:
        cid = client.post("/api/chats", json={"model": "main:m1"}, headers=headers).json()["id"]
        stream_turn(client, headers, cid, "where is the peak?", "main:m1")
        main.delay = 2.0   # answer B takes longer than the reviewer
        t, out = in_thread(lambda: client.post("/api/chats/%s/review" % cid, json={"model": "rev:m1"},
                                               headers=headers))
        time.sleep(0.3)
        stream_turn(client, headers, cid, "what is the sample?", "main:m1")
        t.join()
        assert out["r"].status_code == 200
    assert answers(store, cid) == [("ANSWER A: the peak is at 3 mm.", "the peak is at 1 mm, not 3 mm"),
                                   ("ANSWER B: the sample is graphene.", None)]


def test_a_recheck_that_comes_while_the_chat_answers_is_kept(parts):
    runtime, settings, store = parts
    main = bot("main", [say("ANSWER A: the width is 0.2 mm."), say("ANSWER B: fine.")])
    rev = bot("rev", [verdict("disagree", "the width is 0.4 mm")])
    other = bot("other", [say(json.dumps({"results": [{"finding": 1, "holds": True, "evidence": "fwhm 0.4 mm"}]}))])
    other.delay = 0.8
    client, headers = client_for(parts, {"main": main, "rev": rev, "other": other})
    with client:
        cid = client.post("/api/chats", json={"model": "main:m1"}, headers=headers).json()["id"]
        stream_turn(client, headers, cid, "how wide is it?", "main:m1")
        assert client.post("/api/chats/%s/review" % cid, json={"model": "rev:m1"}, headers=headers).status_code == 200
        main.delay = 2.0
        t, out = in_thread(lambda: client.post("/api/chats/%s/review" % cid, json={"model": "other:m1",
                                                                                     "recheck": True}, headers=headers))
        time.sleep(0.3)
        stream_turn(client, headers, cid, "and now?", "main:m1")
        t.join()
        assert out["r"].status_code == 200 and out["r"].json()["rechecked"] == "Other m1"
    first = next(m for m in store.load(cid)["messages"] if m.get("role") == "assistant")
    assert first["review"]["rechecked"] == "Other m1"


# ------------------------------------------------------------------ chat-2: a rename or a folder, and a turn meanwhile

def test_a_chats_folder_chosen_while_a_turn_runs_keeps_the_turn(parts, tmp_path, monkeypatch):
    """A folder on a slow share takes its time to check; a turn that runs and ends meanwhile (the phone, another tab,
    Kelvin continuing the chat) stays in the chat."""
    runtime, settings, store = parts
    main = bot("main", [say("first answer"), say("SECOND ANSWER")])
    own = appmod.writable_folder

    def slow(path):   # a network share answering slowly
        time.sleep(1.0)
        return own(path)
    monkeypatch.setattr(appmod, "writable_folder", slow)
    client, headers = client_for(parts, {"main": main})
    with client:
        cid = client.post("/api/chats", json={"model": "main:m1"}, headers=headers).json()["id"]
        stream_turn(client, headers, cid, "hello", "main:m1")
        t, out = in_thread(lambda: client.patch("/api/chats/" + cid, json={"folder": str(tmp_path / "share" / "runs")},
                                                headers=headers))
        time.sleep(0.3)
        stream_turn(client, headers, cid, "second question", "main:m1")
        t.join()
        assert out["r"].status_code == 200
        assert [m.get("text") for m in out["r"].json()["messages"] if m["role"] == "user"] == ["hello",
                                                                                               "second question"]
    saved = store.load(cid)
    assert [m["blocks"][0]["text"] for m in saved["messages"] if m["role"] == "assistant"] == ["first answer",
                                                                                              "SECOND ANSWER"]
    assert saved["folder"] == str(tmp_path / "share" / "runs")


def test_a_chats_rename_read_before_a_turn_ended_keeps_the_turn(parts, monkeypatch):
    runtime, settings, store = parts
    main = bot("main", [say("first answer"), say("SECOND ANSWER")])
    own = store.load
    slow = {"next": False}

    def load(chat_id):   # the rename's read of the chat, whose answer is held up a moment (a busy computer)
        data = own(chat_id)
        if slow["next"]:
            slow["next"] = False
            time.sleep(1.0)
        return data
    monkeypatch.setattr(store, "load", load)
    client, headers = client_for(parts, {"main": main})
    with client:
        cid = client.post("/api/chats", json={"model": "main:m1"}, headers=headers).json()["id"]
        stream_turn(client, headers, cid, "hello", "main:m1")
        slow["next"] = True
        t, out = in_thread(lambda: client.patch("/api/chats/" + cid, json={"title": "Peaks"}, headers=headers))
        time.sleep(0.3)
        stream_turn(client, headers, cid, "second question", "main:m1")
        t.join()
        assert out["r"].status_code == 200
    saved = own(cid)
    assert saved["title"] == "Peaks"
    assert [m["blocks"][0]["text"] for m in saved["messages"] if m["role"] == "assistant"] == ["first answer",
                                                                                              "SECOND ANSWER"]


# ------------------------------------------------------------------ sec-1: a phone never names a folder on the computer

def test_a_phone_never_names_a_chats_folder_on_the_kelvin_computer(parts, tmp_path):
    """A phone may chat, but the folder a chat reads and writes in is chosen on the Kelvin computer, as the data
    folder and a backup's are: a phone naming one is refused (403), and the chat keeps its folder."""
    runtime, settings, store = parts
    private = tmp_path / "private"
    private.mkdir()
    (private / "thesis-draft.txt").write_text("UNPUBLISHED", encoding="utf-8")
    guard = create_app(runtime, settings, store, hosts=["testserver"], providers={"scripted": Scripted([])})
    owner = {"X-Kelvin-Token": settings.access_key}
    with TestClient(guard) as local:
        guard.remote.port = 8771                       # as if the network listener were running
        phone = TestClient(guard, base_url="http://192.168.1.50:8771")
        _, token = guard.remote.issue("Ana's phone", "control", "ios-ana")
        P = {"X-Kelvin-Token": token}
        chat = phone.post("/api/chats", json={"model": "scripted:m1"}, headers=P)
        assert chat.status_code == 200                 # a phone starts a chat as ever
        cid = chat.json()["id"]
        r = phone.patch("/api/chats/" + cid, json={"folder": str(private)}, headers=P)
        assert r.status_code == 403 and "Kelvin computer" in r.json()["error"]
        r = phone.patch("/api/chats/" + cid, json={"folder": None}, headers=P)
        assert r.status_code == 403
        assert "folder" not in store.load(cid)
        r = phone.post("/api/chats", json={"model": "scripted:m1", "folder": str(private)}, headers=P)
        assert r.status_code == 403
        assert phone.patch("/api/chats/" + cid, json={"title": "From the phone"}, headers=P).status_code == 200
        # the Kelvin computer's own browser still chooses it
        r = local.patch("/api/chats/" + cid, json={"folder": str(private)}, headers=owner)
        assert r.status_code == 200 and r.json()["folder"] == str(private)


# ------------------------------------------------------------------ settings-1: a refused save changes nothing

def test_a_refused_settings_save_changes_nothing(parts):
    """The page sends the whole form at once; one field that can't work refuses the save, and the fields before it
    are not applied either: Cancel then leaves Settings as it was."""
    runtime, settings, store = parts
    client, headers = client_for(parts, {"scripted": Scripted([])})
    with client:
        before = client.get("/api/settings", headers=headers).json()["settings"]
        body = {"answer_words": "1500", "learn": "off", "literature": "off", "idle_off": "off",
                "report_kinds": "scan,device",   # the page sends it with every save (settingsBody)
                "smtp_host": "smtp.uni.edu", "smtp_port": "587a", "smtp_to": "me@uni.edu"}
        r = client.post("/api/settings", json=body, headers=headers)
        assert r.status_code == 400 and "port" in r.json()["error"]
        after = client.get("/api/settings", headers=headers).json()["settings"]
        for key in ("answer_words", "learn", "literature", "idle_off", "email"):
            assert after[key] == before[key], key
        settings.remember_folder(None)   # any later save writes only what was saved
        disk = json.loads(settings.path.read_text(encoding="utf-8"))
        assert not {"answer_words", "learn", "literature", "idle_off", "smtp_host"} & set(disk)
        r = client.post("/api/settings", json=dict(body, smtp_port="2525"), headers=headers)   # put right: all of it
        assert r.status_code == 200
    assert settings.get("literature") == "off" and settings.get("smtp_host") == "smtp.uni.edu"
    assert settings.get("smtp_port") == "2525" and settings.get("report_kinds") == "scan,device"


def test_settings_that_are_no_object_are_refused(tmp_path):
    s = Settings(tmp_path / "settings.json")
    for bad in ([], None, "x", 3):
        with pytest.raises(ValueError):
            s.update(bad)
    with pytest.raises(ValueError):   # a host that can't work, with the address given in the same save
        s.update({"smtp_to": "me@uni.edu", "smtp_host": "not a host"})
    assert s.get("smtp_to") is None
    s.update({"smtp_host": "smtp.uni.edu", "smtp_to": "me@uni.edu"})
    assert s.get("smtp_host") == "smtp.uni.edu" and s.get("smtp_to") == "me@uni.edu"


# ------------------------------------------------------------------ settings-2: two saves at once

def test_settings_saved_from_two_threads_at_once_both_land(tmp_path):
    """The portal's loop saves (a phone seen, a Settings save) while a worker thread does (the lab changed by a chat's
    tool: set_switched_off). On Windows the two once shared settings.tmp, and one save failed (WinError 32)."""
    s = Settings(tmp_path / "settings.json")
    s.update({"instructions": "x" * 3000})
    errors = []

    def hammer(fn):
        for _ in range(150):
            try:
                fn()
            except Exception as e:   # noqa: BLE001 - counted
                errors.append("%s: %s" % (type(e).__name__, e))
    a = threading.Thread(target=hammer, args=(lambda: s.set_switched_off("Lab", ["smu"]),))
    b = threading.Thread(target=hammer, args=(lambda: s.set_hands_on({"by": "Ana", "since": "now"}),))
    a.start(), b.start()
    a.join(), b.join()
    assert errors == []
    disk = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert disk["instruments_off"] == {"Lab": ["smu"]} and disk["hands_on"]["by"] == "Ana"
    assert not list(tmp_path.glob("*.tmp"))


# ------------------------------------------------------------------ input-1: a 4xx, never a 500

def test_a_folder_for_a_new_chat_in_a_project_deleted_meanwhile_is_a_404(parts, tmp_path):
    """Another tab (or the phone) deleted the project; the folder chosen for a new chat in it says so, and nothing is
    kept: not the project's folder, nor this person's last folder."""
    runtime, settings, store = parts
    client, headers = client_for(parts, {"scripted": Scripted([])})
    with client:
        p = client.post("/api/projects", json={"name": "Gone soon"}, headers=headers).json()
        assert client.delete("/api/projects/" + p["id"], headers=headers).status_code == 200
        r = client.post("/api/folder", json={"path": str(tmp_path / "f1"), "project": p["id"]}, headers=headers)
        assert r.status_code == 404
        r = client.post("/api/folder", json={"path": None, "project": p["id"]}, headers=headers)
        assert r.status_code == 404
    assert settings.get("last_folder") is None and settings.recent_folders == []


def test_a_queue_position_that_is_no_number_is_a_400(parts):
    client, headers = client_for(parts, {"scripted": Scripted([])})
    with client:
        r = client.post("/api/queue", json={"op": "add", "text": "plan: x\nsweep: {}\n", "position": "second"},
                        headers=headers)
        assert r.status_code == 400


def test_an_attached_pdf_whose_pages_are_no_number_still_goes(parts):
    runtime, settings, store = parts
    main = bot("main", [say("Read it.")])
    client, headers = client_for(parts, {"main": main})
    with client:
        cid = client.post("/api/chats", json={"model": "main:m1"}, headers=headers).json()["id"]
        pdf = store.put_media(cid, b"%PDF-1.4 a paper", "pdf")
        text = store.put_media(cid, b"the paper's text", "txt")
        with client.stream("POST", "/api/chats/%s/turn" % cid, json={
                "text": "read this", "model": "main:m1",
                "attachments": [{"file": pdf, "name": "paper.pdf", "text": text, "pages": "many"}]},
                headers=headers) as r:
            assert r.status_code == 200
            list(r.iter_lines())
