"""Report from a lab's PC (2026-12-09, Kelvin 0.3.56, LightField 6.19.3): asked to "load experiment 7", the agent set
the camera's address to lightfield://experiment 7, and Kelvin passed the name to LightField's Load as it was. The saved
file is Experiment7.lfe. LightField 6 doesn't answer False for a name it doesn't have: its automation host
(AddInProcess.exe) died of an unhandled System.IO.FileNotFoundException, and Kelvin saw only "Failed to read from an IPC
Port: The pipe has been ended", four times over, as the agent tried again unchanged and made up a cause.

Kelvin now checks the name against the experiments LightField has saved before it loads one: the same name in another
case, or with other spaces and punctuation, is the saved one, said in the log and the identity; a name that fits none
is never passed to LightField, and the error lists what is saved and what it may be. When LightField's automation dies
meanwhile all the same, the error says LightField's own last words, from Windows' Application log (makererrors)."""
import sys
import time

import pytest

from labharness import builtin_registry, lightfield, makererrors
from labharness.adapters import AdapterError
from labharness.lightfield import LightFieldCamera

from test_lightfield import FakeLightField

SAVED = ["Experiment1", "Experiment7", "PL spectra"]
CRASH = "Failed to read from an IPC Port: The pipe has been ended."


class LightField619(FakeLightField):
    """LightField 6.19: it lists its saved experiments, and its Load of one it doesn't have kills its automation."""

    def __init__(self, listing=True):
        super().__init__()
        experiment, self.loads = self.experiment, []

        def load(name):
            self.loads.append(name)
            if name not in SAVED:   # LightField 6.19's add-in host dies; Kelvin's end of the link says so
                raise RuntimeError(CRASH)
            experiment.Name = name
            return True
        experiment.Load = load
        if listing:
            experiment.GetSavedExperiments = lambda: list(SAVED)


@pytest.fixture(autouse=True)
def no_folder(monkeypatch):
    monkeypatch.setattr(lightfield, "experiments_folder", lambda: None)   # not this computer's own LightField


def card():
    return builtin_registry().get("princeton/lightfield")


def test_experiment_7_is_experiment7_as_lightfield_saved_it():
    lf = LightField619()
    cam = LightFieldCamera("camera", card(), "lightfield://experiment 7", module=lf)
    assert lf.loads == ["Experiment7"]                                    # never the name as the person wrote it
    assert cam.identity() == "Teledyne Princeton Instruments,LightField,Experiment7"
    lf = LightField619()
    LightFieldCamera("camera", card(), "lightfield://EXPERIMENT7", module=lf)
    assert lf.loads == ["Experiment7"]


def test_a_name_lightfield_has_not_saved_is_never_loaded_and_says_what_is():
    lf = LightField619()
    with pytest.raises(AdapterError) as missing:
        LightFieldCamera("camera", card(), "lightfield://Experiment 9", module=lf)
    assert lf.loads == [] and lf.disposed                                 # LightField never asked; let go of
    assert str(missing.value) == (
        "camera: LightField has no saved experiment 'Experiment 9'; did you mean Experiment7 or Experiment1? (saved: "
        "Experiment1, Experiment7, PL spectra). Kelvin didn't ask LightField to load it (LightField 6 stops its "
        "automation on a name it doesn't have): use lightfield://<the name as saved>, or save the experiment in "
        "LightField first")
    with pytest.raises(AdapterError) as none:
        LightFieldCamera("camera", card(), "lightfield://Raman", module=LightField619())
    assert "no saved experiment 'Raman' (saved: Experiment1, Experiment7, PL spectra)" in str(none.value)


