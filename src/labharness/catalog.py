"""Every run in one searchable place: catalog.sqlite in the data folder (SQLite, part of Python).

The catalog is an index: each run's run.h5 stays the record, and the catalog is brought up to date from the run
folders (a run added, changed or gone). It lets the AI find runs across a whole data folder without opening them:
find_runs for plain questions, query_runs for SQL (read-only), then describe_run for a run's card and get_run_data
or compute for its numbers. SCHEMA_TEXT is what query_runs tells the AI about the tables.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import rundata, runnotes

FILE = "catalog.sqlite"
SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, plan TEXT, status TEXT, started TEXT, finished TEXT, duration_s REAL,
  points INTEGER, planned_points INTEGER, project TEXT, project_name TEXT, device TEXT, device_name TEXT,
  lab TEXT, simulated INTEGER, operator TEXT, user TEXT, swept TEXT, measured TEXT, assessment TEXT, reason TEXT,
  card TEXT, mtime REAL, marks TEXT, uuid TEXT, sha256 TEXT, flag TEXT, tags TEXT, measured_at TEXT);
CREATE TABLE IF NOT EXISTS columns (
  run_id TEXT, key TEXT, role TEXT, quantity TEXT, unit TEXT, kind TEXT,
  n INTEGER, min REAL, max REAL, mean REAL, first REAL, last REAL, PRIMARY KEY (run_id, key));
CREATE TABLE IF NOT EXISTS conditions (
  run_id TEXT, key TEXT, value REAL, text TEXT, unit TEXT, PRIMARY KEY (run_id, key));
CREATE TABLE IF NOT EXISTS results (
  run_id TEXT, reading TEXT, grp TEXT, name TEXT, value REAL, error REAL, unit TEXT, text TEXT, source TEXT,
  fitted TEXT);
CREATE TABLE IF NOT EXISTS notes (
  run_id TEXT, id TEXT, at TEXT, by TEXT, account TEXT, flag TEXT, tags TEXT, text TEXT, corrects TEXT,
  standing INTEGER);
CREATE INDEX IF NOT EXISTS runs_started ON runs (started);
CREATE INDEX IF NOT EXISTS columns_key ON columns (key);
CREATE INDEX IF NOT EXISTS columns_quantity ON columns (quantity);
CREATE INDEX IF NOT EXISTS conditions_key ON conditions (key);
CREATE INDEX IF NOT EXISTS results_run ON results (run_id);
"""
SCHEMA_TEXT = """runs: one row per finished run. run_id, plan (its name), status (done, aborted, interrupted),
  started and finished (ISO local time with a T, e.g. 2026-10-24T15:30:12.123; datetime() writes a space, so compare
  like with like: datetime(started) >= datetime('now', 'localtime', '-1 hour'), or started >= date('now',
  'localtime') for whole days; never a bare 'now', which is UTC), duration_s, points, planned_points,
  project and project_name, device and device_name (the sample), lab, simulated (1 for a lab of simulated instruments),
  operator (what started it, as the record keeps it: agent is Kelvin's AI, human (...) a person, import an imported
  run, whose operator is not recorded; run_provenance names the people), user (who was signed in), swept and measured
  (comma-separated column keys), assessment (the run's result in words: the automatic analysis' verdict, after the
  fit a person kept or accepted where one heads the run, or after the words of an accept that stands, as its reports
  say it),
  reason (why it stopped early), card (the run's card as JSON: json_extract(card, '$.held') and so on), marks
  (whose work it is, as JSON: the chat that started it, and incognito, unshared, rules, confidential), uuid (the
  run's own id, kept in its file wherever the file goes), sha256 (run.h5's seal: its SHA-256 as it was kept; empty for
  a run not sealed yet), flag (bad, check or key, as its notes stand; empty: none), tags (comma-separated) and
  measured_at (an imported run's: when its file says it was measured, as started is written; started is when it was
  imported).
notes: the notes people and Kelvin kept on runs (annotate). run_id, id, at, by (agent or human), account, flag,
  tags (comma-separated), text, corrects (the note it corrects), standing (1 unless a later note corrects it).
columns: one row per column of each run. run_id, key (instrument.parameter, or i and t), role (axis, measured,
  index or time), quantity (voltage, current, temperature, magnetic_field, frequency, power, phase, resistance,
  position, wavelength, counts...), unit, kind (scalar, trace or image), n, and for scalars min, max, mean,
  first and last.
conditions: every instrument setting and reading each run measured with (as at its start, with the plan's setup
  applied). run_id, key (instrument.parameter), value (when a number; on/off as 1/0), text (otherwise, or on/off),
  unit.
results: the run's fitted results. run_id, reading (what it is of, by the name the measurement chain gives it: R_xx
  in its ohms, else the column), grp (the group, when a run has several curves), name, value, error, unit, text (as
  shown), source (auto: the automatic analysis; accepted: the run's accepted result; superseded: accepted once, then
  replaced by a later accept of the same result, so no result of the run now), fitted (the column fitted: lockin.X)."""
