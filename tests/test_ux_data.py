"""Data tools, imports, units in values, run lookup and tool arguments: what ten simulated researchers ran into on the
virtual lab (2026-12-22), kept fixed. A legacy log in kOhm drawn in Ω and found as a resistance; a value typed with
its unit; run.data in run_python before anything else; a tool's unknown argument said, not dropped; a chain's named
reading as a column; a chain recorded for a device that isn't mounted; an imported run dated by its file; 'last'
for every run tool; an import's notes once each; 'off' kept as the plan said it; export_run's event; a power in dBm
in a measurement chain."""
import re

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
    return re.search(r" as run (\S+): ", out).group(1)   # not the newest id: two made in one second sort by name


# ------------------------------------------------------------------ D8: Ohm, kOhm and Ω are one unit

def test_a_legacy_log_in_kohm_is_drawn_in_ohms_and_found_as_a_resistance(rt, tmp_path):
    """The importer keeps a header's unit as written (kOhm, Ohm), and plotting knew only Ω: "kOhm can't be shown in
    Ω", "Ohm can't be shown in kOhm", and the curves "in different units (Ohm, Ω)" when they weren't; find_runs
    quantity resistance missed the kOhm import."""
    us = imported(rt, tmp_path, "US_partner_log_B7.csv", US_LOG)
    old = imported(rt, tmp_path, "collab_2009_film_B7_RT.csv", OHM_LOG)
    r = "resistance"   # each column by its own name since 0.3.62, the file's only where two files share one
    _, text = datatools.plot_runs(rt, [{"run": us, "x": "temperature", "y": r, "unit": "Ω"}])
    assert "%s (Ω)" % r in text and "y from 501.6 Ω to 614 Ω" in text, text   # 0.5016 to 0.6140 kOhm
    temp = "temperature"   # T (K): not t, Kelvin's own clock's name
    _, text = datatools.plot_runs(rt, [{"run": old, "x": temp, "y": "r", "unit": "kOhm"}])
    assert "(kΩ)" in text and "y from 0.4" in text, text   # asked as kOhm, spelled as kΩ
    _, text = datatools.plot_runs(rt, [{"run": old, "x": temp, "y": "r"},
                                       {"run": us, "x": "temperature", "y": r, "unit": "Ω"}])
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


# ------------------------------------------------------------------ D5: a chain for a device that isn't mounted

CHAIN = {"excitation": {"source": "lockin.amplitude", "form": "rms", "series_resistor": 10e6},
         "readings": {"lockin.X": {"gain": 100, "name": "R_xx"}}}


def test_a_chain_recorded_for_a_device_not_mounted_says_so(rt):
    """measurement_chain for B7 said "every run of it from now on carries it" with nothing mounted, and the next run
    had no chain; update_sample state mounted changed no mount either."""
    out = rt.measurement_chain("B7", CHAIN)
    assert out.startswith("recorded the measurement chain of B7; its runs carry it; B7 is not mounted: runs go under "
                          "it once it is (the Lab panel's Sample), or when a plan names it (device: B7):"), out
    said = rt.update_sample("B7", state="mounted")
    assert said.startswith("kept: ") and "note: its state is a note; B7 is not mounted" in said, said
    rt.mount(None, {"id": "b7", "name": "B7"})
    assert "every run of it from now on carries it" in rt.measurement_chain(chain=CHAIN)
    assert "not mounted" not in rt.update_sample(state="mounted")
    assert "every run of it from now on carries it" in rt.measurement_chain("setup", CHAIN)


# ------------------------------------------------------------------ D6: a power in dBm in a measurement chain

