"""A procedure on one printed page for a student (procedure_handout): what they do step by step, the limits they
can't pass, who says yes, and what to do if something trips. Dr. Larsen asked for it in round 6 ("a printable
one-page handout from a procedure").

Everything on it is this lab's: the limits are the instruments' as the gate holds them (the lab config's, narrowed
to a mounted device's), the interlocks the lab config's, and the people the lab's roles. It reads the lab and
writes two files (a PDF of one page and its markdown, under the data folder's reports/handouts); it changes
nothing, so nobody is asked."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

SIZES = (10.0, 9.5, 9.0, 8.5, 8.0, 7.5, 7.0)
MIN_SIZE = SIZES[-1]
SECTIONS = ("Step by step", "Limits you can't pass", "Who says yes", "If something trips")


def _num(x: Any) -> str:
    from .cards import exact
    try:
        return exact(float(x))
    except (TypeError, ValueError):
        return str(x)


def _sets(plan: Any) -> List[Tuple[str, List[Any]]]:
    """Each setting a plan sets, with every value it gives it: its setup, its sweeps, a ramp's legs, its after."""
    out: Dict[str, List[Any]] = {}
    for st in plan.setup:
        out.setdefault(st.key, []).append(st.value)
    for key, values in plan.swept_settings():
        out.setdefault(key, []).extend(values)
    ramp = plan.ramp
    if ramp is not None:
        out.setdefault(ramp.key, []).extend(seg.to for seg in ramp.segments)
    for st in plan.after:
        out.setdefault(st.key, []).append(st.value)
    return list(out.items())


def _spec(rt: Any, key: str) -> Tuple[Any, Any]:
    instr, _, param = key.partition(".")
    inst = rt.lab.instruments.get(instr)
    try:
        return inst, inst.spec(param)
    except Exception:
        return None, None


def _said(values: List[Any], unit: str, spec: Any = None) -> str:
    """The values a step gives a setting, as a person reads them: "0 … 0.2 V", a switch "on"."""
    if spec is not None and (spec.type == "bool" or all(isinstance(v, bool) for v in values)):
        on, off = spec.words or ("on", "off")
        return ", ".join(dict.fromkeys(on if v and str(v).lower() not in ("0", "off", "false") else off
                                       for v in values))
    nums = []
    for v in values:
        try:
            nums.append(float(v))
        except (TypeError, ValueError):
            return ", ".join(dict.fromkeys(str(x) for x in values))
    lo, hi = min(nums), max(nums)
    text = _num(lo) if lo == hi else "%s … %s" % (_num(lo), _num(hi))
    return text + (" " + unit if unit else "")


def _away(spec: Any, values: List[Any]) -> bool:
    """Whether setting these values drives the sample away from safe (a drive, or a switch that applies one)."""
    if not (spec.is_drive or spec.enables):
        return False
    return any(str(v).lower() not in (str(spec.safe).lower(), "none") for v in values) if spec.safe is not None \
        else True


def _people(rt: Any) -> Tuple[List[str], List[str]]:
    roles = getattr(rt, "roles", None)
    if roles is None or not getattr(roles, "on", False):
        return [], []
    try:
        given = roles.all()
    except Exception:
        return [], []
    return (sorted(n for n, r in given.items() if r == "owner"), sorted(n for n, r in given.items() if r == "operator"))