MAX_ROWS = 200          # rows a query answers with at most
QUERY_SECONDS = 5.0     # a query that runs longer is stopped
TABLES = ("runs", "columns", "conditions", "results", "notes")
# a run's marks of whose work it is (LabRuntime._attribute): who may see it (LabRuntime.may_see)
MARKS = ("chat", "incognito", "unshared", "unpublished", "confidential", "rules")
# how the catalog reads a run's card and files its results: a catalog read an earlier way reads every run again, once
# (its stamp alone never changes). 1 (0.3.63): results by the measurement chain's names (rundata.relabelled), filed
# under them too, held at a ramp's legs' rate (held): runs kept before still said "lockin.X: height ... kΩ" and
# "magnet.rate 0.2 T/min" for a 0.5 T/min ramp in query_runs, and a query of R_xx missed results indexed under
# lockin.X (review of 0.3.63)
CARDS = 2   # 2: a theory curve's card says theory, its values computed, never measured (Elena, W070); and held
#   by the one conditions rule, a heater-off set point not held (W048)
_lock = threading.Lock()


def _stamp(folder: Path) -> float:
    """When a run's files last changed: its data, and what came of it afterwards (derived.h5) and its seal."""
    base = 0.0
    for name in (rundata.RUN_FILE, rundata.RECORD, "meta.json", "data.jsonl"):
        p = folder / name
        if p.exists():
            base = p.stat().st_mtime
            break
    for name in (rundata.DERIVED, rundata.SEAL, runnotes.FILE):
        p = folder / name
        if p.exists():
            base = max(base, p.stat().st_mtime)
    return base


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)) and math.isfinite(float(v)):
        return float(v)
    return None


def _told(folder: Path, rec: Any, analysis: Dict[str, Any]) -> Optional[str]:
    """A run's assessment as the catalog keeps it: its automatic analysis' verdict, and where a fit a person kept or
    accepted heads the run, or an accept stands (RunResult.retold), its reports' Result (RunResult.told), so find_runs
    says what the reports say. Worked out only for a run with an accept or a later analysis (derived.h5): every other
    run's is its analysis' own."""
    said = analysis.get("assessment")
    accepted = any(isinstance(s, dict) and isinstance(s.get("accepted"), dict) for s in analysis.get("series") or [])
    if not accepted and not (Path(folder) / rundata.DERIVED).exists():
        return said
    try:
        from .reports.result import of_run
        res = of_run(folder, None, rec, analysis)
    except Exception:   # a run whose result can't be worked out now: its analysis' own words
        return said
    return res.told if res.retold else said


