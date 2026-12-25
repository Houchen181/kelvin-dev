"""What a run's condition was for each setting, from its own record: the one rule every report table, page header,
caption, run_provenance and comparison across runs states it by.

- swept: its range ("vna.power swept -80 dBm to -20 dBm");
- held: the run held its set point there and its read-back stayed within the set point's tolerance
  ("tc.T_sample held at 2.000 K", the read-back's mean);
- drifted: held, but the read-back moved ("tc.T_sample drifted 1.806 K → 1.999 K");
- free: nothing held it, or its set point was not applied ("tc.T_sample free (20.57 K → 1.98 K)");
- set: a setting with no read-back, applied as set ("smu.V 1.5 V").

Only held and set conditions are fixed by design: what runs may be compared against (fixed)."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

SWEPT, HELD, DRIFTED, MEASURED, FREE, SET = "swept", "held", "drifted", "measured", "free", "set"


@dataclass
class Condition:
    key: str                     # what it is about: the read-back where its setting has one (tc.T_sample)
    how: str                     # SWEPT, HELD, DRIFTED, MEASURED, FREE, SET
    text: str                    # as every writer says it
    value: Optional[float] = None   # held: the read-back's mean; set: as set; None for any other
    shown: str = ""              # that value as shown
    unit: str = ""
    setting: str = ""            # the setting that sets it (tc.setpoint); "" for none

    @property
    def fixed(self) -> bool:
        """Held fixed by the run: what runs may be compared against."""
        return self.how in (HELD, SET)

    @property
    def short(self) -> str:
        """Its text with a temperature's, a field's or a set point's instrument left out (T_sample held at 2 K)."""
        return re.sub(r"^[\w-]+\.(?=T_|B_|setpoint)", "", self.text)


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _plan(plan_text: str) -> Dict[str, Any]:
    import yaml
    try:
        got = yaml.safe_load(plan_text or "")
    except yaml.YAMLError:
        return {}
    return got if isinstance(got, dict) else {}


def stepped(plan: Dict[str, Any]) -> List[str]:
    """Every setting a plan moves while it measures: its loops' own, what moves with them (with:), what sets: works
    out, and a ramp's set point."""
    sweep = plan.get("sweep") if isinstance(plan.get("sweep"), dict) else {}
    out = [str(k) for k in sweep]
    for spec in sweep.values():
        if isinstance(spec, dict) and isinstance(spec.get("with"), dict):
            out += [str(k) for k in spec["with"]]
    if isinstance(plan.get("sets"), dict):
        out += [str(k) for k in plan["sets"]]
    return list(dict.fromkeys(out))


def _resolve(lab: Any, key: str) -> Tuple[Any, Any]:
    try:
        return lab.resolve(key)
    except Exception:
        return None, None


def _subject(lab: Any, key: str) -> Tuple[str, str]:
    """(the reading a condition is about, the setting that sets it): tc.setpoint → (tc.T_sample, tc.setpoint);
    tc.T_sample → (tc.T_sample, tc.setpoint); smu.V → (smu.V, smu.V)."""
    inst, spec = _resolve(lab, key)
    if spec is None:
        return key, ""
    name = inst.name
    if not spec.is_drive and spec.set_cmd is not None:   # a setting of how it measured (a pulse's length)
        return key, key
    if spec.is_drive:
        if spec.readback and spec.readback in inst.card.params:
            return "%s.%s" % (name, spec.readback), key
        return key, key
    drive = next((p for p in inst.card.params.values() if getattr(p, "readback", None) == spec.name
                  and p.is_drive and p.numeric), None)
    return key, ("%s.%s" % (name, drive.name) if drive is not None else "")


def applied(lab: Any, setting: str, values: Dict[str, Any]) -> bool:
    """Whether a setting reached the sample as the run measured (values: its instrument's): its switch on, or none
    (a heater's set point with the heater off holds nothing)."""
    from ..gate import switch_of
    inst, spec = _resolve(lab, setting)
    if spec is None:
        return False
    switch = switch_of(inst.card, spec)
    if switch is None:
        return True
    state = values.get(switch.name)
    try:
        return switch.distance(state) != 0
    except (TypeError, ValueError):
        return False