def test_a_chains_excitation_in_dbm_is_a_power_not_asked_as_peak_or_rms(rt):
    """measurement_chain {excitation: {source: vna.power, attenuation_dB: 70}} was "say whether vna.power is rms,
    peak, peak-to-peak or dc": a power has no such form. Its attenuation is kept as written; a current is never
    worked out from it, nor a voltage's attenuation taken silently."""
    from labharness.chain import excitation_current
    out = rt.measurement_chain("setup", {"excitation": {"source": "vna.power", "attenuation_dB": 70}})
    assert out.startswith("recorded the measurement chain of the setup"), out
    assert "excitation: vna.power, a power, attenuated by 70 dB before the sample" in out
    kept = rt.measurement_chain("setup")
    assert "a power, attenuated by 70 dB" in kept
    from labharness.chain import Chains
    chain = Chains(rt.data_dir).get(None, None)["chain"]
    assert chain["excitation"] == {"source": "vna.power", "form": "power", "attenuation_dB": 70.0}
    assert excitation_current(chain, lambda k: -20.0) is None
    said = rt.measurement_chain("setup", {"excitation": {"source": "lockin.amplitude"}})
    assert said.startswith("not recorded: say whether lockin.amplitude is rms, peak"), said   # a voltage still asks
    said = rt.measurement_chain("setup", {"excitation": {"source": "lockin.amplitude", "form": "rms",
                                                         "attenuation_dB": 20}})
    assert said == "not recorded: attenuation_dB goes with a power (a source in dBm or W); say a voltage's " \
                   "attenuator in notes"


def test_a_chains_form_power_is_its_sources_unit_never_a_word_against_it(rt):
    """form power on lockin.amplitude (in V) was recorded as "a power": no current was worked out from it, so no run
    had R_xx, and nothing said why. vna.power (in dBm) with form rms and an attenuation_dB was refused as
    "attenuation_dB goes with a power (a source in dBm or W)", which it is: the form was the mistake."""
    readings = {"lockin.X": {"gain": 1, "name": "R_xx"}}
    said = rt.measurement_chain("setup", {"excitation": {"source": "lockin.amplitude", "form": "power"},
                                          "readings": readings})
    assert said.startswith("not recorded: lockin.amplitude is in V, not a power; say whether lockin.amplitude is "
                           "rms, peak, peak-to-peak or dc (form)"), said
    said = rt.measurement_chain("setup", {"excitation": {"source": "vna.power", "form": "rms", "attenuation_dB": 70}})
    assert said == "not recorded: vna.power is in dBm, a power, with no rms, peak or dc to say: leave form out"
    assert rt.measurement_chain("setup", {"excitation": {"source": "laser.power", "form": "dc"}}) == \
        "not recorded: laser.power is in mW, a power, with no rms, peak or dc to say: leave form out"
    said = rt.measurement_chain("setup", {"excitation": {"source": "vna.power", "form": "power",
                                                         "attenuation_dB": 70}})
    assert "excitation: vna.power, a power, attenuated by 70 dB before the sample" in said, said
    from labharness.chain import parse
    assert parse({"excitation": {"source": "gone.power", "form": "power"}}, lambda k: "")["excitation"] == \
        {"source": "gone.power", "form": "power"}   # a source not in this lab: as written


# ------------------------------------------------------------------ D4: a chain's named reading as a column

SWEEP = "plan: gate_sweep\nsetup: {lockin.amplitude: 0.05, smu.output: on}\nsweep: {smu.V: {from: 0, to: 2, " \
        "points: 21}}\nmeasure: [lockin.X, smu.I]\nafter: {smu.V: 0}"


def test_a_chains_named_reading_is_a_column_of_the_run(rt):
    """The chain named lockin.X R_xx, and the run's plots and assessment showed R_xx, but fit_run y R_xx was "no
    column 'R_xx'", and look_at column lockin.X found no chart (it is titled R_xx): people wrote lockin.X / 1e-8 by
    hand, risking the wrong current."""
    rt.mount(None, {"id": "d3", "name": "D3"})
    rt.measurement_chain(chain=CHAIN)   # 50 mV rms through 10 MΩ: 5 nA; gain 100
    assert "done" in rt.run(SWEEP)
    run_id = rt.pick_runs(last=1)[-1]
    from labharness import rundata
    x = rundata.columns(rt._run_dir(run_id)).numbers["lockin.X"]
    _, text = datatools.fit_run(rt, run_id, "linear", x="smu.V", y="R_xx", keep=False)
    assert "linear fit" in text and "not fitted" not in text, text
    src = datatools.Source(rt, run_id)
    r, unit = src.values("R_xx")
    assert unit == "Ω" and np.allclose(r, x / 100 / 5e-9)
    assert np.allclose(src.values("R_xx / 1000")[0], x / 100 / 5e-9 / 1000)
    _, caption = datatools.plot_runs(rt, [{"run": run_id, "x": "smu.V", "y": "R_xx", "unit": "kΩ"}])
    assert "R_xx (kΩ) vs smu.V (V)" in caption, caption
    assert "R_xx over 21 points" in rt.compute(run_id, "R_xx")
    for column in ("lockin.X", "R_xx"):
        png, said = rt.look(run_id, column=column)
        assert png is not None and "R_xx" in said, said
    assert rt.look(run_id, column="lockin.Y")[1] == "%s measured lockin.X, smu.I, not lockin.Y" % run_id