def _time(text: str, end: bool) -> str:
    """A time as a person or the model gives it (2026-10-24, 2026-10-24 15:00, 15:00, today, yesterday, 2h:
    provenance.when) as the catalog keeps a run's start (2026-10-24T15:00:00.000, this computer's clock). end (until):
    to the end of the day, or of the minute, given. ValueError: not a time."""
    from .provenance import when
    d = when(text, datetime.now(), end=end)
    if d is None:
        return ""
    if d.tzinfo is not None:   # another time zone's: in this computer's
        d = d.astimezone().replace(tzinfo=None)
    elif end and re.fullmatch(r"(\d{4}-\d{2}-\d{2}[T ])?\d{1,2}:\d{2}(:\d{2})?", str(text).strip(), re.I):
        return d.isoformat(timespec="seconds" if str(text).count(":") == 2 else "minutes")   # all of that minute
    return d.isoformat(timespec="milliseconds")


class QueryError(ValueError):
    pass


def _damaged(e: BaseException) -> bool:
    """A catalog file that is damaged ("database disk image is malformed", "file is not a database"): never one that
    is locked or on a full disk, nor a query's own mistake or one its authorizer refused."""
    if not isinstance(e, sqlite3.DatabaseError):
        return False
    name = str(getattr(e, "sqlite_errorname", "") or "")   # Python 3.11+
    if name:
        return name.startswith(("SQLITE_CORRUPT", "SQLITE_NOTADB"))
    text = str(e).lower()
    return "malformed" in text or "not a database" in text


