"""Find the instruments connected to this computer and match them to cards.

Discovery only asks instruments who they are (*IDN? or the card's own identity query). It never sets anything,
so it is safe to run with a sample mounted. Serial ports are tried with each card's own framing (baud rate,
data bits, parity, terminations) rather than a blind sweep. Instruments the lab already uses are left alone.
An identity reply no card matches is looked up in the instrument collection (`catalog`, collection.py), which
names the instrument and says where its maker publishes the manual. One that doesn't answer is named by its USB ID where
it has one (by_usb, usbids.py): Kelvin's card for that ID, the collection's entry that lists it, or at least its maker,
with the collection's instruments from that maker it may be; a generic USB-serial chip's ID (an FTDI's, a CH340's)
names nothing. Behind a Prologix adapter (prologix.py: a GPIB-USB found among the serial ports, which answers ++ver,
and the adapters the lab's instruments are on), every GPIB address is asked *IDN? in turn, as VISA's instruments are on
a GPIB card.

    python -m labharness.discovery                 # list what is connected
    python -m labharness.discovery --write lab.yaml   # and draft a lab config to review
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import usbids
from .adapters import (AdapterError, apply_serial_settings, is_serial, lost_kind, resource_manager, resource_name,
                       timed_out)
from .cards import Card, CardRegistry

SHORT_NAMES = {"source-meter": "smu", "lock-in": "lockin", "temperature-controller": "tc", "magnet-supply": "magnet",
               "laser": "laser", "laser-driver": "laser", "power-meter": "pm", "preamp": "preamp", "multimeter": "dmm",
               "nanovoltmeter": "nvm", "function-generator": "fg", "vna": "vna", "motion-stage": "stage",
               "current-source": "isrc", "voltage-source": "vsrc", "pulse-generator": "pg",
               "microwave-source": "mw", "rf-source": "rf", "photon-counter": "counter", "awg": "awg",
               "delay-generator": "dg", "aom-driver": "aom", "eom-driver": "eom", "power-supply": "psu"}
DEFAULT_SERIAL = [(9600, "\n"), (115200, "\n"), (19200, "\r\n"), (57600, "\r\n")]


@dataclass
class Found:
    address: str
    idn: str = ""
    card_id: Optional[str] = None
    model: str = ""
    kind: str = ""
    how: str = ""          # "identity reply", "USB ID", or why nothing matched
    settings: str = ""     # serial settings that answered, e.g. "57600 7O1"
    in_lab: Optional[str] = None
    serial: Dict[str, Any] = field(default_factory=dict)   # those settings, as a card's or lab's connection
    collection: str = ""   # no card matches, but the instrument collection knows it: its id there
    manuals: List[str] = field(default_factory=list)   # and the addresses of its public manuals
    usb: str = ""          # its USB ID (VID:PID), when it is on USB and this computer says so
    software: List[str] = field(default_factory=list)   # and, briefly, its drivers, SDKs and examples there

    def suggest_name(self, taken: Iterable[str] = ()) -> str:
        base = SHORT_NAMES.get(self.kind, re.sub(r"[^a-z0-9]+", "", self.kind.lower()) or "instr")
        taken = set(taken)
        if base not in taken:
            return base
        i = 2
        while "%s%d" % (base, i) in taken:
            i += 1
        return "%s%d" % (base, i)

    def line(self) -> str:
        where = " (in this lab as %s)" % self.in_lab if self.in_lab else ""
        if self.card_id:
            return "%s: %s → card %s (%s)%s" % (self.address, self.model, self.card_id, self.kind, where)
        if self.idn and self.collection:
            return ("%s: %s (%s in the instrument collection) answered, but there is no card for it yet; a card can be "
                    "drafted from its manual%s%s%s" % (
                        self.address, self.model, self.collection, " (%s)" % self.manuals[0] if self.manuals else "",
                        " or an open driver; the collection lists %s" % "; ".join(self.software) if self.software else "",
                        where))
        if self.idn:
            return "%s: answered %r but no card matches; a card can be drafted for it%s" % (self.address, self.idn[:80], where)
        if self.collection:   # named by its USB ID: it said nothing of who it is
            return ("%s: %s (%s in the instrument collection, by its USB ID %s) didn't say who it is, and there is no "
                    "card for it yet; a card can be drafted from its manual%s%s%s" % (
                        self.address, self.model, self.collection, self.usb,
                        " (%s)" % self.manuals[0] if self.manuals else "",
                        " or an open driver; the collection lists %s" % "; ".join(self.software) if self.software else "",
                        where))
        return "%s: %s%s" % (self.address, self.how or "no answer", where)


def match_card(idn: str, registry: CardRegistry) -> Optional[Card]:
    """The card whose identity pattern fits this reply; the most specific pattern wins."""
    hits = [c for c in registry if c.idn_pattern and re.search(c.idn_pattern, idn, re.I)]
    return max(hits, key=lambda c: len(c.idn_pattern or "")) if hits else None


# any instrument's: no card follows from the address alone
GENERIC_SCHEMES = ("http", "https", "lib", "serial", "visa", "sim", "modbus", "jsonrpc", "zmq")
_OPTION = re.compile(r"[?&]([a-z0-9_]+=[^&\s\"',)]+)", re.I)


def by_scheme(address: str, registry: CardRegistry) -> List[Card]:
    """The cards for a maker's-driver address (qd://... is a Quantum Design system: qd/multivu), from the addresses
    the cards themselves give; where several share the scheme, those whose example has the address's options
    (andor://0?sdk=2 is the SDK2 camera), then those that name it most."""
    scheme = address.split("://", 1)[0].lower() if "://" in address else ""
    if not scheme or scheme in GENERIC_SCHEMES:
        return []
    hits = []
    for card in registry:
        text = json.dumps(card.data, ensure_ascii=False) if card.data else " ".join(card.notes)
        examples = re.findall(r"(?<![a-z0-9])%s://[^\s\"',)]*" % re.escape(scheme), text, re.I)
        if examples:
            hits.append((card, examples))
    options = set(o.lower() for o in _OPTION.findall(address))
    if len(hits) > 1 and options:
        same = [h for h in hits if options & {o.lower() for e in h[1] for o in _OPTION.findall(e)}]
        hits = same or hits
    if len(hits) > 1:
        most = max(len(examples) for _, examples in hits)
        hits = [h for h in hits if len(h[1]) == most]
    return [card for card, _ in hits]


def _words(text: str) -> List[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in ("model", "the", "and", "card")]


def cards_named(name: str, registry: CardRegistry) -> List[Card]:
    """The cards a name means (american-magnetics/430, AMI 430, smc100, Mercury iTC): the card with that id, else those
    whose id or model has every word of the name that has a digit in it and one of its other words (the maker's), or,
    for a name without a number, all of its words."""
    flat = re.sub(r"[^a-z0-9]+", "", name.lower())
    exact = [c for c in registry if re.sub(r"[^a-z0-9]+", "", c.id.lower()) == flat]
    if exact or not flat:
        return exact
    words = _words(name)
    numbered = [w for w in words if any(ch.isdigit() for ch in w)]
    plain = [w for w in words if w not in numbered and len(w) > 2]

    def near(w: str, mine: set) -> bool:
        return w in mine or any(m.startswith(w) or w.startswith(m) for m in mine if len(m) > 2)
    out = []
    for card in registry:
        have = " ".join([card.id, card.model, card.vendor]).lower()
        mine = set(_words(have))
        if numbered:   # a model number as a word, or inside one (smc100 in newport/smc100), never a bare digit or two
            fits = all(w in mine or len(w) > 2 and w in re.sub(r"[^a-z0-9]+", "", have) for w in numbered) and \
                (not plain or any(near(w, mine) for w in plain))
        else:
            fits = bool(plain) and all(near(w, mine) for w in plain)
        if fits:
            out.append(card)
    return out


def card_for(address: str, registry: CardRegistry, idn: str = "", name: str = "") -> Tuple[Optional[Card], str]:
    """The card for an instrument Kelvin is about to add, before anyone drafts one: the one named (by id, or by maker
    and model: name), the one its identity reply matches, or the one its driver address calls for (qd://). (card,
    how it was found), or (None, why not: the candidates when several fit)."""
    if name:
        named = cards_named(name, registry)
        if len(named) == 1:
            return named[0], "" if named[0].id == name.strip() else "its name (%s)" % name
        if named:
            return None, "several cards fit %r: %s; give card=<one of them>" % (name, ", ".join(c.id for c in named))
        return None, "there is no card %r" % name
    if idn:
        card = match_card(idn, registry)
        if card is not None:
            return card, "its identity reply"
    schemed = by_scheme(address, registry)
    if len(schemed) == 1:
        return schemed[0], "its address (%s://)" % address.split("://", 1)[0]
    if schemed:
        return None, "several cards fit %s addresses: %s; give card=<one of them>" % (
            address.split("://", 1)[0], ", ".join(c.id for c in schemed))
    return None, ""


def find_cards(query: str, registry: CardRegistry, catalog: Any = None, limit: int = 10) -> Dict[str, Any]:
    """Kelvin's cards (its own, the instrument collection's and the lab's, as the registry has them) and the
    collection's instruments that have no card yet, for a query: words (maker, model, kind), an identity reply, or a
    driver address. {cards: [Card], entries: [collection entries without a card]}, the best first."""
    query = (query or "").strip()
    if "://" in query:
        return {"cards": by_scheme(query, registry)[:limit], "entries": []}
    cards: List[Card] = []
    entries: List[Dict[str, Any]] = []
    if "," in query and len(query) > 12:   # an identity reply: what it matches
        card = match_card(query, registry)
        cards = [card] if card else []
        entry = catalog.instrument_for(query) if catalog is not None else None
        if entry and not isinstance(entry.get("card"), dict):
            entries.append(entry)
        if cards or entries:
            return {"cards": cards, "entries": entries}
    words = [w for w in _words(query) if len(w) > 1]
    if not words:
        return {"cards": sorted(registry, key=lambda c: c.id)[:limit] if not query else [], "entries": []}

    def score(text: str, name: str) -> int:
        hay, title = set(_words(text)), set(_words(name))
        hits = [w for w in words if w in hay or (len(w) > 3 and any(h.startswith(w) for h in hay))]
        if len(hits) < len(words) and not any(any(ch.isdigit() for ch in w) and w in hay for w in words):
            return 0   # every word, or the model number
        return sum(3 if w in title else 1 for w in hits)
    ranked = []
    for card in registry:
        s = score(" ".join([card.id, card.model, card.vendor, card.kind] + card.notes[:2]), card.id + " " + card.model)
        if s:
            ranked.append((-s, card.id, card))
    cards = [c for _, _, c in sorted(ranked, key=lambda r: r[:2])][:limit]
    if catalog is not None:
        have = {c.id for c in registry}
        found = []
        for entry in catalog.index().get("instruments") or []:
            if not isinstance(entry, dict) or isinstance(entry.get("card"), dict) or entry.get("id") in have:
                continue
            s = score(" ".join(str(entry.get(k) or "") for k in ("id", "maker", "model", "name", "kind")),
                      "%s %s" % (entry.get("id") or "", entry.get("name") or ""))
            if s:
                found.append((-s, str(entry.get("id")), entry))
        entries = [e for _, _, e in sorted(found, key=lambda r: r[:2])][:limit]
    return {"cards": cards, "entries": entries}


def look_up(found: Found, catalog: Any) -> Found:
    """An instrument that answered but matches no card: its name, kind and public manuals from the instrument
    collection (collection.Collection), if the collection knows its identity reply; and, briefly, the drivers, SDKs
    and examples it lists for it (drivercode.listed)."""
    entry = catalog.instrument_for(found.idn) if catalog is not None and found.idn else None
    if entry:
        _as_entry(found, entry, "no card yet; the instrument collection knows it as %s" % entry["id"])
    return found


def _as_entry(found: Found, entry: Dict[str, Any], how: str) -> Found:
    """An instrument named as the instrument collection's entry names it: its id there, name, kind, public manuals, and
    briefly the drivers, SDKs and examples it lists (a card can be drafted from an open driver: drivercode.py)."""
    from .collection import manuals
    from .drivercode import listed
    found.collection, found.manuals = str(entry["id"]), manuals(entry)
    more = listed(entry, drivers=3, examples=1)
    found.software = ["drivers and SDKs: %s" % "; ".join(more["drivers"])] if more["drivers"] else []
    found.software += ["examples: %s" % "; ".join(more["examples"])] if more["examples"] else []
    found.model = str(entry.get("name") or "%s %s" % (entry.get("maker", ""), entry.get("model", ""))).strip()
    found.kind = str(entry.get("kind") or "")
    found.how = how
    return found


CANDIDATES = 5   # a maker's instruments a device of theirs may be, said by name; the rest are counted


@dataclass
class UsbName:
    """What a USB ID (VID:PID) says of the device that has it (by_usb). A generic USB-serial chip's or adapter's ID
    says nothing of the instrument behind it (chip: its name), nor a GPIB-USB adapter's (adapter); any other ID may have
    Kelvin's card for it, the instrument collection's entries that list it (the most specific first), or at least its
    maker, by vendor ID, with the collection's instruments from that maker that talk over USB as the candidates it may
    be, those the device's own names name first."""
    ids: str
    chip: str = ""
    adapter: str = ""
    card: Optional[Card] = None
    entries: List[Dict[str, Any]] = field(default_factory=list)
    maker: str = ""
    candidates: List[Dict[str, Any]] = field(default_factory=list)


def by_usb(vid_pid: Optional[str], registry: CardRegistry, catalog: Any = None,
           names: Iterable[Any] = ()) -> UsbName:
    """What a USB ID names, for a device that doesn't say who it is (or hasn't been asked): see UsbName. registry: the
    cards (a card's identify: usb); catalog: the instrument collection, if it is on; names: what the device calls
    itself, which puts the candidates it names first."""
    named = UsbName(usbids.normal(vid_pid) or "")
    if not named.ids:
        return named
    named.chip, named.adapter = usbids.chip(named.ids), usbids.gpib_adapter(named.ids)
    if named.chip or named.adapter:
        return named
    named.card = next((c for c in registry if named.ids in c.usb_ids), None)
    named.entries = catalog.instruments_for_usb(named.ids) if catalog is not None else []
    named.maker = usbids.maker(named.ids)
    if named.maker and named.card is None and not named.entries and catalog is not None:
        named.candidates = _named_first(catalog.instruments_from_maker(named.ids), names)
    return named


def _named_first(entries: List[Dict[str, Any]], names: Iterable[Any]) -> List[Dict[str, Any]]:
    """The entries whose model (or a model they cover) the device's own names hold first ("PM100D" names thorlabs'
    PM100), the rest in the order they came."""
    said = re.sub(r"[^a-z0-9]+", "", " ".join(str(n) for n in names if n).lower())

    def named(entry: Dict[str, Any]) -> bool:
        models = [entry.get("model")] + list(entry.get("covers") or [])
        flat = [re.sub(r"[^a-z0-9]+", "", str(m).lower()) for m in models if m]
        return bool(said) and any(len(m) >= 3 and m in said for m in flat)
    return sorted(entries, key=lambda e: not named(e))


def usb_words(named: UsbName, look_up: bool = False) -> str:
    """What a USB ID says of a device (by_usb), in words: for a scan's line of one that didn't answer, or with look_up
    for connected_devices, which also says how to find out what a device nothing here names is (a web search for its
    IDs, as Windows writes them)."""
    if not named.ids:
        return ""
    if named.chip:
        return ("a USB-serial adapter (%s, USB %s), whose ID is the chip's own and names no instrument: the instrument "
                "behind it says who it is to its manual's identity query, at its manual's speed (inspect_serial)"
                % (named.chip, named.ids))
    if named.adapter:
        return ("a GPIB-USB adapter (%s, USB %s): no instrument itself; the instruments on its GPIB bus are asked "
                "through it (scan_instruments)" % (named.adapter, named.ids))
    if named.card is not None:
        return "Kelvin's card for its USB ID %s is %s (%s)" % (named.ids, named.card.id, named.card.model)
    if named.entries:
        from .collection import manuals
        entry = named.entries[0]
        links = manuals(entry)
        return "the instrument collection knows its USB ID %s as %s (%s)%s%s" % (
            named.ids, entry["id"], entry.get("name") or entry.get("model") or "",
            "" if isinstance(entry.get("card"), dict) else ", with no card yet",
            "; its manual: %s" % links[0] if links else "")
    if named.maker:
        said = [usbids.maker_words(named.ids)]
    else:   # connected_devices' line has the ID already; a scan's says it here
        said = [] if look_up else ["USB %s" % named.ids]
    if named.candidates:
        shown = named.candidates[:CANDIDATES]
        more = len(named.candidates) - len(shown)
        said.append("it may be one of the instrument collection's %s instruments that talk over USB: %s%s" % (
            named.maker, ", ".join("%s (%s)" % (e["id"], e.get("name") or e.get("model") or "") for e in shown),
            " and %d more (find_card %s)" % (more, named.maker.split(" (")[0]) if more else ""))
    if look_up:
        said.append('nothing Kelvin has names the product: web_search "%s" says what it is'
                    % usbids.search_text(named.ids))
    return "; ".join(said)


def _name_by_usb(found: Found, named: UsbName) -> bool:
    """A device that didn't say who it is, named by what its USB ID says (by_usb): by Kelvin's card for it, or as the
    instrument collection knows it (its name, kind and public manuals, as look_up gives them for a reply). False when
    the ID names neither."""
    if named.ids:
        found.usb = named.ids
    if named.card is not None:
        card = named.card
        found.card_id, found.model, found.kind, found.how = card.id, card.model, card.kind, "USB ID %s" % named.ids
        return True
    if named.entries:
        _as_entry(found, named.entries[0], "no card yet; the instrument collection knows its USB ID %s as %s"
                  % (named.ids, named.entries[0]["id"]))
        return True
    return False


def _settings_of(card: Card) -> Dict[str, Any]:
    conn = card.connection
    s = {"baud_rate": conn["baud_rate"], "data_bits": conn.get("data_bits", 8), "parity": conn.get("parity", "none"),
         "stop_bits": conn.get("stop_bits", 1.0), "read_termination": conn.get("read_termination", "\n"),
         "write_termination": conn.get("write_termination", "\n"), "query": card.idn_query}
    if conn.get("enq"):
        s["enq"] = True
    return s


# boards that reset when their port opens (the DTR line): Arduinos and CH340 USB-serial adapters. Each framing tried
# was one more reset of a student's hot plate, heater off (l07: seven times on COM4), so such a port is asked once.
RESETS_ON_OPEN = ("2341:", "2a03:", "1a86:7523", "1a86:5523")


def resets_on_open(vid_pid: Optional[str]) -> bool:
    return bool(vid_pid) and str(vid_pid).lower().startswith(RESETS_ON_OPEN)


BOOT_S = 3.0   # how long such a board may take to start (an Arduino's bootloader waits about two seconds)
# a reply that refuses the query rather than answering it: an error token, a lone ?, an unknown-command line
REFUSAL = re.compile(r"^(?:err(?:or)?\b.*|\?+|nak|unknown(?: command)?\b.*|invalid\b.*|syntax error\b.*|bad command\b.*|"
                     r"command not (?:found|recognized)\b.*|not recognized\b.*)$", re.I)


def _serial_settings(registry: CardRegistry) -> List[Dict[str, Any]]:
    """Each distinct way a known card talks over serial, then common defaults."""
    out: List[Dict[str, Any]] = []
    seen = set()
    for card in registry:
        conn = card.connection
        if "baud_rate" not in conn or conn.get("write_only"):
            continue
        s = _settings_of(card)
        key = tuple(sorted(s.items()))
        if key not in seen:
            seen.add(key)
            out.append(s)
    for baud, term in DEFAULT_SERIAL:
        s = {"baud_rate": baud, "data_bits": 8, "parity": "none", "stop_bits": 1.0, "read_termination": term,
             "write_termination": term, "query": "*IDN?"}
        key = tuple(sorted(s.items()))
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


def _framing(s: Dict[str, Any]) -> str:
    return "%d %d%s%g" % (s["baud_rate"], s["data_bits"], str(s["parity"])[0].upper(), s["stop_bits"])


def _ask(rm: Any, name: str, query: str, timeout_ms: int, settings: Optional[Dict[str, Any]] = None,
         booting: float = 0.0, said: Optional[List[str]] = None) -> str:
    """Its reply to the identity query, or '' for none: no reply, control characters (a NAK), numbers only (a gauge
    controller sending its readings by itself, as Pfeiffer's do from power-up), or a refusal (ERR). booting: the
    seconds a board that resets as its port opens may take to start; what it prints meanwhile (an Arduino sketch's
    READY) goes into `said`, and the query is sent after it, as sent earlier it is lost in the bootloader."""
    res = rm.open_resource(name)
    try:
        return _ask_open(res, name, query, timeout_ms, settings, booting, said)
    finally:
        try:
            res.close()
        except Exception:
            pass


def _ask_open(res: Any, name: str, query: str, timeout_ms: int, settings: Optional[Dict[str, Any]] = None,
              booting: float = 0.0, said: Optional[List[str]] = None) -> str:
    """_ask on a session already open: a serial port is opened once and asked at each framing in turn."""
    res.timeout = timeout_ms
    res.read_termination = (settings or {}).get("read_termination", "\n")
    res.write_termination = (settings or {}).get("write_termination", "\n")
    if settings:
        apply_serial_settings(res, settings)
    if booting:
        res.timeout = int(booting * 1000)
        try:
            said = said if said is not None else []
            said.append(str(res.read()).strip())   # the first line once it has started, or nothing
            res.timeout = 300
            for _ in range(3):
                said.append(str(res.read()).strip())
        except Exception:
            pass
        res.timeout = timeout_ms
    if name.upper().endswith("::SOCKET"):   # what it says by itself as a connection opens (an AMI 430 greets)
        res.timeout = min(timeout_ms, 300)
        for _ in range(3):
            try:
                res.read()
            except Exception:
                break
        res.timeout = timeout_ms
    if (settings or {}).get("enq"):   # acknowledged (passing over readings it was sending), then asked with ENQ
        res.write(query)
        for _ in range(20):
            ack = str(res.read()).strip()
            if ack in ("\x06", "\x15"):
                break
        if ack != "\x06":
            return ""
        res.write_raw(b"\x05")
        reply = str(res.read()).strip()
    else:
        reply = str(res.query(query)).strip()
        if reply == query.strip():   # it echoes each command (an ANC300's command line): its answer comes next
            reply = str(res.read()).strip()
    if re.fullmatch(r"[\d\s.,;:+\-Ee]*", reply) or REFUSAL.match(reply) or reply in (said or []):
        return ""   # not who it is: its readings, a refusal of the query, or the banner it printed again
    return reply if all(ch.isprintable() for ch in reply) else ""


def _discard_input(res: Any) -> None:
    """What a serial port holds unread (a reply at another framing, as garbage; an ACK; readings a gauge controller
    sends by itself): dropped before the next framing's question, so it is never taken for that answer. The port's
    own discard where it has one; else what is there is read off, briefly."""
    try:
        from pyvisa import constants
        res.flush(constants.BufferOperation.discard_read_buffer | constants.BufferOperation.discard_receive_buffer)
        return
    except Exception:   # a port that can't, or a fake bus in tests
        pass
    timeout = getattr(res, "timeout", None)
    try:
        res.timeout = 50
        for _ in range(20):   # a controller streaming its readings never stops sending: a few, then on
            res.read()
    except Exception:
        pass
    finally:
        try:
            res.timeout = timeout
        except Exception:
            pass


def _unopened(address: str, e: BaseException) -> str:
    """A port the scan couldn't open, in words: most often another program has it (LabVIEW holding a GPIB-USB), and
    for a serial port Kelvin names the one that has it open, where it can see it (portholders)."""
    from .others import holders_text
    from .portholders import who_has
    why = str(e).splitlines()[0][:160] if str(e).strip() else type(e).__name__
    return ("Kelvin could not open it (%s): another program may have it open%s%s; close that program, or unplug it "
            "and plug it in again, then scan again" % (why, holders_text(), who_has(address, e)))


BLUETOOTH = ("a Bluetooth serial port: not asked, as opening one can wait a long while for a paired device (an "
             "instrument is never on one)")


def _bluetooth_ports() -> set:
    """The serial ports Windows makes for paired Bluetooth devices (hwid BTHENUM), as resources (ASRL7::INSTR)."""
    try:
        from serial.tools import list_ports
        ports = list_ports.comports()
    except Exception:
        return set()
    out = set()
    for port in ports:
        if "BTHENUM" in str(getattr(port, "hwid", "") or "").upper():
            num = re.match(r"^COM(\d+)$", str(port.device), re.I)
            out.add("ASRL%s::INSTR" % (num.group(1) if num else port.device))
    return out


def _shown(resource: str) -> str:
    """A resource as people know it: ASRL3::INSTR is COM3; the rest as they are."""
    m = re.match(r"^ASRL(\d+)::INSTR$", resource, re.I)
    return "COM%s" % m.group(1) if m else resource


def _answered(found: Found, reply: str, settings: Optional[Dict[str, Any]], registry: CardRegistry,
              catalog: Any) -> Found:
    """An identity reply, at these settings (a serial port's framing): what it says of the instrument."""
    found.idn = reply
    found.settings = _framing(settings) if settings else ""
    found.serial = {k: v for k, v in (settings or {}).items() if k != "query"}
    card = match_card(reply, registry)
    if card:
        found.card_id, found.model, found.kind, found.how = card.id, card.model, card.kind, "identity reply"
        return found
    found.how = "no card matches the reply"
    return look_up(found, catalog)


def _usb_ids() -> Dict[str, str]:
    """Serial port resource -> "vid:pid" for USB-serial devices, where the OS tells us."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return {}
    out = {}
    for port in list_ports.comports():
        if port.vid is None:
            continue
        num = re.match(r"^COM(\d+)$", port.device, re.I)
        name = "ASRL%s::INSTR" % (num.group(1) if num else port.device)
        out[name] = "%04x:%04x" % (port.vid, port.pid)
    return out


def identify(address: str, registry: CardRegistry, rm: Any = None, timeout_ms: int = 1000,
             usb: Optional[Dict[str, str]] = None, queries: Optional[List[str]] = None, catalog: Any = None) -> Found:
    """Ask one instrument who it is, and match the answer to a card (or look it up in `catalog`, the instrument
    collection). One that doesn't answer is named by its USB ID where it has one (by_usb): a serial port's (usb: the
    ports' IDs, from pyserial by default), or the one in a VISA USB resource's name. queries: only these (not on a
    serial port), for a quick ask where the likely card is known: each one opens the address again, which for a network
    address nobody answers at takes the connect timeout each time."""
    from .prologix import MANAGER, is_prologix
    rm = MANAGER if is_prologix(address) else rm or resource_manager()
    found = Found(address)
    tries: List[Tuple[str, Optional[Dict[str, Any]]]]
    vid_pid = (usb if usb is not None else _usb_ids()).get(address) if is_serial(address) else \
        usbids.from_visa(address)
    found.usb = usbids.normal(vid_pid) or ""
    if resets_on_open(vid_pid):
        return _ask_board(found, rm, registry, vid_pid, timeout_ms, catalog)
    if is_serial(address):
        # opened once, and asked at each framing on the open port: opened again for each of 13 framings, a port whose
        # opening blocks (a Bluetooth one) cost 13 times as long, and an FTDI board reset 13 times. A port that can't
        # be opened is said as such (another program may hold it), not as an instrument that didn't answer
        try:
            res = rm.open_resource(address)
        except Exception as e:
            found.how = _unopened(address, e)
            return found
        try:
            for settings in _serial_settings(registry):
                _discard_input(res)
                try:
                    reply = _ask_open(res, address, settings["query"], timeout_ms, settings)
                except Exception as e:
                    if lost_kind(e) == "gone":   # the port went away meanwhile: nothing more to ask
                        break
                    continue
                if reply:
                    return _answered(found, reply, settings, registry, catalog)
        finally:
            try:
                res.close()
            except Exception:
                pass
    else:
        if queries is None and re.match(r"^GPIB\d*::", address, re.I):   # an unknown GPIB instrument: *IDN? only
            queries = ["*IDN?"]
        queries = queries or ["*IDN?"] + sorted({c.idn_query for c in registry if c.idn_query != "*IDN?"})
        for query in queries:
            try:
                reply = _ask(rm, address, query, timeout_ms)
            except Exception:
                continue
            if reply:
                return _answered(found, reply, None, registry, catalog)
    vid_pid = vid_pid or (usb if usb is not None else _usb_ids()).get(address)
    found.how = UNKNOWN_GPIB if re.match(r"^GPIB\d*::", address, re.I) else \
        "no answer (it may be write-only, use other settings, or be switched off)"
    if vid_pid:   # its USB ID names it, or says what it can: a generic chip's names nothing, a maker's ID its maker
        named = by_usb(vid_pid, registry, catalog)
        said = "" if _name_by_usb(found, named) else usb_words(named)
        if said:
            found.how += "; " + said
    return found


# a GPIB instrument that listens and doesn't answer *IDN?: a scan sends an instrument nobody set up nothing else (a
# device clear and every card's identity query once went to it: 1VE, AYT, Q, ver...)
UNKNOWN_GPIB = ("listens, but didn't answer *IDN? (an older instrument?): a scan asks an instrument nobody set up "
                "nothing else; its manual's identity query names it (inspect_address with that query), or try its card "
                "(try_card)")


def _ask_board(found: Found, rm: Any, registry: CardRegistry, vid_pid: str, timeout_ms: int, catalog: Any) -> Found:
    """A board that resets as its port opens (an Arduino, a CH340 board): opened once, with the framing of a card for
    its USB ID or a sketch's usual 9600 8N1. What it prints as it starts (READY) is read first and is not who it is,
    nor a refusal of the query (ERR): such a board is reported as there, without an identity, so first-run setup
    doesn't take it for an instrument named READY (l07, the orchestrator's labsim check). A CH340's ID is the chip's
    own (usbids.GENERIC): no card's, so neither its framing nor its name comes from one."""
    framed = [] if usbids.is_generic(vid_pid) else \
        [c for c in registry if vid_pid in c.usb_ids and "baud_rate" in c.connection]
    baud, term = DEFAULT_SERIAL[0]
    settings = _settings_of(framed[0]) if framed else {
        "baud_rate": baud, "data_bits": 8, "parity": "none", "stop_bits": 1.0, "read_termination": term,
        "write_termination": term, "query": "*IDN?"}
    said: List[str] = []
    try:
        reply = _ask(rm, found.address, settings["query"], max(timeout_ms, 1000), settings, BOOT_S, said)
    except Exception:
        reply = ""
    said = [s for s in said if s]
    if said or reply:   # it talks at this framing: kept, for the card a person writes for it
        found.settings = _framing(settings)
        found.serial = {k: v for k, v in settings.items() if k != "query"}
    if reply:
        found.idn = reply
        card = match_card(reply, registry)
        if card:
            found.card_id, found.model, found.kind, found.how = card.id, card.model, card.kind, "identity reply"
            return found
        found.how = "no card matches the reply"
        return look_up(found, catalog)
    named = by_usb(vid_pid, registry, catalog)
    if _name_by_usb(found, named):
        return found
    board = ("an Arduino-type board or a USB-serial adapter (%s, USB %s: the chip's own ID, which names no instrument)"
             % (named.chip, vid_pid) if named.chip else "an Arduino-type board (USB %s)" % vid_pid)
    found.how = ("%s: %s and didn't answer %s; give Kelvin its commands to make a card%s"
                 % (board, "it printed %s as it started" % " / ".join(said[:2]) if said else
                    "it printed nothing as it started", settings["query"],
                    "; " + usb_words(named) if named.maker else ""))
    return found


NLISTENERS = -1073807265   # VISA: nothing listens at that GPIB address (the bus says so before anything is sent)
SWEEP_MS = 300             # how long an instrument that listens may take to answer *IDN? in a GPIB board's sweep
HUNG_IN_A_ROW = 3          # addresses in a row that time out in a board's sweep: the bus is hung, not instruments
HUNG_UNANSWERED = 5        # or this many, with nothing answering and nothing saying that nobody is there
SLOW_OPEN_S = 2.0          # an address nobody is at that took this long to open (NI-VISA on a lab PC: 5 s each)...
SLOW_IN_A_ROW = 2          # ...this many in a row, on a board VISA lists instruments on: the sweep stops there


def hung_bus_text(board: str) -> str:
    """A GPIB board the scan found hung, and what to do, in words for the Lab panel."""
    return ("%s seems hung: its addresses time out instead of saying that nothing is there, as when an instrument holds "
            "the bus, so Kelvin stopped asking on it. Switch off the instrument that holds it (or reset the board: NI "
            "MAX, Reset), then scan again; Kelvin can clear the bus too (ask it to)" % board)


def partly_swept_text(board: str, took_s: float, left: int) -> str:
    """A GPIB board asked only where VISA lists instruments (gpib_listeners' `slow`), in words for the Lab panel."""
    wait = left * took_s
    return ("%s: Kelvin asked only the instruments VISA lists there. An address nobody is at took %.0f s to open on "
            "it, so asking the other %d would take about %s: for an instrument VISA doesn't list, ask Kelvin to ask "
            "every GPIB address, or run NI MAX's Scan for Instruments and scan again"
            % (board, took_s, left, "%.0f s" % wait if wait < 90 else "%.0f minutes" % (wait / 60)))


def gpib_listeners(rm: Any, board: str, skip: Iterable[str] = (), timeout_ms: int = SWEEP_MS,
                   hung: Optional[List[str]] = None, progress: Optional[Callable[[str], None]] = None,
                   listed: bool = False, slow: Optional[List[Tuple[str, float, int]]] = None) -> List[Tuple[str, str]]:
    """The instruments on a GPIB board ("GPIB0"), found as NI MAX's Scan for Instruments finds them: each address from
    1 to 30 asked *IDN? in turn. NI-VISA lists only those MAX's scan found, so a lab whose MAX never scanned saw none
    (field test). Where nothing listens the write says so at once and nothing is sent (opening such an address can
    be slow, below); one that listens but doesn't answer in time is device-cleared (its query isn't left pending).
    skip: resources not to ask (the lab's own, which may be busy, and those VISA listed, asked as usual).
    progress(words): before each address, what it asks now ("asking GPIB0::7 who is there, 7 of 25"), so a scan's
    watchdog waits on one address, not the whole sweep. [(resource, its reply, "" for none)].

    Opening an address nobody is at can be slow: on a lab's PC (NI-VISA 23.5, GPIB-USB-HS+) each took 5 s, whatever
    the timeout, before the write said nobody listens, and its 25 empty addresses took 2 minutes, which the scan took
    for a hung adapter (2026-12-08). listed: VISA lists instruments on this board, so its listing works there;
    SLOW_IN_A_ROW empty addresses in a row that each took SLOW_OPEN_S to open then end the sweep, with (board, how
    long one took, how many addresses were not asked) in `slow`. Where VISA lists none (MAX never scanned) every
    address is asked, however long it takes.

    A hung bus (an instrument holding its handshake) times out at every address: HUNG_IN_A_ROW in a row, or
    HUNG_UNANSWERED with nothing answering and nothing saying that nobody is there, end the sweep. The board goes into
    `hung`, and the addresses that timed out are left out: they were the bus, not instruments (a first start once
    reported 30 instruments that "did not answer", after 3.5 minutes of timeouts)."""
    skip = {str(s).upper() for s in skip}
    pads = [pad for pad in range(1, 31) if ("%s::%d::INSTR" % (board, pad)).upper() not in skip]
    out: List[Tuple[str, str]] = []
    row = timeouts = answered = nobody = slow_row = 0
    for i, pad in enumerate(pads):
        name = "%s::%d::INSTR" % (board, pad)
        if progress is not None:
            progress("asking %s::%d who is there, %d of %d" % (board, pad, i + 1, len(pads)))
        began = time.monotonic()
        try:
            res = rm.open_resource(name)
        except Exception:
            continue
        took = time.monotonic() - began
        try:
            res.timeout = timeout_ms
            try:
                reply = str(res.query("*IDN?")).strip()
            except Exception as e:
                if getattr(e, "error_code", None) == NLISTENERS or "NLISTENERS" in str(e):
                    nobody, row = nobody + 1, 0
                    slow_row = slow_row + 1 if took >= SLOW_OPEN_S else 0
                    if listed and slow_row >= SLOW_IN_A_ROW and i + 1 < len(pads):
                        if slow is not None:
                            slow.append((board, took, len(pads) - i - 1))
                        return out
                    continue   # nobody there
                slow_row = 0
                if not timed_out(e):
                    row = 0
                    continue
                timeouts, row = timeouts + 1, row + 1
                if row >= HUNG_IN_A_ROW or (timeouts >= HUNG_UNANSWERED and not answered and not nobody):
                    if hung is not None:
                        hung.append(board)
                    return [(n, r) for n, r in out if r]   # what answered; the silent ones were the hung bus
                # it listens, and says nothing (an older instrument): nothing more is sent to it, a device clear least
                # of all (it aborts what another program does with the instrument, and an older one may go back to
                # its power-on settings), nor any other card's identity query (UNKNOWN_GPIB)
                reply = ""
            else:
                answered, row, slow_row = answered + 1, 0, 0
            out.append((name, reply))
        finally:
            try:
                res.close()
            except Exception:
                pass
    return out


def _from_reply(address: str, reply: str, registry: CardRegistry, catalog: Any) -> Found:
    """What an identity reply says of the instrument at this address: its card, or the collection's entry for it."""
    got = Found(address, reply)
    card = match_card(reply, registry) if reply else None
    if card:
        got.card_id, got.model, got.kind, got.how = card.id, card.model, card.kind, "identity reply"
        return got
    got.how = "no card matches the reply"
    return look_up(got, catalog)


def scan(registry: CardRegistry, rm: Any = None, in_lab: Optional[Dict[str, str]] = None,
         timeout_ms: int = 800, network: bool = True, catalog: Any = None) -> List[Found]:
    """Every instrument VISA can see, identified. `in_lab` maps addresses already used by the lab to their names;
    those are not queried (they may be busy), only listed. `catalog`: the instrument collection, if it is on."""
    return scan_survey(registry, rm, in_lab, timeout_ms, network, catalog)[0]


def scan_prologix(adapter: str, registry: CardRegistry, in_lab: Optional[Dict[str, str]] = None, timeout_ms: int = 0,
                  catalog: Any = None) -> Tuple[List[Found], str]:
    """The instruments on the GPIB bus behind a Prologix adapter (prologix.py), found as on a GPIB card: each address
    from 1 to 30 asked *IDN? in turn (++addr, then *IDN?) and its reply matched to a card. One that answers with
    something else (a reading, an error: an older instrument) is listed without an identity; one in the lab (in_lab,
    by resource_name) is left alone. ([found], the adapter in words); AdapterError when it can't be reached or is no
    Prologix, ConnectionError when it is lost on the way."""
    from . import prologix
    in_lab = in_lab or {}
    found: List[Found] = []
    with prologix.held(adapter) as a:   # the lab's connection to it, if the lab has instruments behind it
        version = a.connect()
        for pad in prologix.GPIB_ADDRESSES:
            address = prologix.Where(a.key, pad).address
            if address in in_lab:
                found.append(Found(address, how="already in this lab", in_lab=in_lab[address]))
                continue
            try:
                reply = _ask(prologix.MANAGER, address, "*IDN?", timeout_ms or prologix.SCAN_MS)
            except TimeoutError:
                continue   # nothing at this address, or nothing that talks
            except UnicodeDecodeError:
                reply = ""
            got = Found(address, reply)
            card = match_card(reply, registry) if reply else None
            if card:
                got.card_id, got.model, got.kind, got.how = card.id, card.model, card.kind, "identity reply"
            elif reply:
                got.how = "no card matches the reply"
                got = look_up(got, catalog)
            else:
                got.how = ("answered *IDN? with something other than who it is (an older instrument may have an identity "
                           "query of its own, or none): add it with its card")
            found.append(got)
    return found, "%s %s" % (version, prologix.place(a.key))


def prologix_adapters(in_lab: Dict[str, str], ports: Iterable[str] = ()) -> Dict[str, str]:
    """The Prologix adapters a scan looks behind: those the lab's instruments are on, and each of these serial ports
    that answers ++ver as a Prologix GPIB-USB does (prologix.usb_ports; one an instrument of the lab uses is left
    alone). {adapter: its serial port as VISA lists it, or '' for a GPIB-ETHERNET}."""
    from . import prologix
    keys: List[str] = []
    for address in in_lab:
        if prologix.is_prologix(address):
            try:
                key = prologix.where(address).adapter
            except ValueError:
                continue
            if key not in keys:
                keys.append(key)
    for port in ports:
        key = prologix.adapter_key(port)
        if key not in keys and resource_name("serial://" + key) not in in_lab and prologix.version_of(key):
            keys.append(key)
    return {key: resource_name("serial://" + key) if prologix.on_serial(key) else "" for key in keys}


def _look_behind(adapter: str, registry: CardRegistry, in_lab: Dict[str, str], catalog: Any, looked: Any) -> List[Found]:
    """scan_prologix for a scan, with what it saw (or why it couldn't look) in the survey."""
    from . import prologix
    try:
        found, words = scan_prologix(adapter, registry, in_lab, catalog=catalog)
    except (AdapterError, OSError) as e:
        looked.problems.append(str(e).splitlines()[0] if str(e) else "the Prologix %s could not be asked"
                               % prologix.place(adapter))
        return []
    answered = ["GPIB %d" % prologix.where(f.address).pad for f in found if not f.in_lab]
    looked.prologix.append("%s (%s)" % (words, ", ".join(answered) + " answered" if answered else
                                        "nothing else on its GPIB bus answered" if found else
                                        "nothing on its GPIB bus answered"))
    if not found:
        looked.problems.append(
            "Nothing on the GPIB bus behind the Prologix %s answered *IDN? (addresses 1 to 30): check that the "
            "instruments are switched on and cabled; one that doesn't know *IDN? is added by its address, "
            "prologix://%s/<its GPIB address>, with its card" % (prologix.place(adapter), prologix.shown(adapter)))
    return found


def scan_survey(registry: CardRegistry, rm: Any = None, in_lab: Optional[Dict[str, str]] = None,
                timeout_ms: int = 800, network: bool = True, catalog: Any = None,
                prologix_ports: Optional[Iterable[str]] = None, gpib_sweep: Optional[bool] = None,
                progress: Optional[Callable[[str], None]] = None, gpib_every: bool = False,
                **survey_options: Any) -> Tuple[List[Found], Any]:
    """The scan, and what it looked through (survey.py): VISA, the local network, USB, serial ports and GPIB, each
    GPIB board asked address by address too (gpib_listeners), also behind Prologix adapters. prologix_ports: the
    serial ports that may be a GPIB-USB (prologix.usb_ports, when the VISA is a real one; tests give theirs).
    gpib_sweep: ask the GPIB boards address by address (by default with a real VISA). progress(what): as the scan
    goes on, what it asks now, in words ("asking COM3 who it is, 4 of 9", "asking GPIB0::7 who is there, 7 of 25"):
    one port or address that takes long shows which. A board VISA lists instruments on, where an address nobody is
    at is slow to open, is asked only where VISA lists (gpib_listeners), said in looked.gpib_partly; gpib_every asks
    every address all the same. A GPIB board found hung is said in what was looked through (its problems), and its
    addresses that timed out are no instruments; Bluetooth serial ports are not asked."""
    from . import prologix
    from .adapters import resource_name
    from .survey import _is_pyvisa, survey
    rm = rm or resource_manager()
    in_lab = {resource_name(a): n for a, n in (in_lab or {}).items()}
    looked = survey(rm, network=network, **survey_options)
    if prologix_ports is None:
        prologix_ports = prologix.usb_ports() if _is_pyvisa(rm) else []
    adapters = prologix_adapters(in_lab, prologix_ports)   # a GPIB-USB's port is asked through it, not as a serial port
    resources = [r for r in looked.resources if r not in set(adapters.values())]
    swept: Dict[str, str] = {}   # instruments found on a GPIB board address by address, with what they answered
    if gpib_sweep if gpib_sweep is not None else _is_pyvisa(rm):
        from .adapters import BUSES
        from .survey import GPIB_SWEPT
        for board in looked.gpib_boards:
            if BUSES.text(board):
                continue   # a hung bus: nothing more is sent on it
            # VISA lists instruments on this board, so its listing works there: slow empty addresses end the sweep
            listed = not gpib_every and any(h == "VISA" and r.upper().startswith(board + "::")
                                            for r, h in looked.via.items())
            stuck: List[str] = []
            slow: List[Tuple[str, float, int]] = []
            for name, reply in gpib_listeners(rm, board, set(resources) | set(in_lab), hung=stuck, progress=progress,
                                              listed=listed, slow=slow):
                swept[name] = reply
                looked.add(name, GPIB_SWEPT)
                resources.append(name)
            if stuck:   # said, with what to do; the monitor's own alarm and Clear the bus are for the lab's instruments
                looked.problems.append(hung_bus_text(board))
            looked.gpib_partly += [partly_swept_text(*s) for s in slow]
    usb = _usb_ids()
    bluetooth = _bluetooth_ports()
    out = []
    asking = [n for n in sorted(set(resources)) if n not in in_lab and not swept.get(n) and n.upper() not in bluetooth]
    for name in sorted(set(resources)):
        if name in in_lab:
            out.append(Found(name, how="already in this lab", in_lab=in_lab[name]))
            continue
        if swept.get(name):   # asked already, on the sweep: not again
            out.append(_from_reply(name, swept[name], registry, catalog))
            continue
        if name in swept:   # it listened and didn't answer *IDN?: asked nothing else
            out.append(Found(name, how=UNKNOWN_GPIB))
            continue
        if name.upper() in bluetooth:
            out.append(Found(name, how=BLUETOOTH))
            continue
        if progress is not None:
            progress("asking %s who it is, %d of %d" % (_shown(name), asking.index(name) + 1, len(asking)))
        out.append(identify(name, registry, rm, timeout_ms, usb, catalog=catalog))
    for adapter in adapters:
        out += _look_behind(adapter, registry, in_lab, catalog, looked)
    from .drivers import discover_makers, library_notes
    # instruments behind vendor software: Zurich Instruments (LabOne), Swabian Pulse Streamers and Time Taggers,
    # NI DAQ cards, Ocean spectrometers, Andor and Basler cameras, Andor spectrographs, attocube ANC350s (each
    # library's listing bounded: one that never returns is left out, said in the report, and the scan goes on)
    for address, idn in discover_makers():
        if address in in_lab:
            out.append(Found(address, how="already in this lab", in_lab=in_lab[address]))
            continue
        card = match_card(idn, registry)
        found = Found(address, idn, card.id if card else None, card.model if card else "", card.kind if card else "",
                      "found by its maker's library" if card else "no card for this model yet")
        out.append(found if card else look_up(found, catalog))
    looked.libraries = library_notes()
    return out, looked


def draft_lab_config(found: Sequence[Found], registry: CardRegistry, lab_name: str = "My lab") -> str:
    """A lab config to review: every identified instrument, with its drives' vendor limits as placeholders that the
    instrument owner should tighten to what the sample can take."""
    items, taken = [], []
    for f in found:
        if not f.card_id or f.in_lab:
            continue
        name = f.suggest_name(taken)
        taken.append(name)
        items.append({"name": name, "card": f.card_id, "address": f.address, "note": f.idn[:60] if f.idn else f.how})
    return draft_from(items, registry, lab_name)


def _flow(values: Dict[str, Any]) -> str:
    """A YAML flow mapping, each value written as JSON (which YAML reads as it is: "\\r\\n", 57600, true)."""
    return "{ %s }" % ", ".join("%s: %s" % (k, json.dumps(v)) for k, v in values.items())


_RATED = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(mW|W)(?![A-Za-z])")


def rated_limits(card: Card, idn: str) -> Dict[str, Tuple[float, float]]:
    """A laser's own power rating, where its identity reply names it (Coherent's OBIS: '... 520nm LX 20mW ...'), as its
    power drives' limit in place of the card's, which covers the whole series (100 mW): at a first start Kelvin
    proposed 0.1 W for a 20 mW laser (l05, l06)."""
    m = _RATED.search(idn or "") if card.kind in ("laser", "laser-driver") else None
    if not m:
        return {}
    watts = float(m.group(1)) * (1e-3 if m.group(2) == "mW" else 1.0)
    return {p.name: (p.limits[0], watts) for p in card.drives
            if p.numeric and p.limits and p.unit == "W" and p.limits[0] < watts < p.limits[1]}


def instrument_block(item: Dict[str, Any], registry: CardRegistry) -> List[str]:
    """One instrument entry of a lab config, with its drives' vendor limits to tighten. Optional: connection and
    vars (what the person or the manual says), added_by: kelvin (Kelvin added it; no person has reviewed it), from:
    labview (its limits are the values the lab's VIs use, not its scripts')."""
    card = registry.get(item["card"])
    note = item.get("note") or card.model.split(" (")[0]
    lines = ["  %s:" % item["name"], "    card: %s        # %s" % (card.id, note), "    address: %s" % json.dumps(item["address"])]
    used = {p: v for p, v in (item.get("limits") or {}).items() if p in card.params}   # what the lab's scripts use
    rated = {} if used else rated_limits(card, str(item.get("idn") or item.get("note") or ""))
    lim = ["%s: [%g, %g]" % (p.name, p.limits[0], p.limits[1]) for p in card.drives
           if p.numeric and p.limits and p.name not in used and p.name not in rated]
    if used and item.get("from") == "specialmeasure":   # which are the rack's, said apart from the card's own
        lines.append("    limits: { %s }   # %s from your Special Measure rack (its channels' limits, its setup's "
                     "compliance): check %s%s" % (
            ", ".join(["%s: [%g, %g]" % (p, v[0], v[1]) for p, v in used.items()] + lim), ", ".join(used),
            "it" if len(used) == 1 else "them", "; the rest are its card's vendor limits: tighten them" if lim else ""))
    elif used:
        lines.append("    limits: { %s }   # from your %s (the values they use): check them, and tighten the rest" % (
            ", ".join(["%s: [%g, %g]" % (p, v[0], v[1]) for p, v in used.items()] + lim),
            "LabVIEW VIs" if item.get("from") == "labview" else "scripts"))
    elif rated:
        lines.append("    limits: { %s }   # its own rating, from its identity reply: tighten to what your sample "
                     "can take" % ", ".join(["%s: [%g, %g]" % (p, v[0], v[1]) for p, v in rated.items()] + lim))
    elif lim:
        lines.append("    limits: { %s }   # vendor limits: tighten to what your sample can take" % ", ".join(lim))
    rates = {p: min(v, card.params[p].max_rate) if card.params[p].max_rate else v
             for p, v in (item.get("rates") or {}).items()
             if p in card.params and card.params[p].ramp == "gate" and isinstance(v, (int, float)) and v > 0}
    if rates:   # a Special Measure rack's ramp rates, per second in the parameter's unit, as the lab config takes them
        lines.append("    rates: { %s }   # from your Special Measure rack (its ramp rates)" % ", ".join(
            "%s: %g" % (p, v) for p, v in rates.items()))
    if card.kind in ("laser", "laser-driver"):
        lines.append("    auto: never        # a person approves every laser change")
    if item.get("connection"):
        lines.append("    connection: %s" % _flow(item["connection"]))
    if item.get("vars"):
        lines.append("    vars: %s" % _flow(item["vars"]))
    elif card.vars:   # names that differ between installations: say which to check
        lines.append("    vars: { %s }   # %s: check these on your instrument" % (
            ", ".join("%s: %s" % (k, v["default"]) for k, v in card.vars.items()),
            "; ".join(v["label"] for v in card.vars.values())))
    if item.get("added_by") == "kelvin":
        lines.append("    added_by: kelvin   # each output change asks you until you review the limits and delete "
                     "this line")
    return lines


def draft_from(items: Sequence[Dict[str, Any]], registry: CardRegistry, lab_name: str = "My lab") -> str:
    """A lab config from chosen instruments: [{name, card, address, note?}]."""
    lines = ["# Review before use: set limits for what your sample can take, rates for gate-ramped drives,",
             "# and guards (e.g. stop a gate ramp if the leakage current rises).",
             "lab: %s" % lab_name, "", "instruments:"]
    for item in items:
        lines += instrument_block(item, registry)
    if not items:
        lines.append("  {}   # nothing chosen yet")
    return "\n".join(lines) + "\n"


def instrument_key(entry: Dict[str, Any]) -> Tuple[str, str, str]:
    """Which instrument a lab config entry is: its address, card and card variables (one address can hold two
    entries, such as a temperature controller's two loops)."""
    variables = {str(k): str(v) for k, v in (entry.get("vars") or {}).items()}
    return (resource_name(str(entry.get("address") or "")), str(entry.get("card") or ""),
            json.dumps(variables, sort_keys=True))


def listed(text: str) -> Dict[Tuple[str, str, str], str]:
    """The instruments a lab config text lists, by instrument_key, with their names."""
    from .yamlio import load_yaml
    try:
        data = load_yaml(text) if text.strip() else None
    except Exception:
        return {}
    entries = data.get("instruments") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        return {}
    return {instrument_key(e): str(n) for n, e in entries.items() if isinstance(e, dict)}


def add_to_config(text: str, items: Sequence[Dict[str, Any]], registry: CardRegistry) -> str:
    """Add instruments to an existing lab config text, keeping what is there (and its comments). One it lists
    already (the same address, card and variables) is not added again."""
    from .yamlio import load_yaml
    there = set(listed(text))
    fresh = []
    for item in items:
        if instrument_key(item) not in there:
            there.add(instrument_key(item))
            fresh.append(item)
    data = load_yaml(text) if text.strip() else None
    if not isinstance(data, dict) or not isinstance(data.get("instruments"), dict) or not data["instruments"]:
        name = data.get("lab", "My lab") if isinstance(data, dict) else "My lab"
        return draft_from(fresh, registry, name)
    taken = set(data["instruments"])
    blocks: List[str] = []
    for item in fresh:
        item = dict(item)
        if item["name"] in taken:
            base, i = item["name"], 2
            while "%s%d" % (base, i) in taken:
                i += 1
            item["name"] = "%s%d" % (base, i)
        taken.add(item["name"])
        blocks += instrument_block(item, registry)
    lines = text.rstrip("\n").split("\n")
    start = next(i for i, l in enumerate(lines) if re.match(r"^instruments\s*:", l))
    end = next((i for i in range(start + 1, len(lines)) if lines[i] and not lines[i][0].isspace()
                and not lines[i].startswith("#")), len(lines))
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return "\n".join(lines[:end] + blocks + lines[end:]) + "\n"


def _instruments_block(lines: List[str]) -> Optional[Tuple[int, int]]:
    """Where a lab config's instruments: block is, as line numbers (its heading, the line after its last entry)."""
    start = next((i for i, l in enumerate(lines) if re.match(r"^instruments\s*:", l)), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if lines[i] and not lines[i][0].isspace()
                and not lines[i].startswith("#")), len(lines))
    return start, end


