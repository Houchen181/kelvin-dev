"""Why an instrument, or a connection to one, doesn't work, looked into layer by layer and only read: for the agent to
find the cause before it asks the person or tries again. The troubleshooting plan the person approved (2026-12-09):
on a lab's PC the agent couldn't see these layers, so it guessed a cause, asked, or made the same call again.

  1. Kelvin's record: whether Kelvin has it connected (and why not), when it last answered, what it first didn't.
  2. The device: there or not (a serial port in Windows' own list, a USB instrument by its IDs, a host's port that
     opens or not, a GPIB bus Kelvin found hung), and what this computer calls it.
  3. Who holds it: the program with its serial port open (one that was ended and can't go, said so), PICam's
     holders, the programs with VISA loaded.
  4. The maker's program: whether it runs, and its last failure in Windows' log (makererrors).
  5. Its state: a GPIB instrument's status byte, by a serial poll.
  6. Kelvin's setup against what is there: a LightField experiment's saved name, MultiPyVu's own port.

Nothing is sent to an instrument but a serial poll (its status byte: nothing it must parse or answer as a query), and
nothing is changed."""
from __future__ import annotations

import re
import socket
import time
from typing import Any, List, Optional, Tuple

REACH_S = 3.0            # a host's port, tried this long (Windows says a closed port's refusal after about 2 s)
RECENT_S = 3600.0        # a maker's program's failures in Windows' log, this far back
PORTS = {"qd": 0, "anc300": 7230, "jsonrpc": 9090, "zmq": 5555}   # a scheme's port when the address gives none (qd:
# MultiPyVu's own, read where it is installed: multipyvu_port)
STB_BITS = ((4, "a reply waits to be read"), (5, "an event is set (an error?)"), (2, "its error queue isn't empty"),
            (6, "it asks for service"))
LIGHTFIELD = ("AddInProcess.exe", "AddInProcess32.exe", "LightField.exe")


def report(rt: Any, target: str) -> str:
    """The layers of an instrument of the lab (by its name) or of an address, in words, each with what was found."""
    target = (target or "").strip()
    lab = rt.lab
    if not target:
        return "diagnose what? an instrument of the lab (%s), or an address" % ", ".join(sorted(lab.instruments))
    inst = lab.instruments.get(target)
    address = inst.config.address if inst is not None else target
    lines = ["%s%s:" % (target, " (%s)" % address if inst is not None else "")]
    for title, look in (("Kelvin's record", lambda: _record(inst) if inst is not None else
                         ["not an instrument of this lab: looked into as an address"]),
                        ("The device", lambda: _device(rt, address)),
                        ("Who holds it", lambda: _holders(address)),
                        ("The maker's program", lambda: _program(address)),
                        ("Its state", lambda: _state(rt, target, inst)),
                        ("Kelvin's setup", lambda: _setup(rt, address))):
        try:
            found = look()
        except Exception as e:   # one layer that can't be looked into says so; the others still are
            found = ["couldn't look (%s)" % (str(e).splitlines()[0][:160] if str(e).strip() else type(e).__name__)]
        if found:
            lines.append(title + ":")
            lines += ["  " + f for f in found]
    return "\n".join(lines)


def _when(t: Optional[float]) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else "?"


def _record(inst: Any) -> List[str]:
    out = []
    if not inst.enabled:
        out.append("disconnected from Kelvin in the Lab panel (ask_to_switch_on)")
    why = inst.unavailable
    out.append("not connected: %s" % why if why else "connected")
    h = inst.health
    if h.answered_at:
        out.append("last answered at %s (%s)" % (_when(h.answered_at), h.last_ok or "a command"))
    else:
        out.append("hasn't answered since Kelvin connected it")
    if h.fails:
        out.append("hasn't answered %d time%s in a row, first %s at %s: %s" % (
            h.fails, "" if h.fails == 1 else "s", h.first_failed or "a command", _when(h.first_failed_at),
            h.lost_text or "no answer"))
    return out


def _scheme(address: str) -> str:
    return address.split("://", 1)[0].lower() if "://" in address else ""


