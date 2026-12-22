"""Data tools, imports, units in values, run lookup and tool arguments: what ten simulated researchers ran into on the
virtual lab (2026-12-22), kept fixed. A legacy log in kOhm drawn in Ω and found as a resistance; a value typed with
its unit; run.data in run_python before anything else; a tool's unknown argument said, not dropped; a chain's named
reading as a column; a chain recorded for a device that isn't mounted; an imported run dated by its file; 'last'
for every run tool; an import's notes once each; 'off' kept as the plan said it; export_run's event; a power in dBm
in a measurement chain."""
import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("h5py")

from labharness import ScriptedApprover, datatools  # noqa: E402
from labharness.agent.runtime import LabRuntime  # noqa: E402
from simlab import build_virtual_lab  # noqa: E402

US_LOG = "Timestamp,Temperature [K],Resistance [kOhm],Status\n" + "".join(
    "03/09/2021 11:%02d:00 PM,%.2f,%.4f,%s\n" % (45 + k, 250 - 5 * k, 2.985 / (1 + (250 - 5 * k) / 50.5),
                                                 "WARN: He level low" if k == 7 else "OK") for k in range(12))
OHM_LOG = "Date,Time,T (K),R (Ohm),Comment\n" + "".join(
    "2009-03-14,23:%02d:00,%.3f,%.2f,%s\n" % (40 + 2 * k, 300 - 20 * k, 2950 / (1 + (300 - 20 * k) / 48),
                                             "start cooldown" if k == 0 else "") for k in range(10))


@pytest.fixture
def rt(tmp_path):
    return LabRuntime(build_virtual_lab(seed=1), ScriptedApprover([True] * 200), tmp_path / "data")