def _entry_lines(text: str, name: str) -> Optional[List[str]]:
    """One instrument's entry in a lab config text, as its lines (comments and layout as written); None if not there."""
    lines = text.rstrip("\n").split("\n")
    block = _instruments_block(lines)
    if block is None:
        return None
    start, end = block
    indent = None
    for i in range(start + 1, end):
        m = re.match(r"^(\s+)(['\"]?)([A-Za-z_]\w*)\2\s*:", lines[i])
        if not m:
            continue
        indent = m.group(1) if indent is None else indent
        if m.group(1) != indent or m.group(3) != name:
            continue
        j = i + 1
        while j < end and (not lines[j].strip() or len(lines[j]) - len(lines[j].lstrip()) > len(indent)):
            j += 1
        while j > i + 1 and not lines[j - 1].strip():
            j -= 1
        return lines[i:j]
    return None


def merge_added(text: str, base: str, now: str) -> Tuple[Optional[str], List[str]]:
    """A person's edit of the lab config (text), made from the file as their editor read it (base), when the file has
    changed since (now): the instruments added to it meanwhile (Kelvin adding one from a chat, beside the person's open
    Lab setup) join the person's text as the file has them, and are listed. (None, []) when anything else changed
    meanwhile, or the person's text has an instrument of that name or at that address already: then the person sees
    the file as it is and makes their edit again. A field report's QICK board left the lab so: the editor, opened
    before Kelvin added it, was saved over it."""
    from .yamlio import load_yaml
    try:
        old, new, mine = (load_yaml(s) if s.strip() else {} for s in (base, now, text))
    except Exception:
        return None, []
    if not all(isinstance(d, dict) for d in (old, new, mine)):
        return None, []
    was, has, wanted = (d.get("instruments") or {} for d in (old, new, mine))
    if not all(isinstance(d, dict) for d in (was, has, wanted)):
        return None, []
    added = [str(n) for n in has if n not in was]
    rest = {k: v for k, v in new.items() if k != "instruments"}
    if not added or rest != {k: v for k, v in old.items() if k != "instruments"} or \
            {n: e for n, e in has.items() if str(n) not in added} != was:
        return None, []
    taken = {instrument_key(e)[0] for e in wanted.values() if isinstance(e, dict)}
    blocks: List[str] = []
    for name in added:
        entry = has[name]
        lines = _entry_lines(now, name)
        if name in wanted or not isinstance(entry, dict) or lines is None or \
                instrument_key(entry)[0] in taken:
            return None, []
        blocks += lines
    lines = text.rstrip("\n").split("\n")
    block = _instruments_block(lines)
    if block is None or not isinstance(mine.get("instruments"), dict):   # none in the person's text: theirs as it is
        return None, []
    start, end = block
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    merged = "\n".join(lines[:end] + blocks + lines[end:]) + "\n"
    try:   # the entries as the file has them, in the person's text as theirs are: else (another indent) it is theirs
        got = load_yaml(merged)
    except Exception:
        return None, []
    if not isinstance(got, dict) or got.get("instruments") != dict(wanted, **{n: has[n] for n in added}) or \
            {k: v for k, v in got.items() if k != "instruments"} != {k: v for k, v in mine.items() if k != "instruments"}:
        return None, []
    return merged, added


