"""What an instrument is, before Kelvin has a card for it: what a network address answers, what is plugged into this
computer (USB devices, serial ports and network adapters, also those no driver claims), which makers' programs and
drivers are installed, and where their files are.

Everything here only looks. On the network it reads what a port says by itself, asks *IDN? on the ports instruments
use for SCPI (as a ZeroMQ request where a port greets as ZeroMQ does), and loads a web page's title; it looks only at
addresses on local networks, never the internet. A link-local network (169.254.x.x), too wide to sweep, it doesn't
sweep: it reads this computer's neighbour table there and sends GigE Vision's discovery broadcast, which cameras answer
with who they are. On a serial port it listens first, then asks only an identity query, at the speeds and framings
instruments use."""
from __future__ import annotations

import concurrent.futures
import html
import ipaddress
import json
import os
import re
import socket
import ssl
import struct
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

WIN = sys.platform.startswith("win")

# (port, how to ask, what usually answers there)
PORTS: List[Tuple[int, str, str]] = [
    (22, "banner", "SSH: a computer running Linux (a board such as PYNQ or Red Pitaya, or a controller's PC)"),
    (23, "banner", "Telnet: a command line"),
    (80, "http", "web page"),
    (111, "open", "VXI-11 (SCPI over the network): TCPIP0::{host}::inst0::INSTR"),
    (443, "https", "web page"),
    (502, "open", "Modbus TCP (compressors, temperature controllers, chillers, gauges): modbus://{host}?unit=1, "
                  "with a card from its register map"),
    (1234, "open", "Prologix GPIB-ETHERNET: GPIB instruments behind it, each at its own GPIB address"),
    (1998, "banner", "Toptica DLC pro command line"),
    (4001, "open", "a serial device server (Moxa NPort): an RS-232 instrument behind it, TCPIP0::{host}::4001::SOCKET "
                   "(its speed and framing are set on the server)"),
    (4880, "open", "HiSLIP (SCPI over the network): TCPIP0::{host}::hislip0::INSTR"),
    (5000, "open", "Red Pitaya's SCPI server, or a MultiPyVu server set to port 5000 (qd://{host}:5000)"),
    (5024, "banner", "SCPI over Telnet"),
    (5025, "idn", "SCPI over a socket: TCPIP0::{host}::5025::SOCKET"),
    (5555, "idn", "SCPI over a socket: TCPIP0::{host}::5555::SOCKET"),
    (7020, "idn", "Oxford Instruments Mercury: TCPIP0::{host}::7020::SOCKET"),
    (7230, "banner", "attocube ANC300 (anc300://{host})"),
    (7777, "idn", "Lake Shore: TCPIP0::{host}::7777::SOCKET"),
    (8000, "http", "web service"),
    (8004, "open", "Zurich Instruments LabOne data server (zhinst://<device id>?host={host})"),
    (8080, "http", "web service"),
    (8888, "http", "a Pyro4 name server, as QICK boards run (qick://{host}:8888/<proxy name>), or Jupyter"),
    (9090, "jsonrpc", "attocube's JSON-RPC interface (an attoDRY's eNSPIRE controller, AMC, IDS): "
                      "jsonrpc://{host}:9090; or Jupyter (PYNQ boards)"),
    (10001, "open", "a serial device server (Lantronix): an RS-232 instrument behind it, "
                    "TCPIP0::{host}::10001::SOCKET (its speed and framing are set on the server)"),
    (27183, "open", "Quantum Design's MultiPyVu server, next to MultiVu (qd://{host})"),
]
SOCKET_PORTS = {5025, 5555, 7020, 7777}
# what a sweep of a whole network knocks on: ports only instruments and their gateways open, not the web, SSH or
# Jupyter, which any computer may have (inspect_address looks at those on one address); 9090 too, where attocube's
# controllers answer (a Jupyter there says it is a web server)
SWEEP_PORTS = (111, 502, 1234, 1998, 4001, 4880, 5024, 5025, 5555, 7020, 7230, 7777, 8004, 9090, 10001)
MAX_SWEEP = 1024     # addresses one sweep looks at, at most (a /22)
MAX_IDENTIFIED = 32  # hosts that answered whose identity a sweep asks for

# USB vendor IDs of instrument makers, and of the chips instruments are built around
USB_VENDORS = {
    0x0403: "FTDI USB-serial chip (in many instruments)", 0x10C4: "Silicon Labs USB-serial chip",
    0x067B: "Prolific USB-serial chip", 0x1A86: "WCH USB-serial chip", 0x0483: "STMicroelectronics",
    0x04D8: "Microchip", 0x04B4: "Cypress", 0x2341: "Arduino", 0x1209: "open hardware (pid.codes)",
    0x0957: "Keysight (Agilent)", 0x2A8D: "Keysight", 0x05E6: "Keithley", 0x0699: "Tektronix", 0x1313: "Thorlabs",
    0x0AAD: "Rohde & Schwarz", 0x1AB1: "Rigol", 0x3923: "National Instruments", 0x1FB9: "Lake Shore",
    0x0B21: "Yokogawa", 0xF4EC: "Siglent", 0x2184: "GW Instek", 0x0CE9: "Pico Technology", 0x2457: "Ocean Insight",
    0x151F: "Opal Kelly (Swabian Time Tagger)", 0x0456: "Analog Devices", 0x2676: "Basler", 0x1E10: "FLIR",
    0x1409: "IDS Imaging", 0x199E: "The Imaging Source", 0x0525: "Linux USB gadget", 0x1D6B: "Linux USB gadget",
}
USB_PRODUCTS = {
    (0x0403, 0xFAF0): "Thorlabs APT / Kinesis motion controller",
    (0x0525, 0xA4A2): "a board running Linux, as a USB network (PYNQ and RFSoC boards, BeagleBone): it is at an "
                      "address on the network adapter it makes",
}
HUBS = ("usbhub", "usbhub3", "usbccgp_hub")
# drivers Windows gives keyboards, mice, Bluetooth, webcams and sound: such a device is listed briefly
ORDINARY = {"usbccgp", "hidusb", "kbdhid", "mouhid", "bthusb", "usbvideo", "usbaudio", "usbaudio2", "wudfrd",
            "winusb", "usbstor", "uaspstor"}
ORDINARY_NAMES = ("keyboard", "mouse", "receiver", "bluetooth", "camera", "webcam", "fingerprint", "touchpad",
                  "headset", "audio", "card reader", "mass storage", "flash", "hub")
MAKER_WORDS = (
    "visa", "ni-", "national instruments", "labview", "keysight", "agilent", "tektronix", "rohde", "zurich",
    "labone", "attocube", "daisy", "thorlabs", "kinesis", "princeton", "teledyne", "lightfield", "picam", "andor",
    "solis", "oxford instruments", "lake shore", "lakeshore", "quantum design", "multivu", "swabian", "time tagger",
    "spincore", "ocean", "newport", "coherent", "toptica", "basler", "pylon", "hamamatsu", "picoquant", "pico technology",
    "picoscope", "stanford research", "keithley", "rigol", "siglent", "anritsu", "bluefors", "physik instrumente",
    "smaract", "standa", "zaber", "pfeiffer", "edwards", "leybold", "cryomech", "montana instruments", "janis",
    "ftdi", "silicon labs", "cp210", "prolific", "opal kelly", "spectrum instrumentation", "alazar", "gage",
    "xilinx", "amd vivado", "pynq", "python", "anaconda", "matlab", "qcodes", "hightech", "lumencor", "nkt",
    "santec", "exfo", "yokogawa", "ametek", "signal recovery", "femto", "menlo", "highfinesse", "wavemeter", "bristol",
    "photon", "spectro", "cryo", "instrument",
)
FILE_KINDS = {".py": 0, ".dll": 1, ".h": 2, ".pdf": 3, ".m": 4, ".ipynb": 4, ".vi": 5, ".lib": 6, ".so": 1,
              ".dylib": 1, ".whl": 0, ".zip": 6, ".exe": 7}


# ------------------------------------------------------------------ a network address

def host_of(address: str) -> Tuple[str, Optional[int]]:
    """The host (and port, if one is named) in what a person or a scan gives: 192.168.1.20, 192.168.1.20:5025,
    TCPIP0::192.168.1.20::5025::SOCKET, http://host/..., qick://host:8888/name."""
    a = address.strip()
    if "::" in a:
        parts = a.split("::")
        port = next((int(p) for p in parts[2:3] if p.isdigit()), None)
        return parts[1] if len(parts) > 1 else "", port
    if "://" in a:
        u = urllib.parse.urlparse(a)
        try:
            return u.hostname or "", u.port
        except ValueError:
            return u.hostname or "", None
    m = re.match(r"^\[?([^\]]+?)\]?(?::(\d+))?$", a) if a.count(":") <= 1 or a.startswith("[") else None
    if m:
        return m.group(1), int(m.group(2)) if m.group(2) else None
    return a, None


def local_ip(host: str) -> str:
    """The address of a host on a local network; raises ValueError for one on the internet."""
    try:
        ip = socket.getaddrinfo(host, None, socket.AF_INET)[0][4][0]
    except (OSError, IndexError, UnicodeError) as e:
        raise ValueError("%s is not an address Kelvin can find (%s)" % (host, e))
    if ipaddress.ip_address(ip).is_global:
        raise ValueError("%s (%s) is on the internet: Kelvin looks only at addresses on local networks, where "
                         "instruments are" % (host, ip))
    return ip


def _clean(data: bytes, limit: int = 160) -> str:
    text = data.decode("utf-8", "replace")
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _read(sock: socket.socket, seconds: float, limit: int = 65536, until: Optional[bytes] = None) -> bytes:
    data, end = b"", time.monotonic() + seconds
    while len(data) < limit:
        left = end - time.monotonic()
        if left <= 0:
            break
        sock.settimeout(left)
        try:
            chunk = sock.recv(4096)
        except (socket.timeout, OSError):
            break
        if not chunk:
            break
        data += chunk
        if until is not None and until in data:
            break
    return data