def test_get_run_data_and_analyze_run_take_the_chains_named_reading(rt):
    """analyze_run column lockin.X said "R_xx has a peak", but column R_xx was "unknown column 'R_xx' (have:
    lockin.X, ...)"; get_run_data columns R_xx was "unknown columns R_xx", and where R_xx > 5000 "no column 'R_xx'",
    where fit_run, plot_runs, compute and look_at took it."""
    rt.mount(None, {"id": "d3", "name": "D3"})
    rt.measurement_chain(chain=CHAIN)   # 50 mV rms through 10 MΩ: 5 nA; gain 100
    assert "done" in rt.run(SWEEP)
    run_id = rt.pick_runs(last=1)[-1]
    by_x, by_name = rt.analyze(run_id, column="lockin.X"), rt.analyze(run_id, column="R_xx")
    assert by_name == by_x and "R_xx" in by_name and "unknown column" not in by_name, by_name
    assert rt.analyze(run_id, column="R_yy") == "unknown column 'R_yy' (have: lockin.X, smu.I, R_xx)"
    from labharness import rundata
    x = rundata.columns(rt._run_dir(run_id)).numbers["lockin.X"]
    out = rt.run_data(run_id, ["smu.V", "lockin.X", "R_xx"], max_rows=50).split("\n")
    assert out[1] == "smu.V,lockin.X,R_xx" and len(out) == 23, out
    assert [float(line.split(",")[2]) for line in out[2:]] == pytest.approx(x / 100 / 5e-9, rel=1e-9)
    assert "R_xx" in rt.run_data(run_id, max_rows=2).split("\n")[1].split(",")   # among all the run's columns
    big = int((x / 100 / 5e-9 > 60).sum())   # the peak's top: 29 to 97 Ω
    assert 0 < big < 21
    said = rt.run_data(run_id, ["smu.V", "R_xx"], where="R_xx > 60")
    assert said.split("\n")[0] == "%s: 21 rows; %d where R_xx > 60" % (run_id, big), said


# ------------------------------------------------------------------ D7: an imported run dated by its file

def test_an_imported_log_is_found_and_reported_by_when_it_was_measured(rt, tmp_path):
    """The 2009 file's run "started" at its import, the date only in a note: find_runs until 2020 found nothing, and
    the report's runs table said "Measured Dec 22 2026". Its id and started stay the import's (the newest run is the
    one just imported); measured_at is the file's first date and time."""
    old = imported(rt, tmp_path, "collab_2009_film_B7_RT.csv", OHM_LOG)
    us = imported(rt, tmp_path, "US_partner_log_B7.csv", US_LOG)
    assert rt.pick_runs(last=1) == [us]
    assert "measured_at: '2009-03-14T23:40:00.000'" in rt.describe_run(old)
    found = rt.find_runs(until="2020-01-01")
    assert old in found and us not in found, found
    assert "measured 2009-03-14 23:40, imported " in found
    found = rt.find_runs(since="2021-03-01", until="2021-03-31")
    assert us in found and old not in found, found
    assert rt._collector().run(old, []).when == "Mar 14 2009, 23:40"