def config_change_words(base: str, now: str) -> str:
    """What changed in a lab config between two of its texts, in a few words: the instruments added and taken out, by
    name; else that an instrument's entry or the lab's own settings changed."""
    from .yamlio import load_yaml

    def names(text: str) -> set:
        data = load_yaml(text) if text.strip() else {}
        entries = data.get("instruments") if isinstance(data, dict) else None
        return {str(n) for n in entries} if isinstance(entries, dict) else set()
    try:
        was, has = names(base), names(now)
    except Exception:
        return "it was changed elsewhere"
    parts = (["%s added" % ", ".join(sorted(has - was))] if has - was else []) + (
        ["%s taken out" % ", ".join(sorted(was - has))] if was - has else [])
    return "; ".join(parts) or "an instrument's entry or the lab's own settings changed"


def add_names(text: str, names: Dict[str, str]) -> str:
    """A lab config text with the lab's own names for settings (names: name: instrument.parameter) added, keeping
    what is there: a name it has already keeps its meaning."""
    from .labconfig import NOT_NAMES
    from .yamlio import load_yaml
    names = {k: v for k, v in (names or {}).items() if isinstance(k, str) and k.isidentifier() and k not in NOT_NAMES}
    if not names:   # Kelvin's own words (t, i, pi...) are never a lab's name: the lab config refuses them
        return text
    data = load_yaml(text) if text.strip() else None
    have = data.get("names") if isinstance(data, dict) and isinstance(data.get("names"), dict) else None
    fresh = {k: v for k, v in names.items() if not have or k not in have}
    if not fresh:
        return text
    rows = ["  %s: %s" % (k, v) for k, v in sorted(fresh.items(), key=lambda kv: kv[0].lower())]
    lines = text.rstrip("\n").split("\n")
    if have is None:
        return "\n".join(lines + ["", "names:   # your Special Measure channels' names: plans, the chat and set_value "
                                      "may use them for instrument.parameter"] + rows) + "\n"
    start = next(i for i, l in enumerate(lines) if re.match(r"^names\s*:", l))
    if re.match(r"^names\s*:\s*[{\[]", lines[start]):   # written on one line: as a block, with the new ones
        rows = ["  %s: %s" % (k, v) for k, v in sorted(dict(have, **fresh).items(), key=lambda kv: str(kv[0]).lower())]
        return "\n".join(lines[:start] + ["names:"] + rows + lines[start + 1:]) + "\n"
    end = next((i for i in range(start + 1, len(lines)) if lines[i] and not lines[i][0].isspace()
                and not lines[i].startswith("#")), len(lines))
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return "\n".join(lines[:end] + rows + lines[end:]) + "\n"


