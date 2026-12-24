"""Instrument cards: one file per instrument model.

A card says how to talk to an instrument and tags every parameter as
*measure* (read or configure freely) or *drive* (changes what reaches the
sample or a sensitive part). Each drive has a safe value; the safety gate
guards moves away from it.
"""
from __future__ import annotations

import difflib
import math
import numbers
import re
import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .envs import not_a_package
from .expr import CONSTANTS
from .scpi import Template
from .yamlio import load_yaml

KINDS = ("measure", "drive")
TYPES = ("float", "int", "bool", "enum", "str", "trace", "image")   # image: a camera frame, kept as a file
# the numbers of a trace sent as an IEEE 488.2 block of binary numbers, and their struct codes
BINARY = {"int8": "b", "uint8": "B", "int16": "h", "uint16": "H", "int32": "i", "uint32": "I", "float32": "f",
          "float64": "d"}
RAMPS = ("gate", "instrument", "none")
STATUSES = ("community", "lab-verified", "draft")
CONNECTION_KEYS = {"read_termination": str, "write_termination": str, "baud_rate": int, "data_bits": int,
                   "stop_bits": float, "parity": str, "timeout_ms": int, "query_delay": float, "write_only": bool,
                   "framing": str,   # data bits, parity and stop bits as manuals write them: "8N1", "7O1"
                   "echo": bool,  # the instrument echoes each command as a line: read and dropped before the reply
                   # the line an instrument sends after every command, queries too (Coherent OBIS's "OK"), read and
                   # checked; for a reply only set commands get (an Arduino's "OK"), set_reply
                   "ack": str,
                   "set_reply": str,   # a regex every set command's reply must match (e.g. ":VALID$"); read after each set
                   # over ZeroMQ (zeromq.py), where every command is answered: a regex for a reply that is the
                   # instrument's error (SCPI_ERR, as IDQ's Time Controllers say it, when a card names none)
                   "error_reply": str,
                   # lines an instrument sends by itself when a connection opens (the AMI 430's greeting on its LAN
                   # port), read and dropped before the first command; none coming is fine (its serial port has none)
                   "greeting_lines": int,
                   "enq": bool}   # Pfeiffer's protocol: each command is acknowledged (ACK or NAK) and a reply is sent on ENQ
# what Kelvin reads in a card, and nothing else: a key outside these is refused, saying what it may have meant (as in a
# lab config). A misspelled one was ignored as if it weren't there: read_wen: let a look switch a 2400's output on,
# plausable: and statuss: let an open thermometer's 0 K through, raw.bloked: blocked nothing (audit of 0.3.52, I6)
CARD_KEYS = ("card", "id", "model", "vendor", "kind", "status", "manual", "manual_url", "notes", "vars", "identify",
             "connection", "on_connect", "parameters", "raw", "health", "safe_sequence", "error_query", "no_error",
             "display", "library", "actions", "jsonrpc", "techniques", "requires", "twin")
PARAM_KEYS = ("kind", "type", "unit", "label", "description", "get", "set", "values", "limits", "safe", "default",
              "max_rate", "ramp", "ramp_step", "readback", "tol", "timeout", "rate_param", "rate_per", "enables",
              "bool_text", "applies_when", "field", "read_when", "wait", "acquires", "parse", "source_range",
              "current_limit", "status", "busy", "arrived", "plausible", "words", "axis", "binary", "pairs", "y")
RAW_KEYS = ("reset", "blocked")
IDENTIFY_KEYS = ("idn", "example", "query", "usb", "also")
HEALTH_KEYS = ("query", "expect", "says", "before", "read", "range")
DISPLAY_KEYS = ("headline",)
ACTION_KEYS = ("send", "label", "drives")   # drivs: would have let a pulse fire with nobody asked
PARITY = {"n": "none", "e": "even", "o": "odd", "m": "mark", "s": "space"}   # a manual's letter, as PyVISA names it
FRAMING = re.compile(r"^\s*([5-8])\s*([NEOMS])\s*(1|1\.5|2)\s*$", re.I)        # 8N1, 7O1, 8E2
VAR_NAME = re.compile(r"^[a-z][a-z0-9_]{0,30}$")
VAR_VALUE = re.compile(r"^[A-Za-z0-9_.+-]{1,40}$")   # never spaces, separators or line ends: no command can hide in it
_TRUE = {"1", "on", "true", "yes", "open"}
_FALSE = {"0", "off", "false", "no", "closed", "close"}


class CardError(ValueError):
    def __init__(self, source: str, errors: List[str]):
        self.errors = list(errors)
        super().__init__("%s: %s" % (source, "; ".join(self.errors)))


FLOAT32 = 2.0 ** -24   # a single-precision number's relative rounding: a register's read-back is no finer
TYPED = 1e-12          # a number as a person typed it (a limit, a threshold): binary arithmetic's noise is finer


def real(x: Any) -> Optional[float]:
    """x as a float where it is a real number: an int, a float or one of NumPy's scalars (np.float32, np.int64, as a
    loaded run's values may be), never a bool; else None. The formatter's one test of a number: np.int64(401) was
    written 4e+02 and np.float32(2.86817e9) 3 GHz, at one figure (0.3.63's review)."""
    if isinstance(x, bool) or not isinstance(x, numbers.Real):
        return None
    try:
        return float(x)
    except (TypeError, ValueError, OverflowError):
        return None


def figures(x: float, most: int = 10, rel: float = FLOAT32) -> int:
    """The significant figures a number holds: the fewest that give it back to a single-precision register's
    precision (3.99925e9: 6; 2.86817e9: 6; a float32's 1.600000024: 2; 0.1 + 0.2: 1). Every one a person set, never
    the noise of a register or of binary arithmetic (Priya's 3.99925 GHz shown as 3.999 GHz, W026). rel TYPED: a
    number no register held (a limit, a threshold), every digit typed (876502081.935, never 8.765021e+08)."""
    v = real(x)
    if v is None or not math.isfinite(v) or v == 0:
        return 1
    for n in range(1, most):
        if abs(float("%.*g" % (n, v)) - v) <= rel * abs(v):
            return n
    return most


def exact(x: float) -> str:
    """A number a person or a card gave (a limit, a threshold, a guard) with every digit it was given: num at
    figures(x, 17, TYPED)."""
    return num(x, figures(x, 17, TYPED))


def num(x: float, n: Optional[int] = 4) -> str:
    """A number to n significant figures (None: as many as it holds, figures), never with an exponent where digits
    read better (13020, not 1.302e+04: Ngozi)."""
    v = real(x)
    x = x if v is None else v
    if n is None:
        n = figures(x)
    text = "%.*g" % (n, x)
    if "e" in text and v is not None and 1e-4 <= abs(x) < 1e6:
        text = "%.*f" % (max(0, n - 1 - int(math.floor(math.log10(abs(float(text)))))), float(text))
    return text


def limits_text(lim: Sequence[float], unit: str = "") -> str:
    """Limits as Kelvin writes them, "[0, 299.995] mm": each with every digit a person or a card gave it (exact),
    never rounded onto a value they refuse ("300 mm is outside [0, 300] mm" for limits of [0, 299.995]; "[2.86e+09,
    2.88e+09] Hz" for 2.8805 GHz: 0.3.63's review). Every limit Kelvin writes: refusals, listings, config errors."""
    return "[%s, %s]%s" % (exact(lim[0]), exact(lim[1]), " " + unit if unit else "")


def _got(value: Any, most: int = 80) -> str:
    """A value an error quotes (as repr), cut short: a reply that was a whole trace where one number was expected
    once made a run's stop reason thousands of characters long."""
    text = repr(value)
    return text if len(text) <= most else "%s… (%d characters)" % (text[:most], len(text))


