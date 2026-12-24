"""A data package other programs and repositories read (phase 5 of the ELN plan; asked for 2026-11-07: "Kelvin's data
saving protocol and experimental procedure recording should follow the practice of modern ELN/LIMS system").

An RO-Crate (https://w3id.org/ro/crate/1.1), zipped: runs and what goes with them, each file as Kelvin keeps it,
described in ro-crate-metadata.json (JSON-LD, schema.org terms):
- runs/<id>/: run.h5 with its seal (run.h5.sha256), derived.h5 and notes.jsonl; each run a CreateAction (who, when,
  on which sample, with Kelvin, following which procedure version) whose result is its run.h5 (sha256, uuid, the
  quantities it measured with their units as UCUM codes); a run computed by run_python's code with that code
  (made_by.py, SoftwareSourceCode, its SHA-256; the action's instrument, the runs it read its object), and an
  imported run with the copies of the files it was read from (source/, each with its SHA-256);
- figures/: the figures drawn from them, each with its record (isBasedOn its runs);
- notebook/: entries with every version and signature (author: the person; contributor: the AI that drafted it);
- samples/: the samples' records (what each came from); procedures/: the procedure versions the runs followed.
Kelvin writes it by code from what it keeps. It stays in the data folder's exports/: nothing leaves the computer
unless a person sends it (to Zenodo, an institutional repository, another ELN)."""
from __future__ import annotations

import json
import re
import shutil
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from . import notebook, rundata, runnotes
from ._version import __version__

CONTEXT = "https://w3id.org/ro/crate/1.1/context"
LICENSES = {"cc-by-4.0": "https://creativecommons.org/licenses/by/4.0/",
            "cc0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
            "cc-by-sa-4.0": "https://creativecommons.org/licenses/by-sa/4.0/"}


def ucum(unit: str) -> str:
    """A unit as UCUM writes it (µV as uV, Ω as Ohm, °C as Cel, dBm as dB[mW])."""
    u = str(unit or "").strip()
    for a, b in (("µ", "u"), ("μ", "u"), ("Ω", "Ohm"), ("°C", "Cel"), ("dBm", "dB[mW]"), ("°", "deg")):
        u = u.replace(a, b)
    return u


def _file(crate: Path, rel: str, kind: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    p = crate / rel
    out: Dict[str, Any] = {"@id": rel, "@type": kind, "name": p.name, "contentSize": str(p.stat().st_size)}
    if p.suffix == ".h5":
        out["encodingFormat"] = "application/x-hdf5"
    elif p.suffix in (".json", ".jsonl"):
        out["encodingFormat"] = "application/json"
    elif p.suffix == ".png":
        out["encodingFormat"] = "image/png"
    elif p.suffix == ".yaml":
        out["encodingFormat"] = "application/yaml"
    elif p.suffix == ".py":
        out["encodingFormat"] = "text/x-python"
    elif p.suffix.lower() in (".csv", ".tsv", ".txt", ".dat"):
        out["encodingFormat"] = "text/csv" if p.suffix.lower() == ".csv" else "text/plain"
    out.update(extra or {})
    return out


def _headline(folder: Path, rt: Any, rec: Any, action: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The run's headline (its RunResult's, as its reports give it) as a PropertyValue its CreateAction resulted in,
    beside its run.h5; none where it has none (stopped, flagged, nothing found)."""
    try:
        from .reports.result import of_run
        head = of_run(folder, getattr(rt, "lab", None), rec).headline
    except Exception:   # the crate goes on with the run as kept
        return []
    if head is None:
        return []
    node: Dict[str, Any] = {"@id": "#result-%s" % folder.name, "@type": "PropertyValue", "name": head.name,
                            "propertyID": head.reading, "description": "%s (%s)" % (head.line, head.source),
                            "unitText": head.unit, "unitCode": ucum(head.unit)}
    if head.value is not None:
        node["value"] = head.value
    if head.error is not None:   # one standard error, as Kelvin's fits give it
        node["valueReference"] = {"@type": "PropertyValue", "name": "standard error", "value": head.error,
                                  "unitCode": ucum(head.unit)}
    action["result"] = [action["result"], {"@id": node["@id"]}]
    return [node]


def _computed_code(crate: Path, folder: Path, meta: Dict[str, Any], rel: str, graph: List[Dict[str, Any]],
                   parts: List[Dict[str, str]]) -> List[str]:
    """A computed run's code (made_by.py, kept beside it when run_python's output was imported) into the crate as
    its SoftwareSourceCode, with the SHA-256 Kelvin recorded before it ran: the crate held only run.h5, and the code
    that made the numbers was left behind (Priya, F022). Returns the code's ids in the crate."""
    ids = []
    for _, name, c in [k for k in rundata.kept_beside(folder, meta) if k[0] == "code"]:
        shutil.copyfile(str(folder / name), str(crate / "runs" / folder.name / name))
        r = "runs/%s/%s" % (folder.name, name)
        graph.append(_file(crate, r, ["File", "SoftwareSourceCode"], {
            "programmingLanguage": "Python", "sha256": c.get("sha256"), "about": {"@id": rel},
            "description": "the code run_python ran to compute %s, from runs %s" % (
                folder.name, ", ".join(c.get("runs") or []) or "none")}))
        parts.append({"@id": r})
        ids.append(r)
    return ids