def _instrument_lines(lines: List[str], name: str) -> Tuple[int, int]:
    """Where one instrument's entry is in the lab config's lines: its name's line, and the line after its block. Only
    under instruments: (names:, after it, has keys too: Vg: smu.V)."""
    start = next((i for i, l in enumerate(lines) if re.match(r"^instruments\s*:", l)), len(lines))
    stop = next((i for i in range(start + 1, len(lines))   # the lab config's next part
                 if lines[i].strip() and not lines[i].startswith((" ", "\t", "#"))), len(lines))
    at = next((i for i in range(start + 1, stop)
               if re.match(r"^(\s+)%s\s*:" % re.escape(name), lines[i])), None)
    if at is None:
        raise KeyError("no instrument %r in the lab config" % name)
    indent = len(lines[at]) - len(lines[at].lstrip())
    end = at + 1
    while end < len(lines) and (not lines[end].strip() or len(lines[end]) - len(lines[end].lstrip()) > indent):
        end += 1
    while end > at + 1 and not lines[end - 1].strip():
        end -= 1
    return at, end


def instrument_text(text: str, name: str) -> str:
    """One instrument's entry in the lab config text, as written (its comments too). KeyError: none by that name."""
    lines = text.split("\n")
    at, end = _instrument_lines(lines, name)
    return "\n".join(lines[at:end])


