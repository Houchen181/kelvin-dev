"""The portal's lab-ops basics (F3 #20, #25): Help and the first-run checklist, a run's or a day's record for an ELN,
each instrument's calibration, and approval cards in the reader's language. app.py mounts these routes; they are for
the Kelvin computer (phones get a card's translation with the lab's state)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import unquote

from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from .. import cardlang, eln, guide, profiles

MAX_SHOWN = 6   # drives listed by name in the checklist, the rest counted


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def role_of(runtime: Any) -> Optional[str]:
    """The person's role in this lab (owner, operator, trainee), None without roles: what their first screen is for."""
    try:
        return runtime.role()
    except Exception:
        return None


def checklist(runtime: Any, settings: Any, home: Any) -> List[Dict[str, Any]]:
    """What a lab needs before Kelvin is trusted with it, each with done or not, why, and where to do it (action:
    lab, cards, pin, phone, data, roles, sample, help). Read from what Kelvin keeps; nothing is asked of an instrument.
    A trainee's is a trainee's (trainee_checklist): Jordan's was the PI's setup list, which told him "No instruments
    yet" beside a Lab panel of ten (F096, F101, F178)."""
    if role_of(runtime) == "trainee":
        return trainee_checklist(runtime)
    lab = runtime.lab
    real = {n: i for n, i in lab.instruments.items() if not i.simulated}
    simulated = len(lab.instruments) - len(real)
    out: List[Dict[str, Any]] = []

    def item(key: str, title: str, done: bool, detail: str, action: str) -> None:
        out.append({"key": key, "title": title, "done": bool(done), "detail": detail, "action": action})

    mine = (runtime.lab_info or {}).get("kind") == "file" and bool(real)
    sims = "%d simulated instrument%s" % (simulated, "" if simulated == 1 else "s")
    item("lab", "Your lab is set up", mine,
         "Kelvin controls %s: %d instrument%s of your own." % (lab.config.name, len(real), "" if len(real) == 1
                                                                 else "s") if mine else
         "The Lab panel's %s move nothing real. Lab → Set up… finds your own and writes the lab config." % sims
         if simulated else "No instruments yet: Lab → Set up… finds yours and writes the lab config.", "lab")

    missing = sorted(n for n in lab.unavailable if n in real)
    drafts = sorted(n for n, i in real.items() if i.enabled and i.card.status == "draft")
    why = ["%s isn't connected" % n for n in missing] + ["%s's card is a draft nobody has reviewed (Lab → Cards…)" % n
                                                          for n in drafts]
    none = ("Only %s so far: nothing to check until your own are set up." % sims if simulated else
            "No instruments of your own yet.")
    item("instruments", "Instruments checked", bool(real) and not why,
         "; ".join(why) + "." if why else ("Every instrument answers, on a card a person reviewed." if real else
                                           none), "cards" if drafts else "lab")

    unreviewed = list(lab.config.unreviewed()) if real else []
    card_only = ["%s.%s" % (n, s.name) for n, i in real.items() for s in i.card.drives
                 if s.numeric and i.enabled and not i.config.limits.get(s.name)]
    why = []
    if unreviewed:
        why.append("Nobody has reviewed the limits of %s, which Kelvin added itself." % ", ".join(unreviewed))
    if card_only:
        named = ", ".join(card_only[:MAX_SHOWN]) + (" and %d more" % (len(card_only) - MAX_SHOWN)
                                                    if len(card_only) > MAX_SHOWN else "")
        why.append("On the card's limits, the maker's full range: %s. Set the lab's own with Limits… on each row "
                   "(Lab → Set up…)." % named)
    item("limits", "Limits set for your setup", bool(real) and not why, " ".join(why) if why else
         ("Every output has the lab's own limits." if real else none), "lab")

    owner = getattr(runtime, "owner", None)
    pin = bool(owner is not None and owner.is_set)
    roles = getattr(runtime, "roles", None)
    on = bool(roles is not None and roles.on)
    item("pin", "Lab owner's PIN", pin,
         "Set: limits, auto mode and unlocking another person's Hands on the sample need it." + (
             "" if on else " For students: Lab roles, beside the PIN, makes them trainees whose yes an operator or "
                           "you confirm.") if pin else
         "Not set: anyone at this computer can widen limits or switch on auto mode. Settings → Instruments → Lab "
         "owner's PIN.", "pin")
    if on:   # with no operator, every trainee's yes waits for an owner (Prof. Adeyemi, Y026)
        given = roles.all()
        operators = sorted(n for n, r in given.items() if r == "operator")
        owners = sorted(n for n, r in given.items() if r == "owner")
        # the procedures the owner pre-approved for trainees run on their own yes (LabRoles.preapprove: F010)
        sops = roles.sops() if hasattr(roles, "sops") else {}
        pre = " Trainees run %s alone, as written." % ", ".join(
            "%s v%s" % (n, v.get("version")) for n, v in sorted(sops.items())) if sops else ""
        item("roles", "Someone to confirm a trainee's yes", bool(operators),
             "Operators: %s; the owner%s too.%s" % (", ".join(operators), " (%s)" % ", ".join(owners) if owners else "",
                                                     pre)
             if operators else
             "No operator yet: %s trainee's yes waits for %s.%s Settings → Instruments → Lab roles: make a postdoc "
             "or a staff scientist an operator." % ("a" if sops else "every",
                                                   " or ".join(owners) + ", the owner" if owners else "the owner", pre),
             "pin")

    try:   # with its own token (Settings → Phone), or through the Kelvin hub
        phones = int(runtime.notifier.phones() or 0)
    except Exception:
        phones = len(settings.devices)
    item("phone", "A phone connected", bool(phones),
         "%d connected: approvals and alarms reach you away from the computer." % phones if phones else
         "None yet: Settings → Phone connects one to this computer, or sign in to the Kelvin iPhone app with a Kelvin "
         "hub account (not this computer's sign-in), so a request or an alarm in the night reaches you.", "phone")

    data = Path(runtime.data_dir)
    old = Path(home) / "virtual-lab"   # an older Kelvin's virtual lab's folder, which the first account took over
    chosen = data.resolve() != old.resolve()
    item("data", "Data folder", chosen,
         "Runs, the lab record and reports are saved in %s." % data if chosen else
         "Runs are saved in %s, the old virtual lab's folder. Choose your own in Settings → Data & reports." % data,
         "data")
    return out