def _http(sock: socket.socket, host: str, path: str, seconds: float) -> Dict[str, str]:
    sock.sendall(("GET %s HTTP/1.0\r\nHost: %s\r\nUser-Agent: Kelvin (lab assistant)\r\nAccept: text/html, */*\r\n"
                  "Connection: close\r\n\r\n" % (path, host)).encode("ascii"))
    return _web_answer(_read(sock, seconds))


def _web_answer(data: bytes) -> Dict[str, str]:
    """What a web server's answer says: its status, server, where it sends one, its page's title."""
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1", "replace").split("\r\n")
    if not lines or not lines[0].startswith("HTTP/"):
        return {"raw": _clean(data)} if data else {}
    out = {"status": lines[0].split(" ", 1)[-1][:40]}
    for ln in lines[1:]:
        k, _, v = ln.partition(":")
        if k.strip().lower() in ("server", "location"):
            out[k.strip().lower()] = v.strip()[:120]
    m = re.search(rb"<title[^>]*>(.*?)</title>", body, re.S | re.I)
    if m:
        out["title"] = html.unescape(_clean(m.group(1), 120))
    out["body"] = body[:4000].decode("utf-8", "replace")
    return out


Connect = Callable[[str, int, float], socket.socket]


def _connect(ip: str, port: int, seconds: float) -> socket.socket:
    return socket.create_connection((ip, port), timeout=seconds)


def probe_port(ip: str, port: int, how: str, seconds: float = 0.8, connect: Optional[Connect] = None) -> Optional[Dict[str, Any]]:
    """What one port says, or None when it is closed or silent to a connection."""
    try:
        sock = (connect or _connect)(ip, port, seconds)
    except OSError:
        return None
    out: Dict[str, Any] = {"port": port}
    try:
        if how == "https":
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE   # an instrument's own certificate: only its page title is read
            try:
                sock = ctx.wrap_socket(sock, server_hostname=None)
            except (ssl.SSLError, OSError):
                return out
        if how in ("http", "https"):
            out.update(_http(sock, ip, "/", seconds + 1.0))
        elif how == "banner":
            said = _read(sock, seconds, 4096)
            if said:
                out["banner"] = _clean(said)
        elif how == "idn":
            said = _zmtp_whole(sock, _read(sock, 0.3, 4096))   # some greet first; ZeroMQ greets as soon as it can
            if zmtp_signature(said):   # asked as a ZeroMQ request instead, never sent SCPI's text it can't read
                out["zmq"] = zmtp_ask(sock, "*IDN?", seconds + 0.7, said)
                return out
            if said:
                out["banner"] = _clean(said)
            sock.sendall(b"*IDN?\n")
            reply = _read(sock, seconds + 0.7, 4096, until=b"\n")
            if reply:
                out["idn"] = _clean(reply, 200)
        elif how == "jsonrpc":   # attocube's JSON-RPC asked who it is; a web server here (Jupyter) read as one
            out.update(rpc_answer(_ask_rpc(sock, seconds + 0.7)))
        elif how == "any":   # a port the person named: what it says by itself, else its answer to *IDN?
            said = _zmtp_whole(sock, _read(sock, seconds, 4096))
            if zmtp_signature(said):
                out["zmq"] = zmtp_ask(sock, "*IDN?", seconds + 0.7, said)
                return out
            if said:
                out["banner"] = _clean(said)
            else:
                sock.sendall(b"*IDN?\n")
                reply = _read(sock, seconds + 0.7, 4096, until=b"\n")
                if reply.startswith(b"HTTP/"):
                    out["web"] = True
                elif reply:
                    out["idn"] = _clean(reply, 200)
    except OSError:
        pass
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return out


# what attocube's eNSPIRE controller says who it is to (an AMC or an IDS has no such method: attocube's all the same)
RPC_ASK = {"jsonrpc": "2.0", "method": "com.attocube.cryostat.interface.system.getDeviceType", "params": [], "id": 1,
           "api": 2}


def _ask_rpc(sock: socket.socket, seconds: float) -> bytes:
    sock.sendall((json.dumps(RPC_ASK) + "\n").encode("ascii"))
    return _read(sock, seconds, 65536, until=b"\n")


def rpc_answer(data: bytes) -> Dict[str, Any]:
    """What a port asked over attocube's JSON-RPC said: {jsonrpc: True, device: what the controller says it is}, or
    {jsonrpc: True, rpc_error: its error} for one without that method; a web server's answer as a web page's."""
    if data.startswith(b"HTTP/"):
        return _web_answer(data)
    line = data.split(b"\n", 1)[0].strip()
    try:
        reply = json.loads(line.decode("utf-8", "replace"))
    except ValueError:
        return {"banner": _clean(data)} if data else {}
    if not isinstance(reply, dict) or "jsonrpc" not in reply:
        return {"banner": _clean(data)}
    result, error = reply.get("result"), reply.get("error")
    if isinstance(result, list) and len(result) > 1 and result[0] == 0 and isinstance(result[1], str):
        return {"jsonrpc": True, "device": _clean(result[1].encode("utf-8"), 80)}
    said = error.get("message") if isinstance(error, dict) else error if error is not None else result
    return {"jsonrpc": True, "rpc_error": _clean(str(said).encode("utf-8"), 80)}


def rpc_identity(found: Dict[str, Any]) -> str:
    """The identity a card is matched to, for a JSON-RPC controller that said what it is ('' for one that didn't)."""
    return "attocube,%s" % found["device"] if found.get("device") else ""


# ------------------------------------------------------------------ ZeroMQ (ZMTP 3.0), spoken without pyzmq

# A ZeroMQ peer greets a connection at once with a signature: 0xFF, eight bytes of padding, 0x7F (libzmq's padding is
# its identity's length plus one, as ZMTP 1.0 read it). Then the version, the security mechanism and READY commands,
# then messages of frames. A field report's IDQ Time Controller answered port 5555 so, which Kelvin showed as one odd
# character, and its *IDN?, sent as SCPI's text, never came back (2026-11-15). Kelvin's look at a port (zmtp_ask) and
# its zmq:// connection to such an instrument (zeromq.py, field report 2026-11-17) both speak it through Zmtp.
ZMTP_SIGNATURE = b"\xff\x00\x00\x00\x00\x00\x00\x00\x01\x7f"
ZMTP_ASKS = ("REP", "ROUTER")   # the sockets that answer what a REQ socket asks
ZMTP_MOST = 65536               # the longest frame read: an identity is a line, not a block
ZMTP_FRAMES = 16                # the most frames read for one reply
ZMTP_READ = 1 << 20             # the most read at once: a long reply (a histogram, over zmq://) comes in large pieces


class ZmtpStop(Exception):
    """A ZeroMQ exchange that can't go on: the peer closed it, the time is up, or it sent what ZMTP doesn't. kind:
    "time" (nothing came in time), "closed" (the connection ended), "" (what the peer sent, or its refusal)."""

    def __init__(self, text: str, kind: str = ""):
        super().__init__(text)
        self.kind = kind


def zmtp_signature(data: bytes) -> bool:
    """Whether the first bytes a port sent are a ZeroMQ greeting's signature: 0xFF, eight bytes, 0x7F."""
    return len(data) >= 10 and data[0] == 0xFF and data[9] == 0x7F


def _zmtp_whole(sock: socket.socket, said: bytes) -> bytes:
    """What a port said by itself, with the rest of a ZeroMQ signature it began (0xFF, in a packet of its own) read."""
    if said[:1] == b"\xff" and len(said) < 10:
        said += _read(sock, 0.3, 10 - len(said))
    return said


def _zmtp_frame(flags: int, body: bytes) -> bytes:
    """One ZMTP frame: its flags (MORE 0x01, COMMAND 0x04), its size (one byte, or eight as LONG 0x02), its body."""
    if len(body) < 256:
        return bytes([flags, len(body)]) + body
    return bytes([flags | 0x02]) + struct.pack(">Q", len(body)) + body


def _zmtp_command(name: bytes, properties: List[Tuple[bytes, bytes]]) -> bytes:
    """A ZMTP command frame: its name, then each property as its name and its value (READY's Socket-Type)."""
    body = bytes([len(name)]) + name + b"".join(bytes([len(k)]) + k + struct.pack(">I", len(v)) + v
                                                for k, v in properties)
    return _zmtp_frame(0x04, body)


def _zmtp_parts(body: bytes) -> Tuple[bytes, bytes]:
    """A command's name and what follows it."""
    if not body or len(body) < 1 + body[0]:
        raise ZmtpStop("it sent a command ZMTP doesn't have")
    return body[1:1 + body[0]], body[1 + body[0]:]


def _zmtp_properties(data: bytes) -> Dict[str, str]:
    """A READY command's properties (Socket-Type, Identity...), as far as they are whole."""
    out: Dict[str, str] = {}
    i = 0
    while i < len(data):
        n = data[i]
        if i + 1 + n + 4 > len(data):
            break
        name = data[i + 1:i + 1 + n].decode("ascii", "replace")
        size = struct.unpack(">I", data[i + 1 + n:i + 5 + n])[0]
        out[name] = data[i + 5 + n:i + 5 + n + size].decode("utf-8", "replace")
        i += 5 + n + size
    return out


def _zmtp_refused(data: bytes) -> str:
    """An ERROR command's reason, in words."""
    reason = data[1:1 + data[0]].decode("utf-8", "replace") if data else ""
    return "it refused the connection%s" % (": " + _clean(reason.encode("utf-8"), 120) if reason else "")