def instrument_token(name: str) -> "re.Pattern[str]":
    """An instrument's name as the start of an instrument.parameter (lockin.X, in YAML or a condition), never inside
    another word or an address (TCPIP0::lockin.lab::INSTR, sim://lockin.x): what a rename changes."""
    # after / or - only as an expression's operator (smu.V/smu.I, tc.T-smu.I): never in an address, where more of
    # the address follows (lab-smu.local::INSTR, http://host/smu.json/...)
    n = re.escape(name)
    return re.compile(r"(?:(?<![\w.:/\\-])%s\.(?=[A-Za-z_])|(?<=[\w)\]][/-])%s\.(?=[A-Za-z_]\w*(?![\w.:/])))" % (n, n))


def rename_in_config(text: str, old: str, new: str) -> str:
    """The lab config text with an instrument renamed: its entry's key, and every instrument.parameter of it (the
    lab's names:, interlocks, safe_actions, watches, another instrument's guard reading it), the rest of the text and
    its comments kept. An address or a card line never changes. KeyError: no such instrument."""
    lines = text.split("\n")
    at, _ = _instrument_lines(lines, old)
    lines[at] = re.sub(r"^(\s+)%s(\s*:)" % re.escape(old), lambda m: m.group(1) + new + m.group(2), lines[at], count=1)
    token = instrument_token(old)
    return "\n".join(line if re.match(r"^\s*(address|card)\s*:", line) else token.sub(new + ".", line) for line in lines)