def test_a_run_imported_before_runs_kept_measured_at_is_dated_by_its_note(rt, tmp_path, monkeypatch):
    """Okafor's logs, imported before runs kept measured_at, were still found and reported by the import's date:
    find_runs until 2020 found nothing, describe_run had no measured_at and the report said Measured Dec 22 2026. The
    first date was in the import's note ("date and time, as seconds from 2009-03-14 23:40:00"): the catalog, the card
    and the reports read it from there, x's first."""
    from labharness import imports, rundata
    real = imports.table_from_rows

    def undated(*args, **kwargs):   # as the importer was: the date only in its note
        table = real(*args, **kwargs)
        table.started = None
        return table
    monkeypatch.setattr(imports, "table_from_rows", undated)
    old = imported(rt, tmp_path, "collab_2009_film_B7_RT.csv", OHM_LOG)
    assert "measured_at" not in rundata.meta(rt._run_dir(old))
    found = rt.find_runs(until="2020-01-01")
    assert old in found and "measured 2009-03-14 23:40, imported " in found, found
    assert "measured_at: '2009-03-14T23:40:00.000'" in rt.describe_run(old)
    assert rt._collector().run(old, []).when == "Mar 14 2009, 23:40"
    note = "a.csv: %s, as seconds from %s"
    meta = {"imported": ["a.csv"], "warnings": ["a.csv: text column left out: c",
                                                note % ("stamp", "2021-03-09 23:45:00"),
                                                note % ("date", "2019-03-02 23:52:00+01:00")]}
    assert rundata.measured_at(meta, "date") == "2019-03-02T23:52:00.000+01:00"   # x's own, before another column's
    assert rundata.measured_at(meta) == "2021-03-09T23:45:00.000"
    assert rundata.measured_at(dict(meta, imported=None)) == ""   # a run Kelvin measured: when it started


# ------------------------------------------------------------------ D11: an import's notes

def test_an_imports_notes_are_said_once_and_a_text_columns_odd_rows_by_place(rt, tmp_path):
    """describe_run listed each of an import's notes twice (its warnings, and its analysis' issues, which carry
    them); a status column with one warning among its OKs was only "text column left out: status" (its words still
    never reach the model: the rows are said by place); stage_position_mm and lockin_X_V had no unit."""
    us = imported(rt, tmp_path, "US_partner_log_B7.csv", US_LOG)
    card = rt.describe_run(us)
    issues = card.split("\nissues:")[1].split("\nfile:")[0]
    assert issues.count("text column left out: status") == 1 and issues.count("as seconds from") == 1, card
    assert "US_partner_log_B7.csv: 1 of 12 rows of status holds other text than the rest: point i=7 (data row 8) " \
           "(read it in the file)" in " ".join(card.split())   # (the card's YAML folds long lines)
    assert "WARN" not in card and "He level" not in card
    out = rt.import_data(str(tmp_path / "US_partner_log_B7.csv"))
    assert "WARN" not in out and "data row 8" in out
    (tmp_path / "delay_scan_1.csv").write_text("stage_position_mm,lockin_X_V\n9.000,3.0e-07\n9.050,7.4e-07\n"
                                               "9.100,1.1e-06\n9.150,1.4e-06\n", encoding="utf-8")
    from labharness import imports
    t = imports.read(tmp_path / "delay_scan_1.csv")
    assert (t.x_key, t.x_unit) == ("stage_position", "mm") and t.columns["delay_scan_1.lockin_x"][0] == "V"
    for header, unit in [("Vg_min", ""), ("photon_counts", ""), ("R_A", ""), ("B_T", "T"), ("time_sec", "s"),
                         ("R_kOhm", "kOhm")]:   # a name's own last word stays the name's
        assert imports.split_unit(header)[1] == unit, header