def predates_setup(start: Dict[str, Any], end: Dict[str, Any], setup: Dict[str, Any]) -> Set[str]:
    """The settings whose start-of-run value predates the run's setup: on an instrument its setup set, one it did not
    set itself that changed by the run's end (vna.f_start when the setup set f_center and f_span). Where the lab was
    before the run, they are no condition of it (Priya's 3.99 GHz for a run at 3.997 GHz)."""
    out: Set[str] = set()
    for name in {str(k).split(".", 1)[0] for k in setup}:
        a, b = start.get(name), end.get(name)
        if not isinstance(a, dict) or not isinstance(b, dict):
            continue
        for param, v in a.items():
            key = "%s.%s" % (name, param)
            w = b.get(param)
            if key in setup or w is None:
                continue
            if _number(v) and _number(w):
                if abs(float(v) - float(w)) > 1e-9 * max(abs(float(v)), abs(float(w)), 1e-30):
                    out.add(key)
            elif v != w:
                out.add(key)
    return out


def _column(rows: Sequence[Dict[str, Any]], key: str) -> List[float]:
    return [float(r[key]) for r in rows or () if _number(r.get(key)) and not r.get("stabilizing")]


def condition(lab: Any, key: str, plan: Dict[str, Any], rows: Sequence[Dict[str, Any]],
              start: Dict[str, Any], end: Dict[str, Any], setup: Dict[str, Any],
              held: Optional[Dict[str, Any]] = None) -> Optional[Condition]:
    """One setting's (or reading's) condition in a run, by the rule above. start, end: the run's snapshots
    ({instrument: {param: value}}); setup: what its setup set ({key: value}); held: its record's held settings as
    shown (a ramp's rate as its legs set it: engine.held_as_ran)."""
    reading, setting = _subject(lab, key)
    inst, rspec = _resolve(lab, reading)
    if rspec is None:
        return None
    unit = str(rspec.unit or "")
    moving = set(stepped(plan))
    name = inst.name
    measuring = dict(start.get(name) or {}) if isinstance(start.get(name), dict) else {}
    for k, v in setup.items():
        if str(k).startswith(name + "."):
            measuring[str(k).split(".", 1)[1]] = v
    sspec = _resolve(lab, setting)[1] if setting else None
    if reading in moving or setting in moving:   # swept: its range, as measured where a column has it
        which = setting if setting in moving else reading
        wspec = _resolve(lab, which)[1] or rspec
        got = _column(rows, which) or _column(rows, reading)
        if got:
            lo, hi = min(got), max(got)
            text = "%s swept %s to %s" % (which, wspec.show(lo), wspec.show(hi))
        else:
            text = "%s swept" % which
        return Condition(reading, SWEPT, text, unit=unit, setting=setting)
    if setting == reading:   # a setting with no read-back: as set, where it reaches the sample
        v = measuring.get(rspec.name)
        if v is None or isinstance(v, (list, dict)) or not applied(lab, setting, measuring) or \
                setting in predates_setup(start, end, setup):
            return None
        shown = str(held[setting]) if held and setting in held else \
            rspec.show_set(v) if setting in setup else rspec.show(v)
        return Condition(reading, SET, "%s %s" % (setting, shown), float(v) if _number(v) else None, shown,
                         unit, setting)
    # a read-back: what the run measured of it, else what it read at its start (where its setup left its setting
    # alone) and its end
    target = measuring.get(sspec.name) if sspec is not None else None
    active = sspec is not None and _number(target) and applied(lab, setting, measuring)
    values = _column(rows, reading)
    if not values:
        a = (start.get(name) or {}).get(rspec.name) if isinstance(start.get(name), dict) else None
        b = (end.get(name) or {}).get(rspec.name) if isinstance(end.get(name), dict) else None
        moved_by_setup = setting in setup and _number((start.get(name) or {}).get(sspec.name)) and \
            abs(float((start.get(name) or {}).get(sspec.name)) - float(setup[setting])) > (sspec.tol or 0.0)
        values = [float(x) for x in ([] if moved_by_setup else [a]) + [b] if _number(x)]
    if not values:
        return None
    tol = max([float(getattr(sspec, "tol", 0.0) or 0.0), float(rspec.tol or 0.0)] +
              [float(p.tol or 0.0) for p in inst.card.params.values() if getattr(p, "readback", None) == rspec.name])
    mean = sum(values) / len(values)
    first, last = values[0], values[-1]
    moved = abs(last - first) > tol and max(values) - min(values) > tol
    if active and all(abs(v - float(target)) <= max(tol, 1e-12) for v in values):
        shown = rspec.show(mean)
        return Condition(reading, HELD, "%s held at %s" % (reading, shown), mean, shown, unit, setting)
    if not active:
        text = "%s free (%s → %s)" % (reading, rspec.show(first), rspec.show(last)) if moved else \
            "%s free at %s" % (reading, rspec.show(mean))
        return Condition(reading, FREE, text, unit=unit, setting=setting)
    if moved:
        return Condition(reading, DRIFTED, "%s drifted %s → %s" % (reading, rspec.show(first), rspec.show(last)),
                         unit=unit, setting=setting)
    spread = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))
    return Condition(reading, MEASURED, "%s %s ± %s" % (reading, rspec.show(mean), rspec.show(spread)),
                     unit=unit, setting=setting)