_AMOUNT = re.compile(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([^\d\s.+-][^\s]{0,11})\s*$")   # 9 mm, 1V


def in_unit(value: Any, unit: str) -> Optional[float]:
    """A value written with its unit ("9 mm", "2.82 GHz", "1V") as a number in unit: the unit as written, or an SI
    prefix of the same unit (50 um in mm is 0.05; 0.02 W in mW is 20). None when value isn't a number with a unit;
    ValueError when its unit isn't unit's."""
    m = _AMOUNT.match(value) if isinstance(value, str) else None
    if m is None:
        return None
    from decimal import Decimal
    from .units import _name, split
    number, written = m.group(1), m.group(2)
    if written == unit:
        return float(number)
    given, want = split(_name(written)), split(_name(unit)) if unit else None
    if given is None or want is None or given[1] != want[1]:
        raise ValueError("%r isn't a number in %s" % (value, unit or "this setting's unit (it has none)"))
    return float(Decimal(number).scaleb(given[0] - want[0]))


UNREAD = "unknown (no answer)"   # how a value Kelvin couldn't read is shown, whatever its type


def unread(value: Any) -> bool:
    """A value Kelvin couldn't read, as snapshots and setup keep it ("ERROR: …"). Never a value: a field test showed a
    source's output as on while it didn't answer, because the error text, not being empty, read as on."""
    return isinstance(value, str) and value.startswith("ERROR")


def parity_name(value: Any) -> Optional[str]:
    """none, odd, even, mark or space, from the word or the letter a manual gives (N, O, E, M, S); None for neither."""
    text = str(value).strip().lower()
    return text if text in PARITY.values() else PARITY.get(text)


def serial_settings(conn: Dict[str, Any]) -> Dict[str, Any]:
    """A connection block with its serial framing spelled out: framing "8N1" as data_bits, parity and stop_bits (it
    wins over those keys, as a lab config's framing does over its card's), and a parity letter as its name. A value
    that is neither is left as written, for the connecting to refuse with what it should be."""
    out = dict(conn)
    m = FRAMING.match(str(out.pop("framing", "") or ""))
    if m:
        out.update(data_bits=int(m.group(1)), parity=PARITY[m.group(2).lower()], stop_bits=float(m.group(3)))
    if "parity" in out and parity_name(out["parity"]):
        out["parity"] = parity_name(out["parity"])
    return out


def as_sent(command: str) -> str:
    """A card's command as it goes to the instrument: the manual's optional [nodes] left out, as a parameter's command
    is rendered (SYSTem:ERRor[:NEXT]? goes out as SYSTem:ERRor?; an instrument takes the brackets for an unknown
    header)."""
    return re.sub(r"\[[^\]]*\]", "", str(command)).strip()


SI_UNITS = {"V", "A", "Hz", "W", "s", "Ω", "T", "K", "F", "H", "S", "m"}
_PREFIXES = [(1e9, "G"), (1e6, "M"), (1e3, "k"), (1.0, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n"), (1e-12, "p"), (1e-15, "f")]
_PREFIX_OF = {p: f for f, p in _PREFIXES if p}


def si_parts(x: float, unit: str) -> Tuple[float, float, str]:
    """(value in the shown unit, divisor applied, shown unit): 3.99e9, 'Hz' -> (3.99, 1e9, 'GHz'). A unit as files
    and people type it is Kelvin's first (mOhm is mΩ, uV µV), so it takes its prefix too (1.302e+04 mOhm: Ngozi)."""
    if unit and unit not in SI_UNITS:
        from .units import spelled
        unit = spelled(unit)
    if x != 0 and unit not in SI_UNITS and len(unit) > 1 and unit[0] in _PREFIX_OF and unit[1:] in SI_UNITS:
        base = _PREFIX_OF[unit[0]]  # an already-prefixed unit such as mW or mm
        v, f, u = si_parts(x * base, unit[1:])
        return v, f / base, u
    if unit not in SI_UNITS or x == 0 or not math.isfinite(x):
        return x, 1.0, unit
    for factor, prefix in _PREFIXES:
        if abs(x) >= factor * 0.99995:
            break
    return x / factor, factor, prefix + unit


def si(x: float, unit: str, n: Optional[int] = 4) -> str:
    """3.99e9 Hz -> '3.99 GHz', -8.83e-9 V -> '-8.83 nV', -0.0013 mW -> '-1.3 µW'; other units stay plain. n: the
    significant figures (None: as many as the number holds, as a setting is shown: 3.99925 GHz)."""
    r = real(x)   # a NumPy scalar scaled as a float, never in float32's own arithmetic
    x = x if r is None else r
    v, _, u = si_parts(x, unit)
    return num(v, figures(x) if n is None else n) + (" " + u if u else "")


def plain_number(x: Any) -> str:
    """A number as an instrument is sent it: digits and a point, never an exponent, to 12 significant digits (an
    instrument that reads digits and a point took 5e-05 for 5)."""
    text = "%.12g" % x
    if "e" not in text and "E" not in text:
        return text
    from decimal import Decimal
    return format(Decimal(text), "f")


@dataclass
class ParamSpec:
    name: str
    kind: str
    type: str = "float"
    unit: str = ""
    get_cmd: Optional[Template] = None
    set_cmd: Optional[Template] = None
    limits: Optional[Tuple[float, float]] = None   # vendor hard limits
    values: Optional[Dict[str, str]] = None        # enum name -> wire code
    safe: Any = None
    default: Any = None
    max_rate: Optional[float] = None               # unit per second
    ramp: str = "none"                             # gate | instrument | none
    ramp_step: Optional[float] = None
    readback: Optional[str] = None                 # param reporting the actual value
    tol: float = 0.0
    timeout: float = 600.0
    rate_param: Optional[str] = None               # param holding the instrument's ramp rate
    rate_per: str = "s"
    enables: Tuple[str, ...] = ()                  # drives this switch applies to the sample
    bool_text: Tuple[str, str] = ("1", "0")
    axis: Optional[Tuple[str, str]] = None         # trace x-axis: (start param, stop param)
    x_values: Optional[str] = None                 # or a trace of x values (a spectrometer's wavelengths)
    axis_step: Optional[Tuple[str, str]] = None    # or point i at origin + i * step (an oscilloscope's time axis)
    binary: Optional[str] = None                   # a trace sent as a block of binary numbers: "int16" ("... little")
    pairs: bool = False                            # a trace sent as two numbers per point (re, im): y from re and im
    y: Optional[str] = None                        # a trace's values from its raw numbers: "(raw - yref) * yinc"
    applies_when: Optional[str] = None             # drive that must be on for this one to reach the sample
    label: str = ""                                # human name, e.g. "Compliance"
    words: Optional[Tuple[str, str]] = None        # how a bool reads, e.g. ("open", "closed")
    field: Optional[int] = None                    # reply is comma-separated: take this element (0-based)
    parse: Optional[str] = None                    # regex whose first group is the value in a verbose reply
    read_when: Optional[str] = None                # only query while this switch is on (some reads turn outputs on)
    acquires: bool = False                         # reading runs an acquisition (a frame, a count): only when asked
    get_before: List[str] = dataclasses.field(default_factory=list)   # sent first: arm, trigger, *OPC?
    wait_s: Optional[float] = None                 # how long such a reading may take (its queries' timeout)
    description: str = ""
    # a source drive's own hardware settings, which protect the sample (protection.py):
    range_param: Optional[str] = None              # its output range, fixed just above a device's limit
    autorange_param: Optional[str] = None          # its autorange switch, kept off so the range can't grow
    range_steps: Tuple[float, ...] = ()            # the ranges it has
    current_limit: Optional[str] = None            # the source's own current limit (compliance)
    # a reading Kelvin can vouch for (Instrument.read raises SensorError otherwise): an open thermometer reads 0 K,
    # which passed a "T < 10 K" interlock
    status_cmd: Optional[Template] = None          # a query saying whether the reading is valid (Lake Shore RDGST? A)
    status_ok: str = r"^\s*\+?0+\s*$"              # what its reply matches when it is (Lake Shore: 0)
    plausible: Optional[Tuple[float, float]] = None   # a reading outside this is a fault, not a value
    # a move the instrument makes by itself (a stage, a piezo), followed until its status says it is there before its
    # read-back is trusted: a delay line read mid-move looked like a refused value and stopped runs at their first point
    busy_cmd: Optional[Template] = None            # a status query (SMC100: 1TS) ...
    busy_re: str = ""                              # ... whose reply matches this while it still moves (28 or 1E)
    arrived_cmd: Optional[Template] = None         # or one (PI: ONT? 1) ...
    arrived_re: str = ""                           # ... whose reply matches this once it is there (=1)

    @property
    def title(self) -> str:
        return self.label or self.name.replace("_", " ")

    @property
    def is_drive(self) -> bool:
        return self.kind == "drive"

    @property
    def numeric(self) -> bool:
        return self.type in ("float", "int")

    def coerce(self, value: Any) -> Any:
        """Turn user or model input into this parameter's canonical value."""
        t = self.type
        if t in ("float", "int"):
            if isinstance(value, bool):
                raise ValueError("%s needs a number, got %r" % (self.name, value))
            try:
                x = float(value)
            except (TypeError, ValueError):
                try:   # with its unit: 0.02 W for a power in mW
                    x = in_unit(value, self.unit)
                except ValueError:
                    x = None
                if x is None:
                    raise ValueError("%s needs a number%s, got %s" % (self.name, " in " + self.unit if self.unit
                                                                     else "", _got(value)))
            if not math.isfinite(x):
                raise ValueError("%s needs a finite number" % self.name)
            if t == "int":
                if x != int(x):
                    raise ValueError("%s needs an integer, got %r" % (self.name, value))
                return int(x)
            return x
        if t == "bool":
            if isinstance(value, bool):
                return value
            if isinstance(value, (int, float)) and value in (0, 1):
                return bool(value)
            s = str(value).strip().lower()
            if s in _TRUE or s == self.bool_text[0].lower():
                return True
            if s in _FALSE or s == self.bool_text[1].lower():
                return False
            raise ValueError("%s needs on/off, got %s" % (self.name, _got(value)))
        if t == "enum":
            if isinstance(value, bool):  # YAML reads a bare `off` as False
                value = "on" if value else "off"
            s = str(value).strip().lower()
            for name, code in (self.values or {}).items():
                if s == name.lower() or s == str(code).lower():
                    return name
            for name, code in (self.values or {}).items():   # an SCPI reply in short form: SIN for SINusoid
                m = re.match(r"([A-Z]*)[a-z]*(\d*)$", str(code))   # with its number: ARB1 for ARBitrary1
                short = m.group(1) + m.group(2) if m and m.group(1) else re.match(r"[A-Z]*", str(code)).group(0)
                if short and short != str(code) and s == short.lower():
                    return name
            raise ValueError("%s must be one of %s, got %s" % (self.name, ", ".join(self.values or {}), _got(value)))
        if t == "str":
            return str(value)
        raise ValueError("%s is a trace and cannot be set" % self.name)

    def family(self) -> Any:
        """Every command that touches this parameter, listed or not (see Template.header_prefix)."""
        words = list(self.bool_text) if self.type == "bool" else (
            [str(v) for v in (self.values or {}).values()] if self.type == "enum" else None)
        return self.set_cmd.header_prefix(words)

    def to_wire(self, value: Any) -> str:
        if self.type == "float":
            return plain_number(value)
        if self.type == "int":
            return str(int(value))
        if self.type == "bool":
            return self.bool_text[0] if value else self.bool_text[1]
        if self.type == "enum":
            return str((self.values or {})[value])
        if self.type == "trace":
            return ",".join("%.6g" % x for x in value)
        return str(value)   # an image: the path of its file

    def from_wire(self, text: str) -> Any:
        text = text.strip()
        if self.parse:
            m = re.search(self.parse, text)
            if m:
                text = (m.group(1) if m.groups() else m.group(0)).strip()
        if self.field is not None and self.type != "trace":
            parts = [x.strip() for x in text.split(",")]
            if len(parts) > self.field:
                text = parts[self.field]
        if self.type == "trace":
            return trace_numbers(text)
        if self.type in ("str", "image"):
            return text
        return self.coerce(text)

    def show(self, value: Any) -> str:
        if value is None:
            return "?"
        if unread(value):
            return UNREAD
        if self.type == "bool":   # on or off only for what reads as one: never a reply or an error that isn't
            on, off = self.words or ("on", "off")
            try:
                return on if self.coerce(value) else off
            except ValueError:
                return "unknown (%s)" % _got(value, 40)
        if self.type == "trace":
            return "trace (%d points)" % len(value)
        if self.type == "image":
            return "image %s" % (str(value).replace("\\", "/").rsplit("/", 1)[-1] if value else "(none)")
        if self.numeric and isinstance(value, (int, float)):
            # a setting (one Kelvin can set) holds the digits it was set to, read back or not: 3.99925 GHz, never
            # 3.999 GHz beside a 750 kHz line (Priya, W026), 2.86817 GHz on a card (Erik); a register's noise never
            # (figures: 1.600000024 K is 1.6 K). A reading's last digits are its noise: four
            return si(value, self.unit, None if self.set_cmd is not None else 4)
        return str(value) + (" " + self.unit if self.unit and self.numeric else "")

    def show_reading(self, value: Any) -> str:
        """A value read from the instrument as a reading (a set point's read-back where it got to, a drive's own
        reading): four figures, whatever kind of parameter shows it; its last digits are noise (10.000546 K)."""
        if self.numeric and isinstance(value, (int, float)) and not isinstance(value, bool):
            return si(value, self.unit)
        return self.show(value)

    def show_set(self, value: Any) -> str:
        """A value as a plan set it: its number to ten figures (mw.frequency 2.86994 GHz said as 2.87 GHz: Erik,
        2026-12-22), the plan's own number even where it is a register's noise. What an instrument reads back is
        show's: a setting's digits as it holds them (figures), a reading's four. A value the plan wrote with its unit
        ("2 T", "500 mT") is its number, its unit said once: a report said "ramp to 2 T T", "0 V V to 1 V V"."""
        if self.numeric and isinstance(value, str):
            try:
                value = self.coerce(value)
            except ValueError:
                pass
        if self.numeric and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            v, _, unit = si_parts(value, self.unit)
            return "%.10g" % v + (" " + unit if unit else "")
        return self.show(value)

    def distance(self, value: Any) -> float:
        """How far a drive value is from safe (0 = at safe). Two values count as safe beside the safe value itself:
        one a hair from it (a read-back's last digits), and one nearer zero than a safe value that is the end of its
        limits nearest zero, the least the instrument outputs: an SR860's sine out reads 0 V under its least, 1 nV,
        and was shown as on. A gate held at -0.5 V under limits [0, 10] is still away."""
        if self.numeric:
            d = abs(value - self.safe)
            if d and self.limits:
                lo, hi = self.limits
                if d <= 1e-9 * max(abs(lo), abs(hi), abs(self.safe)):
                    return 0.0
                least = lo if abs(lo) <= abs(hi) else hi
                if self.safe == least and (0 <= value <= self.safe or self.safe <= value <= 0):
                    return 0.0
            return d
        if self.type == "enum":
            names = list(self.values or {})
            return abs(names.index(value) - names.index(self.safe))
        return 0.0 if value == self.safe else 1.0


@dataclass
class HealthCheck:
    query: Optional[str] = None
    expect: Optional[str] = None
    read: Optional[str] = None
    range: Optional[Tuple[float, float]] = None
    says: str = ""                  # what it means when the reply isn't as expected, in words, with what to do
    # readings asked only while this check holds (Instrument.read): a Keithley 2400 left measuring continuously never
    # answers :READ?, and asking it again and again until the bus hung froze every instrument on it (field test)
    before: Tuple[str, ...] = ()


@dataclass
class Action:
    """A named command with no value, as the manual gives it: trigger a measurement, arm an acquisition, fire a
    burst. One that drives the sample (drives: true, a burst of the generator) asks a person, like a drive change."""
    name: str
    send: List[str]
    label: str = ""
    drives: bool = False
    # drives the sample only while this switch is on (drives: output): a Keithley 2400's :ABORt can turn its output
    # off, which only matters while it is on, so it asks a person then and goes ahead otherwise
    drives_when: Optional[str] = None


@dataclass
class Card:
    id: str
    model: str
    kind: str
    status: str
    params: Dict[str, ParamSpec]
    vendor: str = ""
    idn_pattern: Optional[str] = None
    idn_example: Optional[str] = None
    idn_own: Optional[str] = None   # its own identity reply (idn_pattern also holds the others it fits)
    # other identity replies the card fits, each in full, with what answers so, in words, and a query confirming it
    # (identify.also): a Keithley 2450 set to its 2400 command set answers as a 2400, without "INC."
    idn_variants: List[Dict[str, str]] = field(default_factory=list)
    error_query: Optional[Template] = None
    no_error: Optional[str] = None             # a regex for the error query's reply that means no error (SMC100: 1TE@)
    safe_sequence: List[str] = field(default_factory=list)
    health: List[HealthCheck] = field(default_factory=list)
    reset: List[Template] = field(default_factory=list)
    blocked: List[Template] = field(default_factory=list)
    twin: Optional[str] = None
    headline: Optional[str] = None                 # the reading to feature in the lab panel
    notes: List[str] = field(default_factory=list)
    manual: str = ""
    manual_url: str = ""                                        # where the maker publishes that manual (https)
    source: str = ""
    connection: Dict[str, Any] = field(default_factory=dict)   # terminations, serial settings, timeouts
    idn_query: str = "*IDN?"                                    # what discovery asks to identify the model
    usb_ids: List[str] = field(default_factory=list)            # "VID:PID" in hex, for serial-over-USB devices
    on_connect: List[str] = field(default_factory=list)         # configuration commands sent when connecting
    vars: Dict[str, Dict[str, str]] = field(default_factory=dict)   # per-installation names: {name: {default, label}}
    bound: Dict[str, str] = field(default_factory=dict)             # the values this copy was made with
    data: Dict[str, Any] = field(default_factory=dict, repr=False)  # as written, to bind other values
    library: Dict[str, Any] = field(default_factory=dict)            # the maker's module or DLL (library.py)
    jsonrpc: Dict[str, Any] = field(default_factory=dict)            # its JSON-RPC interface (jsonrpc.py)
    requires: List[str] = field(default_factory=list)   # the maker's Python packages its driver imports (envs.py)
    actions: Dict[str, "Action"] = field(default_factory=dict)   # named commands: trigger, arm, fire a burst
    # hardware-timed, buffered measurements a plan runs (techniques.py): cyclic voltammetry, a scope's burst capture
    techniques: Dict[str, Any] = field(default_factory=dict)

    def bind(self, values: Optional[Dict[str, Any]]) -> "Card":
        """This card with its variables set for one instrument (which sensor, channel or output it uses)."""
        if not self.vars or not values:
            return self
        return parse_card(self.data, self.source, values)

    def param(self, name: str) -> ParamSpec:
        try:
            return self.params[name]
        except KeyError:
            raise KeyError("%s has no parameter %r (has: %s)" % (self.id, name, ", ".join(self.params)))

    def variant(self, idn: str) -> Optional[Dict[str, str]]:
        """The other identity this reply is, among those the card fits (identify.also); None for its own, or none."""
        if not self.idn_variants or (self.idn_own and re.search(self.idn_own, idn or "", re.I)):
            return None
        return next((v for v in self.idn_variants if re.search(v["idn"], idn or "", re.I)), None)

    def guards(self, param: str) -> List["HealthCheck"]:
        """The checks that must hold before this reading is asked (health: before)."""
        return [h for h in self.health if param in h.before]

    @property
    def drives(self) -> List[ParamSpec]:
        return [p for p in self.params.values() if p.is_drive]

    def range_owner(self, name: str) -> Optional[ParamSpec]:
        """The drive whose source range (or autorange switch) this parameter is, if any."""
        for p in self.params.values():
            if name in (p.range_param, p.autorange_param):
                return p
        return None

    @property
    def setters(self) -> List[ParamSpec]:
        """Parameters with a set command, most specific command first (OUTPut2 before OUTPut), so a command
        that could fit two templates goes to the one written for it."""
        return sorted((p for p in self.params.values() if p.set_cmd is not None), key=lambda p: -len(p.set_cmd.text))

    @property
    def getters(self) -> List[ParamSpec]:
        return sorted((p for p in self.params.values() if p.get_cmd is not None), key=lambda p: -len(p.get_cmd.text))


def trace_x(row: Dict[str, Any], key: str, n: int) -> List[float]:
    """The x values of a trace in a recorded row: the values recorded with it (a spectrometer's wavelengths), or
    evenly spaced between the start and stop recorded with it, or the point index. An x value that isn't a number (a
    NaN, which the record keeps as None) is NaN."""
    xs = row.get(key + ".x")
    if isinstance(xs, list) and len(xs) == n:
        return [float(x) if _is_number(x) else float("nan") for x in xs]
    axis = row.get(key + ".axis")
    x0, x1 = axis if isinstance(axis, (list, tuple)) and len(axis) == 2 and all(map(_finite, axis)) else (0, n - 1)
    return [x0 + (x1 - x0) * i / (n - 1 if n > 1 else 1) for i in range(n)]


def _finite(v: Any) -> bool:
    return _is_number(v) and math.isfinite(v)


def thin(ys: Sequence[Any], most: int) -> List[int]:
    """Which of a trace's points to draw when it has more than `most`: the first and the last, and in each stretch the
    lowest and the highest value, so a narrow dip or peak (a resonance) is never stepped over."""
    n = len(ys)
    if n <= most:
        return list(range(n))
    size = -(-n // max(1, (most - 2) // 2))
    keep = {0, n - 1}
    for start in range(0, n, size):
        stretch = [i for i in range(start, min(n, start + size)) if _finite(ys[i])]
        if stretch:
            keep.update((min(stretch, key=ys.__getitem__), max(stretch, key=ys.__getitem__)))
    return sorted(keep)


def plot_points(xs: Sequence[Any], ys: Sequence[Any], most: int) -> Tuple[List[Any], List[Any]]:
    """A trace as a plot draws it: thinned (thin), with None for a value or an x that is not a number (NaN, inf),
    which JSON can't carry."""
    keep = thin(ys, most)
    return [xs[i] if _finite(xs[i]) else None for i in keep], [ys[i] if _finite(ys[i]) else None for i in keep]


BINARY_REPLY = ("the numbers came in binary, not as text: the instrument's data format was changed, perhaps by another "
                "program (FORMat:DATA REAL,64 on many instruments). Send its text format first in the reading "
                "(FORMat:DATA ASCii,0), or give the card binary: float64")


def trace_numbers(text: str) -> List[float]:
    """A trace's numbers from its reply: separated by commas, spaces or line ends (HP's analyzers send a line per
    point), after the IEEE 488.2 block header an instrument may send first (#800012345 says 8 digits of length
    follow; #0 has none)."""
    text = text.strip()
    m = re.match(r"^#([1-9])", text)
    if m:
        text = text[2 + int(m.group(1)):]
    elif text.startswith("#0"):
        text = text[2:]
    parts = re.split(r"[,\s]+", text)
    try:
        return [float(x) for x in parts if x.strip()]
    except ValueError:
        if m or any(not (" " <= c <= "~" or c in "\t\r\n") for c in text[:256]):   # a block of bytes, not text
            raise ValueError(BINARY_REPLY) from None
        raise ValueError("the reply is not a list of numbers: %r" % text[:80]) from None


def _is_number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _y_names(y: Optional[str], problem: Callable[[str], None]) -> List[str]:
    """The names a trace's y expression uses (not its functions'), or none when it doesn't parse."""
    import ast
    if not y:
        return []
    try:
        tree = ast.parse(y, mode="eval")
    except SyntaxError as e:
        problem("not an expression: %s" % e.msg)
        return []
    called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    return sorted({n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and id(n) not in called})


def _unknown(section: Any, known: Tuple[str, ...], path: str, err: Callable[[str, str], None]) -> None:
    """Each key of a card's section that Kelvin doesn't read, refused with what it may have meant (path: where the
    section is, "" for the card's top, else ending in a dot)."""
    if not isinstance(section, dict):
        return
    for key in section:
        if str(key) not in known:
            near = difflib.get_close_matches(str(key), known, n=1, cutoff=0.6)
            err(path + str(key), "not something Kelvin reads here%s (it reads %s; a note to yourself goes after a #)"
                % (": did you mean %s?" % near[0] if near else "", ", ".join(known)))


def _template(text: Any, err: Callable[[str, str], None], path: str, prefix: bool = False) -> Any:
    try:
        return Template(str(text)).header_prefix() if prefix else Template(str(text))   # PUT /x: not every PUT
    except ValueError as e:
        err(path, str(e))
        return None


def _parse_param(name: str, p: Any, err: Callable[[str, str], None]) -> Optional[ParamSpec]:
    path = "parameters.%s" % name
    if not isinstance(p, dict):
        err(path, "must be a mapping")
        return None
    _unknown(p, PARAM_KEYS, path + ".", err)
    kind = p.get("kind")
    if kind not in KINDS:
        err(path + ".kind", "must be measure or drive")
        kind = "measure"
    typ = p.get("type", "float")
    if typ not in TYPES:
        err(path + ".type", "must be one of %s" % ", ".join(TYPES))
        typ = "float"
    get = p.get("get")
    get_before: List[str] = []
    if isinstance(get, list):   # an acquisition: arm, trigger, wait (*OPC?), then fetch
        if not get or not all(isinstance(c, str) and c.strip() for c in get):
            err(path + ".get", "a command, or a list of commands whose last one reads the value")
            get = None
        else:
            get_before, get = [as_sent(c) for c in get[:-1]], get[-1]
    get_cmd = _template(get, err, path + ".get") if get else None
    set_cmd = _template(p["set"], err, path + ".set") if p.get("set") else None
    if set_cmd is not None and not set_cmd.has_value:
        err(path + ".set", "needs {value}")
    if get_cmd is not None and get_cmd.has_value:
        err(path + ".get", "must not contain {value}")
    if not p.get("get") and not p.get("set"):
        err(path, "needs a get or set command")

    values = None
    if typ == "enum":
        v = p.get("values")
        if isinstance(v, list) and v:
            values = {str(x): str(x) for x in v}
        elif isinstance(v, dict) and v:
            values = {str(k): str(c) for k, c in v.items()}
        else:
            err(path + ".values", "an enum needs a list or mapping of values")
            values = {}

    limits = None
    if "limits" in p:
        lim = p["limits"]
        if typ not in ("float", "int"):
            err(path + ".limits", "only numbers have limits")
        elif not (isinstance(lim, (list, tuple)) and len(lim) == 2 and all(_is_number(x) for x in lim) and lim[0] < lim[1]):
            err(path + ".limits", "must be [low, high] with low < high")
        else:
            limits = (float(lim[0]), float(lim[1]))

    def opt_float(key: str) -> Optional[float]:
        if p.get(key) is None:
            return None
        if not _is_number(p[key]):
            err(path + "." + key, "must be a number")
            return None
        return float(p[key])

    spec = ParamSpec(
        name=name, kind=kind, type=typ, unit=str(p.get("unit", "")),
        get_cmd=get_cmd, set_cmd=set_cmd, limits=limits, values=values,
        max_rate=opt_float("max_rate"), ramp=p.get("ramp", "none"),
        ramp_step=opt_float("ramp_step"), readback=p.get("readback"),
        tol=opt_float("tol") or 0.0, timeout=opt_float("timeout") or 600.0,
        rate_param=p.get("rate_param"), rate_per=p.get("rate_per", "s"),
        enables=tuple(p.get("enables") or ()),
        bool_text=tuple(str(x) for x in p.get("bool_text", ("1", "0"))),
        label=str(p.get("label", "")),
        applies_when=p.get("applies_when"),
        description=str(p.get("description", "")),
    )
    if p.get("field") is not None:
        if not isinstance(p["field"], int) or isinstance(p["field"], bool) or p["field"] < 0:
            err(path + ".field", "must be a 0-based element index")
        else:
            spec.field = p["field"]
    if p.get("read_when") is not None:
        spec.read_when = str(p["read_when"])
    spec.get_before = get_before
    if get_before and p.get("acquires") is not True:
        err(path + ".get", "a reading that sends commands first (arm, trigger) runs an acquisition: add acquires: true")
    if p.get("wait") is not None:
        if not _is_number(p["wait"]) or not 0 < float(p["wait"]) <= 3600:
            err(path + ".wait", "the seconds the acquisition may take (up to 3600)")
        else:
            spec.wait_s = float(p["wait"])
    if p.get("acquires") is not None:
        if not isinstance(p["acquires"], bool):
            err(path + ".acquires", "must be true or false")
        else:
            spec.acquires = p["acquires"]
    if p.get("parse") is not None:
        try:
            re.compile(str(p["parse"]))
            spec.parse = str(p["parse"])
        except re.error as e:
            err(path + ".parse", "not a valid regex: %s" % e)
    rng = p.get("source_range")
    if rng is not None:
        steps = rng.get("steps") if isinstance(rng, dict) else None
        if (not isinstance(rng, dict) or not rng.get("param") or not isinstance(steps, list) or not steps
                or not all(_is_number(x) and x > 0 for x in steps) or kind != "drive"):
            err(path + ".source_range", "a drive's source range is {param: range parameter, auto: autorange switch "
                                        "(optional), steps: [the ranges, ascending]}")
        else:
            spec.range_param = str(rng["param"])
            spec.autorange_param = str(rng["auto"]) if rng.get("auto") else None
            spec.range_steps = tuple(sorted(float(x) for x in steps))
    if p.get("current_limit") is not None:
        spec.current_limit = str(p["current_limit"])
    status = p.get("status")
    if status is not None:   # status: "RDGST? A", or {get: "RDGST? A", ok: "^0+$"}
        status = {"get": status} if isinstance(status, str) else status
        if not isinstance(status, dict) or not status.get("get") or set(status) - {"get", "ok"} \
                or not get or typ not in ("float", "int"):
            err(path + ".status", "a reading's status query, e.g. \"RDGST? A\", or {get: query, ok: regex its reply "
                                  "matches while the reading is valid (default: 0)}")
        else:
            spec.status_cmd = _template(status["get"], err, path + ".status")
            if status.get("ok") is not None:
                try:
                    re.compile(str(status["ok"]))
                    spec.status_ok = str(status["ok"])
                except re.error as e:
                    err(path + ".status.ok", "not a valid regex: %s" % e)
    for key, when in (("busy", "while it still moves"), ("arrived", "once it is there")):
        st = p.get(key)
        if st is None:
            continue
        if not isinstance(st, dict) or not st.get("get") or not st.get("match") or set(st) - {"get", "match"}                 or not p.get("set"):
            err(path + "." + key, "a setting the instrument moves to by itself: {get: its status query, match: the "
                                  "regex its reply matches %s}" % when)
            continue
        try:
            re.compile(str(st["match"]))
        except re.error as e:
            err(path + "." + key + ".match", "not a valid regex: %s" % e)
            continue
        setattr(spec, key + "_cmd", _template(st["get"], err, path + "." + key))
        setattr(spec, key + "_re", str(st["match"]))
    plausible = p.get("plausible")
    if plausible is not None:
        if typ not in ("float", "int") or not (isinstance(plausible, (list, tuple)) and len(plausible) == 2
                                                and all(_is_number(x) for x in plausible)
                                                and plausible[0] < plausible[1]):
            err(path + ".plausible", "the range a reading can really have, [low, high]: outside it the sensor is "
                                     "faulty (an open thermometer reads 0 K)")
        else:
            spec.plausible = (float(plausible[0]), float(plausible[1]))
    words = p.get("words")
    if words is not None:
        if typ != "bool" or not (isinstance(words, (list, tuple)) and len(words) == 2):
            err(path + ".words", "only bools have words: [on_word, off_word]")
        else:
            spec.words = (str(words[0]), str(words[1]))
    axis = p.get("axis")
    if axis is not None:
        if typ == "trace" and isinstance(axis, dict) and axis.get("values") and len(axis) == 1:
            spec.x_values = str(axis["values"])
        elif typ == "trace" and isinstance(axis, dict) and axis.get("origin") and axis.get("step") and len(axis) == 2:
            spec.axis_step = (str(axis["origin"]), str(axis["step"]))
        elif typ != "trace" or not isinstance(axis, dict) or not axis.get("start") or not axis.get("stop"):
            err(path + ".axis", "only traces have an axis: {start: param, stop: param}, {origin: param, step: param} "
                                "or {values: param}")
        else:
            spec.axis = (str(axis["start"]), str(axis["stop"]))
    binary = p.get("binary")
    if binary is not None:
        number, _, order = str(binary).strip().partition(" ")
        if typ != "trace" or number not in BINARY or order.strip() not in ("", "big", "little"):
            err(path + ".binary", "a trace's binary numbers: one of %s, with little after it when the lowest byte "
                                  "comes first" % ", ".join(BINARY))
        else:
            spec.binary = str(binary).strip()
    if p.get("pairs") is not None:
        if typ != "trace" or not isinstance(p["pairs"], bool):
            err(path + ".pairs", "a trace sent as two numbers per point (real and imaginary): pairs: true")
        else:
            spec.pairs = p["pairs"]
    if p.get("y") is not None:
        if typ != "trace":
            err(path + ".y", "only traces have y: their values from raw and the card's parameters")
        else:
            spec.y = str(p["y"]).strip()
    if spec.ramp not in RAMPS:
        err(path + ".ramp", "must be gate, instrument or none")
    if spec.rate_per not in ("s", "min"):
        err(path + ".rate_per", "must be s or min")
    if len(spec.bool_text) != 2:
        err(path + ".bool_text", "must be [on_text, off_text]")
        spec.bool_text = ("1", "0")
    elif any(isinstance(x, bool) for x in p.get("bool_text") or ()):   # YAML reads a bare ON / OFF as true / false
        err(path + ".bool_text", "quote the words, e.g. [\"ON\", \"OFF\"]")

    for key in ("safe", "default"):
        if p.get(key) is None:
            continue
        try:
            val = spec.coerce(p[key])
        except ValueError as e:
            err(path + "." + key, str(e))
            continue
        if limits and not limits[0] <= val <= limits[1]:
            from .units import outside   # as every limit refusal writes it: never "300 is outside limits [0, 300]"
            err(path + "." + key, "%s is outside limits %s" % outside(val, limits))
            continue
        setattr(spec, key, val)

    if kind == "drive":
        if p.get("set") is None:
            err(path, "a drive needs a set command")
        if typ not in ("float", "int", "bool", "enum"):
            err(path + ".type", "a drive must be float, int, bool or enum")
        if spec.safe is None:
            err(path + ".safe", "a drive needs a safe value")
        if spec.numeric and limits is None:
            err(path + ".limits", "a numeric drive needs limits")
    if spec.ramp == "gate":
        if not spec.numeric:
            err(path + ".ramp", "only numbers can be ramped")
        if not spec.max_rate or spec.max_rate <= 0:
            err(path + ".max_rate", "gate ramping needs max_rate > 0")
    return spec


def _card_vars(data: Dict[str, Any], err: Callable[[str, str], None]) -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    raw = data.get("vars") or {}
    if not isinstance(raw, dict):
        err("vars", "must be a mapping of name: default (or {default, label})")
        return out
    for name, v in raw.items():
        spec = v if isinstance(v, dict) else {"default": v}
        default = str(spec.get("default", ""))
        if not VAR_NAME.match(str(name)) or name == "value":
            err("vars." + str(name), "a name is lowercase letters, digits and _ (and not value)")
        elif not VAR_VALUE.match(default):
            err("vars." + str(name), "the default %r must be letters, digits and . _ + - only" % default)
        else:
            out[str(name)] = {"default": default, "label": str(spec.get("label") or name)}
    return out


def _substitute(obj: Any, values: Dict[str, str]) -> Any:
    if isinstance(obj, str):
        for k, v in values.items():
            obj = obj.replace("{%s}" % k, v)
        return obj
    if isinstance(obj, list):
        return [_substitute(x, values) for x in obj]
    if isinstance(obj, dict):
        return {k: _substitute(v, values) for k, v in obj.items()}
    return obj


def parse_card(data: Any, source: str = "card", values: Optional[Dict[str, Any]] = None) -> Card:
    errors: List[str] = []

    def err(path: str, msg: str) -> None:
        errors.append("%s: %s" % (path, msg))

    if not isinstance(data, dict):
        raise CardError(source, ["a card must be a mapping"])
    if data.get("card") != 1:
        err("card", "schema version must be 1")
    _unknown(data, CARD_KEYS, "", err)
    original = data
    card_vars = _card_vars(data, err)
    chosen = {k: v["default"] for k, v in card_vars.items()}
    for k, v in (values or {}).items():
        if k not in card_vars:
            err("vars." + str(k), "the card has no variable %r (it has: %s)" % (k, ", ".join(card_vars) or "none"))
        elif not VAR_VALUE.match(str(v)):
            err("vars." + str(k), "%r: letters, digits and . _ + - only" % v)
        else:
            chosen[k] = str(v)
    if card_vars:
        data = _substitute({k: v for k, v in data.items() if k != "vars"}, chosen)
    # a technique's commands name its own parameters ({start}); techniques.parse checks those
    leftover = sorted(set(re.findall(r"\{([a-z_][a-z0-9_]*)\}", repr({k: v for k, v in data.items()
                                                                         if k != "techniques"})))
                      - {"value", "address"})
    if leftover:
        err("vars", "the commands use %s, which the card does not declare under vars" % ", ".join(leftover))
    for key in ("id", "model", "kind"):
        if not data.get(key):
            err(key, "required")
    status = data.get("status", "draft")
    if status not in STATUSES:
        err("status", "must be one of %s" % ", ".join(STATUSES))

    raw_params = data.get("parameters")
    params: Dict[str, ParamSpec] = {}
    if not isinstance(raw_params, dict) or not raw_params:
        err("parameters", "at least one parameter is required")
    else:
        for name, p in raw_params.items():
            spec = _parse_param(str(name), p, err)
            if spec is not None:
                params[str(name)] = spec

    for spec in params.values():
        path = "parameters.%s" % spec.name
        if spec.readback is not None:
            rb = params.get(spec.readback)
            if rb is None or rb.get_cmd is None or not rb.numeric:
                err(path + ".readback", "must name a readable numeric parameter")
        if spec.rate_param is not None and spec.rate_param not in params:
            err(path + ".rate_param", "unknown parameter %r" % spec.rate_param)
        for dep in spec.enables:
            if dep not in params or not params[dep].is_drive:
                err(path + ".enables", "%r is not a drive on this card" % dep)
        if spec.applies_when is not None and (spec.applies_when not in params or not params[spec.applies_when].is_drive
                                              or params[spec.applies_when].get_cmd is None):
            err(path + ".applies_when", "%r is not a readable drive on this card" % spec.applies_when)
        if spec.read_when is not None and (spec.read_when not in params or params[spec.read_when].type != "bool"):
            err(path + ".read_when", "%r is not an on/off parameter on this card" % spec.read_when)
        for ax in (spec.axis or ()) + (spec.axis_step or ()):
            if ax not in params or params[ax].get_cmd is None or not params[ax].numeric:
                err(path + ".axis", "%r is not a readable numeric parameter" % ax)
        own = ("re", "im") if spec.pairs else ("raw",)   # the reply's numbers: raw, or each point's pair
        for name in _y_names(spec.y, lambda problem: err(path + ".y", problem)):
            if name not in own and name not in CONSTANTS and (name not in params or params[name].get_cmd is None
                                                              or not params[name].numeric):
                err(path + ".y", "%r is not %s or a readable numeric parameter on this card" % (name, " or ".join(own)))
        if spec.x_values and (spec.x_values not in params or params[spec.x_values].type != "trace"
                              or params[spec.x_values].get_cmd is None):
            err(path + ".axis", "%r is not a readable trace on this card" % spec.x_values)
        if spec.range_param is not None and (spec.range_param not in params or not params[spec.range_param].numeric
                                             or params[spec.range_param].set_cmd is None):
            err(path + ".source_range", "%r is not a settable numeric parameter on this card" % spec.range_param)
        if spec.autorange_param is not None and (spec.autorange_param not in params
                                                 or params[spec.autorange_param].type != "bool"
                                                 or params[spec.autorange_param].set_cmd is None):
            err(path + ".source_range", "%r is not a settable on/off parameter on this card" % spec.autorange_param)
        if spec.current_limit is not None and (spec.current_limit not in params
                                               or not params[spec.current_limit].is_drive
                                               or not params[spec.current_limit].numeric):
            err(path + ".current_limit", "%r is not a numeric drive on this card" % spec.current_limit)

    drives = [n for n, s in params.items() if s.is_drive]
    seq = [str(n) for n in (data.get("safe_sequence") or [])]
    for n in seq:
        if n not in drives:
            err("safe_sequence", "%r is not a drive" % n)
    seq = [n for n in seq if n in drives] + [n for n in drives if n not in seq]

    health: List[HealthCheck] = []
    for i, h in enumerate(data.get("health") or []):
        path = "health[%d]" % i
        _unknown(h, HEALTH_KEYS, path + ".", err)
        if isinstance(h, dict) and h.get("query"):
            before = h.get("before") or []
            before = [before] if isinstance(before, str) else before
            if h.get("expect"):
                try:
                    re.compile(str(h["expect"]))
                except re.error as e:
                    err(path + ".expect", "not a valid regex: %s" % e)
            if not isinstance(before, list) or any(str(b) not in params or params[str(b)].get_cmd is None
                                                   for b in before):
                err(path + ".before", "the readings asked only while this check holds, by name")
                before = []
            elif before and not h.get("expect"):
                err(path + ".before", "needs expect: the reply that lets those readings be asked")
            health.append(HealthCheck(query=as_sent(h["query"]), expect=h.get("expect"),
                                      says=str(h.get("says") or ""), before=tuple(str(b) for b in before)))
        elif isinstance(h, dict) and h.get("read"):
            r = h.get("range")
            if h["read"] not in params:
                err(path, "unknown parameter %r" % h["read"])
            elif not (isinstance(r, (list, tuple)) and len(r) == 2 and all(_is_number(x) for x in r)):
                err(path, "a read check needs range: [low, high]")
            else:
                health.append(HealthCheck(read=str(h["read"]), range=(float(r[0]), float(r[1]))))
        else:
            err(path, "needs query (+ expect) or read (+ range)")

    raw = data.get("raw") or {}
    _unknown(raw, RAW_KEYS, "raw.", err)
    reset = [t for t in (_template(x, err, "raw.reset", True) for x in raw.get("reset") or []) if t]
    blocked = [t for t in (_template(x, err, "raw.blocked", True) for x in raw.get("blocked") or []) if t]
    error_query = _template(data["error_query"], err, "error_query") if data.get("error_query") else None
    no_error = None
    if data.get("no_error") is not None:
        try:
            no_error = re.compile(str(data["no_error"])).pattern
        except re.error as e:
            err("no_error", "not a valid regex: %s" % e)
        if error_query is None:
            err("no_error", "the reply of the error query that means no error: give error_query too")
    identify = data.get("identify") or {}
    _unknown(identify, IDENTIFY_KEYS, "identify.", err)
    if identify.get("idn"):
        try:
            re.compile(str(identify["idn"]))
        except re.error as e:
            err("identify.idn", "not a valid regex: %s" % e)
    variants = _variants(identify, err)
    idn_pattern = identify.get("idn")
    if idn_pattern and variants:   # its own reply or one of the others it fits, each written out in full
        idn_pattern = "|".join("(?:%s)" % p for p in [str(idn_pattern)] + [v["idn"] for v in variants])
    usb_ids = [str(u).lower() for u in identify.get("usb") or []]
    requires = data.get("requires") or []
    if not isinstance(requires, list) or not all(isinstance(r, str) and not not_a_package(r.strip())
                                                  for r in requires):
        err("requires", "a list of the maker's Python packages, as pip names them (qick, Pyro4, zhinst-core)")
        requires = []
    for u in usb_ids:
        if not re.match(r"^[0-9a-f]{4}:[0-9a-f]{4}$", u):
            err("identify.usb", "%r is not VID:PID in hex" % u)
    connection: Dict[str, Any] = {}
    for key, value in (data.get("connection") or {}).items():
        kind = CONNECTION_KEYS.get(key)
        if kind is None:
            err("connection." + str(key), "unknown setting (known: %s)" % ", ".join(sorted(CONNECTION_KEYS)))
        elif kind is bool and not isinstance(value, bool):
            err("connection." + key, "must be true or false")
        elif kind in (int, float) and not _is_number(value):
            err("connection." + key, "must be a number")
        else:
            connection[key] = kind(value)
    # serial framing is checked here, not first when connecting: what a manual writes (N, 8N1) is taken as it means
    if "parity" in connection and parity_name(connection["parity"]) is None:
        err("connection.parity", "none, odd, even, mark or space (or the manual's letter: N, O, E, M, S)")
    if "framing" in connection and not FRAMING.match(connection["framing"]):
        err("connection.framing", "data bits, parity and stop bits, as the manual writes them: 8N1, 7O1, 8E2")
    if connection.get("data_bits") not in (None, 5, 6, 7, 8):
        err("connection.data_bits", "5, 6, 7 or 8")
    if connection.get("stop_bits") not in (None, 1.0, 1.5, 2.0):
        err("connection.stop_bits", "1, 1.5 or 2")
    if connection.get("greeting_lines") is not None and not 0 <= connection["greeting_lines"] <= 20:
        err("connection.greeting_lines", "how many lines the instrument sends when a connection opens (0 to 20)")
    if "error_reply" in connection:
        try:
            re.compile(connection["error_reply"])
        except re.error as e:
            err("connection.error_reply", "not a valid regex: %s" % e)
        if not connection["error_reply"].strip():   # an empty one would match every reply
            err("connection.error_reply", "a regex for the replies that are the instrument's errors; leave it out for "
                                          "SCPI_ERR")
    connection = serial_settings(connection)
    on_connect = [as_sent(c) for c in data.get("on_connect") or []]
    from .scpi import split_compound
    for c in on_connect:  # connecting leaves the instrument as it is: it may only set up the connection itself
        # never a reset, a recalled setup or a blocked command: sent at every connection, outside the gate (one card
        # reset its source and switched its function and terminals each time it connected)
        for part in split_compound(re.sub(r"\{[A-Za-z_][A-Za-z0-9_]*\}", "0", c)) or [c]:
            if re.match(r"^\s*(\*RST|\*RCL|\*TST|\*CAL|:?SYST(EM)?:PRES(ET)?|:?SYST(EM)?:REC(ALL)?)\b", part, re.I) or \
                    any(t.match(part) is not None for t in reset):
                err("on_connect", "%r resets the instrument or recalls a setup; connecting leaves every setting as it "
                    "is" % c)
            elif any(t.match(part) is not None for t in blocked):
                err("on_connect", "%r is blocked on this card (raw.blocked)" % c)
            else:
                from .gate import RESTRICTED, _restricted
                kind = _restricted(part)
                if kind:
                    err("on_connect", "%r changes %s; connecting leaves every setting as it is" % (c, RESTRICTED[kind]))
        for spec in params.values():
            if spec.set_cmd is not None and spec.family().match(c) is not None:
                err("on_connect", "%r would set %s; connecting leaves every setting as it is (on_connect may only set "
                    "up the connection: listen mode, headers, a driver's wiring)" % (c, spec.name))
    manual_url = str(data.get("manual_url") or "").strip()
    if manual_url and not re.match(r"^https://[^\s/]+\.[^\s/]+/\S*$", manual_url):
        err("manual_url", "must be an https:// address of the maker's manual")
    _unknown(data.get("display"), DISPLAY_KEYS, "display.", err)
    headline = (data.get("display") or {}).get("headline")
    if headline is not None and (headline not in params or params[headline].get_cmd is None):
        err("display.headline", "%r is not a readable parameter" % headline)
    library = _library(data.get("library"), params, identify, err)
    actions = _actions(data.get("actions"), params, err)
    jsonrpc = _jsonrpc(data.get("jsonrpc"), params, identify, actions, err)
    if library and jsonrpc:
        err("jsonrpc", "a card speaks through its maker's library or JSON-RPC, not both")
    techniques: Dict[str, Any] = {}
    if data.get("techniques") is not None:
        from .techniques import parse as parse_techniques
        techniques = parse_techniques(data["techniques"], params, card_vars, actions, err)
        if (library or jsonrpc) and techniques:
            err("techniques", "a card with a library or JSON-RPC has no techniques yet (they are for text commands)")
        for tname, tech in techniques.items():   # never a reset (its drives could jump), never a blocked command
            for where, command in tech.commands():
                sent = re.sub(r"\{[A-Za-z_][A-Za-z0-9_]*\}", "0", command)
                if re.match(r"^\s*\*RST\b", sent, re.I) or any(t.match(sent) is not None for t in reset):
                    err("techniques.%s.%s" % (tname, where), "%r resets the instrument; a technique never does" % command)
                elif any(t.match(sent) is not None for t in blocked):
                    err("techniques.%s.%s" % (tname, where), "%r is blocked on this card (raw.blocked)" % command)
    for spec in params.values():   # a reading's arming commands only start the acquisition, never set anything
        for c in spec.get_before:
            for other in params.values():
                if other.set_cmd is not None and other.family().match(c) is not None:
                    err("parameters.%s.get" % spec.name, "%r would set %s; a reading's commands only arm, trigger and "
                                                          "wait" % (c, other.name))
    if library and on_connect:
        err("on_connect", "a card with a library connects with library.open")
    if jsonrpc and on_connect:
        err("on_connect", "a card with JSON-RPC connects with jsonrpc.open")

    if errors:
        raise CardError(source, errors)
    return Card(
        id=str(data["id"]), model=str(data["model"]), kind=str(data["kind"]), status=status,
        params=params, vendor=str(data.get("vendor", "")),
        idn_pattern=idn_pattern, idn_example=identify.get("example"), idn_own=identify.get("idn"),
        idn_variants=variants,
        error_query=error_query, no_error=no_error, safe_sequence=seq, health=health,
        reset=reset, blocked=blocked, twin=data.get("twin"), headline=headline,
        notes=[str(n) for n in data.get("notes") or []], manual=str(data.get("manual", "")), manual_url=manual_url,
        source=source, connection=connection, idn_query=as_sent(identify.get("query") or "*IDN?"), usb_ids=usb_ids,
        on_connect=on_connect, vars=card_vars, bound=chosen, data=original, library=library, jsonrpc=jsonrpc,
        actions=actions,
        requires=[r.strip() for r in requires], techniques=techniques,
    )


LIB_TYPES = ("int8", "uint8", "int16", "uint16", "int32", "int", "uint32", "int64", "uint64", "float", "double", "bool")
LIB_DENY = ("os", "sys", "subprocess", "shutil", "builtins", "importlib", "runpy", "ctypes", "socket", "pathlib",
            "pickle", "marshal", "multiprocessing", "code", "codeop", "webbrowser", "urllib", "http", "asyncio")
# a function, or one on a sub-object of the library's object (attocube's network instruments: sample.getTemperature)
NET_DENY = ("System", "Microsoft", "Windows", "Mono", "Python", "clr", "Internal", "MS", "Accessibility")
LIB_PATH = r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*"
LIB_CALL = re.compile(r"^\s*(SET|GET)\s+(" + LIB_PATH + r")(?![\w.])")
LIB_READS = re.compile(r"^(get|is|has|query|read|measure|fetch|status|current|actual)", re.I)   # names that only read
LIB_ACTS = re.compile(r"^(toggle|start|stop|go|sweep|move|set|apply|run|reset|calibrat|upload|download|delete|"
                      r"write|save|store|shutdown|home|zero|exchange|pump)", re.I)
# names of functions that record for a while, then return what they got: a reading whose card says it acquires may
# call one (a lab's acquireHistogram(gate) records a time tagger's histogram for the gate; field report 2026-11-17)
LIB_ACQUIRES = re.compile(r"^(acquire|record|capture|take|run|count|integrate|accumulate|average|snap|grab|collect|"
                          r"poll)", re.I)
# names that set or change something: never called by a reading, not even one that acquires
LIB_CHANGES = re.compile(r"^(toggle|start|stop|go|sweep|move|set|apply|reset|calibrat|upload|download|delete|write|"
                         r"save|store|shutdown|home|zero|exchange|pump|clear|erase|enable|disable|fire|load|init)",
                         re.I)
# words that do so wherever they are in the name of the function a reading that acquires calls, after a verb as wide
# as run or take: runCalibration calibrates
LIB_CHANGING_WORDS = ("apply", "toggle", "reset", "calibrate", "calibration", "upload", "download", "delete", "erase",
                      "move", "home", "homing", "shutdown")


def _lib_reading(name: str, acquires: bool) -> Optional[str]:
    """Why a reading may not call a library's function (name: the last part of its path), or None when it may: one
    whose name only reads (getTemperature); with acquires: true on the reading, also one that records for a while and
    returns what it got (acquireHistogram); never one whose name sets or changes something, whatever the card says."""
    words = [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)]
    changing = [w for w in words[1:] if w in LIB_CHANGING_WORDS] if acquires else []
    starts = LIB_CHANGES.match(name)
    if starts or changing:
        return ("does not look like a function that only reads: its name sets or changes something (%s), and no "
                "reading calls such a function, not even one that acquires"
                % (starts.group(1).lower() + "..." if starts else changing[0]))
    if acquires:
        return None if LIB_READS.match(name) or LIB_ACQUIRES.match(name) else (
            "does not look like a function that reads or acquires (get..., is..., acquire..., record..., capture..., "
            "take..., run...)")
    if LIB_READS.match(name) and not LIB_ACTS.match(name):
        return None
    return ("does not look like a function that only reads (get..., is..., query...); a reading must never start "
            "anything. A function that records for a while and returns what it got (acquireHistogram 1) is a reading "
            "that acquires: say so with acquires: true and wait: the seconds it may take")


def _library(lib: Any, params: Dict[str, ParamSpec], identify: Dict[str, Any],
             err: Callable[[str, str], None]) -> Dict[str, Any]:
    """The maker's library and how to call it; see library.py. Checked so that only the maker's own functions,
    named here, can be called, and readings call only functions that read (or, for a reading that acquires, that
    record and return what they got: _lib_reading)."""
    if lib is None:
        return {}
    if not isinstance(lib, dict):
        err("library", "must be a mapping")
        return {}
    name = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
    path_name = re.compile("^" + LIB_PATH + "$")
    out = dict(lib)
    if len([k for k in ("module", "dll", "assembly", "com") if lib.get(k)]) != 1:
        err("library", "name one of module (a Python module), dll (a DLL file), assembly (a .NET assembly, with its "
                       "type) or com (a COM object's ProgID)")
    if lib.get("assembly"):
        files = lib["assembly"] if isinstance(lib["assembly"], list) else [lib["assembly"]]
        if not all(isinstance(f, str) and re.match(r"^[A-Za-z0-9_.+-]+\.dll$", f, re.I) for f in files):
            err("library.assembly", "the .NET assembly's file name (or a list of them) in the folder the address names")
        typ = str(lib.get("type") or "")
        if not path_name.match(typ) or typ.count(".") < 1 or typ.split(".")[0] in NET_DENY:
            err("library.type", "the full name of the maker's .NET class, e.g. "
                                "Thorlabs.MotionControl.KCube.DCServoCLI.KCubeDCServo")
    if lib.get("com") is not None and not re.match(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+){1,3}$", str(lib["com"])):
        err("library.com", "the COM object's ProgID, as the maker's documentation gives it (Vendor.Object)")
    create = lib.get("create")
    if create is not None and not isinstance(create, bool) and not name.match(str(create)):
        err("library.create", "true to make the object, or the name of the factory method that makes it")
    properties = lib.get("properties") or []
    if not isinstance(properties, list) or not all(isinstance(p, str) and path_name.match(p) for p in properties):
        err("library.properties", "a list of the properties the card reads or sets without calling (Position)")
        properties = []
    if lib.get("module"):
        mod = str(lib["module"])
        if not all(name.match(p) for p in mod.split(".")) or mod.split(".")[0] in LIB_DENY:
            err("library.module", "%r is not a maker's module" % mod)
        if lib.get("object") is not None and not name.match(str(lib["object"])):
            err("library.object", "must be a name: the class or object the functions hang on (functions on its "
                                  "sub-objects are called by their path, GET sample.getTemperature)")
        create_args = lib.get("create_args")
        if create_args is not None and (not isinstance(create_args, list) or not all(
                isinstance(a, (str, int, float)) and not isinstance(a, bool) for a in create_args)):
            err("library.create_args", "a list of the arguments the examples create the object with ({address} for "
                                       "what the lab's address names)")
    functions: Dict[str, Any] = {}
    if lib.get("dll"):
        dll = str(lib["dll"])
        if not re.match(r"^[A-Za-z0-9_.+-]+\.(dll|so|dylib)$", dll, re.I):
            err("library.dll", "a DLL file name in the folder the address names, e.g. attoDRYLib.dll")
        if lib.get("convention", "cdecl") not in ("cdecl", "stdcall"):
            err("library.convention", "cdecl or stdcall")
        if lib.get("returns", "error") not in ("error", "none") + LIB_TYPES:
            err("library.returns", "error (an error code, 0 when fine), none, or a number type")
        if not re.match(r"^[A-Za-z0-9_]*$", str(lib.get("prefix") or "")):
            err("library.prefix", "letters, digits and _ only")
        functions = lib.get("functions") or {}
        if not isinstance(functions, dict) or not functions:
            err("library.functions", "list each function the card calls, with its C arguments and output")
            functions = {}
        for fn, sig in functions.items():
            path = "library.functions.%s" % fn
            if not name.match(str(fn)):
                err(path, "not a function name")
            sig = sig or {}
            if not isinstance(sig, dict):
                err(path, "a mapping with args, out and ret")
                continue
            for a in sig.get("args") or []:
                if a not in LIB_TYPES + ("str",):
                    err(path + ".args", "%r is not one of %s, str" % (a, ", ".join(LIB_TYPES)))
            if sig.get("out") is not None and sig["out"] not in LIB_TYPES + ("str",):
                err(path + ".out", "%r is not one of %s, str" % (sig["out"], ", ".join(LIB_TYPES)))
            if sig.get("ret") is not None and sig["ret"] not in ("error", "none") + LIB_TYPES:
                err(path + ".ret", "error, none, or a number type")
    known = set(functions) if lib.get("dll") else None

    def check_call(path: str, text: Any) -> None:
        parts = [p for p in re.split(r"[\s,]+", str(text).strip()) if p]
        if not parts or not path_name.match(parts[0]):
            err(path, "%r is not a function and its arguments" % text)
        elif parts[0] != "wait" and known is not None and parts[0] not in known:
            err(path, "%s is not under library.functions" % parts[0])
        elif parts[0] == "wait" and (len(parts) != 2 or not re.match(r"^[0-9.]+$", parts[1])):
            err(path, "wait takes seconds, e.g. wait 10")

    for key in ("setup", "open", "close"):
        for i, step in enumerate(lib.get(key) or []):
            check_call("library.%s[%d]" % (key, i), step)
    toggles = lib.get("toggles") or {}
    if not isinstance(toggles, dict):
        err("library.toggles", "a mapping of name: {toggle, state}")
        toggles = {}
    for t, spec in toggles.items():
        if not isinstance(spec, dict) or not spec.get("toggle") or not spec.get("state"):
            err("library.toggles.%s" % t, "needs toggle (the function that flips it) and state (the one that reads it)")
            continue
        for key in ("toggle", "state"):
            check_call("library.toggles.%s.%s" % (t, key), spec[key])
        if not LIB_READS.match(str(spec["state"]).rsplit(".", 1)[-1]):
            err("library.toggles.%s.state" % t, "%s does not look like a function that only reads" % spec["state"])
    for p in params.values():
        for tmpl, verb in ((p.set_cmd, "SET"), (p.get_cmd, "GET")):
            if tmpl is None:
                continue
            m = LIB_CALL.match(tmpl.text)
            path = "parameters.%s.%s" % (p.name, verb.lower())
            if not m or m.group(1).upper() != verb:
                err(path, "with a library, write %s <function> [arguments]" % verb)
                continue
            fn = m.group(2)
            if fn in toggles:
                continue
            assigns = tmpl.text[m.end():].strip().startswith("=")
            if fn in properties:   # read without calling; set as Name= {value}
                if verb == "SET" and not assigns:
                    err(path, "%s is a property: SET %s= {value}" % (fn, fn))
                continue
            if assigns:
                err(path, "only a property under library.properties is set with =")
                continue
            if known is not None and fn not in known:
                err(path, "%s is not under library.functions" % fn)
            last = fn.rsplit(".", 1)[-1]   # sample.getTemperature reads as getTemperature
            why = _lib_reading(last, p.acquires) if verb == "GET" else None
            if why:
                err(path, "%s %s" % (fn, why))
        if p.get_before:   # a text card's arm, trigger, then fetch: a library's reading is one call, which does it all
            err("parameters.%s.get" % p.name, "with a library, a reading calls one function: GET <function> "
                "[arguments]; one that records first and then returns what it got is acquires: true")
    query = str(identify.get("query") or "")
    if query and query != "*IDN?":
        m = LIB_CALL.match(query)
        if not m or m.group(1).upper() != "GET" or not LIB_READS.match(m.group(2).rsplit(".", 1)[-1]):
            err("identify.query", "with a library, GET <a function that reads the model or serial number>")
    out["toggles"] = toggles
    return out


RPC_METHOD = r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*"
RPC_CALL = re.compile(r"^\s*(SET|GET)\s+(" + RPC_METHOD + r")(?![\w.])", re.I)
RPC_RESERVED = ("jsonrpc", "method", "params", "id")


def _rpc_reads(method: str) -> bool:
    """A method whose name only reads (getTemperature, isCryostatSane): what a reading or the identity may call."""
    last = method.rsplit(".", 1)[-1]
    return bool(LIB_READS.match(last)) and not LIB_ACTS.match(last)


def _jsonrpc(spec: Any, params: Dict[str, ParamSpec], identify: Dict[str, Any], actions: Dict[str, "Action"],
             err: Callable[[str, str], None]) -> Dict[str, Any]:
    """How the instrument speaks JSON-RPC; see jsonrpc.py. Checked so that readings and the identity call only
    methods whose names read, and every command is GET or SET <method> [arguments]."""
    if spec is None:
        return {}
    if not isinstance(spec, dict) or not spec:
        err("jsonrpc", "a mapping: port, fields, errors, identity, switches")
        return {}
    method = re.compile("^" + RPC_METHOD + "$")
    out = dict(spec)
    port = spec.get("port")
    if port is not None and (isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536):
        err("jsonrpc.port", "the TCP port it listens on, when the address names none (attocube: 9090)")
    if spec.get("transport", "tcp") not in ("tcp", "http"):
        err("jsonrpc.transport", "tcp (a JSON request per line over a TCP connection) or http (each one POSTed)")
    if spec.get("path") is not None and not re.match(r"^/\S*$", str(spec["path"])):
        err("jsonrpc.path", "the path requests are POSTed to, with transport: http (e.g. /jsonrpc)")
    fields = spec.get("fields") or {}
    if not isinstance(fields, dict) or any(k in RPC_RESERVED or not isinstance(v, (str, int, float, bool))
                                           for k, v in fields.items()):
        err("jsonrpc.fields", "what every request carries besides jsonrpc, method, params and id, e.g. {api: 2}")
    errors = spec.get("errors", "first")
    if errors not in ("first", "none") and (isinstance(errors, bool) or not isinstance(errors, int)):
        err("jsonrpc.errors", "where the instrument's own error number is in an answer's list: first, none, or its "
                              "position (0 means fine)")
    errors_at = spec.get("errors_at") or {}
    if not isinstance(errors_at, dict) or not all(method.match(str(k)) and isinstance(v, int)
                                                  and not isinstance(v, bool) for k, v in errors_at.items()):
        err("jsonrpc.errors_at", "methods whose error number is elsewhere in the answer: {<method>: <position>}")
    identity = spec.get("identity") or []
    if not isinstance(identity, list) or not all(isinstance(m, str) and method.match(m) and _rpc_reads(m)
                                                 for m in identity):
        err("jsonrpc.identity", "the methods that read who it is (getDeviceType, getSerialNumber...), in order")
    switches = spec.get("switches") or {}
    if not isinstance(switches, dict):
        err("jsonrpc.switches", "a mapping of name: {on: <method>, off: <method>}")
        switches = {}
    switches = dict(switches)
    for name, sw in list(switches.items()):
        if isinstance(sw, dict):   # YAML reads a bare on: and off: as true and false
            sw = switches[name] = {("on" if k is True else "off" if k is False else k): v for k, v in sw.items()}
        if not method.match(str(name)) or not isinstance(sw, dict) or not all(
                isinstance(sw.get(k), str) and method.match(sw[k]) for k in ("on", "off")):
            err("jsonrpc.switches.%s" % name, "needs on and off: the methods that switch it on and off")
    for key in ("open", "close"):
        steps = spec.get(key) or []
        if not isinstance(steps, list) or not all(isinstance(s, str) and re.match("^" + RPC_METHOD + r"(\s|$)",
                                                                                  s.strip()) for s in steps):
            err("jsonrpc." + key, "a list of calls: <method> [arguments]")
    words = spec.get("error_text")
    if words is not None:   # asked only what an error number means: a method that turns it into words, or reads
        name = re.match("^(" + RPC_METHOD + r")(\s|$)", str(words).strip()) if isinstance(words, str) else None
        last = name.group(1).rsplit(".", 1)[-1] if name else ""
        if not name or not (re.match(r"^errorNumberTo[A-Z]\w*$", last) or _rpc_reads(name.group(1))):
            err("jsonrpc.error_text", "the call that says what an error number means, the number going last: "
                                      "<method> [arguments] (attocube: com.attocube.system.errorNumberToString 0)")
    for p in params.values():
        for tmpl, verb in ((p.set_cmd, "SET"), (p.get_cmd, "GET")):
            if tmpl is None:
                continue
            m = RPC_CALL.match(tmpl.text)
            path = "parameters.%s.%s" % (p.name, verb.lower())
            if not m or m.group(1).upper() != verb:
                err(path, "with JSON-RPC, write %s <method> [arguments]%s"
                    % (verb, " {value}" if verb == "SET" else ""))
            elif verb == "GET" and not _rpc_reads(m.group(2)):
                err(path, "%s does not look like a method that only reads (get..., is..., has...); a reading must "
                          "never start anything" % m.group(2))
    for a in actions.values():
        for c in a.send:
            m = RPC_CALL.match(c)
            if not m or m.group(1).upper() != "SET":
                err("actions.%s.send" % a.name, "with JSON-RPC, SET <method> [arguments]")
    query = str(identify.get("query") or "")
    if query and query != "*IDN?":
        m = RPC_CALL.match(query)
        if not m or m.group(1).upper() != "GET" or not _rpc_reads(m.group(2)):
            err("identify.query", "with JSON-RPC, GET <a method that reads the model>; or list them under "
                                  "jsonrpc.identity")
    out["switches"] = switches
    return out


def _variants(identify: Dict[str, Any], err: Callable[[str, str], None]) -> List[Dict[str, str]]:
    """identify.also: other identity replies the card fits, each a regex of its own (never the card's own made looser),
    with what answers so (is) and, optionally, a query that confirms it: {idn, is, example, check: {query, expect}}."""
    out: List[Dict[str, str]] = []
    raw = identify.get("also") or []
    if not isinstance(raw, list):
        err("identify.also", "a list of {idn, is, check}")
        return out
    for k, v in enumerate(raw):
        path = "identify.also[%d]" % k
        if not isinstance(v, dict) or not v.get("idn") or not v.get("is"):
            err(path, "another identity reply this card fits: {idn: <its regex>, is: <what answers so, in words>}")
            continue
        try:
            re.compile(str(v["idn"]))
        except re.error as e:
            err(path + ".idn", "not a valid regex: %s" % e)
            continue
        check = v.get("check") or {}
        if check and not (isinstance(check, dict) and check.get("query") and check.get("expect")):
            err(path + ".check", "{query, expect}: a query whose reply confirms it")
            check = {}
        out.append({"idn": str(v["idn"]), "is": str(v["is"]), "example": str(v.get("example") or ""),
                    "query": as_sent(str(check["query"])) if check else "", "expect": str(check.get("expect") or "")})
    return out


def _actions(raw: Any, params: Dict[str, ParamSpec], err: Callable[[str, str], None]) -> Dict[str, Action]:
    """actions: {trigger: {send: "*TRG", label: ...}, fire: {send: ":BURS:FIRE", drives: true}}."""
    out: Dict[str, Action] = {}
    if raw is None:
        return out
    if not isinstance(raw, dict):
        err("actions", "a mapping of name: {send, label, drives}")
        return out
    for name, spec in raw.items():
        path = "actions.%s" % name
        spec = {"send": spec} if isinstance(spec, (str, list)) else spec
        if not re.match(r"^[a-z][a-z0-9_]{0,30}$", str(name)) or not isinstance(spec, dict):
            err(path, "a lower-case name, with send: the command (or commands) as the manual gives them")
            continue
        _unknown(spec, ACTION_KEYS, path + ".", err)
        send = spec.get("send")
        send = [send] if isinstance(send, str) else send
        if not send or not all(isinstance(c, str) and c.strip() and "{" not in c for c in send):
            err(path + ".send", "the command, or a list of commands, with no {value}")
            continue
        for c in send:
            for p in params.values():
                if p.set_cmd is not None and p.family().match(c) is not None:
                    err(path + ".send", "%r would set %s: set it as the parameter, with its limits" % (c, p.name))
        drives, when = spec.get("drives"), None
        if isinstance(drives, str) and drives in params and params[drives].type == "bool":
            drives, when = True, drives   # only while that switch is on
        elif drives is not None and not isinstance(drives, bool):
            err(path + ".drives", "true when it drives the sample (fires a burst, a pulse, a shutter), or the on/off "
                                  "parameter while which it does (output)")
        out[str(name)] = Action(str(name), [as_sent(c) for c in send], str(spec.get("label") or name),
                                bool(drives), when)
    return out


def load_card(path: Any) -> Card:
    path = Path(path)
    with open(path, encoding="utf-8") as f:
        return parse_card(load_yaml(f), str(path))


class CardRegistry:
    """All cards a lab can use: community cards plus the lab's own."""

    def __init__(self) -> None:
        self._cards: Dict[str, Card] = {}

    def add(self, card: Card) -> None:
        if card.id in self._cards:
            raise CardError(card.source, ["duplicate card id %r" % card.id])
        self._cards[card.id] = card

    def load_dir(self, directory: Any) -> None:
        for path in sorted(Path(directory).rglob("*.yaml")):
            self.add(load_card(path))

    def put(self, card: Card) -> None:
        """Add or replace (the user's own cards change while Kelvin runs)."""
        self._cards[card.id] = card

    def remove(self, card_id: str) -> None:
        self._cards.pop(card_id, None)

    def __contains__(self, card_id: object) -> bool:
        return card_id in self._cards

    def get(self, card_id: str) -> Card:
        try:
            return self._cards[card_id]
        except KeyError:
            raise KeyError("no card %r (known: %s)" % (card_id, ", ".join(sorted(self._cards))))

    def __iter__(self):
        return iter(list(self._cards.values()))   # a snapshot: cards may be added while a scan goes through them