def test_a_one_letter_unit_after_an_underscore_is_a_words_never_a_symbols_index(tmp_path):
    """V_g,R_s,n_s,V_T,sample_T (a sheet resistance, a 2DEG's sheet density, a threshold voltage, the sample's
    temperature) imported as fet.r in s (a time), fet.n in s, fet.v in T (a field) and fet.sample in T, without a
    word. A one-letter unit after an _ is read after the symbol it is the unit of (B_T), or after a word, never T
    there (T is a temperature's symbol too); a unit of two letters or more, as before."""
    from labharness import imports
    for header, split in [("R_s", ("R_s", "")), ("n_s", ("n_s", "")), ("V_T", ("V_T", "")), ("f_T", ("f_T", "")),
                          ("R_K", ("R_K", "")), ("rho_s", ("rho_s", "")), ("sample_T", ("sample_T", "")),
                          ("mxc_T", ("mxc_T", "")), ("stage_position_mm", ("stage_position", "mm")),
                          ("lockin_X_V", ("lockin_X", "V")), ("heater_W", ("heater", "W")), ("time_s", ("time", "s")),
                          ("sample_K", ("sample", "K")), ("B_T", ("B", "T")), ("T_K", ("T", "K")),
                          ("Vg_mV", ("Vg", "mV")), ("f_GHz", ("f", "GHz")), ("R_kOhm", ("R", "kOhm"))]:
        assert imports.split_unit(header) == split, header
    (tmp_path / "fet.csv").write_text("V_g,R_s,n_s,V_T,sample_T\n0,100,1e15,0.5,4.2\n1,110,2e15,0.5,4.3\n"
                                      "2,120,3e15,0.5,4.4\n", encoding="utf-8")
    t = imports.read(tmp_path / "fet.csv")
    assert {k: u for k, (u, _) in t.columns.items()} == {"fet.r_s": "", "fet.n_s": "", "fet.v_t": "",
                                                         "fet.sample_t": ""}


def test_a_temperatures_t_is_temperature_never_t_beside_kelvins_own(rt, tmp_path):
    """collab_2009_film_B7_RT.csv's T (K) was collab_2009_film_b7_rt.t, and get_run_data showed it beside Kelvin's own
    t (each point's time, 0 on every row of an import). A T in K, mK or °C is temperature; Gamry's T, in seconds,
    stays t."""
    old = imported(rt, tmp_path, "collab_2009_film_B7_RT.csv", OHM_LOG)
    # Date,Time: named for its clock, a column beside the cooldown's T, its x (0.3.62), and no clock of zeros
    assert rt.run_data(old, max_rows=3).split("\n")[1] == "i,temperature,time,r"
    (tmp_path / "cool.csv").write_text("T (K),R (Ohm)\n300,100\n200,80\n100,60\n", encoding="utf-8")
    from labharness import imports
    t = imports.read(tmp_path / "cool.csv")
    assert (t.x_key, t.x_unit, list(t.columns)) == ("temperature", "K", ["cool.r"])
    assert [imports.header_key("T", u, "y") for u in ("mK", "°C", "s", "")] == ["temperature", "temperature", "t", "t"]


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


# ------------------------------------------------------------------ D16: off as the plan said it

def test_a_list_settings_off_is_kept_as_off_in_the_plan_as_it_ran(rt):
    """after: {tc.heater_range: off}: the instrument went to off, but the plan as it ran said "tc.heater_range: false"
    (YAML reads a bare off as false)."""
    import yaml
    from labharness import rundata
    plan = ("plan: warm\nsetup: {tc.heater_range: low, smu.output: on}\nsweep: {smu.V: {from: 0, to: 0.1, points: 2}}\n"
            "measure: [smu.I]\nafter: {smu.V: 0, tc.heater_range: off, smu.output: off}")
    assert "done" in rt.run(plan)
    kept = yaml.safe_load(rundata.load(rt._run_dir(rt.pick_runs(last=1)[-1]), with_rows=False).plan_text)
    assert kept["after"] == {"smu.V": 0, "tc.heater_range": "off", "smu.output": False}   # a switch stays one
    assert kept["setup"]["tc.heater_range"] == "low"


# ------------------------------------------------------------------ D18: export_run's event

def test_export_runs_event_names_the_run_and_its_files(rt):
    """recent_events after export_run said "agent: wrote  (None runs)": the line read an RO-Crate's fields."""
    from labharness.agent.runtime import event_line
    assert "done" in rt.run(IV)
    run_id = rt.pick_runs(last=1)[-1]
    datatools.export_run(rt, run_id, "csv")
    e = [e for e in rt.gate.log.events() if e.get("type") == "export"][-1]
    assert event_line(e).endswith("Kelvin's AI: exported %s: data.csv" % run_id), event_line(e)
    assert "exported %s" % run_id in rt.events(5)