class Catalog:
    def __init__(self, path: Path, held: Optional[Callable[[Dict[str, Any], str], Dict[str, Any]]] = None,
                 conditions: Optional[Callable[[Dict[str, Any], Path, Any], Dict[str, Any]]] = None):
        """held(held, plan text): a run's held conditions as it ran, by the lab's cards (engine.held_as_ran, which
        the runtime gives): the catalog has no lab of its own. conditions(card, folder, record): its card's held by
        the one rule (reports/conditions.card_held): query_runs listed a heater-off set point as held (W048)."""
        self.path = Path(path)
        self.held = held
        self.conditions = conditions
        self.synced = 0.0     # time.monotonic() of the last sync
        self._runs: Any = None   # the run folders it was last brought up to date with (sync), to build it again

    def _start_again(self) -> None:
        """A damaged catalog deleted: it is only an index of the runs, so it is built again."""
        with _lock:
            for suffix in ("", "-journal", "-wal", "-shm"):
                part = str(self.path) + suffix
                try:
                    os.remove(part)
                except FileNotFoundError:
                    pass
                except OSError:   # open elsewhere, so Windows won't delete it: emptied, which is as good for an index
                    try:
                        with open(part, "r+b") as f:
                            f.truncate(0)
                    except OSError:
                        pass
            self.synced = 0.0

    def _mended(self, work: Callable[[], Any]) -> Any:
        """work(), and once more after the catalog is built again if it is damaged: damage past its first page (a
        synced or network drive) showed only at a SELECT or an INSERT, and find_runs and tidying failed with it every
        time until someone deleted the file by hand (audit 0.3.52, D9)."""
        try:
            return work()
        except sqlite3.DatabaseError as e:
            if not _damaged(e):
                raise
            logging.getLogger("kelvin").warning("the runs' catalog %s is damaged (%s): built again", self.path, e)
        self._start_again()
        if self._runs is not None:
            self._sync(self._runs, ())
        return work()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.path), timeout=10)
        try:
            con.executescript(SCHEMA)
        except sqlite3.OperationalError:   # locked, a full disk...: not a reason to start again
            con.close()
            raise
        except sqlite3.DatabaseError:      # damaged (say, on a network drive): it is only an index, so start again
            con.close()
            for suffix in ("", "-journal", "-wal", "-shm"):
                try:
                    os.remove(str(self.path) + suffix)
                except OSError:
                    pass
            con = sqlite3.connect(str(self.path), timeout=10)
            con.executescript(SCHEMA)
            self.synced = 0.0
        have = [r[1] for r in con.execute("PRAGMA table_info(runs)")]
        # from before runs kept them: whose they are, their seals, notes and an import's date
        added = [c for c in ("marks", "uuid", "sha256", "flag", "tags", "measured_at") if c not in have]
        for c in added:   # each run is read again at the next look
            con.execute("ALTER TABLE runs ADD COLUMN %s TEXT" % c)
        have = [r[1] for r in con.execute("PRAGMA table_info(results)")]
        fitted = [c for c in ("source", "fitted") if c not in have]   # from before results said which stood
        for c in fitted:
            con.execute("ALTER TABLE results ADD COLUMN %s TEXT" % c)
        added += fitted
        if added or con.execute("PRAGMA user_version").fetchone()[0] < CARDS:   # or its cards were read before
            con.execute("UPDATE runs SET mtime = NULL")
            con.execute("PRAGMA user_version = %d" % CARDS)
            con.commit()
            self.synced = 0.0
        return con

    def ready(self) -> None:
        """Open it once: a damaged catalog starts again, empty (synced is then 0, so it is brought up to date)."""
        def look() -> None:
            with _lock:
                con = self._connect()
                try:
                    con.execute("SELECT count(*) FROM runs").fetchone()   # damage past the first page shows here
                finally:
                    con.close()
        self._mended(look)

    # ------------------------------------------------------------------ keeping it up to date

    def sync(self, runs_dir: Path, skip: Sequence[str] = ()) -> int:
        """Bring the catalog up to date with the run folders: add new and changed runs, drop the ones gone.
        runs_dir: a folder of runs, or every folder a person's runs are in (eventlog.RunFolders).
        skip: runs being measured. Returns how many runs were read. A damaged catalog is built again (_mended)."""
        self._runs = runs_dir
        return self._mended(lambda: self._sync(runs_dir, skip))

    def _sync(self, runs_dir: Any, skip: Sequence[str]) -> int:
        runs_dir = runs_dir if hasattr(runs_dir, "roots") else Path(runs_dir)
        folders = {d.name: d for d in runs_dir.iterdir() if d.is_dir()} if runs_dir.exists() else {}
        with _lock:
            con = self._connect()
            try:
                known = dict(con.execute("SELECT run_id, mtime FROM runs").fetchall())
                for gone in set(known) - set(folders):
                    self._drop(con, gone)
                read = 0
                for name, d in sorted(folders.items()):
                    if name in skip or not rundata.is_run(d):
                        continue
                    stamp = _stamp(d)
                    if known.get(name) == stamp:
                        continue
                    try:
                        read += self._add(con, d, stamp)
                    except Exception:
                        continue   # a run Kelvin can't read stays out of the catalog (and in its folder)
                con.commit()
            finally:
                con.close()
        self.synced = time.monotonic()
        return read

    def add(self, folder: Path) -> None:
        """Catalog one run now (when it has just ended)."""
        folder = Path(folder)

        def add() -> None:
            with _lock:
                con = self._connect()
                try:
                    self._add(con, folder, _stamp(folder))
                    con.commit()
                finally:
                    con.close()
        self._mended(add)

    @staticmethod
    def _drop(con: sqlite3.Connection, run_id: str) -> None:
        for table in TABLES:
            con.execute("DELETE FROM %s WHERE run_id = ?" % table, (run_id,))

    def _add(self, con: sqlite3.Connection, folder: Path, stamp: float) -> int:
        h5 = (folder / rundata.RUN_FILE).exists() and rundata.have_h5()
        rec = rundata.load(folder, with_rows=not h5)
        meta = rec.meta
        if meta.get("status") in (None, "running"):
            return 0
        run_id = folder.name
        stats = _h5_stats(folder) if h5 else rundata.column_stats(rec.rows)
        # an import kept before runs kept measured_at: dated by its note, as the catalog reads every run once more
        card = rundata.dated(rundata.card(folder), meta) if h5 else rundata.make_card(rec, stats)
        if self.held is not None and card.get("held"):   # a ramp's rate as its legs set it, an older run's too
            try:
                card["held"] = self.held(card["held"], rec.plan_text)
            except Exception:   # as the run kept it
                pass
        if self.conditions is not None and card.get("held"):
            try:
                card = self.conditions(card, folder, rec)
            except Exception:   # as the run kept it
                pass
        from .theory import on_card
        card = on_card(card, meta)   # a theory curve's: 'theory: computed, not measured' (Elena, W070)
        info = rundata.column_info(rec.columns)
        swept = [a["key"] for a in rec.columns.get("axes") or []]
        measured = [m["key"] for m in rec.columns.get("measures") or []]
        self._drop(con, run_id)
        marks = {k: meta[k] for k in MARKS if meta.get(k)}
        notes = runnotes.read(folder)
        from .reports.collect import standing
        analysis = standing(rec.analysis or {})   # only the latest accept of a result is the run's (Kenji's 2 taus)
        con.execute("INSERT INTO runs VALUES (%s)" % ",".join("?" * 28), (
            run_id, meta.get("plan"), meta.get("status"), meta.get("started"), meta.get("finished"),
            _num(meta.get("duration_s")), meta.get("points"), meta.get("planned_points"), meta.get("project"),
            meta.get("project_name"), meta.get("device"), meta.get("device_name"), meta.get("lab"),
            1 if meta.get("simulated") else 0, meta.get("operator"), meta.get("user"), ",".join(swept),
            ",".join(measured), _told(folder, rec, analysis), meta.get("reason"),
            json.dumps(card, ensure_ascii=False), stamp, json.dumps(marks, ensure_ascii=False) if marks else None,
            meta.get("uuid"), rundata.sealed(folder), runnotes.flag_of(notes) or None,
            ",".join(runnotes.tags_of(notes)) or None, rundata.measured_at(meta, swept[-1] if swept else "") or None))
        up = {n.get("id") for n in runnotes.standing(notes)}
        for n in notes:
            con.execute("INSERT INTO notes VALUES (?,?,?,?,?,?,?,?,?,?)", (
                run_id, n.get("id"), n.get("at"), n.get("by"), n.get("account"), n.get("flag"),
                ",".join(n.get("tags") or []) or None, n.get("text"), n.get("corrects"), 1 if n.get("id") in up else 0))
        for key, s in stats.items():
            col = info.get(key) or {"role": "measured", "unit": "", "quantity": rundata.quantity_of(key, "")}
            kind = "image" if s.get("image") else "trace" if s.get("trace") else "scalar"
            con.execute("INSERT INTO columns VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                run_id, key, col.get("role"), col.get("quantity"), col.get("unit"), kind, s.get("n"),
                _num(s.get("min")), _num(s.get("max")), _num(s.get("mean")), _num(s.get("first")),
                _num(s.get("last"))))
        units = meta.get("units") or {}
        measuring = {"%s.%s" % (instr, param): v for instr, values in (rec.snapshots.get("start") or {}).items()
                     if isinstance(values, dict) for param, v in values.items()}
        measuring.update(meta.get("setup") or {})   # as it measured: the plan's setup applied
        for key, v in measuring.items():
            if isinstance(v, (list, dict)) or v is None:
                continue
            text = ("on" if v else "off") if isinstance(v, bool) else None if _num(v) is not None else str(v)
            con.execute("INSERT OR REPLACE INTO conditions VALUES (?,?,?,?,?)",
                        (run_id, key, _num(v), text, units.get(key)))
        from .reports.kinds import result_number
        for series in analysis.get("series") or []:
            source = "accepted" if isinstance(series.get("accepted"), dict) else \
                "superseded" if isinstance(series.get("superseded"), dict) else "auto"
            for r in series.get("results") or []:
                value, err, unit = result_number(r)
                # by the name its chain gives it, with the chain's unit: never 'lockin.X' beside kΩ (Tomás, Hana)
                con.execute("INSERT INTO results (run_id, reading, grp, name, value, error, unit, text, source, "
                            "fitted) VALUES (?,?,?,?,?,?,?,?,?,?)", (
                                run_id, series.get("name") or series.get("y"), series.get("group"), r.get("name"),
                                value, err, unit, None if r.get("value") is None else str(r.get("value")), source,
                                series.get("y")))
        return 1

    # ------------------------------------------------------------------ asking it

    def find(self, text: str = "", device: str = "", project: str = "", plan: str = "", status: str = "",
             since: str = "", until: str = "", quantity: str = "", limit: int = 20,
             skip: Iterable[str] = (), flag: str = "", tag: str = "") -> List[Dict[str, Any]]:
        """Runs matching every filter given, newest first. since/until: dates or times (2026-10-24, 2026-10-24 15:00,
        today, 2h: _time; inclusive; ValueError when one isn't a time), of when it was measured (an import's file's
        date); quantity: a swept or measured quantity (temperature) or column (smu.V, or smu for any of its columns).
        skip: runs left out (unshared work the asker may not see)."""
        since, until = _time(since, False) if since else "", _time(until, True) if until else ""
        where: List[str] = []
        args: List[Any] = []
        skip = sorted(skip)
        if skip:
            where.append("run_id NOT IN (SELECT value FROM json_each(?))")
            args.append(json.dumps(skip))
        for col, value in (("device_name", device), ("project_name", project), ("plan", plan)):
            if value:
                where.append("%s LIKE ?" % col)
                args.append("%" + value + "%")
        if status:
            where.append("status = ?")
            args.append(status)
        if since:   # an imported run: when its file says it was measured
            where.append("coalesce(measured_at, started) >= ?")
            args.append(since)
        if until:   # the whole of that day (or minute...)
            where.append("substr(coalesce(measured_at, started), 1, %d) <= ?" % len(until))
            args.append(until)
        if text:   # a run's notes too (annotate)
            where.append("(plan LIKE ? OR assessment LIKE ? OR device_name LIKE ? OR project_name LIKE ? "
                         "OR run_id LIKE ? OR card LIKE ? OR tags LIKE ? OR run_id IN "
                         "(SELECT run_id FROM notes WHERE standing = 1 AND text LIKE ?))")
            args += ["%" + text + "%"] * 8
        if quantity:
            where.append("run_id IN (SELECT run_id FROM columns WHERE quantity = ? OR key = ? OR key LIKE ?)")
            args += [quantity, quantity, quantity + ".%"]
        if flag:
            where.append("flag = ?")
            args.append(flag.strip().lower())
        if tag:
            where.append("run_id IN (SELECT run_id FROM notes WHERE standing = 1 AND ',' || lower(tags) || ',' LIKE ?)")
            args.append("%," + tag.strip().lower().lstrip("#") + ",%")
        sql = "SELECT * FROM runs%s ORDER BY started DESC LIMIT ?" % (
            " WHERE " + " AND ".join(where) if where else "")

        def found() -> List[Dict[str, Any]]:
            with _lock:
                con = self._connect()
                con.row_factory = sqlite3.Row
                try:
                    return [dict(r) for r in con.execute(sql, args + [max(1, min(int(limit), MAX_ROWS))])]
                finally:
                    con.close()
        rows = self._mended(found)
        for r in rows:
            r["card"] = json.loads(r["card"] or "{}")
            r.pop("mtime", None)
            r.pop("marks", None)
        return rows

    def sources(self, skip: Iterable[str] = ()) -> Dict[str, List[Tuple[str, str]]]:
        """The files the runs hold, by the first 16 characters of each one's SHA-256 as their cards name it: {sha:
        [(run_id, started)]}, oldest first, in one look: a batch of imports asks once, never a search of every card
        for each file (Special Measure's 500 at a time). skip: runs left out (unshared work the asker may not see)."""
        sql = ("SELECT run_id, started, json_extract(card, '$.sources') FROM runs WHERE "
               "json_extract(card, '$.sources') IS NOT NULL AND run_id NOT IN (SELECT value FROM json_each(?)) "
               "ORDER BY started")

        def found() -> List[Tuple[str, str, str]]:
            with _lock:
                con = self._connect()
                try:
                    return list(con.execute(sql, (json.dumps(sorted(skip)),)))
                finally:
                    con.close()
        out: Dict[str, List[Tuple[str, str]]] = {}
        for run_id, started, held in self._mended(found):
            for sha in dict.fromkeys(re.findall(r"SHA-256 ([0-9a-f]{16})", str(held or ""))):
                out.setdefault(sha, []).append((run_id, str(started or "")))
        return out

    def runs_of(self, device: Optional[str], name: Optional[str], skip: Iterable[str] = ()) -> List[Dict[str, Any]]:
        """A sample's runs, oldest first, each with its coldest temperature at the start (kelvin: its conditions in
        K), its flag and tags. skip: runs left out (unshared work the asker may not see)."""
        sql = ("SELECT r.run_id, r.plan, r.status, r.started, r.flag, r.tags, (SELECT min(c.value) FROM conditions c "
               "WHERE c.run_id = r.run_id AND c.unit = 'K' AND c.value IS NOT NULL) AS kelvin FROM runs r "
               "WHERE (r.device = ? OR lower(r.device_name) = lower(?)) AND r.run_id NOT IN "
               "(SELECT value FROM json_each(?)) ORDER BY r.started")
        def found() -> List[Dict[str, Any]]:
            with _lock:
                con = self._connect()
                con.row_factory = sqlite3.Row
                try:
                    return [dict(r) for r in con.execute(sql, (device or "", name or "", json.dumps(sorted(skip))))]
                finally:
                    con.close()
        return self._mended(found)

    def tally(self, since: str, skip: Iterable[str] = ()) -> Tuple[List[Tuple[Any, ...]], List[Tuple[Any, ...]]]:
        """Every run started since then (as find's since, a time already as the catalog keeps it), counted by sample
        and how it ended: [(device_name, status, n)]; and the flagged ones among them, newest first: [(flag, run_id)],
        at most MAX_ROWS. skip: runs left out (unshared work the asker may not see)."""
        where = "started >= ? AND run_id NOT IN (SELECT value FROM json_each(?))"
        args = [since, json.dumps(sorted(skip))]

        def counted() -> Tuple[List[Tuple[Any, ...]], List[Tuple[Any, ...]]]:
            with _lock:
                con = self._connect()
                try:
                    return (con.execute("SELECT device_name, status, count(*) FROM runs WHERE %s GROUP BY "
                                        "device_name, status" % where, args).fetchall(),
                            con.execute("SELECT flag, run_id FROM runs WHERE %s AND coalesce(flag, '') != '' ORDER BY "
                                        "started DESC LIMIT ?" % where, args + [MAX_ROWS]).fetchall())
                finally:
                    con.close()
        return self._mended(counted)

    def count(self) -> int:
        def counted() -> int:
            with _lock:
                con = self._connect()
                try:
                    return con.execute("SELECT count(*) FROM runs").fetchone()[0]
                finally:
                    con.close()
        return self._mended(counted)

    def marks(self) -> List[Tuple[str, str, str, str, Dict[str, Any]]]:
        """Every run's (run_id, plan, started, finished, whose it is: its project and marks)."""
        def read() -> List[Tuple[Any, ...]]:
            with _lock:
                con = self._connect()
                try:
                    return con.execute("SELECT run_id, plan, started, finished, project, marks FROM runs").fetchall()
                finally:
                    con.close()
        rows = self._mended(read)
        out = []
        for run_id, plan, started, finished, project, marks in rows:
            try:
                whose = json.loads(marks) if marks else {}
            except ValueError:
                whose = {"unshared": True}   # unreadable: kept apart
            out.append((run_id, plan, started, finished, dict(whose if isinstance(whose, dict) else {},
                                                              project=project)))
        return out

    def query(self, sql: str, skip: Iterable[str] = ()) -> Tuple[List[str], List[Tuple[Any, ...]], bool]:
        """A read-only SQL query: (column names, rows, whether there were more than MAX_ROWS). Only reading is
        allowed (no writes, ATTACH or PRAGMA), and a query running longer than QUERY_SECONDS is stopped. skip:
        runs the query never reads (unshared work the asker may not see): it reads a copy of the catalog without
        them. A damaged catalog is built again first (_mended)."""
        return self._mended(lambda: self._query(sql, skip))

    def _query(self, sql: str, skip: Iterable[str]) -> Tuple[List[str], List[Tuple[Any, ...]], bool]:
        self._connect().close()
        skip = sorted(skip)
        if skip:
            con = sqlite3.connect(":memory:")
            con.execute("ATTACH DATABASE ? AS whole", (str(self.path),))
            for table in TABLES:
                con.execute("CREATE TABLE %s AS SELECT * FROM whole.%s WHERE run_id NOT IN "
                            "(SELECT value FROM json_each(?))" % (table, table), (json.dumps(skip),))
            con.commit()
            con.execute("DETACH DATABASE whole")
        else:
            con = sqlite3.connect(str(self.path), timeout=10)
        try:
            con.execute("PRAGMA query_only = 1")
            if hasattr(con, "setlimit"):   # Python 3.11+: no value over 10 MB (a huge string or blob)
                con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 10_000_000)
            con.set_authorizer(_read_only)
            deadline = time.monotonic() + QUERY_SECONDS
            con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
            try:
                cur = con.execute(sql)
                names = [d[0] for d in cur.description or []]
                rows = cur.fetchmany(MAX_ROWS + 1)
            except sqlite3.DatabaseError as e:
                if _damaged(e):   # the file, not the query: built again
                    raise
                msg = str(e)
                if "interrupted" in msg:
                    raise QueryError("the query ran longer than %g s and was stopped" % QUERY_SECONDS)
                if "not authorized" in msg or "prohibited" in msg:
                    raise QueryError("only reading is allowed: one SELECT over runs, columns, conditions and results")
                raise QueryError(msg)
            except sqlite3.Warning as e:   # more than one statement
                raise QueryError(str(e))
            return names, rows[:MAX_ROWS], len(rows) > MAX_ROWS
        finally:
            con.close()