def renamed_keys(data: Any, old: str, new: str) -> Any:
    """JSON-like data (a store Kelvin keeps: watches, the mounted sample's protection, Home's blocks...) with every
    instrument.parameter of an instrument renamed, as a string or as a mapping's key."""
    token = instrument_token(old)

    def walk(x: Any) -> Any:
        if isinstance(x, str):   # a plan kept in a store (a Home block's action) names it alone in requires: too
            return renamed_plan_text(x, old, new) if "requires" in x else token.sub(new + ".", x)
        if isinstance(x, list):
            return [walk(v) for v in x]
        if isinstance(x, dict):
            return {(walk(k) if isinstance(k, str) else k): walk(v) for k, v in x.items()}
        return x
    return walk(data)


def renamed_plan_text(text: str, old: str, new: str) -> str:
    """A plan's or a queue item's text (YAML, as written) with an instrument renamed: its instrument.parameter keys,
    and the instrument itself where the plan names it alone (requires: [lockin], or a list under requires:)."""
    out = instrument_token(old).sub(new + ".", text)
    bare = re.compile(r"(?<![\w.:/\\-])%s(?![\w.])" % re.escape(old))
    lines = out.split("\n")
    for i, line in enumerate(lines):
        m = re.match(r"^(\s*)requires\s*:(.*)$", line)
        if not m:
            continue
        lines[i] = line[:m.start(2)] + bare.sub(new, m.group(2))
        j = i + 1
        while not m.group(2).strip() and j < len(lines) and re.match(r"^\s*-\s", lines[j]):   # a list under it
            lines[j] = bare.sub(new, lines[j])
            j += 1
    return "\n".join(lines)