def host_port(address: str, rt: Any = None) -> Optional[Tuple[str, int]]:
    """The host and port a network address connects to (a VISA socket, VXI-11, HiSLIP, a maker's network address);
    None for one that isn't on the network."""
    m = re.match(r"^TCPIP\d*::([^:]+)::(\d+)::SOCKET$", address, re.I)
    if m:
        return m.group(1), int(m.group(2))
    m = re.match(r"^TCPIP\d*::([^:]+)::(?:(inst\d*)|(hislip\d*))(?:::INSTR)?$", address, re.I)
    if m:
        return m.group(1), 111 if m.group(2) else 4880
    scheme = _scheme(address)
    if scheme in PORTS:
        m = re.match(r"^\w+://\[?([^/\]:?]+)\]?(?::(\d+))?", address)
        if m and m.group(1):
            port = int(m.group(2)) if m.group(2) else (multipyvu_port(rt) if scheme == "qd" else PORTS[scheme])
            return m.group(1), port
    return None


def reach(host: str, port: int, seconds: float = REACH_S) -> str:
    """Whether a host's port opens, in words."""
    try:
        socket.create_connection((host, port), timeout=seconds).close()
        return "%s:%d opens (something listens there)" % (host, port)
    except ConnectionRefusedError:
        return "%s:%d refused: the host is there, but nothing listens on that port" % (host, port)
    except socket.timeout:
        return "%s:%d: no answer within %g s (the host off, another network, or a firewall)" % (host, port, seconds)
    except OSError as e:
        return "%s:%d: %s" % (host, port, str(e).splitlines()[0][:120] if str(e).strip() else type(e).__name__)


def _usb_ids(address: str) -> Optional[Tuple[int, int]]:
    m = re.match(r"^USB\d*::(0x[0-9a-f]+|\d+)::(0x[0-9a-f]+|\d+)::", address, re.I)
    return (int(m.group(1), 0), int(m.group(2), 0)) if m else None


def _device(rt: Any, address: str) -> List[str]:
    from . import portholders, probe
    from .adapters import BUSES, bus_of
    port = portholders.port_name(address)
    if port:
        found = probe.serial_device(port)
        return ["%s isn't among this computer's serial ports now (unplugged, switched off, or its driver didn't load)"
                % port if found is None else "%s is there: %s" % (port, probe.serial_words(found))]
    out = []
    bus = bus_of(address)
    if bus:
        out.append("%s: %s" % (bus, "hung: Kelvin stopped sending on it (clear_bus)" if bus in BUSES.hung else
                               "Kelvin hasn't found it hung"))
    hp = host_port(address, rt)
    if hp:
        out.append(reach(*hp))
    ids = _usb_ids(address)
    if ids:
        there = [d for d in probe.usb_devices() if (d.get("vid"), d.get("pid")) == ids]
        out.append("USB %04x:%04x %s" % (ids[0], ids[1], "is plugged in: " + ", ".join(
            (d.get("names") or ["a device"])[0] for d in there) if there else "isn't plugged in now"))
    return out


def _holders(address: str) -> List[str]:
    from . import portholders
    port = portholders.port_name(address)
    if port:
        found = portholders.holders(port)
        return [portholders.say(port, found) or "no program has %s open" % port]
    scheme = _scheme(address)
    if scheme == "picam":
        from . import princeton
        out = []
        for h in princeton.picam_holders():
            n = len(h.get("locks") or [])
            out.append("%s (process %d) %s" % (
                h["name"], h["pid"],
                "was ended but can't finish ending, and holds %d of PICam's locks: free_picam_locks %d" % (n, h["pid"])
                if h["state"] == "ending" and n else
                "was ended but can't finish ending" if h["state"] == "ending" else
                "is LightField's add-in host, left running after its LightField closed: end it in Task Manager"
                if h["addin"] and h["host"] == "gone" else "has PICam loaded"))
        return out or ["no other program has PICam loaded, nor holds the lock its start takes"]
    if address.upper().startswith(("GPIB", "USB", "TCPIP", "ASRL", "PRLGX")) or "::" in address:
        users = portholders.visa_users()
        return ["programs with VISA loaded (one may hold its session): " + portholders.named(users)] if users else []
    return []