_ALLOWED = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
            getattr(sqlite3, "SQLITE_RECURSIVE", 33)}
_DENIED_FUNCTIONS = {"load_extension", "readfile", "writefile", "edit", "fts3_tokenizer", "randomblob", "zeroblob"}


def _read_only(action: int, a: Any, b: Any, db: Any, trigger: Any) -> int:
    if action not in _ALLOWED:
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and str(b or "").lower() in _DENIED_FUNCTIONS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _h5_stats(folder: Path) -> Dict[str, Dict[str, Any]]:
    """Each column's statistics straight from run.h5 (no rows read into Python)."""
    import numpy as np
    out: Dict[str, Dict[str, Any]] = {}
    with rundata.h5_file(folder / rundata.RUN_FILE, "r") as f:
        for key, ds in rundata.datasets(f.get("points")):   # each by its column's key (rundata.h5_name)
            if ds.dtype.kind not in ("f", "i", "u"):
                continue
            v = ds[()]
            ok = v[np.isfinite(v)]
            if ok.size:
                out[key] = {"n": int(ok.size), "min": float(ok.min()), "max": float(ok.max()),
                            "mean": float(ok.mean()), "first": float(ok[0]), "last": float(ok[-1])}
        traces = dict(rundata.datasets(f.get("traces")))
        for key, ds in traces.items():
            base = key.rsplit(".", 1)[0]
            if key.endswith((".length", ".x", ".axis")) and base in traces:
                continue
            out[key] = {"n": int(ds.shape[0]), "samples": int(ds.shape[1]) if ds.ndim > 1 else 0, "trace": True}
        for name, item in f.get("frames", {}).items():
            out[rundata.key_of(name)] = {"n": int(item.shape[0]) if hasattr(item, "shape") else len(item),
                                         "image": True}
    return out