class Zmtp:
    """One ZeroMQ connection as Kelvin speaks it, without pyzmq: ZMTP 3.0 with no security (mechanism NULL), as a REQ
    socket. What the peer sends is read exactly and by a deadline (until), a frame's size before its body. A command
    it sends between messages is passed over: a PING answered with its PONG (ZMTP 3.1's heartbeat), its ERROR ending
    the exchange with its reason. Every way it can't go on raises ZmtpStop."""

    def __init__(self, sock: socket.socket, said: bytes = b"", seconds: float = 1.5):
        self.sock = sock
        self.buf = bytearray(said)   # what the peer sent that isn't read yet
        self.until(seconds)

    def until(self, seconds: float, longest: float = 0.0) -> None:
        """What is read and sent next is waited for `seconds` at most in all. longest: a reply that keeps coming (a
        long one, in pieces) is waited for `seconds` from its last bytes, and `longest` at most in all."""
        now = time.monotonic()
        self.seconds, self.longest = seconds, longest
        self.end = now + seconds
        self.last = now + max(seconds, longest)

    def _recv(self, wait: float, size: int = 65536) -> bytes:
        """What the peer sends next, `wait` seconds at most (0: only what is here already); b"" when nothing came."""
        self.sock.settimeout(wait)
        try:
            chunk = self.sock.recv(min(ZMTP_READ, max(4096, size)))
        except (socket.timeout, BlockingIOError, InterruptedError):
            return b""
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError) as e:   # Windows' word for a close
            raise ZmtpStop("it closed the connection", "closed") from e
        except OSError as e:
            raise ZmtpStop("its connection ended (%s)" % e, "closed") from e
        if not chunk:
            raise ZmtpStop("it closed the connection", "closed")
        return chunk

    def _send(self, data: bytes) -> None:
        self.sock.settimeout(max(0.05, self.end - time.monotonic()))
        try:
            self.sock.sendall(data)
        except socket.timeout as e:
            raise ZmtpStop("it took nothing more within %.1f s" % self.seconds, "time") from e
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError) as e:   # to a peer that closed
            raise ZmtpStop("it closed the connection", "closed") from e
        except OSError as e:
            raise ZmtpStop("its connection ended (%s)" % e, "closed") from e

    def need(self, n: int) -> bytes:
        """Exactly n bytes from the peer, by the deadline."""
        while len(self.buf) < n:
            now = time.monotonic()
            if now >= self.end:
                stalled = not self.longest or self.end < self.last
                raise ZmtpStop("it sent nothing more within %.1f s" % self.seconds if stalled else
                               "it was still sending after %d s" % round(self.longest), "time")
            chunk = self._recv(self.end - now, n - len(self.buf))
            if chunk:
                self.buf.extend(chunk)
                if self.longest:   # a reply that keeps coming is waited for as long as it does, to `last` at most
                    self.end = min(time.monotonic() + self.seconds, self.last)
        got = bytes(self.buf[:n])
        del self.buf[:n]
        return got

    def frame(self, most: int, too_long: str) -> Tuple[int, bytes]:
        """One frame: its flags (MORE 0x01, LONG 0x02, COMMAND 0x04) and its body, refused before any of it is read
        when it is longer than `most` bytes (too_long: in words, with its size)."""
        flags = self.need(1)[0]
        if flags & 0xF8:
            raise ZmtpStop("it sent a frame ZMTP doesn't have (flags 0x%02x)" % flags)
        size = struct.unpack(">Q", self.need(8))[0] if flags & 0x02 else self.need(1)[0]
        if size > most:
            raise ZmtpStop(too_long % size)
        return flags, self.need(size)

    def _command(self, body: bytes) -> None:
        """A command the peer sent between messages: its PING answered with a PONG (the PING's context back, as ZMTP
        3.1 asks), its ERROR the end of the exchange; any other passed over."""
        name, data = _zmtp_parts(body)
        if name == b"ERROR":
            raise ZmtpStop(_zmtp_refused(data))
        if name == b"PING":   # its time to live (2 bytes), then its context
            self._send(_zmtp_frame(0x04, b"\x04PONG" + data[2:18]))

    def greet(self, out: Dict[str, Any], who: str = "Kelvin's look") -> None:
        """The greetings exchanged (signature and version, then the rest), this side's READY sent as a REQ socket's
        and the peer's read. out: its version and socket type, as far as they came. ZmtpStop when it can't be asked:
        not ZeroMQ, older than ZMTP 3.0, with security, refusing, or a socket that takes no requests (only a REP or a
        ROUTER answers a REQ). who: who speaks, in a refusal's words."""
        if not zmtp_signature(self.need(10)):
            raise ZmtpStop("its greeting isn't ZeroMQ's")
        self._send(ZMTP_SIGNATURE + b"\x03")   # this side's signature and major version: 3
        major = self.need(1)[0]
        out["version"] = "%d" % major
        if major < 3:
            raise ZmtpStop("it speaks an older ZeroMQ (ZMTP revision %d, before 3.0), which %s doesn't" % (major, who))
        self._send(b"\x00" + b"NULL".ljust(20, b"\x00") + b"\x00" + bytes(31))   # 3.0, NULL, not as server, filler
        rest = self.need(53)
        out["version"] = "%d.%d" % (major, rest[0])
        mechanism = rest[1:21].rstrip(b"\x00").decode("ascii", "replace")
        if mechanism != "NULL":
            raise ZmtpStop("it wants ZeroMQ's %s security, which %s doesn't speak" % (mechanism, who))
        self._send(_zmtp_command(b"READY", [(b"Socket-Type", b"REQ"), (b"Identity", b"")]))
        properties: Optional[Dict[str, str]] = None
        while properties is None:
            flags, body = self.frame(ZMTP_MOST, "it sent a frame of %d bytes before its READY")
            if not flags & 0x04:
                raise ZmtpStop("it sent a message before its READY")
            name, data = _zmtp_parts(body)
            if name == b"ERROR":
                raise ZmtpStop(_zmtp_refused(data))
            if name == b"READY":
                properties = _zmtp_properties(data)
        out["socket"] = kind = properties.get("Socket-Type", "")
        if kind not in ZMTP_ASKS:   # nothing is asked of a socket that takes no requests (PUB, PUSH...)
            raise ZmtpStop("its socket is %s, which takes no questions: Kelvin asked it nothing" % (kind or "unnamed"))

    def request(self, body: bytes) -> None:
        """A request, as a REQ socket sends it: an empty delimiter frame, then the body."""
        self._send(_zmtp_frame(0x01, b"") + _zmtp_frame(0x00, body))

    def reply(self, frames: int, most: int, too_long: str) -> List[bytes]:
        """A reply's frames, short or long, without the empty delimiter in front of a REP's: `frames` of them at most,
        `most` bytes in all (too_long: a frame past that, in words with its size). A command meanwhile is passed over
        or answered (_command)."""
        parts: List[bytes] = []
        total = 0
        while True:
            flags, body = self.frame(most - total, too_long)
            if flags & 0x04:   # a command meanwhile (PING): answered or passed over, unless it ends the connection
                self._command(body)
                continue
            parts.append(body)
            total += len(body)
            if not flags & 0x01:
                break
            if len(parts) >= frames:
                raise ZmtpStop("its reply went on past %d frames" % frames)
        if parts and parts[0] == b"":   # the empty delimiter in front of a REP's reply
            parts = parts[1:]
        return parts

    def _ahead(self) -> str:
        """The whole commands at the front of what the peer sent, answered or passed over (_command); then what is
        left there: "message" where a message's frame begins, "" where nothing or only part of a command is (its rest
        is read with what follows)."""
        while self.buf:
            flags = self.buf[0]
            if flags & 0xF8:
                raise ZmtpStop("it sent a frame ZMTP doesn't have (flags 0x%02x)" % flags)
            if not flags & 0x04:
                return "message"
            head = 9 if flags & 0x02 else 2
            if len(self.buf) < head:
                break
            size = struct.unpack(">Q", bytes(self.buf[1:9]))[0] if flags & 0x02 else self.buf[1]
            if len(self.buf) < head + size:
                break
            body = bytes(self.buf[head:head + size])
            del self.buf[:head + size]
            self._command(body)
        return ""

    def wait(self, seconds: float, stopped: Callable[[], bool], step: float = 0.2) -> bool:
        """A reply's first bytes awaited `seconds` at most, `step` at a time, stopped() asked between steps (the PINGs
        of ZMTP 3.1's heartbeat meanwhile answered): True once they came, False when stopped() says to wait no longer;
        ZmtpStop when the time is up first."""
        end = time.monotonic() + seconds
        while self._ahead() != "message":
            if stopped():
                return False
            left = end - time.monotonic()
            if left <= 0:
                raise ZmtpStop("it sent nothing within %.1f s" % seconds, "time")
            self.buf.extend(self._recv(min(step, left)))
        return True

    def idle(self) -> bool:
        """Whether a connection nothing was asked on for a while is still there, before a request goes on it: what the
        peer sent meanwhile is read without waiting, its PINGs answered. False when it closed the connection or refused
        it (ERROR), or sent a message, which a REP never sends unasked: the request then goes on a new connection."""
        try:
            while len(self.buf) <= ZMTP_MOST:
                chunk = self._recv(0.0)
                if not chunk:
                    break
                self.buf.extend(chunk)
            else:
                return False   # far more than a few PINGs: not a REP's
            return self._ahead() != "message"
        except ZmtpStop:
            return False


def zmtp_ask(sock: socket.socket, query: str = "*IDN?", seconds: float = 1.5, said: bytes = b"") -> Dict[str, Any]:
    """Ask a ZeroMQ instrument one question (who it is) as a REQ socket does, without pyzmq (Zmtp: ZMTP 3.0, no
    security), on a connection it greeted (said: what it sent so far). The greetings are exchanged (signature and
    version, then the rest), each side sends READY (this one's Socket-Type REQ), and only a REP or ROUTER is asked: an
    empty delimiter frame, then the question. Its reply's frames are read, short or long, commands it sends meanwhile
    passed over. Never more than `seconds` in all, nor more than ZMTP_MOST bytes. Returns {version, socket: its socket
    type, reply: what it said} or, where it went no further, {error: why}."""
    out: Dict[str, Any] = {}
    link = Zmtp(sock, said, seconds)
    try:
        link.greet(out)
        link.request(query.encode("ascii"))
        parts = link.reply(ZMTP_FRAMES, ZMTP_MOST, "it sent a frame of %d bytes, not an answer to who it is")
        out["reply"] = _clean(b" | ".join(parts), 200)   # a reply of several frames: each shown
    except ZmtpStop as e:
        out["error"] = str(e)
    except OSError as e:   # the connection ended where Zmtp doesn't look (a timeout set on a socket already gone)
        out["error"] = "its connection ended (%s)" % e
    return out


