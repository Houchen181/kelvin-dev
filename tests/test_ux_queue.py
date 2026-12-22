"""Simulated researchers' findings (2026-12-22) on queue items, the lab's scripts run through Kelvin, and whom a run
is credited to: what a reading says while a script drives, a queued script's narrowed ranges, a script's units, the
script's card, a declined drive's record, the queue's replies and its name."""
import time

import pytest
from test_experiments import approve_everything, wait_until
from test_script_runs import _python, folder, lab, script_runtime, write  # noqa: F401 (fixtures)

HOLDS = """
import time
from kelvin import lab, live, record

def main():
    lab.set("smu.output", "on")
    for v in (1.5, 1.6):
        lab.set("smu.V", v)
        record(V=v, I=lab.get("smu.I"))
    while not live("Go", False):
        time.sleep(0.05)
    lab.set("smu.V", 0)

main()
"""


# ------------------------------------------------------------------ QS1: a reading while a script drives

def test_a_reading_while_a_script_runs_says_what_the_script_set(lab, folder, tmp_path):
    """Alex's case: get_value during a script said 'smu.V = 0 V, read 36 s ago' while the script had it at 1.6 V."""
    write(folder, "holds.py", HOLDS)
    rt = script_runtime(lab, folder, tmp_path, timeout=30)
    person = approve_everything(rt)
    try:
        rt.run_script("holds.py", background=True)
        wait_until(lambda: (rt.live or {}).get("done", 0) >= 2 or rt.queue.state != "running", 60)
        said = rt.get("smu", "V")
        assert said.startswith("smu.V = 1.6 V, set by the run") and "not read now" in said, said
        assert rt._kept("smu")["I"][2] == "measured by the run"
        status = rt.lab_status()
        assert "V 1.6 V* (set by the run" in status, status
        assert rt.reading_now("smu.I")[1] is None                 # a check in the background takes it too
        rt.set_live("Go", True)
        wait_until(lambda: rt.queue.state != "running", 60)
    finally:
        person.set()