def build(rt: Any, procedure: str, version: int = 0) -> Dict[str, Any]:
    """The handout of a saved procedure, as sections of lines (markdown, bold with **). KeyError: no such
    procedure; ValueError: its text doesn't parse."""
    from .procedures import parse
    book = rt._procedures()
    text, n = book.text(procedure, int(version or 0))
    doc = parse(text)
    steps: List[str] = []
    limits: Dict[str, str] = {}
    for i, s in enumerate(doc["steps"], 1):
        check = " Check: %s." % str(s["expect"]).strip().rstrip(".") if s.get("expect") else ""
        if str(s["by"]).lower() == "hand":
            steps.append("%d. **%s** (you, by hand): %s%s Then tell Kelvin it is done." % (
                i, s["name"], str(s["do"]).strip(), check))
            continue
        try:
            plan = rt._plan(s["plan"], named=True)
        except Exception as e:
            steps.append("%d. **%s** (Kelvin runs it): its plan doesn't check against this lab now (%s); ask before "
                         "you run it.%s" % (i, s["name"], str(e).splitlines()[0][:120] if str(e) else "", check))
            continue
        said, away = [], False
        for key, values in _sets(plan):
            inst, spec = _spec(rt, key)
            if spec is None:
                continue
            said.append("%s %s" % (key, _said(values, spec.unit, spec)))
            away = away or _away(spec, values)
            lim = inst.limits(spec.name) if spec.numeric else None
            if lim is not None and key not in limits:
                limits[key] = "%s: this procedure uses %s; the limit is %s (%s). Kelvin refuses anything past it." % (
                    key, _said(values, spec.unit), _limits(lim, spec.unit), inst.limits_where(spec.name))
            for lk in getattr(rt.lab.config, "interlocks", []) or []:
                if lk.drive == key:
                    limits.setdefault(key + " interlock", "%s moves away from safe only while %s (an interlock)." % (
                        key, lk.require.text))
        reads = ", ".join("%s.%s" % k for k in plan.measure)
        what = "sets %s" % ", ".join(said) if said else "sets nothing"
        steps.append("%d. **%s** (Kelvin runs it): %s%s. %s%s" % (
            i, s["name"], what, ", reads %s" % reads if reads else "",
            "It asks for a yes on a card first." if away else
            "It drives nothing away from safe, so it goes ahead without a card.", check))
    owners, operators = _people(rt)
    boss = " or ".join(owners) if owners else ("the lab owner" if rt.pin_set() else "your supervisor")
    who: List[str] = []
    if not rt.pin_set():
        who.append("No lab owner's PIN is set: anyone at this computer may approve a card or widen a limit. Before "
                   "you do either, ask your supervisor.")
    elif not owners and not operators:
        who.append("A card asking for a yes: whoever is at the portal may approve it.")
        who.append("Widening a limit, the lab config or auto mode takes the lab owner's PIN. Ask the lab owner.")
    else:
        names = ["%s (operator)" % o for o in operators] + ["%s (owner)" % o for o in owners]
        named = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]
        who.append("A card asking for a yes: you may approve it, and %s confirms it at the card." % named)
        if not operators:
            who.append("With no operator, every trainee's yes waits for the owner.")
        who.append("Limits, the lab config, auto mode and lifting a device's protection are not yours: ask %s." % named)
    trips = ["Press **Stop**: it stops what runs, the queue and the open cards at once.",
             "**Bring to safe** sets every instrument to its safe values: outputs off, levels to safe, a field down.",
             "After an alarm or a trip nothing drives that instrument until someone says **Got it** (after a gate's "
             "trip, **Device checked**): tell %s before you go on." % boss,
             "Before you touch the sample, press **Hands on the sample**."]
    lab = str(getattr(rt.lab.config, "name", "") or "")
    return {"name": str(doc["procedure"]).strip(), "version": n, "description": str(doc.get("description") or "")
            .strip(), "lab": lab, "day": datetime.now().strftime("%d %b %Y"),
            "sections": [("Step by step", steps),
                         ("Limits you can't pass", list(limits.values()) or [
                             "This procedure sets nothing with a limit."]),
                         ("Who says yes", who), ("If something trips", trips)]}


def _limits(lim: Any, unit: str) -> str:
    from .cards import limits_text
    return limits_text(lim, unit)