def zmtp_words(z: Dict[str, Any]) -> str:
    """What a ZeroMQ port's answer says, in words (zmtp_ask's)."""
    if z.get("reply"):
        return "a ZeroMQ (REQ) instrument; it says: %s" % z["reply"]
    if z.get("socket") and z["socket"] not in ZMTP_ASKS:
        return "a ZeroMQ instrument whose socket is %s, which takes no questions: Kelvin asked it nothing" % z["socket"]
    return "a ZeroMQ instrument%s" % (" (asked who it is as a REQ socket asks: %s)" % z["error"] if z.get("error")
                                      else ", which said nothing to *IDN?")


def lxi_identity(ip: str, connect: Optional[Connect] = None, seconds: float = 1.5) -> Dict[str, str]:
    """An LXI instrument's identification page (http://<ip>/lxi/identification): maker, model, serial, firmware."""
    try:
        sock = (connect or _connect)(ip, 80, seconds)
    except OSError:
        return {}
    try:
        page = _http(sock, ip, "/lxi/identification", seconds).get("body", "")
    except OSError:
        return {}
    finally:
        sock.close()
    out = {}
    for tag in ("Manufacturer", "Model", "SerialNumber", "FirmwareRevision"):
        m = re.search(r"<(?:\w+:)?%s>\s*([^<]{1,80}?)\s*</" % tag, page)
        if m:
            out[tag] = m.group(1)
    return out


def inspect(address: str, ports: Optional[List[Tuple[int, str, str]]] = None, seconds: float = 0.8,
            connect: Optional[Connect] = None) -> Dict[str, Any]:
    """Every listed port of one local address, at once: {ip, found: [{port, hint, ...}], lxi: {...}}."""
    host, named = host_of(address)
    ip = local_ip(host)
    table = list(ports if ports is not None else PORTS)
    if named is not None and named not in [p for p, _, _ in table]:
        table.append((named, "any", "the port named"))
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(24, len(table) or 1)) as pool:
        results = list(pool.map(lambda p: probe_port(ip, p[0], p[1], seconds, connect), table))
    found = []
    for (port, how, hint), res in zip(table, results):
        if res is not None:
            res["hint"] = hint.replace("{host}", ip)
            res["how"] = how
            found.append(res)
    lxi = lxi_identity(ip, connect) if any(f["port"] == 80 for f in found) and ports is None else {}
    return {"host": host, "ip": ip, "found": found, "lxi": lxi, "looked": [p for p, _, _ in table]}


def sweep_networks(named: str = "", adapters: Optional[List[Dict[str, Any]]] = None
                   ) -> Tuple[List[ipaddress.IPv4Network], List[str]]:
    """The networks a sweep looks at, with notes on what it leaves out: the range named (192.168.1.0/24,
    192.168.1.*, or an address for its /24), else each network this computer is on (of a wider one, only this
    computer's own /24; a link-local one not at all: look_on_link_local looks there). Raises ValueError for a range
    on the internet or wider than MAX_SWEEP addresses."""
    if named.strip():
        text = named.strip()
        if text.endswith(".*"):
            text = text[:-2] + ".0/24"
        elif "/" not in text:
            text += "/24"
        try:
            net = ipaddress.ip_network(text, strict=False)
        except ValueError:
            raise ValueError("%r is not a network: give it as 192.168.1.0/24 (or 192.168.1.*)" % named)
        if net.version != 4 or net.is_global or net.is_loopback or net.is_multicast or net.is_unspecified:
            raise ValueError("%s is not a local network: Kelvin looks only on local networks, where instruments are"
                             % net)
        if net.num_addresses > MAX_SWEEP:
            raise ValueError("%s has %d addresses: Kelvin looks at %d at most (a /22), so name a smaller range%s"
                             % (net, net.num_addresses, MAX_SWEEP, "; or name none: this computer's link-local "
                                "networks are looked at through its neighbour table and GigE Vision's discovery"
                                if net.is_link_local else ""))
        return [net], []
    nets: List[ipaddress.IPv4Network] = []
    notes: List[str] = []
    for a in adapters if adapters is not None else network_adapters():
        net = ipaddress.ip_network(a["network"], strict=False)
        if net.prefixlen >= 31 or net.is_loopback:
            continue
        if a.get("link_local") or net.is_link_local:   # look_on_link_local looks there instead
            notes.append("%s (%s) is a link-local network, too wide to sweep: looked there through this computer's "
                         "neighbour table, GigE Vision's discovery broadcast and mDNS instead; for an instrument "
                         "these miss, give its address (front panel) to inspect_address" % (net, a["name"]))
            continue
        if ipaddress.ip_address(a["address"]) in ipaddress.ip_network("100.64.0.0/10"):
            continue   # a VPN's own addresses (Tailscale): no instruments there
        if net.is_global:
            notes.append("%s (%s) is a public network: Kelvin doesn't sweep public addresses" % (net, a["name"]))
            continue
        if net.num_addresses > 256:
            own = ipaddress.ip_network("%s/24" % a["address"], strict=False)
            notes.append("%s (%s) has %d addresses: looked only at this computer's part of it, %s; name another "
                         "range to look there" % (net, a["name"], net.num_addresses, own))
            net = own
        if net not in nets:
            nets.append(net)
    return nets, notes


def sweep(networks: Iterable[ipaddress.IPv4Network], ports: Iterable[int] = SWEEP_PORTS, seconds: float = 0.35,
          connect: Optional[Connect] = None, skip: Iterable[str] = (), workers: int = 192) -> Dict[str, List[int]]:
    """Which addresses of these networks have which of these ports open: one connection to each, closed at once,
    nothing sent. {ip: [ports]}, in address order."""
    left_out = set(skip)
    hosts = [str(ip) for net in networks for ip in net.hosts() if str(ip) not in left_out]
    tasks = [(ip, port) for ip in hosts for port in ports]

    def knock(task: Tuple[str, int]) -> Optional[Tuple[str, int]]:
        try:
            sock = (connect or _connect)(task[0], task[1], seconds)
        except OSError:
            return None
        try:
            sock.close()
        except OSError:
            pass
        return task

    found: Dict[str, List[int]] = {}
    if tasks:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(tasks))) as pool:
            for hit in pool.map(knock, tasks):
                if hit:
                    found.setdefault(hit[0], []).append(hit[1])
    return {ip: sorted(found[ip]) for ip in sorted(found, key=ipaddress.ip_address)}


def identify_host(ip: str, ports: Iterable[int], seconds: float = 0.8, connect: Optional[Connect] = None
                  ) -> Dict[str, Any]:
    """What one address that answered a sweep says on its open ports (*IDN? on SCPI sockets, a greeting where
    instruments greet), and its LXI identification page when it speaks VXI-11 or HiSLIP. Like inspect's result."""
    table = [p for p in PORTS if p[0] in set(ports)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(table) or 1)) as pool:
        results = list(pool.map(lambda p: probe_port(ip, p[0], p[1], seconds, connect), table))
    found = []
    for (port, how, hint), res in zip(table, results):
        if res is not None:
            res["hint"], res["how"] = hint.replace("{host}", ip), how
            found.append(res)
    lxi = lxi_identity(ip, connect) if {111, 4880} & {f["port"] for f in found} else {}
    return {"host": ip, "ip": ip, "found": found, "lxi": lxi, "looked": [p for p, _, _ in table]}


def what_answers(f: Dict[str, Any], host: str = "") -> str:
    """One port's finding in words, with what it likely is. host: the address it was found at, for the zmq:// address
    Kelvin connects to a ZeroMQ instrument at."""
    port, bits = f["port"], []
    z = f.get("zmq")
    if z is not None:   # not SCPI over a socket, whatever usually answers there
        if z.get("socket") in ZMTP_ASKS:   # it answers requests: Kelvin's zmq:// connection asks it as the look did
            shown = "[%s]" % host if ":" in host else host or "<its address>"
            return "port %d: %s; Kelvin's address for it: zmq://%s:%d" % (port, zmtp_words(z), shown, port)
        return "port %d: %s" % (port, zmtp_words(z))
    if f.get("jsonrpc"):
        bits.append("answers attocube's JSON-RPC: %s" % ("it is an %s" % f["device"] if f.get("device") else
                                                         "not a cryostat controller (it said %r)" % f.get("rpc_error")))
    if f.get("idn"):
        bits.append("answers *IDN? with %r" % f["idn"])
    if f.get("banner"):
        bits.append("says %r" % f["banner"])
    if f.get("status"):
        page = "web page %r" % f["title"] if f.get("title") else "web server (%s)" % f["status"]
        server = f.get("server", "")
        if "tornado" in server.lower() or "/tree" in f.get("location", "") or "/login" in f.get("location", ""):
            page += ", Jupyter (a PYNQ board's password is xilinx unless changed)"
        elif server:
            page += " (%s)" % server
        bits.append(page)
    elif f.get("raw"):
        raw = f["raw"]
        kind = ("a Pyro4 server" if "PYRO" in raw else "a JSON-RPC server" if "jsonrpc" in raw.lower() else
                "something that is not a web server")
        bits.append("%s (answered a web request with %r)" % (kind, raw[:60]))
    elif f.get("web"):
        bits.append("a web server")
    if not bits:
        bits.append("open, says nothing by itself")
    return "port %d: %s; usually %s" % (port, "; ".join(bits), f["hint"])


# ------------------------------------------------------------------ a link-local network (169.254.x.x)