def _program(address: str) -> List[str]:
    """The maker's program behind a driver's address: whether it runs, and its last failure in Windows' log."""
    if _scheme(address) not in ("picam", "lightfield"):
        return []
    from . import makererrors
    out = []
    try:
        import psutil
        names = {str(p.info.get("name") or "").lower() for p in psutil.process_iter(["name"])}
        out.append("LightField %s" % ("is running" if "lightfield.exe" in names else "isn't running"))
    except Exception:
        pass
    found = makererrors.recent(LIGHTFIELD, time.time() - RECENT_S)
    if found:
        out.append("Windows' log, the last hour: " + "; ".join(
            "%s at %s: %s" % (e["source"], e["when"][:19].replace("T", " "), makererrors.words(e)) for e in found[:3]))
    else:
        out.append("Windows' log has no crash of LightField or its add-in host in the last hour")
    return out


def _state(rt: Any, name: str, inst: Any) -> List[str]:
    """A connected GPIB instrument's status byte, by a serial poll (asks it nothing): not while a run uses the lab, nor
    on a bus Kelvin found hung."""
    from .adapters import BUSES, bus_of
    if inst is None or inst.unavailable or not inst.enabled:
        return []
    bus = bus_of(inst.config.address)
    poll = getattr(inst.backend, "status_byte", None)
    if not bus or poll is None:
        return []
    if bus in BUSES.hung:
        return ["not polled: %s is hung (clear_bus)" % bus]
    if rt.running_now():
        return ["not polled: %s is running" % rt.running_now()]
    try:
        stb = poll()
    except AttributeError:
        return []
    except Exception as e:
        return ["a serial poll didn't come back (%s): it may be stuck, or the bus with it" % (
            str(e).splitlines()[0][:120] if str(e).strip() else type(e).__name__)]
    bits = [w for bit, w in STB_BITS if stb >> bit & 1]
    return ["status byte %d by a serial poll%s" % (stb, ": " + ", ".join(bits) if bits else " (nothing pending)")]


def multipyvu_port(rt: Any = None) -> int:
    """The port MultiPyVu's server listens on, as the MultiPyVu Kelvin installed says (its project_vars.PORT), else
    its documented one (drivers.MULTIPYVU_PORT)."""
    from . import envs
    from .drivers import MULTIPYVU_PORT
    site = envs.site_packages(envs.DRIVERS, getattr(rt, "home", None))
    if site is not None:
        for path in (site / "MultiPyVu" / "project_vars.py", site / "multipyvu" / "project_vars.py"):
            try:
                m = re.search(r"(?m)^\s*PORT\s*[:=][^\d\n]*(\d{2,5})", path.read_text(encoding="utf-8",
                                                                                     errors="replace"))
            except OSError:
                continue
            if m:
                return int(m.group(1))
    return MULTIPYVU_PORT


def _setup(rt: Any, address: str) -> List[str]:
    scheme = _scheme(address)
    if scheme == "lightfield":
        from . import lightfield
        wanted = address.split("://", 1)[1].split("?", 1)[0].strip("/")
        saved = lightfield.saved_experiments(None)
        if not wanted or saved is None:
            return []
        found, near = lightfield.resolve(wanted, saved)
        if found == wanted:
            return ["LightField has an experiment saved as %r" % wanted]
        if found:
            return ["LightField's experiment %r is saved as %r: Kelvin loads that one" % (wanted, found)]
        return ["LightField has no experiment saved as %r%s (saved: %s)" % (
            wanted, "; did you mean %s?" % " or ".join(near) if near else "", ", ".join(saved[:12]) or "none")]
    if scheme == "qd":
        given = re.match(r"^qd://[^/:]+:(\d+)", address)
        own = multipyvu_port(rt)
        if given and int(given.group(1)) != own:
            return ["the address names port %s; MultiPyVu's server listens on %d unless set otherwise: qd://<computer> "
                    "uses its own" % (given.group(1), own)]
    return []