def imported(rt, tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    out = rt.import_data(str(path))
    assert out.startswith("imported "), out
    return rt.pick_runs(last=1)[-1]


# ------------------------------------------------------------------ D8: Ohm, kOhm and Ω are one unit

def test_a_legacy_log_in_kohm_is_drawn_in_ohms_and_found_as_a_resistance(rt, tmp_path):
    """The importer keeps a header's unit as written (kOhm, Ohm), and plotting knew only Ω: "kOhm can't be shown in
    Ω", "Ohm can't be shown in kOhm", and the curves "in different units (Ohm, Ω)" when they weren't; find_runs
    quantity resistance missed the kOhm import."""
    us = imported(rt, tmp_path, "US_partner_log_B7.csv", US_LOG)
    old = imported(rt, tmp_path, "collab_2009_film_B7_RT.csv", OHM_LOG)
    r = "us_partner_log_b7.resistance"
    _, text = datatools.plot_runs(rt, [{"run": us, "x": "us_partner_log_b7.temperature", "y": r, "unit": "Ω"}])
    assert "%s (Ω)" % r in text and "y from 501.6 to 614" in text, text   # 0.5016 to 0.6140 kOhm
    _, text = datatools.plot_runs(rt, [{"run": old, "x": "collab_2009_film_b7_rt.t", "y": "collab_2009_film_b7_rt.r",
                                        "unit": "kOhm"}])
    assert "(kOhm)" in text and "y from 0.4" in text, text
    _, text = datatools.plot_runs(rt, [{"run": old, "x": "collab_2009_film_b7_rt.t", "y": "collab_2009_film_b7_rt.r"},
                                       {"run": us, "x": "us_partner_log_b7.temperature", "y": r, "unit": "Ω"}])
    assert "different units" not in text, text
    found = rt.find_runs(quantity="resistance")
    assert us in found and old in found, found


# ------------------------------------------------------------------ D26: a value written with its unit

def test_a_sweep_written_with_units_runs_in_its_settings_units(rt):
    """'9 mm', '2.82 GHz' and '1V' were refused as "needs from, to and a nonzero step or points", which named no
    field and no unit. A setting's own unit or an SI prefix of it converts; any other says the field and the unit."""
    delay = "plan: delay\nsweep: {stage.position: {from: 9 mm, to: 11 mm, step: 50 um}}\nmeasure: [lockin.X]\n"
    assert rt.validate(delay).startswith("ok: delay, 41 points")
    odmr = ("plan: odmr\nsetup: {mw.power: -20 dBm}\nsweep: {mw.frequency: {from: 2.82 GHz, to: 2920 MHz, points: "
            "101}}\nmeasure: [counter.rate]\n")
    assert rt.validate(odmr).startswith("ok: odmr, 101 points")
    assert rt.validate(delay.replace("9 mm", "9 V")) == "invalid plan: sweep.stage.position.from: '9 V' isn't a " \
                                                         "number in mm"
    assert rt.validate(delay.replace("9 mm", "nine")) == "invalid plan: sweep.stage.position.from: 'nine' isn't " \
                                                         "a number in mm"
    assert rt.queue_add(delay.replace("50 um", "0.5 mm")).startswith("added plan delay")
    import yaml
    kept = yaml.safe_load(rt.queue.items[0].text)["sweep"]["stage.position"]   # kept as numbers in mm
    assert kept == {"from": 9.0, "to": 11.0, "step": 0.5}
    from labharness import scanedit
    parts = scanedit.to_parts(yaml.safe_load("plan: iv\nsweep: {smu.V: {from: 0, to: 1, points: 11}}\n"
                                             "measure: [smu.I]\n"))
    parts["loops"][0]["to"] = "1V"                                   # as typed in the portal's editor
    check = rt.scan_check(parts)
    assert check["loads"] and check["problems"] == [] and check["points"] == 11, check


def test_set_value_takes_a_value_with_its_unit_and_still_checks_the_limits(lab, make_gate):
    """set_value laser.power '0.02 W' was "needs a number" (the card's unit is mW). ParamSpec.coerce is on the gate's
    path: what it converts is held to the lab's limits as any number is."""
    gate, approver = make_gate([True])
    r = gate.set("laser", "power", "0.06 W")   # 60 mW: the lab allows [0, 50]
    assert r.action == "refused" and "60 mW is outside the lab config's limits" in r.message, r.message
    assert approver.requests == []
    r = gate.set("laser", "power", "0.02 W")
    assert r.ok and lab.read("laser", "power") == pytest.approx(20.0), r.message
    r = gate.set("laser", "power", "2 V")
    assert r.action == "refused" and "power needs a number in mW, got '2 V'" in r.message
    assert gate.set("stage", "position", "12000 um").ok and lab.read("stage", "position") == pytest.approx(12.0)


# ------------------------------------------------------------------ D1: run.data in run_python, first

IV = "plan: iv\nsetup: {smu.output: on}\nsweep: {smu.V: {from: 0, to: 0.2, points: 3}}\nmeasure: [smu.I]\n" \
     "after: {smu.V: 0}"


def test_run_python_reads_run_data_units_and_meta_before_anything_else(rt):
    """run.data, run.units, run.meta and run.fits were {} until keys() or run[key] read the run: run.data['smu.V']
    was a KeyError, and run.units {}, as the tool's own description says to use them."""
    assert "done" in rt.run(IV)
    run_id = rt.pick_runs(last=1)[-1]
    code = ("print(sorted(run.units.items()))\nprint(run.data['smu.V'].tolist())\nprint(run.meta['plan'], "
            "len(run.fits))")
    _, text = datatools.run_python(rt, code, [run_id])
    assert "('smu.I', 'A')" in text and "('smu.V', 'V')" in text, text
    assert "[0.0, 0.1, 0.2]" in text and "iv 0" in text, text


# ------------------------------------------------------------------ D3: an argument a tool doesn't take

def test_an_argument_a_tool_doesnt_take_is_said_and_nothing_is_done(rt):
    """export_eln {run_id} (it takes runs) exported the latest run; annotate {flag, note} (it takes text) kept the
    flag without the comment: the MCP server dropped what it didn't know, without a word."""
    pytest.importorskip("mcp")
    import anyio
    from mcp import Client
    from labharness.agent.server import build_server
    assert "done" in rt.run(IV)
    run_id = rt.pick_runs(last=1)[-1]

    async def main():
        out = []
        async with Client(build_server(rt)) as client:
            for name, args in [("annotate", {"run_id": run_id, "flag": "bad", "note": "gate leaked"}),
                               ("export_eln", {"run_id": run_id}), ("describe_run", {"run_id": run_id})]:
                r = await client.call_tool(name, args)
                out.append((r.is_error, "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")))
        return out
    annotated, eln, described = anyio.run(main)
    assert annotated == (True, "Error executing tool annotate: unknown argument 'note' (annotate takes: run_id, text, "
                               "flag, tags, corrects); nothing was done")
    assert eln[0] and "unknown argument 'run_id' (export_eln takes: runs, day, last)" in eln[1]
    assert not described[0] and "[bad]" not in described[1]   # the flag wasn't kept without its comment


# ------------------------------------------------------------------ D2: 'last' for every run tool

def test_every_tool_that_reads_a_run_takes_last(rt):
    """compute, describe_run, get_trace and get_run_data said "no run 'last' (see list_runs)", where look_at,
    fit_run and plot_runs took it. Now any tool's run_id 'last' is the latest run the caller may see, said by its
    id."""
    pytest.importorskip("mcp")
    import anyio
    from mcp import Client
    from labharness.agent.server import build_server
    assert "done" in rt.run(IV)
    run_id = rt.pick_runs(last=1)[-1]

    async def main():
        out = {}
        async with Client(build_server(rt)) as client:
            for name, args in [("compute", {"run_id": "last", "expression": "max(smu.V)"}),
                               ("describe_run", {"run_id": "last"}), ("get_run_data", {"run_id": "last"})]:
                r = await client.call_tool(name, args)
                out[name] = "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")
        return out
    said = anyio.run(main)
    assert said["compute"].startswith("max(smu.V) = 0.2"), said["compute"]
    assert said["describe_run"].startswith("run: %s" % run_id), said["describe_run"]
    assert "no run" not in said["get_run_data"] and "0.1" in said["get_run_data"], said["get_run_data"]