# A link-local network is a cable straight to an instrument with nobody's DHCP on it: 65,536 addresses, too many to
# sweep. What is there shows in this computer's neighbour (ARP) table, and every GigE Vision camera answers its
# discovery broadcast with who it is, also one whose own address is on another network.
GVCP_PORT = 3956
# DISCOVERY_CMD: key 0x42; flags 0x11, an answer wanted and allowed as a broadcast (for a camera that can't send it
# to this computer's address); command 0x0002; no payload; request id 1
GVCP_DISCOVERY = b"\x42\x11\x00\x02\x00\x00\x00\x01"
# Teledyne Princeton Instruments' cameras, which PICam finds itself, also on GigE
PRINCETON = re.compile(r"princeton|\b(pylon|pixis|proem|blaze|kuro|sophia|nirvana|pi-?max)", re.I)
_IPV4 = re.compile(r"(?<![\d.])((?:\d{1,3}\.){3}\d{1,3})(?![\d.])")
_MAC = re.compile(r"(?<![\w:-])((?:[0-9a-f]{1,2}[:-]){5}[0-9a-f]{1,2})(?![\w:-])", re.I)


def gige_answer(data: bytes, sender: str = "") -> Optional[Dict[str, str]]:
    """What a GigE Vision camera's DISCOVERY_ACK says (the bootstrap registers it carries): maker, model, version,
    serial, the name a person gave it, its IP address, subnet mask and MAC address. None for anything else."""
    if len(data) < 8 + 0x38 or data[:4] != b"\x00\x00\x00\x03":   # status: success; DISCOVERY_ACK
        return None
    body = data[8:]

    def text(at: int, size: int) -> str:
        return _clean(body[at:at + size].split(b"\x00", 1)[0], size)
    ip = socket.inet_ntoa(body[0x24:0x28])
    return {"maker": text(0x48, 32), "model": text(0x68, 32), "version": text(0x88, 32), "info": text(0xA8, 48),
            "serial": text(0xD8, 16), "name": text(0xE8, 16), "ip": sender if ip == "0.0.0.0" and sender else ip,
            "mask": socket.inet_ntoa(body[0x34:0x38]), "mac": ":".join("%02x" % b for b in body[0x0A:0x10])}


def _udp() -> socket.socket:
    return socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


def gige_cameras(own: str, seconds: float = 1.0, udp: Optional[Callable[[], Any]] = None) -> List[Dict[str, str]]:
    """The GigE Vision cameras that answer one discovery broadcast (GVCP DISCOVERY_CMD, UDP 3956) sent from this
    computer's address `own`, so that it leaves through that adapter only. It asks who is there, nothing else.
    Raises OSError when it can't be sent."""
    sock = (udp or _udp)()
    found: Dict[Tuple[str, str], Dict[str, str]] = {}
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind((own, 0))
        sock.sendto(GVCP_DISCOVERY, ("255.255.255.255", GVCP_PORT))
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            sock.settimeout(max(0.01, end - time.monotonic()))
            try:
                data, sender = sock.recvfrom(4096)
            except ConnectionResetError:   # Windows: an ICMP 'port unreachable' for something sent earlier
                continue
            except OSError:   # the time is up
                break
            cam = gige_answer(data, sender[0])
            if cam:   # a camera that answers twice (to this computer, and as a broadcast) is one camera
                found.setdefault((cam["mac"], cam["ip"]), cam)
    finally:
        sock.close()
    return sorted(found.values(), key=lambda c: ipaddress.ip_address(c["ip"]))


def neighbour_table(text: str, network: str, own: str = "") -> Dict[str, str]:
    """The addresses of `network` in a neighbour table as the system prints it (Windows' arp -a, Linux's ip neigh,
    arp -an), with their MAC addresses: {ip: mac}. Entries not resolved, broadcast and multicast ones and this
    computer's own address are left out. Only the numbers are read, so it doesn't matter which language it's in."""
    net = ipaddress.ip_network(network, strict=False)
    out: Dict[str, str] = {}
    for line in text.splitlines():
        ip, mac = _IPV4.search(line), _MAC.search(line)
        if not ip or not mac:
            continue
        try:
            addr = ipaddress.ip_address(ip.group(1))
        except ValueError:
            continue
        octets = [int(x, 16) for x in re.split(r"[:-]", mac.group(1))]
        if addr in net and addr not in (net.network_address, net.broadcast_address) and str(addr) != own \
                and any(octets) and not octets[0] & 1:   # ff:ff:... and 01:00:5e:... are broadcast and multicast
            out.setdefault(str(addr), ":".join("%02x" % x for x in octets))
    return out


def _run_text(command: List[str], seconds: float = 5.0) -> str:
    """What one of the system's own commands prints. Raises OSError when there is no such command."""
    done = subprocess.run(command, capture_output=True, timeout=seconds,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return done.stdout.decode("utf-8", "replace")


def neighbours(adapter: Dict[str, Any], run: Optional[Callable[[List[str]], str]] = None) -> Dict[str, str]:
    """The addresses this computer has lately exchanged packets with through one network adapter, from its neighbour
    (ARP) table: {ip: mac}. Only reads the table. Windows: arp -a -N <the adapter's address>; elsewhere ip neigh,
    or arp -an where there is no ip command (macOS)."""
    run = run or _run_text
    if WIN:
        text = run(["arp", "-a", "-N", adapter["address"]])
    else:
        try:
            text = run(["ip", "-4", "neigh", "show", "dev", adapter["name"]])
        except OSError:
            on = re.compile(r"\son %s(\s|$)" % re.escape(adapter["name"]))
            text = "\n".join(ln for ln in run(["arp", "-an"]).splitlines() if on.search(ln))
    return neighbour_table(text, adapter["network"], adapter["address"])


def look_on_link_local(adapters: Iterable[Dict[str, Any]], skip: Iterable[str] = (), seconds: float = 1.0,
                       udp: Optional[Callable[[], Any]] = None, run: Optional[Callable[[List[str]], str]] = None
                       ) -> Dict[str, Any]:
    """What is on this computer's link-local networks, found without sweeping them: on each, the GigE Vision cameras
    that answer a discovery broadcast from this computer's address there, then the addresses in its neighbour table
    there (the cameras' answers put them in it too). {looked: [the adapters], cameras: [...], hosts: {ip: how it was
    found}, problems: [...], macs: {ip: (mac, adapter)}}: hosts are the addresses on those networks, except skip, to
    look at as any other."""
    left_out = set(skip)
    out: Dict[str, Any] = {"looked": [], "cameras": [], "hosts": {}, "problems": [], "macs": {}}
    for a in adapters:
        net = ipaddress.ip_network(a["network"], strict=False)
        if not (a.get("link_local") or net.is_link_local):
            continue
        out["looked"].append(a)
        try:
            cameras = gige_cameras(a["address"], seconds, udp)
        except OSError as e:
            cameras = []
            out["problems"].append("GigE Vision's discovery could not be sent on %s (%s)" % (a["name"], e))
        for cam in cameras:
            cam.update(adapter=a["name"], network=str(net))
            out["cameras"].append(cam)
            if ipaddress.ip_address(cam["ip"]) in net and cam["ip"] not in left_out:
                out["hosts"].setdefault(cam["ip"], "a GigE Vision camera on %s" % a["name"])
        try:
            table = neighbours(a, run)
        except (OSError, subprocess.SubprocessError) as e:
            table = {}
            out["problems"].append("This computer's neighbour table for %s could not be read (%s)" % (a["name"], e))
        for ip, mac in table.items():
            out["macs"].setdefault(ip, (mac, a["name"]))   # {ip: (mac, adapter)}, as macs_on's
            if ip not in left_out:
                out["hosts"].setdefault(ip, "in this computer's neighbour table on %s (MAC %s)" % (a["name"], mac))
    return out


def mac_of(text: str) -> Optional[str]:
    """A MAC address as the neighbour table gives it (70:b3:d5:65:78:cf), from the way a label, a front panel or a
    maker's program writes it: 70-B3-D5-65-78-CF, 70:b3:d5:65:78:cf, 70b3.d565.78cf, 70B3D56578CF; None for anything
    else (a network, an address)."""
    t = str(text or "").strip().lower()
    if not (re.fullmatch(r"([0-9a-f]{2}[:-]){5}[0-9a-f]{2}", t) or re.fullmatch(r"([0-9a-f]{4}\.){2}[0-9a-f]{4}", t)
            or re.fullmatch(r"[0-9a-f]{12}", t)):
        return None
    digits = re.sub(r"[^0-9a-f]", "", t)
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))


def macs_on(adapters: Iterable[Dict[str, Any]], nets: Iterable[ipaddress.IPv4Network],
            run: Optional[Callable[[List[str]], str]] = None) -> Tuple[Dict[str, Tuple[str, str]], List[str]]:
    """The MAC addresses this computer's neighbour table has for these networks, after a sweep: its connections put
    every address there that answered on the cable in it, a port open or not. {ip: (mac, the adapter's name)}, and the
    problems reading it. Only the adapters whose networks the sweep was on are read (link-local ones are
    look_on_link_local's): a range behind a router is none of them, and the router's own MAC stands for all of it."""
    nets = list(nets)
    out: Dict[str, Tuple[str, str]] = {}
    problems: List[str] = []
    for a in adapters:
        try:
            net = ipaddress.ip_network(a["network"], strict=False)
        except (KeyError, TypeError, ValueError):
            continue
        if a.get("link_local") or net.is_link_local or not any(net.overlaps(n) for n in nets):
            continue
        try:
            table = neighbours(a, run)
        except (OSError, subprocess.SubprocessError) as e:
            problems.append("This computer's neighbour table for %s could not be read (%s)" % (a.get("name"), e))
            continue
        for ip, mac in table.items():
            if any(ipaddress.ip_address(ip) in n for n in nets):
                out.setdefault(ip, (mac, a.get("name") or ""))
    return out, problems