def trainee_checklist(runtime: Any) -> List[Dict[str, Any]]:
    """A trainee's first screen: what they may do, who confirms their yes (by name), their device mounted and
    protected, and the quick start for their first week. The setup list is the owner's: Jordan, a new student, got
    "Your lab is set up", "Limits set for your setup" and "A phone connected" (F096, Y003, Q003, Q016)."""
    out: List[Dict[str, Any]] = []

    def item(key: str, title: str, done: bool, detail: str, action: str) -> None:
        out.append({"key": key, "title": title, "done": bool(done), "detail": detail, "action": action})

    # as the portal decides it (app.py device_view): protecting a device narrows, so it is anyone's; lifting or
    # changing a protection is not a trainee's. It said protection was an operator's, so a trainee alone at night
    # waited or swept unprotected (0.3.63's review)
    item("role", "You are a trainee here", True,
         "Yours: reading, measuring, runs that need no yes, protecting your device, Stop, Decline and Hands on the "
         "sample. An operator's or the owner's: limits, the lab config, auto mode, and lifting or changing a device's "
         "protection.", "help")
    given = runtime.roles.all() if getattr(runtime, "roles", None) is not None else {}
    who = ["%s (%s)" % (n, r) for r in ("operator", "owner") for n, r2 in sorted(given.items()) if r2 == r]
    item("confirm", "Who confirms your yes", bool(who),
         "When you approve a card, %s confirms it there, with their password (the owner also with the lab owner's "
         "PIN)." % " or ".join(who) if who else
         "Nobody can yet: ask the lab's owner to make someone an operator.", "help")
    try:
        m = runtime.mounted_view()
    except Exception:
        m = None
    name = (m or {}).get("device_name") or (m or {}).get("device") or ""
    protected = bool((m or {}).get("protection"))
    item("sample", "Your device, mounted and protected", bool(m) and protected,
         "Nothing mounted: choose your device under Sample in the Lab panel." if not m else
         "%s is mounted and protected." % (name or "The sample") if protected else
         "%s is mounted without protection: press Protect this device… in the Lab panel before you sweep its gate. "
         "Once it is set, an operator or the owner changes it." % (name or "The sample"), "sample")
    item("week", "Your first week as a trainee", False,
         "A short walk-through in Help: what is yours, what needs whom, a first look that drives nothing.", "help")
    return out