def of_record(rec: Any, lab: Any, keys: Optional[Iterable[str]] = None,
              held: Optional[Dict[str, Any]] = None) -> List[Condition]:
    """A run's conditions (condition), one per reading or setting, from its record (rundata.load): the settings it
    held (its meta's held, its setup), the temperature and field it read, and what it swept. keys: these alone."""
    meta = getattr(rec, "meta", None) or {}
    plan = _plan(getattr(rec, "plan_text", "") or "")
    snaps = getattr(rec, "snapshots", None) or {}
    start = snaps.get("start") if isinstance(snaps.get("start"), dict) else {}
    end = snaps.get("end") if isinstance(snaps.get("end"), dict) else {}
    setup = meta.get("setup") if isinstance(meta.get("setup"), dict) else \
        plan.get("setup") if isinstance(plan.get("setup"), dict) else {}
    setup = {str(k): v for k, v in setup.items()}
    if held is None:
        held = meta.get("held") if isinstance(meta.get("held"), dict) else {}
    if keys is None:
        drifted = meta.get("drifted") if isinstance(meta.get("drifted"), dict) else {}
        keys = list(held) + list(drifted) + list(setup) + stepped(plan)
    out: List[Condition] = []
    seen: Set[str] = set()
    rows = getattr(rec, "rows", None) or []
    for key in keys:
        reading = _subject(lab, str(key))[0] if lab is not None else str(key)
        if reading in seen:
            continue
        seen.add(reading)
        try:
            got = condition(lab, str(key), plan, rows, start, end, setup, held) if lab is not None else None
        except Exception:   # a setting this lab can't read now: none said, never a guess
            got = None
        if got is not None:
            out.append(got)
    return out


def sample_conditions(conds: Sequence[Condition], measured: Sequence[str] = ()) -> List[Condition]:
    """The conditions a page's header and a slide state: the temperature, the field, the voltages it held (a gate),
    then the excitation of an instrument it measured with (a lock-in's amplitude); never a drive's compliance, rate
    or range, nor what it swept (its sweep says that)."""
    instruments = {str(m).split(".", 1)[0] for m in measured}
    order = {"K": 0, "T": 1, "V": 2}
    out = []
    for c in conds:
        param = c.key.split(".", 1)[-1].lower()
        base = c.unit[1:] if len(c.unit) > 1 and c.unit[0] in "mµnk" else c.unit
        if c.how == SWEPT:
            continue
        if base in ("V", "A") and re.search(r"amplitude|excitation", param):
            if c.key.split(".", 1)[0] in instruments:
                out.append((3, c))
            continue
        if base not in order or (base == "V" and re.search(r"compliance|limit|range", param)):
            continue
        out.append((order[base], c))
    return [c for _, c in sorted(out, key=lambda t: t[0])]