def gige_line(cam: Dict[str, str]) -> str:
    """A camera that answered GigE Vision's discovery, in words: who it is, and what Kelvin reaches it through."""
    who = " ".join(x for x in (cam.get("maker"), cam.get("model")) if x) or "(it doesn't say its maker or model)"
    line = "GigE Vision camera %s%s%s (MAC %s)" % (who, ", serial " + cam["serial"] if cam.get("serial") else "",
                                                  ", named %r" % cam["name"] if cam.get("name") else "", cam["mac"])
    if cam.get("network") and ipaddress.ip_address(cam["ip"]) not in ipaddress.ip_network(cam["network"]):
        line += (" at %s, on %s's cable but not on its network %s: give the camera an address there (its maker's "
                 "program sets it) or the adapter one on the camera's network" % (cam["ip"], cam.get("adapter"),
                                                                                    cam["network"]))
    serial = cam.get("serial") or "<serial>"
    if "basler" in cam.get("maker", "").lower():
        use = "pylon://%s, through Basler's pypylon (scan_instruments lists it once that is installed)" % serial
    elif PRINCETON.search(" ".join((cam.get("maker", ""), cam.get("model", ""), cam.get("info", "")))):
        use = ("a Teledyne Princeton Instruments camera: PICam finds it itself, so scan_instruments lists it "
               "(picam://<serial>), not a network search")
    else:
        use = ("genicam://%s (card generic/genicam-camera), through Harvesters and the GenTL producer (.cti) its "
               "maker's SDK installs" % serial)
        if "pleora" in cam.get("maker", "").lower():   # a GigE engine many makers build in; it may not name the camera
            use = ("a Teledyne Princeton Instruments camera, if it is one (PICam reaches theirs through Pleora's "
                   "eBUS): PICam finds it itself, so scan_instruments lists it; another camera: " + use)
    return "%s → %s" % (line, use)


# ------------------------------------------------------------------ a serial port

BAUDS = (9600, 19200, 57600, 115200, 38400, 4800, 2400, 1200)
FRAMINGS = (("none", 8), ("odd", 7), ("even", 7))   # 8N1, and the 7-bit framings older controllers use (Lake Shore)


def _printable(data: bytes) -> bool:
    text = data.strip(b"\r\n\x00 ")
    return len(text) >= 3 and sum(32 <= b < 127 or b in (9, 10, 13) for b in text) >= 0.9 * len(text)


def _open_serial(port: str, baud: int, parity: str, bits: int, timeout: float) -> Any:
    import serial   # pyserial, which Kelvin brings
    return serial.Serial(port, baud, bytesize=bits, parity={"none": "N", "odd": "O", "even": "E"}[parity],
                         stopbits=1, timeout=timeout)


def inspect_serial(port: str, query: str = "*IDN?", bauds: Optional[Iterable[int]] = None, listen: float = 0.6,
                   opener: Optional[Callable[..., Any]] = None) -> Dict[str, Any]:
    """What an instrument on a serial port says: first what it sends by itself (some stream their readings), at each
    speed; then its answer to an identity query at each speed and framing, stopping at the first clear answer.
    Returns {port, streams: [(baud, text)], answer: {baud, parity, data_bits, reply} or None, tried}."""
    opener = opener or _open_serial
    out: Dict[str, Any] = {"port": port, "streams": [], "answer": None, "tried": 0}
    speeds = list(bauds or BAUDS)
    for baud in speeds:   # listening sends nothing
        try:
            s = opener(port, baud, "none", 8, listen)
        except Exception as e:
            out["error"] = str(e).splitlines()[0] if str(e) else type(e).__name__
            return out
        try:
            said = s.read(512)
        finally:
            s.close()
        if _printable(said):
            out["streams"].append((baud, _clean(said, 160)))
            break
    for baud in speeds:
        for parity, bits in FRAMINGS:
            out["tried"] += 1
            try:
                s = opener(port, baud, parity, bits, 0.4)
            except Exception:
                continue
            echo = False
            try:
                s.reset_input_buffer()
                s.write((query + "\r\n").encode("ascii"))
                reply = s.read_until(b"\n", 256)
                if reply.strip() == query.encode("ascii").strip():   # it echoes the command, then answers
                    echo, reply = True, s.read_until(b"\n", 256)
            finally:
                s.close()
            if _printable(reply):
                out["answer"] = {"baud": baud, "parity": parity, "data_bits": bits, "reply": _clean(reply, 200),
                                 "echo": echo, "ending": "\r\n" if reply.endswith(b"\r\n") else
                                 "\r" if reply.endswith(b"\r") else "\n"}
                return out
    return out


# ------------------------------------------------------------------ what is plugged in

def _usb_ids(text: str) -> Tuple[Optional[int], Optional[int]]:
    m = re.search(r"VID_([0-9A-F]{4}).*?PID_([0-9A-F]{4})", text or "", re.I)
    return (int(m.group(1), 16), int(m.group(2), 16)) if m else (None, None)