def routes(runtime: Any, settings: Any, home: Any, who: Callable[[Request], str],
           viewer: Optional[Callable[[Request], Any]] = None) -> List[Route]:
    """The routes, for app.py's list. who(request): the person asking, as the lab's record names them. viewer(request):
    who a day's record is for (the chat it is asked from, ?chat=: never another project's or chat's unshared work)."""
    home = Path(home)

    async def help_view(request: Request) -> Response:
        """GET ?q=words: what Kelvin's documentation answers, as kelvin_help gives it (guide.lookup): {answer: the
        passage that answers, whole, see_also: a few more, each {where, title, ref}}, leaving out makers and programs
        this lab doesn't have unless the words name them; ?ref=: one of those whole; ?section=doc.md › Heading: that
        section whole; ?anchor=safety.md#lab-roles (a link in the documentation: guide.anchored, ?doc= the document a
        link without one is in): that section whole; none: the sections to browse."""
        q, section = request.query_params.get("q", ""), request.query_params.get("section", "")
        ref = request.query_params.get("ref", "")
        anchor = request.query_params.get("anchor", "")
        if anchor.strip():
            got = await asyncio.to_thread(guide.anchored, anchor, request.query_params.get("doc", ""), True)
            return JSONResponse({"answer": got, "see_also": got.pop("see_also")}) if got else _error(
                404, "no such section")
        if section:
            text = await asyncio.to_thread(guide.section, section)
            return JSONResponse({"section": section, "text": text}) if text else _error(404, "no such section")
        if ref.strip():
            got = await asyncio.to_thread(guide.whole, ref, True)
            return JSONResponse({"answer": got, "see_also": got.pop("see_also")}) if got else _error(
                404, "no such passage")
        if q.strip():
            got = await asyncio.to_thread(guide.lookup, q, 4, guide.kit(runtime.lab))
            return JSONResponse({"q": q, "answer": got, "see_also": got.pop("see_also") if got else []})
        return JSONResponse({"topics": await asyncio.to_thread(guide.topics)})

    async def checklist_view(request: Request) -> Response:
        """GET: the first-run checklist. POST {hidden}: a person hides it from the start screen (Help keeps it)."""
        if request.method == "POST":
            body = await request.json()
            settings.update({"checklist": "hidden" if body.get("hidden") else ""})
        items = await asyncio.to_thread(checklist, runtime, settings, home)
        return JSONResponse({"items": items, "done": sum(1 for i in items if i["done"]), "total": len(items),
                             "hidden": settings.public().get("checklist") is False,
                             "role": await asyncio.to_thread(role_of, runtime)})

    async def cardtext(request: Request) -> Response:
        """POST {title, items, where, language}: a card as this person reads it (cardlang.py), shown as it comes
        in; the card itself, its answer and the record stay as Kelvin wrote them."""
        body = await request.json()
        items = body.get("items") if isinstance(body.get("items"), list) else []
        language = str(body.get("language") or settings.card_language)
        return JSONResponse(cardlang.card(str(body.get("title") or "")[:2000], [str(i)[:20000] for i in items[:60]],
                                          body.get("where"), language))

    def real(name: str) -> Any:
        inst = runtime.lab.instruments.get(name)
        if inst is None or inst.simulated:
            raise KeyError("no instrument %r on this computer" % name)
        return inst

    async def calibration_view(request: Request) -> Response:
        """GET: an instrument's calibration on record and where it stands. POST {due, calibrated, certificate, file,
        provider, serial, note}: a person records a calibration (kept with the earlier ones)."""
        name = request.path_params["name"]
        try:
            real(name)
            if request.method == "POST":
                body = await request.json()
                record = profiles.record_calibration(
                    home, name, body.get("due"), body.get("calibrated") or "", str(body.get("certificate") or ""),
                    who(request), str(body.get("serial") or ""), str(body.get("provider") or ""),
                    str(body.get("note") or ""), str(body.get("file") or ""))
                runtime.gate.log.write("calibration", by=who(request), instrument=name, due=record["due"],
                                       calibrated=record.get("calibrated"), certificate=record.get("certificate"))
            return JSONResponse(dict(profiles.calibration_view(home, name), name=name))
        except KeyError as e:
            return _error(404, e.args[0])
        except ValueError as e:
            return _error(400, str(e))

    async def certificate_view(request: Request) -> Response:
        """PUT (the file as the body, its name in X-File-Name): keep a calibration certificate in the instrument's
        folder, for the record that names it. GET ?file=: open one."""
        name = request.path_params["name"]
        try:
            real(name)
            if request.method == "PUT":
                data = await request.body()
                kept = await asyncio.to_thread(profiles.save_certificate, home, name,
                                               unquote(request.headers.get("x-file-name", "")), data)
                return JSONResponse({"file": kept})
            path = profiles.certificate_path(home, name, request.query_params.get("file", ""))
        except KeyError as e:
            return _error(404, e.args[0])
        except ValueError as e:
            return _error(400, str(e))
        return FileResponse(path, media_type=profiles.CERT_KINDS.get(path.suffix.lower(), "application/octet-stream"),
                            filename=path.name)

    async def eln_view(request: Request) -> Response:
        """A run's (/api/runs/{id}/eln) or a day's (/api/eln?day=YYYY-MM-DD) record as Markdown with its figures,
        as a .zip to put in an ELN. It is kept in the data folder's eln/ too."""
        run_id = request.path_params.get("run_id")
        day = "" if run_id else request.query_params.get("day", "today")
        seen = viewer(request) if viewer is not None and not run_id else None   # a day's: the asking chat's view
        try:
            with runtime.viewing(seen):
                result = await asyncio.to_thread(eln.export, runtime, [run_id] if run_id else None, day, 0,
                                                 who(request))
            data = await asyncio.to_thread(eln.zipped, result["folder"])
        except KeyError as e:
            return _error(404, e.args[0] if e.args else "no such run")
        except ValueError as e:
            return _error(400, str(e))
        except OSError as e:
            return _error(500, "Could not write the record: %s" % e)
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="%s.zip"' % result["name"],
                                 "X-Kelvin-Saved": json.dumps(result["path"])})

    return [
        Route("/api/help", help_view),
        Route("/api/checklist", checklist_view, methods=["GET", "POST"]),
        Route("/api/cardtext", cardtext, methods=["POST"]),
        Route("/api/instruments/{name}/calibration", calibration_view, methods=["GET", "POST"]),
        Route("/api/instruments/{name}/calibration/certificate", certificate_view, methods=["GET", "PUT"]),
        Route("/api/runs/{run_id}/eln", eln_view),
        Route("/api/eln", eln_view),
    ]