def test_without_lightfields_own_list_its_experiments_folder_says_what_is_saved(tmp_path, monkeypatch):
    (tmp_path / "Experiment7.lfe").write_text("<experiment/>", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("", encoding="utf-8")
    monkeypatch.setattr(lightfield, "experiments_folder", lambda: str(tmp_path))
    lf = LightField619(listing=False)
    LightFieldCamera("camera", card(), "lightfield://experiment 7", module=lf)
    assert lf.loads == ["Experiment7"]
    lf = LightField619(listing=False)
    with pytest.raises(AdapterError) as missing:
        LightFieldCamera("camera", card(), "lightfield://Experiment1", module=lf)
    assert lf.loads == [] and "(saved: Experiment7)" in str(missing.value)


def test_when_lightfields_automation_dies_its_own_last_words_are_said(monkeypatch):
    """Kelvin can't tell what is saved (no list, no folder): the name goes to Load, as before, and when LightField's
    automation dies, Windows' log says why."""
    asked = []

    def said(programs, since, run=None):
        asked.append((tuple(programs), since))
        return "System.IO.FileNotFoundException: Could not find file 'C:\\Users\\user\\Documents\\LightField\\" \
               "Experiments\\experiment 7.lfe'."
    monkeypatch.setattr(makererrors, "said", said)
    lf = LightField619(listing=False)
    began = time.time()
    with pytest.raises(AdapterError) as died:
        LightFieldCamera("camera", card(), "lightfield://experiment 7", module=lf)
    assert str(died.value) == (
        "camera: LightField couldn't load the experiment 'experiment 7' (%s); LightField's automation stopped: "
        "System.IO.FileNotFoundException: Could not find file 'C:\\Users\\user\\Documents\\LightField\\Experiments\\"
        "experiment 7.lfe'." % CRASH)
    [(programs, since)] = asked
    assert "AddInProcess.exe" in programs and since >= began - 1
    monkeypatch.setattr(makererrors, "said", lambda programs, since, run=None: "")
    with pytest.raises(AdapterError) as quiet:
        LightFieldCamera("camera", card(), "lightfield://experiment 7", module=LightField619(listing=False))
    assert str(quiet.value).endswith("LightField's automation stopped (Windows' log names no error)")


# ------------------------------------------------------------------ Windows' Application log (makererrors)

EVENTS = b"""<Events>
<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System><Provider Name='.NET Runtime'/>
<EventID Qualifiers='0'>1026</EventID><TimeCreated SystemTime='2026-12-09T04:13:49.1234567Z'/></System><EventData>
<Data>Application: AddInProcess.exe&#xD;&#xA;Framework Version: v4.0.30319&#xD;&#xA;Description: The process was
terminated due to an unhandled exception.&#xD;&#xA;Exception Info: System.IO.FileNotFoundException: Could not find file
'C:\\Users\\user\\Documents\\LightField\\Experiments\\experiment 7.lfe'.&#xD;&#xA;   at System.IO.__Error.WinIOError(Int32,
System.String)&#xD;&#xA;   at PrincetonInstruments.LightField.UISystemManager.ValidateSessionCore()</Data></EventData></Event>
<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System><Provider Name='Application Error'/>
<EventID Qualifiers='0'>1000</EventID><TimeCreated SystemTime='2026-12-09T04:13:49.5Z'/></System><EventData>
<Data>AddInProcess.exe</Data><Data>4.8.9032.0</Data><Data>5f0c3e2b</Data><Data>KERNELBASE.dll</Data><Data>10.0.19041.1</Data>
<Data>2f4f5a7a</Data><Data>e0434352</Data><Data>0000000000034f99</Data><Data>3b2c</Data></EventData></Event>
<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System><Provider Name='Application Error'/>
<EventID Qualifiers='0'>1000</EventID><TimeCreated SystemTime='2026-12-09T04:10:00Z'/></System><EventData>
<Data>Teams.exe</Data><Data>1.0</Data><Data>0</Data><Data>ntdll.dll</Data><Data>1</Data><Data>0</Data>
<Data>c0000005</Data></EventData></Event>
</Events>"""


def test_windows_log_says_what_the_program_died_of():
    seen = []

    def run(args, timeout):
        seen.append(args)
        return EVENTS
    found = makererrors.recent(("AddInProcess.exe",), 1765253600.0, run=run)
    assert [e["id"] for e in found] == [1026, 1000]                       # Teams' crash isn't LightField's
    assert makererrors.said(("addinprocess.exe",), 1765253600.0, run=run) == (
        "System.IO.FileNotFoundException: Could not find file 'C:\\Users\\user\\Documents\\LightField\\Experiments\\"
        "experiment 7.lfe'.")
    assert makererrors.words(found[1]) == "AddInProcess.exe crashed in KERNELBASE.dll (exception code 0xe0434352)"
    args = seen[0]
    assert args[:3] == ["wevtutil", "qe", "Application"] and "/f:xml" in args
    assert "EventID=1026 or EventID=1000 or EventID=1001" in args[-1] and "TimeCreated[@SystemTime>=" in args[-1]
    assert makererrors.recent(("x.exe",), 0.0, run=lambda a, t: b"not xml") == []
    assert makererrors.recent(("x.exe",), 0.0, run=lambda a, t: (_ for _ in ()).throw(OSError("no"))) == []
    assert makererrors.link_ended(CRASH) and not makererrors.link_ended("the camera timed out")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own Application log")
def test_windows_own_log_is_read_without_an_administrator():
    started = time.monotonic()
    assert makererrors.recent(("kelvin-test-no-such-program.exe",), time.time() - 3600) == []
    assert time.monotonic() - started < makererrors.LOOK_S