def _windows_usb() -> List[Dict[str, Any]]:
    """Present USB devices and their interfaces from Windows' device list (SetupAPI): what the device calls itself,
    the driver Windows gave it, and a problem code when it has none (28: no driver installed)."""
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8)]

    class DEVINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("ClassGuid", GUID), ("DevInst", wintypes.DWORD),
                    ("Reserved", ctypes.c_void_p)]

    class PROPKEY(ctypes.Structure):
        _fields_ = [("fmtid", GUID), ("pid", wintypes.ULONG)]

    api = ctypes.WinDLL("setupapi", use_last_error=True)
    cfg = ctypes.WinDLL("cfgmgr32")
    api.SetupDiGetClassDevsW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
    api.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    api.SetupDiEnumDeviceInfo.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DEVINFO)]
    api.SetupDiEnumDeviceInfo.restype = wintypes.BOOL
    api.SetupDiGetDeviceInstanceIdW.argtypes = [ctypes.c_void_p, ctypes.POINTER(DEVINFO), wintypes.LPWSTR,
                                                wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.SetupDiGetDeviceInstanceIdW.restype = wintypes.BOOL
    api.SetupDiGetDeviceRegistryPropertyW.argtypes = [ctypes.c_void_p, ctypes.POINTER(DEVINFO), wintypes.DWORD,
                                                      ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, wintypes.DWORD,
                                                      ctypes.POINTER(wintypes.DWORD)]
    api.SetupDiGetDeviceRegistryPropertyW.restype = wintypes.BOOL
    api.SetupDiGetDevicePropertyW.argtypes = [ctypes.c_void_p, ctypes.POINTER(DEVINFO), ctypes.POINTER(PROPKEY),
                                              ctypes.POINTER(wintypes.ULONG), ctypes.c_void_p, wintypes.DWORD,
                                              ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
    api.SetupDiGetDevicePropertyW.restype = wintypes.BOOL
    api.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    cfg.CM_Get_DevNode_Status.argtypes = [ctypes.POINTER(wintypes.ULONG), ctypes.POINTER(wintypes.ULONG),
                                          wintypes.DWORD, wintypes.ULONG]
    cfg.CM_Get_DevNode_Status.restype = wintypes.DWORD

    handle = api.SetupDiGetClassDevsW(None, "USB", None, 0x2 | 0x4)   # present devices of every class, on USB
    if not handle or handle == ctypes.c_void_p(-1).value:
        return []
    # DEVPKEY_Device_BusReportedDeviceDesc: the name the device itself reports, driver or not
    reported_key = PROPKEY(GUID(0x540B947E, 0x8B40, 0x45BC, (ctypes.c_ubyte * 8)(0xA8, 0xA2, 0x6A, 0x0B, 0x89, 0x4C,
                                                                                  0xBD, 0xA2)), 4)
    out: List[Dict[str, Any]] = []
    try:
        i = 0
        while i < 512:
            info = DEVINFO()
            info.cbSize = ctypes.sizeof(DEVINFO)
            if not api.SetupDiEnumDeviceInfo(handle, i, ctypes.byref(info)):
                break
            i += 1
            ident = ctypes.create_unicode_buffer(512)
            if not api.SetupDiGetDeviceInstanceIdW(handle, ctypes.byref(info), ident, 512, None):
                continue

            def registry(code: int) -> str:
                buf = ctypes.create_unicode_buffer(512)
                ok = api.SetupDiGetDeviceRegistryPropertyW(handle, ctypes.byref(info), code, None, buf,
                                                           ctypes.sizeof(buf), None)
                return buf.value.strip() if ok else ""
            buf, kind = ctypes.create_unicode_buffer(512), wintypes.ULONG()
            reported = buf.value.strip() if api.SetupDiGetDevicePropertyW(
                handle, ctypes.byref(info), ctypes.byref(reported_key), ctypes.byref(kind), buf, ctypes.sizeof(buf),
                None, 0) else ""
            status, problem = wintypes.ULONG(), wintypes.ULONG()
            code = cfg.CM_Get_DevNode_Status(ctypes.byref(status), ctypes.byref(problem), info.DevInst, 0)
            vid, pid = _usb_ids(ident.value)
            out.append({"id": ident.value, "vid": vid, "pid": pid, "description": registry(0), "service": registry(4),
                        "class": registry(7), "maker": registry(11), "name": registry(12), "reported": reported,
                        "problem": problem.value if code == 0 and status.value & 0x400 else 0})
    finally:
        api.SetupDiDestroyDeviceInfoList(handle)
    return out


def _mac_usb() -> List[Dict[str, Any]]:
    import json
    out: List[Dict[str, Any]] = []

    def walk(items: Iterable[Any]) -> None:
        for item in items or []:
            if not isinstance(item, dict):
                continue
            keys = {k.lower(): v for k, v in item.items()}
            vid = next((v for k, v in keys.items() if "vendor" in k and "id" in k), "")
            pid = next((v for k, v in keys.items() if "product" in k and "id" in k), "")
            name = keys.get("_name") or next((v for k, v in keys.items() if "productname" in k), "")
            maker = next((v for k, v in keys.items() if k in ("manufacturer", "usbdevicekeyvendorname")), "")
            if vid:
                to_int = lambda s: int(str(s).split()[0], 16) if str(s).strip() else None   # noqa: E731
                try:
                    out.append({"id": name, "vid": to_int(vid), "pid": to_int(pid), "description": name,
                                "reported": name, "maker": maker, "service": "", "class": "", "name": name,
                                "serial": keys.get("serial_num") or keys.get("usbdevicekeyserialnumber") or "",
                                "problem": 0})
                except ValueError:
                    pass
            walk(item.get("_items") or [])
    for kind in ("SPUSBHostDataType", "SPUSBDataType"):
        try:
            data = json.loads(subprocess.run(["system_profiler", kind, "-json"], capture_output=True, timeout=30).stdout)
        except Exception:
            continue
        walk(data.get(kind) or [])
        if out:
            break
    return out


def _linux_usb() -> List[Dict[str, Any]]:
    out = []
    for d in sorted(Path("/sys/bus/usb/devices").glob("*")):
        def read(name: str) -> str:
            try:
                return (d / name).read_text().strip()
            except OSError:
                return ""
        if not read("idVendor"):
            continue
        drivers = sorted({p.resolve().name for p in d.glob("*:*/driver")})
        out.append({"id": d.name, "vid": int(read("idVendor"), 16), "pid": int(read("idProduct") or "0", 16),
                    "description": read("product"), "reported": read("product"), "maker": read("manufacturer"),
                    "service": ",".join(drivers), "class": "", "name": "", "serial": read("serial"), "problem": 0})
    return out


def usb_devices() -> List[Dict[str, Any]]:
    """USB devices plugged in now, one entry per device (its interfaces folded in), hubs left out."""
    try:
        raw = _windows_usb() if WIN else _mac_usb() if sys.platform == "darwin" else _linux_usb()
    except Exception:
        return []
    devices: List[Dict[str, Any]] = []
    # the devices first, then their interfaces (USB\VID_..&PID_..&MI_00\...), folded into the device they belong to
    for d in sorted(raw, key=lambda d: "&MI_" in d.get("id", "").upper()):
        ident = d.get("id", "")
        if ident.upper().startswith("USB\\ROOT_HUB") or d.get("service", "").lower() in HUBS or (
                "hub" in d.get("description", "").lower() and d.get("class", "").lower() in ("usb", "")):
            continue
        parts = ident.split("\\")
        interface = "&MI_" in ident.upper()
        serial = d.get("serial") or (parts[2] if len(parts) > 2 and "&" not in parts[2] and not interface else "")
        entry = next((e for e in devices if d.get("vid") is not None and e["vid"] == d.get("vid")
                      and e["pid"] == d.get("pid") and (interface or e["serial"] == serial)), None)
        if entry is None:
            entry = {"vid": d.get("vid"), "pid": d.get("pid"), "serial": serial, "names": [], "maker": "",
                     "drivers": [], "classes": [], "problem": 0}
            devices.append(entry)
        for name in (d.get("reported"), d.get("name"), d.get("description")):
            if name and name not in entry["names"] and not re.match(r"^USB (Composite|Input) Device$", name):
                entry["names"].append(name)
        maker = d.get("maker", "")
        if maker and not maker.startswith("(") and maker.lower() not in ("microsoft", "generic") and not entry["maker"]:
            entry["maker"] = maker
        for field, value in (("drivers", d.get("service")), ("classes", d.get("class"))):
            if value and value not in entry[field]:
                entry[field].append(value)
        entry["problem"] = entry["problem"] or d.get("problem", 0)
    return devices


def serial_ports() -> List[Dict[str, Any]]:
    """This computer's serial ports (pyserial's list, and on Windows every other port its own list has: _serialcomm),
    each with what it says of the device behind it: its description, maker and product, the name it reports itself
    (interface: on Windows, its own USB product name, where the description is often only its driver's, "USB Serial
    Device"), its USB ids and serial number."""
    try:
        from serial.tools import list_ports
        found = [{"port": p.device, "description": p.description if p.description != "n/a" else "", "vid": p.vid,
                  "pid": p.pid, "serial": p.serial_number or "", "maker": p.manufacturer or "",
                  "product": p.product or "", "interface": getattr(p, "interface", None) or ""}
                 for p in list_ports.comports()]
    except ImportError:
        found = []
    if WIN:   # the ports pyserial doesn't list: those of a maker's own device class (field report 2026-12-09)
        listed = {str(p["port"]).upper() for p in found}
        missing = {port: device for port, device in _serialcomm().items() if port not in listed}
        if missing:
            named = _enum_ports(set(missing))
            for port, device in missing.items():
                found.append(dict({"port": port, "description": "", "vid": None, "pid": None, "serial": "",
                                   "maker": "", "product": "", "interface": ""}, **named.get(port, {}), device=device))
    return sorted(found, key=lambda p: _port_order(str(p["port"])))


def _port_order(port: str) -> Tuple[str, int]:
    m = re.match(r"^(\D*)(\d+)$", port)
    return (m.group(1).upper(), int(m.group(2))) if m else (port, 0)


def _serialcomm() -> Dict[str, str]:
    """{COM port: its device} from Windows' own list of the serial ports there now (HKLM\\HARDWARE\\DEVICEMAP\\
    SERIALCOMM). It has every one: pyserial lists only those of the Ports device class, and a maker may register its
    USB-serial device under a class of its own (a Princeton Instruments spectrograph controller's COM11, which Kelvin
    neither listed nor asked who held, field report 2026-12-09). {} when there are none, or elsewhere."""
    if not WIN:
        return {}
    import winreg
    out: Dict[str, str] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
            i = 0
            while True:
                try:
                    device, port, _ = winreg.EnumValue(key, i)
                except OSError:
                    break
                i += 1
                if isinstance(port, str) and re.match(r"^COM\d+$", port.strip(), re.I):
                    out[port.strip().upper()] = str(device)
    except OSError:   # no serial port on this computer: the key isn't there
        return {}
    return out


def _enum_ports(ports: "set[str]", seconds: float = 3.0) -> Dict[str, Dict[str, Any]]:
    """What Windows' device list says of the device behind each of these COM ports: the device whose Device Parameters
    name it as its PortName, with its USB IDs (from its instance path: FTDIBUS\\VID_0647+PID_0100+..., or
    USB\\VID_..&PID_..), its name (FriendlyName, else DeviceDesc) and its maker (Mfg). Read from the registry, never
    longer than seconds."""
    import winreg
    out: Dict[str, Dict[str, Any]] = {}
    end = time.monotonic() + seconds

    def subkeys(key: Any) -> List[str]:
        names, i = [], 0
        while True:
            try:
                names.append(winreg.EnumKey(key, i))
            except OSError:
                return names
            i += 1

    def under(parent: Any, path: str) -> List[str]:
        try:
            with winreg.OpenKey(parent, path) as key:
                return subkeys(key)
        except OSError:
            return []

    def value(key: Any, name: str) -> str:
        try:
            return str(winreg.QueryValueEx(key, name)[0])
        except OSError:
            return ""
    try:
        enum = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Enum")
    except OSError:
        return {}
    with enum:
        for bus in subkeys(enum):
            for device in under(enum, bus):
                for instance in under(enum, bus + "\\" + device):
                    if time.monotonic() > end or len(out) == len(ports):
                        return out
                    path = "%s\\%s\\%s" % (bus, device, instance)
                    try:
                        with winreg.OpenKey(enum, path + "\\Device Parameters") as params:
                            port = value(params, "PortName").strip().upper()
                    except OSError:
                        continue
                    if port not in ports:
                        continue
                    try:
                        with winreg.OpenKey(enum, path) as key:
                            friendly, desc, maker = value(key, "FriendlyName"), value(key, "DeviceDesc"), value(key, "Mfg")
                    except OSError:
                        friendly = desc = maker = ""
                    ids = re.search(r"VID_([0-9A-F]{4})[&+]PID_([0-9A-F]{4})", path, re.I)
                    name = re.sub(r"\s*\(COM\d+\)\s*$", "", friendly or desc.split(";")[-1])
                    out[port] = {"description": name.strip(), "maker": maker.split(";")[-1].strip(),
                                 "vid": int(ids.group(1), 16) if ids else None,
                                 "pid": int(ids.group(2), 16) if ids else None, "pnp": path}
    return out


def serial_device(port: str) -> Optional[Dict[str, Any]]:
    """The device behind one serial port, as serial_ports lists it (a link to a port, /dev/serial/by-id/..., is the
    port it leads to); None when this computer doesn't list it, or can't say (no pyserial)."""
    try:
        listed = serial_ports()
    except Exception:   # a list of ports is a help: never a failure of its own
        return None
    want = os.path.normcase(port)
    for p in listed:
        if os.path.normcase(str(p["port"])) == want:
            return p
    if port.startswith("/"):
        real = os.path.realpath(port)
        return next((p for p in listed if os.path.realpath(str(p["port"])) == real), None)
    return None


# what says a device is a light source, in what it calls itself: a laser by name, or the maker of lasers and light
# engines that labs drive over a serial port (field report 2026-11-15: a Cobolt 06-MLD on COM11)
LIGHT_WORDS = ("laser", "cobolt", "obis", "toptica", "oxxius", "omicron", "lumencor", "coherent", "nkt photonics",
               "superk", "lasos", "vortran", "qioptiq", "cnilaser", "hubner", "hübner", "luxx")


def serial_words(d: Dict[str, Any]) -> str:
    """A serial port's device in words: "Cobolt 06-01 Series (COM11) (USB 25dc:0006, Cobolt AB)", with the name it
    reports itself when its description doesn't have it."""
    name = d.get("description") or d.get("product") or d.get("interface") or "a device"
    bits = []
    if d.get("vid") is not None:
        bits.append("USB %04x:%04x" % (d["vid"], d.get("pid") or 0))
    maker = d.get("maker") or USB_VENDORS.get(d.get("vid") or -1, "")
    if maker:
        bits.append(maker)
    own = [x for x in dict.fromkeys((d.get("product"), d.get("interface"))) if x and x.lower() not in name.lower()]
    if own:
        bits.append("it calls itself " + " / ".join(own))
    return name + (" (%s)" % ", ".join(bits) if bits else "")


def light_word(texts: Iterable[Any]) -> str:
    """The word in what a device calls itself that says it is a light source (LIGHT_WORDS), as it is written there;
    "" when none does."""
    for text in texts:
        low = str(text or "").lower()
        for word in LIGHT_WORDS:
            at = low.find(word)
            if at >= 0:
                return str(text)[at:at + len(word)]
    return ""


def network_adapters() -> List[Dict[str, str]]:
    """Network adapters that are up, with their IPv4 address and network: an instrument on a cable of its own (or a
    board on USB networking) is on one of these networks."""
    try:
        import psutil
    except ImportError:
        return []
    stats = psutil.net_if_stats()
    out = []
    for name, addrs in sorted(psutil.net_if_addrs().items()):
        if name in stats and not stats[name].isup:
            continue
        for a in addrs:
            if a.family != socket.AF_INET or a.address.startswith("127."):
                continue
            try:
                net = ipaddress.ip_network("%s/%s" % (a.address, a.netmask or "255.255.255.0"), strict=False)
            except ValueError:
                continue
            out.append({"name": name, "address": a.address, "network": str(net),
                        "link_local": str(net.network_address).startswith("169.254.")})
    return out


def ordinary(d: Dict[str, Any]) -> bool:
    """A keyboard, mouse, webcam, Bluetooth radio or memory stick rather than an instrument."""
    drivers = {x.lower() for x in d["drivers"]}
    named = " ".join(d["names"]).lower()
    return bool(drivers) and drivers <= ORDINARY and any(w in named for w in ORDINARY_NAMES)


def usb_ports(d: Dict[str, Any], ports: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The serial ports (serial_ports) a USB device (usb_devices) makes: same USB ids, and its serial number where both
    say one."""
    vid, pid = d.get("vid"), d.get("pid")
    return [p for p in ports if p.get("vid") == vid and p.get("pid") == pid
            and (not d["serial"] or not p.get("serial") or p["serial"] == d["serial"])]


def usb_line(d: Dict[str, Any], ports: List[Dict[str, Any]], notes: Optional[Dict[str, str]] = None) -> str:
    """A USB device in a line: what it calls itself, its ids, maker and serial number, its serial ports (with a note
    on each, notes: who holds it), its driver or what is wrong with it, and what Kelvin knows it as."""
    vid, pid = d.get("vid"), d.get("pid")
    ids = "%04x:%04x" % (vid, pid) if vid is not None and pid is not None else "?"
    names = " / ".join(d["names"][:2]) or "(no name)"
    maker = d["maker"] or USB_VENDORS.get(vid or -1, "")
    bits = ["%s (USB %s%s%s)" % (names, ids, ", " + maker if maker else "", ", serial " + d["serial"] if d["serial"]
                                  else "")]
    com = [p["port"] for p in usb_ports(d, ports)]
    if com:
        bits.append("serial port " + ", ".join(c + (" (%s)" % notes[c] if notes and notes.get(c) else "")
                                               for c in com))
    if d["problem"] == 28 or (WIN and not d["drivers"]):
        bits.append("no driver installed: the maker's software or driver brings it")
    elif d["problem"]:
        bits.append("Windows reports a problem with it (code %d)" % d["problem"])
    elif d["drivers"]:
        bits.append("driver " + ", ".join(d["drivers"][:3]))
    known = USB_PRODUCTS.get((vid, pid))
    if known:
        bits.append(known)
    return "; ".join(bits)


# ------------------------------------------------------------------ makers' software and files

def windows_programs() -> List[Dict[str, str]]:
    import winreg
    out, seen = [], set()
    roots = [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
             (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
             (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")]
    for hive, path in roots:
        try:
            key = winreg.OpenKey(hive, path)
        except OSError:
            continue
        with key:
            for i in range(4000):
                try:
                    sub = winreg.EnumKey(key, i)
                except OSError:
                    break
                try:
                    with winreg.OpenKey(key, sub) as k:
                        def value(name: str) -> str:
                            try:
                                return str(winreg.QueryValueEx(k, name)[0]).strip()
                            except OSError:
                                return ""
                        name = value("DisplayName")
                        if not name or value("ParentKeyName") or value("SystemComponent") == "1":
                            continue
                        rec = {"name": name, "publisher": value("Publisher"), "version": value("DisplayVersion"),
                               "location": value("InstallLocation")}
                except OSError:
                    continue
                if (name, rec["version"]) not in seen:
                    seen.add((name, rec["version"]))
                    out.append(rec)
    return out


def mac_programs() -> List[Dict[str, str]]:
    out = []
    for folder in ("/Applications", "/Library/Frameworks", "/Library/Application Support", "/opt"):
        for p in sorted(Path(folder).glob("*")) if Path(folder).is_dir() else []:
            out.append({"name": p.stem if p.suffix in (".app", ".framework") else p.name, "publisher": "",
                        "version": "", "location": str(p)})
    return out


def programs(query: str = "") -> List[Dict[str, str]]:
    """Installed programs and drivers: those matching the query (in their name or maker), or, with none, the ones
    that look like instrument makers' software, drivers and Pythons."""
    try:
        found = windows_programs() if WIN else mac_programs()
    except Exception:
        return []
    if WIN:
        found += drivers_by_dll(found)
    words = [_plain(w) for w in re.split(r"\s+", query.lower().strip()) if w]

    def hit(p: Dict[str, str]) -> bool:
        text = _plain("%s %s" % (p["name"], p["publisher"]))
        if words:
            return all(w in text for w in words)
        return any(w in text for w in MAKER_WORDS)
    return sorted((p for p in found if hit(p)), key=lambda p: p["name"].lower())


def _plain(text: str) -> str:
    """A program's name as a person types it: lower case, trade marks dropped (NI-DAQ™mx is NI-DAQmx)."""
    return re.sub(r"™|®|\(tm\)|\(r\)", "", text.lower())


# makers' drivers that NI Package Manager installs without an entry in Windows' list of programs, found by the DLL each
# puts in System32 (field report 2026-12-09: installed_software found nothing for "NI-DAQmx", "DAQ" or "NI-", and
# nidaq://Dev2 worked)
DRIVER_DLLS = (("NI-DAQmx", "National Instruments", "nicaiu.dll"),
               ("NI-488.2", "National Instruments", "ni4882.dll"))


def drivers_by_dll(listed: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """The DRIVER_DLLS on this computer that Windows' list of programs doesn't have, each as programs gives one, with
    its DLL's version."""
    system = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    names = [_plain(p["name"]) for p in listed]
    out = []
    for name, maker, dll in DRIVER_DLLS:
        path = os.path.join(system, dll)
        if os.path.isfile(path) and not any(_plain(name) in n for n in names):
            out.append({"name": name, "publisher": maker, "version": file_version(path), "location": path})
    return out


def file_version(path: str) -> str:
    """A Windows file's own version (its version resource): "23.3.0.49155"; "" when it has none, or elsewhere."""
    if not WIN:
        return ""
    try:
        import ctypes
        from ctypes import wintypes
        lib = ctypes.WinDLL("version")
        size = lib.GetFileVersionInfoSizeW(path, None)
        if not size:
            return ""
        data = ctypes.create_string_buffer(size)
        if not lib.GetFileVersionInfoW(path, 0, size, data):
            return ""
        block, length = ctypes.c_void_p(), wintypes.UINT()
        if not lib.VerQueryValueW(data, "\\", ctypes.byref(block), ctypes.byref(length)) or not length.value:
            return ""
        info = ctypes.cast(block, ctypes.POINTER(wintypes.DWORD * 13)).contents   # VS_FIXEDFILEINFO
        ms, ls = info[2], info[3]   # dwFileVersionMS, dwFileVersionLS
        return "%d.%d.%d.%d" % (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
    except Exception:
        return ""


def documents() -> str:
    """This person's Documents folder as Windows has it (moved elsewhere, or to OneDrive, too), else ~/Documents."""
    if WIN:
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(1024)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:   # CSIDL_PERSONAL
                return buf.value
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Documents")


def search_roots() -> List[Path]:
    """Where makers install their software, SDKs and examples, and last this person's Documents, where makers'
    programs keep their work (LightField's saved experiments: field report 2026-12-09, where find_maker_files never saw
    Experiment7.lfe)."""
    if WIN:
        env = os.environ
        names = [env.get("ProgramFiles"), env.get("ProgramFiles(x86)"), env.get("ProgramData"),
                 os.path.join(env.get("PUBLIC", r"C:\Users\Public"), "Documents"),
                 os.path.join(env.get("LOCALAPPDATA", ""), "Programs") if env.get("LOCALAPPDATA") else None,
                 documents()]
    elif sys.platform == "darwin":
        names = ["/Applications", "/Library/Frameworks", "/Library/Application Support", "/opt", "/usr/local"]
    else:
        names = ["/opt", "/usr/local", "/usr/share/doc"]
    out = []
    for n in names:
        if n and Path(n).is_dir() and Path(n) not in out:
            out.append(Path(n))
    return out


def find_files(query: str, roots: Optional[List[Path]] = None, limit: int = 30, seconds: float = 20.0,
               depth: int = 7) -> List[Tuple[str, str]]:
    """Files and folders whose names hold every word of the query, in the makers' install folders: (path, what)."""
    words = [w for w in re.split(r"[\s*]+", query.lower().strip()) if w]
    if not words:
        return []
    end, hits, looked = time.monotonic() + seconds, [], 0
    stack = [(r, 0) for r in reversed(roots if roots is not None else search_roots())]
    while stack and time.monotonic() < end and looked < 400000:
        folder, level = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for e in entries:
            looked += 1
            name = e.name.lower()
            try:
                is_dir = e.is_dir(follow_symlinks=False) and not e.is_symlink() and not (
                    hasattr(e, "is_junction") and e.is_junction())
            except OSError:
                continue
            if all(w in name for w in words):
                if is_dir:
                    hits.append((e.path, "folder"))
                else:
                    try:
                        size = e.stat().st_size
                    except OSError:
                        size = 0
                    hits.append((e.path, "%s, %s" % (Path(name).suffix or "file", _size(size))))
            if is_dir and level < depth and name not in ("windowsapps", "$recycle.bin", "winsxs", "node_modules",
                                                         "__pycache__", ".git"):
                stack.append((Path(e.path), level + 1))
    hits.sort(key=lambda h: (h[1] != "folder", FILE_KINDS.get(Path(h[0]).suffix.lower(), 8), len(h[0])))
    return hits[:limit]


def _size(n: int) -> str:
    for unit in ("B", "kB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" if unit == "B" else "%.1f %s") % (n, unit)
        n /= 1024.0
    return ""