def held_split(folder: Any, rec: Any, lab: Any, held: Dict[str, Any]) -> Tuple[Dict[str, str], List[str]]:
    """A run's settings in two: what it held ({tc.T_sample: "2.000 K", smu.V: "1.5 V"}) and what it did not
    ("tc.T_sample free (20.57 K → 1.98 K)"); a set point it never applied (a heater off, an RF off) in neither, and
    what it swept its sweep says. What run_provenance and describe_run state as held, by the one rule."""
    from .result import with_rows
    meta = getattr(rec, "meta", None) or {}
    drifted = meta.get("drifted") if isinstance(meta.get("drifted"), dict) else {}
    keys = list(held) + list(drifted) + [str(k) for k in (meta.get("setup") or {})]
    conds = of_record(with_rows(rec, folder), lab, keys, held)
    kept = {c.key: c.shown for c in conds if c.fixed}
    other = [c.text for c in conds if c.how in (FREE, DRIFTED, MEASURED)]
    return kept, other


def held_and_not(folder: Any, rec: Any, lab: Any, held: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """held_split as run_provenance lists it: ["tc.T_sample 2.000 K", ...], ["tc.T_sample free (...)"]."""
    kept, other = held_split(folder, rec, lab, held)
    return ["%s %s" % kv for kv in kept.items()], other


def card_held(card: Dict[str, Any], folder: Any, rec: Any, lab: Any) -> Dict[str, Any]:
    """A run's card (rundata.card) with its held settings by the one rule (held_split) and what it did not hold
    right after them: describe_run's 'held' listed a heater-off set point and a free temperature's start reading
    (Sam's 20.04 K, Erik's 1.761 K: W047, W026)."""
    if not card.get("held") or lab is None:
        return card
    try:
        kept, other = held_split(folder, rec, lab, card["held"])
    except Exception:   # a record this lab can't read now: as kept
        return card
    out: Dict[str, Any] = {}
    for k, v in card.items():
        if k != "held":
            out[k] = v
            continue
        if kept:
            out["held"] = kept
        if other:
            out["not held"] = other
    return out


def fixed_state(state: Dict[str, Tuple[Any, ...]], conds: Sequence[Condition], plan: Dict[str, Any],
                lab: Any, stale: Iterable[str] = ()) -> Dict[str, Tuple[Any, ...]]:
    """A run's settings and readings at its start (Collector._state: {key: (value, shown, unit, a setting[, noise])})
    as runs may be compared by: only what it held fixed (conditions): never what it swept (where the stage happened
    to be before a sweep of it: Kenji), a set point it did not apply (Bring to safe's 0 K: Erik), nor a temperature
    or field it did not hold, nor a setting whose start's value predates its setup (stale: predates_setup); a held
    one at its measured mean, never its start's reading (Tomás's 1.996 K)."""
    moving: Set[str] = set(stepped(plan))
    stale = set(stale)
    for key in list(moving):
        reading, setting = _subject(lab, key)
        moving |= {reading, setting} - {""}
    by: Dict[str, Condition] = {}
    for c in conds:
        by.setdefault(c.key, c)
        if c.setting:
            by.setdefault(c.setting, c)
    out: Dict[str, Tuple[Any, ...]] = {}
    for key, v in state.items():
        c = by.get(key)
        if key in moving or (c is not None and not c.fixed):
            continue
        setting = len(v) > 3 and bool(v[3])
        if setting and key in stale:
            continue
        if c is None and not setting and v[2] in ("K", "T"):   # a temperature or field no condition says was held
            continue
        if c is not None and c.how == HELD and key == c.key and c.value is not None:
            v = (c.value, c.shown) + tuple(v[2:])
        out[key] = v
    return out