ENTRY_KEYS = ("card", "address", "connection", "vars")   # what change_entry changes; never limits, rates or guards


def change_entry(text: str, name: str, changes: Dict[str, Any]) -> str:
    """The lab config text with one instrument's card, address, connection settings or card variables changed
    (connection or vars None: taken out), the rest of the text and its comments kept; added_by: kelvin marks it
    again as Kelvin's to review (another card: each output change asks until a person reviews it). KeyError: no such
    instrument."""
    from .yamlio import load_yaml
    keys = ENTRY_KEYS + ("added_by",)
    changes = {k: v for k, v in changes.items() if k in keys and (k != "added_by" or v == "kelvin")}
    data = load_yaml(text) if text.strip() else None
    entry = (data.get("instruments") or {}).get(name) if isinstance(data, dict) else None
    if not isinstance(entry, dict):
        raise KeyError("no instrument %r in the lab config" % name)

    def written(key: str, value: Any) -> str:
        if key == "added_by":
            return "added_by: kelvin   # each output change asks you until you review the limits and delete this line"
        return "%s: %s" % (key, value if key == "card" else json.dumps(value) if key == "address" else _flow(value))
    lines = text.split("\n")
    at, end = _instrument_lines(lines, name)
    indent = len(lines[at]) - len(lines[at].lstrip())
    head, _, rest = lines[at].partition(":")
    if rest.strip() and not rest.strip().startswith("#"):   # written on one line: name: { card: ..., ... }
        entry = dict(entry)
        for key, value in changes.items():
            if value is None:
                entry.pop(key, None)
            else:
                entry[key] = value
        lines[at] = "%s: %s" % (head, _flow(entry))
        return "\n".join(lines)
    block = lines[at + 1:end]
    child = min((len(l) - len(l.lstrip()) for l in block if l.strip() and not l.lstrip().startswith("#")),
                default=indent + 2)
    out, i, placed = [], 0, set()
    while i < len(block):
        line = block[i]
        m = re.match(r"^\s*(\w+)\s*:", line) if len(line) - len(line.lstrip()) == child else None
        if m and m.group(1) in changes:
            i += 1
            while i < len(block) and block[i].strip() and len(block[i]) - len(block[i].lstrip()) > child:
                i += 1   # its value written as a block: those lines go too
            if changes[m.group(1)] is not None:
                out.append(" " * child + written(m.group(1), changes[m.group(1)]))
            placed.add(m.group(1))
            continue
        out.append(line)
        i += 1
    for key in keys:
        if key in changes and key not in placed and changes[key] is not None:
            if key == "added_by":   # last in its entry, as Kelvin writes it when it adds one
                out.append(" " * child + written(key, changes[key]))
                continue
            after = max([k for k, l in enumerate(out) if re.match(r"^\s*(card|address)\s*:", l)], default=-1)
            out.insert(after + 1, " " * child + written(key, changes[key]))
    return "\n".join(lines[:at + 1] + out + lines[end:])