def markdown(h: Dict[str, Any]) -> str:
    out = ["# %s: a handout" % h["name"], ""]
    if h["description"]:
        out += [h["description"], ""]
    out += ["Procedure %s v%d%s, %s." % (h["name"], h["version"], ", " + h["lab"] if h["lab"] else "", h["day"]), ""]
    for title, lines in h["sections"]:
        out += ["## " + title, ""]
        out += [x if title == "Step by step" else "- " + x for x in lines]
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def write_pdf(h: Dict[str, Any], path: Path) -> None:
    """The handout on one page: smaller type until it fits, then the steps that don't fit left to the markdown."""
    from .reports.pdf import (BOTTOM, BRAND, INK, MARGIN, MUTED, PAPER, TOP, WIDTH, Canvas, wrap, write_pdf_pages)

    def laid(size: float, steps: int) -> Tuple[List[Tuple[str, float, str, str, float]], float]:
        """The page's rows at this size, and how far down they reach (each row takes 1.32 of its size)."""
        rows: List[Tuple[str, float, str, str, float]] = [("%s: a handout" % h["name"], size * 1.7, "bold", BRAND, 0.0)]
        for line in ([h["description"]] if h["description"] else []) + [
                "Procedure %s v%d%s, %s." % (h["name"], h["version"], ", " + h["lab"] if h["lab"] else "", h["day"])]:
            rows += [(part, size, "regular", MUTED, 0.0) for part in wrap(line, WIDTH, size)]
        for title, lines in h["sections"]:
            rows += [("", size * 0.6, "regular", INK, 0.0), (title, size * 1.25, "bold", BRAND, 0.0)]
            shown = lines
            if title == "Step by step" and steps < len(lines):
                shown = lines[:steps] + ["(%d more steps than fit this page: the .md file beside it has them all.)"
                                         % (len(lines) - steps)]
            for x in shown:
                lead = "" if title == "Step by step" else "- "
                for k, part in enumerate(wrap(x.replace("**", ""), WIDTH - 12, size)):
                    rows.append(((lead if k == 0 else "") + part, size, "regular", INK, 0.0 if k == 0 else 12.0))
                rows.append(("", size * 0.2, "regular", INK, 0.0))
        return rows, TOP + sum(r[1] * 1.32 for r in rows)

    n_steps = len(h["sections"][0][1])
    rows, height = laid(SIZES[0], n_steps)
    for size in SIZES:
        rows, height = laid(size, n_steps)
        if height <= BOTTOM:
            break
    while height > BOTTOM and n_steps > 1:
        n_steps -= 1
        rows, height = laid(MIN_SIZE, n_steps)
    c = Canvas(PAPER)
    y = TOP
    for text, size, font, color, indent in rows:
        y += size * 1.32
        if text:
            c.text(MARGIN + indent, y, text, size, font, color)
    c.line(MARGIN, BOTTOM + 8, MARGIN + WIDTH, BOTTOM + 8, MUTED, 0.5, dash=True)
    c.text(MARGIN, BOTTOM + 20, "Kelvin, %s: keep it by the setup. Limits and people as the lab had them that day."
           % h["day"], 7.5, "regular", MUTED)
    write_pdf_pages([c], path, "%s: a handout" % h["name"], "procedure %s v%d" % (h["name"], h["version"]))


def write(rt: Any, procedure: str, version: int = 0) -> str:
    """procedure_handout: the PDF and its markdown in the data folder's reports/handouts, and what the page says."""
    from .procedures import _key
    try:
        h = build(rt, procedure, version)
    except KeyError as e:
        return "no procedure: %s" % (e.args[0] if e.args else e)
    except ValueError as e:
        return "no handout: %s" % e
    folder = Path(rt.reports_dir) / "handouts"
    folder.mkdir(parents=True, exist_ok=True)
    stem = folder / ("%s-v%d" % (_key(h["name"]), h["version"]))
    text = markdown(h)
    stem.with_suffix(".md").write_text(text, encoding="utf-8")
    write_pdf(h, stem.with_suffix(".pdf"))
    return "handout for procedure %s v%d, one page: %s (and its markdown beside it)\n\n%s" % (
        h["name"], h["version"], stem.with_suffix(".pdf"), text.strip())