def _source_copies(crate: Path, folder: Path, meta: Dict[str, Any], rel: str, graph: List[Dict[str, Any]],
                   parts: List[Dict[str, str]]) -> None:
    """An imported run's copies of the files it was read from (source/), each with its SHA-256 as it was read."""
    for _, copy, s in [k for k in rundata.kept_beside(folder, meta) if k[0] == "source"]:
        (crate / "runs" / folder.name / "source").mkdir(exist_ok=True)
        shutil.copyfile(str(folder / copy), str(crate / "runs" / folder.name / copy))
        r = "runs/%s/%s" % (folder.name, copy)
        graph.append(_file(crate, r, "File", {"sha256": s.get("sha256"), "about": {"@id": rel},
                                              "description": "the file %s was imported from (%s)%s" % (
                                                  folder.name, s.get("file"), ", measured %s" % s["measured_at"]
                                                  if s.get("measured_at") else "")}))
        parts.append({"@id": r})


def build(rt: Any, runs: Iterable[str] = (), entries: Iterable[str] = (), figures: Iterable[str] = (),
          samples: Iterable[str] = (), title: str = "", license: str = "", orcid: str = "") -> Dict[str, Any]:
    """Write the crate as exports/crate-<time>.zip in the data folder: {"path", "files", "bytes", "runs"}.
    KeyError/ValueError: a run, entry or figure that isn't here."""
    from .derivations import find_figure
    from .procedures import ProcedureBook
    from .provenance import card_events, importer_of, operator_account, run_cards
    from .samples import SampleBook
    # the record, as the chat may see it (the ELN's), for each run's card: who approved it is its operator; only what
    # its cards and people are read by (card_events), taken once for every run it packages
    events = card_events(getattr(rt, "seen_events", lambda es: es)(rt.gate.log.events()))
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    exports = Path(rt.data_dir) / "exports"
    crate = exports / ("crate-%s" % stamp)   # made once what it packages is known and may be seen
    graph: List[Dict[str, Any]] = []
    parts: List[Dict[str, str]] = []
    people: Dict[str, Dict[str, Any]] = {}
    ais: Dict[str, Dict[str, Any]] = {}
    sample_names: List[str] = [str(s) for s in samples if str(s).strip()]
    procs: Dict[str, int] = {}

    def person(name: Optional[str]) -> Optional[Dict[str, str]]:
        if not name:
            return None
        pid = ("https://orcid.org/" + orcid.strip()) if orcid.strip() and name == getattr(rt, "user", None) \
            else "#person-" + name
        people.setdefault(pid, {"@id": pid, "@type": "Person", "name": name})
        return {"@id": pid}

    def ai_of(ai: Any) -> Optional[Dict[str, str]]:
        """The AI that wrote it, named as every record names it (approval.ai_text: "Kelvin's AI", with its model where
        Kelvin knows it), its id without spaces: the crate's "#ai-an agent over MCP" beside provenance's "Kelvin's AI"
        (Hana, round 5, F270)."""
        from .agent.approval import MCP_AGENT, ai_text
        if not isinstance(ai, dict) or not ai.get("model"):
            return None
        model = str(ai["model"])
        aid = "#ai-" + (re.sub(r"[^\w.-]+", "-", model).strip("-") if model != MCP_AGENT else "kelvins-ai")
        ais.setdefault(aid, {"@id": aid, "@type": "SoftwareApplication", "name": ai_text(ai), "description": (
            "the AI that wrote it, through Kelvin's tools: %s" % ("an agent over MCP, whose model Kelvin doesn't know"
                                                                   if model == MCP_AGENT else "the model %s" % model))})
        return {"@id": aid}

    wanted = list(dict.fromkeys(str(r) for r in runs if str(r).strip()))
    kept_entries = notebook.read(rt.data_dir)
    sees = getattr(rt, "may_see", lambda marks: True)   # the asking chat's view: unshared work stays inside it
    for eid in entries:
        e = kept_entries.get(str(eid))
        if e is None or not sees(notebook.marks(e)):   # another project's confidential entry is no entry here
            raise KeyError("no entry %s" % eid)
        wanted += [r for r in notebook.latest(e).get("runs") or [] if r not in wanted]
    figure_records = []
    for name in figures:
        path, record = find_figure(Path(rt.data_dir) / "figures", str(name))
        for s in record.get("runs") or []:   # a figure of runs the chat may not see is no figure here
            try:
                rt._run_dir(s["run"])
            except KeyError:
                raise KeyError("no figure %s" % name) from None
        figure_records.append((path, record))
        wanted += [s["run"] for s in record.get("runs") or [] if s["run"] not in wanted]
    folders = [rt._run_dir(rid) for rid in wanted]   # KeyError for one the chat may not see, before anything is made
    crate.mkdir(parents=True, exist_ok=False)
    run_files: Dict[str, str] = {}
    sourced: List[str] = []   # the runs computed runs were made from
    for d in folders:
        rec = rundata.load(d, with_rows=False)
        meta = rec.meta
        target = crate / "runs" / d.name
        target.mkdir(parents=True)
        for f in (rundata.RUN_FILE, rundata.SEAL, rundata.DERIVED, runnotes.FILE, rundata.RECORD):
            if (d / f).exists():   # the content as kept (not its read-only mark, so the folder can go once zipped)
                shutil.copyfile(str(d / f), str(target / f))
        main = rundata.RUN_FILE if (target / rundata.RUN_FILE).exists() else rundata.RECORD
        rel = "runs/%s/%s" % (d.name, main)
        units = meta.get("units") or {}
        measured = [{"@type": "PropertyValue", "name": m.get("key"), "unitText": m.get("unit") or units.get(m.get("key"))
                     or "", "unitCode": ucum(m.get("unit") or units.get(m.get("key")) or "")}
                    for m in (rec.columns.get("axes") or []) + (rec.columns.get("measures") or [])]
        extra: Dict[str, Any] = {"variableMeasured": measured, "dateCreated": meta.get("finished") or meta.get("started")}
        if rundata.sealed(d):
            extra["sha256"] = rundata.sealed(d)
        if meta.get("uuid"):
            extra["identifier"] = "urn:uuid:%s" % meta["uuid"]
        graph.append(_file(crate, rel, "File", extra))
        parts.append({"@id": rel})
        run_files[d.name] = rel
        for f in sorted(target.iterdir()):
            if f.name != main:
                r2 = "runs/%s/%s" % (d.name, f.name)
                graph.append(_file(crate, r2, "File", {"about": {"@id": rel}}))
                parts.append({"@id": r2})
        code_ids = _computed_code(crate, d, meta, rel, graph, parts)
        _source_copies(crate, d, meta, rel, graph, parts)
        if meta.get("device_name") and meta["device_name"] not in sample_names:
            sample_names.append(meta["device_name"])
        proc = meta.get("procedure") if isinstance(meta.get("procedure"), dict) else None
        if proc and proc.get("name"):
            procs[str(proc["name"])] = int(proc.get("version") or 0)
        action: Dict[str, Any] = {"@id": "#run-%s" % d.name, "@type": "CreateAction", "name": meta.get("plan") or d.name,
                                  "startTime": meta.get("started"), "endTime": meta.get("finished"),
                                  "actionStatus": "CompletedActionStatus" if meta.get("status") == "done"
                                  else "FailedActionStatus", "result": {"@id": rel},
                                  "instrument": [{"@id": "#kelvin"}] + [{"@id": c} for c in code_ids]}
        computed = meta.get("computed") if isinstance(meta.get("computed"), dict) else None
        objects = [{"@id": "#sample-%s" % meta["device_name"]}] if meta.get("device_name") else []
        if computed is not None:   # the runs its code read (each its own action, packaged or not: below)
            sourced += [str(r) for r in computed.get("from_runs") or []]
            objects += [{"@id": "#run-%s" % r} for r in computed.get("from_runs") or []]
            action["description"] = "computed by %s from runs %s, not measured%s" % (
                "the values given to fit_run" if computed.get("by") == "fit_run" else "run_python's code",
                ", ".join(computed.get("from_runs") or []) or "none", " (SIMULATED DATA)" if meta.get("simulated")
                else "")
        elif meta.get("imported"):   # measured by someone Kelvin never saw: no Person measured it here (W042)
            action["description"] = "imported from another program's files%s; who measured it: not recorded" % (
                "; measured %s" % meta["measured_at"] if meta.get("measured_at") else "")
        if meta.get("imported"):   # who brought it in, and when, as the ELN says it (provenance.importer_of)
            action["description"] += "; %s by %s" % ("kept" if computed is not None else "imported",
                                                     importer_of(meta, events))
        # the person responsible, as the ELN's Operator names them (provenance.operator_of): never Kelvin's AI, which
        # is the participant (its model), nor a Person named by the record's internal "agent" or "human (portal)"
        who = person(operator_account(meta, *run_cards(meta, str(meta.get("plan") or ""), events)))
        if who:
            action["agent"] = who
        if objects:
            action["object"] = objects[0] if len(objects) == 1 else objects
        if proc:
            action["description"] = "procedure %s v%s, step %s%s" % (
                proc.get("name"), proc.get("version"), proc.get("step"),
                "; deviations: " + "; ".join(proc["deviations"]) if proc.get("deviations") else "")
        if ai_of(meta.get("ai")):
            action["participant"] = ai_of(meta.get("ai"))
        graph.append(action)
        graph += _headline(d, rt, rec, action)
    for rid in dict.fromkeys(r for r in sourced if r not in run_files):   # a source run not packaged: named
        graph.append({"@id": "#run-%s" % rid, "@type": "CreateAction", "name": rid,
                      "description": "a run a computed run here was made from, not in this package"})
    for path, record in figure_records:
        (crate / "figures").mkdir(exist_ok=True)
        for name in [path.name] + list(record.get("files") or []):
            src = path.parent / name
            if src.exists():
                shutil.copyfile(str(src), str(crate / "figures" / name))
                rel = "figures/" + name
                kind = ["File", "ImageObject"] if src.suffix in (".png", ".svg", ".pdf") else "File"
                extra = {"isBasedOn": [{"@id": run_files[s["run"]]} for s in record.get("runs") or []
                                       if s["run"] in run_files]}
                if ai_of(record.get("ai")):
                    extra["contributor"] = ai_of(record.get("ai"))
                graph.append(_file(crate, rel, kind, extra))
                parts.append({"@id": rel})
    for eid in entries:
        e = kept_entries[str(eid)]
        (crate / "notebook").mkdir(exist_ok=True)
        rel = "notebook/%s.json" % eid
        (crate / rel).write_text(json.dumps(e, ensure_ascii=False, indent=1), encoding="utf-8")
        v = notebook.latest(e)
        extra = {"name": v.get("title"), "dateModified": v.get("at"),
                 "isBasedOn": [{"@id": run_files[r]} for r in v.get("runs") or [] if r in run_files]}
        authors = [person(s.get("account")) for s in e["signs"] if s.get("role") == "author"]
        if authors:
            extra["author"] = authors
        if ai_of(v.get("ai")):
            extra["contributor"] = ai_of(v.get("ai"))
        graph.append(_file(crate, rel, "File", extra))
        parts.append({"@id": rel})
    book = SampleBook(rt.data_dir)
    asked = {str(s).strip().lower() for s in samples if str(s).strip()}
    for name in sample_names:
        _, s = book.find(None, name)
        if s and s.get("project") and not sees({"project": s["project"]}):   # another project's unshared sample
            if name.lower() in asked:
                raise KeyError("no sample %s" % name)
            s = None   # named by a run the chat may see: its name, not its record
        thing: Dict[str, Any] = {"@id": "#sample-%s" % name, "@type": "Thing", "name": name,
                                 "additionalType": "Sample"}
        if s:
            (crate / "samples").mkdir(exist_ok=True)
            rel = "samples/%s.json" % "".join(c if c.isalnum() or c in "-_" else "_" for c in name)
            (crate / rel).write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
            graph.append(_file(crate, rel, "File", {"about": {"@id": "#sample-%s" % name}}))
            parts.append({"@id": rel})
            if s.get("parent"):
                thing["isBasedOn"] = {"@id": "#sample-%s" % s["parent"]}
            if s.get("description") or s.get("kind"):
                thing["description"] = "; ".join(x for x in (s.get("kind"), s.get("material"), s.get("description"))
                                                 if x)
        graph.append(thing)
    kelvin = rt._kelvin_dir() if hasattr(rt, "_kelvin_dir") else Path(rt.home)   # kelvin-mcp has no app home
    pbook = ProcedureBook(Path(kelvin) / "procedures")
    for name, version in procs.items():
        try:
            text, n = pbook.text(name, version)
        except KeyError:
            continue
        rel = "procedures/%s/v%d.yaml" % ("".join(c if c.isalnum() or c in "-_" else "_" for c in name), n)
        (crate / rel).parent.mkdir(parents=True, exist_ok=True)
        (crate / rel).write_text(text, encoding="utf-8")
        graph.append(_file(crate, rel, ["File", "HowTo"], {"name": "%s v%d" % (name, n), "version": str(n)}))
        parts.append({"@id": rel})
    root: Dict[str, Any] = {"@id": "./", "@type": "Dataset", "name": title or "Runs from %s" % (
        getattr(getattr(rt.lab, "config", None), "name", "") or "the lab"),
        "description": "Runs measured with Kelvin, each as kept (run.h5, sealed by its SHA-256), with what goes with "
                       "them.", "datePublished": datetime.now().date().isoformat(), "hasPart": parts}
    if license.strip():
        lic = LICENSES.get(license.strip().lower(), license.strip())
        root["license"] = {"@id": lic} if lic.startswith("http") else lic
    if getattr(rt, "user", None):
        root["author"] = person(rt.user)
    graph = [{"@id": "ro-crate-metadata.json", "@type": "CreativeWork",
              "conformsTo": {"@id": "https://w3id.org/ro/crate/1.1"}, "about": {"@id": "./"}}, root,
             {"@id": "#kelvin", "@type": "SoftwareApplication", "name": "Kelvin", "version": __version__,
              "url": "https://github.com/Houchen181/kelvin"}] + graph + list(people.values()) + list(ais.values())
    (crate / "ro-crate-metadata.json").write_text(json.dumps({"@context": CONTEXT, "@graph": graph},
                                                             ensure_ascii=False, indent=1), encoding="utf-8")
    zpath = exports / ("crate-%s.zip" % stamp)
    files = 0
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(crate.rglob("*")):
            if p.is_file():
                z.write(str(p), p.relative_to(crate).as_posix())
                files += 1
    shutil.rmtree(str(crate), ignore_errors=True)
    return {"path": str(zpath), "files": files, "bytes": zpath.stat().st_size, "runs": len(run_files)}