def remove_entry(text: str, name: str) -> str:
    """The lab config text without one instrument's entry: its lines, and the comment lines right above it at its
    indent, which are its own; the rest of the text and its comments kept (the blank line after it goes where it
    would follow another blank line or instruments: itself). KeyError: no such instrument."""
    lines = text.split("\n")
    at, end = _instrument_lines(lines, name)
    indent = len(lines[at]) - len(lines[at].lstrip())
    start = at
    while start > 0 and lines[start - 1].lstrip().startswith("#") and \
            len(lines[start - 1]) - len(lines[start - 1].lstrip()) == indent:
        start -= 1
    before = lines[start - 1] if start > 0 else ""
    if end < len(lines) - 1 and not lines[end].strip() and \
            (not before.strip() or re.match(r"^instruments\s*:", before)):
        end += 1
    return "\n".join(lines[:start] + lines[end:])


def set_limits(text: str, name: str, limits: Dict[str, Optional[Sequence[float]]], reviewed: bool = False) -> str:
    """The lab config text with one instrument's limits changed (None takes a limit out), the rest of the text and
    its comments kept; reviewed: without the instrument's added_by: kelvin mark (a person checked its limits)."""
    return _set_mapping(text, name, "limits", {p: None if lim is None else [float(lim[0]), float(lim[1])]
                                               for p, lim in limits.items()},
                        lambda v: "[%g, %g]" % (v[0], v[1]), reviewed)


def set_rates(text: str, name: str, rates: Dict[str, Optional[float]]) -> str:
    """The lab config text with one instrument's ramp rates changed (None takes a rate out, back to its card's
    max_rate), the rest of the text and its comments kept: a person's, as set_limits is (Limits…, where they accept a
    Special Measure rack's rates)."""
    return _set_mapping(text, name, "rates", {p: None if r is None else float(r) for p, r in rates.items()},
                        lambda v: "%g" % v)


def _set_mapping(text: str, name: str, key: str, changes: Dict[str, Any], written: Callable[[Any], str],
                 reviewed: bool = False) -> str:
    """The lab config text with one mapping of one instrument's entry (its limits: or rates:) changed, each value
    written by written() (None takes one out), the rest of the text and its comments kept; reviewed: without the
    instrument's added_by: kelvin mark."""
    from .yamlio import load_yaml
    data = load_yaml(text) if text.strip() else None
    entry = (data.get("instruments") or {}).get(name) if isinstance(data, dict) else None
    if not isinstance(entry, dict):
        raise KeyError("no instrument %r in the lab config" % name)
    merged: Dict[str, Any] = {str(k): list(v) if isinstance(v, (list, tuple)) else v
                              for k, v in (entry.get(key) or {}).items()}
    for p, value in changes.items():
        if value is None:
            merged.pop(p, None)
        else:
            merged[p] = value
    lines = text.split("\n")
    at, end = _instrument_lines(lines, name)
    indent = len(lines[at]) - len(lines[at].lstrip())
    head, _, rest = lines[at].partition(":")
    if rest.strip() and not rest.strip().startswith("#"):   # written on one line: name: { card: ..., ... }
        entry = dict(entry, **{key: merged}) if merged else {k: v for k, v in entry.items() if k != key}
        if reviewed:
            entry.pop("added_by", None)
        lines[at] = "%s: %s" % (head, _flow(entry))
        return "\n".join(lines)
    block = lines[at + 1:end]
    child = min((len(l) - len(l.lstrip()) for l in block if l.strip() and not l.lstrip().startswith("#")),
                default=indent + 2)
    out, i, placed = [], 0, False
    new = ("%s%s: { %s }   # set in Kelvin (Set up, Limits…)" % (" " * child, key, ", ".join(
        "%s: %s" % (p, written(v)) for p, v in merged.items()))) if merged else None
    while i < len(block):
        line = block[i]
        depth = len(line) - len(line.lstrip())
        if depth == child and re.match(r"^\s*%s\s*:" % key, line):
            i += 1
            while i < len(block) and (not block[i].strip() or len(block[i]) - len(block[i].lstrip()) > child):
                i += 1   # a mapping written as a block: its lines go too
            if new:
                out.append(new)
            placed = True
            continue
        if reviewed and depth == child and re.match(r"^\s*added_by\s*:", line):
            i += 1
            continue
        out.append(line)
        i += 1
    if not placed and new:   # limits after the address, rates after the limits
        anchors = ("address",) if key == "limits" else ("limits", "address")
        after = next((k for a in anchors for k, l in enumerate(out) if re.match(r"^\s*%s\s*:" % a, l)), len(out) - 1)
        out.insert(after + 1, new)
    return "\n".join(lines[:at + 1] + out + lines[end:])


def main(argv: Optional[List[str]] = None) -> int:
    from .homelab import builtin_registry
    ap = argparse.ArgumentParser(prog="kelvin-scan", description="Find connected instruments and match them to cards.")
    ap.add_argument("--write", metavar="LAB_YAML", help="also draft a lab config with what was found")
    ap.add_argument("--timeout", type=int, default=800, help="ms to wait for each identity reply")
    args = ap.parse_args(argv)
    registry = builtin_registry()
    try:
        found = scan(registry, timeout_ms=args.timeout)
    except AdapterError as e:
        print(e, file=sys.stderr)
        return 2
    if not found:
        print("No instruments found. Check that VISA is installed (NI-VISA or Keysight IO Libraries) and the "
              "instruments are on and connected.")
    for f in found:
        print(f.line())
    if args.write:
        with open(args.write, "w", encoding="utf-8") as fh:
            fh.write(draft_lab_config(found, registry))
        print("Drafted %s; review the limits before using it." % args.write)
    return 0


if __name__ == "__main__":
    sys.exit(main())
